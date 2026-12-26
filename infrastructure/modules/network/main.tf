# Модуль network: VPC, подсети в нескольких зонах, NAT-шлюз и security groups.

locals {
  name = "${var.name_prefix}-${var.environment}"

  # CIDR каждой подсети: 10.x.<индекс зоны>.0/24 внутри заданного блока
  subnets = {
    for idx, zone in var.zones : zone => cidrsubnet(var.vpc_cidr, 8, idx)
  }

  # Диапазоны health-check балансировщика Yandex Cloud
  lb_healthcheck_cidrs = ["198.18.235.0/24", "198.18.248.0/24"]
}

resource "yandex_vpc_network" "this" {
  name        = "${local.name}-vpc"
  description = "VPC для ${var.environment}"
  labels      = var.labels
}

# NAT: узлы кластера живут без публичных IP, но должны ходить в интернет
# (pull образов, обновления).
resource "yandex_vpc_gateway" "nat" {
  name = "${local.name}-nat"
  shared_egress_gateway {}
}

resource "yandex_vpc_route_table" "private" {
  name       = "${local.name}-private-rt"
  network_id = yandex_vpc_network.this.id

  static_route {
    destination_prefix = "0.0.0.0/0"
    gateway_id         = yandex_vpc_gateway.nat.id
  }
}

resource "yandex_vpc_subnet" "private" {
  for_each = local.subnets

  name           = "${local.name}-${each.key}"
  zone           = each.key
  network_id     = yandex_vpc_network.this.id
  v4_cidr_blocks = [each.value]
  route_table_id = yandex_vpc_route_table.private.id
  labels         = var.labels
}

# --- Security groups ---------------------------------------------------------

# Мастер Kubernetes: API доступен только с разрешённых адресов
resource "yandex_vpc_security_group" "k8s_master" {
  name        = "${local.name}-k8s-master"
  description = "Правила для мастера Managed Kubernetes"
  network_id  = yandex_vpc_network.this.id
  labels      = var.labels

  ingress {
    description    = "Kubernetes API (kubectl, CI/CD)"
    protocol       = "TCP"
    port           = 443
    v4_cidr_blocks = var.master_allowed_cidrs
  }

  ingress {
    description    = "Kubernetes API для узлов кластера"
    protocol       = "TCP"
    port           = 6443
    v4_cidr_blocks = [var.vpc_cidr]
  }

  ingress {
    description       = "Health-check балансировщика"
    protocol          = "TCP"
    predefined_target = "loadbalancer_healthchecks"
    from_port         = 0
    to_port           = 65535
  }

  egress {
    description    = "Мастер -> узлы и сервисы Yandex Cloud"
    protocol       = "ANY"
    v4_cidr_blocks = ["0.0.0.0/0"]
    from_port      = 0
    to_port        = 65535
  }
}

# Узлы Kubernetes: трафик между подами/узлами, NodePort только от балансировщика
resource "yandex_vpc_security_group" "k8s_nodes" {
  name        = "${local.name}-k8s-nodes"
  description = "Правила для узлов Managed Kubernetes"
  network_id  = yandex_vpc_network.this.id
  labels      = var.labels

  ingress {
    description       = "Трафик внутри группы (под <-> под, узел <-> узел)"
    protocol          = "ANY"
    predefined_target = "self_security_group"
    from_port         = 0
    to_port           = 65535
  }

  ingress {
    description       = "Трафик мастера к kubelet и webhook'ам"
    protocol          = "TCP"
    security_group_id = yandex_vpc_security_group.k8s_master.id
    from_port         = 0
    to_port           = 65535
  }

  ingress {
    description    = "Health-check и трафик балансировщика на NodePort"
    protocol       = "TCP"
    v4_cidr_blocks = concat(local.lb_healthcheck_cidrs, [var.vpc_cidr])
    from_port      = 30000
    to_port        = 32767
  }

  ingress {
    description    = "ICMP внутри VPC для диагностики"
    protocol       = "ICMP"
    v4_cidr_blocks = [var.vpc_cidr]
  }

  # SSH на узлы намеренно закрыт: доступ к нодам - через kubectl debug

  egress {
    description    = "Исходящий трафик (через NAT)"
    protocol       = "ANY"
    v4_cidr_blocks = ["0.0.0.0/0"]
    from_port      = 0
    to_port        = 65535
  }
}

# Публичный входящий трафик на ingress-контроллер (Network Load Balancer)
resource "yandex_vpc_security_group" "ingress" {
  name        = "${local.name}-ingress"
  description = "HTTP/HTTPS к ingress-контроллеру"
  network_id  = yandex_vpc_network.this.id
  labels      = var.labels

  ingress {
    description    = "HTTP"
    protocol       = "TCP"
    port           = 80
    v4_cidr_blocks = var.ingress_allowed_cidrs
  }

  ingress {
    description    = "HTTPS"
    protocol       = "TCP"
    port           = 443
    v4_cidr_blocks = var.ingress_allowed_cidrs
  }

  egress {
    description    = "Ответы и обращения к узлам"
    protocol       = "ANY"
    v4_cidr_blocks = ["0.0.0.0/0"]
    from_port      = 0
    to_port        = 65535
  }
}
