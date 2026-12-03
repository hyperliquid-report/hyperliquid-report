#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQL 方言层：同一套业务 SQL（PostgreSQL 风格）翻译到各主流数据库。

业务代码（hl/store.py、hl/schema.py）只写一种 SQL：
    - 占位符统一 %s（format 风格）
    - 幂等写入统一 INSERT ... ON CONFLICT (键) DO NOTHING / DO UPDATE SET x = EXCLUDED.x
    - 排行/取一条统一 ... LIMIT 1

本模块按目标库翻译成对应方言：

| kind        | 驱动        | 占位符  | 幂等写入                          | 取一条                     |
| ----------- | ----------- | ------- | --------------------------------- | -------------------------- |
| postgresql  | psycopg     | %s      | ON CONFLICT（原样）               | LIMIT 1                    |
| sqlite      | sqlite3     | ?       | ON CONFLICT（SQLite ≥ 3.24）     | LIMIT 1                    |
| mysql       | PyMySQL     | %s      | ON DUPLICATE KEY UPDATE           | LIMIT 1                    |
| oceanbase   | PyMySQL     | %s      | ON DUPLICATE KEY UPDATE（MySQL 模式租户） | LIMIT 1          |
| oracle      | oracledb    | :1 :2…  | MERGE INTO ... USING (SELECT :n .. FROM DUAL) | FETCH FIRST 1 ROWS ONLY |
| sqlserver   | pyodbc      | ?       | MERGE INTO ... WITH (HOLDLOCK) USING (VALUES (?,..)) | SELECT TOP 1  |

DDL（hl/schema.py 的 STATEMENTS）同样按方言重写类型与幂等性：
    - MySQL/OceanBase：TEXT 主键/索引列换成 VARCHAR(n)，索引去掉 IF NOT EXISTS；
    - Oracle：去掉 IF NOT EXISTS（建表/建索引重复时报错由 db.init_schema 容忍），
      TEXT → VARCHAR2(n CHAR) / CLOB，空串默认值去掉（Oracle 的 '' 即 NULL）；
    - SQL Server：去掉 IF NOT EXISTS，TEXT → NVARCHAR(n) / NVARCHAR(MAX)。

