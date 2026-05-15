"""
Создать (или обновить) админ-аккаунт + сгенерить TOTP-секрет.

Запуск:
    docker compose exec admin-panel \
        python -m app.scripts.create_admin <username> <password> [display_name]

Скрипт:
 1. Гарантирует, что таблицы и все нужные колонки существуют (ALTER
    TABLE IF NOT EXISTS) — идёт через schema_guard. Это починит ситуацию,
    когда вы апгрейдились с прошлой версии без 2FA.
 2. Создаёт (или обновляет) запись в admins с bcrypt-хешем пароля.
 3. Генерит TOTP base32-секрет, печатает otpauth URL и ASCII-QR.
 4. При первом логине админ сам подтверждает TOTP-код через /setup-2fa.

Минимальная длина пароля 12 символов.
"""
import asyncio
import sys
import traceback

from sqlalchemy import select
from sqlalchemy.exc import OperationalError, ProgrammingError

from ..auth import hash_password
from ..db import AsyncSessionLocal, engine
from ..models import Admin
from ..schema_guard import ensure_admin_schema
from ..totp import format_secret, generate_secret, provisioning_uri, render_qr_terminal


async def main(username: str, password: str, display_name: str | None = None) -> None:
    if len(password) < 12:
        print("❌ Пароль должен быть длиной не меньше 12 символов")
        sys.exit(2)

    # Сначала чиним схему (если нужно). Это безопасно повторно.
    try:
        await ensure_admin_schema(engine)
    except OperationalError as e:
        print("❌ Не удалось подключиться к Postgres.")
        print(f"   Детали: {e.orig if hasattr(e, 'orig') else e}")
        print()
        print("   Проверьте:")
        print("   • контейнер postgres запущен: docker compose ps postgres")
        print("   • в .env корректные DB_* / POSTGRES_* переменные")
        print("   • образ admin-panel пересобран: docker compose up -d --build admin-panel")
        sys.exit(3)
    except ProgrammingError as e:
        # Самый частый — gen_random_uuid() не существует, потому что
        # init-db SQL не отработал на этой БД.
        print("❌ Ошибка SQL при подготовке схемы admins.")
        print(f"   {e.orig if hasattr(e, 'orig') else e}")
        print()
        print("   Скорее всего нет расширения uuid-ossp/pgcrypto.")
        print("   Запустите: docker compose exec postgres psql -U \"$POSTGRES_USER\" "
              "-d \"$POSTGRES_DB\" -c 'CREATE EXTENSION IF NOT EXISTS \"uuid-ossp\"; "
              "CREATE EXTENSION IF NOT EXISTS pgcrypto;'")
        sys.exit(4)

    username_clean = username.strip().lower()
    secret = generate_secret()

    try:
        async with AsyncSessionLocal() as db:
            existing = (await db.execute(
                select(Admin).where(Admin.username == username_clean)
            )).scalar_one_or_none()

            if existing:
                existing.password_hash      = hash_password(password)
                existing.is_active          = True
                existing.totp_secret        = secret
                existing.totp_confirmed     = False
                existing.failed_login_count = 0
                existing.locked_until       = None
                if display_name:
                    existing.display_name = display_name
                await db.commit()
                verb = "обновлён"
            else:
                admin_obj = Admin(
                    username           = username_clean,
                    password_hash      = hash_password(password),
                    display_name       = display_name or username_clean,
                    is_active          = True,
                    totp_secret        = secret,
                    totp_confirmed     = False,
                    failed_login_count = 0,
                )
                db.add(admin_obj)
                await db.commit()
                verb = "создан"
    except ProgrammingError as e:
        print("❌ SQL-ошибка при записи admin'а.")
        print(f"   {e.orig if hasattr(e, 'orig') else e}")
        print()
        print("   Скорее всего схема таблицы admins устарела. Попробуйте:")
        print("   docker compose down admin-panel && "
              "docker compose up -d --build admin-panel")
        print("   и повторите команду.")
        sys.exit(5)
    except Exception as e:
        print("❌ Неожиданная ошибка при сохранении админа:")
        traceback.print_exc()
        sys.exit(6)

    uri = provisioning_uri(username_clean, secret)
    print(f"\n✅ Админ '{username_clean}' {verb}.")
    print()
    print("=" * 64)
    print("Шаг 1. Откройте Authenticator (Google / Authy / 1Password / Bitwarden).")
    print("Шаг 2. Лучше сканируйте QR на странице /setup-2fa после входа.")
    print("        Терминальный QR ниже может плохо считываться из PowerShell/logs.")
    print()
    try:
        print(render_qr_terminal(uri))
    except Exception:
        # На некоторых терминалах segno падает на печати. Не критично —
        # секрет всё равно показываем строкой.
        print("(QR не удалось распечатать в этом терминале — введите секрет вручную)")
    print()
    print(f"Provisioning URI: {uri}")
    print(f"Secret raw:      {secret}")
    print(f"Secret grouped:  {format_secret(secret)}")
    print("Manual settings: TOTP, 6 digits, 30 seconds, SHA1")
    print("=" * 64)
    print()
    print("Шаг 3. Зайдите на /login, введите пароль — попадёте на /setup-2fa.")
    print("       Введите код из Authenticator — после этого 2FA закреплён.")
    print()
    print("⚠️  Если кто-то ещё сможет считать этот терминал — лучше пересоздайте")
    print("    админа повторным запуском скрипта (новый секрет, старый невалиден).")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python -m app.scripts.create_admin <username> <password> [display_name]")
        sys.exit(1)
    username = sys.argv[1]
    password = sys.argv[2]
    display_name = sys.argv[3] if len(sys.argv) > 3 else None
    asyncio.run(main(username, password, display_name))
