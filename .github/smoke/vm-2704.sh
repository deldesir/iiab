#!/bin/bash
# Runs a smoke script inside an Ubuntu 27.04 (tenacious) VM on this runner, as
# GitHub has no 27.04 runner. $1: the script in .github/smoke.
set -uo pipefail
ws=$GITHUB_WORKSPACE
code=tenacious
sudo apt-get update -qq
sudo apt-get install -y -qq qemu-system-x86 qemu-utils cloud-image-utils > "$ws/qemu.out" 2>&1
ls -l /dev/kvm; sudo chmod a+rw /dev/kvm
curl -sSL --retry 3 -o "$ws/disk.img" https://cloud-images.ubuntu.com/$code/current/$code-server-cloudimg-amd64.img
qemu-img resize -q "$ws/disk.img" 40G
ssh-keygen -q -t ed25519 -N '' -f "$ws/key"
cat > "$ws/user-data" <<EOF
#cloud-config
disable_root: false
ssh_authorized_keys: ["$(cat "$ws/key.pub")"]
users:
  - name: root
    lock_passwd: true
    ssh_authorized_keys: ["$(cat "$ws/key.pub")"]
EOF
echo "instance-id: smoke" > "$ws/meta-data"
cloud-localds "$ws/seed.img" "$ws/user-data" "$ws/meta-data"
# shellcheck disable=SC2024
nohup qemu-system-x86_64 -enable-kvm -cpu host -smp 4 -m 8192 -display none -serial "file:$ws/console.txt" \
    -drive "file=$ws/disk.img,if=virtio" -drive "file=$ws/seed.img,if=virtio,format=raw" \
    -netdev user,id=n,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=n > "$ws/qemu.log" 2>&1 &
vm() { ssh -q -i "$ws/key" -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 -o ServerAliveInterval=30 root@127.0.0.1 "$@"; }
for i in $(seq 60); do vm true 2>/dev/null && break; sleep 5; done
vm true || { echo "the VM did not answer"; cat "$ws/qemu.log"; tail -40 "$ws/console.txt"; exit 1; }
echo "the VM answers after $((i * 5)) s"
vm bash -s <<EOF
cloud-init status --wait
systemctl disable --now apt-daily.timer apt-daily-upgrade.timer 2>&1 | tail -1
for _ in \$(seq 90); do
    pgrep -f '/usr/bin/[u]nattended-upgrade' > /dev/null || fuser /var/lib/dpkg/lock-frontend /var/lib/apt/lists/lock > /dev/null 2>&1 || break
    sleep 10
done
apt-get install -y -qq git python3-venv ffmpeg > /dev/null 2>&1
mkdir -p /root/ws
git -c maintenance.auto=false -c gc.auto=0 clone --quiet --filter=blob:none --branch "$GITHUB_REF_NAME" "https://github.com/$GITHUB_REPOSITORY" /root/ws/src
export GITHUB_WORKSPACE=/root/ws
bash /root/ws/src/.github/smoke/setup.sh change < /dev/null
bash /root/ws/src/.github/smoke/$1 change < /dev/null
EOF
rc=$?
echo "the script inside the VM: exit $rc"
exit $rc
