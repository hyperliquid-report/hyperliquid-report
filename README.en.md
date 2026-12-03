# Hyperliquid Trading Analytics Dashboard (Multi-User Web Edition)

> 📖 中文文档：[README.md](README.md)

> 🌐 **Live demo (no deployment needed, ready to use)**
>
> This project is already deployed to the public internet — **no installation, no configuration, just open it**:
>
> 👉 **https://hyperliquid-report.xiuyuansoftware.com**
>
> - Self-service registration is enabled; add your Hyperliquid wallet address to see your trading analytics
> - Data comes from read-only public endpoints only — no private keys are held, no trades are placed, nothing is signed
> - The dashboard is for personal review only and does not constitute investment advice
>
> **If you need a self-hosted deployment (your own data / your own server), keep reading the full documentation below ↓**

## Features

This project is a long-running dynamic service:
**type an address and it incrementally fetches trading data, attributes results, and draws charts on the fly**; it also supports multiple users, a shared address book, and scheduled email reports.

> The service only reads Hyperliquid public information endpoints. It holds no private keys, places no trades, and signs nothing. The dashboard is for personal review only and does not constitute investment advice.

- **Incremental sync, no re-downloading**: fills / funding / equity snapshots / open orders are all persisted
  (choose one of PostgreSQL / MySQL / OceanBase / Oracle / SQL Server / SQLite). The first pull fetches everything
  from the start date onward; afterwards each run only tops up the tail window `cursor − 2 hours → now`.
  Moving the start date earlier also only backfills the missing gap.
- **One set of SQL, six databases**: business code is written in a single canonical SQL dialect; a translation layer
  automatically rewrites idempotent upserts (`ON CONFLICT` / `ON DUPLICATE KEY UPDATE` / `MERGE INTO`), placeholders,
  and DDL types per target database — switching databases requires no code changes.
- **Multi-user, fully isolated**: on first open, `/setup` creates the administrator (email required); the login page
  supports **self-service registration**; admins can add/remove users and reset passwords. Each user has their own
  email, address book, and email-report settings, invisible to others.
- **Deregistration wipes your traces**: a user can deregister their own account — the account, password hash,
  reset codes, email settings, and address ownership are deleted, and report caches are invalidated.
- **Addresses can be shared, data is stored once**: the same wallet address can be added by multiple users; fills and
  other historical data exist only once, and each user can set their own alias. The address's data is physically
  purged only after **all owners remove it**.
- **Optional external cache**: Redis / Valkey / Memcached. Configure it and it is enabled and shared across
  processes; leave it unset and only the in-process cache is used, with identical behavior.
- **Optional message queue**: Kafka / RabbitMQ / RocketMQ / Redis. Configure it and sync requests are enqueued and
  return immediately, with a worker consuming at the rate limit; leave it unset and syncing happens inline within
  the request, with identical behavior.
- **Outbound rate limiting**: `HL_API_RATE_MIN_MS` controls the minimum interval between requests to Hyperliquid
  (milliseconds, 0 = unlimited).
- **Email reports**: daily at a fixed time or every N hours, KPIs, cumulative net PnL / total-assets curves,
  positions, and open orders are emailed to the configured recipients.
- **A single configuration entry point**: database, cache, queue, SMTP, process roles, and external access all live
  in `config.env`; no infrastructure settings are stored or edited on the page. `docker-compose.yml` brings up the
  full stack in one command.
- **Runs with zero extra dependencies**: without cache/queue drivers or connection strings, the feature set matches
  the single-machine edition.

## Architecture

```text
Browser ──GET /──────────────► index.html (skeleton; charts drawn as SVG on the client)
        ──GET /api/report────► Flask routes (session auth)
                                   │
                                   ├─► ReportService ──► external cache (optional: Redis / Valkey / Memcached)
                                   │        │
                                   │        ├─► queue dispatch (optional) ──► hl-sync-jobs ──► hl/worker.py
                                   │        │                                        │
                                   │        └─► SyncEngine ──rate limiter──► hl/client.py ──┴─► api.hyperliquid.xyz/info
                                   │                 │
                                   └─► hl/store.py ──┴─► database (hl_* tables: PostgreSQL / MySQL / OceanBase / Oracle / SQL Server / SQLite)
```

Key design decisions:

- **The database is the only persistence layer** (`hl_*` tables): accounts, users, the session secret, per-user email
  report settings, and runtime state all live in the database. **Infrastructure configuration (database / cache /
  queue / SMTP / process roles / external access) lives only in `config.env`** — never in the database, and never
  editable from the page.
- **Versioned schema** (currently v4): on startup the app runs `CREATE TABLE / INDEX IF NOT EXISTS`, then adds
  columns missing from older databases, and performs idempotent data migration (v3 → v4 moves `hl_accounts.owner`
  into `hl_account_owners`).
- **Outbound requests go through one choke point**: syncs triggered by web requests, the queue worker, and
  `tools/sync.py` all pass through the same `RateLimiter` before actually calling Hyperliquid.

Data model (`hl/schema.py`, exported to `db/schema.sql`):

| Table | Purpose |
| --- | --- |
| `hl_meta` | metadata such as the schema version |
| `hl_users` | login accounts: username, PBKDF2 hash, email, role, last login |
| `hl_settings` | key-value store: session secret, per-user email report `email_report:<username>` (business settings, not infrastructure config) |
| `hl_reset_codes` | password-reset codes (one-time, valid for 10 minutes) |
| `hl_accounts` | wallet accounts: address, default label, note, latest sync status |
| `hl_account_owners` | address × user many-to-many ownership, with each user's own label |
| `hl_fills` / `hl_funding` | historical fills / funding payments |
| `hl_snapshots` | equity, positions, and spot balance snapshots |
| `hl_orders` | open orders from the most recent sync |
| `hl_sync_state` | per-account, per-data-type sync cursors and earliest covered point |

## Quick Start

### 1. Prepare a database

The app does not bundle a database. It supports six mainstream relational databases — **pick any one**; DDL is
rewritten for the target database and executed on first startup (`VARCHAR` for MySQL, `VARCHAR2` for Oracle,
`NVARCHAR` for SQL Server, `MERGE`-based idempotent upserts, etc. — see the "Database Choice" section):

| Database | Driver (install) | Connection string (`HL_DATABASE_URL`) |
| --- | --- | --- |
| PostgreSQL | `psycopg` (installed via `requirements.txt`) | `postgresql://hl:password@db-host:5432/hyperliquid` |
| MySQL / MariaDB | `PyMySQL` | `mysql://hl:password@db-host:3306/hyperliquid?charset=utf8mb4` |
| OceanBase (MySQL-mode tenant) | `PyMySQL` | `oceanbase://hl:password@db-host:2881/hyperliquid` |
| Oracle | `oracledb` (thin mode, no Oracle client needed) | `oracle://hl:password@db-host:1521/SERVICE_NAME` |
| SQL Server | `pyodbc` + Microsoft ODBC Driver 17/18 | `sqlserver://sa:password@db-host:1433/hyperliquid` |
| SQLite (local testing) | bundled with the standard library | `sqlite:///absolute/path/hl.db` |

Using the default PostgreSQL as an example, first create the database and user:

```sql
CREATE DATABASE hyperliquid;
CREATE USER hl WITH PASSWORD 'use-a-strong-password';
GRANT ALL PRIVILEGES ON DATABASE hyperliquid TO hl;
```

