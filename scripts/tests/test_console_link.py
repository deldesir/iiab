"""console-link.py: the fleet site's key to the task console. Run here against a pretend task
console: who the key belongs to, what it may do, what is written into the site's settings and
what is not printed."""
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


class World:
    """A pretend task console shared by every conversation with it."""

    def __init__(self):
        self.users = [{"id": 1, "username": "fleet", "admin": True}]
        self.members = [{"id": 1, "username": "fleet", "role": "owner"}]
        self.passwords, self.tokens, self.calls, self.projects = {"fleet": "admin-secret"}, [], [], [{"id": 7, "name": "Fleet"}]

    def api(self, base, token=None):
        world = self

        class Talk:
            def __init__(self):
                self.who, self.token = None, token

            def login(self, user, password):
                if world.passwords.get(user) != password:
                    raise SystemExit("the task console answered 401 to POST /auth/login")
                self.who = user
                return self

            def call(self, method, path, body=None, ok=()):
                world.calls.append((method, path, self.who or "token"))
                if self.token is not None:
                    owner = next((t["user"] for t in world.tokens if t["id"] == self.token and not t["expired"]), None)
                    assert owner, "an expired or unknown token was used"
                    return [{"id": 11, "name": "Fleet · check"}, {"id": 12, "name": "Fleet · reboot"}] if path.endswith("/templates") else None
                if (method, path) == ("GET", "/users"):
                    return world.users
                if (method, path) == ("GET", "/projects"):
                    return world.projects
                if (method, path) == ("POST", "/users"):
                    assert body["admin"] is False and body["username"] == "fleet-console"
                    world.users.append({"id": 2, "username": body["username"], "admin": False})
                    world.passwords[body["username"]] = body["password"]
                    return {"id": 2}
                if method == "PUT" and path.endswith("/password"):
                    world.passwords["fleet-console"] = body["password"]
                    return None
                if (method, path) == ("GET", "/project/7/users"):
                    return world.members
                if (method, path) == ("POST", "/project/7/users"):
                    world.members.append({"id": body["user_id"], "username": "fleet-console", "role": body["role"]})
                    return None
                if method == "PUT" and path == "/project/7/users/2":
                    next(m for m in world.members if m["id"] == 2)["role"] = body["role"]
                    return None
                if (method, path) == ("GET", "/user/tokens"):
                    return [{"id": t["id"], "expired": t["expired"]} for t in world.tokens if t["user"] == self.who]
                if (method, path) == ("POST", "/user/tokens"):
                    world.tokens.append({"id": f"token-{len(world.tokens) + 1}", "user": self.who, "expired": False})
                    return {"id": world.tokens[-1]["id"]}
                if method == "DELETE" and path.startswith("/user/tokens/"):
                    next(t for t in world.tokens if t["id"] == path.rsplit("/", 1)[1])["expired"] = True
                    return None
                raise AssertionError((method, path))
        return Talk()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    world = World()
    conf = tmp_path / "fleet.conf"
    conf.write_text("# the hub\nFLEET_SITE_NAME=fleet.local\nSEMAPHORE_URL=http://hub.example.test:3002\nSEMAPHORE_ADMIN_USER=fleet\nSEMAPHORE_ADMIN_PASSWORD=admin-secret\n")
    site = tmp_path / "bench" / "sites" / "fleet.local"
    site.mkdir(parents=True)
    (site / "site_config.json").write_text(json.dumps({"db_name": "x", "db_password": "db-secret", "developer_mode": 0}))
    os.chmod(site / "site_config.json", 0o640)
    monkeypatch.setattr(link, "CONF", conf)
    monkeypatch.setattr(link, "BENCH", tmp_path / "bench")
    monkeypatch.setattr(link, "Api", world.api)
    monkeypatch.setattr(link, "read_conf", lambda: link.__dict__["_read"](conf))
    monkeypatch.setattr(link, "nearest", lambda base: "http://127.0.0.1:3002")
    world.site = site / "site_config.json"
    return world


link._read = link.read_conf


def test_the_console_gets_a_key_that_may_run_tasks_and_nothing_else(hub, capsys):
    assert link.main([]) == 0
    out = capsys.readouterr().out
    conf = json.loads(hub.site.read_text())
    assert conf == {"db_name": "x", "db_password": "db-secret", "developer_mode": 0, "fleet_tasks_url": "http://127.0.0.1:3002", "fleet_tasks_token": "token-1"}
    assert stat.S_IMODE(hub.site.stat().st_mode) == 0o640 and not list(hub.site.parent.glob("*.tmp"))        # same mode, nothing left beside it
    assert hub.users[1] == {"id": 2, "username": "fleet-console", "admin": False} and hub.members[1]["role"] == "task_runner"
    assert "added, as task_runner" in out and "it sees 2 tasks" in out and "on this machine" in out
    for secret in ("token-1", "admin-secret", "db-secret", hub.passwords["fleet-console"]):
        assert secret not in out                                                                             # nothing secret is printed
    assert not any(t["user"] == "fleet" for t in hub.tokens)                                                 # and no key of the administrator's is left behind
    first_password = hub.passwords["fleet-console"]
    assert link.main([]) == 0                                                                                # again: a fresh key, the old one dead
    out = capsys.readouterr().out
    assert json.loads(hub.site.read_text())["fleet_tasks_token"] == "token-2" and [t["expired"] for t in hub.tokens] == [True, False]
    assert hub.passwords["fleet-console"] != first_password and "already there" in out and "(1 older one(s) expired)" in out and len(hub.users) == 2
    hub.members[1]["role"] = "owner"                                                                         # someone widened it by hand
    assert link.main([]) == 0 and hub.members[1]["role"] == "task_runner" and "brought back from owner" in capsys.readouterr().out
    assert link.main(["--off"]) == 0
    assert all(t["expired"] for t in hub.tokens) and json.loads(hub.site.read_text()) == {"db_name": "x", "db_password": "db-secret", "developer_mode": 0}
    assert "taken away" in capsys.readouterr().out


def test_it_refuses_rather_than_hand_a_wide_key_to_a_web_page(hub, capsys):
    hub.users.append({"id": 2, "username": "fleet-console", "admin": True})
    before = hub.site.read_text()
    with pytest.raises(SystemExit, match="is an administrator"):
        link.main([])
    assert hub.site.read_text() == before and not hub.tokens
    hub.users.pop()
    hub.projects.clear()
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
