"""The sealed copies on other machines (second-brain-copies) and what puts one in place there (go-on), on folders of the test.
A machine without `to` is a folder here, reached through the real sftp server, so what is sent, cut and read back is real. The
mounts, the encrypted place and the session itself need root and were tried on a machine."""
import datetime
import gzip
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

FILES = Path(__file__).resolve().parents[2] / "roles/ai-gateway/files"
ONE, TWO = "89d54fe6-8a80-48c2-a957-9312764ebe01", "36f71e0c-5a78-4f35-ac27-1249fdaa4e32"
pytestmark = pytest.mark.skipif(not (shutil.which("gpg") and os.path.exists("/usr/lib/openssh/sftp-server")), reason="needs gpg and the sftp server")


def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(FILES / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    sys.modules[loader.name] = module            # a pool names a function by its module
    loader.exec_module(module)
    return module


class Server:
    """A server with a memory, two saved conversations and one nightly snapshot, and a laptop that is a folder."""

    def __init__(self, tmp):
        self.tmp, self.laptop, self.records = tmp, tmp / "laptop", tmp / "srv/records"
        self.memory = tmp / "srv/home/.claude/memory/MEMORY.md"
        self.memory.parent.mkdir(parents=True)
        self.memory.write_text("the shop opens at eight\n")
        self.records.mkdir()
        self.record("2026-12-28-tills-" + ONE[:8], ONE, "tills", "the till prints twice")
        self.record("2026-12-27-talk-" + TWO[:8], TWO, "talk", "the talk is on Sunday", picture=True)
        night = tmp / "snapshots" / datetime.date.today().isoformat()
        night.mkdir(parents=True)
        (night / "notes.txt").write_text("all of the night\n")
        (night / ".complete").touch()
        (tmp / "phrase").write_text("three grey cats\n")
        (tmp / "page.md").write_text("# How to start again\n")
        (tmp / "bin").mkdir()
        self.says("inactive")
        self.env = {**os.environ, "PATH": f"{tmp}/bin:{os.environ['PATH']}", "COPIES_CONF": f"{tmp}/copies.toml", "COPIES_STATE": f"{tmp}/state", "COPIES_GO_ON": str(FILES / "go-on"),
                    "COPIES_SNAPSHOTS": f"{tmp}/snapshots", "COPIES_PASSPHRASE": f"{tmp}/phrase", "COPIES_TOLD": f"{tmp}/told.json", "GNUPGHOME": f"{tmp}/gpg"}
        (tmp / "gpg").mkdir(mode=0o700)
        self.conf()

    def conf(self, more="", hub="127.0.0.1:1", top=""):
        home = self.tmp / "srv/home"
        (self.tmp / "copies.toml").write_text(f'''
{top}
paths = ["{home}/.claude/memory"]
places = ["{home}"]
home = "{home}"
folder = "{home}/work"
records = "{self.records}"
note = "{self.tmp}/page.md"
hub = ["{hub}", "8.8.8.8:1"]
internet = ["10.0.0.9:443"]
[machines.laptop]
dir = "{self.laptop}/copies"
{more}
''')

    def says(self, state):
        (self.tmp / "bin/systemctl").write_text(f"#!/bin/sh\necho {state}\n")
        (self.tmp / "bin/systemctl").chmod(0o755)

    def record(self, name, session, title, said, picture=False):
        lines = [{"type": "custom-title", "customTitle": title, "sessionId": session},
                 {"type": "user", "sessionId": session, "message": {"role": "user", "content": [{"type": "text", "text": said}]}}]
        if picture:
            lines[1]["message"]["content"].append({"type": "tool_result", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "[picture left out]"}}]})
        with gzip.open(self.records / f"{name}.jsonl.gz", "wt") as f:
            f.writelines(json.dumps(line, separators=(",", ":")) + "\n" for line in lines)

    def run(self, *words):
        r = subprocess.run([sys.executable, FILES / "second-brain-copies", *words], env=self.env, capture_output=True, text=True, timeout=60)
        assert "Traceback" not in r.stderr, r.stderr
        return r.returncode, r.stdout

    def there(self, folder=""):
        return sorted(p.name for p in (self.laptop / "copies" / folder).iterdir())

    def opened(self, name):
        """What `gpg -d FILE | tar x` gives, as the documentation says it."""
        out = self.tmp / f"opened-{time.monotonic_ns()}"
        out.mkdir()
        subprocess.run(f"gpg -q --batch --no-autostart --pinentry-mode loopback --passphrase-file {self.tmp}/phrase -d {self.laptop}/copies/{name} | tar x -C {out}", shell=True, check=True, env=self.env)  # noqa: S602
        return out

    def note(self):
        return json.loads((self.tmp / "state/laptop.json").read_text())

    def older(self, days, **which):
        """Change the note, and the names on the laptop, as if they had been made `days` ago."""
        made = datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=days)
        note = self.note()
        for key, stamp in which.items():
            name = re.sub(r"-\d{8}T\d{6}Z|-\d{4}-\d\d-\d\d", "-" + made.strftime(stamp), note[key])
            (self.laptop / "copies" / note[key]).rename(self.laptop / "copies" / name)
            note["snapshots"] = [name if one == note[key] else one for one in note["snapshots"]]
            note["sizes"][name] = note["sizes"].pop(note[key])
            note[key] = name
        (self.tmp / "state/laptop.json").write_text(json.dumps(note))


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path)


