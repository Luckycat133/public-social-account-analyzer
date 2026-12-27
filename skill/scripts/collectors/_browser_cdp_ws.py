"""CDP WebSocket client and browser error helpers for browser_backend."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import socket
import struct
import time
import urllib.parse
from typing import Any, Dict, List, Optional

class _WSClient:
    """无第三方依赖的 WebSocket 客户端，足够驱动 CDP（文本帧 + ping/pong + close）。"""

    def __init__(self, url: str, timeout: float = 15.0):
        self._url = url
        self._timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._buf = bytearray()
        self._closed = False

    # -- 握手 --
    def connect(self) -> None:
        import urllib.parse as up

        p = up.urlparse(self._url)
        host = p.hostname or "127.0.0.1"
        port = p.port or (443 if p.scheme == "wss" else 80)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw.settimeout(self._timeout)
        raw.connect((host, port))
        # 关键：CDP 握手**不**带 Origin 头（带 Origin 会被部分实现拒绝）
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        raw.sendall(req.encode("ascii"))
        # 读取响应头直到 \r\n\r\n
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = raw.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket 握手未收到响应")
            header += chunk
            if len(header) > 65536:
                raise RuntimeError("WebSocket 握手响应过长")
        status_line = header.split(b"\r\n", 1)[0].decode("ascii", "replace")
        if "101" not in status_line:
            raise RuntimeError(f"WebSocket 握手失败: {status_line}")
        self._sock = raw

    def set_timeout(self, timeout: float) -> None:
        self._timeout = timeout
        if self._sock is not None:
            self._sock.settimeout(timeout)

    # -- 帧收发 --
    def _read_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket 连接在读帧时断开")
            self._buf += chunk
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        assert self._sock is not None
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray()
        header.append(0x80 | opcode)  # FIN + opcode（文本=1）
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += length.to_bytes(2, "big")
        else:
            header.append(0x80 | 127)
            header += length.to_bytes(8, "big")
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(bytes(header) + mask + masked)

    def _read_frame(self) -> tuple:
        assert self._sock is not None
        b0, b1 = self._read_exact(2)
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack(">H", self._read_exact(2))
        elif length == 127:
            (length,) = struct.unpack(">Q", self._read_exact(8))
        payload = self._read_exact(length)
        if masked:
            _ = self._read_exact(4)  # 服务端不应掩码，忽略以防万一
        return fin, opcode, payload

    def send_text(self, text: str) -> None:
        self._send_frame(text.encode("utf-8"), opcode=0x1)

    MAX_WS_MESSAGE_BYTES = 16 * 1024 * 1024

    def recv_message(self) -> Optional[dict]:
        """读取一个完整文本消息（处理分片 / ping / pong / close）。返回解析后的 dict 或 None。"""
        assert self._sock is not None
        fragments: list = []
        frag_op: Optional[int] = None
        frag_bytes = 0
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == 0x8:  # close
                self._closed = True
                return None
            if opcode == 0x9:  # ping -> pong (RFC 6455 §5.4: allowed mid-fragmentation)
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x0:  # 续帧
                if frag_op is None:
                    return None
                if frag_bytes + len(payload) > self.MAX_WS_MESSAGE_BYTES:
                    return None
                fragments.append(payload)
                frag_bytes += len(payload)
                if fin:
                    effective_opcode = frag_op
                    data = b"".join(fragments)
                    fragments.clear()
                    frag_op = None
                    frag_bytes = 0
                    if effective_opcode not in (0x1, 0x2):
                        return None
                    try:
                        return json.loads(data.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        return None
                continue
            if opcode in (0x1, 0x2):  # 0x1 文本 / 0x2 二进制
                if frag_op is not None:
                    return None
                if len(payload) > self.MAX_WS_MESSAGE_BYTES:
                    return None
                if not fin:
                    frag_op = opcode
                    fragments = [payload]
                    frag_bytes = len(payload)
                    continue
                fragments.clear()
                frag_op = None
                frag_bytes = 0
                data = payload
                try:
                    return json.loads(data.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return None
            return None

    def close(self) -> None:
        if self._sock is None:
            return
        try:
            self._send_frame(b"", opcode=0x8)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass
        self._sock = None


_CLEANUP_DIAGNOSTIC_CODES = frozenset({
    "WEBSOCKET_CLOSE_FAILED",
    "PROCESS_KILL_FAILED",
    "PROCESS_REAP_FAILED",
    "PROFILE_REMOVE_FAILED",
})


def _sanitize_cleanup_diagnostics(values: Any) -> tuple[str, ...]:
    """Keep only fixed lifecycle codes; never carry paths or external text."""
    if not isinstance(values, (list, tuple, set, frozenset)):
        return ()
    safe: list[str] = []
    for code in values:
        if (
            isinstance(code, str)
            and code in _CLEANUP_DIAGNOSTIC_CODES
            and code not in safe
        ):
            safe.append(code)
    return tuple(safe)


class BrowserError(Exception):
    """浏览器后端自身的错误（区别于平台返回的业务码）。"""

    def __init__(
        self,
        message: str,
        *,
        diagnostic_code: Optional[str] = None,
        cleanup_diagnostics: tuple[str, ...] = (),
        is_cleanup_failure: bool = False,
    ):
        super().__init__(message)
        self.diagnostic_code = diagnostic_code
        self.cleanup_diagnostics = _sanitize_cleanup_diagnostics(
            cleanup_diagnostics
        )
        self.is_cleanup_failure = is_cleanup_failure