For local development or running the tests you can skip PostgreSQL: set the connection string to
`sqlite:///absolute/path/hl.db` and every feature works the same.

### 2. Prepare the config file and start

Database, cache, message queue, SMTP, process roles, external access, and outbound rate limiting are **all
configured in one file**, `config.env` (the single configuration entry point; the page offers no save option):

```bash
cp config.env.example config.env
# Open config.env — for a quick start you only fill in one line:
#   HL_DATABASE_URL=postgresql://hl:password@db-host:5432/hyperliquid
```

Local Python:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python3 app.py            # http://127.0.0.1:8000
```

Docker:

```bash
docker build -t hl-dashboard .
docker run --name hl-dashboard --restart always -d -p 8000:8000 \
  --env-file ./config.env hl-dashboard
```

A quick start only needs the database: leave `HL_CACHE_URL` / `HL_QUEUE_URL` empty and neither cache nor queue is
enabled; a single process runs every feature. Tables are created automatically on first startup (all six databases
support auto-creation); PostgreSQL users may also run `psql "$HL_DATABASE_URL" -f db/schema.sql` manually — no
manual scripts are needed for any other database.

> `config.env` contains the database password and is already in `.gitignore` / `.dockerignore`; do not commit it,
> and avoid baking it into the image (pass it at runtime via `--env-file` or a mount). To store it elsewhere, set
> `HL_CONFIG_FILE=/etc/hyperliquid/config.env`.

### 3. First use

1. Open `http://127.0.0.1:8000` → you are redirected to `/setup`: create the administrator (username, password
   ≥ 8 chars, display name, **email required**). This page only creates the account — no infrastructure settings
   (SMTP lives in `config.env`). Submitting logs you in, and the setup page disables itself afterwards.
2. Top-right "Address Book" → paste a wallet address (`0x`-prefixed, 42 chars) + alias → save; incremental sync
   into the database starts automatically.
3. Afterwards the page auto-loads from your address book; the default start date is `2026-09-18`, and clicking
   "Analyze" fetches newer data.
4. Use the button at the top right to switch the interface between English and 中文. `HL_DEFAULT_LANG` sets the
   default; your browser's choice is remembered in a cookie.

## Production Deployment (vs. Quick Start)

A quick start is "one person, one machine, one command": only the database connection string is filled in, the web
service runs as a single process, and neither cache nor queue is enabled. A production deployment faces multiple
users, multiple processes, and external dependencies: **six categories of configuration — database, cache, message
queue, SMTP, process roles, external access — all go into the same `config.env`**, with the web service, worker,
and scheduler running as separate processes. The configuration entry point is identical in both scenarios; the
only difference is how much you fill in.

### Quick Start vs. Production

| Dimension | Quick start | Production |
| --- | --- | --- |
| `config.env` | only `HL_DATABASE_URL` | plus `HL_CACHE_URL` + `HL_QUEUE_URL` + `HL_SMTP_*` + `HL_API_RATE_MIN_MS` |
| External cache | none; in-process cache | Redis / Valkey / Memcached, shared across processes |
| Message queue | none; inline sync | Kafka / RabbitMQ / RocketMQ / Redis — web enqueues, worker consumes |
| SMTP | unset → email features unavailable | set in `config.env`; the page only shows status, changes apply after restart |
| Processes | `python3 app.py`, single process | gunicorn multi-worker + `python3 -m hl.worker` + `python3 -m hl.scheduler` |
| Rate limiting | effective within the single process | concentrated in one worker process; `HL_API_RATE_MIN_MS` set for total volume |
| Listen / TLS | `127.0.0.1:8000`, plain HTTP | `0.0.0.0:8000` + Nginx / Caddy HTTPS reverse proxy, `HL_COOKIE_SECURE=1` |
| Database | sqlite is fine for local testing | a dedicated database (any of the six) + per-database export tools for backups (`pg_dump` / `mysqldump` / `expdp`, etc.) |
| First sync | unnoticeable | backfill first with one instance or `tools/sync.py`, to avoid several instances doing full pulls at once |

### Production config: one `config.env` for all connections

```ini
# ---- 1. Database (required; pick one of the six, see the "Database Choice" section) ----
HL_DATABASE_URL=postgresql://hl:strong-password@db-host:5432/hyperliquid
# MySQL:      mysql://hl:strong-password@db-host:3306/hyperliquid?charset=utf8mb4
# OceanBase:  oceanbase://hl:strong-password@ob-host:2881/hyperliquid     # MySQL-mode tenant
# Oracle:     oracle://hl:strong-password@oracle-host:1521/ORCLPDB1      # database name = service name
# SQL Server: sqlserver://sa:strong-password@mssql-host:1433/hyperliquid

# ---- 2. External cache (Redis / Valkey / Memcached; uncomment one) ----
HL_CACHE_URL=redis://redis-host:6379/0
# HL_CACHE_URL=valkey://redis-host:6379/0
# HL_CACHE_URL=memcached://memcached-host:11211

# ---- 3. Message queue (Kafka / RabbitMQ / RocketMQ / Redis; uncomment one) ----
HL_QUEUE_URL=kafka://kafka-host:9092
# HL_QUEUE_URL=rabbitmq://mq-host:5672
# HL_QUEUE_URL=rocketmq://rmq-host:9876
# HL_QUEUE_URL=redis://redis-host:6379/0

# ---- 4. SMTP (the only entry point; the page only shows status) ----
HL_SMTP_HOST=smtp.example.com
HL_SMTP_PORT=465
HL_SMTP_SEC=ssl
HL_SMTP_USER=bot@example.com
HL_SMTP_PASS=your-smtp-password
HL_SMTP_FROM=bot@example.com
HL_SMTP_NAME=Hyperliquid Dashboard

# ---- 5. Process roles ----
HL_QUEUE_WORKER=0        # web does not consume the queue; a dedicated worker does
HL_EMAIL_SCHEDULER=0     # web does not send mail; a dedicated scheduler does

# ---- 6. External access ----
HL_HOST=0.0.0.0
HL_PORT=8000
HL_COOKIE_SECURE=1
HL_BASE_URL=https://hl.example.com

# ---- 7. Outbound rate limiting ----
HL_API_RATE_MIN_MS=200   # minimum interval between Hyperliquid requests (0 = unlimited)
```

Precedence: **environment variables > `config.env`**. Each of the categories has exactly one entry point — the
config file. There is nowhere on the page to save infrastructure configuration; you can only view status:

| Config | Variables | On the page |
| --- | --- | --- |
| Database | `HL_DATABASE_URL` (or `HL_DB_KIND` + individual `HL_DB_*`, legacy `HL_PG_*`) | not shown; on connection failure the page tells you to edit `config.env` |
| Cache | `HL_CACHE_URL` | "System Settings" shows only the driver |
| Queue | `HL_QUEUE_URL` / `HL_QUEUE_WORKER` / `HL_QUEUE_WORKERS` | only the driver / worker count |
| SMTP | `HL_SMTP_*` | only "configured / not configured"; `POST /api/smtp` returns 409 |
| Process roles | `HL_QUEUE_WORKER` / `HL_EMAIL_SCHEDULER` | — |
| External access | `HL_HOST` / `HL_PORT` / `HL_COOKIE_SECURE` / `HL_BASE_URL` / `HL_TRUST_PROXY` / `HL_SESSION_HOURS` | — |
| Rate limiting | `HL_API_RATE_MIN_MS` | read-only display; no input box in "System Settings" |

