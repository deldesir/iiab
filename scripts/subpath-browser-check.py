#!/usr/bin/env python3
"""The sub-path in a browser: every request a page makes under the prefix stays under it.

  subpath-browser-check.py <base-url-with-prefix> [page ...] [--wait SECONDS]

The apps run under a prefix (/erp, /rp). This opens each page under <base-url-with-prefix> (the
login page by default) in a headless browser and records every request the page makes. A request
to the same site whose path does not start with the prefix bypasses it: it is listed, and the check
fails. Console errors and failed requests are listed too; they do not fail the check alone.

With SUBPATH_CHECK_USER and SUBPATH_CHECK_PASSWORD in the environment, it signs in on the
framework's login page first, then opens the pages as that user (desk pages, say `desk/item`).
Without them it opens the pages as a visitor. It only reads: pages are opened, nothing is saved
(signing in is the one request that posts).

Needs Playwright for Python and a Chromium build (`uv run --with playwright ...`).
Exit: 0 every page kept to the prefix; 1 a page did not; 2 a page could not be opened.
"""
import argparse
import os
import sys
from urllib.parse import urljoin, urlsplit


def bare_requests(base: str, urls: list[str]) -> list[str]:
    """The requests to the same site as base whose path is not under base's prefix."""
    b = urlsplit(base)
    prefix = b.path.rstrip("/")
    out = []
    for u in urls:
        p = urlsplit(u)
        if p.scheme not in ("http", "https") or p.netloc != b.netloc:
            continue
        if p.path == prefix or p.path.startswith(prefix + "/"):
            continue
        out.append(u)
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="every request a page makes under the prefix stays under it")
    ap.add_argument("base", help="the site's address with its prefix, e.g. https://box.example/erp")
    ap.add_argument("pages", nargs="*", default=["login"], help="pages under the prefix (default: login)")
    ap.add_argument("--wait", type=float, default=3.0, help="seconds to let a page settle after it loads")
    args = ap.parse_args(argv)
    base = args.base.rstrip("/") + "/"
    if not urlsplit(base).path.strip("/"):
        ap.error("the address must carry the prefix, e.g. https://box.example/erp")

    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    failed = unopened = 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_context(ignore_https_errors=True).new_page()
        seen: list[str] = []
        errors: list[str] = []
        page.on("request", lambda r: seen.append(r.url))
        page.on("console", lambda m: errors.append(f"console {m.type}: {m.text[:200]}") if m.type == "error" else None)
        page.on("requestfailed", lambda r: errors.append(f"request failed: {r.url} ({r.failure})"))
        user, password = os.environ.get("SUBPATH_CHECK_USER"), os.environ.get("SUBPATH_CHECK_PASSWORD")
        if user and password:
            reply = page.request.post(urljoin(base, "api/method/login"), form={"usr": user, "pwd": password})
            print(f"sign-in as {user}: HTTP {reply.status}")
            if reply.status != 200:
                return 2
        for name in args.pages:
            url = urljoin(base, name.lstrip("/"))
            seen.clear()
            errors.clear()
            try:
                response = page.goto(url, wait_until="load", timeout=60000)
                page.wait_for_timeout(args.wait * 1000)
            except PlaywrightError as e:
                print(f"\n{url}\n   could not be opened: {str(e).splitlines()[0]}")
                unopened += 1
                continue
            bare = sorted(set(bare_requests(base, seen)))
            status = response.status if response else "?"
            print(f"\n{url}  (HTTP {status}, {len(seen)} requests, landed on {page.url})")
            for u in bare:
                print(f"   OUTSIDE THE PREFIX: {u}")
            for e in errors[:20]:
                print(f"   {e}")
            failed += bool(bare)
        browser.close()
    print(f"\n{len(args.pages)} page(s): {failed} with requests outside the prefix, {unopened} not opened")
    return 2 if unopened else 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
