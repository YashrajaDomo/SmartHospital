#!/usr/bin/env bash
# Deploy workbooks, alerts, action group, availability test and budget. Webhook token is read from Key Vault.
set -euo pipefail
cd "$(dirname "$0")/../.."
RG=${RG:-Sample}
o() { python -c "import json;print(json.load(open('infra/.foundation-outputs.json'))['$1']['value'])"; }
python monitoring/build_workbooks.py >/dev/null
GW=$(az deployment group show -g "$RG" -n apps --query properties.outputs.gatewayUrl.value -o tsv)
EMAIL=${ONCALL_EMAIL:-$(az account show --query user.name -o tsv)}
TOKEN=$(az keyvault secret show --vault-name "$(o kvName)" -n alert-webhook-token --query value -o tsv)
az deployment group create -g "$RG" -n monitoring -f infra/bicep/monitoring.bicep -o none -p \
  suffix="$(o suffix)" gatewayUrl="$GW" oncallEmail="$EMAIL" webhookToken="$TOKEN"
echo "monitoring deployed (alerts -> $EMAIL and the notification webhook)"
