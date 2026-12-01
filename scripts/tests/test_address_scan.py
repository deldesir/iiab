"""check-no-addresses.py: public IPv4 addresses are reported; an extra pattern is applied only
when one is supplied, from the environment or from a file."""
import subprocess
import sys
from pathlib import Path

SCAN = Path(__file__).resolve().parents[1] / "check-no-addresses.py"


def scan(target, tmp_path, **env):
    base = {"PATH": "/usr/bin:/bin", "ADDRESS_SCAN_NAMES_FILE": str(tmp_path / "no-such-file")}
    r = subprocess.run([sys.executable, str(SCAN), str(target)], env={**base, **env}, capture_output=True, text=True)
    return r.returncode, r.stdout


def test_addresses_are_reported_and_an_extra_pattern_only_when_supplied(tmp_path):
    d = tmp_path / "files"
    d.mkdir()
    (d / "a.md").write_text("see acme.example for details\nlisten on 127.0.0.1 and 10.0.0.5\n")
    assert scan(d, tmp_path) == (0, "ADDRESS-SCAN-OK\n")                                    # no pattern supplied: only addresses are scanned
    rc, out = scan(d, tmp_path, ADDRESS_SCAN_NAMES=r"acme\.example")
    assert rc == 1 and "a.md:1: extra pattern" in out and "acme" not in out.replace("a.md", "")      # the line is named, the match is not echoed
    names = tmp_path / "names"
    names.write_text("ACME\\.example\n")
    rc, out = scan(d, tmp_path, ADDRESS_SCAN_NAMES_FILE=str(names))
    assert rc == 1 and "extra pattern" in out                                                # from a file, case-insensitive
    assert scan(d, tmp_path, ADDRESS_SCAN_NAMES="   ")[0] == 0                               # an empty pattern is no pattern
    public = ".".join(["203", "0", "113", "9"])                                              # built here so that this file passes the scan itself
    (d / "b.yml").write_text(f"host: {public}\n")
    rc, out = scan(d, tmp_path)
    assert rc == 1 and f"b.yml:1: address {public}" in out
