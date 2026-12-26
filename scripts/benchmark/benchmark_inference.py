"""Бенчмарк инференса: PyTorch vs ONNX (FP32/INT8/pruned) на CPU и GPU.

    python scripts/benchmark/benchmark_inference.py

Что измеряется:
  * задержка (p50/p95/p99) и пропускная способность для батчей 1..1024;
  * масштабирование по числу потоков (1/2/4/8): так эмулируются инстансы
    с разным числом vCPU - потоки процесса ограничиваются настройками
    ONNX Runtime / torch;
  * стоимость препроцессинга (sklearn vs numpy) - в онлайн-запросе (bs=1)
    она сравнима со временем самой модели;
  * GPU (CUDA) - только если доступен в окружении, иначе раздел помечается
    как "не измерялось" (запускайте на GPU-ноде кластера: см. docs/benchmarks.md).
Результаты: reports/benchmark_results.json, benchmark_report.md и графики.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import joblib  # noqa: E402
import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import onnxruntime as ort  # noqa: E402
import torch  # noqa: E402
import yaml  # noqa: E402

from src import config  # noqa: E402
from src.nn import artifacts  # noqa: E402
from src.nn.bench import measure  # noqa: E402
from src.nn.export import file_size_kb, make_session, onnx_predict  # noqa: E402
from src.nn.model import CreditNet  # noqa: E402
from src.nn.train import load_xy  # noqa: E402
from src.serving.preprocess import Preprocessor  # noqa: E402

logger = logging.getLogger("benchmark")


def _torch_fn(model: torch.nn.Module, device: str):
    model = model.to(device).eval()

    @torch.no_grad()
    def run(batch: np.ndarray):
        out = torch.sigmoid(model(torch.from_numpy(batch).to(device)))
        return out.cpu().numpy() if device != "cpu" else out.numpy()

    return run


def benchmark(model_dir: Path, test_path: Path, params: dict) -> dict:
    bench_cfg = params["benchmark"]
    max_threads = os.cpu_count() or 1
    thread_grid = [t for t in bench_cfg["threads"] if t <= max_threads] or [1]
    warmup, repeats = bench_cfg["warmup"], bench_cfg["repeats"]

    pipeline = joblib.load(model_dir / config.PREPROCESSOR_PKL)
    X_df, _ = load_xy(test_path)
    X_all = pipeline.transform(X_df).astype(np.float32)
    torch_model = artifacts.load_torch_model(model_dir)

    onnx_files = {
        "onnx_fp32": config.ONNX_FP32,
        "onnx_int8": config.ONNX_INT8,
        "onnx_pruned": config.ONNX_PRUNED,
        "onnx_pruned_int8": config.ONNX_PRUNED_INT8,
    }
    available = {
        k: model_dir / v for k, v in onnx_files.items() if (model_dir / v).exists()
    }

    rows: list[dict] = []
    for threads in thread_grid:
        torch.set_num_threads(threads)
        sessions = {k: make_session(p, threads=threads) for k, p in available.items()}
        runners = {"torch_fp32": _torch_fn(torch_model, "cpu")} | {
            k: (lambda b, s=s: onnx_predict(s, b)) for k, s in sessions.items()
        }
        for bs in bench_cfg["batch_sizes"]:
            batch = np.ascontiguousarray(X_all[:bs])
            for name, fn in runners.items():
                stats = measure(
                    fn, batch, warmup, repeats if bs <= 256 else repeats // 3
                )
                rows.append(
                    {"device": "cpu", "threads": threads, "variant": name, **stats}
                )
                logger.info(
                    "cpu t=%d bs=%-4d %-17s p50=%.3f ms  %.0f rps",
                    threads,
                    bs,
                    name,
                    stats["p50_ms"],
                    stats["throughput_rps"],
                )

    # ---- GPU (если есть) ------------------------------------------------
    gpu: dict = {"available": False}
    if torch.cuda.is_available():
        gpu = {"available": True, "name": torch.cuda.get_device_name(0)}
        runner = _torch_fn(CreditNet.from_config(torch_model.config()), "cuda")
        runner = _torch_fn(torch_model, "cuda")
        for bs in bench_cfg["batch_sizes"]:
            batch = np.ascontiguousarray(X_all[:bs])
            stats = measure(runner, batch, warmup, repeats)
            rows.append(
                {"device": "cuda", "threads": 0, "variant": "torch_fp32", **stats}
            )
    if "CUDAExecutionProvider" in ort.get_available_providers():
        gpu["available"] = True
        session = make_session(
            model_dir / config.ONNX_FP32,
            providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
        )
        for bs in bench_cfg["batch_sizes"]:
            batch = np.ascontiguousarray(X_all[:bs])
            stats = measure(lambda b: onnx_predict(session, b), batch, warmup, repeats)
            rows.append(
                {"device": "cuda", "threads": 0, "variant": "onnx_fp32", **stats}
            )

    # ---- препроцессинг: sklearn vs numpy ---------------------------------
    numpy_pre = Preprocessor.load(model_dir / config.PREPROCESSING_JSON)
    prep_rows = []
    for bs in (1, 32, 256):
        df = X_df.iloc[:bs]
        raw = df[config.RAW_FEATURES].to_numpy(dtype=np.float64)
        for name, fn, arg in (
            ("sklearn_pipeline", lambda d: pipeline.transform(d), df),
            ("numpy_preprocessor", lambda a: numpy_pre.transform(a), raw),
        ):
            stats = measure(fn, arg, 20, 200)
            prep_rows.append({"variant": name, **stats})

    return {
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor() or platform.machine(),
            "cpu_count": max_threads,
            "python": platform.python_version(),
            "torch": torch.__version__,
            "onnxruntime": ort.__version__,
        },
        "model": {
            "n_features": int(X_all.shape[1]),
            "sizes_kb": {k: round(file_size_kb(p), 2) for k, p in available.items()},
        },
        "gpu": gpu,
        "inference": rows,
        "preprocessing": prep_rows,
    }


# ------------------------------------------------------------------------------
# Отчёт
# ------------------------------------------------------------------------------
def recommend(results: dict, target_p95_ms: float = 20.0) -> dict:
    """Выбирает минимальную конфигурацию CPU, укладывающуюся в SLA по p95 (bs=1)."""
    cpu = [
        r for r in results["inference"] if r["device"] == "cpu" and r["batch_size"] == 1
    ]
    ok = [
        r for r in cpu if r["variant"] == "onnx_fp32" and r["p95_ms"] <= target_p95_ms
    ]
    best_t = min((r["threads"] for r in ok), default=None)
    per_core = {}
    for r in cpu:
        if r["variant"] == "onnx_fp32":
            per_core[r["threads"]] = r["throughput_rps"] / r["threads"]
    return {
        "target_p95_ms": target_p95_ms,
        "min_threads_for_sla": best_t,
        "model_rps_per_thread_bs1": per_core,
    }


def make_plots(results: dict, out: Path) -> list[str]:
    import pandas as pd

    df = pd.DataFrame(results["inference"])
    cpu = df[df["device"] == "cpu"]
    files = []

    t1 = cpu[cpu["threads"] == cpu["threads"].min()]
    fig, ax = plt.subplots(figsize=(7, 4.5))
    for name, g in t1.groupby("variant"):
        g = g.sort_values("batch_size")
        ax.plot(g["batch_size"], g["p50_ms"], marker="o", label=name)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("batch size")
    ax.set_ylabel("latency p50, ms")
    ax.set_title(f"Задержка инференса (CPU, {int(cpu['threads'].min())} thread)")
    ax.grid(alpha=0.3, which="both")
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "benchmark_latency.png", dpi=120)
    plt.close(fig)
    files.append("benchmark_latency.png")

    big = cpu[cpu["batch_size"] == cpu["batch_size"].max()]
    fig, ax = plt.subplots(figsize=(7, 4.5))
    for name, g in big.groupby("variant"):
        g = g.sort_values("threads")
        ax.plot(g["threads"], g["throughput_rps"], marker="o", label=name)
    ax.set_xlabel("threads (vCPU)")
    ax.set_ylabel("throughput, samples/s")
    ax.set_title(f"Масштабирование по vCPU (batch={int(big['batch_size'].max())})")
    ax.grid(alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(out / "benchmark_scaling.png", dpi=120)
    plt.close(fig)
    files.append("benchmark_scaling.png")
    return files


def to_markdown(results: dict, rec: dict, plots: list[str]) -> str:
    m = results["machine"]
    lines = [
        "# Отчёт по бенчмаркам инференса",
        "",
        f"Окружение: `{m['platform']}`, CPU: {m['cpu_count']} логических ядер, "
        f"Python {m['python']}, torch {m['torch']}, onnxruntime {m['onnxruntime']}.",
        f"Размер входа модели: {results['model']['n_features']} признаков.",
        "",
        "## 1. Задержка на CPU (1 поток), мс",
        "",
        "| batch | variant | p50 | p95 | p99 | samples/s |",
        "|---:|---|---:|---:|---:|---:|",
    ]
    t_min = min(r["threads"] for r in results["inference"] if r["device"] == "cpu")
    for r in results["inference"]:
        if r["device"] == "cpu" and r["threads"] == t_min:
            lines.append(
                f"| {r['batch_size']} | {r['variant']} | {r['p50_ms']:.3f} | "
                f"{r['p95_ms']:.3f} | {r['p99_ms']:.3f} | {r['throughput_rps']:,.0f} |"
            )

    lines += [
        "",
        "## 2. Масштабирование по vCPU (batch=1024), samples/s",
        "",
    ]
    big = max(r["batch_size"] for r in results["inference"])
    threads = sorted(
        {r["threads"] for r in results["inference"] if r["device"] == "cpu"}
    )
    lines += [
        "| variant | " + " | ".join(f"{t} vCPU" for t in threads) + " |",
        "|---|" + "---:|" * len(threads),
    ]
    variants = sorted(
        {r["variant"] for r in results["inference"] if r["device"] == "cpu"}
    )
    for v in variants:
        cells = []
        for t in threads:
            match = [
                r
                for r in results["inference"]
                if r["device"] == "cpu"
                and r["variant"] == v
                and r["threads"] == t
                and r["batch_size"] == big
            ]
            cells.append(f"{match[0]['throughput_rps']:,.0f}" if match else "-")
        lines.append(f"| {v} | " + " | ".join(cells) + " |")

    lines += [
        "",
        "## 3. Препроцессинг признаков (мс)",
        "",
        "| batch | variant | p50 | p95 |",
        "|---:|---|---:|---:|",
    ]
    for r in results["preprocessing"]:
        lines.append(
            f"| {r['batch_size']} | {r['variant']} | {r['p50_ms']:.3f} | {r['p95_ms']:.3f} |"
        )

    lines += ["", "## 4. GPU", ""]
    gpu = results["gpu"]
    if gpu["available"]:
        lines.append(f"Измерено на `{gpu.get('name', 'CUDA')}`:")
        lines += ["", "| batch | variant | p50 | samples/s |", "|---:|---|---:|---:|"]
        for r in results["inference"]:
            if r["device"] == "cuda":
                lines.append(
                    f"| {r['batch_size']} | {r['variant']} | {r['p50_ms']:.3f} "
                    f"| {r['throughput_rps']:,.0f} |"
                )
    else:
        lines.append(
            "GPU в окружении запуска не было, поэтому эти числа **не измерялись**. "
            "Скрипт сам добавит CUDA-измерения при запуске на GPU-ноде "
            "(`gpu-standard-v1`, см. `infrastructure/`)."
        )

    lines += [
        "",
        "## 5. Рекомендация по ресурсам",
        "",
        f"* SLA: p95 ≤ {rec['target_p95_ms']} мс для одиночного запроса. "
        f"Минимальное число потоков, достаточное для модели: **{rec['min_threads_for_sla']}**.",
        "* Пропускная способность одного потока для bs=1 (onnx_fp32): "
        + ", ".join(
            f"{t} thr = {v:,.0f} rps/thread"
            for t, v in rec["model_rps_per_thread_bs1"].items()
        )
        + ".",
        "",
        "## Графики",
        "",
    ] + [f"![{p}]({p})" for p in plots]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model-dir", default=config.MODELS_DIR)
    parser.add_argument("--test", default=config.PROCESSED_DIR / "test.csv")
    parser.add_argument("--params", default=config.PARAMS_PATH)
    parser.add_argument("--out-dir", default=config.REPORTS_DIR)
    parser.add_argument("--sla-p95-ms", type=float, default=20.0)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    params = yaml.safe_load(Path(args.params).read_text("utf-8"))
    results = benchmark(Path(args.model_dir), Path(args.test), params)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rec = recommend(results, args.sla_p95_ms)
    results["recommendation"] = rec
    (out / "benchmark_results.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8"
    )
    plots = make_plots(results, out)
    (out / "benchmark_report.md").write_text(
        to_markdown(results, rec, plots), encoding="utf-8"
    )
    print(f"Отчёт: {out / 'benchmark_report.md'}")


if __name__ == "__main__":
    main()
