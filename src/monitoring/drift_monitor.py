"""Мониторинг дрифта и деградации модели на базе Evidently AI.

Что проверяется (текущие данные из журнала предсказаний API против эталона):
  * data drift - дрифт признаков (PSI на каждый признак + доля дрифтующих);
  * prediction drift - сдвиг распределения предсказанных вероятностей;
  * concept drift - сдвиг таргета и разрыв калибровки на размеченных данных
    (метки приходят позже через ``POST /feedback``);
  * model performance decay - падение ROC-AUC/F1 относительно эталона.

Результат: HTML-отчёт Evidently и ``drift_summary.json`` с решением "нужно ли
переобучение" - его читает Airflow DAG и экспортёр Prometheus.

    python -m src.monitoring.drift_monitor --predictions logs/ --once
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import f1_score, precision_score, recall_score, roc_auc_score

from src import config
from src.data.make_dataset import clean_categories
from src.features.build_features import add_features
from src.serving.registry import ModelBundle

logger = logging.getLogger(__name__)

NUMERIC_MONITORED = [
    "LIMIT_BAL",
    "AGE",
    *config.PAY_COLUMNS,
    *config.BILL_COLUMNS,
    *config.PAY_AMT_COLUMNS,
    "UTILIZATION_1",
    "UTILIZATION_MEAN",
    "PAY_MEAN",
    "PAYMENT_RATIO",
]
CATEGORICAL_MONITORED = ["SEX", "EDUCATION", "MARRIAGE"]
PROBA = "default_probability"
PREDICTION = "default_prediction"
ACTUAL = "actual_default"


@dataclass
class DriftConfig:
    psi_threshold: float = 0.2  # PSI > 0.2 - значимый сдвиг признака
    drift_share_threshold: float = 0.2  # доля дрифтующих признаков -> data drift
    auc_drop_threshold: float = 0.03  # падение ROC-AUC -> деградация
    calibration_shift_threshold: float = 0.08  # сдвиг разрыва mean(p)-mean(y) к эталону
    min_current_rows: int = 200
    min_labeled_rows: int = 200
    window_rows: int = 5000
    lookback_days: int = 7
    reference_rows: int = 5000
    thresholds: dict = field(default_factory=dict)


# ------------------------------------------------------------------------------
# Загрузка данных
# ------------------------------------------------------------------------------
def _read_jsonl_local(root: Path, kind: str, lookback_days: int) -> list[dict]:
    rows: list[dict] = []
    partitions = sorted((root / kind).glob("date=*"))[-lookback_days:]
    for part in partitions:
        for file in sorted(part.glob("*.jsonl")):
            rows += [
                json.loads(line)
                for line in file.read_text("utf-8").splitlines()
                if line
            ]
    return rows


def _read_jsonl_s3(
    url: str, kind: str, lookback_days: int, endpoint=None
) -> list[dict]:
    import boto3

    bucket, _, prefix = url.removeprefix("s3://").partition("/")
    client = boto3.client("s3", endpoint_url=endpoint)
    prefix = f"{prefix.rstrip('/')}/{kind}/"
    keys = []
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix
    ):
        keys += [o["Key"] for o in page.get("Contents", [])]
    days = sorted({k.split("/date=")[1].split("/")[0] for k in keys if "/date=" in k})
    keep = set(days[-lookback_days:])
    rows: list[dict] = []
    for key in keys:
        if "/date=" in key and key.split("/date=")[1].split("/")[0] in keep:
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read().decode()
            rows += [json.loads(line) for line in body.splitlines() if line]
    return rows


def load_records(source: str, kind: str, lookback_days: int = 7, endpoint=None):
    """Читает JSONL-журнал (локальная папка или ``s3://bucket/prefix``)."""
    if str(source).startswith("s3://"):
        rows = _read_jsonl_s3(str(source), kind, lookback_days, endpoint)
    else:
        rows = _read_jsonl_local(Path(source), kind, lookback_days)
    return pd.DataFrame(rows)


def build_current(predictions: pd.DataFrame, feedback: pd.DataFrame, cfg: DriftConfig):
    """Текущая выборка: последние предсказания + метки, пришедшие по feedback."""
    if predictions.empty:
        return predictions
    cur = predictions.sort_values("ts").tail(cfg.window_rows).reset_index(drop=True)
    if not feedback.empty:
        fb = feedback.sort_values("ts").drop_duplicates("prediction_id", keep="last")
        cur = cur.merge(
            fb[["prediction_id", "actual_default"]].rename(
                columns={"actual_default": ACTUAL}
            ),
            on="prediction_id",
            how="left",
        )
    if ACTUAL not in cur:
        cur[ACTUAL] = np.nan
    return cur


def build_reference(model_dir: Path, train_csv: Path, n_rows: int, seed: int = 42):
    """Эталон: выборка train + предсказания текущей модели (+ истинный таргет)."""
    df = pd.read_csv(train_csv)
    df = df.sample(min(n_rows, len(df)), random_state=seed).reset_index(drop=True)
    bundle = ModelBundle.load(model_dir)
    rows = df[config.RAW_FEATURES].to_dict(orient="records")
    df[PROBA] = bundle.predict_proba(rows)
    df[PREDICTION] = (df[PROBA] >= bundle.threshold).astype(int)
    df[ACTUAL] = df[config.TARGET].astype(float)
    return df


def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Приводит к виду, в котором считаются признаки: очистка + engineered."""
    out = clean_categories(df[config.RAW_FEATURES + [PROBA, PREDICTION, ACTUAL]].copy())
    feats = add_features(out)
    return feats[
        NUMERIC_MONITORED + CATEGORICAL_MONITORED + [PROBA, PREDICTION, ACTUAL]
    ]


# ------------------------------------------------------------------------------
# Расчёт
# ------------------------------------------------------------------------------
def _dataset(df: pd.DataFrame):
    from evidently import DataDefinition, Dataset

    definition = DataDefinition(
        numerical_columns=NUMERIC_MONITORED + [PROBA],
        categorical_columns=CATEGORICAL_MONITORED,
    )
    cols = NUMERIC_MONITORED + CATEGORICAL_MONITORED + [PROBA]
    return Dataset.from_pandas(df[cols], data_definition=definition)


def _classification_dataset(df: pd.DataFrame):
    from evidently import BinaryClassification, DataDefinition, Dataset

    data = df[[ACTUAL, PREDICTION, PROBA]].copy()
    data[ACTUAL] = data[ACTUAL].astype(int)
    definition = DataDefinition(
        classification=[
            BinaryClassification(
                target=ACTUAL,
                prediction_labels=PREDICTION,
                prediction_probas=PROBA,
                pos_label=1,
            )
        ]
    )
    return Dataset.from_pandas(data, data_definition=definition)


def _metric_values(snapshot, kind: str) -> dict:
    out = {}
    for item in snapshot.dict()["metrics"]:
        cfg = item["config"]
        if cfg["type"].endswith(kind):
            out[cfg.get("column", "_")] = item["value"]
    return out


def compute_drift(
    reference: pd.DataFrame, current: pd.DataFrame, cfg: DriftConfig, model_meta: dict
):
    """Возвращает (summary, {name: evidently snapshot})."""
    from evidently import Report
    from evidently.metrics import DriftedColumnsCount, ValueDrift

    summary: dict = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "model_version": model_meta.get("model_version"),
        "n_reference": int(len(reference)),
        "n_current": int(len(current)),
        "n_labeled": 0,
        "status": "ok",
        "thresholds": {
            "psi": cfg.psi_threshold,
            "drift_share": cfg.drift_share_threshold,
            "auc_drop": cfg.auc_drop_threshold,
            "calibration_shift": cfg.calibration_shift_threshold,
        },
    }
    if len(current) < cfg.min_current_rows:
        summary["status"] = "insufficient_data"
        summary["triggers"] = _no_triggers("мало данных для оценки дрифта")
        return summary, None

    ref, cur = _prepare(reference), _prepare(current)
    labeled = cur[cur[ACTUAL].notna()]
    summary["n_labeled"] = int(len(labeled))

    # --- data drift + prediction drift (Evidently) ----------------------------
    monitored = NUMERIC_MONITORED + CATEGORICAL_MONITORED
    metrics = [
        DriftedColumnsCount(
            columns=monitored,
            drift_share=cfg.drift_share_threshold,
            method="psi",
            threshold=cfg.psi_threshold,
        ),
        *[
            ValueDrift(column=c, method="psi", threshold=cfg.psi_threshold)
            for c in monitored + [PROBA]
        ],
    ]
    report = Report(metrics)
    snapshot = report.run(_dataset(cur), _dataset(ref))
    scores = _metric_values(snapshot, "ValueDrift")
    features = {
        c: {"psi": float(scores[c]), "drifted": bool(scores[c] > cfg.psi_threshold)}
        for c in monitored
    }
    n_drifted = sum(f["drifted"] for f in features.values())
    share = n_drifted / len(features)
    summary["data_drift"] = {
        "n_features": len(features),
        "n_drifted": n_drifted,
        "drift_share": share,
        "dataset_drift": share >= cfg.drift_share_threshold,
        "features": features,
    }
    p_psi = float(scores[PROBA])
    summary["prediction_drift"] = {
        "psi": p_psi,
        "drifted": p_psi > cfg.psi_threshold,
    }

    # --- concept drift и деградация качества (нужны метки) --------------------
    perf = None
    target_drift = None
    perf_snapshot = None
    if len(labeled) >= cfg.min_labeled_rows and labeled[ACTUAL].nunique() == 2:
        y, p = labeled[ACTUAL].astype(int), labeled[PROBA]
        thr = float(model_meta.get("threshold", 0.5))
        baseline_auc = float(
            model_meta.get("metrics", {}).get("roc_auc")
            or roc_auc_score(reference[ACTUAL], reference[PROBA])
        )
        auc = float(roc_auc_score(y, p))
        pred = (p >= thr).astype(int)
        # Модель обучена с pos_weight, поэтому средняя вероятность выше доли
        # дефолтов даже в норме. Сравниваем разрыв с эталонным, а не с нулём.
        ref_gap = float(reference[PROBA].mean() - reference[ACTUAL].mean())
        shift = float(abs((p.mean() - y.mean()) - ref_gap))
        perf = {
            "roc_auc": auc,
            "f1": float(f1_score(y, pred, zero_division=0)),
            "precision": float(precision_score(y, pred, zero_division=0)),
            "recall": float(recall_score(y, pred, zero_division=0)),
            "baseline_roc_auc": baseline_auc,
            "auc_drop": baseline_auc - auc,
            "calibration_shift": shift,
            "decayed": (baseline_auc - auc) > cfg.auc_drop_threshold,
        }
        t_snap = Report(
            [ValueDrift(column=ACTUAL, method="psi", threshold=cfg.psi_threshold)]
        )
        t_run = t_snap.run(_target_dataset(labeled), _target_dataset(ref))
        t_psi = float(_metric_values(t_run, "ValueDrift")[ACTUAL])
        target_drift = {"psi": t_psi, "drifted": t_psi > cfg.psi_threshold}
        perf_snapshot = _performance_snapshot(labeled)
    summary["performance"] = perf
    summary["target_drift"] = target_drift

    summary["triggers"] = _decide(summary, cfg)
    return summary, {"drift": snapshot, "performance": perf_snapshot}


def _performance_snapshot(labeled: pd.DataFrame):
    """Отчёт Evidently по качеству классификации на размеченных данных."""
    from evidently import Report
    from evidently.presets import ClassificationPreset

    try:
        return Report([ClassificationPreset()]).run(
            _classification_dataset(labeled), None
        )
    except Exception:  # noqa: BLE001 - отчёт опционален, метрики посчитаны выше
        logger.warning("Не удалось построить отчёт по качеству", exc_info=True)
        return None


def _target_dataset(df: pd.DataFrame):
    from evidently import DataDefinition, Dataset

    return Dataset.from_pandas(
        df[[ACTUAL]].astype(float),
        data_definition=DataDefinition(numerical_columns=[ACTUAL]),
    )


def _no_triggers(reason: str) -> dict:
    return {
        "data_drift": False,
        "prediction_drift": False,
        "concept_drift": False,
        "performance_decay": False,
        "retrain": False,
        "reasons": [reason],
    }


def _decide(summary: dict, cfg: DriftConfig) -> dict:
    reasons = []
    data = summary["data_drift"]["dataset_drift"]
    pred = summary["prediction_drift"]["drifted"]
    perf = summary.get("performance")
    decay = bool(perf and perf["decayed"])
    target_shift = bool((summary.get("target_drift") or {}).get("drifted"))
    calib_shift = bool(
        perf and perf["calibration_shift"] > cfg.calibration_shift_threshold
    )
    # Concept drift - изменилась связь X -> y, хотя входы выглядят как раньше.
    # Если входы или предсказания дрейфуют, падение качества объясняется ими.
    concept = target_shift or (not data and not pred and (decay or calib_shift))

    if data:
        reasons.append(
            f"data drift: {summary['data_drift']['n_drifted']} из "
            f"{summary['data_drift']['n_features']} признаков"
        )
    if pred:
        reasons.append("prediction drift")
    if concept:
        reasons.append("concept drift: связь признаков с таргетом изменилась")
    if decay:
        reasons.append(f"деградация качества: ΔAUC = {perf['auc_drop']:.3f}")
    return {
        "data_drift": bool(data),
        "prediction_drift": bool(pred),
        "concept_drift": bool(concept),
        "performance_decay": decay,
        # Дрифт входов без потери качества тоже повод переобучиться: модель
        # работает вне области, на которой обучалась.
        "retrain": bool(data or decay or concept),
        "reasons": reasons,
    }


# ------------------------------------------------------------------------------
# Запуск
# ------------------------------------------------------------------------------
def run_once(
    predictions_source: str,
    model_dir: Path,
    train_csv: Path,
    out_dir: Path,
    cfg: DriftConfig | None = None,
    endpoint: str | None = None,
) -> dict:
    cfg = cfg or DriftConfig()
    meta = json.loads((model_dir / config.MODEL_META).read_text("utf-8"))
    preds = load_records(predictions_source, "predictions", cfg.lookback_days, endpoint)
    fb = load_records(predictions_source, "feedback", cfg.lookback_days, endpoint)
    current = build_current(preds, fb, cfg)
    reference = build_reference(model_dir, train_csv, cfg.reference_rows)
    summary, snapshot = compute_drift(reference, current, cfg, meta)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "drift_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    for name, snap in (snapshot or {}).items():
        if snap is not None:
            snap.save_html(str(out_dir / f"{name}_report.html"))
    logger.info(
        "drift: status=%s retrain=%s reasons=%s",
        summary["status"],
        summary["triggers"]["retrain"],
        summary["triggers"]["reasons"],
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--predictions", required=True, help="папка или s3://bucket/prefix"
    )
    parser.add_argument("--model-dir", default=config.MODELS_DIR)
    parser.add_argument(
        "--train",
        default=None,
        help="эталонные данные (по умолчанию <model-dir>/reference.csv)",
    )
    parser.add_argument("--out-dir", default=config.REPORTS_DIR / "drift")
    parser.add_argument("--s3-endpoint", default=None)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    reference = args.train or Path(args.model_dir) / "reference.csv"
    summary = run_once(
        args.predictions,
        Path(args.model_dir),
        Path(reference),
        Path(args.out_dir),
        endpoint=args.s3_endpoint,
    )
    print(json.dumps(summary["triggers"], indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
