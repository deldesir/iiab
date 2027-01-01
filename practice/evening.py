"""The whole evening on the practice computer: copy, compare, smaller, /boot, encrypt with a cut, start, recovery key, way back.
usage: evening.py exfat|ntfs|ext4 ctrlc|plug [copy,encrypt,back]"""
import os, re, sys, time
from vm import *
os.chdir(WS)
KIND, CUT = sys.argv[1], sys.argv[2]
PARTS = (sys.argv[3] if len(sys.argv) > 3 else "copy,encrypt,back").split(",")
PASS = "seven green boats at noon"          # invented for the practice
LIVE = "systemd.debug_shell=ttyS1 --- quiet splash"
N = f"{KIND}"
SMALL, EDGE = "17G", "22000MiB"             # on the Dell's size: 230G and 242000MiB

def outside_disk():
    mk = {"exfat": "mkfs.exfat -L OUTSIDE", "ntfs": "mkfs.ntfs -Q -L OUTSIDE", "ext4": "mkfs.ext4 -q -L OUTSIDE"}[KIND]
    t = {"exfat": "7", "ntfs": "7", "ext4": "83"}[KIND]
    sh(f"truncate -s 30G outside.raw; echo ',,{t}' | sfdisk -q outside.raw; L=$(sudo losetup -fP --show outside.raw); sudo {mk} ${{L}}p1; "
       f"[ {KIND} != ext4 ] || (sudo mount ${{L}}p1 /mnt; sudo chmod 777 /mnt; sudo umount /mnt); sudo losetup -d $L")

def live(tag, outside=True):
    v = VM(f"{N}-{tag}", "disk.raw", iso="live.iso", outside="outside.raw" if outside else None, append=LIVE)
    v.shell(300)
    for _ in range(40):                       # the desktop goes on starting behind the shell
        if "running" in v.do("systemctl is-system-running", show=False)[1] or time.time() - v.t0 > 120: break
        time.sleep(3)
    return v

def start(tag, secret, wrong=None):
    """A start of the installed system; types the secret at its picture."""
    v = VM(f"{N}-{tag}", "disk.raw")
    time.sleep(25); v.shot(f"{N}-{tag}-asks")
    if wrong:
        v.type(wrong); time.sleep(8); v.shot(f"{N}-{tag}-wrong")
    if secret:
        v.type(secret); time.sleep(3); v.shot(f"{N}-{tag}-typed")
    v.shell(240)
    v.do("systemctl is-system-running --wait; systemctl --failed --no-legend", timeout=200)
    v.do("lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS /dev/nvme0n1; findmnt -no SOURCE,TARGET /boot /boot/efi; swapon --show")
    v.do("sha256sum -c --quiet /root/sums.txt && echo ALL FILES SAME", want="ALL FILES SAME", timeout=300)
    return v

sh("cp --sparse=always base.raw disk.raw; cp base-vars.fd vars.fd"); outside_disk()

if "copy" in PARTS:
    print("\n##### 1. the stick and the copy")
    v = live("copy")
    v.shot(f"{N}-live")
    v.do("su - ubuntu -c 'sudo -n id'; systemctl suspend --check-inhibitors=no --dry-run; gsettings get org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type; su - ubuntu -c 'gsettings get org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type'")
    v.do("ls /sys/firmware/efi")
    v.do("systemctl mask --runtime sleep.target suspend.target")
    v.do("systemctl suspend")
    v.do("lsblk -o NAME,SIZE,FSTYPE,LABEL,MODEL,MOUNTPOINTS")
    o = re.search(r"(sd[a-z]1)\s+\S+\s+(exfat|ntfs|ext4)", v.do("lsblk -rno NAME,SIZE,FSTYPE /dev/sda /dev/sdb", show=False)[1]).group(1)
    v.do("mkdir /copy")
    v.do(f"umount /dev/{o}")
    v.do(f"mount /dev/{o} /copy")
    v.do("df -h /copy; findmnt /copy")
    v.do("dd if=/dev/nvme0n1 of=/copy/dell.img bs=4M conv=fsync status=progress", timeout=1500)
    v.do("ls -l /copy; lsblk -bdno SIZE /dev/nvme0n1")
    v.do("umount /copy", want="^$"); v.do(f"mount /dev/{o} /copy")
    v.do("cmp /dev/nvme0n1 /copy/dell.img && echo SAME", want="SAME", timeout=1500)
    rc, lo = v.do("losetup -rPf --show /copy/dell.img")
    v.do(f"mkdir /look; mount -o ro,noload {lo.strip()}p2 /look; ls /look /look/home")
    v.do(f"umount /look; losetup -d {lo.strip()}; umount /copy")
    v.do("lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS")
    v.mon("device_del usbout"); time.sleep(3)
    v.do("lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS | grep -v loop")

