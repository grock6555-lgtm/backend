# Nexus Admin Panel

Отдельное web-приложение для модерации Nexus Chat. Доступно троим
администраторам через HTTPS, с обязательной 2FA, IP allow-list и
полным аудит-логом всех действий.

---

## Что есть

- **Дашборд** — счётчики (юзеры/чаты/сообщения/баны).
- **Юзеры** — поиск (email, username, имя, bio, UUID), сортировка,
  индикатор онлайна, кол-во сообщений и чатов на каждого юзера.
- **Карточка юзера** — аватар, статус, активность, сессии/устройства
  с IP, последние 30 сообщений, чаты, бан/разбан/wipe-сообщений,
  отзыв сессий.
- **Чаты** — поиск, просмотр участников и последних 100 сообщений в
  любом чате, удаление сообщений и целых чатов.
- **Аудит-лог** — все действия админов: login / 2FA-setup / ban /
  unban / delete_chat / delete_message / wipe_user_messages /
  revoke_session / logout. Append-only.
- **2FA TOTP** — обязателен для всех. Без подтверждённого кода
  Authenticator'а в систему не пустят.
- **Брутфорс-защита** — 5 неверных попыток = аккаунт заблокирован
  на 30 минут. Параллельно — IP-rate-limit 10 попыток / 15 мин на /login.
- **HTTPS-обёртка** через nginx-admin (self-signed cert, генерится
  автоматически при первом старте).
- **IP allow-list** — `ADMIN_ALLOWED_IPS` в `.env` указывает с каких
  CIDR пускать вообще никуда; всё остальное → 403.
- **Security headers** — HSTS, CSP, X-Frame-Options, etc.

---

## Быстрый старт (локально)

```bash
# 1. Заполнить секреты в корневом .env
#    ADMIN_SECRET_KEY = `openssl rand -base64 48`
#    ADMIN_ALLOWED_IPS = 127.0.0.1/32   (на dev — себе)

# 2. Поднять
cd /path/to/nexus-prog
docker compose up -d --build admin-panel nginx-admin

# 3. Завести админа (повторите для каждого из троих)
docker compose exec admin-panel \
    python -m app.scripts.create_admin alice "ОченьДлинныйПароль_alice_12+" "Алиса"
docker compose exec admin-panel \
    python -m app.scripts.create_admin bob   "ДругойСильныйПароль_boba_456!" "Боб"
docker compose exec admin-panel \
    python -m app.scripts.create_admin carol "ТретийСильныйПароль_carol_789!" "Кэрол"

# Скрипт распечатает QR-код (ASCII) и provisioning URI.
# Покажите экран только этому админу — секрет одноразовый.

# 4. Открыть в браузере
#    https://localhost:8443/login
#    (предупреждение про self-signed cert — подтвердить)
```

При первом логине от каждого админа:
1. Вводит свой логин и пароль на `/login`.
2. Редирект на `/setup-2fa`.
3. Сканирует QR в Google Authenticator / Authy / 1Password / Bitwarden
   (либо вводит секрет вручную).
4. Вводит 6-значный код из приложения.
5. Готово — попадает на дашборд. На следующих логинах после пароля
   всегда будет страница `/login/2fa`.

---

## Удалённый доступ для троих с разных машин

Сама панель слушает порт 8443 контейнера `nginx-admin` и НЕ должна
быть доступна публично. Выберите один из вариантов:

### A. WireGuard VPN (рекомендуется)

Самый простой и надёжный вариант. На сервере и на каждой клиентской
машине настраивается WireGuard, и панель видна только через VPN-сеть.

**На сервере (Ubuntu/Debian):**

```bash
sudo apt install wireguard
cd /etc/wireguard
umask 077
wg genkey | tee server.key | wg pubkey > server.pub

cat > wg0.conf <<EOF
[Interface]
Address = 10.20.0.1/24
ListenPort = 51820
PrivateKey = $(cat server.key)
PostUp = iptables -A FORWARD -i wg0 -j ACCEPT; iptables -t nat -A POSTROUTING -o eth0 -j MASQUERADE
PostDown = iptables -D FORWARD -i wg0 -j ACCEPT; iptables -t nat -D POSTROUTING -o eth0 -j MASQUERADE

# Добавить по [Peer] на каждого админа (см. ниже).
EOF

sudo systemctl enable --now wg-quick@wg0
sudo ufw allow 51820/udp
sudo ufw deny 8443           # на всякий случай блокируем 8443 снаружи
```

**На каждой клиентской машине:**

```bash
# Linux/macOS:
wg genkey | tee client.key | wg pubkey > client.pub

cat > /etc/wireguard/nexus.conf <<EOF
[Interface]
PrivateKey = <содержимое client.key>
Address = 10.20.0.2/32         # для второго клиента — .3, для третьего — .4

[Peer]
PublicKey = <содержимое server.pub с сервера>
Endpoint = <публичный_IP_сервера>:51820
AllowedIPs = 10.20.0.0/24
PersistentKeepalive = 25
EOF

sudo wg-quick up nexus
```

**Возвращаемся на сервер**, добавляем 3 peer'а в `/etc/wireguard/wg0.conf`:

```
[Peer]
PublicKey = <client1.pub>
AllowedIPs = 10.20.0.2/32

[Peer]
PublicKey = <client2.pub>
AllowedIPs = 10.20.0.3/32

[Peer]
PublicKey = <client3.pub>
AllowedIPs = 10.20.0.4/32
```

Перезапускаем: `sudo systemctl restart wg-quick@wg0`.

**В корневом `.env`:**
```
ADMIN_ALLOWED_IPS=10.20.0.0/24
```

Передёргиваем nginx-admin: `docker compose up -d --force-recreate nginx-admin`.

