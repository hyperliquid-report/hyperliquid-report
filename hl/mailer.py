# -*- coding: utf-8 -*-
"""邮件报告：报告 HTML 渲染、SMTP 发送、每位用户的报告订阅设置。

配置只有两个入口，职责不重叠：
- SMTP 发件账号：**只在配置文件**（config.env / 环境变量的 HL_SMTP_*）里，页面上只看不改；
- 邮件报告设置（是否发、频率、时间、收件人）：每个用户自己的业务设置，存
  hl_settings.email_report:<用户名>，在「邮件报告」面板里改。
"""

import json
import logging
import os
import re
import smtplib
import threading
from datetime import datetime, timedelta
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid

log = logging.getLogger("hl.mail")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

DEFAULTS = {
    "enabled": False,          # 是否启用定时发送
    "mode": "daily",           # daily = 每天定时 | interval = 每隔 N 小时
    "daily_time": "08:30",     # 每天定时模式的发送时间（按报告时区）
    "interval_hours": 6,       # 间隔模式的周期（小时）
    "recipients": [],          # 收件邮箱
    "since": None,             # 报告起始日期；None = 服务端默认
    "addresses": [],           # 报告地址；空列表 = 地址簿全部账户
    "tz": 8,                   # 报告时区（daily_time 按它解释）
    # ---- 运行状态（由后台线程维护，保存设置时会尽量保留）----
    "last_sent": None,
    "next_at": None,
    "last_error": None,
    "sent_count": 0,
}

_FILE_LOCK = threading.RLock()  # 可重入：update() 持锁调用 write()


# ---------------------------------------------------------------- SMTP 配置
class SmtpConfig(object):
    """SMTP 参数：只从配置文件（环境变量 / config.env 的 HL_SMTP_*）读，不再读数据库。"""

    def __init__(self, data=None):
        # data 参数仅为兼容旧调用保留，实际一律以环境变量为准
        self.host = os.getenv("HL_SMTP_HOST", "").strip()
        self.user = os.getenv("HL_SMTP_USER", "").strip()
        self.password = os.getenv("HL_SMTP_PASS", "")
        self.sec = (os.getenv("HL_SMTP_SEC", "ssl") or "ssl").strip().lower()
        if self.sec not in ("ssl", "starttls", "none"):
            self.sec = "ssl"
        default_port = 587 if self.sec == "starttls" else 465
        try:
            self.port = int(os.getenv("HL_SMTP_PORT") or default_port)
        except (TypeError, ValueError):
            self.port = default_port
        self.sender = os.getenv("HL_SMTP_FROM", "").strip() or self.user
        self.name = os.getenv("HL_SMTP_NAME", "Hyperliquid 看板").strip() or "Hyperliquid 看板"

    @property
    def configured(self):
        return bool(self.host and self.user and self.sender)

    @property
    def safe_desc(self):
        if not self.configured:
            return "未配置"
        return "%s:%d（%s，发件人 %s）" % (self.host, self.port, self.sec, self.sender)


ENV_SMTP_VARS = ("HL_SMTP_HOST", "HL_SMTP_PORT", "HL_SMTP_USER", "HL_SMTP_PASS",
                 "HL_SMTP_SEC", "HL_SMTP_FROM", "HL_SMTP_NAME")

# 只读提示：配置只认配置文件，页面不再提供保存入口
SMTP_CONFIG_HINT = ("SMTP 只在配置文件（config.env 的 HL_SMTP_*）里设置，"
                    "页面上只能查看；改完配置后重启服务生效。")


def env_smtp_configured():
    """配置文件（config.env / 环境变量）里是否提供了 SMTP。"""
    return bool(os.getenv("HL_SMTP_HOST", "").strip())


def smtp_config(store=None):
    """SMTP 参数，唯一来源是配置文件（HL_SMTP_*）；store 参数仅为兼容旧调用。"""
    return SmtpConfig()


