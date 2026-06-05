# Research: Bot-Lua-HTTP as a 64KB-bug-immune late-game telemetry channel

**Agent:** lua-telem (read-only research subagent)
**Date:** 2026-05-30
**Scope:** READ-ONLY analysis + design. No `.lua` modified, no match launched, no ports bound
(12120/12121/27015/8765/3000 all untouched). Bot `.lua` changes are gated through `loop.py` and are
explicitly NOT implemented here — design + de-risk only.

> **Note on web sources.** WebSearch/WebFetch were non-functional in this environment (empty results
> across many retries). Findings below are grounded in (a) direct reading of the local repo, harness,
> and bot Lua, and (b) `memory/KNOWN_FAILURES.md`, which is **authoritative for the core question**
> because it records results *already validated on this exact Dota install* (7.41a, Ubuntu 24.04,
> `-dedicated`). External citations to re-confirm later are under Sources; they would refine API
> detail, not change the verdict.

---

## VERDICT

**Bot-Lua → `CreateHTTPRequest` → HTTP listener is NOT VIABLE under the current `-dedicated` launch.**
This is not "needs-test" — it is **already settled and validated on this install**:
`CreateHTTPRequest` is unavailable / returns **`nil`** headless (no client SteamAPI), so the sidecar
receives **zero** events. The bot Lua already codifies this with two explicit `CreateHTTPRequest ==
nil` guards. The prompt's hope that "CreateHTTPRequest from bot Lua may be different" from the
(client-only) GSI path is **false**: it shares the same client-SteamAPI dependency and dies the same
way.

**BUT** the idea the prompt is reaching for — *a tiny, fixed-size record built in bot Lua that never
enters the botworldstate protobuf serializer, hence immune to the 64KB framing bug* — is **sound and
worth building**, just with a **different egress transport**. The state-reading half is fully
available under `-dedicated`; only the wire-out needs a path that survives headless.

**RECOMMENDED 64KB-immune, headless-surviving channel:** bot Lua reads game state on a gated tick and
**`print()`s a tagged JSON line**; the harness parses those lines out of the `-condebug` console log
(`logs/match-<id>.dota.log`) after the match. This is **NEEDS-TEST** — viable in principle, with one
flush-timing unknown (does a dedicated server flush `print` to the on-disk log incrementally, or only
at clean shutdown?), isolated in §OPEN QUESTION.

Bottom line: the prompt's specific HTTP variant = **dead**; a bot-Lua late-game/outcome channel =
**viable via `print`**, pending one cheap live test. Note also that the current bot telemetry is a
**load-time one-shot** with **no late-game tick at all** — building a late-game channel requires
adding a periodic emitter regardless of transport.

---

## 1. Re-diagnosis of the v0 sidecar death (what is actually true on this install)

The prompt asked: "was the v0 death the HTTP path, or a client-only GSI/listener thing?" Answer:
**purely the HTTP path** — and, separately, there is **no late-game emitter to begin with**. Facts:

### (a) `CreateHTTPRequest` → `nil`/unavailable under `-dedicated` — VERIFIED on this install (decisive)
`KNOWN_FAILURES.md` ("v1.1 substrate: `-dedicated` kills `CreateHTTPRequest` and GSI"):
> *"Under `-dedicated`, client SteamAPI never initialises. The Lua bot sandbox's only filesystem
> escape, `CreateHTTPRequest`, returns **nil**, so `telemetry_sidecar.py` receives **zero** events."*

Root cause: client `SteamAPI_Init` never runs headless (only the game-server `SteamGameServer_Init`
does); the script HTTP client depends on the *client* SteamAPI. The bot Lua is written around this —
`repo/bots/aegis/telemetry.lua` `send()` guards it twice:
```lua
if CreateHTTPRequest == nil then return end   -- L38, sandbox safety
...
local req = CreateHTTPRequest("POST", SIDECAR_URL)
if req == nil then return end                  -- L45
```
So the team has already observed and codified that HTTP is dead headless. This is the opposite of
immune, and it is the **decisive** fact for the prompt's question.

