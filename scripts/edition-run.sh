#!/bin/bash
# edition-run.sh — a box without a bench moved to an edition of the distribution (D-035), the
# check that the move would apply, and the way back. Run as root under systemd-run: the hub's
# `fleet upgrade`, `fleet rollback` and `fleet edition rehearse` copy it to /root/edition-run.sh,
# and fleet-agent runs the same file on a box the hub cannot reach.
#
#   MODE=preflight   every check that can refuse the move; nothing is changed
#   MODE=upgrade     the box's checkout moved forward to the edition's commit (its newest patch,
#                    when it has one), fast-forward only, and the roles the edition names run
#                    (run=, and reinstall= installed again), of the roles this box carries (those it
#                    installed, and those that write no installed line, as hardening); a stage runs
#                    with the roles the box never installed held back, and the install's STAGE kept;
#                    a role that fails returns the box to the commit it started from and runs them again
#   MODE=rollback    the box returned through the moves it made, one at a time: the checkout back
#                    to where the last move started and the roles that move ran run again (those it
#                    installed again, installed again); the apps' data is not restored
#   MANIFEST=file    the edition's manifest (key=value lines; scripts/FLEET.md, "Editions")
#   RESUME=id        the pause this move may go past (a paused box moves only when told its pause's ID)
#
# A move never leaves off a unit (service, socket, timer) that was enabled and running when it
# started, nor disabled one that was enabled. A role run alone is not the full install: IIAB turns
# some services on by a fact another role sets while it installs (mysql_enabled is set by matomo's,
# mediawiki's, nextcloud's … install, and written down nowhere), so `runrole mysql` alone stops and
# disables MariaDB on a box whose matomo needs it. Whatever the move's roles turned off is turned back
# on after them, and said, and an X_enabled line of iiab.ini the roles turned from True to False is put
# back; one that will not start fails the move like a role that fails. An edition that retires a unit
# (whose roles turn it off on purpose) is installed again at its tag: a move keeps what was on.
#
# Which roles a move runs is the edition's word, chosen when it is cut or patched (the hub shows
# the roles that changed) and proved by its rehearsal; the box does not guess it from the diff,
# which it only prints. Log: /root/edition-run-<date>.log. The run ends with one verdict line:
#   EDITION-PREFLIGHT-OK, EDITION-OK, EDITION-ROLLBACK-OK, EDITION-AHEAD: <why> (the box is past
#   the edition: nothing to do), or EDITION-FAILED: <reason>
# The edition the box runs is in STAMP (/etc/iiab/fleet-edition), which the probe reads; where the
# box stood before each move is a file in STAMP.history (newest last); a move under way, either
# way, is STAMP.moving until it has ended, so a run that stopped is finished by `rollback`. A way back
# that ends leaves STAMP.hold, a pause with its own ID: an offline box's agent takes no edition while it
# stands, until a person resumes it (`fleet edition resume` on the hub, which names that ID, or
# `fleet-agent resume` on the box); a move forward that ends removes it.
set -uo pipefail
set -f                                        # no word taken from a manifest is ever expanded as a file pattern
MODE=${MODE:-preflight}
MANIFEST=${MANIFEST:-}
CHECKOUT=${CHECKOUT:-/opt/iiab/iiab}
STAMP=${STAMP:-/etc/iiab/fleet-edition}
HISTORY=${HISTORY:-$STAMP.history}
HOLD=$STAMP.hold                              # a pause, left by a way back that ended: an offline box's agent takes nothing while it stands
IIAB_ENV=${IIAB_ENV:-/etc/iiab/iiab.env}
IIAB_STATE=${IIAB_STATE:-/etc/iiab/iiab_state.yml}
RUNROLE=${RUNROLE:-./runrole}                 # the distribution's own; it runs from the top of the checkout
REACH=${REACH:-$(dirname "$(readlink -f "$0")")/edition-reach.py}   # what a move reaches: the same reading as the hub's
REACH_PYTHONS=${REACH_PYTHONS:-python3 /usr/local/ansible/bin/python3 /usr/local/ansible/bin/python}   # the first with PyYAML reads it
ROOT_FLOOR_GB=${ROOT_FLOOR_GB:-2}             # what a role run needs on / at the least
SYSTEMCTL=${SYSTEMCTL:-systemctl}             # the units a move leaves as it found them
IIAB_INI=${IIAB_INI:-/etc/iiab/iiab.ini}      # the distribution's record of what is enabled (X_enabled = True)
LOCAL_VARS=${LOCAL_VARS:-/etc/iiab/local_vars.yml}
UNIT_RE='^[A-Za-z0-9][A-Za-z0-9@._:-]*\.(service|socket|timer)$'   # a unit's name, never an option
LOG=${LOG:-/root/edition-run-$(date +%F).log}
LOCK=${LOCK:-/run/lock/bench-release.lock}    # the release lock: a reboot from the hub waits for it
BRANCH=fleet-edition
exec >>"$LOG" 2>&1   # plain append, as bench-upgrade.sh: a tee would lose the last lines at unit exit

