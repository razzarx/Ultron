"""Run with: python -m unittest discover tests"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import drone_swarm, hive as tool
from core import hive, hive_repo, notion_pages
from core.action_loader import _call_handler
from memory import cerebro_graph as graph
from memory import embeddings


class HiveTest(unittest.TestCase):
    """The hive with a scripted model in place of the real one."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.prompts = {}
        self.plan = [{"agent": "researcher", "work": "find laptop prices", "search": "laptop price", "after": []},
                     {"agent": "planner", "work": "plan the purchase", "after": [0]}]
        self.broken = set()
        self.team = hive._BUILT_IN
        for target, name, value in (
                (hive, "load_specialists", lambda: self.team),
                (graph, "_DB_PATH", Path(folder.name) / "graph.db"),
                (embeddings, "available", lambda: False),
                (hive, "_think", self.think),
                (hive_repo, "_settings", dict),     # not connected, whatever this computer has
                (notion_pages, "is_connected", lambda: False),
                (hive, "_search", lambda q: ("Price is 900", ["https://shop.example"])),
                (tool, "_REPORTS_DIR", Path(folder.name))):
            self.swap(target, name, value)

    def swap(self, target, name, value):
        patch = mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def think(self, system, prompt):
        if "Split the user's request" in system:
            return "```json\n" + json.dumps(self.plan) + "\n```"
        if "Merge their results" in system:
            self.prompts["merge"] = prompt
            return "Buy it [researcher]"
        agent = next(a for a, s in self.team.items() if system.startswith(s.role))
        self.prompts[agent] = prompt
        if agent in self.broken:
            raise RuntimeError("no quota")
        return f'{agent} result\nFACTS: [{{"title": "Цена от {agent}", "detail": "900"}}]'

    def test_later_tasks_get_earlier_results_and_the_shared_memory(self):
        outcome = hive.run("buy a laptop")
        self.assertIn("researcher result", self.prompts["planner"])
        self.assertIn("planner result", self.prompts["merge"])
        self.assertIn("researcher: find laptop prices [1 facts saved to memory]", outcome.report())
        self.assertIn("https://shop.example", outcome.report())
        self.assertIn("https://shop.example", hive._recall("цена от researcher"))

    def test_an_agent_cannot_replace_what_the_user_said(self):
        graph.upsert_node("laptop", "device", "Laptop", {"budget": "500"}, source="the user")
        hive.run("buy a laptop")
        self.assertEqual(graph.semantic_query("laptop")[0]["properties"], {"budget": "500"})

    def connect(self, files):
        self.swap(hive_repo, "_settings", lambda: {"repository": "someone/notes"})
        self.swap(hive_repo, "refresh", lambda force=False: "")
        self.swap(hive_repo, "entries", lambda: [hive_repo.Entry(p, p, 1) for p in files])
        self.swap(hive_repo, "read", lambda entry: files[entry.path])

    def test_an_agent_gets_the_matching_lines_of_the_users_notes_and_no_more(self):
        self.connect({"tech.md": "Laptop budget is 700\nUnrelated line", "other.md": "Something else"})
        self.plan[1]["notes"] = "laptop budget"
        report = hive.run("buy a laptop").report()
        self.assertIn("Laptop budget is 700", self.prompts["planner"])
        self.assertNotIn("Unrelated line", self.prompts["planner"])
        self.assertNotIn("Laptop budget", self.prompts["researcher"])
        self.assertIn("source: Hive: tech.md", report)

    def test_notes_are_not_looked_up_when_hive_is_not_connected(self):
        self.plan[1]["notes"] = "laptop budget"
        with mock.patch.object(hive, "_notes") as notes:
            hive.run("buy a laptop")
        notes.assert_not_called()

    def test_unreadable_notes_do_not_stop_the_work(self):
        self.connect({})
        self.plan[1]["notes"] = "laptop budget"
        with mock.patch.object(hive_repo, "refresh", side_effect=hive_repo.HiveError("offline")):
            self.assertIn("Buy it", hive.run("buy a laptop").report())
        self.assertIn("could not be read: offline", self.prompts["planner"])

    def test_one_failure_is_reported_and_the_rest_goes_on(self):
        self.broken = {"researcher"}
        report = hive.run("buy a laptop").report()
        self.assertIn("researcher: find laptop prices [failed (no quota)]", report)
        self.assertIn("This task failed", self.prompts["planner"])
        self.assertIn("The researcher failed", self.prompts["merge"])

    def test_no_answer_when_everyone_failed(self):
        self.broken = set(hive._BUILT_IN)
        with self.assertRaisesRegex(RuntimeError, "no specialist finished"):
            hive.run("buy a laptop")

    def test_bad_plans_never_hang_or_misdirect(self):
        self.plan = [{"agent": "hacker", "work": "x"}, "junk",
                     {"agent": "coder", "work": "a", "after": [3, 0]},
                     {"agent": "planner", "work": "b", "after": [2, 3]}]
        self.assertEqual([(t.agent, t.after) for t in hive._plan("r", self.team)],
                         [("coder", []), ("planner", [0])])
        self.plan = []
        with self.assertRaisesRegex(RuntimeError, "usable plan"):
            hive._plan("r", self.team)

    def test_only_specialists_allowed_to_search_do(self):
        self.plan = [{"agent": "coder", "work": "a", "search": "x"},
                     {"agent": "researcher", "work": "b", "search": "y"}]
        self.assertEqual([t.search for t in hive._plan("r", self.team)], ["", "y"])

    def test_independent_tasks_run_side_by_side(self):
        self.plan = [{"agent": "analyst", "work": "a"}, {"agent": "coder", "work": "b"}]
        both = threading.Barrier(2, timeout=5)
        think = self.think

        def meet(system, prompt):
            if system.startswith((self.team["analyst"].role, self.team["coder"].role)):
                both.wait()
            return think(system, prompt)
        self.swap(hive, "_think", meet)
        self.assertEqual([t.error for t in hive.run("r").tasks], ["", ""])

    def test_tool_returns_at_once_and_reports_later(self):
        gate, spoken, done = threading.Event(), [], threading.Event()
        run = hive.run

        def slow(*args):
            gate.wait(5)
            return run(*args)
        self.swap(hive, "run", slow)

        def speak(text):
            spoken.append(text)
            done.set()
        self.assertIn("started", tool.hive({"action": "run", "request": "buy a laptop"}, speak=speak))
        self.assertIn("still working", tool.hive({"action": "run", "request": "another"}))
        gate.set()
        self.assertTrue(done.wait(5))
        self.assertNotIn("Buy it", spoken[0])       # spoken text arrives as if the user said it
        self.assertIn("Buy it", tool.hive({"action": "result"}))
        self.assertEqual(tool.hive({"action": "status"}), "The hive is idle.")

    def test_stop(self):
        with self.assertRaises(hive.Cancelled):
            hive.run("r", cancelled=lambda: True)


