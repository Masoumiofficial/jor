# فاز ۱۰ — اتوماسیون راه‌اندازی سرور (تحویل مالک: مورد ۲)

`scripts/deploy/bootstrap_server.sh` — راه‌اندازی یک سرور Ubuntu/Debian تازه
در یک دستور:

```bash
DOMAIN=bot.example.com BOT_TOKEN='...' ADMIN_OWNER_TELEGRAM_IDS='123456789' \
  sudo -E bash scripts/deploy/bootstrap_server.sh
# اختیاری: GIT_REPO_URL / GIT_REF برای کلون، APP_DIR (پیش‌فرض /opt/dating-bot)، BOT_USERNAME
```

گام‌ها:

1. بررسی پیش‌شرط‌ها (سیستم‌عامل، متغیرهای الزامی) — بدون اجرا رد می‌شود.
2. نصب پکیج‌های پایه + Docker و فعال‌سازی سرویس.
3. فایروال `ufw` — ابتدا `OpenSSH`، بعد ۸۰/۴۴۳ (ترتیب ضد قفل‌شدن SSH)، سپس فعال‌سازی.
4. ساخت swap دو گیگابایتی (در صورت نبود) + ثبت در `/etc/fstab`.
5. آماده‌سازی `APP_DIR` (کلون در صورت وجود `GIT_REPO_URL`) و پوشهٔ بکاپ.
6. ساخت `.env` از `.env.example` با سکرت‌های تولیدشدهٔ تازه
   (KEK، pepper، `WEBHOOK_SECRET`، رمز دیتابیس، passphrase بکاپ) و `chmod 600`؛
   اگر `.env` موجود باشد، سکرت‌ها بازتولید نمی‌شوند.
7. کرون بکاپ روزانه ۰۳:۳۰ UTC با مارکر `# dating-bot-backup` (قابل تکرار، بدون تکثیر).
8. `docker compose up -d --build` (با override تولید)، منتظر ماندن برای سالم شدن
   `/healthz` ربات، و اجرای `preflight.py` در انتها.

**حالت `DRY_RUN=1`**: همهٔ دستورها چاپ می‌شوند و هیچ تغییری روی سیستم اعمال
نمی‌شود — برای بازبینی امن قبل از اجرا یا تست در CI.

نکته: Dockerfile اکنون `scripts/` را هم کپی می‌کند تا `preflight.py` داخل
ایمیج ربات در گام ۸ قابل اجرا باشد.

تست‌ها: `tests/unit/test_launch_automation.py` (نحو bash، ترتیب ufw، نبود
سکرت سخت‌کدشده، و اجرای dry-run بدون ساخت `.env`).
