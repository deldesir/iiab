"""Holds /var/lib/dpkg/lock-frontend and /var/lib/dpkg/lock for the given
number of seconds, with fcntl locks, as apt and dpkg take them."""
import fcntl
import sys
import time

files = [open(p, "a") for p in ("/var/lib/dpkg/lock-frontend", "/var/lib/dpkg/lock")]
for f in files:
    fcntl.lockf(f, fcntl.LOCK_EX)
print(time.strftime("%H:%M:%S"), "dpkg locks taken, held for", sys.argv[1], "seconds", flush=True)
time.sleep(float(sys.argv[1]))
print(time.strftime("%H:%M:%S"), "dpkg locks released", flush=True)
