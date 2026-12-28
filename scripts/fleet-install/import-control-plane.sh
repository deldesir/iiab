#!/bin/bash
# import-control-plane.sh: restore a fleet hub from its export (export-control-plane.sh) on this machine,
# and leave it quiet: it shows the fleet and acts on nothing until `fleet hub act`.
#
#   import-control-plane.sh RECORDS                    the hub: inventory, releases, checks, fleet site, task console
#   import-control-plane.sh RECORDS --own-sites        and the other sites of the bench the export came from
#   import-control-plane.sh RECORDS --lease-secrets    only what a hub needs to act: the lease signing key, the day-code
#                                                      secrets, the backup passphrases, the assistants' keys
#
# RECORDS is control-plane-records-STAMP.tar.gpg. The last two take what they bring from the other file of the same
# export, control-plane-rest-STAMP.tar.gpg, which stands beside it. An export of one file, control-plane-export-STAMP.tar.gpg,
# as older hubs write it, works in the place of both. A hub that stands by gets its records opened (.tar), and then needs no passphrase.
#
# Before it: ./runrole erpnext and ./runrole fleet_hub on this machine, and the fleet passphrase at
# /etc/iiab/fleet-backup.passphrase. Everything it installs comes from those two roles and the export, so it
# needs no Internet. Run it again with a newer export to bring a quiet hub up to date: the export's records win.
# On a machine that acts as a hub it refuses. It refuses an export older than what is here too, since the records in
# between would be lost; with --older, as a last word, it restores that one all the same.
#
# What a hub needs to act is never restored unasked, and is named at the end.
# Prints no secrets. Exit 0 restored, 1 restored with warnings, 2 refused with nothing changed, 3 stopped on
# the way: the machine is quiet and not complete, and the same command again starts over.
set -Eeuo pipefail
USAGE="usage: import-control-plane.sh control-plane-records-STAMP.tar.gpg [--own-sites | --lease-secrets] [--older]"
BUNDLE=${1:?$USAGE}; shift; MODE=""; OLDER=0
for a in "$@"; do
  case "$a" in --older) OLDER=1 ;; --own-sites|--lease-secrets) [ -z "$MODE" ] || { echo "$USAGE"; exit 2; }; MODE=$a ;; *) echo "$USAGE"; exit 2 ;; esac
done
ROOT=${FLEET_IMPORT_ROOT:-}     # the tests' own tree; empty on a machine
ETC=$ROOT/etc/iiab; STATE=$ROOT/var/lib/fleet; QUIET=$ETC/fleet-quiet; PASS=$ETC/fleet-backup.passphrase
B=$ROOT/home/frappe/frappe-bench; SITE=fleet.local; FLEET=$ROOT/usr/local/sbin/fleet
NGINX_SITES=$ROOT/etc/nginx/sites-enabled; CONSOLE_CONF=$ROOT/etc/semaphore/config.json
# What a hub needs to act: in the rest of an export, and in an older one-file export among everything else.
TO_ACT=(./etc/iiab/fleet-lease.key ./etc/iiab/fleet-lease-codes ./etc/iiab/fleet-backup.passphrase ./etc/iiab/fleet-backup.passphrase.d ./var/lib/fleet/assistant)

T=""; UNFINISHED=0; SAID=0
end() {     # whatever ends the run, nothing unpacked stays behind, and a run that did not end says so
  local rc=$?
  [ -z "$T" ] || rm -rf "$T"
  [ "$UNFINISHED" = 0 ] || { echo "IMPORT-STOPPED: this hub is quiet and not complete (above says where it stopped). Run the same command again"; exit 3; }
  [ "$rc" != 1 ] || [ "$SAID" = 1 ] || { echo "IMPORT-STOPPED: it did not end (above says where). Run the same command again"; exit 3; }     # 1 says restored, with warnings
  exit "$rc"
}
trap end EXIT; trap 'exit 130' INT TERM
refuse() { echo "IMPORT-REFUSED: $*"; exit 2; }
WARN=0; warn() { echo "IMPORT-WARN: $*" >&2; WARN=1; }
step() { echo "=== $(date +%T) $*"; }
asf() { sudo -u frappe -H bash -lc "cd $B && $*"; }
open_bundle() { case $1 in *.gpg) gpg --batch --quiet --passphrase-file "$PASS" -d "$1" 8<&- ;; *) cat "$1" ;; esac; }     # not the lock (8): gpg may leave its agent running
refuse_when_acting() { [ -e "$QUIET" ] || [ ! -e "$ETC/fleet.yml" ] || refuse "this machine acts as a hub (it has an inventory and is not quiet). Its records would be replaced: run 'fleet hub quiet' first if that is what is wanted"; }

