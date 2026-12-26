#!/bin/bash
# Install Uptime Kuma natively, or move an older install to VER. Safe to run again.
# The new release is built beside the running one, so a failed download leaves the monitor as it was.
# Before a move, the database is copied to kuma.db.before-VER, to go back with the older release.
set -euo pipefail
LOG=${FLEET_STATE:-/var/lib/fleet}/uptime-kuma-install.log; exec >>"$LOG" 2>&1
VER=2.5.13; APP=/opt/uptime-kuma; DATA=/library/uptime-kuma
echo "=== $(date +%T) start $VER"
id uptime-kuma >/dev/null 2>&1 || useradd -r -d "$APP" -s /usr/sbin/nologin uptime-kuma
install -d -o uptime-kuma -g uptime-kuma -m 0750 "$DATA"
if [ -d "$APP/dist" ] && grep -q "\"version\": \"$VER\"" "$APP/package.json"; then
  echo "=== $(date +%T) KUMA-INSTALL-OK $VER is already there"; exit
fi
rm -rf "$APP.new"
git clone -q --depth 1 -b "$VER" https://github.com/louislam/uptime-kuma.git "$APP.new"
cd "$APP.new"
echo "=== $(date +%T) npm ci"
npm ci --omit=dev --no-audit --no-fund
echo "=== $(date +%T) download-dist"
npm run download-dist
[ -d dist ]
chown -R uptime-kuma:uptime-kuma "$APP.new"
if [ -f "$DATA/kuma.db" ]; then
  echo "=== $(date +%T) copy the database"
  sqlite3 "$DATA/kuma.db" ".backup '$DATA/kuma.db.before-$VER'"
  chown uptime-kuma:uptime-kuma "$DATA/kuma.db.before-$VER"; chmod 0600 "$DATA/kuma.db.before-$VER"
fi
cd /
rm -rf "$APP.old"
[ ! -d "$APP" ] || mv "$APP" "$APP.old"
mv "$APP.new" "$APP"
if systemctl is-active -q uptime-kuma; then
  echo "=== $(date +%T) restart"
  systemctl restart uptime-kuma
fi
rm -rf "$APP.old"
echo "=== $(date +%T) KUMA-INSTALL-OK $VER"
