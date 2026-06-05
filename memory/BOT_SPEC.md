# BOT_SPEC — current Aegis bot strategy

## START HERE (state as of 2026-05-31)

- **Substrate: CLOSED end-to-end.** A mirror self-play match runs to a natural
  Ancient kill, dota flushes the `.dem` trailer, and the pipeline parses it. The one
  fix that did it was harness-only: `dota_quit_after_game 0→1` in `run_match.sh`.
- **H1 (push hard-gated → stalemate) is FALSIFIED** — a mirror reached an Ancient kill
  with UNMODIFIED bots. Do NOT apply the `aba_push.lua` 8000→2500 patch. (Saga
  compressed below under "Active hypotheses".)
- **Clean matches so far (winner/duration/objectives AND per-hero stats now trustworthy):**
  `155734Z` dire win, 77 min, TS=2 · `170707Z` radiant win, 58 min, TS=3 ·
  `203603Z` ran this iteration at TS=2 (finalize it manually — run_match.sh does NOT
  auto-finalize). Self-play ≈ 1–1; need N≥10 for a real rate.
- **Per-hero data is now CORRECT** (was laning-frozen; FIXED 2026-05-31 by a slot-join in
  `normalize_match.py._merge_replay` — verified 0/10→10/10 endgame-plausible nw). The
  dem-parser was always fine; only the merge was wrong. Re-normalize any older match to
  backfill: `normalize_match.py --botstate <bs>.jsonl --replay <rp>.json --no-auto-replay
  --output matches/<id>.json`.
