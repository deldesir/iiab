"""subpath-browser-check.py: the rule on addresses, and the check in a real browser on a local site.

The browser cases need Playwright for Python and a Chromium build; without them they are skipped.
The local site is a temporary folder served on the loopback, nothing else.
"""
import functools
import http.server
import importlib.util
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "subpath-browser-check.py"


def load():
    spec = importlib.util.spec_from_file_location("subpath_browser_check", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_what_counts_as_outside_the_prefix():
    bare = load().bare_requests
    base = "https://box.example.test/erp/"
    urls = [
        "https://box.example.test/erp/assets/x.js",      # under the prefix
        "https://box.example.test/erp",                  # the prefix itself
        "https://box.example.test/assets/x.js",          # from the root: outside
        "https://box.example.test/erpx/y.js",            # a lookalike: outside
        "https://box.example.test/api/method/ping",      # from the root: outside
        "https://other.example.test/assets/x.js",        # another site: not ours to judge
        "data:image/png;base64,AAAA",                    # not a request to a site
    ]
    assert bare(base, urls) == ["https://box.example.test/assets/x.js", "https://box.example.test/erpx/y.js",
                                "https://box.example.test/api/method/ping"]


def browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            p.chromium.launch().close()
        return True
    except Exception:
        return False


needs_browser = pytest.mark.skipif(not browser_available(), reason="Playwright and a Chromium build are not here")


@pytest.fixture
def site(tmp_path):
    """A site on the loopback with its pages under /erp."""
    (tmp_path / "erp").mkdir()
    (tmp_path / "erp" / "ok.js").write_text("window.ok = 1;\n")
    (tmp_path / "bare.js").write_text("window.bare = 1;\n")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    handler.log_message = lambda *a: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield tmp_path, f"http://127.0.0.1:{server.server_address[1]}/erp"
    server.shutdown()


def page(root: Path, name: str, scripts: list[str]) -> None:
    tags = "".join(f'<script src="{s}"></script>' for s in scripts)
    (root / "erp" / f"{name}.html").write_text(f"<!doctype html><title>{name}</title>{tags}<p>{name}</p>\n")


def check(base: str, *pages: str):
    return subprocess.run([sys.executable, str(SCRIPT), base, *pages, "--wait", "0.2"], capture_output=True, text=True, timeout=120)


@needs_browser
def test_a_page_that_keeps_to_the_prefix_passes(site):
    root, base = site
    page(root, "clean", ["/erp/ok.js", "ok.js"])
    run = check(base, "clean.html")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "OUTSIDE THE PREFIX" not in run.stdout


@needs_browser
def test_a_planted_address_from_the_root_fails_and_is_named(site):
    root, base = site
    page(root, "clean", ["/erp/ok.js"])
    page(root, "planted", ["/erp/ok.js", "/bare.js"])
    run = check(base, "clean.html", "planted.html")
    assert run.returncode == 1, run.stdout + run.stderr
    assert "OUTSIDE THE PREFIX: " + base.rsplit("/erp", 1)[0] + "/bare.js" in run.stdout
    assert "2 page(s): 1 with requests outside the prefix" in run.stdout


@needs_browser
def test_a_page_that_cannot_be_opened_is_its_own_verdict(site):
    _, base = site
    run = check(base.replace("127.0.0.1:", "127.0.0.1:1") + "x", "nothing.html")
    assert run.returncode == 2, run.stdout + run.stderr


def test_an_address_without_a_prefix_is_refused():
    run = subprocess.run([sys.executable, str(SCRIPT), "https://box.example.test/"], capture_output=True, text=True)
    assert run.returncode == 2 and "must carry the prefix" in run.stderr
