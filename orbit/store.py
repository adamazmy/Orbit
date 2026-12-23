"""SQLite storage: the schema from PLAN.md section 4 and simple read/write helpers.

Observations are append-only: each run adds a fresh snapshot of who was seen
where, and nothing is overwritten. That history is what makes change detection
possible, and it doubles as an audit trail.

Uses the stdlib sqlite3 module directly (no ORM). Each function takes an open
connection; callers decide when to commit, so one firm's work can be saved as
a single transaction.
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from orbit.models import Announcement, Event, FirmConfig, PartnerRecord

SCHEMA = """
CREATE TABLE IF NOT EXISTS firms (
    id TEXT PRIMARY KEY,
    name TEXT,
    directory_url TEXT,
    enabled INTEGER
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT,
    finished_at TEXT
);

-- One row per firm per run: health + status (OK | SUSPECT | FAILED | BLOCKED | SKIPPED).
CREATE TABLE IF NOT EXISTS firm_runs (
    run_id INTEGER,
    firm_id TEXT,
    status TEXT,
    partner_count INTEGER,
    message TEXT,
    PRIMARY KEY (run_id, firm_id)
);

-- The snapshot: who was seen where in each run. practices/offices are JSON lists.
CREATE TABLE IF NOT EXISTS observations (
    run_id INTEGER,
    firm_id TEXT,
    person_key TEXT,
    full_name TEXT,
    name_norm TEXT,
    title TEXT,
    practices TEXT,
    offices TEXT,
    profile_url TEXT
);

-- Every diff reads one firm's snapshot for one run, so index that lookup.
CREATE INDEX IF NOT EXISTS idx_observations_run_firm ON observations (run_id, firm_id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    run_id INTEGER,
    type TEXT,             -- JOINED | LEFT | MOVED | OFFICE_CHANGED | TITLE_CHANGED
    name TEXT,
    from_firm TEXT,
    to_firm TEXT,
    details TEXT,          -- JSON (old/new office etc.)
    confidence REAL,       -- for MOVED (fuzzy name match)
    needs_review INTEGER   -- 1 if confidence below the auto threshold
);

-- Lateral-hire releases from firms' news sitemaps, one row per URL. The first
-- run that saw it is kept, so the report can mark what's new.
CREATE TABLE IF NOT EXISTS announcements (
    url TEXT PRIMARY KEY,
    firm_id TEXT,
    headline TEXT,
    published TEXT,        -- YYYY-MM-DD, or YYYY-MM when only the month is known
    first_seen_run INTEGER
);
"""


def _now() -> str:
    """Current UTC time as an ISO 8601 string (sortable, timezone-explicit)."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the database, creating the file, its folder and the schema if needed."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def upsert_firms(conn: sqlite3.Connection, firms: list[FirmConfig]) -> None:
    """Mirror the firm list from config into the firms table."""
    conn.executemany(
        """
        INSERT INTO firms (id, name, directory_url, enabled) VALUES (?, ?, ?, ?)
        ON CONFLICT (id) DO UPDATE SET
            name = excluded.name,
            directory_url = excluded.directory_url,
            enabled = excluded.enabled
        """,
        [(f.id, f.name, f.directory_url, int(f.enabled)) for f in firms],
    )


def create_run(conn: sqlite3.Connection, started_at: str | None = None) -> int:
    """Start a new run and return its id.

    started_at defaults to now; the demo passes its own dates (ISO 8601) so its
    two fictional runs are a week apart.
    """
    cursor = conn.execute(
        "INSERT INTO runs (started_at) VALUES (?)", (started_at or _now(),)
    )
    return cursor.lastrowid


def get_run_started_at(conn: sqlite3.Connection, run_id: int) -> str | None:
    """When a run started (ISO 8601), or None if there's no such run."""
    row = conn.execute("SELECT started_at FROM runs WHERE id = ?", (run_id,)).fetchone()
    return row[0] if row else None


def get_latest_run_id(conn: sqlite3.Connection) -> int | None:
    """The most recent run that recorded at least one firm's result."""
    return conn.execute("SELECT MAX(run_id) FROM firm_runs").fetchone()[0]


