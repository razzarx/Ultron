"""
core/notion_pages.py — read-only access to the user's whole Notion.

Uses the token from the MEMORY IN NOTION panel and sees whatever that token can see:
everything the user can open with a personal access token, or only the pages given to it
with a connection. Nothing here changes Notion. The one table Ultron does write to is
handled by memory/notion_sync.py.

Notion's search looks at titles, not at the text inside pages, so search() finds a page
or database by its name. Text is fetched only for the pages that are then opened.

What is read goes on to the AI provider. So pages the user keeps private are refused,
with everything inside them, and lines that look like a password or key are left out.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import threading
import time

from core.hive_repo import SECRET_TEXT
from memory.config_manager import get_notion_config
from memory.notion_sync import NotionError, client_for, page_id_from_link

_MAX_WORDS = 6
_MAX_ROWS = 50
_MAX_DEPTH = 30
_PLACES_S = 600         # how long to trust where a page sits, as pages can be moved

_REMOVED = "[a line that looks like a password or key was left out]"
_PRIVATE = "That page is one you keep private from Ultron, or is inside one."


@dataclass(frozen=True)
class Item:
    id: str
    title: str
    kind: str           # "page" or "database"
    url: str
    edited: str         # date
    raw: dict


_lock = threading.Lock()
_places: dict[str, tuple[float, dict]] = {}     # "blocks/<id>" -> (when, its parent)


def is_connected() -> bool:
    from memory.config_manager import get_plugin_enabled
    return bool(get_notion_config()["token"]) and get_plugin_enabled("notion_pages")


def _client():
    token = get_notion_config()["token"]
    if not token:
        raise NotionError("Notion is not connected yet. Open SETUP > MEMORY IN NOTION.")
    return client_for(token)


# ── What may be read ─────────────────────────────────────────────────────────

def _plain(notion_id: str) -> str:
    return str(notion_id or "").replace("-", "").lower()


def _hidden() -> set[str]:
    return {_plain(i) for i in get_notion_config()["hidden"].split(",") if i.strip()}


def _parent_of(client, path: str) -> dict:
    with _lock:
        when, parent = _places.get(path, (0.0, None))
    if parent is None or time.monotonic() - when > _PLACES_S:
        parent = client.call("GET", path).get("parent") or {}
        with _lock:
            _places[path] = (time.monotonic(), parent)
    return parent


def _may_read(client, raw: dict) -> bool:
    """False for a private page and everything below it. Also False when the pages above
    cannot be followed to the top, because one of them could be private."""
    hidden = _hidden()
    if not hidden:
        return True
    if _plain(raw["id"]) in hidden:
        return False
    parent = raw.get("parent") or {}
    for _ in range(_MAX_DEPTH):
        if any(_plain(v) in hidden for k, v in parent.items() if k.endswith("_id")):
            return False
        kind = parent.get("type")
        if kind == "workspace":
            return True
        if kind == "data_source_id" and parent.get("database_id"):
            kind = "database_id"
        folder = {"page_id": "pages", "database_id": "databases", "block_id": "blocks",
                  "data_source_id": "data_sources"}.get(kind)
        if folder is None:
            return False
        try:
            parent = _parent_of(client, f"{folder}/{parent[kind]}")
        except NotionError:
            return False
    return False


def _clean(text: str) -> str:
    # The key itself is on the lines after this one, so no part of the text is safe.
    if re.search(r"-----BEGIN [A-Z ]*PRIVATE KEY", text):
        raise NotionError("That page contains a private key, so I may not read it.")
    # Links to attached files carry a signature that opens the file for anyone.
    text = re.sub(r"(https?://[^\s()<>\"?]+)\?[^\s()<>\"]*(?:X-Amz-|[Ss]ignature=)[^\s()<>\"]*", r"\1", text)
    return "\n".join(_REMOVED if SECRET_TEXT.search(line) else line for line in text.split("\n"))


# ── Reading ──────────────────────────────────────────────────────────────────

def _join(parts: list | None) -> str:
    return "".join(p.get("plain_text", "") for p in parts or [])


def _title(raw: dict) -> str:
    if raw.get("object") == "page":
        for value in (raw.get("properties") or {}).values():
            if value.get("type") == "title":
                return _join(value["title"]).strip() or "Untitled"
        return "Untitled"
    return _join(raw.get("title")).strip() or "Untitled"


def _item(raw: dict) -> Item:
    return Item(_plain(raw["id"]), " ".join(_clean(_title(raw)).split()),
                "page" if raw["object"] == "page" else "database",
                raw.get("url") or "", str(raw.get("last_edited_time") or "")[:10], raw)


def _value(prop: dict) -> str:
    """One column of a database row as text. Links to other rows are only ids, so they
    are left out."""
    kind = prop.get("type")
    value = prop.get(kind)
    if value is None or value == [] or value == "":
        return ""
    if kind in ("title", "rich_text"):
        return " ".join(_join(value).split())
    if kind in ("select", "status"):
        return value.get("name", "")
    if kind == "multi_select":
        return ", ".join(v.get("name", "") for v in value)
    if kind == "date":
        return value.get("start", "") + (f" to {value['end']}" if value.get("end") else "")
    if kind == "people":
        return ", ".join(filter(None, (p.get("name") for p in value)))
    if kind == "files":
        return ", ".join(f.get("name", "") for f in value)
    if kind == "checkbox":
        return "yes" if value else "no"
    if kind == "formula":
        return _value(value)
    if kind == "unique_id":
        return "-".join(str(v) for v in (value.get("prefix"), value.get("number")) if v is not None)
    if kind in ("number", "url", "email", "phone_number", "string", "boolean", "created_time",
                "last_edited_time"):
        return str(value)
    return ""


def _columns(raw: dict) -> list[str]:
    shown = ((name, _value(prop)) for name, prop in (raw.get("properties") or {}).items()
             if prop.get("type") != "title")
    return [f"{name}: {value}" for name, value in shown if value]


def search(query: str, limit: int = 8) -> list[Item]:
    """Pages and databases whose title has the words of the query, best first."""
    client = _client()
    query = " ".join(query.split())
    words = [w for w in dict.fromkeys(re.findall(r"\w+", query.lower())) if len(w) > 2 or w.isdigit()]
    memory = _plain(get_notion_config()["database_id"])
    found: dict[str, dict] = {}
    for text in dict.fromkeys([query, *words[:_MAX_WORDS]]):
        reply = client.call("POST", "search", {"query": text, "page_size": 25})
        for raw in reply["results"]:
            if raw.get("object") in ("page", "data_source") and not raw.get("in_trash"):
                found.setdefault(raw["id"], raw)

    def points(raw: dict) -> tuple[int, str]:
        title = _title(raw).lower()
        return sum(w in title for w in words), str(raw.get("last_edited_time") or "")
    hits = []
    for raw in sorted(found.values(), key=points, reverse=True):
        # The facts Ultron already remembers are in its own memory.
        if memory and _plain((raw.get("parent") or {}).get("database_id")) == memory:
            continue
        if words and not points(raw)[0]:
            continue
        if _may_read(client, raw):
            hits.append(_item(raw))
        if len(hits) == limit:
            break
    return hits


def open_item(link: str) -> Item:
    """The page or database with this link or id."""
    wanted = page_id_from_link(link)
    if not wanted:
        raise NotionError("Give the page's id or link, as search returned it.")
    client = _client()
    raw = None
    for path in (f"pages/{wanted}", f"data_sources/{wanted}", f"databases/{wanted}"):
        try:
            raw = client.call("GET", path)
            break
        except NotionError as e:
            # The kind of thing an id names is not visible in it, so try each.
            if e.code not in (400, 404):
                raise
    if raw is not None and raw["object"] == "database":
        if not _may_read(client, raw):
            raise NotionError(_PRIVATE)
        sources = raw.get("data_sources") or []
        raw = client.call("GET", f"data_sources/{sources[0]['id']}") if sources else None
    if raw is None:
        raise NotionError("There is no such page in the Notion I can see.")
    if not _may_read(client, raw):
        raise NotionError(_PRIVATE)
    return _item(raw)


def read(item: Item) -> str:
    """The text of a page, or the first rows of a database."""
    client = _client()
    if not _may_read(client, item.raw):
        raise NotionError(_PRIVATE)
    hidden = _hidden()
    if item.kind == "database":
        reply = client.call("POST", f"data_sources/{item.id}/query", {"page_size": _MAX_ROWS})
        lines = []
        for row in reply["results"]:
            if row.get("object") == "page" and _plain(row["id"]) not in hidden:
                lines.append(" | ".join([f"- {_title(row)} (id {_plain(row['id'])})", *_columns(row)]))
        if reply.get("has_more"):
            lines.append(f"(only the first {_MAX_ROWS} rows are shown)")
        return _clean("\n".join(lines) or "The database has no rows.")

    reply = client.call("GET", f"pages/{item.id}/markdown")
    text = reply.get("markdown") or ""
    # A page shows the names of the pages inside it, private ones too.
    text = re.sub(r"<(page|database)\b[^>]*?url=\"([^\"]*)\"[^>]*>.*?</\1>",
                  lambda m: "" if page_id_from_link(m[2]) in hidden else m[0], text, flags=re.DOTALL)
    if reply.get("truncated"):
        text += "\n(the page is longer: Notion did not return all of it)"
    return _clean("\n".join([*_columns(item.raw), "", text]).strip() or "The page is empty.")


def matching_lines(text: str, query: str, limit: int = 6) -> list[str]:
    """The lines of a page that have most words of the query, in page order."""
    words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 2 or w.isdigit()}
    lines = [line.strip()[:300] for line in text.split("\n") if line.strip()]
    scored = [(sum(w in line.lower() for w in words), n) for n, line in enumerate(lines)]
    best = sorted((s for s in scored if s[0]), key=lambda s: (-s[0], s[1]))[:limit]
    # A page found by its title may not repeat the words: its beginning says what it is.
    return [lines[n] for _, n in sorted(best, key=lambda s: s[1])] or lines[:limit]
