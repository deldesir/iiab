"""What `reboot` answers on the stick: with the installer's window open, after it's closed, and with step 5's mounts."""
import os, sys, time
from vm import *
os.chdir(WS)
LIVE = "systemd.debug_shell=ttyS1 --- quiet splash"
CASE = sys.argv[1]
sh("cp --sparse=always base.raw disk.raw; cp base-vars.fd vars.fd; rm base.raw")
v = VM(CASE, "disk.raw", iso="live.iso", append=LIVE, extra="-no-reboot"); v.shell(300)
time.sleep(max(0, 110 - (time.time() - v.t0)))
v.do("systemctl mask --runtime sleep.target suspend.target")
if "closed" in CASE: v.mon("sendkey alt-f4"); time.sleep(6); v.shot(f"{CASE}-window")
if "mounts" in CASE:
    for c in ("mount /dev/nvme0n1p2 /mnt", "mount /dev/nvme0n1p1 /mnt/boot/efi", "mount --rbind /dev /mnt/dev", "mount --rbind /proc /mnt/proc", "mount --rbind /sys /mnt/sys", "mount --rbind /run /mnt/run"): v.do(c)
v.do("systemd-inhibit --list --no-pager; loginctl --no-pager; cat /proc/cmdline")
v.c.send("sync; reboot; echo rc=$?\n"); t = time.time()
import pexpect
try: v.c.expect("rc=\\d+", timeout=15); print("ANSWER:", v.c.before, v.c.after)
except (pexpect.TIMEOUT, pexpect.EOF) as e: print("ANSWER so far:", type(e).__name__, v.c.before)
for i in range(30):
    if v.p.poll() is not None: break
    if i < 10: v.shot(f"{CASE}-{i:02d}")
    if i == 8: v.mon("sendkey ret")
    time.sleep(3)
print(f"=== {CASE}: {'restarted' if v.p.poll() is not None else 'STILL THERE'} after {time.time()-t:.0f} s", flush=True)
if v.p.poll() is None:
    try:
        v.c.send("\n"); v.do("systemctl list-jobs --no-pager; systemctl is-system-running; journalctl -b --no-pager -n 40 | cut -c1-180", timeout=30)
        v.do("reboot -i; echo rc=$?", timeout=30)
    except Exception as e: print("no more answers", type(e).__name__)
    time.sleep(40); print("after reboot -i:", "restarted" if v.p.poll() is not None else "STILL THERE"); v.shot(f"{CASE}-after-i")
    v.p.kill()
