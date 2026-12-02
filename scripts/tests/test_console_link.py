"""console-link.py: the fleet site's key to the task console. Run here against a pretend task
console: the page's own project of four tasks, who the key belongs to, what it can see, what
is written into the site's settings and what is not printed."""
import importlib.util
import json
import os
import stat
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "fleet-install" / "console-link.py"
spec = importlib.util.spec_from_file_location("console_link", SCRIPT)
link = importlib.util.module_from_spec(spec)
spec.loader.exec_module(link)
_read_conf = link.read_conf
MARKED = '{"FLEET_FROM_CONSOLE": "1"}'


def asks(name):
    return {"name": name, "title": name, "type": "", "target": "env"}


class World:
    """A pretend task console shared by every conversation with it: projects with what they
    hold, users, who is a member of what, tokens."""

    def __init__(self):
        self.users = [{"id": 1, "username": "fleet", "admin": True}]
        self.passwords, self.tokens, self.next, self.leak = {"fleet": "admin-secret"}, [], 100, False
        self.logins = []
        tasks = [("Fleet · check", "check.sh", ["BOX"]), ("Fleet · reboot", "reboot.sh", ["BOX", "NOW"]), ("Fleet · suspend", "suspend.sh", ["BOX", "REASON"]),
                 ("Fleet · resume", "resume.sh", ["BOX"]), ("Fleet · upgrade", "upgrade.sh", ["BOX", "RELEASE", "NOW"]), ("IIAB · run role", "runrole.sh", ["BOX", "ROLE"])]
        self.projects = {7: {"name": "Fleet", "members": {1: "owner"}, "keys": [], "inventory": [], "environment": [],
                             "repositories": [{"id": 1, "name": "iiab scripts (local)", "git_url": "/srv/scripts", "git_branch": "master"}],
                             "templates": [{"id": 10 + i, "name": n, "playbook": f"scripts/fleet-tasks/{s}", "app": "bash", "description": n, "survey_vars": [asks(v) for v in vs]}
                                           for i, (n, s, vs) in enumerate(tasks)]}}

    def new_id(self):
        self.next += 1
        return self.next

    def console(self):
        return next(p for p in self.projects.values() if p["name"] == "Fleet console")

    def api(self, base, token=None):
        world = self

        class Talk:
            def __init__(self):
                self.who, self.token = None, token

            def login(self, user, password):
                if world.passwords.get(user) != password:
                    raise SystemExit("the task console answered 401 to POST /auth/login")
                world.logins.append(user)
                self.who = user
                return self

            def me(self):
                if self.token is None:
                    return self.who
                owner = next((t["user"] for t in world.tokens if t["id"] == self.token and not t["expired"]), None)
                assert owner, "an expired or unknown token was used"
                return owner

            def call(self, method, path, body=None, ok=()):
                who = self.me()
                uid = next(u["id"] for u in world.users if u["username"] == who)
                admin = next(u["admin"] for u in world.users if u["username"] == who)
                parts = path.strip("/").split("/")
                if (method, path) == ("GET", "/users"):
                    return [dict(u) for u in world.users]
                if (method, path) == ("POST", "/users"):
                    assert admin and body["admin"] is False and body["username"].startswith("fleet-")      # the page's user, or the sessions' (sessions-link.py)
                    world.users.append({"id": 2, "username": body["username"], "admin": False})
                    world.passwords[body["username"]] = body["password"]
                    return {"id": 2}
                if path.endswith("/password"):                         # as the real one routes it: POST only, an administrator or the user itself
                    if method != "POST":
                        raise SystemExit(f"the task console answered 404 to {method} {path}")
                    assert admin and int(parts[1]) == 2
                    uid_ = int(path.split("/")[2])
                    who_ = next(u["username"] for u in world.users if u["id"] == uid_)
                    world.passwords[who_] = body["password"]
                    return None
                if (method, path) == ("GET", "/projects"):
                    return [{"id": pid, "name": p["name"]} for pid, p in world.projects.items() if admin or uid in p["members"] or world.leak]
                if (method, path) == ("POST", "/projects"):
                    assert admin
                    pid = world.new_id()
                    world.projects[pid] = {"name": body["name"], "members": {uid: "owner"}, "keys": [], "inventory": [], "environment": [], "repositories": [], "templates": []}
                    return {"id": pid, "name": body["name"]}
                if (method, path) == ("GET", "/user/tokens"):          # as the real one lists them: the first eight characters only
                    return [{"id": t["id"][:8], "expired": t["expired"]} for t in world.tokens if t["user"] == who]
                if (method, path) == ("POST", "/user/tokens"):         # the whole token is told once, here
                    world.tokens.append({"id": f"{len(world.tokens) + 1:08d}" + "k" * 36, "user": who, "expired": False})
                    return {"id": world.tokens[-1]["id"]}
                if method == "DELETE" and path.startswith("/user/tokens/"):      # and it expires one by those eight characters
                    next(t for t in world.tokens if t["user"] == who and t["id"].startswith(parts[-1]))["expired"] = True
                    return None
                assert parts[0] == "project", (method, path)
                proj = world.projects[int(parts[1])]
                assert admin or uid in proj["members"], f"{who} has no business in {proj['name']}"
                kind = parts[2]
                if kind == "users":
                    if method == "GET":
                        return [{"id": u, "role": r} for u, r in proj["members"].items()]
                    assert admin
                    if method == "POST":
                        proj["members"][body["user_id"]] = body["role"]
                    elif method == "PUT":
                        proj["members"][int(parts[3])] = body["role"]
                    elif method == "DELETE":
                        proj["members"].pop(int(parts[3]))
                    return None
                if method == "GET":
                    return [dict(x) for x in proj[kind]]
                assert admin, f"{who} may not write {kind}"
                if method == "POST":
                    proj[kind].append({**body, "id": world.new_id()})
                    return dict(proj[kind][-1])
                item = next(x for x in proj[kind] if x["id"] == int(parts[3]))
                if method == "PUT":                                    # the real one refuses an update whose body does not name the same record and project
                    assert body.get("id") == item["id"] and body.get("project_id") == int(parts[1]), (path, body.get("id"), body.get("project_id"))
                    item.update(body)
                elif method == "DELETE":
                    proj[kind].remove(item)
                return None
        return Talk()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    world = World()
    conf = tmp_path / "fleet.conf"
    conf.write_text("# the hub\nFLEET_SITE_NAME=fleet.local\nSEMAPHORE_URL=http://hub.example.test:3002\nSEMAPHORE_ADMIN_USER=fleet\nSEMAPHORE_ADMIN_PASSWORD=admin-secret\n")
    world.conf = conf
    site = tmp_path / "bench" / "sites" / "fleet.local"
    site.mkdir(parents=True)
    (site / "site_config.json").write_text(json.dumps({"db_name": "x", "db_password": "db-secret", "developer_mode": 0}))
    os.chmod(site / "site_config.json", 0o640)
    monkeypatch.setattr(link, "BENCH", tmp_path / "bench")
    monkeypatch.setattr(link, "Api", world.api)
    monkeypatch.setattr(link, "read_conf", lambda: _read_conf(conf))
    monkeypatch.setattr(link, "nearest", lambda base: "http://127.0.0.1:3002")
    world.site = site / "site_config.json"
    return world


