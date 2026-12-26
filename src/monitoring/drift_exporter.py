"""Экспортёр метрик дрифта для Prometheus.

Периодически запускает ``drift_monitor.run_once`` и публикует результат
на ``:9108/metrics``. Grafana строит по этим метрикам дашборд дрифта,
Alertmanager срабатывает при data/concept drift и деградации качества.
HTML-отчёты Evidently и ``drift_summary.json`` загружаются в Object Storage.

    python -m src.monitoring.drift_exporter --predictions s3://bucket/monitoring
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from pathlib import Path

from prometheus_client import CollectorRegistry, Gauge, start_http_server

from src import config
from src.monitoring.drift_monitor import run_once

logger = logging.getLogger("drift_exporter")

REGISTRY = CollectorRegistry()
LAST_RUN = Gauge(
    "drift_last_run_timestamp_seconds", "Время последнего расчёта", registry=REGISTRY
)
RUN_OK = Gauge(
    "drift_last_run_success", "1, если последний расчёт успешен", registry=REGISTRY
)
CURRENT_ROWS = Gauge("drift_current_rows", "Строк в текущем окне", registry=REGISTRY)
LABELED_ROWS = Gauge(
    "drift_labeled_rows", "Строк с реальными метками", registry=REGISTRY
)
DRIFT_SHARE = Gauge(
    "drift_share_of_drifted_features", "Доля признаков с дрифтом", registry=REGISTRY
)
DATASET_DRIFT = Gauge(
    "drift_dataset_detected", "1, если обнаружен data drift", registry=REGISTRY
)
FEATURE_PSI = Gauge(
    "drift_feature_psi",
    "PSI признака относительно эталона",
    ["feature"],
    registry=REGISTRY,
)
PREDICTION_PSI = Gauge(
    "drift_prediction_psi", "PSI распределения вероятностей", registry=REGISTRY
)
TARGET_PSI = Gauge("drift_target_psi", "PSI таргета (concept drift)", registry=REGISTRY)
CONCEPT_DRIFT = Gauge(
    "drift_concept_detected", "1, если обнаружен concept drift", registry=REGISTRY
)
MODEL_AUC = Gauge(
    "model_roc_auc_current", "ROC-AUC на размеченных данных", registry=REGISTRY
)
MODEL_AUC_BASE = Gauge("model_roc_auc_baseline", "Эталонный ROC-AUC", registry=REGISTRY)
MODEL_AUC_DROP = Gauge(
    "model_roc_auc_drop", "Падение ROC-AUC относительно эталона", registry=REGISTRY
)
MODEL_F1 = Gauge("model_f1_current", "F1 на размеченных данных", registry=REGISTRY)
CALIBRATION_SHIFT = Gauge(
    "model_calibration_shift", "Сдвиг калибровки к эталону", registry=REGISTRY
)
RETRAIN = Gauge(
    "drift_retrain_recommended", "1, если рекомендуется переобучение", registry=REGISTRY
)


def update_metrics(summary: dict) -> None:
    """Переносит ``drift_summary`` в gauge-метрики."""
    LAST_RUN.set(time.time())
    RUN_OK.set(1)
    CURRENT_ROWS.set(summary["n_current"])
    LABELED_ROWS.set(summary["n_labeled"])
    if summary["status"] != "ok":
        RETRAIN.set(0)
        return
    data = summary["data_drift"]
    DRIFT_SHARE.set(data["drift_share"])
    DATASET_DRIFT.set(int(data["dataset_drift"]))
    for name, f in data["features"].items():
        FEATURE_PSI.labels(name).set(f["psi"])
    PREDICTION_PSI.set(summary["prediction_drift"]["psi"])
    if summary.get("target_drift"):
        TARGET_PSI.set(summary["target_drift"]["psi"])
    perf = summary.get("performance")
    if perf:
        MODEL_AUC.set(perf["roc_auc"])
        MODEL_AUC_BASE.set(perf["baseline_roc_auc"])
        MODEL_AUC_DROP.set(perf["auc_drop"])
        MODEL_F1.set(perf["f1"])
        CALIBRATION_SHIFT.set(perf["calibration_shift"])
    CONCEPT_DRIFT.set(int(summary["triggers"]["concept_drift"]))
    RETRAIN.set(int(summary["triggers"]["retrain"]))


def upload_reports(out_dir: Path, destination: str, endpoint: str | None) -> None:
    import boto3

    bucket, _, prefix = destination.removeprefix("s3://").partition("/")
    client = boto3.client("s3", endpoint_url=endpoint)
    for file in out_dir.glob("*"):
        if file.suffix in {".json", ".html"}:
            client.upload_file(
                str(file), bucket, f"{prefix.rstrip('/')}/drift/{file.name}"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--predictions", default=os.getenv("PREDICTIONS_SOURCE"), required=False
    )
    parser.add_argument(
        "--model-dir", default=os.getenv("MODEL_DIR", str(config.MODELS_DIR))
    )
    parser.add_argument("--train", default=os.getenv("REFERENCE_CSV"))
    parser.add_argument("--out-dir", default=os.getenv("DRIFT_OUT_DIR", "/tmp/drift"))
    parser.add_argument(
        "--interval", type=int, default=int(os.getenv("DRIFT_INTERVAL_SECONDS", "900"))
    )
    parser.add_argument(
        "--port", type=int, default=int(os.getenv("METRICS_PORT", "9108"))
    )
    parser.add_argument("--s3-endpoint", default=os.getenv("S3_ENDPOINT_URL"))
    parser.add_argument("--upload-to", default=os.getenv("DRIFT_REPORTS_DEST"))
    args = parser.parse_args()
    if not args.predictions:
        parser.error("нужен --predictions или PREDICTIONS_SOURCE")

    reference = args.train or str(Path(args.model_dir) / "reference.csv")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    start_http_server(args.port, registry=REGISTRY)
    logger.info("metrics on :%d, interval %ds", args.port, args.interval)
    while True:
        try:
            summary = run_once(
                args.predictions,
                Path(args.model_dir),
                Path(reference),
                Path(args.out_dir),
                endpoint=args.s3_endpoint,
            )
            update_metrics(summary)
            if args.upload_to:
                upload_reports(Path(args.out_dir), args.upload_to, args.s3_endpoint)
        except Exception:  # noqa: BLE001
            RUN_OK.set(0)
            logger.exception("drift calculation failed")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
