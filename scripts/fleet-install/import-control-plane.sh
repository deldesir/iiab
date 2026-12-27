#!/bin/bash
# import-control-plane.sh: restore a fleet hub from its export (export-control-plane.sh) on this machine,
# and leave it quiet: it shows the fleet and acts on nothing until `fleet hub act`.
#
#   import-control-plane.sh BUNDLE.tar.gpg                    the hub: inventory, releases, checks, fleet site, task console
#   import-control-plane.sh BUNDLE.tar.gpg --own-sites        and the other sites of the bench the export came from
#   import-control-plane.sh BUNDLE.tar.gpg --lease-secrets    only the lease signing key and the day-code secrets
#
# Before it: ./runrole erpnext and ./runrole fleet_hub on this machine, and the fleet passphrase at
# /etc/iiab/fleet-backup.passphrase. Everything it installs comes from those two roles and the bundle, so it
# needs no Internet. Run it again with a newer bundle to bring a quiet hub up to date: the bundle's files win.
# On a machine that acts as a hub it refuses.
#
# The lease signing key and the day-code secrets stay in the bundle, and are named at the end.
# Prints no secrets. Exit 0 restored, 1 restored with warnings, 2 refused with nothing changed.
set -euo pipefail
USAGE="usage: import-control-plane.sh BUNDLE.tar.gpg [--own-sites | --lease-secrets]"
BUNDLE=${1:?$USAGE}; MODE=${2:-}
case "$MODE" in ""|--own-sites|--lease-secrets) ;; *) echo "$USAGE"; exit 2 ;; esac
ROOT=${FLEET_IMPORT_ROOT:-}     # the tests' own tree; empty on a machine
ETC=$ROOT/etc/iiab; STATE=$ROOT/var/lib/fleet; QUIET=$ETC/fleet-quiet; PASS=$ETC/fleet-backup.passphrase
B=$ROOT/home/frappe/frappe-bench; SITE=fleet.local; FLEET=$ROOT/usr/local/sbin/fleet
NGINX_SITES=$ROOT/etc/nginx/sites-enabled; CONSOLE_CONF=$ROOT/etc/semaphore/config.json
LEASE_SECRETS=(./etc/iiab/fleet-lease.key ./etc/iiab/fleet-lease-codes)

refuse() { echo "IMPORT-REFUSED: $*"; exit 2; }
WARN=0; warn() { echo "IMPORT-WARN: $*" >&2; WARN=1; }
step() { echo "=== $(date +%T) $*"; }
asf() { sudo -u frappe -H bash -lc "cd $B && $*"; }
open_bundle() { gpg --batch --quiet --passphrase-file "$PASS" -d "$BUNDLE"; }

[ "$(id -u)" = 0 ] || refuse "run it as root"
[ -r "$BUNDLE" ] || refuse "no bundle at $BUNDLE"
[ -s "$PASS" ] || refuse "put the fleet passphrase at $PASS first"
"$FLEET" hub --help >/dev/null 2>&1 || refuse "the fleet command here cannot keep a hub quiet: run ./runrole fleet_hub first"
[ -e "$QUIET" ] || [ ! -e "$ETC/fleet.yml" ] || refuse "this machine acts as a hub (it has an inventory and is not quiet). Its records would be replaced: run 'fleet hub quiet' first if that is what is wanted"

if [ "$MODE" = --lease-secrets ]; then
  open_bundle | tar -C "$ROOT/" -xpf - "${LEASE_SECRETS[@]}" || refuse "the bundle holds no lease signing key, or does not open"
  chmod 0600 "$ETC/fleet-lease.key"; chmod -R go= "$ETC/fleet-lease-codes"
  openssl pkey -in "$ETC/fleet-lease.key" -pubout 2>/dev/null | cmp -s - "$ETC/fleet-lease.pub" || refuse "the signing key is in place and is not the pair of $ETC/fleet-lease.pub: the boxes would refuse its leases"
  echo "IMPORT-OK: the lease signing key and $(find "$ETC/fleet-lease-codes" -name '*.code' | wc -l) day-code secrets are in $ETC. Next: fleet hub act"
  exit 0
