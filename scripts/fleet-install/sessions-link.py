#!/usr/bin/env python3
"""Give the assistant's sessions on the observer a narrow key to the task console.

Makes a user `fleet-sessions` in the task console, a task runner in the Fleet project and a
member of nothing else, issues it one API token, and hands the token with the console's
address to the observer as /etc/iiab/fleet-sessions.json (0600), beside the `fleet-task`
program that uses it. With that key a session on the observer can start the Fleet project's
tasks (a check, a rollout, a role run, the tool's own update) and change nothing else: no
project of the page's, no template, no user (the task console lets any of its users read
the user list; that is the console's own rule). `--off` expires the key and removes the file.

Credentials come from /etc/iiab/fleet.conf; the observer is the inventory's box of role
observer. No secret is printed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("console_link", HERE / "console-link.py")
console_link = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(console_link)
Api, read_conf, named, expire_tokens, nearest = console_link.Api, console_link.read_conf, console_link.named, console_link.expire_tokens, console_link.nearest

INVENTORY = Path(os.environ.get("FLEET_INVENTORY", "/etc/iiab/fleet.yml"))
USER, ROLE, PROJECT = "fleet-sessions", "task_runner", "Fleet"
KEY_FILE, TASK_PROGRAM = "/etc/iiab/fleet-sessions.json", "/usr/local/sbin/fleet-task"


def observer() -> dict:
    import yaml
    inv = yaml.safe_load(INVENTORY.read_text()) or {}
    box = next((b for b in inv.get("boxes") or [] if b.get("role") == "observer"), None)
    if not box:
        raise SystemExit("the inventory names no box of role observer")
    return box


def ensure_user(admin: Api, password: str) -> int:
    found = [u for u in admin.call("GET", "/users") or [] if u.get("username") == USER]
    if found and found[0].get("admin"):
        raise SystemExit(f"the task console's user {USER} is an administrator: that is not this script's doing")
    if found:
        uid = int(found[0]["id"])
        admin.call("POST", f"/users/{uid}/password", {"password": password})
        return uid
    made = admin.call("POST", "/users", {"name": "Fleet sessions", "username": USER, "email": f"{USER}@localhost", "password": password,
                                         "admin": False, "alert": False, "external": False})
    return int(made["id"])


def ensure_member(admin: Api, pid: int, uid: int) -> str:
    now = [u for u in admin.call("GET", f"/project/{pid}/users") or [] if int(u.get("id") or 0) == uid]
    if not now:
        admin.call("POST", f"/project/{pid}/users", {"user_id": uid, "role": ROLE})
        return "added"
    if now[0].get("role") != ROLE:
        admin.call("PUT", f"/project/{pid}/users/{uid}", {"role": ROLE})
        return f"role set from {now[0].get('role')}"
    return "as it was"


def hand_over(box: dict, key: dict) -> None:
    """The key file and the program, to the observer, over the hub's own ssh."""
    host = box.get("host") or (box.get("reach") or {}).get("ssh")
    user = box.get("ssh_user") or "root"
    with tempfile.NamedTemporaryFile("w", delete=False, prefix="fleet-sessions-", suffix=".json") as fh:
        os.chmod(fh.name, 0o600)
        json.dump(key, fh)
    try:
        subprocess.run(["scp", "-q", "-o", "BatchMode=yes", fh.name, f"{user}@{host}:{KEY_FILE}"], check=True)
        subprocess.run(["scp", "-q", "-o", "BatchMode=yes", str(HERE / "fleet-task"), f"{user}@{host}:{TASK_PROGRAM}"], check=True)
        subprocess.run(["ssh", "-o", "BatchMode=yes", f"{user}@{host}", f"chmod 0600 {KEY_FILE} && chmod 0755 {TASK_PROGRAM}"], check=True)
    finally:
        os.unlink(fh.name)


def take_back(box: dict) -> None:
    host = box.get("host") or (box.get("reach") or {}).get("ssh")
    user = box.get("ssh_user") or "root"
    subprocess.run(["ssh", "-o", "BatchMode=yes", f"{user}@{host}", f"rm -f {KEY_FILE}"], check=True)


def main(argv: list[str]) -> int:
    off = "--off" in argv
    conf = read_conf()
    base = conf["SEMAPHORE_URL"].rstrip("/")
    who = "SCRIPTS" if conf.get("SEMAPHORE_SCRIPTS_USER") else "ADMIN"
    admin = Api(base).login(conf[f"SEMAPHORE_{who}_USER"], conf[f"SEMAPHORE_{who}_PASSWORD"])
    fleet = named(admin, "/projects", PROJECT)
    if not fleet:
        raise SystemExit(f"the task console has no {PROJECT} project: run semaphore-seed.py first")
    pid = int(fleet["id"])
    box = observer()
    password = secrets.token_urlsafe(32)
    uid = ensure_user(admin, password)
    me = Api(base).login(USER, password)
    if off:
        n = expire_tokens(me)
        take_back(box)
        print(f"the sessions' key is taken away: {n} token(s) expired, {KEY_FILE} removed from {box['id']}")
        return 0
    print(f"the task console's user {USER}: in the {PROJECT} project, {ensure_member(admin, pid, uid)}, as {ROLE}")
    for other in admin.call("GET", "/projects") or []:
        if int(other["id"]) != pid and any(int(u.get("id") or 0) == uid for u in admin.call("GET", f"/project/{other['id']}/users") or []):
            admin.call("DELETE", f"/project/{other['id']}/users/{uid}")
            print(f"taken out of the {other.get('name')} project")
    token = (me.call("POST", "/user/tokens", {}) or {}).get("id")
    if not token:
        raise SystemExit("the task console gave no token")
    expire_tokens(me, keep=token)
    sees = sorted(p.get("name") for p in Api(base, token).call("GET", "/projects") or [])
    if sees != [PROJECT]:
        expire_tokens(me)
        raise SystemExit(f"the new key does not see exactly the {PROJECT} project (it sees {len(sees)}): it was expired and nothing was handed over")
    hand_over(box, {"url": base, "token": token, "project": PROJECT})
    print(f"the key and fleet-task handed to {box['id']}: {KEY_FILE} (0600), {TASK_PROGRAM}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
