variable "cloud_id" {
  type        = string
  description = "ID облака Yandex Cloud"
}

variable "folder_id" {
  type        = string
  description = "ID каталога Yandex Cloud"
}

variable "zone" {
  type        = string
  default     = "ru-central1-a"
  description = "Зона по умолчанию"
}

variable "name_prefix" {
  type        = string
  default     = "credit-scoring"
  description = "Префикс имён ресурсов"
}

variable "bucket_suffix" {
  type        = string
  description = "Уникальный суффикс имени бакета (имена бакетов глобально уникальны)"
}
