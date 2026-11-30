#!/bin/bash
# bench-upgrade.sh — bring a Frappe bench to the forks' develop heads.
# Run as root. Log: /root/bench-upgrade-<date>.log
#
#   scp scripts/bench-upgrade.sh root@<box>:/root/ && ssh root@<box> \
#     systemd-run --unit=bench-upgrade --collect --setenv=HOME=/root /bin/bash /root/bench-upgrade.sh
#
# A transient unit survives a dropped SSH session; it needs HOME set explicitly.
#   PREFLIGHT_ONLY=1   run every check that can refuse the upgrade, change nothing
#   ALLOW_DISCARD=ERE  paths whose local changes were verified by hand as disposable
#   FORK_OWNER=name    GitHub owner whose forks the bench tracks (default: deldesir);
#                      apps listed in APP_OWNER (payments, whatsapp -> frappe) follow their own upstream
#   APPS="a b c"       apps to handle (default: every app in sites/apps.txt)
#   MANIFEST=file      release manifest (app=commit lines, see scripts/FLEET.md): every app is
#                      pinned to exactly that commit instead of the fork's current develop head,
#                      so a whole fleet lands on one known release
# The run ends with UPGRADE-OK or UPGRADE-FAILED: <reason> as the last log line.
#
# Order: backup -> fetch (fail early, services still up) -> stop web+workers ->
# fast-forward apps -> requirements -> build -> migrate -> start -> verify.
# Redis stays up throughout (build/migrate need it). If anything fails after the
# services were stopped they are started again: a box serving slightly mixed code
# is better than a till that is down.
set -uo pipefail
B=${BENCH:-/home/frappe/frappe-bench}; U=${BENCH_USER:-frappe}   # tests only: another bench and its owner
SITE=site.local
# The rollback record and the folder that holds the backup it names (see the backup step).
REC=${REC:-/root/bench-upgrade.last.env}
HOLD=${HOLD:-/var/backups/bench-upgrade}
# A rerun this many hours after an upgrade that did not finish is still that upgrade's retry.
RETRY_WITHIN_H=${RETRY_WITHIN_H:-12}
# Apps: every app the bench has installed (sites/apps.txt), so a box carrying extra apps is
# covered and one without them is not blocked. APPS=... in the environment overrides.
APPS=${APPS:-$(tr "\n" " " < $B/sites/apps.txt 2>/dev/null)}
[ -n "$APPS" ] || APPS="frappe erpnext"
FORK_OWNER=${FORK_OWNER:-deldesir}
# Apps that are not forks track their upstream directly; name the GitHub owner whose
# remote to follow. Everything else follows FORK_OWNER.
declare -A APP_OWNER=( [payments]=frappe [whatsapp]=frappe [telephony]=frappe )
# Extra paths (ERE) whose local changes were checked by hand and may be discarded on
# THIS box, e.g. a hotfix that has since landed in the fork. Empty = none.
ALLOW_DISCARD=${ALLOW_DISCARD:-}
# Release manifest (app=commit). Empty = follow the fork heads.
MANIFEST=${MANIFEST:-}
[ -z "$MANIFEST" ] || [ -r "$MANIFEST" ] || { echo "UPGRADE-FAILED: manifest $MANIFEST unreadable"; exit 1; }
LOG=${LOG:-/root/bench-upgrade-$(date +%F).log}
exec >>"$LOG" 2>&1   # plain append: a tee in a process substitution gets killed at unit exit before it flushes the last lines

asf()  { sudo -u "$U" -H bash -lc "cd $B && $*"; }     # login shell: uv/bench live on the bench user's PATH
# val: a single value from a command run as frappe. Login shells may print banner/blank
# lines before the command output, so only the last non-empty line is the value.
val()  { asf "$@" 2>/dev/null | awk 'NF{l=$0} END{print l}'; }
step() { printf '\n=== %s %s\n' "$(date +%T)" "$*"; }
STOPPED=0
start_services() { systemctl start frappe-bench-redis.target frappe-bench-web.target frappe-bench-workers.target frappe-bench.target; }
fail() { echo "UPGRADE-FAILED: $*"; [ "$STOPPED" = 1 ] && { echo "restarting services after failure"; start_services; }; exit 1; }

step "pre-state ($(hostname -f 2>/dev/null || hostname))"
for a in $APPS; do printf '%-9s %s\n' "$a" "$(val "git -C apps/$a log -1 --format='%h %cd' --date=short")"; done
df -h / | awk 'NR==2{print "disk free:", $4}'; free -m | awk 'NR==2{print "ram avail MB:", $7}'

