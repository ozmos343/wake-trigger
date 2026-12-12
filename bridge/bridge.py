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
        report chain turns claimed locally (spool/processing events
        carrying manifest.chain) to /api/bidipoqo/chain-turn once per
        job id, so /status reads working while a continuation runs.
        then scan ~/hooks/spool/out/ for result files whose content
        hash differs from ~/hooks/state/wake-trigger/bridge-uploaded
        and POST each to /api/bidipoqo/result {id, result, chain?,
        origin?}, recording the hash on success. hash-based re-post is
        the chaining fix: a chain turn's result can be updated, and
        exactly-once-per-id would silently drop chain progress. chain
        metadata is read off the signed processing event, mechanical,
        not worker-dependent.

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
import hashlib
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
CHAIN_REPORTED_FILE = "~/hooks/state/wake-trigger/bridge-chain-reported"
SPOOL_PROCESSING = "~/hooks/spool/processing"
SPOOL_IN = "~/hooks/spool/in"
SPOOL_OUT = "~/hooks/spool/out"
REQUEST_TIMEOUT = 5
TOTAL_BUDGET_SECONDS = 10
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def eprint(*args):
    print(*args, file=sys.stderr)


def base_url():
    """api origin: BRIDGE_BASE_URL override (tests only) or the ec2 api mount.

    the default already includes the /bidipoqo router mount; endpoint
    paths appended to it carry the app's own /api/bidipoqo prefix.
    """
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
    """one authenticated json request to the bidipoqo api.

    returns (status, parsed body). http and transport failures raise
    RuntimeError with the detail inline; callers treat any raise as
    fail-silent (stderr only, exit 0) because the bridge must never
    break or slow the hook poll that invokes it.
    """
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
    """write json via temp file in the same dir, then rename into place.

    a pulled event must appear in spool/in whole or not at all: the hook
    claims whatever *.json it finds there on its next 5s poll.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def load_uploaded(path):
    """result id -> content hash already pushed to the api.

    state lines are "<id> <sha256>". legacy lines are a bare id
    (exactly-once era): the hash is unknown, recorded as None, and
    the sync migrates them by recording the current file hash
    without re-posting -- existing results stay exactly-once, and
    only a later content change re-posts.
    """
    uploaded = {}
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if not parts:
                    continue
                uploaded[parts[0]] = parts[1] if len(parts) > 1 else None
    return uploaded


def save_uploaded(path, uploaded):
    """rewrite the uploaded state atomically (id + hash per line)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        for result_id in sorted(uploaded):
            digest = uploaded[result_id]
            f.write("%s %s\n" % (result_id, digest) if digest
                    else result_id + "\n")
    os.replace(tmp, path)


def load_id_set(path):
    """append-only id set state file (chain-turn reports)."""
    ids = set()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            ids = {line.strip() for line in f if line.strip()}
    return ids


