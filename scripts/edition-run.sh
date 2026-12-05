#!/bin/bash
# edition-run.sh — a box without a bench moved to an edition of the distribution (D-035), the
# check that the move would apply, and the way back. Run as root under systemd-run: the hub's
# `fleet upgrade`, `fleet rollback` and `fleet edition rehearse` copy it to /root/edition-run.sh,
# and fleet-agent runs the same file on a box the hub cannot reach.
#
#   MODE=preflight   every check that can refuse the move; nothing is changed
#   MODE=upgrade     the box's checkout moved to the edition's commit (its newest patch, when it
#                    has one), fast-forward only, and the roles that changed run; a role that fails
#                    returns the box to the commit it started from and runs those roles again
#   MODE=rollback    the checkout returned to the commit the last move started from (or to the
#                    edition MANIFEST names) and the roles that differ run again; the apps' data
#                    is not restored (an edition installs over the one before, not under it)
#   MANIFEST=file    the edition's manifest (key=value lines; scripts/FLEET.md, "Editions")
#
# Log: /root/edition-run-<date>.log. The run ends with one verdict line:
#   EDITION-PREFLIGHT-OK, EDITION-OK, EDITION-ROLLBACK-OK, or EDITION-FAILED: <reason>
# The edition the box runs is recorded in STAMP (/etc/iiab/fleet-edition), which the probe reads.
set -uo pipefail
MODE=${MODE:-preflight}
MANIFEST=${MANIFEST:-}
CHECKOUT=${CHECKOUT:-/opt/iiab/iiab}
STAMP=${STAMP:-/etc/iiab/fleet-edition}
IIAB_ENV=${IIAB_ENV:-/etc/iiab/iiab.env}
IIAB_STATE=${IIAB_STATE:-/etc/iiab/iiab_state.yml}
RUNROLE=${RUNROLE:-./runrole}                 # the distribution's own; it runs from the top of the checkout
ROOT_FLOOR_GB=${ROOT_FLOOR_GB:-2}             # what a role run needs on / at the least
LOG=${LOG:-/root/edition-run-$(date +%F).log}
LOCK=${LOCK:-/run/lock/bench-release.lock}    # the release lock: a reboot from the hub waits for it
BRANCH=fleet-edition
exec >>"$LOG" 2>&1   # plain append, as bench-upgrade.sh: a tee would lose the last lines at unit exit

fail() { echo "EDITION-FAILED: $*"; exit 1; }
# one key of the manifest, read literally (a key may hold a path with dots in it)
mval() { awk -v k="$1" 'index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }' "$MANIFEST"; }
sval() { awk -v k="$1" 'index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }' "$2" 2>/dev/null; }
# the commit an edition puts a box on: its newest patch that carries a commit, else the cut itself
target_of() {
  awk -F= '/^commit=/ { c = $2 } /^patch\.[0-9]+=/ { split(substr($0, index($0, "=") + 1), a, " "); if (a[1] ~ /^[0-9a-f]{40}$/) t = a[1] }
           END { print (t != "" ? t : c) }' "$1"
}
# runrole's own name for a role's lines in the state file (runrole: calibre-web -> calibreweb, the rest - -> _)
role_var() { case "$1" in calibre-web) echo calibreweb ;; *) echo "${1//-/_}" ;; esac; }
installed() { grep -q "^$(role_var "$1")_installed:[[:space:]]*[Tt]rue" "$IIAB_STATE" 2>/dev/null; }

case "$MODE" in preflight|upgrade|rollback) ;; *) fail "MODE must be preflight, upgrade or rollback (got $MODE)" ;; esac
echo "== $(date -Is) edition-run $MODE${MANIFEST:+ $MANIFEST}"
if [ "$MODE" != preflight ]; then
  exec 9>"$LOCK" || fail "the lock $LOCK cannot be opened"
  flock -n 9 || fail "another upgrade or rollback is running on this box. Nothing was touched"
fi

