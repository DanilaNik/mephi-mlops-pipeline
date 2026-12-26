"""Оптимизация модели: INT8-квантизация и структурный pruning.

    python scripts/model_training/optimize_model.py

Варианты (все на CPU, одно и то же тестовое множество):
  * ``fp32``          - ONNX FP32 (точка отсчёта);
  * ``int8``          - квантизация весов/активаций в INT8 (dynamic или static);
  * ``pruned``        - из каждого скрытого слоя удаляется доля нейронов,
                        сеть дообучается (fine-tuning), экспорт в ONNX;
  * ``pruned_int8``   - pruning + квантизация.
Для каждого варианта считаются размер файла, число параметров, ROC-AUC/F1
и задержка. Результат: reports/optimization_report.json и .md.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import joblib  # noqa: E402
import numpy as np  # noqa: E402
import onnx  # noqa: E402
import yaml  # noqa: E402
from sklearn.model_selection import train_test_split  # noqa: E402

from src import config  # noqa: E402
from src.models.metrics import compute_metrics  # noqa: E402
from src.nn import artifacts  # noqa: E402
from src.nn.bench import measure  # noqa: E402
from src.nn.export import (  # noqa: E402
    export_onnx,
    file_size_kb,
    make_session,
    onnx_predict,
    quantize_dynamic_int8,
    quantize_static_int8,
)
from src.nn.model import prune_hidden_units  # noqa: E402
from src.nn.train import TrainConfig, fit, load_xy  # noqa: E402

logger = logging.getLogger("optimize_model")


def _count_onnx_params(path: Path) -> int:
    graph = onnx.load(str(path)).graph
    total = 0
    for init in graph.initializer:
        total += int(np.prod(init.dims)) if init.dims else 1
    return total


def _evaluate(path: Path, X: np.ndarray, y: np.ndarray, threshold: float, rep: dict):
    session = make_session(path, threads=1)
    proba = onnx_predict(session, X)
    m = compute_metrics(y, proba, threshold)
    one = X[:1]
    single = measure(lambda b: onnx_predict(session, b), one, 100, 500)
    batch = measure(lambda b: onnx_predict(session, b), X[:1024], 10, 50)
    return {
        "size_kb": round(file_size_kb(path), 2),
        "n_parameters": _count_onnx_params(path),
        "roc_auc": m["roc_auc"],
        "f1": m["f1"],
        "precision": m["precision"],
        "recall": m["recall"],
        "latency_p50_ms_bs1": single["p50_ms"],
        "latency_p95_ms_bs1": single["p95_ms"],
        "throughput_rps_bs1024": batch["throughput_rps"],
        **rep,
    }


def optimize(model_dir: Path, train_path: Path, test_path: Path, params_path: Path):
    cfg_all = yaml.safe_load(params_path.read_text("utf-8"))
    opt = cfg_all["optimize"]
    train_cfg = TrainConfig.from_dict(cfg_all["train"])

    meta = artifacts.load_meta(model_dir)
    threshold = float(meta["threshold"])
    pipeline = joblib.load(model_dir / config.PREPROCESSOR_PKL)
    X_train_df, y_train = load_xy(train_path)
    X_test_df, y_test = load_xy(test_path)
    X_train = pipeline.transform(X_train_df).astype(np.float32)
    X_test = pipeline.transform(X_test_df).astype(np.float32)
    model = artifacts.load_torch_model(model_dir)

    fp32 = model_dir / config.ONNX_FP32
    if not fp32.exists():
        export_onnx(model, fp32)

    report: dict[str, dict] = {"fp32": _evaluate(fp32, X_test, y_test, threshold, {})}

    # --- 1. квантизация ----------------------------------------------------
    int8 = model_dir / config.ONNX_INT8
    if opt["quantization"] == "static":
        quantize_static_int8(fp32, int8, X_train)
    else:
        quantize_dynamic_int8(fp32, int8)
    report["int8"] = _evaluate(
        int8, X_test, y_test, threshold, {"method": f"{opt['quantization']} INT8"}
    )

    # --- 2. pruning + fine-tuning -----------------------------------------
    pruned = prune_hidden_units(model, opt["prune_ratio"])
    X_fit, X_val, y_fit, y_val = train_test_split(
        X_train,
        y_train,
        test_size=train_cfg.val_size,
        random_state=train_cfg.random_state,
        stratify=y_train,
    )
    fit(
        pruned,
        X_fit,
        y_fit,
        X_val,
        y_val,
        train_cfg,
        max_epochs=opt["finetune_epochs"],
        lr=opt["finetune_lr"],
    )
    artifacts_path = model_dir / "model_pruned.pt"
    import torch

    torch.save(
        {"config": pruned.config(), "state_dict": pruned.state_dict()}, artifacts_path
    )
    pruned_onnx = model_dir / config.ONNX_PRUNED
    export_onnx(pruned, pruned_onnx)
    report["pruned"] = _evaluate(
        pruned_onnx,
        X_test,
        y_test,
        threshold,
        {
            "method": f"structured pruning {opt['prune_ratio']:.0%} + fine-tune",
            "hidden_sizes": list(pruned.hidden_sizes),
        },
    )
    pruned_int8 = model_dir / config.ONNX_PRUNED_INT8
    quantize_dynamic_int8(pruned_onnx, pruned_int8)
    report["pruned_int8"] = _evaluate(
        pruned_int8, X_test, y_test, threshold, {"method": "pruning + INT8"}
    )

    base = report["fp32"]
    for name, row in report.items():
        row["size_ratio_vs_fp32"] = row["size_kb"] / base["size_kb"]
        row["speedup_bs1_vs_fp32"] = (
            base["latency_p50_ms_bs1"] / row["latency_p50_ms_bs1"]
        )
        row["auc_delta_vs_fp32"] = row["roc_auc"] - base["roc_auc"]
        row["acceptable"] = (-row["auc_delta_vs_fp32"]) <= opt["max_auc_drop"]
        if name == "fp32":
            row["acceptable"] = True

    # Рекомендованный вариант: самый быстрый из допустимых по качеству
    allowed = {k: v for k, v in report.items() if v["acceptable"]}
    best = min(allowed, key=lambda k: allowed[k]["latency_p50_ms_bs1"])
    artifacts.update_meta(
        model_dir,
        optimization={
            "recommended_variant": best,
            "variants": {k: round(v["size_kb"], 2) for k, v in report.items()},
        },
    )
    return report, best


def to_markdown(report: dict, best: str, max_drop: float) -> str:
    lines = [
        "# Оптимизация модели: до / после",
        "",
        f"Допустимая потеря ROC-AUC: {max_drop}. Рекомендуемый вариант: **{best}**.",
        "",
        "| Вариант | Размер, КБ | Параметры | ROC-AUC | ΔAUC | F1 | p50 bs=1, мс | "
        "Ускорение | RPS bs=1024 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, r in report.items():
        lines.append(
            f"| {name} | {r['size_kb']:.1f} | {r['n_parameters']:,} | "
            f"{r['roc_auc']:.4f} | {r['auc_delta_vs_fp32']:+.4f} | {r['f1']:.4f} | "
            f"{r['latency_p50_ms_bs1']:.3f} | x{r['speedup_bs1_vs_fp32']:.2f} | "
            f"{r['throughput_rps_bs1024']:,.0f} |"
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model-dir", default=config.MODELS_DIR)
    parser.add_argument("--train", default=config.PROCESSED_DIR / "train.csv")
    parser.add_argument("--test", default=config.PROCESSED_DIR / "test.csv")
    parser.add_argument("--params", default=config.PARAMS_PATH)
    parser.add_argument("--reports-dir", default=config.REPORTS_DIR)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    report, best = optimize(
        Path(args.model_dir), Path(args.train), Path(args.test), Path(args.params)
    )
    max_drop = yaml.safe_load(Path(args.params).read_text("utf-8"))["optimize"][
        "max_auc_drop"
    ]
    out = Path(args.reports_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "optimization_report.json").write_text(
        json.dumps({"recommended": best, "variants": report}, indent=2),
        encoding="utf-8",
    )
    markdown = to_markdown(report, best, max_drop)
    (out / "optimization_report.md").write_text(markdown, encoding="utf-8")
    print(markdown)


if __name__ == "__main__":
    main()
