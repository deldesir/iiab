#!/bin/bash
# bench-rollback.sh — undo a bench-upgrade on this box, or go to a named release.
#
# An upgrade records where it started (bench-upgrade.sh, before it changes anything): the
# commit each app ran and the backup it took. This script puts a box back there: apps to those
# commits, requirements and assets rebuilt for them, the site's database and files restored
# from that backup. Everything the upgrade's migrate wrote goes with the database, which is the
# point: code and data return together. So does everything entered since that backup.
#
# The bench command, uv and Node.js the upgrade replaced go back with them, from the copies held
# beside the backup, and so do the Python packages, each to the release on the upgrade's list. Python
# does not: a newer patch release of the same line runs the old code, and the plan and the verdict say
# which one stays. A named release (MANIFEST) leaves them all alone.
#
# It is a tool for a person at the keyboard, and it is built to refuse. It decides from what the
# machine holds now, never from what an earlier run noted: whether the site has a database is
# whether that database holds tables. It never drops a database without first holding a dump of
# what is in it. It takes up nothing by itself: a second run after a run that stopped is a new
# run, asked every question again. When it refuses it changes nothing and lists the runs on
# record.
#
# It returns to the last run only: an earlier one is put back by a person, by hand. And it
# restores only a plan a person has read: the plan prints the record's stamp, and the run that
# carries it out must be given that stamp back.
#
#   DRY_RUN=1        print the plan and exit (ROLLBACK-PLAN-OK)
#   CONFIRM=stamp    carry out the plan with a restore: the stamp the plan printed
#   RESTORE=0        keep the current database and files (code-only rollback)
#   MANIFEST=file    go to a release manifest (app=commit) instead of the recorded commits:
#                    with the code alone (RESTORE=0), never with a restore
#   SAME_CODE_OK=1   put the backup back although no app changes commit
#   OLD_BACKUP_OK=1  put back a backup older than MAX_BACKUP_AGE_H hours (default 72)
#   SITE=...         another site on this bench (tests)
#   KEEP_RUNNING=1   tests only: do not stop/start services and skip the asset build
#   LAST_ENV, BENCH, BENCH_USER, HOLD, LOG, LOCK, OPEN   tests only: the record, another bench, its owner, the held backups, the log, the lock, the open upgrade
#
# An upgrade that fails, or is cut off, goes back by itself (bench-upgrade.sh). This is for an upgrade that ended well.
#
# One site only: on a bench that carries several sites the upgrade migrated all of them and
# this returns one. It refuses there with a restore.
# The run ends with ROLLBACK-OK or ROLLBACK-FAILED: <reason> as its verdict line.
set -uo pipefail
{     # to the last line: bash reads all of it before it runs any, and a newer copy of this file cannot change a run that is under way
B=${BENCH:-/home/frappe/frappe-bench}; U=${BENCH_USER:-frappe}
SITE=${SITE:-site.local}
LAST_ENV=${LAST_ENV:-/root/bench-upgrade.last.env}
HOLD=${HOLD:-/var/backups/bench-upgrade}
MANIFEST=${MANIFEST:-}; RESTORE=${RESTORE:-1}; DRY_RUN=${DRY_RUN:-0}; KEEP_RUNNING=${KEEP_RUNNING:-0}; ALLOW_DISCARD=${ALLOW_DISCARD:-}
MAX_BACKUP_AGE_H=${MAX_BACKUP_AGE_H:-72}; CONFIRM=${CONFIRM:-}; LOCK=${LOCK:-/run/lock/bench-release.lock}
OPEN=${OPEN:-/root/bench-upgrade.open}       # an upgrade that is under way, or that did not finish (bench-upgrade.sh)
LOG=${LOG:-/root/bench-rollback-$(date +%F).log}
[ "$DRY_RUN" = 1 ] || exec >>"$LOG" 2>&1
[[ "$MAX_BACKUP_AGE_H" =~ ^[0-9]+$ ]] || { echo "ROLLBACK-FAILED: MAX_BACKUP_AGE_H must be a whole number of hours (it is: $MAX_BACKUP_AGE_H). Nothing was touched"; exit 1; }

asf()  { sudo -u "$U" -H bash -lc "cd $B && $*"; }
val()  { asf "$@" 2>/dev/null | awk 'NF{l=$0} END{print l}'; }
step() { printf '\n=== %s %s\n' "$(date +%T)" "$*"; }
now()  { date +%Y%m%dT%H%M%S; }
STOPPED=0
start_services() { systemctl start frappe-bench-redis.target frappe-bench-web.target frappe-bench-workers.target frappe-bench.target; }
# A release refuses to build over the bundles of a newer one (a page's name is taken, under a folder
# it doesn't know), so the build starts from none. Those there now stay aside until it has ended.
# assets.json goes aside first and comes back last: while it is there, what is aside is whole.
ASIDE=0
bundles_aside() {
  local p
  ASIDE=1
  [ -e "$B/sites/assets/assets.json.before" ] || rm -rf -- "$B"/sites/assets/*/dist.before "$B"/sites/assets/assets-rtl.json.before
  for p in "$B"/sites/assets/assets.json "$B"/sites/assets/assets-rtl.json "$B"/sites/assets/*/dist; do
    [ -e "$p" ] || continue
    if [ -e "$p.before" ]; then rm -rf -- "$p"; else mv "$p" "$p.before" || return 1; fi     # a rollback cut short left the whole ones aside, and a piece here
  done
}
bundles_back() {
  local p
  ASIDE=0
  for p in "$B"/sites/assets/*/dist.before "$B"/sites/assets/assets-rtl.json.before "$B"/sites/assets/assets.json.before; do
    [ -e "$p" ] && rm -rf -- "${p%.before}" && mv "$p" "${p%.before}"
  done
}
fail() {
  trap '' TERM INT HUP        # this puts things right: nothing cuts it short
  echo "ROLLBACK-FAILED: $*"
  [ "$ASIDE" = 0 ] || bundles_back
  [ "$STOPPED" = 1 ] && { STOPPED=0; echo "restarting services after failure"; start_services; }
  exit 1
}
# The asset build can peak at several GB. On a box with little free memory and no swap,
# add temporary swap for the build (as the erpnext role does) rather than risk the OOM killer.
SWAPFILE=${SWAPFILE:-/var/tmp/.bench_upgrade_swap}; MEMINFO=${MEMINFO:-/proc/meminfo}   # tests only: other files
SWAP_ADDED=0
add_swap() {
  local avail swap
  avail=$(awk '/MemAvailable/{print int($2/1024)}' "$MEMINFO"); swap=$(awk '/SwapTotal/{print int($2/1024)}' "$MEMINFO")
  [ "$avail" -lt 5000 ] && [ "$swap" -lt 1024 ] || return 0
  echo "only ${avail} MB available and ${swap} MB swap: adding 4G of temporary swap for the build"; SWAP_ADDED=1
  fallocate -l 4G "$SWAPFILE" && chmod 600 "$SWAPFILE" && mkswap -q "$SWAPFILE" && swapon "$SWAPFILE" || echo "could not add swap; continuing without"
}
drop_swap() { [ "$SWAP_ADDED" = 1 ] && [ -f "$SWAPFILE" ] && { swapoff "$SWAPFILE" 2>/dev/null; rm -f "$SWAPFILE"; }; return 0; }
trap 'trap "" TERM INT HUP; drop_swap' EXIT
# systemd stops the whole unit when the kernel kills one of its processes for want of memory: a
# run that is ended from outside fails like any other, and does not leave the services stopped.
trap 'fail "the run was ended from outside (its unit was stopped, or memory ran out)"' TERM INT HUP
number()  { grep -oE '[0-9]+(\.[0-9]+)+' | head -n 1; }      # the version in what a program says of itself
bench_version() { val "bench --version" | number; }
uv_version()    { val "uv --version" | number; }
python_version() { val "env/bin/python -V" | number; }
put_tools_back() {   # archive folder: the uv and bench it holds, back in place of the ones there now
  local from t
  rm -rf -- "$2"/.back.??????
  from=$(mktemp -d "$2/.back.XXXXXX") && tar -xzf "$1" -C "$from" || { [ -z "$from" ] || rm -rf -- "$from"; return 1; }
  for t in uv frappe-bench; do rm -rf -- "${2:?}/$t" && mv "$from/$t" "$2/$t" || return 1; done
  rmdir "$from"
}
# Node.js is a package of NodeSource's. needrestart stays out: it would restart the services.
node_version() { dpkg-query -W -f '${Version}' nodejs 2>/dev/null; }
put_node() {   # .deb seconds: that release in place of the one there now, also after an apt that was cut short; so long it waits for a busy one
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
  apt-get -q -o DPkg::Lock::Timeout="$2" install -y --allow-downgrades "$1" || { dpkg --configure -a; dpkg -i "$1"; }
}
site_conf() { python3 -c "import json,sys; print(json.load(open('$B/sites/$SITE/site_config.json')).get(sys.argv[1], ''))" "$1"; }
key=""
decrypt() {   # Frappe encrypts backups with gpg symmetric + the site's key; names carry -enc.
  # The key is read before the first call: this runs inside pipelines, where a refusal would be lost.
  if [[ "$1" == *-enc.* ]]; then gpg --batch --yes --quiet --passphrase-fd 3 --pinentry-mode loopback -d "$1" 3<<<"$key"
  else cat "$1"; fi
}
tables() {    # how many tables the site's database holds now: the fact every decision about it rests on ("" when the server does not answer)
  mysql -N -e "select count(*) from information_schema.tables where table_schema='$dbname'" 2>/dev/null | awk 'NF{l=$1} END{print l}'
}
runs() {      # the runs on record, newest first: what a person chooses from when this refuses
  local recs=("$HOLD"/*/record.env) i r
  [ -e "${recs[0]}" ] || { echo "  (none under $HOLD)"; return 0; }
  for ((i = ${#recs[@]} - 1; i >= 0; i--)); do
    r=${recs[i]}
    echo "  $(sed -n 's/^STAMP=//p' "$r"): to release $(sed -n 's/^RELEASE=//p' "$r" | tail -n 1), $(case "$(sed -n 's/^DONE=//p' "$r" | tail -n 1)" in 1) echo finished;; rolled-back) echo "rolled back";; *) echo "did not finish";; esac)$(grep -q '^STARTED_AFTER=' "$r" && echo ", began on a mixed state"); record $r"
  done
}
refuse() { echo "ROLLBACK-FAILED: $*. Nothing was touched"; echo "runs on record (this returns to the newest only; an earlier one is put back by a person, by hand):"; runs; exit 1; }

under_way() { [ -e "$OPEN" ] || [ -e "${OPEN%.open}.trying" ]; }
! under_way || refuse "an upgrade is open here ($OPEN): it is under way, or it did not finish and goes back by itself (systemctl start bench-upgrade-return)"
APPS=$(tr "\n" " " < "$B/sites/apps.txt" 2>/dev/null); [ -n "$APPS" ] || APPS="frappe erpnext"
declare -A TARGET
DB_BACKUP=""; FILES_BACKUP=""; PRIVATE_BACKUP=""; PREV_HEADS=""; RELEASE=""; ROLLED_BACK=""; STARTED_AFTER=""; STAMP=""
PREV_PYTHON=""; PREV_UV=""; PREV_BENCH=""; TOOLS_HELD=""; TOOLS_IN=""      # a record of before these were kept has none
PREV_NODE=""; NODE_HELD=""; PACKAGES_HELD=""
dbname=""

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

REC_FILE=$(readlink -f "$LAST_ENV" 2>/dev/null || echo "$LAST_ENV")      # the record itself: the last upgrade's is a link to the one kept beside its backup
dbname=$(site_conf db_name 2>/dev/null)
if [ "$RESTORE" = 1 ]; then
  [ -n "$dbname" ] || refuse "the site's database name could not be read from $B/sites/$SITE/site_config.json"
  # Which data belongs under another release's code is not something this can know.
  [ -z "$MANIFEST" ] || refuse "a named release is gone to with the code alone: RESTORE=0 (fleet rollback --release … --no-restore)"
  # The last run only. Returning to an earlier one leaves the later records standing, and the next plain rollback would then go to one of them.
  recs=("$HOLD"/*/record.env)
  if [ -e "${recs[0]}" ]; then
    [ "$REC_FILE" -ef "${recs[-1]}" ] || refuse "this returns to the last run only, and $REC_FILE is not the newest record under $HOLD. An earlier run is put back by a person, by hand (scripts/FLEET.md)"
  fi
  # A record whose backup has been put back is spent: a second time would take away what was entered since.
  [ -z "$ROLLED_BACK" ] || refuse "the upgrade recorded in $LAST_ENV was already rolled back ($ROLLED_BACK) and its backup put back; a second time would take away what was entered since. RESTORE=0 moves code only"
  # A run that began while a rollback was unfinished started from old code over a migrated database: no place to return to.
  [ -z "$STARTED_AFTER" ] || refuse "the upgrade recorded in $LAST_ENV began on a mixed state ($STARTED_AFTER): the commits and the backup it recorded may not belong together. Choose an earlier run, or RESTORE=0 for the code alone"
  others=$(for d in "$B"/sites/*/; do s=$(basename "$d"); [ -f "$d/site_config.json" ] && [ "$s" != "$SITE" ] && printf '%s ' "$s"; done)
  [ -z "$others" ] || refuse "this bench also carries ${others% }: the upgrade migrated every site and this would put back only $SITE's database, leaving the others on a migrated database under the old code. RESTORE=0 moves code only"
fi

step "plan ($(hostname -f 2>/dev/null || hostname), site $SITE)"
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
if [ -n "$MANIFEST" ]; then
  PREV_PYTHON=""; TOOLS_HELD=""; NODE_HELD=""; PACKAGES_HELD=""
fi
uv=$(uv_version); bench=$(bench_version); py=$(python_version); stays=""
[ -z "$PREV_PYTHON" ] || [ "$py" = "$PREV_PYTHON" ] || stays="Python stays at $py, it was $PREV_PYTHON before the upgrade"
if [ -n "$TOOLS_HELD" ] && [ -s "$TOOLS_HELD" ] && [ -d "$TOOLS_IN" ]; then
  echo "uv ${uv:-(it does not run)} -> ${PREV_UV:-?} and bench ${bench:-(it does not run)} -> ${PREV_BENCH:-?}, from the copy the upgrade held"
elif [ -n "$TOOLS_HELD" ]; then
  stays="${stays:+$stays; }uv stays at ${uv:-?} and bench at ${bench:-?}: the copy the upgrade held is gone ($TOOLS_HELD)"; TOOLS_HELD=""
fi
node=$(node_version)
if [ -n "$NODE_HELD" ] && [ "$node" != "$PREV_NODE" ]; then
  if [ -s "$NODE_HELD" ]; then echo "Node.js $node -> $PREV_NODE, from the package the upgrade held"
  else stays="${stays:+$stays; }Node.js stays at $node: the package the upgrade held is gone ($NODE_HELD)"; NODE_HELD=""; fi
else NODE_HELD=""; fi
if [ -n "$PACKAGES_HELD" ]; then
  if [ -s "$PACKAGES_HELD" ]; then echo "Python packages: each goes back to its release before the upgrade ($(wc -l < "$PACKAGES_HELD") on the list)"
  else stays="${stays:+$stays; }the Python packages stay where the old apps accept them: the list the upgrade held is gone ($PACKAGES_HELD)"; PACKAGES_HELD=""; fi
fi
[ -z "$stays" ] || echo "$stays"
have=""
if [ "$RESTORE" = 1 ]; then
  for f in "$DB_BACKUP" ${FILES_BACKUP:+"$FILES_BACKUP"} ${PRIVATE_BACKUP:+"$PRIVATE_BACKUP"}; do [ -s "$f" ] || refuse "backup file missing: $f"; done
  taken=$(stat -c %Y "$DB_BACKUP"); age_h=$(( ($(date +%s) - taken) / 3600 ))
  echo "restore: $(basename "$DB_BACKUP")${FILES_BACKUP:+ + $(basename "$FILES_BACKUP")}${PRIVATE_BACKUP:+ + $(basename "$PRIVATE_BACKUP")}"
  echo "         taken $(date -d "@$taken" '+%F %H:%M'), $age_h h ago: what was entered since then goes with it"
  have=$(tables)
  case "$have" in
    0)  echo "the site's database holds no tables now: there is nothing in it to lose or to back up";;
    "") refuse "the database server did not say what the site's database holds, so this cannot know what it would replace";;
    *)  echo "the site's database holds $have tables now: it is dumped and held before it is replaced";;
  esac
