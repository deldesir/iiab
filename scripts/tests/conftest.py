"""The fleet tool's tests run against a scratch inventory and a fake transport. The environment
below is set before the package is imported (its paths are read at import), and FLEET_NO_NETWORK
makes the real transport refuse everything: a test that forgets the fake cannot reach a box."""
import datetime as dt
import os
import sys
from pathlib import Path

import pytest

_SCRATCH = Path(os.environ.get("PYTEST_FLEET_SCRATCH") or "/tmp/fleet-tool-tests")   # noqa: S108  a per-run scratch tree, replaced below per test
_SCRATCH.mkdir(parents=True, exist_ok=True)
os.environ["FLEET_NO_NETWORK"] = "1"
for k, v in {"FLEET_INVENTORY": "fleet.yml", "FLEET_RELEASES": "releases", "FLEET_STATE": "state", "FLEET_PUSH_CONF": "fleet.conf", "FLEET_CATALOG": "catalog.yml", "FLEET_HUB_BACKUPS": "backups", "FLEET_OFFBOARD_DIR": "offboard",
             "FLEET_VARS_DIR": "vars",
             # the box agent's own paths: a test that forgets to point one elsewhere writes into the scratch tree, never into /etc
             "FLEET_AGENT_CONF": "agent/fleet-agent.conf", "FLEET_AGENT_STATE": "agent/state", "FLEET_LEASE": "agent/fleet-lease.json",
             "FLEET_LEASE_PUB": "agent/fleet-lease.pub", "FLEET_LEASE_CODE": "agent/fleet-lease.code", "FLEET_LEASE_NGINX": "agent/nginx/fleet-lease.conf",
             "FLEET_LEASE_NGINX_IIAB": "agent/nginx/conf.d/fleet-lease.conf", "FLEET_NGINX_SERVER_CONF": "agent/nginx/server.conf",
             "FLEET_IIAB_ENV": "agent/iiab.env", "FLEET_BOX_BACKUPS": "agent/backups", "FLEET_EDITION_STAMP": "agent/fleet-edition",
             "FLEET_EDITION_RUN": "agent/root/edition-run.sh", "FLEET_EDITION_MANIFEST": "agent/root/edition.manifest",
             "FLEET_RELEASE_LOCK": "agent/release.lock", "FLEET_IIAB_CHECKOUT": "agent/iiab"}.items():
    os.environ[k] = str(_SCRATCH / v)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fleet_tool import config, transport  # noqa: E402

INVENTORY = """# scratch inventory for the tests
defaults:
  ssh_user: root
  bench: /home/frappe/frappe-bench
  site: site.local
  timezone: America/Port-au-Prince
  maintenance_window: "20:00-05:00"
  plan: standard
  grace_days: 14
current_release: 2026.10-r1
boxes:
  - id: box-001
    alias: hubby
    host: hub.example.test
    business: Our own hub
    role: hub
    owner: self
    connectivity: public
    canary_rank: 1
    services: [erp]
    local: true
  - id: box-002
    alias: shop
    host: shop.example.test
    business: A customer shop
    role: till
    owner: customer
    connectivity: public
    canary_rank: 2
    services: [erp]
  - id: box-003
    alias: hotel
    host: hotel.example.test
    business: A hotel
    role: customer
    owner: customer
    connectivity: tailnet
    canary_rank: 3
    services: [erp, hospitality]
    reach: {ssh: hotel-tailnet.example.test}
"""

CATALOG = """services:
  erp:
    kind: box
    probes:
      - {path: /erp/api/method/ping, expect: 200}
  hospitality:
    kind: box
    probes:
      - {path: /erp/app/property, expect: 200, critical: false}
"""


