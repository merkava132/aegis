# REFACTOR_DOCS — Documentation & Memory Consolidation Analysis

_Author: docs-refactor subagent. Date: 2026-05-30. READ-ONLY analysis — no
source file was modified; this is the only file written._

> **Scope note (read this before acting on §3):** A live match was running, so
> `matches/` and `replays/` were not opened (hard read-only constraint). The
> "6524-frame / ~1.5 GB late-game capture" is the **task brief's** claim; I could
> NOT independently verify it from disk, and — importantly — the sibling research
> docs do NOT corroborate a clean full-match botstate capture:
> - `RESEARCH_OHA_ENDGAME.md` does **not** report a captured 6524-frame match. It
>   analyzes the *bot logic* and concludes symmetric self-play **often stalemates**
>   (push desire is strength-gated; mirror play rarely opens the gate), so a
>   natural Ancient kill is "material, not certain." It is evidence that matches
>   *can* run long, not proof one was cleanly captured.
> - `RESEARCH_TIMESCALE.md` and `KNOWN_FAILURES.md` both state the botstate 64KB
>   writer bug is keyed to **game-time ~240-270 s** and is **unfixed** consumer-
>   side. So a 6524-frame *clean botstate* stream past ~250 s would directly
>   contradict current memory. If the 6524 frames are real, they are most likely
>   (a) partial/mis-framed frames the resilient ingester still emitted, and/or
>   (b) the late-game truth actually came from the **replay**, not botstate.
>
> **Therefore: every §3 item that depends on "the long match" is flagged
> [CONFIRM] and the orchestrator must open the actual match record first** to
> establish whether late-game data is real, and from which source. The
> consolidation/overlap findings (§2, §4) do not depend on that and are safe.

---

## 1. INVENTORY