# what is sent

def test_each_thing_arrives_and_opens_with_the_restore_command(server):
    server.conf("full_days = 3")
    code, said = server.run()
    assert code == 0 and "laptop: got the memory, 2 conversations, the snapshot of" in said, said
    memory, snapshot = (next(name for name in server.there() if name.startswith(start)) for start in ("assistant-", "second-brain-"))
    assert server.there() == sorted([memory, snapshot, "READ-ME.md", "go-on", "records"])
    assert (server.opened(memory) / str(server.memory).lstrip("/")).read_text() == "the shop opens at eight\n"
    assert next(server.opened(snapshot).rglob("notes.txt")).read_text() == "all of the night\n"
    ids = {name[:8]: name for name in server.there("records")}
    assert set(ids) == {ONE[:8], TWO[:8]} and len(server.there("records")) == 2
    back = next(server.opened(f"records/{ids[ONE[:8]]}").iterdir())
    assert back.read_bytes() == (server.records / back.name).read_bytes()
    assert list((server.tmp / "state/spool/laptop").iterdir()) == []


def test_nothing_there_says_what_it_is_about_and_nobody_else_reads_it(server):
    server.run()
    assert not [name for name in server.there("records") if "till" in name or "talk" in name]
    for path in [*(server.laptop / "copies/records").iterdir(), *(server.laptop / "copies").glob("assistant-*")]:
        assert path.stat().st_mode & 0o077 == 0
        assert b"shop opens" not in path.read_bytes() and b"tills" not in path.read_bytes()
    assert os.access(server.laptop / "copies/go-on", os.X_OK)


def test_only_what_changed_goes_and_replaces_the_older_one(server):
    server.run()
    before = {name: (server.laptop / "copies/records" / name).stat().st_mtime_ns for name in server.there("records")}
    assert server.run() == (0, "laptop: has everything\n")
    path = next(server.records.glob("*tills*"))
    server.record("2026-12-28-the-till-prints-" + ONE[:8], ONE, "the till prints", "it was the paper")      # a record gets another name when its session does
    path.unlink()
    os.utime(next(server.records.glob("*prints*")), (time.time() + 5, time.time() + 5))
    assert "got 1 conversation\n" in server.run()[1]
    after = server.there("records")
    assert len(after) == 2 and len(set(after) & set(before)) == 1
    kept = (set(after) & set(before)).pop()
    assert (server.laptop / "copies/records" / kept).stat().st_mtime_ns == before[kept]


def test_a_copy_written_again_with_the_time_it_had_is_sent_again(server):
    server.run()
    path = next(server.records.glob("*tills*"))
    was, before = path.stat(), server.there("records")
    server.record(path.name.removesuffix(".jsonl.gz"), ONE, "tills", "what stood here was taken out of the copy")
    os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
    assert "got 1 conversation\n" in server.run()[1]
    after = server.there("records")
    assert len(after) == 2 and len(set(after) - set(before)) == 1
    assert next(server.opened(f"records/{(set(after) - set(before)).pop()}").iterdir()).read_bytes() == path.read_bytes()


def test_a_conversation_deleted_here_stays_there(server):
    server.run()
    before = server.there("records")
    next(server.records.glob("*tills*")).unlink()
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    server.run()
    assert server.there("records") == before


def test_an_upload_that_was_cut_goes_on_where_it_stopped(server):
    server.run()
    path = next(server.records.glob("*tills*"))
    with gzip.open(path, "wb") as f:
        f.write(os.urandom(3_000_000))
    os.utime(path, (time.time() + 5, time.time() + 5))
    copies = load("second-brain-copies")
    sealed = server.tmp / "state/spool/laptop" / f"{ONE[:8]}-{datetime.datetime.fromtimestamp(int(path.stat().st_mtime), datetime.UTC):%Y%m%dT%H%M%SZ}-{path.stat().st_size}.tar.gpg"
    copies.PASSPHRASE = server.tmp / "phrase"
    os.environ["GNUPGHOME"] = server.env["GNUPGHOME"]
    copies.seal(sealed, ["-f", "-", "-C", path.parent, "--", path.name])
    part = server.laptop / "copies/records" / f"{sealed.name}.{copies.digest(sealed)[:12]}.part"
    part.write_bytes(sealed.read_bytes()[:1_000_000])
    inode = part.stat().st_ino
    assert "got 1 conversation\n" in server.run()[1]
    arrived = server.laptop / "copies/records" / sealed.name
    assert arrived.stat().st_ino == inode, "the part was sent again from its start"
    assert next(server.opened(f"records/{sealed.name}").iterdir()).read_bytes() == path.read_bytes()


def test_a_part_that_was_spoilt_is_never_taken_for_the_copy(server):
    server.run()
    path = next(server.records.glob("*tills*"))
    os.utime(path, (time.time() + 5, time.time() + 5))
    (server.tmp / "bin/sha256sum").write_text(f"#!/bin/sh\necho {'0' * 64}\n")
    (server.tmp / "bin/sha256sum").chmod(0o755)
    before = server.there("records")
    code, said = server.run()
    assert code == 1 and "did not arrive whole" in said and server.there("records") == before
    (server.tmp / "bin/sha256sum").unlink()
    assert server.run()[0] == 0 and len(server.there("records")) == 2 and server.there("records") != before


