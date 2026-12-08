from __future__ import annotations

import json
from typing import Any

import pytest

from app.ai_review_schemas import Category, Finding, Severity
from app.diff_processor import ProcessedDiffFile, ProcessedPullRequestDiff
from app.llm_client import GeminiResponse
from app.review_pipeline import merge_findings, run_review
from app.semgrep_runner import SemgrepCandidate

# Adds new lines 2 and 3 of app/a.py; line 10 is unchanged.
PATCH = "@@ -1,2 +1,4 @@\n keep\n+eval(x)\n+y = 1\n keep"


def finding(
    line: int | None = 2,
    category: Category = Category.SECURITY,
    file: str = "app/a.py",
    confidence: float = 0.5,
    problem: str = "problem",
) -> Finding:
    return Finding(
        severity=Severity.HIGH,
        category=category,
        file=file,
        line=line,
        problem=problem,
        recommendation="fix it",
        confidence=confidence,
    )


def candidate(line: int, rule_id: str = "eval-detected") -> SemgrepCandidate:
    return SemgrepCandidate(
        finding=finding(line, problem=f"semgrep {rule_id}"),
        rule_id=rule_id,
        end_line=line,
        context=f"{line:>5} | eval(x)",
    )


def make_diff() -> ProcessedPullRequestDiff:
    files = [
        ProcessedDiffFile(
            filename="app/a.py", status="modified", additions=2, deletions=0, changes=2,
            patch=PATCH,
        ),
        ProcessedDiffFile(
            filename="old.py", status="removed", additions=0, deletions=3, changes=3,
            patch="@@ -1,3 +0,0 @@\n-a\n-b\n-c",
        ),
    ]  # fmt: skip
    return ProcessedPullRequestDiff(
        repository_owner="octo",
        repository_name="demo",
        pull_request_number=42,
        pull_request_title="Add eval",
        head_commit_sha="abc123",
        changed_files=files,
        max_files=50,
        max_total_diff_size=100_000,
        total_diff_size=len(PATCH),
        files_truncated=False,
        diff_truncated=False,
        is_empty=False,
    )


class FakeGitHub:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []

    def get_file_content(self, owner: str, repository: str, path: str, ref: str) -> str:
        self.calls.append((owner, repository, path, ref))
        return "keep\neval(x)\ny = 1\nkeep\n"


class FakeSemgrep:
    def __init__(self, candidates: list[SemgrepCandidate]) -> None:
        self.candidates = candidates
        self.files: dict[str, str] | None = None

    def __call__(self, files: dict[str, str]) -> list[SemgrepCandidate]:
        self.files = files
        return self.candidates


class FakeGemini:
    def __init__(self, outputs: list[dict[str, Any]]) -> None:
        self.outputs = outputs
        self.calls: list[dict[str, Any]] = []

    def generate(self, system_instruction, contents, response_schema) -> GeminiResponse:
        self.calls.append(
            {"system": system_instruction, "text": contents[0]["parts"][0]["text"],
             "schema": response_schema["title"]}
        )  # fmt: skip
        text = json.dumps(self.outputs.pop(0))
        return GeminiResponse(
            text=text, content={"role": "model", "parts": [{"text": text}]},
            input_tokens=1, output_tokens=1,
        )  # fmt: skip


def as_json(f: Finding) -> dict[str, Any]:
    return f.model_dump(mode="json")


# --- merge_findings ---


def test_merge_drops_nearby_same_category_and_keeps_higher_confidence() -> None:
    low = finding(10, confidence=0.4, problem="low")
    high = finding(12, confidence=0.8, problem="high")

    assert [f.problem for f in merge_findings([low, high])] == ["high"]


def test_merge_keeps_first_on_confidence_tie() -> None:
    first, second = finding(10, problem="first"), finding(11, problem="second")

    assert [f.problem for f in merge_findings([first, second])] == ["first"]


@pytest.mark.parametrize(
    "other",
    [
        finding(14),  # 4 lines away, beyond the window of 3
        finding(10, category=Category.BUG),
        finding(10, file="app/b.py"),
        finding(None),
    ],
)
def test_merge_keeps_distinct_findings(other: Finding) -> None:
    assert len(merge_findings([finding(10), other])) == 2


def test_merge_treats_two_lineless_findings_as_duplicates() -> None:
    assert len(merge_findings([finding(None), finding(None)])) == 1


# --- modes ---


