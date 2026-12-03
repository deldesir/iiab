#!/usr/bin/env python3
"""Seed Semaphore UI with the Fleet project: local repository (the iiab scripts), a local
inventory, one template per runbook wrapper with survey variables (env target). Idempotent by
name: a template that exists is brought to what this file says, so the console follows the code.
The questions that name a box are lists built from the fleet inventory, each entry showing the
box's id, its alias and its business, so a box is told apart by whichever of the three one knows.
`install-fleet.sh` runs this seed, so the lists follow the inventory at every update of the tool;
run it by hand after `fleet onboard`, `fleet rename` or a retirement. Credentials from
/etc/iiab/fleet.conf; nothing secret is printed. It works in its sign-in session and creates no
API token. `--expire-tokens` also expires the API tokens of the account it signs in with."""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml

CONF = Path(os.environ.get("FLEET_CONF", "/etc/iiab/fleet.conf"))
INVENTORY = Path(os.environ.get("FLEET_INVENTORY", "/etc/iiab/fleet.yml"))
REPO_PATH = "/opt/iiab/iiab"


def read_conf(path: Path = CONF) -> dict:
    conf = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, _, v = line.partition("=")
            conf[k.strip()] = v.strip()
    return conf


def read_inventory(path: Path = INVENTORY) -> dict:
    """The fleet inventory as written (no defaults applied); empty before the first box is onboarded."""
    if not path.exists():
        return {"boxes": []}
    inv = yaml.safe_load(path.read_text()) or {}
    inv.setdefault("boxes", [])
    return inv


def catalog_path() -> Path:
    """Where the fleet tool reads the catalog on this hub, in the same order as the tool itself:
    FLEET_CATALOG, else an installed copy under /etc/iiab, else the repository's file."""
    if os.environ.get("FLEET_CATALOG"):
        return Path(os.environ["FLEET_CATALOG"])
    etc = Path("/etc/iiab/fleet-catalog.yml")
    return etc if etc.exists() else Path(REPO_PATH) / "scripts" / "fleet-catalog.yml"


def read_catalog(path: Path | None = None) -> dict:
    """The service catalog the tool reads; empty when absent."""
    path = path or catalog_path()
    if not path.exists():
        return {"services": {}}
    cat = yaml.safe_load(path.read_text()) or {}
    cat.setdefault("services", {})
    return cat


def service_choices(cat: dict) -> list:
    """The services `fleet apps` can switch (the catalog rows that carry switches), as a list for
    the console's form: id, title and maturity on each entry."""
    rows = sorted((k, v) for k, v in cat.get("services", {}).items() if isinstance(v, dict) and v.get("switches"))
    return [{"name": f"{k} · {v.get('title', k)} ({v.get('maturity', '?')})", "value": k} for k, v in rows]


class Api:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.cookie = None
        self.token = None

    def call(self, method, path, body=None, raw=False):
        req = urllib.request.Request(self.base + "/api" + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "Accept": "application/json"})
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        elif self.cookie:
            req.add_header("Cookie", self.cookie)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if r.headers.get("Set-Cookie"):
                    self.cookie = r.headers["Set-Cookie"].split(";")[0]
                data = r.read()
                return json.loads(data) if data and not raw else data
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:200]
            raise SystemExit(f"{method} {path} -> {e.code}: {body}") from e


def box_choices(inv: dict) -> list:
    """One entry per box of the inventory, in id order: the id, the alias and the business on the
    label, the id as the value the task receives. A box that is not active says so on its label."""
    out = []
    for b in sorted(inv.get("boxes") or [], key=lambda b: str(b.get("id", ""))):
        label = f"{b['id']} · {b.get('alias') or b['id']} ({b.get('business') or 'no business recorded'})"
        if b.get("status", "active") != "active":
            label += f" — {b['status']}"
        out.append({"name": label, "value": b["id"]})
    return out


def hub_choice(inv: dict) -> dict:
    """The hub as a task's target: its own inventory entry when it has one, the word the tool
    understands otherwise."""
    hub = next((b for b in inv.get("boxes") or [] if b.get("role") == "hub"), None)
    if hub:
        return next(c for c in box_choices(inv) if c["value"] == hub["id"])
    return {"name": "hub (this machine)", "value": "hub"}


