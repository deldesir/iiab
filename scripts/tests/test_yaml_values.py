"""modules/yaml_values.py: the values of one YAML file set in another, whose other lines stay as they are. What each text
should become is written out by hand below."""
import importlib.util
import random
from pathlib import Path

import pytest
import yaml

SPEC = importlib.util.spec_from_file_location("yaml_values", Path(__file__).resolve().parents[2] / "modules" / "yaml_values.py")
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)

WANTED = """\
quiet: true            # a comment of the repository
tools:
  folders: [/srv/tools]
  limit: 1024
"""
BLOCK = """\
quiet: true
tools:
  folders:
  - /srv/tools
  limit: 1024
"""


def put(text, wanted=WANTED, last=None, overwrite=False):
    return module.set_values(wanted, text, last or {}, overwrite, "/box/settings.yaml")[:2]


@pytest.mark.parametrize("before, after", [
    ("", BLOCK),
    ("# mine\n", "# mine\n" + BLOCK),
    ("{}\n", BLOCK),
    ("null\n", BLOCK),
    # the keys that are there keep their lines, their comments and their quotes
    ("# mine\nmodel: 'y'   # the good one\nkey: \"abc\"\n\n# the end\n",
     "# mine\nmodel: 'y'   # the good one\nkey: \"abc\"\n\n# the end\n" + BLOCK),
    ("model: a", "model: a\n" + BLOCK),                                      # no line end after the last line
    ("model: a\r\n", "model: a\r\n" + BLOCK),
    # a section that holds other values gets the new ones at its end, behind its own comments
    ("tools:\n    # mine\n    speed: 007\n    # limit: 5\n\n# below\nmodel: a\n",
     "tools:\n    # mine\n    speed: 007\n    # limit: 5\n    folders:\n    - /srv/tools\n    limit: 1024\n\n# below\nmodel: a\nquiet: true\n"),
    # a text of several lines is no comment, whatever its last line looks like
    ("tools:\n  note: |\n    One.\n    # Two\nmodel: >+\n  Three.\n\n",
     "tools:\n  note: |\n    One.\n    # Two\n  folders:\n  - /srv/tools\n  limit: 1024\nmodel: >+\n  Three.\n\nquiet: true\n"),
    # a section without a value counts as empty
    ("tools:\n  # limit: 5\nmodel: a\n", "tools:\n  folders:\n  - /srv/tools\n  limit: 1024\n  # limit: 5\nmodel: a\nquiet: true\n"),
    ("tools: {}   # none yet\nmodel: a\n", "tools:   # none yet\n  folders:\n  - /srv/tools\n  limit: 1024\nmodel: a\nquiet: true\n"),
    ("tools:   # none yet\n  limit:   # goes with its value\nquiet:\n", "tools:   # none yet\n  limit: 1024\n  folders:\n  - /srv/tools\nquiet: true\n"),
    # a mapping on one line stays on it, and JSON stays JSON
    ("tools: {speed: 7, on: 'y'}   # mine\nmodel: a\n", """tools: {speed: 7, on: 'y', "folders": ["/srv/tools"], "limit": 1024}   # mine\nmodel: a\nquiet: true\n"""),
    ('{"model": "a", "tools": {"limit": 1024}}\n', '{"model": "a", "tools": {"limit": 1024, "folders": ["/srv/tools"]}, "quiet": true}\n'),
    ("---\nmodel: a\n...\n", "---\nmodel: a\n" + BLOCK + "...\n"),
])
def test_the_values_are_added_and_the_other_lines_stay(before, after):
    assert put(before) == (after, [])
    assert put(after) == (after, [])                                          # and a second run changes nothing


def test_a_value_changed_by_hand_is_named_and_kept():
    text = "tools:\n  limit: 60\n  folders: [/srv/tools, /srv/mine]\nquiet: 1\n"
    assert put(text) == (text, ["quiet", "tools.folders", "tools.limit"])     # 1 is not true
    assert put(text, overwrite=True) == ("tools:\n  limit: 1024\n  folders:\n  - /srv/tools\nquiet: true\n",
                                         ["quiet", "tools.folders", "tools.limit"])


@pytest.mark.parametrize("text, named", [
    ("tools:\n  limit: null   # none, by hand\n  folders:\n  - /srv/tools\nquiet: true\n", ["tools.limit"]),
    ("tools:\nquiet: ~\n", ["quiet", "tools"]),
    ("tools: 5\n", ["tools"]),
])
def test_a_value_emptied_by_hand_is_one_that_was_changed(text, named):
    last = {"quiet": True, "tools": {"folders": ["/srv/tools"], "limit": 1024}}
    assert put(text, last=last) == (text, named)


def test_texts_that_another_reader_takes_for_something_else_are_quoted():
    wanted = "a: 'y'\nb: 'N'\nc: '1e3'\nd: 'no'\ne: '012'\nf: yes sir\ng: 'caf\u00e9 " + "long " * 30 + "'\nh: '-_'\n"
    assert put("", wanted)[0] == "a: 'y'\nb: 'N'\nc: '1e3'\nd: 'no'\ne: '012'\nf: yes sir\ng: 'caf\u00e9 " + "long " * 30 + "'\nh: '-_'\n"


