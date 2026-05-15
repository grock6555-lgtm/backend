FROM nginx:alpine

RUN apk add --no-cache openssl gettext bash

# Шаблон, который entrypoint раскрывает в реальный nginx.conf через envsubst.
COPY nginx.conf.template /etc/nginx/nginx.conf.template
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

# Volume для самоподписанного сертификата — переживает рестарты.
VOLUME ["/etc/nginx/certs"]

EXPOSE 8443

ENTRYPOINT ["/entrypoint.sh"]
