# -*- coding: utf-8 -*-
"""邮件报告定时发送：一个后台守护线程，周期检查每个用户自己的通知设置。

- 多用户版：逐个登录用户检查 email_report:<用户名> 的设置；到点就用
  该用户地址簿里的账户生成报告，发给该设置里的收件人（默认填自己邮箱）
- 到点拉最新报告（复用 ReportService，走缓存）→ 渲染 HTML → SMTP 发送
- 每用户一个锁文件防止多进程（gunicorn 多 worker）同时到点重复发信
- 发送结果（last_sent / next_at / last_error）写回数据库 hl_settings，前端可见

启用开关：HL_EMAIL_SCHEDULER
    默认 "1"（随服务启动）。多 worker 部署且只想让一个进程发信时可显式
    设 0 后在单独进程里跑 python3 -m hl.scheduler。
"""

import logging
import os
import fcntl
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

from . import mailer

log = logging.getLogger("hl.scheduler")

CHECK_INTERVAL = 30  # 秒


def _tz(tz_hours):
    return timezone(timedelta(hours=tz_hours if isinstance(tz_hours, (int, float)) else 8))


def next_send_time(settings, now=None):
    """根据设置算下一次发送时间；返回 aware datetime 或 None（未启用/收件人为空）。"""
    if not settings.get("enabled") or not settings.get("recipients"):
        return None
    tz = _tz(settings.get("tz", 8))
    now = now or datetime.now(timezone.utc).astimezone(tz)

    if settings.get("mode") == "interval":
        hours = int(settings.get("interval_hours") or 6)
        last = _parse_dt(settings.get("last_sent"))
        if last is None:
            # 从未发过：一个周期后发第一封，避免刚启用就立刻轰炸
            return now.astimezone(timezone.utc) + timedelta(hours=hours)
        return last + timedelta(hours=hours)

    # daily：取未来最近的一个 daily_time
    hh, mm = (settings.get("daily_time") or "08:30").split(":")
    today_at = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
    if today_at > now:
        return today_at
    return today_at + timedelta(days=1)


def _parse_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


