"""
memory/notion_sync.py — saved facts, visible and editable in Notion.

The memory on this computer stays the main copy. Each fact in long_term.json and each
node of the Cerebro graph is one row in a Notion database, and changes travel both ways.
workspace_recall.db (notes, commands, copied text) is never sent: it can hold passwords.

HOW A CHANGE FINDS ITS DIRECTION
    memory/notion_sync.json remembers how each fact looked on both sides after the last
    sync. A side that differs from that is the side that changed. When both did, Notion
    wins, because a person typed that one.

WHAT MUST NEVER HAPPEN
    A fault that looks like "everything was deleted" being copied to the other side. So a
    row counts as deleted only when Notion says it is in the trash, and when most facts
    disappear at once nothing is deleted: see _suspicious().
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import threading
import time
from typing import Callable, Optional

import requests

from memory import cerebro_graph, memory_manager
from memory.config_manager import get_notion_config, save_notion_config, save_notion_hidden

_API = "https://api.notion.com/v1"
_VERSION = "2026-03-11"
_STATE_PATH = Path(__file__).resolve().parent / "notion_sync.json"
_TIMEOUT = 30
_INTERVAL_SECONDS = 120
_DATABASE_TITLE = "Ultron memory"

_NAME, _DETAILS, _CATEGORY = "Name", "Details", "Category"
_CONNECTIONS, _SOURCE, _ID = "Connections", "Source", "Ultron ID"
_COLUMNS = {_NAME: "title", _DETAILS: "rich_text", _CATEGORY: "select",
            _CONNECTIONS: "rich_text", _SOURCE: "rich_text", _ID: "rich_text"}

# Notion takes 2000 characters per piece of text. It counts some symbols as two.
_PIECE = 1000
# A longer fact stays on this computer only, because it could come back cut short.
_MAX_DETAILS = 20_000
# A row added by hand is left alone until nobody has touched it for this long, so that a
# half-typed name does not become a fact. Notion rounds edit times to the minute.
_SETTLE = timedelta(minutes=2)

_PERSONAL = ("identity", "preferences", "projects", "relationships", "wishes", "notes")
_NOT_FACTS = ("monitors", "sessions")
_EDITED = "the user, edited in Notion"


class NotionError(Exception):
    """A problem the person can read about in the Notion panel. `code` is Notion's answer,
    or 0 when it did not come from Notion."""

    def __init__(self, text: str, code: int = 0):
        super().__init__(text)
        self.code = code


# ── Notion's side ────────────────────────────────────────────────────────────

class _Client:
    def __init__(self, token: str):
        self._headers = {"Authorization": f"Bearer {token}", "Notion-Version": _VERSION}

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        for attempt in range(4):
            try:
                r = requests.request(method, f"{_API}/{path}", headers=self._headers,
                                     json=body, timeout=_TIMEOUT)
            except requests.RequestException as e:
                raise NotionError("Notion cannot be reached. Check the internet connection.") from e
            if r.status_code not in (429, 529) or attempt == 3:
                break
            wait = r.headers.get("Retry-After", "")
            time.sleep(min(int(wait) if wait.isdigit() else 2 ** attempt, 60))
        if r.ok:
            return r.json()
        try:
            detail = str(r.json().get("message", ""))
        except ValueError:
            detail = ""
        raise NotionError({
            401: "Notion did not accept the token. It may have expired or been replaced.",
            403: "The connection may not do this. Allow it to read, update and insert content.",
            404: "Notion cannot find the page. Add the connection to it: ••• > Connections.",
            429: "Notion is limiting requests. Ultron will try again.",
        }.get(r.status_code, f"Notion answered with error {r.status_code}. {detail}".strip()), r.status_code)

    def pages(self, method: str, path: str, body: dict | None = None) -> list[dict]:
        """Every result of a paged list, or an error: never only a part of it."""
        results, cursor = [], None
        while True:
            if method == "GET":
                reply = self.call("GET", f"{path}?page_size=100" + (f"&start_cursor={cursor}" if cursor else ""))
            else:
                reply = self.call(method, path, {"page_size": 100, **(body or {}),
                                                 **({"start_cursor": cursor} if cursor else {})})
            results += reply["results"]
            if (reply.get("request_status") or {}).get("type") == "incomplete":
                raise NotionError("The Notion table has too many rows to read in full.")
            if not reply.get("has_more"):
                return results
            cursor = reply["next_cursor"]


def client_for(token: str) -> _Client:
    return _Client(token)


def page_id_from_link(link: str) -> str:
    """The page id in a Notion link (or a bare id), or ''."""
    link = (link or "").strip()
    peek = re.search(r"[?&]p=([0-9a-fA-F]{32})", link)      # a page opened over a table
    if peek:
        return peek.group(1).lower()
    path = re.split(r"[?#]", link)[0].replace("-", "")
    found = re.search(r"([0-9a-fA-F]{32})/?$", path)
    return found.group(1).lower() if found else ""


def _text(value: str) -> list[dict]:
    return [{"type": "text", "text": {"content": value[i:i + _PIECE]}}
            for i in range(0, len(value), _PIECE)]


def _to_notion(columns: dict[str, str]) -> dict:
    out = {}
    for name, value in columns.items():
        kind = _COLUMNS[name]
        if kind == "select":
            out[name] = {"select": {"name": value} if value else None}
        else:
            out[name] = {kind: _text(value)}
    return out


def _from_notion(client: _Client, page: dict) -> dict[str, str]:
    out = {}
    for name, kind in _COLUMNS.items():
        value = page["properties"][name][kind]
        if kind != "select" and len(value) >= 25:      # a list of rows shows no more than 25 pieces
            parts = client.pages("GET", f"pages/{page['id']}/properties/{page['properties'][name]['id']}")
            value = [part[kind] for part in parts]
        out[name] = ((value or {}).get("name", "") if kind == "select"
                     else _clean("".join(part["plain_text"] for part in value)))
    return out


def _clean(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


# ── This computer's side ─────────────────────────────────────────────────────
#
# A fact is known by an id: "fact/<category>/<key>" for long_term.json, or
# "graph/<entity>" for the graph. Its columns are what the person sees in Notion.

def _show_properties(properties: dict) -> dict[str, tuple[str, object]]:
    """Each property as one line of text, with the key and value it stands for."""
    lines = {}
    for key, value in properties.items():
        plain = isinstance(value, str) and value and value == _clean(value) and "\n" not in value
        shown = value if plain else json.dumps(value, ensure_ascii=False)
        lines[f"{key}: {shown}"] = (key, value)
    return lines


def _read_properties(text: str, before: dict) -> dict:
    """Properties from edited lines. A line that was not touched keeps its exact value,
    so a number does not turn into text because its neighbour was edited."""
    known = {_clean(line): pair for line, pair in _show_properties(before).items()}
    properties, loose = {}, []
    for line in filter(None, (part.strip() for part in text.split("\n"))):
        if line in known:
            key, value = known[line]
        else:
            key, colon, value = line.partition(": ")
            if not colon:
                loose.append(line)
                continue
            old = before.get(key)
            if old is not None and not isinstance(old, str) or value.startswith('"'):
                try:
                    value = json.loads(value)
                except ValueError:
                    pass
        properties[key] = value
    if loose:
        properties["note"] = "\n".join(filter(None, [str(properties.get("note", "")), *loose]))
    return properties


def _local_facts() -> dict[str, dict]:
    """id -> {"columns", "raw"}; raw is what the store holds, to notice later changes."""
    facts = {}
    for category, items in memory_manager.load_memory().items():
        if category in _NOT_FACTS or not category or "/" in category or not isinstance(items, dict):
            continue
        for key, entry in items.items():
            value = memory_manager._entry_value(entry)
            if value:
                facts[f"fact/{category}/{key}"] = {"raw": value, "columns": {
                    _NAME: key.replace("_", " ").strip() or key, _DETAILS: _clean(value),
                    _CATEGORY: category, _CONNECTIONS: "", _SOURCE: ""}}
    for node in cerebro_graph.all_nodes():
        sources = dict.fromkeys(o["source"] for o in node["origins"] if o["source"])
        facts[f"graph/{node['entity']}"] = {"raw": node, "columns": {
            _NAME: _clean(node["label"] or "") or node["entity"],
            _DETAILS: _clean("\n".join(_show_properties(node["properties"]))),
            # Notion does not allow a comma in the name of an option.
            _CATEGORY: (node["type"] or "concept").replace(",", " ")[:100],
            _CONNECTIONS: _clean("\n".join(dict.fromkeys(
                f"{relation}: {label}" for relation, label in node["connections"])))[:_MAX_DETAILS],
            _SOURCE: _clean("; ".join(sources))[:_MAX_DETAILS]}}
    return facts


def _save_locally(fact_id: str, local: dict | None, row: dict[str, str]) -> Optional[str]:
    """Take over what Notion shows. Returns the fact's id, which changes when a personal
    fact is renamed or moved, or None when the fact changed here in the meantime."""
    store, _, rest = fact_id.partition("/")
    if store == "graph":
        node = local["raw"] if local else None
        before = local["columns"] if local else {}
        new = {
            "type": node["type"] if node and row[_CATEGORY] == before[_CATEGORY]
                    else row[_CATEGORY].strip().lower() or "concept",
            "label": row[_NAME],
            "properties": node["properties"] if node and row[_DETAILS] == before[_DETAILS]
                          else _read_properties(row[_DETAILS], node["properties"] if node else {}),
        }
        return fact_id if cerebro_graph.replace_node(rest, node, new, source=_EDITED) else None

    old = None
    category, key = "notes", ""
    if rest:
        category, _, key = rest.partition("/")
        old = (category, key) if local else None
    wanted = row[_CATEGORY].strip().lower()
    if wanted != category:
        category = wanted if wanted in _PERSONAL else category
    if not key or (local and row[_NAME] != local["columns"][_NAME]):
        key = re.sub(r"[^\w]+", "_", row[_NAME].lower()).strip("_") or "note"

    taken = memory_manager.load_memory().get(category, {})
    base, n = key, 2
    while (category, key) != old and key in taken:
        key, n = f"{base}_{n}", n + 1
    saved = memory_manager.replace_fact(old, local["raw"] if local else None,
                                        (category, key), row[_DETAILS])
    return f"fact/{category}/{key}" if saved else None


def _delete_locally(fact_id: str, local: dict) -> bool:
    store, _, rest = fact_id.partition("/")
    if store == "graph":
        return cerebro_graph.replace_node(rest, local["raw"], None)
    category, _, key = rest.partition("/")
    return memory_manager.replace_fact((category, key), local["raw"], None)


# ── Sync ─────────────────────────────────────────────────────────────────────

_EDITABLE = (_NAME, _DETAILS, _CATEGORY)
_READ_ONLY = (_CONNECTIONS, _SOURCE)


def _pick(columns: dict[str, str], names: tuple[str, ...]) -> dict[str, str]:
    return {name: columns[name] for name in names}


def _suspicious(gone: int, total: int) -> bool:
    """Whether so many facts vanished together that it looks like a fault."""
    return gone >= 2 and (gone == total or (gone >= 10 and gone > total / 2))


def _load_state(database_id: str) -> dict:
    """What both sides held after the last sync with this database."""
    try:
        state = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        if state["database_id"] == database_id:
            return state
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"database_id": database_id, "facts": {}}


def _save_state(state: dict) -> None:
    part = _STATE_PATH.with_suffix(".tmp")
    part.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")
    part.replace(_STATE_PATH)


def _open_database(client: _Client, database_id: str) -> tuple[str, str]:
    """(data source id, web address), after checking the table is whole. A missing column
    would read as empty text in every row and wipe the facts here."""
    database = client.call("GET", f"databases/{database_id}")
    if database.get("in_trash"):
        raise NotionError(f'The table "{_DATABASE_TITLE}" is in the Notion trash. Restore it, or connect again.')
    source_id = database["data_sources"][0]["id"]
    source = client.call("GET", f"data_sources/{source_id}")
    if source.get("in_trash"):
        raise NotionError(f'The table "{_DATABASE_TITLE}" is in the Notion trash. Restore it, or connect again.')
    for name, kind in _COLUMNS.items():
        if source["properties"].get(name, {}).get("type") != kind:
            raise NotionError(f'The column "{name}" was renamed, removed or changed in Notion. Put it back to continue.')
    return source_id, database.get("url", "")


def _find_or_create_database(client: _Client, page_id: str) -> str:
    for block in client.pages("GET", f"blocks/{page_id}/children"):
        if (block.get("type") == "child_database" and not block.get("in_trash")
                and block["child_database"].get("title") == _DATABASE_TITLE):
            return block["id"]
    columns = {name: {"type": kind, kind: {}} for name, kind in _COLUMNS.items()}
    return client.call("POST", "databases", {
        "parent": {"type": "page_id", "page_id": page_id},
        "title": [{"type": "text", "text": {"content": _DATABASE_TITLE}}],
        "initial_data_source": {"properties": columns},
    })["id"]


def _sync(client: _Client, database_id: str) -> tuple[str, str]:
    """One full pass. Returns (summary, address of the table)."""
    source_id, url = _open_database(client, database_id)
    state = _load_state(database_id)
    known = state["facts"]            # id -> {"page", "local", "notion", "extra"}
    # Notion first: a fact saved here while the rows load is then seen as new,
    # whereas in the other order its row could look like one added by hand.
    pages = client.pages("POST", f"data_sources/{source_id}/query",
                         {"sorts": [{"timestamp": "created_time", "direction": "ascending"}]})
    pages = [p for p in pages if p.get("object") == "page" and not p.get("in_trash")]
    local = _local_facts()
    too_long = [i for i, f in local.items() if len(f["columns"][_DETAILS]) > _MAX_DETAILS]
    count = {"sent": 0, "taken": 0, "removed": 0}

    # A row copied inside Notion carries the id of the original: only one may keep it.
    rows: dict[str, tuple[str, dict]] = {}
    added = []
    page_of = {entry["page"]: fact_id for fact_id, entry in known.items()}
    pages.sort(key=lambda p: p["id"] not in page_of)
    for page in pages:
        row = _from_notion(client, page)
        fact_id = page_of.get(page["id"]) or row[_ID]
        if re.match(r"fact/[^/]+/.|graph/.", fact_id) and fact_id not in rows:
            rows[fact_id] = (page["id"], row)
        else:
            added.append((page, row))

    lost = [i for i in known if i not in local]
    if _suspicious(len(lost), len(known)):
        for i in lost:                # the memory file was lost: bring the facts back
            del known[i]

    trashed = set()
    for i in [i for i in known if i not in rows]:
        # A new row can be missing from the list for a while, so ask for the row itself.
        if client.call("GET", f"pages/{known[i]['page']}").get("in_trash"):
            trashed.add(i)
    if _suspicious(len(trashed), len(known)):
        raise NotionError(f"{len(trashed)} of {len(known)} rows disappeared from Notion at once. "
                          "Nothing was deleted here. Restore them from the Notion trash.")

    def remember(fact_id: str, page: str, columns: dict, seen: dict) -> None:
        known[fact_id] = {"page": page, "local": _pick(columns, _EDITABLE),
                          "notion": _pick(seen, _EDITABLE), "extra": _pick(columns, _READ_ONLY)}

    def create(fact_id: str) -> None:
        columns = local[fact_id]["columns"]
        page = client.call("POST", "pages", {
            "parent": {"type": "data_source_id", "data_source_id": source_id},
            "properties": _to_notion({**columns, _ID: fact_id})})
        remember(fact_id, page["id"], columns, columns)
        count["sent"] += 1

    def take(fact_id: str, page: str, row: dict) -> None:
        if not row[_NAME] or (fact_id.startswith("fact/") and not row[_DETAILS]):
            return                    # being retyped; removing a fact means deleting its row
        new_id = _save_locally(fact_id, local.get(fact_id), row)
        if new_id is None:
            return                    # changed here just now: the next pass sorts it out
        known.pop(fact_id, None)
        now = _local_facts()[new_id]["columns"]
        remember(new_id, page, now, row)
        known[new_id]["extra"] = _pick(row, _READ_ONLY)
        count["taken"] += 1
        if row[_ID] != new_id:
            client.call("PATCH", f"pages/{page}", {"properties": _to_notion({_ID: new_id})})

    try:
        for fact_id in dict.fromkeys([*known, *rows, *local]):
            mine, base = local.get(fact_id), known.get(fact_id)
            page, row = rows.get(fact_id, (None, None))
            if fact_id in too_long:
                continue
            if row is None:
                if base is None:
                    create(fact_id)
                elif fact_id in trashed:
                    if mine is None:
                        del known[fact_id]
                    elif _pick(mine["columns"], _EDITABLE) != base["local"]:
                        create(fact_id)          # learned something new since: keep it
                    elif _delete_locally(fact_id, mine):
                        del known[fact_id]
                        count["removed"] += 1
                continue

            theirs = _pick(row, _EDITABLE)
            if base is not None:
                base["page"] = page
            if mine is None:
                if base is None or theirs != base["notion"]:
                    take(fact_id, page, row)
                else:
                    client.call("PATCH", f"pages/{page}", {"in_trash": True})
                    del known[fact_id]
                    count["removed"] += 1
                continue

            ours = _pick(mine["columns"], _EDITABLE)
            if base is None and theirs == ours:
                remember(fact_id, page, mine["columns"], row)
                known[fact_id]["extra"] = _pick(row, _READ_ONLY)
                base = known[fact_id]
            if base is None or theirs != base["notion"]:
                take(fact_id, page, row)
                continue
            change = {**(ours if ours != base["local"] else {}),
                      **{n: v for n, v in _pick(mine["columns"], _READ_ONLY).items()
                         if v != base["extra"][n]}}
            if change:
                client.call("PATCH", f"pages/{page}", {"properties": _to_notion(change)})
                remember(fact_id, page, mine["columns"], {**row, **change})
                count["sent"] += 1

        for page, row in added:
            edited = datetime.fromisoformat(page["last_edited_time"].replace("Z", "+00:00"))
            if datetime.now(timezone.utc) - edited > _SETTLE:
                take("fact/", page["id"], row)
    finally:
        _save_state(state)            # also after an error, so finished work is not redone

    summary = (f"{len(known)} facts in Notion. This sync: {count['sent']} sent, "
               f"{count['taken']} taken from Notion, {count['removed']} removed.")
    if too_long:
        summary += f" {len(too_long)} too long for Notion, kept only here."
    return summary, url


# ── Running it ───────────────────────────────────────────────────────────────

_running = threading.Lock()           # one pass at a time
_wake = threading.Event()
_thread: Optional[threading.Thread] = None
_notify: Callable[[str], None] = lambda _msg: None
_status = {"ok": None, "text": "", "url": ""}


def connected() -> bool:
    cfg = get_notion_config()
    return bool(cfg["token"] and cfg["database_id"])


def status() -> dict:
    """{"ok": True, False or None before the first sync, "text", "url"}"""
    return dict(_status)


def connect(token: str, page_link: str, private_links: str = "") -> str:
    """Check the token and page, prepare the table and save the settings. Without a page
    Ultron can read Notion (core/notion_pages.py) but keeps no copy of its memory there.
    Blocks on the network; raises NotionError with a message for the person."""
    token, page_id = (token or "").strip(), page_id_from_link(page_link)
    if not token:
        raise NotionError("Enter the Notion token.")
    if page_link.strip() and not page_id:
        raise NotionError("The memory page is not a Notion link. Paste one, or leave it empty.")
    private = []
    for link in filter(None, re.split(r"[,\s]+", private_links or "")):
        if not page_id_from_link(link):
            raise NotionError(f"This is not a link to a Notion page: {link[:60]}")
        private.append(page_id_from_link(link))
    # Before anything that can fail, so a private page is never readable meanwhile.
    save_notion_hidden(", ".join(private))
    client = _Client(token)
    if not page_id:
        client.call("GET", "users/me")
        with _running:
            save_notion_config(token, "", "")
            _status.update(ok=None, text="", url="")
        return "Ultron can read Notion. Its memory is not copied there."
    with _running:
        database_id = _find_or_create_database(client, page_id)
        _open_database(client, database_id)
        save_notion_config(token, page_id, database_id)
    return sync_now()


def disconnect() -> None:
    """Forget the token, but not which pages are private. The rows stay in Notion and the facts stay here."""
    with _running:
        save_notion_config("", "", "")
        _status.update(ok=None, text="", url="")


def sync_now() -> str:
    """Run one pass and return its summary. Raises NotionError."""
    with _running:
        cfg = get_notion_config()
        if not (cfg["token"] and cfg["database_id"]):
            raise NotionError("Notion is not connected.")
        failed_before = _status["ok"] is False
        try:
            text, url = _sync(_Client(cfg["token"]), cfg["database_id"])
        except Exception as e:
            text = str(e) if isinstance(e, NotionError) else f"Sync failed: {type(e).__name__}: {e}"
            if text != _status["text"]:          # say it once, not every two minutes
                _notify(f"SYS: Notion memory: {text}")
            _status.update(ok=False, text=text)
            raise NotionError(text) from e
        _status.update(ok=True, text=text, url=url)
        if failed_before:
            _notify("SYS: Notion memory: syncing again.")
        return text


def _loop() -> None:
    while True:
        if connected():
            try:
                sync_now()
            except NotionError as e:
                print(f"[Notion] {e}")
        _wake.wait(_INTERVAL_SECONDS)
        _wake.clear()


def start(notify: Callable[[str], None]) -> None:
    """Keep the memory in step in the background. Does nothing until connected."""
    global _thread, _notify
    _notify = notify
    if _thread is None:
        _thread = threading.Thread(target=_loop, name="notion-sync", daemon=True)
        _thread.start()