### (b) GSI listener (:3000) — DEAD headless, unrelated mechanism
No client/HUD → no GSI emit. Correctly WONTFIX. Same "no client" theme, different producer. Confirms
the headless-client pattern but adds nothing new to the bot-Lua transport question.

### (c) The aegis telemetry IS loaded by the engine — but it is a LOAD-TIME ONE-SHOT, not a tick
Correcting a tempting but wrong hypothesis: the aegis module **is** wired into the engine path.
`bots/aegis/` contains exactly two files (`init.lua`, `telemetry.lua`), and the OHA per-bot hook
`bots/bot_generic.lua` L8-9 explicitly loads it:
```lua
-- aegis: telemetry init (safe — pcall'd so a failure here can never crash bots)
pcall(require, GetScriptDirectory()..'/aegis/init')
```
So `init.lua` runs once per bot. But what it does (`init.lua` L37-41) is emit a **single `bot_init`
event** at load time — `Telemetry.emit({kind="bot_init", bot=hero_name, team=team})`. **There is no
`Think` wrapper, no periodic `maybe_emit`, no `EMIT_INTERVAL` anywhere in the aegis tree.** The
telemetry today is load-time only; it captures *nothing* about late game even in principle.

**Net:** v0's sidecar saw zero events because (a) `CreateHTTPRequest` is `nil` headless — every
`emit()` no-ops at the guard. And even if HTTP worked, the current code would emit only 10 `bot_init`
lines and nothing about kills/net-worth/winner. So a late-game channel needs **both** a new transport
(§3) **and** a new periodic emitter (§5) — neither exists yet.

---

## 2. Game state exposed to bot Lua at late game — fully sufficient for an outcome record

This half is **not in doubt and is why the idea is salvageable.** The bot-scripting API is
server-side game logic in the bot VM, runs under `-dedicated`, and is **not** routed through the
world-state protobuf serializer — so it is structurally immune to the 64KB bug. The current code
already uses `GetBot()`, `bot:GetUnitName()`, `bot:GetTeam()`, `DotaTime()` (init.lua L26-34,
telemetry.lua L41). The broader bot API additionally exposes the following standard Dota
bot-scripting calls (confirm exact getter names on a live tick — does not change the verdict). Usable
for an outcome record at any game time, including >250s:

**Match-level / timing**
- `GetGameState()` → `DOTA_GAMERULES_STATE_*` (`PRE_GAME`, `GAME_IN_PROGRESS`, `POST_GAME`).
  POST_GAME = authoritative match-end signal.
- `DotaTime()` / `GetGameTime()` (already used) for the game clock / duration; `GetGameMode()`.

**Per-hero (own team `heroes[]` array)**
- `GetTeamMember(i)`, `i = 1..5` → hero handle (or iterate `GetTeamPlayers(team)` / `GetBot()` per
  bot).
- On a hero handle: `:GetUnitName()`, `:GetTeam()` (2 GOOD / 3 BAD), `:GetLevel()`,
  `:GetHealth()`/`:GetMaxHealth()`/`:IsAlive()`, `:GetGold()` (+ items → net-worth estimate).
- KDA: `GetHeroKills` and the per-hero stats accessors (deaths/assists) — exact names to confirm on a
  live tick.

**Buildings / winner**
- Tower/barracks/ancient handles via the bot API's structure lookups; on a handle: `:GetHealth()`,
  `:IsAlive()`. **Ancient `:IsAlive()==false` at POST_GAME → winner** (the team whose ancient died
  lost). There is no single `GetWinner()`, so winner is reconstructed from ancient state — exactly
  what a small Lua record can stamp the instant POST_GAME is entered.

**This is enough to fill the gap.** The shipped record `matches/20260531T045628Z.json` has
**`winner = unknown`** and **`duration_seconds = 247.83`** (capped at the 64KB wall), with
`data_sources = {botstate:true, replay:true, gsi:false}`. "Which ancient died" + own-team final stats
settle `winner` and `duration_seconds`, plus per-hero level/net-worth/KDA, all readable at 600s
without touching the protobuf path.

---

## 3. The egress problem — why HTTP fails and what survives `-dedicated`

