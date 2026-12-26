#!/bin/bash
# USB sticks on a VM with IIAB, and its next start.
# $1: resolute (26.04), tenacious (27.04) or trixie (Debian 13)
# $2: before (master), fresh (the change), existing (master, brought to the change by iiab-update), oldest (the same with
#     the iiab-update of 6 December, and a first try that can't write the boot image) or stuck (master, stuck after apt's
#     updates, started with rd.hostonly=0, then iiab-update)
set -uo pipefail
ws=$GITHUB_WORKSPACE code=$1 kind=$2
sudo apt-get update -qq
sudo apt-get install -y -qq qemu-system-x86 qemu-utils cloud-image-utils dosfstools mtools > "$ws/qemu.out" 2>&1
sudo chmod a+rw /dev/kvm
case $code in
    trixie) url=https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2 ;;
    *) url=https://cloud-images.ubuntu.com/$code/current/$code-server-cloudimg-amd64.img ;;
esac
curl -sSL --retry 3 -o "$ws/disk.img" "$url"
qemu-img resize -q "$ws/disk.img" 40G
ssh-keygen -q -t ed25519 -N '' -f "$ws/key"
cat > "$ws/user-data" <<CLOUD
#cloud-config
disable_root: false
ssh_authorized_keys: ["$(cat "$ws/key.pub")"]
users:
  - name: root
    lock_passwd: true
    ssh_authorized_keys: ["$(cat "$ws/key.pub")"]
CLOUD
echo "instance-id: smoke" > "$ws/meta-data"
cloud-localds "$ws/seed.img" "$ws/user-data" "$ws/meta-data"
echo "a lesson for the class" > "$ws/lesson.txt"
truncate -s 64M "$ws/fat.img"; /usr/sbin/mkfs.vfat -F 32 "$ws/fat.img" > /dev/null; mmd -i "$ws/fat.img" ::PUBLIC; mcopy -i "$ws/fat.img" "$ws/lesson.txt" ::PUBLIC/lesson.txt
mkdir -p "$ws/ext/PUBLIC"; cp "$ws/lesson.txt" "$ws/ext/PUBLIC/"; truncate -s 64M "$ws/ext4.img"; /usr/sbin/mkfs.ext4 -q -d "$ws/ext" "$ws/ext4.img"
start() {
    qemu-system-x86_64 -machine q35 -enable-kvm -cpu host -smp 4 -m 8192 -display none -serial "file:$ws/console.txt" -monitor "unix:$ws/monitor,server,nowait" \
        -drive "file=$ws/disk.img,if=virtio" -drive "file=$ws/seed.img,if=virtio,format=raw" -device qemu-xhci,id=xhci \
        -netdev user,id=n,hostfwd=tcp:127.0.0.1:2222-:22 -device virtio-net-pci,netdev=n "$@" > "$ws/qemu.log" 2>&1 &
    qemu=$!
}
start
vm() { ssh -q -i "$ws/key" -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=3 -o ServerAliveInterval=30 root@127.0.0.1 "$@"; }
monitor() { python3 -c 'import socket,sys,time
s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); time.sleep(.3); s.recv(9999)
s.sendall((sys.argv[2]+"\n").encode()); time.sleep(.5); print(s.recv(9999).decode(errors="replace").split("\r\n",1)[-1].replace("(qemu) ","").strip())' "$ws/monitor" "$1"; }
wrong=0
check() { if [ "$2" = "$3" ]; then echo "check: $1: $2"; else echo "check: $1: WRONG, $2 instead of $3"; wrong=$((wrong + 1)); fi; }
plug() { monitor "drive_add 0 file=$ws/$1.img,if=none,id=$1,format=raw" > /dev/null; monitor "device_add usb-storage,bus=xhci.0,drive=$1,id=stick-$1"; }
unplug() { monitor "device_del stick-$1"; }
mounted() { vm "findmnt -rno TARGET,FSTYPE | grep '^/media/usb' | sort | tr '\n' ' '"; }
lessons() { vm "for i in \$(seq 10); do n=\$(cat /media/usb*/PUBLIC/lesson.txt 2> /dev/null | grep -c lesson); [ \$n = $1 ] && break; sleep 1; done; echo \$n; ls -l /library/www/html/local_content | sed 1d >&2; curl -s -o /dev/null -w '%{http_code}' http://localhost/usb/ >&2; echo >&2"; }
udev() { vm "systemctl is-active systemd-udevd; systemctl show systemd-udevd -p FragmentPath --value" | tr '\n' ' '; }
restart() {
    local boot now; boot=$(vm cat /proc/sys/kernel/random/boot_id); vm systemctl reboot; sleep 10
    for _ in $(seq 30); do now=$(vm cat /proc/sys/kernel/random/boot_id 2> /dev/null); [ -n "$now" ] && [ "$now" != "$boot" ] && break; now=; sleep 3; done
    check "$1" "$([ -n "$now" ] && echo starts || echo stuck)" starts
    [ -n "$now" ] || { sed -E 's/\x1b\[[0-9;?]*[A-Za-z]//g' "$ws/console.txt" | grep -E 'udev|does not exist' | tail -20; exit 1; }
}
for _ in $(seq 100); do vm true 2> /dev/null && break; sleep 3; done
vm true || { echo "the VM did not answer"; cat "$ws/qemu.log"; tail -40 "$ws/console.txt"; exit 1; }
vm bash -s <<VM
cloud-init status --wait
systemctl disable --now apt-daily.timer apt-daily-upgrade.timer > /dev/null 2>&1
for _ in \$(seq 90); do
    pgrep -f '/usr/bin/[u]nattended-upgrade' > /dev/null || fuser /var/lib/dpkg/lock-frontend /var/lib/apt/lists/lock > /dev/null 2>&1 || break
    sleep 10
