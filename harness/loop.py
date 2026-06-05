#!/usr/bin/env python3
"""
loop.py — Aegis Claude Agent SDK loop driver.

Cron-fired. One invocation = one iteration. The flow is verbatim from
`CLAUDE.md`'s iteration contract; if you change ordering here, change the
contract too.

Re-runnability: every step is either idempotent or guarded by an on-disk
marker (`logs/iter-<ts>.md`). If the process dies mid-iteration, the next
cron tick starts a fresh iteration with a new timestamp; nothing is half-
committed because the test gate and commit are the last steps.

Usage:
    .venv/bin/python harness/loop.py [--dry-run|--execute] [--no-claude]
                                     [--model claude-opus-4-7]
                                     [--n-matches 10]

Default mode is --dry-run. --execute is required to:
  * actually invoke Claude (if --no-claude not set)
  * run the test match
  * git commit / push

--no-claude stubs the Claude call entirely. Useful for skeleton verification
and for re-running an iteration's bookkeeping after the Claude call already
happened.

Exit codes:
  0  iteration completed (either kept-patch or clean-revert)
  2  insufficient match data — caller should schedule substrate work instead
  3  preflight failure (e.g. dirty tree we didn't expect)
  4  test gate failed and we couldn't restore cleanly (manual intervention)
  5  hypothesis missing (Claude returned without writing iter-<ts>.md)

Test-gate stages (post-Claude, in order):
  (f0) tools/lua-test/run_tests.sh — busted spec suite, ~6ms. Fails fast.
  (f)  harness/run_match.sh        — full Dota bot-vs-bot match, ~5 min.
If (f0) is red, (f) is skipped and the iteration takes the revert path.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable, List, Sequence

# Self-import sibling config — no package, just path-adjacent.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import loop_config as C  # noqa: E402


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _iter_ts() -> str:
    """ISO-ish UTC stamp safe for filenames; matches run_match.sh's match_id."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return f"(missing: {p})"


def _git(*args: str, check: bool = True, cwd: Path = C.REPO) -> subprocess.CompletedProcess:
    """Run git with the GIT_CONFIG_NOSYSTEM workaround from KNOWN_FAILURES.md."""
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=C.GIT_ENV,
        capture_output=True,
        text=True,
        check=check,
    )


def _bash_command_allowed(cmd: str) -> bool:
    """Whitelist gate for the bash tool we expose to Claude.

    Conservative first-token check. Claude is told the rules in PROMPTS.md;
    this is belt-and-braces.
    """
    if not cmd or not cmd.strip():
        return False
    first = cmd.strip().split(None, 1)[0]
    return first in C.BASH_ALLOWED_FIRST_TOKENS


# ---------------------------------------------------------------------------
# step (a) — read memory
# ---------------------------------------------------------------------------

def read_memory() -> dict[str, str]:
    return {name: _read_text(C.MEMORY / name) for name in C.MEMORY_FILES}


# ---------------------------------------------------------------------------
# step (b) — ingest matches
# ---------------------------------------------------------------------------

# Subdirs that hold pre-normalization data — we skip them when looking for
# normalized match summaries. The normalizer (built in parallel) writes
# straight to matches/*.json.
_SKIP_MATCH_SUBDIRS = {"raw", "gsi", "replay"}


def ingest_matches(n: int) -> List[dict]:
    """Return the last n normalized match summaries, newest-first.

    "Normalized" = top-level matches/*.json. Anything under raw/, gsi/,
    replay/ is pre-normalization and skipped.
    """
    if not C.MATCHES.exists():
        return []
    files = [
        p for p in C.MATCHES.iterdir()
        if p.is_file() and p.suffix == ".json" and p.parent.name not in _SKIP_MATCH_SUBDIRS
    ]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    out: List[dict] = []
    for p in files[:n]:
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except json.JSONDecodeError as e:
            # Don't crash the loop on one bad file — surface it in the log.
            out.append({"_path": str(p), "_error": f"JSONDecodeError: {e}"})
    return out