| File | ~Size | Purpose | Status |
|------|------:|---------|--------|
| `CLAUDE.md` | 4.5 KB / 79 ln | The iteration contract + commit convention + substrate map + hard rules. Read first every iteration. | **Authoritative.** Keep as the loop contract; mostly stable. One internal inconsistency (see §2.4). |
| `SESSION_SUMMARY.md` | 9.4 KB / 166 ln | "Where we are" handoff: TL;DR, what works, the live blocker, open user decisions, next steps, full dir map, how-to-wake. | **Scratch/rolling, and the MOST STALE file in the repo** (see §3). Also the largest source of duplication (it re-embeds the whole dir tree + a failures list). |
| `AGENTS_BRIEFING.md` | 2.4 KB / 50 ln | Subagent onboarding: progress.md heartbeat protocol + subagent norms (no-push, no-bot-edits, GIT_CONFIG_NOSYSTEM, venvs, cleanup, retry caps). | **Authoritative for subagent norms.** Minimal overlap with CLAUDE.md — the heartbeat protocol is unique and worth keeping. Could merge into CLAUDE.md but stands alone fine. |
| `harness/README.md` | 6.8 KB / 77 ln | Component table for every harness script + telemetry event schema + GSI cfg install + design rationale. | **Authoritative** for "what each script does." Mostly current. Markdown table is malformed (see §3 S11). |
| `harness/PROMPTS.md` | 4.5 KB | The SYSTEM/USER/CONTRACT_EXCERPT prompt templates `loop.py` assembles at runtime. | **Authoritative** for loop prompts. Current. Re-states the contract excerpt (intentional — it is injected verbatim). |
| `matches/SCHEMA.md` | 10.4 KB / 189 ln | The normalized `matches/<id>.json` contract: source precedence, field-by-field, tradeoffs. | **Authoritative** for telemetry shape. **Contains the stale "~250 s ceiling" framing** baked into its rationale (see §3 S6). |
| `memory/BOT_SPEC.md` | 2.8 KB / ~55 ln | Strategy state (vanilla OHA, none yet), inherited architecture, the v1.1 substrate checklist, hero-prioritization rules. | **Authoritative** for policy intent; **substrate checklist is STALE** — all 5 boxes are unchecked but most are now satisfied (see §3 S1). |
| `memory/CHANGELOG.md` | 0.6 KB / ~22 ln | Append-only per-patch log. Format template only; **no entries yet** ("First substrate work doesn't go here"). | **Authoritative but empty.** By its own rule, substrate work lives in commit messages, not here — so it is *correctly* empty, not stale. |
| `memory/KNOWN_FAILURES.md` | 17.2 KB | Strategy + Substrate incident log. ~13 entries, several already self-correcting ("revised after v1.1 migration", "RESOLVED"). Includes the definitive botstate-64KB-bug writeup and the surrender/fill_with_bots findings. | **Authoritative and surprisingly current** — it is the best-maintained file. But it now slightly contradicts the new full-match reality (see §3 S3) and duplicates cvar facts that also live in DOTA_CVARS (see §2.1). |
| `docs/DOTA_CVARS.md` | 7.1 KB / 161 ln | Reference table of bot-practice cvars, populate commands, server config, launch flags, the BotWorldState proto summary. | **Authoritative** for cvar/flag semantics. **Directly contradicts KNOWN_FAILURES on two cvars** (see §2.1 / §3 S7). |
| `docs/STEAMLESS_DOTA_RECIPE.md` | 23.4 KB / 466 ln | The gbe_fork "Path B" steamless-launch recipe: 10 steps, risk table, open questions, decision tree. Research-only draft. | **Authoritative research doc** (Path B / v1.3 contingency). Self-labeled draft, not yet validated. Largest doc. |
| `docs/RESEARCH_BWRAP_PARALLEL.md` | 29.6 KB / ~511 ln | Multi-instance self-play parallelism design (bwrap isolation, port table, AppArmor, CPU/RAM budget, launch sketches). Verdict: it's a **Path-B (steamless)** feature; validate steamless open-Q #4 first. | **Scratch/research, design-only.** Current; nothing executed. Heavy overlap-by-reference with STEAMLESS_DOTA_RECIPE (intentional). |
| `docs/RESEARCH_OHA_ENDGAME.md` | 18.7 KB / ~255 ln | Source analysis of OHA push logic: bots CAN kill the Ancient (`aba_push.lua`) but push desire is **strength-gated**, so symmetric self-play **often stalemates**. Ranked fixes (FretBots asymmetry now; lower net-worth gate later). | **Scratch/research, load-bearing for strategy.** Does NOT claim a captured full match — it explains why late-game is unreliable. Promote its "FretBots / lower the gate" conclusion into BOT_SPEC active-hypotheses. |
| `docs/RESEARCH_TIMESCALE.md` | 21.4 KB / ~346 ln | Speed-up research: `host_timescale 3` is the lever (dedicated-only, stochastic tick drift); the **real replay fix is `tv_stoprecord; quit` before kill** (blocked: dota launched via steam, no stdin pipe); phase-timing cvars trim dead time. | **Scratch/research, high-value.** Current. The `tv_stoprecord; quit` finding is the actual fix for the truncated-replay blocker; promote to KNOWN_FAILURES + act on in run_match.sh. |
| `harness/run_match.sh` (header) | — | Inline launch-flag/cvar comments at top of the launcher (referenced but not opened here — flagged for the orchestrator). | **Code-adjacent doc**, likely duplicates DOTA_CVARS + KNOWN_FAILURES cvar facts (see §2.1). |

Three `RESEARCH_*.md` files landed during this analysis (sibling agents). No
`REFACTOR_*.md` other than this one existed at write time. `matches/SCHEMA.md`
is filed under `matches/` but is documentation, not match data.

---

## 2. OVERLAP (same facts in multiple files → pick one source of truth)