def smtp_view(store=None):
    """给前端的 SMTP 视图：包含字段，但绝不回传密码；只读。"""
    cfg = SmtpConfig()
    return {"host": cfg.host, "port": cfg.port, "user": cfg.user,
            "from": cfg.sender, "name": cfg.name, "sec": cfg.sec,
            "configured": cfg.configured,
            "has_secret": bool(cfg.password),
            "desc": cfg.safe_desc,
            "locked": True,
            "source": "config" if cfg.host else "none",
            "hint": SMTP_CONFIG_HINT}


def save_smtp(store, payload):
    """已下线：SMTP 只能写在配置文件里，页面不再提供保存入口。"""
    raise ValueError(SMTP_CONFIG_HINT)


# ---------------------------------------------------------------- 校验工具
def split_emails(raw):
    """把用户输入拆成邮箱列表（逗号 / 分号 / 空格分隔，中英文标点都认）。"""
    if not raw:
        return []
    if isinstance(raw, str):
        raw = re.split(r"[,;\s，；]+", raw)
    out, seen = [], set()
    for item in raw:
        item = (item or "").strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            out.append(item)
    return out


def validate_recipients(emails):
    bad = [e for e in emails if not _EMAIL_RE.match(e)]
    if bad:
        raise ValueError("邮箱格式不对：%s" % "、".join(bad[:3]))
    if len(emails) > 20:
        raise ValueError("收件人最多 20 个")
    return emails


def _clean_settings(payload):
    """把前端提交的设置整理成安全结构；非法值直接抛错。"""
    mode = payload.get("mode") or "daily"
    if mode not in ("daily", "interval"):
        raise ValueError("mode 只能是 daily 或 interval")
    daily_time = str(payload.get("daily_time") or "08:30").strip()
    m = re.match(r"^(\d{1,2}):(\d{2})$", daily_time)
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("发送时间格式不对，应为 HH:MM")
    daily_time = "%02d:%02d" % (int(m.group(1)), int(m.group(2)))
    try:
        hours = int(payload.get("interval_hours") or 6)
    except (TypeError, ValueError):
        raise ValueError("间隔小时数必须是整数")
    if not 1 <= hours <= 168:
        raise ValueError("间隔小时数应在 1 ~ 168 之间")
    recipients = validate_recipients(split_emails(payload.get("recipients")))
    if payload.get("enabled") and not recipients:
        raise ValueError("启用定时发送前先填至少一个收件邮箱")
    since = payload.get("since") or None
    if since and not re.match(r"^\d{4}-\d{2}-\d{2}$", str(since)):
        raise ValueError("起始日期格式不对，应为 YYYY-MM-DD")
    addresses = split_emails(payload.get("addresses") or [])
    out = dict(DEFAULTS)
    out.update({
        "enabled": bool(payload.get("enabled")),
        "mode": mode,
        "daily_time": daily_time,
        "interval_hours": hours,
        "recipients": recipients,
        "since": since,
        "addresses": addresses,
        "tz": payload.get("tz") if payload.get("tz") in (0, 8, -5, 1) else 8,
    })
    return out


