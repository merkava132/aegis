# Research: Safely Speeding Up a Headless `-dedicated` Bot Match

**Author:** subagent `ts-research`  •  **Date:** 2026-05-30
**Question:** Can we speed up a headless `-dedicated` bot-vs-bot Dota 2 match
(current 2026 build) to cut wall-clock per match, without breaking (a) bot
decision quality, (b) the botworldstate telemetry stream, or (c) replay
integrity?

**Bottom line (honest):** `host_timescale > 1` is the right lever and it *does*
run a `-dedicated` sim faster than realtime — the reference RL harness
`dotaservice` is built entirely on this premise and explicitly forces
`host_timescale = 1` whenever it is *not* in dedicated mode, which is strong
direct evidence the speedup is a dedicated-mode property. BUT the historical
"didn't help / unreliable" reports are NOT pure myth: dotaservice's own NOTES
document real **tick/dota_time drift** (~29.981 ticks/s over an hour) and say
the companion cvar `host_force_frametime_to_equal_tick_interval` "doesn't seem
to help at all." So: expect a real wall-clock speedup, but treat timescale as
**stochastic, not exact**, and do not assume tick-perfect determinism at high
values. We already cap at `+host_timescale 2` today (run_match.sh default);
**this research recommends bumping the default to 3 and A/B-testing 4**, not
jumping to 10.

This corrects two over-optimistic claims I almost shipped: (1) `fps_max`
default is **120**, not 0, on this build; the server-side cap `sv_fps_max`
defaults to 0. (2) `host_force_frametime_to_equal_tick_interval` is
**developmentonly defensive**, NOT a cheat — and per dotaservice it is of
**dubious benefit**, so it's optional, not a recommended primary lever.

---

## 1. `host_timescale N` — does it accelerate the dedicated sim?

**Verdict: YES on `-dedicated`/headless, but stochastic (tick drift), not exact.**

Authoritative engine definition — from our local current-build GameTracking
dump `tools/gametracking/DumpSource2/convars.txt` line 9427:

```
host_timescale 1 (replicated cheat)
```

Two flags matter:
- **`cheat`** → requires `sv_cheats 1` (we already pass `+sv_cheats 1`). Without
  it, the cvar is silently ignored. This is the #1 silent-failure trap.
- **`replicated`** → the value is part of the **server simulation clock**, not a
  client-only render multiplier. On a `-dedicated` server there is no client,
  yet the sim clock is prescaled. This is what makes faster-than-realtime
  headless sim possible.

**Direct evidence it works on dedicated (primary source):**
`TimZaman/dotaservice/dotaservice.py` (master) is a production RL harness whose
whole value proposition is faster-than-realtime headless Dota. It passes
`+host_timescale {value}` in `_run_dota`'s arg list, and critically:

```python
if self.host_mode != HOST_MODE_DEDICATED:
    self.host_timescale = 1
```

i.e. it *only* allows timescale > 1 in dedicated mode and clamps it to 1 for
GUI/listen modes. That is the cleanest available refutation of the old
"client-side only / capped" belief for the dedicated case: the author treats
timescale as a dedicated-mode speed lever and disables it everywhere else.

