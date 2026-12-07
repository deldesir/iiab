"""The lease: one lifecycle for every box. The hub signs a small dated document per box; the
box's agent verifies it daily and applies the ladder itself (notice, then the desk and the
storefront paused with the till still selling, then maintenance mode after the grace). The
hub only issues, renews and revokes. Signing and verification go through the openssl binary
(Ed25519), so the agent on a box needs nothing beyond the standard library."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config
from .config import is_frappe, label, log_action, select_boxes
from .state import latest_checks
from .transport import run_local, run_on, scp_to

LEASE_KEY = Path(os.environ.get("FLEET_LEASE_KEY", "/etc/iiab/fleet-lease.key"))
LOCAL_ETC = Path(os.environ.get("FLEET_LEASE_LOCAL_ETC", "/etc/iiab"))     # where a lease lands on the hub itself
BOX_LEASE, BOX_PUB = "/etc/iiab/fleet-lease.json", "/etc/iiab/fleet-lease.pub"
BOX_CODE = "/etc/iiab/fleet-lease.code"   # the box's day-code secret, read by its agent for `fleet-agent lease --unlock`
AGENT = "/usr/local/sbin/fleet-agent"
NOTICE_DAYS = 14
DAYS = {"offline": (90, 30)}           # connectivity -> (lease days, grace days); anything else: the fleet's term and the box's grace_days
TERM = 30                              # the fleet's term when the inventory sets no `lease_days`
GATE = {"unpaid", "offsite"}           # CRIT findings in the last check that refuse a renewal (without --anyway)


def codes_dir() -> Path:
    """The boxes' day-code secrets, beside the signing key (exported with the control plane)."""
    return LEASE_KEY.parent / "fleet-lease-codes"


def code_secret(box_id: str) -> bytes:
    """One box's day-code secret, made once (root-only) and kept with the signing key; the hub's
    `fleet lease deploy` carries it to the box."""
    p = codes_dir() / f"{box_id}.code"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(secrets.token_hex(32) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    return p.read_bytes().strip()


def daycode(secret: bytes, box: str, day: dt.date) -> str:
    """The emergency code of one box for one day: eight digits from an HMAC of the box id and
    the date over the box's own secret. The same function as the agent's (scripts/fleet-agent):
    the tests hold them together."""
    digest = hmac.new(secret, f"{box}:{day.isoformat()}".encode(), hashlib.sha256).digest()
    n = int.from_bytes(digest[:8], "big") % 10**8
    return f"{n:08d}"


def pub_path() -> Path:
    return LEASE_KEY.with_suffix(".pub")


def canonical(lease: dict) -> bytes:
    return json.dumps(lease, sort_keys=True, separators=(",", ":")).encode()


def sign(lease: dict) -> dict:
    if not LEASE_KEY.exists():
        sys.exit(f"fleet: no signing key at {LEASE_KEY}: run `fleet lease keygen` once on the hub")
    with tempfile.TemporaryDirectory() as d:
        Path(d, "p").write_bytes(canonical(lease))
        r = subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(LEASE_KEY), "-rawin", "-in", f"{d}/p"], capture_output=True)
    if r.returncode:
        sys.exit(f"fleet: signing failed: {r.stderr.decode(errors='replace')[-200:]}")
    return {"lease": lease, "sig": base64.b64encode(r.stdout).decode()}


def verify(doc: dict, pub: Path) -> bool:
    try:
        with tempfile.TemporaryDirectory() as d:
            Path(d, "p").write_bytes(canonical(doc["lease"]))
            Path(d, "s").write_bytes(base64.b64decode(doc["sig"]))
            return subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(pub), "-rawin", "-in", f"{d}/p", "-sigfile", f"{d}/s"],
                                  capture_output=True).returncode == 0
    except (KeyError, TypeError, ValueError, OSError):
        return False


