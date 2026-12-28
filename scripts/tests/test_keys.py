"""Who can sign in as root on each box, against the list in the inventory: the fingerprint the
tool computes, the line the probe reports, what the check says of an unknown or a missing key,
and the three commands. Keys are made here, by ssh-keygen, for the length of a test."""
import datetime as dt
import os
import shutil
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from fleet_tool import checks, cli, config, keys

PROBE = Path(__file__).resolve().parents[1] / "fleet-probe"


def make_key(tmp_path, name, comment):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(tmp_path / name)], check=True)
    line = (tmp_path / f"{name}.pub").read_text().strip()
    said = subprocess.run(["ssh-keygen", "-lf", str(tmp_path / f"{name}.pub")], capture_output=True, text=True, check=True).stdout.split()
    return line, said[1]


@pytest.fixture
def ring(tmp_path, monkeypatch):
    """Four keys: the hub's own, two listed ones, and one that is not listed."""
    hub_dir = tmp_path / "hubssh"
    hub_dir.mkdir()
    r = {n: make_key(tmp_path, n, c) for n, c in (("phone", "phone@pocket"), ("laptop", "me@laptop"), ("stranger", "who@where"))}
    r["hub"] = make_key(hub_dir, "id_ed25519", "root@box")
    monkeypatch.setattr(keys, "HUB_PUBKEYS", hub_dir)
    return r


# What sudo answers about an account, word for word: Ubuntu 24.04's sudo 1.9.15 for ubuntu and www-data, 26.04's sudo-rs 0.2.13 for the rest.
SUDO_SAYS = {
    "ubuntu": "Matching Defaults entries for ubuntu on box:\n    env_reset, mail_badpass,\n    use_pty\n\nUser ubuntu may run the following commands on box:\n    (ALL : ALL) ALL\n    (ALL) NOPASSWD: ALL\n",
    "www-data": "User www-data may run the following commands on box:\n    (root) NOPASSWD: /sbin/fake-hwclock\n    (root) NOPASSWD: /usr/bin/timedatectl\n    (root) NOPASSWD: /bin/date\n",
    "frappe": "User frappe may run the following commands on box-000:\n    (ALL) NOPASSWD: /usr/bin/supervisorctl\n    (ALL) NOPASSWD: /usr/sbin/nginx\n",
    "iiab-admin": "User iiab-admin may run the following commands on box-000:\n    (ALL : ALL) ALL\n",
}


def stand_ins(where):
    """getent, id and sudo for a made-up machine, whose folder the environment names (BOX): `passwd` lists its accounts, `groups` has a
    line "account group group" for each, and `sudo` a file for each account sudo has an answer for."""
    where.mkdir()
    for name, does in (("getent", 'cat "$BOX/passwd" 2>/dev/null || echo root:x:0:0:root:/root:/bin/bash'),
                       ("id", 'case $1 in -u) awk -F: -v w="$2" \'$1 == w { print $3; found = 1 } END { exit !found }\' "$BOX/passwd";; -nG) sed -n "s/^$2 //p" "$BOX/groups";; *) exec /usr/bin/id "$@";; esac'),
                       ("sudo", 'cat > /dev/null; [ "$LC_ALL" = C ] || { echo "Utilisateur inconnu au bataillon"; exit; }; for who; do :; done; echo "$who" >> "$BOX/sudo-asked"\n'
                                'if [ -e "$BOX/sudo-waits" ]; then trap "" TERM; exec sleep 20 > /dev/null; fi; grep -q "^$who:" "$BOX/passwd" || { echo "sudo: unknown user $who" >&2; exit 1; }; cat "$BOX/sudo/$who" 2>/dev/null || echo "User $who is not allowed to run sudo on box-000."')):
        (where / name).write_text(f"#!/bin/bash\n{does}\n")
        (where / name).chmod(0o755)
    return f"{where}:{os.environ['PATH']}"


def account(home, who, *lines, number=1000, groups="", sudo=None, file=".ssh/authorized_keys"):
    """An account of a made-up machine, with the key lines it holds; returns its key file."""
    (home / "sudo").mkdir(parents=True, exist_ok=True)
    with (home / "passwd").open("a") as f:
        f.write(f"{who}:x:{number}:{number}::{home}/home/{who}:/bin/bash\n")
    with (home / "groups").open("a") as f:
        f.write(f"{who} {who} {groups}\n")
    if sudo or who in SUDO_SAYS:
        (home / "sudo" / who).write_text(sudo or SUDO_SAYS[who])
    path = home / "home" / who / file
    if lines:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")
    return path


@pytest.fixture
def boxes(scratch, monkeypatch):
    """Each box's root folder as a folder of the test: the tool's own shell commands run there, so
    a line lost or glued to its neighbour shows. `boxes.hold` writes an authorized_keys as it is
    given; a box in `boxes.silent` does not answer; a command in `boxes.refuse` fails."""
    class Boxes:
        silent, refuse, ran, offers = set(), {}, [], None

        def file(self, box):
            return scratch / "root" / box / ".ssh" / "authorized_keys"

        def hold(self, box, *lines, end="\n"):
            self.file(box).parent.mkdir(parents=True, exist_ok=True)
            self.file(box).write_text("\n".join(lines) + end)

        def lines(self, box):
            return self.file(box).read_text().splitlines()

        def program(self, box):
            p = scratch / "root" / box / "sbin" / "fleet-backup-give"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("#!/bin/sh\n")
            p.chmod(0o755)

    r = Boxes()
    r.silent, r.refuse, r.ran = set(), {}, []
    path = stand_ins(scratch / "stand-ins")

    def run_afresh(box, cmd, timeout=120):
        r.ran.append((box["id"], cmd))
        if box["id"] in r.silent:
            return 255, "ssh: connect to host: timed out", None
        for part, answer in r.refuse.items():
            if part in cmd:
                return (*answer, None)
        home = scratch / "root" / box["id"]
        cmd = cmd.replace("/root/.ssh", str(home / ".ssh"))
        p = subprocess.run(["bash", "-c", cmd.replace("/usr/local/sbin", str(home / "sbin")) if cmd.startswith("test -x") else cmd], capture_output=True, text=True,
                           env={**os.environ, "PATH": path, "BOX": str(home), "SSHD_CONFIG": str(home / "sshd_config")})
        on_it = {f[1] for f in map(keys.split_line, r.lines(box["id"]) if r.file(box["id"]).exists() else []) if f}
        offered = [r.offers] if r.offers else [fp for kind in ("rsa", "ecdsa", "ed25519") for fp, name in keys.hub_files().items() if name.split(".")[0] == f"id_{kind}"]      # ssh's own order
        return p.returncode, (p.stdout if p.returncode == 0 else p.stdout + p.stderr).strip(), next((fp for fp in offered if fp in on_it), None)
    monkeypatch.setattr(keys, "run_afresh", run_afresh)
    return r


def keep_list(scratch, ring, *names, box=None):
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    rows = [{"name": n, "key": ring[n][0]} for n in names]
    if box:
        next(b for b in inv["boxes"] if b["id"] == box)["root_keys"] = rows
    else:
        inv["root_keys"] = rows
    (scratch / "fleet.yml").write_text(yaml.safe_dump(inv, sort_keys=False))


def test_the_fingerprint_is_the_one_ssh_keygen_prints(ring):
    for line, fp in ring.values():
        assert keys.fingerprint(line) == fp and fp.startswith("SHA256:")
    line, fp = ring["phone"]
    assert keys.fingerprint('command="/bin/true",no-pty ' + line) == fp                    # a line from authorized_keys may begin with options
    assert keys.fingerprint(" ".join(line.split()[:2])) == fp                               # and may have no comment
    for junk in ("", None, "ssh-ed25519", "ssh-ed25519 not-base64!!", "hello world", "# ssh-ed25519", "-----BEGIN OPENSSH PRIVATE KEY-----"):
        assert keys.fingerprint(junk) is None
    assert keys.short(fp) == fp[:19] + "…" and keys.hub_own() == {ring["hub"][1]: "the hub's own"}


def probe_part(line):
    """The probe's reading of the key files, and the one line of it that a test asks for."""
    text = PROBE.read_text()
    text = text[text.index("root_keys_text() {"):text.index("# the other accounts that may become root")]
    return "\n".join(ln for ln in text.splitlines() if not ln.startswith('echo "root_key') or ln.startswith(line))


def test_the_probe_reports_the_fingerprints_and_says_none_when_there_is_no_key(tmp_path, ring):
    text = probe_part('echo "root_keys=')
    held, second = tmp_path / "authorized_keys", tmp_path / "authorized_keys2"
    held.write_text(ring["hub"][0] + "\n" + 'no-pty ' + ring["phone"][0] + "\n\n# a comment\n" + ring["hub"][0] + "\n")

    def probe(path):
        return subprocess.run(["bash", "-c", text], env={"PATH": "/usr/bin:/bin", "ROOT_KEYS_FILE": str(path), "ROOT_KEYS_FILE_2": str(second)}, capture_output=True, text=True).stdout.strip()
    said = probe(held)
    told = said[len("root_keys="):].strip(",").split(",")
    assert said.startswith("root_keys=") and sorted(told) == sorted([ring["hub"][1], ring["phone"][1]])      # each once, though the file holds one of them twice
    assert probe(tmp_path / "no-such-file") == "root_keys=none"
    (tmp_path / "empty").write_text("")
    assert probe(tmp_path / "empty") == "root_keys=none"
    second.write_text(ring["stranger"][0] + "\n")                                             # ssh reads this file too, and a key there opens the box
    assert probe(tmp_path / "empty") == f"root_keys={ring['stranger'][1]}," and ring["stranger"][1] in probe(held)
    assert "root_keys" in checks.PROBE_KEYS and checks.parse_probe("disk_free_gb=9\n", [])["root_keys"] == "?"       # an older probe: unknown, not "no keys"
    assert checks.parse_probe(said + "\n", [])["root_keys"] == said[len("root_keys="):]


