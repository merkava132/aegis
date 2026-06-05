# Dota 2 Cvars / Commands Reference (Aegis-curated)

Source of truth: `tools/gametracking/DumpSource2/convars.txt` and `commands.txt`
(auto-tracked by SteamDatabase/GameTracking-Dota2). Re-sync via
`harness/sync_gametracking.sh`.

Format: `<name> <default> (<FCVAR flags>)` then help. Anything labelled
`developmentonly` requires `-dev` on the dota2 command line OR `sv_cheats 1`
in some cases. `replicated` cvars sync server -> client.

---

## Starting a local bot match

### dota_bot_practice_script
signature: `dota_bot_practice_script 0 (developmentonly gamedll clientdll replicated defensive)`
help: "Bot script ID to use for local games."
notes: The convar **dump** declares this an integer index, bit-masked by
`dota_bot_script_index_mask` (default 15 -> indices 0..3 allowed). `0` selects
Valve's default builtin bot script. Custom Lua bots are loaded from
`game/dota/scripts/vscripts/bots/` automatically when this is non-zero AND
the lobby type allows it; the script ID selects WHICH dedicated-server bot pack.

> **VERIFIED-ON-INSTALL OVERRIDE (2026-05-30, see `memory/KNOWN_FAILURES.md`):**
> Despite the dump saying "integer," `+dota_bot_practice_script bots` on the
> launch line **does work on this install** — the console prints a harmless
> `Failed to parse input ConVar … from string 'bots'` and then immediately
> `Radiant bot scripting using script path .../vscripts/bots` and loads
> `bots/hero_selection.lua`. Our `run_match.sh` uses the string form `bots`
> deliberately. Empirical behavior wins; don't "fix" it back to a numeric index.

### dota_bot_practice_start
signature: `dota_bot_practice_start false (developmentonly gamedll clientdll replicated defensive)`
help: "Whether to start a local game when the map loads"
notes: Set BEFORE `map dota` (or whichever map). When true, server auto-starts
the practice game once the map finishes loading. Not a command - it's a bool
cvar.

### dota_bot_practice_gamemode
signature: `dota_bot_practice_gamemode 1 (developmentonly gamedll clientdll replicated defensive)`
help: "Default game mode for bot practice games, AP = 1"
notes: Same enum as `dota_force_gamemode` (AP=1, CM=2, RD=3, SD=4, INTRO=6,
HW=7, REVERSE_CM=8, XMAS=9). 1 (All Pick) is the safe default.

### dota_bot_practice_difficulty
signature: `dota_bot_practice_difficulty 3 (developmentonly gamedll clientdll replicated defensive)`
help: "Default difficulty for quick bot practice games"
notes: 0=passive, 1=easy, 2=medium, 3=hard, 4=unfair. Default 3.

