"""The fork's own promises about roles it changed, read from the task files themselves."""
import re
from pathlib import Path

import yaml

ROLES = Path(__file__).resolve().parents[2] / "roles"


def test_the_support_keys_are_opt_in_and_come_off_a_box_that_was_installed_before():
    tasks = ROLES / "tailscale" / "tasks"
    main, install, off = (yaml.safe_load((tasks / n).read_text()) for n in ("main.yml", "install.yml", "support-keys-off.yml"))
    # the keys go on only when the machine's owner asked for them
    add = next(t for t in install if "lineinfile" in t and t["lineinfile"].get("path") == "/root/.ssh/authorized_keys")
    assert "tailscale_support_keys" in str(add.get("when")) and "state" not in add["lineinfile"]
    assert not [t for t in install if t.get("lineinfile", {}).get("state") == "absent"]          # the removal is not left where it runs once
    # the removal is reached on every run of the role: its include does not depend on the role being installed for the first time
    inc = next(t for t in main if t.get("include_tasks") == "support-keys-off.yml")
    assert "tailscale_installed" not in str(inc.get("when")) and "not (tailscale_support_keys" in str(inc.get("when"))
    assert [t.get("include_tasks") for t in main if "include_tasks" in t].index("support-keys-off.yml") == 1   # after the install, so a first install ends without them too
    # and it removes exactly the keys the install would add: each one matched by one pattern, each pattern matching one
    remove = next(t for t in off if t.get("lineinfile", {}).get("state") == "absent")
    assert remove["lineinfile"]["path"] == "/root/.ssh/authorized_keys" and "when" not in remove
    keys, patterns = [i["pubkey"] for i in add["with_items"]], remove["with_items"]
    assert len(keys) == len(patterns) == 3
    for key in keys:
        assert sum(bool(re.search(p, key)) for p in patterns) == 1, key[-40:]
    assert sorted(patterns) == sorted(i["regexp"] for i in add["with_items"])
    for p in patterns:                                                                           # anchored at the end of the line: no other key is caught
        assert p.endswith("$") and not re.search(p, "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIexampleexampleexampleexampleexampleexample fleet@example.test")
