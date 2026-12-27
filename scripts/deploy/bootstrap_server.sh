#!/usr/bin/env bash
# JorSho production bootstrap for Ubuntu 22.04/24.04 (Phase 10).
#
# Run ON the fresh server:
#   DOMAIN=bot.example.com BOT_TOKEN='...' ADMIN_OWNER_TELEGRAM_IDS='123456789' \
#     sudo -E bash scripts/deploy/bootstrap_server.sh
#
# Optional env: APP_DIR (default /opt/dating-bot), GIT_REPO_URL + GIT_REF
# (clone when APP_DIR is empty), BOT_USERNAME, BACKUP_DIR (default $APP_DIR/backups),
# DRY_RUN=1 prints every command instead of executing (safe anywhere).
set -euo pipefail

DRY_RUN="${DRY_RUN:-0}"
APP_DIR="${APP_DIR:-/opt/dating-bot}"
BACKUP_DIR="${BACKUP_DIR:-$APP_DIR/backups}"
DOMAIN="${DOMAIN:-}"
BOT_TOKEN="${BOT_TOKEN:-}"
ADMIN_OWNER_TELEGRAM_IDS="${ADMIN_OWNER_TELEGRAM_IDS:-}"

SUDO=""
if [ "$(id -u)" -ne 0 ]; then SUDO="sudo"; fi

run() {
  echo "+ $*"
  if [ "$DRY_RUN" != "1" ]; then
    $SUDO "$@"
  fi
}

note() { echo "==> $*"; }
warn() { echo "WARN: $*" >&2; }

# --- preconditions -----------------------------------------------------------
note "checking prerequisites"
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release
  case "${ID:-}" in
    ubuntu|debian) ;;
    *) warn "non-Ubuntu/Debian OS detected (${ID:-unknown}); continuing anyway" ;;
  esac
fi
missing=0
for var in DOMAIN BOT_TOKEN ADMIN_OWNER_TELEGRAM_IDS; do
  if [ -z "${!var}" ]; then
    warn "$var is not set"
    missing=1
  fi
done
if [ "$missing" = "1" ] && [ "$DRY_RUN" != "1" ]; then
  echo "required env missing: DOMAIN BOT_TOKEN ADMIN_OWNER_TELEGRAM_IDS" >&2
  exit 1
fi

# --- base packages + Docker ----------------------------------------------------
note "installing base packages and Docker"
run apt-get update
run apt-get install -y ca-certificates curl git ufw openssl postgresql-client docker.io docker-compose-v2
run systemctl enable --now docker

# --- firewall + swap -------------------------------------------------------------
note "configuring firewall (ssh first, then 80/443)"
run ufw allow OpenSSH
run ufw allow 80/tcp
run ufw allow 443/tcp
run ufw --force enable

note "ensuring swap"
if ! (command -v swapon >/dev/null 2>&1 && swapon --show | grep -q .); then
  if [ "$DRY_RUN" = "1" ]; then
    echo "+ fallocate -l 2G /swapfile && mkswap /swapfile && swapon /swapfile (skipped in dry-run)"
  else
    $SUDO fallocate -l 2G /swapfile || $SUDO dd if=/dev/zero of=/swapfile bs=1M count=2048
    $SUDO chmod 600 /swapfile
    $SUDO mkswap /swapfile
    $SUDO swapon /swapfile
    grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | $SUDO tee -a /etc/fstab >/dev/null
  fi
else
  echo "swap already active"
fi

# --- application directory -------------------------------------------------------
note "preparing application directory: $APP_DIR"
if [ ! -f "$APP_DIR/docker-compose.yml" ]; then
  if [ -n "${GIT_REPO_URL:-}" ]; then
    run git clone "${GIT_REPO_URL}" "$APP_DIR"
    if [ -n "${GIT_REF:-}" ] && [ "$DRY_RUN" != "1" ]; then
      git -C "$APP_DIR" checkout "${GIT_REF}"
    fi
  elif [ "$DRY_RUN" = "1" ]; then
    echo "+ (dry-run) would clone/copy the repository into $APP_DIR"
  else
    echo "no docker-compose.yml in $APP_DIR and GIT_REPO_URL unset; copy the project there first" >&2
    exit 1
  fi
fi
run mkdir -p "$BACKUP_DIR"

