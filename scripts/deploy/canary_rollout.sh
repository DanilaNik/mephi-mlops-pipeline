#!/usr/bin/env bash
# Canary / blue-green выкладка через Istio с автоматическим откатом.
#
#   canary_rollout.sh --image cr.yandex/<id>/credit-scoring-api:<sha> [--strategy canary|blue-green]
#                     [--version <model_version>]
#
# canary:      веса stable/canary: 10 -> 25 -> 50 -> 100 (STEPS); на каждом шаге
#              пауза STEP_SECONDS и проверка метрик; при провале - откат на stable.
# blue-green:  новая версия поднимается полным набором реплик, проверяется через
#              заголовок x-canary, затем весь трафик переключается разом. Прежняя
#              версия остаётся нетронутой до конца наблюдения: откат мгновенный.
set -Eeuo pipefail
source "$(dirname "$0")/lib.sh"

strategy=canary image="" version=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --strategy) strategy="$2"; shift 2 ;;
    --image) image="$2"; shift 2 ;;
    --version) version="$2"; shift 2 ;;
    *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
  esac
done
[[ -n "$image" ]] || { echo "--image обязателен" >&2; exit 2; }

STEPS="${STEPS:-10 25 50 100}"
STEP_SECONDS="${STEP_SECONDS:-120}"
ROLLOUT_TIMEOUT="${ROLLOUT_TIMEOUT:-300s}"

rollback() {
  log "ОТКАТ: весь трафик на stable, canary удаляется"
  set_weights 100 0
  kubectl -n "$NAMESPACE" delete deployment "$CANARY_DEPLOY" --ignore-not-found >/dev/null
}
on_error() {
  local rc=$?
  if [[ $rc -ne 0 ]]; then
    rollback
  fi
  exit "$rc"
}
trap on_error ERR

log "стратегия=${strategy} образ=${image} модель=${version:-n/a}"
if [[ "$strategy" == "blue-green" ]]; then
  replicas=$(kubectl -n "$NAMESPACE" get deployment "$STABLE_DEPLOY" -o jsonpath='{.spec.replicas}')
  STEPS="100"
else
  replicas=1
fi

build_canary_deployment "$image" "$replicas" | kubectl -n "$NAMESPACE" apply -f - >/dev/null
kubectl -n "$NAMESPACE" rollout status "deployment/${CANARY_DEPLOY}" --timeout="$ROLLOUT_TIMEOUT"

if [[ "$strategy" == "blue-green" ]]; then
  log "предпросмотр новой версии (заголовок x-canary: always)"
  "$(dirname "$0")/smoke_test.sh" "${SMOKE_URL:?SMOKE_URL не задан}" -H "x-canary: always"
fi

for weight in $STEPS; do
  set_weights $((100 - weight)) "$weight"
  if [[ "$weight" -lt 100 ]]; then
    # масштабируем canary вместе с долей трафика
    stable=$(kubectl -n "$NAMESPACE" get deployment "$STABLE_DEPLOY" -o jsonpath='{.spec.replicas}')
    want=$(( (stable * weight + 99) / 100 )); want=$(( want < 1 ? 1 : want ))
    kubectl -n "$NAMESPACE" scale deployment "$CANARY_DEPLOY" --replicas="$want" >/dev/null
    kubectl -n "$NAMESPACE" rollout status "deployment/${CANARY_DEPLOY}" --timeout="$ROLLOUT_TIMEOUT"
  fi
  log "наблюдение ${STEP_SECONDS}с при ${weight}% трафика"
  elapsed=0
  while (( elapsed < STEP_SECONDS )); do
    sleep "${CHECK_INTERVAL:-15}"; elapsed=$((elapsed + ${CHECK_INTERVAL:-15}))
    canary_is_healthy
  done
done

log "canary здоров: продвигаем версию в stable"
kubectl -n "$NAMESPACE" set image "deployment/${STABLE_DEPLOY}" "${CONTAINER}=${image}"
kubectl -n "$NAMESPACE" rollout status "deployment/${STABLE_DEPLOY}" --timeout="$ROLLOUT_TIMEOUT"
set_weights 100 0
kubectl -n "$NAMESPACE" delete deployment "$CANARY_DEPLOY" --ignore-not-found >/dev/null
trap - ERR
log "выкладка завершена: ${image}"
