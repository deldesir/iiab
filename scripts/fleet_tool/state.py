"""The check history under /var/lib/fleet/checks/<id>/."""
from __future__ import annotations

import json
import os

from .config import KEEP_CHECKS, STATE


def write_check(res: dict) -> None:
    d = STATE / "checks" / res["id"]
    d.mkdir(parents=True, exist_ok=True)
    stamp = res["checked_at"].replace(":", "").replace("-", "")
    for name in (f"{stamp}.json", "latest.json"):          # whole or not at all: a file cut short would read as "no last check"
        tmp = d / (name + ".tmp")
        tmp.write_text(json.dumps(res, indent=1))
        os.replace(tmp, d / name)
    for p in sorted(p for p in d.glob("*.json") if p.name != "latest.json")[:-KEEP_CHECKS]:
        p.unlink()


def latest_check(box_id: str) -> dict | None:
    """The last check written for one box. When the newest file cannot be read, the one before
    it: what a check carries from "the last check" (a debt) must not vanish with one bad file."""
    d = STATE / "checks" / box_id
    dated = sorted((p for p in d.glob("*.json") if p.name != "latest.json"), reverse=True) if d.is_dir() else []
    for p in [d / "latest.json", *dated]:
        try:
            return json.loads(p.read_text())
        except (OSError, ValueError):
            continue
    return None


def latest_checks(inv: dict) -> dict[str, dict]:
    out = {}
    for b in inv["boxes"]:
        p = STATE / "checks" / b["id"] / "latest.json"
        if p.exists():
            out[b["id"]] = json.loads(p.read_text())
    return out
