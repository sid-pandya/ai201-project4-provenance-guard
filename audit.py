"""
audit.py — persistence + structured audit log for Provenance Guard.

Owns the SQLite database (provenance_guard.db). Two tables:

  submissions  — one row per submitted piece of content (the current state).
  audit_log    — append-only history: one row per decision event
                 (event_type "classified" on submit, "appeal" on appeal).

Every /submit and every /appeal writes an audit_log row, so the log is the
canonical record of every attribution decision, the signals used, the
confidence, and any appeals.
"""

import json
import os
import sqlite3
from datetime import datetime, timezone

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "provenance_guard.db")


def _utc_now() -> str:
    """ISO-8601 UTC timestamp, e.g. 2025-04-01T14:32:10.123456+00:00."""
    return datetime.now(timezone.utc).isoformat()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row  # rows behave like dicts
    return conn


def init_db() -> None:
    """Create tables if they do not exist. Safe to call on every startup."""
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS submissions (
                content_id        TEXT PRIMARY KEY,
                creator_id        TEXT NOT NULL,
                text              TEXT NOT NULL,
                attribution       TEXT NOT NULL,
                confidence        REAL NOT NULL,
                groq_score        REAL NOT NULL,
                stylometric_score REAL NOT NULL,
                status            TEXT NOT NULL,
                appeal_reasoning  TEXT,
                created_at        TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                content_id        TEXT NOT NULL,
                creator_id        TEXT NOT NULL,
                timestamp         TEXT NOT NULL,
                event_type        TEXT NOT NULL,   -- 'classified' | 'appeal'
                attribution       TEXT NOT NULL,
                confidence        REAL NOT NULL,
                groq_score        REAL NOT NULL,
                stylometric_score REAL NOT NULL,
                status            TEXT NOT NULL,
                appeal_reasoning  TEXT,
                details           TEXT             -- JSON blob, signal breakdown etc.
            )
            """
        )


def record_submission(content_id, creator_id, text, decision) -> dict:
    """
    Persist a new submission and write a 'classified' audit entry.

    `decision` is the dict returned by detector.classify():
        attribution, confidence, groq_score, stylometric_score, label, details
    Returns the audit entry that was written.
    """
    now = _utc_now()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO submissions (
                content_id, creator_id, text, attribution, confidence,
                groq_score, stylometric_score, status, appeal_reasoning, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                content_id,
                creator_id,
                text,
                decision["attribution"],
                decision["confidence"],
                decision["groq_score"],
                decision["stylometric_score"],
                "classified",
                None,
                now,
            ),
        )
    return _write_audit_entry(
        content_id=content_id,
        creator_id=creator_id,
        timestamp=now,
        event_type="classified",
        attribution=decision["attribution"],
        confidence=decision["confidence"],
        groq_score=decision["groq_score"],
        stylometric_score=decision["stylometric_score"],
        status="classified",
        appeal_reasoning=None,
        details=decision.get("details"),
    )


def get_submission(content_id):
    """Return the submission row as a dict, or None if not found."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM submissions WHERE content_id = ?", (content_id,)
        ).fetchone()
    return dict(row) if row else None


def record_appeal(content_id, creator_reasoning) -> dict:
    """
    Flip a submission's status to 'under_review', store the creator's reasoning,
    and append an 'appeal' audit entry carrying the ORIGINAL decision so the
    appeal sits beside the verdict it contests.

    Returns the audit entry written. Raises KeyError if content_id is unknown.
    """
    submission = get_submission(content_id)
    if submission is None:
        raise KeyError(content_id)

    now = _utc_now()
    with _connect() as conn:
        conn.execute(
            "UPDATE submissions SET status = ?, appeal_reasoning = ? WHERE content_id = ?",
            ("under_review", creator_reasoning, content_id),
        )

    return _write_audit_entry(
        content_id=content_id,
        creator_id=submission["creator_id"],
        timestamp=now,
        event_type="appeal",
        # Carry the original decision forward into the appeal record.
        attribution=submission["attribution"],
        confidence=submission["confidence"],
        groq_score=submission["groq_score"],
        stylometric_score=submission["stylometric_score"],
        status="under_review",
        appeal_reasoning=creator_reasoning,
        details={
            "original_attribution": submission["attribution"],
            "original_confidence": submission["confidence"],
            "original_status": "classified",
        },
    )


def get_log(limit: int = 50) -> list:
    """Return the most recent audit_log entries (newest first) as dicts."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    entries = []
    for row in rows:
        entry = dict(row)
        if entry.get("details"):
            try:
                entry["details"] = json.loads(entry["details"])
            except (TypeError, ValueError):
                pass
        entries.append(entry)
    return entries


def _write_audit_entry(
    content_id,
    creator_id,
    timestamp,
    event_type,
    attribution,
    confidence,
    groq_score,
    stylometric_score,
    status,
    appeal_reasoning,
    details,
) -> dict:
    """Insert a single audit_log row and return it as a dict."""
    details_json = json.dumps(details) if details is not None else None
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO audit_log (
                content_id, creator_id, timestamp, event_type, attribution,
                confidence, groq_score, stylometric_score, status,
                appeal_reasoning, details
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                content_id,
                creator_id,
                timestamp,
                event_type,
                attribution,
                confidence,
                groq_score,
                stylometric_score,
                status,
                appeal_reasoning,
                details_json,
            ),
        )
    return {
        "content_id": content_id,
        "creator_id": creator_id,
        "timestamp": timestamp,
        "event_type": event_type,
        "attribution": attribution,
        "confidence": confidence,
        "groq_score": groq_score,
        "stylometric_score": stylometric_score,
        "status": status,
        "appeal_reasoning": appeal_reasoning,
        "details": details,
    }
