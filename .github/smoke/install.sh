#!/bin/bash
# Runs iiab-install and passes only if its Ansible recap shows no failed or
# unreachable task (iiab-install itself exits 0 either way).
set -uo pipefail
cd /opt/iiab/iiab
sudo ./iiab-install 2>&1 | tee "$GITHUB_WORKSPACE/install.out"
recap=$(grep -E '^(localhost|127\.0\.0\.1) +: ok=' "$GITHUB_WORKSPACE/install.out" | tail -1)
echo "Recap: ${recap:-none}"
[[ $recap =~ failed=0 ]] && [[ $recap =~ unreachable=0 ]]
