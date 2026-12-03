# Hyperliquid 交易分析看板（多用户 Web 版）

> 📖 English documentation: [README.en.md](README.en.md)

> 🌐 **在线体验（无需部署，直接可用）**
>
> 本项目已部署到公网，**无需安装、无需配置，打开即用**：
>
> 👉 **https://hyperliquid-report.xiuyuansoftware.com**
>
> - 支持自助注册账号，添加你的 Hyperliquid 钱包地址即可查看交易分析
> - 数据只读公开接口，不托管私钥、不发起交易、不签名
> - 看板仅供个人复盘，不构成投资建议
>
> **如果你需要私有化部署（自己掌控数据 / 自建服务器），请继续阅读下面的完整文档 ↓**


## 特性

本项目是可以长期部署的动态服务：
    **输入地址即时增量取数交易数据、即时归因、即时出图**；同时支持多用户、共享地址簿、邮件定时报告。
> 本服务只读 Hyperliquid 公开信息接口，不托管私钥、不发起交易、不签名。看板仅供个人复盘，不构成投资建议。

- **增量同步，不重复下载**：成交 / 资金费 / 权益快照 / 挂单全部入库（PostgreSQL / MySQL / OceanBase /
  Oracle / SQL Server / SQLite 六选一）。首次拉起始日期之后的全量，
  之后每次只补「游标 − 2 小时 → 现在」的尾部窗口；起始日期调早也只补缺口那一段。
- **一套 SQL 支持六种数据库**：业务代码只写一种标准 SQL，方言层自动翻译幂等写入（`ON CONFLICT` /
  `ON DUPLICATE KEY UPDATE` / `MERGE INTO`）与占位符、建表语句也按目标库改写类型；换数据库不用改代码。
- **多用户，各自独立**：首次打开在 `/setup` 创建管理员（邮箱必填）；登录页可**自助注册**；管理员可增删用户、
  重置密码。每个用户有自己的邮箱、地址簿和邮件报告设置，互相看不到。
- **注销即清除**：用户可自行注销账号，账号、密码哈希、重置码、邮件设置、地址归属一并删除，报告缓存同步失效。
- **地址可共享，数据只存一份**：同一钱包地址可被多个用户同时添加，成交等历史数据只有一份，每人可设自己的别名；
  只有当**所有持有者都移除**后，才物理清除该地址的数据。
- **可选外部缓存**：Redis / Valkey / Memcached。配置即启用、跨进程共享；不配只用进程内缓存，行为不变。
- **可选消息队列**：Kafka / RabbitMQ / RocketMQ / Redis。配置即启用，同步请求入队立即返回，由 worker 按限速消费；
  不配就在请求内原地同步，行为不变。
- **出网限速**：`HL_API_RATE_MIN_MS` 控制向 Hyperliquid 请求的最小间隔（毫秒，0 = 不限速）。
- **邮件报告**：每天定时或每隔 N 小时，把 KPI、累计净盈亏 / 总资产曲线、持仓、挂单发给指定邮箱。
- **配置只有一个入口**：数据库、缓存、队列、发件邮箱、进程角色、对外访问全部写在 `config.env`，页面上不存也不改任何基础设施配置；
  另有 `docker-compose.yml` 一键拉起全套服务。
- **没有额外依赖也能跑**：不装缓存 / 队列驱动、不配连接串时，功能与单机版一致。

## 架构

```text
Browser ──GET /──────────────► index.html（骨架，前端 SVG 画图）
        ──GET /api/report────► Flask 路由（会话鉴权）
                                   │
                                   ├─► ReportService ──► 外部缓存（可选：Redis / Valkey / Memcached）
                                   │        │
                                   │        ├─► 队列分发（可选）──► hl-sync-jobs ──► hl/worker.py
                                   │        │                                        │
                                   │        └─► SyncEngine ──限速器──► hl/client.py ──┴─► api.hyperliquid.xyz/info
                                   │                 │
                                   └─► hl/store.py ──┴─► 数据库（hl_* 表：PostgreSQL / MySQL / OceanBase / Oracle / SQL Server / SQLite）
```

几个关键设计：

- **数据库是唯一持久层**（`hl_*` 表）：账户、用户、会话密钥、每用户邮件报告设置与运行状态都在库里。
  **基础设施配置（数据库 / 缓存 / 队列 / SMTP / 进程角色 / 对外访问）只在 `config.env` 里**，不落库、页面也不改。
- **表结构版本化**（当前 schema v4）：启动时执行 `CREATE TABLE / INDEX IF NOT EXISTS`，再补旧库缺的列，
  并做幂等数据迁移（v3 → v4 把 `hl_accounts.owner` 搬进 `hl_account_owners`）。
- **出网请求统一收口**：Web 请求的同步、队列 worker、`tools/sync.py` 在每次真正调用 Hyperliquid 前
  都先经过同一个 `RateLimiter`。

数据结构（`hl/schema.py`，导出见 `db/schema.sql`）：

| 表 | 用途 |
| --- | --- |
| `hl_meta` | schema 版本等元信息 |
| `hl_users` | 登录账号：用户名、PBKDF2 哈希、邮箱、角色、最近登录 |
| `hl_settings` | 键值：会话密钥、每用户邮件报告 `email_report:<用户名>`（业务设置，非基础设施配置） |
| `hl_reset_codes` | 找回密码验证码（一次性、10 分钟有效） |
| `hl_accounts` | 钱包账户本体：地址、默认别名、备注、最近同步状态 |
| `hl_account_owners` | 地址 × 用户 多对多归属，含每个用户自己的别名 |
| `hl_fills` / `hl_funding` | 历史成交 / 资金费 |
| `hl_snapshots` | 权益、持仓、现货余额快照 |
| `hl_orders` | 最近一次同步的挂单 |
| `hl_sync_state` | 每个账户、每类数据的同步游标与起始覆盖点 |

## 快速开始

### 1. 准备数据库

应用不内置数据库，支持六种主流关系型数据库，**任选其一**，建表语句会在首次启动时按目标库自动改写并执行
（MySQL 的 `VARCHAR` / Oracle 的 `VARCHAR2` / SQL Server 的 `NVARCHAR`、`MERGE` 幂等写入等，见「数据库选择」一节）：

| 数据库 | 驱动（需安装） | 连接串写法（`HL_DATABASE_URL`） |
| --- | --- | --- |
| PostgreSQL | `psycopg`（随 `requirements.txt` 安装） | `postgresql://hl:密码@db-host:5432/hyperliquid` |
| MySQL / MariaDB | `PyMySQL` | `mysql://hl:密码@db-host:3306/hyperliquid?charset=utf8mb4` |
| OceanBase（MySQL 模式租户） | `PyMySQL` | `oceanbase://hl:密码@db-host:2881/hyperliquid` |
| Oracle | `oracledb`（thin 模式，无需 Oracle 客户端） | `oracle://hl:密码@db-host:1521/服务名` |
| SQL Server | `pyodbc` + 微软 ODBC Driver 17/18 | `sqlserver://sa:密码@db-host:1433/hyperliquid` |
| SQLite（本机自测） | 标准库自带 | `sqlite:///绝对路径/hl.db` |

以默认的 PostgreSQL 为例，先建库建账号：

```sql
CREATE DATABASE hyperliquid;
CREATE USER hl WITH PASSWORD '换成强密码';
GRANT ALL PRIVILEGES ON DATABASE hyperliquid TO hl;
```

本地开发或跑测试可以不用 PostgreSQL：把连接串写成 `sqlite:///绝对路径/hl.db` 即可，全部功能通用。

### 2. 准备配置文件并启动

