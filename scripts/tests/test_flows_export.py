"""rapidpro-flows-export: one file per live flow, and the last export kept when the flows cannot be read."""

import json
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "roles/rapidpro/files/rapidpro-flows-export"
SEP = "\x1f"


def export(tmp_path, rows, code=0):
    """Run the script on a folder of its own, with a database that answers `rows`."""
    dest, bin_dir = tmp_path / "flows", tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    answer = tmp_path / "answer"
    answer.write_text("".join(SEP.join(r) + "\n" for r in rows), encoding="utf-8")
    sudo = bin_dir / "sudo"
    sudo.write_text(f'#!/bin/sh\nprintf "%s" "$*" > {tmp_path}/asked\ncat {answer}\nexit {code}\n')
    sudo.chmod(0o755)
    script = tmp_path / "export.sh"
    script.write_text(SCRIPT.read_text(encoding="utf-8").replace("DEST=/library/rapidpro-flows", f"DEST={dest}"))
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GIT_CONFIG_GLOBAL": "/dev/null"}
    done = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)
    return done, {p.name: json.loads(p.read_text(encoding="utf-8")) for p in dest.glob("*.json")}


def flow(org, name):
    return (org, name, json.dumps({"name": name, "org": org, "revision": 7}))


def test_flows_of_one_name_in_two_workspaces_each_get_a_file(tmp_path):
    done, files = export(tmp_path, [flow("1", "Menu"), flow("3", "Menu"), flow("3", "Boutik Ayiti")])
    assert done.returncode == 0, done.stderr
    assert {n: d["org"] for n, d in files.items()} == {"menu-ws1.json": "1", "menu-ws3.json": "3", "boutik-ayiti.json": "3"}
    assert all("revision" not in d for d in files.values())


def test_a_flow_that_is_gone_loses_its_file(tmp_path):
    export(tmp_path, [flow("1", "Menu"), flow("1", "Old")])
    assert set(export(tmp_path, [flow("1", "Menu")])[1]) == {"menu.json"}


def test_a_query_that_fails_keeps_the_last_export(tmp_path):
    export(tmp_path, [flow("1", "Menu")])
    done, files = export(tmp_path, [], code=1)
    assert done.returncode != 0 and set(files) == {"menu.json"}


def test_the_query_names_the_column_of_no_single_release(tmp_path):
    export(tmp_path, [flow("1", "Menu")])
    asked = (tmp_path / "asked").read_text(encoding="utf-8")
    assert "f.is_active" not in asked and "f.deleted_on" not in asked and "'deleted_on' IS NULL" in asked
