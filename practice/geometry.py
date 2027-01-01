"""A disk of 500118192 sectors with the two partitions at their exact places, 148 GB taken: the numbers of the page."""
import os, re, sys, time
from vm import *
os.chdir(WS)
PASS = "seven green boats at noon"
sh("rm -f base.raw; truncate -s $((500118192*512)) big.raw")
open("table", "w").write("""label: gpt
unit: sectors
first-lba: 2048
last-lba: 500118158
start=2048, size=2201600, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B
start=2203648, size=497911808, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4
""")
sh("sfdisk -q big.raw < table; cp /usr/share/OVMF/OVMF_VARS_4M.fd vars.fd")
# filled from outside, so that nothing of the stick's desktop has ever held it
sh("""L=$(sudo losetup -fP --show big.raw); sudo mkfs.vfat ${L}p1 > /dev/null; sudo mkfs.ext4 -q ${L}p2; sudo mount ${L}p2 /mnt
for i in $(seq 74); do sudo fallocate -l 3G /mnt/a$i; done; for i in $(seq 1 3 74); do sudo rm /mnt/a$i; done
sudo cp -a /usr/share /mnt/share; cd /mnt; find share -type f | head -3000 | sudo xargs -d '\\n' sha256sum | sudo tee /mnt/sums > /dev/null; cd /; df -h /mnt; sudo umount /mnt; sudo losetup -d $L""")
v = VM("geo", "big.raw", iso="live.iso", append="systemd.debug_shell=ttyS1 --- quiet splash"); v.shell(300)
v.do("e2fsck -f -p /dev/nvme0n1p2", timeout=900)
v.do("resize2fs /dev/nvme0n1p2 230G", timeout=1500, want="blocks long")
v.do("parted /dev/nvme0n1 resizepart 2 242000MiB", [(r"Yes/No\? ?", "Yes")])
v.do("parted /dev/nvme0n1 mkpart boot ext4 242000MiB 100%")
v.do("lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS /dev/nvme0n1; parted /dev/nvme0n1 unit MiB print; parted /dev/nvme0n1 align-check optimal 3")
v.do("e2fsck -f -p /dev/nvme0n1p2", timeout=900)
v.do("mkfs.ext4 -L boot /dev/nvme0n1p3", [(r"\(y,N\) ?", "y")])
def stop(vm): print("... stopped at", vm.c.after); vm.c.send("\x03")
v.do("cryptsetup reencrypt --encrypt --reduce-device-size 32M /dev/nvme0n1p2",
     [(r"capital letters\): ", "YES"), (r"Enter passphrase for [^:\n]*: ", PASS), (r"Verify passphrase: ", PASS), (r"Progress:\s+[2-9]\.\d%", stop)], timeout=1500)
v.do("lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS /dev/nvme0n1")
v.do("cryptsetup reencrypt --resume-only /dev/nvme0n1p2", [(r"Enter passphrase for [^:\n]*: ", PASS), (r"Progress:\s+[5-9]\.\d%", stop)], timeout=900)
v.do("cryptsetup open /dev/nvme0n1p2 half", [(r"Enter passphrase for [^:\n]*: ", PASS)])
v.do("e2fsck -f -n /dev/mapper/half; mount -o ro /dev/mapper/half /mnt && (cd /mnt; sha256sum -c --quiet sums) && echo ALL FILES SAME; df -h /mnt", timeout=900, want="ALL FILES SAME")
v.off("cut"); print("\nTHE NUMBERS FIT")
