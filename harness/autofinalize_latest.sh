#!/usr/bin/env bash
# Self-contained "finalize the most recent match" driver, resilient to interactive
# transport outages. Discovers the newest match id from the dota logs, waits for the
# match to end, runs await_and_finalize.sh, and prints the verdict. Intended to be
# launched via the Bash tool's run_in_background so the harness fires a completion
# notification when the verdict is ready.
#
# Usage: autofinalize_latest.sh [MATCH_ID]
#   If MATCH_ID is omitted, picks the newest logs/match-*.dota.log.
set -uo pipefail
ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"

MATCH_ID="${1:-}"
if [ -z "$MATCH_ID" ]; then
  newest_log="$(ls -t "$ROOT"/logs/match-*.dota.log 2>/dev/null | head -1)"
  if [ -z "$newest_log" ]; then
    echo "AUTOFINALIZE: no match-*.dota.log found; nothing to do"
    exit 0
  fi
  MATCH_ID="$(basename "$newest_log" .dota.log | sed 's/^match-//')"
fi
echo "AUTOFINALIZE: MATCH_ID=$MATCH_ID @ $(date -u +%FT%TZ)"

# Hand off to the finalizer (it self-waits for dota+run_match to exit, then relocates,
# parses the newest .dem, normalizes with explicit --replay, and writes the verdict).
"$ROOT/harness/await_and_finalize.sh" "$MATCH_ID"

STATUS="$ROOT/logs/finalize-${MATCH_ID}.status"
echo "===== AUTOFINALIZE VERDICT ($MATCH_ID) ====="
grep -E 'VERDICT|normalize|relocate|dem-parse|processes ended' "$STATUS" 2>/dev/null || tail -20 "$STATUS" 2>/dev/null
echo "===== END AUTOFINALIZE ====="
