"""Генератор Grafana-дашбордов (JSON в monitoring/grafana/dashboards).

Дашборды описаны кодом, чтобы их можно было ревьюить и не править JSON руками:
    python monitoring/grafana/generate_dashboards.py
Datasource: Prometheus (uid=prometheus) и Loki (uid=loki) из kube-prometheus-stack.
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).parent / "dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}


class Dashboard:
    def __init__(self, uid: str, title: str, tags: list[str], variables=None):
        self.uid, self.title, self.tags = uid, title, tags
        self.panels: list[dict] = []
        self.variables = variables or []
        self._id = 0
        self._x = 0
        self._y = 0
        self._row_h = 0

    def _place(self, w: int, h: int) -> dict:
        if self._x + w > 24:
            self._x, self._y, self._row_h = 0, self._y + self._row_h, 0
        pos = {"x": self._x, "y": self._y, "w": w, "h": h}
        self._x += w
        self._row_h = max(self._row_h, h)
        return pos

    def row(self, title: str) -> None:
        self._x, self._y, self._row_h = 0, self._y + self._row_h, 0
        self._id += 1
        self.panels.append(
            {
                "id": self._id,
                "type": "row",
                "title": title,
                "collapsed": False,
                "gridPos": {"x": 0, "y": self._y, "w": 24, "h": 1},
                "panels": [],
            }
        )
        self._y += 1

    def _panel(self, kind, title, targets, w, h, unit, ds, extra=None, desc=""):
        self._id += 1
        panel = {
            "id": self._id,
            "type": kind,
            "title": title,
            "description": desc,
            "datasource": ds,
            "gridPos": self._place(w, h),
            "targets": [
                {
                    "refId": chr(65 + i),
                    "datasource": ds,
                    "expr": t[0],
                    "legendFormat": t[1] if len(t) > 1 else "",
                    **({"instant": True} if kind == "stat" else {}),
                }
                for i, t in enumerate(targets)
            ],
            "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
            "options": {},
        }
        if extra:
            for key, value in extra.items():
                if key == "defaults":
                    panel["fieldConfig"]["defaults"].update(value)
                else:
                    panel[key] = value
        self.panels.append(panel)

    def timeseries(self, title, targets, unit="short", w=12, h=8, desc="", **kw):
        self._panel("timeseries", title, targets, w, h, unit, PROM, kw or None, desc)

    def stat(self, title, expr, unit="short", w=4, h=4, thresholds=None, desc=""):
        steps = thresholds or [{"color": "green", "value": None}]
        self._panel(
            "stat",
            title,
            [(expr,)],
            w,
            h,
            unit,
            PROM,
            {"defaults": {"thresholds": {"mode": "absolute", "steps": steps}}},
            desc,
        )

    def logs(self, title, expr, w=24, h=10):
        self._panel("logs", title, [(expr,)], w, h, "short", LOKI)
        self.panels[-1]["options"] = {
            "showTime": True,
            "wrapLogMessage": True,
            "sortOrder": "Descending",
        }

    def log_timeseries(self, title, targets, w=12, h=8, unit="short"):
        self._panel("timeseries", title, targets, w, h, unit, LOKI)

    def build(self) -> dict:
        templating = [
            {
                "name": name,
                "label": name,
                "type": "query",
                "datasource": PROM,
                "query": {"query": query, "refId": "v"},
                "refresh": 2,
                "includeAll": True,
                "multi": True,
                "allValue": regex,
                "current": {"text": "All", "value": "$__all"},
            }
            for name, query, regex in self.variables
        ]
        return {
            "uid": self.uid,
            "title": self.title,
            "tags": self.tags,
            "timezone": "browser",
            "schemaVersion": 39,
            "version": 1,
            "editable": True,
            "refresh": "30s",
            "time": {"from": "now-3h", "to": "now"},
            "templating": {"list": templating},
            "annotations": {"list": []},
            "panels": self.panels,
        }


NS_VAR = [
    (
        "namespace",
        "label_values(http_requests_total, namespace)",
        "credit-scoring-.*",
    )
]
NS = 'namespace=~"$namespace"'


def api_dashboard() -> Dashboard:
    d = Dashboard("cs-api", "Credit Scoring: API", ["credit-scoring"], NS_VAR)
    d.row("Здоровье сервиса")
    d.stat(
        "RPS /predict",
        f'sum(rate(http_requests_total{{{NS},path="/predict"}}[5m]))',
        "reqps",
    )
    d.stat(
        "Доля ошибок 5xx",
        f'sum(rate(http_requests_total{{{NS},path="/predict",status=~"5.."}}[5m]))'
        f' / sum(rate(http_requests_total{{{NS},path="/predict"}}[5m]))',
        "percentunit",
        thresholds=[
            {"color": "green", "value": None},
            {"color": "orange", "value": 0.01},
            {"color": "red", "value": 0.02},
        ],
    )
    d.stat(
        "p95 задержка",
        f"histogram_quantile(0.95, sum by (le) "
        f'(rate(http_request_duration_seconds_bucket{{{NS},path="/predict"}}[5m])))',
        "s",
        thresholds=[
            {"color": "green", "value": None},
            {"color": "orange", "value": 0.15},
            {"color": "red", "value": 0.25},
        ],
    )
    d.stat(
        "Реплики API готовы",
        f'sum(kube_deployment_status_replicas_available{{{NS},deployment="credit-scoring-api"}})',
    )
    d.stat(
        "Запросов в обработке",
        f"sum(http_requests_in_progress{{{NS}}})",
    )
    d.stat(
        "Hit rate кеша",
        'sum(rate(prediction_cache_requests_total{result="hit"}[15m]))'
        " / sum(rate(prediction_cache_requests_total[15m]))",
        "percentunit",
    )
    d.row("Трафик и задержки")
    d.timeseries(
        "RPS по статусам",
        [
            (
                f'sum by (status) (rate(http_requests_total{{{NS},path="/predict"}}[1m]))',
                "{{status}}",
            )
        ],
        "reqps",
    )
    d.timeseries(
        "Задержка /predict (p50 / p95 / p99)",
        [
            (
                f"histogram_quantile({q}, sum by (le) "
                f'(rate(http_request_duration_seconds_bucket{{{NS},path="/predict"}}[5m])))',
                f"p{int(q * 100)}",
            )
            for q in (0.5, 0.95, 0.99)
        ],
        "s",
    )
    d.timeseries(
        "Инференс модели по вариантам (p95)",
        [
            (
                "histogram_quantile(0.95, sum by (le, variant) "
                "(rate(model_inference_duration_seconds_bucket[5m])))",
                "{{variant}}",
            )
        ],
        "s",
        desc="Препроцессинг + ONNX Runtime без сетевых накладных расходов.",
    )
    d.timeseries(
        "Stable vs Canary: доля ошибок",
        [
            (
                f"credit_scoring:http_error_ratio:rate5m{{{NS}}}",
                "{{namespace}} {{version}}",
            )
        ],
        "percentunit",
        desc="Используется canary_rollout.sh для решения об откате.",
    )
    d.row("Решения модели")
    d.timeseries(
        "Решения (approve / reject) по вариантам",
        [
            (
                "sum by (variant, decision) (rate(model_predictions_total[5m]))",
                "{{variant}} {{decision}}",
            )
        ],
        "ops",
    )
    d.timeseries(
        "Распределение вероятностей (средняя)",
        [
            (
                "sum(rate(model_prediction_probability_sum[10m]))"
                " / sum(rate(model_prediction_probability_count[10m]))",
                "mean probability",
            )
        ],
        "percentunit",
    )
    d.timeseries(
        "Shadow: расхождение решений",
        [
            (
                "sum(rate(shadow_decision_disagreement_total[10m]))"
                " / sum(rate(shadow_predictions_total[10m]))",
                "disagreement",
            )
        ],
        "percentunit",
    )
    d.timeseries(
        "Кеш предсказаний",
        [
            (
                "sum by (result) (rate(prediction_cache_requests_total[5m]))",
                "{{result}}",
            )
        ],
        "ops",
    )
    return d


def infra_dashboard() -> Dashboard:
    d = Dashboard(
        "cs-infra", "Credit Scoring: Infrastructure", ["credit-scoring"], NS_VAR
    )
    pod = 'container="api"'
    d.row("Kubernetes")
    d.stat(
        "Ноды Ready",
        'sum(kube_node_status_condition{condition="Ready",status="true"})',
    )
    d.stat(
        "Pods Running",
        f'sum(kube_pod_status_phase{{{NS},phase="Running"}})',
    )
    d.stat(
        "Рестарты (1ч)",
        f"sum(increase(kube_pod_container_status_restarts_total{{{NS}}}[1h]))",
        thresholds=[
            {"color": "green", "value": None},
            {"color": "orange", "value": 1},
            {"color": "red", "value": 3},
        ],
    )
    d.stat(
        "HPA: текущие реплики",
        f"sum(kube_horizontalpodautoscaler_status_current_replicas{{{NS}}})",
    )
    d.row("Ресурсы подов API")
    d.timeseries(
        "CPU (ядра) по подам",
        [
            (
                f"sum by (pod) (rate(container_cpu_usage_seconds_total{{{NS},{pod}}}[5m]))",
                "{{pod}}",
            ),
            (
                f'sum(kube_pod_container_resource_requests{{{NS},{pod},resource="cpu"}})',
                "requests (сумма)",
            ),
        ],
        "cores",
    )
    d.timeseries(
        "Память по подам",
        [
            (
                f"sum by (pod) (container_memory_working_set_bytes{{{NS},{pod}}})",
                "{{pod}}",
            )
        ],
        "bytes",
    )
    d.timeseries(
        "CPU throttling",
        [
            (
                f"sum by (pod) (rate(container_cpu_cfs_throttled_periods_total{{{NS},{pod}}}[5m]))"
                f" / sum by (pod) (rate(container_cpu_cfs_periods_total{{{NS},{pod}}}[5m]))",
                "{{pod}}",
            )
        ],
        "percentunit",
        desc="Высокое значение при p95 > SLO: поднимите CPU limit.",
    )
    d.timeseries(
        "Реплики: желаемые / доступные",
        [
            (
                f"sum by (deployment) (kube_deployment_spec_replicas{{{NS}}})",
                "{{deployment}} desired",
            ),
            (
                f"sum by (deployment) (kube_deployment_status_replicas_available{{{NS}}})",
                "{{deployment}} available",
            ),
        ],
    )
    d.row("Ноды")
    d.timeseries(
        "CPU нод",
        [
            (
                '1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m]))',
                "{{instance}}",
            )
        ],
        "percentunit",
    )
    d.timeseries(
        "Память нод",
        [
            (
                "1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes",
                "{{instance}}",
            )
        ],
        "percentunit",
    )
    d.timeseries(
        "Сеть нод (RX/TX)",
        [
            (
                'sum by (instance) (rate(node_network_receive_bytes_total{device!~"lo|veth.*|cali.*"}[5m]))',  # noqa: E501
                "{{instance}} rx",
            ),
            (
                'sum by (instance) (rate(node_network_transmit_bytes_total{device!~"lo|veth.*|cali.*"}[5m]))',  # noqa: E501
                "{{instance}} tx",
            ),
        ],
        "Bps",
    )
    d.timeseries(
        "Диск корневого раздела",
        [
            (
                '1 - node_filesystem_avail_bytes{mountpoint="/",fstype!="rootfs"}'
                ' / node_filesystem_size_bytes{mountpoint="/",fstype!="rootfs"}',
                "{{instance}}",
            )
        ],
        "percentunit",
    )
    return d


def model_dashboard() -> Dashboard:
    d = Dashboard(
        "cs-model", "Credit Scoring: Model and Drift", ["credit-scoring", "ml"]
    )
    d.row("Статус мониторинга дрифта")
    d.stat(
        "Рекомендовано переобучение",
        "max(drift_retrain_recommended)",
        thresholds=[
            {"color": "green", "value": None},
            {"color": "red", "value": 1},
        ],
    )
    d.stat(
        "Доля дрейфующих признаков",
        "max(drift_share_of_drifted_features)",
        "percentunit",
        thresholds=[
            {"color": "green", "value": None},
            {"color": "orange", "value": 0.1},
            {"color": "red", "value": 0.2},
        ],
    )
    d.stat(
        "ROC-AUC сейчас",
        "max(model_roc_auc_current)",
        "none",
    )
    d.stat(
        "Падение ROC-AUC",
        "max(model_roc_auc_drop)",
        "none",
        thresholds=[
            {"color": "green", "value": None},
            {"color": "orange", "value": 0.015},
            {"color": "red", "value": 0.03},
        ],
    )
    d.stat("Concept drift", "max(drift_concept_detected)")
    d.stat("Строк с метками", "max(drift_labeled_rows)")
    d.row("Data drift")
    d.timeseries(
        "Доля дрейфующих признаков",
        [("drift_share_of_drifted_features", "share")],
        "percentunit",
    )
    d.timeseries(
        "PSI предсказаний и таргета",
        [
            ("drift_prediction_psi", "prediction PSI"),
            ("drift_target_psi", "target PSI"),
        ],
        desc="PSI < 0.1 стабильно, 0.1-0.2 умеренный сдвиг, > 0.2 значимый дрифт.",
    )
    d.timeseries(
        "Топ-10 признаков по PSI",
        [("topk(10, drift_feature_psi)", "{{feature}}")],
        w=24,
    )
    d.row("Качество модели")
    d.timeseries(
        "ROC-AUC: текущий и эталонный",
        [
            ("model_roc_auc_current", "current"),
            ("model_roc_auc_baseline", "baseline"),
        ],
    )
    d.timeseries("F1 на размеченных данных", [("model_f1_current", "F1")])
    d.timeseries(
        "Сдвиг калибровки",
        [("model_calibration_shift", "calibration shift")],
    )
    d.timeseries(
        "Размер окна и размеченные строки",
        [
            ("drift_current_rows", "окно"),
            ("drift_labeled_rows", "с метками"),
        ],
    )
    d.row("A/B и версии")
    d.timeseries(
        "Решения по вариантам модели",
        [
            (
                "sum by (variant) (rate(model_predictions_total[10m]))",
                "{{variant}}",
            )
        ],
        "ops",
    )
    d.timeseries(
        "Загруженные версии моделей",
        [("sum by (variant, version) (model_info)", "{{variant}} {{version}}")],
    )
    d.timeseries(
        "Получено реальных меток",
        [("sum by (actual) (increase(feedback_total[1h]))", "actual={{actual}}")],
    )
    return d


def logs_dashboard() -> Dashboard:
    d = Dashboard(
        "cs-logs",
        "Credit Scoring: Logs",
        ["credit-scoring", "loki"],
    )
    sel = (
        '{namespace=~"credit-scoring-.*", app_kubernetes_io_name="credit-scoring-api"}'
    )
    d.row("Объём и уровни")
    d.log_timeseries(
        "Логи API по уровням",
        [
            (f"sum by (level) (count_over_time({sel}[1m]))", "{{level}}"),
        ],
    )
    d.log_timeseries(
        "ERROR по namespace",
        [
            (
                'sum by (namespace) (count_over_time({namespace=~"credit-scoring-.*"} |= "ERROR" [5m]))',  # noqa: E501
                "{{namespace}}",
            )
        ],
    )
    d.row("Сообщения")
    d.logs("Ошибки API", sel + ' | level="ERROR"')
    d.logs("Все логи API", sel)
    d.logs(
        "События выкладки и перезапуски (все поды namespace)",
        '{namespace=~"credit-scoring-.*"} |~ "(?i)started|shutdown|rollout|restart"',
    )
    return d


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for name, builder in {
        "api": api_dashboard,
        "infrastructure": infra_dashboard,
        "model-drift": model_dashboard,
        "logs": logs_dashboard,
    }.items():
        path = OUT / f"{name}.json"
        path.write_text(
            json.dumps(builder().build(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print("written", path)


if __name__ == "__main__":
    main()
