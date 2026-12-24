"""Run with: python -m unittest discover tests"""
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import pyautogui  # noqa: F401
except Exception:
    sys.modules["pyautogui"] = mock.MagicMock()

from core import confirm, guard
from core.quit import FreezeWatch


class CameraAndLockGateTest(unittest.TestCase):
    def test_camera_and_lock_wait_for_the_user(self):
        for name, params in [
            ("sentry_protocol", {"action": "activate"}),
            ("sentry_protocol", {"action": "LOCKDOWN "}),
            ("gesture_control", {"action": "start"}),
            ("gesture_control", {}),                      # starts by default
            ("macro_protocol", {"protocol_name": "Lockdown protocol"}),
            ("macro_protocol", {"action": "run", "name": "night"}),
            ("iot_overlord", {"action": "lockdown"}),
            ("system_utility", {"action": "lock"}),
            ("system_utility", {"action": "sleep"}),
            ("omni_telepathy", {"action": "lock"}),
            ("omni_telepathy", {"action": "control", "command": "lock"}),
        ]:
            with self.subTest(name=name, params=params):
                self.assertIsNotNone(guard.needs_confirmation(name, params))

    def test_stopping_and_looking_up_are_not_interrupted(self):
        for name, params in [
            ("sentry_protocol", {"action": "deactivate"}),
            ("sentry_protocol", {}),
            ("gesture_control", {"action": "stop"}),
            ("macro_protocol", {"action": "list"}),
            ("macro_protocol", {"protocol_name": "code"}),
            ("iot_overlord", {"action": "theme"}),
            ("system_utility", {"action": "battery"}),
            ("omni_telepathy", {"action": "control", "command": "mute"}),
        ]:
            with self.subTest(name=name, params=params):
                self.assertIsNone(guard.needs_confirmation(name, params))

    def test_locking_through_computer_settings_waits(self):
        from actions import computer_settings as cs
        shown, locked = [], []
        confirm.bind(show=lambda t, d: shown.append(t), hide=lambda: None)
        self.addCleanup(confirm.bind, None, None)
        self.addCleanup(setattr, confirm, "_pending", None)
        with mock.patch.dict(cs.ACTION_MAP, lock_screen=lambda: locked.append(1)), \
                mock.patch.object(cs, "_PYAUTOGUI", True):
            for params in ({"action": "lock_screen"}, {"description": "lock the pc"}):
                confirm._pending = None
                self.assertIn("CONFIRMATION_PENDING", cs.computer_settings(params))
        self.assertEqual(len(shown), 2)
        self.assertEqual(locked, [])

    def test_camera_watch_never_locks_by_itself(self):
        source = (ROOT / "actions" / "sentry_protocol.py").read_text(encoding="utf-8")
        worker = source.split("def _sentry_worker")[1].split("\ndef ")[0]
        self.assertNotIn("_lock_workstation", worker)

    def test_no_face_recognition_left(self):
        for path in [ROOT / "main.py", ROOT / "ui.py",
                     *(ROOT / "actions").glob("*.py"), *(ROOT / "core").glob("*.py")]:
            text = path.read_text(encoding="utf-8").lower()
            self.assertIsNone(re.search(r"biometric|haarcascade|cascadeclassifier|face_id", text),
                              path.name)


class OneLookTest(unittest.TestCase):
    """The webcam view asks each time, and a click covers one picture."""

    def setUp(self):
        try:
            import main
        except Exception as e:
            self.skipTest(f"main.py needs the full install: {e}")
        self.ask = main.JarvisLive._ask_for_camera
        self.live = mock.Mock(_camera_allowed_until=0.0)
        self.done = threading.Event()
        confirm.bind(show=lambda t, d: None, hide=lambda: None,
                     result=lambda t, o: self.done.set())
        self.addCleanup(confirm.bind, None, None)
        self.addCleanup(setattr, confirm, "_pending", None)

    def _answer(self, accepted):
        confirm.resolve(accepted)
        self.assertTrue(self.done.wait(5))

    def test_a_click_allows_one_look(self):
        self.assertIn("CONFIRMATION_PENDING", self.ask(self.live))
        self._answer(True)
        self.assertIsNone(self.ask(self.live))
        self.assertIn("CONFIRMATION_PENDING", self.ask(self.live))

    def test_cancel_allows_nothing(self):
        self.ask(self.live)
        self._answer(False)
        self.assertIn("CONFIRMATION_PENDING", self.ask(self.live))


