# harness/

Runtime infrastructure for the Aegis loop. Nothing here is bot-script code; that lives in `../repo/`.

## Components

| File | Purpose |
|---|---|
| `botworldstate_ingester.py` | **v1.1 primary data plane.** Connects to dota's `-botworldstatetosocket_{radiant,dire}` TCP sockets, decodes length-prefixed `CMsgBotWorldState` protobuf frames, appends one JSON line per frame to `matches/botstate/<id>.jsonl`. One process per match. Requires `botstate_protos/` and the `.venv-botstate` venv. |
| `botstate_protos/` | Vendored `.proto` + compiled `_pb2.py` for `CMsgBotWorldState` and `valveextensions`. Source: SteamDatabase/GameTracking-Dota2, compiled with `protoc` 3.14. |
| `telemetry_sidecar.py` | **v0 legacy.** Localhost HTTP server that receives Lua `CreateHTTPRequest` POSTs. Empty under `-dedicated` (client SteamAPI is nil). Kept for future full-client debug mode. |
| `gsi_listener.py` | **v0 legacy.** Localhost HTTP server on :3000 that receives Valve's first-party GSI feed. Empty under `-dedicated` (client-only feed). Kept for full-client debug mode. |
| `gsi/aegis.cfg` | The Valve GSI registration cfg. Subscribes to all useful data blocks and points GSI at `http://127.0.0.1:3000/`. |
| `install_gsi_cfg.sh` | Idempotently symlinks `gsi/aegis.cfg` into `<dota>/game/dota/cfg/gamestate_integration/aegis.cfg`. Run once per machine (or after a Dota reinstall). |
| `run_match.sh` | v1.1: launches Dota in `-dedicated` mode, waits for botworldstate sockets to LISTEN, starts the ingester, runs match (or hits `MATCH_TIMEOUT`), tears everything down. Does NOT start the v0 sidecar/GSI listener. |
| `replay_parser.py` | Thin Python wrapper around `tools/dem-parser/` (Go + dotabuff/manta). Takes a `.dem` path and writes summary JSON (match_id_dem, duration, winner, per-hero K/D/A/GPM/XPM/net_worth/last_hits/level, tower-kill objectives) to stdout or `--out`. Requires `install_manta.sh` to have built the binary once. |
| `install_manta.sh` | One-shot installer: locates Go (Ubuntu apt or `/usr/local/go`), resolves `github.com/dotabuff/manta` via the vendored fork in `tools/manta-vendored/` (see go.mod `replace` directive), and builds `tools/dem-parser/dem-parser`. Idempotent. |

### Replay parser caveats

- **GPM/XPM are derived** as `totalEarnedGold / minutes` (manta exposes earned totals, not the in-game GPM/XPM displays). For aborted matches with `duration<=0` they fall back to 0.
- **Objective `side` = team that *lost* the building**, derived from the entity name (`goodguys`=radiant, `badguys`=dire). The `killer` field is the raw `AttackerTeam` from the combat log; its semantics have flipped between patches, so prefer `side` for game-logic decisions.
- **Build-detection on local replays** *(resolved 2026-05-30)*: upstream manta requires `gameDir` to match `/dota_v<NNNN>/`, which `tv_autorecord` on a developer install does not provide. We vendor manta in `tools/manta-vendored/` with a one-line patch in `class.go` that falls back to `DefaultGameBuild = 9999` instead of erroring. `tools/dem-parser/go.mod` wires this up via a `replace` directive. CDN-distributed replays still parse identically. The only residual gap is in-progress / truncated `.dem` files that never wrote the `CDemoFileInfo` trailer — `match_id_dem`, `winner`, and hero names stay empty until the match cleanly ends.
| `normalize_match.py` | Joins botstate JSONL (primary) + optional telemetry JSONL + optional GSI JSONL + optional replay JSON into `matches/<match-id>.json`, the single per-match digest the loop reads. Stdlib only. Defensive — botstate-only inputs still produce valid output. **Replay path wired in 2026-05-30:** `--replay <matches/replay/<id>.json>` overrides botstate where present (replay is the only late-game ground truth — botstate corrupts past ~250 s due to a Dota writer bug). If `--replay` is omitted, the normalizer auto-discovers an `auto-*.dem` in `--replays-dir` (default `replays/`) within ±5 min of the botstate jsonl mtime, runs `tools/dem-parser/dem-parser` on it, caches the JSON at `matches/replay/<botstate-stem>.json`, and merges. Pass `--no-auto-replay` to disable. See `../matches/SCHEMA.md` for the output contract. |
| `loop.py` | Claude Agent SDK driver. Cron-fired. Reads memory, ingests last N matches, builds prompt, calls Claude, verifies hypothesis, runs `tools/lua-test/run_tests.sh` (cheap busted pre-gate, ~6ms) then `run_match.sh` (full Dota match, ~5 min) as test gates, commits + pushes on green or reverts + appends `KNOWN_FAILURES.md` on red. Pre-gate failure short-circuits the expensive match. Defaults to `--dry-run`; pass `--execute` to act. Pass `--no-claude` to stub the model call. Imports go through `${AEGIS_ROOT}/.venv/`. |
| `loop_config.py` | Module-level defaults consumed by `loop.py` (N=10, model, timeouts, file-touch cap, bash whitelist, git env). |
| `PROMPTS.md` | Markdown prompt templates assembled by `loop.py`. Edit prose here, not Python. Substitutes `{{placeholders}}` at runtime. |

## Telemetry event schema (Lua → sidecar)

The sidecar is deliberately schema-free at the wire layer — it records whatever JSON the Lua side sends, wrapped with a timestamp and source. The schema is enforced on the **Lua side** in `repo/game/dota/scripts/vscripts/bots/aegis/telemetry.lua` and consumed by `loop.py`.

Expected event shape (Lua emits, loop consumes):

```json
{
  "match_id": "lobby-1717083600",
  "game_time": 312.4,
  "team": "radiant",
  "bot": "npc_dota_hero_crystal_maiden",
  "kind": "item_purchase",
  "decision": "item_arcane_boots",
  "candidates": ["item_arcane_boots", "item_tranquil_boots"],
  "context": {
    "gold": 940,
    "level": 6,
    "hp_frac": 0.78,
    "lane": "bot",
    "allies_alive": 4,
    "enemies_alive": 4
  }
}
```

`kind` values currently planned: `item_purchase`, `ability_use`, `mode_change`, `error`, `match_start`, `match_end`. Add new ones freely — the sidecar doesn't care.

## Why JSONL not SQLite

Iteration churn. Schema will change weekly while we figure out which fields matter. JSONL survives schema drift; SQLite punishes it. The loop driver normalizes JSONL → match summary at ingest time.

## GSI cfg install

Dota's GSI client only fires if a cfg file is present at boot in
`<dota>/game/dota/cfg/gamestate_integration/`. Run once:

```
harness/install_gsi_cfg.sh
```

It symlinks `harness/gsi/aegis.cfg` into that directory so cfg edits in
this repo take effect on next Dota launch without re-running the
installer. Override the Dota install root with `DOTA_HOME=...` if needed.

## Why fresh process per match

So sidecar has zero cross-match state. The launcher passes `--output matches/raw/<match-id>.jsonl`, runs Dota, then SIGTERMs the sidecar. No race conditions, no rotation bugs, no orphaned state across crashes.
