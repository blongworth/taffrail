#!/usr/bin/env bash
# certbot deploy hook (linked into /etc/letsencrypt/renewal-hooks/deploy/ by
# setup_tls.sh): runs as root after each issue/renewal of any certificate on
# the box. For the tracker's own (live/$TLS_HOSTNAME), copies it where the
# taffrail user can read it (certbot's copy is root-only) and restarts the
# tracker, which loads the cert at startup, and reloads nginx when it is
# running, since the HTTPS proxy (setup_proxy.sh) reads certbot's files at
# startup too. Other certificates are ignored.
set -euo pipefail

ENV_FILE=/etc/taffrail.env
# Not under /var/lib/taffrail: this runs as root, and the taffrail user could
# plant a symlink there.
TLS_DIR=/etc/taffrail/tls

host=$(grep -E '^TLS_HOSTNAME=' "$ENV_FILE" | tail -1 | cut -d= -f2-)
if [[ -z $host || $(basename "$RENEWED_LINEAGE") != "$host" ]]; then
  exit 0
fi

install -d -m 750 -o root -g taffrail "$TLS_DIR"
install -m 640 -o root -g taffrail "$RENEWED_LINEAGE/fullchain.pem" "$TLS_DIR/fullchain.pem"
install -m 640 -o root -g taffrail "$RENEWED_LINEAGE/privkey.pem" "$TLS_DIR/privkey.pem"
systemctl restart taffrail.service
if systemctl is-active --quiet nginx; then
  systemctl reload nginx
fi
