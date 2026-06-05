#!/usr/bin/env bash
#
# sync_gametracking.sh
#
# Pulls the latest convars.txt + commands.txt + bot proto from
# SteamDatabase/GameTracking-Dota2, diffs against the last-synced copies,
# and writes any bot-related differences to logs/cvar-diff-<ts>.md.
#
# Idempotent: if nothing changed, no diff file is written.
# Cron-friendly: exits 0 when there's nothing new; non-zero only on fetch
# failure.
#
# Usage:
#   ./harness/sync_gametracking.sh           # normal incremental sync
#   ./harness/sync_gametracking.sh --force   # always write a diff file
#
set -euo pipefail

AEGIS_ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
GT_DIR="${AEGIS_ROOT}/tools/gametracking"
DUMP_DIR="${GT_DIR}/DumpSource2"
PROTO_DIR="${GT_DIR}/Protobufs"
LOG_DIR="${AEGIS_ROOT}/logs"
PREV_DIR="${GT_DIR}/.prev"
RAW_BASE="https://raw.githubusercontent.com/SteamDatabase/GameTracking-Dota2/master"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
FORCE="${1:-}"

mkdir -p "${DUMP_DIR}" "${PROTO_DIR}" "${LOG_DIR}" "${PREV_DIR}"

# Files to track. Format: <local_relpath_under_GT_DIR>|<remote_relpath>
FILES=(
  "DumpSource2/convars.txt|DumpSource2/convars.txt"
  "DumpSource2/commands.txt|DumpSource2/commands.txt"
  "Protobufs/dota_gcmessages_common_bot_script.proto|Protobufs/dota_gcmessages_common_bot_script.proto"
)

fetch_file() {
  local rel="$1"
  local dst="${GT_DIR}/${rel}"
  local tmp="${dst}.tmp.$$"
  if ! curl -sSfL --retry 3 --retry-delay 2 -o "${tmp}" "${RAW_BASE}/${rel}"; then
    rm -f "${tmp}"
    echo "[sync] FAIL fetch ${rel}" >&2
    return 1
  fi
  # Stage prev copy before overwriting
  if [[ -f "${dst}" ]]; then
    mkdir -p "$(dirname "${PREV_DIR}/${rel}")"
    cp -f "${dst}" "${PREV_DIR}/${rel}"
  fi
  mv -f "${tmp}" "${dst}"
}

for entry in "${FILES[@]}"; do
  rel="${entry%%|*}"
  fetch_file "${rel}"
done

# Build the per-run diff. We narrow to bot-relevant lines only.
DIFF_FILE="${LOG_DIR}/cvar-diff-${TS}.md"
TMP_DIFF="$(mktemp)"
trap 'rm -f "${TMP_DIFF}"' EXIT

{
  echo "# GameTracking-Dota2 cvar/command/proto diff"
  echo
  echo "Generated: ${TS}"
  echo
} > "${TMP_DIFF}"

changes_found=0
for entry in "${FILES[@]}"; do
  rel="${entry%%|*}"
  prev="${PREV_DIR}/${rel}"
  cur="${GT_DIR}/${rel}"
  [[ -f "${prev}" ]] || continue
  if cmp -s "${prev}" "${cur}"; then continue; fi

  case "${rel}" in
    *convars.txt|*commands.txt)
      # Show only +/- lines mentioning bot-relevant tokens.
      filtered="$(diff -U0 "${prev}" "${cur}" \
        | grep -E '^[+-]' \
        | grep -Ev '^(\+\+\+|---)' \
        | grep -Ei 'dota_bot|dota_local|dota_force_bot|dota_force_gamemode|fake_client|bot_script|fill_with_bots|dota_wait_for_players|sv_cheats|sv_lan|jointeam|dota_create_fake|dota_practice|dota_lobby|dota_match_game_modes|dota_surrender' \
        || true)"
      if [[ -n "${filtered}" ]]; then
        changes_found=1
        {
          echo "## ${rel}"
          echo
          echo '```diff'
          echo "${filtered}"
          echo '```'
          echo
        } >> "${TMP_DIFF}"
      fi
      ;;
    *.proto)
      changes_found=1
      {
        echo "## ${rel}"
        echo
        echo '```diff'
        diff -U2 "${prev}" "${cur}" || true
        echo '```'
        echo
      } >> "${TMP_DIFF}"
      ;;
  esac
done

if [[ "${changes_found}" -eq 1 || "${FORCE}" == "--force" ]]; then
  mv -f "${TMP_DIFF}" "${DIFF_FILE}"
  trap - EXIT
  echo "[sync] wrote ${DIFF_FILE}"
else
  echo "[sync] no bot-relevant changes since last sync"
fi
