"""
Диагностика TOTP. Печатает текущий ожидаемый код для админа и время
контейнера. Сравните с тем, что показывает Authenticator у вас в руке:
 - коды совпадают → TOTP ок, проблема в чём-то другом (cookie, CSRF...).
 - коды разные   → секрет не совпадает либо часы контейнера ушли.
   Запустите `docker compose exec admin-panel date -u` и сравните с
   фактическим UTC. Разница в минуты ломает TOTP.

Запуск:
    docker compose exec admin-panel python -m app.scripts.totp_check <username>

Конфиденциально: вывод включает текущий валидный TOTP-код. Никому не
показывайте чужой экран при запуске.
"""
import asyncio
import sys
from datetime import datetime, timezone

from sqlalchemy import select

from ..db import AsyncSessionLocal
from ..models import Admin
from ..totp import current_code


async def main(username: str) -> None:
    username_clean = username.strip().lower()
    async with AsyncSessionLocal() as db:
        admin = (await db.execute(
            select(Admin).where(Admin.username == username_clean)
        )).scalar_one_or_none()

    if not admin:
        print(f"❌ Админ '{username_clean}' не найден.")
        sys.exit(1)
    if not admin.totp_secret:
        print(f"❌ У '{username_clean}' нет TOTP-секрета. Запустите "
              f"create_admin заново.")
        sys.exit(2)

    expected = current_code(admin.totp_secret)
    server_time_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    print(f"Админ:                  {username_clean}")
    print(f"TOTP confirmed:         {admin.totp_confirmed}")
    print(f"Текущий код на сервере: {expected}")
    print(f"Время сервера (UTC):    {server_time_utc}")
    print()
    print("В Authenticator на вашем устройстве должен быть тот же код.")
    print("Если коды разные — сверьте часы:")
    print("  - на телефоне: настройки → дата/время → автоматически")
    print("  - на хосте:   `date -u`")
    print("  - в контейнере: `docker compose exec admin-panel date -u`")
    print()
    print("Если разница часов > 90 секунд, окно валидации не покрывает её.")
    print("Самый надёжный фикс: перезапустить хост или включить ntp/w32time.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python -m app.scripts.totp_check <username>")
        sys.exit(1)
    asyncio.run(main(sys.argv[1]))
