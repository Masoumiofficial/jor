#!/usr/bin/env bash
# Restore an encrypted backup into a target PostgreSQL database.
#
# Usage:  ./scripts/deploy/restore.sh <backup.dump.enc> [target_database_url]
# Safety: RESTORE_CONFIRM must exactly equal the target database name
# (the last path segment of the target URL), e.g. RESTORE_CONFIRM=dating_bot_drill
# Without TARGET_DATABASE_URL argument, DATABASE_URL is the target.
set -euo pipefail

: "${BACKUP_ENCRYPTION_PASSPHRASE:?BACKUP_ENCRYPTION_PASSPHRASE is required}"
backup_file="${1:?usage: restore.sh <backup.dump.enc> [target_database_url]}"
target_url="${2:-${TARGET_DATABASE_URL:-${DATABASE_URL:?DATABASE_URL or TARGET_DATABASE_URL is required}}}"

# Normalise SQLAlchemy drivers for libpq tools and strip query params.
pg_url="$(printf '%s' "$target_url" | sed -e 's/postgresql+asyncpg:/postgresql:/' -e 's/postgresql+psycopg:/postgresql:/' -e 's/?.*$//')"
db_name="$(printf '%s' "$pg_url" | sed -e 's#.*/\([^/]*\)$#\1#')"

if [ "${RESTORE_CONFIRM:-}" != "$db_name" ]; then
  echo "refusing to restore: set RESTORE_CONFIRM=$db_name to target database '$db_name'" >&2
  exit 1
fi

# Verify integrity when a manifest sits next to the backup.
if [ -f "$backup_file.sha256" ]; then
  (cd "$(dirname "$backup_file")" && sha256sum -c "$(basename "$backup_file").sha256" >/dev/null)
fi

tmp_dump="$(mktemp)"
trap 'rm -f "$tmp_dump"' EXIT
openssl enc -d -aes-256-cbc -pbkdf2 \
  -pass env:BACKUP_ENCRYPTION_PASSPHRASE -in "$backup_file" -out "$tmp_dump"

pg_restore --clean --if-exists --no-owner --no-privileges \
  --dbname="$pg_url" "$tmp_dump"

echo "restore complete into database '$db_name'"