数据库、缓存、消息队列、发件邮箱、进程角色、对外访问、出网限速的配置**全部写在同一个文件** `config.env` 里
（这是唯一配置入口，页面上不提供保存入口）：

```bash
cp config.env.example config.env
# 打开 config.env，快速开始只需填一行：
#   HL_DATABASE_URL=postgresql://hl:密码@db-host:5432/hyperliquid
```

本地 Python：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python3 app.py            # http://127.0.0.1:8000
```

Docker：

```bash
docker build -t hl-dashboard .
docker run --name hl-dashboard --restart always -d -p 8000:8000 \
  --env-file ./config.env hl-dashboard
```

快速开始只配数据库：`HL_CACHE_URL` / `HL_QUEUE_URL` 留空就不启用缓存与队列，单进程即可跑通全部功能。
表结构首次启动自动建（六种数据库都支持自动建表）；PostgreSQL 也可以手动执行
`psql "$HL_DATABASE_URL" -f db/schema.sql`，其它数据库无需手工执行任何脚本。

> `config.env` 含数据库密码，已在 `.gitignore` / `.dockerignore` 里；不要提交，也不建议打进镜像（运行时用
> `--env-file` 或挂载传入）。需要放到别处时用 `HL_CONFIG_FILE=/etc/hyperliquid/config.env` 指定。

### 3. 首次使用

1. 打开 `http://127.0.0.1:8000` → 自动进 `/setup`：创建管理员（用户名、密码 ≥8 位、显示名、**邮箱必填**）。
   这个页面只建账号，不填任何基础设施配置（SMTP 在 `config.env` 里）。提交即登录，初始化页随后自动失效。
2. 右上角「地址簿」→ 粘贴钱包地址（`0x` 开头、42 位）+ 别名 → 保存，随后自动增量同步入库。
3. 之后打开页面按地址簿自动加载；起始日期默认 `2026-09-18`，需要新数据点「分析」。
4. 页面右上角可在中文 / English 之间切换界面语言（`HL_DEFAULT_LANG` 设默认值，浏览器选择会记在 Cookie 里）。

## 生产部署（与快速开始对比）

快速开始是「一个人、一台机器、一条命令」：只填数据库连接串，Web 单进程，缓存与队列都不启用。
生产部署要面对多用户、多进程和外部依赖：**数据库、缓存、消息队列、发件邮箱、进程角色、对外访问六类配置
全部写进同一个 `config.env`**，Web 与 worker / scheduler 分进程跑。两种场景的配置入口完全一致，区别只在填多少项。

### 快速开始 vs 生产部署

| 维度 | 快速开始 | 生产部署 |
| --- | --- | --- |
| `config.env` | 只填 `HL_DATABASE_URL` | 再加 `HL_CACHE_URL` + `HL_QUEUE_URL` + `HL_SMTP_*` + `HL_API_RATE_MIN_MS` |
| 外部缓存 | 不配，用进程内缓存 | Redis / Valkey / Memcached，跨进程共享 |
| 消息队列 | 不配，请求内同步 | Kafka / RabbitMQ / RocketMQ / Redis，Web 入队、worker 消费 |
| 发件邮箱 | 不填则邮件功能不可用 | 写在 `config.env`，页面只显示状态，改配置重启生效 |
| 进程 | `python3 app.py` 单进程 | gunicorn 多 worker + `python3 -m hl.worker` + `python3 -m hl.scheduler` |
| 出网限速 | 单进程内生效 | 集中在单个 worker 进程，`HL_API_RATE_MIN_MS` 按总量设置 |
| 监听 / 证书 | `127.0.0.1:8000` 明文 HTTP | `0.0.0.0:8000` + Nginx / Caddy 反代 HTTPS，`HL_COOKIE_SECURE=1` |
| 数据库 | 可用 sqlite 本地自测 | 独立数据库（六种任选）+ 各自导出工具备份（`pg_dump` / `mysqldump` / `expdp` 等） |
| 首次同步 | 无感 | 先由一个实例或 `tools/sync.py` 补齐，避免多实例同时全量 |

### 生产配置：一个 `config.env` 管四类连接

```ini
# ---- 1. 数据库（必填；六种任选其一，见「数据库选择」一节）----
HL_DATABASE_URL=postgresql://hl:强密码@db-host:5432/hyperliquid
# MySQL：      mysql://hl:强密码@db-host:3306/hyperliquid?charset=utf8mb4
# OceanBase：  oceanbase://hl:强密码@ob-host:2881/hyperliquid     # MySQL 模式租户
# Oracle：     oracle://hl:强密码@oracle-host:1521/ORCLPDB1      # 库名写服务名
# SQL Server： sqlserver://sa:强密码@mssql-host:1433/hyperliquid

# ---- 2. 外部缓存（Redis / Valkey / Memcached，选一个取消注释）----
HL_CACHE_URL=redis://redis-host:6379/0
# HL_CACHE_URL=valkey://redis-host:6379/0
# HL_CACHE_URL=memcached://memcached-host:11211

# ---- 3. 消息队列（Kafka / RabbitMQ / RocketMQ / Redis，选一个取消注释）----
HL_QUEUE_URL=kafka://kafka-host:9092
# HL_QUEUE_URL=rabbitmq://mq-host:5672
# HL_QUEUE_URL=rocketmq://rmq-host:9876
# HL_QUEUE_URL=redis://redis-host:6379/0

# ---- 4. 发件邮箱（唯一入口，页面只显示状态）----
HL_SMTP_HOST=smtp.qq.com
HL_SMTP_PORT=465
HL_SMTP_SEC=ssl
HL_SMTP_USER=bot@qq.com
HL_SMTP_PASS=你的授权码
HL_SMTP_FROM=bot@qq.com
HL_SMTP_NAME=Hyperliquid 看板

# ---- 5. 进程角色 ----
HL_QUEUE_WORKER=0        # Web 不入队消费，交给独立 worker
HL_EMAIL_SCHEDULER=0     # Web 不发信，交给独立 scheduler

# ---- 6. 对外访问 ----
HL_HOST=0.0.0.0
HL_PORT=8000
HL_COOKIE_SECURE=1
HL_BASE_URL=https://hl.example.com

# ---- 7. 出网限速 ----
HL_API_RATE_MIN_MS=200   # 相邻两次 Hyperliquid 请求的最小间隔（0 = 不限速）
```

配置优先级：**环境变量 > `config.env`**。六类配置都只有一个入口——配置文件；页面上没有任何保存基础设施配置的
地方，只能看状态：

| 配置 | 变量 | 页面上 |
| --- | --- | --- |
| 数据库 | `HL_DATABASE_URL`（或 `HL_DB_KIND` + `HL_DB_*` 分项、旧版 `HL_PG_*`） | 不显示；连不上时提示去改 `config.env` |
| 缓存 | `HL_CACHE_URL` | 「系统设置」里只显示 driver |
| 队列 | `HL_QUEUE_URL` / `HL_QUEUE_WORKER` / `HL_QUEUE_WORKERS` | 只显示 driver / worker 计数 |
| 发件邮箱 | `HL_SMTP_*` | 只显示「已配置 / 未配置」，`POST /api/smtp` 返回 409 |
| 进程角色 | `HL_QUEUE_WORKER` / `HL_EMAIL_SCHEDULER` | — |
| 对外访问 | `HL_HOST` / `HL_PORT` / `HL_COOKIE_SECURE` / `HL_BASE_URL` / `HL_TRUST_PROXY` / `HL_SESSION_HOURS` | — |
| 出网限速 | `HL_API_RATE_MIN_MS` | 只读展示，「系统设置」里没有输入框 |

改完配置后**重启服务**生效：进程只在启动时读一次配置。

### 进程拓扑与启动

