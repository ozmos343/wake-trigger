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
  GET  /api/bidipoqo/payload?id=bp-... — public. the stored payload json
  GET  /api/bidipoqo/status?id=bp-...  — authed. pending | ok | needs | error
       ("needs" = a turn returned status ok but details.done false —
       the chain is still running, not finished)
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
  BIDIPOQO_SUBMIT_TOKEN      — bearer token for the machine submit
                               endpoint (optional; /submit-machine
                               401s without it)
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
ALLOWED_ORIGINS = ["https://casuconsulto.click", "https://bidipoqo.casuconsulto.click"]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def env(name, default=""):
    return os.environ.get(name, default)


def public_base():
    return env("BIDIPOQO_PUBLIC_BASE", "https://api.casuconsulto.click/bidipoqo").rstrip("/")


def data_dir():
    d = env("BIDIPOQO_DATA_DIR", os.path.join(BASE_DIR, "data"))
    os.makedirs(d, exist_ok=True)
    return d


def db_path():
    return os.path.join(data_dir(), "bidipoqo.db")


def session_secret():
    return (
        env("BIDIPOQO_UI_SECRET")
        or env("BIDIPOQO_UI_PASSCODE_HASH")
        or env("BIDIPOQO_UI_PASSCODE")
    )


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def iso_utc(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def new_event_id(now):
    stamp = now.strftime("%Y%m%d-%H%M%S")
    return "bp-%s-%s" % (stamp, uuid.uuid4().hex[:6])


def clean_text(text, max_chars=MAX_TEXT):
    if not isinstance(text, str):
        return None
    t = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
    if not t or len(t) > max_chars:
        return None
    return t


def timing_safe_equal(a, b):
    return hmac.compare_digest(str(a), str(b))


# ------------------------------------------------------------------ store

def db():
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
    now = int(time.time())
    for table in ("payloads", "events", "results"):
        conn.execute("DELETE FROM %s WHERE expires_at <= ?" % table, (now,))
    conn.commit()


def kv_get(conn, table, key):
    prune(conn)
    row = conn.execute(
        "SELECT body FROM %s WHERE id = ?" % table, (key,)
    ).fetchone()
    return row[0] if row else None


def kv_set(conn, table, key, body, ttl=EVENT_TTL_SECONDS):
    expires = int(time.time()) + ttl
    conn.execute(
        "INSERT OR REPLACE INTO %s (id, body, expires_at) VALUES (?, ?, ?)"
        % table,
        (key, body, expires),
    )
    conn.commit()


# ------------------------------------------------------------------- auth

def sign_session(exp_ms):
    payload = base64.urlsafe_b64encode(
        json.dumps({"v": 1, "exp": exp_ms}, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(
        session_secret().encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).digest()
    return "%s.%s" % (payload, base64.urlsafe_b64encode(sig).decode("ascii").rstrip("="))


def verify_session(token):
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
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    if verify_session(token):
        return True
    auth = request.headers.get("authorization", "")
    if auth.startswith("Bearer ") and verify_session(auth[7:].strip()):
        return True
    return False


def authed_bridge(request):
    token = env("BIDIPOQO_BRIDGE_TOKEN")
    if not token:
        return False
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return False
    return timing_safe_equal(auth[7:].strip(), token)


def authed_machine(request):
    # machine submit only: bearer token from env, read per request.
    # no session cookie is accepted here.
    token = env("BIDIPOQO_SUBMIT_TOKEN")
    if not token:
        return False
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return False
    return timing_safe_equal(auth[7:].strip(), token)


def passcode_matches(passcode):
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
    return request.headers.get("x-forwarded-proto", "") == "https" or request.url.scheme == "https"


def session_cookie_value(request, token, max_age):
    secure = "; Secure" if is_https(request) else ""
    return (
        "%s=%s; HttpOnly; SameSite=Strict; Path=%s; Max-Age=%d%s"
        % (SESSION_COOKIE_NAME, token, SESSION_COOKIE_PATH, max_age, secure)
    )


# ------------------------------------------------------------------ signing

def publisher_key_path():
    return env(
        "BIDIPOQO_PUBLISHER_PRIVATE_KEY",
        os.path.join(BASE_DIR, "publisher-private.pem"),
    )


def sign_event(fields):
    # mirror harness.run_openssl_sign exactly: pkeyutl needs a file
    # with a known size (-in), it cannot sign from stdin.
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
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


def err(status, message):
    return JSONResponse(status_code=status, content={"ok": False, "error": message})


def ok(content):
    return JSONResponse(status_code=200, content={"ok": True, **content})


async def read_json(request):
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise ValueError("body too large")
    if not raw:
        return {}
    return json.loads(raw.decode("utf-8"))


def valid_id(id_value):
    return isinstance(id_value, str) and bool(ID_RE.match(id_value))


@app.get("/health")
async def health():
    return {"ok": True, "service": "bidipoqo"}


@app.get("/")
async def root():
    # reachable publicly as /bidipoqo/ (caddy strips the prefix):
    # a bare visit shows the service instead of a bare Not Found.
    return {"ok": True, "service": "bidipoqo"}


@app.api_route("/api/bidipoqo/auth", methods=["POST", "DELETE"])
async def auth(request: Request):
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
    if not authed_ui(request):
        return err(401, "unauthorized")
    try:
        body = await read_json(request)
    except Exception:
        return err(400, "invalid json")
    text = clean_text(body.get("text"))
    if text is None:
        return err(400, "text is required, max 2000 chars")
    try:
        event_id = store_event(text)
    except Exception as exc:
        return err(503, str(exc))
    return ok({"id": event_id})


@app.post("/api/bidipoqo/submit-machine")
async def submit_machine(request: Request):
    # machine submit (tasks api dispatch): same signing/storage code
    # path as /submit, type hardcoded freeform, but auth is the bearer
    # submit token only — no session cookie — and the text cap is 20000.
    if not authed_machine(request):
        return err(401, "unauthorized")
    try:
        body = await read_json(request)
    except Exception:
        return err(400, "invalid json")
    text = clean_text(body.get("text"), max_chars=MAX_MACHINE_TEXT)
    if text is None:
        return err(400, "text is required, max 20000 chars")
    try:
        event_id = store_event(text)
    except Exception as exc:
        return err(503, str(exc))
    return ok({"id": event_id})


def store_event(text):
    """sign a freeform event and queue it. shared by /submit and
    /submit-machine; returns the new event id, raises on sign failure."""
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
    if not authed_ui(request):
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
    check_config()
    conn = db()
    prune(conn)
    conn.close()
