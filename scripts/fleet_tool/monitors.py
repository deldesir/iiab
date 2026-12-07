"""The minute-level monitors a box is owed, planned from the catalog: one per probe that carries a
`monitor` mark, plus the push monitor the nightly check feeds. Pure: no socket, no network. The seed
(`fleet-kuma-seed`) makes what is planned here and prunes what is not."""
from __future__ import annotations


def monitor_name(box_id: str, alias: str | None, kind: str) -> str:
    """"<id> <alias> <kind>", or "<id> <kind>" when the alias is the id."""
    return f"{box_id} {alias} {kind}" if alias and alias != box_id else f"{box_id} {kind}"


FIXED_KINDS = ("ERP api", "storefront", "fleet site", "check", "home")


def catalog_kinds(catalog: dict) -> set[str]:
    """Every kind the catalog can plan: the names of its monitor marks, and the fixed ones."""
    kinds = set(FIXED_KINDS)
    for row in (catalog.get("services") or {}).values():
        for probe in row.get("probes") or []:
            mark = probe.get("monitor")
            if mark:
                kinds.add(str(mark.get("name") or ""))
    kinds.discard("")
    return kinds


def monitor_kind(name: str, box_id: str, alias: str | None = None, known: set[str] | None = None) -> str | None:
    """The kind a monitor named for this box is, and None for anything else: another box's
    monitor, or a monitor made by hand that the seed must leave alone. With the alias, the kind is
    what follows "<id> <alias> "; failing that, a monitor made before the box had an alias (or
    with another alias) ends in a known kind with at most one word between. `known` is what the
    fleet can plan (catalog_kinds); without it only the fixed kinds are known."""
    known = set(known) if known else set(FIXED_KINDS)
    if alias and alias != box_id and name.startswith(f"{box_id} {alias} "):
        rest = name[len(box_id) + len(alias) + 2:]
        if rest in known:
            return rest
    if not name.startswith(box_id + " "):
        return None
    rest = name[len(box_id) + 1:]
    for k in sorted(known, key=len, reverse=True):
        if rest == k or (rest.endswith(" " + k) and " " not in rest[:-len(k) - 1]):
            return k
    return None


def http_base(box: dict, inv: dict) -> str:
    conn = box.get("connectivity") or inv.get("defaults", {}).get("connectivity") or "public"
    reach = box.get("reach") or {}
    host = box["host"]
    return reach.get("http") or (f"https://{host}" if conn == "public" else f"http://{reach.get('ssh', host)}")


def planned_monitors(box: dict, catalog: dict, inv: dict, fleet_public: str = "") -> list[dict]:
    """What Uptime Kuma should hold for one box: a list of {"spec", "legacy", "kind", "group"}.

    - A box with a bench that declares no services is a classic shop box (ERP api + storefront).
    - A box without a bench is watched at its home page, followed through its redirect, and at
      every probe of its services that carries a `monitor` mark.
    - Every probe with a `monitor` mark becomes a monitor named "<id> <alias> <name>": keyword
      when the mark names one, HTTP otherwise. The two shop monitors keep the names, intervals
      and legacy names they always had, so a seeded fleet is unchanged by this planning.
    - The hub's control plane is watched at the fleet site, not at a shop.
    An offline box is never polled: nothing but the push monitor (made by the seed itself). A practice
    box kept in a VM on the hub (`vm:`) is off between rehearsals: nothing."""
    conn = box.get("connectivity") or inv.get("defaults", {}).get("connectivity") or "public"
    alias = box.get("alias") or box["id"]
    on_bench = (box.get("platform") or inv.get("defaults", {}).get("platform") or "frappe") == "frappe"
    services = list(box.get("services") or (["erp", "storefront"] if on_bench else []))
    out: list[dict] = []
    if conn == "offline" or box.get("vm"):
        return out
    base = http_base(box, inv)
    public = conn == "public"
    if not on_bench:
        out.append({"kind": "home", "legacy": None, "group": None,
                    "spec": {"type": "http", "name": monitor_name(box["id"], alias, "home"), "url": f"{base}/", "interval": 120, "maxredirects": 5,
                             "expiryNotification": public, "ignoreTls": not public}})
    rows = catalog.get("services") or {}
    for sid in services:
        row = rows.get(sid) or {}
        if row.get("kind") != "box":
            continue
        for probe in row.get("probes") or []:
            mark = probe.get("monitor")
            if not mark:
                continue
            kind = str(mark.get("name") or sid)
            url = probe.get("url") or f"{base}{probe.get('path', '/')}"
            spec = {"name": monitor_name(box["id"], alias, kind), "url": url, "interval": int(mark.get("interval") or 120),
                    "expiryNotification": public, "ignoreTls": not public}
            if mark.get("keyword"):
                spec.update({"type": "keyword", "keyword": str(mark["keyword"])})
            else:
                spec["type"] = "http"
            out.append({"kind": kind, "legacy": f"{box['id']} {kind}", "group": mark.get("group"), "spec": spec})
    if "control-plane" in services and fleet_public:
        out.append({"kind": "fleet site", "legacy": None, "group": "site",
                    "spec": {"type": "keyword", "name": monitor_name(box["id"], alias, "fleet site"), "url": f"{fleet_public.rstrip('/')}/api/method/ping",
                             "keyword": "pong", "interval": 60, "expiryNotification": False, "ignoreTls": True}})
    return out
