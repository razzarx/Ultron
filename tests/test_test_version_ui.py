"""Run with: python -m unittest discover tests"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication
except Exception as e:
    raise unittest.SkipTest(f"PyQt6 is not installed: {e}")

from memory import config_manager


class WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ui
        cls.app = QApplication.instance() or QApplication([])
        with mock.patch.object(config_manager, "load_api_keys", return_value={}), \
             mock.patch.object(ui.MainWindow, "_check_config", lambda self: True):
            cls.win = ui.MainWindow(str(ROOT / "ultron_avatar.png"))

    def test_ultrons_face_is_the_default_centre(self):
        self.assertEqual(self.win.hud.hud_style, "face")
        self.assertEqual(type(self.win.hud._avatar).__name__, "UltronAvatar")

    def test_it_says_it_is_the_test_version(self):
        from gui.theme import APP_VERSION
        self.assertEqual(APP_VERSION, "TEST VERSION")

    def test_every_drawer_button_is_still_there(self):
        for name in ("_drawer_btn", "_ctrl_btn", "_mute_btn", "_autostart_btn", "_brief_btn"):
            self.assertTrue(hasattr(self.win, name), name)


class LookSettingsTest(unittest.TestCase):
    def test_broken_values_fall_back(self):
        saved = {"ui_look": {"panels": "round", "glow": 900, "glass": "x", "modules": {"tasks": False}}}
        with mock.patch.object(config_manager, "load_api_keys", return_value=saved):
            look = config_manager.get_ui_look()
        self.assertEqual((look["panels"], look["glow"], look["glass"]), ("hud", 100, 55))
        self.assertFalse(look["modules"]["tasks"])
        self.assertTrue(look["modules"]["systems"])


if __name__ == "__main__":
    unittest.main()
