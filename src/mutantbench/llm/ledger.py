"""SQLite-backed LLM token and spend ledger with JSONL export for BigQuery load jobs."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

CallStatus = Literal["in_flight", "succeeded", "cancelled", "failed"]
CallPurpose = Literal["bulk", "pilot", "dev", "smoke", "action"]


@dataclass(frozen=True)
class LedgerSummary:
    spent_usd: float
    uncached_spent_usd: float
    in_flight_usd: float
    dev_live_spent_usd: float
    total_calls: int
    total_prompt_tokens: int
    total_cached_tokens: int
    total_candidates_tokens: int
    total_thoughts_tokens: int

    @property
    def cache_hit_ratio(self) -> float:
        if self.total_prompt_tokens <= 0:
            return 0.0
        return self.total_cached_tokens / self.total_prompt_tokens


class SQLiteLedger:
    """Persistent append/update ledger for every Gemini API call and batch reservation."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS llm_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT NOT NULL UNIQUE,
                    run_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    model TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    purpose TEXT NOT NULL,
                    status TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    cached_tokens INTEGER NOT NULL DEFAULT 0,
                    candidates_tokens INTEGER NOT NULL DEFAULT 0,
                    thoughts_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    uncached_cost_usd REAL NOT NULL DEFAULT 0.0,
                    created_at_utc TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_model_status ON llm_ledger(model, status)"
            )

    def reserve_in_flight(
        self,
        *,
        call_id: str,
        run_id: str,
        task_id: str,
        model: str,
        mode: str,
        purpose: CallPurpose,
        estimated_cost_usd: float,
        created_at_utc: datetime | None = None,
    ) -> None:
        ts = (created_at_utc or datetime.now(UTC)).astimezone(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO llm_ledger (
                    call_id, run_id, task_id, model, mode, purpose, status,
                    cost_usd, uncached_cost_usd, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 'in_flight', ?, ?, ?)
                """,
                (
                    call_id,
                    run_id,
                    task_id,
                    model,
                    mode,
                    purpose,
                    estimated_cost_usd,
                    estimated_cost_usd,
                    ts,
                ),
            )

    def record_completed(
        self,
        *,
        call_id: str,
        run_id: str,
        task_id: str,
        model: str,
        mode: str,
        purpose: CallPurpose,
        prompt_tokens: int,
        cached_tokens: int,
        candidates_tokens: int,
        thoughts_tokens: int,
        cost_usd: float,
        uncached_cost_usd: float,
        status: CallStatus = "succeeded",
        created_at_utc: datetime | None = None,
    ) -> None:
        ts = (created_at_utc or datetime.now(UTC)).astimezone(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO llm_ledger (
                    call_id, run_id, task_id, model, mode, purpose, status,
                    prompt_tokens, cached_tokens, candidates_tokens, thoughts_tokens,
                    cost_usd, uncached_cost_usd, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(call_id) DO UPDATE SET
                    status = excluded.status,
                    prompt_tokens = excluded.prompt_tokens,
                    cached_tokens = excluded.cached_tokens,
                    candidates_tokens = excluded.candidates_tokens,
                    thoughts_tokens = excluded.thoughts_tokens,
                    cost_usd = excluded.cost_usd,
                    uncached_cost_usd = excluded.uncached_cost_usd
                """,
                (
                    call_id,
                    run_id,
                    task_id,
                    model,
                    mode,
                    purpose,
                    status,
                    prompt_tokens,
                    cached_tokens,
                    candidates_tokens,
                    thoughts_tokens,
                    cost_usd,
                    uncached_cost_usd,
                    ts,
                ),
            )

    def mark_cancelled(self, call_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE llm_ledger
                SET status = 'cancelled', cost_usd = 0.0, uncached_cost_usd = 0.0
                WHERE call_id = ?
                """,
                (call_id,),
            )

    def pilot_count(self, model: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM llm_ledger
                WHERE model = ? AND purpose = 'pilot' AND status IN ('succeeded', 'in_flight')
                """,
                (model,),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0

    def summary(self) -> LedgerSummary:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN status = 'succeeded' THEN cost_usd ELSE 0 END), 0.0)
                        AS spent_usd,
                    COALESCE(
                        SUM(CASE WHEN status = 'succeeded' THEN uncached_cost_usd ELSE 0 END),
                        0.0
                    ) AS uncached_spent_usd,
                    COALESCE(SUM(CASE WHEN status = 'in_flight' THEN cost_usd ELSE 0 END), 0.0)
                        AS in_flight_usd,
                    COALESCE(SUM(CASE
                        WHEN status IN ('succeeded', 'in_flight')
                             AND mode = 'live'
                             AND purpose IN ('dev', 'smoke')
                        THEN cost_usd ELSE 0 END), 0.0) AS dev_live_spent_usd,
                    COUNT(CASE WHEN status = 'succeeded' THEN 1 END) AS total_calls,
                    COALESCE(SUM(CASE WHEN status = 'succeeded' THEN prompt_tokens ELSE 0 END), 0)
                        AS total_prompt_tokens,
                    COALESCE(SUM(CASE WHEN status = 'succeeded' THEN cached_tokens ELSE 0 END), 0)
                        AS total_cached_tokens,
                    COALESCE(
                        SUM(CASE WHEN status = 'succeeded' THEN candidates_tokens ELSE 0 END),
                        0
                    ) AS total_candidates_tokens,
                    COALESCE(SUM(CASE WHEN status = 'succeeded' THEN thoughts_tokens ELSE 0 END), 0)
                        AS total_thoughts_tokens
                FROM llm_ledger
                """
            ).fetchone()
        return LedgerSummary(
            spent_usd=round(float(row["spent_usd"]), 6),
            uncached_spent_usd=round(float(row["uncached_spent_usd"]), 6),
            in_flight_usd=round(float(row["in_flight_usd"]), 6),
            dev_live_spent_usd=round(float(row["dev_live_spent_usd"]), 6),
            total_calls=int(row["total_calls"]),
            total_prompt_tokens=int(row["total_prompt_tokens"]),
            total_cached_tokens=int(row["total_cached_tokens"]),
            total_candidates_tokens=int(row["total_candidates_tokens"]),
            total_thoughts_tokens=int(row["total_thoughts_tokens"]),
        )

    def export_jsonl(self, output_path: Path) -> int:
        """Export ledger rows as newline-delimited JSON for free BigQuery load jobs."""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with self._connect() as conn, output_path.open("w", encoding="utf-8") as fh:
            for row in conn.execute("SELECT * FROM llm_ledger ORDER BY id ASC"):
                payload = dict(row)
                payload["run_date"] = str(payload["created_at_utc"])[:10]
                fh.write(json.dumps(payload) + "\n")
                count += 1
        return count
