#!/usr/bin/env bash
# wake-spool.sh — hook poll script for wake-trigger.
#
# detects work for the worker: bridged events pulled down by bridge
# sync, chain turns waiting on needs (or failed by cap/deadline)
# found by chain-scan, and signed events in ~/hooks/spool/in/.
# claims a job by moving it to ~/hooks/spool/processing/ so it
# can't double-fire, then wakes the worker with the event as
# payload. chain needs wake once per chain+turn with the needs
# block + chain context, so the main agent can execute the needs
# block and submit a continuation. if there is no job and no chain
# needs, stays silent.
# verification is NOT done here — that is the harness's job, in the
# worker run. this script only claims and wakes.
#
# why blocking: a shell script cannot wake the agent directly; the
# runtime wakes it on a cron clock or a hook's polled condition.
# the hook poll interval has a 5s floor, so a plain poll adds up
# to 5s of detection latency per hop. instead, one poll invocation
# blocks: it runs a detection pass, and if nothing is found it
# waits — checking the spool dirs every 0.25s and re-running the
# full pass (bridge sync + chain-scan) every WAKE_POLL_PASS_SECONDS
# — for up to WAKE_POLL_BLOCK_SECONDS, waking the moment work
# appears. detection latency drops to ~0.25s for spool events and
# ~pass cadence for api-submitted jobs. the 5s interval still
# applies between invocations, so each block cycle has a ~5s gap;
# at the default 240s block that gap is ~2% of the time. set
# WAKE_POLL_BLOCK_SECONDS=0 for the old single-pass poll.
# one job per wake, oldest first, so a burst drains in submission
# order across wakes instead of one worker turn juggling several
# events.
#
# interface: sourced runtime provides silent/wake; HATCH_HOOK_DRY_RUN=1
# reports without claiming and never blocks (single pass). the
# claimed file in processing/ is what the worker hands to harness
# verify (hooks/PROMPT.md); on rejection the worker moves it to
# rejected/, on success the result lands in spool/out/<id>.json.
# this script never deletes anything.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

SPOOL_IN="$HOME/hooks/spool/in"
SPOOL_OUT="$HOME/hooks/spool/out"
PROCESSING="$HOME/hooks/spool/processing"
mkdir -p "$SPOOL_IN" "$SPOOL_OUT" "$PROCESSING"

BLOCK_SECONDS="${WAKE_POLL_BLOCK_SECONDS:-240}"
PASS_SECONDS="${WAKE_POLL_PASS_SECONDS:-2}"
case "$BLOCK_SECONDS" in ''|*[!0-9]*) BLOCK_SECONDS=240 ;; esac
case "$PASS_SECONDS" in ''|*[!0-9]*|0) PASS_SECONDS=2 ;; esac

# cheap signature of spool/out so the wait loop notices a new or
# updated result (a chain turn landing in needs) without running
# chain-scan four times a second.
spool_out_sig() {
  find "$SPOOL_OUT" -maxdepth 1 -name '*.json' -type f \
    -printf '%f %T@\n' 2>/dev/null | sort | cksum
}

# one detection pass. wakes and exits on a hit; returns 1 when
# there is nothing to do. every fallible step is guarded: called
# in a conditional context, set -e does not apply inside here.
pass() {
  # bridge sync, best effort: pull bridged events down from the hub
  # api into the spool before checking, so a bridged event can be
  # picked up in this same pass; also posts finished results back.
  # never breaks the hook: any failure is swallowed. skipped in
  # dry runs so a dry run moves nothing.
  if [ "${HATCH_HOOK_DRY_RUN:-0}" != "1" ]; then
    python3 "$HOME/workspace/wake-trigger/bridge/bridge.py" sync 2>/dev/null || true
  fi

  # chain needs wake: deduped once per chain+turn by chain-scan
  # state. dry runs report without marking state or waking.
  local chain_payload=""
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
  local oldest=""
  oldest="$(find "$SPOOL_IN" -maxdepth 1 -name '*.json' -type f -printf '%T@ %p\n' 2>/dev/null | sort -n | head -n 1 | cut -d' ' -f2- || true)"
  if [ -z "$oldest" ]; then
    return 1
  fi

  local id dest payload
  id="$(basename "$oldest" .json)"
  dest="$PROCESSING/$id.json"

  # dry runs must not consume a job: report, move nothing.
  if [ "${HATCH_HOOK_DRY_RUN:-0}" = "1" ]; then
    silent "would wake for job $id" "{\"id\":\"$id\",\"dry_run\":true}"
    exit 0
  fi

  # claim. if the move fails the job was raced away; report
  # nothing and let the next pass sort it out.
  mv "$oldest" "$dest" 2>/dev/null || return 1
  payload="$(cat "$dest" 2>/dev/null || true)"
  wake "wake-trigger job $id" "$payload"
  exit 0
}

# dry runs and block-disabled: single pass, the old behavior.
if [ "${HATCH_HOOK_DRY_RUN:-0}" = "1" ] || [ "$BLOCK_SECONDS" -le 0 ]; then
  pass || silent "no spool jobs"
  exit 0
fi

# blocking wait: pass, then wait up to PASS_SECONDS — breaking
# early the moment the spool changes — until the block budget
# runs out. pass exits the script itself on a wake.
start=$SECONDS
out_sig="$(spool_out_sig)"
while [ $((SECONDS - start)) -lt "$BLOCK_SECONDS" ]; do
  pass || true
  ticks=$((PASS_SECONDS * 4))
  while [ "$ticks" -gt 0 ]; do
    if compgen -G "$SPOOL_IN/*.json" >/dev/null \
       || [ "$(spool_out_sig)" != "$out_sig" ]; then
      break
    fi
    sleep 0.25
    ticks=$((ticks - 1))
  done
  out_sig="$(spool_out_sig)"
done

silent "no spool jobs"
exit 0
