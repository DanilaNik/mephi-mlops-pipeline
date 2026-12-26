# Архитектура

Система скоринга кредитных клиентов (датасет UCI Credit Card, предсказание дефолта в следующем месяце) с полным MLOps-циклом: данные и модель версионируются, сервис выкладывается автоматически, качество модели наблюдается и при деградации модель переобучается и выкатывается постепенно.

## Общая схема

```mermaid
flowchart TB
    subgraph Dev[Разработка]
        GIT[(GitHub: код, params.yaml, dvc.lock)]
        DVC[(DVC remote: Object Storage)]
    end
    subgraph CI[GitHub Actions]
        BT[build-and-test] --> REG[(Container Registry)]
        BT --> DS[deploy-staging] --> DP[deploy-production / canary-release]
    end
    subgraph YC[Yandex Cloud: Managed Kubernetes]
        ING[ingress-nginx / Istio gateway]
        subgraph APP[credit-scoring-*]
            FE[frontend nginx]
            API[API: FastAPI + ONNX Runtime]
            RD[(Redis cache)]
            DR[drift-exporter: Evidently]
        end
        subgraph MON[monitoring]
            PR[Prometheus + Alertmanager]
            GR[Grafana]
            LK[Loki + Promtail]
        end
        subgraph ML[ml-pipeline]
            AF[Airflow: retraining DAG]
            TR[trainer pods]
        end
    end
    OS[(Object Storage: dvc, models, monitoring, loki)]
    User((Клиент / банк)) --> ING --> FE & API
    API --> RD
    API -- журнал предсказаний --> OS
    OS --> DR --> PR
    API --> PR
    PR --> GR
    API -. stdout .-> LK --> GR
    PR -- алерты --> TG((Telegram))
    GIT --> BT
    DVC --> BT
    AF --> TR --> OS
    AF -- workflow_dispatch --> BT
    DP --> YC
```

## Жизненный цикл модели

```mermaid
flowchart LR
    D[(Данные в DVC)] --> TRN[обучение PyTorch<br/>MLflow]
    TRN --> ONNX[конвертация в ONNX<br/>+ валидация]
    ONNX --> OPT[INT8 / pruning<br/>+ метрики до/после]
    OPT --> IMG[образ API с моделью]
    IMG --> STG[staging: rolling update]
    STG --> CAN[production: canary 10-25-50-100%]
    CAN --> LIVE[champion]
    LIVE --> LOG[журнал предсказаний + feedback]
    LOG --> DRF[Evidently: data / prediction / concept drift, decay]
    DRF -->|триггер| RT[Airflow: переобучение + quality gate]
    RT --> ONNX
```

## Компоненты

| Слой | Решение | Почему |
|---|---|---|
| Модель | PyTorch MLP -> ONNX Runtime | ONNX примерно в 4.7 раза быстрее PyTorch на одиночном запросе, образ без torch |
| Препроцессинг | numpy-реализация преобразований sklearn (JSON-параметры) | sklearn давал 3.5 мс на запрос, numpy - 0.08 мс; образ без pandas/sklearn |
| API | FastAPI, Pydantic-валидация, Prometheus, JSON-логи | `/ready` и `/health` для проб, метрики и логи из коробки |
| Данные и модели | DVC + Object Storage (YC), MLflow | воспроизводимый пайплайн `dvc repro`, модель привязана к коммиту |
| IaC | Terraform, remote state в Object Storage + блокировки в YDB | окружения staging/production из одних модулей |
| Оркестрация | Managed Kubernetes, Kustomize (base + overlays) | различия окружений - патчи, а не копии манифестов |
| Релизы | rolling update, Istio canary / blue-green, автооткат | плавная выкладка с проверкой метрик |
| Мониторинг | Prometheus, Grafana, Alertmanager, Loki | стандартный стек, дашборды и правила хранятся в git |
| Дрифт | Evidently AI + собственные решающие правила | детекторы из библиотеки, пороги и логика триггера - наши |
| Переобучение | Airflow + KubernetesPodOperator + quality gate | расписание и триггеры, тяжёлые задачи в отдельных подах |

## Безопасность

* Сеть: приватные подсети с NAT, security groups (SSH закрыт, API кластера - по allow-list), NetworkPolicy default-deny.
* Контейнеры: non-root, read-only root fs, `capabilities: drop ALL`, Pod Security `restricted`, multi-stage образы без компиляторов и DVC в runtime.
* Секреты: Kubernetes Secret (шифрование KMS), в Git только `*.example.yaml`; в CI - GitHub Secrets, DVC-ключи через BuildKit secrets; реестр, бакеты и аккаунты - по минимально необходимым ролям.
* Supply chain: сканирование зависимостей, образов, IaC и секретов в CI; образы тегируются git sha.

## Принятые решения и компромиссы

1. **Модель маленькая, поэтому узкое место - не она.** После оптимизации сервис ограничен HTTP/JSON-обработкой (~2.5 тыс. RPS на ядро), а не вычислениями. Квантизация и pruning сохранены в пайплайне как требование и как инструмент для более крупных моделей, но по умолчанию используется FP32.
2. **GPU предусмотрен инфраструктурно, но не рекомендуется** (`docs/benchmarks.md`).
3. **Модель вшита в образ.** Версия API и модели неразделимы: откат образа откатывает и модель. Цена - пересборка образа при переобучении (автоматизирована `model-release.yml`).
4. **Метки приходят с задержкой**, поэтому concept drift и деградацию видно только на размеченной части; data/prediction drift работают сразу.
5. **Что не доведено**: geo-репликация; Seldon без проверки на кластере; GPU-измерения; запуск в реальном облаке (см. README, раздел «Что проверено»).
