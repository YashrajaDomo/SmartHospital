#!/usr/bin/env bash
# Generates a git-ignored .env with fresh random secrets for docker compose.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] && { echo ".env exists - delete it to regenerate"; exit 0; }
KEY=$(openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 2>/dev/null | base64 -w0)
cat > .env <<ENV
PG_PASSWORD=$(openssl rand -hex 16)
JWT_PRIVATE_KEY=$KEY
DEMO_USER_PASSWORD=Demo-$(openssl rand -hex 6)
SERVICE_ACCOUNT_PASSWORD=$(openssl rand -hex 24)
PATIENT_REF_HMAC_KEY=$(openssl rand -hex 32)
ALERT_WEBHOOK_TOKEN=$(openssl rand -hex 16)
APPLICATIONINSIGHTS_CONNECTION_STRING=
AOAI_ENDPOINT=
SEARCH_ENDPOINT=
ENV
echo "wrote .env (demo user password: see DEMO_USER_PASSWORD)"