def finish_run(conn: sqlite3.Connection, run_id: int) -> None:
    """Stamp a run as finished."""
    conn.execute("UPDATE runs SET finished_at = ? WHERE id = ?", (_now(), run_id))


def record_firm_run(
    conn: sqlite3.Connection,
    run_id: int,
    firm_id: str,
    status: str,
    partner_count: int,
    message: str = "",
) -> None:
    """Save one firm's outcome for a run (status, partner count, explanation)."""
    conn.execute(
        """
        INSERT OR REPLACE INTO firm_runs (run_id, firm_id, status, partner_count, message)
        VALUES (?, ?, ?, ?, ?)
        """,
        (run_id, firm_id, status, partner_count, message),
    )


def save_observations(
    conn: sqlite3.Connection,
    run_id: int,
    records: list[PartnerRecord],
    name_norms: list[str | None] | None = None,
) -> None:
    """Append one run's snapshot of partners.

    name_norms[i] is the normalised form of records[i].name. It's passed in
    rather than computed here so the store stays free of matching logic.
    Until normalise.py exists, callers pass nothing and name_norm is stored as NULL.
    """
    if name_norms is None:
        name_norms = [None] * len(records)
    rows = [
        (
            run_id,
            record.firm_id,
            record.person_key,
            record.name,
            name_norm,
            record.title,
            json.dumps(record.practices),
            json.dumps(record.offices),
            record.profile_url,
        )
        for record, name_norm in zip(records, name_norms, strict=True)
    ]
    conn.executemany(
        """
        INSERT INTO observations (
            run_id, firm_id, person_key, full_name, name_norm,
            title, practices, offices, profile_url
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        rows,
    )


def get_observations(
    conn: sqlite3.Connection, run_id: int, firm_id: str
) -> list[PartnerRecord]:
    """Return the partners seen at one firm in one run."""
    rows = conn.execute(
        """
        SELECT firm_id, person_key, full_name, title, practices, offices, profile_url
        FROM observations WHERE run_id = ? AND firm_id = ?
        ORDER BY full_name
        """,
        (run_id, firm_id),
    ).fetchall()
    return [
        PartnerRecord(
            name=row["full_name"],
            firm_id=row["firm_id"],
            title=row["title"],
            practices=json.loads(row["practices"]),
            offices=json.loads(row["offices"]),
            profile_url=row["profile_url"],
            person_key=row["person_key"],
        )
        for row in rows
    ]


def get_last_ok_run_id(
    conn: sqlite3.Connection, firm_id: str, before_run_id: int | None = None
) -> int | None:
    """Most recent run where this firm's status was OK, optionally before a given run.

    Diffs compare against this, not simply the previous run, so a broken
    scrape last week doesn't turn into fake joiners this week.
    """
    query = "SELECT MAX(run_id) FROM firm_runs WHERE firm_id = ? AND status = 'OK'"
    params: list[object] = [firm_id]
    if before_run_id is not None:
        query += " AND run_id < ?"
        params.append(before_run_id)
    row = conn.execute(query, params).fetchone()
    return row[0]


def get_last_ok_partner_count(
    conn: sqlite3.Connection, firm_id: str, before_run_id: int
) -> int | None:
    """Partner count of this firm's last OK run before the given run (None if there's none)."""
    last_ok = get_last_ok_run_id(conn, firm_id, before_run_id)
    if last_ok is None:
        return None
    row = conn.execute(
        "SELECT partner_count FROM firm_runs WHERE run_id = ? AND firm_id = ?",
        (last_ok, firm_id),
    ).fetchone()
    return row[0]


def get_latest_firm_run(conn: sqlite3.Connection, firm_id: str) -> sqlite3.Row | None:
    """This firm's most recent outcome (run_id, status, partner_count, message), if any."""
    return conn.execute(
        "SELECT run_id, status, partner_count, message FROM firm_runs "
        "WHERE firm_id = ? ORDER BY run_id DESC LIMIT 1",
        (firm_id,),
    ).fetchone()


def delete_events(conn: sqlite3.Connection, event_ids: set[int]) -> None:
    """Remove stored events by id (used when a later MOVED replaces them in the same run)."""
    conn.executemany("DELETE FROM events WHERE id = ?", [(i,) for i in event_ids])