1. **Launch flags & cvars** — duplicated across `docs/DOTA_CVARS.md`,
   `memory/KNOWN_FAILURES.md` (the `-fill_with_bots`, `dota_bot_practice_team`,
   `dota_bot_practice_script`, `dota_surrender_on_disconnect` entries), and
   almost certainly the `harness/run_match.sh` header comment. Worse than plain
   duplication: **the two files disagree** (see §3 S7 — DOTA_CVARS says
   `dota_bot_practice_script` is a numeric index and `-fill_with_bots` "does not
   exist"; KNOWN_FAILURES says the string `bots` works and `-fill_with_bots` is
   real and required, verified on this install).
   **→ Single source of truth: `docs/DOTA_CVARS.md` for *what a cvar is*;
   `memory/KNOWN_FAILURES.md` for *what we observed on this install*.** But they
   must stop contradicting each other: DOTA_CVARS should be corrected with the
   empirical findings, and each KNOWN_FAILURES cvar entry should end with a
   pointer to DOTA_CVARS instead of re-deriving semantics.

2. **The full directory tree / "where things live"** is embedded *in full* in
   `SESSION_SUMMARY.md` (lines ~87-136) and again, partially, in `CLAUDE.md`
   ("Substrate map"). The SESSION_SUMMARY copy is far more detailed and will rot
   fastest.
   **→ Single source of truth: `CLAUDE.md` "Substrate map" (high level).** Delete
   the giant tree from SESSION_SUMMARY; if a detailed tree is wanted, it belongs
   in `harness/README.md` or a dedicated `docs/LAYOUT.md`, not in the rolling
   handoff file.

3. **"Things I tried that failed" list** is duplicated: `SESSION_SUMMARY.md`
   (lines ~138-150) carries a highlights list that is a lossy copy of
   `memory/KNOWN_FAILURES.md`.
   **→ Single source of truth: `memory/KNOWN_FAILURES.md`.** SESSION_SUMMARY
   should keep only a one-line pointer.

4. **The iteration contract** is stated three times: `CLAUDE.md` ("The iteration
   contract", 7 steps), `harness/PROMPTS.md` (CONTRACT_EXCERPT, injected
   verbatim), and `SESSION_SUMMARY.md` ("How to wake the next session").
   PROMPTS.md's copy is intentional (it is substituted at runtime).
   **→ `CLAUDE.md` owns the contract.** PROMPTS.md may keep its excerpt (mark it
   "mirror of CLAUDE.md — keep in sync"). SESSION_SUMMARY should point, not
   restate.

5. **The botstate "corrupts past ~250 s" fact** is stated in `matches/SCHEMA.md`
   (twice — in "Why a single normalized file" and the `duration_seconds`/
   `botstate_frame_count` notes), `harness/README.md` (`normalize_match.py`
   row), and `memory/KNOWN_FAILURES.md` (the long 64KB-bug entry, which is the
   real source of truth with forensics).
   **→ Single source of truth: `memory/KNOWN_FAILURES.md` (the 64KB-bug entry).**
   SCHEMA.md and README should reference it rather than re-asserting "~250 s",
   *especially* now that a 6524-frame full match exists (see §3 S3/S6).

6. **Steamless / apparmor userns fix** appears in both
   `docs/STEAMLESS_DOTA_RECIPE.md` (step 1) and `docs/RESEARCH_BWRAP_PARALLEL.md`
   (references it as shared). This is good practice (one owner, one pointer) —
   **no change needed.**

---

## 3. STALENESS / DRIFT vs current reality

