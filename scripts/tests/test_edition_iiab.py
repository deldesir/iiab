"""edition-run.sh against IIAB's own rules: a stage's run passes 0-init's checks (run by real Ansible on
the real vars/default_vars.yml and a stock local_vars profile), an older commit's runrole is given the line
that holds roles back, a checkout cut short is put back whole, a role that never writes to the state file
is run where a move reaches it, and a promotion that cannot be recorded is not called done."""
import re
import shutil
from pathlib import Path

import pytest

from test_edition_run import Lab, _git

REPO = Path(__file__).resolve().parents[2]                # the checkout: roles/0-init, vars/, runrole
ANSIBLE = shutil.which("ansible-playbook") or "/usr/local/bin/ansible-playbook"
RUNROLE_LINE = next(ln for ln in (REPO / "runrole").read_text().splitlines() if "RUNROLE_EXTRA_VARS" in ln and ln.startswith("[["))
REC = "- lineinfile:\n    path: '{{ iiab_state_file }}'\n    line: '@_installed: True'\n"   # how IIAB's roles record themselves


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def rec(role: str) -> str:
    return REC.replace("@", role)


# runrole as the real one up to Ansible: its extra vars built as runrole builds them, then IIAB's own 0-init
# checks (vars_files as run-one-role.yml has them); the role itself only recorded
REAL_ISH_RUNROLE = r"""#!/bin/bash
flag=""; [ "$1" = --reinstall ] && { flag="$1 "; shift; }
echo "$flag$1 $(git rev-parse --short HEAD)" >> "@CALLS@"
ARGS="{\"skip_role_on_error\":False,"
@LINE@
ARGS="$ARGS\"role_to_run\":\"$1\"}"
cat > "@TMP@/validate.yml" <<EOF
- hosts: localhost
  connection: local
  gather_facts: false
  vars_files: ["@REPO@/vars/default_vars.yml", "@ETC@/local_vars.yml", "@ETC@/iiab_state.yml"]
  tasks:
    - include_tasks: "@REPO@/roles/0-init/tasks/validate_vars.yml"
EOF
ANSIBLE_LOCALHOST_WARNING=False "@ANSIBLE@" -i localhost, "@TMP@/validate.yml" --extra-vars "$ARGS" > "@TMP@/ansible-$1.out" 2>&1 || exit 2
exit 0
"""


def _stock_box(lab: Lab, profile: str, never: set[str]):
    """The box's settings: a stock profile over the real defaults; its state: every role they install but `never`."""
    (lab.etc / "local_vars.yml").write_text((REPO / "vars" / profile).read_text())
    d: dict = {}
    for fn in (REPO / "vars/default_vars.yml", REPO / "vars" / profile):
        for ln in fn.read_text().splitlines():
            m = re.match(r"^([a-z0-9_]+)_(install|enabled):\s*(\S+)", ln)
            if m:
                d.setdefault(m.group(1), {})[m.group(2)] = m.group(3)
    (lab.etc / "iiab_state.yml").write_text("".join(f"{k}_installed: True\n" for k, v in d.items() if v.get("install", "").lower() == "true" and k not in never))


