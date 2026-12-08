from __future__ import annotations

import functools
import json
import sqlite3
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

import app.review_job as review_job
from app.ai_review_schemas import Category, Finding, ReviewOutcome, Severity
from app.config import Settings
from app.github_client import GitHubApiClient
from app.llm_client import GeminiClient
from app.review_pipeline import run_review
from app.review_store import ReviewStore
from app.semgrep_runner import SemgrepCandidate
from app.webhook_events import PullRequestEvent

SHA = "abc123"
# app/a.py at the head commit; the patch adds lines 2 and 3.
SOURCE = "a\neval(x)\nd\ne\n"
PATCH = "@@ -1,3 +1,4 @@\n a\n-b\n+eval(x)\n+d\n e"
EVENT = PullRequestEvent(
    repository_owner="octo", repository_name="demo", pull_request_number=7,
    pull_request_title="Add eval", action="opened", head_commit_sha=SHA,
)  # fmt: skip


class FakeGitHub:
    """GitHub REST API double behind httpx.MockTransport."""

    def __init__(self, head_sha: str = SHA, review_statuses: list[int] | None = None) -> None:
        self.head_sha = head_sha
        self.review_statuses = review_statuses or [200]
        self.posted: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/repos/octo/demo/pulls/7/reviews":
            self.posted.append(json.loads(request.content))
            status = self.review_statuses.pop(0)
            if status != 200:
                body = {"message": "Unprocessable Entity", "errors": ["Line could not be resolved"]}
                return httpx.Response(status, json=body)
            return httpx.Response(200, json={"id": 99})
        routes = {
            "/repos/octo/demo": {"full_name": "octo/demo"},
            "/repos/octo/demo/pulls/7": {
                "number": 7, "title": "Add eval", "state": "open", "head": {"sha": self.head_sha},
            },
            "/repos/octo/demo/pulls/7/files": [
                {"filename": "app/a.py", "status": "modified", "additions": 2, "deletions": 1,
                 "changes": 3, "patch": PATCH},
            ],
        }  # fmt: skip
        if path == "/repos/octo/demo/contents/app/a.py":
            return httpx.Response(200, content=SOURCE.encode())
        if path in routes:
            return httpx.Response(200, json=routes[path])
        return httpx.Response(404, json={"message": "Not Found"})


def gemini_reply(result: dict[str, Any], status: int = 200) -> httpx.Response:
    if status != 200:
        return httpx.Response(status, json={"error": {"message": "Bad request"}})
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"role": "model", "parts": [{"text": json.dumps(result)}]},
                 "finishReason": "STOP"}
            ],
            "usageMetadata": {
                "promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 300,
            },
        },
    )  # fmt: skip


def finding(line: int, category: Category, problem: str) -> Finding:
    return Finding(
        severity=Severity.HIGH, category=category, file="app/a.py", line=line, problem=problem,
        recommendation="fix it", confidence=0.9,
    )  # fmt: skip


def fake_semgrep(files: dict[str, str]) -> list[SemgrepCandidate]:
    assert files == {"app/a.py": SOURCE}
    return [
        SemgrepCandidate(
            finding=finding(2, Category.SECURITY, "semgrep: eval on input"),
            rule_id="eval-detected", end_line=2, context="    2 | eval(x)",
        )
    ]  # fmt: skip


HYBRID_REPLY = {
    "triage": [{"id": 0, "is_true_positive": True, "reason": "x comes from the request"}],
    # Line 10 is not in the diff, so this finding goes to the summary.
    "findings": [finding(10, Category.BUG, "llm: off-by-one").model_dump(mode="json")],
}


@pytest.fixture
def setup(monkeypatch, tmp_path):
    """Return a function that wires fakes into the job and returns (settings, github, gemini)."""

    def configure(mode: str = "hybrid", github: FakeGitHub | None = None,
                  gemini_status: int = 200):  # fmt: skip
        github = github or FakeGitHub()
        gemini_requests: list[httpx.Request] = []

        def gemini_handler(request: httpx.Request) -> httpx.Response:
            gemini_requests.append(request)
            return gemini_reply(HYBRID_REPLY, gemini_status)

        monkeypatch.setattr(
            review_job, "GitHubApiClient",
            lambda token: GitHubApiClient(
                token=token, transport=httpx.MockTransport(github.handler), sleep=lambda _: None
            ),
        )  # fmt: skip
        monkeypatch.setattr(
            review_job, "GeminiClient",
            lambda api_key, model: GeminiClient(
                api_key, model, transport=httpx.MockTransport(gemini_handler), sleep=lambda _: None
            ),
        )  # fmt: skip
        monkeypatch.setattr(
            review_job, "run_review", functools.partial(run_review, semgrep_runner=fake_semgrep)
        )
        settings = Settings(
            _env_file=None, github_token=SecretStr("gh-token"), gemini_api_key=SecretStr("key"),
            review_mode=mode, database_path=str(tmp_path / "reviews.db"),
        )  # fmt: skip
        return settings, github, gemini_requests

    return configure


