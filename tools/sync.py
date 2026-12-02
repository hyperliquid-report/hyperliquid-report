#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""增量同步命令行：把地址簿里的账户补齐到当前（适合放进 cron / systemd timer）。

    python3 tools/sync.py                # 同步地址簿全部账户
    python3 tools/sync.py --address 0x… --address 0x…   # 只同步指定地址
    python3 tools/sync.py --since 2024-01-01            # 顺便回补更早的历史
    python3 tools/sync.py --loop 300                    # 常驻：每 300 秒跑一轮

只拉「库里游标 − 重叠窗口」到当前这一段，重复执行不会产生重复行。
配置与 Web 服务一致：只需 HL_DATABASE_URL（或 HL_PG_*）；账户取自数据库地址簿（页面上添加）。
"""

import argparse
import logging
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hl import db as hldb, store as hlst, sync as hlsync  # noqa: E402
from hl.service import parse_since  # noqa: E402

log = logging.getLogger("hl.sync.cli")


def build():
    dsn = hldb.dsn_from_env()
    if not dsn:
        print("未配置数据库：请设置 HL_DATABASE_URL=postgresql://user:pass@host:5432/hyperliquid",
              file=sys.stderr)
        return None, None
    database = hldb.database_from_env()
    store = hlst.ReportStore(database)
    return store, hlsync.SyncEngine(store)


def run_once(engine, store, addresses=None, since=None):
    since_ms = parse_since(since) if since else None
    rows = []
    if addresses:
        targets = [{"address": a, "label": None} for a in addresses]
    else:
        targets = [{"address": a["address"], "label": a["label"]} for a in store.list_accounts()]
    if not targets:
        print("没有要同步的账户（地址簿为空）。")
        return 0
    for t in targets:
        r = engine.sync_account(t["address"], since_ms=since_ms, label=t["label"])
        rows.append(r)
        if r["error"]:
            print("✗ %-12s %s 失败：%s" % (t["label"] or "-", t["address"][:10], r["error"]))
        else:
            print("✓ %-12s %s 新增成交 %d 笔 / 资金费 %d 条，库内共 %d 笔（请求 %d 次%s）"
                  % (t["label"] or "-", t["address"][:10], r["added_fills"], r["added_funding"],
                     r["stored_fills"], r["requests"], "，无需下载" if r["skipped"] else ""))
    return sum(1 for r in rows if r["error"])


def main(argv=None):
    ap = argparse.ArgumentParser(description="Hyperliquid 增量同步")
    ap.add_argument("--address", action="append", default=[], help="只同步这些地址（可重复）")
    ap.add_argument("--since", default=None, help="回补到该日期（YYYY-MM-DD）")
    ap.add_argument("--loop", type=int, default=0, help="常驻模式，每 N 秒跑一轮")
    args = ap.parse_args(argv)
    logging.basicConfig(level=os.getenv("HL_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    store, engine = build()
    if not store:
        return 2
    while True:
        t0 = time.time()
        bad = run_once(engine, store, args.address or None, args.since)
        print("完成，用时 %.1fs，失败 %d 个账户" % (time.time() - t0, bad))
        if args.loop <= 0:
            return 1 if bad else 0
        time.sleep(max(10, args.loop))


if __name__ == "__main__":
    sys.exit(main())