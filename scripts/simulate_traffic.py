"""Имитация боевого трафика: предсказания + обратная связь (реальные метки).

Два режима:
  --api-url http://host:8000   отправляет запросы в работающий API
  --offline --log-dir DIR      считает моделью локально и пишет журнал в DIR
                               (тот же формат, что у API) - удобно для демо дрифта.

Сценарии (--scenario): normal | covariate-drift | concept-drift | both

    python scripts/simulate_traffic.py --offline --log-dir /tmp/logs --scenario both
"""

from __future__ import annotations

import argparse
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from src import config  # noqa: E402
from src.monitoring.synthetic import (  # noqa: E402
    simulate_concept_drift,
    simulate_covariate_drift,
)
from src.serving.prediction_log import LocalSink, PredictionLogger  # noqa: E402
from src.serving.registry import ModelBundle  # noqa: E402


def make_traffic(test_csv: Path, n: int, scenario: str, seed: int = 0):
    df = pd.read_csv(test_csv).sample(n, replace=n > 6000, random_state=seed)
    df = df.reset_index(drop=True)
    features = df[config.RAW_FEATURES].copy()
    labels = df[config.TARGET].astype(int)
    if scenario in ("covariate-drift", "both"):
        features = simulate_covariate_drift(features)
    if scenario in ("concept-drift", "both"):
        labels = simulate_concept_drift(labels, features, seed=seed)
    return features, labels


def run_offline(features, labels, model_dir: Path, log_dir: Path, label_share: float):
    bundle = ModelBundle.load(model_dir)
    logger = PredictionLogger(LocalSink(log_dir), flush_size=500)
    probs = bundle.predict_proba(features.to_dict(orient="records"))
    rng = np.random.default_rng(1)
    for (_, row), p, y in zip(features.iterrows(), probs, labels):
        pid = uuid.uuid4().hex
        logger.log_prediction(
            {
                "prediction_id": pid,
                "client_id": None,
                "variant": "champion",
                "model_version": bundle.version,
                "default_probability": float(p),
                "default_prediction": bundle.decide(float(p)),
                **row.to_dict(),
            }
        )
        if rng.random() < label_share:
            logger.log_feedback({"prediction_id": pid, "actual_default": int(y)})
    logger.close()


def run_online(features, labels, api_url: str, label_share: float, rps: float):
    import httpx

    rng = np.random.default_rng(1)
    delay = 1.0 / rps if rps > 0 else 0
    with httpx.Client(base_url=api_url, timeout=10) as client:
        for (_, row), y in zip(features.iterrows(), labels):
            body = {
                k: (float(v) if k.startswith(("LIMIT", "BILL", "PAY_AMT")) else int(v))
                for k, v in row.items()
            }
            resp = client.post("/predict", json=body)
            resp.raise_for_status()
            if rng.random() < label_share:
                client.post(
                    "/feedback",
                    json={
                        "prediction_id": resp.json()["prediction_id"],
                        "actual_default": int(y),
                    },
                )
            if delay:
                time.sleep(delay)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api-url", default="http://localhost:8000")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--log-dir", default="logs")
    parser.add_argument("--model-dir", default=config.MODELS_DIR)
    parser.add_argument("--test", default=config.PROCESSED_DIR / "test.csv")
    parser.add_argument("-n", type=int, default=2000)
    parser.add_argument("--label-share", type=float, default=0.8)
    parser.add_argument("--rps", type=float, default=50)
    parser.add_argument(
        "--scenario",
        choices=["normal", "covariate-drift", "concept-drift", "both"],
        default="normal",
    )
    args = parser.parse_args()

    features, labels = make_traffic(Path(args.test), args.n, args.scenario)
    if args.offline:
        run_offline(
            features, labels, Path(args.model_dir), Path(args.log_dir), args.label_share
        )
    else:
        run_online(features, labels, args.api_url, args.label_share, args.rps)
    print(f"Отправлено {len(features)} запросов, сценарий: {args.scenario}")


if __name__ == "__main__":
    main()
