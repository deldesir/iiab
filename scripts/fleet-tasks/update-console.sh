#!/bin/bash
# Semaphore task wrapper: the fleet site's app brought to main, the cache cleared, the site restarted.
#   MIGRATE  yes = run the site's migrations too
set -uo pipefail
if [ "${MIGRATE:-no}" = yes ]; then exec sudo -n /usr/local/sbin/fleet console update --migrate; fi
exec sudo -n /usr/local/sbin/fleet console update
