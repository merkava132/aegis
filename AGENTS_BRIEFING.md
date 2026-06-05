# AGENTS_BRIEFING

How to brief subagents on the Aegis project. Lives next to CLAUDE.md.

The orchestrator (Claude in the main session) cannot read subagent transcripts
mid-flight — the harness blocks it to prevent context overflow. So subagents
must publish their own progress out-of-band, via files the orchestrator can
freely Read.

## Required: `progress.md` heartbeat

Every subagent spawned to do non-trivial work (>5 min expected) must be told:

> Write a one-line append to `${AEGIS_ROOT}/logs/agent-<short-id>.progress.md`
> at each meaningful checkpoint. Format: `ISO_TIMESTAMP  status_token  short_description`.
> Status tokens (use sparingly): START, STEP, RETRY, BLOCKED, DONE, FAIL.
> Examples:
>   2026-05-30T20:43:01Z  START   v1.1 migration begins
>   2026-05-30T20:43:30Z  STEP    venv-botstate ready, protobuf installed
>   2026-05-30T20:45:10Z  STEP    run_match.sh rewritten, prereq checks pass
>   2026-05-30T20:51:22Z  RETRY   attempt 1 had 0 frames, adjusting cvars
>   2026-05-30T20:58:04Z  DONE    E2E pass, 18 frames landed in matches/botstate/

Use a stable `<short-id>` (e.g. "v11-migration", "vconsole-probe") so the
orchestrator can find the file. The orchestrator's prompt template should
remind agents to pick a unique id and echo it once at START so we can grep.

## Other subagent norms

- **Never push to git.** Only commit if explicitly told. The orchestrator owns release.
- **Never modify `${AEGIS_ROOT}/repo/bots/*.lua`** unless the task is explicitly a
  bot-script patch. Strategy patches go through the gated `loop.py` cycle.
- **Use `GIT_CONFIG_NOSYSTEM=1`** prefix for all git ops (known apparmor gotcha).
- **No global pip/apt installs.** Vendor under `tools/` or use venvs at `.venv-<name>/`.
- **Cleanup on exit.** Kill any dota2 / sidecar / ingester processes you spawned.
- **Cap retries at 2-3.** If still failing, write `BLOCKED` to progress.md with
  the failure mode and stop. Don't loop forever.
- **Cap dota uptime per attempt.** 4-7 minutes is enough for any verification
  probe. Real matches go through `harness/run_match.sh` which has its own cap.

## Orchestrator side

Peek with:
```
tail -n 20 ${AEGIS_ROOT}/logs/agent-<short-id>.progress.md
```

Or stream via the harness Monitor tool — emit on every new line. That's the
"safe sneak-a-peek" channel; reading the transcript JSONL is still forbidden.

## Orchestrator: tool-result transport is flaky under heavy parallelism

When you fan out many tool calls in a single turn, the harness sometimes returns
results **blank, truncated, out-of-order, or mixed with a prior turn's output**.
Full detail + mitigations are in `memory/KNOWN_FAILURES.md`
("tool-result transport can drop/garble/delay outputs"). The short version:

- Keep batches you need to *read back* small (≤5 calls).
- Prefer write-to-file then `Read`; on empty, retry with
  `echo SENTINEL-START; cat file; echo SENTINEL-END`.
- **Never** fire a destructive command (`pkill`/`rm`/`kill`) off a surprising or
  blank read — re-probe with one fresh call first. A healthy match was nearly
  killed this way.
- `Edit`/`Write` are reliable regardless (content-based), so persistent-file
  work always goes through; only shell *side-effect verification* is unreliable.

When you brief a subagent on long/parallel work, this is partly why the
`progress.md` heartbeat exists — it's the durable channel that survives transport
hiccups. Tell agents to heartbeat at every checkpoint, not just at DONE.
