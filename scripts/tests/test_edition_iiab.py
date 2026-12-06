"""edition-run.sh against IIAB's own ways: a role named plainly runs only where the box installed it (whatever
its files say of the state file), a role marked + runs wherever the move reaches it, a stage is never run, a
checkout cut short is put back whole, and a promotion that cannot be recorded is not called done."""
from pathlib import Path

import pytest

from test_edition_run import Lab, _git


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


def _role_changed(lab, role, text):
    """The box at a commit carrying `role`; the edition's commit changes it."""
    ca = lab.commit({f"roles/{role}/tasks/main.yml": text}, role)
    cb = lab.commit({f"roles/{role}/tasks/main.yml": text + "# changed\n"}, f"the edition changes {role}")
    _git(lab.box, "fetch", "-q", "origin")
    _git(lab.box, "reset", "-q", "--hard", ca)
    return cb


@pytest.mark.parametrize("role,text", [
    ("social-code", "- lineinfile:\n    path: /etc/iiab/iiab_state.yml\n    line: 'social_code_installed: True'\n"),   # records itself by path
    ("uv", "- command: uv --version\n  register: uv_installed\n"),                                                    # records nothing
])
def test_a_role_named_plainly_runs_only_where_the_box_installed_it(lab, role, text):
    """runrole would install a role the box never had: a plain name never runs it there, whatever its files say."""
    cb = _role_changed(lab, role, text)
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run=f"{role} kiwix kolibri nginx"))
    assert rc == 0 and verdict.startswith("EDITION-OK") and not any(c.startswith(role) for c in lab.ran()), log
    assert f"role {role}, named by iiab-2026.12, is not installed here: not run" in log


def test_a_role_marked_plus_runs_wherever_the_move_reaches_it(lab):
    cb = _role_changed(lab, "hardening", "fail2ban: 1\n")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="+hardening kiwix kolibri nginx"))
    assert rc == 0 and verdict.startswith("EDITION-OK") and f"hardening {cb[:7]}" in lab.ran(), log
    assert lab.run("rollback")[1].startswith("EDITION-ROLLBACK-OK") and lab.ran()[0].startswith("hardening ")   # and again on the way back


def test_a_stage_is_never_run_and_never_stops_a_move(lab):
    """A stage includes roles by conditions no box can all foresee: a move never runs one, named or not."""
    cb = lab.commit({"roles/3-base-server/tasks/main.yml": "- include_role:\n    name: nginx\n"}, "the stage changed")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="3-base-server kiwix kolibri"))
    assert rc == 0 and verdict.startswith("EDITION-OK") and not any(c.startswith("3-base-server") for c in lab.ran()), log
    assert "stage 3-base-server, named by iiab-2026.12: a move never runs a stage, not run" in log
    assert "stages changed (a move runs none): 3-base-server" in log


@pytest.mark.parametrize("run,reinstall,why", [("+3-base-server kiwix", "", "a move never runs a stage"),
                                               ("kiwix", "+kolibri", "a move installs nothing new")])
def test_a_mark_on_a_stage_or_on_a_role_to_install_again_is_refused(lab, run, reinstall, why):
    rc, verdict, log = lab.run("upgrade", lab.manifest(run=run, reinstall=reinstall))
    assert rc == 1 and why in verdict and lab.head() == (lab.c0, "master"), log


def test_a_checkout_cut_after_it_wrote_a_new_file_is_put_back_whole(lab):
    """The edition adds a file; the cut came while git wrote it: on disk, untracked at the old commit. The way back
    removes it, so the next move's checkout is not stopped by it."""
    c1 = lab.commit({"roles/kiwix/tasks/main.yml": "kiwix: 3\n", "roles/kiwix/tasks/added.yml": "- debug: msg=new in the edition\n"}, "adds a file")
    _git(lab.box, "fetch", "-q", "origin")
    Path(str(lab.stamp) + ".moving").write_text(f"DIRECTION=forward\nTO_COMMIT={c1}\nFROM_COMMIT={lab.c0}\nFROM_BRANCH=master\nPOP=0001\n"
                                                "ROLES=kiwix\nREINSTALL=\nSERVICES=\nENABLED=\n")
    (lab.box / "roles/kiwix/tasks/added.yml").write_text("- debug: msg=new in")
    (lab.box / ".git" / "index.lock").write_text("")
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK") and not (lab.box / "roles/kiwix/tasks/added.yml").exists(), log
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=c1, run="kiwix kolibri nginx"), RESUME=lab.pause())
    assert rc == 0 and verdict.startswith("EDITION-OK"), log


def test_a_promotion_whose_stamp_cannot_be_written_is_not_called_done(lab):
    assert lab.run("upgrade", lab.manifest())[0] == 0
    Path(str(lab.stamp) + ".new").mkdir()                                       # as a full disk refuses the file
    rc, verdict, log = lab.run("upgrade", lab.manifest(line="long", until="2028-06-30"))
    assert rc == 1 and "could not be recorded" in verdict and lab.stamped()["LINE"] == "current", log


def test_a_way_back_to_a_commit_from_before_a_plus_role_came_ends(lab):
    """The edition brings hardening, marked +: it runs on the way up; at the commit the box returns to there is no such
    role, so the way back has nothing of it to run, and ends."""
    cb = lab.commit({"roles/hardening/tasks/main.yml": "fail2ban: 1\n"}, "hardening comes")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="+hardening kiwix kolibri nginx"))
    assert rc == 0 and f"hardening {cb[:7]}" in lab.ran(), log
    rc, verdict, log = lab.run("rollback")
    assert rc == 0 and verdict.startswith("EDITION-ROLLBACK-OK") and lab.head() == (lab.c0, "master"), log
    assert "role hardening is not in this commit: nothing to run here" in log


def test_a_failed_move_that_ran_a_new_plus_role_returns_the_box(lab):
    cb = lab.commit({"roles/hardening/tasks/main.yml": "fail2ban: 1\n"}, "hardening comes")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="+hardening kiwix kolibri nginx"), FAIL_ROLES=f"kiwix@{cb[:7]}")
    assert rc == 1 and "the box is back at" in verdict and "failed too" not in verdict and lab.head() == (lab.c0, "master"), log
    assert not Path(str(lab.stamp) + ".moving").exists()


def test_a_role_marked_plus_and_named_to_install_again_is_refused(lab):
    rc, verdict, log = lab.run("upgrade", lab.manifest(run="+kiwix", reinstall="kiwix"))
    assert rc == 1 and "a move installs nothing new" in verdict and lab.head() == (lab.c0, "master"), log


def test_a_named_role_its_target_does_not_carry_is_not_run_and_not_said_run(lab):
    """kolibri's directory goes at the edition's commit (removed, or renamed): named, it is said not run, the verdict
    and the record name only what ran, and the way back does not ask for it."""
    _git(lab.seed, "rm", "-q", "-r", "roles/kolibri")
    cb = lab.commit({}, "kolibri goes")
    rc, verdict, log = lab.run("upgrade", lab.manifest(commit=cb, run="kiwix kolibri nginx"))
    assert rc == 0 and verdict.startswith("EDITION-OK") and "roles run: kiwix" in verdict and "kolibri" not in verdict.split("roles run:")[1], log
    assert "role kolibri, named by iiab-2026.12, is not in its commit: not run" in log and lab.history()[-1]["RUN"] == "kiwix"
