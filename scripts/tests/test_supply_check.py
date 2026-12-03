"""supply-check (roles/ai-gateway/files): the parsing and the severity policy, no box reached."""
import importlib.machinery
import importlib.util
import json
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]


def load():
    loader = importlib.machinery.SourceFileLoader("supply_check", str(ROOT / "roles" / "ai-gateway" / "files" / "supply-check"))
    spec = importlib.util.spec_from_loader("supply_check", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_forks_table_parses_and_names_every_pin_role():
    sc = load()
    rows = sc.load_forks(ROOT / "scripts" / "forks.tsv")
    names = {r["name"] for r in rows}
    assert {"courier", "mailroom", "wuzapi", "frappe"} <= names
    assert not [r["name"] for r in rows if r["kind"].startswith("own")], "own rows belong in the box's local file"
    for r in rows:
        assert r["kind"] in {"go", "python", "frappe", "js", "ansible", "copy", "own", "own-aux"}, r
        if r["pin"] != "-":
            role, _, var = r["pin"].partition(":")
            assert (ROOT / "roles" / role / "defaults" / "main.yml").exists(), r["pin"]
            assert var.endswith("_release"), r["pin"]
        assert r["sync"] in {"branch", "tag", "-"}, r
        if r["kind"].startswith("own"):
            assert r["upstream"] == "-" and r["sync"] == "-"
        else:
            assert "/" in r["upstream"]


def test_local_rows_replace_by_name_and_follow_the_table(tmp_path):
    sc = load()
    table = tmp_path / "forks.tsv"
    table.write_text("# a comment\ncourier\tgo\to/courier\tmain\tu/courier\tmain\t-\ttag\tpublic\n"
                     "tool\town\to/tool\tmain\t-\t-\t-\t-\tas the table has it\n")
    local = tmp_path / "forks.local.tsv"
    local.write_text("tool\town\to/tool\tmain\t-\t-\t-\t-\tas the box has it\n"
                     "notes\town-aux\to/notes\tmain\t-\t-\t-\t-\tonly on the box\n")
    rows = sc.merge_forks(sc.load_forks(table), sc.load_forks(local))
    assert [r["name"] for r in rows] == ["courier", "tool", "notes"]
    assert {r["name"]: r["notes"] for r in rows}["tool"] == "as the box has it"
    assert sc.merge_forks(sc.load_forks(table), []) == sc.load_forks(table)


def test_held_forks_are_noted_not_warned(tmp_path):
    sc = load()
    held_file = tmp_path / "forks-held.tsv"
    held_file.write_text("# name\tsince\tplan\treason\nPOSNext\t2026-11-30\tF-44\tthe rule is rebuilt first\n")
    held = sc.load_held(held_file)
    assert held == {"POSNext": {"since": "2026-11-30", "plan": "F-44", "reason": "the rule is rebuilt first"}}
    assert sc.load_held(tmp_path / "absent.tsv") == {}
    assert "POSNext" in sc.load_held(ROOT / "scripts" / "forks-held.tsv")
    # a held fork behind upstream is a NOTE with the reason; the same fork level is OK; an unheld one behind is a WARN
    row = {"name": "POSNext", "fork": "o/POSNext", "branch": "develop", "upstream": "u/POSNext", "upstream_branch": "develop", "pin": "-"}
    calls = {"repos/o/POSNext/compare/develop...u:develop": {"ahead_by": 75, "behind_by": 95},
             "repos/u/POSNext/releases/latest": {"tag_name": "v3.0.0"}, "repos/o/POSNext/releases/latest": {}}
    sc.gh_json = lambda path: (calls.get(path, {}), "")
    for held_row, expect in ((held["POSNext"], "NOTE"), (None, "WARN")):
        report = sc.Report()
        sc.check_fork(report, row, held_row)
        levels = [lvl for lvl, _, _ in report.rows]
        assert levels[0] == expect, (held_row, levels)
    report = sc.Report()
    calls["repos/o/POSNext/compare/develop...u:develop"] = {"ahead_by": 0, "behind_by": 95}
    sc.check_fork(report, row, held["POSNext"])
    assert [lvl for lvl, _, _ in report.rows][0] == "OK"


def test_govulncheck_stream_and_policy():
    sc = load()
    stream = "\n".join(json.dumps(o) for o in [
        {"config": {"protocol_version": "v1.0.0"}},
        {"osv": {"id": "GO-1", "summary": "stdlib thing"}},
        {"osv": {"id": "GO-2", "summary": "module thing"}},
        {"osv": {"id": "GO-3", "summary": "unreleased fix"}},
        {"finding": {"osv": "GO-1", "fixed_version": "v1.27.2", "trace": [{"module": "stdlib", "version": "v1.27.0"}]}},
        {"finding": {"osv": "GO-2", "fixed_version": "v0.62.0", "trace": [{"module": "golang.org/x/net", "version": "v0.60.0"}]}},
        {"finding": {"osv": "GO-2", "fixed_version": "v0.62.0", "trace": [{"module": "golang.org/x/net", "version": "v0.60.0"}]}},
        {"finding": {"osv": "GO-3", "fixed_version": "v0.58.1-0.20261009181718-2f1f834330b2", "trace": [{"module": "golang.org/x/crypto", "version": "v0.58.0"}]}},
    ])
    rows, osvs = sc.parse_govulncheck(stream)
    assert len(rows) == 3 and osvs["GO-2"] == "module thing"
    assert sc.go_level("stdlib", "v1.27.2")[0] == "CRIT"
    assert sc.go_level("golang.org/x/net", "v0.62.0")[0] == "CRIT"
    assert sc.go_level("golang.org/x/crypto", "v0.58.1-0.20261009181718-2f1f834330b2")[0] == "WARN"
    assert sc.go_level("golang.org/x/crypto", "")[0] == "WARN"


def test_pip_audit_rows_and_accept_file(tmp_path):
    sc = load()
    data = {"dependencies": [
        {"name": "certifi", "version": "2026.6.17", "vulns": [{"id": "PYSEC-2026-4320", "fix_versions": ["2026.10.18"], "aliases": ["GHSA-x"]}]},
        {"name": "chromadb", "version": "1.5.9", "vulns": [{"id": "PYSEC-2026-311", "fix_versions": [], "aliases": []}]},
        {"name": "fastapi", "version": "0.128.0", "vulns": []},
    ]}
    rows = sc.pip_audit_rows(data)
    assert [(r[0], bool(r[3])) for r in rows] == [("certifi", True), ("chromadb", False)]
    accept = tmp_path / "accept"
    accept.write_text("# tolerated\nGHSA-x   # embedded use only\n\nnpm:builder-cli:ws # dev server\n")
    ids = sc.load_accept(accept)
    assert ids == {"GHSA-x": "embedded use only", "npm:builder-cli:ws": "dev server"}
    assert sc.load_accept(tmp_path / "missing") == {}


def test_python_eol_and_versions():
    sc = load()
    import datetime as dt
    today = dt.date(2026, 11, 7)
    assert "end of life" in sc.python_eol("3.10.20", today)
    assert sc.python_eol("3.14.5", today) == ""
    assert sc.python_eol("4.0.0", today) == ""
    assert sc.version_tuple("v26.3.74") > sc.version_tuple("v26.3.68-1")
    assert sc.version_tuple("v1.0.9") < sc.version_tuple("v1.0.19")


def test_report_renders_crit_summary_last():
    sc = load()
    import datetime as dt
    r = sc.Report()
    r.add("OK", "go", "courier: fine")
    r.add("CRIT", "python", "gateway: x -> 1.2")
    r.add("WARN", "github", "frappe: 44 behind")
    text = sc.render(r, "box", dt.datetime(2026, 11, 7, 8, 30, tzinfo=dt.timezone.utc), 12.0)
    assert text.index("[go]") < text.index("[python]") < text.index("[github]")
    assert text.rstrip().splitlines()[-2].startswith("summary: 1 CRIT, 1 WARN, 1 OK, 0 SKIP")
    assert text.rstrip().splitlines()[-1] == "  CRIT [python] gateway: x -> 1.2"
    assert r.count("CRIT") == 1


def test_grouping_and_version_order():
    sc = load()
    assert sc.newest(["2.14.0", "2.15.0", "2.9.9"]) == "2.15.0"
    assert sc.newest(["go1.26.9", "go1.26.10"]) == "go1.26.10"
    assert sc.newest([]) == ""
    rows = {("GO-1", "stdlib", "go1.26.0"): "go1.26.2", ("GO-2", "stdlib", "go1.26.0"): "go1.26.10", ("GO-3", "golang.org/x/net", "v0.59.0"): "v0.62.0"}
    g = sc.group_go(rows)
    assert set(g) == {("stdlib", "go1.26.0"), ("golang.org/x/net", "v0.59.0")} and sc.newest(g[("stdlib", "go1.26.0")].values()) == "go1.26.10"
    py = sc.group_python([("pyjwt", "2.13.0", "PYSEC-1", ["2.14.0"], []), ("pyjwt", "2.13.0", "PYSEC-1", ["2.14.0"], []), ("pyjwt", "2.13.0", "PYSEC-2", ["2.15.0"], ["GHSA-a"])])
    assert list(py) == [("pyjwt", "2.13.0")] and len(py[("pyjwt", "2.13.0")]) == 2
    assert sc.ids_text(["a", "b", "c", "d", "e", "f"]) == "a, b, c, d, +2 more"


def test_drift_reads_github_compare_from_the_fork_side():
    sc = load()
    # upstream 24 commits ahead of the fork, the fork carrying 65 of its own
    assert sc.drift({"ahead_by": 24, "behind_by": 65, "status": "diverged"}) == (24, 65)
    assert sc.drift({}) == (0, 0)


def test_main_gives_a_system_unit_a_home(tmp_path, monkeypatch):
    """A system unit has no HOME, and gh then reads no login: main defaults it to root's."""
    sc = load()
    seen = {}
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setattr(sc, "check_go", lambda report, accept: seen.setdefault("home", sc.os.environ.get("HOME")))
    rc = sc.main(["--only", "go", "--state-dir", str(tmp_path), "--accept", str(tmp_path / "none"),
                  "--forks", str(tmp_path / "none.tsv")])
    assert rc == 0
    assert seen["home"] == "/root"
    assert (tmp_path / "last.txt").is_file()


def test_a_copy_is_reported_as_taken_from_upstream_and_not_compared():
    sc = load()
    copies = {r["name"] for r in sc.load_forks(ROOT / "scripts" / "forks.tsv") if r["kind"] == "copy"}
    assert copies == {"lending", "print_designer", "insights", "lms", "helpdesk", "education", "marley"}
    sc.run = lambda *a, **k: (0, "", "")
    row = {"name": "lending", "kind": "copy", "fork": "o/lending", "branch": "develop", "upstream": "u/lending", "upstream_branch": "develop", "pin": "-"}
    asked = []
    for answer, level, words in (({"files": [], "ahead_by": 3}, "OK", "no file changed"),
                                 ({"files": [{"filename": "x.py"}]}, "WARN", "changes 1 file(s)"),
                                 ("not json", "WARN", "compare of the copy")):
        sc.gh_json = lambda path, a=answer: (asked.append(path), (a, "" if isinstance(a, dict) else "boom"))[1]
        report = sc.Report()
        sc.check_github(report, {}, [row])
        assert len(report.rows) == 1 and report.rows[0][0] == level and words in report.rows[0][2], report.rows
    assert set(asked) == {"repos/o/lending/compare/u:develop...develop"}
