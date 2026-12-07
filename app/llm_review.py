"""LLM review step: processed diff -> Gemini -> validated ReviewResult."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.ai_review_schemas import ReviewResult
from app.diff_processor import ProcessedDiffFile, ProcessedPullRequestDiff
from app.llm_client import GeminiClient

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).parent / "prompts"
DEFAULT_MAX_CHUNK_CHARS = 30_000
RESPONSE_SCHEMA = ReviewResult.model_json_schema()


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
        result = _review_chunk(client, system_prompt, render_chunk(diff, files))
        findings.extend(result.findings)
    return ReviewResult(findings=findings)


def _review_chunk(client: GeminiClient, system_prompt: str, chunk_text: str) -> ReviewResult:
    contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": chunk_text}]}]
    response = client.generate(system_prompt, contents, RESPONSE_SCHEMA)
    try:
        return ReviewResult.model_validate_json(response.text)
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
    retry = client.generate(system_prompt, contents, RESPONSE_SCHEMA)
    try:
        return ReviewResult.model_validate_json(retry.text)
    except ValidationError as exc:
        raise LLMReviewError(
            f"Gemini output invalid after retry ({exc.error_count()} errors)"
        ) from exc