# Code and the venv must belong to the bench user. One file it cannot write (a root shell that
# ran the bench's python leaves such bytecode behind) stops the package install half way and
# leaves the venv without its tools: the site then answers 502 until a person repairs it.
# Refuse here, before anything is stopped. Logs under logs/ may be root's; these may not.
foreign=$(find "$B/env" "$B/apps" -xdev ! -user "$U" -print -quit 2>/dev/null)
if [ -n "$foreign" ]; then
  n=$(find "$B/env" "$B/apps" -xdev ! -user "$U" 2>/dev/null | wc -l)
  fail "$n file(s) under env/ or apps/ do not belong to the bench user (first: $foreign). Repair, then run again: find $B/env $B/apps -xdev ! -user $U -exec chown -h $U:$U {} +"
fi
echo "ownership: env/ and apps/ belong to the bench user"

# A rollback that dropped the database and did not put it back has left the site with none. An
# upgrade over that would take a backup of nothing, write it into the record in place of the
# one good backup, and migrate an empty database. The rollback is finished first.
if [ -r "$REC" ] && grep -q '^ROLLBACK_DROPPED=' "$REC" && ! grep -q '^ROLLBACK_RESTORED=' "$REC"; then
  fail "a rollback begun $(sed -n 's/^ROLLBACK_STARTED=//p' "$REC" | tail -n 1) dropped the database and did not put it back. Finish it first: run the rollback again as it was started (fleet rollback). Nothing was touched"
fi

