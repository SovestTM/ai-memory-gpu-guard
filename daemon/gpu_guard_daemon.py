#!/usr/bin/env python3
"""AI-Memory GPU Guard: autonomous VRAM arbiter for local AI runtimes.

Only Python's standard library is used. The daemon runs outside any model
client, so the same hold applies even when the client window is closed or
restarted.
"""
from __future__ import annotations

import argparse
import ctypes
import fnmatch
import hmac
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

VERSION = "2.1.1"
DEFAULT_PORT = 49317
PERSISTENT_KEYS = ("enabled", "dryRun", "minProcessMemoryMiB", "releaseDelayMs", "watchNames",
                   "excludeNames", "includeDefaultExclusions", "restartJanOnRelease", "janGracefulTimeoutMs", "pollIntervalMs")
MODULE_DIR = Path(__file__).resolve().parent
MONITOR_SCRIPT = MODULE_DIR.parent / "monitor.ps1"
JAN_TRAY_SCRIPT = MODULE_DIR / "jan_tray_quit.ps1"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def hidden_process_kwargs() -> dict[str, Any]:
    """Keep every helper process headless and unable to pull focus to desktop."""
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    return {"startupinfo": startupinfo, "creationflags": CREATE_NO_WINDOW}


class _JobBasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_ulong), ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_ulong), ("SchedulingClass", ctypes.c_ulong),
    ]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _JobExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimits), ("IoInfo", _JobIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def create_kill_on_close_job() -> int | None:
    """Return a Windows Job handle whose monitor children die with this daemon."""
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    limits = _JobExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(job)
        return None
    return int(job)


def assign_process_to_job(job: int | None, process: subprocess.Popen) -> bool:
    if os.name != "nt" or not job:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    return bool(kernel32.AssignProcessToJobObject(job, int(process._handle)))

DEFAULT_EXCLUDED_NAMES = [
    "dwm.exe", "explorer.exe", "csrss.exe", "fontdrvhost.exe", "winlogon.exe",
    "deepseek harness.exe", "dsh-cua-windows.exe", "dsh-cua-animator.exe",
    "chrome.exe", "msedge.exe", "msedgewebview2.exe", "firefox.exe", "opera.exe", "brave.exe", "yandex.exe",
    "wallpaper64.exe", "wallpaper32.exe", "steam.exe", "steamwebhelper.exe",
    "powershell.exe", "pwsh.exe", "taskmgr.exe",
    "llama-server.exe", "ollama_llama_server.exe",
]


def now_iso(timestamp: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if timestamp is None else timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def error_text(error: Any) -> str:
    return re.sub(r"\s+", " ", str(error)).strip()[:500]


def _names(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return sorted({str(item).strip().lower() for item in value if isinstance(item, str) and item.strip()})


def normalize_config(raw: Any) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    def number(value: Any, fallback: float, low: float, high: float) -> float:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return fallback
        return value if low <= value <= high else fallback
    excludes = [] if raw.get("includeDefaultExclusions") is False else list(DEFAULT_EXCLUDED_NAMES)
    excludes += _names(raw.get("excludeNames"))
    return {
        "enabled": raw.get("enabled") is not False,
        "dryRun": raw.get("dryRun") is True,
        "pollIntervalMs": round(number(raw.get("pollIntervalMs"), 2000, 500, 30000)),
        "minProcessMemoryMiB": number(raw.get("minProcessMemoryMiB"), 384, 32, 131072),
        "releaseDelayMs": round(number(raw.get("releaseDelayMs"), 5000, 0, 300000)),
        "watchNames": _names(raw.get("watchNames")),
        "excludeNames": sorted(set(excludes)),
        "restartJanOnRelease": raw.get("restartJanOnRelease", True) is not False,
        "janGracefulTimeoutMs": round(number(raw.get("janGracefulTimeoutMs"), 6000, 500, 20000)),
    }


# ───────────────────────── automatic AI-runtime discovery ─────────────────────────

_COMMAND_SIGNATURES: list[tuple[str, str, re.Pattern[str]]] = [
    ("faster-whisper", "Faster-Whisper (Python)", re.compile(r"faster[_-]whisper|WhisperModel\s*\(", re.I)),
    ("llama.cpp", "llama.cpp (Python)", re.compile(r"llama_cpp|llama-server|llama\.cpp", re.I)),
    ("vLLM", "vLLM", re.compile(r"\bvllm\b", re.I)),
    ("transformers", "Transformers (PyTorch)", re.compile(r"AutoModelForCausalLM|AutoModelForSpeechSeq2Seq|from\s+transformers\s+import|transformers\.pipeline", re.I)),
    ("torch-cuda", "PyTorch GPU inference (CUDA / ROCm)", re.compile(r"torch\.cuda|\.to\(\s*['\"]cuda|device\s*=\s*['\"]cuda|device_map\s*=\s*['\"]auto", re.I)),
    ("diffusers", "Diffusers / Stable Diffusion", re.compile(r"diffusers|stable-diffusion-webui|ComfyUI|sd-webui|fooocus", re.I)),
    ("onnx-cuda", "ONNX Runtime / TensorRT (CUDA)", re.compile(r"CUDAExecutionProvider|TensorRT", re.I)),
    ("onnx-directml", "ONNX Runtime / DirectML", re.compile(r"DmlExecutionProvider|DirectML|onnxruntime[-_]directml", re.I)),
    ("vulkan-rocm", "Vulkan / ROCm inference", re.compile(r"ggml[-_]vulkan|ggml_vk|\bvulkan\b|rocm|rocblas|hipblas|hipblaslt|\bhip\b", re.I)),
    ("text-generation", "text-generation / KoboldCpp", re.compile(r"text[_-]generation|KoboldCpp|oobabooga", re.I)),
]

_EXACT_INFERENCE_NAMES = {
    "jan-llama-worker.exe": ("jan", "Jan / llama.cpp worker"),
    "llama-server.exe": ("llama.cpp", "llama.cpp server"),
    "llama-cli.exe": ("llama.cpp", "llama.cpp CLI"),
    "whisper-server.exe": ("whisper.cpp", "whisper.cpp server"),
    "whisper-cli.exe": ("whisper.cpp", "whisper.cpp CLI"),
    "ollama_llama_server.exe": ("ollama", "Ollama runner"),
    "ollama.exe": ("ollama", "Ollama"),
    "koboldcpp.exe": ("koboldcpp", "KoboldCpp"),
    "text-generation-launcher.exe": ("text-generation", "Text Generation Inference"),
    "sdcpp.exe": ("stable-diffusion.cpp", "stable-diffusion.cpp"),
    "comfyui.exe": ("comfyui", "ComfyUI"),
}


def classify_ai_process(process: dict[str, Any]) -> dict[str, Any] | None:
    """Recognise an inference runtime, not a particular model file.

    Explicit engine signatures are augmented by conservative command-line
    markers.  A model never needs to be added to a list by hand.  The trailing
    size check in ``Arbiter._refresh_discovered_locked`` keeps ordinary Python
    scripts which merely mention torch from being adopted.
    """
    name = str(process.get("name") or "").strip().lower()
    path = str(process.get("path") or "").lower()
    command = str(process.get("commandLine") or "")
    compact = re.sub(r"\s+", " ", command).lower()
    if not name:
        return None
    if name in _EXACT_INFERENCE_NAMES:
        adapter, label = _EXACT_INFERENCE_NAMES[name]
        return {"adapter": adapter, "label": label, "evidence": "executable", "confidence": "exact"}
    if name.startswith("jan-llama-worker") or "\\jan\\resources\\bin\\jan-llama-worker" in path:
        return {"adapter": "jan", "label": "Jan / llama.cpp worker", "evidence": "executable", "confidence": "exact"}
    if name.endswith(".exe") and any(word in name for word in ("whisper", "llama-server", "llama-cli", "ollama_llama", "koboldcpp", "comfyui")):
        return {"adapter": "generic-ai", "label": name, "evidence": "executable", "confidence": "name"}
    if not any(token in name for token in ("python", "node", "bun", "uv", "cmd", "powershell", "pwsh")):
        return None
    if "dsh-voice-ru" in compact and "--role whisper" in compact:
        return {"adapter": "dsh-whisper", "label": "DSH Whisper large-v3-turbo", "evidence": "dsh-voice-ru worker", "confidence": "exact"}
    # The Silero TTS worker is deliberately CPU-only and must never be adopted.
    if "tts_models" in compact or ("soundfile as sf" in compact and "apply_tts" in compact):
        return None
    for adapter, label, pattern in _COMMAND_SIGNATURES:
        match = pattern.search(command)
        if match:
            return {"adapter": adapter, "label": label, "evidence": match.group(0)[:80], "confidence": "command"}
    return None


def matches_name(name: str, pattern: str) -> bool:
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


# ───────────────────────── Windows process helpers ─────────────────────────

def aggregate_gpu_processes(processes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Combine per-adapter/per-engine GPU counters into one row per PID."""
    by_pid: dict[int, dict[str, Any]] = {}
    for proc in processes or []:
        try:
            pid = int(proc.get("pid"))
        except (TypeError, ValueError):
            continue
        if pid <= 0:
            continue
        dedicated = max(0.0, float(proc.get("dedicatedBytes") or 0) / 1048576)
        if dedicated <= 0:
            continue
        name = str(proc.get("name") or "").strip()
        entry = by_pid.get(pid)
        if entry is None:
            try:
                parent_pid = int(proc.get("parentPid") or 0)
            except (TypeError, ValueError):
                parent_pid = 0
            entry = {
                "pid": pid,
                "parentPid": parent_pid if parent_pid > 0 else None,
                "name": name or f"PID {pid}",
                "dedicatedMiB": 0.0,
            }
            by_pid[pid] = entry
        elif not name:
            continue
        entry["dedicatedMiB"] += dedicated
    rows = []
    for entry in by_pid.values():
        entry["dedicatedMiB"] = round(entry["dedicatedMiB"], 1)
        if entry["dedicatedMiB"] > 0:
            rows.append(entry)
    return sorted(rows, key=lambda item: (item["dedicatedMiB"], item["name"].lower()), reverse=True)


def pid_alive(pid: int) -> bool:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    if not isinstance(pid, int) or pid <= 0:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.GetExitCodeProcess.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def list_processes() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong), ("cntUsage", ctypes.c_ulong), ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p), ("th32ModuleID", ctypes.c_ulong), ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong), ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_wchar * 260),
        ]
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_ulong, ctypes.c_ulong]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = ctypes.c_int
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int
    snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snapshot in (None, 0, ctypes.c_void_p(-1).value):
        return []
    result = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            result.append({"pid": int(entry.th32ProcessID), "parentPid": int(entry.th32ParentProcessID), "name": str(entry.szExeFile)})
            ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return result


def terminate_tree(pid: int) -> tuple[bool, str]:
    if not pid_alive(pid):
        return True, ""
    try:
        proc = subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, **hidden_process_kwargs(),
        )
        if pid_alive(pid):
            return False, (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:300]
        return True, ""
    except Exception as error:
        return False, error_text(error)


class RuntimeFiles:
    def __init__(self, runtime_dir: Path):
        self.dir = runtime_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.dir / "gpu-guard.log"
        self.status_path = self.dir / "status.json"
        self.token_path = self.dir / "control.token"
        self.endpoint_path = self.dir / "endpoint.json"
        self._lock = threading.Lock()
        self.token = self._load_token()

    def _load_token(self) -> str:
        try:
            token = self.token_path.read_text(encoding="utf-8").strip()
            if len(token) >= 32:
                return token
        except OSError:
            pass
        token = secrets.token_urlsafe(32)
        self.token_path.write_text(token, encoding="utf-8")
        return token

    def log(self, message: str) -> None:
        line = f"{now_iso()} {message}\n"
        with self._lock:
            try:
                if self.log_path.exists() and self.log_path.stat().st_size > 2_000_000:
                    self.log_path.replace(self.log_path.with_name("gpu-guard.old.log"))
                with self.log_path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
            except OSError:
                pass

    def write_json(self, path: Path, value: Any) -> None:
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)


class Arbiter:
    def __init__(self, runtime_dir: Path, raw_config: dict[str, Any] | None = None, port: int = DEFAULT_PORT):
        self.runtime = RuntimeFiles(runtime_dir)
        self.port = port
        self.settings_path = runtime_dir / "settings.json"
        self.persisted_config = self._load_persisted()
        effective = dict(raw_config or {})
        effective.update(self.persisted_config)
        self.config = normalize_config(effective)
        self._lock = threading.RLock()
        self.leases: dict[str, dict[str, Any]] = {}
        self.revoked_leases: list[dict[str, Any]] = []
        self.providers: list[dict[str, Any]] = []
        self.discovered: dict[int, dict[str, Any]] = {}
        self.tracked: dict[int, dict[str, Any]] = {}
        self.evicted_models: list[dict[str, Any]] = []
        self.held = False
        self.reason: dict[str, Any] | None = None
        self.hold_since: float | None = None
        self.clear_since: float | None = None
        self.detected_dry: list[dict[str, Any]] = []
        self.monitor = "starting" if self.config["enabled"] else "disabled"
        self.last_sample_at: float | None = None
        self.last_ok_at: float | None = None
        self.last_eviction_at: float | None = None
        self.last_restore_at: float | None = None
        self.last_evict_results: list[dict[str, Any]] = []
        self.last_event: str | None = None
        self.last_error: str | None = None
        self.last_monitor_stderr = ""
        self.gpu_dedicated_mib: float | None = None
        self.gpu_processes: list[dict[str, Any]] = []
        self.jan_restart_pending = False
        self.jan_lazy_restore = False
        self.eviction_in_progress = False
        self.eviction_started_at: float | None = None
        self.jan_exe = self._default_jan_exe()
        self.jan_last_action: dict[str, Any] | None = None
        self.started_at = time.time()
        self.runtime.log(f"[arbiter] start version={VERSION} pid={os.getpid()} port={port} runtime={runtime_dir}")
        self._publish()

    def _load_persisted(self) -> dict[str, Any]:
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {key: data[key] for key in PERSISTENT_KEYS if key in data}
        except (OSError, ValueError):
            pass
        return {}

    @staticmethod
    def _default_jan_exe() -> str:
        candidate = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Programs" / "Jan" / "Jan-Desktop.exe"
        return str(candidate)

    def _publish(self) -> None:
        try:
            self.runtime.write_json(self.runtime.status_path, self.snapshot())
        except OSError:
            pass

    def apply_config(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            previous = self.config
            persist = raw.get("persist") is True
            merged = dict(previous)
            updates = {}
            for key in PERSISTENT_KEYS:
                if key in raw:
                    if persist:
                        self.persisted_config[key] = raw[key]
                        updates[key] = raw[key]
                    elif key not in self.persisted_config:
                        merged[key] = raw[key]
            if persist and updates:
                try:
                    self.runtime.write_json(self.settings_path, self.persisted_config)
                except OSError as exc:
                    self.runtime.log(f"[arbiter] settings save failed: {error_text(exc)}")
            merged.update(updates)
            # JS normalizeConfig sends already merged exclusions; avoid duplicates only.
            self.config = normalize_config(merged)
            if previous.get("enabled", True) and not self.config["enabled"]:
                # Pausing releases an existing hold so models can return.
                if self.held and not self.eviction_in_progress:
                    self._release_locked()
                self.tracked = {}
                self.clear_since = None
                self.monitor = "disabled"
            elif not previous.get("enabled", True) and self.config["enabled"]:
                self.monitor = "starting"
            self.runtime.log(f"[arbiter] config updated: enabled={self.config['enabled']} dryRun={self.config['dryRun']} threshold={self.config['minProcessMemoryMiB']} release={self.config['releaseDelayMs']}ms persisted={persist}")
            self._publish()
            return self.config

    # ── leases and admission ──
    def admit(self, consumer: str = "unknown") -> dict[str, Any]:
        with self._lock:
            if self.held:
                return {"allowed": False, "code": "gpu_guard_held", "reason": (self.reason or {}).get("text", "GPU занята игрой")}
            return {"allowed": True, "reason": None}

    def acquire_lease(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock:
            self._reap_leases_locked()
            if self.held:
                self.runtime.log(f"[lease] denied consumer={body.get('consumer')} reason=held")
                return 423, {"granted": False, "code": "gpu_guard_held", "reason": (self.reason or {}).get("text", "GPU занята игрой")}
            consumer = str(body.get("consumer") or "unknown")[:80]
            kind = str(body.get("kind") or "gpu-whisper")[:80]
            try:
                ttl = max(5, min(14400, int(body.get("ttlSeconds", 3600))))
            except (TypeError, ValueError):
                ttl = 3600
            lease_id = secrets.token_hex(16)
            self.leases[lease_id] = {
                "id": lease_id, "consumer": consumer, "kind": kind, "createdAt": time.time(),
                "pendingExpiresAt": time.time() + 30, "expiresAt": time.time() + 30,
                "ttlSeconds": ttl, "estimatedMiB": max(0, float(body.get("estimatedMiB") or 0)),
                "pid": None, "boundAt": None, "revoked": False,
            }
            self.runtime.log(f"[lease] granted id={lease_id[:8]} consumer={consumer} kind={kind} pending")
            return 200, {"granted": True, "lease_id": lease_id, "ttlSeconds": ttl}

    def bind_lease(self, lease_id: str, pid: int) -> tuple[int, dict[str, Any]]:
        with self._lock:
            self._reap_leases_locked()
            lease = self.leases.get(str(lease_id))
            if not lease:
                return 404, {"ok": False, "code": "unknown_lease"}
            if self.held:
                self.leases.pop(lease_id, None)
                return 423, {"ok": False, "code": "gpu_guard_held", "reason": (self.reason or {}).get("text", "GPU занята игрой")}
            if not isinstance(pid, int) or pid <= 0 or not pid_alive(pid):
                return 400, {"ok": False, "code": "bad_pid"}
            if lease.get("pid") not in (None, pid):
                return 409, {"ok": False, "code": "already_bound", "pid": lease.get("pid")}
            lease["pid"] = pid
            lease["boundAt"] = lease["boundAt"] or time.time()
            lease["expiresAt"] = time.time() + lease["ttlSeconds"]
            self.runtime.log(f"[lease] bound id={lease['id'][:8]} consumer={lease['consumer']} pid={pid}")
            return 200, {"ok": True, "lease_id": lease["id"], "pid": pid, "consumer": lease["consumer"]}

    def heartbeat_lease(self, lease_id: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            self._reap_leases_locked()
            lease = self.leases.get(str(lease_id))
            if not lease:
                return 404, {"ok": False, "code": "unknown_lease"}
            if self.held:
                return 423, {"ok": False, "code": "gpu_guard_held"}
            lease["expiresAt"] = time.time() + lease["ttlSeconds"]
            return 200, {"ok": True}

    def release_lease(self, lease_id: str) -> tuple[int, dict[str, Any]]:
        with self._lock:
            lease = self.leases.pop(str(lease_id), None)
            if lease:
                self.runtime.log(f"[lease] released id={lease['id'][:8]} consumer={lease['consumer']} pid={lease.get('pid')}")
                return 200, {"ok": True}
            return 200, {"ok": True, "already_released": True}

    def _reap_leases_locked(self) -> None:
        now = time.time()
        for lease_id, lease in list(self.leases.items()):
            if lease.get("pid") is None:
                if now >= lease.get("pendingExpiresAt", 0):
                    self.leases.pop(lease_id, None)
                    self.runtime.log(f"[lease] expired unbound id={lease_id[:8]} consumer={lease['consumer']}")
            elif not pid_alive(int(lease["pid"])):
                self.leases.pop(lease_id, None)
                self.runtime.log(f"[lease] process exited id={lease_id[:8]} consumer={lease['consumer']} pid={lease['pid']}")

    def set_providers(self, raw: list[dict[str, Any]]) -> None:
        clean = []
        for item in raw if isinstance(raw, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            clean.append({key: item.get(key) for key in ("id", "label", "kind", "evicted", "workerReady", "pid", "gpuReason", "error") if key in item})
        with self._lock:
            self.providers = clean
            if self.held:
                other = [item for item in self.last_evict_results if item.get("method") != "dsh-bridge"]
                bridge = [{"id": item["id"], "ok": True, "method": "dsh-bridge"}
                          for item in clean if item.get("evicted") is True]
                self.last_evict_results = other + bridge
                if (self.reason or {}).get("text"):
                    self.last_event = (f"Обнаружено GPU-приложение: {self.reason['text']}. "
                                       f"Выгружено моделей: {sum(1 for item in self.last_evict_results if item.get('ok'))}")
            self._publish()

    # ── GPU sample processing ──
    def on_sample(self, sample: dict[str, Any]) -> None:
        with self._lock:
            self.last_sample_at = time.time()
            if not self.config["enabled"]:
                self.monitor = "disabled"
                self.tracked = {}
                self.gpu_processes = []
                return
            if sample.get("ok") is not True:
                message = str(sample.get("error") or "неизвестная ошибка счётчиков GPU")
                if message != self.last_error:
                    self.runtime.log(f"[arbiter] monitor error: {message}")
                self.monitor = "degraded"
                self.last_error = message
                self.gpu_processes = []
                self._publish()
                return
            self.monitor = "running"
            self.last_ok_at = self.last_sample_at
            self.last_error = None
            self.gpu_dedicated_mib = round((float(sample.get("dedicatedBytes") or 0) / 1048576) * 10) / 10
            self.gpu_processes = aggregate_gpu_processes(sample.get("processes") or [])
            self._reap_leases_locked()
            self._refresh_discovered_locked(sample)
            managed = set(self.discovered)
            for lease in self.leases.values():
                if lease.get("pid"):
                    managed.add(int(lease["pid"]))
            candidates = self._evaluate_foreground_locked(sample, managed)
            if self.config["dryRun"]:
                self.detected_dry = [{**item, "firstSeenAt": now_iso(item["firstSeenAt"])} for item in candidates]
                self._publish()
                return
            if candidates:
                self.clear_since = None
                if not self.held:
                    self.held = True
                    self.hold_since = time.time()
                    self.reason = self._reason_from(candidates)
                    self.runtime.log(f"[arbiter] HOLD detected {self.reason['text']}")
                    self._start_eviction_locked(self.reason)
                else:
                    self.reason = self._reason_from(candidates)
                    self._enforce_locked()
            elif self.held:
                self._enforce_locked()
                if self.clear_since is None:
                    self.clear_since = time.monotonic()
                elif not self.eviction_in_progress and (time.monotonic() - self.clear_since) * 1000 >= self.config["releaseDelayMs"]:
                    self._release_locked()
            self._publish()

    def _refresh_discovered_locked(self, sample: dict[str, Any]) -> None:
        seen: set[int] = set()
        for proc in sample.get("processes") or []:
            try:
                pid = int(proc.get("pid"))
            except (TypeError, ValueError):
                continue
            if pid <= 0:
                continue
            info = classify_ai_process(proc)
            if not info:
                continue
            dedicated = max(0.0, float(proc.get("dedicatedBytes") or 0) / 1048576)
            if info["confidence"] == "command" and dedicated < 32:
                continue
            seen.add(pid)
            old = self.discovered.get(pid)
            fresh = old is None or old.get("name") != str(proc.get("name") or "")
            self.discovered[pid] = {
                "pid": pid, "parentPid": proc.get("parentPid"), "name": str(proc.get("name") or ""),
                "dedicatedMiB": round(dedicated, 1), "adapter": info["adapter"], "label": info["label"],
                "evidence": info["evidence"], "confidence": info["confidence"],
                "firstSeenAt": time.time() if fresh else old["firstSeenAt"],
                "lastSeenAt": time.time(), "managed": True, "source": "auto-discovery",
            }
            if fresh:
                self.runtime.log(f"[discover] AI runtime pid={pid} {proc.get('name')} adapter={info['adapter']} evidence={info['evidence']} dedicated={dedicated:.1f}MiB")
        for pid in list(self.discovered):
            if pid not in seen and not pid_alive(pid):
                self.discovered.pop(pid, None)

    def _evaluate_foreground_locked(self, sample: dict[str, Any], managed_pids: set[int]) -> list[dict[str, Any]]:
        now = time.time()
        next_active: dict[int, dict[str, Any]] = {}
        for proc in sample.get("processes") or []:
            try:
                pid = int(proc.get("pid"))
                parent_pid = int(proc.get("parentPid") or 0)
            except (TypeError, ValueError):
                continue
            if pid <= 0 or pid in managed_pids or parent_pid in managed_pids:
                continue
            name = str(proc.get("name") or "").strip().lower()
            if not name or any(matches_name(name, pattern) for pattern in self.config["excludeNames"]):
                continue
            dedicated = max(0.0, float(proc.get("dedicatedBytes") or 0) / 1048576)
            watched = any(matches_name(name, pattern) for pattern in self.config["watchNames"])
            previous = self.tracked.get(pid)
            same = previous is not None and previous["name"] == name
            if not (same or watched or dedicated >= self.config["minProcessMemoryMiB"]):
                continue
            item = {
                "pid": pid, "parentPid": parent_pid if parent_pid > 0 else None, "name": name,
                "dedicatedMiB": round(dedicated, 1), "firstSeenAt": previous["firstSeenAt"] if same else now,
                "reason": previous["reason"] if same else ("watch-name" if watched else "gpu-memory"),
            }
            next_active[pid] = item
            if not same:
                self.runtime.log(f"[arbiter] GPU application pid={pid} {name}: {item['dedicatedMiB']} MiB dedicated, reason={item['reason']}")
        self.tracked = next_active
        return sorted(next_active.values(), key=lambda item: item["dedicatedMiB"], reverse=True)

    @staticmethod
    def _reason_from(candidates: list[dict[str, Any]]) -> dict[str, Any]:
        processes = [{key: item[key] for key in ("pid", "name", "dedicatedMiB", "reason")} for item in candidates]
        lead = processes[0]
        return {
            "kind": "gpu-app",
            "text": f"{lead['name']} ({lead['dedicatedMiB']} МиБ GPU)" + (f" и ещё {len(processes) - 1}" if len(processes) > 1 else ""),
            "processes": processes, "detectedAt": time.time(),
        }

    # ── eviction and restoration ──
    def _start_eviction_locked(self, reason: dict[str, Any] | None) -> None:
        """Publish the hold immediately, then close slow apps in a worker thread.

        The DSH bridge polls this HTTP process every 250 ms.  Closing Jan can
        take seconds (or hit its timeout); doing that while holding the arbiter
        lock delayed Whisper eviction.  Now the lock is free as soon as HOLD is
        published, so DSH Whisper and short-lived GPU workers leave in parallel
        with Jan's slower teardown.
        """
        if self.eviction_in_progress:
            return
        self.eviction_in_progress = True
        self.eviction_started_at = time.time()
        self.last_evict_results = []
        self.last_event = f"Обнаружено GPU-приложение: {(reason or {}).get('text', 'GPU занята')}. Выгружаю модели…"
        self._publish()
        threading.Thread(target=self._evict_worker, args=(dict(reason or {}),), name="gpu-guard-evict", daemon=True).start()

    def _evict_worker(self, reason: dict[str, Any]) -> None:
        results: list[dict[str, Any]] = []
        terminated_pids: set[int] = set()
        revoked: list[dict[str, Any]] = []
        with self._lock:
            leases = [(lease_id, dict(lease)) for lease_id, lease in self.leases.items() if lease.get("pid")]
            for lease_id, _lease in leases:
                self.leases.pop(lease_id, None)
            discovered = [(pid, dict(model)) for pid, model in self.discovered.items()]
            dsh_bridge_present = any(item.get("id") == "dsh-voice-ru/whisper" for item in self.providers)
            jan_roots = self._jan_desktop_pids()
        # Active one-shot GPU workers (for example speech-to-text) are owned by
        # our lease protocol and can be stopped at once.
        for lease_id, lease in leases:
            pid = int(lease["pid"])
            ok, error = terminate_tree(pid)
            record = {
                "id": lease_id[:8], "consumer": lease["consumer"], "pid": pid, "ok": ok, "method": "terminate-worker",
                "at": time.time(), "reason": reason.get("text", ""),
            }
            if error:
                record["error"] = error
            revoked.append(record)
            terminated_pids.add(pid)
            results.append({"id": f"lease:{lease['consumer']}", "ok": ok, "method": "terminate-worker", "pid": pid})
            self.runtime.log(f"[evict] GPU-worker pid={pid} consumer={lease['consumer']} ok={ok} {error}")
        # Jan is closed as an application so it cannot reload Qwen behind guard.
        # Auto-relaunch only after the clean tray Quit path.  A forced close may
        # leave stale injected tray input; restoring Jan lazily avoids killing
        # the freshly relaunched app with a late click.
        any_jan = bool(jan_roots)
        all_graceful = True
        last_action = None
        for pid in jan_roots:
            action = close_jan_app(pid, self.config["janGracefulTimeoutMs"])
            last_action = action
            if action["method"] != "tray-quit-graceful":
                all_graceful = False
            results.append({"id": "jan/qwen", "ok": action["ok"], "method": action["method"], "pid": pid})
            self.runtime.log(f"[evict] Jan pid={pid} method={action['method']} ok={action['ok']} {action.get('error', '')}")
        # Unknown auto-adopted runtimes have no native unload API; stop their process tree.
        for pid, model in discovered:
            if (model["adapter"] == "jan" or (model["adapter"] == "dsh-whisper" and dsh_bridge_present)
                    or pid in terminated_pids):
                continue
            if not pid_alive(pid):
                continue
            ok, error = terminate_tree(pid)
            results.append({"id": f"auto:{model['adapter']}", "ok": ok, "method": "auto-discovered-ai-worker", "pid": pid})
            self.runtime.log(f"[evict] auto-discovered pid={pid} {model['name']} adapter={model['adapter']} ok={ok} {error}")
        with self._lock:
            self.jan_last_action = last_action
            self.jan_restart_pending = bool(any_jan and all_graceful)
            self.jan_lazy_restore = bool(any_jan and not all_graceful)
            self.revoked_leases.extend(revoked)
            self.revoked_leases = self.revoked_leases[-20:]
            bridge = [{"id": item["id"], "ok": True, "method": "dsh-bridge"} for item in self.providers if item.get("evicted") is True]
            self.last_evict_results = results + bridge
            self.last_eviction_at = time.time()
            self.eviction_in_progress = False
            if self.held:
                self.last_event = (f"Обнаружено GPU-приложение: {reason.get('text', 'GPU занята')}. "
                                   f"Выгружено моделей: {sum(1 for item in self.last_evict_results if item.get('ok'))}")
            self._publish()

    def _enforce_locked(self) -> None:
        if self.eviction_in_progress:
            return
        # Cheap idle path: only do work when a disallowed model process is seen.
        dsh_bridge_present = any(item.get("id") == "dsh-voice-ru/whisper" for item in self.providers)
        if self._jan_desktop_pids() or any(
            pid_alive(pid) for pid, model in self.discovered.items()
            if model["adapter"] != "jan" and not (model["adapter"] == "dsh-whisper" and dsh_bridge_present)
        ):
            self._start_eviction_locked(self.reason)

    def _jan_desktop_pids(self) -> list[int]:
        processes = list_processes()
        by_pid = {item["pid"]: item for item in processes}
        roots = {item["pid"] for item in processes if item["name"].lower() == "jan-desktop.exe"}
        # Also catch a worker whose desktop parent is exiting.
        roots |= {item["parentPid"] for item in processes if item["name"].lower() == "jan-llama-worker.exe" and item["parentPid"] in by_pid}
        return sorted(pid for pid in roots if pid > 0 and pid_alive(pid))

    def _release_locked(self) -> None:
        if self.eviction_in_progress:
            return
        self.held = False
        self.hold_since = None
        self.reason = None
        self.clear_since = None
        self.tracked = {}
        self.last_restore_at = time.time()
        self.last_event = "GPU свободна: модели снова доступны"
        self.runtime.log("[arbiter] RELEASE: foreground GPU applications exited")
        if self.jan_restart_pending and self.config["restartJanOnRelease"]:
            exe = Path(self.jan_exe)
            if exe.is_file():
                try:
                    flags = (0x00000008 | 0x00000200) if os.name == "nt" else 0  # DETACHED_PROCESS | NEW_PROCESS_GROUP
                    proc = subprocess.Popen([str(exe)], cwd=str(exe.parent), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags)
                    self.runtime.log(f"[restore] Jan relaunched pid={proc.pid}; its saved Qwen model returns automatically (lazy if Jan does not preload it)")
                    self.last_event = "GPU свободна: DSH Whisper возвращается, Jan перезапущен — Qwen возвращается автоматически или по первому запросу"
                except Exception as error:
                    self.runtime.log(f"[restore] Jan relaunch failed: {error_text(error)}")
                    self.last_error = f"Не удалось перезапустить Jan: {error_text(error)}"
            else:
                self.runtime.log(f"[restore] Jan executable not found: {exe}")
        elif self.jan_lazy_restore:
            self.runtime.log("[restore] Jan was closed by fallback; auto-relaunch skipped, it will open lazily on the next request")
            self.last_event = "GPU свободна: DSH Whisper возвращается; Jan вернётся по запросу после аварийного закрытия"
        self.jan_restart_pending = False
        self.jan_lazy_restore = False

    def bridge_evicted(self) -> bool:
        with self._lock:
            return bool(self.held)

    # ── public snapshot ──
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "plugin": "@local/dsh-gpu-guard", "version": VERSION, "pid": os.getpid(), "startedAt": now_iso(self.started_at),
                "monitor": self.monitor, "held": self.held, "dryRun": self.config["dryRun"], "reason": self.reason,
                "holdSince": now_iso(self.hold_since) if self.hold_since else None,
                "lastSampleAt": now_iso(self.last_sample_at) if self.last_sample_at else None,
                "lastOkAt": now_iso(self.last_ok_at) if self.last_ok_at else None,
                "lastEvictionAt": now_iso(self.last_eviction_at) if self.last_eviction_at else None,
                "lastRestoreAt": now_iso(self.last_restore_at) if self.last_restore_at else None,
                "evictionInProgress": self.eviction_in_progress,
                "lastEvictResults": list(self.last_evict_results), "lastEvent": self.last_event, "lastError": self.last_error,
                "lastMonitorStderr": self.last_monitor_stderr or None, "gpuDedicatedMiB": self.gpu_dedicated_mib,
                "gpuProcesses": [dict(item) for item in self.gpu_processes],
                "tracked": [{**item, "firstSeenAt": now_iso(item["firstSeenAt"])} for item in self.tracked.values()],
                "detectedInDryRun": self.detected_dry,
                "discoveredModels": [{**item, "firstSeenAt": now_iso(item["firstSeenAt"]), "lastSeenAt": now_iso(item["lastSeenAt"])}
                                     for item in self.discovered.values()],
                "leases": [{key: lease[key] for key in ("id", "consumer", "kind", "estimatedMiB", "ttlSeconds", "pid", "boundAt", "expiresAt")} for lease in self.leases.values()],
                "revokedLeases": list(self.revoked_leases),
                "jan": {"restartPending": self.jan_restart_pending, "lazyRestore": self.jan_lazy_restore,
                        "lastAction": self.jan_last_action, "executable": self.jan_exe},
                "providers": list(self.providers),
                "persistedConfig": dict(self.persisted_config),
                "config": {key: self.config[key] for key in ("enabled", "dryRun", "pollIntervalMs", "minProcessMemoryMiB", "releaseDelayMs",
                                                               "watchNames", "excludeNames", "restartJanOnRelease", "janGracefulTimeoutMs")},
                "updatedAt": now_iso(),
            }


# ───────────────────────── Jan stock tray Quit automation ─────────────────────────

def close_jan_app(pid: int, graceful_timeout_ms: int = 6000) -> dict[str, Any]:
    started = time.monotonic()
    script = JAN_TRAY_SCRIPT
    clicked = False
    error = ""
    if script.is_file():
        try:
            proc = subprocess.run(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), "-JanPid", str(pid), "-TimeoutMs", "7000"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=max(4.0, graceful_timeout_ms / 1000), **hidden_process_kwargs(),
            )
            lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
            result = json.loads(lines[-1]) if lines else {}
            clicked = bool(result.get("ok")) and bool(result.get("clicked"))
            error = str(result.get("error") or "")
        except Exception as exc:
            error = error_text(exc)
    else:
        error = f"missing {script}"
    deadline = started + max(0.5, graceful_timeout_ms / 1000)
    while time.monotonic() < deadline and pid_alive(pid):
        time.sleep(0.1)
    if not pid_alive(pid):
        return {"ok": True, "method": "tray-quit-graceful", "clicked": clicked, "ms": round((time.monotonic() - started) * 1000)}
    if not clicked:
        # Last resort still has to obey foreground priority.  The caller logs this.
        ok, kill_error = terminate_tree(pid)
        return {"ok": ok, "method": "force-fallback-after-tray-failed", "clicked": False,
                "error": error or kill_error, "ms": round((time.monotonic() - started) * 1000)}
    ok, kill_error = terminate_tree(pid)
    return {"ok": ok, "method": "force-after-graceful-timeout", "clicked": True,
            "error": kill_error or "Jan did not exit gracefully (busy generation or hidden prompt)", "ms": round((time.monotonic() - started) * 1000)}


# ───────────────────────── monitor + HTTP server ─────────────────────────

class MonitorThread(threading.Thread):
    def __init__(self, arbiter: Arbiter):
        super().__init__(name="gpu-guard-monitor", daemon=True)
        self.arbiter = arbiter
        self.stop_event = threading.Event()
        self.child = None
        self.job = create_kill_on_close_job()

    def stop(self) -> None:
        self.stop_event.set()
        child = self.child
        if child is not None and child.poll() is None:
            try:
                child.terminate()
            except OSError:
                pass
        if self.job and os.name == "nt":
            try:
                ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self.job))
            except Exception:
                pass
            self.job = None

    def run(self) -> None:
        arb = self.arbiter
        while not self.stop_event.is_set():
            if not arb.config["enabled"]:
                arb.monitor = "disabled"
                self.stop_event.wait(1)
                continue
            cmd = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                   "-ExecutionPolicy", "Bypass", "-File", str(MONITOR_SCRIPT),
                   "-IntervalMs", str(arb.config["pollIntervalMs"]), "-ParentPid", str(os.getpid())]
            try:
                child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                         errors="replace", **hidden_process_kwargs())
                self.child = child
                if self.job and not assign_process_to_job(self.job, child):
                    arb.runtime.log("[monitor] warning: Job Object assignment failed; PID watchdog remains active")
            except Exception as exc:
                arb.monitor = "unavailable"
                arb.last_error = error_text(exc)
                arb.runtime.log(f"[monitor] spawn failed: {arb.last_error}")
                self.stop_event.wait(3)
                continue

            def read_stderr(stream=child.stderr) -> None:
                for line in stream:
                    clean = line.strip()[:500]
                    if clean:
                        arb.last_monitor_stderr = clean
                        arb.runtime.log(f"[monitor stderr] {clean}")
            threading.Thread(target=read_stderr, daemon=True).start()
            arb.monitor = "running"
            try:
                for line in child.stdout:
                    if self.stop_event.is_set():
                        break
                    if not arb.config["enabled"]:
                        arb.monitor = "disabled"
                        break
                    try:
                        arb.on_sample(json.loads(line))
                    except Exception as exc:
                        arb.runtime.log(f"[monitor] bad sample: {error_text(exc)}")
            except Exception as exc:
                arb.runtime.log(f"[monitor] stream error: {error_text(exc)}")
            finally:
                if child.poll() is None:
                    try:
                        child.terminate()
                    except OSError:
                        pass
                if self.child is child:
                    self.child = None
            if not self.stop_event.is_set():
                arb.monitor = "restarting"
                arb.runtime.log("[monitor] exited; restarting")
                self.stop_event.wait(1.5)


class GuardHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True


def make_handler(arbiter: Arbiter):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "GpuGuardArbiter/" + VERSION

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send(self, status: int, value: Any) -> None:
            raw = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(raw)
            except OSError:
                pass

        def _authorized(self) -> bool:
            return hmac.compare_digest(self.headers.get("X-GPU-Guard-Token", ""), arbiter.runtime.token)

        def _body(self) -> dict[str, Any]:
            try:
                length = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
                raw = self.rfile.read(length) if length else b"{}"
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send(200, {"ok": True, "version": VERSION, "pid": os.getpid()})
                return
            if not self._authorized():
                self._send(401, {"ok": False, "error": "unauthorized"})
                return
            if path == "/v1/status":
                self._send(200, arbiter.snapshot())
                return
            if path == "/v1/admit":
                self._send(200, arbiter.admit())
                return
            self._send(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if not self._authorized():
                self._send(401, {"ok": False, "error": "unauthorized"})
                return
            body = self._body()
            if path == "/v1/admit":
                self._send(200, arbiter.admit(str(body.get("consumer") or "")))
            elif path == "/v1/lease/acquire":
                status, result = arbiter.acquire_lease(body)
                self._send(status, result)
            elif path == "/v1/lease/bind":
                status, result = arbiter.bind_lease(str(body.get("lease_id") or ""), int(body.get("pid") or 0))
                self._send(status, result)
            elif path == "/v1/lease/heartbeat":
                status, result = arbiter.heartbeat_lease(str(body.get("lease_id") or ""))
                self._send(status, result)
            elif path == "/v1/lease/release":
                status, result = arbiter.release_lease(str(body.get("lease_id") or ""))
                self._send(status, result)
            elif path == "/v1/providers":
                arbiter.set_providers(body.get("providers") or [])
                self._send(200, {"ok": True})
            elif path == "/v1/config":
                self._send(200, {"ok": True, "config": arbiter.apply_config(body)})
            else:
                self._send(404, {"ok": False, "error": "not found"})

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-Memory GPU Guard — autonomous VRAM arbiter")
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--port", type=int, default=int(os.environ.get("GPU_GUARD_PORT", DEFAULT_PORT)))
    parser.add_argument("--poll-interval-ms", type=int, default=2000)
    args = parser.parse_args()
    default_runtime = ((Path(os.environ["LOCALAPPDATA"]) / "GpuGuard") if os.environ.get("LOCALAPPDATA")
                       else (Path.home() / ".gpu-guard"))
    runtime_dir = Path(args.runtime_dir or os.environ.get("GPU_GUARD_RUNTIME_DIR") or default_runtime)
    arbiter = Arbiter(runtime_dir, {"pollIntervalMs": args.poll_interval_ms}, args.port)
    try:
        server = GuardHTTPServer(("127.0.0.1", args.port), make_handler(arbiter))
    except OSError as exc:
        # Another instance owns the single arbiter port.  This is normal when
        # both Task Scheduler and the DSH bridge race to start the daemon.
        arbiter.runtime.log(f"[arbiter] port {args.port} unavailable: {error_text(exc)}")
        return 0
    arbiter.runtime.write_json(arbiter.runtime.endpoint_path, {"port": args.port, "pid": os.getpid(), "version": VERSION, "runtimeDir": str(runtime_dir)})
    monitor = MonitorThread(arbiter)
    monitor.start()
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop()
        monitor.join(timeout=3)
        server.server_close()
        try:
            if arbiter.runtime.endpoint_path.exists():
                endpoint = json.loads(arbiter.runtime.endpoint_path.read_text(encoding="utf-8"))
                if endpoint.get("pid") == os.getpid():
                    arbiter.runtime.endpoint_path.unlink()
        except OSError:
            pass
        arbiter.runtime.log("[arbiter] stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