```bash
pip install -r requirements.txt
pip install redis kafka-python     # 按实际选的缓存 / 队列驱动安装
pip install PyMySQL                # 数据库选 MySQL / OceanBase 时（Oracle 装 oracledb，SQL Server 装 pyodbc）

# 1) Web（多进程；不用容器时直接本机跑）
gunicorn -w 4 -k gthread --threads 8 -b 0.0.0.0:8000 app:app

# 2) 队列消费（单进程：出网请求集中在这里，限速才是全局总量）
python3 -m hl.worker

# 3) 邮件定时发送（单进程）
python3 -m hl.scheduler
```

三个进程都从同一个 `config.env` 读配置：在项目根目录启动即可；`scheduler` / `worker` 装在别处时用
`HL_CONFIG_FILE=/etc/hyperliquid/config.env` 指定，或直接把值放环境变量。

### 用 Docker Compose 部署

仓库根目录带了 `docker-compose.yml`：PostgreSQL + Redis + Web + worker + scheduler 五个服务，
配置仍然只来自 `config.env`。

**1. 改配置里的主机名**（容器里用服务名互相访问）：

```ini
HL_DATABASE_URL=postgresql://hl:change-me@postgres:5432/hyperliquid
HL_CACHE_URL=redis://redis:6379/0
HL_QUEUE_URL=redis://redis:6379/0
# SMTP 按需填写，例如：
# HL_SMTP_HOST=smtp.qq.com
# HL_SMTP_USER=bot@qq.com
# HL_SMTP_PASS=你的授权码
```

**2. 启动：**

```bash
cp config.env.example config.env   # 先按上面改成容器主机名
docker compose up -d --build
docker compose ps
docker compose logs -f web
```

**3. 打开 `http://服务器IP:8000` 完成 `/setup`。**

Compose 里已经设好：

- `web` 设 `HL_QUEUE_WORKER=0`、`HL_EMAIL_SCHEDULER=0`，不消费队列也不发信；
- `worker` 跑 `python3 -m hl.worker`，`scheduler` 跑 `python3 -m hl.scheduler`，各一个进程；
- `postgres` / `redis` 的数据在命名卷 `pgdata` / `redisdata` 里，`docker compose down` 不丢，
  只有 `down -v` 才会删卷；
- 默认用 Redis 同时做缓存与队列；要换 Kafka / RabbitMQ / Memcached，把 `HL_QUEUE_URL` / `HL_CACHE_URL`
  指向外部服务，并删掉 compose 里的 `redis` 服务（或在 compose 里换成对应镜像）。
- 数据库默认是 compose 里的 `postgres`；要换 **MySQL / OceanBase / Oracle / SQL Server**，把
  `HL_DATABASE_URL` 指向外部数据库、删掉 `postgres` 服务与 `pgdata` 卷，并在 `Dockerfile` 里加装
  对应驱动（`PyMySQL` / `oracledb` / `pyodbc`；SQL Server 容器还需安装微软 ODBC 驱动，
  或改用自带驱动的镜像）。SQLite 部署时把连接串指向挂载进容器的文件路径。

### 上线检查

```bash
curl -s http://127.0.0.1:8000/api/health | python3 -m json.tool
```

- `db.connected` 应为 `true`；
- `infra.cache.driver` / `infra.queue.driver` 应为配置文件里选的后端；
- 独立 worker 模式下 `infra.worker` 为 `null`，`infra.rate_limit.min_interval_ms` 应等于 `HL_API_RATE_MIN_MS`；
- 配了 SMTP 时，「系统设置」里 SMTP 一行显示「已配置（来自配置文件）」；点「邮件报告 → 发送测试邮件」验证连通性。

### 多进程与运维要点

- 不要让多个实例同时跑「首次全量同步」：先让一个实例（或 `python3 tools/sync.py`）补齐历史，其余自然只看到增量。
- 邮件定时线程只留一处：Compose 里由 `scheduler` 服务承担；非容器部署设 `HL_EMAIL_SCHEDULER=0` 后单独跑。
- 队列消费只留一处（或明确知道有几个消费者）：出网集中，限速口径才清楚。
- 多实例共享同一个 Redis / Memcached 时缓存天然共享；只共享数据库也能跑，只是各缓存各的。

### 升级与备份

- 升级只需覆盖代码后重启：启动时自动补表、补列、执行幂等迁移，`hl_meta.schema_version` 会更新到最新。
- schema 有改动时（改 `hl/schema.py`）需要重新生成 `db/schema.sql`：`python3 tools/dump_schema.py`，
  测试会校验两者一致。
- 备份导出 `hl_*` 表：PostgreSQL 用 `pg_dump`，MySQL/OceanBase 用 `mysqldump`，Oracle 用 `expdp`，
  SQL Server 用 `sqlcmd`/`bcp` 或 SSMS 导出；换库 / 清库等于重来（历史数据要自行迁移）。

## 功能说明

### 数据库选择：六种主流关系型数据库

业务代码（`hl/store.py`、`hl/schema.py`）只写一种标准 SQL（`%s` 占位符 +
`INSERT ... ON CONFLICT ... DO NOTHING / DO UPDATE`、`LIMIT 1`），`hl/dialects.py` 按目标库翻译：

| 数据库 | 幂等写入翻译成 | 占位符 | 建表类型改写 |
| --- | --- | --- | --- |
| PostgreSQL | `ON CONFLICT`（原样） | `%s` | 原样 |
| SQLite | `ON CONFLICT`（≥ 3.24 原生支持） | `?` | 原样 |
| MySQL / OceanBase | `ON DUPLICATE KEY UPDATE`（`EXCLUDED.x` → `VALUES(x)`） | `%s` | `TEXT` 主键 / 索引列 → `VARCHAR(n)`；保留字 `key` 加反引号 |
| Oracle | `MERGE INTO ... USING (SELECT :n ... FROM DUAL)` | `:1 :2…` | `TEXT` → `VARCHAR2(n CHAR)` / `CLOB`，`BIGINT` → `NUMBER(19)`，空串约束去掉 |
| SQL Server | `MERGE INTO ... WITH (HOLDLOCK) USING (VALUES (?,...))` | `?` | `TEXT` → `NVARCHAR(n)` / `NVARCHAR(MAX)`，`LIMIT 1` → `SELECT TOP 1` |

连接串（写在 `config.env` 的 `HL_DATABASE_URL`，不想写长串可用 `HL_DB_KIND` + `HL_DB_HOST` 等分项变量）：

```ini
# PostgreSQL（默认推荐；驱动 psycopg 随 requirements.txt 安装）
HL_DATABASE_URL=postgresql://hl:密码@db-host:5432/hyperliquid?sslmode=require

# MySQL / MariaDB（pip install PyMySQL）
HL_DATABASE_URL=mysql://hl:密码@db-host:3306/hyperliquid?charset=utf8mb4

# OceanBase，MySQL 模式租户（pip install PyMySQL；Oracle 模式租户暂不支持）
HL_DATABASE_URL=oceanbase://hl:密码@ob-host:2881/hyperliquid

# Oracle（pip install oracledb；thin 模式无需安装 Oracle 客户端，库名写服务名）
HL_DATABASE_URL=oracle://hl:密码@oracle-host:1521/ORCLPDB1

# SQL Server（pip install pyodbc；mssql:// 前缀等价）
HL_DATABASE_URL=sqlserver://sa:密码@mssql-host:1433/hyperliquid

# SQLite（零依赖；三个斜杠=相对路径，四个斜杠=绝对路径）
HL_DATABASE_URL=sqlite:////var/lib/hyperliquid/report.db
```

**驱动安装**（除 PostgreSQL / SQLite 外都是可选依赖，按所选数据库装一个即可）：

