"""The stick's own screen: what it shows when nobody touches it for a while, and what it asks at a restart."""
import os, subprocess, time
from vm import *
os.chdir(WS)
sh("cp --sparse=always base.raw disk.raw; cp base-vars.fd vars.fd; rm base.raw")
v = VM("stick", "disk.raw", iso="live.iso")
def white(name):
    """The installer's window is there when the place of its left half is white."""
    v.shot(name); return subprocess.run(f"convert {WS}/shots/{name}.png -format '%[fx:p{{300,200}}.g>0.95&&p{{1000,650}}.g>0.95]' info:", shell=True, capture_output=True, text=True).stdout.strip() == "1"
for _ in range(80):
    if white("s-00-window"): break
    time.sleep(4)
for _ in range(6):
    time.sleep(5); v.mon("sendkey alt-f4"); time.sleep(6)
    if not white("s-00-closed"): break
v.t0 = time.time() - 140
v.mon("sendkey ctrl-alt-t"); time.sleep(12)
for i, line in enumerate(["sudo -i", "ls /sys/firmware/efi", "systemctl mask --runtime sleep.target suspend.target", "lsblk -e7 -o NAME,SIZE,FSTYPE,MOUNTPOINTS"]):
    v.type(line); time.sleep(5); v.shot(f"s-{i + 1:02d}-typed")
for minutes in (4, 6, 11, 21):
    time.sleep(max(0, minutes * 60 + 140 - (time.time() - v.t0))); v.shot(f"s-idle-{minutes:02d}-before")
    v.mon("sendkey shift"); time.sleep(4); v.shot(f"s-idle-{minutes:02d}-after-a-key")
v.type("echo still here"); time.sleep(3); v.shot("s-30-still")
v.type("reboot")
for i in range(10): time.sleep(3); v.shot(f"s-40-reboot-{i}")
v.mon("sendkey ret")
for i in range(5): time.sleep(3); v.shot(f"s-50-after-enter-{i}")
v.off("cut")