def test_the_page_gets_a_project_of_its_own_four_tasks_and_a_key_that_sees_nothing_else(hub, capsys):
    assert link.main([]) == 0
    out = capsys.readouterr().out
    conf = json.loads(hub.site.read_text())
    assert conf == {"db_name": "x", "db_password": "db-secret", "developer_mode": 0, "fleet_tasks_url": "http://127.0.0.1:3002", "fleet_tasks_token": hub.tokens[0]["id"]}
    assert len(conf["fleet_tasks_token"]) == 44 and not hub.tokens[0]["expired"]                              # the whole key, and alive: the one it just made is not taken for an old one
    assert stat.S_IMODE(hub.site.stat().st_mode) == 0o640 and not list(hub.site.parent.glob("*.tmp"))        # same mode, nothing left beside it
    mine = hub.console()
    assert sorted(t["name"] for t in mine["templates"]) == ["Fleet · check", "Fleet · reboot", "Fleet · resume", "Fleet · suspend"]      # no rollout, no role run
    asked = {t["name"]: [v["name"] for v in t["survey_vars"]] for t in mine["templates"]}
    assert asked == {"Fleet · check": ["BOX"], "Fleet · reboot": ["BOX"], "Fleet · suspend": ["BOX", "REASON"], "Fleet · resume": ["BOX"]}   # "ignore the window" is not asked
    assert all(t["playbook"].startswith("scripts/fleet-tasks/") and t["allow_override_args_in_task"] is False and t["arguments"] == "[]" for t in mine["templates"])
    assert mine["environment"][0]["env"] == MARKED and mine["repositories"][0]["git_url"] == "/srv/scripts"
    assert hub.users[1] == {"id": 2, "username": "fleet-console", "admin": False} and mine["members"][2] == "task_runner" and 2 not in hub.projects[7]["members"]
    assert "project made" in out and "added, as task_runner" in out and "it sees that project and its 4 tasks, nothing else" in out and "on this machine" in out
    for secret in (hub.tokens[0]["id"], hub.tokens[0]["id"][:8], "admin-secret", "db-secret", hub.passwords["fleet-console"]):
        assert secret not in out                                                                             # nothing secret is printed
    assert not any(t["user"] == "fleet" for t in hub.tokens)                                                 # and no key of the administrator's is left behind
    first_password = hub.passwords["fleet-console"]
    assert link.main([]) == 0                                                                                # again: a fresh key, the old one dead, nothing made twice
    out = capsys.readouterr().out
    assert json.loads(hub.site.read_text())["fleet_tasks_token"] == hub.tokens[1]["id"] and [t["expired"] for t in hub.tokens] == [True, False]
    assert hub.passwords["fleet-console"] != first_password and "as it was" in out and "already there" in out and "(1 older one(s) expired)" in out
    assert len(hub.users) == 2 and len(hub.projects) == 2 and len(mine["templates"]) == 4 and len(mine["repositories"]) == 1
    # whatever was widened by hand is put back
    mine["members"][2] = "owner"
    hub.projects[7]["members"][2] = "task_runner"
    mine["templates"].append({"id": 999, "name": "Fleet · upgrade", "playbook": "scripts/fleet-tasks/upgrade.sh", "survey_vars": []})
    mine["environment"][0]["env"] = "{}"
    next(t for t in mine["templates"] if t["name"] == "Fleet · reboot")["survey_vars"].append(asks("NOW"))
    assert link.main([]) == 0
    out = capsys.readouterr().out
    assert mine["members"][2] == "task_runner" and 2 not in hub.projects[7]["members"] and "brought back from owner" in out and "taken out of the Fleet project" in out
    assert "task removed: Fleet · upgrade" in out and "its environment put back" in out and len(mine["templates"]) == 4 and mine["environment"][0]["env"] == MARKED
    assert [v["name"] for v in next(t for t in mine["templates"] if t["name"] == "Fleet · reboot")["survey_vars"]] == ["BOX"]
    reboot = next(t for t in mine["templates"] if t["name"] == "Fleet · reboot")
    assert reboot["description"] == "Reboot one box inside its maintenance window" and [v["title"] for v in reboot["survey_vars"]] == ["Box"]         # the copy's words fit the copy
    assert next(t for t in mine["templates"] if t["name"] == "Fleet · check")["description"] == "Fleet · check"                                         # the others keep the original's
    assert link.main(["--off"]) == 0
    assert all(t["expired"] for t in hub.tokens) and json.loads(hub.site.read_text()) == {"db_name": "x", "db_password": "db-secret", "developer_mode": 0}
    assert "taken away" in capsys.readouterr().out


