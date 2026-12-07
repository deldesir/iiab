"""roles/fleet_agent: the role that installs the fleet's agent on a box, and the hub's commands that set it
up (fleet deploy-agent, fleet lease deploy) by writing the box's block and secrets and running the role."""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from fleet_tool import cli, deploy

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles" / "fleet_agent"
KUMA = "KUMA_URL=https://kuma.example.test\nKUMA_PUSH_TOKEN=" + "b" * 32 + "\n"


def _conf(scratch, monkeypatch, kuma=True):
    monkeypatch.setattr(deploy, "PUSH_CONF", scratch / "fleet.conf")
    monkeypatch.setattr(deploy, "STATE", scratch / "state")
    (scratch / "state").mkdir(exist_ok=True)
    (scratch / "fleet.conf").write_text("FLEET_PUBLIC_URL=https://hub.example.test\nFLEET_AGENT_SECRET=" + "a" * 64 + "\n" + (KUMA if kuma else ""))


def _box(box_id):
    from fleet_tool import config
    return next(b for b in config.load_inventory()["boxes"] if b["id"] == box_id)


def _render_role_conf(block_text, secret_text):
    """The role's template, as Ansible renders it, from the block the hub writes and the secret file."""
    jinja2 = pytest.importorskip("jinja2")
    block = yaml.safe_load(block_text)
    secrets = dict(re.match(r"^([A-Z_]+)=(.*)$", line).groups() for line in secret_text.splitlines() if re.match(r"^[A-Z_]+=", line))
    keys = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())["fleet_agent_conf_keys"]
    env = jinja2.Environment(trim_blocks=True, keep_trailing_newline=True)
    return env.from_string((ROLE / "templates" / "fleet-agent.conf.j2").read_text()).render(
        fleet_agent_settings=block["fleet_agent_settings"], fleet_agent_secrets=secrets, fleet_agent_conf_keys=keys)


@pytest.mark.parametrize("box_id", ["box-001", "box-002", "box-004"])
@pytest.mark.parametrize("kuma", [True, False])
def test_the_roles_configuration_is_the_hubs_own_text(scratch, fake, bench_less, monkeypatch, box_id, kuma):
    _conf(scratch, monkeypatch, kuma)
    box = _box(box_id)
    rendered = _render_role_conf(deploy.agent_block_text(box, True, True), deploy.agent_secret_text(box))
    assert rendered == deploy.agent_conf_text(box)


def test_the_roles_line_order_is_the_hubs(scratch, fake, monkeypatch):
    _conf(scratch, monkeypatch)
    keys = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())["fleet_agent_conf_keys"]
    assert keys == [k for k, _ in deploy.agent_conf_pairs(_box("box-002"))]


def test_the_block_holds_no_secret_and_the_secret_file_holds_nothing_else(scratch, fake, monkeypatch):
    _conf(scratch, monkeypatch)
    box = _box("box-002")
    pairs = dict(deploy.agent_conf_pairs(box))
    block, secret = deploy.agent_block_text(box, True, False), deploy.agent_secret_text(box)
    assert pairs["FLEET_AGENT_TOKEN"] and pairs["KUMA_PUSH_URL"]
    assert pairs["FLEET_AGENT_TOKEN"] not in block and pairs["KUMA_PUSH_URL"] not in block
    assert sorted(re.findall(r"^([A-Z_]+)=", secret, re.M)) == ["FLEET_AGENT_TOKEN", "KUMA_PUSH_URL"]
    parsed = yaml.safe_load(block)
    assert (parsed["fleet_agent_install"], parsed["fleet_agent_enabled"], parsed["fleet_agent_report"], parsed["fleet_agent_lease"]) == (True, True, True, False)
    assert block.startswith(deploy.BLOCK_BEGIN + "\n") and block.rstrip("\n").endswith(deploy.BLOCK_END)


def _role_answers(fake, host, lease=False, reports=False, role_rc=0):
    marks = "FLEET-AGENT-ROLE\n" + ("FLEET-AGENT-LEASE\n" if lease else "") + ("FLEET-AGENT-REPORT\n" if reports else "")
    run = fake.hosts[host]["run"]
    run["roles/fleet_agent/tasks"] = (0, marks)
    run["FLEET_AGENT_PY"] = (0, "FLEET-AGENT-BLOCK changed")
    run["runrole fleet_agent"] = (role_rc, f"PLAY RECAP ok\nFLEET-AGENT-ROLE-RC={role_rc}")
    run["fleet-agent report"] = (0, "reported: ok")
    run["fleet-agent lease"] = (0, "lease: valid")


def _sent(fake, box_id, scratch, monkeypatch):
    """What the hub copied to the box, with the text of the block and secret files as they were sent."""
    seen = {}
    real = fake.scp_to

    def scp_to(box, src, dest, mode="0755"):
        if dest in (deploy.AGENT_BLOCK_FILE, deploy.AGENT_SECRET_FILE):
            seen[dest] = (Path(src).read_text(), mode)
        return real(box, src, dest, mode)
    monkeypatch.setattr(deploy, "scp_to", scp_to)
    return seen


