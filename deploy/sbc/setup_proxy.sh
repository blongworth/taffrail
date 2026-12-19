#!/usr/bin/env bash
# Serve taffrail and aibol under one address (README "One address for the
# ship"): http://<box>/ is a landing page, /taffrail/ the map, /aibol/ the
# schedule. When the box has its certificate (TLS_HOSTNAME in /etc/taffrail.env,
# files in /etc/letsencrypt/live/$TLS_HOSTNAME), the same routes are also served
# on https://$TLS_HOSTNAME/ (port 443), and http://$TLS_HOSTNAME/ redirects there.
# Run after install.sh (and aibol's deploy/install.sh); idempotent, and re-run it
# after the certificate arrives (and setup_tls.sh) or changing either app's port.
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
SNIPPET=/etc/nginx/snippets/taffrail-ship-locations.conf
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

# HTTPS when the box has its certificate; plain HTTP until then.
template=ship.conf
tls_host=${TLS_HOSTNAME:-}
if [[ -n $tls_host ]]; then
  live=/etc/letsencrypt/live/$tls_host
  if [[ -e $live/fullchain.pem && -e $live/privkey.pem ]]; then
    template=ship-tls.conf
  else
    echo "   no certificate in $live yet: serving HTTP only (re-run once it is there)"
  fi
fi

echo "== site: /taffrail/ -> $taffrail_upstream, /aibol/ -> $aibol_upstream ($template)"
install -d "$WEB_ROOT" "$(dirname "$SNIPPET")"
install -m 644 "$APP_DIR/deploy/sbc/proxy/index.html" "$WEB_ROOT/index.html"
sed -e "s|@TAFFRAIL_UPSTREAM@|$taffrail_upstream|" -e "s|@AIBOL_UPSTREAM@|$aibol_upstream|" \
  "$APP_DIR/deploy/sbc/proxy/ship-locations.conf" > "$SNIPPET.tmp"
install -m 644 "$SNIPPET.tmp" "$SNIPPET"
rm -f "$SNIPPET.tmp"
sed -e "s|@TLS_HOSTNAME@|$tls_host|g" "$APP_DIR/deploy/sbc/proxy/$template" > "$SITE.tmp"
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
  if [[ $template == ship-tls.conf ]]; then
    ufw allow 443/tcp >/dev/null
    echo "   ufw: allowed 443/tcp"
  fi
fi

echo "== done"
if [[ $template == ship-tls.conf ]]; then
  echo "open: https://$tls_host/  (map: /taffrail/, schedule: /aibol/; http://$(hostname).local/ still works)"
else
  echo "open: http://$(hostname).local/  (map: /taffrail/, schedule: /aibol/)"
fi
