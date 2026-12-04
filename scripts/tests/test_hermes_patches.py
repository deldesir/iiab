"""The agent engine's memory patch: one directory per sender, and no sender's address can name a
directory outside the memories tree. The patch is an `ansible.builtin.replace`; the test applies its
regexp and replacement the way the module does (re.MULTILINE), loads the result and calls it."""
import re
from pathlib import Path

import yaml

ROLE = Path(__file__).resolve().parents[2] / "roles" / "ai-gateway" / "tasks" / "hermes-patches.yml"
BASE = Path("/srv/hermes/memories")

# The engine's own function, as a fresh checkout carries it.
UPSTREAM = '''from pathlib import Path


def get_hermes_home() -> Path:
    return Path("/srv/hermes")


def get_memory_dir() -> Path:
    """Return the memories directory."""
    return get_hermes_home() / "memories"
'''

# The first form of the patch, as trees patched before 2026-12-03 carry it.
OLD_PATCHED = UPSTREAM.split("def get_memory_dir")[0] + '''import contextvars

# IIAB: tenant isolation for multi-user WhatsApp deployments
current_tenant_urn: contextvars.ContextVar[str] = contextvars.ContextVar("current_tenant_urn", default="")

def get_memory_dir() -> Path:
    """Return the profile-scoped memories directory.
    If current_tenant_urn is set, isolates memories per-user."""
    base = get_hermes_home() / "memories"
    urn = current_tenant_urn.get()
    if urn:
        user_digits = urn.split(":")[-1].lstrip("+")
        return base / f"user_{user_digits}"
    return base
'''

FRESH = "Hermes patch: tenant memory isolation"
AGAIN = "Hermes patch: tenant memory isolation, sender-safe directory name on an already patched tree"


def tasks():
    return {t["name"]: t for t in yaml.safe_load(ROLE.read_text()) if isinstance(t, dict) and "name" in t}


def apply(task, source):
    rep = task["ansible.builtin.replace"]
    out, n = re.subn(rep["regexp"], rep["replace"], source, flags=re.MULTILINE)
    assert n == 1, f"{task['name']}: the regexp matched {n} times"
    return out


def load(source):
    ns = {}
    exec(compile(source, "memory_tool.py", "exec"), ns)  # noqa: S102 - the patched module under test
    return ns


def memory_dir(ns, urn):
    ns["current_tenant_urn"].set(urn)
    return ns["get_memory_dir"]()


def test_a_fresh_tree_gets_the_isolation_with_a_safe_name():
    ns = load(apply(tasks()[FRESH], UPSTREAM))
    assert memory_dir(ns, "") == BASE
    assert memory_dir(ns, "whatsapp:+15555550100") == BASE / "user_15555550100"
    assert memory_dir(ns, "tel:+15555550100") == BASE / "user_15555550100"
    assert memory_dir(ns, "mailto:someone.else+tag@example.com") == BASE / "user_someone.else+tag@example.com"


def test_no_address_names_a_directory_outside_the_tree():
    ns = load(apply(tasks()[FRESH], UPSTREAM))
    hostile = [
        'mailto:"../../etc"@example.com',
        "mailto:a/b@example.com",
        "mailto:..@example.com",
        "mailto:.hidden@example.com",
        "ext:../../../x",
        "ext:/etc/passwd",
        "mailto:",
        "whatsapp:+",
    ]
    for urn in hostile:
        d = memory_dir(ns, urn)
        assert d.parent == BASE, (urn, d)
        assert d.name.startswith("user_") and len(d.name) > len("user_"), (urn, d)
        assert "/" not in d.name and ".." not in d.name and not d.name[len("user_"):].startswith("."), (urn, d)
        assert re.fullmatch(r"user_[A-Za-z0-9@._+-]+", d.name), (urn, d)


def test_a_tree_patched_before_ends_with_the_same_function():
    t = tasks()
    fresh = apply(t[FRESH], UPSTREAM)
    again = apply(t[AGAIN], OLD_PATCHED)
    assert again == fresh
    # and neither form matches the other's input, so a pass applies exactly one of them
    rep_fresh = t[FRESH]["ansible.builtin.replace"]
    rep_again = t[AGAIN]["ansible.builtin.replace"]
    assert re.search(rep_fresh["regexp"], OLD_PATCHED, flags=re.MULTILINE) is None
    assert re.search(rep_again["regexp"], fresh, flags=re.MULTILINE) is None
    assert re.search(rep_fresh["regexp"], fresh, flags=re.MULTILINE) is None


def test_the_end_state_check_reads_the_marker_back():
    check = tasks()["Hermes patches: verify they are present (fails loudly on a silent miss)"]
    script = check["ansible.builtin.shell"]
    assert "IIAB: sender-safe directory name" in script
    assert "IIAB: sender-safe directory name" in tasks()[FRESH]["ansible.builtin.replace"]["replace"]
