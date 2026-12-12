# push transport sketch

status: phase 0 + phase 1 shipped (dec 11, 2026); phases 2-3 are
proposals. nothing here changes the signed event, the spool, or
the chain contract — push is transport only.

## where the time goes

a chained `/ai` through hardchats took ~94s end to end, ~79s
honest (15s was a deliberate sleep before the continuation).
rough inventory of one chain, before phase 0:

- model turns: turn 1, the wake relay, turn 2 — ~20-25s each.
  this is the floor. an llm turn is an llm turn.
- plumbing hops, each bounded by a poll interval:
  - bridge fetch (api pending → spool/in): ≤5s, rode the hook poll
  - hook pickup (spool/in → worker wake): ≤5s, hook interval
  - needs detection (spool/out → chain wake): ≤5s, rode the hook poll
  - bridge post (spool/out → api): ≤5s, rode the hook poll
  - daemon poll (api status → irc post): daemon's interval
  - average plumbing ≈ half-interval per hop, ~13s total.

## phase 0: blocking poll (shipped dec 11, 2026)

the hook poll interval has a 5s floor in the runtime; it cannot
be tightened. so the poll script blocks instead: one invocation
runs a detection pass, then waits up to 240s
(`WAKE_POLL_BLOCK_SECONDS`), checking spool dirs every 0.25s and
re-running the full pass (bridge sync + chain-scan) every 2s
(`WAKE_POLL_PASS_SECONDS`), waking the moment work appears.
`WAKE_POLL_BLOCK_SECONDS=0` restores the old single-pass poll.

measured: connector job claimed ~0.9s after submit (detection
≤0.25s + bridge sync ~0.63s, which runs first in the pass).
api-submitted jobs and result posts now wait ≤2s instead of ≤5s.
remaining plumbing ≈ 4-6s average per chain. the 5s interval
still applies between invocations, so each 240s block cycle has
a ~5s gap (~2% of the time) where latency briefly returns.

## principle for phases 1-3

push replaces waiting, not state. the spool and the api's sqlite
aggregation stay the source of truth; every push channel keeps a
slow reconciliation poll behind it (30-60s), so a missed or
dropped push degrades to today's latency instead of breaking.
failure mode of push must always be "slower", never "stuck".

sse over websocket everywhere: every channel here is
server→client only, and sse reconnects with last-event-id for
free. no client→server messages means no ws framing, no ping
protocol of our own (sse comment heartbeats suffice).

## phase 1: bridge push (api → vm)

today bridge sync polls `pending` every pass (2s) and posts
results when it notices them. push shape:

- api gains `GET /bridge/events` (bridge token auth) as an sse
  stream: emits `pending` when a signed event is stored, with
  the event id; heartbeat comment every 15s.
- bridge becomes a long-lived process holding that connection.
  on `pending`, fetch + write spool/in + claim as today. result
  posting triggers off spool/out changes (inotify, or keep
  piggybacking on the wake-spool pass — already ≤2s).
- supervision is the hard part: the vm gets replaced and
  processes die. options considered: systemd user service with
  restart (does it survive vm replacement? home persists, units
  under `~/.config/systemd/user/` persist, but something must
  start them, and recovery is unverifiable until a replacement
  happens), or the wake-spool pass checks-and-restarts the
  bridge daemon each pass (self-healing, no new supervisor,
  failure domain already shared with the hook). decided dec 11,
  2026 (oz): the bodge — wake-spool pass supervises the bridge.
- fallback: bridge sync in the pass stays, at the same 2s
  cadence or slower once push proves out. if the sse connection
  is down, sync covers it; dedupe already exists (claim +
  hash re-post), so double delivery is harmless.

gain: api→spool hop ≤2s → ~0.1s. removes 30 pending-fetches/min
of idle api chatter. cost: one persistent connection to babysit,
reconnect/backoff logic, bridge daemon lifecycle.

### phase 1 as built (dec 11, 2026)

shipped as sketched, with these specifics/deviations:

- endpoint is `GET /api/bidipoqo/bridge/events` (the sketch's
  `/bridge/events` was shorthand; `/bridge/events` is registered
  as an alias). frames carry ids only; signed events still move
  through pending/claim. backlog frames on connect plus daemon
  refetch on (re)connect; dedupe makes the overlap harmless.
