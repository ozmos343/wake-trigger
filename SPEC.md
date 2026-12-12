# wake-trigger spec — v1

pub-sub wake so scripts can trigger work in muse. v1 uses a local spool
file as the queue. a persistent subscriber / broker is v2.

## the problem

a shell script cannot wake tacitus directly. there is no inbox, webhook,
or shell command that starts an agent turn. the runtime only wakes tacitus
two ways: a muse cron on a clock, or a muse hook on a polled condition.

so the final hop into tacitus is polling. the rest of the system is built
around making that poll cheap, fast, and trustworthy.

## settled architecture

- publisher publishes a signed event.
- the event is signed with ed25519, NOT encrypted. the payload is deploy
  instructions from oz's own publisher, not secret. what matters is proof
  it came from him, not secrecy.
- the manifest is separate, in the signed event itself, NOT inside the
  payload.
- the payload lives at a url whose host is the configured trusted
  domain (default `casuconsulto.click`) or ends in
  `.<trusted domain>`.
- the harness is verifier / extractor, NOT a tool gate. an agent can
  always subvert a tool gate if it wanted to, so pretending the harness
  is a sandbox is theater. the harness's honest job is to prove
  authenticity and extract the message safely.
- the hook poll interval is 5 seconds, the minimum the runtime
  allows; the poll script blocks inside each invocation (spool check
  every 0.25s, full pass every 2s, up to 240s), so detection latency
  is ~0.25s for spool events. see `docs/push-transport-sketch.md`.
- results go to a reply spool, atomic writes (temp file then rename), so
  a waiting script polling for its id never reads a half-written file.
- job types are a closed set. unknown types are rejected, no work done.

## event shape

```json
{
  "id": "wt-20261208-0001",
  "type": "freeform",
  "timestamp": "2026-12-08T03:50:00Z",
  "expires_at": "2026-12-08T04:50:00Z",
  "manifest": {
    "inputs": ["https://test.casuconsulto.click/payload/wt-20261208-0001.json"],
    "outputs": ["~/hooks/spool/out/wt-20261208-0001.json"]
  },
  "payload_url": "https://test.casuconsulto.click/payload/wt-20261208-0001.json",
  "signature": "base64 ed25519 signature"
}
```

fields:

- `id`: unique per job, string. used for the reply spool filename and
  for replay protection. format is free, but it must be unique.
- `type`: closed set, see job types below.
- `timestamp`: when the event was signed, iso 8601 utc (`%Y-%m-%dT%H:%M:%SZ`).
- `expires_at`: when the event stops being valid, iso 8601 utc. an
  expired event is rejected, no work done. 1 hour after timestamp is
  the normal value.