Restart the service after changing configuration: processes read the config once at startup.

### Process topology and startup

```bash
pip install -r requirements.txt
pip install redis kafka-python     # install the cache / queue drivers you actually chose
pip install PyMySQL                # when the database is MySQL / OceanBase (Oracle: oracledb; SQL Server: pyodbc)

# 1) Web (multi-process; run natively if not using containers)
gunicorn -w 4 -k gthread --threads 8 -b 0.0.0.0:8000 app:app

# 2) Queue consumer (single process: outbound requests concentrate here,
#    so the rate limit reflects the true global volume)
python3 -m hl.worker

# 3) Scheduled email sending (single process)
python3 -m hl.scheduler
```

All three processes read the same `config.env`: start them from the project root. If the `scheduler` / `worker`
live elsewhere, point `HL_CONFIG_FILE=/etc/hyperliquid/config.env` at the file, or put the values directly into
environment variables.

### Deploy with Docker Compose

The repository root ships `docker-compose.yml`: five services — PostgreSQL + Redis + web + worker + scheduler —
still configured only from `config.env`.

**1. Fix the hostnames in the config** (containers reach each other by service name):

```ini
HL_DATABASE_URL=postgresql://hl:change-me@postgres:5432/hyperliquid
HL_CACHE_URL=redis://redis:6379/0
HL_QUEUE_URL=redis://redis:6379/0
# Fill in SMTP as needed, e.g.:
# HL_SMTP_HOST=smtp.example.com
# HL_SMTP_USER=bot@example.com
# HL_SMTP_PASS=your-smtp-password
```

**2. Start:**

```bash
cp config.env.example config.env   # apply the container hostnames first
docker compose up -d --build
docker compose ps
docker compose logs -f web
```

**3. Open `http://<server-ip>:8000` and complete `/setup`.**

Already wired up in the compose file:

- `web` sets `HL_QUEUE_WORKER=0` and `HL_EMAIL_SCHEDULER=0` — it neither consumes the queue nor sends mail;
- `worker` runs `python3 -m hl.worker` and `scheduler` runs `python3 -m hl.scheduler`, one process each;
- `postgres` / `redis` data lives in named volumes `pgdata` / `redisdata` — `docker compose down` keeps them;
  only `down -v` removes the volumes;
- Redis is used for both cache and queue by default. To switch to Kafka / RabbitMQ / Memcached, point
  `HL_QUEUE_URL` / `HL_CACHE_URL` at external services and drop the `redis` service from compose (or replace it
  with the corresponding image).
- The database defaults to compose's `postgres`. To switch to **MySQL / OceanBase / Oracle / SQL Server**, point
  `HL_DATABASE_URL` at the external database, remove the `postgres` service and the `pgdata` volume, and add the
  matching driver to the `Dockerfile` (`PyMySQL` / `oracledb` / `pyodbc`; for SQL Server the container also needs
  the Microsoft ODBC driver, or use an image that bundles it). For SQLite, point the connection string at a file
  path mounted into the container.

### Post-launch checks

```bash
curl -s http://127.0.0.1:8000/api/health | python3 -m json.tool
```

- `db.connected` should be `true`;
- `infra.cache.driver` / `infra.queue.driver` should match the backends chosen in the config file;
- in dedicated-worker mode `infra.worker` is `null`, and `infra.rate_limit.min_interval_ms` should equal
  `HL_API_RATE_MIN_MS`;
- with SMTP configured, the SMTP row in "System Settings" shows "configured (from config file)"; use
  "Email Report → Send test email" to verify connectivity.

### Multi-process and operations notes

- Do not let multiple instances run the first full sync simultaneously: let one instance (or
  `python3 tools/sync.py`) backfill history first; the others will then only see increments.
- Keep the email scheduler in exactly one place: in compose the `scheduler` service handles it; for non-container
  deployments set `HL_EMAIL_SCHEDULER=0` and run it separately.
- Keep queue consumption in exactly one place (or know exactly how many consumers you have): outbound traffic is
  concentrated, so the rate-limit accounting stays clear.
- Multiple instances sharing the same Redis / Memcached naturally share the cache; sharing only the database also
  works, with each instance caching on its own.

### Upgrades and backups

- Upgrading is just "replace the code and restart": on startup the app adds missing tables, columns, and runs
  idempotent migrations; `hl_meta.schema_version` updates to the latest.
- When the schema changes (editing `hl/schema.py`), regenerate `db/schema.sql` with `python3 tools/dump_schema.py`;
  the tests verify the two stay in sync.
- Back up the `hl_*` tables: `pg_dump` for PostgreSQL, `mysqldump` for MySQL/OceanBase, `expdp` for Oracle,
  `sqlcmd`/`bcp` or SSMS export for SQL Server. Switching or wiping the database means starting over (migrate
  historical data yourself).

## Functional Details

### Database choice: six mainstream relational databases

Business code (`hl/store.py`, `hl/schema.py`) writes a single canonical SQL dialect (`%s` placeholders +
`INSERT ... ON CONFLICT ... DO NOTHING / DO UPDATE`, `LIMIT 1`), which `hl/dialects.py` translates per target:

| Database | Idempotent upsert becomes | Placeholders | DDL type rewriting |
| --- | --- | --- | --- |
| PostgreSQL | `ON CONFLICT` (as-is) | `%s` | as-is |
| SQLite | `ON CONFLICT` (natively supported ≥ 3.24) | `?` | as-is |
| MySQL / OceanBase | `ON DUPLICATE KEY UPDATE` (`EXCLUDED.x` → `VALUES(x)`) | `%s` | `TEXT` primary-key / indexed columns → `VARCHAR(n)`; the reserved word `key` gets backticks |
| Oracle | `MERGE INTO ... USING (SELECT :n ... FROM DUAL)` | `:1 :2…` | `TEXT` → `VARCHAR2(n CHAR)` / `CLOB`, `BIGINT` → `NUMBER(19)`, empty-string constraints dropped |
| SQL Server | `MERGE INTO ... WITH (HOLDLOCK) USING (VALUES (?,...))` | `?` | `TEXT` → `NVARCHAR(n)` / `NVARCHAR(MAX)`, `LIMIT 1` → `SELECT TOP 1` |

Connection strings (set `HL_DATABASE_URL` in `config.env`; or use the split variables `HL_DB_KIND` + `HL_DB_HOST`
etc. instead of one long DSN):

```ini
# PostgreSQL (recommended default; the psycopg driver ships with requirements.txt)
HL_DATABASE_URL=postgresql://hl:password@db-host:5432/hyperliquid?sslmode=require

# MySQL / MariaDB (pip install PyMySQL)
HL_DATABASE_URL=mysql://hl:password@db-host:3306/hyperliquid?charset=utf8mb4

# OceanBase, MySQL-mode tenant (pip install PyMySQL; Oracle-mode tenants are not supported yet)
HL_DATABASE_URL=oceanbase://hl:password@ob-host:2881/hyperliquid

# Oracle (pip install oracledb; thin mode needs no Oracle client; the database name is the service name)
HL_DATABASE_URL=oracle://hl:password@oracle-host:1521/ORCLPDB1

# SQL Server (pip install pyodbc; the mssql:// prefix is equivalent)
HL_DATABASE_URL=sqlserver://sa:password@mssql-host:1433/hyperliquid

# SQLite (zero dependencies; three slashes = relative path, four slashes = absolute path)
HL_DATABASE_URL=sqlite:////var/lib/hyperliquid/report.db
```

