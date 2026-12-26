# Мониторинг и логирование

Стек: **Prometheus + Alertmanager + Grafana** (kube-prometheus-stack), **Loki + Promtail** для логов, **Evidently + drift-exporter** для качества модели.

```mermaid
flowchart LR
    API[API pods :8000/metrics] -->|ServiceMonitor, 15s| PROM[(Prometheus)]
    DRIFT[drift-exporter :9108] -->|ServiceMonitor, 60s| PROM
    KSM[kube-state-metrics, node-exporter, kubelet] --> PROM
    PROM --> AM[Alertmanager] -->|Telegram| TG((дежурные / ML-команда))
    PROM --> GR[Grafana]
    API -- JSON stdout --> PT[Promtail] --> LOKI[(Loki, Object Storage)]
    LOKI --> GR
    LOKI -- ruler --> AM
    API -- predictions.jsonl --> S3[(Object Storage)] --> DRIFT
```

## Метрики приложения (`src/serving/metrics.py`)

| Метрика | Смысл |
|---|---|
| `http_requests_total{method,path,status}` | запросы и коды ответов |
| `http_request_duration_seconds` | гистограмма задержки (бакеты от 1 мс) |
| `http_requests_in_progress` | запросов в обработке |
| `model_inference_duration_seconds{variant}` | препроцессинг + инференс |
| `model_predictions_total{variant,decision}` | решения модели по ветке A/B |
| `model_prediction_probability` | распределение вероятностей |
| `model_info{variant,version}` | какие версии моделей загружены |
| `prediction_cache_requests_total{result}` | hit/miss Redis-кеша |
| `shadow_predictions_total`, `shadow_decision_disagreement_total` | shadow-режим |
| `feedback_total{actual}` | полученные реальные метки |

Метки `version=stable|canary` и `namespace` добавляет ServiceMonitor (`podTargetLabels`), по ним canary сравнивается со stable. Метрики дрифта (`drift_*`, `model_roc_auc_*`, `drift_retrain_recommended`) публикует `drift-exporter`.

## Дашборды Grafana

Генерируются кодом (`make dashboards` -> `monitoring/grafana/dashboards/*.json`), в кластер попадают ConfigMap'ами с меткой `grafana_dashboard=1` (`kubectl apply -k monitoring/`), sidecar Grafana подхватывает их автоматически (папка «Credit Scoring»).

| Дашборд | Содержимое |
|---|---|
| **API** | RPS, доля 5xx, p50/p95/p99, готовые реплики, stable vs canary, решения по вариантам модели, shadow, кеш |
| **Infrastructure** | ноды Ready, CPU/память/throttling подов, реплики и HPA, CPU/память/сеть/диск нод |
| **Model and Drift** | доля дрейфующих признаков, PSI предсказаний и таргета, топ-10 признаков по PSI, ROC-AUC/F1, сдвиг калибровки, рекомендация переобучения, версии моделей |
| **Logs** | логи по уровням, ERROR по namespace, потоки ошибок и событий выкладки |

## Алерты

Правила Prometheus - `monitoring/prometheus/rules.yaml`, правила по логам - `monitoring/loki/rules.yaml`. У каждого алерта есть `severity`, ссылка `runbook_url` на раздел `docs/runbook.md`. Маршрутизация (`monitoring/helm/kube-prometheus-stack.values.yaml`): `critical` -> дежурные (повтор раз в час), `team=ml` -> чат ML-команды, `Watchdog` отбрасывается, при `CreditScoringApiDown` остальные алерты сервиса подавляются.

| Группа | Алерты |
|---|---|
| Доступность | `CreditScoringApiDown` (critical), `CreditScoringNotReady`, `CreditScoringPodRestarting` |
| SLO | `CreditScoringHighErrorRate` (5xx > 2%, critical), `CreditScoringHighLatency` (p95 > 250 мс), `CreditScoringNoTraffic`, `CanaryWorseThanStable` |
| Инфраструктура | `CreditScoringHighCpu`, `CreditScoringHighMemory`, `HpaMaxedOut`, `NodeNotReady`, `NodeDiskPressure` |
| Модель | `DataDriftDetected`, `PredictionDriftDetected`, `ConceptDriftDetected`, `ModelPerformanceDecay`, `RetrainRecommended`, `DriftMonitorStale`, `ShadowModelDisagreement`, `PredictionCacheLowHitRate` |
| Логи (Loki) | `ApiErrorLogsBurst`, `ModelLoadFailure`, `OutOfMemoryKilled`, `AuthOrS3AccessErrors` |

Для оповещений нужно создать Secret с токеном Telegram-бота и прописать `chat_id` в values (сейчас `0` - заглушка).

Проверено локально: YAML правил парсится, ConfigMap/PrometheusRule проходят `kubeconform`. **`promtool check rules` не запускался** (инструмент не удалось скачать), выражения PromQL проверены только на внимательное чтение; на живом Prometheus их стоит прогнать первым делом.

## Логи

Приложение пишет JSON в stdout (`ts`, `level`, `logger`, `msg`, а для запросов - `method`, `path`, `status`, `duration_ms`), Promtail делает `level` меткой Loki, остальное - structured metadata. Логи хранятся в Object Storage (lifecycle `logs_retention_days`), Loki ruler вычисляет алерты и отправляет их в Alertmanager.

## Локальный стенд

```bash
make model          # models/trained (dvc repro)
make up             # docker compose: API, frontend, Redis, drift-exporter, Prometheus, Grafana, Loki, Promtail, Alertmanager
python scripts/simulate_traffic.py --api-url http://localhost:8000 --scenario both -n 3000
open http://localhost:3000   # Grafana admin/admin; Prometheus :9090; Alertmanager :9093
```

Метки `namespace=credit-scoring-local`, `version=stable` проставляются в `monitoring/local/prometheus.yml`, поэтому дашборды и правила работают без изменений. `docker-compose.yml` проверен командой `docker compose config`, но стенд **не запускался** (Docker daemon в среде разработки был недоступен).
