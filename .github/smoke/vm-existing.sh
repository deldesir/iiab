#!/bin/bash
# An install of iiab/iiab master inside an Ubuntu VM on this runner, brought to the change by
# existing.sh, then after-reboot.sh once the VM has rebooted. $1: resolute (26.04) or tenacious (27.04).
set -uo pipefail
ws=$GITHUB_WORKSPACE
code=$1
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
bash /root/ws/src/.github/smoke/setup.sh upstream < /dev/null
sed -i -E 's/^calibreweb_install: .*/calibreweb_install: True/; s/^calibreweb_enabled: .*/calibreweb_enabled: True/' /etc/iiab/local_vars.yml
bash /root/ws/src/.github/smoke/install.sh < /dev/null > /root/install.out 2>&1; echo "install: exit \$?, \$(tail -1 /root/install.out)"
git -C /opt/iiab/iiab switch -q -C master; git -C /opt/iiab/iiab branch --show-current
mkdir -p /root/receipts; cp /root/ws/src/.github/smoke/{existing,after-reboot,covers}.sh /root/ws/src/.github/smoke/pdf-covers.py /root/
bash /root/existing.sh < /dev/null 2>&1 | tee /root/receipts/existing.log
EOF
boot=$(vm cat /proc/sys/kernel/random/boot_id); vm systemctl reboot; sleep 15
for i in $(seq 60); do now=$(vm cat /proc/sys/kernel/random/boot_id 2> /dev/null); [ -n "$now" ] && [ "$now" != "$boot" ] && break; sleep 5; done
echo "rebooted: $boot -> $now"
[ -n "$now" ] || { echo "--- no answer after the reboot, the console:"; tail -60 "$ws/console.txt"; tail -3 "$ws/qemu.log"; exit 1; }
for i in $(seq 60); do vm systemctl is-active -q calibre-web && break; sleep 5; done
vm "bash /root/after-reboot.sh < /dev/null 2>&1 | tee /root/receipts/after.log"
wrong=$(vm "cat /root/receipts/existing.log /root/receipts/after.log" | grep -cE "WRONG|: NO$"); ends=$(vm "cat /root/receipts/*.log" | grep -cE "^part [12] done$|^part [12]: 0 wrong$")
echo "wrong: $wrong, parts that ended well: $ends of 4 lines"
[ "$wrong" = 0 ] && [ "$ends" = 4 ] && [ "$now" != "$boot" ]
