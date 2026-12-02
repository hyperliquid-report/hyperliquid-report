#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同步任务 worker：从消息队列取任务，限速后逐个同步（削峰填谷的“消费端”）。

两种运行方式
------------
1. 应用内线程（默认）：app.py 启动时起后台线程，HL_QUEUE_WORKER=1（默认）开启、
   =0 关闭；线程数用 HL_QUEUE_WORKERS 控制（默认 1）。和 Web 共用一个进程，
   限速器全局限速；
2. 独立进程：python3 -m hl.worker（生产建议：Web 多进程 gunicorn 时，出网请求
   集中到这个进程，限速才是真正的全局总量）。参数：
     HL_QUEUE_URL=redis://127.0.0.1:6379/0 HL_DATABASE_URL=... python3 -m hl.worker

消费循环：consume() → （每次真正调 Hyperliquid 接口前由 SyncEngine 统一限速） →
sync_account → 记日志。队列没配置时 worker 不启动。
管理员改了限速设置后，worker 每轮消费前从库里刷新限速参数，无需重启。
"""

import logging
import os
import threading
import time

from . import db as hldb
from . import mq as hlmq
from . import ratelimit as hlrate
from . import store as hlst
from . import sync as hlsync

log = logging.getLogger("hl.worker")


class SyncWorker(object):
    def __init__(self, store, syncer, queue, rate_limiter=None, poll_timeout=5):
        self.store = store
        self.syncer = syncer
        self.queue = queue
        self.rate_limiter = rate_limiter
        self.poll_timeout = poll_timeout
        self.stop_event = threading.Event()
        self.jobs_done = 0
        self.jobs_failed = 0

    def _refresh_rate(self):
        """限速来自配置文件，进程启动时已定；这里保留空实现保持调用点不变。"""
        return None

    def process(self, job):
        addr = (job.get("address") or "").strip().lower()
        label = job.get("label")
        since_ms = job.get("since_ms")
        log.info("worker 消费同步任务：%s %s", label or "", addr)
        try:
            out = self.syncer.sync_account(addr, since_ms=since_ms, label=label)
            if out.get("error"):
                self.jobs_failed += 1
                log.warning("worker 同步 %s 失败：%s", addr, out["error"])
            else:
                self.jobs_done += 1
                log.info("worker 同步 %s 完成：+%d 成交 +%d 资金费",
                         addr, out.get("added_fills") or 0, out.get("added_funding") or 0)
            return out
        except Exception as exc:  # noqa: BLE001
            self.jobs_failed += 1
            log.exception("worker 处理任务异常：%s", exc)
            return None

    def run(self):
        log.info("同步 worker 启动：%s", self.queue.info() if self.queue else None)
        while not self.stop_event.is_set():
            self._refresh_rate()
            try:
                job = self.queue.consume(timeout=self.poll_timeout)
            except Exception as exc:  # noqa: BLE001
                log.warning("队列消费异常，稍后重试：%s", exc)
                time.sleep(2.0)
                continue
            if job is None:
                continue
            self.process(job)
        log.info("同步 worker 停止")

    def run_forever_in_thread(self, name="hl-sync-worker"):
        t = threading.Thread(target=self.run, name=name, daemon=True)
        t.start()
        return t

    def view(self):
        return {"driver": (self.queue.info().get("driver") if self.queue else None),
                "jobs_done": self.jobs_done, "jobs_failed": self.jobs_failed}


def start_workers(store, syncer, queue, rate_limiter=None, n=None, poll_timeout=5):
    """在应用内启动 n 个 worker 线程；返回 worker 对象列表（单 worker 常用）。"""
    if queue is None:
        return []
    n = int(n or os.getenv("HL_QUEUE_WORKERS", "1"))
    workers = []
    for i in range(max(1, n)):
        w = SyncWorker(store, syncer, queue, rate_limiter=rate_limiter,
                       poll_timeout=poll_timeout)
        w.run_forever_in_thread(name="hl-sync-worker-%d" % (i + 1))
        workers.append(w)
    return workers


def _main():
    logging.basicConfig(level=os.getenv("HL_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    queue = hlmq.queue_from_env()
    if queue is None:
        log.error("未配置消息队列（HL_QUEUE_URL），独立 worker 无事可做，退出。")
        raise SystemExit(1)
    dsn = hldb.dsn_from_env()
    if not dsn:
        log.error("未配置数据库（HL_DATABASE_URL），worker 无法启动。")
        raise SystemExit(1)
    db = hldb.database_from_env()
    store = hlst.ReportStore(db)
    syncer = hlsync.SyncEngine(store)
    rate = hlrate.RateLimiter(hlrate.rate_from_env())
    worker = SyncWorker(store, syncer, queue, rate_limiter=rate)
    log.info("独立同步 worker 已启动：存储=%s 队列=%s 限速=%dms",
             db.safe_dsn, queue.info().get("driver"), rate.min_interval_ms)
    try:
        worker.run()
    except KeyboardInterrupt:
        worker.stop_event.set()
    finally:
        queue.close()


if __name__ == "__main__":
    _main()
