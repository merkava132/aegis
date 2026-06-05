#!/usr/bin/env python3
"""
Aegis botworldstate ingester (v1.1 substrate).

Connects to Dota 2's `-botworldstatetosocket_radiant` and `-botworldstatetosocket_dire`
TCP sockets, parses the framed `CMsgBotWorldState` protobuf stream from each, and
appends one JSON line per frame to a single per-match JSONL file.

Replaces the v0 `telemetry_sidecar.py` + `gsi_listener.py` data plane: in dedicated
mode Dota does not initialize client SteamAPI (so `CreateHTTPRequest` returns nil)
nor the GSI client (client-only), but `-dedicated` *does* still load bot Lua and
emit the bot-world-state protobuf — see `memory/KNOWN_FAILURES.md` for the probe.

Wire format (validated by /tmp/aegis_probe on 2026-05-30):
    repeated [ uint32_le length-prefix | CMsgBotWorldState bytes ]

Typical frame is ~59 KB, ~117 units / 10 players, every Nth tick where N is set
by `-botworldstatetosocket_frames` on the dota launch line.

Usage:
    botworldstate_ingester.py --output matches/botstate/<match-id>.jsonl \\
        [--radiant-port 12120] [--dire-port 12121] [--bind 127.0.0.1] \\
        [--connect-timeout 60] [--idle-timeout 30]

Output (one record per frame):
    {"t": <wall iso>, "team": "radiant"|"dire", "body": <MessageToDict>}

On SIGINT / SIGTERM: stop both readers, log totals + last `dota_time` per team,
exit clean. Designed to be SIGTERMed by `run_match.sh` at match end.

Design notes:
    * stdlib + vendored protobuf modules (harness/botstate_protos/) — no
      external runtime deps beyond `google.protobuf` itself.
    * Forces the pure-python protobuf backend (`PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION=python`).
      Without this, the C++ backend rejects descriptors compiled by `protoc` >= 4
      with "Couldn't build proto file" on protobuf 7.x. Probe verified pure-py works.
    * One thread per socket. Writes go through a single lock so the JSONL stays
      well-formed under concurrent appends.
    * Reconnects? No. If the dota process drops the socket we exit on EOF;
      `run_match.sh` owns lifecycle. (Probe note: socket survives reconnects
      from a *new* client; we never reconnect.)
"""
from __future__ import annotations

# Force pure-python protobuf backend BEFORE importing google.protobuf.
# See module docstring; without this protobuf 7.x with `protoc>=4`-compiled
# descriptors errors at import time.
import os
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")

import argparse
import json
import signal
import socket
import struct
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

# Vendor the bundled .pb2 modules. We do this with a sys.path insert rather
# than a package import so the file remains runnable directly (no need for
# `python -m harness.botworldstate_ingester`).
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE / "botstate_protos"))
import dota_gcmessages_common_bot_script_pb2 as pb2  # noqa: E402
from google.protobuf.json_format import MessageToDict  # noqa: E402


# --- IO helpers --------------------------------------------------------------

_LENGTH_STRUCT = struct.Struct("<I")  # little-endian uint32, validated by probe

# Empirically dota's botworldstate frames climb from ~60 KB early game to
# 300+ KB by ~5 min game-time (more units / damage_events / ability_events).
# At host_timescale=2 with frames=5, that's ~6 frames/sec/team produced on
# average; bursts hit harder. The default Linux SO_RCVBUF (rmem_default
# = 212992 bytes on this host) can only hold ~one large frame at a time;
# if our parse+write path stalls for even one frame, the kernel start
# dropping ACKs and dota's writer (set non-blocking under
# -botworldstatesocket_threaded) does a partial send. Bump to ~16 MB —
# kernel will silently clamp to rmem_max if smaller, see note below.
_DESIRED_SO_RCVBUF = 16 * 1024 * 1024