# When the records here were made, in seconds, whatever zone each machine lives in: the export they came from says it
# (made=). A hub that was put quiet by hand acted until its newest check or its last command, whichever came later.
here() {
  [ -e "$QUIET" ] && [ -e "$ETC/fleet.yml" ] || return 0
  local made last; made=$(sed -n 's/^made=//p' "$QUIET" | tail -1)
  if [ -z "$made" ]; then
    last=$(grep -v '\] hub quiet' "$STATE/actions.log" 2>/dev/null | tail -1 | cut -d' ' -f1 || true)
    made=$({ find "$STATE/checks" -type f -name '*.json' -printf '%T@\n' 2>/dev/null; [ -z "$last" ] || date -d "$last" +%s; } | cut -d. -f1 | sort -n | tail -1 || true)
  fi
  echo "$made"
}

[ "$(id -u)" = 0 ] || refuse "run it as root"
# The two files of an export, whichever of them was named: the same folder, the same stamp.
NAME=$(basename "$BUNDLE"); DIR=$(dirname "$BUNDLE"); REST=$BUNDLE
if [[ $NAME =~ ^control-plane-(records|rest)-([0-9]{8}-[0-9]{6})\.tar(\.gpg)?$ ]]; then
  REST=$DIR/control-plane-rest-${BASH_REMATCH[2]}.tar.gpg
  [ "${BASH_REMATCH[1]}" = records ] || [ "$MODE" = --lease-secrets ] || refuse "$NAME is the rest of an export. Name its records: $DIR/control-plane-records-${BASH_REMATCH[2]}.tar.gpg"
fi
[ -r "$BUNDLE" ] || refuse "no export at $BUNDLE"
[ -z "$MODE" ] || [ -r "$REST" ] || refuse "$MODE brings what is in the other file of this export, and it is not here: $REST"
{ [[ $BUNDLE != *.gpg ]] && [ -z "$MODE" ]; } || [ -s "$PASS" ] || refuse "put the fleet passphrase at $PASS first"
"$FLEET" hub --help >/dev/null 2>&1 || refuse "the fleet command here cannot keep a hub quiet: run ./runrole fleet_hub first"
refuse_when_acting
exec 8< "$ETC"; flock -n 8 || refuse "another import is at work on this machine"

