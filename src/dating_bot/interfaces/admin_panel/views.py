"""Server-rendered Persian (RTL) views for the web admin panel (Phase 11).

No external assets: inline CSS in the JorSho palette (docs/BRAND.md), so
the panel works behind Caddy without a build step or CDN. Every dynamic
value must pass through esc().
"""

from __future__ import annotations

import html
from datetime import datetime

ROLE_FA = {"owner": "مالک", "moderator": "ناظر", "support": "پشتیبانی"}

DECISION_FA = {
    "dismissed": "رد گزارش",
    "no_action": "بدون اقدام",
    "warned": "اخطار به کاربر",
    "suspended": "تعلیق کاربر",
    "banned": "مسدودسازی کاربر",
}

ACTION_FA = {
    "warn": "اخطار",
    "suspend": "تعلیق",
    "ban": "مسدودسازی",
    "unsuspend": "رفع تعلیق",
    "unban": "رفع مسدودی",
}

REASON_FA = {
    "underage": "کم‌سن / زیر ۱۸ سال",
    "spam": "هرزنامه و تبلیغ",
    "harassment": "آزار و اذیت",
    "scam": "کلاهبرداری",
    "inappropriate": "محتوای نامناسب",
    "impersonation": "جعل هویت",
    "other": "سایر",
}

STAT_LABELS_FA = {
    "total_users": "کل کاربران",
    "active_users": "کاربران فعال",
    "suspended_users": "کاربران تعلیق‌شده",
    "banned_users": "کاربران مسدودشده",
    "active_profiles": "پروفایل‌های فعال",
    "new_reports": "گزارش‌های جدید",
    "pending_appeals": "تجدیدنظرهای در انتظار",
    "pending_photos": "عکس‌های در انتظار بررسی",
    "active_conversations": "گفت‌وگوهای فعال",
    "flagged_messages_24h": "پیام‌های پرچم‌خورده (۲۴ ساعت)",
    "audit_actions_24h": "رویدادهای حسابرسی (۲۴ ساعت)",
}

ERROR_FA = {
    "admin_forbidden": "دسترسی کافی ندارید. این بخش برای نقش شما مجاز نیست.",
    "admin_disabled": "حساب مدیر شما غیرفعال شده است. با مالک تماس بگیرید.",
    "totp_required": "ابتدا باید احراز هویت دومرحله‌ای (TOTP) را از داخل ربات فعال کنید (/admin).",
    "totp_not_enabled": "احراز هویت دومرحله‌ای (TOTP) فعال نیست. ابتدا از داخل ربات آن را فعال کنید.",
    "totp_invalid": "کد تأیید دومرحله‌ای نامعتبر یا منقضی است. دوباره تلاش کنید.",
    "admin_reason_required": "دلیل اقدام باید دست‌کم ۳ نویسه باشد.",
    "admin_export_reason_required": "برای خروجی گرفتن از کاربر، ثبت دلیل (دست‌کم ۵ نویسه) الزامی است.",
    "admin_search_query_empty": "عبارت جست‌وجو را وارد کنید.",
    "admin_target_protected": "این هدف قابل اقدام نیست (مدیر محافظت‌شده یا اقدام روی خودتان).",
    "report_not_found": "گزارش پیدا نشد.",
    "report_already_decided": "این گزارش قبلاً تعیین تکلیف شده است.",
    "report_decision_invalid": "تصمیم انتخاب‌شده نامعتبر است.",
    "appeal_not_found": "درخواست تجدیدنظر پیدا نشد.",
    "appeal_already_decided": "این درخواست قبلاً تعیین تکلیف شده است.",
    "moderation_action_invalid": "اقدام انتخاب‌شده نامعتبر است.",
    "target_unavailable": "کاربر هدف در دسترس نیست.",
    "broadcast_text_invalid": "متن همگانی باید بین ۱ تا ۱۰۰۰ نویسه باشد.",
    "conversation_not_found": "گفت‌وگو پیدا نشد.",
    "photo_no_longer_available": "این عکس دیگر در دسترس نیست.",
    "transaction_not_found": "تراکنش پیدا نشد.",
    "charge_not_found": "این تراکنش قابل بازپرداخت نیست.",
    "admin_not_found": "مدیر پیدا نشد.",
}

