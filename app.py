#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hyperliquid 交易分析 · 动态 Web 服务（PostgreSQL 存储 + 增量同步）

路由
----
GET  /login                登录页（未登录访问任何页面都会跳到这里）
POST /login                校验账号密码，成功后写签名会话 Cookie
GET  /register             自助注册页（开放注册，HL_OPEN_REG=0 可关闭）
POST /register             创建自己的账号（角色 user，必须填邮箱），成功后自动登录
POST /api/deregister       注销自己：验证密码后清除本用户全部痕迹（需登录）
POST /logout               退出登录
GET  /                     看板页面（前端渲染，需登录）
GET  /api/report           增量同步 + 从库里取数分析，返回 JSON（需登录）
                            参数：address（可重复）/ addresses（逗号分隔）
                                 since=YYYY-MM-DD  tz=8  force=1（跳过缓存）
GET  /api/health           健康检查（唯一免登录接口，不含账户数据，含数据库连通性）
GET  /api/config           默认值（since / tz / 缓存 TTL / 最大账户数 / 存储信息 / 缓存与队列状态，需登录）
GET  /api/accounts         当前用户地址簿（多用户版，每人只看自己的；含入库笔数，需登录）
GET  /api/me               当前用户资料（用户名/显示名/邮箱/角色/账户数，需登录）
POST /api/me               修改自己的显示名与邮箱（需登录）
GET  /api/users            登录用户列表（需管理员）
POST /api/users            新增登录用户（需管理员）
POST /api/users/<名>/password  重置该用户密码（需管理员）
DELETE /api/users/<名>     删除登录用户（需管理员，不能删自己/最后一个管理员）
GET  /api/rate-limit       查看向 Hyperliquid 请求的限速参数（需管理员，只读，值来自配置）
POST /api/rate-limit       已下线，返回 409（限速只在配置文件 HL_API_RATE_MIN_MS）
GET  /api/smtp             查看发件 SMTP（需登录，只读，值来自配置文件 HL_SMTP_*）
POST /api/smtp             已下线，返回 409（SMTP 只在配置文件里配）
GET  /forgot               忘记密码页（报用户名 → 邮箱收验证码 → 重置密码）
POST /api/accounts         新增/修改账户 {address, label}（需登录；同一地址可多人共享，数据只存一份）
DELETE /api/accounts/<addr> 从本人地址簿移除；无人持有时才彻底清除数据（需登录）
POST /api/accounts/sync    立即增量同步（{address} 或全部，需登录；配了队列则入队由 worker 消费）
GET  /api/db/status        存储状态：驱动、schema 版本、表内行数（需登录）
GET  /api/email/settings   读取邮件报告设置（频率 / 收件人 / 运行状态，需登录）
POST /api/email/settings   保存邮件报告设置（需登录）
POST /api/email/test       发送测试邮件，验证 SMTP 连通性（需登录）
POST /api/email/send-now   立即生成并发送一封完整报告邮件（需登录）

存储
----
历史成交、资金费、账户快照、挂单与账户信息都存在外部 PostgreSQL：
第一次同步拉起始日期之后的全量，之后每次只补「游标 − 2 小时」到当前这一段。
连接串用环境变量 HL_DATABASE_URL（或分项 HL_PG_HOST/HL_PG_PORT/HL_PG_DB/
HL_PG_USER/HL_PG_PASSWORD/HL_PG_SSLMODE）。本地开发/自测可用 sqlite:///路径。
表结构在 hl/schema.py，也导出了一份 db/schema.sql 方便 DBA 单独建表。

邮件定时发送由后台线程负责（hl/scheduler.py）或 python3 -m hl.scheduler 独立进程；
发件 SMTP 只在配置文件（config.env 的 HL_SMTP_*）里配，收件人/频率是每个用户的
业务设置（存库，在页面「邮件报告」面板里改）。

配置入口
----
数据库、缓存、队列、发件邮箱、进程角色、对外访问（监听地址 / Cookie 安全 / 基础 URL）
全部只认配置文件：环境变量或项目根目录的 config.env（模板见 config.env.example）。
页面上不再提供任何基础设施配置的保存入口：
- SMTP：POST /api/smtp 已下线，GET /api/smtp 只读；
- 限速：POST /api/rate-limit 已下线，值来自 HL_API_RATE_MIN_MS；
- 开放注册：HL_OPEN_REG；时区/起始日/缓存 TTL/最大账户数：HL_TZ / HL_SINCE /
  HL_CACHE_TTL / HL_MAX_ACCOUNTS；进程角色：HL_QUEUE_WORKER / HL_EMAIL_SCHEDULER。

