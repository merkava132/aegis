#!/usr/bin/env bash
# Harness-tracked wrapper: guarantees a finalizer is running for MATCH_ID, then
# blocks until the verdict is ready and prints it. Designed to be launched via
# the Bash tool's run_in_background so the harness delivers a completion
# notification even when the interactive tool transport is flaky.
set -uo pipefail
ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
MATCH_ID="${1:?need MATCH_ID}"
STATUS="$ROOT/logs/finalize-${MATCH_ID}.status"
JSON="$ROOT/matches/${MATCH_ID}.json"

# 1) ensure a finalizer exists (idempotent: finalizer self-locks)
if ! pgrep -f "[a]wait_and_finalize.sh ${MATCH_ID}" >/dev/null 2>&1; then
  nohup "$ROOT/harness/await_and_finalize.sh" "$MATCH_ID" >/dev/null 2>&1 &
  disown || true
fi

# 2) wait for the done marker (or json) up to a generous deadline
DEADLINE=$(( $(date +%s) + 2700 ))
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  if [ -f "$STATUS" ] && grep -q "finalize done" "$STATUS" 2>/dev/null; then
    break
  fi
  sleep 15
done

echo "===== WAIT_FOR_VERDICT MATCH_ID=$MATCH_ID @ $(date -u +%FT%TZ) ====="
if [ -f "$STATUS" ]; then
  echo "----- finalize status (tail) -----"
  tail -40 "$STATUS"
else
  echo "no status file — finalizer never wrote one"
fi
echo "----- json present? -----"
ls -la "$JSON" 2>&1 || echo "no matches/${MATCH_ID}.json"
echo "===== END ====="
