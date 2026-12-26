# Окружение production: собирает модули network, kubernetes, storage, monitoring, addons.

locals {
  environment = "production"
  labels = {
    project     = "credit-scoring"
    environment = "production"
    managed_by  = "terraform"
  }
}

resource "random_string" "suffix" {
  length  = 6
  upper   = false
  special = false
}

module "network" {
  source = "../../modules/network"

  name_prefix           = var.name_prefix
  environment           = local.environment
  zones                 = var.zones
  vpc_cidr              = var.vpc_cidr
  master_allowed_cidrs  = var.master_allowed_cidrs
  ingress_allowed_cidrs = var.ingress_allowed_cidrs
  labels                = local.labels
}

module "kubernetes" {
  source = "../../modules/kubernetes"

  name_prefix              = var.name_prefix
  environment              = local.environment
  folder_id                = var.folder_id
  network_id               = module.network.network_id
  subnet_ids               = module.network.subnet_ids
  node_zones               = var.zones
  master_security_group_id = module.network.k8s_master_security_group_id
  node_security_group_id   = module.network.k8s_nodes_security_group_id
  k8s_version              = var.k8s_version
  regional_master          = var.regional_master

  cpu_cores       = var.cpu_cores
  cpu_memory      = var.cpu_memory
  cpu_min_nodes   = var.cpu_min_nodes
  cpu_max_nodes   = var.cpu_max_nodes
  cpu_preemptible = var.cpu_preemptible

  enable_gpu_node_group = var.enable_gpu
  gpu_min_nodes         = var.gpu_min_nodes
  gpu_max_nodes         = var.gpu_max_nodes

  labels = local.labels
}

module "storage" {
  source = "../../modules/storage"

  name_prefix              = var.name_prefix
  environment              = local.environment
  folder_id                = var.folder_id
  bucket_suffix            = random_string.suffix.result
  nodes_service_account_id = module.kubernetes.nodes_service_account_id
  logs_retention_days      = var.logs_retention_days
  labels                   = local.labels
}

module "addons" {
  source = "../../modules/addons"

  enable_gpu   = var.enable_gpu
  enable_istio = var.enable_istio

  depends_on = [module.kubernetes]
}

module "monitoring" {
  source = "../../modules/monitoring"

  prometheus_values = file("${path.module}/../../../monitoring/helm/kube-prometheus-stack.values.yaml")
  loki_values       = file("${path.module}/../../../monitoring/helm/loki.values.yaml")
  promtail_values   = file("${path.module}/../../../monitoring/helm/promtail.values.yaml")

  grafana_admin_password = var.grafana_admin_password
  loki_bucket            = module.storage.bucket_names["loki"]
  s3_endpoint            = module.storage.s3_endpoint
  s3_access_key          = module.storage.app_access_key
  s3_secret_key          = module.storage.app_secret_key

  depends_on = [module.addons]
}
