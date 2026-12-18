#!/usr/bin/env bash
# Local data backup (replaces Azure PostgreSQL backups): dumps every database of the compose postgres
# into backups/<UTC timestamp>.sql.gz. Restore: gunzip -c backups/<file>.sql.gz | docker compose exec -T postgres psql -U postgres
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
f="backups/$(date -u +%Y%m%dT%H%M%SZ).sql.gz"
docker compose exec -T postgres pg_dumpall -U postgres | gzip > "$f"
ls -1t backups/*.sql.gz | tail -n +15 | xargs -r rm -f   # keep the 14 newest
echo "backup written: $f"
