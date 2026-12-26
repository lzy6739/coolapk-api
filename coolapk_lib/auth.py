"""Offline CoolApk Token V3 signing and persistent device code helpers."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import uuid
from pathlib import Path

import bcrypt

APP_ID = "com.coolapk.market"
APP_VERSION = "16.6.5"
APP_CODE = 2610162
API_VERSION = "16"
SDK_INT = "36"
DEFAULT_MODEL = "23113RKC6C"
DEFAULT_BUILD = "AQ3A.250226.002"
COMPATIBILITY_UA = (
    f"Dalvik/2.1.0 (Linux; U; Android 16; {DEFAULT_MODEL} Build/{DEFAULT_BUILD}) "
    f"(#Build; Redmi; {DEFAULT_MODEL}; {DEFAULT_BUILD}; 16) "
    f"+CoolMarket/{APP_VERSION}-{APP_CODE}-universal"
)

_BLOB_PATH = Path(__file__).with_name("auth_blob.b64")
_AUTH_BLOB = base64.b64decode(_BLOB_PATH.read_text(encoding="utf-8").strip())
_STD_ALPHABET = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_BCRYPT_ALPHABET = b"./ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def _shift_last_base64_char(value: str, shift: int) -> str:
    prefix, last = value[:-1], value[-1]
    index = _STD_ALPHABET.index(last.encode("ascii"))
    shifted = (index + shift) % 64
    return prefix + chr(_STD_ALPHABET[shifted])


def _bcrypt_salt_bytes(salt22: str) -> bytes:
    """Decode a 22-char bcrypt salt into 16 raw bytes (big-endian bit packing)."""
    out = bytearray()
    bits = 0
    bitcount = 0
    for char in salt22:
        index = _BCRYPT_ALPHABET.find(char.encode("ascii"))
        if index < 0:
            raise ValueError(f"salt contains non-bcrypt character: {char!r}")
        bits = (bits << 6) | index
        bitcount += 6
        if bitcount >= 8:
            bitcount -= 8
            out.append((bits >> bitcount) & 0xFF)
    if len(out) != 16:
        raise ValueError(f"invalid bcrypt salt length: {len(out)}")
    return bytes(out)


def _bcrypt_base64(data: bytes) -> str:
    """Encode bytes using OpenBSD bcrypt base64 alphabet and bit order."""
    out: list[str] = []
    for index in range(0, len(data), 3):
        chunk = data[index : index + 3]
        padded = chunk + b"\x00" * (3 - len(chunk))
        b0, b1, b2 = padded[0], padded[1], padded[2]
        out.append(chr(_BCRYPT_ALPHABET[b0 >> 2]))
        out.append(chr(_BCRYPT_ALPHABET[((b0 << 4) | (b1 >> 4)) & 0x3F]))
        if len(chunk) > 1:
            out.append(chr(_BCRYPT_ALPHABET[((b1 << 2) | (b2 >> 6)) & 0x3F]))
        if len(chunk) > 2:
            out.append(chr(_BCRYPT_ALPHABET[b2 & 0x3F]))
    return "".join(out)


def generate_token_at(device_code: str, timestamp: int, app_code: int = APP_CODE) -> str:
    """Generate a CoolApk Token V3 string for the given timestamp."""
    index = ((timestamp + app_code) % 100) * 4 + 0x80
    chunk = _AUTH_BLOB[index : index + 0x80]
    segment = base64.b64decode(chunk).decode("utf-8", errors="replace")

    device_md5 = _md5_hex(device_code.encode("utf-8"))
    plain = f"{APP_ID}&{segment}&{device_md5}&{timestamp}&{app_code}"
    plain_md5 = _md5_hex(plain.encode("utf-8"))
    password = _md5_hex(base64.b64encode(plain.encode("utf-8")))

    salt_source = (
        base64.b64encode(f"{timestamp:x}/{plain_md5}".encode("utf-8"))
        .decode("ascii")
        .rstrip("=")
    )
    salt22 = _shift_last_base64_char(salt_source[:22], -5)
    salt = _bcrypt_salt_bytes(salt22)

    salt_str = "$2b$04$" + _bcrypt_base64(salt)
    hashed = bcrypt.hashpw(password.encode("utf-8"), salt_str.encode("ascii"))
    body = hashed.decode("ascii")[7:]
    crypt_string = f"$2y$04${body}"
    return "v3" + base64.b64encode(crypt_string.encode("utf-8")).decode("ascii").rstrip("=")


def get_app_token(device_code: str, app_code: int = APP_CODE) -> str:
    """Generate a valid current Token V3, probing forward up to 15s for bcrypt-safe salts."""
    ts = int(time.time())
    last_error: Exception | None = None
    for offset in range(16):
        try:
            return generate_token_at(device_code, ts + offset, app_code)
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"failed to generate CoolApk Token V3: {last_error}")


def _reverse_base64_code(raw: str) -> str:
    encoded = base64.b64encode(raw.encode("utf-8")).decode("ascii")
    return "".join(reversed(encoded)).replace("=", "")


def generate_random_device_code() -> str:
    """Generate a deterministic-format guest X-App-Device string."""
    seed = f"{time.time_ns()}-{os.getpid()}-{uuid.uuid4().hex}"
    digest = hashlib.md5(seed.encode("utf-8")).digest()
    android_id = f"{int.from_bytes(digest[:8], 'little'):016x}"
    raw = f"{android_id}; ; ; ; Xiaomi; Xiaomi; {DEFAULT_MODEL}; {DEFAULT_BUILD}; "
    return _reverse_base64_code(raw)


def device_code_for_uid(uid: str) -> str:
    """Derive a stable X-App-Device string from a numeric CoolApk UID."""
    digest = hashlib.md5(str(uid).encode("utf-8")).digest()
    android_id = f"{int.from_bytes(digest[:8], 'little'):016x}"
    raw = f"{android_id}; ; ; ; Xiaomi; Xiaomi; {DEFAULT_MODEL}; {DEFAULT_BUILD}; "
    return _reverse_base64_code(raw)


def load_or_create_device_code(device_file: str | Path) -> str:
    """Load a persisted guest device code, or generate and save one with mode 0600."""
    path = Path(device_file)
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            code = data.get("device_code")
            if isinstance(code, str) and code.strip():
                return code.strip()
        except (json.JSONDecodeError, OSError):
            pass

    code = generate_random_device_code()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {
            "created_at": time.time(),
            "device_code": code,
            "model": DEFAULT_MODEL,
            "build": DEFAULT_BUILD,
        },
        ensure_ascii=False,
        indent=2,
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return code


def build_headers(device_code: str, token: str | None = None) -> dict[str, str]:
    """Build standard CoolApk API request headers."""
    if token is None:
        token = get_app_token(device_code)
    return {
        "User-Agent": COMPATIBILITY_UA,
        "X-Requested-With": "XMLHttpRequest",
        "X-App-Token": token,
        "X-App-Device": device_code,
        "X-App-Id": APP_ID,
        "X-App-Version": APP_VERSION,
        "X-App-Code": str(APP_CODE),
        "X-App-Supported": str(APP_CODE),
        "X-App-Channel": "coolapk",
        "X-App-Mode": "universal",
        "X-Api-Version": API_VERSION,
        "X-Sdk-Int": SDK_INT,
        "X-Sdk-Locale": "zh-CN",
        "X-Dark-Mode": "0",
        "Accept": "application/json",
    }
