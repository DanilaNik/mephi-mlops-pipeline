# Авторизация в Yandex Cloud: переменные окружения YC_TOKEN или
# YC_SERVICE_ACCOUNT_KEY_FILE (секреты в коде не хранятся).
provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
  zone      = var.zones[0]
}

data "yandex_client_config" "client" {}

# Helm работает с кластером, который создаёт этот же конфиг, поэтому первый apply
# делается в два шага (см. scripts/deploy.sh).
provider "helm" {
  kubernetes {
    host                   = module.kubernetes.cluster_endpoint
    cluster_ca_certificate = module.kubernetes.cluster_ca_certificate
    token                  = data.yandex_client_config.client.iam_token
  }
}