def lease_state(lease: dict, today: dt.date) -> tuple[str, int]:
    """valid > notice (last fortnight) > restricted (expired, inside the grace) > readonly; and the days left."""
    expires = dt.date.fromisoformat(lease["expires"])
    left = (expires - today).days
    if left > NOTICE_DAYS:
        return "valid", left
    if left >= 0:
        return "notice", left
    if today <= expires + dt.timedelta(days=int(lease.get("grace_days") or 0)):
        return "restricted", left
    return "readonly", left


def today_for(box: dict) -> dt.date:
    return dt.datetime.now(ZoneInfo(box.get("timezone") or "UTC")).date()


def stored_path(box_id: str) -> Path:
    return config.STATE / "leases" / f"{box_id}.json"


def stored(box_id: str) -> dict | None:
    p = stored_path(box_id)
    return json.loads(p.read_text()) if p.exists() else None


def handover_line(doc: dict) -> str:
    """The lease as one line to paste or show as a QR: what reaches an offline box by hand."""
    return base64.b64encode(canonical(doc["lease"]) + b"." + doc["sig"].encode()).decode()


def fleet_term(inv: dict) -> int:
    """How many days a lease runs when the command names no length: `lease_days` at the top of
    the inventory, thirty when it is not set. A term that would begin inside its own notice is
    refused: every shop would open on the renewal bar."""
    raw = inv.get("lease_days")
    if raw is None:
        return TERM
    if isinstance(raw, bool) or not isinstance(raw, int) or not NOTICE_DAYS < raw <= 366:
        sys.exit(f"fleet: lease_days in the inventory must be a whole number of days from {NOTICE_DAYS + 1} to 366 (it reads {raw!r})")
    return raw


def ahead_of_the_notice(box: dict, doc: dict, left: int) -> bool:
    """Whether a valid lease is already worth renewing when the leases renew themselves: once a
    third of its own term has run, so that it does not normally reach its notice period. Not an
    offline box: its lease is carried to it by hand."""
    if box.get("mode") == "push":
        return False
    try:
        term = (dt.date.fromisoformat(doc["lease"]["expires"]) - dt.date.fromisoformat(doc["lease"]["issued"])).days
    except (KeyError, TypeError, ValueError):
        return False
    return left <= term * 2 // 3


class Undelivered(Exception):
    """The lease did not reach the box, so the hub's record must not say that it did.
    `unchanged` says whether the box certainly still holds what it held: true when nothing was
    put in place, false when the last step was sent and its answer was lost or was a failure."""

    def __init__(self, msg: str, unchanged: bool = True):
        super().__init__(msg)
        self.unchanged = unchanged


def _store(box_id: str, doc: dict) -> Path:
    p = stored_path(box_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=1))
    os.replace(tmp, p)                                  # whole or not at all: a cut-short file would stop every later command
    return p