> **Headline (the biggest staleness risk):** The repo's most load-bearing stale
> belief — "bot matches never reach late-game / ~250 s ceiling" — is **probably
> now wrong**, per the task brief's report of a 6524-frame / ~1.5 GB capture well
> past the old ceiling. This belief is duplicated across **at least five files**
> (SESSION_SUMMARY TL;DR + blocker, BOT_SPEC checklist, SCHEMA rationale,
> KNOWN_FAILURES). A new session reading SESSION_SUMMARY first would chase a
> blocker that may no longer exist and miss that late-game data is available.
>
> **BUT the documented facts make this nuanced — do not blindly flip it:**
> - The botstate 64KB writer bug (keyed to game-time ~240-270 s) is documented as
>   **unfixed** (KNOWN_FAILURES, RESEARCH_TIMESCALE). A clean 6524-frame botstate
>   stream past ~250 s would contradict that.
> - The only known clean late-game *truth* source is the **replay** (`.dem`), and
>   that requires the match to reach a natural end so the `CDemoFileInfo` trailer
>   is written — which RESEARCH_OHA_ENDGAME says is "material, not certain" in
>   symmetric self-play.
> - So if 6524 frames are real, the orchestrator must determine **from which
>   source** the late-game data came (resilient-but-partial botstate vs. a clean
>   replay) before rewriting memory. The corrective facts below are therefore
>   stated as "the ceiling claim is stale" + "confirm the source," not "botstate
>   is fixed."

| # | File / location | Stale or contradictory statement | Corrected fact |
|---|-----------------|----------------------------------|----------------|
| S1 | `memory/BOT_SPEC.md` → v1.1 substrate checklist | All 5 boxes unchecked: ingester built; `-dedicated` boots/binds 12120/12121; match runs to completion; replay parser .dem→JSON; first outcome in `matches/<id>.json` with `data_sources.botstate=true`. | Boxes 1, 2, 4, 5 are demonstrably DONE per KNOWN_FAILURES (ingester verified streaming 2851 frames; 12120/12121 bind confirmed; manta parser RESOLVED; normalized match `20260531T045628Z.json` exists with botstate=true, duration 247.83). Check those four. Box 3 ("runs to completion / late-game") depends on the brief's 6524-frame match — **[CONFIRM] open the record; if real, check box 3 with a note on data source.** |
| S2 | `SESSION_SUMMARY.md` → TL;DR (lines 12-14) | "We have NOT yet let any match run long enough to capture late-game data (kills, winner, objectives)." | Likely stale per the brief's long match. **[CONFIRM]** then rewrite the TL;DR to say late-game capture is achieved (and from which source). |
| S3 | `SESSION_SUMMARY.md` → "What broke / the live blocker" (lines 39-54) | "Matches don't reach Ancient-kill"; (1) botstate 64KB bug after ~250 s, (2) `.dem` truncation from SIGTERM. Listed as THE live blocker. | The 64KB botstate-stream bug is **still real and unfixed** — keep it. But "matches don't reach Ancient-kill" as the headline is likely stale; demote it. Note the **real, now-known replay fix** from RESEARCH_TIMESCALE: issue `tv_stoprecord; quit` before SIGTERM (no Workshop Tools DLC needed) — currently blocked only because dota is launched via `steam -applaunch` (no stdin pipe). **[CONFIRM match reached natural end]** |
| S4 | (was attributed to RESEARCH_OHA_ENDGAME — corrected) | Reproducibility of late-game: a single long match ≠ reliable. RESEARCH_OHA_ENDGAME says symmetric self-play **often stalemates** (strength-gated push). | Before marking BOT_SPEC box 3 "reliably," confirm N≥3 long matches. The likely durable fix is operational/strategy: FretBots asymmetry now, or lower the `aba_push.lua` net-worth gate later (per RESEARCH_OHA_ENDGAME) — promote that into BOT_SPEC active-hypotheses. |
| S5 | `SESSION_SUMMARY.md` → "What's next #1" (lines 67-76) | "Run a 30-min match with phase-truncation cvars to see if bots actually destroy an ancient" — top priority. | Likely superseded by the brief's long match. Demote/rephrase. New top items: confirm late-game reproducibility (N≥3), make replay the primary late-game source in the normalizer, fix replay truncation via `tv_stoprecord; quit`. **[CONFIRM]** |
| S6 | `matches/SCHEMA.md` → "Why a single normalized file" + field notes | "Botstate … Authoritative for the live early game (≈first 250 s). Beyond that, a … writer bug corrupts the late-game frames." Presented as the de-facto match length. | The botstate ~250 s limitation is **still accurate as a stream fact** — keep it. What's stale is the *implication* that 250 s is the match length. Clarify: botstate = early-game truth; **replay = late-game truth**, obtainable when the match reaches a clean end (trailer written). Reference the KNOWN_FAILURES 64KB-bug entry instead of re-deriving the number. |
| S7 | `docs/DOTA_CVARS.md` vs `memory/KNOWN_FAILURES.md` | DOTA_CVARS: `dota_bot_practice_script` is a **numeric index**, the string `bots` is "wrong"; and `-fill_with_bots` "does not exist as a cvar or console command … if it works it's parsed before the cvar system. Use `dota_bot_populate` instead." | KNOWN_FAILURES (verified on this install 2026-05-30): `+dota_bot_practice_script bots` **does** load `bots/hero_selection.lua` despite a parse warning; `-fill_with_bots` **is real and required** (omit → 60 s forfeit; include → 5v5 + frames). The empirical findings win for this install. Reconcile DOTA_CVARS to match, or add a "verified-on-install overrides" note. **This is a contradiction, not just staleness.** |
| S8 | `SESSION_SUMMARY.md` → "What's pushed to GitHub" (lines 30-37) | "Branch `aegis` @ `1c19e41`"; "harness + memory + tools … are NOT in any git repo yet." | Verify against `repo/` git state and whether harness/memory have since been committed. **[confirm]** SHA may have advanced. |
| S9 | `SESSION_SUMMARY.md` → "Open user decisions" (lines 56-64) | Workshop Tools DLC "Steam URL fired but not installed"; gbe_fork "pending user OK." | Verify both are still pending (DLC may now be installed; apparmor may have been relaxed for the live match). **[confirm]** |
| S10 | `CLAUDE.md` → contract step 5 + "Don't do these things" | Step 5 says run `harness/run_test_match.sh`; the failures section references `run_test_match.sh`. | The actual launcher is `harness/run_match.sh` (per README, PROMPTS, SESSION_SUMMARY, and the dir listing). `run_test_match.sh` does not appear in the harness listing. **Rename to `run_match.sh` in CLAUDE.md** (PROMPTS.md already says `run_match.sh`). This is an internal inconsistency in the authoritative file. **[confirm the script name on disk]** |
| S11 | `harness/README.md` → component table | The `normalize_match.py`, `loop.py`, `loop_config.py`, `PROMPTS.md` rows sit *after* a "### Replay parser caveats" prose block, so they render as a broken/orphaned second table rather than rows of the first. | Cosmetic but real: move those four rows up into the single component table, or convert the caveats block to not break the table. |
| S12 | `CLAUDE.md` → "Substrate map" + Lineage | "Commit on `claude` branch" (step 6) while Lineage and the rest say the working branch is `aegis`. | Step 6 still says "Commit on `claude` branch" — contradicts the established `aegis` branch (KNOWN_FAILURES documents the `claude` collision). Fix step 6 to say `aegis`. |

