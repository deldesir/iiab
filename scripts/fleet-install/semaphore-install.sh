#!/bin/bash
# Install Semaphore UI natively on the hub: binary, dedicated user, Postgres database on the
# IIAB cluster, config.json (0600), admin user, systemd unit. The console answers on this
# machine only; NGINX is its door on the tailnet address, so the web server's own rules
# ('tailscale_web_admit') decide who reaches it. Safe to run again. Prints no secrets.
set -euo pipefail
LOG=${FLEET_STATE:-/var/lib/fleet}/semaphore-install.log; exec >>"$LOG" 2>&1
VER=2.19.16; CONF_DIR=/etc/semaphore; CONF=$CONF_DIR/config.json; FLEET_CONF=/etc/iiab/fleet.conf
# The address the console's door opens on: this machine's on the VPN; before it has joined, no door.
TAILIP=$(tailscale ip -4 2>/dev/null | head -1 || true); TAILIP=${TAILIP:-127.0.0.1}; PORT=3002
QUIET=/etc/iiab/fleet-quiet     # a hub that shows the fleet and acts on nothing: the console stays off
fingerprint() { { cat /usr/local/bin/semaphore "$CONF" 2>/dev/null || true; } | sha256sum; }   # on a first install neither is there
BEFORE=$(fingerprint)
echo "=== $(date +%T) binary"
id semaphore >/dev/null 2>&1 || useradd -r -m -d /var/lib/semaphore -s /usr/sbin/nologin semaphore
install -d -o semaphore -g semaphore -m 0750 /var/lib/semaphore /var/lib/semaphore/tmp
if ! /usr/local/bin/semaphore version 2>/dev/null | grep -q "$VER"; then
  T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
  curl -fsSL -o "$T/s.tgz" "https://github.com/semaphoreui/semaphore/releases/download/v$VER/semaphore_${VER}_linux_amd64.tar.gz"
  tar -xzf "$T/s.tgz" -C "$T" semaphore && install -m 0755 "$T/semaphore" /usr/local/bin/semaphore
fi
/usr/local/bin/semaphore version
echo "=== $(date +%T) database on postgresql-iiab"
# A second run keeps the existing configuration: its encryption keys sign every stored access
# key and session, and its database password must stay what the role has. Only a first run
# generates them.
if [ -f "$CONF" ]; then
  DBPW=$(python3 -c "import json; print(json.load(open('$CONF'))['postgres']['pass'])")
  echo "config exists: keeping keys and the database password"
else
  DBPW=$(openssl rand -base64 30 | tr -d '/+=' | cut -c1-28)
fi
if ! sudo -u postgres psql -tAc "select 1 from pg_roles where rolname='semaphore'" | grep -q 1; then
  printf "CREATE ROLE semaphore LOGIN PASSWORD '%s'\n" "$DBPW" | sudo -u postgres psql -v ON_ERROR_STOP=1 >/dev/null
else
  printf "ALTER ROLE semaphore WITH PASSWORD '%s'\n" "$DBPW" | sudo -u postgres psql -v ON_ERROR_STOP=1 >/dev/null
fi
sudo -u postgres psql -tAc "select 1 from pg_database where datname='semaphore'" | grep -q 1 || sudo -u postgres psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE semaphore OWNER semaphore" >/dev/null
echo "=== $(date +%T) config"
umask 077; install -d -m 0750 -o semaphore -g semaphore $CONF_DIR
ADMPW=$(grep -oE '^SEMAPHORE_ADMIN_PASSWORD=.*' $FLEET_CONF 2>/dev/null | cut -d= -f2- || true)
[ -n "$ADMPW" ] || ADMPW=$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-22)
k() { head -c 32 /dev/urandom | base64; }
[ -f "$CONF" ] || cat > $CONF <<JSON
{
  "postgres": { "host": "127.0.0.1:5432", "user": "semaphore", "pass": "$DBPW", "name": "semaphore", "options": { "sslmode": "disable" } },
  "dialect": "postgres",
  "port": ":$PORT",
  "interface": "127.0.0.1",
  "tmp_path": "/var/lib/semaphore/tmp",
  "web_host": "http://$TAILIP:$PORT",
  "access_key_encryption": "$(k)",
  "cookie_hash": "$(k)",
  "cookie_encryption": "$(k)",
  "schedule_timezone": "America/Port-au-Prince",
  "non_admin_can_create_project": false,
  "max_parallel_tasks": 2
}
JSON
# an install made before the console moved behind NGINX still names the tailnet address, and one made before this
# machine joined the VPN names no address the browsers can reach
python3 - "$CONF" "$TAILIP" "$PORT" <<'PY'
import json, sys
c = json.load(open(sys.argv[1]))
new = {**c, "interface": "127.0.0.1"}
if c.get("web_host") == f"http://127.0.0.1:{sys.argv[3]}":
    new["web_host"] = f"http://{sys.argv[2]}:{sys.argv[3]}"
if new != c:
    json.dump(new, open(sys.argv[1], "w"), indent=2)
    print("the console answers on this machine only, and names itself", new["web_host"])
