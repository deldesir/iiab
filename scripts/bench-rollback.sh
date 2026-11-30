#!/bin/bash
# bench-rollback.sh — undo the last bench-upgrade on this box, or go to a named release.
#
# Default: read /root/bench-upgrade.last.env (written by bench-upgrade.sh before it changes
# anything): the app commits that ran before the upgrade and the backup it took. Apps go
# back to those commits, requirements and assets are rebuilt for them, and the site's
# database and files are restored from that backup. Everything the upgrade's migrate wrote
# is gone with the database, which is the point: code and data return together. So is
# everything entered since that backup: the plan says how old it is, and past
# MAX_BACKUP_AGE_H hours the rollback waits for a person's word.
#
#   MANIFEST=file    go to a release manifest (app=commit) instead of the recorded commits;
#                    the database is still restored from the last pre-upgrade backup unless
#   RESTORE=0        keep the current database and files (code-only rollback)
#   DRY_RUN=1        print the plan and exit (ROLLBACK-PLAN-OK)
#   SAME_CODE_OK=1   put the backup back although no app changes commit
#   OLD_BACKUP_OK=1  put back a backup older than MAX_BACKUP_AGE_H hours (default 72)
#   SITE=...         another site on this bench (tests); LAST_ENV=... another state file
#   KEEP_RUNNING=1   tests only: do not stop/start services and skip the asset build
#   BENCH, BENCH_USER, HOLD, LOG   tests only: another bench, its owner, the held backups, the log
#
# A fresh backup of the current state is taken first and held beside the upgrade's, so a
# rollback is itself undoable. The record follows the run, and a rollback that stops half way is
# taken up again by running the same command. What that second run does depends on where the
# first one stopped:
#   before the database was dropped   the site still runs on its own database, so everything
#                                     that protects it applies again: the age of the backup,
#                                     a fresh safety backup. Only the "no commit moves" refusal
#                                     is waived, because the first run already moved the code.
#   after the drop, before the end    there is no database left to protect: it goes straight on.
#   after the database was put back   it is never put back a second time.
# A rollback that ended has spent its record: its backup is never put back again over the work
# done since.
# The run ends with ROLLBACK-OK or ROLLBACK-FAILED: <reason> as the last log line.
set -uo pipefail
B=${BENCH:-/home/frappe/frappe-bench}; U=${BENCH_USER:-frappe}
SITE=${SITE:-site.local}
LAST_ENV=${LAST_ENV:-/root/bench-upgrade.last.env}
HOLD=${HOLD:-/var/backups/bench-upgrade}
MANIFEST=${MANIFEST:-}; RESTORE=${RESTORE:-1}; DRY_RUN=${DRY_RUN:-0}; KEEP_RUNNING=${KEEP_RUNNING:-0}; ALLOW_DISCARD=${ALLOW_DISCARD:-}
MAX_BACKUP_AGE_H=${MAX_BACKUP_AGE_H:-72}
LOG=${LOG:-/root/bench-rollback-$(date +%F).log}
[ "$DRY_RUN" = 1 ] || exec >>"$LOG" 2>&1

asf()  { sudo -u "$U" -H bash -lc "cd $B && $*"; }
val()  { asf "$@" 2>/dev/null | awk 'NF{l=$0} END{print l}'; }
step() { printf '\n=== %s %s\n' "$(date +%T)" "$*"; }
now()  { date +%Y%m%dT%H%M%S; }
STOPPED=0
start_services() { systemctl start frappe-bench-redis.target frappe-bench-web.target frappe-bench-workers.target frappe-bench.target; }
fail() { echo "ROLLBACK-FAILED: $*"; [ "$STOPPED" = 1 ] && { echo "restarting services after failure"; start_services; }; exit 1; }
site_conf() { python3 -c "import json,sys; print(json.load(open('$B/sites/$SITE/site_config.json')).get(sys.argv[1], ''))" "$1"; }
key=""
decrypt() {   # Frappe encrypts backups with gpg symmetric + the site's key; names carry -enc.
  # The key is read before the first call: this runs inside pipelines, where a refusal would be lost.
  if [[ "$1" == *-enc.* ]]; then gpg --batch --yes --quiet --passphrase-fd 3 --pinentry-mode loopback -d "$1" 3<<<"$key"
  else cat "$1"; fi
}
mark() { [ -w "$LAST_ENV" ] && echo "$1" >> "$LAST_ENV"; }   # the record follows the run, so a second run knows where the first one stopped