if [ "$MODE" = --lease-secrets ]; then
  [ -s "$ETC/fleet-lease.pub" ] || refuse "no $ETC/fleet-lease.pub here to check the key against: restore the hub first (the same command without --lease-secrets)"
  T=$(mktemp -d "$ROOT/run/cp-import.XXXXXX") || refuse "no room in $ROOT/run"     # in memory: nothing is written in $ETC before the pair is checked
  OTHERS=(); for x in site app semaphore nginx erp snipeit kuma reference var/lib/fleet/checks; do OTHERS+=(--exclude "./$x"); done
  open_bundle "$REST" | tar -C "$T" --no-overwrite-dir -xpf - "${OTHERS[@]}" || refuse "$(basename "$REST") does not open, or is not whole"
  F=$T/etc/iiab
  [ -s "$F/fleet-lease.key" ] || refuse "$(basename "$REST") holds no lease signing key"
  openssl pkey -in "$F/fleet-lease.key" -pubout 2>/dev/null | cmp -s - "$ETC/fleet-lease.pub" || refuse "the export's signing key is not the pair of $ETC/fleet-lease.pub: the boxes would refuse its leases"
  cp -a "$F/fleet-lease.key" "$ETC/"; chmod 0600 "$ETC/fleet-lease.key"
  for d in fleet-lease-codes fleet-backup.passphrase.d; do
    [ ! -d "$F/$d" ] || { cp -a "$F/$d" "$ETC/"; chmod -R go= "$ETC/$d"; }
  done
  [ ! -d "$T/var/lib/fleet/assistant" ] || { cp -a "$T/var/lib/fleet/assistant" "$STATE/"; chmod -R go= "$STATE/assistant"; }
  many() { find "$1" -type f 2>/dev/null | wc -l; }
  echo "IMPORT-OK: the lease signing key and $(many "$ETC/fleet-lease-codes") day-code secrets are in $ETC, with $(many "$ETC/fleet-backup.passphrase.d") boxes' own backup passphrases, and $(many "$STATE/assistant") assistants' keys in $STATE. Next: fleet hub act"
  exit 0
fi

[ -d "$B/apps/erpnext" ] || refuse "no bench with ERPNext at $B: run ./runrole erpnext first"
rm -rf "$ROOT"/var/tmp/cp-import.*      # what an import cut off by a power cut left: no other one is at work now
T=$(mktemp -d "$ROOT/var/tmp/cp-import.XXXXXX") || refuse "no room in $ROOT/var/tmp"
step "the export"
LEAVE=(--exclude ./erp --exclude ./snipeit --exclude ./kuma); for x in "${TO_ACT[@]}"; do LEAVE+=(--exclude "$x"); done
open_bundle "$BUNDLE" | tar -C "$T" --no-overwrite-dir -xf - "${LEAVE[@]}" || refuse "$NAME does not open, or is not whole"
if [ "$MODE" = --own-sites ]; then      # of the rest, the sites alone
  OTHERS=(); for x in etc var site app semaphore nginx snipeit kuma reference MANIFEST.txt; do OTHERS+=(--exclude "./$x"); done
  open_bundle "$REST" | tar -C "$T" --no-overwrite-dir -xf - "${OTHERS[@]}" || refuse "$(basename "$REST") does not open, or is not whole"
fi
sed -n 1,2p "$T/MANIFEST.txt" 2>/dev/null || true
for need in MANIFEST.txt etc/iiab/fleet.yml etc/iiab/fleet.conf site/site_config.json app/fleet_ops; do [ -e "$T/$need" ] || refuse "$NAME holds no $need"; done
ls "$T"/site/*-database.sql.gz >/dev/null 2>&1 || refuse "$NAME holds no database of the fleet site"
MADE=$(stat -c %Y "$T/MANIFEST.txt"); HERE=$(here)
if [ "$OLDER" = 0 ] && [ -n "$HERE" ] && [ "$MADE" -lt "$HERE" ]; then
  day() { date -d "@$1" '+%d %b %Y %H:%M'; }
  ! grep -q '^unfinished=' "$QUIET" || refuse "the last import here did not end, and it was of a newer export (made $(day "$HERE")) than this one ($(day "$MADE")). Run that one again, or this one with --older"
  grep -q '^made=' "$QUIET" || refuse "this machine acted as a hub after this export was made ($(day "$MADE")): its newest check or command is of $(day "$HERE"). If it did no work of its own since the export, and only started again, add --older"
  refuse "this export was made $(day "$MADE"), before the records here ($(day "$HERE")), and what happened in between would be lost. --lease-secrets takes what a hub needs to act from it and leaves these records alone. --older restores it all the same"
fi
# Whether a site's database is in use: a company in it, or anything this cannot read. A database that is not there is not.
in_use() {
  local n
  n=$(mysql -N -e "select count(*) from information_schema.tables where table_schema = '$1'" 2>/dev/null) || return 0
  [ "$n" != 0 ] || return 1
  n=$(mysql -N -e "select count(*) from \`$1\`.tabCompany" 2>/dev/null) || return 0
  [ "$n" != 0 ]
}
key() { python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2]) or '')" "$1" "$2"; }
[ -e "$QUIET" ] || [ ! -f "$B/sites/$SITE/site_config.json" ] || ! in_use "$(key "$B/sites/$SITE/site_config.json" db_name)" \
  || refuse "the fleet site on this machine is in use, and this machine is not a quiet hub: run 'fleet hub quiet' first if its records are to be replaced"
conf() { sed -n "s/^$1=//p" "$2" | tail -1; }
# A site's database is dropped before it is restored, so the room for all of it is asked for first: the databases at twice
# the size of their dumps, and what was unpacked once more.
DATA=$ROOT/var/lib/mysql; [ -d "$DATA" ] || DATA=$B
NEED=$(du -sk "$T" | cut -f1)
for d in "$T"/site/*-database.sql.gz "$T"/erp/*/*-database.sql.gz; do
  [ -e "$d" ] || continue
  n=$(gunzip -c "$d" | wc -c) || refuse "$(basename "$d") in $NAME is not whole"
  NEED=$((NEED + n / 512))
