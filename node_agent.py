#!/usr/bin/env python3
"""BlazeNodes node agent (stdlib only).
Creates KVM VMs or LXC containers on demand, opens a free Cloudflare quick tunnel (trycloudflare.com),
and registers the tunnel URL with the main panel. Usage:  ./start.sh   (or: python3 node_agent.py)"""
import base64, fcntl, hashlib, hmac, json, os, platform, pty, re, select, shutil, signal, socket, stat, struct, subprocess, sys, tempfile, termios, threading, time, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, "config.json")))
KIND, TOKEN, PANEL, PORT = CFG["kind"], CFG["token"], (CFG.get("panel") or "").rstrip("/"), int(os.environ.get("PORT", CFG.get("port", 9100)))
DATA = os.path.abspath(os.path.join(HERE, CFG.get("data_dir", "data")))
os.makedirs(DATA, exist_ok=True)
UA = "BlazeNodes-Node/1.0"
NAME_RE, PW_RE = re.compile(r"^fn-[a-f0-9]{8}$"), re.compile(r"^[A-Za-z0-9]{12,64}$")
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
LOCK, ENVLOCK = threading.Lock(), threading.Lock()
STATE = {"url": CFG.get("url", ""), "started": time.time()}

if KIND == "kvm":
    for k, v in {"FN_DATA_DIR": DATA, "FN_BASE_IMAGE": os.path.join(DATA, "images", "base.qcow2"), "FN_BACKEND": "qemu", "FN_PUBLIC_HOST": "127.0.0.1",
                 "FN_FORWARD_BIND": "127.0.0.1", "FN_PORT_BASE": "21000", "FN_PORT_RANGE": "2000", "FN_MAX_VMS": "9999", "FN_DRY_RUN": "0"}.items(): os.environ.setdefault(k, v)
    sys.path.insert(0, HERE)
    import provisioner as P

REG_FILE = os.path.join(DATA, "registry.json")
def reg_load():
    try: return json.load(open(REG_FILE))
    except Exception: return {}
def reg_save(r):
    tmp = REG_FILE + ".tmp"; json.dump(r, open(tmp, "w")); os.chmod(tmp, 0o600); os.replace(tmp, REG_FILE)

def lxc_bin():
    b = shutil.which("incus") or shutil.which("lxc")
    if not b: raise RuntimeError("Neither incus nor lxc is installed on this node. Run ./setup.sh")
    return b

