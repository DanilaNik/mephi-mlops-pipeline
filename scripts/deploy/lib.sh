#!/usr/bin/env bash
# Общие функции скриптов выкладки.
set -euo pipefail

NAMESPACE="${NAMESPACE:-credit-scoring-production}"
STABLE_DEPLOY="${STABLE_DEPLOY:-credit-scoring-api}"
CANARY_DEPLOY="${CANARY_DEPLOY:-credit-scoring-api-canary}"
VIRTUAL_SERVICE="${VIRTUAL_SERVICE:-credit-scoring-api}"
PROM_URL="${PROM_URL:-http://kube-prometheus-stack-prometheus.monitoring.svc.cluster.local:9090}"
CONTAINER="${CONTAINER:-api}"

log() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" >&2; }

# set_weights <stable> <canary>: меняет веса маршрута "primary" в VirtualService
set_weights() {
  local stable="$1" canary="$2"
  local idx
  idx=$(kubectl -n "$NAMESPACE" get virtualservice "$VIRTUAL_SERVICE" -o json \
        | jq '.spec.http | map(.name) | index("primary")')
  kubectl -n "$NAMESPACE" patch virtualservice "$VIRTUAL_SERVICE" --type=json -p "[
    {\"op\":\"replace\",\"path\":\"/spec/http/${idx}/route/0/weight\",\"value\":${stable}},
    {\"op\":\"replace\",\"path\":\"/spec/http/${idx}/route/1/weight\",\"value\":${canary}}
  ]" >/dev/null
  log "веса трафика: stable=${stable} canary=${canary}"
}

# prom_value <promql>: число из Prometheus; пустая строка, если данных нет
prom_value() {
  curl -fsS --max-time 10 --get "${PROM_URL}/api/v1/query" --data-urlencode "query=$1" \
    | jq -r '.data.result[0].value[1] // empty'
}

# canary_is_healthy: проверка ошибок и задержки canary по метрикам приложения.
# Возвращает 1, если превышен порог; "нет данных" не считается провалом.
canary_is_healthy() {
  local max_err="${MAX_ERROR_RATE:-0.01}" max_p95="${MAX_P95_SECONDS:-0.25}"
  local win="${CHECK_WINDOW:-2m}" sel="version=\"canary\",namespace=\"${NAMESPACE}\""
  local errors total p95

  total=$(prom_value "sum(rate(http_requests_total{${sel},path=\"/predict\"}[${win}]))")
  if [[ -z "$total" || "$total" == "0" ]]; then
    log "нет данных по canary за ${win}: проверка пропущена"
    return 0
  fi
  errors=$(prom_value "sum(rate(http_requests_total{${sel},path=\"/predict\",status=~\"5..\"}[${win}])) / sum(rate(http_requests_total{${sel},path=\"/predict\"}[${win}]))")
  p95=$(prom_value "histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{${sel},path=\"/predict\"}[${win}])))")
  log "canary: rps=${total} error_rate=${errors:-0} p95=${p95:-n/a}s"

  if [[ -n "$errors" ]] && awk "BEGIN{exit !(${errors} > ${max_err})}"; then
    log "ПРОВАЛ: доля ошибок ${errors} > ${max_err}"; return 1
  fi
  if [[ -n "$p95" && "$p95" != "NaN" ]] && awk "BEGIN{exit !(${p95} > ${max_p95})}"; then
    log "ПРОВАЛ: p95 ${p95}s > ${max_p95}s"; return 1
  fi
  return 0
}

# build_canary_deployment <image>: копия stable-Deployment с меткой version=canary
build_canary_deployment() {
  local image="$1" replicas="$2"
  kubectl -n "$NAMESPACE" get deployment "$STABLE_DEPLOY" -o json | jq \
    --arg name "$CANARY_DEPLOY" --arg image "$image" --arg c "$CONTAINER" --argjson r "$replicas" '
      del(.status, .metadata.uid, .metadata.resourceVersion, .metadata.creationTimestamp,
          .metadata.generation, .metadata.annotations, .metadata.ownerReferences)
      | .metadata.name = $name
      | .metadata.labels.version = "canary"
      | .spec.replicas = $r
      | .spec.selector.matchLabels.version = "canary"
      | .spec.template.metadata.labels.version = "canary"
      | (.spec.template.spec.containers[] | select(.name == $c) | .image) = $image'
}