class FreezeWatchTest(unittest.TestCase):
    def test_a_stuck_window_is_closed_and_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, closed = Path(tmp) / "logs" / "freeze.log", threading.Event()
            FreezeWatch(limit=3, tick=0.02, log=log, on_freeze=closed.set).beat()
            self.assertTrue(closed.wait(5))
            self.assertIn("test_a_stuck_window", log.read_text())

    def test_a_working_window_is_left_alone(self):
        closed = threading.Event()
        watch = FreezeWatch(limit=20, tick=0.02, log=Path(os.devnull), on_freeze=closed.set)
        self.addCleanup(setattr, watch, "_limit", float("inf"))
        for _ in range(40):
            watch.beat()
            time.sleep(0.02)
        self.assertFalse(closed.is_set())


# The real window, with a worker thread that never finishes.
_APP = """
import sys, threading, time
sys.path.insert(0, {root!r})
from core import quit
quit.allow_ctrl_c()
from ui import JarvisUI
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtTest import QTest
{before}
ui = JarvisUI("ultron_avatar.png")
threading.Thread(target=time.sleep, args=(600,)).start()
win = ui._win
def go():
    {act}
QTimer.singleShot(500, go)
print("ready", flush=True)
ui.root.mainloop()
quit.exit_now()
"""


class QuitTest(unittest.TestCase):
    def _start(self, act, before=''):
        try:
            import PyQt6.QtTest  # noqa: F401
        except Exception as e:
            self.skipTest(f"PyQt6 is not installed: {e}")
        p = subprocess.Popen([sys.executable, "-c", _APP.format(root=str(ROOT), act=act, before=before)],
                             cwd=ROOT, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stderr.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def test_quit_key_closes_ultron_even_from_full_screen(self):
        p = self._start("win.showFullScreen(); win.activateWindow(); "
                        "QTest.keyClick(win, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)")
        self.assertEqual(p.wait(30), 0, "")

    def test_escape_leaves_full_screen(self):
        p = self._start("win.showFullScreen(); win.activateWindow(); "
                        "QTest.keyClick(win, Qt.Key.Key_Escape); "
                        "quit.exit_now(7 if not win.isFullScreen() else 1)")
        self.assertEqual(p.wait(30), 7)

    def test_mac_never_uses_native_full_screen(self):
        # An ended app can leave its full-screen Space covering the Mac.
        p = self._start("win._toggle_fullscreen(); "
                        "big = win.isMaximized() and not win.isFullScreen(); "
                        "hint = win.windowFlags() & Qt.WindowType.WindowFullscreenButtonHint; "
                        "win._toggle_fullscreen(); "
                        "quit.exit_now(7 if big and not hint and not win.isMaximized() else 1)",
                        before="import ui as u; u._OS = 'Darwin'")
        self.assertEqual(p.wait(30), 7)

    @unittest.skipIf(os.name == "nt", "signals work differently on Windows")
    def test_ctrl_c_works_while_the_window_is_stuck(self):
        p = self._start("print('stuck', flush=True); time.sleep(600)")
        while p.stdout.readline().strip() != "stuck":
            self.assertIsNone(p.poll())
        p.send_signal(signal.SIGINT)
        self.assertEqual(p.wait(10), -signal.SIGINT)


if __name__ == "__main__":
    unittest.main()
