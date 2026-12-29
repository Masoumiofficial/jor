# فاز ۱۱ — پنل مدیریت وب (تحویل مالک: مورد ۱، پس از برندینگ و اتوماسیون لانچ)

پنل وب فارسی (RTL) روی سرویس‌های موجود فاز ۵/۶ سوار شده است؛ هیچ منطق دامنهٔ
جدیدی نساخته و همهٔ کنترل‌های دسترسی، حسابرسی و TOTP همان مسیر تلگرامی را
اعمال می‌کنند. هدف: کار روزمرهٔ نظارت (صف گزارش، عکس، تجدیدنظر، جست‌وجو،
پرداخت) بدون نیاز به چت تلگرام انجام شود.

## معماری

- `src/dating_bot/interfaces/admin_panel/app.py` — اپلیکیشن aiohttp (بدون
  فریم‌ورک/دارایی خارجی جدید؛ HTML سروررندر + CSS درون‌خطی با پالت برند جورشو).
- `src/dating_bot/interfaces/admin_panel/auth.py` — احراز هویت و سشن:
  - **ورود با Telegram Login Widget**: امضای HMAC payload با کلید مشتق از
    `BOT_TOKEN` به‌صورت محلی بازبینی می‌شود (بدون فراخوانی شبکه)؛ تازگی
    `auth_date` (پیش‌فرض ≤ ۲۴ ساعت) الزامی است.
  - سپس `AdminService.ensure_admin` همان لیست‌های env و نقش‌های DB مسیر
    تلگرام را اعمال می‌کند — یک منبع حقیقت برای «چه کسی مدیر است».
  - سشن: کوکی امضاشدهٔ بدون وضعیت (`base64url(JSON).HMAC`) با کلید مشتق از
    `FIELD_ENCRYPTION_KEK` (سکرت تازه‌ای لازم نیست)؛ `HttpOnly` و در
    production با `Secure`.
  - نقش/فعال بودن در **هر درخواست** از DB تازه خوانده می‌شود
    (`AdminService.get_context`)؛ غیرفعال‌کردن مدیر از پنل بی‌درنگ اثر دارد.
  - CSRF: توکن دومقاومتی (کوکی + فیلد فرم یا هدر `X-CSRF-Token`) روی همهٔ POSTها.
- `apps/admin/main.py` — نقطهٔ ورود (`python apps/admin/main.py`).
- سرویس جدا در `docker-compose.prod.yml` با نام `admin` روی پورت داخلی ۸۰۹۰؛
  Caddy مسیر `/admin*` را به آن پروکسی می‌کند و `/admin/healthz` را عمومی
  مسدود می‌کند (هم‌ردیف `/metrics` و `/readyz`).

## صفحات و سطوح دسترسی

سطوح دسترسی دقیقاً ماتریس فاز ۵ (`_PERMISSIONS`) را منعکس می‌کنند:

| صفحه | مسیر | نقش |
|---|---|---|
| داشبورد (آمار ۲۴ ساعته + ۱۰ رویداد حسابرسی اخیر) | `/admin` | همه |
| صف گزارش‌ها + جزئیات + تصمیم (رد/بدون اقدام/اخطار/تعلیق/مسدود) | `/admin/reports` | owner, moderator |
| درخواست‌های تجدیدنظر | `/admin/appeals` | owner, moderator |
| بررسی عکس (پروفایل، احراز هویت، عکس چت نگه‌داشته‌شده) با نمایش درون‌خطی | `/admin/photos` | owner, moderator |
| جست‌وجوی پیام (فقط هش عبارت در حسابرسی) | `/admin/search` | owner, moderator |
| مشاهدهٔ گفت‌وگو | `/admin/conversations/{id}` | owner, moderator |
| کارت کاربر + اخطار/تعلیق/بن/رفع | `/admin/users/{id}` | owner, moderator (اقدام) |
| پرداخت‌های اخیر استارز + بازپرداخت | `/admin/payments` | owner |
| ارسال همگانی | `/admin/broadcast` | owner |
| خروجی کامل کاربر (JSON دانلودی) | `/admin/export` | owner |
| حسابرسی | `/admin/audit` | owner |
| مدیریت مدیران (فعال/غیرفعال، بازنشانی TOTP) | `/admin/admins` | owner |

