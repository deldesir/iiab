#!/bin/bash
# Installs upstream's minimal unittest set plus AzuraCast, on master (upstream)
# or on master with iiab/iiab#4619 (change). Passes when the install completes
# and the azuracast container runs the stable image.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
log=$GITHUB_WORKSPACE/install.out
sudo sed -i -E 's/^azuracast_install: .*/azuracast_install: True/; s/^azuracast_enabled: .*/azuracast_enabled: True/' /etc/iiab/local_vars.yml
grep -E '^azuracast_(install|enabled):' /etc/iiab/local_vars.yml
bash "$smoke/install.sh"; rc=$?
echo "--- the role's tasks:"
grep -A2 -E 'TASK \[azuracast : AzuraCast - (Download|Run the installer)' "$log"
echo "--- release channel in the files the role writes:"
sudo grep -H 'AZURACAST_VERSION' /opt/azuracast/.env /opt/azuracast/azuracast.env
echo "--- containers:"
sudo docker ps --format '{{.Names}} {{.Image}} {{.Status}}'
img=$(sudo docker inspect azuracast --format '{{.Config.Image}}' 2> /dev/null)
echo "HTTP on :12080: $(curl -s -o /dev/null -w '%{http_code}' http://localhost:12080/)"
[ $rc -eq 0 ] && [[ $img == *:stable ]] && echo "PASS: install completes, azuracast runs $img"