---

## 4. PROPOSED STRUCTURE (what lives where)

Mental model to add at the top of CLAUDE.md:
_"CLAUDE.md = the loop & the law; memory/ = what we know and what happened;
docs/ = how things work (+ research); SESSION_SUMMARY = where we are right now;
harness/ = the tools."_

- **`CLAUDE.md` — stays the authoritative loop contract.** No status, no full
  dir tree, no cvar tables. Fix its internal inconsistencies (S10 `run_match.sh`,
  S12 `aegis` branch). Optionally absorb a short "## For subagents" pointer to
  AGENTS_BRIEFING.

- **`SESSION_SUMMARY.md` — trim hard into a rolling single-session file** with a
  fixed shape: `Last updated`, `State of substrate` (3-line pointer to BOT_SPEC
  checklist, not a restatement), `Top 3 next steps`, `Key commands`, `Open user
  decisions`. **Delete** the embedded dir tree (→ CLAUDE.md / README) and the
  failures highlights list (→ KNOWN_FAILURES). This is the fastest-rotting file;
  minimize what can rot. Per-session history goes to CHANGELOG, not here.

- **`AGENTS_BRIEFING.md` — keep as-is (it is lean and unique).** Optionally link
  it from CLAUDE.md. The heartbeat protocol is its load-bearing content and does
  not belong in the loop contract.

