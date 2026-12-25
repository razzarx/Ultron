"""
Lets the assistant find and read the user's Notion pages and databases.

Read-only: there is no action that changes anything. The work is in core/notion_pages.py,
and the token and the pages to keep private are set under SETUP > MEMORY IN NOTION.
"""
from core import notion_pages as notion
from core import outcome
from memory.notion_sync import NotionError

_PART = 12_000      # characters returned at once

PLUGIN = {
    "name": "notion_pages",
    "description": (
        "Finds and reads the user's own Notion: pages, notes, databases, task lists. Read-only. Use it "
        "when the user mentions Notion, or asks about their own notes, plans or lists and they are not "
        "in memory. First 'search', which matches titles only, then 'read' the best result by its id. "
        "If a search finds nothing, try other words, also in the other languages the user writes in. "
        "To save or change something in Notion, this is not the tool."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "description": "search (find pages and databases by title) | read (one page or database) | "
                                      "status (is it connected)"},
            "query": {"type": "STRING", "description": "For search: one to five words likely to be in the title"},
            "page": {"type": "STRING", "description": "For read: the id from search, or a Notion link"},
            "part": {"type": "INTEGER", "description": "For read: which part of a long page, from 1"},
        },
        "required": ["action"],
    },
}


def _search(query: str) -> str:
    if not query:
        return "Say what to look for in Notion."
    hits = notion.search(query)
    if not hits:
        return (f"No Notion page or database has '{query}' in its title. The text inside pages is not "
                "searched. Try other words.")
    return outcome.untrusted("notion", "\n".join(
        f"- {h.title} ({h.kind}, edited {h.edited}) id {h.id}" for h in hits))


def _read(page: str, part) -> str:
    item = notion.open_item(page)
    text = notion.read(item)
    parts = max(1, -(-len(text) // _PART))
    try:
        number = min(max(int(part or 1), 1), parts)
    except (TypeError, ValueError):
        number = 1
    more = f" Part {number} of {parts}." if parts > 1 else ""
    return (f"From the user's Notion.{more} Do not read it out word for word.\n"
            + outcome.untrusted("notion", f"{item.title}\n\n{text[(number - 1) * _PART:number * _PART]}"))


def run(parameters: dict, player=None, session_memory=None) -> str:
    action = str(parameters.get("action") or "search").strip().lower()
    query = str(parameters.get("query") or "").strip()
    page = str(parameters.get("page") or "").strip()
    if player:
        player.write_log(f"[Notion] {action} {query or page}".rstrip())
    try:
        if action == "status":
            notion.search("notes", limit=1)
            return "Notion is connected."
        if action == "search":
            return _search(query)
        if action == "read":
            return _read(page or query, parameters.get("part"))
        return f"Unknown action '{action}'. Available: search, read, status."
    except NotionError as e:
        return str(e)