fail() { echo "EDITION-FAILED: $*"; exit 1; }
# one key of a key=value file, read literally (a key may hold a path with dots in it)
sval() { [ -n "$2" ] || return 0; awk -v k="$1" 'index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }' "$2" 2>/dev/null </dev/null; }
mval() { sval "$1" "$MANIFEST"; }
# the commit an edition puts a box on: its newest patch that carries a commit, else the cut itself
target_of() {
  awk -F= '/^commit=/ { c = $2 } /^patch\.[0-9]+=/ { split(substr($0, index($0, "=") + 1), a, " "); if (length(a[1]) == 40 && a[1] ~ /^[0-9a-f]+$/) t = a[1] }
           END { print (t != "" ? t : c) }' "$1"   # no {40}: the mawk of Debian 12 and Raspberry Pi OS has no such interval
}
# runrole's own name for a role's lines in the state file (runrole: calibre-web -> calibreweb, the rest - -> _)
role_var() { case "$1" in calibre-web) echo calibreweb ;; *) echo "${1//-/_}" ;; esac; }
installed() { grep -q "^$(role_var "$1")_installed:[[:space:]]*[Tt]rue" "$IIAB_STATE" 2>/dev/null; }
# A role that writes no installed line in its own files (hardening: applied whole, safe to run again) cannot
# be told carried or not from the state file. The hub names such a role only on purpose (fleet edition cut
# and patch --every), and it runs on every box a move reaches.
# IIAB's roles write their line to the state file, by its variable (iiab_state_file) or its path (iiab_state.yml)
records_itself() { git grep -q -e "iiab_state_file" -e "iiab_state\.yml" "$1" -- "roles/$2/" 2>/dev/null; }
carried() { installed "$1" && return 0; git cat-file -e "$TARGET:roles/$1/tasks" 2>/dev/null && ! records_itself "$TARGET" "$1"; }
# every role of the checkout this box never installed, held back for a stage's run: a stage includes each
# role whose X_install its settings say True, and installs those not installed. X_enabled goes with it:
# 0-init, which runs before every role, refuses X_install False with X_enabled True
held_back() {
  local d v out=""
  for d in $(git ls-tree --name-only HEAD roles/ 2>/dev/null </dev/null | sed 's#^roles/##'); do
    [[ "$d" =~ ^[a-z][a-z0-9_-]*$ ]] || continue          # the stages (a digit first) and odd names left out
    installed "$d" && continue
    records_itself HEAD "$d" || continue                  # one that writes no installed line is no stage's to install
    v=$(role_var "$d"); out+="\"${v}_install\":False,\"${v}_enabled\":False,"
  done
  printf '%s' "$out"
}
# at a commit whose runrole does not read RUNROLE_EXTRA_VARS yet: a copy of it given the one line that does, run
# from the checkout as the original is (its path printed; nothing when no copy can be made, its lines unknown)
runrole_copy() {
  local t; t=$(mktemp "${TMPDIR:-/tmp}/runrole.XXXXXX") || return 0
  printf '%s\n' '[[ "${RUNROLE_EXTRA_VARS:-}" =~ ^(\"[a-z0-9_]+\":(True|False),)*$ ]] && ARGS="$ARGS${RUNROLE_EXTRA_VARS:-}"' > "$t.line" \
    && sed "/^ARGS=\"--extra-vars {/r $t.line" "$RUNROLE" > "$t" 2>/dev/null </dev/null && chmod 700 "$t" \
    && grep -q RUNROLE_EXTRA_VARS "$t" && { rm -f "$t.line"; printf '%s' "$t"; return 0; }
  rm -f "$t" "$t.line"
}
# the roles a stage includes (include_role or import_role, by name), read from its tasks at the checkout's commit
stage_includes() {
  find "roles/$1/tasks" -name '*.yml' -exec cat {} + 2>/dev/null </dev/null | awk '
    /(include_role|import_role):[[:space:]]*$/ { want = 1; next }
    /(include_role|import_role):[[:space:]]*name=/ { sub(/.*name=/, ""); sub(/[[:space:]].*/, ""); print; next }
    want && /^[[:space:]]+name:[[:space:]]*[a-z0-9_-]+[[:space:]]*$/ { sub(/^[[:space:]]+name:[[:space:]]*/, ""); sub(/[[:space:]]+$/, ""); print; want = 0; next }
    /^[[:space:]]*-[[:space:]]/ { want = 0 }'
}
# would_install <stage> <held back>: of the roles the stage includes, those held back that it would install (X_install
# True in the box's settings, read as runrole reads them: local_vars.yml, then the checkout's default_vars.yml)
would_install() {
  local n v out=""
  for n in $(stage_includes "$1"); do
    v=$(role_var "$n")
    [[ "$2" == *"\"${v}_install\":False,"* ]] || continue
    if grep -q "^${v}_install:[[:space:]]*[Tt]rue\b" "$LOCAL_VARS" 2>/dev/null </dev/null \
       || { grep -q "^${v}_install:[[:space:]]*[Tt]rue\b" vars/default_vars.yml 2>/dev/null </dev/null && ! grep -q "^${v}_install:[[:space:]]*[Ff]alse\b" "$LOCAL_VARS" 2>/dev/null </dev/null; }; then
      out+="$n "
    fi
  done
  printf '%s' "${out% }"
}
# the install's STAGE (iiab.env): a stage's run writes its own number there, which would send the next
# install back to the stages after it; put back as it was when the move started
keep_stage() {
  local now
  [[ "${STAGE_ON:-}" =~ ^[0-9]+$ ]] || return 0
  now=$(sval STAGE "$IIAB_ENV")
  [ "$now" = "$STAGE_ON" ] && return 0
  sed -i "s/^STAGE=.*/STAGE=$STAGE_ON/" "$IIAB_ENV" && echo "-- STAGE in $(basename "$IIAB_ENV"), $STAGE_ON when the move started, was set to ${now:-nothing} by a stage's run: put back"
}
has_state() { grep -q "^$(role_var "$1")_" "$IIAB_STATE" 2>/dev/null; }
# write a key=value file whole (never sed over it: a value from a manifest is data, not a command)
write_file() { local f=$1; shift; printf '%s\n' "$@" > "$f.new" && mv -f "$f.new" "$f"; }
newest() { ls "$HISTORY" 2>/dev/null | grep -E '^[0-9]{4}$' | sort | tail -1; }
role_names() { local r; for r in "$@"; do [[ "$r" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || return 1; done; }

case "$MODE" in preflight|upgrade|rollback) ;; *) fail "MODE must be preflight, upgrade or rollback (got $MODE)" ;; esac
echo "== $(date -Is) edition-run $MODE${MANIFEST:+ $MANIFEST}"
if [ "$MODE" != preflight ]; then
  exec 9>"$LOCK" || fail "the lock $LOCK cannot be opened"
  flock -n 9 || fail "another upgrade or rollback is running on this box. Nothing was touched"