def run_job(settings: Settings) -> dict[str, Any]:
    store = ReviewStore(settings.database_path)
    review_id = store.claim("octo/demo", 7, SHA, "delivery-1", settings.review_mode)
    review_job.process_review(EVENT, review_id, settings)
    with sqlite3.connect(settings.database_path) as connection:
        connection.row_factory = sqlite3.Row
        query = "SELECT * FROM reviews WHERE id = ?"
        return dict(connection.execute(query, (review_id,)).fetchone())


def test_hybrid_review_is_posted_and_recorded(setup) -> None:
    settings, github, gemini_requests = setup()

    record = run_job(settings)

    (review,) = github.posted
    assert review["commit_id"] == SHA and review["event"] == "COMMENT"
    assert [(c["path"], c["line"], c["side"]) for c in review["comments"]] == [
        ("app/a.py", 2, "RIGHT")
    ]
    # A confirmed Semgrep match is posted with the LLM's explanation, naming the rule.
    body = review["comments"][0]["body"]
    assert "x comes from the request (Semgrep rule `eval-detected`)" in body
    assert "`app/a.py:10`" in review["body"] and "llm: off-by-one" in review["body"]
    assert "**confirmed** `eval-detected`" in review["body"]
    assert len(gemini_requests) == 1

    assert record["status"] == "posted" and record["error"] is None
    assert record["github_review_id"] == 99
    assert (record["llm_calls"], record["input_tokens"], record["output_tokens"],
            record["thinking_tokens"]) == (1, 1000, 200, 300)  # fmt: skip
    # 1000 * 0.75 / 1M + (200 + 300) * 3.75 / 1M: thinking tokens are billed as output.
    assert record["estimated_cost_usd"] == pytest.approx(0.002625)
    assert record["latency_ms"] >= 0
    assert (record["findings"], record["inline_comments"], record["summary_findings"]) == (2, 1, 1)
    assert (record["semgrep_candidates"], record["rejected_candidates"]) == (1, 0)
    outcome = ReviewOutcome.model_validate_json(record["outcome_json"])
    assert outcome.triage[0].reason == "x comes from the request"


def test_semgrep_only_review_makes_no_llm_call(setup) -> None:
    settings, github, gemini_requests = setup(mode="semgrep_only")

    record = run_job(settings)

    assert gemini_requests == []
    assert record["status"] == "posted"
    assert (record["llm_calls"], record["estimated_cost_usd"]) == (0, 0.0)
    assert record["semgrep_candidates"] is None
    assert len(github.posted[0]["comments"]) == 1


def test_llm_failure_is_recorded_and_nothing_is_posted(setup) -> None:
    settings, github, _ = setup(gemini_status=400)

    record = run_job(settings)

    assert github.posted == []
    assert record["status"] == "failed"
    assert record["error"].startswith("GeminiApiError: Gemini API error (400)")
    assert record["llm_calls"] == 0
    # A failed review can be claimed again by a redelivery.
    assert ReviewStore(settings.database_path).claim("octo/demo", 7, SHA, "d2", "hybrid")


def test_review_of_an_outdated_commit_is_skipped(setup) -> None:
    settings, github, gemini_requests = setup(github=FakeGitHub(head_sha="newer"))

    record = run_job(settings)

    assert record["status"] == "superseded"
    assert github.posted == [] and gemini_requests == []


def test_rejected_inline_comments_fall_back_to_a_summary_only_review(setup) -> None:
    settings, github, _ = setup(github=FakeGitHub(review_statuses=[422, 200]))

    record = run_job(settings)

    first, second = github.posted
    assert len(first["comments"]) == 1 and second["comments"] == []
    assert "`app/a.py:2`" in second["body"]
    assert record["status"] == "posted"
    assert (record["inline_comments"], record["summary_findings"]) == (0, 2)
