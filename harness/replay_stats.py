#!/usr/bin/env python3
"""replay_stats.py — one-screen table summary of matches/replay/*.json.

Spot-check which replays have rich data (CDemoFileInfo trailer present, full
hero roster, objectives) versus which were truncated mid-match. Pair with
backfill_replays.sh for a quick regression sniff.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Project root: AEGIS_ROOT env var, else inferred from this file (harness/..).
_ROOT = Path(os.environ.get("AEGIS_ROOT", Path(__file__).resolve().parent.parent))
DEFAULT_DIR = _ROOT / "matches/replay"


def main() -> int:
    d = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DIR
    if not d.is_dir():
        sys.exit(f"replay_stats: no such dir {d}")

    rows = []
    for p in sorted(d.glob("*.json")):
        try:
            doc = json.loads(p.read_text())
        except Exception as e:
            rows.append((p.stem, "ERR", "-", "-", "-", f"unreadable: {e}"))
            continue
        if "error" in doc and "heroes" not in doc:
            rows.append((p.stem, "FAIL", "-", "-", "-", doc.get("error", "")))
            continue
        heroes = doc.get("heroes", [])
        total_kills = sum(int(h.get("kills", 0)) for h in heroes)
        warn = "; ".join(doc.get("warnings", []))[:60]
        rows.append(
            (
                p.stem,
                doc.get("match_id_dem", "") or "-",
                doc.get("winner", "?"),
                f"{doc.get('duration', 0):.0f}s",
                f"{len(heroes)}h/{total_kills}k",
                warn,
            )
        )

    name_w = max(len(r[0]) for r in rows) if rows else 30
    fmt = f"{{:<{name_w}}}  {{:>11}}  {{:<8}}  {{:>6}}  {{:>10}}  {{}}"
    print(fmt.format("replay", "match_id", "winner", "dur", "heroes/K", "warnings"))
    print("-" * (name_w + 60))
    for r in rows:
        print(fmt.format(*r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
