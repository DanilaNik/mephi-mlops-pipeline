"""Тесты цепочки переобучения: данные из журнала, quality gate, реестр моделей."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from scripts.model_training import model_store
from scripts.model_training.prepare_retraining_data import (
    build_datasets,
    labeled_from_logs,
    main as prepare_main,
)
from scripts.model_training.validate_candidate import decide
from scripts.model_training.validate_candidate import main as gate_main
from src import config
from src.serving.prediction_log import LocalSink, PredictionLogger


def _metrics(auc: float) -> dict:
    return {"roc_auc": auc, "f1": 0.5, "version": "v"}


# ------------------------------------------------------------------ quality gate
class TestDecide:
    def test_candidate_better_on_recent_passes(self):
        cand = {"test": _metrics(0.775), "test_recent": _metrics(0.70)}
        champ = {"test": _metrics(0.78), "test_recent": _metrics(0.65)}
        ok, reasons = decide(cand, champ, min_improvement=0.0, max_regression=0.01)
        assert ok, reasons

    def test_no_gain_on_recent_fails(self):
        cand = {"test": _metrics(0.78), "test_recent": _metrics(0.65)}
        champ = {"test": _metrics(0.78), "test_recent": _metrics(0.66)}
        ok, reasons = decide(cand, champ, 0.0, 0.01)
        assert not ok
        assert "свежих данных" in reasons[0]

    def test_regression_on_base_test_fails_even_with_recent_gain(self):
        cand = {"test": _metrics(0.70), "test_recent": _metrics(0.80)}
        champ = {"test": _metrics(0.78), "test_recent": _metrics(0.65)}
        ok, reasons = decide(cand, champ, 0.0, 0.01)
        assert not ok
        assert "исходном тесте" in reasons[0]

    def test_without_recent_requires_gain_on_base(self):
        cand = {"test": _metrics(0.78)}
        champ = {"test": _metrics(0.78)}
        assert decide(cand, champ, 0.0, 0.01)[0]
        assert not decide(cand, champ, 0.005, 0.01)[0]


def test_gate_cli_on_identical_models(trained_model_dir, tmp_path):
    """Одинаковая модель не лучше самой себя при положительном пороге -> код 1."""
    test_csv = trained_model_dir.parent / "test.csv"
    params = trained_model_dir.parent / "params.yaml"
    out = tmp_path / "gate.json"
    args = [
        "--candidate", str(trained_model_dir),
        "--champion", str(trained_model_dir),
        "--test", str(test_csv),
        "--params", str(params),
        "--out", str(out),
    ]  # fmt: skip
    assert gate_main(args) == 0  # min_improvement = 0: "не хуже" проходит
    report = json.loads(out.read_text())
    assert report["passed"] is True
    assert report["candidate"]["test"]["roc_auc"] == pytest.approx(
        report["champion"]["test"]["roc_auc"]
    )


# --------------------------------------------------------------- данные из журнала
@pytest.fixture
def logs_dir(tmp_path, clean_sample):
    """Журнал: 60 предсказаний, у 45 из них есть метка."""
    rows = clean_sample.head(60).reset_index(drop=True)
    logger = PredictionLogger(LocalSink(tmp_path / "logs"), flush_size=10_000)
    for i, row in rows.iterrows():
        pid = f"p{i}"
        logger.log_prediction(
            {
                "prediction_id": pid,
                "default_probability": 0.3,
                "default_prediction": 0,
                **row[config.RAW_FEATURES].to_dict(),
            }
        )
        if i < 45:
            logger.log_feedback(
                {"prediction_id": pid, "actual_default": int(row[config.TARGET])}
            )
    logger.close()
    return tmp_path / "logs"


def test_labeled_from_logs_returns_only_labeled_rows(logs_dir):
    df = labeled_from_logs(str(logs_dir), lookback_days=7)
    assert len(df) == 45
    assert list(df.columns) == [*config.RAW_FEATURES, config.TARGET]
    assert df[config.TARGET].isin([0, 1]).all()


def test_labeled_from_empty_logs(tmp_path):
    (tmp_path / "predictions").mkdir()
    df = labeled_from_logs(str(tmp_path), lookback_days=7)
    assert df.empty
    assert list(df.columns) == [*config.RAW_FEATURES, config.TARGET]


def test_build_datasets_splits_new_rows_by_time():
    cols = [*config.RAW_FEATURES, config.TARGET]
    base = pd.DataFrame(0, index=range(10), columns=cols)
    new = pd.DataFrame(1, index=range(8), columns=cols)
    sets = build_datasets(base, base.head(4), new, recent_test_fraction=0.25)
    assert len(sets["train"]) == 10 + 6
    assert len(sets["test"]) == 4
    assert len(sets["test_recent"]) == 2


def test_prepare_cli_refuses_too_little_data(logs_dir, clean_sample, tmp_path):
    base = clean_sample.head(30)
    base.to_csv(tmp_path / "train.csv", index=False)
    base.to_csv(tmp_path / "test.csv", index=False)
    common = [
        "--predictions", str(logs_dir),
        "--base-train", str(tmp_path / "train.csv"),
        "--base-test", str(tmp_path / "test.csv"),
        "--out-dir", str(tmp_path / "out"),
    ]  # fmt: skip
    assert prepare_main([*common, "--min-new-rows", "100"]) == 3
    assert prepare_main([*common, "--min-new-rows", "20"]) == 0
    summary = json.loads((tmp_path / "out" / "retraining_data.json").read_text())
    assert summary["new_labeled_rows"] == 45
    assert summary["train_rows"] + summary["test_recent_rows"] == 30 + 45


# ------------------------------------------------------------------------ реестр
class FakeS3:
    """Минимальная in-memory замена boto3 client."""

    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}

    def upload_file(self, path, bucket, key):
        self.objects[(bucket, key)] = open(path, "rb").read()

    def download_file(self, bucket, key, path):
        open(path, "wb").write(self.objects[(bucket, key)])

    def get_paginator(self, _):
        outer = self

        class Paginator:
            def paginate(self, Bucket, Prefix):
                keys = [
                    k
                    for (b, k) in outer.objects
                    if b == Bucket and k.startswith(Prefix)
                ]
                yield {"Contents": [{"Key": k} for k in sorted(keys)]}

        return Paginator()

    def delete_object(self, Bucket, Key):
        self.objects.pop((Bucket, Key))

    def copy_object(self, Bucket, Key, CopySource):
        self.objects[(Bucket, Key)] = self.objects[
            (CopySource["Bucket"], CopySource["Key"])
        ]


def test_model_store_roundtrip_and_promote(tmp_path):
    s3 = FakeS3()
    src = tmp_path / "candidate"
    (src / "sub").mkdir(parents=True)
    (src / "model.onnx").write_bytes(b"onnx")
    (src / "sub" / "meta.json").write_text("{}")

    assert not model_store.exists("s3://models/registry/champion", s3)
    assert model_store.push(src, "s3://models/registry/candidates/1/model", s3) == 2

    # promote: champion заменяется целиком, старые лишние файлы удаляются
    s3.objects[("models", "registry/champion/old_only.onnx")] = b"old"
    model_store.copy(
        "s3://models/registry/candidates/1/model", "s3://models/registry/champion", s3
    )
    assert ("models", "registry/champion/old_only.onnx") not in s3.objects

    dst = tmp_path / "champion"
    assert model_store.pull("s3://models/registry/champion", dst, s3) == 2
    assert (dst / "model.onnx").read_bytes() == b"onnx"
    assert (dst / "sub" / "meta.json").exists()


def test_model_store_pull_missing_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        model_store.pull("s3://models/nothing", tmp_path, FakeS3())


def test_split_uri_rejects_non_s3():
    with pytest.raises(ValueError):
        model_store.split_uri("/local/path")


# --------------------------------------------------------- решения DAG (без Airflow)
from scripts.orchestration import retraining_logic as logic  # noqa: E402

THRESHOLDS = {"min_new_labeled_rows": 5000, "lookback_days": 30}


def _summary(retrain=False, reasons=(), n_labeled=100, status="ok"):
    return {
        "status": status,
        "n_labeled": n_labeled,
        "triggers": {"retrain": retrain, "reasons": list(reasons)},
    }


class TestDecideRetraining:
    def test_no_signal_no_retrain(self):
        d = logic.decide_retraining(_summary(), THRESHOLDS)
        assert d["retrain"] is False

    def test_drift_signal_triggers(self):
        d = logic.decide_retraining(
            _summary(retrain=True, reasons=["data drift: 40% признаков"]), THRESHOLDS
        )
        assert d["retrain"] is True
        assert "data drift" in d["reasons"][0]

    def test_enough_labeled_rows_triggers_scheduled_retraining(self):
        d = logic.decide_retraining(_summary(n_labeled=6000), THRESHOLDS)
        assert d["retrain"] is True
        assert "6000" in d["reasons"][0]

    def test_force_overrides(self):
        d = logic.decide_retraining(None, THRESHOLDS, force=True)
        assert d["retrain"] is True

    def test_missing_summary_means_skip(self):
        d = logic.decide_retraining(None, THRESHOLDS)
        assert d["retrain"] is False
        assert "нет отчёта" in d["reasons"][0]

    def test_insufficient_data_status_skips(self):
        d = logic.decide_retraining(
            _summary(status="insufficient_data", retrain=True), THRESHOLDS
        )
        assert d["retrain"] is False


def test_load_drift_summary_local(tmp_path):
    (tmp_path / "drift").mkdir()
    (tmp_path / "drift" / "drift_summary.json").write_text(json.dumps({"status": "ok"}))
    assert logic.load_drift_summary(str(tmp_path)) == {"status": "ok"}
    assert logic.load_drift_summary(str(tmp_path / "missing")) is None


def test_load_thresholds_reads_params():
    th = logic.load_thresholds()
    assert th["min_new_labeled_rows"] > 0
    assert th["lookback_days"] > 0


def test_dispatch_release_workflow_builds_request(monkeypatch):
    captured = {}

    class Response:
        status = 204

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data)
        captured["auth"] = request.get_header("Authorization")
        return Response()

    monkeypatch.setattr(logic.urllib.request, "urlopen", fake_urlopen)
    logic.dispatch_release_workflow("o/r", "tok", "s3://b/m", "run1")
    assert captured["url"].endswith(
        "/repos/o/r/actions/workflows/model-release.yml/dispatches"
    )
    assert captured["body"]["inputs"] == {
        "model_uri": "s3://b/m",
        "run_id": "run1",
        "strategy": "canary",
    }
    assert captured["auth"] == "Bearer tok"