def test_the_probe_sees_every_line_that_sshd_takes(tmp_path, ring):
    """ssh-keygen skips a line with two blanks before its key, and a whole file whose first line speaks of a private key. sshd takes both."""
    held, stranger, phone = tmp_path / "authorized_keys", ring["stranger"], ring["phone"]
    for text in (f"no-pty  {stranger[0]}\n", f"no-pty \t {stranger[0]}\n", f"  {stranger[0]}\n", f"a PRIVATE KEY of somebody\n{stranger[0]}\n", f'command="a  b"\t\t{stranger[0]}\r\n'):
        held.write_text(text + phone[0] + "\n")
        run = lambda line: subprocess.run(["bash", "-c", probe_part(line)], env={"PATH": "/usr/bin:/bin", "ROOT_KEYS_FILE": str(held), "ROOT_KEYS_FILE_2": "/nowhere"},      # noqa: B023, E731
                                          capture_output=True, text=True).stdout.strip().partition("=")[2]
        assert set(run('echo "root_keys=').strip(",").split(",")) == {stranger[1], phone[1]}, text
        lines = dict(ln.split("=") for ln in run('echo "root_key_lines=').strip(",").split(","))
        assert lines == {phone[1]: "", stranger[1]: keys.limit_mark(keys.split_line(text.splitlines()[-1])[0])}, text


def test_the_check_names_a_key_that_is_not_on_the_list_and_one_that_is_missing(scratch, ring):
    cat = config.load_catalog()
    ok = {"heads": {}, "http": {}, "probes": [], "hub_backup_age_h": 2, "disk_free_gb": "50"}
    fps = lambda *names: ",".join(ring[n][1] for n in names) + ","      # noqa: E731

    def found(root_keys, box_id="box-002"):
        inv = config.load_inventory()
        box = next(b for b in inv["boxes"] if b["id"] == box_id)
        r = checks.evaluate(box, dict(ok, **({} if root_keys is None else {"root_keys": root_keys})), inv, cat)
        return [x for x in r["findings"] if x["code"].startswith("rootkey")]
    assert found(fps("hub", "stranger")) == []                                               # no list is kept: nothing is judged
    keep_list(scratch, ring, "phone", "laptop")
    assert found(fps("hub", "phone", "laptop")) == []                                        # exactly the list, and the hub's own without being written there
    got = found(fps("hub", "phone", "laptop", "stranger"))
    assert got == [{"level": "CRIT", "code": "rootkey", "message": f"1 root key not on the fleet's list ({ring['stranger'][1][:19]}…); fleet keys status box-002"}]
    got = found(fps("hub", "phone"))
    assert got == [{"level": "WARN", "code": "rootkey-missing", "message": "on the fleet's list and not on this box: laptop; fleet keys apply box-002"}]
    got = found("none")                                                                      # no key at all on the box
    assert [x["code"] for x in got] == ["rootkey-missing"] and "laptop, phone" in got[0]["message"]
    assert found(fps("phone", "laptop")) == []                                               # the hub's own key missing is not reported: the hub would not have reached the box
    assert found(None) == [] and found("?") == []                                            # a box whose probe does not report keys yet
    both = found(fps("stranger", "hub"))
    assert [x["level"] for x in both] == ["CRIT", "WARN"]
    keep_list(scratch, ring, "stranger", box="box-003")                                      # a key listed for one box is known there
    assert found(fps("hub", "phone", "laptop", "stranger"), "box-003") == []
    assert [x["code"] for x in found(fps("hub", "phone", "laptop", "stranger"), "box-002")] == ["rootkey"]      # and nowhere else
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    inv["root_keys"].append({"name": "broken", "key": "ssh-ed25519 not-a-key"})              # a list nobody can read is a finding, not the end of the night's check
    (scratch / "fleet.yml").write_text(yaml.safe_dump(inv, sort_keys=False))
    got = found(fps("hub", "phone", "laptop"))
    assert [x["code"] for x in got] == ["rootkey-list"] and got[0]["level"] == "WARN" and "every entry is a name and one OpenSSH public key line" in got[0]["message"]


def test_the_check_records_which_of_the_owners_keys_a_box_holds(scratch, ring):
    cat = config.load_catalog()
    ok = {"heads": {}, "http": {}, "probes": [], "hub_backup_age_h": 2, "disk_free_gb": "50"}
    fps = lambda *names: ",".join(ring[n][1] for n in names) + ","      # noqa: E731

    def held(root_keys, box_id="box-002"):
        inv = config.load_inventory()
        box = next(b for b in inv["boxes"] if b["id"] == box_id)
        return checks.evaluate(box, dict(ok, **({} if root_keys is None else {"root_keys": root_keys})), inv, cat).get("owner_keys", "not said")
    assert held(fps("hub", "phone")) == "not said"                                           # no list is kept: nothing to name
    keep_list(scratch, ring, "phone", "laptop")
    assert held(fps("hub", "laptop", "phone")) == ["phone", "laptop"]                        # by name, in the list's order; the hub's own is not among them
    assert held(fps("hub", "phone", "stranger")) == ["phone"]                                # a key that is not on the list is never named as his
    assert held("none") == []                                                                # looked at, and no listed key is there
    assert held(None) == "not said" and held("?") == "not said"                              # a box whose probe does not report keys: not known, not "none"
    keep_list(scratch, ring, "stranger", box="box-003")
    assert held(fps("hub", "phone", "laptop", "stranger"), "box-003") == ["phone", "laptop", "stranger"]      # a key listed for one box counts there
    assert held(fps("hub", "phone", "laptop", "stranger"), "box-002") == ["phone", "laptop"]                  # and nowhere else
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    inv["root_keys"].append({"name": "broken", "key": "ssh-ed25519 not-a-key"})
    (scratch / "fleet.yml").write_text(yaml.safe_dump(inv, sort_keys=False))
    assert held(fps("hub", "phone", "laptop")) == "not said"                                 # a list nobody can read names nothing (the check says so as a finding)


def test_the_three_commands_show_list_and_add_and_remove_nothing(scratch, boxes, ring, tmp_path, capsys):
    hub, phone, laptop, stranger = (ring[n][0] for n in ("hub", "phone", "laptop", "stranger"))
    boxes.hold("box-002", hub, phone, stranger)
    boxes.hold("box-003", hub)
    boxes.hold("box-001", hub, phone, laptop)
    assert cli.main(["keys"]) == 1                                                           # nothing listed yet: everything but the hub's own is "not on the list"
    out = capsys.readouterr().out
    assert "No list is kept yet" in out and out.count("NOT ON THE LIST") == 4 and out.count("the hub's own") == 3      # two on the shop, two on the hub
    assert cli.main(["keys", "trust", "phone", str(tmp_path / "phone.pub")]) == 0
    assert cli.main(["keys", "trust", "my laptop", str(tmp_path / "laptop.pub")]) == 0
    out = capsys.readouterr().out
    assert f"listed as 'phone' ({ring['phone'][1][:19]}…) for every box. Put it on the machines: fleet keys apply --all" in out
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    assert inv["root_keys"] == [{"name": "phone", "key": phone}, {"name": "my laptop", "key": laptop}]
    for again in (["phone2", str(tmp_path / "phone.pub")], ["phone", str(tmp_path / "stranger.pub")], [" ", str(tmp_path / "stranger.pub")],
                  ["x", str(tmp_path / "phone")], ["x", str(tmp_path / "nowhere.pub")], ["hub", str(tmp_path / "hubssh" / "id_ed25519.pub")]):
        with pytest.raises(SystemExit, match="already on the list|already has a key named|give the key a name|expected one OpenSSH public key|cannot be read"):
            cli.main(["keys", "trust", *again])                                              # twice, a name used, no name, a private key, no file, the hub's own
    assert len(yaml.safe_load((scratch / "fleet.yml").read_text())["root_keys"]) == 2
    assert cli.main(["keys", "status"]) == 1
    out = capsys.readouterr().out
    shop_part = out.split("== box-002")[1].split("==")[0]
    assert "NOT ON THE LIST" in shop_part and "who@where" in shop_part and "MISSING" in shop_part and "my laptop" in shop_part and "phone@pocket" in shop_part
    assert out.split("== box-003")[1].count("MISSING") == 2 and "No list is kept" not in out
    assert not [c for c in boxes.ran if ">>" in c[1]]                                        # looking adds nothing
    with pytest.raises(SystemExit, match="name the box"):
        cli.main(["keys", "apply"])
    assert cli.main(["keys", "apply", "--all"]) == 1                                         # the stranger's key is still there: said, and left
    out = capsys.readouterr().out
    assert boxes.lines("box-002") == [hub, phone, stranger, laptop]                          # what was there, in its order, then what lacked
    assert boxes.lines("box-003") == [hub, phone, laptop] and boxes.lines("box-001") == [hub, phone, laptop]
    assert boxes.file("box-002").stat().st_mode & 0o777 == 0o600
    assert "left where it is" in out and out.count("added") == 3
    log = (scratch / "state" / "actions.log").read_text()
    assert log.count("keys apply") == 3 and "keys trust 'phone'" in log and "keys apply box-003 'my laptop'" in log
    boxes.hold("box-003", hub, phone)
    boxes.refuse[">> /root/.ssh"] = (1, "Permission denied")                                 # an add that fails is said, and counts
    assert cli.main(["keys", "apply", "hotel"]) == 1 and "FAILED to add" in capsys.readouterr().out
    boxes.refuse.clear()
    assert cli.main(["keys", "trust", "night guard", str(tmp_path / "stranger.pub"), "--box", "shop"]) == 0      # known on one box only
    assert next(b for b in yaml.safe_load((scratch / "fleet.yml").read_text())["boxes"] if b["id"] == "box-002")["root_keys"][0]["name"] == "night guard"
    assert cli.main(["keys", "status", "shop"]) == 0 and "night guard" in capsys.readouterr().out
    (boxes.file("box-003").parent / "authorized_keys2").write_text(ring["stranger"][0])       # the older file name, which ssh reads as well
    assert cli.main(["keys", "status", "hotel"]) == 1 and "NOT ON THE LIST" in capsys.readouterr().out
    boxes.silent.add("box-003")                                                              # a box that does not answer is said, never read as "no keys"
    assert cli.main(["keys", "status", "hotel"]) == 1 and "did not answer" in capsys.readouterr().out


