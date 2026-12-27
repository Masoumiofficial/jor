#!/usr/bin/env bash
# Restore drill: restore a backup into a scratch database, prove the
# schema + row counts survived, then drop the scratch database.
# Run quarterly (see RUNBOOK.md). Never touches the production database.
#
# Usage: ./scripts/deploy/restore_drill.sh <backup.dump.enc>
set -euo pipefail

backup_file="${1:?usage: restore_drill.sh <backup.dump.enc>}"
: "${DATABASE_URL:?DATABASE_URL is required}"

script_dir="$(cd "$(dirname "$0")" && pwd)"
pg_url="$(printf '%s' "$DATABASE_URL" | sed -e 's/postgresql+asyncpg:/postgresql:/' -e 's/postgresql+psycopg:/postgresql:/' -e 's/?.*$//')"
server_url="$(printf '%s' "$pg_url" | sed -e 's#/\([^/]*\)$#/postgres#')"
scratch="dating_bot_drill_$(date -u +%s)"
scratch_url="$(printf '%s' "$server_url" | sed -e 's#/postgres$#/'"$scratch"'#')"

cleanup() {
  psql "$server_url" -v ON_ERROR_STOP=1 -q -c "DROP DATABASE IF EXISTS \"$scratch\"" >/dev/null 2>&1 || true
}
trap cleanup EXIT

psql "$server_url" -v ON_ERROR_STOP=1 -q -c "CREATE DATABASE \"$scratch\""
TARGET_DATABASE_URL="$scratch_url" RESTORE_CONFIRM="$scratch" \
  "$script_dir/restore.sh" "$backup_file" "$scratch_url"

version="$(psql "$scratch_url" -At -c "SELECT version_num FROM alembic_version LIMIT 1")"
users_count="$(psql "$scratch_url" -At -c "SELECT count(*) FROM app_users")"
echo "drill ok: alembic_version=$version app_users=$users_count scratch=$scratch"
