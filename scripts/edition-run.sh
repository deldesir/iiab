#!/bin/bash
# edition-run.sh — a box without a bench moved to an edition of the distribution (D-035), the
# check that the move would apply, and the way back. Run as root under systemd-run: the hub's
# `fleet upgrade`, `fleet rollback` and `fleet edition rehearse` copy it to /root/edition-run.sh,
# and fleet-agent runs the same file on a box the hub cannot reach.
#
#   MODE=preflight   every check that can refuse the move; nothing is changed
#   MODE=upgrade     the box's checkout moved forward to the edition's commit (its newest patch,
#                    when it has one), fast-forward only, and the roles the move changes run; a
#                    role that fails returns the box to the commit it started from and runs those
#                    roles again
#   MODE=rollback    the box returned through the moves it made, one at a time (or back to the
#                    edition MANIFEST names, which must be behind it); the roles that differ run
#                    again; the apps' data is not restored (an edition installs over the one before)
#   MANIFEST=file    the edition's manifest (key=value lines; scripts/FLEET.md, "Editions")
#
# Log: /root/edition-run-<date>.log. The run ends with one verdict line:
#   EDITION-PREFLIGHT-OK, EDITION-OK, EDITION-ROLLBACK-OK, or EDITION-FAILED: <reason>
# The edition the box runs is in STAMP (/etc/iiab/fleet-edition), which the probe reads; every move
# the box can go back through is a file in STAMP.history (newest last); a move under way, either
# way, is STAMP.moving until it has ended, so a run that stopped can be finished by `rollback`.
set -uo pipefail
MODE=${MODE:-preflight}
MANIFEST=${MANIFEST:-}
CHECKOUT=${CHECKOUT:-/opt/iiab/iiab}
STAMP=${STAMP:-/etc/iiab/fleet-edition}
HISTORY=${HISTORY:-$STAMP.history}
IIAB_ENV=${IIAB_ENV:-/etc/iiab/iiab.env}
IIAB_STATE=${IIAB_STATE:-/etc/iiab/iiab_state.yml}
RUNROLE=${RUNROLE:-./runrole}                 # the distribution's own; it runs from the top of the checkout
ROOT_FLOOR_GB=${ROOT_FLOOR_GB:-2}             # what a role run needs on / at the least
LOG=${LOG:-/root/edition-run-$(date +%F).log}
LOCK=${LOCK:-/run/lock/bench-release.lock}    # the release lock: a reboot from the hub waits for it
BRANCH=fleet-edition
exec >>"$LOG" 2>&1   # plain append, as bench-upgrade.sh: a tee would lose the last lines at unit exit

fail() { echo "EDITION-FAILED: $*"; exit 1; }
# one key of a key=value file, read literally (a key may hold a path with dots in it)
sval() { awk -v k="$1" 'index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }' "$2" 2>/dev/null; }
mval() { sval "$1" "$MANIFEST"; }
# the commit an edition puts a box on: its newest patch that carries a commit, else the cut itself
target_of() {
  awk -F= '/^commit=/ { c = $2 } /^patch\.[0-9]+=/ { split(substr($0, index($0, "=") + 1), a, " "); if (a[1] ~ /^[0-9a-f]{40}$/) t = a[1] }
           END { print (t != "" ? t : c) }' "$1"
}
# runrole's own name for a role's lines in the state file (runrole: calibre-web -> calibreweb, the rest - -> _)
role_var() { case "$1" in calibre-web) echo calibreweb ;; *) echo "${1//-/_}" ;; esac; }
installed() { grep -q "^$(role_var "$1")_installed:[[:space:]]*[Tt]rue" "$IIAB_STATE" 2>/dev/null; }
has_state() { grep -q "^$(role_var "$1")_" "$IIAB_STATE" 2>/dev/null; }
# write a key=value file whole (never sed over it: a value from a manifest is data, not a command)
write_file() { local f=$1; shift; printf '%s\n' "$@" > "$f.new" && mv -f "$f.new" "$f"; }
newest() { ls "$HISTORY" 2>/dev/null | grep -E '^[0-9]{4}$' | sort | tail -1; }

