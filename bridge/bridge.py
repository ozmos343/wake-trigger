#!/usr/bin/env python3
"""wake-trigger bridge — vm-side poller between the hub api and the spool.

the spool lives on this vm (~/hooks/spool/in|out) and the bidipoqo api
runs on the ec2 box, mounted under /bidipoqo on the general-purpose
api router (https://api.casuconsulto.click/bidipoqo) — neither can
see the other's filesystem. this script is the bridge: it pulls signed
events down from the api and pushes results back up, so the hook only
ever has to poll local files.

  sync: GET /api/bidipoqo/pending, atomic-write each event to
        ~/hooks/spool/in/<id>.json, then POST /api/bidipoqo/claim {id}.
        then scan ~/hooks/spool/out/ for result files not yet in
        ~/hooks/state/wake-trigger/bridge-uploaded and POST each to
        /api/bidipoqo/result {id, result}, marking it uploaded on success.

python3 stdlib only (urllib, fcntl). no deps, no secrets in the script:
the bridge token comes only from ~/.config/bidipoqo/bridge.json
(mode 600, {"token": "..."}), written when the service was set up. a
missing or unreadable config file is a clean no-op, exit 0.

failure behaviour: always exit 0, never raise, never slow the hook.
total budget ~10s; any error fails silent (stderr only). a flock
lockfile at ~/hooks/state/wake-trigger/bridge.lock skips the run if
another sync is already in progress.

usage: python3 bridge/bridge.py sync
env (test only): BRIDGE_BASE_URL overrides the api origin, e.g.
http://127.0.0.1:PORT against a local fake server.
"""
import fcntl
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api.casuconsulto.click/bidipoqo"
CONFIG_PATH = "~/.config/bidipoqo/bridge.json"
STATE_DIR = "~/hooks/state/wake-trigger"
LOCK_FILE = "~/hooks/state/wake-trigger/bridge.lock"
UPLOADED_FILE = "~/hooks/state/wake-trigger/bridge-uploaded"
SPOOL_IN = "~/hooks/spool/in"
SPOOL_OUT = "~/hooks/spool/out"
REQUEST_TIMEOUT = 5
TOTAL_BUDGET_SECONDS = 10
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def eprint(*args):
    print(*args, file=sys.stderr)


def base_url():
    return os.environ.get("BRIDGE_BASE_URL", "").strip() or DEFAULT_BASE_URL


def load_token():
    """token from the config file only. None means no-op, not an error."""
    try:
        path = os.path.expanduser(CONFIG_PATH)
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        token = (cfg or {}).get("token", "")
        if isinstance(token, str) and token.strip():
            return token.strip()
    except Exception as exc:
        eprint("bridge: cannot read token config: %s" % exc)
    return None


def http_json(method, url, token, body=None, timeout=REQUEST_TIMEOUT):
    req = urllib.request.Request(url, method=method)
    req.add_header("Authorization", "Bearer " + token)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        raise RuntimeError("http %d %s %s" % (exc.code, method, detail))
    except urllib.error.URLError as exc:
        raise RuntimeError("request failed: %s" % exc)


def atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def load_uploaded(path):
    uploaded = set()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            uploaded = {line.strip() for line in f if line.strip()}
    return uploaded