@pytest.mark.skipif(not Path(ANSIBLE).exists(), reason="needs ansible-playbook to run IIAB's 0-init checks")
def test_a_stage_holding_back_a_role_its_settings_enable_passes_iiabs_own_checks(lab):
    """A stock Ubuntu 24.04 box: transmission_install and transmission_enabled True, but stage 8 never installs it
    there (its when: excludes ubuntu-2404). Held back for the stage's run, it is held back enabled False too, which
    0-init's check (no X_install False with X_enabled True) accepts."""
    stage8 = ("- name: TRANSMISSION\n  include_role:\n    name: transmission\n"
              "  when: transmission_install and not (os_ver == \"ubuntu-2404\" or os_ver == \"ubuntu-2504\") and not is_proot\n"
              "- name: AWSTATS\n  include_role:\n    name: awstats\n  when: awstats_install and not is_proot\n")
    ca = lab.commit({"roles/8-mgmt-tools/tasks/main.yml": stage8 + "# 1\n", "roles/transmission/tasks/install.yml": rec("transmission"),
                     "roles/awstats/tasks/install.yml": rec("awstats")}, "the install's commit")
    cb = lab.commit({"roles/8-mgmt-tools/tasks/main.yml": stage8 + "# 2\n"}, "the edition: the stage changed")
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "reset", "-q", "--hard", ca)
    _stock_box(lab, "local_vars_medium.yml", never={"transmission"})
    rr = lab.tmp / "runrole"
    rr.write_text(REAL_ISH_RUNROLE.replace("@CALLS@", str(lab.calls)).replace("@LINE@", RUNROLE_LINE).replace("@TMP@", str(lab.tmp))
                  .replace("@REPO@", str(REPO)).replace("@ETC@", str(lab.etc)).replace("@ANSIBLE@", ANSIBLE))
    rr.chmod(0o755)
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="8-mgmt-tools"))
    said = (lab.tmp / "ansible-8-mgmt-tools.out").read_text() if (lab.tmp / "ansible-8-mgmt-tools.out").exists() else ""
    assert rc == 0 and verdict.startswith("EDITION-OK"), (verdict, re.findall(r"DISALLOWED[^\n]*", said))
    assert lab.run("rollback")[1].startswith("EDITION-ROLLBACK-OK")


def _noexec_dir():
    """A directory on a filesystem mounted noexec, as a box's /tmp may be (here /run), or None."""
    import os
    import subprocess
    opts = subprocess.run(["findmnt", "-no", "OPTIONS", "/run"], capture_output=True, text=True).stdout
    if "noexec" not in opts.split(",") or not os.access("/run", os.W_OK):
        return None
    d = Path("/run") / f"edition-test-{os.getpid()}"
    d.mkdir(exist_ok=True)
    return d


@pytest.mark.parametrize("noexec", [False, True], ids=["tmp", "noexec-tmp"])
def test_an_older_commits_runrole_is_given_the_line_that_holds_roles_back(lab, noexec):
    """A way back to a commit whose runrole does not read RUNROLE_EXTRA_VARS: the stage runs through a copy of that
    runrole given the line, with bluetooth (never installed here) held back; the copy is read by bash, so a temporary
    directory mounted noexec does not stop it. The stage's own when: decides the rest."""
    tmp = _noexec_dir() if noexec else None
    if noexec and tmp is None:
        pytest.skip("no writable noexec filesystem here")
    stage4 = ("- name: BLUETOOTH\n  include_role:\n    name: bluetooth\n  when: bluetooth_install and rpi_model != \"none\"\n"
              "- name: USB_LIB\n  include_role:\n    name: usb_lib\n  when: usb_lib_install\n")
    old_rr = ('#!/bin/bash\nARGS="--extra-vars {\\"skip_role_on_error\\":False,"\n'
              'echo "$1 $(git rev-parse --short HEAD) $ARGS" >> "@CALLS@"\nexit 0\n').replace("@CALLS@", str(lab.calls))
    new_rr = old_rr.replace('ARGS="--extra-vars {\\"skip_role_on_error\\":False,"\n', 'ARGS="--extra-vars {\\"skip_role_on_error\\":False,"\n' + RUNROLE_LINE + "\n")

    def commit(files, msg):                       # runrole committed executable, as the fork has it
        for rel, text in files.items():
            (lab.seed / rel).parent.mkdir(parents=True, exist_ok=True)
            (lab.seed / rel).write_text(text)
        (lab.seed / "runrole").chmod(0o755)
        _git(lab.seed, "add", "-A")
        _git(lab.seed, "commit", "-q", "-m", msg)
        _git(lab.seed, "push", "-q", "origin", "HEAD:master")
        return _git(lab.seed, "rev-parse", "HEAD")
    ca = commit({"roles/4-server-options/tasks/main.yml": stage4 + "# 1\n", "roles/bluetooth/tasks/install.yml": rec("bluetooth"),
                 "roles/usb_lib/tasks/install.yml": rec("usb_lib"), "runrole": old_rr}, "the install's commit, an older runrole")
    cb = commit({"roles/4-server-options/tasks/main.yml": stage4 + "# 2\n", "runrole": new_rr}, "the edition: runrole reads the line")
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "reset", "-q", "--hard", ca)
    (lab.etc / "local_vars.yml").write_text("bluetooth_install: True\nbluetooth_enabled: False\nusb_lib_install: True\nusb_lib_enabled: True\n")
    (lab.etc / "iiab_state.yml").write_text("kiwix_installed: True\nkolibri_installed: True\nusb_lib_installed: True\n")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="4-server-options"), RUNROLE="./runrole")
    assert rc == 0 and verdict.startswith("EDITION-OK"), log
    lab.ran()
    rc, verdict, log = lab.run("rollback", RUNROLE="./runrole", **({"TMPDIR": str(tmp)} if tmp else {}))
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK"), log
    stage_run = next(c for c in lab.ran() if c.startswith("4-server-options"))
    assert stage_run.split()[1] == ca[:7] and '"bluetooth_install":False,"bluetooth_enabled":False,' in stage_run, stage_run
    assert not list(lab.tmp.glob("runrole.*")), "the copy is removed after the stage's run"