def _recv_exact(sock: socket.socket, n: int, stop_event: threading.Event,
                ring: "RingBuffer | None" = None) -> bytes | None:
    """Read exactly n bytes from sock. Return:
      - bytes (length == n) on success
      - None on EOF or socket error or when stop_event fires mid-read

    `socket.timeout` is treated as a transient — we keep trying *with the
    partial buffer preserved* until we have n bytes. This is the critical
    invariant for the length-prefixed protocol: a partial-read on the 4-byte
    length header MUST resume mid-header, not start over, or every subsequent
    frame boundary will be off-by-N and the next length read will look like
    garbage (`bogus frame length 3087008176` etc.).

    If `ring` is given, every chunk read from the wire is also appended to
    the ring buffer so we can dump the last N bytes of raw stream context
    when a parse failure happens.
    """
    buf = bytearray()
    while len(buf) < n:
        if stop_event.is_set():
            return None
        try:
            chunk = sock.recv(n - len(buf))
        except socket.timeout:
            continue  # keep the partial buf, try again
        except OSError:
            return None
        if not chunk:
            return None  # EOF
        if ring is not None:
            ring.write(chunk)
        buf.extend(chunk)
    return bytes(buf)


class RingBuffer:
    """Fixed-size circular byte buffer. Stores the last N bytes written and
    can dump them in stream-order. Used for forensic crash dumps — we want
    to see the actual on-wire bytes preceding a parse failure to tell apart
    "we mis-framed somewhere" vs "the producer corrupted a frame".

    Not thread-safe — call from a single team's reader thread.
    """

    __slots__ = ("_buf", "_pos", "_full", "_size", "_total")

    def __init__(self, size: int = 512 * 1024):
        self._size = size
        self._buf = bytearray(size)
        self._pos = 0
        self._full = False
        self._total = 0  # cumulative bytes ever written

    def write(self, data: bytes) -> None:
        self._total += len(data)
        n = len(data)
        if n >= self._size:
            # Just keep the last `_size` bytes of `data`.
            self._buf[:] = data[-self._size:]
            self._pos = 0
            self._full = True
            return
        end = self._pos + n
        if end <= self._size:
            self._buf[self._pos:end] = data
            self._pos = end % self._size
            if end == self._size:
                self._full = True
                self._pos = 0
        else:
            first = self._size - self._pos
            self._buf[self._pos:] = data[:first]
            self._buf[: n - first] = data[first:]
            self._pos = n - first
            self._full = True

    def snapshot(self) -> bytes:
        if not self._full:
            return bytes(self._buf[: self._pos])
        return bytes(self._buf[self._pos:]) + bytes(self._buf[: self._pos])

    @property
    def total(self) -> int:
        return self._total


class FramedStream:
    """A pull-style byte reader that wraps a TCP socket and supports an
    in-memory "putback" prefix. Used by the team reader so the resync
    path can stash unconsumed bytes (from a look-ahead during a parse
    failure) and have them transparently consumed by subsequent reads.
    """

    def __init__(self, sock: socket.socket, ring: "RingBuffer",
                 stop_event: threading.Event):
        self._sock = sock
        self._ring = ring
        self._stop = stop_event
        self._pending = bytearray()

    def putback(self, data: bytes) -> None:
        # New putback bytes go to the FRONT of the queue (they were
        # peeked from the wire AHEAD of anything else still to be read).
        if not data:
            return
        new_pending = bytearray(data)
        new_pending.extend(self._pending)
        self._pending = new_pending

    def read_exact(self, n: int) -> bytes | None:
        """Read exactly n bytes; pull from pending first, then socket."""
        if n <= 0:
            return b""
        out = bytearray()
        # Drain pending first.
        if self._pending:
            take = min(n, len(self._pending))
            out.extend(self._pending[:take])
            del self._pending[:take]
        while len(out) < n:
            if self._stop.is_set():
                return None
            try:
                chunk = self._sock.recv(n - len(out))
            except socket.timeout:
                continue
            except OSError:
                return None
            if not chunk:
                return None
            self._ring.write(chunk)
            out.extend(chunk)
        return bytes(out)

    def peek_more(self, n: int, timeout: float = 1.0) -> bytes:
        """Best-effort read up to n bytes off the wire. Used for forensic
        look-ahead during a resync — bytes here go straight into pending
        so a subsequent read_exact will see them.
        """
        old = self._sock.gettimeout()
        try:
            self._sock.settimeout(timeout)
            try:
                data = self._sock.recv(n)
            except (socket.timeout, OSError):
                data = b""
        finally:
            try:
                self._sock.settimeout(old)
            except OSError:
                pass
        if data:
            self._ring.write(data)
            self._pending.extend(data)
        return data


