"""Runs the lines of page.md in their order, with the practice disk's sizes in place of the real ones.
usage: frompage.py straight|mistakes exfat|ntfs|ext4 [40%|head:2]   the last one says where the encryption is cut short"""
import os, re, sys, time
from vm import *
HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(WS)
STORY, KIND = sys.argv[1], sys.argv[2]
CUT = sys.argv[3] if len(sys.argv) > 3 else ""
P2 = 2203648 * 512
PASS = "seven green boats at noon"          # invented for the practice
LIVE = "systemd.debug_shell=ttyS1 --- quiet splash"
SIZES = {"230G": "17G", "242000MiB": "22000MiB", "60293120": "4456448", "256060514304": "25769803776", "237.4G": "22.9G", "235.3G": "20.4G", "2.1G": "2.5G"}

page, title = {}, None
inside = False
for ln in open(f"{HERE}/page.md"):
    if ln.startswith("```"):
        inside = ln.strip() == "```sh"; continue
    if re.match(r"#{2,4} ", ln) and not inside:
        title = ln.strip("# \n"); page[title] = []
    elif inside and ln.strip():
        page[title].append(ln.rstrip("\n"))
def step(start):
    k = [t for t in page if t.startswith(start)]
    assert len(k) == 1, (start, k)
    print(f"\n##### page: {k[0]}", flush=True); return page[k[0]]
USED = set()
WHO = (r"[Pp]assphrase[^:\n]*: ?(?:\x1b\[[0-9;:]*m)?(?:\(press TAB[^)]*\))?", PASS)
ANSWER = [("parted .* resizepart", [(r"Yes/No\? ?", "Yes")]),
          ("reencrypt --encrypt", [(r"capital letters\): ", "YES"), (r"Enter passphrase for [^:\n]*: ", PASS), (r"Verify passphrase: ", PASS)]),
          ("cryptsetup repair", [(r"capital letters\)[:?]? ?|\(y/N\)[:?]? ?", "YES"), (r"Enter passphrase[^:\n]*: ", PASS)]),
          ("--resume-only|cryptsetup open", [(r"Enter passphrase for [^:\n]*: ", PASS)]),
          ("systemd-cryptenroll --recovery", [(r"passphrase for[^:]*: ?", PASS)])]
WANT = [("^sudo -i", "^$"), ("^ls /sys", "efivars"), ("^systemctl mask", "Created symlink"), ("^lsblk -e7", r"nvme0n1p2 +[0-9.]+G (ext4|crypto_LUKS)"),
        ("^df -h /copy", r"/dev/sd[ab]1 .*/copy$"), ("^dd if=/dev/nvme", "256060514304 bytes .* copied"), ("^cmp", "SAME"), ("^e2fsck", "files .* blocks"),
        ("^resize2fs .* 230G", r"is (now|already) 60293120 \(4k\) blocks long"), ("^resize2fs /dev/mapper", "blocks long"), ("^mkfs", "done"), ("reencrypt --encrypt", "Finished"),
        ("^cat ", "nvme0n1p3 /boot ext4 defaults 0 2"), ("^cat ", "cryptroot /dev/nvme0n1p2 none luks"), ("update-initramfs", "Generating"),
        ("grub-install", "No error reported"), ("update-grub", "done$"), ("lsinitrd", "etc/crypttab"), ("^dd if=/copy", "256060514304 bytes .* copied"),
        ("^lsblk$", "crypt"), ("recovery-key", "recovery key")]
def fit(s):
    for a, b in SIZES.items(): s = s.replace(a, b)
    return s
def line(v, cmd, **kw):
    USED.add(cmd)
    if cmd == "sudo -i": return ""                      # this shell is root's already; stick.py types it on the screen
    real = fit(cmd).replace("sdX1", getattr(v, "o", "sdX1"))
    ans = next((a for p, a in ANSWER if re.search(p, cmd)), [])
    rc, t = v.do(real, ans + kw.pop("more", []), timeout=1800)
    for p, w in WANT:
        if re.search(p, cmd) and not kw.get("free") and not re.search(fit(w), t, re.M): v.shot("unexpected"); raise SystemExit(f"FAILED: {cmd!r} did not print {w!r}")
    return t
