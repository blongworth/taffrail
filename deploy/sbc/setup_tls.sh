#!/usr/bin/env bash
# Turn on HTTPS for the ship box (README "HTTPS on the ship box"). Run once per
# box after install.sh and after the box has its certificate; idempotent.
#
#   sudo /opt/taffrail/deploy/sbc/setup_tls.sh
#
# The certificate is obtained through WHOI and lives in
# /etc/letsencrypt/live/$TLS_HOSTNAME (fullchain.pem, privkey.pem); this script
# doesn't request one. It:
# 1. links tls_deploy_hook.sh into certbot's renewal-hooks/deploy, so every
#    renewal is copied where the tracker can read it, and installs the current one;
# 2. if CLOUDFLARE_API_TOKEN is set, enables taffrail-dns.timer, which
#    points TLS_HOSTNAME at this box's LAN address on every ship;
# 3. sets SSL_CERTFILE/SSL_KEYFILE so the tracker serves HTTPS on LIVE_PORT.
set -euo pipefail

APP_DIR=/opt/taffrail
ENV_FILE=/etc/taffrail.env
TLS_DIR=/var/lib/taffrail/tls
HOOK_LINK=/etc/letsencrypt/renewal-hooks/deploy/taffrail.sh

if [[ $EUID -ne 0 ]]; then
  echo "run as root (sudo $0)" >&2
  exit 1
fi

set -a
# shellcheck source=/dev/null
. "$ENV_FILE"
set +a
if [[ -z ${TLS_HOSTNAME:-} ]]; then
  echo "set TLS_HOSTNAME in $ENV_FILE first" >&2
  exit 1
fi
LIVE=/etc/letsencrypt/live/$TLS_HOSTNAME
for f in fullchain.pem privkey.pem; do
  if [[ ! -e $LIVE/$f ]]; then
    echo "no $LIVE/$f: get the certificate for $TLS_HOSTNAME (through WHOI) first" >&2
    exit 1
  fi
done

echo "== certificate ($LIVE)"
install -d -m 755 "$(dirname "$HOOK_LINK")"
ln -sfn "$APP_DIR/deploy/sbc/tls_deploy_hook.sh" "$HOOK_LINK"
RENEWED_LINEAGE=$LIVE "$APP_DIR/deploy/sbc/tls_deploy_hook.sh"
openssl x509 -in "$TLS_DIR/fullchain.pem" -noout -subject -enddate

echo "== DNS"
if [[ -n ${CLOUDFLARE_API_TOKEN:-} ]]; then
  for unit in taffrail-dns.service taffrail-dns.timer; do
    install -m 644 "$APP_DIR/deploy/sbc/$unit" /etc/systemd/system/
  done
  systemctl daemon-reload
  systemctl enable --quiet --now taffrail-dns.timer
  systemctl start taffrail-dns.service   # fails loudly here if the token or zone is wrong
  journalctl -u taffrail-dns.service -n 1 --no-pager -o cat
else
  echo "   CLOUDFLARE_API_TOKEN unset: $TLS_HOSTNAME must already resolve to this box"
fi

echo "== tracker settings"
for line in "SSL_CERTFILE=$TLS_DIR/fullchain.pem" "SSL_KEYFILE=$TLS_DIR/privkey.pem"; do
  if ! grep -q "^${line%%=*}=" "$ENV_FILE"; then
    echo "$line" >> "$ENV_FILE"
  fi
done
systemctl restart taffrail.service

port=$(grep -E '^LIVE_PORT=' "$ENV_FILE" | cut -d= -f2 || true)
echo "== done: https://$TLS_HOSTNAME:${port:-8090}/health"
if [[ -e /etc/nginx/sites-enabled/taffrail-ship ]]; then
  echo "   re-run setup_proxy.sh to serve https://$TLS_HOSTNAME/ (taffrail and aibol on port 443)"
fi
