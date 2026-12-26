#!/usr/bin/env bash
# Двухшаговое применение окружения: сначала сеть/кластер/хранилища, затем Helm-компоненты
# (провайдеру helm нужен готовый кластер).
#
#   ./scripts/deploy.sh staging plan|apply|destroy
set -euo pipefail
cd "$(dirname "$0")/../environments/${1:?окружение: staging|production}"
action="${2:-plan}"

terraform init -input=false -backend-config=backend.hcl
terraform validate

case "$action" in
  plan)
    terraform plan -input=false -out=tfplan
    ;;
  apply)
    terraform apply -input=false -auto-approve \
      -target=module.network -target=module.kubernetes -target=module.storage
    terraform apply -input=false -auto-approve
    ;;
  destroy)
    terraform destroy -input=false
    ;;
  *)
    echo "неизвестное действие: $action" >&2
    exit 1
    ;;
esac
