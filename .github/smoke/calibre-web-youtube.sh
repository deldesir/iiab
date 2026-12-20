#!/bin/bash
# Installs upstream's minimal unittest set plus Calibre-Web, then downloads a
# YouTube video, a YouTube playlist and a YouTube short through Calibre-Web's
# own /media route, as the "Download to IIAB" button does.
# $1: fresh (the code under test installed from the start) or update (the
# commit before it installed first, where the video must fail, then
# 'iiab-update -f' to the code under test, as an existing box gets it).
# $2 (optional): a Calibre-Web branch of deldesir/calibre-web. Fresh: installed
# from the start. Update: pulled into the checkout before 'iiab-update -f', as
# the wiki's "test a pull request" does. Either way the checkout must then hold
# the branch's head, and the downloads must run its scripts/lb-wrapper and the
# lb of its .venv.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
lv=/etc/iiab/local_vars.yml
video=https://www.youtube.com/watch?v=jNQXAC9IVRw
playlist=https://www.youtube.com/playlist?list=PLx-_-Kk4c89oOHEDQAojOXzEzemXxoqx6
short=https://www.youtube.com/shorts/18NGQq7p3LY
cwbranch=${2:-}

# The runner image sets PIPX_HOME and PIPX_BIN_DIR (in /etc/environment too),
# which moves root's pipx away from /root/.local, where the role links lb from.
# Without them pipx works as on an installed box.
sudo sed -i '/^PIPX_/d' /etc/environment
unset PIPX_HOME PIPX_BIN_DIR
echo "PIPX variables for root: $(sudo env | grep '^PIPX_' | tr '\n' ' ')"

state() {
    echo "--- state ($1):"
    sudo git -C /opt/iiab/iiab log -1 --format='iiab: %h %s'
    sudo git -C /usr/local/calibre-web-py3 log -1 --format='calibre-web: %h %s'
    for f in deno lb yt-dlp lb-wrapper; do
        printf '/usr/local/bin/%s: ' "$f"
        if sudo test -e "/usr/local/bin/$f"; then sudo readlink -f "/usr/local/bin/$f"; else echo absent; fi
    done
    echo "pipx: $(sudo pipx list --short | tr '\n' ' ')"
    sudo test -e /usr/local/bin/deno && sudo /usr/local/bin/deno --version | head -1
    sudo du -sh /root/.local/share/pipx/venvs/deno 2>/dev/null
    sudo test -e /usr/local/calibre-web-py3/.venv/bin/deno && sudo du -sh /usr/local/calibre-web-py3/.venv/bin/deno
    sudo /usr/local/calibre-web-py3/.venv/bin/pip show deno 2>/dev/null | grep -E '^(Name|Version|Location):' | tr '\n' ' '; echo
    sudo grep -E "^calibreweb_disk_usage" /etc/iiab/iiab.ini
    echo "yt-dlp on the video:"
    sudo /usr/local/bin/yt-dlp -v --simulate --print '%(format_id)s %(ext)s %(resolution)s' "$video" 2>&1 \
        | grep -E 'JS runtimes|yt-dlp version|^[0-9]+ |WARNING|ERROR' | cut -c1-240 | tee "$GITHUB_WORKSPACE/ytdlp.out"
    if sudo test -x /usr/local/calibre-web-py3/.venv/bin/yt-dlp; then
        echo "yt-dlp of Calibre-Web's .venv on the video:"
        sudo /usr/local/calibre-web-py3/.venv/bin/yt-dlp -v --simulate --print '%(format_id)s %(ext)s %(resolution)s' "$video" 2>&1 \
            | grep -E 'JS runtimes|yt-dlp version|^[0-9]+ |WARNING|ERROR' | cut -c1-240
    fi
    sudo python3 "$smoke/calibre-web-books.py" 3
}

