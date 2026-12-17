#!/usr/bin/env bash
# Timed rollback drill: roll one service back to a previous image tag and forward again, checking health and a
# real API call each time. Evidence -> docs/evidence/deploy/rollback.json.  Usage: scripts/rollback_drill.sh <app> <image> <from> <to>
set -euo pipefail
RG=${RG:-Sample}; APP=${1:-sh-appointment}; IMG=${2:-appointment}; CUR=${3:-v4}; PREV=${4:-v2}
# resource names come from this deployment's own outputs (never guess by prefix: the RG is shared)
o() { python -c "import json;print(json.load(open('infra/.foundation-outputs.json'))['$1']['value'])"; }
ACR=$(o acrLoginServer); KV=$(o kvName)
GW=$(az deployment group show -g "$RG" -n apps --query properties.outputs.gatewayUrl.value -o tsv)
PW=$(az keyvault secret show --vault-name "$KV" -n demo-user-password --query value -o tsv)
TOKEN=$(curl -fsS "$GW/api/v1/auth/login" -H 'content-type: application/json' -d "{\"username\":\"reception1\",\"password\":\"$PW\"}" | python -c "import json,sys;print(json.load(sys.stdin)['access_token'])")
step() {  # $1 tag
  local t0=$(date +%s) rev code
  az containerapp update -g "$RG" -n "$APP" --image "$ACR/$IMG:$1" -o none
  for i in $(seq 1 60); do
    rev=$(az containerapp show -g "$RG" -n "$APP" --query "[properties.latestRevisionName,properties.latestReadyRevisionName]" -o tsv | sort -u | wc -l)
    [ "$rev" = 1 ] && break; sleep 5; done
  code=$(curl -s -o /dev/null -w '%{http_code}' "$GW/api/v1/appointments?limit=1" -H "authorization: Bearer $TOKEN")
  local img=$(az containerapp show -g "$RG" -n "$APP" --query "properties.template.containers[0].image" -o tsv)
  echo "{\"to\":\"$1\",\"image\":\"$img\",\"seconds\":$(( $(date +%s) - t0 )),\"api_status\":$code,\"at\":\"$(date -u +%FT%TZ)\"}"
}
A=$(step "$PREV"); B=$(step "$CUR")
printf '{"app":"%s","drill":"rollback %s -> %s then roll forward","steps":[%s,%s]}\n' "$APP" "$CUR" "$PREV" "$A" "$B" | tee docs/evidence/deploy/rollback.json