def test_a_new_value_of_the_repository_replaces_the_one_an_earlier_run_set():
    last = {"tools": {"limit": 60, "folders": {"a": 1}}, "quiet": True}
    text = "quiet: true\ntools:\n  limit: 60  # goes with its value\n  mine: 1  # stays\n  folders:\n    a: 1\nmodel: a\n"
    assert put(text, last=last) == ("quiet: true\ntools:\n  limit: 1024\n  mine: 1  # stays\n  folders:\n  - /srv/tools\nmodel: a\n", [])


def test_lines_added_to_a_section_stand_above_the_next_one_that_changes():
    assert put("a:\n  b:\n    c: 1\nd: 2\n", "a: {b: {e: 3}, f: 4}\nd: 5\ng: 6\n", {"d": 2}) == (
        "a:\n  b:\n    c: 1\n    e: 3\n  f: 4\nd: 5\ng: 6\n", [])


SECRET = "hunter2-hunter2"


@pytest.mark.parametrize("text, said", [
    (f"a: 1\npassword: [{SECRET}\nb: 2\n", "NOT VALID YAML: /box/settings.yaml, LINE 3"),
    (f"password: !vault {SECRET}\n", "NOT VALID YAML: /box/settings.yaml, LINE 1"),
    (f"{SECRET}: 2026-02-31\n", "NOT VALID YAML: /box/settings.yaml"),
    (f"a: !!timestamp {SECRET}\n", "NOT VALID YAML: /box/settings.yaml"),
    (f"a: &a [*a, {SECRET}]\n", "NOT VALID YAML: /box/settings.yaml"),
    (f"- {SECRET}\n", "NO KEYS AT THE TOP OF: /box/settings.yaml"),
    # the value of tools stands under another name too, and that one would change with it
    (f"password: {SECRET}\nmine: &a\n  limit: 5\ntools: *a\nother: *a\n", None),
    (f"tools: &a\n  speed: {SECRET}\nother: *a\n", "THE VALUES CAN'T BE SET WITHOUT TOUCHING THE REST OF: /box/settings.yaml"),
])
def test_a_text_that_cannot_be_changed_is_refused_without_a_word_of_it(text, said):
    if said is None:
        assert put(text, "tools: {speed: 1}\n") == (f"password: {SECRET}\nmine: &a\n  limit: 5\ntools:\n  limit: 5\n  speed: 1\nother: *a\n", [])
        return
    with pytest.raises(module.Refused) as fault:
        put(text)
    assert str(fault.value) == said
    assert fault.value.__context__ is None or fault.value.__suppress_context__      # no fault of the parser behind it, which quotes the line


@pytest.mark.parametrize("wanted", ["day: 2026-01-04\n", "1: a\n", "a: .nan\n", "- a\n"])
def test_a_file_of_the_repository_holds_plain_values(wanted):
    with pytest.raises(module.Refused):
        put("a: 1\n", wanted)


def some(rng, depth=0):
    kind = rng.choice("mmmlst" if depth < 3 else "st")
    if kind == "m":
        return {rng.choice("abcdefgh"): some(rng, depth + 1) for _ in range(rng.randrange(5))}
    if kind == "l":
        return [some(rng, depth + 1) for _ in range(rng.randrange(4))]
    return rng.choice([1, True, None, "x", "a: b", "# no", "two\nlines\n", "\n", "- x", "'", "  led", "é" * 90, 2.5])


def set_in(here, wanted):
    """The rule in its shortest form: a mapping is followed, and anything else is replaced."""
    if not isinstance(here, dict) or not isinstance(wanted, dict):
        return wanted
    return {**here, **{key: set_in(here.get(key), value) for key, value in wanted.items()}}


@pytest.mark.parametrize("seed", range(4))
def test_made_up_texts_come_to_hold_both_and_lose_no_comment_of_a_line_that_stays(seed):
    rng = random.Random(seed)  # noqa: S311
    for turn in range(40):
        here, wanted = ({key: some(rng) for key in rng.sample("abcdefgh", rng.randrange(1, 5))} for _ in range(2))
        lines = yaml.safe_dump(here, sort_keys=False, indent=rng.choice([2, 4]), allow_unicode=True).splitlines(keepends=True)
        marks = [f"# mark {number}\n" for number in range(len(lines))]
        mixed = "".join(part for pair in zip(marks, lines) for part in pair) + "# the end"
        text = mixed if yaml.safe_load(mixed) == here else "".join(lines)     # a mark inside a text of several lines is no comment
        new = module.set_values(yaml.safe_dump(wanted), text, {}, True, "x")[0]
        assert module.same(yaml.safe_load(new), set_in(here, wanted)), (turn, text, wanted)
        if text == mixed:
            for key in set(here) - set(wanted):                               # a section nobody asked for, line by line
                first = lines.index(next(line for line in lines if line.startswith(f"{key}:")))
                assert "".join(part for pair in list(zip(marks, lines))[first:first + 1] for part in pair) in new, (turn, key)
        assert module.set_values(yaml.safe_dump(wanted), new, {}, False, "x")[:2] == (new, [])