def sv(name, title, desc="", required=False, default="", choices=None):
    d = {"name": name, "title": title, "description": desc, "required": required, "type": "", "target": "env"}
    if choices is not None:
        d["type"], d["values"] = "enum", [dict(c) for c in choices]
    if default:
        d["default_value"] = default
    return d


def templates(inv: dict, cat: dict | None = None) -> list:
    """The templates, with the box questions as lists built from the inventory and the service
    question as a list built from the catalog (the rows `fleet apps` can switch)."""
    boxes = box_choices(inv)
    hub = hub_choice(inv)
    services = service_choices(cat or {"services": {}})
    with_hub = boxes if any(c["value"] == hub["value"] for c in boxes) else [hub] + boxes
    every = {"name": "every box, in canary order", "value": ""}
    all_remote = {"name": "every remote box, each inside its window", "value": "all"}

    def box_or_every():
        return sv("BOX", "Box", "one box, or every box", choices=[every] + boxes)

    def one_box():
        return sv("BOX", "Box", required=True, choices=boxes)

    def from_hub(title):
        return sv("BOX", title, required=True, default=hub["value"], choices=with_hub)

    return [
        ("Fleet · check", "check.sh", "Health check (OK/WARN/CRIT/STALE per box), pushed to the fleet site and the monitors", [box_or_every()]),
        ("Fleet · status", "status.sh", "Last check per box, release, inventory status", []),
        ("Fleet · digest", "digest.sh", "Show the digest; SEND=yes delivers it through the gateway", [sv("SEND", "Send it (yes/no)", default="no")]),
        ("Fleet · preflight", "preflight.sh", "Would every box fast-forward cleanly to the release? Changes nothing", [box_or_every(), sv("RELEASE", "Release id", "empty = current")]),
        ("Fleet · upgrade", "upgrade.sh", "Roll boxes to the release in canary order (stops at the first failure)",
         [box_or_every(), sv("RELEASE", "Release id", "empty = current"), sv("NOW", "Ignore maintenance windows (yes/no)", default="no"),
          sv("ALLOW_DISCARD", "Paths whose local changes may be discarded (regex)")]),
        ("Fleet · manifest capture", "manifest-capture.sh", "Record a release manifest from a box's heads",
         [sv("RELEASE_ID", "Release id (e.g. 2026.11-r9)", required=True), from_hub("From box"), sv("NOTES", "Notes"), sv("SET_CURRENT", "Make it current (yes/no)", default="yes")]),
        ("Fleet · suspend", "suspend.sh", "Pause a customer box: read-only, nothing can be saved (after the contract's grace period)", [one_box(), sv("REASON", "Reason (logged)")]),
        ("Fleet · resume", "resume.sh", "Lift the pause of a box", [one_box()]),
        ("Fleet · monitor seed", "kuma-seed.sh", "Re-seed Uptime Kuma (adds what is missing)", []),
        ("Fleet · push", "push.sh", "Mirror inventory, catalog, checks and releases into the fleet site", []),
        ("Fleet · reboot", "reboot.sh", "Reboot a box (or every remote box) inside its maintenance window; NOW=yes overrides",
         [sv("BOX", "Box", required=True, choices=[all_remote] + boxes), sv("NOW", "Ignore the window (yes/no)", default="no")]),
        ("Fleet · backup pull", "backup-pull.sh", "Mirror the observer's backup copies onto this hub", []),
        ("Fleet · update tool", "update-tool.sh", "Bring the hub's install checkout to master and install the fleet tool from it", []),
        ("Fleet · update console", "update-console.sh", "Bring the fleet site's app to main, clear its cache and restart the site; MIGRATE=yes runs its migrations",
         [sv("MIGRATE", "Run the site's migrations (yes/no)", default="no")]),
        ("IIAB · run role", "runrole.sh", "Run an IIAB Ansible role on a box through the box's own runrole (reads that box's local_vars.yml)",
         [from_hub("Box"), sv("ROLE", "Role name (e.g. erpnext, rapidpro, ai-gateway)", required=True), sv("TAGS", "Tags (optional, comma-separated)"),
          sv("VARS", "Variables for this run (optional, JSON)", 'a mapping, e.g. {"ai_update_accept_migrations": true}; kept with the run\'s record')]),
        ("Fleet · app on a box", "apps.sh", "Switch a catalog service on or off on a box: its switches into the box's local vars, its role run, the inventory's list updated; off keeps the data",
         [one_box(), sv("SERVICE", "Service", "a catalog row fleet apps can switch", required=True, choices=services),
          sv("ACTION", "Action", required=True, default="enable", choices=[{"name": "enable", "value": "enable"}, {"name": "disable (units stopped, data kept)", "value": "disable"}]),
          sv("ANYWAY", "A service offered case by case, with the owner's word (yes/no)", default="no")]),
    ]


