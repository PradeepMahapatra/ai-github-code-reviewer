"""Review pipeline: semgrep_only, llm_only or hybrid, then merge and deduplicate."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from app.ai_review_schemas import Finding, ReviewOutcome
from app.config import ReviewMode
from app.diff_processor import ProcessedPullRequestDiff, added_line_numbers
from app.llm_client import GeminiClient
from app.llm_review import DEFAULT_MAX_CHUNK_CHARS, review_processed_diff, review_with_candidates
from app.semgrep_runner import SemgrepCandidate, run_semgrep

DEDUPE_LINE_WINDOW = 3


class FileContentSource(Protocol):
    def get_file_content(
        self, owner: str, repository: str, path: str, ref: str
    ) -> str | None: ...


def run_review(
    diff: ProcessedPullRequestDiff,
    mode: ReviewMode,
    github_client: FileContentSource,
    llm_client: GeminiClient | None = None,
    semgrep_runner: Callable[[dict[str, str]], list[SemgrepCandidate]] = run_semgrep,
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
) -> ReviewOutcome:
    if mode != "semgrep_only" and llm_client is None:
        raise ValueError(f"{mode} mode needs an LLM client")

    if mode == "llm_only":
        findings = review_processed_diff(diff, llm_client, max_chunk_chars).findings
        return ReviewOutcome(findings=merge_findings(findings))

    candidates = find_semgrep_candidates(diff, github_client, semgrep_runner)
    if mode == "semgrep_only":
        return ReviewOutcome(findings=merge_findings([c.finding for c in candidates]))

    outcome = review_with_candidates(diff, llm_client, candidates, max_chunk_chars)
    return ReviewOutcome(findings=merge_findings(outcome.findings), triage=outcome.triage)


def find_semgrep_candidates(
    diff: ProcessedPullRequestDiff,
    github_client: FileContentSource,
    semgrep_runner: Callable[[dict[str, str]], list[SemgrepCandidate]],
) -> list[SemgrepCandidate]:
    """Scan changed files at the head SHA; keep matches that touch an added line."""
    added_lines = {
        file.filename: added_line_numbers(file.patch)
        for file in diff.changed_files
        if file.patch and file.status != "removed"
    }
    contents = {}
    for name in added_lines:
        text = github_client.get_file_content(
            diff.repository_owner, diff.repository_name, name, diff.head_commit_sha
        )
        if text is not None:
            contents[name] = text

    return [
        candidate
        for candidate in semgrep_runner(contents)
        if any(
            line in added_lines.get(candidate.finding.file, set())
            for line in range(candidate.finding.line or 0, candidate.end_line + 1)
        )
    ]


def merge_findings(
    findings: list[Finding], line_window: int = DEDUPE_LINE_WINDOW
) -> list[Finding]:
    """Drop duplicates: same file, same category, lines within line_window.

    The higher-confidence finding wins; on a tie the earlier one stays.
    """
    merged: list[Finding] = []
    for finding in findings:
        index = next(
            (i for i, kept in enumerate(merged) if _is_duplicate(kept, finding, line_window)),
            None,
        )
        if index is None:
            merged.append(finding)
        elif finding.confidence > merged[index].confidence:
            merged[index] = finding
    return merged


def _is_duplicate(a: Finding, b: Finding, line_window: int) -> bool:
    if a.file != b.file or a.category != b.category:
        return False
    if a.line is None or b.line is None:
        return a.line is b.line
    return abs(a.line - b.line) <= line_window
