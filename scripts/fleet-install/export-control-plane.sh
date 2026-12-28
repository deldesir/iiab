#!/bin/bash
# export-control-plane.sh: everything that makes this machine the fleet hub, in two files encrypted with
# the fleet passphrase, for import on another machine (import-control-plane.sh).
#
#   control-plane-records-<stamp>.tar.gpg   what a hub shows: the inventory, the releases, the boxes' settings, the
#       checks and the leases issued (/var/lib/fleet), the fleet site with the source of its app, the task console,
#       its door, the boxes' host keys and the list of the bench's apps. A hub that stands by gets this file alone.
#   control-plane-rest-<stamp>.tar.gpg      what a hub needs to act, and what only this machine has: the lease signing
#       key and the day codes, the backup passphrases, the assistants' keys to the shops, every other site of the bench
#       (erp/<site>/), the asset register (Snipe-IT) when it is here, this machine's own settings and web server
#       files (reference/), the monitor's data (only if it moves too).
#
# The two files of one export carry the same stamp, and both are needed to take the hub's place.
#   export-control-plane.sh [FOLDER]        /library/backups when none is given. Prints no secrets.
# Run nightly by fleet-export.timer: the export doubles as the hub's own backup, which the observer's
# fleet-backup-mail pulls and mails; the newest KEEP (7) exports stay in the folder.
set -euo pipefail
STAMP=$(date +%Y%m%d-%H%M%S); OUT=${1:-/library/backups}
B=/home/frappe/frappe-bench; SITE=fleet.local; PASS=/etc/iiab/fleet-backup.passphrase
[ -s "$PASS" ] || { echo "missing $PASS"; exit 2; }
[ -d "$OUT" ] || { echo "no folder at $OUT"; exit 2; }
[ ! -e /etc/iiab/fleet-quiet ] || { echo "this hub is quiet (fleet hub): the acting hub's export is the one to keep"; exit 2; }
# what an export cut off by a power cut left
find /var/tmp -maxdepth 1 -name 'cp-export.*' -mmin +1440 -exec rm -rf {} +; find "$OUT" -maxdepth 1 -name 'control-plane-*.part' -mmin +1440 -delete
T=$(mktemp -d /var/tmp/cp-export.XXXXXX); trap 'rm -rf "$T" "$OUT/control-plane-"{records,rest}"-$STAMP.tar.gpg.part"' EXIT
R=$T/records; S=$T/rest
mkdir -p "$R/etc/iiab" "$R/var/lib" "$R/site" "$R/app" "$R/semaphore" "$R/nginx" "$R/reference" "$S/etc/iiab" "$S/var/lib/fleet" "$S/reference/nginx" "$S/kuma"
chmod 0700 "$R" "$S"      # each archive's own folder: whoever unpacks one gets a folder that is closed to others
for f in fleet.yml fleet.conf fleet-catalog.yml second-brain-offsite.conf fleet-backup.conf fleet-lease.pub fleet-releases fleet-vars; do
  [ ! -e /etc/iiab/$f ] || cp -a /etc/iiab/$f "$R/etc/iiab/"
done
for f in fleet-lease.key fleet-lease-codes fleet-backup.passphrase fleet-backup.passphrase.d; do
  [ ! -e /etc/iiab/$f ] || cp -a /etc/iiab/$f "$S/etc/iiab/"
