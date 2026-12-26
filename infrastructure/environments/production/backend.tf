# Remote state в Object Storage (Yandex Cloud).
# Параметры доступа (bucket, ключи, блокировки) передаются снаружи:
#   terraform init -backend-config=backend.hcl
# Файл backend.hcl создаёт scripts/init-backend.sh.
terraform {
  backend "s3" {
    key    = "production/terraform.tfstate"
    region = "ru-central1"

    endpoints = {
      s3 = "https://storage.yandexcloud.net"
    }

    skip_region_validation      = true
    skip_credentials_validation = true
    skip_requesting_account_id  = true
    skip_s3_checksum            = true
  }
}
