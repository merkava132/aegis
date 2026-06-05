# Research: Do OHA Bots Push & Destroy the Enemy Ancient in Self-Play?

Author: research subagent `oha-endgame`
Date: 2026-05-30
Scope: READ-ONLY source analysis of `repo/bots/` (the vendored OpenHyperAI bot
pack at OHA `cb814c6`, patch 7.41) + DOTA cvar review + web evidence on the OHA
lineage. No Lua was modified; no match was launched.

> Accuracy note: an earlier draft of this file (since overwritten) cited
> fabricated constant names (e.g. `team_desires.lua`, `SITE_REQUIRE_ADVANTAGE`,
> a 0.90 push cap). Those files/constants DO NOT EXIST. Everything below is
> grounded in the actual source with real line numbers in `FunLib/aba_push.lua`.

---

## TL;DR

**Yes — but only when one side pulls ahead; in even self-play it is unreliable
and can drag out.** OHA bots DO contain working end-game logic: `FunLib/aba_push.lua`
explicitly targets and attacks the enemy Ancient (`bot:Action_AttackUnit(hEnemyAncient,…)`
at lines 276 and 798), and picks high-ground objectives (rax > T3) in
`FindBestHGTarget`. There is **no hard bug making the Ancient unreachable** and
no artificial desire cap below the commit threshold. The shipped script CAN and
DOES finish games.

The catch is that the per-lane **push desire is gated by team strength**: the big
desire bonuses only fire on the `allowNumbers` branch
(`aba_push.lua:288`), which requires the pushing team to **out-number or out-gold
the enemy** (`networthAdvantage > 8000`, or `levelAdvantage > 2`, or more cores
alive). In **symmetric bot-vs-bot self-play** (both sides run the identical
script) neither team reliably opens that lead, so push desire collapses to
`BotModeDesire.ExtraLow (0.02)` / `VeryLow` and **farm wins by default**.

So: a self-play match *can* end on its own once random variance lets one side
snowball past ~8k net-worth, but it is **not guaranteed**, and a dead-even game
can run very long. **Our running match has a real (not certain) chance of
stalemating until the harness timeout.** This matches the well-known
upstream-lineage complaint that bots "don't push even after killing all heroes."

Cheapest guaranteed fix: **manufacture a net-worth/level asymmetry** so one side
clears the `allowNumbers` gate. The in-tree lever built for exactly this is
**FretBots** (grants escalating bonuses; can be aimed to make one team dominant).
For balanced data, a minimal LATER edit (via the gated loop) lowers the
`> 8000` / `> 15000` net-worth thresholds in `aba_push.lua`.

---

## 1. File : function map of the push / end-game logic

Standard Valve mode/desire FSM: each tick every `mode_*` script returns a
`GetDesire()` in `[0,1]`; the engine runs the highest-desire mode. Push & farm
are the modes that matter for the end game.

