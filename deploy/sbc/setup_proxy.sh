#!/usr/bin/env bash
# Serve taffrail and aibol under one address on port 80 (README "One address for
# the ship"): http://<box>/ is a landing page, /taffrail/ the map, /aibol/ the
# schedule. Run after install.sh (and aibol's deploy/install.sh); idempotent, and
# re-run it after turning on HTTPS (setup_tls.sh) or changing either app's port.
#
#   sudo /opt/taffrail/deploy/sbc/setup_proxy.sh
#
# Both apps keep listening on their own ports as well (the watch app talks to
# taffrail directly over HTTPS).
set -euo pipefail

APP_DIR=/opt/taffrail
ENV_FILE=/etc/taffrail.env
AIBOL_ACTIVE=/etc/default/aibol  # AIBOL_CRUISE=<cruise>: its folder's aibol.toml has the port
SITE=/etc/nginx/sites-available/taffrail-ship
WEB_ROOT=/var/www/taffrail-ship

if [[ $EUID -ne 0 ]]; then
  echo "run as root (sudo $0)" >&2
  exit 1
fi

set -a
# shellcheck source=/dev/null
. "$ENV_FILE"
set +a
# With setup_tls.sh done, taffrail speaks only HTTPS on its port (nginx does not
# check the certificate of a 127.0.0.1 upstream by default, so its name doesn't matter).
scheme=http
[[ -n ${SSL_CERTFILE:-} ]] && scheme=https
taffrail_upstream="$scheme://127.0.0.1:${LIVE_PORT:-8090}"
aibol_port=8080
aibol_cruise=$(sed -n 's/^AIBOL_CRUISE=//p' "$AIBOL_ACTIVE" 2>/dev/null || true)
aibol_config=/var/lib/aibol/cruises/$aibol_cruise/aibol.toml
if [[ -n $aibol_cruise && -e $aibol_config ]]; then
  p=$(grep -E '^port *=' "$aibol_config" | grep -oE '[0-9]+' | head -1 || true)
  aibol_port=${p:-8080}
fi
aibol_upstream="http://127.0.0.1:$aibol_port"

echo "== nginx"
apt-get install -y -qq nginx >/dev/null

echo "== site: /taffrail/ -> $taffrail_upstream, /aibol/ -> $aibol_upstream"
install -d "$WEB_ROOT"
install -m 644 "$APP_DIR/deploy/sbc/proxy/index.html" "$WEB_ROOT/index.html"
sed -e "s|@TAFFRAIL_UPSTREAM@|$taffrail_upstream|" -e "s|@AIBOL_UPSTREAM@|$aibol_upstream|" \
  "$APP_DIR/deploy/sbc/proxy/ship.conf" > "$SITE.tmp"
install -m 644 "$SITE.tmp" "$SITE"
rm -f "$SITE.tmp"
ln -sfn "$SITE" /etc/nginx/sites-enabled/taffrail-ship
# Debian's default site also claims port 80 as default_server.
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl enable --quiet nginx
systemctl reload-or-restart nginx

if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null
  echo "   ufw: allowed 80/tcp"
fi

echo "== done"
echo "open: http://$(hostname).local/  (map: /taffrail/, schedule: /aibol/)"
