#!/usr/bin/env python3
"""bidipoqo local payload server.

serves connector-submitted payloads to the wake-trigger worker over
loopback. the worker's harness downloads the payload from a
trusted-domain url, and this server is what that url resolves to:
the worker runs verify with
WAKE_CURL_RESOLVE=local.casuconsulto.click:8765:127.0.0.1, so
http://local.casuconsulto.click:8765/payload/<id>.json reaches this
server on 127.0.0.1:8765. the payload is signed, so plain http on
loopback is the intended transport, same as the signed-not-encrypted
decision for events.

it also serves context files for multi-turn follow-ups at
/context/<name>.json, from the payload dir's context/ subdirectory.
a follow-up event's manifest lists those urls as inputs alongside
the payload url, so the worker can read the previous turn's state
through the manifest, which is the sanctioned read path.

python3 stdlib only. binds 127.0.0.1 only, never a public interface.
serves only files named <bp-id>.json from the payload dir, where the
id matches the api's bp-YYYYMMDD-HHMMSS-xxxxxx pattern. anything
else is a 404. no directory listing, no writes, no auth: the files
here are inert without a signed event pointing at them, and only the
key holder can sign one.

started on demand by bin/bidipoqo.py (ensure_server), detached, with
a pidfile at ~/hooks/state/wake-trigger/payload-server.pid. if the
vm restarts, the next submit restarts it.

usage:
  python3 payload_server.py [--port 8765] [--dir ~/hooks/payloads]
"""
import argparse
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

ID_RE = re.compile(r"^bp-\d{8}-\d{6}-[0-9a-f]{6}$")
CONTEXT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]+\.json$")
RAW_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]+\.(json|txt)$")
PAYLOAD_DIR = os.path.expanduser("~/hooks/payloads")
CONTEXT_DIR = os.path.join(PAYLOAD_DIR, "context")


class Handler(BaseHTTPRequestHandler):
    """loopback http handler: /health, /payload/<bp-id>.json, /context/<name>.json, /raw/<name>.

    read-only and name-confined: every route validates the filename
    against a strict pattern before it becomes a path, there is no
    directory listing, and non-json payload/context bodies 404 rather
    than being served -- the worker's harness would reject them anyway,
    and failing here keeps the error local. no auth: files are inert
    without a signed event pointing at them.
    """
    def log_message(self, *args):
        """silence per-request logging; this server runs detached for days."""
        pass

    def _json(self, status, obj):
        """send a small json response with explicit content length."""
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        """route one GET; anything unmatched is a json 404.

        /raw/ is the probe escape hatch: serve a staged file verbatim with
        no json validation, so malformed-payload rejection can be tested
        end to end. it keeps the same safe-name rule and directory
        confinement as the validated routes.
        """
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self._json(200, {"ok": True, "service": "bidipoqo-payloads"})
            return
        parts = parsed.path.strip("/").split("/")
        if len(parts) == 2 and parts[0] == "raw" and RAW_RE.match(parts[1]):
            # probe tool: serve a file verbatim, no json validation, so
            # a malformed-payload event can be staged. same safe-name
            # rule as context files, same directory confinement.
            path = os.path.join(PAYLOAD_DIR, "raw", parts[1])
            try:
                with open(path, "rb") as f:
                    body = f.read()
            except Exception:
                self._json(404, {"ok": False, "error": "not found"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if len(parts) == 2 and parts[0] == "context" and CONTEXT_RE.match(parts[1]):
            path = os.path.join(CONTEXT_DIR, parts[1])
            try:
                with open(path, "rb") as f:
                    body = f.read()
                json.loads(body.decode("utf-8"))
            except Exception:
                self._json(404, {"ok": False, "error": "not found"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if len(parts) == 2 and parts[0] == "payload" and parts[1].endswith(".json"):
            job_id = parts[1][:-len(".json")]
            if ID_RE.match(job_id):
                path = os.path.join(PAYLOAD_DIR, job_id + ".json")
                try:
                    with open(path, "rb") as f:
                        body = f.read()
                    json.loads(body.decode("utf-8"))
                except Exception:
                    self._json(404, {"ok": False, "error": "not found"})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        self._json(404, {"ok": False, "error": "not found"})


def main():
    """cli entry point: bind 127.0.0.1 only and serve forever.

    --dir relocates the payload dir (context/ is derived from it); the
    globals are rebound because Handler reads them per request. started
    detached by bidipoqo.py ensure_server; a vm restart is healed by
    the next submit.
    """
    global PAYLOAD_DIR, CONTEXT_DIR
    parser = argparse.ArgumentParser(description="bidipoqo local payload server")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--dir", default=PAYLOAD_DIR)
    args = parser.parse_args()
    PAYLOAD_DIR = os.path.expanduser(args.dir)
    CONTEXT_DIR = os.path.join(PAYLOAD_DIR, "context")
    os.makedirs(PAYLOAD_DIR, exist_ok=True)
    os.makedirs(CONTEXT_DIR, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("bidipoqo-payloads listening on 127.0.0.1:%d dir=%s" % (args.port, PAYLOAD_DIR), flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