| Concern | File : function | Behavior |
|---|---|---|
| Entry hook | `bot_generic.lua` → `pcall(require,'aegis/init')` | Loads upstream OHA per-hero build (`BotLib/hero_*`), then pcall-attaches Aegis telemetry. Bot logic is **vanilla OHA**. |
| Telemetry (no behavior) | `aegis/init.lua`, `aegis/telemetry.lua:M.emit` | **OBSERVE-ONLY.** `send()` early-returns when `CreateHTTPRequest == nil` (true under `-dedicated`), all `pcall`-wrapped. No `Action_*`, no desire mutation. Confirmed it cannot influence the match. |
| Push mode (per lane) | `mode_push_tower_{top,mid,bot}_generic.lua` | 12-line wrappers: `GetDesire()` → `Push.GetPushDesire(bot, LANE_*)`; `Think()` → `Push.PushThink(bot, LANE_*)`. |
| **Push desire (core)** | `aba_push.lua:GetPushDesire` → `GetPushDesireHelper(bot,lane)` (lines 127–333) | Computes the lane push desire. Starts from `nMaxDesire = 0.82` cap and applies many disadvantage clamps; only returns a high value via the strength-gated branch (below). |
| **Direct Ancient commit** | `aba_push.lua:274–284` (in helper) and `797–801` (in `PushThink`) | If `hEnemyAncient` is close (`< nSearchRange*0.5` ≈ 1000), attackable, no backdoor, bot HP>0.5 → `bot:Action_AttackUnit(hEnemyAncient,true)` and desire ramps to **0.98**. `PushThink` (797) fires the attack when within 1000 of the Ancient AND (≥3 allied heroes already hitting it OR ≥4 allied creeps OR Ancient regen<20 OR ≥4 allies near). `mode_team_roam` also has an Ancient fallback target (1403–1406) when the bot is in range and no enemy creeps remain. **This is the actual "kill the Ancient" code, and it works once a bot is committed on the high ground.** |
| **Strength gate (the real lever)** | `aba_push.lua:287–331`, esp. `allowNumbers` (line 288) | The big desire bonuses (`nPushDesire = 0.5 + networthBonus + levelBonus + groupBonus + aegis`) ONLY apply if `allowNumbers` is true: `eAliveCount==0` OR `aAliveCoreCount>=eAliveCoreCount` OR `aAliveCount>=eAliveCount+2` OR **`networthAdvantage>8000` and `aAliveCount>=eAliveCount-1`** OR **`levelAdvantage>2` and …**. Otherwise returns `VeryLow`/`ExtraLow (0.02)`. |
| "Significant advantage" | `aba_push.lua:249` | `hasSignificantAdvantage = networthAdvantage > 15000 or levelAdvantage > 2` — used to relax some retreat clamps so a rich team keeps pushing when slightly out-bodied. |
| Net-worth / level read | `aba_push.lua:71–76, 246–248` (`updateGameStateCache`) | `teamNetworth`, `enemyNetworth`, `averageLevel` via `jmz.GetInventoryNetworth()` / `GetAverageLevel`. `networthAdvantage = teamNetworth - enemyNetworth`. **≈0 in a mirror match.** |
| Disadvantage clamps | `aba_push.lua:155–183, 250–261` | Drop `nMaxDesire` to 0.08/0.25/0.30/0.41/0.50/0.60/0.65 (or return `None`/`ExtraLow`) when out-numbered, low HP, enemies at our Ancient, deep in enemy base without numbers, waiting on key spells, etc. These are what make a *contested* high-ground push back off. |
| HG target picker | `aba_push.lua:FindBestHGTarget (922)` | Priority: melee rax → ranged rax → T3 → other. `ObjectiveScore` consts (598–604): `SCORE_T3=0.5`, `SCORE_T4=1.8`, `SCORE_BARRACKS_MELEE=0`, `SCORE_BARRACKS_RANGED=0.1`, `SWITCH_SCORE_MARGIN=0.25`, `OBJECTIVE_LEASH_RANGE=2600`. |
| Lane selection | `aba_push.lua:WhichLaneToPush (338)` | Picks the lane to focus (weights ally/enemy proximity; halves score for lanes with rax already gone). |
| Push timing/consts | `aba_push.lua:558–562, 604` | `pingTimeDelta=5`, `StartToPushTime=16*60` (only used vs human opponents), `PUSH_CACHE_TTL=0.5`, `BASE_ANC_RADIUS=2200`, `BOT_MODE_DESIRE_EXTRA_LOW=0.02`. Note: `GetPushDesire` also hard-returns `None` below hero level 3. |
| Farm mode (the "forever" pull) | `mode_farm_generic.lua:GetDesireHelper` | Default fallback, but **explicitly bounded**: a `nFarmCap` ramps `0.3→0.6` over 10–20 min (8–14 min turbo) (lines 363–367) and every farm return is `Min(..., nFarmCap)`; lane/jungle farming is also gated `networthAdvantage < 6000 and not IsLateGame()` (line 374). So farm is capped at ~0.6 and is NOT meant to dominate. The stalemate is therefore **not** "farm at 1.0 forever" — it is that with the push **strength gate** shut, push sits at `ExtraLow/VeryLow`, so the capped-0.6 farm (plus retreat and skirmish micro) is simply the highest *available* desire, and no mode escalates to crack high ground. |
| Attack mode | `mode_attack_generic.lua` | Only overrides for `BuggyHeroesDueToValveTooLazy`; otherwise inert. Not an end-game driver. |
| Assemble mode | `mode_assemble_generic.lua` | Reacts only to **human pings** (`ASSEMBLE_DESIRE=0.85`). In pure-bot self-play there are no human pings → **never activates**. Not an end-game driver. |
| Team-roam mode | `mode_team_roam_generic.lua:GetTeamRoamDesire` | **Stubbed: returns 0; `TeamRoamThink` is a no-op.** TeamRoam is effectively disabled. Not an end-game driver. |
| `aba_site.lua` | farm-site / jungle-camp selection + `CanAttackAncient`-style helpers (615) | Mostly farming/camp logic; provides ancient-coordinate constants and a backdoor/validity check used by push. NOT a separate "assemble & siege" desire. |
| Difficulty scaling | `FretBots.lua` + `bots/FretBots/*` | OHA's dynamic-difficulty subsystem; grants escalating gold/XP/stat bonuses via kill + periodic timers. **The in-tree way to create the net-worth/level asymmetry the push gate needs.** |
| Items / abilities | `item_purchase_generic.lua`, `ability_item_usage_generic.lua` | Upstream default builds & spell use; not part of the end-game decision. |

