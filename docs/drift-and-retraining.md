# Дрифт, A/B-тестирование и автоматическое переобучение

## Откуда берутся данные

Каждый `POST /predict` пишет в журнал (`src/serving/prediction_log.py`): `prediction_id`, признаки, вероятность, решение, версию модели и ветку A/B. Реальные метки приходят позже в `POST /feedback` (`prediction_id`, `actual_default`) - так же, как в кредитовании исход известен через месяцы. Журнал складывается в JSONL по дням (Object Storage или локальная папка) и не задерживает ответ (запись в фоне).

## Мониторинг дрифта (`src/monitoring/`)

Эталон - выборка из train (5000 строк) с предсказаниями текущей модели; хранится рядом с моделью (`models/trained/reference.csv`), поэтому после выкладки новой модели эталон меняется вместе с ней. Текущие данные - последние 5000 предсказаний за 7 дней. Расчёт на Evidently AI (API 0.7: `Report`, `ValueDrift(method="psi")`, `DriftedColumnsCount`, `ClassificationPreset`), HTML-отчёты сохраняются в `drift_report.html` / `performance_report.html`.

| Вид | Как определяется | Порог |
|---|---|---|
| **Data drift** | PSI каждого из 27 отслеживаемых признаков; доля признаков с PSI > 0.2 | доля > 20% |
| **Prediction drift** | PSI распределения предсказанных вероятностей | PSI > 0.2 |
| **Concept drift** | входы стабильны, но изменился таргет или калибровка (разрыв `mean(p) - mean(y)` относительно эталона) на размеченных данных | сдвиг > 0.08 |
| **Performance decay** | падение ROC-AUC на размеченных данных относительно эталона | ΔAUC > 0.03 |

Рекомендация переобучения (`triggers.retrain`) = data drift **или** prediction drift **или** concept drift **или** деградация. Минимальные объёмы: 200 строк текущего окна и 200 размеченных (иначе статус `insufficient_data` и ложных срабатываний нет). Concept drift фиксируется, только если нет data/prediction drift - так причина понятнее.

Проверка на синтетическом трафике (`scripts/simulate_traffic.py`, 3000 запросов, `make drift-demo`):

| Сценарий | PSI предсказаний | ROC-AUC (ΔAUC) | Решение |
|---|---:|---:|---|
| normal | 0.01 | 0.755 (-0.016) | дрифта нет, переобучение не нужно |
| covariate-drift | 1.85 | 0.673 (-0.098) | data drift (7 из 27 признаков) + prediction drift + деградация -> переобучение |
| concept-drift | 0.01 | 0.543 (-0.229) | concept drift + деградация -> переобучение |

Это тест на искусственных сдвигах, а не на реальных данных: он показывает, что детекторы различают типы дрифта и не срабатывают на нормальном трафике.

`drift-exporter` (`src/monitoring/drift_exporter.py`) каждые 15 минут пересчитывает отчёт, отдаёт gauge-метрики в Prometheus и выгружает `drift_summary.json` и HTML в `s3://<бакет мониторинга>/monitoring/drift/`.

## A/B-тестирование и shadow

* **A/B**: `CHALLENGER_MODEL_DIR` + `AB_CHALLENGER_SHARE` (например, 0.2). Ветка выбирается по `sha256(client_id)`, поэтому клиент стабильно попадает в одну группу; ветка видна в ответе (`variant`) и в метриках (`model_predictions_total{variant}`) и журнале предсказаний. Сравнение веток по метрикам качества - по размеченным данным из журнала.
* **Shadow**: `SHADOW_MODE=true` - challenger считает каждый запрос, ответ клиенту дают champion; расхождения решений идут в `shadow_decision_disagreement_total` (алерт `ShadowModelDisagreement`).
* **Seldon Core** (опционально): манифесты `deployment/seldon/` с champion/challenger 80/20 и shadow-предиктором на Triton. Не проверялись на кластере, ту же функциональность даёт сам API.

