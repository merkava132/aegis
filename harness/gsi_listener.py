#!/usr/bin/env python3
"""
Aegis Game State Integration (GSI) listener.

Receives POSTs from Dota 2's built-in GSI feed (configured by a cfg file
in <dota>/game/dota/cfg/gamestate_integration/) and appends every payload
as one JSON line to an output file. One listener process per match — the
launcher rotates the output path on each new match, so no multi-match
state lives in here.

GSI is Valve's first-party game-state feed. Unlike the Lua telemetry
sidecar (which receives whatever the bot scripts choose to emit), GSI
receives a structured snapshot of the running match: provider/map/player/
hero/abilities/items/buildings/draft blocks. The exact shape is dictated
by Valve and by which blocks are subscribed in the cfg.

Usage:
    gsi_listener.py --output matches/raw/<match-id>.gsi.jsonl --port 3000

Schema (schema-free at this layer — Valve dictates the body shape):
    {"t": <wall-clock iso>, "remote": "127.0.0.1:NNNN", "body": <parsed JSON>}

The cfg that registers this listener with Dota is at harness/gsi/aegis.cfg
and is symlinked into the Dota cfg tree by harness/install_gsi_cfg.sh.
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class _Handler(BaseHTTPRequestHandler):
    output_path: Path = None  # set by main
    write_lock = threading.Lock()
    event_count = 0

    def log_message(self, fmt, *args):
        return  # silence stderr spam; we have our own log

    def _respond(self, code: int, body: bytes = b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self._respond(200, b'{"ok":true}')
            return
        if self.path == "/stats":
            payload = json.dumps({"events": _Handler.event_count}).encode()
            self._respond(200, payload)
            return
        self._respond(404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            body = {"_raw": raw.decode("utf-8", errors="replace")}

        record = {
            "t": datetime.now(timezone.utc).isoformat(),
            "remote": f"{self.client_address[0]}:{self.client_address[1]}",
            "path": self.path,
            "body": body,
        }

        with _Handler.write_lock:
            with _Handler.output_path.open("a") as f:
                f.write(json.dumps(record, separators=(",", ":")))
                f.write("\n")
            _Handler.event_count += 1

        self._respond(200)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", required=True, type=Path,
                    help="JSONL file to append GSI payloads to (one match per file)")
    ap.add_argument("--port", default=3000, type=int)
    ap.add_argument("--bind", default="127.0.0.1",
                    help="Bind address — keep localhost; Dota's GSI client only "
                         "reliably reaches loopback URIs from a dedicated server")
    args = ap.parse_args()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    _Handler.output_path = args.output

    server = ThreadingHTTPServer((args.bind, args.port), _Handler)

    def shutdown(signum, _frame):
        sys.stderr.write(
            f"[gsi] caught {signum}; {_Handler.event_count} events written "
            f"to {args.output}\n"
        )
        server.shutdown()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    sys.stderr.write(
        f"[gsi] listening on {args.bind}:{args.port}, writing to {args.output}\n"
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
