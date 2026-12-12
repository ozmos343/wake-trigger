#!/usr/bin/env python3
"""bidipoqo connector helper — direct local publisher.

this is the main-agent-only submit path. it does NOT use the web api
or the passcode: the passcode gates the web interface, not the main
agent. instead it publishes the way the repo's own tooling does:

  1. write the payload {"message": text} to ~/hooks/payloads/<id>.json
  2. make sure the local payload server is running on 127.0.0.1:8765
     (it serves the payload dir over loopback; the worker resolves
     local.casuconsulto.click to it with WAKE_CURL_RESOLVE)
  3. sign the event with the repo harness sign cli, by path only —
     this helper never reads the private key itself — and write the
     signed event straight into ~/hooks/spool/in/
  4. the hook picks it up within ~5s, the worker verifies and runs it,
     and the result lands in ~/hooks/spool/out/<id>.json

the payload url is http://local.casuconsulto.click:8765/payload/<id>.json.
the host ends with the trusted domain, so the harness host check
passes, and the worker resolves it to loopback per the prompt. ids
are bp-format, the same as the api's, so the bridge posts connector
results back to the api exactly like web results (the /result
endpoint stores by id without requiring a prior event).

commands:
  submit --text "..." [--type freeform|deploy-wordspace]
         [--export-path <path>] [--ttl-seconds 3600] [--input <url> ...]
         [--origin <label>]
                                                sign + spool a job
                                                (default type freeform;
                                                deploy-wordspace payload
                                                is {"export_path": ...}
                                                or {}; origin is the
                                                declared submitter label
                                                signed into the manifest,
                                                default "connector")
  publish-context --name <name>.json --file <path>
                                                publish a context file for
                                                follow-up manifests
  result --id bp-...                          read a job's result (or state)
  wait --id bp-... [--timeout 300]            poll spool/out until done
  list [--limit 10]                           recent results, newest first
  health                                      public api health read
  payload --id bp-...                         public api payload read

submit text is capped at 100000 chars (the api caps web submits at
2000; the local path has no such cap, which is what lets the loop
probe payloads over the cap). the harness itself enforces no size cap.

usage: python3 ~/workspace/custom-connectors/custom.bidipoqo/bin/bidipoqo.py <command> [options]
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone

BASE_URL = "https://api.casuconsulto.click/bidipoqo"
HARNESS = os.path.expanduser("~/workspace/wake-trigger/harness/harness.py")
SERVER = os.path.expanduser("~/workspace/custom-connectors/custom.bidipoqo/bin/payload_server.py")
PAYLOAD_DIR = os.path.expanduser("~/hooks/payloads")
SPOOL_IN = os.path.expanduser("~/hooks/spool/in")
SPOOL_OUT = os.path.expanduser("~/hooks/spool/out")
SPOOL_PROCESSING = os.path.expanduser("~/hooks/spool/processing")
SPOOL_REJECTED = os.path.expanduser("~/hooks/spool/rejected")
STATE_DIR = os.path.expanduser("~/hooks/state/wake-trigger")
SERVER_PORT = 8765
SERVER_HOST = "local.casuconsulto.click"
MAX_TEXT_CHARS = 100000
ID_RE = re.compile(r"^bp-\d{8}-\d{6}-[0-9a-f]{6}$")


def eprint(*args):
    print(*args, file=sys.stderr)


def new_event_id(now=None):
    """bp-YYYYMMDD-HHMMSS-<6 hex> id, same format the api mints.

    shared format is deliberate: the bridge posts connector results back
    to the api by id, and the api validates ids against this shape.
    """
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d-%H%M%S")
    return "bp-%s-%s" % (stamp, uuid.uuid4().hex[:6])


def payload_url(job_id):
    """trusted-domain url the worker downloads this job's payload from.

    local.casuconsulto.click passes the harness host check; the worker
    resolves it to the loopback payload server via WAKE_CURL_RESOLVE
    (hooks/PROMPT.md), so the payload never leaves the vm.
    """
    return "http://%s:%d/payload/%s.json" % (SERVER_HOST, SERVER_PORT, job_id)


def server_health():
    """true iff the loopback payload server answers /health."""
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/health" % SERVER_PORT, timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def ensure_server():
    """start the loopback payload server if it is not already up.

    detached (own session) so it outlives this cli invocation, with
    pid/log under the wake-trigger state dir. submit depends on it: the
    signed event points at its url, so a dead server means the worker's
    payload download fails and the job is rejected.
    """
    if server_health():
        return True
    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(PAYLOAD_DIR, exist_ok=True)
    log_path = os.path.join(STATE_DIR, "payload-server.log")
    pid_path = os.path.join(STATE_DIR, "payload-server.pid")
    log_f = open(log_path, "ab")
    proc = subprocess.Popen(
        [sys.executable, SERVER, "--port", str(SERVER_PORT), "--dir", PAYLOAD_DIR],
        stdin=subprocess.DEVNULL, stdout=log_f, stderr=log_f,
        start_new_session=True, close_fds=True)
    with open(pid_path, "w", encoding="utf-8") as f:
        f.write(str(proc.pid) + "\n")
    for _ in range(25):
        if server_health():
            return True
        time.sleep(0.2)
    eprint("error: payload server did not come up; see %s" % log_path)
    return False


def atomic_write_json(path, obj):
    """write json via temp file in the same dir, then rename into place.

    payload and context files are read by the worker over http while
    this cli may be writing the next one; readers must see whole files.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
    os.rename(tmp, path)