def sh(cmd, timeout=120, inp=None, check=True):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=inp)
    if check and r.returncode != 0: raise RuntimeError(f"{os.path.basename(cmd[0])} failed: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout

def create(d):
    name, pw = str(d.get("name", "")), str(d.get("password", ""))
    if not NAME_RE.match(name) or not PW_RE.match(pw): raise ValueError("Bad name or password format.")
    vcpus, ram, disk = int(d.get("vcpus", 2)), int(d.get("ram_mb", 2048)), int(d.get("disk_gb", 10))
    if not (1 <= vcpus <= 64 and 256 <= ram <= 524288 and 1 <= disk <= 4000): raise ValueError("Specs out of range.")
    with LOCK:
        r = reg_load()
        if name in r: raise ValueError("Already exists.")
        r[name] = {"virt": KIND, "password": pw, "vcpus": vcpus, "ram_mb": ram, "disk_gb": disk, "port": 0, "created": int(time.time())}
        if KIND == "kvm": r[name]["port"] = P.pick_port({v["port"] for v in r.values() if v.get("port")})
        reg_save(r)
    try:
        if KIND == "kvm":
            with ENVLOCK:
                os.environ.update(FN_VM_VCPUS=str(vcpus), FN_VM_RAM_MB=str(ram), FN_VM_DISK_GB=str(disk))
                P.create_vm(name, pw, r[name]["port"])
        else:
            b = lxc_bin(); image = os.environ.get("BN_LXC_IMAGE") or ("images:ubuntu/22.04" if "incus" in b else "ubuntu:22.04")
            sh([b, "launch", image, name, "-c", f"limits.cpu={vcpus}", "-c", f"limits.memory={ram}MiB", "-d", f"root,size={disk}GiB"], timeout=900)
            for _ in range(40):
                if subprocess.run([b, "exec", name, "--", "true"], capture_output=True).returncode == 0: break
                time.sleep(2)
            sh([b, "exec", name, "--", "chpasswd"], inp=f"root:{pw}\n", timeout=60)
    except Exception:
        try: destroy({"name": name})
        except Exception: pass
        raise
    return {"ok": True}

def destroy(d):
    name = str(d.get("name", ""))
    if not NAME_RE.match(name): raise ValueError("Bad name.")
    with LOCK:
        r = reg_load(); e = r.get(name, {})
        try:
            if KIND == "kvm": P.destroy_vm(name, e.get("port"), None)
            else: sh([lxc_bin(), "delete", name, "--force"], timeout=120, check=False)
        finally:
            r.pop(name, None); reg_save(r)
    return {"ok": True}

def power(d):
    name, act = str(d.get("name", "")), d.get("action")
    if KIND != "lxc" or act not in ("start", "stop", "restart") or not NAME_RE.match(name): raise ValueError("Unsupported.")
    sh([lxc_bin(), act, name] + (["--force"] if act == "stop" else []), timeout=90); return {"ok": True}

def stats():
    mem = {}
    try:
        for l in open("/proc/meminfo"): k, v = l.split(":"); mem[k] = int(v.split()[0]) // 1024
    except Exception: pass
    du = shutil.disk_usage(DATA)
    return {"load": [round(x, 2) for x in os.getloadavg()], "cpus": os.cpu_count(), "memTotalMb": mem.get("MemTotal", 0),
            "memUsedMb": mem.get("MemTotal", 0) - mem.get("MemAvailable", 0), "diskTotalGb": round(du.total / 2**30, 1), "diskUsedGb": round(du.used / 2**30, 1),
            "vms": len(reg_load()), "kind": KIND, "kvm": os.access("/dev/kvm", os.R_OK | os.W_OK), "uptime": int(time.time() - STATE["started"])}

def restore():
    if KIND != "kvm": return
    for name, e in reg_load().items():
        try:
            if not P._pid(name) and os.path.isfile(os.path.join(DATA, "vms", name, "disk.qcow2")):
                os.environ.update(FN_VM_VCPUS=str(e["vcpus"]), FN_VM_RAM_MB=str(e["ram_mb"]), FN_VM_DISK_GB=str(e["disk_gb"]))
                P.run(P._qemu_cmd(name, e["port"]), timeout=60)
        except Exception as ex: print("restore failed", name, ex)

# ---- websocket helpers ----
def ws_read(rf):
    h = rf.read(2)
    if len(h) < 2: return None
    op, ln, masked = h[0] & 0x0F, h[1] & 0x7F, h[1] & 0x80
    if ln == 126: ln = struct.unpack(">H", rf.read(2))[0]
    elif ln == 127: ln = struct.unpack(">Q", rf.read(8))[0]
    if ln > 1_000_000: return None
    mask = rf.read(4) if masked else None
    data = rf.read(ln)
    if len(data) < ln: return None
    if mask: data = bytes(x ^ mask[i % 4] for i, x in enumerate(data))
    return op, data
def ws_frame(op, data):
    n = len(data); head = bytes([0x80 | op])
    head += bytes([n]) if n < 126 else bytes([126]) + struct.pack(">H", n) if n < 65536 else bytes([127]) + struct.pack(">Q", n)
    return head + data

def verify_ticket(t):
    try:
        p, sig = t.split(".")
        if not hmac.compare_digest(hmac.new(TOKEN.encode(), p.encode(), hashlib.sha256).hexdigest(), sig): return None
        d = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        return d["vm"] if d["exp"] > time.time() else None
    except Exception: return None

class H(BaseHTTPRequestHandler):
    server_version = "BlazeNode"
    def log_message(self, *a): pass
    def out(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def authed(self): return hmac.compare_digest((self.headers.get("Authorization") or "").encode(), ("Bearer " + TOKEN).encode())
    def do_GET(self):
        p = urlparse(self.path)
        if p.path == "/term": return self.term(parse_qs(p.query))
        if p.path == "/": return self.out(200, {"ok": True, "service": "BlazeNodes node", "kind": KIND})
        if p.path == "/v1/stats" and self.authed(): return self.out(200, stats())
        self.out(401 if p.path.startswith("/v1") else 404, {"error": "Unauthorized." if p.path.startswith("/v1") else "Not found."})
    def do_POST(self):
        if not self.authed(): return self.out(401, {"error": "Unauthorized."})
        try:
            n = int(self.headers.get("Content-Length") or 0); d = json.loads(self.rfile.read(n) or b"{}")
            fn = {"/v1/create": create, "/v1/destroy": destroy, "/v1/power": power}.get(urlparse(self.path).path)
            if not fn: return self.out(404, {"error": "Not found."})
            self.out(200, fn(d))
        except (ValueError, RuntimeError, subprocess.TimeoutExpired) as e: self.out(400, {"error": str(e) or "Timed out."})
        except Exception as e: print("ERROR", repr(e)); self.out(500, {"error": "Node error: " + str(e)[:200]})

    def term(self, q):
        name = verify_ticket(q.get("ticket", [""])[0]); key = self.headers.get("Sec-WebSocket-Key")
        e = reg_load().get(name or "")
        if not name or not e or not key or "websocket" not in (self.headers.get("Upgrade") or "").lower(): return self.out(401, {"error": "Invalid or expired ticket."})
        cols = max(20, min(400, int(q.get("cols", ["80"])[0] or 80))); rows = max(5, min(200, int(q.get("rows", ["24"])[0] or 24)))
        master, slave = pty.openpty(); fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin:/snap/bin"), "TERM": "xterm-256color", "LANG": "C.UTF-8", "HOME": os.environ.get("HOME", "/tmp")}
        askpass = None
        if KIND == "kvm":
            fd, askpass = tempfile.mkstemp(prefix="bnask"); os.write(fd, b"#!/bin/sh\necho \"$BN_PW\"\n"); os.close(fd); os.chmod(askpass, 0o700)
            env.update(SSH_ASKPASS=askpass, SSH_ASKPASS_REQUIRE="force", BN_PW=e["password"], DISPLAY=":0")
            cmd = ["ssh", "-tt", "-p", str(e["port"]), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
                   "-o", "PreferredAuthentications=password,keyboard-interactive", "-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1", "-o", "ServerAliveInterval=30", "root@127.0.0.1"]
        else:
            cmd = [lxc_bin(), "exec", name, "--env", "TERM=xterm-256color", "--", "sh", "-c", "command -v bash >/dev/null 2>&1 && exec bash -l || exec sh -l"]
        def ctty():
            try: fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            except OSError: pass
        proc = subprocess.Popen(cmd, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True, preexec_fn=ctty, close_fds=True); os.close(slave)
        acc = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.connection.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {acc}\r\n\r\n".encode())
        self.connection.settimeout(3600); wl = threading.Lock(); done = threading.Event()
        def send(op, data):
            with wl: self.connection.sendall(ws_frame(op, data))
        def pump():
            try:
                while not done.is_set():
                    if select.select([master], [], [], 10)[0]:
                        data = os.read(master, 65536)
                        if not data: break
                        send(2, data)
                    elif proc.poll() is not None: break
            except OSError: pass
            finally:
                done.set()
                try: send(8, b"\x03\xe8")
                except Exception: pass
                try: self.connection.shutdown(socket.SHUT_RDWR)
                except Exception: pass
        threading.Thread(target=pump, daemon=True).start()
        try:
            while not done.is_set():
                fr = ws_read(self.rfile)
                if fr is None: break
                op, data = fr
                if op == 8: break
                if op == 9: send(10, data); continue
                if op == 1:
                    try: m = json.loads(data)
                    except Exception: continue
                    if "i" in m: os.write(master, str(m["i"]).encode()[:65536])
                    elif "r" in m: fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", max(5, min(200, int(m["r"][1]))), max(20, min(400, int(m["r"][0]))), 0, 0))
        except (OSError, ValueError): pass
        finally:
            done.set()
            try: proc.terminate(); proc.wait(timeout=3)
            except Exception:
                try: proc.kill()
                except Exception: pass
            try: os.close(master)
            except OSError: pass
            if askpass:
                try: os.unlink(askpass)
                except OSError: pass
            self.close_connection = True

def ensure_cloudflared():
    p = shutil.which("cloudflared") or os.path.join(HERE, "cloudflared")
    if os.path.isfile(p) and os.access(p, os.X_OK): return p
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower(), "amd64")
    url = f"https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-{arch}"
    print("Downloading cloudflared ...", flush=True)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=120) as r, open(p, "wb") as f: shutil.copyfileobj(r, f)
    os.chmod(p, 0o755); return p

