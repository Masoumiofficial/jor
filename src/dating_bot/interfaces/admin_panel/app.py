"""Web admin panel application (Phase 11).

Server-rendered Persian panel on top of the existing AdminService /
ModerationService / PaymentService — the same permission checks, audit
log and TOTP step-up as the Telegram /admin commands (the panel never
weakens them; it only adds Telegram Login Widget authentication, signed
sessions and CSRF protection on top).

Routes (all under /admin, published by Caddy in production):
  GET  /admin/healthz                 liveness (no auth; blocked publicly)
  GET  /admin/login                   Telegram Login Widget
  GET  /admin/auth/telegram           widget callback -> signed session
  POST /admin/logout
  GET  /admin                         dashboard stats (+ recent audit, owner)
  GET  /admin/reports[/{id}]         moderation queue + detail/decide
  GET  /admin/appeals                 appeal queue + decide
  GET  /admin/photos                  photo review queues + inline images
  GET  /admin/search                  message keyword search (audited)
  GET  /admin/conversations/{id}      conversation oversight (audited)
  GET  /admin/users/{id}              user card + warn/suspend/ban actions
  GET  /admin/broadcast               owner broadcast (TOTP step-up)
  GET  /admin/export                  owner per-user JSON export (TOTP)
  GET  /admin/payments                recent Stars transactions + refund
  GET  /admin/audit                   audit log (owner)
  GET  /admin/admins                  admin list, enable/disable, TOTP reset
"""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from aiohttp import web

from dating_bot.domain.errors import DomainError
from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.storage import make_storage
from dating_bot.interfaces.admin_panel.auth import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    create_session_token,
    new_csrf_token,
    parse_session_token,
    verify_telegram_login,
)
from dating_bot.interfaces.admin_panel.views import (
    DECISION_FA,
    ERROR_FA,
    FLASH_FA,
    REASON_FA,
    ROLE_FA,
    STAT_LABELS_FA,
    csrf_field,
    esc,
    fmt_dt,
    layout,
    totp_field,
)
from dating_bot.repositories.payments import PaymentRepository
from dating_bot.repositories.users import UserRepository
from dating_bot.services.admin_service import AdminContext, AdminService
from dating_bot.services.moderation_service import DECISIONS, ModerationService
from dating_bot.services.payment_service import PaymentService

log = logging.getLogger(__name__)

_SETTINGS_KEY: web.AppKey[Settings] = web.AppKey("settings")
_SESSION_FACTORY_KEY: web.AppKey[Any] = web.AppKey("session_factory")
_BOT_KEY: web.AppKey[Any] = web.AppKey("bot")
_PHOTOS_KEY: web.AppKey[Any] = web.AppKey("photos")
_EVIDENCE_KEY: web.AppKey[Any] = web.AppKey("evidence")
_MEDIA_KEY: web.AppKey[Any] = web.AppKey("media")


# --- plumbing ---------------------------------------------------------------------