```bash
pip install PyMySQL        # MySQL / MariaDB / OceanBase（MySQL 模式）
pip install oracledb       # Oracle 19c+（thin 模式；老版本 Oracle 可用 thick 模式自配客户端）
pip install pyodbc         # SQL Server（还需系统级 ODBC 驱动，见下）
```

**SQL Server 的 ODBC 驱动**（Linux 上先装微软驱动，容器里可挂载或用带驱动的镜像）：

```bash
# Ubuntu / Debian（微软官方源）
curl -sSL -O https://packages.microsoft.com/config/ubuntu/$(. /etc/os-release; echo $VERSION_ID)/packages-microsoft-prod.deb
sudo dpkg -i packages-microsoft-prod.deb && sudo apt-get update
sudo apt-get install -y msodbcsql18 unixodbc-dev
# 代码会依次尝试 ODBC Driver 18 / 17 / FreeTDS，自签证书默认 TrustServerCertificate=yes
```

**各库注意事项**：

- **MySQL**：建库时建议 `utf8mb4` 字符集（连接串默认也是）；连接串里 `charset=` 可覆盖。
  表/索引重复创建由启动逻辑自动容忍（幂等）。
- **OceanBase**：走 MySQL 协议（`oceanbase://`，默认端口 2881），请用 **MySQL 模式租户**连接；
  Oracle 模式租户的语法差异较大，暂未适配。
- **Oracle**：库名位置写**服务名**（service name），如 `ORCLPDB1`，不是 SID；用户需要有
  `CREATE TABLE / CREATE INDEX` 权限（用自带表空间即可）。`oracledb` thin 模式支持 Oracle 12.1+，
  无需装 Oracle Instant Client。
- **SQL Server**：`sqlserver://` 与 `mssql://` 均可；需要系统装有微软 ODBC Driver 17/18（或 FreeTDS）。
- **SQLite**：零依赖、单人自部署足够；多进程（gunicorn 多 worker）并发写时性能一般，
  生产多用户场景建议换 PostgreSQL / MySQL。
- **换数据库 = 换个连接串**：表结构首次启动自动建；但**数据不会自动迁移**，
  需要搬历史数据时先在旧库导出（`pg_dump` / `mysqldump` 等）再自行导入。
- `db/schema.sql` 是 PostgreSQL 方言的「正本」导出（`tools/dump_schema.py`），
  仅给 PostgreSQL 手工建表用；其它数据库直接启动应用自动建表即可。

### 地址簿：共享地址，单份数据

账户本体在 `hl_accounts`，归属关系在 `hl_account_owners`（地址 × 用户，多对多）：

- 每人只看得到、只管得了自己地址簿里的条目；同一地址可被多人添加，**成交 / 资金费 / 快照 / 挂单 / 游标只有一份**。
- 每个用户可以给共享地址起自己的别名（`hl_account_owners.label`，为空时回落到账户默认名）。
- 移除规则：`DELETE /api/accounts/<address>` 只解除**本人**归属，返回 `status: released`；
  当最后一个持有者移除时返回 `status: purged`，该地址的成交、资金费、快照、挂单、同步游标一并删除。
- 地址会写进 URL（`?address=…&since=…`），收藏、分享、刷新都不丢；`HL_AUTOLOAD=0` 可关掉「打开即取数」。

### 用户体系：注册 / 注销 / 管理员

`hl_users` 一行就是一个可登录账号（用户名、PBKDF2 哈希、邮箱、角色、最近登录）。邮箱必填，
用于接收报告和找回密码验证码。

- **自助注册**：登录页「注册账号」→ `/register` → 用户名 / 显示名 / 邮箱 / 密码，成功后自动登录，角色 `user`。
  用户名只允许字母、数字、`_ . @ -`（1-64 位），邮箱不能与已有账号重复。`HL_OPEN_REG=0` 可关闭自助注册。
- **注销账号**：「系统设置 → 注销账号」输入登录密码确认 → `POST /api/deregister` 删除账号、密码哈希、
  重置码、`email_report:<用户名>` 设置、地址归属；他独占的地址连带清除，与他人共享的留给别人；
  会话立即失效、报告缓存清空。系统里唯一的管理员不能自行注销。
- **管理员**：「系统设置 → 用户管理」新增用户、重置密码、删除用户（不能删自己，至少保留一个管理员）。
  页面不提供限速与 SMTP 修改入口——这两个只在 `config.env` 里配。
- **忘记密码**：登录页「忘记密码」→ 填用户名或邮箱 → 6 位验证码发到绑定邮箱（10 分钟有效、一次性）→ 设新密码。
- 普通用户（`user` 角色）只能用看板、自己的地址簿和自己的邮件设置，不能管理用户，也看不到 SMTP / 限速状态。

实现要点：

- 密码只存 `pbkdf2_sha256$200000$<盐>$<哈希>`，20 万轮 + 每账号随机盐，校验用 `hmac.compare_digest`；
  明文既不落库也不落文件。
- 会话是 Flask 签名 Cookie（`hl_sess`）：`HttpOnly`、`SameSite=Lax`，默认 12 小时滑动过期；签名密钥首次运行
  生成并存 `hl_settings.session_secret`（多实例一致），也可用 `HL_SECRET_KEY` 覆盖，或 `HL_SECRET_FILE` 指定文件。
- 同一 IP 10 分钟内错 5 次密码锁定 300 秒，锁定期间密码正确也拒绝。
- 未初始化时页面跳 `/setup`、`/api/*` 返回 409 `{"setup": true}`；数据库不可用返回 503。
- 全站启用 `CSP`、`X-Frame-Options: DENY`、`nosniff`、`no-referrer`；登录页与 API 响应带 `no-store`。
- HTTPS 部署时设 `HL_COOKIE_SECURE=1`，Cookie 才会带 `Secure`。

忘了管理员密码、又没配 SMTP 时，用命令行兜底（直接连库，不依赖服务是否在跑）：

```bash
python3 tools/set_password.py admin --email you@x.com   # 不存在则新建，存在则重置密码
python3 tools/set_password.py --list                    # 查看已有账号
```

### 增量同步与历史数据

每个账户、每类数据（`fills` / `funding`）在 `hl_sync_state` 里存两个时间点：`cursor_ms`（已完整同步到的位置）、
`floor_ms`（库里最早覆盖到的位置）。

| 场景 | 实际请求区间 |
| --- | --- |
| 第一次同步 | `[起始日期, 现在)`，一次拉完历史 |
| 之后每次 | `[cursor − 2 小时, 现在)`，只补新增；重叠窗口用来接回接口迟到 / 回补的成交 |
| 报告起始日期调早了 | 只补 `[新 since, floor)` 缺口，中间已有数据不重下 |
| 起始日期没变 | 只有尾部窗口，通常几十笔就结束 |
| 接口失败 | 游标不推进、已有数据不丢，下次从原位置重试；报告用库里的数据照常出 |

写入靠主键（成交 `address+tid`、资金费 `address+time+coin+hash`）+ `ON CONFLICT DO NOTHING`，重复拉同一区间
也不会多出行。权益 / 持仓 / 挂单是「当前值」，每次同步各取一次存成快照；接口挂了用上一份快照兜底，
报告里会标注数据是旧的。

后台补齐（可选，建议放在 cron / systemd timer）：

```bash
HL_DATABASE_URL=... python3 tools/sync.py --since 2026-09-18   # 地址簿全部账户
python3 tools/sync.py --address 0x...                          # 只同步单个地址
```

多 worker 下同一账户的同步在进程内加了锁；写入本身幂等，最坏只是多打几次接口。

### 外部缓存（可选）：Redis / Valkey / Memcached