- **`memory/*.md` = durable cross-session knowledge:**
  - `BOT_SPEC.md` = single source of truth for **substrate status** (the
    checklist) and policy intent. Update the checklist now (S1).
  - `CHANGELOG.md` = single source of truth for **what changed when** (per-patch).
    Correctly empty today.
  - `KNOWN_FAILURES.md` = incident log + verified-on-install gotchas. Best-kept
    file; keep it the owner of empirical cvar behavior, with pointers to
    DOTA_CVARS for canonical semantics.

- **`docs/*.md` = reference & research:**
  - `DOTA_CVARS.md` = canonical cvar/flag semantics (reconcile with the verified
    findings, S7).
  - `STEAMLESS_DOTA_RECIPE.md`, `RESEARCH_*.md` = research drafts. Convention:
    each is dated and labeled "research draft"; when a conclusion becomes durable,
    promote it into memory/ or DOTA_CVARS and leave the draft as provenance. The
    three new RESEARCH files already follow this; keep that pattern. Consider a
    one-line `docs/INDEX.md` (or a section in README) listing what each research
    doc concluded, so they don't get re-researched.

- **`harness/README.md` + `harness/PROMPTS.md`** stay as the operational catalog
  and prompt templates. Fix the broken table (S11). README owns the per-script
  detail; CLAUDE.md owns the high-level map.

- **`matches/SCHEMA.md`** stays the telemetry contract. Update its ~250 s framing
  to "early-game = botstate, late-game = replay; replay truth is obtainable when
  the match reaches a clean end" (S6).