def test_the_scripts_sign_in_with_their_own_account_not_the_operators(hub, capsys):
    # an install made before the scripts had an account: the operator's account, as before
    assert link.main([]) == 0 and hub.logins[0] == "fleet"
    # the install made the scripts an account and wrote it to fleet.conf: the operator's is not used
    hub.users.append({"id": 50, "username": "fleet-scripts", "admin": True})
    hub.passwords["fleet-scripts"] = "scripts-secret"
    hub.conf.write_text(hub.conf.read_text() + "SEMAPHORE_SCRIPTS_USER=fleet-scripts\nSEMAPHORE_SCRIPTS_PASSWORD=scripts-secret\n")
    hub.logins.clear()
    assert link.main([]) == 0
    assert "fleet-scripts" in hub.logins and "fleet" not in hub.logins          # the operator's account is free to take a second factor


def test_it_refuses_rather_than_hand_a_wide_key_to_a_web_page(hub, capsys):
    before = hub.site.read_text()
    hub.users.append({"id": 2, "username": "fleet-console", "admin": True})
    with pytest.raises(SystemExit, match="is an administrator"):
        link.main([])
    assert hub.site.read_text() == before and not hub.tokens
    hub.users.pop()
    hub.leak = True                                          # a task console that shows this user more than its own project, whatever was asked of it
    with pytest.raises(SystemExit, match="does not see exactly the page's project"):
        link.main([])
    assert hub.site.read_text() == before and hub.tokens and all(t["expired"] for t in hub.tokens)          # the key was made, found too wide, killed, and never written
    hub.leak = False
    hub.projects[7]["templates"] = [t for t in hub.projects[7]["templates"] if t["name"] != "Fleet · resume"]
    with pytest.raises(SystemExit, match="has no task called Fleet · resume"):
        link.main([])
    assert hub.site.read_text() == before
    hub.projects[7]["name"] = "Something else"
    with pytest.raises(SystemExit, match="no Fleet project"):
        link.main([])
    assert hub.site.read_text() == before


