#!/usr/bin/env python3
"""
Aegis match normalizer.

Converts raw per-match data (botworldstate JSONL — primary; telemetry JSONL,
GSI JSONL, replay JSON — fallbacks) into the single per-match outcome JSON
that the loop driver consumes from `matches/<match-id>.json`.

This is the contract layer between the producers and the loop driver.
See ../matches/SCHEMA.md for the schema spec and field rationale.

v1.1 (2026-05-30): `--botstate` was added as the new primary source. The
v0 telemetry sidecar and GSI listener are now optional fallbacks — they
only produce data when running in full-client mode (which v1.1 doesn't
do by default; client SteamAPI / GSI are unavailable under -dedicated).

Usage:
    normalize_match.py \\
        --botstate   matches/botstate/<match-id>.jsonl \\
        [--telemetry matches/raw/<match-id>.jsonl] \\
        [--gsi       matches/gsi/<match-id>.jsonl] \\
        [--replay    matches/replay/<match-id>.json] \\
        [--output    matches/<match-id>.json]

If --output is omitted, the path is derived from the match_id extracted
from the botstate stream (falls back to telemetry, then to the input filename).

Design rules:
    1. Stdlib only. argparse + json.
    2. Defensive. Any single source must produce a valid output. Missing
       sources leave fields null, never crash.
    3. Schema-stable. Add fields, don't rename or remove.
    4. Idempotent and order-independent. Re-running on the same inputs
       must produce byte-identical output (sorted keys, sorted bots).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

# Default location of the Go .dem -> JSON binary. Used by auto-discovery.
# Project root: AEGIS_ROOT env var, else inferred from this file (harness/..).
_ROOT = Path(os.environ.get("AEGIS_ROOT", Path(__file__).resolve().parent.parent))
DEFAULT_DEM_PARSER = _ROOT / "tools/dem-parser/dem-parser"
DEFAULT_REPLAYS_DIR = _ROOT / "replays"
# Auto-discovery window: match a .dem whose mtime is within this many seconds
# of the botstate jsonl mtime. ±5 min covers Dota's "keep writing for ~2 min
# after match end" tail plus our ingester's "writes-on-frame-tick" lag.
AUTO_DISCOVER_WINDOW_S = 5 * 60


# --- jsonl reader ------------------------------------------------------------

def _read_jsonl(path: Path) -> list:
    """Read a JSONL file, skipping blank/malformed lines. Defensive by
    design — a single corrupt line should not lose the rest of the match."""
    out = []
    with path.open("r") as f:
        for i, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                sys.stderr.write(f"[normalize] {path}:{i} skipped: {e}\n")
    return out


# --- botworldstate parsing ---------------------------------------------------

# CMsgBotWorldState players[] use these team enum integers (matches the proto
# DOTA_GameState team values plus the bot-script-specific TEAM_RADIANT=2 /
# TEAM_DIRE=3 — derived empirically from probe traces).
_TEAM_RADIANT = {2}
_TEAM_DIRE = {3}


def _team_name(team_id) -> str | None:
    """Map a CMsgBotWorldState team_id to 'radiant' | 'dire' | None.
    Handles both string- and int-typed values (MessageToDict can produce either
    depending on the use_integers_for_enums flag at ingest time)."""
    try:
        n = int(team_id)
    except (TypeError, ValueError):
        return None
    if n in _TEAM_RADIANT:
        return "radiant"
    if n in _TEAM_DIRE:
        return "dire"
    return None


def _hero_name(unit: dict) -> str | None:
    """Return the `npc_dota_hero_*` string for a unit if it's a hero.

    `unit.unit_type` is an int enum (1 = hero, 11 = courier, etc. — verified
    via probe frames). The npc-string lives in `unit.name`. We accept either:
    - `name` starts with `npc_dota_hero_` (the modern, normal case)
    - `unit_type` is itself a string starting with `npc_dota_hero_` (legacy)
    """
    if not isinstance(unit, dict):
        return None
    name = unit.get("name")
    if isinstance(name, str) and name.startswith("npc_dota_hero_"):
        return name
    ut = unit.get("unit_type")
    if isinstance(ut, str) and ut.startswith("npc_dota_hero_"):
        return ut
    return None


def _parse_botstate(path: Path) -> dict:
    """Walk every frame and aggregate per-bot identity + last-known stats.

    A botstate frame is a CMsgBotWorldState dict (from MessageToDict). The
    fields we use are well-attested in the proto and the probe trace:

        * `dota_time`, `game_time`   — clocks. game_time is gameplay-clock,
          counts up from negative pre-horn. dota_time wall-server-time.
        * `match_id`                  — uint64 as string in JSON.
        * `players[]`                 — slot, player_id, hero_id, team_id,
          kills, deaths, assists, gold, net_worth, last_hits, denies,
          xp_needed_to_level, level, ...
        * `units[]`                   — every visible entity including the
          hero unit. We join players -> units via player_id to recover the
          hero npc name (players[].hero_id is an int hero-id; we want the
          npc string for join-stability with the telemetry/replay sources).

    We do NOT keep per-frame state — the normalized digest is end-of-match
    only. The last frame we see is treated as authoritative.
    """
    if not path.exists():
        return {"match_id": None, "duration_seconds": None, "frame_count": 0, "bots": {}}

    records = _read_jsonl(path)

    match_id: str | None = None
    first_game_time: float | None = None
    last_game_time: float | None = None
    last_dota_time: float | None = None

    # bot_key (hero_id or slot fallback) -> bot dict
    bots: dict = {}

    for rec in records:
        body = rec.get("body") if isinstance(rec, dict) else None
        if not isinstance(body, dict):
            continue

        # match_id is uint64 — MessageToDict gives a string.
        mid = body.get("match_id")
        if mid and (match_id is None or match_id == "0"):
            match_id = str(mid)

        gt = body.get("game_time")
        if isinstance(gt, (int, float)):
            if first_game_time is None:
                first_game_time = float(gt)
            last_game_time = float(gt)

        dt = body.get("dota_time")
        if isinstance(dt, (int, float)):
            last_dota_time = float(dt)

        # Build per-player records keyed by player_id. Identity (hero name,
        # team) comes from units[]; KDA from players[]; level/net_worth/
        # last_hits/denies live on the hero `units[]` entries (only fully
        # populated for the CURRENT team's heroes — opponent heroes have
        # fog-of-war redacted fields, so for full per-bot stats we MUST
        # consume both the radiant and dire frame streams).
        units = body.get("units") or []
        hero_units_by_pid: dict = {}  # player_id -> hero unit dict
        for u in units:
            npc = _hero_name(u)
            if not npc:
                continue
            pid = u.get("player_id")
            if pid is None:
                continue
            hero_units_by_pid[pid] = u

        # Initialize bots from players[] (always 10 entries) and merge any
        # hero-unit-level stats we see for that pid in this frame.
        players = body.get("players") or []
        for p in players:
            if not isinstance(p, dict):
                continue
            pid = p.get("player_id")
            if pid is None:
                continue
            key = f"player_{pid}"
            hu = hero_units_by_pid.get(pid)
            name = _hero_name(hu) if hu else None
            team = _team_name((hu or p).get("team_id"))
            bot = bots.setdefault(key, {
                "name": name,
                "player_id": pid,
                "team": team,
                "kda": None,
                "gpm": None,
                "xpm": None,
                "net_worth": None,
                "last_hits": None,
                "denies": None,
                "level": None,
                "decisions": [],  # botstate doesn't surface Lua decisions
                "errors": [],
            })
            # Backfill identity as we see better data on later frames.
            if bot["name"] is None and name is not None:
                bot["name"] = name
            if bot["team"] is None and team is not None:
                bot["team"] = team

            # KDA from players[] — always present, both teams.
            k = p.get("kills")
            d = p.get("deaths")
            a = p.get("assists")
            if k is not None and d is not None and a is not None:
                bot["kda"] = [int(k), int(d), int(a)]

            # Per-hero stats from units[] — only fully-populated for the
            # current frame's team (fog-of-war). We "last-known-wins" across
            # frames, and since we consume BOTH radiant and dire streams
            # the merged view covers all 10 heroes.
            if hu is not None:
                for src, dst in (("net_worth", "net_worth"),
                                 ("last_hits", "last_hits"),
                                 ("denies", "denies"),
                                 ("level", "level")):
                    v = hu.get(src)
                    if v is not None:
                        bot[dst] = int(v) if isinstance(v, (int, float)) else v

        # Derive GPM from latest net_worth / minutes once we have enough
        # game time. Replay overrides this later when present.
        if last_game_time and last_game_time > 30:
            mins = last_game_time / 60.0
            for bot in bots.values():
                nw = bot.get("net_worth")
                if isinstance(nw, int):
                    bot["gpm"] = round(nw / mins)

    # Compute duration from clock span.
    duration = None
    if first_game_time is not None and last_game_time is not None:
        duration = round(last_game_time - first_game_time, 2)

    return {
        "match_id": match_id,
        "duration_seconds": duration,
        "last_dota_time": last_dota_time,
        "frame_count": len(records),
        "bots": bots,
    }


# --- legacy telemetry parsing (fallback) -------------------------------------

def _iter_bodies(records: list):
    for r in records:
        if isinstance(r, dict) and isinstance(r.get("body"), dict):
            yield r["body"]


def _parse_telemetry(path: Path) -> dict:
    """v0 telemetry path. Only fires data in full-client mode; under
    -dedicated CreateHTTPRequest is nil and this file is empty. Kept as a
    fallback so a future hybrid full-client run can still normalize."""
    raw = _read_jsonl(path)
    events = list(_iter_bodies(raw))

    match_id = None
    game_times: list = []
    bots: dict = {}

    for ev in events:
        mid = ev.get("match_id")
        if mid and match_id is None:
            match_id = mid

        gt = ev.get("game_time")
        if isinstance(gt, (int, float)):
            game_times.append(float(gt))

        bot_name = ev.get("bot")
        if not bot_name:
            continue

        b = bots.setdefault(bot_name, {
            "name": bot_name,
            "team": ev.get("team"),
            "kda": None, "gpm": None, "xpm": None,
            "net_worth": None, "last_hits": None,
            "decisions": [], "errors": [],
        })
        if b["team"] is None and ev.get("team"):
            b["team"] = ev["team"]

        kind = ev.get("kind")
        if kind == "error":
            b["errors"].append({
                "t": gt,
                "msg": ev.get("msg") or ev.get("message"),
                "trace": ev.get("trace"),
            })
        elif kind in (None, "match_start", "match_end", "mode_change"):
            continue
        else:
            b["decisions"].append({
                "t": gt,
                "kind": kind,
                "decision": ev.get("decision"),
                "candidates": ev.get("candidates"),
                "context": ev.get("context"),
            })

    duration = None
    if game_times:
        duration = round(max(game_times) - min(game_times), 2)

    return {
        "match_id": match_id,
        "duration_seconds": duration,
        "event_count": len(raw),
        "bots": bots,
    }


# --- replay merge ------------------------------------------------------------

def _is_truncated_replay(replay: dict) -> bool:
    """Heuristic: a Source 2 .dem without a CDemoFileInfo trailer has no
    match_id, no winner, and no hero names. The Go parser emits a warning
    line in that case. We don't want to overwrite botstate's fields with
    empty-string sentinels from such replays."""
    if not isinstance(replay, dict):
        return True
    if replay.get("match_id_dem") in (None, "", "0"):
        return True
    heroes = replay.get("heroes") or []
    # If no hero has a name, identity is gone.
    if not any(isinstance(h, dict) and h.get("hero") for h in heroes):
        return True
    return False


def _merge_replay(out: dict, replay: dict) -> None:
    """Replay parser is authoritative for combat/economy outcomes and for
    objective events (towers, roshan, barracks). It's the only source that
    sees the post-match truth, so it overwrites whatever botstate guessed.

    Schema mapping (Go dem-parser -> aegis normalized):
      match_id_dem  -> match_id
      duration      -> duration_seconds
      winner        -> winner   (only when in {radiant,dire})
      heroes[]      -> bots[]   (join key: (hero,team) — replay overrides
                                 botstate where present)
      objectives[]  -> objectives[]   (pass through as-is)
    """
    if not isinstance(replay, dict):
        return

    truncated = _is_truncated_replay(replay)

    # match_id: dem trailer wins ONLY if present (truncated replays leave it "").
    mid = replay.get("match_id_dem")
    if mid and (not out.get("match_id") or out.get("match_id") == "0"):
        out["match_id"] = str(mid)

    # duration: only overwrite when replay actually saw the match end.
    # The Go parser emits Duration=0 for truncated files, which would clobber
    # the (more honest) botstate-derived duration.
    dur = replay.get("duration")
    if isinstance(dur, (int, float)) and dur > 0:
        out["duration_seconds"] = float(dur)

    winner = replay.get("winner")
    if isinstance(winner, str) and winner in ("radiant", "dire"):
        out["winner"] = winner

    # Objectives: pass through. Empty list is fine (nothing to merge with).
    if isinstance(replay.get("objectives"), list):
        out["objectives"] = list(replay["objectives"])

    # Per-hero merge. Join key is (hero_name, team) per the spec — player_id
    # in the replay is a steam_id, NOT the botstate player_id, so we cannot
    # join on player_id.
    heroes = replay.get("heroes") or []
    by_key: dict = {}
    by_name: dict = {}
    by_slot: dict = {}
    for h in heroes:
        if not isinstance(h, dict):
            continue
        # Slot join: locally-recorded .dem replays carry NO hero names
        # (CDemoFileInfo PlayerInfo comes out empty), so the (hero,team) join
        # below never matches and the replay's good end-of-match economy would
        # be discarded, leaving the truncated botstate values. The replay's
        # heroes[] slot (0-4 Radiant, 5-9 Dire) is exactly the botstate
        # bot.player_id convention, so slot is the reliable fallback key.
        slot = h.get("slot")
        if slot is not None:
            by_slot[int(slot)] = h
        name = h.get("hero")
        if not name:
            continue
        team = h.get("team") or None
        by_key[(name, team)] = h
        # name-only fallback in case botstate has a team but the replay
        # entry's team string is empty (truncated replays can do this).
        by_name.setdefault(name, h)

    matched_heroes: set = set()  # ids() of replay-hero dicts merged into a botstate bot

    for bot in out["bots"]:
        bn = bot.get("name")
        # Prefer the (hero,team)/name join (CDN replays carry names); fall back
        # to the slot join (locally-recorded replays don't) via bot.player_id.
        h = None
        if bn:
            h = by_key.get((bn, bot.get("team"))) or by_name.get(bn)
        if h is None and bot.get("player_id") is not None:
            h = by_slot.get(int(bot["player_id"]))
        if h is None:
            continue
        matched_heroes.add(id(h))

        if bot.get("team") in (None, "") and h.get("team"):
            bot["team"] = h["team"]

        k = h.get("kills")
        d = h.get("deaths")
        a = h.get("assists")
        if k is not None and d is not None and a is not None:
            bot["kda"] = [int(k), int(d), int(a)]

        # Replay overrides botstate for these — ground truth at match end.
        # Skip zero-valued GPM/XPM from truncated replays so we don't blow
        # away a usable botstate-derived gpm with an empty replay reading.
        for src, dst in (("gpm", "gpm"),
                         ("xpm", "xpm"),
                         ("net_worth", "net_worth"),
                         ("last_hits", "last_hits"),
                         ("denies", "denies"),
                         ("level", "level")):
            v = h.get(src)
            if v is None:
                continue
            if truncated and src in ("gpm", "xpm") and v == 0:
                continue
            bot[dst] = int(v) if isinstance(v, (int, float)) else v

    # Append replay-only heroes (e.g. bots whose pick happened after the
    # botstate ingester died, or replay-only when ingester was offline).
    # Keep botstate-only bots too — they may have early-leaver data.
    for h in heroes:
        if not isinstance(h, dict) or id(h) in matched_heroes:
            continue
        name = h.get("hero")
        if not name:
            continue
        k = h.get("kills"); d = h.get("deaths"); a = h.get("assists")
        out["bots"].append({
            "name": name,
            "player_id": None,  # replay steam_id is not the botstate slot
            "team": h.get("team") or None,
            "kda": [int(k), int(d), int(a)] if k is not None and d is not None and a is not None else None,
            "gpm": h.get("gpm") if isinstance(h.get("gpm"), int) and h.get("gpm") > 0 else None,
            "xpm": h.get("xpm") if isinstance(h.get("xpm"), int) and h.get("xpm") > 0 else None,
            "net_worth": h.get("net_worth"),
            "last_hits": h.get("last_hits"),
            "denies": h.get("denies"),
            "level": h.get("level"),
            "decisions": [],
            "errors": [],
        })


# --- GSI merge ---------------------------------------------------------------

def _merge_gsi(out: dict, gsi_events: list) -> None:
    """GSI gives runtime state from a real Dota client. Under -dedicated this
    is always empty (no client). Kept for full-client debug runs."""
    if not gsi_events:
        return
    last = gsi_events[-1] if isinstance(gsi_events[-1], dict) else None
    if not last:
        return
    gsi_summary = {}
    m = last.get("map") if isinstance(last.get("map"), dict) else None
    if m:
        wt = m.get("win_team")
        if wt and out.get("winner") in (None, "unknown"):
            wt = wt.lower()
            if wt in ("radiant", "dire"):
                out["winner"] = wt
        gsi_summary["game_state"] = m.get("game_state")
        gsi_summary["clock_time"] = m.get("clock_time")
        gsi_summary["match_id"] = m.get("matchid")
    out["gsi_summary"] = gsi_summary


# --- replay auto-discovery ---------------------------------------------------

def _discover_replay_dem(
    botstate_path: Path,
    replays_dir: Path = DEFAULT_REPLAYS_DIR,
    window_s: int = AUTO_DISCOVER_WINDOW_S,
) -> Path | None:
    """Find an `auto-*.dem` in `replays_dir` whose mtime is within
    ±`window_s` of the botstate jsonl mtime. Returns the closest one, or
    None if no candidate fits.

    The heuristic is intentionally simple — dota writes one .dem per match
    via tv_autorecord, and our run_match.sh produces botstate jsonls in
    1:1 correspondence with those replays. Time-proximity is the only
    cross-reference we have until/unless run_match.sh stamps the dem path
    into a sidecar manifest.
    """
    if not botstate_path.exists() or not replays_dir.is_dir():
        return None
    bs_mtime = botstate_path.stat().st_mtime
    best: tuple[float, Path] | None = None
    for dem in replays_dir.glob("auto-*.dem"):
        try:
            dt = abs(dem.stat().st_mtime - bs_mtime)
        except OSError:
            continue
        if dt > window_s:
            continue
        if best is None or dt < best[0]:
            best = (dt, dem)
    return best[1] if best else None


def _run_dem_parser(
    dem_path: Path,
    out_path: Path,
    binary: Path = DEFAULT_DEM_PARSER,
) -> bool:
    """Invoke the Go dem-parser binary, writing JSON to `out_path`. Returns
    True on success. Errors go to stderr; we never crash the normalizer
    just because a replay was unreadable."""
    if not binary.is_file():
        sys.stderr.write(
            f"[normalize] dem-parser binary missing at {binary}; "
            f"skipping replay auto-discovery\n"
        )
        return False
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = subprocess.run(
            [str(binary), "--out", str(out_path), str(dem_path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=600,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        sys.stderr.write(f"[normalize] dem-parser invocation failed: {e}\n")
        return False
    if result.returncode != 0:
        sys.stderr.write(
            f"[normalize] dem-parser exit {result.returncode}: "
            f"{result.stderr.strip()[:400]}\n"
        )
        return False
    return out_path.exists()


# --- assembly ----------------------------------------------------------------

def autodiscover_replay(
    botstate_path: Path | None,
    output_dir: Path,
    replays_dir: Path = DEFAULT_REPLAYS_DIR,
    binary: Path = DEFAULT_DEM_PARSER,
) -> Path | None:
    """Convenience: if a .dem exists near the botstate jsonl in time, run
    the parser and return the path to the resulting JSON. `output_dir` is
    `matches/replay/`. The output filename is derived from the botstate
    jsonl stem (= match id from filename, not match_id from inside the file).
    Returns None if no candidate was found or if the parser failed.
    """
    if botstate_path is None:
        return None
    dem = _discover_replay_dem(botstate_path, replays_dir=replays_dir)
    if dem is None:
        return None
    out_path = output_dir / f"{botstate_path.stem}.json"
    sys.stderr.write(
        f"[normalize] auto-discovered replay {dem.name} for "
        f"{botstate_path.name}; parsing -> {out_path}\n"
    )
    if not _run_dem_parser(dem, out_path, binary=binary):
        return None
    return out_path


def normalize(
    botstate_path: Path | None = None,
    telemetry_path: Path | None = None,
    gsi_path: Path | None = None,
    replay_path: Path | None = None,
) -> dict:
    out = {
        "match_id": None,
        "duration_seconds": None,
        "winner": "unknown",
        "bots": [],
        "objectives": [],
        "botstate_frame_count": 0,
        "telemetry_event_count": 0,
        "data_sources": {
            "botstate": False,
            "telemetry": False,
            "gsi": False,
            "replay": False,
        },
        "gsi_summary": None,
    }

    # botstate is primary.
    if botstate_path is not None and botstate_path.exists():
        bs = _parse_botstate(botstate_path)
        out["match_id"] = bs["match_id"]
        out["duration_seconds"] = bs["duration_seconds"]
        out["botstate_frame_count"] = bs["frame_count"]
        out["data_sources"]["botstate"] = bs["frame_count"] > 0
        # Sort bots by player_id for stable output.
        sorted_keys = sorted(bs["bots"].keys(), key=lambda k: bs["bots"][k].get("player_id") or 0)
        out["bots"] = [bs["bots"][k] for k in sorted_keys]

    # Telemetry: if present (full-client mode), merge in decisions/errors
    # per bot. The botstate path doesn't surface bot Lua decisions.
    if telemetry_path is not None and telemetry_path.exists():
        tele = _parse_telemetry(telemetry_path)
        out["telemetry_event_count"] = tele["event_count"]
        if tele["event_count"] > 0:
            out["data_sources"]["telemetry"] = True
            # Match telemetry bots into out["bots"] by name; append new.
            by_name = {b.get("name"): b for b in out["bots"] if b.get("name")}
            for name, tb in tele["bots"].items():
                target = by_name.get(name)
                if target is None:
                    # Telemetry-only bot — append.
                    target = dict(tb)
                    out["bots"].append(target)
                    by_name[name] = target
                target["decisions"] = sorted(
                    list(target.get("decisions", [])) + list(tb.get("decisions", [])),
                    key=lambda d: (d.get("t") is None, d.get("t") or 0),
                )
                target["errors"] = sorted(
                    list(target.get("errors", [])) + list(tb.get("errors", [])),
                    key=lambda e: (e.get("t") is None, e.get("t") or 0),
                )
            # If botstate didn't fix match_id, telemetry might know.
            if not out["match_id"] and tele.get("match_id"):
                out["match_id"] = tele["match_id"]
            if out["duration_seconds"] is None and tele.get("duration_seconds") is not None:
                out["duration_seconds"] = tele["duration_seconds"]

    if replay_path is not None and replay_path.exists():
        try:
            replay = json.loads(replay_path.read_text())
            _merge_replay(out, replay)
            out["data_sources"]["replay"] = True
        except (json.JSONDecodeError, OSError) as e:
            sys.stderr.write(f"[normalize] replay merge failed: {e}\n")

    if gsi_path is not None and gsi_path.exists():
        try:
            gsi = _read_jsonl(gsi_path)
            _merge_gsi(out, gsi)
            if gsi:
                out["data_sources"]["gsi"] = True
        except OSError as e:
            sys.stderr.write(f"[normalize] gsi merge failed: {e}\n")

    # Final deterministic ordering — by name when known, else player_id.
    out["bots"].sort(key=lambda b: (
        b.get("name") is None, b.get("name") or "",
        b.get("player_id") if b.get("player_id") is not None else -1,
    ))

    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--botstate", type=Path, default=None,
                    help="matches/botstate/<match-id>.jsonl from "
                         "botworldstate_ingester.py (primary in v1.1)")
    ap.add_argument("--telemetry", type=Path, default=None,
                    help="optional matches/raw/<match-id>.jsonl from telemetry "
                         "sidecar (full-client mode only)")
    ap.add_argument("--gsi", type=Path, default=None,
                    help="optional matches/gsi/<match-id>.jsonl from GSI listener "
                         "(full-client mode only)")
    ap.add_argument("--replay", type=Path, default=None,
                    help="optional matches/replay/<match-id>.json from replay_parser.py. "
                         "If omitted, the normalizer auto-discovers an auto-*.dem in "
                         "--replays-dir within ±5 min of the botstate jsonl mtime and "
                         "runs dem-parser on the fly.")
    ap.add_argument("--replays-dir", type=Path, default=DEFAULT_REPLAYS_DIR,
                    help="directory of .dem replay files for auto-discovery "
                         f"(default {DEFAULT_REPLAYS_DIR})")
    ap.add_argument("--dem-parser-binary", type=Path, default=DEFAULT_DEM_PARSER,
                    help=f"path to the Go dem-parser binary (default {DEFAULT_DEM_PARSER})")
    ap.add_argument("--no-auto-replay", action="store_true",
                    help="disable replay auto-discovery (useful in tests)")
    ap.add_argument("--output", type=Path, default=None,
                    help="output JSON path; default matches/<match-id>.json "
                         "next to the input dir")
    args = ap.parse_args()

    if args.botstate is None and args.telemetry is None:
        sys.stderr.write(
            "[normalize] need at least --botstate or --telemetry; "
            "neither was provided\n"
        )
        sys.exit(2)

    for src in (args.botstate, args.telemetry):
        if src is not None and not src.exists():
            sys.stderr.write(f"[normalize] WARNING: input not found: {src}\n")

    # Replay auto-discovery: when --replay is not provided, try to find a
    # .dem near the botstate jsonl in time and parse it on the fly. Result
    # is written to matches/replay/<botstate-stem>.json so reruns are cached.
    replay_path = args.replay
    if replay_path is None and not args.no_auto_replay and args.botstate is not None:
        # matches/botstate/<stem>.jsonl -> matches/replay/<stem>.json
        replay_dir = args.botstate.parent.parent / "replay"
        replay_path = autodiscover_replay(
            args.botstate,
            output_dir=replay_dir,
            replays_dir=args.replays_dir,
            binary=args.dem_parser_binary,
        )

    result = normalize(args.botstate, args.telemetry, args.gsi, replay_path)

    out_path = args.output
    if out_path is None:
        mid = result.get("match_id")
        if not mid:
            stem_src = args.botstate or args.telemetry
            mid = stem_src.stem
        # matches/botstate/<id>.jsonl -> matches/<id>.json
        stem_src = args.botstate or args.telemetry
        out_path = stem_src.parent.parent / f"{mid}.json"

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    sys.stderr.write(f"[normalize] wrote {out_path}\n")


if __name__ == "__main__":
    main()
