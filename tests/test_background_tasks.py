"""Run with: python -m unittest discover tests"""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.tasks import agents, research, web
from core.tasks.brain import NoModel
from core.tasks.engine import TaskEngine
from core.tasks.tools import KNOWN, TaskTools


def quiet(*_):
    pass


def call(name, **args):
    return {"text": "", "calls": [{"id": name, "name": name, "args": args}]}


class EngineTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _engine(self, ask, tools=None):
        def factory(task, profile):
            return tools or TaskTools(self.dir / "tasks" / task["id"], profile.tools, log=quiet)
        eng = TaskEngine(self.dir / "tasks", self.dir / "reports", [ROOT / "agents"], ask_fn=ask,
                         tools_factory=factory, tick=0.02, log=quiet, context_fn=lambda: {"assistant_name": "Ultron", "user_name": ""})
        self.addCleanup(eng.shutdown, 5)
        return eng

    def _wait(self, eng, tid, status):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if eng.get(tid)["status"] == status:
                return eng.get(tid)
            time.sleep(0.01)
        self.fail(f"still {eng.get(tid)['status']}, not {status}")

    def test_a_task_carries_on_after_ultron_is_closed(self):
        eng = None

        def first(system, turns, decls):
            if len(turns) > 1:              # the second round: Ultron is closed meanwhile
                eng._stop.set()
                for flags in eng._flags.values():
                    flags["halt"] = True
            return call("notes", action="add", text=f"fact {len(turns)}")

        eng = self._engine(first)
        tid = eng.start("Plan a weekend")["id"]
        end = time.monotonic() + 10
        while eng._workers.get(tid) is None or eng._workers[tid].is_alive():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)
        self.assertEqual(eng.get(tid)["status"], "running")

        seen = []

        def second(system, turns, decls):
            seen.append(turns)
            return {"text": "The plan.", "calls": []}

        again = self._engine(second)
        done = self._wait(again, tid, "done")
        self.assertEqual(done["result"], "The plan.")
        self.assertIn("fact 1", str(seen[0]))
        self.assertTrue(Path(done["report"]).is_file())

    def test_out_of_quota_waits_instead_of_failing(self):
        def ask(*_):
            raise NoModel("quota", transient=True)
        eng = self._engine(ask)
        self._wait(eng, eng.start("Anything")["id"], "waiting_quota")

    def test_a_wrong_key_fails_with_the_reason(self):
        def ask(*_):
            raise NoModel("the key is not valid", transient=False)
        eng = self._engine(ask)
        task = self._wait(eng, eng.start("Anything")["id"], "failed")
        self.assertIn("not valid", task["error"])

    def test_research_checks_each_quote_on_the_page(self):
        page = "The Alpha car drove 412 kilometres in the winter test. The Beta car drove 390."
        plan = '{"goal": "range", "subquestions": [{"q": "How far?", "queries": []}]}'
        findings = [
            {"claim": "Alpha: 412 km", "source_url": "https://a.example/x", "quote": "drove 412 kilometres in the winter test"},
            {"claim": "Alpha is best", "source_url": "https://a.example/x", "quote": "Alpha is the best car ever made"},
        ]

        def ask(system, turns, decls):
            if "[PHASE: PLAN]" in system:
                return {"text": plan, "calls": []}
            if "[PHASE: INVESTIGATE]" in system:
                if len(turns) == 1:
                    return {"text": "", "calls": [{"id": str(i), "name": "record_finding", "args": f}
                                                  for i, f in enumerate(findings)]}
                return call("subquestion_done", summary="412 km", confidence="high")
            if "[PHASE: WRITE]" in system:
                return {"text": "Alpha drove 412 km [1], see also [7].", "calls": []}
            return {"text": '{"gaps": [], "unsupported": []}', "calls": []}

        doc = {"url": "https://a.example/x", "title": "Winter test", "text": page}
        with mock.patch.object(web, "fetch_document", return_value=doc), \
             mock.patch.object(web, "format_page", return_value=page):
            eng = self._engine(ask)
            task = self._wait(eng, eng.start("Range?", agent="researcher")["id"], "done")
        self.assertIn("1 of 2 quotes verified", task["result"])
        self.assertIn("412 km [1], see also [?]", task["result"])
        self.assertIn("Winter test — https://a.example/x", task["result"])


class ToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "task"

    def test_background_agents_cannot_act_on_the_computer(self):
        acting = {"system_command", "self_evolution", "code_helper", "computer_control", "send_message",
                  "open_app", "ghost_pilot", "camera_watch", "window_control", "file_controller"}
        self.assertFalse(acting & set(KNOWN))
        for profile in agents.load([ROOT / "agents"], log=quiet).values():
            self.assertLessEqual(set(profile.tools), set(KNOWN))
        tools = TaskTools(self.dir, ["system_command", "notes"], log=quiet)
        self.assertEqual(tools.names, ["notes"])
        self.assertIn("failed", tools.execute("system_command", {"command": "ls"}))

    def test_an_agent_that_reads_the_web_cannot_read_memory(self):
        self.assertNotIn("recall_memory", TaskTools(self.dir, ["fetch_page", "recall_memory"], log=quiet).names)
        self.assertIn("recall_memory", TaskTools(self.dir, ["notes", "recall_memory"], log=quiet).names)

    def test_files_are_read_not_run_and_stay_in_the_folder(self):
        tools = TaskTools(self.dir, ["file_processor", "write_file"], log=quiet)
        for action in ("run", " Test "):
            self.assertIn("not available", tools.execute("file_processor", {"action": action, "file_path": "a.py"}))
        self.assertIn("outside", tools.execute("file_processor", {"action": "read", "file_path": "../../secret"}))
        self.assertIn("outside", tools.execute("write_file", {"path": "/tmp/x", "content": "x"}))

    def test_pages_on_the_home_network_are_refused(self):
        for url in ("http://127.0.0.1/", "http://192.168.1.1/", "http://localhost:8000/", "file:///etc/passwd"):
            with self.subTest(url=url), self.assertRaises(web.Refused):
                web.check_url(url)


class ResearchHelpersTest(unittest.TestCase):
    def test_quotes(self):
        page = "Prices rose by 4.2% in May, the office said on Monday, and are expected to fall again by the autumn."
        self.assertEqual(research.quote_support("prices rose by 4.2% in May", page), "exact")
        self.assertEqual(research.quote_support("Prices fell in May", page), "missing")
        self.assertEqual(research.quote_support(
            "Prices rose by 4.2% in May, the office said on Monday, and are expected to fall soon", page), "partial")

    def test_json_among_other_text(self):
        self.assertEqual(research.parse_json('Here: {"a": 1} and {that is it}'), {"a": 1})
        self.assertIsNone(research.parse_json("nothing"))

    def test_only_real_sources_are_cited(self):
        self.assertEqual(research.fix_citations("x [1, 9] y [2]", {1, 2}), "x [1, ?] y [2]")


if __name__ == "__main__":
    unittest.main()
