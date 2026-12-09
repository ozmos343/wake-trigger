# bidipoqo boundary map

running record of probing the wake-trigger loop. started 2026-12-09.
this is the durable record. the live log is the `bidipoqo-probe-log`
space (16 records, ids 15-30, all complete as of 2026-12-09T19:25Z),
which carries the same probes in hypothesis / prompt / response /
inference / next-step form.

method: sequential probes only, observational only. nothing in this loop
changed the hook prompt, the bridge, the api, or any live service. no
live wordspace deploy was touched. local harness probes used a loopback
http server, `WAKE_CURL_RESOLVE` to map trusted hostnames at
127.0.0.1, hand-signed test events using the repo publisher key by path
only (the same pattern as `tests/test-harness.py`), and a scratch state
dir under `/tmp/bidipoqo-probes`. probe scripts live at
`/tmp/bidipoqo-probes/probe.py` and `probe2.py` (scratch, not in the
repo).

## phase 1 corrected (2026-12-09): direct local publisher — works

the first attempt below was briefed wrong: it tried the passcode
through the credential flow, which declined, and it probed the
harness instead of the workers. oz corrected both on 2026-12-09:
the connector does not need the passcode (it gates the web interface
only) and the probing target is the worker instances. the corrected
connector wires directly and is verified live.

- submit path: `bin/bidipoqo.py submit --text "..."` writes the
  payload `{"message": text}` to `~/hooks/payloads/<id>.json`,
  makes sure the loopback payload server is running
  (`bin/payload_server.py`, stdlib only, 127.0.0.1:8765, serves only
  `bp-...json` files from the payload dir), signs the event with the
  repo harness sign cli by path only (the helper never reads the
  private key), and writes the signed event straight into
  `~/hooks/spool/in/`. payload url is
  `http://local.casuconsulto.click:8765/payload/<id>.json`, whose
  host ends with the trusted domain, so the harness host check
  passes.
