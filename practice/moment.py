"""The plug is pulled at the instant the encryption first touches the disk, seen from outside in the disk's file.
usage: moment.py EVENT:SECONDS[,...]   EVENT is tail (the last 32 MiB change) or head (the new header is there); 'again' after it
types the first line again in place of the one that goes on"""
import os, re, sys, time
from vm import *
os.chdir(WS)
PASS = "seven green boats at noon"
LIVE = "systemd.debug_shell=ttyS1 --- quiet splash"
ENC = "cryptsetup reencrypt --encrypt --reduce-device-size 32M /dev/nvme0n1p2"
GO = "cryptsetup reencrypt --resume-only /dev/nvme0n1p2"
P2, END, M = 2203648 * 512, 22000 * 1048576, 1048576
sh("cp --sparse=always base.raw ready.raw; L=$(sudo losetup -fP --show ready.raw); sudo e2fsck -fp ${L}p2; sudo resize2fs ${L}p2 17G; "
   "echo Yes | sudo parted ---pretend-input-tty $L resizepart 2 22000MiB > /dev/null; sudo parted -s $L mkpart boot ext4 22000MiB 100%; sudo partprobe $L; sleep 1; sudo e2fsck -fp ${L}p2; "
   "sudo mkfs.ext4 -q -L boot ${L}p3; sudo losetup -d $L; rm base.raw")
ask = [(r"capital letters\): ", "YES"), (r"Enter passphrase for [^:\n]*: ", PASS), (r"Verify passphrase: ", PASS)]
n = 0
def live():
    global n; n += 1
    v = VM(f"m{n}", "disk.raw", iso="live.iso", append=LIVE); v.shell(300); return v
bad = []
for case in sys.argv[1].split(","):
    again = case.endswith("again"); event, after = case.removesuffix("again").split(":")
    print(f"\n######## case {case}", flush=True)
    sh("cp --sparse=always ready.raw disk.raw; cp base-vars.fd vars.fd")
    v = live(); c = v.c; c.send(ENC + "\n")
    f = os.open("disk.raw", os.O_RDONLY)
    tail = lambda: [os.pread(f, 4096, END - k * M) for k in range(1, 33)]
    was, seen = tail(), {}
    for pat, a in ask:
        c.expect(pat, timeout=60); time.sleep(0.3); c.send(a + "\n")
    t0 = time.time()
    while event not in seen and time.time() - t0 < 60:
        if "tail" not in seen and tail() != was: seen["tail"] = time.time() - t0
        if "head" not in seen and os.pread(f, 4, P2) == b"LUKS": seen["head"] = time.time() - t0
    time.sleep(float(after)); v.off("cut"); os.close(f)
    print(f"=== plug pulled {after} s after {event}; seen {seen}", flush=True)
    v = live()
    v.do("lsblk -o NAME,SIZE,FSTYPE /dev/nvme0n1; cryptsetup luksDump /dev/nvme0n1p2 | grep -E -A18 'Requirements|Data segments'")
    _, fs = v.do("blkid -p -s TYPE -o value /dev/nvme0n1p2")
    try:
        if "crypto_LUKS" in fs and not again:
            v.do(GO, [(r"Enter passphrase for [^:\n]*: ", PASS), (r"capital letters\): ", "YES")], timeout=900)
        else:
            if "crypto_LUKS" not in fs: v.do("e2fsck -f -n /dev/nvme0n1p2")
            v.do(ENC, ask + [(r"\(y/N\): ?|\(Y/n\): ?", "y")], timeout=900)
            if again: v.do(GO, [(r"Enter passphrase for [^:\n]*: ", PASS)], timeout=900)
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