done
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq; apt-get install -y -qq git curl python3-venv ffmpeg > /dev/null 2>&1
git -c maintenance.auto=false -c gc.auto=0 clone --quiet --branch "$GITHUB_REF_NAME" "https://github.com/$GITHUB_REPOSITORY" /opt/iiab/iiab
cd /opt/iiab/iiab; git config user.name smoke; git config user.email smoke@example.com; git branch -q change \$(git rev-parse HEAD~1)
git checkout -q -B master \$([ $kind = fresh ] && echo change || git rev-parse change^); git log --oneline -1
mkdir -p /etc/iiab; cp vars/local_vars_unittest.yml /etc/iiab/local_vars.yml
sed -i -E 's/^calibreweb_install: .*/calibreweb_install: True/; s/^calibreweb_enabled: .*/calibreweb_enabled: True/' /etc/iiab/local_vars.yml
./scripts/ansible < /dev/null > /root/ansible.out 2>&1
./iiab-install < /dev/null > /root/install.out 2>&1; grep -E '^(localhost|127\.0\.0\.1) +: ok=' /root/install.out | tail -1
dpkg-query -W -f='\${Package} \${Version}\n' udev dracut-core initramfs-tools-core 2> /dev/null; ls -l /etc/systemd/system/systemd-udevd.service
VM
own=/usr/lib/systemd/system/systemd-udevd.service copy=/etc/systemd/system/systemd-udevd.service
answers() { for _ in $(seq "$1"); do vm true 2> /dev/null && return 0; sleep 2; done; return 1; }
update() {    # $1: what iiab-update's exit code should be
    local code; code=$(vm "iiab-update < /dev/null > /root/up.out 2>&1; echo \$?")
    vm "grep -nE 'Now running|COMPLETE|udevd|Generating|itself changed|could not be written' /root/up.out | cut -c1-200; dpkg-query -W -f='\${Package} \${Version}\n' udev"
    check "iiab-update's exit code" "$code" "$1"
}
case $kind in existing | oldest | stuck) check "udev runs from the copy" "$(udev)" "active $copy " ;; esac
[ "$kind" = before ] || [ "$kind" = fresh ] || vm "git -C /opt/iiab/iiab merge -q --ff-only change; git -C /opt/iiab/iiab log --oneline -1"
case $kind in
    existing) update 0 ;;
    oldest)
        vm "git -C /opt/iiab/iiab show 2b50dc11c^:scripts/iiab-update > /usr/bin/iiab-update; touch -d 2026-12-06 /usr/bin/iiab-update
            printf '#!/bin/sh\n[ \"\$*\" = \"-u -k all\" ] && exit 1\nexec /usr/sbin/update-initramfs \"\$@\"\n' > /usr/local/sbin/update-initramfs; chmod 755 /usr/local/sbin/update-initramfs"
        update 1; check "the copy waits for a second try" "$(vm ls /etc/systemd/system | grep udevd.service)" systemd-udevd.service.iiab-old
        vm "rm /usr/local/sbin/update-initramfs"; update 0 ;;
    stuck)
        vm "export DEBIAN_FRONTEND=noninteractive; { apt-get update; apt-get -y dist-upgrade; } > /root/apt.out 2>&1; echo \"apt: exit \$?\""
        cmdline=$(vm "sed 's/BOOT_IMAGE=[^ ]* //' /proc/cmdline"); k=$(vm uname -r); vm "cat /boot/vmlinuz-$k" > "$ws/vmlinuz"; vm "cat /boot/initrd.img-$k" > "$ws/initrd.img"
        vm systemctl reboot; sleep 10; check "a restart after apt's updates" "$(answers 25 && echo starts || echo stuck)" stuck
        kill $qemu; wait $qemu 2> /dev/null; start -kernel "$ws/vmlinuz" -initrd "$ws/initrd.img" -append "$cmdline rd.hostonly=0"
        check "with rd.hostonly=0" "$(answers 60 && echo starts || echo stuck)" starts
        update 0
        vm systemctl poweroff; sleep 15; kill $qemu 2> /dev/null; wait $qemu 2> /dev/null; start; answers 60 ;;
