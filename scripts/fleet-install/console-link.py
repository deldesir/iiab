#!/usr/bin/env python3
"""Give the fleet site's console its key to the task console.

The console's buttons (the fleet_ops app, /fleet on the fleet site) start the same Semaphore
tasks an operator starts by hand. A web page must not hold the operator's reach, so the page
gets a project of its own, "Fleet console", holding only the tasks it offers (check, restart,
pause, resume: the Fleet project's own tasks of the same name, same wrapper), and one user
that may RUN that project's tasks and nothing else (role task_runner, a member of no other
project). With that key a rollout or a role run cannot be started, a task cannot be written
or changed, and (the task console's own rules for a `bash` task, read in its source at
v2.19.16) neither the script a task runs nor its arguments can be replaced; what a task is
handed beyond the questions it declares reaches the script as plain arguments it ignores.
The project's environment marks its tasks as the console's, and the restart wrapper then keeps
to one machine inside its window. The user's API token and the task console's address go into
the fleet site's own configuration, where the app reads them (fleet_tasks_url,
fleet_tasks_token).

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
PROJECT, CONSOLE, USER, ROLE = "Fleet", "Fleet console", "fleet-console", "task_runner"
KEYS = ("fleet_tasks_url", "fleet_tasks_token")
# What the page may start: these tasks of the Fleet project, each with only the questions the
# page answers (the restart's "ignore the window" is not one of them).
TASKS = {"Fleet · check": ("BOX",), "Fleet · reboot": ("BOX",), "Fleet · suspend": ("BOX", "REASON"), "Fleet · resume": ("BOX",)}
# What a copy says where the original's words do not apply to it: under the mark below, reboot.sh takes one box and keeps to its window.
SAYS = {"Fleet · reboot": ("Reboot one box inside its maintenance window", {"BOX": "Box id"})}
MARK = {"FLEET_FROM_CONSOLE": "1"}                  # read by scripts/fleet-tasks/reboot.sh; a task cannot set or unset it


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
        admin.call("POST", f"/users/{uid}/password", {"password": password})      # a POST on this task console (its router, v2.19.16); a PUT is answered 404
        return uid
    made = admin.call("POST", "/users", {"name": "Fleet console", "username": USER, "email": f"{USER}@localhost", "password": password,
                                         "admin": False, "alert": False, "external": False})
    return int(made["id"])


def named(api: Api, path: str, name: str) -> dict | None:
    return next((x for x in api.call("GET", path) or [] if x.get("name") == name), None)


def ensure_console_project(admin: Api, fleet_pid: int) -> tuple[int, list[str]]:
    """The page's own project: the tasks of TASKS, copied from the Fleet project's tasks of the
    same name, and nothing else. A task found there that is not one of them is removed, and
    the environment is put back if it was changed. Returns the project's id and what was done."""
    did = []
    proj = named(admin, "/projects", CONSOLE)
    if not proj:
        proj = admin.call("POST", "/projects", {"name": CONSOLE, "alert": False, "max_parallel_tasks": 1})
        did.append("project made")
    pid = int(proj["id"])
    P = f"/project/{pid}"
    key = named(admin, f"{P}/keys", "none") or admin.call("POST", f"{P}/keys", {"name": "none", "type": "none", "project_id": pid})
    theirs = (admin.call("GET", f"/project/{fleet_pid}/repositories") or [{}])[0]
    repo = named(admin, f"{P}/repositories", "iiab scripts (local)") or admin.call("POST", f"{P}/repositories", {
        "name": "iiab scripts (local)", "project_id": pid, "git_url": theirs.get("git_url") or "/opt/iiab/iiab", "git_branch": theirs.get("git_branch") or "master", "ssh_key_id": key["id"]})
    inv = named(admin, f"{P}/inventory", "hub (local)") or admin.call("POST", f"{P}/inventory", {
        "name": "hub (local)", "project_id": pid, "type": "static", "inventory": "[hub]\nlocalhost ansible_connection=local\n", "ssh_key_id": key["id"]})
    want = {"name": "console", "project_id": pid, "json": "{}", "env": json.dumps(MARK)}
    env = named(admin, f"{P}/environment", "console")
    if not env:
        env = admin.call("POST", f"{P}/environment", want)
    elif env.get("env") != want["env"] or (env.get("json") or "{}") != "{}":
        admin.call("PUT", f"{P}/environment/{env['id']}", {**want, "id": env["id"]})
        did.append("its environment put back")
    source = {t["name"]: t for t in admin.call("GET", f"/project/{fleet_pid}/templates") or []}
    have = {t["name"]: t for t in admin.call("GET", f"{P}/templates") or []}
    for name, asks in TASKS.items():
        if name not in source:
            raise SystemExit(f"the {PROJECT} project has no task called {name}: run semaphore-seed.py first")
        src = source[name]
        says, titles = SAYS.get(name, (src.get("description") or "", {}))
        body = {"project_id": pid, "inventory_id": inv["id"], "repository_id": repo["id"], "environment_id": env["id"], "name": name,
                "playbook": src["playbook"], "app": src.get("app") or "bash", "type": "", "arguments": "[]", "description": says,
                "survey_vars": [{**v, "title": titles.get(v.get("name"), v.get("title"))} for v in src.get("survey_vars") or [] if v.get("name") in asks],
                "allow_override_args_in_task": False, "allow_override_branch_in_task": False, "suppress_success_alerts": True}
        if name in have:
            admin.call("PUT", f"{P}/templates/{have[name]['id']}", {**body, "id": have[name]["id"]})
        else:
            admin.call("POST", f"{P}/templates", body)
            did.append(f"task added: {name}")
    for name, t in have.items():
        if name not in TASKS:
            admin.call("DELETE", f"{P}/templates/{t['id']}")
            did.append(f"task removed: {name}")
    return pid, did


