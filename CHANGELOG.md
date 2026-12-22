# Changelog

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
