"""The plug is pulled at the instant the encryption first touches the disk, seen from outside in the disk's file.
usage: moment.py EVENT:SECONDS[,...]   EVENT is tail (the last 32 MiB change) or head (the new header is there); '+S' cuts
the going-on too, S seconds after its passphrase; 'r' at the end repairs even when nothing asks for it"""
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
REP = "cryptsetup repair /dev/nvme0n1p2"
WHO = (r"Enter passphrase[^:\n]*: ", PASS)
def state(v):
    v.do("lsblk -o NAME,SIZE,FSTYPE /dev/nvme0n1; cryptsetup luksDump /dev/nvme0n1p2 | grep -E -A30 'Requirements|Data segments' | grep -E 'Requirements|in-reenc'")
    return v.do("blkid -p -s TYPE -o value /dev/nvme0n1p2")[1]
bad = []
for case in sys.argv[1].split(","):
    first = case.endswith("r"); event, after = case.removesuffix("r").split(":"); after, *more = after.split("+")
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
    try:
        for m in more:
            v = live(); state(v)
            if "repair first" in v.do(GO, [WHO, (r"Progress:", lambda vm: (time.sleep(float(m)), vm.p.kill(), vm.p.wait(), setattr(vm, "gone", 1), (_ for _ in ()).throw(KeyError()))[0])], timeout=900)[1]:
                v.do(REP, [WHO, (r"\(y/N\)[:?]? ?|capital letters\)[:?]? ?", "YES")], timeout=300)
                c = v.c; c.send(GO + "\n"); c.expect(WHO[0], timeout=60); c.send(PASS + "\n"); c.expect("Progress:", timeout=120); time.sleep(float(m)); v.off("cut")
            print(f"=== plug pulled again {m} s into the going-on", flush=True)
    except KeyError:
        v.s.close(); v.c = None; print("=== plug pulled again", flush=True)
    v = live()
    try:
        if "crypto_LUKS" in state(v):
            if first: v.do(REP, [WHO, (r"\(y/N\)[:?]? ?|capital letters\)[:?]? ?", "YES")], timeout=300)
            if "repair first" in v.do(GO, [WHO], timeout=900)[1]:
                v.do(REP, [WHO, (r"\(y/N\)[:?]? ?|capital letters\)[:?]? ?", "YES")], timeout=300)
                v.do(GO, [WHO], timeout=900, want="Finished")
        else:
            v.do("e2fsck -f -n /dev/nvme0n1p2"); v.do(ENC, ask, timeout=900, want="Finished")
        v.do(REP, [WHO, (r"\(y/N\)[:?]? ?|capital letters\)[:?]? ?", "YES")], timeout=100)       # when nothing is left to do
        v.do(GO, [WHO], timeout=100, want="not in progress")
        v.do("cryptsetup luksDump /dev/nvme0n1p2 | grep -E -A8 'Requirements|Data segments'", not_want="Requirements|linear")
        v.do("cryptsetup open /dev/nvme0n1p2 cryptroot", [WHO], not_want="not a valid")
        v.do("e2fsck -f -n /dev/mapper/cryptroot")
        v.do("mount /dev/mapper/cryptroot /mnt && chroot /mnt sha256sum -c --quiet /root/sums.txt && echo ALL FILES SAME", timeout=300, want="ALL FILES SAME")
        print(f"CASE {case}: every file same, encrypted to the end")
    except (SystemExit, Exception) as e:
        bad.append(case); print(f"CASE {case}: LOST: {type(e).__name__} {str(e)[:600]}")
        try: v.do("cryptsetup luksDump /dev/nvme0n1p2; dmesg | tail -5")
        except Exception: pass
    v.off("cut")
print("\nLOST:" if bad else "\nNOTHING LOST IN", ",".join(bad) if bad else sys.argv[1]); sys.exit(bool(bad))
