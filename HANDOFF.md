# HANDOFF — JorSho (جورشو) Telegram Bot

Read this first in the new chat. This file is the continuity bridge.

## Identity (locked by owner)
- Brand: **جورشو / JorSho** — “جور شو” (get matched); slogan «آشنایی امن و ناشناس، با احترام»
- Bot username: `@JorShoBot` (registered by owner in BotFather)
- Channel: `@Jor_Sho` (display name «جور شو», registered by owner)
- BotFather display name/description/avatar texts: ready-made in `docs/BRAND.md`
- Old brand «پیوند/Peyvand» was abandoned because `@peyvand` was taken.

## Status: Phases 1–11 COMPLETE (180 tests passing, ruff clean)
- Phase 1 spec: `PHASE1.md` (approved v0.3)
- Phases 2–6: registration/profiles, discovery+matching+likes, anonymous relay chat+games,
  admin/moderation with TOTP+audit, Telegram Stars payments + referrals
- Phase 7: production Docker/Caddy TLS, encrypted backups + restore drills, health/metrics/alerts,
  CI PostgreSQL job, 10k-active load harness
- Phase 8: discovery hot-path optimisation (p95 4143ms → 243ms on PG17), production preflight,
  complete admin export incl. payments, legal drafts in `docs/legal/`
- Phase 9: branding (`brand/`, `docs/BRAND.md`)
- Phase 10: server bootstrap automation (`scripts/deploy/bootstrap_server.sh`, supports `DRY_RUN=1`)
- Phase 11: web admin panel at `/admin` (Telegram Login Widget + signed sessions + CSRF + TOTP step-up),
  plus fixed a latent webhook bug (`web.run_app` is sync; bot now uses AppRunner)

## Non-negotiable invariants (do not weaken)
- Safety/report/block/account-deletion/appeal: always free, never paywalled
- Paid visibility (boost/premium) never affects hard safety filters
- Relay anonymity; contact revealed only on mutual exchange acceptance
- Pre-relay safety scanning of messages; photo consent flow (blur→accept)
- No raw Telegram ID/phone/national-ID/coordinate columns in DB (enforced by tests);
  telegram_id is AES-256-GCM + HMAC blind index only
- Retention purges run in worker crons; payment rows anonymised after account deletion
- Every privileged admin action is audit-logged; sensitive actions require TOTP step-up

## Run locally
```bash
cd telegram-dating-bot
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
cp .env.example .env   # set at least BOT_TOKEN, FIELD_ENCRYPTION_KEK, BLIND_INDEX_PEPPER
.venv/bin/python -m pytest -q     # expect: 180 passed
.venv/bin/python -m ruff check .
# Local quick DB (SQLite) + polling:
echo 'DATABASE_URL=sqlite+aiosqlite:///./dev.db' >> .env
PYTHONPATH=src:. .venv/bin/alembic upgrade head
PYTHONPATH=src:. .venv/bin/python apps/bot/main.py
# Web panel (Phase 11):
PYTHONPATH=src:. .venv/bin/python apps/admin/main.py   # http://127.0.0.1:8090/admin
```

## Production launch (remaining, on a real VPS — NOT shared cPanel hosting)
Recommended: VPS 2 vCPU / 4GB RAM / 60GB SSD, Ubuntu 24.04, Netherlands or Germany (near Telegram).
Shared cPanel hosting cannot run this stack (needs Docker + PostgreSQL/PostGIS + Redis + root).

```bash
DOMAIN=bot.example.com BOT_TOKEN='...' ADMIN_OWNER_TELEGRAM_IDS='123456789' \
  sudo -E bash scripts/deploy/bootstrap_server.sh
# then in .env: BOT_USERNAME=JorShoBot
# BotFather: set display name/description/avatar from docs/BRAND.md, then /setdomain <DOMAIN>
# Panel: https://<DOMAIN>/admin (login via Telegram widget, TOTP enrol via bot /admin)
```
Details: `docs/RUNBOOK.md`, `docs/PHASE10.md`, `docs/PHASE11.md`.

Still staging-only (never executed in sandbox): Docker/Compose on real host, Caddy TLS,
live BotFather/webhook, live Stars payment smoke test, 10k-user load run on staging hardware.

## Key docs map
- `PHASE1.md` — product spec · `docs/PHASE2.md` … `docs/PHASE11.md` — per-phase delivery notes
- `docs/BRAND.md` — brand/colors/BotFather texts · `docs/RUNBOOK.md` — operations
- `docs/RAILWAY.md` — Railway PaaS launch from GitHub (step-by-step; IaC in `.railway/railway.ts`)
- `docs/PARSPACK.md` — ParsPack PaaS launch with the Python template (`APP_FILE` shims at repo root)
- `docs/legal/TERMS_FA.md`, `PRIVACY_FA.md` — drafts (need legal review before release)
