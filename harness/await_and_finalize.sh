#!/usr/bin/env bash
# One-shot match finalizer (transport-resilient).
#
# Waits for the in-flight dedicated match identified by MATCH_ID to end (dota2
# exits cleanly via dota_quit_after_game=1, OR run_match.sh SIGTERMs it at
# MATCH_TIMEOUT), then relocates the replay and normalizes the match JSON.
# Everything it learns goes to a single status file we can Read later even if the
# interactive tool transport is flaky. Idempotent via a lock file.
#
# Usage: await_and_finalize.sh <MATCH_ID>
set -uo pipefail
ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
MATCH_ID="${1:?need MATCH_ID}"
STATUS="$ROOT/logs/finalize-${MATCH_ID}.status"
LOCK="$ROOT/logs/finalize-${MATCH_ID}.lock"
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"

# idempotency: refuse to double-run
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "$(date -u +%FT%TZ) another finalizer holds the lock; exiting" >> "$STATUS"
  exit 0
fi
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT

echo "=== finalize start $(date -u +%FT%TZ) MATCH_ID=$MATCH_ID ===" >> "$STATUS"

# 1) wait for THIS match to be over. Key on the match's own dota log, which
#    run_match.sh writes "[run_match] dota exited after" / "[run_match] TIMEOUT"
#    to right before it relocates — so this is match-specific and does NOT block on
#    some OTHER concurrent match's dota2/run_match.sh (the bug in the first version,
#    which used a global `pgrep dota2`). Cap our own wait well past MATCH_TIMEOUT.
DOTA_LOG="$ROOT/logs/match-${MATCH_ID}.dota.log"
DEADLINE=$(( $(date +%s) + 3000 ))
ended=no
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  if [ -f "$DOTA_LOG" ] && grep -qE '\[run_match\] (dota exited after|TIMEOUT after)' "$DOTA_LOG" 2>/dev/null; then
    ended=yes; break
  fi
  sleep 10
done
echo "$(date -u +%FT%TZ) match ended marker seen=${ended} (log=$DOTA_LOG)" >> "$STATUS"

# small settle so SourceTV finishes flushing the trailer to disk
sleep 5

# 2) make sure replays are relocated into $ROOT/replays
"$ROOT/harness/relocate_replays.sh" >> "$STATUS" 2>&1 || echo "$(date -u +%FT%TZ) relocate non-zero" >> "$STATUS"

# 3) record what we have on disk
echo "--- botstate ---" >> "$STATUS"
wc -l "$ROOT/matches/botstate/${MATCH_ID}.jsonl" >> "$STATUS" 2>&1 || echo "no botstate jsonl" >> "$STATUS"
echo "--- replays (newest 5) ---" >> "$STATUS"
ls -t "$ROOT/replays/"*.dem 2>/dev/null | head -5 >> "$STATUS" || echo "no .dem in replays/" >> "$STATUS"

# 3b) parse THIS match's replay EXPLICITLY. Do NOT rely on normalize_match.py's mtime
# auto-discovery: the botstate jsonl mtime is when the ingester DIED (early, per the
# 64KB bug — often ~30 min before match end), so the ±5 min auto-discovery window
# misses the replay entirely (observed: winner=unknown, replay=False, which then
# OVERWROTE a correct canonical JSON). Pick the newest .dem (relocate just moved this
# match's completed .dem in; right after match end it is the most-recently-modified)
# and parse it ourselves, then hand the parsed JSON to normalize via --replay.
DEMPARSER="$ROOT/tools/dem-parser/dem-parser"
REPLAY_JSON="$ROOT/matches/replay/${MATCH_ID}.json"
mkdir -p "$ROOT/matches/replay"
NEWEST_DEM="$(ls -t "$ROOT/replays/"*.dem 2>/dev/null | head -1)"
REPLAY_ARGS=()
echo "--- dem-parse (newest=$NEWEST_DEM) ---" >> "$STATUS"
if [ -n "$NEWEST_DEM" ] && [ -x "$DEMPARSER" ]; then
  if "$DEMPARSER" --out "$REPLAY_JSON" "$NEWEST_DEM" >> "$STATUS" 2>&1; then
    REPLAY_ARGS=(--replay "$REPLAY_JSON")
  else
    echo "$(date -u +%FT%TZ) dem-parse non-zero (continuing botstate-only)" >> "$STATUS"
  fi
else
  echo "$(date -u +%FT%TZ) no .dem or no dem-parser; botstate-only" >> "$STATUS"
fi

# 4) normalize → matches/<id>.json. Pass the parsed replay EXPLICITLY (+ --no-auto-replay
# so a stale mtime match can never silently override it). normalize has NO --match-id flag.
echo "--- normalize ---" >> "$STATUS"
PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python "$PY" "$ROOT/harness/normalize_match.py" \
  --botstate "$ROOT/matches/botstate/${MATCH_ID}.jsonl" \
  "${REPLAY_ARGS[@]}" \
  --no-auto-replay \
  --output "$ROOT/matches/${MATCH_ID}.json" >> "$STATUS" 2>&1 \
  || echo "$(date -u +%FT%TZ) normalize non-zero" >> "$STATUS"

# 5) emit the verdict in a grep-friendly form
echo "--- verdict ---" >> "$STATUS"
"$PY" - "$ROOT/matches/${MATCH_ID}.json" >> "$STATUS" 2>&1 <<'PY'
import json,sys
try:
    d=json.load(open(sys.argv[1]))
except Exception as e:
    print("VERDICT winner=ERROR (%s)"%e); sys.exit(0)
players=d.get("players") or d.get("bots") or []
nz=sum(1 for p in players if (p.get("kills",0) or p.get("deaths",0) or p.get("assists",0)))
objs=d.get("objectives") or d.get("objective_events") or []
print("VERDICT winner=%s duration=%s data_sources=%s players=%d nonzero_kda=%d objectives=%d match_id_dem=%s"%(
    d.get("winner"), d.get("duration_seconds"), d.get("data_sources"),
    len(players), nz, len(objs), d.get("match_id_dem")))
PY

echo "=== finalize done $(date -u +%FT%TZ) ===" >> "$STATUS"
