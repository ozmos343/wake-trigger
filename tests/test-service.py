#!/usr/bin/env python3
"""tests for the bidipoqo api service (service/app.py). run: python3 tests/test-service.py

fastapi is not installed on the vm (it lives in the ec2 venv), so this
suite stubs the fastapi/starlette surface app.py touches -- route
decorators, JSONResponse, CORSMiddleware -- and then calls the endpoint
coroutines directly with fake requests. that exercises the real auth
and status logic (the part that changed: /status accepts the machine
bearer alongside the ui session) without a server. all state is in a
temp dir via BIDIPOQO_DATA_DIR; the real service db is not touched.
"""
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PY = os.path.join(ROOT, "service", "app.py")
MACHINE_TOKEN = "test-machine-token"
JOB_ID = "bp-20261212-011511-dac5e4"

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


class FakeJSONResponse:
    """stand-in for starlette JSONResponse: keeps status + body + headers."""

    def __init__(self, status_code=200, content=None):
        self.status_code = status_code
        self.content = content
        self.headers = {}


class FakeFastAPI:
    """stand-in for FastAPI: decorators register nothing, return the fn."""

    def __init__(self, **kwargs):
        pass

    def add_middleware(self, *args, **kwargs):
        pass

    def _route(self, *args, **kwargs):
        def deco(fn):
            return fn

        return deco

    get = post = api_route = middleware = on_event = _route


def install_stubs():
    """put fake fastapi/starlette modules in sys.modules before import."""
    fastapi = types.ModuleType("fastapi")
    fastapi.FastAPI = FakeFastAPI
    fastapi.Request = object
    responses = types.ModuleType("fastapi.responses")
    responses.JSONResponse = FakeJSONResponse
    starlette = types.ModuleType("starlette")
    cors = types.ModuleType("starlette.middleware.cors")
    cors.CORSMiddleware = object
    middleware = types.ModuleType("starlette.middleware")
    sys.modules.update(
        {
            "fastapi": fastapi,
            "fastapi.responses": responses,
            "starlette": starlette,
            "starlette.middleware": middleware,
            "starlette.middleware.cors": cors,
        }
    )


class FakeRequest:
    """the request surface the endpoints read: headers, cookies, query, body."""

    def __init__(self, headers=None, cookies=None, query=None, body=None):
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.cookies = cookies or {}
        self.query_params = query or {}
        self._body = json.dumps(body).encode("utf-8") if body is not None else b""

    async def body(self):
        """raw request body bytes, as starlette's Request.body returns."""
        return self._body


