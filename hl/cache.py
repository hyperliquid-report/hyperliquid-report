#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""缓存抽象层：统一 get / set / delete，支持 Memcached、Redis、Valkey。

设计
----
- 通过环境变量 HL_CACHE_URL（兼容别名 HL_REDIS_URL / HL_MEMCACHED_URL）选择驱动：
  * redis://host:6379/0、rediss://...、valkey://host:6379/0  → RedisCache（redis-py，Redis 与 Valkey 通用）
  * memcached://host:11211                              → MemcachedCache（pymemcache）
- 未配置缓存：cache_from_env() 返回 None，上层只用进程内字典缓存，行为与原来完全一致；
- 配置了缓存：ReportService 优先读写外部缓存（跨进程共享、重启不丢），进程内字典作二级兜底；
- 驱动库没安装：记 warning 后返回 None（宁可不用缓存也不能起不来），不会抛异常。

所有值序列化成 JSON 存取，键名统一加前缀 "hl:cache:"，避免和别的业务共用实例时冲突。
"""

import json
import logging
import os
import time

log = logging.getLogger("hl.cache")

KEY_PREFIX = "hl:cache:"


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _decode(raw):
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


class CacheBackend(object):
    """统一接口：get / set / delete / info。所有驱动都实现这三个最小操作。"""

    name = "backend"

    def get(self, key):
        raise NotImplementedError

    def set(self, key, value, ttl=60):
        raise NotImplementedError

    def delete(self, key):
        raise NotImplementedError

    def info(self):
        return {"driver": self.name}

    def close(self):
        pass


class MemoryCache(CacheBackend):
    """进程内缓存（测试与无外部缓存时的兜底），带过期时间。"""

    name = "memory"

    def __init__(self):
        self._data = {}

    def get(self, key):
        hit = self._data.get(key)
        if not hit:
            return None
        ts, ttl, value = hit
        if ttl and time.time() - ts >= ttl:
            self._data.pop(key, None)
            return None
        return value

    def set(self, key, value, ttl=60):
        self._data[key] = (time.time(), int(ttl or 0), value)
        return True

    def delete(self, key):
        return bool(self._data.pop(key, None))


class RedisCache(CacheBackend):
    """Redis / Valkey（redis-py 两个都连得上：valkey:// 等同 redis://）。"""

    name = "redis"

    def __init__(self, url, options=None):
        import redis  # 延迟导入：没装 redis 包也能启动
        u = url.split("://", 1)
        real = "redis" + u[1] if (len(u) == 2 and u[0] not in ("redis", "rediss")) else url
        self.client = redis.Redis.from_url(
            real, decode_responses=True,
            socket_timeout=3, socket_connect_timeout=3, **(options or {}))
        self.client.ping()

    def get(self, key):
        try:
            return _decode(self.client.get(KEY_PREFIX + key))
        except Exception as exc:  # noqa: BLE001
            log.warning("Redis 读缓存失败：%s", exc)
            return None

    def set(self, key, value, ttl=60):
        try:
            return bool(self.client.set(KEY_PREFIX + key, _encode(value), ex=int(ttl or 60)))
        except Exception as exc:  # noqa: BLE001
            log.warning("Redis 写缓存失败：%s", exc)
            return False

    def delete(self, key):
        try:
            return int(self.client.delete(KEY_PREFIX + key) or 0) > 0
        except Exception as exc:  # noqa: BLE001
            log.warning("Redis 删缓存失败：%s", exc)
            return False

    def info(self):
        return {"driver": "redis/valkey"}


class MemcachedCache(CacheBackend):
    """Memcached（pymemcache）。"""

    name = "memcached"

    def __init__(self, url):
        from pymemcache.client import base as memcache  # 延迟导入
        rest = url.split("://", 1)[1] if "://" in url else url
        host, _, port = rest.partition(":")
        self.client = memcache.Client((host or "127.0.0.1", int(port or 11211)),
                                      timeout=3, connect_timeout=3)
        self.client.set(KEY_PREFIX + "ping", b"1", expire=10)

    def _k(self, key):
        # memcached 键不能有空格/太长：做个短哈希
        import hashlib
        return KEY_PREFIX + hashlib.sha1(key.encode("utf-8")).hexdigest()[:32]

    def get(self, key):
        try:
            return _decode(self.client.get(self._k(key)))
        except Exception as exc:  # noqa: BLE001
            log.warning("Memcached 读缓存失败：%s", exc)
            return None

    def set(self, key, value, ttl=60):
        try:
            return bool(self.client.set(self._k(key), _encode(value), expire=int(ttl or 60)))
        except Exception as exc:  # noqa: BLE001
            log.warning("Memcached 写缓存失败：%s", exc)
            return False

    def delete(self, key):
        try:
            return self.client.delete(self._k(key), noreply=False) in (1, 0, True)
        except Exception as exc:  # noqa: BLE001
            log.warning("Memcached 删缓存失败：%s", exc)
            return False

    def info(self):
        return {"driver": "memcached"}


def cache_from_env(env=None):
    """按环境变量建缓存；没配置返回 None（不用外部缓存），连不上返回 None 并告警。"""
    env = os.environ if env is None else env
    url = (env.get("HL_CACHE_URL") or env.get("HL_REDIS_URL") or
           env.get("HL_VALKEY_URL") or env.get("HL_MEMCACHED_URL") or "").strip()
    if not url:
        return None
    scheme = url.split("://", 1)[0].lower()
    try:
        if scheme in ("redis", "rediss", "valkey"):
            return RedisCache(url)
        if scheme == "memcached":
            return MemcachedCache(url)
        log.warning("HL_CACHE_URL 协议 %s 不支持（可选：redis:// valkey:// rediss:// memcached://），不启用缓存", scheme)
    except ImportError as exc:
        log.warning("缓存驱动未安装（%s）：不启用外部缓存。pip 安装对应包后重启即可。", exc)
    except Exception as exc:  # noqa: BLE001
        log.warning("外部缓存连接失败，本次不启用：%s", exc)
    return None
