"""A practice computer: one NVMe disk, UEFI, a live USB stick and an outside USB disk."""
import json, os, re, socket, subprocess, sys, time
import pexpect, pexpect.fdpexpect

WS = os.environ.get("WS", ".")
PROMPT = "PRACTICE# "
KEYS = {" ": "spc", "-": "minus", "\n": "ret", ".": "dot", "/": "slash", ",": "comma", "=": "equal"}


def sh(cmd, check=True):
    print("$", cmd, flush=True)
    return subprocess.run(cmd, shell=True, check=check, text=True)


class VM:
    def __init__(self, name, disk, iso=None, outside=None, append=None, extra="", mem=6144, outfmt="raw"):
        self.name, self.t0 = name, time.time()
        self.run = f"{WS}/run-{name}"
        sh(f"rm -rf {self.run}; mkdir -p {self.run}")
        q = ["qemu-system-x86_64 -machine q35,accel=kvm -cpu host -smp 4", f"-m {mem} -display none -vga std",
             "-drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd",
             f"-drive if=pflash,format=raw,file={WS}/vars.fd",
             f"-drive if=none,id=d0,file={disk},format=raw,cache=writeback,discard=unmap,detect-zeroes=unmap",
             "-device nvme,drive=d0,serial=PRACTICE,bootindex=2", "-device qemu-xhci,id=x",
             "-netdev user,id=n -device virtio-net-pci,netdev=n -device virtio-rng-pci",
             f"-chardev socket,id=s0,path={self.run}/s0,server=on,wait=off,logfile={self.run}/console.txt -serial chardev:s0",
             f"-chardev socket,id=s1,path={self.run}/s1,server=on,wait=off -serial chardev:s1",
             f"-monitor unix:{self.run}/mon,server=on,wait=off", extra]
        if outside:
            q.append(f"-drive if=none,id=o,file={outside},format={outfmt},discard=unmap,detect-zeroes=unmap "
                     "-device usb-storage,drive=o,bus=x.0,removable=off,id=usbout")
        if iso:
            q.append(f"-drive if=none,id=i,file={iso},format=raw,readonly=on "
                     "-device usb-storage,drive=i,bus=x.0,removable=on,bootindex=1")
        if append:
            q.append(f"-kernel {WS}/vmlinuz -initrd {WS}/initrd -append '{append}'")
        self.log = open(f"{self.run}/qemu.log", "w")
        self.p = subprocess.Popen("exec " + " ".join(q), shell=True, stdout=self.log, stderr=self.log)
        for _ in range(50):
            if os.path.exists(f"{self.run}/mon"):
                break
            time.sleep(0.2)
        self.c = None

    def mon(self, cmd):
        s = socket.socket(socket.AF_UNIX); s.settimeout(10); s.connect(f"{self.run}/mon")
        out = b""
        def upto():
            nonlocal out
            while not out.rstrip().endswith(b"(qemu)"):
                out += s.recv(65536)
        upto(); out = b""; s.sendall(cmd.encode() + b"\n"); upto(); s.close()
        return out.decode(errors="replace")

    def shot(self, name):
        try:
            self.mon(f"screendump {self.run}/x.ppm"); time.sleep(0.5)
            sh(f"mkdir -p {WS}/shots; convert {self.run}/x.ppm {WS}/shots/{name}.png", check=False)
        except Exception as e:
            print("no picture", e)

    def type(self, text, enter=True):
        for ch in text + ("\n" if enter else ""):
            k = KEYS.get(ch) or (f"shift-{ch.lower()}" if ch.isupper() else ch)
            self.mon(f"sendkey {k} 30"); time.sleep(0.06)

    def shell(self, wait=240):
        """The root shell on the second serial line."""
        end = time.time() + wait
        while time.time() < end:
            if self.p.poll() is not None:
                raise SystemExit("the machine stopped: " + open(f"{self.run}/qemu.log").read())
            try:
                s = socket.socket(socket.AF_UNIX); s.connect(f"{self.run}/s1")
                c = pexpect.fdpexpect.fdspawn(s.fileno(), encoding="utf-8", codec_errors="replace", timeout=6)
                self.s = s
                c.send("\n")
                c.expect([r"[#$] ?$"]); time.sleep(1)
                c.send("exec bash --norc -i\n"); time.sleep(1)
                c.send(f"export TERM=vt100 PAGER=cat; unset PROMPT_COMMAND; PS1='{PROMPT[:4]}''{PROMPT[4:]}'; stty cols 200 rows 50\n")
                c.expect_exact(PROMPT, timeout=10); time.sleep(0.5)
                c.send("echo re''ady\n"); c.expect_exact("ready\r\n"); c.expect_exact(PROMPT)
                self.c = c
                print(f"[{self.name}] shell after {time.time()-self.t0:.0f} s", flush=True)
                return
            except (pexpect.TIMEOUT, pexpect.EOF, OSError):
                try: s.close()
                except Exception: pass
                time.sleep(3)
        self.shot(f"{self.name}-no-shell")
        raise SystemExit(f"{self.name}: no shell; console: " + open(f"{self.run}/console.txt", errors="replace").read()[-3000:])

    def do(self, cmd, answers=(), timeout=900, show=True, want=None, not_want=None):
        """Runs one line as typed, answers its questions, returns (exit code, what it printed)."""
        c = self.c; t = time.time()
        c.send(cmd + "\n"); c.expect_exact("\n", timeout=20)
        out, left = "", list(answers)
        while True:
            i = c.expect([re.escape(PROMPT) + "$"] + [a[0] for a in left], timeout=timeout)
            out += c.before + ("" if i == 0 else c.after)
            if i == 0:
                break
            a = left.pop(i - 1)
            if callable(a[1]):
                a[1](self)
            else:
                time.sleep(0.5); c.send(a[1] + "\n")
        c.send("echo rc=$?\n"); c.expect(r"rc=(\d+)\r\n", timeout=30); rc = int(c.match.group(1)); c.expect_exact(PROMPT)
        text = tidy(out)
        if show:
            print(f"\n>>> {cmd}\n{text}\n<<< exit {rc}, {time.time()-t:.0f} s", flush=True)
        if want is not None and not re.search(want, text):
            self.shot(f"{self.name}-unexpected"); raise SystemExit(f"FAILED: {cmd!r} did not print {want!r}")
        if not_want is not None and re.search(not_want, text):
            raise SystemExit(f"FAILED: {cmd!r} printed {not_want!r}")
        return rc, text

    def off(self, how="power", wait=120):
        """power: press the button. cut: pull the plug."""
        if how == "cut":
            self.p.kill()
        else:
            self.mon("system_powerdown")
        try:
            self.p.wait(wait)
        except subprocess.TimeoutExpired:
            print("did not stop by itself"); self.p.kill(); self.p.wait()
        if self.c: self.s.close()
        self.c = None

    def wait_off(self, wait=900):
        self.p.wait(wait)


def tidy(s):
    s = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[()=>][A-Z0-9]?", "", s)
    lines = []
    for ln in s.replace("\r\n", "\n").split("\n"):
        parts = [p for p in ln.split("\r") if p.strip()]
        lines.append(" | ".join([parts[0], parts[-1]]) if len(parts) > 2 else (parts[-1] if parts else ""))
    return "\n".join(lines).strip("\n")
