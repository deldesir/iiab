"""The fork's own promises about roles it changed, read from the task files themselves."""
import re
from pathlib import Path

import yaml

ROLES = Path(__file__).resolve().parents[2] / "roles"


def test_support_keys_are_installed_only_when_enabled_and_absent_otherwise():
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


def test_a_service_settings_file_is_rendered_at_install_on_update_and_on_every_later_pass():
    tasks = ROLES / "uv-service" / "tasks"
    env = yaml.safe_load((tasks / "env.yml").read_text())
    # one template task writes the file, keeping the previous one beside it; the .local file is created once and never rewritten
    write = next(t for t in env if "ansible.builtin.template" in t)
    assert write["ansible.builtin.template"]["dest"] == "{{ svc_env_dest }}" and write["ansible.builtin.template"]["backup"] is True
    assert write["register"] == "uv_service_env"
    local = next(t for t in env if "ansible.builtin.copy" in t)
    assert local["ansible.builtin.copy"]["dest"] == "{{ svc_env_dest }}.local" and local["ansible.builtin.copy"]["force"] is False
    assert not [t for t in env if "ansible.builtin.template" in t and t["ansible.builtin.template"]["dest"].endswith(".local")]
    # and the three entries reach it: the install, the update entry (ai-update) and the enable entry (every later pass)
    for entry in ("main.yml", "update.yml", "enable.yml"):
        includes = [t.get("ansible.builtin.include_tasks") for t in yaml.safe_load((tasks / entry).read_text())]
        assert "env.yml" in includes, entry
        assert includes.index("env.yml") < includes.index("units.yml"), entry      # before the units, which a restart loads together with it
    # a rewritten file counts as a change of the service, so the calling role restarts on update
    record = next(t for t in yaml.safe_load((tasks / "update.yml").read_text()) if "ansible.builtin.set_fact" in t and "uv_service_changed" in t["ansible.builtin.set_fact"])
    assert "uv_service_env is changed" in record["ansible.builtin.set_fact"]["uv_service_changed"]
    # on a later pass the enable entry restarts the services after rendering, when the service is enabled
    enable = yaml.safe_load((tasks / "enable.yml").read_text())
    restart = next(t for t in enable if t.get("ansible.builtin.systemd", {}).get("state") == "restarted")
    assert enable.index(restart) > [t.get("ansible.builtin.include_tasks") for t in enable].index("env.yml")
