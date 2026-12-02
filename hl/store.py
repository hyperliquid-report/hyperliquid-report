#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据仓库层：账户、成交、资金费、快照、挂单、同步游标的读写。

上层（hl/sync.py、hl/service.py）只和这里的函数打交道，SQL 全部集中在本文件。
PostgreSQL 与 SQLite 走同一套语句（见 hl/schema.py 的约定）。

幂等性
------
成交按 (address, tid)、资金费按 (address, time, coin, hash) 做 ON CONFLICT DO NOTHING，
所以「重叠窗口重下」不会产生重复行，返回的新增行数就是真正入库的增量。
"""

import datetime as dt
import hashlib
import json
import logging

from .client import fnum

log = logging.getLogger("hl.store")

FILL_CHUNK = 500

FILL_COLUMNS = ("address", "tid", "time_ms", "coin", "side", "dir", "px", "sz",
                "closed_pnl", "fee", "crossed", "start_pos", "hash", "oid", "raw")
FILL_INSERT = (
    "INSERT INTO hl_fills (address, tid, time_ms, coin, side, dir, px, sz, "
    "closed_pnl, fee, crossed, start_pos, hash, oid, raw) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (address, tid) DO NOTHING"
)

FUND_COLUMNS = ("address", "time_ms", "coin", "usdc", "rate", "szi", "hash", "raw")
FUND_INSERT = (
    "INSERT INTO hl_funding (address, time_ms, coin, usdc, rate, szi, hash, raw) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
    "ON CONFLICT (address, time_ms, coin, hash) DO NOTHING"
)


def utc_now_iso():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def iso_of_ms(ms):
    try:
        return dt.datetime.fromtimestamp(int(ms) / 1000.0, dt.timezone.utc).replace(
            microsecond=0).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def _synth_tid(address, fill):
    """接口偶尔缺 tid 时，用 (hash, oid, time, coin) 生成稳定的 63 位整数，保证幂等。"""
    key = "|".join(str(fill.get(k) or "") for k in ("hash", "oid", "time", "coin", "side", "sz"))
    key = address + "|" + key
    return int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:15], 16)


def _chunks(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


class ReportStore(object):
    """所有持久化操作的入口。"""

    def __init__(self, db):
        self.db = db
        self.kind = db.kind
        self.safe_dsn = db.safe_dsn

    # ------------------------------------------------------------------ 账户
    def upsert_account(self, address, label=None, note=None, source=None, owner=None):
        """新增/改名账户。owner = 归属登录用户；同一地址可被多个用户同时持有，数据只存一份。"""
        addr = (address or "").strip().lower()
        if not addr:
            raise ValueError("地址不能为空")
        now = utc_now_iso()
        row = self.db.one(
            "SELECT address, label, owner FROM hl_accounts WHERE address = %s", (addr,))
        if row:
            new_label = (label or "").strip() or row["label"]
            if new_label != row["label"]:
                self.db.execute(
                    "UPDATE hl_accounts SET label = %s, updated_at = %s WHERE address = %s",
                    (new_label, now, addr))
            if note is not None:
                self.db.execute(
                    "UPDATE hl_accounts SET note = %s, updated_at = %s WHERE address = %s",
                    (note, now, addr))
            created = False
        else:
            self.db.execute(
                "INSERT INTO hl_accounts (address, label, note, enabled, source, owner, "
                "created_at, updated_at) VALUES (%s, %s, %s, 1, %s, %s, %s, %s)",
                (addr, (label or "").strip() or ("账户%d" % (self.count_accounts() + 1)),
                 note, source or "ui", (owner or "").strip(), now, now))
            created = True
        if owner:
            # 共享地址：同一地址可被多个用户添加，仅记录归属关系
            self.db.execute(
                "INSERT INTO hl_account_owners (address, username, label, created_at) "
                "VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (address, username) DO UPDATE SET label = EXCLUDED.label",
                (addr, (owner or "").strip(), (label or "").strip() or None, now))
            if not row and (label or "").strip():
                pass  # 首次入库已带 label，无需重复更新
        return created

    def owners_of(self, address):
        """地址当前被哪些用户持有。"""
        addr = (address or "").strip().lower()
        rows = self.db.query(
            "SELECT address, username, label, created_at FROM hl_account_owners "
            "WHERE address = %s ORDER BY created_at, username", (addr,))
        return list(rows)

    def remove_account_from_owner(self, address, username):
        """用户移除地址：先解除归属；所有用户都不再持有时才彻底清除数据。"""
        addr = (address or "").strip().lower()
        name = (username or "").strip()
        self.db.execute(
            "DELETE FROM hl_account_owners WHERE address = %s AND username = %s",
            (addr, name))
        rest = int(self.db.scalar(
            "SELECT COUNT(*) AS n FROM hl_account_owners WHERE address = %s",
            (addr,), default=0) or 0)
        if rest == 0:
            # 没有任何用户持有：物理删除账户及全部数据
            self.db.execute("DELETE FROM hl_accounts WHERE address = %s", (addr,))
            for table in ("hl_fills", "hl_funding", "hl_snapshots", "hl_orders", "hl_sync_state"):
                self.db.execute("DELETE FROM %s WHERE address = %%s" % table, (addr,))
            return "purged"
        return "released"

    def _purge_orphan_addresses(self):
        """删除已无任何用户持有的地址及其全部数据（注销用户后调用）。"""
        orphans = [r.get("address") for r in self.db.query(
            "SELECT a.address FROM hl_accounts a "
            "LEFT JOIN hl_account_owners o ON o.address = a.address "
            "GROUP BY a.address HAVING COUNT(o.username) = 0")]
        for addr in orphans:
            self.db.execute("DELETE FROM hl_accounts WHERE address = %s", (addr,))
            for table in ("hl_fills", "hl_funding", "hl_snapshots", "hl_orders", "hl_sync_state"):
                self.db.execute("DELETE FROM %s WHERE address = %%s" % table, (addr,))
        return len(orphans)

    def count_accounts(self):
        return int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_accounts", default=0) or 0)

    def delete_account(self, address, purge=False):
        addr = (address or "").strip().lower()
        self.db.execute("DELETE FROM hl_accounts WHERE address = %s", (addr,))
        if purge:
            for table in ("hl_fills", "hl_funding", "hl_snapshots", "hl_orders", "hl_sync_state"):
                self.db.execute("DELETE FROM %s WHERE address = %%s" % table, (addr,))
        return True

    def get_account(self, address):
        return self.db.one("SELECT * FROM hl_accounts WHERE address = %s",
                           ((address or "").strip().lower(),))

    def list_accounts(self, owner=None):
        """账户 + 入库统计（笔数、首末成交时间、同步游标）；owner 给了就只看这个用户持有的。

        同一地址可被多个用户持有：按 hl_account_owners 多对多过滤；
        label 优先取用户自己的（o.label），没有则回落到账户默认名（a.label）。
        """
        extra = ""
        params = ()
        if owner is not None:
            extra = " AND o.username = %s"
            params = ((owner or "").strip(),)
        return self.db.query(
            "SELECT a.address, COALESCE(o.label, a.label) AS label, a.note, a.source, "
            "       a.created_at, a.updated_at, "
            "       a.last_sync_at, a.last_sync_ok, a.last_error, "
            "       f.n AS fills, f.first_ms, f.last_ms, "
            "       s.cursor_ms AS cursor_ms, g.m AS funding "
            "FROM hl_accounts a "
            "JOIN hl_account_owners o ON o.address = a.address "
            "LEFT JOIN (SELECT address, COUNT(*) AS n, MIN(time_ms) AS first_ms, MAX(time_ms) AS last_ms "
            "           FROM hl_fills GROUP BY address) f ON f.address = a.address "
            "LEFT JOIN (SELECT address, COUNT(*) AS m FROM hl_funding GROUP BY address) g "
            "       ON g.address = a.address "
            "LEFT JOIN hl_sync_state s ON s.address = a.address AND s.kind = 'fills' "
            "WHERE a.enabled = 1" + extra +
            " ORDER BY a.created_at, a.address", params)

    def update_account_sync(self, address, ok, error=None, synced_at=None):
        self.db.execute(
            "UPDATE hl_accounts SET last_sync_at = %s, last_sync_ok = %s, last_error = %s, "
            "updated_at = %s WHERE address = %s",
            (synced_at or utc_now_iso(), 1 if ok else 0, error,
             utc_now_iso(), (address or "").strip().lower()))

    # -------------------------------------------------------------- 同步游标
    def get_cursor(self, address, kind):
        """已同步到的时间点；None = 还没同步过尾部。"""
        v = self.db.scalar(
            "SELECT cursor_ms FROM hl_sync_state WHERE address = %s AND kind = %s",
            ((address or "").strip().lower(), kind))
        return int(v) if v is not None else None

    def get_floor(self, address, kind):
        """已同步到的最早时间点；None = 还没同步过。"""
        v = self.db.scalar(
            "SELECT floor_ms FROM hl_sync_state WHERE address = %s AND kind = %s",
            ((address or "").strip().lower(), kind))
        return int(v) if v is not None else None

    def set_cursor(self, address, kind, cursor_ms=None, floor_ms=None):
        """推进游标：cursor_ms 只前进不回退，floor_ms 只下移不上升（传 None 表示不动）。"""
        self.db.execute(
            "INSERT INTO hl_sync_state (address, kind, cursor_ms, floor_ms, updated_at) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (address, kind) DO UPDATE SET "
            "cursor_ms = CASE WHEN EXCLUDED.cursor_ms IS NULL THEN hl_sync_state.cursor_ms "
            "  WHEN hl_sync_state.cursor_ms IS NULL THEN EXCLUDED.cursor_ms "
            "  WHEN EXCLUDED.cursor_ms > hl_sync_state.cursor_ms THEN EXCLUDED.cursor_ms "
            "  ELSE hl_sync_state.cursor_ms END, "
            "floor_ms = CASE WHEN EXCLUDED.floor_ms IS NULL THEN hl_sync_state.floor_ms "
            "  WHEN hl_sync_state.floor_ms IS NULL THEN EXCLUDED.floor_ms "
            "  WHEN EXCLUDED.floor_ms < hl_sync_state.floor_ms THEN EXCLUDED.floor_ms "
            "  ELSE hl_sync_state.floor_ms END, "
            "updated_at = EXCLUDED.updated_at",
            ((address or "").strip().lower(), kind,
             None if cursor_ms is None else int(cursor_ms),
             None if floor_ms is None else int(floor_ms), utc_now_iso()))
        return None if cursor_ms is None else int(cursor_ms)

    def time_bounds(self, address, kind):
        """库里已有数据的时间范围 (min_ms, max_ms)，没有数据返回 (None, None)。"""
        table = "hl_fills" if kind == "fills" else "hl_funding"
        col = "time_ms"
        row = self.db.one(
            "SELECT MIN(%s) AS lo, MAX(%s) AS hi FROM %s WHERE address = %%s" % (col, col, table),
            ((address or "").strip().lower(),))
        if not row:
            return None, None
        lo, hi = row.get("lo"), row.get("hi")
        return (int(lo) if lo is not None else None,
                int(hi) if hi is not None else None)

    # ------------------------------------------------------------------ 成交
    def save_fills(self, address, fills):
        """写入成交（幂等），返回真正新增的行数。"""
        addr = (address or "").strip().lower()
        if not fills:
            return 0
        rows, seen = [], set()
        for f in fills:
            if not isinstance(f, dict):
                continue
            tid = f.get("tid")
            try:
                tid = int(tid)
            except (TypeError, ValueError):
                tid = _synth_tid(addr, f)
            if tid in seen:
                continue
            seen.add(tid)
            rows.append((
                addr, tid, int(fnum(f.get("time"))),
                str(f.get("coin") or "?"), f.get("side"), f.get("dir"),
                fnum(f.get("px")), fnum(f.get("sz")),
                fnum(f.get("closedPnl")), fnum(f.get("fee")),
                int(bool(f.get("crossed"))),
                fnum(f.get("startPosition")) if f.get("startPosition") is not None else None,
                f.get("hash"), int(fnum(f.get("oid"))) if f.get("oid") is not None else None,
                _json(f),
            ))
        added = 0
        for chunk in _chunks(rows, FILL_CHUNK):
            try:
                n = self.db.executemany(FILL_INSERT, chunk)
            except Exception:  # noqa: BLE001
                log.exception("成交批量写入失败，逐条重试（%d 条）", len(chunk))
                n = 0
                for row in chunk:
                    try:
                        n += self.db.execute(FILL_INSERT, row)
                    except Exception:  # noqa: BLE001
                        log.exception("单条成交写入失败：tid=%s", row[1])
            added += min(int(n or 0), len(chunk))
        return added

    def load_fills(self, address, since_ms=None, until_ms=None):
        sql = "SELECT raw FROM hl_fills WHERE address = %s"
        params = [(address or "").strip().lower()]
        if since_ms is not None:
            sql += " AND time_ms >= %s"
            params.append(int(since_ms))
        if until_ms is not None:
            sql += " AND time_ms <= %s"
            params.append(int(until_ms))
        sql += " ORDER BY time_ms, tid"
        out = []
        for row in self.db.query(sql, tuple(params)):
            raw = row.get("raw")
            if raw:
                try:
                    out.append(json.loads(raw))
                    continue
                except ValueError:
                    pass
            out.append({"time": 0, "coin": "?"})
        return out

    def count_fills(self, address=None):
        if address:
            return int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_fills WHERE address = %s",
                                      (address.lower(),), default=0) or 0)
        return int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_fills", default=0) or 0)

    def count_funds(self, address=None):
        if address:
            return int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_funding WHERE address = %s",
                                      (address.lower(),), default=0) or 0)
        return int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_funding", default=0) or 0)

    # ---------------------------------------------------------------- 资金费
    def save_funding(self, address, funding):
        addr = (address or "").strip().lower()
        if not funding:
            return 0
        rows, seen = [], set()
        for x in funding:
            if not isinstance(x, dict):
                continue
            delta = x.get("delta") or {}
            coin = str(delta.get("coin") or "?")
            ts = int(fnum(x.get("time")))
            h = str(x.get("hash") or "")
            key = (ts, coin, h)
            if key in seen:
                continue
            seen.add(key)
            rows.append((addr, ts, coin, fnum(delta.get("usdc")),
                         str(delta.get("fundingRate") or ""), str(delta.get("szi") or ""),
                         h, _json(x)))
        added = 0
        for chunk in _chunks(rows, FILL_CHUNK):
            try:
                n = self.db.executemany(FUND_INSERT, chunk)
            except Exception:  # noqa: BLE001
                log.exception("资金费批量写入失败，逐条重试（%d 条）", len(chunk))
                n = 0
                for row in chunk:
                    try:
                        n += self.db.execute(FUND_INSERT, row)
                    except Exception:  # noqa: BLE001
                        log.exception("单条资金费写入失败")
            added += min(int(n or 0), len(chunk))
        return added

    def load_funding(self, address, since_ms=None, until_ms=None):
        sql = "SELECT raw FROM hl_funding WHERE address = %s"
        params = [(address or "").strip().lower()]
        if since_ms is not None:
            sql += " AND time_ms >= %s"
            params.append(int(since_ms))
        if until_ms is not None:
            sql += " AND time_ms <= %s"
            params.append(int(until_ms))
        sql += " ORDER BY time_ms"
        out = []
        for row in self.db.query(sql, tuple(params)):
            raw = row.get("raw")
            if raw:
                try:
                    out.append(json.loads(raw))
                    continue
                except ValueError:
                    pass
            out.append({"time": 0, "delta": {}})
        return out

    # ------------------------------------------------------------ 账户快照
    def save_snapshot(self, address, ts_ms, state, spot):
        if not state:
            return False
        from .analytics import account_metrics  # 避免循环导入
        m = account_metrics(state, spot)
        self.db.execute(
            "INSERT INTO hl_snapshots (address, ts_ms, total_assets, account_value, spot_usdc, "
            "withdrawable, margin_used, positions, state_raw, spot_raw) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (address, ts_ms) DO NOTHING",
            ((address or "").strip().lower(), int(ts_ms), m["total_assets"], m["account_value"],
             m["spot_usdc"], m["withdrawable"], m["margin_used"], m["positions"],
             _json(state), _json(spot or {})))
        return True

    def load_snapshot(self, address):
        row = self.db.one(
            "SELECT ts_ms, state_raw, spot_raw FROM hl_snapshots WHERE address = %s "
            "ORDER BY ts_ms DESC LIMIT 1", ((address or "").strip().lower(),))
        if not row:
            return None
        try:
            state = json.loads(row.get("state_raw") or "{}")
        except ValueError:
            state = {}
        try:
            spot = json.loads(row.get("spot_raw") or "{}")
        except ValueError:
            spot = {}
        return {"ts_ms": int(row.get("ts_ms") or 0), "state": state, "spot": spot}

    # ---------------------------------------------------------------- 挂单
    def save_orders(self, address, ts_ms, orders, ok=True):
        self.db.execute(
            "INSERT INTO hl_orders (address, ts_ms, ok, n, payload) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (address) DO UPDATE SET ts_ms = EXCLUDED.ts_ms, ok = EXCLUDED.ok, "
            "n = EXCLUDED.n, payload = EXCLUDED.payload",
            ((address or "").strip().lower(), int(ts_ms), 1 if ok else 0,
             len(orders or []), _json(orders or [])))
        return True

    def load_orders(self, address):
        row = self.db.one("SELECT ts_ms, ok, payload FROM hl_orders WHERE address = %s",
                          ((address or "").strip().lower(),))
        if not row:
            return None
        try:
            payload = json.loads(row.get("payload") or "[]")
        except ValueError:
            payload = []
        return {"ts_ms": int(row.get("ts_ms") or 0), "ok": bool(row.get("ok")),
                "orders": payload if isinstance(payload, list) else []}

    # ---------------------------------------------------------------- 登录账号
    def count_users(self):
        return int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_users", default=0) or 0)

    def create_user(self, username, password_hash, display_name=None, email=None, role="admin"):
        name = (username or "").strip()
        now = utc_now_iso()
        self.db.execute(
            "INSERT INTO hl_users (username, password_hash, display_name, email, role, "
            "created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (username) DO NOTHING",
            (name, password_hash, (display_name or name),
             (email or "").strip() or None, role, now, now))
        return self.get_user(name)

    def get_user(self, username):
        return self.db.one("SELECT * FROM hl_users WHERE username = %s", ((username or "").strip(),))

    def find_user_by_email(self, email):
        return self.db.one("SELECT * FROM hl_users WHERE email = %s",
                           ((email or "").strip().lower(),))

    def list_users(self):
        return list(self.db.query("SELECT username, display_name, email, role, created_at, "
                                  "updated_at, last_login_at FROM hl_users ORDER BY username"))

    def update_user_password(self, username, password_hash):
        self.db.execute("UPDATE hl_users SET password_hash = %s, updated_at = %s "
                        "WHERE username = %s", (password_hash, utc_now_iso(),
                                                (username or "").strip()))
        return self.get_user(username) is not None

    def touch_user_login(self, username):
        self.db.execute("UPDATE hl_users SET last_login_at = %s WHERE username = %s",
                        (utc_now_iso(), (username or "").strip()))

    def set_user_display(self, username, display_name):
        self.db.execute("UPDATE hl_users SET display_name = %s, updated_at = %s "
                        "WHERE username = %s",
                        ((display_name or "").strip(), utc_now_iso(),
                         (username or "").strip()))

    def set_user_email(self, username, email):
        self.db.execute("UPDATE hl_users SET email = %s, updated_at = %s WHERE username = %s",
                        ((email or "").strip().lower() or None, utc_now_iso(),
                         (username or "").strip()))
        return self.get_user(username)

    def delete_user(self, username):
        """注销用户：清除本用户的一切痕迹（登录信息、验证码、邮箱设置、地址归属）；
        只有当某地址不再被任何用户持有时，才连带清除该地址的交易数据。"""
        name = (username or "").strip()
        self.db.execute("DELETE FROM hl_users WHERE username = %s", (name,))
        self.db.execute("DELETE FROM hl_reset_codes WHERE username = %s", (name,))
        self.db.execute("DELETE FROM hl_settings WHERE key = %s",
                        ("email_report:" + name,))
        self.db.execute("DELETE FROM hl_account_owners WHERE username = %s", (name,))
        purged = self._purge_orphan_addresses()
        return purged

    # ---------------------------------------------------------------- 重置码
    def save_reset_code(self, username, code_hash, ttl_minutes=10):
        """每个用户同时只有一个有效验证码（覆盖旧的）。"""
        from datetime import datetime, timedelta, timezone
        expires = (datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes)).isoformat()
        self.db.execute(
            "INSERT INTO hl_reset_codes (username, code_hash, expires_at, created_at) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (username) DO UPDATE SET code_hash = EXCLUDED.code_hash, "
            "expires_at = EXCLUDED.expires_at, created_at = EXCLUDED.created_at",
            ((username or "").strip(), code_hash, expires, utc_now_iso()))
        return expires

    def consume_reset_code(self, username, code_hash):
        """验证码对得上且没过期才算通过；用过即删（一次性）。"""
        from datetime import datetime, timezone
        row = self.db.one("SELECT * FROM hl_reset_codes WHERE username = %s",
                          ((username or "").strip(),))
        if not row:
            return False
        if row.get("code_hash") != code_hash:
            # 猜错不删码（用户可能手滑输错一次），过期/成功才删
            return False
        self.db.execute("DELETE FROM hl_reset_codes WHERE username = %s",
                        ((username or "").strip(),))
        try:
            exp = datetime.fromisoformat(row.get("expires_at") or "")
            return exp > datetime.now(timezone.utc)
        except ValueError:
            return False

    # ---------------------------------------------------------------- 系统设置
    def get_setting(self, key, default=None):
        row = self.db.one("SELECT value FROM hl_settings WHERE key = %s", (key,))
        if not row or row.get("value") is None:
            return default
        try:
            return json.loads(row["value"])
        except (ValueError, TypeError):
            return row["value"]

    def set_setting(self, key, value):
        self.db.execute(
            "INSERT INTO hl_settings (key, value, updated_at) VALUES (%s, %s, %s) "
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
            "updated_at = EXCLUDED.updated_at",
            (key, _json(value), utc_now_iso()))

    def delete_setting(self, key):
        self.db.execute("DELETE FROM hl_settings WHERE key = %s", (key,))

    def ensure_setting(self, key, factory):
        """读设置；不存在则用 factory() 生成并原子写入（多进程同时启动只生效一个）。"""
        cur = self.get_setting(key)
        if cur:
            return cur
        value = factory()
        self.db.execute(
            "INSERT INTO hl_settings (key, value, updated_at) VALUES (%s, %s, %s) "
            "ON CONFLICT (key) DO NOTHING", (key, _json(value), utc_now_iso()))
        return self.get_setting(key, value)

    # ---------------------------------------------------------------- 概览
    def stats(self):
        return {
            "accounts": self.count_accounts(),
            "fills": int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_fills", default=0) or 0),
            "funding": int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_funding", default=0) or 0),
            "snapshots": int(self.db.scalar("SELECT COUNT(*) AS n FROM hl_snapshots", default=0) or 0),
            "latest_fill_ms": self.db.scalar("SELECT MAX(time_ms) AS n FROM hl_fills"),
        }