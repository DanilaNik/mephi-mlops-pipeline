variable "name_prefix" {
  description = "Префикс имён ресурсов"
  type        = string
}

variable "environment" {
  description = "Окружение: staging | production"
  type        = string
}

variable "zones" {
  description = "Зоны доступности, в каждой создаётся подсеть"
  type        = list(string)
  default     = ["ru-central1-a", "ru-central1-b", "ru-central1-d"]
}

variable "vpc_cidr" {
  description = "Адресное пространство VPC (подсети нарезаются как /24)"
  type        = string
  default     = "10.10.0.0/16"
}

variable "master_allowed_cidrs" {
  description = "Адреса, которым разрешён доступ к API Kubernetes (443). Не оставляйте 0.0.0.0/0 в production."
  type        = list(string)
}

variable "ingress_allowed_cidrs" {
  description = "Адреса, которым разрешён доступ к HTTP/HTTPS ingress"
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "labels" {
  description = "Метки ресурсов"
  type        = map(string)
  default     = {}
}
