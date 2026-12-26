#!/usr/bin/env bash
# Входная точка образа deployer (используется Airflow DAG):
#   deploy.sh deploy --strategy canary --version <model_version>
#   deploy.sh rollback
set -euo pipefail
cmd="${1:-}"; shift || true
case "$cmd" in
  deploy)
    exec /opt/deploy/canary_rollout.sh "$@"
    ;;
  rollback)
    exec /opt/deploy/rollback.sh "$@"
    ;;
  *)
    echo "usage: deploy.sh {deploy|rollback} [options]" >&2
    exit 2
    ;;
esac