def outside_disk():
    mk = {"exfat": "mkfs.exfat -L OUTSIDE", "ntfs": "mkfs.ntfs -Q -L OUTSIDE", "ext4": "mkfs.ext4 -q -L OUTSIDE"}[KIND]
    sh(f"truncate -s 30G outside.raw; echo ',,{'83' if KIND == 'ext4' else '7'}' | sfdisk -q outside.raw; L=$(sudo losetup -fP --show outside.raw); sudo {mk} ${{L}}p1; sudo losetup -d $L")
def live(tag, outside):
    v = VM(f"{STORY}-{tag}", "disk.raw", iso="live.iso", outside="outside.raw" if outside else None, append=LIVE, extra="-no-reboot"); v.shell(300)
    for _ in range(40):
        if "running" in v.do("systemctl is-system-running", show=False)[1] or time.time() - v.t0 > 120: break
        time.sleep(3)
    for _ in range(60):                                  # the installer's window opens by itself, and is closed
        if "shutdown" in v.do("systemd-inhibit --list --no-pager | grep gnome-session", show=False)[1]: break
        time.sleep(3)
    for _ in range(5):
        time.sleep(4); v.mon("sendkey alt-f4"); time.sleep(4)
        if "shutdown" not in v.do("systemd-inhibit --list --no-pager | grep gnome-session", show=False)[1]: print(f"the window is closed after {time.time()-v.t0:.0f} s"); break
    else: raise SystemExit("the installer's window stays open")
    for c in step("1."): t = line(v, c)
    if outside: v.o = re.search(r"(sd[a-z]1) +\S+ (exfat|ntfs|ext4)", t).group(1); print("the outside disk is", v.o)
    return v
def start(tag, secret, outside=None):
    v = VM(f"{STORY}-{tag}", "disk.raw", outside=outside); time.sleep(25); v.shot(f"{STORY}-{tag}-asks")
    if secret: v.type(secret)
    v.shell(240)
    v.do("systemctl is-system-running --wait; systemctl --failed --no-legend", timeout=200, want="running")
    v.do("lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINTS /dev/nvme0n1; swapon --show; tail -4 /etc/fstab; cat /etc/crypttab")
    v.do("sha256sum -c --quiet /root/sums.txt && echo ALL FILES SAME", want="ALL FILES SAME", timeout=300)
    return v
def leave(v, tag):
    """reboot, with pictures of what the screen asks; the machine ends where a real one would start again"""
    USED.add("reboot"); v.c.send("reboot\n"); t = time.time(); pressed = ""
    for i in range(40):
        time.sleep(3)
        if v.p.poll() is not None: break
        if i < 12: v.shot(f"{STORY}-{tag}-{i:02d}")
        if i == 8: v.mon("sendkey ret"); pressed = ", after Enter was pressed at 27 s"
    print(f"=== reboot ended after {time.time()-t:.0f} s{pressed}", flush=True)
    if v.p.poll() is None: print(v.c.read_nonblocking(4000, 5)); raise SystemExit("FAILED: no restart")
    v.s.close(); v.c = None

sh("cp --sparse=always base.raw disk.raw; cp base-vars.fd vars.fd"); outside_disk()
v = live("evening", STORY != "months")
v.do("systemctl suspend; sleep 5; echo still here", want="still here")
if STORY != "months":
    for c in step("2."): line(v, c)
    v.mon("device_del usbout"); time.sleep(3)

if STORY != "mistakes":
    for c in step("3."): line(v, c)
    for c in step("4."): t = line(v, c)
    assert "not in progress" in t