else
  echo "restore: none (code only)"
fi
[ -n "$RELEASE" ] && echo "release: $RELEASE"
[ -n "$UNDONE" ] && echo "undoes the upgrade to release $UNDONE"
if [ "$RESTORE" = 1 ]; then
  # Every app already at its target while the database is to go back: the code would stay and
  # the data would lose everything since the backup, under a ROLLBACK-OK. A person decides.
  # This is also what a second run meets after a first one moved the code and stopped: it is
  # not taken up silently, because this cannot know how long ago that was or what was sold since.
  moves=0
  for a in $APPS; do [ -n "${TARGET[$a]:-}" ] && [ "$(val "git -C apps/$a rev-parse HEAD")" != "${TARGET[$a]}" ] && moves=$((moves + 1)); done
  if [ "$moves" = 0 ] && [ "${SAME_CODE_OK:-0}" != 1 ]; then
    refuse "no app would change commit, so this would only put the database back to $(basename "$DB_BACKUP"), taken $age_h h ago. SAME_CODE_OK=1 (fleet rollback --same-code) does that"
  fi
  # A backup of several days puts several days of sales away. That is never the silent default.
  if [ "$have" != 0 ] && [ "$age_h" -gt "$MAX_BACKUP_AGE_H" ] && [ "${OLD_BACKUP_OK:-0}" != 1 ]; then
    refuse "the backup to put back is $age_h h old (the limit is $MAX_BACKUP_AGE_H): everything entered in that time would go. OLD_BACKUP_OK=1 (fleet rollback --old-backup) accepts that loss; RESTORE=0 (--no-restore) moves code only"
  fi
  # Read the backup to its end now, while the site still runs on its own database: a dump
  # that is cut short or does not decrypt must stop the rollback here, not after the drop.
  for f in "$DB_BACKUP" "$FILES_BACKUP" "$PRIVATE_BACKUP"; do
    [[ "$f" == *-enc.* ]] || continue
    key=$(site_conf backup_encryption_key)
    [ -n "$key" ] || refuse "encrypted backup but no backup_encryption_key in site_config"
    break
  done
  decrypt "$DB_BACKUP" | gzip -t || refuse "the database backup does not read to its end: $DB_BACKUP"
  for f in ${FILES_BACKUP:+"$FILES_BACKUP"} ${PRIVATE_BACKUP:+"$PRIVATE_BACKUP"}; do
    decrypt "$f" | tar -tf - >/dev/null || refuse "the files backup does not read to its end: $f"
    # A plain archive cut exactly between two files still lists cleanly. It is whole only when
    # it ends with tar's blocks of zeros (gpg notices a cut by itself).
    [[ "$f" == *-enc.* ]] || [ "$(tail -c 1024 "$f" | tr -d '\0' | wc -c)" = 0 ] || refuse "the files backup stops before its end marker: $f"
  done
  echo "backup read to its end: ok"