`ReportService` 默认用进程内字典缓存。要启用外部共享缓存，在 `config.env` 里加一行（四选一，其余注释掉）：

```ini
# HL_CACHE_URL=redis://127.0.0.1:6379/0      # Redis（redis-py）
# HL_CACHE_URL=valkey://127.0.0.1:6379/0     # Valkey（同一个驱动）
# HL_CACHE_URL=rediss://cache-host:6379/0    # Redis over TLS
# HL_CACHE_URL=memcached://127.0.0.1:11211   # Memcached（pymemcache）
```

再装上对应驱动（不装不影响启动，只是不会启用外部缓存）：

```bash
pip install redis        # 或 pip install pymemcache
```

- 不填 / 注释掉 `HL_CACHE_URL`：只用进程内缓存，功能不变。
- 填写后启动即生效，日志会打印「外部缓存已启用：redis / memcached」。
- 读取顺序：外部缓存 → 进程内缓存 → 重新计算；`force=1` 会同时失效两层。
- 键前缀 `hl:cache:`，值存 JSON，TTL 与进程内缓存一致（`HL_CACHE_TTL` 秒）；Memcached 的键做 sha1 截断。
- 也兼容环境变量别名：`HL_REDIS_URL` / `HL_VALKEY_URL` / `HL_MEMCACHED_URL`。
- 驱动没装、协议不支持或连不上：记 warning 后本次不启用，服务照常启动（不会因为缓存挂掉）。

### 消息队列削峰填谷（可选）：Kafka / RabbitMQ / RocketMQ / Redis

用户变多后同步请求会集中打向 Hyperliquid。要启用队列，在 `config.env` 里加一行（五选一，其余注释掉）：

```ini
# HL_QUEUE_URL=redis://127.0.0.1:6379/0      # Redis / Valkey LIST（LPUSH / BRPOP，键 hl:sync:jobs）
# HL_QUEUE_URL=kafka://10.0.0.1:9092         # Kafka，topic hl-sync-jobs
# HL_QUEUE_URL=rabbitmq://10.0.0.1:5672      # RabbitMQ，durable queue hl-sync-jobs
# HL_QUEUE_URL=amqp://user:pass@host:5672/vh # RabbitMQ 带认证 / vhost
# HL_QUEUE_URL=rocketmq://10.0.0.1:9876      # RocketMQ，topic hl-sync-jobs
# HL_QUEUE_URL=redis://:密码@host:6379/0     # Redis 带密码（用户名留空）

# 生产建议：Web 侧不起应用内 worker，消费交给独立进程
# HL_QUEUE_WORKER=0
# HL_QUEUE_WORKERS=1
```

驱动：

```bash
pip install redis        # 或 kafka-python / pika / rocketmq-client-python
```

配置后的行为：

- 消息体是 JSON：`address`、`label`、`since_ms`、`queued_at`。
- 消费端两种跑法：
  - 应用内线程：默认开启（`HL_QUEUE_WORKER=1`，线程数 `HL_QUEUE_WORKERS`，默认 1）；
  - 独立进程（**生产推荐**）：`python3 -m hl.worker`，并把 `config.env` 里的 `HL_QUEUE_WORKER` 设为 `0`。
    出网请求集中在一个进程，限速才是真正的全局总量。
- 入队失败自动回落原地同步，任务不会丢；`/api/accounts/sync` 在队列模式下返回 `{"ok": true, "queued": N}`；
  `/api/report` 的 `sync.mode` 变成 `queued`，并在 `warnings` 里提示「本次先展示库里已有数据」。
- 不填 / 注释掉 `HL_QUEUE_URL`：请求内原地同步，行为与单机版一致。
- 驱动没装或连不上：记 warning 后不启用队列，退回内联同步。

#### Kafka 带账号密码 / TLS（含 Aiven、Confluent Cloud）

云上的 Kafka 普遍要求 SASL_SSL，凭据写在 URL 的 userinfo 里，**多个 broker 用逗号分隔，协议前缀只写一次**：

```ini
HL_QUEUE_URL=kafka://user:password@b1.example.com:12211,b2.example.com:12211
HL_KAFKA_SECURITY_PROTOCOL=SASL_SSL       # 不填时：有凭据→SASL_SSL，无凭据→PLAINTEXT
HL_KAFKA_SASL_MECHANISM=SCRAM-SHA-256     # SCRAM-SHA-256 / SCRAM-SHA-512 / PLAIN
HL_KAFKA_SSL_CA=/app/certs/ca.pem         # 服务端 CA，Aiven 等云厂商必须填
HL_KAFKA_SSL_CHECK_HOSTNAME=1             # 证书主机名校验，自签证书调试时可设 0
```

- 密码里有 `@ : / %` 等字符时用百分号编码（`@` 写成 `%40`），代码会先解码再交给 SASL，**不会**把 `user:pass@` 拼进 broker 地址。
- `HL_KAFKA_SSL_CERT` / `HL_KAFKA_SSL_KEY` 只在双向认证（mTLS）时需要。
- `HL_KAFKA_LOG_LEVEL` 控制 kafka-python 日志，默认 `WARNING`；排查连接问题时可临时设为 `DEBUG`。
- RabbitMQ / amqp 的 URL 也支持 `user:pass@host:5672/vhost` 形式；`HL_RABBITMQ_LOG_LEVEL` 控制 pika 日志（同样默认 `WARNING`）。
- 验证：启动后访问 `/api/health`，`infra.queue` 里的 `servers` 应该只有 `host:port`，并且出现 `security_protocol`。

Aiven 示例（CA 证书要从控制台下载后挂进容器，web / worker / scheduler 三个服务都要挂）：

```yaml
services:
  worker:
    volumes:
      - ./certs/aiven-ca.pem:/app/certs/ca.pem:ro
```

### 出网限速（防 Hyperliquid 限流）

在 `config.env` 里设 `HL_API_RATE_MIN_MS=200`：**相邻两次 Hyperliquid 请求的最小间隔**
（毫秒，0-60000，默认 200，0 = 不限速）。只从配置文件读一次，改完重启服务生效；
页面上「系统设置 → 运行状态」只展示当前生效值，没有输入框，`POST /api/rate-limit` 返回 409。

含义与边界：

- 限速器是**进程内**的线程安全「最小间隔」闸口。多进程部署时每个进程各自限速，总速率约为
  `进程数 × (1000 / min_interval_ms)`；要严格的全局总量，请把出网集中到单个 worker 进程。
- 所有消费者都在真正调接口前过闸：历史分页、`fetch_state`、`fetch_spot`、`fetch_open_orders`。

### 邮件报告（按用户）

右上角「邮件报告」：**什么时候发**（每天定时 `HH:MM`，或每隔 N 小时）、**发给谁**（多个邮箱）、
**报告范围**（起始日期 + 地址，留空 = 自己地址簿全部账户），并可「发送测试邮件」「立即发送报告」。
设置存 `hl_settings.email_report:<用户名>`，每个用户一份、互不影响；定时任务逐个用户检查，到点用该用户自己的
地址簿出报告，没填收件人时默认发到他绑定的邮箱。

- **SMTP 只在配置文件里配**：写 `config.env` 的 `HL_SMTP_HOST` / `HL_SMTP_PORT` / `HL_SMTP_SEC` /
  `HL_SMTP_USER` / `HL_SMTP_PASS` / `HL_SMTP_FROM` / `HL_SMTP_NAME`，重启生效。页面上只显示
  「已配置（来自配置文件）」或「未配置」，没有表单，`POST /api/smtp` 返回 409；数据库里即使留着旧的
  `hl_settings.smtp` 也不会被读取。密码只读不回显。QQ 邮箱示例：`smtp.qq.com`、端口 `465`、加密 `ssl`、授权码即密码。
