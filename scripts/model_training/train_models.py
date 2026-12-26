"""Обучение нейросети для кредитного скоринга.

Что делает:
  1. читает train/test (data/processed), обучает пайплайн признаков на train;
  2. обучает MLP (PyTorch) с early stopping, порог F1 подбирает на валидации;
  3. считает метрики на отложенной тестовой выборке, сравнивает с бустингом;
  4. сохраняет артефакты версии модели в models/trained/ и логирует в MLflow.

    python scripts/model_training/train_models.py --export-onnx

Скрипт используется и DVC-стадией ``train``, и Airflow DAG переобучения
(там он запускается в отдельном pod, а путь к MLflow/DVC берётся из env).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import joblib  # noqa: E402
import numpy as np  # noqa: E402
import yaml  # noqa: E402
from sklearn.ensemble import HistGradientBoostingClassifier  # noqa: E402

from src import config  # noqa: E402
from src.models.metrics import compute_metrics, find_best_threshold  # noqa: E402
from src.nn import artifacts  # noqa: E402
from src.nn.model import count_parameters  # noqa: E402
from src.nn.train import (  # noqa: E402
    TrainConfig,
    fit_transform_features,
    load_xy,
    predict_proba,
    train_network,
)
from src.serving.preprocess import Preprocessor  # noqa: E402

logger = logging.getLogger("train_models")


def train(
    train_path: Path,
    test_path: Path,
    params_path: Path,
    out_dir: Path,
    metrics_out: Path | None = None,
    use_mlflow: bool = True,
) -> dict:
    cfg_all = yaml.safe_load(params_path.read_text(encoding="utf-8"))["train"]
    cfg = TrainConfig.from_dict(cfg_all)
    out_dir.mkdir(parents=True, exist_ok=True)

    X_train_df, y_train = load_xy(train_path)
    X_test_df, y_test = load_xy(test_path)
    feature_pipeline, X_train, X_test = fit_transform_features(X_train_df, X_test_df)
    logger.info(
        "train=%s test=%s features=%d", X_train.shape, X_test.shape, X_train.shape[1]
    )

    started = time.time()
    result, (X_val, y_val) = train_network(X_train, y_train, cfg)
    fit_time = time.time() - started
    model = result.model
    threshold = find_best_threshold(y_val, predict_proba(model, X_val))

    proba_test = predict_proba(model, X_test)
    metrics = compute_metrics(y_test, proba_test, threshold)
    metrics.update(
        {
            "val_roc_auc": result.best_val_auc,
            "best_epoch": result.best_epoch,
            "fit_time_s": round(fit_time, 2),
            "n_parameters": count_parameters(model),
        }
    )

    baseline = None
    if cfg_all.get("baseline", True):
        gb = HistGradientBoostingClassifier(random_state=cfg.random_state)
        gb.fit(X_train, y_train)
        gb_proba = gb.predict_proba(X_test)[:, 1]
        gb_thr = find_best_threshold(y_train, gb.predict_proba(X_train)[:, 1])
        baseline = compute_metrics(y_test, gb_proba, gb_thr)
        logger.info("baseline HistGB test ROC-AUC=%.4f", baseline["roc_auc"])

    # --- артефакты -------------------------------------------------------
    # Эталонная выборка для мониторинга дрифта (едет вместе с версией модели)
    reference = X_train_df.assign(**{config.TARGET: y_train.astype(int)}).sample(
        min(5000, len(X_train_df)), random_state=cfg.random_state
    )
    reference.to_csv(out_dir / "reference.csv", index=False)

    weights = artifacts.save_torch_model(model, out_dir)
    joblib.dump(feature_pipeline, out_dir / config.PREPROCESSOR_PKL)
    Preprocessor.from_pipeline(feature_pipeline).save(
        out_dir / config.PREPROCESSING_JSON
    )

    version = os.getenv("MODEL_VERSION") or artifacts.make_version(weights)
    meta = {
        "model_version": version,
        "framework": "pytorch",
        "architecture": model.config(),
        "n_features": int(X_train.shape[1]),
        "raw_features": config.RAW_FEATURES,
        "threshold": float(threshold),
        "metrics": {k: float(v) for k, v in metrics.items()},
        "baseline_metrics": baseline,
        "train_rows": int(len(X_train)),
        "test_rows": int(len(X_test)),
        "history": result.history,
    }
    (out_dir / config.MODEL_META).write_text(
        json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    if metrics_out is not None:
        summary = {
            "roc_auc": round(metrics["roc_auc"], 6),
            "precision": round(metrics["precision"], 6),
            "recall": round(metrics["recall"], 6),
            "f1": round(metrics["f1"], 6),
            "accuracy": round(metrics["accuracy"], 6),
            "threshold": round(threshold, 6),
            "val_roc_auc": round(result.best_val_auc, 6),
            "model_version": version,
        }
        if baseline:
            summary["baseline_roc_auc"] = round(baseline["roc_auc"], 6)
        metrics_out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    if use_mlflow and cfg_all.get("mlflow"):
        _log_mlflow(cfg_all, meta, out_dir)

    logger.info(
        "Готово: версия %s, ROC-AUC(test)=%.4f, F1=%.4f",
        version,
        metrics["roc_auc"],
        metrics["f1"],
    )
    return meta


def _log_mlflow(cfg_all: dict, meta: dict, out_dir: Path) -> None:
    """Логирует запуск в MLflow. Недоступный сервер не должен ломать обучение."""
    try:
        import mlflow

        ml = cfg_all["mlflow"]
        mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", ml["tracking_uri"]))
        mlflow.set_experiment(ml["experiment_name"])
        with mlflow.start_run(run_name=meta["model_version"]):
            mlflow.log_params(
                {f"arch.{k}": v for k, v in meta["architecture"].items()}
                | {k: cfg_all[k] for k in ("lr", "batch_size", "weight_decay")}
            )
            mlflow.log_metrics(
                {
                    f"test_{k}": v
                    for k, v in meta["metrics"].items()
                    if isinstance(v, (int, float))
                }
            )
            mlflow.set_tag("model_version", meta["model_version"])
            for name in (config.MODEL_META, config.PREPROCESSING_JSON):
                mlflow.log_artifact(str(out_dir / name))
    except Exception as exc:  # noqa: BLE001
        logger.warning("MLflow недоступен, логирование пропущено: %s", exc)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--train", default=config.PROCESSED_DIR / "train.csv")
    parser.add_argument("--test", default=config.PROCESSED_DIR / "test.csv")
    parser.add_argument("--params", default=config.PARAMS_PATH)
    parser.add_argument("--out-dir", default=config.MODELS_DIR)
    parser.add_argument("--metrics-out", default=config.PROJECT_ROOT / "metrics.json")
    parser.add_argument("--no-mlflow", action="store_true")
    parser.add_argument(
        "--export-onnx", action="store_true", help="сразу сконвертировать в ONNX"
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    out_dir = Path(args.out_dir)
    train(
        Path(args.train),
        Path(args.test),
        Path(args.params),
        out_dir,
        Path(args.metrics_out) if args.metrics_out else None,
        use_mlflow=not args.no_mlflow,
    )
    if args.export_onnx:
        from scripts.model_training.onnx_conversion import convert

        convert(out_dir)
    np.seterr(all="warn")


if __name__ == "__main__":
    main()
