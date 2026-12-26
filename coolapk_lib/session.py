"""Read-only CoolApk session persistence helpers (mode 0600, no passwords stored)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

_SESSION_COOKIE_KEYS = ("SESSID", "uid", "username", "token", "displayVersion")


def sanitize_cookie(cookie: str) -> str:
    """Normalize a Cookie header string by stripping whitespace and deduplicating keys."""
    entries: list[str] = []
    seen: set[str] = set()
    for part in str(cookie or "").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name = part.split("=", 1)[0].strip()
        if not name or name in seen:
            continue
        seen.add(name)
        entries.append(part)
    return "; ".join(entries)


def parse_cookie(cookie: str) -> dict[str, str]:
    """Parse a Cookie header string into a dict."""
    out: dict[str, str] = {}
    for part in sanitize_cookie(cookie).split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        name, _, val = part.partition("=")
        name = name.strip()
        if name:
            out[name] = val.strip()
    return out


def merge_cookie(base_cookie: str, updates: dict[str, Any]) -> str:
    """Merge selected non-empty fields into a Cookie string."""
    parts = [sanitize_cookie(base_cookie)] if base_cookie else []
    for key, val in updates.items():
        if val not in (None, "", 0):
            parts.append(f"{key}={val}")
    return sanitize_cookie("; ".join(p for p in parts if p))


def extract_cookie_from_login(data: dict[str, Any]) -> tuple[str, str, str]:
    """Extract (cookie, uid, username) from a CoolApk login response payload."""
    if not isinstance(data, dict):
        return "", "", ""
    updates = {key: data.get(key) for key in _SESSION_COOKIE_KEYS}
    cookie = merge_cookie("", updates)
    parsed = parse_cookie(cookie)
    uid = parsed.get("uid") or str(data.get("uid") or "")
    username = parsed.get("username") or str(data.get("username") or "")
    return cookie, uid, username


def load_session(session_file: str | Path) -> dict[str, Any] | None:
    """Load persisted session JSON if present and containing a SESSID cookie."""
    path = Path(session_file)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    cookie = sanitize_cookie(str(data.get("cookie") or ""))
    if "SESSID=" not in cookie:
        return None
    parsed = parse_cookie(cookie)
    return {
        "saved_at": data.get("saved_at", 0),
        "uid": str(data.get("uid") or parsed.get("uid") or ""),
        "username": str(data.get("username") or parsed.get("username") or ""),
        "cookie": cookie,
    }


def save_session(
    session_file: str | Path,
    cookie: str,
    *,
    uid: str = "",
    username: str = "",
) -> dict[str, Any]:
    """Save session cookie to disk with strict 0600 permissions."""
    clean_cookie = sanitize_cookie(cookie)
    if "SESSID=" not in clean_cookie:
        raise ValueError("Cookie 中缺少 SESSID，拒绝保存无效会话")
    parsed = parse_cookie(clean_cookie)
    record = {
        "saved_at": time.time(),
        "uid": str(uid or parsed.get("uid") or ""),
        "username": str(username or parsed.get("username") or ""),
        "cookie": clean_cookie,
    }
    path = Path(session_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(record, ensure_ascii=False, indent=2)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return record


def clear_session(session_file: str | Path) -> bool:
    """Remove local session file if it exists; return True if a file was removed."""
    path = Path(session_file)
    if path.exists():
        path.unlink()
        return True
    return False
