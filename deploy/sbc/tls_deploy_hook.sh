#!/usr/bin/env bash
# certbot deploy hook (linked into /etc/letsencrypt/renewal-hooks/deploy/ by
# setup_tls.sh): runs as root after each issue/renewal of any certificate on
# the box. For the tracker's own (live/$TLS_HOSTNAME), copies it where the
# sharp user can read it (certbot's copy is root-only) and restarts the
# tracker, which loads the cert at startup. Other certificates are ignored.
set -euo pipefail

ENV_FILE=/etc/sharp-tracker.env
TLS_DIR=/var/lib/sharp-tracker/tls

host=$(grep -E '^TLS_HOSTNAME=' "$ENV_FILE" | tail -1 | cut -d= -f2-)
if [[ -z $host || $(basename "$RENEWED_LINEAGE") != "$host" ]]; then
  exit 0
fi

install -d -m 750 -o sharp -g sharp "$TLS_DIR"
install -m 644 -o sharp -g sharp "$RENEWED_LINEAGE/fullchain.pem" "$TLS_DIR/fullchain.pem"
install -m 600 -o sharp -g sharp "$RENEWED_LINEAGE/privkey.pem" "$TLS_DIR/privkey.pem"
systemctl restart sharp-tracker.service