fi

EDITION="" LINE="" UNTIL="" TARGET="" NAMED_RUN=() NAMED_REINSTALL=()
if [ "$MODE" = rollback ]; then
  [ -z "$MANIFEST" ] || fail "a box without a bench goes back one move at a time (fleet rollback, again for the one before), never to an edition by name"
else
  [ -n "$MANIFEST" ] || fail "MANIFEST is needed to $MODE"
  [ -r "$MANIFEST" ] || fail "manifest $MANIFEST unreadable"
  OWN=$(mktemp "${TMPDIR:-/tmp}/edition-manifest.XXXXXX") && cp -- "$MANIFEST" "$OWN" || fail "the manifest could not be read into a copy of its own"
  trap 'rm -f "$OWN"' EXIT
  MANIFEST=$OWN                                 # read from here on: a manifest put in place by a later run is not this run's
  [ "$(mval kind)" = edition ] || fail "$MANIFEST is not an edition's manifest (no kind=edition)"
  EDITION=$(mval release); LINE=$(mval line); UNTIL=$(mval until); TARGET=$(target_of "$MANIFEST")
  [[ "$EDITION" =~ ^iiab-[0-9]{4}\.(0[1-9]|1[0-2])$ ]] || fail "edition name '$EDITION' is not iiab-YYYY.MM"
  [[ "$LINE" =~ ^(current|long)$ ]] || fail "the manifest's line is neither current nor long"
  [[ "$UNTIL" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || fail "the manifest names no end of patching (until=YYYY-MM-DD) for $EDITION"
  [[ "$TARGET" =~ ^[0-9a-f]{40}$ ]] || fail "the manifest names no full commit for $EDITION"
  FROM_EDITION=$(sval EDITION "$STAMP")
  if grep -q '^from=' "$MANIFEST"; then          # a copy the hub made for this box: the lists cover its whole path
    WANT_FROM=$(mval from); LISTS=""
    [ "$WANT_FROM" = "${FROM_EDITION:-none}" ] || [ "$FROM_EDITION" = "$EDITION" ] \
      || fail "this copy of $EDITION is for a box on ${WANT_FROM}; this box runs ${FROM_EDITION:-no edition}: nothing was touched"
  elif [ -z "$FROM_EDITION" ]; then
    LISTS=""; AT_TAG=1                          # from no edition without the hub's copy: only a box installed at this edition's tag or a patch of it
  elif [ "$FROM_EDITION" = "$EDITION" ] || [ "$FROM_EDITION" = "$(mval previous)" ]; then
    LISTS=""                                    # a patch of its own edition, or the edition its line had before
  elif [ "$LINE" = long ] && [ -n "$FROM_EDITION" ] && [ "$FROM_EDITION" = "$(mval previous.long)" ]; then
    LISTS=".long"                               # the long line's jump, from its head before
  elif [ -n "$FROM_EDITION" ] && [[ "$FROM_EDITION" > "$EDITION" ]]; then
    [ -r "$STAMP.moving" ] && fail "a move stopped half way on this box ($STAMP.moving): fleet rollback finishes it, back to where it started; nothing was touched"
    echo "EDITION-AHEAD: this box runs $FROM_EDITION, newer than $EDITION: nothing to do"
    exit 3
  else
    fail "$EDITION records no move from ${FROM_EDITION:-no edition} (its previous: $(mval previous)): the hub moves such a box over its whole path, or it is installed again at the edition's tag; nothing was touched"
  fi
  read -r -a NAMED_RUN <<< "$(mval "run$LISTS")"; read -r -a NAMED_REINSTALL <<< "$(mval "reinstall$LISTS")"
  role_names "${NAMED_RUN[@]}" "${NAMED_REINSTALL[@]}" || fail "the manifest names a role that is not a role's name"
  want_os=$(mval os); have_os=$(sval OS_VER "$IIAB_ENV" | tr -d '"')
  [ -n "$want_os" ] && [ "$want_os" != "$have_os" ] && fail "$EDITION was cut for $want_os; this box runs ${have_os:-an operating system it does not record}. Nothing was touched"
fi

cd "$CHECKOUT" 2>/dev/null || fail "no checkout at $CHECKOUT"
FORCE=""
if [ "$MODE" = rollback ] && [ -r "$STAMP.moving" ]; then
  # a move cut in its own checkout (a power cut while git wrote the files) left them half written, and
  # git's lock: the move's, not a person's. The way back puts the checkout where the record says, by force
  lock="$(git rev-parse --git-dir 2>/dev/null)/index.lock"
  [ -e "$lock" ] && rm -f "$lock" && echo "   (git's lock, left by the run that was cut, removed)"
  cut=$(git status --porcelain --untracked-files=no | head -5 | tr '\n' ' ')
  [ -n "$cut" ] && FORCE=1 && echo "   (files the cut run left half written, put back by the way back: $cut)"
elif [ ! -r "$STAMP.moving" ]; then
  [ -z "$(git status --porcelain --untracked-files=no)" ] || fail "the checkout at $CHECKOUT has local changes: $(git status --porcelain --untracked-files=no | head -3 | tr '\n' ' ')— nothing was touched"
fi                                            # a move stopped half way refuses every run but the way back, below
HEAD_BRANCH=$(git rev-parse --abbrev-ref HEAD)
# master: a box as installed and kept by hand; fleet-edition: a box on an edition; HEAD: a box
# installed at an edition's tag (a detached checkout)
case "$HEAD_BRANCH" in master|"$BRANCH"|HEAD) ;; *) fail "the checkout is on branch $HEAD_BRANCH, neither master nor $BRANCH: nothing was touched" ;; esac
HEAD_NOW=$(git rev-parse HEAD)
EDITION_COMMITS=""
[ -n "$MANIFEST" ] && EDITION_COMMITS=" $(mval commit) $(awk -F= '/^patch\.[0-9]+=/ { split(substr($0, index($0, "=") + 1), a, " "); print a[1] }' "$MANIFEST" | tr '\n' ' ') "
if [ -n "${AT_TAG:-}" ] && [[ "$EDITION_COMMITS" != *" $HEAD_NOW "* ]]; then
  fail "a box on no edition is moved by the hub, which reads the roles its jump reaches, or installed at $EDITION's tag: nothing was touched"
