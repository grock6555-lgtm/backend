"""
TOTP (RFC 6238) для второго фактора админов.

Используем стандартные параметры (sha1, 6 цифр, 30 сек) — их понимают
Google Authenticator, Authy, 1Password, Bitwarden и любой другой TOTP-
клиент. Секрет — base32-строка длиной 32 символа.

Окно валидации: ±3 интервала (±90 секунд).
Почему так широко:
 - В Docker Desktop часы контейнера регулярно уплывают на 1-2 минуты
   после suspend/resume хоста. Узкое окно ±30 сек ломало логин у юзеров,
   которые правильно сканировали QR.
 - ±90 сек считается стандартом в enterprise-имплементациях (Okta,
   Auth0). Атакующему всё равно приходится перебирать 90/30 = 3 кода
   в окне на каждую попытку, что отсекает rate-limit.
 - Кроме того, у нас есть account-lockout (5 попыток), который срубает
   брутфорс независимо от ширины окна.

Если хотите ужать обратно — поменяйте `_VALID_WINDOW` ниже.
"""
import io
import logging
import re

import pyotp
import segno


logger = logging.getLogger(__name__)


# Issuer — то, что Authenticator показывает рядом с кодом. Не меняйте
# после раздачи QR-ов: для Authenticator это часть «уникального ключа»
# вместе с username, при смене получается новый отдельный счётчик.
ISSUER = "Nexus Admin"
TOTP_DIGITS = 6
TOTP_INTERVAL = 30
TOTP_DIGEST = "SHA1"

# ±N интервалов по 30 сек. 3 = ±90 сек, безопасно при наличии lockout.
_VALID_WINDOW = 3


def generate_secret() -> str:
    """Случайный base32-секрет на 32 символа (160 бит)."""
    return pyotp.random_base32()


def normalize_secret(secret: str) -> str:
    """Base32-секрет без пробелов/дефисов, в верхнем регистре."""
    return re.sub(r"[\s-]+", "", secret or "").upper()


def normalize_code(code: str) -> str:
    """TOTP-код как цифры. Разрешаем ввод `123 456` / `123-456`."""
    return re.sub(r"\D+", "", code or "")


def format_secret(secret: str) -> str:
    """Читаемый вид: XXXX XXXX ... Только для UI/CLI."""
    clean = normalize_secret(secret)
    return " ".join(clean[i:i + 4] for i in range(0, len(clean), 4))


def _totp(secret: str) -> pyotp.TOTP:
    return pyotp.TOTP(
        normalize_secret(secret),
        digits=TOTP_DIGITS,
        interval=TOTP_INTERVAL,
    )


def provisioning_uri(username: str, secret: str) -> str:
    """`otpauth://totp/...` — то, что зашивается в QR."""
    return _totp(secret).provisioning_uri(
        name=username,
        issuer_name=ISSUER,
    )


def verify(secret: str, code: str) -> bool:
    if not secret or not code:
        return False
    clean_code = normalize_code(code)
    try:
        ok = _totp(secret).verify(clean_code, valid_window=_VALID_WINDOW)
        if not ok:
            # Не печатаем ни секрет, ни ожидаемый код — это конфиденциально.
            logger.warning(
                "TOTP rejected: code_len=%d valid_window=±%ds. "
                "Если только что сгенерён в Authenticator — проверьте "
                "часы контейнера: `docker compose exec admin-panel date -u`.",
                len(clean_code), _VALID_WINDOW * 30,
            )
        return ok
    except Exception as e:
        logger.exception("TOTP verify exception: %s", e)
        return False


def current_code(secret: str) -> str:
    """Текущий ожидаемый код. Только для CLI-диагностики через totp_check."""
    return _totp(secret).now()


def render_qr_terminal(uri: str) -> str:
    """ASCII-QR для печати в терминал (на сервере без GUI)."""
    qr = segno.make(uri, error="m")
    buf = io.StringIO()
    qr.terminal(out=buf, compact=True)
    return buf.getvalue()


def render_qr_svg(uri: str) -> str:
    """Inline-SVG для встройки в HTML-страницу setup-2fa."""
    qr = segno.make(uri, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=6, dark="#1a1a2e", light="#ffffff", xmldecl=False)
    return buf.getvalue().decode()
