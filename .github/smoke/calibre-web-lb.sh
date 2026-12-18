#!/bin/bash
# Installs upstream's minimal unittest set plus Calibre-Web, then starts a
# "Download to IIAB" of a 15-second archive.org film through Calibre-Web's own
# /media route. With the change (this branch's role, and Calibre-Web from the
# fork branch named in $2), Calibre-Web runs scripts/lb-wrapper from its
# checkout with lb from its .venv, yt-dlp-updater moves that yt-dlp to a
# nightly release, and the role leaves no copy in /usr/local/bin. On upstream
# (master of both), the download runs the copy in /usr/local/bin with pipx's lb.
# On GitHub runners pipx installs into the image's own PIPX_HOME, which the
# role's /usr/local/bin/lb link does not reach, so only "change" runs there.
# $1: change or upstream. $2: the Calibre-Web branch of deldesir/calibre-web.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
lv=/etc/iiab/local_vars.yml
url=https://archive.org/details/1953_Movie_Trailers_Coming_Attractions_00_12_40_00_3mb
sudo sed -i -E 's/^calibreweb_install: .*/calibreweb_install: True/; s/^calibreweb_enabled: .*/calibreweb_enabled: True/' $lv
if [ "$1" = change ]; then
  printf 'calibreweb_repo_url: https://github.com/deldesir/calibre-web\ncalibreweb_version: %s\n' "$2" | sudo tee -a $lv
fi
grep -E '^calibreweb_' $lv
bash "$smoke/install.sh" || { echo "FAIL: install"; exit 1; }
sudo bash "$smoke/calibre-web-state.sh"
out=$GITHUB_WORKSPACE/download.out
sudo /usr/local/calibre-web-py3/.venv/bin/python3 "$smoke/calibre-web-download.py" "$url" 10 | tee "$out"
echo "--- after the download:"
sudo bash "$smoke/calibre-web-state.sh" | tee "$GITHUB_WORKSPACE/state.out"
grep -q 'Download: Successfully downloaded' "$out" && echo "downloaded: yes" || echo "downloaded: no"
if [ "$1" = change ]; then
  grep -q 'Download: Successfully downloaded' "$out" \
    && grep -q '^process: /bin/bash /usr/local/calibre-web-py3/scripts/lb-wrapper dl' "$out" \
    && grep -q '^process: /usr/local/calibre-web-py3/.venv/bin/python3 /usr/local/calibre-web-py3/.venv/bin/lb download' "$out" \
    && grep -q '^/usr/local/bin/lb-wrapper: absent' "$GITHUB_WORKSPACE/state.out" \
    && grep -q '^calibre-web .venv: .*yt-dlp .*dev' "$GITHUB_WORKSPACE/state.out" \
    && grep -q '^git status (untracked too): $' "$GITHUB_WORKSPACE/state.out" \
    && echo "PASS: Calibre-Web downloads with its own lb-wrapper, lb and updated yt-dlp"
else
  grep -q '^process: /bin/bash /usr/local/bin/lb-wrapper dl' "$out" \
    && grep -q '^process: /root/.local/share/pipx/venvs/library/bin/python /usr/local/bin/lb download' "$out" \
    && echo "PASS: without the change Calibre-Web runs the copy in /usr/local/bin with pipx's lb"
fi
