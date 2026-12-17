#!/usr/bin/env bash
# Phase 2: create / update all shared Azure resources (idempotent).
# Usage: RG=Sample LOCATION=eastus2 ./infra/scripts/deploy-foundation.sh
set -euo pipefail
RG="${RG:-Sample}"
LOCATION="${LOCATION:-eastus2}"
cd "$(dirname "$0")/../.."

az group show -n "$RG" -o none 2>/dev/null || az group create -n "$RG" -l "$LOCATION" -o none

DEPLOYER_ID="$(az ad signed-in-user show --query id -o tsv)"
CLIENT_IP="$(curl -s https://api.ipify.org || true)"

# Re-use the existing PostgreSQL password from Key Vault if the vault already exists; otherwise generate one.
KV="$(az keyvault list -g "$RG" --query "[?starts_with(name,'kv-smarthosp')].name | [0]" -o tsv 2>/dev/null || true)"
PG_PASSWORD=""
if [ -n "$KV" ]; then
  PG_PASSWORD="$(az keyvault secret show --vault-name "$KV" -n pg-admin-password --query value -o tsv 2>/dev/null || true)"
fi
if [ -z "$PG_PASSWORD" ]; then
  PG_PASSWORD="Sh$(openssl rand -hex 16)!a"
fi

az deployment group create -g "$RG" -n foundation \
  -f infra/bicep/foundation.bicep \
  -p location="$LOCATION" deployerObjectId="$DEPLOYER_ID" clientIp="$CLIENT_IP" pgAdminPassword="$PG_PASSWORD" \
  --query properties.outputs -o json > infra/.foundation-outputs.json

echo "Foundation deployed. Outputs written to infra/.foundation-outputs.json"