def cmd_sync():
    deadline = time.monotonic() + TOTAL_BUDGET_SECONDS
    token = load_token()
    if not token:
        # no config yet (operator has not written one) — clean no-op.
        return 0
    state_dir = os.path.expanduser(STATE_DIR)
    os.makedirs(state_dir, exist_ok=True)
    lock_path = os.path.expanduser(LOCK_FILE)
    try:
        lock_f = open(lock_path, "a+")
    except OSError as exc:
        eprint("bridge: cannot open lockfile: %s" % exc)
        return 0
    try:
        try:
            fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            # another sync is running — skip, do not queue.
            return 0
        try:
            return _sync(token, deadline)
        finally:
            try:
                fcntl.flock(lock_f, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        lock_f.close()


def _sync(token, deadline):
    def remaining():
        return max(0.0, deadline - time.monotonic())

    base = base_url().rstrip("/")
    spool_in = os.path.expanduser(SPOOL_IN)
    spool_out = os.path.expanduser(SPOOL_OUT)
    state_dir = os.path.expanduser(STATE_DIR)
    uploaded_path = os.path.expanduser(UPLOADED_FILE)

    # 1. pull pending events, write to spool/in, claim each one.
    try:
        if remaining() <= 0:
            return 0
        status, body = http_json("GET", base + "/api/bidipoqo/pending",
                                 token, timeout=min(REQUEST_TIMEOUT, remaining()))
        if status != 200 or not isinstance(body, dict) or not body.get("ok"):
            eprint("bridge: pending returned unexpected response: %r" % (body,))
            return 0
        events = body.get("events") or []
        if not isinstance(events, list):
            eprint("bridge: pending events is not a list")
            return 0
        for event in events:
            if remaining() <= 0:
                break
            if not isinstance(event, dict):
                continue
            event_id = event.get("id")
            if not isinstance(event_id, str) or not SAFE_ID.match(event_id):
                eprint("bridge: skipping event with bad id: %r" % (event_id,))
                continue
            try:
                atomic_write_json(os.path.join(spool_in, event_id + ".json"), event)
            except OSError as exc:
                eprint("bridge: cannot write spool event %s: %s" % (event_id, exc))
                continue
            try:
                if remaining() <= 0:
                    break
                http_json("POST", base + "/api/bidipoqo/claim", token,
                          {"id": event_id},
                          timeout=min(REQUEST_TIMEOUT, remaining()))
            except Exception as exc:
                # event is already in the spool; the next poll will
                # see it as pending again and re-claim. not fatal.
                eprint("bridge: claim failed for %s: %s" % (event_id, exc))
    except Exception as exc:
        eprint("bridge: pending sync failed: %s" % exc)
        return 0

    # 2. push results not yet uploaded.
    try:
        uploaded = load_uploaded(uploaded_path)
        if not os.path.isdir(spool_out):
            return 0
        for name in sorted(os.listdir(spool_out)):
            if remaining() <= 0:
                break
            if not name.endswith(".json") or ".tmp." in name:
                continue
            result_id = name[:-len(".json")]
            if not SAFE_ID.match(result_id) or result_id in uploaded:
                continue
            path = os.path.join(spool_out, name)
            try:
                with open(path, "r", encoding="utf-8") as f:
                    result = json.load(f)
            except Exception as exc:
                eprint("bridge: cannot read result %s: %s" % (name, exc))
                continue
            try:
                status, _body = http_json(
                    "POST", base + "/api/bidipoqo/result", token,
                    {"id": result_id, "result": result},
                    timeout=min(REQUEST_TIMEOUT, remaining()))
            except Exception as exc:
                eprint("bridge: result upload failed for %s: %s" % (result_id, exc))
                continue
            if status != 200:
                eprint("bridge: result upload for %s returned %d" % (result_id, status))
                continue
            try:
                os.makedirs(state_dir, exist_ok=True)
                with open(uploaded_path, "a", encoding="utf-8") as f:
                    f.write(result_id + "\n")
                uploaded.add(result_id)
            except OSError as exc:
                eprint("bridge: cannot record upload for %s: %s" % (result_id, exc))
    except Exception as exc:
        eprint("bridge: result sync failed: %s" % exc)
    return 0


def main():
    if len(sys.argv) != 2 or sys.argv[1] != "sync":
        eprint("usage: bridge.py sync")
        return 0
    try:
        return cmd_sync()
    except Exception as exc:
        # never raise, never break the hook that calls us.
        eprint("bridge: unexpected failure: %s" % exc)
        return 0


if __name__ == "__main__":
    sys.exit(main())
