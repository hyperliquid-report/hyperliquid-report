#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""存储与增量同步的单元测试（不需要 pytest、不需要外网、不需要 PostgreSQL）。

    python3 tests/test_db.py                  # 用临时 SQLite 跑
    HL_TEST_PG_URL=postgresql://... python3 tests/test_db.py   # 也可跑在真实 PostgreSQL 上

覆盖：建表语句与 db/schema.sql 一致、成交/资金费幂等写入、同步游标只进不退、
起始日期调早只补缺口、首次全量/之后增量、接口失败不推进游标、快照与挂单兜底。
"""

import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hl import db as hldb  # noqa: E402
from hl import store as hlst  # noqa: E402
from hl import sync as hlsync  # noqa: E402

FAILED = []
DAY = 86400 * 1000


def check(name, cond, detail=""):
    if cond:
        print("  ✓ %s" % name)
    else:
        print("  ✗ %s %s" % (name, detail))
        FAILED.append(name)


class Feed(object):
    """假接口：固定时间轴，按需生成成交；记录每次请求的区间。"""

    def __init__(self, now_ms, days=12, per_day=4):
        self.now = now_ms
        self.days = days
        self.step = DAY // per_day
        self.calls = []
        self.fail = False

    def _gen(self, a, b):
        out, t = [], max(a, self.now - self.days * DAY)
        t = (t // self.step + 1) * self.step
        while t < b and len(out) < 400:
            out.append({"coin": "BTC", "px": "100", "sz": "1", "side": "B", "dir": "Open Long",
                        "closedPnl": "2.5", "fee": "0.05", "time": t, "tid": t // 1000,
                        "hash": "0x%x" % t, "oid": t // 1000, "crossed": True})
            t += self.step
        return out

    def fetch_all_fills(self, user, a, b):
        self.calls.append(("fills", a, b))
        if self.fail:
            raise RuntimeError("接口挂了")
        return self._gen(a, b)

    def fetch_funding(self, user, a, b):
        self.calls.append(("funding", a, b))
        if self.fail:
            raise RuntimeError("接口挂了")
        return [{"time": a + 3600 * 1000, "hash": "f%d" % a,
                 "delta": {"coin": "BTC", "usdc": "0.5"}}] if not self.fail else []

    def fetch_state(self, user):
        if self.fail:
            raise RuntimeError("接口挂了")
        return {"marginSummary": {"accountValue": "100", "totalMarginUsed": "10",
                                  "totalNtlPos": "110"},
                "withdrawable": "90",
                "assetPositions": [{"position": {"coin": "BTC", "szi": "1", "entryPx": "100",
                                                 "positionValue": "110", "unrealizedPnl": "10",
                                                 "returnOnEquity": "0.1",
                                                 "leverage": {"value": 5}}}]}

    def fetch_spot(self, user):
        if self.fail:
            raise RuntimeError("接口挂了")
        return {"balances": [{"coin": "USDC", "total": "100", "hold": "100"}]}

    def fetch_open_orders(self, user):
        if self.fail:
            return [], False
        return [{"coin": "BTC", "side": "B", "sz": "1", "limitPx": "90", "oid": 7,
                 "timestamp": self.now}], True


def make_db():
    url = (os.getenv("HL_TEST_PG_URL") or "").strip()
    if url:
        db = hldb.Database(url)
        db.init_schema()
        return db, url
    path = os.path.join(tempfile.mkdtemp(), "hl-test.db")
    db = hldb.Database("sqlite:///" + path)
    db.init_schema()
    return db, "sqlite://" + path


def main():
    now = int(time.time() * 1000)
    now = now - (now % (3600 * 1000))  # 对齐整点，避免边界抖动
    now -= 90 * 1000  # 再挪开整点，避免正好落在假数据的 6 小时采样格上
    db, url = make_db()
    print("[建表 / 驱动]  %s" % hldb.safe_dsn(url))
    check("schema 版本已写入", db.schema_version() == 4, str(db.schema_version()))
    check("ping 正常", db.ping() is True)
    check("DSN 不含密码", "secret" not in hldb.safe_dsn("postgresql://u:secret@h:5432/db"))

    print("[schema.sql 与代码一致]")
    proc = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "dump_schema.py"), "--check"],
                          capture_output=True, text=True)
    check("db/schema.sql 未过期", proc.returncode == 0, (proc.stdout + proc.stderr).strip()[:200])

    print("[多数据库方言]")
    from hl import dialects as hd
    for dsn, want in [("postgresql://u:p@h/db", "postgresql"), ("postgres://u@h/db", "postgresql"),
                      ("mysql://u:p@h/db", "mysql"), ("mariadb://u:p@h/db", "mysql"),
                      ("oceanbase://u:p@h:2881/db", "oceanbase"),
                      ("oracle://u:p@h:1521/svc", "oracle"), ("oracledb://u:p@h/svc", "oracle"),
                      ("sqlserver://u:p@h/db", "sqlserver"), ("mssql://u:p@h/db", "sqlserver"),
                      ("sqlite:///tmp/x.db", "sqlite"), ("sqlite3://:memory:", "sqlite"),
                      ("mongodb://h", "unknown")]:
        check("识别 %s" % dsn.split(":")[0], hd.kind_of(dsn) == want,
              "%s -> %s" % (dsn, hd.kind_of(dsn)))
    check("占位符风格：pg/mysql 用 %s", hd.paramstyle("postgresql") == "format"
          and hd.paramstyle("mysql") == "format")
    check("占位符风格：sqlite/sqlserver 用 ?", hd.paramstyle("sqlite") == "qmark"
          and hd.paramstyle("sqlserver") == "qmark")
    check("占位符风格：oracle 用 :1", hd.paramstyle("oracle") == "numeric")

    upsert_nothing = ("INSERT INTO hl_settings (k, value) VALUES (%s, %s) "
                      "ON CONFLICT (k) DO NOTHING")
    upsert_update = ("INSERT INTO hl_fills (address, tid, hash, fee) VALUES (%s, %s, %s, %s) "
                     "ON CONFLICT (address, tid) DO UPDATE SET "
                     "hash = EXCLUDED.hash, fee = EXCLUDED.fee")
    m = hd.translate_upsert(upsert_nothing, "mysql")
    check("MySQL 幂等写入转 ON DUPLICATE KEY",
          m == "INSERT INTO hl_settings (k, value) VALUES (%s, %s) "
               "ON DUPLICATE KEY UPDATE k = k", m)
    check("列名是 k 时不会误加反引号", "`key`" not in m, m)
    m2 = hd.translate_upsert(
        "INSERT INTO hl_settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
        "mysql")
    check("MySQL 保留字 key 加反引号", m2.startswith("INSERT INTO hl_settings (`key`")
          and "ON DUPLICATE KEY UPDATE `key` = `key`" in m2, m2)
    m3 = hd.translate_upsert(upsert_update, "mysql")
    check("MySQL EXCLUDED → VALUES()", "hash = VALUES(hash)" in m3
          and "fee = VALUES(fee)" in m3 and "EXCLUDED" not in m3, m3)
    check("OceanBase 走 MySQL 方言",
          hd.translate_upsert(upsert_nothing, "oceanbase") ==
          hd.translate_upsert(upsert_nothing, "mysql").replace("hl_settings", "hl_settings"))

    o1 = hd.translate_upsert(upsert_update, "oracle")
    check("Oracle 转 MERGE INTO", o1.startswith("MERGE INTO hl_fills tgt USING")
          and "SELECT :1 AS address, :2 AS tid, :3 AS hash, :4 AS fee FROM DUAL" in o1
          and "WHEN MATCHED THEN UPDATE SET hash = src.hash" in o1, o1)
    o2 = hd.translate_upsert(upsert_nothing, "oracle")
    check("Oracle DO NOTHING 无 UPDATE 分支", "WHEN MATCHED" not in o2, o2)

    s1 = hd.translate_upsert(upsert_update, "sqlserver")
    check("SQL Server 转 MERGE + HOLDLOCK", "MERGE INTO hl_fills WITH (HOLDLOCK) AS tgt" in s1
          and "USING (VALUES (?, ?, ?, ?)) AS src (address, tid, hash, fee)" in s1
          and s1.rstrip().endswith(";"), s1)

    lim = "SELECT v FROM hl_meta WHERE k = %s LIMIT 1"
    check("pg/sqlite 原样", hd.translate_sql(lim, "sqlite") ==
          "SELECT v FROM hl_meta WHERE k = ? LIMIT 1")
    check("Oracle LIMIT 1 → FETCH FIRST", hd.translate_sql(lim, "oracle") ==
          "SELECT v FROM hl_meta WHERE k = :1 FETCH FIRST 1 ROWS ONLY")
    check("SQL Server LIMIT 1 → TOP 1", hd.translate_sql(lim, "sqlserver") ==
          "SELECT TOP 1 v FROM hl_meta WHERE k = ?", "")

    d_mysql = "\n".join(hd.statements_for("mysql"))
    check("MySQL 建表保留 IF NOT EXISTS", "CREATE TABLE IF NOT EXISTS hl_meta" in d_mysql)
    check("MySQL 建索引去掉 IF NOT EXISTS（不支持）",
          "CREATE INDEX IF NOT EXISTS" not in d_mysql
          and "CREATE INDEX idx_" in d_mysql)
    check("MySQL 索引列换 VARCHAR", "VARCHAR(64)" in d_mysql and "TEXT" in d_mysql)
    d_oracle = "\n".join(hd.statements_for("oracle"))
    check("Oracle DDL 用 VARCHAR2/NUMBER", "VARCHAR2(" in d_oracle and "NUMBER(19)" in d_oracle)
    check("Oracle 文本列不带 NOT NULL DEFAULT ''",
          "TEXT NOT NULL" not in d_oracle and "DEFAULT ''" not in d_oracle)
    d_mssql = "\n".join(hd.statements_for("sqlserver"))
    check("SQL Server DDL 用 NVARCHAR", "NVARCHAR(" in d_mssql)
    check("非 pg/sqlite 跳过 v3→v4 数据迁移",
          not any(s.strip().startswith("INSERT INTO") for s in hd.statements_for("mysql")))

    check("db.Database 带方言信息", db.kind == "sqlite" and db.paramstyle == "qmark",
          "%s/%s" % (db.kind, db.paramstyle))
    check("Oracle ping 走 DUAL", "DUAL" in hd.ping_sql("oracle")
          and "DUAL" not in hd.ping_sql("mysql"))
    check("Oracle 元数据表名大写", hd.table_name_for("oracle", "hl_users") == "HL_USERS")

    store = hlst.ReportStore(db)
    addr = "0x" + "a" * 40
    print("[账户]")
    check("新增账户（带归属）", store.upsert_account(addr, "主账户", owner="admin") is True)
    check("重复新增不重复插入", store.upsert_account(addr.upper(), "主账户2", owner="admin") is False)
    check("地址统一小写", store.get_account(addr)["address"] == addr)
    check("改名生效", store.get_account(addr)["label"] == "主账户2")
    store.upsert_account(addr, "主账户", owner="admin")
    addr_b = "0x" + "b" * 40
    store.upsert_account(addr_b, "别人的账户", owner="ops")
    # 同一地址可被多个用户共享：数据只存一份
    check("他人持有的地址也能添加（共享）", store.upsert_account(addr_b, "运营视角", owner="admin") is False)
    check("共享地址归属两个用户", len(store.owners_of(addr_b)) == 2)
    check("地址簿按用户隔离",
          [a["address"] for a in store.list_accounts(owner="admin")] == [addr, addr_b]
          and [a["address"] for a in store.list_accounts(owner="ops")] == [addr_b]
          and {a["address"] for a in store.list_accounts()} == {addr, addr_b})
    check("每人用自己的别名",
          [a["label"] for a in store.list_accounts(owner="admin") if a["address"] == addr_b] == ["运营视角"]
          and [a["label"] for a in store.list_accounts(owner="ops")] == ["别人的账户"])

    print("[登录用户 / 系统设置]")
    check("初始没有用户", store.count_users() == 0)
    u = store.create_user("admin", "hash-abc", "管理员", "admin@x.com")
    check("创建用户（含邮箱）", u and u["username"] == "admin" and u["email"] == "admin@x.com")
    check("重复创建不覆盖", store.count_users() == 1
          and store.get_user("admin")["password_hash"] == "hash-abc")
    check("按邮箱找人", store.find_user_by_email("ADMIN@X.com")["username"] == "admin")
    store.update_user_password("admin", "hash-def")
    check("改密码生效", store.get_user("admin")["password_hash"] == "hash-def")
    store.set_user_display("admin", "赵雪青")
    check("改显示名", store.get_user("admin")["display_name"] == "赵雪青")
    store.set_user_email("admin", "new@x.com")
    check("改邮箱", store.get_user("admin")["email"] == "new@x.com")
    u2 = store.create_user("ops", "hash-2", "运营", "ops@x.com", "user")
    check("普通用户可创建", u2["role"] == "user")
    check("列出用户", len(store.list_users()) == 2)

    import hashlib as _h
    code = "123456"
    chash = _h.sha256(("hl-reset:" + code).encode()).hexdigest()
    store.save_reset_code("admin", chash, ttl_minutes=10)
    check("验证码错误被拒", store.consume_reset_code("admin", _h.sha256(
        b"hl-reset:999999").hexdigest()) is False)
    check("验证码过期被拒", store.save_reset_code("admin", chash, ttl_minutes=0)
          is not None and store.consume_reset_code("admin", chash) is False)
    store.save_reset_code("admin", chash, ttl_minutes=10)
    check("验证码正确可通过", store.consume_reset_code("admin", chash) is True)
    check("验证码一次性", store.consume_reset_code("admin", chash) is False)
    store.delete_user("ops")
    check("删除用户连带清理", store.count_users() == 1
          and store.find_user_by_email("ops@x.com") is None)
    check("注销/删除用户后共享地址仍归他人",
          [o["username"] for o in store.owners_of(addr_b)] == ["admin"])
    check("设置默认值", store.get_setting("smtp", {"x": 1}) == {"x": 1})
    store.set_setting("smtp", {"host": "smtp.qq.com", "port": 465, "password": "p"})
    check("设置可回读", store.get_setting("smtp")["host"] == "smtp.qq.com")
    store.set_setting("smtp", {"host": "smtp.test.com"})
    check("设置覆盖写入", store.get_setting("smtp") == {"host": "smtp.test.com"})
    k1 = store.ensure_setting("session_secret", lambda: "k-one")
    k2 = store.ensure_setting("session_secret", lambda: "k-two")
    check("会话密钥只生成一次", k1 == "k-one" and k2 == "k-one")

    print("[成交 / 资金费 幂等]")
    feed = Feed(now)
    rows = feed._gen(now - 10 * DAY, now)
    n1 = store.save_fills(addr, rows)
    check("首次写入全部入库", n1 == len(rows), "%d vs %d" % (n1, len(rows)))
    check("重复写入 0 新增", store.save_fills(addr, rows) == 0)
    check("同批次内重复 tid 只写一条", store.save_fills(addr, rows[:2] + rows[:2]) == 0)
    check("资金费幂等", store.save_funding(addr, feed.fetch_funding(addr, now - DAY, now)) == 1
          and store.save_funding(addr, feed.fetch_funding(addr, now - DAY, now)) == 0)
    check("按时间过滤读取", len(store.load_fills(addr, now - 2 * DAY, now)) <= 8)
    check("读取还原原始结构", store.load_fills(addr)[0].get("coin") == "BTC")

    print("[共享地址的移除 / 注销清理]")
    # addr 现在只有 admin 持有，库里已有成交；再让 ops2 共享
    store.create_user("ops2", "hash-3", "运营2", "ops2@x.com", "user")
    store.upsert_account(addr, "ops2 视角", owner="ops2")
    check("同一地址两个用户共享", len(store.owners_of(addr)) == 2)
    before = store.count_fills(addr)
    st = store.remove_account_from_owner(addr, "ops2")
    check("他人持有时只解除本人关系", st == "released" and store.count_fills(addr) == before
          and store.get_account(addr) is not None and len(store.owners_of(addr)) == 1)
    st = store.remove_account_from_owner(addr, "admin")
    check("无人持有时彻底清除数据", st == "purged" and store.get_account(addr) is None
          and store.count_fills(addr) == 0 and store.get_cursor(addr, "fills") is None)
    # 注销用户（delete_user）：独有地址连带清除，共享地址留给别人
    addr_d = "0x" + "d" * 40
    store.upsert_account(addr_d, "ops2 独有", owner="ops2")
    store.upsert_account(addr_b, "ops2 也加共享", owner="ops2")
    store.save_fills(addr_d, rows[:5])
    store.delete_user("ops2")
    check("注销后独有地址连带清除", store.get_account(addr_d) is None
          and store.count_fills(addr_d) == 0)
    check("注销后共享地址留给他人", store.get_account(addr_b) is not None
          and [o["username"] for o in store.owners_of(addr_b)] == ["admin"])
    check("注销后账号与痕迹清除", store.count_users() == 1
          and store.get_setting("email_report:ops2") is None)
    # 给后续同步测试补回账户
    store.upsert_account(addr, "主账户", owner="admin")
    store.save_fills(addr, rows)

    print("[同步游标只进不退]")
    store.set_cursor(addr, "fills", now - 5 * DAY, floor_ms=now - 5 * DAY)
    store.set_cursor(addr, "fills", now - 9 * DAY)          # 更旧的时间点不应回退
    check("cursor 不回退", store.get_cursor(addr, "fills") == now - 5 * DAY,
          str(store.get_cursor(addr, "fills")))
    store.set_cursor(addr, "fills", floor_ms=now - 2 * DAY)  # 起点上移不应生效
    check("floor 只下移", store.get_floor(addr, "fills") == now - 5 * DAY,
          str(store.get_floor(addr, "fills")))

    print("[区间算法]")
    db2, _ = make_db()
    s2 = hlst.ReportStore(db2)
    s2.upsert_account(addr, "主账户")
    eng = hlsync.SyncEngine(s2, client_mod=feed)
    since = now - 20 * DAY
    r1 = eng.sync_account(addr, since_ms=since, now_ms=now)
    check("首次同步拉 since→now", [c for c in feed.calls if c[0] == "fills"][0][1] == since)
    check("首次入库有数据", r1["added_fills"] > 0 and r1["stored_fills"] == r1["added_fills"],
          str(r1))
    check("首次同步存了快照", bool(r1.get("snapshot_ts")))
    check("首次同步存了挂单", len(s2.load_orders(addr)["orders"]) == 1)

    feed.calls = []
    r2 = eng.sync_account(addr, since_ms=since, now_ms=now + 60 * 1000)
    spans = [c for c in feed.calls if c[0] == "fills"]
    check("第二次只拉增量窗口", spans and len(spans) == 1 and (spans[0][2] - spans[0][1]) <= 3 * 3600 * 1000,
          str(spans))
    check("第二次没有重复入库", r2["added_fills"] == 0, str(r2["added_fills"]))
    check("库内总笔数不变", r2["stored_fills"] == r1["stored_fills"])

    feed.calls = []
    r3 = eng.sync_account(addr, since_ms=since - 30 * DAY, now_ms=now + 120 * 1000)
    fills_calls = [c for c in feed.calls if c[0] == "fills"]
    check("起始日期调早只补缺口", len(fills_calls) == 2 and fills_calls[0][1] == since - 30 * DAY
          and fills_calls[0][2] == since, str(fills_calls))
    feed.calls = []
    r4 = eng.sync_account(addr, since_ms=since - 30 * DAY, now_ms=now + 180 * 1000)
    check("补过之后不再重复补", len([c for c in feed.calls if c[0] == "fills"]) == 1,
          str(feed.calls))

    print("[接口失败处理]")
    cursor_before = s2.get_cursor(addr, "fills")
    feed.fail = True
    before = r4["stored_fills"]
    r5 = eng.sync_account(addr, since_ms=since, now_ms=now + 240 * 1000)
    check("同步失败记录错误", bool(r5["error"]), str(r5.get("error")))
    check("失败不丢已有数据", s2.count_fills(addr) == before)
    check("失败不推进游标", s2.get_cursor(addr, "fills") == cursor_before,
          "%s vs %s" % (s2.get_cursor(addr, "fills"), cursor_before))
    live = eng.live_or_last(addr, r5)
    check("状态接口失败用上次快照", bool(live["state"]) and live["state_stale_ms"] is not None)
    check("挂单失败用上次快照", len(live["orders"]) == 1 and live["orders_stale_ms"] is not None)
    feed.fail = False

    print("[缓存 / 消息队列 / 限速]")
    import types
    from hl import cache as hlcache
    from hl import mq as hlmq
    from hl import ratelimit as hlrate

    check("未配置不用外部缓存", hlcache.cache_from_env({}) is None)
    check("未配置不用消息队列", hlmq.queue_from_env({}) is None)
    sys.modules.pop("redis", None)
    sys.modules.pop("pymemcache", None)
    check("驱动未安装时不启用缓存",
          hlcache.cache_from_env({"HL_CACHE_URL": "redis://127.0.0.1:6379/0"}) is None)
    check("驱动未安装时不启用队列",
          hlmq.queue_from_env({"HL_QUEUE_URL": "redis://127.0.0.1:6379/0"}) is None)
    check("不支持的协议不启用",
          hlcache.cache_from_env({"HL_CACHE_URL": "foo://x"}) is None
          and hlmq.queue_from_env({"HL_QUEUE_URL": "foo://x"}) is None)

    print("[Kafka URL 解析：凭据 / 多 broker / TLS]")
    servers, kw = hlmq.kafka_options(
        "kafka://avnadmin:AVNS_x%40y@kafka-1.aivencloud.com:12211,kafka-2:12211", {})
    check("凭据不进 broker 地址", servers == ["kafka-1.aivencloud.com:12211", "kafka-2:12211"], str(servers))
    check("带凭据默认 SASL_SSL + SCRAM-SHA-256",
          kw.get("security_protocol") == "SASL_SSL" and kw.get("sasl_mechanism") == "SCRAM-SHA-256")
    check("用户名密码解出且百分号解码",
          kw.get("sasl_plain_username") == "avnadmin" and kw.get("sasl_plain_password") == "AVNS_x@y")
    _s, kw2 = hlmq.kafka_options("kafka://127.0.0.1:9092", {})
    check("无凭据默认 PLAINTEXT 且不带 SASL 参数",
          kw2.get("security_protocol") == "PLAINTEXT" and "sasl_mechanism" not in kw2)
    _s, kw3 = hlmq.kafka_options("kafka://u:p@h:9092", {
        "HL_KAFKA_SECURITY_PROTOCOL": "SASL_PLAINTEXT", "HL_KAFKA_SASL_MECHANISM": "PLAIN"})
    check("可用环境变量覆盖协议与机制",
          kw3.get("security_protocol") == "SASL_PLAINTEXT" and kw3.get("sasl_mechanism") == "PLAIN")
    _s, kw4 = hlmq.kafka_options("kafka://u:p@h:9092", {
        "HL_KAFKA_SSL_CA": "/certs/ca.pem", "HL_KAFKA_SSL_CHECK_HOSTNAME": "0"})
    check("CA 路径与主机名校验可配",
          kw4.get("ssl_cafile") == "/certs/ca.pem" and kw4.get("ssl_check_hostname") is False)
    _srv, _ = hlmq.kafka_options("kafka://u:secret@h1:9092,h2:9092", {})
    check("密码不会混进 broker 地址（避免写进日志）",
          all("secret" not in x and "@" not in x for x in _srv), str(_srv))

    print("[RabbitMQ URL 解析与 publish]")
    import types as _types
    _pub = {}
    class _FakeCh(object):
        def queue_declare(self, **kw):
            pass
        def basic_publish(self, exchange="", routing_key="", body=b"", properties=None):
            _pub["routing_key"] = routing_key
            _pub["body"] = body
            _pub["properties"] = properties
        def basic_get(self, queue, auto_ack=True):
            return None, None, None
    class _FakeConn(object):
        def __init__(self, params):
            self.params = params
        def channel(self):
            return _FakeCh()
        def process_data_events(self, time_limit=0):
            pass
        def close(self):
            pass
    _fake_pika = _types.ModuleType("pika")
    _fake_pika.ConnectionParameters = lambda **kw: kw
    _fake_pika.PlainCredentials = lambda u, p: (u, p)
    _fake_pika.BlockingConnection = _FakeConn
    _fake_pika.BasicProperties = lambda **kw: kw
    sys.modules["pika"] = _fake_pika
    try:
        q = hlmq.RabbitQueue("amqp://user:pass@rabbit.example.com:5672/vh")
        check("RabbitMQ 连接参数解析", q.conn.params["host"] == "rabbit.example.com"
              and q.conn.params["port"] == 5672 and q.conn.params["virtual_host"] == "vh"
              and q.conn.params["credentials"] == ("user", "pass"), str(q.conn.params))
        check("RabbitMQ 连接带 socket 超时（半开连接不会卡死请求线程）",
              q.conn.params.get("socket_timeout") == 5, str(q.conn.params))
        check("RabbitMQ 开着心跳（配合 keepalive 线程）",
              q.conn.params.get("heartbeat") == 30, str(q.conn.params))
        ok = q.publish('{"address":"0xabc"}')
        check("RabbitMQ publish 不再 NameError", ok is True
              and _pub.get("routing_key") == "hl-sync-jobs"
              and _pub.get("properties", {}).get("delivery_mode") == 2, str(_pub))
        # 连接被掐掉：发布前的探测抛 StreamLostError（就是日志里的 ConnectionResetError 104）
        # → 重连 → 第二次成功，不再把异常冒到请求线程
        _flaky = {"fail": True}
        class _FlakyCh(_FakeCh):
            def basic_publish(self, exchange="", routing_key="", body=b"", properties=None):
                if _flaky["fail"]:
                    _flaky["fail"] = False
                    raise ConnectionResetError(104, "Connection reset by peer")
                _FakeCh.basic_publish(self, exchange=exchange, routing_key=routing_key,
                                      body=body, properties=properties)
        class _FlakyConn(_FakeConn):
            def channel(self):
                return _FlakyCh()
        _fake_pika.BlockingConnection = _FlakyConn
        q2 = hlmq.RabbitQueue("amqp://user:pass@rabbit.example.com:5672/vh")
        ok2 = q2.publish('{"address":"0xdef"}')
        check("RabbitMQ 空闲连接断开后自动重连并成功投递", ok2 is True, str(ok2))
        # 死连接在发布前探测阶段就暴露，不必走到 basic_publish
        _dead = {"probe": True}
        class _DeadConn(_FakeConn):
            def process_data_events(self, time_limit=0):
                if _dead["probe"]:
                    _dead["probe"] = False
                    raise ConnectionResetError(104, "Connection reset by peer")
            def channel(self):
                return _FakeCh()
        _fake_pika.BlockingConnection = _DeadConn
        q3 = hlmq.RabbitQueue("amqp://user:pass@rabbit.example.com:5672/vh")
        ok3 = q3.publish('{"address":"0xghi"}')
        check("RabbitMQ 死连接在探测阶段被识别并重连投递", ok3 is True, str(ok3))
    finally:
        sys.modules.pop("pika", None)

    # 内存缓存：ReportService 没配外部缓存时的兜底
    mem = hlcache.MemoryCache()
    mem.set("k", {"a": 1}, ttl=60)
    check("内存缓存读写", mem.get("k") == {"a": 1})
    check("内存缓存删除", (mem.delete("k") is True) and mem.get("k") is None)

    # 报告服务接入外部缓存（get/set/delete 全走外部层）
    from hl.service import ReportService
    svc = ReportService(store=None, syncer=None, external_cache=hlcache.MemoryCache())
    p1 = svc._cached(("demo", 1), 60, False, lambda: {"ok": True, "v": 1})
    check("外部缓存首次计算", p1["cached"] is False)
    with svc._guard:
        svc._cache.clear()
    p2 = svc._cached(("demo", 1), 60, False, lambda: {"ok": True, "v": 2})
    check("外部缓存命中免重算", p2["cached"] is True and p2["v"] == 1)
    p3 = svc._cached(("demo", 1), 60, True, lambda: {"ok": True, "v": 3})
    check("force 会失效外部缓存", p3["cached"] is False and p3["v"] == 3)

    # 假 redis 驱动：Redis/Valkey 缓存与队列
    class FakeRedis(object):
        def __init__(self):
            self.data = {}

        @classmethod
        def from_url(cls, url, **kw):
            return cls()

        def ping(self):
            return True

        def get(self, k):
            return self.data.get(k)

        def set(self, k, v, ex=None):
            self.data[k] = v
            return True

        def delete(self, k):
            return 1 if self.data.pop(k, None) is not None else 0

        def lpush(self, k, v):
            self.data.setdefault(k, []).insert(0, v)
            return len(self.data[k])

        def brpop(self, keys, timeout=5):
            for k in keys:
                if self.data.get(k):
                    return (k, self.data[k].pop())
            return None

    fake_redis = types.ModuleType("redis")
    fake_redis.Redis = FakeRedis
    sys.modules["redis"] = fake_redis
    try:
        rc = hlcache.cache_from_env({"HL_CACHE_URL": "redis://127.0.0.1:6379/0"})
        check("配置 Redis 就启用外部缓存", rc is not None and rc.info()["driver"] == "redis/valkey")
        rc.set("k2", [1, 2], ttl=30)
        check("Redis 缓存读写", rc.get("k2") == [1, 2])
        check("Redis 缓存删除", rc.delete("k2") is True and rc.get("k2") is None)
        rv = hlcache.cache_from_env({"HL_CACHE_URL": "valkey://127.0.0.1:6379/0"})
        check("valkey 协议同样支持", rv is not None)

        rq = hlmq.queue_from_env({"HL_QUEUE_URL": "redis://127.0.0.1:6379/0"})
        check("配置 Redis 就启用消息队列", rq is not None)
        check("任务编解码", hlmq.decode_job(
            hlmq.encode_job(addr, "主账户", 123))["address"] == addr)
        check("坏消息被丢弃", hlmq.decode_job("not-json") is None
              and hlmq.decode_job('{"label": "x"}') is None)
        rq.publish(hlmq.encode_job(addr, "主账户", 123))
        job = rq.consume(timeout=1)
        check("队列先进先出消费", job and job["address"] == addr and job["label"] == "主账户"
              and job["since_ms"] == 123, str(job))
        check("空队列取不到任务", rq.consume(timeout=1) is None)

        # 假 pymemcache：Memcached 驱动
        class FakeMc(object):
            def __init__(self, addr, timeout=3, connect_timeout=3):
                self.data = {}

            def set(self, k, v, expire=None, noreply=True):
                self.data[k] = v
                return True
            def get(self, k):
                return self.data.get(k)

            def delete(self, k, noreply=False):
                return 1 if self.data.pop(k, None) is not None else 0

        fake_pm = types.ModuleType("pymemcache")
        fake_base = types.ModuleType("pymemcache.client")
        fake_base.base = types.SimpleNamespace(Client=FakeMc)
        fake_pm.client = fake_base
        sys.modules["pymemcache"] = fake_pm
        sys.modules["pymemcache.client"] = fake_base
        try:
            mc = hlcache.cache_from_env({"HL_CACHE_URL": "memcached://127.0.0.1:11211"})
            check("配置 Memcached 就启用", mc is not None and mc.info()["driver"] == "memcached")
            mc.set("k3", {"x": 9}, ttl=30)
            check("Memcached 读写", mc.get("k3") == {"x": 9})
        finally:
            sys.modules.pop("pymemcache", None)
            sys.modules.pop("pymemcache.client", None)
    finally:
        sys.modules.pop("redis", None)

    # 限速器：线程安全的最小间隔闸口
    rl = hlrate.RateLimiter(50)
    t0 = time.monotonic()
    rl.wait()
    rl.wait()
    rl.wait()
    check("限速器保证相邻间隔", time.monotonic() - t0 >= 0.09)
    rl.update(0)
    t1 = time.monotonic()
    rl.wait()
    rl.wait()
    check("间隔 0 不限速", time.monotonic() - t1 < 0.05)
    check("限速视图", rl.view()["min_interval_ms"] == 0)
    _rate_keep = os.environ.get("HL_API_RATE_MIN_MS")
    os.environ["HL_API_RATE_MIN_MS"] = "333"
    check("从配置读限速", hlrate.rate_from_env() == 333)
    os.environ["HL_API_RATE_MIN_MS"] = "abc"
    check("非法配置回落默认值", hlrate.rate_from_env(200) == 200)
    os.environ["HL_API_RATE_MIN_MS"] = "999999"
    check("超大配置夹到 60000", hlrate.rate_from_env() == 60000)
    os.environ.pop("HL_API_RATE_MIN_MS", None)
    check("未配置用默认值", hlrate.rate_from_env(200) == 200)
    if _rate_keep is not None:
        os.environ["HL_API_RATE_MIN_MS"] = _rate_keep

    print("[统计 / 删除]")
    stats = s2.stats()
    check("统计含账户与笔数", stats["accounts"] >= 1 and stats["fills"] == before, str(stats))
    s2.delete_account(addr, purge=True)
    check("purge 清空历史", s2.count_fills(addr) == 0 and s2.get_cursor(addr, "fills") is None)
    check("账户已删除", s2.get_account(addr) is None)

    db.close()
    print()
    if FAILED:
        print("失败 %d 项：%s" % (len(FAILED), "、".join(FAILED)))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())