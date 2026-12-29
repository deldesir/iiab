"""A service that keeps failing sends one mail an hour, a job one at each failure, and a mail that could not leave is tried again."""
import os
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "roles/email-bridge/files/notify-failure"


@pytest.fixture
def fail(tmp_path):
    """Runs the script for a unit, with a mail service that is up or down, and tells how many mails left so far."""
    (tmp_path / "env").write_text("EMAIL_ALLOWED_SENDERS=someone@example.org\nEMAIL_SEND_AUTH=x\n", encoding="utf-8")
    text = SCRIPT.read_text(encoding="utf-8")
    for real, ours in (("/run/notify-failure", tmp_path / "sent"), ("/opt/iiab/email-bridge/.env", tmp_path / "env")):
        assert real in text
        text = text.replace(real, str(ours))
    (tmp_path / "script").write_text(text, encoding="utf-8")
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name in ("logger", "journalctl", "hostname"):
        (fakes / name).write_text("#!/bin/sh\n", encoding="utf-8")
    (fakes / "systemctl").write_text('#!/bin/sh\ncase "$*" in *Restart*nightly*) echo no ;; *Restart*) echo on-failure ;; esac\n', encoding="utf-8")
    (fakes / "curl").write_text(f'#!/bin/sh\n[ -e {tmp_path}/down ] && exit 7\necho mail >> {tmp_path}/mails\n', encoding="utf-8")
    for fake in fakes.iterdir():
        fake.chmod(0o755)

    def run(unit, up=True):
        (tmp_path / "down").unlink(missing_ok=True) if up else (tmp_path / "down").touch()
        subprocess.run(["bash", str(tmp_path / "script"), unit], check=True,
                       env={**os.environ, "PATH": f"{fakes}:{os.environ['PATH']}"})
        mails = tmp_path / "mails"
        return len(mails.read_text(encoding="utf-8").splitlines()) if mails.exists() else 0

    run.sent = tmp_path / "sent"
    return run


def test_a_unit_that_fails_at_each_try_sends_one_mail(fail):
    assert [fail("courier.service") for _ in range(4)] == [1, 1, 1, 1]


def test_a_job_that_does_not_restart_itself_sends_a_mail_at_each_failure(fail):
    assert [fail("nightly.service") for _ in range(3)] == [1, 2, 3]


def test_another_unit_sends_its_own_mail(fail):
    fail("courier.service")
    assert fail("mailroom.service") == 2


def test_a_unit_that_still_fails_after_an_hour_is_told_again(fail):
    fail("courier.service")
    earlier = time.time() - 3700
    os.utime(fail.sent / "courier.service", (earlier, earlier))
    assert fail("courier.service") == 2


def test_a_mail_that_could_not_leave_is_tried_again(fail):
    assert fail("courier.service", up=False) == 0
    assert fail("courier.service") == 1