# The checkout holds the head of the Calibre-Web branch under test ($2).
branch_in_checkout() {
    local head
    head=$(git ls-remote https://github.com/deldesir/calibre-web "refs/heads/$1" | cut -f1)
    echo "deldesir/calibre-web $1: ${head:-not found}"
    [ -n "$head" ] && sudo git -C /usr/local/calibre-web-py3 merge-base --is-ancestor "$head" HEAD
}

books() { sudo python3 "$smoke/calibre-web-books.py" 0 | sed -n 's/^books: //p'; }

wait_up() {
    for _ in $(seq 60); do
        curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8083/login | grep -q 200 && return 0
        sleep 2
    done
    echo "Calibre-Web did not answer on :8083"
}

# dl NAME URL MINUTES EXPECTED: one download through the button; passes when at
# least EXPECTED tasks finish, none fail, and the library gains EXPECTED books.
dl() {
    local out=$GITHUB_WORKSPACE/$1.out before after
    before=$(books)
    echo "=== $1: $2"
    sudo /usr/local/calibre-web-py3/.venv/bin/python3 "$smoke/calibre-web-download.py" "$2" "$3" | tee "$out"
    after=$(books)
    sudo python3 "$smoke/calibre-web-books.py" "$4" | tail -n "$4"
    local line ok fail
    line=$(grep '^tasks: ' "$out")
    ok=$(sed -E 's/.* ([0-9]+) finished.*/\1/' <<<"$line")
    fail=$(sed -E 's/.* ([0-9]+) failed.*/\1/' <<<"$line")
    if [[ -n $cwbranch && $1 != control ]]; then
        # The button must run the checkout's lb-wrapper with the lb of the .venv.
        if ! grep -q -E '^process: (/usr)?/bin/bash /usr/local/calibre-web-py3/scripts/lb-wrapper ' "$out" \
            || ! grep -q -E '^process: /usr/local/calibre-web-py3/\.venv/bin/python3? /usr/local/calibre-web-py3/\.venv/bin/lb ' "$out" \
            || grep -q -E '^process: .*/usr/local/bin/lb(-wrapper)? ' "$out"; then
            echo "RESULT $1: not run by the checkout's lb-wrapper and the .venv's lb"
            return 1
        fi
    fi
    if [[ ${ok:-0} -ge $4 && ${fail:-1} -eq 0 && $((after - before)) -ge $4 ]]; then
        echo "RESULT $1: downloaded ($line, books $before -> $after)"
        return 0
    fi
    echo "RESULT $1: not downloaded ($line, books $before -> $after)"
    return 1
}

sudo sed -i -E 's/^calibreweb_install: .*/calibreweb_install: True/; s/^calibreweb_enabled: .*/calibreweb_enabled: True/' $lv
# IIAB_EXTRA_VARS: more lines for local_vars, e.g. 'rpi_image: True' in a container.
[ -n "${IIAB_EXTRA_VARS:-}" ] && printf '%s\n' "$IIAB_EXTRA_VARS" | sudo tee -a $lv
if [ -n "$cwbranch" ] && [ "$1" = fresh ]; then
    printf 'calibreweb_repo_url: https://github.com/deldesir/calibre-web\ncalibreweb_version: %s\n' "$2" | sudo tee -a $lv
fi
bash "$smoke/install.sh" || { echo "FAIL: install"; exit 1; }
wait_up
pass=1

if [ "$1" = update ]; then
    state "installed from the commit before the change"
    if grep -q 'JS runtimes: deno-' "$GITHUB_WORKSPACE/ytdlp.out"; then
        echo "FAIL: yt-dlp finds deno before the change"; pass=0
    fi
    if ! grep -q -E 'not a bot|HTTP Error 429' "$GITHUB_WORKSPACE/ytdlp.out" && dl control "$video" 10 1; then
        echo "FAIL: the video downloaded before the change"; pass=0
    fi
    sha=$(git -C "$GITHUB_WORKSPACE/src" rev-parse HEAD)
    sudo git -C /opt/iiab/iiab checkout -q -B master "$sha"
    sudo git -C /opt/iiab/iiab config user.name smoke
    sudo git -C /opt/iiab/iiab config user.email smoke@localhost
    if [ -n "$cwbranch" ]; then
        sudo git -C /usr/local/calibre-web-py3 config user.name smoke
        sudo git -C /usr/local/calibre-web-py3 config user.email smoke@localhost
        echo "=== git pull of deldesir/calibre-web $cwbranch into /usr/local/calibre-web-py3"
        sudo git -C /usr/local/calibre-web-py3 pull --no-rebase --no-edit https://github.com/deldesir/calibre-web "$cwbranch" \
            || { echo "FAIL: git pull of $cwbranch"; pass=0; }
    fi
    echo "=== iiab-update -f, with /opt/iiab/iiab on $(git -C "$GITHUB_WORKSPACE/src" log -1 --format='%h %s')"
    sudo iiab-update -f 2>&1 | tee "$GITHUB_WORKSPACE/update.out"
    code=${PIPESTATUS[0]}
    echo "iiab-update -f exit: $code"
    [ "$code" = 0 ] || { echo "FAIL: iiab-update -f"; pass=0; }
    wait_up
fi

state "before the YouTube downloads"
if [ -n "$cwbranch" ]; then
    if branch_in_checkout "$cwbranch"; then
        echo "Calibre-Web checkout holds $cwbranch"
    else
        echo "FAIL: the Calibre-Web checkout does not hold $cwbranch"; pass=0
    fi
fi
if grep -q -E 'not a bot|HTTP Error 429' "$GITHUB_WORKSPACE/ytdlp.out"; then
    # YouTube refuses this network (cloud runners: bot check or HTTP 429), so no
    # download can be tested here: check only that yt-dlp finds deno.
    echo "YouTube refuses this machine (bot check or HTTP 429): downloads not tested here"
    if grep -q 'JS runtimes: deno-' "$GITHUB_WORKSPACE/ytdlp.out" && [ $pass = 1 ]; then
        echo "PASS: yt-dlp finds deno ($1); YouTube downloads not reachable from this network"
        exit 0
    fi
    echo "FAIL: yt-dlp finds no deno ($1)"; exit 1
fi
dl video "$video" 15 1 || pass=0
dl playlist "$playlist" 30 2 || pass=0
dl short "$short" 15 1 || pass=0
state "after"
[ $pass = 1 ] && echo "PASS: a YouTube video, playlist and short downloaded through Calibre-Web ($1)" && exit 0
echo "FAIL ($1)"; exit 1