## گام‌های امنیتی اضافه بر مسیر تلگرام

- **Step-up با TOTP واقعی**: پنل قبل از مسدودسازی (از کارت گزارش یا کارت
  کاربر)، ارسال همگانی، خروجی و بازپرداخت، کد TOTP را با
  `AdminService.verify_totp` (با replay-guard) بازبینی می‌کند — فقط
  «فعال بودن TOTP» کافی نیست.
- بازپرداخت: checkbox تأیید صریح + TOTP؛ شناسهٔ پرداخت تلگرام هیچ‌جا نمایش
  داده نمی‌شود؛ رویداد `payment_refund` در حسابرسی ثبت می‌شود.
- خروجی کاربر: دانلود JSON با `Content-Disposition`؛ همان محدودیت‌های سرویس
  (دلیل ≥ ۵ نویسه، ثبت حسابرسی) — تست: moderator رد می‌شود، owner با TOTP می‌گیرد.
- عکس‌ها: `Cache-Control: no-store`، تشخیص نوع از روی magic bytes، هدرهای
  `nosniff`/`X-Frame-Options: DENY`/`Referrer-Policy: no-referrer` روی همهٔ پاسخ‌ها.
- تمام محتوای پویا با `html.escape` رندر می‌شود.

## راه‌اندازی (production)

1. در BotFather: دستور `/setdomain` و ثبت دامنهٔ پنل (مثلاً `bot.example.com`).
2. در `.env`: مقدار `BOT_USERNAME` (نام کاربری ربات) ست شود. (کلید سشن از
   `FIELD_ENCRYPTION_KEK` مشتق می‌شود؛ متغیر تازه‌ای لازم نیست.)
3. با `docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build`
   سرویس `admin` بالا می‌آید؛ ورود در `https://<DOMAIN>/admin/login`.
4. فعال‌سازی TOTP همچنان از داخل ربات (`/admin`) انجام می‌شود.

تنظیمات جدید (`config.py` / `.env.example`): `ADMIN_PANEL_HOST`، `ADMIN_PANEL_PORT`،
`ADMIN_PANEL_SESSION_TTL_SECONDS` (پیش‌فرض ۲۸۸۰۰)، `ADMIN_PANEL_AUTH_MAX_AGE_SECONDS`
(پیش‌فرض ۸۶۴۰۰).

## اصلاح همراه (باگ webhook)

اسموک‌تست اجرای واقعی پنل نشان داد `web.run_app` در aiohttp همگام است و
داخل حلقهٔ در حال اجرا (`asyncio.run`) خطا می‌دهد. مسیر webhook ربات هم همین
الگو را داشت (`await web.run_app(...)`) و در staging می‌سوخت — هر دو به
الگوی `AppRunner`/`TCPSite` مهاجرت کردند.

## تست‌ها

`tests/integration/test_admin_panel.py` (۷ تست): ویجت و ریدایرکت بدون ورود،
امضای جعلی و کاربر غیرمدیر رد می‌شوند، داشبورد و صف گزارش برای owner،
ممنوعیت support از گزارش‌ها، تصمیم moderator با CSRF (بدون توکن ۴۰۳)،
مسدودسازی فقط با TOTP تازه (کد غلط رد، کد درست قفل replay را هم رد می‌کند)،
خروجی فقط owner+TOTP. اسموک‌تست دستی: اجرای `apps/admin/main.py`، `/admin/healthz`،
صفحهٔ ورود، و ریدایرکت ۳۰۲ بدون سشن.

**مجموع تست‌ها: ۱۸۰ پاس، ruff تمیز.**
