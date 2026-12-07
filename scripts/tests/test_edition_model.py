"""The editions as sequences. A simulated fleet of boxes without a bench, each running the real
edition-run.sh on a git checkout of its own (with the lab's fake runrole and systemctl), reached by the
hub's real code through a simulated transport that answers from the boxes' true state. Random steps:
editions published and patched, rollouts, checks, rollbacks from the hub and on site, resumes,
failures one way or both, power cuts, units turned off, a box unreachable. After every step, the
rules a fleet must keep:

  R1  a paused box never moves forward unless the move names its pause's own ID
  R2  every unit enabled and running before a move is so after it, unless the move stopped half way
  R3  with no move under way, a box's stamp names the commit its checkout stands at (none: its first)
  R4  no box stands on a commit that is not an edition's cut or patch, or the one it was installed at
  R5  a way back that ends, and a failed move that returns, leave a pause; a move forward removes it
  R6  every rollback returns a box exactly to where its last move found it
  R7  in one rollout, no box after a canary in trouble (failed, paused, stopped half way, unreachable)
      is moved
  R8  an offline box's agent lifts a pause only when the fleet site carries that pause's own ID as its
      resume, or the pause is the hub's own and the site no longer carries it, or a person resumed it on
      the box
  R9  a move that ends runs every role the box carries that changed on the way, at the commit it moved
      to, and its verdict names only roles that ran; a stage is never run
  R10 a run never installs a role the box never installed, and never changes the install's STAGE
  R11 after a rollout, every box the hub moves that had no fault planted and stood before any box in
      trouble (as it stands, whatever the hub's last check said) is on its target: its line's head, or
      its own edition's newest patch when its line has none (the long line before its first promotion)
  R12 an agent never moves a box the hub reaches; once the box is offline, an agent run moves it on
      whenever it stands short of its target and nothing holds it
  R13 a way back with no fault planted, on a box with a move to return from, ends
  R14 an offline box's agent writes the pause the hub put on it (fleet edition pause, carried by the
      fleet site) when no pause stands on the box or the one that stands was resumed, and takes nothing
      while it stands

Each box runs its checkout's own runrole, as a real box does: the install's commit carries one that does
not read RUNROLE_EXTRA_VARS yet, and every role run passes 0-init's check (no X_install False with
X_enabled True); box-102 enables the role it never installed, as IIAB's profiles do.

The boxes differ: every one carries hardening, which records itself; banner, which writes no installed line,
comes later and runs nowhere; box-102's
settings ask for a role it never installed (nextcloud_install: True), which the stage would install;
box-103 follows the long line, where nothing is published; the editions carry a content set that no box
holds. With FLEET_OPS_CHECKOUT pointing at a checkout of the fleet site app, the last box starts
reachable, with the agent configuration a deploy writes for a reachable box, and goes offline on the
way: its real agent asks the real fleet site (on the pretend site) for its next step, and the hub's
push, check and resume reach the site the same way.

EDITION_MODEL_STEPS and EDITION_MODEL_SEEDS (comma separated) run it longer: the default is short
enough for the suite."""
import datetime as dt
import os
import random
import re
import subprocess
from pathlib import Path

import pytest

from conftest import BENCH_LESS_SERVICE, CATALOG, IIAB_PROBE, INVENTORY, Fake
from fleet_tool import cli, config, editions, transport
from test_edition_run import GIT, OFF_LINES, SCRIPT, SYSTEMCTL_FAKE, _commit, _git

STEPS = int(os.environ.get("EDITION_MODEL_STEPS", "30"))


