"""A practice box kept as a virtual machine (`vm:` in its record, a multipass VM), stopped between
rehearsals: its state read, and the machine started and stopped. `vm: NAME` is a VM on the hub;
`vm: {name: NAME, host: [user@]HOST}` is one on another machine the hub reaches over ssh (a Windows
host with OpenSSH, multipass and Tailscale will do: the multipass commands are the same there)."""
from __future__ import annotations

import json
import re

from .transport import run_local

VM_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
HOST_RE = re.compile(r"(?:[A-Za-z0-9_][A-Za-z0-9._-]*@)?[A-Za-z0-9][A-Za-z0-9.-]*")   # never starts with "-" (an ssh option)
OFF_STATES = ("Stopped",)                         # suspended is not off: a run inside a suspended VM is frozen, not ended


def vm_of(box: dict) -> str:
    v = box.get("vm")
    return str((v.get("name") if isinstance(v, dict) else v) or "")


def vm_host(box: dict) -> str:
    """The machine the VM runs on, as the hub reaches it over ssh; "" for the hub itself."""
    v = box.get("vm")
    return str(v.get("host") or "") if isinstance(v, dict) else ""


def where(box: dict) -> str:
    return f"on {vm_host(box)}" if vm_host(box) else "on the hub"


def _multipass(box: dict, *args: str) -> tuple[int, str]:
    """multipass on the VM's machine, bounded in time (a hung call must not hold the nightly check)."""
    argv = ["multipass", *args]
    if vm_host(box):
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", vm_host(box), *argv]
    rc, out, _ = run_local(["timeout", "300" if args[:1] in (("start",), ("stop",)) else "60", *argv])
    return rc, out


def vm_state(box: dict) -> str:
    """Running, Stopped, Suspended, Starting...; "" when it cannot be told (the VM's host not reached)."""
    name = vm_of(box)
    if not name:
        return ""
    rc, out = _multipass(box, "info", "--format", "json", name)
    if rc != 0:
        return ""
    try:
        return str(json.loads(out)["info"][name]["state"])
    except (ValueError, KeyError, TypeError):
        return ""


def vm_power(box: dict, on: bool) -> bool:
    return _multipass(box, "start" if on else "stop", vm_of(box))[0] == 0


def valid(v) -> str | None:
    """Why a record's vm: is not one, or None."""
    name, host = (v.get("name"), v.get("host")) if isinstance(v, dict) else (v, None)
    if isinstance(v, dict) and set(v) - {"name", "host"}:
        return f"vm takes name and host, not {', '.join(sorted(set(v) - {'name', 'host'}))}"
    if not VM_RE.fullmatch(str(name or "")):
        return f"vm {name!r} is not a VM's name"
    if host is not None and not HOST_RE.fullmatch(str(host)):
        return f"vm host {host!r} is not a host the hub reaches over ssh ([user@]name)"
    return None