def test_deploy_agent_on_a_box_whose_checkout_carries_the_role_runs_the_role_and_copies_nothing_else(scratch, fake, bench_less, monkeypatch):
    _conf(scratch, monkeypatch)
    _role_answers(fake, "school.example.test", lease=True)
    seen = _sent(fake, "box-004", scratch, monkeypatch)
    assert cli.main(["deploy-agent", "box-004"]) == 0
    copied = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-004"]
    assert copied == [deploy.AGENT_SECRET_FILE, deploy.AGENT_BLOCK_FILE]                 # no script, no unit: the role installs those
    assert seen[deploy.AGENT_SECRET_FILE][1] == "0600" and seen[deploy.AGENT_BLOCK_FILE][1] == "0600"
    block = yaml.safe_load(seen[deploy.AGENT_BLOCK_FILE][0])
    assert block["fleet_agent_report"] is True and block["fleet_agent_lease"] is True    # the lease it had, kept
    ran = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004"]
    assert any("runrole fleet_agent" in r for r in ran) and any("fleet-agent report" in r for r in ran)
    assert not any("enable --now" in r for r in ran)


def test_deploy_agent_on_a_box_without_the_role_copies_the_agent_as_before(scratch, fake, bench_less, monkeypatch):
    _conf(scratch, monkeypatch)
    fake.hosts["school.example.test"]["run"]["systemctl daemon-reload"] = (0, "reported: ok")
    assert cli.main(["deploy-agent", "box-004"]) == 0
    copied = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-004"]
    assert "/usr/local/sbin/fleet-agent" in copied and deploy.AGENT_BLOCK_FILE not in copied


def test_a_role_run_that_fails_fails_the_command_and_sends_no_report(scratch, fake, bench_less, monkeypatch):
    _conf(scratch, monkeypatch)
    _role_answers(fake, "school.example.test", role_rc=2)
    assert cli.main(["deploy-agent", "box-004"]) == 1
    ran = [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == "box-004"]
    assert not any("fleet-agent report" in r for r in ran)


def test_lease_deploy_by_the_role_keeps_whether_the_box_reports(scratch, fake, monkeypatch):
    """A shop that runs its lease only today keeps running its lease only: the role takes over what the
    command set, and switches on no report and no nightly upgrade the box never had."""
    from fleet_tool import lease
    _conf(scratch, monkeypatch)
    monkeypatch.setattr(lease, "pub_path", lambda: scratch / "fleet-lease.pub")
    monkeypatch.setattr(lease, "codes_dir", lambda: scratch)
    (scratch / "fleet-lease.pub").write_text("pub\n")
    (scratch / "box-002.code").write_text("code\n")
    monkeypatch.setattr(lease, "code_secret", lambda box_id: "code")
    _role_answers(fake, "shop.example.test", lease=True, reports=False)
    seen = _sent(fake, "box-002", scratch, monkeypatch)
    monkeypatch.setattr(lease, "scp_to", lambda box, src, dest, mode="0755": fake.scp_to(box, src, dest, mode))
    assert cli.main(["lease", "deploy", "box-002"]) == 0
    copied = [c[3] for c in fake.calls if c[0] == "scp_to" and c[1] == "box-002"]
    assert "/etc/iiab/fleet-lease.pub" in copied and "/etc/iiab/fleet-lease.code" in copied
    assert not [c for c in copied if c.startswith(("/usr/local/sbin/", "/etc/systemd/system/"))]
    block = yaml.safe_load(seen[deploy.AGENT_BLOCK_FILE][0])
    assert block["fleet_agent_lease"] is True and block["fleet_agent_report"] is False


def _splice(tmp_path, local_vars: str | None, block: str):
    lv, blk = tmp_path / "local_vars.yml", tmp_path / "fleet-agent.block"
    if local_vars is not None:
        lv.write_text(local_vars)
        os.chmod(lv, 0o640)
    blk.write_text(block)
    r = subprocess.run([sys.executable, "-I", "-c", deploy.SPLICE_PY, str(blk), deploy.BLOCK_BEGIN, deploy.BLOCK_END],
                       env={**os.environ, "FLEET_LOCAL_VARS": str(lv)}, capture_output=True, text=True)
    return r, lv


def _block(n):
    return f"{deploy.BLOCK_BEGIN}\nfleet_agent_install: True\nfleet_agent_settings:\n  FLEET_BOX_ID: \"box-00{n}\"\n{deploy.BLOCK_END}\n"


def test_the_block_is_added_once_then_replaced_and_the_rest_of_local_vars_is_kept(tmp_path):
    r, lv = _splice(tmp_path, "kiwix_install: True\nkiwix_enabled: True", _block(1))
    assert r.returncode == 0 and "changed" in r.stdout
    assert lv.read_text() == "kiwix_install: True\nkiwix_enabled: True\n\n" + _block(1)
    assert oct(lv.stat().st_mode & 0o777) == "0o640"
    r, lv = _splice(tmp_path, None, _block(2))
    assert lv.read_text() == "kiwix_install: True\nkiwix_enabled: True\n\n" + _block(2)
    r, lv = _splice(tmp_path, None, _block(2))
    assert "unchanged" in r.stdout and lv.read_text().count(deploy.BLOCK_BEGIN) == 1
    assert not (tmp_path / "fleet-agent.block").exists()


