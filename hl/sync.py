#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""增量同步：只下载库里还没有的那一段，而不是每次拉全量。

规则
----
1. 第一次同步：从「起始日期」（报告 since / HL_HISTORY_SINCE，默认 HL_SINCE）拉到当前；
2. 之后每次同步：从库里的同步游标往前留一个重叠窗口（默认 2 小时）拉到当前，
   接口迟到/回补的成交会被重叠窗口捞回来，主键去重，不会产生重复行；
3. 报告要看更早的历史（since 早于库里最早一条）：只补 [since, 库里最早) 这段缺口，
   中间已有数据不重下；
4. 同步成功才推进游标；失败只记录错误，下次从原游标重试，不会漏数据；
5. 账户状态（权益/持仓）与挂单是「当前值」，每次同步各取一次并存快照；
   接口失败时用库里上一次的快照兜底，报告仍能出。

多进程安全
----------
多个 gunicorn worker 同时收到请求时可能并发同步同一账户：写入是幂等的，
最坏情况只是多打几次接口；需要严格串行时用 tools/sync.py 走单进程定时任务。
"""

import logging
import os
import threading
import time

from . import client

log = logging.getLogger("hl.sync")

DEFAULT_SINCE = "2026-09-18"
OVERLAP_SEC = int(os.getenv("HL_SYNC_OVERLAP_SEC", "7200"))  # 重叠窗口，默认 2 小时
MIN_GAP_MS = 60 * 1000                                     # 小于 1 分钟的窗口不值得请求

# 同一进程内按地址加锁：并发请求同一账户时只跑一次同步，其余等结果
_LOCKS = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(address):
    with _LOCKS_GUARD:
        lk = _LOCKS.get(address)
        if lk is None:
            lk = _LOCKS[address] = threading.Lock()
        return lk


def history_since_ms(default=DEFAULT_SINCE):
    """首次同步的起点：HL_HISTORY_SINCE 优先，其次 HL_SINCE，最后代码默认。"""
    raw = (os.getenv("HL_HISTORY_SINCE") or os.getenv("HL_SINCE") or default).strip()
    import datetime as dt
    try:
        d = dt.datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        d = dt.datetime.strptime(DEFAULT_SINCE, "%Y-%m-%d")
    return int(d.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def _iso(ms):
    import datetime as dt
    return dt.datetime.fromtimestamp(int(ms) / 1000.0, dt.timezone.utc).replace(
        microsecond=0).isoformat()


class SyncEngine(object):
    """按「游标 + 重叠窗口」增量同步成交与资金费。"""

    def __init__(self, store, client_mod=None, overlap_ms=None, rate_limiter=None):
        self.store = store
        self.client = client_mod or client
        self.overlap = OVERLAP_SEC * 1000 if overlap_ms is None else int(overlap_ms)
        # 全局限速器：每次真正调 Hyperliquid 接口前先 wait()（值来自配置文件 HL_API_RATE_MIN_MS）
        self.rate_limiter = rate_limiter

    def _wait_api(self, tag=""):
        """调接口前的统一闸口；没有配限速器或不限速时立即返回。"""
        if self.rate_limiter is not None:
            try:
                self.rate_limiter.wait(tag)
            except Exception:  # noqa: BLE001
                log.warning("限速器异常（忽略）", exc_info=True)

    # ------------------------------------------------------------------ 范围
    def _ranges(self, address, kind, since_ms, now_ms):
        """算出这次要下载的时间区间列表。纯函数（除了读库里的游标），便于测试。"""
        cursor = self.store.get_cursor(address, kind)
        floor = self.store.get_floor(address, kind)
        ranges = []
        if cursor is None and floor is None:
            start = since_ms if since_ms is not None else history_since_ms()
            if start < now_ms - MIN_GAP_MS:
                ranges.append((int(start), int(now_ms)))
            return ranges
        # 用户把起始日期调早了：只补「新的 since ~ 已覆盖起点」这段缺口
        if since_ms is not None and floor is not None and since_ms < floor - MIN_GAP_MS:
            ranges.append((int(since_ms), int(floor)))
        if cursor is not None:
            tail = max(0, cursor - self.overlap)
            if tail < now_ms - MIN_GAP_MS:
                ranges.append((int(tail), int(now_ms)))
        elif floor is not None:
            # 只有回补过、没同步过尾部（罕见）：从 floor 拉到现在
            if floor < now_ms - MIN_GAP_MS:
                ranges.append((int(floor), int(now_ms)))
        return ranges

    def fill_ranges(self, address, since_ms, now_ms):
        return self._ranges(address, "fills", since_ms, now_ms)

    def funding_ranges(self, address, since_ms, now_ms):
        return self._ranges(address, "funding", since_ms, now_ms)

    # ------------------------------------------------------------------ 同步
    def sync_account(self, address, since_ms=None, now_ms=None, label=None, with_state=True):
        """同步一个账户。返回本次增量统计，不抛异常（错误放在 error 里）。"""
        addr = (address or "").strip().lower()
        now = int(now_ms or time.time() * 1000)
        out = {
            "address": addr, "label": label,
            "added_fills": 0, "added_funding": 0,
            "stored_fills": 0, "stored_funding": 0,
            "requests": 0, "ranges": [], "skipped": False,
            "error": None, "synced_at": _iso(now),
            "state": None, "spot": None, "orders": None, "orders_ok": None,
            "snapshot_ts": None,
        }
        with _lock_for(addr):
            try:
                self._do_sync(addr, since_ms, now, out, with_state=with_state)
                self.store.update_account_sync(addr, True, None, out["synced_at"])
            except Exception as exc:  # noqa: BLE001
                out["error"] = str(exc)
                log.warning("账户 %s 增量同步失败：%s", addr, exc)
                try:
                    self.store.update_account_sync(addr, False, str(exc), out["synced_at"])
                except Exception:  # noqa: BLE001
                    log.exception("同步状态写回失败")
            out["stored_fills"] = self.store.count_fills(addr)
            out["stored_funding"] = self.store.count_funds(addr)
        return out

    def _do_sync(self, addr, since_ms, now, out, with_state=True):
        # 1) 成交 / 资金费（同一套游标逻辑）
        for kind, loader in (("fills", self.client.fetch_all_fills),
                             ("funding", self.client.fetch_funding)):
            ranges = self._ranges(addr, kind, since_ms, now)
            for lo, hi in ranges:
                log.info("增量拉取%s %s %s → %s", "成交" if kind == "fills" else "资金费",
                         addr[:10], _iso(lo), _iso(hi))
                self._wait_api(kind)
                items = loader(addr, lo, hi) or []
                out["requests"] += 1
                if kind == "fills":
                    out["added_fills"] += self.store.save_fills(addr, items)
                else:
                    out["added_funding"] += self.store.save_funding(addr, items)
                out["ranges"].append([kind, lo, hi, len(items)])
            if ranges:
                reaches_now = any(hi >= now - MIN_GAP_MS for _lo, hi in ranges)
                self.store.set_cursor(addr, kind,
                                      cursor_ms=now if reaches_now else None,
                                      floor_ms=min(lo for lo, _hi in ranges))

        if not out["ranges"]:
            out["skipped"] = True

        if not with_state:
            return

        # 3) 账户状态 / 现货（当前值，存快照）
        self._wait_api("state")
        state = self.client.fetch_state(addr) or {}
        self._wait_api("spot")
        spot = self.client.fetch_spot(addr) or {}
        out["state"], out["spot"] = state, spot
        if state:
            try:
                self.store.save_snapshot(addr, now, state, spot)
                out["snapshot_ts"] = now
            except Exception:  # noqa: BLE001
                log.exception("账户快照写入失败")

        # 4) 当前挂单（成功才覆盖库里的上一份）
        self._wait_api("orders")
        orders, ok = self.client.fetch_open_orders(addr)
        out["orders"], out["orders_ok"] = orders, ok
        if ok:
            try:
                self.store.save_orders(addr, now, orders, True)
            except Exception:  # noqa: BLE001
                log.exception("挂单快照写入失败")

    def sync_all(self, accounts, since_ms=None, now_ms=None):
        return [self.sync_account(a.get("address"), since_ms=since_ms, now_ms=now_ms,
                                  label=a.get("label")) for a in accounts]

    # ------------------------------------------------------------ 存储兜底
    def live_or_last(self, address, synced):
        """状态/挂单接口失败时，用库里上一次的快照兜底。"""
        state = (synced or {}).get("state") or {}
        spot = (synced or {}).get("spot") or {}
        stale_at = None
        if not state:
            snap = self.store.load_snapshot(address)
            if snap:
                state, spot = snap["state"], snap["spot"]
                stale_at = snap["ts_ms"]
        orders = (synced or {}).get("orders")
        orders_ok = (synced or {}).get("orders_ok")
        orders_stale_at = None
        if orders is None or orders_ok is False:
            last = self.store.load_orders(address)
            if last:
                orders = last["orders"]
                orders_ok = True
                orders_stale_at = last["ts_ms"]
        return {"state": state or {}, "spot": spot or {},
                "state_stale_ms": stale_at, "orders": orders or [],
                "orders_ok": bool(orders_ok), "orders_stale_ms": orders_stale_at}