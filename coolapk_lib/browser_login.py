"""Zero-dependency temporary Chrome + CDP login helper for CoolApk."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .session import sanitize_cookie

DEFAULT_LOGIN_URL = "https://account.coolapk.com/auth/login?type=coolapk"
_BROWSER_CANDIDATES = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
)


def find_browser(explicit_path: str | None = None) -> str:
    """Locate a Chromium-based browser binary."""
    if explicit_path:
        if os.path.isfile(explicit_path) and os.access(explicit_path, os.X_OK):
            return explicit_path
        found = shutil.which(explicit_path)
        if found:
            return found
        raise RuntimeError(f"未找到指定的浏览器可执行文件：{explicit_path}")

    for name in _BROWSER_CANDIDATES:
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError("未找到 Chrome / Chromium / Edge 浏览器，请通过 --chrome 指定路径或改用 --cookie-file / --cookie-stdin")


def _encode_client_frame(payload: bytes, opcode: int = 0x1) -> bytes:
    """Encode an RFC 6455 masked client frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", length))
    mask = os.urandom(4)
    header.extend(mask)
    masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return bytes(header) + masked


def _decode_frame_from_bytes(buf: bytes) -> tuple[bool, int, bytes, bytes]:
    """Decode one WebSocket frame (used by socket reader and unit tests).

    Returns (fin, opcode, payload, remaining). Raises BufferError if incomplete.
    """
    if len(buf) < 2:
        raise BufferError("incomplete header")
    b0, b1 = buf[0], buf[1]
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    pos = 2
    if length == 126:
        if len(buf) < pos + 2:
            raise BufferError("incomplete 16-bit length")
        length = struct.unpack("!H", buf[pos : pos + 2])[0]
        pos += 2
    elif length == 127:
        if len(buf) < pos + 8:
            raise BufferError("incomplete 64-bit length")
        length = struct.unpack("!Q", buf[pos : pos + 8])[0]
        pos += 8
    mask_key = b""
    if masked:
        if len(buf) < pos + 4:
            raise BufferError("incomplete mask")
        mask_key = buf[pos : pos + 4]
        pos += 4
    if len(buf) < pos + length:
        raise BufferError("incomplete payload")
    payload = buf[pos : pos + length]
    if masked:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return fin, opcode, payload, buf[pos + length :]


