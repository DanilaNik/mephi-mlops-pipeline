variable "cloud_id" {
  type        = string
  description = "ID облака Yandex Cloud"
}

variable "folder_id" {
  type        = string
  description = "ID каталога Yandex Cloud"
}

variable "name_prefix" {
  type        = string
  default     = "credit-scoring"
  description = "Префикс имён ресурсов"
}

variable "zones" {
  type        = list(string)
  default     = ["ru-central1-a", "ru-central1-b", "ru-central1-d"]
  description = "Зоны доступности (подсеть и CPU node group в каждой)"
}

variable "vpc_cidr" {
  type        = string
  default     = "10.30.0.0/16"
  description = "Адресное пространство VPC"
}

variable "master_allowed_cidrs" {
  type        = list(string)
  description = "Кому разрешён доступ к API Kubernetes: ваш IP и адреса GitHub Actions runner'ов / bastion"
}

variable "ingress_allowed_cidrs" {
  type        = list(string)
  default     = ["0.0.0.0/0"]
  description = "Кому разрешён доступ к HTTP/HTTPS ingress"
}

variable "k8s_version" {
  type        = string
  default     = "1.30"
  description = "Версия Kubernetes"
}

variable "regional_master" {
  type        = bool
  default     = true
  description = "Региональный мастер (отказоустойчивый)"
}

variable "cpu_cores" {
  type        = number
  default     = 4
  description = "vCPU на CPU-узел"
}

variable "cpu_memory" {
  type        = number
  default     = 8
  description = "ОЗУ CPU-узла, ГБ"
}

variable "cpu_min_nodes" {
  type        = number
  default     = 2
  description = "Минимум узлов в зоне"
}

variable "cpu_max_nodes" {
  type        = number
  default     = 6
  description = "Максимум узлов в зоне"
}

variable "cpu_preemptible" {
  type        = bool
  default     = false
  description = "Прерываемые ВМ (дешевле, допустимо только вне production)"
}

variable "enable_gpu" {
  type        = bool
  default     = true
  description = "GPU node group (нужна квота GPU)"
}

variable "gpu_min_nodes" {
  type        = number
  default     = 1
  description = "Минимум GPU-узлов"
}

variable "gpu_max_nodes" {
  type        = number
  default     = 2
  description = "Максимум GPU-узлов"
}

variable "enable_istio" {
  type        = bool
  default     = true
  description = "Istio для blue-green и canary"
}

variable "logs_retention_days" {
  type        = number
  default     = 30
  description = "Срок хранения журналов в Object Storage"
}

variable "grafana_admin_password" {
  type        = string
  sensitive   = true
  description = "Пароль администратора Grafana (передавайте через TF_VAR_grafana_admin_password)"
}
