# CI/CD (GitHub Actions)

Конвейер: **build -> test -> deploy -> monitor**, плюс проверки безопасности, canary-релизы, откат и выкладка моделей.

```mermaid
flowchart LR
    PR[Pull request / push] --> L[lint: black, flake8]
    PR --> T[test: pytest, GE, e2e на sample: train -> ONNX -> optimize -> validate]
    PR --> D[dag-parse: Airflow DagBag]
    PR --> S[security: pip-audit, Trivy config/secret, tfsec]
    PR --> I[IaC: terraform validate, kubeconform, hadolint, shellcheck]
    L & T & D & S & I --> B[build 5 образов + Trivy image scan + smoke API]
    B -->|main| P[push в Yandex Container Registry :sha]
    P --> DS[deploy-staging: rolling update]
    DS --> SM[smoke test]
    SM --> M[monitor: 5 мин метрик Prometheus]
    M -->|ошибки| RB1[автоматический rollback]
    M -->|ok| APR{{approval environment production}}
    APR --> DP[deploy-production: rolling / canary-release: canary, blue-green]
    DP --> M2[monitor 10 мин]
    M2 -->|ошибки| RB2[автоматический rollback]
```

## Workflows

| Файл | Триггер | Что делает |
|---|---|---|
| `build-and-test.yml` | push в `main`, теги `v*`, PR | lint, тесты, e2e пайплайн модели на выборке, парсинг DAG, сканирование безопасности, валидация Terraform/K8s/Dockerfile, сборка и push 5 образов |
| `deploy-staging.yml` | успешный `Build and Test` на `main`, вручную | rolling update на staging, smoke-тест, наблюдение 5 минут, откат при проблемах |
| `deploy-production.yml` | вручную с тегом образа, теги `v*` | выкладка в production после approval, smoke, наблюдение 10 минут, откат |
| `canary-release.yml` | вручную; вызывается из `model-release.yml` | Istio canary (10/25/50/100%) или blue-green с проверкой метрик и автооткатом |
| `rollback.yml` | вручную | откат окружения к ревизии или образу; smoke после отката |
| `model-release.yml` | вручную; запускается Airflow DAG | образ с моделью-кандидатом -> canary -> promote в champion |
| `terraform.yml` | PR в `infrastructure/**`, вручную | `init/validate/plan`; `apply` только вручную |

### Безопасность в пайплайне

* **Зависимости**: `pip-audit` по `requirements-*.txt`.
* **Секреты в коде**: Trivy `scanners: secret` по репозиторию (падает при находке).
* **IaC и конфигурации**: Trivy `config` (Terraform, Kubernetes, Dockerfile; HIGH/CRITICAL), tfsec, hadolint, shellcheck.
* **Образы**: Trivy `image` по каждому образу, падение при HIGH/CRITICAL с доступным исправлением, до push в реестр.
* Ключи DVC передаются в сборку BuildKit-secret'ами, в слои образа не попадают. Права workflow по умолчанию `contents: read`.
* Production защищён **environment `production`** (обязательные ревьюеры), staging - `staging`.

### Тестовые данные в CI

Полный датасет хранится в DVC. CI на каждом прогоне обучает модель на выборке из репозитория (`data/sample`), конвертирует в ONNX, оптимизирует и валидирует конвертацию; тот же артефакт используется для сборки образа в PR (`MODEL_SOURCE=local`). Для `main` можно включить сборку с настоящей моделью из DVC (`USE_DVC_MODEL=true`).

## Настройка репозитория

**Environments** (Settings -> Environments): `staging`, `production` (Required reviewers, ветка `main`).

**Secrets**

| Имя | Назначение |
|---|---|
| `YC_SA_JSON_KEY` | авторизованный ключ CI-сервисного аккаунта (push в реестр); `terraform output ci_service_account_id` |
| `KUBECONFIG_STAGING`, `KUBECONFIG_PRODUCTION` | kubeconfig в base64 с токеном сервисного аккаунта Kubernetes (не `yc`-exec-плагином) |
| `STAGING_APP_S3_*`, `PRODUCTION_APP_S3_*` (`_ACCESS_KEY`, `_SECRET_KEY`) | ключи приложения к Object Storage (`terraform output app_s3_access_key`) |
| `STAGING_REDIS_PASSWORD`, `PRODUCTION_REDIS_PASSWORD` | пароль Redis |
| `DVC_AWS_ACCESS_KEY_ID`, `DVC_AWS_SECRET_ACCESS_KEY` | доступ к DVC-хранилищу при сборке образов |
| `MODELS_S3_ACCESS_KEY`, `MODELS_S3_SECRET_KEY` | доступ к реестру моделей (`model-release.yml`) |
| `YC_TERRAFORM_SA_KEY`, `TFSTATE_ACCESS_KEY`, `TFSTATE_SECRET_KEY`, `GRAFANA_ADMIN_PASSWORD` | `terraform.yml` |

**Variables**

| Имя | Пример |
|---|---|
| `YC_REGISTRY_ID` | id реестра (из `terraform output registry_url`) |
| `APP_DOMAIN` | `scoring.example.com` (staging - `staging.<домен>`) |
| `MONITORING_BUCKET` | бакет мониторинга с суффиксом (`terraform output bucket_names`) |
| `USE_DVC_MODEL`, `DVC_REMOTE_URL` | брать ли модель из DVC при сборке на `main` |
| `YC_CLOUD_ID`, `YC_FOLDER_ID`, `TFSTATE_BUCKET`, `TFSTATE_DYNAMODB_ENDPOINT`, `MASTER_ALLOWED_CIDRS` (HCL-список, например `["1.2.3.4/32"]`) | `terraform.yml` |

Если `YC_REGISTRY_ID` не задана, образы собираются и сканируются, но не публикуются (удобно для форков и первых запусков).

## Откат

1. **Автоматический**: staging/production - при падении rollout, smoke-теста или метрик после выкладки выполняется `scripts/deploy/rollback.sh` (`kubectl rollout undo`); canary - возврат веса на stable и удаление canary-Deployment.
2. **Ручной**: workflow `Rollback` (окружение + ревизия или образ). Откат модели - это откат образа на тег с прежней моделью (`model-<run_id>` либо sha), прежние champion лежат в `registry/history/<версия>/`.

## Проверка

Все workflow-файлы проверены линтером `actionlint` без замечаний. На `main` уже были два прогона. Во втором прошли lint, pytest с пайплайном модели, разбор Airflow DAG, security и проверка Terraform/Kubernetes; пять образов собрались. Job API, frontend, drift и deployer остановились на Trivy image scan: в базовых образах были HIGH с уже вышедшим исправлением. Trainer этот scan прошёл. После правок Dockerfile все пять образов собраны локально для `linux/amd64`, и Trivy 0.70 с теми же порогами, что в CI, не нашёл HIGH/CRITICAL с доступным исправлением. Smoke API на этом образе прошёл. Повторный прогон GitHub Actions будет после следующего push. Push в реестр начнётся только когда задана переменная `YC_REGISTRY_ID`.