State-reading (§2) is immune by construction. The failure is purely **egress** — getting the record
out of the Lua VM headless:

| Egress mechanism | Status under `-dedicated` | Evidence |
|---|---|---|
| `CreateHTTPRequest` → localhost HTTP | **DEAD** — `nil`/unavailable | KNOWN_FAILURES; telemetry.lua L38, L45 |
| `io.open` / file write | **DEAD** — no `io` lib in bot sandbox | KNOWN_FAILURES ("no `io.open`", Valve #1634 / ModDota) |
| `print()` → `-condebug` console.log | **SURVIVES** (post-match) | KNOWN_FAILURES: print "flushes to console.log … useful post-mortem via `-condebug`" |

Note the bot Lua already uses `print` for error surfacing (telemetry.lua L51, L62: *"Surfaces in
console.log via print"*), so the team already treats print→console.log as the working diagnostic
channel under `-dedicated`. `run_match.sh` passes `-condebug` (and `-dedicated`,
`+dota_bot_practice_script`, `-botworldstatetosocket`), so the console is written to disk per match
(`logs/match-<id>.dota.log`).

### RECOMMENDED PATH
**Bot Lua reads §2 state on a gated tick and `print()`s a tagged, compact JSON line (prefix e.g.
`AEGIS_TELEM `); the harness greps those lines out of the per-match `-condebug` console log after the
match.**
- **64KB-immune** by construction (no protobuf; ~1-2 KB lines).
- **Survives `-dedicated`** (unlike HTTP and io.open), because `-condebug` flushes console to disk —
  and the code already relies on exactly this for error lines.
- **Captures late-game (>250s):** the tick keeps running after the botworldstate stream corrupts.
- **Caveat vs. the prompt's goal:** it is **post-match**, not a live stream (`print` does not flush
  live headless). For *outcome records* (winner/duration/final KDA) that is fine — those are
  end-of-match facts. For a *live* late-game feed you would need Workshop-Tools VConsole (already on
  the roadmap) or a steam-client-attached debug mode.

---

## 4. Rate / size / cadence

- **Think cadence:** the bot per-bot `Think` runs ~30 Hz; gate the emitter to once per N game-seconds
  (1-5s) and have **exactly one designated bot** emit the team-level record (one stream, not five
  duplicates). (The current code has no gate because it emits only once at load; a new tick must add
  one.)
- **Payload:** game state + 5 heroes + ancient status as compact JSON ≈ a few hundred bytes to
  ~1-2 KB/line — orders of magnitude under 64KB; no length prefix / protobuf / buffer interplay.
- **`print` cost:** negligible; one tagged line per tick so the parser can regex it out of the noisy
  console log.
- **(If HTTP is ever revived under a full client)** `CreateHTTPRequest` is for occasional calls;
  serialize `:Send()` (no overlap) at ≤1/s. Not relevant to the recommended headless path.

---

## 5. Current telemetry vs. what a reliable late-game channel needs

### Current v0 (verified by reading the actual files)
- `repo/bots/aegis/telemetry.lua` (70 lines): `SIDECAR_URL = "http://127.0.0.1:8765/event"` (L21);
  uses a real JSON lib `require(GetScriptDirectory()..'/ts_libs/utils/json')` (L17) — so
  `json.encode` IS available in this sandbox (revises the "no json lib" assumption); `send()`
  no-ops if `CreateHTTPRequest == nil` (L38) or `req == nil` (L45), else
  `SetHTTPRequestHeaderValue` + `SetHTTPRequestRawPostBody` + `Send(cb)` fire-and-forget (L46-53);
  public `M.emit(event)` always `pcall`'d (L56-64) so telemetry can never crash bots; `match_id`
  from `os.time()` + rand (L24-35).
- `repo/bots/aegis/init.lua` (43 lines): `require`s `aegis/telemetry` (L21), captures hero/team via
  `pcall(GetBot)` (L26-34), and emits **one** `bot_init` event (L37-41). **No `Think`, no periodic
  emit.** Loaded once per bot by `bots/bot_generic.lua` L8-9 (`pcall(require, …/aegis/init)`).
- There is **no** `bots/aegis/hero_selection.lua`; the dir holds only the two files above.

### What a reliable late-game channel needs (DESIGN ONLY — gated through loop.py, NOT implemented here)
1. **Add a periodic emitter on the engine tick.** The cleanest hook is the per-bot `Think` in the OHA
   tree, or a small `aegis/think.lua` that the existing `bots/bot_generic.lua` require already makes
   reachable. Gate to 1-5s and elect one bot to emit team-level state. (This touches the strategy bot
   tree → must go through the gated `loop.py` cycle per CLAUDE.md, not a subagent.)
2. **Swap transport HTTP → tagged `print`** (§3): replace the `CreateHTTPRequest` body of
   `telemetry.lua send()` with `print("AEGIS_TELEM "..json.encode(payload))` (keep the `nil`-guard as
   a fallback for a future full-client mode; keep the `pcall` wrapper).
3. **Emit a richer record** (json.encode is available):
   ```
   AEGIS_TELEM {"t":..,"gs":..,"team":2|3,
     "heroes":[{"n":"npc_dota_hero_lina","tm":2,"lvl":7,"alive":1,"g":1234,"k":3,"d":1,"a":5}, ...],
     "anc":{"r_alive":1,"d_alive":1}}
   ```
4. **Stamp outcome at the POST_GAME edge.** First tick where `GetGameState()==POST_GAME`, print:
   `AEGIS_TELEM {"final":1,"winner":"radiant|dire","duration_s":<DotaTime>}` (winner from ancient
   aliveness). This fills the `winner`/`duration_seconds` fields currently `null`.

### What the consumer side needs
- Add a `lua_telem` source to the normalizer. Today `matches/*.json` carries
  `data_sources = {botstate, replay, gsi}` — **no `lua_telem` key yet**; add one. A new harness step
  greps `AEGIS_TELEM ` lines from `logs/match-<id>.dota.log`, `json.loads` each, → a `lua_telem`
  record → `data_sources.lua_telem = true`, supplying winner/duration when botstate (capped ~247s)
  and replay (truncated, no `CDemoFileInfo`) cannot.
- `telemetry_sidecar.py` (localhost HTTP server, `do_POST`, binds 8765, ~113 lines) is **only
  relevant to a future full-client/HTTP mode**; under `-dedicated` it receives nothing and `loop.py`
  correctly does not start it. Either way, decoding is `json.loads` per line — no protobuf, no 64KB
  reframing.

---

## 6. How this defeats the 64KB bug

The 64KB bug lives entirely in Dota's botworldstate **protobuf serializer + TCP framing**: a 4-byte
length prefix on a `CMsgBotWorldState` whose serialized size exceeds the engine's ~64KB write buffer,
producing a mis-framed/truncated frame the consumer can't fully recover (KNOWN_FAILURES "ingester
crashes mid-stream" — the direct cause of `winner=unknown` + duration capped at 247.83s).

A bot-Lua record — egressed via `print` (recommended) — **never enters that code path.** It is a small
string built in the Lua VM; frame size is bounded by what we emit (~1-2 KB). So its reliability at
600s equals its reliability at 60s: immune by construction. The *only* thing that disqualifies the
prompt's HTTP variant is the orthogonal `-dedicated` SteamAPI gating (§1a), which the `print` variant
sidesteps.

---

## OPEN QUESTION — the one live test that confirms the recommended path

HTTP-headless is already settled (dead — §1a). The remaining unknown is the **`print` path's flush
behavior** for *machine-parsable* data lines (the team has seen error prints land, but never load-bear
on completeness/timing):

**Under `-dedicated -condebug`, does a `print()` from a per-bot `Think` land in the on-disk console
log (`logs/match-<id>.dota.log`) incrementally — including for ticks AFTER 250s game-time — or only
at clean shutdown?** KNOWN_FAILURES says print "flushes to console.log on client exit"; whether a
*dedicated server* flushes periodically (and whether lines survive the harness SIGTERM at
MATCH_TIMEOUT) is the de-risk.

**Minimal de-risking test — MUST be run by the match-owning agent / through loop.py. This research
agent must NOT launch dota or bind ports.**
1. Add a gated per-bot `Think` emitter (§5.1) and make it `print` a tagged line (§5.2-5.4). (Going
   through the loop.py gate, since it touches the bot tree.)
2. Run one short `-dedicated -condebug` match (the harness already passes both flags).
3. After exit, `grep AEGIS_TELEM logs/match-<id>.dota.log`:
   - **Lines present, including one with game-time >250s** → recommended path **VIABLE**; promote it
     to the late-game/outcome channel and wire the normalizer (`data_sources.lua_telem`).
   - **Lines present only <250s, or only after a clean Ancient-kill end** → print flushes lazily;
     usable for *outcome* records on cleanly-ended matches but not for SIGTERM-killed runs → pair
     with the "let matches reach Ancient-kill" fix already on the roadmap, or escalate to
     Workshop-Tools VConsole for live capture.
   - **No lines at all** → the emitter tick isn't firing (re-check the Think hook) — emitter wiring,
     not print, is the problem.

Cheap pre-check: the emitter can print `GetGameState()` + ancient `:IsAlive()` to confirm the
**state-reading** half independently of the egress half.

---

## Sources

**Local primary evidence (authoritative for this codebase + this Dota install; all read this session):**
- `memory/KNOWN_FAILURES.md` — *decisive*: (i) `-dedicated` → `CreateHTTPRequest` returns **nil**,
  sidecar gets **zero** events, GSI client-only, "botworldstate is the only data plane"; (ii) "Lua
  bot sandbox has no `io.open`" (Valve #1634 / ModDota); (iii) `print()` flushes to console.log on
  client exit, post-mortem-only via `-condebug`; (iv) the 64KB producer-bug write-up (ingester
  crashes ~240-270s, not consumer-fixable).
- `repo/bots/aegis/telemetry.lua` (70 lines) — `SIDECAR_URL` `/event` (L21); JSON lib via
  `ts_libs/utils/json` (L17); `send()` `CreateHTTPRequest == nil`/`req == nil` guards (L38, L45),
  `SetHTTPRequest…` + fire-and-forget `Send` (L46-53); `pcall`'d `M.emit` (L56-64); `print` used for
  error surfacing (L51, L62).
- `repo/bots/aegis/init.lua` (43 lines) — load-time shim: `require aegis/telemetry` (L21), identity
  via `pcall(GetBot)` (L26-34), emits a single `bot_init` event (L37-41). **No Think / no periodic
  emit.**
- `repo/bots/bot_generic.lua` (L8-9) — `pcall(require, …/aegis/init)`: the aegis module IS engine-
  loaded once per bot. `repo/bots/` holds the OHA root hooks (`hero_selection.lua`, `bot_generic.lua`,
  the mode_*/item_* files); `bots/aegis/` holds only init/telemetry.
- `harness/run_match.sh` — launches with `-dedicated`, `-condebug`, `+dota_bot_practice_script`,
  `-botworldstatetosocket`.
- `harness/telemetry_sidecar.py` — localhost HTTP server, `do_POST`, binds 8765; only relevant to a
  future full-client/HTTP mode.
- `harness/normalize_match.py` / `matches/20260531T045628Z.json` — `winner=unknown`,
  `duration_seconds=247.83`, `data_sources={botstate:true, replay:true, gsi:false}` (the gap + the
  integration point; **no `lua_telem` key — must be added**).
- `SESSION_SUMMARY.md`, `CLAUDE.md`, `AGENTS_BRIEFING.md` — channel status + loop/subagent contracts.

**External (intended; could NOT be fetched — web tools returned empty this session; flag to confirm
exact KDA getters + building/ancient lookup signatures — neither affects the verdict):**
- Valve Developer Wiki — *Dota Bot Scripting* (API list; `CreateHTTPRequest`).
- moddota.com — bot scripting API reference.
- Valve issue #1634 / ModDota — bot sandbox lacks `io.open` (already cited 2nd-hand in KNOWN_FAILURES).
- dotaservice (TimZaman) — prior art hitting the same botworldstate limits.