def test_a_checkout_cut_after_it_wrote_a_new_file_is_put_back_whole(lab):
    """The edition adds a file; the cut came while git wrote it: on disk, untracked at the old commit. The way back
    removes it, so the next move's checkout is not stopped by it."""
    c1 = lab.commit({"roles/kiwix/tasks/main.yml": "kiwix: 3\n", "roles/kiwix/tasks/added.yml": "- debug: msg=new in the edition\n"}, "adds a file")
    _git(lab.box, "fetch", "-q", "origin")
    Path(str(lab.stamp) + ".moving").write_text(f"DIRECTION=forward\nTO_COMMIT={c1}\nFROM_COMMIT={lab.c0}\nFROM_BRANCH=master\nPOP=0001\n"
                                                "ROLES=kiwix\nREINSTALL=\nSERVICES=\nENABLED=\nSTAGE=\n")
    (lab.box / "roles/kiwix/tasks/added.yml").write_text("- debug: msg=new in")
    (lab.box / ".git" / "index.lock").write_text("")
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK") and not (lab.box / "roles/kiwix/tasks/added.yml").exists(), log
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c1, run="kiwix kolibri nginx"), RESUME=lab.pause())
    assert rc == 0 and verdict.startswith("EDITION-OK"), log


def test_a_role_that_never_writes_to_the_state_file_runs_where_a_move_reaches_it(lab):
    """roles/uv registers a variable called uv_installed and never writes a state line: no state file names it,
    so it counts as carried wherever a move reaches it."""
    text = "- command: uv --version\n  register: uv_installed\n"
    ca = lab.commit({"roles/uv/tasks/main.yml": text}, "uv")
    cb = lab.commit({"roles/uv/tasks/main.yml": text + "# uv bumped\n"}, "the edition bumps uv")
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "reset", "-q", "--hard", ca)
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="uv kiwix kolibri nginx"))
    assert rc == 0 and verdict.startswith("EDITION-OK") and any(c.startswith("uv ") for c in lab.ran()), log


def test_a_promotion_whose_stamp_cannot_be_written_is_not_called_done(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    Path(str(lab.stamp) + ".new").mkdir()                                       # as a full disk refuses the file
    rc, verdict, log = lab.run("upgrade", lab.manifest(line="long", until="2028-06-30"))
    assert rc == 1 and "could not be recorded" in verdict and lab.stamped()["LINE"] == "current", log


def test_a_role_that_writes_to_the_state_file_by_its_path_is_run_only_where_installed(lab):
    """social-code writes its installed line to /etc/iiab/iiab_state.yml by path, not by iiab_state_file: it records
    itself all the same, so a box that never installed it does not run it (runrole would install it)."""
    text = "- name: Record\n  lineinfile:\n    path: /etc/iiab/iiab_state.yml\n    line: 'social_code_installed: True'\n"
    ca = lab.commit({"roles/social-code/tasks/install.yml": text}, "social-code")
    cb = lab.commit({"roles/social-code/tasks/install.yml": text + "# bumped\n"}, "the edition changes social-code")
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "reset", "-q", "--hard", ca)
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="social-code kiwix kolibri nginx"))
    assert rc == 0 and verdict.startswith("EDITION-OK") and not any(c.startswith("social-code") for c in lab.ran()), log
    assert "role social-code, named by iiab-2026.12, is not installed here: not run" in log
