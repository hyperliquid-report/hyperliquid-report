#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报告服务：地址校验 → 增量同步 → 从库里取数归因 → 组装前端 JSON，并做进程内缓存。

数据流（从「每次全量下载」改成「入库 + 增量」）：

    Hyperliquid 接口
          │  hl/sync.py 只拉「上次游标 − 2 小时」到当前这段
          ▼
    PostgreSQL（成交 / 资金费 / 账户快照 / 挂单 / 同步游标）
          │  hl/store.py 按报告起始日期过滤
          ▼
    hl/analytics.py 归因 → 前端 JSON

所以同一账户第二次点「分析」时只多打几个小请求；报告要看更早的日期也只补那段缺口。
缓存（ttl 秒）仍然保留，避免短时间重复算。
"""

import datetime as dt
import logging
import threading
import time

from . import client
from .analytics import analyze, build_insights, merge_results

log = logging.getLogger("hl.service")


class ReportError(ValueError):
    """参数问题（地址格式、日期格式），对应 HTTP 400。"""


class StorageError(RuntimeError):
    """数据库不可用 / 未配置，对应 HTTP 503。"""


def parse_targets(items):
    """支持 '0x...' 或 '别名=0x...'。"""
    out = []
    for raw in items:
        s = (raw or "").strip()
        if not s:
            continue
        label = None
        if "=" in s:
            label, s = s.split("=", 1)
        out.append((label.strip() if label else None, s.strip()))
    return out


def validate_targets(raw, max_accounts=10):
    seen, targets = set(), []
    for label, addr in parse_targets(raw):
        if not (addr.startswith("0x") and len(addr) == 42):
            raise ReportError("地址格式不对：%s（应为 0x 开头、共 42 位）" % addr)
        key = addr.lower()
        if key in seen:
            continue
        seen.add(key)
        targets.append((label, addr))
    if not targets:
        raise ReportError("请至少填一个钱包地址")
    if len(targets) > max_accounts:
        raise ReportError("一次最多分析 %d 个账户" % max_accounts)
    for i, (label, _addr) in enumerate(targets, 1):
        if not label:
            targets[i - 1] = ("账户%d" % i, _addr)
    return targets


def parse_since(since):
    try:
        d = dt.datetime.strptime((since or "2026-09-18").strip(), "%Y-%m-%d")
    except ValueError:
        raise ReportError("起始日期格式应为 YYYY-MM-DD") from None
    return int(d.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def _fmt_ms(ms, tz=8):
    try:
        off = dt.timezone(dt.timedelta(hours=tz))
        return dt.datetime.fromtimestamp(int(ms) / 1000.0, off).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "—"


# ---------------------------------------------------------------------------
# 当前挂单
# ---------------------------------------------------------------------------
ORDER_TYPE_CN = {
    "limit": "限价", "market": "市价",
    "take profit market": "止盈(市价)", "take profit limit": "止盈(限价)",
    "stop market": "止损(市价)", "stop limit": "止损(限价)",
    "take profit": "止盈", "stop": "止损",
}


def _order_type_cn(raw, is_trigger, tpsl):
    key = (raw or "").strip().lower()
    if key in ORDER_TYPE_CN:
        cn = ORDER_TYPE_CN[key]
    elif key:
        cn = raw
    elif is_trigger:
        cn = "触发单"
    else:
        cn = "限价"
    if tpsl and "止盈" not in cn and "止损" not in cn:
        cn += "·持仓保护"
    return cn


def normalize_orders(raw, label):
    """把 frontendOpenOrders / openOrders 的原始项统一成前端直接渲染的结构。"""
    out = []
    for o in raw or []:
        if not isinstance(o, dict):
            continue
        side = (o.get("side") or "").upper()
        sz = client.fnum(o.get("sz"))
        orig = client.fnum(o.get("origSz")) or sz
        limit = client.fnum(o.get("limitPx"))
        trig = client.fnum(o.get("triggerPx"))
        px = limit if limit > 0 else trig
        is_trigger = bool(o.get("isTrigger")) or (limit <= 0 and trig > 0)
        cond = (o.get("triggerCondition") or "").strip()
        low = cond.lower()
        if low.startswith("price below"):
            cond = "价格跌破 " + cond[len("price below"):].strip()
        elif low.startswith("price above"):
            cond = "价格涨破 " + cond[len("price above"):].strip()
        tpsl = bool(o.get("isPositionTpsl"))
        out.append({
            "account": label,
            "coin": o.get("coin") or "—",
            "side": side or "?",
            "side_cn": "买入" if side == "B" else ("卖出" if side == "A" else "—"),
            "otype": _order_type_cn(o.get("orderType"), is_trigger, tpsl),
            "is_trigger": is_trigger,
            "trigger": trig,
            "trigger_cond": cond,
            "limit": limit,
            "sz": sz,
            "orig_sz": orig,
            "filled": max(0.0, orig - sz),
            "notional": round(sz * px, 2) if px > 0 and sz > 0 else None,
            "reduce_only": bool(o.get("reduceOnly")),
            "tpsl": tpsl,
            "tif": o.get("tif") or "",
            "oid": o.get("oid"),
            "ts": int(o.get("timestamp") or 0),
        })
    out.sort(key=lambda x: (-(x["notional"] or 0.0), -(x["ts"] or 0)))
    return out


def order_summary(orders, accounts, ok=True):
    """挂单总览：全局笔数/买卖笔数/名义金额 + 每个账户各挂了几单。"""
    per = {a["label"]: {"label": a["label"], "address": a.get("address", ""),
                         "n": 0, "buy": 0, "sell": 0, "notional": 0.0} for a in accounts}
    for o in orders:
        row = per.setdefault(o["account"], {"label": o["account"], "address": "",
                                             "n": 0, "buy": 0, "sell": 0, "notional": 0.0})
        row["n"] += 1
        if o["side"] == "B":
            row["buy"] += 1
        elif o["side"] == "A":
            row["sell"] += 1
        row["notional"] += o["notional"] or 0.0
    for row in per.values():
        row["notional"] = round(row["notional"], 2)
    by_account = sorted(per.values(), key=lambda x: (-x["n"], x["label"]))
    return {
        "ok": bool(ok),
        "n": len(orders),
        "buy": sum(1 for o in orders if o["side"] == "B"),
        "sell": sum(1 for o in orders if o["side"] == "A"),
        "notional": round(sum(o["notional"] or 0.0 for o in orders), 2),
        "triggers": sum(1 for o in orders if o["is_trigger"]),
        "reduce_only": sum(1 for o in orders if o["reduce_only"]),
        "tpsl": sum(1 for o in orders if o["tpsl"]),
        "by_account": by_account,
    }


def assets_curve(cum, total_now):
    """由「当前总资产 + 每日累计净盈亏」反推每日总资产。

    只按已实现盈亏倒推，没有出入金流水，所以转入/转出当天曲线会失真——
    图下已注明这一点，不要把它当成精确的净值曲线。
    """
    total_now = client.fnum(total_now)
    if not cum or total_now <= 0:
        return []
    last = cum[-1][1]
    return [[d, round(total_now - (last - v), 2)] for d, v in cum]


def _assemble(results, warnings, tz, since):
    """results = [(label, addr, analyze_result, fills, funding)] → 前端 JSON。"""
    off = dt.timezone(dt.timedelta(hours=tz))
    for label, _addr, r, _f, _g in results:
        for p in r["positions"]:
            p["account"] = label

    multi = len(results) > 1
    if multi:
        combined = merge_results([(l, a, r) for l, a, r, _f, _g in results], warnings=list(warnings))
    else:
        combined = results[0][2]
        combined["warnings"] = list(warnings) + combined["warnings"]

    accounts = []
    orders, orders_ok = [], True
    for label, addr, r, _f, _g in results:
        mine = r.get("orders") or []
        orders.extend(mine)
        if r.get("orders_ok") is False:
            orders_ok = False
        accounts.append({"label": label, "address": addr, "stats": r["stats"],
                         "account": r["account"], "positions": len(r["positions"]),
                         "orders": len(mine) if r.get("orders_ok") is not False else None,
                         "cum": r["cum"],
                         "assets_curve": assets_curve(r["cum"], r["account"].get("total_assets"))})
    combined["accounts"] = accounts

    total_now = (combined.get("account") or {}).get("total_assets") or 0.0
    combined["assets_now"] = round(client.fnum(total_now), 2)
    combined["assets_curve"] = assets_curve(combined.get("cum") or [], total_now)

    summary = order_summary(orders, accounts, ok=orders_ok)
    if not orders_ok:
        warnings.append("有账户的挂单接口没取到，挂单列表可能不完整（成交与持仓统计不受影响）")

    # 各账户共有的告警去重合并
    common = []
    for _l, _a, r, _f, _g in results:
        for w in r["warnings"]:
            if w not in common:
                common.append(w)
    for w in common:
        if w not in combined["warnings"]:
            combined["warnings"].append(w)

    def dts(ms, with_time=True):
        if not ms:
            return "—"
        fmt = "%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d"
        return dt.datetime.fromtimestamp(ms / 1000, off).strftime(fmt)

    addr_text = "%d 个子账户" % len(accounts) if multi else (accounts[0]["address"] if accounts else "—")

    return {
        "ok": True,
        "mode": "multi" if multi else "single",
        "tz": tz,
        "since": since,
        "generated_at": dt.datetime.now(off).strftime("%Y-%m-%d %H:%M:%S"),
        "address_text": addr_text,
        "period": {"first": dts(combined.get("first_ts")), "last": dts(combined.get("last_ts")),
                   "first_ms": combined.get("first_ts"), "last_ms": combined.get("last_ts")},
        "stats": combined["stats"],
        "account": combined["account"],
        "accounts": accounts,
        "coins": combined["coins"],
        "dirs": combined["dirs"],
        "daily": combined["daily"],
        "cum": combined["cum"],
        "assets_now": combined.get("assets_now"),
        "assets_curve": combined.get("assets_curve") or [],
        "heatmap": combined["heatmap"],
        "positions": combined["positions"],
        "orders": orders,
        "order_summary": summary,
        "top": combined["top"],
        "bottom": combined["bottom"],
        "best": combined["best"],
        "worst": combined["worst"],
        "insights": build_insights(combined),
        "warnings": combined["warnings"],
    }


class ReportService:
    """带 TTL 缓存的报告服务；同一 key 并发请求只打一次接口。"""

    def __init__(self, ttl=60, max_accounts=10, store=None, syncer=None,
                 external_cache=None, dispatcher=None):
        self.ttl = ttl
        self.max_accounts = max_accounts
        self.store = store
        self.syncer = syncer
        # 外部缓存（Redis/Valkey/Memcached，可选）：配置了就优先用它，跨进程共享；
        # 没配置时只用下面的进程内字典，行为与原来完全一致。
        self.external_cache = external_cache
        # 同步分发器（消息队列削峰填谷）：配置了队列时把同步任务投递给 worker，
        # Web 请求立即返回；没配置时原地（inline）同步。
        self.dispatcher = dispatcher
        self._cache = {}
        self._locks = {}
        self._guard = threading.Lock()
        self._schema_version = None
        if store is not None:
            try:
                self._schema_version = store.db.schema_version()
            except Exception:  # noqa: BLE001
                log.warning("读取数据库 schema 版本失败", exc_info=True)

    def cache_info(self):
        """给 /api/config 的缓存状态。"""
        return {"external": self.external_cache.info() if self.external_cache else None,
                "ttl": self.ttl}

    def clear_cache(self):
        """清进程内缓存（注销用户/删账户后调用）。"""
        with self._guard:
            self._cache.clear()

    @property
    def storage_ready(self):
        return self.store is not None and self.syncer is not None

    def storage_info(self):
        if not self.storage_ready:
            return {"enabled": False, "driver": None, "dsn": "", "schema_version": None}
        return {"enabled": True, "driver": self.store.kind, "dsn": self.store.safe_dsn,
                "schema_version": self._schema_version}

    def _lock_for(self, key):
        with self._guard:
            lk = self._locks.get(key)
            if lk is None:
                lk = self._locks[key] = threading.Lock()
            return lk

    def _cache_key_str(self, key):
        return "/".join(str(x) for x in key)

    def _cached(self, key, ttl, force, producer):
        skey = self._cache_key_str(key)
        if force:
            # 主动刷新：两层缓存都失效
            with self._guard:
                self._cache.pop(key, None)
            if self.external_cache is not None:
                try:
                    self.external_cache.delete(skey)
                except Exception:  # noqa: BLE001
                    log.warning("外部缓存删除失败 key=%s", skey)
        else:
            # 1) 外部缓存（Redis/Valkey/Memcached）命中：跨进程共享，直接返回
            if self.external_cache is not None:
                try:
                    hit = self.external_cache.get(skey)
                except Exception:  # noqa: BLE001
                    hit = None
                if hit is not None:
                    payload = dict(hit)
                    payload["cached"] = True
                    payload["cached_driver"] = (self.external_cache.info().get("driver")
                                                 if self.external_cache else None)
                    return payload
            with self._guard:
                hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                payload = dict(hit[1])
                payload["cached"] = True
                payload["age"] = round(time.time() - hit[0], 1)
                return payload
        lk = self._lock_for(key)
        with lk:
            # 等锁期间别人可能已刷新
            if not force:
                if self.external_cache is not None:
                    try:
                        hit = self.external_cache.get(skey)
                    except Exception:  # noqa: BLE001
                        hit = None
                    if hit is not None:
                        payload = dict(hit)
                        payload["cached"] = True
                        return payload
                with self._guard:
                    hit = self._cache.get(key)
                if hit and time.time() - hit[0] < ttl:
                    payload = dict(hit[1])
                    payload["cached"] = True
                    payload["age"] = round(time.time() - hit[0], 1)
                    return payload
            payload = producer()
            with self._guard:
                self._cache[key] = (time.time(), payload)
            if self.external_cache is not None:
                try:
                    self.external_cache.set(skey, payload, ttl=ttl)
                except Exception:  # noqa: BLE001
                    log.warning("外部缓存写入失败 key=%s", skey)
            out = dict(payload)
            out["cached"] = False
            return out

    def next_refresh_in(self, payload, key):
        """给前端用的“缓存还剩多少秒”提示。"""
        with self._guard:
            hit = self._cache.get(key)
        if not hit:
            return 0
        return max(0, int(round(self.ttl - (time.time() - hit[0]))))

    # -- 真实地址 -----------------------------------------------------------
    def report(self, raw_addresses, since="2026-09-18", tz=8, force=False):
        if not self.storage_ready:
            raise StorageError(
                "未配置数据库：请设置 HL_DATABASE_URL（如 postgresql://user:pass@host:5432/hyperliquid）"
                "后重启服务；历史数据与账户都存库。")
        targets = validate_targets(raw_addresses, self.max_accounts)
        since_ms = parse_since(since)
        since_label = since
        key = ("real", tuple((l, a.lower()) for l, a in targets), since_label, tz)

        def produce():
            end_ms = int(time.time() * 1000)
            results, warnings, sync_rows = [], [], []
            for label, addr in targets:
                log.info("增量同步 %s %s（since=%s）", label, addr, since_label)
                if self.dispatcher is not None:
                    # 配置了消息队列：削峰填谷，任务交给 worker 消费，本请求立即返回
                    synced = self.dispatcher(addr, since_ms=since_ms, label=label)
                    if synced.get("queued"):
                        warnings.append("账户「%s」的同步任务已加入队列，稍后由后台 worker 执行；"
                                        "本次报告先展示库里已有数据。" % label)
                else:
                    synced = self.syncer.sync_account(addr, since_ms=since_ms, label=label)
                if synced.get("error"):
                    warnings.append("账户「%s」本次增量同步失败，报告用库里已有数据：%s"
                                    % (label, synced["error"]))
                live = self.syncer.live_or_last(addr, synced)
                if live["state_stale_ms"]:
                    warnings.append("账户「%s」实时资金状态没取到，用最近一次同步（%s）"
                                    % (label, _fmt_ms(live["state_stale_ms"], tz)))
                if live["orders_stale_ms"]:
                    warnings.append("账户「%s」挂单接口没返回，显示最近一次同步（%s）"
                                    % (label, _fmt_ms(live["orders_stale_ms"], tz)))

                fills = self.store.load_fills(addr, since_ms, end_ms)
                funding = self.store.load_funding(addr, since_ms, end_ms)
                if not fills and not funding:
                    warnings.append("账户「%s」在 %s 之后库里没有成交与资金费，建议确认地址或把起始日期调早。"
                                    % (label, since_label))
                r = analyze(fills, funding, live["state"], tz=tz, warnings=[],
                            spot=live["spot"], label=label)
                r["orders"] = normalize_orders(live["orders"], label)
                r["orders_ok"] = live["orders_ok"]
                results.append((label, addr, r, fills, funding))
                sync_rows.append({
                    "label": label, "address": addr,
                    "added_fills": int(synced.get("added_fills") or 0),
                    "added_funding": int(synced.get("added_funding") or 0),
                    "stored_fills": int(synced.get("stored_fills") or 0),
                    "stored_funding": int(synced.get("stored_funding") or 0),
                    "requests": int(synced.get("requests") or 0),
                    "skipped": bool(synced.get("skipped")),
                    "queued": bool(synced.get("queued")),
                    "ranges": synced.get("ranges") or [],
                    "synced_at": synced.get("synced_at"),
                    "error": synced.get("error"),
                })
            if not results:
                raise client.HyperliquidError("没有取到任何账户数据，请检查地址或稍后重试")

            payload = _assemble(results, warnings, tz, since_label)
            by_addr = {row["address"]: row for row in sync_rows}
            for acc in payload.get("accounts") or []:
                acc["sync"] = by_addr.get((acc.get("address") or "").lower())
            payload["storage"] = self.storage_info()
            payload["sync"] = {
                "mode": "queued" if any(x.get("queued") for x in sync_rows) else "incremental",
                "added_fills": sum(x["added_fills"] for x in sync_rows),
                "added_funding": sum(x["added_funding"] for x in sync_rows),
                "stored_fills": sum(x["stored_fills"] for x in sync_rows),
                "stored_funding": sum(x["stored_funding"] for x in sync_rows),
                "requests": sum(x["requests"] for x in sync_rows),
                "errors": sum(1 for x in sync_rows if x["error"]),
                "synced_at": max([x["synced_at"] or "" for x in sync_rows] or [""]) or None,
                "accounts": sync_rows,
            }
            return payload

        payload = self._cached(key, self.ttl, force, produce)
        payload["refresh_in"] = self.next_refresh_in(payload, key)
        return payload
