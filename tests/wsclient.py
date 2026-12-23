"""A small WebSocket client (RFC 6455) in the standard library, enough for the Chrome DevTools Protocol on loopback.

Scope on purpose: ws:// only, loopback hosts only (the debugging port of a local browser), text messages, masked client
frames, fragmented server messages, ping/pong, close. No extensions (permessage-deflate is never offered, so a server
cannot compress), no TLS, no proxies. Nothing is downloaded at run time.

Nothing here puts message contents into an exception: callers send passwords through `send_text`.
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import struct
from urllib.parse import urlsplit

GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
MAX_MESSAGE = 32 * 1024 * 1024
MAX_HEADER = 16 * 1024

OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocketError(Exception):
    pass


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1(key.encode("ascii") + GUID).digest()).decode("ascii")


def encode_frame(opcode: int, payload: bytes, mask_key: bytes | None = None, fin: bool = True) -> bytes:
    """One client frame: always masked (RFC 6455 section 5.3)."""
    mask_key = os.urandom(4) if mask_key is None else mask_key
    head = bytearray([(0x80 if fin else 0) | opcode])
    n = len(payload)
    if n < 126:
        head.append(0x80 | n)
    elif n < 1 << 16:
        head.append(0x80 | 126)
        head += struct.pack(">H", n)
    else:
        head.append(0x80 | 127)
        head += struct.pack(">Q", n)
    head += mask_key
    # XOR the payload with the repeating 4-byte key (int arithmetic: fast enough for DevTools messages)
    if n:
        key = (mask_key * (n // 4 + 1))[:n]
        masked = (int.from_bytes(payload, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")
    else:
        masked = b""
    return bytes(head) + masked


class WebSocket:
    def __init__(self, url: str, timeout: float = 15.0):
        u = urlsplit(url)
        if u.scheme != "ws":
            raise WebSocketError("only ws:// URLs are supported")
        host = u.hostname or ""
        if host not in LOOPBACK:
            raise WebSocketError("refusing a WebSocket to a non-loopback host")
        port = u.port or 80
        path = (u.path or "/") + (("?" + u.query) if u.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._buf = b""
        self.closed = False
        try:
            self._handshake(host, port, path)
        except BaseException:
            self.sock.close()
            raise

    # ---- handshake -----------------------------------------------------
    def _handshake(self, host, port, path):
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        # no Origin header: DevTools rejects browser-style origins it was not told to allow
        req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode("ascii"))
        while b"\r\n\r\n" not in self._buf:
            if len(self._buf) > MAX_HEADER:
                raise WebSocketError("handshake response too large")
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketError("connection closed during the handshake")
            self._buf += chunk
        head, _, self._buf = self._buf.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        if len(lines[0].split()) < 2 or lines[0].split()[1] != "101":
            raise WebSocketError("the server did not accept the WebSocket upgrade (" + lines[0][:60] + ")")
        headers = {}
        for ln in lines[1:]:
            k, _, v = ln.partition(":")
            headers[k.strip().lower()] = v.strip()
        if headers.get("sec-websocket-accept") != accept_key(key):
            raise WebSocketError("bad Sec-WebSocket-Accept from the server")
        if headers.get("sec-websocket-extensions"):
            raise WebSocketError("the server enabled a WebSocket extension that was not requested")

    # ---- io ------------------------------------------------------------
    def _read(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                self.closed = True
                raise WebSocketError("connection closed by the server")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def send_text(self, text: str) -> None:
        self.sock.sendall(encode_frame(OP_TEXT, text.encode("utf-8")))

    def _frame(self):
        b1, b2 = self._read(2)
        fin, rsv, op = bool(b1 & 0x80), b1 & 0x70, b1 & 0x0F
        if rsv:
            raise WebSocketError("unexpected reserved bits (no extensions were negotiated)")
        if b2 & 0x80:
            raise WebSocketError("a server frame must not be masked")
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self._read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self._read(8))[0]
        if n > MAX_MESSAGE:
            raise WebSocketError("message too large")
        if op >= 8 and (n > 125 or not fin):
            raise WebSocketError("bad control frame")
        return fin, op, self._read(n)

    def recv(self) -> str:
        """The next complete text message (binary messages are returned decoded as UTF-8 too, DevTools sends text)."""
        parts, kind, total = [], None, 0
        while True:
            fin, op, data = self._frame()
            if op == OP_PING:
                self.sock.sendall(encode_frame(OP_PONG, data))
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                self.closed = True
                try:
                    self.sock.sendall(encode_frame(OP_CLOSE, data[:2]))
                except OSError:
                    pass
                raise WebSocketError("the server closed the connection")
            if op in (OP_TEXT, OP_BINARY):
                if kind is not None:
                    raise WebSocketError("a new message started before the last one ended")
                kind = op
            elif op == OP_CONT:
                if kind is None:
                    raise WebSocketError("continuation frame without a message")
            else:
                raise WebSocketError("unknown opcode")
            total += len(data)
            if total > MAX_MESSAGE:
                raise WebSocketError("message too large")
            parts.append(data)
            if fin:
                try:
                    return b"".join(parts).decode("utf-8")
                except UnicodeDecodeError:
                    raise WebSocketError("message is not valid UTF-8")

    def close(self) -> None:
        if not self.closed:
            try:
                self.sock.sendall(encode_frame(OP_CLOSE, struct.pack(">H", 1000)))
            except OSError:
                pass
            self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


def connect(url: str, timeout: float = 15.0) -> WebSocket:
    return WebSocket(url, timeout)