def test_semgrep_only_scans_head_files_and_keeps_added_lines_only() -> None:
    github = FakeGitHub()
    semgrep = FakeSemgrep([candidate(2), candidate(3, "other-rule"), candidate(10, "unchanged")])

    result = run_review(make_diff(), "semgrep_only", github, semgrep_runner=semgrep)

    assert github.calls == [("octo", "demo", "app/a.py", "abc123")]
    assert list(semgrep.files) == ["app/a.py"]
    # Lines 2 and 3 are within the dedupe window and share file + category.
    assert [f.line for f in result.findings] == [2]
    assert result.triage == []


def test_llm_only_skips_semgrep_and_github() -> None:
    github = FakeGitHub()
    semgrep = FakeSemgrep([candidate(2)])
    gemini = FakeGemini([{"findings": [as_json(finding(3, Category.BUG))]}])

    result = run_review(make_diff(), "llm_only", github, gemini, semgrep_runner=semgrep)

    assert github.calls == [] and semgrep.files is None
    assert gemini.calls[0]["schema"] == "ReviewResult"
    assert [f.category for f in result.findings] == [Category.BUG]


def test_hybrid_filters_false_positives_adds_llm_findings_and_dedupes() -> None:
    semgrep = FakeSemgrep(
        [candidate(2, "true-hit"), candidate(3, "false-hit"), candidate(10, "unchanged")]
    )
    duplicate_of_true_hit = finding(2, confidence=0.3, problem="llm restates eval")
    new_bug = finding(3, Category.BUG, problem="llm-only bug")
    gemini = FakeGemini(
        [
            {
                "triage": [
                    {"id": 0, "is_true_positive": True, "reason": "x is user input",
                     "recommendation": "use ast.literal_eval"},
                    {"id": 1, "is_true_positive": False, "reason": "constant value"},
                ],
                "findings": [as_json(duplicate_of_true_hit), as_json(new_bug)],
            }
        ]
    )

    result = run_review(make_diff(), "hybrid", FakeGitHub(), gemini, semgrep_runner=semgrep)

    call = gemini.calls[0]
    assert call["schema"] == "HybridReviewResult"
    assert "Semgrep candidates" in call["system"]
    assert "[id=0] app/a.py:2-2 rule=true-hit" in call["text"]
    assert "    2 | eval(x)" in call["text"]
    assert "false-hit" in call["text"] and "unchanged" not in call["text"]
    assert [f.problem for f in result.findings] == [
        "x is user input (Semgrep rule `true-hit`)",
        "llm-only bug",
    ]
    # The confirmed candidate carries the LLM's fix and at least the confirmed confidence.
    assert result.findings[0].recommendation == "use ast.literal_eval"
    assert result.findings[0].confidence == 0.8
    # Triage keeps Semgrep's original finding for the summary and for evals.
    assert result.triage[0].finding.problem == "semgrep true-hit"
    assert [(t.rule_id, t.is_true_positive, t.reason) for t in result.triage] == [
        ("true-hit", True, "x is user input"),
        ("false-hit", False, "constant value"),
    ]
    assert result.triage[1].finding.line == 3


def test_hybrid_keeps_candidate_without_verdict() -> None:
    semgrep = FakeSemgrep([candidate(2)])
    gemini = FakeGemini([{"triage": [], "findings": []}])

    result = run_review(make_diff(), "hybrid", FakeGitHub(), gemini, semgrep_runner=semgrep)

    assert [f.problem for f in result.findings] == ["semgrep eval-detected"]
    assert [(t.is_true_positive, t.reason) for t in result.triage] == [(None, None)]


def test_hybrid_confirmed_without_recommendation_keeps_rule_fix_and_higher_confidence() -> None:
    confident = SemgrepCandidate(
        finding=finding(2, confidence=0.9, problem="semgrep eval-detected"),
        rule_id="eval-detected",
        end_line=2,
        context="    2 | eval(x)",
    )
    semgrep = FakeSemgrep([confident])
    gemini = FakeGemini(
        [{"triage": [{"id": 0, "is_true_positive": True, "reason": "x is user input"}],
          "findings": []}]
    )

    result = run_review(make_diff(), "hybrid", FakeGitHub(), gemini, semgrep_runner=semgrep)

    assert result.findings[0].recommendation == "fix it"
    assert result.findings[0].confidence == 0.9


@pytest.mark.parametrize("mode", ["llm_only", "hybrid"])
def test_llm_modes_require_client(mode: str) -> None:
    with pytest.raises(ValueError, match="needs an LLM client"):
        run_review(make_diff(), mode, FakeGitHub(), semgrep_runner=FakeSemgrep([]))
