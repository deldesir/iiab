"""The plug is pulled at chosen moments of the encryption; each time it goes on by the page's rule and every file is compared.
usage: cuts.py SECONDS[,SECONDS...]   counted from the second typing of the passphrase; 'NN%' waits for that progress; 'A+B' cuts the going-on too"""
import os, re, sys, time
from vm import *
os.chdir(WS)
PASS = "seven green boats at noon"
LIVE = "systemd.debug_shell=ttyS1 --- quiet splash"
ENC = "cryptsetup reencrypt --encrypt --reduce-device-size 32M /dev/nvme0n1p2"
GO = "cryptsetup reencrypt --resume-only /dev/nvme0n1p2"
sh("cp --sparse=always base.raw ready.raw; L=$(sudo losetup -fP --show ready.raw); sudo e2fsck -fp ${L}p2; sudo resize2fs ${L}p2 17G; "
   "echo Yes | sudo parted ---pretend-input-tty $L resizepart 2 22000MiB; sudo parted -s $L mkpart boot ext4 22000MiB 100%; sudo partprobe $L; sleep 1; sudo e2fsck -fp ${L}p2; "
   "sudo mkfs.ext4 -q -L boot ${L}p3; lsblk $L; sudo losetup -d $L; rm base.raw")
n = 0
def live():
    global n; n += 1
    v = VM(f"c{n}", "disk.raw", iso="live.iso", append=LIVE); v.shell(300); return v
def begin(v, line, when, answers):
    c = v.c; c.send(line + "\n")
    for pat, a in answers:
        i = c.expect([pat, r"Progress:", re.escape(PROMPT) + "$"], timeout=60)
        if i: break
        time.sleep(0.3); c.send(a + "\n")
    if when.endswith("%"):
        c.expect(r"Progress:\s+(%s\.\d)%%" % when[:-1], timeout=900)
    else:
        time.sleep(float(when))
    v.off("cut"); print(f"=== plug pulled at {when}", flush=True)
bad = []
for case in sys.argv[1].split(","):
    print(f"\n######## case {case}", flush=True)
    sh("cp --sparse=always ready.raw disk.raw; cp base-vars.fd vars.fd")
    ask = [(r"capital letters\): ", "YES"), (r"Enter passphrase for [^:\n]*: ", PASS), (r"Verify passphrase: ", PASS)]
    for i, when in enumerate(case.split("+")):
        v = live()
        if i == 0: begin(v, ENC, when, ask)
        else: begin(v, GO, when, [(r"Enter passphrase for [^:\n]*: ", PASS)])
    v = live()
    v.do("lsblk -o NAME,SIZE,FSTYPE /dev/nvme0n1; blkid -p /dev/nvme0n1p2; cryptsetup luksDump /dev/nvme0n1p2 | grep -E -A12 'Requirements|Data segments'")
    _, fs = v.do("blkid -p -s TYPE -o value /dev/nvme0n1p2")
    try:
        if "crypto_LUKS" in fs:
            rc, t = v.do(GO, [(r"Enter passphrase for [^:\n]*: ", PASS), (r"capital letters\): ", "YES")], timeout=900)
        else:
            v.do("e2fsck -f -n /dev/nvme0n1p2")
            rc, t = v.do(ENC, ask, timeout=900)
        v.do("cryptsetup open /dev/nvme0n1p2 cryptroot", [(r"Enter passphrase for [^:\n]*: ", PASS)])
        v.do("e2fsck -f -n /dev/mapper/cryptroot")
        v.do("mount /dev/mapper/cryptroot /mnt && chroot /mnt sha256sum -c --quiet /root/sums.txt && echo ALL FILES SAME", timeout=300, want="ALL FILES SAME")
        print(f"CASE {case}: every file same")
    except (SystemExit, Exception) as e:
        bad.append(case); print(f"CASE {case}: LOST: {type(e).__name__} {str(e)[:600]}")
        try: v.do("cryptsetup luksDump /dev/nvme0n1p2; dmesg | tail -5")
        except Exception: pass
    v.off("cut")
print("\nLOST:" if bad else "\nNOTHING LOST IN", ",".join(bad) if bad else sys.argv[1]); sys.exit(bool(bad))
