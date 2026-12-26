"""Журнал предсказаний и обратной связи (для мониторинга дрифта).

API складывает каждое предсказание (признаки + вероятность + версия модели)
в буфер; буфер периодически сбрасывается в JSONL-файлы:
  * локально (``PREDICTION_LOG_DIR``) - для разработки и тестов;
  * в Object Storage (``PREDICTION_LOG_S3_BUCKET``) - в кластере.
Позже приходят реальные метки (``POST /feedback``): это нужно для concept drift
и оценки деградации качества модели. Эти данные читает ``src.monitoring``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

logger = logging.getLogger(__name__)


class Sink(Protocol):
    def write(self, kind: str, lines: list[str]) -> None: ...


class LocalSink:
    def __init__(self, root: str | Path):
        self.root = Path(root)

    def write(self, kind: str, lines: list[str]) -> None:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        directory = self.root / kind / f"date={day}"
        directory.mkdir(parents=True, exist_ok=True)
        name = f"{os.uname().nodename}-{uuid.uuid4().hex[:8]}.jsonl"
        (directory / name).write_text("\n".join(lines) + "\n", encoding="utf-8")


class S3Sink:
    """Object Storage (S3-совместимое, в т.ч. Yandex Object Storage)."""

    def __init__(
        self, bucket: str, prefix: str = "monitoring", endpoint: str | None = None
    ):
        import boto3

        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.client = boto3.client("s3", endpoint_url=endpoint)

    def write(self, kind: str, lines: list[str]) -> None:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        key = f"{self.prefix}/{kind}/date={day}/{os.uname().nodename}-{uuid.uuid4().hex[:8]}.jsonl"
        self.client.put_object(
            Bucket=self.bucket, Key=key, Body=("\n".join(lines) + "\n").encode()
        )


class PredictionLogger:
    """Потокобезопасный буфер с фоновым сбросом."""

    def __init__(
        self,
        sink: Sink | None,
        flush_size: int = 100,
        flush_interval: float = 15.0,
    ):
        self.sink = sink
        self.flush_size = flush_size
        self.flush_interval = flush_interval
        self._buffers: dict[str, list[str]] = {"predictions": [], "feedback": []}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        if sink is not None:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    @property
    def enabled(self) -> bool:
        return self.sink is not None

    def log_prediction(self, record: dict) -> None:
        self._append("predictions", record)

    def log_feedback(self, record: dict) -> None:
        self._append("feedback", record)

    def _append(self, kind: str, record: dict) -> None:
        if self.sink is None:
            return
        record = {"ts": time.time(), **record}
        with self._lock:
            self._buffers[kind].append(json.dumps(record, ensure_ascii=False))
            full = len(self._buffers[kind]) >= self.flush_size
        if full:
            self.flush(kind)

    def flush(self, kind: str | None = None) -> None:
        if self.sink is None:
            return
        for k in [kind] if kind else list(self._buffers):
            with self._lock:
                lines, self._buffers[k] = self._buffers[k], []
            if not lines:
                continue
            try:
                self.sink.write(k, lines)
            except Exception:  # noqa: BLE001 - логирование не должно ронять API
                logger.exception("Не удалось сбросить журнал %s", k)

    def _loop(self) -> None:
        while not self._stop.wait(self.flush_interval):
            self.flush()

    def close(self) -> None:
        self._stop.set()
        self.flush()


def build_logger_from_env() -> PredictionLogger:
    bucket = os.getenv("PREDICTION_LOG_S3_BUCKET")
    local = os.getenv("PREDICTION_LOG_DIR")
    flush_size = int(os.getenv("PREDICTION_LOG_FLUSH_SIZE", "100"))
    if bucket:
        sink: Sink | None = S3Sink(
            bucket,
            os.getenv("PREDICTION_LOG_S3_PREFIX", "monitoring"),
            os.getenv("S3_ENDPOINT_URL"),
        )
    elif local:
        sink = LocalSink(local)
    else:
        sink = None
    return PredictionLogger(sink, flush_size=flush_size)