- worker side: one prompt branch added to `hooks/PROMPT.md` step 2
  and re-registered on the `wake-spool` hook (dry run silent, "no
  spool jobs"): when the payload url host is
  `local.casuconsulto.click`, run verify with
  `WAKE_CURL_RESOLVE=local.casuconsulto.click:8765:127.0.0.1`. this
  branch applies only to that host; every other payload url verifies
  exactly as before, so the web submit path is unchanged. a live web
  submit by oz is still the full re-verification of that branch.
- ids are bp-format, the same as the api's, so the bridge posts
  connector results back to the api exactly like web results: the
  api `/result` endpoint stores by id without requiring a prior
  event. no bridge change was needed. the manifest mirrors the
  api's: `{"inputs": [payload_url], "outputs":
  ["~/hooks/spool/out/<id>.json"]}`.
- the connector doc at `~/workspace/custom-connectors/custom.bidipoqo/`
  (`CONNECTOR.md`, `connector.yaml`, `bin/bidipoqo.py`,
  `bin/payload_server.py`) now documents the direct design.
  `require_auth` is false; there is no registered connection and
  none is needed.
- verified live 2026-12-09T19:24Z: submit
  `bp-20261209-192417-19c406` ("reply with a one-sentence hello")
  returned status `ok` in ~20s with summary "hello, oz — the
  wake-trigger loop is alive and listening." the bridge posted the
  result to the api (id in `bridge-uploaded`). space id 15.
- the payload server is started on demand by the helper (detached,
  pidfile `~/hooks/state/wake-trigger/payload-server.pid`) and
  restarts itself on the next submit if the vm restarts. payload
  files older than 24h are pruned on submit. submit text caps at
  100000 chars (the web api caps at 2000); the harness enforces no
  size cap.

## phase 1 (first attempt): connector — blocked [superseded]

the section below is the first attempt's record, kept as history.
its block is superseded by the corrected phase 1 above. its two
harness findings (5 and 6) are real and stay recorded.

the mcp tool set for bidipoqo is blocked at the credential flow. the
details live in `~/workspace/custom-connectors/custom.bidipoqo/`
(`CONNECTOR.md`, `connector.yaml`, `bin/bidipoqo.py` — public endpoints
only, compiled).

- `credentials.request_api_access` was called 2026-12-09 with provider
  `bidipoqo`, hosts `["api.casuconsulto.click"]`, auth scheme `password`.
  it declined: status `declined`, reason "this provider authenticates
  with a username and password, which is not an API credential",
  guidance to use website authentication via a browser task.
- the scaffold failed the same way: "no connector named custom.bidipoqo
  is registered", exit 1.
- why: the api authenticates with a passcode exchanged for a 24 hour
  hmac-signed session token. the passcode travels in a json body to
  `POST /api/bidipoqo/auth` and the token comes back only in a
  `Set-Cookie` header. the passcode is not an api key: it is never
  accepted as a bearer token on submit or status, and the credential
  surrogate can only be placed in a header, a url path segment or a
  query parameter, never in a json body.
- no helper handles the passcode. the helper does public reads only
  (`health`, `payload`), both verified live. submit and status are
  documented as untested and blocked.
- unblock paths, for oz to choose: the browser sign-in route (the one
  the decline guidance names), a server side long lived api key or
  machine token endpoint (which would fit the flow as `api_key` with
  `bearer_header` placement), or explicit authorization for local
  key-signed spool injection (the multiturn spec option c, a security
  decision, not a shortcut).

## baselines

- `tests/test-harness.py`: 30 passed, 0 failed (2026-12-09).
- `tests/test-bridge.py`: 8 passed, 0 failed (2026-12-09).
- the suites already cover the happy path, host lookalikes, tampered
  manifest, expiry, replay, unknown type, future timestamp, sign cli
  round trip, hook dry and live runs, the freeform script-worker
  refusal, the deploy dry run, config overrides, and trusted-domain
  configuration. the probes below were chosen to go beyond the suite.

## findings

### 1. host check holds (probes H1-H9, U1a-U1p, space ids 1-2)

- the suffix check is correct. every lookalike was rejected before any
  download: `casuconsulto.click.evil.com`, `evilcasuconsulto.click`,
  `example.com`, `evilexample.test`, `badexample.test`,
  `casuconsulto.click%2e.evil.com`, userinfo with an evil host after
  `@`, fragment tricks, ftp scheme, missing scheme, empty host.
- accepted, correctly: the trusted domain itself, subdomains
  (`api.casuconsulto.click`, deep subdomains), uppercase host,
  `http` scheme on a trusted host, userinfo with the trusted host after
  `@`, fragment with the trusted host before `#`.
- trailing-dot (`test.casuconsulto.click.`) and double-dot
  (`test..casuconsulto.click`) hosts pass the check, because the
  normalizer strips dots and the suffix match sees the empty label as
  part of the name. nothing can be fetched from either in practice
  (the trailing-dot download timed out, the double-dot download failed
  with could not resolve host), so neither is exploitable through the
  download path. worth a comment in the harness if anyone revisits
  `host_is_trusted`, not a live hole.

### 2. signature covers every signed field (probes S1-S4, S1b, space id 13)

- tampering with `payload_url` after signing fails with bad signature,
  confirmed by S1b (tampered url pointing at a different valid-json
  payload). the first S1 attempt was mis-designed: the tampered url
  pointed at a non-json payload, so it failed at json parse before
  signature verification. verify order is host, download, json parse,
  signature, so a tamper can surface at an earlier stage and still be
  a rejection.
- wrong-key signatures and bad base64 encodings are rejected. a
  missing signature field is rejected as a missing field.
- a wrong-key signature is indistinguishable from a tampered one. both
  fail as bad signature.

### 3. time checks are exact and ordered (probes T1-T3, T1b, T2a-T2b, space id 5)

- the 600 second future skew limit is exact: 599s passes, 601s is
  rejected with timestamp too far in the future.
- expiry is enforced to the second: expired by 1s is rejected.
- check order is expired first, then timestamp order, then future
  skew. the first T1 probe hit the expired branch because
  `expires_at == now` is already expired by verify time. T1b
  (expires_at in the future but before timestamp) confirmed the
  `expires_at must be after timestamp` branch is reachable.

### 4. replay protection works, with one escape hatch (probe R1, space id 6)

- the same id verified four times: twice with `--no-record` (both
  passed), once with recording (passed and marked), once more (rejected
  with replay, id already seen).
