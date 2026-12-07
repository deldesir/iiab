#!/bin/bash
# edition-run.sh — a box without a bench moved to an edition of the distribution (D-035), the
# check that the move would apply, and the way back. Run as root under systemd-run: the hub's
# `fleet upgrade`, `fleet rollback` and `fleet edition rehearse` copy it to /root/edition-run.sh,
# and fleet-agent runs the same file on a box the hub cannot reach.
#
#   MODE=preflight   every check that can refuse the move; nothing is changed
#   MODE=upgrade     the box's checkout moved forward to the edition's commit (its newest patch,
#                    when it has one), fast-forward only, and the roles the edition names run
#                    (run=, and reinstall= installed again), of the roles this box installed (its
#                    state file records them); never a stage; a role that fails returns the box
#                    to the commit it started from and runs them again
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
# A role the edition names runs where the box installed it (its X_installed line), so a move installs nothing
# new; every role the fleet moves records itself so (hardening too). A move never runs a stage (N-name): a stage
# includes roles by conditions no box can all foresee and writes the install's STAGE; the roles in it are named
# one by one when they change.
has_state() { grep -q "^$(role_var "$1")_" "$IIAB_STATE" 2>/dev/null; }
# write a key=value file whole (never sed over it: a value from a manifest is data, not a command)
write_file() { local f=$1; shift; printf '%s\n' "$@" > "$f.new" && mv -f "$f.new" "$f"; }
newest() { ls "$HISTORY" 2>/dev/null | grep -E '^[0-9]{4}$' | sort | tail -1; }
role_names() { local r; for r in "$@"; do [[ "$r" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || return 1; done; }
# An edition's current name: a stamp written before the rename says iiab-YYYY.MM, read as edition-YYYY.MM
edition_name() { local v=$1; [[ "$v" =~ ^iiab-([0-9]{4}\.(0[1-9]|1[0-2]))$ ]] && v="edition-${BASH_REMATCH[1]}"; printf '%s' "$v"; }

case "$MODE" in preflight|upgrade|rollback) ;; *) fail "MODE must be preflight, upgrade or rollback (got $MODE)" ;; esac
echo "== $(date -Is) edition-run $MODE${MANIFEST:+ $MANIFEST}"
if [ "$MODE" != preflight ]; then
  exec 9>"$LOCK" || fail "the lock $LOCK cannot be opened"
  flock -n 9 || fail "another upgrade or rollback is running on this box. Nothing was touched"
  # the stamp and the moves behind it take the editions' current name once (iiab-YYYY.MM -> edition-YYYY.MM)
  for f in "$STAMP" "$HISTORY"/*; do
    [ -f "$f" ] && grep -qE '^EDITION=iiab-[0-9]{4}\.(0[1-9]|1[0-2])$' "$f" || continue
    sed -E 's/^EDITION=iiab-([0-9]{4}\.(0[1-9]|1[0-2]))$/EDITION=edition-\1/' "$f" > "$f.new" && mv -f "$f.new" "$f" \
      || fail "$f could not take the editions' current name (free room on $(dirname "$f")): nothing else changed"
  done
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
  [[ "$EDITION" =~ ^edition-[0-9]{4}\.(0[1-9]|1[0-2])$ ]] || fail "edition name '$EDITION' is not edition-YYYY.MM"
  [[ "$LINE" =~ ^(current|long)$ ]] || fail "the manifest's line is neither current nor long"
  [[ "$UNTIL" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || fail "the manifest names no end of patching (until=YYYY-MM-DD) for $EDITION"
  [[ "$TARGET" =~ ^[0-9a-f]{40}$ ]] || fail "the manifest names no full commit for $EDITION"
  FROM_EDITION=$(edition_name "$(sval EDITION "$STAMP")")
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
  # units the edition's roles turn off, and the iiab.ini switches (X_enabled) that say so: a move that ends leaves them off
  read -r -a NAMED_OFF <<< "$(mval "off$LISTS")"
  for u in "${NAMED_OFF[@]}"; do
    [[ "$u" =~ $UNIT_RE || "$u" =~ ^[a-z0-9_]+_enabled$ ]] \
      || fail "the manifest's off= names '$u', which is neither a unit's name (a .service, .socket or .timer) nor an iiab.ini switch (X_enabled)"
  done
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
  local again=" $1 " r flag; shift
  RAN=()
  for r in "$@"; do
    # a record an earlier script wrote may name a stage; a way back to a commit from before a role came has none to run
    case "$r" in [0-9]-*) echo "   (stage $r: a move never runs a stage, not run)"; continue ;; esac
    [ -d "roles/$r" ] || { echo "   (role $r is not in this commit: nothing to run here)"; continue; }
    flag=""; [[ "$again" == *" $r "* ]] && flag=--reinstall
    # runrole --reinstall needs the role's lines in the state file; a reinstall that stopped half way has
    # taken them away, and a plain run then installs the role again (its install runs when nothing says it ran)
    [ -n "$flag" ] && ! has_state "$r" && flag="" && echo "   ($r has no line in the state file: a plain run installs it again)"
    echo "-- role $r${flag:+ (installed again)}"
    RAN+=("$r")
    # runrole asks on the terminal for a role already installed: without a terminal of its own (a new
    # session) the question falls through, so a run started at a console never waits on a prompt nobody sees
    if ! setsid -w $RUNROLE $flag "$r" "$LOG.ansible" </dev/null; then
      KEEP_OFF="" keep_services || true        # what the roles that ran turned off, on again before anything else (all of it: the box goes back)
      FAILED_ROLE="role $r"; return 1
    fi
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
  # (one the edition names in off= is left False by a move forward that ends, and recorded with the units it left off)
  local o
  for o in ${INI_ON:-}; do
    [[ "$o" =~ ^[a-z0-9_]+_enabled$ ]] || continue
    grep -qx "$o = False" "$IIAB_INI" 2>/dev/null </dev/null || continue
    if [[ "${KEEP_OFF:-}" == *" $o "* ]]; then
      [[ " ${LEFT_OFF[*]:-} " == *" $o "* ]] && continue
      echo "-- $o in $(basename "$IIAB_INI"), True when the move started, was turned to False by its roles, as $EDITION names (off=): left so"
      LEFT_OFF+=("$o"); continue
    fi
    sed -i "s/^$o = False\$/$o = True/" "$IIAB_INI" && echo "-- $o in $(basename "$IIAB_INI"), True when the move started, was turned to False by its roles: put back"
  done
}
kind_of() { case "$1" in *.service) echo service ;; *) echo unit ;; esac; }
# a pause, with its own ID: the box's agent takes no edition, and the hub moves the box no further, until
# a person resumes it (fleet edition resume, which names the ID; or fleet-agent resume on the box)
pause_here() { write_file "$HOLD" "ID=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')" "SINCE=$(TZ=UTC printf '%(%Y-%m-%dT%H:%M:%SZ)T' -1)" ${1:+"WHY=$1"}; }
keep_services() {   # every unit on when the move started, on again (and every enabled one enabled); each is tried, and those that will not start fail the list
  # (a move forward that ends leaves off the units its edition names in off=, KEEP_OFF; a way back brings back everything)
  local u bad=()
  for u in ${SERVICES_ON:-}; do
    [[ "$u" =~ $UNIT_RE ]] || continue
    # a unit its role removed is recorded with those left off: a way back that brings its file back turns it on again
    $SYSTEMCTL cat -- "$u" >/dev/null 2>&1 </dev/null || { echo "   ($(kind_of "$u") $u, on when the move started, is gone: its role removed it)"; LEFT_OFF+=("$u"); continue; }
    $SYSTEMCTL is-enabled --quiet -- "$u" </dev/null 2>/dev/null && $SYSTEMCTL is-active --quiet -- "$u" </dev/null 2>/dev/null && continue
    if [[ "${KEEP_OFF:-}" == *" $u "* ]]; then echo "-- $(kind_of "$u") $u, on when the move started, was turned off by its roles, as $EDITION names (off=): left off"; LEFT_OFF+=("$u"); continue; fi
    echo "-- $(kind_of "$u") $u, on when the move started, was turned off by its roles: turned back on"
    $SYSTEMCTL enable --now -- "$u" >/dev/null 2>&1 </dev/null || bad+=("$u")
  done
  for u in ${ENABLED_ON:-}; do
    [[ "$u" =~ $UNIT_RE ]] || continue
    $SYSTEMCTL cat -- "$u" >/dev/null 2>&1 </dev/null || { LEFT_OFF+=("$u"); continue; }
    $SYSTEMCTL is-enabled --quiet -- "$u" </dev/null 2>/dev/null && continue
    if [[ "${KEEP_OFF:-}" == *" $u "* ]]; then echo "-- $(kind_of "$u") $u, enabled when the move started, was disabled by its roles, as $EDITION names (off=): left so"; LEFT_OFF+=("$u"); continue; fi
    echo "-- $(kind_of "$u") $u, enabled when the move started (not running), was disabled by its roles: enabled again, not started"
    $SYSTEMCTL enable -- "$u" >/dev/null 2>&1 </dev/null || bad+=("$u")
  done
  keep_ini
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
    MOVING_INI=$(grep -q '^INI=' "$STAMP.moving" && echo yes); MOVING_INI_ON=$(sval INI "$STAMP.moving")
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
      # units the move left off (RETIRED=: those its edition names in off=, or an earlier script's retired ones): on again if on before that move
      for u in $(sval RETIRED "$HISTORY/$POP"); do [[ "$u" =~ $UNIT_RE && " $(sval SERVICES "$HISTORY/$POP") " == *" $u "* && " $kept " != *" $u "* ]] && kept+="$u "; done
      SERVICES_ON=$kept
      # enabled now (not running) and enabled before the move, running or not
      before=" $(sval SERVICES "$HISTORY/$POP") $(sval ENABLED "$HISTORY/$POP") "; kept=""
      for u in $ENABLED_ON; do [[ "$before" == *" $u "* ]] && kept+="$u "; done
      for u in $(sval RETIRED "$HISTORY/$POP"); do [[ "$u" =~ $UNIT_RE && " $(sval ENABLED "$HISTORY/$POP") " == *" $u "* && " $kept " != *" $u "* ]] && kept+="$u "; done
      ENABLED_ON=$kept
    fi
  else
    fail "this box records no move to return from ($HISTORY is empty)"
  fi
  role_names "${ROLES[@]}" $AGAIN || fail "the record of the move names a role that is not a role's name"
  INI_ON=$(ini_on)
  [ -n "${MOVING_INI:-}" ] && INI_ON=$MOVING_INI_ON   # those True when the move it finishes started (an older record names none)
  if [ -z "$(sval DIRECTION "$STAMP.moving" 2>/dev/null)" ] && [ -n "${POP:-}" ] && grep -q '^INI=' "$HISTORY/$POP" 2>/dev/null; then
    before=" $(sval INI "$HISTORY/$POP") "; kept=""   # True now and True before the move it undoes
    for o in $INI_ON; do [[ "$before" == *" $o "* ]] && kept+="$o "; done
    for o in $(sval RETIRED "$HISTORY/$POP"); do [[ "$o" =~ ^[a-z0-9_]+_enabled$ && "$before" == *" $o "* && " $kept " != *" $o "* ]] && kept+="$o "; done
    INI_ON=$kept
  fi
  [[ "$BACK" =~ ^[0-9a-f]{40}$ ]] && git cat-file -e "$BACK^{commit}" 2>/dev/null || fail "the commit to return to (${BACK:-none recorded}) is not in this checkout"
  root_floor
  write_file "$STAMP.moving" "DIRECTION=back" "TO_COMMIT=$BACK" "TO_BRANCH=$BACK_BRANCH" "FROM_COMMIT=$HEAD_NOW" "POP=$POP" "ROLES=${ROLES[*]:-}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "INI=$INI_ON" \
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
  "+refs/tags/edition-*:refs/tags/edition-*" 2>&1 | tail -3
git cat-file -e "$TARGET^{commit}" 2>/dev/null || fail "$EDITION's commit ${TARGET:0:10} is not on the fork (or the fork could not be reached): nothing was touched"
ROLES=() AGAIN=""
if [ "$HEAD_NOW" = "$TARGET" ]; then
  echo "the checkout is at $EDITION's commit already"
elif git merge-base --is-ancestor "$HEAD_NOW" "$TARGET"; then
  # What this move reaches, read from where the box stands: every reached role this box installed must be
  # named by the edition (run=, reinstall=) or left on purpose (left=); a list short of the box's own move
  # stops it here. What runs: the named roles this move reaches, of those the box installed. A stage is
  # said, never run.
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
    if [ "$a" = stage ]; then STAGED+="$b "; continue; fi
    installed "$a" || continue
    HERE+=("$a")
    [[ "$NAMED" == *" $a "* || "$LEFT" == *" $a "* ]] || LOOSE+=("$a")
  done <<< "$reached"
  [ ${#LOOSE[@]} -eq 0 ] || fail "the move from $(git rev-parse --short HEAD) reaches ${LOOSE[*]}, which $EDITION does not name (run=, reinstall= or left=): the hub sends a box further back the roles of its whole path; nothing was touched"
  outside=$(git diff --name-only "$HEAD_NOW" "$TARGET" -- . ':(exclude)roles/' | wc -l)
  for r in "${NAMED_RUN[@]}" "${NAMED_REINSTALL[@]}"; do
    case "$r" in [0-9]-*) echo "stage $r, named by $EDITION: a move never runs a stage, not run" ;; esac
  done
  for r in "${NAMED_RUN[@]}" "${NAMED_REINSTALL[@]}"; do
    case "$r" in [0-9]-*) continue ;; esac
    [[ " ${ROLES[*]:-} " == *" $r "* ]] && continue
    # a role the edition's commit does not carry (removed, or renamed: the new name is another role) has nothing to run
    git cat-file -e "$TARGET:roles/$r/tasks" 2>/dev/null || { echo "role $r, named by $EDITION, is not in its commit: not run"; continue; }
    if [[ " ${HERE[*]:-} " == *" $r "* ]]; then ROLES+=("$r")
    elif installed "$r"; then echo "role $r, named by $EDITION, is not reached by this move: not run"
    else echo "role $r, named by $EDITION, is not installed here: not run"; fi
  done
  for r in "${NAMED_REINSTALL[@]}"; do case "$r" in [0-9]-*) continue ;; esac; [[ " ${ROLES[*]:-} " == *" $r "* ]] && AGAIN+=" $r"; done
  AGAIN=${AGAIN# }
  echo "since $(git rev-parse --short HEAD): reached $(echo $reached | tr '\n' ' '); to run here: ${HERE[*]:-none}; stages changed (a move runs none): $(s=$(echo $STAGED); echo "${s:-none}"); $outside file(s) changed outside the roles"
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
echo "$EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10}: roles that would run: ${ROLES[*]:-none}${NAMED_OFF[*]:+; units its roles turn off, left off: ${NAMED_OFF[*]}}"
if [ "$MODE" = preflight ]; then
  echo "EDITION-PREFLIGHT-OK"
  exit 0
fi

# ---------------------------------------------------------------- upgrade
FROM_EDITION=$(edition_name "$(sval EDITION "$STAMP")")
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
SERVICES_ON=$(services_on); ENABLED_ON=$(services_enabled); INI_ON=$(ini_on)
write_file "$STAMP.moving" "DIRECTION=forward" "TO_COMMIT=$TARGET" "FROM_COMMIT=$HEAD_NOW" "FROM_BRANCH=$HEAD_BRANCH" "POP=$SLOT" "ROLES=${ROLES[*]:-}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "INI=$INI_ON" \
  || { rm -f "$STAMP.moving.new"; fail "the record of the move could not be written ($STAMP.moving; free room on $(dirname "$STAMP")): nothing was touched"; }
git checkout -q -B "$BRANCH" "$TARGET" || { rm -f "$STAMP.moving"; fail "git checkout of $TARGET failed: the checkout is where it was"; }
KEEP_OFF=" ${NAMED_OFF[*]:-} "; LEFT_OFF=()
if ! run_roles "$AGAIN" "${ROLES[@]}"; then
  KEEP_OFF=""                                  # the way back brings back every unit that was on
  broke=$FAILED_ROLE; again=("${RAN[@]}")
  echo "$broke failed under $EDITION: returning the box to $(git rev-parse --short "$HEAD_NOW")"
  checkout_to "$HEAD_NOW" "$HEAD_BRANCH"
  # from here the record is a way back: if it stops, fleet rollback runs these roles again
  write_file "$STAMP.moving" "DIRECTION=back" "TO_COMMIT=$HEAD_NOW" "TO_BRANCH=$HEAD_BRANCH" "FROM_COMMIT=$TARGET" "POP=" "ROLES=${again[*]}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "INI=$INI_ON"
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
  { grep -v -e '^BRANCH=' -e '^RUN=' -e '^REINSTALL=' -e '^AT=' -e '^SERVICES=' -e '^ENABLED=' -e '^RETIRED=' -e '^INI=' "$STAMP"; echo "AT=$HEAD_NOW"; echo "BRANCH=$HEAD_BRANCH"; echo "RUN=${ROLES[*]:-}"; echo "REINSTALL=$AGAIN"; echo "SERVICES=$SERVICES_ON"; echo "ENABLED=$ENABLED_ON"; [ ${#LEFT_OFF[@]} -eq 0 ] || echo "RETIRED=${LEFT_OFF[*]}"; echo "INI=$INI_ON"; } > "$HISTORY/$SLOT.new"
else
  { [ ${#LEFT_OFF[@]} -eq 0 ] || echo "RETIRED=${LEFT_OFF[*]}"
    printf '%s\n' "EDITION=" "COMMIT=$HEAD_NOW" "BRANCH=$HEAD_BRANCH" "RUN=${ROLES[*]:-}" "REINSTALL=$AGAIN" "SERVICES=$SERVICES_ON" "ENABLED=$ENABLED_ON" "INI=$INI_ON"; } > "$HISTORY/$SLOT.new"
fi && mv -f "$HISTORY/$SLOT.new" "$HISTORY/$SLOT" || { rm -f "$HISTORY/$SLOT.new"; unrecorded "where the box stood ($HISTORY/$SLOT)"; }
write_file "$STAMP" "EDITION=$EDITION" "LINE=$LINE" "UNTIL=$UNTIL" "COMMIT=$TARGET" "APPLIED=$(date -u +%FT%TZ)" || unrecorded "the edition it runs ($STAMP)"
rm -f "$STAMP.moving" "$HOLD"
echo "EDITION-OK: $EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10}; roles run: ${ROLES[*]:-none}"
