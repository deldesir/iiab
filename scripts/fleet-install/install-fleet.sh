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
# The program behind the page's buttons, once the hub's role has put it here (fleet_hub_buttons).
[ ! -e /usr/local/sbin/fleet-button ] || install -m 0755 "$here/fleet-button" /usr/local/sbin/fleet-button
# What the hub hands to the backup job, whose key may run this and nothing else here (fleet keys trust --backup).
install -m 0755 "$here/fleet-backup-give" /usr/local/sbin/fleet-backup-give
/usr/local/sbin/fleet --help >/dev/null && echo "fleet installed: $(/usr/local/sbin/fleet --help | head -1 | cut -c1-60)"
# A hub installed before it joined the VPN holds the address it had then. Once it has joined, the boxes and the
# browsers reach it on the VPN's; an address that is not this machine's own is somebody's choice and stays.
ADDR=$(tailscale ip -4 2>/dev/null | head -1 || true)
# The task console answers there once it has its door (semaphore-install.sh).
KEYS=FLEET_PUBLIC_URL; [ ! -e /etc/nginx/sites-enabled/semaphore-tailnet.conf ] || KEYS+="|SEMAPHORE_URL"
if [ -n "$ADDR" ] && [ -f /etc/iiab/fleet.conf ]; then
  for old in 127.0.0.1 $(hostname -I); do
    [ "$old" = "$ADDR" ] || sed -i -E "s#^($KEYS)=http://${old//./\\.}:#\1=http://$ADDR:#" /etc/iiab/fleet.conf
  done
fi
# The task console's templates follow the tool: the box lists in their forms are built from the
# inventory, so the seed runs after every install on a hub whose task console runs (a quiet hub's is
# off: fleet hub).
if [ ! -e /etc/iiab/fleet-quiet ] && systemctl is-active -q semaphore && grep -q '^SEMAPHORE_URL=' /etc/iiab/fleet.conf 2>/dev/null; then
  for _ in $(seq 1 20); do curl -s -o /dev/null -m 3 http://127.0.0.1:3002/api/ping && break; sleep 1; done     # it may have started a moment ago
  python3 "$here/fleet-install/semaphore-seed.py" || { echo "fleet: the task console was not re-seeded (above); run scripts/fleet-install/semaphore-seed.py by hand" >&2; exit 1; }
elif [ -e /etc/semaphore/config.json ]; then
  echo "fleet: the task console is off, so its forms were left as they are"
fi
