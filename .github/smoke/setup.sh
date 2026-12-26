#!/bin/bash
# Puts the code under test at /opt/iiab/iiab and prepares upstream's minimal
# unittest install, as .github/workflows/07min-unittest-on-u2404.yml.paused
# does. $1: change (this branch), upstream (the commit before the change) or
# flock (the change, with its wait done by flock(1) instead of fcntl).
set -euo pipefail
sudo mkdir -p /opt/iiab
sudo cp -a "$GITHUB_WORKSPACE/src" /opt/iiab/iiab
sudo chown -R root:root /opt/iiab/iiab
case $1 in
  upstream) sudo git -C /opt/iiab/iiab checkout --quiet HEAD~2 ;;
  flock) sudo python3 - /opt/iiab/iiab/roles/1-prep/tasks/apt-lock.yml <<'PY'
import sys
p = sys.argv[1]; s = open(p).read()
cut = s.index("# apt and dpkg take fcntl locks")
open(p, "w").write(s[:cut] + "- name: Wait up to 10 minutes for the dpkg lock to be released\n"
                   "  command: flock -w 600 /var/lib/dpkg/lock-frontend true\n  changed_when: False\n")
PY
  ;;
esac
sudo git -C /opt/iiab/iiab log -1 --format='Code under test: %h %s'
sudo git -C /opt/iiab/iiab diff --stat
sudo mkdir -p /etc/iiab
sudo cp /opt/iiab/iiab/vars/local_vars_unittest.yml /etc/iiab/local_vars.yml
cd /opt/iiab/iiab
sudo ./scripts/ansible
