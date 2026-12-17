#!/usr/bin/env bash
# Remove every Smart Hospital resource from the resource group (tag project=smart-hospital) to stop all cost.
# The shared Foundry account (foundry-yashraj-codeguard) is NOT deleted; only this project's agent in it is.
# Usage: infra/scripts/teardown.sh --yes
set -euo pipefail
[ "${1:-}" = "--yes" ] || { echo "Pass --yes to delete all project resources in ${RG:-Sample}"; exit 1; }
RG=${RG:-Sample}
ids=$(az resource list -g "$RG" --tag project=smart-hospital --query "[].id" -o tsv)
# container apps first (they hold identities and secrets references), then everything else
for id in $(echo "$ids" | grep -i "containerApps/"); do az resource delete --ids "$id" -o none & done; wait
for id in $(echo "$ids" | grep -vi "containerApps/"); do az resource delete --ids "$id" -o none || true; done
az consumption budget delete --budget-name budget-smarthosp -g "$RG" 2>/dev/null || true
echo "Project resources removed (Key Vault is soft-deleted; purge with: az keyvault purge -n <kv-name>)"