class MinimalWebSocket:
    """Minimal RFC 6455 client over localhost TCP using stdlib only."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlparse(ws_url)
        if parsed.scheme != "ws":
            raise RuntimeError(f"不支持的 WebSocket 协议：{ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self._buf = b""

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))

        while b"\r\n\r\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket 握手失败：连接已断开")
            self._buf += chunk
        header_raw, self._buf = self._buf.split(b"\r\n\r\n", 1)
        header_text = header_raw.decode("latin1")
        if " 101 " not in header_text.splitlines()[0]:
            raise RuntimeError(f"CDP WebSocket 握手被拒绝：{header_text.splitlines()[0]}")
        if expected.lower() not in header_text.lower():
            raise RuntimeError("CDP WebSocket 握手校验值不匹配")

    def send_json(self, obj: dict[str, Any]) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.sock.sendall(_encode_client_frame(raw, opcode=0x1))

    def _recv_frame(self, deadline: float) -> tuple[bool, int, bytes]:
        while True:
            try:
                fin, opcode, payload, rest = _decode_frame_from_bytes(self._buf)
                self._buf = rest
                return fin, opcode, payload
            except BufferError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("等待 CDP 响应超时")
                self.sock.settimeout(remaining)
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise EOFError("CDP WebSocket 连接已关闭")
                self._buf += chunk

    def recv_json(self, timeout: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        fragments: list[bytes] = []
        in_text = False
        while True:
            fin, opcode, payload = self._recv_frame(deadline)
            if opcode == 0x9:  # PING -> PONG
                self.sock.sendall(_encode_client_frame(payload, opcode=0xA))
                continue
            if opcode == 0xA:  # PONG
                continue
            if opcode == 0x8:  # CLOSE
                self.close()
                raise EOFError("CDP WebSocket 收到关闭帧")
            if opcode == 0x1:
                fragments = [payload]
                in_text = True
            elif opcode == 0x0 and in_text:
                fragments.append(payload)
            else:
                continue
            if fin and in_text:
                return json.loads(b"".join(fragments).decode("utf-8"))

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def filter_coolapk_cookies(cookies: list[dict[str, Any]]) -> tuple[str, dict[str, str]]:
    """Filter CDP cookies to *.coolapk.com and return (cookie_header, cookie_map)."""
    pairs: list[str] = []
    cmap: dict[str, str] = {}
    for c in cookies:
        if not isinstance(c, dict):
            continue
        domain = str(c.get("domain") or "").lstrip(".").lower()
        if not (domain == "coolapk.com" or domain.endswith(".coolapk.com")):
            continue
        name = str(c.get("name") or "").strip()
        value = str(c.get("value") or "")
        if not name or not value:
            continue
        if name not in cmap:
            cmap[name] = value
            pairs.append(f"{name}={value}")
    return sanitize_cookie("; ".join(pairs)), cmap


_INVALID_COOKIE_VALUES = frozenset({"", "deleted", "expired", "null", "none"})


def _is_valid_value(val: str) -> bool:
    return val.strip().lower() not in _INVALID_COOKIE_VALUES


def is_login_complete(cookie_map: dict[str, str]) -> bool:
    """Return True when cookies contain a valid CoolApk logged-in session."""
    sessid = cookie_map.get("SESSID", "")
    if not _is_valid_value(sessid):
        return False
    uid = cookie_map.get("uid", "").strip()
    if _is_valid_value(uid) and uid not in ("0", "10000"):
        return True
    token = cookie_map.get("token", "")
    if _is_valid_value(token):
        return True
    return False


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_cdp_ws_url(port: int, proc: subprocess.Popen[bytes], timeout: float = 15.0) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{port}/json/version"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("临时 Chrome 进程提前退出，无法启动登录窗口")
        try:
            with opener.open(url, timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                ws_url = data.get("webSocketDebuggerUrl")
                if isinstance(ws_url, str) and ws_url.startswith("ws://"):
                    return ws_url
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            time.sleep(0.25)
    raise RuntimeError("等待 Chrome CDP 端口就绪超时")


def capture_cookie_via_browser(
    *,
    chrome_path: str | None = None,
    timeout: int = 180,
    poll_interval: float = 1.0,
    login_url: str = DEFAULT_LOGIN_URL,
    verify_cookie: Callable[[str], bool] | None = None,
) -> str:
    """Open an isolated temp Chrome window at CoolApk's official login page and return its cookies."""
    browser = find_browser(chrome_path)
    port = _pick_free_port()
    tmpdir = tempfile.mkdtemp(prefix="coolapk-login-")
    cmd = [
        browser,
        f"--user-data-dir={tmpdir}",
        f"--remote-debugging-port={port}",
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
        "--proxy-server=direct://",
        "--ozone-platform-hint=auto",
        "--window-size=480,760",
        login_url,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ws: MinimalWebSocket | None = None
    try:
        ws_url = _wait_cdp_ws_url(port, proc, timeout=15.0)
        ws = MinimalWebSocket(ws_url, timeout=10.0)
        req_id = 0
        deadline = time.monotonic() + timeout
        initial_sessid: str | None = None
        last_verify_ts = 0.0

        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("浏览器窗口已关闭，登录已取消")
            req_id += 1
            ws.send_json({"id": req_id, "method": "Storage.getCookies"})
            msg = ws.recv_json(timeout=10.0)
            while msg.get("id") != req_id:
                msg = ws.recv_json(timeout=10.0)

            cookies = ((msg.get("result") or {}).get("cookies")) or []
            cookie_str, cmap = filter_coolapk_cookies(cookies)
            if is_login_complete(cmap):
                return cookie_str

            sessid = cmap.get("SESSID", "")
            if _is_valid_value(sessid):
                if initial_sessid is None:
                    initial_sessid = sessid
                elif (
                    sessid != initial_sessid
                    and verify_cookie is not None
                    and time.monotonic() - last_verify_ts >= 3.0
                ):
                    last_verify_ts = time.monotonic()
                    try:
                        if verify_cookie(cookie_str):
                            return cookie_str
                    except Exception:
                        pass
            time.sleep(poll_interval)

        raise RuntimeError(f"等待酷安登录超时（{timeout}s）")
    finally:
        if ws is not None:
            ws.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        for _ in range(3):
            shutil.rmtree(tmpdir, ignore_errors=True)
            if not os.path.exists(tmpdir):
                break
            time.sleep(0.2)
