"""Измерение задержки и пропускной способности инференса."""

from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np


def measure(
    fn: Callable[[np.ndarray], object],
    batch: np.ndarray,
    warmup: int = 50,
    repeats: int = 300,
) -> dict:
    """Многократно вызывает ``fn(batch)`` и возвращает перцентили задержки."""
    for _ in range(warmup):
        fn(batch)
    times = np.empty(repeats)
    for i in range(repeats):
        start = time.perf_counter()
        fn(batch)
        times[i] = time.perf_counter() - start
    ms = times * 1000.0
    return {
        "batch_size": int(len(batch)),
        "p50_ms": float(np.percentile(ms, 50)),
        "p95_ms": float(np.percentile(ms, 95)),
        "p99_ms": float(np.percentile(ms, 99)),
        "mean_ms": float(ms.mean()),
        "throughput_rps": float(len(batch) / times.mean()),
    }
