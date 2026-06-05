#!/usr/bin/env bash
#
# Aegis headless test-match launcher (v1.1 — dedicated mode + botworldstate).
#
# Launches Dota 2 with `-dedicated` and connects the new
# `botworldstate_ingester.py` to the protobuf TCP sockets on 12120/12121.
# The v0 telemetry sidecar + GSI listener are intentionally NOT started —
# both depend on a real client (`CreateHTTPRequest` / GSI client) that
# never initialises in dedicated mode. They remain on disk for the future
# "full-client debug mode"; see harness/README.md.
#
# Usage:
#   harness/run_match.sh [GAMEMODE] [TIMESCALE]
#     GAMEMODE  Dota mode int. Default 1 = All Pick. Other useful: 5=AR, 22=Ranked AP.
#     TIMESCALE host_timescale value. Default 2 (stable). >4 drifts.
#
# Env knobs:
#   MATCH_TIMEOUT   total wall-clock seconds before we SIGTERM dota (default 2400).
#   AEGIS_WORKSPACE i3 workspace number to pin the dota window to (default 9).
#                   Dedicated mode usually has no window — skipped silently if so.
#
# Outputs:
#   matches/botstate/<match-id>.jsonl  protobuf frames (one per JSON line)
#   logs/match-<match-id>.dota.log     Dota stdout/stderr
#   logs/match-<match-id>.ingester.log Ingester stdout/stderr
#   replays/                           .dem files (Dota writes via tv_autorecord;
#                                      moved into place by relocate_replays.sh)
#
# Exit codes:
#   0  Dota exited cleanly within timeout (or MATCH_TIMEOUT fired but cleanup ok)
#   2  Dota timed out and we killed it
#   3  Dota binary / Steam not found
#   4  Ingester failed to bind / vendored protos missing
#
# History:
#   v1.0 launched in full-client mode and ran telemetry_sidecar + gsi_listener.
#   v1.1 switches to dedicated + botworldstate. See memory/KNOWN_FAILURES.md for
#   the gotchas (practice_team=4 forfeit; "Failed to parse" warning is harmless;
#   -fill_with_bots is a no-op cvar; etc.).

set -uo pipefail

ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
# DOTA_HOME defaults to a space-free symlink (created during bootstrap) that
# points at "<steam>/steamapps/common/dota 2 beta". The real path has a space
# which trips `basename $0` (unquoted) inside Valve's dota.sh.
DOTA_HOME="${DOTA_HOME:-${AEGIS_ROOT}/dota-link}"
DOTA_SH="$DOTA_HOME/game/dota.sh"
DOTA_APPID="${DOTA_APPID:-570}"
STEAM_BIN="${STEAM_BIN:-/usr/bin/steam}"
MATCH_TIMEOUT="${MATCH_TIMEOUT:-2400}"
AEGIS_WORKSPACE="${AEGIS_WORKSPACE:-9}"

# Python venv that has protobuf installed for the ingester. Kept separate
# from the loop-driver venv at $ROOT/.venv to avoid runtime-dep churn.
INGESTER_PY="${INGESTER_PY:-$ROOT/.venv-botstate/bin/python}"

# Ports the dota botworldstate sockets bind on. Names mirror the dota flags.
BOTSTATE_RADIANT_PORT="${BOTSTATE_RADIANT_PORT:-12120}"
BOTSTATE_DIRE_PORT="${BOTSTATE_DIRE_PORT:-12121}"

GAMEMODE="${1:-1}"
TIMESCALE="${2:-2}"

MATCH_ID="$(date -u +%Y%m%dT%H%M%SZ)"
BOTSTATE="$ROOT/matches/botstate/${MATCH_ID}.jsonl"
INGESTER_LOG="$ROOT/logs/match-${MATCH_ID}.ingester.log"
DOTA_LOG="$ROOT/logs/match-${MATCH_ID}.dota.log"

mkdir -p "$(dirname "$BOTSTATE")" "$(dirname "$DOTA_LOG")"

# --- prerequisites ---
if [ ! -x "$DOTA_SH" ]; then
  echo "[run_match] FATAL: $DOTA_SH not found or not executable" >&2
  exit 3
fi
if [ ! -x "$STEAM_BIN" ]; then
  echo "[run_match] FATAL: $STEAM_BIN not found or not executable" >&2
  exit 3