# PREFLIGHT_ONLY=1: run every check that can refuse the upgrade, change nothing, exit.
if [ "${PREFLIGHT_ONLY:-0}" != 1 ]; then
  step "backup (db + files)"
  asf "bench --site $SITE backup --with-files" || fail "backup"
  # Record what this upgrade starts from, for bench-rollback.sh: the backup just taken and
  # the commit each app runs now. Written before anything changes.
  bk=$B/sites/$SITE/private/backups; stamp=$(date +%Y%m%dT%H%M%S)
  db=$(ls -t $bk/*-database*.sql.gz 2>/dev/null | head -1)
  pub=$(find "$bk" -maxdepth 1 -name '*-files*.tar' ! -name '*-private-files*' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -1 | cut -d' ' -f2-)
  priv=$(ls -t $bk/*-private-files*.tar 2>/dev/null | head -1)
  [ -s "$db" ] || fail "backup: no database dump under $bk"
  [[ "$db" == *-enc.* ]] || gzip -t "$db" 2>/dev/null || fail "backup: $db does not read to its end"
  # Frappe deletes its own backups after a day and keeps three sets, so by the afternoon after
  # a night upgrade the set recorded here would be gone. Hold it where Frappe does not look
  # (a hard link costs no disk; a copy when the folder sits on another filesystem).
  hold=$HOLD/$stamp; install -d -m 0700 "$HOLD" "$hold" || fail "backup: cannot create $hold"
  for f in "$db" "$pub" "$priv"; do
    [ -n "$f" ] || continue
    ln "$f" "$hold/" 2>/dev/null || cp -a "$f" "$hold/" || fail "backup: cannot hold $f for the rollback"
  done
  db=$hold/$(basename "$db"); [ -n "$pub" ] && pub=$hold/$(basename "$pub"); [ -n "$priv" ] && priv=$hold/$(basename "$priv")
  heads=$(for a in $APPS; do printf '%s=%s ' "$a" "$(val "git -C apps/$a rev-parse HEAD")"; done)
  extra=""; noted=""; carry=""
  # A record still marked DONE=0, with no database put back by a rollback since, belongs to an
  # upgrade that never reached UPGRADE-OK here and was not undone either. What a rollback of
  # this run must come back to depends on whether anybody has worked on the box in between.
  #  - A rerun within RETRY_WITHIN_H hours of that upgrade's first try is the same night's work.
  #    The commits it started from are the last code known to work, so they stay the target:
  #    writing today's commits over them would leave a rollback with nowhere to go. If it got as
  #    far as the migrate, its own backup is the only one that matches those commits, and it
  #    stays the rollback point; the backup just taken is noted beside it.
  #  - Later than that, the shop has traded on whatever that upgrade left behind. Its old backup
  #    would take those days of work away under a ROLLBACK-OK. So this run records the state it
  #    starts from, like any other run, and notes the unfinished upgrade beside it for a person
  #    to weigh: going further back than this run is a deliberate act, never the default.
  #    That note, and the backup it names, stay through every later failed night until an
  #    upgrade ends well here: they are the last code known to work and its only matching data.
  if [ -r "$REC" ] && [ "$(sed -n 's/^DONE=//p' "$REC" | tail -n 1)" != 1 ] && grep -q '^EARLIER_STAMP=' "$REC"; then
    carry=$(grep -E '^EARLIER_(STAMP|HEADS|DB_BACKUP)=' "$REC"); noted=$(dirname "$(sed -n 's/^EARLIER_DB_BACKUP=//p' "$REC" | tail -n 1)")
  fi
  if [ -r "$REC" ] && grep -q '^DONE=0$' "$REC" && grep -q '^ROLLBACK_RESTORED=' "$REC"; then
    echo "the upgrade recorded here did not finish, and a rollback has put its database back since: this run starts a fresh record"
  elif [ -r "$REC" ] && grep -q '^DONE=0$' "$REC"; then
    kept=$(sed -n 's/^PREV_HEADS="\(.*\)"$/\1/p' "$REC"); kdb=$(sed -n 's/^DB_BACKUP=//p' "$REC")
    kfirst=$(sed -n 's/^FIRST_STAMP=//p' "$REC"); [ -n "$kfirst" ] || kfirst=$(sed -n 's/^STAMP=//p' "$REC")
    kstart=$(date -d "${kfirst:0:4}-${kfirst:4:2}-${kfirst:6:2} ${kfirst:9:2}:${kfirst:11:2}:${kfirst:13:2}" +%s 2>/dev/null) || kstart=0
    kage=$(( ($(date +%s) - kstart) / 3600 ))
    migrated=0; grep -q '^MIGRATE_STARTED=1$' "$REC" && migrated=1
    if [ -z "$kept" ]; then
      :   # an unfinished record that names no commits holds nothing to keep
    elif [ "$kage" -lt "$RETRY_WITHIN_H" ] && { [ "$migrated" = 0 ] || [ -s "$kdb" ]; }; then
      heads=$kept; extra="FIRST_STAMP=$kfirst"
      echo "the upgrade begun $kfirst did not finish: this run is its retry, and the rollback keeps the commits it started from"
      if [ "$migrated" = 1 ]; then
        extra+=$'\n'"LATER_DB_BACKUP=$db"$'\n'"MIGRATE_STARTED=1"
        db=$kdb; pub=$(sed -n 's/^FILES_BACKUP=//p' "$REC"); priv=$(sed -n 's/^PRIVATE_BACKUP=//p' "$REC")
        echo "that upgrade had begun its migrate: the rollback point stays its backup, $(basename "$db")"
      fi
    elif [ -z "$carry" ]; then
      carry="EARLIER_STAMP=$kfirst"$'\n'"EARLIER_HEADS=\"$kept\""$'\n'"EARLIER_DB_BACKUP=$kdb"; noted=$(dirname "${kdb:-/}")
      echo "the upgrade begun $kfirst did not finish and was not rolled back; $kage h have passed and the site has run since. The rollback point of this run is the state it starts from; the unfinished upgrade is noted in $REC"
    else
      echo "the upgrade begun $kfirst did not finish either. The rollback point of this run is the state it starts from; the last code known to work stays the one already noted in $REC"
    fi
  fi
  [ -z "$carry" ] || { [ -z "$extra" ] || extra+=$'\n'; extra+=$carry; }
  {
    echo "STAMP=$stamp"; echo "SITE=$SITE"
    echo "DB_BACKUP=$db"; echo "FILES_BACKUP=$pub"; echo "PRIVATE_BACKUP=$priv"
    printf 'PREV_HEADS="%s"\n' "$heads"
    echo "RELEASE=$([ -n "$MANIFEST" ] && awk -F= '$1=="release"{print $2}' "$MANIFEST")"
    echo "DONE=0"; [ -z "$extra" ] || echo "$extra"
  } > "$REC.new" && chmod 600 "$REC.new" && mv "$REC.new" "$REC" || fail "could not write $REC"
  # the sets the record names and the two newest stay; older ones go
  find "$HOLD" -mindepth 1 -maxdepth 1 -type d | sort | head -n -2 | while read -r d; do
    [ "$d" = "$(dirname "$db")" ] || [ "$d" = "$noted" ] || rm -rf -- "$d"
  done
  echo "rollback state recorded in $REC (backup held in $(dirname "$db"))"
fi

step "fetch fork heads"
declare -A TARGET
for a in $APPS; do
  owner=${APP_OWNER[$a]:-$FORK_OWNER}
  remote=$(asf "git -C apps/$a remote -v" | awk -v o="[/:]$owner/" '$2 ~ o && /fetch/ {print $1; exit}')
  [ -n "$remote" ] || fail "$a: no remote pointing at $owner"
  branch=$(val "git -C apps/$a rev-parse --abbrev-ref HEAD"); [ -n "$branch" ] && [ "$branch" != HEAD ] || branch=develop
  if [ "$(val "git -C apps/$a rev-parse --is-shallow-repository")" = true ]; then
    # depth-1 clone (bench get-app): deepen to just before the deployed commit so the
    # ancestry check and the fast-forward below can see how the two commits relate
    since=$(date -u -d "@$(( $(val "git -C apps/$a log -1 --format=%ct HEAD") - 172800 ))" +%FT%TZ)
    asf "git -C apps/$a fetch -q --shallow-since=$since $remote $branch" || fail "$a: fetch (deepening shallow clone)"
  else
    if ! asf "git -C apps/$a fetch -q $remote $branch" 2>/dev/null; then
      # A private repository the bench user cannot read (an app the hub maintains itself): acceptable
      # only when the manifest pins it to exactly the deployed commit, i.e. nothing is asked of it.
      head=$(val "git -C apps/$a rev-parse HEAD")
      pin=$([ -n "$MANIFEST" ] && awk -F= -v a="$a" '$1==a{print $2}' "$MANIFEST")
      if [ -n "$pin" ] && [ "$pin" = "$head" ]; then
        echo "$a: remote not readable by the bench user; already at the manifest commit ${head:0:10}, keeping it"
        TARGET[$a]=$head; continue
      fi
      fail "$a: fetch (remote not readable and no matching manifest pin)"
    fi
  fi
  TARGET[$a]=$(val "git -C apps/$a rev-parse FETCH_HEAD")
  [[ "${TARGET[$a]}" =~ ^[0-9a-f]{40}$ ]] || fail "$a: could not read the fetched commit (got: ${TARGET[$a]})"
  if [ -n "$MANIFEST" ]; then
    pin=$(awk -F= -v a="$a" '$1==a{print $2}' "$MANIFEST")
    if [ -z "$pin" ]; then
      echo "$a: not in the manifest; keeping the deployed commit"; TARGET[$a]=$(val "git -C apps/$a rev-parse HEAD"); continue
    fi
    [[ "$pin" =~ ^[0-9a-f]{40}$ ]] || fail "$a: malformed commit in manifest $MANIFEST"
    # the pinned commit is normally already in the fetched develop history; fetch it by hash otherwise
    asf "git -C apps/$a cat-file -e $pin^{commit}" 2>/dev/null || asf "git -C apps/$a fetch -q $remote $pin" || fail "$a: manifest commit ${pin:0:10} is not on $remote"
    TARGET[$a]=$pin
    printf '%-9s release %s = %s\n' "$a" "$(awk -F= '$1=="release"{print $2}' "$MANIFEST")" "${pin:0:10}"
  else
    printf '%-9s %s/%s = %s\n' "$a" "$remote" "$branch" "${TARGET[$a]:0:10}"
  fi
  # only disposable drift may be discarded (generated types, lockfiles); anything else stops the run
  dirty=$(asf "git -C apps/$a status --porcelain --untracked-files=no" | grep -v -E "^[[:space:]]*\$|yarn\.lock\$|\.d\.ts\$|package-lock\.json\$${ALLOW_DISCARD:+|$ALLOW_DISCARD}" || true)
  [ -z "$dirty" ] || fail "$a has local changes that are not disposable:
$dirty"
  asf "git -C apps/$a merge-base --is-ancestor HEAD ${TARGET[$a]}" || fail "$a: target commit is not a fast-forward of the deployed commit (the box is ahead of the release or diverged; going back is bench-rollback.sh)"
done

if [ "${PREFLIGHT_ONLY:-0}" = 1 ]; then
  echo "PREFLIGHT-OK: every app fast-forwards cleanly; nothing was changed"
  exit 0
fi

step "stop web + workers (redis stays up)"
systemctl stop frappe-bench-web.target frappe-bench-workers.target
systemctl stop frappe-bench-frappe-web.service frappe-bench-node-socketio.service 'frappe-bench-frappe-*-worker@*.service' 2>/dev/null
STOPPED=1

step "fast-forward apps"
for a in $APPS; do
  asf "git -C apps/$a checkout -q -- . && git -C apps/$a merge -q --ff-only ${TARGET[$a]}" || fail "$a: fast-forward"
  printf '%-9s -> %s\n' "$a" "$(val "git -C apps/$a log -1 --format='%h %cd' --date=short")"
done

step "python + node requirements"
asf "bench setup requirements" || fail "setup requirements"
# A box can carry an app the release manifest does not name (the hub's fleet_ops): the
# requirements step has been seen to drop its editable install from the env. Put back any app
# the env can no longer import before anything runs against it.
for a in $APPS; do
  asf "env/bin/python -c 'import $a'" >/dev/null 2>&1 && continue
  echo "  $a is not importable from the env: re-installing it"
  asf "uv pip install --quiet -e apps/$a --python env/bin/python" || fail "re-install $a"
done

# The asset build can peak at several GB. On a box with little free memory and no swap,
# add temporary swap for the build (as the erpnext role does) rather than risk the OOM killer.
SWAPFILE=${SWAPFILE:-/var/tmp/.bench_upgrade_swap}
avail=$(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo); swap=$(awk '/SwapTotal/{print int($2/1024)}' /proc/meminfo)
if [ "$avail" -lt 5000 ] && [ "$swap" -lt 1024 ]; then
  echo "only ${avail} MB available and ${swap} MB swap: adding 4G of temporary swap for the build"
  fallocate -l 4G "$SWAPFILE" && chmod 600 "$SWAPFILE" && mkswap -q "$SWAPFILE" && swapon "$SWAPFILE" || echo "could not add swap; continuing without"
fi
drop_swap() { [ -f "$SWAPFILE" ] && { swapoff "$SWAPFILE" 2>/dev/null; rm -f "$SWAPFILE"; }; return 0; }

step "build assets"
asf "bench build" || { drop_swap; fail "build"; }
drop_swap

# A patch can leave a second DB connection open inside the migrate process; its own
# schema ALTER then waits on that connection's metadata lock, and MariaDB's default
# lock_wait_timeout is a DAY. Seen when jumping from old code; a rerun is clean because
# the patch is already logged. The watchdog ends a migrate stuck like that so the retry runs.
migrate_once() {
  local site=${1:-$SITE}
  asf "bench --site $site migrate" &
  local mp=$!
  (
    while kill -0 "$mp" 2>/dev/null; do
      sleep 30
      stuck=$(val "bench --site $site mariadb -N -e \"select count(*) from information_schema.processlist where db = database() and state like 'Waiting for table metadata lock' and time > 120\"")
      if [[ "${stuck:-0}" =~ ^[0-9]+$ ]] && [ "$stuck" -ge 1 ]; then
        echo "WATCHDOG: migrate has waited >120s on a metadata lock held by its own process; terminating it so the retry can run"
        pkill -TERM -u "$U" -f "frappe.utils.bench_helper frappe --site $site migrate"
        break
      fi
    done
  ) &
  local wd=$!
  wait "$mp"; local rc=$?
  kill "$wd" 2>/dev/null; wait "$wd" 2>/dev/null
  return $rc
}

# Every site of the bench, the default one first: a hub carries its fleet site next to the
# demo site, and a site left behind answers 500 once the code expects a table it never got.
SITES=$SITE
for d in "$B"/sites/*/; do
  s=$(basename "$d"); [ -f "$d/site_config.json" ] && [ "$s" != "$SITE" ] && SITES="$SITES $s"
done
[ -f "$REC" ] && { grep -q '^MIGRATE_STARTED=1$' "$REC" || echo "MIGRATE_STARTED=1" >> "$REC"; }
for s in $SITES; do
  step "migrate $s"
  if ! migrate_once "$s"; then
    echo "migrate $s failed once (lock waits happen); retrying in 20s"; sleep 20
    migrate_once "$s" || fail "migrate $s"
  fi
done

step "start services"
start_services; STOPPED=0
for s in $SITES; do asf "bench --site $s clear-cache >/dev/null && bench --site $s clear-website-cache >/dev/null" || true; done

step "post-state"
for a in $APPS; do printf '%-9s %s\n' "$a" "$(val "git -C apps/$a log -1 --format='%h %cd' --date=short")"; done
asf "bench version" 2>/dev/null | sed 's/^/  /'

step "wait for web (gunicorn preload can take a few minutes)"
for i in $(seq 1 40); do
  code=$(curl -s -o /dev/null -m 10 -w '%{http_code}' -H "Host: $SITE" http://127.0.0.1:8000/api/method/ping || true)
  [ "$code" = 200 ] && { echo "ping 200 after ~$((i * 10))s"; break; }
  sleep 10
done
[ "${code:-}" = 200 ] || fail "web did not answer ping within 400s"
systemctl --no-legend list-units 'frappe-bench*' --state=failed | sed 's/^/FAILED UNIT: /'
[ -f "$REC" ] && sed -i 's/^DONE=0$/DONE=1/' "$REC"   # only now is this release the state to come back to
echo "UPGRADE-OK"