esac
check "leftovers of the copy" "$([ "$kind" = before ] || vm ls /etc/systemd/system | grep 'udevd.service')" ""
[ "$kind" = before ] && check "udev" "$(udev)" "active $copy " || check "udev" "$(udev)" "active $own "
check "the copy in the boot image" "$(vm "command -v lsinitrd > /dev/null && lsinitrd /boot/initrd.img-\$(uname -r) | grep -c ' etc/systemd/system/systemd-udevd.service\$' || true" | grep . || echo 0)" 0
echo "=== sticks plugged in while it runs"
plug fat; check "lessons on the FAT stick" "$(lessons 1)" 1; mounted; echo
plug ext4; check "lessons with an ext4 stick too" "$(lessons 2)" 2; mounted; echo
unplug fat; unplug ext4; sleep 4; check "mounted after both are pulled out" "$(mounted)" ""
plug fat; sleep 2
echo "=== a restart with the FAT stick in"
restart "after a restart"
check "lessons on the FAT stick" "$(lessons 1)" 1; mounted; echo; udev; echo
if [ "$kind" != before ]; then
    echo "=== iiab-update -f, then ./runrole usb_lib"
    vm "iiab-update -f < /dev/null > /root/fast.out 2>&1; echo \"iiab-update -f: exit \$?\"; grep -cE 'udevd' /root/fast.out"
    vm "systemctl stop systemd-udevd; cp $own $copy; echo MountFlags=shared >> $copy; systemctl daemon-reload; systemctl restart systemd-udevd; cd /opt/iiab/iiab && ./runrole usb_lib < /dev/null > /root/role.out 2>&1; grep -E '^(localhost|127\.0\.0\.1) +: ok=' /root/role.out | tail -1; grep -A1 -E 'systemd-udevd|boot images' /root/role.out"
    check "udev after ./runrole usb_lib" "$(udev)" "active $own "
    vm "cd /opt/iiab/iiab && ./runrole usb_lib < /dev/null > /root/role2.out 2>&1; grep -E '^(localhost|127\.0\.0\.1) +: ok=' /root/role2.out | tail -1"
    restart "after a second restart"
    check "lessons on the FAT stick" "$(lessons 1)" 1; vm "systemctl --failed --no-legend --plain"
fi
echo "RESULT $code $kind: $wrong wrong"
[ "$wrong" = 0 ]