def _set_rcvbuf(sock: socket.socket, want: int) -> int:
    """Best-effort bump SO_RCVBUF. Returns the actual size the kernel granted.

    The kernel doubles the requested value for bookkeeping then clamps to
    rmem_max, so the returned value is typically 2 * min(want, rmem_max).
    On modern Linux, /proc/sys/net/core/rmem_max defaults to ~208 KB. If
    that's the case here we'll log a hint — the caller may want to bump it
    via `sysctl -w net.core.rmem_max=...` for production use.
    """
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, want)
    except OSError:
        pass
    try:
        return sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
    except OSError:
        return -1


# --- per-team reader ---------------------------------------------------------

class TeamReader(threading.Thread):
    """Reads framed CMsgBotWorldState frames from a single dota socket.

    All decoded frames are pushed through `writer.write(team, body_dict, dota_time)`.
    """

    def __init__(
        self,
        team: str,
        host: str,
        port: int,
        writer: "JsonlWriter",
        stop_event: threading.Event,
        connect_timeout: float,
        idle_timeout: float,
        debug_dir: Path | None = None,
    ):
        super().__init__(name=f"reader-{team}", daemon=True)
        self.team = team
        self.host = host
        self.port = port
        self.writer = writer
        self.stop_event = stop_event
        self.connect_timeout = connect_timeout
        self.idle_timeout = idle_timeout
        self.debug_dir = debug_dir
        self.frames = 0
        self.bytes_read = 0
        self.last_dota_time: float | None = None
        self.last_game_time: float | None = None
        self.connect_error: str | None = None
        self.exit_reason = "not-started"
        # Circular buffer of the last 1 MB of raw stream bytes — costs <1 MB
        # of RAM per team and gives us the actual on-wire context preceding
        # any crash. We dump it next to the JSONL when ParseFromString fails.
        self.ring = RingBuffer(1024 * 1024)
        # Resync bookkeeping. dota's writer mis-frames an occasional frame at
        # very high frame size (observed around game_time=270s) — we tolerate
        # a few of these per stream by scanning forward for the next valid
        # frame boundary. If too many fail in a row, give up.
        self.parse_failures = 0
        self.partial_frames = 0
        self.resyncs = 0
        # dota's broken zone (~game_time 240s onward) can produce a long
        # stretch of truncated frames; we want to keep trying for a while
        # rather than bail at the first hiccup.
        self.max_consecutive_failures = 50

    def _connect(self) -> socket.socket | None:
        deadline = time.time() + self.connect_timeout
        last_err = None
        while time.time() < deadline and not self.stop_event.is_set():
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.settimeout(2.0)
                s.connect((self.host, self.port))
                # Once connected, idle_timeout governs how long we wait between
                # frames before declaring the stream dead.
                s.settimeout(self.idle_timeout)
                # Bump receive buffer BEFORE first read so dota's writer has
                # somewhere to dump bursty 300 KB frames while we're busy
                # encoding the previous one to JSON. See _set_rcvbuf docstring
                # — the kernel may clamp this; we log the effective size.
                granted = _set_rcvbuf(s, _DESIRED_SO_RCVBUF)
                sys.stderr.write(
                    f"[ingester:{self.team}] SO_RCVBUF: wanted={_DESIRED_SO_RCVBUF} "
                    f"granted={granted}\n"
                )
                return s
            except OSError as e:
                last_err = e
                try:
                    s.close()  # type: ignore[has-type]
                except Exception:
                    pass
                time.sleep(0.5)
        self.connect_error = f"connect to {self.host}:{self.port} failed: {last_err}"
        return None

    def _dump_failure(self, label: str, length: int, payload: bytes,
                      tail: bytes, exc: Exception) -> None:
        """Persist a small diagnostic blob next to the JSONL so the next
        debug pass can inspect the actual on-wire bytes. We keep these
        small (head/tail of payload + the bytes immediately after + a
        snapshot of the recent stream from the ring buffer).
        """
        if self.debug_dir is None:
            return
        try:
            blob_path = self.debug_dir / (
                f"fail-{self.team}-f{self.frames + 1}-{label}.bin"
            )
            with blob_path.open("wb") as fh:
                fh.write(
                    f"# team={self.team} frame={self.frames + 1} "
                    f"declared_length={length} actual_payload={len(payload)} "
                    f"error={exc!r}\n".encode("utf-8")
                )
                fh.write(b"# --- payload head (first 256 bytes) ---\n")
                fh.write(payload[:256])
                fh.write(b"\n# --- payload tail (last 64 bytes) ---\n")
                fh.write(payload[-64:])
                fh.write(b"\n# --- next-up bytes peeked from stream (up to 64) ---\n")
                fh.write(tail)
                fh.write(b"\n")
            # Separate file for the raw stream ring snapshot — usually 1 MB
            # so don't muddle it into the human-readable text blob above.
            ring_path = self.debug_dir / (
                f"fail-{self.team}-f{self.frames + 1}-{label}.ring"
            )
            snap = self.ring.snapshot()
            with ring_path.open("wb") as fh:
                fh.write(snap)
            sys.stderr.write(
                f"[ingester:{self.team}] wrote failure dump to {blob_path} "
                f"and ring snapshot ({len(snap)} bytes, total_recv={self.ring.total}) "
                f"to {ring_path}\n"
            )
        except Exception as e:
            sys.stderr.write(
                f"[ingester:{self.team}] failed to write failure dump: {e}\n"
            )

    def run(self) -> None:
        sock = self._connect()
        if sock is None:
            self.exit_reason = "connect-failed"
            sys.stderr.write(f"[ingester:{self.team}] {self.connect_error}\n")
            return
        sys.stderr.write(f"[ingester:{self.team}] connected to {self.host}:{self.port}\n")
        stream = FramedStream(sock, self.ring, self.stop_event)
        consecutive_failures = 0
        try:
            while not self.stop_event.is_set():
                hdr = stream.read_exact(4)
                if hdr is None:
                    self.exit_reason = "eof-or-stop"
                    break
                (length,) = _LENGTH_STRUCT.unpack(hdr)
                if length == 0 or length > 50_000_000:
                    sys.stderr.write(
                        f"[ingester:{self.team}] bogus frame length {length} "
                        f"after {self.frames} frames / {self.bytes_read} bytes\n"
                    )
                    self._dump_failure(
                        "bad-length", length, hdr,
                        b"", RuntimeError("bad-length"),
                    )
                    # Try to recover by scanning forward for a valid frame.
                    if not self._try_resync(stream, b"", reason="bad-length"):
                        self.exit_reason = f"bad-length:{length}"
                        break
                    consecutive_failures += 1
                    if consecutive_failures > self.max_consecutive_failures:
                        self.exit_reason = "too-many-consecutive-failures"
                        break
                    continue
                payload = stream.read_exact(length)
                if payload is None:
                    self.exit_reason = "eof-mid-frame"
                    break
                self.bytes_read += 4 + length
                msg = pb2.CMsgBotWorldState()
                partial = False
                parse_err: Exception | None = None
                try:
                    # MergeFromString populates fields as it parses; even when
                    # the bytes are truncated or contain unknown wire types
                    # part-way through, the message object retains everything
                    # parsed so far. We exploit this to extract partial data
                    # from frames dota mis-framed (~64 KB clamp around
                    # game_time=270s+; see KNOWN_FAILURES.md). team_id /
                    # game_time / dota_time / game_state / players are all
                    # at low field numbers (1..10) and serialised first, so
                    # they survive almost every truncation.
                    msg.MergeFromString(payload)
                except Exception as e:
                    parse_err = e
                    partial = True
                # Sanity-check: did we even get game_time? If not, the bytes
                # were so corrupt that the message is empty / useless.
                gt = msg.game_time if msg.HasField("game_time") else None
                dt = msg.dota_time if msg.HasField("dota_time") else None
                if gt is None:
                    sys.stderr.write(
                        f"[ingester:{self.team}] frame at offset {self.bytes_read} "
                        f"yielded no game_time (declared_length={length}, "
                        f"err={parse_err!r}); attempting resync\n"
                    )
                    self.parse_failures += 1
                    # Throttle: only dump the first 3 forensic blobs per team.
                    if self.parse_failures <= 3:
                        self._dump_failure("noparse", length, payload, b"",
                                           parse_err or RuntimeError("empty-message"))
                    if not self._try_resync(stream, payload, reason="noparse"):
                        self.exit_reason = (
                            f"resync-failed:{parse_err}" if parse_err
                            else "resync-failed:empty-message"
                        )
                        break
                    consecutive_failures += 1
                    if consecutive_failures > self.max_consecutive_failures:
                        self.exit_reason = "too-many-consecutive-failures"
                        break
                    continue
                if partial:
                    # We got useful fields but the parse didn't run to
                    # completion. Log + dump the first few so we can study
                    # the truncation pattern offline; otherwise stay quiet.
                    self.parse_failures += 1
                    if self.parse_failures <= 3:
                        sys.stderr.write(
                            f"[ingester:{self.team}] partial parse OK at "
                            f"frame #{self.frames + 1} (length={length}, "
                            f"game_time={gt:.2f}, err={parse_err!r}); "
                            f"continuing\n"
                        )
                        self._dump_failure("partial", length, payload, b"",
                                           parse_err or RuntimeError("partial"))
                    # Empirically (run 20260531T044139Z et al.) when dota
                    # mis-frames a late-game frame, EVERY subsequent frame
                    # in that stream tends to also be mis-framed. The bytes
                    # immediately after the truncated frame are not a clean
                    # length prefix. We need to scan forward for the next
                    # valid `[len][08 0x 15 ...]` boundary — both within the
                    # bytes we just consumed (where the inner frame-start
                    # is usually visible near offset 65536) and into the
                    # next few frames' worth of look-ahead. v2 of this
                    # ingester (which always did this scan after parse
                    # failure but never extracted partial data) reached
                    # game_time=329s; partial + resync gives us BOTH the
                    # last-known stats from the broken frames AND maximum
                    # forward progress.
                    self._try_resync(stream, payload, reason="partial")
                # Successful parse — reset the consecutive-failure counter.
                consecutive_failures = 0
                body = MessageToDict(
                    msg,
                    preserving_proto_field_name=True,
                    use_integers_for_enums=True,
                )
                if isinstance(dt, (int, float)):
                    self.last_dota_time = float(dt)
                if isinstance(gt, (int, float)):
                    self.last_game_time = float(gt)
                self.frames += 1
                if partial:
                    self.partial_frames += 1
                    body["_partial"] = True
                self.writer.write(self.team, body)
            else:
                self.exit_reason = "stop-requested"
        finally:
            try:
                sock.close()
            except Exception:
                pass
            sys.stderr.write(
                f"[ingester:{self.team}] exit ({self.exit_reason}): "
                f"frames={self.frames} partial={self.partial_frames} "
                f"bytes={self.bytes_read} "
                f"parse_failures={self.parse_failures} resyncs={self.resyncs} "
                f"last_dota_time={self.last_dota_time} "
                f"last_game_time={self.last_game_time}\n"
            )

    # ------------------------------------------------------------------
    # Resync helpers
    # ------------------------------------------------------------------

    def _try_resync(self, stream: "FramedStream", failed_payload: bytes,
                    reason: str) -> bool:
        """Look for the next valid frame boundary in `failed_payload` plus a
        few KB of look-ahead from the wire. If found, splice the stream so
        the next `stream.read_exact(4)` sees the new boundary's length
        prefix. Returns True on success.

        Detection: a CMsgBotWorldState frame always starts with
            08 02 15 <gt_f32> 1d <dt_f32> 20 <game_state_varint> ...
        where:
            * `08` = field 1 (team_id), wire VARINT
            * `02` (or `03`) = team_id value
            * `15` = field 2 (game_time), wire I32 (fixed32 float)
            * `1d` = field 3 (dota_time), wire I32 (fixed32 float)
            * `20` = field 4 (game_state), wire VARINT
        The 4-byte length prefix sits immediately before this signature.
        We validate the candidate length is sane (1 KB .. 5 MB) and the
        floats are plausible (game_time -300..7200, dota_time -180..7200)
        before declaring a hit.
        """
        # Snapshot anything already in pending, then pull additional
        # look-ahead off the wire. We rebuild pending below from haystack
        # so we must include both halves in the search space.
        already_pending = bytes(stream._pending)  # type: ignore[attr-defined]
        stream._pending = bytearray()              # type: ignore[attr-defined]
        # 128 KB look-ahead is enough to span an entire late-game frame plus
        # the next length prefix. peek_more will (re-)stash these into pending.
        look_more = stream.peek_more(128 * 1024)
        haystack = failed_payload + already_pending + look_more
        offset = self._find_frame_boundary(haystack)
        if offset is None:
            sys.stderr.write(
                f"[ingester:{self.team}] resync ({reason}) failed: no valid "
                f"frame boundary in {len(haystack)} bytes of look-ahead\n"
            )
            # Leave whatever was in pending so we don't lose unread bytes.
            stream._pending = bytearray(haystack)  # type: ignore[attr-defined]
            return False
        # haystack[offset:] is the next frame's length prefix + body start.
        # Replace pending with that suffix so the next read_exact(4) lands
        # right on the new length prefix.
        stream._pending = bytearray(haystack[offset:])  # type: ignore[attr-defined]
        self.resyncs += 1
        sys.stderr.write(
            f"[ingester:{self.team}] resync ({reason}): skipped "
            f"{offset} bytes, next frame boundary identified\n"
        )
        return True

    @staticmethod
    def _find_frame_boundary(data: bytes) -> int | None:
        """Scan `data` for a plausible (length_prefix + frame_start) pair.
        Returns the offset of the length prefix (i.e., 4 bytes BEFORE the
        signature), or None if not found.

        Conservative: we require a fully-validated length-prefix value AND
        plausible game_time/dota_time floats so we don't false-positive on
        random bytes that happen to share the first marker.
        """
        n = len(data)
        if n < 16:
            return None
        # The frame signature is `08 02 15` or `08 03 15` (team_id=2 or 3,
        # then field 2 tag for game_time I32). We never see other team ids
        # on this stream, so requiring 2/3 cuts down false positives a lot.
        i = 0
        while i < n - 16:
            # Find next 0x08
            j = data.find(b"\x08", i)
            if j < 0 or j + 16 > n:
                return None
            i = j + 1
            if data[j + 1] not in (0x02, 0x03):
                continue
            if data[j + 2] != 0x15:
                continue
            if data[j + 7] != 0x1d:
                continue
            # game_time at j+3..j+7, dota_time at j+8..j+12
            try:
                gt = struct.unpack_from("<f", data, j + 3)[0]
                dt = struct.unpack_from("<f", data, j + 8)[0]
            except struct.error:
                continue
            if not (-300.0 <= gt <= 7200.0):
                continue
            if not (-180.0 <= dt <= 7200.0):
                continue
            # Need 4 bytes BEFORE for the length prefix.
            if j < 4:
                continue
            length = struct.unpack_from("<I", data, j - 4)[0]
            if not (1024 <= length <= 5_000_000):
                continue
            return j - 4
        return None