**Why the old "didn't help / 2x anomaly / capped" reports were misleading:**
dotaservice NOTES.md attributes the "2x" weirdness to **rendering + window
focus** ("when you render the bot match, and you focus on the screen it goes at
2x the speed... alt-tab... it suddenly goes at normal speed"). That is a
client-render artifact, irrelevant to a headless `-dedicated` server with no
window. So the anomaly people saw was a listen/GUI phenomenon, not the
dedicated sim being capped.

**The real caveat (also from dotaservice NOTES.md, verbatim):**
- "On a one hour match, I had on average 29.981 ticks/s rather than 30. So the
  ticks and s are unreliable, even with `host_force_frametime_to_equal_tick_interval`
  on, which doesn't seem to help at all."
- "there is an extra tick inserted... the ticks aren't 30/s, but the dotatime
  is. So the ticks and dota_time will become unaligned over time."

So: timescale gives a real wall-clock win, but the tick stream is slightly
irregular and drifts vs dota_time. For our purpose (reach Ancient-kill faster +
capture telemetry/replay) that drift is **harmless** — we key off `game_time` /
`dota_time` in the botworldstate frames, not raw tick counts. It would only
matter for tick-exact RL reproducibility, which is not our goal.

**Practical max / dedicated vs listen:**
- Dedicated honors the multiplier subject to **CPU**; listen/GUI is bottlenecked
  by the render loop (the "2x then normal on alt-tab" effect).
- dotaservice runs higher multipliers on a **1v1** game. Our case is **5v5**
  (5x the hero AI + far more units per tick) and our box is **shared with a
  live match running right now**, so effective speedup will be materially lower
  than nominal.
- The project's own KNOWN_FAILURES note already warns: ">host_timescale 4
  unreliable / physics drift; use 2 for stability." That note is consistent
  with the NOTES.md drift evidence above.
- **Recommendation: default `host_timescale 3`** (up from current 2), and **A/B
  `4`** on an idle box. Do not jump to 10 — the drift + 5v5 CPU load + the
  internal note all argue against it, and we have no local measurement above 2.

## 2. `host_force_frametime_to_equal_tick_interval 1`

**Verdict: real cvar, OPTIONAL, LOW/dubious benefit. Not the primary lever.**

Engine definition — local dump line 9415:
```
host_force_frametime_to_equal_tick_interval false (developmentonly defensive)
```
Note the flags: **`developmentonly`** (needs `-dev`, which run_match.sh already
passes) and **`defensive`** — it is **NOT** `cheat` and NOT `replicated`. So it
does not require `sv_cheats` and won't cheat-flag a replay.

What it does: forces each frame to advance the sim by exactly one tick interval
(1/30 s) regardless of real elapsed wall-clock, decoupling sim steps from
variable frametime. It is a determinism/timing-clamp knob, **not** a speed
multiplier.

Composition with host_timescale: orthogonal in principle (one sets clock scale,
the other clamps per-frame step). BUT dotaservice's measured experience is that
it "doesn't seem to help at all" and tick drift persisted with it on. dotaservice
does **not** ship it in its launch args. Conclusion: **optional**. Worth ONE A/B
to see if it stabilizes high-timescale runs on our box, but do not count on it
and do not block on it.

## 3. Risk: telemetry framing, bot decisions, replay integrity

### 3a. botworldstate TCP stream (the existing 64KB/250s bug)
**Verdict: timescale does NOT corrupt per-game-tick framing, but makes the
ingester run hotter in wall-clock. Net risk LOW-MEDIUM; monitor.**

- botworldstate frames are emitted per N sim ticks (`-botworldstatetosocket_frames`;
  run_match.sh uses 5, dotaservice uses its `ticks_per_observation`). Frame
  **contents and byte-size** depend on game-time / entity count, NOT on
  wall-clock or timescale.
- The existing 64KB framing bug (KNOWN_FAILURES) is triggered by frame **size**
  crossing ~64KB once entity counts grow (~game_time 240-270s). That threshold
  is in **game time**, so timescale neither fixes nor worsens *when* (in
  game-time terms) it hits — at `host_timescale 3` it just arrives ~3x sooner in
  **wall-clock** (~80-90s wall instead of ~250s).
- Real consumer-side effect: at Nx the ingester receives ~Nx more frames per
  wall-clock second. The recv loop + resync scanner in
  `harness/botworldstate_ingester.py` must keep up or the socket buffer backs
  up. The ingester is already resilient (RingBuffer, MergeFromString partial
  parse, frame-boundary resync). Give it CPU headroom next to the timescaled
  server.
- **Direct primary-source warning (dotaservice NOTES.md, verbatim):** "Dota's
  worldstate server will clog up quickly with a host timescale of 10 and
  printing out every state tick." This is exactly our 64KB/throughput risk and
  is the strongest reason NOT to go to 10 with per-tick framing. Two defenses:
  keep timescale modest (3-4) AND keep `-botworldstatetosocket_frames` >= 5
  (we already use 5; dotaservice ties this knob to `ticks_per_observation` for
  the same reason). At high timescale, prefer raising it (fewer, coarser frames)
  over chasing more speed.
- **Mitigation already wired:** raise `-botworldstatetosocket_frames` (emit
  every K-th tick, fewer frames) if the ingester struggles — coarsen cadence
  rather than lower timescale. Also `sudo sysctl -w net.core.rmem_max=16777216`
  to make the ingester's 16MB SO_RCVBUF request actually take (noted in
  KNOWN_FAILURES).

### 3b. Bot decision quality / pathing
**Verdict: LOW risk — per-tick sim math is unchanged; timescale changes
wall-clock, not the tick computation. Caveat: CPU starvation.**

- host_timescale prescales the clock; each tick computes identically at 1x or
  Nx. dotaservice trained RL agents under timescale — decision fidelity held.
