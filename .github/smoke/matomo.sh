#!/bin/bash
# Installs upstream's minimal unittest set plus Matomo, then runs
# './runrole matomo' with matomo_enabled False, then True again. Passes when
# the two log import jobs exist while Matomo is enabled and are gone while it
# is disabled.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
lv=/etc/iiab/local_vars.yml

jobs() {
  for f in matomo_daily matomo_reboot; do
    if sudo grep -qs import_logs.py /etc/cron.d/$f; then echo -n "$f=present "; else echo -n "$f=absent "; fi
  done
}
http() { curl -s -o /dev/null -w '%{http_code}' http://localhost/matomo/; }
runrole() {
  sudo sed -i -E "s/^matomo_enabled: .*/matomo_enabled: $1/" $lv
  out=$GITHUB_WORKSPACE/runrole-$1.out
  (cd /opt/iiab/iiab && sudo ./runrole matomo > "$out" 2>&1)
  recap=$(grep -E '^(localhost|127\.0\.0\.1) +: ok=' "$out" | tail -1)
  echo "runrole matomo, matomo_enabled: $1: ${recap:-no recap}"
  [[ $recap =~ failed=0 ]] || { tail -30 "$out"; return 1; }
}

sudo sed -i -E 's/^matomo_install: .*/matomo_install: True/; s/^matomo_enabled: .*/matomo_enabled: True/' $lv
grep -E '^matomo_(install|enabled):' $lv
bash "$smoke/install.sh" || { echo "FAIL: install"; exit 1; }
on=$(jobs); echo "Installed, enabled: $on/matomo/ $(http)"

runrole False || exit 1
off=$(jobs); echo "Disabled: $off/matomo/ $(http)"

runrole True || exit 1
again=$(jobs); echo "Enabled again: $again/matomo/ $(http)"

want_on="matomo_daily=present matomo_reboot=present "
want_off="matomo_daily=absent matomo_reboot=absent "
if [ "$on" = "$want_on" ] && [ "$off" = "$want_off" ] && [ "$again" = "$want_on" ]; then
  echo "PASS: the import jobs follow matomo_enabled"
else
  echo "FAIL: the import jobs do not follow matomo_enabled"; exit 1
fi
