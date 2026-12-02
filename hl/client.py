#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hyperliquid 公开 info 接口客户端：分页取全量成交、资金费、账户状态与现货余额。

取数逻辑与原单文件脚本保持一致（分页 2000 条 / 30 天资金费窗口 / 3 次重试），
只是为了在 Web 进程里复用，改成 logging 输出，不再 print。
"""

import json
import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("hl.client")

API_URL = "https://api.hyperliquid.xyz/info"
PAGE_LIMIT = 2000            # userFillsByTime 单页上限
MAX_PAGES = 600
FUNDING_STEP_MS = 30 * 24 * 3600 * 1000
USER_AGENT = "hyperliquid-portfolio-web/1.0"


class HyperliquidError(RuntimeError):
    """接口调用失败（重试耗尽或返回异常）。"""


def fnum(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _iso(ms):
    import datetime as dt
    try:
        return dt.datetime.fromtimestamp(int(ms) / 1000.0).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:  # noqa: BLE001
        return str(ms)


def api(payload, retries=3, timeout=25):
    """POST 一次 info 接口，带指数退避重试。"""
    body = json.dumps(payload).encode("utf-8")
    last = None
    log.debug("→ %s %s", payload.get("type"), {k: v for k, v in payload.items() if k != "type"})
    for i in range(retries):
        t0 = time.time()
        try:
            req = urllib.request.Request(
                API_URL,
                data=body,
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            n = len(data) if isinstance(data, (list, dict)) else 0
            log.debug("← %s %d 项 %.2fs", payload.get("type"), n, time.time() - t0)
            return data
        except Exception as exc:  # noqa: BLE001
            last = exc
            log.warning("%s 第 %d/%d 次失败：%s", payload.get("type"), i + 1, retries, exc)
            time.sleep(1.2 * (i + 1))
    raise HyperliquidError("请求 %s 失败：%s" % (payload.get("type"), last))


def fetch_all_fills(user, start_ms, end_ms):
    """按时间向前翻页拉全量成交（每页最多 2000 条），按 tid 去重。"""
    fills, seen = [], set()
    cursor, page = start_ms, 0
    while cursor < end_ms:
        page += 1
        batch = api({"type": "userFillsByTime", "user": user,
                     "startTime": cursor, "endTime": end_ms}) or []
        added = 0
        for f in batch:
            key = f.get("tid") or (f.get("time"), f.get("hash"), f.get("oid"), f.get("coin"))
            if key in seen:
                continue
            seen.add(key)
            fills.append(f)
            added += 1
        log.info("成交第%d页 %s → %s：返回 %d 条，新增 %d，累计 %d",
                 page, _iso(cursor), _iso(end_ms), len(batch), added, len(fills))
        if len(batch) < PAGE_LIMIT:
            break
        nxt = batch[-1].get("time", cursor)
        if nxt <= cursor:
            nxt = cursor + 1
        cursor = nxt
        time.sleep(0.15)
        if page >= MAX_PAGES:
            log.warning("达到 %d 页上限，数据可能不完整", MAX_PAGES)
            break
    fills.sort(key=lambda x: x.get("time", 0))
    return fills


def fetch_funding(user, start_ms, end_ms):
    """按 30 天窗口拉资金费，按 (time, hash, coin) 去重。"""
    out, seen = [], set()
    cursor = start_ms
    while cursor < end_ms:
        end = min(cursor + FUNDING_STEP_MS, end_ms)
        batch = api({"type": "userFunding", "user": user,
                     "startTime": cursor, "endTime": end}) or []
        for x in batch:
            key = (x.get("time"), x.get("hash"), (x.get("delta") or {}).get("coin"))
            if key in seen:
                continue
            seen.add(key)
            out.append(x)
        cursor = end
        time.sleep(0.15)
    out.sort(key=lambda x: x.get("time", 0))
    log.info("资金费 %d 条", len(out))
    return out


def fetch_state(user):
    """合约账户状态（含 marginSummary / assetPositions）；失败返回 {}，由调用方降级。"""
    try:
        st = api({"type": "clearinghouseState", "user": user}) or {}
    except Exception as exc:  # noqa: BLE001
        log.warning("账户状态拉取失败：%s", exc)
        return {}
    ms = st.get("marginSummary") or {}
    log.info("账户状态：accountValue=%s totalMarginUsed=%s withdrawable=%s 持仓=%d",
             ms.get("accountValue"), ms.get("totalMarginUsed"), st.get("withdrawable"),
             len(st.get("assetPositions") or []))
    return st


def fetch_spot(user):
    """现货余额（仅 USDC 计入参考，不并入总资产）。"""
    try:
        sp = api({"type": "spotClearinghouseState", "user": user}) or {}
    except Exception as exc:  # noqa: BLE001
        log.warning("现货余额拉取失败（现货记为 0）：%s", exc)
        return {}
    return sp


def spot_usdc(spot):
    """现货 USDC 总余额（界面「总余额」）。其中 hold 是锁在合约账户的抵押。"""
    for b in ((spot or {}).get("balances") or []):
        if (b.get("coin") or "").upper() == "USDC":
            return fnum(b.get("total"))
    return 0.0


def spot_hold(spot):
    """现货 USDC 中被锁定的部分（转入合约当抵押）——约等于合约账户权益。"""
    for b in ((spot or {}).get("balances") or []):
        if (b.get("coin") or "").upper() == "USDC":
            return fnum(b.get("hold"))
    return 0.0


def fetch_open_orders(user):
    """当前挂单。返回 (orders, ok)：ok=False 表示接口挂了，不能当成“没有挂单”。

    优先 frontendOpenOrders：比 openOrders 多带 orderType / triggerPx / isTrigger /
    triggerCondition / reduceOnly / isPositionTpsl / origSz，前端才能分清限价单、
    触发单、持仓止盈止损。失败时退回 openOrders，至少能拿到数量与价格。
    """
    for typ in ("frontendOpenOrders", "openOrders"):
        try:
            data = api({"type": typ, "user": user}) or []
        except Exception as exc:  # noqa: BLE001
            log.warning("挂单拉取失败（%s）：%s", typ, exc)
            continue
        if not isinstance(data, list):
            log.warning("挂单返回结构异常（%s）：%s", typ, type(data).__name__)
            continue
        log.info("挂单 %d 笔（%s）", len(data), typ)
        return data, True
    log.warning("挂单两种接口都失败，本次挂单数据标记为未知")
    return [], False


def fetch_bundle(user, start_ms, end_ms):
    """一次取齐某地址的四类数据 + 当前挂单。"""
    fills = fetch_all_fills(user, start_ms, end_ms)
    funding = fetch_funding(user, start_ms, end_ms)
    state = fetch_state(user)
    spot = fetch_spot(user)
    orders, orders_ok = fetch_open_orders(user)
    return {"fills": fills, "funding": funding, "state": state, "spot": spot,
            "orders": orders, "orders_ok": orders_ok}