"""Run with: python -m unittest discover tests"""
import itertools
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from memory import cerebro_graph as graph
from memory import config_manager, memory_manager, notion_sync

PAGE = "0123456789abcdef0123456789abcdef"
OLD = "2020-01-01T00:00:00.000Z"


class FakeNotion:
    """The few Notion endpoints the sync uses, holding rows in memory."""

    def __init__(self):
        self.database = None
        self.schema = {}
        self.rows = {}
        self.writes = 0
        self._ids = itertools.count(1)

    def call(self, method, path, body=None):
        kind, *rest = path.split("?")[0].split("/")
        if kind == "blocks":
            found = [{"id": "db", "type": "child_database", "in_trash": False,
                      "child_database": {"title": self.database}}] if self.database else []
            return {"results": found, "has_more": False}
        if method == "POST" and kind == "databases":
            self.database = body["title"][0]["text"]["content"]
            self.schema = {n: {"type": p["type"]} for n, p in body["initial_data_source"]["properties"].items()}
            return {"id": "db"}
        if kind == "databases":
            return {"id": "db", "url": "https://notion.example/db", "data_sources": [{"id": "ds"}]}
        if kind == "data_sources" and rest[-1] == "query":
            alive = [r for r in self.rows.values() if not r["in_trash"]]
            start = int((body or {}).get("start_cursor", 0))
            more = start + 2 < len(alive)              # small pages, to exercise paging
            return {"results": json.loads(json.dumps(alive[start:start + 2])), "has_more": more,
                    "next_cursor": str(start + 2) if more else None}
        if kind == "data_sources":
            return {"properties": self.schema}
        if method == "GET":
            return self.rows[rest[0]]
        self.writes += 1
        if method == "POST":
            assert body["parent"]["data_source_id"] == "ds"
            return self.add_raw(body["properties"])
        row = self.rows[rest[0]]
        row["in_trash"] = body.get("in_trash", row["in_trash"])
        row["properties"].update(self._stored(body.get("properties", {})))
        return row

    @staticmethod
    def _stored(properties):
        return {n: {k: [{"plain_text": t["text"]["content"]} for t in v] if isinstance(v, list) else v
                    for k, v in p.items()} for n, p in properties.items()}

    def add_raw(self, properties):
        page = f"page{next(self._ids)}"
        empty = {n: {"id": n, k: None if k == "select" else []} for n, k in notion_sync._COLUMNS.items()}
        self.rows[page] = {"object": "page", "id": page, "in_trash": False, "last_edited_time": OLD,
                           "properties": {**empty, **self._stored(properties)}}
        return self.rows[page]

    # What a person does in Notion
    def add(self, **columns):
        return self.add_raw(notion_sync._to_notion(columns))

    def table(self):
        client = notion_sync._Client("")
        return {r["id"]: notion_sync._from_notion(client, r) for r in self.rows.values() if not r["in_trash"]}

    def find(self, name):
        return next(p for p, row in self.table().items() if row["Name"] == name)

    def edit(self, name, **columns):
        self.rows[self.find(name)]["properties"].update(self._stored(notion_sync._to_notion(columns)))


class NotionSyncTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.notion = FakeNotion()
        self.log = []
        for target, name, value in (
                (graph, "_DB_PATH", self.dir / "graph.db"),
                (memory_manager, "MEMORY_PATH", self.dir / "long_term.json"),
                (notion_sync, "_STATE_PATH", self.dir / "notion_sync.json"),
                (config_manager, "CONFIG_DIR", self.dir),
                (config_manager, "CONFIG_FILE", self.dir / "api_keys.json"),
                (notion_sync, "_notify", self.log.append),
                (notion_sync, "_status", {"ok": None, "text": "", "url": ""}),
                (notion_sync._Client, "call", lambda _self, *a, **k: self.notion.call(*a, **k))):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        memory_manager.remember("favorite_food", "pizza", "preferences")
        memory_manager.remember("sister", "Ana", "relationships")
        graph.upsert_node("flight:x", "flight", "Flight X", {"seat": "12A", "stops": 2}, source="the user")
        notion_sync.connect("secret", f"https://www.notion.so/My-page-{PAGE}?pvs=4")

    def facts(self, category):
        return {k: v["value"] for k, v in memory_manager.load_memory()[category].items()}

    def node(self, entity="flight:x"):
        return next((n for n in graph.all_nodes() if n["entity"] == entity), None)

    def settled(self):
        """One more pass changes nothing on either side."""
        before = self.notion.writes, notion_sync._local_facts()
        text = notion_sync.sync_now()
        self.assertEqual(before, (self.notion.writes, notion_sync._local_facts()), text)

    def test_all_facts_arrive_once(self):
        rows = {r["Name"]: r for r in self.notion.table().values()}
        self.assertEqual(set(rows), {"favorite food", "sister", "Flight X"})
        self.assertEqual(rows["Flight X"]["Details"], "seat: 12A\nstops: 2")
        self.assertEqual(rows["Flight X"]["Source"], "the user")
        self.settled()
        self.assertEqual(len(self.notion.rows), 3)

    def test_edit_here_reaches_notion(self):
        memory_manager.remember("sister", "Maria", "relationships")
        notion_sync.sync_now()
        self.assertEqual(self.notion.table()[self.notion.find("sister")]["Details"], "Maria")
        self.settled()

    def test_edit_in_notion_reaches_here(self):
        self.notion.edit("sister", Details="Мария")
        self.notion.edit("Flight X", Name="Полет X", Details="seat: 14C\nstops: 2\nс прозорец")
        notion_sync.sync_now()
        self.assertEqual(self.facts("relationships"), {"sister": "Мария"})
        self.assertEqual(self.node()["label"], "Полет X")
        self.assertEqual(self.node()["properties"], {"seat": "14C", "stops": 2, "note": "с прозорец"})
        self.assertIn(notion_sync._EDITED, [o["source"] for o in self.node()["origins"]])
        notion_sync.sync_now()          # the Source column follows
        self.settled()

    def test_long_text_is_not_cut(self):
        text = "дълго " * 400
        self.notion.edit("sister", Details=text)
        notion_sync.sync_now()
        self.assertEqual(self.facts("relationships")["sister"], text.strip())

    def test_notion_wins_when_both_changed(self):
        memory_manager.remember("sister", "Maria", "relationships")
        self.notion.edit("sister", Details="Eva")
        notion_sync.sync_now()
        self.assertEqual(self.facts("relationships")["sister"], "Eva")
        self.settled()

    def test_rename_and_move_in_notion(self):
        self.notion.edit("sister", Name="Older sister", Category="notes")
        notion_sync.sync_now()
        self.assertEqual(self.facts("relationships"), {})
        self.assertEqual(self.facts("notes"), {"older_sister": "Ana"})
        self.settled()

    def test_row_added_in_notion(self):
        self.notion.add(Name="Любим цвят", Details="син", Category="preferences")
        self.notion.add(Name="Sister", Details="another", Category="relationships")
        self.notion.add(Name="Not finished")
        notion_sync.sync_now()
        self.assertEqual(self.facts("preferences"), {"favorite_food": "pizza", "любим_цвят": "син"})
        self.assertEqual(self.facts("relationships"), {"sister": "Ana", "sister_2": "another"})
        self.assertEqual(self.facts("notes"), {})
        self.settled()

    def test_row_being_typed_is_left_alone(self):
        row = self.notion.add(Name="Lik", Details="x")
        row["last_edited_time"] = notion_sync.datetime.now(notion_sync.timezone.utc).isoformat()
        notion_sync.sync_now()
        self.assertEqual(self.facts("notes"), {})

    def test_copied_row_is_a_new_fact(self):
        original = self.notion.rows[self.notion.find("sister")]
        copy = json.loads(json.dumps(original)) | {"id": "copy"}
        self.notion.rows = {"copy": copy, **self.notion.rows}
        notion_sync.sync_now()
        self.assertEqual(self.facts("relationships"), {"sister": "Ana", "sister_2": "Ana"})
        self.settled()

    def test_delete_in_notion_forgets_here(self):
        for name in ("sister", "Flight X"):
            self.notion.rows[self.notion.find(name)]["in_trash"] = True
            notion_sync.sync_now()
        self.assertEqual(self.facts("relationships"), {})
        self.assertIsNone(self.node())
        self.settled()

    def test_forget_here_trashes_the_row(self):
        page = self.notion.find("sister")
        memory_manager.forget("sister", "relationships")
        notion_sync.sync_now()
        self.assertTrue(self.notion.rows[page]["in_trash"])
        self.settled()

    def test_row_missing_from_the_list_but_not_trashed_deletes_nothing(self):
        real = self.notion.call

        def without_rows(method, path, body=None):
            if path.endswith("/query"):
                return {"results": [], "has_more": False}
            return real(method, path, body)
        self.notion.call = without_rows
        self.settled()

    def test_everything_trashed_at_once_deletes_nothing(self):
        for row in self.notion.rows.values():
            row["in_trash"] = True
        with self.assertRaises(notion_sync.NotionError):
            notion_sync.sync_now()
        self.assertEqual(len(notion_sync._local_facts()), 3)
        with self.assertRaises(notion_sync.NotionError):
            notion_sync.sync_now()
        self.assertEqual(len(self.log), 1)          # said once

    def test_lost_memory_file_comes_back(self):
        before = notion_sync._local_facts().keys()
        (self.dir / "long_term.json").write_text("{broken", encoding="utf-8")
        (self.dir / "graph.db").unlink()
        for extra in ("-wal", "-shm"):
            (self.dir / f"graph.db{extra}").unlink(missing_ok=True)
        notion_sync.sync_now()
        self.assertEqual(notion_sync._local_facts().keys(), before)
        self.assertEqual(self.node()["properties"], {"seat": "12A", "stops": "2"})

    def test_lost_sync_state_makes_no_copies(self):
        (self.dir / "notion_sync.json").unlink()
        self.settled()
        self.assertEqual(len(self.notion.rows), 3)

    def test_renamed_column_stops_the_sync(self):
        self.notion.schema["Info"] = self.notion.schema.pop("Details")
        with self.assertRaisesRegex(notion_sync.NotionError, "Details"):
            notion_sync.sync_now()
        self.assertEqual(self.facts("relationships"), {"sister": "Ana"})

    def test_reconnect_uses_the_same_table(self):
        notion_sync.disconnect()
        self.assertFalse(notion_sync.connected())
        self.assertNotIn("secret", (self.dir / "api_keys.json").read_text())
        notion_sync.connect("secret", PAGE)
        self.assertEqual(len(self.notion.rows), 3)

    def test_clipboard_and_sessions_are_not_sent(self):
        memory_manager.save_session_summary("talked about secrets")
        notion_sync.sync_now()
        self.assertEqual(len(self.notion.rows), 3)

    def test_page_links(self):
        dashed = "01234567-89ab-cdef-0123-456789abcdef"
        for link in (PAGE, dashed, f"https://app.notion.com/p/Title-{PAGE}",
                     f"https://www.notion.so/{'f' * 32}?v={'e' * 32}&p={PAGE}"):
            self.assertEqual(notion_sync.page_id_from_link(link), PAGE)
        self.assertEqual(notion_sync.page_id_from_link("https://www.notion.so/"), "")


if __name__ == "__main__":
    unittest.main()
