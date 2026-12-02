#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据库访问层：PostgreSQL（生产）与 SQLite（本地/测试）共用一套接口。

设计取向
--------
1. 业务代码（hl/store.py）只写 SQL，不关心驱动：PostgreSQL 用 psycopg 3
   （没装则退回 psycopg2），本地没有 PostgreSQL 时用 sqlite:// 跑同一套流程和测试；
2. 线程内复用一条连接（Flask 多线程 + 邮件定时线程各自一条），autocommit 模式，
   不长事务；连接被服务端掐断时自动重连一次；
3. 所有 DSN 打日志/回显前都过 safe_dsn()，密码永远不出现在页面与日志里。

DSN 写法
--------
    postgresql://user:pass@host:5432/hyperliquid?sslmode=require
    sqlite:///绝对路径/report.db        （本地开发/自测，也可 :memory:）

也可以用分项环境变量拼：HL_PG_HOST / HL_PG_PORT / HL_PG_DB / HL_PG_USER /
HL_PG_PASSWORD / HL_PG_SSLMODE。
"""

import logging
import os
import re
import sqlite3
import threading

log = logging.getLogger("hl.db")

PG_SCHEMES = ("postgres://", "postgresql://")
SQLITE_SCHEMES = ("sqlite://", "sqlite3://")

_CONN_ERROR_NAMES = ("OperationalError", "InterfaceError", "ConnectionException",
                     "ConnectionFailure", "ConnectionDoesNotExist", "AdminShutdown")


class DatabaseError(RuntimeError):
    """数据库不可用（连不上、SQL 出错、驱动缺失），对应 HTTP 503。"""


# ---------------------------------------------------------------------------
# DSN
# ---------------------------------------------------------------------------
def dsn_from_env():
    """环境变量里读连接串：优先整串，其次分项拼。都没有则返回空串。"""
    dsn = (os.getenv("HL_DATABASE_URL") or os.getenv("DATABASE_URL") or "").strip()
    if dsn:
        return dsn
    host = (os.getenv("HL_PG_HOST") or "").strip()
    if not host:
        return ""
    from urllib.parse import quote
    user = (os.getenv("HL_PG_USER") or "postgres").strip()
    pwd = os.getenv("HL_PG_PASSWORD") or ""
    port = (os.getenv("HL_PG_PORT") or "5432").strip()
    name = (os.getenv("HL_PG_DB") or os.getenv("HL_PG_DATABASE") or "hyperliquid").strip()
    sslmode = (os.getenv("HL_PG_SSLMODE") or "").strip()
    auth = user + (":" + quote(pwd, safe="") if pwd else "")
    dsn = "postgresql://%s@%s:%s/%s" % (auth, host, port, name)
    if sslmode:
        dsn += "?sslmode=" + sslmode
    return dsn


def kind_of(dsn):
    d = (dsn or "").strip().lower()
    if d.startswith(SQLITE_SCHEMES):
        return "sqlite"
    if d.startswith(PG_SCHEMES):
        return "postgresql"
    return "unknown"


def _sqlite_path(dsn):
    raw = dsn.split("://", 1)[-1].strip()
    if raw in ("", ":memory:", "/:memory:"):
        return ":memory:"
    if raw.startswith("/"):
        return "/" + raw.lstrip("/")  # sqlite:////abs 与 sqlite:///abs 等价
    return raw


def safe_dsn(dsn):
    """去掉密码后的 DSN，用于日志与页面回显。"""
    if not dsn:
        return ""
    if kind_of(dsn) == "sqlite":
        return "sqlite:" + _sqlite_path(dsn)
    return re.sub(r"://([^:/@]+):[^@]*@", r"://\1@", dsn)


def sqlite_path(dsn):
    return _sqlite_path(dsn)


def mask(sql):
    return re.sub(r"\s+", " ", (sql or "")).strip()


# ---------------------------------------------------------------------------
# 驱动适配：psycopg3 / psycopg2 / sqlite3 统一成 cursor() + close()
# ---------------------------------------------------------------------------
class _Pg3Conn(object):
    def __init__(self, conn, dict_row):
        self.conn = conn
        self._dict_row = dict_row

    def cursor(self):
        return self.conn.cursor(row_factory=self._dict_row)

    def close(self):
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


class _Pg2Conn(object):
    def __init__(self, conn, extras):
        self.conn = conn
        self._extras = extras

    def cursor(self):
        return self.conn.cursor(cursor_factory=self._extras.RealDictCursor)

    def close(self):
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


class _SqliteConn(object):
    def __init__(self, conn):
        self.conn = conn

    def cursor(self):
        return self.conn.cursor()

    def close(self):
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


def _connect_pg(dsn):
    try:
        import psycopg  # psycopg 3
        from psycopg.rows import dict_row
    except ImportError:
        try:
            import psycopg2
            import psycopg2.extras as extras
        except ImportError:
            raise DatabaseError(
                "缺少 PostgreSQL 驱动：pip install \"psycopg[binary]\"（或 psycopg2-binary）") from None
        conn = psycopg2.connect(dsn)
        conn.autocommit = True
        return _Pg2Conn(conn, extras)
    conn = psycopg.connect(dsn, autocommit=True, connect_timeout=10)
    return _Pg3Conn(conn, dict_row)


class Database(object):
    """线程安全的轻量连接管理 + 统一 SQL 执行接口。"""

    def __init__(self, dsn):
        self.dsn = (dsn or "").strip()
        self.kind = kind_of(self.dsn)
        if self.kind == "unknown":
            raise DatabaseError("无法识别的数据库连接串（应以 postgresql:// 或 sqlite:// 开头）")
        self.paramstyle = "qmark" if self.kind == "sqlite" else "format"
        self.safe_dsn = safe_dsn(self.dsn)
        self._local = threading.local()
        self._driver_ok = None

    # -- 连接 ---------------------------------------------------------------
    def _connect(self):
        if self.kind == "sqlite":
            path = sqlite_path(self.dsn)
            if path != ":memory:":
                parent = os.path.dirname(os.path.abspath(path))
                if parent and not os.path.isdir(parent):
                    os.makedirs(parent, exist_ok=True)
            conn = sqlite3.connect(path, check_same_thread=False, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.isolation_level = None  # autocommit
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=30000")
                conn.execute("PRAGMA foreign_keys=OFF")
            except sqlite3.Error:  # noqa: BLE001
                pass
            return _SqliteConn(conn)
        return _connect_pg(self.dsn)

    def conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            try:
                c = self._connect()
            except DatabaseError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise DatabaseError("数据库连接失败（%s）：%s" % (self.safe_dsn, exc)) from exc
            self._local.conn = c
            self._driver_ok = True
        return c

    def close(self):
        """关掉当前线程的连接（线程退出前、fork 之后调用）。"""
        c = getattr(self._local, "conn", None)
        self._local.conn = None
        if c is not None:
            c.close()

    # -- SQL ----------------------------------------------------------------
    def sql(self, statement):
        """把 %s 占位符转成 sqlite 的 ?；业务层只写 %s。"""
        if self.paramstyle == "qmark":
            return statement.replace("%s", "?")
        return statement

    def _is_conn_error(self, exc):
        name = type(exc).__name__
        if name in _CONN_ERROR_NAMES:
            return True
        text = str(exc).lower()
        return "closed" in text or "connection" in text or "server closed" in text

    def _run(self, statement, params, many=False):
        statement = self.sql(statement)
        for attempt in (0, 1):
            try:
                cur = self.conn().cursor()
                try:
                    if many:
                        cur.executemany(statement, params)
                    else:
                        cur.execute(statement, tuple(params or ()))
                    n = cur.rowcount
                    rows = []
                    if not many and cur.description:
                        rows = [self._rowdict(r) for r in cur.fetchall()]
                    return (n if n is not None and n >= 0 else 0), rows
                finally:
                    try:
                        cur.close()
                    except Exception:  # noqa: BLE001
                        pass
            except Exception as exc:  # noqa: BLE001
                if attempt == 0 and self._is_conn_error(exc):
                    log.warning("数据库连接失效，重连后重试：%s", exc)
                    self.close()
                    continue
                raise DatabaseError("SQL 执行失败（%s）：%s" % (safe_dsn(statement)[:160], exc)) from exc
        return 0, []

    @staticmethod
    def _rowdict(row):
        if isinstance(row, dict):
            return dict(row)
        try:
            return dict(row)  # sqlite3.Row
        except (TypeError, ValueError):
            return row

    def query(self, statement, params=()):
        return self._run(statement, params)[1]

    def one(self, statement, params=()):
        rows = self.query(statement, params)
        return rows[0] if rows else None

    def scalar(self, statement, params=(), default=None):
        row = self.one(statement, params)
        if not row:
            return default
        for v in row.values():
            return default if v is None else v
        return default

    def execute(self, statement, params=()):
        return self._run(statement, params)[0]

    def executemany(self, statement, seq):
        if not seq:
            return 0
        return self._run(statement, seq, many=True)[0]

    def script(self, statements):
        for st in statements:
            self.execute(st)

    # -- 健康检查 -----------------------------------------------------------
    def ping(self):
        try:
            row = self.one("SELECT 1 AS ok")
            return bool(row and row.get("ok") == 1)
        except DatabaseError as exc:
            log.warning("数据库 ping 失败：%s", exc)
            return False

    def init_schema(self):
        from .schema import COLUMN_MIGRATIONS, STATEMENTS, SCHEMA_VERSION
        self.script(STATEMENTS)
        self._migrate_columns(COLUMN_MIGRATIONS)
        self.execute(
            "INSERT INTO hl_meta (k, v) VALUES (%s, %s) "
            "ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v",
            ("schema_version", str(SCHEMA_VERSION)))
        log.info("数据库已就绪（%s，schema v%s）", self.safe_dsn, SCHEMA_VERSION)

    def _columns(self, table):
        if self.kind == "sqlite":
            rows = self.query("PRAGMA table_info(%s)" % table)
        else:
            rows = self.query(
                "SELECT column_name AS name FROM information_schema.columns "
                "WHERE table_name = %s", (table,))
        return set(r.get("name") for r in rows)

    def _migrate_columns(self, migrations):
        """给旧库补列（v2 → v3：hl_accounts.owner、hl_users.email）。"""
        for table, column, ddl in migrations:
            try:
                if column not in self._columns(table):
                    self.execute(ddl)
                    log.info("已补列：%s.%s", table, column)
            except DatabaseError as exc:
                log.warning("检查/补列失败 %s.%s：%s", table, column, exc)

    def schema_version(self):
        try:
            v = self.scalar("SELECT v FROM hl_meta WHERE k = %s", ("schema_version",))
        except DatabaseError:
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            return None


def database_from_env(required=False):
    """按环境变量建库；没配返回 None（required=True 时抛错）。"""
    dsn = dsn_from_env()
    if not dsn:
        if required:
            raise DatabaseError("未配置数据库：请设置 HL_DATABASE_URL（如 postgresql://user:pass@host:5432/hyperliquid）")
        return None
    db = Database(dsn)
    db.init_schema()
    return db