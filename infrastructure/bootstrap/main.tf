# Bootstrap: создаёт то, без чего нельзя включить remote state, - бакет для
# состояния Terraform, сервисный аккаунт с ключом и таблицу блокировок в YDB.
# Запускается ОДИН раз с локальным состоянием; дальше все окружения хранят state в бакете.

terraform {
  required_version = ">= 1.6.0"

  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = ">= 0.120.0"
    }
  }
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
  zone      = var.zone
}

locals {
  name = "${var.name_prefix}-tfstate"
}

resource "yandex_iam_service_account" "tfstate" {
  name        = "${local.name}-sa"
  description = "Доступ Terraform к state и таблице блокировок"
}

resource "yandex_resourcemanager_folder_iam_member" "tfstate_storage" {
  folder_id = var.folder_id
  role      = "storage.editor"
  member    = "serviceAccount:${yandex_iam_service_account.tfstate.id}"
}

resource "yandex_resourcemanager_folder_iam_member" "tfstate_ydb" {
  folder_id = var.folder_id
  role      = "ydb.editor"
  member    = "serviceAccount:${yandex_iam_service_account.tfstate.id}"
}

resource "yandex_iam_service_account_static_access_key" "tfstate" {
  service_account_id = yandex_iam_service_account.tfstate.id
  description        = "Ключ для backend s3"
}

resource "yandex_kms_symmetric_key" "tfstate" {
  name              = "${local.name}-key"
  default_algorithm = "AES_256"
  rotation_period   = "8760h"
}

resource "yandex_storage_bucket" "tfstate" {
  bucket     = "${local.name}-${var.bucket_suffix}"
  access_key = yandex_iam_service_account_static_access_key.tfstate.access_key
  secret_key = yandex_iam_service_account_static_access_key.tfstate.secret_key

  anonymous_access_flags {
    read        = false
    list        = false
    config_read = false
  }

  # История версий state: можно откатиться после неудачного apply
  versioning {
    enabled = true
  }

  server_side_encryption_configuration {
    rule {
      apply_server_side_encryption_by_default {
        kms_master_key_id = yandex_kms_symmetric_key.tfstate.id
        sse_algorithm     = "aws:kms"
      }
    }
  }

  depends_on = [yandex_resourcemanager_folder_iam_member.tfstate_storage]
}

# Блокировки state (совместимо с DynamoDB API backend'а s3)
resource "yandex_ydb_database_serverless" "lock" {
  name      = "${local.name}-lock"
  folder_id = var.folder_id
}

resource "yandex_ydb_table" "lock" {
  path              = "tfstate-lock"
  connection_string = yandex_ydb_database_serverless.lock.ydb_full_endpoint

  column {
    name     = "LockID"
    type     = "String"
    not_null = true
  }

  primary_key = ["LockID"]
}