### Why it stalemates in symmetric self-play (the mechanism, precisely)

There is **no "cap below the gate" bug** and the Ancient-attack code is live. The
soft-failure is the **strength gate vs. mirror play**:

1. Both teams run the identical OHA script → near-mirror play →
   `networthAdvantage ≈ 0`, `levelAdvantage ≈ 0`.
2. `allowNumbers` (line 288) then needs a *body-count* edge
   (`aAliveCoreCount>=eAliveCoreCount`, or `+2` total alive, etc.). After an even
   teamfight both sides respawn → counts re-equalize → the branch keeps failing.
3. With `allowNumbers` false, `GetPushDesireHelper` returns `VeryLow`/`ExtraLow
   (0.02)` (line 332) → push loses to farm/retreat.
4. The direct-Ancient attack (274/797) only triggers once a bot is already <1000
   of the enemy Ancient with ≥3 allies committed — a state you only reach AFTER
   high-ground is cracked, which step 3 prevents.
5. Net: the lead never compounds, so the game can sit in farm/skirmish
   equilibrium until the harness timeout.

When one side *does* randomly snowball past `networthAdvantage > 8000` (or +2
cores), the gate opens, push desire jumps (0.5 + bonuses, up to 0.82, then 0.98
at the Ancient), and that side finishes — which is exactly how OHA wins human
pubs, where the human team is reliably the weaker, low-net-worth side.

---

## 2. Stalemate likelihood & typical game length

**For THIS symmetric self-play build:** stalemate / very-long-game risk is
**material, not certain.** A meaningful fraction of mirror matches will fail to
open the `>8000` net-worth gate and will skirmish/farm until timeout; the rest
end once one side snowballs. I cannot put a verified percentage on it without
running matches (no measured OHA self-play dataset exists in-repo or online).

**Typical game length when they DO finish:** ~**35–55 min** in-game is the
reasonable expectation for this script class; a snowballed side closes faster
(~25–35 min), an even game drags past 55+ or never. Calibration points:
- OpenAI Five self-play averaged **~45 min/game** (different agent, but a useful
  order-of-magnitude for 5v5 self-play that *does* terminate).
- Human Dota averages ~37–41 min by rank — OHA-vs-OHA that finishes lands in a
  similar band.

**Upstream-lineage evidence this is a known soft-failure, not a hard bug:**
- forest0xia/OHA is marketed as bots that "actually fight, farm, **push**, take
  Roshan" — push logic is a headline feature, confirmed present in source.
- Widely-reported regression in the lineage: **"Since the 7.40 patch, bots'
  behaviour changed and don't wanna push even after killing all heroes."** (A
  hero wipe is transient; if net-worth advantage is still < 8k the gate stays
  shut — consistent with the source.)
