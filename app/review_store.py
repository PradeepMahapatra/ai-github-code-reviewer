"""SQLite review history: one row per reviewed commit, which is also the cache that stops a
redelivered webhook from reviewing or posting twice."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

# BackgroundTasks die with the process, so a row still pending after this long has no worker left
# and may be claimed again.
STALE_PENDING_AFTER = timedelta(minutes=30)

ReviewStatus = Literal["posted", "failed", "superseded"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY,
    repository TEXT NOT NULL,
    pull_request INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    delivery_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    finished_at TEXT,
    latency_ms INTEGER,
    llm_calls INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    thinking_tokens INTEGER,
    estimated_cost_usd REAL,
    findings INTEGER,
    inline_comments INTEGER,
    summary_findings INTEGER,
    semgrep_candidates INTEGER,
    rejected_candidates INTEGER,
    github_review_id INTEGER,
    error TEXT,
    outcome_json TEXT,
    UNIQUE (repository, pull_request, head_sha)
)
"""


@dataclass(frozen=True)
class ReviewMetrics:
    """What one review took and produced. None means not measured, e.g. no LLM in semgrep_only."""

    latency_ms: int | None = None
    llm_calls: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    estimated_cost_usd: float | None = None
    findings: int | None = None
    inline_comments: int | None = None
    # Findings whose line is not in the diff, listed in the review body instead.
    summary_findings: int | None = None
    semgrep_candidates: int | None = None
    rejected_candidates: int | None = None
    github_review_id: int | None = None
    error: str | None = None
    outcome_json: str | None = None


class ReviewStore:
    def __init__(self, path: str) -> None:
        self.path = path
        with self._connect() as connection:
            connection.execute(SCHEMA)

    def claim(
        self, repository: str, pull_request: int, head_sha: str, delivery_id: str, mode: str
    ) -> int | None:
        """Start reviewing this commit and return the row id.

        None means the commit is already reviewed or in progress. A failed review, or one pending
        for longer than STALE_PENDING_AFTER, is claimed again.
        """
        now = datetime.now(UTC)
        with self._connect() as connection:
            rows = connection.execute(
                """
                INSERT INTO reviews
                    (repository, pull_request, head_sha, delivery_id, mode, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                ON CONFLICT (repository, pull_request, head_sha) DO UPDATE SET
                    delivery_id = excluded.delivery_id,
                    mode = excluded.mode,
                    status = 'pending',
                    created_at = excluded.created_at,
                    finished_at = NULL
                WHERE reviews.status = 'failed'
                    OR (reviews.status = 'pending' AND reviews.created_at < ?)
                RETURNING id
                """,
                (
                    repository,
                    pull_request,
                    head_sha,
                    delivery_id,
                    mode,
                    _timestamp(now),
                    _timestamp(now - STALE_PENDING_AFTER),
                ),
            ).fetchall()
        return int(rows[0][0]) if rows else None

    def finish(self, review_id: int, status: ReviewStatus, metrics: ReviewMetrics) -> None:
        values = asdict(metrics)
        # Column names come from ReviewMetrics' fields, never from input.
        assignments = ", ".join(f"{name} = :{name}" for name in values)
        with self._connect() as connection:
            connection.execute(
                f"UPDATE reviews SET status = :status, finished_at = :finished_at, {assignments} "
                "WHERE id = :id",
                {
                    **values,
                    "status": status,
                    "finished_at": _timestamp(datetime.now(UTC)),
                    "id": review_id,
                },
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:  # commits, or rolls back on error
                yield connection
        finally:
            connection.close()


def _timestamp(moment: datetime) -> str:
    # One fixed format, so text comparison in SQL matches time order.
    return moment.isoformat(timespec="seconds")
