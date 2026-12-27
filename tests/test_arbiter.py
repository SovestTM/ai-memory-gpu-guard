"""Regression tests for the autonomous, platform-independent Python arbiter core."""
from __future__ import annotations

import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

DAEMON = Path(__file__).resolve().parents[1] / "daemon" / "gpu_guard_daemon.py"
spec = importlib.util.spec_from_file_location("gpu_guard_daemon", DAEMON)
daemon = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(daemon)

MiB = 1024 * 1024


def proc(pid, name, mib, parent=0, command=""):
    return {"pid": pid, "parentPid": parent, "name": name, "dedicatedBytes": int(mib * MiB), "commandLine": command}


class DiscoveryTests(unittest.TestCase):
    def test_jan_worker_is_adopted_even_without_registration(self):
        info = daemon.classify_ai_process(proc(10, "jan-llama-worker.exe", 3000, 2))
        self.assertEqual(info["adapter"], "jan")
        self.assertEqual(info["confidence"], "exact")

    def test_faster_whisper_python_is_adopted_but_silero_cpu_is_not(self):
        whisper = proc(11, "python.exe", 1700, command='python -c "from faster_whisper import WhisperModel; WhisperModel(...)"')
        self.assertEqual(daemon.classify_ai_process(whisper)["adapter"], "faster-whisper")
        dsh = proc(12, "python.exe", 1700, command="python worker.py --role whisper --models C:/x/dsh-voice-ru/models")
        self.assertEqual(daemon.classify_ai_process(dsh)["adapter"], "dsh-whisper")
        tts = proc(13, "python.exe", 20, command='python -c "import torch, soundfile as sf; imp.load_pickle(\\"tts_models\\", \\"model\\"); model.apply_tts(...)"')
        self.assertIsNone(daemon.classify_ai_process(tts))

    def test_games_and_browsers_are_not_adopted(self):
        for name in ("Cyberpunk2077.exe", "chrome.exe", "python.exe"):
            self.assertIsNone(daemon.classify_ai_process(proc(14, name, 2000, command="game --render")))

    def test_common_inference_runtimes_are_recognized_by_runtime_not_model(self):
        self.assertEqual(daemon.classify_ai_process(proc(15, "llama-server.exe", 2000))["adapter"], "llama.cpp")
        self.assertEqual(daemon.classify_ai_process(proc(16, "python.exe", 2000, command="python -m vllm.entrypoints.openai.api_server --model anything"))["adapter"], "vLLM")

    def test_amd_runtime_markers_are_recognized(self):
        directml = daemon.classify_ai_process(proc(20, "python.exe", 2000,
            command="python -c \"import onnxruntime as ort; ort.InferenceSession('m.onnx', providers=['DmlExecutionProvider'])\""))
        self.assertEqual(directml["adapter"], "onnx-directml")
        self.assertEqual(directml["confidence"], "command")
        rocm = daemon.classify_ai_process(proc(21, "python.exe", 2000, command="python runner.py --backend rocm --model x"))
        self.assertEqual(rocm["adapter"], "vulkan-rocm")
        vulkan = daemon.classify_ai_process(proc(22, "python.exe", 2000, command="python llama_vulkan.py --device vulkan"))
        self.assertEqual(vulkan["adapter"], "vulkan-rocm")
        ggml = daemon.classify_ai_process(proc(23, "python.exe", 2000, command="python -c \"import ggml_vulkan; ggml_vulkan.run()\""))
        self.assertEqual(ggml["adapter"], "vulkan-rocm")
        self.assertIn("ROCm", daemon.classify_ai_process(proc(24, "python.exe", 2000, command="python -c \"import torch; torch.cuda.is_available()\""))["label"])

    def test_gpu_process_counters_are_aggregated_by_pid(self):
        rows = [
            proc(100, "game.exe", 1500),
            proc(100, "game.exe", 200.5),
            proc(101, "chrome.exe", 100, parent=1),
            proc(102, "zero.exe", 0),
        ]
        out = daemon.aggregate_gpu_processes(rows)
        self.assertEqual([(item["pid"], item["name"], item["dedicatedMiB"]) for item in out], [
            (100, "game.exe", 1700.5),
            (101, "chrome.exe", 100.0),
        ])
        self.assertNotIn("zero.exe", [item["name"] for item in out])
        self.assertEqual(daemon.classify_ai_process(proc(17, "python.exe", 2000, command="python ComfyUI/main.py"))["adapter"], "diffusers")


class ArbiterStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="gpu-arbiter-test-")
        self.a = daemon.Arbiter(Path(self.tmp.name), {"enabled": True, "releaseDelayMs": 0, "pollIntervalMs": 500}, port=1)

    def tearDown(self):
        self.tmp.cleanup()

    def test_discovered_model_is_managed_and_never_foreground(self):
        sample = {
            "ok": True, "dedicatedBytes": 4600 * MiB,
            "processes": [proc(501, "jan-llama-worker.exe", 3100, parent=4321), proc(502, "game.exe", 1500)],
        }
        self.a.config["dryRun"] = True
        self.a.on_sample(sample)
        self.assertEqual({m["adapter"] for m in self.a.discovered.values()}, {"jan"})
        self.assertFalse(self.a.held)
        self.assertEqual([p["name"] for p in self.a.detected_dry], ["game.exe"])
        # Only the game is a foreground candidate; Jan is the managed model.
        managed = set(self.a.discovered) | {4321}
        candidates = self.a._evaluate_foreground_locked(sample, managed)
        self.assertEqual([c["name"] for c in candidates], ["game.exe"])

    def test_foreground_threshold_watch_and_exclusions(self):
        self.a.config["dryRun"] = True
        self.a.config["watchNames"] = ["tiny*.exe"]
        sample = {"ok": True, "dedicatedBytes": 0, "processes": [
            proc(1, "chrome.exe", 5000), proc(2, "tiny-game.exe", 5), proc(3, "big.exe", 385), proc(4, "small.exe", 10),
        ]}
        self.a.on_sample(sample)
        names = {p["name"] for p in self.a.detected_dry}
        self.assertEqual(names, {"tiny-game.exe", "big.exe"})

    def test_lease_is_exclusive_with_hold_and_rejects_bad_pid(self):
        code, lease = self.a.acquire_lease({"consumer": "telegram-whisper", "estimatedMiB": 1800})
        self.assertEqual(code, 200)
        self.assertTrue(lease["granted"])
        lid = lease["lease_id"]
        code, bad = self.a.bind_lease(lid, 99999999)
        self.assertEqual(code, 400)
        code, bound = self.a.bind_lease(lid, os.getpid())
        self.assertEqual(code, 200)
        self.assertTrue(bound["ok"])
        self.assertTrue(self.a.admit("telegram")["allowed"])
        self.a.held = True
        self.a.reason = {"text": "game.exe (900 МиБ GPU)"}
        self.assertFalse(self.a.admit("telegram")["allowed"])
        code, denied = self.a.acquire_lease({"consumer": "nightly"})
        self.assertEqual(code, 423)
        self.assertFalse(denied["granted"])
        self.a.release_lease(lid)
        self.assertNotIn(lid, self.a.leases)

    def test_hold_on_foreground_and_release_after_two_empty_samples(self):
        self.a.held = False
        # Unit tests must never touch a real Jan instance on the workstation.
        with mock.patch.object(self.a, "_jan_desktop_pids", return_value=[]):
            self.a.on_sample({"ok": True, "dedicatedBytes": 900 * MiB, "processes": [proc(777777, "test-game.exe", 900)]})
            for _ in range(200):
                if not self.a.eviction_in_progress:
                    break
                time.sleep(0.005)
            self.assertFalse(self.a.eviction_in_progress)
        self.assertTrue(self.a.held)
        self.assertIn("test-game.exe", self.a.reason["text"])
        empty = {"ok": True, "dedicatedBytes": 100 * MiB, "processes": []}
        with mock.patch.object(self.a, "_jan_desktop_pids", return_value=[]):
            self.a.on_sample(empty)
        self.assertTrue(self.a.held)  # first empty sample starts the grace period
        with mock.patch.object(self.a, "_jan_desktop_pids", return_value=[]):
            self.a.on_sample(empty)
        self.assertFalse(self.a.held)
        self.assertIsNone(self.a.reason)

    def test_forced_jan_close_is_lazy_restore_not_auto_relaunch(self):
        self.a.held = True
        self.a.reason = {"text": "game.exe (900 МиБ GPU)"}
        forced = {"ok": True, "method": "force-fallback-after-tray-failed", "clicked": False, "error": "timeout"}
        with mock.patch.object(self.a, "_jan_desktop_pids", return_value=[424242]), mock.patch.object(daemon, "close_jan_app", return_value=forced):
            self.a._evict_worker(self.a.reason)
        self.assertFalse(self.a.jan_restart_pending)
        self.assertTrue(self.a.jan_lazy_restore)
        self.assertEqual(self.a.jan_last_action["method"], "force-fallback-after-tray-failed")
        with mock.patch.object(daemon.subprocess, "Popen") as popen:
            self.a._release_locked()
            popen.assert_not_called()
        self.assertFalse(self.a.jan_lazy_restore)

    def test_slow_jan_close_does_not_block_hold_publication(self):
        self.a.held = False
        forced = {"ok": True, "method": "force-fallback-after-tray-failed", "clicked": False, "error": "timeout"}

        def slow_close(_pid, _grace):
            time.sleep(0.25)
            return forced

        sample = {"ok": True, "dedicatedBytes": 900 * MiB, "processes": [proc(888888, "test-game.exe", 900)]}
        with mock.patch.object(self.a, "_jan_desktop_pids", return_value=[424242]), \
                mock.patch.object(daemon, "close_jan_app", side_effect=slow_close):
            started = time.monotonic()
            self.a.on_sample(sample)
            status = self.a.snapshot()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 0.15)
            self.assertTrue(status["held"])
            self.assertTrue(status["evictionInProgress"])
            for _ in range(200):
                if not self.a.eviction_in_progress:
                    break
                time.sleep(0.01)
        self.assertFalse(self.a.eviction_in_progress)
        self.assertFalse(self.a.jan_restart_pending)
        self.assertTrue(self.a.jan_lazy_restore)

    def test_monitor_failure_marks_degraded(self):
        self.a.on_sample({"ok": False, "error": "counter unavailable", "processes": []})
        self.assertEqual(self.a.monitor, "degraded")
        self.assertIn("counter unavailable", self.a.last_error)

    def test_helper_processes_are_headless_on_windows(self):
        if os.name != "nt":
            self.skipTest("Windows-specific launch flags")
        kwargs = daemon.hidden_process_kwargs()
        self.assertTrue(kwargs["creationflags"] & daemon.CREATE_NO_WINDOW)
        self.assertTrue(kwargs["startupinfo"].dwFlags & daemon.subprocess.STARTF_USESHOWWINDOW)
        self.assertEqual(kwargs["startupinfo"].wShowWindow, 0)  # SW_HIDE

    def test_ui_settings_persist_and_win_over_bridge_defaults(self):
        self.a.apply_config({"persist": True, "enabled": False, "releaseDelayMs": 7000})
        self.assertFalse(self.a.config["enabled"])
        self.assertIn("releaseDelayMs", self.a.persisted_config)
        self.a.on_sample({"ok": True, "dedicatedBytes": 900 * MiB, "processes": [proc(999999, "ignored-game.exe", 900)]})
        self.assertFalse(self.a.held)
        # A fresh daemon reads settings.json; ordinary bridge defaults must not undo the UI choice.
        restarted = daemon.Arbiter(Path(self.tmp.name), {"enabled": True, "releaseDelayMs": 5000}, port=1)
        self.assertFalse(restarted.config["enabled"])
        self.assertEqual(restarted.config["releaseDelayMs"], 7000)
        restarted.apply_config({"enabled": True, "releaseDelayMs": 5000})
        self.assertFalse(restarted.config["enabled"])
        self.assertEqual(restarted.config["releaseDelayMs"], 7000)
        restarted.apply_config({"persist": True, "enabled": True})
        again = daemon.Arbiter(Path(self.tmp.name), {}, port=1)
        self.assertTrue(again.config["enabled"])


if __name__ == "__main__":
    unittest.main()
