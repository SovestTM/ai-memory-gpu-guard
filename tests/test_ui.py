"""Pure helper tests for the desktop dashboard (no window needs to be shown)."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ui"))
sys.path.insert(0, str(ROOT / "client"))
import gpu_guard_ui as ui
import updater


class UiHelperTests(unittest.TestCase):
    def test_fmt_mib_is_human_and_russian(self):
        self.assertEqual(ui.fmt_mib(1648.9), "1648,9 МиБ")
        self.assertEqual(ui.fmt_mib(None), "—")

    def test_executable_lists_are_normalized(self):
        self.assertEqual(ui.parse_names(" TestGame.exe, launcher*.exe;\nMoonlight.exe , "), ["launcher*.exe", "moonlight.exe", "testgame.exe"])
        self.assertEqual(ui.parse_names(""), [])

    def test_technical_log_becomes_human_events(self):
        rows = [
            "2026-12-27T08:34:55.909Z [arbiter] HOLD detected cs2.exe (400.0 МиБ GPU)",
            "2026-12-27T08:34:56.000Z [bridge] evicted dsh-voice-ru/whisper: cs2.exe (400.0 МиБ GPU)",
            "2026-12-27T08:35:10.000Z [arbiter] RELEASE: foreground GPU applications exited",
            "2026-12-27T08:35:11.000Z [bridge] restored availability for dsh-voice-ru/whisper",
            "2026-12-27T08:35:12.000Z [arbiter] port 49317 unavailable: ignored noise",
        ]
        out = ui.human_log(rows)
        self.assertEqual(len(out), 4)
        self.assertEqual([level for _, _, level in out], ["amber", "amber", "green", "green"])
        self.assertIn("cs2.exe", out[0][1])
        self.assertIn("DSH Whisper", out[1][1])
        self.assertIn("возвращаю модели", out[2][1])

    def test_pause_and_settings_events_are_plain_russian(self):
        rows = [
            "2026-12-27T08:45:00.000Z [arbiter] config updated: enabled=False dryRun=False threshold=384.0 release=5000ms persisted=True",
            "2026-12-27T08:45:05.000Z [arbiter] config updated: enabled=True dryRun=False threshold=420.0 release=6500ms persisted=True",
            "2026-12-27T08:45:09.000Z [arbiter] start version=2.1.0 pid=1 port=49317 runtime=x",
        ]
        out = ui.human_log(rows)
        self.assertEqual(out[0][1], "Контроль приостановлен")
        self.assertEqual(out[1][1], "Контроль возобновлён")
        self.assertIn("2.1.0", out[2][1])

    def test_journal_filters_and_search(self):
        events = [
            ("11:51:50", "GPU занята: python.exe (1374,9 МиБ GPU) — выгружаю модели", "amber"),
            ("11:51:50", "DSH Whisper выгружен из видеопамяти", "amber"),
            ("11:52:11", "Приложения освободили GPU — возвращаю модели", "green"),
            ("11:47:43", "Контроль приостановлен", "amber"),
            ("11:47:46", "Контроль возобновлён", "green"),
            ("11:36:10", "Настройки обновлены", "muted"),
            ("11:53:00", "Техническое замечание: monitor failed", "red"),
        ]
        self.assertEqual(len(ui.filter_journal_events(events, "gpu")), 3)
        self.assertEqual(len(ui.filter_journal_events(events, "control")), 3)
        self.assertEqual([e[1] for e in ui.filter_journal_events(events, "errors")], ["Техническое замечание: monitor failed"])
        self.assertEqual([e[1] for e in ui.filter_journal_events(events, query="whisper")], ["DSH Whisper выгружен из видеопамяти"])
        self.assertEqual([e[1] for e in ui.filter_journal_events(events, "control", "возобновлён")], ["Контроль возобновлён"])
        self.assertEqual(ui.filter_journal_events(events, "gpu", "нет такого"), [])

    def test_journal_sort_order_toggles(self):
        events = [("11:00:00", "Первое", "muted"), ("11:01:00", "Второе", "muted")]
        self.assertEqual([e[1] for e in ui.order_journal_events(events, False)], ["Первое", "Второе"])
        self.assertEqual([e[1] for e in ui.order_journal_events(events, True)], ["Второе", "Первое"])

    def test_repository_update_time_is_formatted(self):
        self.assertEqual(ui.format_updated_at("not-a-date"), "not-a-date")
        self.assertRegex(ui.format_updated_at("2026-12-27T12:43:12+03:00"), r"^\d{2}\.\d{2}\.\d{4} · \d{2}:\d{2}$")
        self.assertRegex(ui.repository_updated_at(), r"^\d{4}-\d{2}-\d{2}T")

    def test_vram_rows_mark_roles_and_skip_dwm(self):
        processes = [
            {"pid": 10, "name": "cs2.exe", "dedicatedMiB": 2236.6},
            {"pid": 11, "name": "python.exe", "dedicatedMiB": 1648.9},
            {"pid": 12, "name": "dwm.exe", "dedicatedMiB": 4892.6},
            {"pid": 13, "name": "explorer.exe", "dedicatedMiB": 137.9},
            {"pid": 14, "name": "chrome.exe", "dedicatedMiB": 226.0},
        ]
        rows = ui.vram_process_rows(processes, {10}, {11})
        self.assertEqual([row["name"] for row in rows], ["cs2.exe", "python.exe", "chrome.exe", "explorer.exe"])
        self.assertEqual([row["role"] for row in rows], ["Под наблюдением", "ИИ-модель", "Прочее", "Система"])
        self.assertEqual([row["tag"] for row in rows], ["tracked", "model", "other", "system"])

    def test_russian_process_count(self):
        self.assertEqual(ui.plural_ru(1, "процесс", "процесса", "процессов"), "процесс")
        self.assertEqual(ui.plural_ru(2, "процесс", "процесса", "процессов"), "процесса")
        self.assertEqual(ui.plural_ru(5, "процесс", "процесса", "процессов"), "процессов")
        self.assertEqual(ui.plural_ru(11, "процесс", "процесса", "процессов"), "процессов")
        self.assertEqual(ui.plural_ru(24, "процесс", "процесса", "процессов"), "процесса")

    def test_vram_columns_sort_ascending_and_descending(self):
        rows = [
            {"pid": 3, "name": "Beta.exe", "role": "Прочее", "dedicatedMiB": 10.0},
            {"pid": 1, "name": "alpha.exe", "role": "Система", "dedicatedMiB": 100.0},
            {"pid": 2, "name": "Gamma.exe", "role": "ИИ-модель", "dedicatedMiB": 50.0},
        ]
        self.assertEqual([r["name"] for r in ui.sort_vram_rows(rows, "memory", True)], ["alpha.exe", "Gamma.exe", "Beta.exe"])
        self.assertEqual([r["name"] for r in ui.sort_vram_rows(rows, "memory", False)], ["Beta.exe", "Gamma.exe", "alpha.exe"])
        self.assertEqual([r["name"] for r in ui.sort_vram_rows(rows, "name", False)], ["alpha.exe", "Beta.exe", "Gamma.exe"])
        self.assertEqual([r["pid"] for r in ui.sort_vram_rows(rows, "pid", False)], [1, 2, 3])
        self.assertEqual([r["pid"] for r in ui.sort_vram_rows(rows, "pid", True)], [3, 2, 1])
        self.assertEqual([r["role"] for r in ui.sort_vram_rows(rows, "role", False)], ["ИИ-модель", "Прочее", "Система"])

    def test_update_version_comparison(self):
        self.assertFalse(updater.version_is_newer("v2.1.0", "2.1"))
        self.assertTrue(updater.version_is_newer("v2.1.1", "2.1.0"))
        self.assertTrue(updater.version_is_newer("v2.2.0-rc.1", "2.1.9"))
        self.assertFalse(updater.version_is_newer("v2.1.0", "2.1.0"))

    def test_vram_kill_protection(self):
        good = {"pid": 123, "name": "game.exe", "tag": "other", "dedicatedMiB": 100.0}
        system = {"pid": 4, "name": "System", "tag": "system", "dedicatedMiB": 20.0}
        self.assertEqual(ui.vram_kill_block_reason(good, {999}), "")
        self.assertIn("Системный", ui.vram_kill_block_reason(system, {999}))
        self.assertIn("GPU Guard", ui.vram_kill_block_reason(good, {123}))
        self.assertEqual(ui.vram_kill_block_reason(None, set()), "")

    def test_update_check_reports_available_release(self):
        release = {"tag": "v2.2.0", "version": "2.2.0", "name": "GPU Guard 2.2.0", "url": "https://example.invalid/release", "published_at": "2026-12-27T10:00:00Z"}
        state = {"allowed": True, "reason": "", "branch": "main"}
        with mock.patch.object(updater, "fetch_latest_release", return_value=release), mock.patch.object(updater, "git_update_state", return_value=state):
            result = updater.check_for_update(Path("C:/definitely-not-used"), "2.1.0")
        self.assertTrue(result["ok"])
        self.assertTrue(result["update_available"])
        self.assertTrue(result["can_update"])
        self.assertEqual(result["latest_version"], "2.2.0")

    def test_updater_refuses_non_git_and_unpublished_branch(self):
        with tempfile.TemporaryDirectory() as folder:
            state = updater.git_update_state(Path(folder))
        self.assertFalse(state["allowed"])
        self.assertIn("git", state["reason"])
        with mock.patch.object(updater, "git_update_state", return_value={"allowed": False, "reason": "текущая ветка feature не main", "branch": "feature"}):
            result = updater.install_update(Path("C:/definitely-not-used"), "v2.2.0")
        self.assertFalse(result["ok"])
        self.assertIn("feature", result["error"])


if __name__ == "__main__":
    unittest.main()