def test_a_machine_that_is_off_is_no_fault_and_gets_its_copies_later(server):
    server.laptop.write_text("no folder can be made here")
    code, said = server.run()
    assert code == 0 and said.splitlines()[-1].startswith("laptop: not now (")
    server.laptop.unlink()
    assert "got the memory, 2 conversations" in server.run()[1]


def test_a_machine_that_lost_its_copies_gets_them_again(server):
    server.run()
    shutil.rmtree(server.laptop)
    server.older_note = server.note() | {"assistant": None}
    (server.tmp / "state/laptop.json").write_text(json.dumps(server.older_note))
    assert "got the memory, 2 conversations" in server.run()[1]
    assert "go-on" in server.there() and len(server.there("records")) == 2


def test_the_newest_copies_of_the_memory_stay_and_a_newer_snapshot_replaces_the_old_one(server):
    server.conf("full_days = 3")
    server.run()
    (server.laptop / "copies/second-brain-2026-11-30.tar.gpg").write_text("put there by another program")
    for n in range(5):
        (server.laptop / f"copies/assistant-2026120{n + 1}T000000Z.tar.gpg").write_text("old")
    server.older(4, assistant="%Y%m%dT%H%M%SZ", full="%Y-%m-%d")
    server.run()
    names = server.there()
    assert len([name for name in names if name.startswith("assistant-")]) == 4
    assert [name for name in names if name.startswith("second-brain-")] == ["second-brain-2026-11-30.tar.gpg", f"second-brain-{datetime.date.today()}.tar.gpg"]


def test_the_nightly_copies_of_a_machine_that_gets_them_another_way_are_left_alone(server):
    (server.laptop / "copies").mkdir(parents=True)
    for day in ("2026-12-01", "2026-12-02"):
        (server.laptop / f"copies/second-brain-{day}.tar.gpg").write_text("sealed")
    (server.laptop / "copies/second-brain-2026-12-03.tar.gpg.part").write_text("on its way")
    server.run()
    assert len([name for name in server.there() if name.startswith("second-brain-")]) == 3


def test_the_line_is_left_to_the_nightly_backup(server):
    server.says("activating")
    assert "nightly backup is running" in server.run()[1] and not server.laptop.exists()


def test_the_open_issues_go_along_and_an_older_list_stays_when_github_is_silent(server):
    text = (server.tmp / "copies.toml").read_text()
    (server.tmp / "copies.toml").write_text('issues_of = "someone"\n' + text)
    node = {"number": 7, "title": "Print once", "url": "u", "body": "It prints twice.", "repository": {"name": "till"}, "labels": {"nodes": [{"name": "bug"}]},
            "issueFieldValues": {"nodes": [{}, {"value": "Change the paper.", "field": {"name": "Next step"}}]}}
    page = {"data": {"search": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [node]}}}
    (server.tmp / "answer").write_text(json.dumps(page))
    gh = server.tmp / "bin/gh"
    gh.write_text(f"#!/bin/sh\ncat {server.tmp}/answer\n")
    gh.chmod(0o755)
    server.run()
    held = server.opened(next(name for name in server.there() if name.startswith("assistant-"))) / "open-issues.md"
    assert "- someone/till#7 Print once [bug]\n  - Next step: Change the paper.\n" in held.read_text()
    gh.write_text("#!/bin/sh\necho no answer >&2; exit 1\n")
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    code, said = server.run()
    assert code == 0 and "the list of open issues is an older one" in said
    assert (server.opened(max(name for name in server.there() if name.startswith("assistant-"))) / "open-issues.md").read_text() == held.read_text()


def test_a_memory_that_is_gone_or_empty_replaces_no_good_copy(server):
    server.run()
    before = server.there()
    server.memory.unlink()
    server.record("2026-12-29-new-0123abcd", "0123abcd" + ONE[8:], "new", "one more")
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    code, said = server.run()
    assert code == 1 and "memory is gone or empty, so no new copy of the memory was made" in said
    assert len(server.there()) == len(before) and len(server.there("records")) == 3, "the conversations go all the same"
    assert server.run()[0] == 0, "the same fault sends one mail a day, not one every ten minutes"
    assert server.run("--check")[0] == 1 and "gone or empty" in server.run("--check")[1]
    server.memory.write_text("back\n")
    assert server.run()[0] == 0 and server.run("--check")[0] == 0


def test_a_damaged_conversation_replaces_no_good_copy(server):
    server.run()
    before = server.there("records")
    for path, content in zip(sorted(server.records.iterdir()), (b"", next(server.records.glob("*tills*")).read_bytes()[:-20]), strict=True):
        path.write_bytes(content)
    code, said = server.run()
    assert code == 1 and said.count("is damaged, so the copy that is there stays") == 2 and server.there("records") == before