纯函数、无 IO；tests/test_db.py 对翻译结果逐条断言。
"""

import re

# ---------------------------------------------------------------- 种类识别
KIND_SCHEMES = {
    "postgres://": "postgresql",
    "postgresql://": "postgresql",
    "sqlite://": "sqlite",
    "sqlite3://": "sqlite",
    "mysql://": "mysql",
    "mariadb://": "mysql",
    "oceanbase://": "oceanbase",
    "oracle://": "oracle",
    "oracledb://": "oracle",
    "sqlserver://": "sqlserver",
    "mssql://": "sqlserver",
}

MYSQL_LIKE = ("mysql", "oceanbase")
ALL_KINDS = ("postgresql", "sqlite", "mysql", "oceanbase", "oracle", "sqlserver")

# 每种库的默认端口（分项配置用）
DEFAULT_PORTS = {"postgresql": 5432, "sqlite": 0, "mysql": 3306,
                 "oceanbase": 2881, "oracle": 1521, "sqlserver": 1433}


def kind_of(dsn):
    """按 DSN 前缀识别数据库种类；不认识返回 unknown。"""
    d = (dsn or "").strip().lower()
    for scheme, kind in KIND_SCHEMES.items():
        if d.startswith(scheme):
            return kind
    return "unknown"


def paramstyle(kind):
    """占位符风格：format = %s，qmark = ?，numeric = :1 :2 …"""
    if kind in ("sqlite", "sqlserver"):
        return "qmark"
    if kind == "oracle":
        return "numeric"
    return "format"


def driver_name(kind):
    return {"postgresql": "psycopg / psycopg2", "sqlite": "sqlite3（标准库）",
            "mysql": "PyMySQL", "oceanbase": "PyMySQL（MySQL 模式租户）",
            "oracle": "oracledb（thin 模式，无需 Oracle 客户端）",
            "sqlserver": "pyodbc（需先安装 ODBC 驱动）"}.get(kind, "?")

# ---------------------------------------------------------------- 占位符
_PLACEHOLDER_RE = re.compile(r"%s")


def _number_placeholders(sql):
    return len(_PLACEHOLDER_RE.findall(sql))


def _to_qmark(sql):
    return sql.replace("%s", "?")


def _to_numeric(sql):
    out, n = [], 0
    idx = 0
    for m in _PLACEHOLDER_RE.finditer(sql):
        out.append(sql[idx:m.start()])
        n += 1
        out.append(":%d" % n)
        idx = m.end()
    out.append(sql[idx:])
    return "".join(out)


def convert_placeholders(sql, kind):
    """把 %s 换成目标库的占位符。"""
    style = paramstyle(kind)
    if style == "qmark":
        return _to_qmark(sql)
    if style == "numeric":
        return _to_numeric(sql)
    return sql

# ---------------------------------------------------------------- 幂等 upsert
# 业务层的标准形态（VALUES 里全是 %s，键列不带函数）：
#   INSERT INTO t (c1, c2, …) VALUES (%s, %s, …) ON CONFLICT (k1, k2) DO NOTHING
#   INSERT INTO t (c1, c2, …) VALUES (%s, %s, …) ON CONFLICT (k1, k2)
#       DO UPDATE SET a = EXCLUDED.a, b = <含 EXCLUDED.b / t.b 的表达式>
_UPSERT_RE = re.compile(
    r"^INSERT\s+INTO\s+(\w+)\s*\(([^)]+)\)\s*VALUES\s*\(([^)]+)\)\s*"
    r"ON\s+CONFLICT\s*\(([^)]+)\)\s*(DO\s+NOTHING|DO\s+UPDATE\s+SET\s+(.+))$",
    re.IGNORECASE | re.DOTALL)


def _mysql_tail(table, tail):
    """ON CONFLICT DO UPDATE 的尾部 → MySQL 的 ON DUPLICATE KEY UPDATE。
    EXCLUDED.x → VALUES(x)；表限定列 t.x → 不限定（MySQL 里 ODKU 直接引用本行列最稳）。
    """
    tail = re.sub(r"\bEXCLUDED\.(\w+)", r"VALUES(\1)", tail, flags=re.IGNORECASE)
    tail = re.sub(r"\b%s\.(\w+)" % table, r"\1", tail, flags=re.IGNORECASE)
    return tail


def _split_items(text):
    return [x.strip() for x in text.split(",") if x.strip()]


def _merge_oracle(table, cols, keys, tail):
    """Oracle MERGE：USING (SELECT :n AS col FROM DUAL) src。参数顺序 = 列顺序。"""
    src_cols = ", ".join(":%d AS %s" % (i + 1, c) for i, c in enumerate(cols))
    on = " AND ".join("tgt.%s = src.%s" % (k, k) for k in keys)
    insert_cols = ", ".join(cols)
    insert_vals = ", ".join("src.%s" % c for c in cols)
    sql = ("MERGE INTO %s tgt USING (SELECT %s FROM DUAL) src ON (%s) "
           "WHEN NOT MATCHED THEN INSERT (%s) VALUES (%s)"
           % (table, src_cols, on, insert_cols, insert_vals))
    if tail:
        tail = re.sub(r"\bEXCLUDED\.(\w+)", r"src.\1", tail, flags=re.IGNORECASE)
        tail = re.sub(r"\b%s\.(\w+)" % table, r"tgt.\1", tail, flags=re.IGNORECASE)
        sql += " WHEN MATCHED THEN UPDATE SET " + tail
    return sql


def _merge_sqlserver(table, cols, keys, tail):
    """SQL Server MERGE：USING (VALUES (?, …)) AS src (列名)。参数顺序 = 列顺序。"""
    marks = ", ".join("?" for _ in cols)
    src_cols = ", ".join(cols)
    on = " AND ".join("tgt.%s = src.%s" % (k, k) for k in keys)
    insert_cols = ", ".join(cols)
    insert_vals = ", ".join("src.%s" % c for c in cols)
    sql = ("MERGE INTO %s WITH (HOLDLOCK) AS tgt USING (VALUES (%s)) AS src (%s) "
           "ON (%s) WHEN NOT MATCHED THEN INSERT (%s) VALUES (%s)"
           % (table, marks, src_cols, on, insert_cols, insert_vals))
    if tail:
        tail = re.sub(r"\bEXCLUDED\.(\w+)", r"src.\1", tail, flags=re.IGNORECASE)
        tail = re.sub(r"\b%s\.(\w+)" % table, r"tgt.\1", tail, flags=re.IGNORECASE)
        sql += " WHEN MATCHED THEN UPDATE SET " + tail
    return sql + ";"


def translate_upsert(sql, kind):
    """把标准 upsert 翻译成目标方言；不是 upsert 形态时原样返回（返回 None 表示非 upsert）。"""
    if kind in ("postgresql", "sqlite"):
        return sql
    m = _UPSERT_RE.match(sql.strip())
    if not m:
        return None
    table = m.group(1)
    cols = _split_items(m.group(2))
    values = _split_items(m.group(3))
    keys = _split_items(m.group(4))
    if not all(v == "%s" for v in values):
        # VALUES 里有字面量：MySQL 可原样走，MERGE 两种方言不支持这种形态
        if kind in MYSQL_LIKE:
            pass
        else:
            return None
    action = m.group(5).upper()
    tail = m.group(6) if m.group(6) else None

    if kind in MYSQL_LIKE:
        if action.startswith("DO NOTHING"):
            k1 = keys[0]
            body = "ON DUPLICATE KEY UPDATE %s = %s" % (k1, k1)
        else:
            body = "ON DUPLICATE KEY UPDATE " + _mysql_tail(table, tail)
        out = "INSERT INTO %s (%s) VALUES (%s) %s" % (
            table, ", ".join(cols), ", ".join(values), body)
        # key 是 MySQL 保留字（hl_settings.key），统一加反引号（只匹配小写列名，
        # 不会碰 DDL 里的 PRIMARY KEY）
        out = re.sub(r"(?<!`)\bkey\b(?!`)", "`key`", out)
        return out

    if action.startswith("DO NOTHING"):
        tail = None
    if kind == "oracle":
        return _merge_oracle(table, cols, keys, tail)
    return _merge_sqlserver(table, cols, keys, tail)

# ---------------------------------------------------------------- LIMIT / 保留字
_LIMIT_RE = re.compile(r"\s+LIMIT\s+1\s*$", re.IGNORECASE)


def translate_select(sql, kind):
    """取一条（LIMIT 1）的翻译与 MySQL 保留字处理。"""
    if kind == "oracle":
        return _LIMIT_RE.sub(" FETCH FIRST 1 ROWS ONLY", sql)
    if kind == "sqlserver":
        if _LIMIT_RE.search(sql):
            sql = _LIMIT_RE.sub("", sql)
            return re.sub(r"^\s*SELECT\s+", "SELECT TOP 1 ", sql, count=1, flags=re.IGNORECASE)
        return sql
    if kind in MYSQL_LIKE:
        # 同 translate_upsert：hl_settings.key 需要反引号
        if re.search(r"(?<!`)\bkey\b(?!`)", sql, flags=0):
            return re.sub(r"(?<!`)\bkey\b(?!`)", "`key`", sql)
    return sql


def translate_sql(sql, kind):
    """总入口：把标准 SQL 翻译成目标方言（占位符 + upsert + LIMIT）。"""
    out = translate_upsert(sql, kind)
    if out is None:
        out = sql
    out = translate_select(out, kind)
    return convert_placeholders(out, kind)

# ---------------------------------------------------------------- ping / 元数据
def ping_sql(kind):
    return "SELECT 1 AS ok FROM DUAL" if kind == "oracle" else "SELECT 1 AS ok"


def columns_sql(kind):
    """查一张表有哪些列（用于旧库补列迁移）。"""
    if kind == "oracle":
        return "SELECT column_name AS name FROM user_tab_columns WHERE table_name = %s"
    if kind == "sqlserver":
        return "SELECT COLUMN_NAME AS name FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = %s"
    return ("SELECT column_name AS name FROM information_schema.columns "
            "WHERE table_name = %s")


def table_name_for(kind, table):
    """Oracle 元数据里表名是大写；MySQL 按建表时的大小写（本项目统一小写）。"""
    return table.upper() if kind == "oracle" else table

# ---------------------------------------------------------------- DDL 生成
# TEXT 列按列名分成两档：
#   - 小列（主键 / 索引 / 有默认值）：MySQL/OceanBase 必须给 VARCHAR 长度
#   - 大列（JSON 原文、备注等）：MySQL TEXT / Oracle CLOB / SQL Server NVARCHAR(MAX)
BIG_TEXT_COLUMNS = {"raw", "payload", "state_raw", "spot_raw", "note", "value",
                    "last_error", "code_hash", "password_hash"}

_TEXT_SIZES = {"address": 64, "username": 64, "k": 128, "key": 128, "kind": 32,
               "side": 16, "dir": 16, "coin": 64, "hash": 128, "role": 16,
               "source": 32, "owner": 64, "rate": 64, "szi": 64,
               "created_at": 64, "updated_at": 64, "last_sync_at": 64,
               "expires_at": 64, "last_login_at": 64, "label": 255,
               "email": 255, "display_name": 255, "trigger": 64}


def _text_type(kind, column):
    if column in BIG_TEXT_COLUMNS:
        return {"mysql": "TEXT", "oceanbase": "TEXT",
                "oracle": "CLOB", "sqlserver": "NVARCHAR(MAX)"}.get(kind, "TEXT")
    size = _TEXT_SIZES.get(column, 255)
    return {"mysql": "VARCHAR(%d)" % size, "oceanbase": "VARCHAR(%d)" % size,
            "oracle": "VARCHAR2(%d CHAR)" % size,
            "sqlserver": "NVARCHAR(%d)" % size}.get(kind, "TEXT")


_NUMERIC_TYPES = {
    "BIGINT": {"mysql": "BIGINT", "oceanbase": "BIGINT", "oracle": "NUMBER(19)",
               "sqlserver": "BIGINT"},
    "INTEGER": {"mysql": "INT", "oceanbase": "INT", "oracle": "NUMBER(10)",
                "sqlserver": "INT"},
    "DOUBLE PRECISION": {"mysql": "DOUBLE", "oceanbase": "DOUBLE",
                         "oracle": "BINARY_DOUBLE", "sqlserver": "FLOAT"},
}

_COL_LINE_RE = re.compile(r"^(\w+)\s+(TEXT|BIGINT|INTEGER|DOUBLE PRECISION)\s*(.*)$")
_CREATE_RE = re.compile(r"^\s*CREATE TABLE IF NOT EXISTS (\w+)\s*\(", re.IGNORECASE)
_INDEX_RE = re.compile(r"^\s*CREATE INDEX IF NOT EXISTS (\w+)\s+ON\s+(\w+)\s*\((.+)\)\s*$",
                       re.IGNORECASE)
_MIGRATION_RE = re.compile(r"^\s*INSERT INTO\b", re.IGNORECASE)


def _rewrite_create_table(stmt, kind):
    m = _CREATE_RE.match(stmt)
    if not m:
        return stmt
    table = m.group(1)
    body_start = m.end()
    body_end = stmt.rindex(")")
    head = stmt[:body_start]
    body = stmt[body_start:body_end]
    tail = stmt[body_end + 1:]

    if kind in ("oracle", "sqlserver"):
        head = head.replace("IF NOT EXISTS ", "", 1)

    out_lines = []
    for line in body.splitlines():
        stripped = line.strip().rstrip(",").strip()
        if not stripped:
            continue
        cm = _COL_LINE_RE.match(stripped)
        if cm:
            col, typ, rest = cm.group(1), cm.group(2), cm.group(3).strip()
            new_typ = _text_type(kind, col) if typ == "TEXT" else _NUMERIC_TYPES[typ][kind]
            rest_out = rest
            if kind == "oracle" and typ == "TEXT":
                # Oracle 的 '' 即 NULL：去掉文本列的 NOT NULL / DEFAULT ''，
                # 避免插入空串报约束冲突
                rest_out = rest.replace("NOT NULL", "").replace("DEFAULT ''", "").strip()
                rest_out = rest_out.strip(", ").strip()
            out_lines.append("    %s %s%s" % (col, new_typ,
                                               (" " + rest_out) if rest_out else ""))
        else:
            # PRIMARY KEY (a, b) 之类的行：原样保留
            out_lines.append("    " + stripped)
    rebuilt = head + "\n" + ",\n".join(x for x in out_lines if x.strip()) + tail
    # MySQL 保留字 key（列定义行首）
    if kind in MYSQL_LIKE:
        rebuilt = re.sub(r"(?<!`)\bkey\b(?!`)", "`key`", rebuilt)
    return rebuilt


def statements_for(kind):
    """按方言生成建表语句列表（hl/schema.py 的 STATEMENTS 是 PostgreSQL/SQLite 正本）。"""
    from .schema import STATEMENTS
    if kind in ("postgresql", "sqlite"):
        return list(STATEMENTS)
    out = []
    for stmt in STATEMENTS:
        stripped = stmt.strip()
        if _MIGRATION_RE.match(stripped):
            # v3 → v4 的数据迁移只针对老 PostgreSQL 库；其它库都是全新建，直接跳过
            continue
        im = _INDEX_RE.match(stripped)
        if im:
            if kind in ("postgresql", "sqlite"):
                out.append(stmt)
            else:
                # MySQL/Oracle/SQL Server 的 CREATE INDEX 不支持 IF NOT EXISTS：
                # 重复创建的报错由 db.init_schema 容忍（幂等）
                out.append("CREATE INDEX %s ON %s (%s)" % (im.group(1), im.group(2), im.group(3)))
            continue
        out.append(_rewrite_create_table(stmt, kind))
    return out
