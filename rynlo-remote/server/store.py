"""SQLite persistence for LLM runs and event history."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .models import EventType, LLMEvent, RunRecord, RunStatus


TERMINAL_STATUSES = {
    RunStatus.COMPLETED,
    RunStatus.STOPPED,
    RunStatus.CANCELLED,
    RunStatus.ERROR,
}


def _parse_iso(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


class RunStore:
    """Thread-safe SQLite store for LLM run state and event timelines."""

    def __init__(self, db_path: str, max_history_runs: int = 200) -> None:
        self._db_path = db_path
        self._max_history_runs = max(10, max_history_runs)
        self._lock = threading.RLock()

        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    model TEXT,
                    prompt TEXT,
                    output TEXT NOT NULL DEFAULT '',
                    token_count INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT,
                    duration_ms INTEGER,
                    source TEXT NOT NULL DEFAULT 'rynlo',
                    metadata TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    model TEXT,
                    prompt TEXT,
                    token TEXT,
                    output TEXT,
                    error TEXT,
                    metadata TEXT NOT NULL DEFAULT '{}',
                    source TEXT NOT NULL DEFAULT 'rynlo',
                    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_runs_updated_at ON runs(updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_events_run_id_ts ON events(run_id, timestamp ASC);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            run_id=row["run_id"],
            status=RunStatus(row["status"]),
            model=row["model"],
            prompt=row["prompt"],
            output=row["output"],
            token_count=row["token_count"],
            error=row["error"],
            started_at=row["started_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            duration_ms=row["duration_ms"],
            source=row["source"],
            metadata=json.loads(row["metadata"] or "{}"),
        )

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> LLMEvent:
        return LLMEvent(
            id=row["id"],
            run_id=row["run_id"],
            event_type=EventType(row["event_type"]),
            timestamp=row["timestamp"],
            model=row["model"],
            prompt=row["prompt"],
            token=row["token"],
            output=row["output"],
            error=row["error"],
            metadata=json.loads(row["metadata"] or "{}"),
            source=row["source"],
        )

    def record_event(self, event: LLMEvent) -> RunRecord:
        with self._lock:
            existing = self.get_run(event.run_id)
            if existing is None:
                run = RunRecord(
                    run_id=event.run_id,
                    status=RunStatus.QUEUED,
                    model=event.model,
                    prompt=event.prompt,
                    output="",
                    token_count=0,
                    error=None,
                    started_at=event.timestamp,
                    updated_at=event.timestamp,
                    completed_at=None,
                    duration_ms=None,
                    source=event.source,
                    metadata=dict(event.metadata),
                )
            else:
                run = existing.model_copy(deep=True)
                run.updated_at = event.timestamp
                if event.model:
                    run.model = event.model
                if event.prompt and not run.prompt:
                    run.prompt = event.prompt
                if event.metadata:
                    run.metadata.update(event.metadata)

            if event.event_type == EventType.REQUEST_RECEIVED:
                if run.status not in TERMINAL_STATUSES:
                    run.status = RunStatus.QUEUED
            elif event.event_type == EventType.MODEL_RUNNING:
                if run.status not in TERMINAL_STATUSES:
                    run.status = RunStatus.RUNNING
            elif event.event_type == EventType.TOKEN:
                if run.status not in TERMINAL_STATUSES:
                    run.status = RunStatus.RUNNING
                if event.token:
                    run.output += event.token
                    run.token_count += 1
            elif event.event_type == EventType.COMPLETED:
                run.status = RunStatus.COMPLETED
                if event.output is not None:
                    run.output = event.output
                run.completed_at = event.timestamp
            elif event.event_type == EventType.STOPPED:
                run.status = RunStatus.STOPPED
                run.completed_at = event.timestamp
            elif event.event_type == EventType.CANCELLED:
                run.status = RunStatus.CANCELLED
                run.completed_at = event.timestamp
            elif event.event_type == EventType.ERROR:
                run.status = RunStatus.ERROR
                run.error = event.error or "Unknown error"
                run.completed_at = event.timestamp

            if run.completed_at:
                start_dt = _parse_iso(run.started_at)
                end_dt = _parse_iso(run.completed_at)
                if start_dt and end_dt:
                    run.duration_ms = max(0, int((end_dt - start_dt).total_seconds() * 1000))

            self._conn.execute(
                """
                INSERT INTO runs (
                    run_id, status, model, prompt, output, token_count, error,
                    started_at, updated_at, completed_at, duration_ms, source, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status=excluded.status,
                    model=excluded.model,
                    prompt=excluded.prompt,
                    output=excluded.output,
                    token_count=excluded.token_count,
                    error=excluded.error,
                    updated_at=excluded.updated_at,
                    completed_at=excluded.completed_at,
                    duration_ms=excluded.duration_ms,
                    source=excluded.source,
                    metadata=excluded.metadata
                """,
                (
                    run.run_id,
                    run.status.value,
                    run.model,
                    run.prompt,
                    run.output,
                    run.token_count,
                    run.error,
                    run.started_at,
                    run.updated_at,
                    run.completed_at,
                    run.duration_ms,
                    run.source,
                    json.dumps(run.metadata),
                ),
            )

            self._conn.execute(
                """
                INSERT OR REPLACE INTO events (
                    id, run_id, event_type, timestamp, model, prompt,
                    token, output, error, metadata, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    event.run_id,
                    event.event_type.value,
                    event.timestamp,
                    event.model,
                    event.prompt,
                    event.token,
                    event.output,
                    event.error,
                    json.dumps(event.metadata),
                    event.source,
                ),
            )

            self._prune_old_runs()
            self._conn.commit()
            return run

    def _prune_old_runs(self) -> None:
        self._conn.execute(
            """
            DELETE FROM runs
            WHERE status NOT IN ('queued', 'running')
              AND run_id IN (
                  SELECT run_id FROM runs
                  WHERE status NOT IN ('queued', 'running')
                  ORDER BY updated_at DESC
                  LIMIT -1 OFFSET ?
              )
            """,
            (self._max_history_runs,),
        )

    def get_run(self, run_id: str) -> RunRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            return self._row_to_run(row) if row else None

    def list_runs(self, limit: int = 50, status: RunStatus | None = None) -> list[RunRecord]:
        with self._lock:
            if status is not None:
                rows = self._conn.execute(
                    "SELECT * FROM runs WHERE status = ? ORDER BY updated_at DESC LIMIT ?",
                    (status.value, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM runs ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def get_active_runs(self) -> list[RunRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM runs WHERE status IN ('queued', 'running') ORDER BY updated_at DESC"
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def get_run_events(self, run_id: str, limit: int = 500) -> list[LLMEvent]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE run_id = ? ORDER BY timestamp ASC LIMIT ?",
                (run_id, limit),
            ).fetchall()
            return [self._row_to_event(r) for r in rows]

    def clear_completed(self) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM runs WHERE status NOT IN ('queued', 'running')"
            )
            self._conn.commit()
            return cur.rowcount
