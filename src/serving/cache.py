"""Кеш предсказаний в Redis (опционально, включается через ``REDIS_URL``).

Ключ - хэш признаков клиента и версии модели, поэтому после выкладки новой
модели старые значения не используются. Недоступный Redis никогда не ломает
запрос: сервис просто считает предсказание заново.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os

logger = logging.getLogger(__name__)


def make_key(row: dict, model_version: str) -> str:
    payload = json.dumps(row, sort_keys=True, default=float)
    digest = hashlib.sha256(payload.encode()).hexdigest()
    return f"pred:{model_version}:{digest}"


class PredictionCache:
    def __init__(self, client, ttl_seconds: int = 3600):
        self.client = client
        self.ttl = ttl_seconds

    def get(self, key: str) -> float | None:
        try:
            value = self.client.get(key)
        except Exception:  # noqa: BLE001
            logger.warning("Redis get failed", exc_info=True)
            return None
        return float(value) if value is not None else None

    def set(self, key: str, probability: float) -> None:
        try:
            self.client.set(key, repr(float(probability)), ex=self.ttl)
        except Exception:  # noqa: BLE001
            logger.warning("Redis set failed", exc_info=True)


def build_cache_from_env() -> PredictionCache | None:
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    import redis

    client = redis.Redis.from_url(url, socket_timeout=0.2, socket_connect_timeout=0.2)
    return PredictionCache(client, int(os.getenv("CACHE_TTL_SECONDS", "3600")))
