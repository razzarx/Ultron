"""Run with: python -m unittest discover tests"""
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import pyautogui  # noqa: F401
except Exception:           # no display, or not installed: nothing here moves a mouse
    sys.modules["pyautogui"] = mock.MagicMock()

from core import confirm, guard
from core.action_loader import ActionRecord, ActionRegistry


class GateTest(unittest.TestCase):
    def setUp(self):
        self.shown, self.results, self.ran = [], [], []
        self.done = threading.Event()

        def result(title, outcome):
            self.results.append(outcome)
            self.done.set()

        confirm.bind(show=lambda t, d: self.shown.append((t, d)),
                     hide=lambda: None, result=result)
        self.addCleanup(self._reset)
        names = ["system_command", "self_evolution", "code_helper", "dev_agent",
                 "computer_control", "ghost_pilot", "weather_report", "file_processor"]
        self.registry = ActionRegistry(
            {n: ActionRecord(name=n, handler=self._handler(n), valid=True) for n in names},
            lambda m: None)

    def _reset(self):
        confirm._pending = None
        confirm.bind(None, None)

    def _handler(self, name):
        def run(parameters, **kwargs):
            self.ran.append((name, parameters))
            return f"{name} output"
        return run

    def _answer(self, accepted):
        confirm.resolve(accepted)
        self.assertTrue(self.done.wait(5))

    def test_code_running_tools_wait_for_the_user(self):
        for name, params in [
            ("system_command", {"command": "ls"}),
            ("self_evolution", {"tool_name": "x", "code": "print(1)"}),
            ("self_evolution", {}),
            ("self_evolution", {"action": "test", "tool_name": "x"}),
            ("code_helper", {"action": "run", "file_path": "a.py"}),
            ("code_helper", {"action": "build"}),
            ("code_helper", {}),
            ("dev_agent", {"description": "a game"}),
            ("file_processor", {"action": "run", "file_path": "a.py"}),
        ]:
            with self.subTest(name=name, params=params):
                confirm._pending = None
                self.assertIn("CONFIRMATION_PENDING", self.registry.run(name, params))
                self.assertEqual(self.ran, [])

    def test_harmless_calls_are_not_interrupted(self):
        for name, params in [("weather_report", {}), ("file_processor", {"action": "summarize"}), ("code_helper", {"action": "explain"}),
                             ("self_evolution", {"action": "list"}),
                             ("computer_control", {"action": "click"})]:
            self.assertEqual(self.registry.run(name, params), f"{name} output")
        self.assertEqual(self.shown, [])

    def test_confirm_runs_exactly_what_was_shown(self):
        params = {"command": "echo hi"}
        self.registry.run("system_command", params)
        params["command"] = "rm -rf ~"
        self._answer(True)
        self.assertEqual(self.shown[0][1], "echo hi")
        self.assertEqual(self.ran, [("system_command", {"command": "echo hi"})])
        self.assertEqual(self.results, ["system_command output"])

    def test_cancel_runs_nothing(self):
        self.registry.run("system_command", {"command": "ls"})
        self._answer(False)
        self.assertEqual(self.ran, [])

    def test_expired_confirmation_runs_nothing(self):
        self.registry.run("system_command", {"command": "ls"})
        confirm._pending.at -= confirm.TIMEOUT_SECONDS + 1
        self._answer(True)
        self.assertEqual(self.ran, [])

    def test_second_request_cannot_replace_the_first(self):
        self.registry.run("system_command", {"command": "ls"})
        self.registry.run("system_command", {"command": "rm -rf ~"})
        self._answer(True)
        self.assertEqual(self.ran, [("system_command", {"command": "ls"})])

    def test_assistant_cannot_click_confirm_itself(self):
        self.registry.run("system_command", {"command": "ls"})
        for name in guard.INPUT_TOOLS:
            self.registry.run(name, {"action": "click"})
        self.assertEqual(self.ran, [])

    def test_nothing_runs_without_an_interface(self):
        confirm.bind(None, None)
        self.registry.run("system_command", {"command": "ls"})
        self.assertEqual(self.ran, [])

    def test_hidden_characters_are_shown(self):
        self.registry.run("system_command", {"command": "echo \u202e\r x"})
        self.assertEqual(self.shown[0][1], "echo \\u202e\\u000d x")

    def test_macro_commands_wait(self):
        from actions import macro_protocol
        with tempfile.TemporaryDirectory() as d:
            marker = Path(d) / "ran"
            proto = {"mine": {"apps": [], "command": f"touch '{marker}'"}}
            with mock.patch.object(macro_protocol, "_load_custom_protocols", return_value=proto):
                self.assertIn("CONFIRMATION_PENDING", macro_protocol.run_protocol("mine"))
            self.assertFalse(marker.exists())
        self.assertIn("touch", self.shown[0][1])


class DesktopTest(unittest.TestCase):
    def test_generated_code_waits(self):
        from actions import desktop
        shown = []
        confirm._pending = None
        confirm.bind(lambda t, d: shown.append(d), lambda: None)
        with mock.patch.object(desktop, "_run_generated_code") as run:
            desktop._execute_generated_code("print('hi')")
            run.assert_not_called()
        confirm._pending = None
        confirm.bind(None, None)
        self.assertEqual(shown, ["print('hi')"])


class TelegramPairingTest(unittest.TestCase):
    def test_only_the_code_pairs(self):
        from core import telegram_bot
        with mock.patch.object(telegram_bot, "save_telegram_config") as save:
            bot = telegram_bot.TelegramBot("token")
            bot.send_message = mock.Mock()
            bot._handle_message({"chat": {"id": 1}, "text": "/start"})
            self.assertEqual(bot.chat_id, "")
            save.assert_not_called()
            bot._handle_message({"chat": {"id": 2}, "text": bot._pair_code.upper()})
            self.assertEqual(bot.chat_id, "2")
            save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