done
FREE=$(df -Pk "$DATA" | awk 'NR == 2 {print $4}')
[ "$FREE" -gt "$NEED" ] || refuse "this restore needs about $((NEED / 1024 + 1)) MB, and the disk of $DATA has $((FREE / 1024)) MB free"

step "quiet, before anything is restored"
refuse_when_acting     # again: reading the export took its time, and somebody may have let this hub act meanwhile
OTHER=$(conf FLEET_PUBLIC_URL "$T/etc/iiab/fleet.conf")
UNFINISHED=1
( umask 077; printf 'restored from %s\nmade=%s\nsince=%s\nother=%s\nunfinished=yes\n' "$NAME" "$MADE" "$(date -u +%FT%TZ)" "$OTHER" > "$QUIET.new" ); mv -f "$QUIET.new" "$QUIET"
"$FLEET" hub quiet || { echo "something of the hub still runs here (above)"; exit 3; }

step "$ETC and $STATE"
# Two of the files also belong to a machine that mails backups or keeps a copy off the site: its own stay. What an
# import wrote itself is known by its sum, and follows the export.
SUMS=$ETC/fleet-import.sums
sum() { sha256sum < "$1" | cut -d' ' -f1; }
: > "$T/sums"
for f in fleet-backup.conf second-brain-offsite.conf; do
  known=$(grep "^$f " "$SUMS" 2>/dev/null || true)
  if [ ! -e "$T/etc/iiab/$f" ]; then :                    # none in this export: what is known of it stays
  elif [ ! -e "$ETC/$f" ] || [ "$known" = "$f $(sum "$ETC/$f")" ]; then known="$f $(sum "$T/etc/iiab/$f")"
  elif ! cmp -s "$T/etc/iiab/$f" "$ETC/$f"; then rm "$T/etc/iiab/$f"; warn "$ETC/$f was here already and differs from the export's: this machine's was kept (without it here, the next import brings the hub's)"; fi
  [ -z "$known" ] || echo "$known" >> "$T/sums"
done
cp "$T/sums" "$SUMS"
cp -a "$T/etc/iiab/." "$ETC/"
# Not the state of the agent, which is about the machine it runs on (scripts/fleet-agent).
# Nor the assistants' keys, which --lease-secrets brings and no newer export takes away again.
AGENT=(--exclude /assistant); for x in /lease-state.json /lease-clock /lease-unlock /suspended.json /.lease.lock '/agent-*'; do AGENT+=(--exclude "$x"); done
rsync -a --delete --exclude /venv --exclude '*.log' --exclude /.lock --exclude /ssh "${AGENT[@]}" "$T/var/lib/fleet/" "$STATE/"
chmod 0640 "$ETC/fleet.yml"; chmod 0600 "$ETC/fleet.conf"
# This machine's address on the VPN, where its consoles answer; without one they answer on this machine only.
ADDR=$(tailscale ip -4 2>/dev/null | head -1 || true)
[ -n "$ADDR" ] || { ADDR=127.0.0.1; warn "this machine is not on the VPN: the consoles answer here only. Join it, then run this import again"; }
sed -i "s#^FLEET_PUBLIC_URL=.*#FLEET_PUBLIC_URL=http://$ADDR:8931#; s#^SEMAPHORE_URL=.*#SEMAPHORE_URL=http://$ADDR:3002#" "$ETC/fleet.conf"

