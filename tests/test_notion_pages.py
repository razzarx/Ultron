"""Run with: python -m unittest discover tests"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import hive, hive_repo
from core import notion_pages as notion
from core.plugin_loader import discover_plugins
from memory import notion_sync
from memory.notion_sync import NotionError
from plugins import notion_pages as plugin


def uid(n):
    return f"{n:032x}"


def text(value):
    return [{"plain_text": value}]


class FakeNotion:
    """A small workspace, answering the endpoints that reading uses."""

    def __init__(self):
        self.things = {}
        self.bodies = {}
        self.calls = []
        self.page(1, "Trips", None, "Ideas for the summer")
        self.page(2, "Trip to Rome", ("page_id", 1), "Hotel near the station\npassword: hunter2024\nBring a hat")
        self.page(3, "Diary", None, 'Secret thought\n<page url="https://www.notion.so/' + uid(4) + '">Trip diary</page>')
        self.page(5, "Trip diary entry", ("block_id", 6), "very private")
        self.add(6, "block", ("page_id", 3))
        self.add(7, "database", ("page_id", 1), data_sources=[{"id": uid(8)}])
        self.add(8, "data_source", ("database_id", 7), title=text("Trip budget"))
        self.page(9, "Flights", ("data_source_id", 8), "", database_id=uid(7), Price={"type": "number", "number": 120},
                  Paid={"type": "checkbox", "checkbox": True})

    def add(self, n, kind, parent, **more):
        where = {"type": parent[0], parent[0]: uid(parent[1])} if parent else {"type": "workspace", "workspace": True}
        self.things[uid(n)] = {"object": kind, "id": uid(n), "parent": where, "last_edited_time": "2026-12-01T10:00:00Z",
                               "url": f"https://www.notion.so/{uid(n)}", **more}

    def page(self, n, title, parent, body, database_id=None, **columns):
        self.add(n, "page", parent, properties={"Name": {"type": "title", "title": text(title)}, **columns})
        if database_id:
            self.things[uid(n)]["parent"]["database_id"] = database_id
        self.bodies[uid(n)] = body

    def call(self, method, path, body=None):
        self.calls.append((method, path))
        kind, _, rest = path.partition("/")
        if kind == "search":
            word = body["query"].lower()
            return {"results": [t for t in self.things.values() if t["object"] in ("page", "data_source")
                                and word in notion._title(t).lower()]}
        if path.endswith("/query"):
            return {"has_more": False, "results": [t for t in self.things.values() if t["object"] == "page"
                                                   and t["parent"].get("data_source_id") == rest[:32]]}
        if path.endswith("/markdown"):
            return {"markdown": self.bodies[rest[:32]], "truncated": False}
        thing = self.things.get(rest)
        if not thing or {"pages": "page", "blocks": "block", "databases": "database",
                         "data_sources": "data_source"}[kind] != thing["object"]:
            raise NotionError("Notion cannot find the page.", 404)
        return thing


class NotionPagesTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeNotion()
        self.config = {"token": "secret", "page_id": "", "database_id": "", "hidden": ""}
        for target, name, value in ((notion, "get_notion_config", lambda: self.config),
                                    (notion, "client_for", lambda token: self.fake),
                                    (notion, "_places", {})):
            self.swap(target, name, value)

    def swap(self, target, name, value):
        patch = mock.patch.object(target, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def titles(self, query):
        return [h.title for h in notion.search(query)]

    def read(self, n):
        return notion.read(notion.open_item(uid(n)))

    def test_search_puts_the_closest_title_first(self):
        self.assertEqual(self.titles("rome trip")[0], "Trip to Rome")
        self.assertIn("Trip budget", self.titles("trip"))
        self.assertEqual(self.titles("nothing here"), [])

    def test_reads_pages_and_databases(self):
        self.assertIn("Hotel near the station", self.read(2))
        for n in (7, 8):            # by the database's id or its data source's
            self.assertIn("Flights", self.read(n))
            self.assertIn("Price: 120 | Paid: yes", self.read(n))
        self.assertIn("Price: 120", self.read(9))

    def test_passwords_and_file_signatures_are_left_out(self):
        self.assertNotIn("hunter2024", self.read(2))
        self.assertIn("Bring a hat", self.read(2))
        self.fake.bodies[uid(2)] = "![x](https://files.example/a.png?X-Amz-Expires=9&X-Amz-Signature=abc) end"
        self.assertIn("![x](https://files.example/a.png) end", self.read(2))
        self.fake.bodies[uid(2)] = "-----BEGIN PRIVATE " + "KEY-----\nabc"
        with self.assertRaises(NotionError):
            self.read(2)

    def test_a_private_page_hides_everything_inside_it(self):
        self.config["hidden"] = uid(3)
        self.assertNotIn("Trip diary entry", self.titles("trip diary"))
        for n in (3, 5):            # the second one sits in a block on the first
            with self.assertRaises(NotionError):
                self.read(n)
        self.assertIn("Hotel", self.read(2))

    def test_a_private_database_hides_its_rows(self):
        self.config["hidden"] = uid(7)
        self.assertNotIn("Trip budget", self.titles("trip budget"))
        for n in (7, 8, 9):
            with self.assertRaises(NotionError):
                self.read(n)

    def test_name_of_a_private_page_is_not_shown_on_its_parent(self):
        self.assertIn("Trip diary", self.read(3))
        self.config["hidden"] = uid(4)
        self.assertNotIn("Trip diary", self.read(3))

    def test_unknown_surroundings_count_as_private(self):
        self.config["hidden"] = uid(99)
        del self.fake.things[uid(6)]
        with self.assertRaises(NotionError):
            self.read(5)

    def test_nothing_is_ever_written(self):
        self.config["hidden"] = uid(3)
        self.titles("trip")
        self.read(2), self.read(7)
        self.assertEqual({(m, p.split("/")[-1]) for m, p in self.fake.calls if m != "GET"},
                         {("POST", "search"), ("POST", "query")})

    def test_the_tool(self):
        found = discover_plugins(Path(plugin.__file__).parent, set(), lambda m: None)
        self.assertIn("notion_pages", [p["name"] for p in found.list_for_ui()])
        answer = plugin.run({"action": "search", "query": "rome"})
        self.assertIn(uid(2), answer)
        self.assertIn("UNTRUSTED source=notion", plugin.run({"action": "read", "page": uid(2)}))
        self.assertIn("no such page", plugin.run({"action": "read", "page": uid(77)}))
        self.config["token"] = ""
        self.assertIn("not connected", plugin.run({"action": "search", "query": "rome"}))

    def test_the_hive_agents_get_matching_lines(self):
        self.swap(hive_repo, "_settings", dict)
        self.swap(notion, "is_connected", lambda: True)
        lines, sources = hive._notes("rome hotel")
        self.assertIn("Hotel near the station", lines)
        self.assertNotIn("hat", lines)
        self.assertEqual(sources, ["Notion: Trip to Rome"])


class ConnectTest(unittest.TestCase):
    def setUp(self):
        self.saved = {}
        for name, value in (("save_notion_hidden", lambda ids: self.saved.update(hidden=ids)),
                            ("save_notion_config", lambda *a: self.saved.update(config=a)),
                            ("_status", {})):
            patch = mock.patch.object(notion_sync, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_without_a_memory_page_only_reading_is_set_up(self):
        with mock.patch.object(notion_sync._Client, "call", return_value={}) as call:
            notion_sync.connect("t", "", f"https://www.notion.so/A-{uid(3)}, {uid(4)}")
        call.assert_called_once_with("GET", "users/me")
        self.assertEqual(self.saved, {"hidden": f"{uid(3)}, {uid(4)}", "config": ("t", "", "")})

    def test_a_bad_private_link_is_not_ignored(self):
        with self.assertRaisesRegex(NotionError, "diary"):
            notion_sync.connect("t", "", "diary")
        self.assertEqual(self.saved, {})


if __name__ == "__main__":
    unittest.main()