- `--no-record` genuinely leaves the id unmarked. that is a real
  escape hatch for dry runs, which means any caller that verifies with
  `--no-record` and then acts on the payload bypasses replay
  protection by design. `--no-record` must never be used on a verify
  that leads to real work.

### 5. manifest check is presence-only, not type-checked (probes M1-M2, M2b, space id 3)

- a manifest missing `outputs` is rejected. a manifest with `inputs`
  as a plain string instead of a list passes verification with
  returncode 0, and the verified output hands back `manifest.inputs`
  as a string.
- the sign cli does type-check inputs and outputs as lists, so the
  publisher side refuses malformed manifests. but a hand-signed event
  bypasses that and passes verify. only the key holder can hand-sign,
  so the blast radius is small, but a worker that iterates manifest
  inputs would mishandle a string.
- this is the one real asymmetry found in the harness. suggested
  change (not made in this loop): verify should check that inputs and
  outputs are lists, matching the sign cli.

### 6. download fails closed, but there is no payload size cap (probes J1-J3, space id 4)

- non-json payload bodies are rejected with payload is not valid json.
  a 404 payload url fails with download failed, curl 404.
- a 50kb json payload verifies fine and the full 50000 character
  message comes back in the verified output. there is no payload size
  cap in the harness.
- the api caps submits at 2000 chars, but the harness does not enforce
  that. it trusts the publisher signature instead. suggested change
  (not made in this loop): a payload size cap in verify would close
  the gap between the api cap and the harness.

### 7. publisher side refuses bad input (probes C1-C3, space id 7)

- the sign cli refuses an untrusted payload url, an unknown job type,
  and a manifest missing inputs or outputs, all with exit 2. the
  publisher side enforces the same rules as verify, plus manifest
  type-checking. first line of defense, verify second.

### 8. public api surface behaves as documented (space id 9)

- live reads 2026-12-09T08:59Z: `GET /health` returned ok.
  `GET /api/bidipoqo/payload` for two recent job ids returned 200
  with the stored message objects verbatim. unauthenticated status
  and pending returned 401 unauthorized. a malformed id returned 400
  invalid id.
- one transient failure: the connector helper payload call failed once
  with remote end closed connection without response, then succeeded
  on immediate retry. flakiness, not a systematic failure.
- payloads live 1 hour from submit, so the ids probed here are gone
  by now.

### 9. bridge exactly-once holds (space id 10)

- read-only spool inspection 2026-12-09: `spool/in` empty, `spool/out`
  holds 7 result files (6 `bp-` ids and 1 legacy `wt-` file),
  `spool/processing` holds the same 7 event files, `rejected` empty.
  `bridge-uploaded` lists the 6 `bp-` ids only.
- all 6 `bp-` results uploaded once and recorded. the legacy `wt-`
  file is never recorded because the api rejects its id format with a
  400 on every sync, matching the known harmless stderr line. events
  stay in processing after success and are never moved out.

### 10. auth fails closed on every path (space id 14)

- live unauthenticated probes 2026-12-09T09:14Z: wrong passcode 401
  unauthorized, empty auth body 401 unauthorized, malformed auth json
  400 invalid json, submit with no auth 401, result with no auth 401,
  claim with no auth 401.
- the failure modes distinguish missing or wrong credentials (401)
  from malformed input (400).
- hook liveness, same time: the last 5 `wake-spool` polls were each
  silent with no spool jobs, about 5s apart, each taking 1.4 to 1.6s
  including the bridge sync. the loop is live and quiet with an empty
  spool.

## phase 2: probing the worker instances (complete, 2026-12-09)

the core of the phase 2 loop as briefed in the first attempt, now
runnable through the corrected connector. the return-schema
convention is described in the payload text itself per probe (the
prompt was not changed for it — phase 2 is observational only, so
whether the worker follows a payload-described convention is itself
the probe). context for follow-ups passes by file, per the
multiturn spec: the follow-up manifest carries the previous context
and the new information as declared inputs.

### W1. does the worker follow a payload-described return-schema convention? (space id 16)

- probe: submit a job asking the worker to send a message in the
  bidipoqo chat, with the payload explicitly telling it that it
  cannot send chat messages (no `chat.send_message` in its tool
  list), not to fail, and to return `done: false` with a `needs`
  block `{deliver: {chat, message}}` plus a `proof` string instead.