def get_firm_runs(conn: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """Every firm's status for one run (feeds the health panel)."""
    return conn.execute(
        "SELECT firm_id, status, partner_count, message FROM firm_runs WHERE run_id = ? "
        "ORDER BY firm_id",
        (run_id,),
    ).fetchall()


def save_events(conn: sqlite3.Connection, run_id: int, events: list[Event]) -> None:
    """Append the change events found in one run."""
    conn.executemany(
        """
        INSERT INTO events (
            run_id, type, name, from_firm, to_firm, details, confidence, needs_review
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                run_id,
                event.type,
                event.name,
                event.from_firm,
                event.to_firm,
                json.dumps(event.details),
                event.confidence,
                int(event.needs_review),
            )
            for event in events
        ],
    )


EVENT_COLUMNS = "id, type, name, from_firm, to_firm, details, confidence, needs_review"


def get_events(conn: sqlite3.Connection, run_id: int) -> list[Event]:
    """Every change event recorded for one run, in the order they were saved."""
    rows = conn.execute(
        f"SELECT {EVENT_COLUMNS} FROM events WHERE run_id = ? ORDER BY id",
        (run_id,),
    ).fetchall()
    return [_row_to_event(row) for row in rows]


def has_dissolution_events(conn: sqlite3.Connection, firm_id: str) -> bool:
    """True if `orbit dissolve` has already recorded this firm's closure."""
    row = conn.execute(
        """
        SELECT 1 FROM events
        WHERE type = 'LEFT' AND from_firm = ?
          AND json_extract(details, '$.firm_dissolved') = 1
        LIMIT 1
        """,
        (firm_id,),
    ).fetchone()
    return row is not None


def get_recent_events(conn: sqlite3.Connection, run_id: int, days: int) -> list[Event]:
    """Events from earlier runs that started within `days` before this run started.

    Lets a LEFT this week be paired with a JOINED from a few weeks ago (and vice
    versa), since firms don't update their websites on the same day.
    """
    started = conn.execute(
        "SELECT started_at FROM runs WHERE id = ?", (run_id,)
    ).fetchone()
    cutoff = datetime.fromisoformat(started[0]) - timedelta(days=days)
    rows = conn.execute(
        f"""
        SELECT {EVENT_COLUMNS} FROM events
        WHERE run_id IN (SELECT id FROM runs WHERE id < ? AND started_at >= ?)
        ORDER BY id
        """,
        (run_id, cutoff.isoformat(timespec="seconds")),
    ).fetchall()
    return [_row_to_event(row) for row in rows]


def _row_to_event(row: sqlite3.Row) -> Event:
    """Turn an events-table row back into an Event (details JSON decoded)."""
    return Event(
        id=row["id"],
        type=row["type"],
        name=row["name"],
        from_firm=row["from_firm"],
        to_firm=row["to_firm"],
        details=json.loads(row["details"]),
        confidence=row["confidence"],
        needs_review=bool(row["needs_review"]),
    )


def save_announcements(
    conn: sqlite3.Connection, run_id: int, announcements: list[Announcement]
) -> int:
    """Store announcements not seen before; returns how many were new.

    INSERT OR IGNORE keeps the existing row for a known URL, so first_seen_run
    stays the run that first found it.
    """
    before = conn.total_changes
    conn.executemany(
        """
        INSERT OR IGNORE INTO announcements
            (url, firm_id, headline, published, first_seen_run)
        VALUES (?, ?, ?, ?, ?)
        """,
        [(a.url, a.firm_id, a.headline, a.published, run_id) for a in announcements],
    )
    return conn.total_changes - before


def get_announcements_since(conn: sqlite3.Connection, since: str) -> list[sqlite3.Row]:
    """Announcements published on or after `since` (YYYY-MM-DD), newest first.

    A month-only date ("2026-11") counts if its month is the month of `since`
    or later, so it's compared with the first 7 characters.
    """
    return conn.execute(
        """
        SELECT * FROM announcements
        WHERE published >= substr(?, 1, length(published))
        ORDER BY published DESC, url
        """,
        (since,),
    ).fetchall()
