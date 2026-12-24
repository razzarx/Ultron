"""
memory/cerebro_graph.py — Project Cerebro: Infinite Neural Memory Vector Graph Engine for Ultron AI.

Implements a local, high-performance SQLite Knowledge Graph with:
1. Entity-Relationship nodes and weighted directed edges.
2. Search by meaning (memory/embeddings.py) combined with TF-IDF search over words and
   character 3-grams, which also works alone when no embedding model is available.
3. Multi-hop sub-graph traversal for deep context synthesis.
"""
from __future__ import annotations

import collections
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Optional

import numpy as np

from memory import embeddings

_BASE_DIR = Path(__file__).resolve().parent.parent
_DB_PATH = _BASE_DIR / "memory" / "cerebro_graph.db"


def _get_db() -> sqlite3.Connection:
    """Connect to the Cerebro Knowledge Graph SQLite database in WAL mode."""
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_DB_PATH), timeout=10.0)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    with conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS nodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entity TEXT UNIQUE,
                node_type TEXT,
                label TEXT,
                properties TEXT,
                created_at REAL,
                updated_at REAL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS edges (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER,
                target_id INTEGER,
                relation TEXT,
                weight REAL DEFAULT 1.0,
                properties TEXT,
                created_at REAL,
                FOREIGN KEY(source_id) REFERENCES nodes(id) ON DELETE CASCADE,
                FOREIGN KEY(target_id) REFERENCES nodes(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS node_vectors (
                node_id INTEGER PRIMARY KEY,
                fingerprint TEXT,
                vector BLOB
            )
        """)
        # One row per save: what was given, by whom, and when. `nodes` holds the
        # current values, so a value that was replaced can still be found here.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS node_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                node_id INTEGER,
                source TEXT,
                content TEXT,
                saved_at REAL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_node ON node_history(node_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_nodes_entity ON nodes(entity)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(source_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_edges_tgt ON edges(target_id)")
    return conn


def _tokenize(text: str) -> list[str]:
    """Extract clean words and character 3-grams for semantic fuzzy indexing."""
    clean = (text or "").lower()
    words = re.findall(r"\b[\w-]{2,}\b", clean)      # any alphabet, not only Latin
    # Character 3-grams for sub-word matching
    trigrams = [clean[i:i+3] for i in range(len(clean) - 2) if " " not in clean[i:i+3]]
    return words + trigrams[:60]


def _rank(query: str, documents: dict[int, str]) -> list[tuple[int, float]]:
    """(id, cosine similarity) for every document that shares a token, best first.

    Vectors are built here from the current text rather than stored. Stored ones
    were numbered against the vocabulary of the day they were saved, so each new
    fact made older ones impossible to compare, and they dropped out of search."""
    counts = {i: collections.Counter(_tokenize(text)) for i, text in documents.items()}
    seen_in = collections.Counter(tok for c in counts.values() for tok in c)
    total = len(documents)

    def weigh(tokens: collections.Counter) -> dict[str, float]:
        vec = {t: n * (math.log((1 + total) / (1 + seen_in[t])) + 1.0) for t, n in tokens.items()}
        norm = math.sqrt(sum(v * v for v in vec.values()))
        return {t: v / norm for t, v in vec.items()} if norm else {}

    wanted = weigh(collections.Counter(_tokenize(query)))
    scored = []
    for i, c in counts.items():
        vec = weigh(c)
        score = sum(w * vec.get(t, 0.0) for t, w in wanted.items())
        if score > 0:
            scored.append((i, score))
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored


# How many facts one search may send to be embedded. Each is embedded once and
# kept, so a large old memory catches up over a few searches.
_EMBED_PER_SEARCH = 64
# Standard constant for merging rankings: how much the very top places dominate.
_FUSION_K = 60


def _rank_by_meaning(conn: sqlite3.Connection, query: str,
                     documents: dict[int, tuple[str, str]],
                     first: list[int]) -> list[tuple[int, float]]:
    """(id, similarity) best first, or [] when no embedding model is available.

    `first` are the ids to embed before others when not all fit in this search."""
    if not documents or not embeddings.available():
        return []
    prints = {i: hashlib.sha256(f"{embeddings.MODEL}\n{title}\n{text}".encode()).hexdigest()
              for i, (title, text) in documents.items()}
    vectors = {i: np.frombuffer(blob, dtype=np.float32)
               for i, fingerprint, blob in
               conn.execute("SELECT node_id, fingerprint, vector FROM node_vectors")
               if prints.get(i) == fingerprint}      # an edited fact is embedded again
    # Word matches first, then the newest. A fact left out here gets no points for
    # meaning, so an unrelated one could otherwise overtake an obvious match.
    queue = dict.fromkeys([*first, *sorted(documents, reverse=True)])
    missing = [i for i in queue if i not in vectors][:_EMBED_PER_SEARCH]

    result = embeddings.embed(query, [documents[i] for i in missing])
    if result is None:
        return []
    wanted, fresh = result
    with conn:
        conn.executemany("INSERT OR REPLACE INTO node_vectors VALUES (?, ?, ?)",
                         [(i, prints[i], v.tobytes()) for i, v in zip(missing, fresh)])
    vectors.update(zip(missing, fresh))
    scored = [(i, float(np.dot(wanted, v))) for i, v in vectors.items()]
    scored.sort(key=lambda pair: pair[1], reverse=True)
    return scored


def _merge(*rankings: list[tuple[int, float]]) -> list[int]:
    """One order from several rankings whose scores are not comparable."""
    points: dict[int, float] = collections.defaultdict(float)
    for ranking in rankings:
        for place, (i, _score) in enumerate(ranking):
            points[i] += 1.0 / (_FUSION_K + place)
    return sorted(points, key=lambda i: points[i], reverse=True)


def _record(cur: sqlite3.Cursor, node_id: int, source: str, content: dict, now: float) -> None:
    cur.execute("INSERT INTO node_history (node_id, source, content, saved_at) VALUES (?, ?, ?, ?)",
                (node_id, (source or "").strip(), json.dumps(content, ensure_ascii=False), now))


def _origins(cur: sqlite3.Cursor, node_id: int, current: set[str]) -> list[dict]:
    """The saves that the current values came from, oldest first, each with the
    names of the values it supplied. A save whose values were all replaced or removed
    since is left out. `current` are the names the node has now."""
    cur.execute("SELECT id, source, content, saved_at FROM node_history WHERE node_id = ? ORDER BY id",
                (node_id,))
    saves = cur.fetchall()
    supplied_by = {name: i for i, _source, content, _at in saves for name in json.loads(content)}
    origins = []
    for i, source, _content, saved_at in saves:
        names = [name for name, supplier in supplied_by.items() if supplier == i and name in current]
        if names:
            origins.append({"source": source, "saved_at": saved_at, "names": names})
    return origins


def upsert_node(
    entity: str,
    node_type: str = "concept",
    label: str = "",
    properties: dict | None = None,
    source: str = ""
) -> int:
    """Creates a node, or updates the parts of an existing one that are given.

    New properties are merged into the saved ones, and a type or label left at its
    default never replaces what is already there. `source` says where the facts came
    from, and is kept with the date of each save."""
    clean_entity = (entity or "").strip().lower()
    if not clean_entity:
        raise ValueError("Entity identifier cannot be empty.")

    clean_type = (node_type or "concept").strip().lower()
    clean_label = (label or "").strip()
    now = time.time()

    conn = _get_db()
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("SELECT id, node_type, label, properties FROM nodes WHERE entity = ?",
                        (clean_entity,))
            row = cur.fetchone()
            if row is None:
                cur.execute("""
                    INSERT INTO nodes (entity, node_type, label, properties, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (clean_entity, clean_type, clean_label or entity.strip(),
                      json.dumps(properties or {}, ensure_ascii=False), now, now))
                node_id = cur.lastrowid
                _record(cur, node_id, source,
                        {"label": clean_label or entity.strip(), **(properties or {})}, now)
                return node_id

            node_id, old_type, old_label, old_props = row
            try:
                merged = json.loads(old_props or "{}")
            except ValueError:
                merged = {}
            merged.update(properties or {})
            # Callers fill in the entity id when no label was given.
            given = dict(properties or {})
            if not clean_label or clean_label.lower() == clean_entity:
                clean_label = old_label
            elif clean_label != old_label:
                given = {"label": clean_label, **given}
            if given:
                _record(cur, node_id, source, given, now)
            cur.execute("""
                UPDATE nodes SET node_type = ?, label = ?, properties = ?, updated_at = ?
                WHERE id = ?
            """, (old_type if clean_type == "concept" else clean_type, clean_label,
                  json.dumps(merged, ensure_ascii=False), now, node_id))

        return node_id
    finally:
        conn.close()


def _snapshot(row: tuple) -> dict:
    entity, node_type, label, props = row
    try:
        properties = json.loads(props or "{}")
    except ValueError:
        properties = {}
    return {"entity": entity, "type": node_type, "label": label, "properties": properties}


def all_nodes() -> list[dict]:
    """Every node with its sources and connections, for showing outside Ultron."""
    conn = _get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, entity, node_type, label, properties FROM nodes ORDER BY id")
        nodes = {row[0]: _snapshot(row[1:]) for row in cur.fetchall()}
        for i, node in nodes.items():
            node["origins"] = _origins(cur, i, {"label", *node["properties"]})
            node["connections"] = []
        for src, relation, tgt in cur.execute(
                "SELECT source_id, relation, target_id FROM edges ORDER BY id").fetchall():
            if src in nodes and tgt in nodes:
                nodes[src]["connections"].append((relation, nodes[tgt]["label"]))
        return list(nodes.values())
    finally:
        conn.close()


def replace_node(entity: str, expected: dict | None, new: dict | None, source: str = "") -> bool:
    """Set a node to exactly `new` (type, label, properties), or delete it with its
    connections when `new` is None. Unlike upsert_node this can also take values away.

    `expected` is the node as the caller last saw it, or None for a node that should
    not exist yet. Does nothing and returns False when that is no longer true."""
    now = time.time()
    conn = _get_db()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")      # nobody may write between check and change
            cur = conn.cursor()
            cur.execute("SELECT id, entity, node_type, label, properties FROM nodes WHERE entity = ?",
                        (entity,))
            row = cur.fetchone()
            saved = _snapshot(row[1:]) if row else None
            seen = {k: expected[k] for k in ("entity", "type", "label", "properties")} if expected else None
            if saved != seen:
                return False
            if new is None:
                if row:
                    cur.execute("DELETE FROM edges WHERE source_id = ? OR target_id = ?", (row[0], row[0]))
                    cur.execute("DELETE FROM node_vectors WHERE node_id = ?", (row[0],))
                    cur.execute("DELETE FROM node_history WHERE node_id = ?", (row[0],))
                    cur.execute("DELETE FROM nodes WHERE id = ?", (row[0],))
                return True
            values = (new["type"], new["label"], json.dumps(new["properties"], ensure_ascii=False), now)
            if row:
                node_id = row[0]
                cur.execute("UPDATE nodes SET node_type = ?, label = ?, properties = ?, updated_at = ? "
                            "WHERE id = ?", (*values, node_id))
            else:
                cur.execute("INSERT INTO nodes (node_type, label, properties, updated_at, entity, created_at) "
                            "VALUES (?, ?, ?, ?, ?, ?)", (*values, entity, now))
                node_id = cur.lastrowid
            before = {"label": saved["label"], **saved["properties"]} if saved else {}
            after = {"label": new["label"], **new["properties"]}
            given = {k: v for k, v in after.items() if k not in before or before[k] != v}
            if given:
                _record(cur, node_id, source, given, now)
        return True
    finally:
        conn.close()


def link_entities(
    source_entity: str,
    target_entity: str,
    relation: str = "related_to",
    weight: float = 1.0,
    properties: dict | None = None,
    source: str = ""
) -> str:
    """Forms a weighted, directed semantic edge between two entity nodes."""
    s_id = upsert_node(source_entity, source=source)
    t_id = upsert_node(target_entity, source=source)

    rel_clean = (relation or "related_to").strip().lower()
    props = dict(properties or {})
    if source.strip():
        props["source"] = source.strip()
    props_json = json.dumps(props, ensure_ascii=False)
    now = time.time()

    conn = _get_db()
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("""
                INSERT INTO edges (source_id, target_id, relation, weight, properties, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (s_id, t_id, rel_clean, float(weight), props_json, now))
        return f"Linked: ({source_entity}) -[{rel_clean} (w={weight:.1f})]-> ({target_entity})"
    finally:
        conn.close()


def semantic_query(query: str, top_k: int = 5, depth: int = 1) -> list[dict]:
    """
    Finds the facts closest to the query by meaning and by words, with their connections.

    Search by meaning always has a closest fact, even when nothing is relevant, so the
    caller has to judge the results. A fact whose identifier is the query comes first.
    """
    conn = _get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, entity, label, properties FROM nodes")
        rows = cur.fetchall()
        by_words = _rank(query, {i: f"{ent} {label} {props}" for i, ent, label, props in rows})
        by_meaning = _rank_by_meaning(
            conn, query, {i: (label, f"{ent} {props}") for i, ent, label, props in rows},
            first=[i for i, _score in by_words])
        exact = [i for i, ent, _label, _props in rows if ent == (query or "").strip().lower()]
        order = exact + [i for i in _merge(by_meaning, by_words) if i not in exact]
        scores = dict(by_words) | dict(by_meaning)
        top_nodes = [(i, scores.get(i, 0.0)) for i in order[:top_k]]

        results = []
        for n_id, score in top_nodes:
            cur.execute("SELECT id, entity, node_type, label, properties FROM nodes WHERE id = ?", (n_id,))
            n_row = cur.fetchone()
            if not n_row:
                continue

            nid, ent, ntype, lbl, props_str = n_row
            try:
                props = json.loads(props_str)
            except Exception:
                props = {}

            # Multi-hop sub-graph traversal
            connections = []
            if depth >= 1:
                cur.execute("""
                    SELECT e.relation, e.weight, n.entity, n.label, e.properties
                    FROM edges e
                    JOIN nodes n ON e.target_id = n.id
                    WHERE e.source_id = ?
                """, (nid,))
                for rel, wt, t_ent, t_lbl, e_props in cur.fetchall():
                    connections.append({"direction": "out", "relation": rel, "target": t_ent, "label": t_lbl, "weight": wt,
                                        "origin": json.loads(e_props or "{}").get("source", "")})

                cur.execute("""
                    SELECT e.relation, e.weight, n.entity, n.label, e.properties
                    FROM edges e
                    JOIN nodes n ON e.source_id = n.id
                    WHERE e.target_id = ?
                """, (nid,))
                for rel, wt, s_ent, s_lbl, e_props in cur.fetchall():
                    connections.append({"direction": "in", "relation": rel, "source": s_ent, "label": s_lbl, "weight": wt,
                                        "origin": json.loads(e_props or "{}").get("source", "")})

            results.append({
                "id": nid,
                "entity": ent,
                "type": ntype,
                "label": lbl,
                "properties": props,
                "origins": _origins(cur, nid, {"label", *props}),
                "relevance_score": round(score, 3),
                "connections": connections,
            })

        return results
    finally:
        conn.close()


def get_graph_metrics() -> dict:
    """Computes graph topological metrics (nodes, edges, types, density)."""
    conn = _get_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM nodes")
        node_count = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM edges")
        edge_count = cur.fetchone()[0]
        cur.execute("SELECT node_type, COUNT(*) FROM nodes GROUP BY node_type")
        types_breakdown = {t: c for t, c in cur.fetchall()}

        density = (2.0 * edge_count / (node_count * (node_count - 1))) if node_count > 1 else 0.0
        return {
            "node_count": node_count,
            "edge_count": edge_count,
            "density": round(density, 4),
            "node_types": types_breakdown,
            "storage_path": str(_DB_PATH),
        }
    finally:
        conn.close()
