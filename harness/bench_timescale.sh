#!/usr/bin/env bash
# Single-instance host_timescale ceiling benchmark.
#
# Determinism-loss onset has a mechanical proxy: the timescale at which the box can
# no longer execute 30*TS sim-ticks/sec. When that happens the engine clamps
# (drops/stretches ticks) and ACHIEVED speedup falls below REQUESTED. So for each
# requested timescale we measure achieved = Δgame_time / Δwall_time during steady-state
# GAME_IN_PROGRESS, plus dota's CPU burn (total %CPU across threads, and the single
# busiest thread — the main sim tick is the likely bottleneck). The ceiling is the
# highest TS where achieved/requested stays >= KEEP_RATIO (default 0.95).
#
# Runs matches SEQUENTIALLY (one dota at a time) reusing run_match.sh's hard-won launch
# flags. Each probe: launch -> wait for in-game -> sample 2 game_time points WINDOW s
# apart -> sample CPU -> tear down -> wait for ports to free -> next TS.
#
# Usage: bench_timescale.sh "1 2 3 4 6 8"
set -uo pipefail
ROOT="${AEGIS_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." && pwd)}"
RESULTS="$ROOT/logs/bench_timescale.results"
WINDOW="${WINDOW:-30}"          # seconds between the two game_time samples (kept short:
                                # botstate ingester dies fast at high TS per the 64KB bug,
                                # and we sample EARLY — see EARLY-GAME caveat in results)
KEEP_RATIO="${KEEP_RATIO:-0.95}"
PROBE_TIMEOUT="${PROBE_TIMEOUT:-420}"  # max wall-secs to reach in-game before giving up
PY="$ROOT/.venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"
TSLIST="${1:-1 2 3 4 6 8}"

HZ="$(getconf CLK_TCK 2>/dev/null || echo 100)"

# instantaneous total %CPU for a pid over 1s (sum of all threads; >100 = multi-core),
# and the busiest single thread's %CPU.
sample_cpu() {  # $1=pid -> prints "total_pct busiest_pct"
  local pid="$1"
  [ -d "/proc/$pid" ] || { echo "0 0"; return; }
  local s0 s1 t0 t1
  s0=$(awk '{print $14+$15}' "/proc/$pid/stat" 2>/dev/null || echo 0)
  # busiest thread start
  declare -A tj0
  for t in /proc/$pid/task/*/stat; do
    [ -r "$t" ] || continue
    local tid; tid=$(basename "$(dirname "$t")")
    tj0[$tid]=$(awk '{print $14+$15}' "$t" 2>/dev/null || echo 0)
  done
  sleep 1
  s1=$(awk '{print $14+$15}' "/proc/$pid/stat" 2>/dev/null || echo 0)
  local total_pct; total_pct=$(awk -v a="$s0" -v b="$s1" -v hz="$HZ" 'BEGIN{printf "%.0f",(b-a)/hz*100}')
  local busiest=0
  for t in /proc/$pid/task/*/stat; do
    [ -r "$t" ] || continue
    local tid; tid=$(basename "$(dirname "$t")")
    local j1; j1=$(awk '{print $14+$15}' "$t" 2>/dev/null || echo 0)
    local j0=${tj0[$tid]:-0}
    local p; p=$(awk -v a="$j0" -v b="$j1" -v hz="$HZ" 'BEGIN{printf "%.0f",(b-a)/hz*100}')
    (( p > busiest )) && busiest=$p
  done
  echo "$total_pct $busiest"
}

last_game_time() {  # $1=botstate jsonl -> prints last parseable game_time or empty
  [ -s "$1" ] || { echo ""; return; }
  tail -5 "$1" 2>/dev/null | "$PY" -c '
import sys,json
gt=None
for line in sys.stdin:
    try:
        d=json.loads(line); b=d.get("body",d)
        g=b.get("game_time")
        if g is not None: gt=g
    except Exception: pass
print(gt if gt is not None else "")
'
}

echo "=== bench_timescale start $(date -u +%FT%TZ) host=$(hostname) nproc=$(nproc) WINDOW=${WINDOW}s ===" >| "$RESULTS"
echo "TS  achieved  ratio  cpu_total%  busiest_thread%  verdict" >> "$RESULTS"

