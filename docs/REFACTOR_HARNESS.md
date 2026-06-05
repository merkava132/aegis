# Harness Refactor / Simplification Plan

Read-only analysis of `harness/` by sub-agent `harness-refactor`, 2026-05-30.
**Goal: maintainability, not a rewrite.** The harness works; every item below is
conservative and respects `memory/KNOWN_FAILURES.md`. Documented fixes are flagged
**DO-NOT-UNDO**.

A LIVE match was running during this analysis. Nothing here was edited, moved, or
killed — this file is the only artifact produced. All changes are deferred to
**after the match ends**.

Scope read in full: 16 scripts (`*.py` + `*.sh`) plus `README.md`, `PROMPTS.md`,
`gsi/aegis.cfg`. Method: full read of each file + repo-wide reference grep
(`grep -rI`, excluding `matches/`, `replays/`, `botstate/`, `__pycache__`, `.git`,
`.venv*/`) to find invokers and orphans.

---

## 1. ROLE MAP

Edges verified by grep against actual call sites (file:line in parens).

### Live match path (the hot loop)
| Script | What it does | Invoked by | Depends on |
|---|---|---|---|
| `run_match.sh` | Entry point. `$1`=gamemode (default 1=All Pick), `$2`=host_timescale (default 2). Makes a `date -u` match id, prereq-checks, launches Dota via `steam -applaunch 570 -dedicated …` backgrounded, discovers the real dota2 PID via `pgrep -x dota2` diffed against pre-existing pids, waits (`ss`) for ports 12120/12121 to LISTEN, starts the ingester, waits for first frame, polls the dota PID until exit or `MATCH_TIMEOUT`, then `cleanup` trap + `relocate_replays.sh`. | `loop.py:341` (argless); humans (`run_match.sh [GAMEMODE] [TIMESCALE]`). | `steam`, `$DOTA_HOME/game/dota.sh` (via Steam), `.venv-botstate`, `botworldstate_ingester.py`, `botstate_protos/`, `relocate_replays.sh`, `ss`, `pgrep`. |
| `botworldstate_ingester.py` | One thread per team reads LE-u32-length-prefixed `CMsgBotWorldState` frames off 12120/12121, decodes (pure-py protobuf, `MergeFromString`), writes one JSON line per frame to `--output` JSONL. Hardened resync / partial-parse / 1 MB ring buffer per KNOWN_FAILURES 64 KB-framing entry. SIGTERM/SIGINT → stop both readers, flush, exit. | `run_match.sh:259` (with `PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python`). | `botstate_protos/` (vendored `_pb2`), pure-py protobuf backend. |

### Iteration driver (cron path)
| Script | What it does | Invoked by | Depends on |
|---|---|---|---|
| `loop.py` | Reads 3 memory files, ingests last N `matches/*.json` (skips `raw/`/`gsi/`/`replay/`), builds prompt from `PROMPTS.md` + a CLAUDE.md contract excerpt, optionally calls Claude (real path is a placeholder; falls back to stub), verifies a hypothesis file, runs lua-test pre-gate then `run_match.sh` gate, commits+pushes on green / reverts on red. Defaults `--dry-run`. | cron (intended; see note) / humans. | `loop_config.py`, `PROMPTS.md`, `CLAUDE.md`, `tools/lua-test/run_tests.sh`, `run_match.sh`, `git`, optional `anthropic` SDK. |
| `loop_config.py` | Module constants: paths, `N_MATCHES=10`, `MIN_MATCHES_FOR_STRATEGY=3`, `MAX_FILES_TOUCHED=3`, `TEST_MATCH_TIMEOUT=1800`, `LUA_TEST_*`, `DEFAULT_MODEL`, `BASH_ALLOWED_FIRST_TOKENS`, `GIT_ENV` (with `GIT_CONFIG_NOSYSTEM=1`), `GIT_BRANCH/REMOTE`. | `loop.py:54` (`import loop_config as C`). | stdlib. |
| `PROMPTS.md` | `{{placeholder}}` SYSTEM/USER/CONTRACT_EXCERPT templates. | `loop.py:181`. | — |

