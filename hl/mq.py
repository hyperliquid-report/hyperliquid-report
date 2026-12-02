#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""消息队列抽象层：削峰填谷，把「要同步哪个地址」的任务排队，由 worker 慢慢消费。

支持（按 HL_QUEUE_URL 的协议自动选驱动，别名 HL_MQ_URL）：
- redis://:密码@host:6379/0  → RedisQueue（redis-py，LIST 结构 LPUSH/BRPOP，也适用 valkey://）
- kafka://user:pass@host:9092 → KafkaQueue（kafka-python，topic: hl-sync-jobs）
  多个 broker 用逗号：kafka://user:pass@h1:9092,h2:9092；带认证时默认 SASL_SSL +
  SCRAM-SHA-256，TLS/SASL 细节用 HL_KAFKA_* 调（Aiven 需 HL_KAFKA_SSL_CA 指向 ca.pem）
- rabbitmq://host:5672     或 amqp://user:pass@host:5672/vhost → RabbitQueue（pika）
- rocketmq://host:9876     → RocketQueue（rocketmq-client-python）

未配置队列：queue_from_env() 返回 None，Web 请求继续在原地（inline）同步，行为与原来完全一致；
配置了队列：同步请求改成 publish 任务 → 立即返回，worker（hl/worker.py）逐条消费，
消费时统一经过全局限速器，防止 Hyperliquid 限流。
驱动库没安装或连不上：记 warning 后返回 None，绝不影响服务启动。