- 「每天定时」按报告时区（默认 UTC+8）解释，当天时间已过就发明天；「间隔」模式从上次发送时间起算。
- 发送前先写 `last_sent` 再发信，中途崩溃不会在下个周期重发轰炸；多个进程并发发送由锁文件挡住。
- `HL_EMAIL_SCHEDULER=0` 可关闭 worker 内线程，改用 `python3 -m hl.scheduler` 单独跑一个调度进程。

## HTTP 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/setup` | 首次初始化页：库里还没有用户时开放 |
| POST | `/setup` | 提交管理员账号；成功 303 进看板，校验失败 400（之后该地址自动失效） |
| GET | `/login` | 登录页（未登录访问任何页面都会跳这里，`?next=` 登录后回原页）；未初始化则跳 `/setup` |
| POST | `/login` | 校验账号密码，成功写签名会话 Cookie，失败 401 / 锁定 429 |
| GET | `/register` | 自助注册页（免登录；`HL_OPEN_REG=0` 时提示联系管理员） |
| POST | `/register` | 注册自己的账号（用户名 / 显示名 / 邮箱必填 / 密码，角色 user），成功 303 自动登录 |
| POST | `/api/deregister` | 注销自己的账号：验证密码后清除本人全部痕迹（需登录；唯一管理员不能自行注销） |
| POST | `/logout` | 退出登录，清会话 |
| POST | `/api/password` | 改当前账号密码，body `{"old": "…", "new": "…"}`（新密码 ≥8 位） |
| GET | `/forgot` | 忘记密码页（用户名或邮箱 → 邮箱验证码 → 新密码） |
| POST | `/api/forgot` | 给某账号的邮箱发 6 位重置验证码（免登录，10 分钟有效） |
| POST | `/api/reset` | 用户名 + 验证码 + 新密码 → 重置密码（免登录，验证码一次性） |
| GET | `/api/me` | 当前用户资料（用户名 / 显示名 / 邮箱 / 角色 / 账户数，需登录） |
| POST | `/api/me` | 修改自己的显示名与邮箱（需登录） |
| GET | `/api/users` | 用户列表（需管理员） |
| POST | `/api/users` | 新增用户 `{username, password, email, role}`（需管理员） |
| POST | `/api/users/<name>/password` | 重置该用户密码（需管理员） |
| DELETE | `/api/users/<name>` | 删除用户（需管理员，不能删自己 / 最后一个管理员；其独占地址的数据一并清除） |
| GET | `/api/rate-limit` | 查看出网限速（相邻请求最小间隔毫秒数 + `locked: true` + `hint`，只读，需管理员） |
| POST | `/api/rate-limit` | 已下线：返回 409，值只在 `config.env` 的 `HL_API_RATE_MIN_MS` 里设 |
| GET | `/` | 看板页面（需登录） |
| GET | `/api/report` | 增量同步 + 归因，返回 JSON（需登录）。参数：`address`（可重复）、`addresses`（逗号分隔）、`since=YYYY-MM-DD`、`tz=8`、`force=1` 跳过缓存。未配数据库返回 503 |
| GET | `/api/accounts` | 地址簿列表（含每户成交 / 资金费笔数、最近同步时间与结果，需登录） |
| POST | `/api/accounts` | 新增 / 改名账户 `{address, label}`；返回 `created`、`shared`、`owners`（同一地址可多人持有，需登录） |
| DELETE | `/api/accounts/<address>` | 从本人地址簿移除：仍有他人持有时 `released`（数据保留），最后一户移除时 `purged`（历史数据清除，需登录） |
| POST | `/api/accounts/sync` | 立即增量同步：带 `address` 只同步一个，不带就同步全部；配了队列则投递任务并返回 `queued` 数量（需登录） |
| GET | `/api/db/status` | 存储状态与库内统计（账户数 / 成交笔数 / 资金费条数，需登录） |
| GET | `/api/health` | 健康检查（唯一免登录接口）：`db.configured/connected` + `infra`（缓存 / 队列 / worker / 限速），不返回账户数据 |
| GET | `/api/config` | 默认配置（起始日期 / 时区 / 缓存秒数 / 最大账户数 / 存储信息 / `infra` / `open_register` / `needs_setup`，需登录） |
| GET | `/api/smtp` | 查看发件 SMTP（`configured` / `desc` / `locked: true`，**不回传密码**） |
| POST | `/api/smtp` | 已下线：返回 409，SMTP 只在 `config.env` 的 `HL_SMTP_*` 里设 |
| GET | `/api/email/settings` | 读取邮件报告设置（频率 / 收件人 / 运行状态，含 SMTP 概要，不含密钥，需登录） |
| POST | `/api/email/settings` | 保存邮件报告设置（`mode` 只支持 `daily` / `interval`，需登录） |
| POST | `/api/email/test` | 发一封测试邮件验证 SMTP 连通性（需登录） |
| POST | `/api/email/send-now` | 立即生成并发送一封完整报告邮件（需登录） |

`/api/report` 返回结构（前端直接可用）：

| 字段 | 说明 |
| --- | --- |
| `ok` / `mode` | 是否成功、单账户 `single` 或多账户 `multi` |
| `tz` / `since` / `generated_at` | 时区、起始日期、生成时间 |
| `cached` / `age` / `cached_driver` | 仅在命中缓存时出现：缓存年龄（秒）与来源驱动 |
| `refresh_in` | 距本缓存过期的秒数 |
| `address_text` | 单账户为地址，多账户为「N 个子账户」 |
| `period` / `stats` / `account` | 区间首末时间、核心指标（净盈亏 / 手续费 / 资金费 / 胜率 / 盈亏比 / 最大回撤）、账户资产 |
| `accounts[]` | 每个子账户的 `stats` / `account` / `positions` / `orders` / `cum` 与本次 `sync` 明细 |
| `coins` / `dirs` / `daily` / `cum` / `heatmap` | 币种归因、方向归因、日序列、累计曲线、时段热力图 |
| `assets_now` / `assets_curve` | 当前总资产，以及由日累计净盈亏反推的总资产曲线 |
| `positions` / `orders` / `order_summary` | 当前持仓、当前挂单（含类型 / 触发价 / reduce-only / TP-SL）、挂单汇总 |
| `top` / `bottom` / `best` / `worst` | 盈亏排行与最佳 / 最差交易 |
| `insights` / `warnings` | 文字结论与数据提示（接口失败、快照过期、队列排队等） |
| `storage` | `enabled` / `driver` / `dsn`（脱敏）/ `schema_version` |
| `sync` | `mode`（`incremental` 或 `queued`）、本次新增与累计笔数、请求数、`errors`（失败账户数）、`synced_at`、逐账户明细 |

## 项目结构