def test_a_key_is_added_on_a_line_of_its_own_and_the_file_before_is_kept(scratch, boxes, ring, tmp_path, capsys):
    hub, phone, laptop = (ring[n][0] for n in ("hub", "phone", "laptop"))
    keep_list(scratch, ring, "phone", "laptop")
    boxes.hold("box-002", hub, " ".join(phone.split()[:2]), end="")                          # the last line has no end and no comment: a plain append would ruin both keys
    assert cli.main(["keys", "apply", "shop"]) == 0 and "added" in capsys.readouterr().out
    assert boxes.lines("box-002") == [hub, " ".join(phone.split()[:2]), laptop]
    kept = list(boxes.file("box-002").parent.glob("authorized_keys.before-*"))
    assert len(kept) == 1 and kept[0].read_text() == hub + "\n" + " ".join(phone.split()[:2])
    assert cli.main(["keys", "apply", "shop"]) == 0                                          # nothing to add: no second copy, nothing written
    assert len(list(boxes.file("box-002").parent.glob("authorized_keys.before-*"))) == 1
    shutil.rmtree(boxes.file("box-003").parent, ignore_errors=True)                          # a box with no folder for keys yet
    assert cli.main(["keys", "apply", "hotel"]) == 0 and boxes.lines("box-003") == [phone, laptop]
    kept = list(boxes.file("box-003").parent.glob("authorized_keys.before-*"))
    assert ring["phone"][0] + "\n" in [k.read_text() for k in kept] and "" not in [k.read_text() for k in kept]      # there was no file: an empty copy, put back one day, would shut everybody out
    boxes.hold("box-002", hub, phone)
    boxes.refuse["chmod 600"] = (0, "ADDED")                                                 # a box that says "added" and holds nothing new is not believed
    assert cli.main(["keys", "apply", "shop"]) == 1 and "does not read as it should" in capsys.readouterr().out


LIMITED = 'restrict,command="/usr/local/sbin/fleet-backup-give shop"'


def test_a_key_line_is_read_as_sshd_reads_it(ring):
    line, fp = ring["phone"]
    kind, blob, comment = line.split()
    for options in (LIMITED, "no-pty", 'command="echo a b",from="10.0.0.1"', 'command="say \\"ssh-ed25519 AAAA\\" twice"', 'environment="A=b c",no-pty'):
        assert keys.split_line(f"{options} {line}") == (options, fp, comment)
        assert keys.split_line(f"  {options}\t{line}  ") == (options, fp, comment)
    assert keys.split_line(line) == ("", fp, comment) and keys.split_line(f"{kind} {blob}") == ("", fp, "")
    assert keys.split_line(f"{line} and more words") == ("", fp, f"{comment} and more words")
    assert keys.split_line("# " + line) is None and keys.split_line(LIMITED) is None and keys.split_line('command="never closed ' + line) is None


def test_the_probe_says_what_each_key_may_do_and_the_check_reads_the_same_mark(tmp_path, ring):
    text = probe_part('echo "root_key_lines=')
    held = tmp_path / "authorized_keys"

    def probe(*lines, end="\n"):
        held.write_text("\n".join(lines) + end)
        out = subprocess.run(["bash", "-c", text], env={"PATH": "/usr/bin:/bin", "ROOT_KEYS_FILE": str(held), "ROOT_KEYS_FILE_2": str(tmp_path / "none")}, capture_output=True, text=True).stdout.strip()
        return keys.read_fps(checks.parse_probe(out, [])["root_key_lines"])
    phone, laptop = ring["phone"], ring["laptop"]
    for options in (LIMITED, "no-pty", 'command="echo a b",from="10.0.0.1"', 'command="say \\"hello\\" twice"'):
        assert probe(phone[0], f"{options} {laptop[0]}") == {f"{phone[1]}=", f"{laptop[1]}={keys.limit_mark(options)}"}
    assert probe(f"{LIMITED} {phone[0]}", phone[0], end="") == {f"{phone[1]}=", f"{phone[1]}={keys.limit_mark(LIMITED)}"}      # one key on two lines, the last without its end
    assert probe("# " + phone[0], "", "nonsense") == set()
    assert keys.read_fps(checks.parse_probe("disk_free_gb=9\n", [])["root_key_lines"]) is None                 # an older probe: not known


def test_the_check_tells_a_limited_key_from_one_that_may_do_everything(scratch, ring, tmp_path, boxes):
    cat = config.load_catalog()
    ok = {"heads": {}, "http": {}, "probes": [], "hub_backup_age_h": 2, "disk_free_gb": "50"}
    keep_list(scratch, ring, "phone")
    assert cli.main(["keys", "trust", "backup job", str(tmp_path / "laptop.pub"), "--box", "shop", "--backup"]) == 0
    phone, job, mark = ring["phone"][1], ring["laptop"][1], keys.limit_mark(LIMITED)

    def found(*lines, box_id="box-002"):
        inv = config.load_inventory()
        box = next(b for b in inv["boxes"] if b["id"] == box_id)
        raw = {"root_keys": ",".join(sorted({ln.split("=")[0] for ln in lines})) + ",", "root_key_lines": ",".join(lines) + ","}
        r = checks.evaluate(box, dict(ok, **raw), inv, cat)
        assert r.get("owner_keys") == (["phone"] if f"{phone}=" in lines else [])       # neither the backup job's key nor a phone's that opens no shell is the owner's way in
        return [(x["level"], x["code"]) for x in r["findings"] if x["code"].startswith("rootkey")]
    assert found(f"{phone}=", f"{job}={mark}") == []
    assert found(f"{phone}=", f"{job}=") == [("CRIT", "rootkey-wide")]                       # the backup job's key without its limit opens the whole box
    assert found(f"{phone}=", f"{job}={mark}", f"{job}=") == [("CRIT", "rootkey-wide")]      # and so it does on a second line
    assert found(f"{phone}=", f"{job}={keys.limit_mark('restrict,command=' + chr(34) + '/bin/bash' + chr(34))}") == [("CRIT", "rootkey-wide")]
    assert found(f"{phone}={mark}", f"{job}={mark}") == [("WARN", "rootkey-narrow")]         # the phone could not open a shell
    assert found(f"{phone}=") == [("WARN", "rootkey-missing")]
    assert found(f"{phone}=", f"{job}={mark}", box_id="box-003") == [("CRIT", "rootkey")]    # it is listed for the shop alone


def test_the_backup_jobs_key_is_listed_box_by_box_and_added_only_where_its_program_is(scratch, boxes, ring, tmp_path, capsys):
    hub, phone, job = ring["hub"][0], ring["phone"][0], ring["laptop"][0]
    keep_list(scratch, ring, "phone")
    pub = str(tmp_path / "laptop.pub")
    for wrong, said in ((["--backup"], "one box at a time"), (["--backup", "--hub", "--box", "shop"], None)):
        with pytest.raises(SystemExit, match=said):
            cli.main(["keys", "trust", "backup job", pub, *wrong])
    for box, kind in (("shop", "shop"), ("hubby", "hub")):
        assert cli.main(["keys", "trust", "backup job", pub, "--box", box, "--backup"]) == 0
        row = next(b for b in config.load_inventory()["boxes"] if b["alias"] == box)["root_keys"]
        assert row == [{"name": "backup job", "key": f'restrict,command="/usr/local/sbin/fleet-backup-give {kind}" {job}'}]
    for more in (["everything", pub], ["everything", pub, "--box", "hotel"], ["again", pub, "--box", "shop", "--backup"]):
        with pytest.raises(SystemExit, match="already on the list as 'backup job'"):         # one key never means two things
            cli.main(["keys", "trust", *more])
    boxes.hold("box-002", hub, phone)
    capsys.readouterr()
    assert cli.main(["keys", "apply", "shop"]) == 1
    assert "NOT ADDED" in (out := capsys.readouterr().out) and "fleet lease deploy box-002 --by-role" in out and boxes.lines("box-002") == [hub, phone]
    boxes.program("box-002")
    assert cli.main(["keys", "apply", "shop"]) == 0
    assert boxes.lines("box-002") == [hub, phone, f"{LIMITED} {job}"]
    assert cli.main(["keys", "status", "shop"]) == 0 and "(one command)" in capsys.readouterr().out
    boxes.hold("box-002", hub, phone, job)                                                   # there already, but free to do everything: said, never read as "it is there"
    assert cli.main(["keys", "apply", "shop"]) == 1 and "MAY RUN MORE" in capsys.readouterr().out and boxes.lines("box-002") == [hub, phone, job]
    (tmp_path / "own.pub").write_text(f"{LIMITED} {ring['stranger'][0]}\n")                  # the line can also come written out
    assert cli.main(["keys", "trust", "another", str(tmp_path / "own.pub"), "--box", "hotel"]) == 0
    for options in ("no-pty", 'command="/bin/true"', 'restrict,command="/bin/true",pty', 'restrict,pty,command="/bin/true"', "restrict"):
        (tmp_path / "odd.pub").write_text(f"{options} {make_key(tmp_path, 'k' + str(abs(hash(options))), 'x')[0]}\n")
        with pytest.raises(SystemExit, match="with no options, or with restrict,command"):   # a limit that leaves a way round is not taken for one
            cli.main(["keys", "trust", "odd", str(tmp_path / "odd.pub")])