for TS in $TSLIST; do
  echo "--- probe TS=$TS @ $(date -u +%FT%TZ) ---" >> "$RESULTS"
  # ensure clean slate
  pkill -x dota2 2>/dev/null || true
  sleep 3
  rm -f "$ROOT/logs/_bench_run_${TS}.out"
  MATCH_TIMEOUT=$(( PROBE_TIMEOUT + WINDOW + 120 )) "$ROOT/harness/run_match.sh" 1 "$TS" \
    >| "$ROOT/logs/_bench_run_${TS}.out" 2>&1 &
  RM_PID=$!
  # find this run's botstate jsonl
  BSPATH=""
  deadline=$(( $(date +%s) + 180 ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    BSPATH="$(grep -aoE 'botstate:[^ ]*\.jsonl|ingester pid=[0-9]+ -> [^ ]*\.jsonl' "$ROOT/logs/_bench_run_${TS}.out" 2>/dev/null | grep -oE '/[^ ]*\.jsonl' | head -1)"
    [ -n "$BSPATH" ] && break
    kill -0 "$RM_PID" 2>/dev/null || { echo "TS=$TS run_match died early" >> "$RESULTS"; break; }
    sleep 3
  done
  if [ -z "$BSPATH" ]; then
    echo "$TS  -  -  -  -  NO_BOTSTATE" >> "$RESULTS"
    kill "$RM_PID" 2>/dev/null || true; pkill -x dota2 2>/dev/null || true; sleep 4; continue
  fi
  # wait until in-game (game_time > 40)
  G=""; deadline=$(( $(date +%s) + PROBE_TIMEOUT ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    G="$(last_game_time "$BSPATH")"
    if [ -n "$G" ] && "$PY" -c "import sys; sys.exit(0 if float('$G')>40 else 1)" 2>/dev/null; then break; fi
    kill -0 "$RM_PID" 2>/dev/null || break
    sleep 4
  done
  if [ -z "$G" ] || ! "$PY" -c "import sys; sys.exit(0 if float('${G:-0}')>40 else 1)" 2>/dev/null; then
    echo "$TS  -  -  -  -  NEVER_REACHED_INGAME(last_gt=${G:-na})" >> "$RESULTS"
    kill "$RM_PID" 2>/dev/null || true; pkill -x dota2 2>/dev/null || true; sleep 4; continue
  fi
  # sample window
  # pick the BUSIEST dota2 pid (the real sim process is a grandchild of the steam
  # reaper; head -1 can grab a near-idle supervisor — KNOWN_FAILURES). Rank by utime+stime.
  DOTA_PID="$(for p in $(pgrep -x dota2); do j=$(awk '{print $14+$15}' /proc/$p/stat 2>/dev/null||echo 0); echo "$j $p"; done | sort -rn | head -1 | awk '{print $2}')"
  [ -z "$DOTA_PID" ] && DOTA_PID="$(pgrep -x dota2 | head -1)"
  T1=$(date +%s.%N); G1="$(last_game_time "$BSPATH")"
  read CPU_TOT CPU_BUSY < <(sample_cpu "$DOTA_PID")   # consumes ~1s
  sleep "$WINDOW"
  T2=$(date +%s.%N); G2="$(last_game_time "$BSPATH")"
  ACH=$("$PY" -c "print(f'{(($G2)-($G1))/(($T2)-($T1)):.3f}')" 2>/dev/null || echo "ERR")
  RATIO=$("$PY" -c "print(f'{(($G2)-($G1))/(($T2)-($T1))/$TS:.3f}')" 2>/dev/null || echo "ERR")
  VERD=$("$PY" -c "print('SUSTAINED' if (($G2)-($G1))/(($T2)-($T1))/$TS >= $KEEP_RATIO else 'CLAMPED')" 2>/dev/null || echo "ERR")
  echo "$TS  $ACH  $RATIO  $CPU_TOT  $CPU_BUSY  $VERD  (g1=$G1 g2=$G2 dt=$(printf '%.1f' "$(echo "$T2-$T1"|bc -l)"))" >> "$RESULTS"
  # teardown
  kill "$RM_PID" 2>/dev/null || true
  pkill -x dota2 2>/dev/null || true
  # wait for port release
  for i in $(seq 1 20); do ss -ltn 2>/dev/null | grep -qE ':1212[01]' || break; sleep 1; done
  sleep 3
done

echo "=== bench_timescale done $(date -u +%FT%TZ) ===" >> "$RESULTS"
echo "BENCH_COMPLETE"