case "$MODE" in preflight|upgrade|rollback) ;; *) fail "MODE must be preflight, upgrade or rollback (got $MODE)" ;; esac
echo "== $(date -Is) edition-run $MODE${MANIFEST:+ $MANIFEST}"
if [ "$MODE" != preflight ]; then
  exec 9>"$LOCK" || fail "the lock $LOCK cannot be opened"
  flock -n 9 || fail "another upgrade or rollback is running on this box. Nothing was touched"
fi

EDITION="" LINE="" UNTIL="" TARGET="" RUN_ALSO=" " REINSTALL=" "
if [ -n "$MANIFEST" ]; then
  [ -r "$MANIFEST" ] || fail "manifest $MANIFEST unreadable"
  [ "$(mval kind)" = edition ] || fail "$MANIFEST is not an edition's manifest (no kind=edition)"
  EDITION=$(mval release); LINE=$(mval line); UNTIL=$(mval until); TARGET=$(target_of "$MANIFEST")
  [[ "$EDITION" =~ ^iiab-[0-9]{4}\.(0[1-9]|1[0-2])$ ]] || fail "edition name '$EDITION' is not iiab-YYYY.MM"
  [[ "$LINE" =~ ^(current|long)$ ]] || fail "the manifest's line is neither current nor long"
  [[ "$UNTIL" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || fail "the manifest names no end of patching (until=YYYY-MM-DD) for $EDITION"
  [[ "$TARGET" =~ ^[0-9a-f]{40}$ ]] || fail "the manifest names no full commit for $EDITION"
  for r in $(mval run) $(mval reinstall); do
    [[ "$r" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fail "the manifest names a role that is not a role's name: $r"
  done
  RUN_ALSO=" $(mval run) "; REINSTALL=" $(mval reinstall) "
  want_os=$(mval os); have_os=$(sval OS_VER "$IIAB_ENV" | tr -d '"')
  [ -n "$want_os" ] && [ "$want_os" != "$have_os" ] && fail "$EDITION was cut for $want_os; this box runs ${have_os:-an operating system it does not record}. Nothing was touched"
elif [ "$MODE" != rollback ]; then
  fail "MANIFEST is needed to $MODE"
fi

cd "$CHECKOUT" 2>/dev/null || fail "no checkout at $CHECKOUT"
[ -z "$(git status --porcelain --untracked-files=no)" ] || fail "the checkout at $CHECKOUT has local changes: $(git status --porcelain --untracked-files=no | head -3 | tr '\n' ' ')— nothing was touched"
HEAD_BRANCH=$(git rev-parse --abbrev-ref HEAD)
# master: a box as installed and kept by hand; fleet-edition: a box on an edition; HEAD: a box
# installed at an edition's tag (a detached checkout)
case "$HEAD_BRANCH" in master|"$BRANCH"|HEAD) ;; *) fail "the checkout is on branch $HEAD_BRANCH, neither master nor $BRANCH: nothing was touched" ;; esac
HEAD_NOW=$(git rev-parse HEAD)
if [ "$MODE" != rollback ] && [ -r "$STAMP.moving" ]; then
  fail "a move stopped half way on this box ($STAMP.moving): fleet rollback finishes it, back to where it started; nothing was touched"
fi
root_floor() {
  local free; free=$(df -BG --output=avail / | awk 'NR==2 { print $1 + 0 }')
  [ "${free:-0}" -ge "$ROOT_FLOOR_GB" ] || fail "/ has ${free:-?} GB free; a role run needs $ROOT_FLOOR_GB GB: nothing was touched"
}

# The roles a move from one commit to another changes, of the roles this box installed:
# - a role whose directory changed;
# - a role that reads a default that changed, or a default built from one (followed five deep);
# - a role that includes a changed role this box has no state line for (a helper such as uv-service);
# - the roles the edition names in run= (on any move that changes something).
# A stage role (0-init … 9-local-addons) that changed is not applied by running roles by name: it
# is run only when the edition names it in run=, and otherwise the move is refused (UNAPPLIED).
UNAPPLIED=$(mktemp)
trap 'rm -f "$UNAPPLIED"' EXIT
roles_between() {
  local from=$1 to=$2 keys more k r i
  [ "$from" = "$to" ] && return 0
  {
    git diff --name-only "$from" "$to" -- roles/ | cut -d/ -f2
    keys=$(git diff -U0 "$from" "$to" -- vars/default_vars.yml | sed -n 's/^[-+]\([a-z_][a-z0-9_]*\):.*/\1/p' | sort -u)
    for _ in 1 2 3 4 5; do
      more=$(for k in $keys; do git show "$to:vars/default_vars.yml" 2>/dev/null | grep -E "^[a-z_][a-z0-9_]*:.*\b$k\b" | cut -d: -f1; done | sort -u)
      [ -z "$(comm -13 <(printf '%s\n' $keys | sort -u) <(printf '%s\n' $more | sort -u))" ] && break
      keys=$(printf '%s\n' $keys $more | sort -u)
    done
    for k in $keys; do git grep -l -w -e "$k" "$to" -- roles/ 2>/dev/null | cut -d: -f2 | cut -d/ -f2; done
  } | sort -u | while read -r r; do
    [ -n "$r" ] || continue
    case "$r" in
      [0-9]-*)
        if [[ "$RUN_ALSO" == *" $r "* ]]; then echo "$r"; else echo "$r" >> "$UNAPPLIED"; fi
        continue ;;
    esac
    if ! git cat-file -e "$to:roles/$r" 2>/dev/null; then
      installed "$r" && echo "role $r is not in the commit moved to: it stays installed as it is" >&2
      continue
    fi
    if installed "$r"; then echo "$r"; continue; fi
    has_state "$r" && continue                # a role this box knows and did not install
    for i in $(git grep -l -w -e "$r" "$to" -- 'roles/*/tasks/*' 'roles/*/meta/*' 2>/dev/null | cut -d: -f2 | cut -d/ -f2 | sort -u); do
      case "$i" in "$r"|[0-9]-*) continue ;; esac
      installed "$i" && echo "$i"
    done
  done | sort -u
  for r in $RUN_ALSO; do echo "$r"; done
}
ordered() { sort -u | awk '/^[0-9]-/ { print; next } { rest[++n] = $0 } END { for (i = 1; i <= n; i++) print rest[i] }'; }   # the stages first
run_roles() {   # run_roles <label> role…: every role in turn; the first that fails stops the list
  local label=$1 r flag; shift
  RAN=()
  for r in "$@"; do
    flag=""; [[ "$REINSTALL" == *" $r "* ]] && [ "$label" = forward ] && flag=--reinstall
    echo "-- role $r ${flag:+(reinstalled) }($label)"
    RAN+=("$r")
    $RUNROLE $flag "$r" "$LOG.ansible" </dev/null || { FAILED_ROLE=$r; return 1; }
  done
  return 0
}
checkout_to() {   # checkout_to <commit> <branch the box was on there>
  if [ "$2" = master ] && [ "$(git rev-parse master 2>/dev/null)" = "$1" ]; then git checkout -q master
  elif [ "$2" = HEAD ]; then git checkout -q --detach "$1"
  else git checkout -q -B "$BRANCH" "$1"; fi
}

