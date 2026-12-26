"""Upload a PDF, a picture and a video through Calibre-Web's own form, and check the cover each one gets.

pdf-covers.py EXPECT [FILE.pdf...]   EXPECT: first-page or default, for the PDFs
The PDF made here has a red first page and a blue second one, the picture is green and the video yellow, so
the colour of a cover tells where it comes from. FILE.pdf: other PDFs, which only need a cover of their own.
FILM=none: the video is known to get no cover here. The books are deleted again. Run it with the Python of Calibre-Web's .venv. Exit 1 when a cover is wrong.
"""
import filecmp
import os
import re
import sqlite3
import subprocess
import sys
import tempfile

import requests
from wand.image import Image

LIB, SRC, B = "/library/calibre-web/", "/usr/local/calibre-web-py3/", "http://127.0.0.1/books"
expect, more = sys.argv[1], sys.argv[2:]
work = tempfile.mkdtemp(prefix="covers")


def pdf(path):
    pages = [b"1 0 0 rg 0 0 400 600 re f 1 g BT /F 40 Tf 60 500 Td (First page) Tj ET",
             b"0 0 1 rg 0 0 400 600 re f 1 g BT /F 40 Tf 60 500 Td (Second page) Tj ET"]
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R 5 0 R]/Count 2>>"]
    for n, page in enumerate(pages):
        objects.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 600]/Contents %d 0 R"
                       b"/Resources<</Font<</F 7 0 R>>>>>>" % (4 + 2 * n))
        objects.append(b"<</Length %d>>stream\n%s\nendstream" % (len(page), page))
    objects.append(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")
    out, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objects, 1):
        at.append(len(out))
        out += b"%d 0 obj%s\nendobj\n" % (n, o)
    end = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(at) + 1) + b"".join(b"%010d 00000 n \n" % a for a in at)
    out += b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(at) + 1, end)
    open(path, "wb").write(out)


def colour(path):
    with Image(filename=path) as img:
        size = "%dx%d" % img.size
        img.resize(1, 1)
        c = img[0, 0]
        r, g, b = c.red, c.green, c.blue
    name = ("red" if r > .7 and g < .3 and b < .3 else "blue" if b > .7 and r < .3 else
            "yellow" if r > .7 and g > .7 and b < .3 else "green" if g > .4 and r < .3 and b < .3 else "other")
    return size, name


def token(text):
    return re.search(r'name="csrf_token" value="([^"]+)"', text).group(1)


ff = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i"]
pdf(work + "/two-pages.pdf")
subprocess.run(ff + ["color=0x00A000:s=300x400", "-frames:v", "1", work + "/picture.jpg"], check=True, stdin=subprocess.DEVNULL)
subprocess.run(ff + ["color=yellow:s=320x240:d=12:r=10", "-pix_fmt", "yuv420p", work + "/film.mp4"], check=True, stdin=subprocess.DEVNULL)

s = requests.Session()
r = s.post(B + "/login", data={"username": "Admin", "password": "changeme", "csrf_token": token(s.get(B + "/login").text), "submit": ""})
assert "logout" in r.text.lower(), "login failed"
bad = 0
film = os.environ.get("FILM", "yellow")
default = "red" if expect == "first-page" else "default"
for path, want in [(work + "/two-pages.pdf", default), (work + "/picture.jpg", "green"), (work + "/film.mp4", film)] + [(f, expect) for f in more]:
    db = sqlite3.connect("file:%smetadata.db?mode=ro" % LIB, uri=True)
    last = db.execute("select coalesce(max(id), 0) from books").fetchone()[0]
    t = token(s.get(B + "/").text)
    with open(path, "rb") as f:
        r = s.post(B + "/upload", data={"csrf_token": t}, files={"btn-upload": (os.path.basename(path), f)}, headers={"X-CSRFToken": t})
    row = db.execute("select id, path from books where id > ?", (last,)).fetchone()
    if row is None:
        print("WRONG  %-28s HTTP %s, no book" % (os.path.basename(path), r.status_code))
        bad += 1
        continue
    # the cover as a browser gets it, and the file
    kept = os.path.join(LIB, row[1], "cover.jpg")
    web = s.get("%s/cover/%d/og" % (B, row[0]))
    if not os.path.isfile(kept):
        size, got = "", "none"
    elif filecmp.cmp(kept, SRC + "cps/static/generic_cover.jpg", shallow=False):
        size, got = "", "default"
    else:
        size, got = colour(kept)
    ok = got == want or (want == "first-page" and got != "default")
    if got != "none":
        ok = ok and web.status_code == 200 and web.headers["Content-Type"].startswith("image/")
    bad += not ok
    print("%-6s %-28s cover: %-8s %-10s wanted: %-10s GET cover: %s, %d bytes" % (
        "ok" if ok else "WRONG", os.path.basename(path), got, size, want, web.status_code, len(web.content)))
    t = token(s.get(B + "/").text)
    s.post("%s/delete/%d" % (B, row[0]), data={"csrf_token": t}, headers={"X-CSRFToken": t})
print("covers: %s" % ("all as wanted" if not bad else "%d WRONG" % bad))
sys.exit(1 if bad else 0)