class Fake(transport.Real):
    """A transport that answers from a script and raises on anything it was not told about.
    Keyed by the ssh address of a box: a command that reaches a host outside the table is the
    accident the tests exist to catch."""

    def __init__(self, hosts: dict[str, dict]):
        self.hosts = hosts          # ssh address -> {"run": {substring: (rc, out)}, "http": {url: code}, "tls": days}
        self.calls: list[tuple] = []

    def _host(self, box: dict) -> dict:
        addr = (box.get("reach") or {}).get("ssh") or box.get("host")
        if addr not in self.hosts:
            raise RuntimeError(f"fake transport: {addr} is not a test host (refusing to reach it)")
        return self.hosts[addr]

    def run_on(self, box, cmd, timeout=120):
        h = self._host(box)
        self.calls.append(("run_on", box.get("id"), cmd))
        for key, answer in (h.get("run") or {}).items():
            if key in cmd:
                return answer
        return 1, f"fake: no answer scripted for: {cmd[:60]}"

    def run_afresh(self, box, cmd, timeout=120):
        return (*self.run_on(box, cmd, timeout), self._host(box).get("opened_by"))

    def scp_to(self, box, src, dest, mode="0755"):
        self._host(box)
        self.calls.append(("scp_to", box.get("id"), str(src), dest, mode))

    def rsync(self, src, dest, delete=False):
        self.calls.append(("rsync", src, dest, delete))
        return 0, ""

    def http_code(self, url, timeout=20):
        host = url.split("//", 1)[-1].split("/")[0]
        if host not in {k.split("//")[-1].split("/")[0] for k in self.hosts} and host not in self.hosts:
            raise RuntimeError(f"fake transport: {host} is not a test host (refusing to probe it)")
        self.calls.append(("http_code", url))
        for h in self.hosts.values():
            if url in (h.get("http") or {}):
                return h["http"][url]
        return "000"

    def tls_days_left(self, host):
        if host not in self.hosts:
            raise RuntimeError(f"fake transport: {host} is not a test host")
        return self.hosts[host].get("tls")

    def rdap_fetch(self, url):
        return None

    def local_addresses(self):
        return {"localhost", "127.0.0.1"}

    def tailscale_status(self):
        return 1, "", "no tailnet in the tests"

    def run_local(self, argv):
        self.calls.append(("run_local", list(argv)))
        return 0, "", ""


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """A fresh inventory, catalog, state and release directory per test; the paths the package
    read at import are pointed at them."""
    (tmp_path / "fleet.yml").write_text(INVENTORY)
    (tmp_path / "catalog.yml").write_text(CATALOG)
    (tmp_path / "releases").mkdir()
    (tmp_path / "releases" / "2026.10-r1.manifest").write_text("release=2026.10-r1\ncaptured=2026-10-01T00:00:00Z\nfrappe=" + "a" * 40 + "\nerpnext=" + "b" * 40 + "\n")
    (tmp_path / "state").mkdir()
    for host in ("hub.example.test", "shop.example.test", "hotel.example.test"):     # a fresh backup copy per box
        d = tmp_path / "backups" / host / dt.date.today().isoformat()
        d.mkdir(parents=True)
        (d / f"{host}-database.sql.gz").write_bytes(b"")
    monkeypatch.setattr(config, "HUB_BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(config, "OFFBOARD_DIR", tmp_path / "offboard")
    monkeypatch.setattr(config, "INVENTORY", tmp_path / "fleet.yml")
    monkeypatch.setattr(config, "CATALOG", tmp_path / "catalog.yml")
    monkeypatch.setattr(config, "RELEASES", tmp_path / "releases")
    monkeypatch.setattr(config, "STATE", tmp_path / "state")
    monkeypatch.setattr(config, "PUSH_CONF", tmp_path / "fleet.conf")
    monkeypatch.setattr(config, "VARS_DIR", tmp_path / "vars")
    # modules that imported the names bind their own copies: point those too
    import fleet_tool.checks as checks, fleet_tool.deploy as deploy, fleet_tool.editions as editions, fleet_tool.identity as identity, fleet_tool.lifecycle as lifecycle, fleet_tool.releases as releases, fleet_tool.site as site, fleet_tool.state as state, fleet_tool.transport as transport_, fleet_tool.upgrade as upgrade  # noqa: E401
    for mod in (checks, deploy, editions, identity, lifecycle, releases, site, state, transport_, upgrade):
        for name in ("INVENTORY", "CATALOG", "RELEASES", "STATE", "PUSH_CONF", "HUB_BACKUPS", "OFFBOARD_DIR", "VARS_DIR"):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, getattr(config, name))
    return tmp_path