def ensure(api, path, name, body, key="name"):
    items = api.call("GET", path) or []
    for it in items:
        if it.get(key) == name:
            return it
    return api.call("POST", path, body)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    conf = read_conf()
    api = Api(conf["SEMAPHORE_URL"])
    # the scripts' own account when the install made one, so the operator's account may carry a second factor
    who = "SCRIPTS" if conf.get("SEMAPHORE_SCRIPTS_USER") else "ADMIN"
    api.call("POST", "/auth/login", {"auth": conf[f"SEMAPHORE_{who}_USER"], "password": conf[f"SEMAPHORE_{who}_PASSWORD"]}, raw=True)

    projects = api.call("GET", "/projects")
    proj = next((p for p in projects if p["name"] == "Fleet"), None) or api.call("POST", "/projects", {"name": "Fleet", "alert": False, "max_parallel_tasks": 1})
    pid = proj["id"]
    print("project Fleet:", pid)
    P = f"/project/{pid}"

    key = ensure(api, f"{P}/keys", "none", {"name": "none", "type": "none", "project_id": pid})
    repo = ensure(api, f"{P}/repositories", "iiab scripts (local)", {"name": "iiab scripts (local)", "project_id": pid, "git_url": REPO_PATH, "git_branch": "master", "ssh_key_id": key["id"]})
    inv = ensure(api, f"{P}/inventory", "hub (local)", {"name": "hub (local)", "project_id": pid, "type": "static", "inventory": "[hub]\nlocalhost ansible_connection=local\n", "ssh_key_id": key["id"]})
    env = ensure(api, f"{P}/environment", "default", {"name": "default", "project_id": pid, "json": "{}", "env": "{}"})
    print("repo/inventory/environment:", repo["id"], inv["id"], env["id"])

    fleet = read_inventory()
    cat = read_catalog()
    print(f"box lists: {len(fleet['boxes'])} box(es) from {INVENTORY}; service list: {len(service_choices(cat))} switchable row(s) from {catalog_path()}")
    existing = {t["name"]: t for t in (api.call("GET", f"{P}/templates") or [])}
    for name, script, desc, vars_ in templates(fleet, cat):
        body = {"project_id": pid, "inventory_id": inv["id"], "repository_id": repo["id"], "environment_id": env["id"],
                "name": name, "playbook": f"scripts/fleet-tasks/{script}", "app": "bash", "type": "", "arguments": "[]",
                "description": desc, "survey_vars": vars_, "allow_override_args_in_task": False, "suppress_success_alerts": True}
        if name in existing:
            body["id"] = existing[name]["id"]
            api.call("PUT", f"{P}/templates/{existing[name]['id']}", body, raw=True)
            print("template updated:", name)
        else:
            api.call("POST", f"{P}/templates", body)
            print("template created:", name)
    if "--expire-tokens" in argv:
        gone = 0
        for t in api.call("GET", "/user/tokens") or []:
            if not t.get("expired"):                    # a token is listed, and expired, by the first characters of its id
                api.call("DELETE", f"/user/tokens/{str(t.get('id'))[:8]}", raw=True)
                gone += 1
        print(f"API tokens expired: {gone}")
    api.call("POST", "/auth/logout", {}, raw=True)
    print(f"SEMAPHORE-SEED-OK {api.base}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
