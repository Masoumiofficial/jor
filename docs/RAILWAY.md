# دیپلوی روی Railway (PaaS) — قدم‌به‌قدم

این راهنما پروژه را از گیت‌هاب روی **Railway** بالا می‌آورد: سه سرویس از یک ریپو
(`bot` وبهوکی + `worker` + پنل وب `admin`) + ‏Postgres + Redis + یک باکت S3.
دامنه اختصاصی لازم نیست؛ از ساب‌دامین‌های `*.up.railway.app` استفاده می‌شود.

> مسیر production روی VPS با Docker/Caddy در `docs/RUNBOOK.md` است و دست‌نخورده می‌ماند؛
> این مسیر PaaS جایگزین قدم‌به‌قدم معادل آن است.

## قواعد قبل از شروع

- **سکرت‌ها را داخل چت یا گیت‌هاب نگذارید**؛ فقط در پنل Railway وارد می‌شوند.
- سرویس‌ها از برنچ **`main`** دیپلوی می‌شوند. پس اول کد این برنچ کاری را در `main` مرج کنید:
  در گیت‌هاب ریپو ← Pull requests ← New pull request ← مقایسه `main` ← `arena/47cb9db8-jor` ← Create و Merge.
- هر سه سرویس همیشه روشن‌اند (`bot`/`admin`/`worker` + دیتابیس‌ها)، پس پلن/اعتبار مناسب Railway لازم است؛ مصرف را در داشبورد پایش کنید.
- فقط **یک رپلیکا** برای هر سرویس نگه دارید؛ مخصوصاً worker نباید چند نسخه شود (کرون‌های پاک‌سازی تکراری اجرا می‌شوند).

## مرحله ۱ — ساخت پروژه و متغیرهای مشترک

