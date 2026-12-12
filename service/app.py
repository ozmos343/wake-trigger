#!/usr/bin/env python3
"""bidipoqo api — wake-trigger poc, ec2 home.

same 7 endpoints and semantics as the hub vercel implementation
(api/bidipoqo/*, since removed from the hub), reimplemented in
python/fastapi for the ec2 box. the api is mounted under /bidipoqo
on the general-purpose api router, https://api.casuconsulto.click
(dec 9, 2026 — oz: api.casuconsulto.click routes by what you ask
for; the bidipoqo submission page lives on bidipoqo.casuconsulto.click
instead). caddy strips the /bidipoqo prefix, so the public urls are
https://api.casuconsulto.click/bidipoqo/api/bidipoqo/* and
https://api.casuconsulto.click/bidipoqo/health. the backend routes
below are unchanged; the first /bidipoqo is the router mount, the
/api/bidipoqo is the app's own route prefix.
upstash kv is replaced by a local sqlite db under the service dir.

  POST /api/bidipoqo/auth    — passcode -> session cookie; DELETE logs out
  POST /api/bidipoqo/submit  — authed. sign a freeform event, queue it
  POST /api/bidipoqo/submit-machine — machine auth (Bearer
       BIDIPOQO_SUBMIT_TOKEN, no session cookie). same signing/storage
       code path as /submit, type hardcoded freeform, text cap 20000.
       both submits accept an optional origin string (declared
       submitter label, e.g. "hardchats", "bidipoqo-page"), validated
       and carried in the signed manifest as manifest.origin so jobs
       can be attributed from the spool/result. self-reported, for
       tracking/debugging, not an auth signal; absent = unknown.
  GET  /api/bidipoqo/payload?id=bp-... — public. the stored payload json
  GET  /api/bidipoqo/status?id=bp-...  — ui session or machine bearer
       (BIDIPOQO_SUBMIT_TOKEN). pending | ok | needs | error
       ("needs" = a turn returned status ok but details.done false —
       the chain is still running, not finished). the machine form is
       for programmatic dispatchers that submit via /submit-machine and
       then poll for the result they are going to deliver themselves
       (e.g. the bouncer daemon's /ai command).
  GET  /api/bidipoqo/pending — bridge. unclaimed signed events
  POST /api/bidipoqo/claim   — bridge. claim an event id
  POST /api/bidipoqo/result  — bridge. push a worker result back
  GET  /health               — smoke test

signing is ed25519 over canonical json (json.dumps, sort_keys,
separators (',', ':')), via openssl pkeyutl -sign -rawin — the same
canonical form the harness verifies. the job type is hardcoded
"freeform" in submit; it is never taken from the client.

config (env, or /home/ubuntu/bidipoqo/.env via systemd EnvironmentFile):
  BIDIPOQO_UI_PASSCODE_HASH  — sha256 hex of the ui passcode (required)
  BIDIPOQO_UI_PASSCODE       — plaintext passcode, fallback only
  BIDIPOQO_UI_SECRET         — hmac secret for session cookies
                               (falls back to the passcode hash, then
                               the passcode, same as the vercel _lib.js)
  BIDIPOQO_BRIDGE_TOKEN      — bearer token for the bridge endpoints
                               (required)
  BIDIPOQO_SUBMIT_TOKEN      — bearer token for the machine endpoints
                               (/submit-machine, and /status polling;
                               optional, both 401 for machine callers
                               without it)
  BIDIPOQO_PUBLISHER_PRIVATE_KEY — path to the ed25519 publisher pem
                               (default ./publisher-private.pem, mode 600)
  BIDIPOQO_PUBLIC_BASE       — public base url for payload urls
                               (default https://api.casuconsulto.click/bidipoqo)
  BIDIPOQO_DATA_DIR          — sqlite dir (default ./data)
  BIDIPOQO_HOST / BIDIPOQO_PORT — bind (default 127.0.0.1:8004;
  caddy terminates tls on public :443 and proxies to :8004 — the
  two ports must differ, see bidipoqo.service)

fails closed at startup: if the passcode hash (or fallback passcode),
the bridge token, or the publisher key is missing/unreadable, it logs
which are missing and exits non-zero. cors allows two origins,
https://casuconsulto.click (hub page) and
https://bidipoqo.casuconsulto.click (submission page), with credentials.
the session cookie path is /bidipoqo — it must be a prefix of the
public request paths (/bidipoqo/api/bidipoqo/*), or the browser
will not send the cookie back.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.cors import CORSMiddleware

MAX_TEXT = 2000
MAX_MACHINE_TEXT = 20000
MAX_BODY_BYTES = 256 * 1024
SESSION_TTL_MS = 24 * 60 * 60 * 1000
EVENT_TTL_SECONDS = 3600
SESSION_COOKIE_NAME = "bidipoqo_session"
SESSION_COOKIE_PATH = "/bidipoqo"
ID_RE = re.compile(r"^bp-\d{8}-\d{6}-[0-9a-f]{6}$")
# manifest.origin rule, mirrored in harness.valid_origin: a short
# declared submitter label, never a payload.
ORIGIN_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
ALLOWED_ORIGINS = ["https://casuconsulto.click", "https://bidipoqo.casuconsulto.click"]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def env(name, default=""):
    """config is env-only (systemd EnvironmentFile in production); see module docstring."""
    return os.environ.get(name, default)


def public_base():
    """public base url payload urls are built from.

    must be on the trusted domain: the harness rejects any payload_url
    whose host is not, before downloading. the /bidipoqo suffix is the
    api-router mount, so payload urls resolve back to this service.
    """
    return env("BIDIPOQO_PUBLIC_BASE", "https://api.casuconsulto.click/bidipoqo").rstrip("/")


def data_dir():
    """sqlite dir (BIDIPOQO_DATA_DIR or ./data), created on demand."""
    d = env("BIDIPOQO_DATA_DIR", os.path.join(BASE_DIR, "data"))
    os.makedirs(d, exist_ok=True)
    return d


def db_path():
    """sqlite file holding payloads/events/results/pending/claimed."""
    return os.path.join(data_dir(), "bidipoqo.db")


def session_secret():
    """hmac secret for session cookies, with the legacy fallback chain.

    BIDIPOQO_UI_SECRET, then the passcode hash, then the passcode --
    mirrors the old vercel _lib.js so existing sessions/config keep
    working. empty means no session can verify (fail closed).
    """
    return (
        env("BIDIPOQO_UI_SECRET")
        or env("BIDIPOQO_UI_PASSCODE_HASH")
        or env("BIDIPOQO_UI_PASSCODE")
    )


def canonical_json(obj):
    """canonical json string the event signature covers.

    must stay byte-identical to harness.canonical_json (sorted keys,
    tight separators) or the harness will reject every event this
    service signs.
    """
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def iso_utc(dt):
    """event timestamp format: iso 8601 utc, second precision, Z suffix."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def new_event_id(now):
    """bp-YYYYMMDD-HHMMSS-<6 hex> id, same shape the connector mints.

    the shared format is load-bearing: bridge/connector results are
    stored by id, and ID_RE validation on the api accepts both origins.
    """
    stamp = now.strftime("%Y%m%d-%H%M%S")
    return "bp-%s-%s" % (stamp, uuid.uuid4().hex[:6])