def load_app(data_dir):
    """import service/app.py as a module with test env in place."""
    os.environ["BIDIPOQO_DATA_DIR"] = data_dir
    os.environ["BIDIPOQO_SUBMIT_TOKEN"] = MACHINE_TOKEN
    os.environ["BIDIPOQO_UI_SECRET"] = "test-ui-secret"
    install_stubs()
    spec = importlib.util.spec_from_file_location("bidipoqo_service_app", APP_PY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    """run the /status auth matrix against the real endpoint coroutine."""
    with tempfile.TemporaryDirectory() as data_dir:
        app = load_app(data_dir)
        status = app.status

        def call(headers=None, cookies=None, job_id=JOB_ID):
            req = FakeRequest(headers=headers, cookies=cookies, query={"id": job_id})
            return asyncio.run(status(req))

        machine = {"Authorization": "Bearer " + MACHINE_TOKEN}

        # no result stored yet: machine bearer polls pending
        resp = call(headers=machine)
        check(
            "machine bearer: status pending",
            resp.status_code == 200
            and resp.content == {"ok": True, "id": JOB_ID, "status": "pending", "result": None},
            repr(resp.content),
        )

        # wrong / missing credentials still 401
        resp = call(headers={"Authorization": "Bearer wrong-token"})
        check("wrong bearer: 401", resp.status_code == 401, repr(resp.content))
        resp = call()
        check("no auth: 401", resp.status_code == 401, repr(resp.content))
        resp = call(cookies={"bidipoqo_session": "not-a-session"})
        check("bogus session cookie: 401", resp.status_code == 401, repr(resp.content))

        # ui session still works, cookie and bearer forms
        session = app.sign_session(int(time.time() * 1000) + 60_000)
        resp = call(cookies={"bidipoqo_session": session})
        check(
            "ui session cookie: status pending",
            resp.status_code == 200 and resp.content["status"] == "pending",
            repr(resp.content),
        )
        resp = call(headers={"Authorization": "Bearer " + session})
        check(
            "ui session bearer: status pending",
            resp.status_code == 200 and resp.content["status"] == "pending",
            repr(resp.content),
        )

        # machine auth passes the gate, then id validation still applies
        resp = call(headers=machine, job_id="not-an-id")
        check("machine bearer + bad id: 400", resp.status_code == 400, repr(resp.content))

        # stored error result comes back to the machine poller verbatim
        result = {"status": "error", "summary": "safety check refused", "details": {}}
        conn = app.db()
        app.kv_set(conn, "results", JOB_ID, json.dumps(result))
        conn.close()
        resp = call(headers=machine)
        check(
            "machine bearer: error result returned",
            resp.status_code == 200
            and resp.content["status"] == "error"
            and resp.content["result"] == result,
            repr(resp.content),
        )

        # ok result with details.answer (the /ai extraction contract)
        ok_id = "bp-20261212-020000-abc123"
        ok_result = {
            "status": "ok",
            "summary": "the answer",
            "details": {"answer": "the answer", "done": True},
        }
        conn = app.db()
        app.kv_set(conn, "results", ok_id, json.dumps(ok_result))
        conn.close()
        resp = call(headers=machine, job_id=ok_id)
        check(
            "machine bearer: ok result with details.answer",
            resp.status_code == 200
            and resp.content["status"] == "ok"
            and resp.content["result"]["details"]["answer"] == "the answer",
            repr(resp.content),
        )

        # origin: declared submitter label, validated, signed into the
        # manifest. clean_origin: absent/null -> None (unknown, old
        # clients unaffected), well-formed -> itself, malformed -> False.
        check(
            "clean_origin absent/null is None",
            app.clean_origin(None) is None,
        )
        check(
            "clean_origin well-formed passes",
            app.clean_origin("hardchats") == "hardchats"
            and app.clean_origin("bidipoqo-page") == "bidipoqo-page",
        )
        check(
            "clean_origin malformed is False",
            app.clean_origin("") is False
            and app.clean_origin("has space") is False
            and app.clean_origin("x" * 65) is False
            and app.clean_origin(42) is False,
        )

        # submit-machine threads origin into the signed manifest;
        # absent origin leaves the manifest without the field.
        # signing needs the publisher key: point at the repo key when
        # present (it is gitignored, so a fresh fork may not have it).
        key_path = os.path.join(ROOT, "keys", "publisher-private.pem")
        if os.path.isfile(key_path):
            os.environ["BIDIPOQO_PUBLISHER_PRIVATE_KEY"] = key_path

            def machine_submit(body):
                req = FakeRequest(headers=machine, body=body)
                return asyncio.run(app.submit_machine(req))

            def stored_manifest(event_id):
                conn = app.db()
                raw = app.kv_get(conn, "events", event_id)
                conn.close()
                return json.loads(raw)["manifest"]

            resp = machine_submit({"text": "hello", "origin": "hardchats"})
            check(
                "submit-machine with origin: ok, manifest carries it",
                resp.status_code == 200
                and stored_manifest(resp.content["id"]).get("origin") == "hardchats",
                repr(resp.content),
            )
            resp = machine_submit({"text": "hello again"})
            check(
                "submit-machine without origin: ok, no origin field",
                resp.status_code == 200
                and "origin" not in stored_manifest(resp.content["id"]),
                repr(resp.content),
            )
            resp = machine_submit({"text": "hello", "origin": "bad origin!"})
            check(
                "submit-machine malformed origin: 400, nothing queued",
                resp.status_code == 400,
                repr(resp.content),
            )
        else:
            print("SKIP: submit-machine origin signing (no publisher key)")

        # machine token unset: machine auth fails closed, ui unaffected
        del os.environ["BIDIPOQO_SUBMIT_TOKEN"]
        resp = call(headers=machine)
        check("machine token unset: 401", resp.status_code == 401, repr(resp.content))
        resp = call(cookies={"bidipoqo_session": session})
        check(
            "machine token unset: ui still works",
            resp.status_code == 200,
            repr(resp.content),
        )

    print("%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