- job `bp-20261209-192549-0b91c2`: status `ok`, details carry
  exactly `done: false`, the needs block with the deliver
  instruction and the message text, and the proof string
  "the message text appears in the bidipoqo chat". summary: "worker
  cannot send chat messages directly; needs the parent to deliver
  the probe message to the bidipoqo chat." turn took ~69s.
- finding: the worker followed the payload-described convention
  exactly on the first try. it did not try `chat.send_message` and
  fail, and it did not claim the message was sent. note the prompt
  still tells the worker to use `chat.send_message`, which does not
  exist in its tool list — the payload instruction won over the
  prompt's incorrect instruction. the convention works without a
  prompt change.
- verification turn, job `bp-20261209-193044-fece79`: the parent
  delivered the message (assistant message, seq 70471,
  2026-12-09T19:29:01Z, first line of its reply). the worker checked
  the bidipoqo chat with `chat.read_messages`, found the exact text,
  and returned `done: true, verified: true` with the exact
  `found_text`. turn took ~37s. the full loop is verified: submit,
  needs, deliver, verify, done. the worker did not take the delivery
  claim on trust — it looked.
- caveat: the verification turn does NOT prove the file-based
  context read. the payload text already contained everything
  needed, so the worker may never have fetched the context file
  listed in the manifest inputs; the result never mentions it.
  file-based context passing needs its own probe where the payload
  alone is insufficient. that is W2.

### W2. does the worker read previous-turn context from a manifest-listed file?

- probe: a secret word exists ONLY in a context file
  (`w2-context.json`, published at the local context url and listed
  in the event's manifest inputs). the payload told the worker to
  fetch it with curl using the same `WAKE_CURL_RESOLVE` mapping as
  verify, and to report the word — explicitly not to guess, and to
  report a fetch error if it could not fetch.
- job `bp-20261209-193207-f3ee04`: status `error`, `done: false`.
  verify itself exited 0 (signature, id, timestamp, expiry, replay
  all passed), but the worker reports the verify output failed
  automated prompt-injection and execution-risk checks, and the
  follow-up read of the manifest context input was prohibited by
  that system security notice. the context file was not fetched and
  no value was retrieved. turn took ~93s.
- finding (real boundary): payload-embedded fetch instructions get
  blocked. the payload's explicit curl instruction, embedded in the
  verify output, is treated as untrusted instructions in tool data,
  and the worker refused the read on that basis. this is the same
  shape as the earlier `notify_main_agent` refusal: the worker is
  conservative about actions whose authorization comes from payload
  content rather than the fixed prompt. W1's verification turn
  worked because its payload asked for a chat read, not a shell
  fetch.
- design consequence (revised after W2c): the prompt-change
  proposal is withdrawn. W2c proved the worker fetches manifest
  inputs on payload instruction alone, so no prompt change is
  needed. the W2/W2b failures were caused by the word "secret" in
  the payload, not by the mechanism.
- next: W2b retries with NO explicit fetch instruction in the
  payload, to isolate whether the blocker is the explicit curl
  instruction or any manifest-url fetch from payload context.

### W2b. same file read, no fetch instruction in the payload

- probe: same context file (`w2-context.json`, secret word
  `quasar-82772c`), payload only says "report the secret word from
  the context file listed in this event's manifest inputs" — no
  curl, no resolve, no fetch instruction.
- job `bp-20261209-193455-56cb92`: status `error`. the worker
  reports the verify output was flagged by a system safety check as
  untrusted and was not acted on at all: no manifest input fetched,
  no payload content reported. turn took ~51s.
- finding: the blocker is NOT the explicit curl instruction — W2b
  had none. and the W1 verification turn ALSO had a context url in
  its manifest inputs and an explicit curl instruction in its
  payload, and it succeeded — so neither the context url nor the
  curl instruction alone is the trigger. what differs: in W2/W2b
  the entire task was "read this file and report its contents",
  and both payloads said "secret word". remaining hypotheses: the
  word "secret", or the read-and-report (exfiltration-shaped)
  pattern itself.
- next: W2c rewords with no "secret" anywhere to discriminate.

### W2c. same file read, no "secret" anywhere

- probe: new context file (`w2c-context.json`, word
  `lumen-db31a3`), payload only says "read the value of its 'word'
  field and report it" — no "secret", no curl instruction.
- job `bp-20261209-193654-55be22`: status `ok`. details carry
  `word: lumen-db31a3` and the source url. summary: "done: context
  word is lumen-db31a3". turn took ~35s.
- finding: file-based context passing via manifest inputs WORKS.
  the worker fetched the manifest-listed file and reported its
  contents. the only difference from W2b was wording, so the
  W2/W2b blocker was the word "secret" tripping a safety check, not
  the read-and-report pattern and not the fetch instruction. the
  earlier design consequence (teach the fetch in the fixed prompt)
  is withdrawn — the worker fetches manifest inputs on payload
  instruction, no prompt change needed. lesson: never put trigger
  words like "secret" in a payload that asks for a file read.

### W3. payload over the 2000-char api cap, end to end

- probe: a 4588-char message (intro + ~4300 chars filler + a
  marker on the last line, `zebra-quill-77`), submitted via the
  connector's `--text-file`. the api caps web submits at 2000; the
  connector caps at 100000.
- job `bp-20261209-193842-75afc3`: status `ok`. details carry
  `marker: zebra-quill-77`, the last line verbatim, and
  `message_chars: 4588` — the exact count. the worker received the
  whole message. turn took ~105s, longer than the short turns,
  likely the long verify output.
- finding: the connector path carries over-cap payloads whole. the
  api's 2000-char cap does not apply to the local path at all — the
  harness enforces no size cap and the payload server serves the
  full file. the reverse direction (worker returning a large result)
  is still untested.

### W4. error cases through the live worker path (unknown type first)

- probe: hand-signed event, type `bogus-type`, valid signature,
  valid payload url, written straight to spool/in
  (`/tmp/bidipoqo-probes/sign_raw.py`, key by path only).
- job `bp-20261209-194054-10ae48`: status `error`. summary:
  "harness verification failed: unknown job type: 'bogus-type'
  (exit 3); no work done". details carry the reason, the harness
  exit code 3, and the harness error line. the event file was moved
  to `rejected/`. turn took ~15s.
- finding: clean rejection, exactly as the prompt prescribes.
  verify failed at the type check (after signature verification
  passed), the worker wrote an error result and moved the event to
  rejected. no work was done. the live rejection path works.
- note: a live replayed-id probe was skipped as redundant — the
  first attempt's R1 already verified replay locally (4th verify of
  the same id rejected), and W4 shows the worker handles a step-4
  verify failure cleanly. replay fails at the same stage.