def prune_payloads(max_age_seconds=86400):
    """delete payload files older than a day (best effort).

    payloads are single-job and the event ttl is an hour; anything a day
    old is unreachable. failures are ignored -- pruning must never block
    a submit.
    """
    now = time.time()
    try:
        for name in os.listdir(PAYLOAD_DIR):
            if not name.endswith(".json"):
                continue
            path = os.path.join(PAYLOAD_DIR, name)
            try:
                if now - os.path.getmtime(path) > max_age_seconds:
                    os.unlink(path)
            except OSError:
                pass
    except OSError:
        pass


CONTEXT_DIR = os.path.join(PAYLOAD_DIR, "context")
CONTEXT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]+\.json$")


def context_url(name):
    """trusted-domain url for a published context file (manifest input)."""
    return "http://%s:%d/context/%s" % (SERVER_HOST, SERVER_PORT, name)


def cmd_publish_context(name, file_path):
    """publish-context: stage a json file for follow-up manifests.

    multi-turn context passes by file, not by side chat: a follow-up
    event lists this url in its manifest inputs, and the worker reads
    the previous turn's state through the manifest -- the sanctioned
    read path. name is restricted to a safe .json filename because it
    becomes a path under the payload dir. prints {name, url}.
    """
    if not name or not CONTEXT_NAME_RE.match(name):
        eprint("error: --name must be a safe .json filename, e.g. w1-context.json")
        return 2
    if not file_path or not os.path.isfile(file_path):
        eprint("error: --file must be an existing file")
        return 2
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            obj = json.load(f)
    except Exception as exc:
        eprint("error: context file is not valid json: %s" % exc)
        return 2
    if not ensure_server():
        return 1
    atomic_write_json(os.path.join(CONTEXT_DIR, name), obj)
    print(json.dumps({"name": name, "url": context_url(name)}, sort_keys=True))
    return 0


JOB_TYPES = {"freeform", "deploy-wordspace"}
# manifest.origin rule, mirrored in harness.valid_origin.
ORIGIN_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
DEFAULT_ORIGIN = "connector"