Каждый админ открывает `https://10.20.0.1:8443/login` (или DNS-имя сервера
если есть). Self-signed cert — соглашаются один раз, дальше HSTS делает
HTTPS обязательным.

### B. Cloudflare Tunnel + Cloudflare Access

Полностью zero-trust. Не нужен публичный IP сервера, не нужен ваш
nginx-admin (за TLS отвечает Cloudflare).

```bash
# На сервере
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 \
    -o /usr/local/bin/cloudflared && chmod +x /usr/local/bin/cloudflared
cloudflared tunnel login                    # авторизация в браузере
cloudflared tunnel create nexus-admin
cloudflared tunnel route dns nexus-admin admin.example.com

cat > ~/.cloudflared/config.yml <<EOF
tunnel: <tunnel-id>
credentials-file: /root/.cloudflared/<tunnel-id>.json
ingress:
  - hostname: admin.example.com
    service: http://127.0.0.1:8090   # admin-panel напрямую, без nginx-admin
  - service: http_status:404
EOF

systemctl enable --now cloudflared
```

В Cloudflare Zero Trust → Access → Applications:
- Type: Self-hosted, hostname: `admin.example.com`.
- Policy: «Allow» только email'ам трёх админов.
- Дополнительные требования (Authenticator app / SMS / hardware key).

Cloudflare сам делает 2FA на уровне доступа поверх нашего TOTP.
В этом варианте `nginx-admin` не нужен — `admin-panel` слушает 8090
внутри docker-сети, и `cloudflared` ходит туда напрямую. Если хотите
оставить наши security headers и rate-limit — пусть `cloudflared`
ходит на `nginx-admin:8443` через `originRequest.noTLSVerify: true`.

### C. SSH-туннель (минимально)

Каждый админ сам пробрасывает порт через SSH:

```bash
ssh -L 8443:127.0.0.1:8443 admin@server.example.com
# В другом окне: открыть https://localhost:8443
```

В `.env`: `ADMIN_ALLOWED_IPS=127.0.0.1/32`.
Минусы: каждому нужен SSH-доступ на сервер, и порт 22 должен быть открыт.
Но настраивается за минуту и не требует никакой инфраструктуры.

---

## Аудит-лог

Все мутирующие действия + login/logout пишутся в таблицу
`admin_audit_log` с полями: `admin_id`, `action`, `target_type`,
`target_id`, `extra` (JSON), `ip_address`, `created_at`.

Просмотр: `/audit` в панели. Сортировка по убыванию даты, пагинация.

**Что мы НЕ делаем с аудит-логом:**
- никогда не редактируем существующие записи;
- никогда не удаляем записи (даже когда удаляем юзера);
- не даём UI для очистки.

Если кому-то реально нужно очистить (GDPR-запрос конкретного юзера) —
делается отдельным DBA-запросом руками с записью второго ряда «удалили
такие-то записи юзера X».

---

## При компрометации админа

1. **Немедленно отзовите доступ.** Зайдите в БД:
   ```sql
   UPDATE admins SET is_active=false, locked_until=now()+interval '100 years'
   WHERE username='alice';
   ```
2. **Просмотрите аудит-лог за последние 7 дней с этого admin_id:**
   найдите подозрительные `ban_user`/`delete_message` действия —
   откатите вручную (сбросьте `users.deleted_at = NULL` и т.д.).
3. **Сбросьте `ADMIN_SECRET_KEY`** в `.env` и `docker compose restart admin-panel`
   — все живые сессии (включая возможно скомпрометированные) перестанут
   быть валидными.
4. Если есть подозрение на утечку TOTP-секрета: пересоздайте
   `python -m app.scripts.create_admin alice <новый-пароль>`. Это
   сгенерит новый secret и сбросит `totp_confirmed=false` —
   при следующем логине alice заново привяжет Authenticator.

---

## Production checklist

Перед раздачей URL троим админам убедитесь:

- [ ] `ADMIN_SECRET_KEY` ≥ 32 байт случайной строки (не дефолт!).
- [ ] `ADMIN_ALLOWED_IPS` сужен — НЕ `0.0.0.0/0` на проде.
- [ ] `.env` не закоммичен (есть в `.gitignore`).
- [ ] `ADMIN_COOKIE_SECURE=true` (стоит дефолтом за nginx-admin).
- [ ] Postgres backup настроен и шифруется (см. `pg_dump | age` либо
      managed-backup провайдера).
- [ ] Sentry DSN на admin-panel — опционально, но желательно. Чтобы
      добавить — переменная `SENTRY_DSN` и две строки в `main.py`.
- [ ] Каждому админу выдали свой пароль (не общий). Пароли передавайте
      через 1Password/Bitwarden share, не в Telegram открытым текстом.
- [ ] У каждого админа подтверждена своя 2FA — проверьте в админ-панели
      запросом к БД `SELECT username, totp_confirmed FROM admins`. Все
      должны быть `t`.
- [ ] Self-signed cert обновляется до истечения 825 дней. Календарик
      или скрипт-кронжоб с пере-генерацией.

---

## Архитектура (кратко)

```
admin (браузер)
    │  HTTPS, mTLS опционально, 2FA TOTP
    ▼
[nginx-admin :8443]   ← self-signed cert, IP allow-list, sec-headers
    │  HTTP, docker-network only
    ▼
[admin-panel :8090]   ← FastAPI, sessions, RBAC, audit
    │
    ├─→ [Postgres]    ← read users/chats/messages, write admins/audit
    └─→ [Redis]       ← rate-limit per IP
```

`admin-panel` не имеет своего фронта (никакого SPA) — Jinja2 рендерит
страницы на сервере. Никаких external CDN — CSP `script-src 'self'`
блокирует. Минимальный JS только для смены темы, debounce-поиска и
confirm-диалогов.
