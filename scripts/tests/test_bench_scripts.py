"""bench-upgrade.sh and bench-rollback.sh against a lab bench: real git, tar, gzip and gpg, a clock
the test moves, and stubs for everything that would touch a machine (sudo, bench, mysql,
systemctl, curl). The cases are the ones a way back has to get right: what it returns to, what it
leaves to a person, and that it refuses, changing nothing, whenever it cannot be sure.

No test reaches a real bench. The scripts are handed another BENCH, the stubs are the only bench,
mysql, systemctl and curl on the PATH, and the lab refuses to run if either is not so."""
import gzip
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]

STUBS = {
    "sudo": r'''#!/bin/bash
# sudo -u USER -H bash -lc CMD: the command itself, as the caller, on the caller's PATH
while [ $# -gt 0 ]; do case "$1" in -u) shift 2;; -H) shift;; *) break;; esac; done
if [ "$1" = bash ] && [ "$2" = -lc ]; then shift 2; exec bash -c "$@"; fi
exec "$@"
''',
    "bench": r'''#!/bin/bash
# The lab's bench. Its database is the file $LAB/db (no file: no tables); a file $LAB/fail-<step> makes that step fail.
# It is the bench of the environment it stands in, else the installed one; a file $LAB/<signal>-in-<step> ends the script that called it.
echo "bench $*" >> "$LAB/calls"
own=$(dirname "$0")/../site/frappe_bench.dist-info; [ -d "$own" ] || own=$HOME/.local/share/pipx/venvs/frappe-bench/site/frappe_bench.dist-info
has=$(sed -n 's/^Version: //p' "$own/METADATA" 2>/dev/null)
[ -d "$HOME/.local/share/pipx" ] && [ -z "$has" ] && exit 1     # half an installation does not run
echo "$has $*" >> "$LAB/ran"
. "$LAB/end-caller"; end_caller "$1"
[ -n "$has" ] && [ -e "$LAB/broken-bench-$has" ] && [ "$1" != --version ] && exit 1     # a release that says its version and does nothing else
[ "$1" = --version ] && { echo "$has"; exit 0; }
site=site.local; [ "$1" = --site ] && { site=$2; shift 2; }
db=$("$LAB/db-of" "$(sed -n 's/.*"db_name": "\([^"]*\)".*/\1/p' "sites/$site/site_config.json" 2>/dev/null)")
case "$1" in
  backup)
    { [ -e "$LAB/fail-backup" ] || [ ! -s "$db" ]; } && exit 1     # a site with no tables cannot back itself up
    n=$(( $(cat "$LAB/clock") + 1 )); echo "$n" > "$LAB/clock"      # a backup takes its second: no two sets share a name
    s=$(/usr/bin/date -d "@$n" +%Y%m%d_%H%M%S); d=$PWD/sites/$site/private/backups; mkdir -p "$d"
    gzip -c "$LAB/db" > "$d/$s-lab-database.sql.gz"
    tar -cf "$d/$s-lab-files.tar" -C "$PWD/sites" "./$site/public/files"
    tar -cf "$d/$s-lab-private-files.tar" -C "$PWD/sites" "./$site/private/files"
    touch -d "@$n" "$d/$s-lab-"*; ls "$d/$s-lab-"*;;
  migrate)
    [ ! -e "$LAB/newer-script" ] || cat "$LAB/newer-script" > "$LAB/bench-upgrade.sh"     # someone copies another one over the script that runs
    if [ -e "$LAB/fail-migrate" ] || [ -e "$LAB/fail-migrate-$site" ]; then echo "half a migration" >> "$db"; exit 1; fi    # a migrate that fails leaves its mark
    [ ! -e "$LAB/KILL-in-migrate" ] || echo "half a migration" >> "$db"; end_caller migrate
    echo "schema of $(git -C apps/frappe rev-parse --short HEAD)" >> "$db"
    [ ! -e "$LAB/patch-moves-a-file" ] || rm "sites/$site/public/files/one.txt";;
  build)     # as frappe's does, it refuses the bundles that a newer release registered, and half a build leaves a piece
    a=$PWD/sites/assets; by=$(cat "$a/assets.json" 2>/dev/null)
    [ -z "$by" ] || git -C apps/frappe merge-base --is-ancestor "$by" HEAD || exit 1
    [ -e "$LAB/fail-build" ] && { echo piece > "$a/frappe/dist/desk.js"; exit 1; }
    mkdir -p "$a/frappe/dist"; git -C apps/frappe rev-parse HEAD | tee "$a/assets.json" > "$a/frappe/dist/desk.js";;
  mariadb) echo 0;;
  setup) if [ -e .yarnrc ]; then how="offline$UV_OFFLINE"; else how=online; fi; echo "$how" >> "$LAB/asked"; [ ! -e "$LAB/fail-$how" ] || exit 1
    echo "$1 $2 CYPRESS_INSTALL_BINARY=${CYPRESS_INSTALL_BINARY-}" >> "$LAB/setups"; echo "packages of $(git -C apps/frappe rev-parse HEAD)" > env/packages; [ ! -e "$LAB/fail-setup" ];  exit $?;;
esac
exit 0
''',
    "mysql": r'''#!/bin/bash
# -N -e: how many tables (5 when the lab's database holds anything, 0 when not); -e: DROP and CREATE; otherwise an import from stdin
# $LAB/datadir/NAME is what a power cut left of that database: no drop works while it is there, and no import, as MariaDB 11.8 does
if [ "$1" = -N ]; then { [ -e "$LAB/fail-server" ] && exit 1; }; case "$3" in *@@datadir*) echo "$LAB/datadir/"; exit 0;; *innodb_sys_tables*) cat "$LAB/engine-lists" 2>/dev/null; exit 0;; esac; if [ -s "$("$LAB/db-of" "$(sed -n "s/.*table_schema='\([^']*\)'.*/\1/p" <<<"$3")")" ]; then echo 5; else echo 0; fi; exit 0; fi
[[ "$1 $2" == "-e SET GLOBAL"* ]] && exit 0
echo "mysql $*" >> "$LAB/calls"
db=$1; [[ "$db" == --* ]] && db=$2
. "$LAB/end-caller"
if [[ "$1 $2" == "-e DROP "* ]]; then
  [ ! -e "$LAB/fail-drop" ] || exit 1
  name=$(sed 's/^[^`]*`\([^`]*\)`.*/\1/' <<<"$2"); [ ! -e "$LAB/datadir/$name" ] || { echo "ERROR 1010 (HY000): Error dropping database (can't rmdir './$name', errno: 39)" >&2; exit 1; }
  : > "$("$LAB/db-of" "$name")"; end_caller drop; exit 0
fi
if [ "$1" = -e ]; then : > "$("$LAB/db-of" "$(sed 's/.*CREATE DATABASE `\([^`]*\)`.*/\1/' <<<"$2")")"; end_caller drop; exit 0; fi
db=$("$LAB/db-of" "$db")
if [ -e "$LAB/fail-import" ]; then head -c 20 > "$db"; exit 1; fi      # an import that dies leaves a piece
grep -v '^-- Dump completed' > "$db"; end_caller import; exit 0
''',
    "mysqldump": r'''#!/bin/bash
[[ "$*" == *--no-data* ]] && { [ ! -e "$LAB/fail-dumpable" ] || echo "a view of it is broken" >&2; [ ! -e "$LAB/fail-dumpable" ]; exit $?; }     # asked before the stop
echo "mysqldump $*" >> "$LAB/calls"
. "$LAB/end-caller"; end_caller dump
cat "$("$LAB/db-of" "${*: -1}")"; [ -e "$LAB/fail-dump" ] && exit 0      # cut short without a word: its last line is missing
echo "-- Dump completed on 2026-11-01  2:00:00"
''',
    "tar": r'''#!/bin/bash
# the real tar, except that an extraction can be made to fail (a full disk)
case " $* " in *" -xzf "*) [ -e "$LAB/fail-unpack" ] && exit 2;; esac
case " $* " in *" -czf "*) [ -e "$LAB/cut-archive" ] && { /usr/bin/tar "$@"; truncate -s -9 "$2"; exit 0; };; esac
case " $* " in *" -xf "*) [ -e "$LAB/fail-extract" ] && exit 2;; esac
exec /usr/bin/tar "$@"
''',
    "curl": r'''#!/bin/bash
# $LAB/fail-web: the bench's own port is silent. $LAB/answers-PORT: "page code" lines. $LAB/silent-at: the commit at which that port is silent.
url=${*: -1}; port=${url#http://127.0.0.1:}; page=/${port#*/}; port=${port%%/*}
[ "$port" != 8000 ] || [ ! -e "$OPEN.trying" ] || { . "$LAB/end-caller"; end_caller wait; }
[ "$port" = 8000 ] && { [ -e "$LAB/fail-web" ] || [ "$(cat "$LAB/silent-at" 2>/dev/null)" = "$(git -C "$BENCH/apps/frappe" rev-parse HEAD)" ]; } && { printf 000; exit 0; }
[ "$port" = 8000 ] || [ ! -s "$BENCH/logs/bench-upgrade-try.pid" ] || { . "$LAB/end-caller"; end_caller try; }
case "$page" in /socket.io/*) [ "$port" = 9000 ] && { cat "$LAB/realtime" 2>/dev/null || printf 200; exit 0; }     # the one in use, then the one that is tried
  on=$(cat "$LAB/realtime-try" 2>/dev/null); { [ -z "$on" ] || [ -e "$LAB/silent-on-$on" ] || [ "$(cat "$LAB/realtime-silent-at" 2>/dev/null)" = "$(git -C "$BENCH/apps/frappe" rev-parse HEAD)" ]; } && printf 000 || printf 200; exit 0;; esac
[ "$port" = 8000 ] || [ -s "$BENCH/logs/bench-upgrade-try.pid" ] || { /usr/bin/sleep 0.2; printf 000; exit 0; }      # it takes a moment to start
code=$(sed -n "s#^$page ##p" "$LAB/first-$port" 2>/dev/null); [ -z "$code" ] || { : > "$LAB/first-$port"; printf '%s' "$code"; exit 0; }     # the first time only
code=$(sed -n "s#^$page ##p" "$LAB/answers-$port" 2>/dev/null); printf '%s' "${code:-200}"
''',
    "date": r'''#!/bin/bash
# The lab's clock, except where the caller names a date itself.
for a in "$@"; do case "$a" in -d*|--date*) exec /usr/bin/date "$@";; esac; done
exec /usr/bin/date -d "@$(cat "$LAB/clock")" "$@"
''',
    "fallocate": "#!/bin/bash\nexit 1\n",
}
STUBS["systemctl"] = r'''#!/bin/bash
# The unit that goes back, as systemd runs it: only while the file is there, and again when it fails. No service starts while it is there.
[ "$1" = is-enabled ] && { [ ! -e "$LAB/no-return-unit" ]; exit $?; }
if [ "$*" = "start bench-upgrade-return.service" ]; then
  echo "systemctl $*" >> "$LAB/calls"
  for i in 1 2 3; do     # it ends well only when nothing is open any more
    f=$OPEN; [ -e "$f" ] || f=$OPEN.trying
    [ -e "$f" ] || exit 0
    [ ! -e "$LAB/no-return" ] || exit 1
    . "$f"; env -i PATH="$PATH" LAB="$LAB" HOME="$HOME" BENCH="$BENCH" OPEN="$OPEN" LOCK="$LOCK" MEMINFO="$MEMINFO" SWAPFILE="$SWAPFILE" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null RETURN=1 bash "$RUN/bench-upgrade.sh" >> "$LAB/log" 2>&1 && [ ! -e "$OPEN" ] && [ ! -e "$OPEN.trying" ] && exit 0
  done
  exit 1
fi
[ "$1" = start ] && [ -e "$OPEN" ] && [[ "$*" == *web* || "$*" == *worker* ]] && echo "OPENED ON SOMETHING IN BETWEEN" >> "$LAB/calls"
[ "$1" = stop ] && [ -e "$LAB/last-sale" ] && { cat "$LAB/last-sale" >> "$LAB/db"; rm "$LAB/last-sale"; }     # entered while the packages were fetched
# When systemd ends the unit it ends this too, unless it was started with the signal ignored; a stop already asked for goes on.
[ "$1" = stop ] && echo "systemctl $*" >> "$LAB/calls"
[ -e "$LAB/TERM-in-systemctl-$1" ] && { . "$LAB/end-caller"; (end_caller "systemctl-$1"); kill -TERM $$; }
[ "$1" = stop ] || echo "systemctl $*" >> "$LAB/calls"
'''
STUBS["uv"] = r'''#!/bin/bash
# The lab's uv: its version is the installed one, or the one of the folder it was unpacked in. A Python is
# downloaded into the cache once, and installed from there; the release line's folder is a link to it. What one
# release of uv has fetched, another doesn't find, as with uv 0.11 and 0.14.
echo "uv $*" >> "$LAB/calls"
echo "${UV_OFFLINE:-0} $*" >> "$LAB/uv-offline"
echo "${PWD##*/} $*" >> "$LAB/uv-folders"
release=$(sed -n 's/^Version: //p' "$(dirname "$0")/../version" "$HOME/.local/share/pipx/venvs/uv/site/uv.dist-info/METADATA" 2>/dev/null | head -n 1)
case "$1 $2" in
  "--version "*) echo "uv $release (lab)";;
  "python install")
    dir=$4; v=${5:-$4}; [ "$3" = --install-dir ] || exit 2
    if [ ! -e "$UV_PYTHON_CACHE_DIR/$v" ]; then { [ "${UV_OFFLINE:-0}" = 1 ] || [ -e "$LAB/fail-get-python" ]; } && exit 2; mkdir -p "$UV_PYTHON_CACHE_DIR"; touch "$UV_PYTHON_CACHE_DIR/$v"; fi
    d=$dir/cpython-$v-linux-x86_64-gnu; mkdir -p "$d/bin"
    { [ "${UV_OFFLINE:-0}" = 1 ] && [ -e "$LAB/fail-put-python" ]; } && v=broken
    printf '#!/bin/bash\nexec "$LAB/lab-python" %s "$@"\n' "$v" > "$d/bin/python3.14"; chmod +x "$d/bin/python3.14"
    ln -sfn "$d" "$dir/cpython-3.14-linux-x86_64-gnu"
    [ "${UV_OFFLINE:-0}" = 1 ] && { . "$LAB/end-caller"; end_caller put-python; };;
  "venv "*) [ ! -e "$LAB/fail-get-packages" ] || exit 1
    d=${*: -1}; mkdir -p "$d/bin"; cp "$LAB/env-python" "$d/bin/python"; chmod +x "$d/bin/python"; : > "$d/list";;
  "pip "*)
    do=$2; shift 2; list="" until="9999" deps=1 apps=() want=()
    while [ $# -gt 0 ]; do case "$1" in --python) list=$(dirname "$2")/../list; shift;; --exclude-newer) until=$2; shift;; --no-deps) deps=0;; -r) while IFS= read -r l; do want+=("$l"); done; shift;; -e) apps+=("$2"); shift;; -*) ;; *) want+=("$1");; esac; shift; done
    case $do in
      freeze) [ ! -e "$LAB/fail-list" ] || [[ "$list" != *$(cat "$LAB/fail-list")* ]] || { head -n 1 "$list"; exit 2; }; cat "$list" 2>/dev/null; exit 0;;
      check) grep -qxFf "$LAB/not-accepted" "$list" 2>/dev/null && { echo "The package \`frappe\` requires another release"; exit 1; }; exit 0;;
    esac
    [ ${#apps[@]} -eq 0 ] || [ ! -s "$LAB/line-drops" ] || { sed -i 1d "$LAB/line-drops"; echo "error: Failed to fetch: https://pypi.org/simple/urllib3/" >&2; exit 2; }
    [ "$deps" = 0 ] || [ ! -e "$LAB/none-for" ] || [[ "${apps[*]}" != *"/$(cat "$LAB/none-for")"* ]] || { echo "No solution found" >&2; exit 1; }
    [ ${#apps[@]} -lt 2 ] || [ "$deps" = 0 ] || [ ! -e "$LAB/apps-disagree" ] || { cat "$LAB/apps-disagree" >&2; exit 1; }
    [ ${#apps[@]} -eq 0 ] || [ "$deps" = 0 ] || [[ ! "$until" < "$(cat "$LAB/too-old" 2>/dev/null)" ]] || { echo "No solution found" >&2; exit 1; }
    [ ${#want[@]} -eq 0 ] || [ ! -e "$LAB/fail-pins-offline$UV_OFFLINE" ] || exit 2
    if [ "${UV_OFFLINE:-0}" = 1 ]; then [ -e "$LAB/fetched-by-$release" ] || exit 1; else touch "$LAB/fetched-by-$release"; fi
    # an app brings the newest release that the index holds until that day
    [ ${#apps[@]} -eq 0 ] || [ "$deps" = 0 ] || while read -r p day; do [[ "$day" > "$until" ]] || want+=("$p"); done < <(cat "$LAB/index" 2>/dev/null)
    for p in "${want[@]}"; do n=${p%%[ =]*}; sed -i "/^$n\(==\| @ \)/d" "$list"; echo "$p" >> "$list"; done
    [ ! -s "$list" ] || sort -o "$list" "$list";;
esac
exit 0
'''
# An environment's own pip (python -m pip), and the real Python for all else. Wheels are empty files, and installing
# one that was not downloaded fails, as it does with no network.
VENV_PYTHON = r'''#!/bin/bash
site=$(dirname "$0")/../site venv=$(basename "$(dirname "$(dirname "$0")")")
case "$1" in */bin/bench) exec "$@";; esac     # the bench command is a script of its environment's Python
[ "$1 $2" = "-m pip" ] || PYTHONPATH=$site exec /usr/bin/python3 "$@"
echo "pip $venv ${*:3}" >> "$LAB/calls"
do=$3 from="" target="" want=(); shift 3
[ "$do" = check ] && { [ -e "$LAB/fail-check" ] && exit 1; exit 0; }
while [ $# -gt 0 ]; do case "$1" in -w|--find-links) from=$2; shift 2;; --target) target=$2; shift 2;; -*) shift;; *) want+=("$1"); shift;; esac; done
[ "$do" = wheel ] && { [ -e "$LAB/fail-get-$venv" ] && exit 1; mkdir -p "$from"; for w in "${want[@]}"; do touch "$from/$w"; done; exit 0; }
case "$target$0" in "$HOME"/.local/*) rm -rf "$site/$(tr 'A-Z-' 'a-z_' <<<"${want[0]%%==*}").dist-info"; . "$LAB/end-caller"; end_caller "swap-$venv";; esac     # the old one is gone before the new one is there
for w in "${want[@]}"; do
  [ -e "$from/$w" ] || exit 1
  if [ -n "$target" ]; then mkdir -p "$target/bin"; cp "$(command -v uv)" "$target/bin/uv"; echo "Version: ${w#*==}" > "$target/version"; continue; fi
  d=$site/$(tr 'A-Z-' 'a-z_' <<<"${w%%==*}").dist-info; mkdir -p "$d"
  printf 'Metadata-Version: 2.1\nName: %s\nVersion: %s\n' "${w%%==*}" "${w#*==}" > "$d/METADATA"
done
'''
# sourced by the stubs that can end the script which called them, as a power cut (KILL) or systemd (TERM) would
END_CALLER = r'''end_caller() {
  local s p=$PPID
  for s in KILL TERM; do
    [ -e "$LAB/$s-in-$1" ] || continue
    while ! tr '\0' ' ' < "/proc/$p/cmdline" | grep -q '^bash [^ ]*/bench-[a-z]*\.sh'; do p=$(awk '{print $4}' "/proc/$p/stat"); done
    # a part of the script running beside it (a migrate) has the same name: the run itself is above it
    while tr '\0' ' ' < "/proc/$(awk '{print $4}' "/proc/$p/stat")/cmdline" | grep -q '^bash [^ ]*/bench-[a-z]*\.sh'; do p=$(awk '{print $4}' "/proc/$p/stat"); done
    rm "$LAB/$s-in-$1"; kill "-$s" "$p"; exit 1     # and itself: neither leaves the other running
  done
}
'''
# It says what it was asked to run; with a file $LAB/guard it runs it too, beside the script, as systemd does.
STUBS["systemd-run"] = r'''#!/bin/bash
echo "systemd-run $1 $2 $3" >> "$LAB/calls"
[ -e "$LAB/guard" ] || exit 0
while [[ "$1" == --* ]]; do shift; done
setsid "$@" </dev/null >/dev/null 2>&1 &
'''
# Node.js is $LAB/node (no file: no package of it). NodeSource offers what $LAB/node-newest names, and still the one in use unless $LAB/node-gone.
STUBS["dpkg-query"] = '#!/bin/bash\ncat "$LAB/node" 2>/dev/null\n'
STUBS["apt-cache"] = '#!/bin/bash\necho "  Candidate: $(cat "$LAB/node-newest" 2>/dev/null)"\n'
STUBS["apt-get"] = r'''#!/bin/bash
echo "apt-get $* NEEDRESTART_SUSPEND=${NEEDRESTART_SUSPEND-}" >> "$LAB/calls"
case " $* " in
  *" download "*) for a in "$@"; do case "$a" in nodejs=*) v=${a#nodejs=}; [ "$v" = "$(cat "$LAB/node")" ] && [ -e "$LAB/node-gone" ] && exit $(cat "$LAB/node-gone"); echo "$v" > "nodejs_${v}_$(/usr/bin/dpkg --print-architecture).deb";; esac; done;;
  *" install "*.deb*) [ ! -e "$LAB/fail-apt" ] || exit 100; v=$(cat "${*: -1}"); [ -e "$LAB/fail-node-$v" ] || printf %s "$v" > "$LAB/node"; [ ! -e "$LAB/node-lost" ] || : > "$LAB/node"; . "$LAB/end-caller"; end_caller put-node;;
esac
exit 0
'''
STUBS["dpkg"] = r'''#!/bin/bash
case "$1" in -i|--configure) echo "dpkg $*" >> "$LAB/calls"; [ "$1" != -i ] || [ -e "$LAB/fail-node-$(cat "$2")" ] || cat "$2" | tr -d '\n' > "$LAB/node"; exit 0;; esac
exec /usr/bin/dpkg "$@"
'''
STUBS["dpkg-deb"] = r'''#!/bin/bash
# the package's files as a tar: a node that is this release
d=$(mktemp -d); mkdir -p "$d/usr/bin"; sed "s/^on=.*/on=$(cat "$2")/" "$(command -v node)" > "$d/usr/bin/node"; chmod +x "$d/usr/bin/node"; /usr/bin/tar -cf - -C "$d" ./usr/bin/node; rm -rf "$d"
'''
STUBS["node"] = r'''#!/bin/bash
# the realtime service: it stays up on the port it was given
on=
[ -n "$on" ] || on=$(cat "$LAB/node" 2>/dev/null || echo any)
echo "node $on $* port $FRAPPE_SOCKETIO_PORT" >> "$LAB/calls"; printf %s "$on" > "$LAB/realtime-try"; exec /usr/bin/sleep 100
'''
STUBS["pipx"] = '#!/bin/bash\necho "pipx $*" >> "$LAB/calls"; exit 1\n'     # it changes more than it is asked to: the scripts leave it alone
# With a file $LAB/free-mb, each question on the room there is takes its next line.
STUBS["df"] = r'''#!/bin/bash
[ "$1" = -Pm ] && [ -s "$LAB/free-mb" ] || exec /usr/bin/df "$@"
n=$(head -n 1 "$LAB/free-mb"); sed -i 1d "$LAB/free-mb"; printf 'Filesystem 1M-blocks Used Available Use%% Mounted\nlab 1 1 %s 1%% /\n' "$n"
'''
STUBS["yarn"] = '#!/bin/bash\necho "yarn $* in $(cat version)" >> "$LAB/calls"\n'
NOOPS = ("sleep", "sync", "chown", "pkill", "mkswap", "swapon", "swapoff")
# the file that stands for a database: the shop's is $LAB/db, another site's has its name
DB_OF = '#!/bin/bash\ncase "$1" in ""|lab_database_that_does_not_exist) echo "$LAB/db";; *) touch "$LAB/db.$1"; echo "$LAB/db.$1";; esac\n'
# an environment's Python where it is only asked what it loads: "tried", and what the lab says its packages cannot load
ENV_PYTHON = '''#!/bin/bash
[[ "$*" == *tried* ]] || exit 0
while read -r p; do grep -qxF "$p" "$(dirname "$0")/../list" 2>/dev/null && echo "cannot load frappe ImportError"; done < <(cat "$LAB/breaks" 2>/dev/null)
echo tried
'''
GUNICORN = '#!/bin/bash\nwhile [ $# -gt 0 ]; do [ "$1" = --pid ] && echo $$ > "$2"; shift; done\nexec -a gunicorn /usr/bin/sleep 100\n'


