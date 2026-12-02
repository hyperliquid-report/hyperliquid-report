#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""归因分析：成交/资金费/持仓 → 汇总指标、币种与方向归因、日序列、回撤、决策提示。

算法与原单文件脚本完全一致（净盈亏 = 毛已实现 − 手续费 + 资金费；
总资产 = 现货 USDC 总余额，可用余额 = 总余额 − hold）。这里只把 print 换成 logging。
"""

import datetime as dt
import logging
import math
from collections import defaultdict

from .client import fnum, spot_hold, spot_usdc

log = logging.getLogger("hl.analytics")

DIR_RULES = [
    ("open long", "开多"), ("close long", "平多"),
    ("open short", "开空"), ("close short", "平空"),
    ("long > short", "多翻空"), ("short > long", "空翻多"),
    ("liquidat", "强制平仓"),
    ("buy", "现货买入"), ("sell", "现货卖出"),
    ("spot", "现货"), ("settle", "结算"),
]


def classify_dir(raw):
    low = (raw or "").lower()
    for key, label in DIR_RULES:
        if key in low:
            return label
    return raw or "其他"


# ---------------------------------------------------------------------------
# 资金口径（同步快照与报告共用，避免两处算法漂移）
# ---------------------------------------------------------------------------
def account_metrics(state, spot):
    """由 clearinghouseState + spotClearinghouseState 算资金与持仓口径。

    总资产 = 现货 USDC 总余额（已包含转入合约账户作抵押的 hold）；
    可用余额 = 总余额 − hold；合约权益 accountValue 是 hold 的对应值，两者不能相加。
    """
    state = state or {}
    ms = state.get("marginSummary") or {}
    s_usdc = spot_usdc(spot)            # 现货 USDC 总余额（界面「总余额」）
    s_hold = spot_hold(spot)            # 其中锁在合约账户的抵押，≈合约权益
    s_free = max(s_usdc - s_hold, 0.0)  # 现货可用（界面「可用余额」）
    av = fnum(ms.get("accountValue"))
    mu = fnum(ms.get("totalMarginUsed"))
    withdrawable = fnum(state.get("withdrawable"))
    pos_value = 0.0
    positions = 0
    for item in (state.get("assetPositions") or []):
        p = item.get("position") or {}
        if abs(fnum(p.get("szi"))) < 1e-12:
            continue
        positions += 1
        pos_value += abs(fnum(p.get("positionValue")))
    return {
        "account_value": av,             # 合约账户权益
        "notional": fnum(ms.get("totalNtlPos")),
        "margin_used": mu,
        "avail": s_free if s_usdc > 0 else (av - mu),
        "withdrawable": withdrawable,
        "order_locked": max((av - mu) - withdrawable, 0.0),
        "pos_value": pos_value,
        "spot_usdc": s_usdc,
        "spot_hold": s_hold,
        "total_assets": s_usdc if s_usdc > 0 else av,
        "positions": positions,
    }


# ---------------------------------------------------------------------------
# 单账户
# ---------------------------------------------------------------------------
def analyze(fills, funding, state, tz=8, warnings=None, spot=None, label=None):
    off = dt.timezone(dt.timedelta(hours=tz))
    warnings = warnings if warnings is not None else []

    def day_of(ms):
        return dt.datetime.fromtimestamp(ms / 1000, off).strftime("%Y-%m-%d")

    coins = defaultdict(lambda: {"n": 0, "vol": 0.0, "fee": 0.0, "realized": 0.0,
                                 "funding": 0.0, "wins": 0, "losses": 0,
                                 "win_amt": 0.0, "loss_amt": 0.0})
    dirs = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    daily = defaultdict(lambda: {"pnl": 0.0, "n": 0})
    heat = [[0] * 24 for _ in range(7)]

    tot_vol = tot_fee = tot_real = 0.0
    winners = losers = 0
    win_amt = loss_amt = 0.0
    best = worst = None
    flat_trades = []

    for f in fills:
        coin = f.get("coin", "?")
        px, sz = fnum(f.get("px")), fnum(f.get("sz"))
        vol = px * sz
        fee = fnum(f.get("fee"))
        pnl = fnum(f.get("closedPnl"))
        ts = int(f.get("time", 0))
        c = coins[coin]
        c["n"] += 1
        c["vol"] += vol
        c["fee"] += fee
        c["realized"] += pnl
        tot_vol += vol
        tot_fee += fee
        tot_real += pnl

        d = classify_dir(f.get("dir"))
        dirs[d]["n"] += 1
        dirs[d]["pnl"] += pnl

        dd = daily[day_of(ts)]
        dd["pnl"] += pnl - fee
        dd["n"] += 1

        t = dt.datetime.fromtimestamp(ts / 1000, off)
        heat[t.weekday()][t.hour] += 1

        if pnl > 0:
            winners += 1
            win_amt += pnl
            c["wins"] += 1
            c["win_amt"] += pnl
        elif pnl < 0:
            losers += 1
            loss_amt -= pnl
            c["losses"] += 1
            c["loss_amt"] -= pnl

        if pnl > 0 and (best is None or pnl > best["pnl"]):
            best = {"coin": coin, "pnl": pnl, "time": ts, "dir": d, "vol": vol, "px": px, "sz": sz}
        if pnl < 0 and (worst is None or pnl < worst["pnl"]):
            worst = {"coin": coin, "pnl": pnl, "time": ts, "dir": d, "vol": vol, "px": px, "sz": sz}
        if abs(pnl) > 1:
            flat_trades.append({"coin": coin, "pnl": pnl, "time": ts, "dir": d, "vol": vol})

    tot_funding = 0.0
    for x in funding:
        delta = x.get("delta") or {}
        amt = fnum(delta.get("usdc"))
        coin = delta.get("coin", "?")
        tot_funding += amt
        coins[coin]["funding"] += amt
        ts = int(x.get("time", 0))
        daily[day_of(ts)]["pnl"] += amt

    net = tot_real - tot_fee + tot_funding

    daily_rows = sorted(daily.items())
    cum, run = [], 0.0
    peak, max_dd, dd_day = 0.0, 0.0, None
    for d, v in daily_rows:
        run += v["pnl"]
        cum.append((d, run))
        if run > peak:
            peak = run
        if peak - run > max_dd:
            max_dd = peak - run
            dd_day = d

    coin_rows = []
    for coin, c in coins.items():
        c["net"] = c["realized"] - c["fee"] + c["funding"]
        trades = c["wins"] + c["losses"]
        c["win_rate"] = (c["wins"] / trades * 100.0) if trades else None
        c["pf"] = (c["win_amt"] / c["loss_amt"]) if c["loss_amt"] > 0 else None
        c["coin"] = coin
        coin_rows.append(c)
    coin_rows.sort(key=lambda x: x["net"], reverse=True)

    trades = winners + losers
    stats = {
        "net_pnl": net,
        "realized_pnl": tot_real,
        "fee": tot_fee,
        "funding": tot_funding,
        "volume": tot_vol,
        "fills": len(fills),
        "closing_trades": trades,
        "win_rate": (winners / trades * 100.0) if trades else None,
        "winners": winners,
        "losers": losers,
        "avg_win": (win_amt / winners) if winners else None,
        "avg_loss": (loss_amt / losers) if losers else None,
        "gross_win": win_amt,
        "gross_loss": loss_amt,
        "payoff": (win_amt / loss_amt) if loss_amt > 0 else None,
        "max_drawdown": max_dd,
        "max_dd_day": dd_day,
        "fee_ratio": (tot_fee / tot_real * 100.0) if tot_real > 0 else None,
        "avg_ticket": (tot_vol / len(fills)) if fills else 0.0,
    }

    positions = []
    for item in (state.get("assetPositions") or []):
        p = item.get("position") or {}
        szi = fnum(p.get("szi"))
        if abs(szi) < 1e-12:
            continue
        entry = fnum(p.get("entryPx"))
        pv = fnum(p.get("positionValue"))
        mark = abs(pv / szi) if szi else 0.0
        liq = p.get("liquidationPx")
        liq = fnum(liq) if liq else None
        lev = p.get("leverage") or {}
        dist = None
        if liq and mark > 0:
            dist = abs(liq - mark) / mark * 100.0
        positions.append({
            "coin": p.get("coin", "?"),
            "side": "多" if szi > 0 else "空",
            "size": szi,
            "entry": entry,
            "mark": mark,
            "value": pv,
            "upnl": fnum(p.get("unrealizedPnl")),
            "roe": fnum(p.get("returnOnEquity")) * 100.0,
            "leverage": lev.get("value"),
            "liq": liq,
            "liq_dist": dist,
        })
    positions.sort(key=lambda x: -abs(x["value"]))

    m = account_metrics(state, spot)
    s_usdc, s_hold = m["spot_usdc"], m["spot_hold"]
    av, total = m["account_value"], m["total_assets"]
    account = {
        "account_value": av,             # 合约账户权益
        "notional": m["notional"],
        "margin_used": m["margin_used"],
        "avail": m["avail"],
        "withdrawable": m["withdrawable"],
        "order_locked": m["order_locked"],
        "pos_value": m["pos_value"],
        "spot_usdc": s_usdc,
        "spot_hold": s_hold,
        "total_assets": total,
    }

    log.info("资金核算（%s）：总资产 %.8f，hold %.8f，合约权益 %.8f，可用 %.8f",
             label or "本账户", total, s_hold, av, account["avail"])
    if abs(s_hold - av) > max(0.05, av * 0.01):
        log.warning("现货 hold（%.8f）与合约权益（%.8f）差异较大，可能有资金在转账中", s_hold, av)

    if not fills:
        warnings.append("未取到任何成交记录：请确认地址是 Hyperliquid 交易账户（而非仅充值过的空地址），或放宽起始日期。")
    if len(fills) >= 2000 * 2:
        warnings.append("成交记录较多，已自动分页抓取；如怀疑缺漏，可缩小起始日期分次查询。")
    warnings.append("累计曲线为“已实现净盈亏（含手续费与资金费）”，不含未实现盈亏、出入金与返佣。")
    warnings.append("每日净盈亏按自然日汇总，首末成交日之间的全部日期都画在横轴上（不截断、不取时间窗）；无成交的日期保留空位、不画柱子。")
    warnings.append("总资产 = 现货 USDC 总余额（界面「总余额」，已包含转入合约账户做抵押的那部分 hold）；可用余额 = 总余额 − hold。合约权益 accountValue 是 hold 的对应值，两者不能相加，否则重复计算。")

    winners_list = sorted([t for t in flat_trades if t["pnl"] > 0], key=lambda x: -x["pnl"])[:8]
    losers_list = sorted([t for t in flat_trades if t["pnl"] < 0], key=lambda x: x["pnl"])[:8]
    return {
        "stats": stats,
        "coins": coin_rows,
        "dirs": [{"dir": k, "n": v["n"], "pnl": v["pnl"]}
                 for k, v in sorted(dirs.items(), key=lambda kv: -kv[1]["n"])],
        "daily": [[d, v["pnl"], v["n"]] for d, v in daily_rows],
        "cum": [[d, v] for d, v in cum],
        "heatmap": heat,
        "positions": positions,
        "account": account,
        "best": best,
        "worst": worst,
        "bottom": losers_list,
        "top": winners_list,
        "warnings": warnings,
        "first_ts": min((int(f.get("time", 0)) for f in fills), default=None),
        "last_ts": max((int(f.get("time", 0)) for f in fills), default=None),
    }


# ---------------------------------------------------------------------------
# 多账户汇总
# ---------------------------------------------------------------------------
def merge_results(items, warnings=None):
    """items = [(label, address, analyze_result), ...]，返回结构与 analyze() 一致。"""
    warnings = warnings if warnings is not None else []
    total = {"net_pnl": 0.0, "realized_pnl": 0.0, "fee": 0.0, "funding": 0.0,
             "volume": 0.0, "fills": 0, "closing_trades": 0, "winners": 0,
             "losers": 0, "gross_win": 0.0, "gross_loss": 0.0}
    coin_acc = defaultdict(lambda: {"n": 0, "vol": 0.0, "fee": 0.0, "realized": 0.0,
                                    "funding": 0.0, "wins": 0, "losses": 0,
                                    "win_amt": 0.0, "loss_amt": 0.0})
    dir_acc = defaultdict(lambda: {"n": 0, "pnl": 0.0})
    heat = [[0] * 24 for _ in range(7)]
    daily = defaultdict(float)
    positions, accounts, best, worst = [], [], None, None
    pool_win, pool_loss = [], []
    equity = notional = margin = withdrawable = spot_sum = pos_val = avail = locked = assets = spot_hold_sum = 0.0

    for label, addr, r in items:
        s = r["stats"]
        for key in ("net_pnl", "realized_pnl", "fee", "funding", "volume",
                    "gross_win", "gross_loss"):
            total[key] += s.get(key) or 0.0
        for key in ("fills", "closing_trades", "winners", "losers"):
            total[key] += s.get(key) or 0

        for d, v, _n in r["daily"]:
            daily[d] += v
        for d in range(7):
            for hr in range(24):
                heat[d][hr] += r["heatmap"][d][hr]

        for c in r["coins"]:
            a = coin_acc[c["coin"]]
            for key in ("n", "vol", "fee", "realized", "funding", "wins", "losses",
                        "win_amt", "loss_amt"):
                a[key] += c.get(key) or 0
        for d in r["dirs"]:
            dir_acc[d["dir"]]["n"] += d["n"]
            dir_acc[d["dir"]]["pnl"] += d["pnl"]

        for p in r["positions"]:
            q = dict(p)
            q["account"] = label
            positions.append(q)
        acct = r["account"]
        equity += acct.get("account_value") or 0.0
        notional += acct.get("notional") or 0.0
        margin += acct.get("margin_used") or 0.0
        avail += acct.get("avail") or 0.0
        locked += acct.get("order_locked") or 0.0
        withdrawable += acct.get("withdrawable") or 0.0
        pos_val += acct.get("pos_value") or 0.0
        spot_sum += acct.get("spot_usdc") or 0.0
        spot_hold_sum += acct.get("spot_hold") or 0.0
        assets += acct.get("total_assets") or 0.0

        if r.get("best") and (best is None or r["best"]["pnl"] > best["pnl"]):
            best = dict(r["best"], account=label)
        if r.get("worst") and (worst is None or r["worst"]["pnl"] < worst["pnl"]):
            worst = dict(r["worst"], account=label)
        pool_win.extend([dict(t, account=label) for t in (r.get("top") or [])])
        pool_loss.extend([dict(t, account=label) for t in (r.get("bottom") or [])])

        accounts.append({"label": label, "address": addr, "stats": s,
                         "account": acct, "positions": len(r["positions"]),
                         "cum": r["cum"], "warnings": r.get("warnings") or []})

    cum = []
    run = peak = 0.0
    dd, ddd = 0.0, None
    for d in sorted(daily):
        run += daily[d]
        cum.append([d, run])
        if run > peak:
            peak = run
        if peak - run > dd:
            dd, ddd = peak - run, d

    trades = total["winners"] + total["losers"]
    stats = {
        "net_pnl": total["net_pnl"],
        "realized_pnl": total["realized_pnl"],
        "fee": total["fee"],
        "funding": total["funding"],
        "volume": total["volume"],
        "fills": total["fills"],
        "closing_trades": total["closing_trades"],
        "win_rate": (total["winners"] / trades * 100.0) if trades else None,
        "winners": total["winners"],
        "losers": total["losers"],
        "avg_win": (total["gross_win"] / total["winners"]) if total["winners"] else None,
        "avg_loss": (total["gross_loss"] / total["losers"]) if total["losers"] else None,
        "gross_win": total["gross_win"],
        "gross_loss": total["gross_loss"],
        "payoff": (total["gross_win"] / total["gross_loss"]) if total["gross_loss"] > 0 else None,
        "max_drawdown": dd,
        "max_dd_day": ddd,
        "fee_ratio": (total["fee"] / total["realized_pnl"] * 100.0) if total["realized_pnl"] > 0 else None,
        "avg_ticket": (total["volume"] / total["fills"]) if total["fills"] else 0.0,
    }

    coin_rows = []
    for coin, c in coin_acc.items():
        c["net"] = c["realized"] - c["fee"] + c["funding"]
        t = c["wins"] + c["losses"]
        c["win_rate"] = (c["wins"] / t * 100.0) if t else None
        c["pf"] = (c["win_amt"] / c["loss_amt"]) if c["loss_amt"] > 0 else None
        c["coin"] = coin
        coin_rows.append(c)
    coin_rows.sort(key=lambda x: x["net"], reverse=True)

    pool_win.sort(key=lambda x: -x["pnl"])
    pool_loss.sort(key=lambda x: x["pnl"])

    warnings.append("多账户汇总：各子账户成交与盈亏直接相加；曲线按日期对齐后合并。")

    return {
        "stats": stats,
        "coins": coin_rows,
        "dirs": [{"dir": k, "n": v["n"], "pnl": v["pnl"]}
                 for k, v in sorted(dir_acc.items(), key=lambda kv: -kv[1]["n"])],
        "daily": [[d, daily[d], 0] for d in sorted(daily)],
        "cum": cum,
        "heatmap": heat,
        "positions": positions,
        "account": {"account_value": equity, "notional": notional,
                    "margin_used": margin, "avail": avail,
                    "withdrawable": withdrawable, "order_locked": locked,
                    "pos_value": pos_val, "spot_usdc": spot_sum,
                    "spot_hold": spot_hold_sum,
                    "total_assets": assets},
        "accounts": accounts,
        "best": best,
        "worst": worst,
        "bottom": pool_loss[:8],
        "top": pool_win[:8],
        "warnings": warnings,
        "first_ts": min([a for a in (r.get("first_ts") for _, _, r in items) if a], default=None),
        "last_ts": max([a for a in (r.get("last_ts") for _, _, r in items) if a], default=None),
    }


def _corr(x, y):
    n = len(x)
    if n < 2:
        return None
    mx, my = sum(x) / n, sum(y) / n
    num = sum((a - mx) * (b - my) for a, b in zip(x, y))
    dx = math.sqrt(sum((a - mx) ** 2 for a in x))
    dy = math.sqrt(sum((b - my) ** 2 for b in y))
    return (num / (dx * dy)) if (dx > 0 and dy > 0) else None


def build_insights(res):
    s, out = res["stats"], []
    if not res["stats"]["fills"]:
        return ["本次没有可分析的成交数据。"]
    if s["net_pnl"] > 0:
        if s["fee_ratio"] is not None:
            out.append("区间净盈利 $%s，手续费相当于毛盈亏的 %.1f%%。"
                       % (fmt(s["net_pnl"]), s["fee_ratio"]))
        else:
            out.append("区间净盈利 $%s，但毛已实现盈亏为负，靠资金费与费用结构才转正——盈利质量偏弱。"
                       % fmt(s["net_pnl"]))
    else:
        out.append("区间净亏损 $%s，其中手续费 $%s、资金费 $%s。"
                   % (fmt(abs(s["net_pnl"])), fmt(s["fee"]), fmt(s["funding"])))
    if s["win_rate"] is not None:
        ratio = (s["avg_win"] / s["avg_loss"]) if (s["avg_win"] and s["avg_loss"]) else None
        if ratio is not None and s["win_rate"] > 70 and ratio < 0.5:
            be = 100 * s["avg_loss"] / (s["avg_loss"] + s["avg_win"])
            out.append("胜率 %.0f%% 很高，但平均每笔只赚 $%s、亏 $%s（均盈亏比 %.2f）——靠胜率而非赔率，"
                       "盈亏平衡胜率约 %.0f%%，胜率一掉到该线以下就会亏钱。"
                       % (s["win_rate"], fmt(s["avg_win"]), fmt(s["avg_loss"]), ratio, be))
        elif s["win_rate"] < 45 and (s["payoff"] or 0) > 1.6:
            out.append("胜率仅 %.0f%%，靠 %.2f 的盈亏比赚钱——典型趋势跟随结构，重点在砍亏损单要快。"
                       % (s["win_rate"], s["payoff"]))
        elif s["win_rate"] > 60 and (s["payoff"] or 0) < 1.0:
            out.append("胜率 %.0f%% 但盈亏比不足 1，属于“小赚多、大亏少次”结构，需盯住单笔最大亏损。" % s["win_rate"])
        else:
            out.append("胜率 %.0f%%、盈亏比 %s。" % (s["win_rate"], ("%.2f" % s["payoff"]) if s["payoff"] else "—"))
    if res["coins"]:
        top = res["coins"][0]
        share = (top["net"] / s["net_pnl"] * 100.0) if s["net_pnl"] else 0
        out.append("贡献最大的是 %s（净 $%s，占总净盈亏 %.0f%%），集中度值得留意。"
                   % (top["coin"], fmt(top["net"]), share))
        bad = [c for c in res["coins"] if c["net"] < 0][:2]
        if bad:
            out.append("主要失血：%s。" % "、".join("%s 净亏 $%s" % (c["coin"], fmt(abs(c["net"]))) for c in bad))
    if s["fee_ratio"] and s["fee_ratio"] > 35:
        out.append("手续费/毛盈亏已达 %.0f%%，明显偏高：优先用限价单（maker 返佣）并降低无效换手。" % s["fee_ratio"])
    if res["positions"]:
        risky = [p for p in res["positions"] if p["liq_dist"] is not None and p["liq_dist"] < 15]
        if risky:
            out.append("当前 %s 距强平价不足 15%%，是眼下最需要处理的仓位风险。"
                       % "、".join(p["coin"] for p in risky))

    accs = res.get("accounts") or []
    if len(accs) > 1:
        ranked = sorted(accs, key=lambda a: -(a["stats"]["net_pnl"] or 0))
        out.append("子账户分化：%s 最佳（净 %s），%s 最弱（净 %s）。"
                   % (acc_name(ranked[0]), fmt_usd(ranked[0]["stats"]["net_pnl"]),
                      acc_name(ranked[-1]), fmt_usd(ranked[-1]["stats"]["net_pnl"])))
        neg = [acc_name(a) for a in accs if (a["stats"]["net_pnl"] or 0) < 0]
        if neg:
            out.append("区间亏损的账户：%s，建议先分清是策略失效还是执行失误。" % "、".join(neg))

        series = {}
        for a in accs:
            prev, m = 0.0, {}
            for d, v in a["cum"]:
                m[d] = v - prev
                prev = v
            series[a["label"]] = m
        days = sorted(set().union(*[set(m) for m in series.values()])) if series else []
        keys = list(series)
        cs = []
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                c = _corr([series[keys[i]].get(d, 0.0) for d in days],
                          [series[keys[j]].get(d, 0.0) for d in days])
                if c is not None:
                    cs.append(c)
        if cs:
            avg = sum(cs) / len(cs)
            if avg > 0.8:
                out.append("各账户日盈亏相关系数均值 %.2f，高度同步——本质是同一策略的多份副本，"
                           "分账户并没有分散风险，真正出事时会一起回撤。" % avg)
            elif avg > 0.3:
                out.append("各账户日盈亏相关系数均值 %.2f，部分同步，分散有效但不彻底。" % avg)
            else:
                out.append("各账户日盈亏相关系数均值 %.2f，相关性低，分账户确实降低了组合波动。" % avg)
    return out


# ---------------------------------------------------------------------------
# 格式化
# ---------------------------------------------------------------------------
def fmt(v, nd=2):
    if v is None:
        return "—"
    sign = "-" if v < 0 else ""
    return "%s%s" % (sign, format(abs(v), ",.%df" % nd))


def fmt_usd(v, nd=2):
    return "—" if v is None else ("-$" + fmt(abs(v), nd) if v < 0 else "$" + fmt(v, nd))


def fmt_k(v):
    if v is None:
        return "—"
    a = abs(v)
    sign = "-" if v < 0 else ""
    if a >= 1e9:
        return "%s$%.2fB" % (sign, a / 1e9)
    if a >= 1e6:
        return "%s$%.2fM" % (sign, a / 1e6)
    if a >= 1e3:
        return "%s$%.1fK" % (sign, a / 1e3)
    return "%s$%.0f" % (sign, a)


def cls(v):
    return "up" if (v or 0) > 0 else ("down" if (v or 0) < 0 else "")


def short_addr(a):
    a = (a or "").strip()
    if len(a) < 14:
        return a
    return a[:8] + "…" + a[-4:]


def acc_name(a):
    return "%s（%s）" % (a.get("label") or "—", short_addr(a.get("address")))