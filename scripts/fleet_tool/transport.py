"""The one way the tool leaves this machine: ssh and scp to a box, rsync, curl, a TLS handshake, an
RDAP lookup, the tailnet client, a local program. Everything else in the package calls these
module-level functions, which hand over to `backend`. The tests replace `backend` with a fake
that answers from a script and raises on any host it was not given; the real backend refuses to
run at all while FLEET_NO_NETWORK is set, so a test that forgot the fake cannot reach a box."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import socket
import ssl
import subprocess
import time
import urllib.request
from pathlib import Path

from .config import STATE


def ssh_options() -> list[str]:
    """The options of every ssh, scp and rsync session to a box: no prompts, a short connect
    timeout, and one multiplexed connection per box kept open for a minute, so the four to six
    sessions a check opens on a box share one TCP connection and one key exchange instead of
    paying for each (the control sockets live under the state directory, root only)."""
    sockets = STATE / "ssh"
    sockets.mkdir(parents=True, exist_ok=True, mode=0o700)
    return ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
            "-o", "ControlMaster=auto", "-o", f"ControlPath={sockets}/%C", "-o", "ControlPersist=60"]


CHATTER = ("debug1: ", "OpenSSH_", "Authenticated to ", "Transferred: ", "Bytes per second: ")       # what `ssh -v` says of itself


class Real:
    """What the hub does for real."""

    def _guard(self, what: str) -> None:
        if os.environ.get("FLEET_NO_NETWORK"):
            raise RuntimeError(f"fleet: {what} refused: FLEET_NO_NETWORK is set (a test without the fake transport)")

    def run_on(self, box: dict, cmd: str, timeout: int = 120) -> tuple[int, str]:
        return self._run(box, cmd, timeout, [])[:2]

    def run_afresh(self, box: dict, cmd: str, timeout: int = 120) -> tuple[int, str, str | None]:
        """No open connection and no key of an agent, only what lies on this machine; and the fingerprint of the key that let it in."""
        return self._run(box, cmd, timeout, ["-v", "-o", "ControlPath=none", "-o", "IdentityAgent=none"])

    def _run(self, box: dict, cmd: str, timeout: int, first: list[str]) -> tuple[int, str, str | None]:
        self._guard(f"ssh to {box.get('id') or box.get('reach', {}).get('ssh')}")
        if box.get("local"):
            argv = ["bash", "-c", cmd]
        else:
            argv = ["ssh", *first, *ssh_options(), f"{box['ssh_user']}@{box['reach']['ssh']}", cmd]     # ssh takes the first value it is given
        for attempt in (1, 2):
            try:
                p = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout)     # a comment in another alphabet stops nothing
            except subprocess.TimeoutExpired:
                return 124, "timeout", None
            if p.returncode == 255 and not box.get("local") and attempt == 1 and "Permission denied" not in p.stderr:     # refused is an answer, and sshd bars an address that insists
                time.sleep(3)   # ssh itself failed (a blip, a key exchange, a busy sshd): one more try
                continue
            break
        let_in = re.findall(r"^debug1: Server accepts key: .*(SHA256:[A-Za-z0-9+/]+)", p.stderr, re.M) if first and not box.get("local") else []
        said = "\n".join(ln for ln in p.stderr.split("\n") if not ln.startswith(CHATTER)) if first else p.stderr
        # a success returns stdout alone: an ssh warning on stderr must never end up in parsed output
        return p.returncode, (p.stdout if p.returncode == 0 else p.stdout + said).strip(), let_in[-1] if let_in else None

    def scp_to(self, box: dict, src: Path, dest: str, mode: str = "0755") -> None:
        self._guard(f"scp to {box.get('id')}")
        if box.get("local"):
            subprocess.run(["install", "-m", mode, str(src), dest], check=True)
        else:
            subprocess.run(["scp", "-q", *ssh_options(), str(src), f"{box['ssh_user']}@{box['reach']['ssh']}:{dest}"], check=True)
            self.run_on(box, f"chmod {mode} {shlex.quote(dest)}")

    def rsync(self, src: str, dest: str, delete: bool = False) -> tuple[int, str]:
        """rsync over ssh (or locally); (rc, stderr)."""
        self._guard(f"rsync from {src}")
        argv = ["rsync", "-a"] + (["--delete"] if delete else []) + ["-e", shlex.join(["ssh", *ssh_options()]), src, dest]
        r = subprocess.run(argv, capture_output=True, text=True)
        return r.returncode, r.stderr.strip()

    def http_code(self, url: str, timeout: int = 20) -> str:
        self._guard(f"http to {url}")
        try:
            return subprocess.run(["curl", "-s", "-o", "/dev/null", "-m", str(timeout), "-w", "%{http_code}", "-L", url],
                                  capture_output=True, text=True, timeout=timeout + 5).stdout.strip() or "000"
        except subprocess.TimeoutExpired:
            return "000"

    def tls_days_left(self, host: str) -> int | None:
        self._guard(f"tls handshake with {host}")
        try:
            ctx = ssl.create_default_context()
            with socket.create_connection((host, 443), timeout=10) as s, ctx.wrap_socket(s, server_hostname=host) as ss:
                cert = ss.getpeercert()
            exp = dt.datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=dt.timezone.utc)
            return (exp - dt.datetime.now(dt.timezone.utc)).days
        except Exception:
            return None

    def rdap_fetch(self, url: str) -> dict | None:
        """One RDAP document, or None when that registry server does not answer."""
        self._guard(f"rdap lookup at {url}")
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/rdap+json", "User-Agent": "fleet-check"})
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.load(r)
        except Exception:
            return None

    def local_addresses(self) -> set[str]:
        """Names and addresses this machine answers to (its tailnet address included)."""
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
        return set(out) | {socket.gethostname(), socket.getfqdn(), "localhost", "127.0.0.1"}

    def tailscale_status(self) -> tuple[int, str, str]:
        self._guard("tailscale status")
        r = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def run_local(self, argv: list[str]) -> tuple[int, str, str]:
        """A program on this machine (the monitor seeder, systemctl); (rc, stdout, stderr)."""
        self._guard(f"local program {argv[0]}")
        r = subprocess.run(argv, capture_output=True, text=True, check=False)
        return r.returncode, r.stdout, r.stderr


backend = Real()


def run_on(box: dict, cmd: str, timeout: int = 120) -> tuple[int, str]:
    return backend.run_on(box, cmd, timeout)


def run_afresh(box: dict, cmd: str, timeout: int = 120) -> tuple[int, str, str | None]:
    """As run_on, with a sign-in of its own, and the fingerprint of the key that opened the box (None for this machine, or when it is
    not known): a connection still open from a minute ago hides a key that opens nothing any more, and so does an agent's key."""
    return backend.run_afresh(box, cmd, timeout)


