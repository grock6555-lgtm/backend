"""Конфигурация Jinja2 шаблонов с глобальными фильтрами."""
import hashlib
from datetime import datetime, timedelta, timezone

from fastapi.templating import Jinja2Templates


templates = Jinja2Templates(directory="app/templates")


def _human_dt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.strftime("%Y-%m-%d %H:%M")
    return str(value)


def _relative_time(value) -> str:
    """«5 мин назад», «3 ч назад», «вчера»; для старого — обычная дата."""
    if value is None:
        return "—"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except Exception:
            return value
    if not isinstance(value, datetime):
        return str(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)

    now = datetime.now(timezone.utc)
    delta = now - value
    if delta < timedelta(seconds=0):
        return _human_dt(value)
    if delta < timedelta(seconds=60):
        return "только что"
    if delta < timedelta(minutes=60):
        m = int(delta.total_seconds() // 60)
        return f"{m} мин назад"
    if delta < timedelta(hours=24):
        h = int(delta.total_seconds() // 3600)
        return f"{h} ч назад"
    if delta < timedelta(days=2):
        return "вчера"
    if delta < timedelta(days=7):
        d = int(delta.total_seconds() // 86400)
        return f"{d} дн назад"
    return value.strftime("%d.%m.%Y")


def _truncate_n(text, n=80) -> str:
    if not text:
        return ""
    text = str(text)
    return text if len(text) <= n else text[:n - 1] + "…"


def _initials(value) -> str:
    """Две буквы для fallback-аватарки."""
    if not value:
        return "??"
    parts = str(value).strip().split()
    if len(parts) >= 2:
        return (parts[0][:1] + parts[1][:1]).upper()
    return str(value).strip()[:2].upper()


def _avatar_color(value) -> str:
    """
    Стабильный цвет фона для fallback-аватарки на основе hash(uuid).
    Возвращает HSL — выглядит хорошо в обеих темах.
    """
    s = str(value or "")
    h = int(hashlib.md5(s.encode()).hexdigest()[:6], 16) % 360
    return f"hsl({h}, 55%, 55%)"


def _is_online(user) -> bool:
    """Юзер считается онлайн, если флаг is_online или last_seen ≤ 5 мин назад."""
    if getattr(user, "is_online", False):
        return True
    last_seen = getattr(user, "last_seen_at", None)
    if not last_seen:
        return False
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - last_seen) < timedelta(minutes=5)


templates.env.filters["dt"]            = _human_dt
templates.env.filters["rel"]           = _relative_time
templates.env.filters["truncate_n"]    = _truncate_n
templates.env.filters["initials"]      = _initials
templates.env.filters["avatar_color"]  = _avatar_color

templates.env.globals["is_online"] = _is_online
