#!/bin/bash
# Raspberry Pi OS Lite (64-bit), booted in systemd-nspawn on an arm64 runner
# with chapmanjacobd/nspawn-loop, as upstream's RPiOS workflows do. Inside it,
# calibre-web-youtube.sh runs as on the other systems.
# $1: fresh or update (see calibre-web-youtube.sh).
set -euo pipefail
cd "$GITHUB_WORKSPACE"
git -c maintenance.auto=false clone --quiet --depth 1 https://github.com/chapmanjacobd/nspawn-loop
git -C nspawn-loop log -1 --format='nspawn-loop: %h %s'
cd nspawn-loop
sudo ./mount.sh https://downloads.raspberrypi.org/raspios_lite_arm64_latest 9000 | tail -5
state=$(find . -maxdepth 1 -name '*.state' | head -1)
source "$state"
sudo mkdir -p "$MOUNT_DIR/root/ws"
sudo cp -a "$GITHUB_WORKSPACE/src" "$MOUNT_DIR/root/ws/src"
# Owned by root, as on a box: git refuses a repository owned by another user.
sudo chown -R 0:0 "$MOUNT_DIR/root/ws"

# The container's network, as nspawn-loop's install_iiab.sh sets it up.
command -v systemd-nspawn >/dev/null || sudo apt-get install -y -q systemd-container
sudo systemctl start systemd-networkd systemd-resolved
sudo sysctl -q -w net.ipv4.ip_forward=1
ext=$(ip route | awk '/^default/ {print $5; exit}')
sudo iptables -t nat -A POSTROUTING -o "$ext" -j MASQUERADE
sudo iptables -A FORWARD -i 've-+' -o "$ext" -j ACCEPT
sudo iptables -A FORWARD -i "$ext" -o 've-+' -m state --state RELATED,ESTABLISHED -j ACCEPT
sudo systemd-firstboot --root="$MOUNT_DIR" --delete-root-password --force
printf 'nameserver 8.8.8.8\nnameserver 1.1.1.1\n' | sudo tee "$MOUNT_DIR/etc/resolv.conf" >/dev/null

# Commands inside the container, run from its console as nspawn-loop does.
sudo tee "$MOUNT_DIR/root/inside.sh" >/dev/null <<EOF
#!/bin/bash
# The console is a terminal: keep git and others from opening a pager.
export PAGER=cat GIT_PAGER=cat SYSTEMD_PAGER=cat DEBIAN_FRONTEND=noninteractive
grep PRETTY_NAME /etc/os-release
echo "arch: \$(dpkg --print-architecture), page size: \$(getconf PAGESIZE)"
python3 --version
for _ in \$(seq 30); do getent hosts github.com >/dev/null && break; sleep 5; done
command -v git >/dev/null || { apt-get update -q && apt-get install -y -q git; }
command -v pipx >/dev/null || apt-get install -y -q pipx
pipx --version
export GITHUB_WORKSPACE=/root/ws
# In a container, as upstream's Pi OS image builds do: no sysctl reload, no host network.
export IIAB_EXTRA_VARS='rpi_image: True'
code=change
[ "$1" = update ] && code=upstream
bash /root/ws/src/.github/smoke/setup.sh \$code && bash /root/ws/src/.github/smoke/calibre-web-youtube.sh $1
EOF
sudo chmod +x "$MOUNT_DIR/root/inside.sh"
command -v expect >/dev/null || sudo apt-get install -y -q expect
cat > "$GITHUB_WORKSPACE/boot.exp" <<'EOF'
set timeout 7000
spawn systemd-nspawn -q --network-veth --resolv-conf=off -D $env(MOUNT_DIR) -M box --boot
expect "login: " { send "root\r" }
expect -re {#\s?$} { send "/root/inside.sh 2>&1 | cat; echo SMOKE-EXIT-\${PIPESTATUS\[0\]}\r" }
expect {
    -re {SMOKE-EXIT-([0-9]+)} { set rc $expect_out(1,string) }
    timeout { puts "timed out"; exit 1 }
}
send "poweroff\r"
expect eof
exit $rc
EOF
sudo env MOUNT_DIR="$MOUNT_DIR" expect "$GITHUB_WORKSPACE/boot.exp"