# --- environment file with generated secrets --------------------------------------
env_file="$APP_DIR/.env"
set_env() {
  local key="$1" value="$2"
  value="$(printf '%s' "$value" | sed 's/[&]/\\&/g')"
  if grep -q "^${key}=" "$env_file" 2>/dev/null; then
    $SUDO sed -i "s#^${key}=.*#${key}=${value}#" "$env_file"
  else
    echo "${key}=${value}" | $SUDO tee -a "$env_file" >/dev/null
  fi
}

if [ ! -f "$env_file" ]; then
  note "creating $env_file with generated secrets"
  if [ "$DRY_RUN" = "1" ]; then
    echo "+ cp .env.example $env_file && generate KEK/pepper/webhook-secret/db-password/backup-passphrase (not executed)"
  else
    $SUDO cp "$APP_DIR/.env.example" "$env_file"
    set_env APP_ENV production
    set_env BOT_MODE webhook
    set_env FIELD_ENCRYPTION_KEK "$(openssl rand -base64 32)"
    set_env BLIND_INDEX_PEPPER "$(openssl rand -hex 32)"
    set_env WEBHOOK_SECRET "$(openssl rand -hex 32)"
    set_env POSTGRES_PASSWORD "$(openssl rand -hex 24)"
    set_env BACKUP_ENCRYPTION_PASSPHRASE "$(openssl rand -hex 32)"
    set_env USE_REDIS_FSM true
    $SUDO chmod 600 "$env_file"
  fi
else
  note "keeping existing $env_file (secrets not regenerated)"
  if [ "$DRY_RUN" != "1" ]; then $SUDO chmod 600 "$env_file"; fi
fi
if [ "$DRY_RUN" = "1" ]; then
  echo "+ would set DOMAIN/BOT_TOKEN/ADMIN_OWNER_TELEGRAM_IDS/WEBHOOK_URL in $env_file"
else
  if [ -n "$DOMAIN" ]; then set_env DOMAIN "$DOMAIN"; fi
  if [ -n "$BOT_TOKEN" ]; then set_env BOT_TOKEN "$BOT_TOKEN"; fi
  if [ -n "$ADMIN_OWNER_TELEGRAM_IDS" ]; then set_env ADMIN_OWNER_TELEGRAM_IDS "$ADMIN_OWNER_TELEGRAM_IDS"; fi
  if [ -n "${BOT_USERNAME:-}" ]; then set_env BOT_USERNAME "${BOT_USERNAME}"; fi
  if [ -n "$DOMAIN" ]; then set_env WEBHOOK_URL "https://${DOMAIN}/webhook"; fi
fi

# --- daily encrypted backup cron ---------------------------------------------------
note "installing daily backup cron (03:30 UTC)"
cron_line="30 3 * * * cd $APP_DIR && BACKUP_DIR=$BACKUP_DIR ./scripts/deploy/backup.sh >> $BACKUP_DIR/backup.log 2>&1 # dating-bot-backup"
if [ "$DRY_RUN" = "1" ]; then
  echo "+ crontab: $cron_line"
else
  (crontab -l 2>/dev/null | grep -v 'dating-bot-backup' || true; echo "$cron_line") | crontab -
fi

# --- build + start + verify ----------------------------------------------------------
note "building and starting production stack"
compose=(docker compose -f "$APP_DIR/docker-compose.yml" -f "$APP_DIR/docker-compose.prod.yml")
if [ "$DRY_RUN" = "1" ]; then
  echo "+ ${compose[*]} up -d --build"
  echo "+ ${compose[*]} run --rm bot python scripts/deploy/preflight.py"
else
  "${compose[@]}" up -d --build
  note "waiting for bot health endpoint"
  healthy=0
  for _ in $(seq 1 30); do
    if "${compose[@]}" exec -T bot python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=5)" 2>/dev/null; then
      healthy=1
      break
    fi
    sleep 5
  done
  if [ "$healthy" != "1" ]; then
    echo "bot did not become healthy; inspect: ${compose[*]} logs bot" >&2
    exit 1
  fi
  note "running production preflight"
  "${compose[@]}" run --rm bot python scripts/deploy/preflight.py
fi

note "bootstrap complete"
cat <<'NEXT'
Next steps:
  1. In BotFather make sure the bot name/avatar/description match docs/BRAND.md
     (avatar: brand/avatar.png), then send /start to the bot and complete setup.
  2. Enrol TOTP for the owner from Telegram: /admin -> enable 2FA.
  3. Verify https://<DOMAIN>/healthz and test a full user flow.
  4. Copy /opt/dating-bot/backups OFF this server regularly (see docs/RUNBOOK.md).
  5. Run the restore drill once after the first backup: scripts/deploy/restore_drill.sh
NEXT
