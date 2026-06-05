#!/usr/bin/env bash
# backfill_replays.sh — parse every .dem in replays/ into matches/replay/*.json.
#
# Purpose: build a regression baseline of replay-summary JSON so that future
# changes to normalize_match.py / dem-parser have something stable to diff
# against. This is run-once; cron later if needed.
#
# Design choices:
#   - Call the dem-parser binary directly (not via replay_parser.py). The wrapper
#     is fine but adds a Python startup and just shells out anyway; calling the
#     binary keeps stderr/exit-code handling transparent and lets us apply a
#     per-replay timeout cleanly.
#   - Skip when the output JSON is newer than the .dem (idempotent re-runs).
#   - On failure we still write a JSON sentinel ({"error":..., "stderr":...})
#     so we don't retry the same broken replay every time.
#   - 30s per-replay wall-clock cap via `timeout` — manta is fast (<3s on
#     44MB replays in practice) so anything past 30s is a hang.

set -u

REPLAY_DIR="${REPLAY_DIR:-${AEGIS_ROOT}/replays}"
OUT_DIR="${OUT_DIR:-${AEGIS_ROOT}/matches/replay}"
PARSER="${PARSER:-${AEGIS_ROOT}/tools/dem-parser/dem-parser}"
TIMEOUT_SEC="${TIMEOUT_SEC:-30}"

mkdir -p "$OUT_DIR"

if [[ ! -x "$PARSER" ]]; then
  echo "backfill: parser missing at $PARSER" >&2
  exit 1
fi

if [[ ! -d "$REPLAY_DIR" ]]; then
  echo "backfill: replay dir missing at $REPLAY_DIR" >&2
  exit 1
fi

parsed=0
failed=0
skipped=0
failed_names=()

shopt -s nullglob
for dem in "$REPLAY_DIR"/*.dem; do
  stem="$(basename "$dem" .dem)"
  out="$OUT_DIR/$stem.json"

  # Idempotent skip: output exists AND is newer than (or equal to) the .dem.
  if [[ -f "$out" && "$out" -nt "$dem" ]]; then
    skipped=$((skipped + 1))
    echo "skip   $stem (up to date)" >&2
    continue
  fi

  # Capture stderr separately so we can stuff it into the sentinel on failure.
  err_file="$(mktemp)"
  # Use the parser's --out flag so we don't accidentally truncate $out on
  # parser crash mid-write; --out writes atomically (Create+Encode+close).
  if timeout --kill-after=5s "$TIMEOUT_SEC" "$PARSER" --out "$out" "$dem" 2>"$err_file"; then
    # Pull a couple of summary fields out via python (jq isn't guaranteed here).
    summary="$(python3 -c '
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except Exception as e:
    print("unreadable-json:" + str(e))
    sys.exit(0)
w = d.get("winner", "?")
dur = d.get("duration", 0) or 0
heroes = len(d.get("heroes", []))
print("winner={} duration={:.0f} heroes={}".format(w, dur, heroes))
' "$out" 2>/dev/null || echo "summary-extract-failed")"
    echo "parsed $stem: $summary" >&2
    parsed=$((parsed + 1))
  else
    rc=$?
    reason="exit=$rc"
    if [[ $rc -eq 124 || $rc -eq 137 ]]; then
      reason="timeout after ${TIMEOUT_SEC}s"
    fi
    stderr_blob="$(tr -d '\000' <"$err_file" | head -c 4000)"
    # Write a sentinel so future runs skip (if newer than .dem).
    python3 -c '
import json, sys
json.dump({"error": sys.argv[1], "stderr": sys.argv[2]}, open(sys.argv[3], "w"), indent=2)
' "$reason" "$stderr_blob" "$out"
    # Touch sentinel to be newer than dem so we don't retry next run.
    touch "$out"
    echo "FAILED $stem: $reason" >&2
    failed=$((failed + 1))
    failed_names+=("$stem")
  fi
  rm -f "$err_file"
done

echo "parsed $parsed / failed $failed / skipped $skipped" >&2
if (( failed > 0 )); then
  echo "failed replays: ${failed_names[*]}" >&2
fi