if "encrypt" in PARTS:
    if "copy" not in PARTS: v = live("encrypt", outside=False)
    print("\n##### 2. smaller, and a partition for /boot")
    if KIND == "exfat":      # what the encryption says when this part was forgotten
        v.do("cryptsetup reencrypt --encrypt --reduce-device-size 32M /dev/nvme0n1p2", [(r"capital letters\): ", "no")])
    v.do("e2fsck -f -p /dev/nvme0n1p2")
    v.do(f"resize2fs /dev/nvme0n1p2 {SMALL}", timeout=1500)
    v.do(f"parted /dev/nvme0n1 resizepart 2 {EDGE}", [(r"Yes/No\? ?", "Yes")])
    v.do(f"parted /dev/nvme0n1 mkpart boot ext4 {EDGE} 100%")
    v.do("lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS /dev/nvme0n1; parted /dev/nvme0n1 unit MiB print")
    v.do("e2fsck -f -p /dev/nvme0n1p2")
    v.do("mkfs.ext4 -L boot /dev/nvme0n1p2", [(r"\(y,N\) ?", "n")])       # the wrong partition, answered with no
    v.do("mkfs.ext4 -L boot /dev/nvme0n1p3", [(r"\(y,N\) ?", "y")])

    print("\n##### 3. encrypted in place, with a cut")
    ENC = "cryptsetup reencrypt --encrypt --reduce-device-size 32M /dev/nvme0n1p2"
    ask = [(r"capital letters\): ", "YES"), (r"Enter passphrase for [^:\n]*: ", PASS), (r"Verify passphrase: ", PASS)]
    class Cut(Exception): pass
    def stop(vm):
        print("... cut at", vm.c.after)
        if CUT == "ctrlc": vm.c.send("\x03")
        else: raise Cut
    try:
        v.do(ENC, ask + [(r"Progress:\s+[3-6]\d\.\d%", stop)], timeout=1500)
    except Cut:
        v.off("cut"); print("plug pulled"); v = live("after-cut", outside=False)
    v.do("lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS /dev/nvme0n1")
    v.do("cryptsetup luksDump /dev/nvme0n1p2")
    v.do("blkid -p /dev/nvme0n1p2")
    if KIND == "ntfs":       # the first line again in place of the one that goes on
        v.do(ENC, [(r"capital letters\): ", "YES"), (r"Enter passphrase for [^:\n]*: ", PASS), (r"Verify passphrase: ", PASS)], timeout=1500)
    v.do("cryptsetup reencrypt --resume-only /dev/nvme0n1p2", [(r"Enter passphrase for [^:\n]*: ", PASS), (r"capital letters\): ", "YES")], timeout=1500)
    v.do("cryptsetup luksDump /dev/nvme0n1p2")
    v.do("cryptsetup reencrypt --resume-only /dev/nvme0n1p2", [(r"Enter passphrase for [^:\n]*: ", PASS)], timeout=100)

    print("\n##### 4. the start")
    v.do("cryptsetup open /dev/nvme0n1p2 cryptroot", [(r"Enter passphrase for [^:\n]*: ", PASS)])
    v.do("e2fsck -f -p /dev/mapper/cryptroot")
    v.do("resize2fs /dev/mapper/cryptroot", timeout=900)
    v.do("mount /dev/mapper/cryptroot /mnt")
    v.do("mv /mnt/boot /mnt/boot.old")
    v.do("mkdir /mnt/boot")
    v.do("mount /dev/nvme0n1p3 /mnt/boot")
    v.do("cp -a /mnt/boot.old/. /mnt/boot/")
    v.do("mount /dev/nvme0n1p1 /mnt/boot/efi")
    v.do("cp /mnt/etc/fstab /mnt/etc/fstab.old")
    v.do("echo 'LABEL=boot /boot ext4 defaults 0 2' >> /mnt/etc/fstab")
    v.do('echo "cryptroot UUID=$(cryptsetup luksUUID /dev/nvme0n1p2) none luks,discard" > /mnt/etc/crypttab')
    v.do("cat /mnt/etc/fstab /mnt/etc/crypttab")
    v.do("for d in dev proc sys run; do mount --rbind /$d /mnt/$d; done")
    v.do("df -h /mnt /mnt/boot /mnt/boot/efi")
    v.do("chroot /mnt update-initramfs -u -k all", timeout=600)
    v.do("chroot /mnt grub-install")
    v.do("chroot /mnt update-grub")
    v.do("chroot /mnt lsinitrd /boot/initrd.img | grep -E 'crypttab|systemd-cryptsetup$|dm-crypt'")
    v.do("for i in /mnt/boot/initrd.img-*; do echo $i $(chroot /mnt lsinitrd ${i#/mnt} | grep -c -E 'etc/crypttab|dm-crypt'); done; cat /mnt/boot/efi/EFI/ubuntu/grub.cfg; grep -m3 -E 'search --no-floppy|linux.*vmlinuz' /mnt/boot/grub/grub.cfg; chroot /mnt efibootmgr | head -8")
    v.do("umount -R /mnt; echo; cryptsetup close cryptroot")
    v.do("sync"); v.c.send("reboot\n"); time.sleep(20); v.shot(f"{N}-live-goes-off"); v.off("power", 60)

    print("\n##### 5. the first start with the passphrase")
    v = start("first", PASS, wrong="not this one")
    v.do("cat /proc/cmdline; command -v cryptsetup; systemd-cryptenroll /dev/nvme0n1p2; fstrim -v /")
    rc, t = v.do("systemd-cryptenroll --recovery-key /dev/nvme0n1p2", [(r"passphrase for[^:]*: ?", PASS)], timeout=120)
    key = re.search(r"([cbdefghijklnrtuv]{8}(?:-[cbdefghijklnrtuv]{8}){7})", t).group(1)
    v.do("systemd-cryptenroll /dev/nvme0n1p2")
    v.do("journalctl -b --no-pager | grep -c -F '%s'" % key)
    v.do("rm -r /boot.old /etc/fstab.old; update-initramfs -u -k all; apt-get check -qq; df -h / /boot", timeout=300)
    v.off()

    print("\n##### 6. a start with the recovery key")
    v = start("recovery", key)
    v.off()

elif "copy" in PARTS:      # the disk is spoiled, so that only the copy can bring it back
    v.do("dd if=/dev/urandom of=/dev/nvme0n1 bs=1M count=3000 conv=fsync"); v.off()
if "back" in PARTS:
    print("\n##### 7. the way back from the copy")
    sh("qemu-img info disk.raw | grep -i size; df -h / | tail -1")
    v = live("back")
    v.do("mkdir /copy"); v.do(f"umount /dev/{o}"); v.do(f"mount -o ro /dev/{o} /copy")
    v.do("dd if=/copy/dell.img of=/dev/nvme0n1 bs=4M conv=fsync status=progress", timeout=1500)
    v.do("cmp /dev/nvme0n1 /copy/dell.img && echo SAME", want="SAME", timeout=1500)
    v.do("umount /copy; lsblk -o NAME,SIZE,FSTYPE,MOUNTPOINTS /dev/nvme0n1")
    v.off()
    v = start("as-before", None)
    v.do("ls /etc/crypttab; efibootmgr | head -6")
    v.off()
print("\nALL PARTS WENT THROUGH:", *PARTS)
