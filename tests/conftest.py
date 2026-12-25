"""Shared pytest fixtures, including a real TCP RESP2 mini-Redis broker for multi-instance testing."""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from krikbuzz.app import create_app
from krikbuzz.config import Settings


class MiniRedisBroker:
    """Real TCP RESP2 subset server supporting PING, HELLO, CLIENT, PUBLISH, SUBSCRIBE,
    UNSUBSCRIBE, SET (NX/PX), GET, DEL, EVAL (sliding-window RL & lock renew/release).
    Lets real redis.asyncio clients verify multi-instance Pub/Sub over actual sockets.
    """

    def __init__(self) -> None:
        self._server: Optional[asyncio.base_events.Server] = None
        self.port: int = 0
        self._subs: Dict[str, Set[asyncio.StreamWriter]] = {}
        self._kv: Dict[str, Tuple[str, float]] = {}  # key -> (val, expires_at_mono_or_0)
        self._zsets: Dict[str, List[Tuple[float, str]]] = {}

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return f"redis://127.0.0.1:{self.port}/0"

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def _encode(self, val: Any) -> bytes:
        if val is None:
            return b"$-1\r\n"
        if isinstance(val, bool):
            return b"+OK\r\n" if val else b"$-1\r\n"
        if isinstance(val, int):
            return f":{val}\r\n".encode("utf-8")
        if isinstance(val, bytes):
            return f"${len(val)}\r\n".encode("utf-8") + val + b"\r\n"
        if isinstance(val, str):
            b = val.encode("utf-8")
            if val in ("OK", "PONG"):
                return f"+{val}\r\n".encode("utf-8")
            return f"${len(b)}\r\n".encode("utf-8") + b + b"\r\n"
        if isinstance(val, list):
            parts = [f"*{len(val)}\r\n".encode("utf-8")]
            for item in val:
                parts.append(self._encode(item))
            return b"".join(parts)
        b = str(val).encode("utf-8")
        return f"${len(b)}\r\n".encode("utf-8") + b + b"\r\n"

    def _encode_bulk(self, s: str) -> bytes:
        b = s.encode("utf-8")
        return f"${len(b)}\r\n".encode("utf-8") + b + b"\r\n"

    async def _read_cmd(self, reader: asyncio.StreamReader) -> Optional[List[str]]:
        line = await reader.readline()
        if not line:
            return None
        if line.startswith(b"*"):
            count = int(line[1:].strip())
            args = []
            for _ in range(count):
                h = await reader.readline()
                n = int(h[1:].strip())
                data = await reader.readexactly(n)
                await reader.readexactly(2)  # CRLF
                args.append(data.decode("utf-8"))
            return args
        return line.decode("utf-8").strip().split()

    def _get_kv(self, key: str) -> Optional[str]:
        entry = self._kv.get(key)
        if not entry:
            return None
        val, exp = entry
        if exp and time.monotonic() > exp:
            del self._kv[key]
            return None
        return val

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        my_chans: Set[str] = set()
        try:
            while True:
                args = await self._read_cmd(reader)
                if not args:
                    break
                cmd = args[0].upper()
                if cmd == "PING":
                    if my_chans:
                        writer.write(b"*2\r\n" + self._encode_bulk("pong") + self._encode_bulk(args[1] if len(args) > 1 else ""))
                    else:
                        writer.write(self._encode(args[1] if len(args) > 1 else "PONG"))
                elif cmd == "HELLO":
                    writer.write(b"-ERR unknown command 'HELLO'\r\n")
                elif cmd in ("CLIENT", "SELECT"):
                    writer.write(b"+OK\r\n")
                elif cmd == "QUIT":
                    writer.write(b"+OK\r\n")
                    await writer.drain()
                    break
                elif cmd == "SUBSCRIBE":
                    for i, ch in enumerate(args[1:], start=1):
                        self._subs.setdefault(ch, set()).add(writer)
                        my_chans.add(ch)
                        writer.write(b"*3\r\n" + self._encode_bulk("subscribe") + self._encode_bulk(ch) + self._encode(i))
                elif cmd == "UNSUBSCRIBE":
                    for ch in (args[1:] or list(my_chans)):
                        if ch in self._subs:
                            self._subs[ch].discard(writer)
                        my_chans.discard(ch)
                        writer.write(b"*3\r\n" + self._encode_bulk("unsubscribe") + self._encode_bulk(ch) + self._encode(len(my_chans)))
                elif cmd == "PUBLISH":
                    ch, payload = args[1], args[2]
                    sent = 0
                    for sub_w in list(self._subs.get(ch, ())):
                        try:
                            msg = b"*3\r\n" + self._encode_bulk("message") + self._encode_bulk(ch) + self._encode_bulk(payload)
                            sub_w.write(msg)
                            await sub_w.drain()
                            sent += 1
                        except Exception:
                            self._subs[ch].discard(sub_w)
                    writer.write(self._encode(sent))
                elif cmd == "SET":
                    key, val = args[1], args[2]
                    opts = [a.upper() for a in args[3:]]
                    nx = "NX" in opts
                    exp = 0.0
                    if "PX" in opts:
                        ms = int(args[3 + opts.index("PX") + 1])
                        exp = time.monotonic() + ms / 1000.0
                    if nx and self._get_kv(key) is not None:
                        writer.write(b"$-1\r\n")
                    else:
                        self._kv[key] = (val, exp)
                        writer.write(b"+OK\r\n")
                elif cmd == "GET":
                    writer.write(self._encode(self._get_kv(args[1])))
                elif cmd == "DEL":
                    removed = 1 if self._kv.pop(args[1], None) else 0
                    writer.write(self._encode(removed))
                elif cmd == "EVAL":
                    script = args[1]
                    numkeys = int(args[2])
                    keys = args[3 : 3 + numkeys]
                    argv = args[3 + numkeys :]
                    if "ZREMRANGEBYSCORE" in script:
                        zkey = keys[0]
                        now, window, limit, member = float(argv[0]), float(argv[1]), int(argv[2]), argv[3]
                        arr = [(ts, m) for ts, m in self._zsets.get(zkey, []) if ts > now - window]
                        if len(arr) >= limit:
                            self._zsets[zkey] = arr
                            writer.write(self._encode(0))
                        else:
                            arr.append((now, member))
                            self._zsets[zkey] = arr
                            writer.write(self._encode(1))
                    elif "PEXPIRE" in script:
                        key = keys[0]
                        if self._get_kv(key) == argv[0]:
                            self._kv[key] = (argv[0], time.monotonic() + int(argv[1]) / 1000.0)
                            writer.write(self._encode(1))
                        else:
                            writer.write(self._encode(0))
                    elif "DEL" in script:
                        key = keys[0]
                        if self._get_kv(key) == argv[0]:
                            del self._kv[key]
                            writer.write(self._encode(1))
                        else:
                            writer.write(self._encode(0))
                    else:
                        writer.write(b"-ERR unsupported script\r\n")
                else:
                    writer.write(b"-ERR unknown command\r\n")
                await writer.drain()
        except Exception:
            pass
        finally:
            for ch in my_chans:
                if ch in self._subs:
                    self._subs[ch].discard(writer)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


def make_settings(**overrides: Any) -> Settings:
    defaults = dict(
        db_path=":memory:",
        sim_autostart=False,
        sim_interval_seconds=2.3,
        env="test",
        instance_id="test-1",
        llm_provider="disabled",
        llm_key="",
    )
    defaults.update(overrides)
    return Settings(**defaults)


@pytest.fixture
def redis_broker():
    return MiniRedisBroker()