def scp_to(box: dict, src: Path, dest: str, mode: str = "0755") -> None:
    backend.scp_to(box, src, dest, mode)


def rsync(src: str, dest: str, delete: bool = False) -> tuple[int, str]:
    return backend.rsync(src, dest, delete)


def http_code(url: str, timeout: int = 20) -> str:
    return backend.http_code(url, timeout)


def tls_days_left(host: str) -> int | None:
    return backend.tls_days_left(host)


def rdap_fetch(url: str) -> dict | None:
    return backend.rdap_fetch(url)


def local_addresses() -> set[str]:
    return backend.local_addresses()


def tailscale_status() -> tuple[int, str, str]:
    return backend.tailscale_status()


def run_local(argv: list[str]) -> tuple[int, str, str]:
    return backend.run_local(argv)


def bench(box: dict, args: str) -> str:
    """The shell line that runs a bench command as the bench user on a box."""
    return f"sudo -u frappe -H bash -lc {shlex.quote(f'cd {box['bench']} && bench {args}')}"


def box_http_code(box: dict, url: str, timeout: int = 20) -> str:
    """HTTP status as the box itself sees it: for services that only listen on its loopback (the
    hub-kind probes), which the machine running the check cannot reach when the hub and the box that carries the service are different machines."""
    rc, out = run_on(box, f"curl -s -o /dev/null -m {timeout} -w '%{{http_code}}' -L {shlex.quote(url)}", timeout=timeout + 15)
    code = out.strip()[-3:]
    return code if rc == 0 and code.isdigit() else "000"


IIAB_CHECKOUT = "/opt/iiab/iiab"


def refresh_checkout(box: dict) -> tuple[bool, str]:
    """A box runs its roles from its own IIAB checkout, so before a run the checkout is brought to
    the published master, fast-forward only. A checkout with local changes, on another branch or
    unable to fast-forward is left as it is and the run stops: a role never runs from
    a checkout that is behind or modified. A box that runs an edition of the distribution (its
    checkout on the branch fleet-edition, D-035), or installed at an edition's tag (a detached
    checkout), is not moved: its roles run from where it stands, and only `fleet upgrade` moves it. A shop on
    either is refused, as before editions."""
    from .config import is_frappe
    edition = "" if is_frappe(box) else (
        "case \"$(git rev-parse --abbrev-ref HEAD)\" in fleet-edition|HEAD) echo IIAB-EDITION $(git rev-parse --short HEAD)"
        " $(grep -m1 '^EDITION=' /etc/iiab/fleet-edition 2>/dev/null | cut -d= -f2-); exit 0;; esac; ")
    cmd = (f"cd {IIAB_CHECKOUT} && git status --porcelain --untracked-files=no | grep -q . && echo IIAB-DIRTY && exit 1; "
           + edition +
           "[ \"$(git rev-parse --abbrev-ref HEAD)\" = master ] || { echo IIAB-BRANCH $(git rev-parse --abbrev-ref HEAD); exit 1; }; "
           "git fetch -q origin master && git merge -q --ff-only origin/master && echo IIAB-OK $(git rev-parse --short HEAD)")
    rc, out = run_on(box, cmd, timeout=300)
    last = (out.strip().splitlines() or [""])[-1]
    if rc == 0 and last.startswith("IIAB-EDITION"):
        parts = last.split()
        return True, f"IIAB checkout at {parts[1] if len(parts) > 1 else '?'}, the box's edition {parts[2] if len(parts) > 2 else '(unrecorded)'}: the roles run from it, not from master"
    if rc != 0 or not last.startswith("IIAB-OK"):
        return False, f"the IIAB checkout on the box was not brought to master ({last or f'rc={rc}'}): fix it there first"
    return True, f"IIAB checkout at {last.split()[-1]}"


RELEASE_LOCK = "/run/lock/bench-release.lock"


def release_run_on(box: dict) -> bool:
    """Whether a release run holds the box at this moment. bench-upgrade.sh keeps this lock from
    its first step to its verdict; a restart of the machine, or of its web service, in the
    middle leaves a bench half upgraded with its services back up. A box that does not answer
    reads as free: the command that follows fails on it by itself."""
    _, out = run_on(box, f"flock -n {RELEASE_LOCK} true 2>/dev/null && echo lock-free || echo lock-held", timeout=30)
    return "lock-held" in out
