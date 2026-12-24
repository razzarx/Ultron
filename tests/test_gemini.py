"""Run with: python -m unittest discover tests"""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions import web_search
from core import gemini

QUOTA = ("429 RESOURCE_EXHAUSTED. {'error': {'message': 'Quota exceeded, limit: 0', 'details': "
         "[{'quotaId': 'SearchPerDay-FreeTier'}, {'retryDelay': '31s'}]}}")


def grounded(*pages):
    return types.SimpleNamespace(
        web_search_queries=["q"],
        grounding_chunks=[types.SimpleNamespace(web=types.SimpleNamespace(title=t, uri=u)) for t, u in pages])


class SearchTest(unittest.TestCase):
    def setUp(self):
        self.asked = []
        self.rest = {}                      # model -> reply or error
        self.live = RuntimeError("503 down")
        self.live_grounding = grounded(("Shop", "https://shop.example"))
        client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=self.generate))
        for name, value in (("api_key", lambda refresh=False: "key"), ("client", lambda **k: client),
                            ("_live_call", self.live_call), ("_cooldown", {})):
            patch = mock.patch.object(gemini, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def live_call(self, contents, config, timeout_ms, key, tools=None, grounding=None):
        self.asked.append("live")
        if isinstance(self.live, Exception):
            raise self.live
        if grounding is not None and self.live_grounding:
            grounding.append(self.live_grounding)
        return gemini._Reply(self.live)

    def generate(self, model, contents, config=None):
        self.asked.append(model)
        reply = self.rest.get(model, RuntimeError(QUOTA))
        if isinstance(reply, Exception):
            raise reply
        return reply

    def test_a_free_key_searches_through_the_live_model(self):
        self.live = "It costs 900"
        self.assertEqual(gemini.search("price"), ("It costs 900", [("Shop", "https://shop.example")]))
        self.assertEqual(self.asked, ["live"])
        self.assertIn("https://shop.example", web_search._gemini_search("price"))

    def test_an_answer_without_a_search_is_refused(self):
        self.live, self.live_grounding = "From memory", None
        with self.assertRaisesRegex(RuntimeError, "without searching"):
            gemini.search("price")

    def test_no_search_quota_does_not_block_ordinary_text(self):
        with self.assertRaises(RuntimeError):
            gemini.search("price")
        self.rest["gemini-3.8-flash"] = types.SimpleNamespace(text="hello")
        self.assertEqual(gemini.text("hi", tier="gemini-3.8-flash"), "hello")

    def test_exhausted_models_are_not_asked_again_at_once(self):
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                gemini.search("price")
        self.assertEqual(len(self.asked), len(gemini._LADDERS[gemini.SEARCH]))

    def test_duckduckgo_answers_when_google_cannot(self):
        with mock.patch.object(web_search, "_ddg_search", return_value=[{"title": "Found", "url": "u"}]):
            self.assertIn("Found", web_search._search("price"))

    def test_the_log_names_the_quota(self):
        self.assertEqual(gemini._quota_detail(QUOTA), " (quota SearchPerDay-FreeTier, limit 0, retry in 31s)")
        self.assertEqual(gemini._quota_detail("429"), "")


if __name__ == "__main__":
    unittest.main()
