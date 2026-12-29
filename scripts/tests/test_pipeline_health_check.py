"""The daily pipeline check names what failed."""
import os
import subprocess
from pathlib import Path

CHECK = Path(__file__).resolve().parents[2] / "roles/ai-gateway/files/pipeline-health-check"

# systemctl as it answers here: a failed unit has a bullet in front of its name, unless --plain is given
SYSTEMCTL = """#!/bin/bash
case " $* " in
  *" --failed "*)
    dot="● "; [[ " $* " == *" --plain "* ]] && dot=""
    echo "${dot}ai-gateway-home.service loaded failed failed The morning page"
    echo "${dot}some-other.service loaded failed failed Not part of the pipeline" ;;
esac
"""


def test_a_failed_unit_is_named(tmp_path):
    fake = tmp_path / "bin" / "systemctl"
    fake.parent.mkdir()
    fake.write_text(SYSTEMCTL)
    fake.chmod(0o755)
    (tmp_path / "backups").mkdir()
    got = subprocess.run(["bash", str(CHECK)], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}", "BK": str(tmp_path / "backups")})
    said = got.stdout + got.stderr
    assert got.returncode != 0
    assert "failed unit: ai-gateway-home.service" in said
    assert "●" not in said and "some-other" not in said
