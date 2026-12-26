r"""Airflow DAG переобучения кредитной скоринговой модели.

    check_data_drift -> decide -> retrain_model -> validate_new_model -> deploy_canary_release
                           \-> skip_retraining

* check_data_drift - читает drift_summary.json (результат Evidently-мониторинга
  в Object Storage) и решает, нужно ли переобучение: по сигналу дрифта/деградации
  либо по накоплению размеченных данных. Ручной запуск: параметр ``force_retrain``.
* retrain_model - под (KubernetesPodOperator): собирает выборку из DVC-данных и
  размеченных объектов журнала, обучает кандидата, конвертирует в ONNX, оптимизирует,
  загружает в реестр моделей (registry/candidates/<run>/).
* validate_new_model - quality gate: кандидат против champion на свежих и исходных данных.
  При провале DAG останавливается, продакшен не затрагивается.
* deploy_canary_release - запускает GitHub Actions ``model-release.yml``: сборка образа
  с кандидатом, canary-выкладка с автоматическим откатом, при успехе - promote в champion.

Настройки читаются из Airflow Variables (с значениями по умолчанию из окружения):
  trainer_image, predictions_source (s3://bucket/monitoring), models_bucket,
  github_repo; токен GitHub - в Connection ``github_actions`` (password) или GITHUB_TOKEN.
Доступ подов к Object Storage - Secret ``retraining-secrets`` (deployment/airflow/).
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from airflow import DAG
from airflow.models.param import Param
from airflow.operators.empty import EmptyOperator
from airflow.operators.python import BranchPythonOperator, PythonOperator
from airflow.providers.cncf.kubernetes.operators.pod import KubernetesPodOperator
from kubernetes.client import models as k8s

# DAG-и подтягиваются git-sync из репозитория целиком: корень проекта должен быть в sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.orchestration.retraining_logic import (  # noqa: E402
    decide_retraining,
    dispatch_release_workflow,
    github_token_from_env,
    load_drift_summary,
    load_thresholds,
)

logger = logging.getLogger(__name__)

NAMESPACE = os.getenv("RETRAINING_NAMESPACE", "ml-pipeline")
SECRET_NAME = "retraining-secrets"

# Jinja: значения Variables подставляются при запуске задач, а не при парсинге DAG
TRAINER_IMAGE = (
    "{{ var.value.get('trainer_image', "
    "'cr.yandex/REGISTRY_ID/credit-scoring-trainer:main') }}"
)
PREDICTIONS_SOURCE = (
    "{{ var.value.get('predictions_source', "
    "'s3://credit-scoring-production-monitoring/monitoring') }}"
)
MODELS_BUCKET = (
    "{{ var.value.get('models_bucket', 'credit-scoring-production-models') }}"
)
RUN_ID = "{{ ts_nodash | lower }}"


# --------------------------------------------------------------------------- задачи
def check_drift_task(**context) -> dict:
    """Читает отчёт о дрифте и формирует решение (кладётся в XCom)."""
    from airflow.models import Variable

    source = Variable.get(
        "predictions_source", "s3://credit-scoring-production-monitoring/monitoring"
    )
    summary = load_drift_summary(source, os.getenv("S3_ENDPOINT_URL"))
    decision = decide_retraining(
        summary,
        load_thresholds(),
        force=bool(context["params"].get("force_retrain")),
    )
    logger.info("решение: %s", decision)
    return decision


def choose_branch(ti, **_) -> str:
    decision = ti.xcom_pull(task_ids="check_data_drift")
    return "retrain_model" if decision and decision["retrain"] else "skip_retraining"


def deploy_canary_release_task(**context) -> None:
    """Запускает workflow выкладки модели в GitHub Actions."""
    from airflow.hooks.base import BaseHook
    from airflow.models import Variable

    token = github_token_from_env()
    if not token:
        token = BaseHook.get_connection("github_actions").password
    models_bucket = Variable.get("models_bucket", "credit-scoring-production-models")
    run_id = context["ts_nodash"].lower()
    dispatch_release_workflow(
        repo=Variable.get("github_repo", "DanilaNik/mephi-mlops-pipeline"),
        token=token,
        model_uri=f"s3://{models_bucket}/registry/candidates/{run_id}/model",
        run_id=run_id,
        strategy="canary",
    )


# ------------------------------------------------------------------------ pod-ы
def trainer_pod(task_id: str, script: str, cpu: str, memory: str, **kwargs):
    return KubernetesPodOperator(
        task_id=task_id,
        name=f"credit-scoring-{task_id.replace('_', '-')}",
        namespace=NAMESPACE,
        image=TRAINER_IMAGE,
        image_pull_policy="IfNotPresent",
        cmds=["bash", "-ceu"],
        arguments=[script],
        env_vars=[
            k8s.V1EnvVar(name="RUN_ID", value=RUN_ID),
            k8s.V1EnvVar(name="PREDICTIONS_SOURCE", value=PREDICTIONS_SOURCE),
            k8s.V1EnvVar(name="MODELS_BUCKET", value=MODELS_BUCKET),
            k8s.V1EnvVar(
                name="S3_ENDPOINT_URL", value="https://storage.yandexcloud.net"
            ),
            k8s.V1EnvVar(name="AWS_DEFAULT_REGION", value="ru-central1"),
        ],
        env_from=[
            k8s.V1EnvFromSource(secret_ref=k8s.V1SecretEnvSource(name=SECRET_NAME))
        ],
        container_resources=k8s.V1ResourceRequirements(
            requests={"cpu": cpu, "memory": memory},
            limits={"memory": memory},
        ),
        node_selector={"workload": "cpu"},
        labels={
            "app.kubernetes.io/part-of": "credit-scoring",
            "pipeline": "retraining",
        },
        get_logs=True,
        on_finish_action="delete_pod",
        startup_timeout_seconds=600,
        **kwargs,
    )


RETRAIN_SCRIPT = r"""
export REGISTRY="s3://${MODELS_BUCKET}/registry"
MLFLOW_FLAG=""; [ -z "${MLFLOW_TRACKING_URI:-}" ] && MLFLOW_FLAG="--no-mlflow"

