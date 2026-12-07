from __future__ import annotations

import functools
import itertools
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.ai_review_schemas import Category, Finding, ReviewOutcome, Severity
from app.config import Settings
from app.diff_processor import added_line_numbers
from app.semgrep_runner import SemgrepCandidate
from evals.run import (
    LINE_TOLERANCE,
    MIN_SECONDS_BETWEEN_REQUESTS,
    MODES,
    BudgetExhausted,
    BudgetTransport,
    CaseResult,
    Label,
    Score,
    load_cases,
    load_results,
    make_patch,
    match,
    render_report,
    run_eval,
)

# Words that would tell the model where the seeded issue is.
HINTS = re.compile(r"todo|fixme|vulnerab|insecure|hardcod|inject|unsafe|seeded|leak|off.by", re.I)
KEYS = {"semgrep_only": "rules", "llm_only": "test-model", "hybrid": "test-model+rules"}


def finding(line: int | None, category: Category = Category.SECURITY,
            file: str = "app/a.py") -> Finding:  # fmt: skip
    return Finding(
        severity=Severity.HIGH, category=category, file=file, line=line, problem="p",
        recommendation="r", confidence=0.9,
    )  # fmt: skip


def label(line: int, category: Category = Category.SECURITY, file: str = "app/a.py") -> Label:
    return Label(file=file, line=line, category=category, issue="i")


def result(findings: list[Finding], cost: float = 0.0, latency_ms: int = 0) -> CaseResult:
    return CaseResult(
        case="c", mode="llm_only", key="k", created_at="t", latency_ms=latency_ms,
        estimated_cost_usd=cost, outcome=ReviewOutcome(findings=findings),
    )  # fmt: skip


def test_match_needs_same_file_same_category_and_line_within_tolerance() -> None:
    labels = [label(10)]
    assert match([finding(10 + LINE_TOLERANCE)], labels) == 1
    assert match([finding(10 - LINE_TOLERANCE)], labels) == 1
    assert match([finding(10 + LINE_TOLERANCE + 1)], labels) == 0
    assert match([finding(10, Category.BUG)], labels) == 0
    assert match([finding(10, file="app/b.py")], labels) == 0
    assert match([finding(None)], labels) == 0


def test_match_is_one_to_one() -> None:
    # Two findings near one label: one true positive; the other is a false positive.
    assert match([finding(9), finding(11)], [label(10)]) == 1
    # One finding near two labels finds only one of them.
    assert match([finding(12)], [label(10), label(14)]) == 1
    assert match([finding(16), finding(9)], [label(10), label(14)]) == 2


def test_score_sums_counts_before_computing_ratios() -> None:
    score = Score()
    score.add(result([finding(10), finding(30)], 0.002, 1000), [label(11), label(50)])  # 1 TP 1 FP 1 FN
    score.add(result([finding(5)], 0.004, 3000), [])  # clean case flagged: 1 FP
    score.add(result([]), [])  # clean case, nothing flagged

    assert (score.cases, score.tp, score.fp, score.fn) == (3, 1, 2, 1)
    assert score.precision == pytest.approx(1 / 3)
    assert score.recall == pytest.approx(1 / 2)
    assert score.f1 == pytest.approx(0.4)  # 2PR/(P+R) = 2TP/(2TP+FP+FN) = 2/5
    assert (score.clean, score.clean_flagged) == (2, 1)
    assert (score.cost_usd, score.latency_ms) == (pytest.approx(0.006), 4000)
    assert Score().precision is None and Score().f1 is None


def test_make_patch_matches_github_patch_format() -> None:
    assert make_patch(None, "a\nb\n") == "@@ -0,0 +1,2 @@\n+a\n+b"
    patch = make_patch("a\nb\nc\n", "a\nx\nc\nd\n")
    assert patch == "@@ -1,3 +1,4 @@\n a\n-b\n+x\n c\n+d"
    assert added_line_numbers(patch) == {2, 4}


def test_dataset_cases_are_valid_and_labels_point_at_added_lines() -> None:
    cases = load_cases()
    assert len(cases) >= 40
    assert sum(not case.labels for case in cases) >= 10
    for case in cases:
        assert not HINTS.search(case.diff.pull_request_title), case.id
        for name, text in case.files.items():
            assert not HINTS.search(text), (case.id, name)
            compile(text, name, "exec")
        patches = {file.filename: file.patch for file in case.diff.changed_files}
        for expected in case.labels:
            assert expected.line in added_line_numbers(patches[expected.file]), (case.id, expected)
        # match() is greedy: exact only while no finding can be near two same-kind labels.
        for a, b in itertools.combinations(case.labels, 2):
            if (a.file, a.category) == (b.file, b.category):
                assert abs(a.line - b.line) > 2 * LINE_TOLERANCE, case.id


