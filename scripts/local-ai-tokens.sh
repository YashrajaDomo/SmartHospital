#!/usr/bin/env bash
# Local runs only: put short-lived (~60 min) Entra ID tokens of the signed-in az user into .env so the
# agent containers can call Azure OpenAI / AI Search without keys. Azure deployments use managed identity.
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=infra/.foundation-outputs.json
val() { python -c "import json;print(json.load(open('$OUT'))['$1']['value'])"; }
set_kv() { grep -v "^$1=" .env > .env.tmp || true; echo "$1=$2" >> .env.tmp; mv .env.tmp .env; }
set_kv AOAI_ENDPOINT "$(val aiEndpoint)"
set_kv SEARCH_ENDPOINT "$(val searchEndpoint)"
set_kv CHAT_DEPLOYMENT chat
set_kv EMBED_DEPLOYMENT embed
set_kv LOCAL_AOAI_TOKEN "$(az account get-access-token --resource https://cognitiveservices.azure.com --query accessToken -o tsv)"
set_kv SEARCH_AD_TOKEN "$(az account get-access-token --resource https://search.azure.com --query accessToken -o tsv)"
echo "AI endpoints and tokens written to .env (values not printed)"
