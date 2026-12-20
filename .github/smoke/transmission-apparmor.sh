#!/bin/bash
# Installs upstream's minimal unittest set plus Transmission, then checks the
# AppArmor rules for its download dir:
#   seeded_own   a file the daemon's user made verifies to 100%, then moves to a subfolder
#   seeded_root  a file copied in by root (0644) verifies to 100%
#   kept_rule    a folder the admin allowed, as the README says, still works after
#                ./runrole --reinstall transmission
# $1: change or upstream. $2: plain, or symlink (the download dir is a symlink to
# /srv/ext/transmission, made before the install).
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
lv=/etc/iiab/local_vars.yml
out=$GITHUB_WORKSPACE/install.out
dir=/library/transmission
auth=Admin:changeme
code=$1 layout=$2
sudo sed -i -E 's/^transmission_install: .*/transmission_install: True/; s/^transmission_enabled: .*/transmission_enabled: True/' $lv
echo "Code: $code, layout: $layout"
grep -E '^PRETTY_NAME=' /etc/os-release
if [ "$layout" = symlink ]; then
  sudo mkdir -p /srv/ext/transmission /library
  sudo ln -s /srv/ext/transmission $dir
  ls -ld $dir /srv/ext/transmission
fi

bash "$smoke/install.sh"; rc=$?
recap=$(grep -E '^(localhost|127\.0\.0\.1) +: ok=' "$out" | tail -1)
dpkg-query -W transmission-daemon apparmor 2>&1
echo "--- /etc/apparmor.d/local/transmission-daemon:"
sudo cat /etc/apparmor.d/local/transmission-daemon 2>&1
sudo aa-status 2>/dev/null | grep -E 'profiles are in enforce mode|^ +transmission-daemon$' | head -3
sleep 20
active=$(systemctl is-active transmission-daemon)
echo "transmission-daemon: $active ($(ps -eo label,comm | grep '[t]ransmission-da' | head -1))"

pct() { transmission-remote -n $auth -t all -i | awk -v n="$1" '/^ +Name:/{c=$2} /^ +Percent Done:/{if(c==n)print $3}'; }
seeded_own=no seeded_root=no moved=no kept_rule=no backup=n/a rerc=n/a
if [ "$active" = active ]; then
  sudo -u debian-transmission dd if=/dev/urandom of=$dir/own.bin bs=1M count=4 status=none
  sudo dd if=/dev/urandom of=$dir/root.bin bs=1M count=4 status=none
  sudo chmod 644 $dir/root.bin
  sudo ls -l $dir
  for f in own root; do
    transmission-create -o /tmp/$f.torrent $dir/$f.bin > /dev/null
    transmission-remote -n $auth -a /tmp/$f.torrent -w $dir > /dev/null
  done
  sleep 15
  echo "own.bin $(pct own.bin), root.bin $(pct root.bin)"
  [ "$(pct own.bin)" = 100% ] && seeded_own=yes
  [ "$(pct root.bin)" = 100% ] && seeded_root=yes
  own_id=$(transmission-remote -n $auth -l | awk '/own\.bin$/{print $1+0}')
  transmission-remote -n $auth -t "$own_id" --move $dir/moved/ > /dev/null
  sleep 10
  sudo test -f $dir/moved/own.bin && moved=yes

  # The admin allows /srv/extra where the README says
  sudo install -d -o debian-transmission -g debian-transmission /srv/extra
  if [ "$code" = change ]; then admin=/etc/apparmor.d/local/transmission; else admin=/etc/apparmor.d/local/transmission-daemon; fi
  printf '"/srv/extra/" r,\n"/srv/extra/**" rw,\n' | sudo tee -a $admin > /dev/null
  # and an older hand workaround sits in the role's own file
  echo '# hand workaround kept from before' | sudo tee -a /etc/apparmor.d/local/transmission-daemon > /dev/null
  sudo apparmor_parser -r /etc/apparmor.d/transmission
  echo "--- reinstall"
  (cd /opt/iiab/iiab && sudo ./runrole --reinstall transmission > $GITHUB_WORKSPACE/reinstall.out 2>&1); rerc=$?
  grep -E '^(localhost|127\.0\.0\.1) +: ok=' $GITHUB_WORKSPACE/reinstall.out | tail -1
  echo "--- after reinstall, $admin:"
  sudo cat $admin
  backup=$(sudo sh -c 'grep -l "hand workaround" /etc/apparmor.d/local/transmission-daemon.*~ 2>/dev/null' | head -1)
  echo "backup of the role's file: ${backup:-none}"
  sleep 15
  own_id=$(transmission-remote -n $auth -l | awk '/own\.bin$/{print $1+0}')
  transmission-remote -n $auth -t "$own_id" --move /srv/extra/ > /dev/null
  sleep 10
  sudo test -f /srv/extra/own.bin && kept_rule=yes
  sudo ls -l /srv/extra
fi
echo "--- AppArmor denials for transmission-daemon:"
sudo journalctl -k --no-pager | grep 'apparmor="DENIED"' | grep 'profile="transmission-daemon"' \
  | grep -oE 'operation="[^"]*"|name="[^"]*"|denied_mask="[^"]*"' | paste -d' ' - - - | sort | uniq -c

echo "RESULT $code $layout: install rc=$rc ${recap:-no recap} | service $active | seeded_own=$seeded_own moved=$moved seeded_root=$seeded_root | reinstall rc=$rerc kept_rule=$kept_rule backup=${backup:-none}"
[ $rc -eq 0 ] && [ "$active" = active ] && [ $seeded_own = yes ] && [ $moved = yes ] && [ $seeded_root = yes ] && [ $kept_rule = yes ]