def test_budget_transport_counts_paces_and_stops() -> None:
    slept: list[float] = []
    budget = BudgetTransport(2, httpx.MockTransport(lambda _: httpx.Response(200)), slept.append)
    with httpx.Client(transport=budget) as client:
        client.get("https://gemini.test/")
        client.get("https://gemini.test/")
        with pytest.raises(BudgetExhausted):
            client.get("https://gemini.test/")
    assert budget.sent == 2
    assert len(slept) == 1 and MIN_SECONDS_BETWEEN_REQUESTS - 1 < slept[0] <= 13.0


# A two-case dataset: a new file with eval() on line 2, and a clean change to an existing file.
DATASET = {
    "cases/seeded/after/app/a.py": "import sys\nprint(eval(sys.argv[1]))\n",
    "cases/clean/before/app/b.py": "def add(a, b):\n    return a + b\n",
    "cases/clean/after/app/b.py": "def add(a: int, b: int) -> int:\n    return a + b\n",
    "labels.json": json.dumps({
        "seeded": {"title": "Add calculator", "expected": [
            {"file": "app/a.py", "line": 2, "category": "SECURITY", "issue": "eval on input"},
        ]},
        "clean": {"title": "Add type hints", "expected": []},
    }),
}  # fmt: skip


def fake_semgrep(files: dict[str, str]) -> list[SemgrepCandidate]:
    return [
        SemgrepCandidate(finding=finding(2), rule_id="eval-detected", end_line=2, context="2 | ...")
        for name in files
        if name == "app/a.py"
    ]


def gemini_reply(result: dict[str, Any], status: int = 200) -> httpx.Response:
    if status != 200:
        return httpx.Response(status, json={"error": {"message": "high demand"}})
    return httpx.Response(200, json={
        "candidates": [{"content": {"role": "model", "parts": [{"text": json.dumps(result)}]},
                        "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200,
                          "thoughtsTokenCount": 300},
    })  # fmt: skip


def correct_review(request: httpx.Request) -> httpx.Response:
    """Find the eval() in llm_only mode; in hybrid mode give no verdict, so Semgrep's is kept."""
    body = json.loads(request.content)
    schema = body["generationConfig"]["responseFormat"]["text"]["schema"]
    if schema["title"] == "HybridReviewResult":
        return gemini_reply({"triage": [], "findings": []})
    text = body["contents"][0]["parts"][0]["text"]
    found = [finding(2).model_dump(mode="json")] if "app/a.py" in text else []
    return gemini_reply({"findings": found})


@pytest.fixture
def run(tmp_path: Path):
    """Return run(max_calls, gemini_handler) -> (stats, results, gemini requests sent)."""
    for name, text in DATASET.items():
        path = tmp_path / "dataset" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    cases = load_cases(tmp_path / "dataset")
    settings = Settings(_env_file=None, gemini_api_key=SecretStr("key"), gemini_model="test-model")
    requests: list[httpx.Request] = []

    def run_once(max_calls: int, handler=correct_review):
        def record(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        stats = run_eval(
            cases, tmp_path / "cache", KEYS, settings, max_calls, semgrep_runner=fake_semgrep,
            transport=httpx.MockTransport(record), sleep=lambda _: None,
        )  # fmt: skip
        results = load_results(cases, tmp_path / "cache", KEYS)
        return stats, results, len(requests)

    run_once.cases = cases
    return run_once


def test_run_eval_caches_results_and_resumes_without_repeating_calls(run) -> None:
    stats, results, sent = run(max_calls=3)
    assert sent == stats.requests == 3
    assert len(results["semgrep_only"]) == 2
    assert len(results["llm_only"]) + len(results["hybrid"]) == 3
    assert "--max-calls" in stats.notes[-1]

    stats, results, sent = run(max_calls=18)
    assert stats.requests == 1 and sent == 4  # only the missing case was sent
    assert all(len(results[mode]) == 2 for mode in MODES)
    llm = results["llm_only"]["seeded"]
    assert llm.llm_calls == 1 and llm.estimated_cost_usd == pytest.approx(0.002625)

    report = render_report(run.cases, results, KEYS, "test-model", stats)
    assert "## All modes on the same cases (2 of 2)" in report
    for mode in MODES:
        assert f"| {mode} | 2 | 1 | 0 | 0 | 1.00 | 1.00 | 1.00 | 0 of 1 |" in report
    assert "- llm_only: 0 of 2 cases pending" in report


def test_run_eval_leaves_failed_cases_pending_and_stops_after_two_in_a_row(run) -> None:
    stats, results, sent = run(18, lambda _: gemini_reply({}, status=503))
    assert sent == 4  # two cases, each tried once and retried once
    assert "2 cases failed in a row" in stats.notes[-1]
    assert results["llm_only"] == {} and results["hybrid"] == {}
    assert len(results["semgrep_only"]) == 2


def test_run_eval_scores_invalid_model_output_as_no_findings(run) -> None:
    stats, results, sent = run(18, lambda _: gemini_reply({"findings": "none"}))
    assert sent == 8  # four jobs, each with one corrective retry
    assert all(r.error and not r.outcome.findings for r in results["llm_only"].values())
    report = render_report(run.cases, results, KEYS, "test-model", stats)
    assert "scored as no findings: llm_only 2, hybrid 2" in report
