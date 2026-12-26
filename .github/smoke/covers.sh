#!/bin/bash
# covers.sh EXPECT [FILE.pdf...]: pdf-covers.py on the installed Calibre-Web, then what AppArmor refused Ghostscript meanwhile
for _ in $(seq 40); do curl -s -o /dev/null -f http://127.0.0.1/books/login && break; sleep 1; done
from=$(date '+%F %T')
echo "--- $from, $(sed -n 's/^PRETTY_NAME=//p' /etc/os-release), covers wanted for PDFs: $1"
echo "Ghostscript $(gs --version < /dev/null), $(dpkg-query -W -f='${Package} ${Version}, ' imagemagick apparmor 2> /dev/null)profile: $(ls /etc/apparmor.d/gs 2> /dev/null || echo none)"
echo "rule: $(grep -s -c . /etc/apparmor.d/local/gs || echo none) $(grep -s -A1 'BEGIN IIAB' /etc/apparmor.d/local/gs | tail -1)"
# FFmpeg 9 dropped -vsync, which Calibre-Web still gives it for the cover of an uploaded video
ffmpeg -hide_banner -h full < /dev/null 2> /dev/null | grep -q -- '^-vsync' || export FILM=none
echo "$(ffmpeg -version < /dev/null | head -1 | cut -c1-30), video cover wanted: ${FILM:-yellow}"
/usr/local/calibre-web-py3/.venv/bin/python3 -W ignore "$(dirname "$0")/pdf-covers.py" "$@"; rc=$?
echo "refusals: $(journalctl -k --no-pager --since "$from" 2> /dev/null | grep -a 'apparmor="DENIED"' | grep -c 'profile="gs"')"
journalctl -k --no-pager --since "$from" 2> /dev/null | grep -a 'apparmor="DENIED"' | grep 'profile="gs"' | grep -oE 'operation="[^"]*"|name="[^"]*"|requested_mask="[^"]*"' | paste -d' ' - - - | sed -E 's/magick-[^"]*/magick-X/; s/[0-9a-f]{32}/UPLOAD/' | sort | uniq -c
exit $rc