# ---------------------------------------------------------------- rollback
if [ "$MODE" = rollback ]; then
  POP="" NAMED=""
  if [ -r "$STAMP.moving" ]; then
    # a move that stopped half way: finished here, back to where its own record says, with every role
    # it named run again (some may have run under the commit it was going to)
    BACK=$(sval TO_COMMIT "$STAMP.moving"); BACK_BRANCH=$(sval TO_BRANCH "$STAMP.moving"); POP=$(sval POP "$STAMP.moving")
    read -r -a ROLES <<< "$(sval ROLES "$STAMP.moving")"
    [ "$(sval DIRECTION "$STAMP.moving")" = back ] || { BACK=$(sval FROM_COMMIT "$STAMP.moving"); BACK_BRANCH=$(sval FROM_BRANCH "$STAMP.moving"); POP=""; }
  elif [ -n "$TARGET" ]; then
    git cat-file -e "$TARGET^{commit}" 2>/dev/null || fail "$EDITION's commit ${TARGET:0:10} is not in this checkout"
    git merge-base --is-ancestor "$TARGET" "$HEAD_NOW" || fail "$EDITION is not behind the box's checkout: a way back goes back (fleet upgrade moves a box forward)"
    BACK=$TARGET; BACK_BRANCH=$BRANCH; NAMED=1
    mapfile -t ROLES < <(roles_between "$HEAD_NOW" "$BACK" | ordered)
  elif [ -n "$(newest)" ]; then
    POP=$(newest)
    BACK=$(sval COMMIT "$HISTORY/$POP"); BACK_BRANCH=$(sval BRANCH "$HISTORY/$POP")
    RUN_ALSO=" $(sval RUN "$HISTORY/$POP") "      # what the move forward ran by name, run again on its way back
    mapfile -t ROLES < <(roles_between "$HEAD_NOW" "$BACK" | ordered)
  else
    fail "this box records no move to return from ($HISTORY is empty)"
  fi
  [[ "$BACK" =~ ^[0-9a-f]{40}$ ]] && git cat-file -e "$BACK^{commit}" 2>/dev/null || fail "the commit to return to (${BACK:-none recorded}) is not in this checkout"
  [ -s "$UNAPPLIED" ] && fail "the way back changes $(tr '\n' ' ' < "$UNAPPLIED")which no role run by name applies: nothing was touched"
  root_floor
  write_file "$STAMP.moving" "DIRECTION=back" "TO_COMMIT=$BACK" "TO_BRANCH=$BACK_BRANCH" "FROM_COMMIT=$HEAD_NOW" "POP=$POP" "ROLES=${ROLES[*]:-}"
  echo "back from $(git rev-parse --short HEAD) to $(git rev-parse --short "$BACK"): roles ${ROLES[*]:-none}"
  checkout_to "$BACK" "$BACK_BRANCH" || fail "git checkout of $BACK failed"
  if ! run_roles back "${ROLES[@]}"; then
    fail "role $FAILED_ROLE failed on the way back: the checkout is at $(git rev-parse --short HEAD) and $FAILED_ROLE did not finish; fleet rollback runs the way back's roles again once the fault is mended"
  fi
  if [ -n "$NAMED" ]; then                  # back to a named edition: it is now the box's; the moves after it are gone
    while [ -n "$(newest)" ]; do
      c=$(sval COMMIT "$HISTORY/$(newest)")
      [ "$c" != "$BACK" ] && git merge-base --is-ancestor "$c" "$BACK" && break
      rm -f "$HISTORY/$(newest)"
    done
    write_file "$STAMP" "EDITION=$EDITION" "LINE=$LINE" "UNTIL=$UNTIL" "COMMIT=$BACK" "APPLIED=$(date -u +%FT%TZ)"
  elif [ -n "$POP" ] && [ -r "$HISTORY/$POP" ]; then
    if [ -n "$(sval EDITION "$HISTORY/$POP")" ]; then
      grep -v -e '^BRANCH=' -e '^RUN=' "$HISTORY/$POP" > "$STAMP.new" && mv -f "$STAMP.new" "$STAMP"
    else
      rm -f "$STAMP"                        # back where it was before its first edition
    fi
    rm -f "$HISTORY/$POP"
  fi
  rm -f "$STAMP.moving"
  echo "EDITION-ROLLBACK-OK: at $(git rev-parse --short HEAD)$( [ -r "$STAMP" ] && echo " ($(sval EDITION "$STAMP"))" ); roles run again: ${ROLES[*]:-none}"
  exit 0