class EmailScheduler(object):
    def __init__(self, db_store, service, base_url=None, smtp=None):
        """db_store = ReportStore（用户、地址簿、设置都在库里）。"""
        self.store = db_store
        self.service = service
        self.base_url = base_url
        self._smtp = smtp or (lambda: mailer.smtp_config())
        self._thread = None
        self._stop = threading.Event()

    # ------------------------------------------------ 对外
    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="hl-email-scheduler", daemon=True)
        self._thread.start()
        log.info("邮件定时线程已启动（按用户逐个检查，设置存数据库）")

    def stop(self):
        self._stop.set()

    # ------------------------------------------------ 内部
    def _user_store(self, username):
        return mailer.db_settings_store(self.store, username)

    def _user_addresses(self, username):
        accs = self.store.list_accounts(owner=username)
        return ["%s=%s" % (a["label"], a["address"]) for a in accs if a.get("address")]

    def _report_addresses(self, username, settings):
        custom = settings.get("addresses") or []
        if custom:
            return custom
        return self._user_addresses(username)

    def build_and_send(self, settings, force=False, username=None, fallback_email=None):
        """取最新报告并发送；成功返回收件人数，失败抛 mailer.MailError / Exception。"""
        cfg = self._smtp()
        if not cfg.configured:
            raise mailer.MailError("SMTP 未配置：请在配置文件 config.env 里写 HL_SMTP_HOST / HL_SMTP_USER / HL_SMTP_PASS")
        addresses = self._report_addresses(username or "", settings)
        if not addresses:
            raise mailer.MailError("没有可用的报告地址：设置里没填，你的地址簿也是空的")
        recipients = settings.get("recipients") or ([fallback_email] if fallback_email else [])
        if not recipients:
            raise mailer.MailError("请先在「邮件报告」面板里填收件邮箱")
        payload = self.service.report(addresses, since=settings.get("since") or None,
                                      tz=int(settings.get("tz") or 8), force=force)
        html = mailer.render_report_email(payload, base_url=self.base_url)
        day = datetime.now(_tz(settings.get("tz", 8))).strftime("%Y-%m-%d")
        subject = "Hyperliquid 交易报告 · %s" % day
        return mailer.send_html(cfg, recipients, subject, html)

    def _tick(self):
        try:
            users = self.store.list_users()
        except Exception:  # noqa: BLE001
            log.exception("读取用户列表失败")
            return
        for u in users:
            try:
                self._tick_user(u)
            except Exception:  # noqa: BLE001
                log.exception("用户 %s 的邮件调度异常", u.get("username"))

    def _tick_user(self, user):
        name = user.get("username") or ""
        ustore = self._user_store(name)
        settings = ustore.read()
        due = next_send_time(settings)
        # 把 next_at 写回去给前端看（幂等，仅在变化时写）
        want = due.astimezone(_tz(settings.get("tz", 8))).isoformat() if due else None
        if settings.get("enabled") and want != settings.get("next_at"):
            ustore.update(next_at=want)
            settings = ustore.read()
        if not due:
            return
        cfg = self._smtp()
        if not cfg.configured:
            if "SMTP" not in str(settings.get("last_error") or ""):
                ustore.update(last_error="SMTP 未配置，定时发送暂停")
            return
        now = datetime.now(timezone.utc)
        if now < due.astimezone(timezone.utc):
            return

        # 到点：按用户拿跨进程锁，防止 gunicorn 多 worker 重复发
        lock_path = (getattr(self.store, "path", "") or
                     os.path.join(tempfile.gettempdir(), "hl-email-scheduler")) \
                    + ".%s.lock" % name
        try:
            with open(lock_path, "a+") as fh:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    log.info("别的进程正在给 %s 发信，本轮跳过", name)
                    return
                self._send_and_record(ustore, settings, username=name,
                                      fallback_email=user.get("email"))
        except Exception as exc:  # noqa: BLE001
            log.exception("邮件定时任务异常（%s）", name)
            ustore.update(last_error="发送异常：%s" % exc)

    def _send_and_record(self, ustore, settings, username=None, fallback_email=None):
        sent_at = datetime.now(timezone.utc).isoformat()
        # 先占位再发送：发送中途崩溃也不会下个 30 秒重发轰炸
        ustore.update(last_sent=sent_at, next_at=None)
        try:
            n = self.build_and_send(settings, force=False, username=username,
                                    fallback_email=fallback_email)
            ustore.update(last_error=None, sent_count=int(settings.get("sent_count") or 0) + 1,
                          last_ok="ok")
            log.info("定时邮件已发送（%s，%d 个收件人）", username or "-", n)
        except Exception as exc:  # noqa: BLE001
            log.warning("定时邮件发送失败（%s）：%s", username or "-", exc)
            ustore.update(last_error=str(exc))

    def _run(self):
        while not self._stop.wait(CHECK_INTERVAL):
            try:
                self._tick()
            except Exception:  # noqa: BLE001
                log.exception("邮件调度 tick 异常")


def create_scheduler(db_store, service, base_url=None, smtp=None):
    return EmailScheduler(db_store, service, base_url=base_url, smtp=smtp)


def run_standalone(db_store, service, base_url=None, smtp=None):
    """独立进程运行（HL_EMAIL_SCHEDULER=0 关掉 worker 内线程后用）。"""
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    sched = create_scheduler(db_store, service, base_url, smtp=smtp)
    log.info("独立邮件调度进程启动")
    while True:
        try:
            sched._tick()
        except Exception:  # noqa: BLE001
            log.exception("tick 异常")
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    import app as _app  # 复用 app.py 里的配置（数据库、邮件设置、地址簿）

    if _app.STORE is None:
        raise SystemExit("数据库未配置：请先设置 HL_DATABASE_URL")
    run_standalone(_app.STORE,
                   _app.service,
                   base_url=None,
                   smtp=lambda: mailer.smtp_config(_app.STORE))
