#!/usr/bin/env bash
# Tag the compose-built images and push them to ACR. Usage: scripts/push-images.sh <tag>
set -euo pipefail
cd "$(dirname "$0")/.."
TAG=${1:-v1}
ACR=$(python -c "import json;print(json.load(open('infra/.foundation-outputs.json'))['acrLoginServer']['value'])")
az acr login -n "${ACR%%.*}" >/dev/null
for svc in identity patient doctor-staff appointment emr lab pharmacy billing bed-ward notification gateway; do
  docker tag "smarthospital-$svc:latest" "$ACR/$svc:$TAG"; docker push -q "$ACR/$svc:$TAG"
done
docker tag smarthospital-agents:local "$ACR/agents:$TAG"; docker push -q "$ACR/agents:$TAG"
echo "pushed tag $TAG to $ACR"
