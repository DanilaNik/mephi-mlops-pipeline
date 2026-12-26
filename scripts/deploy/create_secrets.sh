#!/usr/bin/env bash
# Создаёт/обновляет Secret приложения из переменных окружения (CI или вручную).
#   NAMESPACE=credit-scoring-staging AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... \
#   REDIS_PASSWORD=... ./create_secrets.sh
set -euo pipefail
: "${NAMESPACE:?}" "${AWS_ACCESS_KEY_ID:?}" "${AWS_SECRET_ACCESS_KEY:?}" "${REDIS_PASSWORD:?}"

kubectl -n "$NAMESPACE" create secret generic credit-scoring-secrets \
  --from-literal=AWS_ACCESS_KEY_ID="$AWS_ACCESS_KEY_ID" \
  --from-literal=AWS_SECRET_ACCESS_KEY="$AWS_SECRET_ACCESS_KEY" \
  --from-literal=REDIS_PASSWORD="$REDIS_PASSWORD" \
  --dry-run=client -o yaml | kubectl apply -f -