def deliver(box: dict, doc: dict) -> str:
    """Hand the lease to the box. The hub's stored copy is what every later command reads as
    "the lease this box holds" (what is due, what the digest says), so for a box the hub
    reaches it is written only once the box has the file: a lease that stayed here must
    still read as due tomorrow."""
    if box["mode"] == "push":
        p = _store(box["id"], doc)
        return f"offline box: hand the lease over on site\n  file: {p}\n  paste line: {handover_line(doc)}"
    if box.get("local"):
        try:
            pub = pub_path().read_bytes()               # before anything is written: a lease beside no key would read as invalid
        except OSError as e:
            raise Undelivered(f"the public key is not readable here ({e.__class__.__name__}): fleet lease keygen, or restore {pub_path()}") from e
        LOCAL_ETC.mkdir(parents=True, exist_ok=True)
        (LOCAL_ETC / "fleet-lease.json").write_text(json.dumps(doc, indent=1))
        (LOCAL_ETC / "fleet-lease.pub").write_bytes(pub)
        _store(box["id"], doc)
        if Path(AGENT).exists():                        # the hub's own agent reads it at once, as a box's does
            rc, out, _ = run_local([AGENT, "lease"])
            return "installed on this hub; " + (out.strip()[-200:] or f"agent rc={rc}")
        return "installed on this hub"
    out_p = stored_path(box["id"]).with_name(f"{box['id']}.sending")
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(doc, indent=1))
    # Both files travel under other names and one command puts them in place, the key first.
    # A copy that fails, of either file or half way through one, leaves the box exactly as it
    # was: never a new lease beside no key, never half a file where the agent reads.
    try:
        if not pub_path().is_file():
            raise OSError(f"no public key at {pub_path()}")
        scp_to(box, out_p, BOX_LEASE + ".new", "0644")
        scp_to(box, pub_path(), BOX_PUB + ".new", "0644")
    except (subprocess.CalledProcessError, OSError) as e:
        raise Undelivered(f"the lease did not reach the box ({e.__class__.__name__}); the hub keeps the lease it had on record") from None
    finally:
        out_p.unlink(missing_ok=True)
    rc, out = run_on(box, f"mv -f {BOX_PUB}.new {BOX_PUB} && mv -f {BOX_LEASE}.new {BOX_LEASE}", timeout=60)
    if rc != 0:
        # The answer was a failure or was lost on the way (a retry of a move that had worked
        # fails too: the file is no longer under its other name). So look at what the box holds.
        rc2, held = run_on(box, f"cat {BOX_LEASE}", timeout=60)
        try:
            there = json.loads(held).get("sig") if rc2 == 0 else None
        except (ValueError, AttributeError):
            there = None
        if rc2 != 0 or there is None:
            raise Undelivered(f"the lease was copied to the box, the step that puts it in place did not answer as done (rc={rc}), and the box did not say which lease it holds. The hub keeps the lease it had on record; the same command can be run again", unchanged=False)
        if there != doc["sig"]:
            raise Undelivered(f"the lease was copied to the box but not put in place (rc={rc}): the box still holds the lease it had. The hub keeps the lease it had on record")
    _store(box["id"], doc)
    rc, out = run_on(box, f"test -x {AGENT} && {AGENT} lease || echo 'no agent on this box: fleet lease deploy'", timeout=120)
    return out.strip()[-300:] or f"rc={rc}"


def gate(box: dict, inv: dict) -> list[str]:
    last = latest_checks(inv).get(box["id"]) or {}
    return [f["message"] for f in last.get("findings", []) if f["level"] == "CRIT" and f["code"] in GATE]


class Blocked(SystemExit):
    """A box that does not meet its obligations: the renewal is refused (an exit for one box, a line for a loop)."""


def issue(box: dict, inv: dict, days: int | None, grace: int | None, ladder: bool | None, anyway: bool, expires: dt.date | None = None) -> dict:
    blocked = [] if anyway else gate(box, inv)
    if blocked:
        raise Blocked(f"fleet: {label(box)} does not meet its obligations: " + "; ".join(blocked) + "\n  (renew anyway with --anyway)")
    d_days, d_grace = DAYS.get(box["connectivity"]) or (fleet_term(inv), int(box.get("grace_days") or 15))
    today = today_for(box)
    lease = {"v": 1, "box": box["id"], "issued": today.isoformat(), "expires": (expires or today + dt.timedelta(days=days or d_days)).isoformat(),
             "grace_days": d_grace if grace is None else grace, "ladder": (box["owner"] != "self") if ladder is None else ladder}
    # who to call: the provider block at the top of the inventory travels inside the signed lease,
    # so the notice on the box (and a lease handed over by hand) names the right person
    prov = inv.get("provider") or {}
    for k in ("name", "contact"):
        if prov.get(k):
            lease["provider" if k == "name" else k] = str(prov[k]).strip()
    return sign(lease)


def due(box: dict) -> tuple[dict | None, str, int]:
    """The stored lease of a box and its state today: (document or None, state, days left)."""
    doc = stored(box["id"])
    if not doc:
        return None, "none", 0
    st, left = lease_state(doc["lease"], today_for(box))
    return doc, st, left


