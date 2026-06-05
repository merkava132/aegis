#!/usr/bin/env python3
"""Aegis replay parser wrapper.

Thin shim around the Go binary at tools/dem-parser. The binary
does the actual .dem parsing via dotabuff/manta; this script just locates it,
runs it, and forwards JSON to stdout (or --out).

Why Go + manta:
- Source 2 .dem decoding requires a maintained protobuf-aware parser.
- manta is the de-facto Go implementation, tracks current schemas, fast.
- python-side equivalents (demoparser2 wheels, clarity-via-jpype) exist but
  add either a venv requirement or a JVM; manta is a single static binary.

Usage:
    replay_parser.py path/to/replay.dem            # prints JSON to stdout
    replay_parser.py path/to/replay.dem --out f.json
    replay_parser.py --binary /alt/path/dem-parser replay.dem

Exit codes:
    0  parse succeeded (warnings may still appear inside the JSON document)
    1  binary missing or replay file unreadable
    2  CLI usage error
    3  parser crashed
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

# Project root: AEGIS_ROOT env var, else inferred from this file (harness/..).
_ROOT = Path(os.environ.get("AEGIS_ROOT", Path(__file__).resolve().parent.parent))
DEFAULT_BINARY = _ROOT / "tools/dem-parser/dem-parser"


def find_binary(override: str | None) -> Path:
    if override:
        p = Path(override).expanduser()
        if not p.is_file():
            sys.exit(f"replay_parser: --binary {p} not found")
        return p
    if DEFAULT_BINARY.is_file():
        return DEFAULT_BINARY
    # Fall back to PATH lookup so dev installs work.
    from shutil import which

    located = which("dem-parser")
    if located:
        return Path(located)
    sys.exit(
        f"replay_parser: dem-parser binary missing at {DEFAULT_BINARY}. "
        f"Run harness/install_manta.sh to build it."
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Parse a Dota 2 .dem into Aegis summary JSON")
    ap.add_argument("dem", help="path to .dem replay file")
    ap.add_argument("--out", help="write JSON here instead of stdout")
    ap.add_argument("--binary", help="override path to dem-parser binary")
    args = ap.parse_args()

    dem = Path(args.dem).expanduser()
    if not dem.is_file():
        sys.exit(f"replay_parser: replay not found: {dem}")

    binary = find_binary(args.binary)

    cmd = [str(binary)]
    if args.out:
        cmd += ["--out", args.out]
    cmd.append(str(dem))

    try:
        result = subprocess.run(cmd, check=False)
    except OSError as e:
        sys.exit(f"replay_parser: failed to invoke {binary}: {e}")

    if result.returncode != 0:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
