"""Background review job: fetch the PR, run the pipeline, post one review, record the metrics."""

from __future__ import annotations

import logging
import time
from contextlib import nullcontext

from pydantic import SecretStr

from app.config import Settings
from app.diff_processor import process_pull_request_diff
from app.github_app import GitHubAppAuthError, app_auth_from_file
from app.github_client import GitHubApiClient, GitHubApiError, GitHubClientError
from app.llm_client import GeminiClient, LLMClientError, TokenUsage
from app.llm_review import LLMReviewError
from app.review_pipeline import run_review
from app.review_publisher import build_review
from app.review_service import retrieve_pull_request_review_input
from app.review_store import ReviewMetrics, ReviewStore
from app.semgrep_runner import SemgrepError
from app.webhook_events import PullRequestEvent

logger = logging.getLogger(__name__)

# This project's own errors have messages without secrets. For other errors only the type is
# logged and stored.
OWN_ERRORS = (GitHubClientError, LLMClientError, LLMReviewError, SemgrepError)


def process_review(event: PullRequestEvent, review_id: int, settings: Settings) -> None:
    """Run one claimed review to the end. Never raises: the result is stored on the row."""
    store = ReviewStore(settings.database_path)
    started = time.monotonic()
    llm: GeminiClient | None = None
    try:
        with GitHubApiClient(token=github_token(event, settings)) as github:
            review_input = retrieve_pull_request_review_input(event, github)
            if review_input.head_commit_sha != event.head_commit_sha:
                # A newer push has its own webhook; this commit's comments would be outdated.
                store.finish(review_id, "superseded", ReviewMetrics(latency_ms=_ms(started)))
                return
            diff = process_pull_request_diff(review_input)
            if settings.review_mode != "semgrep_only":
                llm = GeminiClient(_secret(settings.gemini_api_key), settings.gemini_model)
            with llm or nullcontext():
                outcome = run_review(diff, settings.review_mode, github, llm)

            draft = build_review(outcome, diff, settings.review_mode)
            post = (
                event.repository_owner, event.repository_name, event.pull_request_number,
                event.head_commit_sha,
            )  # fmt: skip
            try:
                github_review_id = github.create_review(*post, draft.body, draft.comments)
            except GitHubApiError as exc:
                if exc.status_code != 422 or not draft.comments:
                    raise
                # GitHub rejects the whole review when one comment cannot be placed on the diff.
                logger.warning("Review %d: inline comments rejected (%s)", review_id, exc.message)
                draft = build_review(outcome, diff, settings.review_mode, inline=False)
                github_review_id = github.create_review(*post, draft.body, draft.comments)
    except Exception as exc:  # a background job has no caller: every failure goes on its row
        error = type(exc).__name__
        if isinstance(exc, OWN_ERRORS):
            error = f"{error}: {exc}"[:500]
        logger.warning("Review %d failed: %s", review_id, error)
        store.finish(
            review_id,
            "failed",
            ReviewMetrics(latency_ms=_ms(started), error=error, **usage_metrics(llm, settings)),
        )
        return

    hybrid = settings.review_mode == "hybrid"
    metrics = ReviewMetrics(
        latency_ms=_ms(started),
        **usage_metrics(llm, settings),
        findings=len(outcome.findings),
        inline_comments=len(draft.comments),
        summary_findings=draft.summary_findings,
        semgrep_candidates=len(outcome.triage) if hybrid else None,
        rejected_candidates=(
            sum(t.is_true_positive is False for t in outcome.triage) if hybrid else None
        ),
        github_review_id=github_review_id,
        outcome_json=outcome.model_dump_json(),
    )
    store.finish(review_id, "posted", metrics)
    logger.info(
        "Review %d posted: %d findings (%d inline), %d LLM calls, %d ms, ~$%.4f",
        review_id,
        metrics.findings,
        metrics.inline_comments,
        metrics.llm_calls,
        metrics.latency_ms,
        metrics.estimated_cost_usd,
    )


def github_token(event: PullRequestEvent, settings: Settings) -> str | None:
    """The installation token in GitHub App mode, else the personal GITHUB_TOKEN."""
    if settings.github_app_id and settings.github_app_private_key_path:
        if event.installation_id is None:
            raise GitHubAppAuthError("webhook has no installation id; is it from the GitHub App?")
        auth = app_auth_from_file(settings.github_app_id, settings.github_app_private_key_path)
        return auth.installation_token(event.installation_id)
    return _secret(settings.github_token)


def usage_metrics(llm: GeminiClient | None, settings: Settings) -> dict[str, int | float]:
    """Calls, tokens and estimated cost of the client's calls so far (also used by evals/run.py)."""
    usage = llm.usage if llm else TokenUsage()
    cost = (
        usage.input_tokens * settings.gemini_input_usd_per_mtok
        + (usage.output_tokens + usage.thinking_tokens) * settings.gemini_output_usd_per_mtok
    ) / 1_000_000
    return {
        "llm_calls": usage.calls,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "thinking_tokens": usage.thinking_tokens,
        "estimated_cost_usd": round(cost, 6),
    }


def _ms(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


def _secret(value: SecretStr | None) -> str | None:
    return value.get_secret_value() if value else None