class Lab:
    def __init__(self, root: Path):
        self.root, self.bench, self.rec, self.hold = root, root / "bench", root / "last.env", root / "hold"
        stubs = root / "stubs"
        stubs.mkdir()
        (root / "stage").mkdir()
        (root / "end-caller").write_text(END_CALLER)
        (root / "db-of").write_text(DB_OF)
        (root / "db-of").chmod(0o755)
        (root / "meminfo").write_text("MemAvailable:    8000000 kB\nSwapTotal:             0 kB\n")
        for name, body in {**STUBS, **{n: "#!/bin/bash\nexit 0\n" for n in NOOPS}}.items():
            (stubs / name).write_text(body)
            (stubs / name).chmod(0o755)
        self.env = {"PATH": f"{stubs}:/usr/bin:/bin", "LAB": str(root), "HOME": str(root), "TZ": "UTC", "LC_ALL": "C",
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
                    "BENCH": str(self.bench), "BENCH_USER": pwd.getpwuid(os.geteuid()).pw_name,
                    "REC": str(self.rec), "LAST_ENV": str(self.rec), "HOLD": str(self.hold), "LOG": str(root / "log"),
                    "SWAPFILE": str(root / "swap"), "MEMINFO": str(root / "meminfo"), "STAGE_IN": str(root / "stage"), "LOCK": str(root / "lock"),
                    "OPEN": str(root / "open"), "ROOM_FOR_BUILD": "0"}
        self.open, self.kept = root / "open", root / "bench.before"
        # the lab is a lab: another bench, and nothing on the PATH ahead of the stubs
        assert self.env["BENCH"] != "/home/frappe/frappe-bench"
        seen = subprocess.run(["bash", "-c", "command -v sudo bench mysql mysqldump systemctl curl pkill uv pipx"], env=self.env, capture_output=True, text=True).stdout.split()
        assert len(seen) == 9 and all(p.startswith(str(stubs)) for p in seen), seen
        # an app with three commits upstream (A, B, C), deployed at A
        self.upstream = root / "remotes" / "deldesir" / "frappe"
        self.upstream.mkdir(parents=True)
        self.git("init", "-q", "-b", "develop", cwd=self.upstream)
        shas = []
        for v in "ABC":
            (self.upstream / "version").write_text(v)
            self.git("add", "-A", cwd=self.upstream)
            self.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "commit", "-q", "-m", v, cwd=self.upstream)
            shas.append(self.git("rev-parse", "HEAD", cwd=self.upstream))
        self.A, self.B, self.C = shas
        self.app = self.bench / "apps" / "frappe"
        self.app.parent.mkdir(parents=True)
        self.git("clone", "-q", str(self.upstream), str(self.app), cwd=root)
        self.git("checkout", "-q", "-B", "develop", self.A, cwd=self.app)
        self.site = self.bench / "sites" / "site.local"
        for kind in ("public", "private"):
            (self.site / kind / "files").mkdir(parents=True)
            for n in ("one", "two"):
                (self.site / kind / "files" / f"{n}.txt").write_text(f"{kind} {n}\n")
        (self.bench / "sites" / "apps.txt").write_text("frappe\n")
        self.assets = self.bench / "sites" / "assets"
        (self.assets / "frappe" / "dist").mkdir(parents=True)
        for built in (self.assets / "assets.json", self.assets / "frappe" / "dist" / "desk.js"):
            built.write_text(self.A + "\n")
        (self.site / "site_config.json").write_text('{"db_name": "lab_database_that_does_not_exist"}')
        (self.bench / "env" / "bin").mkdir(parents=True)
        (self.bench / "env" / "bin" / "python").write_text(ENV_PYTHON)
        (root / "env-python").write_text(ENV_PYTHON)
        (self.bench / "env" / "list").write_text("click==8.2.1\nurllib3==2.8.0\n")
        (root / "index").write_text("click==8.2.1 2025\nurllib3==2.8.1 2026-10\n")      # a package, and the day it came out
        (self.bench / "env" / "bin" / "python").chmod(0o755)
        (self.bench / "env" / "bin" / "gunicorn").write_text(GUNICORN)
        (self.bench / "env" / "bin" / "gunicorn").chmod(0o755)
        (self.bench / "env" / "packages").write_text(f"packages of {self.A}\n")
        (self.bench / "logs").mkdir()
        (root / "db").write_text("opening stock\n")
        (root / "clock").write_text("1793498400\n")          # 2026-11-01 02:00 UTC
        (root / "calls").write_text("")

    def git(self, *args, cwd=None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.app, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def _run(self, script: str, **extra) -> str:
        """Run a script; what it wrote in this run (its log, or the plan a dry run prints)."""
        log = self.root / "log"
        before = len(log.read_text().splitlines()) if log.exists() else 0
        p = subprocess.run(["bash", str(SCRIPTS / script)], env={**self.env, **extra}, capture_output=True, text=True, timeout=180)
        clock = int((self.root / "clock").read_text())
        for dump in self.hold.glob("*/sites/*/database.sql.gz"):              # what the script wrote itself has this machine's time: the lab's clock is behind it
            if dump.stat().st_mtime > clock:
                os.utime(dump, (clock, clock))
        return "\n".join((log.read_text().splitlines()[before:] if log.exists() else []) + p.stdout.splitlines())

    def upgrade(self, target: str, **env) -> str:
        (self.root / "manifest").write_text(f"release=lab\nfrappe={target}\n")
        return self._run("bench-upgrade.sh", MANIFEST=str(self.root / "manifest"), **env)

    def rollback(self, **env) -> str:
        """As an operator who has read the plan: a restore is confirmed with the stamp of the record it returns to.
        (CONFIRM="" is the operator who has not.)"""
        if env.get("RESTORE") != "0" and "DRY_RUN" not in env and "CONFIRM" not in env:
            record = Path(env.get("LAST_ENV", self.rec))
            if record.exists():
                env["CONFIRM"] = self.read(record).get("STAMP", "")
        return self._run("bench-rollback.sh", **env)

    def boot(self) -> str:
        """The machine starts again after a power cut: systemd runs the unit that goes back; what it wrote."""
        log = self.root / "log"
        before = len(log.read_text().splitlines())
        subprocess.run(["systemctl", "start", "bench-upgrade-return.service"], env=self.env, capture_output=True, timeout=180)
        return "\n".join(log.read_text().splitlines()[before:])

    def left_mixed(self, target: str, step: str) -> str:
        """An upgrade that fails at a step and stays there, new code over data of before: what the version without a way back left on a box."""
        (self.root / "no-return").touch()
        self.fail(step)
        out = self.upgrade(target)
        assert f"the upgrade stopped: {step}" in out and not verdict(out), out
        self.mend(step)
        (self.root / "no-return").unlink()
        self.open.unlink()
        shutil.rmtree(self.kept)
        return out

    def snapshot(self) -> tuple:
        """Everything a refusal must leave as it was: the code, the database, the record, what is held, and the drops sent."""
        return (self.head(), self.db(), self.rec.read_text() if self.rec.exists() else None,
                sorted(p.name for p in self.hold.iterdir()) if self.hold.exists() else [], self.calls().count("mysql -e"))

    @staticmethod
    def read(record: Path) -> dict:
        return {k: v.strip('"') for k, _, v in (line.partition("=") for line in Path(record).read_text().splitlines())}

    def record(self) -> dict:
        return self.read(self.rec)

    def runs(self) -> list[Path]:
        """The records of the runs kept on disk, oldest first."""
        return sorted(self.hold.glob("*/record.env"))

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def db(self) -> str:
        return (self.root / "db").read_text()

    def sell(self, what: str) -> None:
        with (self.root / "db").open("a") as f:
            f.write(what + "\n")

    def later(self, hours: int) -> None:
        clock = self.root / "clock"
        clock.write_text(f"{int(clock.read_text()) + hours * 3600}\n")

    def fail(self, step: str) -> None:
        (self.root / f"fail-{step}").write_text("")

    def mend(self, step: str) -> None:
        (self.root / f"fail-{step}").unlink()

    def calls(self) -> str:
        return (self.root / "calls").read_text()

    def safety_sets(self) -> list[Path]:
        return sorted(d for d in self.hold.iterdir() if d.name.endswith("-before-rollback"))

    @staticmethod
    def dump(path) -> str:
        return re.sub(r"-- Dump completed.*\n", "", gzip.decompress(Path(path).read_bytes()).decode())


@pytest.fixture
def lab(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    lab = Lab(tmp_path)
    yield lab
    assert "OPENED ON SOMETHING IN BETWEEN" not in lab.calls()      # whatever happened, no service started on a bench half moved
    if shutil.which("gpgconf"):                      # gpg starts an agent in the lab's home: it does not outlive the test
        subprocess.run(["gpgconf", "--kill", "gpg-agent"], env=lab.env, capture_output=True)


def verdict(out: str) -> str:
    """The run's verdict line, wherever it stands (a failure after the stop is followed by the restart's line), as the hub reads it."""
    marks = ("UPGRADE-OK", "UPGRADE-BACK", "UPGRADE-FAILED", "PREFLIGHT-OK", "ROLLBACK-OK", "ROLLBACK-FAILED", "ROLLBACK-PLAN-OK")
    return next((line for line in reversed(out.splitlines()) if line.startswith(marks)), "")


def refused(lab, out: str, before: tuple, why: str) -> bool:
    """A refusal for the reason named: said in the verdict line, and the code, the database, the record, the held sets and the drops as they were."""
    return verdict(out).startswith(("ROLLBACK-FAILED", "UPGRADE-FAILED")) and why in verdict(out) and "Nothing was touched" in verdict(out) and lab.snapshot() == before


# ---- the plain case, and what a record is

def test_an_upgrade_is_undone_code_and_data_together_and_only_once(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    assert rec["DONE"] == "1" and rec["PREV_HEADS"].strip() == f"frappe={lab.A}" and rec["MIGRATE_DONE"] == "1" and "STARTED_AFTER" not in rec
    assert lab.rec.is_symlink() and lab.rec.resolve() == lab.runs()[0] and lab.runs()[0].parent in Path(rec["DB_BACKUP"]).parents   # the record lives beside its backup
    assert lab.head() == lab.B and "schema of" in lab.db()
    lab.sell("a sale on the new release")
    lab.later(10)
    before = lab.snapshot()
    plan = lab.rollback(DRY_RUN="1")
    assert verdict(plan) == "ROLLBACK-PLAN-OK" and f"CONFIRM={rec['STAMP']}" in plan and "10 h ago: what was entered since then goes with it" in plan
    assert refused(lab, lab.rollback(CONFIRM=""), before, "the plan above was not confirmed")          # a restore nobody read the plan of
    assert refused(lab, lab.rollback(CONFIRM="20260101T000000"), before, "the plan above was not confirmed")
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-OK (the upgrade to release lab is undone)"
    assert lab.head() == lab.A and lab.db() == "opening stock\n"                       # code and data came back together
    calls = lab.calls()
    assert calls.index("systemctl stop") < calls.index("backup --with-files", calls.index("systemctl stop")) < calls.index("mysql -e")   # stopped, then held, then replaced
    rec = lab.record()
    assert rec["DONE"] == "rolled-back" and rec["ROLLED_BACK"]
    kept = lab.safety_sets()                                                           # what was replaced is held: the way back from the rollback itself
    assert len(kept) == 1 and "a sale on the new release" in lab.dump(next(kept[0].glob("*-database.sql.gz"))) and len(list(kept[0].glob("*-files.tar"))) == 2
    lab.sell("a sale after the rollback")
    before = lab.snapshot()
    assert refused(lab, lab.rollback(SAME_CODE_OK="1", OLD_BACKUP_OK="1"), before, "already rolled back")       # the record is spent, whatever words are given


def test_every_run_keeps_its_own_record_and_history_goes_only_after_a_success(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    first = lab.runs()[0]
    lab.later(24)
    lab.left_mixed(lab.C, "migrate")
    lab.later(24)
    lab.left_mixed(lab.C, "migrate")
    assert len(lab.runs()) == 3 and lab.runs()[0] == first and lab.read(first)["DONE"] == "1"      # nothing is pruned while upgrades fail
    assert lab.read(first)["PREV_HEADS"].strip() == f"frappe={lab.A}"                               # and no later run rewrote an earlier record
    lab.later(24)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"
    assert len(lab.runs()) == 4 and "STARTED_AFTER" in lab.record()                                 # it ended well, but it started on what a failed night left
    lab.later(24)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"
    assert len(lab.runs()) == 5 and first in lab.runs() and "STARTED_AFTER" not in lab.record()     # so nothing is pruned behind it: the first run is still the last whole start
    lab.later(24)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"                                              # a run after a success that started whole: what lies before that success goes
    kept = lab.runs()
    assert len(kept) == 2 and first not in kept and all(lab.read(r)["DONE"] == "1" for r in kept)
    assert Path(lab.record()["DB_BACKUP"]).exists()


# ---- an upgrade that did not finish, then another

def test_a_retry_after_a_rollback_starts_clean_from_that_day(lab):
    lab.left_mixed(lab.B, "migrate")
    assert lab.record()["DONE"] == "0" and lab.record()["CHANGED"] == "1" and "MIGRATE_DONE" not in lab.record()
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.head() == lab.A and lab.db() == "opening stock\n"
    lab.sell("a sale after the rollback")
    lab.later(1)                                                              # the same night, or a week later: it makes no difference any more
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    assert "STARTED_AFTER" not in rec and lab.dump(rec["DB_BACKUP"]) == "opening stock\na sale after the rollback\n"
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.db() == "opening stock\na sale after the rollback\n" and lab.head() == lab.A


def test_a_run_after_one_that_broke_off_is_no_place_to_return_to(lab):
    lab.left_mixed(lab.B, "build")                                            # the code moved, the database did not
    lab.later(1)
    lab.left_mixed(lab.B, "migrate")
    lab.later(1)
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and "its record says so" in out
    first, second, third = lab.runs()
    assert "STARTED_AFTER" not in lab.read(first) and "did not finish" in lab.read(second)["STARTED_AFTER"] and "did not finish" in lab.read(third)["STARTED_AFTER"]
    assert "half a migration" in lab.dump(lab.read(third)["DB_BACKUP"])       # the last run's own backup is a database half migrated
    lab.sell("the morning after")
    lab.later(8)
    before = lab.snapshot()
    out = lab.rollback()                                                      # so the tool does not return there, and it does not guess where else
    assert refused(lab, out, before, "began on a mixed state") and str(first) in out
    assert refused(lab, lab.rollback(LAST_ENV=str(first)), before, "returns to the last run only")   # nor to an earlier run: that is a person's work
    assert Path(lab.read(first)["DB_BACKUP"]).exists() and lab.dump(lab.read(first)["DB_BACKUP"]) == "opening stock\n"   # what that person needs is still held
    assert verdict(lab.rollback(RESTORE="0")).startswith("ROLLBACK-OK") and lab.head() == lab.B     # the code alone goes where the record says: nowhere


def test_an_upgrade_that_only_failed_its_web_check_is_a_whole_state_to_start_from(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    record = Path(os.path.realpath(lab.rec))                                  # the version that stayed on B when only its web was slow left this
    record.write_text(record.read_text().replace("DONE=1\n", "DONE=0\n", 1))
    assert lab.record()["DONE"] == "0" and lab.record()["MIGRATE_DONE"] == "1" and lab.head() == lab.B
    lab.later(24 * 30)
    lab.sell("a month of sales")
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"
    rec = lab.record()
    assert "STARTED_AFTER" not in rec and rec["PREV_HEADS"].strip() == f"frappe={lab.B}" and "a month of sales" in lab.dump(rec["DB_BACKUP"])
    lab.later(6)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.head() == lab.B and "a month of sales" in lab.db()
    assert len(lab.runs()) == 2                                               # and the run of a month ago is still on record for a person


def test_a_night_that_changed_nothing_does_not_spoil_the_next_nights_record(lab):
    away = lab.upstream.with_name("frappe.away")
    lab.upstream.rename(away)                                                 # the forge is unreachable: the upgrade stops at the fetch
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-FAILED: frappe: fetch")
    assert "CHANGED" not in lab.record() and lab.head() == lab.A
    away.rename(lab.upstream)
    lab.later(24 * 7)
    lab.sell("a week of sales")
    lab.left_mixed(lab.B, "migrate")
    second = lab.runs()[1]
    assert "STARTED_AFTER" not in lab.read(second) and "a week of sales" in lab.dump(lab.read(second)["DB_BACKUP"])   # this record starts whole: A and the week
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.head() == lab.A and lab.db() == "opening stock\na week of sales\n"


def test_a_flag_is_not_washed_off_by_a_night_that_changed_nothing(lab):
    lab.left_mixed(lab.B, "migrate")
    lab.later(24)
    away = lab.upstream.with_name("frappe.away")
    lab.upstream.rename(away)                                                 # the next night starts on that mixed state and stops at the fetch
    assert verdict(lab.upgrade(lab.C)).startswith("UPGRADE-FAILED: frappe: fetch")
    assert "did not finish" in lab.record()["STARTED_AFTER"] and "CHANGED" not in lab.record()
    away.rename(lab.upstream)
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    assert "did not finish" in lab.record()["STARTED_AFTER"]                  # it changed nothing, so the box is as mixed as it was
    assert len(lab.runs()) == 3 and "STARTED_AFTER" not in lab.read(lab.runs()[0])
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "STARTED_AFTER" not in lab.record()       # after an upgrade that ended well the box is whole again
    assert len(lab.runs()) == 4                                               # but that one started mixed: the first, whole record is not pruned behind it
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    assert len(lab.runs()) == 2                                               # behind a whole success, history goes


# ---- a rollback that stopped, and what comes after

def test_a_rollback_that_stopped_after_the_drop_is_run_again_with_a_persons_word(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(5)
    lab.fail("import")
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-FAILED: import database" and out.splitlines()[-1] == "restarting services after failure"
    assert lab.head() == lab.A                                                # old code and a piece of a database: the worst place to stop
    lab.mend("import")
    before = lab.snapshot()
    assert refused(lab, lab.rollback(), before, "no app would change commit")           # nothing is taken up silently
    for how in ({}, {"PREFLIGHT_ONLY": "1"}):                                 # and no upgrade starts over it
        out = lab.upgrade(lab.C, **how)
        assert verdict(out).startswith("UPGRADE-FAILED: a rollback with a restore began here") and lab.snapshot() == before, how
    piece = lab.db()
    lab.fail("backup")                                                        # a site in that state cannot back itself up; the server still can
    out = lab.rollback(SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    last = lab.safety_sets()[-1]
    assert piece and len(lab.safety_sets()) == 2 and lab.dump(next(last.glob("*-as-found-database.sql.gz"))) == piece   # even the piece was dumped and held
    names = subprocess.run(["/usr/bin/tar", "-tf", str(next(last.glob("*-as-found-files.tar")))], capture_output=True, text=True).stdout
    assert "public/files/one.txt" in names and "private/files/two.txt" in names        # and the files, copied as they were
    lab.mend("backup")
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK" and "STARTED_AFTER" not in lab.record()


def test_a_site_with_no_tables_is_recognised_from_the_database_not_from_a_note(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(2)
    (lab.root / "db").write_text("")                                          # the database is empty, whoever emptied it; no record says so
    record, held, backups = lab.rec.read_text(), sorted(p.name for p in lab.hold.iterdir()), lab.calls().count("backup --with-files")
    for how in ({}, {"PREFLIGHT_ONLY": "1"}):                                 # the upgrade, and the preflight run before it
        out = lab.upgrade(lab.C, **how)
        assert verdict(out).startswith("UPGRADE-FAILED: the site's database") and "holds no tables" in out, how
    assert lab.rec.read_text() == record and sorted(p.name for p in lab.hold.iterdir()) == held and lab.calls().count("backup --with-files") == backups
    lab.later(24 * 10)
    out = lab.rollback()                                                      # ten days on: there is nothing in it to lose, so its age is not asked
    assert verdict(out).startswith("ROLLBACK-OK") and "holds no tables now" in out and lab.db() == "opening stock\n"
    assert not lab.safety_sets() and lab.calls().count("mysqldump") == 1      # the one of the upgrade that ended well
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"


def test_a_note_that_the_database_was_dropped_is_never_believed_over_the_database(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(3)
    lab.fail("extract")                                                       # the import succeeds; then the files do not fit on the disk
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-FAILED: extract public files" and lab.db() == "opening stock\n"
    rec = lab.record()
    assert rec["ROLLBACK_STARTED"] and "ROLLED_BACK" not in rec               # the record reads "begun, not ended"; the shop is on a live database
    lab.mend("extract")
    lab.sell("three weeks of sales")
    lab.later(24 * 21)
    before = lab.snapshot()
    assert refused(lab, lab.rollback(), before, "no app would change commit")
    assert refused(lab, lab.rollback(SAME_CODE_OK="1"), before, "507 h old")            # the age is asked, because the database holds tables
    out = lab.rollback(SAME_CODE_OK="1", OLD_BACKUP_OK="1")                   # two words from a person; and still what goes is held first
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    assert "three weeks of sales" in lab.dump(next(lab.safety_sets()[-1].glob("*-database.sql.gz")))


def test_a_drop_the_server_refuses_leaves_the_data_and_the_record_says_where_things_stand(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(3)
    lab.sell("a sale")
    lab.fail("drop")
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-FAILED: recreate database" and "a sale" in lab.db()
    assert lab.head() == lab.A and lab.record()["ROLLBACK_STARTED"] and "ROLLED_BACK" not in lab.record()   # the code went back, the data did not: the record says a rollback is open
    assert verdict(lab.upgrade(lab.C)).startswith("UPGRADE-FAILED: a rollback with a restore began here")  # so no upgrade records this as a place to return to
    lab.mend("drop")
    before = lab.snapshot()
    lab.fail("server")                                                        # a server that does not say what the database holds
    assert refused(lab, lab.rollback(SAME_CODE_OK="1"), before, "did not say what the site's database holds")
    lab.mend("server")
    conf = lab.site / "site_config.json"
    named = conf.read_text()
    conf.write_text("{}")                                                     # a site whose config does not name its database
    assert refused(lab, lab.rollback(SAME_CODE_OK="1"), before, "database name could not be read")
    conf.write_text(named)
    assert refused(lab, lab.rollback(SAME_CODE_OK="1", MAX_BACKUP_AGE_H="3d"), before, "must be a whole number of hours")   # a limit that is not a number is not "no limit"
    assert verdict(lab.rollback(SAME_CODE_OK="1")).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"


def test_once_the_backup_is_back_the_record_is_spent_whatever_follows(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(5)
    lab.fail("web")
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-FAILED: web did not answer") and "not a rollback to run again" in out
    assert lab.db() == "opening stock\n" and lab.record()["DONE"] == "rolled-back"       # everything is back; only the web was slow to answer
    lab.mend("web")
    lab.sell("a sale once the web answered")
    before = lab.snapshot()
    assert refused(lab, lab.rollback(SAME_CODE_OK="1", OLD_BACKUP_OK="1"), before, "already rolled back")       # no word reopens a spent record
    assert lab.calls().count("mysql -e") == 1
    lab.later(6)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "STARTED_AFTER" not in lab.record()   # and the next upgrade starts whole
    assert "a sale once the web answered" in lab.dump(lab.record()["DB_BACKUP"])


def test_a_rollback_of_the_code_alone_that_stops_half_way_still_leaves_its_mark(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(3)
    lab.fail("build")
    assert verdict(lab.rollback(RESTORE="0")) == "ROLLBACK-FAILED: build"     # the code is back at A, the database is B's, the shop sells on
    assert lab.head() == lab.A and "schema of" in lab.db() and lab.record()["CODE_ONLY_ROLLBACK"]
    lab.mend("build")
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "the code alone" in lab.record()["STARTED_AFTER"]
    lab.later(2)
    before = lab.snapshot()
    assert refused(lab, lab.rollback(), before, "began on a mixed state")     # old code over a migrated database is no place to return to


def test_a_full_return_after_a_return_of_the_code_alone_leaves_a_whole_box(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(2)
    assert verdict(lab.rollback(RESTORE="0")).startswith("ROLLBACK-OK")
    lab.later(1)
    assert verdict(lab.rollback(SAME_CODE_OK="1")).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"   # then the data too: code and data belong together again
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "STARTED_AFTER" not in lab.record()


def test_one_run_at_a_time_on_a_bench(lab):
    import fcntl
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(2)
    before = lab.snapshot()
    with open(lab.root / "lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)                                      # another run holds the bench
        assert refused(lab, lab.rollback(), before, "another upgrade or rollback is running")
        out = lab.upgrade(lab.C)
        assert verdict(out).startswith("UPGRADE-FAILED: another upgrade or rollback is running") and lab.snapshot() == before
        assert verdict(lab.rollback(DRY_RUN="1")) == "ROLLBACK-PLAN-OK"       # reading a plan is not a run
        assert verdict(lab.upgrade(lab.C, PREFLIGHT_ONLY="1")).startswith("PREFLIGHT-OK")
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK")


def test_a_runs_backup_is_the_one_it_took_not_the_newest_by_date(lab):
    stray = lab.site / "private" / "backups"
    stray.mkdir(parents=True)
    for name in ("29990101_000000-lab-database.sql.gz", "29990101_000000-lab-files.tar", "29990101_000000-lab-private-files.tar"):
        (stray / name).write_bytes(gzip.compress(b"from a clock that once ran ahead\n"))
        os.utime(stray / name, (4102444800, 4102444800))                      # dated in 2100
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    assert lab.dump(rec["DB_BACKUP"]) == "opening stock\n" and "29990101" not in rec["FILES_BACKUP"] + rec["PRIVATE_BACKUP"]
    lab.sell("a sale on the new release")
    lab.later(2)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    held = lab.safety_sets()[-1]
    assert len(list(held.iterdir())) == 3 and "a sale on the new release" in lab.dump(next(held.glob("*-database.sql.gz")))   # and the safety set is that run's own too


def test_a_record_left_by_the_version_before_is_kept_and_still_returns(lab):
    backups = lab.site / "private" / "backups"
    backups.mkdir(parents=True)
    old = backups / "20261030_020000-lab-database.sql.gz"
    old.write_bytes(gzip.compress(b"opening stock\n"))
    os.utime(old, (1793498400 - 3600, 1793498400 - 3600))
    plain = f'STAMP=20261030T020000\nSITE=site.local\nDB_BACKUP={old}\nFILES_BACKUP=\nPRIVATE_BACKUP=\nPREV_HEADS="frappe={lab.A} "\nRELEASE=old\n'
    lab.rec.write_text(plain)                                                 # a plain file, no DONE line: what the deployed version wrote
    lab.git("checkout", "-q", "-B", "develop", lab.B)
    lab.sell("on the release the old version installed")
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.head() == lab.A and lab.db() == "opening stock\n"   # it still returns
    assert "ROLLED_BACK" in lab.record() and not lab.rec.is_symlink()
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    legacy = lab.hold / "00000000T000000" / "record.env"
    assert lab.rec.is_symlink() and legacy.read_text().startswith(plain) and "STARTED_AFTER" not in lab.record()        # and the first new run keeps it, as the oldest run


def test_a_clock_set_back_does_not_make_a_run_prune_its_own_set(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(-24 * 30)                                                       # the clock is set back a month
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"
    rec = lab.record()
    assert lab.rec.resolve().exists() and Path(rec["DB_BACKUP"]).exists() and rec["PREV_HEADS"].strip() == f"frappe={lab.B}"


def test_a_second_run_while_the_site_still_has_its_database_is_asked_everything_again(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(3)
    lab.fail("build")
    assert verdict(lab.rollback()) == "ROLLBACK-FAILED: build"
    lab.mend("build")
    lab.sell("ten days of sales")
    lab.later(24 * 10)
    before = lab.snapshot()
    assert refused(lab, lab.rollback(), before, "no app would change commit")           # the same command, ten days later
    assert refused(lab, lab.rollback(SAME_CODE_OK="1"), before, "the backup to put back is 243 h old")
    out = lab.rollback(SAME_CODE_OK="1", OLD_BACKUP_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"
    safety = lab.safety_sets()
    assert len(safety) == 2 and "ten days of sales" in lab.dump(next(safety[-1].glob("*-database.sql.gz")))     # what goes was backed up first, and held


# ---- what is left to a person, and what stops before anything moves

def test_a_rollback_leaves_to_a_person_what_only_a_person_can_decide(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(24 * 10)
    lab.sell("ten days of sales")
    before = lab.snapshot()
    assert refused(lab, lab.rollback(), before, "240 h old")                  # a backup of ten days: ten days of sales would go
    assert verdict(lab.rollback(DRY_RUN="1", OLD_BACKUP_OK="1")) == "ROLLBACK-PLAN-OK" and lab.snapshot() == before
    (lab.root / "other").write_text(f"release=other\nfrappe={lab.A}\n")
    assert refused(lab, lab.rollback(MANIFEST=str(lab.root / "other"), OLD_BACKUP_OK="1"), before, "a named release is gone to with the code alone")
    lab.git("checkout", "-q", "-B", "develop", lab.A)                         # the code already went back, by a hand
    before = lab.snapshot()
    assert refused(lab, lab.rollback(OLD_BACKUP_OK="1"), before, "no app would change commit")
    out = lab.rollback(OLD_BACKUP_OK="1", SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"


def test_a_code_only_rollback_leaves_the_data_and_says_so_in_the_record(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.sell("a sale on the new release")
    out = lab.rollback(RESTORE="0")
    assert verdict(out).startswith("ROLLBACK-OK") and "restore: none (code only)" in out
    assert lab.head() == lab.A and "a sale on the new release" in lab.db() and "mysql -e" not in lab.calls()
    rec = lab.record()
    assert rec["DONE"] == "1" and "ROLLED_BACK" not in rec and "ROLLBACK_STARTED" not in rec and rec["CODE_ONLY_ROLLBACK"]
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    assert "the code alone" in lab.record()["STARTED_AFTER"]                  # old code over the new schema: the next record knows where it started


def test_a_backup_that_cannot_be_read_stops_the_rollback_before_anything_moves(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec = lab.record()
    files, private, dump = Path(rec["FILES_BACKUP"]), Path(rec["PRIVATE_BACKUP"]), Path(rec["DB_BACKUP"])
    whole_files, whole_private, whole_dump = files.read_bytes(), private.read_bytes(), dump.read_bytes()
    before = lab.snapshot()
    cut = whole_files.index(b"./site.local/public/files/two.txt")             # the header of the second file: a cut exactly between two files
    assert cut % 512 == 0
    files.write_bytes(whole_files[:cut])
    assert subprocess.run(["/usr/bin/tar", "-tf", str(files)], capture_output=True).returncode == 0    # tar itself lists it without a word
    assert refused(lab, lab.rollback(), before, "the files backup stops before its end marker")
    files.write_bytes(whole_files)
    private.write_bytes(whole_private[:700] + bytes(2048))                    # an archive broken inside, though it ends in zeros
    assert refused(lab, lab.rollback(), before, "the files backup does not read to its end")
    private.write_bytes(whole_private)
    dump.write_bytes(whole_dump[: len(whole_dump) // 2])
    assert refused(lab, lab.rollback(), before, "the database backup does not read to its end")
    dump.write_bytes(whole_dump)
    private.rename(private.with_suffix(".gone"))
    assert refused(lab, lab.rollback(), before, "backup file missing")
    private.with_suffix(".gone").rename(private)
    sealed = dump.with_name(dump.name.replace("database.sql.gz", "database-enc.sql.gz"))
    sealed.write_bytes(whole_dump)
    text = lab.rec.read_text()
    lab.rec.write_text(text.replace(f"DB_BACKUP={dump}", f"DB_BACKUP={sealed}"))
    out = lab.rollback()                                                      # the reason given is the real one, not a later symptom
    assert verdict(out).startswith("ROLLBACK-FAILED: encrypted backup but no backup_encryption_key in site_config") and lab.head() == lab.B
    lab.rec.write_text(text)
    sealed.unlink()
    (lab.app / "version").write_text("edited on the box")                     # and a hand-edited app is not thrown away on the way back
    out = lab.rollback()
    assert "frappe has local changes that are not disposable" in out and lab.head() == lab.B and "schema of" in lab.db() and "mysql -e" not in lab.calls()


def test_an_encrypted_backup_set_is_read_and_put_back_with_the_sites_key(lab):
    if not shutil.which("gpg"):
        pytest.skip("gpg is not installed")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    rec, text = lab.record(), lab.rec.read_text()
    for name in ("DB_BACKUP", "FILES_BACKUP", "PRIVATE_BACKUP"):             # the same set, as the framework writes it when the site encrypts its backups
        plain = Path(rec[name])
        sealed = plain.with_name(plain.name.replace("database.sql.gz", "database-enc.sql.gz").replace("-files.tar", "-files-enc.tar"))
        subprocess.run(["gpg", "--batch", "--yes", "--quiet", "--symmetric", "--cipher-algo", "AES256", "--pinentry-mode", "loopback",
                        "--passphrase", "lab-key-123", "-o", str(sealed), str(plain)], env=lab.env, check=True, capture_output=True)
        text = text.replace(f"{name}={plain}", f"{name}={sealed}")
    lab.rec.write_text(text)
    conf, one = lab.site / "site_config.json", lab.site / "public" / "files" / "one.txt"
    one.write_text("changed after the upgrade\n")
    lab.sell("a sale on the new release")
    lab.later(2)
    conf.write_text('{"db_name": "lab_database_that_does_not_exist", "backup_encryption_key": "another key"}')
    before = lab.snapshot()
    assert refused(lab, lab.rollback(), before, "the database backup does not read to its end") and "mysql -e" not in lab.calls()
    conf.write_text('{"db_name": "lab_database_that_does_not_exist", "backup_encryption_key": "lab-key-123"}')
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and "backup read to its end: ok" in out
    assert lab.head() == lab.A and lab.db() == "opening stock\n" and one.read_text() == "public one\n"


def test_a_bench_that_carries_other_sites_is_not_returned_one_site_at_a_time(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    other = lab.bench / "sites" / "records.local"
    other.mkdir()
    (other / "site_config.json").write_text('{"db_name": "another"}')         # as on the hub: the fleet's own records beside the shop's
    lab.later(2)
    before = lab.snapshot()
    assert refused(lab, lab.rollback(), before, "also carries records.local")
    assert verdict(lab.rollback(RESTORE="0")).startswith("ROLLBACK-OK") and lab.head() == lab.A     # the code alone may still go back, by a person's choice


def test_an_upgrade_whose_backup_is_not_whole_does_not_start(lab):
    lab.fail("backup")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-FAILED: backup" and lab.head() == lab.A and not lab.rec.exists()
    lab.mend("backup")
    stubs = Path(lab.env["PATH"].split(":")[0])
    real = (stubs / "bench").read_text()
    (stubs / "bench").write_text(real.replace('gzip -c "$LAB/db" > "$d/$s-lab-database.sql.gz"', 'gzip -c "$LAB/db" | head -c 10 > "$d/$s-lab-database.sql.gz"'))
    out = lab.upgrade(lab.B)                                                  # a dump cut short (a full disk): caught before anything stops
    assert verdict(out).startswith("UPGRADE-FAILED: backup:") and "does not read to its end" in out and lab.head() == lab.A and not lab.rec.exists()
    (stubs / "bench").write_text(real.replace('gzip -c "$LAB/db" > "$d/$s-lab-database.sql.gz"', ': no dump written'))
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-FAILED: backup: no database dump") and lab.head() == lab.A and "systemctl stop" not in lab.calls()


def test_a_safety_dump_that_is_not_whole_stops_the_rollback_before_the_drop(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.sell("a sale on the new release")
    lab.later(2)
    stubs = Path(lab.env["PATH"].split(":")[0])
    real = (stubs / "bench").read_text()
    (stubs / "bench").write_text(real.replace('gzip -c "$LAB/db" > "$d/$s-lab-database.sql.gz"', 'gzip -c "$LAB/db" | head -c 10 > "$d/$s-lab-database.sql.gz"'))
    out = lab.rollback()                                                      # the disk fills while what is there is being held
    assert verdict(out).startswith("ROLLBACK-FAILED: the safety backup does not read to its end") and out.splitlines()[-1] == "restarting services after failure"
    assert "a sale on the new release" in lab.db() and "mysql -e" not in lab.calls() and lab.head() == lab.B and "ROLLBACK_STARTED" not in lab.record()
    (stubs / "bench").write_text(real)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK")


# ---- a copy: a fork that adds nothing, taken from its upstream

def add_copy(lab, name="lending", owner="frappe", own_change=False):
    """An upstream with U1..U3; its fork merged U2 (adding nothing, or one change of its own); the bench deployed at that merge."""
    def commit(repo, msg, **files):
        for rel, text in files.items():
            (repo / rel).write_text(text)
        lab.git("add", "-A", cwd=repo)
        lab.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "commit", "-q", "--allow-empty", "-m", msg, cwd=repo)
        return lab.git("rev-parse", "HEAD", cwd=repo)
    up = lab.root / "remotes" / owner / name
    up.mkdir(parents=True)
    lab.git("init", "-q", "-b", "develop", cwd=up)
    commit(up, "U1", version="U1")
    fork = lab.root / "remotes" / "deldesir" / name
    lab.git("clone", "-q", str(up), str(fork), cwd=lab.root)
    commit(fork, "the fork's start", **({"local": "a change of the fork's own"} if own_change else {}))
    u2 = commit(up, "U2", version="U2")
    lab.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "pull", "-q", "--no-rebase", "--no-ff", "origin", "develop", cwd=fork)
    merge = lab.git("rev-parse", "HEAD", cwd=fork)
    u3 = commit(up, "U3", version="U3")
    app = lab.bench / "apps" / name
    lab.git("clone", "-q", str(fork), str(app), cwd=lab.root)
    lab.git("checkout", "-q", "-B", "develop", merge, cwd=app)
    with (lab.bench / "sites" / "apps.txt").open("a") as f:
        f.write(f"{name}\n")
    return app, u2, merge, u3


def upgrade_with(lab, **pins) -> str:
    (lab.root / "manifest").write_text("release=lab\n" + "".join(f"{a}={c}\n" for a, c in pins.items()))
    return lab._run("bench-upgrade.sh", MANIFEST=str(lab.root / "manifest"))


def test_a_copy_moves_from_its_forks_merge_to_upstreams_commit(lab):
    app, _, merge, u3 = add_copy(lab)
    out = upgrade_with(lab, frappe=lab.B, lending=u3)
    assert verdict(out).startswith("UPGRADE-OK"), out
    assert lab.git("rev-parse", "HEAD", cwd=app) == u3
    assert lab.git("rev-parse", "--abbrev-ref", "HEAD", cwd=app) == "develop"
    assert "lending: taken from its upstream" in out and "moves to upstream's commit" in out
    assert lab.git("remote", cwd=app) == "origin"            # fetched as an address: no remote added
    assert lab.head() == lab.B


def test_a_copy_already_on_upstream_fast_forwards_as_any_app(lab):
    app, _, _, u3 = add_copy(lab)
    assert verdict(upgrade_with(lab, frappe=lab.B, lending=u3)).startswith("UPGRADE-OK")
    out = upgrade_with(lab, frappe=lab.C, lending=u3)
    assert verdict(out).startswith("UPGRADE-OK"), out
    assert "moves to upstream's commit" not in out
    assert lab.git("rev-parse", "HEAD", cwd=app) == u3


def test_a_fork_with_a_change_of_its_own_is_never_moved_to_upstream(lab):
    app, _, merge, u3 = add_copy(lab, own_change=True)
    out = upgrade_with(lab, frappe=lab.B, lending=u3)
    assert verdict(out).startswith("UPGRADE-FAILED") and "lending: follows its upstream" in verdict(out), out
    assert lab.git("rev-parse", "HEAD", cwd=app) == merge
    assert lab.head() == lab.A                               # refused before anything moved
    assert "systemctl stop" not in lab.calls()


def test_an_app_that_follows_the_forks_is_not_moved_off_a_diverged_commit(lab):
    """The move is for the apps that follow an upstream; one of ours on a commit the target lacks stops the run as before."""
    lab.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "commit", "-q", "--allow-empty", "-m", "a box's own", cwd=lab.app)
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-FAILED") and "frappe: target commit is not a fast-forward" in verdict(out), out


def test_a_preflight_on_a_copy_changes_nothing(lab):
    app, _, merge, u3 = add_copy(lab)
    (lab.root / "manifest").write_text(f"release=lab\nfrappe={lab.B}\nlending={u3}\n")
    out = lab._run("bench-upgrade.sh", MANIFEST=str(lab.root / "manifest"), PREFLIGHT_ONLY="1")
    assert verdict(out).startswith("PREFLIGHT-OK"), out
    assert lab.git("rev-parse", "HEAD", cwd=app) == merge and lab.head() == lab.A
    assert lab.git("remote", cwd=app) == "origin"


# ---- a copy: the cases an independent reading of the first version found

DAY = 86400


def _git(lab, cwd, *args, when=None):
    env = dict(lab.env)
    if when is not None:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"@{int(when)} +0000"
    return subprocess.run(["git", "-c", "user.name=lab", "-c", "user.email=lab@example.test", *args], cwd=cwd, env=env,
                          check=True, capture_output=True, text=True).stdout.strip()


def _commit(lab, repo, msg, when=None, **files):
    for rel, text in files.items():
        (repo / rel).write_text(text)
    _git(lab, repo, "add", "-A")
    _git(lab, repo, "commit", "-q", "--allow-empty", "-m", msg, when=when)
    return _git(lab, repo, "rev-parse", "HEAD")


def _upstream_and_fork(lab, owner, name):
    up = lab.root / "remotes" / owner / name
    up.mkdir(parents=True)
    _git(lab, up, "init", "-q", "-b", "develop")
    fork = lab.root / "remotes" / "deldesir" / name
    return up, fork


def _deploy(lab, src, name, sha, depth1=False, dirname=None):
    """As bench get-app clones: the remote named upstream; depth 1 when asked."""
    app = lab.bench / "apps" / (dirname or name)
    if depth1:
        _git(lab, lab.root, "clone", "-q", "--depth", "1", "--branch", "develop", "--origin", "upstream", f"file://{src}", str(app))
    else:
        _git(lab, lab.root, "clone", "-q", "--origin", "upstream", str(src), str(app))
        _git(lab, app, "checkout", "-q", "-B", "develop", sha)
    with (lab.bench / "sites" / "apps.txt").open("a") as f:
        f.write(f"{dirname or name}\n")
    return app


def _fork_merges_u2(lab, owner="frappe", name="lending", when=None):
    """U1 upstream; the fork starts and merges U2; returns (up, fork, merge)."""
    w = when or {}
    up, fork = _upstream_and_fork(lab, owner, name)
    _commit(lab, up, "U1", when=w.get("u1"), version="1")
    _git(lab, lab.root, "clone", "-q", str(up), str(fork))
    _commit(lab, fork, "the fork's start", when=w.get("start"))
    _commit(lab, up, "U2", when=w.get("u2"), version="2")
    _git(lab, fork, "pull", "-q", "--no-rebase", "--no-ff", "origin", "develop")
    if w.get("merge"):
        _git(lab, fork, "commit", "-q", "--amend", "--no-edit", "--date", f"@{int(w['merge'])}", when=w["merge"])
    return up, fork, _git(lab, fork, "rev-parse", "HEAD")


def test_a_fork_that_reverted_an_upstream_commit_is_not_moved(lab):
    up, fork, _ = _fork_merges_u2(lab)
    u2 = _git(lab, up, "rev-parse", "HEAD")
    _git(lab, fork, "revert", "--no-edit", u2)                 # the fork's own change: U2 taken back out
    revert = _git(lab, fork, "rev-parse", "HEAD")
    u3 = _commit(lab, up, "U3", version="3")
    app = _deploy(lab, fork, "lending", revert)
    out = upgrade_with(lab, frappe=lab.B, lending=u3)
    assert verdict(out).startswith("UPGRADE-FAILED") and "lending: follows its upstream" in verdict(out), out
    assert _git(lab, app, "rev-parse", "HEAD") == revert
    assert "systemctl stop" not in lab.calls()


def test_an_app_whose_folder_is_not_its_repository_name_is_taken_from_upstream(lab):
    """marley installs as healthcare: the table is keyed by the folder, the address by the repository."""
    up, fork, merge = _fork_merges_u2(lab, owner="earthians", name="marley")
    u3 = _commit(lab, up, "U3", version="3")
    app = _deploy(lab, fork, "marley", merge, dirname="healthcare")
    out = upgrade_with(lab, frappe=lab.B, healthcare=u3)
    assert verdict(out).startswith("UPGRADE-OK"), out
    assert "healthcare: taken from its upstream" in out and "/earthians/marley" in out
    assert _git(lab, app, "rev-parse", "HEAD") == u3


def test_a_shallow_copy_moves_through_the_year_back_fetch_and_comes_back_by_the_rollback(lab):
    now = time.time()
    up, fork, merge = _fork_merges_u2(lab, when={"u1": now - 90 * DAY, "start": now - 80 * DAY,
                                                 "u2": now - 30 * DAY, "merge": now - 5 * DAY})
    u3 = _commit(lab, up, "U3", when=now - DAY, version="3")
    app = _deploy(lab, fork, "lending", merge, depth1=True)
    assert _git(lab, app, "rev-parse", "--is-shallow-repository") == "true"
    (lab.root / "manifest").write_text(f"release=lab\nfrappe={lab.B}\nlending={u3}\n")
    pre = lab._run("bench-upgrade.sh", MANIFEST=str(lab.root / "manifest"), PREFLIGHT_ONLY="1")
    assert verdict(pre).startswith("PREFLIGHT-OK") and "move to the upstream commit" in verdict(pre), pre
    assert _git(lab, app, "rev-parse", "HEAD") == merge
    out = upgrade_with(lab, frappe=lab.B, lending=u3)
    assert verdict(out).startswith("UPGRADE-OK"), out
    assert _git(lab, app, "rev-parse", "HEAD") == u3
    back = lab.rollback()
    assert verdict(back).startswith("ROLLBACK-OK"), back
    assert _git(lab, app, "rev-parse", "HEAD") == merge


def test_a_shallow_copy_with_a_mark_for_a_commit_it_never_got_still_moves(lab):
    now = time.time()
    up, fork, merge = _fork_merges_u2(lab, when={"u1": now - 90 * DAY, "start": now - 80 * DAY,
                                                 "u2": now - 30 * DAY, "merge": now - 5 * DAY})
    u2 = _git(lab, up, "rev-parse", "HEAD")
    u3 = _commit(lab, up, "U3", when=now - DAY, version="3")
    app = _deploy(lab, fork, "lending", merge, depth1=True)
    with (app / ".git" / "shallow").open("a") as f:
        f.write(f"{u2}\n")
    assert subprocess.run(["git", "-C", str(app), "cat-file", "-e", u2], capture_output=True).returncode != 0
    out = upgrade_with(lab, frappe=lab.B, lending=u3)
    assert verdict(out).startswith("UPGRADE-OK"), out
    assert _git(lab, app, "rev-parse", "HEAD") == u3


def test_a_shallow_copy_whose_merge_base_is_out_of_reach_is_refused_before_the_stop(lab):
    now = time.time()
    up, fork, merge = _fork_merges_u2(lab, when={"u1": now - 900 * DAY, "start": now - 800 * DAY,
                                                 "u2": now - 500 * DAY, "merge": now - 5 * DAY})
    u3 = _commit(lab, up, "U3", when=now - DAY, version="3")
    app = _deploy(lab, fork, "lending", merge, depth1=True)
    out = upgrade_with(lab, frappe=lab.B, lending=u3)
    assert verdict(out).startswith("UPGRADE-FAILED") and "lending: follows its upstream" in verdict(out), out
    assert "no merge base with the target in reach" in out
    assert _git(lab, app, "rev-parse", "HEAD") == merge
    assert "systemctl stop" not in lab.calls()


def test_a_detached_copy_is_not_moved_and_its_branch_is_left_alone(lab):
    up, fork, merge = _fork_merges_u2(lab)
    u3 = _commit(lab, up, "U3", version="3")
    app = _deploy(lab, fork, "lending", merge)
    own = _commit(lab, app, "a hotfix of the box's own on develop", hotfix="y")
    _git(lab, app, "checkout", "-q", "--detach", merge)
    out = upgrade_with(lab, frappe=lab.B, lending=u3)
    assert verdict(out).startswith("UPGRADE-FAILED") and "detached HEAD" in verdict(out), out
    assert _git(lab, app, "rev-parse", "develop") == own
    assert _git(lab, app, "rev-parse", "HEAD") == merge


def test_a_release_naming_a_fork_commit_is_fetched_from_the_fork(lab):
    """A release captured before the copies came from upstream names the fork's merge; a box without it fetches it from the fork."""
    up, fork, old = _fork_merges_u2(lab)
    app = _deploy(lab, fork, "lending", old)
    _commit(lab, up, "U3", version="3")
    _git(lab, fork, "pull", "-q", "--no-rebase", "--no-ff", "origin", "develop")
    newer = _git(lab, fork, "rev-parse", "HEAD")
    out = upgrade_with(lab, frappe=lab.B, lending=newer)
    assert verdict(out).startswith("UPGRADE-OK"), out
    assert _git(lab, app, "rev-parse", "HEAD") == newer


def test_a_copy_installed_ahead_of_the_release_is_told_so_and_not_moved(lab):
    up, _ = _upstream_and_fork(lab, "frappe", "lending")
    _commit(lab, up, "U1", version="1")
    u2 = _commit(lab, up, "U2", version="2")
    u3 = _commit(lab, up, "U3", version="3")
    app = _deploy(lab, up, "lending", u3)                        # installed from upstream's newer head
    out = upgrade_with(lab, frappe=lab.B, lending=u2)
    assert verdict(out).startswith("UPGRADE-FAILED") and "ahead of the release" in verdict(out), out
    assert _git(lab, app, "rev-parse", "HEAD") == u3
    assert "systemctl stop" not in lab.calls()


# ---- Python, uv and the bench command

LINE = "cpython-3.14-linux-x86_64-gnu"


def named() -> dict:
    """The releases a new bench starts with, which an upgrade must bring to an old one."""
    text = (SCRIPTS.parent / "roles" / "erpnext" / "defaults" / "main.yml").read_text()
    return {k: re.search(rf'^erpnext_{k}_version: "(.+)"$', text, re.M).group(1) for k in ("python", "uv", "bench")}


class Tools:
    """A bench as the role leaves it: its env on the Python release line's folder, uv and bench from pipx."""
    OLD = {"python": "3.14.5", "uv": "0.11.17", "bench": "5.29.1", "certifi": "2026.5.20"}

    def __init__(self, lab, **versions):
        self.lab, v = lab, {**self.OLD, **versions}
        self.pythons = lab.root / ".local" / "share" / "uv" / "python"
        self.venvs = lab.root / ".local" / "share" / "pipx" / "venvs"
        # -V says the version; anything else loads what it is asked, unless the lab says this version cannot
        (lab.root / "lab-python").write_text('''#!/bin/bash
v=$1; shift; [ "$v" = broken ] && exit 1
[ "$1" = -V ] && { echo "Python $v"; exit 0; }
[[ "$*" == *tried*' env '* ]] && { [ -e "$LAB/cannot-load-$v" ] && echo "cannot load frappe ImportError"; echo tried; }
exit 0
''')
        (lab.root / "lab-python").chmod(0o755)
        d = self.pythons / f"cpython-{v['python']}-linux-x86_64-gnu" / "bin"
        d.mkdir(parents=True)
        (d / "python3.14").write_text(f'#!/bin/bash\nexec "$LAB/lab-python" {v["python"]} "$@"\n')
        (d / "python3.14").chmod(0o755)
        (self.pythons / LINE).symlink_to(d.parent)
        env = lab.bench / "env" / "bin" / "python"
        env.unlink()
        env.symlink_to(self.pythons / LINE / "bin" / "python3.14")
        self.install("uv", uv=v["uv"])
        self.install("frappe-bench", **{"frappe-bench": v["bench"], "certifi": v["certifi"]})
        # the rest of bench's own packages, as new as they come: only what is older moves
        others = re.search(r'BENCH_PACKAGES="([^"]+)"', (SCRIPTS / "bench-upgrade.sh").read_text()).group(1).split()
        self.install("frappe-bench", **{p.split("==")[0]: "9999" for p in others if not p.startswith(("frappe-bench=", "certifi="))})
        (lab.root / ".local" / "bin").mkdir()
        (lab.root / ".local" / "bin" / "bench").symlink_to(self.venvs / "frappe-bench" / "bin" / "bench")

    def install(self, venv: str, **packages) -> None:
        home = self.venvs / venv
        (home / "bin").mkdir(parents=True, exist_ok=True)
        (home / "bin" / "python").write_text(VENV_PYTHON)
        (home / "bin" / "python").chmod(0o755)
        (home / "bin" / "bench").write_text(STUBS["bench"])
        (home / "bin" / "bench").chmod(0o755)
        for name, version in packages.items():
            d = home / "site" / f"{name.lower().replace('-', '_')}.dist-info"
            d.mkdir(parents=True, exist_ok=True)
            (d / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        if not (home / "pipx_metadata.json").exists():
            (home / "pipx_metadata.json").write_text(json.dumps({"main_package": {"package": venv, "package_version": packages[venv]}}))

    def version(self, venv: str, name: str) -> str:
        return (self.venvs / venv / "site" / f"{name.replace('-', '_')}.dist-info" / "METADATA").read_text().split("Version: ")[-1].strip()

    def now(self) -> dict:
        python = subprocess.run([str(self.lab.bench / "env" / "bin" / "python"), "-V"], env=self.lab.env, capture_output=True, text=True).stdout.split()
        return {"python": python[-1] if python else None, "uv": self.version("uv", "uv"), "bench": self.version("frappe-bench", "frappe-bench"),
                "certifi": self.version("frappe-bench", "certifi")}

    def listed(self) -> dict:
        """What `pipx list` would say."""
        return {k: json.loads((self.venvs / v / "pipx_metadata.json").read_text())["main_package"]["package_version"] for k, v in (("uv", "uv"), ("bench", "frappe-bench"))}


@pytest.fixture
def tools(lab):
    yield Tools(lab)
    assert not list((lab.root / "stage").iterdir()) and not list((lab.root / ".local").rglob(".back*"))     # nothing is left behind, however the runs ended


def test_an_upgrade_brings_the_named_python_uv_and_bench(lab, tools):
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK", out
    now, want = tools.now(), named()
    assert {k: now[k] for k in want} == want and now["certifi"] != Tools.OLD["certifi"]             # and the packages bench brings
    assert tools.version("frappe-bench", "click") == "9999"                                         # one that is newer already is not taken back
    assert tools.listed() == {"uv": want["uv"], "bench": want["bench"]}
    assert f"Python {want['python']}, uv {want['uv']}, bench {want['bench']}" in out
    calls = lab.calls()
    stop, start = calls.index("systemctl stop"), calls.index("systemctl start")
    real = calls.index(f"uv python install --install-dir {tools.pythons}")
    assert calls.rindex("wheel") < stop and calls.rindex("pip frappe-bench install") < stop < real < start    # Python alone waits for the stop
    assert lab.head() == lab.B and "pipx " not in calls
    pip = [line for line in calls.splitlines() if line.startswith("pip ") and not line.endswith(" check")]
    assert len(pip) == 6 and all("--no-deps" in line for line in pip) and all("--no-index" in line for line in pip if " install " in line)   # exactly what is named, and nothing fetched after the download
    rec = lab.record()
    assert (rec["PREV_PYTHON"], rec["PREV_UV"], rec["PREV_BENCH"]) == (Tools.OLD["python"], Tools.OLD["uv"], Tools.OLD["bench"])
    lab.later(24)
    out = lab.upgrade(lab.C)                                                  # the next upgrade finds them there and moves the apps alone
    assert verdict(out) == "UPGRADE-OK" and tools.now() == now and "TOOLS_HELD" not in lab.record() and "wheel" not in lab.calls()[len(calls):]


def test_a_preflight_says_what_would_move_and_changes_nothing(lab, tools):
    def everything():
        return sorted((str(p), p.lstat().st_mtime_ns, p.is_symlink() and os.readlink(p)) for p in (lab.root / ".local").rglob("*"))
    before, want = everything(), named()
    out = lab.upgrade(lab.B, PREFLIGHT_ONLY="1")
    assert verdict(out).startswith("PREFLIGHT-OK") and verdict(out).endswith("nothing was changed"), out
    for name in want:
        assert f"{name.replace('python', 'Python')} {Tools.OLD[name]} -> {want[name]}" in verdict(out)
    assert "certifi 2026.5.20 -> " in out
    assert everything() == before and lab.head() == lab.A and "systemctl" not in lab.calls() and not lab.rec.exists()


@pytest.mark.parametrize("what, says", [("uv", "uv"), ("frappe-bench", "bench"), ("python", "Python")])
def test_a_download_that_fails_leaves_the_old_one_in_use_and_the_till_up(lab, tools, what, says):
    lab.fail(f"get-{what}")
    for how in ({"PREFLIGHT_ONLY": "1"}, {}):
        out = lab.upgrade(lab.B, **how)
        assert verdict(out).startswith("UPGRADE-FAILED") and says in verdict(out) and "could not be downloaded" in verdict(out) and "nothing was stopped" in verdict(out), out
        assert tools.now() == Tools.OLD and lab.head() == lab.A and "systemctl" not in lab.calls()
    lab.mend(f"get-{what}")
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "STARTED_AFTER" not in lab.record()


@pytest.mark.parametrize("how", ["does nothing", "lacks a package"])
def test_a_bench_that_does_not_work_is_found_in_a_copy_by_the_preflight_too(lab, tools, how):
    lab.fail("check") if how == "lacks a package" else (lab.root / f"broken-bench-{named()['bench']}").touch()
    for mode in ({"PREFLIGHT_ONLY": "1"}, {}):
        out = lab.upgrade(lab.B, **mode)
        assert verdict(out) == f"UPGRADE-FAILED: bench {named()['bench']} was downloaded and does not work here. The one in use stays, and nothing was stopped", out
        assert tools.now() == Tools.OLD and tools.listed() == {"uv": Tools.OLD["uv"], "bench": Tools.OLD["bench"]}
        assert lab.head() == lab.A and "systemctl" not in lab.calls()
    assert not list(lab.hold.rglob("tools.tgz"))                              # nothing changed, so nothing is held


def test_a_uv_and_bench_that_cannot_be_held_whole_are_not_changed(lab, tools):
    (lab.root / "cut-archive").touch()
    out = lab.upgrade(lab.B)
    assert "could not be held for the rollback" in verdict(out) and tools.now() == Tools.OLD and "systemctl" not in lab.calls()
    assert "TOOLS_HELD" not in lab.record()


def cut_short(lab, tools, signal="KILL", where="swap-frappe-bench"):
    """An upgrade that ends while the new bench goes in, with the old one gone already."""
    (tools.venvs / ".back.Q1w2E3").mkdir()                                    # what an earlier cut left of a put-back
    (lab.root / f"{signal}-in-{where}").touch()
    out = lab.upgrade(lab.B)
    for left in (lab.root / "stage").iterdir():                               # what a killed run could not remove
        os.utime(left, (1, 1))
    return out


def test_an_upgrade_cut_short_while_bench_changes_is_put_right_by_the_next_one(lab, tools):
    assert verdict(cut_short(lab, tools)) == ""                               # a power cut leaves no verdict
    assert not (tools.venvs / "frappe-bench" / "site" / "frappe_bench.dist-info").exists() and "systemctl" not in lab.calls()
    first = lab.record()
    out = lab.upgrade(lab.B, PREFLIGHT_ONLY="1")
    assert verdict(out).startswith("PREFLIGHT-OK") and f"the upgrade begun {first['STAMP']} was cut short" in out and lab.record() == first
    lab.later(24)
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and "the ones it held are back" in out, out
    rec = lab.record()
    assert (rec["PREV_UV"], rec["PREV_BENCH"]) == (Tools.OLD["uv"], Tools.OLD["bench"]) and "STARTED_AFTER" not in rec
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and tools.now() == {**Tools.OLD, "python": named()["python"]}


@pytest.mark.parametrize("restore", ["1", "0"])
def test_an_upgrade_cut_short_while_bench_changes_is_undone_by_a_rollback(lab, tools, restore):
    cut_short(lab, tools)
    out = lab.rollback(RESTORE=restore, SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK"), out
    assert tools.now() == Tools.OLD and lab.head() == lab.A and lab.db().startswith("opening stock\n")
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"


def test_an_upgrade_ended_from_outside_puts_uv_and_bench_back_itself(lab, tools):
    out = cut_short(lab, tools, "TERM")
    assert verdict(out).startswith("UPGRADE-FAILED: the run was ended from outside") and verdict(out).endswith("The uv and bench of before are back"), out
    assert tools.now() == Tools.OLD and "TOOLS_HELD" not in lab.record() and "systemctl" not in lab.calls()


def test_an_upgrade_ended_once_the_new_python_is_in_puts_all_three_back(lab, tools):
    (lab.root / "TERM-in-put-python").touch()
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-BACK: the run was ended from outside") and tools.now() == Tools.OLD, out
    assert lab.calls().splitlines()[-1].startswith("systemctl start")


def test_what_an_upgrade_that_reached_the_apps_holds_is_left_to_the_rollback(lab, tools):
    lab.left_mixed(lab.B, "build")
    new = tools.now()
    assert new["bench"] == named()["bench"] and Path(lab.record()["TOOLS_HELD"]).exists()       # the apps moved, so the bench that goes with them stays
    first = lab.record()
    lab.later(24)
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and "cut short" not in out and tools.now() == new and Path(first["TOOLS_HELD"]).exists()


@pytest.mark.parametrize("when", ["systemctl-stop", "systemctl-start"])
def test_a_run_ended_during_the_stop_or_during_its_own_repair_still_starts_the_services(lab, when):
    if when == "systemctl-start":
        lab.fail("build")
    for run, says in ((lambda: lab.upgrade(lab.B), "UPGRADE-BACK"), (lab.rollback, "ROLLBACK-FAILED")):
        (lab.root / f"TERM-in-{when}").touch()
        out = run()
        assert lab.calls().splitlines()[-1].startswith("systemctl start") and len(re.findall("-(?:FAILED|BACK):", out)) == 1 and verdict(out).startswith(says), out
        assert not (lab.root / f"TERM-in-{when}").exists() and not lab.open.exists()
        if when == "systemctl-start":
            lab.mend("build")
        lab.later(1)
        if says == "UPGRADE-BACK":                                            # an upgrade that stays, for the rollback to undo
            assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
            lab.later(1)
            if when == "systemctl-start":
                lab.fail("build")


def test_a_run_ended_from_outside_does_not_leave_the_services_stopped(lab, tools):
    (lab.root / "TERM-in-build").touch()
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-BACK: the run was ended from outside") and lab.calls().splitlines()[-1].startswith("systemctl start"), out
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    (lab.root / "TERM-in-build").touch()
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-FAILED: the run was ended from outside") and lab.calls().splitlines()[-1].startswith("systemctl start"), out
    assert verdict(lab.rollback(SAME_CODE_OK="1")).startswith("ROLLBACK-OK") and lab.db() == "opening stock\n"


def test_a_rollback_builds_from_no_bundles_and_keeps_those_there_until_it_has(lab):
    def bundles():
        return {str(p.relative_to(lab.assets)): p.read_text().strip() for p in lab.assets.rglob("*") if p.is_file()}
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    new = bundles()
    assert set(new.values()) == {lab.B}
    lab.later(1)
    lab.fail("build")
    assert verdict(lab.rollback()) == "ROLLBACK-FAILED: build" and bundles() == new       # a site with the newer bundles, not one with a piece of the older
    lab.mend("build")
    (lab.root / "KILL-in-build").touch()
    lab.rollback(SAME_CODE_OK="1")
    assert set(bundles()) == {f"{p}.before" if p == "assets.json" else p.replace("dist", "dist.before") for p in new}
    (lab.assets / "frappe" / "dist").mkdir()                                  # the piece it had built by then
    (lab.assets / "frappe" / "dist" / "desk.js").write_text("piece\n")
    lab.fail("build")
    assert verdict(lab.rollback(SAME_CODE_OK="1")) == "ROLLBACK-FAILED: build" and bundles() == new     # the whole ones, after a power cut too
    lab.mend("build")
    out = lab.rollback(SAME_CODE_OK="1")
    assert verdict(out).startswith("ROLLBACK-OK") and bundles() == dict.fromkeys(new, lab.A), out
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    (lab.root / "KILL-in-build").touch()
    lab.rollback(RESTORE="0")
    lab.later(1)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK" and bundles() == dict.fromkeys(new, lab.C)      # an upgrade leaves none of an earlier day aside


def test_an_upgrade_and_a_rollback_add_swap_for_the_build_where_memory_is_short(lab):
    for name, body in (("fallocate", 'touch "$3"'), ("swapon", ""), ("swapoff", "")):
        (lab.root / "stubs" / name).write_text(f'#!/bin/bash\necho "{name}" >> "$LAB/calls"\n{body}\n')
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "swapon" not in lab.calls()      # enough memory: none
    (lab.root / "meminfo").write_text("MemAvailable:    2000000 kB\nSwapTotal:             0 kB\n")
    lab.later(1)
    for run in (lab.rollback, lambda: lab.upgrade(lab.B)):
        done = len(lab.calls())
        assert verdict(run()).split()[0] in ("ROLLBACK-OK", "UPGRADE-OK")
        calls = lab.calls()[done:]
        assert calls.index("swapon") < calls.index("bench build") < calls.index("swapoff") and not (lab.root / "swap").exists()
        lab.later(1)
    for run, says in ((lambda: lab.upgrade(lab.C), "UPGRADE-BACK: build"), (lab.rollback, "ROLLBACK-FAILED: build")):      # and it goes when the build fails
        lab.fail("build")
        done = len(lab.calls())
        assert verdict(run()).startswith(says) and "swapoff" in lab.calls()[done:] and not (lab.root / "swap").exists()
        lab.mend("build")
        lab.later(1)
        if says.startswith("UPGRADE"):
            assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK"
            lab.later(1)
    (lab.root / "swap").touch()                                               # another run's swap
    lab.upgrade(lab.B, PREFLIGHT_ONLY="1")
    assert (lab.root / "swap").exists()


def test_a_uv_that_does_not_run_is_replaced(lab, tools):
    (tools.venvs / "uv" / "site" / "uv.dist-info" / "METADATA").unlink()
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and f"uv (it does not run) -> {named()['uv']}" in out and tools.now()["uv"] == named()["uv"]


def test_a_bench_that_does_not_run_stops_the_upgrade_with_the_reason(lab, tools):
    (tools.venvs / "frappe-bench" / "site" / "frappe_bench.dist-info" / "METADATA").unlink()
    for mode in ({"PREFLIGHT_ONLY": "1"}, {}):
        assert verdict(lab.upgrade(lab.B, **mode)).startswith("UPGRADE-FAILED: the bench command does not run") and "systemctl" not in lab.calls()


def test_a_python_that_cannot_load_an_app_is_not_put_in(lab, tools):
    (lab.root / f"cannot-load-{named()['python']}").touch()
    for how in ({"PREFLIGHT_ONLY": "1"}, {}):
        out = lab.upgrade(lab.B, **how)
        assert "cannot load what the one in use does" in verdict(out) and "cannot load frappe" in out
        assert tools.now() == Tools.OLD and "systemctl" not in lab.calls()
    (lab.root / f"cannot-load-{Tools.OLD['python']}").touch()                 # an app the old one cannot load either is no fault of the new one
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"


def test_a_python_that_cannot_be_put_in_place_gives_way_to_the_old_one_and_the_services_start(lab, tools):
    lab.fail("put-python")
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-BACK: Python") and lab.calls().splitlines()[-1].startswith("systemctl start"), out
    assert tools.now()["python"] == Tools.OLD["python"] and lab.head() == lab.A and "schema of" not in lab.db()
    assert tools.now() == Tools.OLD                                           # the three go together
    assert not list(lab.hold.rglob("tools.tgz"))
    lab.mend("put-python")
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and tools.now()["python"] == named()["python"]
    assert "STARTED_AFTER" not in lab.record() and lab.record()["PREV_BENCH"] == Tools.OLD["bench"]  # the night before had touched no app and no data
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and tools.now()["bench"] == Tools.OLD["bench"]


def test_a_rollback_puts_uv_and_bench_back_and_says_python_stays(lab, tools):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    want = named()
    lab.later(5)
    new = tools.now()
    plan = lab.rollback(DRY_RUN="1")
    stays = f"Python stays at {want['python']}, it was {Tools.OLD['python']} before the upgrade"
    assert verdict(plan) == "ROLLBACK-PLAN-OK" and stays in plan and tools.now() == new
    assert f"uv {want['uv']} -> {Tools.OLD['uv']} and bench {want['bench']} -> {Tools.OLD['bench']}" in plan
    out = lab.rollback()
    assert verdict(out) == f"ROLLBACK-OK (the upgrade to release lab is undone). {stays}", out
    assert tools.now() == {**Tools.OLD, "python": want["python"]} and tools.listed() == {"uv": Tools.OLD["uv"], "bench": Tools.OLD["bench"]}
    assert lab.head() == lab.A and lab.db() == "opening stock\n"
    ran = [line for line in (lab.root / "ran").read_text().splitlines() if line.endswith((" setup requirements", " build"))]
    assert ran == [f"{v} {what}" for v in (want["bench"], Tools.OLD["bench"]) for what in ("setup requirements", "build")]      # the old bench rebuilds the old release
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and {k: tools.now()[k] for k in want} == want      # and the way forward is open again


def test_a_rollback_goes_on_when_the_held_uv_and_bench_cannot_come_back(lab, tools):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    new = tools.now()
    lab.later(5)
    lab.fail("unpack")
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and "uv and bench could not be put back" in verdict(out)
    assert tools.now() == new and lab.head() == lab.A and lab.db() == "opening stock\n"     # the newer ones still work: nothing half unpacked over them
    lab.mend("unpack")
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    assert "TOOLS_HELD" not in lab.record()                                   # nothing moved, so there is nothing to put back
    out = lab.rollback()
    assert verdict(out) == "ROLLBACK-OK (the upgrade to release lab is undone)" and tools.now() == new


def test_a_rollback_says_so_when_the_held_uv_and_bench_are_gone(lab, tools):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    next(lab.hold.rglob("tools.tgz")).unlink()
    lab.later(1)
    out = lab.rollback()
    assert verdict(out).startswith("ROLLBACK-OK") and f"uv stays at {named()['uv']} and bench at {named()['bench']}: the copy the upgrade held is gone" in verdict(out)


def test_a_named_release_leaves_python_uv_and_bench_alone(lab, tools):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    new = tools.now()
    (lab.root / "manifest").write_text(f"release=before\nfrappe={lab.A}\n")
    out = lab.rollback(MANIFEST=str(lab.root / "manifest"), RESTORE="0")
    assert verdict(out) == "ROLLBACK-OK release before" and tools.now() == new and lab.head() == lab.A


def test_what_is_newer_or_not_the_benchs_own_is_kept(lab, tools):
    want = named()
    tools.install("uv", uv="99.0.0")
    tools.install("frappe-bench", **{"frappe-bench": want["bench"]})          # the named bench with an older package of its own
    env = lab.bench / "env" / "bin" / "python"
    env.unlink()
    env.symlink_to((tools.pythons / LINE).resolve() / "bin" / "python3.14")   # an env tied to one patch release: a newer one would not reach it
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-OK" and "uv 99.0.0: kept" in out and "does not run the folder of the Python 3.14 line" in out
    now = tools.now()
    assert (now["python"], now["uv"], now["bench"]) == (Tools.OLD["python"], "99.0.0", want["bench"]) and now["certifi"] != Tools.OLD["certifi"]
    (lab.root / ".local" / "bin" / "bench").unlink()                          # a bench that pipx did not install
    lab.later(24)
    out = lab.upgrade(lab.C)
    assert verdict(out) == "UPGRADE-OK" and "pipx did not install them" in out and tools.now() == now


def test_neither_way_downloads_the_test_browser_of_an_app(lab):
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-OK")
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK")
    assert (lab.root / "setups").read_text().splitlines() == ["setup requirements CYPRESS_INSTALL_BINARY=0"] * 2


def with_chromium(lab, installs: bool = True):
    """A downloaded Chromium that finds no libgbm.so.1 until apt has installed it (never, with installs=False)."""
    shell = lab.bench / "chromium" / "chrome-linux" / "headless_shell"
    shell.parent.mkdir(parents=True)
    shell.write_text("")
    stubs = lab.root / "stubs"
    (stubs / "ldd").write_text("""#!/bin/bash
[ -e "$LAB/libs" ] && echo "	libgbm.so.1 => /usr/lib/libgbm.so.1 (0x0)" || echo "	libgbm.so.1 => not found"
""")
    (stubs / "apt-get").write_text(f"""#!/bin/bash
echo "apt-get $* needrestart=${{NEEDRESTART_SUSPEND-}}" >> "$LAB/calls"
[[ "$*" != *" install "* ]] || {"touch $LAB/libs" if installs else "exit 100"}
""")
    for n in ("ldd", "apt-get"):
        (stubs / n).chmod(0o755)


def test_an_upgrade_installs_the_libraries_chromium_lacks_while_the_site_runs(lab):
    with_chromium(lab)
    before = lab.snapshot()
    assert "Chromium lacks libraries that the upgrade installs: libgbm.so.1" in lab.upgrade(lab.B, PREFLIGHT_ONLY="1")
    assert lab.snapshot() == before and "apt-get" not in lab.calls()
    assert verdict(lab.upgrade(lab.B)).startswith("UPGRADE-OK")
    calls = lab.calls()
    apt = next(line for line in calls.splitlines() if line.startswith("apt-get"))
    assert " libgbm1 " in apt and apt.endswith("needrestart=1") and calls.index("apt-get") < calls.index("systemctl stop")
    lab.upgrade(lab.C)
    assert lab.calls().count("apt-get") == 1     # nothing is missing any more


def test_an_apt_that_fails_leaves_a_warning_and_the_upgrade_goes_on(lab):
    with_chromium(lab, installs=False)
    out = lab.upgrade(lab.B)
    assert "WARNING: PDFs that need Chromium fail until these are installed: libgbm.so.1" in out
    assert verdict(out).startswith("UPGRADE-OK") and lab.head() == lab.B


def test_the_upgrade_and_the_role_name_the_same_libraries_for_chromium():
    script = re.search(r'^CHROMIUM_LIBS="(.*)"$', (SCRIPTS / "bench-upgrade.sh").read_text(), re.M)[1].split()
    tasks = yaml.safe_load((SCRIPTS.parent / "roles/erpnext/tasks/dependencies.yml").read_text())
    role = next(t for t in tasks if t["name"] == "Install the libraries Chromium needs")["ansible.builtin.apt"]["name"]
    assert script == role


def test_a_rollback_ends_with_the_packages_frappe_asks_for(lab):
    lab.upgrade(lab.B)
    (lab.root / "calls").write_text("")
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK")
    calls = lab.calls()
    assert calls.index("bench setup requirements") < calls.index("uv pip install --quiet -e apps/frappe ") < calls.index("bench build")


def test_the_upgrade_and_a_new_install_name_the_same_releases():
    script = (SCRIPTS / "bench-upgrade.sh").read_text()
    want = named()
    assert f"\nPYTHON_RELEASE={want['python']}\n" in script and f"\nUV_RELEASE={want['uv']}\n" in script
    assert f'\nBENCH_PACKAGES="frappe-bench=={want["bench"]} ' in script


# ---- an upgrade that does not end well goes back by itself

def the_release_of_before(lab, **also) -> dict:
    """What a till runs on: code, packages, assets, data and files; also= names what this case adds to the data."""
    return {"code": lab.head(), "packages": (lab.bench / "env" / "packages").read_text(), "data": lab.db(),
            "assets": {str(p.relative_to(lab.assets)): p.read_text() for p in lab.assets.rglob("*") if p.is_file()},
            "files": {str(p.relative_to(lab.site)): p.read_text() for p in lab.site.glob("*/files/*")}, **also}


def back(lab, out: str, before: dict, why: str) -> bool:
    """The release of before runs again, whole, nothing is left open, and the services were started last."""
    assert verdict(out).startswith(f"UPGRADE-BACK: {why}"), out
    assert the_release_of_before(lab) == before
    assert not lab.open.exists() and not list(lab.root.glob("bench.before*")) and not (lab.bench / ".yarnrc").exists(), list(lab.root.iterdir())
    assert re.match("systemctl start .*web.*workers", lab.calls().splitlines()[-1]) and lab.record()["DONE"] == "rolled-back"
    return True


STEPS = {"dump": "site.local could not be dumped", "setup": "setup requirements", "build": "build", "migrate": "migrate site.local"}


@pytest.mark.parametrize("step", STEPS)
def test_an_upgrade_that_fails_after_the_stop_is_back_on_the_release_of_before(lab, step):
    before = the_release_of_before(lab)
    lab.fail(step)
    out = lab.upgrade(lab.B)
    assert back(lab, out, before, STEPS[step])
    assert out.count("UPGRADE-") == 1                                         # one verdict, for whoever follows the log
    state = lab.snapshot()
    assert refused(lab, lab.rollback(), state, "")                            # there is nothing left for a rollback by hand to undo
    lab.mend(step)
    lab.sell("the morning after")
    lab.later(24)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and "STARTED_AFTER" not in lab.record()       # and it is a whole state to start from
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.db() == "opening stock\nthe morning after\n"


@pytest.mark.parametrize("step", ["dump", "setup", "build", "migrate"])
def test_a_power_cut_during_an_upgrade_is_put_right_at_the_next_boot(lab, step):
    before = the_release_of_before(lab)
    (lab.root / f"KILL-in-{step}").touch()
    assert verdict(lab.upgrade(lab.B)) == "" and lab.open.exists()
    assert back(lab, lab.boot(), before, "the upgrade was cut off")
    assert lab.boot() == ""                                                   # a boot after that finds nothing to do


@pytest.mark.parametrize("cut", [1, 2, 3, 4, 5, 6, "drop", "import"])
def test_a_power_cut_in_the_way_back_goes_on_from_there(lab, cut):
    """Cut after each of its six renames in turn, and inside the restore of the data, then started again."""
    before = the_release_of_before(lab)
    (lab.root / "stubs" / "mv").write_text("""#!/bin/bash
/usr/bin/mv "$@" || exit 1
[ "${RETURN:-0}" = 1 ] && [ -s "$LAB/cut-after" ] || exit 0
n=$(( $(cat "$LAB/cut-after") - 1 )); echo $n > "$LAB/cut-after"
[ $n != 0 ] || { touch "$LAB/KILL-in-mv"; . "$LAB/end-caller"; end_caller mv; }
""")
    (lab.root / "stubs" / "mv").chmod(0o755)
    lab.fail("migrate")
    if isinstance(cut, int):
        (lab.root / "cut-after").write_text(f"{cut}\n")
    else:
        (lab.root / f"KILL-in-{cut}").touch()
    out = lab.upgrade(lab.B)
    assert out.count("back to the release of before (") == 2, out             # it was cut, and it went on
    assert back(lab, out, before, "migrate site.local")


def test_a_run_that_is_killed_outright_goes_back_without_a_restart_of_the_machine(lab):
    before = the_release_of_before(lab)
    (lab.root / "guard").touch()
    (lab.root / "KILL-in-build").touch()
    lab.upgrade(lab.B)
    until = time.time() + 60
    while "UPGRADE-" not in (lab.root / "log").read_text() or list(lab.root.glob("bench.before*")):
        assert time.time() < until, (lab.root / "log").read_text()
        time.sleep(0.2)
    assert back(lab, (lab.root / "log").read_text(), before, "the upgrade was cut off")
    subprocess.run(["flock", lab.env["LOCK"], "true"], check=True, timeout=60)
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"                        # and the guard of an upgrade that ends well does nothing
    subprocess.run(["flock", lab.env["LOCK"], "true"], check=True, timeout=60)
    assert lab.calls().count("start bench-upgrade-return") == 1 and lab.head() == lab.B


def test_a_power_cut_in_the_upgrade_and_again_in_the_way_back(lab):
    before = the_release_of_before(lab)
    for name in ("KILL-in-migrate", "KILL-in-drop"):
        (lab.root / name).touch()
    assert verdict(lab.upgrade(lab.B)) == ""
    assert back(lab, lab.boot(), before, "the upgrade was cut off")


def test_all_the_sites_of_a_bench_go_back_together(lab):
    other = lab.bench / "sites" / "second.local"
    other.mkdir()
    (other / "site_config.json").write_text('{"db_name": "second"}')
    (lab.root / "db.second").write_text("the other shop's stock\n")
    before = the_release_of_before(lab)
    lab.fail("migrate-second.local")                                          # the first site is migrated by then
    assert back(lab, lab.upgrade(lab.B), before, "migrate second.local")
    assert (lab.root / "db.second").read_text() == "the other shop's stock\n"
    lab.mend("migrate-second.local")
    lab.later(1)
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and all("schema of" in (lab.root / d).read_text() for d in ("db", "db.second"))


def test_a_sale_entered_until_the_stop_and_a_file_a_patch_moved_are_there_after_the_way_back(lab):
    (lab.root / "last-sale").write_text("a sale while the packages were fetched\n")
    (lab.root / "patch-moves-a-file").touch()
    (lab.root / "answers-8099").write_text("/pos 500\n")
    before = the_release_of_before(lab, data=lab.db() + "a sale while the packages were fetched\n")
    assert back(lab, lab.upgrade(lab.B), before, "the new release does not answer")


@pytest.mark.parametrize("was, now, says", [("200", "500", True), ("200", "404", True), ("301", "404", True), ("200", "301", False),
                                            ("500", "500", False), ("404", "404", False)])
def test_the_new_release_opens_only_when_the_pages_answer_as_before(lab, was, now, says):
    before = the_release_of_before(lab)
    (lab.root / "answers-8000").write_text(f"/pos {was}\n")
    (lab.root / "answers-8099").write_text(f"/pos {now}\n")
    out = lab.upgrade(lab.B)
    if says:
        assert back(lab, out, before, f"the new release does not answer as the old one did: site.local/pos answers {now} (it was {was})")
    else:
        assert verdict(out) == "UPGRADE-OK" and lab.head() == lab.B and not lab.open.exists() and not lab.kept.exists()


def test_a_new_release_whose_web_never_answers_once_open_goes_back(lab):
    before = the_release_of_before(lab)
    (lab.root / "silent-at").write_text(lab.B + "\n")
    out = lab.upgrade(lab.B)
    assert back(lab, out, before, "web did not answer ping")
    calls = lab.calls()
    opened = calls.index("systemctl start frappe-bench-redis.target frappe-bench-web.target\n")
    assert "worker" not in calls[opened:calls.index("systemctl stop", opened)]          # no job was done that going back could not undo
    assert "schema of" in lab.dump(next(lab.hold.glob("*/sites/site.local/entered-since.sql.gz")))       # and what a shop may have entered is held for a person


@pytest.mark.parametrize("how", ["guard", "boot"])
@pytest.mark.parametrize("answers", [True, False])
def test_a_run_cut_off_while_the_new_web_service_is_waited_for_is_taken_up_again(lab, how, answers):
    before = the_release_of_before(lab)
    trying = Path(str(lab.open) + ".trying")
    (lab.root / "KILL-in-wait").touch()
    if how == "guard":
        (lab.root / "guard").touch()
    if not answers:
        (lab.root / "silent-at").write_text(lab.B + "\n")
    lab.upgrade(lab.B)
    if how == "boot":
        assert trying.exists() and not verdict((lab.root / "log").read_text())
        state = lab.snapshot()
        assert refused(lab, lab.upgrade(lab.B), state, "an upgrade is open here") and refused(lab, lab.rollback(), state, "an upgrade is open here")
        lab.boot()
    until = time.time() + 60
    while trying.exists() or lab.open.exists() or list(lab.root.glob("bench.before*")):
        assert time.time() < until, (lab.root / "log").read_text()
        time.sleep(0.2)
    subprocess.run(["flock", lab.env["LOCK"], "true"], check=True, timeout=60)
    out = (lab.root / "log").read_text()
    if answers:                                                               # it may have sold by now, so it is not taken back
        assert verdict(out) == "UPGRADE-OK" and lab.head() == lab.B and lab.record()["DONE"] == "1" and "workers" in lab.calls().splitlines()[-1]
    else:
        assert back(lab, out, before, "web did not answer ping")


def test_a_full_disk_does_not_keep_python_from_coming_back(lab, tools):
    """The bench's owner has no room for a link while the release that failed fills the disk."""
    before = the_release_of_before(lab)
    ln = lab.root / "stubs" / "ln"
    ln.write_text(f'''#!/bin/bash
[ "${{RETURN:-0}}" = 1 ] && [[ "$*" == "-sfn "*cpython-* ]] && [ -d "$BENCH.before.failed/apps" ] && {{ echo "No space left on device" >&2; exit 1; }}
exec {shutil.which("ln")} "$@"
''')
    ln.chmod(0o755)
    (lab.root / "free-mb").write_text("99999\n99999\n100\n")
    lab.fail("migrate")
    assert back(lab, lab.upgrade(lab.B), before, "migrate site.local")


def test_the_port_of_the_trial_is_free_before_and_after(lab):
    before = lab.snapshot()
    with socket.create_server(("127.0.0.1", 0)) as other:                     # another program would answer in the new release's place
        assert refused(lab, lab.upgrade(lab.B, TRY_PORT=str(other.getsockname()[1])), before, "something answers on port") and "systemctl stop" not in lab.calls()
    (lab.root / "KILL-in-try").touch()
    lab.upgrade(lab.B)
    pid = int((lab.bench / "logs" / "bench-upgrade-try.pid").read_text())
    assert Path(f"/proc/{pid}").exists()                                      # a run that is killed leaves its trial web service
    assert verdict(lab.boot()).startswith("UPGRADE-BACK")
    assert not Path(f"/proc/{pid}").exists() or "zombie" in Path(f"/proc/{pid}/status").read_text()


def test_a_script_that_cannot_be_kept_whole_is_refused(lab):
    before = lab.snapshot()
    (lab.root / "manifest").write_text(f"release=lab\nfrappe={lab.B}\n")
    with open(SCRIPTS / "bench-upgrade.sh") as script:                        # read from a pipe there is no file to copy
        subprocess.run(["bash", "-s"], stdin=script, env={**lab.env, "MANIFEST": str(lab.root / "manifest")}, capture_output=True, timeout=100)
    assert refused(lab, (lab.root / "log").read_text(), before, "this script cannot be read whole") and "systemctl stop" not in lab.calls()


def test_a_return_by_hand_has_what_was_sold_while_the_packages_were_fetched(lab):
    (lab.root / "last-sale").write_text("sold just before the stop\n")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK"
    lab.later(1)
    assert verdict(lab.rollback()).startswith("ROLLBACK-OK") and lab.db() == "opening stock\nsold just before the stop\n"


def test_a_page_that_is_slow_the_first_time_is_asked_again(lab):
    (lab.root / "first-8099").write_text("/login 000\n")
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and (lab.root / "first-8099").read_text() == ""


def test_what_a_power_cut_left_of_a_database_does_not_stop_the_way_back(lab):
    """Seen on a real machine: the power went in the middle of the drop. One table's file stayed in the folder, unknown to the
    server, which then removes no database and takes no table of that name."""
    before = the_release_of_before(lab)
    left = lab.root / "datadir" / "lab_database_that_does_not_exist"
    left.mkdir(parents=True)
    (left / "tabWebsite@0020Slideshow@0020Item.ibd").write_text("81920 bytes")
    (lab.root / "engine-lists").write_text("tabWebsite@0020Slideshow@0020Item\n")
    lab.fail("migrate")
    out = lab.upgrade(lab.B)
    assert back(lab, out, before, "migrate site.local") and not left.exists()
    assert "DROP TABLE IF EXISTS `lab_database_that_does_not_exist`.`#mysql50#tabWebsite@0020Slideshow@0020Item`" in lab.calls()
    assert next(lab.hold.glob("*/left-in-the-database/*/*/*.ibd")).read_text() == "81920 bytes"          # set aside, not thrown away


def test_a_newer_script_copied_over_the_one_that_runs_does_not_change_its_run(lab):
    script = lab.root / "bench-upgrade.sh"
    shutil.copy(SCRIPTS / "bench-upgrade.sh", script)
    (lab.root / "newer-script").write_text("echo WRONG\n" * 9000)
    (lab.root / "manifest").write_text(f"release=lab\nfrappe={lab.B}\n")
    p = subprocess.run(["bash", str(script)], env={**lab.env, "MANIFEST": str(lab.root / "manifest")}, capture_output=True, text=True, timeout=180)
    out = (lab.root / "log").read_text()
    assert script.read_text().startswith("echo WRONG") and verdict(out) == "UPGRADE-OK" and "WRONG" not in out + p.stdout
    assert next(lab.hold.glob("*/bench-upgrade.sh")).read_text().strip() == (SCRIPTS / "bench-upgrade.sh").read_text().strip()     # the way back is the one that began


def test_a_full_disk_is_seen_again_before_the_copy_and_cleared_first_on_the_way_back(lab):
    (lab.root / "free-mb").write_text("99999\n1\n")
    out = lab.upgrade(lab.B)
    assert verdict(out).startswith("UPGRADE-FAILED: there is no room any more") and "systemctl stop" not in lab.calls(), out
    assert not list(lab.root.glob("bench.before*")) and not lab.open.exists()
    lab.later(1)
    before = the_release_of_before(lab)
    (lab.root / "free-mb").write_text("99999\n99999\n100\n")
    lab.fail("migrate")
    out = lab.upgrade(lab.B)
    assert back(lab, out, before, "migrate site.local") and out.index("little room on the disk") < out.index("has its data of before")


def test_a_site_that_could_not_be_put_back_or_tried_is_refused_before_the_stop(lab):
    before = lab.snapshot()
    def refuses(says):
        return all(refused(lab, lab.upgrade(lab.B, **how), before, says) for how in ({"PREFLIGHT_ONLY": "1"}, {})) and "systemctl stop" not in lab.calls()
    lab.fail("dumpable")
    assert refuses("the database of site.local cannot be dumped (a view of it is broken)")
    lab.mend("dumpable")
    (lab.root / "answers-8000").write_text("/api/method/ping 503\n")
    assert refuses("the site does not answer now (ping 503)")
    (lab.root / "answers-8000").unlink()
    (lab.bench / "sites" / "half.local").mkdir()
    (lab.bench / "sites" / "half.local" / "site_config.json").write_text("{}")
    assert refuses("half.local names no database")


def test_uv_and_bench_that_cannot_come_back_do_not_keep_the_shop_closed(lab, tools):
    before = the_release_of_before(lab)
    lab.fail("migrate")
    lab.fail("unpack")
    out = lab.upgrade(lab.B)
    assert back(lab, out, before, "migrate site.local") and verdict(out).endswith("The newer uv and bench stay, as the copy held could not be put back")
    assert tools.now()["bench"] == named()["bench"]


@pytest.mark.parametrize("broken", ["the dump", "the kept code", "the commit"])
def test_a_state_the_way_back_cannot_vouch_for_is_never_opened(lab, broken):
    before = the_release_of_before(lab)
    (lab.root / "KILL-in-migrate").touch()
    lab.upgrade(lab.B)
    run = Path(lab.open.read_text().split("=")[1].strip())
    dump, aside = run / "sites" / "site.local" / "database.sql.gz", lab.root / "aside"
    whole = dump.read_bytes()
    if broken == "the dump":
        dump.write_bytes(whole[:-9])
    elif broken == "the kept code":
        (lab.kept / "apps").rename(aside)                                     # what is in the bench is the new release: not to be taken for the old one
    else:
        lab.git("checkout", "-q", "--detach", lab.C, cwd=lab.kept / "apps" / "frappe")
    seen = len(lab.calls())
    out = lab.boot()
    assert verdict(out).startswith("UPGRADE-FAILED: the upgrade was cut off. The way back did not end: ") and "UPGRADE-BACK" not in out, out
    assert lab.open.exists() and not re.search("systemctl start .*web", lab.calls()[seen:]) and "mysql -e" not in lab.calls()
    state = lab.snapshot()
    for again in (lab.upgrade(lab.C), lab.upgrade(lab.C, PREFLIGHT_ONLY="1"), lab.rollback()):     # nothing else is tried on it
        assert refused(lab, again, state, "an upgrade is open here"), again
    if broken == "the dump":                                                  # a person puts right what the line names, and it goes on
        dump.write_bytes(whole)
    elif broken == "the kept code":
        aside.rename(lab.kept / "apps")
    else:
        lab.git("checkout", "-q", "develop", cwd=lab.app)
    assert back(lab, lab.boot(), before, "the upgrade was cut off")


@pytest.mark.parametrize("what", ["no unit", "no room"])
def test_an_upgrade_that_could_not_go_back_does_not_start(lab, what):
    before = lab.snapshot()
    if what == "no unit":
        (lab.root / "no-return-unit").touch()
    env, says = ({}, "fleet runrole ID erpnext --tags upgrade-return") if what == "no unit" else ({"ROOM_FOR_BUILD": "999999999"}, "no room to keep the running release")
    for how in ({"PREFLIGHT_ONLY": "1"}, {}):
        assert refused(lab, lab.upgrade(lab.B, **env, **how), before, says)
    assert "systemctl stop" not in lab.calls() and not lab.open.exists()


def test_packages_that_cannot_be_fetched_stop_the_upgrade_with_the_till_up(lab):
    lab.fail("get-packages")
    out = lab.upgrade(lab.B)
    assert verdict(out) == "UPGRADE-FAILED: the packages of the new release could not be fetched. Nothing was stopped", out
    assert "systemctl stop" not in lab.calls() and lab.head() == lab.A and not lab.kept.exists() and not list((lab.root / "stage").iterdir())


def test_the_packages_come_from_what_was_fetched_and_from_the_network_only_when_something_lacks(lab):
    assert verdict(lab.upgrade(lab.B)) == "UPGRADE-OK" and (lab.root / "asked").read_text().split() == ["offline1"]
    lab.fail("offline1")
    lab.later(1)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK" and (lab.root / "asked").read_text().split() == ["offline1", "offline1", "online"]
    assert not (lab.bench / ".yarnrc").exists()
    (lab.bench / ".yarnrc").write_text("registry x\n")                       # a bench with settings of its own keeps them
    lab.later(1)
    assert verdict(lab.upgrade(lab.C)) == "UPGRADE-OK" and (lab.bench / ".yarnrc").read_text() == "registry x\n"


def test_only_the_lock_files_that_change_are_followed_before_the_stop(lab):
    (lab.upstream / "ui").mkdir()
    for lock in ("yarn.lock", "ui/yarn.lock"):
        (lab.upstream / lock).write_text("packages\n")
        (lab.upstream / lock).with_name("version").write_text("D")
    lab.git("add", "-A", cwd=lab.upstream)
    lab.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "commit", "-q", "-m", "D", cwd=lab.upstream)
    new = lab.git("rev-parse", "HEAD", cwd=lab.upstream)
    assert verdict(lab.upgrade(new)) == "UPGRADE-OK"
    calls = lab.calls()
    assert calls.count("yarn install --silent --ignore-scripts") == 2 and calls.rindex("yarn install") < calls.index("systemctl stop")
    assert not list((lab.root / "stage").iterdir())
    lab.later(1)
    (lab.upstream / "version").write_text("E")
    lab.git("-c", "user.name=lab", "-c", "user.email=lab@example.test", "commit", "-qa", "-m", "E", cwd=lab.upstream)
    assert verdict(lab.upgrade(lab.git("rev-parse", "HEAD", cwd=lab.upstream))) == "UPGRADE-OK" and lab.calls().count("yarn install") == 2


def test_the_role_and_the_script_name_the_same_file_and_unit():
    role = SCRIPTS.parent / "roles" / "erpnext"
    script = (SCRIPTS / "bench-upgrade.sh").read_text()
    path = re.search(r"^OPEN=\$\{OPEN:-(.*)\}$", script, re.M).group(1)
    unit = re.search(r"^RETURN_UNIT=(\S+)$", script, re.M).group(1)
    tasks = {t["name"]: t for t in yaml.safe_load((role / "tasks" / "upgrade-return.yml").read_text())}
    units = [t["ansible.builtin.template"] for t in tasks.values() if "ansible.builtin.template" in t]
    assert [u["dest"] for u in units] == [f"/etc/systemd/system/{unit}"]
    text = (role / "templates" / units[0]["src"]).read_text()
    assert f"ExecStopPost=/bin/bash -c '[ -e {path} ] || systemctl --no-block start " in text and "\nStartLimitIntervalSec=0\n" in text
    assert f'if -e "{path}"' in next(t for n, t in tasks.items() if n.startswith("Keep Ubuntu's own"))["ansible.builtin.copy"]["content"]
    trying = path.removesuffix(".open") + ".trying"
    assert f"ConditionPathExists=|{path}\nConditionPathExists=|{trying}\n" in text and "RETURN=1" in text
    assert f"'f={path}; [ -e $$f ] || f={trying}; . $$f && exec " in text and f"'[ ! -e {path} ] && [ ! -e {trying} ]'" in text
    gate = next(t for n, t in tasks.items() if n.startswith("Keep those services stopped"))
    assert f"ConditionPathExists=!{path}\n" in gate["ansible.builtin.copy"]["content"]
    assert f"OPEN=${{OPEN:-{path}}}" in (SCRIPTS / "bench-rollback.sh").read_text()
    assert all(t.get("tags") == ["upgrade-return"] for t in tasks.values())