def test_a_fault_is_told_again_only_when_it_ended_in_between(server):
    server.run()
    server.memory.unlink()
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    assert server.run()[0] == 1
    server.laptop.rename(server.tmp / "asleep")
    server.laptop.write_text("off")
    assert server.run()[0] == 0 and "gone or empty" in server.run("--check")[1], "a machine that sleeps has not mended it"
    server.laptop.unlink()
    (server.tmp / "asleep").rename(server.laptop)
    assert server.run()[0] == 0
    server.memory.write_text("back\n")
    assert server.run()[0] == 0 and server.run("--check")[0] == 0


def test_the_check_speaks_when_the_settings_are_gone(server):
    (server.tmp / "copies.toml").rename(server.tmp / "away")
    assert server.run("--check")[0] == 0 and server.run()[0] == 0
    (server.tmp / "away").rename(server.tmp / "copies.toml")
    server.run()
    (server.tmp / "copies.toml").unlink()
    assert server.run("--check") == (1, f"{server.tmp}/copies.toml is gone, so no machine gets copies any more\n")


def test_without_room_for_the_snapshot_the_older_memories_go_all_the_same(server):
    server.conf("full_days = 3")
    server.run()
    for n in range(20):
        (server.laptop / f"copies/assistant-202611{n + 10}T000000Z.tar.gpg").write_text("old")
    server.older(5, assistant="%Y%m%dT%H%M%SZ", full="%Y-%m-%d")
    night = server.tmp / "snapshots" / datetime.date.today().isoformat()
    (night / "large").write_bytes(b"")
    os.truncate(night / "large", 1 << 43)
    code, said = server.run()
    assert code == 1 and "no room here to seal" in said
    assert len([name for name in server.there() if name.startswith("assistant-")]) == 4


def test_the_last_copy_of_each_day_stays_for_two_weeks(server):
    server.run()
    today = datetime.datetime.now(datetime.UTC).replace(hour=0, minute=0, second=1)
    names = [f"assistant-{today - datetime.timedelta(days=d, hours=-h):%Y%m%dT%H%M%SZ}.tar.gpg" for d in range(1, 20) for h in (6, 12)]
    for name in names:
        (server.laptop / "copies" / name).write_text("sealed")
    server.record("2026-12-29-new-0123abcd", "0123abcd" + ONE[8:], "new", "one more")
    server.run()
    kept = [name for name in server.there() if name.startswith("assistant-")]
    assert set(names[1:26:2]) <= set(kept) and len(kept) <= 13 + 3 and names[-1] not in kept


def test_a_copy_stamped_in_the_future_holds_nothing_back(server):
    server.run()
    server.older(-400, assistant="%Y%m%dT%H%M%SZ")
    server.memory.write_text("a new fact\n")
    assert "got the memory" in server.run()[1]
    assert len([name for name in server.there() if name.startswith("assistant-")]) == 1


def test_a_snapshot_that_is_not_finished_stays_here(server):
    server.conf("full_days = 3")
    next((server.tmp / "snapshots").rglob(".complete")).unlink()
    server.run()
    assert not [name for name in server.there() if name.startswith("second-brain-")]


def test_a_full_disk_there_is_a_fault_and_nothing_stays_of_the_try(server):
    server.env["COPIES_ROOM"] = str(1 << 60)
    code, said = server.run()
    assert code == 1 and "FAILED: laptop: no room on laptop for" in said
    assert not [name for name in server.there() + server.there("records") if "gpg" in name]


def test_a_file_that_a_power_cut_emptied_is_sent_again(server):
    server.run()
    for name in ("go-on", f"records/{server.there('records')[0]}"):
        (server.laptop / "copies" / name).write_bytes(b"")
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    server.run()
    assert (server.laptop / "copies/go-on").read_bytes() == (FILES / "go-on").read_bytes()
    assert all(p.stat().st_size for p in (server.laptop / "copies/records").iterdir()) and len(server.there("records")) == 2


def test_two_files_of_one_conversation_or_an_older_time_send_it_once(server):
    server.record("2026-12-28-tills-again-" + ONE[:8], ONE, "tills", "the later one")
    server.run()
    assert len(server.there("records")) == 2 and server.run()[1] == "laptop: has everything\n"
    for path in server.records.glob("*tills*"):
        os.utime(path, (time.time() - 9 * 86400,) * 2)
    server.run()
    assert len(server.there("records")) == 2 and server.run()[1] == "laptop: has everything\n"


def test_after_a_change_of_the_passphrase_all_is_sealed_again(server):
    server.run()
    (server.tmp / "phrase").write_text("four grey cats\n")
    os.utime(server.tmp / "phrase", (time.time() + 5,) * 2)
    assert "got the memory, 2 conversations" in server.run()[1]
    for name in server.there("records"):
        server.opened(f"records/{name}")
    assert server.run()[1] == "laptop: has everything\n"


def test_only_what_this_program_names_is_deleted_there(server):
    server.run()
    for name in ("assistant-notes.txt", "back-20261229T000000Z.tar.gpg", "records/letter.odt"):
        (server.laptop / "copies" / name).write_text("mine")
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    server.run()
    assert {"assistant-notes.txt", "back-20261229T000000Z.tar.gpg"} <= set(server.there()) and "letter.odt" in server.there("records")