- Community/Valve notes: committing to high-ground and *finishing* is one of the
  harder bot-scripting problems; default weighting favors retreat (survival) and
  farming, and T3/T4/rax/Ancient attacks don't trigger the defensive TP that
  T1/T2 do, so a stalled siege isn't punished.
- OHA open issues (May 2026) corroborate the *flavor* (e.g. #145 "Friendly bots
  leave almost every fight", #114 "Bots 5-man too much", #104 "now they're
  completely braindead") — i.e. inconsistent commitment — though none is titled
  specifically "won't end game / stalemate."

Conclusion: OHA bots are **not incapable** of ending games (they beat weaker
teams reliably); in **balanced self-play the strength-gated end-game is
unreliable and can stall**.

---

## 3. Cvar knobs (DOTA_CVARS.md) — and what they can/can't do

- `dota_bot_practice_difficulty` (0 passive … 4 unfair), `dota_bot_set_difficulty`,
  `dota_bot_populate_seeded`: change skill/reactions but are applied to **both**
  bot teams → stays symmetric → does **not** open the net-worth gate.
- **No `dota_team_gold/xp_multiplier`-style cvar exists in our curated dump**, and
  `DOTA_CVARS.md` + `KNOWN_FAILURES.md` warn the `dota_local_custom_*` family is
  **fabricated / does not exist**. Do not rely on a gold/xp-mult cvar.
- `sv_cheats 1` exposes cheat commands (give gold, level up) but those are manual
  client-console pokes, not an automated end-game lever, and the dedicated server
  has no local console for a bot lobby.
- Phase-truncation cvars from SESSION_SUMMARY (`dota_pregame_time`,
  `dota_hero_selection_time`, `dota_wait_for_players_to_load*`,
  `dota_postgame_finish_replay_time`, …) only shorten **non-gameplay** phases —
  faster match cycling, **zero** effect on whether bots push.
- `dota_surrender_on_disconnect 0` (already known) is needed so a pure-bot lobby
  doesn't auto-forfeit at 60s — about not ending *prematurely*, not ending
  *naturally*.

**Conclusion: no cvar forces the end-game.** The commit is script-side and gated
on team advantage; cvars only shorten phases and set (symmetric) difficulty.

---

## 4. Ranked recommendation — cheapest interventions to make matches end

Cheapest / lowest-blast-radius first. Items 2–4 are Lua edits and MUST go through
the gated `loop.py` cycle (hypothesis → offline lua-test → match gate →
human-gated release). This subagent edited no Lua.

1. **[CHEAPEST, NO CODE EDIT] Break symmetry with FretBots favoring one team.**
   `FretBots.lua` is vendored and exists to grant escalating gold/XP/stat bonuses.
   Driving one team's net-worth/level past the push gate (`networthAdvantage>8000`
   / `levelAdvantage>2`) makes `allowNumbers` true for that side → it commits high
   ground and the Ancient-attack code (lines 274/797) fires → natural Ancient
   kill. This is the fastest way to get a *complete*, non-truncated replay/match
   record for substrate validation. Trade-off: asymmetric match → use it for
   "does the pipeline capture a full game," not for balanced win-rate data.
   (Configure via the user-tunable FretBots settings / `Customize`, not a strategy
   patch to `bots/*`.)

2. **[CHEAP LATER EDIT] Lower the net-worth gate thresholds in `aba_push.lua`.**
   Reduce `networthAdvantage > 8000` (line 288 `allowNumbers`) and
   `networthAdvantage > 15000` (line 249 `hasSignificantAdvantage`) to e.g. ~3000
   / ~6000. A *small* lead — which one mirror side almost always has transiently —
   then opens the push, letting symmetric games still terminate while keeping the
   data balanced. **One file, two constants;** clean lua-test + one match to
   verify "median game reaches the Ancient." This is the best single
   strategy-side fix.

3. **[LATER EDIT] Add a late-game push ramp.** In `GetPushDesireHelper`, add a
   `DotaTime()`-based term so that after, say, 35:00 the `nMaxDesire` floor /
   `nPushDesire` rises regardless of advantage (a "mercy timer" forcing a
   decision). Larger surface than #2; prefer #2 first. Note farm already decays
   late (mode_farm lines 314/333), so a modest push bump late should win cleanly.

