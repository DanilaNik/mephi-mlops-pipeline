"""REST API кредитного скоринга (ONNX Runtime + numpy-препроцессинг).

Эндпоинты:
  GET  /health, /ready      - liveness / readiness (для Kubernetes)
  GET  /metrics             - метрики Prometheus
  GET  /model/info          - версии champion/challenger, доля A/B, shadow
  POST /predict             - предсказание для одного клиента
  POST /predict/batch       - предсказание для списка клиентов
  POST /feedback            - реальная метка (для concept drift)

Настройка через переменные окружения (см. ``Settings``).
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from src import config
from src.serving import metrics as m
from src.serving.cache import PredictionCache, build_cache_from_env, make_key
from src.serving.logging_config import setup_logging
from src.serving.prediction_log import PredictionLogger, build_logger_from_env
from src.serving.registry import ModelBundle, ModelRouter

logger = logging.getLogger("api")


@dataclass
class Settings:
    model_dir: Path = field(
        default_factory=lambda: Path(os.getenv("MODEL_DIR", str(config.MODELS_DIR)))
    )
    onnx_file: str = field(
        default_factory=lambda: os.getenv("ONNX_FILE", config.ONNX_FP32)
    )
    challenger_dir: str | None = field(
        default_factory=lambda: os.getenv("CHALLENGER_MODEL_DIR") or None
    )
    challenger_onnx_file: str = field(
        default_factory=lambda: os.getenv("CHALLENGER_ONNX_FILE", config.ONNX_FP32)
    )
    # доля трафика на challenger (A/B-тест), 0..1
    ab_challenger_share: float = field(
        default_factory=lambda: float(os.getenv("AB_CHALLENGER_SHARE", "0"))
    )
    shadow_mode: bool = field(
        default_factory=lambda: os.getenv("SHADOW_MODE", "false").lower() == "true"
    )
    ort_threads: int | None = field(
        default_factory=lambda: int(os.getenv("ORT_THREADS", "0")) or None
    )


class ClientData(BaseModel):
    LIMIT_BAL: float = Field(gt=0)
    SEX: int = Field(ge=1, le=2)
    EDUCATION: int = Field(ge=0, le=6)
    MARRIAGE: int = Field(ge=0, le=3)
    AGE: int = Field(ge=18, le=100)
    PAY_1: int = Field(ge=-2, le=8)
    PAY_2: int = Field(ge=-2, le=8)
    PAY_3: int = Field(ge=-2, le=8)
    PAY_4: int = Field(ge=-2, le=8)
    PAY_5: int = Field(ge=-2, le=8)
    PAY_6: int = Field(ge=-2, le=8)
    BILL_AMT1: float
    BILL_AMT2: float
    BILL_AMT3: float
    BILL_AMT4: float
    BILL_AMT5: float
    BILL_AMT6: float
    PAY_AMT1: float = Field(ge=0)
    PAY_AMT2: float = Field(ge=0)
    PAY_AMT3: float = Field(ge=0)
    PAY_AMT4: float = Field(ge=0)
    PAY_AMT5: float = Field(ge=0)
    PAY_AMT6: float = Field(ge=0)
    client_id: str | None = Field(
        default=None,
        description="Идентификатор клиента: один клиент всегда попадает в одну ветку A/B",
    )


class Prediction(BaseModel):
    prediction_id: str
    default_prediction: int
    default_probability: float
    model_version: str
    variant: str


class BatchRequest(BaseModel):
    clients: list[ClientData] = Field(min_length=1, max_length=1000)


class BatchPrediction(BaseModel):
    predictions: list[Prediction]


class Feedback(BaseModel):
    prediction_id: str
    actual_default: int = Field(ge=0, le=1)


def _features(client: ClientData) -> dict:
    return client.model_dump(exclude={"client_id"})


def create_app(
    settings: Settings | None = None,
    prediction_logger: PredictionLogger | None = None,
    cache: PredictionCache | None = None,
) -> FastAPI:
    state: dict = {"router": None, "logger": prediction_logger, "cache": cache}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging()
        cfg = settings or Settings()
        try:
            champion = ModelBundle.load(
                cfg.model_dir, "champion", cfg.onnx_file, cfg.ort_threads
            )
            challenger = None
            if cfg.challenger_dir:
                challenger = ModelBundle.load(
                    cfg.challenger_dir,
                    "challenger",
                    cfg.challenger_onnx_file,
                    cfg.ort_threads,
                )
            state["router"] = ModelRouter(
                champion, challenger, cfg.ab_challenger_share, cfg.shadow_mode
            )
            for bundle in (champion, challenger):
                if bundle:
                    m.MODEL_INFO.labels(bundle.variant, bundle.version).set(1)
            logger.info("model loaded", extra=state["router"].info())
        except FileNotFoundError:
            logger.error("model files not found in %s", cfg.model_dir)
        if state["logger"] is None:
            state["logger"] = build_logger_from_env()
        if state["cache"] is None:
            state["cache"] = build_cache_from_env()
        yield
        state["logger"].close()

    app = FastAPI(title="Credit Default Prediction API", lifespan=lifespan)
    app.state.internals = state

    # ---- middleware: метрики и access-лог --------------------------------
    @app.middleware("http")
    async def observe(request: Request, call_next):
        started = time.perf_counter()
        m.HTTP_IN_PROGRESS.inc()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            m.HTTP_IN_PROGRESS.dec()
            elapsed = time.perf_counter() - started
            route = request.scope.get("route")
            path = route.path if route else "unmatched"
            if path != "/metrics":
                m.HTTP_REQUESTS.labels(request.method, path, str(status)).inc()
                m.HTTP_LATENCY.labels(request.method, path).observe(elapsed)
                logger.info(
                    "request",
                    extra={
                        "method": request.method,
                        "path": path,
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    },
                )

    # ---- служебные эндпоинты ---------------------------------------------
    def require_router() -> ModelRouter:
        if state["router"] is None:
            raise HTTPException(status_code=503, detail="Модель не загружена")
        return state["router"]

    @app.get("/")
    def read_root():
        return {"message": "Credit Default Prediction API is alive!"}

    @app.get("/health")
    def health():
        """Liveness: процесс жив."""
        return {"status": "ok"}

    @app.get("/ready")
    def ready():
        """Readiness: модель загружена и можно принимать трафик."""
        require_router()
        return {"status": "ready"}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(m.REGISTRY), media_type=CONTENT_TYPE_LATEST)

    @app.get("/model/info")
    def model_info():
        return require_router().info()

    # ---- предсказания -----------------------------------------------------
    def _score(router: ModelRouter, bundle: ModelBundle, rows: list[dict]):
        """Вероятности с учётом кеша; возвращает (probabilities, cache_hits)."""
        cache_ = state["cache"]
        probs: list[float | None] = [None] * len(rows)
        keys: list[str | None] = [None] * len(rows)
        missing = list(range(len(rows)))
        if cache_ is not None:
            missing = []
            for i, row in enumerate(rows):
                keys[i] = make_key(row, bundle.version)
                hit = cache_.get(keys[i])
                m.CACHE_REQUESTS.labels("hit" if hit is not None else "miss").inc()
                if hit is None:
                    missing.append(i)
                else:
                    probs[i] = hit
        if missing:
            started = time.perf_counter()
            computed = bundle.predict_proba([rows[i] for i in missing])
            m.INFERENCE_LATENCY.labels(bundle.variant).observe(
                time.perf_counter() - started
            )
            for i, p in zip(missing, computed):
                probs[i] = float(p)
                if cache_ is not None and keys[i]:
                    cache_.set(keys[i], float(p))
        return probs

    def _after_response(records: list[dict], shadow_rows, router, served):
        """Работа, которая не должна задерживать ответ: shadow и журнал."""
        shadow = router.shadow_model(served)
        shadow_probs = None
        if shadow is not None and shadow_rows:
            shadow_probs = [float(p) for p in shadow.predict_proba(shadow_rows)]
            for rec, sp in zip(records, shadow_probs):
                m.SHADOW_PREDICTIONS.inc()
                rec["shadow_version"] = shadow.version
                rec["shadow_probability"] = sp
                if shadow.decide(sp) != rec["default_prediction"]:
                    m.SHADOW_DISAGREEMENT.inc()
        for rec in records:
            state["logger"].log_prediction(rec)

    def _predict(clients: list[ClientData], background: BackgroundTasks):
        router = require_router()
        # один запрос = одна ветка A/B (по client_id первого клиента)
        bundle = router.route(clients[0].client_id)
        rows = [_features(c) for c in clients]
        probs = _score(router, bundle, rows)

        results, records = [], []
        for client, row, p in zip(clients, rows, probs):
            decision = bundle.decide(p)
            pid = uuid.uuid4().hex
            m.PREDICTIONS.labels(bundle.variant, str(decision)).inc()
            m.PROBABILITY.labels(bundle.variant).observe(p)
            results.append(
                Prediction(
                    prediction_id=pid,
                    default_prediction=decision,
                    default_probability=p,
                    model_version=bundle.version,
                    variant=bundle.variant,
                )
            )
            records.append(
                {
                    "prediction_id": pid,
                    "client_id": client.client_id,
                    "variant": bundle.variant,
                    "model_version": bundle.version,
                    "default_probability": p,
                    "default_prediction": decision,
                    **row,
                }
            )
        background.add_task(_after_response, records, rows, router, bundle)
        return results

    @app.post("/predict", response_model=Prediction)
    def predict_default(data: ClientData, background: BackgroundTasks):
        return _predict([data], background)[0]

    @app.post("/predict/batch", response_model=BatchPrediction)
    def predict_batch(data: BatchRequest, background: BackgroundTasks):
        return BatchPrediction(predictions=_predict(data.clients, background))

    @app.post("/feedback", status_code=202)
    def feedback(data: Feedback):
        m.FEEDBACK.labels(str(data.actual_default)).inc()
        state["logger"].log_feedback(data.model_dump())
        return {"status": "accepted"}

    return app


app = create_app()