EDITION="" LINE="" UNTIL="" TARGET=""
if [ -n "$MANIFEST" ]; then
  [ -r "$MANIFEST" ] || fail "manifest $MANIFEST unreadable"
  [ "$(mval kind)" = edition ] || fail "$MANIFEST is not an edition's manifest (no kind=edition)"
  EDITION=$(mval release); LINE=$(mval line); UNTIL=$(mval until); TARGET=$(target_of "$MANIFEST")
  [[ "$EDITION" =~ ^iiab-[0-9]{4}\.(0[1-9]|1[0-2])$ ]] || fail "edition name '$EDITION' is not iiab-YYYY.MM"
  [[ "$TARGET" =~ ^[0-9a-f]{40}$ ]] || fail "the manifest names no full commit for $EDITION"
  [[ "$UNTIL" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || fail "the manifest names no end of patching (until=YYYY-MM-DD) for $EDITION"
  want_os=$(mval os); have_os=$(sval OS_VER "$IIAB_ENV" | tr -d '"')
  [ -n "$want_os" ] && [ "$want_os" != "$have_os" ] && fail "$EDITION was cut for $want_os; this box runs ${have_os:-an operating system it does not record}. Nothing was touched"
elif [ "$MODE" != rollback ]; then
  fail "MANIFEST is needed to $MODE"
fi

cd "$CHECKOUT" 2>/dev/null || fail "no checkout at $CHECKOUT"
[ -z "$(git status --porcelain --untracked-files=no)" ] || fail "the checkout at $CHECKOUT has local changes: $(git status --porcelain --untracked-files=no | head -3 | tr '\n' ' ')— nothing was touched"
HEAD_BRANCH=$(git rev-parse --abbrev-ref HEAD)
case "$HEAD_BRANCH" in master|"$BRANCH") ;; *) fail "the checkout is on branch $HEAD_BRANCH, neither master nor $BRANCH: nothing was touched" ;; esac
HEAD_NOW=$(git rev-parse HEAD)
if [ "$MODE" != rollback ] && [ -r "$STAMP.moving" ]; then
  fail "a move to an edition stopped half way on this box ($STAMP.moving): fleet rollback returns it to where that move started; nothing was touched"
fi

# The roles to run between two commits: the role directories that changed, and the roles that read
# a default that changed; of those, only the ones this box installed (its state file says so). The
# stages' own roles (0-init … 9-local-addons) are not run by name: 0-init runs with every role.
roles_between() {
  local from=$1 to=$2 keys k r
  {
    git diff --name-only "$from" "$to" -- roles/ | cut -d/ -f2
    keys=$(git diff -U0 "$from" "$to" -- vars/default_vars.yml | sed -n 's/^[-+]\([a-z_][a-z0-9_]*\):.*/\1/p' | sort -u)
    for k in $keys; do git grep -l -w -e "$k" "$to" -- roles/ 2>/dev/null | cut -d: -f2 | cut -d/ -f2; done
  } | sort -u | while read -r r; do
    [ -n "$r" ] || continue
    case "$r" in [0-9]-*) echo "stage role $r changed: not run by name (its roles run when they changed)" >&2; continue ;; esac
    if ! git cat-file -e "$to:roles/$r" 2>/dev/null; then
      installed "$r" && echo "role $r is not in the commit moved to: it stays installed as it is" >&2
      continue
    fi
    installed "$r" && echo "$r"
  done
}
REINSTALL=" $( [ -n "$MANIFEST" ] && mval reinstall ) "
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

# ---------------------------------------------------------------- rollback
if [ "$MODE" = rollback ]; then
  if [ -r "$STAMP.moving" ]; then          # a move that stopped half way: its own record says where it started
    BACK=$(sval FROM_COMMIT "$STAMP.moving"); BACK_BRANCH=$(sval FROM_BRANCH "$STAMP.moving")
  elif [ -n "$TARGET" ]; then
    BACK=$TARGET; BACK_BRANCH=$BRANCH
  elif [ -r "$STAMP" ]; then
    BACK=$(sval PREVIOUS_COMMIT "$STAMP"); BACK_BRANCH=$(sval PREVIOUS_BRANCH "$STAMP")
  else
    fail "this box records no edition to return from ($STAMP absent)"
  fi
  [[ "$BACK" =~ ^[0-9a-f]{40}$ ]] && git cat-file -e "$BACK^{commit}" 2>/dev/null || fail "the commit to return to (${BACK:-none recorded}) is not in this checkout"
  mapfile -t ROLES < <(roles_between "$HEAD_NOW" "$BACK")
  echo "back from $(git rev-parse --short HEAD) to $(git rev-parse --short "$BACK"): roles ${ROLES[*]:-none}"
  if [ "$BACK_BRANCH" = master ] && [ "$(git rev-parse master)" = "$BACK" ]; then
    git checkout -q master || fail "git checkout master failed"
  else
    git checkout -q -B "$BRANCH" "$BACK" || fail "git checkout of $BACK failed"
  fi
  if ! run_roles back "${ROLES[@]}"; then
    fail "role $FAILED_ROLE failed on the way back: the checkout is at $(git rev-parse --short HEAD) and $FAILED_ROLE did not finish; the box needs a hand"
  fi
  if [ -n "$TARGET" ] && [ ! -r "$STAMP.moving" ]; then  # back to a named edition: it is now the box's
    printf 'EDITION=%s\nLINE=%s\nUNTIL=%s\nCOMMIT=%s\nPREVIOUS_COMMIT=\nPREVIOUS_BRANCH=\nAPPLIED=%s\n' "$EDITION" "$LINE" "$UNTIL" "$BACK" "$(date -u +%FT%TZ)" > "$STAMP.new" && mv -f "$STAMP.new" "$STAMP"
    rm -f "$STAMP.prev"
  elif [ -r "$STAMP.prev" ] && [ ! -r "$STAMP.moving" ]; then
    mv -f "$STAMP.prev" "$STAMP"
  elif [ ! -r "$STAMP.moving" ]; then
    rm -f "$STAMP"                         # the box is back where it was before its first edition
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
  mapfile -t ROLES < <(roles_between "$HEAD_NOW" "$TARGET")