4. **[LATER EDIT] Relax the direct-Ancient preconditions.** The attack at
   `aba_push.lua:797` needs ≥3 allied heroes / ≥4 creeps already on the Ancient.
   Loosening this (e.g. ≥2 allies, or any time a bot is within `BASE_ANC_RADIUS`
   with no live defenders) helps close out a cracked base faster. Do alongside
   #2/#3, not alone.

5. **[OPERATIONAL STOPGAP, NO CODE] Game-time budget + clean record flush.**
   Until a fix lands, give the harness a wall-clock/game-time cap (recommend
   ~50–60 min in-game) and treat expiry as "stalemate observed." Combine with the
   phase-truncation cvars (SESSION_SUMMARY #1) for fast cycling, and pair the cap
   with `tv_stoprecording` (needs Workshop Tools DLC) so even a stalemated match
   yields a non-truncated `.dem` — directly addressing the truncated-replay
   blocker in SESSION_SUMMARY.

**Minimal path to a guaranteed natural Ancient kill RIGHT NOW:** option **#1
(FretBots favoring one team)** — no Lua edit, no gate cycle, uses the in-tree
subsystem built for asymmetry. For balanced long-term self-play data, do **#2**
via the gated loop.

---

## Sources

- **Primary (definitive), read directly in `repo/bots/`:**
  `bot_generic.lua`, `aegis/init.lua`, `aegis/telemetry.lua`,
  `mode_push_tower_mid_generic.lua` (+ top/bot wrappers),
  `mode_attack_generic.lua`, `mode_assemble_generic.lua`,
  `mode_team_roam_generic.lua` (TeamRoam stubbed to 0),
  `mode_farm_generic.lua` (late-game farm caps/decay),
  `FunLib/aba_push.lua` — the end-game engine: `GetPushDesireHelper` (127–333),
  `allowNumbers` strength gate (288), direct-Ancient attacks (274–284, 797–801),
  net-worth read (71–76, 246–249), disadvantage clamps (155–183, 250–261),
  `FindBestHGTarget` (922), consts (560–565),
  `FunLib/aba_site.lua` (camp/site + ancient-coord/backdoor helpers),
  `FretBots.lua` (dynamic-difficulty / per-team bonus subsystem).
- `docs/DOTA_CVARS.md` (cvar effects; fabricated-cvar warnings);
  `memory/KNOWN_FAILURES.md`, `SESSION_SUMMARY.md` (no gold/xp-mult cvar; phase
  cvars; surrender-on-disconnect; truncated-replay blocker).
- **Web (lineage / known-issue / length calibration):**
  - forest0xia/dota2bot-OpenHyperAI — repo, issues (#145/#114/#109/#104),
    DeepWiki (https://github.com/forest0xia/dota2bot-OpenHyperAI ;
    https://deepwiki.com/forest0xia/dota2bot-OpenHyperAI ).
  - "Since 7.40 patch, bots don't wanna push even after killing all heroes"
    (surfaced via search of the OHA repo / community).
  - Valve Developer Community, *Dota Bot Scripting*
    (https://developer.valvesoftware.com/wiki/Dota_Bot_Scripting) — mode/desire
    model; finishing/high-ground is a hard scripting problem; no single
    "end-the-game" mode.
  - ValveSoftware/Dota2-Gameplay #2780 "Bots no longer defend high ground" +
    community notes (T3/T4/rax/Ancient don't draw defensive TP; bots may hide in
    fountain on HG).
  - Game-length calibration: OpenAI Five self-play ~45 min/game
    (theregister.com/2018/06/25/openai_dota_2_5v5_bots/ ; en.wikipedia.org/wiki/OpenAI_Five);
    human avg ~37–41 min by rank (hawk.live).
- **Caveats:** GitHub issue *bodies* are JS-rendered (WebFetch got titles, not a
  verified self-play length distribution; raw issue HTML returned 403). The
  ~35–55 min finishing range and the "fraction that stalemate" claim are
  judgments calibrated to the above, NOT a measured OHA self-play dataset. The
  dispositive evidence — end-game reachable but strength-gated — is read directly
  from `aba_push.lua`.
