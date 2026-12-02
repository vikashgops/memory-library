"""SQLite storage for the memory library.

The core engine deliberately uses only the Python standard library
(``sqlite3``) so the project runs anywhere with zero setup and zero
services - important on a small laptop. All truth lives in six tables;
the ``events`` table is the append-only log every other table derives from.
"""

from __future__ import annotations

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    type        TEXT NOT NULL,
    branch      TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    actor       TEXT NOT NULL DEFAULT 'system',
    payload     TEXT NOT NULL            -- JSON; private content is scrubbed on deletion
);

CREATE TABLE IF NOT EXISTS sources (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    content     TEXT,                    -- NULL after privacy deletion
    deleted     INTEGER NOT NULL DEFAULT 0,
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS entities (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    merged_into TEXT,                    -- survivor entity id while merged away
    recorded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS facts (
    id            TEXT PRIMARY KEY,
    branch        TEXT NOT NULL,
    entity_id     TEXT NOT NULL,
    predicate     TEXT NOT NULL,
    value         TEXT NOT NULL,          -- JSON-encoded value
    valid_from    TEXT NOT NULL,          -- start of real-world validity
    valid_to      TEXT,                   -- NULL = still valid
    source_id     TEXT,
    excerpt       TEXT,                   -- quoted source span; NULL after deletion
    branched_from TEXT,                   -- root fact id when copied across branches
    status        TEXT NOT NULL DEFAULT 'active',   -- active | retracted
    retract_reason TEXT,
    recorded_at   TEXT NOT NULL,          -- when the system learned this version
    superseded_at TEXT                    -- when the system stopped knowing it (NULL = current)
);

CREATE TABLE IF NOT EXISTS conclusions (
    id          TEXT PRIMARY KEY,
    branch      TEXT NOT NULL,
    rule        TEXT NOT NULL,
    params      TEXT NOT NULL,            -- JSON
    status      TEXT NOT NULL,            -- valid | invalid | conflicted
    value       TEXT,                     -- JSON, NULL unless valid
    reason      TEXT,                     -- why invalid / conflicted
    supports    TEXT NOT NULL,            -- JSON list of {kind: fact|conclusion, id}
    computed_at TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conflicts (
    id          TEXT PRIMARY KEY,
    branch      TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    predicate   TEXT NOT NULL,
    fact_ids    TEXT NOT NULL,            -- JSON list of disagreeing fact ids
    status      TEXT NOT NULL DEFAULT 'open',       -- open | resolved
    resolution  TEXT,
    created_at  TEXT NOT NULL,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_facts_lookup ON facts(branch, entity_id, predicate);
CREATE INDEX IF NOT EXISTS idx_facts_source ON facts(source_id);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(type);
"""

FACT_COLUMNS = [
    "id", "branch", "entity_id", "predicate", "value", "valid_from",
    "valid_to", "source_id", "excerpt", "branched_from", "status",
    "retract_reason", "recorded_at", "superseded_at",
]

CONCLUSION_COLUMNS = [
    "id", "branch", "rule", "params", "status", "value", "reason",
    "supports", "computed_at", "updated_at",
]


def connect(path: str) -> sqlite3.Connection:
    # check_same_thread=False lets the FastAPI demo serve from a threadpool;
    # all writes still funnel through this one connection.
    """Open (or create) the SQLite store and install the schema.
    """
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # Deleted/updated rows are zeroed rather than merely unlinked, so
    # scrubbed or purged content does not sit readable in freed pages.
    conn.execute("PRAGMA secure_delete = ON")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after first release to existing databases."""
    columns = {row["name"] for row in
               conn.execute("PRAGMA table_info(events)")}
    if "actor" not in columns:
        conn.execute(
            "ALTER TABLE events ADD COLUMN actor TEXT NOT NULL DEFAULT 'system'")
        conn.commit()


def row_to_dict(row: sqlite3.Row) -> dict:
    """Convert a sqlite3.Row into a plain dict.
    """
    return {key: row[key] for key in row.keys()}