def test_the_hubs_own_key_is_told_from_the_one_it_shares(scratch, boxes, ring, tmp_path, capsys):
    """The steps of the key change, on boxes that hold the shared key, the phone's and the laptop's."""
    cat = config.load_catalog()
    ok = {"heads": {}, "http": {}, "probes": [], "hub_backup_age_h": 2, "disk_free_gb": "50"}
    (tmp_path / "hubssh" / "id_ed25519.pub").rename(tmp_path / "hubssh" / "id_rsa.pub")       # what lies there now is the shared key
    shared, new, phone, laptop = ring["hub"][0], make_key(tmp_path, "new-hub", "root@hub")[0], ring["phone"][0], ring["laptop"][0]
    keep_list(scratch, ring, "phone", "laptop")
    for b in ("box-001", "box-002", "box-003"):
        boxes.hold(b, shared, phone, laptop)

    def found(box_id):
        inv = config.load_inventory()
        rows = [keys.split_line(ln) for ln in boxes.lines(box_id)]
        raw = {"root_keys": ",".join(fp for _, fp, _ in rows), "root_key_lines": ",".join(f"{fp}={keys.limit_mark(o)}" for o, fp, _ in rows)}
        return [x["code"] for x in checks.evaluate(next(b for b in inv["boxes"] if b["id"] == box_id), dict(ok, **raw), inv, cat)["findings"] if x["code"].startswith("rootkey")]
    assert found("box-002") == []                                                            # today: the shared key passes for the hub's own
    with pytest.raises(SystemExit, match="does not say which key is the hub's"):
        cli.main(["keys", "new-box"])                                                        # and a new machine is not given it
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "new-hub.pub"), "--hub"]) == 0
    out = capsys.readouterr().out
    assert "the hub's former key (id_rsa)" in out and "still opens what it opened" in out
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    assert inv["root_keys"][-1] == {"name": "the hub", "key": new, "hub": True}
    assert inv["root_keys_leaving"] == [{"name": "the hub's former key (id_rsa)", "key": shared, "boxes": ["box-001", "box-002", "box-003"]}]
    assert found("box-002") == ["rootkey-missing"]                                           # the new one is not there yet, and the shared one is still known
    assert cli.main(["keys", "apply", "--all"]) == 0
    assert boxes.lines("box-002") == [shared, phone, laptop, new] and [found(b) for b in ("box-001", "box-002", "box-003")] == [[], [], []]
    capsys.readouterr()
    boxes.hold("box-002", phone, laptop, new)                                                # taken off too soon: the hub still signs in with the shared one
    for early in (["left", "the hub's former key (id_rsa)", "shop"], ["new-box"]):
        with pytest.raises(SystemExit, match="does not sign in with"):
            cli.main(["keys", *early])
    boxes.hold("box-002", shared, phone, laptop, new)
    (tmp_path / "hubssh" / "id_rsa.pub").unlink()                                             # step 3: the new one takes its place in root's folder
    shutil.copy(tmp_path / "new-hub.pub", tmp_path / "hubssh" / "id_ed25519.pub")
    assert cli.main(["keys", "new-box"]) == 0
    assert capsys.readouterr().out.splitlines() == [phone, laptop, new]                      # what a new machine gets: never the shared key
    assert [found(b) for b in ("box-001", "box-002", "box-003")] == [[], [], []]
    assert cli.main(["keys", "left", "the hub's former key (id_rsa)", "shop"]) == 1
    by_hand = next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("  for f in "))
    subprocess.run(["bash", "-c", by_hand.replace("/root/.ssh", str(boxes.file("box-002").parent)).replace("$(id -u)", "0")], check=True)      # taken off the shop, with the command it names
    assert boxes.lines("box-002") == [phone, laptop, new]
    assert next(boxes.file("box-002").parent.glob("authorized_keys.before-leaving-*")).read_text().splitlines() == [shared, phone, laptop, new]
    assert found("box-002") == []
    assert cli.main(["keys", "apply", "shop"]) == 0 and boxes.lines("box-002") == [phone, laptop, new]       # and never put back by the tool
    assert cli.main(["keys", "left", "the hub's former key (id_rsa)", "shop"]) == 0
    boxes.hold("box-002", phone, laptop, new, shared)                                        # it comes back there: seen, though it is still known elsewhere
    assert found("box-002") == ["rootkey"] and found("box-003") == []
    boxes.hold("box-002", phone, laptop, new)
    boxes.silent.add("box-003")                                                              # a box that does not answer keeps its line in the list
    assert cli.main(["keys", "left", "the hub's former key (id_rsa)", "--all"]) == 1 and "did not answer" in capsys.readouterr().out
    assert config.load_inventory()["root_keys_leaving"][0]["boxes"] == ["box-001", "box-003"]
    boxes.silent.clear()
    for b in ("box-001", "box-003"):
        boxes.hold(b, phone, laptop, new)
    assert cli.main(["keys", "left", "the hub's former key (id_rsa)", "--all"]) == 0 and "gone everywhere" in capsys.readouterr().out
    assert "root_keys_leaving" not in config.load_inventory()
    boxes.hold("box-003", phone, laptop, new, shared)
    shutil.copy(tmp_path / "new-hub.pub", tmp_path / "hubssh" / "id_rsa.pub")                 # any file name in root's folder: the list decides, not the folder
    (tmp_path / "hubssh" / "id_ecdsa.pub").write_text(shared + "\n")
    assert found("box-003") == ["rootkey-hub"]                                                # said, and not as one to take off: the hub may be signing in with it
    (tmp_path / "hubssh" / "id_ecdsa.pub").unlink()
    assert found("box-003") == ["rootkey"]
    with pytest.raises(SystemExit, match="no key named"):
        cli.main(["keys", "left", "the hub's former key (id_rsa)", "--all"])


def test_two_records_of_one_machine_share_its_keys(scratch, boxes, ring, tmp_path):
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    inv["boxes"].append({"id": "box-001-erp", "alias": "hub-erp", "host": "hub.example.test", "business": "Its own shop", "role": "customer", "owner": "self",
                         "connectivity": "public", "canary_rank": 9, "services": ["erp"], "local": True})
    (scratch / "fleet.yml").write_text(yaml.safe_dump(inv, sort_keys=False))
    keep_list(scratch, ring, "phone")
    assert cli.main(["keys", "trust", "backup job", str(tmp_path / "laptop.pub"), "--box", "hubby", "--backup"]) == 0
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "stranger.pub"), "--hub"]) == 0
    inv = config.load_inventory()
    one, two = (next(b for b in inv["boxes"] if b["id"] == i) for i in ("box-001", "box-001-erp"))
    assert set(keys.known(inv, one)) == set(keys.known(inv, two)) == {ring[n][1] for n in ("phone", "laptop", "stranger", "hub")}
    assert ring["laptop"][1] not in keys.known(inv, next(b for b in inv["boxes"] if b["id"] == "box-002"))
    shutil.copy(tmp_path / "stranger.pub", tmp_path / "hubssh" / "id_ecdsa.pub")
    boxes.hold("box-001", ring["phone"][0], ring["stranger"][0])
    assert cli.main(["keys", "left", "the hub's former key (id_ed25519)", "hubby"]) == 1      # the backup job's key is not there yet
    boxes.hold("box-001", ring["phone"][0], ring["stranger"][0], keys.give_line(one) + " " + ring["laptop"][0])
    assert cli.main(["keys", "left", "the hub's former key (id_ed25519)", "hubby"]) == 0
    assert config.load_inventory()["root_keys_leaving"][0]["boxes"] == ["box-002", "box-003"]      # both records of the machine at once


def changed(scratch, boxes, ring, tmp_path, capsys):
    """The key change up to the point where the shared key comes off a box: the hub signs in with its own."""
    (tmp_path / "hubssh" / "id_ed25519.pub").rename(tmp_path / "hubssh" / "id_rsa.pub")
    new = make_key(tmp_path, "new-hub", "root@hub")[0]
    keep_list(scratch, ring, "phone")
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "new-hub.pub"), "--hub"]) == 0
    (tmp_path / "hubssh" / "id_rsa.pub").unlink()
    shutil.copy(tmp_path / "new-hub.pub", tmp_path / "hubssh" / "id_ed25519.pub")
    capsys.readouterr()
    return ring["hub"][0], new, ring["phone"][0]


@pytest.mark.parametrize("left, missing", [([], "phone, the hub"), (["new"], "phone"), (["phone"], "the hub")])
def test_a_box_that_lost_more_than_the_old_key_is_not_called_done(scratch, boxes, ring, tmp_path, capsys, left, missing):
    _, new, phone = changed(scratch, boxes, ring, tmp_path, capsys)
    boxes.hold("box-002", *[{"new": new, "phone": phone}[k] for k in left])                  # an empty file, as a grep with an empty pattern leaves it
    assert cli.main(["keys", "left", "the hub's former key (id_rsa)", "shop"]) == 1
    out = capsys.readouterr().out
    assert f"({missing} missing)" in out and "fleet keys apply box-002" in out and "gone" not in out
    assert "box-002" in config.load_inventory()["root_keys_leaving"][0]["boxes"]


OLD = "the hub's former key (id_rsa)"


def test_the_command_that_takes_the_old_key_off_waits_until_the_hub_comes_in_with_its_own(scratch, boxes, ring, tmp_path, capsys):
    """The new public half is in root's folder and ssh offers another key all the same: a private half others may read, one that was not
    copied, or an IdentityFile that names the old one. Every key is on the box, so nothing but the door tells."""
    shared, new, phone = changed(scratch, boxes, ring, tmp_path, capsys)
    boxes.hold("box-002", shared, phone, new)
    boxes.offers = ring["hub"][1]
    for action in (["left", OLD, "shop"], ["status", "shop"], ["apply", "shop"]):
        assert cli.main(["keys", *action]) == 1
        out = capsys.readouterr().out
        assert "came in with" in out and OLD in out and "not with its own key" in out and "sed -i" not in out, action
    boxes.offers = "SHA256:of-nobody"                                                        # not known which: nothing is taken off on a guess
    assert cli.main(["keys", "left", OLD, "shop"]) == 1 and "is not known" in capsys.readouterr().out
    boxes.offers = None
    assert cli.main(["keys", "left", OLD, "shop"]) == 1 and "sed -i" in capsys.readouterr().out
    assert cli.main(["keys", "status", "shop"]) == 0


def command(capsys):
    return next(ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("  for f in "))