def renew(box: dict, inv: dict, days: int | None, anyway: bool) -> tuple[str, bool]:
    """Renew one box's lease with the ladder and grace of the one it holds. The line says what
    happened; the flag whether a lease went out. A box the obligations block gets a line, not
    an exit, so a loop over the fleet goes on."""
    doc, st, left = due(box)
    if not doc:
        return f"{label(box)}: no lease issued yet (fleet lease issue {box['id']})", False
    try:
        new = issue(box, inv, days, int(doc["lease"]["grace_days"]), bool(doc["lease"]["ladder"]), anyway)
    except Blocked as e:
        return f"{label(box)}: NOT renewed, {str(e).split('does not meet its obligations: ', 1)[-1].splitlines()[0]}", False
    le = new["lease"]
    try:
        said = deliver(box, new).splitlines()[0]
    except Undelivered as e:
        log_action(f"lease renew {box['id']} NOT DELIVERED was={st}({left:+d}d)")
        return f"{label(box)}: NOT renewed, {e}", False
    log_action(f"lease renew {box['id']} was={st}({left:+d}d) expires={le['expires']} grace={le['grace_days']} ladder={le['ladder']} anyway={anyway}")
    return f"{label(box)}: renewed to {le['expires']} (was {st}, {left:+d} d); " + said, True


def renew_due(inv: dict, boxes: list[dict] | None = None, days: int | None = None, anyway: bool = False, ahead: bool = False) -> list[str]:
    """Renew every lease that is inside its notice or beyond (`fleet lease renew --all`). With
    `ahead` (the nightly check under `auto_renew: true` in the inventory), also every lease a
    third of whose term has run, so that a lease that renews itself never reaches its notice.
    One line per box touched."""
    out = []
    for b in boxes if boxes is not None else [x for x in sorted(inv["boxes"], key=lambda b: (b["canary_rank"], b["id"])) if not x.get("vm")]:
        doc, st, left = due(b)
        if doc and b.get("status") not in ("suspended", "offboarded") and (st != "valid" or (ahead and ahead_of_the_notice(b, doc, left))):
            out.append(renew(b, inv, days, anyway)[0])
    return out


def digest_lines(inv: dict) -> list[str]:
    """What the digest says about the leases: nothing while every lease is valid; otherwise one
    line naming the boxes inside their notice (with the days left) and the expired ones."""
    rows = []
    for b in sorted(inv["boxes"], key=lambda b: (b["canary_rank"], b["id"])):
        if b.get("vm"):                             # a practice box: renewed by its rehearsals, off between them
            continue
        doc, st, left = due(b)
        if doc and st != "valid":
            what = {"notice": f"ends {doc['lease']['expires']} ({left} d)", "restricted": f"EXPIRED {doc['lease']['expires']}, paused",
                    "readonly": f"EXPIRED {doc['lease']['expires']}, suspended"}[st]
            rows.append(f"{label(b)} {what}")
    if not rows:
        return []
    return [f"Leases: {'; '.join(rows)}" + ("" if inv.get("auto_renew") else " · fleet lease renew --all")]