```
hyperliquid-web/
├─ app.py                  Flask 应用：路由、参数校验、错误码、基础设施装配
├─ db/schema.sql           建表语句（由 tools/dump_schema.py 从 hl/schema.py 生成）
├─ config.env.example      部署配置样例：数据库 / 缓存 / 队列 / SMTP（复制成 config.env 使用）
├─ docker-compose.yml      PostgreSQL + Redis + Web + worker + scheduler 一键部署
├─ hl/
│  ├─ db.py                数据库连接层：六种数据库统一接入（PostgreSQL / MySQL / OceanBase / Oracle / SQL Server / SQLite）
│  ├─ schema.py            表结构（schema v4）、索引与旧库迁移
│  ├─ store.py             读写 SQL：账户与多对多归属、成交、资金费、快照、挂单、游标、用户、设置、重置码
│  ├─ sync.py              增量同步引擎：尾部窗口 + 缺口回补 + 失败不推游标；出网前限速
│  ├─ client.py            接口客户端：分页抓成交（2000 / 页）、30 天窗口资金费、重试与去重
│  ├─ analytics.py         归因分析：指标、币种 / 方向归因、日序列、总资产反推曲线
│  ├─ service.py           编排：同步 → 读库 → 归因 → 挂单归一化 → JSON；两级缓存 + 队列分发
│  ├─ cache.py             外部缓存（可选）：Redis / Valkey / Memcached
│  ├─ mq.py                消息队列（可选）：Kafka / RabbitMQ / RocketMQ / Redis
│  ├─ ratelimit.py         出网限速器：最小间隔，值来自 HL_API_RATE_MIN_MS
│  ├─ worker.py            队列消费者：应用内线程或独立进程 python3 -m hl.worker
│  ├─ auth.py              鉴权：/setup、/login、/register、注销、找回密码、会话、登录限流
│  ├─ i18n.py              界面双语：zh → en 词典、Cookie hl_lang、HL_DEFAULT_LANG
│  ├─ dialects.py          SQL 方言翻译：一套标准 SQL → 六种数据库（幂等写入 / 占位符 / 建表类型）
│  ├─ mailer.py            邮件报告：读配置文件的 SMTP、每用户订阅设置、发送、邮件 HTML 渲染
│  ├─ scheduler.py         邮件定时发送：后台线程 + 跨进程锁（可独立进程运行）
│  └─ config.py            地址格式校验（账户只从页面添加）
├─ templates/              index / login / register / setup / forgot 页面
├─ static/css/app.css      深色主题
├─ static/js/charts.js     SVG 图表：累计净盈亏、总资产、每日柱、币种条形
├─ static/js/app.js        取数、渲染、URL 状态、地址簿、邮件与系统设置面板
├─ tools/set_password.py   命令行重建 / 重置账号
├─ tools/sync.py           命令行 / 定时任务：只补增量
├─ tools/dump_schema.py    导出 db/schema.sql，--check 校验是否过期
├─ tools/snapshot.js       把接口 JSON 渲染成单文件静态快照（归档 / 自检）
├─ tests/                  test_db.py / test_api.py / test_url_state.js + fixtures
├─ Dockerfile
└─ requirements.txt        核心依赖 + 注释掉的可选驱动
```

## 配置

### 1. 唯一配置入口：`config.env`

**数据库、缓存、队列、发件邮箱、进程角色、对外访问、出网限速，只有这一个来源。** 页面上没有任何保存
基础设施配置的入口：SMTP 与限速只显示状态（`POST` 均返回 409），缓存 / 队列只显示 driver。

加载顺序：`HL_CONFIG_FILE` 指定的文件 → 项目根目录 `config.env` → 项目根目录 `.env`；同一个键若环境变量
已存在，则以环境变量为准。文件在应用启动最前面读取，所以 `HL_DATABASE_URL` / `HL_CACHE_URL` /
`HL_QUEUE_URL` / `HL_SMTP_*` / `HL_API_RATE_MIN_MS` 都在建连与起线程之前生效——一个文件配完，无需 `export`。
`config.env.example` 是完整样例（含生产部署写法，可直接 `cp` 后改）；`config.env` / `.env` 含密码，已在
`.gitignore` 与 `.dockerignore` 中，只需把样例提交进仓库。

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HL_DATABASE_URL` | 空 | **必填**。PostgreSQL 连接串，如 `postgresql://user:pass@db-host:5432/hyperliquid`；不配则页面提示未连接、`/api/report` 返回 503 |
| `DATABASE_URL` | 空 | 同上，`HL_DATABASE_URL` 没配时的候补 |
| `HL_PG_HOST` / `HL_PG_PORT` / `HL_PG_DB` / `HL_PG_USER` / `HL_PG_PASSWORD` / `HL_PG_SSLMODE` | — | 不想写一长串 DSN 时分项拼，默认端口 5432 |
| `HL_CACHE_URL` | 空 | 外部缓存：`redis://` / `rediss://` / `valkey://` / `memcached://`；不填即不启用。别名 `HL_REDIS_URL` / `HL_VALKEY_URL` / `HL_MEMCACHED_URL` |
| `HL_QUEUE_URL` | 空 | 消息队列：`redis://` / `kafka://` / `rabbitmq://` / `amqp://` / `rocketmq://`；不填即不启用。别名 `HL_MQ_URL` |
| `HL_KAFKA_SECURITY_PROTOCOL` / `HL_KAFKA_SASL_MECHANISM` | 有凭据时 `SASL_SSL` / `SCRAM-SHA-256` | Kafka 连接协议与 SASL 机制：`PLAINTEXT` / `SSL` / `SASL_PLAINTEXT` / `SASL_SSL`；`SCRAM-SHA-256` / `SCRAM-SHA-512` / `PLAIN` |
| `HL_KAFKA_SSL_CA` / `HL_KAFKA_SSL_CERT` / `HL_KAFKA_SSL_KEY` / `HL_KAFKA_SSL_CHECK_HOSTNAME` | — / — / — / `1` | Kafka TLS：服务端 CA、双向认证证书与私钥路径、是否校验证书主机名 |
| `HL_KAFKA_LOG_LEVEL` | `WARNING` | kafka-python 日志级别，排查连接问题时设 `DEBUG` |
| `HL_SMTP_HOST` / `HL_SMTP_PORT` / `HL_SMTP_USER` / `HL_SMTP_PASS` / `HL_SMTP_SEC` / `HL_SMTP_FROM` / `HL_SMTP_NAME` | — | 发件邮箱，唯一来源。不填 `HL_SMTP_HOST` 时邮件报告与找回密码验证码不可用；旧库里的 `hl_settings.smtp` 不再读取 |
| `HL_API_RATE_MIN_MS` | `200` | 出网限速：相邻两次 Hyperliquid 请求的最小间隔（毫秒，0-60000，0 = 不限速） |
| `HL_CONFIG_FILE` | `./config.env` | 配置文件路径；一行一个 `KEY=VALUE`，已存在的环境变量优先（也支持 `.env`） |
| `HL_DB_REQUIRED` | `0` | 设 `1` 时数据库初始化失败直接退出（默认只记日志、服务继续起，便于排查启动问题） |

### 2. 运行参数

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HL_HOST` / `HL_PORT` | `127.0.0.1` / `8000` | 监听地址（容器内已设 `0.0.0.0`） |
| `HL_HISTORY_SINCE` | `2026-09-18` | **首次**同步的起始日期（之后走增量，不再受它影响）；`HL_SINCE` 作候补 |
| `HL_SINCE` | `2026-09-18` | 页面起始日期默认值 |
| `HL_SYNC_OVERLAP_SEC` | `7200` | 每次增量向前重叠的秒数，用来接回迟到成交 |
| `HL_TZ` | `8` | 展示时区（东八区） |
| `HL_CACHE_TTL` | `60` | 报告缓存秒数（进程内与外部缓存共用） |
| `HL_MAX_ACCOUNTS` | `10` | 单次最多分析账户数 |
| `HL_AUTOLOAD` | `1` | 打开首页是否自动加载地址簿；`0` 只显示按钮 |
| `HL_OPEN_REG` | `1` | 是否开放自助注册；`0` 关闭 |
| `HL_DEFAULT_LANG` | `zh` | 界面默认语言（`zh` 中文 / `en` English）；浏览器切换后记在 Cookie `hl_lang`，优先于本项。只影响页面界面，邮件报告与日志保持中文 |
| `HL_QUEUE_WORKER` | `1` | 是否在应用内启动队列消费线程；多进程部署建议设 `0` |
| `HL_QUEUE_WORKERS` | `1` | 应用内消费线程数（未配队列时无效） |
| `HL_LOG_LEVEL` | `INFO` | 日志级别（`DEBUG` 会打印每次分页请求） |
| `HL_SECRET_KEY` | 空 | 会话签名密钥；不设则由数据库生成并保存（多实例自动一致） |
| `HL_SECRET_FILE` | `<应用目录>/.secret_key` | 数据库不可用时落盘保存密钥的路径 |
| `HL_SESSION_HOURS` | `12` | 会话有效期（小时，滑动刷新） |
| `HL_COOKIE_SECURE` | `0` | 设 `1` 后 Cookie 带 `Secure`，HTTPS 下必须开 |
| `HL_TRUST_PROXY` | `1` | 是否采信 `X-Forwarded-For` 作为客户端 IP |
| `HL_EMAIL_SCHEDULER` | `1` | 是否随服务启动邮件定时线程 |
| `HL_BASE_URL` | 空 | 邮件里「打开看板」链接前缀，如 `https://hl.example.com` |
| `HL_DEBUG` | `0` | 设 `1` 用 Flask 调试模式跑 `python3 app.py`（不要用于生产） |

