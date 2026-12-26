#!/bin/bash
# Installs upstream's minimal unittest set plus Calibre-Web, then uploads a PDF, a picture and a video through
# Calibre-Web's form and checks their covers, on the fresh install and again after ./runrole --reinstall.
# $1: change (a PDF's first page is its cover) or upstream (master).
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
want=first-page
[ "$1" = upstream ] && [ -e /etc/apparmor.d/gs ] && want=default
sudo sed -i -E 's/^calibreweb_install: .*/calibreweb_install: True/; s/^calibreweb_enabled: .*/calibreweb_enabled: True/' /etc/iiab/local_vars.yml
[ -n "${IIAB_EXTRA_VARS:-}" ] && echo "$IIAB_EXTRA_VARS" | sudo tee -a /etc/iiab/local_vars.yml
grep -E '^calibreweb_(install|enabled):' /etc/iiab/local_vars.yml
sudo sh -c 'ls -l /etc/apparmor.d/gs /etc/apparmor.d/local/gs' 2>&1
bash "$smoke/install.sh" || { echo "FAIL: the install"; exit 1; }
echo "--- the role's tasks on Ghostscript, fresh install:"
grep -A1 -E "TASK \[calibre-web : .*(AppArmor|Ghostscript|apparmor)" "$GITHUB_WORKSPACE/install.out"
bad=0
echo "=== FRESH INSTALL"; sudo bash "$smoke/covers.sh" $want || bad=1
(cd /opt/iiab/iiab && sudo ./runrole --reinstall calibre-web > "$GITHUB_WORKSPACE/reinstall.out" 2>&1); echo "runrole --reinstall calibre-web: exit $?"
grep -E '^(localhost|127\.0\.0\.1) +: ok=' "$GITHUB_WORKSPACE/reinstall.out" | tail -1
grep -A1 -E "TASK \[calibre-web : .*(AppArmor|Ghostscript|apparmor)" "$GITHUB_WORKSPACE/reinstall.out"
echo "=== AFTER ./runrole --reinstall calibre-web"; sudo bash "$smoke/covers.sh" $want || bad=1
echo "--- /etc/apparmor.d/local/gs:"; sudo cat /etc/apparmor.d/local/gs 2>&1
[ $bad = 0 ] && echo "PASS: $1, PDF covers: $want" || { echo "FAIL: $1"; exit 1; }
