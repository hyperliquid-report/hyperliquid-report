-- Hyperliquid 交易分析看板 · 数据库表结构（PostgreSQL）
-- 由 tools/dump_schema.py 从 hl/schema.py 生成，请勿手改；改表请改 schema.py 后重新导出。
-- schema 版本：v4
--
-- 用法（需要建表权限；服务启动时也会自动执行同样的语句）：
--   psql "postgresql://user:pass@host:5432/hyperliquid" -f db/schema.sql

CREATE TABLE IF NOT EXISTS hl_meta (
    k TEXT PRIMARY KEY,
    v TEXT
);

CREATE TABLE IF NOT EXISTS hl_accounts (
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
);

CREATE TABLE IF NOT EXISTS hl_fills (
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
);

CREATE TABLE IF NOT EXISTS hl_funding (
    address TEXT NOT NULL,
    time_ms BIGINT NOT NULL,
    coin TEXT NOT NULL,
    usdc DOUBLE PRECISION NOT NULL DEFAULT 0,
    rate TEXT,
    szi TEXT,
    hash TEXT NOT NULL DEFAULT '',
    raw TEXT,
    PRIMARY KEY (address, time_ms, coin, hash)
);

CREATE TABLE IF NOT EXISTS hl_snapshots (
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
);

CREATE TABLE IF NOT EXISTS hl_orders (
    address TEXT PRIMARY KEY,
    ts_ms BIGINT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 1,
    n INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hl_sync_state (
    address TEXT NOT NULL,
    kind TEXT NOT NULL,
    cursor_ms BIGINT,
    floor_ms BIGINT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (address, kind)
);

CREATE TABLE IF NOT EXISTS hl_users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    display_name TEXT,
    email TEXT,
    role TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS hl_account_owners (
    address TEXT NOT NULL,
    username TEXT NOT NULL,
    label TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (address, username)
    );

CREATE TABLE IF NOT EXISTS hl_reset_codes (
    username TEXT PRIMARY KEY,
    code_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
    );

CREATE TABLE IF NOT EXISTS hl_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_hl_fills_addr_time ON hl_fills (address, time_ms);

CREATE INDEX IF NOT EXISTS idx_hl_funds_addr_time ON hl_funding (address, time_ms);

CREATE INDEX IF NOT EXISTS idx_hl_fills_coin ON hl_fills (coin);

CREATE INDEX IF NOT EXISTS idx_hl_snap_addr_time ON hl_snapshots (address, ts_ms);

CREATE INDEX IF NOT EXISTS idx_hl_accounts_owner ON hl_accounts (owner);

CREATE INDEX IF NOT EXISTS idx_hl_owners_user ON hl_account_owners (username);

INSERT INTO hl_account_owners (address, username, label, created_at)
    SELECT address, owner, label, created_at FROM hl_accounts
    WHERE owner <> '' ON CONFLICT DO NOTHING;

-- 表清单：hl_meta, hl_accounts, hl_fills, hl_funding, hl_snapshots, hl_orders, hl_sync_state, hl_users, hl_settings, hl_reset_codes, hl_account_owners
