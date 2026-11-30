#!/usr/bin/env python3
"""Give the fleet site's console its key to the task console.

The console's buttons (the fleet_ops app, /fleet on the fleet site) start the same Semaphore
tasks an operator starts by hand. This makes, or re-keys, one Semaphore user that may RUN the
Fleet project's tasks and nothing else (role task_runner: no template, key or inventory can be
written with it), and writes its API token and the task console's address into the fleet
site's own configuration, where the app reads them (fleet_tasks_url, fleet_tasks_token).

Run as root on the hub. Idempotent: each run sets a fresh password that nobody keeps, issues a
fresh token and expires that user's older ones. Credentials come from /etc/iiab/fleet.conf; no
secret is printed. `--off` takes the key away again: the user's tokens are expired and the
two settings removed, and the buttons then say they are not connected."""
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path

CONF = Path(os.environ.get("FLEET_CONF", "/etc/iiab/fleet.conf"))
BENCH = Path(os.environ.get("BENCH", "/home/frappe/frappe-bench"))
PROJECT, USER, ROLE = "Fleet", "fleet-console", "task_runner"
KEYS = ("fleet_tasks_url", "fleet_tasks_token")


def read_conf(path: Path = CONF) -> dict:
    conf = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, _, v = line.partition("=")
            conf[k.strip()] = v.strip()
    return conf


class Api:
    """One signed-in conversation with the task console: a session cookie after `login`, or a token."""

    def __init__(self, base: str, token: str | None = None):
        self.base, self.token, self.cookie = base.rstrip("/"), token, None

    def call(self, method: str, path: str, body: dict | None = None, ok: tuple = ()):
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
        except urllib.error.HTTPError as e:
            if e.code in ok:
                return None
            raise SystemExit(f"the task console answered {e.code} to {method} {path}") from None   # never the body: it may repeat what was sent
        try:
            return json.loads(data) if data else None
        except ValueError:
            return None

    def login(self, user: str, password: str) -> "Api":
        self.call("POST", "/auth/login", {"auth": user, "password": password})
        return self


def ensure_user(admin: Api, password: str) -> int:
    """The console's user, made if absent, never an administrator, with the password given."""
    found = [u for u in admin.call("GET", "/users") or [] if u.get("username") == USER]
    if found and found[0].get("admin"):
        raise SystemExit(f"the task console's user {USER} is an administrator: that is not this script's doing, and it will not hand such a key to a web page")
    if found:
        uid = int(found[0]["id"])
        admin.call("PUT", f"/users/{uid}/password", {"password": password})
        return uid
    made = admin.call("POST", "/users", {"name": "Fleet console", "username": USER, "email": f"{USER}@localhost", "password": password,
                                         "admin": False, "alert": False, "external": False})
    return int(made["id"])


def ensure_member(admin: Api, pid: int, uid: int) -> str:
    """The user in the Fleet project with the right to run its tasks, and no more. Says what it did."""
    now = [u for u in admin.call("GET", f"/project/{pid}/users") or [] if int(u.get("id") or 0) == uid]
    if not now:
        admin.call("POST", f"/project/{pid}/users", {"user_id": uid, "role": ROLE})
        return "added"
    was = now[0].get("role")
    if was != ROLE:
        admin.call("PUT", f"/project/{pid}/users/{uid}", {"role": ROLE})
        return f"brought back from {was}"
    return "already there"


def expire_tokens(me: Api, keep: str | None = None) -> int:
    n = 0
    for t in me.call("GET", "/user/tokens") or []:
        if t.get("id") and t["id"] != keep and not t.get("expired"):
            me.call("DELETE", f"/user/tokens/{t['id']}", ok=(404,))
            n += 1
    return n


def write_site_keys(site_config: Path, values: dict | None) -> None:
    """Set the two settings in the site's configuration, or remove them (`values` None). The
    file keeps its owner and its mode, every other setting, and is whole or as it was."""
    st = site_config.stat()
    conf = json.loads(site_config.read_text())
    for k in KEYS:
        conf.pop(k, None)
    if values:
        conf.update({k: values[k] for k in KEYS})
    tmp = site_config.with_name(site_config.name + ".console-link.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)     # closed to others before a secret is in it
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps(conf, indent=1) + "\n")
    os.chown(tmp, st.st_uid, st.st_gid)
    os.chmod(tmp, st.st_mode & 0o777)
    os.replace(tmp, site_config)


def nearest(base: str) -> str:
    """The task console's address as the site should call it: this machine's own loopback when
    it answers there (the site and the task console live on the same hub), else as configured."""
    port = base.rsplit(":", 1)[-1].split("/")[0] if base.count(":") > 1 else ""
    if port.isdigit():
        local = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(local + "/api/ping", timeout=5) as r:
                if r.read().strip() == b"pong":
                    return local
        except (urllib.error.URLError, OSError):
            pass
    return base.rstrip("/")


def main(argv: list[str]) -> int:
    off = "--off" in argv
    conf = read_conf()
    site_config = BENCH / "sites" / conf["FLEET_SITE_NAME"] / "site_config.json"
    base = conf["SEMAPHORE_URL"].rstrip("/")
    admin = Api(base).login(conf["SEMAPHORE_ADMIN_USER"], conf["SEMAPHORE_ADMIN_PASSWORD"])
    found = [p for p in admin.call("GET", "/projects") or [] if p.get("name") == PROJECT]
    if not found:
        raise SystemExit(f"the task console has no {PROJECT} project: run semaphore-seed.py first")
    pid = int(found[0]["id"])
    password = secrets.token_urlsafe(32)                # set on the user, used once below, kept nowhere
    uid = ensure_user(admin, password)
    me = Api(base).login(USER, password)
    if off:
        n = expire_tokens(me)
        write_site_keys(site_config, None)
        print(f"the console's key is taken away: {n} token(s) expired, the two settings removed from {site_config.parent.name}")
        return 0
    print(f"the task console's user {USER}: in the {PROJECT} project, {ensure_member(admin, pid, uid)}, as {ROLE}")
    token = (me.call("POST", "/user/tokens", {}) or {}).get("id")
    if not token:
        raise SystemExit("the task console gave no token")
    old = expire_tokens(me, keep=token)
    seen = Api(base, token).call("GET", f"/project/{pid}/templates") or []
    if not seen:
        raise SystemExit("the new key sees no task: nothing was written to the site")
    url = nearest(base)
    write_site_keys(site_config, {"fleet_tasks_url": url, "fleet_tasks_token": token})
    print(f"a fresh key is in {site_config.parent.name}'s settings ({old} older one(s) expired); it sees {len(seen)} tasks; "
          f"the site calls the task console {'on this machine' if '127.0.0.1' in url else 'at its configured address'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
