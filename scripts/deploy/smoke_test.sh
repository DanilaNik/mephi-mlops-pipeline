#!/usr/bin/env bash
# Дымовой тест развёрнутого API.
#   smoke_test.sh https://staging.scoring.example.com/api [curl-опции, например -H "Host: ..."]
set -euo pipefail
base="${1:?укажите базовый URL API}"; shift || true

fail() { echo "SMOKE FAIL: $*" >&2; exit 1; }

curl -fsS --max-time 10 --retry 5 --retry-delay 3 --retry-connrefused "$@" "${base}/ready" >/dev/null \
  || fail "/ready недоступен"

payload='{"LIMIT_BAL":50000,"SEX":2,"EDUCATION":2,"MARRIAGE":1,"AGE":35,
"PAY_1":0,"PAY_2":0,"PAY_3":0,"PAY_4":0,"PAY_5":0,"PAY_6":0,
"BILL_AMT1":20000,"BILL_AMT2":19000,"BILL_AMT3":18000,"BILL_AMT4":17000,"BILL_AMT5":16000,"BILL_AMT6":15000,
"PAY_AMT1":1500,"PAY_AMT2":1500,"PAY_AMT3":1500,"PAY_AMT4":1500,"PAY_AMT5":1500,"PAY_AMT6":1500}'

response=$(curl -fsS --max-time 10 "$@" -H 'Content-Type: application/json' -d "$payload" "${base}/predict") \
  || fail "/predict вернул ошибку"
echo "$response" | jq -e '.default_probability >= 0 and .default_probability <= 1 and (.model_version | length > 0)' >/dev/null \
  || fail "некорректный ответ: $response"
echo "SMOKE OK: $response"