def event_chain_metadata(spool_processing, job_id):
    """{chain, origin} from the signed processing event, or {}.

    the manifest is signature-covered, so linkage read from it is
    mechanical fact, not worker self-report. a missing/malformed
    event yields {} and the result posts without metadata (the api
    falls back to result.details.chain).
    """
    path = os.path.join(spool_processing, job_id + ".json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            event = json.load(f)
        manifest = event.get("manifest") or {}
        meta = {}
        if isinstance(manifest.get("chain"), dict):
            meta["chain"] = manifest["chain"]
        if isinstance(manifest.get("origin"), str):
            meta["origin"] = manifest["origin"]
        return meta
    except Exception:
        return {}


def cmd_sync():
    """one bridge sync run: pull pending events, push new results.

    guards, in order: no token configured is a clean no-op (the web path
    simply is not set up); a non-blocking flock means a concurrent sync
    skips rather than queues, since the next hook poll retries in ~5s
    anyway. the whole run shares one ~10s deadline so it can never
    stall the hook. always returns 0.
    """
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
    """the sync body, run under the lock with a shared deadline.

    pull: GET pending, atomic-write each event to spool/in, then claim
    it. write-before-claim is deliberate: if the claim fails the event
    is already local and the next poll re-claims it, whereas claiming
    first could lose the event entirely. ids are checked against
    SAFE_ID before becoming filenames -- the api response is not trusted
    to name local files. push: POST each spool/out result not in
    bridge-uploaded, recording the id only after a 200, so a failed
    upload is retried next poll instead of being marked done.
    every failure is logged to stderr and swallowed; returns 0.
    """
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

    # 2. report chain turns claimed locally, once per job id, so
    # /status reads working while a continuation turn runs instead of
    # waiting-on-needs on the previous turn's result.
    try:
        spool_processing = os.path.expanduser(SPOOL_PROCESSING)
        reported_path = os.path.expanduser(CHAIN_REPORTED_FILE)
        reported = load_id_set(reported_path)
        if os.path.isdir(spool_processing):
            for name in sorted(os.listdir(spool_processing)):
                if remaining() <= 0:
                    break
                if not name.endswith(".json") or ".tmp." in name:
                    continue
                job_id = name[:-len(".json")]
                if not SAFE_ID.match(job_id) or job_id in reported:
                    continue
                meta = event_chain_metadata(spool_processing, job_id)
                if "chain" not in meta:
                    continue
                try:
                    status, _body = http_json(
                        "POST", base + "/api/bidipoqo/chain-turn", token,
                        dict({"id": job_id}, **meta),
                        timeout=min(REQUEST_TIMEOUT, remaining()))
                except Exception as exc:
                    eprint("bridge: chain-turn report failed for %s: %s"
                           % (job_id, exc))
                    continue
                if status != 200:
                    eprint("bridge: chain-turn report for %s returned %d"
                           % (job_id, status))
                    continue
                try:
                    os.makedirs(state_dir, exist_ok=True)
                    with open(reported_path, "a", encoding="utf-8") as f:
                        f.write(job_id + "\n")
                    reported.add(job_id)
                except OSError as exc:
                    eprint("bridge: cannot record chain report for %s: %s"
                           % (job_id, exc))
    except Exception as exc:
        eprint("bridge: chain-turn sync failed: %s" % exc)

    # 3. push results whose content changed since last upload.
    try:
        uploaded = load_uploaded(uploaded_path)
        if not os.path.isdir(spool_out):
            return 0
        dirty_state = False
        for name in sorted(os.listdir(spool_out)):
            if remaining() <= 0:
                break
            if not name.endswith(".json") or ".tmp." in name:
                continue
            result_id = name[:-len(".json")]
            if not SAFE_ID.match(result_id):
                continue
            path = os.path.join(spool_out, name)
            try:
                with open(path, "rb") as f:
                    raw = f.read()
                digest = hashlib.sha256(raw).hexdigest()
                result = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                eprint("bridge: cannot read result %s: %s" % (name, exc))
                continue
            known = uploaded.get(result_id, False)
            if known == digest:
                continue
            if known is None:
                # legacy exactly-once line: migrate by recording the
                # current hash without re-posting.
                uploaded[result_id] = digest
                dirty_state = True
                continue
            meta = event_chain_metadata(
                os.path.expanduser(SPOOL_PROCESSING), result_id)
            try:
                status, _body = http_json(
                    "POST", base + "/api/bidipoqo/result", token,
                    dict({"id": result_id, "result": result}, **meta),
                    timeout=min(REQUEST_TIMEOUT, remaining()))
            except Exception as exc:
                eprint("bridge: result upload failed for %s: %s" % (result_id, exc))
                continue
            if status != 200:
                eprint("bridge: result upload for %s returned %d" % (result_id, status))
                continue
            uploaded[result_id] = digest
            dirty_state = True
        if dirty_state:
            try:
                save_uploaded(uploaded_path, uploaded)
            except OSError as exc:
                eprint("bridge: cannot record uploads: %s" % exc)
    except Exception as exc:
        eprint("bridge: result sync failed: %s" % exc)
    return 0


def main():
    """cli entry point: the only subcommand is `sync`.

    even a usage error returns 0: this runs at the top of every hook
    poll, and nothing about the bridge may ever break that poll.
    """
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