# ---------------------------------------------------------------- 设置存取
class SettingsStore(object):
    """旧版 settings 文件读写，仅作兼容保留；主流程已改用 DbSettingsStore（设置存库）。"""

    def __init__(self, path):
        self.path = path

    def read(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return dict(DEFAULTS)
        except Exception as exc:  # noqa: BLE001
            log.warning("邮件设置文件损坏，忽略：%s", exc)
            return dict(DEFAULTS)
        if not isinstance(data, dict):
            return dict(DEFAULTS)
        out = dict(DEFAULTS)
        for key in DEFAULTS:
            if key in data:
                out[key] = data[key]
        return out

    def write(self, settings):
        tmp = self.path + ".tmp"
        with _FILE_LOCK:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(settings, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def update(self, **fields):
        with _FILE_LOCK:
            cur = self.read()
            cur.update(fields)
            self.write(cur)
        return cur


class DbSettingsStore(object):
    """邮件报告设置存数据库；多用户版每人一份：key = email_report:<用户名>。read 永不抛错。"""

    def __init__(self, store, key=None):
        self.store = store
        self.key = key or "email_report"

    def read(self):
        try:
            data = self.store.get_setting(self.key, {}) if self.store else {}
        except Exception as exc:  # noqa: BLE001
            log.warning("读取邮件设置失败，用默认值：%s", exc)
            data = {}
        if not isinstance(data, dict):
            data = {}
        out = dict(DEFAULTS)
        for key in DEFAULTS:
            if key in data:
                out[key] = data[key]
        return out

    def write(self, settings):
        if self.store is None:
            raise RuntimeError("数据库未连接，无法保存邮件设置")
        with _FILE_LOCK:
            self.store.set_setting(self.key, settings)
        return settings

    def update(self, **fields):
        with _FILE_LOCK:
            cur = self.read()
            cur.update(fields)
            self.write(cur)
        return cur


def db_settings_store(store, key=None):
    """邮件设置仓库；不给 key 时是全局默认，给了用户名后是「email_report:<用户名>」。"""
    if key and not key.startswith("email_report"):
        key = "email_report:" + key
    return DbSettingsStore(store, key)


def settings_store(path=None):
    path = path or os.getenv(
        "HL_EMAIL_FILE",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "email_schedule.json"))
    return SettingsStore(path)


# ---------------------------------------------------------------- 发送
def _connect(cfg):
    if cfg.sec == "starttls":
        smtp = smtplib.SMTP(cfg.host, cfg.port, timeout=30)
        try:
            smtp.starttls()
        finally:
            pass
    elif cfg.sec == "none":
        smtp = smtplib.SMTP(cfg.host, cfg.port, timeout=30)
    else:
        smtp = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=30)
    if cfg.password:
        smtp.login(cfg.user, cfg.password)
    return smtp