鉴权（多用户）
----
除登录页、初始化页、忘记密码页、静态资源与 /api/health 外，所有页面与 API 都要求先登录。
首次打开（库里没有账号）会自动跳到 /setup，在浏览器里创建管理员（含邮箱）；用户信息只存数据库。
管理员可以在「系统设置」里增删用户、重置密码；每个用户必须有自己的邮箱（收报告、找回密码
验证码），并且只看到/管理自己地址簿里的 Hyperliquid 账户；邮件报告设置也按用户分开存。

配置文件
--------
唯一需要写在服务器上的配置是数据库连接：环境变量 HL_DATABASE_URL，
或项目根目录的 config.env（KEY=VALUE，环境变量优先）。其余（账户、用户、SMTP、
邮件计划、会话密钥）全部存数据库。

运行
----
    pip install -r requirements.txt
    HL_DATABASE_URL=postgresql://user:pass@db-host:5432/hyperliquid python3 app.py
    # 生产：gunicorn -w 4 -k gthread --threads 8 -b 0.0.0.0:8000 app:app
"""

import logging
import os

from flask import Flask, jsonify, redirect, render_template, request

from hl import auth, db as hldb, i18n as hli18n, mailer, scheduler as email_scheduler
from hl import cache as hlcache
from hl import mq as hlmq
from hl import ratelimit as hlrate
from hl import worker as hlworker
from hl import store as hlst
from hl import sync as hlsync
from hl.client import HyperliquidError
from hl.config import ADDR_RE
from hl.service import ReportError, ReportService, StorageError

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_bootstrap_env():
    """只用于数据库连接等启动参数的配置文件；环境变量优先。"""
    for name in (os.getenv("HL_CONFIG_FILE"),
                 os.path.join(BASE_DIR, "config.env"),
                 os.path.join(BASE_DIR, ".env")):
        if not name or not os.path.isfile(name):
            continue
        try:
            with open(name, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    key, val = key.strip(), val.strip().strip('"').strip("'")
                    if key:
                        os.environ.setdefault(key, val)
        except OSError:
            continue
        break


_load_bootstrap_env()

DEFAULT_SINCE = os.getenv("HL_SINCE", "2026-09-18")
DEFAULT_TZ = int(os.getenv("HL_TZ", "8"))
CACHE_TTL = int(os.getenv("HL_CACHE_TTL", "60"))
MAX_ACCOUNTS = int(os.getenv("HL_MAX_ACCOUNTS", "10"))
AUTOLOAD = os.getenv("HL_AUTOLOAD", "1") != "0"

logging.basicConfig(
    level=os.getenv("HL_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("hl.app")

app = Flask(__name__)
app.config["JSON_AS_ASCII"] = False
app.config["JSON_SORT_KEYS"] = False

# --------------------------------------------------------------------- 存储
DB = None
STORE = None
SYNCER = None
RATE_LIMITER = None    # 全局 API 限速器（值来自配置文件 HL_API_RATE_MIN_MS）
CACHE = None           # 外部缓存（Redis/Valkey/Memcached，可选）
QUEUE = None           # 消息队列（Kafka/RabbitMQ/RocketMQ/Redis，可选）
WORKERS = []           # 应用内同步 worker 线程（配了队列才有）

_DSN = hldb.dsn_from_env()
if _DSN:
    try:
        DB = hldb.database_from_env()
        STORE = hlst.ReportStore(DB)
        # 5) 向 Hyperliquid 请求数据的总频率限制：只认配置文件 HL_API_RATE_MIN_MS
        RATE_LIMITER = hlrate.RateLimiter(hlrate.rate_from_env())
        log.info("API 限速：相邻请求最小间隔 %d ms（配置文件 HL_API_RATE_MIN_MS）",
                 RATE_LIMITER.min_interval_ms)
        SYNCER = hlsync.SyncEngine(STORE, rate_limiter=RATE_LIMITER)
        # 3) 外部缓存：HL_CACHE_URL 配了就用（Redis/Valkey/Memcached），没配只用进程内缓存
        CACHE = hlcache.cache_from_env()
        if CACHE is not None:
            log.info("外部缓存已启用：%s", CACHE.info().get("driver"))
        # 4) 消息队列：HL_QUEUE_URL 配了就削峰填谷，没配原地同步
        QUEUE = hlmq.queue_from_env()
        if QUEUE is not None:
            log.info("消息队列已启用：%s", QUEUE.info().get("driver"))
        log.info("数据存储就绪：%s（schema v%d，登录用户 %d 个）",
                 DB.safe_dsn, DB.schema_version(), STORE.count_users())
    except Exception as exc:  # noqa: BLE001
        log.error("数据库初始化失败：%s", exc)
        DB = STORE = SYNCER = None
        if os.getenv("HL_DB_REQUIRED") == "1":
            raise
else:
    log.error("未配置数据库：历史数据、账户与用户都需要 PostgreSQL。"
              "请设 HL_DATABASE_URL=postgresql://user:pass@host:5432/hyperliquid"
              "（或写在 config.env；本地自测可用 sqlite:///绝对路径/hl.db）。")

# 鉴权：用户只存库；没有账号时自动进 /setup 初始化
user_store = auth.DbUserStore(STORE) if STORE is not None else None
auth_store = auth.init_app(app, store=user_store)
if STORE is not None and len(auth_store) == 0:
    log.info("数据库中还没有登录账号：打开页面会先进入初始化。")

def _queue_dispatcher(address, since_ms=None, label=None):
    """配了消息队列时的同步分发：入队即回，worker 消费时再限速出网（削峰填谷）。
    入队失败自动回落到原地同步，绝不丢任务。"""
    if QUEUE is None:
        return SYNCER.sync_account(address, since_ms=since_ms, label=label)
    ok = False
    try:
        ok = QUEUE.publish(hlmq.encode_job(address, label=label, since_ms=since_ms))
    except Exception as exc:  # noqa: BLE001
        log.warning("入队失败，回落原地同步 %s：%s", address, exc)
    if ok:
        import datetime as _dt
        return {"address": (address or "").strip().lower(), "label": label,
                "queued": True, "skipped": False,
                "added_fills": 0, "added_funding": 0,
                "stored_fills": STORE.count_fills(address),
                "stored_funding": STORE.count_funds(address),
                "requests": 0, "ranges": [],
                "error": None,
                "synced_at": _dt.datetime.now(_dt.timezone.utc).replace(
                    microsecond=0).isoformat()}
    return SYNCER.sync_account(address, since_ms=since_ms, label=label)


service = ReportService(ttl=CACHE_TTL, max_accounts=MAX_ACCOUNTS, store=STORE, syncer=SYNCER,
                        external_cache=CACHE,
                        dispatcher=_queue_dispatcher if QUEUE is not None else None)

# 消息队列的消费端：默认在应用内起后台 worker（HL_QUEUE_WORKER=0 关闭）；
# 生产多进程部署建议 python3 -m hl.worker 单独跑，出网请求集中限速。
if QUEUE is not None and os.getenv("HL_QUEUE_WORKER", "1") != "0" and SYNCER is not None:
    WORKERS = hlworker.start_workers(STORE, SYNCER, QUEUE, rate_limiter=RATE_LIMITER)

# 注销用户后清掉报告缓存（里面可能还有该用户的数据）
app.extensions["hl_deregister_hooks"] = {"clear_cache": service.clear_cache}

# 邮件报告：设置按用户存库（email_report:<用户名>）+ 后台定时线程（HL_EMAIL_SCHEDULER=0 可关闭）
# SMTP 只在配置文件里配置（HL_SMTP_*），初始化页与设置页都不再提供填写入口
app.extensions["hl_setup_flags"] = {"smtp_configured": mailer.env_smtp_configured()}


def _send_reset_code(email_to, username, code, ttl_minutes=10):
    """忘记密码：把验证码发到该用户自己的邮箱。"""
    cfg = mailer.smtp_config(STORE)
    html = ("<div style=\"font-family:sans-serif;font-size:15px;line-height:1.8\">"
            "<p><b>%s</b> 你好，</p>"
            "<p>你的密码重置验证码是：<b style=\"font-size:22px;letter-spacing:4px\">%s</b></p>"
            "<p>%d 分钟内有效，只用一次。如果不是你本人操作，忽略这封邮件即可。</p></div>"
            % (username, code, ttl_minutes))
    mailer.send_html(cfg, [email_to], "Hyperliquid 看板 · 密码重置验证码", html)


app.extensions["hl_forgot_hooks"] = {"send_code": _send_reset_code}

BASE_URL = os.getenv("HL_BASE_URL", "").strip()  # 邮件里“打开看板”的链接前缀，如 https://hl.example.com
email_sched = email_scheduler.create_scheduler(
    STORE, service, base_url=BASE_URL, smtp=lambda: mailer.smtp_config(STORE))
if os.getenv("HL_EMAIL_SCHEDULER", "1") != "0" and STORE is not None:
    email_sched.start()


# --------------------------------------------------------------------- 工具
# 界面语言：Cookie hl_lang > HL_DEFAULT_LANG；模板里 {{ t('中文') }}，JS 里 L('中文')
@app.context_processor
def _inject_lang():
    lang = hli18n.lang_from_request()
    return {"lang": lang, "t": lambda s: hli18n.t(s, lang),
            "i18n_json": hli18n.js_json(lang)}


@app.get("/lang/<code>")
def set_lang(code):
    """切换界面语言（登录页也能用）：写 Cookie 后回到来源页。"""
    lang = "en" if (code or "").lower() == "en" else "zh"
    target = request.referrer or "/"
    internal = target.startswith("/") and not target.startswith("//")
    if not internal and request.host_url:
        internal = target.startswith(request.host_url)
    if not internal:
        target = "/"
    resp = redirect(target)
    resp.set_cookie(hli18n.COOKIE, lang, max_age=365 * 86400, samesite="Lax",
                    secure=os.getenv("HL_COOKIE_SECURE", "0") == "1")
    return resp


def _user_accounts(username):
    """当前用户的地址簿（多用户版：每人只看自己的账户）。"""
    if STORE is None or not username:
        return []
    try:
        return STORE.list_accounts(owner=username)
    except Exception:  # noqa: BLE001
        log.exception("读取账户列表失败")
        return []


def _accounts_view(username):
    out = []
    for a in _user_accounts(username):
        out.append({
            "label": a.get("label"), "address": a.get("address"),
            "fills": int(a.get("fills") or 0), "funding": int(a.get("funding") or 0),
            "first_ms": a.get("first_ms"), "last_fill_ms": a.get("last_ms"),
            "cursor_ms": a.get("cursor_ms"),
            "last_sync_at": a.get("last_sync_at"),
            "last_sync_ok": a.get("last_sync_ok"),
            "last_error": a.get("last_error"),
        })
    return out


def _require_store():
    if STORE is None:
        return jsonify({"ok": False, "storage": service.storage_info(),
                        "error": "未配置数据库：请设置 HL_DATABASE_URL 后重启服务"}), 503
    return None


def _collect_addresses():
    """address 可重复出现，也支持 addresses=a,b 与别名 name=0x...。"""
    raw = list(request.args.getlist("address"))
    for chunk in request.args.getlist("addresses"):
        raw.extend([x for x in chunk.split(",") if x.strip()])
    return raw


@app.get("/")
def index():
    me = auth.current_user()
    accounts = [{"label": a.get("label"), "address": a.get("address")}
                for a in _user_accounts(me)]
    return render_template("index.html",
                           default_since=DEFAULT_SINCE,
                           default_tz=DEFAULT_TZ,
                           cache_ttl=CACHE_TTL,
                           accounts=accounts,
                           autoload=AUTOLOAD,
                           storage=service.storage_info(),
                           smtp=mailer.smtp_view(STORE))


def _infra_view():
    """缓存 / 队列 / 限速状态（给 /api/config 与健康检查用）。"""
    return {
        "cache": CACHE.info() if CACHE is not None else None,
        "queue": QUEUE.info() if QUEUE is not None else None,
        "worker": (WORKERS[0].view() if WORKERS else None),
        "rate_limit": RATE_LIMITER.view() if RATE_LIMITER is not None else None,
    }


@app.get("/api/config")
def api_config():
    return jsonify({"since": DEFAULT_SINCE, "tz": DEFAULT_TZ,
                    "cache_ttl": CACHE_TTL, "max_accounts": MAX_ACCOUNTS,
                    "accounts": _accounts_view(auth.current_user()), "autoload": AUTOLOAD,
                    "storage": service.storage_info(),
                    "infra": _infra_view(),
                    "open_register": os.getenv("HL_OPEN_REG", "1") != "0",
                    "needs_setup": auth.setup_needed(),
                    "smtp": mailer.smtp_view(STORE)})


@app.get("/api/report")
def api_report():
    addresses = _collect_addresses()
    since = request.args.get("since", DEFAULT_SINCE)
    try:
        tz = int(request.args.get("tz", DEFAULT_TZ))
    except ValueError:
        tz = DEFAULT_TZ
    force = request.args.get("force") == "1"

    if not addresses:
        return jsonify({"ok": False, "error": "请至少提供一个 address 参数"}), 400
    try:
        return jsonify(service.report(addresses, since=since, tz=tz, force=force))
    except ReportError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except StorageError as exc:
        return jsonify({"ok": False, "storage": service.storage_info(),
                        "error": str(exc)}), 503
    except HyperliquidError as exc:
        return jsonify({"ok": False, "error": "取数失败：%s" % exc}), 502
    except Exception as exc:  # noqa: BLE001
        log.exception("报告生成失败")
        return jsonify({"ok": False, "error": "服务异常：%s" % exc}), 500


@app.get("/api/health")
def api_health():
    connected = bool(DB and DB.ping())
    return jsonify({"ok": True, "cache_ttl": CACHE_TTL,
                    "db": {"configured": DB is not None,
                           "driver": DB.kind if DB else None,
                           "connected": connected},
                    "infra": _infra_view()})


# --------------------------------------------------------------------- 账户
@app.get("/api/accounts")
def api_accounts():
    bad = _require_store()
    if bad:
        return bad
    me = auth.current_user()
    return jsonify({"ok": True, "storage": service.storage_info(),
                    "accounts": _accounts_view(me)})


@app.post("/api/accounts")
def api_accounts_add():
    bad = _require_store()
    if bad:
        return bad
    me = auth.current_user()
    payload = request.get_json(silent=True) or {}
    addr = (payload.get("address") or "").strip()
    label = (payload.get("label") or "").strip()
    if not ADDR_RE.match(addr):
        return jsonify({"ok": False, "error": "地址格式不对：应为 0x 开头、共 42 位"}), 400
    if len(label) > 60:
        return jsonify({"ok": False, "error": "别名太长（最多 60 字）"}), 400
    try:
        created = STORE.upsert_account(addr, label or None, source="ui", owner=me)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        log.exception("保存账户失败")
        return jsonify({"ok": False, "error": "保存失败：%s" % exc}), 503
    owners = STORE.owners_of(addr)
    return jsonify({"ok": True, "created": created, "shared": len(owners) > 1,
                    "owners": len(owners), "accounts": _accounts_view(me)})


@app.delete("/api/accounts/<address>")
def api_accounts_delete(address):
    """从地址簿移除一个地址：解除本人归属；地址数据只有无人持有时才彻底清除。

    同一地址可被多个用户共享：别人还持有就只解除本人关系（released），
    谁都不持有了才物理删除该地址的成交/资金费/快照/挂单/游标（purged）。
    """
    bad = _require_store()
    if bad:
        return bad
    me = auth.current_user()
    addr = (address or "").strip()
    if not ADDR_RE.match(addr):
        return jsonify({"ok": False, "error": "地址格式不对"}), 400
    mine = [o.get("username") for o in STORE.owners_of(addr)]
    if me not in mine:
        return jsonify({"ok": False, "error": "该地址不在你的地址簿里"}), 404
    status = STORE.remove_account_from_owner(addr, me)
    service.clear_cache()
    return jsonify({"ok": True, "status": status, "purged": status == "purged",
                    "accounts": _accounts_view(me)})


@app.post("/api/accounts/sync")
def api_accounts_sync():
    bad = _require_store()
    if bad:
        return bad
    me = auth.current_user()
    payload = request.get_json(silent=True) or {}
    addr = (payload.get("address") or "").strip()
    if addr and not ADDR_RE.match(addr):
        return jsonify({"ok": False, "error": "地址格式不对"}), 400
    targets = [{"address": addr, "label": None}] if addr else [
        {"address": a["address"], "label": a["label"]} for a in _user_accounts(me)]
    if not targets:
        return jsonify({"ok": False, "error": "地址簿是空的，先添加一个账户"}), 400
    if QUEUE is not None:
        # 配了消息队列：入队交给 worker 消费（削峰填谷），本请求立即返回
        queued = 0
        for t in targets:
            if QUEUE.publish(hlmq.encode_job(t["address"], label=t["label"])):
                queued += 1
        return jsonify({"ok": True, "queued": queued,
                        "message": "已加入同步队列，后台 worker 会按限速节奏逐个同步",
                        "accounts": _accounts_view(me)})
    rows = []
    for t in targets:
        r = SYNCER.sync_account(t["address"], label=t["label"])
        rows.append({
            "label": t["label"], "address": t["address"],
            "added_fills": r["added_fills"], "added_funding": r["added_funding"],
            "stored_fills": r["stored_fills"], "requests": r["requests"],
            "skipped": r["skipped"], "error": r["error"],
        })
    return jsonify({"ok": True, "synced": rows,
                    "added_fills": sum(x["added_fills"] for x in rows),
                    "added_funding": sum(x["added_funding"] for x in rows),
                    "errors": sum(1 for x in rows if x["error"]),
                    "accounts": _accounts_view(me)})


@app.get("/api/db/status")
def api_db_status():
    bad = _require_store()
    if bad:
        return bad
    stats = STORE.stats()
    return jsonify({"ok": True, "storage": service.storage_info(),
                    "connected": DB.ping(), "stats": stats,
                    "accounts": _accounts_view(auth.current_user())})


# --------------------------------------------------------------------- 登录用户
def _users_view():
    me = auth.current_user()
    return [{"username": u["username"],
             "display_name": u.get("display_name") or u["username"],
             "email": u.get("email") or "",
             "role": u.get("role") or "admin",
             "last_login_at": u.get("last_login_at"),
             "is_self": u["username"] == me} for u in STORE.list_users()]


def _admin_guard():
    """要求当前登录用户是管理员；返回 (错误响应或 None, 当前用户名)。"""
    bad = _require_store()
    if bad:
        return bad, None
    me = auth.current_user()
    if not me:
        return (jsonify({"ok": False, "error": "未登录或会话已过期"}), 401), None
    row = STORE.get_user(me)
    if (row or {}).get("role") != "admin":
        return (jsonify({"ok": False, "error": "只有管理员可以管理登录用户"}), 403), me
    return None, me


@app.get("/api/me")
def api_me():
    """当前登录用户的资料（邮箱、角色、地址簿账户数）。"""
    if STORE is None:
        return jsonify({"ok": False, "error": "数据库未连接"}), 503
    me = auth.current_user()
    row = STORE.get_user(me) if me else None
    if not row:
        return jsonify({"ok": False, "error": "未登录或会话已过期"}), 401
    return jsonify({"ok": True,
                    "me": {"username": row["username"],
                           "display_name": row.get("display_name") or row["username"],
                           "email": row.get("email") or "",
                           "role": row.get("role") or "admin",
                           "accounts": len(_user_accounts(me)),
                           "last_login_at": row.get("last_login_at")}})


@app.post("/api/me")
def api_me_save():
    """改自己的显示名 / 邮箱（每个用户都必须有自己的邮箱）。"""
    if STORE is None:
        return jsonify({"ok": False, "error": "数据库未连接"}), 503
    me = auth.current_user()
    if not me or not STORE.get_user(me):
        return jsonify({"ok": False, "error": "未登录或会话已过期"}), 401
    payload = request.get_json(silent=True) or {}
    display = (payload.get("display_name") or "").strip()
    email = (payload.get("email") or "").strip()
    if not auth.valid_email(email):
        return jsonify({"ok": False, "error": "请填写有效的邮箱（用来接收报告和找回密码验证码）"}), 400
    other = STORE.find_user_by_email(email)
    if other and other["username"] != me:
        return jsonify({"ok": False, "error": "该邮箱已被其他账号使用"}), 400
    if len(display) > 60:
        return jsonify({"ok": False, "error": "显示名太长（最多 60 字）"}), 400
    if display:
        STORE.set_user_display(me, display)
    STORE.set_user_email(me, email)
    row = STORE.get_user(me)
    return jsonify({"ok": True,
                    "me": {"username": row["username"],
                           "display_name": row.get("display_name") or row["username"],
                           "email": row.get("email") or "",
                           "role": row.get("role") or "admin",
                           "accounts": len(_user_accounts(me)),
                           "last_login_at": row.get("last_login_at")}})


@app.get("/api/users")
def api_users():
    bad, _me = _admin_guard()
    if bad:
        return bad
    return jsonify({"ok": True, "users": _users_view(), "current": _me})


@app.post("/api/users")
def api_users_add():
    bad, me = _admin_guard()
    if bad:
        return bad
    payload = request.get_json(silent=True) or {}
    name = (payload.get("username") or "").strip()
    password = payload.get("password") or ""
    display = (payload.get("display_name") or "").strip()
    email = (payload.get("email") or "").strip()
    role = (payload.get("role") or "user").strip()
    if role not in ("admin", "user"):
        return jsonify({"ok": False, "error": "角色只能是 admin 或 user"}), 400
    try:
        auth_store = current_app_user_store()
        auth_store.create(name, password, display, email=email, role=role)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        log.exception("创建登录用户失败")
        return jsonify({"ok": False, "error": "创建失败：%s" % exc}), 503
    log.info("管理员 %s 新增登录用户 %s（%s）", me, name, role)
    return jsonify({"ok": True, "created": True, "users": _users_view()})


@app.post("/api/users/<username>/password")
def api_users_password(username):
    bad, me = _admin_guard()
    if bad:
        return bad
    name = (username or "").strip()
    if not STORE.get_user(name):
        return jsonify({"ok": False, "error": "用户不存在"}), 404
    password = (request.get_json(silent=True) or {}).get("password") or ""
    if len(password) < auth.MIN_PASSWORD:
        return jsonify({"ok": False, "error": "密码至少 %d 位" % auth.MIN_PASSWORD}), 400
    STORE.update_user_password(name, auth.hash_password(password))
    log.info("管理员 %s 重置了用户 %s 的密码", me, name)
    return jsonify({"ok": True, "users": _users_view()})


@app.delete("/api/users/<username>")
def api_users_delete(username):
    bad, me = _admin_guard()
    if bad:
        return bad
    name = (username or "").strip()
    if name == me:
        return jsonify({"ok": False, "error": "不能删除当前登录的账号"}), 400
    row = STORE.get_user(name)
    if not row:
        return jsonify({"ok": False, "error": "用户不存在"}), 404
    if (row.get("role") or "admin") == "admin":
        admins = [u for u in STORE.list_users() if (u.get("role") or "admin") == "admin"]
        if len(admins) <= 1:
            return jsonify({"ok": False, "error": "至少要保留一个管理员账号"}), 400
    STORE.delete_user(name)
    service.clear_cache()
    log.info("管理员 %s 删除了登录用户 %s", me, name)
    return jsonify({"ok": True, "users": _users_view()})


# --------------------------------------------------------------------- 限速
@app.get("/api/rate-limit")
def api_rate_limit_get():
    """查看当前对 Hyperliquid 的请求限速（需管理员；只读，值来自配置文件）。"""
    bad, _me = _admin_guard()
    if bad:
        return bad
    if RATE_LIMITER is None:
        return jsonify({"ok": False, "error": "限速器未初始化"}), 503
    view = RATE_LIMITER.view()
    view.update({"locked": True, "source": "config", "hint": hlrate.RATE_HINT})
    return jsonify({"ok": True, "rate_limit": view})


@app.post("/api/rate-limit")
def api_rate_limit_save():
    """已下线：限速只能写在配置文件里（HL_API_RATE_MIN_MS），页面不提供修改入口。"""
    bad, _me = _admin_guard()
    if bad:
        return bad
    return jsonify({"ok": False, "error": hlrate.RATE_HINT}), 409


# --------------------------------------------------------------------- 邮件报告
def current_app_user_store():
    return app.extensions.get("hl_auth", {}).get("store")


def _my_email_store():
    """当前用户自己的邮件报告设置（存 hl_settings.email_report:<用户名>）。"""
    return mailer.db_settings_store(STORE, auth.current_user())


def _settings_view(s):
    """给前端的设置视图（含运行状态，SMTP 密码不回传）。"""
    smtp = mailer.smtp_view(STORE)
    return {
        "ok": True,
        "enabled": s.get("enabled"),
        "mode": s.get("mode"),
        "daily_time": s.get("daily_time"),
        "interval_hours": s.get("interval_hours"),
        "recipients": s.get("recipients") or [],
        "since": s.get("since"),
        "addresses": s.get("addresses") or [],
        "tz": s.get("tz"),
        "smtp_configured": smtp["configured"],
        "smtp_from": smtp["from"] if smtp["configured"] else "",
        "smtp_desc": smtp["desc"],
        "smtp": smtp,
        "last_sent": s.get("last_sent"),
        "next_at": s.get("next_at"),
        "last_error": s.get("last_error"),
        "sent_count": s.get("sent_count"),
    }


@app.get("/api/smtp")
def api_smtp_get():
    bad = _require_store()
    if bad:
        return bad
    return jsonify({"ok": True, "smtp": mailer.smtp_view(STORE)})


@app.post("/api/smtp")
def api_smtp_save():
    """已下线：SMTP 只能写在配置文件里（HL_SMTP_*），页面不提供保存入口。"""
    bad = _require_store()
    if bad:
        return bad
    return jsonify({"ok": False, "error": mailer.SMTP_CONFIG_HINT}), 409


@app.get("/api/email/settings")
def api_email_settings():
    if STORE is None:
        return jsonify({"ok": False, "error": "数据库未连接"}), 503
    return jsonify(_settings_view(_my_email_store().read()))


@app.post("/api/email/settings")
def api_email_settings_save():
    if STORE is None:
        return jsonify({"ok": False, "error": "数据库未连接"}), 503
    es = _my_email_store()
    payload = request.get_json(silent=True) or {}
    try:
        clean = mailer._clean_settings(payload)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    old = es.read()
    clean["last_sent"] = old.get("last_sent")
    clean["next_at"] = old.get("next_at")
    clean["last_error"] = old.get("last_error")
    clean["sent_count"] = old.get("sent_count")
    # 关键参数变了就重算下次发送时间
    if (clean["mode"], clean["daily_time"], clean["interval_hours"], clean["enabled"]) != \
       (old.get("mode"), old.get("daily_time"), old.get("interval_hours"), old.get("enabled")):
        clean["next_at"] = None
        clean["last_sent"] = None  # 换频率后从新周期重新起算
    es.write(clean)
    # 保存后立即算出下次发送时间，前端马上能看到
    due = email_scheduler.next_send_time(clean)
    if due:
        clean["next_at"] = due.astimezone(
            email_scheduler._tz(clean.get("tz", 8))).isoformat()
        es.update(next_at=clean["next_at"])
    return jsonify(_settings_view(es.read()))


@app.post("/api/email/test")
def api_email_test():
    payload = request.get_json(silent=True) or {}
    raw_to = mailer.split_emails(payload.get("recipients"))
    if not raw_to:  # 面板没填收件人 → 用已保存设置里的，再不行用当前用户自己的邮箱
        raw_to = _my_email_store().read().get("recipients") or []
        if not raw_to:
            me_row = STORE.get_user(auth.current_user()) if STORE else None
            if me_row and me_row.get("email"):
                raw_to = [me_row["email"]]
    try:
        to = mailer.validate_recipients(raw_to)
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    cfg = mailer.smtp_config(STORE)
    try:
        mailer.send_html(cfg, to, "Hyperliquid 看板 · 测试邮件",
                         mailer.render_test_email(cfg))
        return jsonify({"ok": True,
                        "message": "已发到 %s（注意查收，含垃圾箱）" % ", ".join(to[:3])})
    except mailer.MailError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400


@app.post("/api/email/send-now")
def api_email_send_now():
    payload = request.get_json(silent=True) or {}
    try:
        settings = mailer._clean_settings(payload)
        if not settings["recipients"]:
            raise ValueError("请先填写收件邮箱")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    me = auth.current_user()
    me_row = STORE.get_user(me) if (STORE and me) else None
    es = _my_email_store()
    try:
        n = email_sched.build_and_send(settings, force=True, username=me,
                                       fallback_email=(me_row or {}).get("email"))
        es.update(last_error=None, last_sent=_now_iso(),
                  sent_count=int(es.read().get("sent_count") or 0) + 1)
        return jsonify({"ok": True, "message": "报告已发送给 %d 个收件人" % n})
    except mailer.MailError as exc:
        es.update(last_error=str(exc))
        return jsonify({"ok": False, "error": str(exc)}), 400
    except (ReportError, StorageError, HyperliquidError) as exc:
        return jsonify({"ok": False, "error": "报告生成失败：%s" % exc}), 502
    except Exception as exc:  # noqa: BLE001
        log.exception("报告邮件发送失败")
        es.update(last_error=str(exc))
        return jsonify({"ok": False, "error": "发送失败：%s" % exc}), 500


def _now_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


if __name__ == "__main__":
    host = os.getenv("HL_HOST", "127.0.0.1")
    port = int(os.getenv("HL_PORT", "8000"))
    app.run(host=host, port=port, debug=os.getenv("HL_DEBUG") == "1", threaded=True)