消息体是 JSON：{"address": "0x..", "label": "...", "since_ms": 123, "queued_at": "..."}
"""

import datetime as dt
import json
import logging
import os

log = logging.getLogger("hl.mq")

TOPIC = "hl-sync-jobs"
REDIS_KEY = "hl:sync:jobs"


def _split_userinfo(rest):
    """把 `user:pass@host1:9092,host2:9092` 拆成 (user, password, ["host1:9092", ...])。

    URL 里没有用户信息时 user/password 为空；用户名或密码可以是百分号编码（%40 = @）。
    """
    from urllib.parse import unquote
    creds, sep, hostpart = rest.rpartition("@")
    if not sep:
        creds, hostpart = "", rest
    if ":" in creds:
        user, _, password = creds.partition(":")
    else:
        user, password = creds, ""
    hosts = [x.strip() for x in hostpart.split(",") if x.strip()]
    return unquote(user), unquote(password), hosts


def _truthy(raw, default=False):
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def kafka_options(url, env=None):
    """解析 kafka:// 地址与 HL_KAFKA_* 参数，返回 (bootstrap_servers, kwargs)。

    纯函数，不发连接，方便测试。
      kafka://host:9092
      kafka://user:pass@host1:9092,host2:9092          # 带认证时默认 SASL_SSL + SCRAM-SHA-256
    可用环境变量覆盖：
      HL_KAFKA_SECURITY_PROTOCOL  SASL_SSL / SSL / SASL_PLAINTEXT / PLAINTEXT
      HL_KAFKA_SASL_MECHANISM     SCRAM-SHA-256（默认）/ SCRAM-SHA-512 / PLAIN
      HL_KAFKA_SSL_CA             CA 证书路径（Aiven / 自签必填）
      HL_KAFKA_SSL_CERT / _KEY    客户端证书与私钥（mTLS）
      HL_KAFKA_SSL_CHECK_HOSTNAME 1/0，默认 1
    """
    env = os.environ if env is None else env
    rest = url.split("://", 1)[1] if "://" in url else url
    user, password, servers = _split_userinfo(rest)
    servers = servers or ["127.0.0.1:9092"]

    kwargs = {}
    has_creds = bool(user or password)
    proto = (env.get("HL_KAFKA_SECURITY_PROTOCOL") or "").strip().upper()
    if not proto:
        proto = "SASL_SSL" if has_creds else "PLAINTEXT"
    kwargs["security_protocol"] = proto

    if has_creds and "SASL" in proto:
        mechanism = (env.get("HL_KAFKA_SASL_MECHANISM") or "SCRAM-SHA-256").strip().upper()
        kwargs["sasl_mechanism"] = mechanism
        kwargs["sasl_plain_username"] = user
        kwargs["sasl_plain_password"] = password

    if "SSL" in proto:
        ca = (env.get("HL_KAFKA_SSL_CA") or "").strip()
        cert = (env.get("HL_KAFKA_SSL_CERT") or "").strip()
        key = (env.get("HL_KAFKA_SSL_KEY") or "").strip()
        if ca:
            kwargs["ssl_cafile"] = ca
        if cert:
            kwargs["ssl_certfile"] = cert
        if key:
            kwargs["ssl_keyfile"] = key
        kwargs["ssl_check_hostname"] = _truthy(env.get("HL_KAFKA_SSL_CHECK_HOSTNAME"), True)
    return servers, kwargs


def encode_job(address, label=None, since_ms=None):
    return json.dumps({
        "address": (address or "").strip().lower(),
        "label": label or None,
        "since_ms": since_ms,
        "queued_at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat(),
    }, ensure_ascii=False)


def decode_job(raw):
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "replace")
    try:
        job = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(job, dict) or not job.get("address"):
        return None
    return job


class QueueBackend(object):
    """统一接口：publish / consume / info。"""

    name = "backend"

    def publish(self, job_json):
        raise NotImplementedError

    def consume(self, timeout=5):
        """取一条任务；没有就等最多 timeout 秒，仍没有返回 None。"""
        raise NotImplementedError

    def info(self):
        return {"driver": self.name}

    def close(self):
        pass


class RedisQueue(QueueBackend):
    """Redis/Valkey 的 LIST 当队列：LPUSH 进、BRPOP 出（一条消息只被一个消费者拿到）。"""

    name = "redis"

    def __init__(self, url):
        import redis  # 延迟导入
        u = url.split("://", 1)
        real = "redis" + u[1] if (len(u) == 2 and u[0] not in ("redis", "rediss")) else url
        self.client = redis.Redis.from_url(
            real, decode_responses=True, socket_timeout=5, socket_connect_timeout=3)
        self.client.ping()

    def publish(self, job_json):
        try:
            return int(self.client.lpush(REDIS_KEY, job_json) or 0) > 0
        except Exception as exc:  # noqa: BLE001
            log.warning("Redis 入队失败：%s", exc)
            return False

    def consume(self, timeout=5):
        try:
            item = self.client.brpop([REDIS_KEY], timeout=max(1, int(timeout)))
            if not item or len(item) < 2:
                return None
            return decode_job(item[1])
        except Exception as exc:  # noqa: BLE001
            log.warning("Redis 出队失败：%s", exc)
            return None

    def info(self):
        return {"driver": "redis/valkey", "key": REDIS_KEY}


class KafkaQueue(QueueBackend):
    """Kafka（kafka-python）：topic hl-sync-jobs，消费者组 hl-worker。"""

    name = "kafka"

    def __init__(self, url):
        from kafka import KafkaConsumer, KafkaProducer  # 延迟导入
        servers, kwargs = kafka_options(url)
        self.servers = servers
        self.security_protocol = kwargs.get("security_protocol")
        self.producer = KafkaProducer(
            bootstrap_servers=servers, value_serializer=lambda v: v.encode("utf-8"),
            acks=1, retries=3, **kwargs)
        self.consumer = KafkaConsumer(
            TOPIC, bootstrap_servers=servers, group_id="hl-worker",
            auto_offset_reset="earliest", enable_auto_commit=True,
            value_deserializer=lambda v: v.decode("utf-8"), **kwargs)

    def publish(self, job_json):
        try:
            self.producer.send(TOPIC, job_json)
            self.producer.flush(timeout=5)
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("Kafka 入队失败：%s", exc)
            return False

    def consume(self, timeout=5):
        try:
            raw = next(self.consumer)
            return decode_job(raw.value)
        except StopIteration:
            import time
            time.sleep(0.2)
            return None
        except Exception as exc:  # noqa: BLE001
            log.warning("Kafka 出队失败：%s", exc)
            return None

    def info(self):
        return {"driver": "kafka", "topic": TOPIC, "servers": list(self.servers),
                "security_protocol": self.security_protocol}

    def close(self):
        for closer in (getattr(self.consumer, "close", None),
                       getattr(self.producer, "close", None)):
            if closer:
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass


class RabbitQueue(QueueBackend):
    """RabbitMQ（pika）：queue hl-sync-jobs。"""

    name = "rabbitmq"

    def __init__(self, url):
        import pika  # 延迟导入
        raw = url.split("://", 1)[1] if "://" in url else url
        # rabbitmq://host:5672[/vhost] 或 amqp://user:pass@host:5672/vhost
        user, password, hosts = _split_userinfo(raw)
        hostpart = hosts[0] if hosts else "127.0.0.1:5672"
        host, _, rest = hostpart.partition("/")
        hostname, _, port = host.partition(":")
        self.params = pika.ConnectionParameters(
            host=hostname or "127.0.0.1", port=int(port or 5672),
            virtual_host=rest or "/",
            credentials=pika.PlainCredentials(user or "guest", password or "guest"),
            heartbeat=60, blocked_connection_timeout=10)
        self._connect()

    def _connect(self):
        import pika
        self.conn = pika.BlockingConnection(self.params)
        self.ch = self.conn.channel()
        self.ch.queue_declare(queue=TOPIC, durable=True)

    def publish(self, job_json):
        import pika  # 延迟导入：publish 里也要用 BasicProperties，别依赖别处的局部导入
        try:
            self.ch.basic_publish(exchange="", routing_key=TOPIC,
                                  body=job_json.encode("utf-8"),
                                  properties=pika.BasicProperties(delivery_mode=2))
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("RabbitMQ 入队失败：%s", exc)
            try:
                self._connect()
            except Exception:  # noqa: BLE001
                pass
            return False

    def consume(self, timeout=5):
        import time
        deadline = time.monotonic() + max(1, int(timeout))
        try:
            while time.monotonic() < deadline:
                method, _props, body = self.ch.basic_get(TOPIC, auto_ack=True)
                if body is not None:
                    job = decode_job(body)
                    if job:
                        return job
                time.sleep(0.2)
        except Exception as exc:  # noqa: BLE001
            log.warning("RabbitMQ 出队失败：%s", exc)
            try:
                self._connect()
            except Exception:  # noqa: BLE001
                pass
        return None

    def info(self):
        return {"driver": "rabbitmq", "queue": TOPIC}

    def close(self):
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


class RocketQueue(QueueBackend):
    """RocketMQ（rocketmq-client-python）：topic hl-sync-jobs。"""

    name = "rocketmq"

    def __init__(self, url):
        from rocketmq.client import PushConsumer, Producer  # 延迟导入
        rest = url.split("://", 1)[1] if "://" in url else url
        user, _password, hosts = _split_userinfo(rest)
        if user:
            log.warning("RocketMQ 的 ACL 不通过 URL 传：已忽略 %s:…@ 部分，"
                        "请在服务端放行来源 IP", user)
        addr = (hosts[0].split("/", 1)[0] if hosts else "") or "127.0.0.1:9876"
        self.addr = addr
        self.producer = Producer(addr)
        self.producer.start()
        self._inbox = []
        self.consumer = PushConsumer(addr, "hl-worker-group")
        self.consumer.subscribe(TOPIC, self._on_msg)
        self.consumer.start()

    def _on_msg(self, msg):
        try:
            self._inbox.append(msg.body)
        except Exception:  # noqa: BLE001
            pass

    def publish(self, job_json):
        try:
            from rocketmq.client import Message
            m = Message(TOPIC)
            m.set_body(job_json.encode("utf-8"))
            self.producer.send_sync(m)
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("RocketMQ 入队失败：%s", exc)
            return False

    def consume(self, timeout=5):
        import time
        deadline = time.monotonic() + max(1, int(timeout))
        while time.monotonic() < deadline:
            if self._inbox:
                return decode_job(self._inbox.pop(0))
            time.sleep(0.2)
        return None

    def info(self):
        return {"driver": "rocketmq", "topic": TOPIC}

    def close(self):
        for closer in (getattr(self.consumer, "shutdown", None),
                       getattr(self.producer, "shutdown", None)):
            if closer:
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass


def queue_from_env(env=None):
    """按环境变量建队列；没配置返回 None（不用队列），连不上返回 None 并告警。"""
    env = os.environ if env is None else env
    url = (env.get("HL_QUEUE_URL") or env.get("HL_MQ_URL") or "").strip()
    if not url:
        return None
    scheme = url.split("://", 1)[0].lower()
    try:
        if scheme in ("redis", "rediss", "valkey"):
            return RedisQueue(url)
        if scheme == "kafka":
            # kafka-python 自己的 INFO 日志很吵（每次重连都刷屏），默认压到 WARNING
            lvl = (env.get("HL_KAFKA_LOG_LEVEL") or
                   ("DEBUG" if (env.get("HL_LOG_LEVEL") or "").upper() == "DEBUG" else "WARNING"))
            logging.getLogger("kafka").setLevel(getattr(logging, lvl.upper(), logging.WARNING))
            return KafkaQueue(url)
        if scheme in ("rabbitmq", "amqp"):
            # pika 的 INFO 日志同样很吵（每次连接/重连都刷屏），默认压到 WARNING
            lvl = (env.get("HL_RABBITMQ_LOG_LEVEL") or
                   ("DEBUG" if (env.get("HL_LOG_LEVEL") or "").upper() == "DEBUG" else "WARNING"))
            logging.getLogger("pika").setLevel(getattr(logging, lvl.upper(), logging.WARNING))
            return RabbitQueue(url)
        if scheme == "rocketmq":
            return RocketQueue(url)
        log.warning("HL_QUEUE_URL 协议 %s 不支持（可选：kafka:// rabbitmq:// rocketmq:// redis://），不启用队列", scheme)
    except ImportError as exc:
        log.warning("消息队列驱动未安装（%s）：不启用队列，同步走内联。pip 安装对应包后重启即可。", exc)
    except Exception as exc:  # noqa: BLE001
        log.warning("消息队列连接失败，本次不启用：%s", exc)
    return None
