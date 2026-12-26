import json

import pytest
from fastapi.testclient import TestClient

from src.api.app import Settings, create_app
from src.serving.cache import PredictionCache
from src.serving.prediction_log import LocalSink, PredictionLogger

CLIENT = {
    "LIMIT_BAL": 50000,
    "SEX": 2,
    "EDUCATION": 2,
    "MARRIAGE": 1,
    "AGE": 35,
    "PAY_1": 0,
    "PAY_2": 0,
    "PAY_3": 0,
    "PAY_4": 0,
    "PAY_5": 0,
    "PAY_6": 0,
    "BILL_AMT1": 20000,
    "BILL_AMT2": 19000,
    "BILL_AMT3": 18000,
    "BILL_AMT4": 17000,
    "BILL_AMT5": 16000,
    "BILL_AMT6": 15000,
    "PAY_AMT1": 1500,
    "PAY_AMT2": 1500,
    "PAY_AMT3": 1500,
    "PAY_AMT4": 1500,
    "PAY_AMT5": 1500,
    "PAY_AMT6": 1500,
}


def make_client(model_dir, **kwargs):
    settings = Settings(model_dir=model_dir, **kwargs)
    return create_app(settings, prediction_logger=PredictionLogger(None))


@pytest.fixture()
def client(trained_model_dir):
    with TestClient(make_client(trained_model_dir)) as c:
        yield c


def test_root_and_health(client):
    assert client.get("/").status_code == 200
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").json() == {"status": "ready"}


def test_predict_returns_probability(client):
    response = client.post("/predict", json=CLIENT)
    assert response.status_code == 200
    body = response.json()
    assert 0.0 <= body["default_probability"] <= 1.0
    assert body["default_prediction"] in (0, 1)
    assert body["variant"] == "champion"
    assert body["prediction_id"]
    assert body["model_version"]


def test_predict_is_deterministic(client):
    a = client.post("/predict", json=CLIENT).json()["default_probability"]
    b = client.post("/predict", json=CLIENT).json()["default_probability"]
    assert a == b


def test_riskier_client_has_higher_probability(client):
    risky = CLIENT | {f"PAY_{i}": 3 for i in range(1, 7)} | {"PAY_AMT1": 0}
    safe = client.post("/predict", json=CLIENT).json()["default_probability"]
    high = client.post("/predict", json=risky).json()["default_probability"]
    assert high > safe


def test_batch_prediction(client):
    response = client.post("/predict/batch", json={"clients": [CLIENT, CLIENT]})
    assert response.status_code == 200
    assert len(response.json()["predictions"]) == 2


def test_validation_errors(client):
    assert client.post("/predict", json=CLIENT | {"AGE": 5}).status_code == 422
    assert client.post("/predict", json={"AGE": 30}).status_code == 422
    assert client.post("/predict/batch", json={"clients": []}).status_code == 422


def test_metrics_endpoint_exposes_application_metrics(client):
    client.post("/predict", json=CLIENT)
    text = client.get("/metrics").text
    for name in (
        "http_requests_total",
        "http_request_duration_seconds_bucket",
        "model_predictions_total",
        "model_prediction_probability_bucket",
        "model_inference_duration_seconds_bucket",
        "model_info",
    ):
        assert name in text


def test_model_info(client):
    info = client.get("/model/info").json()
    assert info["champion"]["version"]
    assert info["challenger"] is None


def test_not_ready_without_model(tmp_path):
    with TestClient(make_client(tmp_path)) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/ready").status_code == 503
        assert c.post("/predict", json=CLIENT).status_code == 503


def test_ab_test_routes_by_client_id(trained_model_dir):
    app = make_client(
        trained_model_dir,
        challenger_dir=str(trained_model_dir),
        ab_challenger_share=0.5,
    )
    with TestClient(app) as c:
        variants = {}
        for i in range(60):
            body = c.post("/predict", json=CLIENT | {"client_id": f"c{i}"}).json()
            variants[f"c{i}"] = body["variant"]
        assert {"champion", "challenger"} == set(variants.values())
        # один клиент всегда попадает в одну и ту же ветку
        for cid, variant in list(variants.items())[:10]:
            again = c.post("/predict", json=CLIENT | {"client_id": cid}).json()
            assert again["variant"] == variant


def test_shadow_mode_does_not_change_response(trained_model_dir, tmp_path):
    sink = LocalSink(tmp_path / "logs")
    app = create_app(
        Settings(
            model_dir=trained_model_dir,
            challenger_dir=str(trained_model_dir),
            shadow_mode=True,
        ),
        prediction_logger=PredictionLogger(sink, flush_size=1),
    )
    with TestClient(app) as c:
        body = c.post("/predict", json=CLIENT).json()
        assert body["variant"] == "champion"
        assert "shadow_predictions_total" in c.get("/metrics").text
    records = [
        json.loads(line)
        for f in (tmp_path / "logs" / "predictions").rglob("*.jsonl")
        for line in f.read_text().splitlines()
    ]
    assert records and records[0]["shadow_probability"] == pytest.approx(
        body["default_probability"], abs=1e-6
    )


def test_predictions_and_feedback_are_logged(trained_model_dir, tmp_path):
    sink = LocalSink(tmp_path / "logs")
    app = create_app(
        Settings(model_dir=trained_model_dir),
        prediction_logger=PredictionLogger(sink, flush_size=1),
    )
    with TestClient(app) as c:
        pid = c.post("/predict", json=CLIENT).json()["prediction_id"]
        assert (
            c.post(
                "/feedback", json={"prediction_id": pid, "actual_default": 1}
            ).status_code
            == 202
        )
    pred = list((tmp_path / "logs" / "predictions").rglob("*.jsonl"))
    fb = list((tmp_path / "logs" / "feedback").rglob("*.jsonl"))
    assert pred and fb
    assert json.loads(pred[0].read_text().splitlines()[0])["prediction_id"] == pid


class FakeRedis:
    def __init__(self):
        self.data = {}
        self.sets = 0

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.sets += 1
        self.data[key] = value


class BrokenRedis:
    def get(self, key):
        raise ConnectionError("redis down")

    def set(self, key, value, ex=None):
        raise ConnectionError("redis down")


def test_cache_hit_returns_same_probability(trained_model_dir):
    fake = FakeRedis()
    app = create_app(
        Settings(model_dir=trained_model_dir),
        prediction_logger=PredictionLogger(None),
        cache=PredictionCache(fake),
    )
    with TestClient(app) as c:
        first = c.post("/predict", json=CLIENT).json()["default_probability"]
        second = c.post("/predict", json=CLIENT).json()["default_probability"]
        assert first == pytest.approx(second)
        assert fake.sets == 1
        assert 'prediction_cache_requests_total{result="hit"}' in c.get("/metrics").text


def test_broken_cache_does_not_break_predictions(trained_model_dir):
    app = create_app(
        Settings(model_dir=trained_model_dir),
        prediction_logger=PredictionLogger(None),
        cache=PredictionCache(BrokenRedis()),
    )
    with TestClient(app) as c:
        assert c.post("/predict", json=CLIENT).status_code == 200
