#!/bin/bash
# Entrypoint nginx-admin:
#  1. Если в /etc/nginx/certs/ нет cert — генерим self-signed на 825 дней
#     (макс срок, который примет Chrome/Safari для своих сертификатов).
#  2. Раскрываем шаблон nginx.conf, подставляя ADMIN_ALLOWED_IPS в geo-блок.
#  3. Запускаем nginx в foreground.
set -euo pipefail

CERT_DIR=/etc/nginx/certs
CERT="$CERT_DIR/admin.crt"
KEY="$CERT_DIR/admin.key"

mkdir -p "$CERT_DIR"

if [[ ! -f "$CERT" || ! -f "$KEY" ]]; then
    echo "🔐 nginx-admin: cert не найден, генерим self-signed (825 дней)"
    openssl req -x509 -nodes -days 825 -newkey rsa:2048 \
        -keyout "$KEY" -out "$CERT" \
        -subj "/CN=nexus-admin/O=Nexus/OU=Admin Panel" \
        -addext "subjectAltName=DNS:nexus-admin,DNS:localhost,IP:127.0.0.1" \
        2>&1 | tail -1
    chmod 600 "$KEY"
    echo "🔐 nginx-admin: cert готов"
fi

# Собираем geo-блок из ADMIN_ALLOWED_IPS.
# Формат env: "10.20.0.0/24,1.2.3.4/32" (CIDR через запятую).
# Дефолт — 0.0.0.0/0 (всех пускаем). На проде — задайте wireguard-сеть.
ALLOW_LIST="${ADMIN_ALLOWED_IPS:-0.0.0.0/0}"
GEO_BODY=""
IFS=',' read -ra CIDRS <<< "$ALLOW_LIST"
for cidr in "${CIDRS[@]}"; do
    cidr_trimmed="$(echo "$cidr" | xargs)"
    [[ -z "$cidr_trimmed" ]] && continue
    GEO_BODY+="${cidr_trimmed} 1; "
done

# Если ничего не вписали — закрываем (фейл-секьюр).
if [[ -z "$GEO_BODY" ]]; then
    GEO_BODY="0.0.0.0/0 0;"
fi

# В отличие от envsubst, sed справится с многострочной подстановкой
# через предварительную замену на маркер.
sed "s|__ADMIN_ALLOW_GEO__|${GEO_BODY}|g" \
    /etc/nginx/nginx.conf.template > /etc/nginx/nginx.conf

echo "🛡️  nginx-admin: ADMIN_ALLOWED_IPS = $ALLOW_LIST"
nginx -t

exec nginx -g "daemon off;"
