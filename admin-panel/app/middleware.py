"""
Middleware для admin-panel:
 - SecurityHeadersMiddleware: жёсткие заголовки на каждый ответ.
 - TrustedProxyMiddleware: чинит request.client.host, чтобы IP-логи в
   audit/rate-limit видели реальный адрес клиента, а не nginx-admin.
 - SlidingSessionMiddleware: на каждом авторизованном запросе обновляет
   max_age cookie. Иначе сессия истекала ровно через ADMIN_SESSION_MINUTES
   от первого логина, а не от последней активности.
"""
from typing import Iterable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from .auth import (
    COOKIE_SAMESITE,
    SESSION_COOKIE,
    cookie_secure,
    read_full_session,
)
from .config import settings


_HEADERS = {
    # Год HSTS на всех поддоменах. Включать только когда HTTPS работает —
    # за HTTP сервер с этим заголовком даст браузеру навсегда запомнить
    # домен как HTTPS-only. Для admin-panel это и нужно.
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    # Запрет встраивания в iframe — защита от clickjacking.
    "X-Frame-Options": "DENY",
    # Не «нюхать» MIME — IE-наследие, но по-прежнему рекомендуется.
    "X-Content-Type-Options": "nosniff",
    # Не утекать URL admin-panel во внешние Referer.
    "Referrer-Policy": "no-referrer",
    # Жёсткий CSP: всё своё, никаких CDN, no inline-scripts.
    # `data:` для картинок — нужно для inline SVG аватаров.
    "Content-Security-Policy": (
        "default-src 'self'; "
        "img-src 'self' data:; "
        "style-src 'self'; "
        "script-src 'self'; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    ),
    # Камера/микрофон/геолокация — не нужны.
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        for k, v in _HEADERS.items():
            # Ничего не перезаписываем — если приложение само что-то
            # выставило, оставляем (мало ли, более строгий CSP на странице).
            response.headers.setdefault(k, v)
        return response


class TrustedProxyMiddleware(BaseHTTPMiddleware):
    """
    Доверяем `X-Forwarded-For` ТОЛЬКО если запрос пришёл с одного из
    `trusted_proxies` (по умолчанию — loopback). Это закрывает классику:
    юзер шлёт `X-Forwarded-For: 1.2.3.4` напрямую, и rate-limit считает
    1.2.3.4 за «жертву», а не за реального атакующего.
    """

    def __init__(self, app, trusted_proxies: Iterable[str] = ("127.0.0.1", "::1")):
        super().__init__(app)
        self._trusted = set(trusted_proxies)

    async def dispatch(self, request: Request, call_next):
        client = request.client.host if request.client else None
        if client in self._trusted:
            xff = request.headers.get("x-forwarded-for")
            if xff:
                # Левый IP в цепочке — оригинальный клиент.
                real_ip = xff.split(",")[0].strip()
                # Стартлет хранит client как (host, port) — подменяем.
                request.scope["client"] = (real_ip, 0)
        return await call_next(request)


class SlidingSessionMiddleware(BaseHTTPMiddleware):
    """
    Если у запроса есть валидная full-session cookie — после ответа
    перевыпускаем её с обновлённым max_age. Так сессия живёт пока юзер
    активен, и засыпает после ADMIN_SESSION_MINUTES бездействия.
    Не перевыпускаем для запросов к /static/* и /health — экономим
    операции и не дёргаем cookie без надобности.
    """

    _SKIP_PATHS = ("/static/", "/health", "/login", "/logout", "/setup-2fa")

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)

        path = request.url.path
        if any(path.startswith(p) for p in self._SKIP_PATHS):
            return response

        me = read_full_session(request)
        if not me:
            return response

        # Перевыпуск с тем же admin_id и csrf — иначе CSRF-токены в формах
        # после первого же запроса перестанут совпадать. _encode сам
        # ставит свежий timestamp, max_age в cookie тоже свежий — это и
        # даёт sliding behaviour.
        from .auth import _encode  # внутренний хелпер
        same_value = _encode(f"full|{me['id']}|{me['csrf']}")
        response.set_cookie(
            SESSION_COOKIE, same_value,
            httponly=True, samesite=COOKIE_SAMESITE,
            secure=cookie_secure(request),
            max_age=settings.ADMIN_SESSION_MINUTES * 60, path="/",
        )
        return response
