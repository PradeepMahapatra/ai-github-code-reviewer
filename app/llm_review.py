"""LLM review step: processed diff (plus Semgrep candidates in hybrid mode) -> Gemini."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai_review_schemas import (
    CandidateVerdict,
    Finding,
    HybridReviewResult,
    ReviewOutcome,
    ReviewResult,
    TriageDecision,
)
from app.diff_processor import ProcessedDiffFile, ProcessedPullRequestDiff
from app.llm_client import GeminiClient
from app.semgrep_runner import SemgrepCandidate

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent / "prompts"
DEFAULT_MAX_CHUNK_CHARS = 30_000
ResultT = TypeVar("ResultT", bound=BaseModel)


class LLMReviewError(Exception):
    """Raised when the model output stays invalid after one corrective retry."""


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


def chunk_files(
    files: list[ProcessedDiffFile], max_chunk_chars: int
) -> list[list[ProcessedDiffFile]]:
    """Group whole files into chunks whose patches total at most max_chunk_chars."""
    # shortcut: a single patch larger than max_chunk_chars gets its own oversized chunk
    # (DiffProcessor caps the whole diff at 100k chars); split by hunk if that cap grows.
    chunks: list[list[ProcessedDiffFile]] = []
    current: list[ProcessedDiffFile] = []
    current_size = 0
    for file in files:
        if not file.patch:
            continue
        if current and current_size + len(file.patch) > max_chunk_chars:
            chunks.append(current)
            current, current_size = [], 0
        current.append(file)
        current_size += len(file.patch)
    if current:
        chunks.append(current)
    return chunks


def render_chunk(diff: ProcessedPullRequestDiff, files: list[ProcessedDiffFile]) -> str:
    lines = [
        f"Repository: {diff.repository_owner}/{diff.repository_name}",
        f"Pull request #{diff.pull_request_number}: {diff.pull_request_title}",
        "",
    ]
    for file in files:
        note = " (patch truncated)" if file.patch_truncated else ""
        header = f"{file.filename} ({file.status}, +{file.additions} -{file.deletions}){note}"
        lines += [
            f"=== FILE: {header} ===",
            file.patch or "",
            "=== END FILE ===",
            "",
        ]
    return "\n".join(lines)


def review_processed_diff(
    diff: ProcessedPullRequestDiff,
    client: GeminiClient,
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
) -> ReviewResult:
    """Review every chunk of the diff; any chunk failure fails the whole review."""
    system_prompt = load_prompt("review_system.md")
    findings = []
    for files in chunk_files(diff.changed_files, max_chunk_chars):
        result = _generate_validated(
            client, system_prompt, render_chunk(diff, files), ReviewResult
        )
        findings.extend(result.findings)
    return ReviewResult(findings=findings)


def review_with_candidates(
    diff: ProcessedPullRequestDiff,
    client: GeminiClient,
    candidates: list[SemgrepCandidate],
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
) -> ReviewOutcome:
    """Hybrid step: keep Semgrep candidates the LLM confirms, then add the LLM's own findings.

    Confirmed candidates come first, so deduplication prefers them on a tie.
    """
    system_prompt = load_prompt("review_system.md") + "\n" + load_prompt("hybrid_triage.md")
    confirmed: list[Finding] = []
    extra: list[Finding] = []
    triage: list[TriageDecision] = []
    for files in chunk_files(diff.changed_files, max_chunk_chars):
        names = {file.filename for file in files}
        chunk_candidates = {
            index: candidate
            for index, candidate in enumerate(candidates)
            if candidate.finding.file in names
        }
        text = render_chunk(diff, files) + render_candidates(chunk_candidates)
        result = _generate_validated(client, system_prompt, text, HybridReviewResult)
        verdicts = {v.id: v for v in result.triage if v.id in chunk_candidates}
        for index, candidate in chunk_candidates.items():
            verdict = verdicts.get(index)
            triage.append(
                TriageDecision(
                    rule_id=candidate.rule_id,
                    finding=candidate.finding,
                    is_true_positive=verdict.is_true_positive if verdict else None,
                    reason=verdict.reason if verdict else None,
                )
            )
            if verdict is None:
                # Fail open: an untriaged candidate is kept rather than silently lost.
                logger.warning("LLM gave no verdict for %s, keeping it", candidate.rule_id)
                confirmed.append(candidate.finding)
                continue
            logger.info(
                "Semgrep %s at %s:%s marked %s: %s",
                candidate.rule_id,
                candidate.finding.file,
                candidate.finding.line,
                "true positive" if verdict.is_true_positive else "false positive",
                verdict.reason,
            )
            if verdict.is_true_positive:
                confirmed.append(confirmed_finding(candidate, verdict))
        extra.extend(result.findings)
    return ReviewOutcome(findings=confirmed + extra, triage=triage)


# Semgrep's own confidence rates the rule in general; a match the LLM has checked in context
# is confirmed by two independent methods, so it is posted with at least this confidence.
CONFIRMED_MIN_CONFIDENCE = 0.8


def confirmed_finding(candidate: SemgrepCandidate, verdict: CandidateVerdict) -> Finding:
    """The candidate's finding, explained for this code by the LLM's reason and fix."""
    original = candidate.finding
    return original.model_copy(
        update={
            "problem": f"{verdict.reason} (Semgrep rule `{candidate.rule_id}`)",
            "recommendation": verdict.recommendation or original.recommendation,
            "confidence": max(original.confidence, CONFIRMED_MIN_CONFIDENCE),
        }
    )


def render_candidates(candidates: dict[int, SemgrepCandidate]) -> str:
    lines = ["=== SEMGREP CANDIDATES ==="]
    if not candidates:
        lines.append("(none)")
    for index, candidate in candidates.items():
        finding = candidate.finding
        lines += [
            f"[id={index}] {finding.file}:{finding.line}-{candidate.end_line} "
            f"rule={candidate.rule_id} severity={finding.severity.value} "
            f"category={finding.category.value}",
            f"message: {finding.problem}",
            "code:",
            candidate.context,
            "",
        ]
    lines.append("=== END SEMGREP CANDIDATES ===")
    return "\n".join(lines)


def _generate_validated(
    client: GeminiClient, system_prompt: str, user_text: str, result_type: type[ResultT]
) -> ResultT:
    schema = result_type.model_json_schema()
    contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": user_text}]}]
    response = client.generate(system_prompt, contents, schema)
    try:
        return result_type.model_validate_json(response.text)
    except ValidationError as exc:
        logger.warning(
            "Gemini output failed validation (%d errors), retrying once", exc.error_count()
        )
        errors = exc.json(include_url=False, include_input=False)

    contents += [
        response.content,
        {
            "role": "user",
            "parts": [{"text": load_prompt("fix_invalid_output.md").replace("{errors}", errors)}],
        },
    ]
    retry = client.generate(system_prompt, contents, schema)
    try:
        return result_type.model_validate_json(retry.text)
    except ValidationError as exc:
        raise LLMReviewError(
            f"Gemini output invalid after retry ({exc.error_count()} errors)"
        ) from exc
