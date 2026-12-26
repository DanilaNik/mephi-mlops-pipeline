"""Quality gate: модель-кандидат против текущей боевой (champion).

Кандидат допускается к выкладке, если одновременно:
  1. на свежих данных (test_recent.csv) ROC-AUC не ниже champion + min_improvement;
  2. на исходном тесте (test.csv) ROC-AUC не упал больше чем на max_regression.
Если свежих данных нет, проверяется только условие 2 и улучшение на test.csv.

Код возврата 1 при провале - Airflow останавливает DAG и выкладка не запускается.

    python scripts/model_training/validate_candidate.py \
        --candidate models/candidate --champion models/champion \
        --test data/retrain/test.csv --test-recent data/retrain/test_recent.csv
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd
import yaml
from sklearn.metrics import f1_score, roc_auc_score

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src import config  # noqa: E402
from src.serving.registry import ModelBundle  # noqa: E402

logger = logging.getLogger("validate_candidate")


def evaluate(model_dir: Path, df: pd.DataFrame) -> dict:
    bundle = ModelBundle.load(model_dir)
    rows = df[config.RAW_FEATURES].to_dict(orient="records")
    proba = bundle.predict_proba(rows)
    y = df[config.TARGET].to_numpy()
    pred = (proba >= bundle.threshold).astype(int)
    return {
        "roc_auc": float(roc_auc_score(y, proba)),
        "f1": float(f1_score(y, pred)),
        "version": bundle.version,
    }


def decide(
    cand: dict[str, dict],
    champ: dict[str, dict],
    min_improvement: float,
    max_regression: float,
) -> tuple[bool, list[str]]:
    """cand/champ: {"test": metrics, "test_recent": metrics | отсутствует}."""
    reasons: list[str] = []
    ok = True
    if "test_recent" in cand:
        gain = cand["test_recent"]["roc_auc"] - champ["test_recent"]["roc_auc"]
        if gain < min_improvement:
            ok = False
            reasons.append(
                f"на свежих данных прирост ROC-AUC {gain:+.4f} < {min_improvement}"
            )
    drop = champ["test"]["roc_auc"] - cand["test"]["roc_auc"]
    if drop > max_regression:
        ok = False
        reasons.append(
            f"на исходном тесте ROC-AUC упал на {drop:.4f} > {max_regression}"
        )
    if "test_recent" not in cand:
        gain = cand["test"]["roc_auc"] - champ["test"]["roc_auc"]
        if gain < min_improvement:
            ok = False
            reasons.append(
                f"на исходном тесте прирост ROC-AUC {gain:+.4f} < {min_improvement}"
            )
    if ok:
        reasons.append("кандидат не хуже champion на всех выборках")
    return ok, reasons


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--champion", required=True)
    parser.add_argument("--test", required=True)
    parser.add_argument("--test-recent", default=None)
    parser.add_argument("--params", default=config.PARAMS_PATH)
    parser.add_argument("--max-regression", type=float, default=None)
    parser.add_argument("--out", default=config.REPORTS_DIR / "candidate_gate.json")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    params = yaml.safe_load(Path(args.params).read_text("utf-8"))["retraining"]
    min_improvement = float(params["min_improvement"])
    max_regression = (
        args.max_regression
        if args.max_regression is not None
        else float(params.get("max_regression", 0.01))
    )

    sets = {"test": pd.read_csv(args.test)}
    if args.test_recent and Path(args.test_recent).exists():
        sets["test_recent"] = pd.read_csv(args.test_recent)

    cand = {k: evaluate(Path(args.candidate), v) for k, v in sets.items()}
    champ = {k: evaluate(Path(args.champion), v) for k, v in sets.items()}
    ok, reasons = decide(cand, champ, min_improvement, max_regression)

    report = {
        "passed": ok,
        "reasons": reasons,
        "candidate": cand,
        "champion": champ,
        "min_improvement": min_improvement,
        "max_regression": max_regression,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", "utf-8")
    for name in sets:
        logger.info(
            "%s: candidate AUC=%.4f, champion AUC=%.4f",
            name,
            cand[name]["roc_auc"],
            champ[name]["roc_auc"],
        )
    logger.info(
        "quality gate: %s (%s)", "PASSED" if ok else "FAILED", "; ".join(reasons)
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