def test_a_site_file_is_whole_or_as_it_was(tmp_path):
    f = tmp_path / "site_config.json"
    f.write_text(json.dumps({"a": 1, "fleet_tasks_token": "old"}))
    os.chmod(f, 0o600)
    link.write_site_keys(f, {"fleet_tasks_url": "u", "fleet_tasks_token": "new", "something_else": "ignored"})
    assert json.loads(f.read_text()) == {"a": 1, "fleet_tasks_url": "u", "fleet_tasks_token": "new"} and stat.S_IMODE(f.stat().st_mode) == 0o600
    f.write_text("{ not json")
    with pytest.raises(ValueError):
        link.write_site_keys(f, {"fleet_tasks_url": "u", "fleet_tasks_token": "t"})
    assert f.read_text() == "{ not json" and not list(tmp_path.glob("*.tmp"))                                # an unreadable file is left alone


def test_a_box_list_reaches_the_copy_without_its_every_remote_box_entry(hub):
    source = next(t for t in hub.projects[7]["templates"] if t["name"] == "Fleet · reboot")
    source["survey_vars"][0].update({"type": "enum", "values": [{"name": "every remote box, each inside its window", "value": "all"},
                                                                 {"name": "box-002 · shop (Shop SA)", "value": "box-002"}]})
    assert link.main([]) == 0
    copy = next(t for t in hub.console()["templates"] if t["name"] == "Fleet · reboot")["survey_vars"][0]
    assert copy["type"] == "enum" and copy["values"] == [{"name": "box-002 · shop (Shop SA)", "value": "box-002"}] and copy["title"] == "Box"
    assert source["survey_vars"][0]["values"][0]["value"] == "all"                                           # the original keeps its entry
