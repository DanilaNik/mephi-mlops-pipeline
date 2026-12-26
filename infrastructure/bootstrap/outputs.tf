output "bucket" {
  value = yandex_storage_bucket.tfstate.bucket
}

output "access_key" {
  value     = yandex_iam_service_account_static_access_key.tfstate.access_key
  sensitive = true
}

output "secret_key" {
  value     = yandex_iam_service_account_static_access_key.tfstate.secret_key
  sensitive = true
}

output "dynamodb_endpoint" {
  description = "Document API endpoint YDB для блокировок"
  value       = yandex_ydb_database_serverless.lock.document_api_endpoint
}

output "dynamodb_table" {
  value = yandex_ydb_table.lock.path
}
