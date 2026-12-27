# Промышленное развёртывание кредитной скоринговой системы (MLOps)

Курсовой проект по дисциплине «Автоматизация процессов доставки и развертывания моделей машинного обучения» (МИФИ, 3 семестр). Предсказание дефолта по кредитной карте (датасет UCI Credit Card) с полным циклом: нейросеть -> ONNX -> контейнеры -> Terraform/Kubernetes в Yandex Cloud -> CI/CD -> мониторинг -> детекция дрифта -> автоматическое переобучение.

Проект развивает [mephi-mlops](https://github.com/DanilaNik/mephi-mlops) (подготовка данных, валидация, sklearn-модель) предыдущего семестра.

## Архитектура

```mermaid
flowchart LR
    U((Клиент)) --> ING[Ingress / Istio]
    ING --> FE[frontend]
    ING --> API["API (FastAPI + ONNX Runtime)"]
    API --> RD[(Redis)]
    API -- журнал предсказаний --> OS[(Object Storage)]
    OS --> DR[drift-exporter / Evidently]
    API & DR --> PR[Prometheus] --> GR[Grafana]
    PR --> AM[Alertmanager] --> TG((Telegram))
    API -. логи .-> LK[Loki] --> GR
    DR -- рекомендация --> AF[Airflow DAG] --> TR[переобучение + quality gate]
    TR --> GH[GitHub Actions: canary-релиз]
    GH --> API
```

Подробнее: [docs/architecture.md](docs/architecture.md).

## Структура репозитория

```
.
├── src/
│   ├── nn/               # CreditNet, обучение, экспорт в ONNX, квантизация, pruning
│   ├── serving/          # numpy-препроцессинг, реестр моделей (A/B, shadow), метрики, журнал, кеш
│   ├── api/              # FastAPI-приложение
│   ├── monitoring/       # Evidently: дрифт, деградация; экспортёр для Prometheus
│   ├── data/, features/, models/   # подготовка данных, признаки, метрики (из прошлого проекта)
├── scripts/
│   ├── model_training/   # train_models, onnx_conversion, validate_onnx, optimize_model,
│   │                     # prepare_retraining_data, validate_candidate, model_store
│   ├── benchmark/        # benchmark_inference (torch/ONNX/INT8/pruned), load_test (HTTP)
│   ├── orchestration/    # Airflow DAG переобучения
│   ├── deploy/           # canary / blue-green / rollback / smoke-test (bash)
│   └── simulate_traffic.py
├── infrastructure/       # Terraform: modules/{network,kubernetes,storage,monitoring,addons}, environments, bootstrap
├── deployment/
│   ├── docker/           # Dockerfile.{backend,frontend,monitoring,trainer,deployer}
│   ├── kubernetes/       # Kustomize: base, components, overlays/{staging,production}
│   ├── istio/            # Gateway, DestinationRule, VirtualService (canary)
│   ├── airflow/          # RBAC, секреты, helm values
│   └── seldon/           # опциональные манифесты Seldon Core
├── monitoring/           # Prometheus/Loki правила, Grafana-дашборды (генератор), helm values, локальный стенд
├── .github/workflows/    # build-and-test, deploy-staging, deploy-production, canary-release, rollback, model-release, terraform
├── docs/                 # документация (см. ниже)
├── frontend/             # статическая страница для демонстрации
├── dvc.yaml, params.yaml # воспроизводимый пайплайн и гиперпараметры
├── docker-compose.yml, Makefile
└── tests/                # 120+ тестов
```

## Быстрый старт (локально)

Нужны Python 3.11, `dvc`, при желании Docker.

```bash
python -m venv .venv && source .venv/bin/activate
make install                   # зависимости (torch CPU, onnxruntime, evidently, ...)
make model                     # dvc repro: валидация данных -> prepare -> обучение -> ONNX -> оптимизация -> проверка
make test                      # pytest
make serve                     # API на http://localhost:8000 (docs: /docs)

curl -s localhost:8000/predict -H 'Content-Type: application/json' -d '{
  "LIMIT_BAL": 50000, "SEX": 2, "EDUCATION": 2, "MARRIAGE": 1, "AGE": 35,
  "PAY_1": 0, "PAY_2": 0, "PAY_3": 0, "PAY_4": 0, "PAY_5": 0, "PAY_6": 0,
  "BILL_AMT1": 20000, "BILL_AMT2": 19000, "BILL_AMT3": 18000, "BILL_AMT4": 17000, "BILL_AMT5": 16000, "BILL_AMT6": 15000,
  "PAY_AMT1": 1500, "PAY_AMT2": 1500, "PAY_AMT3": 1500, "PAY_AMT4": 1500, "PAY_AMT5": 1500, "PAY_AMT6": 1500}'

make benchmark                 # torch vs ONNX vs INT8 vs pruned
make load-test                 # нагрузочный тест API (1/2/4 воркера)
make drift-demo                # дрифт на синтетическом трафике
make up                        # полный стенд: API, frontend, Redis, Prometheus, Grafana, Loki (docker compose)
```

Исходные данные версионируются DVC (`data/raw/*.dvc`, remote `yos` - Object Storage). Без доступа к хранилищу положите `UCI_Credit_Card.csv` в `data/raw/` (скачивается скриптом: `python -m src.data.make_dataset data/raw/UCI_Credit_Card.csv data/processed --download`); маленькая выборка для тестов и CI лежит в репозитории (`data/sample`).

## Соответствие заданию

| Этап | Что сделано | Где |
|---|---|---|
| 1. Подготовка модели (5) | нейросеть `CreditNet`; конвертация в ONNX и скрипт валидации; бенчмарк CPU torch vs ONNX; INT8-квантизация и structured pruning с метриками до/после; нагрузочное тестирование API; выбор конфигурации; отчёт | `src/nn`, `scripts/model_training`, `scripts/benchmark`, [docs/benchmarks.md](docs/benchmarks.md), `reports/` |
| 2. Облачная инфраструктура (7) | Terraform-модули network, kubernetes, storage, monitoring (+addons); node groups CPU/GPU; security groups и NetworkPolicy; remote state в Object Storage с блокировками; окружения staging и production | [infrastructure/](infrastructure/), [docs/infrastructure.md](docs/infrastructure.md) |
| 3. Контейнеризация и K8s (8) | multi-stage Dockerfile-ы, отдельные frontend/backend, DVC в образе; rolling update, ConfigMap/Secret, Service+Ingress, HPA, PDB, пробы | [deployment/](deployment/), [docs/deployment.md](docs/deployment.md) |
| 4. CI/CD (5) | build -> test -> deploy -> monitor, сканирование безопасности, автодеплой на staging, production с подтверждением; canary и blue-green через Istio; автооткат | [.github/workflows/](.github/workflows/), [docs/cicd.md](docs/cicd.md) |
| 5. Мониторинг (8) | Prometheus + Grafana (4 дашборда как код), Loki + Promtail, алерты по метрикам и логам, runbook | [monitoring/](monitoring/), [docs/monitoring.md](docs/monitoring.md), [docs/runbook.md](docs/runbook.md) |
| 6. Дрифт (7) | Evidently: data / prediction / concept drift, деградация; A/B и shadow в API; опционально Seldon | `src/monitoring`, [docs/drift-and-retraining.md](docs/drift-and-retraining.md) |
| 7. Автоматизация (5) | Airflow DAG: триггеры по дрифту и данным, переобучение, quality gate, canary-выкладка; Redis-кеш; автомасштабирование (HPA и node groups) | `scripts/orchestration`, `deployment/airflow` |
| Документация (5) | README, архитектура, инфраструктура, развёртывание, CI/CD, мониторинг, дрифт, runbook | этот файл и `docs/` |

## Ключевые результаты

* ONNX-модель совпадает с PyTorch (max abs diff 1.9e-07, 100% совпадение решений), ROC-AUC 0.771 (baseline HistGradientBoosting - 0.780).
* ONNX Runtime быстрее PyTorch примерно в 4.7 раза на одиночном запросе; **numpy-препроцессинг в 46 раз быстрее sklearn** (3.5 -> 0.08 мс) - главная оптимизация.
* Pruning уменьшает модель в 3 раза без потери качества; INT8 на такой маленькой сети **не ускоряет** (x0.85), только уменьшает файл.
* API: ~2.5 тыс. RPS на один воркер, p50 0.6 мс; масштабируется почти линейно. GPU для модели в 16 тыс. параметров не нужен.
* Детекторы дрифта различают сценарии: нормальный трафик - без срабатываний; covariate drift -> data+prediction drift; concept drift -> concept drift и деградация.

## Что проверено, а что нет

Честно про границы проверки (подробности в соответствующих документах):

| Проверено выполнением | Проверено только статически | Не проверялось |
|---|---|---|
| Обучение, ONNX, квантизация, pruning, бенчмарки, нагрузочные тесты (на ноутбуке) | `terraform validate` всех модулей и окружений | `terraform apply` в Yandex Cloud, реальные нода-группы и квоты |
| Тесты (pytest), e2e-цепочка CI на sample-данных | `kustomize build` + `kubeconform` всех манифестов | запуск в живом Kubernetes, Istio-canary, HPA |
| Drift-мониторинг на симуляциях, цепочка переобучения до quality gate | `actionlint` workflow-файлов, `bash -n` скриптов | push образов в реестр и деплой в кластер |
| GitHub Actions: lint, pytest, разбор DAG, security и проверка Terraform/Kubernetes прошли; пять образов собрались | `terraform validate`, Trivy config и shellcheck | повторный прогон Actions после правок Dockerfile |
| Локальная сборка пяти образов, Trivy image scan и smoke API | `docker compose config` | полный `docker compose` стенд |
| | YAML правил Prometheus/Loki | `promtool check rules`, PromQL на живом Prometheus |
| | | Измерения на GPU и на облачных CPU-инстансах; Seldon; geo-репликация |

Плейсхолдеры, которые нужно заменить при реальном развёртывании: `scoring.example.com`, `REGISTRY_ID`, имена бакетов (суффикс создаёт Terraform), `chat_id` Telegram, пароли Grafana/Airflow.

## Документация

* [Архитектура](docs/architecture.md)
* [Модель, оптимизация, бенчмарки](docs/benchmarks.md)
* [Инфраструктура (Terraform)](docs/infrastructure.md)
* [Контейнеры и Kubernetes, canary](docs/deployment.md)
* [CI/CD](docs/cicd.md)
* [Мониторинг и логи](docs/monitoring.md)
* [Дрифт, A/B, переобучение](docs/drift-and-retraining.md)
* [Runbook](docs/runbook.md)
