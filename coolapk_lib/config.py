"""Configuration loading for coolapk-api."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent


def detect_host_ip() -> str:
    """Detect local LAN IP for phone proxy capture (called on demand only)."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def load_config() -> dict[str, Any]:
    """Load config with priority: env vars > config file > defaults."""
    defaults: dict[str, Any] = {
        "device_model": None,
        "host_ip": None,
        "mitm_venv": "/tmp/mitmproxy-venv",
        "mitm_port": 8080,
        "token_file": str(REPO_ROOT / ".coolapk_token.json"),
        "device_file": str(REPO_ROOT / ".coolapk_device.json"),
        "session_file": str(REPO_ROOT / ".coolapk_session.json"),
        "device_code": None,
        "proxy": None,
        "min_interval": 0.5,
    }

    for path in (
        Path.cwd() / "coolapk-api.json",
        Path.home() / ".config" / "coolapk-api" / "config.json",
    ):
        if path.exists():
            try:
                user_cfg = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(user_cfg, dict):
                    defaults.update(user_cfg)
            except (json.JSONDecodeError, OSError):
                pass
            break

    for key in list(defaults):
        env_key = f"COOLAPK_{key.upper()}"
        if env_key in os.environ:
            val = os.environ[env_key]
            if key == "mitm_port":
                defaults[key] = int(val)
            elif key == "min_interval":
                defaults[key] = float(val)
            else:
                defaults[key] = val

    for nullable in ("device_model", "host_ip", "device_code", "proxy"):
        if defaults.get(nullable) == "":
            defaults[nullable] = None

    return defaults