@web.middleware
async def _security_headers(request: web.Request, handler: Any) -> web.StreamResponse:
    response = await handler(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.path.startswith("/admin") and request.path != "/admin/login":
        response.headers["Cache-Control"] = "no-store"
    return response


@asynccontextmanager
async def _svc(request: web.Request) -> AsyncIterator[tuple[Any, AdminService, ModerationService]]:
    app = request.app
    settings: Settings = app[_SETTINGS_KEY]
    async with app[_SESSION_FACTORY_KEY]() as session:
        admin = AdminService(session, settings, app[_MEDIA_KEY], app[_PHOTOS_KEY], app[_EVIDENCE_KEY])
        moderation = ModerationService(session, settings, app[_MEDIA_KEY], app[_PHOTOS_KEY], app[_EVIDENCE_KEY])
        yield session, admin, moderation


def _csrf_of(request: web.Request) -> str:
    return request.cookies.get(CSRF_COOKIE, "")


def _csrf_valid(request: web.Request, form: Any) -> bool:
    expected = _csrf_of(request)
    provided = ""
    try:
        provided = str(form.get("csrf", "") or "")
    except Exception:  # noqa: BLE001 - non-form bodies have no csrf field
        provided = ""
    if not provided:
        provided = request.headers.get("X-CSRF-Token", "")
    return bool(expected) and secrets.compare_digest(expected, provided)


def _is_secure(request: web.Request, settings: Settings) -> bool:
    if settings.app_env == "production":
        return True
    forwarded = request.headers.get("X-Forwarded-Proto", "")
    return forwarded == "https" or request.url.scheme == "https"


async def _current_ctx(request: web.Request) -> AdminContext:
    """Resolve the signed session to a fresh AdminContext (DB-checked)."""
    settings: Settings = request.app[_SETTINGS_KEY]
    payload = parse_session_token(settings, request.cookies.get(SESSION_COOKIE, ""))
    if payload is None:
        raise web.HTTPFound("/admin/login")
    draft = AdminContext(
        admin_id=str(payload["admin_id"]),
        user_id=str(payload["user_id"]),
        telegram_id=int(payload["telegram_id"]),
        role=str(payload.get("role", "")),
    )
    async with request.app[_SESSION_FACTORY_KEY]() as session:
        admin = AdminService(session, settings)
        try:
            return await admin.get_context(draft)
        except DomainError:
            raise web.HTTPFound("/admin/login") from None


def _html(
    request: web.Request,
    ctx: AdminContext | None,
    title: str,
    body: str,
    *,
    status: int = 200,
    flash: str | None = None,
    error: str | None = None,
) -> web.Response:
    text = layout(
        title,
        role=ctx.role if ctx else None,
        csrf=_csrf_of(request),
        body=body,
        flash=flash,
        error=error,
    )
    return web.Response(text=text, content_type="text/html", charset="utf-8", status=status)


def _domain_error(request: web.Request, ctx: AdminContext | None, exc: DomainError) -> web.Response:
    code = exc.code
    if code in ("admin_forbidden", "admin_disabled"):
        status = 403
    elif code.endswith("_not_found") or code == "photo_no_longer_available":
        status = 404
    else:
        status = 400
    message = ERROR_FA.get(code, f"خطا رخ داد ({code}).")
    return _html(request, ctx, "خطا", "<p>بازگشت به <a href=\"/admin\">داشبورد</a></p>", status=status, error=message)


def _csrf_error(request: web.Request, ctx: AdminContext) -> web.Response:
    return _html(
        request,
        ctx,
        "خطا",
        "<p>بازگشت به <a href=\"/admin\">داشبورد</a></p>",
        status=403,
        error="توکن امنیتی فرم نامعتبر است. صفحه را تازه‌سازی کنید و دوباره تلاش کنید.",
    )


def _flash_of(request: web.Request) -> str | None:
    key = request.query.get("msg", "")
    return FLASH_FA.get(key)


def _sniff_image_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF":
        return "image/webp"
    if data[:3] == b"GIF":
        return "image/gif"
    return "application/octet-stream"


def _priority_class(score: int) -> str:
    if score >= 100:
        return "high"
    if score >= 50:
        return "mid"
    return "low"


# --- auth -------------------------------------------------------------------------


async def healthz(request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def login_page(request: web.Request) -> web.Response:
    settings: Settings = request.app[_SETTINGS_KEY]
    # Already signed in? Straight to the dashboard.
    if parse_session_token(settings, request.cookies.get(SESSION_COOKIE, "")) is not None:
        raise web.HTTPFound("/admin")
    username = (settings.bot_username or "").lstrip("@")
    if username:
        widget = (
            '<script async src="https://telegram.org/js/telegram-widget.js?22" '
            f'data-telegram-login="{esc(username)}" data-size="large" '
            'data-auth-url="/admin/auth/telegram" data-request-access="write"></script>'
        )
        setup_hint = ""
    else:
        widget = ""
        setup_hint = (
            '<div class="hint">متغیر <code>BOT_USERNAME</code> تنظیم نشده است. '
            "نام کاربری ربات را در فایل .env وارد کنید تا ویجت ورود نمایش داده شود.</div>"
        )
    body = f"""
<h1>ورود مدیران</h1>
<div class="card">
  <p>ورود فقط با حساب تلگرامیِ مدیر انجام می‌شود. دکمهٔ زیر را با همان حسابی بزنید که در فهرست مدیران ربات ثبت شده است.</p>
  {widget}
  {setup_hint}
  <p class="muted">راه‌اندازی ربات: در BotFather دستور <code>/setdomain</code> را بزنید و دامنهٔ همین پنل (مثلاً <code>bot.example.com</code>) را ثبت کنید.</p>
</div>
"""
    return _html(request, None, "ورود", body)


async def telegram_auth(request: web.Request) -> web.Response:
    settings: Settings = request.app[_SETTINGS_KEY]
    fields = dict(request.query)
    telegram_id = verify_telegram_login(
        fields,
        settings.bot_token,
        max_age_seconds=settings.admin_panel_auth_max_age_seconds,
    )
    if telegram_id is None:
        return _html(
            request,
            None,
            "خطا",
            '<p><a href="/admin/login">بازگشت به ورود</a></p>',
            status=403,
            error="احراز هویت تلگرام نامعتبر یا منقضی است. دوباره وارد شوید.",
        )
    async with request.app[_SESSION_FACTORY_KEY]() as session:
        admin = AdminService(session, settings)
        try:
            ctx = await admin.ensure_admin(telegram_id)
        except DomainError as exc:
            return _domain_error(request, None, exc)
    if ctx is None:
        return _html(
            request,
            None,
            "خطا",
            '<p><a href="/admin/login">بازگشت به ورود</a></p>',
            status=403,
            error="این حساب تلگرام در فهرست مدیران نیست.",
        )
    secure = _is_secure(request, settings)
    ttl = settings.admin_panel_session_ttl_seconds
    response = web.HTTPFound("/admin")
    response.set_cookie(
        SESSION_COOKIE,
        create_session_token(settings, ctx),
        path="/admin",
        max_age=ttl,
        httponly=True,
        secure=secure,
        samesite="Lax",
    )
    response.set_cookie(
        CSRF_COOKIE,
        new_csrf_token(),
        path="/admin",
        max_age=ttl,
        httponly=True,
        secure=secure,
        samesite="Lax",
    )
    raise response


async def logout(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    response = web.HTTPFound("/admin/login?msg=logged_out")
    response.del_cookie(SESSION_COOKIE, path="/admin")
    response.del_cookie(CSRF_COOKIE, path="/admin")
    raise response


# --- dashboard --------------------------------------------------------------------


async def dashboard(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    async with _svc(request) as (_session, admin, _mod):
        try:
            stats = await admin.stats(ctx)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
        audit_rows = []
        if ctx.is_owner:
            try:
                audit_rows = await admin.list_audit(ctx, limit=10)
            except DomainError:
                audit_rows = []
    cards = "".join(
        f'<div class="stat"><div class="num">{esc(stats.get(key, 0))}</div>'
        f'<div class="lbl">{esc(label)}</div></div>'
        for key, label in STAT_LABELS_FA.items()
    )
    audit_html = ""
    if ctx.is_owner:
        rows = "".join(
            f"<tr><td>{fmt_dt(e.created_at)}</td><td>{esc(e.actor_role)}</td>"
            f"<td>{esc(e.action)}</td><td>{esc(e.target_type or '—')}:{esc(e.target_id or '—')}</td></tr>"
            for e in audit_rows
        )
        audit_html = (
            "<h2>آخرین رویدادهای حسابرسی</h2>"
            f'<table><tr><th>زمان</th><th>نقش</th><th>اقدام</th><th>هدف</th></tr>{rows}</table>'
            '<p><a href="/admin/audit">مشاهدهٔ همهٔ حسابرسی</a></p>'
        )
    body = f'<h1>داشبورد</h1><div class="grid">{cards}</div>{audit_html}'
    return _html(request, ctx, "داشبورد", body, flash=_flash_of(request))


# --- reports ----------------------------------------------------------------------


async def reports_list(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    async with _svc(request) as (_session, _admin, moderation):
        try:
            queue = await moderation.list_queue(ctx, limit=50)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    csrf = _csrf_of(request)
    rows = ""
    for view in queue:
        r = view.report
        rows += (
            "<tr>"
            f'<td><span class="badge {_priority_class(view.priority_score)}">{esc(view.priority_score)}</span></td>'
            f"<td>{esc(REASON_FA.get(r.reason_code, r.reason_code))}</td>"
            f'<td><a href="/admin/users/{esc(r.target_user_id)}">{esc(view.target_nickname)}</a></td>'
            f"<td>{esc(view.reporter_nickname)}</td>"
            f"<td>{esc(r.risk_score)}</td><td>{esc(view.prior_reports_24h)}</td>"
            f"<td>{fmt_dt(r.created_at)}</td>"
            f'<td><a class="btn sm" href="/admin/reports/{esc(r.id)}">بررسی</a></td>'
            "</tr>"
        )
    if not rows:
        rows = '<tr><td colspan="8" class="muted">صف گزارش‌ها خالی است.</td></tr>'
    body = (
        "<h1>صف گزارش‌ها</h1>"
        "<table><tr><th>اولویت</th><th>دلیل</th><th>کاربر گزارش‌شده</th><th>گزارش‌دهنده</th>"
        f"<th>ریسک</th><th>گزارش‌های ۲۴ ساعت اخیر</th><th>زمان</th><th></th></tr>{rows}</table>"
        f'<span hidden>{esc(csrf)}</span>'
    )
    return _html(request, ctx, "گزارش‌ها", body, flash=_flash_of(request))


async def report_detail(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    report_id = request.match_info["report_id"]
    async with _svc(request) as (_session, _admin, moderation):
        try:
            view = await moderation.get_report(ctx, report_id)
            details = await moderation.report_details_text(ctx, view.report)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    r = view.report
    csrf = _csrf_of(request)
    options = "".join(
        f'<option value="{esc(d)}">{esc(DECISION_FA.get(d, d))}</option>' for d in sorted(DECISIONS)
    )
    conversation_link = (
        f'<p>گفت‌وگو: <a href="/admin/conversations/{esc(r.conversation_id)}">مشاهدهٔ گفت‌وگو</a></p>'
        if r.conversation_id
        else ""
    )
    body = f"""
<h1>جزئیات گزارش</h1>
<div class="card">
  <p><strong>دلیل:</strong> {esc(REASON_FA.get(r.reason_code, r.reason_code))} ({esc(r.reason_code)})</p>
  <p><strong>گزارش‌شده:</strong> <a href="/admin/users/{esc(r.target_user_id)}">{esc(view.target_nickname)}</a></p>
  <p><strong>گزارش‌دهنده:</strong> {esc(view.reporter_nickname)}</p>
  <p><strong>امتیاز ریسک:</strong> {esc(r.risk_score)} &nbsp; <strong>اولویت:</strong> {esc(view.priority_score)}</p>
  <p><strong>زمان ثبت:</strong> {fmt_dt(r.created_at)} &nbsp; <strong>وضعیت:</strong> {esc(r.status)}</p>
  {conversation_link}
  <h2>شرح گزارش</h2>
  <p>{esc(details or "— بدون شرح —")}</p>
</div>
<div class="card">
  <h2>تصمیم‌گیری</h2>
  <form method="post" action="/admin/reports/{esc(r.id)}/decide">
    {csrf_field(csrf)}
    <label>تصمیم</label>
    <select name="decision" id="decision">{options}</select>
    <label>دلیل تصمیم (برای کاربر و حسابرسی ثبت می‌شود)</label>
    <textarea name="reason" rows="3" required minlength="3"></textarea>
    <div id="totp-wrap"><label>کد تأیید دومرحله‌ای — فقط برای «مسدودسازی کاربر» لازم است</label>
      <input type="text" name="totp" inputmode="numeric" autocomplete="one-time-code" dir="ltr" style="text-align:left"></div>
    <p><button class="btn" type="submit">ثبت تصمیم</button></p>
  </form>
</div>
<script>
(function(){{var s=document.getElementById('decision'),w=document.getElementById('totp-wrap');
function f(){{w.style.opacity=(s.value==='banned')?'1':'0.45';}}s.addEventListener('change',f);f();}})();
</script>
"""
    return _html(request, ctx, "جزئیات گزارش", body)


async def report_decide(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    report_id = request.match_info["report_id"]
    decision = str(form.get("decision", ""))
    reason = str(form.get("reason", ""))
    async with _svc(request) as (_session, admin, moderation):
        try:
            if decision == "banned":
                await admin.verify_totp(ctx, str(form.get("totp", "")))
            await moderation.decide_report(ctx, report_id, decision, reason)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    raise web.HTTPFound("/admin/reports?msg=report_decided")


# --- appeals ----------------------------------------------------------------------


async def appeals_list(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    async with _svc(request) as (_session, _admin, moderation):
        try:
            appeals = await moderation.list_appeals(ctx, limit=50)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    csrf = _csrf_of(request)
    cards = ""
    for view in appeals:
        a = view.appeal
        cards += f"""
<div class="card">
  <p><strong>کاربر:</strong> <a href="/admin/users/{esc(a.user_id)}">{esc(view.appellant_nickname)}</a>
     &nbsp;<span class="muted">{fmt_dt(a.created_at)}</span></p>
  <p>{esc(view.reason_text or "—")}</p>
  <form method="post" action="/admin/appeals/{esc(a.id)}/decide">
    {csrf_field(csrf)}
    <label>یادداشت تصمیم (اختیاری)</label>
    <input type="text" name="note">
    <p>
      <button class="btn sm" type="submit" name="action" value="accept">پذیرش و رفع مجازات</button>
      <button class="btn danger sm" type="submit" name="action" value="reject">رد درخواست</button>
    </p>
  </form>
</div>"""
    if not cards:
        cards = '<div class="card muted">درخواست تجدیدنظری در انتظار نیست.</div>'
    return _html(request, ctx, "تجدیدنظرها", f"<h1>درخواست‌های تجدیدنظر</h1>{cards}", flash=_flash_of(request))


async def appeal_decide(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    appeal_id = request.match_info["appeal_id"]
    accept = str(form.get("action", "")) == "accept"
    note = str(form.get("note", "")).strip() or None
    async with _svc(request) as (_session, _admin, moderation):
        try:
            await moderation.decide_appeal(ctx, appeal_id, accept=accept, note=note)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    raise web.HTTPFound("/admin/appeals?msg=appeal_decided")


# --- photo review -----------------------------------------------------------------


async def _nickname_of(session: Any, settings: Settings, user_id: str) -> str:
    profile = await UserRepository(session, settings).get_profile(user_id)
    return (profile.nickname if profile and profile.nickname else "—") or "—"


async def photos_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    async with _svc(request) as (session, _admin, moderation):
        settings: Settings = request.app[_SETTINGS_KEY]
        try:
            profile_photos = await moderation.pending_profile_photos(ctx, limit=24)
            verifications = await moderation.pending_verifications(ctx, limit=24)
            chat_photos = await moderation.pending_chat_photos(ctx, limit=24)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
        profile_cards = ""
        for photo in profile_photos:
            nick = await _nickname_of(session, settings, photo.user_id)
            profile_cards += _photo_card(
                kind="profile",
                photo_id=photo.id,
                img_src=f"/admin/photos/profile/{photo.id}",
                caption=f"{esc(nick)} — {fmt_dt(photo.created_at)}",
                csrf=_csrf_of(request),
            )
        verification_cards = ""
        for attempt in verifications:
            nick = await _nickname_of(session, settings, attempt.user_id)
            verification_cards += _photo_card(
                kind="verification",
                photo_id=attempt.id,
                img_src=f"/admin/photos/verification/{attempt.id}",
                caption=f"{esc(nick)} — ژست: {esc(attempt.gesture)} — انقضا: {fmt_dt(attempt.expires_at)}",
                csrf=_csrf_of(request),
            )
        chat_cards = ""
        for message in chat_photos:
            nick = await _nickname_of(session, settings, message.sender_id)
            chat_cards += _photo_card(
                kind="chat",
                photo_id=message.id,
                img_src=f"/admin/photos/chat/{message.id}",
                caption=f"{esc(nick)} — {fmt_dt(getattr(message, 'created_at', None))}",
                csrf=_csrf_of(request),
            )
    body = f"""
<h1>بررسی عکس‌ها</h1>
<h2>عکس پروفایل در انتظار</h2>
<div class="photo-grid">{profile_cards or '<p class="muted">موردی نیست.</p>'}</div>
<h2>عکس‌های احراز هویت در انتظار</h2>
<div class="photo-grid">{verification_cards or '<p class="muted">موردی نیست.</p>'}</div>
<h2>عکس چت نگه‌داشته‌شده برای بازبینی</h2>
<div class="photo-grid">{chat_cards or '<p class="muted">موردی نیست.</p>'}</div>
"""
    return _html(request, ctx, "بررسی عکس‌ها", body, flash=_flash_of(request))


def _photo_card(*, kind: str, photo_id: str, img_src: str, caption: str, csrf: str) -> str:
    return f"""
<div class="card">
  <img class="thumb" src="{esc(img_src)}" alt="" loading="lazy">
  <p class="muted">{caption}</p>
  <form method="post" action="/admin/photos/{esc(kind)}/{esc(photo_id)}/decide">
    {csrf_field(csrf)}
    <button class="btn sm" type="submit" name="action" value="approve">تأیید</button>
    <button class="btn danger sm" type="submit" name="action" value="reject">رد</button>
  </form>
</div>"""


async def photo_bytes(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    kind = request.match_info["kind"]
    photo_id = request.match_info["photo_id"]
    async with _svc(request) as (_session, admin, _mod):
        try:
            if kind == "profile":
                data = await admin.get_profile_photo_bytes(ctx, photo_id)
            elif kind == "verification":
                data = await admin.get_verification_photo_bytes(ctx, photo_id)
            elif kind == "chat":
                data = await admin.get_chat_photo_bytes(ctx, photo_id)
            else:
                return _domain_error(request, ctx, DomainError("photo_no_longer_available"))
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    return web.Response(
        body=data,
        content_type=_sniff_image_type(data),
        headers={"Cache-Control": "no-store"},
    )


async def photo_decide(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    kind = request.match_info["kind"]
    photo_id = request.match_info["photo_id"]
    approve = str(form.get("action", "")) == "approve"
    async with _svc(request) as (_session, _admin, moderation):
        try:
            if kind == "profile":
                await moderation.decide_profile_photo(ctx, photo_id, approve=approve)
            elif kind == "verification":
                await moderation.decide_verification(ctx, photo_id, approve=approve)
            elif kind == "chat":
                await moderation.decide_chat_photo(ctx, photo_id, approve=approve)
            else:
                return _domain_error(request, ctx, DomainError("photo_no_longer_available"))
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    raise web.HTTPFound("/admin/photos?msg=photo_decided")


# --- message search & conversation oversight ---------------------------------------


async def search_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    query = request.query.get("q", "").strip()
    results_html = ""
    if query:
        async with _svc(request) as (_session, admin, _mod):
            try:
                hits, alerted = await admin.search_messages(ctx, query)
            except DomainError as exc:
                return _domain_error(request, ctx, exc)
        items = ""
        for hit in hits:
            conv_id = getattr(hit.message, "conversation_id", "")
            items += (
                '<div class="card">'
                f"<p><strong>{esc(hit.sender_nickname)}</strong> "
                f'<span class="muted">{fmt_dt(getattr(hit.message, "created_at", None))}</span></p>'
                f"<p>{esc(hit.snippet)}</p>"
                f'<p><a href="/admin/conversations/{esc(conv_id)}">مشاهدهٔ گفت‌وگو</a></p>'
                "</div>"
            )
        warn = '<div class="hint">حجم جست‌وجوهای حساس شما از آستانه گذشته و رویداد حسابرسی ثبت شد.</div>' if alerted else ""
        empty_note = '<p class="muted">نتیجه‌ای پیدا نشد.</p>'
        results_html = f"{warn}{items or empty_note}"
    body = f"""
<h1>جست‌وجوی پیام</h1>
<div class="card">
  <p class="muted">جست‌وجو روی متن پیام‌های باقی‌مانده انجام می‌شود؛ عبارت جست‌وجو فقط به‌صورت هش در حسابرسی ثبت می‌شود.</p>
  <form method="get" action="/admin/search">
    <div class="form-row">
      <div><label>عبارت</label><input type="text" name="q" value="{esc(query)}" required></div>
      <div><button class="btn" type="submit">جست‌وجو</button></div>
    </div>
  </form>
</div>
{results_html}
"""
    return _html(request, ctx, "جست‌وجوی پیام", body)


async def conversation_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    conversation_id = request.match_info["conversation_id"]
    async with _svc(request) as (session, admin, _mod):
        settings: Settings = request.app[_SETTINGS_KEY]
        try:
            view, alerted = await admin.view_conversation(ctx, conversation_id)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
        nicknames: dict[str, str] = {}
        bubbles = ""
        for message in view.messages:
            sender_id = str(message.sender_id)
            if sender_id not in nicknames:
                nicknames[sender_id] = await _nickname_of(session, settings, sender_id)
            text = view.texts.get(message.id)
            if text is None:
                text = f"[{message.content_type}]" if message.content_type != "text" else "—"
            side = "mine" if nicknames[sender_id] == next(iter(nicknames.values())) else "other"
            bubbles += (
                f'<div class="msg {esc(side)}"><div class="muted">{esc(nicknames[sender_id])}'
                f" — {fmt_dt(getattr(message, 'created_at', None))}</div>{esc(text)}</div>"
            )
    warn = '<div class="hint">بازدیدهای حساس شما از آستانه گذشته و رویداد حسابرسی ثبت شد.</div>' if alerted else ""
    body = f"<h1>گفت‌وگو</h1>{warn}{bubbles}"
    return _html(request, ctx, "گفت‌وگو", body)


# --- users ------------------------------------------------------------------------


async def user_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    user_id = request.match_info["user_id"]
    async with _svc(request) as (session, _admin, _mod):
        settings: Settings = request.app[_SETTINGS_KEY]
        users = UserRepository(session, settings)
        user = await users.get_user(user_id)
        profile = await users.get_profile(user_id) if user is not None else None
    if user is None:
        return _domain_error(request, ctx, DomainError("target_unavailable"))
    csrf = _csrf_of(request)
    rows = [
        ("نام کاربری داخلی", f"<code>{esc(user.id)}</code>"),
        ("وضعیت حساب", esc(getattr(user, "state", "—"))),
        ("نام نمایشی", esc(getattr(profile, "nickname", None) or "—")),
        ("وضعیت پروفایل", esc(getattr(profile, "status", "—"))),
        ("سال تولد (جلالی)", esc(getattr(profile, "birth_year", None) or "—")),
        ("هدف آشنایی", esc(getattr(profile, "goal", None) or "—")),
        ("احراز هویت عکس", "دارد" if getattr(profile, "is_photo_verified", False) else "ندارد"),
        ("عضویت", fmt_dt(getattr(user, "created_at", None))),
        ("آخرین فعالیت", fmt_dt(getattr(profile, "last_seen_at", None) or getattr(user, "last_seen_at", None))),
    ]
    info = "".join(f"<tr><th style='width:220px'>{esc(k)}</th><td>{v}</td></tr>" for k, v in rows)
    bio = f'<div class="card"><h2>درباره من</h2><p>{esc(getattr(profile, "bio", None) or "—")}</p></div>'
    export_link = (
        f'<p><a class="btn sm" href="/admin/export?user_id={esc(user.id)}">خروجی کامل کاربر (مالک)</a></p>'
        if ctx.is_owner
        else ""
    )
    action_html = ""
    if ctx.role in ("owner", "moderator"):
        options = "".join(
            f'<option value="{esc(a)}">{esc(label)}</option>'
            for a, label in (
                ("warn", "اخطار"),
                ("suspend", "تعلیق"),
                ("ban", "مسدودسازی (نیازمند TOTP)"),
                ("unsuspend", "رفع تعلیق"),
                ("unban", "رفع مسدودی"),
            )
        )
        action_html = f"""
<div class="card">
  <h2>اقدام مدیریتی</h2>
  <form method="post" action="/admin/users/{esc(user.id)}/act">
    {csrf_field(csrf)}
    <label>اقدام</label><select name="action">{options}</select>
    <label>مدت تعلیق (ساعت؛ اختیاری)</label>
    <input type="number" name="duration_hours" min="1" placeholder="مثلاً 24">
    <label>دلیل (ثبت در حسابرسی)</label>
    <textarea name="reason" rows="2" required minlength="3"></textarea>
    {totp_field("کد TOTP — فقط برای مسدودسازی لازم است")}
    <p><button class="btn" type="submit">اعمال اقدام</button></p>
  </form>
</div>"""
    body = f"<h1>کاربر</h1><table>{info}</table>{bio}{export_link}{action_html}"
    return _html(request, ctx, "کاربر", body, flash=_flash_of(request))


async def user_act(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    user_id = request.match_info["user_id"]
    action = str(form.get("action", ""))
    reason = str(form.get("reason", ""))
    duration_raw = str(form.get("duration_hours", "")).strip()
    duration = int(duration_raw) if duration_raw.isdigit() and int(duration_raw) > 0 else None
    async with _svc(request) as (_session, admin, moderation):
        try:
            if action == "ban":
                await admin.verify_totp(ctx, str(form.get("totp", "")))
            await moderation.act(ctx, user_id, action, reason, duration_hours=duration)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    raise web.HTTPFound(f"/admin/users/{user_id}?msg=user_action")


# --- broadcast & export (owner, TOTP step-up) --------------------------------------


async def broadcast_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    csrf = _csrf_of(request)
    count_note = ""
    raw_n = request.query.get("n", "")
    if raw_n.isdigit():
        count_note = f'<div class="flash">همگانی برای {esc(raw_n)} گیرنده در صف ارسال قرار گرفت.</div>'
    body = f"""
<h1>ارسال همگانی</h1>
{count_note}
<div class="card">
  <p class="muted">متن برای همهٔ کاربران فعال (بدون مدیران) ارسال می‌شود و تحویل آن توسط worker با سرعت کنترل‌شده انجام می‌شود. حداکثر ۱۰۰۰ نویسه.</p>
  <form method="post" action="/admin/broadcast">
    {csrf_field(csrf)}
    <label>متن پیام</label>
    <textarea name="text" rows="4" maxlength="1000" required></textarea>
    {totp_field()}
    <p><button class="btn danger" type="submit">ارسال همگانی</button></p>
  </form>
</div>
"""
    return _html(request, ctx, "ارسال همگانی", body, flash=_flash_of(request))


async def broadcast_create(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    async with _svc(request) as (_session, admin, _mod):
        try:
            await admin.verify_totp(ctx, str(form.get("totp", "")))
            broadcast = await admin.create_broadcast(ctx, str(form.get("text", "")))
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    recipients = len(broadcast.recipient_user_ids or [])
    raise web.HTTPFound(f"/admin/broadcast?msg=broadcast_created&n={recipients}")


async def export_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    csrf = _csrf_of(request)
    user_id = request.query.get("user_id", "")
    body = f"""
<h1>خروجی کامل کاربر</h1>
<div class="card">
  <p class="muted">فقط مالک، با تأیید دومرحله‌ای و ثبت دلیل. خروجی شامل پروفایل، پرداخت‌ها و سابقهٔ تعامل است و به‌صورت فایل JSON دانلود می‌شود؛ در حسابرسی ثبت می‌شود.</p>
  <form method="post" action="/admin/export">
    {csrf_field(csrf)}
    <label>شناسهٔ داخلی کاربر</label>
    <input type="text" name="user_id" value="{esc(user_id)}" dir="ltr" style="text-align:left" required>
    <label>دلیل دریافت خروجی</label>
    <textarea name="reason" rows="2" required minlength="5"></textarea>
    {totp_field()}
    <p><button class="btn danger" type="submit">دریافت خروجی JSON</button></p>
  </form>
</div>
"""
    return _html(request, ctx, "خروجی کاربر", body, flash=_flash_of(request))


async def export_download(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    user_id = str(form.get("user_id", "")).strip()
    reason = str(form.get("reason", ""))
    async with _svc(request) as (_session, admin, _mod):
        try:
            await admin.verify_totp(ctx, str(form.get("totp", "")))
            data = await admin.export_user_data(ctx, user_id, reason)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    return web.json_response(
        data,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False, default=str),
        headers={"Content-Disposition": f'attachment; filename="jorsho-export-{user_id}.json"'},
    )


# --- payments ---------------------------------------------------------------------


async def payments_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    if not ctx.is_owner:
        return _domain_error(request, ctx, DomainError("admin_forbidden"))
    async with _svc(request) as (session, _admin, _mod):
        transactions = await PaymentRepository(session).list_recent_transactions(limit=50)
    csrf = _csrf_of(request)
    status_fa = {"completed": "تکمیل‌شده", "refunded": "بازپرداخت‌شده"}
    rows = ""
    for tx in transactions:
        user_cell = (
            f'<a href="/admin/users/{esc(tx.user_id)}"><code>{esc(str(tx.user_id)[:8])}…</code></a>'
            if tx.user_id
            else '<span class="muted">ناشناس (حساب حذف‌شده)</span>'
        )
        refund_form = ""
        if tx.status == "completed" and tx.user_id:
            refund_form = f"""
<form method="post" action="/admin/payments/{esc(tx.id)}/refund" onsubmit="return confirm('بازپرداخت انجام شود؟');">
  {csrf_field(csrf)}
  <div class="form-row">
    <div><input type="text" name="totp" inputmode="numeric" placeholder="کد TOTP" dir="ltr" style="text-align:left" required></div>
    <div><label style="margin:0"><input type="checkbox" name="confirm" value="1" required> تأیید بازپرداخت</label></div>
    <div><button class="btn danger sm" type="submit">بازپرداخت</button></div>
  </div>
</form>"""
        rows += (
            f"<tr><td>{fmt_dt(tx.created_at)}</td><td>{esc(tx.amount_stars)} {esc(tx.currency)}</td>"
            f"<td>{esc(status_fa.get(tx.status, tx.status))}</td><td>{user_cell}</td>"
            f"<td><code>{esc(str(tx.id)[:8])}…</code></td><td>{refund_form}</td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="6" class="muted">تراکنشی ثبت نشده است.</td></tr>'
    body = (
        "<h1>پرداخت‌های اخیر استارز</h1>"
        '<p class="muted">شناسهٔ پرداخت تلگرام هرگز نمایش داده نمی‌شود؛ بازپرداخت فقط با TOTP مالک و تأیید صریح انجام می‌شود.</p>'
        f"<table><tr><th>زمان</th><th>مبلغ</th><th>وضعیت</th><th>کاربر</th><th>تراکنش</th><th>بازپرداخت</th></tr>{rows}</table>"
    )
    return _html(request, ctx, "پرداخت‌ها", body, flash=_flash_of(request))


async def payment_refund(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    if not ctx.is_owner:
        return _domain_error(request, ctx, DomainError("admin_forbidden"))
    if str(form.get("confirm", "")) != "1":
        return _html(request, ctx, "خطا", "", status=400, error="تأیید بازپرداخت لازم است.")
    bot = request.app.get(_BOT_KEY)
    transaction_id = request.match_info["transaction_id"]
    async with _svc(request) as (session, admin, _mod):
        settings: Settings = request.app[_SETTINGS_KEY]
        try:
            await admin.verify_totp(ctx, str(form.get("totp", "")))
            if bot is None:
                return _html(
                    request,
                    ctx,
                    "خطا",
                    "",
                    status=503,
                    error="اتصال ربات در دسترس نیست؛ بازپرداخت از پنل ممکن نیست. از ربات استفاده کنید.",
                )
            tx = await PaymentService(session, settings).refund_transaction(bot, transaction_id)
            await admin.audit(
                ctx,
                "payment_refund",
                target_type="star_transaction",
                target_id=tx.id,
                details={"amount_stars": tx.amount_stars},
            )
            await session.commit()
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    raise web.HTTPFound("/admin/payments?msg=refund_done")


# --- audit & admins ---------------------------------------------------------------


async def audit_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    async with _svc(request) as (_session, admin, _mod):
        try:
            entries = await admin.list_audit(ctx, limit=100)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    rows = ""
    for e in entries:
        rows += (
            f"<tr><td>{fmt_dt(e.created_at)}</td><td>{esc(ROLE_FA.get(e.actor_role, e.actor_role))}</td>"
            f"<td>{esc(e.action)}</td><td>{esc(e.target_type or '—')}:{esc(e.target_id or '—')}</td>"
            f"<td>{esc(e.reason or '—')}</td></tr>"
        )
    if not rows:
        rows = '<tr><td colspan="5" class="muted">رویدادی ثبت نشده است.</td></tr>'
    body = (
        "<h1>حسابرسی</h1>"
        "<table><tr><th>زمان</th><th>نقش</th><th>اقدام</th><th>هدف</th><th>دلیل</th></tr>"
        f"{rows}</table>"
    )
    return _html(request, ctx, "حسابرسی", body, flash=_flash_of(request))


async def admins_page(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    async with _svc(request) as (_session, admin, _mod):
        try:
            admins = await admin.list_admins(ctx)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    csrf = _csrf_of(request)
    rows = ""
    for a in admins:
        state = "فعال" if a.is_active else "غیرفعال"
        state_badge = "ok" if a.is_active else "high"
        totp = "فعال" if a.totp_enabled_at else "فعال نیست"
        rows += f"""
<tr>
  <td><code>{esc(str(a.user_id)[:8])}…</code></td>
  <td>{esc(ROLE_FA.get(a.role, a.role))}</td>
  <td><span class="badge {state_badge}">{state}</span></td>
  <td>{totp}</td>
  <td>{fmt_dt(a.created_at)}</td>
  <td>
    <form method="post" action="/admin/admins/{esc(a.id)}/toggle" style="display:inline">
      {csrf_field(csrf)}{totp_field("کد TOTP")}
      <button class="btn sm" type="submit">{'غیرفعال‌کردن' if a.is_active else 'فعال‌کردن'}</button>
    </form>
    <form method="post" action="/admin/admins/{esc(a.id)}/reset-totp" style="display:inline" onsubmit="return confirm('TOTP این مدیر بازنشانی شود؟');">
      {csrf_field(csrf)}{totp_field("کد TOTP")}
      <button class="btn danger sm" type="submit">بازنشانی TOTP</button>
    </form>
  </td>
</tr>"""
    body = (
        "<h1>مدیران</h1>"
        '<p class="muted">ثبت‌نام (enrollment) کد TOTP فقط از داخل ربات انجام می‌شود؛ اینجا می‌توانید مدیر را فعال/غیرفعال یا TOTP او را بازنشانی کنید. همهٔ اقدامات با کد TOTP و ثبت حسابرسی انجام می‌شود.</p>'
        f"<table><tr><th>کاربر</th><th>نقش</th><th>وضعیت</th><th>TOTP</th><th>ایجاد</th><th>اقدام</th></tr>{rows}</table>"
    )
    return _html(request, ctx, "مدیران", body, flash=_flash_of(request))


async def _admin_step_up(request: web.Request, ctx: AdminContext, form: Any) -> web.Response | None:
    """Verify TOTP for admin-management actions; return an error response or None."""
    async with _svc(request) as (_session, admin, _mod):
        try:
            await admin.verify_totp(ctx, str(form.get("totp", "")))
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    return None


async def admin_toggle(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    target_id = request.match_info["admin_id"]
    error = await _admin_step_up(request, ctx, form)
    if error is not None:
        return error
    async with _svc(request) as (_session, admin, _mod):
        try:
            admins = await admin.list_admins(ctx)
            target = next((a for a in admins if a.id == target_id), None)
            if target is None:
                return _domain_error(request, ctx, DomainError("admin_not_found"))
            await admin.set_admin_active(ctx, target_id, active=not target.is_active)
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    raise web.HTTPFound("/admin/admins?msg=admin_updated")


async def admin_reset_totp(request: web.Request) -> web.Response:
    ctx = await _current_ctx(request)
    form = await request.post()
    if not _csrf_valid(request, form):
        return _csrf_error(request, ctx)
    error = await _admin_step_up(request, ctx, form)
    if error is not None:
        return error
    async with _svc(request) as (_session, admin, _mod):
        try:
            await admin.reset_totp(ctx, request.match_info["admin_id"])
        except DomainError as exc:
            return _domain_error(request, ctx, exc)
    raise web.HTTPFound("/admin/admins?msg=admin_updated")


# --- application factory ----------------------------------------------------------


def build_admin_panel_app(settings: Settings, session_factory: Any, bot: Any = None) -> web.Application:
    app = web.Application(middlewares=[_security_headers])
    app[_SETTINGS_KEY] = settings
    app[_SESSION_FACTORY_KEY] = session_factory
    app[_BOT_KEY] = bot
    app[_PHOTOS_KEY] = make_storage(settings, "photos")
    app[_EVIDENCE_KEY] = make_storage(settings, "evidence")
    app[_MEDIA_KEY] = make_storage(settings, "media")

    app.router.add_get("/admin/healthz", healthz)
    app.router.add_get("/admin/login", login_page)
    app.router.add_get("/admin/auth/telegram", telegram_auth)
    app.router.add_post("/admin/logout", logout)
    app.router.add_get("/admin", dashboard)
    app.router.add_get("/admin/reports", reports_list)
    app.router.add_get("/admin/reports/{report_id}", report_detail)
    app.router.add_post("/admin/reports/{report_id}/decide", report_decide)
    app.router.add_get("/admin/appeals", appeals_list)
    app.router.add_post("/admin/appeals/{appeal_id}/decide", appeal_decide)
    app.router.add_get("/admin/photos", photos_page)
    app.router.add_get("/admin/photos/{kind}/{photo_id}", photo_bytes)
    app.router.add_post("/admin/photos/{kind}/{photo_id}/decide", photo_decide)
    app.router.add_get("/admin/search", search_page)
    app.router.add_get("/admin/conversations/{conversation_id}", conversation_page)
    app.router.add_get("/admin/users/{user_id}", user_page)
    app.router.add_post("/admin/users/{user_id}/act", user_act)
    app.router.add_get("/admin/broadcast", broadcast_page)
    app.router.add_post("/admin/broadcast", broadcast_create)
    app.router.add_get("/admin/export", export_page)
    app.router.add_post("/admin/export", export_download)
    app.router.add_get("/admin/payments", payments_page)
    app.router.add_post("/admin/payments/{transaction_id}/refund", payment_refund)
    app.router.add_get("/admin/audit", audit_page)
    app.router.add_get("/admin/admins", admins_page)
    app.router.add_post("/admin/admins/{admin_id}/toggle", admin_toggle)
    app.router.add_post("/admin/admins/{admin_id}/reset-totp", admin_reset_totp)
    return app


def run_admin_panel() -> None:
    """Blocking entry point (web.run_app owns its loop; we use AppRunner)."""
    import asyncio

    from aiogram import Bot

    from dating_bot.infrastructure.config import get_settings
    from dating_bot.infrastructure.database import dispose_engine, make_session_factory
    from dating_bot.shared.logging_config import configure_logging

    settings = get_settings()
    configure_logging(settings.log_level)
    session_factory = make_session_factory(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout_seconds=settings.db_pool_timeout_seconds,
    )
    bot = Bot(token=settings.bot_token) if settings.bot_token else None
    app = build_admin_panel_app(settings, session_factory, bot=bot)

    async def _serve() -> None:
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, settings.admin_panel_host, settings.admin_panel_port)
        await site.start()
        log.info(
            "starting admin panel",
            extra={"fields": {"host": settings.admin_panel_host, "port": settings.admin_panel_port}},
        )
        try:
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()

    try:
        asyncio.run(_serve())
    finally:
        if bot is not None:
            asyncio.run(bot.session.close())
        asyncio.run(dispose_engine(session_factory))