fi
if ! pgrep -x steam >/dev/null 2>&1; then
  echo "[run_match] FATAL: Steam is not running — -applaunch needs an active Steam client" >&2
  exit 3
fi
if [ ! -x "$INGESTER_PY" ]; then
  echo "[run_match] FATAL: $INGESTER_PY not found. Run: python3 -m venv $ROOT/.venv-botstate && $ROOT/.venv-botstate/bin/pip install protobuf" >&2
  exit 4
fi
if [ ! -f "$ROOT/harness/botstate_protos/dota_gcmessages_common_bot_script_pb2.py" ]; then
  echo "[run_match] FATAL: vendored protos missing in $ROOT/harness/botstate_protos/" >&2
  exit 4
fi

echo "[run_match] match_id=$MATCH_ID gamemode=$GAMEMODE timescale=$TIMESCALE"

# --- cleanup on exit ---
DOTA_PID=""
INGESTER_PID=""
cleanup() {
  echo "[run_match] cleanup (ingester=${INGESTER_PID:-none} dota=${DOTA_PID:-none})"
  [ -n "$DOTA_PID" ]     && kill -TERM "$DOTA_PID"     2>/dev/null || true
  [ -n "$INGESTER_PID" ] && kill -TERM "$INGESTER_PID" 2>/dev/null || true
  sleep 1
  [ -n "$DOTA_PID" ]     && kill -KILL "$DOTA_PID"     2>/dev/null || true
  [ -n "$INGESTER_PID" ] && kill -KILL "$INGESTER_PID" 2>/dev/null || true
  # Belt and braces: any stray dota2 the user did NOT have at script start
  # will be killed by the launcher's parent shell on SIGTERM anyway, but
  # we deliberately do NOT pkill -x dota2 here — the user may have other
  # dota processes running outside Aegis.
}
trap cleanup EXIT INT TERM

# --- launch dota via Steam ---
# We can't invoke dota.sh directly: Ubuntu 24.04's apparmor blocks
# unprivileged user namespaces, so srt-bwrap (used by the sniper runtime)
# fails with "setting up uid map: Permission denied" outside Steam's
# process tree (Steam has an apparmor profile that grants `userns`). Solution:
# tell the already-running Steam to launch dota via `-applaunch`.
#
# Flag rationale (cross-ref memory/KNOWN_FAILURES.md):
#   -dedicated              headless server mode (no rendering, no client SteamAPI)
#   -insecure -nowatchdog   permissive runtime; needed for -dedicated +sv_lan
#   -console -condebug      VConsole + console.log on exit
#   -dev                    enables dota_bot_reload_scripts and dev cvars
#   +sv_lan 1               LAN/local — no matchmaking
#   +sv_cheats 1            required for host_timescale and bot debug cvars
#   +sv_hibernate_when_empty 0   don't pause when nobody connects (we never connect)
#   +dota_bot_practice_script bots   load our vscripts/bots/ tree.
#                           Console emits "Failed to parse" — harmless, see KF.
#   +dota_bot_practice_difficulty 4  unfair
#   +dota_bot_practice_gamemode N    All Pick = 1 (matches +map gamemode N)
#   +dota_bot_practice_team 0        "both teams = bots". Probe verified team=0
#                                    + `+dota_quit_after_game 0` runs cleanly.
#                                    OMITTING this cvar entirely makes the
#                                    lobby start in non-practice mode, which
#                                    forfeits via UpdateAutomaticSurrender
#                                    after 60s of "no player network comm".
#                                    `=4` (Dire only) was the original gotcha;
#                                    `=0` (both) is the correct value here.
#   +dota_bot_practice_start 1       bool — actually start the match after load
#   +dota_quit_after_game 1          quit cleanly after POST_GAME so SourceTV
#                                    finalizes the .dem trailer (CDemoFileInfo →
#                                    winner/KDA). Was 0 (linger for the
#                                    MATCH_TIMEOUT SIGTERM), which truncated the
#                                    replay → no trailer; that blocked box-3.
#   +dota_surrender_on_disconnect 0  defensive: a bot-only lobby still triggers
#                                    `UpdateAutomaticSurrender: Most recent
#                                    network communication from a player was
#                                    60.0 seconds ago` ~60s into GAME_IN_PROGRESS
#                                    because no human player connects. Without
#                                    this the match ends at ~60s every time.
#                                    Setting to 0 was insufficient in our test
#                                    (TBD: try `dota_surrender_on_disconnect_min_players_required`
#                                    or `host_thread_mode 0`). For v1.1 we
#                                    accept short matches; tracked as follow-up.
#   +dota_bot_allow_human_control 0  no human seat
#   +dota_wait_for_players_to_load_timeout 30   don't stall on empty lobby
#   +host_timescale N       speed multiplier (2 stable, 4 risky, >4 drifts)
#   +tv_enable 1 +tv_autorecord 1   write .dem replays into <dota>/dota/replays/
#   +map start gamemode N   drop into the start map in the chosen mode
#   -botworldstatesocket_threaded   serve socket on its own thread
#   -botworldstatetosocket_frames 5 emit every 5th sim tick (~6 frames/30s)
#   -botworldstatetosocket_radiant 12120 / _dire 12121   the protobuf ports
#
#   -fill_with_bots             populate empty slots with bots. Without this
#                               the practice lobby starts with 0 players and
#                               triggers `UpdateAutomaticSurrender` after 60s
#                               of no network comm, forfeiting Radiant. The
#                               pre-v1.1 research note that called this a no-op
#                               was wrong — both probes used it and got 5v5.
#                               See KNOWN_FAILURES.md.

