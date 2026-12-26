"""Мониторинг дрифта: сценарии без дрифта, covariate drift и concept drift."""

from pathlib import Path

import pandas as pd
import pytest

from scripts.simulate_traffic import make_traffic, run_offline
from src.monitoring import drift_exporter
from src.monitoring.drift_monitor import DriftConfig, run_once
from src.monitoring.synthetic import simulate_concept_drift, simulate_covariate_drift


@pytest.fixture(scope="module")
def reference_csv(clean_sample, tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("ref") / "train.csv"
    clean_sample.to_csv(path, index=False)
    return path


def _run(scenario, trained_model_dir, reference_csv, tmp_path):
    features, labels = make_traffic(reference_csv, 800, scenario, seed=3)
    logs = tmp_path / "logs"
    run_offline(features, labels, trained_model_dir, logs, label_share=1.0)
    cfg = DriftConfig(min_current_rows=100, min_labeled_rows=100, reference_rows=1000)
    return run_once(str(logs), trained_model_dir, reference_csv, tmp_path / "out", cfg)


def test_no_drift_on_same_distribution(trained_model_dir, reference_csv, tmp_path):
    summary = _run("normal", trained_model_dir, reference_csv, tmp_path)
    assert summary["status"] == "ok"
    assert not summary["triggers"]["data_drift"]
    assert not summary["triggers"]["prediction_drift"]
    assert (tmp_path / "out" / "drift_summary.json").exists()
    assert (tmp_path / "out" / "drift_report.html").exists()


def test_covariate_drift_is_detected(trained_model_dir, reference_csv, tmp_path):
    summary = _run("covariate-drift", trained_model_dir, reference_csv, tmp_path)
    assert summary["triggers"]["data_drift"]
    assert summary["triggers"]["retrain"]
    assert summary["data_drift"]["features"]["PAY_1"]["drifted"]


def test_concept_drift_is_detected(trained_model_dir, reference_csv, tmp_path):
    summary = _run("concept-drift", trained_model_dir, reference_csv, tmp_path)
    assert not summary["triggers"]["data_drift"]
    assert summary["triggers"]["concept_drift"]
    assert summary["triggers"]["retrain"]


def test_insufficient_data_does_not_trigger(trained_model_dir, reference_csv, tmp_path):
    features, labels = make_traffic(reference_csv, 20, "normal")
    run_offline(features, labels, trained_model_dir, tmp_path / "logs", 1.0)
    summary = run_once(
        str(tmp_path / "logs"), trained_model_dir, reference_csv, tmp_path / "out"
    )
    assert summary["status"] == "insufficient_data"
    assert summary["triggers"]["retrain"] is False


def test_exporter_publishes_metrics(trained_model_dir, reference_csv, tmp_path):
    summary = _run("covariate-drift", trained_model_dir, reference_csv, tmp_path)
    drift_exporter.update_metrics(summary)
    from prometheus_client import generate_latest

    text = generate_latest(drift_exporter.REGISTRY).decode()
    assert "drift_share_of_drifted_features" in text
    assert 'drift_feature_psi{feature="PAY_1"}' in text
    assert "drift_retrain_recommended 1.0" in text
    assert "model_roc_auc_drop" in text


def test_synthetic_drift_changes_data():
    df = pd.DataFrame(
        {
            "PAY_1": [0, 1],
            "PAY_2": [0, 0],
            "LIMIT_BAL": [100000, 50000],
            "AGE": [30, 40],
            "BILL_AMT1": [1000.0, 2000.0],
        }
    )
    shifted = simulate_covariate_drift(df)
    assert (shifted["PAY_1"] > df["PAY_1"]).all()
    assert (shifted["LIMIT_BAL"] < df["LIMIT_BAL"]).all()
    labels = pd.Series([0, 1])
    assert len(simulate_concept_drift(labels, df, 1.0)) == 2