def cmd_submit(text, ttl_seconds, extra_inputs, text_file=None,
               job_type="freeform", export_path=None, origin=DEFAULT_ORIGIN):
    """submit: sign and spool one job as a direct local publisher.

    writes the payload ({"message": text} for freeform, {"export_path"}
    or {} for deploy-wordspace), ensures the payload server, then signs
    via the harness cli by path -- this helper never reads the private
    key itself. the event lands straight in spool/in for the hook; no
    web api, no passcode (that gates the web ui, not the main agent).
    extra_inputs are appended to the manifest inputs (e.g. context urls
    from publish-context). origin is the declared submitter label
    signed into the manifest (default "connector"; pass --origin to
    attribute the job to a specific caller). self-reported, for
    tracking, not auth. prints {id, type, origin, payload_url}.
    """
    if job_type not in JOB_TYPES:
        eprint("error: --type must be one of %s" % sorted(JOB_TYPES))
        return 2
    if not isinstance(origin, str) or not ORIGIN_RE.match(origin):
        eprint("error: --origin must be 1-64 chars of [A-Za-z0-9._-]")
        return 2
    if job_type == "deploy-wordspace":
        payload = {"export_path": export_path} if export_path else {}
        text = None
    else:
        payload = None
        if text_file:
            try:
                with open(os.path.expanduser(text_file), "r", encoding="utf-8") as f:
                    text = f.read()
            except Exception as exc:
                eprint("error: cannot read --text-file: %s" % exc)
                return 2
        if not text or not text.strip():
            eprint("error: --text is required and must not be empty")
            return 2
        if len(text) > MAX_TEXT_CHARS:
            eprint("error: text is %d chars, max is %d" % (len(text), MAX_TEXT_CHARS))
            return 2
    if not ensure_server():
        return 1
    prune_payloads()
    job_id = new_event_id()
    url = payload_url(job_id)
    if payload is None:
        payload = {"message": text}
    atomic_write_json(os.path.join(PAYLOAD_DIR, job_id + ".json"), payload)
    manifest = {"inputs": [url] + list(extra_inputs),
                "outputs": ["~/hooks/spool/out/%s.json" % job_id],
                "origin": origin}
    cmd = [sys.executable, HARNESS, "sign",
           "--type", job_type,
           "--id", job_id,
           "--manifest", json.dumps(manifest),
           "--payload-url", url,
           "--ttl-seconds", str(ttl_seconds),
           "--out-dir", SPOOL_IN]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        eprint("error: harness sign failed: %s" % result.stderr.strip())
        return 1
    print(json.dumps({"id": job_id, "type": job_type, "origin": origin,
                      "payload_url": url}, sort_keys=True))
    return 0


def result_state(job_id):
    """where a job stands, inferred from which spool dir holds its file.

    done (result in out/, returned parsed) / rejected / running
    (claimed, in processing/) / queued (still in in/) / unknown. the
    spool layout is the state machine; there is no separate registry.
    """
    out_path = os.path.join(SPOOL_OUT, job_id + ".json")
    if os.path.exists(out_path):
        with open(out_path, "r", encoding="utf-8") as f:
            return "done", json.load(f)
    if os.path.exists(os.path.join(SPOOL_REJECTED, job_id + ".json")):
        return "rejected", None
    if os.path.exists(os.path.join(SPOOL_PROCESSING, job_id + ".json")):
        return "running", None
    if os.path.exists(os.path.join(SPOOL_IN, job_id + ".json")):
        return "queued", None
    return "unknown", None


def cmd_result(job_id):
    """result: print the job's result json, or its state if not done yet."""
    if not job_id or not ID_RE.match(job_id):
        eprint("error: --id must be a bp-YYYYMMDD-HHMMSS-xxxxxx id")
        return 2
    state, result = result_state(job_id)
    if state == "done":
        print(json.dumps(result, sort_keys=True))
        return 0
    print(json.dumps({"id": job_id, "status": state, "result": None}, sort_keys=True))
    return 0


def cmd_wait(job_id, timeout):
    """wait: poll spool/out every 5s until done, rejected, or timeout.

    5s matches the hook poll cadence; faster polling learns nothing
    sooner. exit 0 only when a result landed; rejected/timeout exit 1
    with a pending/error body so callers can branch on it.
    """
    if not job_id or not ID_RE.match(job_id):
        eprint("error: --id must be a bp-YYYYMMDD-HHMMSS-xxxxxx id")
        return 2
    deadline = time.time() + timeout
    while time.time() < deadline:
        state, result = result_state(job_id)
        if state == "done":
            print(json.dumps(result, sort_keys=True))
            return 0
        if state == "rejected":
            print(json.dumps({"id": job_id, "status": "error",
                              "result": None,
                              "error": "event rejected by the worker"}, sort_keys=True))
            return 1
        time.sleep(5)
    print(json.dumps({"id": job_id, "status": "pending", "result": None,
                      "error": "timed out after %ds" % timeout}, sort_keys=True))
    return 1


