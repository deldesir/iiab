#!/bin/bash
# Installs upstream's minimal unittest set plus Transmission, then checks that
# transmission-daemon is active, answers on port 9091, and can read and write
# its download dir: a torrent made from a file there must verify to 100%, then
# move to a subfolder. $1: change or upstream (only printed). $2: current
# (default) or release: on Ubuntu 24.04, first downgrade apparmor to the
# 24.04 release build, as on an image that was never upgraded.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
lv=/etc/iiab/local_vars.yml
out=$GITHUB_WORKSPACE/install.out
dir=/library/transmission
auth=Admin:changeme
sudo sed -i -E 's/^transmission_install: .*/transmission_install: True/; s/^transmission_enabled: .*/transmission_enabled: True/' $lv
echo "Code: $1, apparmor: ${2:-current}"
grep -E '^(transmission_(install|enabled)|skip_role_on_error):' $lv
grep -E '^PRETTY_NAME=' /etc/os-release
if [ "${2:-current}" = release ]; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q --allow-downgrades apparmor=4.0.0-beta3-0ubuntu3 > /dev/null
fi
echo "apparmor before install: $(dpkg-query -W -f='${Version}' apparmor 2>&1)"

bash "$smoke/install.sh"; rc=$?
recap=$(grep -E '^(localhost|127\.0\.0\.1) +: ok=' "$out" | tail -1)
echo "--- packages:"
dpkg-query -W transmission-daemon apparmor 2>&1
echo "--- the role's inclusion, AppArmor and start tasks:"
grep -A2 -E "TASK \[(TRANSMISSION|transmission : (Install /etc/apparmor|Reload AppArmor|Enable & \(Re\)Start|SEE ERROR ABOVE))" "$out"
echo "--- /etc/apparmor.d/local/transmission-daemon:"
sudo cat /etc/apparmor.d/local/transmission-daemon 2>&1
sudo aa-status 2>/dev/null | grep -E 'profiles are in (enforce|complain) mode|^ +transmission-daemon$' | head -4

sleep 20
active=$(systemctl is-active transmission-daemon)
echo "--- 20 s later, transmission-daemon: $active"
sudo journalctl -u transmission-daemon --no-pager | tail -12
http=$(curl -s -o /dev/null -w '%{http_code}' -u $auth http://127.0.0.1:9091/transmission/web/)
echo "HTTP :9091/transmission/web/ (logged in) $http"

seeded=no moved=no
if [ "$active" = active ]; then
  sudo -u debian-transmission dd if=/dev/urandom of=$dir/smoke.bin bs=1M count=4 status=none
  transmission-create -o /tmp/smoke.torrent $dir/smoke.bin > /dev/null
  transmission-remote -n $auth -a /tmp/smoke.torrent -w $dir
  sleep 15
  info=$(transmission-remote -n $auth -t all -i)
  echo "$info" | grep -E '^ +(Name|State|Percent Done|Error):'
  echo "$info" | grep -q 'Percent Done: 100%' && seeded=yes
  transmission-remote -n $auth -t all --move $dir/moved/
  sleep 10
  transmission-remote -n $auth -t all -i | grep -E '^ +(Location|Error):'
  sudo test -f $dir/moved/smoke.bin && moved=yes
  sudo ls -l $dir $dir/moved 2>&1
fi
echo "--- AppArmor denials for transmission-daemon:"
sudo journalctl -k --no-pager | grep 'apparmor="DENIED"' | grep 'profile="transmission-daemon"' \
  | grep -oE 'operation="[^"]*"|name="[^"]*"|denied_mask="[^"]*"' | paste -d' ' - - - | sort | uniq -c

if [ $rc -eq 0 ] && [[ $recap =~ rescued=0 ]] && [ "$active" = active ] && [ "$http" = 200 ] && [ $seeded = yes ] && [ $moved = yes ]; then
  echo "PASS: Transmission ($1) starts, answers on 9091, reads and writes $dir"
else
  echo "FAIL: Transmission ($1): install rc=$rc, ${recap:-no recap}, service $active, HTTP $http, verified $seeded, moved $moved"; exit 1
fi
