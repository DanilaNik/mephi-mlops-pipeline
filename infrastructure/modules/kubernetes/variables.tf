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

variable "region" {
  type        = string
  default     = "ru-central1"
  description = "Регион (используется для regional-мастера)"
}

variable "network_id" {
  type        = string
  description = "ID VPC (модуль network)"
}

variable "subnet_ids" {
  type        = map(string)
  description = "Подсети по зонам { zone => subnet_id } (модуль network)"
}

variable "node_zones" {
  type        = list(string)
  description = "Зоны, в которых создаются CPU-группы. Первая зона - для мастера (zonal) и GPU."
}

variable "master_security_group_id" {
  type        = string
  description = "Security group мастера"
}

variable "node_security_group_id" {
  type        = string
  description = "Security group узлов"
}

variable "k8s_version" {
  type        = string
  default     = "1.30"
  description = "Версия Kubernetes. Доступные версии: yc managed-kubernetes list-versions"
}

variable "release_channel" {
  type        = string
  default     = "REGULAR"
  description = "Канал обновлений: RAPID | REGULAR | STABLE"
}

variable "auto_upgrade" {
  type        = bool
  default     = true
  description = "Автоматические обновления в окно обслуживания"
}

variable "regional_master" {
  type        = bool
  default     = false
  description = "Региональный (отказоустойчивый) мастер в нескольких зонах"
}

# --- CPU ---
variable "cpu_platform_id" {
  type        = string
  default     = "standard-v3"
  description = "Платформа CPU-узлов (Intel Ice Lake)"
}

variable "cpu_cores" {
  type        = number
  default     = 4
  description = "vCPU на узел"
}

variable "cpu_memory" {
  type        = number
  default     = 8
  description = "ОЗУ узла, ГБ"
}

variable "cpu_disk_size" {
  type        = number
  default     = 64
  description = "Размер загрузочного диска, ГБ"
}

variable "cpu_min_nodes" {
  type        = number
  default     = 1
  description = "Минимум узлов в каждой зоне"
}

variable "cpu_max_nodes" {
  type        = number
  default     = 5
  description = "Максимум узлов в каждой зоне (cluster autoscaler)"
}

variable "cpu_preemptible" {
  type        = bool
  default     = false
  description = "Прерываемые ВМ (дешевле, подходят для staging)"
}

# --- GPU ---
variable "enable_gpu_node_group" {
  type        = bool
  default     = false
  description = "Создавать GPU node group (нужна квота на GPU в облаке)"
}

variable "gpu_platform_id" {
  type        = string
  default     = "gpu-standard-v1"
  description = "Платформа GPU-узлов (NVIDIA V100)"
}

variable "gpu_cores" {
  type        = number
  default     = 8
  description = "vCPU на GPU-узел"
}

variable "gpu_memory" {
  type        = number
  default     = 96
  description = "ОЗУ GPU-узла, ГБ"
}

variable "gpu_count" {
  type        = number
  default     = 1
  description = "Число GPU на узел"
}

variable "gpu_disk_size" {
  type        = number
  default     = 128
  description = "Размер диска GPU-узла, ГБ"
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

variable "gpu_preemptible" {
  type        = bool
  default     = false
  description = "Прерываемые GPU-ВМ"
}

variable "labels" {
  type        = map(string)
  default     = {}
  description = "Метки ресурсов"
}
