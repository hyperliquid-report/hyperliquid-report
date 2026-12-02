#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""表结构：PostgreSQL 与 SQLite 共用（只用到两边都支持的语法）。

约定
----
- 表名统一 hl_ 前缀，便于和同一个库里的其它系统共存；
- 时间统一用毫秒时间戳 BIGINT（time_ms），与 Hyperliquid 接口一致，避免时区歧义；
- 时间戳文本字段（created_at 等）存 UTC ISO8601 字符串，人类可读、跨库一致；
- 原始接口返回整条存 raw（TEXT，JSON），列只放查询/聚合需要的字段：
  接口字段有增减时，raw 保证信息不丢，不改表也能补齐。

改表结构的方式
--------------
往 STATEMENTS 里追加语句（只用 CREATE TABLE/INDEX IF NOT EXISTS、ALTER TABLE ... ADD COLUMN），
并把 SCHEMA_VERSION +1；tools/dump_schema.py 会重新生成 db/schema.sql（测试会校验两者一致）。
"""

SCHEMA_VERSION = 4

STATEMENTS = [
    # 元信息：schema 版本、初始化标记
    """CREATE TABLE IF NOT EXISTS hl_meta (
    k TEXT PRIMARY KEY,
    v TEXT
)""",

    # 账户信息（唯一来源：页面上「地址簿」添加；代码里没有任何预置账户）
    """CREATE TABLE IF NOT EXISTS hl_accounts (
    address TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    note TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    source TEXT,
    owner TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_sync_at TEXT,
    last_sync_ok INTEGER,
    last_error TEXT
)""",

    # 成交明细（主键 address + tid，重复下载不会产生重复行）
    """CREATE TABLE IF NOT EXISTS hl_fills (
    address TEXT NOT NULL,
    tid BIGINT NOT NULL,
    time_ms BIGINT NOT NULL,
    coin TEXT NOT NULL,
    side TEXT,
    dir TEXT,
    px DOUBLE PRECISION NOT NULL,
    sz DOUBLE PRECISION NOT NULL,
    closed_pnl DOUBLE PRECISION NOT NULL DEFAULT 0,
    fee DOUBLE PRECISION NOT NULL DEFAULT 0,
    crossed INTEGER,
    start_pos DOUBLE PRECISION,
    hash TEXT,
    oid BIGINT,
    raw TEXT,
    PRIMARY KEY (address, tid)
)""",

    # 资金费（主键 address + time + coin + hash）
    """CREATE TABLE IF NOT EXISTS hl_funding (
    address TEXT NOT NULL,
    time_ms BIGINT NOT NULL,
    coin TEXT NOT NULL,
    usdc DOUBLE PRECISION NOT NULL DEFAULT 0,
    rate TEXT,
    szi TEXT,
    hash TEXT NOT NULL DEFAULT '',
    raw TEXT,
    PRIMARY KEY (address, time_ms, coin, hash)
)""",

    # 每次同步的账户快照（总资产 / 权益 / 持仓数），可用于日后画真实净值曲线
    """CREATE TABLE IF NOT EXISTS hl_snapshots (
    address TEXT NOT NULL,
    ts_ms BIGINT NOT NULL,
    total_assets DOUBLE PRECISION,
    account_value DOUBLE PRECISION,
    spot_usdc DOUBLE PRECISION,
    withdrawable DOUBLE PRECISION,
    margin_used DOUBLE PRECISION,
    positions INTEGER,
    state_raw TEXT,
    spot_raw TEXT,
    PRIMARY KEY (address, ts_ms)
)""",

    # 当前挂单快照（每个账户只留最后一份，接口挂了也能显示上次的）
    """CREATE TABLE IF NOT EXISTS hl_orders (
    address TEXT PRIMARY KEY,
    ts_ms BIGINT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 1,
    n INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
)""",

    # 增量同步游标：king = fills / funding
    #   cursor_ms = 已经同步到的「时间点」（尾部同步过就推进到当前）
    #   floor_ms  = 已经同步到的「起点」（用户把 since 往前改时只补 floor 之前那段）
    """CREATE TABLE IF NOT EXISTS hl_sync_state (
    address TEXT NOT NULL,
    kind TEXT NOT NULL,
    cursor_ms BIGINT,
    floor_ms BIGINT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (address, kind)
)""",

    # 登录账号（首次打开在页面创建管理员，之后密码哈希只存库里）
    """CREATE TABLE IF NOT EXISTS hl_users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    display_name TEXT,
    email TEXT,
    role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT
)""",

    # 地址簿归属（多用户共享地址）：同一个地址可以被多个用户同时添加，
    # 数据只存一份（hl_accounts + 明细表），每用户可有自己的别名；
    # 所有用户都移除后，地址与历史数据才彻底清除
    """CREATE TABLE IF NOT EXISTS hl_account_owners (
    address TEXT NOT NULL,
    username TEXT NOT NULL,
    label TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (address, username)
    )""",

    # 找回密码验证码：每用户同时只有一个有效码，10 分钟过期，用后即删
    """CREATE TABLE IF NOT EXISTS hl_reset_codes (
    username TEXT PRIMARY KEY,
    code_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
    )""",

    # 系统设置：SMTP（全局）、邮件报告计划（按用户 email_report:<name>）等键值化存库
    """CREATE TABLE IF NOT EXISTS hl_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
)""",

    """CREATE INDEX IF NOT EXISTS idx_hl_fills_addr_time ON hl_fills (address, time_ms)""",
    """CREATE INDEX IF NOT EXISTS idx_hl_funds_addr_time ON hl_funding (address, time_ms)""",
    """CREATE INDEX IF NOT EXISTS idx_hl_fills_coin ON hl_fills (coin)""",
    """CREATE INDEX IF NOT EXISTS idx_hl_snap_addr_time ON hl_snapshots (address, ts_ms)""",
    """CREATE INDEX IF NOT EXISTS idx_hl_accounts_owner ON hl_accounts (owner)""",
    """CREATE INDEX IF NOT EXISTS idx_hl_owners_user ON hl_account_owners (username)""",

    # v3 → v4 数据迁移：把旧表 hl_accounts.owner 的归属搬进 hl_account_owners（幂等）
    """INSERT INTO hl_account_owners (address, username, label, created_at)
    SELECT address, owner, label, created_at FROM hl_accounts
    WHERE owner <> '' ON CONFLICT DO NOTHING""",
]

# 旧库升级：v2 及更早的库缺这些列，init_schema 会检测后补加（两边通用语法）
COLUMN_MIGRATIONS = [
    ("hl_accounts", "owner",
     "ALTER TABLE hl_accounts ADD COLUMN owner TEXT NOT NULL DEFAULT ''"),
    ("hl_users", "email",
     "ALTER TABLE hl_users ADD COLUMN email TEXT"),
]

TABLES = ("hl_meta", "hl_accounts", "hl_fills", "hl_funding",
          "hl_snapshots", "hl_orders", "hl_sync_state", "hl_users",
          "hl_settings", "hl_reset_codes", "hl_account_owners")