def send_html(cfg, recipients, subject, html, text_fallback=None):
    """发送一封 HTML 邮件。成功返回 None，失败抛 MailError。"""
    if not cfg.configured:
        raise MailError("SMTP 未配置：请在配置文件 config.env 里写 HL_SMTP_HOST / HL_SMTP_USER / HL_SMTP_PASS")
    if not recipients:
        raise MailError("没有收件人")
    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header(cfg.name, "utf-8")), cfg.sender))
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.attach(MIMEText(text_fallback or "请用支持 HTML 的邮箱客户端查看本邮件。", "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    try:
        with _connect(cfg) as smtp:
            smtp.sendmail(cfg.sender, recipients, msg.as_string())
    except MailError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise MailError("SMTP 发送失败：%s" % exc)
    return len(recipients)


class MailError(Exception):
    pass


# ---------------------------------------------------------------- 报告邮件渲染
def _esc(v):
    return (str(v if v is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _usd(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    sign = "-" if v < 0 else ""
    return "%s$%s" % (sign, format(abs(v), ",.2f"))


def _k(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "—"
    sign = "-" if v < 0 else ""
    a = abs(v)
    if a >= 1e9:
        return "%s$%.2fB" % (sign, a / 1e9)
    if a >= 1e6:
        return "%s$%.2fM" % (sign, a / 1e6)
    if a >= 1e3:
        return "%s$%.1fK" % (sign, a / 1e3)
    return "%s$%d" % (sign, round(a))


def _pct(v, nd=1):
    try:
        return ("%." + str(nd) + "f%%") % float(v)
    except (TypeError, ValueError):
        return "—"


def _color(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return "#444"
    return "#1a7f37" if v > 0 else ("#c62828" if v < 0 else "#444")


def _svg_line(points, w=860, h=220, color="#2563eb", zero_line=True):
    """points: [(date_str, value)] → 简单折线 SVG（邮件里静态展示）。"""
    vals = []
    for _, v in points:
        try:
            vals.append(float(v))
        except (TypeError, ValueError):
            return ""
    if len(vals) < 2:
        return ""
    pl, pr, pt, pb = 74, 20, 24, 34
    iw, ih = w - pl - pr, h - pt - pb
    vmin, vmax = min(min(vals), 0.0), max(max(vals), 0.0)
    if vmax - vmin < 1e-9:
        vmax = vmin + 1
    n = len(vals)

    def X(i):
        return pl + iw * i / (n - 1)

    def Y(v):
        return pt + ih * (1 - (v - vmin) / (vmax - vmin))

    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" '
             'width="100%%" style="max-width:%dpx;font-family:Arial,sans-serif">' % (w, h, w)]
    for k in range(5):
        v = vmin + (vmax - vmin) * k / 4
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#e5e7eb" stroke-width="1"/>'
                     % (pl, Y(v), pl + iw, Y(v)))
        parts.append('<text x="%d" y="%.1f" fill="#6b7280" font-size="11" text-anchor="end">%s</text>'
                     % (pl - 6, Y(v) + 4, _k(v)))
    if zero_line and vmin < 0 < vmax:
        parts.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="#9ca3af" '
                     'stroke-dasharray="4 4"/>' % (pl, Y(0), pl + iw, Y(0)))
    pts = " ".join("%.1f,%.1f" % (X(i), Y(v)) for i, v in enumerate(vals))
    area = "M %.1f,%.1f " % (X(0), Y(vmin)) + \
           " ".join("L %.1f,%.1f" % (X(i), Y(v)) for i, v in enumerate(vals)) + \
           " L %.1f,%.1f Z" % (X(n - 1), Y(vmin))
    parts.append('<path d="%s" fill="%s" fill-opacity="0.12"/>' % (area, color))
    parts.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="2"/>' % (pts, color))
    last = vals[-1]
    parts.append('<circle cx="%.1f" cy="%.1f" r="3" fill="%s"/>' % (X(n - 1), Y(last), color))
    parts.append('<text x="%.1f" y="%.1f" fill="%s" font-size="12" text-anchor="end" '
                 'font-weight="bold">%s</text>' % (X(n - 1) - 4, Y(last) - 8, color, _usd(last)))
    for idx, anchor in ((0, "start"), (n // 2, "middle"), (n - 1, "end")):
        parts.append('<text x="%.1f" y="%d" fill="#6b7280" font-size="11" '
                     'text-anchor="%s">%s</text>' % (X(idx), h - 10, anchor, _esc(points[idx][0])))
    parts.append("</svg>")
    return "".join(parts)


_TH = 'style="border:1px solid #e5e7eb;padding:6px 10px;font-size:12px;color:#6b7280;text-align:left"'
_TD = 'style="border:1px solid #e5e7eb;padding:6px 10px;font-size:13px"'


def _table(headers, rows):
    out = ['<table style="border-collapse:collapse;margin:8px 0 16px;width:100%;max-width:860px">']
    out.append("<tr>" + "".join("<th %s>%s</th>" % (_TH, _esc(x)) for x in headers) + "</tr>")
    for row in rows:
        tds = []
        for cell in row:
            if isinstance(cell, dict):
                tds.append('<td %s style="color:%s">%s</td>' % (_TD, cell.get("color", "#333"),
                                                                _esc(cell.get("text", ""))))
            else:
                tds.append("<td %s>%s</td>" % (_TD, _esc(cell)))
        out.append("<tr>" + "".join(tds) + "</tr>")
    out.append("</table>")
    return "".join(out)


def render_report_email(d, base_url=None):
    """把 /api/report 的 JSON 渲染成邮件用的 HTML（浅色、内联样式、表格为主）。"""
    s = d.get("stats") or {}
    ac = d.get("account") or {}
    period = d.get("period") or {}
    style = """
    <style>
      body{margin:0;padding:24px;background:#f6f7f9;color:#333;
           font-family:-apple-system,'Segoe UI',Arial,sans-serif}
      .wrap{max-width:900px;margin:0 auto;background:#fff;border-radius:12px;
            border:1px solid #e5e7eb;padding:24px 28px}
      h1{font-size:18px;margin:0 0 4px}
      h2{font-size:14px;margin:26px 0 6px;color:#111}
      .meta{font-size:12px;color:#6b7280;margin-bottom:18px}
      .kpi td{padding:8px 14px}
      .foot{font-size:11px;color:#9ca3af;margin-top:24px;line-height:1.6}
      .warn{font-size:12px;color:#92400e;background:#fef3c7;border:1px solid #fde68a;
            border-radius:6px;padding:8px 12px;margin:6px 0}
    </style>"""
    head = "<h1>Hyperliquid 交易分析报告</h1><div class=\"meta\">%s ~ %s　|　生成于 %s（UTC+%s）　|　%s</div>" % (
        _esc(period.get("first") or "—"), _esc(period.get("last") or "—"),
        _esc(d.get("generated_at") or "—"), _esc(d.get("tz", 8)),
        _esc(d.get("address_text") or ""))

    kpi = _table(
        ["净盈亏", "毛已实现", "手续费", "资金费", "成交额", "笔数", "胜率", "盈亏比", "总资产", "可用余额"],
        [[{"text": _usd(s.get("net_pnl")), "color": _color(s.get("net_pnl"))},
          {"text": _usd(s.get("realized_pnl")), "color": _color(s.get("realized_pnl"))},
          _usd(s.get("fee")), _usd(s.get("funding")), _k(s.get("volume")),
          s.get("fills", "—"),
          _pct(s.get("win_rate")),
          ("%.2f" % s["payoff"]) if s.get("payoff") else "—",
          _usd(ac.get("total_assets")), _usd(ac.get("avail"))]])
    kpi = kpi.replace("<table", '<table class="kpi"', 1)

    body = ["<h2>概览</h2>", kpi]

    curves = []
    cum = d.get("cum") or []
    if len(cum) >= 2:
        body.append("<h2>累计净盈亏</h2>")
        curves.append(_svg_line(cum, color="#2563eb"))
    assets = d.get("assets_curve") or []
    if len(assets) >= 2:
        body.append("<h2>总资产（按当前总资产反推，未剔除出入金）</h2>")
        curves.append(_svg_line(assets, color="#7c3aed", zero_line=False))
    body.append('<div style="max-width:860px">%s</div>' % "".join(curves))

    accounts = d.get("accounts") or []
    if len(accounts) > 1:
        rows = []
        for a in sorted(accounts, key=lambda x: -((x.get("stats") or {}).get("net_pnl") or 0)):
            st = a.get("stats") or {}
            aac = a.get("account") or {}
            rows.append([_esc(a.get("label")), _usd(aac.get("total_assets")),
                         {"text": _usd(st.get("net_pnl")), "color": _color(st.get("net_pnl"))},
                         st.get("fills", "—"), _pct(st.get("win_rate")),
                         ("%.2f" % st["payoff"]) if st.get("payoff") else "—"])
        rows.append(["<b>合计</b>", _usd(ac.get("total_assets")),
                     {"text": _usd(s.get("net_pnl")), "color": _color(s.get("net_pnl"))},
                     s.get("fills", "—"), _pct(s.get("win_rate")),
                     ("%.2f" % s["payoff"]) if s.get("payoff") else "—"])
        body.append("<h2>子账户</h2>")
        body.append(_table(["账户", "总资产", "净盈亏", "笔数", "胜率", "PF"], rows))

    positions = d.get("positions") or []
    if positions:
        rows = [[_esc(p.get("account") or "") if len(accounts) > 1 else "",
                 _esc(p.get("coin")), _esc(p.get("side")), p.get("size", "—"),
                 p.get("entry", "—"), p.get("mark", "—"),
                 {"text": _usd(p.get("upnl")), "color": _color(p.get("upnl"))},
                 ("%dx" % p["leverage"]) if p.get("leverage") else "—",
                 _pct(p.get("liq_dist"))] for p in positions]
        headers = ["账户", "币种", "方向", "数量", "开仓价", "标记价", "未实现盈亏", "杠杆", "距强平"]
        if len(accounts) <= 1:
            headers = headers[1:]
            rows = [r[1:] for r in rows]
        body.append("<h2>当前持仓</h2>")
        body.append(_table(headers, rows))

    orders = d.get("orders") or []
    os_ = d.get("order_summary") or {}
    body.append("<h2>当前挂单</h2>")
    if os_.get("ok") is False and not orders:
        body.append('<p style="font-size:12px;color:#9ca3af">挂单接口本次未返回数据，无法确认是否有挂单。</p>')
    elif not orders:
        body.append('<p style="font-size:12px;color:#9ca3af">当前没有未成交的挂单。</p>')
    else:
        by_acc = os_.get("by_account") or []
        body.append('<p style="font-size:12px;color:#6b7280">共 %s 笔（买 %s / 卖 %s），'
                    '名义金额 %s%s</p>' % (
                        os_.get("n", len(orders)), os_.get("buy", "—"), os_.get("sell", "—"),
                        _usd(os_.get("notional")),
                        "。" + "；".join("%s %d 单" % (_esc(x.get("label")), x.get("n", 0))
                                         for x in by_acc) if by_acc else ""))
        rows = [[_esc(o.get("account") or "") if len(accounts) > 1 else "",
                 _esc(o.get("coin")),
                 _esc(o.get("side_cn") or ("买入" if o.get("side") == "B" else "卖出")),
                 _esc(o.get("type_cn") or "限价"), o.get("sz", "—"), o.get("limit_px", "—"),
                 _usd(o.get("notional"))] for o in orders[:12]]
        headers = ["账户", "币种", "方向", "类型", "数量", "委托价", "名义金额"]
        if len(accounts) <= 1:
            headers = headers[1:]
            rows = [r[1:] for r in rows]
        body.append(_table(headers, rows))
        if len(orders) > 12:
            body.append('<p style="font-size:12px;color:#9ca3af">仅列前 12 笔，共 %d 笔。</p>' % len(orders))

    warnings = d.get("warnings") or []
    if warnings:
        body.append("<h2>数据提示</h2>")
        for w in warnings:
            body.append('<div class="warn">%s</div>' % _esc(w))

    link = ""
    if base_url:
        link = ('<p style="font-size:13px;margin:20px 0 0">'
                '<a href="%s">打开交互看板</a></p>' % _esc(base_url))

    foot = ('<div class="foot">数据来自 Hyperliquid 公开 info 接口，仅供个人复盘参考，不构成投资建议。<br>'
            '本邮件由 Hyperliquid 交易分析看板自动发送%s。</div>') % (
        "，可在线上「邮件报告」面板调整频率与收件人" if base_url else "")

    return "<!doctype html><html><head><meta charset=\"utf-8\">%s</head><body>" \
           "<div class=\"wrap\">%s%s%s%s</div></body></html>" % (
               style, head, "".join(body), link, foot)


def render_test_email(cfg):
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    return """<!doctype html><html><head><meta charset="utf-8"></head>
<body style="font-family:Arial,sans-serif;color:#333">
<h2 style="font-size:16px">Hyperliquid 看板 · 测试邮件</h2>
<p style="font-size:13px">这是一封测试邮件，说明 SMTP 配置可用。</p>
<p style="font-size:12px;color:#6b7280">发件配置：%s<br>生成时间：%s</p>
</body></html>""" % (_esc(cfg.safe_desc), now)
