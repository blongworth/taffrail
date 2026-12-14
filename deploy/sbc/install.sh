#!/usr/bin/env bash
# Install or update Taffrail on a ship box (Raspberry Pi OS / Debian / Ubuntu).
# Idempotent: re-run to update (git pull, uv sync, restart).
#
#   sudo ./install.sh                      # clone/update from REPO_URL at REF
#   sudo REF=raspi ./install.sh            # a specific branch or tag
#
# Layout:
#   /opt/taffrail               code + .venv (owned by taffrail, read-only to the service)
#   /var/lib/taffrail           DB, station cache, tiles, backups (taffrail's home)
#   /etc/taffrail.env           settings (root:taffrail 640; never overwritten)
set -euo pipefail

REPO_URL=${REPO_URL:-https://github.com/blongworth/taffrail.git}
REF=${REF:-main}
APP_DIR=/opt/taffrail
DATA_DIR=/var/lib/taffrail
ENV_FILE=/etc/taffrail.env
SVC_USER=taffrail

if [[ $EUID -ne 0 ]]; then
  echo "run as root (sudo $0)" >&2
  exit 1
fi

as_svc() { runuser -u "$SVC_USER" -- env HOME="$DATA_DIR" PATH="$DATA_DIR/.local/bin:$PATH" "$@"; }

echo "== packages"
apt-get update -qq
apt-get install -y -qq git curl ca-certificates python3 sqlite3 >/dev/null

echo "== user and directories"
if ! id "$SVC_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$SVC_USER"
fi
usermod -aG dialout "$SVC_USER"
install -d -o "$SVC_USER" -g "$SVC_USER" "$DATA_DIR" "$DATA_DIR/tiles" "$DATA_DIR/backups"
install -d -o "$SVC_USER" -g "$SVC_USER" "$APP_DIR"

echo "== code ($REF)"
if [[ -d $APP_DIR/.git ]]; then
  as_svc git -C "$APP_DIR" fetch --quiet origin
else
  as_svc git clone --quiet "$REPO_URL" "$APP_DIR"
fi
as_svc git -C "$APP_DIR" checkout --quiet "$REF"
# Fast-forward branches; tags and commits are already where they should be.
if as_svc git -C "$APP_DIR" symbolic-ref -q HEAD >/dev/null; then
  as_svc git -C "$APP_DIR" merge --quiet --ff-only "origin/$REF"
fi

echo "== python env"
if [[ ! -x $DATA_DIR/.local/bin/uv ]]; then
  # uv into the service user's home only, not system-wide.
  as_svc sh -c 'curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh'
fi
# System python3 (apt-patched, no download at sea) rather than .python-version's pin.
as_svc sh -c "cd '$APP_DIR' && uv sync --frozen --no-dev --python /usr/bin/python3"

echo "== config"
if [[ ! -e $ENV_FILE ]]; then
  install -m 640 -o root -g "$SVC_USER" "$APP_DIR/deploy/sbc/taffrail.env.example" "$ENV_FILE"
  echo "   created $ENV_FILE from the example: edit it, then: systemctl restart taffrail"
fi

echo "== systemd units"
# The DNS units are installed (kept up to date) here but only enabled by setup_tls.sh.
for unit in taffrail.service taffrail-backup.service taffrail-backup.timer \
            taffrail-dns.service taffrail-dns.timer; do
  install -m 644 "$APP_DIR/deploy/sbc/$unit" /etc/systemd/system/
done
systemctl daemon-reload
systemctl enable --quiet taffrail.service taffrail-backup.timer
systemctl restart taffrail.service
systemctl start taffrail-backup.timer

echo "== done"
systemctl --no-pager --lines=5 status taffrail.service || true
echo "map: http://$(hostname).local:$(grep -E '^LIVE_PORT=' "$ENV_FILE" | cut -d= -f2 || echo 8090)"
echo "HTTPS for the watch app: README \"HTTPS on the ship box\" (setup_tls.sh)"