fi

[ -d "$B/apps/erpnext" ] || refuse "no bench with ERPNext at $B: run ./runrole erpnext first"
T=$(mktemp -d "$ROOT/var/tmp/cp-import.XXXXXX"); trap 'rm -rf "$T"' EXIT
step "the bundle"
LEAVE=(); for s in "${LEASE_SECRETS[@]}"; do LEAVE+=(--exclude "$s"); done
[ "$MODE" = --own-sites ] || LEAVE+=(--exclude ./erp)
open_bundle | tar -C "$T" -xf - "${LEAVE[@]}" --exclude ./snipeit || refuse "the bundle does not open, or is not whole"
sed -n 1,2p "$T/MANIFEST.txt" 2>/dev/null || true
for need in etc/iiab/fleet.yml etc/iiab/fleet.conf site/site_config.json app/fleet_ops; do [ -e "$T/$need" ] || refuse "the bundle holds no $need"; done
ls "$T"/site/*-database.sql.gz >/dev/null 2>&1 || refuse "the bundle holds no database of the fleet site"
conf() { sed -n "s/^$1=//p" "$2" | tail -1; }

step "quiet, before anything is restored"
OTHER=$(conf FLEET_PUBLIC_URL "$T/etc/iiab/fleet.conf")
( umask 077; printf 'restored from %s\nsince=%s\nother=%s\n' "$(basename "$BUNDLE")" "$(date -u +%FT%TZ)" "$OTHER" > "$QUIET.new" ); mv -f "$QUIET.new" "$QUIET"
"$FLEET" hub quiet || refuse "something of the hub is still running here (above)"

step "$ETC and $STATE"
cp -a "$T/etc/iiab/." "$ETC/"
rsync -a --delete --exclude /venv --exclude '*.log' --exclude /.lock --exclude /ssh "$T/var/lib/fleet/" "$STATE/"
chmod 0640 "$ETC/fleet.yml"; chmod 0600 "$ETC/fleet.conf"
# This machine's address on the VPN, where its consoles answer; without one they answer on this machine only.
ADDR=$(tailscale ip -4 2>/dev/null | head -1 || true)
[ -n "$ADDR" ] || { ADDR=127.0.0.1; warn "this machine is not on the VPN: the consoles answer here only. Join it, then run this import again"; }
sed -i "s#^FLEET_PUBLIC_URL=.*#FLEET_PUBLIC_URL=http://$ADDR:8931#; s#^SEMAPHORE_URL=.*#SEMAPHORE_URL=http://$ADDR:3002#" "$ETC/fleet.conf"

step "the console's app"
rsync -a --delete "$T/app/fleet_ops/" "$B/apps/fleet_ops/"; chown -R frappe:frappe "$B/apps/fleet_ops"
grep -qx fleet_ops "$B/sites/apps.txt" || { sed -i -e '$a\' "$B/sites/apps.txt"; echo fleet_ops >> "$B/sites/apps.txt"; }
asf "env/bin/python -c 'import fleet_ops'" 2>/dev/null \
  || asf "env/bin/python -m pip install -q --no-deps --no-build-isolation -e apps/fleet_ops || ~/.local/bin/uv pip install -q --python env/bin/python --no-deps --no-build-isolation -e apps/fleet_ops" >"$T/pip.log" 2>&1 \
  || { tail -3 "$T/pip.log"; warn "the console's app (fleet_ops) was not installed in the bench"; }
ln -sfn "$B/apps/fleet_ops/fleet_ops/public" "$B/sites/assets/fleet_ops"

# One site from its part of the bundle. Its configuration is the export's own (so stored passwords stay readable),
# quiet, without the keys that reach another machine; its database is replaced.
restore_site() {
  local site=$1 dir=$2 url=$3 cfg="$B/sites/$1/site_config.json" db dump missing f x
  dump=$(ls "$dir"/*-database.sql.gz | head -1)
  if [ -f "$cfg" ] && ! grep -q '"restored_from_export"' "$cfg" && [ "$site" != "$SITE" ]; then
    db=$(python3 -c "import json;print(json.load(open('$cfg'))['db_name'])")
    if [ "$(mysql -N -e "select count(*) from \`$db\`.tabCompany" 2>/dev/null || echo 0)" != 0 ]; then
      warn "$site: a site of that name is in use on this machine; it was left as it is"; return 0
    fi
  fi
  install -d -o frappe -g frappe "$B/sites/$site" "$B/sites/$site"/{public,private,logs,locks} "$B/sites/$site"/{public,private}/files "$B/sites/$site/private/backups"
  python3 - "$dir/site_config.json" "$cfg" "$url" "$(basename "$BUNDLE")" <<'PY'
import json, os, sys
old = json.load(open(sys.argv[1]))
for k in ("fleet_tasks_url", "fleet_tasks_token", "fleet_monitor_url", "fleet_admin_console_url"):
    old.pop(k, None)
old.update(pause_scheduler=1, mute_emails=1, restored_from_export=sys.argv[4])
if sys.argv[3]:
    old["host_name"] = sys.argv[3]
fd = os.open(sys.argv[2] + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
with os.fdopen(fd, "w") as fh:
    json.dump(old, fh, indent=1)
os.replace(sys.argv[2] + ".new", sys.argv[2])
c = lambda s: s.replace("\\", "\\\\").replace("'", "\\'")
db, user, pw = old["db_name"], old.get("db_user") or old["db_name"], old["db_password"]
fd = os.open(sys.argv[2] + ".sql", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write(f"DROP DATABASE IF EXISTS `{db}`;\nCREATE DATABASE `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
             f"CREATE USER IF NOT EXISTS '{c(user)}'@'localhost' IDENTIFIED BY '{c(pw)}';\nALTER USER '{c(user)}'@'localhost' IDENTIFIED BY '{c(pw)}';\n"
             f"GRANT ALL ON `{db}`.* TO '{c(user)}'@'localhost';\nFLUSH PRIVILEGES;\n")
PY
  chown frappe:frappe "$cfg"
  db=$(python3 -c "import json;print(json.load(open('$cfg'))['db_name'])")
  mysql < "$cfg.sql"; rm -f "$cfg.sql"
  gunzip -c "$dump" | mysql "$db" || { warn "$site: its database was not restored"; return 0; }
  for x in files private-files; do                       # the archive names ./<site>/public/files/...
    f=$(ls "$dir"/*-"$x.tar" 2>/dev/null | head -1 || true)
    [ -z "$f" ] || tar -xf "$f" -C "$B/sites/$site/" --strip-components=2 || warn "$site: $x were not restored whole"
  done
  chown -R frappe:frappe "$B/sites/$site"
  missing=$(comm -23 <(mysql -N "$db" -e 'select app_name from `tabInstalled Application`' | sort -u) <(sort -u "$B/sites/apps.txt") | xargs)
  [ -z "$missing" ] || { warn "$site: its data is here, and the bench lacks the apps it uses: $missing. Add them to erpnext_extra_apps in $ETC/local_vars.yml, run './runrole --reinstall erpnext', then this import again"; return 0; }
  asf "bench --site $site migrate && bench --site $site clear-cache" >"$T/migrate-$site.log" 2>&1 \
    || { tail -5 "$T/migrate-$site.log"; warn "$site: its data is here, and its migration to this bench's version failed"; }
}

step "the fleet site"
restore_site "$SITE" "$T/site" "http://$ADDR:8931"
if [ "$MODE" = --own-sites ]; then
  for d in "$T"/erp/*/; do [ -d "$d" ] || continue; s=$(basename "$d"); step "the bench's own site $s"; restore_site "$s" "${d%/}" ""; done