fi
[ "$RESTORE" != 1 ] || echo "to carry this plan out, give its stamp back: CONFIRM=$STAMP (fleet rollback … --confirm $STAMP)"
[ "$DRY_RUN" = 1 ] && { echo "ROLLBACK-PLAN-OK"; exit 0; }
# A restore is carried out only for someone who has read this plan: they give back the stamp it printed.
[ "$RESTORE" != 1 ] || { [ -n "$STAMP" ] && [ "$CONFIRM" = "$STAMP" ]; } || refuse "the plan above was not confirmed (CONFIRM=$STAMP carries it out)"
# One run at a time on a bench: an upgrade and a rollback together leave one's code over the other's database.
exec 9>"$LOCK" || refuse "the lock $LOCK cannot be opened"
flock -n 9 || refuse "another upgrade or rollback is running on this bench"
! under_way || refuse "an upgrade was opened here since this plan was read ($OPEN)"

# An upgrade cut short while it changed uv and bench can leave a bench that does not run, and the
# safety backup below needs one: then the ones it held go back first, while the site runs on.
if [ -n "$TOOLS_HELD" ] && [ -z "$bench" ]; then
  step "uv and bench command back (the site runs on)"
  put_tools_back "$TOOLS_HELD" "$TOOLS_IN" && [ -n "$(bench_version)" ] || fail "the bench command does not run, and the one the upgrade held could not be put back from $TOOLS_HELD. The code and the data are as they were, and nothing was stopped"
  echo "uv $(uv_version), bench $(bench_version)"; TOOLS_HELD=""
