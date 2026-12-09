# bidipoqo api — ec2 home

the bidipoqo poc api, moved off vercel onto the ec2 box
(`https://bidipoqo.casuconsulto.click`), because the hub hit vercel's
hobby 12-function cap and oz decided there is no need to use vercel
for this. the static page stays on the hub; only the api moved.

## what it is

a fastapi service (`app.py`, stdlib sqlite for storage, openssl cli
for ed25519 signing — the same canonical signing the harness verifies)
with the same 7 endpoints and semantics as the old hub vercel
implementation (`api/bidipoqo/*`, since removed from the hub):

- `POST /api/bidipoqo/auth` — passcode → session cookie; `DELETE` logs out
- `POST /api/bidipoqo/submit` — authed. signs a **freeform** event
  (type hardcoded, never taken from the client) and queues it
- `GET /api/bidipoqo/payload?id=bp-...` — public. the stored payload
- `GET /api/bidipoqo/status?id=bp-...` — authed. pending | ok | error
- `GET /api/bidipoqo/pending` — bridge. unclaimed signed events
- `POST /api/bidipoqo/claim` — bridge. claim an event id
- `POST /api/bidipoqo/result` — bridge. push a worker result back
- `GET /health` — smoke test

payloads live at `https://bidipoqo.casuconsulto.click/api/bidipoqo/payload?id=...`.
host is `bidipoqo.casuconsulto.click`, which passes the harness host check
(ends with `.casuconsulto.click`). cors allows exactly one origin,
`https://casuconsulto.click`, with credentials.

storage is sqlite (`data/bidipoqo.db`, ttl 3600 on payloads, events,
and results, pruned on access) — upstash kv replaced by a local db.
the vm bridge (`../bridge/bridge.py`) polls this base url instead of
the hub; its `DEFAULT_BASE_URL` is
`https://bidipoqo.casuconsulto.click`.

## config

env, or `/home/ubuntu/bidipoqo/.env` (mode 600, never in git) via the
systemd `EnvironmentFile`:

- `BIDIPOQO_UI_PASSCODE_HASH` — sha256 hex of the ui passcode (required)
- `BIDIPOQO_UI_PASSCODE` — plaintext passcode, fallback only
- `BIDIPOQO_UI_SECRET` — hmac secret for session cookies (falls back
  to the passcode hash, then the passcode)
- `BIDIPOQO_BRIDGE_TOKEN` — bearer token for the bridge endpoints (required)
- `BIDIPOQO_PUBLISHER_PRIVATE_KEY` — path to the ed25519 publisher pem
  (default `./publisher-private.pem`, mode 600)
- `BIDIPOQO_PUBLIC_BASE` — public base for payload urls
  (default `https://bidipoqo.casuconsulto.click`)
- `BIDIPOQO_DATA_DIR` — sqlite dir (default `./data`)
- `BIDIPOQO_HOST` / `BIDIPOQO_PORT` — bind (default `127.0.0.1:8004`;
  caddy terminates tls on public `:443` and proxies to `:8004` — the
  two ports must differ, or caddy proxies plaintext http back into
  its own tls listener and answers 400)

the service fails closed at startup if the passcode hash (or fallback
passcode), the bridge token, or the publisher key is missing or
unreadable.

## deploy

from the vm: `./deploy.sh` (full go-live) or `./deploy.sh --stage`
(code + venv + key only, no start, no caddy/sg changes — for staging
before the `.env` secrets are in place). the script rsyncs the code,
builds the venv, transfers the publisher key by scp only if it is not
already on the box, writes `.env` from values read on the vm (never
printed), installs the systemd unit, adds the caddy block for
`bidipoqo.casuconsulto.click`, and smoke-tests `/health`. (443 was
already open in the security group — the gigglebitch api serves on
it — so no sg change is needed. the legacy `:8003` endpoint stays
up until the new base is verified everywhere; its caddy block is
left alone.)

it does not touch kinesys (`:8001`/`:8002`), gigglebitch api (`:8000`),
caddy's other blocks, or dns.

## history

- dec 9, 2026: built as a vercel serverless api on the hub (7 function
  files). the hub already had exactly 12 functions, so the deploy
  failed on the hobby cap. oz moved it here instead.
- the passcode hash and ui secret could not be read back from vercel
  (`vercel env pull` writes `[SENSITIVE]` for secret-type vars, and
  the rest api omits the value field for sensitive-type vars), so the
  go-live waits on those two values being supplied by the operator.
  the bridge token came from `~/.config/bidipoqo/bridge.json` on the
  vm and the publisher key from `keys/publisher-private.pem`.