### Replay / data pipeline (operator-run)
| Script | What it does | Invoked by | Depends on |
|---|---|---|---|
| `replay_parser.py` | Thin shim over `tools/dem-parser/dem-parser`; `.dem` → summary JSON to stdout/`--out`. | humans (README usage). **No code invoker** — `backfill_replays.sh` calls the binary directly, on purpose (its own comment says so). | built `dem-parser`. |
| `backfill_replays.sh` | Parse every `replays/*.dem` into `matches/replay/<stem>.json` via the dem-parser **binary** (not the wrapper); idempotent skip, sentinel-on-fail, 30s timeout. | humans/operator. | `tools/dem-parser/dem-parser`, `python3` (field extraction). |
| `replay_stats.py` | Print a one-screen table of `matches/replay/*.json`. | humans (pairs with backfill). **No code invoker** (analysis helper — legit). | stdlib. |
| `normalize_match.py` | Join botstate JSONL (primary) + optional telemetry/GSI/replay into `matches/<id>.json`, the digest `loop.py` reads. Has working replay auto-discovery (`_discover_replay_dem` + `autodiscover_replay`). | humans / future loop wiring. **No code invoker today.** | stdlib; optional `tools/dem-parser/dem-parser` for auto-replay. |

### One-shot installers / maintenance (operator/cron-run, idempotent)
| Script | What it does | Invoked by | Depends on |
|---|---|---|---|
| `install_manta.sh` | Build `tools/dem-parser/dem-parser` (Go + manta, module-local GOPATH). | humans; named in `replay_parser.py:52` error string. | `go`. |
| `install_gsi_cfg.sh` | Symlink `gsi/aegis.cfg` into Dota's `cfg/gamestate_integration/`. | humans (README §"GSI cfg install"). | `DOTA_HOME`. |
| `install_cron.sh` | Idempotently register a nightly cron line for **`prune.sh`** (tag-guarded). | humans. | `crontab`, `prune.sh`. |
| `prune.sh` | Retention pruner with a hard `${AEGIS_ROOT}/` guard prefix; deletes by category+age; never deletes `matches/*.json`. | `install_cron.sh` (cron) / humans. | `find`, `stat`, `awk`. |
| `relocate_replays.sh` | `mv` Dota's `replays/*.dem` into `replays/`, size-checked, frees Steam disk. | `run_match.sh:315,326`; humans. | `DOTA_HOME`/`STEAM_REPLAY_DIR`. |
| `sync_gametracking.sh` | `curl` latest convars/commands/bot `.proto` from GameTracking-Dota2, diff bot-relevant lines into `logs/cvar-diff-<ts>.md`. | humans/cron. | `curl`, `diff`, `cmp`. |

### Legacy (kept on disk, **not in any live path**)
| Script | What it does | Invoked by | Status |
|---|---|---|---|
| `telemetry_sidecar.py` | localhost HTTP sink for Lua `CreateHTTPRequest` POSTs (default :8765). | **nothing** (only docs + the Lua `repo/bots/aegis/*.lua` reference it as the intended sink). | LEGACY — zero events under `-dedicated`. |
| `gsi_listener.py` | localhost HTTP sink for Valve GSI POSTs (default :3000). | **nothing** (only docs + `gsi/aegis.cfg` uri). | LEGACY — zero events under `-dedicated`. |
| `gsi/aegis.cfg` | GSI registration cfg pointing at :3000. | installed by `install_gsi_cfg.sh`. | LEGACY (paired with `gsi_listener.py`). |