@pytest.mark.parametrize(("change", "says"), [
    (("hub = ", "hubs = "), "hub is missing"), (('hub = ["127.0.0.1:1", "8.8.8.8:1"]', 'hub = "8.8.8.8:1"'), "hub is not written as in the example"),
    (("8.8.8.8:1", "10.0.0.1:22"), "none of them is a public address"), (("places = [", 'places = ["/nowhere"]#'), "paths: "), (("paths = [", "paths = [["), "copies.toml: "),
    (('"127.0.0.1:1"', '"home.lan:22"'), "home.lan:22 is not of the form"), (("[machines.laptop]", "[machine.laptop]"), "machines is missing"),
    (("home = ", "house = "), "home is missing"), (("/srv/home/work", "/elsewhere"), "folder is under none of `places`"), (("dir = ", "folder = "), "machines.laptop needs a plain name and a `dir`"),
    (("/srv/records", "/srv/recods"), "holds no saved conversation")])
def test_a_mistake_in_the_conf_is_told_at_once(server, change, says):
    text = (server.tmp / "copies.toml").read_text()
    assert change[0] in text
    (server.tmp / "copies.toml").write_text(text.replace(*change))
    code, said = server.run()
    assert code == 1 and says in said, said
    assert server.run()[0] == 0, "one mail a day"
    assert server.run("--check")[0] == 1 and says in server.run("--check")[1]


def test_a_path_that_leads_through_a_link_is_refused(server):
    (server.tmp / "srv/home/link").symlink_to(server.memory.parent)
    text = (server.tmp / "copies.toml").read_text()
    (server.tmp / "copies.toml").write_text(text.replace("/.claude/memory", "/link"))
    assert "leads through a link, so name" in server.run()[1] and not server.laptop.exists()


# what the health check says

def test_the_check_speaks_from_three_days_on(server):
    assert server.run("--check") == (1, "laptop has no copy of the assistant yet\n")
    server.run()
    assert server.run("--check")[0] == 0
    server.older(2.9, assistant="%Y%m%dT%H%M%SZ")
    assert server.run("--check")[0] == 0
    server.older(4, assistant="%Y%m%dT%H%M%SZ")
    assert server.run("--check") == (1, "laptop: its newest copy of the assistant is 4 days old\n")


def test_a_new_machine_has_three_days_to_get_its_first_copy(server):
    server.conf("full_days = 3")
    server.laptop.write_text("off")
    server.run()
    assert server.run("--check") == (0, "laptop still waits for its first copy\n")
    note = server.note()
    note["since"] = {name: (datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=3, hours=1)).isoformat() for name in note["since"]}
    (server.tmp / "state/laptop.json").write_text(json.dumps(note))
    server.run()
    assert server.run("--check") == (1, "laptop has no copy of the assistant yet\n")
    server.laptop.unlink()
    next((server.tmp / "snapshots").rglob(".complete")).unlink()
    server.run()
    assert server.run("--check") == (1, "laptop has no nightly snapshot yet\n")


def test_the_check_names_conversations_that_wait_and_an_old_snapshot(server):
    server.run()
    path = next(server.records.glob("*tills*"))
    os.utime(path, (time.time() - 50 * 86400,) * 2)
    shutil.rmtree(server.laptop)
    server.laptop.write_text("off")
    server.run()
    assert server.run("--check")[0] == 0, "an old conversation that was saved again just now has not waited for days"
    note = server.note()
    assert len(note["since"]) == 1
    note["since"] = {name: (datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=5)).isoformat() for name in note["since"]}
    (server.tmp / "state/laptop.json").write_text(json.dumps(note))
    said = server.run("--check")[1]
    assert re.fullmatch(r"laptop: 1 saved conversation not sent, the oldest since \d{4}-\d\d-\d\d\n", said), said
    note = server.note() | {"full": "second-brain-2026-12-01.tar.gpg", "records": [f"{name}" for name in load("second-brain-copies").records({"records": server.records})]}
    (server.tmp / "state/laptop.json").write_text(json.dumps(note))
    assert server.run("--check")[1] == "laptop: its newest nightly snapshot is of 2026-12-01\n"


def test_the_health_check_passes_the_lines_on(tmp_path):
    copies = tmp_path / "copies"
    copies.write_text("#!/bin/sh\necho 'laptop: its newest copy of the assistant is 4 days old'\nexit 1\n")
    copies.chmod(0o755)
    r = subprocess.run(["bash", FILES / "pipeline-health-check"], env={**os.environ, "COPIES": str(copies), "BK": str(tmp_path / "none")}, capture_output=True, text=True)
    assert r.returncode == 1 and "  - laptop: its newest copy of the assistant is 4 days old\n" in r.stdout


# putting it in place

@pytest.fixture
def there(server, monkeypatch):
    """The laptop, with go-on loaded as it runs there. The mounts and the session are left out."""
    server.run()
    monkeypatch.setenv("GNUPGHOME", server.env["GNUPGHOME"])
    go_on = load("go-on")
    go_on.HERE, go_on.PASSPHRASE, go_on.PLACES, go_on.WAIT, go_on.ROOM = server.laptop / "copies", server.tmp / "phrase", [server.tmp / "place"], 0, 0
    monkeypatch.setenv("SUDO_USER", "root")
    ran = []
    monkeypatch.setattr(go_on.os, "geteuid", lambda: 0)
    monkeypatch.setattr(go_on, "give", lambda place, account: None)
    monkeypatch.setattr(go_on, "session", lambda place, about, account, words: ran.append(words) or 0)
    monkeypatch.setattr(go_on, "has_claude", lambda account: True)
    monkeypatch.setattr(go_on, "answers", lambda address: False)
    go_on.ran = ran

    def call(*words):
        monkeypatch.setattr(sys, "argv", ["go-on", *words])
        return go_on.main()
    go_on.call = call
    return go_on


