#!/bin/bash
# Install (or update) the fleet command on this hub from the repository: the entry point as a
# copy at /usr/local/sbin/fleet and the package as a copy under /usr/local/lib/fleet_tool, so the
# running hub never depends on which branch the repository is on. Re-run after a pull that
# touches scripts/fleet or scripts/fleet_tool. Same for fleet-kuma-seed.
#   bash scripts/fleet-install/install-fleet.sh
set -euo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
install -m 0755 "$here/fleet" /usr/local/sbin/fleet
install -d -m 0755 /usr/local/lib/fleet_tool
rsync -a --delete --exclude __pycache__ "$here/fleet_tool/" /usr/local/lib/fleet_tool/
[ -f "$here/fleet-kuma-seed" ] && install -m 0755 "$here/fleet-kuma-seed" /usr/local/sbin/fleet-kuma-seed
/usr/local/sbin/fleet --help >/dev/null && echo "fleet installed: $(/usr/local/sbin/fleet --help | head -1 | cut -c1-60)"
# The task console's templates follow the tool: the box lists in their forms are built from the
# inventory, so the seed runs after every install on a hub that has a task console (not on a quiet
# hub, whose console is off: fleet hub).
if [ ! -e /etc/iiab/fleet-quiet ] && [ -e /etc/semaphore/config.json ] && grep -q '^SEMAPHORE_URL=' /etc/iiab/fleet.conf 2>/dev/null; then
  python3 "$here/fleet-install/semaphore-seed.py" || { echo "fleet: the task console was not re-seeded (above); run scripts/fleet-install/semaphore-seed.py by hand" >&2; exit 1; }
fi
