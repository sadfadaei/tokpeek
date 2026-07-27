"""Everything TokPeek knows lives in one SQLite file."""

from __future__ import annotations

import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    key        TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    team       TEXT NOT NULL DEFAULT 'default',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    ts                  TEXT    NOT NULL,
    provider            TEXT    NOT NULL,
    model               TEXT    NOT NULL,
    member              TEXT    NOT NULL,
    team                TEXT    NOT NULL,
    input_tokens        INTEGER NOT NULL DEFAULT 0,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens       INTEGER NOT NULL DEFAULT 0,
    cost_usd            REAL,
    latency_ms          INTEGER,
    status              INTEGER,
    streamed            INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE INDEX IF NOT EXISTS events_team_ts ON events (team, ts);
"""


def db_path() -> Path:
    """Where the database lives; override with TOKPEEK_DB."""
    raw = os.getenv("TOKPEEK_DB") or "~/.tokpeek/tokpeek.db"
    path = Path(raw).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def connect():
    """Open a connection with row access by name and sane concurrency settings."""
    conn = sqlite3.connect(db_path(), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init() -> None:
    """Create tables and indexes if this is a fresh install."""
    with connect() as conn:
        conn.executescript(SCHEMA)


def _now() -> str:
    """Current UTC timestamp in the ISO form used throughout the schema."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def add_member(name: str, team: str = "default") -> str:
    """Issue a TokPeek key for one person and return it."""
    key = "tm_" + secrets.token_urlsafe(24)
    with connect() as conn:
        conn.execute(
            "INSERT INTO members (key, name, team, created_at) VALUES (?, ?, ?, ?)",
            (key, name, team, _now()),
        )
    return key


def list_members() -> list[sqlite3.Row]:
    """Every issued key, newest first."""
    with connect() as conn:
        return conn.execute("SELECT * FROM members ORDER BY created_at DESC").fetchall()


def revoke_member(key: str) -> bool:
    """Delete a key so it stops being accepted; recorded events are kept."""
    with connect() as conn:
        return conn.execute("DELETE FROM members WHERE key = ?", (key,)).rowcount > 0


def find_member(key: str) -> sqlite3.Row | None:
    """Resolve an incoming key to the person and team it belongs to."""
    with connect() as conn:
        return conn.execute("SELECT * FROM members WHERE key = ?", (key,)).fetchone()


def record(**event) -> None:
    """Append one metered request."""
    event.setdefault("ts", _now())
    columns = ", ".join(event)
    placeholders = ", ".join("?" for _ in event)
    with connect() as conn:
        conn.execute(f"INSERT INTO events ({columns}) VALUES ({placeholders})", tuple(event.values()))


def _window(hours: int) -> str:
    """ISO cutoff for a rolling window ending now."""
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")


def _scope(team: str | None) -> tuple[str, tuple]:
    """Optional team filter shared by every aggregate query."""
    return (" AND team = ?", (team,)) if team else ("", ())


def totals(hours: int = 24, team: str | None = None) -> dict:
    """Headline numbers for the selected window."""
    clause, args = _scope(team)
    with connect() as conn:
        row = conn.execute(
            f"""SELECT COUNT(*) AS requests,
                       COALESCE(SUM(input_tokens + cached_input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(output_tokens), 0) AS output_tokens,
                       COALESCE(SUM(cost_usd), 0) AS cost_usd,
                       SUM(cost_usd IS NULL) AS uncosted,
                       CAST(AVG(latency_ms) AS INTEGER) AS avg_latency_ms
                FROM events WHERE ts >= ?{clause}""",
            (_window(hours), *args),
        ).fetchone()
    return dict(row)


def breakdown(field: str, hours: int = 24, team: str | None = None, limit: int = 12) -> list[dict]:
    """Group the window by model, provider, member, or team."""
    if field not in {"model", "provider", "member", "team"}:
        raise ValueError(f"cannot group by {field!r}")
    clause, args = _scope(team)
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT {field} AS label,
                       COUNT(*) AS requests,
                       SUM(input_tokens + cached_input_tokens + output_tokens) AS tokens,
                       COALESCE(SUM(cost_usd), 0) AS cost_usd
                FROM events WHERE ts >= ?{clause}
                GROUP BY {field} ORDER BY tokens DESC LIMIT ?""",
            (_window(hours), *args, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def timeline(hours: int = 24, team: str | None = None) -> list[dict]:
    """Hourly buckets for the activity strip."""
    clause, args = _scope(team)
    with connect() as conn:
        rows = conn.execute(
            f"""SELECT substr(ts, 1, 13) AS bucket,
                       COUNT(*) AS requests,
                       SUM(input_tokens + cached_input_tokens + output_tokens) AS tokens,
                       COALESCE(SUM(cost_usd), 0) AS cost_usd
                FROM events WHERE ts >= ?{clause}
                GROUP BY bucket ORDER BY bucket""",
            (_window(hours), *args),
        ).fetchall()
    return [dict(r) for r in rows]


def recent(limit: int = 50, team: str | None = None, after_id: int = 0) -> list[dict]:
    """Newest requests, optionally only those past a known id for live tailing."""
    clause, args = _scope(team)
    with connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM events WHERE id > ?{clause} ORDER BY id DESC LIMIT ?",
            (after_id, *args, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def seen_models(hours: int = 720) -> list[str]:
    """Distinct models metered recently, used to report missing prices."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT model FROM events WHERE ts >= ?", (_window(hours),)
        ).fetchall()
    return [r["model"] for r in rows]