PRE_DOTA_PIDS="$(pgrep -x dota2 2>/dev/null | sort -u | tr '\n' ' ' || true)"
echo "[run_match] pre-existing dota2 pids: ${PRE_DOTA_PIDS:-<none>}"

"$STEAM_BIN" -applaunch "$DOTA_APPID" \
  -dedicated -insecure -nowatchdog -console -condebug -dev \
  +sv_lan 1 +sv_cheats 1 +sv_hibernate_when_empty 0 \
  +dota_bot_practice_script bots \
  +dota_bot_practice_difficulty 4 \
  +dota_bot_practice_gamemode "$GAMEMODE" \
  +dota_bot_practice_team 0 \
  +dota_bot_practice_start 1 \
  +dota_quit_after_game 1 \
  +dota_surrender_on_disconnect 0 \
  +dota_bot_allow_human_control 0 \
  +dota_wait_for_players_to_load_timeout 30 \
  +host_timescale "$TIMESCALE" \
  +tv_enable 1 +tv_autorecord 1 \
  +map start gamemode "$GAMEMODE" \
  -fill_with_bots \
  -botworldstatesocket_threaded \
  -botworldstatetosocket_frames 5 \
  -botworldstatetosocket_radiant "$BOTSTATE_RADIANT_PORT" \
  -botworldstatetosocket_dire    "$BOTSTATE_DIRE_PORT" \
  > "$DOTA_LOG" 2>&1 &
STEAM_LAUNCHER_PID=$!
echo "[run_match] steam -applaunch issued (helper pid=$STEAM_LAUNCHER_PID)"

# --- wait for dota2 process to appear ---
DOTA_PID=""
for i in $(seq 1 60); do
  for p in $(pgrep -x dota2 2>/dev/null | sort -u); do
    case " $PRE_DOTA_PIDS " in
      *" $p "*) : ;;        # was already running, skip
      *) DOTA_PID="$p"; break ;;
    esac
  done
  [ -n "$DOTA_PID" ] && break
  sleep 1
done
if [ -z "$DOTA_PID" ]; then
  echo "[run_match] FATAL: dota2 process did not appear within 60s" >&2
  exit 2
fi
echo "[run_match] dota pid=$DOTA_PID -> $DOTA_LOG"

# --- pin dota window to AEGIS_WORKSPACE if a window exists ---
# Dedicated mode usually runs headless (no window). We try anyway but never
# fail the launch if there's nothing to pin.
if command -v i3-msg >/dev/null 2>&1 && command -v xdotool >/dev/null 2>&1; then
  for i in $(seq 1 10); do
    DOTA_WIN=$(xdotool search --class dota2 2>/dev/null | head -1)
    if [ -n "$DOTA_WIN" ]; then
      i3-msg "[id=$DOTA_WIN] move container to workspace number $AEGIS_WORKSPACE" >/dev/null 2>&1 || true
      echo "[run_match] dota window $DOTA_WIN pinned to ws $AEGIS_WORKSPACE"
      break
    fi
    sleep 1
  done
