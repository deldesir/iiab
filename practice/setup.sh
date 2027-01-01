#!/bin/bash
# The tools, the room and the Ubuntu desktop stick.
set -euo pipefail
df -h / /mnt | cat; free -g | sed -n 2p; nproc
sudo chmod a+rw /dev/kvm
(sudo apt-get update -qq; sudo apt-get install -y -qq qemu-system-x86 qemu-utils ovmf cloud-image-utils python3-pexpect imagemagick zstd exfatprogs ntfs-3g > /tmp/apt.txt 2>&1) &
WS=/home/runner/ws; mkdir -p $WS
iso=ubuntu-26.04.1-desktop-amd64.iso
(curl -sSL --retry 3 -o $WS/live.iso https://releases.ubuntu.com/26.04/$iso
 echo "601e30fbf5d97759367c632e2c33630665039b7e2158fd068403da3ccf1bda1f  $WS/live.iso" | sha256sum -c) &
if [ "${1:-}" = disk ]; then
  (mkdir -p $WS/parts; gh release download practice-disk -R "$GITHUB_REPOSITORY" -D $WS/parts -p 'disk.zst.*' -p base-vars.fd
   cat $WS/parts/disk.zst.* | zstd -dq --sparse -o $WS/base.raw; mv $WS/parts/base-vars.fd $WS/base-vars.fd; rm -rf $WS/parts; ls -ls $WS) &
fi
for j in $(jobs -p); do wait $j; done
mkdir -p /tmp/m; sudo mount -o loop,ro $WS/live.iso /tmp/m
cp /tmp/m/casper/vmlinuz $WS/vmlinuz; cp /tmp/m/casper/initrd $WS/initrd; chmod u+w $WS/vmlinuz $WS/initrd
cat /tmp/m/boot/grub/grub.cfg; ls /tmp/m/casper | head -40; sudo umount /tmp/m
[ -f $WS/base-vars.fd ] && cp $WS/base-vars.fd $WS/vars.fd || cp /usr/share/OVMF/OVMF_VARS_4M.fd $WS/vars.fd
df -h / | tail -1
