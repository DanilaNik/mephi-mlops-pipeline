# Модуль kubernetes: Managed Kubernetes, сервисные аккаунты, KMS и node groups (CPU/GPU).

locals {
  name = "${var.name_prefix}-${var.environment}"
  # Мастер размещается в первой зоне (zonal) или во всех зонах (regional)
  master_zone = var.node_zones[0]
}

# --- Сервисные аккаунты ------------------------------------------------------

resource "yandex_iam_service_account" "cluster" {
  name        = "${local.name}-k8s-cluster"
  description = "SA мастера Kubernetes: управление ресурсами кластера"
}

resource "yandex_iam_service_account" "nodes" {
  name        = "${local.name}-k8s-nodes"
  description = "SA узлов: загрузка образов из Container Registry"
}

resource "yandex_resourcemanager_folder_iam_member" "cluster_roles" {
  for_each = toset([
    "k8s.clusters.agent",
    "vpc.publicAdmin",
    "load-balancer.admin",
  ])

  folder_id = var.folder_id
  role      = each.value
  member    = "serviceAccount:${yandex_iam_service_account.cluster.id}"
}

resource "yandex_resourcemanager_folder_iam_member" "nodes_roles" {
  for_each = toset([
    "container-registry.images.puller",
    "logging.writer",
    "monitoring.editor",
  ])

  folder_id = var.folder_id
  role      = each.value
  member    = "serviceAccount:${yandex_iam_service_account.nodes.id}"
}

# --- KMS: шифрование секретов Kubernetes -------------------------------------

resource "yandex_kms_symmetric_key" "k8s" {
  name              = "${local.name}-k8s-secrets"
  description       = "Ключ шифрования Kubernetes Secrets (envelope encryption)"
  default_algorithm = "AES_256"
  rotation_period   = "8760h" # 1 год

  lifecycle {
    prevent_destroy = false
  }
}

resource "yandex_kms_symmetric_key_iam_member" "cluster_encrypter" {
  symmetric_key_id = yandex_kms_symmetric_key.k8s.id
  role             = "kms.keys.encrypterDecrypter"
  member           = "serviceAccount:${yandex_iam_service_account.cluster.id}"
}

# --- Кластер -------------------------------------------------------------------

resource "yandex_kubernetes_cluster" "this" {
  name        = local.name
  description = "Кредитный скоринг (${var.environment})"
  network_id  = var.network_id
  labels      = var.labels

  master {
    version   = var.k8s_version
    public_ip = true

    security_group_ids = [var.master_security_group_id]

    dynamic "zonal" {
      for_each = var.regional_master ? [] : [1]
      content {
        zone      = local.master_zone
        subnet_id = var.subnet_ids[local.master_zone]
      }
    }

    dynamic "regional" {
      for_each = var.regional_master ? [1] : []
      content {
        region = var.region

        dynamic "location" {
          for_each = var.node_zones
          content {
            zone      = location.value
            subnet_id = var.subnet_ids[location.value]
          }
        }
      }
    }

    maintenance_policy {
      auto_upgrade = var.auto_upgrade

      maintenance_window {
        start_time = "03:00"
        duration   = "3h"
      }
    }
  }

  service_account_id      = yandex_iam_service_account.cluster.id
  node_service_account_id = yandex_iam_service_account.nodes.id
  release_channel         = var.release_channel

  # Calico: NetworkPolicy между подами (см. deployment/kubernetes/base/networkpolicy.yaml)
  network_policy_provider = "CALICO"

  kms_provider {
    key_id = yandex_kms_symmetric_key.k8s.id
  }

  depends_on = [
    yandex_resourcemanager_folder_iam_member.cluster_roles,
    yandex_resourcemanager_folder_iam_member.nodes_roles,
    yandex_kms_symmetric_key_iam_member.cluster_encrypter,
  ]
}

# --- Node group: CPU (API, Ingress, мониторинг) ---------------------------------
# Autoscale-группы в Yandex Cloud работают в одной зоне, поэтому на каждую зону
# создаётся своя группа: это даёт отказоустойчивость при потере зоны.

resource "yandex_kubernetes_node_group" "cpu" {
  for_each = toset(var.node_zones)

  cluster_id  = yandex_kubernetes_cluster.this.id
  name        = "cpu-${each.value}"
  description = "CPU-узлы для API и вспомогательных сервисов"
  version     = var.k8s_version
  labels      = var.labels

  node_labels = {
    workload = "cpu"
  }

  instance_template {
    platform_id = var.cpu_platform_id

    resources {
      cores  = var.cpu_cores
      memory = var.cpu_memory
    }

    boot_disk {
      type = "network-ssd"
      size = var.cpu_disk_size
    }

    network_interface {
      subnet_ids         = [var.subnet_ids[each.value]]
      nat                = false
      security_group_ids = [var.node_security_group_id]
    }

    scheduling_policy {
      preemptible = var.cpu_preemptible
    }

    container_runtime {
      type = "containerd"
    }
  }

  scale_policy {
    auto_scale {
      min     = var.cpu_min_nodes
      max     = var.cpu_max_nodes
      initial = var.cpu_min_nodes
    }
  }

  allocation_policy {
    location {
      zone = each.value
    }
  }

  maintenance_policy {
    auto_upgrade = var.auto_upgrade
    auto_repair  = true

    maintenance_window {
      start_time = "03:00"
      duration   = "3h"
    }
  }

  deploy_policy {
    max_expansion   = 1
    max_unavailable = 1
  }
}

# --- Node group: GPU (тяжёлый инференс, переобучение) ---------------------------
# На GPU-узлы ничего не попадёт без tolerations: taint защищает дорогие ресурсы.

resource "yandex_kubernetes_node_group" "gpu" {
  count = var.enable_gpu_node_group ? 1 : 0

  cluster_id  = yandex_kubernetes_cluster.this.id
  name        = "gpu-${var.node_zones[0]}"
  description = "GPU-узлы для обучения и пакетного инференса"
  version     = var.k8s_version
  labels      = var.labels

  node_labels = {
    workload = "gpu"
  }

  node_taints = ["nvidia.com/gpu=true:NoSchedule"]

  instance_template {
    platform_id = var.gpu_platform_id

    resources {
      cores  = var.gpu_cores
      memory = var.gpu_memory
      gpus   = var.gpu_count
    }

    boot_disk {
      type = "network-ssd"
      size = var.gpu_disk_size
    }

    network_interface {
      subnet_ids         = [var.subnet_ids[var.node_zones[0]]]
      nat                = false
      security_group_ids = [var.node_security_group_id]
    }

    scheduling_policy {
      preemptible = var.gpu_preemptible
    }

    container_runtime {
      type = "containerd"
    }
  }

  scale_policy {
    auto_scale {
      min     = var.gpu_min_nodes
      max     = var.gpu_max_nodes
      initial = var.gpu_min_nodes
    }
  }

  allocation_policy {
    location {
      zone = var.node_zones[0]
    }
  }

  maintenance_policy {
    auto_upgrade = false
    auto_repair  = true
  }
}
