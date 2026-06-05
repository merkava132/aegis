# Aegis

**An autonomous self-improvement loop for Dota 2 bot scripts.**

Aegis is the substrate around a fork of [`forest0xia/dota2bot-OpenHyperAI`](https://github.com/forest0xia/dota2bot-OpenHyperAI) (OHA): a headless match runner, a telemetry/replay data pipeline, and an iteration harness that lets an LLM agent propose one bot-behavior change at a time, test it in a real bot-vs-bot match, and keep or revert it on a **pre-committed numeric metric**.

The bot scripts themselves live in a separate repo: **[`merkava132/aegis-bot`](https://github.com/merkava132/aegis-bot)** (the OHA fork, `aegis` branch). This repo is the *loop* that drives them — the infrastructure, tooling, methodology, and the agent's working memory.

> Status: research substrate. Self-play matches run end-to-end (headless, natural Ancient kill, clean replay), the data pipeline produces trustworthy per-match outcomes, and per-team A/B testing (patched bots vs baseline bots in one match) is proven feasible. Strategy iteration is the next phase.

---

## Why this exists

Most "AI improves a bot" setups can't actually *measure* whether a change helped: in mirror self-play both teams run identical scripts, so win rate is 50% by construction. Aegis solves the measurement problem two ways:

1. **A clean ground-truth pipeline.** Every match yields a normalized JSON with winner, duration, objective timings, and correct end-of-match per-hero economy — parsed from the SourceTV `.dem` replay, not from mid-stream telemetry that truncates.
2. **In-match A/B.** Bot behavior can diverge by team (`bot:GetTeam()`), so a "patched" lineup can fight a "baseline" lineup in the *same* match — a naturally paired comparison.

The guiding rule (see [`CLAUDE.md`](CLAUDE.md)): **no patch without a metric you can falsify.** Sycophantic "this looks better" changes are the failure mode the loop is designed to prevent.

---

## Architecture

```
            ┌─────────────────────────────────────────────┐
            │  harness/loop.py  (LLM iteration driver)     │
            │   read memory → ingest matches → hypothesize │
            │   → patch → lua-test gate → match gate →     │
            │   keep+commit / revert+log                   │
            └───────────────┬─────────────────────────────┘
                            │
   ┌────────────────────────┼────────────────────────────┐
   │                        │                             │
run_match.sh          normalize_match.py            memory/*.md
 (headless Dota   →    (botstate + replay      ←    (persistent
  -dedicated,          → matches/<id>.json)          agent state)
  botworldstate TCP)        ▲
        │                   │
        ▼                   │
botworldstate_ingester.py   tools/dem-parser  (Go + dotabuff/manta,
 (live protobuf frames)      .dem → summary JSON; vendored manta
                             patch tolerates locally-recorded replays)
```

### What's here

| Path | What it is |
|---|---|
| `harness/` | The runtime: headless match launcher, botworldstate protobuf ingester, replay/match normalizer, and the LLM loop driver. See [`harness/README.md`](harness/README.md). |
| `tools/dem-parser/` | Go `.dem` → JSON summary extractor (winner, duration, per-hero KDA/economy, objective timings). Source only; build with `harness/install_manta.sh`. |
| `tools/lua-test/` | Offline [busted](https://lunarmodules.github.io/busted/) gate for substrate Lua (syntax + JSON-shape checks in ~6ms), so the loop fails fast before spending minutes on a real match. Specs + stubs only. |
| `docs/` | Research write-ups and recipes (timescale tuning, headless launch, the replay-flush fix, telemetry-channel findings, etc.). |
| `memory/` | The agent's persistent state — `BOT_SPEC.md` (current strategy + open hypotheses), `CHANGELOG.md` (what was tried, kept/reverted), `KNOWN_FAILURES.md` (dead ends + substrate gotchas). Candid by design. |
| `CLAUDE.md` | The iteration contract the agent must follow each loop. |
| `AGENTS_BRIEFING.md` | How sub-agents report progress out-of-band. |

> Runtime data (`matches/`, `replays/`, `logs/`), Python venvs, and vendored tool builds are `.gitignore`d — they're large and machine-local.

---

## Key findings (so far)

These are documented in `memory/KNOWN_FAILURES.md` and `docs/`; a few that may be useful to others doing headless Dota bot work:

- **Replays only get a `CDemoFileInfo` trailer (winner/KDA/objectives) on a clean exit.** Let Dota self-exit after `POST_GAME` (`+dota_quit_after_game 1`) instead of `SIGTERM`-ing it, or the `.dem` is truncated.
- **Lua `print()` is dead under `-dedicated`** — it doesn't flush to `console.log` even on clean exit. Use the `-botworldstatetosocket` protobuf stream as the data plane, not `print`/HTTP telemetry (client SteamAPI never initializes, so `CreateHTTPRequest` returns nil).
- **The botworldstate stream corrupts past ~250s game-time** (a Dota writer bug on frames >64KB), so it's *not* a late-game source — the replay is. The normalizer prefers replay data and joins per-hero stats **by slot**, since locally-recorded replays carry empty hero names.
- **`host_timescale` 4 is the single-instance sweet spot** on this hardware; ≥5 only loses throughput to tick clamping.

---

## Running it

Aegis targets a Linux machine with Dota 2 installed and a throwaway Steam account. Paths resolve from the repo root automatically; override with `AEGIS_ROOT` / `DOTA_HOME` env vars.

```bash
# 1. Build the replay parser (Go + vendored manta fork)
harness/install_manta.sh

# 2. Run one headless bot-vs-bot match (gamemode 1 = All Pick, timescale 4)
harness/run_match.sh 1 4

# 3. Normalize the result into matches/<id>.json
harness/await_and_finalize.sh <MATCH_ID>

# offline Lua gate (fast pre-flight)
tools/lua-test/run_tests.sh
```

The full autonomous loop (`harness/loop.py`) additionally needs the bot-script fork checked out at `repo/` and an Anthropic API key; it defaults to `--dry-run`.

---

## Credits & license

- Bot scripts forked from [dota2bot-OpenHyperAI](https://github.com/forest0xia/dota2bot-OpenHyperAI) by Mingyou Xia (MIT).
- Replay parsing via [dotabuff/manta](https://github.com/dotabuff/manta) (vendored with a one-line patch for locally-recorded replays).
- This repo is MIT-licensed. See [`LICENSE`](LICENSE).

Dota 2 is a trademark of Valve Corporation. This is an unofficial, non-commercial research project, not affiliated with or endorsed by Valve.
