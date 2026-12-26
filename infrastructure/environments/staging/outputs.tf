output "cluster_id" {
  value = module.kubernetes.cluster_id
}

output "get_credentials" {
  description = "Команда получения kubeconfig"
  value       = "yc managed-kubernetes cluster get-credentials --id ${module.kubernetes.cluster_id} --external"
}

output "registry_url" {
  description = "Префикс образов Container Registry"
  value       = module.storage.registry_url
}

output "bucket_names" {
  value = module.storage.bucket_names
}

output "s3_endpoint" {
  value = module.storage.s3_endpoint
}

output "app_s3_access_key" {
  description = "Ключ приложений: положить в Secret credit-scoring-secrets"
  value       = module.storage.app_access_key
  sensitive   = true
}

output "app_s3_secret_key" {
  value     = module.storage.app_secret_key
  sensitive = true
}

output "ci_service_account_id" {
  description = "SA для GitHub Actions: создайте для него authorized key и положите в секрет YC_SA_JSON_KEY"
  value       = module.storage.ci_service_account_id
}
