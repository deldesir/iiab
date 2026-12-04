#!/usr/bin/env python3
"""Root-absolute addresses that upstream added between two refs: the sub-path's watch list.

  subpath-scan.py <clone> <base_ref> <target_ref> [<merged_ref>] [--count] [--path PATHSPEC ...]

The apps run under a prefix (/erp, /rp). A literal path from the root of the site ("/api/...",
'/app/...', `/assets/...`) that upstream adds bypasses the prefix unless the fork rewrites it.
This lists the lines upstream added between <base_ref> and <target_ref> that spell one; with
<merged_ref>, only the lines still present verbatim in the merged tree's file, so what the fork
already rewrote drops out. --count prints the number alone. The default paths are the
application sources (scripts, templates, Python), without tests, migrations, translations,
vendored or built files; --path replaces them.

Read-only: it runs git diff and git show in the clone, nothing else.
"""
import argparse
import re
import subprocess
import sys

DEFAULT_PATHS = [
    "*.js", "*.mjs", "*.ts", "*.tsx", "*.jsx", "*.vue", "*.svelte", "*.html", "*.jinja", "*.py",
    ":!*.test.*", ":!*.spec.*", ":!**/tests/**", ":!**/test/**", ":!**/tests.py", ":!**/test_*.py",
    ":!**/migrations/**", ":!**/patches/**", ":!**/locale/**", ":!**/translations/**",
    ":!**/node_modules/**", ":!**/dist/**", ":!**/build/**", ":!**/vendor/**", ":!*.min.js",
    ":!**/cypress/**", ":!**/.github/**",
]
# a quote, a backtick, = or ( then /word followed by /, ?, a closing quote or a template opening:
# a path from the root of the site
LITERAL = re.compile(r"""["'`=(]\s*(/(?!/)[a-z_][a-z0-9_\-]*(?:/|\?|["'`]|\$\{|\{\{))""")
COMMENT = re.compile(r"^\s*(//|#|\*|/\*|\{#|<!--)")
# not routes: closing tags, regular expression pieces
NOT_ROUTE = re.compile(
    r"^/(div|span|a|p|svg|path|g|b|i|li|ul|ol|td|tr|th|table|tbody|thead|script|style|option|select|label|"
    r"button|form|input|slot|template|section|header|footer|nav|main|h[1-6]|temba-[a-z-]+|n|s|d|w|gi?|u)\b"
)


def hits_in(line: str) -> list[str]:
    """The root-absolute literals a line spells, closing tags and comments aside."""
    if COMMENT.match(line):
        return []
    hits = [m.group(1) for m in LITERAL.finditer(line) if not NOT_ROUTE.match(m.group(1))]
    if "</" in line:
        hits = [h for h in hits if not line[line.find(h) - 1:].startswith("<")]
    return hits


def added_lines(git, base: str, target: str, paths: list[str]) -> dict[str, list[str]]:
    """{file: [added lines that spell a root-absolute literal]} between base and target."""
    found: dict[str, list[str]] = {}
    current = None
    for line in git("diff", "--no-renames", "--no-color", "-U0", base, target, "--", *paths).splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
            continue
        if current is None or not line.startswith("+") or line.startswith("+++"):
            continue
        body = line[1:]
        if hits_in(body):
            found.setdefault(current, []).append(body.strip())
    return found


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="root-absolute addresses that upstream added between two refs")
    ap.add_argument("clone")
    ap.add_argument("base")
    ap.add_argument("target")
    ap.add_argument("merged", nargs="?")
    ap.add_argument("--count", action="store_true", help="print the number of lines alone")
    ap.add_argument("--path", action="append", dest="paths", help="a pathspec to scan (repeatable); replaces the defaults")
    args = ap.parse_args(argv)
    cmd = ["git", "-c", "safe.directory=*", "-c", "core.quotepath=off", "-C", args.clone]

    def git(*a: str) -> str:
        run = subprocess.run(cmd + list(a), capture_output=True, text=True, errors="replace")
        if run.returncode != 0 and a[0] == "diff":
            sys.exit(f"subpath-scan: git diff failed: {run.stderr.strip()}")
        return run.stdout

    found = added_lines(git, args.base, args.target, args.paths or DEFAULT_PATHS)
    total = 0
    report = []
    for path, lines in sorted(found.items()):
        if args.merged:
            present = {x.strip() for x in git("show", f"{args.merged}:{path}").splitlines()}
            lines = [x for x in lines if x in present]
        if lines:
            total += len(lines)
            report.append((path, lines))
    if args.count:
        print(total)
        return 0
    for path, lines in report:
        print(f"\n{path}")
        for x in lines:
            print(f"   {x[:210]}")
    print(f"\n{total} line(s) in {len(report)} file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
