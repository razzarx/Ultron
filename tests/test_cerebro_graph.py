"""Run with: python -m unittest discover tests"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.cerebro_memory import TOOL, cerebro_memory
from memory import cerebro_graph as graph


class CerebroTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(graph, "_DB_PATH", Path(folder.name) / "graph.db")
        patch.start()
        self.addCleanup(patch.stop)
        graph.upsert_node("flight:del_bom", "flight", "IndiGo 6E-204 to Mumbai", {"seat": "12A"})

    def find(self, query):
        return [r["entity"] for r in graph.semantic_query(query)]

    def test_old_facts_are_still_found_after_many_new_ones(self):
        for i in range(200):
            graph.upsert_node(f"note:{i}", "note", f"Unrelated reminder number {i}", {"n": i})
        self.assertEqual(self.find("indigo mumbai")[0], "flight:del_bom")

    def test_linking_keeps_the_details_of_both_ends(self):
        graph.upsert_node("user:ivan", "user", "Ivan", {"likes": "dark mode"})
        graph.link_entities("flight:del_bom", "user:ivan", "booked_by")
        flight = graph.semantic_query("indigo mumbai")[0]
        self.assertEqual((flight["type"], flight["label"], flight["properties"]),
                         ("flight", "IndiGo 6E-204 to Mumbai", {"seat": "12A"}))
        self.assertEqual(flight["connections"][0]["label"], "Ivan")

    def test_saving_again_adds_to_a_fact(self):
        cerebro_memory({"action": "remember", "entity": "flight:del_bom",
                        "properties": {"gate": "4"}})
        cerebro_memory({"action": "remember", "entity": "flight:del_bom",
                        "properties": {"seat": "1C"}})
        flight = graph.semantic_query("indigo")[0]
        self.assertEqual(flight["label"], "IndiGo 6E-204 to Mumbai")
        self.assertEqual(flight["properties"], {"seat": "1C", "gate": "4"})

    def test_the_assistant_can_send_details(self):
        self.assertIn("properties", TOOL["parameters"]["properties"])
        cerebro_memory({"action": "remember", "entity": "flight:del_bom",
                        "properties": '{"gate": "7"}'})
        self.assertEqual(graph.semantic_query("indigo")[0]["properties"],
                         {"seat": "12A", "gate": "7"})

    def test_unrelated_search_finds_nothing(self):
        self.assertEqual(self.find("zzz qqq"), [])


if __name__ == "__main__":
    unittest.main()