def _noexec_root() -> Path | None:
    """A fresh directory on a filesystem mounted noexec (here /run), as a box's /tmp may be; removed at exit."""
    import atexit
    import shutil
    try:
        opts = subprocess.run(["findmnt", "-no", "OPTIONS", "/run"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if "noexec" not in opts.strip().split(",") or not os.access("/run", os.W_OK):
        return None
    d = Path("/run") / f"edition-model-{os.getpid()}"
    d.mkdir(exist_ok=True)
    atexit.register(shutil.rmtree, d, True)
    return d


NOEXEC = _noexec_root()
FLEET_OPS = Path(os.environ["FLEET_OPS_CHECKOUT"]) if os.environ.get("FLEET_OPS_CHECKOUT") else None
SEEDS = [int(s) for s in os.environ.get("EDITION_MODEL_SEEDS", "1,2").split(",") if s.strip()]
MARKERS = tuple(editions.MARKERS.split("|"))
HEX12 = re.compile(r"[0-9a-f]{12}")
# The box's runrole is its checkout's own, as on a real box (RUNROLE=./runrole), committed with the fork.
# What it does, as IIAB's does: 0-init's check before every role (no X_install False with X_enabled True,
# the settings then the extra vars); a stage records its number as the install's STAGE and includes every
# role its list names whose X_install is True, installing those not installed.
RUNROLE = r"""#!/bin/bash
flag=""; [ "$1" = --reinstall ] && { flag="$1 "; shift; }
ARGS="--extra-vars {\"skip_role_on_error\":False,"
echo "$flag$1 $(git rev-parse --short HEAD)" >> "$SIM_CALLS"
[ -d "roles/$1" ] || exit 2
for v in $(sed -n 's/^\([a-z0-9_]*\)_enabled: True$/\1/p' "$LOCAL_VARS"); do
  inst=False; grep -q "^${v}_install: True" "$LOCAL_VARS" && inst=True
  [[ "$ARGS" == *"\"${v}_install\":False"* ]] && inst=False
  en=True; [[ "$ARGS" == *"\"${v}_enabled\":False"* ]] && en=False
  if [ "$inst" = False ] && [ "$en" = True ]; then echo "DISALLOWED: ${v}_install False with ${v}_enabled True" >> "$SIM_CALLS.0-init"; exit 2; fi
done
for f in $FAIL_ROLES; do [ "$f" = "$1" ] || [ "$f" = "$1@$(git rev-parse --short HEAD)" ] && exit 2; done
case "$1" in [0-9]-*) ;; *)
  v=${1//-/_}
  if grep -rqE "iiab_state_file|iiab_state[.]yml" "roles/$1/" 2>/dev/null && ! grep -q "^${v}_installed: True" "$SIM_ETC/iiab_state.yml"; then
    echo "${v}_installed: True" >> "$SIM_ETC/iiab_state.yml"; echo "$1(installed-by-its-run) $(git rev-parse --short HEAD)" >> "$SIM_CALLS"
  fi ;;
esac
case "$1" in [0-9]-*)
  sed -i "s/^STAGE=.*/STAGE=${1%%-*}/" "$SIM_ETC/iiab.env"
  for r in $(awk '/include_role:[[:space:]]*$/ { w = 1; next } w && /^[[:space:]]+name:/ { print $2; w = 0 }' "roles/$1/tasks/main.yml"); do
    v=${r//-/_}
    grep -q "^${v}_install: True" "$LOCAL_VARS" || continue
    [[ "$ARGS" == *"\"${v}_install\":False"* ]] && continue
    grep -q "^${v}_installed: True" "$SIM_ETC/iiab_state.yml" && continue
    echo "${v}_installed: True" >> "$SIM_ETC/iiab_state.yml"; echo "$r(installed-by-the-stage) $(git rev-parse --short HEAD)" >> "$SIM_CALLS"
  done ;;
esac
"""
SIM_OFF = OFF_LINES.replace("@UNITS@", "$SIM_UNITS").replace("@ETC@", "$SIM_ETC")


def runrole_text() -> str:
    return RUNROLE + SIM_OFF + "exit 0\n"


def edition_lists(changed: list[str]) -> tuple[list[str], list[str]]:
    """The editor's word on the roles that changed, as the hub's cut and patch allow it: a stage left (a move never runs
    one), a role that writes no installed line left (no box records it), the others run where installed."""
    run = [r for r in changed if not re.match(r"\d-", r) and r not in UNRECORDED]
    return run, [r for r in changed if re.match(r"\d-", r) or r in UNRECORDED]


RECORDING = ("kiwix", "kolibri", "nginx", "nextcloud", "hardening")   # roles that write their installed line, as IIAB's do
UNRECORDED = ("banner",)                                   # a role that writes no installed line (comes later): no box records it
STAGE = "3-base-server"


def commit_files(seed: Path, files: dict, msg: str) -> str:
    """A commit on the fork, runrole executable as the fork has it."""
    for rel, text in files.items():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_text(text)
    if (seed / "runrole").exists():
        (seed / "runrole").chmod(0o755)
    return _commit(seed, {}, msg)


def role_text(role: str, tick: int) -> str:
    """A role's file at one commit: a stage lists the roles it includes; an IIAB role writes its installed line."""
    if role == STAGE:
        return "".join(f"- name: {r.upper()}\n  include_role:\n    name: {r}\n  when: {r}_install\n" for r in ("kiwix", "kolibri", "nextcloud")) + f"# {tick}\n"
    if role == "social-code":                     # records itself by the state file's path, as the fork's does
        return f"social-code: {tick}\n- lineinfile:\n    path: /etc/iiab/iiab_state.yml\n    line: 'social_code_installed: True'\n"
    return f"{role}: {tick}\n" + ("- lineinfile:\n    path: '{{ iiab_state_file }}'\n" + f"    line: '{role}_installed: True'\n" if role in RECORDING else "")


class SimBox:
    """One box: a checkout of the shared origin, its /etc/iiab files, its units, its log."""

    def __init__(self, root: Path, origin: Path, c0: str, n: int):
        self.id, self.host, self.rank = f"box-1{n:02d}", f"sim{n}.example.test", 10 + n
        self.dir = root / self.id
        self.co, self.etc, self.units = self.dir / "iiab", self.dir / "etc", self.dir / "units"
        for d in (self.etc, self.units, self.dir / "in"):
            d.mkdir(parents=True)
        subprocess.run([*GIT, "clone", "-q", str(origin), str(self.co)], check=True)
        _git(self.co, "reset", "-q", "--hard", c0)
        (self.etc / "iiab.env").write_text("IIAB_RELEASE=8.3\nOS_VER=ubuntu-2404\nSTAGE=9\n")
        (self.etc / "iiab_state.yml").write_text("kiwix_installed: True\nkolibri_installed: True\nhardening_installed: True\n")
        # box-102's settings ask for nextcloud, which it never installed (its install failed, or was never run)
        (self.etc / "local_vars.yml").write_text("kiwix_install: True\nkolibri_install: True\n" + ("nextcloud_install: True\nnextcloud_enabled: True\n" if n == 2 else ""))
        (self.etc / "iiab.ini").write_text("[mysql]\nmysql_enabled = True\n[kiwix]\nkiwix_enabled = True\n")
        for u in ("mariadb.service", "kiwix-serve.service", "backup.timer"):
            (self.units / u).write_text("enabled running\n")
        sc = self.dir / "systemctl"
        sc.write_text(SYSTEMCTL_FAKE.replace("@UNITS@", str(self.units)))
        sc.chmod(0o755)
        self.stamp, self.log = self.etc / "fleet-edition", self.dir / "edition-run.log"
        self.inject: dict = {}                    # a fault planted: kept until a run runs a role
        self.commits = lambda: set()              # every edition commit, read when a fault going forward is planted in a run
        self.reachable = True
        self.ran_roles = 0
        self.installed = c0                       # the commit it was installed at: where it stands on no edition
        self.rest_stage = self.stage()            # the install's STAGE, which no move changes
        self.tmp = NOEXEC / self.id if NOEXEC else self.dir / "tmp"   # its temporary directory: noexec where this machine has one
        self.tmp.mkdir(parents=True, exist_ok=True)

    # what is true on the box
    def head(self) -> str:
        return _git(self.co, "rev-parse", "HEAD")

    def _kv(self, p: Path) -> dict | None:
        if not p.exists():
            return None
        out: dict = {}
        for line in p.read_text().splitlines():
            k, sep, v = line.partition("=")
            if sep and k not in out:
                out[k] = v
        return out

    def stamped(self) -> dict | None:
        return self._kv(self.stamp)

    def hold(self) -> dict | None:
        return self._kv(Path(str(self.stamp) + ".hold"))

    def pause(self) -> str:
        h = self.hold()
        return "" if h is None else (h.get("ID", "") if HEX12.fullmatch(h.get("ID", "")) else "held")

    def moving(self) -> bool:
        return Path(str(self.stamp) + ".moving").exists()

    def on(self) -> set[str]:
        return {p.name for p in self.units.iterdir() if p.read_text().split() == ["enabled", "running"]}

    def loglines(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def installed_roles(self) -> set[str]:
        return {ln.split("_installed:")[0] for ln in (self.etc / "iiab_state.yml").read_text().splitlines() if re.match(r"\w+_installed:\s*True", ln)}

    def stage(self) -> str:
        return next((ln[6:] for ln in (self.etc / "iiab.env").read_text().splitlines() if ln.startswith("STAGE=")), "")

    def calls(self) -> list[str]:
        p = self.dir / "calls"
        return p.read_text().splitlines() if p.exists() else []

    def carries(self) -> set[str]:
        """What the box truly carries: the roles its state file records."""
        return self.installed_roles()

    def probe(self) -> str:
        s, h = self.stamped() or {}, self.pause()
        kv = {"iiab_edition": s.get("EDITION", ""), "edition_line": s.get("LINE", ""), "edition_until": s.get("UNTIL", ""),
              "edition_commit": s.get("COMMIT", ""), "edition_moving": "1" if self.moving() else "", "edition_hold": h, "iiab_commit": self.head()}
        out = IIAB_PROBE[1]
        for k, v in kv.items():
            out = out.replace(f"\n{k}=\n", f"\n{k}={v}\n", 1) if f"\n{k}=\n" in out else out
        return out

    def run(self, mode: str, manifest: Path | None = None, resume: str | None = None) -> str:
        """The real script, as systemd-run would start it; the rules on the box are checked around it."""
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(self.dir), "MODE": mode, "CHECKOUT": str(self.co), "STAMP": str(self.stamp),
               "IIAB_ENV": str(self.etc / "iiab.env"), "IIAB_STATE": str(self.etc / "iiab_state.yml"), "RUNROLE": "./runrole", "SIM_CALLS": str(self.dir / "calls"), "SIM_ETC": str(self.etc), "SIM_UNITS": str(self.units),
               "LOG": str(self.log), "LOCK": str(self.dir / "release.lock"), "ROOT_FLOOR_GB": "0", "SYSTEMCTL": str(self.dir / "systemctl"),
               "IIAB_INI": str(self.etc / "iiab.ini"), "LOCAL_VARS": str(self.etc / "local_vars.yml"), "TMPDIR": str(self.tmp),
               "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "advice.detachedHead", "GIT_CONFIG_VALUE_0": "false"}
        planted = dict(self.inject)
        if planted.pop("FAIL_FORWARD_FROM", None) is not None:   # fails under every commit but the one it stands on: the way back works
            here = self.head()
            planted["FAIL_ROLES"] = " ".join(f"{r}@{c[:7]}" for c in self.commits() if c != here for r in ("kiwix", "kolibri"))
        env.update(planted)
        calls = self.dir / "calls"
        ran_before = len(calls.read_text().splitlines()) if calls.exists() else 0
        if manifest:
            env["MANIFEST"] = str(manifest)
        if resume:
            env["RESUME"] = resume
        before = dict(head=self.head(), stamp=self.stamped(), hold=self.hold(), pause=self.pause(), moving=self.moving(), on=self.on(),
                      installed=self.installed_roles(), stage=self.stage(), carries=self.carries(),
                      returnable=self.moving() or any(Path(str(self.stamp) + ".history").glob("[0-9]*")),
                      faulty=any(k in planted for k in ("FAIL_ROLES", "KILL_AT")) or "FAIL_FORWARD_FROM" in self.inject)
        n = len(self.loglines())
        subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=120)
        lines = self.loglines()[n:]
        if (len(calls.read_text().splitlines()) if calls.exists() else 0) > ran_before:
            self.inject = {}                      # a role ran: the fault has had its chance
            self.ran_roles += 1
        marked = [ln for ln in lines if ln.startswith(MARKERS)]
        verdict = marked[-1] if marked else ""
        after = dict(head=self.head(), stamp=self.stamped(), pause=self.pause(), moving=self.moving(), on=self.on(),
                     installed=self.installed_roles(), stage=self.stage(), calls=self.calls()[ran_before:])
        self.rules_of_a_run(mode, resume, before, after, verdict)
        return verdict

    def rules_of_a_run(self, mode, resume, before, after, verdict):
        tag = f"{self.id} {mode} (resume {resume or '-'}): {verdict!r}"
        if mode == "rollback" and before["returnable"] and not before["faulty"]:
            assert verdict.startswith("EDITION-ROLLBACK-OK"), f"R13 a way back with no fault planted did not end; {tag}"
        assert after["installed"] <= before["installed"], f"R10 installed what the box never had: {sorted(after['installed'] - before['installed'])}; {tag}"
        if not after["moving"] and verdict:     # at rest, the install's own STAGE (a cut move may have left another; its way back puts it back)
            assert after["stage"] == self.rest_stage, f"R10 the install's STAGE is {after['stage']} at rest, not {self.rest_stage}; {tag}"
        if mode == "upgrade" and verdict.startswith("EDITION-OK") and after["head"] != before["head"]:
            out = subprocess.run([*GIT, "-C", str(self.co), "diff", "--name-only", before["head"], after["head"], "--", "roles/"],
                                 capture_output=True, text=True, check=True).stdout.split()
            changed = {p.split("/")[1] for p in out}
            ran = set()
            for ln in after["calls"]:
                t = ln.split()
                if t and t[-1] == after["head"][:7]:
                    ran.add(t[1] if t[0] == "--reinstall" else t[0])
            missed = sorted((changed & before["carries"]) - ran)
            assert not missed, f"R9 the move changed {missed}, which the box carries, and never ran them at {after['head'][:7]}; {tag}"
            said = set(verdict.split("roles run: ", 1)[1].split()) - {"none"} if "roles run: " in verdict else set()
            assert said <= ran, f"R9 the verdict says {sorted(said - ran)} ran, which did not run at {after['head'][:7]}; {tag}"
        if mode in ("preflight", "upgrade") and before["hold"] is not None and not (before["pause"] != "held" and resume == before["pause"]):
            assert verdict.startswith("EDITION-FAILED") and "nothing was touched" in verdict, f"R1 {tag}"   # refused before anything moved
            assert (after["head"], after["stamp"]) == (before["head"], before["stamp"]), f"R1 moved while paused: {tag}"
        if not after["moving"] and verdict:
            assert before["on"] <= after["on"], f"R2 units left off: {sorted(before['on'] - after['on'])}; {tag}"
        if mode == "rollback" and verdict.startswith("EDITION-ROLLBACK-OK"):
            assert HEX12.fullmatch(after["pause"] or ""), f"R5 no pause after a way back: {tag}"
        if mode == "upgrade" and verdict.endswith("and paused"):
            assert HEX12.fullmatch(after["pause"] or "") and not after["moving"], f"R5 no pause after a failed move that returned: {tag}"
        if mode == "upgrade" and verdict.startswith("EDITION-OK"):
            assert after["pause"] == "", f"R5 a pause left after a move forward: {tag}"


class SimTransport(Fake):
    """The hub's transport, answered by the simulated boxes: their probe, their log, their pause, and
    the real script run when the hub starts one."""

    def __init__(self, boxes: list[SimBox], seed_repo: Path):
        super().__init__({b.host: {"run": {}, "http": {f"https://{b.host}/kiwix/": "200"}, "tls": 90} for b in boxes})
        self.by_host = {b.host: b for b in boxes}
        self.seed_repo = seed_repo
        self.files: dict = {}
        self.runs: list[tuple] = []

    def _box(self, box) -> SimBox:
        return self.by_host[box["host"]]

    def run_on(self, box, cmd, timeout=120):
        b = self._box(box)
        self.calls.append(("run_on", box["id"], cmd))
        if not b.reachable:
            return 255, "ssh: connect to host: No route to host"
        if "targets=" in cmd:
            return 0, b.probe()
        if cmd.strip() == "date +%F":
            return 0, f"{dt.date.today():%Y-%m-%d}"
        if cmd.startswith("wc -l <"):
            return 0, str(len(b.loglines()))
        if "systemd-run" in cmd and "/root/edition-run.sh" in cmd:
            env = dict(re.findall(r"--setenv=(\w+)=(\S+)", cmd))
            manifest = self.files.get((b.id, "/root/edition.manifest.new")) if "MANIFEST" in env else None
            verdict = b.run(env["MODE"], manifest, env.get("RESUME"))
            self.runs.append((b.id, env["MODE"], env.get("RESUME"), verdict))
            return 0, ""
        if cmd.startswith("tail -n +"):
            lines = b.loglines()[int(re.match(r"tail -n \+(\d+)", cmd).group(1)) - 1:]
            marked = [ln for ln in lines if ln.startswith(MARKERS)]
            return 0, "\n".join(([marked[-1]] if marked else []) + ([lines[-1]] if lines else []))
        if "fleet-edition.hold ]; then id=" in cmd:
            return 0, f"pause={b.pause()}\n" if b.hold() is not None else "pause=\n"
        if cmd.startswith("sed -n") and "fleet-edition.hold 2>/dev/null" in cmd:
            return 0, (b.pause() + "\n") if HEX12.fullmatch(b.pause() or "") else ""
        if "fleet-edition.hold; if [ -e" in cmd:        # fleet edition pause on a box the hub reaches (a move runs whole here: the lock is free)
            pid = re.search(r"printf [^;]*? ([0-9a-f]{12}) ", cmd).group(1)
            resumed = next((x for x in re.findall(r"[0-9a-f]{12}", cmd) if x != pid), None)
            if b.hold() is not None and (b.hold() or {}).get("ID", "") != resumed:
                return 0, f"already={(b.hold() or {}).get('ID', '')}\n"
            Path(str(b.stamp) + ".hold").write_text(f"ID={pid}\nSINCE=2026-12-06T00:00:00Z\nWHY=paused from the hub\n")
            return 0, "written=yes\n"
        if "rm -f /etc/iiab/fleet-edition.hold" in cmd:
            m = re.search(r"\]\s*=\s*([0-9a-f]{12})\s*\]", cmd) or re.search(r"= ([0-9a-f]{12}) \]", cmd)
            if m and b.pause() == m.group(1):
                Path(str(b.stamp) + ".hold").unlink()
            return 0, ""
        if cmd.startswith("for p in"):
            return 0, ""
        return 1, f"sim: no answer for {cmd[:80]}"

    def scp_to(self, box, src, dest, mode="0755"):
        b = self._box(box)
        if not b.reachable:
            raise subprocess.CalledProcessError(255, ["scp", str(src), dest])
        self.calls.append(("scp_to", box["id"], str(src), dest, mode))
        p = b.dir / "in" / Path(dest).name
        p.write_text(Path(src).read_text())
        self.files[(b.id, dest)] = p

    def run_local(self, argv):
        self.calls.append(("run_local", list(argv)))
        r = subprocess.run(list(argv), capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout, r.stderr


class Fleet:
    """The fleet as the hub and the boxes see it, with the model the rules compare against."""

    def __init__(self, root: Path, scratch: Path, monkeypatch, n: int = 4, offline: bool = False):
        self.root, self.scratch = root, scratch
        self.origin, self.seed = root / "origin.git", root / "seed"
        subprocess.run([*GIT, "init", "-q", "--bare", str(self.origin)], check=True)
        subprocess.run([*GIT, "init", "-q", str(self.seed)], check=True)
        _git(self.seed, "remote", "add", "origin", str(self.origin))
        self.c0 = commit_files(self.seed, {"runrole": runrole_text(), **{f"roles/{r}/tasks/main.yml": role_text(r, 0) for r in (*RECORDING, "social-code", STAGE)},
                                      "vars/default_vars.yml": "kiwix_port: 3000\n"}, "c0")
        # the content set the editions carry: one file no box holds any version of, larger than any disk
        # (not part of a box's library: never weighed), and a newer version of one every box holds
        self.library = root / "library"
        (self.library / "ted").mkdir(parents=True)
        (self.library / "ted" / "ted_en_global_2025-01.zim").write_text("old\n")
        self.content = (f"content.{self.library}/wikipedia/wikipedia_en_all_maxi_2026-10.zim=2026-10-01 {10 ** 15}\n"
                        f"content.{self.library}/ted/ted_en_global_2026-10.zim=2026-10-01 1000\n")
        self.boxes = [SimBox(root, self.origin, self.c0, i + 1) for i in range(n)]
        for b in self.boxes:
            b.commits = lambda: set(self.allowed)
        self.tick, self.month = 0, 0
        self.allowed = {self.c0}
        self.model = {b.id: {"stack": [], "pending": None} for b in self.boxes}
        head = INVENTORY.split("boxes:")[0]
        boxes = "".join(f"""  - id: {b.id}
    alias: sim{i + 1}
    host: {b.host}
    business: A simulated school
    role: customer
    owner: customer
    platform: iiab
    connectivity: public
    canary_rank: {b.rank}
    services: [library]
""" + ("    edition_line: long\n" if b is self.boxes[2] else "") for i, b in enumerate(self.boxes))
        self.long = self.boxes[2]
        self.gone = False                         # the last box has gone offline
        (scratch / "fleet.yml").write_text(head + "boxes:\n" + boxes)
        (scratch / "catalog.yml").write_text(CATALOG + BENCH_LESS_SERVICE)
        self.t = SimTransport(self.boxes, self.seed)
        monkeypatch.setattr(transport, "backend", self.t)
        monkeypatch.setattr(editions, "IIAB_CHECKOUT", str(self.seed))
        self.offline = self.boxes[-1] if offline else None
        if offline:
            self._the_site(monkeypatch)
        clock = [1_800_000_000.0]                 # the hub's clock: each sleep moves it on (a run cut short times out in two hours of it)
        monkeypatch.setattr(editions, "time", type("Clock", (), {"time": staticmethod(lambda: clock[0]),
                                                                 "sleep": staticmethod(lambda s: clock.__setitem__(0, clock[0] + s))}))

    def _the_site(self, monkeypatch):
        """The fleet site (the real app on the pretend site), the offline box's real agent, and the
        hub's push, check and resume reaching them."""
        import hashlib
        import importlib
        import sys
        from fleet_tool import checks, site
        from test_fleet_tool import _agent
        monkeypatch.syspath_prepend(str(FLEET_OPS))
        for k in ("frappe", "frappe.utils", "frappe.utils.password", "fleet_ops.api", "fleet_ops.tests.pretend_site"):
            monkeypatch.delitem(sys.modules, k, raising=False)
        pretend = importlib.import_module("fleet_ops.tests.pretend_site")
        b = self.offline
        self.site = pretend.Site([{"box_id": b.id, "alias": "offline", "role": "Customer", "owner_type": "Customer", "status": "Active",
                                   "platform": "IIAB", "edition_line": "Current", "connectivity": "Public",
                                   "agent_token_hash": hashlib.sha256(b"tok").hexdigest()}],
                                 dt.datetime(2026, 12, 6, 12, 0))
        pretend.install(self.site)
        u = sys.modules["frappe.utils"]
        u.nowdate, u.cint, u.flt = (lambda: "2026-12-06"), (lambda v: int(v or 0)), (lambda v: float(v or 0))
        self.api = importlib.import_module("fleet_ops.api")
        self.Row = pretend.Row

        def push(inv, quiet=False):               # fleet push: the hub's editions and the box's words, on the site
            heads = inv.get("editions") or {}
            for p in config.RELEASES.glob("edition-*.manifest"):
                self.site.tables["Fleet Release"][p.stem] = self.Row(name=p.stem, release=p.stem, kind="Edition", manifest_text=p.read_text(),
                                                                     head_of=" ".join(k for k, v in sorted(heads.items()) if v == p.stem))
            row = self.site.tables["Managed Box"][b.id]
            mine = next(x for x in inv["boxes"] if x["id"] == b.id)
            row["edition_resume"], row["edition_line"] = mine.get("edition_resume") or "", "Current"
            row["edition_pause"] = mine.get("edition_pause") or ""
            row["connectivity"] = (mine.get("connectivity") or "public").capitalize()
            return 0
        self.push = push
        monkeypatch.setattr(site, "push", push)
        # an offline box's report is its agent's, sent to the site; the hub reaches the others itself
        report = lambda box: ({"checked_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),   # noqa: E731
                               "raw": checks.parse_probe(self.by_id(box["id"]).probe(), [])}
                              if self.by_id(box["id"]).reachable or (self.gone and box["id"] == b.id) else {"error": "unreachable"})
        monkeypatch.setattr(site, "latest_report", report)
        monkeypatch.setattr(checks, "latest_report", report)
        a = self.agent = _agent()
        root = b.dir / "root"
        root.mkdir()
        for k, v in {"STATE": b.dir / "agent-state", "EDITION_STAMP": b.stamp, "EDITION_RUN": root / "edition-run.sh",
                     "EDITION_MANIFEST": root / "edition.manifest", "IIAB_CHECKOUT": b.co, "RELEASE_LOCK": b.dir / "release.lock"}.items():
            monkeypatch.setattr(a, k, v)
        (root / "edition-run.sh").write_text(SCRIPT.read_text())
        monkeypatch.setattr(a, "report", lambda c: 0)
        monkeypatch.setattr(a, "post_json", lambda url, body, timeout=60: {"message": self.api.current_manifest(**body)})
        real_run = subprocess.run

        def run(argv, *args, **kw):              # systemd-run: the move in the simulated box, its lines in the agent's log
            if isinstance(argv, (list, tuple)) and argv and argv[0] == "systemd-run":
                env = dict(x[len("--setenv="):].split("=", 1) for x in argv if x.startswith("--setenv="))
                n = len(b.loglines())
                b.run(env["MODE"], Path(env["MANIFEST"]) if env.get("MANIFEST") else None)
                with open(env["LOG"], "a") as fh:
                    fh.write("".join(f"{ln}\n" for ln in b.loglines()[n:]))
                return subprocess.CompletedProcess(argv, 0, "", "")
            return real_run(argv, *args, **kw)
        monkeypatch.setattr(a.subprocess, "run", run)
        # the configuration a deploy writes for this box while the hub reaches it, kept on the box when it goes offline
        self.conf = {"PLATFORM": "iiab", "EDITION_BY_AGENT": "", "FLEET_HUB_URL": "https://hub.example.test", "FLEET_BOX_ID": b.id,
                     "FLEET_AGENT_TOKEN": "tok", "MAINTENANCE_WINDOW": ""}

    def by_id(self, bid: str) -> SimBox:
        return next(x for x in self.boxes if x.id == bid)

    def agent_tick(self) -> str:
        """One run of the offline box's upgrade timer, the site pushed first as the hub's night does; R8 after it."""
        b = self.offline
        self.push(config.load_inventory())
        word = self.site.tables["Managed Box"][b.id].get("edition_resume") or ""
        asked = self.site.tables["Managed Box"][b.id].get("edition_pause") or ""
        before = b.pause()
        pos, target = self.position(b), self.target(b)
        hubs = bool(HEX12.fullmatch(before or "")) and (b.hold() or {}).get("WHY") == "paused from the hub"
        hub_lifted = hubs and before != asked             # the hub's own pause, which the site no longer carries: lifted by this run
        hub_pause = bool(asked) and asked != word and (not before or before == word or hub_lifted)   # the hub's pause, written by this run
        free = (not b.moving() and not self.faulty(b) and bool((b.stamped() or {}).get("EDITION")) and not hub_pause
                and (not before or (before != "held" and word == before) or hub_lifted))
        import contextlib
        import io
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            rc = self.agent.upgrade(self.conf)
        after = b.pause()
        if before and HEX12.fullmatch(before) and after != before:
            assert word == before or hub_lifted, f"R8 {b.id}: its agent lifted pause {before} with the site's word {word or 'none'}"
        if before == "held":
            assert after == "held", f"R8 {b.id}: its agent lifted a pause without an ID"
        if hub_pause:
            assert after == asked and self.position(b) == pos, f"R14 {b.id}: the hub's pause {asked} on the site, the box's after its agent's run: {after or 'none'}"
        told = " / ".join(said.getvalue().strip().splitlines()[-2:])[:200]
        if not self.gone:
            assert self.position(b) == pos, f"R12 {b.id}: its agent moved a box the hub reaches ({told})"
        elif free and target and pos[0] != target:
            assert self.position(b) != pos, f"R12 {b.id}: offline, short of {target[:7]} at {pos[0][:7]} {pos[1]}, and its agent did not move it ({told})"
        return f"agent tick rc={rc} pause {before or '-'} -> {after or '-'}: {told}"

    def faulty(self, b: SimBox) -> bool:
        return any(k in b.inject for k in ("FAIL_FORWARD_FROM", "FAIL_ROLES", "KILL_AT"))

    def stale(self, b: SimBox) -> bool:
        """The hub's last check of the box no longer says where it stands, its pause, or a move under way."""
        from fleet_tool.state import latest_check
        c = latest_check(b.id) or {}
        s = b.stamped() or {}
        return (str(c.get("iiab_commit") or "") != b.head() or str(c.get("iiab_edition") or "") != s.get("EDITION", "")
                or bool(c.get("edition_moving")) != b.moving() or str(c.get("edition_hold") or "") != b.pause())

    def target(self, b: SimBox) -> str | None:
        """Where the box should stand once moved: its line's head, or its own edition's newest patch when
        its line has none yet; None for a box on no edition whose line has nothing."""
        inv = config.load_inventory()
        box = next(x for x in inv["boxes"] if x["id"] == b.id)
        head = (inv.get("editions") or {}).get(box.get("edition_line") or "current") or ""
        have = (b.stamped() or {}).get("EDITION", "")
        if head and (not have or have <= head):
            return editions.edition_target(editions.maybe_edition(head))
        return editions.edition_target(editions.maybe_edition(have)) if have else None

    def go_offline(self, rng: random.Random) -> str:
        """The last box leaves the hub's reach for good: marked offline in the inventory, pushed to the site;
        its agent keeps the configuration it was deployed with."""
        b = self.offline
        p = self.scratch / "fleet.yml"
        text = p.read_text()
        i = text.index(f"id: {b.id}")
        p.write_text(text[:i] + text[i:].replace("connectivity: public", "connectivity: offline", 1))
        if b.moving():                            # it leaves clean, as a person sends it: a move cut short finished, its pause lifted
            b.run("rollback")
        Path(str(b.stamp) + ".hold").unlink(missing_ok=True)
        b.inject = {}                             # and with no fault waiting for its next run
        b.reachable, self.gone = False, True
        self.push(config.load_inventory())
        return f"{b.id} goes offline for good; {self.patch(rng, 'kiwix')} (its agent must bring it there)"

    # the hub's side of an edition: a commit on the fork, a manifest naming what it reaches
    def _new_commit(self, rng: random.Random, roles: str = "") -> str:
        """A commit on the fork; the first after the install's carries the runrole that reads RUNROLE_EXTRA_VARS."""
        self.tick += 1
        role = roles or rng.choice(["kiwix", "kolibri", "nginx", "kiwix kolibri", "hardening", "hardening kolibri", STAGE, f"{STAGE} kiwix", "nextcloud",
                                    "social-code", "social-code kiwix"])
        files = {f"roles/{r}/tasks/main.yml": role_text(r, self.tick) for r in role.split()}
        if self.tick == 1:                         # the first edition's commit: the fork's runrole moves on, and banner comes
            files["runrole"] = runrole_text() + "# the fork's runrole moves on\n"
            files["roles/banner/tasks/main.yml"] = role_text("banner", self.tick)
        return commit_files(self.seed, files, f"c{self.tick}")

    def head(self) -> str:
        return (config.load_inventory().get("editions") or {}).get("current") or ""

    def publish(self, rng, roles: str = ""):
        prev = self.head()
        since = editions.edition_target(editions.maybe_edition(prev)) if prev else self.c0
        commit = self._new_commit(rng, roles)
        self.month += 1
        eid = f"edition-2027.{self.month:02d}" if self.month <= 12 else f"iiab-2028.{self.month - 12:02d}"
        run, left = edition_lists(editions.changed_roles(since, commit) or [])
        (config.RELEASES / f"{eid}.manifest").write_text(
            f"release={eid}\nkind=edition\nline=current\ncaptured={dt.date.today()}T00:00:00Z\ncut_from=box-101\ncommit={commit}\nbase=8.3\n"
            f"os=ubuntu-2404\nuntil={dt.date.today() + dt.timedelta(days=200)}\nreinstall=\nrun={' '.join(run)}\nleft={' '.join(left)}\n"
            f"previous={prev or 'none'}\npublished={dt.date.today()} current\n{self.content}")
        inv = config.load_inventory()
        inv.setdefault("editions", {})["current"] = eid
        config.save_inventory(inv)
        self.allowed.add(commit)
        return f"publish {eid} at {commit[:7]} run={run}"

    def patch(self, rng, roles: str = ""):
        eid = self.head()
        if not eid:
            return "patch: no head"
        m = editions.maybe_edition(eid)
        cur = editions.edition_target(m)
        commit = self._new_commit(rng, roles)
        reached = editions.changed_roles(cur, commit) or []
        n = len(editions.patches(m)) + 1
        p = config.RELEASES / f"{eid}.manifest"
        text = p.read_text()
        add_run, add_left = edition_lists(reached)
        run = list(dict.fromkeys((m.get("run") or "").split() + add_run))
        left = list(dict.fromkeys((m.get("left") or "").split() + add_left))
        text = re.sub(r"^run=.*$", f"run={' '.join(run)}", text, flags=re.M)
        text = re.sub(r"^left=.*$", f"left={' '.join(left)}", text, flags=re.M) + f"patch.{n}={commit} {dt.date.today()} security a fix\n"
        p.write_text(text)
        self.allowed.add(commit)
        return f"patch {eid} #{n} at {commit[:7]} reached={reached}"

    # the rules every step keeps
    def rules(self, step: str):
        for b in self.boxes:
            tag = f"{b.id} after {step}"
            s = b.stamped()
            if not b.moving():
                assert (s or {}).get("COMMIT", "") == b.head() if s else b.head() == b.installed, \
                    f"R3 stamp {s and s.get('COMMIT', '')[:7]} / checkout {b.head()[:7]}: {tag}"
            assert b.head() in self.allowed, f"R4 {b.head()[:7]} is no edition's commit: {tag}"

    def position(self, b: SimBox) -> tuple:
        s = b.stamped() or {}
        return b.head(), s.get("EDITION", ""), s.get("COMMIT", "")

    def follow(self, b: SimBox, before: tuple, moving_before: bool, verdicts: list[tuple]):
        """R6: the model of each box's moves, kept from the runs a step made on it."""
        mdl = self.model[b.id]
        for mode, verdict, pos_before, pos_after, moving_after, was_moving in verdicts:
            if mode == "upgrade" and verdict.startswith("EDITION-OK") and pos_after != pos_before:
                mdl["stack"].append(pos_before)
            elif mode == "upgrade" and moving_after and not was_moving:
                mdl["pending"] = pos_before                         # a move forward stopped half way: a rollback returns it there
            elif mode == "rollback" and moving_after and not was_moving:
                mdl["pending"] = mdl["stack"].pop() if mdl["stack"] else None   # a way back stopped half way: the rollback that finishes it ends there
            elif mode == "rollback" and verdict.startswith("EDITION-ROLLBACK-OK"):
                if was_moving:
                    want = mdl["pending"]
                    mdl["pending"] = None
                else:
                    want = mdl["stack"].pop() if mdl["stack"] else None
                if want is not None:
                    assert pos_after == want, f"R6 {b.id} back at {pos_after[0][:7]} {pos_after[1]}, its last move found it at {want[0][:7]} {want[1]}"


def _tracked(fleet: Fleet):
    """The box's run wrapped so each one's positions are kept for the model."""
    seen: dict = {b.id: [] for b in fleet.boxes}
    for b in fleet.boxes:
        real = b.run

        def run(mode, manifest=None, resume=None, b=b, real=real):
            pos, was = fleet.position(b), b.moving()
            verdict = real(mode, manifest, resume)
            seen[b.id].append((mode, verdict, pos, fleet.position(b), b.moving(), was))
            return verdict
        b.run = run
    return seen


def _trouble_before(fleet: Fleet) -> dict:
    """Which boxes stand in trouble before a rollout, as they are (the rollout reads each box it reaches
    just before planning its move): paused and not resumed by that pause's ID, a move under way or cut
    short, or out of reach."""
    out = {}
    for b in fleet.boxes:
        pause = b.pause()
        box = next(x for x in config.load_inventory()["boxes"] if x["id"] == b.id)
        hub = box.get("edition_pause") or ""     # the hub's own pause, kept on the hub: it holds the box wherever it stands
        out[b.id] = bool((pause and (pause == "held" or box.get("edition_resume") != pause)) or (hub and box.get("edition_resume") != hub)
                         or b.moving() or not b.reachable)
    return out


@pytest.mark.parametrize("offline", [False] + ([True] if FLEET_OPS else []), ids=lambda o: "with-an-offline-box" if o else "reachable")
@pytest.mark.parametrize("seed", SEEDS)
def test_the_editions_keep_their_rules_through_random_sequences(seed, offline, scratch, tmp_path, monkeypatch, capsys):
    rng = random.Random(seed)                     # noqa: S311 (a test's reproducible sequence, not a secret)
    fleet = Fleet(tmp_path / "fleet", scratch, monkeypatch, offline=offline)
    seen = _tracked(fleet)
    log = []

    def hub(*argv):
        try:
            return cli.main(list(argv))
        except SystemExit as e:                   # a refusal is an answer
            return e.code

    log.append(f"  - {fleet.publish(rng, f'{STAGE} kiwix')}")   # the first edition changes the stage
    hub("check", "--all", "--no-push")
    first = fleet.head()                          # the long-line box is put on the first edition by name; its line has none
    rc = hub("upgrade", fleet.long.id, "--release", first, "--now")
    assert rc == 0 and (fleet.long.stamped() or {}).get("EDITION") == first, f"{fleet.long.id} was not put on {first}: rc={rc}"
    log.append(f"  - {fleet.long.id} put on {first}")
    if offline:                                   # the box that goes offline stands on an edition first, as a fleet's boxes do
        rc = hub("upgrade", fleet.offline.id, "--release", first, "--now")
        assert rc == 0 and (fleet.offline.stamped() or {}).get("EDITION") == first, f"{fleet.offline.id} was not put on {first}: rc={rc}"
    # its edition patched at once, in hardening, the stage and social-code: the patch must reach the long-line box though its
    # line has nothing, run hardening on every box it moves, install nothing on box-102 through the stage, and run social-code
    # (which records itself by the state file's path, and no box installed) nowhere
    log.append(f"  - {fleet.patch(rng, f'hardening {STAGE} social-code')}")
    hub("check", "--all", "--no-push")
    rc = hub("upgrade", fleet.long.id, "--now")   # R11 at once: the long-line box takes its own edition's patch
    assert fleet.long.head() == fleet.target(fleet.long), f"R11 {fleet.long.id} at {fleet.long.head()[:7]}, its own patch {fleet.target(fleet.long)[:7]} (rc={rc})"
    # box-102 takes the head and steps back once: the way back runs the stage at the install's commit, whose runrole
    # does not read RUNROLE_EXTRA_VARS yet, with nextcloud (enabled, never installed) held back
    b2 = fleet.boxes[1]
    log.append(f"  - {b2.id}: upgrade rc={hub('upgrade', b2.id, '--now')}, rollback rc={hub('rollback', b2.id, '--now')},"
               f" resume rc={hub('edition', 'resume', b2.id)}")
    hub("check", "--all", "--no-push")
    steps = [("publish", 5), ("patch", 8), ("upgrade", 18), ("check", 6), ("hub-rollback", 4), ("site-rollback", 3), ("hub-resume", 12),
             ("site-resume", 3), ("site-pause", 2), ("hub-pause", 5), ("fail-forward", 5), ("fail-both", 2), ("power-cut", 2), ("unit-off", 4), ("unreachable", 2)]
    if offline:
        steps += [("agent", 14)]
    offline_at = rng.randint(2, max(3, STEPS // 3)) if offline else -1   # the last box leaves the hub's reach for good, early on
    away: dict = {}                               # a box out of reach for a few steps
    names, weights = zip(*steps)
    for i in range(STEPS):
        for bid in [k for k, v in away.items() if v <= 1]:
            x = next(x for x in fleet.boxes if x.id == bid)
            x.reachable = not (fleet.gone and x is fleet.offline)
            away.pop(bid)
        away.update({k: v - 1 for k, v in away.items()})
        op = "go-offline" if i == offline_at else rng.choices(names, weights)[0]
        b = rng.choice(fleet.boxes)
        for x in seen.values():
            x.clear()
        before = {x.id: fleet.position(x) for x in fleet.boxes}
        if op == "publish":
            what = fleet.publish(rng)
        elif op == "patch":
            what = fleet.patch(rng)
        elif op == "upgrade":
            trouble = _trouble_before(fleet)
            # the hub reads each box just before planning its move: a box changed on site since its last check
            # (rolled back, resumed, cut short) is held to its target as any other
            stale = {x.id for x in fleet.boxes if fleet.stale(x)}
            fault = {x.id: fleet.faulty(x) or not x.reachable for x in fleet.boxes}
            fleet.t.runs.clear()
            ncalls = len(fleet.t.calls)
            rc = hub("upgrade", "--all", "--now")
            tried = {c[1] for c in fleet.t.calls[ncalls:] if c[0] == "run_on"}
            what = f"upgrade rc={rc} runs={[(r[0], r[1], r[3][:60]) for r in fleet.t.runs]}" + (f" stale before: {sorted(stale)}" if stale else "")
            order = sorted([x for x in fleet.boxes if not (fleet.gone and x is fleet.offline)], key=lambda x: x.rank)
            stopped = None
            for x in order:                                          # R7, R11
                ups = [r for r in fleet.t.runs if r[0] == x.id and r[1] == "upgrade"]
                if stopped:
                    assert not ups, f"R7 {x.id} moved after {stopped} stopped the rollout (step {i}, seed {seed})"
                    continue
                if not trouble[x.id] and not fault[x.id]:
                    want = fleet.target(x)
                    if want:
                        log.append(f"{i:3d} {op:14s} {what}")
                        assert x.head() == want, (f"R11 {x.id} at {x.head()[:7]} ({(x.stamped() or {}).get('EDITION', 'no edition')}), its target {want[:7]};"
                                                  f" its runs: {[r[3][:120] for r in ups]} (step {i}, seed {seed};\n" + "\n".join(log[-12:]) + ")")
                        log.pop()
                # the rollout stops at a box in trouble, at a move that failed, and at a box out of reach it tried
                if trouble[x.id] or any(not r[3].startswith(("EDITION-OK", "EDITION-AHEAD")) for r in ups) or (not x.reachable and x.id in tried):
                    stopped = x.id
        elif op == "check":
            what = f"check rc={hub('check', '--all', '--no-push')}"
        elif op == "agent":
            what = fleet.agent_tick()
        elif op == "go-offline":
            what = "already offline" if fleet.gone else f"{fleet.go_offline(rng)} / {fleet.agent_tick()}"   # its agent runs at once
        elif op == "hub-rollback":
            what = f"rollback {b.id} rc={hub('rollback', b.id, '--now')}"
        elif op == "site-rollback":
            what = f"site rollback {b.id}: {b.run('rollback')}"
        elif op == "hub-resume":
            what = f"resume {b.id} rc={hub('edition', 'resume', b.id)}"
        elif op == "site-resume":
            Path(str(b.stamp) + ".hold").unlink(missing_ok=True)
            what = f"site resume {b.id}"
        elif op == "site-pause":                  # a person pauses the box by hand (the agent's own command on the offline box)
            if b is fleet.offline:
                import contextlib
                import io
                with contextlib.redirect_stdout(io.StringIO()):
                    fleet.agent.pause_editions()
            elif b.hold() is None:
                Path(str(b.stamp) + ".hold").write_text(f"ID={rng.getrandbits(48):012x}\nSINCE=2026-12-06T00:00:00Z\nWHY=paused by hand\n")
            what = f"site pause {b.id}: {b.pause()}"
        elif op == "hub-pause":                   # fleet edition pause: on the box the hub reaches, through the site for the offline one
            if fleet.gone and rng.random() < 0.6:
                b = fleet.offline
            what = f"hub pause {b.id} rc={hub('edition', 'pause', b.id)}: {b.pause() or '-'}"
            if fleet.gone and b is fleet.offline:   # its agent runs at once: R14 on every such pause
                what += f" / {fleet.agent_tick()}"
        elif op == "fail-forward":
            b.inject = {"FAIL_FORWARD_FROM": "1"}
            what = f"next move of {b.id} fails going forward"
        elif op == "fail-both":
            b.inject = {"FAIL_ROLES": "kiwix kolibri"}
            what = f"next run of {b.id} fails both ways"
        elif op == "power-cut":
            b.inject = {"KILL_AT": rng.choice(["kiwix", "kolibri"])}
            what = f"next run of {b.id} is cut"
        elif op == "unit-off":
            b.inject = {"OFF_ROLES": "kiwix:mariadb.service kolibri:backup.timer"}
            what = f"next run of {b.id} turns units off"
        else:
            b.reachable, away[b.id] = False, rng.randint(1, 4)
            what = f"{b.id} out of reach for {away[b.id]} steps"
        log.append(f"{i:3d} {op:14s} {what}")
        if os.environ.get("EDITION_MODEL_DEBUG"):
            log.append("      " + " | ".join(f"{x.id} at {x.head()[:7]} {(x.stamped() or {}).get('EDITION', '-')} hold={x.pause() or '-'} moving={x.moving()}"
                                          f" stack={[(p[0][:7], p[1]) for p in fleet.model[x.id]['stack']]} runs={[(r[0], r[1][:30]) for r in seen[x.id]]}"
                                          for x in fleet.boxes if x.id == os.environ['EDITION_MODEL_DEBUG']))
        try:
            for x in fleet.boxes:
                fleet.follow(x, before[x.id], False, seen[x.id])
            fleet.rules(f"step {i} {op}")
        except AssertionError as e:
            if os.environ.get("EDITION_MODEL_SHOW"):
                Path(os.environ["EDITION_MODEL_SHOW"]).write_text("\n".join(log) + "\n")
            raise AssertionError(f"{e}\n(seed {seed}; the steps so far:\n" + "\n".join(log[-25:]) + ")") from None
    capsys.readouterr()
    log.append("runs that ran roles: " + ", ".join(f"{b.id} {b.ran_roles}" for b in fleet.boxes))
    if os.environ.get("EDITION_MODEL_SHOW"):     # the steps taken, to see what a run did
        Path(os.environ["EDITION_MODEL_SHOW"]).write_text("\n".join(log) + "\n")