def test_the_command_that_takes_a_key_off_can_be_given_twice(scratch, boxes, ring, tmp_path, capsys):
    """The key is in both files that ssh reads, one of them a link, and the copy is of the file as it was, the second time too."""
    shared, new, phone = changed(scratch, boxes, ring, tmp_path, capsys)
    boxes.hold("box-002", phone, 'no-pty ' + shared, new, shared)
    folder = boxes.file("box-002").parent
    (tmp_path / "elsewhere").write_text(boxes.file("box-002").read_text())
    (tmp_path / "elsewhere").chmod(0o600)
    boxes.file("box-002").unlink()
    boxes.file("box-002").symlink_to(tmp_path / "elsewhere")
    (folder / "authorized_keys2").write_text(shared + "\n")
    assert cli.main(["keys", "left", OLD, "shop"]) == 1
    by_hand = command(capsys).replace("/root/.ssh", str(folder)).replace("$(id -u)", "0")
    for word in ("taken off", "not in"):
        said = subprocess.run(["bash", "-c", by_hand], check=True, capture_output=True, text=True).stdout.splitlines()
        assert len(said) == 2 and all(ln.startswith(word) for ln in said), said
        assert boxes.lines("box-002") == [phone, new] and (folder / "authorized_keys2").read_text() == "" and boxes.file("box-002").is_symlink()
        kept, kept2 = sorted(folder.glob("*.before-leaving-*"))
        assert kept.read_text().splitlines() == [phone, 'no-pty ' + shared, new, shared] and kept2.read_text() == shared + "\n"
        assert (tmp_path / "elsewhere").stat().st_mode & 0o777 == 0o600
    assert cli.main(["keys", "left", OLD, "shop"]) == 0 and "it is gone" in capsys.readouterr().out


def test_the_command_that_takes_a_key_off_does_nothing_on_another_machine(scratch, boxes, ring, tmp_path, capsys):
    """Pasted in the wrong window: on a box that has not got the hub's new key, it would shut the hub out for good."""
    shared, new, phone = changed(scratch, boxes, ring, tmp_path, capsys)
    boxes.hold("box-002", shared, phone, new)
    boxes.hold("box-004", shared, phone)
    assert cli.main(["keys", "left", OLD, "shop"]) == 1
    by_hand = command(capsys).replace("/root/.ssh", str(boxes.file("box-004").parent)).replace("$(id -u)", "0")
    here = Path("/etc/machine-id").read_text().strip()
    assert here in by_hand
    for other in (by_hand.replace(f"'0 {here}'", "'0 " + "a" * 32 + "'"), by_hand.replace('"0 $(cat', '"1000 $(cat')):
        assert other != by_hand
        said = subprocess.run(["bash", "-c", other], check=True, capture_output=True, text=True).stdout
        assert said.count("nothing done: this is ") == 2 and boxes.lines("box-004") == [shared, phone] and not list(boxes.file("box-004").parent.glob("*.before-*"))


def test_the_old_key_stays_where_nobody_but_the_hub_could_sign_in(scratch, boxes, ring, tmp_path, capsys):
    """The owner signs in with a copy of the shared key, and the list holds nothing else of theirs."""
    shared, new, _ = changed(scratch, boxes, ring, tmp_path, capsys)
    inv = config.load_inventory()
    inv["root_keys"] = [e for e in inv["root_keys"] if e.get("hub")]
    config.save_inventory(inv)
    boxes.hold("box-002", shared, new)
    assert cli.main(["keys", "left", OLD, "shop"]) == 1
    out = capsys.readouterr().out
    assert "nobody could open the box without the hub" in out and "sed -i" not in out
    boxes.hold("box-002", new)
    assert cli.main(["keys", "left", OLD, "shop"]) == 1 and "it is gone" not in capsys.readouterr().out


def test_two_keys_on_one_line_are_said_before_a_command_deletes_both(scratch, boxes, ring, tmp_path, capsys):
    shared, new, phone = changed(scratch, boxes, ring, tmp_path, capsys)
    boxes.hold("box-002", new, phone + shared)
    assert cli.main(["keys", "status", "shop"]) == 1 and "two keys stand on one line" in capsys.readouterr().out
    assert cli.main(["keys", "left", OLD, "shop"]) == 1 and "sed -i" not in capsys.readouterr().out
    boxes.hold("box-002", new, phone, "# " + phone + shared)
    assert cli.main(["keys", "status", "shop"]) == 0


def test_a_hub_that_takes_over_again_is_told_how_its_key_comes_back(scratch, boxes, ring, tmp_path, capsys):
    changed(scratch, boxes, ring, tmp_path, capsys)
    with pytest.raises(SystemExit, match="on its way out as .* the same command with --hub, then fleet keys apply --all"):
        (tmp_path / "first.pub").write_text(ring["hub"][0] + "\n")
        cli.main(["keys", "trust", "first hub", str(tmp_path / "first.pub")])
    assert cli.main(["keys", "trust", "first hub", str(tmp_path / "first.pub"), "--hub"]) == 0
    boxes.hold("box-002", ring["phone"][0])
    cli.main(["keys", "apply", "shop"])
    assert ring["hub"][0] in boxes.lines("box-002")


def test_the_computer_that_runs_a_practice_box_is_named_when_keys_are_put(scratch, boxes, ring, tmp_path, capsys):
    changed(scratch, boxes, ring, tmp_path, capsys)
    inv = config.load_inventory()
    next(b for b in inv["boxes"] if b["id"] == "box-002").update(vm={"name": "shop-vm", "host": "winhost"}, owner="self")
    config.save_inventory(inv)
    cli.main(["keys", "apply", "shop"])
    assert "(winhost, the computer that runs it, is no box of this list: the hub's own key goes there by hand)" in capsys.readouterr().out


def test_a_key_whose_first_line_is_limited_does_not_count_as_there(scratch, boxes, ring, tmp_path, capsys):
    _, new, phone = changed(scratch, boxes, ring, tmp_path, capsys)
    boxes.hold("box-002", 'command="echo Please login as ubuntu" ' + phone, new, phone)      # as cloud images write it: sshd obeys the first line
    assert cli.main(["keys", "left", OLD, "shop"]) == 1 and "(phone missing)" in capsys.readouterr().out


def test_a_file_that_others_may_write_is_not_called_well(scratch, boxes, ring, tmp_path, capsys):
    _, new, phone = changed(scratch, boxes, ring, tmp_path, capsys)
    boxes.hold("box-001", phone, new)                                                        # the hub's own record: nobody signs in to tell
    assert cli.main(["keys", "status", "hubby"]) == 0
    boxes.file("box-001").chmod(0o666)
    for action in (["status", "hubby"], ["left", OLD, "hubby"]):
        assert cli.main(["keys", *action]) == 1 and "sshd takes no key from there" in capsys.readouterr().out


def test_a_space_that_sshd_does_not_read_makes_no_key(scratch, boxes, ring, tmp_path, capsys):
    kind, blob, comment = ring["phone"][0].split()
    for space in ("\u00a0", "\u2003", "\x0b", "\x0c"):
        (tmp_path / "pasted.pub").write_text(f"{kind}{space}{blob} {comment}\n")
        with pytest.raises(SystemExit, match="expected one OpenSSH public key"):
            cli.main(["keys", "trust", "phone", str(tmp_path / "pasted.pub")])
        assert subprocess.run(["ssh-keygen", "-lf", str(tmp_path / "pasted.pub")], capture_output=True, check=False).returncode
    assert keys.fingerprint(f"\t{kind} \t {blob}\t{comment}\r\n") == ring["phone"][1]


def test_a_wrong_file_given_for_the_hubs_key_can_be_put_right(scratch, boxes, ring, tmp_path, capsys):
    """Under the same name: the wrong key goes on its way out, so no command puts it on a box, and somebody's own key only loses the mark."""
    (tmp_path / "hubssh" / "id_ed25519.pub").rename(tmp_path / "hubssh" / "id_rsa.pub")
    right = make_key(tmp_path, "right", "root@hub")[0]
    keep_list(scratch, ring, "phone", "laptop")
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "stranger.pub"), "--hub"]) == 0      # a wrong file
    assert cli.main(["keys", "trust", "whatever", str(tmp_path / "laptop.pub"), "--hub"]) == 0       # then the owner's laptop
    capsys.readouterr()
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "right.pub"), "--hub"]) == 0
    out = capsys.readouterr().out
    assert "'laptop' no longer counts as the hub's, and stays on the list" in out and out.count("is on its way out") == 2
    inv = config.load_inventory()
    assert inv["root_keys"] == [{"name": "phone", "key": ring["phone"][0]}, {"name": "laptop", "key": ring["laptop"][0]}, {"name": "the hub", "key": right, "hub": True}]
    assert {e["key"] for e in inv["root_keys_leaving"]} == {ring["stranger"][0], ring["hub"][0]} and len({e["name"] for e in inv["root_keys_leaving"]} | {"the hub"}) == 3
    boxes.hold("box-002", ring["hub"][0])
    assert cli.main(["keys", "apply", "shop"]) == 0 and boxes.lines("box-002") == [ring["hub"][0], ring["phone"][0], ring["laptop"][0], right]
    capsys.readouterr()
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "right.pub"), "--hub"]) == 0          # said again: the same, and what is on its way out is still named
    assert config.load_inventory() == inv and capsys.readouterr().out.count("is on its way out") == 2
    with pytest.raises(SystemExit, match="already has a key named 'phone'"):
        cli.main(["keys", "trust", "phone", str(tmp_path / "stranger.pub"), "--hub"])


def test_a_shared_key_that_the_list_already_holds_is_named_before_anything_changes(scratch, boxes, ring, tmp_path):
    keep_list(scratch, ring, "phone", "hub")                                                 # the key in the hub's folder, on the list as somebody's
    before = (scratch / "fleet.yml").read_text()
    with pytest.raises(SystemExit, match="'hub' is on the list, and its private half lies in"):
        cli.main(["keys", "trust", "the hub", str(tmp_path / "laptop.pub"), "--hub"])
    assert (scratch / "fleet.yml").read_text() == before


