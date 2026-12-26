"""Нагрузочное тестирование HTTP API (end-to-end: сеть + FastAPI + препроцессинг + ONNX).

Два режима:
  * против готового сервиса (локального, в Kubernetes, на CPU/GPU-ноде):
        python scripts/benchmark/load_test.py --url https://scoring.example.com/api \
            --label "cpu-2vcpu" --concurrency 1 8 32 --duration 20
  * с автозапуском uvicorn с разным числом воркеров (подбор конфигурации пода):
        python scripts/benchmark/load_test.py --spawn --workers 1 2 4 --concurrency 1 8 32

Результат: reports/load_test.json и reports/load_test.md. Цифры зависят от машины,
на которой запущен тест, - в отчёте они помечены ``--label``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import time
from urllib.parse import urlparse
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src import config  # noqa: E402


def build_payloads(test_csv: Path, n: int = 500, seed: int = 0) -> list[dict]:
    df = pd.read_csv(test_csv).sample(n, random_state=seed)
    payloads = []
    for _, row in df[config.RAW_FEATURES].iterrows():
        payloads.append(
            {
                k: (float(v) if k.startswith(("LIMIT", "BILL", "PAY_AMT")) else int(v))
                for k, v in row.items()
            }
        )
    return payloads


async def _worker(
    host: str,
    port: int,
    ssl: bool,
    path: str,
    bodies: list[bytes],
    offset: int,
    step: int,
    stop_at: float,
    latencies: list[float],
    errors: list[int],
) -> None:
    """Один клиент: keep-alive соединение и последовательные POST-запросы.

    Используется минимальный HTTP/1.1-клиент на asyncio: httpx сам упирается в CPU
    при 30+ соединениях и занижает пропускную способность сервера в 4-5 раз.
    """
    reader, writer = await asyncio.open_connection(host, port, ssl=ssl or None)
    i = offset
    while time.perf_counter() < stop_at:
        body = bodies[i % len(bodies)]
        request = (
            f"POST {path} HTTP/1.1\r\nHost: {host}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode() + body
        started = time.perf_counter()
        try:
            writer.write(request)
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.split(b"\r\n")
            status = int(lines[0].split()[1])
            length = next(
                int(h.split(b":")[1])
                for h in lines
                if h.lower().startswith(b"content-length")
            )
            await reader.readexactly(length)
        except (OSError, asyncio.IncompleteReadError, StopIteration, ValueError):
            errors[0] += 1
            writer.close()
            reader, writer = await asyncio.open_connection(host, port, ssl=ssl or None)
            continue
        if status != 200:
            errors[0] += 1
        else:
            latencies.append(time.perf_counter() - started)
        i += step
    writer.close()


async def run_level(
    url: str, payloads: list[dict], concurrency: int, duration: float
) -> dict:
    parsed = urlparse(url)
    ssl = parsed.scheme == "https"
    port = parsed.port or (443 if ssl else 80)
    path = parsed.path.rstrip("/") + "/predict"
    bodies = [json.dumps(p).encode() for p in payloads]
    latencies: list[float] = []
    errors = [0]

    # прогрев модели и соединений
    warmup = time.perf_counter() + 1.0
    await asyncio.gather(
        *(
            _worker(
                parsed.hostname,
                port,
                ssl,
                path,
                bodies,
                k,
                concurrency,
                warmup,
                [],
                [0],
            )
            for k in range(min(concurrency, 4))
        )
    )
    started = time.perf_counter()
    stop_at = started + duration
    await asyncio.gather(
        *(
            _worker(
                parsed.hostname,
                port,
                ssl,
                path,
                bodies,
                k,
                concurrency,
                stop_at,
                latencies,
                errors,
            )
            for k in range(concurrency)
        )
    )
    elapsed = time.perf_counter() - started

    arr = np.array(latencies) * 1000 if latencies else np.array([float("nan")])
    return {
        "concurrency": concurrency,
        "requests": len(latencies),
        "errors": errors[0],
        "rps": round(len(latencies) / elapsed, 1),
        "p50_ms": round(float(np.percentile(arr, 50)), 2),
        "p95_ms": round(float(np.percentile(arr, 95)), 2),
        "p99_ms": round(float(np.percentile(arr, 99)), 2),
        "mean_ms": round(float(arr.mean()), 2),
        "duration_s": round(elapsed, 1),
    }


def sweep(url: str, label: str, payloads, levels, duration) -> dict:
    results = []
    for level in levels:
        result = asyncio.run(run_level(url, payloads, level, duration))
        print(
            f"[{label}] c={level:<3} rps={result['rps']:<8} p50={result['p50_ms']}ms "
            f"p95={result['p95_ms']}ms p99={result['p99_ms']}ms errors={result['errors']}",
            flush=True,
        )
        results.append(result)
    return {"label": label, "url": url, "levels": results}


def wait_ready(url: str, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{url}/ready", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise RuntimeError("API не поднялся за отведённое время")


def spawn_and_sweep(
    workers: int, port: int, onnx_file: str, payloads, levels, duration
):
    env = {
        **os.environ,
        "MODEL_DIR": str(config.MODELS_DIR),
        "ONNX_FILE": onnx_file,
        "ORT_THREADS": "1",
        "LOG_LEVEL": "WARNING",
    }
    env.pop("PREDICTION_LOG_DIR", None)
    env.pop("PREDICTION_LOG_S3_BUCKET", None)
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "src.api.app:app",
            "--host", "127.0.0.1", "--port", str(port),
            "--workers", str(workers), "--no-access-log", "--log-level", "warning",
        ],  # fmt: skip
        cwd=config.PROJECT_ROOT,
        env=env,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        wait_ready(url)
        return sweep(
            url, f"uvicorn workers={workers} {onnx_file}", payloads, levels, duration
        )
    finally:
        proc.terminate()
        proc.wait(timeout=15)


def render_markdown(report: dict) -> str:
    env = report["environment"]
    lines = [
        "# Нагрузочное тестирование API",
        "",
        f"Окружение теста: {env['machine']}, {env['cpu_count']} логических CPU, "
        f"Python {env['python']}. Клиент и сервер работают на одной машине, поэтому "
        "абсолютные цифры занижены относительно выделенного сервера; "
        "сравнивать нужно конфигурации между собой.",
        "",
    ]
    for run in report["runs"]:
        lines += [
            f"## {run['label']}",
            "",
            "| Параллельных клиентов | RPS | p50, мс | p95, мс | p99, мс | Ошибок |",
            "|---:|---:|---:|---:|---:|---:|",
        ]
        for r in run["levels"]:
            lines.append(
                f"| {r['concurrency']} | {r['rps']} | {r['p50_ms']} | {r['p95_ms']} | "
                f"{r['p99_ms']} | {r['errors']} |"
            )
        lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--url", default=None, help="базовый URL уже запущенного API")
    parser.add_argument("--label", default="remote")
    parser.add_argument(
        "--spawn", action="store_true", help="запускать uvicorn локально"
    )
    parser.add_argument("--workers", type=int, nargs="+", default=[1])
    parser.add_argument("--onnx", nargs="+", default=["model.onnx"])
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 8, 32])
    parser.add_argument("--duration", type=float, default=10.0)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--test", default=config.PROCESSED_DIR / "test.csv")
    parser.add_argument("--out-dir", default=config.REPORTS_DIR)
    args = parser.parse_args()
    if not args.url and not args.spawn:
        parser.error("укажите --url или --spawn")

    payloads = build_payloads(Path(args.test))
    runs = []
    if args.spawn:
        for onnx_file in args.onnx:
            for workers in args.workers:
                runs.append(
                    spawn_and_sweep(
                        workers,
                        args.port,
                        onnx_file,
                        payloads,
                        args.concurrency,
                        args.duration,
                    )
                )
    else:
        runs.append(
            sweep(
                args.url.rstrip("/"),
                args.label,
                payloads,
                args.concurrency,
                args.duration,
            )
        )

    report = {
        "environment": {
            "machine": f"{platform.system()} {platform.machine()}",
            "cpu_count": os.cpu_count(),
            "python": platform.python_version(),
        },
        "runs": runs,
    }
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "load_test.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (out / "load_test.md").write_text(render_markdown(report) + "\n", encoding="utf-8")
    print(f"отчёт: {out / 'load_test.md'}")


if __name__ == "__main__":
    main()
