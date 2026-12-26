output "cluster_id" {
  value = yandex_kubernetes_cluster.this.id
}

output "cluster_name" {
  value = yandex_kubernetes_cluster.this.name
}

output "cluster_endpoint" {
  description = "Публичный адрес API (https://...)"
  value       = yandex_kubernetes_cluster.this.master[0].external_v4_endpoint
}

output "cluster_ca_certificate" {
  description = "CA кластера (PEM)"
  value       = yandex_kubernetes_cluster.this.master[0].cluster_ca_certificate
}

output "nodes_service_account_id" {
  value = yandex_iam_service_account.nodes.id
}

output "cpu_node_group_ids" {
  value = { for zone, g in yandex_kubernetes_node_group.cpu : zone => g.id }
}

output "gpu_node_group_id" {
  value = try(yandex_kubernetes_node_group.gpu[0].id, null)
}