def lost(there, monkeypatch):
    """The server is silent and the internet is not."""
    seen = []
    monkeypatch.setattr(there, "answers", lambda address: seen.append(address) or address == "10.0.0.9:443")
    return seen


def test_it_refuses_while_the_server_answers(server, capsys):
    server.run()
    with socket.create_server(("127.0.0.1", 0)) as alive:
        server.conf(hub=f"127.0.0.1:{alive.getsockname()[1]}")
        server.older(1, assistant="%Y%m%dT%H%M%SZ")
        server.run()
        go_on = load("go-on")
        go_on.HERE, go_on.PASSPHRASE, go_on.PLACES, go_on.WAIT = server.laptop / "copies", server.tmp / "phrase", [server.tmp / "place"], 0
        go_on.os.environ["GNUPGHOME"] = server.env["GNUPGHOME"]
        sys.argv, before, go_on.os.geteuid = ["go-on", "--as", "root", "--", "true"], go_on.os.geteuid, lambda: 0
        try:
            with pytest.raises(SystemExit, match="the server still answers at 127.0.0.1"):
                go_on.main()
        finally:
            go_on.os.geteuid = before
    assert not (server.tmp / "place").exists()


def test_it_refuses_without_the_internet(there, server):
    with pytest.raises(SystemExit, match="this machine has no internet"):
        there.call()
    assert not (server.tmp / "place").exists() and there.ran == []


def test_it_puts_all_in_place_and_starts_a_session(there, server, monkeypatch, capsys):
    seen = lost(there, monkeypatch)
    assert there.call() == 0
    assert seen == ["127.0.0.1:1", "8.8.8.8:1"] * 3 + ["10.0.0.9:443"], "one look is not enough to call a server lost"
    home = server.tmp / "place" / str(server.tmp).lstrip("/") / "srv/home"
    assert (home / ".claude/memory/MEMORY.md").read_text() == "the shop opens at eight\n"
    talks = home / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", f"{server.tmp}/srv/home/work")
    assert sorted(p.name for p in talks.iterdir()) == sorted([f"{ONE}.jsonl", f"{TWO}.jsonl"])
    with gzip.open(next(server.records.glob("*tills*")), "rt") as f:
        assert (talks / f"{ONE}.jsonl").read_text() == f.read()
    said = json.loads((talks / f"{TWO}.jsonl").read_text().splitlines()[1])["message"]["content"]
    assert said == [{"type": "text", "text": "the talk is on Sunday"}, {"type": "tool_result", "content": [{"type": "text", "text": "[picture left out]"}]}]
    listed = (home / "work/conversations.md").read_text()
    assert f"tills: `{ONE}`" in listed and f"talk: `{TWO}`" in listed
    note = (home / "work/GO-ON.md").read_text()
    assert "is lost, or can't be reached" in note and "THIS IS A TRY" not in note and "the 2 saved conversations" in note
    assert len(there.ran) == 1 and there.ran[0][:3] == ["claude", "-n", "go-on"] and f"Read {server.tmp}/srv/home/work/GO-ON.md first" in there.ran[0][3]
    out = capsys.readouterr().out
    assert "0 minutes ago" in out and "the saved conversations: 2" in out


def test_a_conversation_of_another_program_comes_along_to_be_read(there, server, capsys):
    with gzip.open(server.records / "2026-12-29-hermes-0a1b2c3d4e5f.jsonl.gz", "wt") as f:
        f.write('{"engine":"hermes","uuid":"s1/1","message":{"role":"user","content":"brief me"}}\n')
    server.run()
    assert there.call("--try", str(server.tmp / "a-try")) == 0
    path = next((server.tmp / "a-try").rglob("2026-12-29-hermes-0a1b2c3d4e5f.jsonl"))
    assert "brief me" in path.read_text() and path.parent.name == "conversations"
    assert "hermes: `conversations/2026-12-29-hermes-0a1b2c3d4e5f.jsonl`" in path.parent.with_suffix(".md").read_text()
    assert "with 3 conversations" in capsys.readouterr().out


def test_it_says_when_claude_code_is_missing(there, server, monkeypatch):
    lost(there, monkeypatch)
    monkeypatch.setattr(there, "has_claude", lambda account: False)
    with pytest.raises(SystemExit, match="Claude Code is missing. Install it as root"):
        there.call()


def test_a_second_start_keeps_what_was_written(there, server, monkeypatch, capsys):
    lost(there, monkeypatch)
    there.call("--", "true")
    memory = next((server.tmp / "place").rglob("MEMORY.md"))
    memory.write_text("the shop opens at nine\n")
    lost(there, monkeypatch)
    assert there.call("--", "true") == 0 and memory.read_text() == "the shop opens at nine\n" and there.ran == [["true"], ["true"]]
    capsys.readouterr()
    there.call("--look")
    out = capsys.readouterr().out
    assert "1 files written and 0 deleted since" in out and "MEMORY.md" in out
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    server.run()                                 # the server came back, and sent another copy
    lost(there, monkeypatch)
    with pytest.raises(SystemExit, match="a newer copy came after the start here"):
        there.call("--", "true")
    assert memory.read_text() == "the shop opens at nine\n"