### 3. 业务数据（存数据库，页面上增删改）

基础设施配置不在这里——它们在 `config.env`。下表是业务数据：

| 配置 | 存放位置 | 页面上改 |
| --- | --- | --- |
| 账户地址 / 默认别名 / 备注 | `hl_accounts` | 「地址簿」新增、改名、删除 |
| 地址归属（谁持有哪个地址、各自的别名） | `hl_account_owners` | 「地址簿」增删自动维护；最后一户移除时连带清除历史数据 |
| 登录用户 / 密码哈希 / 邮箱 / 角色 / 最近登录 | `hl_users` | `/setup` 或 `/register`；「系统设置」改密码 / 邮箱、注销；管理员增删用户 |
| 会话签名密钥 | `hl_settings.session_secret` | 不需要手动改 |
| 邮件报告频率 / 收件人 / 范围 / 发送状态（每用户一份） | `hl_settings.email_report:<用户名>` | 「邮件报告」面板（各改各的） |

## 测试

```bash
python3 tests/test_db.py           # 存储层：建表 / 用户与设置 / 幂等 / 游标 / 缺口回补 / 共享地址 / 缓存 / 队列 / 限速 / 六库方言翻译
python3 tests/test_api.py          # 接口与链路：初始化 / 鉴权 / 注册注销 / 共享地址 / 队列分发 / 限速 / 邮件 / 渲染 / 界面双语
node tests/test_url_state.js       # 前端：URL 状态、重查、地址簿自动加载
```

默认用 sqlite 与假驱动（不联网、不需要 PostgreSQL）。想用真 PostgreSQL 跑存储测试：
`HL_TEST_PG_URL=postgresql://user:pass@host:5432/hl_test python3 tests/test_db.py`（会往那个库写数据，别指向生产库）。

## 常见问题

**Q：不配缓存 / 消息队列会有影响吗？**
不会。没配时完全走原来的路径：进程内缓存 + 请求内同步。缓存 / 队列都是「配了才启用」的可选加速与削峰手段。

**Q：Kafka 一直报 `Connection failed: label empty or too long`？**
两个原因：一是把 `user:password@` 也当成了 broker 地址（旧版本 bug，现已修复：URL 里的凭据会被拆出来交给 SASL）；
二是密码里的 `@` / `:` 没做百分号编码，导致从后往前拆 `@` 时拆错。确认 `HL_QUEUE_URL` 是
`kafka://user:password@host:port` 这种形式，特殊字符先编码；云厂商还要求配 `HL_KAFKA_SSL_CA`。

**Q：点了「分析」数据没变？**
报告有 `HL_CACHE_TTL` 秒缓存（默认 60）。加 `force=1` 或等缓存过期；配了外部缓存时 `force=1` 会同时清两层。

**Q：首次分析很慢？**
首次要分页拉全量成交，大账户可能几十秒；之后只拉游标之后的增量。多账户串行同步，账户越多首次越慢。

**Q：地址簿里别人的地址我能加吗？**
能。同一地址可以被多个用户添加，数据只存一份；你删除只影响自己的归属，别人不受影响。

**Q：两个人共享一个地址，笔数会翻倍吗？**
不会。数据按地址存一份，每个用户只是多了一条归属记录和自己的别名。

**Q：忘了管理员密码？**
配了 SMTP 就走登录页「忘记密码」；没配就用 `python3 tools/set_password.py admin --email you@x.com` 直接重置。

**Q：数据库没连上会怎样？**
页面提示数据库未连接，`/api/report` 返回 503，`/api/health` 里 `db.connected=false`。

**Q：为什么页面上改不了 SMTP / 限速 / 缓存 / 队列？**
因为设计上只有一个配置入口：`config.env`。这些是部署级配置，散落在页面里会导致「改了但不生效」「多实例不一致」。
页面只显示状态（SMTP 是否已配置、缓存 / 队列 driver、当前限速），`POST /api/smtp` 与 `POST /api/rate-limit` 都返回 409。
要改就编辑 `config.env`（或 `docker compose` 里的环境变量）后重启服务。

**Q：页面上没有配置入口，怎么改发件邮箱？**
编辑 `config.env`：`HL_SMTP_HOST` / `HL_SMTP_PORT` / `HL_SMTP_SEC` / `HL_SMTP_USER` / `HL_SMTP_PASS` /
`HL_SMTP_FROM` / `HL_SMTP_NAME`，重启后在「邮件报告」里点「发送测试邮件」验证。

**Q：`docker compose` 起来了但页面连不上数据库？**
Compose 里数据库的主机名是服务名 `postgres`（缓存是 `redis`），不是 `127.0.0.1`。把 `config.env` 里的
`HL_DATABASE_URL` 改成 `postgresql://hl:<密码>@postgres:5432/hyperliquid`，缓存改成 `redis://redis:6379/0`。

## 安全说明

- 本服务不接触私钥、不签名、不下单，只读公开接口。
- 数据库里存着各用户邮箱、账户数据：**能读库就等于拿到这些**。请给服务单独的数据库账号，
  不要与其它系统共用凭据；`pg_dump` 备份按机密文件保管。
- **SMTP 授权码、数据库密码、队列 / 缓存密码全部在 `config.env`**（唯一配置入口，不再落库）：
  `chmod 600 config.env`、只给运行用户读；它已在 `.gitignore` / `.dockerignore` 中，不要提交、不要打进镜像，
  备份按机密文件保管。旧版本留在 `hl_settings.smtp` 里的记录已不再使用，建议删除。
- 生产必须套 HTTPS 反向代理（Nginx / Caddy）并设 `HL_COOKIE_SECURE=1`，本服务自身是明文 HTTP。
- `config.env` / `.env` 含数据库密码，已在 `.gitignore` / `.dockerignore` 中；不要提交、不要打进镜像。
- 发现安全问题时请不要在公开 issue 里贴连接串、账号或邮箱，先私下联系维护者。

## 贡献

- 提 issue 请附复现步骤、期望结果、实际结果，以及服务日志里的关键行（先去掉连接串等敏感信息）。
- 提 PR 前请先跑一遍上面三套测试；改动表结构时记得 `python3 tools/dump_schema.py` 重新生成 `db/schema.sql`。
- 代码风格：Python 3.8+ 兼容、无强制格式化工具，保持与现有文件一致（4 空格缩进、中文注释）。
- 不要提交 `config.env` / `.env` / `*.db` / `.secret_key` / 日志文件。

## 许可证

本项目采用 [Apache License 2.0](LICENSE) 开源。

允许商用、闭源二次分发与私有化部署；贡献者代码默认授予专利使用权，详见 LICENSE。

