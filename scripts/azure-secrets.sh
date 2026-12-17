#!/usr/bin/env bash
# Create the runtime secrets in Key Vault once (idempotent). Values are generated here and never printed.
set -euo pipefail
cd "$(dirname "$0")/.."
KV=$(python -c "import json;print(json.load(open('infra/.foundation-outputs.json'))['kvName']['value'])")
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
gen() { python -c "import secrets,string;a=string.ascii_letters+string.digits;print('Sh-'+''.join(secrets.choice(a) for _ in range(28))+'-9',end='')"; }
ensure() {  # name generator
  if az keyvault secret show --vault-name "$KV" -n "$1" --query id -o tsv >/dev/null 2>&1; then echo "exists: $1"; return; fi
  "$2" > "$TMP/v"; az keyvault secret set --vault-name "$KV" -n "$1" --file "$TMP/v" --encoding utf-8 -o none; echo "created: $1"
}
rsa() { MSYS_NO_PATHCONV=1 docker run --rm sh-dev python -c "
from cryptography.hazmat.primitives.asymmetric import rsa; from cryptography.hazmat.primitives import serialization as s; import base64
k=rsa.generate_private_key(public_exponent=65537,key_size=2048)
print(base64.b64encode(k.private_bytes(s.Encoding.PEM,s.PrivateFormat.PKCS8,s.NoEncryption())).decode(),end='')"; }
hexkey() { python -c "import secrets;print(secrets.token_hex(32),end='')"; }
ensure jwt-private-key rsa
ensure demo-user-password gen
ensure service-account-password gen
ensure patient-ref-hmac-key hexkey
ensure alert-webhook-token hexkey
