"""Проверка, что DAG переобучения импортируется и имеет ожидаемую структуру.

Требует apache-airflow (ставится отдельно, см. CI job ``dag-parse``); локально
без Airflow тест пропускается.
"""

from pathlib import Path

import pytest

pytest.importorskip("airflow")
pytest.importorskip("airflow.providers.cncf.kubernetes")

from airflow.models import DagBag  # noqa: E402

DAG_DIR = Path(__file__).resolve().parents[1] / "scripts" / "orchestration"


@pytest.fixture(scope="module")
def dag():
    bag = DagBag(dag_folder=str(DAG_DIR), include_examples=False)
    assert not bag.import_errors, bag.import_errors
    return bag.dags.get("credit_scoring_retraining")


def test_dag_is_loaded(dag):
    assert dag is not None
    assert dag.catchup is False
    assert dag.max_active_runs == 1


def test_dag_structure(dag):
    assert {t.task_id for t in dag.tasks} == {
        "check_data_drift",
        "decide",
        "skip_retraining",
        "retrain_model",
        "validate_new_model",
        "deploy_canary_release",
        "done",
    }
    order = ["retrain_model", "validate_new_model", "deploy_canary_release", "done"]
    for upstream, downstream in zip(order, order[1:]):
        assert downstream in dag.get_task(upstream).downstream_task_ids
    assert dag.get_task("decide").downstream_task_ids == {
        "retrain_model",
        "skip_retraining",
    }


def test_quality_gate_precedes_deploy(dag):
    deploy = dag.get_task("deploy_canary_release")
    assert deploy.upstream_task_ids == {"validate_new_model"}
