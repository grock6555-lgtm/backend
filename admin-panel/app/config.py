from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    DB_HOST: str = "postgres"
    DB_PORT: int = 5432
    DB_USER: str = "nexus_app"
    DB_PASSWORD: str = "app_secure_password_456"
    DB_NAME: str = "nexus_chat"

    REDIS_HOST: str = "redis"
    REDIS_PORT: int = 6379
    REDIS_PASSWORD: str = "redis_secure_password_789"

    # SECRET_KEY используется для подписи session-cookies. Если он
    # утечёт — любой сможет выпустить cookie от имени любого админа.
    # В .env поставьте длинную случайную строку (32+ байта),
    # `openssl rand -base64 48`.
    ADMIN_SECRET_KEY: str = "change-me-to-a-long-random-string"
    ADMIN_PASSWORD_BCRYPT_ROUNDS: int = 13
    ADMIN_PASSWORD_HASH_PEPPER: str = ""

    # Idle-таймаут полной сессии. Sliding: каждый запрос продлевает
    # на этот срок. После окончания — re-login c TOTP.
    ADMIN_SESSION_MINUTES: int = 30

    # Время жизни pre-сессии (после ввода пароля, до ввода TOTP).
    # 10 минут хватит, чтобы поставить Authenticator и отсканировать QR
    # на первом логине; для регулярного TOTP — с большим запасом.
    # Слишком короткое значение ломает first-time-setup.
    ADMIN_PRESESSION_SECONDS: int = 600

    # Лок-аут на брутфорс (per-account, по логину).
    ADMIN_FAILS_BEFORE_LOCK: int = 5
    ADMIN_LOCK_MINUTES: int = 30
    ADMIN_FAIL_WINDOW_MINUTES: int = 15

    # Rate-limit по IP на /login (per-IP, любые попытки).
    ADMIN_LOGIN_RATE_PER_IP: int = 10
    ADMIN_LOGIN_RATE_WINDOW_MIN: int = 15

    # Запрос пришёл из этих IP — доверяем X-Forwarded-For. nginx-admin
    # в той же docker-сети резолвится в имя контейнера; для запасного
    # пути оставляем loopback.
    ADMIN_TRUSTED_PROXIES: str = "127.0.0.1,::1,nginx-admin"

    # Cookie secure flag. Значения:
    #   "auto"  — сам определяет по request.url.scheme и X-Forwarded-Proto.
    #             Это дефолт: за HTTPS-обёрткой ставит secure=True, на голом
    #             http://localhost:8090 — secure=False (иначе браузер
    #             молча роняет cookie и юзер видит «ничего не происходит»).
    #   "true"  — всегда secure=True. Используйте если уверены в HTTPS-only
    #             доступе и хотите fail-closed на случай мисконфига proxy.
    #   "false" — всегда secure=False. Только для dev.
    ADMIN_COOKIE_SECURE: str = "auto"

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"

    @property
    def trusted_proxies_list(self) -> list[str]:
        return [p.strip() for p in self.ADMIN_TRUSTED_PROXIES.split(",") if p.strip()]


settings = Settings()
