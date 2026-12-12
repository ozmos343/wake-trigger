#!/usr/bin/env bash
# wake-spool.sh — hook poll script for wake-trigger.
#
# polls ~/hooks/spool/in/ for the oldest *.json event, claims it by
# moving it to ~/hooks/spool/processing/ so it can't double-fire,
# then wakes the worker with the event as payload. before claiming,
# chain-scan checks spool state for a chain turn waiting on needs
# (or failed by cap/deadline) and wakes once per chain+turn with the
# needs block + chain context, so the main agent can execute the
# needs block and submit a continuation. if there is no job and no
# chain needs, stays silent.
# verification is NOT done here — that is the harness's job, in the
# worker run. this script only claims and wakes.
#
# why polling: a shell script cannot wake the agent directly; the
# runtime wakes it on a cron clock or a hook's polled condition, and
# this 5s spool poll is that final hop (SPEC.md). one job per poll,
# oldest first, so a burst drains in submission order across polls
# instead of one worker turn juggling several events.
#
# interface: sourced runtime provides silent/wake; HATCH_HOOK_DRY_RUN=1
# reports without claiming. the claimed file in processing/ is what
# the worker hands to harness verify (hooks/PROMPT.md); on rejection
# the worker moves it to rejected/, on success the result lands in
# spool/out/<id>.json. this script never deletes anything.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

SPOOL_IN="$HOME/hooks/spool/in"
PROCESSING="$HOME/hooks/spool/processing"
mkdir -p "$SPOOL_IN" "$PROCESSING"

# bridge sync, best effort: pull bridged events down from the hub api
# into the spool before checking, so a bridged event can be picked up
# in this same poll. never breaks the hook: any failure is swallowed.
# skipped in dry runs so a dry run moves nothing.
if [ "${HATCH_HOOK_DRY_RUN:-0}" != "1" ]; then
  python3 "$HOME/workspace/wake-trigger/bridge/bridge.py" sync 2>/dev/null || true
fi

# chain needs wake: deduped once per chain+turn by chain-scan state.
# dry runs report without marking state or waking.
if [ "${HATCH_HOOK_DRY_RUN:-0}" = "1" ]; then
  chain_payload="$(python3 "$HOME/workspace/wake-trigger/hooks/chain-scan.py" --dry-run 2>/dev/null || true)"
  if [ -n "$chain_payload" ]; then
    silent "would wake for chain needs" "$chain_payload"
    exit 0
  fi
else
  chain_payload="$(python3 "$HOME/workspace/wake-trigger/hooks/chain-scan.py" 2>/dev/null || true)"
  if [ -n "$chain_payload" ]; then
    wake "bidipoqo chain needs" "$chain_payload"
    exit 0
  fi
fi

# oldest *.json by mtime. empty output means no jobs.
oldest="$(find "$SPOOL_IN" -maxdepth 1 -name '*.json' -type f -printf '%T@ %p\n' 2>/dev/null | sort -n | head -n 1 | cut -d' ' -f2- || true)"

if [ -z "$oldest" ]; then
  silent "no spool jobs"
  exit 0
fi

id="$(basename "$oldest" .json)"
dest="$PROCESSING/$id.json"

# dry runs must not consume a job: report what would happen, move nothing.
if [ "${HATCH_HOOK_DRY_RUN:-0}" = "1" ]; then
  silent "would wake for job $id" "{\"id\":\"$id\",\"dry_run\":true}"
  exit 0
fi

mv "$oldest" "$dest"
payload="$(cat "$dest")"
wake "wake-trigger job $id" "$payload"
exit 0
