"""What the screen shows when the computer starts from the stick, with nothing added."""
import os, time
from vm import *
os.chdir(WS)
sh("cp --sparse=always base.raw disk.raw; cp base-vars.fd vars.fd; rm base.raw")
v = VM("pics", "disk.raw", iso="live.iso")
for t in (6, 10, 20, 40, 60, 90, 120):
    time.sleep(max(0, t - (time.time() - v.t0))); v.shot(f"stick-{t:03d}")
v.mon("sendkey alt-f4"); time.sleep(6); v.shot("stick-closed")
v.mon("sendkey ctrl-alt-t"); time.sleep(12); v.shot("stick-terminal")
v.type("sudo -i"); time.sleep(3); v.type("lsblk -o name,size,fstype"); time.sleep(3); v.shot("stick-typed")
v.type("systemctl mask --runtime sleep.target suspend.target"); time.sleep(4); v.shot("stick-masked")
v.off("cut")