- The only degradation path is the box **failing to keep up**, causing variable
  /stretched frametimes. That's what `host_force_frametime_to_equal_tick_interval`
  nominally guards (with the dubious-benefit caveat above) and what staying at a
  CPU-feasible multiplier avoids. Keep timescale at a value the (currently
  contended) box sustains.
- The bot Lua "think" cadence is wall-clock-budgeted internally; at high
  timescale bots have less wall-clock per think. If you ever see degraded play
  ONLY at high timescale, that's the signal to back off — but at 3 on a 5v5 this
  is unlikely to bite.

### 3c. Replay (.dem) integrity
**Verdict: LOW risk from timescale itself. The truncation problem is SIGTERM,
not speed — and timescale HELPS by reaching natural end faster.**

- `.dem` demos are **tick-based**: they store per-tick state, not wall-clock
  frames. A demo recorded at high timescale stores the same tick stream and
  plays back at normal speed. Timescale does not corrupt the demo.
- The existing replay truncation (KNOWN_FAILURES: SIGTERM/SIGKILL at
  MATCH_TIMEOUT → no `CDemoFileInfo` trailer → winner/KDA unknown) is
  **orthogonal to speed**. Timescale is *synergistic* with the real fix: a
  faster sim is far likelier to reach **Ancient destroyed** (clean end →
  trailer written) inside MATCH_TIMEOUT.
