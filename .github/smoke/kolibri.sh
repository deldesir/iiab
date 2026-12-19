#!/bin/bash
# Installs upstream's minimal unittest set plus Kolibri, from the role's apt
# repository ($1 ppa) or from a release's .deb ($1 a version such as 0.19.3).
# Passes when the install completes with nothing rescued and Kolibri answers
# at /kolibri/ a minute later. The unit has RemainAfterExit, so "active"
# alone proves little, and skip_role_on_error rescues a failed start.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
lv=/etc/iiab/local_vars.yml
out=$GITHUB_WORKSPACE/install.out
sudo sed -i -E 's/^kolibri_install: .*/kolibri_install: True/; s/^kolibri_enabled: .*/kolibri_enabled: True/' $lv
if [ "$1" != ppa ]; then
  echo "kolibri_deb_url: https://github.com/learningequality/kolibri/releases/download/v$1/kolibri_$1-0ubuntu1_all.deb" | sudo tee -a $lv > /dev/null
fi
grep -E '^(kolibri_(install|enabled|deb_url)|skip_role_on_error):' $lv
grep -E '^PRETTY_NAME=' /etc/os-release
/usr/bin/python3 --version

bash "$smoke/install.sh"; rc=$?
recap=$(grep -E '^(localhost|127\.0\.0\.1) +: ok=' "$out" | tail -1)
echo "--- package: $(dpkg-query -W -f='${Package} ${Version}' kolibri 2>&1)"
echo "--- the role's start task:"
grep -A3 -E "TASK \[kolibri : (Enable & Start 'kolibri' systemd|SEE ERROR ABOVE)" "$out"

sleep 60
echo "--- a minute later, kolibri.service: $(systemctl is-active kolibri)"
sudo journalctl -u kolibri --no-pager | tail -40
echo "--- kolibri.txt:"
sudo grep -hE 'Starting Kolibri|running on|Error' /library/kolibri/logs/kolibri.txt 2> /dev/null | tail -5
port=$(curl -s -o /dev/null -w '%{http_code}' -L http://127.0.0.1:8009/kolibri/)
web=$(curl -s -o /dev/null -w '%{http_code}' -L http://localhost/kolibri/)
echo "HTTP :8009/kolibri/ $port, HTTP /kolibri/ $web"

if [ $rc -eq 0 ] && [[ $recap =~ rescued=0 ]] && [ "$web" = 200 ]; then
  echo "PASS: Kolibri $1 installs, starts and answers at /kolibri/"
else
  echo "FAIL: Kolibri $1 (install rc=$rc, ${recap:-no recap}, /kolibri/ $web)"; exit 1
fi
