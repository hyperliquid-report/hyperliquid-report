#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""冒烟测试：不需要 pytest，也不需要外网。

    python3 tests/test_api.py

覆盖：接口契约、资金恒等式、时间与笔数一致性、缓存命中、错误码、
以及「用前端同一套渲染代码把 JSON 渲染成快照」的端到端检查（需要 node）。
"""

import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 一份真实报告的结构样本（前端渲染与邮件正文渲染共用，避免测试依赖假数据接口）
REPORT_FIXTURE = os.path.join(ROOT, "tests", "fixtures", "report.json")


def report_fixture():
    with open(REPORT_FIXTURE, encoding="utf-8") as fh:
        return json.load(fh)

# 会话密钥：固定值，避免测试之间互相踢下线
os.environ["HL_SECRET_KEY"] = "test-secret-key-0123456789abcdef"
# 邮件定时线程关掉，不让后台线程干扰测试
os.environ["HL_EMAIL_SCHEDULER"] = "0"
# 限速只来自配置文件：测试里设 0，避免假接口同步被限速拖慢
os.environ["HL_API_RATE_MIN_MS"] = "0"

# 数据库：测试用本地 sqlite 文件跑通「入库 + 增量」，生产改成外部 PostgreSQL 的 DSN 即可
DB_PATH = os.path.join(tempfile.gettempdir(), "hl-test-api.db")
try:
    os.remove(DB_PATH)
except OSError:
    pass
os.environ["HL_DATABASE_URL"] = "sqlite:///" + DB_PATH
os.environ["HL_HISTORY_SINCE"] = "2026-11-01"

import app as A  # noqa: E402
from hl.config import ADDR_RE  # noqa: E402

FAILED = []


class FakeFeed(object):
    """假的 Hyperliquid 接口：按时间网格造成交，记录每次请求的区间，可一键失败。"""

    step = 6 * 3600 * 1000

    def __init__(self, cap_ms):
        self.cap = int(cap_ms)
        self.calls = []
        self.fail = False

    def _fills(self, a, b):
        t = (a // self.step + 1) * self.step
        out = []
        end = min(b, self.cap)
        while t < end and len(out) < 500:
            out.append({"coin": "BTC", "px": "100", "sz": "1", "side": "B",
                        "dir": "Open Long", "closedPnl": "2.5", "fee": "0.05",
                        "time": t, "tid": t // 1000, "hash": "0x%x" % t,
                        "oid": t // 1000, "crossed": True})
            t += self.step
        return out

    def fetch_all_fills(self, user, a, b):
        self.calls.append(("fills", a, b))
        if self.fail:
            raise RuntimeError("接口挂了")
        return self._fills(a, b)

    def fetch_funding(self, user, a, b):
        self.calls.append(("funding", a, b))
        if self.fail:
            raise RuntimeError("接口挂了")
        if b <= a:
            return []
        return [{"time": a + 1800 * 1000, "hash": "f%d" % a,
                 "delta": {"coin": "BTC", "usdc": "0.5"}}]

    def fetch_state(self, user):
        if self.fail:
            raise RuntimeError("接口挂了")
        return {"marginSummary": {"accountValue": "1000", "totalMarginUsed": "100",
                                  "totalNtlPos": "900"},
                "withdrawable": "900",
                "assetPositions": [{"position": {"coin": "BTC", "szi": "1",
                                                 "entryPx": "900", "positionValue": "900",
                                                 "unrealizedPnl": "0",
                                                 "returnOnEquity": "0",
                                                 "leverage": {"value": 5}}}]}

    def fetch_spot(self, user):
        if self.fail:
            raise RuntimeError("接口挂了")
        return {"balances": [{"coin": "USDC", "total": "100", "hold": "10"}]}

    def fetch_open_orders(self, user):
        if self.fail:
            return [], False
        return [{"coin": "BTC", "side": "B", "sz": "1", "limitPx": "800", "oid": 9,
                 "timestamp": self.cap},
                {"coin": "ETH", "side": "A", "sz": "2", "origSz": "2", "limitPx": "0.0",
                 "triggerPx": "2500", "orderType": "Stop Market", "isTrigger": True,
                 "reduceOnly": True, "isPositionTpsl": True, "oid": 10,
                 "triggerCondition": "Price below 2500", "timestamp": self.cap - 1000}], True


def check(name, cond, detail=""):
    if cond:
        print("  ✓ %s" % name)
    else:
        print("  ✗ %s %s" % (name, detail))
        FAILED.append(name)


def main():
    c = A.app.test_client()
    # 限速由 HL_API_RATE_MIN_MS=0 启动（写在文件顶部环境变量里），不往库里写
    if A.RATE_LIMITER:
        A.RATE_LIMITER.update(0)

    print("[首次初始化]")
    check("初始无用户", A.STORE.count_users() == 0)
    r = c.get("/")
    check("未初始化访问首页 → 跳初始化页",
          r.status_code in (301, 302, 303) and "/setup" in r.headers.get("Location", ""),
          str(r.status_code))
    r = c.get("/api/report?address=0x" + "a" * 40)
    check("未初始化 /api → 409 并提示 setup",
          r.status_code == 409 and r.get_json().get("setup") is True, str(r.status_code))
    check("健康检查免登录", c.get("/api/health").status_code == 200)
    r = c.get("/setup")
    check("初始化页可打开", r.status_code == 200 and b"\xe5\x88\x9d\xe5\xa7\x8b\xe5\x8c\x96" in r.data)
    r = c.post("/setup", data={"username": "tester", "password": "short", "password2": "short"})
    check("密码太短 → 400", r.status_code == 400 and "至少" in r.data.decode("utf-8"))
    r = c.post("/setup", data={"username": "tester", "password": "testpass123",
                               "password2": "testpass123", "display_name": "测试管理员",
                               "email": "tester@x.com"})
    check("创建管理员 → 303 并登录", r.status_code == 303
          and "hl_sess" in r.headers.get("Set-Cookie", ""), str(r.status_code))
    check("用户写入数据库", A.STORE.count_users() == 1
          and A.STORE.get_user("tester")["display_name"] == "测试管理员"
          and A.STORE.get_user("tester")["email"] == "tester@x.com")
    check("初始化页不再写 SMTP 到数据库", A.STORE.get_setting("smtp") is None)
    check("再次访问初始化页 → 跳登录",
          "/login" in c.get("/setup").headers.get("Location", ""))
    c.post("/logout")

    print("[登录鉴权]")
    r = c.get("/")
    check("未登录访问首页 → 跳登录页",
          r.status_code in (301, 302, 303) and "/login" in r.headers.get("Location", ""),
          str(r.status_code))
    check("未登录 /api/report → 401",
          c.get("/api/report?address=0x" + "a" * 40).status_code == 401)
    check("演示数据接口已下线", c.get("/api/demo").status_code in (401, 404), str(c.get("/api/demo").status_code))
    check("未登录 /api/config → 401", c.get("/api/config").status_code == 401)
    r = c.get("/login")
    check("登录页不含账户数据", b"0x" not in r.data or "总资产" not in r.data.decode("utf-8", "ignore"))
    r = c.post("/login", data={"username": "tester", "password": "wrong-password"})
    check("错误密码 → 401", r.status_code == 401 and "账号或密码不正确" in r.data.decode("utf-8"))
    r = c.post("/login", data={"username": "tester", "password": "testpass123"})
    check("正确密码 → 303 并下发会话 Cookie",
          r.status_code == 303 and "hl_sess" in r.headers.get("Set-Cookie", ""))
    check("会话 Cookie 为 HttpOnly", "HttpOnly" in r.headers.get("Set-Cookie", ""))
    check("登录写入最近登录时间", bool(A.STORE.get_user("tester").get("last_login_at")))

    print("[页面与配置]")
    r = c.get("/")
    check("GET / 返回 200", r.status_code == 200)
    check("页面含看板容器", b'id="report"' in r.data)
    page_html = r.data.decode("utf-8")
    check("返回首页按钮已移除", 'id="homeBtn"' not in page_html
          and 'id="brandHome"' not in page_html and "返回首页" not in page_html)
    check("页面不再有演示数据入口", 'id="demo"' not in page_html and "演示数据" not in page_html)
    check("不再展示归因副标题",
          "增量同步后做归因" not in page_html and "历史数据存在 PostgreSQL" not in page_html)
    check("/api/config 含 cache_ttl", "cache_ttl" in c.get("/api/config").get_json())

    print("[新增账户]")
    ADDR = "0x" + "a" * 40
    r = c.post("/api/accounts", json={"address": ADDR, "label": "主力账户"})
    check("前端新增账户入库", r.status_code == 200 and r.get_json()["created"] is True
          and any(a["address"] == ADDR for a in r.get_json()["accounts"]), str(r.get_json()))

    print("[邮件报告]")
    from datetime import datetime, timezone
    from hl import mailer, scheduler as sched_mod

    r = c.get("/api/email/settings")
    em = r.get_json()
    check("默认设置可读", r.status_code == 200 and em["enabled"] is False and em["recipients"] == [])
    check("视图不含密码", "password" not in r.data.decode("utf-8", "ignore").lower())

    r = c.post("/api/email/settings", json={"enabled": True, "mode": "daily",
                                           "recipients": "bad-mail"})
    check("非法邮箱 → 400", r.status_code == 400 and "邮箱格式" in r.get_json()["error"])
    r = c.post("/api/email/settings", json={"enabled": True, "mode": "weekly",
                                           "recipients": "a@x.com"})
    check("非法频率 → 400", r.status_code == 400)
    r = c.post("/api/email/settings", json={"enabled": True, "mode": "daily", "daily_time": "08:30",
                                           "recipients": "a@x.com, b@y.cn", "since": "2026-06-01"})
    em = r.get_json()
    check("保存成功并去重收件人", r.status_code == 200 and em["recipients"] == ["a@x.com", "b@y.cn"])
    check("保存后算出下次发送时间", bool(em["next_at"]), str(em.get("next_at")))

    # 定时计算：每天 08:30（时区 +8）
    st = {"enabled": True, "mode": "daily", "daily_time": "08:30", "recipients": ["a@x.com"], "tz": 8}
    now = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc).astimezone(sched_mod._tz(8))  # 北京 17:00
    nt = sched_mod.next_send_time(st, now=now)
    check("当天时间已过 → 发明天", nt.year == 2026 and nt.month == 12 and nt.day == 3 and nt.hour == 8)
    now2 = datetime(2026, 12, 2, 22, 0, tzinfo=timezone.utc).astimezone(sched_mod._tz(-5))  # 纽约 17:00
    nt2 = sched_mod.next_send_time(st, now=now2)
    check("时区独立换算", nt2.hour == 8 and nt2.day == 3)
    st2 = {"enabled": True, "mode": "interval", "interval_hours": 6, "recipients": ["a@x.com"],
           "last_sent": "2026-12-02T00:00:00+00:00", "tz": 8}
    nt3 = sched_mod.next_send_time(st2)
    check("间隔模式 = 上次 + 6 小时", nt3.isoformat().startswith("2026-12-02T06:00"), nt3.isoformat())
    check("未启用 → 不排程", sched_mod.next_send_time({"enabled": False, "recipients": ["a@x.com"]}) is None)

    # 邮件正文渲染（用报告结构样本，不依赖任何假数据接口）
    d2 = report_fixture()
    html = mailer.render_report_email(d2, base_url="https://hl.example.com")
    check("邮件含 SVG 曲线", "<svg" in html)
    check("邮件含表格与 KPI", "<table" in html and "净盈亏" in html)
    check("邮件含看板链接", "https://hl.example.com" in html)
    check("邮件无未转义尖括号残留", "undefined" not in html and "NaN" not in html)

    # 发送链路：mock SMTP + 报告样本（不联网）
    captured = []

    class FakeSMTP(object):
        def __init__(self, host, port, timeout=30):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, u, p):
            pass

        def sendmail(self, frm, to, msg):
            captured.append((frm, tuple(to), msg))

    import smtplib as _smtplib
    _orig_ssl, _orig_smtp = _smtplib.SMTP_SSL, _smtplib.SMTP
    _orig_env = {k: os.environ.get(k) for k in ("HL_SMTP_HOST", "HL_SMTP_USER", "HL_SMTP_PASS",
                                                "HL_SMTP_PORT", "HL_SMTP_FROM", "HL_SMTP_SEC")}
    os.environ.update({"HL_SMTP_HOST": "smtp.test", "HL_SMTP_USER": "bot@test.com",
                       "HL_SMTP_PASS": "x", "HL_SMTP_PORT": "465"})
    _smtplib.SMTP_SSL = FakeSMTP
    _smtplib.SMTP = FakeSMTP
    _orig_report = A.service.report
    A.service.report = lambda *a, **k: d2
    try:
        r = c.post("/api/email/send-now", json={"enabled": False, "mode": "daily",
                                                "recipients": "a@x.com", "since": "2026-06-01"})
        ok_body = r.status_code == 200 and r.get_json().get("ok") is True
        check("立即发送报告成功（mock SMTP）", ok_body, str(r.get_json()))
        check("报告邮件已交给 SMTP（收件人正确、正文为多段 MIME）",
              captured and captured[-1][1] == ("a@x.com",)
              and "multipart" in captured[-1][2] and len(captured[-1][2]) > 5000)
        r = c.post("/api/email/test", json={"recipients": "a@x.com"})
        check("测试邮件成功（mock SMTP）", r.status_code == 200)
        check("记录发送次数", (A.STORE.get_setting("email_report:tester") or {}).get("sent_count", 0) >= 1)
    finally:
        _smtplib.SMTP_SSL, _smtplib.SMTP = _orig_ssl, _orig_smtp
        for k, v in _orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        A.service.report = _orig_report
    A.STORE.delete_setting("smtp")
    r = c.post("/api/email/send-now", json={"recipients": "a@x.com"})
    check("SMTP 未配置 → 400 且不联网取数", r.status_code == 400 and "SMTP" in r.get_json()["error"])

    print("[SMTP 只读：只能来自配置文件]")
    _env_keep = {k: os.environ.get(k) for k in ("HL_SMTP_HOST", "HL_SMTP_USER",
                                                "HL_SMTP_PASS", "HL_SMTP_FROM")}
    os.environ.update({"HL_SMTP_HOST": "smtp.config.test", "HL_SMTP_USER": "cfg@test.com",
                       "HL_SMTP_PASS": "Pw-9f3a7c", "HL_SMTP_FROM": "cfg@test.com"})
    try:
        view = c.get("/api/smtp").get_json()["smtp"]
        check("SMTP 视图标明来自配置文件且只读", view.get("source") == "config"
              and view.get("locked") is True)
        check("SMTP 视图取配置文件里的服务器", view.get("host") == "smtp.config.test"
              and view.get("configured") is True)
        check("SMTP 视图不回传密码", "Pw-9f3a7c" not in str(view) and view.get("has_secret") is True)
        r = c.post("/api/smtp", json={"host": "smtp.other.com", "user": "a@b.com",
                                      "from": "a@b.com", "port": 465, "sec": "ssl"})
        check("SMTP 页面保存已下线（409）", r.status_code == 409, str(r.status_code))
        check("拒绝后库里没有写入 SMTP", A.STORE.get_setting("smtp") is None)
    finally:
        for _k, _v in _env_keep.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v

    print("[SMTP 不读数据库设置]")
    A.STORE.set_setting("smtp", {"host": "smtp.db-only.test", "user": "db@test.com",
                                 "password": "p", "sec": "ssl"})
    try:
        view = c.get("/api/smtp").get_json()["smtp"]
        check("数据库里的旧 SMTP 不再生效", view.get("configured") is False
              and view.get("host") == "")
    finally:
        A.STORE.delete_setting("smtp")

    print("[参数校验 /api/report]")
    check("缺地址 → 400", c.get("/api/report").status_code == 400)
    r = c.get("/api/report?address=0x123")
    check("地址格式错 → 400", r.status_code == 400 and "地址格式" in r.get_json()["error"])
    r = c.get("/api/report?address=0x" + "a" * 40 + "&since=2024-13-01")
    check("日期格式错 → 400", r.status_code == 400)

    print("[地址格式]")
    check("合法地址", bool(ADDR_RE.match("0x" + "a" * 40)))
    check("大写十六进制也认", bool(ADDR_RE.match("0x" + "A" * 40)))
    check("长度不对被拒", not ADDR_RE.match("0x123"))
    check("缺 0x 被拒", not ADDR_RE.match("a" * 40))

    check("/api/config 暴露 accounts", "accounts" in c.get("/api/config").get_json())
    check("/api/config 标记已初始化", c.get("/api/config").get_json()["needs_setup"] is False)

    print("[数据库 / 账户管理]")
    import time as _time

    ADDR_B = "0x" + "b" * 40
    cfg = c.get("/api/config").get_json()
    check("配置带出存储信息", cfg["storage"]["driver"] == "sqlite"
          and cfg["storage"]["schema_version"] == 4, str(cfg.get("storage")))
    check("配置带出缓存与队列状态", "infra" in cfg and cfg["infra"]["cache"] is None
          and cfg["infra"]["queue"] is None and cfg["infra"]["rate_limit"] is not None,
          str(cfg.get("infra")))
    hc = c.get("/api/health").get_json()
    check("健康检查显示数据库已连接", hc["db"]["configured"] and hc["db"]["connected"], str(hc.get("db")))
    accs = c.get("/api/accounts").get_json()
    check("地址簿来自数据库", any(a["address"] == ADDR and a["label"] == "主力账户"
                                for a in accs["accounts"]), str(accs.get("accounts")))
    r = c.post("/api/accounts", json={"address": "0x123"})
    check("新增非法地址 → 400", r.status_code == 400)
    r = c.post("/api/accounts", json={"address": ADDR_B, "label": "波段账户"})
    check("新增账户入库", r.status_code == 200 and r.get_json()["created"] is True
          and any(a["address"] == ADDR_B for a in r.get_json()["accounts"]), str(r.get_json()))
    r = c.post("/api/accounts", json={"address": ADDR_B, "label": "波段账户2"})
    check("重复新增不报错也不重复", r.status_code == 200 and r.get_json()["created"] is False
          and sum(1 for a in r.get_json()["accounts"] if a["address"] == ADDR_B) == 1)
    r = c.delete("/api/accounts/0x123")
    check("删除非法地址 → 400", r.status_code == 400)
    r = c.delete("/api/accounts/" + ADDR_B)
    check("删除账户", r.status_code == 200 and not any(a["address"] == ADDR_B
                                                      for a in r.get_json()["accounts"]), str(r.get_json()))

    print("[限速：只读，只来自配置文件]")
    r = c.get("/api/rate-limit")
    check("管理员能看限速", r.status_code == 200
          and "min_interval_ms" in r.get_json()["rate_limit"], str(r.get_json()))
    check("限速视图标明只读且来自配置", r.get_json()["rate_limit"].get("locked") is True
          and r.get_json()["rate_limit"].get("source") == "config")
    check("限速启动值取自 HL_API_RATE_MIN_MS", A.RATE_LIMITER.min_interval_ms == 0)
    r = c.post("/api/rate-limit", json={"min_interval_ms": 333})
    check("页面保存限速已下线（409）", r.status_code == 409, str(r.status_code))
    check("下后续进程内限速不变", A.RATE_LIMITER.min_interval_ms == 0)
    check("库里没有写入限速设置", A.STORE.get_setting("api_rate") is None)

    print("[增量同步 /api/report]")
    cap = int(_time.time() * 1000)
    since_ms = int(__import__("datetime").datetime(2026, 11, 20,
                                                    tzinfo=__import__("datetime").timezone.utc
                                                    ).timestamp() * 1000)
    fake = FakeFeed(cap)
    _orig_client = A.SYNCER.client
    A.SYNCER.client = fake
    q = "/api/report?address=%s&since=2026-11-20&force=1" % ADDR
    try:
        r = c.get(q)
        d1 = r.get_json()
        check("首次报告 200", r.status_code == 200, str(d1)[:300])
        s1 = d1.get("sync") or {}
        check("首次同步为增量模式且入库", s1.get("mode") == "incremental"
              and s1.get("added_fills", 0) > 0, str(s1)[:300])
        check("报告带出存储信息", (d1.get("storage") or {}).get("driver") == "sqlite",
              str(d1.get("storage")))
        check("库内笔数 = 报告成交笔数", d1["stats"]["fills"] == s1.get("stored_fills"),
              "%s vs %s" % (d1["stats"]["fills"], s1.get("stored_fills")))
        check("入库后仍满足净盈亏恒等式",
              abs(d1["stats"]["net_pnl"] - (d1["stats"]["realized_pnl"]
                                            - d1["stats"]["fee"] + d1["stats"]["funding"])) < 1e-6)
        fc = [x for x in fake.calls if x[0] == "fills"]
        check("首次从起始日期拉到现在", fc and fc[0][1] == since_ms, str(fc))
        check("快照与挂单已入库", bool(d1.get("orders")) and d1["account"]["total_assets"] > 0)

        fake.calls = []
        d2b = c.get(q).get_json()
        s2b = d2b.get("sync") or {}
        spans = [x for x in fake.calls if x[0] == "fills"]
        check("第二次只拉增量窗口（≤ 3 小时）",
              len(spans) == 1 and (spans[0][2] - spans[0][1]) <= 3 * 3600 * 1000, str(spans))
        check("第二次不重复入库", s2b.get("added_fills") == 0
              and s2b.get("stored_fills") == s1.get("stored_fills"), str(s2b)[:200])

        fake.calls = []
        d3 = c.get("/api/report?address=%s&since=2026-10-20&force=1" % ADDR).get_json()
        fc3 = [x for x in fake.calls if x[0] == "fills"]
        check("起始日期调早只补缺口", len(fc3) == 2 and fc3[0][2] == since_ms, str(fc3))
        check("补缺口后总数增加且报告正常", d3["stats"]["fills"] >= d1["stats"]["fills"])

        fake.fail = True
        d4 = c.get(q).get_json()
        check("接口挂了仍能用库内数据出报告", d4.get("ok") is True
              and d4["stats"]["fills"] == d1["stats"]["fills"],
              "%s vs %s" % (d4.get("stats", {}).get("fills"), d1["stats"]["fills"]))
        check("失败后库内历史没丢", c.get("/api/db/status").get_json()["stats"]["fills"]
              == d3["stats"]["fills"])
        check("失败写入告警", any("同步" in w for w in (d4.get("warnings") or [])),
              str(d4.get("warnings"))[:200])
        fake.fail = False

        r = c.post("/api/accounts/sync", json={"address": ADDR})
        js = r.get_json()
        check("手动同步接口返回统计", r.status_code == 200 and js["synced"][0]["address"] == ADDR
              and js["errors"] == 0, str(js)[:250])
        r = c.post("/api/accounts/sync", json={"address": "0x1"})
        check("手动同步非法地址 → 400", r.status_code == 400)

        st = c.get("/api/db/status").get_json()
        check("/api/db/status 返回库内统计", st["connected"] and st["stats"]["fills"] > 0
              and st["stats"]["accounts"] >= 1, str(st.get("stats")))
        check("库状态与报告笔数一致", st["stats"]["fills"] == d3["stats"]["fills"])

        print("[多账户报告组装]")
        ADDR_M2 = "0x" + "1" * 40
        ADDR_M3 = "0x" + "2" * 40
        qm = ("/api/report?address=%s&address=%s&address=%s&since=2026-11-20&force=1"
              % (ADDR, ADDR_M2, ADDR_M3))
        dm = c.get(qm).get_json()
        check("多账户报告 200 且为 multi", dm.get("ok") is True and dm.get("mode") == "multi"
              and len(dm.get("accounts") or []) == 3, str(dm.get("mode")))
        sm = dm["stats"]
        check("多账户仍满足净盈亏恒等式",
              abs(sm["net_pnl"] - (sm["realized_pnl"] - sm["fee"] + sm["funding"])) < 1e-6)
        check("总资产 = 现货 USDC 总余额",
              abs(dm["account"]["total_assets"] - dm["account"]["spot_usdc"]) < 1e-6)
        check("可用余额 = 总余额 − hold",
              abs(dm["account"]["avail"] - (dm["account"]["spot_usdc"]
                                            - dm["account"]["spot_hold"])) < 1e-6)
        check("热力图笔数 = 成交笔数", sum(sum(row) for row in dm["heatmap"]) == sm["fills"])
        check("累计曲线末值 = 净盈亏", abs(dm["cum"][-1][1] - sm["net_pnl"]) < 1e-6)
        check("日序列与累计曲线等长", len(dm["daily"]) == len(dm["cum"]))
        check("有决策提示", len(dm["insights"]) > 0)
        check("持仓带账户归属", all("account" in p for p in dm["positions"]))

        acm = dm.get("assets_curve") or []
        check("资产曲线与累计盈亏同长", len(acm) == len(dm["cum"]),
              "%d vs %d" % (len(acm), len(dm["cum"])))
        check("资产曲线末点 = 当前总资产", acm and abs(acm[-1][1] - dm["assets_now"]) < 0.02,
              "%s / %s" % (acm[-1][1] if acm else None, dm.get("assets_now")))
        check("当前总资产 = 各账户总资产之和",
              abs(dm["assets_now"] - sum(a["account"]["total_assets"]
                                         for a in dm["accounts"])) < 0.02)
        check("资产曲线日期与累计曲线对齐", [x[0] for x in acm] == [x[0] for x in dm["cum"]])
        check("每条资产点都是有限数值", all(isinstance(v, (int, float)) for _, v in acm))
        check("每个账户都有资产曲线",
              all(len(a.get("assets_curve") or []) == len(a["cum"]) for a in dm["accounts"]))

        om = dm.get("orders") or []
        osm = dm.get("order_summary") or {}
        check("多账户返回挂单列表", len(om) > 0, "%d 笔" % len(om))
        check("挂单汇总笔数 = 列表长度", osm.get("n") == len(om))
        check("买卖笔数相加 = 总数", osm.get("buy", 0) + osm.get("sell", 0) == osm.get("n"))
        check("每个账户都有挂单笔数（含 0 单账户）",
              len(osm.get("by_account") or []) == len(dm["accounts"]),
              str([(x["label"], x["n"]) for x in osm.get("by_account") or []]))
        check("按账户笔数之和 = 总笔数",
              sum(x["n"] for x in osm.get("by_account") or []) == osm.get("n"))
        check("每笔挂单带账户与方向",
              all(o.get("account") and o.get("side_cn") in ("买入", "卖出") for o in om))
        check("每笔挂单带名义金额",
              all(o.get("notional") is None or o["notional"] >= 0 for o in om))
        check("账户条目带挂单数", all("orders" in a for a in dm["accounts"]))
        check("识别出条件单", osm.get("triggers", 0) > 0, str(osm.get("triggers")))
        check("第二次命中缓存",
              c.get(qm.replace("&force=1", "")).get_json().get("cached") is True)

        # 收尾：把这几个临时账户从库中清掉，避免影响后面的全局计数断言
        for _a in (ADDR_M2, ADDR_M3):
            c.delete("/api/accounts/" + _a)
    finally:
        A.SYNCER.client = _orig_client

    print("[消息队列分发（fake 队列）]")

    class FakeQueue(object):
        def __init__(self):
            self.published = []

        def publish(self, job_json):
            self.published.append(job_json)
            return True

        def info(self):
            return {"driver": "fake"}

        def close(self):
            pass

    fq = FakeQueue()
    _orig_queue = A.QUEUE
    A.QUEUE = fq
    try:
        r = c.post("/api/accounts/sync", json={"address": ADDR})
        js = r.get_json()
        check("配了队列：同步请求入队即时返回", r.status_code == 200 and js.get("queued") == 1
              and js.get("synced") is None, str(js))
        check("任务已进队列（含地址）", fq.published and A.hlmq.decode_job(
            fq.published[-1])["address"] == ADDR.lower())
        res = A._queue_dispatcher(ADDR, since_ms=123, label="主力账户")
        check("报告分发器入队返回 queued 占位", res.get("queued") is True
              and res.get("requests") == 0, str(res))

        class FailQueue(FakeQueue):
            def publish(self, job_json):
                return False

        A.QUEUE = FailQueue()
        fake2 = FakeFeed(cap)
        _oc2 = A.SYNCER.client
        A.SYNCER.client = fake2
        try:
            res = A._queue_dispatcher(ADDR, since_ms=None, label=None)
            check("入队失败回落原地同步", res.get("queued") is not True
                  and res.get("error") is None, str(res)[:200])
        finally:
            A.SYNCER.client = _oc2
    finally:
        A.QUEUE = _orig_queue

    print("[多用户：账户隔离 / 用户管理 / 邮箱验证码]")
    ADDR_C = "0x" + "c" * 40
    r = c.get("/api/users")
    check("管理员能看用户列表", r.status_code == 200 and len(r.get_json()["users"]) == 1,
          str(r.get_json()))
    check("用户列表含邮箱", r.get_json()["users"][0]["email"] == "tester@x.com")
    r = c.post("/api/users", json={"username": "ops", "password": "opspass123",
                                    "email": "bad-email", "role": "user"})
    check("新用户邮箱格式错 → 400", r.status_code == 400)
    r = c.post("/api/users", json={"username": "ops", "password": "opspass123",
                                    "email": "ops@x.com", "role": "user"})
    check("管理员新增普通用户", r.status_code == 200 and r.get_json()["created"] is True,
          str(r.get_json()))
    r = c.post("/api/users", json={"username": "ops", "password": "opspass123",
                                    "email": "ops@x.com", "role": "user"})
    check("用户名重复 → 400", r.status_code == 400)
    r = c.get("/api/me")
    check("资料接口返回邮箱与角色", r.get_json()["me"]["email"] == "tester@x.com"
          and r.get_json()["me"]["role"] == "admin"
          and r.get_json()["me"]["accounts"] >= 1, str(r.get_json()))

    # 换 ops 登录：地址簿与 tester 隔离
    c.post("/logout")
    c.post("/login", data={"username": "ops", "password": "opspass123"})
    accs = c.get("/api/accounts").get_json()["accounts"]
    check("普通用户看不到别人的地址簿", all(a["address"] != ADDR for a in accs), str(accs))
    check("普通用户管理接口 → 403", c.get("/api/users").status_code == 403)
    check("普通用户限速接口 → 403", c.get("/api/rate-limit").status_code == 403
          and c.post("/api/rate-limit", json={"min_interval_ms": 5}).status_code == 403)
    r = c.post("/api/accounts", json={"address": ADDR_C, "label": "小号"})
    check("普通用户添加自己的账户", r.status_code == 200 and r.get_json()["created"] is True)
    r = c.get("/")
    check("首页只渲染自己的地址簿",
          'data-address="' + ADDR_C + '"' in r.data.decode("utf-8")
          and 'data-address="' + ADDR + '"' not in r.data.decode("utf-8"))

    # 共享地址：同一地址可被多个用户同时持有，数据只存一份
    r = c.post("/api/accounts", json={"address": ADDR, "label": "同事视角"})
    check("他人已持有的地址也能添加（共享）", r.status_code == 200
          and r.get_json().get("shared") is True and r.get_json().get("owners") == 2,
          str(r.get_json()))
    accs = c.get("/api/accounts").get_json()["accounts"]
    check("共享地址双方都看得到，且各用各的别名",
          any(a["address"] == ADDR and a["label"] == "同事视角" for a in accs), str(accs))
    fills_before = A.STORE.count_fills(ADDR)
    r = c.delete("/api/accounts/" + ADDR)
    check("共享地址移除只解除本人（数据留给他人）", r.status_code == 200
          and r.get_json().get("status") == "released"
          and r.get_json().get("purged") is False
          and A.STORE.get_account(ADDR) is not None
          and A.STORE.count_fills(ADDR) == fills_before, str(r.get_json()))
    r = c.delete("/api/accounts/" + ADDR_C)
    check("无人持有的地址移除后彻底清除", r.status_code == 200
          and r.get_json().get("purged") is True
          and A.STORE.get_account(ADDR_C) is None, str(r.get_json()))
    r = c.post("/api/me", json={"display_name": "运营二号", "email": "ops2@x.com"})
    check("改自己的资料", r.status_code == 200 and r.get_json()["me"]["email"] == "ops2@x.com")
    em = c.get("/api/email/settings").get_json()
    check("邮件设置按用户分开（ops 是默认值）",
          em["enabled"] is False and em["recipients"] == [] and em.get("next_at") is None)
    r = c.post("/api/email/settings", json={"enabled": True, "mode": "daily",
                                             "daily_time": "09:00", "recipients": "ops2@x.com"})
    check("ops 保存自己的邮件设置", r.status_code == 200
          and r.get_json()["recipients"] == ["ops2@x.com"])

    # 忘记密码：邮箱验证码（mock SMTP，不联网）
    import re as _re
    from hl import mailer as _mailer
    captured2 = []

    class FakeSMTP2(object):
        def __init__(self, host, port, timeout=30):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, u, p):
            pass

        def sendmail(self, frm, to, msg):
            captured2.append((frm, tuple(to), msg))

    import smtplib as _sm
    _o_ssl, _o_smtp = _sm.SMTP_SSL, _sm.SMTP
    _sm.SMTP_SSL = FakeSMTP2
    _sm.SMTP = FakeSMTP2
    _smtp_env_keep = {k: os.environ.get(k) for k in ("HL_SMTP_HOST", "HL_SMTP_USER",
                                                     "HL_SMTP_PASS", "HL_SMTP_FROM")}
    os.environ.update({"HL_SMTP_HOST": "smtp.test", "HL_SMTP_USER": "bot@test.com",
                       "HL_SMTP_PASS": "x", "HL_SMTP_FROM": "bot@test.com"})
    _orig_hook = A.app.extensions["hl_forgot_hooks"]["send_code"]
    _codes = []
    A.app.extensions["hl_forgot_hooks"]["send_code"] = (
        lambda email, username, code, ttl_minutes=10:
        (_codes.append(code), _orig_hook(email, username, code, ttl_minutes=ttl_minutes)))
    try:
        r = c.post("/api/forgot", json={"username": "ops"})
        check("发送验证码（发往用户邮箱）", r.status_code == 200 and r.get_json()["ok"] is True
              and captured2 and captured2[-1][1] == ("ops2@x.com",), str(r.get_json()))
        check("邮件正文含验证码", bool(_codes) and len(_codes[-1]) == 6
              and _codes[-1].isdigit(), str(_codes))
        code = _codes[-1] if _codes else "000000"
        r = c.post("/api/reset", json={"username": "ops", "code": "000000",
                                       "password": "newpass12345"})
        check("验证码错 → 400", r.status_code == 400)
        r = c.post("/api/reset", json={"username": "ops", "code": code,
                                       "password": "newpass12345"})
        check("验证码对 → 重置成功", r.status_code == 200 and r.get_json()["ok"] is True)
        c.post("/logout")
        r = c.post("/login", data={"username": "ops", "password": "newpass12345"})
        check("用新密码能登录", r.status_code == 303)
        r = c.post("/api/reset", json={"username": "ops", "code": code,
                                       "password": "again12345"})
        check("验证码只能用一次", r.status_code == 400)
    finally:
        A.app.extensions["hl_forgot_hooks"]["send_code"] = _orig_hook
        _sm.SMTP_SSL, _sm.SMTP = _o_ssl, _o_smtp
        for _k, _v in _smtp_env_keep.items():
            if _v is None:
                os.environ.pop(_k, None)
            else:
                os.environ[_k] = _v

    print("[自助注册 / 注销账号]")
    ADDR_D = "0x" + "d" * 40
    c.post("/logout")
    r = c.get("/register")
    check("注册页免登录可打开", r.status_code == 200 and "注册" in r.data.decode("utf-8"))
    r = c.post("/register", data={"username": "ops", "password": "somepass123",
                                  "password2": "somepass123", "email": "ops@x.com"})
    check("用户名已存在 → 400", r.status_code == 400, str(r.status_code))
    r = c.post("/register", data={"username": "newbie", "password": "newbiepass1",
                                  "password2": "badpass123", "email": "newbie@x.com"})
    check("两次密码不一致 → 400", r.status_code == 400)
    r = c.post("/register", data={"username": "newbie", "password": "newbiepass1",
                                  "password2": "newbiepass1", "email": "newbie@x.com",
                                  "display_name": "新同学"})
    check("自助注册成功并自动登录", r.status_code == 303
          and "hl_sess" in r.headers.get("Set-Cookie", ""), str(r.status_code))
    check("注册用户为普通角色", (A.STORE.get_user("newbie") or {}).get("role") == "user")
    r = c.post("/api/accounts", json={"address": ADDR_D, "label": "newbie 独有"})
    check("注册用户添加自己的地址", r.status_code == 200
          and any(a["address"] == ADDR_D for a in r.get_json()["accounts"]))
    r = c.post("/api/accounts", json={"address": ADDR, "label": "newbie 视角"})
    check("注册用户也能共享已有地址", r.status_code == 200
          and r.get_json().get("shared") is True, str(r.get_json()))
    A.STORE.save_fills(ADDR_D, [{"coin": "ETH", "px": "10", "sz": "1", "side": "B",
                                "dir": "Open Long", "closedPnl": "0", "fee": "0",
                                "time": 1770000000000, "tid": 990001, "hash": "0x990001"}])
    check("独有地址已有数据", A.STORE.count_fills(ADDR_D) == 1)
    r = c.post("/api/deregister", json={"password": "wrong-password"})
    check("注销密码错 → 403 且不删号", r.status_code == 403
          and A.STORE.get_user("newbie") is not None, str(r.get_json()))
    r = c.post("/api/deregister", json={"password": "newbiepass1"})
    check("注销成功", r.status_code == 200 and r.get_json().get("ok") is True, str(r.get_json()))
    check("注销后账号与痕迹清除", A.STORE.get_user("newbie") is None
          and A.STORE.get_setting("email_report:newbie") is None)
    check("注销后独有地址连带清除", A.STORE.get_account(ADDR_D) is None
          and A.STORE.count_fills(ADDR_D) == 0)
    check("注销后共享地址留给他人", A.STORE.get_account(ADDR) is not None
          and [o["username"] for o in A.STORE.owners_of(ADDR)] == ["tester"])
    check("注销后会话失效", c.get("/api/report?address=" + ADDR).status_code == 401)
    check("注销后登录页有注册入口", "注册" in c.get("/login").data.decode("utf-8"))

    # 管理员收尾：重置/删除用户
    c.post("/login", data={"username": "tester", "password": "testpass123"})

    r = c.post("/api/users/ops/password", json={"password": "reset12345"})
    check("管理员重置用户密码", r.status_code == 200)
    r = c.delete("/api/users/tester")
    check("不能删除自己 → 400", r.status_code == 400)
    r = c.delete("/api/users/ops")
    check("管理员删除用户", r.status_code == 200
          and all(u["username"] != "ops" for u in r.get_json()["users"]))
    check("删除用户后账号消失", A.STORE.get_user("ops") is None)

    print("[退出登录]")
    r = c.post("/logout")
    check("退出登录 → 303", r.status_code == 303)
    check("退出后 API 再次被拒", c.get("/api/report?address=" + ADDR).status_code == 401)
    c.post("/login", data={"username": "tester", "password": "testpass123"})

    A.STORE.upsert_account(ADDR, "主力账户", owner="tester")
    A.STORE.upsert_account(ADDR_B, "波段账户", owner="tester")
    page = c.get("/").data.decode("utf-8")
    check("页面渲染地址簿按钮", 'data-address="0x' + "a" * 40 + '"' in page)
    check("页面带出别名", "主力账户" in page)
    check("页面无刷新按钮与自动刷新", 'id="rfn"' not in page and 'id="rf"' not in page
          and "自动刷新" not in page)
    check("页面含邮件报告面板", 'id="mailPanel"' in page and "邮件报告" in page)
    check("页面含系统设置面板", 'id="setPanel"' in page and "系统设置" in page)
    check("设置面板含注销入口", 'id="delMe"' in page and "注销" in page)
    check("设置面板不再有 SMTP/限速输入框（只读状态）",
          'id="smtpHost"' not in page and 'id="rateMs"' not in page
          and 'id="smtpStatus"' in page and 'id="rateStatus"' in page)
    check("多账户出现「全部」入口", 'data-all="1"' in page)
    A.STORE.delete_account(ADDR_B)

    print("[界面双语（中文 / English）]")
    def _body(html):  # 去掉 <script>（词典里中文键按设计会出现在注入的 JSON 里）
        return re.sub(r"<script[\s\S]*?</script>", "", html)

    ce = A.app.test_client()
    ce.set_cookie("hl_lang", "en")
    ce.post("/login", data={"username": "tester", "password": "testpass123"})
    page = ce.get("/").data.decode("utf-8")
    check("英文首页标题", "Hyperliquid Trading Analytics" in page)
    check("英文首页 html lang=en", '<html lang="en">' in page)
    check("英文首页正文无中文", "地址簿" not in _body(page) and "净盈亏" not in _body(page))
    check("英文首页注入词典与语言标记", "window.HL_I18N" in page and '"Net PnL"' in page
          and 'window.HL_LANG = "en"' in page)
    check("英文首页切回中文按钮", 'id="langBtn"' in page and ">中文<" in page)

    ce.get("/logout")
    page = ce.get("/login").data.decode("utf-8")
    check("英文登录页", "Sign in · Hyperliquid Trading Analytics" in page
          and "Create your own account" in page)
    page = ce.get("/forgot").data.decode("utf-8")
    check("英文找回密码页", "Forgot password · Hyperliquid Trading Analytics" in page)
    page = ce.get("/register").data.decode("utf-8")
    check("英文注册页", "Create account · Hyperliquid" in page and "注册" not in _body(page))

    # 默认（无 Cookie）是中文
    cz = A.app.test_client()
    page = cz.get("/login").data.decode("utf-8")
    check("默认中文登录页", "登录 · Hyperliquid 交易分析" in page and '<html lang="zh-CN">' in page)

    # /lang/<code> 写 Cookie 并跳回来源页
    cl = A.app.test_client()
    r = cl.get("/lang/en", headers={"Referer": "/login"})
    check("/lang/en 重定向回来源页", r.status_code in (301, 302, 303)
          and r.headers.get("Location") == "/login",
          "%s %s" % (r.status_code, r.headers.get("Location")))
    sc = r.headers.get("Set-Cookie", "")
    check("/lang/en 写一年 Cookie", "hl_lang=en" in sc and "31536000" in sc, sc)
    check("Cookie 生效", "Sign in" in cl.get("/login").data.decode("utf-8"))
    cl.get("/lang/zh")
    check("切回中文生效", "登录" in cl.get("/login").data.decode("utf-8"))

    # 服务端报错信息也跟着语言走
    r = cl.post("/login", data={"username": "tester", "password": "wrong-password"})
    check("中文登录失败报错", r.status_code == 401 and "账号或密码不正确" in r.get_data(as_text=True))
    r = ce.post("/login", data={"username": "tester", "password": "wrong-password-2"})
    check("英文登录失败报错", r.status_code == 401
          and "Incorrect username or password" in r.get_data(as_text=True))

    # 外部 Referer 安全回退到首页（单独用客户端，避免改掉上面的语言 Cookie）
    r = A.app.test_client().get("/lang/en", headers={"Referer": "https://evil.example.com/x"})
    check("外部 Referer 回首页", r.headers.get("Location") == "/", r.headers.get("Location"))


    print("[前端渲染（同一套 JS 代码导出快照）]")
    if not _which("node"):
        print("  - 跳过：未安装 node")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "report.json")
            out = os.path.join(tmp, "snapshot.html")
            with open(src, "w", encoding="utf-8") as fh:
                json.dump(report_fixture(), fh, ensure_ascii=False)
            proc = subprocess.run(["node", os.path.join(ROOT, "tools", "snapshot.js"), src, out],
                                  capture_output=True, text=True, timeout=120)
            check("快照生成成功", proc.returncode == 0, proc.stderr.strip()[:200])
            if proc.returncode == 0:
                html = open(out, encoding="utf-8").read()
                check("渲染出图表", html.count("<svg") >= 4, str(html.count("<svg")))
                check("渲染出表格", html.count("<table") >= 5, str(html.count("<table")))
                check("无 NaN/undefined 泄漏", "NaN" not in html and "undefined" not in html)
                check("已去掉交易时段分布", "交易时段分布" not in html)
                check("已去掉各子账户走势", "各子账户走势" not in html)
                check("已去掉最大回撤", "最大回撤" not in html)

    print()
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "、".join(FAILED)))
        return 1
    print("全部通过")
    return 0


def _which(cmd):
    from shutil import which
    return which(cmd)


if __name__ == "__main__":
    sys.exit(main())