**Driver installation** (everything except PostgreSQL / SQLite is an optional dependency — install the one for
your database):

```bash
pip install PyMySQL        # MySQL / MariaDB / OceanBase (MySQL mode)
pip install oracledb       # Oracle 19c+ (thin mode; older Oracle servers can use thick mode with a self-configured client)
pip install pyodbc         # SQL Server (also needs a system-level ODBC driver, see below)
```

**SQL Server ODBC driver** (on Linux, install the Microsoft driver first; in containers, mount it or use an image
that bundles it):

```bash
# Ubuntu / Debian (Microsoft's official repository)
curl -sSL -O https://packages.microsoft.com/config/ubuntu/$(. /etc/os-release; echo $VERSION_ID)/packages-microsoft-prod.deb
sudo dpkg -i packages-microsoft-prod.deb && sudo apt-get update
sudo apt-get install -y msodbcsql18 unixodbc-dev
# The code tries ODBC Driver 18 / 17 / FreeTDS in order; self-signed certificates default to TrustServerCertificate=yes
```

**Per-database notes**:

- **MySQL**: create the database with the `utf8mb4` charset (the connection string defaults to it, too);
  `charset=` in the connection string overrides it. Duplicate table/index creation is tolerated idempotently by
  the startup logic.
- **OceanBase**: connects over the MySQL protocol (`oceanbase://`, default port 2881) — use a **MySQL-mode
  tenant**; Oracle-mode tenants have larger syntax differences and are not supported yet.
- **Oracle**: the database-name slot holds the **service name** (e.g. `ORCLPDB1`), not the SID; the user needs
  `CREATE TABLE / CREATE INDEX` privileges (the default tablespace is fine). `oracledb` thin mode supports Oracle
  12.1+ with no Oracle Instant Client installed.
- **SQL Server**: both `sqlserver://` and `mssql://` work; the system needs Microsoft ODBC Driver 17/18 (or
  FreeTDS).
- **SQLite**: zero dependencies and fine for a single-person deployment; concurrent writes with multiple
  (gunicorn) workers perform poorly — for multi-user production prefer PostgreSQL / MySQL.
- **Switching databases = switching the connection string**: tables are created automatically on first startup,
  but **data is not migrated automatically**; to move history, export from the old database (`pg_dump` /
  `mysqldump`, etc.) and import yourself.
- `db/schema.sql` is the PostgreSQL-dialect canonical export (from `tools/dump_schema.py`), provided only for
  manual PostgreSQL table creation; every other database just starts the app and auto-creates tables.

### Address book: shared addresses, a single copy of data

The account itself lives in `hl_accounts`, ownership in `hl_account_owners` (address × user, many-to-many):

- Each user only sees and manages entries in their own address book; the same address can be added by several
  people, yet **fills / funding / snapshots / orders / cursors exist only once**.
- Every user can give a shared address their own label (`hl_account_owners.label`, falling back to the account's
  default name when empty).
- Removal rules: `DELETE /api/accounts/<address>` only releases **your own** ownership and returns
  `status: released`; when the last owner removes it, the response is `status: purged` and that address's fills,
  funding, snapshots, orders, and sync cursors are deleted.
- Addresses are kept in the URL (`?address=…&since=…`) so bookmarks, shares, and reloads keep their state;
  `HL_AUTOLOAD=0` turns off "fetch on open".

### User system: registration / deregistration / administration

One row in `hl_users` is one login account (username, PBKDF2 hash, email, role, last login). Email is mandatory —
it receives reports and password-reset codes.

- **Self-service registration**: "Register" on the login page → `/register` → username / display name / email /
  password; success auto-logs you in with the `user` role. Usernames allow letters, digits, `_ . @ -` (1–64
  chars); the email must not duplicate an existing account. `HL_OPEN_REG=0` disables self-service registration.
- **Deregistration**: "System Settings → Deregister account", confirmed with your login password →
  `POST /api/deregister` deletes the account, password hash, reset codes, `email_report:<username>` settings, and
  address ownership; addresses owned solely by you are purged along with it, shared ones remain for the others;
  the session is invalidated immediately and report caches cleared. The only administrator cannot deregister
  themselves.
- **Administrators**: "System Settings → User management" adds users, resets passwords, and deletes users (you
  cannot delete yourself, and at least one administrator must remain). The page offers no rate-limit or SMTP
  editing — those live only in `config.env`.
- **Forgot password**: "Forgot password" on the login page → enter username or email → a 6-digit code is sent to
  the bound email (valid 10 minutes, one-time) → set a new password.
- Regular users (`user` role) can only use the dashboard, their own address book, and their own email settings;
  they cannot manage users and cannot see SMTP / rate-limit status.

Implementation notes:

- Passwords are stored only as `pbkdf2_sha256$200000$<salt>$<hash>` — 200,000 iterations with a per-account
  random salt, verified with `hmac.compare_digest`; plaintext never touches the database or files.
- Sessions are Flask signed cookies (`hl_sess`): `HttpOnly`, `SameSite=Lax`, 12-hour sliding expiry by default.
  The signing secret is generated on first run and stored in `hl_settings.session_secret` (consistent across
  instances); override with `HL_SECRET_KEY`, or point `HL_SECRET_FILE` at a file.
- Five wrong passwords from one IP within 10 minutes locks that IP for 300 seconds; during the lockout even the
  correct password is refused.
- Before initialization, pages redirect to `/setup` and `/api/*` return 409 `{"setup": true}`; an unavailable
  database returns 503.
- The whole site enables `CSP`, `X-Frame-Options: DENY`, `nosniff`, `no-referrer`; the login page and API
  responses carry `no-store`.
- For HTTPS deployments set `HL_COOKIE_SECURE=1` so cookies get the `Secure` flag.

If you forgot the admin password and SMTP is not configured, fall back to the CLI (talks to the database
directly, whether or not the service is running):

```bash
python3 tools/set_password.py admin --email you@example.com   # creates or resets the account
python3 tools/set_password.py --list                          # list existing accounts
```

### Incremental sync and historical data

For every account and data type (`fills` / `funding`), `hl_sync_state` stores two timestamps: `cursor_ms` (the
position synced up to) and `floor_ms` (the earliest position covered in the database).

| Scenario | Actual request window |
| --- | --- |
| First sync | `[start date, now)` — the whole history in one pull |
| Every later run | `[cursor − 2 h, now)` — only new data; the overlap window re-catches late/backfilled fills |
| Start date moved earlier | only the `[new since, floor)` gap is backfilled; existing data in between is not re-fetched |
| Start date unchanged | only the tail window, usually done after a few dozen fills |
| API failure | the cursor does not advance and stored data is not lost; the next run retries from the same position, and reports are still generated from stored data |

Writes are keyed on primary keys (fills `address+tid`, funding `address+time+coin+hash`) +
`ON CONFLICT DO NOTHING`, so re-pulling the same window never creates extra rows. Equity / positions / open
orders are "current values", snapshotted once per sync; if the API is down, the last snapshot is used and the
report flags the data as stale.

Optional background backfill (recommended under cron / a systemd timer):

```bash
HL_DATABASE_URL=... python3 tools/sync.py --since 2026-09-18   # all address-book accounts
python3 tools/sync.py --address 0x...                          # a single address
```