# --- JSONL writer ------------------------------------------------------------

class JsonlWriter:
    """Single-file, thread-safe JSONL append. One line per protobuf frame."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        # Open in append-binary to ensure atomic flushes don't reorder lines
        # under concurrent writes from both team threads.
        self._fh = self.path.open("ab", buffering=0)
        self.total = 0

    def write(self, team: str, body: dict) -> None:
        record = {
            "t": datetime.now(timezone.utc).isoformat(),
            "team": team,
            "body": body,
        }
        line = json.dumps(record, separators=(",", ":"), default=_json_default).encode("utf-8")
        with self._lock:
            self._fh.write(line)
            self._fh.write(b"\n")
            self.total += 1

    def close(self) -> None:
        with self._lock:
            try:
                self._fh.flush()
            finally:
                self._fh.close()


def _json_default(o):
    # MessageToDict produces strings for int64 by default (which is fine), but
    # bytes fields come through as base64-decoded `bytes`. Convert to hex so
    # downstream JSON readers don't blow up.
    if isinstance(o, (bytes, bytearray)):
        return o.hex()
    raise TypeError(f"not JSON-serialisable: {type(o)}")


# --- main --------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--output", required=True, type=Path,
                    help="JSONL file to append protobuf frames to (one match per file)")
    ap.add_argument("--radiant-port", default=12120, type=int)
    ap.add_argument("--dire-port", default=12121, type=int)
    ap.add_argument("--bind", default="127.0.0.1",
                    help="Host to connect to — dota binds the botworldstate "
                         "socket on 0.0.0.0 but we always talk to it via loopback")
    ap.add_argument("--connect-timeout", default=120.0, type=float,
                    help="Seconds to wait for the dota socket to accept us "
                         "(boot can take 50-90s in dedicated mode)")
    ap.add_argument("--idle-timeout", default=30.0, type=float,
                    help="Seconds of socket silence before declaring the stream "
                         "dead. Keep large — practice modes pause during draft.")
    args = ap.parse_args()

    writer = JsonlWriter(args.output)
    stop_event = threading.Event()

    # Drop diagnostic blobs alongside the JSONL when we crash mid-stream.
    # Cheap (<1 KB per failure) and lets the next debug pass diff actual
    # wire bytes against a known-good frame head.
    debug_dir = args.output.parent / "debug" / args.output.stem
    debug_dir.mkdir(parents=True, exist_ok=True)

    readers = [
        TeamReader("radiant", args.bind, args.radiant_port, writer, stop_event,
                   args.connect_timeout, args.idle_timeout, debug_dir),
        TeamReader("dire",    args.bind, args.dire_port,    writer, stop_event,
                   args.connect_timeout, args.idle_timeout, debug_dir),
    ]

    def shutdown(signum, _frame):
        sys.stderr.write(f"[ingester] caught signal {signum}; stopping readers\n")
        stop_event.set()

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    sys.stderr.write(
        f"[ingester] writing to {args.output} "
        f"(radiant={args.radiant_port}, dire={args.dire_port})\n"
    )
    for r in readers:
        r.start()

    # Wait for either signal or both readers exiting on their own.
    while not stop_event.is_set():
        alive = [r for r in readers if r.is_alive()]
        if not alive:
            sys.stderr.write("[ingester] both readers exited on their own\n")
            break
        time.sleep(0.5)

    stop_event.set()
    for r in readers:
        r.join(timeout=5.0)

    writer.close()

    total = sum(r.frames for r in readers)
    sys.stderr.write(
        f"[ingester] done: frames_total={total} "
        f"radiant_frames={readers[0].frames} dire_frames={readers[1].frames} "
        f"radiant_last_dota_time={readers[0].last_dota_time} "
        f"dire_last_dota_time={readers[1].last_dota_time} "
        f"output={args.output}\n"
    )
    # Exit 0 if we wrote anything; 1 if we never got connected to either side.
    if total == 0 and all(r.exit_reason == "connect-failed" for r in readers):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