- **A/B TESTING IS FEASIBLE (proven 2026-06-04).** Patched-vs-baseline bots CAN fight in
  ONE match via in-Lua `bot:GetTeam()` dispatch ("two behaviors in one tree, branch on
  side"). No per-team engine cvar exists; both teams load the same `/bots` path. PoC:
  distinct per-team lineups landed exactly right in botstate (10/10). Insertion points:
  `bot_generic.lua:6` / `ability_item_usage_generic.lua:~12` / `item_purchase_generic.lua:20`
  (suffix `BotLib/<hero>` path by team, pcall-fallback to base). Lua `print()` is DEAD
  under -dedicated even on clean exit — measure via botstate/replay→match JSON, never
  console.log. Full recipe: KNOWN_FAILURES "A/B TESTING IS FEASIBLE".
- **NEXT TASKS in order:** (1) accumulate toward N≥10 clean self-play matches (have N=3:
  155734Z dire, 170707Z radiant, 203603Z dire — baseline is dire-favored 2:1 so far);
  (2) build the A/B harness: a team-branched generic loader + a metric script that pairs
  patched-side vs baseline-side outcomes within each match, alternating which side is
  patched to cancel side bias; (3) first real strategy patch — pick target hero/decision
  from the most asymmetric matches, A/B it.
- **#1 OPERATIONAL HAZARD:** this box's tool-transport intermittently garbles / blanks /
  delays/ reorders read-backs (it has caused fabricated "findings" twice — Project Vend
  trap). Verify any load-bearing read with a fresh clean read before acting; Edits/Writes
  are reliable; never run destructive cmds (pkill/rm) off a surprising read.

Current commit lineage: branched from `forest0xia/dota2bot-OpenHyperAI` at `cb814c6` ("Fix rune pickup, improve attack/laning overrides, misc fixes") on 2026-05-30.

## Current strategy

Vanilla OHA, no Aegis-specific behavioral changes yet.

## Architecture (inherited from OHA)

- Per-bot Lua entry script (`bot_<hero>.lua`) driving a state machine: farm / push / defend / roam / gank / retreat.
- Per-hero `ability_item_usage_<hero>.lua` for spell/item casting.
- Per-hero `item_purchase_<hero>.lua` for build progression.
- Shared utilities under `funclib/`, `botslib/`, `ts_libs/`.
- FretBots subsystem (`fretbots/`) provides difficulty scaling — currently untouched.
- Customize folder (`customize/`) holds user-tunable hero picks, bans, builds, names. Aegis does not modify this; it's for end users.

## Active hypotheses

### H1 — FALSIFIED (mirror self-play does NOT stalemate on a push gate)

H1 claimed push is hard-gated (`aba_push.lua:288` `networthAdvantage>8000`) so mirror
self-play never ends. FALSE: a mirror reached an Ancient kill with UNMODIFIED bots
(match `155734Z`). The real gate opens readily — `aAliveCoreCount>=eAliveCoreCount`
is usually true in a mirror — and the bot `Action_AttackUnit`s the Ancient at desire
up to 0.98 (`aba_push.lua:274-284`). The actual box-3 blocker was replay-flush
truncation, fixed by `dota_quit_after_game 1` in `run_match.sh` (see CHANGELOG).
**Do NOT apply the 8000→2500 `aba_push.lua` patch — it's a near-no-op.** Note
`aba_push.lua` is TS-COMPILED (`____exports`, `__TS__*`): source of truth is
`repo/ts_libs/`; never hand-edit the generated Lua. Modes ruled out as end-game
drivers (don't chase): `mode_assemble` (human-ping only), `mode_team_roam`
(GetDesire→0), `mode_attack` (buggy-hero override only). The `bots/aegis/` telemetry
shim is observe-only and never on the live path.

## Substrate state (v1.1 — botworldstate substrate)

The v0 telemetry+GSI substrate is **deprecated** under `-dedicated`: client
SteamAPI is not initialised so `CreateHTTPRequest` returns nil, and GSI is
a client-only feed. Both files are kept for a future full-client debug mode
but emit zero events in the default v1.1 path.

The v1.1 substrate is the dota `-botworldstatetosocket_{radiant,dire}` TCP
protobuf stream, parsed by `harness/botworldstate_ingester.py`.

- [x] Botworldstate ingester built and receiving framed `CMsgBotWorldState` — verified streaming thousands of frames/match; 64KB-framing mitigations shipped.
- [x] Headless `-dedicated` bot-vs-bot match boots and binds 12120/12121 — confirmed every run.
- [x] Headless bot-vs-bot match runs to completion — **CLOSED 2026-05-31** by match `20260531T155734Z`. UNMODIFIED bots, mirror self-play, gamemode default, timescale 2: ran ~73 min game-time and ended NATURALLY — console `Building: npc_dota_goodguys_fort destroyed at 4345.16` → `DOTA_GAMERULES_STATE_POST_GAME`; dota self-exited at 2305 s (under the 2400 s timeout, NOT a SIGTERM); HLTV `Completed SourceTV demo`; `dem-parser` exit 0 with ZERO truncation warnings and a populated `CDemoFileInfo` trailer. **`winner=dire`, `duration=4623.5`, 30 objective events**, per-slot KDA/nw/gpm/xpm all populated. The fix was a one-line harness change `+dota_quit_after_game 0 → 1` (let dota flush its own trailer instead of SIGTERM-ing it mid-stream) — NOT any bot-logic change. This **falsifies H1**: a mirror reached an Ancient kill with no push patch, so push desire was never the substrate blocker; the blocker was purely the replay-flush truncation. Winner is VERIFIED CORRECT (dire) — console + objective log + dem-parser field all agree; an earlier "winner inverted" worry was a garbled-transport misread, since retracted (see KNOWN_FAILURES).
- [x] Replay parser converts .dem → match JSON — manta vendored+patched; RESOLVED (parses local truncated AND clean CDN replays).
- [x] First match outcome lands in `matches/<id>.json` with `data_sources.botstate=true` — `matches/20260531T045628Z.json` exists (botstate=true, all 10 bots, duration 247.83). Caveat: winner/KDA empty until a match reaches a clean end (see box 3).

**ALL FIVE substrate boxes are now satisfied (box 3 closed 2026-05-31).** The
substrate is functional end-to-end: a self-play match runs to a natural Ancient kill,
the `.dem` trailer is flushed, and the pipeline parses it. The loop can now begin
real STRATEGY work — BUT three data-quality fixes should land first so the strategy
loop isn't learning from poisoned data:
1. **[RESOLVED 2026-05-31] Per-hero stats were laning-frozen on long matches** — the
   `normalize_match.py` replay merge joined by hero name, which is empty on local `.dem`s.
   FIXED with a slot-join (`hero.slot` ↔ `bot.player_id`); verified 0/10→10/10
   endgame-plausible nw on both clean matches. The dem-parser was always correct.
   See CHANGELOG 2026-05-31T20:53Z.
2. **Finalizer plumbing**: `harness/await_and_finalize.sh` called a nonexistent
   `normalize_match.py --match-id` flag, and `relocate_replays.sh` (maxdepth 1) misses
   the COMPLETED `.dem` that dota drops in `replays/discarded/replays/` on clean quit.
   So the auto-normalize step is currently NOT producing `matches/<id>.json` for
   clean-ended matches — fix the wiring (the manual parse worked; the automation didn't).
3. The current match data is **FretBots-standard-difficulty self-play, not vanilla**
   (FretBots arms in all-bot games — see KNOWN_FAILURES "REAL FretBots asymmetry"); flag
   this when treating any match as a baseline.

### v0 substrate (telemetry sidecar / GSI listener) — replaced by botstate in v1.1

- [x] ~~Telemetry sidecar built and receiving Lua POSTs~~ — built but yields
      zero events under `-dedicated`. Files left in place for full-client debug.
- [x] ~~GSI listener registered and receiving game state~~ — same: client-only
      feed, dead under `-dedicated`.

## Hero coverage we'll prioritize once we start patching

OHA supports 127 heroes. Don't try to improve all of them. Start with the heroes where:
1. Most match data exists in `matches/` (find them via telemetry).
2. Bot-vs-bot win rate is most asymmetric (one side dominates → script delta is large).
3. Failures are concentrated in one decision (e.g. "item buy" not "whole-game pathing") so the patch has a fighting chance of being small.

This list is empty until match data accumulates. Don't fill it from intuition.