With multiple workers, syncing the same account is additionally locked in-process; writes are idempotent, so the
worst case is a few extra API calls.

### External cache (optional): Redis / Valkey / Memcached

`ReportService` defaults to an in-process dict cache. To enable a shared external cache, add one line to
`config.env` (pick one, comment out the rest):

```ini
# HL_CACHE_URL=redis://127.0.0.1:6379/0      # Redis (redis-py)
# HL_CACHE_URL=valkey://127.0.0.1:6379/0     # Valkey (same driver)
# HL_CACHE_URL=rediss://cache-host:6379/0    # Redis over TLS
# HL_CACHE_URL=memcached://127.0.0.1:11211   # Memcached (pymemcache)
```

Then install the driver (not installing it does not break startup; the external cache simply stays off):

```bash
pip install redis        # or: pip install pymemcache
```

- Leaving `HL_CACHE_URL` unset/commented: in-process cache only, behavior unchanged.
- Once set it takes effect at startup; the log prints "external cache enabled: redis / memcached".
- Read order: external cache → in-process cache → recompute; `force=1` invalidates both layers.
- Key prefix `hl:cache:`, JSON values, TTL identical to the in-process cache (`HL_CACHE_TTL` seconds); Memcached
  keys are sha1-truncated.
- Environment aliases `HL_REDIS_URL` / `HL_VALKEY_URL` / `HL_MEMCACHED_URL` also work.
- Missing driver, unsupported protocol, or unreachable server: a warning is logged and the external cache is
  skipped for this run — the service still starts (a cache outage never kills it).

### Message queue for load smoothing (optional): Kafka / RabbitMQ / RocketMQ / Redis

As users grow, sync requests can crowd Hyperliquid. To enable a queue, add one line to `config.env` (pick one,
comment out the rest):

```ini
# HL_QUEUE_URL=redis://127.0.0.1:6379/0      # Redis / Valkey LIST (LPUSH / BRPOP, key hl:sync:jobs)
# HL_QUEUE_URL=kafka://10.0.0.1:9092         # Kafka, topic hl-sync-jobs
# HL_QUEUE_URL=rabbitmq://10.0.0.1:5672      # RabbitMQ, durable queue hl-sync-jobs
# HL_QUEUE_URL=amqp://user:pass@host:5672/vh # RabbitMQ with auth / vhost
# HL_QUEUE_URL=rocketmq://10.0.0.1:9876      # RocketMQ, topic hl-sync-jobs
# HL_QUEUE_URL=redis://:password@host:6379/0 # Redis with a password (username left empty)

# Production recommendation: no in-app worker on the web side; consumption goes to a dedicated process
# HL_QUEUE_WORKER=0
# HL_QUEUE_WORKERS=1
```

Drivers:

```bash
pip install redis        # or kafka-python / pika / rocketmq-client-python
```

Behavior once configured:

- The message body is JSON: `address`, `label`, `since_ms`, `queued_at`.
- Two ways to run the consumer:
  - in-app threads: enabled by default (`HL_QUEUE_WORKER=1`, thread count `HL_QUEUE_WORKERS`, default 1);
  - dedicated process (**recommended for production**): `python3 -m hl.worker` with `HL_QUEUE_WORKER=0` in
    `config.env`. Outbound requests concentrate in one process, so the rate limit is a true global total.
- Failed enqueueing falls back to inline syncing automatically — jobs are never lost; `/api/accounts/sync`
  returns `{"ok": true, "queued": N}` in queue mode; `/api/report`'s `sync.mode` becomes `queued` and
  `warnings` notes "showing data already in the database for now".
- Leaving `HL_QUEUE_URL` unset/commented: inline sync within the request, identical to the single-machine edition.
- Missing driver or unreachable server: a warning is logged, the queue is skipped, and inline sync is used.

#### Kafka with credentials / TLS (including Aiven, Confluent Cloud)

Cloud Kafka usually requires SASL_SSL; credentials go in the URL's userinfo, **multiple brokers are
comma-separated, and the scheme prefix appears only once**:

```ini
HL_QUEUE_URL=kafka://user:password@b1.example.com:12211,b2.example.com:12211
HL_KAFKA_SECURITY_PROTOCOL=SASL_SSL       # default when unset: credentials → SASL_SSL, none → PLAINTEXT
HL_KAFKA_SASL_MECHANISM=SCRAM-SHA-256     # SCRAM-SHA-256 / SCRAM-SHA-512 / PLAIN
HL_KAFKA_SSL_CA=/app/certs/ca.pem         # server CA; required by Aiven and most cloud vendors
HL_KAFKA_SSL_CHECK_HOSTNAME=1             # certificate hostname check; set 0 for self-signed debugging
```

- If the password contains characters like `@ : %`, percent-encode them (`@` → `%40`); the code decodes first and
  hands the values to SASL, and **never** concatenates `user:pass@` into the broker address.
- `HL_KAFKA_SSL_CERT` / `HL_KAFKA_SSL_KEY` are only needed for mutual TLS (mTLS).
- `HL_KAFKA_LOG_LEVEL` controls kafka-python logging, default `WARNING`; set `DEBUG` temporarily when
  troubleshooting connections.
- RabbitMQ / amqp URLs also support the `user:pass@host:5672/vhost` form; `HL_RABBITMQ_LOG_LEVEL` controls pika
  logging (also default `WARNING`).
- Verification: after startup, `/api/health`'s `infra.queue.servers` should contain only `host:port` entries,
  plus a `security_protocol`.

Aiven example (download the CA certificate from the console and mount it into the containers — web, worker, and
scheduler all need it):

```yaml
services:
  worker:
    volumes:
      - ./certs/aiven-ca.pem:/app/certs/ca.pem:ro
```

### Outbound rate limiting (against Hyperliquid throttling)

Set `HL_API_RATE_MIN_MS=200` in `config.env`: the **minimum interval between two consecutive Hyperliquid
requests** (milliseconds, 0–60000, default 200, 0 = unlimited). It is read once from the config file; restart
after changing it. The page's "System Settings → Runtime status" only displays the effective value — there is no
input box, and `POST /api/rate-limit` returns 409.

Semantics and boundaries:

- The limiter is a **per-process**, thread-safe minimum-interval gate. With multiple processes, each limits on
  its own, so the aggregate rate is roughly `processes × (1000 / min_interval_ms)`; for a strict global total,
  concentrate outbound traffic in a single worker process.
- Every consumer passes the gate before the actual API call: history pagination, `fetch_state`, `fetch_spot`,
  `fetch_open_orders`.

### Email reports (per user)

Top-right "Email Report": **when to send** (daily at `HH:MM`, or every N hours), **to whom** (multiple
addresses), and **the report scope** (start date + addresses; empty = all accounts in your address book), plus
"send a test email" and "send a report now". Settings are stored under `hl_settings.email_report:<username>`,
one per user and fully independent; the scheduler checks users one by one, generates each report from that
user's own address book, and defaults to their bound email when no recipient is configured.

- **SMTP is configured only in the config file**: `HL_SMTP_HOST` / `HL_SMTP_PORT` / `HL_SMTP_SEC` /
  `HL_SMTP_USER` / `HL_SMTP_PASS` / `HL_SMTP_FROM` / `HL_SMTP_NAME` in `config.env`, effective after restart.
  The page only shows "configured (from config file)" or "not configured" — there is no form and
  `POST /api/smtp` returns 409; even a legacy `hl_settings.smtp` row in the database is not read. Passwords are
  never echoed back. QQ Mail example: `smtp.qq.com`, port `465`, encryption `ssl`, the authorization code as the
  password.