## Переобучение (Airflow, `scripts/orchestration/retraining_dag.py`)

```mermaid
flowchart LR
    A[check_data_drift] --> B{decide}
    B -- нет триггеров --> S[skip_retraining] --> Z[done]
    B -- триггер --> R[retrain_model<br/>pod: данные + обучение + ONNX + оптимизация]
    R --> V[validate_new_model<br/>quality gate]
    V -- прошёл --> D[deploy_canary_release<br/>GitHub model-release.yml]
    V -- не прошёл --> X((DAG падает, prod не затронут))
    D --> Z
```

**Триггеры** (`scripts/orchestration/retraining_logic.py`): сигнал мониторинга (`drift_summary.triggers.retrain`), накопление `min_new_labeled_rows` (5000) размеченных объектов (плановое дообучение по данным), ручной запуск с параметром `force_retrain`. DAG запускается по расписанию (понедельник 03:00); для реакции быстрее недели его можно триггерить из Alertmanager-webhook (`RetrainRecommended`) через REST API Airflow.

**Шаги**:

1. `retrain_model` (KubernetesPodOperator, образ trainer): `dvc pull` исходных данных, сборка выборок `prepare_retraining_data.py` (исходный train + 75% новых размеченных объектов, исходный test без изменений, свежие 25% - в `test_recent.csv`), обучение, ONNX, оптимизация, проверка конвертации; кандидат и выборки загружаются в `registry/candidates/<run_id>/`. Champion не трогается.
2. `validate_new_model`: quality gate `validate_candidate.py`. Кандидат проходит, если ROC-AUC на свежих данных не ниже champion + `min_improvement` и на исходном тесте не упал больше чем на `max_regression` (0.01). Отчёт сохраняется в реестре и при провале; при провале DAG завершается ошибкой и выкладка не запускается.
3. `deploy_canary_release`: запуск `model-release.yml`: сборка образа с кандидатом, Trivy, canary-выкладка с автоматическим откатом, и **только после успеха** кандидат копируется в `registry/champion` (прежний champion архивируется в `registry/history/`); drift-exporter переключается на эталон новой модели.

Проверено: логика решений и quality gate покрыты тестами (`tests/test_retraining.py`), DAG парсится в Airflow 2.10.5 (`tests/test_dag.py`, job `dag-parse` в CI), цепочка `simulate_traffic -> prepare_retraining_data -> train -> validate_candidate` выполнена локально на синтетическом concept drift. В этом прогоне quality gate **отклонил** кандидата (на свежих данных AUC 0.587 против 0.588 у champion): в синтетическом concept drift метки случайны, обучаться нечему - то есть gate защищает production от бесполезного релиза. **Сам DAG в работающем Airflow и поды в кластере не запускались.**

## Установка Airflow

`deployment/airflow/`: `rbac.yaml` (namespace `ml-pipeline`, права на создание подов, NetworkPolicy), `secrets.example.yaml` (доступ подов к Object Storage), `helm-values.yaml` (официальный chart, KubernetesExecutor, git-sync репозитория). Переменные Airflow: `trainer_image`, `predictions_source`, `models_bucket`, `github_repo`; токен GitHub - Connection `github_actions`.

## Дополнительно: кеширование и масштабирование

* **Redis-кеш предсказаний** (`components/redis`, `src/serving/cache.py`): ключ - хеш признаков и версии модели, TTL 1 час, таймаут 0.2 с; при недоступности Redis API работает без кеша.
* **Автомасштабирование**: HPA по CPU/памяти (`base/hpa.yaml`), автоскейл node group в Terraform (`cpu_min_nodes..cpu_max_nodes`).
* **Geo-репликация**: не реализована (один регион `ru-central1`, ноды в 2-3 зонах). Бакеты Object Storage можно реплицировать, но это вне рамок работы.
