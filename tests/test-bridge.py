#!/usr/bin/env python3
"""tests for the wake-trigger bridge (bridge/bridge.py). run: python3 tests/test-bridge.py

spins up a tiny local fake hub server implementing
/api/bidipoqo/pending, /claim and /result, and drives bridge.py sync
against it with BRIDGE_BASE_URL. all state is in temp dirs; the real
~/hooks/spool/ and ~/.config/bidipoqo/ are not touched.
"""
import fcntl
import functools
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRIDGE = os.path.join(ROOT, "bridge", "bridge.py")
TOKEN = "test-bridge-token"

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    """record one named assertion; main exits non-zero if any failed."""
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS: %s" % name)
    else:
        FAIL += 1
        print("FAIL: %s %s" % (name, detail))


class FakeHub(http.server.BaseHTTPRequestHandler):
    """local stand-in for the bidipoqo api: pending/claim/result only.

    state is a class attribute swapped per scenario ({events, claims,
    results}); auth is checked exactly like the real bridge endpoints
    (Bearer token) so the wrong-token path is real.
    """
    state = None  # set per test: {"events": [...], "claims": [], "results": []}

    def log_message(self, *args):
        pass

    def _auth_ok(self):
        return self.headers.get("Authorization") == "Bearer " + TOKEN

    def _send(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/api/bidipoqo/pending":
            return self._send(404, {"ok": False, "error": "not found"})
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "unauthorized"})
        return self._send(200, {"ok": True, "events": list(self.state["events"])})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:
            body = {}
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "unauthorized"})
        if self.path == "/api/bidipoqo/claim":
            self.state["claims"].append(body.get("id"))
            return self._send(200, {"ok": True})
        if self.path == "/api/bidipoqo/result":
            self.state["results"].append(body)
            return self._send(200, {"ok": True})
        return self._send(404, {"ok": False, "error": "not found"})


def run_bridge(env):
    """run bridge.py sync as a subprocess with a controlled environment."""
    return subprocess.run([sys.executable, BRIDGE, "sync"],
                          capture_output=True, text=True, env=env)


def write_config(home, token):
    """write a bridge token config (mode 600) under a temp HOME."""
    cfg_dir = os.path.join(home, ".config", "bidipoqo")
    os.makedirs(cfg_dir, exist_ok=True)
    path = os.path.join(cfg_dir, "bridge.json")
    with open(path, "w") as f:
        json.dump({"token": token}, f)
    os.chmod(path, 0o600)


def main():
    """run the suite against the fake hub with HOME pointed at a temp dir.

    covers the fail-silent contract (no config, no token, wrong token,
    locked -- all exit 0 and move nothing) plus the round trip: event
    pulled+claimed, result posted exactly once across two syncs.
    """
    with tempfile.TemporaryDirectory() as tmp:
        home = os.path.join(tmp, "home")
        for d in ("hooks/spool/in", "hooks/spool/out", "hooks/state/wake-trigger"):
            os.makedirs(os.path.join(home, d))
        state = {"events": [], "claims": [], "results": []}
        FakeHub.state = state
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeHub)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base_env = os.environ.copy()
        base_env["HOME"] = home
        base_env["BRIDGE_BASE_URL"] = "http://127.0.0.1:%d" % port

        # 1. no config file at all: clean no-op, exit 0, nothing happens
        r = run_bridge(base_env)
        check("no config: exit 0, no spool files",
              r.returncode == 0 and not os.listdir(os.path.join(home, "hooks/spool/in"))
              and state["claims"] == [] and state["results"] == [],
              r.stdout + r.stderr)

        # 2. config exists but no token: same clean no-op
        cfg_dir = os.path.join(home, ".config", "bidipoqo")
        os.makedirs(cfg_dir, exist_ok=True)
        with open(os.path.join(cfg_dir, "bridge.json"), "w") as f:
            json.dump({}, f)
        r = run_bridge(base_env)
        check("config without token: exit 0, no spool files",
              r.returncode == 0 and not os.listdir(os.path.join(home, "hooks/spool/in")),
              r.stdout + r.stderr)

        # 3. wrong token: server 401s, bridge exits 0, nothing written
        write_config(home, "wrong-token")
        state["events"] = [{"id": "wt-bridge-001", "type": "freeform",
                            "payload_url": "https://example.invalid/x.json"}]
        r = run_bridge(base_env)
        check("wrong token: exit 0, event not pulled",
              r.returncode == 0 and not os.listdir(os.path.join(home, "hooks/spool/in"))
              and state["claims"] == [],
              r.stdout + r.stderr)

        # 4. round trip: pending event lands in spool/in and is claimed
        write_config(home, TOKEN)
        r = run_bridge(base_env)
        event_path = os.path.join(home, "hooks/spool/in/wt-bridge-001.json")
        event = None
        if os.path.exists(event_path):
            with open(event_path) as f:
                event = json.load(f)
        check("round trip: event written to spool/in, claimed",
              r.returncode == 0 and event is not None
              and event.get("type") == "freeform"
              and state["claims"] == ["wt-bridge-001"],
              r.stdout + r.stderr)

        # 5. result upload: a result in spool/out is posted once, then
        # marked uploaded and never re-posted
        result = {"id": "wt-bridge-001", "type": "freeform", "status": "ok",
                  "summary": "done: replied with a one-sentence hello",
                  "details": {}, "extra_outputs": []}
        with open(os.path.join(home, "hooks/spool/out/wt-bridge-001.json"), "w") as f:
            json.dump(result, f)
        r = run_bridge(base_env)
        uploaded_path = os.path.join(home, "hooks/state/wake-trigger/bridge-uploaded")
        uploaded = ""
        if os.path.exists(uploaded_path):
            with open(uploaded_path) as f:
                uploaded = f.read()
        check("result upload: posted once, id recorded",
              r.returncode == 0 and len(state["results"]) == 1
              and state["results"][0].get("id") == "wt-bridge-001"
              and state["results"][0].get("result") == result
              and "wt-bridge-001" in uploaded,
              r.stdout + r.stderr)
        r = run_bridge(base_env)
        check("result upload: second sync does not re-post",
              r.returncode == 0 and len(state["results"]) == 1,
              r.stdout + r.stderr)

        # 6. locked: another sync holds the flock, this one skips cleanly
        lock_path = os.path.join(home, "hooks/state/wake-trigger/bridge.lock")
        state["events"] = [{"id": "wt-bridge-002", "type": "freeform"}]
        with open(lock_path, "a+") as lock_f:
            fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            r = run_bridge(base_env)
            check("locked: exit 0, event not pulled while locked",
                  r.returncode == 0
                  and not os.path.exists(os.path.join(home, "hooks/spool/in/wt-bridge-002.json"))
                  and "wt-bridge-002" not in state["claims"],
                  r.stdout + r.stderr)
            fcntl.flock(lock_f, fcntl.LOCK_UN)

        # 7. usage error (no subcommand) still exits 0 — never breaks a caller
        r = subprocess.run([sys.executable, BRIDGE],
                           capture_output=True, text=True, env=base_env)
        check("no subcommand: exit 0", r.returncode == 0, r.stdout + r.stderr)

        httpd.shutdown()

    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