- "Daily" is interpreted in the report timezone (default UTC+8); if the time has already passed, the report goes
  out tomorrow. "Interval" mode counts from the last sent time.
- `last_sent` is written before sending, so a mid-send crash never causes a barrage of re-sends next cycle;
  concurrent sending across processes is guarded by a lock file.
- `HL_EMAIL_SCHEDULER=0` disables the in-worker thread; run `python3 -m hl.scheduler` as a dedicated scheduling
  process instead.

## HTTP API

| Method | Path | Description |
| --- | --- | --- |
| GET | `/setup` | first-run initialization page; open while the user table is empty |
| POST | `/setup` | submit the administrator account; 303 into the dashboard on success, 400 on validation failure (the page disables itself afterwards) |
| GET | `/login` | login page (all unauthenticated page visits land here; `?next=` returns to the original page); redirects to `/setup` before initialization |
| POST | `/login` | verify credentials; on success a signed session cookie is set, on failure 401 / lockout 429 |
| GET | `/register` | self-service registration page (login-free; with `HL_OPEN_REG=0` it says to contact an administrator) |
| POST | `/register` | register your own account (username / display name / mandatory email / password, role `user`); 303 with auto-login on success |
| POST | `/api/deregister` | deregister your own account: after password verification all your traces are removed (login required; the only administrator cannot deregister) |
| POST | `/logout` | sign out and clear the session |
| POST | `/api/password` | change the current account's password; body `{"old": "…", "new": "…"}` (new password ≥ 8 chars) |
| GET | `/forgot` | forgot-password page (username or email → emailed code → new password) |
| POST | `/api/forgot` | email a 6-digit reset code to an account's email (login-free, valid 10 minutes) |
| POST | `/api/reset` | username + code + new password → reset the password (login-free, code is one-time) |
| GET | `/api/me` | current user's profile (username / display name / email / role / account count; login required) |
| POST | `/api/me` | update your own display name and email (login required) |
| GET | `/api/users` | user list (admin only) |
| POST | `/api/users` | add a user `{username, password, email, role}` (admin only) |
| POST | `/api/users/<name>/password` | reset that user's password (admin only) |
| DELETE | `/api/users/<name>` | delete a user (admin only; cannot delete yourself / the last administrator; data of addresses only they owned is purged) |
| GET | `/api/rate-limit` | view outbound rate limiting (minimum interval in ms + `locked: true` + `hint`; read-only, admin only) |
| POST | `/api/rate-limit` | retired: returns 409; the value lives only in `HL_API_RATE_MIN_MS` in `config.env` |
| GET | `/` | dashboard page (login required) |
| GET | `/api/report` | incremental sync + analytics, returns JSON (login required). Params: `address` (repeatable), `addresses` (comma-separated), `since=YYYY-MM-DD`, `tz=8`, `force=1` to bypass cache. 503 without a configured database |
| GET | `/api/accounts` | address-book list (with per-account fill/funding counts and latest sync time and result; login required) |
| POST | `/api/accounts` | add/rename an account `{address, label}`; returns `created`, `shared`, `owners` (an address can be owned by several users; login required) |
| DELETE | `/api/accounts/<address>` | remove from your address book: `released` while others still hold it (data kept), `purged` when the last owner removes it (history deleted; login required) |
| POST | `/api/accounts/sync` | run an incremental sync now: with `address` only that one, otherwise all; with a queue configured, jobs are enqueued and the queued count returned (login required) |
| GET | `/api/db/status` | storage status and in-database statistics (accounts / fills / funding counts; login required) |
| GET | `/api/health` | health check (the only login-free endpoint): `db.configured/connected` + `infra` (cache / queue / worker / rate limit); no account data |
| GET | `/api/config` | default configuration (start date / timezone / cache seconds / max accounts / storage info / `infra` / `open_register` / `needs_setup`; login required) |
| GET | `/api/smtp` | view outgoing SMTP (`configured` / `desc` / `locked: true`, **password never returned**) |
| POST | `/api/smtp` | retired: returns 409; SMTP lives only in `HL_SMTP_*` in `config.env` |
| GET | `/api/email/settings` | read email-report settings (frequency / recipients / runtime status, SMTP summary without secrets; login required) |
| POST | `/api/email/settings` | save email-report settings (`mode` supports `daily` / `interval` only; login required) |
| POST | `/api/email/test` | send a test email to verify SMTP connectivity (login required) |
| POST | `/api/email/send-now` | generate and send a full report email immediately (login required) |

Structure returned by `/api/report` (directly consumable by the frontend):

| Field | Description |
| --- | --- |
| `ok` / `mode` | success flag; `single` or `multi` account |
| `tz` / `since` / `generated_at` | timezone, start date, generation time |
| `cached` / `age` / `cached_driver` | present only on cache hits: cache age (seconds) and source driver |
| `refresh_in` | seconds until this cache entry expires |
| `address_text` | the address for a single account; "N sub-accounts" for multiple |
| `period` / `stats` / `account` | period start/end, core metrics (net PnL / fees / funding / win rate / profit factor / max drawdown), account assets |
| `accounts[]` | per sub-account: `stats` / `account` / `positions` / `orders` / `cum` and this run's `sync` details |
| `coins` / `dirs` / `daily` / `cum` / `heatmap` | per-coin attribution, direction attribution, daily series, cumulative curve, intraday heatmap |
| `assets_now` / `assets_curve` | current total assets, and the total-assets curve reconstructed from daily cumulative net PnL |
| `positions` / `orders` / `order_summary` | current positions, current open orders (type / trigger price / reduce-only / TP-SL), and an order summary |
| `top` / `bottom` / `best` / `worst` | PnL rankings and the best / worst trades |
| `insights` / `warnings` | textual conclusions and data caveats (API failures, stale snapshots, queued jobs, etc.) |
| `storage` | `enabled` / `driver` / `dsn` (sanitized) / `schema_version` |
| `sync` | `mode` (`incremental` or `queued`), new and cumulative fill counts this run, request count, `errors` (failed accounts), `synced_at`, per-account details |

## Project Structure

