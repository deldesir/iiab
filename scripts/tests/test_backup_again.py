"""A backup job that a restart cut short (fleet-backup-again), on folders of the test and nowhere else. A restart
is what systemd does to a service then: SIGTERM to all its processes. A power cut is SIGKILL. What the timer
makes of a stamp that was set back is systemd's own, and was tried on a machine that was restarted."""
import contextlib
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "roles/ai-gateway"
AGAIN = ROLE / "files/fleet-backup-again"
JOBS = ["fleet-backup-mail", "fleet-backup-mail-hub"]


class Machine:
    def __init__(self, tmp):
        self.tmp, self.stamps = tmp, tmp / "timers"
        self.stamps.mkdir()
        (tmp / "bin").mkdir()
        self.says("inactive")
        self.env = {"PATH": f"{tmp}/bin:/usr/bin:/bin", "FLEET_AGAIN_STAMPS": str(self.stamps), "FLEET_AGAIN_NOTES": str(tmp / "notes")}

    def says(self, state):
        (self.tmp / "bin/systemctl").write_text(f"#!/bin/sh\necho {state}\n")
        (self.tmp / "bin/systemctl").chmod(0o755)

    def stamp(self, job=JOBS[0]):
        return self.stamps / f"stamp-{job}.timer"

    def hour(self, job=JOBS[0]):
        time.sleep(0.05)                                           # a file's time moves in steps of up to 10 ms: never the step of the last end
        self.stamp(job).touch()

    def timer(self, command, cut=None, job=JOBS[0]):
        """What a timer does when its hour comes: the stamp, then the job. `cut` is the signal that ends it halfway."""
        self.hour(job)
        p = subprocess.Popen(["bash", str(AGAIN), "run", job, "bash", "-c", command], env=self.env, start_new_session=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if cut:
            assert p.stdout.readline() == "begun\n"
            os.killpg(p.pid, cut)
            p.wait(timeout=20)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(p.pid, signal.SIGKILL)               # as systemd does with what is left
        out, err = p.communicate(timeout=20)
        return p.returncode, out + err

    def boot(self):
        p = subprocess.run(["bash", str(AGAIN), "boot", *JOBS], env=self.env, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return p.stdout

    def due(self, job=JOBS[0]):
        """Whether the timer finds a day missed: its stamp is more than a day old."""
        return self.stamp(job).stat().st_mtime < time.time() - 86400


HALFWAY = "sleep 30 & echo begun; wait; echo ended"          # all its processes are there when the signal comes


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


@pytest.mark.parametrize("cut", [signal.SIGTERM, signal.SIGKILL])
def test_a_run_cut_short_is_due_again_after_the_restart(machine, cut):
    machine.timer("true")
    machine.timer(HALFWAY, cut)
    assert "never ended" in machine.boot()
    assert machine.due()
    assert machine.timer("echo whole") == (0, "whole\n")
    assert machine.boot() == "" and not machine.due()          # it ended, so the next restart starts nothing


def test_the_very_first_run_cut_short_is_due_again(machine):
    machine.timer(HALFWAY, signal.SIGTERM)
    machine.boot()
    assert machine.due()


def test_a_stopped_job_clears_up_before_its_service_ends(machine):
    """systemd ends what is left once the service's own process is gone, and the job deletes unpacked dumps as it stops."""
    code, said = machine.timer("trap 'sleep 0.5; echo cleared' EXIT; " + HALFWAY, signal.SIGTERM)
    assert code != 0 and "cleared" in said


@pytest.mark.parametrize("end", [0, 1, 2])
def test_a_run_that_came_to_its_end_is_not_started_again(machine, end):
    assert machine.timer(f"exit {end}")[0] == end              # the service still fails when the job does
    assert machine.boot() == "" and not machine.due()


def test_a_job_killed_alone_did_not_end(machine):
    """As when memory runs out: the job dies, and what runs it lives on."""
    assert machine.timer("kill -9 $$")[0] == 137
    machine.boot()
    assert machine.due()


def test_a_timer_that_never_started_its_job_is_left_alone(machine):
    """systemd writes the stamp when it first starts a timer, before any run."""
    assert machine.boot() == ""                                # no stamp at all
    machine.stamp().touch()
    assert machine.boot() == "" and not machine.due()


def test_each_job_is_judged_by_itself(machine):
    machine.timer("true")
    machine.timer(HALFWAY, signal.SIGTERM, job="fleet-backup-mail-hub")
    machine.boot()
    assert machine.due("fleet-backup-mail-hub") and not machine.due("fleet-backup-mail")


def test_a_run_under_way_is_not_a_cut_one(machine):
    """The timers may be started by hand while the job runs."""
    machine.timer("true")
    machine.hour()
    machine.says("activating")
    assert machine.boot() == "" and not machine.due()


def test_after_three_cuts_in_a_row_the_job_is_refused_once(machine):
    machine.timer("true")
    for _ in range(3):
        machine.timer(HALFWAY, signal.SIGKILL)
        machine.boot()
        assert machine.due()
    code, said = machine.timer("echo it ran")
    assert code == 1 and "3 times in a row" in said and "it ran" not in said
    assert machine.boot() == "" and not machine.due()          # the refusal went out by mail: nothing more to start
    assert machine.timer("echo it ran") == (0, "it ran\n")     # the next day
    machine.timer(HALFWAY, signal.SIGKILL)                     # and a later cut counts from one again
    machine.boot()
    assert machine.timer("echo it ran") == (0, "it ran\n")


def test_one_cut_counts_once_however_often_the_machine_restarts(machine):
    """As when the power flickers: it starts again and again before the timer has started the job."""
    machine.timer(HALFWAY, signal.SIGKILL)
    for _ in range(4):
        machine.boot()
        assert machine.due()
    assert machine.timer("echo it ran") == (0, "it ran\n")


def test_the_count_holds_with_a_clock_that_starts_far_behind(machine):
    machine.timer("true")
    for _ in range(3):
        machine.timer(HALFWAY, signal.SIGKILL)
        machine.boot()
        os.utime(machine.tmp / f"notes/{JOBS[0]}.cuts", (0, 0))
    assert machine.timer("echo it ran")[0] == 1


@pytest.mark.parametrize("job", JOBS)
def test_the_units_name_the_job_the_same_way(job):
    """The timer's own name, the name in its service and the one looked for at boot have to be one."""
    service, timer = ((ROLE / f"templates/{job}.{kind}.j2").read_text() for kind in ("service", "timer"))
    boot = (ROLE / "templates/fleet-backup-again.service.j2").read_text()
    assert re.search(r"^ExecStart=/usr/local/sbin/fleet-backup-again run (\S+) ", service, re.M)[1] == job
    assert job in re.search(r"^ExecStart=/usr/local/sbin/fleet-backup-again boot (.*)$", boot, re.M)[1].split()
    assert "Persistent=true" in timer
    for word in ("Wants", "After"):
        assert f"\n{word}=fleet-backup-again.service\n" in timer
