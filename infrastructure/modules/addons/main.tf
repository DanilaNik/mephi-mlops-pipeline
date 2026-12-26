# Модуль addons: компоненты кластера, без которых не работают манифесты приложения.
#   * ingress-nginx      - вход для API (Ingress)
#   * NVIDIA device plugin - GPU для подов (только если есть GPU node group)
#   * Istio (опционально) - blue-green и canary по весам трафика

resource "helm_release" "ingress_nginx" {
  name             = "ingress-nginx"
  namespace        = "ingress-nginx"
  create_namespace = true
  repository       = "https://kubernetes.github.io/ingress-nginx"
  chart            = "ingress-nginx"
  version          = var.ingress_nginx_version
  timeout          = 600
  atomic           = true

  set {
    name  = "controller.replicaCount"
    value = var.ingress_replicas
  }

  set {
    name  = "controller.metrics.enabled"
    value = "true"
  }

  set {
    name  = "controller.metrics.serviceMonitor.enabled"
    value = var.enable_service_monitors
  }

  set {
    name  = "controller.metrics.serviceMonitor.additionalLabels.release"
    value = "kube-prometheus-stack"
  }

  # Внешний Network Load Balancer с security group из модуля network
  dynamic "set" {
    for_each = var.ingress_load_balancer_ip == "" ? [] : [1]
    content {
      name  = "controller.service.loadBalancerIP"
      value = var.ingress_load_balancer_ip
    }
  }
}

resource "helm_release" "nvidia_device_plugin" {
  count = var.enable_gpu ? 1 : 0

  name       = "nvidia-device-plugin"
  namespace  = "kube-system"
  repository = "https://nvidia.github.io/k8s-device-plugin"
  chart      = "nvidia-device-plugin"
  version    = var.nvidia_plugin_version
  timeout    = 600
  atomic     = true

  # Плагин запускается только на GPU-узлах и терпит их taint
  set {
    name  = "nodeSelector.workload"
    value = "gpu"
  }

  set {
    name  = "tolerations[0].key"
    value = "nvidia.com/gpu"
  }

  set {
    name  = "tolerations[0].operator"
    value = "Exists"
  }

  set {
    name  = "tolerations[0].effect"
    value = "NoSchedule"
  }
}

resource "helm_release" "istio_base" {
  count = var.enable_istio ? 1 : 0

  name             = "istio-base"
  namespace        = "istio-system"
  create_namespace = true
  repository       = "https://istio-release.storage.googleapis.com/charts"
  chart            = "base"
  version          = var.istio_version
  atomic           = true
}

resource "helm_release" "istiod" {
  count = var.enable_istio ? 1 : 0

  name       = "istiod"
  namespace  = "istio-system"
  repository = "https://istio-release.storage.googleapis.com/charts"
  chart      = "istiod"
  version    = var.istio_version
  atomic     = true

  depends_on = [helm_release.istio_base]
}

resource "helm_release" "istio_ingress" {
  count = var.enable_istio ? 1 : 0

  name             = "istio-ingressgateway"
  namespace        = "istio-ingress"
  create_namespace = true
  repository       = "https://istio-release.storage.googleapis.com/charts"
  chart            = "gateway"
  version          = var.istio_version
  atomic           = true

  depends_on = [helm_release.istiod]
}
