"""
loop_config — defaults for the Aegis Claude Agent SDK loop driver.

These are intentionally module-level constants (not a dataclass / not argparse
defaults) so that:
  1. The loop and any sidecar tooling import the same source of truth.
  2. Overriding from a future config file or env var is a one-line patch.

Anything tuned per-iteration belongs in PROMPTS.md or on the CLI, not here.
"""

from __future__ import annotations

import os
from pathlib import Path

# --- paths ------------------------------------------------------------------

# Project root. Override with the AEGIS_ROOT env var; defaults to the repo root
# inferred from this file's location (harness/loop_config.py -> parent.parent).
ROOT = Path(os.environ.get("AEGIS_ROOT", Path(__file__).resolve().parent.parent))
REPO = ROOT / "repo"
MEMORY = ROOT / "memory"
MATCHES = ROOT / "matches"
LOGS = ROOT / "logs"
HARNESS = ROOT / "harness"
VENV_PY = ROOT / ".venv" / "bin" / "python"

# The three memory files, in the order the iteration contract names them.
MEMORY_FILES = ("BOT_SPEC.md", "CHANGELOG.md", "KNOWN_FAILURES.md")

# --- iteration policy -------------------------------------------------------

# Last N normalized match outcomes to ingest. Per CLAUDE.md the metric requires
# N >= 10, so the default ingest window matches.
N_MATCHES = 10

# Below this floor, the loop refuses to propose strategy patches — it exits 2
# with "insufficient match data" and the iteration is substrate work instead.
MIN_MATCHES_FOR_STRATEGY = 3

# One hypothesis per iteration => cap files touched. Soft check in the loop;
# Claude is told this in the prompt, the loop verifies after-the-fact.
MAX_FILES_TOUCHED = 3

# --- test gate --------------------------------------------------------------

# Tight timeout — run_match.sh's own MATCH_TIMEOUT is 2400s; we wrap that with
# slack for sidecar teardown and replay flush.
TEST_MATCH_TIMEOUT = 1800  # 30 min

# Test-gate command. Single source of truth so the driver and humans agree.
TEST_GATE_CMD = (HARNESS / "run_match.sh",)

# --- pre-gate (cheap lua tests) --------------------------------------------

# Offline busted spec suite under tools/lua-test/. Runs in ~6ms; loop.py
# fires this BEFORE run_match.sh so a syntax/obvious-bug regression fails
# fast instead of burning a 5-minute Dota match. Substrate-level only — see
# CLAUDE.md "substrate Lua tests YES, strategy Lua tests NO".
LUA_TEST_SCRIPT = ROOT / "tools/lua-test/run_tests.sh"
LUA_TEST_TIMEOUT = 30  # seconds; the suite itself is <100ms, slack for venv warmup

# --- model ------------------------------------------------------------------

# Default model. Overridable with --model.
# Opus 4.7 is the planning model. Haiku for cheap log-grepping is a future
# split — see "open design questions" in the deliverable, not implemented here.
DEFAULT_MODEL = "claude-opus-4-7"

# --- tool whitelist ---------------------------------------------------------

# The bash tool we grant Claude is gated on the first token of the command.
# This is enforced in loop.py's `_bash_command_allowed`; keep these in sync.
BASH_ALLOWED_FIRST_TOKENS = (
    "git",
    str(HARNESS / "run_match.sh"),
    "harness/run_match.sh",
    "./harness/run_match.sh",
)

# Filesystem tool scope — Claude may only read/write under this prefix.
FS_SCOPE = ROOT

# --- git --------------------------------------------------------------------

GIT_BRANCH = "aegis"
GIT_REMOTE = "origin"

# Per KNOWN_FAILURES.md, all git invocations must set GIT_CONFIG_NOSYSTEM=1
# to work around the snap-gh /etc/gitconfig permission warning.
GIT_ENV = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1"}
