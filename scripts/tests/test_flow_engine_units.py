"""The message handler's unit names its times in the form the installed release reads, and a move rewrites it."""
import re
from pathlib import Path

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[2] / "roles"
OLDER = "  -webhooks-timeout int\n    \tthe timeout in milliseconds for webhook calls from engine (default 15000)\n"
NEWER = "  -webhooks-timeout duration\n    \tthe timeout for webhook calls from engine (default 15s)\n"


def tasks(role, name):
    return yaml.safe_load((ROLES / role / "tasks" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("said, expected", [
    ({"stdout": "", "stderr": OLDER}, "30000"),
    ({"stdout": "", "stderr": NEWER}, "30s"),
    ({"stdout": NEWER, "stderr": ""}, "30s"),
    ({"msg": "no such file"}, "30s"),   # not installed yet: the pinned release is a newer one
])
def test_the_webhook_timeout_is_written_as_the_installed_release_reads_it(said, expected):
    jinja2 = pytest.importorskip("jinja2")
    template = (ROLES / "rapidpro/templates/rapidpro-mailroom.service.j2").read_text(encoding="utf-8")
    [line] = [x for x in template.splitlines() if x.startswith("Environment='MAILROOM_WEBHOOKS_TIMEOUT=")]
    assert jinja2.Template(line).render(rapidpro_mailroom_help=said) == f"Environment='MAILROOM_WEBHOOKS_TIMEOUT={expected}'"


def test_the_installed_release_is_asked_before_its_unit_is_written():
    names = [t["name"] for t in tasks("rapidpro", "unit-files.yml")]
    assert names.index("What the installed message handler says of its settings") < names.index("Create Mailroom systemd service")


def test_a_move_writes_the_units_after_the_binaries_and_before_the_start():
    [block] = [t["block"] for t in tasks("ai-update", "main.yml") if "block" in t]
    files = [str(t.get("ansible.builtin.include_tasks", "")) for t in block]
    units = files.index("../../rapidpro/tasks/unit-files.yml")
    assert files.index("binaries.yml") < units < files.index("restart.yml") < files.index("start.yml")
    assert block[units]["when"] == "ai_update_move | bool"


def test_the_unit_files_step_starts_nothing():
    for task in tasks("rapidpro", "unit-files.yml"):
        assert "state" not in (task.get("ansible.builtin.systemd") or {}), task["name"]
        source = (task.get("ansible.builtin.template") or task.get("ansible.builtin.copy") or {}).get("src")
        if source:                      # either role finds it, and it exists
            path = re.sub(r"^\{\{ role_path \}\}/\.\./", "", source).replace("{{ item }}", "service")
            assert (ROLES / path).is_file(), source


@pytest.mark.parametrize("unit", ["courier", "mailroom", "gunicorn", "celery", "archiver", "indexer"])
def test_a_service_starts_after_the_database_that_runs(unit):
    lines = (ROLES / f"rapidpro/templates/rapidpro-{unit}.service.j2").read_text(encoding="utf-8").splitlines()
    [after] = [x.split() for x in lines if x.startswith("After=")]
    assert "postgresql-iiab.service" in after
    # the distribution's own unit, which IIAB leaves switched off
    assert not [x for x in lines if x.startswith(("After=", "Wants=", "Requires=")) and "postgresql.service" in x]


@pytest.mark.parametrize("unit", ["courier", "mailroom", "gunicorn", "celery"])
def test_a_service_pauses_between_two_tries(unit):
    lines = (ROLES / f"rapidpro/templates/rapidpro-{unit}.service.j2").read_text(encoding="utf-8").splitlines()
    assert "Restart=on-failure" in lines
    [pause] = [int(x.split("=")[1]) for x in lines if x.startswith("RestartSec=")]
    assert pause * 5 > 10       # systemd gives up on a service that starts five times in ten seconds
