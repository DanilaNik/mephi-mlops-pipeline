# Модуль storage: Object Storage (DVC, MLflow, модели, мониторинг, Loki),
# Container Registry и сервисные аккаунты с минимально необходимыми правами.

locals {
  name = "${var.name_prefix}-${var.environment}"

  # Назначение каждого бакета
  buckets = {
    dvc        = "Данные и модели под управлением DVC"
    mlflow     = "Артефакты экспериментов MLflow"
    models     = "Версии моделей для сервинга (champion/challenger)"
    monitoring = "Журнал предсказаний, метки и отчёты по дрифту"
    loki       = "Чанки логов Loki"
  }
}

# --- Сервисный аккаунт для управления бакетами ------------------------------------

resource "yandex_iam_service_account" "storage_admin" {
  name        = "${local.name}-storage-admin"
  description = "Создание бакетов (используется только Terraform)"
}

resource "yandex_resourcemanager_folder_iam_member" "storage_admin" {
  folder_id = var.folder_id
  role      = "storage.admin"
  member    = "serviceAccount:${yandex_iam_service_account.storage_admin.id}"
}

resource "yandex_iam_service_account_static_access_key" "storage_admin" {
  service_account_id = yandex_iam_service_account.storage_admin.id
  description        = "Ключ для управления бакетами"
}

# --- KMS: серверное шифрование бакетов ------------------------------------------

resource "yandex_kms_symmetric_key" "storage" {
  name              = "${local.name}-storage"
  description       = "Шифрование данных в Object Storage"
  default_algorithm = "AES_256"
  rotation_period   = "8760h"
}

# --- Бакеты ---------------------------------------------------------------------------

resource "yandex_storage_bucket" "this" {
  for_each = local.buckets

  bucket     = "${local.name}-${each.key}-${var.bucket_suffix}"
  access_key = yandex_iam_service_account_static_access_key.storage_admin.access_key
  secret_key = yandex_iam_service_account_static_access_key.storage_admin.secret_key

  # Приватный бакет: публичный доступ не включаем нигде
  anonymous_access_flags {
    read        = false
    list        = false
    config_read = false
  }

  versioning {
    enabled = each.key != "loki"
  }

  server_side_encryption_configuration {
    rule {
      apply_server_side_encryption_by_default {
        kms_master_key_id = yandex_kms_symmetric_key.storage.id
        sse_algorithm     = "aws:kms"
      }
    }
  }

  # Старые версии объектов и журналы не хранятся вечно
  lifecycle_rule {
    id      = "expire-noncurrent-versions"
    enabled = each.key != "loki"

    noncurrent_version_expiration {
      days = 90
    }
  }

  dynamic "lifecycle_rule" {
    for_each = each.key == "monitoring" || each.key == "loki" ? [1] : []
    content {
      id      = "expire-logs"
      enabled = true

      expiration {
        days = var.logs_retention_days
      }
    }
  }

  tags = merge(var.labels, { purpose = each.key })

  depends_on = [yandex_resourcemanager_folder_iam_member.storage_admin]
}

# --- SA приложения: доступ к данным из подов ------------------------------------------
# Ключ попадает в Kubernetes Secret (см. deployment/kubernetes/base/secret.example.yaml).

resource "yandex_iam_service_account" "app" {
  name        = "${local.name}-app"
  description = "Доступ приложений к Object Storage"
}

resource "yandex_resourcemanager_folder_iam_member" "app_storage" {
  folder_id = var.folder_id
  role      = "storage.editor"
  member    = "serviceAccount:${yandex_iam_service_account.app.id}"
}

resource "yandex_kms_symmetric_key_iam_member" "app_kms" {
  symmetric_key_id = yandex_kms_symmetric_key.storage.id
  role             = "kms.keys.encrypterDecrypter"
  member           = "serviceAccount:${yandex_iam_service_account.app.id}"
}

resource "yandex_iam_service_account_static_access_key" "app" {
  service_account_id = yandex_iam_service_account.app.id
  description        = "Ключ приложений (DVC, MLflow, prediction log, Loki)"
}

# --- Container Registry ------------------------------------------------------------------

resource "yandex_container_registry" "this" {
  name      = "${local.name}-registry"
  folder_id = var.folder_id
  labels    = var.labels
}

# Узлы Kubernetes тянут образы без imagePullSecret
resource "yandex_container_registry_iam_binding" "puller" {
  registry_id = yandex_container_registry.this.id
  role        = "container-registry.images.puller"
  members     = ["serviceAccount:${var.nodes_service_account_id}"]
}

# CI/CD (GitHub Actions) публикует образы
resource "yandex_iam_service_account" "ci" {
  name        = "${local.name}-ci"
  description = "GitHub Actions: push образов и деплой"
}

resource "yandex_container_registry_iam_binding" "pusher" {
  registry_id = yandex_container_registry.this.id
  role        = "container-registry.images.pusher"
  members     = ["serviceAccount:${yandex_iam_service_account.ci.id}"]
}