- sync phases (pull/report/push) extracted and shared by sync and
  daemon modes — no forked logic. daemon watcher polls the
  spool/out + spool/processing signature every 0.25s (no inotify;
  signature poll was clean enough) and posts results/chain-turn
  reports on change.
- claim-first pass ordering and 30s reconciliation cadence landed
  with it (decision 4): supervisor, chain-scan, claim, conditional
  sync. sync runs every pass while the daemon is unhealthy.
- kill switch is `WAKE_BRIDGE_DAEMON=off` plus a state file
  `bridge-daemon.off` — addition beyond the sketch, because the
  hook process env is not operator-controllable and fallback
  testing needs a live switch. supervisor honors both.
- no-store middleware became pure asgi so the sse stream flushes
  instead of buffering behind BaseHTTPMiddleware.
- operational catch: uvicorn graceful shutdown waited on the open
  sse connection and api restarts hung ~90s until systemd
  hard-killed. `--timeout-graceful-shutdown 5` in the unit;
  restart now ~7s, daemon reconnects + refetches.
- measured live: connector job claimed 0.26s after submit
  (was ~0.9s sync-first); daemon auto-started by supervisor,
  sse connected ~1s later; killed daemon restarted in 2.2s
  (~one pass cadence); api restart → daemon reconnected 1s after
  stream end; off-file fallback: daemon stopped, supervisor did
  not restart it, connector job completed and posted via
  reconciliation sync, daemon back 3.5s after switch removal;
  chained needs probe done in 38.8s end to end. suites: service
  40/40, bridge 26/26, harness 61/61, connector 39/39,
  chain-scan 15/15.

## phase 2: daemon status stream (api → hardchats)

today the daemon polls `/status` (asked to tighten to 1s while a
chain is active). push shape:

- api gains `GET /status/stream?id=<chain_id>` (machine bearer)
  as sse: emits the same aggregate `/status` returns, on every
  turn result / chain-turn report / derived failure. stream
  closes after a terminal state (done/failed).
- daemon subscribes on submit, posts on terminal event, falls
  back to polling if the stream drops before terminal.
- webhook to the cloudzy box was considered and rejected: needs
  an inbound endpoint + its own auth story; sse keeps the
  connection outbound from the daemon, same direction as today.

gain: final-answer hop ≤1s → ~0.1s, and no poll chatter during
long chains. cost: daemon connection handling in bownser
(hardchats' code, their call on timing), api holds one stream
per active chain (trivial at this scale).

## phase 3: page status stream (api → browser)

the bidipoqo page polls status while a job runs. same sse shape
with the ui session cookie; page falls back to polling on error.
pure polish — the page is a proof-of-concept surface, not a
consumer anyone waits on. included per oz (dec 11, 2026) as a
rider on phase 2: same status-stream endpoint, session auth
added alongside machine bearer, never a standalone build.

## what push does not fix

- worker turn latency (~20-25s/turn): model + tool round trips.
  the only lever is fewer steps per turn, already primed.
- the wake relay turn: needs → woken worker re-reads chain-status
  → relays to main agent. a whole model turn to relay. removing
  it needs runtime support (hook handoff straight to main agent);
  not ours to build. the main agent re-reads chain-status itself
  anyway, so the relay is belt-and-suspenders by construction.
- burst drain: one job per wake, 5s interval gap between hook
  invocations. a burst of n jobs still drains one worker turn at
  a time. parallel workers are a different conversation.
- bridge sync duration (~0.63s) inside the pass, before spool
  claim: phase 1 removes sync from the claim path entirely.

## expected end state

chain plumbing ~13s average (pre-phase-0) → ~5s (phase 0) →
~1s (phases 1+2). a chained `/ai` lands around a minute, nearly
all of it model turns. sub-second was never on the table; there
is a mind in the loop and minds take a beat.

## decision points for oz

1. ~~phase order: 1 then 2 (lean), or 2 first because hardchats
   feels it directly?~~ decided dec 11, 2026: phase 1 first,
   built same night.
2. ~~bridge supervision: wake-spool pass as supervisor (lean) vs
   systemd user service?~~ decided dec 11, 2026: the bodge —
   wake-spool pass supervises.
3. ~~page stream (phase 3): worth it at all?~~ decided dec 11,
   2026: included, as a rider on phase 2.
4. ~~idle bridge sync cadence once push is live: keep 2s as belt
   and suspenders, or relax to 30s reconciliation?~~ decided
   dec 11, 2026: 30s reconciliation + claim-first ordering,
   shipped with phase 1.