class SpecialistsTest(unittest.TestCase):
    def load(self, folder):
        with mock.patch("memory.config_manager.load_api_keys", return_value={"hive_path": folder}):
            return hive.load_specialists()

    def test_the_users_own_agents_are_used(self):
        with tempfile.TemporaryDirectory() as folder:
            agents = Path(folder) / ".claude" / "agents"
            agents.mkdir(parents=True)
            (agents / "scout.md").write_text(
                "---\nname: scout\ndescription: Finds: things.\ntools: Read, WebSearch\n---\n\nYou scout.\n",
                encoding="utf-8")
            (agents / "evolver.md").write_text("---\nname: evolver\n---\nX\n", encoding="utf-8")
            (agents / "notes.md").write_text("no header", encoding="utf-8")
            self.assertEqual(self.load(folder),
                             {"scout": hive.Specialist("Finds: things.", "You scout.", True)})

    def test_built_in_ones_without_the_folder(self):
        self.assertIs(self.load("/nowhere"), hive._BUILT_IN)

    def test_from_github_without_the_folder(self):
        entry = hive_repo.Entry(".claude/agents/scout.md", "x", 1)
        with mock.patch.multiple(hive_repo, is_connected=lambda: True, refresh=lambda: "",
                                 entries=lambda: [entry, hive_repo.Entry("notes.md", "y", 1)],
                                 read=lambda e: "---\nname: scout\n---\nYou scout.\n"):
            self.assertEqual(list(self.load("/nowhere")), ["scout"])


class DroneTest(unittest.TestCase):
    def test_tools_that_take_their_parameters_by_name_receive_them(self):
        ctx = {"player": None, "speak": None}
        self.assertIn("not found", _call_handler(
            drone_swarm.drone_swarm, {"action": "status", "drone_id": "DRONE-99", "player": "x"}, ctx))

    def test_reports_cannot_be_read_from_outside_the_folder(self):
        for name in ("../../README.md", "..\\..\\README.md", str(Path(__file__).resolve())):
            self.assertIn("not found", drone_swarm.list_drone_reports(name))


if __name__ == "__main__":
    unittest.main()
