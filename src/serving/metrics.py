"""Prometheus-метрики приложения."""

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram

REGISTRY = CollectorRegistry(auto_describe=True)

LATENCY_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)

HTTP_REQUESTS = Counter(
    "http_requests_total",
    "HTTP-запросы",
    ["method", "path", "status"],
    registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    "http_request_duration_seconds",
    "Длительность HTTP-запроса",
    ["method", "path"],
    buckets=LATENCY_BUCKETS,
    registry=REGISTRY,
)
HTTP_IN_PROGRESS = Gauge(
    "http_requests_in_progress", "Запросов в обработке", registry=REGISTRY
)

INFERENCE_LATENCY = Histogram(
    "model_inference_duration_seconds",
    "Время препроцессинга + инференса модели",
    ["variant"],
    buckets=LATENCY_BUCKETS,
    registry=REGISTRY,
)
PREDICTIONS = Counter(
    "model_predictions_total",
    "Количество предсказаний",
    ["variant", "decision"],
    registry=REGISTRY,
)
PROBABILITY = Histogram(
    "model_prediction_probability",
    "Распределение предсказанных вероятностей дефолта",
    ["variant"],
    buckets=(0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
    registry=REGISTRY,
)
MODEL_INFO = Gauge(
    "model_info",
    "Загруженные версии модели (значение всегда 1)",
    ["variant", "version"],
    registry=REGISTRY,
)
CACHE_REQUESTS = Counter(
    "prediction_cache_requests_total",
    "Обращения к кешу предсказаний",
    ["result"],
    registry=REGISTRY,
)
SHADOW_PREDICTIONS = Counter(
    "shadow_predictions_total",
    "Предсказания теневой модели",
    registry=REGISTRY,
)
SHADOW_DISAGREEMENT = Counter(
    "shadow_decision_disagreement_total",
    "Случаи, когда решение теневой модели отличается от основной",
    registry=REGISTRY,
)
FEEDBACK = Counter(
    "feedback_total",
    "Полученные реальные метки",
    ["actual"],
    registry=REGISTRY,
)
