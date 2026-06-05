#!/usr/bin/env bash
#
# Install a user-level cron entry for the Aegis nightly prune.
#
# Idempotent: re-runs are safe and will not duplicate the entry. Detection
# uses a stable tag string in the comment line.
#
# Usage:
#   harness/install_cron.sh

set -uo pipefail

ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
PRUNE="$ROOT/harness/prune.sh"
LOG="$ROOT/logs/prune.log"
TAG="# AEGIS_PRUNE_CRON"  # marker line — do not edit
SCHEDULE="0 4 * * *"
CRON_LINE="$SCHEDULE $PRUNE >> $LOG 2>&1"

if [ ! -x "$PRUNE" ]; then
  echo "[install_cron] FATAL: $PRUNE missing or not executable" >&2; exit 2
fi

mkdir -p "$(dirname "$LOG")"

# Pull current crontab (empty if none).
current="$(crontab -l 2>/dev/null || true)"

if printf '%s\n' "$current" | grep -Fq "$TAG"; then
  echo "[install_cron] entry already present; leaving crontab untouched"
  printf '%s\n' "$current" | grep -A1 -F "$TAG" || true
  exit 0
fi

tmp="$(mktemp)"
{
  printf '%s\n' "$current"
  # Trailing newline guard.
  [ -n "$current" ] && printf '\n'
  printf '%s\n' "$TAG"
  printf '%s\n' "$CRON_LINE"
} > "$tmp"

if crontab "$tmp"; then
  echo "[install_cron] installed:"
  echo "  $TAG"
  echo "  $CRON_LINE"
else
  echo "[install_cron] FATAL: crontab install failed" >&2
  rm -f "$tmp"; exit 1
fi
rm -f "$tmp"
exit 0