### Research conclusions that should be promoted into durable memory now
The three sibling RESEARCH docs each contain one durable finding currently
trapped in a research draft. Promote these so they aren't re-researched:
- **`tv_stoprecord; quit` before kill fixes replay truncation** (RESEARCH_TIMESCALE)
  — no Workshop Tools DLC needed; blocked only by the `steam -applaunch` stdin
  gap. → Add to `KNOWN_FAILURES.md` (it directly resolves the "truncated `.dem`"
  entry's open question) and file as a `run_match.sh` task.
- **`host_timescale 3` is the safe speed lever** (dedicated-only, stochastic
  drift, harmless for us since we key off game_time) → fold a one-liner into
  `DOTA_CVARS.md` next to a (currently missing) `host_timescale` entry.
- **OHA push is strength-gated → symmetric self-play stalemates; fix via FretBots
  asymmetry or lowering the `aba_push.lua` net-worth gate** (RESEARCH_OHA_ENDGAME)
  → this is the first real strategy hypothesis; seed it into
  `BOT_SPEC.md` "Active hypotheses" (currently "None yet").

---

## 5. EDIT LIST (specific, safe edits for the orchestrator)

> **[confirm]** = depends on verifying current reality (match record, git state,
> DLC/apparmor, script name on disk) before applying.

**Safe / low-risk now (pure consolidation or internal-consistency fixes):**
- E1. `CLAUDE.md` step 6: change "Commit on `claude` branch" → "Commit on
  `aegis` branch." (S12)
- E2. `CLAUDE.md` step 5 + "Don't do these things": change
  `harness/run_test_match.sh` → `harness/run_match.sh`. (S10) **[confirm name]**
- E3. `SESSION_SUMMARY.md`: delete the embedded directory tree (lines ~87-136);
  replace with "See CLAUDE.md → Substrate map and harness/README.md." (§2.2)
- E4. `SESSION_SUMMARY.md`: replace the "Things I tried that failed" highlights
  list with a one-line pointer to `memory/KNOWN_FAILURES.md`. (§2.3)
- E5. `harness/README.md`: fix the broken component table — move the
  `normalize_match.py`/`loop.py`/`loop_config.py`/`PROMPTS.md` rows into the
  single table above the "Replay parser caveats" block. (S11)
- E6. `matches/SCHEMA.md`: reword the "~250 s" passages to "botstate = early-game
  truth; replay = late-game truth, obtainable now that matches reach a clean
  end." Reference the KNOWN_FAILURES 64KB-bug entry rather than re-asserting the
  number. (S5, S6)
- E7. `KNOWN_FAILURES.md`: at the end of each cvar entry that also lives in
  DOTA_CVARS, add "canonical semantics: `docs/DOTA_CVARS.md`." (§2.1)

**[confirm] — require verifying current reality:**
- E8. `memory/BOT_SPEC.md` checklist: check boxes 1, 2, 4, 5; for box 3 mark
  "[x] achieved (6524-frame Ancient-kill capture); reproducibility N>=3 TBD."
  (S1, S4) **[confirm the match record + that box 3 isn't claiming more than one
  run]**
- E9. `SESSION_SUMMARY.md` TL;DR + "What broke": rewrite to state late-game
  capture works (difficulty 4 + surrender-off + fill_with_bots); demote the
  64KB bug to a stream limitation with replay as the late-game source. (S2, S3)
  **[confirm frame count / match id]**
- E10. `SESSION_SUMMARY.md` "What's next": remove the now-done "run a 30-min
  match" item; promote N>=3 reproducibility + first real Lua patch. (S5)
- E11. `docs/DOTA_CVARS.md`: reconcile the `dota_bot_practice_script` (string
  `bots` works) and `-fill_with_bots` (real and required) entries with the
  verified-on-install findings in KNOWN_FAILURES, or add a "verified-on-install
  overrides this canonical note" callout. (S7) **[confirm by re-reading
  run_match.sh's actual flags]**
- E12. `SESSION_SUMMARY.md` "What's pushed" + "Open user decisions": refresh the
  branch SHA, whether harness/memory are now committed, and the DLC/apparmor
  status. (S8, S9) **[confirm git + steam + apparmor state]**
- E13. `harness/run_match.sh` header comment: collapse any duplicated
  flag/cvar rationale to a one-line pointer to `docs/DOTA_CVARS.md` +
  `memory/KNOWN_FAILURES.md`. (§2.1) **[confirm — script not opened in this
  read-only pass; verify no executable line is touched]**

**Promote research conclusions into durable memory (safe — additive):**
- E14. `KNOWN_FAILURES.md`: in the "Truncated `.dem`" entry, record the fix —
  issue `tv_stoprecord` then `quit` to dota before SIGTERM (no Workshop Tools DLC
  needed); note the blocker is the `steam -applaunch` stdin gap. (RESEARCH_TIMESCALE)
- E15. `docs/DOTA_CVARS.md`: add a `host_timescale` entry — `replicated cheat`,
  needs `sv_cheats 1`, safe at 3 on dedicated, stochastic drift, we key off
  game_time so harmless. (RESEARCH_TIMESCALE)
- E16. `memory/BOT_SPEC.md` "Active hypotheses": replace "None yet" with the OHA
  end-game finding (push is strength-gated; first fix = FretBots asymmetry or
  lower `aba_push.lua` net-worth gate). (RESEARCH_OHA_ENDGAME)

**Structural (do after status is corrected):**
- E17. Trim `SESSION_SUMMARY.md` to the fixed rolling shape in §4.
- E18. Add a short `docs/` research index (or README section) listing each
  RESEARCH_*/STEAMLESS doc and its one-line conclusion, so drafts aren't
  re-researched and durable conclusions get promoted into memory/.
- E19. Before applying, re-list `docs/` (sibling agents are still writing) so any
  newly-landed RESEARCH_*/REFACTOR_* files are folded into §1 rather than
  orphaned.

**Do NOT touch:** anything under `matches/` or `replays/`; the live match;
the body of `STEAMLESS_DOTA_RECIPE.md` (cross-links only); git.
