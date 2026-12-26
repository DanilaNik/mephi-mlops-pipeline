output "network_id" {
  description = "ID VPC"
  value       = yandex_vpc_network.this.id
}

output "subnet_ids" {
  description = "Подсети по зонам: { zone => subnet_id }"
  value       = { for zone, s in yandex_vpc_subnet.private : zone => s.id }
}

output "k8s_master_security_group_id" {
  value = yandex_vpc_security_group.k8s_master.id
}

output "k8s_nodes_security_group_id" {
  value = yandex_vpc_security_group.k8s_nodes.id
}

output "ingress_security_group_id" {
  value = yandex_vpc_security_group.ingress.id
}
