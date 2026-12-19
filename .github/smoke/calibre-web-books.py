"""Print how many books Calibre-Web's library holds, then the newest ones with
their files. Usage: python3 calibre-web-books.py [COUNT]"""
import os
import sqlite3
import sys

LIBRARY = "/library/calibre-web"
count = int(sys.argv[1]) if len(sys.argv) > 1 else 5
db = sqlite3.connect(f"file:{LIBRARY}/metadata.db?mode=ro", uri=True)
print("books:", db.execute("SELECT count(*) FROM books").fetchone()[0])
for book_id, title, path in db.execute(
        "SELECT id, title, path FROM books ORDER BY id DESC LIMIT ?", (count,)):
    files = []
    for fmt, name in db.execute("SELECT format, name FROM data WHERE book = ?", (book_id,)):
        f = os.path.join(LIBRARY, path, f"{name}.{fmt.lower()}")
        size = f"{os.path.getsize(f) / 1e6:.1f} MB" if os.path.exists(f) else "missing"
        files.append(f"{fmt} {size}")
    print(f"  book {book_id}: {title[:60]} | {', '.join(files) or 'no file'}")
