#!/bin/bash
# Installs IIAB with the network role on a machine with no Wi-Fi (a runner),
# with wifi_up_down: False. iiab-clone-wifi.service is installed only when
# can_be_ap, so here it never exists. With the change the network role
# completes; on the commit before it, "Disable ap0 related services" fails
# on the missing unit. $1: change or upstream.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
log=$GITHUB_WORKSPACE/install.out
sudo sed -i -E 's/^network_install: .*/network_install: True/; s/^network_enabled: .*/network_enabled: True/; s/^wifi_up_down: .*/wifi_up_down: False/' /etc/iiab/local_vars.yml
grep -E '^(network_install|network_enabled|wifi_up_down):' /etc/iiab/local_vars.yml
bash "$smoke/install.sh"; rc=$?
echo "--- detected by the network role:"
sudo grep -E '^(os_ver|ansible_version|discovered_wireless_iface|can_be_ap|wifi_up_down|hostapd_enabled) =' /etc/iiab/iiab.ini
echo "--- the task:"
grep -A2 'TASK \[network : Disable ap0 related services\]' "$log"
systemctl show -p LoadState iiab-clone-wifi.service
if [ "$1" = change ]; then
  [ $rc -eq 0 ] && grep -A3 'TASK \[network : Disable ap0 related services\]' "$log" | grep -q skipping \
    && echo "PASS: the network role completes and skips the missing unit"
else
  [ $rc -ne 0 ] && grep -q 'Could not find the requested service iiab-clone-wifi.service' "$log" \
    && echo "PASS: without the change the network role fails on the missing unit"
fi
