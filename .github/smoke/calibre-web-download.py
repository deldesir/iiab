"""Start a "Download to IIAB" job through Calibre-Web's own /media route and
follow it until it ends. Usage: python3 download.py URL [MINUTES]"""
import json
import re
import subprocess
import sys
import time

import requests

BASE = "http://127.0.0.1:8083"
url = sys.argv[1]
minutes = int(sys.argv[2]) if len(sys.argv) > 2 else 15


def token(text):
    m = re.search(r'name="csrf_token" value="([^"]+)"', text) or \
        re.search(r'name="csrf-token" content="([^"]+)"', text)
    return m.group(1) if m else None


s = requests.Session()
r = s.get(BASE + "/login")
r = s.post(BASE + "/login", data={"username": "Admin", "password": "changeme",
                                  "csrf_token": token(r.text), "submit": ""})
print("login:", r.status_code, "logged in" if "logout" in r.text.lower() else "NOT logged in")
page = s.get(BASE + "/")
r = s.post(BASE + "/media", data={"mediaURL": url, "serverURL": BASE + "/media",
                                  "csrf_token": token(page.text)},
           headers={"X-CSRFToken": token(page.text) or ""})
print("POST /media:", r.status_code, r.text.strip()[:200])

seen_lb = set()
deadline = time.time() + minutes * 60
last = None
idle_since = None
while time.time() < deadline:
    for _ in range(5):
        ps = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout
        for line in ps.splitlines():
            if re.search(r"/lb (download|database)|lb-wrapper|pip install", line) \
                    and "calibre-web-download" not in line and line not in seen_lb:
                seen_lb.add(line)
                print("process:", line[:220], flush=True)
        time.sleep(1)
    rows = s.get(BASE + "/ajax/emailstat").json()
    state = [(re.sub("<[^>]+>", "", t.get("taskMessage", ""))[:80], t.get("status"), t.get("progress")) for t in rows]
    if state != last:
        print(time.strftime("%H:%M:%S"), json.dumps(state), flush=True)
        last = state
    busy = [t for t in rows if t.get("stat") in (0, 2)]
    if rows and not busy:
        idle_since = idle_since or time.time()
        if time.time() - idle_since > 30:
            break
    else:
        idle_since = None
print("final:")
for t in s.get(BASE + "/ajax/emailstat").json():
    print(" ", t.get("status"), t.get("progress"), re.sub("<[^>]+>", "", t.get("taskMessage", ""))[:200], "| error:", re.sub("<[^>]+>", "", str(t.get("error")))[:300])
