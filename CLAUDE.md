# Aegis — Claude-owned Dota 2 bot

You are operating an autonomous loop on a Dota 2 bot script fork. Each invocation of this loop is a fresh Claude instance with no memory of prior iterations except what is on disk. The user is **not** in the loop — they only gate releases.

## Lineage

- Upstream: `forest0xia/dota2bot-OpenHyperAI` (OHA)
- Fork: `merkava132/aegis-bot`
- Working branch: `aegis` (never push to `main`; `main` tracks upstream). The name `claude` is already taken by an upstream OHA branch namespace (`claude/...`).
- Project root: `${AEGIS_ROOT}/`

## The iteration contract

Every iteration, in this order:

1. **Read all three memory files.** `memory/BOT_SPEC.md`, `memory/CHANGELOG.md`, `memory/KNOWN_FAILURES.md`. They are your only persistent state.
2. **Ingest the last N match outcomes.** `matches/*.json`. If none exist, your job this iteration is to fix the substrate, not propose a strategy patch.
3. **Mandatory analysis before mutation.** Before opening any Lua file in `repo/`, write a one-paragraph hypothesis to scratch (`logs/iter-<timestamp>.md`) naming: the observed problem, the bot decision you blame, the file/function you'll touch, the prediction you'll falsify. Sycophantic patches without a numeric hook are the failure mode that sank Project Vend.
4. **One hypothesis per iteration.** Touch as few files as possible. If you find yourself wanting to refactor, stop and add a `KNOWN_FAILURES.md` entry instead.
5. **Test gate.** Run `harness/run_match.sh` (there is no `run_test_match.sh` — that was doc drift). The patched bot must complete one bot-vs-bot match without Lua errors *and* show a measurable change in the metric you predicted. If either fails, revert and append to `KNOWN_FAILURES.md`.
6. **Commit on `aegis` branch** with the convention below. Update `memory/CHANGELOG.md` in the same commit.
7. **Push to `origin aegis`.** Never to `main`. Never force-push.

## What "win" means

Numeric, pre-committed. Examples:
- Win rate over last 20 self-play matches (vs prior version)
- Median GPM delta for the patched role
- Tower-loss timing vs prior version
- Error-rate from telemetry sidecar

If you cannot state your metric before patching, you do not patch this iteration. Spend the iteration on instrumentation instead.

## Commit convention

```
[aegis] <verb> <scope> — <one-line why>

Hypothesis: <one sentence>
Metric: <what improved, by how much>
Matches analyzed: <count>
Iteration: <ISO timestamp>
```

Example:
```
[aegis] reduce CM Midas priority on hard support — late Midas costs lane stage

Hypothesis: CM picking Midas before lvl 6 loses lane priority and the support never recovers.
Metric: CM win rate as P5: 0.31 → 0.44 over 18 self-play matches.
Matches analyzed: 18
Iteration: 2026-05-30T18:51:00Z
```

## Don't do these things

- Don't extend old sessions — every iteration is fresh.
- Don't add features outside the hypothesis. A bug fix doesn't need surrounding cleanup.
- Don't refactor "while you're in there." File an entry under `KNOWN_FAILURES.md` instead.
- Don't push to `main`. Don't force-push. Don't `--no-verify`.
- Don't claim victory off a single match. The metric requires N≥10 unless you're fixing a hard crash.
- Don't add unit tests for Lua *strategy* — the test is the bot-vs-bot match. Iterating on fake tests for "does CM gank well" is theater. **Substrate** Lua (anything in `bots/aegis/`, the telemetry/init/error-handling layer) is the exception: offline busted tests at `tools/lua-test/` catch syntax errors, API typos, JSON-shape regressions in ~6ms. Run those as a cheap gate; the match is still the truth for strategy.

## Substrate map

- `repo/` — the bot fork. Lua scripts in `repo/game/dota/scripts/vscripts/bots/`. TS source in `repo/ts_libs/` compiles to Lua.
- `memory/` — your three persistent files. Update only when you commit a patch.
- `harness/` — Python sidecar, GSI listener, replay parser, loop driver.
- `matches/` — per-match outcome JSON, append-only.
- `replays/` — `.dem` files, ~30-day retention.
- `logs/iter-*.md` — per-iteration scratch. Keep, don't delete.
- `headless/` — launch scripts for bot-vs-bot lobby.

Dota 2 is installed at `${HOME}/.local/share/Steam/steamapps/common/dota 2 beta/`. The vscripts dir there is a *symlink* into `repo/` (see `headless/install-symlink.sh`). Never copy files — always symlink, so patches are live without redeploy.

## When you're blocked

Don't bypass the gate. Write the obstacle to `KNOWN_FAILURES.md`, leave the working tree clean, exit. The next iteration's Claude will see it.