APPS=$(tr "\n" " " < "$B/sites/apps.txt" 2>/dev/null); [ -n "$APPS" ] || APPS="frappe erpnext"
declare -A TARGET
DB_BACKUP=""; FILES_BACKUP=""; PRIVATE_BACKUP=""; PREV_HEADS=""; RELEASE=""; EARLIER_STAMP=""
ROLLBACK_STARTED=""; ROLLBACK_TARGETS=""; ROLLBACK_DROPPED=""; ROLLBACK_RESTORED=""; ROLLED_BACK=""

if [ -n "$MANIFEST" ]; then
  [ -r "$MANIFEST" ] || fail "manifest $MANIFEST unreadable"
  # shellcheck source=/dev/null
  if [ "$RESTORE" = 1 ] && [ -r "$LAST_ENV" ]; then . "$LAST_ENV"; fi
  UNDONE=""; RELEASE=$(awk -F= '$1=="release"{print $2}' "$MANIFEST")   # after the record: its RELEASE names the upgrade it belongs to, not this target
  for a in $APPS; do pin=$(awk -F= -v a="$a" '$1==a{print $2}' "$MANIFEST"); [ -n "$pin" ] && TARGET[$a]=$pin; done
else
  [ -r "$LAST_ENV" ] || fail "no $LAST_ENV on this box (no upgrade recorded here) and no MANIFEST"
  # shellcheck source=/dev/null
  . "$LAST_ENV"
  UNDONE=$RELEASE; RELEASE=""                                           # the record's release is the one being undone
  for kv in $PREV_HEADS; do TARGET[${kv%%=*}]=${kv#*=}; done
fi
[ ${#TARGET[@]} -gt 0 ] || fail "nothing to roll back to"
[ "$RESTORE" = 1 ] && [ -z "$DB_BACKUP" ] && fail "no database backup recorded; use RESTORE=0 for a code-only rollback"

# Where an earlier rollback from this record stands. RESUME: one began, toward these same
# commits. GONE: it dropped the database and did not put it back, so no database is left to
# protect (and none to back up).
sig="restore=$RESTORE $(for a in $APPS; do printf '%s=%s ' "$a" "${TARGET[$a]:-}"; done)"
RESUME=0; GONE=0; NT="Nothing was touched"
if [ "$RESTORE" = 1 ]; then
  [ -z "$ROLLED_BACK" ] || fail "the upgrade recorded in $LAST_ENV was already rolled back ($ROLLED_BACK) and its backup put back; a second time would take away what was entered since. $NT. RESTORE=0 moves code only"
  if [ -n "$ROLLBACK_STARTED" ]; then
    [ "$sig" = "$ROLLBACK_TARGETS" ] || fail "a rollback begun $ROLLBACK_STARTED toward other commits did not finish here; run it again the way it was started. $NT"
    RESUME=1; NT="This run changed nothing more"
    [ -n "$ROLLBACK_DROPPED" ] && [ -z "$ROLLBACK_RESTORED" ] && GONE=1
  fi
fi

step "plan ($(hostname -f 2>/dev/null || hostname), site $SITE)"
if [ "$RESUME" = 1 ]; then
  echo "a rollback begun $ROLLBACK_STARTED did not finish here: this run takes it up again"
  if [ -n "$ROLLBACK_RESTORED" ]; then echo "  it had put the database back ($ROLLBACK_RESTORED): that is not done twice"
  elif [ "$GONE" = 1 ]; then echo "  it had dropped the database ($ROLLBACK_DROPPED) and not put it back: the site has none now"
  else echo "  it stopped before the database was touched: the site still runs on its own, which is backed up again first"; fi
fi
for a in $APPS; do
  cur=$(val "git -C apps/$a rev-parse HEAD")
  if [ -n "${TARGET[$a]:-}" ]; then
    [[ "${TARGET[$a]}" =~ ^[0-9a-f]{40}$ ]] || fail "$a: malformed target commit ${TARGET[$a]}"
    asf "git -C apps/$a cat-file -e ${TARGET[$a]}^{commit}" || fail "$a: commit ${TARGET[$a]:0:10} is not in this clone"
    printf '%-9s %s -> %s%s\n' "$a" "${cur:0:10}" "${TARGET[$a]:0:10}" "$([ "$cur" = "${TARGET[$a]}" ] && echo ' (unchanged)')"
  else
    printf '%-9s %s (not in the target; kept)\n' "$a" "${cur:0:10}"
  fi
done
age_h=0
if [ "$RESTORE" = 1 ] && [ -n "$ROLLBACK_RESTORED" ]; then
  echo "restore: done by the first attempt ($ROLLBACK_RESTORED); not repeated"
elif [ "$RESTORE" = 1 ]; then
  for f in "$DB_BACKUP" ${FILES_BACKUP:+"$FILES_BACKUP"} ${PRIVATE_BACKUP:+"$PRIVATE_BACKUP"}; do [ -s "$f" ] || fail "backup file missing: $f. $NT"; done
  taken=$(stat -c %Y "$DB_BACKUP"); age_h=$(( ($(date +%s) - taken) / 3600 ))
  echo "restore: $(basename "$DB_BACKUP")${FILES_BACKUP:+ + $(basename "$FILES_BACKUP")}${PRIVATE_BACKUP:+ + $(basename "$PRIVATE_BACKUP")}"
  echo "         taken $(date -d "@$taken" '+%F %H:%M'), $age_h h ago: what was entered since then goes with it"
else
  echo "restore: none (code only)"
fi
[ -n "$RELEASE" ] && echo "release: $RELEASE"
[ -n "$UNDONE" ] && echo "undoes the upgrade to release $UNDONE"
if [ "$RESTORE" = 1 ] && [ "$RESUME" = 0 ]; then
  # Every app already at its target while the database is to go back: the code would stay and
  # the data would lose everything since the backup, under a ROLLBACK-OK. A person decides.
  # (Waived when a rollback is taken up again: its first run is what moved the code.)
  moves=0
  for a in $APPS; do [ -n "${TARGET[$a]:-}" ] && [ "$(val "git -C apps/$a rev-parse HEAD")" != "${TARGET[$a]}" ] && moves=$((moves + 1)); done
  if [ "$moves" = 0 ] && [ "${SAME_CODE_OK:-0}" != 1 ]; then
    fail "no app would change commit, so this would only put the database back to $(basename "$DB_BACKUP"); the record names no earlier code.${EARLIER_STAMP:+ An upgrade begun $EARLIER_STAMP never finished here: its commits and backup are noted in $LAST_ENV.} $NT. SAME_CODE_OK=1 (fleet rollback --same-code) restores that data under the code that runs now"
  fi
fi
if [ "$RESTORE" = 1 ] && [ -z "$ROLLBACK_RESTORED" ] && [ "$GONE" = 0 ]; then
  # A backup of several days puts several days of sales away. That is never the silent default,
  # and it is asked again of a rollback taken up while the site still runs on its own database:
  # days may have passed since its first run.
  if [ "$age_h" -gt "$MAX_BACKUP_AGE_H" ] && [ "${OLD_BACKUP_OK:-0}" != 1 ]; then
    fail "the backup to put back is $age_h h old (the limit is $MAX_BACKUP_AGE_H): everything entered in that time would go. $NT. OLD_BACKUP_OK=1 (fleet rollback --old-backup) accepts that loss; RESTORE=0 (--no-restore) moves code only"
  fi
fi
if [ "$RESTORE" = 1 ] && [ -z "$ROLLBACK_RESTORED" ]; then
  # Read the backup to its end now, while the site still runs on its own database: a dump
  # that is cut short or does not decrypt must stop the rollback here, not after the drop.
  for f in "$DB_BACKUP" "$FILES_BACKUP" "$PRIVATE_BACKUP"; do
    [[ "$f" == *-enc.* ]] || continue
    key=$(site_conf backup_encryption_key)
    [ -n "$key" ] || fail "encrypted backup but no backup_encryption_key in site_config. $NT"
    break
  done
  decrypt "$DB_BACKUP" | gzip -t || fail "the database backup does not read to its end: $DB_BACKUP. $NT"
  for f in ${FILES_BACKUP:+"$FILES_BACKUP"} ${PRIVATE_BACKUP:+"$PRIVATE_BACKUP"}; do
    decrypt "$f" | tar -tf - >/dev/null || fail "the files backup does not read to its end: $f. $NT"
    # A plain archive cut exactly between two files still lists cleanly. It is whole only when
    # it ends with tar's blocks of zeros (gpg notices a cut by itself).
    [[ "$f" == *-enc.* ]] || [ "$(tail -c 1024 "$f" | tr -d '\0' | wc -c)" = 0 ] || fail "the files backup stops before its end marker: $f. $NT"
  done
  echo "backup read to its end: ok"
fi
[ "$DRY_RUN" = 1 ] && { echo "ROLLBACK-PLAN-OK"; exit 0; }

if [ "$GONE" = 1 ]; then
  step "safety backup: the first attempt's stands (the site has no database now)"
elif [ "$RESTORE" = 1 ] && [ -n "$ROLLBACK_RESTORED" ]; then
  step "safety backup: none (the database is not touched again)"
else
  step "safety backup of the current state"
  asf "bench --site $SITE backup --with-files" | grep -E '\.sql|\.tar' | sed 's/^/  /' || fail "safety backup"
  # Held beside the upgrade's backups: the site's own retention deletes its backups within a day.
  bk=$B/sites/$SITE/private/backups; hold=$HOLD/$(now)-before-rollback
  if install -d -m 0700 "$HOLD" "$hold" 2>/dev/null; then
    sdb=$(ls -t "$bk"/*-database*.sql.gz 2>/dev/null | head -1)
    mapfile -t stars < <(ls -t "$bk"/*-files*.tar 2>/dev/null | head -2)   # the public and the private archive of this set
    for f in "$sdb" "${stars[@]}"; do
      [ -n "$f" ] || continue
      ln "$f" "$hold/" 2>/dev/null || cp -a "$f" "$hold/" || echo "  could not hold $f"
    done
    echo "  held in $hold"
  else
    echo "  could not create $hold: this backup stays only in the site's own folder, which is emptied within a day"
  fi
  if [ "$RESTORE" = 1 ] && [ "$RESUME" = 0 ]; then
    mark "ROLLBACK_STARTED=$(now)" && mark "ROLLBACK_TARGETS=\"$sig\"" || fail "cannot note the start of the rollback in $LAST_ENV. $NT"
  fi
fi

if [ "$KEEP_RUNNING" != 1 ]; then
  step "stop web + workers (redis stays up)"
  systemctl stop frappe-bench-web.target frappe-bench-workers.target
  systemctl stop frappe-bench-frappe-web.service frappe-bench-node-socketio.service 'frappe-bench-frappe-*-worker@*.service' 2>/dev/null
  STOPPED=1
fi

step "apps back to the target commits"
for a in $APPS; do
  [ -n "${TARGET[$a]:-}" ] || continue
  branch=$(val "git -C apps/$a rev-parse --abbrev-ref HEAD"); [ -n "$branch" ] && [ "$branch" != HEAD ] || branch=develop
  # same policy as the upgrade: only disposable drift (generated types, lockfiles) may be discarded
  dirty=$(asf "git -C apps/$a status --porcelain --untracked-files=no" | grep -v -E "^[[:space:]]*\$|yarn\.lock\$|\.d\.ts\$|package-lock\.json\$${ALLOW_DISCARD:+|$ALLOW_DISCARD}" || true)
  [ -z "$dirty" ] || fail "$a has local changes that are not disposable:
$dirty"
  # reset the local branch to the commit; the remote branch stays ahead, so the next
  # upgrade is a fast-forward again
  asf "git -C apps/$a checkout -q -- . && git -C apps/$a checkout -q -B $branch ${TARGET[$a]}" || fail "$a: checkout"
  printf '%-9s -> %s\n' "$a" "$(val "git -C apps/$a log -1 --format='%h %cd' --date=short")"
done

if [ "$KEEP_RUNNING" != 1 ]; then
  step "python + node requirements"
  asf "bench setup requirements" || fail "setup requirements"
  step "build assets"
  asf "bench build" || fail "build"
fi

if [ "$RESTORE" = 1 ] && [ -n "$ROLLBACK_RESTORED" ]; then
  step "restore: done by the first attempt ($ROLLBACK_RESTORED); not repeated, so what was entered since stays"
elif [ "$RESTORE" = 1 ]; then
  db=$(site_conf db_name); dbuser=$(site_conf db_user); [ -n "$dbuser" ] || dbuser=$db
  step "restore database $db from $(basename "$DB_BACKUP")"
  [ -n "$ROLLBACK_DROPPED" ] || mark "ROLLBACK_DROPPED=$(now)" || fail "cannot note the drop in $LAST_ENV; the database was not touched"
  mysql -e "DROP DATABASE \`$db\`; CREATE DATABASE \`$db\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; GRANT ALL ON \`$db\`.* TO '$dbuser'@'localhost'; FLUSH PRIVILEGES;" || fail "recreate database"
  decrypt "$DB_BACKUP" | gunzip -c | mysql "$db" || fail "import database"
  for pair in "$FILES_BACKUP:public" "$PRIVATE_BACKUP:private"; do
    f=${pair%%:*}; kind=${pair##*:}; [ -n "$f" ] || continue
    step "restore $kind files from $(basename "$f")"
    rm -rf "$B/sites/$SITE/$kind/files.rollback" && mv "$B/sites/$SITE/$kind/files" "$B/sites/$SITE/$kind/files.rollback" 2>/dev/null
    mkdir -p "$B/sites/$SITE/$kind/files"
    if [[ "$f" == *-enc.* ]]; then decrypt "$f" | tar -xf - -C "$B/sites"; else tar -xf "$f" -C "$B/sites"; fi || fail "extract $kind files"
    rm -rf "$B/sites/$SITE/$kind/files.rollback"
  done
  chown -R "$U:$U" "$B/sites/$SITE"
  mark "ROLLBACK_RESTORED=$(now)"
fi

if [ "$KEEP_RUNNING" != 1 ]; then
  step "start services"
  start_services; STOPPED=0
fi
asf "bench --site $SITE clear-cache >/dev/null && bench --site $SITE clear-website-cache >/dev/null" || true

step "post-state"
for a in $APPS; do printf '%-9s %s\n' "$a" "$(val "git -C apps/$a log -1 --format='%h %cd' --date=short")"; done
step "wait for web"
for i in $(seq 1 40); do
  code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Host: $SITE" http://127.0.0.1:8000/api/method/ping || true)
  [ "$code" = 200 ] && { echo "ping 200 after ~$((i * 10))s"; break; }
  sleep 10
done
[ "${code:-}" = 200 ] || fail "web did not answer ping within 400s"
# The record is spent once its backup has gone back: the next upgrade starts a fresh one, and a
# second rollback from this one is refused.
if [ "$RESTORE" = 1 ]; then sed -i 's/^DONE=.*/DONE=rolled-back/' "$LAST_ENV"; mark "ROLLED_BACK=$(now)"; fi
echo "ROLLBACK-OK${RELEASE:+ release $RELEASE}${UNDONE:+ (the upgrade to release $UNDONE is undone)}"
