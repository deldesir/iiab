"""A rehearsal run from an interactive shell whose ssh session drops: the shell resends a hang-up to its
foreground job and exits, and the kernel sends that job's process group a second one a moment later. The
VM the rehearsal started is stopped all the same."""
import os
import pty
import shutil
import sys
import time

from fleet_tool import config

RUN = r'''
import os, sys, time, types, subprocess
outdir = sys.argv[1]
sys.path.insert(0, {scripts!r})
os.environ["FLEET_NO_NETWORK"] = "1"
os.environ["PATH"] = outdir + ":" + os.environ["PATH"]          # the fake multipass
from fleet_tool import editions, transport
editions.read_edition = lambda eid: {{}}
editions.select_boxes = lambda inv, ids, all_: [{{"id": "box-004", "alias": "school", "platform": "iiab", "mode": "pull", "owner": "self", "vm": "demo-school"}}]
editions.label = lambda b: b["id"]
editions.in_window = lambda b: True
editions._start_practice_box = lambda box, power: power.update(started=True)
class Local(transport.Real):                       # the real run_local (timeout + multipass), without the test guard
    def run_local(self, argv):
        r = subprocess.run(argv, capture_output=True, text=True, check=False)
        return r.returncode, r.stdout, r.stderr
transport.backend = Local()
def _rehearse(a, inv, m, box, power):
    print("checking the box before anything moves", flush=True)
    open(os.path.join(outdir, "ready"), "w").write("ready")
    time.sleep(30)                                 # a check / the boot grace: nothing in flight
    return 0
editions._rehearse = _rehearse
editions.rehearse(types.SimpleNamespace(id="x", on="box-004", now=True), {{}})
'''


def _one(tmp, i):
    out = tmp / f"run{i}"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    (out / "multipass").write_text(f"#!/bin/sh\n[ \"$1\" = stop ] && echo stopped > {out}/stopped\n"
                                   "[ \"$1\" = info ] && echo '{\"info\": {\"demo-school\": {\"state\": \"Running\"}}}'\nexit 0\n")
    os.chmod(out / "multipass", 0o755)                  # noqa: S103 (a stand-in program in a test's own directory)
    script = tmp / "run.py"
    script.write_text(RUN.format(scripts=str(config.SCRIPTS)))
    pid, fd = pty.fork()
    if pid == 0:                                   # an interactive shell on the terminal, as over ssh
        os.execvp("bash", ["bash", "--norc", "--noprofile", "-i"])   # noqa: S606 (the interactive shell a session runs)
    time.sleep(0.3)
    os.write(fd, f"{sys.executable} {script} {out}\n".encode())
    for _ in range(200):
        if (out / "ready").exists():
            break
        try:
            os.read(fd, 4096)
        except OSError:
            pass
        time.sleep(0.05)
    assert (out / "ready").exists()
    time.sleep(0.2)
    os.close(fd)                                   # the ssh session drops: the terminal hangs up
    os.waitpid(pid, 0)
    for _ in range(40):
        if (out / "stopped").exists():
            return True
        time.sleep(0.1)
    return False


def test_a_dropped_ssh_session_with_an_interactive_shell_stops_the_vm(tmp_path):
    left_on = [i for i in range(3) if not _one(tmp_path, i)]
    assert not left_on, f"{len(left_on)} of 3 hang-ups of an interactive shell left the VM running (the second SIGHUP kills the cleanup)"