FLASH_FA = {
    "report_decided": "گزارش تعیین تکلیف شد.",
    "appeal_decided": "درخواست تجدیدنظر ثبت شد.",
    "photo_decided": "تصمیم عکس ثبت شد.",
    "user_action": "اقدام روی کاربر اعمال شد.",
    "broadcast_created": "پیام همگانی در صف ارسال قرار گرفت.",
    "refund_done": "بازپرداخت با موفقیت انجام شد.",
    "admin_updated": "تغییرات مدیر ذخیره شد.",
    "logged_out": "با موفقیت خارج شدید.",
}

# (href, label, roles allowed; None = any signed-in admin)
_NAV = [
    ("/admin", "داشبورد", None),
    ("/admin/reports", "گزارش‌ها", {"owner", "moderator"}),
    ("/admin/appeals", "تجدیدنظرها", {"owner", "moderator"}),
    ("/admin/photos", "بررسی عکس‌ها", {"owner", "moderator"}),
    ("/admin/search", "جست‌وجوی پیام", {"owner", "moderator"}),
    ("/admin/payments", "پرداخت‌ها", {"owner"}),
    ("/admin/broadcast", "ارسال همگانی", {"owner"}),
    ("/admin/export", "خروجی کاربر", {"owner"}),
    ("/admin/audit", "حسابرسی", {"owner"}),
    ("/admin/admins", "مدیران", {"owner"}),
]

