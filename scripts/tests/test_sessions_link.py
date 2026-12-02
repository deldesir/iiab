"""The sessions' narrow key: a task runner in the Fleet project and nothing else, handed to
the observer; never an administrator; taken back with --off."""
import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("test_console_link", HERE / "test_console_link.py")
console_tests = importlib.util.module_from_spec(spec)
spec.loader.exec_module(console_tests)
World, _read_conf = console_tests.World, console_tests._read_conf

spec2 = importlib.util.spec_from_file_location("sessions_link", HERE.parent / "fleet-install" / "sessions-link.py")
link = importlib.util.module_from_spec(spec2)
spec2.loader.exec_module(link)


def hub(tmp_path, monkeypatch):
    world = World()
    conf = tmp_path / "fleet.conf"
    conf.write_text("SEMAPHORE_URL=http://hub.example.test:3002\nSEMAPHORE_ADMIN_USER=fleet\nSEMAPHORE_ADMIN_PASSWORD=admin-secret\n")
    handed, taken = [], []
    monkeypatch.setattr(link, "Api", world.api)
    monkeypatch.setattr(link, "read_conf", lambda: _read_conf(conf))
    monkeypatch.setattr(link, "observer", lambda: {"id": "box-001", "host": "watcher.example.test", "ssh_user": "root"})
    monkeypatch.setattr(link, "hand_over", lambda box, key: handed.append((box["id"], key)))
    monkeypatch.setattr(link, "take_back", lambda box: taken.append(box["id"]))
    return world, handed, taken


def test_the_key_runs_the_fleet_tasks_and_nothing_else(tmp_path, monkeypatch, capsys):
    world, handed, taken = hub(tmp_path, monkeypatch)
    assert link.main([]) == 0
    user = next(u for u in world.users if u["username"] == "fleet-sessions")
    assert not user["admin"]
    fleet = world.projects[7]
    assert fleet["members"].get(user["id"]) == "task_runner"
    assert len(handed) == 1 and handed[0][0] == "box-001" and sorted(handed[0][1]) == ["project", "token", "url"]
    token = handed[0][1]["token"]
    assert [p["name"] for p in world.api("http://hub.example.test:3002", token).call("GET", "/projects")] == ["Fleet"]
    live = [t for t in world.tokens if t["user"] == "fleet-sessions" and not t["expired"]]
    assert len(live) == 1 and live[0]["id"] == token
    out = capsys.readouterr().out
    assert "fleet-sessions" in out and "handed to box-001" in out and token not in out


def test_a_second_run_keeps_one_live_key_and_off_takes_it_back(tmp_path, monkeypatch):
    world, handed, taken = hub(tmp_path, monkeypatch)
    assert link.main([]) == 0 and link.main([]) == 0
    live = [t for t in world.tokens if t["user"] == "fleet-sessions" and not t["expired"]]
    assert len(live) == 1 and len(handed) == 2 and handed[-1][1]["token"] == live[0]["id"]
    assert link.main(["--off"]) == 0
    assert not [t for t in world.tokens if t["user"] == "fleet-sessions" and not t["expired"]] and taken == ["box-001"]


def test_an_administrator_of_that_name_is_refused(tmp_path, monkeypatch):
    world, handed, taken = hub(tmp_path, monkeypatch)
    world.users.append({"id": 50, "username": "fleet-sessions", "admin": True})
    world.passwords["fleet-sessions"] = "x"
    import pytest
    with pytest.raises(SystemExit, match="is an administrator"):
        link.main([])
    assert not handed
