#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据库访问层：PostgreSQL / MySQL / OceanBase / Oracle / SQL Server / SQLite 共用一套接口。

设计取向
--------
1. 业务代码（hl/store.py）只写一种 SQL（%s 占位符 + INSERT ... ON CONFLICT 幂等写入），
   hl/dialects.py 负责翻译成各库方言；驱动未安装时给出明确的 pip 安装提示；
2. 线程内复用一条连接（Flask 多线程 + 邮件定时线程各自一条），autocommit 模式，
   不长事务；连接被服务端掐断时自动重连一次；
3. 所有 DSN 打日志/回显前都过 safe_dsn()，密码永远不出现在页面与日志里。

DSN 写法（HL_DATABASE_URL）
--------
    postgresql://user:pass@host:5432/hyperliquid?sslmode=require
    mysql://user:pass@host:3306/hyperliquid?charset=utf8mb4
    oceanbase://user:pass@host:2881/hyperliquid        # MySQL 模式租户
    oracle://user:pass@host:1521/service_name          # oracledb thin 模式
    sqlserver://user:pass@host:1433/hyperliquid       # 别名 mssql://
    sqlite:///绝对路径/report.db                        （本地开发/自测，也可 :memory:）

分项环境变量（不想写整串时）：HL_DB_KIND + HL_DB_HOST / HL_DB_PORT / HL_DB_NAME /
HL_DB_USER / HL_DB_PASSWORD（或 PostgreSQL 专用的 HL_PG_*，两者等价）。
"""

import logging
import os
import re
import sqlite3
import threading
from urllib.parse import unquote, urlparse

from . import dialects as hdialects

log = logging.getLogger("hl.db")

PG_SCHEMES = ("postgres://", "postgresql://")
SQLITE_SCHEMES = ("sqlite://", "sqlite3://")

_CONN_ERROR_NAMES = ("OperationalError", "InterfaceError", "ConnectionException",
                     "ConnectionFailure", "ConnectionDoesNotExist", "AdminShutdown",
                     "DatabaseError")

# DDL 重复创建（表/索引已存在）在各库的报错特征：init_schema 靠它做幂等
_DDL_DUP_HINTS = ("already exists", "ora-00955", "duplicate table",
                  "already an object", "1061", "2714", "1913",
                  "duplicate key name", "exists")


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
    # 通用分项：HL_DB_KIND + HL_DB_*
    kind = (os.getenv("HL_DB_KIND") or "").strip().lower()
    host = (os.getenv("HL_DB_HOST") or "").strip()
    if kind and host:
        return _dsn_from_parts(kind, host)
    # PostgreSQL 专用分项（兼容旧配置）
    host = (os.getenv("HL_PG_HOST") or "").strip()
    if not host:
        return ""
    kind = "postgresql"
    return _dsn_from_parts(
        kind, host,
        user=(os.getenv("HL_PG_USER") or "postgres"),
        pwd=os.getenv("HL_PG_PASSWORD") or "",
        port=(os.getenv("HL_PG_PORT") or "5432"),
        name=(os.getenv("HL_PG_DB") or os.getenv("HL_PG_DATABASE") or "hyperliquid"),
        extra={"sslmode": (os.getenv("HL_PG_SSLMODE") or "").strip()})


def _dsn_from_parts(kind, host, user=None, pwd=None, port=None, name=None, extra=None):
    from urllib.parse import quote
    user = (user if user is not None else os.getenv("HL_DB_USER") or "").strip()
    pwd = pwd if pwd is not None else (os.getenv("HL_DB_PASSWORD") or "")
    port = port or os.getenv("HL_DB_PORT") or hdialects.DEFAULT_PORTS.get(kind)
    name = name or os.getenv("HL_DB_NAME") or os.getenv("HL_DB_DATABASE") or "hyperliquid"
    scheme = {"postgresql": "postgresql", "mysql": "mysql", "oceanbase": "oceanbase",
              "oracle": "oracle", "sqlserver": "sqlserver", "sqlite": "sqlite"}.get(kind)
    if not scheme:
        return ""
    if kind == "oracle":
        # name = 服务名（service name）
        return "oracle://%s@%s:%s/%s" % (user + (":" + quote(pwd, safe="") if pwd else ""),
                                         host, port, name)
    auth = user + (":" + quote(pwd, safe="") if pwd else "")
    dsn = "%s://%s@%s:%s/%s" % (scheme, auth, host, port, name)
    params = {k: v for k, v in (extra or {}).items() if v}
    if params:
        dsn += "?" + "&".join("%s=%s" % kv for kv in params.items())
    return dsn


def kind_of(dsn):
    return hdialects.kind_of(dsn)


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


def _parse_url(dsn):
    """把 user:pass@host:port/db?query 拆开（密码支持百分号编码）。"""
    u = urlparse(dsn)
    return {
        "user": unquote(u.username or ""),
        "password": unquote(u.password or ""),
        "host": u.hostname or "127.0.0.1",
        "port": u.port,
        "name": (u.path or "").lstrip("/"),
        "query": dict((kv.split("=", 1) + [""])[:2] for kv in (u.query or "").split("&") if kv),
    }


# ---------------------------------------------------------------------------
# 驱动适配：统一成 cursor() + close()；行统一转小写键字典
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


class _RawConn(object):
    """行是元组的驱动（oracledb / pyodbc / pymysql 默认）统一包装。"""

    def __init__(self, conn, lowercase=True):
        self.conn = conn
        self._lowercase = lowercase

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


def _connect_mysql(dsn):
    try:
        import pymysql
    except ImportError:
        raise DatabaseError(
            "缺少 MySQL/OceanBase 驱动：pip install PyMySQL") from None
    p = _parse_url(dsn)
    conn = pymysql.connect(
        host=p["host"], port=int(p["port"] or 3306),
        user=p["user"], password=p["password"],
        database=p["name"], charset=p["query"].get("charset", "utf8mb4"),
        autocommit=True, connect_timeout=10,
        cursorclass=pymysql.cursors.DictCursor)
    return _RawConn(conn)


def _connect_oracle(dsn):
    try:
        import oracledb
    except ImportError:
        raise DatabaseError(
            "缺少 Oracle 驱动：pip install oracledb（thin 模式，无需装 Oracle 客户端）") from None
    p = _parse_url(dsn)
    dsn_desc = "%s:%d/%s" % (p["host"], int(p["port"] or 1521), p["name"])
    conn = oracledb.connect(user=p["user"], password=p["password"], dsn=dsn_desc)
    return _RawConn(conn, lowercase=True)  # Oracle 列名统一大写，转小写


_MSSQL_DRIVERS = ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server",
                  "FreeTDS")


def _connect_mssql(dsn):
    try:
        import pyodbc
    except ImportError:
        raise DatabaseError(
            "缺少 SQL Server 驱动：pip install pyodbc，并先安装 "
            "\"ODBC Driver for SQL Server\"（Linux 上由微软源提供）") from None
    p = _parse_url(dsn)
    for driver in _MSSQL_DRIVERS:
        cs = ("DRIVER={%s};SERVER=%s,%d;DATABASE=%s;UID=%s;PWD=%s;"
              "TrustServerCertificate=yes" % (driver, p["host"], int(p["port"] or 1433),
                                               p["name"], p["user"], p["password"]))
        try:
            conn = pyodbc.connect(cs, timeout=10)
            conn.autocommit = True
            return _RawConn(conn)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise DatabaseError("SQL Server 连接失败（尝试过驱动 %s）：%s"
                        % (", ".join(_MSSQL_DRIVERS), last))


class Database(object):
    """线程安全的轻量连接管理 + 统一 SQL 执行接口（带方言翻译）。"""

    def __init__(self, dsn):
        self.dsn = (dsn or "").strip()
        self.kind = kind_of(self.dsn)
        if self.kind == "unknown":
            raise DatabaseError(
                "无法识别的数据库连接串（支持 postgresql:// mysql:// oceanbase:// "
                "oracle:// sqlserver:// sqlite:// 开头）：" + safe_dsn(self.dsn))
        self.paramstyle = hdialects.paramstyle(self.kind)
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
        if self.kind in ("mysql", "oceanbase"):
            return _connect_mysql(self.dsn)
        if self.kind == "oracle":
            return _connect_oracle(self.dsn)
        if self.kind == "sqlserver":
            return _connect_mssql(self.dsn)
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
        """方言翻译：占位符、幂等 upsert、LIMIT 1、保留字。业务层只写标准 SQL。"""
        return hdialects.translate_sql(statement, self.kind)

    def _is_conn_error(self, exc):
        name = type(exc).__name__
        if name in _CONN_ERROR_NAMES and "DatabaseError" not in name:
            return True
        text = str(exc).lower()
        return "closed" in text or "connection" in text or "server closed" in text

    def _rowdicts(self, cur, rows):
        """驱动差异抹平：dict / sqlite Row / 元组 → 小写键字典。"""
        if not rows:
            return []
        first = rows[0]
        if isinstance(first, dict):
            return [dict(r) for r in rows]
        try:
            return [dict(r) for r in rows]  # sqlite3.Row
        except (TypeError, ValueError):
            names = [((d[0] or "").lower() if isinstance(d, tuple) else str(d).lower())
                     for d in (cur.description or [])]
            return [dict(zip(names, r)) for r in rows]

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
                        rows = self._rowdicts(cur, cur.fetchall())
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
                raise DatabaseError("SQL 执行失败（%s）：%s" % (mask(statement)[:160], exc)) from exc
        return 0, []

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

    # -- 健康检查 -----------------------------------------------------------
    def ping(self):
        try:
            row = self.one(hdialects.ping_sql(self.kind))
            return bool(row and row.get("ok") == 1)
        except DatabaseError as exc:
            log.warning("数据库 ping 失败：%s", exc)
            return False

    # -- 建表 / 迁移 --------------------------------------------------------
    def _ddl_is_dup(self, exc):
        text = str(exc).lower()
        return any(hint in text for hint in _DDL_DUP_HINTS)

    def _columns(self, table):
        if self.kind == "sqlite":
            rows = self.query("PRAGMA table_info(%s)" % table)
        else:
            rows = self.query(
                hdialects.columns_sql(self.kind),
                (hdialects.table_name_for(self.kind, table),))
        return set((r.get("name") or "").lower() for r in rows)

    def _migrate_columns(self, migrations):
        """给旧库补列（v2 → v3：hl_accounts.owner、hl_users.email）。"""
        for table, column, ddl in migrations:
            try:
                if column not in self._columns(table):
                    self.execute(ddl)
                    log.info("已补列：%s.%s", table, column)
            except DatabaseError as exc:
                log.warning("检查/补列失败 %s.%s：%s", table, column, exc)

    def init_schema(self):
        """按方言建表（幂等）：表/索引已存在的报错直接吞掉。"""
        from .schema import COLUMN_MIGRATIONS, SCHEMA_VERSION
        for stmt in hdialects.statements_for(self.kind):
            try:
                self.execute(stmt)
            except DatabaseError as exc:
                if self._ddl_is_dup(exc):
                    continue  # 表/索引已存在：幂等
                raise
        self._migrate_columns(COLUMN_MIGRATIONS)
        self.execute(
            "INSERT INTO hl_meta (k, v) VALUES (%s, %s) "
            "ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v",
            ("schema_version", str(SCHEMA_VERSION)))
        log.info("数据库已就绪（%s，schema v%s）", self.safe_dsn, SCHEMA_VERSION)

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
            raise DatabaseError(
                "未配置数据库：请设置 HL_DATABASE_URL（如 postgresql://user:pass@host:5432/hyperliquid、"
                "mysql://…、oracle://…、sqlserver://…，或 sqlite:///本地路径）")
        return None
    db = Database(dsn)
    db.init_schema()
    return db