fi

# ---------------------------------------------------------------- preflight (and the upgrade's first half)
git fetch -q origin "+refs/heads/master:refs/remotes/origin/master" "+refs/heads/edition/*:refs/remotes/origin/edition/*" \
  "+refs/tags/iiab-*:refs/tags/iiab-*" 2>&1 | tail -3
git cat-file -e "$TARGET^{commit}" 2>/dev/null || fail "$EDITION's commit ${TARGET:0:10} is not on the fork (or the fork could not be reached): nothing was touched"
if [ "$HEAD_NOW" = "$TARGET" ]; then
  ROLES=()
  echo "the checkout is at $EDITION's commit already"
elif git merge-base --is-ancestor "$HEAD_NOW" "$TARGET"; then
  mapfile -t ROLES < <(roles_between "$HEAD_NOW" "$TARGET" | ordered)
elif git merge-base --is-ancestor "$TARGET" "$HEAD_NOW"; then
  fail "the checkout ($(git rev-parse --short HEAD)) is ahead of $EDITION: a box takes an edition at or after the commit it runs; install it at the edition's tag, or wait for the next edition"
else
  fail "the checkout ($(git rev-parse --short HEAD)) and $EDITION have diverged: no fast-forward reaches the edition"
fi
[ -s "$UNAPPLIED" ] && fail "the move changes the stage role(s) $(tr '\n' ' ' < "$UNAPPLIED")which running roles by name does not apply: the edition names how (run=<roles>), or it waits; nothing was touched"
root_floor
# The content set, weighed: what the box does not hold yet (a file missing, or of another size),
# against the free space where it would go. The run does not fetch content; it refuses an edition
# the box could not hold.
declare -A NEED=() FREE=()
missing=0
while IFS= read -r line; do
  path=${line#content.}; path=${path%=*}; size=${line##*=}; size=${size##* }
  [[ "$size" =~ ^[0-9]+$ ]] && [[ "$path" == /* ]] || continue
  if [ -f "$path" ] && [ "$(stat -c %s "$path")" = "$size" ]; then continue; fi
  dir=$(dirname "$path"); while [ ! -d "$dir" ]; do dir=$(dirname "$dir"); done
  mnt=$(stat -c %m "$dir")
  NEED[$mnt]=$(( ${NEED[$mnt]:-0} + size )); missing=$((missing + 1))
  [ -n "${FREE[$mnt]:-}" ] || FREE[$mnt]=$(df -B1 --output=avail "$dir" | awk 'NR==2 { print $1 + 0 }')
done < <(grep '^content\./' "$MANIFEST")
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
  write_file "$STAMP" "EDITION=$EDITION" "LINE=$LINE" "UNTIL=$UNTIL" "COMMIT=$TARGET" "APPLIED=$(sval APPLIED "$STAMP")"
  echo "EDITION-OK: $EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10} already; roles run: none"
  exit 0
fi
write_file "$STAMP.moving" "DIRECTION=forward" "TO_COMMIT=$TARGET" "FROM_COMMIT=$HEAD_NOW" "FROM_BRANCH=$HEAD_BRANCH" "ROLES=${ROLES[*]:-}"
git checkout -q -B "$BRANCH" "$TARGET" || { rm -f "$STAMP.moving"; fail "git checkout of $TARGET failed: the checkout is where it was"; }
if ! run_roles forward "${ROLES[@]}"; then
  broke=$FAILED_ROLE; again=("${RAN[@]}")
  echo "role $broke failed under $EDITION: returning the box to $(git rev-parse --short "$HEAD_NOW")"
  checkout_to "$HEAD_NOW" "$HEAD_BRANCH"
  # from here the record is a way back: if it stops, fleet rollback runs these roles again
  write_file "$STAMP.moving" "DIRECTION=back" "TO_COMMIT=$HEAD_NOW" "TO_BRANCH=$HEAD_BRANCH" "FROM_COMMIT=$TARGET" "POP=" "ROLES=${again[*]}"
  if run_roles back "${again[@]}"; then
    rm -f "$STAMP.moving"
    fail "role $broke failed under $EDITION; the box is back at $(git rev-parse --short HEAD)${FROM_EDITION:+ ($FROM_EDITION)} with ${again[*]} run again"
  fi
  fail "role $broke failed under $EDITION, and on the way back role $FAILED_ROLE failed too: the checkout is at $(git rev-parse --short HEAD); fleet rollback runs the way back's roles again once the fault is mended"
fi
# where the box was, kept so that the way back can return to it: the stamp it had, or none
mkdir -p "$HISTORY"
last=$(newest)
slot=$(printf '%04d' $(( ${last:+10#$last} + 1 )))
if [ -r "$STAMP" ]; then
  { grep -v -e '^BRANCH=' -e '^RUN=' "$STAMP"; echo "BRANCH=$HEAD_BRANCH"; echo "RUN=$(echo $RUN_ALSO)"; } > "$HISTORY/$slot"
else
  write_file "$HISTORY/$slot" "EDITION=" "COMMIT=$HEAD_NOW" "BRANCH=$HEAD_BRANCH" "RUN=$(echo $RUN_ALSO)"
fi
write_file "$STAMP" "EDITION=$EDITION" "LINE=$LINE" "UNTIL=$UNTIL" "COMMIT=$TARGET" "APPLIED=$(date -u +%FT%TZ)"
rm -f "$STAMP.moving"
echo "EDITION-OK: $EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10}; roles run: ${ROLES[*]:-none}"