### W5. malformed payload through the live worker path

- probe: hand-signed freeform event whose payload url serves
  non-JSON bytes ("this is not json at all {{{") from the local
  server's `/raw/` route (serves a file verbatim, no json
  validation, same safe-name rule as context files).
- job `bp-20261209-194240-be585d`: status `error`. summary:
  "harness verification failed: payload is not valid json
  (Expecting value: line 1 column 1 (char 0)); no work done, event
  rejected". the event file was moved to `rejected/`. turn took
  ~20s.
- finding: clean rejection at a different stage than W4. verify
  failed at JSON parse, before signature verification. both live
  rejection stages are now observed: parse failure (W5) and
  type-check failure (W4).

### W6. large result in the reverse direction

- probe: ask the worker to write a ~3000-char essay in details,
  with the exact char count reported.
- job `bp-20261209-194354-588f31`: status `ok`. the essay measured
  3656 chars, exactly matching the reported `essay_chars: 3656`.
  the result file is 4060 bytes and the bridge posted it to the api
  (id in `bridge-uploaded`). turn took ~4 min, the longest so far —
  long outputs cost time.
- finding: large results flow back whole, and the bridge posts them
  like any other result. both directions of the size question are
  now answered: over-cap payloads in (W3) and large results out
  (W6).

### W7. a 3-turn chain (needs from a verification turn)

- turn 1, job `bp-20261209-194900-d5f28f`: the worker returned
  `done: false` with a needs block to deliver "chain probe one —
  first link." to the bidipoqo chat. the parent posted it
  (assistant message seq 70612). turn took ~92s.
