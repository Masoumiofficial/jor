# ران‌بوک عملیات (فاز ۷)

راهنمای استقرار production، بکاپ/ریستور، مانیتورینگ و مقیاس‌پذیری. فرض‌ها: میزبان **خارج از ایران** (دسترسی پایدار به Telegram API و webhook)، دامنه با DNS به میزبان، و رازها فقط در `.env` روی سرور (هرگز در Git).

## ۱) استقرار production

پیش‌شرط‌ها روی سرور: Docker Engine + Compose v2، پورت‌های 80/443 آزاد، DNS دامنه روی سرور.

```bash
cp .env.example .env   # پر کردن: BOT_TOKEN, FIELD_ENCRYPTION_KEK, BLIND_INDEX_PEPPER,
                       # WEBHOOK_SECRET, ADMIN_OWNER_TELEGRAM_IDS, DOMAIN, POSTGRES_PASSWORD,
                       # BACKUP_ENCRYPTION_PASSPHRASE, ALERT_WEBHOOK_URL
# پیش‌چک production (env/DB/Redis/storage/BotFather) — باید بدون fail تمام شود
.venv/bin/python scripts/deploy/preflight.py --strict
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.prod.yml ps   # bot باید healthy شود
curl -fsS https://$DOMAIN/healthz
```

- TLS با Caddy خودکار صادر/تمدید می‌شود (`deploy/Caddyfile`). `/metrics` و `/readyz` از بیرون 404 هستند؛ `/healthz` عمومی است.
- در استارت، ربات webhook را با secret token ثبت می‌کند؛ برای دیدن وضعیت: `docker compose logs bot | grep webhook`.
- مایگریشن خودکار با سرویس `migrate` قبل از bot/worker اجرا می‌شود (ترتیب با `depends_on` قفل شده).
- **Polling فقط برای توسعه است.** در production فقط webhook؛ چند نمونهٔ bot پشت لودبالانسر فقط با `USE_REDIS_FSM=true` و webhook مجاز است (نشست FSM در Redis). ورکر را یکی نگه دارید: کرون‌های arq در هر نمونهٔ اضافی تکرار می‌شوند (تسک‌ها idempotent و claim اتمیک‌اند، اما کرون تکراری کار اضافی و ریسک هم‌زمانی تحویل همگانی دارد).

## ۲) بکاپ رمز‌شده (روزانه با کرون میزبان)

```bash
# crontab -e  (هر روز 03:30 UTC)
30 3 * * * cd /opt/dating-bot && BACKUP_DIR=/opt/backups BACKUP_RETENTION_DAYS=21 ./scripts/deploy/backup.sh >> /var/log/dating-bot-backup.log 2>&1
```

یا با کانتینر یک‌بارمصرف: `docker compose --profile backups run --rm backup` (خروجی در volume‏‏ `backups`).

- رمزنگاری AES-256-CBC با PBKDF2، کلید از `BACKUP_ENCRYPTION_PASSPHRASE`؛ کنار هر بکاپ فایل `.sha256` ساخته می‌شود و ریستور آن را verify می‌کند.
- نگه‌داری پیش‌فرض ۲۱ روز (بازهٔ مجاز طراحی ۱۴ تا ۳۰ روز). بکاپ‌ها را به یک مقصد خارج از همین سرور کپی کنید (دسترسی ماشین به همان volume کافی نیست).
- کلید رمز بکاپ را جدا از سرور نگه دارید؛ بدون آن بازیابی ممکن نیست. در سندباکس/CI به‌صورت دوره‌ای دریل بگیرید.

## ۳) ریستور و دریل فصلی

```bash
# دریل (هر فصل، روی محیط جدا): اسکرچ‌دی‌بی می‌سازد، ریستور می‌کند، نسخه و شمارش را چاپ می‌کند، اسکرچ را حذف می‌کند
./scripts/deploy/restore_drill.sh /path/to/dating_bot-....dump.enc

# ریستور واقعی (مخرب): تأیید دقیق باید نام دیتابیس مقصد باشد
RESTORE_CONFIRM=dating_bot ./scripts/deploy/restore.sh /path/to/backup.dump.enc
```

- اگر دریل پاس نشد، تا رفع مشکل بکاپ را «موجود» حساب نکنید؛ لاگ را بررسی و یک بکاپ تازه بگیرید.
- پس از ریستور واقعی: `alembic current` باید روی head باشد؛ سپس bot/worker را ری‌استارت کنید.

## ۴) مانیتورینگ و هشدار

- **لiveness/readiness:** `GET /healthz` (بدون وابستگی) و `GET /readyz` (SELECT 1 روی دیتابیس) روی پورت داخلی bot (8080).
- **متریکس:** `GET /metrics` (متن Prometheus: آپدیت‌های پردازش‌شده، خطاها، uptime) — فقط از داخل شبکهٔ کانتینرها scrape شود.
- **هشدار خطای هندلر:** اگر `ALERT_WEBHOOK_URL` ست باشد، هر خطای هندل نشده یک POST JSON (فقط نام نوع خطا، بدون بدنهٔ آپدیت) به آن endpoint می‌فرستد.
- **هلث‌چک ترکیبی (کرون ساعتی):**

```bash
# 17 * * * * cd /opt/dating-bot && .venv/bin/python scripts/deploy/healthcheck.py --strict-heartbeat --bot-url=https://$DOMAIN/healthz || <ارسال هشدار دلخواه شما>
```

