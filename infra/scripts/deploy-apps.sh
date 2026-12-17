#!/usr/bin/env bash
# Deploy / update the Container Apps (after deploy-foundation.sh, azure-secrets.sh and push-images.sh).
# Usage: infra/scripts/deploy-apps.sh [imageTag] [foundryAgentId]
set -euo pipefail
cd "$(dirname "$0")/../.."
RG=${RG:-Sample}; TAG=${1:-v1}; FAID=${2:-${FOUNDRY_AGENT_ID:-}}
# foundation outputs: local cache file, or (CI) straight from the 'foundation' deployment in Azure
if [ -f infra/.foundation-outputs.json ]; then OUTS=$(cat infra/.foundation-outputs.json)
else OUTS=$(az deployment group show -g "$RG" -n foundation --query properties.outputs -o json); fi
o() { echo "$OUTS" | python -c "import json,sys;print(json.load(sys.stdin)['$1']['value'])"; }
az deployment group create -g "$RG" -n apps -f infra/bicep/apps.bicep -o none -p \
  suffix="$(o suffix)" imageTag="$TAG" foundryAgentId="$FAID" egEndpoint="$(o egEndpoint)" aiEndpoint="$(o aiEndpoint)" \
  aiProjectEndpoint="$(o aiProjectEndpoint)" searchEndpoint="$(o searchEndpoint)" storageName="$(o storageName)"
az deployment group show -g "$RG" -n apps --query properties.outputs.gatewayUrl.value -o tsv
