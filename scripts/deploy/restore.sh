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
restore_log="$(mktemp)"
trap 'rm -f "$tmp_dump" "$restore_log"' EXIT
openssl enc -d -aes-256-cbc -pbkdf2 \
  -pass env:BACKUP_ENCRYPTION_PASSPHRASE -in "$backup_file" -out "$tmp_dump"

# pg_dump >= 17 emits `SET transaction_timeout = 0;` at the start of the
# archive. A PostgreSQL 16 server rejects that (unknown) GUC, so pg_restore
# exits 1 with "errors ignored on restore: 1" even though the rest of the
# restore succeeded. That happens whenever the client tools are newer than
# the server (e.g. a distro upgrade on the ops host, or the CI runner).
# Tolerate exactly that single known incompatibility; fail on anything else.
if pg_restore --clean --if-exists --no-owner --no-privileges \
      --dbname="$pg_url" "$tmp_dump" >"$restore_log" 2>&1; then
  cat "$restore_log"
elif grep -q 'unrecognized configuration parameter "transaction_timeout"' "$restore_log" \
  && grep -Eq 'errors ignored on restore: 1[[:space:]]*$' "$restore_log"; then
  cat "$restore_log" >&2
  echo "warning: ignored sole pg_restore error: client newer than server (transaction_timeout)" >&2
else
  cat "$restore_log" >&2
  exit 1
fi

echo "restore complete into database '$db_name'"