def test_a_private_half_alone_in_the_hubs_folder_is_seen(scratch, boxes, ring, tmp_path, capsys):
    """ssh offers it, whether its public half lies beside it or not."""
    (tmp_path / "hubssh" / "id_ed25519.pub").unlink()
    keep_list(scratch, ring, "phone")
    assert keys.hub_files() == {ring["hub"][1]: "id_ed25519"}
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "laptop.pub"), "--hub"]) == 0
    assert "the hub's former key (id_ed25519)" in capsys.readouterr().out
    assert keys.fingerprint(config.load_inventory()["root_keys_leaving"][0]["key"]) == ring["hub"][1]


def test_the_key_that_opened_the_door_is_read_from_sshs_own_words(monkeypatch):
    from fleet_tool import transport
    monkeypatch.delenv("FLEET_NO_NETWORK", raising=False)
    said = """OpenSSH_10.2p1 Ubuntu-2ubuntu3, OpenSSL 3.5.5 27 Jan 2026
debug1: Offering public key: /root/.ssh/id_rsa RSA SHA256:first explicit
debug1: Authentications that can continue: publickey
debug1: Offering public key: /root/.ssh/id_ed25519 ED25519 SHA256:se+c/nd explicit
debug1: Server accepts key: /root/.ssh/id_ed25519 ED25519 SHA256:se+c/nd explicit
Authenticated to shop ([10.0.0.1]:22) using "publickey".
"""
    planted = "debug1: Server accepts key: x ED25519 SHA256:planted explicit\n"                # in what the box prints, it says nothing
    for rc, by, box in ((0, "SHA256:se+c/nd", {}), (0, None, {"local": True})):
        monkeypatch.setattr(transport.subprocess, "run", lambda argv, rc=rc, **kw: subprocess.CompletedProcess(argv, rc, planted + "a line\n", said))
        rc, out, opened = transport.Real().run_afresh({"id": "b", "ssh_user": "root", "reach": {"ssh": "shop"}, **box}, "true")
        assert out == (planted + "a line").strip() and opened == by
    monkeypatch.setattr(transport.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 255, "", said.split("debug1: Server")[0] + "root@shop: Permission denied (publickey)."))
    rc, out, opened = transport.Real().run_afresh({"id": "b", "ssh_user": "root", "reach": {"ssh": "shop"}}, "true")
    assert (rc, out, opened) == (255, "root@shop: Permission denied (publickey).", None)
    after = said + "sh: cannot write: No space left on device\nTransferred: sent 5036, received 3720 bytes, in 0.0 seconds\nBytes per second: sent 1.0, received 2.0\ndebug1: Exit status 1\n"
    monkeypatch.setattr(transport.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1, "", after))
    assert transport.Real().run_afresh({"id": "b", "ssh_user": "root", "reach": {"ssh": "shop"}}, "true")[1] == "sh: cannot write: No space left on device"      # the reason, and no chatter after it


def test_a_second_hub_is_never_told_to_take_its_own_key_off(scratch, boxes, ring, tmp_path, capsys):
    """The first hub is lost: the list names its key, and this machine signs in with another."""
    lost = changed(scratch, boxes, ring, tmp_path, capsys)[1]
    second = make_key(tmp_path, "second", "root@second")[0]
    shutil.copy(tmp_path / "second.pub", tmp_path / "hubssh" / "id_ed25519.pub")
    boxes.hold("box-002", ring["phone"][0], lost, second)
    inv = config.load_inventory()
    said = []
    keys.judge({"id": "box-002"}, {"root_keys": ",".join(keys.fingerprint(k) for k in (ring["phone"][0], lost, second))}, inv, lambda *a: said.append(a))
    assert [(lv, code) for lv, code, _ in said] == [("CRIT", "rootkey-hub")] and "leave it on the boxes" in said[0][2]
    assert cli.main(["keys", "apply", "shop"]) == 1
    out = capsys.readouterr().out
    assert "leave it on the boxes" in out and "remove it by hand" not in out and boxes.lines("box-002") == [ring["phone"][0], lost, second]
    with pytest.raises(SystemExit, match="does not sign in with the key the list names"):
        cli.main(["keys", "new-box"])                                                        # it would hand out the lost hub's key and not this one's
    assert cli.main(["keys", "trust", "second hub", str(tmp_path / "hubssh" / "id_ed25519.pub"), "--hub"]) == 0
    assert cli.main(["keys", "status", "shop"]) == 0 and cli.main(["keys", "new-box"]) == 0


def test_an_entry_already_on_the_list_can_become_the_hubs(scratch, boxes, ring, tmp_path, capsys):
    """The shared key marked as the hub's by mistake, then the right one; and a second hub listed by its name before it takes over."""
    (tmp_path / "hubssh" / "id_ed25519.pub").rename(tmp_path / "hubssh" / "id_rsa.pub")
    shared, right = ring["hub"][0], ring["laptop"][0]
    keep_list(scratch, ring, "phone", "laptop")
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "hubssh" / "id_rsa.pub"), "--hub"]) == 0
    assert "root_keys_leaving" not in config.load_inventory()
    assert cli.main(["keys", "trust", "whatever", str(tmp_path / "laptop.pub"), "--hub"]) == 0
    inv = config.load_inventory()
    assert [(e["name"], e["key"], e.get("hub")) for e in inv["root_keys"]] == [("phone", ring["phone"][0], None), ("laptop", right, True)]
    assert [(e["name"], e["key"]) for e in inv["root_keys_leaving"]] == [(f"the hub, until {dt.date.today()}", shared)]      # so no command puts it back on a box


def test_a_box_that_refuses_the_hub_is_not_one_that_is_off(scratch, boxes, ring, capsys):
    keep_list(scratch, ring, "phone")
    boxes.hold("box-002", ring["hub"][0])
    boxes.refuse["KEYS-READ"] = (255, "root@shop.example.test: Permission denied (publickey).")
    assert cli.main(["keys", "apply", "shop"]) == 1 and "refused the hub (root@shop.example.test: Permission denied (publickey).)" in capsys.readouterr().out
    boxes.refuse["KEYS-READ"] = (255, "ssh: connect to host shop.example.test port 22: Connection timed out")
    assert cli.main(["keys", "status", "shop"]) == 1 and "did not answer (ssh: connect to host" in capsys.readouterr().out


def test_without_a_whole_copy_of_the_file_nothing_is_added(scratch, boxes, ring, capsys):
    keep_list(scratch, ring, "phone")
    boxes.hold("box-002", ring["hub"][0])
    folder = boxes.file("box-002").parent
    (folder / "bin").mkdir()
    (folder / "bin" / "cp").write_text('#!/bin/sh\n: > "$3"\necho "cp: error writing: No space left on device" >&2\nexit 1\n')      # a full disk: an empty copy, and an error
    (folder / "bin" / "cp").chmod(0o755)
    real, ask = boxes, keys.run_afresh
    keys.run_afresh = lambda box, cmd, timeout=120: ask(box, f"export PATH={folder / 'bin'}:$PATH; {cmd}", timeout)
    try:
        assert cli.main(["keys", "apply", "shop"]) == 1
    finally:
        keys.run_afresh = ask
    assert "FAILED to add" in capsys.readouterr().out and real.lines("box-002") == [ring["hub"][0]] and not list(folder.glob("authorized_keys.*"))


def test_a_key_pasted_short_is_no_key(tmp_path, ring, scratch, boxes):
    kind, blob, comment = ring["phone"][0].split()
    for cut in (blob[:-4], blob[:-8], blob[4:], blob + "AAAA"):
        line = f"{kind} {cut} {comment}"
        assert keys.split_line(line) is None
        (tmp_path / "short.pub").write_text(line + "\n")
        assert subprocess.run(["ssh-keygen", "-lf", str(tmp_path / "short.pub")], capture_output=True, check=False).returncode or cut == blob + "AAAA"
        with pytest.raises(SystemExit, match="expected one OpenSSH public key"):
            cli.main(["keys", "trust", "phone", str(tmp_path / "short.pub")])
    assert keys.split_line(f"ssh-rsa {blob}") is None                                        # a key that says it is another kind


def test_a_carriage_return_ends_no_line_for_sshd(scratch, boxes, ring, capsys):
    keep_list(scratch, ring, "phone", "laptop")
    boxes.hold("box-002", ring["hub"][0] + "\r" + ring["phone"][0] + "\r" + ring["laptop"][0])
    cli.main(["keys", "status", "shop"])
    assert capsys.readouterr().out.count("MISSING") == 2                                     # one line, so one key: the others open nothing
    boxes.hold("box-002", ring["hub"][0] + "\r", ring["phone"][0] + "\r", ring["laptop"][0] + "\r")      # a file from Windows, which sshd reads well
    assert cli.main(["keys", "status", "shop"]) == 0


def test_who_gets_in_is_asked_with_a_sign_in_of_its_own(monkeypatch):
    """A connection left open answers for a key that opens nothing any more; and a refusal is not asked twice."""
    from fleet_tool import transport
    monkeypatch.delenv("FLEET_NO_NETWORK", raising=False)
    asked = []

    def run(argv, **kw):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 255, "", "root@shop: Permission denied (publickey).")
    monkeypatch.setattr(transport.subprocess, "run", run)
    monkeypatch.setattr(transport, "backend", transport.Real())
    monkeypatch.setattr(transport, "ssh_options", lambda: ["-o", "ControlPath=/run/open"])
    box = {"id": "box-002", "ssh_user": "root", "reach": {"ssh": "shop.example.test"}}
    assert transport.run_afresh(box, "true")[0] == 255 and len(asked) == 1
    assert [a for a in asked[0] if a.startswith("ControlPath=")][0] == "ControlPath=none" and "IdentityAgent=none" in asked[0]      # ssh takes the first value it is given
    transport.run_on(box, "true")
    assert [a for a in asked[1] if a.startswith("ControlPath=")] == ["ControlPath=/run/open"]