fi

# --- wait for the botworldstate sockets to be LISTENing ---
# We check with `ss` because it's lighter than netstat and present on every
# modern distro. We give dota up to 120s — dedicated boot is ~52s + script
# parse + state machine warmup.
wait_for_listen() {
  local port="$1"
  local deadline=$(( $(date +%s) + 120 ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if ss -ltn "sport = :$port" 2>/dev/null | grep -q ":$port"; then
      return 0
    fi
    if ! kill -0 "$DOTA_PID" 2>/dev/null; then
      echo "[run_match] FATAL: dota died before binding :$port" >&2
      return 2
    fi
    sleep 1
  done
  return 1
}

for port in "$BOTSTATE_RADIANT_PORT" "$BOTSTATE_DIRE_PORT"; do
  if ! wait_for_listen "$port"; then
    echo "[run_match] FATAL: dota never bound :$port within 120s" >&2
    exit 2
  fi
  echo "[run_match] botworldstate :$port listening"
done

# --- start ingester ---
PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python "$INGESTER_PY" \
  "$ROOT/harness/botworldstate_ingester.py" \
  --output "$BOTSTATE" \
  --radiant-port "$BOTSTATE_RADIANT_PORT" \
  --dire-port    "$BOTSTATE_DIRE_PORT" \
  > "$INGESTER_LOG" 2>&1 &
INGESTER_PID=$!
echo "[run_match] ingester pid=$INGESTER_PID -> $BOTSTATE"

# --- wait for first frame to land (proves end-to-end) ---
# 60s budget — most of dedicated boot happens before sockets bind, so frames
# should start arriving within a few seconds of ingester start.
FIRST_FRAME_DEADLINE=$(( $(date +%s) + 60 ))
while [ "$(date +%s)" -lt "$FIRST_FRAME_DEADLINE" ]; do
  if [ -s "$BOTSTATE" ]; then
    echo "[run_match] first frame landed in $BOTSTATE"
    break
  fi
  if ! kill -0 "$DOTA_PID" 2>/dev/null; then
    echo "[run_match] FATAL: dota died before first frame" >&2
    exit 2
  fi
  if ! kill -0 "$INGESTER_PID" 2>/dev/null; then
    echo "[run_match] FATAL: ingester died before first frame" >&2
    cat "$INGESTER_LOG" >&2
    exit 4
  fi
  sleep 1
done
if [ ! -s "$BOTSTATE" ]; then
  echo "[run_match] WARN: no frame written within 60s — continuing, may still arrive later" >&2
fi

# --- wait for dota or timeout ---
count_lines() {
  if [ -f "$1" ]; then
    wc -l < "$1" | tr -d ' '
  else
    echo 0
  fi
}

SECS=0
INTERVAL=5
while kill -0 "$DOTA_PID" 2>/dev/null; do
  sleep "$INTERVAL"
  SECS=$((SECS + INTERVAL))
  if [ "$SECS" -ge "$MATCH_TIMEOUT" ]; then
    echo "[run_match] TIMEOUT after ${SECS}s — killing dota"
    kill -TERM "$DOTA_PID" 2>/dev/null
    sleep 3
    kill -KILL "$DOTA_PID" 2>/dev/null
    # Give the ingester a beat to flush before we tear it down in cleanup.
    sleep 1
    FRAMES=$(count_lines "$BOTSTATE")
    echo "[run_match] frames captured: $FRAMES (botstate=$BOTSTATE)"
    "$ROOT/harness/relocate_replays.sh" || echo "[run_match] WARNING: relocate_replays.sh exited non-zero" >&2
    exit 2
  fi
done

FRAMES=$(count_lines "$BOTSTATE")
echo "[run_match] dota exited after ${SECS}s, frames captured: $FRAMES"
echo "[run_match] dota log:     $DOTA_LOG"
echo "[run_match] ingester log: $INGESTER_LOG"
echo "[run_match] botstate:     $BOTSTATE"

"$ROOT/harness/relocate_replays.sh" || echo "[run_match] WARNING: relocate_replays.sh exited non-zero" >&2
exit 0