fi
systemctl try-restart 'frappe-bench-frappe-*.service' frappe-bench-node-socketio.service 2>/dev/null || true
systemctl start frappe-bench-web.target || warn "the bench's web service did not start"

step "the task console"
if [ ! -f "$T/semaphore/config.json" ]; then echo "none in the bundle"
elif [ ! -f "$CONSOLE_CONF" ]; then warn "the task console is not installed here (fleet_hub_console, ./runrole fleet_hub): its tasks and their history stay in the bundle"
else
  systemctl stop semaphore
  sudo -u postgres psql -q -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS semaphore" -c "CREATE DATABASE semaphore OWNER semaphore" 2>&1 | grep -v NOTICE || true
  sudo -u postgres pg_restore -d semaphore < "$T/semaphore/semaphore.pgdump" || warn "the task console's database was not restored whole"   # on standard input: the postgres user cannot read root's folder
  python3 - "$T/semaphore/config.json" "$CONSOLE_CONF" "$ADDR" <<'PY'
import json, os, sys
old, new = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
for k in ("access_key_encryption", "cookie_hash", "cookie_encryption"):   # the restored rows were encrypted with these
    new[k] = old[k]
new["interface"], new["web_host"] = "127.0.0.1", f"http://{sys.argv[3]}:3002"
fd = os.open(sys.argv[2], os.O_WRONLY | os.O_TRUNC)
with os.fdopen(fd, "w") as fh:
    json.dump(new, fh, indent=2)