def test_the_older_command_points_to_the_one_that_keeps_the_list(scratch, fake):
    for old in (["authorize-key", "next-hub.pub", "--all"], ["authorize-key", "x.pub", "box-002", "--check"], ["authorize-key"]):
        with pytest.raises(SystemExit, match="(?s)authorize-key is replaced.*fleet keys trust NAME FILE.pub.*fleet keys apply"):
            cli.main(old)
    assert not fake.calls                                                                    # it reaches no machine


@pytest.fixture
def machine(tmp_path):
    """A made-up machine that the whole probe runs on, asked for its keys alone."""
    home = tmp_path / "machine"
    home.mkdir()
    path = stand_ins(tmp_path / "stand-ins")

    def probe(path=path):
        out = subprocess.run(["/bin/bash", str(PROBE)], capture_output=True, text=True,
                             env={"PATH": path, "BOX": str(home), "SUDO_WAIT": "1", "KEYS_ONLY": "1", "SSHD_CONFIG": str(home / "sshd_config"), "ROOT_KEYS_FILE": "/nowhere", "ROOT_KEYS_FILE_2": "/nowhere"}).stdout
        assert "errorlog_rows_today" not in out                                              # the rest is left unasked
        return keys.read_accounts(checks.parse_probe(out, [])["other_root_keys"])
    return SimpleNamespace(home=home, probe=probe)


def test_the_probe_reports_the_keys_of_every_account_that_may_become_root(machine, ring):
    phone, laptop, stranger = ring["phone"], ring["laptop"], ring["stranger"]
    account(machine.home, "root", number=0)
    account(machine.home, "ubuntu", groups="adm sudo lxd")
    account(machine.home, "iiab-admin", number=1001)
    assert machine.probe() == []                                                             # as the shops are: accounts that may, and no key
    account(machine.home, "guest", phone[0], number=1009)
    assert machine.probe() == []                                                             # a key of an account that may not
    account(machine.home, "frappe", stranger[0], number=1002)                                # nginx and supervisorctl as root
    account(machine.home, "www-data", phone[0], number=33)                                   # three commands as root
    account(machine.home, "toor", laptop[0], number=0)
    account(machine.home, "runner", laptop[0], number=1003, groups="docker")
    assert machine.probe() == [("frappe", stranger[1], ""), ("runner", laptop[1], ""), ("toor", laptop[1], ""), ("www-data", phone[1], "")]


def test_each_group_that_amounts_to_root_counts_whether_an_account_has_it_or_sudo_gives_it(machine, ring):
    key, fp = ring["stranger"]
    says = "User {} may run the following commands on box:\n    ({}) NOPASSWD: ALL\n"
    account(machine.home, "plain", key, groups="adm users")
    account(machine.home, "guest", number=1009)
    account(machine.home, "g-users", key, sudo=says.format("g-users", "guest : users"))
    groups = ("sudo", "admin", "docker", "lxd", "incus-admin", "libvirt", "disk")
    for n, group in enumerate(groups):
        account(machine.home, f"in-{group}", key, number=1100 + n, groups=f"users {group}")
    account(machine.home, "g-one", key, sudo=says.format("g-one", "guest : docker"))          # sudo 1.9.15's words for ALL=(guest:docker) and, below, for ALL=(:docker)
    account(machine.home, "g-two", key, sudo=says.format("g-two", "g-two : docker"))
    account(machine.home, "g-any", key, sudo=says.format("g-any", "guest : ALL"))
    assert machine.probe() == sorted((who, fp, "") for who in ("g-one", "g-two", "g-any", *(f"in-{g}" for g in groups)))


def test_a_sudo_that_does_not_answer_is_asked_once_and_one_that_is_not_there_is_not_missed(machine, ring, tmp_path):
    key, fp = ring["stranger"]
    account(machine.home, "guest", key, number=1009)
    account(machine.home, "other", key, number=1010)
    assert machine.probe() == []
    (machine.home / "sudo-asked").unlink()
    (machine.home / "sudo-waits").touch()
    began = time.monotonic()
    assert machine.probe() == [("guest?", fp, ""), ("other?", fp, "")]                          # not known is not "no"
    assert time.monotonic() - began < 15                                                      # one that heeds no signal is ended all the same
    assert (machine.home / "sudo-asked").read_text().split() == ["guest"]
    bare = tmp_path / "bare"
    bare.mkdir()
    for tool in ("awk", "cat", "cut", "grep", "sed", "sha256sum", "sort", "ssh-keygen", "timeout", "tr"):
        (bare / tool).symlink_to(shutil.which(tool))
    for tool in ("getent", "id"):
        (bare / tool).symlink_to(tmp_path / "stand-ins" / tool)
    account(machine.home, "in-docker", key, number=1011, groups="docker")
    assert machine.probe(str(bare)) == [("in-docker", fp, "")]


def test_a_long_file_that_holds_no_key_takes_no_time(machine, ring):
    account(machine.home, "ubuntu", *["Dec 28 23:00:01 box CRON[1]: (root) CMD (true)"] * 20000, ring["stranger"][0])
    began = time.monotonic()
    assert machine.probe() == [("ubuntu", ring["stranger"][1], "")] and time.monotonic() - began < 30


def test_an_account_that_sudo_lets_become_another_goes_as_far_as_that_one(machine, ring):
    says = "User {} may run the following commands on box:\n    ({}) NOPASSWD: ALL\n"
    key, fp = ring["stranger"]
    account(machine.home, "frappe", number=1002)
    account(machine.home, "deploy", key, number=1003, sudo=says.format("deploy", "frappe"))          # frappe may become root, and so may whoever may become frappe
    account(machine.home, "reports", key, number=1004, sudo=says.format("reports", "postgres"))      # postgres may not
    account(machine.home, "postgres", number=114)
    account(machine.home, "one", key, number=1005, sudo=says.format("one", "two"))                    # each may become the other, and that ends there
    account(machine.home, "two", key, number=1006, sudo=says.format("two", "one"))
    account(machine.home, "all-but", key, number=1007, sudo=says.format("all-but", "ALL, !root"))    # everybody else, frappe among them
    account(machine.home, "by-number", key, number=1008, sudo=says.format("by-number", "#0"))
    account(machine.home, "ghost", key, number=1010, sudo=says.format("ghost", "oracle"))              # no such account here
    account(machine.home, "unread", key, number=1009, sudo="sudo: a password is required\n")         # an answer nobody can read is no "no"
    assert machine.probe() == [(who, fp, "") for who in ("all-but", "by-number", "deploy", "unread?")]


def test_the_probe_reads_every_file_that_ssh_would(machine, ring):
    phone, laptop, stranger = ring["phone"], ring["laptop"], ring["stranger"]
    held = account(machine.home, "ubuntu", f"{LIMITED} {phone[0]}", "# " + laptop[0], "no-pty  " + laptop[0])
    held.with_name("authorized_keys2").write_text(stranger[0])                                # the older name, and no end to its line
    found = [("ubuntu", laptop[1], keys.limit_mark("no-pty")), ("ubuntu", phone[1], keys.limit_mark(LIMITED)), ("ubuntu", stranger[1], "")]
    assert machine.probe() == sorted(found)
    held.with_name("authorized_keys2").unlink()
    os.mkfifo(held.with_name("authorized_keys2"))                                             # what is no file is no key file for ssh, and nothing waits on it
    held.write_text("")
    assert machine.probe() == []
    settings, there = machine.home / "sshd_config", machine.home / "etc-keys"
    (machine.home / "sshd_config.d").mkdir()
    there.mkdir()
    settings.write_text(f"#AuthorizedKeysFile .ssh/old\nMatch User ubuntu\n  authorizedkeysfile {there}/%u .ssh/more")      # its last line has no end
    (machine.home / "sshd_config.d" / "10-more.conf").write_text('AuthorizedKeysFile="%h/keys-of-%U"\n')
    (there / "ubuntu").write_text(phone[0] + "\n")
    held.with_name("more").write_text(laptop[0] + "\n")
    (held.parent.parent / "keys-of-1000").write_text(stranger[0] + "\n")
    held.with_name("old").write_text(ring["hub"][0] + "\n")
    assert machine.probe() == sorted(("ubuntu", ring[n][1], "") for n in ("phone", "laptop", "stranger"))
    account(machine.home, "root", number=0)                                                   # root's two usual files are read apart, a third one is not
    (there / "root").write_text(stranger[0] + "\n")
    assert ("root", stranger[1], "") in machine.probe()


def test_the_check_reports_a_key_of_another_account_unless_the_list_names_it_there(scratch, ring, tmp_path, boxes):
    cat = config.load_catalog()
    phone, job, stranger, mark = ring["phone"][1], ring["laptop"][1], ring["stranger"][1], keys.limit_mark(LIMITED)

    def found(others, box_id="box-002", root=phone):
        inv = config.load_inventory()
        box = next(b for b in inv["boxes"] if b["id"] == box_id)
        raw = {"heads": {}, "http": {}, "probes": [], "hub_backup_age_h": 2, "disk_free_gb": "50", "root_keys": f"{root},", "root_key_lines": f"{root}=,", **({} if others is None else {"other_root_keys": others})}
        return [(x["level"], x["code"], x["message"]) for x in checks.evaluate(box, raw, inv, cat)["findings"] if x["code"].startswith("rootkey")]
    assert found(f"ubuntu:{stranger}=,") == []                                               # no list is kept: nothing is judged
    keep_list(scratch, ring, "phone")
    for quiet in (None, "?", "none", f"ubuntu:{phone}=,", f"ubuntu:{phone}={mark},", f"ubuntu:{ring['hub'][1]}=,"):      # an older probe, no key, a listed one, the hub's own
        assert found(quiet) == [], quiet
    assert found(f"ubuntu:{stranger}=,") == [("CRIT", "rootkey", f"1 key not on the fleet's list, for ubuntu, which may become root ({stranger[:19]}…); fleet keys status box-002")]
    one, two = found(f"frappe:{stranger}=,ubuntu:{job}={mark},ubuntu:{phone}=,ubuntu:{stranger}=,")
    assert one[:2] == two[:2] == ("CRIT", "rootkey") and one[2].startswith("1 key not on the fleet's list, for frappe,") and two[2].startswith("2 keys not on the fleet's list, for ubuntu,")
    assert found(f"guest?:{stranger}=,")[0][2].startswith("1 key not on the fleet's list, for guest, and sudo did not say whether it may become root (") and found(f"guest?:{phone}=,") == []
    assert [x[:2] for x in found(f"ubuntu:{job}=,", root=stranger)] == [("CRIT", "rootkey"), ("CRIT", "rootkey"), ("WARN", "rootkey-missing")]      # one for root, one for the other
    keep_list(scratch, ring, "stranger", box="box-003")                                      # a key listed for one box is known there, and nowhere else
    assert [x[1] for x in found(f"ubuntu:{stranger}=,", "box-003")] == ["rootkey-missing"] and [x[1] for x in found(f"ubuntu:{stranger}=,")] == ["rootkey"]
    assert cli.main(["keys", "trust", "backup job", str(tmp_path / "laptop.pub"), "--box", "shop", "--backup"]) == 0
    assert [x[1] for x in found(f"ubuntu:{job}={mark},")] == ["rootkey-missing"]             # listed for one command, and limited to it there too
    assert found(f"root:{stranger}=,")[0][2].startswith("1 key not on the fleet's list, for root, in a file that ssh's settings name (")
    wide = [x for x in found(f"ubuntu:{job}=,") if x[1] != "rootkey-missing"]
    assert wide == [("CRIT", "rootkey-wide", "may run more here than the one command listed: backup job (as ubuntu); fleet keys status box-002")]