def tunnel_loop():
    while True:
        try:
            cf = ensure_cloudflared()
            pr = subprocess.Popen([cf, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}"], stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
            for line in pr.stderr:
                m = re.search(r"https://[a-z0-9-]+\.trycloudflare\.com", line)
                if m and m.group(0) != STATE["url"]:
                    STATE["url"] = m.group(0); banner(); beat()
            pr.wait()
        except Exception as e: print("tunnel error:", e, flush=True)
        STATE["url"] = ""; time.sleep(5)

def banner():
    print("\n" + "=" * 64 + f"\n  BlazeNodes node '{CFG['name']}' ({KIND.upper()}) is online\n  Tunnel URL : {STATE['url']}\n  Panel      : {PANEL or '(not set - paste the URL + token into Admin > Nodes)'}\n"
          + ("  Registered automatically with the panel.\n" if PANEL else "") + "=" * 64 + "\n", flush=True)

def beat():
    if not PANEL: return False
    body = json.dumps({"token": TOKEN, "url": STATE["url"], "stats": stats()}).encode()
    try:
        req = urllib.request.Request(PANEL + "/api/node/heartbeat", data=body, headers={"Content-Type": "application/json", "User-Agent": UA}, method="POST")
        urllib.request.urlopen(req, timeout=15).read(); return True
    except Exception as e: print("panel heartbeat failed:", e, flush=True); return False

def heartbeat_loop():
    while True:
        if STATE["url"] or not CFG.get("tunnel", True): beat()
        time.sleep(25)

if __name__ == "__main__":
    restore()
    if CFG.get("tunnel", True): threading.Thread(target=tunnel_loop, daemon=True).start()
    else: STATE["url"] = CFG.get("url", "")
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    print(f"BlazeNodes {KIND.upper()} node agent listening on 127.0.0.1:{PORT}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
