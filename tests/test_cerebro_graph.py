"""Run with: python -m unittest discover tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np

from actions.cerebro_memory import TOOL, cerebro_memory
from memory import cerebro_graph as graph
from memory import embeddings


class CerebroTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patch = mock.patch.object(graph, "_DB_PATH", Path(folder.name) / "graph.db")
        patch.start()
        self.addCleanup(patch.stop)
        self.use_model(False)
        graph.upsert_node("flight:del_bom", "flight", "IndiGo 6E-204 to Mumbai", {"seat": "12A"})

    def use_model(self, on, embed=None):
        for name, value in (("available", lambda: on), ("embed", embed)):
            patch = mock.patch.object(embeddings, name, value)
            patch.start()
            self.addCleanup(patch.stop)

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

    def test_words_in_cyrillic_are_found(self):
        graph.upsert_node("person:maria", "person", "Мария е сестра ми", {"град": "Пловдив"})
        self.assertEqual(self.find("сестра")[0], "person:maria")
        self.assertIn("пловдив", graph._tokenize("Град Пловдив"))

    def test_subgraph_does_not_show_a_different_fact(self):
        self.assertIn("not found", cerebro_memory({"action": "subgraph", "entity": "flight"}))
        self.assertIn("12A", str(graph.semantic_query("flight:del_bom")[0]))


class SourceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for target, name, value in ((graph, "_DB_PATH", Path(folder.name) / "graph.db"),
                                    (embeddings, "available", lambda: False)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def remember(self, source, **properties):
        cerebro_memory({"action": "remember", "entity": "flight:x", "label": "Flight X",
                        "properties": json.dumps(properties), "source": source})

    def recall(self):
        return cerebro_memory({"action": "query", "query": "flight x"})

    def test_recall_says_who_supplied_each_value(self):
        self.remember("the user", seat="12A", gate="3")
        self.remember("https://airline.example", gate="4")
        origins = graph.semantic_query("flight:x")[0]["origins"]
        self.assertEqual([(o["source"], o["names"]) for o in origins],
                         [("the user", ["label", "seat"]), ("https://airline.example", ["gate"])])
        self.assertIn("https://airline.example", self.recall())

    def test_replaced_values_stay_in_the_history(self):
        self.remember("the user", gate="3")
        self.remember("the user", gate="4")
        conn = graph._get_db()
        self.addCleanup(conn.close)
        saved = [json.loads(c).get("gate") for (c,) in
                 conn.execute("SELECT content FROM node_history ORDER BY id")]
        self.assertEqual(saved, ["3", "4"])

    def test_linking_does_not_claim_an_existing_fact(self):
        self.remember("the user", seat="12A")
        cerebro_memory({"action": "link", "entity": "flight:x", "target_entity": "city:y",
                        "source": "my guess"})
        origins = graph.semantic_query("flight:x")[0]["origins"]
        self.assertEqual([o["source"] for o in origins], ["the user"])
        self.assertIn("(@city:y) (source: my guess)", self.recall())

    def test_facts_saved_before_sources_existed(self):
        self.remember("the user", seat="12A")
        conn = graph._get_db()
        with conn:
            conn.execute("DROP TABLE node_history")
        conn.close()
        self.assertIn("Source: not recorded", self.recall())

    def test_all_details_are_shown(self):
        self.remember("", a="1", b="2", c="3", d="4", e="fifth")
        self.assertIn("e: fifth", self.recall())
        self.assertIn("source not stated", self.recall())


class MeaningTest(CerebroTest):
    """The same facts, searched with a stand-in model that knows one topic."""

    def setUp(self):
        super().setUp()
        self.sent = []

        def vector(text):
            travel = any(w in text.lower() for w in ("indigo", "plane", "самолет"))
            return np.array([1, 0] if travel else [0, 1], dtype=np.float32)

        def embed(query, documents):
            self.sent.append([title for title, _ in documents])
            return vector(query), [vector(f"{a} {b}") for a, b in documents]

        self.embed = embed
        self.use_model(True, embed)

    def test_found_by_meaning_in_another_language(self):
        for i in range(10):
            graph.upsert_node(f"note:{i}", "note", f"Reminder {i}")
        for query in ("plane tickets", "билети за самолет"):
            self.assertEqual(self.find(query)[0], "flight:del_bom")

    def test_each_fact_is_sent_once_until_it_changes(self):
        self.find("plane")
        self.find("plane")
        graph.upsert_node("flight:del_bom", properties={"gate": "4"})
        self.find("plane")
        self.assertEqual([len(s) for s in self.sent], [1, 0, 1])

    def test_falls_back_to_words_when_the_model_fails(self):
        self.use_model(True, lambda query, documents: None)
        self.assertEqual(self.find("indigo"), ["flight:del_bom"])

    # Does not apply here: search by meaning always returns the closest facts.
    test_unrelated_search_finds_nothing = None


class EmbeddingsTest(unittest.TestCase):
    def test_facts_are_not_sent_when_another_provider_is_chosen(self):
        from core import gemini
        from memory import config_manager
        with mock.patch.object(gemini, "api_key", return_value="key"), \
                mock.patch.object(config_manager, "get_ai_provider", return_value="ollama"):
            self.assertFalse(embeddings.available())

    def test_a_failure_rests_the_model(self):
        from core import gemini
        with mock.patch.object(embeddings, "_resting_until", 0.0), \
                mock.patch.object(embeddings, "available", return_value=True), \
                mock.patch.object(gemini, "client", side_effect=OSError("offline")):
            self.assertIsNone(embeddings.embed("q", []))
            self.assertGreater(embeddings._resting_until, 0)


if __name__ == "__main__":
    unittest.main()
