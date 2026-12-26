#!/usr/bin/env bash
# Ручной или автоматический откат.
#   rollback.sh                       # kubectl rollout undo к предыдущей ревизии
#   rollback.sh --to-revision 3       # к конкретной ревизии
#   rollback.sh --image <image:tag>   # на заданный образ
# Если есть незавершённый canary, весь трафик возвращается на stable.
set -euo pipefail
source "$(dirname "$0")/lib.sh"

revision="" image=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --to-revision) revision="$2"; shift 2 ;;
    --image) image="$2"; shift 2 ;;
    *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
  esac
done

if kubectl -n "$NAMESPACE" get deployment "$CANARY_DEPLOY" >/dev/null 2>&1; then
  log "найден canary: возвращаем трафик на stable"
  set_weights 100 0 || log "VirtualService недоступен (Istio не используется?)"
  kubectl -n "$NAMESPACE" delete deployment "$CANARY_DEPLOY" --ignore-not-found >/dev/null
fi

if [[ -n "$image" ]]; then
  kubectl -n "$NAMESPACE" set image "deployment/${STABLE_DEPLOY}" "${CONTAINER}=${image}"
elif [[ -n "$revision" ]]; then
  kubectl -n "$NAMESPACE" rollout undo "deployment/${STABLE_DEPLOY}" --to-revision="$revision"
else
  kubectl -n "$NAMESPACE" rollout undo "deployment/${STABLE_DEPLOY}"
fi
kubectl -n "$NAMESPACE" rollout status "deployment/${STABLE_DEPLOY}" --timeout="${ROLLOUT_TIMEOUT:-300s}"
log "откат выполнен"
kubectl -n "$NAMESPACE" get deployment "$STABLE_DEPLOY" \
  -o jsonpath='{.spec.template.spec.containers[0].image}{"\n"}'