def test_what_was_written_goes_back_in_one_sealed_file_without_a_login(there, server, monkeypatch, capsys):
    lost(there, monkeypatch)
    there.call("--", "true")
    home = next((server.tmp / "place").rglob("MEMORY.md")).parents[2]
    (home / ".claude/memory/new.md").write_text("learnt on the laptop\n")
    (home / ".claude/.credentials.json").write_text("a login")
    (home / ".claude/.claude.json.backup.17").write_text("the account")
    (home / ".config/gh").mkdir(parents=True)
    (home / ".config/gh/hosts.yml").write_text("a login")
    (home / "work/gh").mkdir()
    (home / "work/gh/notes.md").write_text("no login\n")
    (home / "work/link").symlink_to("gh/notes.md")
    (home / "work/open-issues.md").unlink(missing_ok=True)
    (home / "work/conversations.md").unlink()
    os.utime(home / ".claude/memory/new.md", (1, 1))      # the time of a file says nothing
    monkeypatch.setattr(there, "answers", lambda address: True)      # the server is there again
    assert there.call("--back") == 0
    sealed = next((server.laptop / "copies").glob("back-*.tar.gpg"))
    out = server.opened(sealed.name)
    assert sorted(p.name for p in out.rglob("*") if p.is_file()) == ["back.json", "link", "new.md", "notes.md"]
    assert os.readlink(next(out.rglob("link"))) == "gh/notes.md" and next(out.rglob("notes.md")).read_text() == "no login\n"
    about = json.loads((out / "back.json").read_text())
    assert sorted(Path(one).name for one in about["changed"]) == ["link", "new.md", "notes.md"] and [Path(one).name for one in about["deleted"]] == ["conversations.md"]
    assert "3 files written here since the start" in capsys.readouterr().out


def test_a_file_that_goes_while_it_is_sealed_costs_none_of_the_others(there, server, monkeypatch):
    lost(there, monkeypatch)
    there.call("--", "true")
    work = next((server.tmp / "place").rglob("GO-ON.md")).parent
    for name in ("a", "b", "c"):
        (work / name).write_text(name)
    real = there.written

    def written(place):
        found = real(place)
        (work / "b").unlink(missing_ok=True)
        return found
    monkeypatch.setattr(there, "written", written)
    there.call("--back")
    out = server.opened(next((server.laptop / "copies").glob("back-*.tar.gpg")).name)
    about = json.loads((out / "back.json").read_text())
    assert [Path(one).name for one in about["went"]] == ["b"] and {"a", "c"} <= {p.name for p in out.rglob("*")}
    before = server.there()
    monkeypatch.setattr(there, "started_from", lambda _: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        there.back(server.tmp / "place", "three grey cats")
    assert server.there() == before, "one that was cut leaves nothing that looks whole"


def test_a_place_on_another_disk_is_found_again(there, server, monkeypatch, capsys):
    lost(there, monkeypatch)
    there.call("--place", str(server.tmp / "disk/go-on"), "--", "true")
    memory = next((server.tmp / "disk/go-on").rglob("MEMORY.md"))
    memory.write_text("written there\n")
    lost(there, monkeypatch)
    there.call("--", "true")
    assert memory.read_text() == "written there\n" and not (server.tmp / "place").exists()
    there.call("--look")
    assert "1 files written" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="there is work in .*/disk/go-on already"):
        there.call("--place", str(server.tmp / "third"))
    server.older(1, assistant="%Y%m%dT%H%M%SZ")
    server.run()
    assert "go-on.place" in server.there()


def test_a_stranger_at_the_old_address_is_no_dead_end(there, server, monkeypatch):
    monkeypatch.setattr(there, "answers", lambda address: True)
    with pytest.raises(SystemExit, match="another machine has its address by now, add --lost"):
        there.call("--", "true")
    assert there.call("--lost", "--", "true") == 0 and there.ran == [["true"]]


def test_the_place_that_was_used_before_is_taken_again(there, server):
    there.PLACES = [server.tmp / "library/go-on", server.tmp / "var/go-on"]
    assert there.the_place() == server.tmp / "var/go-on"
    (server.tmp / "var/go-on").mkdir(parents=True)
    (server.tmp / "var/go-on.locked").touch()
    (server.tmp / "library").mkdir()
    assert there.the_place() == server.tmp / "var/go-on"


def test_a_practice_says_so_and_leaves_nothing(there, server, monkeypatch, capsys):
    there.PRACTICE = server.tmp / "practice"
    seen = []
    monkeypatch.setattr(there, "in_memory", lambda place, needs: place.mkdir())
    monkeypatch.setattr(there, "session", lambda place, about, account, words: seen.append((next(place.rglob("GO-ON.md")).read_text(), words[-1])) or 0)
    monkeypatch.setattr(there, "lock", lambda place, name: [shutil.rmtree(one) if one.is_dir() else one.unlink() for one in place.iterdir()])
    assert there.call("--practice") == 0
    assert "THIS IS A TRY" in seen[0][0] and seen[0][1].startswith("This is a practice, and the server you work on is alive.")
    assert not (server.tmp / "practice").exists() and not (server.tmp / "place").exists() and "nothing of it is left" in capsys.readouterr().out


