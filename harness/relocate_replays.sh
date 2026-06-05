#!/usr/bin/env bash
#
# Move new .dem replays from Steam's replay dir into Aegis storage.
#
# Idempotent: skips files that already exist at the destination with the same
# size. Steam's disk is small (~46G free); Aegis is on the big disk.
#
# Usage:
#   harness/relocate_replays.sh
#
# Env:
#   STEAM_REPLAY_DIR  override source dir
#   AEGIS_REPLAY_DIR  override destination dir

set -uo pipefail

ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
GUARD_PREFIX="${AEGIS_ROOT}/"

SRC="${STEAM_REPLAY_DIR:-${HOME}/.local/share/Steam/steamapps/common/dota 2 beta/game/dota/replays}"
DST="${AEGIS_REPLAY_DIR:-$ROOT/replays}"

# Guard: destination must live under Aegis.
case "$DST/" in
  "$GUARD_PREFIX"*) : ;;
  *) echo "[relocate] FATAL: destination outside guard: $DST" >&2; exit 2 ;;
esac

if [ ! -d "$SRC" ]; then
  echo "[relocate] source missing, nothing to do: $SRC"
  exit 0
fi
mkdir -p "$DST"

moved=0; skipped=0; failed=0; bytes_moved=0

# NUL-separated to handle any filename.
# Recurse (no -maxdepth): on a clean `dota_quit_after_game 1` exit, dota MOVES the
# finished .dem (the one WITH the CDemoFileInfo trailer) into
# "$SRC/discarded/replays/auto-*.dem" — a top-level-only scan misses it (the bug
# that made relocate report moved=0 while a completed replay sat in discarded/).
# relocate runs only at match end, so there is no growing in-progress file to race.
tmp="$(mktemp)"
find "$SRC" -type f -name '*.dem' -print0 > "$tmp" 2>/dev/null || true

while IFS= read -r -d '' src_file; do
  base="$(basename -- "$src_file")"
  dst_file="$DST/$base"
  src_sz="$(stat -c '%s' -- "$src_file" 2>/dev/null || echo 0)"

  if [ -f "$dst_file" ]; then
    dst_sz="$(stat -c '%s' -- "$dst_file" 2>/dev/null || echo 0)"
    if [ "$src_sz" = "$dst_sz" ] && [ "$src_sz" -gt 0 ]; then
      # Already relocated; remove source to free Steam disk.
      rm -f -- "$src_file" && skipped=$((skipped + 1)) || failed=$((failed + 1))
      continue
    fi
    # Size mismatch — don't clobber, warn.
    echo "[relocate] WARNING: dst exists with different size, leaving src: $base (src=$src_sz dst=$dst_sz)" >&2
    failed=$((failed + 1))
    continue
  fi

  # mv works cross-device (falls back to copy+unlink).
  if mv -- "$src_file" "$dst_file" 2>/dev/null; then
    moved=$((moved + 1))
    bytes_moved=$((bytes_moved + src_sz))
  else
    echo "[relocate] WARNING: mv failed: $src_file -> $dst_file" >&2
    failed=$((failed + 1))
  fi
done < "$tmp"
rm -f "$tmp"

echo "[relocate] moved=$moved skipped=$skipped failed=$failed bytes_moved=$bytes_moved src=$SRC dst=$DST"
exit 0