def ensure_member(admin: Api, pid: int, uid: int) -> str:
    """The user in the page's project with the right to run its tasks, and no more. Says what it did."""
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
    """Expire this user's tokens, all but `keep`. The task console lists a token by its first
    characters only (eight, at v2.19) and expires one by those same characters: so the token to
    keep is the one whose listed beginning it starts with. Comparing the two whole, as this
    did at first, took the fresh token for an old one and expired it."""
    n = 0
    for t in me.call("GET", "/user/tokens") or []:
        shown = str(t.get("id") or "")
        if not shown or t.get("expired") or (keep and keep.startswith(shown)):
            continue
        me.call("DELETE", f"/user/tokens/{shown}", ok=(404,))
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
    fleet = named(admin, "/projects", PROJECT)
    if not fleet:
        raise SystemExit(f"the task console has no {PROJECT} project: run semaphore-seed.py first")
    fleet_pid = int(fleet["id"])
    password = secrets.token_urlsafe(32)                # set on the user, used once below, kept nowhere
    uid = ensure_user(admin, password)
    me = Api(base).login(USER, password)
    if off:
        n = expire_tokens(me)
        write_site_keys(site_config, None)
        print(f"the console's key is taken away: {n} token(s) expired, the two settings removed from {site_config.parent.name}")
        return 0
    pid, did = ensure_console_project(admin, fleet_pid)
    print(f"the page's own project, {CONSOLE}: {len(TASKS)} tasks" + (" (" + "; ".join(did) + ")" if did else ", as it was"))
    print(f"the task console's user {USER}: in that project, {ensure_member(admin, pid, uid)}, as {ROLE}")
    for other in admin.call("GET", "/projects") or []:      # a member of nothing else: the Fleet project's rollouts and role runs are not the page's
        if int(other["id"]) != pid and any(int(u.get("id") or 0) == uid for u in admin.call("GET", f"/project/{other['id']}/users") or []):
            admin.call("DELETE", f"/project/{other['id']}/users/{uid}")
            print(f"taken out of the {other.get('name')} project")
    token = (me.call("POST", "/user/tokens", {}) or {}).get("id")
    if not token:
        raise SystemExit("the task console gave no token")
    old = expire_tokens(me, keep=token)
    with_key = Api(base, token)
    sees = sorted(p.get("name") for p in with_key.call("GET", "/projects") or [])
    tasks = sorted(t.get("name") for t in with_key.call("GET", f"/project/{pid}/templates") or [])
    if sees != [CONSOLE] or tasks != sorted(TASKS):
        expire_tokens(me)
        raise SystemExit(f"the new key does not see exactly the page's project and its {len(TASKS)} tasks (it sees {len(sees)} project(s), {len(tasks)} task(s)): "
                         "it was expired and nothing was written to the site")
    url = nearest(base)
    write_site_keys(site_config, {"fleet_tasks_url": url, "fleet_tasks_token": token})
    print(f"a fresh key is in {site_config.parent.name}'s settings ({old} older one(s) expired); it sees that project and its {len(tasks)} tasks, nothing else; "
          f"the site calls the task console {'on this machine' if '127.0.0.1' in url else 'at its configured address'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
