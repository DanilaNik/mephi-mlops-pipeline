# Модуль monitoring: стек наблюдаемости в кластере.
#   * kube-prometheus-stack: Prometheus, Alertmanager, Grafana, exporters
#   * Loki + Promtail: централизованное логирование (чанки в Object Storage)
#
# Значения чартов лежат в monitoring/helm/*.yaml (одни и те же файлы использует
# локальная установка через helm), здесь поверх них задаются секреты и бакеты.

resource "helm_release" "kube_prometheus_stack" {
  name             = "kube-prometheus-stack"
  namespace        = var.namespace
  create_namespace = true
  repository       = "https://prometheus-community.github.io/helm-charts"
  chart            = "kube-prometheus-stack"
  version          = var.prometheus_chart_version
  timeout          = 900
  atomic           = true

  values = [var.prometheus_values]

  set_sensitive {
    name  = "grafana.adminPassword"
    value = var.grafana_admin_password
  }

  set {
    name  = "prometheus.prometheusSpec.retention"
    value = var.prometheus_retention
  }

  set {
    name  = "prometheus.prometheusSpec.storageSpec.volumeClaimTemplate.spec.resources.requests.storage"
    value = var.prometheus_storage_size
  }

  set {
    name  = "prometheus.prometheusSpec.storageSpec.volumeClaimTemplate.spec.storageClassName"
    value = var.storage_class
  }
}

resource "helm_release" "loki" {
  name       = "loki"
  namespace  = var.namespace
  repository = "https://grafana.github.io/helm-charts"
  chart      = "loki"
  version    = var.loki_chart_version
  timeout    = 900
  atomic     = true

  values = [var.loki_values]

  # Чанки и индекс хранятся в Object Storage
  set {
    name  = "loki.storage.type"
    value = "s3"
  }

  set {
    name  = "loki.storage.bucketNames.chunks"
    value = var.loki_bucket
  }

  set {
    name  = "loki.storage.bucketNames.ruler"
    value = var.loki_bucket
  }

  set {
    name  = "loki.storage.s3.endpoint"
    value = var.s3_endpoint
  }

  set {
    name  = "loki.storage.s3.region"
    value = "ru-central1"
  }

  set {
    name  = "loki.storage.s3.s3ForcePathStyle"
    value = "true"
  }

  set_sensitive {
    name  = "loki.storage.s3.accessKeyId"
    value = var.s3_access_key
  }

  set_sensitive {
    name  = "loki.storage.s3.secretAccessKey"
    value = var.s3_secret_key
  }

  depends_on = [helm_release.kube_prometheus_stack]
}

resource "helm_release" "promtail" {
  name       = "promtail"
  namespace  = var.namespace
  repository = "https://grafana.github.io/helm-charts"
  chart      = "promtail"
  version    = var.promtail_chart_version
  timeout    = 600
  atomic     = true

  values = [var.promtail_values]

  depends_on = [helm_release.loki]
}