PY
  echo "restored; it stays off while this hub is quiet"
fi

step "the console's door"
DOOR=$NGINX_SITES/fleet-tailnet.conf
if [ ! -f "$T/nginx/fleet-tailnet.conf" ]; then warn "the bundle holds no web server file for the console"
elif [ "$ADDR" != 127.0.0.1 ] && [ ! -e "$NGINX_SITES/tailnet-fence.conf" ]; then
  rm -f "$DOOR"; warn "every machine on the VPN would reach the console, so it has no door yet: list the addresses to admit in tailscale_web_admit ($ETC/local_vars.yml), run ./runrole tailscale, then this import again"
else
  sed -E "s/listen [0-9.]+:8931/listen $ADDR:8931/" "$T/nginx/fleet-tailnet.conf" > "$DOOR"
  if nginx -t 2>"$T/nginx.log"; then systemctl reload nginx; else tail -2 "$T/nginx.log"; rm -f "$DOOR"; warn "the web server refused the console's file; it was taken out"; fi
fi

step "what is here"
count() { mysql -N _fleet_local -e "select count(*) from \`tab$1\`" 2>/dev/null || echo "?"; }
echo "boxes: $("$FLEET" list | tail -n +2 | wc -l)   releases: $(find "$ETC/fleet-releases" -name '*.manifest' | wc -l)   leases: $(find "$STATE/leases" -name '*.json' | wc -l)   newest check: $(find "$STATE/checks" -name '*.json' -printf '%TF %.5TT\n' | sort | tail -1)"
echo "fleet site: $(count 'Managed Box') boxes, $(count Customer) customers, $(count Subscription) subscriptions, $(count 'Sales Invoice') invoices, $(count 'Fleet Check') checks"
echo "left in the bundle: the lease signing key and the day-code secrets (--lease-secrets brings them)$([ "$MODE" = --own-sites ] || echo ', the other sites of its bench (--own-sites)'), the asset register if it holds one"
echo "not in the bundle: the hub's own key, which every box must accept before this machine can act on it"
"$FLEET" hub | sed -n 1p
[ "$WARN" = 0 ] || { echo "IMPORT-DONE-WITH-WARNINGS: see the IMPORT-WARN lines above; the hub is quiet and not complete"; exit 1; }
echo "IMPORT-OK: this hub is quiet. See it with: fleet status, or http://$ADDR:8931"
