#!/bin/bash
# Holds the dpkg locks as apt does for 240 seconds while iiab-install starts.
# With the change the install waits for them and completes; without it, the
# first apt task gives up after its 60-second lock timeout.
set -uo pipefail
smoke=$GITHUB_WORKSPACE/src/.github/smoke
echo "apt-daily timers before: $(systemctl is-active apt-daily.timer apt-daily-upgrade.timer | xargs)"
sudo python3 "$smoke/hold-dpkg-lock.py" 240 &
sleep 2
bash "$smoke/install.sh"; rc=$?
sudo pkill -f hold-dpkg-lock.py || true
wait
echo "apt-daily timers after: $(systemctl is-active apt-daily.timer apt-daily-upgrade.timer | xargs)"
grep -m1 -E "Unable to acquire the dpkg frontend lock" "$GITHUB_WORKSPACE/install.out" || true
if [ "$1" = change ]; then
  [ $rc -eq 0 ] && echo "PASS: the install waited for the dpkg lock and completed"
else
  [ $rc -ne 0 ] && grep -q "Unable to acquire the dpkg frontend lock" "$GITHUB_WORKSPACE/install.out" && echo "PASS: the install stops on the held dpkg lock"
fi