- `manifest`: the contract. `inputs` is the list of files / urls the job
  may need to read. `outputs` is the list of files it may write results
  to. a `tools` / `permissions` field is reserved for later and is not
  enforced in v1. `origin` is an optional declared label naming who
  submitted the job (e.g. `hardchats`, `bidipoqo-page`, `connector`),
  1-64 chars of `[A-Za-z0-9._-]`, validated at sign and verify. it is
  self-reported, for tracking/debugging, not an auth signal: anyone
  who can submit can claim any origin. absent origin reads as
  `unknown`. the worker copies it into the result `details.origin`
  and names it in its report, so jobs are attributable after the fact
  (added dec 11, 2026, after unattributable jobs landed in the spool).
  `chain` is the chaining linkage (added dec 11, 2026): every job is
  turn 1 of a chain named by its id, and `manifest.chain` carries
  `{id, turn, parent_id, turn_cap, started_at, deadline_at}` —
  validated at sign and verify, unknown keys rejected. a worker turn
  returns `details.done: true` + `details.answer`, or
  `details.done: false` + `details.needs` + `details.proof` when it
  needs the main agent to do something it cannot; the main agent
  executes the needs block and submits a continuation turn (turn+1,
  parent_id = previous turn's job id, context by file). chain state
  aggregates on the original id: working / waiting-on-needs / done /
  failed, earliest done wins, cap/deadline expiry fails naming the
  stall. see `docs/multiturn-tool-calling.md` ("as built").
- `payload_url`: where the actual payload lives. host must be the
  configured trusted domain or end in `.<trusted domain>` (default
  `casuconsulto.click`).
- `signature`: base64 ed25519 signature over the canonical json of
  `{id, type, timestamp, expires_at, manifest, payload_url}`.
  canonical json is `json.dumps(obj, sort_keys=true, separators=(',', ':'))`,
  utf-8 bytes, no trailing newline.

the signature covers the manifest and the payload url together, so
tampering with either breaks the signature. the payload content itself
is NOT covered by the signature — it is trusted by virtue of living on
a host oz controls (the configured trusted domain, default
`*.casuconsulto.click`). if payload-content signing is ever needed,
add a `payload_sha256` to the manifest and sign that.

## trusted domain config

the trusted domain is a user config var, not hardcoded, so someone
forking the repo can point it at their own domain.

priority, first match wins:

1. env var `WAKE_TRUSTED_DOMAIN`, e.g. `WAKE_TRUSTED_DOMAIN=example.com`.
2. config file `~/.config/wake-trigger/config.json`, field
   `trusted_domain`, e.g. `{"trusted_domain": "example.com"}`.
3. default `casuconsulto.click`.

the value is normalised: lowercase, scheme stripped, path stripped,
userinfo and port stripped, leading dot stripped, trailing dot
stripped. `https://Example.COM./payload` and `.example.com` both become
`example.com`. a missing, unreadable, or empty config value just falls
through to the next source.

the host check is: host == trusted domain, or host ends with
"." + trusted domain. `evilexample.com` and `example.com.evil.com`
do not pass. the check runs first in the harness, before any download,
and it is what the publisher checks at sign time too.

## harness order

this order is the whole security model. do not reorder it.

1. FIRST check the host against the configured trusted domain
   (default `casuconsulto.click`). real suffix check, not contains.
   the host is the trusted domain itself or ends with
   `.<trusted domain>`. anything else — including
   `casuconsulto.click.evil.com` and `evilcasuconsulto.click` under the
   default — is rejected before download. no fetch, no verify, nothing.
2. download the payload from that url. `curl --fail --silent --show-error
   --max-time 10`. a failed download is a rejection, no work done.
3. verify the ed25519 signature. reconstruct the canonical json from
   the event fields, base64-decode the signature, verify with openssl
   `pkeyutl -verify -rawin` against the public key. a bad signature is
   a rejection.
4. check id, timestamp, expiry, replay:
   - `timestamp` parses as iso 8601 utc and is not more than 10 minutes
     in the future (clock skew allowance).
   - `expires_at` parses and is still in the future.
   - `id` is not already in the seen-ids list
     (`~/hooks/state/wake-trigger/seen-ids`). if it is, it is a replay
     and is rejected. on success the id is appended to seen-ids.
   - `type` is in the closed job-type set.
5. hand back the verified payload + manifest. stdout is a single json
   object: `{"id", "type", "manifest", "payload", "payload_url"}`.
   the worker then does the work however it decides, using the manifest
   as the declared inputs / outputs.

any failure at any step exits non-zero, prints a clear error to stderr,
does no work, and (when run from the worker) writes an error result to
the reply spool.

a `harness/worker.py` helper implements the worker side: it takes the
harness verify output, runs the job for its type, and writes the result
atomically to `~/hooks/spool/out/<id>.json`. `verify | worker` is the
concrete pipeline; the hook worker prompt describes the same steps.

## key management

- ed25519 keypair generated with `openssl genpkey -algorithm ED25519`.
- private key: `keys/publisher-private.pem`, mode 600, NEVER committed
  to git, listed in `.gitignore`. only the publisher uses it, to sign.
- public key: `keys/publisher-public.pem`, committed to git. the harness
  uses it to verify. anyone may read it; it proves nothing on its own.
- key rotation: generate a new pair, replace the public key in the repo
  and the private key where the publisher runs, commit the new public
  key. old signatures stop verifying. there is no overlap period in v1.

## spool layout

```
~/hooks/spool/in/          # new events land here, one json file per job
~/hooks/spool/processing/  # claimed by the hook, so it can't double-fire
~/hooks/spool/out/         # official results: <id>.json
~/hooks/spool/rejected/    # events that failed validation, for inspection
~/hooks/state/wake-trigger/seen-ids  # one id per line, append-only
~/hooks/state/wake-trigger/bridge-uploaded  # result ids + hashes already pushed
~/hooks/state/wake-trigger/bridge.lock  # flock serializing bridge work units
~/hooks/state/wake-trigger/bridge-daemon.pid  # bridge daemon pid (supervisor)
~/hooks/state/wake-trigger/bridge-daemon.log  # bridge daemon log
~/hooks/state/wake-trigger/bridge-daemon.off  # kill-switch file, if present
~/hooks/state/wake-trigger/bridge-last-sync  # epoch of last reconciliation sync
```

writes are atomic everywhere: write to a temp file in the same directory,
then rename into place. a poller never reads a half-written file.

result shape (`~/hooks/spool/out/<id>.json`):

```json
{
  "id": "wt-20261208-0001",
  "type": "freeform",
  "status": "ok",
  "started_at": "2026-12-08T03:50:05Z",
  "finished_at": "2026-12-08T03:50:06Z",
  "summary": "done: replied with a one-sentence hello",
  "details": {},
  "extra_outputs": []
}
```

`status` is `ok` or `error`. `error` results carry `summary` as the
error message and `details` with the failure reason. `extra_outputs`
lists any additional files written beyond the official result.

## hook

script: `hooks/wake-spool.sh`, live copy at `~/hooks/scripts/wake-spool.sh`.

- `#!/usr/bin/env bash`, `set -euo pipefail`, `source "$HATCH_HOOK_RUNTIME"`.
- blocks inside each invocation (240s budget, spool check 0.25s,
  full pass every 2s); the 5s hook interval is the runtime floor.
- each pass, claim-first: supervise the bridge daemon (restart it
  detached if its pidfile is dead and no kill switch is set — the
  bodge, oz's call), chain-scan for needs/failed wakes, claim the
  oldest `~/hooks/spool/in/*.json`, then conditional reconciliation
  bridge sync (30s cadence while the daemon is healthy, every pass
  while it is not).
- if no job and no chain needs: `silent "no spool jobs"`.
- if one: claims it by moving it to `~/hooks/spool/processing/<id>.json`,
  then `wake "wake-trigger job <id>"` with the event json as payload.
- the hook script itself does no verification. verification is the
  harness's job, in the worker run.

fixed worker instruction (saved in `hooks/PROMPT.md`, registered with
the hook, poll interval 5 seconds): call the harness with the url from
the event, wait for the verified payload + manifest, do the work per
the manifest, write the result atomically to
`~/hooks/spool/out/<id>.json`, plus any extra outputs listed in the
manifest.

## bridge (ec2 api to vm)

the spool lives on this vm (`~/hooks/spool/in|out`) and the bidipoqo
api runs on the ec2 box, mounted under /bidipoqo on the
general-purpose api router (`https://api.casuconsulto.click/bidipoqo`) —
neither can see the other's filesystem. the bridge closes that gap
(`bridge/bridge.py`, python3 stdlib only). the api used to run on
vercel as hub serverless functions; it moved to the ec2 box dec 9,
2026, because the hub hit vercel's hobby 12-function cap and oz
decided there was no need to use vercel for this.

two modes, one set of internals (pull / chain-turn report / result
push), so the paths cannot drift:

- `daemon` (push transport phase 1, dec 11, 2026): long-lived
  process holding `GET /api/bidipoqo/bridge/events` (sse, bridge
  token) open. the api emits a `pending` frame with the event id on
  every store, backlog frames on connect, heartbeat comments every
  15s. on a frame the daemon pulls exactly as sync does. a watcher
  thread polls the spool/out + spool/processing signature every
  0.25s and posts results / chain-turn reports on change.
  reconnect backoff 1s doubling, cap 30s; refetch pending on every
  (re)connect; 45s of sse silence is a dead connection. supervised
  by the wake-spool pass (the bodge): pidfile check each pass,
  restart detached if dead. kill switch `WAKE_BRIDGE_DAEMON=off`
  or the `bridge-daemon.off` state file.
- `sync`: one reconciliation pass, run by the hook when the last
  sync is ≥30s old or the daemon is unhealthy. push replaces
  waiting, not state: a dead daemon degrades to poll latency,
  never stuck.

flow, one work unit (either mode):

1. read the bridge token from `~/.config/bidipoqo/bridge.json`
   (mode 600, `{"token": "..."}`). a missing, unreadable, or
   token-less file is a clean no-op, exit 0.
2. take a flock lock on `~/hooks/state/wake-trigger/bridge.lock`
   (sync skips if busy; daemon work units wait briefly).
3. `GET https://api.casuconsulto.click/bidipoqo/api/bidipoqo/pending`
   with `Authorization: Bearer <token>`, timeout 5s. response is
   `{ok, events: [signed event json, ...]}`.
4. for each event, atomic-write it to `~/hooks/spool/in/<id>.json`
   (temp file then rename), then `POST /api/bidipoqo/claim {id}`
   with the same auth. events with unsafe ids are skipped.
5. report chain turns claimed locally to `/api/bidipoqo/chain-turn`,
   once per job id (`bridge-chain-reported`).
6. scan `~/hooks/spool/out/` for result files whose content hash
   differs from `~/hooks/state/wake-trigger/bridge-uploaded`
   (`<id> <sha256>` lines) and `POST` each to `/api/bidipoqo/result
   {id, result, chain?, origin?}` with the same auth, recording the
   hash on success.

failure behaviour: sync always exits 0 and never raises. total
budget ~10s; any error fails silent (stderr only). the hook calls it
as `python3 <repo>/bridge/bridge.py sync || true`, so a bridge
failure can never break a poll. no secrets live in the script — the
token comes only from the config file.

## job types

closed set. adding a type is a reviewed change to this spec and to the
harness allowlist, not something a payload can do.

- `freeform`: payload is `{"message": "..."}`. the message is a
  freeform instruction / request from oz, NOT text to echo. the agent
  worker reads it, does what it says, and reports the outcome in the
  result summary + details. the script worker (`harness/worker.py`)
  cannot act on arbitrary instructions, so it writes an error result
  for freeform jobs explaining they must be run by the agent worker.
  used for ad-hoc work and end-to-end testing.
- `deploy-wordspace`: deploy the wordspace site. the worker, after
  harness verification, runs
  `~/workspace/etymology-explorer/build/deploy-wordspace.sh`
  (with the export path from the payload if one is given, otherwise no
  argument, reusing the current deploy copy). the artifact export
  itself is still an agent step — there is no cli for it — so a
  deploy-wordspace job that needs a fresh export must either include
  an export path the worker can use, or be run after the worker has
  exported the artifact. the deploy script builds, deploys via vercel,
  and curl-verifies `https://wordspace.casuconsulto.click` live. the
  result summary reports the live verification outcome.

unknown types are rejected by the harness before any work.

## publisher

`harness/harness.py sign` signs an event and writes it to
`~/hooks/spool/in/<id>.json` (atomic write). it takes:

- `--type` — job type, must be in the closed set
- `--manifest` — path to a manifest json file, or an inline json string
- `--payload-url` — the payload url (host must be the configured
  trusted domain or end in `.<trusted domain>`)
- `--payload` — path to the payload json file (for local testing, the
  caller hosts it; the publisher does not host anything)
- `--id` — optional, generated if omitted
- `--ttl-seconds` — optional, default 3600
- `--private-key` — default `keys/publisher-private.pem`
- `--out-dir` — default `~/hooks/spool/in`

signing is the only place the private key is read.

## testing

- freeform end to end: sign an event, drop it in `spool/in/`, run the
  harness verify path, confirm the reply appears in `spool/out/<id>.json`
  with status ok.
- rejection paths, each must fail cleanly with an error and no work:
  (a) host not the configured trusted domain, e.g. under the default
  `https://casuconsulto.click.evil.com/` or `https://example.com/` —
  must reject before download.
  (b) bad signature / tampered manifest or url.
  (c) expired event.
  (d) replayed id.
  (e) unknown job type.
- payload hosting for tests: production payloads live on
  `*.casuconsulto.click`, but for local testing serve a test payload
  from a tiny local http server and use `curl --resolve` to map
  `test.casuconsulto.click` to 127.0.0.1, so the host check passes and
  the download path is exercised for real. the harness accepts
  `WAKE_CURL_RESOLVE` (e.g. `test.casuconsulto.click:80:127.0.0.1`)
  for this purpose only, and in that mode it passes `--noproxy '*'`
  to curl so the test fetch goes direct to localhost instead of
  through the egress proxy. do not weaken the host check for production
  to make tests pass.

## what this does NOT do

- it does not sandbox the worker. the worker's tools live in the
  runtime, not behind the harness. the harness proves a message came
  from oz and extracts it safely; it does not and cannot prevent a
  worker that wanted to go around it from doing so. that is accepted
  and stated plainly.
- it does not encrypt the payload. signing is the protection, and
  secrecy was never the requirement.
- it does not provide a broker. the spool file is the queue; the
  bridge daemon's sse connection is transport only, with the sync
  poll as reconciliation behind it (`docs/push-transport-sketch.md`
  phase 1, shipped dec 11, 2026). sqlite pending/claimed and the
  spool stay the source of truth.
- it does not wake tacitus by itself. the hook's blocking spool poll
  is the final hop, and that is a muse runtime mechanism, not
  something a shell script can trigger directly.