# The boxes' host keys: the fleet command's ssh refuses a machine it does not know.
if [ -f "$T/reference/known_hosts" ]; then
  install -d -m 0700 "$ROOT/root/.ssh"; touch "$ROOT/root/.ssh/known_hosts"
  grep -vxFf "$ROOT/root/.ssh/known_hosts" "$T/reference/known_hosts" > "$T/known" || true
  cat "$T/known" >> "$ROOT/root/.ssh/known_hosts"; chmod 0600 "$ROOT/root/.ssh/known_hosts"
fi

step "the console's app"
rsync -a --delete --exclude /.git "$T/app/fleet_ops/" "$B/apps/fleet_ops/"; chown -R frappe:frappe "$B/apps/fleet_ops"
importable() { asf "env/bin/python -c 'import fleet_ops'" 2>/dev/null; }
importable || asf "\$HOME/.local/bin/uv pip install -q --offline --python env/bin/python --no-deps --no-build-isolation -e apps/fleet_ops" >"$T/pip.log" 2>&1 || tail -3 "$T/pip.log"
if importable; then
  grep -qx fleet_ops "$B/sites/apps.txt" || { sed -i -e '$a\' "$B/sites/apps.txt"; echo fleet_ops >> "$B/sites/apps.txt"; }
else
  sed -i '/^fleet_ops$/d' "$B/sites/apps.txt"; warn "the console's app (fleet_ops) was not installed in the bench: run './runrole --reinstall fleet_hub', then this import again"
fi
ln -sfn "$B/apps/fleet_ops/fleet_ops/public" "$B/sites/assets/fleet_ops"

# One site from its part of the export. Its configuration is the export's own (so stored passwords stay readable),
# quiet, without the keys that reach another machine; its database is replaced.
without() { [ "$1" != "$SITE" ] || { echo "$1: $2"; exit 3; }; warn "$1: $2"; }     # the hub is nothing without the fleet site's records
restore_site() {
  local site=$1 dir=$2 url=$3 cfg="$B/sites/$1/site_config.json" db dump missing f x other
  dump=$(find "$dir" -maxdepth 1 -name '*-database.sql.gz' | head -1)
  [ -n "$dump" ] || ! compgen -G "$dir/*-database*-enc.sql.gz" > /dev/null || { warn "$site: its backup in this export is encrypted by the site itself, and is left there: 'bench --site $site restore' opens it with the backup_encryption_key of its site_config.json"; return 0; }
  [ -n "$dump" ] && [ -f "$dir/site_config.json" ] || { warn "$site: the export holds no backup of it (it failed when the export was made)"; return 0; }
  db=$(key "$dir/site_config.json" db_name)
  other=$(python3 - "$B/sites" "$site" "$db" <<'PY'
import glob, json, os, sys
for p in glob.glob(os.path.join(sys.argv[1], "*", "site_config.json")):
    name = os.path.basename(os.path.dirname(p))
    if name != sys.argv[2] and json.load(open(p)).get("db_name") == sys.argv[3]:
        print(name)
PY
)
  [ -z "$other" ] || { without "$site" "its database has the name of the one $other uses on this machine; nothing of it was restored"; return 0; }
  if [ "$site" != "$SITE" ] && [ -f "$cfg" ] && [ -z "$(key "$cfg" restored_from_export)" ] && in_use "$(key "$cfg" db_name)"; then
    warn "$site: a site of that name is in use on this machine; it was left as it is"; return 0
  fi
  install -d -o frappe -g frappe "$B/sites/$site" "$B/sites/$site"/{public,private,logs,locks} "$B/sites/$site"/{public,private}/files "$B/sites/$site/private/backups"
  python3 - "$dir/site_config.json" "$cfg" "$url" "$(basename "$BUNDLE")" "$T/site.sql" <<'PY'
import json, os, sys
old = json.load(open(sys.argv[1]))
for k in ("fleet_tasks_url", "fleet_tasks_token", "fleet_monitor_url", "fleet_admin_console_url"):
    old.pop(k, None)
old.pop("came_with_the_hub", None)
old.setdefault("before_fleet_quiet", {k: old[k] for k in ("pause_scheduler", "mute_emails") if k in old})   # put back by fleet hub act
old.update(pause_scheduler=1, mute_emails=1, restored_from_export=sys.argv[4])
if sys.argv[3]:
    old["host_name"] = sys.argv[3]
fd = os.open(sys.argv[2] + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
with os.fdopen(fd, "w") as fh:
    json.dump(old, fh, indent=1)
os.replace(sys.argv[2] + ".new", sys.argv[2])
c = lambda s: s.replace("\\", "\\\\").replace("'", "\\'")
db, user, pw = old["db_name"], old.get("db_user") or old["db_name"], old["db_password"]
fd = os.open(sys.argv[5], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write(f"DROP DATABASE IF EXISTS `{db}`;\nCREATE DATABASE `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;\n"
             f"CREATE USER IF NOT EXISTS '{c(user)}'@'localhost' IDENTIFIED BY '{c(pw)}';\nALTER USER '{c(user)}'@'localhost' IDENTIFIED BY '{c(pw)}';\n"
             f"GRANT ALL ON `{db}`.* TO '{c(user)}'@'localhost';\nFLUSH PRIVILEGES;\n")
PY
  chown frappe:frappe "$cfg"
  mysql < "$T/site.sql"; rm -f "$T/site.sql"
  gunzip -c "$dump" | mysql "$db" || { without "$site" "its database was not restored"; return 0; }
  # Mail that was waiting when the export was made has been sent by the hub that made it.
  mysql "$db" -e "update \`tabEmail Queue\` set status = 'Error', error = 'Restored from an export: not sent from this machine' where status in ('Not Sent', 'Sending', 'Partially Sent')" || warn "$site: mail that was waiting in the export may go out once this hub acts"
  for x in files private-files; do                       # the archive names ./<site>/public/files/...
    f=$(ls "$dir"/*-"$x.tar" 2>/dev/null | head -1 || true)
    [ -z "$f" ] || tar -xf "$f" -C "$B/sites/$site/" --strip-components=2 || warn "$site: $x were not restored whole"
  done
  chown -R frappe:frappe "$B/sites/$site"
  missing=$(comm -23 <(mysql -N "$db" -e 'select app_name from `tabInstalled Application`' | sort -u) <(sort -u "$B/sites/apps.txt") | xargs)
  if [ -n "$missing" ]; then
    warn "$site: its data is here, and the bench lacks the apps it uses: $missing. Add them to erpnext_profile_apps in $ETC/local_vars.yml, run './runrole --reinstall erpnext', then this import again"
    for x in $missing; do sed -n "s/^$x \([^ ]*\) \([^ ]*\) .*/  $x: \1 (\2)/p" "$T/reference/apps.txt" 2>/dev/null || true; done
    return 0
  fi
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
if [ ! -f "$T/semaphore/config.json" ]; then echo "none in the export"
elif [ ! -f "$CONSOLE_CONF" ]; then echo "none on this machine (fleet_hub_console in $ETC/local_vars.yml): its tasks and their history stay in the export"
else
  systemctl stop semaphore
  sudo -u postgres psql -q -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS semaphore" -c "CREATE DATABASE semaphore OWNER semaphore" 2>&1 | grep -v NOTICE || true
  sudo -u postgres pg_restore -d semaphore < "$T/semaphore/semaphore.pgdump" || warn "the task console's database was not restored whole"   # on standard input: the postgres user cannot read root's folder
  # A task that waited or ran when the export was made is the other hub's: it does not start here.
  sudo -u postgres psql -q -d semaphore -c "update task set status = 'stopped' where status not in ('success', 'error', 'stopped')" || warn "a task that waited in the export may start once this hub acts"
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
if [ ! -f "$T/nginx/fleet-tailnet.conf" ]; then warn "$NAME holds no web server file for the console"
elif [ "$ADDR" != 127.0.0.1 ] && [ ! -e "$NGINX_SITES/tailnet-fence.conf" ]; then
  rm -f "$DOOR"; warn "every machine on the VPN would reach the console, so it has no door yet: list the addresses to admit in tailscale_web_admit ($ETC/local_vars.yml), run ./runrole tailscale, then this import again"
else
  sed -E "s/listen [0-9.]+:8931/listen $ADDR:8931/" "$T/nginx/fleet-tailnet.conf" > "$DOOR"
  if nginx -t 2>"$T/nginx.log"; then systemctl reload nginx; else tail -2 "$T/nginx.log"; rm -f "$DOOR"; warn "the web server refused the console's file; it was taken out"; fi
fi

step "what is here"
[ ! -d "$B/apps/fleet_ops/.git" ] || echo "the console's app: the export's files, in the clone that was here (its history was kept)"
FDB=$(key "$B/sites/$SITE/site_config.json" db_name)
count() { mysql -N -e "select count(*) from \`$FDB\`.\`tab$1\`" 2>/dev/null || true; }
[ -n "$(count 'Managed Box')" ] || without "$SITE" "its records cannot be read"
WANT=$(python3 -c "import sys, yaml; print(len((yaml.safe_load(open(sys.argv[1])) or {}).get('boxes') or []))" "$T/etc/iiab/fleet.yml")
GOT=$("$FLEET" list | tail -n +2 | wc -l) || GOT=0
[ "$GOT" = "$WANT" ] || warn "the inventory names $WANT boxes and the fleet command here shows $GOT"
echo "boxes: $GOT   releases: $(find "$ETC/fleet-releases" -name '*.manifest' 2>/dev/null | wc -l)   leases: $(find "$STATE/leases" -name '*.json' 2>/dev/null | wc -l)   newest check: $(find "$STATE/checks" -name '*.json' -printf '%TF %.5TT\n' 2>/dev/null | sort | tail -1)"
LINE="fleet site:"
for d in 'Managed Box' Customer Subscription 'Sales Invoice' 'Fleet Check'; do n=$(count "$d"); LINE+=" $d ${n:-unreadable},"; [ -n "$n" ] || warn "the fleet site's $d records cannot be read"; done
echo "${LINE%,}"
echo "left in $(basename "$REST"): the lease signing key, the day-code secrets and what else a hub needs to act (--lease-secrets brings them)$([ "$MODE" = --own-sites ] || echo ', the other sites of its bench (--own-sites)'), the asset register if it holds one, and in reference/ the other hub's local_vars.yml and web server files"
echo "not in the export: the hub's own key, which every box must accept before this machine can act on it"
[ "$MODE" != --own-sites ] || echo "the other sites now exist on two machines: they are paused here until 'fleet hub act --own-sites', and 'fleet hub quiet --own-sites' pauses them on the other one"
sed -i '/^unfinished=/d' "$QUIET"; UNFINISHED=0
"$FLEET" hub || warn "this hub is not quiet yet (above)"
[ "$WARN" = 0 ] || { echo "IMPORT-DONE-WITH-WARNINGS: see the IMPORT-WARN lines above; the hub is quiet and not complete"; SAID=1; exit 1; }
echo "IMPORT-OK: this hub is quiet. See it with: fleet status, or http://$ADDR:8931"
