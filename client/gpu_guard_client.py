#!/usr/bin/env python3
"""Thin standard-library client for the AI-Memory GPU Guard arbiter.

Use it before starting any local GPU model or worker. GPU work is fail-closed:
if the arbiter cannot be reached or its monitor is not healthy, the model is
not started.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_PORT = 49317
DEFAULT_DAEMON = Path(__file__).resolve().parent.parent / "daemon" / "gpu_guard_daemon.py"
_START_LOCK = threading.Lock()


class GpuGuardBusy(RuntimeError):
    """GPU is reserved by a foreground application or its monitor is unavailable."""


class GpuGuardUnavailable(RuntimeError):
    pass


def runtime_dir() -> Path:
    override = os.environ.get("GPU_GUARD_RUNTIME_DIR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) / "GpuGuard") if base else (Path.home() / ".gpu-guard")


def _endpoint() -> dict | None:
    try:
        data = json.loads((runtime_dir() / "endpoint.json").read_text(encoding="utf-8"))
        if isinstance(data, dict) and int(data.get("port", 0)) > 0:
            return data
    except Exception:
        pass
    return None


def _port() -> int:
    ep = _endpoint()
    return int(ep["port"]) if ep else int(os.environ.get("GPU_GUARD_PORT", DEFAULT_PORT))


def _token() -> str:
    return (runtime_dir() / "control.token").read_text(encoding="utf-8").strip()


def _health(timeout: float = 0.7) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{_port()}/health", timeout=timeout) as resp:
            return bool(json.loads(resp.read().decode("utf-8")).get("ok"))
    except Exception:
        return False


def _daemon_script() -> Path:
    return Path(os.environ.get("AI_MEMORY_GPU_GUARD_DAEMON") or DEFAULT_DAEMON)


def ensure_running(wait_seconds: float = 7.0) -> bool:
    """Start the detached arbiter if the scheduled task/DSH have not done so yet."""
    if _health():
        return True
    script = _daemon_script()
    if not script.is_file():
        return False
    with _START_LOCK:
        if _health():
            return True
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            exe = pythonw
        flags = 0
        launch = {}
        if os.name == "nt":
            flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            launch["startupinfo"] = subprocess.STARTUPINFO()
            launch["startupinfo"].dwFlags |= subprocess.STARTF_USESHOWWINDOW
            launch["startupinfo"].wShowWindow = 0  # SW_HIDE
        try:
            subprocess.Popen(
                [str(exe), str(script), "--runtime-dir", str(runtime_dir())],
                cwd=str(script.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, creationflags=flags, **launch,
            )
        except OSError:
            return False
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if _health():
                return True
            time.sleep(0.2)
    return False


def _request(method: str, path: str, body: dict | None = None, timeout: float = 3.0, autostart: bool = True) -> tuple[int, dict]:
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            token = _token()
        except OSError as exc:
            token = ""
            last_error = exc
        data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8") if method == "POST" else None
        headers = {"X-GPU-Guard-Token": token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{_port()}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read().decode("utf-8"))
            except Exception:
                payload = {"ok": False, "httpStatus": exc.code}
            return exc.code, payload
        except Exception as exc:
            last_error = exc
            if attempt == 0 and autostart and ensure_running():
                continue
            break
    raise GpuGuardUnavailable(f"Арбитр GPU недоступен: {last_error}")


def get_status(timeout: float = 1.5, autostart: bool = True) -> dict | None:
    try:
        code, data = _request("GET", "/v1/status", timeout=timeout, autostart=autostart)
        return data if code == 200 and isinstance(data, dict) else None
    except Exception:
        return None


def _availability(status: dict | None) -> tuple[bool, str]:
    if not status:
        return False, "арбитр GPU не запущен или не отвечает"
    if status.get("held"):
        reason = (status.get("reason") or {}).get("text") or "GPU занята другим приложением"
        return False, f"GPU занята: {reason}"
    config = status.get("config") or {}
    if config.get("enabled") is False:
        return True, ""
    monitor = status.get("monitor")
    if monitor != "running":
        return False, f"монитор арбитра GPU сейчас не работает ({monitor or 'unknown'})"
    return True, ""


def gpu_allowed(consumer: str = "", wait_ready: float = 2.5) -> tuple[bool, str]:
    """Return whether a new local GPU model may be started right now."""
    deadline = time.monotonic() + max(0.0, wait_ready)
    while True:
        status = get_status()
        ok, why = _availability(status)
        if ok or why.startswith("GPU занята") or time.monotonic() >= deadline:
            return ok, why
        time.sleep(0.2)


def acquire_lease(consumer: str = "whisper-gpu", kind: str = "gpu-whisper", estimated_mib: int = 1800, ttl_seconds: int = 3600) -> dict:
    try:
        code, data = _request("POST", "/v1/lease/acquire", {
            "consumer": consumer, "kind": kind, "estimatedMiB": estimated_mib, "ttlSeconds": ttl_seconds,
        }, timeout=3.0)
    except GpuGuardUnavailable as exc:
        return {"granted": False, "code": "arbiter_unavailable", "reason": str(exc)}
    if code == 200 and data.get("granted"):
        return data
    return {"granted": False, "code": data.get("code", "gpu_guard_held"), "reason": data.get("reason") or "GPU занята другим приложением"}


def bind_process(lease_id: str, pid: int | None = None) -> dict:
    """Called by the actual GPU child before importing torch/faster-whisper."""
    code, data = _request("POST", "/v1/lease/bind", {"lease_id": lease_id, "pid": int(os.getpid() if pid is None else pid)}, timeout=3.0, autostart=False)
    if code == 200 and data.get("ok"):
        return data
    return {"ok": False, "code": data.get("code", "bind_failed"), "reason": data.get("reason") or f"HTTP {code}"}


def release_lease(lease_id: str | None) -> None:
    if not lease_id:
        return
    try:
        _request("POST", "/v1/lease/release", {"lease_id": lease_id}, timeout=1.5, autostart=False)
    except Exception:
        pass


def is_held() -> bool:
    status = get_status(timeout=1.0, autostart=False)
    return bool(status and status.get("held"))


def wait_until_free(timeout_seconds: float = 0.0, consumer: str = "background", poll_seconds: float = 0.75) -> tuple[bool, str]:
    """Wait for a cooperative background job; does not start any model itself."""
    deadline = time.monotonic() + max(0.0, timeout_seconds)
    while True:
        ok, why = gpu_allowed(consumer, wait_ready=0)
        if ok:
            return True, ""
        if time.monotonic() >= deadline:
            return False, why
        time.sleep(max(0.1, poll_seconds))


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="GPU arbiter status")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    snap = get_status()
    if snap is None:
        print("Арбитр GPU недоступен")
        raise SystemExit(1)
    if args.json:
        print(json.dumps(snap, ensure_ascii=False, indent=2))
    else:
        ok, why = _availability(snap)
        print(f"Арбитр GPU {snap.get('version')}: {'свободна' if ok else why}")
        print(f"Монитор: {snap.get('monitor')}; удержание: {snap.get('held')}; удержание с: {snap.get('holdSince')}")
        for m in snap.get("discoveredModels") or []:
            print(f"  ИИ-модель: {m.get('label')} ({m.get('adapter')}), PID {m.get('pid')}, {m.get('dedicatedMiB')} МиБ")
        for lease in snap.get("leases") or []:
            print(f"  Аренда: {lease.get('consumer')} PID {lease.get('pid')} {lease.get('estimatedMiB')} МиБ")
