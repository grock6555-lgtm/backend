"""
Логин-flow:
  GET  /login         — форма (username + password).
  POST /login         — проверка пароля; если ок и TOTP подтверждён,
                         выдаём pre_session cookie и 303 → /login/2fa.
                         Если TOTP не настроен (первый вход) — 303 → /setup-2fa.
  GET  /login/2fa     — форма для 6-значного кода (требует pre_session).
  POST /login/2fa     — проверка TOTP; выдаём full session, 303 → /.
  POST /logout        — гасим обе куки.

Всё через Form-параметры (HTMX/no-JS совместимо).
"""
import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


logger = logging.getLogger(__name__)

from ..audit import log_action
from ..auth import (
    COOKIE_SAMESITE,
    PRESESSION_COOKIE,
    SESSION_COOKIE,
    client_ip,
    cookie_secure,
    find_admin_by_username,
    is_locked,
    issue_full_session,
    issue_pre_session,
    hash_password,
    password_needs_rehash,
    read_full_session,
    read_pre_session,
    register_login_failure,
    register_login_success,
    verify_password,
)
from ..config import settings
from ..db import get_db
from ..models import Admin
from ..rate_limit import check_rate_limit, reset_rate_limit
from ..templating import templates
from ..totp import verify as verify_totp


router = APIRouter()


# ─────────────────────────────────────────────────────────────────
# Шаг 1: пароль
# ─────────────────────────────────────────────────────────────────
@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request):
    if read_full_session(request):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        "login.html", {"request": request, "error": None},
    )


@router.post("/login", response_class=HTMLResponse)
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    ip = client_ip(request)
    # IP-rate-limit ДО любых тяжёлых операций. Бросает 429 на превышении.
    await check_rate_limit(
        "login_ip", ip,
        limit=settings.ADMIN_LOGIN_RATE_PER_IP,
        window=settings.ADMIN_LOGIN_RATE_WINDOW_MIN * 60,
    )

    err_generic = "Неверный логин или пароль"

    admin = await find_admin_by_username(db, username)
    if not admin or not admin.is_active:
        logger.warning(
            "Admin login rejected: username=%s reason=%s ip=%s",
            username.strip().lower(),
            "not_found_or_inactive",
            ip,
        )
        return _render_login_error(request, err_generic, status_code=401)

    locked_for = is_locked(admin)
    if locked_for is not None:
        mins = max(1, locked_for // 60)
        return _render_login_error(
            request,
            f"Аккаунт временно заблокирован. Попробуйте через ~{mins} мин.",
            status_code=423,
        )

    if not verify_password(password, admin.password_hash):
        await register_login_failure(db, admin)
        logger.warning(
            "Admin login rejected: username=%s reason=bad_password ip=%s",
            admin.username,
            ip,
        )
        return _render_login_error(request, err_generic, status_code=401)

    if password_needs_rehash(admin.password_hash):
        admin.password_hash = hash_password(password)
        await db.commit()

    # Пароль корректный. Если TOTP ещё не подтверждён — на /setup-2fa.
    pre_cookie = issue_pre_session(str(admin.id))
    if not admin.totp_confirmed:
        response = RedirectResponse("/setup-2fa", status_code=303)
        _set_pre_cookie(response, request, pre_cookie)
        return response

    # TOTP уже настроен → шаг 2.
    response = RedirectResponse("/login/2fa", status_code=303)
    _set_pre_cookie(response, request, pre_cookie)
    return response


# ─────────────────────────────────────────────────────────────────
# Шаг 2: TOTP
# ─────────────────────────────────────────────────────────────────
@router.get("/login/2fa", response_class=HTMLResponse)
async def login_2fa_form(request: Request):
    pre_admin_id = read_pre_session(request)
    if not pre_admin_id:
        return RedirectResponse("/login", status_code=303)
    return templates.TemplateResponse(
        "login_2fa.html", {"request": request, "error": None},
    )


@router.post("/login/2fa", response_class=HTMLResponse)
async def login_2fa_submit(
    request: Request,
    code: str = Form(..., min_length=6, max_length=8),
    db: AsyncSession = Depends(get_db),
):
    ip = client_ip(request)
    pre_admin_id = read_pre_session(request)
    if not pre_admin_id:
        # Самая частая причина: secure-cookie не дошла обратно (HTTP без
        # TLS-обёртки) либо TTL истёк. Логируем — иначе админ видит просто
        # «ничего не происходит» после правильного кода.
        logger.warning(
            "2FA submit без pre_session — cookie not received. ip=%s scheme=%s xfp=%s",
            ip, request.url.scheme,
            request.headers.get("x-forwarded-proto", "-"),
        )
        return _render_login_error(
            request,
            "Сессия логина истекла или cookie не дошла. Войдите заново. "
            "Если повторяется — проверьте, что заходите по HTTPS либо "
            "поставьте ADMIN_COOKIE_SECURE=auto.",
            template="login.html",
            status_code=400,
        )

    res = await db.execute(select(Admin).where(Admin.id == UUID(pre_admin_id)))
    admin = res.scalar_one_or_none()
    if not admin or not admin.is_active:
        return RedirectResponse("/login", status_code=303)

    locked_for = is_locked(admin)
    if locked_for is not None:
        mins = max(1, locked_for // 60)
        return _render_login_error(
            request,
            f"Аккаунт временно заблокирован. Попробуйте через ~{mins} мин.",
            template="login_2fa.html",
            status_code=423,
        )

    if not admin.totp_secret or not verify_totp(admin.totp_secret, code):
        await register_login_failure(db, admin)
        return _render_login_error(
            request, "Неверный код. Проверьте время на устройстве.",
            template="login_2fa.html", status_code=401,
        )

    # Полный успех. Сбрасываем счётчики, ставим full-session.
    await register_login_success(db, admin, ip)
    await reset_rate_limit("login_ip", ip)
    cookie_value, _csrf = issue_full_session(str(admin.id))

    await log_action(
        db, admin_id=str(admin.id), action="login", ip=ip,
    )

    response = RedirectResponse("/", status_code=303)
    _set_full_cookie(response, request, cookie_value)
    response.delete_cookie(PRESESSION_COOKIE, path="/")
    return response


# ─────────────────────────────────────────────────────────────────
# Logout
# ─────────────────────────────────────────────────────────────────
@router.post("/logout")
async def logout(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    me = read_full_session(request)
    if me:
        await log_action(
            db, admin_id=me["id"], action="logout", ip=client_ip(request),
        )
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(PRESESSION_COOKIE, path="/")
    return response


# ─────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────
def _render_login_error(
    request: Request,
    message: str,
    *,
    template: str = "login.html",
    status_code: int = 401,
):
    return templates.TemplateResponse(
        template, {"request": request, "error": message},
        status_code=status_code,
    )


def _set_pre_cookie(response, request: Request, value: str) -> None:
    response.set_cookie(
        PRESESSION_COOKIE, value,
        httponly=True,
        samesite=COOKIE_SAMESITE,
        secure=cookie_secure(request),
        max_age=settings.ADMIN_PRESESSION_SECONDS,
        path="/",
    )


def _set_full_cookie(response, request: Request, value: str) -> None:
    response.set_cookie(
        SESSION_COOKIE, value,
        httponly=True,
        samesite=COOKIE_SAMESITE,
        secure=cookie_secure(request),
        max_age=settings.ADMIN_SESSION_MINUTES * 60,
        path="/",
    )
