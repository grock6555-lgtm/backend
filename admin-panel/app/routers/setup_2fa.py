"""
Первоначальная настройка TOTP. Срабатывает после первого
правильного ввода пароля, если у админа `totp_confirmed=False`.

Шаги:
  GET  /setup-2fa  — показываем QR + инструкции, требуем pre_session.
  POST /setup-2fa  — проверяем код. На успехе ставим `totp_confirmed=True`,
                     выдаём full session, редирект на дашборд.

Если у админа НЕТ `totp_secret` (не должно быть, если завели через
create_admin.py — там секрет генерится сразу) — генерим на лету и
сохраняем. Это страховка для legacy-аккаунтов из 0004 миграции.
"""
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit import log_action
import logging

from ..auth import (
    COOKIE_SAMESITE,
    PRESESSION_COOKIE,
    SESSION_COOKIE,
    client_ip,
    cookie_secure,
    issue_full_session,
    read_pre_session,
    register_login_success,
)
from ..config import settings
from ..db import get_db
from ..models import Admin
from ..templating import templates
from ..totp import (
    format_secret,
    generate_secret,
    provisioning_uri,
    render_qr_svg,
    verify as verify_totp,
)


logger = logging.getLogger(__name__)


router = APIRouter()


@router.get("/setup-2fa", response_class=HTMLResponse)
async def setup_form(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    pre_admin_id = read_pre_session(request)
    if not pre_admin_id:
        return RedirectResponse("/login", status_code=303)

    admin = (await db.execute(
        select(Admin).where(Admin.id == UUID(pre_admin_id))
    )).scalar_one_or_none()
    if not admin:
        return RedirectResponse("/login", status_code=303)

    # Если уже подтверждён — никакой повторной настройки. Идём на /login/2fa.
    if admin.totp_confirmed and admin.totp_secret:
        return RedirectResponse("/login/2fa", status_code=303)

    # Гарантируем, что секрет есть. Если admin создан до 0005 миграции
    # без секрета — генерим и сохраняем.
    if not admin.totp_secret:
        admin.totp_secret = generate_secret()
        await db.commit()

    uri = provisioning_uri(admin.username, admin.totp_secret)
    qr_svg = render_qr_svg(uri)

    return templates.TemplateResponse(
        "setup_2fa.html",
        {
            "request":      request,
            "qr_svg":       qr_svg,
            "secret":       admin.totp_secret,
            "secret_grouped": format_secret(admin.totp_secret),
            "otpauth_uri":  uri,
            "username":     admin.username,
            "error":        None,
        },
    )


@router.post("/setup-2fa", response_class=HTMLResponse)
async def setup_submit(
    request: Request,
    code: str = Form(..., min_length=6, max_length=8),
    db: AsyncSession = Depends(get_db),
):
    pre_admin_id = read_pre_session(request)
    if not pre_admin_id:
        # Cookie не дошла или TTL истёк — частая причина «нажал, ничего».
        logger.warning(
            "setup-2fa без pre_session — cookie not received. ip=%s scheme=%s xfp=%s",
            client_ip(request), request.url.scheme,
            request.headers.get("x-forwarded-proto", "-"),
        )
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "error":   "Сессия логина истекла или cookie не дошла. "
                           "Войдите заново. Если повторяется — заходите "
                           "по HTTPS, либо поставьте ADMIN_COOKIE_SECURE=auto.",
            },
            status_code=400,
        )

    admin = (await db.execute(
        select(Admin).where(Admin.id == UUID(pre_admin_id))
    )).scalar_one_or_none()
    if not admin or not admin.totp_secret:
        return RedirectResponse("/login", status_code=303)

    if not verify_totp(admin.totp_secret, code):
        uri = provisioning_uri(admin.username, admin.totp_secret)
        return templates.TemplateResponse(
            "setup_2fa.html",
            {
                "request":  request,
                "qr_svg":   render_qr_svg(uri),
                "secret":   admin.totp_secret,
                "secret_grouped": format_secret(admin.totp_secret),
                "otpauth_uri": uri,
                "username": admin.username,
                "error":    "Неверный код. Проверьте время на устройстве и повторите.",
            },
            status_code=401,
        )

    admin.totp_confirmed = True
    await register_login_success(db, admin, client_ip(request))
    cookie_value, _csrf = issue_full_session(str(admin.id))

    await log_action(
        db, admin_id=str(admin.id),
        action="setup_2fa",
        ip=client_ip(request),
    )

    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        SESSION_COOKIE, cookie_value,
        httponly=True, samesite=COOKIE_SAMESITE,
        secure=cookie_secure(request),
        max_age=settings.ADMIN_SESSION_MINUTES * 60, path="/",
    )
    response.delete_cookie(PRESESSION_COOKIE, path="/")
    return response
