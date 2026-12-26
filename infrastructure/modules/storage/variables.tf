variable "name_prefix" {
  type        = string
  description = "Префикс имён ресурсов"
}

variable "environment" {
  type        = string
  description = "Окружение: staging | production"
}

variable "folder_id" {
  type        = string
  description = "ID каталога Yandex Cloud"
}

variable "bucket_suffix" {
  type        = string
  description = "Уникальный суффикс: имена бакетов глобально уникальны в Yandex Cloud"
}

variable "nodes_service_account_id" {
  type        = string
  description = "SA узлов Kubernetes (получает право pull образов)"
}

variable "logs_retention_days" {
  type        = number
  default     = 30
  description = "Срок хранения журналов предсказаний и логов Loki"
}

variable "labels" {
  type        = map(string)
  default     = {}
  description = "Метки ресурсов"
}
