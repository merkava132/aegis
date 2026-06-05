#!/usr/bin/env bash
#
# Aegis GSI cfg installer.
#
# Symlinks harness/gsi/aegis.cfg into the Dota cfg tree at
#   <dota>/game/dota/cfg/gamestate_integration/aegis.cfg
# which is where Valve's GSI client looks for registration files at engine
# boot. Creates the parent directory if it doesn't exist. Idempotent —
# safe to re-run; replaces an existing aegis.cfg symlink/file.
#
# Usage:
#   harness/install_gsi_cfg.sh
#
# Env:
#   DOTA_HOME   Override Dota install root.
#               Default: ~/.local/share/Steam/steamapps/common/dota 2 beta
#
# Exit codes:
#   0  installed (or already present and pointing at the right source)
#   1  source cfg missing
#   2  could not create cfg/gamestate_integration dir
#   3  symlink failed

set -uo pipefail

ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
DOTA_HOME="${DOTA_HOME:-${HOME}/.local/share/Steam/steamapps/common/dota 2 beta}"
SRC="$ROOT/harness/gsi/aegis.cfg"
GSI_DIR="$DOTA_HOME/game/dota/cfg/gamestate_integration"
DST="$GSI_DIR/aegis.cfg"

if [ ! -f "$SRC" ]; then
  echo "[install_gsi_cfg] FATAL: source cfg not found at $SRC" >&2
  exit 1
fi

if ! mkdir -p "$GSI_DIR"; then
  echo "[install_gsi_cfg] FATAL: cannot create $GSI_DIR" >&2
  exit 2
fi

# If a symlink/file already exists and points at the right place, no-op.
if [ -L "$DST" ] && [ "$(readlink "$DST")" = "$SRC" ]; then
  echo "[install_gsi_cfg] already installed: $DST -> $SRC"
  exit 0
fi

# Otherwise replace.
rm -f "$DST"
if ! ln -s "$SRC" "$DST"; then
  echo "[install_gsi_cfg] FATAL: failed to symlink $SRC -> $DST" >&2
  exit 3
fi

echo "[install_gsi_cfg] installed: $DST -> $SRC"
exit 0
