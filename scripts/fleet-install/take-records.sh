#!/bin/bash
# take-records.sh: on a hub that stands by, fetch the newest records of the hub that acts and restore them. This machine
# stays quiet: it shows the fleet as it was last night, and acts on nothing (import-control-plane.sh).
#
# It asks the other hub over ssh with a key of its own, which may run one command there, fleet-backup-give records: that
# one opens the records and hands them over, so neither the fleet passphrase nor the rest of an export (the lease signing
# key, the day codes, the other sites) is ever on this machine. Run every hour by fleet-records.timer: it asks for a
# stamp first and fetches only what it has not restored yet, so a hub that was off is caught up with when it is back.
# It restores nothing older than what is here, and nothing over the records of a machine that was put quiet by hand:
# that one acted as a hub, and may know more than the other. An export that could not be restored is not fetched again
# for twelve hours.
#   take-records.sh --now      neither waits any longer: the other hub has everything this one knew. The records that are
#                              here already are restored once more, for an import that ended with warnings. An export
#                              made before this machine last acted is still refused
#   take-records.sh --older    even that, or an older one than what is here: after a clock was wrong, or the other
#                              hub was itself set back
#
# /etc/iiab/fleet-records.conf   HUB=<address of the hub that acts>   (roles/fleet_hub writes it: fleet_hub_standby_for)
# /etc/iiab/fleet-records.key    its key; the line to list on the other hub is in fleet-records.line beside it
#
# Exit 0 up to date, restored, or the other hub is off; 1 something needs a look, a hub silent for more than two days too.
set -uo pipefail
ETC=${FLEET_RECORDS_ETC:-/etc/iiab}; STATE=${FLEET_RECORDS_STATE:-/var/lib/fleet}; TMP=${FLEET_RECORDS_TMP:-/var/tmp}      # the tests' to change
CONF=$ETC/fleet-records.conf; KEY=$ETC/fleet-records.key; QUIET=$ETC/fleet-quiet
IMPORT=${FLEET_RECORDS_IMPORT:-$(dirname "$(readlink -f "$0")")/import-control-plane.sh}
OLD_HOURS=50      # as the digest of the hub that acts counts it
STAMP='[0-9]{8}-[0-9]{6}'
FAILED=$ETC/fleet-records.failed      # the stamp of an export that was not restored, and when
fail() { echo "take-records: $*" >&2; exit 1; }
ASKED=${1-}; [ $# -le 1 ] && [[ $ASKED =~ ^(--now|--older)?$ ]] || fail "usage: take-records.sh [--now | --older]"

[ -s "$CONF" ] || fail "no $CONF: this machine stands by for no hub (fleet_hub_standby_for in $ETC/local_vars.yml, then ./runrole fleet_hub)"
HUB=$(sed -n 's/^HUB=//p' "$CONF" | tail -1)
[[ $HUB =~ ^[A-Za-z0-9][A-Za-z0-9.:-]*$ ]] || fail "HUB in $CONF is no address"
[ -s "$KEY" ] || fail "no key at $KEY: ./runrole fleet_hub makes it"
[ -e "$QUIET" ] || [ ! -e "$ETC/fleet.yml" ] || { echo "this machine acts as the hub: it takes no other hub's records"; exit 0; }
[ -n "$ASKED" ] || [ ! -e "$ETC/fleet.yml" ] || [[ $(head -n 1 "$QUIET") == "restored from "* ]] || fail "this machine was put quiet by hand, and its records may be newer than the other hub's: nothing is restored over them. Once the hub at $HUB has all of them, and has made an export since, $0 --now"
held=""; for f in "$ETC"/fleet-lease.key "$ETC"/fleet-lease-codes "$ETC"/fleet-backup.passphrase "$ETC"/fleet-backup.passphrase.d "$STATE"/assistant; do [ ! -e "$f" ] || held+=" $f"; done
[ -z "$held" ] || echo "from an earlier time, this machine holds what only a hub that acts needs:$held (scripts/FLEET.md, \"A hub that stands by\")" >&2
find "$TMP" -maxdepth 1 -name 'fleet-records.*' -mmin +1440 -exec rm -rf {} +      # opened records that a power cut left
W=$(mktemp -d "$TMP/fleet-records.XXXXXX") || fail "no room in $TMP"
trap 'rm -rf "$W"' EXIT; trap 'exit 130' INT TERM
umask 077

# What this machine holds: the stamp in the first line of the quiet file, unless the import that wrote it did not end.
have=""; grep -q '^unfinished=' "$QUIET" 2>/dev/null || have=$(sed -nE "1s/^restored from control-plane-[a-z]+-($STAMP)\\..*/\\1/p" "$QUIET" 2>/dev/null)
old() {     # whether what is here is older than two nights; what was never restored is not old
  [ -n "$have" ] && [ $(( $(date +%s) - $(date -d "${have:0:4}-${have:4:2}-${have:6:2} ${have:9:2}:${have:11:2}:${have:13:2}" +%s) )) -gt $((OLD_HOURS * 3600)) ]
}
# Nothing but this key is offered, no connection of root's is used, and a host key that is not known yet is refused.
ask() {
  ssh -F /dev/null -i "$KEY" -o IdentitiesOnly=yes -o IdentityAgent=none -o ControlPath=none -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o ConnectTimeout=20 -o ServerAliveInterval=30 -o ServerAliveCountMax=6 "root@$HUB" "$1" 2> "$W/ssh.err" < /dev/null
}
# ssh's own words when the other machine did not answer, or went away meanwhile
away() { grep -qE '^ssh: |timed out|No route to host|not responding|Broken pipe|Connection reset by|closed by remote host' "$W/ssh.err" && ! grep -qE 'ermission denied|ost key verification' "$W/ssh.err"; }
no_answer() {     # no_answer RC: what a request that failed means
  sed 's/^/  /' "$W/ssh.err" >&2
  [ "$1" -eq 255 ] && away || fail "the hub at $HUB did not give its records (above)"
  ! old || fail "the hub at $HUB does not answer, and the records here are of $have"
  echo "the hub at $HUB does not answer: it is asked again in an hour (here: ${have:-nothing yet})"; exit 0
}

newest=$(ask which-records); rc=$?
[ $rc -eq 0 ] || no_answer $rc
[[ $newest =~ ^$STAMP$ ]] || fail "the hub at $HUB answered something else than a stamp"
if [ "$newest" = "$have" ] && [ -z "$ASKED" ]; then
  ! old || fail "the hub at $HUB answers, and its newest export is of $have: look at fleet-export.timer there"
  echo "up to date: the records of $have"; exit 0
fi

[[ $ASKED = --older || -z $have || ! $newest < $have ]] || fail "the newest export of the hub at $HUB is of $newest, and the records here are of $have: nothing older is restored. If a clock was wrong when these were made, or that hub was set back: $0 --older"
if [ -z "$ASKED" ] && read -r stamp when 2>/dev/null < "$FAILED" && [ "$stamp" = "$newest" ] && [ $(( $(date +%s) - when )) -lt 43200 ]; then
  fail "the records of $newest could not be restored at $(date -d "@$when" '+%d %b %H:%M'), so they are left for twelve hours (journalctl -u fleet-records; $0 --now tries again)"
fi
echo "fetching the records of $newest (here: ${have:-nothing yet})"
f=$W/control-plane-records-$newest.tar
ask "give-records $newest" > "$f"; rc=$?
[ $rc -eq 0 ] || no_answer $rc
# A tar file ends in two blocks of zeros. One that is cut short may still list its manifest, which stands anywhere in it.
{ [ -z "$(tail -c 1024 "$f" | tr -d '\0')" ] && tar -tf "$f" 2>/dev/null | grep -xF ./MANIFEST.txt > /dev/null; } || fail "what came is not whole ($(stat -c %s "$f") bytes): it is fetched again in an hour"
older=(); [ "$ASKED" != --older ] || older=(--older)
bash "$IMPORT" "$f" "${older[@]}"; rc=$?
case $rc in 0) how=whole ;; 1) how=with-warnings ;; *) echo "$newest $(date +%s)" > "$FAILED"; fail "the records of $newest were not restored (above)" ;; esac
rm -f "$FAILED"
ask "have-records $newest $how" || echo "the hub at $HUB could not be told that they are here: its digest goes on counting from the last time" >&2
echo "restored the records of $newest ($how)"
[ $rc -eq 0 ] || echo "once what the warnings ask for is done: $0 --now"
[ -z "$ASKED" ] || systemctl is-enabled -q fleet-records.timer 2>/dev/null || echo "and the timer is off: systemctl enable --now fleet-records.timer makes this machine follow from now on"
