from __future__ import annotations

from app.ai_review_schemas import Category, Finding, ReviewOutcome, Severity, TriageDecision
from app.diff_processor import ProcessedDiffFile, ProcessedPullRequestDiff
from app.review_publisher import MAX_BODY_CHARS, build_review

# New-file lines in the diff: 1 (context), 2 and 3 (added), 4 (context); 21 (context), 22 (added).
PATCH = "@@ -1,3 +1,4 @@\n a\n-b\n+c\n+d\n e\n@@ -20,2 +21,2 @@\n x\n-y\n+z"


def finding(
    line: int | None,
    file: str = "app/a.py",
    category: Category = Category.SECURITY,
    problem: str = "problem",
) -> Finding:
    return Finding(
        severity=Severity.HIGH, category=category, file=file, line=line, problem=problem,
        recommendation="fix it", confidence=0.8,
    )  # fmt: skip


def make_diff(
    files: list[ProcessedDiffFile] | None = None, truncated: bool = False
) -> ProcessedPullRequestDiff:
    files = files or [
        ProcessedDiffFile(
            filename="app/a.py", status="modified", additions=3, deletions=2, changes=5,
            patch=PATCH,
        )
    ]  # fmt: skip
    return ProcessedPullRequestDiff(
        repository_owner="octo", repository_name="demo", pull_request_number=7,
        pull_request_title="t", head_commit_sha="abc123", changed_files=files, max_files=50,
        max_total_diff_size=100_000, total_diff_size=len(PATCH), files_truncated=truncated,
        diff_truncated=truncated, is_empty=False,
    )  # fmt: skip


def test_findings_on_diff_lines_are_inline_and_the_rest_are_in_the_summary() -> None:
    outcome = ReviewOutcome(
        findings=[
            finding(2),
            finding(4, category=Category.BUG),  # context line: still part of the diff
            finding(10),  # between the hunks
            finding(1, file="other.py"),  # file not in the pull request
            finding(None, category=Category.QUALITY),
        ]
    )

    draft = build_review(outcome, make_diff(), "hybrid")

    assert [(c["path"], c["line"], c["side"]) for c in draft.comments] == [
        ("app/a.py", 2, "RIGHT"),
        ("app/a.py", 4, "RIGHT"),
    ]
    assert "**HIGH** · SECURITY · confidence 0.8" in draft.comments[0]["body"]
    assert "**Fix:** fix it" in draft.comments[0]["body"]
    assert draft.summary_findings == 3
    assert "5 findings: 2 as inline comments, 3 listed below" in draft.body
    for location in ("`app/a.py:10`", "`other.py:1`", "`app/a.py`:"):
        assert location in draft.body


def test_inline_false_puts_every_finding_in_the_summary() -> None:
    draft = build_review(ReviewOutcome(findings=[finding(2)]), make_diff(), "hybrid", inline=False)

    assert draft.comments == []
    assert draft.summary_findings == 1
    assert "`app/a.py:2`" in draft.body


def test_no_findings() -> None:
    draft = build_review(ReviewOutcome(findings=[]), make_diff(), "semgrep_only")

    assert draft.comments == []
    assert draft.body.startswith("### AI code review (semgrep_only)")
    assert "No findings." in draft.body


def test_mentions_from_model_output_do_not_notify() -> None:
    outcome = ReviewOutcome(
        findings=[finding(2, problem="ping @octocat"), finding(10, problem="cc @org/team")]
    )

    draft = build_review(outcome, make_diff(), "llm_only")

    assert "@​octocat" in draft.comments[0]["body"]
    assert "@​org/team" in draft.body
    assert "@octocat" not in draft.comments[0]["body"] and "@org" not in draft.body


def test_triage_verdicts_and_reasons_are_listed() -> None:
    triage = [
        TriageDecision(rule_id="rule-a", finding=finding(2), is_true_positive=True,
                       reason="x is user input"),
        TriageDecision(rule_id="rule-b", finding=finding(3), is_true_positive=False,
                       reason="constant\nvalue"),
        TriageDecision(rule_id="rule-c", finding=finding(22), is_true_positive=None, reason=None),
    ]  # fmt: skip

    draft = build_review(ReviewOutcome(findings=[], triage=triage), make_diff(), "hybrid")

    assert "1 confirmed, 1 false positive, 1 no verdict, kept</summary>" in draft.body
    assert "- **false positive** `rule-b` at `app/a.py:3`: constant value" in draft.body
    assert "- **confirmed** `rule-a` at `app/a.py:2`: x is user input" in draft.body


def test_coverage_limits_are_stated() -> None:
    files = make_diff().changed_files + [
        ProcessedDiffFile(
            filename="logo.png", status="added", additions=0, deletions=0, changes=0, patch=None
        )
    ]

    draft = build_review(ReviewOutcome(findings=[]), make_diff(files, truncated=True), "hybrid")

    assert "Only the first 50 changed files were reviewed." in draft.body
    assert "The diff was cut at 100,000 characters" in draft.body
    assert "1 file(s) have no text diff" in draft.body


def test_long_summary_is_truncated_below_github_limit() -> None:
    outcome = ReviewOutcome(findings=[finding(n, file=f"f{n}.py", problem="p" * 500)
                                      for n in range(1, 400)])  # fmt: skip

    draft = build_review(outcome, make_diff(), "hybrid")

    assert len(draft.body) <= MAX_BODY_CHARS + 30
    assert draft.body.endswith("_(summary truncated)_")