def cmd_list(limit):
    """list: recent results from spool/out, newest first, summary fields only."""
    entries = []
    try:
        names = os.listdir(SPOOL_OUT)
    except OSError:
        names = []
    for name in names:
        if not name.endswith(".json") or ".tmp." in name:
            continue
        path = os.path.join(SPOOL_OUT, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                result = json.load(f)
            entries.append((os.path.getmtime(path), result))
        except Exception:
            continue
    entries.sort(key=lambda e: e[0], reverse=True)
    out = []
    for _, result in entries[:limit]:
        out.append({"id": result.get("id"),
                    "type": result.get("type"),
                    "status": result.get("status"),
                    "summary": result.get("summary"),
                    "finished_at": result.get("finished_at")})
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """redirect handler that refuses: api reads must not silently follow.

    a redirect from the api origin would mean the endpoint moved or is
    being intercepted; failing loudly beats reading json from wherever
    it points.
    """
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def api_get_json(path):
    """unauthenticated GET against the public api; parsed json or None.

    only the public reads (health, payload) go through here -- this
    helper holds no api credentials by design. http errors print to
    stderr and return None.
    """
    req = urllib.request.Request(BASE_URL + path, method="GET")
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        eprint("http %d %s" % (exc.code, detail))
        return None


def cmd_health():
    """health: public api health read (is the ec2 service up?)."""
    body = api_get_json("/health")
    if body is None:
        return 1
    print(json.dumps(body, sort_keys=True))
    return 0


def cmd_payload(event_id):
    """payload: public api payload read for one event id."""
    if not event_id:
        eprint("error: --id is required")
        return 2
    body = api_get_json("/api/bidipoqo/payload?id=" + event_id)
    if body is None:
        return 1
    print(json.dumps(body, sort_keys=True))
    return 0


def parse_opts(args, wanted):
    """minimal --flag value parser for the wanted flags.

    hand-rolled instead of argparse so unknown/extra args are ignored
    rather than fatal, and repeatable flags (--input) can be collected
    separately by the caller. last occurrence of a flag wins.
    """
    opts = {}
    i = 0
    while i < len(args):
        if args[i] in wanted and i + 1 < len(args):
            opts[args[i]] = args[i + 1]
            i += 2
        else:
            i += 1
    return opts


def main():
    """cli entry point: submit | publish-context | result | wait | list | health | payload.

    no/unknown command prints the module docstring (the usage contract)
    to stderr and exits 2.
    """
    if len(sys.argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    cmd = sys.argv[1]
    args = sys.argv[2:]
    if cmd == "submit":
        opts = parse_opts(args, {"--text", "--ttl-seconds", "--text-file",
                                 "--type", "--export-path", "--origin"})
        extra_inputs = [args[i + 1] for i, a in enumerate(args)
                        if a == "--input" and i + 1 < len(args)]
        try:
            ttl = int(opts.get("--ttl-seconds", "3600"))
        except ValueError:
            eprint("error: --ttl-seconds must be an integer")
            return 2
        return cmd_submit(opts.get("--text"), ttl, extra_inputs,
                          opts.get("--text-file"),
                          job_type=opts.get("--type", "freeform"),
                          export_path=opts.get("--export-path"),
                          origin=opts.get("--origin", DEFAULT_ORIGIN))
    if cmd == "publish-context":
        opts = parse_opts(args, {"--name", "--file"})
        return cmd_publish_context(opts.get("--name"), opts.get("--file"))
    if cmd == "result":
        opts = parse_opts(args, {"--id"})
        return cmd_result(opts.get("--id"))
    if cmd == "wait":
        opts = parse_opts(args, {"--id", "--timeout"})
        try:
            timeout = int(opts.get("--timeout", "300"))
        except ValueError:
            eprint("error: --timeout must be an integer")
            return 2
        return cmd_wait(opts.get("--id"), timeout)
    if cmd == "list":
        opts = parse_opts(args, {"--limit"})
        try:
            limit = int(opts.get("--limit", "10"))
        except ValueError:
            eprint("error: --limit must be an integer")
            return 2
        return cmd_list(limit)
    if cmd == "health":
        return cmd_health()
    if cmd == "payload":
        opts = parse_opts(args, {"--id"})
        return cmd_payload(opts.get("--id"))
    eprint("error: unknown command: %s" % cmd)
    return 2


if __name__ == "__main__":
    sys.exit(main())