else:
    for c in step("3."):
        if "resizepart" in c:
            SIZES["242000MiB"] = "2200MiB"; line(v, c)                    # a nought left out
            SIZES["242000MiB"] = "22000MiB"; v.do("lsblk /dev/nvme0n1")
        line(v, c)
        if "resizepart" in c: break
    v.off("cut"); print("=== plug pulled in step 3", flush=True)
    v = live("step-3-again", False)
    for c in step("3."): line(v, c)
    enc, done = step("4."); USED.add(enc)
    first = [a for p, l in ANSWER if p == "reencrypt --encrypt" for a in l]
    if CUT.startswith("head:"):
        f = os.open("disk.raw", os.O_RDONLY); v.c.send(enc + "\n")
        for pat, a in first: v.c.expect(pat, timeout=60); time.sleep(0.5); v.c.send(a + "\n")
        while os.pread(f, 4, P2) != b"LUKS": pass
        time.sleep(float(CUT[5:])); os.close(f)
    else:
        v.c.send(enc + "\n")
        for pat, a in first: v.c.expect(pat, timeout=60); time.sleep(0.5); v.c.send(a + "\n")
        v.c.expect(r"Progress:\s+" + CUT[:-2] + r"\d\.\d%", timeout=1500)
    v.off("cut"); print(f"=== plug pulled in the encryption, {CUT}", flush=True)
    v = live("after-cut", False)
    go, repair = step("If it's cut short")
    if "repair first" in line(v, go): line(v, repair); line(v, go)
    t = line(v, done)
    assert "not in progress" in t, t
    five = step("5.")
    for c in five[:five.index(next(x for x in five if "update-initramfs" in x))]: line(v, c)      # power goes before the start files are made
    time.sleep(12)                                       # long enough to be saved, so the same line comes twice
    v.off("cut"); print("=== plug pulled in the middle of step 5", flush=True)
    v = live("step-5-again", False)
five = step("5.")
for c in five:
    if c == "reboot": leave(v, "restarts"); break
    line(v, c)
v = start("first", PASS)
for c in step("6."):
    t = line(v, c)
    if "recovery-key" in c: key = re.search(r"([cbdefghijklnrtuv]{8}(?:-[cbdefghijklnrtuv]{8}){7})", t).group(1)
if STORY == "months":                                        # the updates of the months after, then two more starts
    v.do("for i in $(seq 30); do getent hosts archive.ubuntu.com > /dev/null && break; sleep 2; done; df -h /boot; ls -la /boot; dpkg -l | grep -c cryptsetup")
    v.do("export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a; apt-get -q update 2>&1 | tail -2", timeout=300)
    v.do("apt-get -qy -o Dpkg::Options::=--force-confold full-upgrade 2>&1 | tail -25", timeout=1500)
    v.do("apt-get -qy install --reinstall $(dpkg-query -W -f '${Package} ${db:Status-Status}\n' 'linux-image-[0-9]*' | awk '$2==\"installed\"{print $1}') 2>&1 | tail -25", timeout=1500)
    v.do("apt-get -qy install linux-image-generic-hwe-26.04 2>&1 | tail -15; apt-get -qy autoremove 2>&1 | tail -4", timeout=1500)
    v.do("df -h /boot; ls -la /boot; for i in /boot/initrd.img-*; do echo $i; lsinitrd $i | grep -E 'etc/crypttab|systemd-cryptsetup$'; done", want="etc/crypttab")
    v.off(); v = start("after-updates", PASS); v.do("uname -r")
    v.do("update-initramfs -u -k all; update-grub", timeout=600); v.off()
    v = start("after-updates-recovery", key); v.do("uname -r"); v.off()
    print("\nTHE UPDATES WENT THROUGH"); sys.exit()
v.off()
v = start("recovery", key); v.off()
back = step("The way back")
if STORY == "mistakes":
    v = live("way-back-cut", True)
    for c in back:
        if c.startswith("dd "): v.c.send(fit(c) + "\n"); v.c.expect(r"\d\.\d GB", timeout=300); time.sleep(5); break
        line(v, c)
    v.off("cut"); print("=== plug pulled on the way back", flush=True)
v = live("way-back", True)
for c in back:
    if c == "reboot": leave(v, "way-back-restarts"); break
    line(v, c)
v = start("as-before", None, "outside.raw")
v.do("ls /etc/crypttab; lsblk /dev/nvme0n1; mkdir -p /o; mount /dev/sda1 /o && cd /o && ls -la")
for c in step("7."): line(v, c)
v.do("ls -la; df -h /o", not_want="all.img"); v.do("cd /; umount /o")
v.off()
left = [c for k in page for c in page[k] if c not in USED]
print("\nTHE PAGE WENT THROUGH:", STORY, KIND, "| lines not run:", left)
