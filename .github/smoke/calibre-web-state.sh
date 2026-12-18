#!/bin/bash
# What lb-wrapper, lb and yt-dlp a download would use, and their versions.
cd /usr/local/calibre-web-py3
echo "calibre-web checkout: $(git log -1 --format='%h %s') on $(git branch --show-current)"
echo "git status (untracked too): $(git status --porcelain | tr '\n' ' ')"
for f in lb yt-dlp lb-wrapper yt-dlp-updater; do
    printf '/usr/local/bin/%s: ' "$f"; if [ -e "/usr/local/bin/$f" ]; then readlink -f "/usr/local/bin/$f"; else echo absent; fi
done
[ -f /usr/local/bin/lb-wrapper ] && echo "  copy uses: $(grep -oE "lb (tubeadd|database add video) " /usr/local/bin/lb-wrapper | head -1)"
ver='import importlib.metadata as m; print("library", m.version("library"), "| yt-dlp", m.version("yt-dlp"))'
echo "pipx library venv: $(/root/.local/share/pipx/venvs/library/bin/python -c "$ver" 2>&1)"
echo "calibre-web .venv: $(.venv/bin/python -c "$ver" 2>&1)"
if [ -e scripts/stamp-yt-dlp-update.timer ]; then echo "update stamp: scripts/stamp-yt-dlp-update.timer $(date -r scripts/stamp-yt-dlp-update.timer +%H:%M)"; else echo "update stamp: none"; fi
du -sh /root/.local/share/pipx/venvs/library .venv 2>/dev/null