fi
if [ "$MODE" != rollback ] && [ -e "$HOLD" ]; then
  pause=$(sval ID "$HOLD"); [[ "$pause" =~ ^[0-9a-f]{12}$ ]] || pause=""
  if [ -z "$pause" ] || [ "${RESUME:-}" != "$pause" ]; then
    fail "this box's editions are paused (pause ${pause:-without an ID}$(w=$(sval WHY "$HOLD"); [ -n "$w" ] && echo ": $w")): $( [ -n "$pause" ] && echo "fleet edition resume names it, or ")fleet-agent resume on the box; nothing was touched"
  fi
  echo "resumed by name (pause $pause)"
fi
if [ "$MODE" != rollback ] && [ -r "$STAMP.moving" ]; then
  fail "a move stopped half way on this box ($STAMP.moving): fleet rollback finishes it, back to where it started; nothing was touched"
fi
root_floor() {
  local free; free=$(df -BG --output=avail / | awk 'NR==2 { print $1 + 0 }')
  [ "${free:-0}" -ge "$ROOT_FLOOR_GB" ] || fail "/ has ${free:-?} GB free; a role run needs $ROOT_FLOOR_GB GB: nothing was touched"
}
run_roles() {   # run_roles <reinstall list> role…: every role in turn; the first that fails stops the list
  local again=" $1 " r flag extra rr copy; shift
  RAN=()
  for r in "$@"; do
    flag=""; [[ "$again" == *" $r "* ]] && flag=--reinstall
    extra=""; case "$r" in [0-9]-*) extra=$(held_back) ;; esac   # a stage installs nothing this box never installed
    rr=$RUNROLE copy=""
    if [ -n "$extra" ] && ! grep -q RUNROLE_EXTRA_VARS "$RUNROLE" 2>/dev/null </dev/null; then
      # a commit from before runrole read RUNROLE_EXTRA_VARS (a way back to one, mostly): its runrole, given the line
      copy=$(runrole_copy); [ -n "$copy" ] && rr="bash $copy"   # read by bash: a temporary directory may be mounted noexec
      # and when no copy can be made, the stage fails rather than install what the box never had
      if [ -z "$copy" ] && [ -n "$(would_install "$r" "$extra")" ]; then
        echo "-- stage $r would install $(would_install "$r" "$extra"), which this box never installed, and this commit's runrole cannot hold that back: not run"
        keep_services || true
        FAILED_ROLE="stage $r (it would install $(would_install "$r" "$extra"))"; return 1
      fi
    fi
    # runrole --reinstall needs the role's lines in the state file; a reinstall that stopped half way has
    # taken them away, and a plain run then installs the role again (its install runs when nothing says it ran)
    [ -n "$flag" ] && ! has_state "$r" && flag="" && echo "   ($r has no line in the state file: a plain run installs it again)"
    echo "-- role $r${flag:+ (installed again)}"
    RAN+=("$r")
    # runrole asks on the terminal for a role already installed: without a terminal of its own (a new
    # session) the question falls through, so a run started at a console never waits on a prompt nobody sees
    if ! RUNROLE_EXTRA_VARS=$extra setsid -w $rr $flag "$r" "$LOG.ansible" </dev/null; then
      [ -n "$copy" ] && rm -f "$copy"
      keep_services || true                   # what the roles that ran turned off, on again before anything else
      FAILED_ROLE="role $r"; return 1
    fi
    [ -n "$copy" ] && rm -f "$copy"
  done
  keep_services
}
# the units enabled now, and those running (a service) or active (a socket, a timer); a unit started
# by a timer, or by systemd-run, is not enabled
units_enabled() {
  $SYSTEMCTL list-unit-files --type=service,socket,timer --state=enabled --no-legend --plain 2>/dev/null </dev/null | awk '{ print $1 }' | grep -E "$UNIT_RE" | LC_ALL=C sort -u
}
units_running() {
  { $SYSTEMCTL list-units --type=service --state=running --no-legend --plain 2>/dev/null </dev/null
    $SYSTEMCTL list-units --type=socket,timer --state=active --no-legend --plain 2>/dev/null </dev/null; } | awk '{ print $1 }' | grep -E "$UNIT_RE" | LC_ALL=C sort -u
}
services_on() { LC_ALL=C comm -12 <(units_enabled) <(units_running) | tr '\n' ' '; }        # enabled and running: kept so
services_enabled() { LC_ALL=C comm -23 <(units_enabled) <(units_running) | tr '\n' ' '; }   # enabled, not running (failed, stopped by hand): kept enabled
# the X_enabled lines of iiab.ini that say True now
ini_on() { grep -E '^[a-z0-9_]+_enabled = True$' "$IIAB_INI" 2>/dev/null </dev/null | sed 's/ = True$//' | tr '\n' ' '; }
keep_ini() {   # an X_enabled line the roles turned from True to False, put back: the record says what the move kept on
  local o
  for o in ${INI_ON:-}; do
    [[ "$o" =~ ^[a-z0-9_]+_enabled$ ]] || continue
    grep -qx "$o = False" "$IIAB_INI" 2>/dev/null </dev/null || continue
    sed -i "s/^$o = False\$/$o = True/" "$IIAB_INI" && echo "-- $o in $(basename "$IIAB_INI"), True when the move started, was turned to False by its roles: put back"
  done
}
kind_of() { case "$1" in *.service) echo service ;; *) echo unit ;; esac; }
# a pause, with its own ID: the box's agent takes no edition, and the hub moves the box no further, until
# a person resumes it (fleet edition resume, which names the ID; or fleet-agent resume on the box)
pause_here() { write_file "$HOLD" "ID=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')" "SINCE=$(TZ=UTC printf '%(%Y-%m-%dT%H:%M:%SZ)T' -1)" ${1:+"WHY=$1"}; }
keep_services() {   # every unit on when the move started, on again (and every enabled one enabled); each is tried, and those that will not start fail the list
  local u bad=()
  for u in ${SERVICES_ON:-}; do
    [[ "$u" =~ $UNIT_RE ]] || continue
    $SYSTEMCTL cat -- "$u" >/dev/null 2>&1 </dev/null || { echo "   ($(kind_of "$u") $u, on when the move started, is gone: its role removed it)"; continue; }
    $SYSTEMCTL is-enabled --quiet -- "$u" </dev/null 2>/dev/null && $SYSTEMCTL is-active --quiet -- "$u" </dev/null 2>/dev/null && continue
    echo "-- $(kind_of "$u") $u, on when the move started, was turned off by its roles: turned back on"
    $SYSTEMCTL enable --now -- "$u" >/dev/null 2>&1 </dev/null || bad+=("$u")
  done
  for u in ${ENABLED_ON:-}; do
    [[ "$u" =~ $UNIT_RE ]] || continue
    $SYSTEMCTL cat -- "$u" >/dev/null 2>&1 </dev/null || continue
    $SYSTEMCTL is-enabled --quiet -- "$u" </dev/null 2>/dev/null && continue
    echo "-- $(kind_of "$u") $u, enabled when the move started (not running), was disabled by its roles: enabled again, not started"
    $SYSTEMCTL enable -- "$u" >/dev/null 2>&1 </dev/null || bad+=("$u")
  done
  keep_ini
  keep_stage
  [ ${#bad[@]} -eq 0 ] && return 0
  if [ ${#bad[@]} -eq 1 ]; then FAILED_ROLE="service ${bad[0]} (on when the move started, it would not start again)"
  else FAILED_ROLE="services ${bad[*]} (on when the move started, they would not start again)"; fi
  return 1
}
checkout_to() {   # checkout_to <commit> <branch the box was on there>
  if [ "$2" = master ]; then git checkout -q ${FORCE:+-f} -B master "$1"   # where the box stood on master (fetched again by its next refresh)
  elif [ "$2" = HEAD ]; then git checkout -q ${FORCE:+-f} --detach "$1"
  else git checkout -q ${FORCE:+-f} -B "$BRANCH" "$1"; fi
}
pop() {   # pop <slot>: the stamp the box had before the move recorded in that slot, back in place
  [ -n "$1" ] && [ -r "$HISTORY/$1" ] || return 0
  if [ -n "$(sval EDITION "$HISTORY/$1")" ]; then
    grep -v -e '^BRANCH=' -e '^RUN=' -e '^REINSTALL=' -e '^AT=' -e '^SERVICES=' -e '^ENABLED=' -e '^RETIRED=' -e '^INI=' "$HISTORY/$1" > "$STAMP.new" && mv -f "$STAMP.new" "$STAMP" || return 1
  else
    rm -f "$STAMP" || return 1              # back where it was before its first edition
  fi
  rm -f "$HISTORY/$1"
}

# ---------------------------------------------------------------- rollback
if [ "$MODE" = rollback ]; then
  if [ -r "$STAMP.moving" ]; then
    # a move that stopped half way, finished here: back to where it started, with every role it named
    # run again (some may have run under the commit it was going to), and its record put right
    if [ "$(sval DIRECTION "$STAMP.moving")" = back ]; then
      BACK=$(sval TO_COMMIT "$STAMP.moving"); BACK_BRANCH=$(sval TO_BRANCH "$STAMP.moving")
    else
      BACK=$(sval FROM_COMMIT "$STAMP.moving"); BACK_BRANCH=$(sval FROM_BRANCH "$STAMP.moving")
      CUT_TO=$(sval TO_COMMIT "$STAMP.moving"); [[ "$CUT_TO" =~ ^[0-9a-f]{40}$ ]] || CUT_TO=""   # where the cut move was going
    fi
    POP=$(sval POP "$STAMP.moving")
    read -r -a ROLES <<< "$(sval ROLES "$STAMP.moving")"; AGAIN=$(sval REINSTALL "$STAMP.moving")
    SERVICES_ON=$(sval SERVICES "$STAMP.moving")    # those on when the move it finishes started
    ENABLED_ON=$(sval ENABLED "$STAMP.moving")
    STAGE_ON=$(sval STAGE "$STAMP.moving")
  elif [ -n "$(newest)" ]; then
    POP=$(newest)
    BACK=$(sval AT "$HISTORY/$POP"); BACK=${BACK:-$(sval COMMIT "$HISTORY/$POP")}; BACK_BRANCH=$(sval BRANCH "$HISTORY/$POP")
    read -r -a ROLES <<< "$(sval RUN "$HISTORY/$POP")"; AGAIN=$(sval REINSTALL "$HISTORY/$POP")
    # the services on now that were on before the move it undoes (one that move turned on is left as the
    # older roles leave it); a slot an older script wrote records none: those on now
    SERVICES_ON=$(services_on); ENABLED_ON=$(services_enabled)
    if grep -q '^SERVICES=' "$HISTORY/$POP"; then
      # on now, and enabled before the move (running then, or started since by a person: enabled, it was the box's own)
      before=" $(sval SERVICES "$HISTORY/$POP") $(sval ENABLED "$HISTORY/$POP") "; kept=""
      for u in $SERVICES_ON; do [[ "$before" == *" $u "* ]] && kept+="$u "; done
      # a slot an earlier script wrote may name units its move retired (RETIRED=): on again if on before that move
      for u in $(sval RETIRED "$HISTORY/$POP"); do [[ "$u" =~ $UNIT_RE && " $(sval SERVICES "$HISTORY/$POP") " == *" $u "* && " $kept " != *" $u "* ]] && kept+="$u "; done
      SERVICES_ON=$kept
      # enabled now (not running) and enabled before the move, running or not
      before=" $(sval SERVICES "$HISTORY/$POP") $(sval ENABLED "$HISTORY/$POP") "; kept=""
      for u in $ENABLED_ON; do [[ "$before" == *" $u "* ]] && kept+="$u "; done
      ENABLED_ON=$kept
    fi
  else
    fail "this box records no move to return from ($HISTORY is empty)"
  fi
  role_names "${ROLES[@]}" $AGAIN || fail "the record of the move names a role that is not a role's name"
  [[ "${STAGE_ON:-}" =~ ^[0-9]+$ ]] || STAGE_ON=$(sval STAGE "$IIAB_ENV")   # a record an older script wrote: the STAGE now
  INI_ON=$(ini_on)
  if [ -z "$(sval DIRECTION "$STAMP.moving" 2>/dev/null)" ] && [ -n "${POP:-}" ] && grep -q '^INI=' "$HISTORY/$POP" 2>/dev/null; then
    before=" $(sval INI "$HISTORY/$POP") "; kept=""   # True now and True before the move it undoes
    for o in $INI_ON; do [[ "$before" == *" $o "* ]] && kept+="$o "; done
    INI_ON=$kept
  fi
  [[ "$BACK" =~ ^[0-9a-f]{40}$ ]] && git cat-file -e "$BACK^{commit}" 2>/dev/null || fail "the commit to return to (${BACK:-none recorded}) is not in this checkout"
  root_floor
  write_file "$STAMP.moving" "DIRECTION=back" "TO_COMMIT=$BACK" "TO_BRANCH=$BACK_BRANCH" "FROM_COMMIT=$HEAD_NOW" "POP=$POP" "ROLES=${ROLES[*]:-}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "STAGE=$STAGE_ON" \
    || fail "the record of the way back could not be written ($STAMP.moving; free room on $(dirname "$STAMP")): nothing was touched"
  echo "back from $(git rev-parse --short HEAD) to $(git rev-parse --short "$BACK"): roles ${ROLES[*]:-none}"
  checkout_to "$BACK" "$BACK_BRANCH" || fail "git checkout of $BACK failed"
  if [ -n "${CUT_TO:-}" ]; then
    # files a checkout cut short wrote for the commit it was going to, which the one it returned to does not carry:
    # untracked now, they would stop the next move's checkout; the move's own, removed
    git ls-files --others -z 2>/dev/null </dev/null | while IFS= read -r -d '' f; do
      git cat-file -e "$CUT_TO:$f" 2>/dev/null && ! git cat-file -e "HEAD:$f" 2>/dev/null && rm -f -- "$f" && echo "   ($f, written by the checkout that was cut, removed)"
    done
  fi
  if ! run_roles "$AGAIN" "${ROLES[@]}"; then
    fail "$FAILED_ROLE failed on the way back: the checkout is at $(git rev-parse --short HEAD) and it did not finish; fleet rollback runs the way back's roles again once the fault is mended"
  fi
  pop "$POP" || fail "the way back ended at $(git rev-parse --short HEAD), but the stamp of where it stood could not be put back ($STAMP): the record of the way back stays, so the box takes nothing; free room and run the way back again"
  # the record of the way back stays until its pause is written: without the pause, nothing would keep
  # the box from being moved forward again by its agent
  pause_here "a way back to $(git rev-parse --short HEAD)" || fail "the way back ended at $(git rev-parse --short HEAD), but its pause could not be written ($HOLD): the record of the move stays, so the box takes nothing; free room and run the way back again, which writes it"
  rm -f "$STAMP.moving"
  echo "EDITION-ROLLBACK-OK: at $(git rev-parse --short HEAD)$( [ -r "$STAMP" ] && echo " ($(sval EDITION "$STAMP"))" ); roles run again: ${ROLES[*]:-none}"
  exit 0
fi

# ---------------------------------------------------------------- preflight (and the upgrade's first half)
git fetch -q origin "+refs/heads/master:refs/remotes/origin/master" "+refs/heads/edition/*:refs/remotes/origin/edition/*" \
  "+refs/tags/iiab-*:refs/tags/iiab-*" 2>&1 | tail -3
git cat-file -e "$TARGET^{commit}" 2>/dev/null || fail "$EDITION's commit ${TARGET:0:10} is not on the fork (or the fork could not be reached): nothing was touched"
ROLES=() AGAIN=""
if [ "$HEAD_NOW" = "$TARGET" ]; then
  echo "the checkout is at $EDITION's commit already"
elif git merge-base --is-ancestor "$HEAD_NOW" "$TARGET"; then
  # What this move reaches, read from where the box stands: every reached role this box installed, and
  # every stage whose own directory changed, must be named by the edition (run=, reinstall=) or left on
  # purpose (left=); a list short of the box's own move stops it here. What runs: the stages named,
  # first, then the named roles this move reaches, of those the box installed.
  PY=""
  for p in $REACH_PYTHONS; do
    command -v "$p" >/dev/null 2>&1 && "$p" -c 'import yaml' 2>/dev/null && { PY=$p; break; }
  done
  [ -n "$PY" ] || fail "no Python with PyYAML on this box (python3-yaml), so what the move reaches cannot be read: nothing was touched"
  reached=$("$PY" "$REACH" "$CHECKOUT" "$HEAD_NOW" "$TARGET") || fail "what the move reaches could not be read ($REACH): nothing was touched"
  NAMED=" ${NAMED_RUN[*]:-} ${NAMED_REINSTALL[*]:-} "; LEFT=" $(mval "left$LISTS") "
  HERE=() LOOSE=() STAGED=" "
  while read -r a b; do
    [ -n "$a" ] || continue
    if [ "$a" = stage ]; then STAGED+="$b "; [[ "$NAMED" == *" $b "* || "$LEFT" == *" $b "* ]] || LOOSE+=("$b"); continue; fi
    carried "$a" || continue
    HERE+=("$a")
    [[ "$NAMED" == *" $a "* || "$LEFT" == *" $a "* ]] || LOOSE+=("$a")
  done <<< "$reached"
  [ ${#LOOSE[@]} -eq 0 ] || fail "the move from $(git rev-parse --short HEAD) reaches ${LOOSE[*]}, which $EDITION does not name (run=, reinstall= or left=): the hub sends a box further back the roles of its whole path; nothing was touched"
  outside=$(git diff --name-only "$HEAD_NOW" "$TARGET" -- . ':(exclude)roles/' | wc -l)
  for r in "${NAMED_RUN[@]}" "${NAMED_REINSTALL[@]}"; do
    case "$r" in [0-9]-*) ;; *) continue ;; esac
    [[ " ${ROLES[*]:-} " == *" $r "* ]] && continue
    if [[ "$STAGED" == *" $r "* ]] || [ "$outside" -gt 0 ]; then ROLES+=("$r")
    else echo "stage $r, named by $EDITION, is not reached by this move: not run"; fi
  done
  for r in "${NAMED_RUN[@]}" "${NAMED_REINSTALL[@]}"; do
    case "$r" in [0-9]-*) continue ;; esac
    [[ " ${ROLES[*]:-} " == *" $r "* ]] && continue
    if [[ " ${HERE[*]:-} " == *" $r "* ]]; then ROLES+=("$r")
    elif carried "$r"; then echo "role $r, named by $EDITION, is not reached by this move: not run"
    else echo "role $r, named by $EDITION, is not installed here: not run"; fi
  done
  for r in "${NAMED_REINSTALL[@]}"; do case "$r" in [0-9]-*) continue ;; esac; [[ " ${ROLES[*]:-} " == *" $r "* ]] && AGAIN+=" $r"; done
  AGAIN=${AGAIN# }
  echo "since $(git rev-parse --short HEAD): reached $(echo $reached | tr '\n' ' '); installed here and reached: ${HERE[*]:-none}; $outside file(s) changed outside the roles"
else
  if git merge-base --is-ancestor "$TARGET" "$HEAD_NOW"; then
    echo "EDITION-AHEAD: the checkout ($(git rev-parse --short HEAD)) is past $EDITION: nothing to do (a box on master past an edition is installed again at its tag to take it)"
    exit 3
  fi
  fail "the checkout ($(git rev-parse --short HEAD)) and $EDITION have diverged: no fast-forward reaches the edition (it does not carry what this box runs)"
fi
ALREADY=""; [ "$HEAD_NOW" = "$TARGET" ] && ALREADY=1   # nothing moves: no room and no content to weigh
[ -n "$ALREADY" ] || root_floor
# The content set, weighed: what the box does not hold yet, against the free space where it would go.
# The set is the cut box's library; a box holds its own. So a file counts only when the box holds a
# version of it (the file itself at another size, or the same name at another date in the same
# directory, as ZIM files are named: wikipedia_en_all_maxi_2026-10.zim); one it holds no version of is
# not part of its library and is left. A patch of the box's own edition carries no content: its set was
# weighed when the box took the edition. The run does not fetch content; it refuses an edition whose
# newer versions of the box's own files the box could not hold.
held() {   # held <path>: the box holds a version of this file
  local base fam
  [ -e "$1" ] && return 0
  base=$(basename "$1"); fam=${base%_[0-9][0-9][0-9][0-9]-[0-9][0-9]*}
  [ "$fam" != "$base" ] && [[ "$fam" =~ ^[A-Za-z0-9._-]+$ ]] && [ -d "$(dirname "$1")" ] || return 1
  [ -n "$(find "$(dirname "$1")" -maxdepth 1 -name "${fam}_[0-9][0-9][0-9][0-9]-[0-9][0-9]*" -print -quit 2>/dev/null)" ]
}
declare -A NEED=() FREE=()
missing=0 other=0
while IFS= read -r line; do
  path=${line#content.}; path=${path%=*}; size=${line##*=}; size=${size##* }
  [[ "$size" =~ ^[0-9]+$ ]] && [[ "$path" == /* ]] || continue
  if [ -f "$path" ] && [ "$(stat -c %s "$path")" = "$size" ]; then continue; fi
  held "$path" || { other=$((other + 1)); continue; }
  dir=$(dirname "$path"); while [ ! -d "$dir" ]; do dir=$(dirname "$dir"); done
  mnt=$(stat -c %m "$dir")
  NEED[$mnt]=$(( ${NEED[$mnt]:-0} + size )); missing=$((missing + 1))
  [ -n "${FREE[$mnt]:-}" ] || FREE[$mnt]=$(df -B1 --output=avail "$dir" | awk 'NR==2 { print $1 + 0 }')
done < <([ -n "$ALREADY" ] || [ "$FROM_EDITION" = "$EDITION" ] || grep '^content\./' "$MANIFEST")
[ "$FROM_EDITION" = "$EDITION" ] && [ -z "$ALREADY" ] && echo "content: a patch of $EDITION, the edition this box runs, carries no content"
[ "$other" -gt 0 ] && echo "content: $other file(s) of $EDITION's set are not part of this box's library (it holds no version of them): left"
for mnt in "${!NEED[@]}"; do
  if [ "${NEED[$mnt]}" -gt "${FREE[$mnt]}" ]; then
    fail "$EDITION's content set needs $(( NEED[$mnt] / 1073741824 )) GB more on $mnt, which has $(( FREE[$mnt] / 1073741824 )) GB free: nothing was touched"
  fi
done
[ "$missing" -gt 0 ] && echo "content: $missing file(s) of $EDITION's set not on this box yet (they fit; this run does not fetch them)"
# the packages the edition was rehearsed with, said where they differ (security updates keep arriving: not a refusal)
grep '^apt\.' "$MANIFEST" | while IFS= read -r line; do
  pkg=${line#apt.}; pkg=${pkg%%=*}; want=${line#*=}
  [[ "$pkg" =~ ^[a-z0-9][a-z0-9.+-]*$ ]] || continue
  have=$(dpkg-query -W -f '${Version}' "$pkg" 2>/dev/null)
  [ "$have" = "$want" ] || echo "apt: $pkg ${have:-absent} here, $want in $EDITION's rehearsal"
done
echo "$EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10}: roles that would run: ${ROLES[*]:-none}"
if [ "$MODE" = preflight ]; then
  echo "EDITION-PREFLIGHT-OK"
  exit 0
fi

# ---------------------------------------------------------------- upgrade
FROM_EDITION=$(sval EDITION "$STAMP")
if [ "$HEAD_NOW" = "$TARGET" ] && [ "$FROM_EDITION" = "$EDITION" ] && [ "$(sval COMMIT "$STAMP")" = "$TARGET" ]; then
  # the same edition at the same commit: only its line and its end of patching can have moved (a
  # promotion to the long line); the moves behind it are kept
  write_file "$STAMP" "EDITION=$EDITION" "LINE=$LINE" "UNTIL=$UNTIL" "COMMIT=$TARGET" "APPLIED=$(sval APPLIED "$STAMP")" \
    || { rm -f "$STAMP.new"; fail "$EDITION's line and end of patching could not be recorded ($STAMP; free room on $(dirname "$STAMP")): nothing else changed"; }
  rm -f "$HOLD"
  echo "EDITION-OK: $EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10} already; roles run: none"
  exit 0
fi
last=$(newest)
SLOT=$(printf '%04d' $(( ${last:+10#$last} + 1 )))
# the record first: a move that stops anywhere after this line is finished by fleet rollback, which
# puts the stamp back from the slot when the move got as far as filling it, and turns back on the
# services that were on when it started
SERVICES_ON=$(services_on); ENABLED_ON=$(services_enabled); INI_ON=$(ini_on); STAGE_ON=$(sval STAGE "$IIAB_ENV")
write_file "$STAMP.moving" "DIRECTION=forward" "TO_COMMIT=$TARGET" "FROM_COMMIT=$HEAD_NOW" "FROM_BRANCH=$HEAD_BRANCH" "POP=$SLOT" "ROLES=${ROLES[*]:-}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "STAGE=$STAGE_ON" \
  || { rm -f "$STAMP.moving.new"; fail "the record of the move could not be written ($STAMP.moving; free room on $(dirname "$STAMP")): nothing was touched"; }
git checkout -q -B "$BRANCH" "$TARGET" || { rm -f "$STAMP.moving"; fail "git checkout of $TARGET failed: the checkout is where it was"; }
if ! run_roles "$AGAIN" "${ROLES[@]}"; then
  broke=$FAILED_ROLE; again=("${RAN[@]}")
  echo "$broke failed under $EDITION: returning the box to $(git rev-parse --short "$HEAD_NOW")"
  checkout_to "$HEAD_NOW" "$HEAD_BRANCH"
  # from here the record is a way back: if it stops, fleet rollback runs these roles again
  write_file "$STAMP.moving" "DIRECTION=back" "TO_COMMIT=$HEAD_NOW" "TO_BRANCH=$HEAD_BRANCH" "FROM_COMMIT=$TARGET" "POP=" "ROLES=${again[*]}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "STAGE=$STAGE_ON"
  if run_roles "$AGAIN" "${again[@]}"; then
    # back where it started, and paused: the same move is not tried again, night after night, before a
    # person has looked (fleet edition resume, or fleet-agent resume, once the fault is mended)
    pause_here "$broke failed under $EDITION" || fail "$broke failed under $EDITION; the box is back at $(git rev-parse --short HEAD), but its pause could not be written ($HOLD): the record of the move stays, so the box takes nothing"
    rm -f "$STAMP.moving"
    fail "$broke failed under $EDITION; the box is back at $(git rev-parse --short HEAD)${FROM_EDITION:+ ($FROM_EDITION)} with ${again[*]} run again, and paused"
  fi
  fail "$broke failed under $EDITION, and on the way back $FAILED_ROLE failed too: the checkout is at $(git rev-parse --short HEAD); fleet rollback runs the way back's roles again once the fault is mended"
fi
# where the box was, kept so that the way back can return to it (the stamp it had, or none), with
# the roles this move ran: the way back runs them again
# a record that cannot be written ends the move as one stopped half way: its record stays, so the box takes
# nothing more, and fleet rollback returns it to where it started (never an OK without the way back)
unrecorded() { fail "the move ran, but $1 could not be written (free room on $(dirname "$STAMP")): the record of the move stays, so the box takes nothing more; fleet rollback returns it to where it started"; }
mkdir -p "$HISTORY" || unrecorded "where the box stood ($HISTORY)"
if [ -r "$STAMP" ]; then
  { grep -v -e '^BRANCH=' -e '^RUN=' -e '^REINSTALL=' -e '^AT=' -e '^SERVICES=' -e '^ENABLED=' -e '^RETIRED=' -e '^INI=' "$STAMP"; echo "AT=$HEAD_NOW"; echo "BRANCH=$HEAD_BRANCH"; echo "RUN=${ROLES[*]:-}"; echo "REINSTALL=$AGAIN"; echo "SERVICES=$SERVICES_ON"; echo "ENABLED=$ENABLED_ON"; echo "INI=$INI_ON"; } > "$HISTORY/$SLOT.new"
else
  printf '%s\n' "EDITION=" "COMMIT=$HEAD_NOW" "BRANCH=$HEAD_BRANCH" "RUN=${ROLES[*]:-}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "INI=$INI_ON" > "$HISTORY/$SLOT.new"
fi && mv -f "$HISTORY/$SLOT.new" "$HISTORY/$SLOT" || { rm -f "$HISTORY/$SLOT.new"; unrecorded "where the box stood ($HISTORY/$SLOT)"; }
write_file "$STAMP" "EDITION=$EDITION" "LINE=$LINE" "UNTIL=$UNTIL" "COMMIT=$TARGET" "APPLIED=$(date -u +%FT%TZ)" || unrecorded "the edition it runs ($STAMP)"
rm -f "$STAMP.moving" "$HOLD"
echo "EDITION-OK: $EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10}; roles run: ${ROLES[*]:-none}"