GOOD_PROBE = (0, "\n".join([
    "targets=active active active", "failed_units=0", "failed_list=", "errorlog_rows_today=3", "open_shifts=1", "hotel_business_date=",
    "disk_free_gb=40", "ram_avail_mb=2000", "load1=0.2", "box_backup_age_h=5", "maintenance_mode=0", "uptime_s=900000",
    "reboot_required=0", "kernel_running=6.8.0-1", "kernel_newest=6.8.0-1", "lease=", "root_keys=SHA256:" + "A" * 43 + ",", "root_key_lines=SHA256:" + "A" * 43 + "=,", "other_root_keys=none", "units=",
    "iiab_release=8.3", "content_root=/library", "content_mount=/", "content_free_gb=20",
    "iiab_edition=", "edition_line=", "edition_until=", "edition_commit=", "edition_moving=", "edition_hold=", "iiab_commit=", "python_version=3.12.3", "hardening=",
    "reboot_for=", "os_release=Ubuntu 24.04.5 LTS", "php=php8.3-fpm|8.3.6-0ubuntu0.24.04.15|||active|enabled|1797958800|1797958791|", "security_updates=0", "security_left=0", "security_list_h=20", "auto_update_h=9"]))
HEADS = (0, "frappe=" + "a" * 40 + "\nerpnext=" + "b" * 40)
HOTEL_PROBE = (0, GOOD_PROBE[1].replace("hotel_business_date=", "hotel_business_date=" + dt.date.today().isoformat()))
# A box that carries the distribution without a bench: no targets, the bench's questions unanswered,
# its content on a partition of its own, and the release the distribution records on the box.
IIAB_PROBE = (0, "\n".join([
    "targets=", "failed_units=0", "failed_list=", "errorlog_rows_today=?", "open_shifts=?", "hotel_business_date=",
    "disk_free_gb=120", "ram_avail_mb=1500", "load1=0.1", "box_backup_age_h=?", "maintenance_mode=", "uptime_s=900000",
    "reboot_required=0", "kernel_running=6.8.0-1", "kernel_newest=6.8.0-1", "lease=", "root_keys=SHA256:" + "A" * 43 + ",", "root_key_lines=SHA256:" + "A" * 43 + "=,", "other_root_keys=none",
    "units=active", "iiab_release=8.3", "content_root=/library", "content_mount=/library", "content_free_gb=80",
    "iiab_edition=", "edition_line=", "edition_until=", "edition_commit=", "edition_moving=", "edition_hold=", "iiab_commit=", "python_version=3.12.3", "hardening=",
    "reboot_for=", "os_release=Ubuntu 24.04.5 LTS", "php=none", "security_updates=0", "security_left=0", "security_list_h=20", "auto_update_h=9"]))

BENCH_LESS_BOX = """  - id: box-004
    alias: school
    host: school.example.test
    business: A school
    role: customer
    owner: customer
    platform: iiab
    connectivity: public
    canary_rank: 4
    services: [library]
"""

BENCH_LESS_SERVICE = """  library:
    kind: box
    units: [kiwix-serve]
    probes:
      - {path: /kiwix/, expect: 200}
"""


@pytest.fixture
def fake(monkeypatch):
    """The fake transport knowing the two remote test boxes and the local hub; installed as the backend."""
    f = Fake({
        "shop.example.test": {"run": {"rev-parse HEAD": HEADS, "targets=": GOOD_PROBE}, "http": {"https://shop.example.test/erp/api/method/ping": "200"}, "tls": 60},
        "hotel-tailnet.example.test": {"run": {"rev-parse HEAD": HEADS, "targets=": HOTEL_PROBE}, "http": {"http://hotel-tailnet.example.test/erp/api/method/ping": "200", "http://hotel-tailnet.example.test/erp/app/property": "200"}},
        "hub.example.test": {"run": {"rev-parse HEAD": HEADS, "targets=": GOOD_PROBE}, "http": {"https://hub.example.test/erp/api/method/ping": "200"}, "tls": 60},
    })
    for h in f.hosts.values():                   # a lease lands under other names, then one command puts it in place
        h["run"]["mv -f /etc/iiab/fleet-lease.pub.new"] = (0, "")
    monkeypatch.setattr(transport, "backend", f)
    return f


@pytest.fixture
def bench_less(scratch, fake):
    """A fourth box, which carries the distribution and no bench: added to the inventory and to the
    catalog (one service with a unit and a probe of its own), and answered by the fake transport —
    which has no apps.txt to give it, as the box has none."""
    (scratch / "fleet.yml").write_text((scratch / "fleet.yml").read_text() + BENCH_LESS_BOX)
    (scratch / "catalog.yml").write_text((scratch / "catalog.yml").read_text() + BENCH_LESS_SERVICE)
    fake.hosts["school.example.test"] = {"run": {"targets=": IIAB_PROBE}, "http": {"https://school.example.test/kiwix/": "200"}, "tls": 90}
    return "box-004"
