#!/usr/bin/env bash
# Создаёт бакет для remote state (bootstrap) и backend.hcl для обоих окружений.
#
#   export YC_TOKEN=$(yc iam create-token)      # либо YC_SERVICE_ACCOUNT_KEY_FILE
#   TF_VAR_cloud_id=... TF_VAR_folder_id=... TF_VAR_bucket_suffix=ab12 \
#       ./scripts/init-backend.sh
set -euo pipefail
cd "$(dirname "$0")/.."

terraform -chdir=bootstrap init -input=false
terraform -chdir=bootstrap apply -input=false -auto-approve

bucket=$(terraform -chdir=bootstrap output -raw bucket)
access_key=$(terraform -chdir=bootstrap output -raw access_key)
secret_key=$(terraform -chdir=bootstrap output -raw secret_key)
ddb_endpoint=$(terraform -chdir=bootstrap output -raw dynamodb_endpoint)

for env in staging production; do
  cat > "environments/${env}/backend.hcl" <<HCL
bucket     = "${bucket}"
key        = "${env}/terraform.tfstate"
access_key = "${access_key}"
secret_key = "${secret_key}"

dynamodb_table = "tfstate-lock"
endpoints = {
  s3       = "https://storage.yandexcloud.net"
  dynamodb = "${ddb_endpoint}"
}
HCL
  echo "environments/${env}/backend.hcl создан (в .gitignore, не коммитьте)"
done