1. در [railway.com](https://railway.com) با گیت‌هاب وارد شوید و **New Project** با نام `jorsho` بسازید.
2. وارد تنظیمات پروژه شوید و در بخش **Shared Variables** این چهار متغیر را بسازید (در همه سرویس‌ها با ارجاع مشترک استفاده می‌شوند تا کلید رمزنگاری و pepper همه‌جا یکی بماند):

   | متغیر | مقدار |
   |---|---|
   | `BOT_TOKEN` | توکن ربات از BotFather |
   | `FIELD_ENCRYPTION_KEK` | خروجی دستور ساخت کلید (پایین) — ۳۲ بایت base64 |
   | `BLIND_INDEX_PEPPER` | یک رشته تصادفی بلند |
   | `ADMIN_OWNER_TELEGRAM_IDS` | آیدی **عددی** تلگرام مالک (نه یوزرنیم)، اگر چند نفرند با ویرگول جدا |

   ساخت مقادیر روی کامپیوتر خودتان (خروجی را فقط داخل پنل Railway پیست کنید):

   ```bash
   python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"  # FIELD_ENCRYPTION_KEK
   openssl rand -hex 32                                                            # BLIND_INDEX_PEPPER
   openssl rand -hex 32                                                            # WEBHOOK_SECRET (مرحله ۶)
   ```

   ⚠️ اگر بعداً `FIELD_ENCRYPTION_KEK` را عوض کنید، داده‌های رمز‌شده قبلی خوانا نخواهند بود؛ قبل از هر تغییر، بکاپ بگیرید.

## مرحله ۲ — باکت استوریج (عکس‌ها)

فایل‌های عکس و مدیا بین bot/worker/admin مشترک‌اند و فضای هر سرویس جدا و موقت است، پس استوریج لوکال به کار نمی‌آید و پروژه از S3 استفاده می‌کند:

1. روی بوم پروژه **+ New → Bucket**، نام `storage` و منطقه **`ams`** (Amsterdam؛ منطقه بعد از ساخت قابل تغییر نیست).
2. اگر Railway تغییرات را Staged نشان داد، **Deploy** را بزنید.

## مرحله ۳ — دیتابیس‌ها

1. **+ New → Database → PostgreSQL** با نام `Postgres`
2. **+ New → Database → Redis** با نام `Redis`

(نام‌ها دقیقاً همین باشند تا ارجاع‌های مرحله ۵ کار کنند.)

## مرحله ۴ — ساخت سه سرویس از گیت‌هاب

برای هر کدام: **+ New → GitHub Repo** ← انتخاب `Masoumiofficial/jor` و برنچ `main` ← نام سرویس طبق جدول.
بعد در تنظیمات همان سرویس (**Settings**) این موارد را بگذارید:

| تنظیم | bot | admin | worker |
|---|---|---|---|
| Builder | Dockerfile | Dockerfile | Dockerfile |
| Dockerfile Path | `Dockerfile` | `Dockerfile` | `Dockerfile` |
| Start Command | `python scripts/deploy/run_paas_service.py bot` | `python scripts/deploy/run_paas_service.py admin` | `python scripts/deploy/run_paas_service.py worker` |
| Healthcheck Path | `/healthz` | `/admin/healthz` | خالی |
| Healthcheck Timeout | `180` | `180` | — |
| Restart Policy | پیش‌فرض (On Failure) | پیش‌فرض | پیش‌فرض |

نکته مهاجرت: اسکریپت شروع، `alembic upgrade head` را با قفل advisory روی Postgres بین هر سه سرویس سریال می‌کند تا در دیپلوی اول روی هم نیفتند.

## مرحله ۵ — متغیرهای هر سرویس

در زبانه **Variables** هر سرویس، با دکمه افزودن متغیر/ارجاع (یا Raw Editor) این‌ها را بگذارید.
ارجاع‌ها را با سینتکس `${{...}}` بنویسید تا با تغییر credentialها خودکار به‌روز شوند:

مشترک در هر سه سرویس:

```dotenv
APP_ENV=production
DATABASE_URL=${{Postgres.DATABASE_URL}}
REDIS_URL=${{Redis.REDIS_URL}}
BOT_TOKEN=${{shared.BOT_TOKEN}}
FIELD_ENCRYPTION_KEK=${{shared.FIELD_ENCRYPTION_KEK}}
BLIND_INDEX_PEPPER=${{shared.BLIND_INDEX_PEPPER}}
ADMIN_OWNER_TELEGRAM_IDS=${{shared.ADMIN_OWNER_TELEGRAM_IDS}}
BOT_USERNAME=JorShoBot
STORAGE_PROVIDER=s3
S3_ENDPOINT_URL=${{storage.ENDPOINT}}
S3_REGION=${{storage.REGION}}
S3_ACCESS_KEY_ID=${{storage.ACCESS_KEY_ID}}
S3_SECRET_ACCESS_KEY=${{storage.SECRET_ACCESS_KEY}}
S3_BUCKET_PHOTOS=${{storage.BUCKET}}
S3_BUCKET_EVIDENCE=${{storage.BUCKET}}
S3_BUCKET_MEDIA=${{storage.BUCKET}}
```

فقط روی سرویس **bot** اضافه کنید:

```dotenv
BOT_MODE=webhook
USE_REDIS_FSM=true
WEBHOOK_SECRET=<openssl rand -hex 32>
WEBHOOK_URL=<در مرحله بعد، بعد از ساخت دامنه>
```

- `PORT` و `WEBHOOK_PORT`/`ADMIN_PANEL_PORT` را ست نکنید؛ Railway پورت را با `$PORT` می‌دهد و برنامه خودش آن را می‌خواند.
- `DATABASE_URL` رایلوی با پیشوند `postgresql://` است؛ برنامه آن را خودکار به `postgresql+asyncpg://` تبدیل می‌کند.
- یک باکت برای هر سه نوع (photos/evidence/media) کافی است چون کلید آبجکت‌ها uuid و پیشونددارند و با هم تداخل ندارند.

## مرحله ۶ — دامنه‌ها و وبهوک

1. سرویس **bot** ← Settings → Networking → **Generate Domain**؛ دامنه‌ای مثل `bot-production-xxxx.up.railway.app` می‌گیرید. (اگر از شما Target Port خواست، همان مقدار متغیر `PORT` خود سرویس را بگذارید.)
2. روی bot متغیر `WEBHOOK_URL=https://<bot-domain>/webhook` را اضافه کنید و سرویس را **Redeploy** کنید.
3. سرویس **admin** ← Settings → Networking → **Generate Domain**.
4. در BotFather:
   - دستور `/setdomain` و دامنه **admin** (فقط هاست، بدون `https://` و بدون مسیر)؛
   - نام/توضیح/آواتار آماده در `docs/BRAND.md` (آواتار: `brand/avatar.png` با `/setuserpic`).

## مرحله ۷ — بررسی و تست دود (smoke test)

1. لاگ هر سرویس را باز کنید؛ باید مهاجرت، بعد `webhook registered` (bot) و `starting admin panel` (admin) را ببینید.
2. در مرورگر:
   - `https://<bot-domain>/healthz` ← `{"status":"ok"}`
   - `https://<bot-domain>/readyz` ← `{"status":"ready"}`
   - `https://<admin-domain>/admin/healthz` ← پاسخ سلامت پنل
3. با حساب مالک در تلگرام `/start` را بزنید، یک ثبت‌نام آزمایشی بروید و در بات `/admin` ثبت **TOTP** مالک را انجام دهید (طبق `HANDOFF.md`)؛ بعد `https://<admin-domain>/admin` با ویجت ورود تلگرام باز می‌شود.
4. یک عکس پروفایل آزمایشی آپلود کنید و در پنل بررسی عکس ببینیدش؛ یعنی استوریج S3 بین bot و admin درست وصل است.

از این به بعد هر پوش روی `main` هر سه سرویس را خودکار دیپلوی می‌کند.

## نکات و تفاوت‌ها با مسیر VPS

- روی دامنه عمومی bot، مسیرهای `/metrics` و `/readyz` هم قابل دسترسی‌اند (در VPS ‏Caddy آن‌ها را مسدود می‌کند)؛ محتوای متریکس فقط شمارنده و آپ‌تایم است، ولی در صورت نیاز بعدی می‌توان روی دامنه اختصاصی/پروکسی آن‌ها را بست.
- بکاپ دیتابیس در Railway از بخش خود Postgres (PITR/بکاپ‌های داشبورد) گرفته می‌شود؛ اسکریپت‌های بکاپ رمز‌شده پروژه برای میزبان Docker هستند و روی PaaS اجرا نمی‌شوند.
- برنامه از PostGIS استفاده نمی‌کند، پس Postgres مدیریتی Railway کافی است.
- اگر میزان مصرف بالا رفت: تنظیمات Replicas را **برای worker** بالا نبرید؛ اول سراغ بهینه‌سازی دیتابیس/Redis بروید (به `docs/RUNBOOK.md` مراجعه کنید).

## مسیر جایگزین: Infrastructure as Code

فایل [`.railway/railway.ts`](../.railway/railway.ts) همین توپولوژی (هر سه سرویس + Postgres + Redis + باکت `storage` در منطقه ams + همه ارجاع‌های بالا) را تعریف می‌کند و تنظیمات داشبورد فایل‌های `railway.json` (منسوخ) را لازم ندارد.

1. در داشبورد یک پروژه خالی `jorsho` بسازید و متغیرهای مشترک مرحله ۱ را وارد کنید.
2. [Railway CLI](https://docs.railway.com/cli) را نصب و `railway login` + `railway link` کنید.
3. در ریشه ریپو: `npm install` (SDK تعریف‌شده در `package.json`)، بعد `railway config plan` (بازبینی؛ مقادیر سکرت پنهان می‌مانند) و `railway config apply`.
4. از اینجا مراحل ۶ و ۷ (ساخت دامنه‌ها، `WEBHOOK_URL` روی bot و `/setdomain`) روی داشبورد انجام می‌شود.

⚠️ فقط **یکی** از دو مسیر (داشبورد دستی یا IaC) را برای ساخت سرویس‌ها بروید، نه هر دو؛ وگرنه سرویس تکراری ساخته می‌شود.
اگر بعد از apply، پلن باز هم `Create bucket storage` نشان داد، باکت `storage` را دستی از داشبورد بسازید (مرحله ۲) و سرویس‌ها را Redeploy کنید.
