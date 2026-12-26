variable "ingress_replicas" {
  type        = number
  default     = 2
  description = "Реплики ingress-nginx"
}

variable "ingress_load_balancer_ip" {
  type        = string
  default     = ""
  description = "Заранее зарезервированный публичный IP (пусто - выдаст облако)"
}

variable "enable_service_monitors" {
  type        = bool
  default     = true
  description = "Создавать ServiceMonitor (нужен kube-prometheus-stack)"
}

variable "enable_gpu" {
  type        = bool
  default     = false
  description = "Ставить NVIDIA device plugin"
}

variable "enable_istio" {
  type        = bool
  default     = false
  description = "Ставить Istio (blue-green / canary)"
}

variable "ingress_nginx_version" {
  type        = string
  default     = "4.11.3"
  description = "Версия чарта ingress-nginx"
}

variable "nvidia_plugin_version" {
  type        = string
  default     = "0.16.2"
  description = "Версия чарта nvidia-device-plugin"
}

variable "istio_version" {
  type        = string
  default     = "1.23.2"
  description = "Версия Istio"
}
