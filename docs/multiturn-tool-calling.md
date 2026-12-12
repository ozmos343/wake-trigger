# multi-turn bidipoqo: workers as tools, tool calling all the way down

draft spec, 2026-12-09. status: **built 2026-12-11** — chaining is a
bidipoqo service feature now, not a per-consumer convention (oz's
call, after hardchats /ai shipped and needed it). the framing and
decisions below are the design record; "as built" at the end is the
implemented reality and wins where they differ.

## the framing

multi-turn tool calling with an llm is a solved pattern: the model calls a
tool, the tool returns a result, the result goes back into the model's
context, the model decides the next call. the model never calls itself
back. the tool never calls the model. the tool returns once, and the
orchestrator decides what happens next.

bidipoqo already is this pattern, with one level of recursion:

- the outer loop: the main agent is the model, a worker invocation is
  the tool call, the result file plus handoff is the tool result.
- the inner loop: the worker is itself a tool-calling llm. it calls
  tools (harness, shell, files, chat.list, ...) and gets results back.

"a tool calling its own tool calling" is exactly that: the tool (a
worker, a muse instance) is itself a tool-caller, and the outer caller
treats the worker's returns as tool results. there is no new primitive
to invent. the multi-turn loop is the outer tool-calling loop, run
repeatedly until the return says done.

## what the framing dissolves

the bidirectional problem dissolves. the worker does not need a
mid-execution callback to the main agent, because in tool calling the
tool never calls the model — it returns, and the model decides the next
step. "report back and have the main agent do it" is just a tool return
value that says "i need the caller to do x". the caller does x with its
own tools, and if verification is wanted, calls the tool again with the
proof. the worker's refusal to call `muse.notify_main_agent`
mid-execution was not a bug. it was the architecture asserting itself:
tools return, they do not callback.

the "update the original result" problem mostly dissolves too. in tool
calling you do not rewrite a past tool result. each turn's return is a
new result, and the latest turn is the state. whether the page shows one
mutable result per job or a thread of turns is a display decision, not a
new primitive. the spec below picks latest-wins with turn history kept,
but that is open.

## decisions made Dec 9 ~02:59 (oz)

### context passes by file, not by side chat

when the main agent re-invokes the worker, the follow-up event's
manifest carries the context as files, declared as inputs:

- a previous-context file: what the worker was doing before, the
  running state of the job, the original request.
- a new-information file: the tool result or proof the main agent
  produced for this turn.

the worker reads both through the manifest, which is already the
rule — the prompt forbids reading files or urls outside the manifest
inputs, so declared files are the sanctioned channel. this is why the
file beats the side chat: the manifest is designed for exactly this,
and the worker does not need a new read path.

open detail: where the context files live. decided 2026-12-09 (oz):
context files live on the local payload server under `/context`,
served the same way as payloads (`local.casuconsulto.click:8765`).
W2c and W7 proved the worker fetches manifest-listed context files
from there and uses them across turns.

### the page waits for the chain

the page must not display an intermediate result as the final result.
a return with `done: false` and a `needs` block means the job is still
in progress; the page shows a working state (optionally the turn trail
so far) and keeps polling. only a return with `done: true` is final.
the api exposes the job's chain state, or the page infers it from the
latest result's `done` flag. either way the ui needs a "waiting for
more turns" state it does not have today.

### the mcp connector is the invocation mechanism

the mcp connector is also the mechanism by which the worker's proxied
tool set works. the worker borrows the main agent's tools through the
loop, and the loop only runs without oz submitting each turn if the
main agent can invoke the worker itself. the connector makes "invoke
the worker again" a native tool call for the main agent. that is what
makes multi-turn autonomous from the worker's side. the credential
question is answered: the connector carries no passcode. it signs
locally with the vm private key and injects the signed event straight
into the spool (option c, section 3). the passcode gates the web
interface only.

## what still needs defining

### 1. the return schema (the result-block convention) — decided, proven in W1/W7

a tool needs a defined output schema so the caller can parse it. the
freeform result `details` gains a small vocabulary:

- `status`: `ok` | `error` (already exists).
- `needs`: what the worker needs the caller to do, if anything.
  e.g. `{"deliver": {"chat": "bidipoqo", "message": "you just lost the game."}}`.
  a return with a `needs` block is not done; it is a request for the
  next turn.
- `done`: boolean. a return with `done: true` and no `needs` block ends
  the loop.
- `proof`: what counts as proof that a `needs` item was satisfied, when
  the submitter wants verification. e.g. "the message text appears in
  the named chat". the follow-up worker checks this, it does not take it
  on trust.

