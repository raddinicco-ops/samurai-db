#!/usr/bin/env bash
# Backup del database sul tuo computer (richiede pg_dump o Docker).
# Uso:  ./scripts/backup_locale.sh      -> crea backups/jdb-AAAAMMGG.dump
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; [ -f .env ] && . ./.env; set +a
mkdir -p backups
OUT="backups/jdb-$(date +%Y%m%d).dump"
if command -v pg_dump >/dev/null; then
  pg_dump "$DATABASE_URL" -Fc --no-owner --exclude-table-data=raw_payloads -f "$OUT"
else
  docker run --rm -e DATABASE_URL postgres:17 sh -c 'pg_dump "$DATABASE_URL" -Fc --no-owner --exclude-table-data=raw_payloads' > "$OUT"
fi
ls -1t backups/jdb-*.dump | tail -n +9 | xargs -r rm --   # tiene gli ultimi 8
echo "Backup salvato in $OUT"
