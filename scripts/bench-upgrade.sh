#!/bin/bash
# bench-upgrade.sh — bring a Frappe bench to the forks' develop heads, its Python, uv and bench
# command to the releases named below, its Python packages to the newest ones the apps accept, and
# its Node.js to the newest release of its line.
# Run as root. Log: /root/bench-upgrade-<date>.log
#
#   scp scripts/bench-upgrade.sh root@<box>:/root/ && ssh root@<box> \
#     systemd-run --unit=bench-upgrade --collect --setenv=HOME=/root /bin/bash /root/bench-upgrade.sh
#
# A transient unit survives a dropped SSH session; it needs HOME set explicitly.
#   PREFLIGHT_ONLY=1   run every check that can refuse the upgrade, say what would move, change nothing
#   ALLOW_DISCARD=ERE  paths whose local changes were verified by hand as disposable
#   FORK_OWNER=name    GitHub owner whose forks the bench tracks (default: deldesir);
#                      apps listed in APP_OWNER (payments, whatsapp -> frappe, and the copies) follow
#                      their own upstream
#   APPS="a b c"       apps to handle (default: every app in sites/apps.txt)
#   MANIFEST=file      release manifest (app=commit lines, see scripts/FLEET.md): every app is
#                      pinned to exactly that commit instead of the fork's current develop head,
#                      so a whole fleet lands on one known release. Its line captured= also sets the
#                      day of the packages: each bench gets the newest ones of that day
# The run ends with one of three verdicts as the last log line:
#   UPGRADE-OK                the new release runs, and answered before it was opened
#   UPGRADE-BACK: <reason>    it did not work, and the release of before runs again, whole, with its data
#   UPGRADE-FAILED: <reason>  nothing was changed; or, when the line says so, the way back did not end either
#
# Order: backup -> fetch and try the apps, their packages, Python, uv, bench and Node.js (fail early,
# services still up) -> keep the running release whole beside the bench -> new uv, bench and Node.js ->
# stop web+workers -> dump every site -> new Python -> fast-forward apps -> packages -> build ->
# migrate -> try the pages -> start -> verify. Redis stays up throughout (build/migrate need it).
#
# From the stop on, the upgrade is one transaction. The file $OPEN says that one is open and names
# the run's folder. While it is there none of the bench's services starts, and
# bench-upgrade-return.service (both from roles/erpnext) runs this script with RETURN=1: when the
# run fails, when it is killed (a guard waits for its lock), and at the next boot after a power cut.
# That puts back the folders that were kept, and the dumps. So a till never opens on something in between.
set -uo pipefail
{     # to the last line: bash reads all of it before it runs any, and a newer copy of this file cannot change a run that is under way
B=${BENCH:-/home/frappe/frappe-bench}; U=${BENCH_USER:-frappe}   # tests only: another bench and its owner
SITE=site.local
# The releases an upgrade brings, each named exactly, so that every bench gets what was tried and
# nothing newer arrives by itself. They are raised here, by pull request, once an upgrade and a
# rollback with them have run on a practice bench. A bench that has a newer one keeps it.
# roles/erpnext/defaults/main.yml names the same three for a new install (a test compares them).
PYTHON_RELEASE=3.14.11
UV_RELEASE=0.14.0
# The bench command and all it needs in its own environment (it brings a uv of its own there).
BENCH_PACKAGES="frappe-bench==5.32.0 certifi==2026.11.20 charset-normalizer==3.5.3 click==8.2.1
  gitdb==4.0.12 GitPython==3.2.1 honcho==2.0.0 idna==3.22 Jinja2==3.1.6 MarkupSafe==3.0.4
  python-crontab==2.6.0 python-dateutil==4.0.0 requests==2.33.1 semantic-version==2.10.0
  setuptools==84.2.1 smmap==5.0.3 tzdata==2026.6 urllib3==2.8.1 uv==0.13.17"
BENCH_RELEASE=${BENCH_PACKAGES%% *}; BENCH_RELEASE=${BENCH_RELEASE#*==}
# The rollback record and the folder that holds the backup it names (see the backup step).
REC=${REC:-/root/bench-upgrade.last.env}
HOLD=${HOLD:-/var/backups/bench-upgrade}
# The open upgrade (see above): one line, RUN=<the run's folder under $HOLD>. The services' condition
# and the unit that goes back name the same path (roles/erpnext/tasks/upgrade-return.yml).
OPEN=${OPEN:-/root/bench-upgrade.open}
TRYING=${OPEN%.open}.trying   # its name from the moment the new release opens until its web service has answered: the services start, and a run cut off there is taken up again
RETURN_UNIT=bench-upgrade-return.service
KEEP=${KEEP:-$B.before}       # the running release, whole, on the bench's own disk: going back is a rename
PIECES="apps env sites/assets"
SELF=$(cat "$0")
if [ "${RETURN:-0}" = 1 ]; then
  # shellcheck source=/dev/null
  if [ -e "$OPEN" ]; then . "$OPEN"; else . "$TRYING"; fi && hold=$RUN && . "$RUN/return.env" || { echo "UPGRADE-FAILED: $OPEN names no run that can be read, so nothing was put back"; exit 1; }
fi
# Apps: every app the bench has installed (sites/apps.txt), so a box carrying extra apps is
# covered and one without them is not blocked. APPS=... in the environment overrides.
APPS=${APPS:-$(tr "\n" " " < $B/sites/apps.txt 2>/dev/null)}
[ -n "$APPS" ] || APPS="frappe erpnext"
FORK_OWNER=${FORK_OWNER:-deldesir}
# Apps that are not forks track their upstream directly; name the GitHub owner whose
# remote to follow. Everything else follows FORK_OWNER. The copies (kind copy in
# scripts/forks.tsv: forks that add nothing to their upstream) are among them: a bench that
# still has a copy cloned from its fork fetches the same address with the owner changed, and
# moves off the fork's merge commit only when its files are those of an upstream commit.
declare -A APP_OWNER=( [payments]=frappe [whatsapp]=frappe [telephony]=frappe
  [lending]=frappe [print_designer]=frappe [insights]=frappe [lms]=frappe [helpdesk]=frappe
  [education]=frappe [healthcare]=earthians )   # keyed by the bench's folder: marley installs as healthcare
# Extra paths (ERE) whose local changes were checked by hand and may be discarded on
# THIS box, e.g. a hotfix that has since landed in the fork. Empty = none.
ALLOW_DISCARD=${ALLOW_DISCARD:-}
# Release manifest (app=commit). Empty = follow the fork heads.
MANIFEST=${MANIFEST:-}
[ -z "$MANIFEST" ] || [ -r "$MANIFEST" ] || { echo "UPGRADE-FAILED: manifest $MANIFEST unreadable"; exit 1; }
LOG=${LOG:-/root/bench-upgrade-$(date +%F).log}
exec >>"$LOG" 2>&1   # plain append: a tee in a process substitution gets killed at unit exit before it flushes the last lines
# One run at a time on a bench: an upgrade and a rollback together leave one's code over the
# other's database. (A preflight changes nothing and may read beside a run.)
LOCK=${LOCK:-/run/lock/bench-release.lock}
if [ "${RETURN:-0}" = 1 ]; then
  exec 9>"$LOCK" && flock -w 600 9 || { echo "UPGRADE-FAILED: the way back waited ten minutes for the lock $LOCK, and nothing was put back"; exit 1; }
elif [ "${PREFLIGHT_ONLY:-0}" != 1 ]; then
  exec 9>"$LOCK" || { echo "UPGRADE-FAILED: the lock $LOCK cannot be opened"; exit 1; }
  flock -n 9 || { echo "UPGRADE-FAILED: another upgrade or rollback is running on this bench. Nothing was touched"; exit 1; }
fi

asf()  { sudo -u "$U" -H bash -lc "cd $B && $*"; }     # login shell: uv/bench live on the bench user's PATH
# val: a single value from a command run as frappe. Login shells may print banner/blank
# lines before the command output, so only the last non-empty line is the value.
val()  { asf "$@" 2>/dev/null | awk 'NF{l=$0} END{print l}'; }
step() { printf '\n=== %s %s\n' "$(date +%T)" "$*"; }
start_services() { systemctl start frappe-bench-redis.target frappe-bench-web.target frappe-bench-workers.target frappe-bench.target; }
STAGE=""; AHEAD=""; DEBS=""   # the folders of the downloads, of the new code and of the Node.js packages
OFFLINE=0                     # 1 once this run keeps yarn to its cache
KEPT=0                        # 1 once this run copies the release to $KEEP: it goes when this run ends, unless the way back still needs it
OPENED=0                      # 1 once this run says in $OPEN that it is under way
SWAPPED=0                     # 1 from the moment uv and bench are the new ones until the upgrade is open
NODE_SWAPPED=0                # the same for Node.js
under_way() { [ -e "$OPEN" ] || [ -e "$TRYING" ]; }
fail() {
  trap '' TERM INT HUP        # this puts things right: nothing cuts it short
  local why="$*"
  if [ "$OPENED" = 1 ] && [ -e "$OPEN" ]; then
    # The way back runs in its own unit, so that what ends this run does not end it too, and so
    # that a failure and a power cut are put right by the same thing. Its verdict is the run's.
    echo "the upgrade stopped: $why"
    printf '%s' "$why" > "$hold/why"
    # a migrate that is still at work would write into what is put back (and the lock is not free before it ends)
    for s in $SITES; do pkill -TERM -u "$U" -f "frappe.utils.bench_helper frappe --site $s migrate"; done
    jobs -p | xargs -r kill 2>/dev/null; end_try; wait
    exec 9>&-
    systemctl start "$RETURN_UNIT" || echo "$RETURN_UNIT did not end well; it tries again by itself, and at the next boot"
    exit 1
  fi
  # a run that did not reach the apps leaves the box as it found it
  if [ "$SWAPPED" = 1 ]; then
    if tools_back "$REC"; then why="$why. The uv and bench of before are back"
    else why="$why. The uv and bench of before could not be put back: they are held in $hold/tools.tgz and the next upgrade tries again, but a worker that restarts needs bench"; fi
  fi
  if [ "$NODE_SWAPPED" = 1 ]; then
    if node_back "$REC"; then why="$why. The Node.js of before is back"; else why="$why. Node.js stays at $(node_version), which ran the realtime service here before it was put in"; fi
  fi
  echo "UPGRADE-FAILED: $why"
  exit 1
}
# The asset build can peak at several GB. On a box with little free memory and no swap,
# add temporary swap for the build (as the erpnext role does) rather than risk the OOM killer.
SWAPFILE=${SWAPFILE:-/var/tmp/.bench_upgrade_swap}; MEMINFO=${MEMINFO:-/proc/meminfo}   # tests only: other files
SWAP_ADDED=0
short_of_memory() {
  avail=$(awk '/MemAvailable/{print int($2/1024)}' "$MEMINFO"); swap=$(awk '/SwapTotal/{print int($2/1024)}' "$MEMINFO")
  [ "$avail" -lt 5000 ] && [ "$swap" -lt 1024 ]
}
add_swap() {
  local avail swap
  short_of_memory || return 0
  echo "only ${avail} MB available and ${swap} MB swap: adding 4G of temporary swap for the build"; SWAP_ADDED=1
  fallocate -l 4G "$SWAPFILE" && chmod 600 "$SWAPFILE" && mkswap -q "$SWAPFILE" && swapon "$SWAPFILE" || echo "could not add swap; continuing without"
}
drop_swap() { [ "$SWAP_ADDED" = 1 ] && [ -f "$SWAPFILE" ] && { swapoff "$SWAPFILE" 2>/dev/null; rm -f "$SWAPFILE"; }; return 0; }
trap 'trap "" TERM INT HUP; drop_swap; [ "$OFFLINE" = 0 ] || yarn_from_network; for d in "$STAGE" "$AHEAD" "$DEBS"; do [ -z "$d" ] || rm -rf -- "$d"; done; [ "$KEPT" = 0 ] || under_way || rm -rf -- "$KEEP" "$KEEP.part"' EXIT
# systemd stops the whole unit when the kernel kills one of its processes for want of memory: a
# run that is ended from outside fails like any other, and does not leave the services stopped.
trap 'fail "the run was ended from outside (its unit was stopped, or memory ran out)"' TERM INT HUP

# What Python, uv and the bench command are now, and which of them move. The bench's env runs the
# folder of a Python release line (cpython-3.14-linux-x86_64-gnu), a link to the newest patch
# release there, so a newer one reaches it without a rebuild. uv and bench are pipx's.
older() { [ -n "$1" ] && [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n 1)" = "$1" ]; }
number()  { grep -oE '[0-9]+(\.[0-9]+)+' | head -n 1; }      # the version in what a program says of itself
bench_version()  { val "bench --version" | number; }
uv_version()     { val "uv --version" | number; }
python_version() { val "env/bin/python -V" | number; }
# uv and bench change while the site runs on: the web service uses neither, and a worker reads
# bench once, when it starts. The ones they replace are held beside the backup, whole, for the
# rollback and for the case where this run does not reach the apps. The record names them before
# they change, so that a run cut short there (a power cut) is put right by the next one.
put_tools_back() {   # archive folder: the uv and bench it holds, back in place of the ones there now
  local from t
  rm -rf -- "$2"/.back.??????
  from=$(mktemp -d "$2/.back.XXXXXX") && tar -xzf "$1" -C "$from" || { [ -z "$from" ] || rm -rf -- "$from"; return 1; }
  for t in uv frappe-bench; do rm -rf -- "${2:?}/$t" && mv "$from/$t" "$2/$t" || return 1; done
  rmdir "$from"
}
tools_back() {   # record: the uv and bench its run held go back, and the record forgets them
  local held in
  held=$(sed -n 's/^TOOLS_HELD=//p' "$1" | tail -n 1); in=$(sed -n 's/^TOOLS_IN=//p' "$1" | tail -n 1)
  SWAPPED=0
  put_tools_back "$held" "$in" && [ -n "$(bench_version)" ] && sync -f "$in" && sed -i --follow-symlinks '/^TOOLS_/d' "$1" && rm -f -- "$held"
}

# Node.js is a package of NodeSource's, which keeps the older releases of a line, so the one in use
# is downloaded beside the newer one and held. needrestart stays out: it would restart the services.
node_version() { dpkg-query -W -f '${Version}' nodejs 2>/dev/null; }
put_node() {   # .deb seconds: that release in place of the one there now, also after an apt that was cut short; so long it waits for a busy one
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
  apt-get -q -o DPkg::Lock::Timeout="$2" install -y --allow-downgrades "$1" || { dpkg --configure -a; dpkg -i "$1"; }
}
node_back() {   # record: the Node.js its run replaced goes back
  local held was
  held=$(sed -n 's/^NODE_HELD=//p' "$1" | tail -n 1); was=$(sed -n 's/^PREV_NODE=//p' "$1" | tail -n 1)
  NODE_SWAPPED=0
  [ -z "$held" ] || [ "$(node_version)" = "$was" ] || { [ -s "$held" ] && put_node "$held" 60 && [ "$(node_version)" = "$was" ]; }
}
# The packages of an environment, one a line and each at its exact release, without the apps themselves.
packages() { asf "uv pip freeze --quiet --exclude-editable --python $1" 2>/dev/null | grep -E '^[A-Za-z0-9]'; }

# yarn asks the registry for what a lock file does not name, though it holds it: a line in the bench's folder, over all its apps, keeps it to its cache.
yarn_from_cache() { if [ ! -e "$B/.yarnrc" ]; then OFFLINE=1; asf "echo '--install.offline true' > .yarnrc"; fi; }
yarn_from_network() { [ "$(cat "$B/.yarnrc" 2>/dev/null)" != "--install.offline true" ] || rm -f -- "$B/.yarnrc"; }

# ---- one transaction: what it keeps, how it goes back, how it is tried

dbname() { python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d.get(sys.argv[2],''))" "$B/sites/$1/site_config.json" "$2" 2>/dev/null; }
whole() { gzip -t "$1" 2>/dev/null && [[ "$(gzip -dc "$1" | tail -n 1)" == "-- Dump completed"* ]]; }     # a dump cut short lacks its last line
settings() { find "$1" -maxdepth 1 -type f \( -name '*.txt' -o -name '*.json' \) -exec cp -a -t "$2" {} +; }     # the bench's own, beside its sites
dump() { mysqldump --single-transaction --quick --routines --triggers --max-allowed-packet=1G "$1" | gzip; }     # database
dumpable() {   # asked while the shop sells, for the dump itself comes after the stop: what of the sites cannot be dumped
  local s db why
  for s in $SITES; do
    db=$(dbname "$s" db_name); [ -n "$db" ] || { echo "$s names no database in its site_config.json"; return 1; }
    why=$(mysqldump --no-data --routines --triggers "$db" 2>&1 >/dev/null) || { echo "the database of $s cannot be dumped ($(tail -n 1 <<<"$why"))"; return 1; }
  done
}
dump_site() {   # site: its database, taken with everything stopped, and the settings a migration may write
  local db kind to=$hold/sites/$1
  [ ! -e "$hold/migrating" ] || return 1     # never over the one that the way back needs
  db=$(dbname "$1" db_name); [ -n "$db" ] || return 1
  install -d -m 0700 "$to" && cp -a "$B/sites/$1/site_config.json" "$to/" || return 1
  dump "$db" > "$to/database.sql.gz" || return 1
  whole "$to/database.sql.gz" && sync -f "$to" || return 1
  # a file is only ever added by an upgrade, or moved by a patch: links hold what was there, at no cost
  for kind in public private; do
    [ -d "$B/sites/$1/$kind/files" ] || continue
    mkdir "$to/$kind" || return 1
    cp -al "$B/sites/$1/$kind/files" "$to/$kind/" 2>/dev/null || { rm -rf -- "${to:?}/$kind/files"; cp -a "$B/sites/$1/$kind/files" "$to/$kind/"; } || return 1
  done
  echo "$1: $(du -h "$to/database.sql.gz" | cut -f 1) held"
}
drop_db() {   # database. A power cut in the middle of a drop leaves files the server no longer knows: it removes no folder that holds one, and refuses a new table of that name
  local t left
  mysql -e "DROP DATABASE IF EXISTS \`$1\`" && return 0
  systemctl restart mariadb     # its own repair at the start may still have to end
  for t in $(mysql -N -e "select substring(name, length('$1') + 2) from information_schema.innodb_sys_tables where substring_index(name, '/', 1) = '$1'"); do
    mysql -e "DROP TABLE IF EXISTS \`$1\`.\`#mysql50#$t\`"     # by the name its file has
  done
  left=$RUN/left-in-the-database/$(date +%s)
  mkdir -p "$left" && mv -T "$(mysql -N -e "select @@datadir")/$1" "$left/$1" || return 1
  echo "files that the server no longer knew are set aside in $left: $(find "$left/$1" -type f -printf '%f ')"
  mysql -e "DROP DATABASE IF EXISTS \`$1\`"
}
restore_site() {   # site: its dump over what is there now
  local db kind from=$RUN/sites/$1
  cp -a "$from/site_config.json" "$B/sites/$1/" && db=$(dbname "$1" db_name) && [ -n "$db" ] || return 1
  # what its user may do outlives the database, so nothing is granted again
  drop_db "$db" && mysql -e "CREATE DATABASE \`$db\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci" || return 1
  mysql -e "SET GLOBAL max_allowed_packet=1073741824"     # a row can be longer than what the server takes by default
  gzip -dc "$from/database.sql.gz" | mysql --max-allowed-packet=1G "$db" || return 1
  # the files a patch moved away come back; one that is there stays
  for kind in public private; do
    [ ! -d "$from/$kind/files" ] || tar -C "$from/$kind" -cf - files | tar -C "$B/sites/$1/$kind" --skip-old-files -xpf - || return 1
  done
}
keep_release() {   # the running release, copied whole while it serves; it has its name only once it is all there and on the disk
  local p
  KEPT=1
  rm -rf -- "$KEEP" "$KEEP.part" "$KEEP.failed"      # of an upgrade that ended
  mkdir -m 0755 "$KEEP.part" && mkdir "$KEEP.part/sites" || return 1
  for p in $PIECES; do nice cp -a --reflink=auto "$B/$p" "$KEEP.part/$p" || return 1; done
  sync -f "$KEEP.part" && mv -T "$KEEP.part" "$KEEP"
}
ROOM_FOR_BUILD=${ROOM_FOR_BUILD:-4000}     # MB: what the packages and the build of a new release add
free_mb() { df -Pm "$B" | awk 'NR==2{print $4}'; }
room() {   # is there room for a second release beside this one, a dump of each site, and the swap the build may need?
  local need have p mb avail swap of=()
  for p in $PIECES; do of+=("$B/$p"); done
  need=$(( $(du -smc "${of[@]}" 2>/dev/null | tail -n 1 | cut -f 1) + ROOM_FOR_BUILD ))
  for p in $SITES; do
    mb=$(mysql -N -e "select ceil(sum(data_length + index_length) / 1048576) from information_schema.tables where table_schema='$(dbname "$p" db_name)'" 2>/dev/null)
    [[ "$mb" =~ ^[0-9]+$ ]] && need=$((need + mb))
  done
  ! short_of_memory || need=$((need + 4096))
  have=$(( $(free_mb) + $(du -smc "$KEEP" "$KEEP.part" "$KEEP.failed" 2>/dev/null | tail -n 1 | cut -f 1) ))     # what an earlier run left there goes first
  echo "room: the release kept beside the new one, its build and the dumps take up to $need MB, and $have MB are free"
  [ "$have" -ge "$need" ]
}

PATHS="/api/method/ping /login /app /pos /"
code_of() { curl -s -o /dev/null -m 60 -w '%{http_code}' -H "Host: $2" "http://127.0.0.1:$1$3" || true; }
pages() { local s p; for s in $SITES; do for p in $PATHS; do printf '%s%s=%s ' "$s" "$p" "$(code_of "$1" "$s" "$p")"; done; done; }   # port: what each page of each site answers
TRY_PORT=${TRY_PORT:-8099}; TRIED=""; TRY_PID=$B/logs/bench-upgrade-try.pid
# one that an ended run left, and only if the number is still a web service's
end_try() { local p; p=$(cat "$TRY_PID" 2>/dev/null) && grep -qsa gunicorn "/proc/$p/cmdline" && kill "$p"; }
worse() {   # page, what it answered before, what it answers now
  [ "$1" != "$SITE/api/method/ping" ] || { [ "$3" != 200 ]; return; }
  case "${2:-000}:$3" in
    000:*|5??:*) return 1;;     # it did not answer before either
    *:000|*:5??|[23]??:4??) return 0;;
  esac
  return 1
}
try_pages() {   # the pages that answered before must answer now, asked of a web service of its own; TRIED says what didn't
  local i pid page code was
  asf "rm -f $TRY_PID; cd sites && exec ../env/bin/gunicorn -b 127.0.0.1:$TRY_PORT -w 1 -t 300 --pid $TRY_PID frappe.app:application" 9>&- >"$hold/try.log" 2>&1 &
  pid=$!
  for i in $(seq 1 130); do [ "$(code_of "$TRY_PORT" "$SITE" /api/method/ping)" = 200 ] && break; kill -0 "$pid" 2>/dev/null || break; sleep 3; done     # as long as the web service gets, below
  for page in $(pages "$TRY_PORT"); do
    code=${page##*=}; page=${page%=*}; was=$(tr ' ' '\n' <<<"$PAGES_BEFORE" | sed -n "s#^$page=##p")
    for i in 1 2 3; do     # a page can be slow the first time: one that is asked again and answers is no fault
      worse "$page" "$was" "$code" || break
      sleep 10; code=$(code_of "$TRY_PORT" "${page%%/*}" "/${page#*/}")
    done
    printf '%s=%s ' "$page" "$code"
    ! worse "$page" "$was" "$code" || TRIED="${TRIED:+$TRIED, }$page answers $code (it was ${was:-?})"
  done
  echo
  kill "$(cat "$TRY_PID" 2>/dev/null)" 2>/dev/null; wait "$pid" 2>/dev/null
  [ -n "$TRIED" ] || return 0
  TRIED="the new release does not answer as the old one did: $TRIED"; tail -n 20 "$hold/try.log"; return 1
}
REALTIME="socket.io/?EIO=4&transport=polling"     # the first thing a browser asks of the realtime service
REALTIME_PORT=$(python3 -c "import json; print(json.load(open('$B/sites/common_site_config.json')).get('socketio_port', 9000))" 2>/dev/null); REALTIME_PORT=${REALTIME_PORT:-9000}
realtime() {   # folder of a node with its slash, or nothing for the installed one: does the realtime service answer when that one runs it?
  local i pid code=""
  asf "FRAPPE_SOCKETIO_PORT=$TRY_PORT exec ${1:-}node apps/frappe/socketio.js" 9>&- >/dev/null 2>&1 &
  pid=$!
  for i in $(seq 1 20); do code=$(code_of "$TRY_PORT" "$SITE" "/$REALTIME"); [ "$code" = 200 ] && break; kill -0 "$pid" 2>/dev/null || break; sleep 1; done
  pkill -TERM -P "$pid" 2>/dev/null; kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
  [ "$code" = 200 ]
}
wait_for_web() {
  local i from=$SECONDS
  for i in $(seq 1 40); do
    [ "$(code_of 8000 "$SITE" /api/method/ping)" = 200 ] && { echo "ping 200 after ~$((i * 10))s"; return 0; }
    [ $((SECONDS - from)) -lt 400 ] || break
    sleep 10
  done
  return 1
}

send_back() {   # the new release is open and does not answer: closed again, before the way back
  mv -T "$TRYING" "$OPEN" && sync -f "$(dirname "$OPEN")" || return 1     # first: what ends this run now goes back too
  systemctl stop frappe-bench-web.target frappe-bench-workers.target
  for s in $SITES; do dump "$(dbname "$s" db_name)" > "$hold/sites/$s/entered-since.sql.gz" || true; done     # whatever another site of the bench was given meanwhile, for a person
}

# The way back. It decides from what is on the disk: a folder that is still in $KEEP has not been put
# back, one that is not there has. So it can be cut short anywhere, and run again it goes on.
if [ "${RETURN:-0}" = 1 ]; then
  trap 'echo "the way back was ended from outside; it goes on when $RETURN_UNIT runs again"; exit 1' TERM INT HUP
  why=$(cat "$RUN/why" 2>/dev/null); [ -n "$why" ] || why="the upgrade was cut off"
  stays=""
  neither() { echo "UPGRADE-FAILED: $why. The way back did not end: $*. The services stay stopped, since code and data may not belong together. $RETURN_UNIT tries again by itself; what was kept is in $KEEP and $RUN"; exit 1; }
  yarn_from_network; SWAP_ADDED=1; drop_swap     # what a power cut left of the build
  if [ ! -e "$OPEN" ]; then     # the new release passed its trial and was opened. It may have sold by now, so it stays if it answers
    step "wait for web again (the run was cut off while it waited)"
    systemctl start frappe-bench-redis.target frappe-bench-web.target
    if wait_for_web; then
      rm -f -- "$TRYING"; start_services
      nice rm -rf -- "$KEEP"
      echo "UPGRADE-OK"; exit 0
    fi
    why="web did not answer ping within 400s"; printf '%s' "$why" > "$RUN/why"
    send_back || { echo "UPGRADE-FAILED: $why, and $TRYING could not be renamed to go back. $RETURN_UNIT tries again by itself"; exit 1; }
  fi
  step "back to the release of before ($why)"
  # is everything there that this needs? before anything moves
  for p in $PIECES; do [ -e "$KEEP/$p" ] || [ -e "$B/$p" ] || neither "$p is neither in $KEEP nor in $B"; done
  if [ -e "$RUN/migrating" ]; then
    for s in $SITES; do whole "$RUN/sites/$s/database.sql.gz" || neither "the dump of $s does not read to its end"; done
  fi
  systemctl stop frappe-bench-web.target frappe-bench-workers.target
  systemctl stop frappe-bench-frappe-web.service frappe-bench-node-socketio.service 'frappe-bench-frappe-*-worker@*.service' 2>/dev/null
  end_try
  mkdir -p "$KEEP.failed/sites"
  for p in $PIECES; do
    [ -e "$KEEP/$p" ] || continue
    if [ -e "$B/$p" ]; then rm -rf -- "${KEEP:?}.failed/$p" && mv -T "$B/$p" "$KEEP.failed/$p" || neither "$p could not be moved aside"; fi
    mv -T "$KEEP/$p" "$B/$p" || neither "$p could not be put back"
    echo "$p is back"
  done
  # a full disk may be why it came to this: then neither a link nor the database server finds room
  [ "$(free_mb)" -ge 4000 ] || { echo "little room on the disk: the release that did not work goes first"; rm -rf -- "$KEEP.failed"; }
  settings "$RUN/sites" "$B/sites" || neither "the settings of the bench could not be put back"
  if [ -n "$WAS_PYTHON" ] && [ "$(readlink "$PY_LINE")" != "$WAS_PYTHON" ]; then asf "ln -sfn $WAS_PYTHON $PY_LINE" || neither "Python could not be put back"; fi
  if grep -q '^TOOLS_IN=' "$REC" && ! tools_back "$REC"; then     # the web service uses neither: no reason to keep a shop closed
    [ -n "$(bench_version)" ] || neither "uv and bench could not be put back from the copy held, and bench does not run"
    stays=". The newer uv and bench stay, as the copy held could not be put back"
  fi
  node_back "$REC" || stays="$stays. Node.js stays at $(node_version), as the one held could not be put back"     # the old release ran on it before the stop
  # what is there now is read, and has to be the release the record names, before any data moves
  for p in $(sed -n 's/^PREV_HEADS="\(.*\)"$/\1/p' "$REC"); do
    [ "$(val "git -C apps/${p%%=*} rev-parse HEAD")" = "${p#*=}" ] || neither "${p%%=*} is not on the commit it had before, ${p#*=}"
  done
  asf "env/bin/python -c 'import frappe'" || neither "the Python packages do not load"
  for i in $(seq 1 60); do mysql -N -e "select 1" >/dev/null 2>&1 && break; systemctl start mariadb; sleep 5; done
  if [ -e "$RUN/migrating" ]; then
    packet=$(mysql -N -e "select @@global.max_allowed_packet")
    for s in $SITES; do restore_site "$s" || neither "the dump of $s could not be put back"; echo "$s has its data of before the upgrade"; done
    [ -z "$packet" ] || mysql -e "SET GLOBAL max_allowed_packet=$packet"
  fi
  sync -f "$B"
  { sed -i 's/^DONE=.*/DONE=rolled-back/' "$REC" && { grep -q '^ROLLED_BACK=' "$REC" || echo "ROLLED_BACK=$(date +%Y%m%dT%H%M%S)" >> "$REC"; } && sync "$REC"; } || neither "the record $REC could not be closed"
  systemctl start frappe-bench-redis.target
  for s in $SITES; do asf "bench --site $s clear-cache >/dev/null && bench --site $s clear-website-cache >/dev/null" || true; done
  rm -f -- "$OPEN"; start_services     # nothing between the two: whoever ends this run there leaves a shop closed
  sync -f "$(dirname "$OPEN")"
  nice rm -rf -- "$KEEP" "$KEEP.failed"
  wait_for_web || { echo "UPGRADE-FAILED: $why. The release of before is back, whole, with its data, but web did not answer ping within 400s: it is the web service to look at"; exit 0; }
  echo "UPGRADE-BACK: $why. The release of before runs again, with the data it had at the stop$stays"
  exit 0
fi

# Every site of the bench, the default one first: a hub carries its fleet site next to the
# demo site, and a site left behind answers 500 once the code expects a table it never got.
SITES=$SITE
for d in "$B"/sites/*/; do
  s=$(basename "$d"); [ -f "$d/site_config.json" ] && [ "$s" != "$SITE" ] && SITES="$SITES $s"
done
! under_way || fail "an upgrade is open here ($OPEN) and its way back did not end. Run it first: systemctl start $RETURN_UNIT. Nothing was touched"
systemctl is-enabled --quiet "$RETURN_UNIT" 2>/dev/null || fail "this box has no $RETURN_UNIT, which puts a bench back after a power cut. The erpnext role installs it: fleet runrole ID erpnext --tags upgrade-return. Nothing was touched"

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

# A site whose database holds no tables has nothing to upgrade: a backup of it would be a
# backup of nothing, and a migrate would build an empty site. (This is what a rollback leaves
# when it dropped the database and stopped before putting it back.) Read from the database
# itself, not from a note of an earlier run.
dbn=$(python3 -c "import json;print(json.load(open('$B/sites/$SITE/site_config.json')).get('db_name',''))" 2>/dev/null)
if [ -n "$dbn" ] && [ "$(mysql -N -e "select count(*) from information_schema.tables where table_schema='$dbn'" 2>/dev/null | awk 'NF{l=$1} END{print l}')" = 0 ]; then
  fail "the site's database ($dbn) holds no tables, so there is nothing to upgrade. If a rollback dropped it and stopped, run that rollback again (it says what it needs). Nothing was touched"
fi
# A rollback with a restore that began and did not end: the code and the database may not
# belong together, and the database may be a piece of one. An upgrade over that would record
# the mixture as a place to return to. The way out destroys nothing unasked: that rollback, run
# again, holds what is in the database before it replaces anything.
if [ -r "$REC" ] && grep -q '^ROLLBACK_STARTED=' "$REC" && ! grep -q '^ROLLED_BACK=' "$REC"; then
  fail "a rollback with a restore began here ($(sed -n 's/^ROLLBACK_STARTED=//p' "$REC" | tail -n 1)) and did not end. Run that rollback again first. Nothing was touched"
fi

step "python, uv and the bench command"
CUT=""     # the last run, when it changed uv and bench and ended before it moved an app
if [ -r "$REC" ] && grep -q '^TOOLS_IN=' "$REC" && grep -q '^DONE=0$' "$REC" && ! grep -q '^CHANGED=1$' "$REC"; then
  CUT=$(sed -n 's/^STAMP=//p' "$REC" | tail -n 1)
  if [ "${PREFLIGHT_ONLY:-0}" = 1 ]; then echo "the upgrade begun $CUT was cut short while it changed uv and bench: an upgrade first puts back the ones it held"
  else
    tools_back "$REC" || fail "the upgrade begun $CUT was cut short while it changed uv and bench, and the ones it held could not be put back: $(sed -n 's/^TOOLS_HELD=//p' "$REC" | tail -n 1). Nothing was stopped, but a worker that restarts needs bench"
    echo "the upgrade begun $CUT was cut short while it changed uv and bench: the ones it held are back"
  fi
fi
if [ -r "$REC" ] && grep -q '^NODE_HELD=' "$REC" && grep -q '^DONE=0$' "$REC" && ! grep -q '^CHANGED=1$' "$REC"; then     # the same for Node.js
  was=$(sed -n 's/^PREV_NODE=//p' "$REC" | tail -n 1); cut="the upgrade begun $(sed -n 's/^STAMP=//p' "$REC" | tail -n 1) was cut short once it changed Node.js"
  if [ "$(node_version)" = "$was" ]; then :
  elif [ "${PREFLIGHT_ONLY:-0}" = 1 ]; then echo "$cut: an upgrade first puts back the one it held"
  elif node_back "$REC"; then echo "$cut: Node.js $was is back"
  else echo "WARNING: $cut, and the one it held could not be put back: Node.js stays at $(node_version)"; fi
fi
PREV_PYTHON=$(python_version); PREV_UV=$(uv_version); PREV_BENCH=$(bench_version)
MOVES=""; NEW_PYTHON=0; NEW_UV=0; NEW_BENCH=""
PY_LINE=$(readlink "$B/env/bin/python" 2>/dev/null); PY_LINE=${PY_LINE%/bin/*}
if ! [[ "$(basename "$PY_LINE")" =~ ^cpython-${PYTHON_RELEASE%.*}-linux- ]] || [ ! -L "$PY_LINE" ]; then
  echo "Python ${PREV_PYTHON:-?}: kept, as env/ does not run the folder of the Python ${PYTHON_RELEASE%.*} line"
elif [ -z "$PREV_PYTHON" ]; then
  fail "env/bin/python does not run. Nothing was stopped"
elif older "$PREV_PYTHON" "$PYTHON_RELEASE"; then
  NEW_PYTHON=1; MOVES="Python $PREV_PYTHON -> $PYTHON_RELEASE"; echo "$MOVES"
else
  echo "Python $PREV_PYTHON: kept"
fi
VENVS=$(readlink -f "$(val 'echo "$HOME"')/.local/bin/bench" 2>/dev/null)
case "$VENVS" in */venvs/frappe-bench/bin/bench) VENVS=${VENVS%/frappe-bench/bin/bench};; *) VENVS="";; esac
if [ -z "$VENVS" ] || [ ! -d "$VENVS/uv" ]; then
  echo "uv ${PREV_UV:-?} and bench ${PREV_BENCH:-?}: kept, as pipx did not install them"
