"""Who can sign in as root on each box, against the list in the inventory: the fingerprint the
tool computes, the line the probe reports, what the check says of an unknown or a missing key,
and the three commands. Keys are made here, by ssh-keygen, for the length of a test."""
import subprocess
from pathlib import Path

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


def listing(*pairs):
    """What `ssh-keygen -lf authorized_keys` prints on a box that holds these keys."""
    return "".join(f"256 {fp} {line.split()[2]} (ED25519)\n" for line, fp in pairs) + "KEYS-READ\n"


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


def test_the_probe_reports_the_fingerprints_and_says_none_when_there_is_no_key(tmp_path, ring):
    text = next(ln for ln in PROBE.read_text().splitlines() if ln.startswith('echo "root_keys='))
    held = tmp_path / "authorized_keys"
    held.write_text(ring["hub"][0] + "\n" + 'no-pty ' + ring["phone"][0] + "\n\n# a comment\n" + ring["hub"][0] + "\n")

    def probe(path):
        return subprocess.run(["bash", "-c", text], env={"PATH": "/usr/bin:/bin", "ROOT_KEYS_FILE": str(path)}, capture_output=True, text=True).stdout.strip()
    said = probe(held)
    told = said[len("root_keys="):].strip(",").split(",")
    assert said.startswith("root_keys=") and sorted(told) == sorted([ring["hub"][1], ring["phone"][1]])      # each once, though the file holds one of them twice
    assert probe(tmp_path / "no-such-file") == "root_keys=none"
    (tmp_path / "empty").write_text("")
    assert probe(tmp_path / "empty") == "root_keys=none"
    assert "root_keys" in checks.PROBE_KEYS and checks.parse_probe("disk_free_gb=9\n", [])["root_keys"] == "?"       # an older probe: unknown, not "no keys"
    assert checks.parse_probe(said + "\n", [])["root_keys"] == said[len("root_keys="):]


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


def test_the_three_commands_show_list_and_add_and_remove_nothing(scratch, fake, ring, tmp_path, capsys):
    shop, hotel, hub = (fake.hosts[h]["run"] for h in ("shop.example.test", "hotel-tailnet.example.test", "hub.example.test"))
    shop["ssh-keygen -lf"] = (0, listing(ring["hub"], ring["phone"], ring["stranger"]))
    hotel["ssh-keygen -lf"] = (0, listing(ring["hub"]))
    hub["ssh-keygen -lf"] = (0, listing(ring["hub"], ring["phone"], ring["laptop"]))
    assert cli.main(["keys"]) == 1                                                           # nothing listed yet: everything but the hub's own is "not on the list"
    out = capsys.readouterr().out
    assert "No list is kept yet" in out and out.count("NOT ON THE LIST") == 4 and out.count("the hub's own") == 3      # two on the shop, two on the hub
    assert cli.main(["keys", "trust", "phone", str(tmp_path / "phone.pub")]) == 0
    assert cli.main(["keys", "trust", "my laptop", str(tmp_path / "laptop.pub")]) == 0
    out = capsys.readouterr().out
    assert f"listed as 'phone' ({ring['phone'][1][:19]}…) for every box. Put it on the machines: fleet keys apply --all" in out
    inv = yaml.safe_load((scratch / "fleet.yml").read_text())
    assert inv["root_keys"] == [{"name": "phone", "key": ring["phone"][0]}, {"name": "my laptop", "key": ring["laptop"][0]}]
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
    assert not [c for c in fake.calls if ">>" in str(c)]                                     # looking adds nothing
    with pytest.raises(SystemExit, match="name the box"):
        cli.main(["keys", "apply"])
    shop[">> /root/.ssh/authorized_keys"] = (0, "ADDED\n")
    hotel[">> /root/.ssh/authorized_keys"] = (0, "ADDED\n")
    assert cli.main(["keys", "apply", "--all"]) == 1                                         # the stranger's key is still there: said, and left
    out = capsys.readouterr().out
    added = [c[2] for c in fake.calls if c[0] == "run_on" and ">> /root/.ssh/authorized_keys" in c[2]]
    assert len(added) == 3 and sum(ring["laptop"][0] in c for c in added) == 2 and sum(ring["phone"][0] in c for c in added) == 1      # the shop lacked one, the hotel two
    assert all("chmod 600" in c and "install -d -m 700 /root/.ssh" in c for c in added) and not any(ring["stranger"][0].split()[1] in c for c in added)
    assert not [c for c in fake.calls if c[0] == "run_on" and ("sed -i" in c[2] or "rm " in c[2] or "> /root/.ssh/authorized_keys" in c[2].replace(">> ", ""))]      # nothing is taken off a machine
    assert "left where it is" in out and out.count("added") == 3
    log = (scratch / "state" / "actions.log").read_text()
    assert log.count("keys apply") == 3 and "keys trust 'phone'" in log and "keys apply box-003 'my laptop'" in log
    hotel[">> /root/.ssh/authorized_keys"] = (1, "Permission denied")                        # an add that fails is said, and counts
    hotel["ssh-keygen -lf"] = (0, listing(ring["hub"], ring["phone"]))
    assert cli.main(["keys", "apply", "hotel"]) == 1 and "FAILED to add" in capsys.readouterr().out
    assert cli.main(["keys", "trust", "night guard", str(tmp_path / "stranger.pub"), "--box", "shop"]) == 0      # known on one box only
    assert next(b for b in yaml.safe_load((scratch / "fleet.yml").read_text())["boxes"] if b["id"] == "box-002")["root_keys"][0]["name"] == "night guard"
    shop["ssh-keygen -lf"] = (0, listing(ring["hub"], ring["phone"], ring["laptop"], ring["stranger"]))
    assert cli.main(["keys", "status", "shop"]) == 0 and "night guard" in capsys.readouterr().out
    hotel["ssh-keygen -lf"] = (255, "ssh: connect to host: timed out")                       # a box that does not answer is said, never read as "no keys"
    assert cli.main(["keys", "status", "hotel"]) == 1 and "did not answer" in capsys.readouterr().out


def test_the_older_command_points_to_the_one_that_keeps_the_list(scratch, fake):
    for old in (["authorize-key", "next-hub.pub", "--all"], ["authorize-key", "x.pub", "box-002", "--check"], ["authorize-key"]):
        with pytest.raises(SystemExit, match="(?s)authorize-key is replaced.*fleet keys trust NAME FILE.pub.*fleet keys apply"):
            cli.main(old)
    assert not fake.calls                                                                    # it reaches no machine