### dota_bot_practice_team
signature: `dota_bot_practice_team 0 (gamedll clientdll archive replicated)`
help: "Default team for quick bot practice games"
notes: 0=radiant, 1=dire (verify - the cvar matches the human player's team).

### dota_bot_practice_select_hero
signature: `dota_bot_practice_select_hero "" (developmentonly gamedll clientdll replicated defensive)`
help: "Force selection of a hero for the human player in practice games."
notes: String, internal hero name (e.g. `npc_dota_hero_axe`). Empty -> random/pick screen.

### dota_bot_script_index_mask
signature: `dota_bot_script_index_mask 15 (clientdll archive per_user)`
help: "Valid dedicated server script indexes for bots."
notes: Bitmask. Default 15 (=0b1111) allows indices 0,1,2,3 for
`dota_bot_practice_script`. Don't touch unless you know what you're doing.

### dota_force_gamemode
signature: `dota_force_gamemode 1 (developmentonly gamedll clientdll replicated defensive)`
help: "Force the game mode to a specific one. AP=1, CM=2, RD=3, SD=4, INTRO=6, HW=7, REVERSE_CM=8, XMAS=9"
notes: Stronger than `dota_bot_practice_gamemode`; takes effect for any local lobby.

---

## Bot populate / lifecycle (commands, not cvars)

### dota_bot_populate
signature: `dota_bot_populate (gamedll client_can_execute)`
help: "Populates the remaining slots with bots"
notes: Run AFTER `map dota` finishes loading. Fills empty slots with bots at
the current `dota_bot_practice_difficulty`.

### dota_bot_populate_seeded
signature: `dota_bot_populate_seeded (gamedll client_can_execute)`
help: "Populates the remaining slots with hard bots given a random seed"
notes: Hardcoded to hard difficulty.

### dota_create_fake_clients
signature: `dota_create_fake_clients (gamedll cheat)`
help: "Populates the remaining slots with fake clients"
notes: Requires `sv_cheats 1`. Fake clients ~= bots but slightly different
plumbing - they show as "Player N" instead of bot names. Prefer
`dota_bot_populate` for AI behaviour.

### dota_bot_reload_scripts
signature: `dota_bot_reload_scripts (gamedll client_can_execute)`
help: "Reloads all the bot scripts"
notes: Hot-reload custom Lua bots without restarting the server.

### dota_bot_set_difficulty
signature: `dota_bot_set_difficulty (gamedll cheat)`
help: "Sets all bots to a particular difficulty (0=easy, 1=medium, 2=hard, 3=unfair)"

### jointeam
signature: `jointeam (gamedll client_can_execute)`
help: "Join a team"
notes: `jointeam good|bad|spec|<team_id>`. Use from a client to assign before
`dota_bot_populate`.

---

## Server config

### sv_cheats
`sv_cheats false (notify replicated release)` - required for many `cheat`-flagged commands.

### sv_lan
`sv_lan false (release)` - set 1 for no heartbeat / no auth (headless dev).

### hostname
`hostname "" (release)` - server hostname (cosmetic).

### dota_wait_for_players_to_load_timeout
`dota_wait_for_players_to_load_timeout 180 (developmentonly gamedll defensive)`
- Game auto-starts after N seconds even if a slot is still loading.

### dota_surrender_on_disconnect
`dota_surrender_on_disconnect true (developmentonly gamedll defensive)`
- Disable for tests where you want bots to play through DCs. **REQUIRED = 0 for
  our bot-only lobbies** — without it `UpdateAutomaticSurrender` ends the match
  ~60s into GAME_IN_PROGRESS because no human ever sends network comm. See
  `memory/KNOWN_FAILURES.md`.

---

## Performance / match-speed

### host_timescale
signature: `host_timescale 1 (replicated cheat)`
help: "Prescale the clock by this amount."
notes: Requires `sv_cheats 1`. **`replicated` = it scales the SERVER simulation
clock** (not just client render), so it genuinely speeds up a headless
`-dedicated` match — this overturns the old "didn't help / was capped" belief,
which came from listen-server/render artifacts (see `RESEARCH_TIMESCALE.md` +
`memory/KNOWN_FAILURES.md`). dotaservice treats it as a dedicated-only lever
(force-sets it to 1 when NOT dedicated). **Recommended: 3** (~3× wall-clock,
CPU-bound); A/B-test 4 on an idle box; do NOT jump to 10. Physics drift grows
>4 but is harmless for us because all our telemetry keys off `game_time`, not
wall-clock. Caveat: high timescale stresses the botworldstate TCP path that
already has the 64KB/250s framing bug — keep `-botworldstatetosocket_frames >= 5`
(already set) and coarsen it before raising timescale. `run_match.sh` default
is currently 2 (its `$2` arg / `TIMESCALE`).

### host_force_frametime_to_equal_tick_interval
`host_force_frametime_to_equal_tick_interval 0 (developmentonly defensive)`
- Optional; dotaservice measured "doesn't seem to help at all" headless. At most
  one A/B, not a default.

### fps_max
`fps_max 120` — note: **"does not apply to dedicated server."** Irrelevant to our
headless path; documented only to correct the common assumption that it's 0.

---

## Launch flags (NOT cvars)

`-fill_with_bots` is not in the convar dump (it's an engine-level launch arg
parsed before the cvar system, which is why it's absent from `convars.txt`).

> **VERIFIED-ON-INSTALL OVERRIDE (2026-05-30, see `memory/KNOWN_FAILURES.md`):**
> `-fill_with_bots` **is real and REQUIRED** for our headless `-dedicated`
> bot-vs-bot lobby. Without it the practice lobby starts with 0 players in the
> player slots, no hero ever spawns, and `UpdateAutomaticSurrender` forfeits
> Radiant after ~60s of "no player network comm." With it, dota fills both teams
> 5v5 and frames stream. The old "use `dota_bot_populate` instead" advice is a
> *runtime console* command and is NOT a substitute on the launch line. Our
> `run_match.sh` passes `-fill_with_bots` + `+dota_bot_practice_team 0`.

Other useful launch flags (engine-level, not in convars.txt): `-dev`,
`-console`, `-insecure`, `+map dota`, `+sv_cheats 1`, `+sv_lan 1`,
`+dota_bot_practice_start 1`, `+dota_bot_practice_script 0`.

---

## Legacy / matchmaking (informational - not used for local practice)

- `dota_local_bot_match_difficulty 1 (gamedll clientdll archive replicated)` - "Difficulty to play local bot matches against" (used by the matchmaker UI, NOT by `dota_bot_practice_*`).
- `dota_local_bot_match_script_index 0 (clientdll archive)` - UI selection that gets copied into `dota_bot_practice_script` when starting from the menu.
- `dota_bot_difficulty_mask 30 (clientdll archive per_user)` - matchmaker bot difficulty filter.
- `dota_force_bot_cycle 0` - set automatically by matchmaking to fill slots; don't set manually.

Note: `dota_local_custom_*` cvars do NOT exist in the dump - any code in
Aegis referencing them is wrong.

---

## BotWorldState proto

File: `tools/gametracking/Protobufs/dota_gcmessages_common_bot_script.proto`
Top-level message: `CMsgBotWorldState`
Nested types: `Vector`, `Player`, `Ability`, `DroppedItem`, `RuneInfo`,
`TeleportInfo`, `Modifier`, `LinearProjectile`, `TrackingProjectile`,
`AvoidanceZone`, `Courier`, `EventAbility`, `EventDamage`,
`EventCourierKilled`, `EventRoshanKilled`, `EventTree`, `Unit`.
Enums: `UnitType` (INVALID/HERO/CREEP_HERO/LANE_CREEP/JUNGLE_CREEP/ROSHAN/
TOWER/BARRACKS/SHRINE/FORT/BUILDING/COURIER/WARD), `CourierState`.
This is what gets POSTed to bot HTTP endpoints when `dota_bot_use_*` is set.
