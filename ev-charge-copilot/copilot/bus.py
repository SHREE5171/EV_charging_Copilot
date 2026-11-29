"""Message bus abstraction.

Every stage is a *Processor*: it names its input topics (logical suffixes) and turns
one input message into zero or more output messages. The same processor code runs:
  * on Condense, wired to the shared Kafka cluster (KafkaRunner), and
  * locally / in tests, wired to an in-memory bus (InMemoryBus).
"""
from __future__ import annotations

import json
import logging
import time
from collections import defaultdict, deque
from typing import Any, Callable, Iterable, Protocol

from . import config

log = logging.getLogger("copilot.bus")

Out = tuple[str, str | None, dict]  # (topic suffix, key, value)


class Processor(Protocol):
    name: str
    inputs: list[str]

    def handle(self, topic: str, value: dict) -> Iterable[Out]: ...


# --------------------------------------------------------------------------- in-memory
class InMemoryBus:
    """Fan-out bus: every subscriber of a topic gets every message, in order."""

    def __init__(self) -> None:
        self.subs: dict[str, list[deque]] = defaultdict(list)
        self.processors: list[tuple[Processor, deque]] = []
        self.taps: dict[str, list[Callable[[dict], None]]] = defaultdict(list)
        self.counts: dict[str, int] = defaultdict(int)

    def add(self, proc: Processor) -> None:
        q: deque = deque()
        for t in proc.inputs:
            self.subs[t].append(q)
        self.processors.append((proc, q))

    def tap(self, topic: str, fn: Callable[[dict], None]) -> None:
        """Observe a topic without being a processor (tests, local gateway)."""
        self.taps[topic].append(fn)

    def publish(self, topic: str, key: str | None, value: dict) -> None:
        self.counts[topic] += 1
        for q in self.subs.get(topic, []):
            q.append((topic, value))
        for fn in self.taps.get(topic, []):
            fn(value)

    def publish_many(self, outs: Iterable[Out]) -> None:
        for t, k, v in outs:
            self.publish(t, k, v)

    def drain(self, max_rounds: int = 1000) -> None:
        for _ in range(max_rounds):
            busy = False
            for proc, q in self.processors:
                while q:
                    busy = True
                    topic, value = q.popleft()
                    self.publish_many(proc.handle(topic, value))
            if not busy:
                return


# --------------------------------------------------------------------------- kafka
def _kafka_common() -> dict[str, Any]:
    k = config.KAFKA
    conf: dict[str, Any] = {"bootstrap.servers": k["bootstrap"]}
    if k["security_protocol"]:
        conf["security.protocol"] = k["security_protocol"]
    if k["sasl_mechanism"]:
        conf["sasl.mechanism"] = k["sasl_mechanism"]
    if k["username"]:
        conf["sasl.username"] = k["username"]
        conf["sasl.password"] = k["password"] or ""
    return conf


def make_producer():
    from confluent_kafka import Producer

    conf = _kafka_common() | {"linger.ms": 20, "compression.type": "lz4"}
    return Producer(conf)


def make_consumer(group: str, topics: list[str]):
    from confluent_kafka import Consumer

    conf = _kafka_common() | {
        "group.id": group,
        "auto.offset.reset": config.KAFKA["offset_reset"],
        "enable.auto.commit": True,
    }
    c = Consumer(conf)
    c.subscribe([config.topic(t) for t in topics])
    return c


class KafkaPublisher:
    def __init__(self) -> None:
        self.p = make_producer()

    def publish(self, topic: str, key: str | None, value: dict) -> None:
        payload = json.dumps(value, separators=(",", ":")).encode()
        while True:
            try:
                self.p.produce(config.topic(topic), key=key.encode() if key else None, value=payload)
                break
            except BufferError:
                self.p.poll(0.1)
        self.p.poll(0)

    def publish_many(self, outs: Iterable[Out]) -> None:
        for t, k, v in outs:
            self.publish(t, k, v)

    def flush(self) -> None:
        self.p.flush(5)


def run_processor(proc: Processor) -> None:
    """Consume proc.inputs from Kafka forever and publish whatever it returns."""
    full_to_suffix = {config.topic(t): t for t in proc.inputs}
    consumer = make_consumer(config.group(proc.name), proc.inputs)
    pub = KafkaPublisher()
    log.info("%s consuming %s", proc.name, list(full_to_suffix))
    handled, last_log = 0, time.time()
    try:
        while True:
            msg = consumer.poll(0.5)
            if msg is None:
                continue
            if msg.error():
                log.warning("kafka error: %s", msg.error())
                continue
            try:
                value = json.loads(msg.value())
            except (TypeError, ValueError):
                log.warning("skipping non-JSON message on %s", msg.topic())
                continue
            try:
                pub.publish_many(proc.handle(full_to_suffix.get(msg.topic(), msg.topic()), value))
            except Exception:  # keep the stream alive; one bad event must not kill the stage
                log.exception("handler failed on %s", msg.topic())
            handled += 1
            if time.time() - last_log > 30:
                log.info("%s handled %d messages", proc.name, handled)
                last_log = time.time()
    finally:
        pub.flush()
        consumer.close()