def test_a_block_with_no_end_line_leaves_local_vars_untouched(tmp_path):
    broken = "a: 1\n" + deploy.BLOCK_BEGIN + "\nfleet_agent_install: True\n"
    r, lv = _splice(tmp_path, broken, _block(1))
    assert r.returncode != 0 and lv.read_text() == broken


def test_the_role_is_wired_into_iiab_off_by_default_and_on_in_the_fleet_profiles():
    defaults = yaml.safe_load((REPO / "vars" / "default_vars.yml").read_text())
    assert defaults["fleet_agent_install"] is False and defaults["fleet_agent_enabled"] is False
    assert "      - fleet_agent\n" in (REPO / "roles" / "0-init" / "tasks" / "validate_vars.yml").read_text()
    stage = (REPO / "roles" / "6-generic-apps" / "tasks" / "main.yml").read_text()
    assert "    name: fleet_agent\n  when: fleet_agent_install and not is_proot\n" in stage
    for p in sorted((REPO / "vars").glob("local_vars_fleet_box*.yml")):
        v = yaml.safe_load(p.read_text())
        assert v["fleet_agent_install"] is True and v["fleet_agent_enabled"] is True, p.name


REFRESH = "git fetch -q origin master"                  # in the command that brings a box's checkout to master


def _ran(fake, box_id):
    return [c[2] for c in fake.calls if c[0] == "run_on" and c[1] == box_id]


def test_by_role_brings_the_checkout_to_master_before_it_looks_for_the_role(scratch, fake, monkeypatch):
    _conf(scratch, monkeypatch)
    _role_answers(fake, "shop.example.test")
    fake.hosts["shop.example.test"]["run"][REFRESH] = (0, "IIAB-OK 73a75f9")
    assert cli.main(["deploy-agent", "box-002", "--by-role"]) == 0
    ran = _ran(fake, "box-002")
    refreshed = next(i for i, r in enumerate(ran) if REFRESH in r)
    looked = next(i for i, r in enumerate(ran) if "roles/fleet_agent/tasks" in r)
    assert refreshed < looked and any("runrole fleet_agent" in r for r in ran)


def test_without_by_role_the_checkout_is_left_as_it_is(scratch, fake, monkeypatch):
    _conf(scratch, monkeypatch)
    _role_answers(fake, "shop.example.test")
    assert cli.main(["deploy-agent", "box-002"]) == 0
    assert not [r for r in _ran(fake, "box-002") if REFRESH in r]


def test_by_role_refuses_a_checkout_it_cannot_bring_to_master_and_writes_nothing(scratch, fake, monkeypatch):
    _conf(scratch, monkeypatch)
    _role_answers(fake, "shop.example.test")
    fake.hosts["shop.example.test"]["run"][REFRESH] = (1, "IIAB-DIRTY")
    with pytest.raises(SystemExit, match="not brought to master"):
        cli.main(["deploy-agent", "box-002", "--by-role"])
    assert not [c for c in fake.calls if c[0] == "scp_to" and c[1] == "box-002"]
    assert not [r for r in _ran(fake, "box-002") if "runrole" in r]


def test_by_role_refuses_a_box_on_an_edition_that_lacks_the_role_and_writes_nothing(scratch, fake, bench_less, monkeypatch):
    _conf(scratch, monkeypatch)
    run = fake.hosts["school.example.test"]["run"]
    run["fleet-edition.moving"] = (0, "still")
    run[REFRESH] = (0, "IIAB-EDITION 48a1f21 edition-2026.12")          # an edition's checkout is not moved
    with pytest.raises(SystemExit, match=r"next edition\); nothing was written"):
        cli.main(["deploy-agent", "box-004", "--by-role"])
    assert not [c for c in fake.calls if c[0] == "scp_to" and c[1] == "box-004"]


def test_lease_deploy_by_role_brings_the_checkout_to_master_too(scratch, fake, monkeypatch):
    from fleet_tool import lease
    _conf(scratch, monkeypatch)
    monkeypatch.setattr(lease, "pub_path", lambda: scratch / "fleet-lease.pub")
    monkeypatch.setattr(lease, "codes_dir", lambda: scratch)
    (scratch / "fleet-lease.pub").write_text("pub\n")
    (scratch / "box-002.code").write_text("code\n")
    monkeypatch.setattr(lease, "code_secret", lambda box_id: "code")
    _role_answers(fake, "shop.example.test", lease=True)
    fake.hosts["shop.example.test"]["run"][REFRESH] = (0, "IIAB-OK 73a75f9")
    monkeypatch.setattr(lease, "scp_to", lambda box, src, dest, mode="0755": fake.scp_to(box, src, dest, mode))
    assert cli.main(["lease", "deploy", "box-002", "--by-role"]) == 0
    ran = _ran(fake, "box-002")
    assert [r for r in ran if REFRESH in r] and any("runrole fleet_agent" in r for r in ran)
