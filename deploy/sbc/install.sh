#!/usr/bin/env bash
# Install or update Taffrail on a ship box (Raspberry Pi OS / Debian / Ubuntu).
# Idempotent: re-run to update (git pull, uv sync, restart).
#
#   sudo ./install.sh                      # clone/update from REPO_URL at REF
#   sudo REF=raspi ./install.sh            # a specific branch or tag
#
# Layout:
#   /opt/taffrail               code + .venv (root-owned: root runs scripts from here,
#                               so the service user must not be able to change them)
#   /opt/uv                     uv (root-owned, shared with aibol)
#   /var/lib/taffrail           DB, station cache, tiles, backups (taffrail's home)
#   /etc/taffrail.env           settings (root:taffrail 640; never overwritten)
set -euo pipefail

REPO_URL=${REPO_URL:-https://github.com/blongworth/taffrail.git}
REF=${REF:-main}
APP_DIR=/opt/taffrail
DATA_DIR=/var/lib/taffrail
UV_DIR=/opt/uv
ENV_FILE=/etc/taffrail.env
TLS_DIR=/etc/taffrail/tls
SVC_USER=taffrail
umask 022  # the service user reads the root-owned code

if [[ $EUID -ne 0 ]]; then
  echo "run as root (sudo $0)" >&2
  exit 1
fi

as_svc() { runuser -u "$SVC_USER" -- env HOME="$DATA_DIR" "$@"; }

echo "== packages"
apt-get update -qq
apt-get install -y -qq git curl ca-certificates python3 sqlite3 >/dev/null

echo "== user and directories"
if ! id "$SVC_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$SVC_USER"
fi
usermod -aG dialout "$SVC_USER"
install -d -o "$SVC_USER" -g "$SVC_USER" "$DATA_DIR"
# As the service user: root would follow a symlink planted in its directory.
as_svc mkdir -p "$DATA_DIR/tiles" "$DATA_DIR/backups"

echo "== code ($REF)"
old=
if [[ -e $APP_DIR && $(stat -c %U "$APP_DIR") != root ]]; then
  # Installed when the service user owned the code: it could have changed anything
  # there (git hooks included), so don't reuse it. Put back if the update fails.
  old=$APP_DIR.old-$(date +%Y%m%d%H%M%S)
  mv "$APP_DIR" "$old"
  trap 'rm -rf "$APP_DIR"; mv "$old" "$APP_DIR"; echo "failed: put the previous $APP_DIR back" >&2' ERR
fi
if [[ -d $APP_DIR/.git ]]; then
  git -C "$APP_DIR" fetch --quiet origin
else
  git clone --quiet "$REPO_URL" "$APP_DIR"
fi
git -C "$APP_DIR" checkout --quiet "$REF"
# Fast-forward branches; tags and commits are already where they should be.
if git -C "$APP_DIR" symbolic-ref -q HEAD >/dev/null; then
  git -C "$APP_DIR" merge --quiet --ff-only "origin/$REF"
fi

echo "== python env"
if [[ ! -x $UV_DIR/uv ]]; then
  # Its own directory, not on PATH, and not the service user's home: root runs it.
  curl -LsSf https://astral.sh/uv/install.sh | env UV_UNMANAGED_INSTALL="$UV_DIR" sh
fi
# System python3 (apt-patched, no download at sea) rather than .python-version's pin.
# Dependencies from wheels only, so no third-party build script runs as root; then taffrail itself.
sync=("$UV_DIR/uv" sync --project "$APP_DIR" --frozen --no-dev --python /usr/bin/python3)
"${sync[@]}" --no-build --no-install-project
"${sync[@]}"
trap - ERR
if [[ -n $old ]]; then
  echo "   the previous install is in $old; delete it once this one works"
fi

echo "== config"
if [[ ! -e $ENV_FILE ]]; then
  install -m 640 -o root -g "$SVC_USER" "$APP_DIR/deploy/sbc/taffrail.env.example" "$ENV_FILE"
  echo "   created $ENV_FILE from the example: edit it, then: systemctl restart taffrail"
fi

if grep -q "=$DATA_DIR/tls/" "$ENV_FILE"; then
  # Set up when the certificate copies were in the service user's directory.
  host=$(sed -n 's/^TLS_HOSTNAME=//p' "$ENV_FILE" | tail -1)
  if [[ -n $host && -e /etc/letsencrypt/live/$host/privkey.pem ]]; then
    RENEWED_LINEAGE=/etc/letsencrypt/live/$host "$APP_DIR/deploy/sbc/tls_deploy_hook.sh"
    sed -i "s|=$DATA_DIR/tls/|=$TLS_DIR/|" "$ENV_FILE"
    as_svc rm -rf "$DATA_DIR/tls"
    echo "   moved the certificate copies to $TLS_DIR"
  else
    echo "   warning: no certificate for TLS_HOSTNAME in /etc/letsencrypt/live; still using $DATA_DIR/tls" >&2
  fi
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
