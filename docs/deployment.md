# Развёртывание в Kubernetes

## Образы (`deployment/docker/`)

| Файл | Образ | Назначение |
|---|---|---|
| `Dockerfile.backend` | `credit-scoring-api` | FastAPI + ONNX Runtime; без torch/pandas/sklearn/DVC; non-root (uid 10001), HEALTHCHECK |
| `Dockerfile.frontend` | `credit-scoring-frontend` | статическая страница за `nginx/nginx-unprivileged` |
| `Dockerfile.monitoring` | `credit-scoring-drift` | экспортёр дрифта (Evidently) + эталон модели |
| `Dockerfile.trainer` | `credit-scoring-trainer` | torch CPU, DVC, MLflow-клиент: переобучение и бенчмарки (Airflow) |
| `Dockerfile.deployer` | `credit-scoring-deployer` | kubectl + скрипты `scripts/deploy` |

Backend и drift собираются в несколько стадий: `builder` (колёса зависимостей) -> `dvc` (DVC достаёт модель из хранилища, ключи передаются BuildKit-secret'ами и не попадают в слои) -> `runtime` (только то, что нужно для работы). Источник модели выбирается аргументом `MODEL_SOURCE=dvc|local` (`local` - для разработки и PR). Frontend и backend - **отдельные образы**.

> После правок базовых образов все пять Dockerfile собраны локально, в том числе для `linux/amd64`. Trivy 0.70 не нашёл HIGH/CRITICAL с доступным исправлением, API ответил на smoke-тест, frontend отдал `/healthz`. hadolint в CI проверяет backend; остальные Dockerfile проходят `trivy config`. Полный локальный стенд `docker compose` в этой проверке не поднимался.

## Kubernetes-манифесты (`deployment/kubernetes/`, Kustomize)

```
base/                  namespace, ServiceAccount, ConfigMap, Deployment API и frontend, Service, Ingress, HPA, PDB, NetworkPolicy
components/redis/      кеш предсказаний (опционально)
components/observability/  ServiceMonitor, drift-exporter
overlays/staging|production/
```

Что реализовано:

* **Rolling update**: `maxSurge: 1`, `maxUnavailable: 0` - во время выкладки доступность не падает; `startupProbe`/`readinessProbe` не пускают трафик на под, пока не загружена модель; `preStop` и `terminationGracePeriodSeconds` для корректного завершения.
* **ConfigMap / Secret**: настройки (`ONNX_FILE`, `AB_CHALLENGER_SHARE`, бакеты, endpoint) - в ConfigMap; ключи и пароль Redis - в Secret `credit-scoring-secrets`, который создаёт `scripts/deploy/create_secrets.sh` из переменных окружения/секретов CI. `base/secret.example.yaml` - только шаблон.
* **Service + Ingress** (ingress-nginx, TLS через cert-manager): `/` -> frontend, `/api` -> backend (с rewrite).
* Безопасность подов: Pod Security Standards `restricted`, `runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `drop: ALL`; NetworkPolicy default-deny.
* Надёжность: HPA (CPU 60%/память 80%), PodDisruptionBudget, `topologySpreadConstraints` по зонам.

Манифесты проверяются `kustomize build` + `kubeconform -strict` (25 ресурсов в overlay, ошибок нет; схемы CRD ServiceMonitor подключены в CI из каталога datreeio, локально они пропускаются) в CI и локально; **на живом кластере не запускались**.

## Порядок первого развёртывания

1. Инфраструктура: `docs/infrastructure.md`.
2. Домен и бакеты. В репозитории стоят плейсхолдеры: `scoring.example.com`, `REGISTRY_ID`, имена бакетов без суффикса. Замените:
   ```bash
   grep -rl scoring.example.com deployment | xargs sed -i '' 's/scoring.example.com/<ваш домен>/g'
   # ID реестра: terraform output registry_url  -> cr.yandex/<id>; задать как GitHub variable YC_REGISTRY_ID
   # бакет мониторинга: terraform output bucket_names -> GitHub variable MONITORING_BUCKET
   ```
3. Секреты приложения:
   ```bash
   NAMESPACE=credit-scoring-staging AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... REDIS_PASSWORD=... \
     scripts/deploy/create_secrets.sh
   ```
4. Выкладка вручную (или через CI, см. `docs/cicd.md`):
   ```bash
   cd deployment/kubernetes/overlays/staging
   kustomize edit set image credit-scoring-api=cr.yandex/<id>/credit-scoring-api:<sha>
   kubectl apply -k . && kubectl -n credit-scoring-staging rollout status deploy/credit-scoring-api
   scripts/deploy/smoke_test.sh https://staging.<домен>/api
   ```
5. Мониторинг: `kubectl apply -k monitoring/`.

## Canary и blue-green (Istio, `deployment/istio/`)

Включается в production (`enable_istio = true`). Gateway, `DestinationRule` (подсети `stable`/`canary` по метке `version`) и `VirtualService` (веса `100/0`; заголовок `x-canary: always` отправляет запрос в canary для ручной проверки).

`scripts/deploy/canary_rollout.sh --strategy canary|blue-green --image <image>`:

* **canary**: создаётся `credit-scoring-api-canary` (копия stable с новым образом), веса меняются 10 -> 25 -> 50 -> 100%. На каждом шаге выдерживается пауза (`STEP_SECONDS`) и запрашиваются метрики из Prometheus: доля 5xx и p95 canary не выше порогов (`MAX_ERROR_RATE=0.01`, `MAX_P95_SECONDS=0.25`). При провале - автоматический откат (вес stable = 100%, canary удаляется). После 100% образ обновляется и в основном Deployment.
* **blue-green**: поднимается полный набор реплик новой версии, проверяется через `x-canary`, затем трафик переключается одним шагом; прежняя версия остаётся нетронутой до окончания наблюдения, откат мгновенный.
* **Rollback**: `scripts/deploy/rollback.sh [--to-revision N | --image <img>]` либо workflow «Rollback».

Скрипты проверены синтаксически (`bash -n`) и логика построения canary-Deployment - на выводе `kubectl` без кластера; прогон на реальном Istio не выполнялся.

## A/B и shadow без Istio

В самом API: `AB_CHALLENGER_SHARE=0.2` и `CHALLENGER_MODEL_DIR` отправляют 20% клиентов (по хешу `client_id`, поэтому один клиент всегда попадает в одну ветку) на challenger; `SHADOW_MODE=true` считает предсказание shadow-модели для каждого запроса, не влияя на ответ, и пишет расхождения в метрики. Опциональные манифесты Seldon Core - `deployment/seldon/` (не проверялись на кластере).
