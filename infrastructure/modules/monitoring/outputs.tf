output "namespace" {
  value = var.namespace
}

output "grafana_service" {
  description = "Сервис Grafana (доступ: kubectl -n monitoring port-forward svc/kube-prometheus-stack-grafana 3000:80)"
  value       = "kube-prometheus-stack-grafana.${var.namespace}.svc.cluster.local"
}

output "loki_push_url" {
  value = "http://loki-gateway.${var.namespace}.svc.cluster.local/loki/api/v1/push"
}
