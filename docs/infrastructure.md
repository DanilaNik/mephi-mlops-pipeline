# Инфраструктура как код (Terraform, Yandex Cloud)

Каталог `infrastructure/`:

```
infrastructure/
├── bootstrap/            # бакет для remote state, сервисный аккаунт, таблица блокировок в YDB (запуск один раз)
├── modules/
│   ├── network/          # VPC, подсети по зонам, NAT-шлюз, security groups
│   ├── kubernetes/       # Managed Kubernetes, KMS, node groups CPU / GPU, сервисные аккаунты
│   ├── storage/          # Object Storage (бакеты), Container Registry, сервисные аккаунты и ключи
│   ├── monitoring/       # Helm: kube-prometheus-stack, Loki, Promtail
│   └── addons/           # Helm: ingress-nginx, NVIDIA device plugin, Istio
├── environments/
│   ├── staging/          # зоны a,b; зональный мастер; preemptible-узлы; без GPU и Istio
│   └── production/       # зоны a,b,d; региональный мастер; GPU и Istio включены
└── scripts/              # init-backend.sh, deploy.sh
```

`terraform validate` проходит для всех окружений и bootstrap локально (`make tf-validate`). В первом прогоне GitHub Actions шаг Terraform упал из-за action `setup-terraform@v3` на Node 24; в workflow теперь стоит `v4`. **`terraform apply` в реальном облаке в рамках работы не выполнялся** (нет облачного аккаунта с квотами), поэтому модули проверены статически; при первом запуске возможны правки значений (квоты, версии платформ).

## Модули

### network
* VPC и по одной подсети на зону (`/24` из `vpc_cidr`), NAT-шлюз и таблица маршрутов: ноды без публичных IP ходят в интернет (образы, Object Storage) только через NAT.
* Security groups:
  * `k8s_master`: 443 (kubectl, CI) только из `master_allowed_cidrs`; 6443 только из VPC (узлы); health-check балансировщика;
  * `k8s_nodes`: трафик внутри группы, от мастера, NodePort 30000-32767 только от health-check'ов балансировщика и из VPC, ICMP из VPC; SSH на узлы закрыт (доступ - `kubectl debug`); исходящий трафик идёт через NAT;
  * `ingress`: 80/443 из `ingress_allowed_cidrs`.
* Сетевые политики Kubernetes (Calico, `network_policy_provider = CALICO` на кластере) описаны в `deployment/kubernetes/base/networkpolicy.yaml`: default-deny, затем явные разрешения (ingress-controller -> API, Prometheus -> /metrics, API -> Redis, DNS, Object Storage).

### kubernetes
* Кластер с релизным каналом, окном обслуживания, KMS-шифрованием секретов, зональный или региональный мастер (`regional_master`).
* Node group **CPU** на каждую зону: `standard-v3`, автомасштабирование `cpu_min_nodes..cpu_max_nodes` (production 2-6 нод на 4 vCPU / 8 ГБ), опционально preemptible (staging).
* Node group **GPU** (`gpu-standard-v1`): включается `enable_gpu`, taint `nvidia.com/gpu=true:NoSchedule`, чтобы на дорогие узлы не попадали обычные поды. Для этой модели GPU не рекомендуется (см. `docs/benchmarks.md`).
* Сервисные аккаунты: кластера (`k8s.clusters.agent`, `vpc.publicAdmin`, `load-balancer.admin`; на ключ KMS - `kms.keys.encrypterDecrypter`) и узлов (`container-registry.images.puller`, `logging.writer`, `monitoring.editor`) - роли выданы на каталог, не на облако.

### storage
Бакеты (имя `<prefix>-<env>-<назначение>-<случайный суффикс>`, версионирование, шифрование KMS):

| Назначение | Что хранится |
|---|---|
| `dvc` | данные и артефакты DVC (remote `yos`) |
| `mlflow` | артефакты MLflow |
| `models` | реестр моделей (`registry/champion`, `registry/candidates/<run>`, `registry/history`) |
| `monitoring` | журнал предсказаний и feedback, отчёты Evidently |
| `loki` | чанки логов Loki (lifecycle: удаление через `logs_retention_days`) |

Дополнительно: Container Registry, сервисный аккаунт приложения (доступ к бакетам, статический ключ) и CI-аккаунт (push образов). Ключи выводятся в `terraform output` как sensitive.

### monitoring и addons
Helm-релизы ставятся тем же `apply`: kube-prometheus-stack (values из `monitoring/helm/`), Loki (SingleBinary, хранилище - Object Storage), Promtail, ingress-nginx, NVIDIA device plugin (если GPU), Istio base/istiod/ingress (если `enable_istio`).

## Remote state

Состояние хранится в Object Storage, блокировки - в YDB (Document API, совместимо с DynamoDB). Один раз:

```bash
export YC_TOKEN=$(yc iam create-token)         # либо YC_SERVICE_ACCOUNT_KEY_FILE=...
export TF_VAR_cloud_id=<cloud> TF_VAR_folder_id=<folder> TF_VAR_bucket_suffix=<4-6 символов>
infrastructure/scripts/init-backend.sh         # bootstrap + backend.hcl для staging и production
```

`backend.hcl` содержит ключи и лежит в `.gitignore`.

## Развёртывание окружения

```bash
cd infrastructure/environments/staging
cp terraform.tfvars.example terraform.tfvars   # cloud_id, folder_id, master_allowed_cidrs
export TF_VAR_grafana_admin_password='...'
../../scripts/deploy.sh staging plan
../../scripts/deploy.sh staging apply          # шаг 1: network+kubernetes+storage, шаг 2: Helm-компоненты
terraform output                               # cluster_id, get_credentials, bucket_names, ключи
```

Apply разбит на два шага, потому что провайдеру Helm нужен уже существующий кластер. Затем:

```bash
$(terraform output -raw get_credentials)       # yc managed-kubernetes cluster get-credentials ...
kubectl apply -k ../../../monitoring           # правила алертов и дашборды (docs/monitoring.md)
```

Дальнейшие шаги - `docs/deployment.md`. Те же операции доступны из GitHub Actions (`.github/workflows/terraform.yml`: plan на каждый PR, apply вручную).

## Стоимость и безопасность

* Staging дешевле production: зональный мастер, preemptible CPU-узлы, без GPU/Istio.
* Всегда ограничивайте `master_allowed_cidrs` конкретными адресами; значение по умолчанию намеренно не задано.
* GPU-группу и региональный мастер включайте только при необходимости: основная статья расходов.
* `terraform destroy` в staging удаляет всё, кроме бакета state.