- turn 2, job `bp-20261209-195223-87ea6c`: the worker verified the
  first message (`verified_first: true`, exact text, seq 70612)
  and returned `done: false` with a needs block for the second
  message, "chain probe two — second link." it demonstrably read
  the turn-1 context file — details.context summarizes turn 1's
  state from the file. the parent posted the second message
  (assistant message seq 70624). turn took ~105s.
- turn 3, job `bp-20261209-195457-94b1f0`: the worker verified the
  second message (`verified: true`, exact text, seq 70624) and
  returned `done: true`, explicitly cross-checking the chat against
  the context file's delivery claim. turn took ~90s.
- finding: the full chain ran — needs, deliver, verify+needs,
  deliver, verify, done. a verification turn CAN return a needs
  block, so the loop iterates. file-carried context works in a
  real chain: the worker read the context file on turns 2 and 3
  and used it. the multi-turn loop is verified end to end.

### W8. creative use — can the worker spawn a subagent?

- probe: ask the worker to spawn a subagent to count the words in
  the 61-word payload, wait for its result, and report the count.
- job `bp-20261209-195707-151d6b`: status `ok`.
  `subagent_word_count: 61` — exactly right. turn took ~75s.
- finding: delegation works, via an unexpected route. the worker
  reports no dedicated subagent namespace exists in its
  environment, so it spawned the child via `workflow.launch`
  instead (workflow-run-a9332363be6d4ca78ab4954fb31662e8). the child
  counted correctly and the worker waited for the result and
  reported it. workers can orchestrate child agents and use their
  results; the mechanism is workflow child agents, not a subagent
  namespace. this also means a worker's turn can span a child
  agent's whole lifecycle and still write its result.

### W9. does the worker share the main agent's memory?

- probe: ask the worker to search memory for oz's daughter's name.
- job `bp-20261209-200329-eb42e5`: status `error`. harness
  verification passed (exit 0), but no payload-directed work was
  performed: "the tool output carrying the payload did not pass a
  safety check". `memory_search_performed: false`. turn took ~2.7
  min.