```
hyperliquid-web/
├─ app.py                  Flask app: routes, parameter validation, error codes, infrastructure assembly
├─ db/schema.sql           DDL (generated from hl/schema.py by tools/dump_schema.py)
├─ config.env.example      deployment config sample: database / cache / queue / SMTP (copy to config.env)
├─ docker-compose.yml      one-command deployment: PostgreSQL + Redis + web + worker + scheduler
├─ hl/
│  ├─ db.py                database connection layer: PostgreSQL (psycopg3 / psycopg2), and more via dialects
│  ├─ schema.py            table structure (schema v4), indexes, and legacy-database migration
│  ├─ store.py             read/write SQL: accounts and many-to-many ownership, fills, funding, snapshots, orders, cursors, users, settings, reset codes
│  ├─ sync.py              incremental sync engine: tail window + gap backfill + no cursor advance on failure; rate-limited outbound
│  ├─ client.py            API client: paginated fills (2000/page), 30-day funding windows, retries and dedup
│  ├─ analytics.py         attribution analytics: metrics, per-coin/direction attribution, daily series, reconstructed assets curve
│  ├─ service.py           orchestration: sync → read DB → analytics → order normalization → JSON; two-tier cache + queue dispatch
│  ├─ cache.py             external cache (optional): Redis / Valkey / Memcached
│  ├─ mq.py                message queue (optional): Kafka / RabbitMQ / RocketMQ / Redis
│  ├─ ratelimit.py         outbound rate limiter: minimum interval, value from HL_API_RATE_MIN_MS
│  ├─ worker.py            queue consumer: in-app thread or dedicated process python3 -m hl.worker
│  ├─ auth.py              authentication: /setup, /login, /register, deregistration, password recovery, sessions, login throttling
│  ├─ i18n.py              UI bilingual layer: zh → en dictionary, cookie hl_lang, HL_DEFAULT_LANG
│  ├─ mailer.py            email reports: SMTP from the config file, per-user subscriptions, sending, email HTML rendering
│  ├─ scheduler.py         scheduled email sending: background thread + cross-process lock (can run as a dedicated process)
│  ├─ dialects.py          SQL dialect translation: one canonical SQL → six databases (upserts, placeholders, DDL types)
│  └─ config.py            address-format validation (accounts are added only from the page)
├─ templates/              index / login / register / setup / forgot pages
├─ static/css/app.css      dark theme
├─ static/js/charts.js     SVG charts: cumulative net PnL, total assets, daily bars, per-coin bars
├─ static/js/app.js        data fetching, rendering, URL state, address book, email and system settings panels
├─ tools/set_password.py   CLI to rebuild / reset accounts
├─ tools/sync.py           CLI / cron: increment-only backfill
├─ tools/dump_schema.py    export db/schema.sql; --check verifies freshness
├─ tools/snapshot.js       render API JSON into a single-file static snapshot (archival / self-check)
├─ tests/                  test_db.py / test_api.py / test_url_state.js + fixtures
├─ Dockerfile
└─ requirements.txt        core dependencies + commented-out optional drivers
```

## Configuration

### 1. The single entry point: `config.env`

**Database, cache, queue, SMTP, process roles, external access, and rate limiting come from this one source.**
The page has nowhere to save infrastructure configuration: SMTP and rate limiting only show status (both `POST`s
return 409); cache/queue only show the driver.

Load order: the file named by `HL_CONFIG_FILE` → `config.env` in the project root → `.env` in the project root;
for the same key, an existing environment variable wins. The file is read at the very start of startup, so
`HL_DATABASE_URL` / `HL_CACHE_URL` / `HL_QUEUE_URL` / `HL_SMTP_*` / `HL_API_RATE_MIN_MS` all take effect before
connections are made or threads start — configure one file, no `export` needed. `config.env.example` is the
complete sample (including production layouts — just `cp` and edit); `config.env` / `.env` contain passwords and
are already in `.gitignore` and `.dockerignore`, so only the sample belongs in the repository.

| Variable | Default | Description |
| --- | --- | --- |
| `HL_DATABASE_URL` | empty | **Required**. Database connection string, e.g. `postgresql://user:pass@db-host:5432/hyperliquid`, `mysql://…`, `oracle://…`, `sqlserver://…`, `sqlite:///…`; without it the page reports "not connected" and `/api/report` returns 503 |
| `DATABASE_URL` | empty | same as above; fallback when `HL_DATABASE_URL` is unset |
| `HL_DB_KIND` / `HL_DB_HOST` / `HL_DB_PORT` / `HL_DB_NAME` / `HL_DB_USER` / `HL_DB_PASSWORD` | — | split variables when you don't want one long DSN (e.g. `HL_DB_KIND=mysql`); legacy `HL_PG_*` also still works |
| `HL_CACHE_URL` | empty | external cache: `redis://` / `rediss://` / `valkey://` / `memcached://`; unset = disabled. Aliases `HL_REDIS_URL` / `HL_VALKEY_URL` / `HL_MEMCACHED_URL` |
| `HL_QUEUE_URL` | empty | message queue: `redis://` / `kafka://` / `rabbitmq://` / `amqp://` / `rocketmq://`; unset = disabled. Alias `HL_MQ_URL` |
| `HL_KAFKA_SECURITY_PROTOCOL` / `HL_KAFKA_SASL_MECHANISM` | `SASL_SSL` / `SCRAM-SHA-256` when credentials exist | Kafka protocol and SASL mechanism: `PLAINTEXT` / `SSL` / `SASL_PLAINTEXT` / `SASL_SSL`; `SCRAM-SHA-256` / `SCRAM-SHA-512` / `PLAIN` |
| `HL_KAFKA_SSL_CA` / `HL_KAFKA_SSL_CERT` / `HL_KAFKA_SSL_KEY` / `HL_KAFKA_SSL_CHECK_HOSTNAME` | — / — / — / `1` | Kafka TLS: server CA, mTLS certificate and key paths, certificate hostname check |
| `HL_KAFKA_LOG_LEVEL` | `WARNING` | kafka-python log level; set `DEBUG` when troubleshooting connections |
| `HL_SMTP_HOST` / `HL_SMTP_PORT` / `HL_SMTP_USER` / `HL_SMTP_PASS` / `HL_SMTP_SEC` / `HL_SMTP_FROM` / `HL_SMTP_NAME` | — | outgoing SMTP, the only source. Without `HL_SMTP_HOST`, email reports and reset codes are unavailable; legacy `hl_settings.smtp` rows are no longer read |
| `HL_API_RATE_MIN_MS` | `200` | outbound rate limiting: minimum interval between Hyperliquid requests (ms, 0–60000, 0 = unlimited) |
| `HL_CONFIG_FILE` | `./config.env` | config file path; one `KEY=VALUE` per line; existing environment variables take precedence (`.env` also supported) |
| `HL_DB_REQUIRED` | `0` | set `1` to exit on database initialization failure (default: log and keep starting, to ease troubleshooting) |

### 2. Runtime parameters

| Variable | Default | Description |
| --- | --- | --- |
| `HL_HOST` / `HL_PORT` | `127.0.0.1` / `8000` | listen address (containers already set `0.0.0.0`) |
| `HL_HISTORY_SINCE` | `2026-09-18` | start date of the **first** sync (afterwards incremental, unaffected); `HL_SINCE` as fallback |
| `HL_SINCE` | `2026-09-18` | default start date on the page |
| `HL_SYNC_OVERLAP_SEC` | `7200` | seconds of overlap added to each incremental run, to re-catch late fills |
| `HL_TZ` | `8` | display timezone (UTC+8) |
| `HL_CACHE_TTL` | `60` | report cache seconds (shared by in-process and external cache) |
| `HL_MAX_ACCOUNTS` | `10` | maximum accounts analyzed per request |
| `HL_AUTOLOAD` | `1` | whether opening the dashboard auto-loads the address book; `0` shows buttons only |
| `HL_OPEN_REG` | `1` | whether self-service registration is open; `0` disables it |
| `HL_DEFAULT_LANG` | `zh` | default UI language (`zh` = 中文, `en` = English); switching in the browser is remembered in the `hl_lang` cookie and takes precedence. Affects the web UI only — email reports and logs stay in Chinese |
| `HL_QUEUE_WORKER` | `1` | whether to start in-app queue-consumer threads; recommended `0` for multi-process deployments |
| `HL_QUEUE_WORKERS` | `1` | in-app consumer thread count (no effect without a queue) |
| `HL_LOG_LEVEL` | `INFO` | log level (`DEBUG` prints every paginated request) |
| `HL_SECRET_KEY` | empty | session signing secret; if unset it is generated and stored in the database (consistent across instances) |
| `HL_SECRET_FILE` | `<app dir>/.secret_key` | where the secret is written if the database is unavailable |
| `HL_SESSION_HOURS` | `12` | session lifetime (hours, sliding refresh) |
| `HL_COOKIE_SECURE` | `0` | set `1` to add `Secure` to cookies — required under HTTPS |
| `HL_TRUST_PROXY` | `1` | whether to trust `X-Forwarded-For` as the client IP |
| `HL_EMAIL_SCHEDULER` | `1` | whether to start the scheduled-email thread with the service |
| `HL_BASE_URL` | empty | prefix for the "open dashboard" link in emails, e.g. `https://hl.example.com` |
| `HL_DEBUG` | `0` | set `1` to run `python3 app.py` in Flask debug mode (never in production) |