def cmd_lease(a, inv):
    if a.action == "keygen":
        if LEASE_KEY.exists():
            sys.exit(f"fleet: {LEASE_KEY} exists; a new key invalidates every lease out there, so this refuses to replace it")
        LEASE_KEY.parent.mkdir(parents=True, exist_ok=True)
        for argv in (["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(LEASE_KEY)], ["openssl", "pkey", "-in", str(LEASE_KEY), "-pubout", "-out", str(pub_path())]):
            r = subprocess.run(argv, capture_output=True)
            if r.returncode:
                sys.exit(f"fleet: {argv[1]} failed: {r.stderr.decode(errors='replace')[-200:]}")
        os.chmod(LEASE_KEY, 0o600)
        print(f"signing key {LEASE_KEY} (0600; back it up with the control plane) and {pub_path()} (goes to every box)")
        return 0
    if a.action == "status":
        print(f"{'id':<8} {'alias':<17} {'issued':<11} {'expires':<11} {'grace':<6} {'ladder':<7} state")
        for b in sorted(inv["boxes"], key=lambda b: (b["canary_rank"], b["id"])):
            doc = stored(b["id"])
            if not doc:
                print(f"{b['id']:<8} {b['alias']:<17} {'-':<11} {'-':<11} {'-':<6} {'-':<7} no lease issued")
                continue
            le = doc["lease"]
            st, left = lease_state(le, today_for(b))
            print(f"{b['id']:<8} {b['alias']:<17} {le['issued']:<11} {le['expires']:<11} {le['grace_days']:<6} {str(le['ladder']).lower():<7} {st} ({left:+d} d)")
        return 0
    if a.action == "renew":
        if not a.ids and not a.all:
            sys.exit("fleet: name the box(es), or --all for every lease inside its notice or beyond")
        lines = ([renew(b, inv, a.days, a.anyway)[0] for b in select_boxes(inv, a.ids, False)] if a.ids
                 else renew_due(inv, None, a.days, a.anyway) or ["nothing due: every lease is valid (fleet lease status)"])
        practice = [b["id"] for b in inv["boxes"] if b.get("vm")] if not a.ids else []
        if practice:                              # said, so a passed-over lease is never read as a valid one
            lines.append(f"passed over: {', '.join(practice)} (a practice box: its rehearsal renews it while it is on, or name it)")
        print("\n".join(lines))
        return 1 if any("NOT renewed" in line for line in lines) else 0
    box = select_boxes(inv, [a.id], False)[0]
    if a.action == "show":
        doc = stored(box["id"])
        if not doc:
            sys.exit(f"fleet: no lease issued to {label(box)}")
        print(json.dumps(doc["lease"], indent=1))
        print(f"state today: {lease_state(doc['lease'], today_for(box))[0]}\npaste line: {handover_line(doc)}")
        return 0
    if a.action == "issue":
        doc = issue(box, inv, a.days, a.grace, None if a.ladder is None else a.ladder == "on", a.anyway)
        le = doc["lease"]
        print(f"lease for {label(box)}: {le['issued']} to {le['expires']}, grace {le['grace_days']} d, ladder {'on' if le['ladder'] else 'off'}")
        try:
            print(deliver(box, doc))
        except Undelivered as e:
            log_action(f"lease issue {box['id']} NOT DELIVERED expires={le['expires']}")
            sys.exit(f"fleet: {label(box)}: {e}")
        log_action(f"lease issue {box['id']} expires={le['expires']} grace={le['grace_days']} ladder={le['ladder']} anyway={a.anyway}")
        return 0
    if a.action == "revoke":
        grace = int(DAYS.get(box["connectivity"], (0, int(box.get("grace_days") or 15)))[1])
        doc = issue(box, inv, None, grace, None, True, expires=today_for(box) - dt.timedelta(days=grace + 1))
        try:
            said = deliver(box, doc)
        except Undelivered as e:
            log_action(f"lease revoke {box['id']} NOT DELIVERED reason={a.reason!r}")
            sys.exit(f"fleet: {label(box)}: " + ("the revocation did not reach the box, its lease is unchanged" if e.unchanged else "the revocation is not confirmed on the box") + f": {e}")
        log_action(f"lease revoke {box['id']} reason={a.reason!r}")
        print(f"lease for {label(box)} revoked (expired, past its grace: the ladder's last step applies at once). Reason: {a.reason or '-'}")
        print(said)
        print(f"Undo: fleet lease issue {box['id']} --anyway")
        return 0
    if a.action == "daycode":
        # The emergency code read over the phone: the box checks it offline against the secret
        # `deploy` gave it, for the day it was made (and the day after, for a call that crosses
        # midnight). On the box: fleet-agent lease --unlock CODE. The ladder lifts until the next
        # day's run; it is not a renewal.
        day = dt.date.fromisoformat(a.date) if a.date else today_for(box)
        code = daycode(code_secret(box["id"]), box["id"], day)
        log_action(f"lease daycode {box['id']} day={day}")
        print(f"day code for {label(box)}, {day}: {code[:4]} {code[4:]}")
        print(f"On the box: fleet-agent lease --unlock {code}   (valid that day; the ladder lifts until the next daily run; renew the lease for good)")
        return 0
    if a.action == "deploy":
        if box["mode"] == "push":
            sys.exit(f"fleet: offline box: install the agent on site (fleet deploy-agent over the LAN), carry {codes_dir() / (box['id'] + '.code')} to {BOX_CODE} (0600), and hand the lease over")
        if not pub_path().exists():
            sys.exit("fleet: no key yet: fleet lease keygen")
        from .deploy import install_by_role, role_for
        has_role, _lease, reports = role_for(box, getattr(a, "by_role", False))
        if has_role:                              # the IIAB way: the box's role installs what this command sets
            if not (box.get("local") and str(pub_path()) == BOX_PUB):
                scp_to(box, pub_path(), BOX_PUB, "0644")
            code_secret(box["id"])
            scp_to(box, codes_dir() / f"{box['id']}.code", BOX_CODE, "0600")
            rc, out = install_by_role(box, reports, True)
            if rc == 0:
                rc, said = run_on(box, "/usr/local/sbin/fleet-agent lease", timeout=120)
                out += "\n" + said
            log_action(f"lease deploy {box['id']} by=role rc={rc}")
            print(out.strip()[-400:])
            if rc == 0:
                print(f"Check: fleet lease status; the box re-reads its lease daily (fleet-lease.timer). Next: fleet lease issue {box['id']}")
            return 0 if rc == 0 else 1
        units = config.SCRIPTS / "fleet-units"
        scp_to(box, config.SCRIPTS / "fleet-agent", "/usr/local/sbin/fleet-agent")
        scp_to(box, config.SCRIPTS / "fleet-probe", "/usr/local/sbin/fleet-probe")
        if not (box.get("local") and str(pub_path()) == BOX_PUB):   # the hub itself: the key already sits where the agent reads it
            scp_to(box, pub_path(), BOX_PUB, "0644")
        code_secret(box["id"])                                       # made once, kept with the signing key
        scp_to(box, codes_dir() / f"{box['id']}.code", BOX_CODE, "0600")
        wanted, timers = ["fleet-lease.service", "fleet-lease.timer"], "fleet-lease.timer"
        # the agent's configuration says what the box carries, so the agent never guesses its platform
        # from a path; on a box without a bench it also names what the nightly copy takes
        from .deploy import agent_conf_text
        tmp = config.STATE / f"agent-{box['id']}.conf"
        config.write_private(tmp, agent_conf_text(box))
        scp_to(box, tmp, "/etc/iiab/fleet-agent.conf", "0600")
        tmp.unlink(missing_ok=True)
        if not is_frappe(box):
            wanted += ["fleet-agent-backup.service", "fleet-agent-backup.timer"]
            timers += " fleet-agent-backup.timer"
        for u in wanted:
            scp_to(box, units / u, f"/etc/systemd/system/{u}", "0644")
        rc, out = run_on(box, f"mkdir -p /var/lib/fleet && systemctl daemon-reload && systemctl enable --now {timers} && /usr/local/sbin/fleet-agent lease", timeout=120)
        log_action(f"lease deploy {box['id']} rc={rc}")
        print(out.strip()[-400:])
        if rc == 0:
            print(f"Check: fleet lease status; the box re-reads its lease daily (fleet-lease.timer). Next: fleet lease issue {box['id']}")
        return 0 if rc == 0 else 1
    sys.exit(f"fleet: unknown lease action {a.action}")
