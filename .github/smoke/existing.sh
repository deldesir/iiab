# existing.sh: an install of iiab/iiab master, brought to the change the documented ways.
# Part 1, up to the reboot. Every "=== " line opens a case, every case ends in "covers: ..." and "case N: ok|WRONG".
cd /root; C=/usr/local/calibre-web-py3; I=/opt/iiab/iiab; n=0; bad=0
BRANCH=ghostscript-pdf-covers; SHA=$(git ls-remote https://github.com/deldesir/iiab refs/heads/$BRANCH | cut -f1); echo "the change: $BRANCH $SHA"
G="git -C $I -c user.name=test -c user.email=test@localhost"
R=https://raw.githubusercontent.com/py-pdf
mkdir -p pdfs; for u in pypdf/main/resources/{crazyones,git,metadata,bytes,Seige_of_Vicksburg_Sample_OCR}.pdf pypdf/main/resources/encryption/r6-empty-password.pdf sample-files/main/009-pdflatex-geotopo/GeoTopo.pdf; do
    f=pdfs/$(basename $u); [ -s $f ] || curl -sfL --retry 4 --max-time 120 -o $f $R/$u || echo "NOT FETCHED $u"; done; ls -l pdfs | awk 'NR>1{print $5, $9}'
c() { n=$((n+1)); bash /root/covers.sh "$@" > case.out 2>&1; rc=$?; cat case.out; if [ $rc = 0 ]; then echo "case $n: ok"; else echo "case $n: WRONG"; bad=$((bad+1)); fi; echo; }
want() { if eval "$2" > /dev/null 2>&1; then echo "check: $1: yes"; else echo "check: $1: NO"; bad=$((bad+1)); fi; }
reinstall() { (cd $I && ./runrole --reinstall calibre-web > /root/receipts/reinstall-$1.out 2>&1); echo "./runrole --reinstall calibre-web: exit $?, $(grep -E '^(localhost|127\.0\.0\.1) +: ok=' /root/receipts/reinstall-$1.out | tail -1)"
    grep -A1 -E "TASK \[calibre-web : .*(AppArmor|Ghostscript|apparmor)" /root/receipts/reinstall-$1.out | grep -vE '^--|^$' | cut -c1-150; }
git -C $I log -1 --format='iiab: %h %s'; git -C $C log -1 --format='calibre-web: %h %s'; uname -r; cp /etc/systemd/system/calibre-web.service unit.before
echo "=== 1. stock IIAB, as installed"; c default
echo "=== 2. the other way, MAGICK_TEMPORARY_PATH=/tmp in the service and no AppArmor rule"
mkdir -p /etc/systemd/system/calibre-web.service.d; printf '[Service]\nEnvironment=MAGICK_TEMPORARY_PATH=/tmp\n' > /etc/systemd/system/calibre-web.service.d/try.conf
systemctl daemon-reload; systemctl restart calibre-web; systemctl show calibre-web -p Environment; c default
rm -r /etc/systemd/system/calibre-web.service.d; systemctl daemon-reload; systemctl restart calibre-web; systemctl show calibre-web -p Environment
echo "=== 3. the branch pulled into $I, then iiab-update -f alone"
for try in 1 2 3; do $G pull --no-rebase --no-edit https://github.com/deldesir/iiab $BRANCH 2>&1 | tail -3; $G merge-base --is-ancestor $SHA HEAD && break; sleep 15; done
want "the checkout holds the change" "$G merge-base --is-ancestor $SHA HEAD"
git config --global user.name test; git config --global user.email test@localhost
iiab-update -f > receipts/iiab-update-f.out 2>&1; echo "iiab-update -f: exit $?"; want "the checkout still holds the change" "$G merge-base --is-ancestor $SHA HEAD"
want "no rule yet" "[ ! -e /etc/apparmor.d/local/gs ]"; c default
echo "=== 4. ./runrole --reinstall calibre-web, with a rule of the admin's in local/gs already"
printf '# my own folder\n/srv/scans/** r,\n' > /etc/apparmor.d/local/gs
reinstall 1; cat /etc/apparmor.d/local/gs; ls -l /etc/apparmor.d/local/gs; c first-page pdfs/*.pdf
want "the unit file is the same as before" "cmp unit.before /etc/systemd/system/calibre-web.service"
want "the admin's rule is still there" "grep -qx '/srv/scans/\*\* r,' /etc/apparmor.d/local/gs"
echo "=== 5. only that folder: Ghostscript started by hand"
mkdir -p /library/downloads/other /library/downloads/calibre-web/t; cp pdfs/crazyones.pdf /library/downloads/other/a.pdf; cp pdfs/crazyones.pdf /library/downloads/calibre-web/t/a.pdf; cp pdfs/crazyones.pdf /library/downloads/calibre-web/t/www.pdf; chown www-data /library/downloads/calibre-web/t/www.pdf
g() { gs -q -dSAFER -dBATCH -dNOPAUSE -sDEVICE=png16m -r20 -dLastPage=1 -sOutputFile=$2 -f $1 < /dev/null; }
want "reads and writes the folder" "g /library/downloads/calibre-web/t/a.pdf /library/downloads/calibre-web/t/a.png && [ -s /library/downloads/calibre-web/t/a.png ]"
want "still refused in /library/downloads/other" "g /library/downloads/other/a.pdf /tmp/other.png; [ ! -e /tmp/other.png ]"
want "reads a file of another user there" "g /library/downloads/calibre-web/t/www.pdf /library/downloads/calibre-web/t/www.png"
want "still refused in /library/calibre-web" "g /library/downloads/calibre-web/t/a.pdf /library/calibre-web/a.png; [ ! -e /library/calibre-web/a.png ]"
rm -r /library/downloads/other /library/downloads/calibre-web/t; rm -f /tmp/other.png /library/calibre-web/a.png
echo "=== 6. the same reinstall a second time"
sha256sum /etc/apparmor.d/local/gs > gs.sum; reinstall 2; want "the rule file is unchanged" "sha256sum -c gs.sum"; c first-page
echo "part 1: $bad wrong"; echo "part 1 done"