def test_a_key_listed_for_one_account_may_be_there_and_goes_nowhere(scratch, boxes, ring, tmp_path, capsys):
    cat, hub, phone, (key, fp) = config.load_catalog(), ring["hub"][0], ring["phone"], ring["stranger"]
    keep_list(scratch, ring, "phone")
    pub = str(tmp_path / "stranger.pub")
    for wrong in ("no such one", "", " ", "u:x"):                                            # an empty one is no word for root
        with pytest.raises(SystemExit, match="name of one account"):
            cli.main(["keys", "trust", "multipass", pub, "--account", wrong])
    assert cli.main(["keys", "trust", "multipass", pub, "--box", "shop", "--account", "ubuntu"]) == 0
    assert "for the account ubuntu of box-002" in capsys.readouterr().out
    assert next(b for b in config.load_inventory()["boxes"] if b["id"] == "box-002")["root_keys"] == [{"name": "multipass", "key": key, "account": "ubuntu"}]

    def found(others, box_id="box-002", root=(phone[1],)):
        inv = config.load_inventory()
        raw = {"heads": {}, "http": {}, "probes": [], "hub_backup_age_h": 2, "disk_free_gb": "50", "root_keys": ",".join(root), "root_key_lines": ",".join(f"{r}=" for r in root), "other_root_keys": others}
        r = checks.evaluate(next(b for b in inv["boxes"] if b["id"] == box_id), raw, inv, cat)
        assert r["owner_keys"] == ["phone"]
        return [x["code"] for x in r["findings"] if x["code"].startswith("rootkey")]
    assert found(f"ubuntu:{fp}=,") == [] and found("none") == []                             # it may be there, and nobody misses it
    assert found(f"frappe:{fp}=,") == ["rootkey"] and found(f"ubuntu:{fp}=,", "box-003") == ["rootkey"]      # another account, another box
    assert found("none", root=(phone[1], fp)) == ["rootkey"]                                 # and it isn't root's
    boxes.hold("box-002", hub, phone[0])
    account(scratch / "root" / "box-002", "ubuntu", key)
    assert cli.main(["keys", "apply", "shop"]) == 0 and boxes.lines("box-002") == [hub, phone[0]]
    out = capsys.readouterr().out
    assert f"   {'multipass':<22} {fp[:19]}…  (as ubuntu, which may become root)" in out and "MISSING" not in out and "NOT" not in out
    assert found(f"ubuntu?:{fp}=,") == []
    assert cli.main(["keys", "trust", "multipass", pub, "--box", "shop", "--account", "frappe"]) == 0      # a second account of the same box
    assert found(f"frappe:{fp}=,ubuntu:{fp}=,") == [] and found("none", root=(phone[1], fp)) == ["rootkey"]
    for again, said in ((["other", pub], "already on the list as 'multipass' for the account ubuntu"), (["more", pub, "--box", "shop", "--account", "ubuntu"], "for the account ubuntu"), (["the hub", pub, "--hub"], "already on the list for box-002"),
                        (["multipass", str(tmp_path / "laptop.pub"), "--box", "shop"], "already has a key named")):
        with pytest.raises(SystemExit, match=said):
            cli.main(["keys", "trust", *again])
    assert cli.main(["keys", "trust", "everywhere", str(tmp_path / "laptop.pub"), "--account", "ubuntu"]) == 0
    with pytest.raises(SystemExit, match="for the account ubuntu alone, as 'everywhere'"):
        cli.main(["keys", "trust", "the hub", str(tmp_path / "laptop.pub"), "--hub"])
    assert found(f"ubuntu:{ring['laptop'][1]}=,", "box-003") == []
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    for wrong in ("two words", "", None):
        inv["root_keys"][-1]["account"] = wrong
        with pytest.raises(SystemExit, match="account is the name of one account"):
            keys.entries(inv)
    inv["root_keys"] = [{"name": "everywhere", "key": ring["laptop"][0], "account": "ubuntu"}]      # such an entry alone is a list too
    (scratch / "fleet.yml").write_text(yaml.safe_dump(inv, sort_keys=False))
    said = []
    keys.judge({"id": "box-003"}, {"root_keys": phone[1], "other_root_keys": f"frappe:{fp}=,"}, inv, lambda *a: said.append(a[:2]))
    assert said == [("CRIT", "rootkey"), ("CRIT", "rootkey")]
    for half in ("", ".pub"):                                                                # the check and the command agree on a listed key whose private half is on the hub
        shutil.copy(tmp_path / f"laptop{half}", tmp_path / "hubssh" / f"id_rsa{half}")
    boxes.hold("box-003", hub)
    account(scratch / "root" / "box-003", "ubuntu", ring["laptop"][0])
    capsys.readouterr()
    assert cli.main(["keys", "status", "hotel"]) == 0 and "--hub" not in capsys.readouterr().out


def test_the_check_never_says_to_take_the_hubs_own_key_off_another_account(scratch, ring, tmp_path, boxes):
    keep_list(scratch, ring, "phone")
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "laptop.pub"), "--hub"]) == 0
    inv = config.load_inventory()
    inv.pop("root_keys_leaving")
    said = []
    row = {fp for fp in (ring["phone"][1], ring["laptop"][1])}
    keys.judge({"id": "box-002"}, {"root_keys": ",".join(row), "root_key_lines": "none", "other_root_keys": f"ubuntu:{ring['hub'][1]}=,"}, inv, lambda *a: said.append(a))
    assert [(lv, code) for lv, code, _ in said] == [("CRIT", "rootkey-hub")] and "leave it on the boxes" in said[0][2]


def test_the_keys_command_shows_the_other_accounts_and_touches_none(scratch, boxes, ring, tmp_path, capsys):
    hub, phone, stranger = (ring[n][0] for n in ("hub", "phone", "stranger"))
    keep_list(scratch, ring, "phone")
    boxes.hold("box-002", hub, phone)
    home = scratch / "root" / "box-002"
    held = account(home, "ubuntu", f"no-pty {phone}")
    assert cli.main(["keys", "status", "shop"]) == 0                                         # a listed key is no fault there
    out = capsys.readouterr().out
    assert f"   {'phone':<22} {ring['phone'][1][:19]}…  (as ubuntu, which may become root)  (with limits)\n" in out and "NOT ON THE LIST" not in out
    account(home, "frappe", stranger, number=1002)
    for action in ("status", "apply"):
        assert cli.main(["keys", action, "shop"]) == 1
        assert f"   {'NOT ON THE LIST':<22} {ring['stranger'][1][:19]}…  (as frappe, which may become root)\n" in capsys.readouterr().out
    assert held.read_text() == f"no-pty {phone}\n" and (home / "home/frappe/.ssh/authorized_keys").read_text() == stranger + "\n"
    boxes.refuse["KEYS_ONLY=1"] = (124, "timeout")
    assert cli.main(["keys", "status", "shop"]) == 1 and "the other accounts that may become root could not be looked at" in capsys.readouterr().out      # not read is not "none"


def test_a_key_on_its_way_out_is_not_gone_while_another_account_has_it(scratch, boxes, ring, tmp_path, capsys):
    keep_list(scratch, ring, "phone")
    old, new = ring["hub"][0], ring["laptop"][0]
    assert cli.main(["keys", "trust", "the hub", str(tmp_path / "laptop.pub"), "--hub"]) == 0
    for half in ("", ".pub"):                                                                # the new pair takes the old one's place in root's folder on the hub
        shutil.copy(tmp_path / f"laptop{half}", tmp_path / "hubssh" / f"id_ed25519{half}")
    boxes.hold("box-002", new, ring["phone"][0])
    held = account(scratch / "root" / "box-002", "ubuntu", old)
    name = config.load_inventory()["root_keys_leaving"][0]["name"]
    capsys.readouterr()
    assert cli.main(["keys", "left", name, "shop"]) == 1 and "still in a file of ubuntu: take it off there by hand" in capsys.readouterr().out
    assert "box-002" in config.load_inventory()["root_keys_leaving"][0]["boxes"]
    boxes.refuse["KEYS_ONLY=1"] = (124, "timeout")
    assert cli.main(["keys", "left", name, "shop"]) == 1 and "could not be looked at" in capsys.readouterr().out
    boxes.refuse.clear()
    held.write_text("")
    assert cli.main(["keys", "left", name, "shop"]) == 0 and "it is gone" in capsys.readouterr().out
    assert "box-002" not in config.load_inventory()["root_keys_leaving"][0]["boxes"]
