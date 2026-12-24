"""Run with: python -m unittest discover tests"""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.routines import desktop
from core.routines.engine import RoutineEngine
from core.routines.rules import describe_rule


class Host:
    def __init__(self):
        self.is_ready, self.idle, self.done = True, 0.0, []

    def ready(self):
        return self.is_ready

    def idle_seconds(self):
        return self.idle

    def say(self, text):
        self.done.append(text)

    def prompt(self, text):
        self.done.append(text)

    def builtin(self, name, options):
        self.done.append(name)

    def start_task(self, text, agent, minutes, deliver):
        self.done.append(("task", text))

    def log(self, text):
        pass


class RoutinesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "routines.json"
        self.host = Host()
        self.at("2026-12-23 07:00")          # a Wednesday
        self.engine = self._engine()

    def at(self, text):
        self.now = datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()

    def _engine(self):
        return RoutineEngine(self.path, self.host, clock=lambda: self.now, mono=lambda: self.now,
                             log=lambda *_: None, autostart=False)

    def _daily(self, time, **kw):
        return self.engine.add("Reminder", "say", "Stretch", {"type": "time", "rule": {"type": "weekly", "time": time}}, **kw)

    def test_a_reminder_waits_until_the_user_is_not_talking(self):
        self._daily("08:00")
        self.at("2026-12-23 08:01")
        self.engine.tick()
        self.assertEqual(self.host.done, [])
        self.host.idle = 60
        self.engine.tick()
        self.engine.tick()
        self.assertEqual(self.host.done, ["Stretch"])

    def test_a_reminder_missed_by_hours_is_skipped_not_spoken_late(self):
        self._daily("08:00")
        again = self._engine()               # the computer was off all day
        self.host.idle = 60
        self.at("2026-12-23 20:00")
        again.tick()
        self.assertEqual(self.host.done, [])
        self.assertIn("skipped", again.list()[0]["last_result"])

    def test_quiet_hours_hold_back_only_unprompted_routines(self):
        self.engine.set_quiet_hours("22:00-07:30")
        self.engine.add("Check-in", "builtin", builtin="checkin", trigger={"type": "idle", "minutes": 15})
        self._daily("23:00")
        self.host.idle = 3600
        self.at("2026-12-23 23:00")
        self.engine.tick()
        self.assertEqual(self.host.done, ["Stretch"])
        self.at("2026-12-24 07:31")
        self.engine.tick()
        self.assertIn("checkin", self.host.done)

    def test_the_briefing_follows_the_old_switch_and_runs_once(self):
        desktop.seed_defaults(self.engine, brief_enabled=True)
        self.engine.session_started(awake=True)
        self.engine.tick()
        self.engine.session_started(awake=True)      # a reconnect is not a new start
        self.engine.tick()
        self.assertEqual(self.host.done, ["briefing"])
        desktop.seed_defaults(self.engine, brief_enabled=True)
        self.assertEqual(len(self.engine.list()), 3)

    def test_the_briefing_stays_off_when_it_was_off(self):
        desktop.seed_defaults(self.engine, brief_enabled=False)
        self.engine.session_started(awake=True)
        self.engine.tick()
        self.assertEqual(self.host.done, [])

    def test_days_are_named(self):
        rule = {"type": "weekly", "time": "08:30", "days": [1, 2, 3, 4, 5]}
        self.assertIn("on weekdays", describe_rule(rule))
        self.assertIn("on Mon, Sun", describe_rule({**rule, "days": [1, 7]}))


if __name__ == "__main__":
    unittest.main()
