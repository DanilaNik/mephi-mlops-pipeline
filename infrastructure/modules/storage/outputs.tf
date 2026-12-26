output "bucket_names" {
  description = "Имена бакетов по назначению"
  value       = { for k, b in yandex_storage_bucket.this : k => b.bucket }
}

output "s3_endpoint" {
  value = "https://storage.yandexcloud.net"
}

output "app_access_key" {
  description = "Статический ключ приложений (положить в Kubernetes Secret)"
  value       = yandex_iam_service_account_static_access_key.app.access_key
  sensitive   = true
}

output "app_secret_key" {
  value     = yandex_iam_service_account_static_access_key.app.secret_key
  sensitive = true
}

output "registry_id" {
  value = yandex_container_registry.this.id
}

output "registry_url" {
  description = "Префикс образов: cr.yandex/<registry_id>"
  value       = "cr.yandex/${yandex_container_registry.this.id}"
}

output "ci_service_account_id" {
  value = yandex_iam_service_account.ci.id
}