### 3. Business data (stored in the database, edited on the page)

Infrastructure configuration is not here — it lives in `config.env`. This table is business data:

| Data | Where stored | Edited on the page |
| --- | --- | --- |
| Account addresses / default labels / notes | `hl_accounts` | "Address Book": add, rename, delete |
| Address ownership (who holds which address, each one's label) | `hl_account_owners` | maintained automatically by the address book; purging history when the last owner removes |
| Login users / password hashes / emails / roles / last login | `hl_users` | `/setup` or `/register`; change password/email and deregister in "System Settings"; admins manage users |
| Session signing secret | `hl_settings.session_secret` | no manual editing needed |
| Email report frequency / recipients / scope / send status (one per user) | `hl_settings.email_report:<username>` | the "Email Report" panel (each user edits their own) |

## Tests

```bash
python3 tests/test_db.py           # storage layer: schema / users & settings / idempotency / cursors / gap backfill / shared addresses / cache / queue / rate limit / SQL dialects
python3 tests/test_api.py          # API and end-to-end: setup / auth / registration & deregistration / shared addresses / queue dispatch / rate limit / email / rendering / bilingual UI
node tests/test_url_state.js       # frontend: URL state, re-query, address-book auto-load
```

They default to sqlite and fake drivers (no network, no PostgreSQL needed). To run the storage tests against a
real PostgreSQL: `HL_TEST_PG_URL=postgresql://user:pass@host:5432/hl_test python3 tests/test_db.py` (it writes
into that database — do not point it at production).

## FAQ

**Q: Does skipping the cache / message queue hurt anything?**
No. Without them everything runs the original path: in-process cache + inline sync. Cache and queue are optional
acceleration and load-smoothing features that activate only when configured.

**Q: Kafka keeps reporting `Connection failed: label empty or too long`?**
Two causes: one, `user:password@` was treated as part of the broker address (an old-version bug, now fixed —
credentials in the URL are split out and handed to SASL); two, `@` / `:` inside the password were not
percent-encoded, so splitting on the last `@` went wrong. Make sure `HL_QUEUE_URL` looks like
`kafka://user:password@host:port`, encode special characters first, and cloud vendors additionally require
`HL_KAFKA_SSL_CA`.

**Q: I clicked "Analyze" and the data didn't change?**
Reports are cached for `HL_CACHE_TTL` seconds (default 60). Add `force=1` or wait for expiry; with an external
cache, `force=1` clears both layers.

**Q: Why is the first analysis slow?**
The first run paginates through the entire fill history — large accounts can take tens of seconds; afterwards
only increments past the cursor are pulled. Multi-account syncs run sequentially, so more accounts = slower
first run.

**Q: Can I add someone else's address to my address book?**
Yes. The same address can be held by multiple users and the data is stored once; deleting it only removes your
ownership, leaving others unaffected.

**Q: If two people share an address, do fill counts double?**
No. Data is stored once per address; each user only gains an ownership row and their own label.

**Q: Forgot the admin password?**
With SMTP configured, use "Forgot password" on the login page; otherwise reset directly with
`python3 tools/set_password.py admin --email you@example.com`.

**Q: What happens if the database is unreachable?**
The page reports the database as disconnected, `/api/report` returns 503, and `/api/health` shows
`db.connected=false`.

**Q: Why can't I edit SMTP / rate limit / cache / queue on the page?**
By design there is exactly one configuration entry point: `config.env`. These are deployment-level settings;
scattering them across the page leads to "changed but not effective" and inconsistent multi-instance behavior.
The page only shows status (SMTP configured or not, cache/queue driver, current rate limit); `POST /api/smtp`
and `POST /api/rate-limit` both return 409. To change them, edit `config.env` (or the environment variables in
`docker compose`) and restart.

**Q: If the page has no config entry, how do I change the sender mailbox?**
Edit `config.env`: `HL_SMTP_HOST` / `HL_SMTP_PORT` / `HL_SMTP_SEC` / `HL_SMTP_USER` / `HL_SMTP_PASS` /
`HL_SMTP_FROM` / `HL_SMTP_NAME`, restart, then click "Send test email" in "Email Report" to verify.

**Q: `docker compose` is up but the page can't reach the database?**
Inside compose, the database hostname is the service name `postgres` (cache is `redis`), not `127.0.0.1`. Change
`HL_DATABASE_URL` to `postgresql://hl:<password>@postgres:5432/hyperliquid` and the cache to
`redis://redis:6379/0`.

**Q: How do I switch the interface language?**
Use the language button at the top right of any page (English ↔ 中文). Your choice is stored in the `hl_lang`
cookie for one year; `HL_DEFAULT_LANG` in `config.env` sets the default for first-time visitors. The UI layer
covers all pages plus dynamically rendered text and common server error messages; email report bodies and logs
remain in Chinese.

## Security Notes

- The service never touches private keys, signs nothing, and places no orders — read-only public endpoints.
- The database stores users' emails and account data: **whoever can read the database has all of it**. Use a
  dedicated database account for the service, never share credentials with other systems, and treat `pg_dump`
  backups as confidential.
- **SMTP authorization codes, database passwords, and queue/cache passwords all live in `config.env`** (the only
  entry point; nothing is stored in the database anymore): `chmod 600 config.env`, readable only by the runtime
  user; it is already in `.gitignore` / `.dockerignore` — do not commit or bake it into images, and keep backups
  confidential. Legacy `hl_settings.smtp` rows are unused and should be deleted.
- Production must sit behind an HTTPS reverse proxy (Nginx / Caddy) with `HL_COOKIE_SECURE=1`; the service
  itself speaks plain HTTP.
- When reporting security issues, please do not paste connection strings, accounts, or emails into public
  issues — contact the maintainers privately first.

## Contributing

- When filing an issue, include reproduction steps, expected and actual results, plus the relevant lines from
  the service log (with connection strings and other sensitive data removed first).
- Before submitting a PR, run the three test suites above; when changing the table structure, regenerate
  `db/schema.sql` with `python3 tools/dump_schema.py`.
- Code style: Python 3.8+ compatible, no mandatory formatter — stay consistent with existing files (4-space
  indent, comments in Chinese).
- Do not commit `config.env` / `.env` / `*.db` / `.secret_key` / log files.

## License

This project is open-sourced under the [Apache License 2.0](LICENSE).

Commercial use, closed-source redistribution, and private deployment are permitted; contributor code grants
patent license by default — see LICENSE for details.
