"""roles/git_files: files copied from a git repository to set places, never deleted, never copied over
a change made on the box. The runs below play the role on localhost against a scratch repository."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[2] / "roles"
ROLE = ROLES / "git_files"
PLAYBOOK = shutil.which("ansible-playbook")
needs_ansible = pytest.mark.skipif(not PLAYBOOK or not shutil.which("git"), reason="ansible-playbook and git")


def test_the_defaults_name_no_repository_and_no_file():
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert defaults["git_files_repo"] == "" and defaults["git_files_list"] == []
    assert defaults["git_files_overwrite"] is False
    assert defaults["git_files_timers"] == [] and defaults["git_files_packages"] == [] and defaults["git_files_secrets"] == []
    assert defaults["git_files_merge"] == []
    assert set(defaults) == {"git_files_repo", "git_files_version", "git_files_dir", "git_files_list", "git_files_overwrite", "git_files_packages",
                             "git_files_secrets", "git_files_timers", "git_files_merge"}


def test_no_port_or_web_page():
    text = "\n".join(p.read_text() for p in ROLE.rglob("*.yml"))
    for word in ("nginx", "listen"):
        assert word not in text, word


def test_the_units_of_a_timer_hold_its_command_and_its_time():
    jinja2 = pytest.importorskip("jinja2")
    timer = {"name": "tidy", "command": "/usr/local/sbin/tidy --all", "calendar": "*-*-* 02:10:00"}
    service, clock = (jinja2.Template((ROLE / "templates" / f"git-files.{kind}.j2").read_text()) for kind in ("service", "timer"))
    text = service.render(item=[timer, "service"])
    assert "\nExecStart=/usr/local/sbin/tidy --all\n" in text and "\nTimeoutStartSec=1h\n" in text
    assert "\nTimeoutStartSec=30min\n" in service.render(item=[dict(timer, timeout="30min"), "service"])
    assert "[Install]" not in text                       # only the timer starts it
    assert "\nOnCalendar=*-*-* 02:10:00\n" in clock.render(item=[timer, "timer"])


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)


@pytest.fixture
def box(tmp_path):
    """A repository with a file and a folder, and the places on the 'box' they go to."""
    repo = tmp_path / "repo"
    (repo / "tools" / "sub").mkdir(parents=True)
    (repo / "notes.txt").write_text("notes v1\n")
    (repo / "tools" / "run.sh").write_text("#!/bin/sh\necho v1\n")
    (repo / "tools" / "run.sh").chmod(0o755)
    (repo / "tools" / "sub" / "deep.txt").write_text("deep v1\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "first")
    place = tmp_path / "place"
    (place / "tools").mkdir(parents=True)
    (place / "tools" / "written-by-the-tools.log").write_text("kept\n")     # not in the repository
    return {"tmp": tmp_path, "repo": repo, "place": place}


def play(box, *options, check=False, only=None, **extra):
    """Plays the role, or one file of its tasks."""
    values = {
        "git_files_install": True, "git_files_enabled": True, "git_files_overwrite": False,
        "git_files_repo": f"file://{box['repo']}", "git_files_version": "main",
        "git_files_dir": str(box["tmp"] / "clone"),
        "git_files_list": [{"src": "notes.txt", "dest": str(box["place"] / "notes.txt")},
                           {"src": "tools/", "dest": str(box["place"] / "tools")}],
        "iiab_state_file": str(box["tmp"] / "iiab_state.yml"), "iiab_ini_file": str(box["tmp"] / "iiab.ini"),
        "skip_role_on_error": False,
    }
    values.update(extra)
    (box["tmp"] / "vars.json").write_text(json.dumps(values))
    (box["tmp"] / "iiab_state.yml").touch()
    (box["tmp"] / "play.yml").write_text("- hosts: localhost\n  gather_facts: false\n" + (
        f"  tasks: [include_role: {{name: git_files, tasks_from: {only}}}]\n" if only else "  roles: [git_files]\n"))
    (box["tmp"] / "ansible.cfg").write_text("[defaults]\n")    # not the repository's own, which names the box's Python
    env = dict(os.environ, ANSIBLE_CONFIG=str(box["tmp"] / "ansible.cfg"), ANSIBLE_ROLES_PATH=str(ROLES), ANSIBLE_LIBRARY=str(ROLES.parent / "modules"),
               ANSIBLE_PYTHON_INTERPRETER="auto_silent", ANSIBLE_NOCOLOR="1", ANSIBLE_LOCALHOST_WARNING="false",
               ANSIBLE_INVENTORY_UNPARSED_WARNING="false", ANSIBLE_RETRY_FILES_ENABLED="false")
    # Played by root, the role would stop the timers of the machine the tests run on, so it sees an empty folder of units instead.
    alone = ["unshare", "-m", "sh", "-ec", 'mount -t tmpfs none /etc/systemd/system; exec "$@"', "sh"] if os.geteuid() == 0 else []
    run = subprocess.run([*alone, PLAYBOOK, "-i", "localhost,", "-c", "local", "-e", f"@{box['tmp'] / 'vars.json'}",
                          *(["--check"] if check else []), *options, str(box["tmp"] / "play.yml")],
                         capture_output=True, text=True, env=env, timeout=300,
                         cwd=box["tmp"])
    recap = next((line for line in run.stdout.splitlines() if line.startswith("localhost")), "")
    return run.returncode, run.stdout + run.stderr, recap


def read(box, name):
    return (box["place"] / name).read_text()


@needs_ansible
def test_the_first_run_copies_every_tracked_file_and_leaves_the_rest_of_the_folder(box):
    rc, out, _ = play(box)
    assert rc == 0, out
    assert read(box, "notes.txt") == "notes v1\n" and read(box, "tools/sub/deep.txt") == "deep v1\n"
    assert os.stat(box["place"] / "tools" / "run.sh").st_mode & stat.S_IXUSR      # the mode the clone gives it
    assert read(box, "tools/written-by-the-tools.log") == "kept\n"
    assert stat.S_IMODE(os.stat(box["tmp"] / "clone").st_mode) == 0o700
    assert "git_files_installed: True" in (box["tmp"] / "iiab_state.yml").read_text()


@needs_ansible
def test_a_second_run_changes_nothing(box):
    assert play(box)[0] == 0
    rc, out, recap = play(box)
    assert rc == 0 and "changed=0" in recap, out


@needs_ansible
def test_a_change_made_on_the_box_stops_the_run_and_is_kept(box):
    assert play(box)[0] == 0
    (box["place"] / "tools" / "run.sh").write_text("#!/bin/sh\necho changed on the box\n")
    (box["repo"] / "notes.txt").write_text("notes v2\n")
    git(box["repo"], "commit", "-q", "-am", "second")
    rc, out, _ = play(box)
    assert rc != 0 and "CHANGED ON THE BOX SINCE THE LAST RUN" in out and "run.sh" in out
    assert read(box, "tools/run.sh") == "#!/bin/sh\necho changed on the box\n"
    assert read(box, "notes.txt") == "notes v1\n"                              # nothing at all was copied


@needs_ansible
def test_overwrite_copies_over_a_change_made_on_the_box(box):
    assert play(box)[0] == 0
    (box["place"] / "notes.txt").write_text("changed on the box\n")
    rc, out, _ = play(box, git_files_overwrite=True)
    assert rc == 0, out
    assert read(box, "notes.txt") == "notes v1\n"


@needs_ansible
def test_a_new_version_reaches_the_box_with_its_new_files(box):
    assert play(box)[0] == 0
    (box["repo"] / "notes.txt").write_text("notes v2\n")
    (box["repo"] / "tools" / "added.txt").write_text("added\n")
    git(box["repo"], "add", "-A")
    git(box["repo"], "commit", "-q", "-m", "second")
    rc, out, _ = play(box)
    assert rc == 0, out
    assert read(box, "notes.txt") == "notes v2\n" and read(box, "tools/added.txt") == "added\n"


@needs_ansible
def test_the_first_run_refuses_a_box_whose_files_differ_from_the_repository(box):
    (box["place"] / "notes.txt").write_text("a copy made by hand\n")
    rc, out, _ = play(box)
    assert rc != 0 and "notes.txt" in out
    assert read(box, "notes.txt") == "a copy made by hand\n"


@needs_ansible
def test_a_source_the_repository_does_not_hold_stops_the_run(box):
    rc, out, _ = play(box, git_files_list=[{"src": "missing.txt", "dest": str(box["place"] / "missing.txt")}])
    assert rc != 0 and not (box["place"] / "missing.txt").exists()


@needs_ansible
def test_a_destination_folder_that_is_missing_is_made_for_root_alone(box):
    rc, out, _ = play(box, git_files_list=[{"src": "tools", "dest": str(box["place"] / "new" / "tools")}])
    assert rc == 0, out
    assert read(box, "new/tools/sub/deep.txt") == "deep v1\n"
    assert stat.S_IMODE(os.stat(box["place"] / "new" / "tools" / "sub").st_mode) == 0o700


@needs_ansible
@pytest.mark.parametrize("item", [{"src": "../notes.txt", "dest": "/x"}, {"src": "/etc/passwd", "dest": "/x"},
                                  {"src": "notes.txt", "dest": "relative/path"}, {"src": "notes.txt", "dest": "/"},
                                  {"src": "notes.txt", "dest": "/srv/notes/"}, {"src": "notes.txt"}, "notes.txt"])
def test_a_source_outside_the_clone_or_a_destination_that_is_not_absolute_is_refused(box, item):
    rc, out, _ = play(box, git_files_list=[item])
    assert rc != 0 and "PLEASE SET 'git_files_repo' AND 'git_files_list'" in out


@needs_ansible
def test_disabled_the_role_leaves_every_file_where_it_is(box):
    assert play(box)[0] == 0
    (box["place"] / "notes.txt").write_text("changed on the box\n")
    rc, out, _ = play(box, git_files_enabled=False, git_files_repo="")
    assert rc == 0, out
    assert read(box, "notes.txt") == "changed on the box\n"


def commit(box, message="next"):
    git(box["repo"], "add", "-A")
    git(box["repo"], "commit", "-q", "-m", message)


@needs_ansible
def test_a_file_new_in_this_version_does_not_copy_over_a_different_file_already_there(box):
    assert play(box)[0] == 0
    (box["repo"] / "tools" / "added.txt").write_text("from the repository\n")
    commit(box)
    (box["place"] / "tools" / "added.txt").write_text("made on the box\n")
    rc, out, _ = play(box)
    assert rc != 0 and "added.txt" in out
    assert read(box, "tools/added.txt") == "made on the box\n"


@needs_ansible
def test_a_run_that_stops_after_the_clone_moved_leaves_the_next_run_clean(box):
    assert play(box)[0] == 0
    (box["repo"] / "notes.txt").unlink()
    (box["repo"] / "tools" / "run.sh").write_text("#!/bin/sh\necho v2\n")
    commit(box)
    rc, out, _ = play(box)                                       # notes.txt is gone from this version
    assert rc != 0 and "notes.txt" in out
    rc, out, _ = play(box, git_files_list=[{"src": "tools", "dest": str(box["place"] / "tools")}])
    assert rc == 0, out                                          # no file is taken for changed on the box
    assert read(box, "tools/run.sh") == "#!/bin/sh\necho v2\n"


@needs_ansible
def test_a_file_already_at_this_version_on_the_box_is_not_taken_for_a_change(box):
    assert play(box)[0] == 0
    (box["repo"] / "notes.txt").write_text("notes v2\n")
    commit(box)
    (box["place"] / "notes.txt").write_text("notes v2\n")          # as after a run that stopped halfway
    rc, out, _ = play(box)
    assert rc == 0, out


@needs_ansible
def test_a_link_or_a_folder_at_a_place_on_the_box_is_refused(box):
    (box["tmp"] / "elsewhere.txt").write_text("notes v1\n")
    (box["place"] / "notes.txt").symlink_to(box["tmp"] / "elsewhere.txt")
    rc, out, _ = play(box)
    assert rc != 0 and "NOT A PLAIN FILE ON THE BOX" in out
    assert (box["place"] / "notes.txt").is_symlink()
    (box["place"] / "notes.txt").unlink()
    (box["place"] / "notes.txt").mkdir()
    rc, out, _ = play(box)
    assert rc != 0 and "NOT A PLAIN FILE ON THE BOX" in out


@needs_ansible
def test_a_file_on_the_box_keeps_its_mode(box):
    (box["place"] / "notes.txt").write_text("notes v1\n")
    (box["place"] / "notes.txt").chmod(0o600)
    assert play(box)[0] == 0
    (box["repo"] / "notes.txt").write_text("notes v2\n")
    commit(box)
    rc, out, recap = play(box)
    assert rc == 0, out
    assert read(box, "notes.txt") == "notes v2\n" and stat.S_IMODE(os.stat(box["place"] / "notes.txt").st_mode) == 0o600
    assert "changed=0" in play(box)[2]


@needs_ansible
def test_a_link_tracked_by_the_repository_is_refused(box):
    (box["repo"] / "tools" / "outside").symlink_to("/etc/hostname")
    commit(box)
    rc, out, _ = play(box)
    assert rc != 0 and "ONLY PLAIN FILES" in out and not (box["place"] / "tools" / "outside").exists()


@needs_ansible
def test_a_source_is_a_path_not_a_pattern(box):
    rc, out, _ = play(box, git_files_list=[{"src": "tools/*.sh", "dest": str(box["place"] / "x")}])
    assert rc != 0 and "NOT IN" in out and not (box["place"] / "x").exists()


@needs_ansible
def test_check_mode_reports_a_change_made_on_the_box(box):
    assert play(box)[0] == 0
    (box["place"] / "notes.txt").write_text("changed on the box\n")
    rc, out, _ = play(box, check=True)
    assert rc != 0 and "CHANGED ON THE BOX SINCE THE LAST RUN" in out
    assert read(box, "notes.txt") == "changed on the box\n"


def write(box, name, text):
    (box["repo"] / name).write_text(text)
    commit(box)


@needs_ansible
def test_a_json_file_that_does_not_parse_stops_the_run_before_any_copy(box):
    files = [{"src": "notes.txt", "dest": str(box["place"] / "notes.txt")},
             {"src": "settings.json", "dest": str(box["place"] / "settings.json")}]
    write(box, "settings.json", '{"a": 1,}\n')
    rc, out, _ = play(box, git_files_list=files)
    assert rc != 0 and "NOT VALID JSON" in out and "settings.json" in out, out
    assert not (box["place"] / "notes.txt").exists() and not (box["place"] / "settings.json").exists()
    write(box, "settings.json", '{"a": 1}\n')
    rc, out, _ = play(box, git_files_list=files)
    assert rc == 0, out
    assert json.loads(read(box, "settings.json")) == {"a": 1} and read(box, "notes.txt") == "notes v1\n"
    write(box, "settings.json", "")                     # an empty file is no JSON either
    write(box, "notes.txt", "notes v2\n")
    rc, out, _ = play(box, git_files_list=files)
    assert rc != 0 and "NOT VALID JSON" in out, out
    assert json.loads(read(box, "settings.json")) == {"a": 1} and read(box, "notes.txt") == "notes v1\n"


@needs_ansible
def test_two_files_for_one_place_are_refused(box):
    place = str(box["place"] / "notes.txt")
    rc, out, _ = play(box, git_files_list=[{"src": "notes.txt", "dest": place}, {"src": "tools/sub/deep.txt", "dest": place}])
    assert rc != 0 and not (box["place"] / "notes.txt").exists()
    rc, out, _ = play(box, git_files_list=[{"src": "tools", "dest": str(box["place"] / "t")},
                                          {"src": "tools/run.sh", "dest": str(box["place"] / "t" / "run.sh")}])
    assert rc != 0 and "two files for one place" in out


@needs_ansible
def test_files_the_checkout_converts_are_not_taken_for_a_change(box):
    (box["repo"] / ".gitattributes").write_text("*.txt text eol=crlf\n")
    commit(box)                                          # the clone checks the .txt files out with CRLF
    rc, out, _ = play(box)
    assert rc == 0, out
    assert (box["place"] / "notes.txt").read_bytes() == b"notes v1\r\n"
    rc, out, recap = play(box)
    assert rc == 0 and "changed=0" in recap, out


@needs_ansible
def test_a_place_left_out_of_the_list_for_a_while_is_not_taken_for_a_change(box):
    assert play(box)[0] == 0
    only_tools = [{"src": "tools", "dest": str(box["place"] / "tools")}]
    for version in ("notes v2\n", "notes v3\n"):
        (box["repo"] / "notes.txt").write_text(version)
        commit(box)
        assert play(box, git_files_list=only_tools)[0] == 0
    rc, out, _ = play(box)
    assert rc == 0, out
    assert read(box, "notes.txt") == "notes v3\n"


@needs_ansible
@pytest.mark.skipif(os.geteuid() != 0, reason="giving a file to another user needs root")
def test_a_file_on_the_box_keeps_its_owner(box):
    (box["place"] / "notes.txt").write_text("notes v1\n")
    os.chown(box["place"] / "notes.txt", 65534, 65534)
    assert play(box)[0] == 0
    (box["repo"] / "notes.txt").write_text("notes v2\n")
    commit(box)
    rc, out, _ = play(box)
    assert rc == 0, out
    info = os.stat(box["place"] / "notes.txt")
    assert read(box, "notes.txt") == "notes v2\n" and (info.st_uid, info.st_gid) == (65534, 65534)


@needs_ansible
@pytest.mark.parametrize("timer", [
    {"name": "Two words", "command": "/bin/true", "calendar": "daily"}, {"name": "tidy", "command": "true", "calendar": "daily"},
    {"name": "tidy", "command": "/bin/true"}, {"name": "../tidy", "command": "/bin/true", "calendar": "daily"}])
def test_a_timer_without_a_plain_name_a_full_command_and_a_time_is_refused(box, timer):
    rc, out, _ = play(box, git_files_timers=[timer])
    assert rc != 0 and "PLEASE GIVE EACH ITEM OF 'git_files_timers'" in out


SECRET = "open-sesame-0123"


def secrets(box, content, name="settings.json"):
    (box["tmp"] / "clone").mkdir(mode=0o700, exist_ok=True)         # its owner is the owner of what is written
    return [{"dest": str(box["place"] / "private" / name), "content": content}]


@needs_ansible
def test_the_role_writes_the_secrets_beside_the_files_it_copies(box):
    rc, out, _ = play(box, git_files_secrets=[{"dest": str(box["place"] / "private" / "settings.json"), "content": {"password": SECRET}}])
    assert rc == 0 and SECRET not in out
    assert json.loads(read(box, "private/settings.json")) == {"password": SECRET} and read(box, "notes.txt") == "notes v1\n"


@needs_ansible
def test_a_file_of_secrets_is_written_for_its_owner_alone_and_never_shown(box):
    wanted = {"user": "someone", "password": SECRET, "more": ["é", 1, True]}
    rc, out, _ = play(box, "-vvv", "--diff", only="secrets.yml", git_files_secrets=secrets(box, wanted) + secrets(box, f"password={SECRET}\n", "plain.txt"))
    assert rc == 0, out.replace(SECRET, "...")
    place = box["place"] / "private"
    assert json.loads((place / "settings.json").read_text()) == wanted
    assert (place / "plain.txt").read_text() == f"password={SECRET}\n"
    assert {stat.S_IMODE(os.stat(p).st_mode) for p in place.iterdir()} == {0o600}
    assert stat.S_IMODE(os.stat(place).st_mode) == 0o700
    assert SECRET not in out
    kept = [p for p in box["tmp"].rglob("*") if p.is_file() and p.name != "vars.json" and place not in p.parents and SECRET.encode() in p.read_bytes()]
    assert kept == []                                                   # no record, clone or temporary file holds it


@needs_ansible
def test_a_changed_secret_replaces_the_file_whatever_was_there(box):
    place = box["place"] / "private" / "settings.json"
    place.parent.mkdir()
    place.write_text("changed on the box")
    place.chmod(0o644)
    if os.geteuid() == 0:
        os.chown(place, 65534, 65534)
    for word in (SECRET, SECRET + "4"):
        rc, out, _ = play(box, "--diff", only="secrets.yml", git_files_secrets=secrets(box, {"password": word}))
        assert rc == 0 and SECRET not in out
        assert json.loads(place.read_text()) == {"password": word}
        assert (stat.S_IMODE(os.stat(place).st_mode), os.stat(place).st_uid) == (0o600, os.geteuid())
    rc, out, recap = play(box, only="secrets.yml", git_files_secrets=secrets(box, {"password": word}))
    assert rc == 0 and "changed=0" in recap


@needs_ansible
@pytest.mark.parametrize("entry", [
    {"dest": "/x/y"}, {"content": {"password": SECRET}}, {"dest": "relative", "content": {"password": SECRET}},
    {"dest": "/x/", "content": {"password": SECRET}}, {"dest": "/x/y", "content": ""}, SECRET, "a link", "a listed place", "a merged place"], ids=str)
def test_a_wrong_entry_stops_the_run_without_showing_its_content(box, entry):
    if entry == "a link":
        (box["place"] / "private").mkdir()
        (box["place"] / "private" / "settings.json").symlink_to(box["place"] / "elsewhere")
        entry = secrets(box, {"password": SECRET})[0]
    elif entry == "a listed place":
        entry = {"dest": str(box["place"] / "notes.txt"), "content": {"password": SECRET}}
    merged = [{"src": "tidy.yaml", "dest": "/x/y"}] if entry == "a merged place" else []
    if merged:
        entry = {"dest": "/x/y", "content": {"password": SECRET}}
    rc, out, _ = play(box, "-vvv", only="secrets.yml", git_files_secrets=[entry], git_files_merge=merged)
    assert rc != 0 and SECRET not in out
    assert "PLEASE GIVE EACH ITEM OF 'git_files_secrets'" in out or "NOT A PLAIN FILE ON THE BOX" in out
    assert not (box["place"] / "elsewhere").exists()


@needs_ansible
def test_a_secret_that_looks_like_a_template_is_written_as_it_stands(box):
    """With the tag the README gives. Without it Ansible takes the text for a template and quotes the line in its error."""
    odd = SECRET + "{{ nowhere {% if %} #}"
    path = box["tmp"] / "local_vars.yml"
    text = yaml.safe_dump({"git_files_secrets": secrets(box, {"user": "someone", "password": "odd"})})
    path.write_text(text.replace("password: odd", f"password: !unsafe '{odd}'"))
    rc, out, _ = play(box, "-vvv", "-e", f"@{path}", only="secrets.yml")
    assert rc == 0 and SECRET not in out
    assert json.loads(read(box, "private/settings.json"))["password"] == odd


def test_the_diagnostics_mask_the_secrets_as_the_readme_writes_them():
    text = (ROLES.parent / "scripts" / "iiab-diagnostics").read_text()
    mask = re.search(r"^ +sed '([^']+)' \"\$1\"", text, re.M).group(1)
    sample = re.search(r"^    git_files_secrets:\n(?:      .*\n)+", (ROLE / "README.md").read_text(), re.M).group().replace('"..."', f'"{SECRET}"')
    assert SECRET in sample
    out = subprocess.run(["sed", mask], input=sample, capture_output=True, text=True, check=True).stdout
    assert "password: [REDACTED]" in out and SECRET not in out


def settings(box, text, **more):
    """The repository holds values for a settings file that a program on the box writes too."""
    (box["repo"] / "tidy.yaml").write_text(text)
    git(box["repo"], "add", "-A")
    git(box["repo"], "commit", "-q", "-m", "settings")
    return {"git_files_merge": [{"src": "tidy.yaml", "dest": str(box["place"] / "home" / "config.yaml")}],
            "ansible_python_interpreter": sys.executable, **more}            # one that has PyYAML, as Ansible's own does


@needs_ansible
def test_values_are_set_in_a_settings_file_and_the_rest_is_kept_and_never_shown(box):
    place = box["place"] / "home" / "config.yaml"
    place.parent.mkdir()
    place.write_text(f"model:\n  key: {SECRET}   # by hand\n")
    place.chmod(0o640)
    extra = settings(box, "tools:\n  folders: [/srv/tools]\n  limit: 90\n")
    shown = []
    for wanted, changed in (90, True), (90, False), (90, True), (30, True):
        if len(shown) >= 2:                                                   # a version without the limit, then one with another
            settings(box, "tools:\n  folders: [/srv/tools]\n" + "  limit: 30\n" * (wanted == 30))
        rc, out, recap = play(box, "-vvv", "--diff", **extra)
        shown.append(out)
        assert rc == 0 and ("changed=0" not in recap) is changed, out
        assert place.read_text() == f"model:\n  key: {SECRET}   # by hand\ntools:\n  folders:\n  - /srv/tools\n  limit: {wanted}\n"
        assert stat.S_IMODE(place.stat().st_mode) == 0o640
    assert SECRET not in "".join(shown)


@needs_ansible
def test_a_value_set_by_hand_stops_the_run_before_any_copy(box):
    extra = settings(box, "tools: {limit: 90}\n")
    place = box["place"] / "home" / "config.yaml"
    place.parent.mkdir()
    place.write_text(f"tools:\n  limit: {SECRET}\n")
    first = box["place"] / "first.yaml"                                      # one before it that nobody changed
    extra["git_files_merge"].insert(0, {"src": "tidy.yaml", "dest": str(first)})
    rc, out, _ = play(box, "-vvv", **extra)
    assert not first.exists()
    assert rc != 0 and f"CHANGED ON THE BOX SINCE THE LAST RUN: tools.limit IN {place}" in out and SECRET not in out
    assert place.read_text() == f"tools:\n  limit: {SECRET}\n" and not (box["place"] / "notes.txt").exists()
    rc, out, _ = play(box, "-vvv", **extra, git_files_overwrite=True)
    assert rc == 0 and place.read_text() == "tools:\n  limit: 90\n" and SECRET not in out, out


@needs_ansible
def test_a_settings_file_that_is_missing_is_made_for_root_alone(box):
    extra = settings(box, "tools: {limit: 90}\n")
    place = box["place"] / "home" / "config.yaml"
    rc, out, _ = play(box, **extra)
    assert rc == 0 and place.read_text() == "tools:\n  limit: 90\n", out
    assert stat.S_IMODE(place.stat().st_mode) == 0o600 and stat.S_IMODE(place.parent.stat().st_mode) == 0o700


@needs_ansible
def test_check_mode_sets_no_value(box):
    assert play(box)[0] == 0                                                  # check mode needs the clone
    extra = settings(box, "tools: {limit: 90}\n")
    git(box["tmp"] / "clone", "fetch", "-q")
    git(box["tmp"] / "clone", "reset", "-q", "--hard", "origin/main")
    rc, out, _ = play(box, check=True, **extra)
    assert rc == 0 and not (box["place"] / "home").exists(), out


@needs_ansible
@pytest.mark.parametrize("entry", ["link", "copied", "outside", "missing", "a name used twice", "not UTF-8", "not a list"])
def test_a_wrong_settings_entry_stops_the_run_before_any_copy(box, entry):
    extra = settings(box, "tools: {limit: 90}\n")
    one = extra["git_files_merge"][0]
    if entry == "link":
        (box["place"] / "real.yaml").write_text("a: 1\n")
        (box["place"] / "home").mkdir()
        os.symlink(box["place"] / "real.yaml", one["dest"])
    elif entry in ("a name used twice", "not UTF-8"):                         # with a value to write over besides, which is seen first
        extra["git_files_overwrite"] = True
        (box["place"] / "home").mkdir()
        Path(one["dest"]).write_bytes(b"tools: &a {limit: 5}\nother: *a\n" if entry == "a name used twice" else b"tools: \xe9\n")
    elif entry == "copied":
        one["dest"] = str(box["place"] / "tools" / "run.sh")                  # a place of the list, inside a folder
    elif entry == "outside":
        one["src"] = "../tidy.yaml"
    elif entry == "missing":
        one["src"] = "other.yaml"
    else:
        extra["git_files_merge"] = one
    rc, out, _ = play(box, **extra)
    said = {"link": "NOT A PLAIN FILE ON THE BOX", "copied": "two files for one place on the box", "missing": "NOT A PLAIN FILE OF THE REPOSITORY",
            "a name used twice": "WITHOUT TOUCHING THE REST OF", "not UTF-8": "NOT A TEXT IN UTF-8"}
    assert rc != 0 and said.get(entry, "THOSE OF 'git_files_merge' TOO") in out, out
    assert not (box["place"] / "notes.txt").exists()
    assert entry != "link" or (box["place"] / "real.yaml").read_text() == "a: 1\n"