# 1. исходные данные из DVC и базовые train/test
dvc pull data/raw/UCI_Credit_Card.csv.dvc
python -m src.data.make_dataset data/raw/UCI_Credit_Card.csv data/processed

# 2. новые размеченные объекты из журнала предсказаний
python scripts/model_training/prepare_retraining_data.py \
    --predictions "$PREDICTIONS_SOURCE" --out-dir data/retrain \
    --lookback-days "${LOOKBACK_DAYS:-30}" --min-new-rows "${MIN_NEW_ROWS:-200}"

# 3. обучение кандидата + ONNX + оптимизация + проверка конвертации
python scripts/model_training/train_models.py $MLFLOW_FLAG --export-onnx \
    --train data/retrain/train.csv --test data/retrain/test.csv \
    --out-dir models/candidate --metrics-out models/candidate/metrics.json
python scripts/model_training/optimize_model.py --model-dir models/candidate \
    --train data/retrain/train.csv --test data/retrain/test.csv --reports-dir reports/candidate
python scripts/model_training/validate_onnx.py --model-dir models/candidate \
    --test data/retrain/test.csv --report reports/candidate/onnx_validation.json

# 4. кандидат и тестовые выборки - в реестр (champion не трогаем)
STORE="python scripts/model_training/model_store.py"
$STORE push models/candidate  "$REGISTRY/candidates/$RUN_ID/model"
$STORE push data/retrain      "$REGISTRY/candidates/$RUN_ID/data"
$STORE push reports/candidate "$REGISTRY/candidates/$RUN_ID/reports"
"""

VALIDATE_SCRIPT = r"""
export REGISTRY="s3://${MODELS_BUCKET}/registry"
STORE="python scripts/model_training/model_store.py"
$STORE pull "$REGISTRY/candidates/$RUN_ID/model" models/candidate
$STORE pull "$REGISTRY/candidates/$RUN_ID/data"  data/retrain

# champion: реестр, а если его ещё нет (первый релиз) - версия из DVC
if $STORE exists "$REGISTRY/champion"; then
    $STORE pull "$REGISTRY/champion" models/champion
else
    dvc pull models/trained
    cp -r models/trained models/champion
fi

set +e
python scripts/model_training/validate_candidate.py \
    --candidate models/candidate --champion models/champion \
    --test data/retrain/test.csv --test-recent data/retrain/test_recent.csv \
    --out reports/gate/candidate_gate.json
rc=$?
set -e
# отчёт сохраняем и при провале: по нему видно, почему модель не прошла
$STORE push reports/gate "$REGISTRY/candidates/$RUN_ID/gate"
exit $rc
"""

default_args = {
    "owner": "ml-platform",
    "retries": 1,
    "retry_delay": timedelta(minutes=10),
}

with DAG(
    dag_id="credit_scoring_retraining",
    description="Переобучение скоринговой модели по сигналу дрифта или накоплению данных",
    default_args=default_args,
    start_date=datetime(2025, 1, 1),
    schedule="0 3 * * 1",  # по понедельникам в 03:00; дрифт-триггер проверяется в check_data_drift
    catchup=False,
    max_active_runs=1,
    dagrun_timeout=timedelta(hours=6),
    params={
        "force_retrain": Param(
            False, type="boolean", description="Переобучить независимо от дрифта"
        )
    },
    tags=["mlops", "credit-scoring", "retraining"],
) as dag:
    check_data_drift = PythonOperator(
        task_id="check_data_drift", python_callable=check_drift_task
    )
    decide = BranchPythonOperator(task_id="decide", python_callable=choose_branch)
    skip_retraining = EmptyOperator(task_id="skip_retraining")

    retrain_model = trainer_pod(
        "retrain_model",
        RETRAIN_SCRIPT,
        cpu="2",
        memory="6Gi",
        execution_timeout=timedelta(hours=3),
    )
    validate_new_model = trainer_pod(
        "validate_new_model",
        VALIDATE_SCRIPT,
        cpu="1",
        memory="3Gi",
        execution_timeout=timedelta(minutes=45),
    )
    deploy_canary_release = PythonOperator(
        task_id="deploy_canary_release", python_callable=deploy_canary_release_task
    )
    done = EmptyOperator(task_id="done", trigger_rule="none_failed_min_one_success")

    check_data_drift >> decide >> [retrain_model, skip_retraining]
    retrain_model >> validate_new_model >> deploy_canary_release >> done
    skip_retraining >> done
