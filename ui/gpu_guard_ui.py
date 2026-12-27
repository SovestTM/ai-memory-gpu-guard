#!/usr/bin/env python3
"""GPU Guard desktop dashboard and native Windows tray indicator.

The UI uses only Tkinter (stdlib) and Win32 APIs through ctypes. It talks to
the local authenticated arbiter API; closing the window hides it to the tray.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
import webbrowser

UI_DIR = Path(__file__).resolve().parent
ROOT_DIR = UI_DIR.parent
ASSETS = UI_DIR / "assets"
sys.path.insert(0, str(ROOT_DIR / "client"))
import gpu_guard_client as guard  # noqa: E402
import updater  # noqa: E402

# Palette: cool dark slate with a single warm status accent.
BG = "#0B1220"
SIDEBAR = "#0F172A"
CARD = "#111C2E"
CARD_ALT = "#162338"
BORDER = "#22314A"
TEXT = "#F1F5F9"
MUTED = "#94A3B8"
SUBTLE = "#64748B"
GREEN = "#34D399"
GREEN_DARK = "#059669"
AMBER = "#FBBF24"
RED = "#F87171"
RED_DARK = "#B91C1C"
BLUE = "#60A5FA"
SLATE = "#94A3B8"
FONT = "Segoe UI"
FONT_MONO = "Cascadia Mono"
APP_VERSION = "2.1.3"
APP_UPDATED_AT = "2026-12-27T12:43:12+03:00"
APP_REPO_URL = "https://github.com/SovestTM/ai-memory-gpu-guard"
APP_AUTHOR = "SovestTM"
APP_USER_MODEL_ID = "SovestTM.GPUGuard.Desktop"


def register_app_identity() -> None:
    """Register the friendly name and icon for the process AppUserModelID."""
    if os.name != "nt":
        return
    try:
        import winreg
    except ImportError:
        return
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Classes\AppUserModelId\{APP_USER_MODEL_ID}",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "GPU Guard")
            winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, str(ASSETS / "app.png"))
            winreg.SetValueEx(key, "ShowInSettings", 0, winreg.REG_DWORD, 1)
    except OSError:
        pass


def register_tray_notification_identity(executable: str | None = None) -> int:
    """Give Windows 11 tray balloons the friendly name and icon of this app.

    Shell_NotifyIcon balloons are filed under NotifyIconGeneratedAumid_<key>.
    Windows lists that tray key in Control Panel\\NotifyIconSettings together
    with the executable and its initial tooltip. Register the display name and
    icon under the generated identity so the notification header says
    "GPU Guard" instead of "Python".
    """
    if os.name != "nt":
        return 0
    try:
        import winreg
    except ImportError:
        return 0
    target = os.path.normcase(os.path.normpath(executable or sys.executable))
    icon = str(ASSETS / "app.png")
    branded = 0
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\NotifyIconSettings")
    except OSError:
        return 0
    with root:
        index = 0
        while True:
            try:
                tray_key = winreg.EnumKey(root, index)
                index += 1
            except OSError:
                break
            try:
                with winreg.OpenKey(root, tray_key) as item:
                    exe = winreg.QueryValueEx(item, "ExecutablePath")[0]
                    tooltip = winreg.QueryValueEx(item, "InitialTooltip")[0]
            except OSError:
                continue
            if not isinstance(exe, str) or not isinstance(tooltip, str):
                continue
            if os.path.normcase(os.path.normpath(exe)) != target or not tooltip.startswith("GPU Guard"):
                continue
            aumid = f"NotifyIconGeneratedAumid_{tray_key}"
            try:
                with winreg.CreateKeyEx(
                    winreg.HKEY_CURRENT_USER,
                    rf"Software\Classes\AppUserModelId\{aumid}",
                    0,
                    winreg.KEY_SET_VALUE,
                ) as key:
                    winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "GPU Guard")
                    winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, icon)
                    winreg.SetValueEx(key, "ShowInSettings", 0, winreg.REG_DWORD, 1)
                branded += 1
            except OSError:
                continue
    return branded


def ensure_tray_notification_identity(executable: str | None = None) -> bool:
    """Wait briefly for the tray key Windows creates when the icon is added."""
    for attempt in range(20):
        if register_tray_notification_identity(executable):
            return True
        if attempt < 19:
            time.sleep(0.05)
    return False


# ───────────────────────── native Windows notification-area icon ─────────────────────────

if os.name == "nt":
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_NULL = 0x0000
    WM_APP = 0x8000
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
    NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
    NIIF_INFO = 0x1
    MF_STRING, MF_SEPARATOR, MF_GRAYED, MF_DISABLED = 0x0, 0x800, 0x1, 0x2
    TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100
    IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10

    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
            ("uCallbackMessage", wt.UINT), ("hIcon", wt.HANDLE), ("szTip", wt.WCHAR * 128),
            ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
            ("uTimeoutOrVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD),
            ("guidItem", _GUID), ("hBalloonIcon", wt.HANDLE),
        ]

    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wt.UINT), ("lpfnWndProc", _WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE),
            ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR),
        ]

    class _MSG(ctypes.Structure):
        _fields_ = [("hwnd", wt.HWND), ("message", wt.UINT), ("wParam", wt.WPARAM), ("lParam", wt.LPARAM),
                    ("time", wt.DWORD), ("pt", wt.POINT)]


class NativeTray:
    """Own hidden message window and a real Shell_NotifyIconW tray item."""

    def __init__(self, commands: queue.Queue):
        if os.name != "nt":
            raise RuntimeError("Native tray is implemented for Windows")
        self.commands = commands
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        for fn, argtypes, restype in [
            (self.kernel32.GetModuleHandleW, [wt.LPCWSTR], wt.HMODULE),
            (self.user32.RegisterClassW, [ctypes.POINTER(_WNDCLASSW)], wt.ATOM),
            (self.user32.CreateWindowExW, [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID], wt.HWND),
            (self.user32.DefWindowProcW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], ctypes.c_ssize_t),
            (self.user32.DestroyWindow, [wt.HWND], wt.BOOL),
            (self.user32.RegisterWindowMessageW, [wt.LPCWSTR], wt.UINT),
            (self.user32.LoadImageW, [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT], wt.HANDLE),
            (self.user32.DestroyIcon, [wt.HICON], wt.BOOL),
            (self.user32.GetSystemMetrics, [ctypes.c_int], ctypes.c_int),
            (self.user32.CreatePopupMenu, [], wt.HMENU),
            (self.user32.AppendMenuW, [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR], wt.BOOL),
            (self.user32.SetForegroundWindow, [wt.HWND], wt.BOOL),
            (self.user32.GetCursorPos, [ctypes.POINTER(wt.POINT)], wt.BOOL),
            (self.user32.TrackPopupMenuEx, [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID], wt.BOOL),
            (self.user32.DestroyMenu, [wt.HMENU], wt.BOOL),
            (self.user32.PostMessageW, [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], wt.BOOL),
            (self.user32.PostQuitMessage, [ctypes.c_int], None),
            (self.user32.GetMessageW, [ctypes.POINTER(_MSG), wt.HWND, wt.UINT, wt.UINT], wt.BOOL),
            (self.user32.TranslateMessage, [ctypes.POINTER(_MSG)], wt.BOOL),
            (self.user32.DispatchMessageW, [ctypes.POINTER(_MSG)], ctypes.c_ssize_t),
            (self.user32.UnregisterClassW, [wt.LPCWSTR, wt.HINSTANCE], wt.BOOL),
            (self.shell32.Shell_NotifyIconW, [wt.DWORD, ctypes.POINTER(_NOTIFYICONDATAW)], wt.BOOL),
        ]:
            fn.argtypes = argtypes
            fn.restype = restype
        self.hinst = self.kernel32.GetModuleHandleW(None)
        self.class_name = f"GpuGuardTray_{os.getpid()}"
        self.callback_message = WM_APP + 21
        self.taskbar_created = self.user32.RegisterWindowMessageW("TaskbarCreated")
        self.hwnd = None
        self.nid = None
        self.state = "slate"
        self.paused = False
        self.tooltip = "GPU Guard — подключение…"
        self.hicon = None
        self._ready = threading.Event()
        self._init_error = None
        self.thread = threading.Thread(target=self._message_loop, name="GpuGuardTray", daemon=True)
        self.thread.start()
        if not self._ready.wait(4):
            raise OSError("Tray thread did not start")
        if self._init_error:
            raise OSError(f"Tray initialisation failed: {self._init_error}")

    def _run_tray(self) -> None:
        """Create and own the message-only window on the thread pumping its messages."""
        try:
            self._proc_ref = _WNDPROC(self._window_proc)
            wc = _WNDCLASSW()
            wc.lpfnWndProc = self._proc_ref
            wc.hInstance = self.hinst
            wc.lpszClassName = self.class_name
            if not self.user32.RegisterClassW(ctypes.byref(wc)):
                raise OSError("RegisterClassW failed")
            hwnd_message = wt.HWND(-3)
            self.hwnd = self.user32.CreateWindowExW(0, self.class_name, "GPU Guard tray", 0, 0, 0, 0, 0, hwnd_message, None, self.hinst, None)
            if not self.hwnd:
                raise OSError("CreateWindowExW failed")
            self.nid = _NOTIFYICONDATAW()
            self.nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            self.nid.hWnd = self.hwnd
            self.nid.uID = 1
            self.nid.uCallbackMessage = self.callback_message
            self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            self._apply_icon("slate", add=True)
        except Exception as exc:
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()
        self._message_loop()

    def _icon_path(self, state: str) -> str:
        return str(ASSETS / f"tray-{state}.ico")

    def _apply_icon(self, state: str, add: bool = False, info: tuple[str, str] | None = None) -> None:
        cx = self.user32.GetSystemMetrics(49) or 16  # SM_CXSMICON
        cy = self.user32.GetSystemMetrics(50) or 16
        new_icon = self.user32.LoadImageW(None, self._icon_path(state), IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
        if not new_icon:
            return
        old_icon = self.hicon
        self.hicon = new_icon
        self.nid.hIcon = new_icon
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.nid.szTip = self.tooltip[:127]
        if info:
            self.nid.uFlags |= NIF_INFO
            self.nid.szInfoTitle = info[0][:63]
            self.nid.szInfo = info[1][:255]
            self.nid.dwInfoFlags = NIIF_INFO
        ok = self.shell32.Shell_NotifyIconW(NIM_ADD if add or not getattr(self, "_added", False) else NIM_MODIFY, ctypes.byref(self.nid))
        if ok:
            self._added = True
        if old_icon and old_icon != new_icon:
            self.user32.DestroyIcon(old_icon)

    def set_state(self, state: str, tooltip: str, paused: bool = False) -> None:
        self.paused = paused
        self.tooltip = tooltip
        if state != self.state or getattr(self, "_last_tip", None) != tooltip:
            self.state = state
            self._last_tip = tooltip
            if getattr(self, "_added", False):
                self._apply_icon(state)

    def notify(self, title: str, text: str) -> None:
        ensure_tray_notification_identity()
        self._apply_icon(self.state, info=(title, text))

    def _message_loop(self) -> None:
        if self.hwnd is None:
            self._run_tray()
            return
        msg = _MSG()
        while self.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            self.user32.TranslateMessage(ctypes.byref(msg))
            self.user32.DispatchMessageW(ctypes.byref(msg))

    def _window_proc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == self.callback_message:
                event = int(lparam) & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.commands.put(("tray", "show"))
                elif event == WM_RBUTTONUP:
                    self._popup_menu(hwnd)
                return 0
            if msg == self.taskbar_created:
                self._added = False
                self._apply_icon(self.state, add=True)
                return 0
            if msg == WM_CLOSE:
                self.user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                self.user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return self.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup_menu(self, hwnd) -> None:
        menu = self.user32.CreatePopupMenu()
        self.user32.AppendMenuW(menu, MF_STRING | MF_DISABLED | MF_GRAYED, 0, "GPU Guard")
        self.user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        self.user32.AppendMenuW(menu, MF_STRING, 1, "Открыть окно")
        self.user32.AppendMenuW(menu, MF_STRING, 2, "Возобновить контроль" if self.paused else "Приостановить контроль")
        self.user32.AppendMenuW(menu, MF_STRING, 3, "Настройки…")
        self.user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        self.user32.AppendMenuW(menu, MF_STRING, 4, "Выход")
        point = wt.POINT()
        self.user32.GetCursorPos(ctypes.byref(point))
        self.user32.SetForegroundWindow(hwnd)
        command = self.user32.TrackPopupMenuEx(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, point.x, point.y, hwnd, None)
        self.user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        self.user32.DestroyMenu(menu)
        if command:
            self.commands.put(("tray", {1: "show", 2: "pause", 3: "settings", 4: "quit"}.get(int(command), "")))

    def stop(self) -> None:
        try:
            if getattr(self, "_added", False):
                self.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
                self._added = False
            if self.hwnd:
                self.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            if self.hicon:
                self.user32.DestroyIcon(self.hicon)
                self.hicon = None
        except Exception:
            pass


def fmt_mib(value) -> str:
    try:
        return f"{float(value):.1f}".replace(".", ",") + " МиБ"
    except (TypeError, ValueError):
        return "—"


def format_updated_at(value: str) -> str:
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%d.%m.%Y · %H:%M")
    except (TypeError, ValueError):
        return str(value)


def repository_updated_at() -> str:
    """Use the local commit time when the draft is running from a checkout."""
    if (ROOT_DIR / ".git").exists():
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            result = subprocess.run(
                ["git", "-C", str(ROOT_DIR), "log", "-1", "--format=%cI"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", timeout=2.0, **kwargs,
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return APP_UPDATED_AT


def apply_window_icon(root: tk.Tk, icon_path: Path) -> None:
    """Set the real Win32 big/small icons (taskbar, Alt+Tab and title bar)."""
    if os.name != "nt":
        return
    try:
        root.update_idletasks()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetParent.argtypes = [wt.HWND]
        user32.GetParent.restype = wt.HWND
        user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
        user32.LoadImageW.restype = wt.HANDLE
        user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        user32.SendMessageW.restype = ctypes.c_ssize_t
        frame = user32.GetParent(root.winfo_id()) or root.winfo_id()
        big = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, user32.GetSystemMetrics(11) or 32, user32.GetSystemMetrics(12) or 32, LR_LOADFROMFILE)
        small = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, user32.GetSystemMetrics(49) or 16, user32.GetSystemMetrics(50) or 16, LR_LOADFROMFILE)
        if big:
            user32.SendMessageW(frame, 0x0080, 1, big)   # WM_SETICON, ICON_BIG
        if small:
            user32.SendMessageW(frame, 0x0080, 0, small)  # WM_SETICON, ICON_SMALL
        root._guard_icon_handles = (big, small)
    except Exception:
        pass


def parse_names(text: str) -> list[str]:
    return sorted({part.strip().lower() for part in re.split(r"[,;\n]+", text) if part.strip()})


def human_log(lines: list[str]) -> list[tuple[str, str, str]]:
    """Turn technical daemon log lines into short human events (time, text, level)."""
    out: list[tuple[str, str, str]] = []
    for raw in lines:
        m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z?) (.*)$", raw)
        if not m:
            continue
        stamp, body = m.groups()
        try:
            parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            shown = parsed.astimezone().strftime("%H:%M:%S")
        except ValueError:
            shown = stamp[11:19]
        text, level = "", "muted"
        if body.startswith("[arbiter] HOLD detected "):
            text, level = "GPU занята: " + body.removeprefix("[arbiter] HOLD detected ") + " — выгружаю модели", "amber"
        elif body.startswith("[bridge] evicted "):
            text, level = "DSH Whisper выгружен из видеопамяти", "amber"
        elif body.startswith("[arbiter] RELEASE:"):
            text, level = "Приложения освободили GPU — возвращаю модели", "green"
        elif body.startswith("[bridge] restored availability"):
            text, level = "DSH Whisper снова готов к работе", "green"
        elif body.startswith("[evict] Jan ") and "method=tray-quit-graceful" in body:
            text, level = "Jan/Qwen закрыт штатно и сохранил кэш", "muted"
        elif body.startswith("[evict] Jan "):
            text, level = "Jan/Qwen закрыт аварийно, чтобы другое приложение получило VRAM", "amber"
        elif body.startswith("[restore] Jan relaunched"):
            text, level = "Jan перезапущен, Qwen возвращается", "green"
        elif "auto-relaunch skipped" in body:
            text, level = "Jan вернётся лениво при следующем запросе", "muted"
        elif body.startswith("[lease] granted "):
            cm = re.search(r"consumer=(\S+)", body)
            text, level = f"GPU-воркер {cm.group(1) if cm else ''} получил аренду", "muted"
        elif body.startswith("[lease] denied "):
            text, level = "GPU-воркеру отказано: GPU удерживается", "amber"
        elif body.startswith("[lease] released "):
            text, level = "GPU-воркер освободил аренду", "muted"
        elif body.startswith("[discover] AI runtime"):
            am = re.search(r"adapter=(\S+)", body)
            text, level = f"Найдена модель: {am.group(1) if am else 'ИИ-рантайм'}", "muted"
        elif body.startswith("[arbiter] start version="):
            vm = re.search(r"version=(\S+)", body)
            text, level = f"Арбитр запущен · версия {vm.group(1) if vm else ''}", "green"
        elif body.startswith("[arbiter] config updated:"):
            if "enabled=False" in body:
                text, level = "Контроль приостановлен", "amber"
            elif "enabled=True" in body and "persisted=True" in body:
                text, level = "Контроль возобновлён", "green"
            elif "persisted=True" in body:
                text, level = "Настройки сохранены", "green"
            else:
                text, level = "Настройки обновлены", "muted"
        elif body.startswith("[arbiter] GPU application ") or body.startswith("[arbiter] port ") or body.startswith("[bridge] loading") or body.startswith("[bridge] unloaded") or body.startswith("[bridge] started detached"):
            continue
        elif "error" in body.lower() or "failed" in body.lower() or "force-" in body:
            text, level = "Техническое замечание: " + body[:180], "red"
        else:
            continue
        out.append((shown, text, level))
    return out


JOURNAL_FILTERS = (("all", "Все"), ("gpu", "GPU"), ("control", "Контроль"), ("errors", "Ошибки"))


def journal_category(text: str, level: str) -> str:
    """Classify a human journal event for the quick filter chips."""
    if level == "red":
        return "errors"
    lower = text.lower()
    if any(word in lower for word in ("контроль", "настройк", "режим наблюдения", "арбитр запущен")):
        return "control"
    if any(word in lower for word in ("gpu", "видеопамят", "видеокарт", "vram", "модел", "аренд", "whisper", "jan", "qwen", "воркер")):
        return "gpu"
    return "other"


def filter_journal_events(events: list[tuple[str, str, str]], category: str = "all", query: str = "") -> list[tuple[str, str, str]]:
    needle = query.strip().lower()
    filtered = []
    for shown, text, level in events:
        if category != "all" and journal_category(text, level) != category:
            continue
        if needle and needle not in f"{shown} {text}".lower():
            continue
        filtered.append((shown, text, level))
    return filtered


def order_journal_events(events: list[tuple[str, str, str]], newest_first: bool = False) -> list[tuple[str, str, str]]:
    return list(reversed(events)) if newest_first else list(events)


def plural_ru(count: int, one: str, few: str, many: str) -> str:
    n = abs(int(count)) % 100
    if 11 <= n <= 14:
        return many
    n %= 10
    if n == 1:
        return one
    if 2 <= n <= 4:
        return few
    return many


SYSTEM_VRAM_PROCESSES = {
    "system", "registry", "memcompression", "csrss.exe", "winlogon.exe", "fontdrvhost.exe",
    "explorer.exe", "textinputhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe",
    "searchhost.exe", "shellhost.exe", "applicationframehost.exe", "lockapp.exe",
}

VRAM_COLUMNS = (
    ("name", "ПРОЦЕСС", 280, "w"),
    ("pid", "PID", 80, "w"),
    ("role", "РОЛЬ", 150, "w"),
    ("memory", "ВЫДЕЛЕННАЯ VRAM", 150, "e"),
)


def vram_process_rows(processes: list[dict], tracked_pids: set[int], model_pids: set[int]) -> list[dict]:
    """Prepare process rows for the VRAM tab and omit the double-counted DWM."""
    rows = []
    for item in processes or []:
        try:
            pid = int(item.get("pid"))
        except (TypeError, ValueError):
            continue
        name = str(item.get("name") or f"PID {pid}").strip()
        if name.lower() == "dwm.exe":
            continue
        if pid in tracked_pids:
            role, tag = "Под наблюдением", "tracked"
        elif pid in model_pids:
            role, tag = "ИИ-модель", "model"
        elif name.lower() in SYSTEM_VRAM_PROCESSES:
            role, tag = "Система", "system"
        else:
            role, tag = "Прочее", "other"
        try:
            memory = float(item.get("dedicatedMiB") or 0)
        except (TypeError, ValueError):
            memory = 0.0
        rows.append({"pid": pid, "name": name, "role": role, "tag": tag, "dedicatedMiB": memory})
    return sorted(rows, key=lambda row: (row["dedicatedMiB"], row["name"].lower()), reverse=True)


def sort_vram_rows(rows: list[dict], column: str = "memory", descending: bool = True) -> list[dict]:
    def key(row: dict):
        if column == "pid":
            return int(row.get("pid") or 0)
        if column == "memory":
            return float(row.get("dedicatedMiB") or 0)
        return str(row.get(column) or "").casefold()

    return sorted(rows, key=key, reverse=descending)


def vram_kill_block_reason(row: dict | None, protected_pids: set[int]) -> str:
    if not row:
        return ""
    if row.get("tag") == "system":
        return "Системный процесс защищён"
    try:
        pid = int(row.get("pid") or 0)
    except (TypeError, ValueError):
        return "Некорректный PID"
    if pid in protected_pids:
        return "Процесс GPU Guard защищён"
    return ""


class GpuGuardApp:
    def __init__(self, root: tk.Tk, tray: NativeTray | None, minimized: bool = False, initial_page: str = "overview", show_event: int | None = None):
        self.root = root
        self.tray = tray
        self.show_event = show_event
        self.queue: queue.Queue = tray.commands if tray else queue.Queue()
        self.running = True
        self.snapshot: dict | None = None
        self.connected = False
        self.last_snapshot_at = 0.0
        self.action_pending = False
        self.about_popup = None
        self.about_icon = None
        self.journal_events: list[tuple[str, str, str]] = []
        self.journal_filter = "all"
        self.journal_query = tk.StringVar(value="")
        self.journal_newest_first = False
        self.vram_sort_column = "memory"
        self.vram_sort_desc = True
        self.vram_selected_pid: int | None = None
        self.vram_rows_by_pid: dict[int, dict] = {}
        self.vram_item_by_pid: dict[int, str] = {}
        self.vram_kill_popup = None
        self.current_page = "overview"
        self.settings_initialized = False
        self.settings_dirty = False
        self.ui_settings_path = guard.runtime_dir() / "ui-settings.json"
        self.auto_update_enabled = False
        self.update_checking = False
        self.update_installing = False
        self.update_result: dict | None = None
        self._load_update_settings()
        self.toast_token = 0
        self._last_log_sig = None
        self.status_accent = SLATE
        self._setup_window()
        self._build_sidebar()
        self._build_main()
        self.root.bind_all("<Button-1>", self._close_about_if_outside, add="+")
        self.root.bind_all("<Escape>", lambda _event: self._close_about(), add="+")
        self._show_page(initial_page if initial_page in self.pages else "overview")
        self.poll_stop = threading.Event()
        threading.Thread(target=self._poll_loop, name="GpuGuardUiPoll", daemon=True).start()
        self.root.after(80, self._drain_queue)
        self.root.after(5000, self._startup_update_check)
        self.root.after(6 * 60 * 60 * 1000, self._auto_update_tick)
        if self.show_event:
            self.root.after(150, self._poll_show_event)
        if minimized:
            self.root.withdraw()
        else:
            # Render the complete dashboard while still hidden. Reveal it only
            # once the Tk event loop is running, so Windows never maps a blank
            # black top-level while widgets are still being painted.
            self.root.update_idletasks()
            self.root.after(80, self.show_window)

    # ── window geometry ──
    def _setup_window(self) -> None:
        root = self.root
        root.title("GPU Guard")
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.hide_window)
        root.minsize(1040, 700)
        width, height = 1180, 790
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        x, y = max(0, (sw - width) // 2), max(0, (sh - height) // 2 - 20)
        root.geometry(f"{width}x{height}+{x}+{y}")
        apply_window_icon(root, ASSETS / "app.ico")
        root.option_add("*Font", (FONT, 10))
        self.fonts = {
            "brand": tkfont.Font(family=FONT, size=15, weight="bold"),
            "h1": tkfont.Font(family=FONT, size=25, weight="bold"),
            "h2": tkfont.Font(family=FONT, size=14, weight="bold"),
            "nav": tkfont.Font(family=FONT, size=11, weight="bold"),
            "body": tkfont.Font(family=FONT, size=10),
            "small": tkfont.Font(family=FONT, size=9),
            "metric": tkfont.Font(family=FONT, size=23, weight="bold"),
            "button": tkfont.Font(family=FONT, size=10, weight="bold"),
            "mono": tkfont.Font(family=FONT_MONO, size=9),
        }

    # ── sidebar ──
    def _build_sidebar(self) -> None:
        self.sidebar = tk.Frame(self.root, bg=SIDEBAR, width=228)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        brand = tk.Frame(self.sidebar, bg=SIDEBAR)
        brand.pack(fill="x", padx=22, pady=(24, 8))
        self.brand_image = tk.PhotoImage(file=str(ASSETS / "app-42.png"))
        self.brand_icon = tk.Label(brand, image=self.brand_image, bg=SIDEBAR, bd=0)
        self.brand_icon.pack(side="left")
        titles = tk.Frame(brand, bg=SIDEBAR)
        titles.pack(side="left", padx=(10, 0))
        tk.Label(titles, text="GPU Guard", font=self.fonts["brand"], fg=TEXT, bg=SIDEBAR).pack(anchor="w")
        tk.Frame(self.sidebar, bg=BORDER, height=1).pack(fill="x", padx=22, pady=(18, 16))
        self.nav_items: dict[str, tk.Button] = {}
        self.nav_bars: dict[str, tk.Frame] = {}
        for key, label in [("overview", "Обзор"), ("vram", "Видеопамять"), ("models", "Модели"), ("leases", "Аренды"), ("journal", "Журнал"), ("settings", "Настройки")]:
            row = tk.Frame(self.sidebar, bg=SIDEBAR)
            row.pack(fill="x", padx=(0, 12), pady=2)
            bar = tk.Frame(row, bg=SIDEBAR, width=3, height=38)
            bar.pack(side="left", fill="y")
            bar.pack_propagate(False)
            btn = tk.Button(row, text=label, anchor="w", font=self.fonts["nav"], fg=MUTED, bg=SIDEBAR,
                            activebackground=CARD, activeforeground=TEXT, relief="flat", bd=0, highlightthickness=0,
                            padx=20, pady=9, cursor="hand2", command=lambda k=key: self._show_page(k))
            btn.pack(side="left", fill="x", expand=True)
            self.nav_items[key] = btn
            self.nav_bars[key] = bar
            btn.bind("<Enter>", lambda _e, k=key: self._hover_nav(k, True))
            btn.bind("<Leave>", lambda _e, k=key: self._hover_nav(k, False))
        footer = tk.Frame(self.sidebar, bg=SIDEBAR)
        footer.pack(side="bottom", fill="x", padx=22, pady=22)
        self.sidebar_dot = tk.Label(footer, text="●", font=(FONT, 11), fg=SLATE, bg=SIDEBAR)
        self.sidebar_dot.pack(side="left")
        footer_text = tk.Frame(footer, bg=SIDEBAR)
        footer_text.pack(side="left", padx=(7, 0))
        self.sidebar_state = tk.Label(footer_text, text="Подключение…", font=(FONT, 9, "bold"), fg=MUTED, bg=SIDEBAR)
        self.sidebar_state.pack(anchor="w")
        tk.Label(footer_text, text="Локальный арбитр", font=(FONT, 8), fg=SUBTLE, bg=SIDEBAR).pack(anchor="w")

    def _hover_nav(self, key: str, entering: bool) -> None:
        if key == self.current_page:
            return
        self.nav_items[key].configure(bg=CARD if entering else SIDEBAR, fg=TEXT if entering else MUTED)

    def _show_page(self, key: str) -> None:
        if key not in self.pages:
            return
        for name, frame in self.pages.items():
            if name == key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
            active = name == key
            self.nav_items[name].configure(bg=CARD if active else SIDEBAR, fg=TEXT if active else MUTED)
            self.nav_bars[name].configure(bg=self.status_accent if active else SIDEBAR)
        self.current_page = key
        self.page_title.configure(text={"overview": "Обзор", "vram": "Видеопамять", "models": "Модели", "leases": "Аренды", "journal": "Журнал событий", "settings": "Настройки"}[key])
        self.page_subtitle.configure(text={
            "overview": "Что сейчас происходит с видеопамятью",
            "vram": "Кто занимает видеокарту и как считаются цифры",
            "models": "Какие ИИ-модели найдены и находятся в видеопамяти",
            "leases": "Короткоживущие GPU-воркеры, получившие допуск",
            "journal": "Что арбитр сделал и почему",
            "settings": "Параметры сохраняются между перезапусками",
        }[key])
        if key == "journal":
            self._refresh_journal(force=True)
        if key == "settings" and not self.settings_dirty:
            self._load_settings_from_snapshot()

    # ── generic widgets ──
    def _button(self, parent, text, command, primary=False, accent=GREEN):
        bg = accent if primary else CARD_ALT
        fg = BG if primary else TEXT
        return tk.Button(parent, text=text, command=command, font=self.fonts["button"], bg=bg, fg=fg,
                         activebackground=GREEN_DARK if primary else BORDER, activeforeground=TEXT if not primary else BG,
                         relief="flat", bd=0, highlightthickness=0, padx=18, pady=10, cursor="hand2")

    def _card(self, parent, **kwargs):
        return tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, **kwargs)

    # ── main area ──
    def _build_main(self) -> None:
        self.main = tk.Frame(self.root, bg=BG)
        self.main.pack(side="left", fill="both", expand=True)
        top = tk.Frame(self.main, bg=BG)
        top.pack(fill="x", padx=30, pady=(24, 14))
        titles = tk.Frame(top, bg=BG)
        titles.pack(side="left")
        self.page_title = tk.Label(titles, text="Обзор", font=self.fonts["h1"], fg=TEXT, bg=BG)
        self.page_title.pack(anchor="w")
        self.page_subtitle = tk.Label(titles, text="", font=self.fonts["body"], fg=MUTED, bg=BG)
        self.page_subtitle.pack(anchor="w", pady=(2, 0))
        self.sync_label = tk.Button(
            top, text="Арбитр", font=self.fonts["small"], fg=MUTED, bg=BG,
            activebackground=CARD_ALT, activeforeground=TEXT, relief="flat", bd=0,
            highlightthickness=0, padx=6, pady=3, cursor="hand2", command=self.show_about,
        )
        self.sync_label.pack(side="right", anchor="ne", pady=(4, 0))
        self.content = tk.Frame(self.main, bg=BG)
        self.content.pack(fill="both", expand=True, padx=30, pady=(0, 24))
        self.pages: dict[str, tk.Frame] = {}
        for key in ("overview", "vram", "models", "leases", "journal", "settings"):
            self.pages[key] = tk.Frame(self.content, bg=BG)
        self._build_overview(self.pages["overview"])
        self._build_vram(self.pages["vram"])
        self._build_models(self.pages["models"])
        self._build_leases(self.pages["leases"])
        self._build_journal(self.pages["journal"])
        self._build_settings(self.pages["settings"])
        self.toast_label = tk.Label(self.root, text="", font=self.fonts["button"], bg=CARD_ALT, fg=TEXT, padx=18, pady=10)

    def _build_overview(self, page: tk.Frame) -> None:
        hero = self._card(page)
        hero.pack(fill="x")
        self.hero = hero
        inner = tk.Frame(hero, bg=CARD)
        inner.pack(fill="x", padx=24, pady=22)
        self.hero_dot = tk.Label(inner, text="●", font=(FONT, 34), fg=GREEN, bg=CARD)
        self.hero_dot.pack(side="left", padx=(0, 16))
        self.hero_badge = tk.Label(inner, text="ПОДКЛЮЧЕНИЕ", font=(FONT, 8, "bold"), fg=MUTED, bg=CARD_ALT, padx=12, pady=6)
        self.hero_badge.pack(side="right", anchor="n")
        texts = tk.Frame(inner, bg=CARD)
        texts.pack(side="left", fill="x", expand=True)
        self.hero_title = tk.Label(texts, text="Подключение к арбитру…", font=(FONT, 21, "bold"), fg=TEXT, bg=CARD)
        self.hero_title.pack(anchor="w")
        self.hero_subtitle = tk.Label(texts, text="Проверяю локальный API", font=self.fonts["body"], fg=MUTED, bg=CARD, justify="left", wraplength=620)
        self.hero_subtitle.pack(anchor="w", pady=(5, 0))
        metrics = tk.Frame(page, bg=BG)
        metrics.pack(fill="x", pady=14)
        metrics.grid_columnconfigure(0, weight=1, uniform="m")
        metrics.grid_columnconfigure(1, weight=1, uniform="m")
        metrics.grid_columnconfigure(2, weight=1, uniform="m")
        self.metric_values, self.metric_foot = {}, {}
        for col, (key, label, foot) in enumerate([
            ("vram", "ЗАНЯТО ПРОЦЕССАМИ", "выделенная VRAM"),
            ("models", "ИИ-МОДЕЛЕЙ В GPU", "найдено автоматически"),
            ("leases", "АКТИВНЫХ АРЕНД", "короткоживущие воркеры"),
        ]):
            card = self._card(metrics)
            card.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 7, 0 if col == 2 else 7))
            title_label = tk.Label(card, text=label, font=(FONT, 8, "bold"), fg=SUBTLE, bg=CARD)
            title_label.pack(anchor="w", padx=18, pady=(16, 0))
            value = tk.Label(card, text="—", font=self.fonts["metric"], fg=TEXT, bg=CARD)
            value.pack(anchor="w", padx=18, pady=(2, 0))
            foot_label = tk.Label(card, text=foot, font=self.fonts["small"], fg=MUTED, bg=CARD)
            foot_label.pack(anchor="w", padx=18, pady=(0, 15))
            self.metric_values[key] = value
            self.metric_foot[key] = foot_label
            target_page = {"vram": "vram", "models": "models", "leases": "leases"}.get(key)
            if target_page:
                for widget in (card, title_label, value, foot_label):
                    widget.configure(cursor="hand2")
                    widget.bind("<Button-1>", lambda _event, page=target_page: self._show_page(page))
        actions = tk.Frame(page, bg=BG)
        actions.pack(fill="x", pady=(0, 14))
        self.pause_button = self._button(actions, "Приостановить контроль", self.toggle_guard, primary=False)
        self.pause_button.pack(side="left")
        self._button(actions, "Настройки", lambda: self._show_page("settings")).pack(side="left", padx=(10, 0))
        self._button(actions, "Открыть журнал", lambda: self._show_page("journal")).pack(side="left", padx=(10, 0))
        self._button(actions, "Расшифровка VRAM", lambda: self._show_page("vram")).pack(side="left", padx=(10, 0))
        self.overview_note = tk.Label(actions, text="", font=self.fonts["small"], fg=SUBTLE, bg=BG)
        self.overview_note.pack(side="right", pady=8)
        watched = self._card(page)
        watched.pack(fill="both", expand=True)
        head = tk.Frame(watched, bg=CARD)
        head.pack(fill="x", padx=20, pady=(15, 5))
        tk.Label(head, text="Сейчас под наблюдением", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(side="left")
        self.watch_count = tk.Label(head, text="", font=self.fonts["small"], fg=MUTED, bg=CARD)
        self.watch_count.pack(side="right")
        self.watched_body = tk.Frame(watched, bg=CARD)
        self.watched_body.pack(fill="both", expand=True, padx=20, pady=(2, 14))

    def _build_vram(self, page: tk.Frame) -> None:
        summary = self._card(page)
        summary.pack(fill="x")
        head = tk.Frame(summary, bg=CARD)
        head.pack(fill="x", padx=22, pady=(16, 2))
        tk.Label(head, text="Кто занимает видеопамять", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(side="left")
        self.vram_updated = tk.Label(head, text="", font=self.fonts["small"], fg=SUBTLE, bg=CARD)
        self.vram_updated.pack(side="right")
        stats = tk.Frame(summary, bg=CARD)
        stats.pack(fill="x", padx=22, pady=(8, 8))
        for col in range(3):
            stats.grid_columnconfigure(col, weight=1, uniform="vram")
        self.vram_values: dict[str, tk.Label] = {}
        for col, (key, label, foot) in enumerate([
            ("total", "ЗАНЯТО ПРОЦЕССАМИ", "вся выделенная VRAM адаптера"),
            ("tracked", "ПОД НАБЛЮДЕНИЕМ", "GPU-приложения-кандидаты"),
            ("other", "ВНЕ НАБЛЮДЕНИЯ", "модели, другие процессы и система"),
        ]):
            cell = tk.Frame(stats, bg=CARD)
            cell.grid(row=0, column=col, sticky="w", padx=(0 if col == 0 else 16, 0))
            tk.Label(cell, text=label, font=(FONT, 8, "bold"), fg=SUBTLE, bg=CARD).pack(anchor="w")
            value = tk.Label(cell, text="—", font=(FONT, 21, "bold"), fg=TEXT, bg=CARD)
            value.pack(anchor="w", pady=(2, 0))
            tk.Label(cell, text=foot, font=self.fonts["small"], fg=MUTED, bg=CARD).pack(anchor="w")
            self.vram_values[key] = value
        tk.Label(
            summary,
            text="«Занято процессами» — вся выделенная видеопамять адаптера по данным Windows. «Под наблюдением» — только GPU-приложения-кандидаты: они превысили порог или указаны в списке наблюдения. Остальное занимают ИИ-модели, другие программы и система. DWM не включён в список: Windows учитывает в нём общие поверхности окон, поэтому его цифра пересекается с памятью остальных процессов.",
            font=self.fonts["small"], fg=MUTED, bg=CARD, wraplength=640, justify="left",
        ).pack(anchor="w", padx=22, pady=(0, 16))

        table = self._card(page)
        table.pack(fill="both", expand=True, pady=(14, 0))
        table_head = tk.Frame(table, bg=CARD)
        table_head.pack(fill="x", padx=20, pady=(15, 8))
        tk.Label(table_head, text="Процессы в видеопамяти", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(side="left")
        self.vram_action_hint = tk.Label(table_head, text="", font=self.fonts["small"], fg=SUBTLE, bg=CARD)
        self.vram_action_hint.pack(side="left", padx=(14, 0))
        self.vram_kill_button = self._button(table_head, "Завершить процесс", self._confirm_vram_kill, primary=False)
        self.vram_kill_button.pack(side="right")
        self.vram_kill_button.configure(state="disabled")
        self.vram_count = tk.Label(table_head, text="", font=self.fonts["small"], fg=SUBTLE, bg=CARD)
        self.vram_count.pack(side="right", padx=(0, 12))
        wrap = tk.Frame(table, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=16, pady=(0, 14))
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Guard.Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT,
                        rowheight=30, borderwidth=0, relief="flat", bordercolor=CARD,
                        lightcolor=CARD, darkcolor=CARD, font=self.fonts["body"])
        style.map("Guard.Treeview", background=[("selected", CARD_ALT)], foreground=[("selected", TEXT)])
        style.configure("Guard.Treeview.Heading", background=CARD_ALT, foreground=MUTED,
                        relief="flat", borderwidth=0, font=(FONT, 8, "bold"))
        style.map("Guard.Treeview.Heading", background=[("active", BORDER)], foreground=[("active", TEXT)])
        self.vram_tree = ttk.Treeview(
            wrap, columns=("name", "pid", "role", "memory"), show="headings",
            style="Guard.Treeview", height=8, selectmode="browse",
        )
        for column, title, width, anchor in VRAM_COLUMNS:
            self.vram_tree.heading(column, text=title, anchor=anchor, command=lambda c=column: self._sort_vram_by(c))
            self.vram_tree.column(column, width=width, minwidth=60, anchor=anchor, stretch=(column == "name"))
        self.vram_tree.tag_configure("tracked", foreground=AMBER)
        self.vram_tree.tag_configure("model", foreground=GREEN)
        self.vram_tree.tag_configure("system", foreground=MUTED)
        self.vram_tree.tag_configure("other", foreground=TEXT)
        scroll = ttk.Scrollbar(wrap, command=self.vram_tree.yview, orient="vertical", style="Guard.Vertical.TScrollbar")
        self.vram_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.vram_tree.pack(side="left", fill="both", expand=True)
        self.vram_tree.bind("<<TreeviewSelect>>", self._on_vram_select)
        self._paint_vram_headings()

    def _build_models(self, page: tk.Frame) -> None:
        card = self._card(page)
        card.pack(fill="x")
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=22, pady=(17, 0))
        tk.Label(head, text="Сейчас в видеопамяти", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(side="left")
        self.models_count = tk.Label(head, text="", font=self.fonts["small"], fg=MUTED, bg=CARD)
        self.models_count.pack(side="right")
        self.models_body = tk.Frame(card, bg=CARD)
        self.models_body.pack(fill="x", padx=22, pady=(8, 16))
        providers = self._card(page)
        providers.pack(fill="x", pady=14)
        tk.Label(providers, text="Под управлением интеграций", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(anchor="w", padx=22, pady=(17, 4))
        self.providers_body = tk.Frame(providers, bg=CARD)
        self.providers_body.pack(fill="x", padx=22, pady=(4, 16))

    def _build_leases(self, page: tk.Frame) -> None:
        leases = self._card(page)
        leases.pack(fill="both", expand=True)
        tk.Label(leases, text="Аренды GPU для коротких задач", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(anchor="w", padx=22, pady=(17, 4))
        self.leases_body = tk.Frame(leases, bg=CARD)
        self.leases_body.pack(fill="both", expand=True, padx=22, pady=(4, 16))

    def _build_journal(self, page: tk.Frame) -> None:
        card = self._card(page)
        card.pack(fill="both", expand=True)
        head = tk.Frame(card, bg=CARD)
        head.pack(fill="x", padx=20, pady=(15, 8))
        tk.Label(head, text="Последние события", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(side="left")
        self.journal_sort_button = tk.Button(
            head, text="новые снизу ↓", font=self.fonts["small"], fg=MUTED, bg=CARD,
            activebackground=CARD_ALT, activeforeground=TEXT, relief="flat", bd=0,
            highlightthickness=0, padx=6, pady=2, cursor="hand2",
            command=self._toggle_journal_order,
        )
        self.journal_sort_button.pack(side="right")
        filters = tk.Frame(card, bg=CARD)
        filters.pack(fill="x", padx=18, pady=(0, 10))
        self.journal_filter_buttons: dict[str, tk.Button] = {}
        for key, label in JOURNAL_FILTERS:
            btn = tk.Button(
                filters, text=label, font=self.fonts["small"], fg=MUTED, bg=CARD_ALT,
                activebackground=BORDER, activeforeground=TEXT, relief="flat", bd=0,
                highlightthickness=0, padx=11, pady=5, cursor="hand2",
                command=lambda k=key: self._set_journal_filter(k),
            )
            btn.pack(side="left", padx=(0, 6))
            self.journal_filter_buttons[key] = btn
        self.journal_count = tk.Label(filters, text="", font=self.fonts["small"], fg=SUBTLE, bg=CARD)
        self.journal_count.pack(side="left", padx=(8, 0))
        search = tk.Entry(
            filters, textvariable=self.journal_query, width=24, font=self.fonts["small"],
            bg=CARD_ALT, fg=TEXT, insertbackground=TEXT, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=BORDER, highlightcolor=GREEN,
        )
        search.pack(side="right", padx=(7, 0), ipady=5)
        tk.Label(filters, text="Поиск:", font=self.fonts["small"], fg=MUTED, bg=CARD).pack(side="right")
        search.bind("<KeyRelease>", lambda _e: self._render_journal())
        self._paint_journal_filters()
        wrap = tk.Frame(card, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=16, pady=(0, 16))
        self.journal_text = tk.Text(wrap, bg=CARD, fg=TEXT, relief="flat", bd=0, highlightthickness=0, wrap="word",
                                    font=self.fonts["body"], padx=8, pady=6, spacing1=4, spacing3=5, cursor="arrow")
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Guard.Vertical.TScrollbar", background="#334155", troughcolor=CARD, bordercolor=CARD,
                        darkcolor="#334155", lightcolor="#334155", arrowcolor=MUTED, relief="flat", gripcount=0)
        scroll = ttk.Scrollbar(wrap, command=self.journal_text.yview, orient="vertical", style="Guard.Vertical.TScrollbar")
        self.journal_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.journal_text.pack(side="left", fill="both", expand=True)
        self.journal_text.tag_configure("time", foreground=SUBTLE, font=self.fonts["mono"])
        self.journal_text.tag_configure("muted", foreground=MUTED)
        self.journal_text.tag_configure("green", foreground=GREEN)
        self.journal_text.tag_configure("amber", foreground=AMBER)
        self.journal_text.tag_configure("red", foreground=RED)

    def _build_settings(self, page: tk.Frame) -> None:
        card = self._card(page)
        card.pack(fill="both", expand=True)
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="both", expand=True, padx=24, pady=18)
        body.grid_columnconfigure(1, weight=1)
        self.var_enabled = tk.BooleanVar(value=True)
        self.var_dry = tk.BooleanVar(value=False)
        self.var_threshold = tk.StringVar(value="384")
        self.var_delay = tk.StringVar(value="5")
        self.var_watch = tk.StringVar(value="")
        self.var_exclude = tk.StringVar(value="")
        self.var_auto_update = tk.BooleanVar(value=self.auto_update_enabled)

        def check(row, text, desc, variable):
            cb = tk.Checkbutton(body, text=text, variable=variable, font=self.fonts["body"], fg=TEXT, bg=CARD,
                                activebackground=CARD, activeforeground=TEXT, selectcolor=BG, highlightthickness=0,
                                bd=0, anchor="w", padx=0, pady=4, cursor="hand2", command=lambda: setattr(self, "settings_dirty", True))
            cb.grid(row=row, column=0, columnspan=2, sticky="w", pady=(0, 0))
            tk.Label(body, text=desc, font=self.fonts["small"], fg=MUTED, bg=CARD).grid(row=row + 1, column=0, columnspan=2, sticky="w", padx=(24, 0), pady=(0, 10))

        check(0, "Контроль видеопамяти включён", "Снимай галочку только если хочешь временно разрешить моделям занимать GPU.", self.var_enabled)
        check(2, "Режим наблюдения (dry run)", "Арбитр увидит GPU-приложения и покажет их в журнале, но не будет выгружать модели.", self.var_dry)

        def field(row, label, desc, variable, width=14):
            tk.Label(body, text=label, font=self.fonts["body"], fg=TEXT, bg=CARD).grid(row=row, column=0, sticky="w", pady=(2, 0))
            entry = tk.Entry(body, textvariable=variable, width=width, font=self.fonts["body"], bg=CARD_ALT, fg=TEXT,
                             insertbackground=TEXT, relief="flat", bd=0, highlightthickness=1, highlightbackground=BORDER,
                             highlightcolor=GREEN, justify="left")
            entry.grid(row=row, column=1, sticky="w", padx=(20, 0), pady=(2, 0), ipady=6)
            tk.Label(body, text=desc, font=self.fonts["small"], fg=MUTED, bg=CARD).grid(row=row + 1, column=0, columnspan=2, sticky="w", pady=(1, 8))
            entry.bind("<KeyRelease>", lambda _e: setattr(self, "settings_dirty", True))
            return entry

        field(4, "Порог памяти процесса, МиБ", "Арбитр считает приложение активным, если оно заняло столько выделенной VRAM. По умолчанию 384.", self.var_threshold)
        field(6, "Пауза перед возвратом, секунд", "Сколько подождать после завершения приложения, прежде чем вернуть модели. По умолчанию 5.", self.var_delay)
        field(8, "Дополнительные приложения, EXE", "Через запятую. Например: MyGame.exe, blender.exe. Они выгружают модели сразу.", self.var_watch, width=66)
        field(10, "Исключения, EXE", "Через запятую. Эти программы арбитр не считает GPU-приложениями: Moonlight.exe, obs64.exe.", self.var_exclude, width=66)
        actions = tk.Frame(body, bg=CARD)
        actions.grid(row=12, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.save_button = self._button(actions, "Сохранить настройки", self.save_settings, primary=True)
        self.save_button.pack(side="left")
        self._button(actions, "Вернуть значения", self._reset_settings).pack(side="left", padx=(10, 0))
        self.settings_status = tk.Label(actions, text="", font=self.fonts["small"], fg=MUTED, bg=CARD)
        self.settings_status.pack(side="left", padx=(14, 0))
        tk.Label(body, text="Настройки сохраняются в settings.json и переживают перезапуск арбитра. Интервал опроса монитора применяется после перезапуска задачи.",
                 font=self.fonts["small"], fg=SUBTLE, bg=CARD, wraplength=760, justify="left").grid(row=13, column=0, columnspan=2, sticky="w", pady=(18, 0))
        tk.Frame(body, bg=BORDER, height=1).grid(row=14, column=0, columnspan=2, sticky="ew", pady=(12, 8))
        update_row = tk.Frame(body, bg=CARD)
        update_row.grid(row=15, column=0, columnspan=2, sticky="ew")
        self.auto_update_check = tk.Checkbutton(
            update_row, text="Автообновление", variable=self.var_auto_update, font=self.fonts["body"],
            fg=TEXT, bg=CARD, activebackground=CARD, activeforeground=TEXT, selectcolor=BG,
            highlightthickness=0, bd=0, anchor="w", padx=0, pady=4, cursor="hand2",
            command=self._toggle_auto_update,
        )
        self.auto_update_check.pack(side="left")
        self.update_install_button = self._button(update_row, "Установить обновление", self._manual_install_update, primary=False)
        self.update_install_button.pack(side="right")
        self.update_install_button.configure(state="disabled")
        self.update_check_button = self._button(update_row, "Проверить обновления", lambda: self._check_updates(auto=False), primary=False)
        self.update_check_button.pack(side="right", padx=(0, 8))
        self.update_status = tk.Label(body, text="", font=self.fonts["small"], fg=MUTED, bg=CARD, wraplength=760, justify="left")
        self.update_status.grid(row=16, column=0, columnspan=2, sticky="w", pady=(7, 0))
        self._show_update_idle_status()

    # ── data / polling ──
    def _poll_loop(self) -> None:
        while not self.poll_stop.is_set():
            snap = guard.get_status(timeout=1.2, autostart=False)
            self.queue.put(("snapshot", snap))
            self.poll_stop.wait(0.8)

    def _drain_queue(self) -> None:
        if not self.running:
            return
        try:
            while True:
                item = self.queue.get_nowait()
                kind = item[0]
                if kind == "snapshot":
                    self._apply_snapshot(item[1])
                elif kind == "tray":
                    self._handle_tray(item[1])
                elif kind == "action":
                    _, code, data, message = item
                    self.action_pending = False
                    self.save_button.configure(state="normal")
                    self.pause_button.configure(state="normal")
                    if code == 200:
                        self.toast(message, "green")
                        self.settings_status.configure(text=message, fg=GREEN)
                        if message.startswith("Настройки"):
                            self.settings_dirty = False
                    else:
                        error = (data.get("error") or data.get("raw") or f"HTTP {code}") if isinstance(data, dict) else str(data)
                        self.toast(f"Не получилось: {error}", "red")
                        self.settings_status.configure(text="Не удалось сохранить", fg=RED)
                elif kind == "action_error":
                    self.action_pending = False
                    self.save_button.configure(state="normal")
                    self.pause_button.configure(state="normal")
                    self.toast("Арбитр не ответил: " + str(item[1])[:120], "red")
                elif kind == "update_check":
                    self.update_checking = False
                    self._handle_update_check(item[1], bool(item[2]))
                elif kind == "update_install":
                    self.update_installing = False
                    self._handle_update_install(item[1])
                elif kind == "vram_kill":
                    self._handle_vram_kill(item[1])
        except queue.Empty:
            pass
        if self.running:
            self.root.after(80, self._drain_queue)

    def _handle_tray(self, command: str) -> None:
        if command == "show":
            self.show_window()
        elif command == "pause":
            self.toggle_guard()
        elif command == "settings":
            self.show_window()
            self._show_page("settings")
        elif command == "quit":
            self.quit_app()

    def show_about(self) -> None:
        if self.about_popup is not None:
            try:
                if self.about_popup.winfo_exists():
                    self._close_about()
                    return
            except tk.TclError:
                pass
            self.about_popup = None
        popup = tk.Toplevel(self.root)
        self.about_popup = popup
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.root)
        popup.configure(bg=BORDER)
        outer = tk.Frame(popup, bg=CARD)
        outer.pack(fill="both", expand=True, padx=1, pady=1)
        header = tk.Frame(outer, bg=CARD)
        header.pack(fill="x", padx=18, pady=(16, 12))
        self.about_icon = tk.PhotoImage(file=str(ASSETS / "app-42.png"))
        tk.Label(header, image=self.about_icon, bg=CARD, bd=0).pack(side="left")
        heading = tk.Frame(header, bg=CARD)
        heading.pack(side="left", padx=(12, 0))
        tk.Label(heading, text="GPU Guard", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(anchor="w")
        tk.Label(heading, text="Контроль видеопамяти", font=self.fonts["small"], fg=MUTED, bg=CARD).pack(anchor="w", pady=(1, 0))
        tk.Button(
            header, text="✕", font=self.fonts["body"], fg=MUTED, bg=CARD,
            activebackground=CARD_ALT, activeforeground=TEXT, relief="flat", bd=0,
            highlightthickness=0, padx=6, pady=2, cursor="hand2", command=self._close_about,
        ).pack(side="right", anchor="n")
        tk.Frame(outer, bg=BORDER, height=1).pack(fill="x", padx=18)
        body = tk.Frame(outer, bg=CARD)
        body.pack(fill="x", padx=18, pady=(12, 12))
        body.grid_columnconfigure(1, weight=1)
        version = str((self.snapshot or {}).get("version") or APP_VERSION)
        rows = [
            ("Версия", f"{version} · черновик интерфейса", False),
            ("Обновлён", format_updated_at(repository_updated_at()), False),
            ("Репозиторий", "SovestTM / ai-memory-gpu-guard", True),
            ("Автор", APP_AUTHOR, False),
            ("Лицензия", f"MIT © 2026 {APP_AUTHOR}", False),
        ]
        for index, (label, value, is_link) in enumerate(rows):
            tk.Label(body, text=label, font=self.fonts["small"], fg=SUBTLE, bg=CARD).grid(
                row=index, column=0, sticky="nw", padx=(0, 16), pady=4,
            )
            if is_link:
                tk.Button(
                    body, text=value, font=self.fonts["small"], fg=BLUE, bg=CARD,
                    activebackground=CARD, activeforeground="#93C5FD", relief="flat", bd=0,
                    highlightthickness=0, padx=0, pady=0, cursor="hand2",
                    command=lambda: webbrowser.open(APP_REPO_URL),
                ).grid(row=index, column=1, sticky="w", pady=1)
            else:
                tk.Label(body, text=value, font=self.fonts["small"], fg=TEXT, bg=CARD, anchor="w", justify="left").grid(
                    row=index, column=1, sticky="w", pady=4,
                )
        tk.Label(outer, text="Локальная черновая сборка · данные из репозитория", font=self.fonts["small"], fg=SUBTLE, bg=CARD).pack(
            anchor="w", padx=18, pady=(0, 14),
        )
        popup.bind("<Escape>", lambda _event: self._close_about())
        popup.protocol("WM_DELETE_WINDOW", self._close_about)
        popup.update_idletasks()
        width = max(420, outer.winfo_reqwidth() + 2)
        height = outer.winfo_reqheight() + 2
        right = self.sync_label.winfo_rootx() + self.sync_label.winfo_width()
        x = max(self.root.winfo_rootx() + 10, right - width)
        y = self.sync_label.winfo_rooty() + self.sync_label.winfo_height() + 14
        popup.geometry(f"{width}x{height}+{x}+{y}")
        popup.deiconify()
        popup.lift()
        try:
            popup.focus_force()
        except tk.TclError:
            pass

    def _close_about(self) -> None:
        popup = self.about_popup
        self.about_popup = None
        if popup is not None:
            try:
                popup.destroy()
            except tk.TclError:
                pass

    def _close_about_if_outside(self, event) -> None:
        popup = self.about_popup
        if popup is None:
            return
        try:
            if not popup.winfo_exists():
                self.about_popup = None
                return
        except tk.TclError:
            self.about_popup = None
            return
        if event.widget is self.sync_label:
            return
        widget = event.widget
        while widget is not None:
            if widget is popup:
                return
            widget = getattr(widget, "master", None)
        self._close_about()

    def _load_update_settings(self) -> None:
        try:
            data = json.loads(self.ui_settings_path.read_text(encoding="utf-8"))
            self.auto_update_enabled = bool(data.get("autoUpdate", False))
        except (OSError, ValueError):
            self.auto_update_enabled = False

    def _save_update_settings(self) -> None:
        try:
            self.ui_settings_path.parent.mkdir(parents=True, exist_ok=True)
            self.ui_settings_path.write_text(
                json.dumps({"autoUpdate": bool(self.auto_update_enabled)}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            if hasattr(self, "update_status"):
                self.update_status.configure(text=f"Не удалось сохранить настройку: {exc}", fg=RED)

    def _show_update_idle_status(self) -> None:
        if not hasattr(self, "update_status"):
            return
        if self.auto_update_enabled:
            text = "Автообновление включено · проверка при запуске и каждые 6 часов"
        else:
            text = "Автообновление выключено · проверку можно запустить вручную"
        self.update_status.configure(text=text, fg=MUTED)

    def _toggle_auto_update(self) -> None:
        self.auto_update_enabled = bool(self.var_auto_update.get())
        self._save_update_settings()
        self._show_update_idle_status()
        if self.auto_update_enabled:
            self.root.after(250, lambda: self._check_updates(auto=True))

    def _startup_update_check(self) -> None:
        if self.running and self.auto_update_enabled:
            self._check_updates(auto=True)

    def _auto_update_tick(self) -> None:
        if not self.running:
            return
        if self.auto_update_enabled and not self.update_checking and not self.update_installing:
            self._check_updates(auto=True)
        self.root.after(6 * 60 * 60 * 1000, self._auto_update_tick)

    def _check_updates(self, auto: bool = False) -> None:
        if self.update_checking or self.update_installing:
            return
        self.update_checking = True
        self.update_check_button.configure(state="disabled")
        self.update_install_button.configure(state="disabled")
        self.update_status.configure(text="Проверяю обновления на GitHub…", fg=MUTED)

        def work():
            result = updater.check_for_update(ROOT_DIR, APP_VERSION)
            self.queue.put(("update_check", result, auto))

        threading.Thread(target=work, name="GpuGuardUpdateCheck", daemon=True).start()

    def _handle_update_check(self, res: dict, auto: bool) -> None:
        self.update_checking = False
        self.update_check_button.configure(state="normal")
        if not res.get("ok"):
            self.update_status.configure(
                text="Не удалось проверить обновления: " + str(res.get("error") or "неизвестная ошибка")[:180],
                fg=RED,
            )
            self.update_install_button.configure(state="disabled")
            return
        self.update_result = res
        latest = str(res.get("latest_version") or "")
        current = str(res.get("current_version") or APP_VERSION)
        available = bool(res.get("update_available"))
        can_update = bool(res.get("can_update"))
        if not available:
            self.update_install_button.configure(state="disabled")
            if updater.version_is_newer(current, latest):
                text = f"Установлена более новая версия {current} (последний релиз {latest})"
            else:
                text = f"Установлена последняя версия {current}"
            self.update_status.configure(text=text, fg=GREEN)
            return
        if not can_update:
            reason = str(res.get("reason") or "установка недоступна")
            self.update_status.configure(
                text=f"Доступно обновление {latest}, но {reason} — установка недоступна.",
                fg=AMBER,
            )
            self.update_install_button.configure(state="disabled")
            return
        self.update_install_button.configure(state="normal")
        self.update_status.configure(text=f"Доступно обновление {latest}. Можно установить.", fg=AMBER)
        if auto and self.auto_update_enabled:
            if self.snapshot and (self.snapshot.get("held") or self.snapshot.get("evictionInProgress")):
                self.update_status.configure(
                    text=f"Доступно обновление {latest}. Установлю после завершения GPU-задачи.",
                    fg=AMBER,
                )
                self.root.after(60000, self._retry_auto_update)
            else:
                self._install_update(auto=True)

    def _retry_auto_update(self) -> None:
        if self.running and self.auto_update_enabled and not self.update_checking and not self.update_installing:
            self._check_updates(auto=True)

    def _manual_install_update(self) -> None:
        self._install_update(auto=False)

    def _install_update(self, auto: bool = False) -> None:
        if self.update_installing or not self.update_result:
            return
        if not self.update_result.get("update_available") or not self.update_result.get("can_update"):
            return
        tag = str(self.update_result.get("tag") or "")
        latest = str(self.update_result.get("latest_version") or tag)
        self.update_installing = True
        self.update_check_button.configure(state="disabled")
        self.update_install_button.configure(state="disabled")
        self.update_status.configure(text=f"Устанавливаю обновление {latest}…", fg=BLUE)

        def work():
            result = updater.install_update(ROOT_DIR, tag)
            self.queue.put(("update_install", result))

        threading.Thread(target=work, name="GpuGuardUpdateInstall", daemon=True).start()

    def _handle_update_install(self, res: dict) -> None:
        self.update_installing = False
        if not res.get("ok"):
            self.update_status.configure(
                text="Не удалось установить обновление: " + str(res.get("error") or "неизвестная ошибка")[:200],
                fg=RED,
            )
            self.update_check_button.configure(state="normal")
            return
        self.update_status.configure(text="Обновление установлено. Перезапускаю GPU Guard…", fg=GREEN)
        started = updater.launch_restart_helper(guard.runtime_dir())
        if not started:
            self.update_status.configure(
                text="Обновление установлено. Закройте и снова откройте GPU Guard.",
                fg=GREEN,
            )
            self.update_check_button.configure(state="normal")
            return
        self.root.after(900, self.quit_app)

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except tk.TclError:
            pass

    def _poll_show_event(self) -> None:
        """A second launch signals this event: bring the existing window back."""
        if not self.running or not self.show_event:
            return
        try:
            if ctypes.windll.kernel32.WaitForSingleObject(ctypes.c_void_p(self.show_event), 0) == 0:
                self.show_window()
        except Exception:
            pass
        self.root.after(180, self._poll_show_event)

    def hide_window(self) -> None:
        self._close_about()
        self._close_vram_kill_popup()
        self.root.withdraw()
        if self.tray:
            self.tray.notify("GPU Guard продолжает работать", "Арбитр остаётся в трее. Кликни по значку, чтобы открыть окно.")

    def quit_app(self) -> None:
        if not self.running:
            return
        self.running = False
        self.poll_stop.set()
        if self.tray:
            self.tray.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def toast(self, message: str, kind: str = "info") -> None:
        self.toast_token += 1
        token = self.toast_token
        palette = {"green": (GREEN_DARK, "#ECFDF5"), "red": (RED_DARK, "#FEF2F2"), "info": (CARD_ALT, TEXT)}
        bg, fg = palette.get(kind, palette["info"])
        self.toast_label.configure(text=message[:130], bg=bg, fg=fg)
        self.toast_label.place(relx=0.985, rely=0.975, anchor="se")
        self.toast_label.lift()
        self.root.after(3600, lambda: self.toast_label.place_forget() if self.toast_token == token else None)

    def _post_config(self, payload: dict, message: str) -> None:
        if self.action_pending:
            return
        self.action_pending = True
        self.pause_button.configure(state="disabled")
        self.save_button.configure(state="disabled")

        def work():
            try:
                code, data = guard._request("POST", "/v1/config", payload, timeout=4.0)
                self.queue.put(("action", code, data, message))
            except Exception as exc:
                self.queue.put(("action_error", str(exc)))
        threading.Thread(target=work, name="GpuGuardUiAction", daemon=True).start()

    def toggle_guard(self) -> None:
        if not self.snapshot or self.action_pending:
            return
        enabled = bool((self.snapshot.get("config") or {}).get("enabled", True))
        self._post_config({"persist": True, "enabled": not enabled}, "Контроль возобновлён" if not enabled else "Контроль приостановлен")

    # ── settings form ──
    def _load_settings_from_snapshot(self) -> None:
        if not self.snapshot:
            return
        cfg = self.snapshot.get("config") or {}
        persisted = self.snapshot.get("persistedConfig") or {}
        self.var_enabled.set(bool(cfg.get("enabled", True)))
        self.var_dry.set(bool(cfg.get("dryRun", False)))
        self.var_threshold.set(str(int(round(float(cfg.get("minProcessMemoryMiB", 384))))))
        self.var_delay.set(str(round(float(cfg.get("releaseDelayMs", 5000)) / 1000, 3)).rstrip("0").rstrip("."))
        self.var_watch.set(", ".join(persisted.get("watchNames", cfg.get("watchNames", []))))
        self.var_exclude.set(", ".join(persisted.get("excludeNames", [])))
        self.settings_dirty = False
        self.settings_initialized = True
        self.settings_status.configure(text="")

    def _reset_settings(self) -> None:
        self._load_settings_from_snapshot()
        self.settings_status.configure(text="Значения возвращены к текущим настройкам арбитра", fg=MUTED)

    def save_settings(self) -> None:
        if self.action_pending:
            return
        try:
            threshold = float(self.var_threshold.get().strip().replace(",", "."))
            if not (32 <= threshold <= 131072):
                raise ValueError("Порог должен быть от 32 до 131072 МиБ")
            delay = float(self.var_delay.get().strip().replace(",", "."))
            if not (0 <= delay <= 300):
                raise ValueError("Пауза должна быть от 0 до 300 секунд")
            threshold = int(round(threshold))
            delay_ms = int(round(delay * 1000))
        except ValueError:
            text = "Введите число в поля порога и паузы"
            self.settings_status.configure(text=text, fg=RED)
            self.toast(text, "red")
            return
        payload = {
            "persist": True,
            "enabled": bool(self.var_enabled.get()),
            "dryRun": bool(self.var_dry.get()),
            "minProcessMemoryMiB": threshold,
            "releaseDelayMs": delay_ms,
            "watchNames": parse_names(self.var_watch.get()),
            "excludeNames": parse_names(self.var_exclude.get()),
        }
        self._post_config(payload, "Настройки сохранены")

    # ── rendering ──
    @staticmethod
    def _clear(frame: tk.Frame) -> None:
        for child in frame.winfo_children():
            child.destroy()

    def _apply_snapshot(self, snap: dict | None) -> None:
        if snap is None:
            self.connected = False
            self.status_accent = RED
            self.sidebar_dot.configure(fg=RED)
            self.sidebar_state.configure(text="Нет связи")
            self.hero_dot.configure(fg=RED)
            self.hero_title.configure(text="Арбитр недоступен")
            self.hero_subtitle.configure(text="Проверь задачу AI-Memory-GpuGuard. Окно продолжит попытки подключения автоматически.")
            self.hero_badge.configure(text="НЕТ СВЯЗИ", fg=RED)
            self.overview_note.configure(text="")
            self._render_vram(None)
            self._paint_nav_accent()
            if self.tray:
                self.tray.set_state("red", "GPU Guard — арбитр недоступен", paused=False)
            return
        self.connected = True
        self.last_snapshot_at = time.monotonic()
        self.snapshot = snap
        cfg = snap.get("config") or {}
        enabled = bool(cfg.get("enabled", True))
        dry = bool(cfg.get("dryRun", False))
        held = bool(snap.get("held", False))
        monitor = snap.get("monitor", "unknown")
        reason = (snap.get("reason") or {}).get("text") or ""
        models = snap.get("discoveredModels") or []
        leases = snap.get("leases") or []
        tracked = snap.get("tracked") or []
        version = snap.get("version", "")
        accent, badge, tray_state, tray_tip = GREEN, "", "green", ""
        if not enabled:
            title, subtitle, accent, badge, tray_state = "Контроль приостановлен", "Модели сейчас не выгружаются. Нажми «Возобновить контроль», когда будешь готов.", SLATE, "ПАУЗА", "slate"
            tray_tip = "GPU Guard — контроль приостановлен"
        elif monitor != "running":
            if monitor in ("starting", "restarting"):
                title, subtitle, accent, badge, tray_state = "Арбитр запускается…", "Монитор GPU скоро начнёт наблюдение.", BLUE, "ЗАПУСК", "slate"
            else:
                title, subtitle, accent, badge, tray_state = "Монитор GPU недоступен", "Проверь журнал и задачу AI-Memory-GpuGuard. Новые GPU-модели не запускаются, пока монитор не восстановится.", RED, "ВНИМАНИЕ", "red"
            tray_tip = f"GPU Guard — {title.lower()}"
        elif held:
            title, subtitle, accent, badge, tray_state = "Видеокарта занята приложением", f"Сейчас: {reason}. Модели выгружены — новые ИИ-модели подождут освобождения видеокарты.", AMBER, "УДЕРЖАНИЕ", "amber"
            if snap.get("evictionInProgress"):
                subtitle = f"Сейчас: {reason}. Освобождаю видеопамять…"
            tray_tip = f"GPU Guard — GPU занята: {reason}"[:127]
        elif dry:
            title, subtitle, accent, badge, tray_state = "Режим наблюдения", "Арбитр замечает GPU-приложения и пишет их в журнал, но никого не выгружает.", BLUE, "DRY RUN", "green"
            tray_tip = "GPU Guard — режим наблюдения"
        else:
            title = "Видеокарта под контролем"
            if models:
                subtitle = "Модели и приложения занимают видеопамять — это нормально. Когда GPU понадобится другому приложению, арбитр освободит память и вернёт модели после его завершения."
            else:
                subtitle = "Модели сейчас не загружены. Когда GPU понадобится приложению, арбитр освободит память и снова разрешит моделям загрузку после его завершения."
            accent, badge = GREEN, "КОНТРОЛЬ АКТИВЕН"
            tray_tip = f"GPU Guard — под контролем · моделей: {len(models)} · аренд: {len(leases)}"
        self.status_accent = accent
        self.hero_dot.configure(fg=accent)
        self.hero_title.configure(text=title)
        self.hero_subtitle.configure(text=subtitle)
        self.hero_badge.configure(text=badge, fg=accent)
        self.hero.configure(highlightbackground=accent)
        self.sidebar_dot.configure(fg=accent)
        self.sidebar_state.configure(text="Подключено")
        version_text = f"Арбитр {version}"
        if self.sync_label.cget("text") != version_text:
            self.sync_label.configure(text=version_text)
        self.pause_button.configure(text="Приостановить контроль" if enabled else "Возобновить контроль", state="disabled" if self.action_pending else "normal")
        self.overview_note.configure(text="Настройки сохраняются на диск" if enabled else "Контроль не выгружает модели")
        self._paint_nav_accent()
        if self.tray:
            self.tray.set_state(tray_state, tray_tip, paused=not enabled)
        dedicated = snap.get("gpuDedicatedMiB")
        self.metric_values["vram"].configure(text=fmt_mib(dedicated) if dedicated is not None else "—")
        self.metric_values["models"].configure(text=str(len(models)))
        self.metric_values["leases"].configure(text=str(len(leases)))
        self.metric_foot["models"].configure(text="выгружены" if held and not models else "найдено автоматически")
        self.metric_foot["leases"].configure(text="воркеры с допуском" if leases else "новых запусков нет")
        self._render_watched(tracked, held)
        self._render_models(snap)
        self._render_vram(snap)
        if self.current_page == "journal":
            self._refresh_journal()
        if not self.settings_initialized and not self.settings_dirty:
            self._load_settings_from_snapshot()

    def _paint_nav_accent(self) -> None:
        for key, bar in self.nav_bars.items():
            bar.configure(bg=self.status_accent if key == self.current_page else SIDEBAR)

    def _render_watched(self, tracked: list[dict], held: bool) -> None:
        self._clear(self.watched_body)
        self.watch_count.configure(text=f"{len(tracked)} прил." if tracked else "чисто")
        if not tracked:
            tk.Label(self.watched_body, text="Посторонних GPU-приложений нет — видеокарта в твоём распоряжении.", font=self.fonts["body"], fg=MUTED, bg=CARD).pack(anchor="w", pady=12)
            return
        for item in tracked:
            row = tk.Frame(self.watched_body, bg=CARD_ALT)
            row.pack(fill="x", pady=4)
            color = AMBER if held else GREEN
            tk.Label(row, text="●", font=(FONT, 12), fg=color, bg=CARD_ALT).pack(side="left", padx=(12, 8), pady=9)
            tk.Label(row, text=str(item.get("name", "приложение")), font=(FONT, 10, "bold"), fg=TEXT, bg=CARD_ALT).pack(side="left")
            tk.Label(row, text=f"PID {item.get('pid', '—')}", font=self.fonts["mono"], fg=SUBTLE, bg=CARD_ALT).pack(side="left", padx=(12, 0))
            tk.Label(row, text=fmt_mib(item.get("dedicatedMiB", 0)), font=(FONT, 10, "bold"), fg=color, bg=CARD_ALT).pack(side="right", padx=14)

    def _render_models(self, snap: dict) -> None:
        self._clear(self.models_body)
        models = snap.get("discoveredModels") or []
        self.models_count.configure(text=f"{len(models)} найдено")
        if not models:
            held = bool(snap.get("held"))
            text = "Модели выгружены из видеопамяти — она свободна для другого приложения." if held else "Активных GPU-моделей сейчас нет."
            tk.Label(self.models_body, text=text, font=self.fonts["body"], fg=MUTED, bg=CARD).pack(anchor="w", pady=9)
        for m in models:
            row = tk.Frame(self.models_body, bg=CARD_ALT)
            row.pack(fill="x", pady=4)
            tk.Label(row, text="●", font=(FONT, 12), fg=GREEN, bg=CARD_ALT).pack(side="left", padx=(12, 8), pady=9)
            tk.Label(row, text=str(m.get("label") or m.get("name") or "ИИ-модель"), font=(FONT, 10, "bold"), fg=TEXT, bg=CARD_ALT).pack(side="left")
            tk.Label(row, text=str(m.get("adapter", "")), font=self.fonts["small"], fg=BLUE, bg=CARD_ALT).pack(side="left", padx=(10, 0))
            tk.Label(row, text=f"PID {m.get('pid', '—')}", font=self.fonts["mono"], fg=SUBTLE, bg=CARD_ALT).pack(side="left", padx=(12, 0))
            tk.Label(row, text=fmt_mib(m.get("dedicatedMiB", 0)), font=(FONT, 10, "bold"), fg=GREEN, bg=CARD_ALT).pack(side="right", padx=14)
        self._clear(self.providers_body)
        providers = snap.get("providers") or []
        if not providers:
            tk.Label(self.providers_body, text="Интеграции пока не зарегистрировали свои модели. Автономное обнаружение работает и без них.", font=self.fonts["body"], fg=MUTED, bg=CARD).pack(anchor="w", pady=9)
        for p in providers:
            row = tk.Frame(self.providers_body, bg=CARD_ALT)
            row.pack(fill="x", pady=4)
            evicted = bool(p.get("evicted"))
            ready = bool(p.get("workerReady"))
            color = AMBER if evicted else (GREEN if ready else MUTED)
            state = "выгружена из VRAM" if evicted else ("готова к работе" if ready else "ожидает")
            title = "DSH Whisper large-v3-turbo" if "whisper" in str(p.get("id", "")) else str(p.get("id", "Модель"))
            tk.Label(row, text="●", font=(FONT, 12), fg=color, bg=CARD_ALT).pack(side="left", padx=(12, 8), pady=9)
            tk.Label(row, text=title, font=(FONT, 10, "bold"), fg=TEXT, bg=CARD_ALT).pack(side="left")
            tk.Label(row, text=str(p.get("id", "")), font=self.fonts["mono"], fg=SUBTLE, bg=CARD_ALT).pack(side="left", padx=(12, 0))
            if p.get("error"):
                tk.Label(row, text=str(p["error"])[:80], font=self.fonts["small"], fg=RED, bg=CARD_ALT).pack(side="left", padx=(10, 0))
            tk.Label(row, text=state, font=(FONT, 10, "bold"), fg=color, bg=CARD_ALT).pack(side="right", padx=14)
        self._clear(self.leases_body)
        leases = snap.get("leases") or []
        if not leases:
            tk.Label(self.leases_body, text="Активных аренд нет. Когда бот или ночной разбор запустит GPU-Whisper, он появится здесь.", font=self.fonts["body"], fg=MUTED, bg=CARD).pack(anchor="w", pady=9)
        for lease in leases:
            row = tk.Frame(self.leases_body, bg=CARD_ALT)
            row.pack(fill="x", pady=4)
            tk.Label(row, text="●", font=(FONT, 12), fg=BLUE, bg=CARD_ALT).pack(side="left", padx=(12, 8), pady=9)
            tk.Label(row, text=str(lease.get("consumer", "воркер")), font=(FONT, 10, "bold"), fg=TEXT, bg=CARD_ALT).pack(side="left")
            tk.Label(row, text=f"PID {lease.get('pid') or '—'}", font=self.fonts["mono"], fg=SUBTLE, bg=CARD_ALT).pack(side="left", padx=(12, 0))
            tk.Label(row, text=str(lease.get("kind", "")), font=self.fonts["small"], fg=BLUE, bg=CARD_ALT).pack(side="left", padx=(10, 0))
            tk.Label(row, text=fmt_mib(lease.get("estimatedMiB", 0)), font=(FONT, 10, "bold"), fg=BLUE, bg=CARD_ALT).pack(side="right", padx=14)

    def _render_vram(self, snap: dict | None) -> None:
        for item in self.vram_tree.get_children():
            self.vram_tree.delete(item)
        self.vram_rows_by_pid = {}
        self.vram_item_by_pid = {}
        self._paint_vram_headings()
        if snap is None:
            for label in self.vram_values.values():
                label.configure(text="—")
            self.vram_updated.configure(text="")
            self.vram_count.configure(text="нет связи с арбитром")
            self.vram_selected_pid = None
            self._update_vram_kill_button()
            return
        total = snap.get("gpuDedicatedMiB")
        tracked = snap.get("tracked") or []
        models = snap.get("discoveredModels") or []
        tracked_pids: set[int] = set()
        for item in tracked:
            try:
                tracked_pids.add(int(item.get("pid")))
            except (TypeError, ValueError):
                pass
        model_pids: set[int] = set()
        for item in models:
            try:
                model_pids.add(int(item.get("pid")))
            except (TypeError, ValueError):
                pass
        tracked_sum = sum(float(item.get("dedicatedMiB") or 0) for item in tracked)
        if total is None:
            for label in self.vram_values.values():
                label.configure(text="—")
        else:
            total_value = float(total)
            self.vram_values["total"].configure(text=fmt_mib(total_value))
            self.vram_values["tracked"].configure(text=fmt_mib(tracked_sum))
            self.vram_values["other"].configure(text=fmt_mib(max(0.0, total_value - tracked_sum)))
        sampled = str(snap.get("lastSampleAt") or "")
        shown = ""
        if sampled:
            try:
                shown = datetime.fromisoformat(sampled.replace("Z", "+00:00")).astimezone().strftime("%H:%M:%S")
            except ValueError:
                shown = sampled[11:19]
        self.vram_updated.configure(text=f"Обновлено {shown}" if shown else "")
        rows = vram_process_rows(snap.get("gpuProcesses") or [], tracked_pids, model_pids)
        rows = sort_vram_rows(rows, self.vram_sort_column, self.vram_sort_desc)
        if not rows:
            self.vram_count.configure(text="нет данных монитора")
            self.vram_tree.insert("", "end", values=("Данные о процессах появятся после опроса монитора", "—", "—", "—"), tags=("system",))
            self.vram_selected_pid = None
            self._update_vram_kill_button()
            return
        self.vram_count.configure(text=f"{len(rows)} {plural_ru(len(rows), 'процесс', 'процесса', 'процессов')} · DWM не показан")
        self.vram_rows_by_pid = {row["pid"]: row for row in rows}
        for row in rows:
            item = self.vram_tree.insert("", "end", values=(row["name"], row["pid"], row["role"], fmt_mib(row["dedicatedMiB"])), tags=(row["tag"],))
            self.vram_item_by_pid[row["pid"]] = item
        selected_item = self.vram_item_by_pid.get(self.vram_selected_pid) if self.vram_selected_pid is not None else None
        if selected_item:
            self.vram_tree.selection_set(selected_item)
        else:
            self.vram_selected_pid = None
        self._update_vram_kill_button()

    def _sort_vram_by(self, column: str) -> None:
        if column == self.vram_sort_column:
            self.vram_sort_desc = not self.vram_sort_desc
        else:
            self.vram_sort_column = column
            self.vram_sort_desc = column == "memory"
        self._render_vram(self.snapshot)

    def _paint_vram_headings(self) -> None:
        for column, title, _width, _anchor in VRAM_COLUMNS:
            suffix = ""
            if column == self.vram_sort_column:
                suffix = " ▼" if self.vram_sort_desc else " ▲"
            self.vram_tree.heading(column, text=title + suffix)

    def _protected_vram_pids(self) -> set[int]:
        pids = {os.getpid()}
        if self.snapshot:
            try:
                pids.add(int(self.snapshot.get("pid") or 0))
            except (TypeError, ValueError):
                pass
        pids.discard(0)
        return pids

    def _on_vram_select(self, _event=None) -> None:
        selection = self.vram_tree.selection()
        if not selection:
            self.vram_selected_pid = None
        else:
            try:
                self.vram_selected_pid = int(self.vram_tree.set(selection[0], "pid"))
            except (TypeError, ValueError, tk.TclError):
                self.vram_selected_pid = None
        self._update_vram_kill_button()

    def _update_vram_kill_button(self) -> None:
        row = self.vram_rows_by_pid.get(self.vram_selected_pid) if self.vram_selected_pid is not None else None
        reason = vram_kill_block_reason(row, self._protected_vram_pids())
        if row is None:
            self.vram_kill_button.configure(state="disabled")
            self.vram_action_hint.configure(text="", fg=SUBTLE)
        elif reason:
            self.vram_kill_button.configure(state="disabled")
            self.vram_action_hint.configure(text=reason, fg=SUBTLE)
        else:
            self.vram_kill_button.configure(state="normal")
            self.vram_action_hint.configure(text="", fg=SUBTLE)

    def _confirm_vram_kill(self) -> None:
        row = self.vram_rows_by_pid.get(self.vram_selected_pid) if self.vram_selected_pid is not None else None
        if not row:
            return
        reason = vram_kill_block_reason(row, self._protected_vram_pids())
        if reason:
            self.vram_action_hint.configure(text=reason, fg=SUBTLE)
            self.vram_kill_button.configure(state="disabled")
            return
        self._close_vram_kill_popup()
        popup = tk.Toplevel(self.root)
        self.vram_kill_popup = popup
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.root)
        popup.configure(bg=BORDER)
        outer = tk.Frame(popup, bg=CARD)
        outer.pack(fill="both", expand=True, padx=1, pady=1)
        tk.Label(outer, text="Завершить процесс?", font=self.fonts["h2"], fg=TEXT, bg=CARD).pack(anchor="w", padx=20, pady=(16, 4))
        tk.Label(
            outer,
            text=f"{row['name']} · PID {row['pid']}\nВыделенная VRAM: {fmt_mib(row['dedicatedMiB'])}\n\nПроцесс и его дочерние процессы будут завершены.\nНесохранённые данные будут потеряны.",
            font=self.fonts["body"], fg=MUTED, bg=CARD, justify="left", wraplength=360,
        ).pack(anchor="w", padx=20, pady=(0, 6))
        buttons = tk.Frame(outer, bg=CARD)
        buttons.pack(fill="x", padx=20, pady=(10, 16))
        self._button(
            buttons, "Завершить процесс",
            lambda: self._do_confirmed_vram_kill(int(row["pid"]), str(row["name"])),
            primary=True, accent=RED,
        ).pack(side="right")
        self._button(buttons, "Отмена", self._close_vram_kill_popup, primary=False).pack(side="right", padx=(0, 8))
        popup.bind("<Escape>", lambda _event: self._close_vram_kill_popup())
        popup.protocol("WM_DELETE_WINDOW", self._close_vram_kill_popup)
        popup.update_idletasks()
        width = max(420, outer.winfo_reqwidth() + 2)
        height = outer.winfo_reqheight() + 2
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - width) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - height) // 2)
        popup.geometry(f"{width}x{height}+{x}+{y}")
        popup.deiconify()
        popup.lift()
        try:
            popup.grab_set()
            popup.focus_force()
        except tk.TclError:
            pass

    def _close_vram_kill_popup(self) -> None:
        popup = self.vram_kill_popup
        self.vram_kill_popup = None
        if popup is not None:
            try:
                popup.grab_release()
            except tk.TclError:
                pass
            try:
                popup.destroy()
            except tk.TclError:
                pass

    def _do_confirmed_vram_kill(self, pid: int, name: str) -> None:
        self._close_vram_kill_popup()
        self._start_vram_kill(pid, name)

    def _start_vram_kill(self, pid: int, name: str) -> None:
        row = self.vram_rows_by_pid.get(int(pid))
        if not row:
            self.toast("Процесс уже отсутствует в списке", "amber")
            return
        reason = vram_kill_block_reason(row, self._protected_vram_pids())
        if reason:
            self.vram_action_hint.configure(text=reason, fg=SUBTLE)
            self._update_vram_kill_button()
            return
        self.vram_selected_pid = int(pid)
        self.vram_kill_button.configure(state="disabled")
        self.vram_action_hint.configure(text=f"Завершаю {name}…", fg=BLUE)

        def work():
            try:
                proc = subprocess.run(
                    ["taskkill.exe", "/PID", str(int(pid)), "/T", "/F"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                ok = proc.returncode == 0
                error = "" if ok else ((proc.stderr or proc.stdout or "").strip()[:200])
            except Exception as exc:
                ok, error = False, str(exc)
            self.queue.put(("vram_kill", {"pid": int(pid), "name": name, "ok": ok, "error": error}))

        threading.Thread(target=work, name="GpuGuardVramKill", daemon=True).start()

    def _handle_vram_kill(self, info: dict) -> None:
        if info.get("ok"):
            self.toast(f"Процесс {info.get('name')} завершён", "green")
            self.vram_selected_pid = None
            try:
                self.vram_tree.selection_remove(self.vram_tree.selection())
            except tk.TclError:
                pass
            self._update_vram_kill_button()
        else:
            error = str(info.get("error") or "неизвестная ошибка")[:120]
            self.toast(f"Не удалось завершить {info.get('name')}: {error}", "red")
            self._update_vram_kill_button()

    def _refresh_journal(self, force: bool = False) -> None:
        log_path = guard.runtime_dir() / "gpu-guard.log"
        try:
            st = log_path.stat()
            sig = (st.st_size, st.st_mtime_ns)
            if not force and sig == self._last_log_sig:
                return
            self._last_log_sig = sig
            with log_path.open("r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()[-320:]
        except OSError:
            lines = []
        events = human_log([line.rstrip("\n") for line in lines])[-90:]
        self.journal_events = events
        self._render_journal()

    def _set_journal_filter(self, category: str) -> None:
        self.journal_filter = category
        self._paint_journal_filters()
        self._render_journal()

    def _toggle_journal_order(self) -> None:
        self.journal_newest_first = not self.journal_newest_first
        self._render_journal()

    def _paint_journal_filters(self) -> None:
        for key, btn in self.journal_filter_buttons.items():
            selected = key == self.journal_filter
            btn.configure(bg=BORDER if selected else CARD_ALT, fg=GREEN if selected else MUTED)

    def _render_journal(self) -> None:
        events = filter_journal_events(self.journal_events, self.journal_filter, self.journal_query.get())
        events = order_journal_events(events, self.journal_newest_first)
        self.journal_sort_button.configure(text="новые сверху ↑" if self.journal_newest_first else "новые снизу ↓")
        self.journal_count.configure(text=f"Показано {len(events)} из {len(self.journal_events)}")
        self.journal_text.configure(state="normal")
        self.journal_text.delete("1.0", "end")
        if not self.journal_events:
            self.journal_text.insert("end", "Событий пока нет. Здесь появятся удержания GPU, возврат моделей и действия из окна.", "muted")
        elif not events:
            self.journal_text.insert("end", "Под этот фильтр ничего не подошло. Измени запрос или выбери «Все».", "muted")
        for shown, text, level in events:
            self.journal_text.insert("end", shown + "   ", "time")
            self.journal_text.insert("end", text + "\n", level)
        self.journal_text.configure(state="disabled")
        self.journal_text.see("1.0" if self.journal_newest_first else "end")


def main() -> int:
    parser = argparse.ArgumentParser(description="GPU Guard desktop dashboard and tray")
    parser.add_argument("--runtime-dir", default="")
    parser.add_argument("--minimized", action="store_true", help="start in notification area without opening the window")
    parser.add_argument("--page", choices=("overview", "vram", "models", "leases", "journal", "settings"), default="overview", help="initial window page")
    args = parser.parse_args()
    if args.runtime_dir:
        os.environ["GPU_GUARD_RUNTIME_DIR"] = str(Path(args.runtime_dir).expanduser())
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
        try:
            # Own taskbar identity: do not inherit Python's icon/grouping.
            register_app_identity()
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
        except Exception:
            pass
    mutex_handle = None
    show_event = None
    if os.name == "nt":
        # One tray/window per runtime directory. A second manual launch wakes
        # the existing window through a named event and exits quietly.
        key = hashlib.sha1(os.path.normcase(str(guard.runtime_dir().resolve())).encode("utf-8")).hexdigest()[:16]
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
        k32.CreateMutexW.restype = wt.HANDLE
        k32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
        k32.CreateEventW.restype = wt.HANDLE
        k32.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
        k32.OpenEventW.restype = wt.HANDLE
        k32.SetEvent.argtypes = [wt.HANDLE]
        k32.SetEvent.restype = wt.BOOL
        event_name = f"Local\\GpuGuardUiShow_{key}"
        ctypes.set_last_error(0)
        mutex_handle = k32.CreateMutexW(None, False, f"Local\\GpuGuardUiMutex_{key}")
        if mutex_handle and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            handle = k32.OpenEventW(0x0002, False, event_name)  # EVENT_MODIFY_STATE
            if handle:
                k32.SetEvent(handle)
            return 0
        show_event = k32.CreateEventW(None, False, False, event_name) or None
    root = tk.Tk()
    # Tk creates a native top-level immediately. Keep it withdrawn until all
    # widgets are built (or forever for --minimized autostart).
    root.withdraw()
    commands: queue.Queue = queue.Queue()
    tray = None
    try:
        tray = NativeTray(commands)
    except Exception:
        tray = None
    app = GpuGuardApp(root, tray, minimized=args.minimized, initial_page=args.page, show_event=show_event)
    try:
        root.mainloop()
    finally:
        app.running = False
        app.poll_stop.set()
        if tray:
            tray.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
