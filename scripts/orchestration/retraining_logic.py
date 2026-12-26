"""Логика решений для DAG переобучения (без зависимости от Airflow, тестируется отдельно)."""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]

DEFAULT_THRESHOLDS = {
    "min_new_labeled_rows": 5000,
    "lookback_days": 30,
}


def load_thresholds(params_path: Path = ROOT / "params.yaml") -> dict:
    try:
        params = yaml.safe_load(params_path.read_text(encoding="utf-8"))["retraining"]
    except (OSError, KeyError, yaml.YAMLError):
        params = {}
    return {**DEFAULT_THRESHOLDS, **params}


def load_drift_summary(source: str, endpoint: str | None = None) -> dict | None:
    """Читает drift_summary.json, который экспортёр дрифта кладёт в хранилище.

    ``source`` - ``s3://bucket/prefix`` (ищется ``<prefix>/drift/drift_summary.json``)
    или локальный каталог/файл. Если файла нет, возвращает None.
    """
    if source.startswith("s3://"):
        import boto3
        from botocore.exceptions import ClientError

        bucket, _, prefix = source.removeprefix("s3://").partition("/")
        key = f"{prefix.strip('/')}/drift/drift_summary.json".lstrip("/")
        client = boto3.client("s3", endpoint_url=endpoint)
        try:
            body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        except ClientError as exc:
            logger.warning("drift_summary.json не найден (%s): %s", key, exc)
            return None
        return json.loads(body)

    path = Path(source)
    if path.is_dir():
        for candidate in (
            path / "drift_summary.json",
            path / "drift" / "drift_summary.json",
        ):
            if candidate.exists():
                path = candidate
                break
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def decide_retraining(
    summary: dict | None, thresholds: dict, force: bool = False
) -> dict:
    """Решает, запускать ли переобучение, и объясняет почему.

    Триггеры: ручной запуск, сигнал мониторинга (data/concept drift или деградация),
    плановое накопление размеченных данных.
    """
    reasons: list[str] = []
    if force:
        reasons.append("ручной запуск (force_retrain=true)")

    n_labeled = int((summary or {}).get("n_labeled", 0))
    if summary is None:
        reasons_skip = "нет отчёта о дрифте"
    elif summary.get("status") != "ok":
        reasons_skip = f"мониторинг в статусе {summary.get('status')!r}: мало данных"
    else:
        reasons_skip = ""
        triggers = summary.get("triggers", {})
        if triggers.get("retrain"):
            reasons += [f"мониторинг: {r}" for r in triggers.get("reasons", [])] or [
                "мониторинг рекомендует переобучение"
            ]

    min_rows = int(thresholds["min_new_labeled_rows"])
    if n_labeled >= min_rows:
        reasons.append(f"накоплено {n_labeled} размеченных объектов (>= {min_rows})")

    retrain = bool(reasons)
    return {
        "retrain": retrain,
        "reasons": reasons or [reasons_skip or "триггеров нет"],
        "n_labeled": n_labeled,
        "drift_summary_status": (summary or {}).get("status"),
    }


def dispatch_release_workflow(
    repo: str,
    token: str,
    model_uri: str,
    run_id: str,
    strategy: str = "canary",
    workflow: str = "model-release.yml",
    ref: str = "main",
) -> None:
    """Запускает GitHub Actions workflow выкладки модели (workflow_dispatch)."""
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    body = json.dumps(
        {
            "ref": ref,
            "inputs": {"model_uri": model_uri, "run_id": run_id, "strategy": strategy},
        }
    ).encode()
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            logger.info("workflow %s запущен: HTTP %s", workflow, response.status)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        raise RuntimeError(f"GitHub API вернул {exc.code}: {detail}") from exc


def github_token_from_env() -> str | None:
    return os.getenv("GITHUB_TOKEN")