the submitter may also describe a result block in the payload, and the
worker includes it in `details` as specified. the prompt is the place
this convention lives (see prompt change below).

decided 2026-12-09: this vocabulary is the convention. W1 and W7 proved
it end to end — `needs` / `done` / `proof` round-trips through the loop,
including a verification turn returning a further `needs` block.

### 2. the orchestrator loop

the main agent runs the loop, driven by handoffs. each worker completion
arrives as a handoff; the main agent reads the return and decides:

- return says `done` -> loop ends. nothing further to do.
- return has a `needs` block -> the main agent satisfies it with its
  own tools (it has `chat.send_message`, the live browser, and the rest
  of the main-agent tool set the worker lacks), then invokes the worker
  again with the proof, if the job asked for verification.
- return says `error` -> the main agent reports the failure to oz and
  stops, unless oz says otherwise.

a verification turn is an ordinary worker invocation whose payload is
"verify: <proof description>". the worker checks with its own tools —
for a delivered chat message, `chat.read_messages` on the named chat —
and returns `done: true` or `done: false` with what it found.

### 3. the invocation path (decided 2026-12-09: option c)

calling the tool requires a signed event. the first invocation comes
from oz through the page (passcode auth, server-side signing). a
follow-up invocation from the main agent needs a signing path too.
options, in order of simplicity:

- a. the main agent submits through the api with the passcode. needs
  oz's explicit go-ahead to use the passcode programmatically; it is
  his credential.
- b. a server-side signer the main agent can call without the passcode.
  new endpoint, new trust decision.
- c. the worker signs follow-ups locally with the vm private key and
  injects them into the spool directly. works technically, but bypasses
  api auth entirely, so it is a security-design decision, not a
  shortcut.

decided 2026-12-09 (oz): option c. the main agent invokes the worker
through the connector, which signs follow-up events locally with the
vm private key and injects them straight into the spool. no passcode
is involved; the passcode gates the web interface only. options a and
b are not used. this is what the connector already does, proven live
(boundary map, phase 1 corrected).

### 4. display: latest-wins vs thread

each turn writes a result. the page currently shows one result per job.
two shapes:

- latest-wins: the page shows the newest result for the job id, with
  earlier turns kept behind it. the "original result" visibly flips to
  done when the verification turn lands.
- thread: the page shows every turn in order, like a tool-call trace.

