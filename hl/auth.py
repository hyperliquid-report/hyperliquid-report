#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""登录鉴权：账号密码存在数据库，签名会话 Cookie。

设计要点
--------
- 首次打开没有管理员时，会跳到 /setup 让你在浏览器里创建管理员账号（用户名 + 密码）；
  之后账号只有一份来源：数据库表 hl_users，不再读 users.json / 环境变量明文密码。
- 密码不落明文：只存 PBKDF2-HMAC-SHA256（20 万轮 + 每账号独立随机盐）的哈希串，
  格式 ``pbkdf2_sha256$200000$<salt_hex>$<hash_hex>``；校验用 hmac.compare_digest。
- 会话签名密钥也存在数据库 hl_settings（session_secret），多实例/多 worker 自动一致；
  可用环境变量 HL_SECRET_KEY 覆盖。
- 全局守卫：除登录页、初始化页、静态资源、健康检查外，所有页面和 /api/* 都要先登录。
- 同一 IP 连续 5 次密码错误锁定 300 秒；锁定期间即使密码正确也拒绝。
"""

import functools
import hmac
import logging
import os
import re
import secrets
import threading
import time
from hashlib import pbkdf2_hmac

from flask import (Blueprint, current_app, jsonify, redirect, render_template,
                   request, session, url_for)

log = logging.getLogger("hl.auth")

PBKDF2_ROUNDS = 200_000
HASH_PREFIX = "pbkdf2_sha256"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
MIN_PASSWORD = 8
RESET_CODE_TTL_MIN = 10


def valid_email(email):
    return bool(EMAIL_RE.match((email or "").strip()))


def _code_hash(code):
    import hashlib
    return hashlib.sha256(("hl-reset:" + (code or "")).encode("utf-8")).hexdigest()

bp = Blueprint("auth", __name__)


# ---------------------------------------------------------------------------
# 密码哈希
# ---------------------------------------------------------------------------
def hash_password(password, rounds=PBKDF2_ROUNDS):
    """生成可直接写进数据库的哈希串。"""
    if not password:
        raise ValueError("密码不能为空")
    salt = secrets.token_bytes(16)
    dk = pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return "%s$%d$%s$%s" % (HASH_PREFIX, rounds, salt.hex(), dk.hex())


def verify_password(stored, password):
    """校验密码；哈希串格式不对一律当作不匹配（不抛异常，避免登录页 500）。"""
    try:
        algo, rounds, salt_hex, hash_hex = (stored or "").split("$")
        if algo != HASH_PREFIX:
            return False
        dk = pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                         bytes.fromhex(salt_hex), int(rounds))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), hash_hex)


# ---------------------------------------------------------------------------
# 账号表（数据库）
# ---------------------------------------------------------------------------
class DbUserStore(object):
    """账号的唯一来源：hl_users 表。"""

    def __init__(self, store):
        self.store = store

    def __len__(self):
        return self.store.count_users() if self.store else 0

    def check(self, username, password):
        name = (username or "").strip()
        row = self.store.get_user(name) if (self.store and name) else None
        if not row:
            # 用户不存在也走一次哈希，避免用响应时间判断账号是否存在
            verify_password("pbkdf2_sha256$%d$%s$%s"
                            % (PBKDF2_ROUNDS, "00" * 16, "00" * 32), password)
            return False
        return verify_password(row.get("password_hash") or "", password)

    def label(self, username):
        row = self.store.get_user(username) if self.store else None
        return (row or {}).get("display_name") or username or ""

    def create(self, username, password, display_name=None, email=None, role="admin"):
        name = (username or "").strip()
        if not USERNAME_RE.match(name):
            raise ValueError("用户名只能包含字母、数字、_ . @ -，长度 1-64")
        if len(password or "") < MIN_PASSWORD:
            raise ValueError("密码至少 %d 位" % MIN_PASSWORD)
        email = (email or "").strip()
        if not valid_email(email):
            raise ValueError("请填写有效的邮箱（用来接收报告和找回密码验证码）")
        if self.store.get_user(name):
            raise ValueError("用户名已存在")
        if self.store.find_user_by_email(email):
            raise ValueError("该邮箱已被其他账号使用")
        return self.store.create_user(name, hash_password(password),
                                      (display_name or "").strip() or name, email, role)

    def change_password(self, username, old_password, new_password):
        row = self.store.get_user(username)
        if not row or not verify_password(row.get("password_hash") or "", old_password):
            raise ValueError("原密码不正确")
        if len(new_password or "") < MIN_PASSWORD:
            raise ValueError("新密码至少 %d 位" % MIN_PASSWORD)
        self.store.update_user_password(username, hash_password(new_password))
        return True

    def touch(self, username):
        try:
            self.store.touch_user_login(username)
        except Exception:  # noqa: BLE001
            log.exception("记录登录时间失败")

    def email_of(self, username):
        row = self.store.get_user(username) if self.store else None
        return (row or {}).get("email") or ""

    def role_of(self, username):
        row = self.store.get_user(username) if self.store else None
        return (row or {}).get("role") or "admin"


class LoginThrottle:
    """按 IP 记录密码错误次数：窗口内满 max_fails 次即锁定 lock_secs 秒。"""

    def __init__(self, max_fails=5, window=600, lock_secs=300):
        self.max_fails = max_fails
        self.window = window
        self.lock_secs = lock_secs
        self._state = {}
        self._lock = threading.Lock()

    def _entry(self, ip):
        now = time.time()
        ent = self._state.get(ip)
        if not ent or (now - ent["first"] > self.window and now >= ent["until"]):
            ent = {"fails": 0, "first": now, "until": 0.0}
            self._state[ip] = ent
        return ent

    def blocked_for(self, ip):
        with self._lock:
            ent = self._entry(ip)
            left = ent["until"] - time.time()
            return int(left) + 1 if left > 0 else 0

    def fail(self, ip):
        with self._lock:
            ent = self._entry(ip)
            ent["fails"] += 1
            if ent["fails"] >= self.max_fails:
                ent["until"] = time.time() + self.lock_secs
                ent["fails"] = 0
                ent["first"] = time.time()
                log.warning("IP %s 连续密码错误，锁定 %d 秒", ip, self.lock_secs)

    def reset(self, ip):
        with self._lock:
            self._state.pop(ip, None)


# ---------------------------------------------------------------------------
# 会话
# ---------------------------------------------------------------------------
def current_user():
    """当前登录用户名；会话过期或被改过返回 None。"""
    user = session.get("u")
    if not user:
        return None
    born = session.get("at") or 0
    hours = float(current_app.config.get("HL_SESSION_HOURS", 12))
    if time.time() - born > hours * 3600:
        session.clear()
        return None
    return user


def setup_needed():
    store = (current_app.extensions.get("hl_auth") or {}).get("store")
    return store is None or len(store) == 0


def require_login(view):
    """给单个视图用；全局守卫已覆盖大部分路由，这个用于明确表态。"""
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if current_user():
            return view(*args, **kwargs)
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "未登录或会话已过期，请重新登录"}), 401
        return redirect(url_for("auth.login", next=request.path))
    return wrapped


def _safe_next(target):
    """只接受站内相对路径，防开放重定向。"""
    if not target:
        return "/"
    if not target.startswith("/") or target.startswith("//") or target.startswith("\\"):
        return "/"
    if target.startswith("/login") or target.startswith("/setup"):
        return "/"
    return target


def _client_ip():
    # 反代场景取 X-Forwarded-For 第一段；不信任时可设 HL_TRUST_PROXY=0
    if os.getenv("HL_TRUST_PROXY", "1") != "0":
        fwd = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if fwd:
            return fwd
    return request.remote_addr or "?"


def _open_session(username):
    session.clear()
    session.permanent = True
    session["u"] = username
    session["at"] = int(time.time())


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    """首次初始化：库里还没有账号时创建管理员（之后这个页面自动失效）。"""
    store = current_app.extensions["hl_auth"]["store"]
    smtp_configured = bool((current_app.extensions.get("hl_setup_flags") or {})
                           .get("smtp_configured"))
    if store is None:
        return render_template("setup.html", error="数据库还没连接，请先配置 HL_DATABASE_URL 再刷新。",
                               username="admin", db_missing=True,
                               smtp_configured=smtp_configured), 503
    if len(store) > 0:
        return redirect(url_for("auth.login"))

    error = ""
    username = "admin"
    if request.method == "POST":
        username = (request.form.get("username") or "admin").strip()
        password = request.form.get("password") or ""
        confirm = request.form.get("password2") or ""
        display = (request.form.get("display_name") or "").strip()
        email = (request.form.get("email") or "").strip()
        try:
            if password != confirm:
                raise ValueError("两次输入的密码不一致")
            store.create(username, password, display, email=email, role="admin")
        except ValueError as exc:
            error = str(exc)
        else:
            _open_session(username)
            log.info("首次初始化完成，管理员账号：%s", username)
            return redirect("/", code=303)
    return render_template("setup.html", error=error, username=username,
                           db_missing=False, smtp_configured=smtp_configured), (400 if error else 200)


@bp.route("/login", methods=["GET", "POST"])
def login():
    store = current_app.extensions["hl_auth"]["store"]
    throttle = current_app.extensions["hl_auth"]["throttle"]
    nxt = _safe_next(request.values.get("next"))

    if store is None or len(store) == 0:
        return redirect(url_for("auth.setup"))

    if request.method == "POST":
        ip = _client_ip()
        wait = throttle.blocked_for(ip)
        username = (request.form.get("username") or "").strip()
        if wait:
            return render_template("login.html", error="尝试次数过多，请 %d 秒后再试" % wait,
                                   username=username, next=nxt), 429
        if store.check(username, request.form.get("password") or ""):
            throttle.reset(ip)
            _open_session(username)
            store.touch(username)
            log.info("登录成功 user=%s ip=%s", username, ip)
            return redirect(nxt, code=303)
        throttle.fail(ip)
        log.warning("登录失败 user=%r ip=%s", username, ip)
        return render_template("login.html", error="账号或密码不正确", username=username,
                               next=nxt), 401

    if current_user():
        return redirect(nxt)
    return render_template("login.html", error="", username="", next=nxt)


@bp.route("/register", methods=["GET", "POST"])
def register():
    """自助注册：任何人在登录页点「注册账号」就能创建自己的账号（角色 user）。

    - 开关：环境变量 HL_OPEN_REG（默认 1 开放；设 0 则只能由管理员建号）；
    - 必须填用户名 + 密码 + 自己的邮箱（收报告、找回密码验证码）；
    - 注册成功自动登录并进入看板。
    """
    store = current_app.extensions["hl_auth"]["store"]
    if store is None or store.store is None:
        return render_template("register.html", error="数据库还没连接，请先配置 HL_DATABASE_URL 再刷新。",
                               open_reg=True, db_missing=True), 503
    if os.getenv("HL_OPEN_REG", "1") == "0":
        return render_template("register.html",
                               error="本系统未开放自助注册，请联系管理员创建账号。",
                               open_reg=False, db_missing=False), 403
    if len(store) == 0:
        # 一个账号都没有：第一次使用走 /setup 建管理员
        return redirect(url_for("auth.setup"))

    error = ""
    username = ""
    email = ""
    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip()
        display = (request.form.get("display_name") or "").strip()
        password = request.form.get("password") or ""
        confirm = request.form.get("password2") or ""
        try:
            if password != confirm:
                raise ValueError("两次输入的密码不一致")
            store.create(username, password, display, email=email, role="user")
        except ValueError as exc:
            error = str(exc)
        else:
            _open_session(username)
            store.touch(username)
            log.info("自助注册成功 user=%s", username)
            return redirect("/", code=303)
    return render_template("register.html", error=error, username=username, email=email,
                           open_reg=True, db_missing=False), (400 if error else 200)


@bp.route("/api/deregister", methods=["POST"])
def api_deregister():
    """注销自己的账号：验证密码后，把本用户在系统里的全部信息与痕迹一并清除。

    - 删除登录信息、验证码、邮箱报告设置、地址簿归属；
    - 地址数据只有「所有用户都不再持有」时才连带清除（其余用户还要用）；
    - 成功后清会话并要求重新登录。
    """
    store = current_app.extensions["hl_auth"]["store"]
    user = current_user()
    if not user:
        return jsonify({"ok": False, "error": "未登录或会话已过期"}), 401
    if store is None or store.store is None:
        return jsonify({"ok": False, "error": "数据库未连接"}), 503
    payload = request.get_json(silent=True) or request.form.to_dict()
    password = payload.get("password") or ""
    if not store.check(user, password):
        return jsonify({"ok": False, "error": "密码不正确，注销操作已取消"}), 403
    row = store.store.get_user(user)
    if row and (row.get("role") or "admin") == "admin":
        admins = [u for u in store.store.list_users()
                  if (u.get("role") or "admin") == "admin"]
        if len(admins) <= 1:
            return jsonify({"ok": False,
                            "error": "你是系统里唯一的管理员，不能自行注销；请先由其他管理员删除或转交"}), 400
    purged_addresses = store.store.delete_user(user) or 0
    session.clear()
    # 通知应用层清缓存（报告缓存里可能还有该用户的数据）
    hook = (current_app.extensions.get("hl_deregister_hooks") or {}).get("clear_cache")
    if hook:
        try:
            hook()
        except Exception:  # noqa: BLE001
            log.exception("注销后清缓存失败")
    log.info("用户 %s 已注销账号（清除痕迹，连带清除无主地址 %d 个）", user, purged_addresses)
    return jsonify({"ok": True, "message": "账号已注销，相关数据已清除",
                    "purged_addresses": int(purged_addresses)})


@bp.route("/forgot", methods=["GET"])
def forgot():
    return render_template("forgot.html", error="", ok="")


@bp.route("/api/forgot", methods=["POST"])
def api_forgot():
    """第一步：报用户名或邮箱 → 往该用户的邮箱发 6 位验证码（10 分钟有效）。"""
    store = current_app.extensions["hl_auth"]["store"]
    if store is None or store.store is None:
        return jsonify({"ok": False, "error": "数据库未连接"}), 503
    payload = request.get_json(silent=True) or request.form.to_dict()
    who = (payload.get("username") or "").strip()
    if not who:
        return jsonify({"ok": False, "error": "请填用户名或邮箱"}), 400
    row = store.store.get_user(who) or store.store.find_user_by_email(who)
    if not row or not row.get("email"):
        # 不暴露账号是否存在
        return jsonify({"ok": True, "message": "如果账号存在，验证码已发往其邮箱"})
    code = "%06d" % (secrets.randbelow(1000000))
    store.store.save_reset_code(row["username"], _code_hash(code),
                                ttl_minutes=RESET_CODE_TTL_MIN)
    hook = (current_app.extensions.get("hl_forgot_hooks") or {}).get("send_code")
    if not hook:
        return jsonify({"ok": False, "error": "邮件功能未配置"}), 500
    try:
        hook(row["email"], row["username"], code, ttl_minutes=RESET_CODE_TTL_MIN)
    except Exception as exc:  # noqa: BLE001
        log.warning("发送重置码失败 user=%s：%s", row["username"], exc)
        return jsonify({"ok": False,
                        "error": "验证码邮件发送失败：%s（请确认系统设置里 SMTP 已配好）" % exc}), 400
    log.info("已发送密码重置码 user=%s", row["username"])
    return jsonify({"ok": True, "message": "验证码已发往 %s（10 分钟内有效）" % row["email"]})


@bp.route("/api/reset", methods=["POST"])
def api_reset():
    """第二步：用户名 + 验证码 + 新密码 → 重置密码。"""
    store = current_app.extensions["hl_auth"]["store"]
    if store is None or store.store is None:
        return jsonify({"ok": False, "error": "数据库未连接"}), 503
    payload = request.get_json(silent=True) or request.form.to_dict()
    username = (payload.get("username") or "").strip()
    code = (payload.get("code") or "").strip()
    password = payload.get("password") or ""
    if not username or not code or not password:
        return jsonify({"ok": False, "error": "用户名、验证码和新密码都要填"}), 400
    if len(password) < MIN_PASSWORD:
        return jsonify({"ok": False, "error": "新密码至少 %d 位" % MIN_PASSWORD}), 400
    row = store.store.get_user(username)
    if not row:
        return jsonify({"ok": False, "error": "用户名或验证码不正确"}), 400
    if not store.store.consume_reset_code(username, _code_hash(code)):
        return jsonify({"ok": False, "error": "验证码不正确或已过期，请重新获取"}), 400
    store.store.update_user_password(username, hash_password(password))
    log.info("用户 %s 通过邮箱验证码重置了密码", username)
    return jsonify({"ok": True, "message": "密码已重置，请用新密码登录"})


@bp.route("/logout", methods=["POST", "GET"])
def logout():
    user = session.get("u")
    session.clear()
    if user:
        log.info("退出登录 user=%s", user)
    return redirect(url_for("auth.login"), code=303)


@bp.route("/api/password", methods=["POST"])
def api_password():
    """改自己的密码（首次初始化之后想换密码时用）。"""
    store = current_app.extensions["hl_auth"]["store"]
    user = current_user()
    if not user:
        return jsonify({"ok": False, "error": "未登录或会话已过期"}), 401
    payload = request.get_json(silent=True) or request.form.to_dict()
    try:
        store.change_password(user, payload.get("old_password") or "",
                              payload.get("new_password") or "")
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:  # noqa: BLE001
        log.exception("修改密码失败")
        return jsonify({"ok": False, "error": "修改失败：%s" % exc}), 500
    log.info("用户 %s 修改了密码", user)
    return jsonify({"ok": True, "message": "密码已更新"})


# ---------------------------------------------------------------------------
# 装配
# ---------------------------------------------------------------------------
PUBLIC_ENDPOINTS = {"auth.login", "auth.setup", "auth.logout", "auth.forgot",
                    "auth.register", "auth.api_forgot", "auth.api_reset", "static",
                    "api_health", "api.api_health", "set_lang"}

SKIP_PREFIXES = ("/static/", "/favicon.ico")


def init_app(app, store=None):
    """把鉴权装到 Flask app 上：密钥、Cookie 策略、全局守卫、安全响应头。"""
    app.extensions["hl_auth"] = {"store": store, "throttle": LoginThrottle()}

    app.config.setdefault("HL_SESSION_HOURS", float(os.getenv("HL_SESSION_HOURS", "12")))
    app.config["SESSION_COOKIE_NAME"] = "hl_sess"
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = os.getenv("HL_COOKIE_SECURE", "0") == "1"
    app.config["PERMANENT_SESSION_LIFETIME"] = int(
        float(app.config["HL_SESSION_HOURS"]) * 3600)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024

    app.secret_key = _secret_key(app, store)

    app.register_blueprint(bp)

    @app.before_request
    def _guard():
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        path = request.path or ""
        if any(path.startswith(p) for p in SKIP_PREFIXES):
            return None
        if current_user():
            return None
        if store is None:
            msg = ("数据库未连接：请先在服务器上配置 HL_DATABASE_URL"
                   "（postgresql://user:pass@host:5432/hyperliquid），然后重启服务。")
            if path.startswith("/api/"):
                return jsonify({"ok": False, "error": msg}), 503
            return msg, 503
        if len(store) == 0:
            if path.startswith("/api/"):
                return jsonify({"ok": False, "error": "首次使用：请先创建管理员账号",
                                "setup": True}), 409
            return redirect(url_for("auth.setup"))
        if path.startswith("/api/"):
            return jsonify({"ok": False, "error": "未登录或会话已过期，请重新登录"}), 401
        return redirect(url_for("auth.login", next=path))

    @app.after_request
    def _headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        if (request.path.startswith("/api/") or request.path in
                ("/login", "/logout", "/setup", "/register")):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.context_processor
    def _inject_user():
        u = current_user()
        return {"current_user": u,
                "current_user_label": store.label(u) if u else ""}

    return store


def _secret_key(app, store=None):
    """会话签名密钥：优先环境变量，其次数据库 hl_settings，最后本地文件兜底。"""
    env = os.getenv("HL_SECRET_KEY", "").strip()
    if env:
        if len(env) < 16:
            log.warning("HL_SECRET_KEY 太短（<16 字符），安全性有限")
        return env
    if store is not None:
        try:
            key = store.store.ensure_setting("session_secret",
                                             lambda: secrets.token_urlsafe(48))
            if key and len(key) >= 32:
                return key
        except Exception:  # noqa: BLE001
            log.exception("从数据库读取会话密钥失败，改用本地文件")
    path = os.getenv("HL_SECRET_FILE", os.path.join(app.root_path, ".secret_key"))
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                key = fh.read().strip()
            if len(key) >= 32:
                return key
        key = secrets.token_urlsafe(48)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(key)
        log.info("已生成会话密钥：%s（多进程部署请用 HL_SECRET_KEY 统一）", path)
        return key
    except OSError as exc:
        log.warning("会话密钥文件不可写（%s），改用进程内随机密钥——重启后需重新登录", exc)
        return secrets.token_urlsafe(48)