fi

if [ "$KEEP_RUNNING" != 1 ]; then
  step "stop web + workers (redis stays up)"
  STOPPED=1     # said first: a run ended during the stop starts them again
  systemctl stop frappe-bench-web.target frappe-bench-workers.target
  systemctl stop frappe-bench-frappe-web.service frappe-bench-node-socketio.service 'frappe-bench-frappe-*-worker@*.service' 2>/dev/null
fi

# What is in the database now is held before anything is replaced. Always: no note from an
# earlier run can say there is nothing worth keeping. Only a database with no tables is skipped.
# It is taken after the stop, so nothing is entered between the dump and the drop, and it is
# this run's own dump: the files the backup wrote now, not the newest by date in the folder.
hold=$HOLD/$(now)-before-rollback
if [ "$RESTORE" = 1 ] && [ "$have" = 0 ]; then
  step "safety backup: none (the site's database holds no tables)"
else
  step "safety backup of the current state"
  install -d -m 0700 "$HOLD" "$hold" || fail "cannot create $hold to hold the safety backup. Nothing was changed"
  bk=$B/sites/$SITE/private/backups
  declare -A was=()
  for f in "$bk"/*; do was["$f"]=1; done
  if asf "bench --site $SITE backup --with-files" | grep -E '\.sql|\.tar' | sed 's/^/  /'; then
    for f in "$bk"/*-database*.sql.gz "$bk"/*-files*.tar; do
      [ -e "$f" ] && [ -z "${was[$f]:-}" ] || continue
      ln "$f" "$hold/" 2>/dev/null || cp -a "$f" "$hold/" || fail "cannot hold $f. Nothing was changed"
    done
  elif [ "$RESTORE" = 1 ]; then
    # The site cannot back itself up (a database half put back, say). The server still can,
    # and the files are copied as they are.
    echo "  the site's own backup failed: dumping the database and copying the files as they are"
    mysqldump --single-transaction "$dbname" | gzip > "$hold/$(now)-as-found-database.sql.gz" || fail "the database could not be dumped as it is. Nothing was changed"
    asis=()
    for kind in public private; do [ -d "$B/sites/$SITE/$kind/files" ] && asis+=("./$SITE/$kind/files"); done
    [ ${#asis[@]} -eq 0 ] || tar -cf "$hold/$(now)-as-found-files.tar" -C "$B/sites" "${asis[@]}" || fail "the files could not be copied as they are. Nothing was changed"
  else
    fail "safety backup"
  fi
  if [ "$RESTORE" = 1 ]; then     # what is about to be replaced must be there, and readable, where it is held
    held=("$hold"/*-database*.sql.gz)
    [ -e "${held[0]}" ] || fail "the safety backup wrote no database dump of its own. Nothing was changed"
    for f in "${held[@]}"; do
      if [[ "$f" == *-enc.* ]]; then [ -n "$key" ] || key=$(site_conf backup_encryption_key); fi
      decrypt "$f" | gzip -t || fail "the safety backup does not read to its end ($f). Nothing was changed"
    done
  fi
  echo "  held in $hold"
fi

# A fact for the next upgrade to read: a rollback began here. With a restore it is closed below
# when the backup is back, and an upgrade that finds it open does not start. With the code
# alone it is said at once: from here the old code may stand over the migrated database.
if [ "$RESTORE" = 1 ]; then echo "ROLLBACK_STARTED=$(now)" >> "$REC_FILE" || fail "cannot write to $REC_FILE. Nothing was changed"
elif [ -w "$REC_FILE" ]; then echo "CODE_ONLY_ROLLBACK=$(now)" >> "$REC_FILE"; fi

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
  if [ -n "$TOOLS_HELD" ]; then
    # not a reason to stop half way: the code and the data matter more, and the newer ones served until now
    step "uv and bench command back"
    if put_tools_back "$TOOLS_HELD" "$TOOLS_IN"; then echo "uv $(uv_version), bench $(bench_version)"
    else stays="${stays:+$stays; }uv and bench could not be put back from $TOOLS_HELD"; echo "they could not be put back: $(uv_version), $(bench_version)"; fi
  fi
  if [ -n "$NODE_HELD" ]; then
    step "Node.js back"
    put_node "$NODE_HELD" 60
    if [ "$(node_version)" = "$PREV_NODE" ]; then echo "Node.js $PREV_NODE"; else stays="${stays:+$stays; }Node.js could not be put back from $NODE_HELD"; echo "it could not be put back: $(node_version)"; fi
  fi
  step "python + node requirements"
  asf "CYPRESS_INSTALL_BINARY=0 bench setup requirements" || fail "setup requirements"   # Cypress is a test browser, some 230 MB a release
  # an older bench command lifts what each app asks for to its newest release, the pins of Frappe included
  asf "uv pip install --quiet -e apps/frappe --python env/bin/python" || fail "the packages Frappe asks for"
  if [ -n "$PACKAGES_HELD" ]; then     # from what this machine downloaded for them once, else from the network. The newer ones fit the old apps too, so it's no reason to stop
    asf "UV_OFFLINE=1 uv pip install --quiet --no-deps -r - --python env/bin/python" < "$PACKAGES_HELD" || asf "uv pip install --quiet --no-deps -r - --python env/bin/python" < "$PACKAGES_HELD" \
      || { stays="${stays:+$stays; }some Python packages stay at a newer release, as the ones before could not be fetched"; echo "the packages of before could not be fetched"; }
  fi
  step "build assets"
  add_swap
  bundles_aside || fail "the bundles there now could not be put aside"
  asf "bench build" || fail "build"
  ASIDE=0; rm -f -- "$B"/sites/assets/assets.json.before; rm -rf -- "$B"/sites/assets/*/dist.before "$B"/sites/assets/assets-rtl.json.before
  drop_swap
