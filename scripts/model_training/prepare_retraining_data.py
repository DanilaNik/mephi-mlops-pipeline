"""Собирает обучающие выборки для переобучения.

Берёт исходную выборку (train.csv/test.csv из DVC-стадии prepare) и добавляет к
ней размеченные объекты из журнала предсказаний (предсказание + feedback):

  train.csv        = исходный train + 75% новых размеченных объектов
  test.csv         = исходный test (без изменений: проверка отсутствия регресса)
  test_recent.csv  = оставшиеся 25% новых объектов (проверка на актуальном распределении)

Новые объекты делятся по времени (старые - в train, свежие - в test_recent), поэтому
оценка честно моделирует ситуацию "модель обучена вчера, применяется завтра".

    python scripts/model_training/prepare_retraining_data.py \
        --predictions s3://bucket/monitoring --out-dir data/retrain
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src import config  # noqa: E402
from src.data.make_dataset import clean_categories  # noqa: E402
from src.monitoring.drift_monitor import (  # noqa: E402
    ACTUAL,
    DriftConfig,
    build_current,
    load_records,
)

logger = logging.getLogger("prepare_retraining_data")


def labeled_from_logs(
    source: str, lookback_days: int, endpoint: str | None = None
) -> pd.DataFrame:
    """Размеченные объекты из журнала: признаки + таргет, упорядочены по времени."""
    preds = load_records(source, "predictions", lookback_days, endpoint)
    fb = load_records(source, "feedback", lookback_days, endpoint)
    if preds.empty or fb.empty:
        return pd.DataFrame(columns=[*config.RAW_FEATURES, config.TARGET])
    cfg = DriftConfig(window_rows=10**9, lookback_days=lookback_days)
    current = build_current(preds, fb, cfg)
    labeled = current[current[ACTUAL].notna()].sort_values("ts")
    labeled = labeled.drop_duplicates("prediction_id", keep="last")
    out = labeled[config.RAW_FEATURES].copy()
    out[config.TARGET] = labeled[ACTUAL].astype(int).to_numpy()
    return clean_categories(out).reset_index(drop=True)


def build_datasets(
    base_train: pd.DataFrame,
    base_test: pd.DataFrame,
    new_labeled: pd.DataFrame,
    recent_test_fraction: float = 0.25,
) -> dict[str, pd.DataFrame]:
    n_recent = int(round(len(new_labeled) * recent_test_fraction))
    split = len(new_labeled) - n_recent
    new_train, recent_test = new_labeled.iloc[:split], new_labeled.iloc[split:]
    train = pd.concat([base_train, new_train], ignore_index=True)
    return {
        "train": train,
        "test": base_test.reset_index(drop=True),
        "test_recent": recent_test.reset_index(drop=True),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--predictions", default=os.getenv("PREDICTIONS_SOURCE"), required=False
    )
    parser.add_argument("--base-train", default=config.PROCESSED_DIR / "train.csv")
    parser.add_argument("--base-test", default=config.PROCESSED_DIR / "test.csv")
    parser.add_argument("--out-dir", default=config.PROJECT_ROOT / "data" / "retrain")
    parser.add_argument("--lookback-days", type=int, default=30)  # params.retraining
    parser.add_argument("--recent-test-fraction", type=float, default=0.25)
    parser.add_argument("--min-new-rows", type=int, default=200)
    parser.add_argument("--s3-endpoint", default=os.getenv("S3_ENDPOINT_URL"))
    args = parser.parse_args(argv)
    if not args.predictions:
        parser.error("нужен --predictions или PREDICTIONS_SOURCE")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    new = labeled_from_logs(args.predictions, args.lookback_days, args.s3_endpoint)
    logger.info("новых размеченных объектов: %d", len(new))
    if len(new) < args.min_new_rows:
        logger.error(
            "мало новых данных (%d < %d): переобучение не имеет смысла",
            len(new),
            args.min_new_rows,
        )
        return 3

    sets = build_datasets(
        pd.read_csv(args.base_train),
        pd.read_csv(args.base_test),
        new,
        args.recent_test_fraction,
    )
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in sets.items():
        df.to_csv(out / f"{name}.csv", index=False)
    summary = {
        "new_labeled_rows": int(len(new)),
        "new_default_rate": round(float(new[config.TARGET].mean()), 4),
        **{f"{k}_rows": int(len(v)) for k, v in sets.items()},
    }
    (out / "retraining_data.json").write_text(json.dumps(summary, indent=2) + "\n")
    logger.info("выборки сохранены в %s: %s", out, summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
