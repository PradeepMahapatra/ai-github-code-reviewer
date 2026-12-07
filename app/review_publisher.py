"""Turn a review outcome into one GitHub pull request review: inline comments plus a summary."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from app.ai_review_schemas import Finding, ReviewOutcome, TriageDecision
from app.diff_processor import ProcessedPullRequestDiff, commentable_lines

# GitHub rejects review and comment bodies over 65,536 characters.
MAX_BODY_CHARS = 60_000
# "@name" in model output would notify that user or team, and the model read untrusted PR text.
MENTION = re.compile(r"@(?=\w)")
VERDICT_LABELS = {True: "confirmed", False: "false positive", None: "no verdict, kept"}


@dataclass(frozen=True)
class ReviewDraft:
    body: str
    comments: list[dict[str, Any]]
    # Findings whose line is not in the diff, listed in the body instead.
    summary_findings: int


def build_review(
    outcome: ReviewOutcome, diff: ProcessedPullRequestDiff, mode: str, inline: bool = True
) -> ReviewDraft:
    """Inline comments for findings on a line of the diff; every other finding goes in the body.

    inline=False puts all findings in the body, for when GitHub rejects an inline comment.
    """
    lines_by_file = (
        {file.filename: commentable_lines(file.patch) for file in diff.changed_files if file.patch}
        if inline
        else {}
    )
    comments: list[dict[str, Any]] = []
    outside: list[Finding] = []
    for finding in outcome.findings:
        if finding.line in lines_by_file.get(finding.file, set()):
            comments.append(
                {
                    "path": finding.file,
                    "line": finding.line,
                    "side": "RIGHT",
                    "body": _escape_mentions(_comment(finding)),
                }
            )
        else:
            outside.append(finding)
    body = _escape_mentions(_summary(outcome, diff, mode, len(comments), outside))
    if len(body) > MAX_BODY_CHARS:
        body = body[:MAX_BODY_CHARS] + "\n\n_(summary truncated)_"
    return ReviewDraft(body=body, comments=comments, summary_findings=len(outside))


def _comment(finding: Finding) -> str:
    return (
        f"**{finding.severity.value}** · {finding.category.value} · "
        f"confidence {finding.confidence:.1f}\n\n"
        f"{finding.problem}\n\n**Fix:** {finding.recommendation}"
    )


def _summary(
    outcome: ReviewOutcome,
    diff: ProcessedPullRequestDiff,
    mode: str,
    inline_count: int,
    outside: list[Finding],
) -> str:
    total = len(outcome.findings)
    parts = [f"### AI code review ({mode})", ""]
    if total:
        parts.append(
            f"{total} finding{'s' if total != 1 else ''}: {inline_count} as inline comments, "
            f"{len(outside)} listed below because their line is not in the diff."
        )
    else:
        parts.append("No findings.")
    parts += _coverage_notes(diff)
    if outside:
        parts += ["", "#### Findings outside the diff", *(f"- {_one_line(f)}" for f in outside)]
    if outcome.triage:
        parts += ["", _triage_section(outcome.triage)]
    return "\n".join(parts)


def _coverage_notes(diff: ProcessedPullRequestDiff) -> list[str]:
    notes = []
    if diff.files_truncated:
        notes.append(f"Only the first {diff.max_files} changed files were reviewed.")
    if diff.diff_truncated:
        notes.append(
            f"The diff was cut at {diff.max_total_diff_size:,} characters; "
            "later changes were not reviewed."
        )
    no_patch = sum(1 for file in diff.changed_files if file.patch is None)
    if no_patch:
        notes.append(f"{no_patch} file(s) have no text diff (binary or too large), not reviewed.")
    return ["", *(f"Note: {note}" for note in notes)] if notes else []


def _one_line(finding: Finding) -> str:
    location = f"{finding.file}:{finding.line}" if finding.line else finding.file
    text = " ".join(f"{finding.problem} Fix: {finding.recommendation}".split())
    return f"**{finding.severity.value}** {finding.category.value} `{location}`: {text}"


def _triage_section(triage: list[TriageDecision]) -> str:
    counts = Counter(VERDICT_LABELS[t.is_true_positive] for t in triage)
    heading = ", ".join(f"{count} {label}" for label, count in counts.items())
    items = [
        f"- **{VERDICT_LABELS[t.is_true_positive]}** `{t.rule_id}` at "
        f"`{t.finding.file}:{t.finding.line}`: {' '.join((t.reason or '').split())}"
        for t in triage
    ]
    return "\n".join(
        [f"<details><summary>Semgrep triage by the LLM: {heading}</summary>", "", *items, "",
         "</details>"]
    )  # fmt: skip


def _escape_mentions(text: str) -> str:
    # A zero-width space after "@" keeps the text readable but stops GitHub's notification.
    return MENTION.sub("@​", text)