_CSS = """
:root{
  --petrol:#0B3B39; --teal:#0F766E; --coral:#F43F5E; --amber:#F59E0B;
  --sand:#FAF5EE; --ink:#123332; --muted:#64748B; --card:#FFFFFF; --line:#E7DFD3;
}
*{box-sizing:border-box}
body{margin:0;background:var(--sand);color:var(--ink);
  font-family:Vazirmatn,Tahoma,"Segoe UI",system-ui,sans-serif;line-height:1.7}
header{background:var(--petrol);color:#fff;padding:14px 22px;display:flex;flex-wrap:wrap;
  align-items:center;gap:16px}
header .brand{font-size:20px;font-weight:800}
header .brand .dot{color:var(--coral)}
nav{display:flex;flex-wrap:wrap;gap:4px;flex:1}
nav a{color:#CDEBE6;text-decoration:none;padding:7px 12px;border-radius:10px;font-size:14px}
nav a:hover{background:rgba(255,255,255,.12);color:#fff}
.role-badge{background:var(--amber);color:var(--petrol);border-radius:999px;
  padding:2px 12px;font-size:12px;font-weight:700}
main{max-width:1080px;margin:0 auto;padding:24px 18px 60px}
h1{font-size:24px;margin:8px 0 16px}
h2{font-size:18px;margin:26px 0 10px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;
  padding:18px;margin:14px 0;box-shadow:0 1px 3px rgba(11,59,57,.05)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.stat .num{font-size:30px;font-weight:800;color:var(--teal)}
.stat .lbl{color:var(--muted);font-size:13px}
table{width:100%;border-collapse:collapse;background:var(--card);
  border:1px solid var(--line);border-radius:14px;overflow:hidden}
th,td{padding:10px 12px;text-align:right;border-bottom:1px solid var(--line);font-size:14px;vertical-align:top}
th{background:#F3EDE2;color:var(--petrol)}
tr:last-child td{border-bottom:none}
.badge{display:inline-block;border-radius:999px;padding:1px 10px;font-size:12px;font-weight:700}
.badge.high{background:#FFE4E9;color:#9F1239}
.badge.mid{background:#FEF3C7;color:#92400E}
.badge.low{background:#E8EEF2;color:#475569}
.badge.ok{background:#CCFBF1;color:#065F46}
.muted{color:var(--muted);font-size:13px}
.btn{display:inline-block;background:var(--teal);color:#fff;border:none;border-radius:12px;
  padding:9px 18px;font-size:14px;font-weight:700;cursor:pointer;text-decoration:none;font-family:inherit}
.btn:hover{background:#0d655d}
.btn.danger{background:var(--coral)}
.btn.ghost{background:transparent;color:#fff;border:1px solid rgba(255,255,255,.5)}
.btn.sm{padding:5px 12px;font-size:13px;border-radius:9px}
input[type=text],input[type=number],textarea,select{width:100%;border:1px solid var(--line);
  border-radius:10px;padding:9px 12px;font-size:14px;font-family:inherit;background:#fff;color:var(--ink)}
label{display:block;font-size:13px;font-weight:700;margin:12px 0 4px;color:var(--petrol)}
.form-row{display:flex;gap:10px;flex-wrap:wrap;align-items:end}
.form-row>*{flex:1;min-width:160px}
.flash{background:#CCFBF1;border:1px solid #5EEAD4;color:#065F46;border-radius:12px;
  padding:10px 16px;margin:0 0 16px;font-weight:700}
.errbox{background:#FFE4E9;border:1px solid #FDA4AF;color:#9F1239;border-radius:12px;
  padding:10px 16px;margin:0 0 16px;font-weight:700}
img.thumb{max-width:230px;border-radius:12px;border:1px solid var(--line);display:block}
.photo-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}
.msg{padding:10px 14px;border-radius:12px;margin:6px 0;max-width:78%}
.msg.mine{background:#E6F4F1;border:1px solid var(--line)}
.msg.other{background:#fff;border:1px solid var(--line)}
.hint{background:#FEF3C7;border:1px solid #FDE68A;color:#92400E;border-radius:12px;
  padding:10px 16px;margin:14px 0}
code{font-family:ui-monospace,Consolas,monospace;font-size:12px;direction:ltr;display:inline-block}
"""


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def fmt_dt(value: object) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return "—" if value is None else esc(value)


def layout(
    title: str,
    *,
    role: str | None = None,
    csrf: str = "",
    body: str = "",
    flash: str | None = None,
    error: str | None = None,
) -> str:
    nav_html = ""
    header_extra = ""
    if role:
        links = []
        for href, label, roles in _NAV:
            if roles is None or role in roles:
                links.append(f'<a href="{esc(href)}">{esc(label)}</a>')
        nav_html = f"<nav>{''.join(links)}</nav>"
        header_extra = (
            f'<span class="role-badge">{esc(ROLE_FA.get(role, role))}</span>'
            f'<form method="post" action="/admin/logout" style="margin:0">'
            f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
            f'<button class="btn ghost sm" type="submit">خروج</button></form>'
        )
    flash_html = f'<div class="flash">{esc(flash)}</div>' if flash else ""
    error_html = f'<div class="errbox">{esc(error)}</div>' if error else ""
    return (
        "<!DOCTYPE html>\n"
        '<html lang="fa" dir="rtl">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{esc(title)} | جورشو</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n"
        f"<header><div class=\"brand\">جورشو<span class=\"dot\">.</span></div>"
        f"{nav_html}{header_extra}</header>\n"
        f"<main>{flash_html}{error_html}{body}</main>\n</body>\n</html>"
    )


def csrf_field(csrf: str) -> str:
    return f'<input type="hidden" name="csrf" value="{esc(csrf)}">'


def totp_field(label: str = "کد تأیید دومرحله‌ای (TOTP)") -> str:
    return (
        f'<label>{esc(label)}</label>'
        '<input type="text" name="totp" inputmode="numeric" autocomplete="one-time-code" '
        'dir="ltr" style="text-align:left" required>'
    )
