"""Installs Ubuntu desktop on the practice disk the way its installer does, brings it up to date, and adds known files."""
import os, sys, time
from vm import *
os.chdir(WS)
GB = 24
PW = subprocess.check_output(["openssl", "passwd", "-6", "practice"], text=True).strip()
unit = ("[Unit]\\nDescription=practice shell\\n[Service]\\nExecStart=/bin/bash --norc -i\\nStandardInput=tty\\nStandardOutput=tty\\n"
        "StandardError=tty\\nTTYPath=/dev/ttyS1\\nTTYReset=yes\\nRestart=always\\nEnvironment=HOME=/root\\n[Install]\\nWantedBy=multi-user.target\\n")
open("user-data", "w").write(f"""#cloud-config
autoinstall:
  version: 1
  source: {{id: ubuntu-desktop-minimal}}
  identity: {{hostname: practice, username: someone, password: "{PW}"}}
  storage: {{layout: {{name: direct}}}}
  updates: security
  shutdown: poweroff
  late-commands:
    - printf '{unit}' > /target/etc/systemd/system/practice-shell.service
    - curtin in-target -- systemctl enable practice-shell.service
""")
open("meta-data", "w").write("instance-id: practice\n")
sh("cloud-localds seed.img user-data meta-data; truncate -s %dG base.raw" % GB)
v = VM("install", "base.raw", iso="live.iso", append="autoinstall systemd.debug_shell=ttyS1 --- quiet splash",
       extra=f"-drive file={WS}/seed.img,if=virtio,format=raw,readonly=on")
t = time.time(); v.shell(300)
n = 0
while v.p.poll() is None and time.time() - t < 1500:
    time.sleep(30); n += 1
    if n % 4 == 1:
        v.shot(f"install-{n:02d}")
        try: v.do("tail -n 3 /var/log/installer/subiquity-server-debug.log | cut -c1-180; df -h /target 2>/dev/null | tail -1", timeout=20)
        except Exception as e: print("busy", type(e).__name__)
if v.p.poll() is None:
    v.do("ls -la /var/log/installer; tail -n 60 /var/log/installer/subiquity-server-debug.log | cut -c1-300; cloud-init status --long")
    raise SystemExit("the install did not end")
print(f"installed in {time.time()-t:.0f} s")
v = VM("first", "base.raw"); v.shell(300)
v.do("lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS /dev/nvme0n1; cat /etc/fstab; cat /proc/cmdline; ls /etc/crypttab; swapon --show; df -h /")
v.do("for i in $(seq 60); do fuser /var/lib/dpkg/lock-frontend /var/lib/apt/lists/lock >/dev/null 2>&1 || break; sleep 5; done; systemctl stop unattended-upgrades; export DEBIAN_FRONTEND=noninteractive; apt-get -qq update; apt-get -y -qq -o DPkg::Lock::Timeout=300 dist-upgrade > /root/up.txt 2>&1; tail -n 3 /root/up.txt", timeout=1500)
v.do("dpkg-query -W -f='${db:Status-Abbrev} ${Package} ${Version}\\n' cryptsetup cryptsetup-bin cryptsetup-initramfs systemd-cryptsetup dracut initramfs-tools grub-efi-amd64 grub-efi-amd64-signed shim-signed systemd kdump-tools e2fsprogs rust-coreutils linux-generic-hwe-26.04 linux-generic parted 2>/dev/null")
v.do("dpkg-query -W -f='${Package} ${Version}\\n' > /root/packages.txt; apt-get -s purge cryptsetup cryptsetup-bin | grep -E '^(Purg|Remv)'")
v.do("apt-get -y -qq purge cryptsetup cryptsetup-bin 2>&1 | tail -3; apt-get clean; rm -rf /var/cache/apt/*.bin; command -v cryptsetup")
v.do("mkdir -p /home/someone/work; for i in $(seq 60); do head -c $((i*1000003)) /dev/urandom > /home/someone/work/file-$i; done; for i in $(seq 4000); do echo note $i > /home/someone/work/n$i; done; cd /; find /home/someone/work /usr/bin /usr/lib/systemd /etc/ssh -xdev -type f -print0 | sort -z | xargs -0 sha256sum > /root/sums.txt; wc -l /root/sums.txt; chown -R someone: /home/someone/work", timeout=300)
v.do("touch /var/lib/update-notifier/disabled; systemctl disable --now apt-daily.timer apt-daily-upgrade.timer 2>&1 | tail -1; update-initramfs -u -k all; ls -la /boot; cat /boot/efi/EFI/ubuntu/grub.cfg; efibootmgr | head; lsinitrd -m /boot/initrd.img | grep -c crypt", timeout=300)
v.do("fstrim -av; sync"); v.shot("first-start"); v.off()
v = VM("second", "base.raw"); v.shell(300)
v.do("uname -r; systemctl is-system-running --wait; sha256sum -c --quiet /root/sums.txt && echo ALL FILES SAME; fstrim -av", timeout=300, want="ALL FILES SAME"); time.sleep(20); v.shot("second-start")
v.off()
sh("cp vars.fd base-vars.fd; ls -ls base.raw; fdisk -l base.raw")
