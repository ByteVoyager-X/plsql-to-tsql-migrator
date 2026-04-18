"""
SQLite-based migration state tracker.

Tracks per-object conversion status across runs, enabling:
  - Incremental re-runs (skip already-validated objects)
  - Retry failed objects only
  - Migration dashboard queries
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_DEFAULT_DB_PATH = Path("output") / "migration_state.db"


class MigrationState:
    STATUS_PENDING    = "PENDING"
    STATUS_CONVERTED  = "CONVERTED"
    STATUS_VALIDATED  = "VALIDATED"
    STATUS_MANUAL     = "MANUAL_REVIEW"
    STATUS_FAILED     = "FAILED"

    CONFIDENCE_HIGH   = "HIGH"
    CONFIDENCE_MEDIUM = "MEDIUM"
    CONFIDENCE_LOW    = "LOW"
    CONFIDENCE_MANUAL = "MANUAL"
    CONFIDENCE_BLOCKED= "BLOCKED"

    def __init__(self, db_path: str = str(_DEFAULT_DB_PATH)):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._create_schema()

    def _create_schema(self) -> None:
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS migration_runs (
                run_id      TEXT PRIMARY KEY,
                started_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                repo_url    TEXT,
                mapping_file TEXT,
                status      TEXT NOT NULL DEFAULT 'RUNNING',
                config      TEXT          -- JSON blob
            );

            CREATE TABLE IF NOT EXISTS object_states (
                run_id           TEXT NOT NULL,
                schema_name      TEXT,
                object_name      TEXT NOT NULL,
                object_type      TEXT NOT NULL,
                status           TEXT NOT NULL DEFAULT 'PENDING',
                confidence       TEXT,
                source_path      TEXT,
                output_path      TEXT,
                unresolved_count INTEGER DEFAULT 0,
                rule_log         TEXT,   -- JSON array
                error_text       TEXT,
                created_at       TEXT NOT NULL,
                updated_at       TEXT NOT NULL,
                PRIMARY KEY (run_id, schema_name, object_name)
            );

            CREATE INDEX IF NOT EXISTS idx_obj_status
                ON object_states(run_id, status);
            CREATE INDEX IF NOT EXISTS idx_obj_confidence
                ON object_states(run_id, confidence);
        """)
        self._conn.commit()

    # ── Run management ────────────────────────────────────────────────────────

    def create_run(
        self,
        repo_url: str = "",
        mapping_file: str = "",
        config: dict = None,
    ) -> str:
        run_id = str(uuid.uuid4())[:8]
        now = _now()
        self._conn.execute(
            """INSERT INTO migration_runs
               (run_id, started_at, updated_at, repo_url, mapping_file, config)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (run_id, now, now, repo_url, mapping_file, json.dumps(config or {})),
        )
        self._conn.commit()
        return run_id

    def complete_run(self, run_id: str, status: str = "COMPLETE") -> None:
        self._conn.execute(
            "UPDATE migration_runs SET status=?, updated_at=? WHERE run_id=?",
            (status, _now(), run_id),
        )
        self._conn.commit()

    def get_latest_run(self) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT * FROM migration_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None

    def list_runs(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM migration_runs ORDER BY started_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    # ── Object state management ───────────────────────────────────────────────

    def upsert_object(
        self,
        run_id: str,
        schema: Optional[str],
        name: str,
        obj_type: str,
        status: str,
        confidence: str = "",
        source_path: str = "",
        output_path: str = "",
        unresolved_count: int = 0,
        rule_log: list = None,
        error_text: str = "",
    ) -> None:
        now = _now()
        self._conn.execute(
            """INSERT INTO object_states
               (run_id, schema_name, object_name, object_type, status, confidence,
                source_path, output_path, unresolved_count, rule_log, error_text,
                created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(run_id, schema_name, object_name) DO UPDATE SET
                 status=excluded.status, confidence=excluded.confidence,
                 output_path=excluded.output_path,
                 unresolved_count=excluded.unresolved_count,
                 rule_log=excluded.rule_log, error_text=excluded.error_text,
                 updated_at=excluded.updated_at
            """,
            (
                run_id, schema or "", name, obj_type, status, confidence,
                source_path, output_path, unresolved_count,
                json.dumps(rule_log or []), error_text, now, now,
            ),
        )
        self._conn.commit()

    def get_summary(self, run_id: str) -> dict:
        rows = self._conn.execute(
            """SELECT status, confidence, COUNT(*) as count
               FROM object_states WHERE run_id=?
               GROUP BY status, confidence""",
            (run_id,),
        ).fetchall()

        summary = {
            "total": 0,
            "by_status": {},
            "by_confidence": {},
        }
        for row in rows:
            s, c, cnt = row["status"], row["confidence"], row["count"]
            summary["total"] += cnt
            summary["by_status"][s] = summary["by_status"].get(s, 0) + cnt
            if c:
                summary["by_confidence"][c] = summary["by_confidence"].get(c, 0) + cnt
        return summary

    def get_objects(
        self,
        run_id: str,
        status: Optional[str] = None,
        confidence: Optional[str] = None,
    ) -> list[dict]:
        query = "SELECT * FROM object_states WHERE run_id=?"
        params: list = [run_id]
        if status:
            query += " AND status=?"
            params.append(status)
        if confidence:
            query += " AND confidence=?"
            params.append(confidence)
        query += " ORDER BY object_type, schema_name, object_name"
        rows = self._conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def get_manual_review_queue(self, run_id: str) -> list[dict]:
        return self.get_objects(run_id, status=self.STATUS_MANUAL)

    def close(self) -> None:
        self._conn.close()


def _now() -> str:
    return datetime.utcnow().isoformat()