def summarize_matches(matches: Sequence[dict]) -> str:
    """Compact human-readable summary block for the prompt.

    Schema is still in flux (see harness/README.md "Why JSONL not SQLite"),
    so we summarize defensively — any shape goes.
    """
    if not matches:
        return "(no normalized matches available)"
    lines = []
    for i, m in enumerate(matches):
        if "_error" in m:
            lines.append(f"- match[{i}] PARSE ERROR: {m['_error']} ({m.get('_path')})")
            continue
        mid = m.get("match_id") or m.get("id") or "?"
        winner = m.get("winner") or m.get("winning_team") or "?"
        dur = m.get("duration") or m.get("game_time") or "?"
        lines.append(f"- match[{i}] id={mid} winner={winner} duration={dur}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# step (c) — build prompt
# ---------------------------------------------------------------------------

def _contract_excerpt() -> str:
    """Pull the iteration-contract section from CLAUDE.md."""
    raw = _read_text(C.ROOT / "CLAUDE.md")
    # The contract section starts at "## The iteration contract" and ends at
    # the next H2. Cheap parser — CLAUDE.md is small and stable.
    marker = "## The iteration contract"
    if marker not in raw:
        return raw
    after = raw.split(marker, 1)[1]
    # Stop at the next top-level "## " heading.
    parts = after.split("\n## ", 1)
    return marker + parts[0]


def build_prompt(memory: dict[str, str], matches: Sequence[dict], iter_ts: str) -> tuple[str, str]:
    """Return (system_prompt, user_prompt) for the SDK call.

    Templates live in PROMPTS.md; we render {{placeholders}} here.
    """
    template = _read_text(C.HARNESS / "PROMPTS.md")
    # Carve the SYSTEM and USER sections out of PROMPTS.md.
    sections = _split_prompts_md(template)
    system = sections.get("SYSTEM", "")
    user = sections.get("USER", "")

    fields = {
        "iter_ts": iter_ts,
        "max_files_touched": str(C.MAX_FILES_TOUCHED),
        "contract_excerpt": _contract_excerpt(),
        "bot_spec": memory["BOT_SPEC.md"],
        "changelog": memory["CHANGELOG.md"],
        "known_failures": memory["KNOWN_FAILURES.md"],
        "n_matches": str(len(matches)),
        "match_summaries": summarize_matches(matches),
    }
    for k, v in fields.items():
        system = system.replace("{{" + k + "}}", v)
        user = user.replace("{{" + k + "}}", v)
    return system, user


def _split_prompts_md(text: str) -> dict[str, str]:
    """Map H2 headings to body. Quick-and-dirty; PROMPTS.md is hand-edited."""
    out: dict[str, str] = {}
    current: str | None = None
    buf: List[str] = []
    for line in text.splitlines():
        if line.startswith("## "):
            if current is not None:
                out[current] = "\n".join(buf).strip()
            current = line[3:].strip()
            buf = []
        else:
            buf.append(line)
    if current is not None:
        out[current] = "\n".join(buf).strip()
    return out


# ---------------------------------------------------------------------------
# step (d) — invoke Claude
# ---------------------------------------------------------------------------

def invoke_claude(system: str, user: str, model: str, *, stub: bool, dry_run: bool) -> dict:
    """Call Claude Agent SDK or stub.

    Returns a dict describing what happened, for the iter log.

    The real SDK call is intentionally a placeholder — wiring tool scoping
    against claude_agent_sdk's ClaudeAgentOptions/HookContext is the next
    iteration's job. For the skeleton we want the flow demonstrable end-to-
    end without a network call.
    """
    prompt_chars = len(system) + len(user)
    if stub or dry_run:
        msg = (
            f"[loop] STUB: would call Claude (model={model}) with "
            f"system={len(system)} chars, user={len(user)} chars, "
            f"total~{prompt_chars} chars"
        )
        print(msg)
        return {
            "stub": True,
            "model": model,
            "prompt_chars": prompt_chars,
            "note": msg,
        }

    # Real path — kept minimal on purpose. Filesystem + bash tools will be
    # wired in the next pass; for now we issue a one-shot message and let the
    # caller iterate the design.
    try:
        from anthropic import Anthropic  # type: ignore
    except ImportError:
        print("[loop] anthropic SDK not in venv; falling back to stub")
        return invoke_claude(system, user, model, stub=True, dry_run=False)

    client = Anthropic()
    resp = client.messages.create(
        model=model,
        max_tokens=8192,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    text_blocks = [b.text for b in resp.content if getattr(b, "type", None) == "text"]
    return {
        "stub": False,
        "model": model,
        "prompt_chars": prompt_chars,
        "response_id": resp.id,
        "stop_reason": resp.stop_reason,
        "text": "\n".join(text_blocks),
    }


# ---------------------------------------------------------------------------
# step (e) — verify hypothesis written, working tree sane
# ---------------------------------------------------------------------------

def hypothesis_written(iter_ts: str) -> bool:
    p = C.LOGS / f"iter-{iter_ts}.md"
    if not p.exists():
        return False
    text = p.read_text(encoding="utf-8")
    # Cheap check: the template's "## Hypothesis" header must be present and
    # the body under it must be non-trivial.
    return "## Hypothesis" in text and len(text.strip()) > 100


def working_tree_status() -> tuple[bool, str]:
    """Return (clean, porcelain). clean == True when no staged/unstaged work."""
    cp = _git("status", "--porcelain", check=False)
    return (cp.stdout.strip() == "", cp.stdout)


def changed_files() -> List[str]:
    cp = _git("status", "--porcelain", check=False)
    out = []
    for line in cp.stdout.splitlines():
        # porcelain v1: "XY path"
        if len(line) > 3:
            out.append(line[3:].strip())
    return out


# ---------------------------------------------------------------------------
# step (f0) — cheap pre-gate: offline lua-test suite
# ---------------------------------------------------------------------------

def run_lua_tests(timeout: int) -> tuple[int, str]:
    """Run the busted spec suite under tools/lua-test/.

    Returns (returncode, combined output tail). rc==0 means green. Designed
    to fire BEFORE run_test_match — costs ~6ms so failing fast here saves
    a 5-minute Dota match on broken Lua.
    """
    script = C.LUA_TEST_SCRIPT
    if not script.exists():
        return 127, f"lua-test script missing: {script}"
    try:
        cp = subprocess.run(
            [str(script)],
            cwd=str(C.ROOT),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return cp.returncode, (cp.stdout + cp.stderr)[-4000:]
    except subprocess.TimeoutExpired as e:
        return 124, f"TIMEOUT after {timeout}s\n{(e.stdout or '')[-2000:]}"


# ---------------------------------------------------------------------------
# step (f) — test gate
# ---------------------------------------------------------------------------

def run_test_match(timeout: int) -> tuple[int, str]:
    """Run harness/run_match.sh. Return (returncode, combined log tail)."""
    cmd = [str(C.HARNESS / "run_match.sh")]
    try:
        cp = subprocess.run(
            cmd,
            cwd=str(C.ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return cp.returncode, (cp.stdout + cp.stderr)[-4000:]
    except subprocess.TimeoutExpired as e:
        return 124, f"TIMEOUT after {timeout}s\n{(e.stdout or '')[-2000:]}"


# ---------------------------------------------------------------------------
# step (g/h) — commit-on-green / revert-on-red
# ---------------------------------------------------------------------------

def commit_and_push(iter_ts: str, hypothesis_one_liner: str, matches_n: int,
                    *, execute: bool) -> dict:
    """Commit per the CLAUDE.md convention. Push only when --execute."""
    files = changed_files()
    msg_subject = "[aegis] iteration patch — see hypothesis"
    msg = (
        f"{msg_subject}\n\n"
        f"Hypothesis: {hypothesis_one_liner}\n"
        f"Metric: (filled by Claude in iter log)\n"
        f"Matches analyzed: {matches_n}\n"
        f"Iteration: {iter_ts}\n"
    )
    if not execute:
        return {"would_commit": True, "files": files, "message": msg, "pushed": False}

    _git("add", "-A")
    _git("commit", "-m", msg)
    sha = _git("rev-parse", "--short", "HEAD").stdout.strip()
    _git("push", C.GIT_REMOTE, C.GIT_BRANCH)
    return {"would_commit": False, "committed": True, "sha": sha, "pushed": True, "files": files}


def append_changelog(iter_ts: str, entry: str, *, execute: bool) -> None:
    if not execute:
        return
    path = C.MEMORY / "CHANGELOG.md"
    with path.open("a", encoding="utf-8") as f:
        f.write("\n" + entry.rstrip() + "\n")


def append_known_failure(iter_ts: str, entry: str, *, execute: bool) -> None:
    if not execute:
        return
    path = C.MEMORY / "KNOWN_FAILURES.md"
    with path.open("a", encoding="utf-8") as f:
        f.write("\n" + entry.rstrip() + "\n")


def revert_repo(*, execute: bool) -> None:
    if not execute:
        return
    _git("restore", "--staged", ".")
    _git("restore", ".")
    _git("clean", "-fd", "--", "bots/")  # only inside bots/, never wider


# ---------------------------------------------------------------------------
# step (i) — per-iteration record
# ---------------------------------------------------------------------------

def write_iter_log(iter_ts: str, record: dict) -> Path:
    """Always write the iteration record. Append-friendly format."""
    path = C.LOGS / f"iter-{iter_ts}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    body = [
        f"# Iteration {iter_ts}",
        "",
        f"- start: {record.get('start')}",
        f"- end: {record.get('end')}",
        f"- mode: {record.get('mode')}",
        f"- model: {record.get('model')}",
        f"- matches_ingested: {record.get('matches_ingested')}",
        f"- outcome: {record.get('outcome')}",
        f"- lua_test_rc: {record.get('lua_test_rc', '(not run)')}",
        "",
        "## Hypothesis",
        "",
        record.get("hypothesis", "(none — stub run or Claude did not write one)"),
        "",
        "## Metrics",
        "",
        "```json",
        json.dumps(record.get("metrics", {}), indent=2),
        "```",
        "",
        "## Lua test pre-gate",
        "",
        "```",
        (record.get("lua_test_log_tail") or "(not run)").strip(),
        "```",
        "",
        "## Notes",
        "",
        record.get("notes", "").strip(),
        "",
    ]
    # If Claude already wrote a richer iter log, preserve it by prepending
    # our envelope instead of overwriting.
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    envelope = "\n".join(body)
    if existing and "## Hypothesis" in existing:
        path.write_text(envelope + "\n\n---\n\n# Claude's notes\n\n" + existing,
                        encoding="utf-8")
    else:
        path.write_text(envelope, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", default=True,
                      help="Default. Print what would happen; don't commit/push/test-match.")
    mode.add_argument("--execute", action="store_true", default=False,
                      help="Actually call Claude, run the test match, commit, push.")
    ap.add_argument("--no-claude", action="store_true",
                    help="Skip the Claude call (stub instead). Composes with --execute.")
    ap.add_argument("--model", default=C.DEFAULT_MODEL)
    ap.add_argument("--n-matches", type=int, default=C.N_MATCHES)
    ap.add_argument("--test-timeout", type=int, default=C.TEST_MATCH_TIMEOUT)
    args = ap.parse_args(argv)

    execute = args.execute and not args.dry_run if (args.execute and args.dry_run) else args.execute
    mode_label = "execute" if execute else "dry-run"

    iter_ts = _iter_ts()
    started = dt.datetime.now(dt.timezone.utc).isoformat()
    print(f"[loop] iteration {iter_ts} mode={mode_label} model={args.model}")

    record: dict = {
        "start": started,
        "mode": mode_label,
        "model": args.model,
        "notes": "",
    }

    # --- (a) memory ---
    memory = read_memory()
    print(f"[loop] memory: " + ", ".join(f"{k}={len(v)}c" for k, v in memory.items()))

    # --- (b) matches ---
    matches = ingest_matches(args.n_matches)
    record["matches_ingested"] = len(matches)
    print(f"[loop] matches ingested: {len(matches)} (asked for {args.n_matches})")
    if len(matches) < C.MIN_MATCHES_FOR_STRATEGY:
        print(f"insufficient match data — substrate work this iteration "
              f"(have {len(matches)}, need {C.MIN_MATCHES_FOR_STRATEGY})")
        record["outcome"] = "insufficient_match_data"
        record["end"] = dt.datetime.now(dt.timezone.utc).isoformat()
        record["notes"] = (
            "Loop exited at step (b). The substrate (telemetry, GSI listener, "
            "replay parser, normalizer) needs to land before strategy iterations "
            "can produce a metric. See memory/BOT_SPEC.md substrate checklist."
        )
        write_iter_log(iter_ts, record)
        return 2

    # --- preflight: working tree should be clean before we hand to Claude ---
    clean, porcelain = working_tree_status()
    if not clean:
        print(f"[loop] WARN: working tree not clean before iteration:\n{porcelain}")
        record["notes"] += (
            f"\nPreflight: working tree dirty before Claude was invoked:\n{porcelain}\n"
            "Skeleton continues; production loop should exit 3 here unless --force.\n"
        )

    # --- (c) prompt ---
    system, user = build_prompt(memory, matches, iter_ts)
    print(f"[loop] prompt built: system={len(system)}c user={len(user)}c")

    # --- (d) Claude ---
    claude = invoke_claude(
        system, user, args.model,
        stub=args.no_claude, dry_run=not execute,
    )
    record["claude"] = {k: v for k, v in claude.items() if k != "text"}

    # --- (e) verify hypothesis written ---
    hyp_ok = hypothesis_written(iter_ts)
    if not hyp_ok and not args.no_claude and execute:
        print("[loop] FAIL: Claude did not write logs/iter-<ts>.md hypothesis")
        record["outcome"] = "no_hypothesis"
        record["end"] = dt.datetime.now(dt.timezone.utc).isoformat()
        write_iter_log(iter_ts, record)
        return 5

    # --- post-Claude tree check: must be clean OR a small, in-scope diff ---
    clean, porcelain = working_tree_status()
    files = changed_files() if not clean else []
    if len(files) > C.MAX_FILES_TOUCHED:
        print(f"[loop] WARN: Claude touched {len(files)} files (cap {C.MAX_FILES_TOUCHED})")
        record["notes"] += f"\nFile cap exceeded: {files}\n"
    record["files_touched"] = files

    # --- (f0) cheap pre-gate: lua-test suite ---
    lua_rc: int | None
    lua_log: str
    if not execute:
        print(f"[loop] dry-run: would run lua-test gate ({C.LUA_TEST_SCRIPT})")
        lua_rc, lua_log = None, "(skipped — dry run)"
    elif clean:
        print("[loop] working tree clean post-Claude — skipping lua-test gate")
        lua_rc, lua_log = None, "(skipped — no diff)"
    else:
        print(f"[loop] running lua-test pre-gate (timeout {C.LUA_TEST_TIMEOUT}s)")
        lua_rc, lua_log = run_lua_tests(C.LUA_TEST_TIMEOUT)
        if lua_rc == 0:
            print("[loop] lua-test pre-gate green")
        else:
            print(f"[loop] lua-test pre-gate RED (rc={lua_rc}) — failing fast")
    record["lua_test_rc"] = lua_rc
    record["lua_test_log_tail"] = lua_log[-1200:] if isinstance(lua_log, str) else None

    # If the cheap gate failed, skip run_match.sh entirely. We treat this as
    # a "red" outcome so the revert + KNOWN_FAILURES branch below runs.
    lua_failed = execute and (lua_rc is not None) and lua_rc != 0

    # --- (f) test gate ---
    if lua_failed:
        outcome = f"red(lua_rc={lua_rc})"
        gate_rc, gate_log = lua_rc, f"(skipped — lua-test pre-gate failed)\n{lua_log}"
    elif not execute:
        print("[loop] dry-run: skipping test match")
        outcome = "dry_run_no_test"
        gate_rc, gate_log = None, "(skipped — dry run)"
    elif clean:
        print("[loop] working tree clean post-Claude — no patch to test")
        outcome = "no_patch"
        gate_rc, gate_log = None, "(skipped — no diff)"
    else:
        print(f"[loop] running test gate (timeout {args.test_timeout}s)")
        gate_rc, gate_log = run_test_match(args.test_timeout)
        outcome = "green" if gate_rc == 0 else f"red(rc={gate_rc})"
    record["outcome"] = outcome
    record["test_gate_log_tail"] = gate_log[-1200:] if isinstance(gate_log, str) else None

    # --- (g/h) commit or revert ---
    if execute and outcome == "green":
        commit = commit_and_push(iter_ts, "see iter log", len(matches), execute=execute)
        record["commit"] = commit
        append_changelog(
            iter_ts,
            f"\n## {iter_ts} — {commit.get('sha', '?')}\n\n"
            f"**Files touched:** {files}\n"
            f"**Verdict:** kept\n",
            execute=execute,
        )
    elif execute and outcome.startswith("red"):
        print("[loop] test gate red — reverting")
        revert_repo(execute=execute)
        append_known_failure(
            iter_ts,
            f"\n### {iter_ts} — test gate red\n\n"
            f"Files Claude touched: {files}\n"
            f"Gate rc: {gate_rc}\n"
            f"See logs/iter-{iter_ts}.md for hypothesis.\n",
            execute=execute,
        )
        record["reverted"] = True

    record["end"] = dt.datetime.now(dt.timezone.utc).isoformat()
    log_path = write_iter_log(iter_ts, record)
    print(f"[loop] iteration record: {log_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
