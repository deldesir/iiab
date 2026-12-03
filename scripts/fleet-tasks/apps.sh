#!/bin/bash
# Semaphore task wrapper: switch a catalog service on or off on a box (fleet apps, D-034).
#   BOX      box id or alias                     SERVICE  the catalog's service id (a row with switches)
#   ACTION   enable | disable                    ANYWAY   yes = a service offered case by case, with the owner's word
# The box's own local vars take the switches and the box's own role runs; the inventory's
# service list is the record. A disable stops the units and keeps the data.
set -uo pipefail
[ -n "${BOX:-}" ] && [ -n "${SERVICE:-}" ] && [ -n "${ACTION:-}" ] || { echo "BOX, SERVICE and ACTION required"; exit 2; }
[[ "$BOX" =~ ^[a-z0-9][a-z0-9-]*$ ]] && [[ "$SERVICE" =~ ^[a-z0-9][a-z0-9-]*$ ]] && [[ "$ACTION" =~ ^(enable|disable)$ ]] || { echo "BOX must be a box id or alias, SERVICE a catalog id, ACTION enable or disable" >&2; exit 2; }
if [ "${ANYWAY:-no}" = yes ]; then
  exec sudo -n /usr/local/sbin/fleet apps "$BOX" "$ACTION" "$SERVICE" --anyway
fi
exec sudo -n /usr/local/sbin/fleet apps "$BOX" "$ACTION" "$SERVICE"
