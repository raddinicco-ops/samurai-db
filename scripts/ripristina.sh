#!/usr/bin/env bash
# Ripristina un backup in un database (ATTENZIONE: sovrascrive i dati esistenti).
# Uso:  ./scripts/ripristina.sh backups/jdb-20261201.dump   (oppure un file .dump.gpg scaricato da GitHub)
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; [ -f .env ] && . ./.env; set +a
F="$1"
if [[ "$F" == *.gpg ]]; then gpg -d "$F" > "${F%.gpg}"; F="${F%.gpg}"; fi
read -r -p "Sovrascrivere il database indicato in DATABASE_URL? [si/no] " ok
[ "$ok" = "si" ] || exit 1
pg_restore --clean --if-exists --no-owner -d "$DATABASE_URL" "$F"