elif git merge-base --is-ancestor "$TARGET" "$HEAD_NOW"; then
  fail "the checkout ($(git rev-parse --short HEAD)) is ahead of $EDITION: a box takes an edition at or after the commit it runs; install it at the edition's tag, or wait for the next edition"
else
  fail "the checkout ($(git rev-parse --short HEAD)) and $EDITION have diverged: no fast-forward reaches the edition"
fi
# root's floor for the role runs
root_free=$(df -BG --output=avail / | awk 'NR==2 { print $1 + 0 }')
[ "${root_free:-0}" -ge "$ROOT_FLOOR_GB" ] || fail "/ has ${root_free:-?} GB free; a role run needs $ROOT_FLOOR_GB GB: nothing was touched"
# The content set, weighed: what the box does not hold yet (a file missing, or of another size),
# against the free space where it would go. The run does not fetch content; it refuses an edition
# the box could not hold.
declare -A NEED=() FREE=()
missing=0
while IFS= read -r line; do
  path=${line#content.}; path=${path%%=*}; size=${line#*=}; size=${size##* }
  [[ "$size" =~ ^[0-9]+$ ]] || continue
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
  # promotion to the long line); the way back recorded by the move that brought it here is kept
  sed -i -e "s/^LINE=.*/LINE=$LINE/" -e "s/^UNTIL=.*/UNTIL=$UNTIL/" "$STAMP"
  echo "EDITION-OK: $EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10} already; roles run: none"
  exit 0
fi
printf 'TO_COMMIT=%s\nFROM_COMMIT=%s\nFROM_BRANCH=%s\nFROM_EDITION=%s\n' "$TARGET" "$HEAD_NOW" "$HEAD_BRANCH" "$FROM_EDITION" > "$STAMP.moving"
git checkout -q -B "$BRANCH" "$TARGET" || { rm -f "$STAMP.moving"; fail "git checkout of $TARGET failed: the checkout is where it was"; }
if ! run_roles forward "${ROLES[@]}"; then
  broke=$FAILED_ROLE; again=("${RAN[@]}")
  echo "role $broke failed under $EDITION: returning the box to $(git rev-parse --short "$HEAD_NOW")"
  if [ "$HEAD_BRANCH" = master ] && [ "$(git rev-parse master)" = "$HEAD_NOW" ]; then git checkout -q master; else git checkout -q -B "$BRANCH" "$HEAD_NOW"; fi
  if run_roles back "${again[@]}"; then
    rm -f "$STAMP.moving"
    fail "role $broke failed under $EDITION; the box is back at $(git rev-parse --short HEAD)${FROM_EDITION:+ ($FROM_EDITION)} with ${again[*]} run again"
  fi
  rm -f "$STAMP.moving"
  fail "role $broke failed under $EDITION, and on the way back role $FAILED_ROLE failed too: the checkout is at $(git rev-parse --short HEAD); the box needs a hand (fleet runrole BOX $FAILED_ROLE once the fault is mended)"
fi
if [ -r "$STAMP" ]; then cp -f "$STAMP" "$STAMP.prev"; else rm -f "$STAMP.prev"; fi
printf 'EDITION=%s\nLINE=%s\nUNTIL=%s\nCOMMIT=%s\nPREVIOUS_COMMIT=%s\nPREVIOUS_BRANCH=%s\nAPPLIED=%s\n' \
  "$EDITION" "$LINE" "$UNTIL" "$TARGET" "$HEAD_NOW" "$HEAD_BRANCH" "$(date -u +%FT%TZ)" > "$STAMP.new" && mv -f "$STAMP.new" "$STAMP"
rm -f "$STAMP.moving"
echo "EDITION-OK: $EDITION ($LINE line, patched until $UNTIL) at ${TARGET:0:10}; roles run: ${ROLES[*]:-none}"
