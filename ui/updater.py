"""Safe GitHub-release updater for the GPU Guard source checkout (stdlib only)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import urllib.request

REPO = "SovestTM/ai-memory-gpu-guard"
RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/latest"


def hidden_process_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def parse_version(value: str) -> tuple[int, ...]:
    text = str(value).strip().lstrip("vV")
    core = re.split(r"[-+]", text, 1)[0]
    parts: list[int] = []
    for part in core.split("."):
        match = re.match(r"\d+", part)
        if not match:
            break
        parts.append(int(match.group(0)))
    return tuple(parts) or (0,)


def version_is_newer(latest: str, current: str) -> bool:
    left, right = parse_version(latest), parse_version(current)
    size = max(len(left), len(right))
    return left + (0,) * (size - len(left)) > right + (0,) * (size - len(right))


def _git(root: Path, args: list[str], timeout: float = 12.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=timeout, **hidden_process_kwargs(),
    )


def git_update_state(root: Path) -> dict:
    """Allow installing only from a clean, tracked main branch."""
    root = Path(root)
    if not (root / ".git").exists():
        return {"allowed": False, "reason": "установка идёт не из git-репозитория", "branch": ""}
    try:
        branch_proc = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
        if branch_proc.returncode != 0:
            return {"allowed": False, "reason": "не удалось определить git-ветку", "branch": ""}
        branch = branch_proc.stdout.strip()
        if branch != "main":
            return {"allowed": False, "reason": f"текущая ветка {branch} не main", "branch": branch}
        status_proc = _git(root, ["status", "--porcelain", "--untracked-files=no"])
        if status_proc.returncode != 0:
            return {"allowed": False, "reason": "не удалось проверить состояние git", "branch": branch}
        if status_proc.stdout.strip():
            return {"allowed": False, "reason": "в рабочей папке есть несохранённые изменения", "branch": branch}
        ahead_proc = _git(root, ["rev-list", "--count", "@{u}..HEAD"])
        if ahead_proc.returncode != 0:
            return {"allowed": False, "reason": "ветка main не связана с origin/main", "branch": branch}
        if ahead_proc.stdout.strip() != "0":
            return {"allowed": False, "reason": "в ветке main есть неопубликованные коммиты", "branch": branch}
        return {"allowed": True, "reason": "", "branch": branch}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"allowed": False, "reason": f"git недоступен: {exc}", "branch": ""}


def fetch_latest_release(timeout: float = 8.0) -> dict:
    request = urllib.request.Request(
        RELEASE_API,
        headers={"User-Agent": "GPU-Guard-Updater", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.load(response)
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        raise RuntimeError("GitHub не вернул тег последнего релиза")
    return {
        "tag": tag,
        "version": tag.lstrip("vV"),
        "name": str(data.get("name") or tag),
        "url": str(data.get("html_url") or ""),
        "published_at": data.get("published_at"),
    }


def check_for_update(root: Path, current_version: str) -> dict:
    try:
        release = fetch_latest_release()
        state = git_update_state(root)
        return {
            "ok": True,
            "latest_version": release["version"],
            "current_version": current_version,
            "tag": release["tag"],
            "release_url": release["url"],
            "release_name": release["name"],
            "update_available": version_is_newer(release["version"], current_version),
            "can_update": bool(state["allowed"]),
            "reason": state["reason"],
            "branch": state.get("branch", ""),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def install_update(root: Path, tag: str) -> dict:
    root = Path(root)
    state = git_update_state(root)
    if not state["allowed"]:
        return {"ok": False, "error": state["reason"]}
    if not re.fullmatch(r"[A-Za-z0-9._-]+", tag or ""):
        return {"ok": False, "error": "некорректный тег релиза"}
    try:
        old_proc = _git(root, ["rev-parse", "HEAD"])
        old_rev = old_proc.stdout.strip() if old_proc.returncode == 0 else ""
        fetch_proc = _git(root, ["fetch", "--tags", "origin"], timeout=60.0)
        if fetch_proc.returncode != 0:
            return {"ok": False, "error": "не удалось получить обновление с GitHub: " + (fetch_proc.stderr or fetch_proc.stdout).strip()[:240]}
        state = git_update_state(root)
        if not state["allowed"]:
            return {"ok": False, "error": state["reason"]}
        merge_proc = _git(root, ["merge", "--ff-only", f"refs/tags/{tag}"], timeout=30.0)
        if merge_proc.returncode != 0:
            return {"ok": False, "error": "не удалось применить обновление: " + (merge_proc.stderr or merge_proc.stdout).strip()[:240]}
        new_proc = _git(root, ["rev-parse", "HEAD"])
        return {"ok": True, "old_rev": old_rev, "new_rev": new_proc.stdout.strip(), "tag": tag}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)}


def launch_restart_helper(runtime_dir: Path) -> bool:
    script = Path(__file__).resolve().parent / "restart_gpu_guard.ps1"
    if not script.is_file():
        return False
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    try:
        subprocess.Popen(
            [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script), "-RuntimeDir", str(runtime_dir), "-UiPid", str(os.getpid())],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, **hidden_process_kwargs(),
        )
        return True
    except OSError:
        return False
