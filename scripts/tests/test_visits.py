"""The command that shows the weekly list of people to visit (roles/ai-gateway/files/visits). The people are made up."""
import os
import subprocess
import time
from pathlib import Path

import pytest
import yaml

ROLE = Path(__file__).resolve().parents[2] / "roles" / "ai-gateway"
PAGE = "VISITING LIST, Saturday 2 January 2027\n\n[ ]  Zilda Mangofil  no visit noted\n"


@pytest.fixture
def page(tmp_path):
    (tmp_path / "visits").mkdir(mode=0o700)
    page = tmp_path / "visits" / "list.txt"
    page.write_text(PAGE)
    return page


def visits(page, **env):
    return subprocess.run(["bash", str(ROLE / "files" / "visits")], capture_output=True, text=True,
                          env={"PATH": os.environ["PATH"], "VISITS_LIST": str(page), **env})


def test_it_shows_the_list_and_nothing_else(page):
    shown = visits(page)
    assert (shown.returncode, shown.stdout, shown.stderr) == (0, PAGE, "")


@pytest.mark.parametrize("mark", ["CLAUDECODE", "HERMES_AGENT"])
def test_a_session_with_an_assistant_gets_no_name(page, mark):
    shown = visits(page, **{mark: "1"})
    assert shown.returncode == 3 and "plain terminal" in shown.stderr
    assert "Zilda" not in shown.stdout + shown.stderr


def test_a_list_nobody_replaced_says_so(page):
    then = time.time() - 7 * 86400 - 3600      # an hour after the next one was due
    os.utime(page, (then, then))
    shown = visits(page)
    assert shown.stdout == PAGE and "more than a week old" in shown.stderr


def test_before_the_first_saturday_there_is_no_list(page):
    page.unlink()
    shown = visits(page)
    assert shown.returncode == 1 and "no list yet" in shown.stderr


@pytest.mark.skipif(os.getuid() == 0, reason="root reads every file")
def test_another_account_is_told_who_can_read_it(page):
    page.parent.chmod(0)
    shown = visits(page)
    page.parent.chmod(0o700)
    assert shown.returncode == 1 and "only root" in shown.stderr


def test_the_role_installs_it():
    tasks = yaml.safe_load((ROLE / "tasks" / "tools.yml").read_text())
    assert "visits" in tasks[0]["loop"]
