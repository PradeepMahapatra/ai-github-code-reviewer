from __future__ import annotations

import json
from typing import Any

import pytest

from app.ai_review_schemas import Severity
from app.diff_processor import ProcessedDiffFile, ProcessedPullRequestDiff
from app.llm_client import GeminiResponse, GeminiTimeoutError
from app.llm_review import LLMReviewError, chunk_files, review_processed_diff

FINDING = {
    "severity": "HIGH",
    "category": "BUG",
    "file": "app/a.py",
    "line": 3,
    "problem": "Division by zero when count is 0.",
    "recommendation": "Guard count == 0.",
    "confidence": 0.9,
}


class FakeGeminiClient:
    def __init__(self, outputs: list[str | Exception]) -> None:
        self.outputs = outputs
        self.calls: list[list[dict[str, Any]]] = []

    def generate(self, system_instruction, contents, response_schema) -> GeminiResponse:
        assert "untrusted" in system_instruction
        assert response_schema["title"] == "ReviewResult"
        self.calls.append(list(contents))
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        return GeminiResponse(
            text=output,
            content={"role": "model", "parts": [{"text": output}]},
            input_tokens=10,
            output_tokens=5,
        )


def make_file(name: str, patch: str | None = "@@ -1 +1,3 @@\n+x = 1") -> ProcessedDiffFile:
    return ProcessedDiffFile(
        filename=name, status="modified", additions=1, deletions=0, changes=1, patch=patch
    )


def make_diff(files: list[ProcessedDiffFile]) -> ProcessedPullRequestDiff:
    return ProcessedPullRequestDiff(
        repository_owner="octo",
        repository_name="demo",
        pull_request_number=42,
        pull_request_title="Add math",
        head_commit_sha="abc123",
        changed_files=files,
        max_files=50,
        max_total_diff_size=100_000,
        total_diff_size=sum(len(f.patch or "") for f in files),
        files_truncated=False,
        diff_truncated=False,
        is_empty=not files,
    )


def result_json(*findings: dict[str, Any]) -> str:
    return json.dumps({"findings": list(findings)})


def test_valid_output_returns_findings() -> None:
    client = FakeGeminiClient([result_json(FINDING)])

    result = review_processed_diff(make_diff([make_file("app/a.py")]), client)

    assert len(result.findings) == 1
    assert result.findings[0].severity is Severity.HIGH
    prompt = client.calls[0][0]["parts"][0]["text"]
    assert "=== FILE: app/a.py (modified, +1 -0) ===" in prompt
    assert "Pull request #42: Add math" in prompt


def test_invalid_output_is_retried_once_with_validation_error() -> None:
    client = FakeGeminiClient(['{"findings": [{"severity": "SEVERE"}]}', result_json(FINDING)])

    result = review_processed_diff(make_diff([make_file("app/a.py")]), client)

    assert len(result.findings) == 1
    retry_contents = client.calls[1]
    assert [turn["role"] for turn in retry_contents] == ["user", "model", "user"]
    assert "SEVERE" in retry_contents[1]["parts"][0]["text"]
    fix_message = retry_contents[2]["parts"][0]["text"]
    assert "did not match the response schema" in fix_message
    assert "severity" in fix_message


def test_invalid_output_twice_raises() -> None:
    client = FakeGeminiClient(["not json", "still not json"])

    with pytest.raises(LLMReviewError):
        review_processed_diff(make_diff([make_file("app/a.py")]), client)

    assert len(client.calls) == 2


def test_large_diff_is_chunked_per_file_and_findings_merged() -> None:
    files = [make_file(f"f{i}.py", "+" + "x" * 99) for i in range(3)]
    client = FakeGeminiClient(
        [result_json({**FINDING, "file": "f0.py"}), result_json({**FINDING, "file": "f2.py"})]
    )

    result = review_processed_diff(make_diff(files), client, max_chunk_chars=250)

    assert len(client.calls) == 2
    first_prompt = client.calls[0][0]["parts"][0]["text"]
    assert "f0.py" in first_prompt and "f1.py" in first_prompt and "f2.py" not in first_prompt
    assert [f.file for f in result.findings] == ["f0.py", "f2.py"]


def test_chunk_files_skips_files_without_patch_and_isolates_oversized_file() -> None:
    files = [
        make_file("binary.png", None),
        make_file("big.py", "x" * 500),
        make_file("small.py", "y"),
    ]

    chunks = chunk_files(files, max_chunk_chars=100)

    assert [[f.filename for f in chunk] for chunk in chunks] == [["big.py"], ["small.py"]]


def test_empty_diff_makes_no_call() -> None:
    client = FakeGeminiClient([])

    result = review_processed_diff(make_diff([make_file("binary.png", None)]), client)

    assert result.findings == []
    assert client.calls == []


def test_client_errors_propagate() -> None:
    client = FakeGeminiClient([GeminiTimeoutError("timed out")])

    with pytest.raises(GeminiTimeoutError):
        review_processed_diff(make_diff([make_file("app/a.py")]), client)
