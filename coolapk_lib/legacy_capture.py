"""Legacy mitmproxy + iptables token capture kept as a fallback."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .config import detect_host_ip, load_config

CAPTURE_SCRIPT = '''
import json

captured = []

class CoolApkCapture:
    def response(self, flow):
        if "api.coolapk.com" in flow.request.pretty_host:
            entry = {"url": flow.request.url, "headers": dict(flow.request.headers)}
            captured.append(entry)
            with open("/tmp/coolapk_api_capture.json", "w") as f:
                json.dump(captured, f, indent=2)

addons = [CoolApkCapture()]
'''


def adb_device(device_model: str | None = None) -> str:
    """Find the connected ADB device (matching device_model if provided)."""
    if device_model is None:
        device_model = load_config().get("device_model")
    out = subprocess.check_output(["adb", "devices", "-l"], text=True)
    online_devices: list[tuple[str, str]] = []
    for line in out.strip().split("\n")[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            online_devices.append((parts[0], line))

    if not online_devices:
        raise RuntimeError("No authorized ADB device connected. Run `adb devices` to check.")

    if device_model:
        matches = [d for d in online_devices if device_model in d[1]]
        if len(matches) == 1:
            return matches[0][0]
        if len(matches) > 1:
            raise RuntimeError(
                f"Multiple ADB devices match {device_model!r}: {[m[0] for m in matches]}. "
                f"Set COOLAPK_DEVICE_MODEL to a more specific model or serial."
            )
        raise RuntimeError(
            f"No ADB device matching {device_model!r} connected "
            f"(online: {[d[0] for d in online_devices]}). "
            f"Set COOLAPK_DEVICE_MODEL or unset it for auto-detection."
        )

    if len(online_devices) == 1:
        return online_devices[0][0]

    raise RuntimeError(
        f"Multiple ADB devices connected: {[d[0] for d in online_devices]}. "
        f"Set COOLAPK_DEVICE_MODEL (or device_model in config) to select one."
    )


def adb_shell(dev: str, cmd: str, su: bool = False) -> str:
    if su:
        cmd = f"su -c '{cmd}'"
    return subprocess.check_output(
        ["adb", "-s", dev, "shell", cmd], text=True, timeout=15
    ).strip()


def capture_token(config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Capture a fresh X-App-Token from a rooted phone running CoolApk."""
    cfg = config or load_config()
    mitm_venv = Path(cfg["mitm_venv"])
    mitm_port = int(cfg["mitm_port"])
    token_file = Path(cfg["token_file"])
    host_ip = cfg.get("host_ip") or detect_host_ip()

    dev = adb_device(cfg.get("device_model"))
    print(f"[1/6] ADB device: {dev}")

    venv_mitmdump = mitm_venv / "bin" / "mitmdump"
    mitmdump_bin = str(venv_mitmdump) if venv_mitmdump.exists() else shutil.which("mitmdump")
    if not mitmdump_bin:
        raise RuntimeError(
            f"mitmdump not found at {venv_mitmdump} or in PATH. "
            f"Install mitmproxy in {mitm_venv} or adjust COOLAPK_MITM_VENV."
        )

    script_path = "/tmp/coolapk_capture_addon.py"
    with open(script_path, "w", encoding="utf-8") as fh:
        fh.write(CAPTURE_SCRIPT)

    print("[2/6] Starting mitmdump...")
    mitmdump = subprocess.Popen(
        [mitmdump_bin, "-s", script_path, "-p", str(mitm_port), "--set", "flow_detail=0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    time.sleep(2)

    uid: str | None = None
    try:
        print("[3/6] Setting phone proxy...")
        adb_shell(dev, f"settings put global http_proxy {host_ip}:{mitm_port}")

        print("[4/6] Setting up iptables redirect...")
        uid_line = adb_shell(dev, "cat /data/system/packages.list | grep com.coolapk.market", su=True)
        uid = uid_line.split()[1]
        adb_shell(
            dev,
            f"iptables -t nat -A OUTPUT -p tcp --dport 443 -m owner --uid-owner {uid} -j DNAT --to-destination {host_ip}:{mitm_port}",
            su=True,
        )
        adb_shell(
            dev,
            f"iptables -t nat -A OUTPUT -p tcp --dport 80 -m owner --uid-owner {uid} -j DNAT --to-destination {host_ip}:{mitm_port}",
            su=True,
        )

        print("[5/6] Relaunching CoolApk...")
        adb_shell(dev, "am force-stop com.coolapk.market")
        time.sleep(1)
        adb_shell(dev, "monkey -p com.coolapk.market -c android.intent.category.LAUNCHER 1")

        capture_file = Path("/tmp/coolapk_api_capture.json")
        capture_file.unlink(missing_ok=True)
        data: list[dict[str, Any]] = []
        for _ in range(20):
            time.sleep(1)
            if capture_file.exists():
                data = json.loads(capture_file.read_text(encoding="utf-8"))
                if data:
                    break
        else:
            raise RuntimeError("Timeout waiting for CoolApk API request")

        headers = data[0]["headers"]
        token_data = {
            "captured_at": time.time(),
            "headers": {
                k: v for k, v in headers.items() if k.startswith("X-") or k == "User-Agent"
            },
        }
        token_file.write_text(json.dumps(token_data, indent=2), encoding="utf-8")
        print(f"[6/6] Token captured! ({len(headers)} headers)")
        print(f"  X-App-Token: {headers.get('X-App-Token', '?')[:60]}...")
        print(f"  X-App-Version: {headers.get('X-App-Version', '?')}")
        print(f"  Saved to: {token_file}")
        return token_data
    finally:
        print("Cleaning up...")
        if uid:
            adb_shell(
                dev,
                f"iptables -t nat -D OUTPUT -p tcp --dport 443 -m owner --uid-owner {uid} -j DNAT --to-destination {host_ip}:{mitm_port}",
                su=True,
            )
            adb_shell(
                dev,
                f"iptables -t nat -D OUTPUT -p tcp --dport 80 -m owner --uid-owner {uid} -j DNAT --to-destination {host_ip}:{mitm_port}",
                su=True,
            )
        adb_shell(dev, "settings put global http_proxy :0")
        mitmdump.terminate()
        mitmdump.wait(timeout=5)


def load_captured_token(token_file: str | Path | None = None) -> dict[str, str]:
    """Load the most recently captured token headers from disk."""
    path = Path(token_file) if token_file else Path(load_config()["token_file"])
    if not path.exists():
        raise RuntimeError("No captured token. Run: python3 -B coolapk_api.py capture")
    data = json.loads(path.read_text(encoding="utf-8"))
    age = time.time() - float(data.get("captured_at", 0))
    if age > 3600:
        print(f"Warning: captured token is {age / 60:.0f} min old, may have expired.")
    headers = data.get("headers")
    if not isinstance(headers, dict):
        raise RuntimeError(f"Invalid token file format: {path}")
    return headers
