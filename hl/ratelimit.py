#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""对 Hyperliquid 接口的全局请求限速（防止被对方限流）。

限速值只在配置文件里设：`HL_API_RATE_MIN_MS=200`（毫秒，0 = 不限速，默认 200）。
所有消费者（Web 请求、后台同步线程、消息队列 worker）在每次真正调用 Hyperliquid
接口前都要先 wait()，保证整个系统对外的请求节奏不超过配置的上限。

- 启动时从配置文件读一次，页面上只能查看不能改（改配置后重启生效）；
- 跨进程场景下每个进程各自持有限速器，间隔按进程数近似放大，需要严格全局时
  由队列 worker 单点负责出网请求。
"""

import logging
import os
import threading
import time

log = logging.getLogger("hl.ratelimit")

DEFAULT_MIN_INTERVAL_MS = 200


class RateLimiter(object):
    """线程安全的“最小间隔”限速器：每次 wait() 保证与上一次放行间隔 >= min_interval_ms。"""

    def __init__(self, min_interval_ms=DEFAULT_MIN_INTERVAL_MS):
        self._lock = threading.Lock()
        self._last = 0.0
        self._interval_ms = max(0.0, float(min_interval_ms or 0))

    @property
    def min_interval_ms(self):
        with self._lock:
            return self._interval_ms

    def update(self, min_interval_ms):
        """动态调整间隔（管理员保存设置后调用，立即生效）。"""
        with self._lock:
            self._interval_ms = max(0.0, float(min_interval_ms or 0))
        return self._interval_ms

    def wait(self, address=""):
        """阻塞到可以发下一个请求；返回本次等待的秒数（0 = 没等）。"""
        interval = self._interval_ms / 1000.0
        if interval <= 0:
            return 0.0
        with self._lock:
            now = time.monotonic()
            earliest = self._last + interval
            if now < earliest:
                sleep_s = earliest - now
            else:
                sleep_s = 0.0
            # 先占住槽位（别的线程等的时间在这之后顺延）
            self._last = max(now, earliest)
        if sleep_s > 0:
            time.sleep(sleep_s)
            return sleep_s
        return 0.0

    def view(self):
        with self._lock:
            return {"min_interval_ms": int(self._interval_ms),
                    "max_requests_per_second": round(1000.0 / self._interval_ms, 2)
                    if self._interval_ms > 0 else None}


RATE_ENV = "HL_API_RATE_MIN_MS"
RATE_HINT = ("限速只在配置文件（config.env 的 HL_API_RATE_MIN_MS）里设置，"
             "页面上只能查看；改完配置后重启服务生效。")


def rate_from_env(default_ms=DEFAULT_MIN_INTERVAL_MS):
    """从配置文件读限速参数（HL_API_RATE_MIN_MS，毫秒，0 = 不限速）。"""
    raw = (os.getenv(RATE_ENV) or "").strip()
    if not raw:
        return max(0, int(default_ms))
    try:
        ms = int(float(raw))
    except (TypeError, ValueError):
        log.warning("%s=%r 不是整数，回落为 %d ms", RATE_ENV, raw, default_ms)
        return max(0, int(default_ms))
    return min(60000, max(0, ms))
