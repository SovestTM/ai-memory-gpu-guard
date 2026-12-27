# Changelog

## 2.1.3 — 2026-12-27

- Added a proper per-user uninstaller. The installer writes `install-info.ini`,
  copies itself as `GPUGuard-Uninstall.exe`, registers `GPU Guard` under HKCU
  `Software\Microsoft\Windows\CurrentVersion\Uninstall\GPUGuard` (including
  `UninstallString` and `QuietUninstallString`), and keeps both generated files out
  of `git status` through `.git/info/exclude`.
- GPU Guard now appears in Windows "Installed apps". The uninstaller shows a dark
  confirmation dialog explaining what will be removed and offers "Удалить также
  настройки и журналы" (enabled by default). It stops and removes the arbiter/UI
  scheduled tasks, deletes Start Menu and Desktop shortcuts, removes the registry
  entry, optionally removes the runtime directory, and schedules cleanup of its own
  install folder after the uninstaller exits.
- Silent uninstall: `GPUGuard-Uninstall.exe /uninstall /quiet` (also `/keepdata`).
  `/uninstall` is refused when the executable is not in an installed GPU Guard copy,
  so a Setup.exe downloaded to Desktop/Downloads can never schedule those folders
  for deletion.
- Running the setup over an existing installed copy now upgrades it instead of
  failing with "folder is not empty": only a clean, tracked `main` checkout of this
  repository is accepted, local modifications abort before a fast-forward merge,
  and the old tasks are stopped and re-registered after the update. This also adds
  the uninstaller registration to installations originally made with 2.1.2.
- Release asset: `GPUGuard-Setup-2.1.3.exe`.

## 2.1.2 — 2026-12-27

