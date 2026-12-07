from __future__ import annotations

import sqlite3

import pytest

from app.review_store import ReviewMetrics, ReviewStore


@pytest.fixture
def store(tmp_path) -> ReviewStore:
    return ReviewStore(str(tmp_path / "reviews.db"))


def row(store: ReviewStore, review_id: int) -> dict[str, object]:
    with sqlite3.connect(store.path) as connection:
        connection.row_factory = sqlite3.Row
        query = "SELECT * FROM reviews WHERE id = ?"
        return dict(connection.execute(query, (review_id,)).fetchone())


def test_each_commit_is_claimed_once(store) -> None:
    first = store.claim("octo/demo", 7, "sha-1", "delivery-1", "hybrid")

    assert first is not None
    assert store.claim("octo/demo", 7, "sha-1", "delivery-2", "hybrid") is None
    new_commit = store.claim("octo/demo", 7, "sha-2", "delivery-3", "hybrid")
    assert new_commit not in (None, first)
    assert row(store, first)["status"] == "pending"


@pytest.mark.parametrize(
    ("status", "claimed_again"), [("failed", True), ("posted", False), ("superseded", False)]
)
def test_only_a_failed_review_is_claimed_again(store, status, claimed_again) -> None:
    review_id = store.claim("octo/demo", 7, "sha-1", "delivery-1", "hybrid")
    store.finish(review_id, status, ReviewMetrics())

    again = store.claim("octo/demo", 7, "sha-1", "delivery-2", "llm_only")

    assert again == (review_id if claimed_again else None)
    if claimed_again:
        record = row(store, review_id)
        assert record["status"] == "pending"
        assert (record["delivery_id"], record["mode"]) == ("delivery-2", "llm_only")


def test_stale_pending_review_is_claimed_again(store) -> None:
    review_id = store.claim("octo/demo", 7, "sha-1", "delivery-1", "hybrid")
    with sqlite3.connect(store.path) as connection:
        connection.execute("UPDATE reviews SET created_at = '2000-01-01T00:00:00+00:00'")

    assert store.claim("octo/demo", 7, "sha-1", "delivery-2", "hybrid") == review_id


def test_finish_records_metrics(store) -> None:
    review_id = store.claim("octo/demo", 7, "sha-1", "delivery-1", "hybrid")
    metrics = ReviewMetrics(
        latency_ms=1234, llm_calls=2, input_tokens=1000, output_tokens=200, thinking_tokens=300,
        estimated_cost_usd=0.002625, findings=3, inline_comments=2, summary_findings=1,
        semgrep_candidates=4, rejected_candidates=2, github_review_id=99, outcome_json="{}",
    )  # fmt: skip

    store.finish(review_id, "posted", metrics)

    record = row(store, review_id)
    assert record["status"] == "posted"
    assert record["finished_at"] is not None
    assert {key: record[key] for key in vars(metrics)} == vars(metrics)
