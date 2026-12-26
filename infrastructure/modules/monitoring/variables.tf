variable "namespace" {
  type        = string
  default     = "monitoring"
  description = "Namespace стека мониторинга"
}

variable "prometheus_values" {
  type        = string
  description = "Содержимое monitoring/helm/kube-prometheus-stack.values.yaml"
}

variable "loki_values" {
  type        = string
  description = "Содержимое monitoring/helm/loki.values.yaml"
}

variable "promtail_values" {
  type        = string
  description = "Содержимое monitoring/helm/promtail.values.yaml"
}

variable "grafana_admin_password" {
  type        = string
  sensitive   = true
  description = "Пароль администратора Grafana"
}

variable "prometheus_retention" {
  type        = string
  default     = "15d"
  description = "Срок хранения метрик"
}

variable "prometheus_storage_size" {
  type        = string
  default     = "50Gi"
  description = "Размер тома Prometheus"
}

variable "storage_class" {
  type        = string
  default     = "yc-network-ssd"
  description = "StorageClass для томов (Yandex Cloud)"
}

variable "loki_bucket" {
  type        = string
  description = "Имя бакета для Loki"
}

variable "s3_endpoint" {
  type        = string
  default     = "https://storage.yandexcloud.net"
  description = "Endpoint Object Storage"
}

variable "s3_access_key" {
  type        = string
  sensitive   = true
  description = "Access key SA приложения"
}

variable "s3_secret_key" {
  type        = string
  sensitive   = true
  description = "Secret key SA приложения"
}

variable "prometheus_chart_version" {
  type        = string
  default     = "65.1.1"
  description = "Версия чарта kube-prometheus-stack"
}

variable "loki_chart_version" {
  type        = string
  default     = "6.16.0"
  description = "Версия чарта loki"
}

variable "promtail_chart_version" {
  type        = string
  default     = "6.16.6"
  description = "Версия чарта promtail"
}
