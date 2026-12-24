"""Run with: python -m unittest discover tests"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import window_control as wc

ONE = [(0, 25, 1440, 875)]
TWO = ONE + [(1440, 0, 1920, 1080)]


def row(pid, app, front, title, rect=(100, 100, 800, 600), mini="false"):
    return "\t".join(map(str, (pid, app, front, 1, *rect, mini, title)))


class PlacementTest(unittest.TestCase):
    def test_names(self):
        apps = ["Google Chrome", "Notes", "Notion"]
        self.assertEqual(wc.match_app("chrome", apps), ["Google Chrome"])
        self.assertEqual(wc.match_app("NOTES", apps), ["Notes"])
        self.assertEqual(wc.match_app("not", apps), ["Notes", "Notion"])
        self.assertEqual(wc.match_app("Slack", apps), [])

    def test_places(self):
        rect = (100, 100, 800, 600)
        self.assertEqual(wc.target_rect("maximize", rect, ONE), ONE[0])
        self.assertEqual(wc.target_rect("snap_left", rect, ONE), (0, 25, 720, 875))
        self.assertEqual(wc.target_rect("snap_right", rect, ONE), (720, 25, 720, 875))
        self.assertEqual(wc.target_rect("move_to_monitor", rect, TWO), (1540, 75, 800, 600))
        for screens, monitor in ((ONE, "next"), (TWO, "3")):
            with self.assertRaises(ValueError):
                wc.target_rect("move_to_monitor", rect, screens, monitor)


class ControlTest(unittest.TestCase):
    """macOS itself is replaced: these check what is asked of it and what is believed."""

    def setUp(self):
        self.acts, self.answer = [], ""
        self.windows = "\n".join([row(os.getpid(), "Python", "true", "Ultron"),
                                  row(11, "Notes", "false", "Shopping"),
                                  row(12, "Notion", "false", "Plan")])

        def osascript(script, *args):
            if script is wc._LIST:
                return self.windows
            self.acts.append(args)
            return self.answer
        for patch in (mock.patch.object(wc, "_osascript", osascript),
                      mock.patch.object(wc, "_screens", lambda: ONE),
                      mock.patch.object(wc.platform, "system", lambda: "Darwin"),
                      mock.patch.object(wc, "_before", {})):
            patch.start()
            self.addCleanup(patch.stop)

    def test_snap_and_put_back(self):
        self.answer = "0,25,720,875,true"
        self.assertIn("done", wc.window_control({"action": "snap_left", "app": "notes"}))
        self.answer = "100,100,800,600,true"
        self.assertIn("done", wc.window_control({"action": "restore", "app": "notes"}))
        self.assertEqual([a[0] for a in self.acts], [11, 11])
        self.assertEqual(self.acts[1][3:], (100, 100, 800, 600))

    def test_a_window_that_did_not_move_is_not_called_done(self):
        self.answer = "100,100,800,600,true"
        self.assertIn("unverified", wc.window_control({"action": "maximize", "app": "notes"}))

    def test_two_possible_apps_are_asked_about(self):
        self.assertIn("Notes, Notion", wc.window_control({"action": "focus", "app": "not"}))
        self.assertEqual(self.acts, [])

    def test_ultrons_own_window_is_left_alone(self):
        self.assertIn("failed", wc.window_control({"action": "minimize", "app": "python"}))
        self.assertEqual(self.acts, [])

    def test_full_screen_windows_are_left_alone(self):
        self.answer = "fullscreen"
        self.assertIn("failed", wc.window_control({"action": "maximize", "app": "notes"}))

    def test_other_systems_get_a_plain_answer(self):
        with mock.patch.object(wc.platform, "system", lambda: "Linux"):
            self.assertIn("only on a Mac", wc.window_control({"action": "list"}))


class ScriptTest(unittest.TestCase):
    def _run(self, **result):
        done = mock.Mock(**{"returncode": 0, "stdout": "", "stderr": "", **result})
        return mock.patch.object(wc.subprocess, "run", return_value=done)

    def test_values_are_arguments_never_script_text(self):
        with self._run() as run:
            wc._osascript(wc._ACT, '"; do shell script "x')
        self.assertEqual(run.call_args.args[0], ["osascript", "-", '"; do shell script "x'])
        self.assertEqual(run.call_args.kwargs["input"], wc._ACT)

    def test_a_missing_permission_is_explained(self):
        with self._run(returncode=1, stderr="not allowed assistive access. (-1719)"):
            with self.assertRaisesRegex(wc.CannotControl, "Accessibility"):
                wc._osascript(wc._LIST)


if __name__ == "__main__":
    unittest.main()