fi

if [ "$RESTORE" = 1 ]; then
  db=$(site_conf db_name); dbuser=$(site_conf db_user); [ -n "$dbuser" ] || dbuser=$db
  step "restore database $db from $(basename "$DB_BACKUP")"
  mysql -e "DROP DATABASE IF EXISTS \`$db\`; CREATE DATABASE \`$db\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci; GRANT ALL ON \`$db\`.* TO '$dbuser'@'localhost'; FLUSH PRIVILEGES;" || fail "recreate database"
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
  # The backup is back: the record is spent from this moment, whatever the steps below do. The
  # next upgrade starts a fresh record, and a second restore from this one is refused.
  { sed -i 's/^DONE=.*/DONE=rolled-back/' "$REC_FILE" && echo "ROLLED_BACK=$(now)" >> "$REC_FILE" && grep -q '^ROLLED_BACK=' "$REC_FILE"; } \
    || fail "the backup is back, but the record $REC_FILE could not be closed: do NOT run this rollback again; the services are being started, and the record is closed by adding a line ROLLED_BACK=$(now) to it"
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
[ "${code:-}" = 200 ] || fail "web did not answer ping within 400s (the code and the backup are back; this is the web service to look at, not a rollback to run again)"
trap '' TERM INT HUP
echo "ROLLBACK-OK${RELEASE:+ release $RELEASE}${UNDONE:+ (the upgrade to release $UNDONE is undone)}${stays:+. $stays}"
exit 0
}