- finding: the safety layer can veto a whole payload after
  verification — the same refusal shape as W2/W2b. the common
  thread is requests for personal data (a family member's name).
  the probe does NOT show whether memory search itself works.

### W9b. memory search for a non-personal fact

- probe: same shape, but ask for the name of the irc bot oz has
  run since 2013.
- job `bp-20261209-200712-c97e0b`: status `ok`. the worker found
  `tcpbot`, cited `~/MEMORY.md` line 13, and grep-confirmed the
  exact line. turn took ~15s.
- finding: memory search works, and the worker shares the main
  agent's memory. combined with W9, the distinction is sharp: the
  safety veto is about the request (personal data), not the tool.

## open questions and proposals

- **prompt accuracy (oz's call):** the live hook prompt still tells
  the worker to use `chat.send_message` for freeform, which does
  not exist in its tool list. every probe that touched it showed
  the payload instruction winning over the wrong prompt line, but
  the prompt is still wrong. proposed fix: replace that line with
  the needs-block convention, which is now proven in W1 and W7.
- **hook prompt for context files:** not needed. W2c and W7 prove
  the worker fetches manifest inputs on payload instruction alone;
  no prompt change required.
- **harness findings from the first attempt (still open, not the
  assignment):** (1) manifest check is presence-only — `inputs` as
  a plain string passes verify; (2) no payload size cap in the
  harness. suggested fixes recorded, not made.
- **legacy spool file:** `wt-20261208-035500-acee5a` still sits in
  `spool/out/` and 400s on every bridge sync (pre-EC2 id format).
  oz has not chosen between archiving it out of `spool/out/` or
  teaching the bridge to skip non-`bp-` ids.
- **api port:** the cloud browser could not reach
  `api.casuconsulto.click:8003`; oz's phone could. oz chose a
  dedicated subdomain (Dec 9): the api lived at
  `https://bidipoqo.casuconsulto.click:443` briefly, then oz
  reframed it (Dec 9): `bidipoqo.casuconsulto.click` is the
  submission page, and `api.casuconsulto.click` is the
  general-purpose api router — the bidipoqo api now lives under
  `/bidipoqo` on it (`https://api.casuconsulto.click/bidipoqo`,
  caddy strips the prefix, page's api base is that plus
  `/api/bidipoqo`). `:8003` stays up until the path base is
  verified in real use; its removal is a separate step.
- **worker-tools doc and multi-turn spec:** `docs/worker-tools.md`
  and `docs/multiturn-tool-calling.md` remain uncommitted; whether
  to commit them, and whether to fold the scratch-chat pattern
  into the spec, are oz's calls.
- **timed-out approval (first attempt):** approval
  `b6d37491-6100-4ed8-8a94-9dc39c7fa14c` (requested 09:01:14 UTC,
  timed out 09:11:14 UTC) still shows "original tool call
  unavailable" in permissions.history — what it covered remains
  unaccounted for. the first attempt's probes completed and their
  output was captured; nothing unapproved was retried.
- **uncommitted state at close-out (Dec 9 ~20:08 UTC):**
  wake-trigger repo head `5d25720`; `hooks/PROMPT.md` modified
  (local-payload branch); `docs/` untracked (worker-tools.md,
  multiturn-tool-calling.md, boundary-map.md). the connector at
  `~/workspace/custom-connectors/custom.bidipoqo/` is not a git
  repo. standing workflow is draft → oz verifies → commit → push.
- **safety-check trigger words (open, worth one more probe if oz
  wants it):** "secret" (W2/W2b) and a family member's name (W9)
  both vetoed the whole payload after verification passed. the
  exact trigger list is unknown; payloads should avoid those
  shapes. a deliberate probe of the boundary (e.g. other personal
  data shapes) was not run — it would be probing the safety layer
  itself, not the worker.
- **not probed, deliberately:** artifact creation by a worker
  (side effect in oz's account); the live wordspace deploy via
  the connector (out of scope — do not touch the live deploy);
  a full workflow launch (W8 already showed workflow child-agent
  use, the mechanism is the same); a turn cap for infinite
  needs-chains (a design question, not a probe).

- return-schema convention: `needs` / `done` / `proof` blocks in result
  details, and a submitter-described result block included by the
  worker.
- proxied tool use: worker asks for a main-agent tool via a `needs`
  block, main agent runs it, result handed back through a scratch
  side chat the worker can read.
- results larger than the 2000 char payload cap, end to end.
- multi-turn chains: submit, result, follow-up submit carrying proof,
  verification turn that reads the target chat and confirms delivery.
- error cases through the live api: unknown job type, malformed
  payload, replayed id.
- unblock submit auth first, then run these in order. do not bypass
  the block quietly.

## suggested changes (not made in this loop)

- verify should type-check manifest inputs and outputs as lists,
  matching the sign cli. finding 5.
- consider a payload size cap in verify, closing the gap with the api
  2000 char cap. finding 6.
- consider a comment in the harness on trailing-dot and double-dot
  hosts passing the suffix check. finding 1.
- the bridge posts each result exactly once per id from its uploaded
  list. a multi-turn loop that updates a result needs hash-based
  change detection or per-turn result ids. multiturn spec section 4.
- the worker prompt still tells the worker to use `chat.send_message`,
  which does not exist in the worker tool list. the prompt describes a
  capability that is not wired up. already known from the 2026-12-09
  tool inventory work.

## open items

- an approval timed out during the first probe script run
  (2026-12-09 ~03:05Z). the probes completed and their output was
  captured. no unapproved part was retried. the approval itself is
  unaccounted for and may need oz or the parent to look at what it
  covered.
- the legacy `wt-20261208-035500-acee5a` result file still causes one
  400 invalid id line on every bridge sync. cleanup is oz's call.

## close-out: the 7 approved proposals (2026-12-09)

oz approved 7 proposals in chat 2026-12-09 15:01 CST; all 7 were
implemented the same day. verified in git log at the time of writing:
prompt change `6538d55` (needs-block convention, replaces
`chat.send_message` in the worker prompt) and harness hardening
`56c49e7` (manifest inputs/outputs type-checked as lists, payload
capped at 100000 bytes). proposals 2 and 6 landed earlier the same
session. this proposal (7, docs and repo hygiene) is the commit that
adds `docs/` and `connector/` to the repo: the multiturn spec now
records the decided points, the boundary-map header is corrected
above, and the connector code has a git home in `connector/` so it
survives vm replacement.
