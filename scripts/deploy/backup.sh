#!/usr/bin/env bash
# Encrypted PostgreSQL backup with SHA-256 manifest and retention pruning.
#
# Usage:  BACKUP_ENCRYPTION_PASSPHRASE=... DATABASE_URL=postgresql+asyncpg://... \
#         ./scripts/deploy/backup.sh
# Optional env: BACKUP_DIR (default ./backups), BACKUP_RETENTION_DAYS (default 21).
# The dump is taken with pg_dump custom format, encrypted with
# AES-256-CBC + PBKDF2 (openssl enc), and a .sha256 sidecar is written.
# Never prints secrets or connection strings.
set -euo pipefail

: "${BACKUP_ENCRYPTION_PASSPHRASE:?BACKUP_ENCRYPTION_PASSPHRASE is required}"
: "${DATABASE_URL:?DATABASE_URL is required}"

backup_dir="${BACKUP_DIR:-./backups}"
retention_days="${BACKUP_RETENTION_DAYS:-21}"
mkdir -p "$backup_dir"

# pg_dump speaks libpq URLs; strip the SQLAlchemy driver decorations.
pg_url="$(printf '%s' "$DATABASE_URL" | sed -e 's/postgresql+asyncpg:/postgresql:/' -e 's/postgresql+psycopg:/postgresql:/')"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
file="$backup_dir/dating_bot-$stamp.dump.enc"

pg_dump "$pg_url" -Fc --no-owner --no-privileges \
  | openssl enc -aes-256-cbc -pbkdf2 -salt \
      -pass env:BACKUP_ENCRYPTION_PASSPHRASE -out "$file"

(cd "$backup_dir" && sha256sum "$(basename "$file")" > "$(basename "$file").sha256")

# Retention: delete encrypted dumps (and manifests) older than the window.
find "$backup_dir" -maxdepth 1 -name 'dating_bot-*.dump.enc' -mtime "+$retention_days" -delete
find "$backup_dir" -maxdepth 1 -name 'dating_bot-*.dump.enc.sha256' -mtime "+$retention_days" -delete

echo "backup written: $file"