PY
chown semaphore:semaphore $CONF; chmod 0600 $CONF
grep -q "^SEMAPHORE_URL=" $FLEET_CONF 2>/dev/null || printf 'SEMAPHORE_URL=http://%s:%s\nSEMAPHORE_ADMIN_USER=fleet\nSEMAPHORE_ADMIN_PASSWORD=%s\n' "$TAILIP" "$PORT" "$ADMPW" >> $FLEET_CONF
chmod 0600 $FLEET_CONF
echo "=== $(date +%T) migrate + admin"
sudo -u semaphore -H /usr/local/bin/semaphore migrate --config $CONF >/dev/null
sudo -u semaphore -H /usr/local/bin/semaphore user add --admin --login fleet --name "Fleet operator" --email "${FLEET_OPERATOR_EMAIL:-$(grep -oE '^RECIPIENT="?[^"]+' /etc/iiab/fleet-backup.conf 2>/dev/null | cut -d= -f2 | tr -d '"')}" --password "$ADMPW" --config $CONF >/dev/null 2>&1 || echo "admin user exists (kept)"
# The account the setup scripts sign in with (semaphore-seed.py, semaphore-run.py, console-link.py),
# so that the operator's own account can take a second factor. Its password lives in fleet.conf
# (0600) and is set from there on every run.
SPW=$(grep -oE '^SEMAPHORE_SCRIPTS_PASSWORD=.*' $FLEET_CONF 2>/dev/null | cut -d= -f2- || true)
[ -n "$SPW" ] || SPW=$(openssl rand -base64 24 | tr -d '/+=' | cut -c1-22)
if sudo -u semaphore -H /usr/local/bin/semaphore user add --admin --login fleet-scripts --name "Fleet setup scripts" --email "scripts@$(grep -oE '^FLEET_SITE_NAME=.*' $FLEET_CONF | cut -d= -f2- || echo fleet.local)" --password "$SPW" --config $CONF >/dev/null 2>&1; then
  echo "scripts user made"
else
  sudo -u semaphore -H /usr/local/bin/semaphore user change-by-login --login fleet-scripts --password "$SPW" --config $CONF >/dev/null 2>&1 || { echo "SEMAPHORE-INSTALL-FAILED: the scripts user exists and its password could not be set"; exit 1; }
  echo "scripts user exists: password set from fleet.conf"
fi
grep -q "^SEMAPHORE_SCRIPTS_USER=" $FLEET_CONF 2>/dev/null || printf 'SEMAPHORE_SCRIPTS_USER=fleet-scripts\nSEMAPHORE_SCRIPTS_PASSWORD=%s\n' "$SPW" >> $FLEET_CONF
chmod 0600 $FLEET_CONF
echo "=== $(date +%T) sudoers + unit"
cat > /etc/sudoers.d/semaphore-fleet <<SUDO
# Semaphore task templates run the fleet command as root, nothing else.
semaphore ALL=(root) NOPASSWD: /usr/local/sbin/fleet, /usr/local/sbin/fleet *, /usr/local/sbin/fleet-kuma-seed, /usr/local/sbin/fleet-kuma-seed *
SUDO
chmod 0440 /etc/sudoers.d/semaphore-fleet; visudo -cf /etc/sudoers.d/semaphore-fleet
cat > /etc/systemd/system/semaphore.service <<UNIT
[Unit]
Description=Semaphore UI (fleet runbooks; behind NGINX)
After=network-online.target tailscaled.service postgresql-iiab.service
Wants=network-online.target
# a quiet hub (fleet hub) starts nothing
ConditionPathExists=!$QUIET

[Service]
User=semaphore
Group=semaphore
WorkingDirectory=/var/lib/semaphore
ExecStart=/usr/local/bin/semaphore server --config /etc/semaphore/config.json
Restart=always
RestartSec=10
NoNewPrivileges=false
ProtectSystem=full
ReadWritePaths=/var/lib/semaphore /tmp
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
if [ -e "$QUIET" ]; then
  systemctl disable -q --now semaphore; echo "this hub is quiet (fleet hub): the console is installed and stays off"
else
  systemctl enable -q semaphore
  # A restart ends the task that runs in the console, so only a new version or configuration asks for one.
  if [ "$BEFORE" = "$(fingerprint)" ] && systemctl is-active -q semaphore; then echo "nothing changed: not restarted"; else systemctl restart semaphore; fi
  for _ in $(seq 1 20); do curl -s -o /dev/null -m 3 "http://127.0.0.1:$PORT/api/ping" && break; sleep 2; done
  echo "ping on this machine: $(curl -s -m 5 http://127.0.0.1:$PORT/api/ping)"
fi
[ "$TAILIP" != 127.0.0.1 ] || { echo "not on the VPN yet: no door; run this again once it has joined"; echo "=== $(date +%T) SEMAPHORE-INSTALL-OK on this machine only"; exit 0; }
echo "=== $(date +%T) the door on the tailnet address"
DOOR=/etc/nginx/sites-enabled/semaphore-tailnet.conf
cat > $DOOR <<NGINX
# Semaphore's door on the tailnet address (semaphore-install.sh). The service itself answers
# on this machine only.
server {
    listen $TAILIP:$PORT;
    server_name _;
    client_max_body_size 50m;
    location /api/ws {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$http_host;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 3600s;
    }
    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$http_host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_buffering off;
        proxy_read_timeout 600s;
    }
}
NGINX
chmod 0644 $DOOR
nginx -t 2>&1 || { rm -f $DOOR; echo "SEMAPHORE-INSTALL-FAILED: NGINX refused the door; it was removed"; exit 1; }
systemctl reload nginx
[ ! -e "$QUIET" ] || { echo "=== $(date +%T) SEMAPHORE-INSTALL-OK, off while this hub is quiet"; exit 0; }
for _ in $(seq 1 10); do PONG=$(curl -s -m 5 "http://$TAILIP:$PORT/api/ping" || true); [ -n "$PONG" ] && break; sleep 1; done
echo "ping through the door: ${PONG:-no answer after ten seconds}"
echo "=== $(date +%T) SEMAPHORE-INSTALL-OK http://$TAILIP:$PORT"