done
# Not what is about this machine: its open connections (ssh), and what a hub that stands by said of its own copy.
rsync -a --exclude venv --exclude '*.log' --exclude agent-test --exclude /ssh --exclude /standby-has --exclude /assistant /var/lib/fleet/ "$R/var/lib/fleet/"
[ ! -d /var/lib/fleet/assistant ] || cp -a /var/lib/fleet/assistant "$S/var/lib/fleet/"
# to_rest FILE...: from the records to the same place in the rest; a name that is not there is passed over
to_rest() { local f to; for f in "$@"; do [ -e "$f" ] || continue; to=$S${f#"$R"}; mkdir -p "$(dirname "$to")"; mv "$f" "$to"; done; }
# a site's settings from before a rebuild (demo-rebuild.sh), and what was given to a role for one run (fleet runrole --vars)
to_rest "$R/var/lib/fleet/site_config."* "$R/var/lib/fleet/runrole-vars-"*.json
# This machine's own settings go with the rest, under whichever of its records they were pulled too (fleet vars pull).
if own=$(python3 -c "import sys, yaml; print(*[b['id'] for b in yaml.safe_load(open(sys.argv[1]))['boxes'] if b.get('local')])" /etc/iiab/fleet.yml 2>/dev/null); then
  for id in $own; do to_rest "$R/etc/iiab/fleet-vars/$id.local_vars.yml"; done
else
  echo "WARN: the inventory does not say which records are this machine's, so every box's settings go with the rest"
  to_rest "$R/etc/iiab/fleet-vars"
fi
# backup SITE FOLDER: a backup of the site made now, with its files, by the names bench gives them at its end: another run
# may be writing one of the same site at this moment. A site may encrypt its own (Encrypt Backups in its System
# Settings), and Frappe then adds -enc to the names.
backup() {
  local said kind f; said=$(sudo -u frappe -H bash -lc "cd $B && bench --site $1 backup --with-files") || return 1
  for kind in Database Public Private; do
    f=$(sed -nE "s/^$kind *: ([^ ]+) .*/\1/p" <<< "$said" | tail -1)
    if [ -n "$f" ]; then cp -a "$f" "$2/" || return 1
    elif [ $kind = Database ]; then return 1
    else echo "WARN: the ${kind,,} files of $1 are not in its backup"; fi
  done
}
echo "=== fleet site backup"
backup "$SITE" "$R/site" || { echo "EXPORT-FAILED: the fleet site was not backed up; the earlier exports are untouched"; exit 1; }
compgen -G "$R/site/*-database.sql.gz" > /dev/null || { echo "EXPORT-FAILED: the fleet site encrypts its own backups, and no other hub could restore it: switch Encrypt Backups off in its System Settings; the earlier exports are untouched"; exit 1; }
cp -a $B/sites/$SITE/site_config.json "$R/site/site_config.json"
# Every other site on the bench is backed up the same way under erp/<site>/, or the space-separated
# ERP_SITES list when set. One failing site warns; the export goes on.
ERP_SITES=${ERP_SITES:-$(for c in $B/sites/*/site_config.json; do s=$(basename "$(dirname "$c")"); if [ -f "$c" ] && [ "$s" != "$SITE" ]; then printf '%s ' "$s"; fi; done)}
for ERP_SITE in $ERP_SITES; do
  [ -f $B/sites/$ERP_SITE/site_config.json ] || { echo "WARN: no site $ERP_SITE on this bench, skipped"; continue; }
  echo "=== hub site backup ($ERP_SITE)"; mkdir -p "$S/erp/$ERP_SITE"
  backup "$ERP_SITE" "$S/erp/$ERP_SITE" || { echo "WARN: backup of $ERP_SITE failed, skipped"; continue; }
  cp -a $B/sites/$ERP_SITE/site_config.json "$S/erp/$ERP_SITE/site_config.json"
done
# Snipe-IT (roles/snipeit) when the hub carries the asset register: database dump, .env, private and public uploads.
if [ -f /opt/iiab/snipe-it/.env ]; then
  echo "=== snipe-it backup"; mkdir -p "$S/snipeit"
  SIT_DB=$(sed -n 's/^DB_DATABASE=//p' /opt/iiab/snipe-it/.env | tr -d "'\"")
  mysqldump --single-transaction "$SIT_DB" | gzip > "$S/snipeit/$SIT_DB.sql.gz" || echo "WARN: snipe-it database dump failed"
  tar -C /opt/iiab/snipe-it -cf "$S/snipeit/files.tar" .env storage/app public/uploads || echo "WARN: snipe-it files incomplete"
  # an optional working folder kept beside the register: SNIPEIT_WORKDIR in the environment or in /etc/iiab/fleet.conf
  WORKDIR=${SNIPEIT_WORKDIR:-$(sed -n 's/^SNIPEIT_WORKDIR=//p' /etc/iiab/fleet.conf 2>/dev/null | tail -1 || true)}
  if [ -n "$WORKDIR" ]; then
    if [ -d "$WORKDIR" ]; then
      tar -C "$(dirname "$WORKDIR")" -cf "$S/snipeit/workdir.tar" "$(basename "$WORKDIR")" || echo "WARN: register working folder incomplete"
    else
      echo "WARN: SNIPEIT_WORKDIR is set and is not a directory"
    fi
  fi
fi
echo "=== app source (private repository)"
rsync -a --exclude __pycache__ --exclude .git $B/apps/fleet_ops/ "$R/app/fleet_ops/"
COMMIT=$(sudo -u frappe git -C $B/apps/fleet_ops rev-parse HEAD) || echo "WARN: the commit of fleet_ops is not known"
echo "${COMMIT:-}" > "$R/app/fleet_ops.commit"
if [ -f /etc/semaphore/config.json ]; then
  echo "=== semaphore"; cp -a /etc/semaphore/config.json "$R/semaphore/"
  # shellcheck disable=SC2024  # the redirect runs as root on purpose: the postgres user cannot write root's temp dir
  sudo -u postgres pg_dump -Fc semaphore > "$R/semaphore/semaphore.pgdump"
fi
[ -f /etc/nginx/sites-enabled/fleet-tailnet.conf ] && cp -a /etc/nginx/sites-enabled/fleet-tailnet.conf "$R/nginx/"
# What another machine needs beside the records: the boxes' host keys (the hub's ssh asks for a known host) and the
# bench's apps with their commits. To take this one's place, its own IIAB settings and web server files too.
echo "=== the hub's own settings (reference/)"
[ ! -f /root/.ssh/known_hosts ] || cp -a /root/.ssh/known_hosts "$R/reference/"
ADDR=$(tailscale ip -4 2>/dev/null | head -1 || true)       # and this hub's own, which the next one asks whether it is quiet
[ -z "$ADDR" ] || for k in /etc/ssh/ssh_host_*_key.pub; do [ ! -f "$k" ] || echo "$ADDR $(cut -d' ' -f1,2 "$k")"; done >> "$R/reference/known_hosts"
[ ! -f /etc/iiab/local_vars.yml ] || cp -a /etc/iiab/local_vars.yml "$S/reference/"
cp -a /etc/nginx/sites-enabled/. "$S/reference/nginx/" 2>/dev/null || true
for a in "$B"/apps/*/; do
  g() { sudo -u frappe git -C "$a" "$@" 2>/dev/null; }
  echo "$(basename "$a") $( (g remote get-url upstream || g remote get-url origin || echo -) | sed 's#//[^/@]*@#//#') $(g symbolic-ref -q --short HEAD || echo -) $(g rev-parse HEAD || echo -)"
done > "$R/reference/apps.txt"
if [ "${WITH_KUMA:-0}" = 1 ] && [ -d /library/uptime-kuma ]; then
  echo "=== uptime kuma data"; systemctl stop uptime-kuma; cp -a /library/uptime-kuma "$S/kuma/"; systemctl start uptime-kuma
fi
FROM="control-plane export from $(hostname -f 2>/dev/null || hostname) at $STAMP"
cat > "$R/MANIFEST.txt" <<M
$FROM, the records (the rest is control-plane-rest-$STAMP.tar.gpg)
site: $SITE  app commit: $(cat "$R/app/fleet_ops.commit" 2>/dev/null)
reference/: the boxes' host keys, and the bench's apps (name, address, branch, commit)
import with: import-control-plane.sh control-plane-records-$STAMP.tar.gpg
M
cat > "$S/MANIFEST.txt" <<M
$FROM, the rest (the records are control-plane-records-$STAMP.tar.gpg)
etc/iiab/: the lease signing key, the day codes and the backup passphrases, restored by import-control-plane.sh --lease-secrets, with var/lib/fleet/assistant (the assistants' keys)
erp/<site>/: the hub's other sites ($ERP_SITES) database + files + site_config, restored by import-control-plane.sh --own-sites on a bench that carries their apps
snipeit/: Snipe-IT database dump + files.tar (.env, storage/app, public/uploads), when installed; restore = import the dump, untar over the install; workdir.tar = the folder named by SNIPEIT_WORKDIR, when set; restore = untar beside its parent into /root
reference/: the hub's local_vars.yml and web server files
M
# The records go to a machine that signs nothing, so a copy of the signing key left in a folder of theirs stops the export.
copy=""; [ ! -s /etc/iiab/fleet-lease.key ] || copy=$(grep -rlFf <(grep -v -e '^-' -e '^$' /etc/iiab/fleet-lease.key) "$R" || true)
[ -z "$copy" ] || { echo "EXPORT-FAILED: a copy of the lease signing key lies among the records, in ${copy//"$R"/}: take it away; the earlier exports are untouched"; exit 1; }
# Written beside their final names and read back to their end before they take them: the mailer, a hub that stands by
# and the retention below only ever see whole files. The rest is named first, so the records never stand without it.
for part in rest records; do
  f=$OUT/control-plane-$part-$STAMP.tar.gpg.part
  ( umask 077; tar -C "$T/$part" -cf - . | gpg --batch --yes --quiet --symmetric --cipher-algo AES256 --passphrase-file "$PASS" > "$f" )
  gpg --batch --quiet --passphrase-file "$PASS" -d "$f" | tar -tf - | grep -x './MANIFEST.txt' >/dev/null \
    || { echo "EXPORT-FAILED: the $part do not read back; the earlier exports are untouched"; exit 1; }
  chmod 0600 "$f"
done
for part in rest records; do mv -f "$OUT/control-plane-$part-$STAMP.tar.gpg.part" "$OUT/control-plane-$part-$STAMP.tar.gpg"; done
# An export goes whole: both its files, or the one file (control-plane-export-) an older version of this script wrote.
# This one stays, whatever the clock said when the others were made.
find "$OUT" -maxdepth 1 -type f -printf '%f\n' | sed -nE 's/^control-plane-(export|records|rest)-([0-9]{8}-[0-9]{6})\.tar\.gpg$/\2/p' | sed "/^$STAMP\$/d" | sort -ru | tail -n +"${KEEP:-7}" \
  | while read -r old; do rm -f "$OUT/control-plane-"{export,records,rest}"-$old.tar.gpg"; done
echo "EXPORT-OK $OUT/control-plane-records-$STAMP.tar.gpg ($(du -h "$OUT/control-plane-records-$STAMP.tar.gpg" | cut -f1)) and control-plane-rest-$STAMP.tar.gpg ($(du -h "$OUT/control-plane-rest-$STAMP.tar.gpg" | cut -f1))"
