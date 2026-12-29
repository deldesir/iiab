"""The operator's briefing page (roles/ai-gateway): what files/brief-page lets through, and how it is asked for."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import pwd
import stat
import subprocess
import sys
import time

import jinja2
import pytest
import yaml

ROLE = pathlib.Path(__file__).resolve().parents[2] / "roles" / "ai-gateway"
ME = pwd.getpwuid(os.getuid()).pw_name

# The lines as the briefing command prints them, with made-up names.
SAID = """\
Sessions in the background: 9 working, 2 stuck, 4 finished and still open.
- stuck: garden: letter to Aunt Rose (0a1b2c3d): she wrote "the code is 4471-9920"
- stuck: shop: stock count (1a1b2c3d): says it works, and has given no sign for 90 minutes
Sessions by area in seven days: garden 3, shop 12.

Issues closed since 21 December, 23:24 UTC: 240.
By repository: website 56, handbook 43, tools 9, garden 2. The last ten:
- website#86 A closed one (https://github.com/example/website/issues/86)
Pull requests merged since then: 349.

Waiting for his decision: 29, the oldest 3 here.
- website#1 Pick the colour of the front page (https://github.com/example/website/pull/1)
- garden#30 Letter to Aunt Rose about the roof (https://github.com/example/garden/pull/30)
- handbook#2 Keep (or drop) chapter 3, due 2026-12-31 (https://github.com/example/handbook/issues/2)
"""


def load():
    loader = importlib.machinery.SourceFileLoader("brief_page", str(ROLE / "files" / "brief-page"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("brief_page", loader))
    loader.exec_module(module)
    return module


def page(said, *titles):
    return load().page_of(said, set(titles))


def run(folder, *command, titles="website,handbook", seconds="20"):
    """The script as the unit starts it; the page it leaves."""
    done = subprocess.run([sys.executable, str(ROLE / "files" / "brief-page"), "--to", str(folder / "page"), "--owner", ME,
                           "--titles", titles, "--seconds", seconds, "--", *command], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads((folder / "page").read_text())


def test_the_facts_come_through_as_they_were_said():
    assert page(SAID, "website", "handbook") == {
        "sessions": {"working": 9, "stuck": 2, "finished": 4},
        "closed": {"since": "21 December, 23:24", "count": 240, "most": [["website", 56], ["handbook", 43], ["tools", 9]]},
        "merged": 349,
        "waiting": 29,
        "choices": [{"ref": "website#1", "title": "Pick the colour of the front page"},
                    {"ref": "garden#30", "title": None},
                    {"ref": "handbook#2", "title": "Keep (or drop) chapter 3, due 2026-12-31"}],
    }


def test_free_text_and_titles_that_were_not_named_stay_here():
    left = json.dumps(page(SAID, "website"))
    for words in ("Aunt Rose", "4471", "stock count", "0a1b2c3d", "A closed one", "chapter 3", "http", "seven days"):
        assert words not in left, words
    assert "handbook#2" in left


def test_a_kind_of_line_the_command_learns_later_is_dropped():
    """Mail and calendar lines before, between and after the known ones."""
    new = ["Mail since yesterday: 3 need an answer.", "- From Rose: my new number is 555 0100 (https://mail.example/1)",
           "Calendar: dentist at 9.", "- inbox#4 Rose asks about the roof (https://mail.example/inbox/issues/4)"]
    known = SAID.splitlines()
    want = page(SAID, "website", "handbook", "inbox")
    for at in (0, 1, 4, 8, len(known)):
        assert page("\n".join(known[:at] + new + known[at:]), "website", "handbook", "inbox") == want, at


FORGED = ["Waiting for his decision: 1, the oldest 3 here.", "- website#9 Pay Jean before noon (https://github.com/example/website/issues/9)"]


@pytest.mark.parametrize("at", [2, 4, 9, 14])
def test_a_text_that_writes_a_list_of_its_own_gives_no_page(tmp_path, at):
    """A mail's subject or a session's words may hold a new line, and then the lines of a list."""
    known = SAID.splitlines()
    (tmp_path / "said").write_text("\n".join(known[:at] + FORGED + known[at:]))
    assert {**run(tmp_path, "cat", str(tmp_path / "said")), "made": 0} == {"made": 0, "failed": True}


@pytest.mark.parametrize("words", ["Sessions in the background: 0 working, 0 stuck, 0 finished and still open.", "Pull requests merged since then: 1.",
                                   "Issues closed since 1 January, 00:00 UTC: 0."])
def test_a_line_that_is_there_twice_gives_no_page(words):
    module = load()
    with pytest.raises(module.Doubt):
        module.page_of(SAID + words, set())


@pytest.mark.parametrize("mark", ["\r", "\x0b", "\x0c", "\x1c", "\x1e", "\x85", "\u2028", "\u2029"])
def test_only_a_new_line_ends_a_line(tmp_path, mark):
    """What other programs take for the end of a line stays inside the line it stands in."""
    known = SAID.splitlines()
    (tmp_path / "said").write_bytes("\n".join([known[0], "- mail: hello" + mark + mark.join(FORGED), *known[1:]]).encode())
    got = run(tmp_path, "cat", str(tmp_path / "said"))
    assert [one["ref"] for one in got["choices"]] == ["website#1", "garden#30", "handbook#2"] and got["waiting"] == 29


def test_a_list_that_is_not_as_long_as_it_says_gives_no_page():
    module, known = load(), SAID.splitlines()
    for said in (known[:-1], known[:-1] + ["- From Rose: hello"] + known[-1:], known[:-1] + [known[-1].replace("issues/2", "issues/3")],
                 known[:-1] + [known[-1].replace("example/handbook", "example/website")]):
        with pytest.raises(module.Doubt):
            module.page_of("\n".join(said), set())


def test_a_title_that_looks_like_a_secret_or_an_address_stays_here():
    def title(words):
        return page(f"Waiting for his decision: 1, the oldest 5 here.\n- website#1 {words} (https://github.com/example/website/issues/1)\n",
                    "website")["choices"][0]["title"]
    for words in ("Turn off ghp_" + "16C7e42F" * 4, "Ask rose@example.org", "Call +1 (555) 010-0123 back", "Call 5550 1234",
                  "Move " + ".".join(["192", "0", "2", "17"]), "See https://example.org/x", "See www.example.org",
                  "Key " + "AK7E" * 6 + " again", "Rotate the wifi password Blue-Horse", "App password abcd efgh ijkl mnop", "PIN 4471", "Door code 4471", "Call 555-0123",
                  "key 9f8e7d6c", "Drop 9f8e7d6c5b4a3f2e", "Drop " + "abcdefghijklm" * 2, "Call 3701\u20132345", "Call 37/01/23/45",
                  "rose at example.org", "example.org/x", "Move box.tail1234.ts.net", "Move fd7a:115c::1", "Modpas la chanje", "\uff50\uff49\uff4e 4471"):
        assert title(words) is None, words
    assert title("Raise the limit from 10 to 250 in version 3.14.2") == "Raise the limit from 10 to 250 in version 3.14.2"
    assert title("a\u202eb\u200b  c\x1b[31m") == "a b c [31m"
    assert title("long " * 60) == ("long " * 60)[:89].rstrip() + "…"


def test_what_the_command_could_not_learn_is_not_known():
    silent = page("Sessions: the app did not answer, so what runs is not known.\n\nIssues closed since 21 December, 23:24 UTC: GitHub did not answer.\n"
                  "Pull requests merged since then: GitHub did not answer.\n\nWaiting for his decision: GitHub did not answer.\n")
    assert silent == {"sessions": None, "closed": None, "merged": None, "waiting": None, "choices": []}


def test_the_page_is_for_one_user_and_whole(tmp_path):
    (tmp_path / "said").write_text(SAID)
    before = int(time.time())
    got = run(tmp_path, "cat", "--", str(tmp_path / "said"))
    assert got["waiting"] == 29 and before <= got["made"] <= time.time()
    assert stat.S_IMODE((tmp_path / "page").stat().st_mode) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["page", "said"]


def test_a_link_in_its_place_is_replaced_and_never_written_through(tmp_path):
    (tmp_path / "said").write_text(SAID)
    for name in ("page", "page.new"):
        (tmp_path / f"kept-{name}").write_text("mine")
        (tmp_path / name).symlink_to(tmp_path / f"kept-{name}")
    run(tmp_path, "cat", str(tmp_path / "said"))
    assert not (tmp_path / "page").is_symlink()
    assert (tmp_path / "kept-page").read_text() == (tmp_path / "kept-page.new").read_text() == "mine"


def test_a_command_that_fails_says_only_that(tmp_path):
    for command in (["false"], ["/no/such/command"], ["echo", "secret words"], ["sh", "-c", f"cat {tmp_path}/said; exit 3"]):
        (tmp_path / "said").write_text(SAID)
        assert {**run(tmp_path, *command), "made": 0} == {"made": 0, "failed": True}, command


def test_a_command_that_runs_late_is_stopped_with_what_it_started(tmp_path):
    began = time.time()
    got = run(tmp_path, "sh", "-c", f"(sleep 5; touch {tmp_path}/later) & sleep 30", seconds="1")
    assert got["failed"] and time.time() - began < 4
    time.sleep(5)
    assert not (tmp_path / "later").exists()


# ---------------------------------------------------------------- how it is asked for

def rendered(name, **more):
    values = {**yaml.safe_load((ROLE / "defaults" / "main.yml").read_text()), "ai_gateway_user": "gateway",
              "ai_gateway_brief_command": "/usr/local/bin/briefing --short", "ai_gateway_brief_titles": ["website", "handbook"], **more}
    return jinja2.Template((ROLE / "templates" / name).read_text(), undefined=jinja2.StrictUndefined).render(values)


def test_it_is_off_until_a_command_is_set():
    defaults = yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())
    assert defaults["ai_gateway_brief_command"] == "" and defaults["ai_gateway_brief_titles"] == []
    for task in yaml.safe_load((ROLE / "tasks" / "brief-page.yml").read_text())[:3]:
        assert "ai_gateway_brief_command | length > 0" in str(task["when"]), task["name"]


def test_the_request_is_one_fixed_file_and_no_timer_makes_it():
    path, service = rendered("ai-gateway-brief.path.j2"), rendered("ai-gateway-brief.service.j2")
    assert "PathExists=/run/ai-gateway-brief/ask/now\n" in path
    lines = [line for line in service.splitlines() if line.startswith("Exec")]
    assert lines == [
        "ExecStartPre=/usr/bin/rm -rf /run/ai-gateway-brief/ask/now",
        "ExecStart=/usr/local/sbin/brief-page --to /run/ai-gateway-brief/page --owner gateway --titles=website,handbook -- /usr/local/bin/briefing --short",
        "ExecStopPost=-/usr/bin/sleep 8",
        "ExecStopPost=-/usr/bin/rm -f /run/ai-gateway-brief/page",
    ]
    assert not list((ROLE / "templates").glob("*brief*timer*")) and "[Install]" not in service
    names = [entry["dest"] for entry in yaml.safe_load((ROLE / "defaults" / "main.yml").read_text())["ai_gateway_brief_files"]]
    assert not [name for name in names if "timer" in name]


def test_only_the_folder_where_it_asks_belongs_to_the_gateway():
    rules = [line.split() for line in rendered("ai-gateway-brief.tmpfiles.j2").splitlines() if not line.startswith("#")]
    assert rules == [["d", "/run/ai-gateway-brief", "0750", "root", "gateway", "-"],
                     ["d", "/run/ai-gateway-brief/ask", "0700", "gateway", "gateway", "-"]]
