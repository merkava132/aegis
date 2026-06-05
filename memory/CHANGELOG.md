# CHANGELOG — what Aegis has tried

Append-only. One entry per iteration where a patch was committed. Reverted patches still get an entry.

Format per entry:

```
## <iso-timestamp> — <commit-sha-short>

**Hypothesis:** <one sentence>
**Files touched:** <list>
**Metric predicted:** <what would move, by how much>
**Metric observed:** <what actually moved>
**Verdict:** kept / reverted
**Lesson for next iteration:** <one sentence; rolls forward into BOT_SPEC if structural>
```

---

## 2026-05-31T16:40Z — (harness-only, no repo commit; only repo/ is git-versioned)

**Hypothesis:** Self-play matches showed `winner=unknown` not because bots fail to
finish, but because dota lingered in POST_GAME until the MATCH_TIMEOUT SIGTERM
truncated the `.dem` before its `CDemoFileInfo` trailer was written. Setting
`+dota_quit_after_game 1` (was `0`) makes dota exit cleanly right after POST_GAME so
SourceTV finalizes the trailer.
**Files touched:** `harness/run_match.sh` (`dota_quit_after_game 0 → 1` + comment).
NO bot/`repo/` logic changed this iteration.
**Metric predicted:** a self-play match produces a `.dem` with a populated trailer
(winner ∈ {radiant,dire}, real duration ≫ the 247.83 truncation artifact) — i.e.
substrate box-3 closes.
**Metric observed:** match `20260531T155734Z` (unmodified bots, gamemode default,
timescale 2) ran 36 min wall / **duration=4623.5 s game-time (~77 min)** and ended
NATURALLY: console `Building: npc_dota_goodguys_fort destroyed` → `POST_GAME` →
dota self-exited at 2305 s (under the 2400 s timeout, i.e. NOT a SIGTERM). HLTV logged
`Completed SourceTV demo`. `dem-parser` parsed it with **exit 0 and zero truncation
warnings**: `matches/replay/20260531T155734Z.json` has **`winner=dire`** (VERIFIED:
console + 30-event objective log + dem-parser field agree — Dire razed every goodguys
building, fort last at t=4478.5), `duration=4623.5`, full per-slot KDA/nw/gpm/xpm.
FIRST clean-ended self-play match on this substrate.
**Verdict:** KEPT (harness fix). Box-3 (BOT_SPEC substrate box 3) → CLOSED.
**Lesson for next iteration:** (1) BOT_SPEC H1's "push hard-gated at networthAdvantage
>8000" was a MISREAD — a mirror match reached an Ancient kill with UNMODIFIED bots, so
push desire was never the blocker; do not apply the 8000→2500 patch. (2) Winner label
VERIFIED CORRECT (dire) — an interim "winner inverted" note was a garbled-transport
misread and has been retracted; don't write load-bearing bugs into memory from reads
taken during a flaky transport spell. (3) Three finalizer
bugs found & to fix: `normalize_match.py` has no `--match-id` flag (use
`--botstate`/`--replay`/`--output`); `relocate_replays.sh` maxdepth 1 misses dota's
`replays/discarded/replays/` where the COMPLETED .dem lands on clean quit; zsh
`noclobber` aborts `2>file` when file exists (use `2>|`).

## 2026-05-31T20:53Z — (harness-only, no repo commit; repo/ unchanged)

**Hypothesis:** Canonical `matches/<id>.json` per-hero stats are laning-frozen on long
matches because `normalize_match.py._merge_replay` joins replay `heroes[]` to botstate
bots BY NAME, and locally-recorded `.dem`s carry empty hero names (`hero=""`), so the
join always fails and the truncated-botstate values survive. Joining BY SLOT (replay
`hero.slot` ↔ botstate `bot.player_id`, both 0-4 Radiant / 5-9 Dire) recovers the
replay's correct end-of-match economy.
**Files touched:** `harness/normalize_match.py` (`_merge_replay`: added `by_slot` map +
slot-join fallback when the name join misses). dem-parser NOT touched — it was already
correct; the earlier "dem-parser emits bots:[]" claim was a transport-garble fabrication,
retracted this iteration.
**Metric predicted:** per-hero net_worth endgame-plausibility 0/10 → ~10/10; a 77-min
core > 12k (was ~1.5k).
**Metric observed:** re-normalized both clean matches. `155734Z` maxnw 2543 → **43673**
(AM dire, lvl 30, 16-1-6 — the fed winner); `170707Z` maxnw → **29739** (AM radiant,
15-0-3 — the winner). ALL 10/10 heroes endgame-plausible in both; names preserved from
botstate, economy/kda/level from replay. Slot-join validated by winner↔richest-carry
correlation. (`normalize` exit 0 on both; verify log `logs/verify-normalize.txt`.)
**Verdict:** KEPT.
**Lesson for next iteration:** per-hero match data is now TRUSTWORTHY → per-hero strategy
attribution is unblocked. Also: TWO transport-garble fabrications were caught + corrected
this iteration ("dem-parser bots:[]"); re-verify load-bearing source reads under a clean
channel before committing them to memory.