else
  [ -n "$PREV_BENCH" ] || [ -n "$CUT" ] || fail "the bench command does not run, so nothing here can be backed up. Nothing was stopped"
  if [ -z "$PREV_UV" ] || older "$PREV_UV" "$UV_RELEASE"; then
    NEW_UV=1; m="uv ${PREV_UV:-(it does not run)} -> $UV_RELEASE"; MOVES="${MOVES:+$MOVES, }$m"; echo "$m"
  else echo "uv $PREV_UV: kept"; fi
  # shellcheck disable=SC2086  # the list is words
  has=$(asf "$VENVS/frappe-bench/bin/python -c 'import sys
from importlib.metadata import PackageNotFoundError, version
for p in sys.argv[1:]:
    try: print(p, version(p.split(\"==\")[0]))
    except PackageNotFoundError: print(p, \"none\")'" $BENCH_PACKAGES)
  while read -r p v; do
    [[ "$p" == *==* ]] || continue
    [ "$v" = none ] || older "$v" "${p#*==}" || continue
    NEW_BENCH="$NEW_BENCH $p"; echo "bench: ${p%%==*} $v -> ${p#*==}"
  done <<<"$has"
  case "$NEW_BENCH" in
    "") echo "bench $PREV_BENCH: kept";;
    *" frappe-bench=="*) MOVES="${MOVES:+$MOVES, }bench ${PREV_BENCH:-(it does not run)} -> $BENCH_RELEASE";;
    *) MOVES="${MOVES:+$MOVES, }packages of bench $PREV_BENCH";;
  esac
fi

room || fail "there is no room to keep the running release beside the new one. Nothing was touched"
UNDUMPED=$(dumpable) || fail "$UNDUMPED, so its data could not be put back. Nothing was touched"
answers=$(code_of 8000 "$SITE" /api/method/ping)
[ "$answers" = 200 ] || [ "${DOWN_OK:-0}" = 1 ] || fail "the site does not answer now (ping $answers), so nothing could tell whether the new release works. Put it right first, or run this by hand with DOWN_OK=1. Nothing was touched"
! (exec 3<>"/dev/tcp/127.0.0.1/$TRY_PORT") 2>/dev/null || fail "something answers on port $TRY_PORT already, where the new release is tried before it opens (TRY_PORT names another). Nothing was touched"
[ -n "$SELF" ] && bash -n <<<"$SELF" || fail "this script cannot be read whole from $0, and the way back needs a copy of it. Nothing was touched"

# PREFLIGHT_ONLY=1: run every check that can refuse the upgrade, change nothing, exit.
if [ "${PREFLIGHT_ONLY:-0}" != 1 ]; then
  step "backup (db + files)"
  declare -A was=()
  for f in "$B/sites/$SITE/private/backups"/*; do was["$f"]=1; done
  asf "bench --site $SITE backup --with-files" || fail "backup"
  # Record what this upgrade starts from, for bench-rollback.sh: the backup just taken and
  # the commit each app runs now. Written before anything changes.
  bk=$B/sites/$SITE/private/backups; stamp=$(date +%Y%m%dT%H%M%S)
  # this run's own set: the files the backup wrote now, not the newest by date in the folder
  db=""; pub=""; priv=""
  for f in "$bk"/*; do
    [ -e "$f" ] && [ -z "${was[$f]:-}" ] || continue
    case "$f" in
      *-database*.sql.gz) db=$f;;
      *-private-files*.tar) priv=$f;;
      *-files*.tar) pub=$f;;
    esac
  done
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
  # The record of this run: where it starts and what it holds. It is written once, beside the
  # backup it names, and no later run rewrites it: an earlier state is never lost to a later
  # attempt. $REC is a link to the newest. The rollback returns to one record, the last by
  # default, and a person chooses another when the last is no place to return to.
  #
  # One thing is said about the start, for that person: whether the run before this one left
  # the box whole. It did not if it changed the box and neither finished nor was rolled back,
  # or if a rollback began after it and did not end, or went back with the code alone. Then
  # the commits and the backup recorded here may not belong together, and the rollback will
  # not return here with a restore.
  after=""
  if [ -r "$REC" ]; then
    pdone=$(sed -n 's/^DONE=//p' "$REC" | tail -n 1); pstamp=$(sed -n 's/^STAMP=//p' "$REC" | tail -n 1)
    if grep -q '^ROLLED_BACK=' "$REC"; then
      :   # its backup went back, code and data together: a whole box, whatever was tried before that
    elif grep -q '^CODE_ONLY_ROLLBACK=' "$REC"; then
      after="a rollback of the code alone on $(sed -n 's/^CODE_ONLY_ROLLBACK=//p' "$REC" | tail -n 1)"
    elif [ "$pdone" = 0 ] && grep -q '^CHANGED=1$' "$REC" && ! grep -q '^MIGRATE_DONE=1$' "$REC"; then
      after="the upgrade begun $pstamp, which changed the box and did not finish"
    elif [ "$pdone" != 1 ] && grep -q '^STARTED_AFTER=' "$REC"; then
      after=$(sed -n 's/^STARTED_AFTER="\(.*\)"$/\1/p' "$REC" | tail -n 1)   # a run that started on a mixed state and changed nothing left it mixed
    fi
    [ -z "$after" ] || echo "this run starts after $after: its record says so, and the rollback will not return to it with a restore"
  fi
  # A record left by the version before this one is a plain file: it is kept as the oldest run, not written over.
  if [ -f "$REC" ] && [ ! -L "$REC" ]; then install -d -m 0700 "$HOLD/00000000T000000" && mv "$REC" "$HOLD/00000000T000000/record.env"; fi
  rec=$hold/record.env
  packages env/bin/python > "$hold/packages.before" && [ -s "$hold/packages.before" ] || fail "the Python packages in use could not be listed for the rollback. Nothing was stopped"
  {
    echo "STAMP=$stamp"; echo "SITE=$SITE"
    echo "DB_BACKUP=$db"; echo "FILES_BACKUP=$pub"; echo "PRIVATE_BACKUP=$priv"
    printf 'PREV_HEADS="%s"\n' "$heads"
    echo "RELEASE=$([ -n "$MANIFEST" ] && awk -F= '$1=="release"{print $2}' "$MANIFEST")"
    echo "PREV_PYTHON=$PREV_PYTHON"; echo "PREV_UV=$PREV_UV"; echo "PREV_BENCH=$PREV_BENCH"
    echo "PACKAGES_HELD=$hold/packages.before"
    echo "DONE=0"; [ -z "$after" ] || printf 'STARTED_AFTER="%s"\n' "$after"
  } > "$rec" && chmod 600 "$rec" && ln -sfn "$rec" "$REC" || fail "could not write the record $rec"
  # History is kept until an upgrade ends well: every set older than the newest earlier run
  # that reached UPGRADE-OK goes, and nothing else. While upgrades keep failing nothing is
  # pruned (a set is a few megabytes, and some fifty more when it holds a uv and a bench), so
  # the last state known to work stays on disk.
  sets=("$HOLD"/*/); newest_ok=""
  for ((i = ${#sets[@]} - 1; i >= 0; i--)); do
    d=${sets[i]%/}; [ "$d" = "$hold" ] && continue
    if grep -qs '^DONE=1$' "$d/record.env" && ! grep -qs '^STARTED_AFTER=' "$d/record.env"; then newest_ok=$d; break; fi   # ended well, and from a whole start
  done
  if [ -n "$newest_ok" ]; then
    for d in "${sets[@]}"; do d=${d%/}; [ "$d" != "$hold" ] && [[ "$d" < "$newest_ok" ]] && rm -rf -- "$d"; done   # never this run's own set, whatever the clock says
  fi
  echo "rollback state recorded in $rec (backup held beside it)"
fi

# A fetch by date can leave a shallow clone with boundary marks for commits it never received, and
# git stops the next deepening on one of them ("error in object: unshallow"). A repack drops those
# marks and keeps the others.
deepen() {   # app since source branch
  asf "git -C apps/$1 repack -dq; git -C apps/$1 fetch -q --shallow-since=$2 $3 $4"
}

# A copy deployed from its fork sits on the fork's sync merge, which upstream's history does not
# hold. It moves to upstream's commit only when it adds nothing to what it shares with the target:
# its files are exactly those of the merge base of the deployed commit and the target. A revert or
# any other change of the fork's or the box's own makes them differ. A shallow clone first fetches
# the fork's and upstream's histories a year back; a merge base still not found is a no, and no
# stops the run.
adds_nothing() {   # app target upstream-source branch fork-source
  local a=$1 target=$2 src=$3 br=$4 fork=$5 base since
  base=$(val "git -C apps/$a merge-base HEAD $target")
  if ! [[ "$base" =~ ^[0-9a-f]{40}$ ]] && [ "$(val "git -C apps/$a rev-parse --is-shallow-repository")" = true ]; then
    since=$(date -u -d "@$(( $(val "git -C apps/$a log -1 --format=%ct HEAD") - 31536000 ))" +%FT%TZ)
    [ -z "$fork" ] || deepen "$a" "$since" "$fork" "$br" || echo "$a: the fork's history could not be fetched"
    deepen "$a" "$since" "$src" "$br" || echo "$a: upstream's history could not be fetched"
    base=$(val "git -C apps/$a merge-base HEAD $target")
  fi
  [[ "$base" =~ ^[0-9a-f]{40}$ ]] || { echo "$a: no merge base with the target in reach"; return 1; }
  asf "git -C apps/$a diff --quiet $base HEAD --"
}

shown() { sed -E 's#//[^/@]*@#//#' <<<"$1"; }   # an address as the log may show it: no credentials

step "fetch fork heads"
declare -A TARGET BRANCH_OF MOVE FORK_URL DETACHED
for a in $APPS; do
  owner=${APP_OWNER[$a]:-$FORK_OWNER}
  remote=$(asf "git -C apps/$a remote -v" | awk -v o="[/:]$owner/" '$2 ~ o && /fetch/ {print $1; exit}')
  if [ -z "$remote" ] && [ "$owner" != "$FORK_OWNER" ]; then
    # a copy still cloned from its fork: the fork's address with the owner changed, fetched as an
    # address (no remote is added, so a preflight changes nothing)
    fork_url=$(asf "git -C apps/$a remote -v" | awk -v o="[/:]$FORK_OWNER/" '$2 ~ o && /fetch/ {print $2; exit}')
    if [ -n "$fork_url" ]; then
      FORK_URL[$a]=$fork_url
      remote=$(sed -E "s#([/:])$FORK_OWNER/#\\1$owner/#" <<<"$fork_url")
      echo "$a: taken from its upstream, $(shown "$remote")"
    fi
  fi
  [ -n "$remote" ] || fail "$a: no remote pointing at $owner"
  branch=$(val "git -C apps/$a rev-parse --abbrev-ref HEAD")
  [ "$branch" = HEAD ] && DETACHED[$a]=1
  [ -n "$branch" ] && [ "$branch" != HEAD ] || branch=develop
  BRANCH_OF[$a]=$branch
  if [ "$(val "git -C apps/$a rev-parse --is-shallow-repository")" = true ]; then
    # depth-1 clone (bench get-app): deepen to just before the deployed commit so the
    # ancestry check and the fast-forward below can see how the two commits relate
    since=$(date -u -d "@$(( $(val "git -C apps/$a log -1 --format=%ct HEAD") - 172800 ))" +%FT%TZ)
    deepen "$a" "$since" "$remote" "$branch" || fail "$a: fetch (deepening shallow clone)"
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
    # (a release captured before a copy was taken from upstream names the fork's commit: the fork is asked too)
    asf "git -C apps/$a cat-file -e $pin^{commit}" 2>/dev/null || asf "git -C apps/$a fetch -q $remote $pin" \
      || { [ -n "${FORK_URL[$a]:-}" ] && asf "git -C apps/$a fetch -q ${FORK_URL[$a]} $pin"; } \
      || fail "$a: manifest commit ${pin:0:10} is not on $(shown "$remote")${FORK_URL[$a]:+ nor on the fork}"
    TARGET[$a]=$pin
    printf '%-9s release %s = %s\n' "$a" "$(awk -F= '$1=="release"{print $2}' "$MANIFEST")" "${pin:0:10}"
  else
    printf '%-9s %s/%s = %s\n' "$a" "$(shown "$remote")" "$branch" "${TARGET[$a]:0:10}"
  fi
  # only disposable drift may be discarded (generated types, lockfiles); anything else stops the run
  dirty=$(asf "git -C apps/$a status --porcelain --untracked-files=no" | grep -v -E "^[[:space:]]*\$|yarn\.lock\$|\.d\.ts\$|package-lock\.json\$${ALLOW_DISCARD:+|$ALLOW_DISCARD}" || true)
  [ -z "$dirty" ] || fail "$a has local changes that are not disposable:
$dirty"
  if ! asf "git -C apps/$a merge-base --is-ancestor HEAD ${TARGET[$a]}"; then
    if [ -z "${APP_OWNER[$a]:-}" ]; then
      fail "$a: target commit is not a fast-forward of the deployed commit (the box is ahead of the release or diverged; going back is bench-rollback.sh)"
    elif [ -n "${DETACHED[$a]:-}" ]; then
      fail "$a: follows its upstream, but the clone is on a detached HEAD; a move off the deployed commit is made by hand"
    elif adds_nothing "$a" "${TARGET[$a]}" "$remote" "$branch" "${FORK_URL[$a]:-}"; then
      MOVE[$a]=switch
      echo "$a: the deployed commit adds nothing to what it shares with the target; it moves to upstream's commit"
    elif asf "git -C apps/$a merge-base --is-ancestor ${TARGET[$a]} HEAD"; then
      fail "$a: the box is ahead of the release (installed from a newer commit); going back to the release is a code-only rollback"
    else
      fail "$a: follows its upstream, and the deployed commit is not one the target contains nor one that adds nothing to it (a change of the fork or of this box, or a merge base out of reach); it is not moved"
    fi
  fi
done

# Python, uv and bench are downloaded whole into a folder of their own, and tried there, while the
# site runs on the old ones. A download that fails, a bench that does not reach the site, or a
# Python that cannot load an app the old one loads, stops the run here with nothing touched.
# Putting these three in place needs no network after this.
STAGE_IN=${STAGE_IN:-/var/tmp}; APT_SOURCES=${APT_SOURCES:-/etc/apt/sources.list.d}   # tests only: other folders
unloaded() {   # python environment: what that Python cannot load, with that environment's packages, of the apps and of what the web service runs
  asf "$1 -B -c 'import glob, site, sys
for d in glob.glob(sys.argv[1] + \"/lib/python3*/site-packages\"): site.addsitedir(d)
for a in sys.argv[2:]:
    try: __import__(a)
    except BaseException as e: print(\"cannot load\", a, type(e).__name__)
print(\"tried\")' $2 $APPS frappe.app gunicorn.app.wsgiapp" 2>/dev/null | grep -E '^(cannot load|tried)' | sort
}
stage() {   # the bench user's folder for what is tried
  [ -z "$STAGE" ] || return 0
  STAGE=$(val "mktemp -d $STAGE_IN/bench-tools.XXXXXX")
  [[ "$STAGE" == "$STAGE_IN"/bench-tools.?????? ]] || { STAGE=""; fail "no temporary folder under $STAGE_IN for the downloads"; }
}
PIPQ="-q --disable-pip-version-check --no-deps"   # each environment's own pip: 'pipx runpip' may first upgrade the pip that all of them share
UV=uv
# what a run cut short left there
[ "${PREFLIGHT_ONLY:-0}" = 1 ] || find "$STAGE_IN" -maxdepth 1 -type d \( -name 'bench-tools.??????' -o -name 'bench-ahead.??????' \) -user "$U" -mmin +1440 -exec rm -rf -- {} +
[ "${PREFLIGHT_ONLY:-0}" = 1 ] || find "$STAGE_IN" -maxdepth 1 -type d -name 'bench-node.??????' -user root -mmin +1440 -exec rm -rf -- {} +
if [ -n "$MOVES" ]; then
  step "download $MOVES"
  stage
  kept="The one in use stays, and nothing was stopped"
  if [ "$NEW_UV" = 1 ]; then
    asf "$VENVS/uv/bin/python -m pip wheel $PIPQ --no-cache-dir -w $STAGE/wheels uv==$UV_RELEASE \
      && $VENVS/uv/bin/python -m pip install $PIPQ --no-index --find-links $STAGE/wheels --target $STAGE/uv uv==$UV_RELEASE \
      && $STAGE/uv/bin/uv --version" || fail "uv $UV_RELEASE could not be downloaded. $kept"
    UV=$STAGE/uv/bin/uv
  fi
  if [ -n "$NEW_BENCH" ]; then
    asf "$VENVS/frappe-bench/bin/python -m pip wheel $PIPQ --no-cache-dir -w $STAGE/wheels $NEW_BENCH" || fail "the bench command's packages could not be downloaded. $kept"
    # the new bench, in a copy of the environment of the old one, down to the site
    try=$STAGE/try/frappe-bench
    asf "mkdir $STAGE/try && cp -a $VENVS/frappe-bench $try && $try/bin/python -m pip install $PIPQ --no-index --find-links $STAGE/wheels $NEW_BENCH \
      && $try/bin/python -m pip check && $try/bin/python $try/bin/bench --site $SITE list-apps >/dev/null" || fail "bench $BENCH_RELEASE was downloaded and does not work here. $kept"
  fi
  if [ "$NEW_PYTHON" = 1 ]; then
    asf "UV_CACHE_DIR=$STAGE/uv-cache UV_PYTHON_INSTALL_BIN=0 UV_PYTHON_CACHE_DIR=$STAGE/python-cache $UV python install --install-dir $STAGE/python $PYTHON_RELEASE" \
      || fail "Python $PYTHON_RELEASE could not be downloaded. $kept"
    old=$(unloaded env/bin/python env); new=$(unloaded "$STAGE/python/$(basename "$PY_LINE")/bin/python${PYTHON_RELEASE%.*}" env)
    [[ "$old" == *tried* ]] || fail "the Python in use, $PREV_PYTHON, could not be asked what it loads. $kept"
    [[ "$new" == *tried* ]] || fail "Python $PYTHON_RELEASE does not run here. $kept"
    worse=$(comm -13 <(echo "$old") <(echo "$new"))
    [ -z "$worse" ] || fail "Python $PYTHON_RELEASE cannot load what the one in use does. $kept:
$worse"
  fi
  rm -rf -- "$STAGE/try" "$STAGE/python"     # tried: the room they take is for the real ones
  echo "downloaded and tried"
fi

# Node.js runs the realtime service and every asset build. The newer release runs that service on a
# port of its own first. When it doesn't answer there, or when the one in use can no longer be had
# for the way back, Node.js stays where it is: the new apps run on it as well.
step "Node.js"
NODE_WAS=$(node_version); NODE_NEW=""; NODE_AHEAD=""
if [[ "$NODE_WAS" != *nodesource* ]]; then echo "Node.js ${NODE_WAS:-(no package)}: kept, as it is not a package of NodeSource's"
else
  # its own lists alone, so that no other repository can hold this up
  lists=$(find "$APT_SOURCES" -name 'nodesource.sources' -o -name 'nodesource.list' 2>/dev/null | head -n 1)
  apt-get -q -o DPkg::Lock::Timeout=120 -o Dir::Etc::sourcelist="$lists" -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0 update >/dev/null 2>&1 \
    || echo "WARNING: NodeSource's list of releases could not be read again, so this goes by the one read before"
  NODE_NEW=$(apt-cache policy nodejs | awk '/Candidate:/{print $2}')
  if [ "${NODE_NEW%%.*}" != "${NODE_WAS%%.*}" ] || ! dpkg --compare-versions "$NODE_NEW" gt "$NODE_WAS"; then
    echo "Node.js $NODE_WAS: kept, the newest of its line here"; NODE_NEW=""
  else
    DEBS=$(mktemp -d "$STAGE_IN/bench-node.XXXXXX") && deb() { echo "$DEBS/nodejs_$1_$(dpkg --print-architecture).deb"; }
    if ! (cd "$DEBS" && apt-get -q download "nodejs=$NODE_NEW" "nodejs=$NODE_WAS") || [ ! -s "$(deb "$NODE_NEW")" ] || [ ! -s "$(deb "$NODE_WAS")" ]; then
      echo "WARNING: Node.js $NODE_WAS: kept, as it and $NODE_NEW could not both be downloaded"; NODE_NEW=""
    else
      stage
      dpkg-deb --fsys-tarfile "$(deb "$NODE_NEW")" | asf "mkdir $STAGE/node && tar -x -C $STAGE/node ./usr/bin/node" && NODE_AHEAD=$STAGE/node/usr/bin
      if [ "$(code_of "$REALTIME_PORT" "$SITE" "/$REALTIME")" = 200 ] && ! realtime "$NODE_AHEAD/"; then
        echo "WARNING: Node.js $NODE_WAS: kept, as the realtime service does not answer on $NODE_NEW"; NODE_NEW=""; NODE_AHEAD=""
      else
        MOVES="${MOVES:+$MOVES, }Node.js ${NODE_WAS%%-*} -> ${NODE_NEW%%-*}"; echo "Node.js $NODE_WAS -> $NODE_NEW: downloaded, and the realtime service answers on it"
      fi
    fi
  fi
fi

chromium_lacks() { ldd "$B"/chromium/*/headless_shell 2>/dev/null | awk '/not found/{print $1}' | sort -u | xargs; }
LACKS=$(chromium_lacks)
[ -z "$LACKS" ] || echo "Chromium lacks libraries that the upgrade installs: $LACKS"

if [ "${PREFLIGHT_ONLY:-0}" = 1 ]; then
  echo "PREFLIGHT-OK: every app fast-forwards cleanly${MOVE[*]:+, and the copies that add nothing move to the upstream commit}; ${MOVES:+to move with them: $MOVES; }nothing was changed"
  exit 0
fi

# The new release's packages are fetched into the bench user's caches while the site runs on, in a
# copy of the new code that is thrown away. So a line that fails, fails here. The environment made
# there holds the newest packages that the apps accept: it is tried, and env/ gets the same ones
# after the stop. (bench itself moves only what an app asks for in a newer release.) Of the lock
# files, only those that change are followed. All of it goes through the uv that serves after the stop,
# since one release of uv doesn't find what another fetched.
EVERY=$(tr "\n" " " < "$B/sites/apps.txt" 2>/dev/null)     # APPS can name a few, and env/ serves them all
for a in $APPS; do [[ " $EVERY " == *" $a "* ]] || EVERY="$EVERY $a"; done
clashes() { asf "$UV pip check --python $AHEAD/env/bin/python" 2>&1 | grep -c '^The package'; }
choose() {   # what to install in the environment in $AHEAD: 1 when no releases fit together, 2 when uv could not find out
  local said ended
  said=$(asf "cd $AHEAD/frappe && $UV pip install --quiet $* --python $AHEAD/env/bin/python" 2>&1); ended=$?
  [ -z "$said" ] || echo "$said"
  [ "$ended" != 0 ] || return 0
  [[ "$said" != *"No solution found"* && "$said" != *"conflicting URLs"* ]] || return 1
  return 2
}
newest_packages() {   # the environment in $AHEAD, and its list in $hold/packages.new
  local a p n v day old until to="--python $AHEAD/env/bin/python" were fits=1
  local -A now=()
  # The day that counts is the one a named release was captured, so that a bench gets what the hub has run since
  # then, and else today. A package has to be a week old by then: Frappe asks that of its own packages, and names
  # its exceptions in a file that uv reads in Frappe's folder.
  day=$([ -z "$MANIFEST" ] || sed -n 's/^captured=\([0-9]\{4\}-[0-9][0-9]-[0-9][0-9]T[0-9:]\{8\}Z\)$/\1/p' "$MANIFEST"); day=${day:-$(date -u +%FT%TZ)}
  old=$(date -u -d "@$(( $(date -u -d "$day" +%s) - 7 * 86400 ))" +%FT%TZ)
  for until in "$old" "$day"; do
    [ "$until" = "$old" ] || echo "an app asks for a package that is less than a week old: the newest ones of $day"
    asf "rm -rf $AHEAD/env && $UV venv --quiet --python env/bin/python $AHEAD/env" || return 1
    choose --exclude-newer "$until" "$*"; fits=$?
    [ "$fits" = 1 ] || break
    # two apps can ask for different releases of one package: bench installs them one by one then, and the last one wins
    echo "the apps do not agree on every package: one by one, as bench does"
    choose --no-deps --exclude-newer "$until" "$*"; fits=$?
    for a in $EVERY; do [ "$fits" != 0 ] || { choose --exclude-newer "$until" -e "$AHEAD/$a"; fits=$?; }; done
    [ "$fits" = 1 ] || break
  done
  [ "$fits" = 0 ] || return 1
  # one that the bench has in a newer release already stays, where the apps accept it
  while IFS= read -r p; do [[ "$p" != *==* ]] || now[${p%%==*}]=${p#*==}; done < "$hold/packages.before"
  while IFS= read -r p; do
    n=${p%%==*}; v=${p#*==}
    [[ "$p" == *==* ]] && older "$v" "${now[$n]:-}" || continue
    were=$(clashes)
    if asf "$UV pip install --quiet --no-deps $n==${now[$n]} $to" && [ "$(clashes)" -le "$were" ]; then echo "$n ${now[$n]}: kept, newer than the release's $v"
    else asf "$UV pip install --quiet --no-deps $p $to" || return 1; fi
  done < <(packages "$AHEAD/env/bin/python")
  packages "$AHEAD/env/bin/python" > "$hold/packages.new" && [ -s "$hold/packages.new" ]
}
say_packages() {   # what moves, a line each
  local moves
  moves=$(comm -13 <(sort "$hold/packages.before") <(sort "$hold/packages.new") | while IFS= read -r p; do
    v=$(grep -E "^${p%%[ =]*}(==| @ )" "$hold/packages.before" | sed -E 's/^[^ =]+(==| @ )//'); echo "  ${p%%[ =]*} ${v:-(new)} -> $(sed -E 's/^[^ =]+(==| @ )//' <<<"$p")"; done)
  echo "Python packages that move: $(grep -c . <<<"$moves")"; [ -z "$moves" ] || echo "$moves"
}
fetch_ahead() {
  local a lock get old new of=()
  AHEAD=$(val "mktemp -d $STAGE_IN/bench-ahead.XXXXXX"); [[ "$AHEAD" == "$STAGE_IN"/bench-ahead.?????? ]] || { AHEAD=""; return 1; }
  for a in $EVERY; do
    asf "mkdir -p $AHEAD/$a && git -C apps/$a archive ${TARGET[$a]:-HEAD} | tar -x -C $AHEAD/$a" || return 1
    of+=("-e $AHEAD/$a")
  done
  newest_packages "${of[*]}" || return 1
  old=$(unloaded env/bin/python env); new=$(unloaded "$AHEAD/env/bin/python" "$AHEAD/env")
  [[ "$new" == *tried* ]] || fail "the new release could not be tried with its packages. Nothing was stopped"
  new=$(comm -13 <(echo "$old") <(echo "$new") | grep -v '^tried')
  [ -z "$new" ] || fail "the new release does not load with its packages. Nothing was stopped:
$new"
  say_packages
  for a in $APPS; do
    for lock in $(asf "git -C apps/$a diff --name-only HEAD ${TARGET[$a]} -- '*yarn.lock' '*pnpm-lock.yaml'"); do
      [ -e "$AHEAD/$a/$lock" ] || continue
      echo "$a: $lock"
      case "$lock" in *pnpm-lock.yaml) get="pnpm fetch --silent";; *) get="yarn install --silent --ignore-scripts --non-interactive";; esac
      asf "cd $AHEAD/$a/$(dirname "$lock") && ${NODE_AHEAD:+PATH=$NODE_AHEAD:\$PATH }CYPRESS_INSTALL_BINARY=0 $get" || return 1
    done
    asf "rm -rf $AHEAD/$a"
  done
  asf "rm -rf $AHEAD"; AHEAD=""
}
step "fetch the packages of the new release (the site runs on)"
fetch_ahead || fail "the packages of the new release could not be fetched. Nothing was stopped"

step "keep the running release (the site runs on)"
room || fail "there is no room any more to keep the running release beside the new one. Nothing was stopped"
keep_release || { rm -rf -- "$KEEP.part"; fail "the running release could not be copied to $KEEP. Nothing was stopped"; }
echo "kept in $KEEP: $(du -sh "$KEEP" | cut -f 1)"
PAGES_BEFORE=$(pages 8000); echo "$PAGES_BEFORE"
REALTIME_BEFORE=$(code_of "$REALTIME_PORT" "$SITE" "/$REALTIME")

new_tools() {
  local p set_version
  # pipx keeps the version it installed in a file of its own, which 'pipx list' reads
  set_version='import json, sys
d = json.load(open(sys.argv[1])); d["main_package"]["package_version"] = sys.argv[2]; json.dump(d, open(sys.argv[1], "w"), indent=4)'
  if [ "$NEW_UV" = 1 ]; then
    asf "$VENVS/uv/bin/python -m pip install $PIPQ --no-index --find-links $STAGE/wheels uv==$UV_RELEASE && python3 -c '$set_version' $VENVS/uv/pipx_metadata.json $UV_RELEASE" || return 1
    [ "$(uv_version)" = "$UV_RELEASE" ] || return 1
  fi
  if [ -n "$NEW_BENCH" ]; then
    asf "$VENVS/frappe-bench/bin/python -m pip install $PIPQ --no-index --find-links $STAGE/wheels $NEW_BENCH && $VENVS/frappe-bench/bin/python -m pip check" || return 1
    p=$(bench_version); [ -n "$p" ] && ! older "$p" "$BENCH_RELEASE" || return 1
    asf "python3 -c '$set_version' $VENVS/frappe-bench/pipx_metadata.json $p" || return 1
    asf "bench --site $SITE list-apps >/dev/null" || return 1     # through bench to the site, as the workers go
  fi
}
# Frappe prints with Chromium what its own engine leaves out, and downloads it without the system
# libraries it loads (the role installs the same list). Without them only those PDFs fail, so an
# apt that doesn't answer stops nothing. needrestart is held back: it would restart the services.
CHROMIUM_LIBS="libasound2t64 libatk-bridge2.0-0t64 libatk1.0-0t64 libatspi2.0-0t64 libgbm1 libnss3 libxcomposite1 libxdamage1 libxfixes3 libxkbcommon0 libxrandr2"
if [ -n "$LACKS" ]; then
  step "libraries for Chromium (the site runs on)"
  get_libs() { DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 apt-get -q -o DPkg::Lock::Timeout=120 install -y --no-install-recommends $CHROMIUM_LIBS; }
  get_libs || { apt-get -q -o DPkg::Lock::Timeout=120 update && get_libs; } || true
  LACKS=$(chromium_lacks)
  echo "${LACKS:+WARNING: PDFs that need Chromium fail until these are installed: }${LACKS:-all there}"
fi

if [ "$NEW_UV" = 1 ] || [ -n "$NEW_BENCH" ]; then
  step "new uv and bench command (the site runs on)"
  tar -czf "$hold/tools.tgz" -C "$VENVS" uv frappe-bench && gzip -t "$hold/tools.tgz" || fail "the uv and bench in use could not be held for the rollback. They stay, and nothing was stopped"
  # on the disk before the old ones go, so that a power cut cannot take both
  printf 'TOOLS_HELD=%s\nTOOLS_IN=%s\n' "$hold/tools.tgz" "$VENVS" >> "$REC" && sync "$hold/tools.tgz" "$REC" || fail "cannot write to $REC. The uv and bench in use stay, and nothing was stopped"
  SWAPPED=1
  new_tools || fail "the new uv or bench does not work here. Nothing was stopped"
  echo "uv $(uv_version), bench $(bench_version)"
fi

if [ -n "$NODE_NEW" ]; then
  step "Node.js $NODE_NEW (the site runs on)"
  mv "$(deb "$NODE_WAS")" "$hold/" && printf 'PREV_NODE=%s\nNODE_HELD=%s\n' "$NODE_WAS" "$hold/$(basename "$(deb "$NODE_WAS")")" >> "$REC" && sync "$hold"/nodejs_*.deb "$REC" || fail "the Node.js in use could not be held for the way back. It stays, and nothing was stopped"
  NODE_SWAPPED=1
  if ! put_node "$(deb "$NODE_NEW")" 300 || [ "$(node_version)" != "$NODE_NEW" ]; then     # an apt that is busy, most often: the new apps run on the old one as well
    node_back "$REC" || fail "Node.js $NODE_NEW could not be put in place, nor the one in use put back. Nothing was stopped"
    sed -i --follow-symlinks '/^PREV_NODE=/d; /^NODE_HELD=/d' "$REC"; rm -f -- "$hold"/nodejs_*.deb
    echo "WARNING: Node.js $NODE_WAS: kept, as $NODE_NEW could not be put in place"
  fi
fi

# However this run ends, killed for want of memory or by hand, its lock is free then. The guard has it next: it starts the way back
# if the upgrade is still open, and else the services, which a run that ends well has started already.
guard() {
  systemd-run --quiet --collect --unit="bench-upgrade-guard-$stamp" /bin/bash -c \
    'flock "$1" true; if [ -e "$2" ] || [ -e "$4" ]; then systemctl start "$3"; else systemctl start frappe-bench-redis.target frappe-bench-web.target frappe-bench-workers.target; fi' \
    guard "$LOCK" "$OPEN" "$RETURN_UNIT" "$TRYING" 9>&-
}
# The upgrade opens here. All that the way back needs is written down first, then said to be open in
# one move, on the disk before anything stops.
{
  printf '%s=%q\n' B "$B" U "$U" SITE "$SITE" SITES "$SITES" STAMP "$stamp" REC "$rec" KEEP "$KEEP" LOG "$LOG" \
    PY_LINE "$PY_LINE" WAS_PYTHON "$(readlink "$PY_LINE" 2>/dev/null)" PAGES_BEFORE "$PAGES_BEFORE"
} > "$hold/return.env" && printf '%s\n' "$SELF" > "$hold/bench-upgrade.sh" && mkdir "$hold/sites" && settings "$B/sites" "$hold/sites" && sync -f "$hold" \
  && printf 'RUN=%q\n' "$hold" > "$OPEN.part" && sync "$OPEN.part" && OPENED=1 && mv -T "$OPEN.part" "$OPEN" && sync -f "$OPEN" && guard || { OPENED=0; rm -f -- "$OPEN"; fail "the upgrade could not be opened in $OPEN. Nothing was stopped"; }
SWAPPED=0; NODE_SWAPPED=0     # the way back has them from here
step "stop web + workers (redis stays up)"
systemctl stop frappe-bench-web.target frappe-bench-workers.target
systemctl stop frappe-bench-frappe-web.service frappe-bench-node-socketio.service 'frappe-bench-frappe-*-worker@*.service' 2>/dev/null

step "dump every site"
for s in $SITES; do dump_site "$s" || fail "$s could not be dumped"; done
# a return by hand later on takes this dump: the backup was made while the shop still sold
[ ! -f "$REC" ] || sed -i --follow-symlinks "s#^DB_BACKUP=.*#DB_BACKUP=$hold/sites/$SITE/database.sql.gz#" "$REC" || echo "WARNING: $REC still names the backup made before the stop"

# The newer Python goes in with nothing running on the old one, from the archive downloaded above.
if [ "$NEW_PYTHON" = 1 ]; then
  step "Python $PYTHON_RELEASE"
  asf "UV_OFFLINE=1 UV_CACHE_DIR=$STAGE/uv-cache UV_PYTHON_INSTALL_BIN=0 UV_PYTHON_CACHE_DIR=$STAGE/python-cache $UV python install --install-dir $(dirname "$PY_LINE") $PYTHON_RELEASE"
  [ "$(python_version)" = "$PYTHON_RELEASE" ] || fail "Python $PYTHON_RELEASE could not be put in place, and no app was touched"
  echo "the env runs Python $(python_version)"
fi

[ ! -f "$REC" ] || echo "CHANGED=1" >> "$REC"     # from here this run changes the apps and the data; one that failed before this line left them as they were
step "fast-forward apps"
for a in $APPS; do
  if [ "${MOVE[$a]:-}" = switch ]; then
    asf "git -C apps/$a checkout -q -- . && git -C apps/$a checkout -q -B ${BRANCH_OF[$a]} ${TARGET[$a]}" || fail "$a: move to upstream's commit"
  else
    asf "git -C apps/$a checkout -q -- . && git -C apps/$a merge -q --ff-only ${TARGET[$a]}" || fail "$a: fast-forward"
  fi
  printf '%-9s -> %s\n' "$a" "$(val "git -C apps/$a log -1 --format='%h %cd' --date=short")"
done

step "python + node requirements"
# From what was fetched ahead, so a line that fails now costs nothing and no newer package slips in; else from the network.
# Cypress is a test browser, some 230 MB a release.
yarn_from_cache
asf "UV_OFFLINE=1 CYPRESS_INSTALL_BINARY=0 bench setup requirements" || { echo "not all of it was fetched ahead: asking the network"; yarn_from_network; asf "CYPRESS_INSTALL_BINARY=0 bench setup requirements"; } || fail "setup requirements"
# bench leaves a package that still fits where it is: env/ gets the ones that were tried
asf "UV_OFFLINE=1 uv pip install --quiet --no-deps -r - --python env/bin/python" < "$hold/packages.new" || asf "uv pip install --quiet --no-deps -r - --python env/bin/python" < "$hold/packages.new" || fail "the newest packages"
# A box can carry an app the release manifest does not name (the hub's fleet_ops): the
# requirements step can drop its editable install from the env. Put back any app
# the env can no longer import before anything runs against it.
for a in $APPS; do
  asf "env/bin/python -c 'import $a'" >/dev/null 2>&1 && continue
  echo "  $a is not importable from the env: re-installing it"
  asf "uv pip install --quiet -e apps/$a --python env/bin/python" || fail "re-install $a"
done

step "build assets"
add_swap
asf "bench build" || { [ -e "$B/.yarnrc" ] && echo "once more, with the network" && yarn_from_network && asf "bench build"; } || fail "build"     # a part of it installs packages of its own
yarn_from_network
rm -f -- "$B"/sites/assets/*.json.before; rm -rf -- "$B"/sites/assets/*/dist.before     # a rollback cut short left the ones of its day aside
drop_swap

# A patch can leave a second DB connection open inside the migrate process; its own
# schema ALTER then waits on that connection's metadata lock, and MariaDB's default
# lock_wait_timeout is a DAY. After a large jump a rerun is clean because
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
  ) 9>&- &     # without the lock: its last sleep outlives it, and a rollback must not wait for that
  local wd=$!
  wait "$mp"; local rc=$?
  kill "$wd" 2>/dev/null; wait "$wd" 2>/dev/null
  return $rc
}

touch "$hold/migrating" && sync "$hold/migrating" || fail "cannot write to $hold"     # from here the databases change: the way back puts the dumps back
[ -f "$REC" ] && { grep -q '^MIGRATE_STARTED=1$' "$REC" || echo "MIGRATE_STARTED=1" >> "$REC"; }
for s in $SITES; do
  step "migrate $s"
  if ! migrate_once "$s"; then
    echo "migrate $s failed once (lock waits happen); retrying in 20s"; sleep 20
    migrate_once "$s" || fail "migrate $s"
  fi
done

[ ! -f "$REC" ] || echo "MIGRATE_DONE=1" >> "$REC"     # the code and every site's database have both arrived
for s in $SITES; do asf "bench --site $s clear-cache >/dev/null && bench --site $s clear-website-cache >/dev/null" || true; done

# The new release is asked for its pages on a port of its own, before it opens to anyone: what is
# sold on it once it is open would be lost by going back.
step "try the pages (the site is still closed)"
try_pages || fail "$TRIED"
[ "$REALTIME_BEFORE" != 200 ] || realtime || fail "the realtime service of the new release does not answer (it did before)"

step "post-state"
for a in $APPS; do printf '%-9s %s\n' "$a" "$(val "git -C apps/$a log -1 --format='%h %cd' --date=short")"; done
asf "bench version" 2>/dev/null | sed 's/^/  /'
echo "Python $(python_version), uv $(uv_version), bench $(bench_version), Node.js $(node_version)"

# The upgrade closes: the record first, then the file. A power cut between the two goes back, and nobody has sold anything yet.
step "start services"
trap '' TERM INT HUP
sync -f "$B"     # the new code and its build are on the disk before the old ones stop being needed
[ -f "$REC" ] && sed -i --follow-symlinks 's/^DONE=0$/DONE=1/' "$REC" && sync "$REC"
mv -T "$OPEN" "$TRYING" || fail "the new release could not be opened"
systemctl start frappe-bench-redis.target frappe-bench-web.target     # the workers wait: a job they do could not be taken back
sync -f "$(dirname "$OPEN")"
step "wait for web (gunicorn preload can take a few minutes)"
wait_for_web || { send_back; fail "web did not answer ping within 400s"; }
rm -f -- "$TRYING"; start_services
systemctl --no-legend list-units 'frappe-bench*' --state=failed | sed 's/^/FAILED UNIT: /'
echo "UPGRADE-OK"
exit 0
}