(در کانتینر از `python scripts/deploy/healthcheck.py` استفاده کنید؛ heartbeat ورکر در Redis با کلید `dating_bot:worker:heartbeat` و TTL پانزده‌دقیقه‌ای نوشته می‌شود.)

- لاگ‌ها ساختارمند و بدون محتوای پیام‌اند؛ روتیشن در prod کامپوز روی 10MB×5 تنظیم شده است. برای هشدار روی خطای 5xx پروکسی/قطعی webhook، caddy لاگ stdout می‌دهد — آن را هم به سیستم هشدار خود وصل کنید.

## ۵) مقیاس و تست بار

- تعریف قفل‌شدهٔ «۱۰هزار فعال»: پروفایل active با last_seen در ۳۰ روز اخیر؛ هدف بار = ۱۰٬۰۰۰ کاربر سیدشده با اوج هم‌زمانی قابل تنظیم.
- اجرا روی PostgreSQL واقعی (اعداد SQLite به‌علت write سریالی معنادار نیستند):

```bash
.venv/bin/python scripts/loadtest.py \
  --database-url postgresql+asyncpg://... --users 10000 --concurrency 200
# آستانه‌های p95 پیش‌فرض: discovery<300ms, like/chat<200ms, precheckout<100ms (سطح سرویس)
```

- تنظیم پول DB در env: `DB_POOL_SIZE` (پیش‌فرض ۱۰) + `DB_MAX_OVERFLOW` (۲۰) به‌ازای هر پروسس؛ مجموع را زیر `max_connections` پستگرس نگه دارید.
- رفتار در برابر 429 تلگرام از قبل در لایه‌های ارسال (outbox claim اتمیک، broadcast با سرعت کف‌شدهٔ ۲۰/ثانیه، retry آپدیت با idempotency) پیاده شده است؛ هنگام بار غیرعادی اول لاگ 429 و طول صف outbox را بررسی کنید.

## ۶) بازگشت (Rollback)

1. برگرداندن ایمیج قبلی: تگ ایمیج قبلی را در compose برگردانید و `up -d bot worker`.
2. اگر مایگریشن جدید اسکیما را جلو برده: `alembic downgrade <rev قبلی>` (چرخهٔ همهٔ مایگریشن‌ها در CI روی PG تست می‌شود).
3. اگر دیتا خراب شده: توقف bot/worker → ریستور آخرین بکاپ سالم (بخش ۳) → بالا آوردن سرویس‌ها.

## ۷) چک‌لیست حوادث رایج

- **webhook کار نمی‌کند:** `curl https://$DOMAIN/healthz`، لاگ ثبت webhook در استارت bot، مطمئن شوید `WEBHOOK_SECRET` و `WEBHOOK_URL` یکی‌اند و Caddy گواهی گرفته است.
- **کاربران پیام تکراری می‌گیرند:** idempotency آپدیت (۲۴–۷۲ساعته) فعال است؛ لاگ `duplicate update skipped` را بسنجید — اگر زیاد است، VPN-killing سمت کاربر محتمل است و رفتار درست است.
- **ورکر متوقف به نظر می‌رسد:** `healthcheck.py --strict-heartbeat` سن heartbeat را می‌دهد؛ لاگ arq و Redis را چک کنید.
- **حجم دیتابیس:** پرج‌های خودکار (عکس تأیید، پیام‌های منقضی، شواهد گزارش، آپدیت‌های پردازش‌شده) در کرون‌های worker فعال‌اند؛ در صورت رشد غیرعادی ابتدا شمارش سطرهای `messages` منقضی و `processed_updates` را ببینید.

## ۸) بوت‌استرپ خودکار سرور تازه (فاز ۱۰)

روی سرور Ubuntu/Debian خام، یک دستور همه‌چیز را آماده می‌کند (Docker، فایروال
با ترتیب امن SSH، swap، `.env` با سکرت تازه، کرون بکاپ، استک production و preflight):

```bash
DOMAIN=bot.example.com BOT_TOKEN='...' ADMIN_OWNER_TELEGRAM_IDS='123456789' \
  sudo -E bash scripts/deploy/bootstrap_server.sh
# بازبینی بدون اجرا:
DRY_RUN=1 DOMAIN=bot.example.com BOT_TOKEN='...' ADMIN_OWNER_TELEGRAM_IDS='1' \
  bash scripts/deploy/bootstrap_server.sh
```

جزئیات در `docs/PHASE10.md`. سکرت‌های تولیدشده فقط در `.env` سرور (با `chmod 600`)
هستند؛ بکاپ آن‌ها خارج از سرور وظیفهٔ مالک است.

## ۹) پنل مدیریت وب (فاز ۱۱)

- آدرس: `https://<DOMAIN>/admin` (سرویس `admin` داخلی پشت Caddy؛ پورت عمومی باز نیست).
- ورود: ویجت تلگرام — نیازمند `/setdomain` در BotFather روی همان دامنه و
  ست‌کردن `BOT_USERNAME` در `.env`. فعال‌سازی TOTP از داخل ربات (`/admin`) انجام می‌شود.
- اقدامات حساس (مسدودسازی، همگانی، خروجی، بازپرداخت) در پنل هم TOTP تازه می‌خواهند.
- سلامت سرویس: `docker compose exec admin python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/admin/healthz')"` (این مسیر از اینترنت عمومی مسدود است).
- اگر ویجت لود نشد: اول `/setdomain`، بعد در دسترس بودن `https://telegram.org` از مرورگر مدیر، و مقدار `BOT_USERNAME`.
- جزئیات و ماتریس دسترسی در `docs/PHASE11.md`.