def test_a_try_and_real_work_never_mix(there, server, monkeypatch):
    there.call("--try", str(server.tmp / "place"))
    lost(there, monkeypatch)
    with pytest.raises(SystemExit, match="holds a try, and no real work"):
        there.call("--", "true")
    shutil.rmtree(server.tmp / "place")
    lost(there, monkeypatch)
    there.call("--", "true")
    with pytest.raises(SystemExit, match="holds real work, and no try"):
        there.call("--try", str(server.tmp / "place"), "--", "true")
    with pytest.raises(SystemExit, match="need the name of a folder"):
        there.call("--try", "")
    assert there.ran == [["true"]]


def test_an_end_while_it_unpacks_ends_it_at_once(there, server, monkeypatch):
    monkeypatch.setattr(there, "conversation", slow)
    clock = threading.Timer(2, os.kill, (os.getpid(), signal.SIGTERM))
    clock.start()
    began = time.monotonic()
    with pytest.raises(SystemExit) as end:
        there.call("--try", str(server.tmp / "a-try"))
    for one in there.SIGNALS:
        signal.signal(one, signal.default_int_handler if one == signal.SIGINT else signal.SIG_DFL)
    assert end.value.code == 128 + signal.SIGTERM and time.monotonic() - began < 30
    assert not (server.tmp / "a-try/started.json").exists()


def slow(*_):
    time.sleep(60)


def test_a_second_start_beside_the_first_is_refused(there, server, monkeypatch):
    lost(there, monkeypatch)

    def session(*_):
        lost(there, monkeypatch)
        there.call("--", "true")
    monkeypatch.setattr(there, "session", session)
    with pytest.raises(SystemExit, match="a session is at work here already"):
        there.call("--", "true")


def test_too_little_room_stops_it_before_and_during(there, server, monkeypatch):
    there.ROOM = 1 << 60
    with pytest.raises(SystemExit, match="GB free"):
        there.call("--try", str(server.tmp / "a-try"))
    assert not (server.tmp / "a-try").exists()
    there.ROOM = 0

    def full(*_):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(there.os, "utime", full)
    with pytest.raises(SystemExit, match="No space left on device. Make room"):
        there.call("--try", str(server.tmp / "a-try"))
    assert not list((server.tmp / "a-try").glob("started*"))


def test_another_passphrase_on_this_machine_is_no_dead_end(there, server, monkeypatch):
    (server.tmp / "phrase").write_text("of this machine\n")
    monkeypatch.setattr(there.getpass, "getpass", lambda _: "three grey cats")
    shut = []
    monkeypatch.setattr(there, "locked", lambda place, phrase: place.mkdir() or "box")
    monkeypatch.setattr(there, "lock", lambda place, name: shut.append(name))
    assert there.call("--try", str(server.tmp / "a-try")) == 0 and shut == ["box"]


def test_a_try_asks_no_server_starts_nothing_and_says_that_it_is_one(there, server, capsys):
    assert there.call("--try", str(server.tmp / "a-try")) == 0
    assert there.ran == [] and not (server.tmp / "place").exists()
    assert "THIS IS A TRY" in next((server.tmp / "a-try").rglob("GO-ON.md")).read_text()
    assert there.call("--try", str(server.tmp / "a-try"), "--", "true") == 0 and there.ran == [["true"]]
    with pytest.raises(SystemExit, match="is not empty"):
        there.call("--try", str(server.tmp / "srv"))


def test_a_wrong_passphrase_and_a_damaged_conversation_are_told(there, server, monkeypatch, capsys):
    spoilt = next(p for p in (server.laptop / "copies/records").iterdir() if p.name.startswith(TWO[:8]))
    spoilt.write_bytes(spoilt.read_bytes()[:-40])
    monkeypatch.setattr(there.getpass, "getpass", lambda _: "five grey cats")
    assert there.call("--try", str(server.tmp / "a-try")) == 0
    out = capsys.readouterr().out
    assert f"1 conversations did not open: {spoilt.name}" in out and "with 1 conversations" in out
    assert f"- {spoilt.name} did not open" in next((server.tmp / "a-try").rglob("conversations.md")).read_text()
    (server.tmp / "phrase").write_text("four grey cats\n")
    with pytest.raises(SystemExit, match="doesn't open: the passphrase is another one"):
        there.call("--try", str(server.tmp / "another"))
    assert not (server.tmp / "another").exists()


def test_the_role_installs_both_and_runs_the_timer():
    role = FILES.parent
    tools, defaults = (role / "tasks/tools.yml").read_text(), (role / "defaults/main.yml").read_text()
    assert "    - second-brain-copies\n" in tools and "    - go-on\n" in tools
    assert "  - second-brain-copies\n" in defaults and "'second-brain-copies.timer'" in defaults
    assert "\nExecStart=/usr/local/sbin/second-brain-copies\n" in (role / "templates/second-brain-copies.service.j2").read_text()