### Orphans / dangling references (flagged)
- **No script is a true dead orphan.** Every `.py`/`.sh` is reachable by a human/cron entry point, the live match path, or the loop. `replay_parser.py`, `replay_stats.py`, `normalize_match.py` have no *automated* invoker but are legitimate operator tools.
- **`harness/run_test_match.sh` is referenced in `CLAUDE.md:20` but does not exist** (`ls` confirms). The real gate is `run_match.sh` (loop.py:341). Doc/contract drift — see §4.1. (Already noted in `docs/REFACTOR_DOCS.md` S10.)
- **`make_match_id.py` does NOT exist and is NOT referenced anywhere** (grep: "no references anywhere"). `run_match.sh:65` makes the id inline with `date -u`. So there is no dangling reference here — listed only to record that the earlier-suspected helper is absent and unneeded.
- **`normalize_match.py` is never invoked by the loop**, so the `matches/<id>.json` digests `loop.py:494` ingests are not produced by the automated pipeline — pipeline gap, see §4.2.

---

## 2. LEGACY / DEAD CODE

### `telemetry_sidecar.py` — confirmed truly unused under `-dedicated`
- Grep confirms **neither `run_match.sh` nor `loop.py` starts it** (the only `run_match.sh` mention is a history comment at line 36: *"v1.0 … ran telemetry_sidecar + gsi_listener"*).
- KNOWN_FAILURES "`-dedicated` kills `CreateHTTPRequest` and GSI" documents *why* it gets zero events and says both files are **kept for a future full-client debug mode**.
- Live references that still point at it: `repo/bots/aegis/init.lua:12` and `repo/bots/aegis/telemetry.lua:5` describe it as the intended sink (the Lua `CreateHTTPRequest` calls are `pcall`-wrapped no-ops under `-dedicated` — KNOWN_FAILURES says don't "fix" the Lua side). A stale crash log exists at `logs/match-20260531T021444Z.sidecar.log` (a v1.0-era run).
- **Recommend:** `git mv harness/telemetry_sidecar.py harness/legacy/`. **Do not delete** — KNOWN_FAILURES wants it as the reference impl. Update the two Lua doc-comments' path if/when the Lua telemetry layer is revisited (not now — out of scope, touching `repo/bots/` is gated).

### `gsi_listener.py` (+ `gsi/aegis.cfg`) — confirmed truly unused under `-dedicated`
- Grep confirms not started anywhere. GSI is client-only → zero events under `-dedicated` (same KNOWN_FAILURES entry). `gsi_listener.py` default :3000 matches `gsi/aegis.cfg`'s `"uri" "http://127.0.0.1:3000/"`.
- **Recommend:** move `gsi_listener.py` → `harness/legacy/`. Keep `gsi/aegis.cfg` + `install_gsi_cfg.sh` in place (the documented "run once per machine" install for the future debug mode); add a `# legacy/full-client-only` header comment to the installer.

> Add a one-paragraph `harness/legacy/README.md` pointing at the KNOWN_FAILURES `-dedicated` entry so the next agent knows these are parked, not deleted.

### Genuinely dead / inert code (no behavior, safe to drop)
- **`botworldstate_ingester.py:87-119` `_recv_exact`** — defined and never called. The run loop uses `FramedStream.read_exact` instead. Pure dead function (~33 lines). Safe to delete. (Note: `RingBuffer` and `FramedStream` ARE used — only `_recv_exact` is orphaned.)
- **`run_match.sh:194` `STEAM_LAUNCHER_PID`** — captured (`$!` of the backgrounded `steam -applaunch`) and only used in one echo (line 195); never killed. The real teardown targets `$DOTA_PID` (discovered via `pgrep`), which is correct. The var is informational-only — keep it (it makes the launch log readable) but know it's not load-bearing.
- **`loop.py:475`** `execute = args.execute and not args.dry_run if (args.execute and args.dry_run) else args.execute` — convoluted no-op: argparse's mutually-exclusive group already forbids both, and `--dry-run` defaults True, so this collapses to `execute = args.execute`. Harmless but confusing; simplify to `execute = args.execute`.
- **`loop.py` real-Claude path (`invoke_claude`, lines 250-274)** is an acknowledged placeholder ("wiring … is the next iteration's job"). Not dead (it runs if `--execute` without `--no-claude`), but it's a stub that issues a single non-tool message — flag as INCOMPLETE, not dead. Don't "clean it up" into something that looks finished.
- **No duplicate `last_frame` / no `decode_frame` stub** exist in the real ingester (those were in an earlier mistaken draft of this doc — corrected).

> **DO-NOT-UNDO inside the ingester:** SO_RCVBUF bump, 1 MB `RingBuffer` forensic dumps, `FramedStream` putback, `MergeFromString` partial parse, `_find_frame_boundary` / `_try_resync` boundary scanner, 50-consecutive-fail tolerance, idle-timeout, SIGTERM-drains-then-exits, the `_recv_exact` *partial-read invariant comment* (the logic of which now lives in `read_exact`). All are the shipped mitigations for the 64 KB framing bug.

---

## 3. DUPLICATION

1. **`DOTA_HOME`/Steam-path literals are copy-pasted across scripts.**
   - `run_match.sh:47` defaults `DOTA_HOME` to the space-free symlink `${AEGIS_ROOT}/dota-link`.
   - `install_gsi_cfg.sh:27` defaults `DOTA_HOME` to the **real** spaced path `${HOME}/.local/share/Steam/steamapps/common/dota 2 beta`.
   - `relocate_replays.sh:20` hardcodes the same spaced path inside `STEAM_REPLAY_DIR`.
   These three disagree (symlink vs. real path) and will drift if the install moves. **Factor into a sourced `harness/env.sh`** with `: "${DOTA_HOME:=…}"` (+ derived `STEAM_REPLAY_DIR`), `source`d by the `.sh` scripts. Keep the env-override semantics identical. Decide one canonical value (the `dota-link` symlink is the safer choice — it's why it exists, per the run_match comment about the spaced path tripping Valve's `dota.sh`).

2. **`ROOT="${AEGIS_ROOT}"` / `GUARD_PREFIX` boilerplate** is repeated in nearly every `.sh` (run_match, prune, relocate, install_cron, install_gsi_cfg, install_manta, sync_gametracking) and as `ROOT = Path("${AEGIS_ROOT}")` in `loop_config.py` and `normalize_match.py`/`replay_parser.py`/`replay_stats.py` (`DEFAULT_*` constants). Same `env.sh` (shell side) could export `AEGIS_ROOT`. Python side already centralizes paths in `loop_config.py` — the two replay scripts could import from it instead of re-hardcoding `${AEGIS_ROOT}/...` (low priority; they're standalone tools).

3. **Port numbers split across files** — `run_match.sh:59-60` (`12120/12121`) and `botworldstate_ingester.py:682-683` (argparse defaults). `run_match.sh` always passes `--radiant-port/--dire-port` explicitly, so they can't drift *at runtime*; the duplication is only a doc hazard. Lowest priority; if `env.sh` is created, put the canonical ports there.

4. **`GIT_CONFIG_NOSYSTEM` handling is already centralized — do NOT touch.**
   `loop_config.py:90` `GIT_ENV = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}`, applied via `loop.py:73-82` `_git()` on every git call. No `.sh` script runs git. This is the correct single source; the AGENTS_BRIEFING rule is satisfied. Noted so nobody "fixes" a non-problem.

5. **No `loop_config` ↔ `run_match.sh` launch-knob mirror exists** (the earlier draft of this doc claimed one — it was wrong). `loop_config.py` has only `TEST_MATCH_TIMEOUT=1800` (the Python-side subprocess timeout that *wraps* `run_match.sh`), not copies of `MATCH_TIMEOUT`/`host_timescale`/difficulty. So there's no drift-prone mirror to fix. The genuine gap is that `loop.py` calls `run_match.sh` **argless** (no gamemode/timescale) and doesn't set `MATCH_TIMEOUT` env — so a loop-run match always uses the script defaults (gamemode 1, timescale 2, MATCH_TIMEOUT 2400), while `loop_config.TEST_MATCH_TIMEOUT=1800` could fire *first* and SIGKILL the subprocess before its own 2400s cleanup. See §4.3.

6. **Per-script tagged-stderr logging** (`echo "[name] …" >&2`) is reinvented in every script. Minor; a `log()` helper in `env.sh` would unify the shell side. Optional, low payoff.

---

## 4. FRAGILITY / FOOTGUNS

Ordered by impact. (Several footguns I initially suspected are actually handled
well and are listed under DO-NOT-UNDO — the harness is more careful than it looks.)

1. **`CLAUDE.md` documents a gate script `run_test_match.sh` that doesn't exist (MED, contract drift).**
   CLAUDE.md:20 tells every iteration to "Run `harness/run_test_match.sh`", but the only launcher is `run_match.sh` (loop.py:341 calls that). A human following CLAUDE.md by hand hits a missing file. **Fix:** rename to `run_match.sh` in CLAUDE.md (doc-only, zero behavior). Already flagged in `docs/REFACTOR_DOCS.md` S10.

2. **`loop.py` never runs `normalize_match.py` — the digest the loop reads isn't produced by the loop (MED, pipeline gap).**
   `loop.py:494` ingests `matches/*.json`, but nothing in the loop (or `run_match.sh`) calls `normalize_match.py` to *create* those from the ingester's `matches/botstate/<id>.jsonl`. So after a green match, no `matches/<id>.json` appears automatically; the next iteration may see "insufficient match data" forever. **Fix (behavior change, test):** have `run_match.sh` (post-match) or `loop.py` (post-`run_match`) call `normalize_match.py --botstate matches/botstate/<id>.jsonl` (auto-replay discovery already works) to emit `matches/<id>.json`.

3. **`MATCH_TIMEOUT` vs. `loop_config.TEST_MATCH_TIMEOUT` mismatch + argless loop launch (MED).**
   `run_match.sh` default `MATCH_TIMEOUT=2400`s; `loop.py` runs it via `subprocess.run(..., timeout=C.TEST_MATCH_TIMEOUT)` = **1800**s and does NOT pass `MATCH_TIMEOUT` env. So in a loop run the Python wrapper can SIGKILL `run_match.sh` at 1800s — *before* the script's own graceful 2400s timeout + `cleanup` trap + `relocate_replays.sh` run. That risks a truncated `.dem` and a dota2 left running (Python's `subprocess` timeout kills only the direct child shell, not the `pgrep`-discovered dota grandchild). **Fix (behavior change, test):** make `loop.py` export `MATCH_TIMEOUT` to a value safely *below* `TEST_MATCH_TIMEOUT` (e.g. set `MATCH_TIMEOUT=1500`, keep `TEST_MATCH_TIMEOUT=1800` as slack), so the script's own graceful path always wins. This is the highest-value correctness fix in the loop path.

4. **Inconsistent `set -e` across shell scripts (LOW-MED).**
   `install_manta.sh` and `sync_gametracking.sh` use `set -euo pipefail`; the other six (`run_match.sh`, `prune.sh`, `relocate_replays.sh`, `install_cron.sh`, `install_gsi_cfg.sh`, `backfill_replays.sh`) use `set -uo pipefail` (no `-e`). For `run_match.sh` the **absence of `-e` is deliberate and correct** — it has explicit exit handling + a `cleanup` trap, and `-e` would abort mid-launch on any `kill ... || true`-style line and skip cleanup. Do NOT add `-e` to `run_match.sh`. The two genuinely worth reviewing are the simple installers where a silent mid-script failure could leave a half-done state (`install_cron.sh`, `install_gsi_cfg.sh`) — but they already check critical steps explicitly, so this is low priority. Flag, don't bulk-add.

5. **`run_match.sh` PID discovery has a small race window (LOW, accepted/correct).**
   Lines 170/198-208: it snapshots `PRE_DOTA_PIDS` (pre-existing dota2), launches, then for 60s polls `pgrep -x dota2` for a pid NOT in the snapshot. If two `run_match.sh` ran concurrently (not the current single-match model), the "new" pid could be attributed to the wrong launcher. KNOWN_FAILURES "never kill a running match" + the parallel-match research (`docs/RESEARCH_BWRAP_PARALLEL.md`) already flag this as the blocker for parallelism. Under single-match operation it's fine. The `cleanup` trap deliberately does **NOT** `pkill -x dota2` (line 106-109 comment) precisely to avoid killing unrelated dota — good. **Do not "simplify" cleanup into a broad pkill.**

6. **`cleanup` trap kills `$DOTA_PID` with SIGTERM→1s→SIGKILL; the ingester only gets 1s to drain (LOW).**
   Lines 99-110: cleanup TERMs both dota and ingester, sleeps 1s, then KILLs both. On the normal timeout path (lines 306-312) dota is TERM/KILLed first and the ingester gets a separate `sleep 1` to flush *before* cleanup runs — good. But on an unexpected EXIT (e.g. dota dies early → script falls through), the ingester may get only 1s between TERM and KILL. The ingester's own `join(timeout=5)` + final flush usually completes faster than that, and JSONL is opened unbuffered (`buffering=0`), so risk is low. **Optional hardening (test):** in cleanup, TERM the ingester, wait up to ~5s for it to exit on its own, *then* KILL — mirrors the ingester's 5s join. Low priority.

7. **Unquoted-var scan: clean.** All scripts `set -u`; `run_match.sh` quotes its expansions including the spaced `DOTA_HOME`; `prune.sh`/`relocate_replays.sh` use NUL-delimited `find -print0` + `read -d ''` correctly and guard every path against `GUARD_PREFIX`. `backfill_replays.sh` uses a `failed_names=()` array and `nullglob`. Good hygiene — nothing to change.

8. **`prune.sh` and `relocate_replays.sh` are solid** — both hard-guard against operating outside `${AEGIS_ROOT}/`, both idempotent, both NUL-safe. No footguns. (Called out so the checklist doesn't waste effort here.)

---

## 5. PRIORITIZED CHECKLIST (apply AFTER the live match ends)

### A. Pure cleanup — NO behavior change (verify with `bash -n` / `py_compile`, no match)

| # | File:where | Change | Risk | Why |
|---|---|---|---|---|
| A1 | `harness/telemetry_sidecar.py`, `harness/gsi_listener.py` → `harness/legacy/` | `git mv` both; add a one-paragraph `legacy/README.md` linking the KNOWN_FAILURES `-dedicated` entry. | low | Confirmed-unused; removes legacy from active surface; reversible; KNOWN_FAILURES says keep, don't delete. |
| A2 | `botworldstate_ingester.py:87-119` | Delete unused `_recv_exact` (keep the partial-read invariant comment migrated into `read_exact` if not already clear). | low | Dead function (§2); never called. |
| A3 | `loop.py:475` | Replace the convoluted ternary with `execute = args.execute`. | low | No-op simplification (§2); argparse already enforces mutual exclusion. |
| A4 | `CLAUDE.md:20` (+ "Don't do these things" if it repeats) | `run_test_match.sh` → `run_match.sh`. | low | References a nonexistent script (§4.1). Matches REFACTOR_DOCS S10. |
| A5 | `harness/README.md` | After A1, mark sidecar/listener as moved to `legacy/`; note `replay_parser.py`/`replay_stats.py`/`normalize_match.py` are operator-run (no auto-invoker); note `backfill_replays.sh` calls the dem-parser binary directly by design. | low | Doc accuracy. |
| A6 | `install_gsi_cfg.sh` (header) | Add a `# legacy / full-client debug mode only` comment. | low | Signals it pairs with the now-legacy GSI listener. |

### B. Single-source config (no behavior change if values preserved; `bash -n` + dry run, no match)

| # | File:where | Change | Risk | Why |
|---|---|---|---|---|
| B1 | new `harness/env.sh` + `run_match.sh:47`, `install_gsi_cfg.sh:27`, `relocate_replays.sh:20` | Move `DOTA_HOME` (+ derived `STEAM_REPLAY_DIR`) into a sourced `env.sh` (`: "${DOTA_HOME:=${AEGIS_ROOT}/dota-link}"`). Reconcile the symlink-vs-spaced-path disagreement (§3.1) to one canonical value. | low→med | The three current values disagree; this both de-dups AND fixes a latent inconsistency. Test each consumer's `--help`/dry path; no match. |
| B2 | `env.sh` + `.sh` scripts | Optionally export `AEGIS_ROOT` and a `log()` helper; have the standalone replay `.py` tools import paths from `loop_config` instead of re-hardcoding. | low | De-dups `ROOT` boilerplate (§3.2, §3.6). Purely mechanical; do after B1. |

### C. Behavior change — REQUIRES a test match (do last, one per match, in order)

| # | File:where | Change | Risk | Why |
|---|---|---|---|---|
| C1 | `loop.py` (run_match invocation, ~341) | Export `MATCH_TIMEOUT` (e.g. 1500) to the `run_match.sh` subprocess so the script's own graceful 2400s/cleanup path always fires before the Python `TEST_MATCH_TIMEOUT=1800` SIGKILL. | med | §4.3 — today the wrapper can hard-kill the launcher mid-match, orphaning the `pgrep`-discovered dota grandchild and truncating the `.dem`. Validate a loop-run match tears down cleanly. |
| C2 | `run_match.sh` (post-match, after frame count) **or** `loop.py` post-`run_match` | Invoke `normalize_match.py --botstate matches/botstate/<id>.jsonl` to emit `matches/<id>.json`. | med | §4.2 — closes the gap between ingester output and the digest `loop.py:494` ingests. Validate `matches/<id>.json` is well-formed after a real match. |
| C3 | `run_match.sh` `cleanup()` (99-110) | Optionally: TERM the ingester, wait up to ~5s for natural exit, then KILL (mirror the ingester's 5s join). | low/med | §4.6 — gives the ingester a full drain window on unexpected EXIT. Test that normal + timeout paths still flush JSONL and exit. |

### DO-NOT-UNDO (documented / deliberate — leave exactly as-is)
- Ingester: SO_RCVBUF bump, `RingBuffer` forensic dumps, `FramedStream` putback, `MergeFromString` partial parse, `_find_frame_boundary`/`_try_resync`, 50-fail tolerance, idle-timeout, SIGTERM-drains-then-exits (all 64 KB-framing / truncation fixes).
- `run_match.sh`: `set -uo pipefail` **without `-e`** (it has explicit handling + a cleanup trap); poll-for-port readiness (`ss`) before ingest; `pgrep`-diff PID discovery; cleanup that targets `$DOTA_PID` and **deliberately avoids `pkill -x dota2`**; backgrounded `steam -applaunch` (apparmor userns workaround); the full launch-cvar set with its inline rationale.
- `PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python` exported before the ingester (pure-py protobuf requirement).
- Launch cvars: `+dota_bot_practice_team 0 -fill_with_bots`, `+dota_surrender_on_disconnect 0`, `+host_timescale 2` (don't raise >4), `+dota_wait_for_players_to_load_timeout 30`. Do NOT paste the unverified `SESSION_SUMMARY.md` phase-truncation cvars.
- `loop_config.GIT_ENV` `GIT_CONFIG_NOSYSTEM=1` (apparmor `/etc/gitconfig` workaround) applied via `loop.py:_git`.
- `prune.sh` / `relocate_replays.sh` `GUARD_PREFIX` guards and NUL-safe iteration.
- The Lua `CreateHTTPRequest` no-op pcalls in `repo/bots/aegis/*.lua` (don't "fix" the Lua side).

---

## Sequencing
Ship **A1-A6 + B1-B2** as one no-behavior-change PR (verify with `bash -n harness/*.sh`,
`python3 -m py_compile harness/*.py`, and `run_match.sh`-style `set -n`/`--help`
smoke — **no match needed**). Then **C1 → C2 → C3**, one per test match, in order.
Never batch the C items into one match — if cleanup or JSONL drain regresses you
won't know which change caused it (the exact truncation failure KNOWN_FAILURES guards).