def clean_text(text, max_chars=MAX_TEXT):
    """validate submit text: string, control chars stripped, non-empty, capped.

    returns the cleaned text or None (caller answers 400). the cap is a
    parameter because web submits (2000) and machine submits (20000)
    deliberately differ; the text becomes the freeform payload message
    verbatim, so nothing else is normalised away.
    """
    if not isinstance(text, str):
        return None
    t = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
    if not t or len(t) > max_chars:
        return None
    return t


def clean_origin(value):
    """validate a declared submit origin.

    returns the origin string, None when absent (field omitted or
    null -- the job's origin reads as unknown, existing clients keep
    working), or False when present but malformed (caller answers
    400). origin is self-reported by the submitter and lands in the
    signed manifest, so it is attributable after signing but proves
    nothing about who really sent it: tracking, not auth. rejected
    rather than sanitised, so attribution is never silently mangled.
    rule mirrors harness.valid_origin.
    """
    if value is None:
        return None
    if isinstance(value, str) and ORIGIN_RE.match(value):
        return value
    return False


def timing_safe_equal(a, b):
    """constant-time compare for tokens/hashes; never == on secrets."""
    return hmac.compare_digest(str(a), str(b))


# ------------------------------------------------------------------ store

def db():
    """open the sqlite store, creating tables if absent.

    five tables: payloads/events/results are ttl'd key-value rows;
    pending/claimed are id sets tracking the bridge handoff (an event
    is pending until the bridge claims it into the vm spool). schema is
    created inline on every open -- there is no migration step, and the
    store is a queue with a 1h ttl, not an archive.
    """
    conn = sqlite3.connect(db_path())
    conn.execute(
        "CREATE TABLE IF NOT EXISTS payloads"
        " (id TEXT PRIMARY KEY, body TEXT NOT NULL, expires_at INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS events"
        " (id TEXT PRIMARY KEY, body TEXT NOT NULL, expires_at INTEGER NOT NULL)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS results"
        " (id TEXT PRIMARY KEY, body TEXT NOT NULL, expires_at INTEGER NOT NULL)"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS pending (id TEXT PRIMARY KEY)")
    conn.execute("CREATE TABLE IF NOT EXISTS claimed (id TEXT PRIMARY KEY)")
    conn.commit()
    return conn


def prune(conn):
    """delete expired payload/event/result rows.

    expiry mirrors the signed event ttl: once an event expires the
    harness would reject it anyway, so its payload/result rows are dead
    weight. called opportunistically on reads and at startup.
    """
    now = int(time.time())
    for table in ("payloads", "events", "results"):
        conn.execute("DELETE FROM %s WHERE expires_at <= ?" % table, (now,))
    conn.commit()


def kv_get(conn, table, key):
    """ttl-aware read: prune first, so an expired row reads as missing."""
    prune(conn)
    row = conn.execute(
        "SELECT body FROM %s WHERE id = ?" % table, (key,)
    ).fetchone()
    return row[0] if row else None


def kv_set(conn, table, key, body, ttl=EVENT_TTL_SECONDS):
    """insert-or-replace a row with an expiry ttl seconds out (default: event ttl)."""
    expires = int(time.time()) + ttl
    conn.execute(
        "INSERT OR REPLACE INTO %s (id, body, expires_at) VALUES (?, ?, ?)"
        % table,
        (key, body, expires),
    )
    conn.commit()


# ------------------------------------------------------------------- auth

def sign_session(exp_ms):
    """mint a session token: base64url {v, exp} payload + hmac-sha256 sig.

    stateless by design -- verification needs only the secret, no
    session table. exp is epoch milliseconds.
    """
    payload = base64.urlsafe_b64encode(
        json.dumps({"v": 1, "exp": exp_ms}, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(
        session_secret().encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).digest()
    return "%s.%s" % (payload, base64.urlsafe_b64encode(sig).decode("ascii").rstrip("="))


def verify_session(token):
    """true iff the token's hmac checks out and it has not expired.

    any malformation is False, never an exception: this sits on the
    auth path of every ui request.
    """
    secret = session_secret()
    if not token or not secret:
        return False
    try:
        payload, sig = str(token).split(".", 1)
    except ValueError:
        return False
    want = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).digest()
    want_b64 = base64.urlsafe_b64encode(want).decode("ascii").rstrip("=")
    if not timing_safe_equal(sig, want_b64):
        return False
    try:
        pad = "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload + pad).decode("utf-8"))
        return data.get("v") == 1 and isinstance(data.get("exp"), int) and data["exp"] > int(time.time() * 1000)
    except Exception:
        return False


def authed_ui(request):
    """ui auth: session cookie, or the same token as a Bearer header.

    the bearer form exists for non-browser callers holding a session
    token; both forms verify identically.
    """
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    if verify_session(token):
        return True
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer ") and verify_session(auth[7:].strip()):
        return True
    return False


def authed_bridge(request):
    """bridge auth: Bearer BIDIPOQO_BRIDGE_TOKEN, read per request.

    guards pending/claim/result -- the endpoints that move signed
    events and results between this box and the vm spool. no token
    configured means nobody is authed (fail closed).
    """
    token = env("BIDIPOQO_BRIDGE_TOKEN")
    if not token:
        return False
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return False
    return timing_safe_equal(auth[7:].strip(), token)


def authed_machine(request):
    # machine endpoints only: bearer token from env, read per request.
    # no session cookie is accepted here.
    """machine auth: Bearer BIDIPOQO_SUBMIT_TOKEN only.

    deliberately separate from ui and bridge auth, and no session
    cookie is accepted on this path. guards /submit-machine and,
    alongside ui auth, /status: a dispatcher that queues a job with
    this token may poll that job's result so it can deliver the
    answer itself. a leaked token can therefore queue freeform jobs
    and read job results by id, but still cannot claim events or
    push results (bridge auth).
    """
    token = env("BIDIPOQO_SUBMIT_TOKEN")
    if not token:
        return False
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return False
    return timing_safe_equal(auth[7:].strip(), token)


def passcode_matches(passcode):
    """check a ui passcode against the configured sha256 hash.

    plaintext BIDIPOQO_UI_PASSCODE is a fallback only, for setups that
    have not hashed yet. comparisons are constant-time.
    """
    if not isinstance(passcode, str) or not passcode:
        return False
    h = env("BIDIPOQO_UI_PASSCODE_HASH")
    if h:
        digest = hashlib.sha256(passcode.encode("utf-8")).hexdigest()
        return timing_safe_equal(digest, h.lower())
    plain = env("BIDIPOQO_UI_PASSCODE")
    if not plain:
        return False
    return timing_safe_equal(passcode, plain)


def is_https(request):
    """https as seen by the client: caddy terminates tls, so trust x-forwarded-proto."""
    return request.headers.get("x-forwarded-proto", "") == "https" or request.url.scheme == "https"


def session_cookie_value(request, token, max_age):
    """Set-Cookie value for the session token.

    HttpOnly + SameSite=Strict always; Secure only when the request
    arrived over https (so local http testing still works). Path is
    SESSION_COOKIE_PATH (/bidipoqo): it must prefix the public request
    paths or the browser will not send the cookie back.
    """
    secure = "; Secure" if is_https(request) else ""
    return (
        "%s=%s; HttpOnly; SameSite=Strict; Path=%s; Max-Age=%d%s"
        % (SESSION_COOKIE_NAME, token, SESSION_COOKIE_PATH, max_age, secure)
    )


# ------------------------------------------------------------------ signing

def publisher_key_path():
    """ed25519 publisher private key path (env override, else beside app.py)."""
    return env(
        "BIDIPOQO_PUBLISHER_PRIVATE_KEY",
        os.path.join(BASE_DIR, "publisher-private.pem"),
    )


def sign_event(fields):
    # mirror harness.run_openssl_sign exactly: pkeyutl needs a file
    # with a known size (-in), it cannot sign from stdin.
    """sign event fields with the publisher key; return base64 signature.

    the signed freeform loop in one function: this service is a
    publisher, so it holds a private key and signs exactly what the
    harness verifies -- canonical json of {id, type, timestamp,
    expires_at, manifest, payload_url}, openssl pkeyutl -rawin. the
    payload content is not signed; it is trusted by being served from
    this trusted-domain host. raises RuntimeError on openssl failure
    (callers answer 503 and queue nothing).
    """
    import tempfile

    data = canonical_json(fields).encode("utf-8")
    with tempfile.NamedTemporaryFile(delete=False) as msg_f:
        msg_f.write(data)
        msg_path = msg_f.name
    sig_path = msg_path + ".sig"
    try:
        result = subprocess.run(
            ["openssl", "pkeyutl", "-sign", "-inkey", publisher_key_path(),
             "-rawin", "-in", msg_path, "-out", sig_path],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode != 0:
            raise RuntimeError("openssl sign failed: %s" % result.stderr.strip())
        with open(sig_path, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    finally:
        for p in (msg_path, sig_path):
            try:
                os.unlink(p)
            except OSError:
                pass


# ---------------------------------------------------------------------- app

app = FastAPI(title="bidipoqo api", docs_url=None, redoc_url=None)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.middleware("http")
async def no_store(request, call_next):
    """middleware: Cache-Control no-store on every response.

    payloads, statuses and pending events are per-job state; a cached
    copy would hand a poller a stale pending/result or replay a claimed
    event.
    """
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


def err(status, message):
    """uniform error body {ok: false, error}; every endpoint fails in this shape."""
    return JSONResponse(status_code=status, content={"ok": False, "error": message})


def ok(content):
    """uniform success body {ok: true, ...}; the bridge checks body.ok, not just status."""
    return JSONResponse(status_code=200, content={"ok": True, **content})


async def read_json(request):
    """read a json request body, capped at MAX_BODY_BYTES.

    raises ValueError on an oversized body and json errors on malformed
    input; endpoints translate both to 400. empty body reads as {}.
    """
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError("body too large")
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def valid_id(id_value):
    """true iff the value is a well-formed bp- event id (see new_event_id)."""
    return isinstance(id_value, str) and bool(ID_RE.match(id_value))


@app.get("/health")
async def health():
    """GET /health -- unauthed smoke test for deploys and the bridge-less checks."""
    return {"ok": True, "service": "bidipoqo"}


@app.get("/")
async def root():
    # reachable publicly as /bidipoqo/ (caddy strips the prefix):
    # a bare visit shows the service instead of a bare Not Found.
    """GET / -- bare-visit identity response; the submission page is served elsewhere."""
    return {"ok": True, "service": "bidipoqo"}


@app.api_route("/api/bidipoqo/auth", methods=["POST", "DELETE"])
async def auth(request: Request):
    """POST /api/bidipoqo/auth: passcode -> session cookie. DELETE: log out.

    login answers {ok, exp} and sets the cookie; a wrong passcode is a
    flat 401 with no hint about which part failed. logout clears the
    cookie (Max-Age=0) and needs no auth -- clearing a cookie is safe
    for anyone to ask.
    """
    if request.method == "DELETE":
        response = JSONResponse(status_code=200, content={"ok": True})
        response.headers["Set-Cookie"] = session_cookie_value(request, "", 0)
        return response
    try:
        body = await read_json(request)
    except Exception:
        return err(400, "invalid json")
    if not passcode_matches(body.get("passcode")):
        return err(401, "unauthorized")
    exp = int(time.time() * 1000) + SESSION_TTL_MS
    token = sign_session(exp)
    response = JSONResponse(status_code=200, content={"ok": True, "exp": exp})
    response.headers["Set-Cookie"] = session_cookie_value(
        request, token, SESSION_TTL_MS // 1000
    )
    return response


@app.post("/api/bidipoqo/submit")
async def submit(request: Request):
    """POST /api/bidipoqo/submit -- ui-authed freeform submit.

    body {text, origin?} (text max 2000 chars). the job type is
    hardcoded freeform in store_event and never taken from the client:
    the web form is an idea/instruction inbox for the agent worker, not
    a general job api. origin is an optional declared submitter label
    (see clean_origin) carried in the signed manifest.
    answers {ok, id}; poll /status with that id.
    """
    if not authed_ui(request):
        return err(401, "unauthorized")
    try:
        body = await read_json(request)
    except Exception:
        return err(400, "invalid json")
    text = clean_text(body.get("text"))
    if text is None:
        return err(400, "text is required, max 2000 chars")
    origin = clean_origin(body.get("origin"))
    if origin is False:
        return err(400, "origin must be 1-64 chars of [A-Za-z0-9._-]")
    try:
        event_id = store_event(text, origin=origin)
    except Exception as exc:
        return err(503, str(exc))
    return ok({"id": event_id})


@app.post("/api/bidipoqo/submit-machine")
async def submit_machine(request: Request):
    # machine submit (tasks api dispatch): same signing/storage code
    # path as /submit, type hardcoded freeform, but auth is the bearer
    # submit token only — no session cookie — and the text cap is 20000.
    """POST /api/bidipoqo/submit-machine -- bearer-token freeform submit.

    same signing/storage as /submit (store_event), different door:
    machine auth instead of a session, 20000-char cap instead of 2000,
    for programmatic dispatchers (e.g. tasks api, the bouncer daemon's
    /ai command). body {text, origin?}: origin is the optional declared
    submitter label carried in the signed manifest -- machine
    submitters are exactly who attribution matters for. 401s outright
    when BIDIPOQO_SUBMIT_TOKEN is unset.
    """
    if not authed_machine(request):
        return err(401, "unauthorized")
    try:
        body = await read_json(request)
    except Exception:
        return err(400, "invalid json")
    text = clean_text(body.get("text"), max_chars=MAX_MACHINE_TEXT)
    if text is None:
        return err(400, "text is required, max 20000 chars")
    origin = clean_origin(body.get("origin"))
    if origin is False:
        return err(400, "origin must be 1-64 chars of [A-Za-z0-9._-]")
    try:
        event_id = store_event(text, origin=origin)
    except Exception as exc:
        return err(503, str(exc))
    return ok({"id": event_id})


def store_event(text, origin=None):
    """sign a freeform event and queue it. shared by /submit and
    /submit-machine; returns the new event id, raises on sign failure.

    origin, when declared, goes into the manifest before signing, so
    the signature covers it and it travels with the job into the
    spool, the worker's result, and its report. absent origin leaves
    the manifest exactly as before (reads as unknown downstream).
    """
    now = datetime.now(timezone.utc)
    event_id = new_event_id(now)
    timestamp = iso_utc(now)
    expires_at = iso_utc(
        datetime.fromtimestamp(now.timestamp() + EVENT_TTL_SECONDS, tz=timezone.utc)
    )
    payload_url = "%s/api/bidipoqo/payload?id=%s" % (public_base(), event_id)
    manifest = {
        "inputs": [payload_url],
        "outputs": ["~/hooks/spool/out/%s.json" % event_id],
    }
    if origin is not None:
        manifest["origin"] = origin
    fields = {
        "id": event_id,
        "type": "freeform",
        "timestamp": timestamp,
        "expires_at": expires_at,
        "manifest": manifest,
        "payload_url": payload_url,
    }
    signature = sign_event(fields)
    event = dict(fields)
    event["signature"] = signature
    payload = {"message": text}

    conn = db()
    kv_set(conn, "payloads", event_id, json.dumps(payload))
    kv_set(conn, "events", event_id, json.dumps(event))
    conn.execute("INSERT OR IGNORE INTO pending (id) VALUES (?)", (event_id,))
    conn.commit()
    conn.close()
    return event_id


@app.get("/api/bidipoqo/payload")
async def payload(request: Request):
    """GET /api/bidipoqo/payload?id=bp-... -- the stored payload json, public.

    public on purpose: the worker's harness downloads this url with no
    credentials, and the payload is inert without a signed event
    pointing at it -- only the key holder can sign one. the id format
    is validated and unknown/expired ids 404.
    """
    event_id = request.query_params.get("id", "")
    if not valid_id(event_id):
        return err(400, "invalid id")
    conn = db()
    raw = kv_get(conn, "payloads", event_id)
    conn.close()
    if not raw:
        return err(404, "not found")
    try:
        data = json.loads(raw)
    except Exception:
        return err(502, "stored payload is not json")
    return JSONResponse(status_code=200, content=data)


@app.get("/api/bidipoqo/status")
async def status(request: Request):
    """GET /api/bidipoqo/status?id=bp-... -- job status, ui or machine authed.

    ui session (cookie or session bearer) or machine bearer
    (BIDIPOQO_SUBMIT_TOKEN): the machine form lets a programmatic
    dispatcher that submitted via /submit-machine poll for the result
    it will deliver itself (the bouncer daemon's /ai command does
    exactly this -- the worker only answers, the daemon posts).

    pending until a result is pushed back by the bridge, then ok /
    error from the result, with one chain-aware twist: status ok but
    details.done false reads as "needs". that is the multi-turn
    handoff -- e.g. the worker cannot send chat messages, so it returns
    done:false with a needs.deliver block for the main agent to deliver
    and a follow-up turn to verify. "needs" means the chain is still
    running, not finished; clients must keep polling / expect a new turn.
    """
    if not (authed_ui(request) or authed_machine(request)):
        return err(401, "unauthorized")
    event_id = request.query_params.get("id", "")
    if not valid_id(event_id):
        return err(400, "invalid id")
    conn = db()
    raw = kv_get(conn, "results", event_id)
    conn.close()
    if not raw:
        return ok({"id": event_id, "status": "pending", "result": None})
    try:
        result = json.loads(raw)
    except Exception:
        result = {"raw": raw}
    if isinstance(result, dict) and result.get("status") == "error":
        status_value = "error"
    elif (
        isinstance(result, dict)
        and result.get("status") == "ok"
        and isinstance(result.get("details"), dict)
        and result["details"].get("done") is False
    ):
        # chain-aware: a turn that returned ok but done:false is a needs
        # turn — the chain is still running, not finished.
        status_value = "needs"
    else:
        status_value = "ok"
    return ok({"id": event_id, "status": status_value, "result": result})


@app.get("/api/bidipoqo/pending")
async def pending(request: Request):
    """GET /api/bidipoqo/pending -- bridge-authed unclaimed signed events.

    the pull half of the bridge sync: events still in pending and not
    yet claimed. the bridge writes each to the vm spool, then claims
    it; until then it is re-offered on every poll, which is what makes
    a lost claim self-healing.
    """
    if not authed_bridge(request):
        return err(401, "unauthorized")
    conn = db()
    prune(conn)
    ids = [row[0] for row in conn.execute("SELECT id FROM pending").fetchall()]
    claimed = {row[0] for row in conn.execute("SELECT id FROM claimed").fetchall()}
    events = []
    for event_id in ids:
        if event_id in claimed:
            continue
        raw = kv_get(conn, "events", event_id)
        if not raw:
            continue
        try:
            events.append(json.loads(raw))
        except Exception:
            continue
    conn.close()
    return ok({"events": events})


@app.post("/api/bidipoqo/claim")
async def claim(request: Request):
    """POST /api/bidipoqo/claim {id} -- bridge-authed claim of one event.

    moves the id pending -> claimed so it stops being offered. claiming
    an unknown id is accepted (idempotent): the bridge may re-claim
    after a crash, and that must not error the sync.
    """
    if not authed_bridge(request):
        return err(401, "unauthorized")
    try:
        body = await read_json(request)
    except Exception:
        return err(400, "invalid json")
    if not valid_id(body.get("id")):
        return err(400, "invalid id")
    conn = db()
    conn.execute("INSERT OR IGNORE INTO claimed (id) VALUES (?)", (body["id"],))
    conn.execute("DELETE FROM pending WHERE id = ?", (body["id"],))
    conn.commit()
    conn.close()
    return ok({"id": body["id"]})


@app.post("/api/bidipoqo/result")
async def result(request: Request):
    """POST /api/bidipoqo/result {id, result} -- bridge-authed result push.

    stores the worker result by id for /status to serve. stored without
    requiring a prior event on this service: connector-submitted jobs
    (signed on the vm, same bp- id format) report back through here too.
    """
    if not authed_bridge(request):
        return err(401, "unauthorized")
    try:
        body = await read_json(request)
    except Exception:
        return err(400, "invalid json")
    if not valid_id(body.get("id")):
        return err(400, "invalid id")
    if not isinstance(body.get("result"), dict):
        return err(400, "result is required")
    conn = db()
    kv_set(conn, "results", body["id"], json.dumps(body["result"]))
    conn.close()
    return ok({"id": body["id"]})


def check_config():
    """fail closed: every required secret must be present before serving."""
    missing = []
    if not env("BIDIPOQO_UI_PASSCODE_HASH") and not env("BIDIPOQO_UI_PASSCODE"):
        missing.append("BIDIPOQO_UI_PASSCODE_HASH (or BIDIPOQO_UI_PASSCODE)")
    if not env("BIDIPOQO_BRIDGE_TOKEN"):
        missing.append("BIDIPOQO_BRIDGE_TOKEN")
    key_path = publisher_key_path()
    if not os.path.isfile(key_path):
        missing.append("publisher private key file: %s" % key_path)
    else:
        probe = subprocess.run(
            ["openssl", "pkey", "-in", key_path, "-noout", "-check"],
            capture_output=True,
            timeout=10,
        )
        if probe.returncode != 0:
            missing.append("publisher private key unreadable: %s" % key_path)
    if missing:
        for item in missing:
            print("bidipoqo: missing config: %s" % item, file=sys.stderr)
        sys.exit(1)


@app.on_event("startup")
async def startup():
    """startup hook: fail closed on missing config, prune expired rows.

    check_config exits non-zero before serving if the passcode, bridge
    token, or publisher key is missing/unreadable -- a half-configured
    publisher that signs nothing (or auths nobody) is worse than a
    service that visibly refuses to start.
    """
    check_config()
    conn = db()
    prune(conn)
    conn.close()
