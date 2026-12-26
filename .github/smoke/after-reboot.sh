# after-reboot.sh: part 2, after the reboot at the end of existing.sh
# -T: the cache does not notice a rule file that was deleted
cd /root; eval "$(sed -n '/^c() /p; /^want() /p; /^reinstall() /,/^    grep/p' existing.sh)"; I=/opt/iiab/iiab; n=6; bad=0
echo "=== 7. after a reboot ($(uptime -p))"; aa-status 2> /dev/null | grep -E '^[0-9]+ profiles are in enforce'; c first-page pdfs/GeoTopo.pdf
echo "=== 8. /library/downloads moved to another disk's folder, with a link in its place"
systemctl stop calibre-web; mkdir -p "/srv/big disk"; mv /library/downloads "/srv/big disk/downloads"; ln -s "/srv/big disk/downloads" /library/downloads; reinstall 3; cat /etc/apparmor.d/local/gs; c first-page
systemctl stop calibre-web; rm /library/downloads; mv "/srv/big disk/downloads" /library/downloads
echo "=== 8b. /library/downloads on a FAT disk whose files all belong to user 1000"
rm -rf "/srv/big disk"; mv /library/downloads /library/downloads.kept; mkdir /library/downloads; truncate -s 300M /srv/fat.img; mkfs.vfat /srv/fat.img > /dev/null
mount -o loop,uid=1000,gid=1000,umask=000 /srv/fat.img /library/downloads && findmnt -no FSTYPE,OPTIONS /library/downloads | cut -c1-90; reinstall 4; ls -ld /library/downloads/calibre-web; c first-page
systemctl stop calibre-web; umount /library/downloads; rmdir /library/downloads; mv /library/downloads.kept /library/downloads; rm /srv/fat.img
echo "=== 8c. a mistyped rule of the admin's (no comma) in local/gs"
printf '/srv/scans/** r\n' > /etc/apparmor.d/local/gs; reinstall 5; grep -A6 'Reload AppArmor' receipts/reinstall-5.out | grep -iE "error|syntax|ignoring" | cut -c1-200
sleep 5; want "Calibre-Web runs" "systemctl is-active calibre-web && curl -sf -o /dev/null http://127.0.0.1/books/login"; want "it is recorded as installed" "grep -q '^calibreweb_installed: True' /etc/iiab/iiab_state.yml"
sed -i 's|^/srv/scans/\*\* r$|/srv/scans/** r,|' /etc/apparmor.d/local/gs; reinstall 6; cat /etc/apparmor.d/local/gs; c first-page
echo "=== 9. Calibre-Web taken away with its rule, then installed again from nothing with ./runrole calibre-web"
rm -rf /usr/local/calibre-web-py3 /library/calibre-web /library/downloads/calibre-web /etc/systemd/system/calibre-web.service /etc/apparmor.d/local/gs; sed -i '/^calibreweb_installed/d' /etc/iiab/iiab_state.yml; systemctl daemon-reload; apparmor_parser -r -T -W /etc/apparmor.d/gs
(cd $I && ./runrole calibre-web > receipts-new.out 2>&1; echo "./runrole calibre-web: exit $?, $(grep -E '^(localhost|127\.0\.0\.1) +: ok=' receipts-new.out | tail -1)"; mv receipts-new.out /root/receipts/new.out)
c first-page; cat /etc/apparmor.d/local/gs
echo "=== 10. an install without the rule again, brought up to date with iiab-update (no -f)"
rm /etc/apparmor.d/local/gs; apparmor_parser -r -T -W /etc/apparmor.d/gs; c default
iiab-update > receipts/iiab-update.out 2>&1; echo "iiab-update: exit $?"; want "the checkout still holds the change" "grep -q calibreweb_gs_profile $I/roles/calibre-web/tasks/install.yml"; cat /etc/apparmor.d/local/gs; c first-page
journalctl -u calibre-web --no-pager -b 2> /dev/null | grep -a -iE "traceback|cannot extract" | tail -3
echo "part 2: $bad wrong"; echo "part 2 done"