- **The actual clean-shutdown fix (from dotaservice source):** before killing
  dota, write to its stdin:
  ```
  tv_stoprecord\n
  quit\n
  ```
  dotaservice does exactly this in `DotaGame.close()` to flush the recording.
  Our run_match.sh currently SIGTERM/SIGKILLs the PID, which is why replays
  truncate. **This is the single highest-leverage change** and it does not need
  Workshop Tools DLC — it's a plain console command over the process's stdin (or
  via VConsole). It pairs with timescale: speed gets us to the end; a graceful
  `tv_stoprecord; quit` writes the trailer. (Caveat: run_match.sh launches dota
  via `steam -applaunch`, so the dota2 process stdin is NOT our pipe — we'd need
  VConsole/RCON or `-condebug` console input to deliver these commands. Flag
  this to the harness owner; it's a real plumbing gap.)
- Replay map caveat (dotaservice NOTES): use `+map start gamemode N` (we do),
  NOT `+map dota` — the latter produces a black/broken replay.
- `sv_cheats 1` is already on for our matches independent of timescale, so any
  "cheat-flagged demo" concern already applies and is irrelevant to self-play.

## 4. Other levers to reach Ancient-kill in less wall-clock

| Lever | Effect | Confidence | Source |
|---|---|---|---|
| **`host_timescale 3`** (A/B 4) | ~3x sim → ~35min game in ~12min wall (CPU permitting) | MED-HIGH (works) / MED (exact value) | dotaservice (dedicated-only clamp); GameTracking `replicated cheat`; internal note "use 2, >4 drifts" |
| **Graceful `tv_stoprecord; quit` before kill** | Writes `CDemoFileInfo` trailer → real winner/KDA. Fixes the #1 data gap | HIGH (dotaservice does it) | dotaservice `DotaGame.close()` |
| **Phase-timing cvars** (`dota_pregame_time 5`, `dota_strategy_time 0`, `dota_hero_selection_time 15`, `dota_wait_for_players_to_load 0` + `_timeout 10`) | Cuts ~50-90s dead time/match | HIGH (live-verified in prior research) | SESSION_SUMMARY "what's next" #1; DOTA_CVARS |
| **`+dota_surrender_on_disconnect 0`** (already set) | Stops the ~60s auto-surrender in pure-bot lobby; lets the game actually progress | HIGH (verified, reached 299s) | KNOWN_FAILURES |
| **`+sv_hibernate_when_empty 0`** (already set) | Default is `true`; without override a no-human dedicated server can hibernate the sim. Keep it 0 | HIGH | GameTracking `sv_hibernate_when_empty true (release)`; dotaservice |
| **Post-game tail** (`dota_postgame_finish_replay_time 1`, `dota_game_end_match_details_time_out 1`) | Trim dead time after Ancient before shutdown | MED (partial-verified) | prior speedup-research log |
| **`-botworldstatetosocket_frames K` (K↑)** | Coarsen telemetry cadence; relieve ingester at high TS | MED | dotaservice arg = `ticks_per_observation` |
| **Don't bother: `fps_max`** | Default is **120** (`archive release`), client-side. Irrelevant to a headless dedicated sim; `sv_fps_max` (the server one) already defaults to 0 (uncapped). No action needed | — (no-op) | GameTracking `fps_max 120`, `sv_fps_max 0` |
| **Don't bother: raising `sv_maxtickrate`/tick** | Dota sim is authored at 30 tick; NOTES already show sub-30 effective ticks. host_timescale is the multiplier, not tickrate. Avoid | — (avoid) | dotaservice NOTES (29.981 ticks/s) |
| **Don't rely on: `host_force_frametime_to_equal_tick_interval 1`** | "doesn't seem to help at all" per dotaservice; optional A/B only | LOW | dotaservice NOTES; GameTracking `developmentonly defensive` |

---

## RECOMMENDED CVAR BLOCK FOR THE NEXT MATCH

run_match.sh already passes `+sv_cheats 1` (required), `+sv_hibernate_when_empty 0`,
`+dota_surrender_on_disconnect 0`, `+map start gamemode N`, `-dedicated -dev`,
`+host_timescale "$TIMESCALE"`, and tv recording. Concrete changes:

**1. Bump the default timescale (smallest change, biggest reliable win):**
```sh
# run_match.sh line ~63: TIMESCALE="${2:-2}"  ->  TIMESCALE="${2:-3}"
# i.e. run:  harness/run_match.sh 1 3      (gamemode 1, host_timescale 3)
# A/B next iteration:  harness/run_match.sh 1 4   on an IDLE box.
```

**2. Add phase-timing + post-game-tail cvars to the launch line** (these are the
verified dead-time trims; put them next to the existing `+dota_*` flags):
```sh
+dota_pregame_time 5 \
+dota_strategy_time 0 \
+dota_hero_selection_time 15 \
+dota_wait_for_players_to_load 0 \
+dota_wait_for_players_to_load_timeout 10 \
+dota_postgame_finish_replay_time 1 \
+dota_game_end_match_details_time_out 1 \
```

**3. (Optional A/B, one run only)** add `+host_force_frametime_to_equal_tick_interval 1`
to see if it stabilizes timescale 4. Drop it if no measurable difference.

**4. (Separate, highest-value, NOT a cvar)** fix replay truncation by issuing
`tv_stoprecord` then `quit` to dota before SIGKILL, instead of bare kill. This
needs a console channel to the dota2 process (VConsole/RCON or stdin) — currently
blocked because we launch via `steam -applaunch`. Flag to harness owner; this is
what actually unlocks winner/KDA/objectives.

**Confidence per item:**
- timescale 3 — **MED-HIGH** it speeds the dedicated sim; **MED** on the exact
  multiplier (CPU + drift). Re-measure on an idle box; first run shares CPU with
  the live match and will look slower than it is.
- phase/post-game cvars — **HIGH/MED** (prior-research verified the phase ones).
- `host_force_frametime...1` — **LOW** marginal benefit; optional.
- `tv_stoprecord; quit` — **HIGH** it's the correct fix, but **blocked** on a
  console channel; not a drop-in cvar.

**Operational notes:**
1. First timescaled run is CPU-contended (live match in background). If speedup
   looks weak, DON'T conclude timescale is broken — re-run idle.
2. Watch `logs/match-<id>.ingester.log`: at 3x it processes ~3x frames/sec. On
   resync spam / dropped frames, raise `-botworldstatetosocket_frames` (e.g. 10)
   rather than lowering timescale.
3. A/B cleanly: change ONLY the speed block vs the last known-good run.
4. Keep `+map start` (not `+map dota`) or replays render black (dotaservice NOTES).

## RISK TABLE (summary)

| Risk | Severity | Likelihood | Mitigation |
|---|---|---|---|
| host_timescale silently ignored (no sv_cheats) | High | Low | `+sv_cheats 1` already present; verify at boot log |
| CPU can't sustain Nx → stretched frametimes → degraded ticks/bot decisions | Med | Med (esp. while bg match runs) | Use 3 not 10; re-measure idle; back off on degraded play |
| Tick/dota_time drift (~29.98 ticks/s) | Low | High (always) | We key off game_time/dota_time, not raw ticks — harmless for us |
| Ingester can't keep up with Nx frame rate → dropped telemetry | Med | Med | Resilient ingester; raise `-botworldstatetosocket_frames`; `sysctl rmem_max` |
| 64KB framing bug hits sooner in wall-clock | Low | High (pre-existing) | Unfixable consumer-side; timescale doesn't worsen per-game-tick |
| Replay corruption from speed | Low | Low | Demos are tick-based, play back normally |
| Replay TRUNCATION (no trailer) | High | High (current behavior) | NOT a timescale issue — fix via `tv_stoprecord; quit` before kill; timescale only helps reach natural end |
| Bot decision drift from timescale | Low | Low | Per-tick sim unchanged; only CPU-starvation degrades it |

## SOURCES

1. **Valve GameTracking cvar dump (local, CURRENT build)** —
   `${AEGIS_ROOT}/tools/gametracking/DumpSource2/convars.txt`, synced from
   SteamDatabase/GameTracking-Dota2. Verbatim lines (verified this session):
   - `host_timescale 1 (replicated cheat)` (line 9427)
   - `host_force_frametime_to_equal_tick_interval false (developmentonly defensive)` (line 9415)
   - `fps_max 120 (archive release)` (line 9244)
   - `sv_fps_max 0 (developmentonly hidden defensive)` (line 14185)
   - `sv_hibernate_when_empty true (release)` (line 14203)
   - `tv_autorecord false (release)` (line 14842)
   Upstream: https://github.com/ValveSoftware/GameTracking-Dota2
2. **dotaservice source** `dotaservice/dotaservice.py` (TimZaman/dotaservice, master) —
   https://github.com/TimZaman/dotaservice/blob/master/dotaservice/dotaservice.py
   raw: https://raw.githubusercontent.com/TimZaman/dotaservice/master/dotaservice/dotaservice.py
   Key facts (verified this session): `if self.host_mode != HOST_MODE_DEDICATED:
   self.host_timescale = 1` (timescale is dedicated-only); arg list passes
   `+host_timescale {value}`, `-dedicated`, `-fill_with_bots`, `+sv_cheats 1`,
   `+sv_hibernate_when_empty 0`, `+dota_surrender_on_disconnect 0`, `+map start
   gamemode N`, `+sv_lan 1`, `+tv_enable 1 +tv_autorecord 1 +tv_transmitall 1
   +tv_delay 0`, `-nowatchdog -insecure -con_logfile ... -con_timestamp`,
   `-botworldstatetosocket_frames {ticks_per_observation}`. `DotaGame.close()`
   writes `tv_stoprecord\n` then `quit\n` to dota stdin for clean replay flush.
3. **dotaservice NOTES.md** (master) —
   https://github.com/TimZaman/dotaservice/blob/master/NOTES.md
   raw: https://raw.githubusercontent.com/TimZaman/dotaservice/master/NOTES.md
   Verbatim (verified this session):
   - "On a one hour match, I had on average 29.981 ticks/s rather than 30. So the
     ticks and s are unreliable, even with `host_force_frametime_to_equal_tick_interval`
     on, which doesn't seem to help at all."
   - "something is up with the host timescale, it sometimes runs 2x faster than
     it should, e.g. when you render the bot match, and you focus on the screen
     it goes at 2x the speed. ... alt-tab ... normal speed." (a RENDER artifact)
   - "with a dedicated server running with `+map dota`, its replay stays black
     and doesn't seem to work. With `+map start`, it does work."
4. **OpenAI Five — "Dota 2 with Large Scale Deep RL" (2019)** —
   https://arxiv.org/abs/1912.06680 (and https://cdn.openai.com/dota-2.pdf).
   Did NOT use per-game engine timescale for speed — they scaled by massive
   parallelism (~thousands of concurrent games) and act every 4th tick at 30 tps
   (frame-skip, not engine speedup). Rollouts ran near realtime/half-speed, not
   accelerated. Confirms the tick-based observation model that makes botworldstate
   framing timescale-independent, and confirms timescale is OUR local lever, not
   theirs. (Cross-checked by prior `agent-speedup-research` log on disk.)
5. **Community/secondary** (corroborating, lower weight): host_timescale requires
   sv_cheats and is widely used as `host_timescale 4` for bot-match speedup
   (Dota2 wiki List_of_Console_Commands; gamerconfig.eu; sourceruns wiki
   Host-timescale). The "2x on focus" anomaly is corroborated as a client-render
   effect. These are summarized search hits, not primary; the load-bearing
   claims above rest on sources 1-3 which I fetched/read directly.

**Caveat on method:** WebSearch returned summarized rather than raw third-party
forum text. All load-bearing claims are anchored to PRIMARY sources I fetched or
read directly this session: the local current-build GameTracking convars.txt,
the dotaservice source code, and the dotaservice NOTES.md. Those are sufficient
to (a) confirm timescale accelerates the dedicated sim, (b) bound expectations
with the documented tick-drift, and (c) identify the real replay fix
(`tv_stoprecord; quit`) which is independent of speed.
