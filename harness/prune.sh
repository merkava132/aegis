#!/usr/bin/env bash
#
# Aegis disk hygiene — retention pruner.
#
# Applies per-category retention rules under ${AEGIS_ROOT}/. Normalized
# match summaries (matches/*.json) are NEVER deleted — they feed the loop.
#
# Usage:
#   harness/prune.sh [--dry-run]
#
# Hard guard: refuses to operate on any path outside ${AEGIS_ROOT}/.

set -uo pipefail

ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
GUARD_PREFIX="${AEGIS_ROOT}/"

DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help)
      sed -n '2,12p' "$0"; exit 0 ;;
    *)
      echo "[prune] unknown arg: $arg" >&2; exit 64 ;;
  esac
done

# --- sanity: ROOT must exist and be the Aegis dir ---
if [ ! -d "$ROOT" ]; then
  echo "[prune] FATAL: ROOT $ROOT does not exist" >&2; exit 2
fi
case "$ROOT/" in
  "$GUARD_PREFIX") : ;;
  *) echo "[prune] FATAL: ROOT outside guard prefix" >&2; exit 2 ;;
esac

TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
MODE="LIVE"; [ "$DRY_RUN" -eq 1 ] && MODE="DRY-RUN"
echo "[prune] $TS mode=$MODE root=$ROOT"

TOTAL_BYTES=0
TOTAL_FILES=0

# prune_category <label> <dir> <name-pattern> <mtime-days>
prune_category() {
  local label="$1" dir="$2" pat="$3" days="$4"
  local bytes=0 files=0

  if [ ! -d "$dir" ]; then
    printf "  %-28s skip (dir missing: %s)\n" "$label" "$dir"
    return 0
  fi

  # Hard guard: every candidate path must start with GUARD_PREFIX.
  case "$dir/" in
    "$GUARD_PREFIX"*) : ;;
    *) echo "[prune] WARNING: refusing $label — $dir outside guard" >&2; return 0 ;;
  esac

  # Collect candidates (NUL-separated for safety).
  local tmp
  tmp="$(mktemp)"
  find "$dir" -maxdepth 1 -type f -name "$pat" -mtime "+${days}" -print0 > "$tmp" 2>/dev/null || true

  while IFS= read -r -d '' f; do
    case "$f" in
      "$GUARD_PREFIX"*) : ;;
      *)
        echo "[prune] WARNING: skipping out-of-guard path: $f" >&2
        continue ;;
    esac
    local sz
    sz="$(stat -c '%s' -- "$f" 2>/dev/null || echo 0)"
    bytes=$((bytes + sz))
    files=$((files + 1))
    if [ "$DRY_RUN" -eq 1 ]; then
      :
    else
      rm -f -- "$f" || echo "[prune] WARNING: rm failed: $f" >&2
    fi
  done < "$tmp"
  rm -f "$tmp"

  printf "  %-28s files=%-6d bytes=%-12d (>${days}d, %s)\n" \
    "$label" "$files" "$bytes" "$pat"
  TOTAL_BYTES=$((TOTAL_BYTES + bytes))
  TOTAL_FILES=$((TOTAL_FILES + files))
}

echo "[prune] applying retention:"
prune_category "replays/*.dem"            "$ROOT/replays"        "*.dem"   30
prune_category "matches/raw/*.jsonl"      "$ROOT/matches/raw"    "*.jsonl" 14
prune_category "matches/gsi/*.jsonl"      "$ROOT/matches/gsi"    "*.jsonl" 14
prune_category "matches/replay/*.json"    "$ROOT/matches/replay" "*.json"  60
prune_category "logs/match-*.log"         "$ROOT/logs"           "match-*.log" 14
prune_category "logs/iter-*.md"           "$ROOT/logs"           "iter-*.md"   90

echo "[prune] PROTECTED (never deleted): $ROOT/matches/*.json (normalized summaries)"

# Human-readable total.
human="$TOTAL_BYTES B"
if [ "$TOTAL_BYTES" -ge 1073741824 ]; then
  human="$(awk -v b="$TOTAL_BYTES" 'BEGIN{printf "%.2f GiB", b/1073741824}')"
elif [ "$TOTAL_BYTES" -ge 1048576 ]; then
  human="$(awk -v b="$TOTAL_BYTES" 'BEGIN{printf "%.2f MiB", b/1048576}')"
elif [ "$TOTAL_BYTES" -ge 1024 ]; then
  human="$(awk -v b="$TOTAL_BYTES" 'BEGIN{printf "%.2f KiB", b/1024}')"
fi

echo "[prune] summary mode=$MODE files=$TOTAL_FILES bytes=$TOTAL_BYTES ($human)"
exit 0
