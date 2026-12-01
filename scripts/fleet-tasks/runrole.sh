#!/bin/bash
# Semaphore task wrapper: run an IIAB role on a box through the box's own `runrole`.
# IIAB playbooks read /etc/iiab/local_vars.yml and iiab_state.yml on the machine they run on,
# so they are never driven from the hub with Ansible over SSH; the hub only starts them.
#   BOX   box id from the inventory (hub = local)      ROLE  role name, e.g. erpnext
#   TAGS  optional comma-separated tags (uses the run-one-role.yml form that accepts --tags)
#   VARS  optional variables for this run, as JSON text (a mapping); written to a private file
#         for `fleet runrole --vars`, which keeps a copy with the run's record
set -uo pipefail
[ -n "${BOX:-}" ] && [ -n "${ROLE:-}" ] || { echo "BOX and ROLE required"; exit 2; }
[[ "$BOX" =~ ^[a-z0-9][a-z0-9-]*$ ]] && [[ "$ROLE" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || { echo "BOX must be a box id or alias, ROLE a role name" >&2; exit 2; }
if [ -n "${VARS:-}" ]; then
  f=$(mktemp /tmp/fleet-runrole-vars.XXXXXX) || exit 2
  printf '%s\n' "$VARS" > "$f"
  sudo -n /usr/local/sbin/fleet runrole "$BOX" "$ROLE" ${TAGS:+--tags "$TAGS"} --vars "$f"; rc=$?
  rm -f "$f"; exit $rc
fi
exec sudo -n /usr/local/sbin/fleet runrole "$BOX" "$ROLE" ${TAGS:+--tags "$TAGS"}