latest-wins is closer to what oz asked for ("update the original one.
yes it has been done"). thread is closer to the tool-calling reality.
both need the bridge to post more than once per job id: currently it
posts results exactly once. the bridge needs hash-based change
detection (re-post a result file when its contents change) or an
explicit per-turn result id. also open.

## prompt change

add to the worker prompt (`hooks/PROMPT.md`), under the freeform job
type:

- when the payload describes a result block, include it in `details`
  as specified.
- when the work needs the caller to do something (e.g. send a message
  to a chat, which the worker cannot do), do not fail and do not echo
  the message as the result. instead return `done: false` with a
  `needs` block describing exactly what the caller should do, and the
  message text itself, so the caller can do it and report back.
- a verification payload ("verify: ...") is answered by checking with
  your tools and returning `done: true/false` with what you found, not
  by trusting the claim.

## worked example: "send a message in the bidipoqo chat"

turn 1 — oz submits: "send a message in the bidipoqo chat that says
'you just lost the game.' verify it landed."

- worker verifies the event, finds it cannot send chat messages, and
  returns: `done: false`, `needs: {deliver: {chat: "bidipoqo",
  message: "you just lost the game."}}`, `proof: "the message text
  appears in the bidipoqo chat"`. result 1 lands on the page.

turn 2 — the handoff reaches the main agent. it posts the message in
the bidipoqo chat (its own reply), then invokes the worker again with:
"verify: the message 'you just lost the game.' appears in the bidipoqo
chat."

- worker reads the bidipoqo chat with `chat.read_messages`, finds the
  message, returns: `done: true`, details carry what it found. result
  2 lands on the page. latest-wins display now shows done.

no new primitive anywhere in that sequence. signed event in, result
out, orchestrator in the middle, twice.

## open decisions

1. who signs follow-up invocations (section 3, options a/b/c)? —
   decided 2026-12-09 (oz): option c, local key-signed spool
   injection. the connector carries no passcode.
2. display: latest-wins or thread? plus the new requirement that the
   page waits for the chain to finish before showing a final result.
3. does the bridge re-post changed results, or do turns get their own
   result ids?
4. is `needs`/`done`/`proof` the right vocabulary, or is there a
   smaller one? — decided 2026-12-09: yes, it is the vocabulary,
   proven in W1/W7.
5. where do context files live: api-hosted blobs on the trusted domain
   (consistent with url inputs) or local spool paths (needs harness
   support for local inputs)? — decided 2026-12-09: local payload
   server under `/context`.
6. turn cap: how many turns may a chain run before the loop stops and
   surfaces to oz? recommended default 10 turns, then stop and
   surface — still open, oz's call.

decided: context passes by file, not by side chat. the mcp connector is
the invocation mechanism for the loop. the invocation path is option c
(local key-signed spool injection). context files live on the local
payload server under `/context`. `needs` / `done` / `proof` is the
return vocabulary.

## as built (2026-12-11)

chaining is native: consumers submit, poll one handle, post final.
nobody templates the return contract into payloads, and nobody builds
a parallel orchestrator.

- **every job is turn 1 of a chain named by its id.** linkage lives
  in the signed manifest: `manifest.chain` {id, turn, parent_id,
  turn_cap, started_at, deadline_at}, stamped at submit on both api
  paths (`/submit`, `/submit-machine`) and by the connector.
  harness sign/verify validate its shape; a tampered chain fails the
  signature like anything else in the manifest. `manifest.origin`
  (dec 11, earlier that night) keys chains by consumer.
- **return contract lives in the worker prompt.** freeform result
  `details` always carry `origin`, `chain`, `request`, and exactly
  one of `done: true` + `answer`, or `done: false` + `needs` +
  `proof`. continuation turns verify proof with their own tools and
  may return needs again; the chain iterates.
- **chain state is pollable on the original id.** `/status` (ui
  session or machine bearer) returns the legacy per-job status plus
  `chain_state` — working / waiting-on-needs / done / failed — with
  `answer` / `needs` / `proof` / `error`. intermediate needs never
  reads as completion or failure. aggregation is sqlite-backed in
  the service; earliest done wins if turns race; cap/deadline
  failure is derived in aggregation and names the stall, and a late
  done still completes the chain. this resolves open decision 2
  (latest state on the original handle, turn history kept behind
  it) and the page-waits requirement.
- **the bridge re-posts by content hash** (open decision 3), with
  chain/origin enrichment from the signed processing event, and
  reports turn-started to the service (`/chain-turn`) so a claimed
  continuation reads as working, not stuck on the previous needs.
- **wake on needs polls spool state, not handoffs.** completion
  handoffs proved unreliable (duplicates, dec 9), so
  `hooks/chain-scan.py` runs inside the hook poll: a needs (or
  cap/deadline-failed) turn whose result matches its signed event
  wakes once per chain+turn with the needs block + chain context.
  stale needs and already-continued chains never wake. the woken
  worker re-reads authoritative state (`chain-status`) and relays
  to the main agent; it never executes needs itself. the main
  agent executes with its own tools and continues the chain.
- **continuation is mechanical.** `bidipoqo.py continue --chain
  <original-id> --text "<what was done + proof>"` derives linkage,
  turn number, and origin/cap/deadline inheritance from spool
  state, publishes previous-context + new-information files under
  `/context`, and declares them as manifest inputs. refusals before
  signing: unknown chain, not waiting-on-needs, next turn already
  exists (single-flight — parallel retries cannot branch), or the
  needs result does not match a signed event (an unsigned result
  file alone cannot mint a signed continuation under the chain's
  origin). `chain-status` and `wait --chain` read the same local
  aggregation.
- **turn cap + deadline are service config** (open decision 6):
  default 10 turns / 3600s. per-origin policy via
  `BIDIPOQO_CHAIN_ORIGIN_POLICY` (e.g. hardchats cap 3 for /ai);
  submit requests may only tighten, never loosen, on both the api
  and the connector (`--turn-cap` / `--deadline-seconds`, env
  `WAKE_CHAIN_TURN_CAP` / `WAKE_CHAIN_DEADLINE_SECONDS`, config
  `chain_policy`). expiry is a failed chain naming where it
  stalled, surfaced in `/status` and by the wake — never a silent
  hang.
- **design-review holes, folded in** (worker review, dec 11):
  unsigned needs/results minting signed continuations (signed-event
  match + event/result turn agreement required), wake dedupe not
  being exactly-once (dedupe + authoritative `chain-status` re-read
  before acting, so a duplicate wake cannot repeat side effects),
  and branch/terminal races (single-flight continuation,
  earliest-done arbitration in aggregation).

consumer contract (hardchats /ai is the reference consumer): submit
via machine-submit with `origin` declared, poll `/status` on the
returned id with the machine bearer, post nothing until
`chain_state` is done (post `answer`) or failed (post/surface
`error`). waiting-on-needs and working both mean keep polling.
