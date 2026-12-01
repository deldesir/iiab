#!/usr/bin/env python3
"""Scan files for public IPv4 addresses, and for any extra pattern supplied at run time.
Private ranges, loopback, netmasks, the CGNAT range, two public resolvers used as examples and
version-like tokens are not reported.

An extra regular expression may be given in the environment (ADDRESS_SCAN_NAMES) or in a file
(ADDRESS_SCAN_NAMES_FILE, default /etc/iiab/address-scan.names). With neither, only addresses
are scanned.

    check-no-addresses.py ROLE... (role names) and DIR/FILE...   exit 1 with the lines found
"""
import os, re, sys
from pathlib import Path

IPV4 = re.compile(r"(?<![\w.-])(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?![\w.])")
ALLOWED = re.compile(r"^(127\.|0\.0\.0\.0$|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.|255\.|100\.64\.0\.0$|8\.8\.8\.8$|1\.1\.1\.1$)")


def extra_pattern():
    text = os.environ.get("ADDRESS_SCAN_NAMES", "").strip()
    if not text:
        try:
            text = Path(os.environ.get("ADDRESS_SCAN_NAMES_FILE", "/etc/iiab/address-scan.names")).read_text().strip()
        except OSError:
            text = ""
    return re.compile(text, re.I) if text else None


NAMES = extra_pattern()
SUFFIXES = {".yml", ".yaml", ".j2", ".md", ".sh", ".txt", ".conf", ".py", ".service", ".timer", ".json"}
SKIP = ("demo-hotel-seed.py",)   # fictional guests with phone-shaped numbers

def files(args):
    for a in args:
        p = Path(a)
        if not p.exists():
            p = Path("roles") / a
        if p.is_file():
            yield p
        else:
            for f in p.rglob("*"):
                if f.is_file() and (f.suffix in SUFFIXES or f.name in ("fleet", "fleet-agent", "fleet-kuma-seed", "fleet-hub-watchdog", "fleet-mirror")):
                    yield f

bad = []
for f in files(sys.argv[1:]):
    if f.name in SKIP:
        continue
    try:
        text = f.read_text(errors="replace")
    except OSError:
        continue
    for n, line in enumerate(text.splitlines(), 1):
        if re.search(r"firmware|version", line, re.I):   # dotted version numbers look like addresses
            continue
        for m in IPV4.finditer(line):
            if all(int(x) <= 255 for x in m.groups()) and not ALLOWED.match(m.group(0)):
                bad.append(f"{f}:{n}: address {m.group(0)}")
        if NAMES and NAMES.search(line):
            bad.append(f"{f}:{n}: extra pattern")
for b in bad:
    print(b)
print("ADDRESS-SCAN-" + ("FAIL" if bad else "OK"))
sys.exit(1 if bad else 0)