- Added a Windows GUI installer (`installer/GPUGuardSetup.cs`, built with the
  .NET Framework C# compiler): welcome, Python 3.10+ / Tkinter check with manual
  selection, Git check, install folder, UI/desktop-shortcut/launch options, progress
  log and finish page. It installs for the current user without administrator rights.
- The installer clones the clean public `main` branch into
  `%LOCALAPPDATA%\\Programs\\GPU Guard`, runs `install.ps1`, creates Start Menu and
  optional desktop shortcuts, starts the arbiter/UI and launches the window. Because
  the installed copy is a clean git checkout, the built-in git auto-update continues
  to work. A `/silent` command-line mode is included for automated checks.
- Release asset: `GPUGuard-Setup-2.1.2.exe`. The executable is currently unsigned, so
  Windows SmartScreen may show an unknown-publisher warning.

## 2.1.1 — 2026-12-27

- Added a VRAM breakdown page: per-process dedicated memory is aggregated by PID in
  the daemon snapshot, shown with roles (tracked application, AI model, system, other),
  and explained against the adapter total. DWM is intentionally omitted because
  Windows double-counts shared window surfaces there.
- All VRAM table columns sort on heading click with ▲/▼ indicators; sorting survives
  live snapshot updates. Overview metric cards now open their matching pages.
- VRAM page can terminate a selected process (and its child tree) after a dark
  confirmation dialog. Selected PID survives live table refreshes; system processes
  and GPU Guard's own UI/daemon PIDs are protected from termination.
- Models and leases are separate pages with separate navigation entries.
- Settings gained an Updates block: persisted Auto-update toggle (startup + every 6
  hours), manual "Проверить обновления" and "Установить обновление". Updates come from
  GitHub Releases through the standard library; installation is allowed only from a
  clean, tracked `main` branch and never overwrites local feature work. A hidden
  restart helper restarts registered daemon/UI tasks and reopens the window.
- Manual window launch now waits for the Tk event loop before revealing the fully
  rendered dashboard, avoiding a blank black Tk window flash.
- Auto-discovery now recognizes AMD-oriented runtime markers: DirectML
  (`DmlExecutionProvider` / `onnxruntime-directml`), ROCm/HIP command-line markers
  and Vulkan / `ggml-vulkan` inference. The PyTorch label now says CUDA / ROCm.

## 2.1.0 — 2026-12-27

- Added `ui/gpu_guard_ui.py`: a dark desktop dashboard built with stdlib Tkinter
  and a native Windows notification-area icon via `Shell_NotifyIconW`/ctypes.
  No third-party runtime dependencies. Original dark-emerald shield icons
  included (same geometry for app and tray states; no vertical highlight).
- Overview with live state, VRAM, discovered models, leases and quick actions;
  Models; human-readable Journal; persistent Settings (pause, dry-run, memory
  threshold, release delay, watched names, exclusions).
- Closing the window hides it to the tray with a standard balloon notification.
  Left click reopens; right-click menu can pause/resume, open settings or exit.
- UI wording is generalized beyond games: "control" replaces "guard" throughout,
  the normal status is "Видеокарта под контролем", and the subtitle honestly
  explains that models may occupy VRAM and will yield when another app needs it.
- Journal gained category chips (All / GPU / Control / Errors), instant text
  search and a clickable "newest at bottom / newest at top" order toggle.
- Clicking "Арбитр 2.1.0" opens an About popup with version, last repository
  update time, GitHub link, author and MIT license; it closes on outside click,
  Escape, the close button or a second click.
- New dark-emerald shield icons for the window/taskbar and tray states (no
  vertical highlight), matching sidebar branding. The window title is simply
  "GPU Guard", and the tray-balloon header uses the registered GPU Guard
  notification identity and shield.
- Daemon now persists GUI changes to `<runtime>/settings.json`; persisted choices
  win over DSH bridge defaults and survive daemon restarts. Pausing releases an
  existing hold. Added regression test — total 13 Python core tests.
- Installer registers a separate `GpuGuard-UI` logon task (start minimized in
  tray); `-NoUi` skips it. Uninstaller removes both tasks.
- UI helper tests cover formatting, executable list parsing, human-readable
  journal translation, journal filters/search, newest-first ordering and
  repository-time formatting (7 tests). Native tray callback, close-to-tray,
  single-instance wake, live GUI actions, filters/sort and the About popup were
  exercised on Windows 11.

## 2.0.3 — 2026-12-27

- Headless hardening: PowerShell, taskkill and other helper processes now use
  both `CREATE_NO_WINDOW` and `STARTF_USESHOWWINDOW`/`SW_HIDE`; the public
  client's detached autostart also hides its `pythonw.exe` window explicitly.
- The GPU monitor receives its parent PID, checks it every sample, and is
  assigned to a Windows Job Object with `KILL_ON_JOB_CLOSE`. It exits with the
  daemon even after a forced restart, so hidden orphan monitor processes no
  longer accumulate. Graceful daemon shutdown now terminates and joins its
  monitor explicitly.
- Verified on Windows 11: after force-killing the daemon, its monitor vanished
  immediately; a task-managed restart returns `2.0.3` healthy with exactly one
  monitor. Core model-eviction logic is unchanged from 2.0.1/2.0.2.

## 2.0.2 — 2026-12-27

- Compatibility metadata release for the AI-Memory DSH integration updated for
  DSH 0.4.0-rc.1 (`engines.dsh` and synchronized version in manifest/bridge).
- Standalone arbiter behavior, protocol and configuration are unchanged from
  2.0.1; the public core only receives the synchronized version number and
  documentation notes.

## 2.0.1 — 2026-12-22

- Eviction is published immediately and slow application teardown runs in a
  worker thread. A hung Jan UI automation no longer delays DSH Whisper.
- Jan graceful-quit wait defaults to 6 s, with a bounded forced fallback for
  foreground priority.
- After a forced Jan close, automatic relaunch is skipped; Jan/Qwen return
  lazily on the next request. Clean tray Quit still auto-relaunches Jan.
- Added regression coverage for slow/forced Jan teardown and public packaging.

## 2.0.0 — 2026-12-22

- Autonomous arbiter process with authenticated loopback control API.
- Runtime-based automatic discovery instead of a manual model registry.
- Cooperative leases for short-lived GPU workers with PID binding before model
  import and revocation during a hold.
- Foreground holds evict DSH Whisper, close Jan/Qwen, stop leased GPU workers,
  gate new loads, and restore availability after release.
- CPU-only Silero TTS and background job deferral remain independent of GPU.
