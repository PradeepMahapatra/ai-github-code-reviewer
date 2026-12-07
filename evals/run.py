"""Offline eval: run semgrep_only, llm_only and hybrid on evals/dataset and score each mode.

Usage: python -m evals.run [--max-calls 18]

Each finished (mode, case) result is cached in evals/cache/, so a run only does what is missing.
Semgrep is local and free: it runs on every missing case. Gemini's free tier allows about 20
requests a day, so the LLM modes send at most --max-calls requests per run and the rest stays
pending for the next run. The matching rules and metrics are explained in evals/README.md.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from app.ai_review_schemas import Category, Finding, ReviewOutcome
from app.config import ReviewMode, Settings, get_settings
from app.diff_processor import ProcessedPullRequestDiff, process_pull_request_diff
from app.llm_client import GeminiClient, LLMClientError, TokenUsage
from app.llm_review import LLMReviewError
from app.review_job import usage_metrics
from app.review_models import ChangedFileReviewInput, PullRequestReviewInput
from app.review_pipeline import run_review
from app.semgrep_runner import DEFAULT_SEMGREP_CONFIG, SemgrepCandidate, SemgrepError, run_semgrep

logger = logging.getLogger("evals.run")

EVALS_DIR = Path(__file__).resolve().parent
DATASET_DIR = EVALS_DIR / "dataset"
CACHE_DIR = EVALS_DIR / "cache"
RESULTS_PATH = EVALS_DIR / "results.md"

MODES: tuple[ReviewMode, ...] = ("semgrep_only", "llm_only", "hybrid")
LINE_TOLERANCE = 3
DEFAULT_MAX_CALLS = 18
MIN_SECONDS_BETWEEN_REQUESTS = 13.0  # the free tier allows about 5 requests a minute
MAX_CONSECUTIVE_FAILURES = 2  # then stop: Gemini is down or the day's quota is used up
LLM_MAX_RETRIES = 1  # every retry spends a request of the daily budget
BUDGET_USED = "this run sent all {} Gemini requests that --max-calls allows"

SemgrepRunner = Callable[[dict[str, str]], list[SemgrepCandidate]]


class Label(BaseModel):
    """One expected finding: an issue seeded in a case."""

    model_config = ConfigDict(frozen=True)

    file: str = Field(min_length=1)
    line: int = Field(gt=0)
    category: Category
    issue: str = Field(min_length=1)


class CaseLabels(BaseModel):
    model_config = ConfigDict(frozen=True)

    title: str = Field(min_length=1)
    expected: list[Label]


@dataclass(frozen=True)
class Case:
    """A dataset case as the pipeline sees it. It also serves its files in place of GitHub."""

    id: str
    diff: ProcessedPullRequestDiff
    files: dict[str, str]  # path -> text at the head commit
    labels: list[Label]

    def get_file_content(self, owner: str, repository: str, path: str, ref: str) -> str | None:
        return self.files.get(path)


class CaseResult(BaseModel):
    """One mode's finished run on one case, cached as evals/cache/<mode>/<key>/<case>.json."""

    model_config = ConfigDict(frozen=True)

    case: str
    mode: ReviewMode
    key: str
    created_at: str
    latency_ms: int = Field(ge=0)
    llm_calls: int = Field(default=0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    thinking_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0)
    # Set when the model's output stayed invalid after its retry. The case then counts as no
    # findings, because the service would have posted nothing.
    error: str | None = None
    outcome: ReviewOutcome


def load_cases(dataset_dir: Path = DATASET_DIR) -> list[Case]:
    """Read labels.json and cases/<id>/{before,after}/ into review-ready cases."""
    labels = TypeAdapter(dict[str, CaseLabels]).validate_json(
        (dataset_dir / "labels.json").read_bytes()
    )
    case_dirs = {path.name for path in (dataset_dir / "cases").iterdir() if path.is_dir()}
    if case_dirs != set(labels):
        raise ValueError(f"labels.json and cases/ differ: {sorted(case_dirs ^ set(labels))}")
    return [_load_case(dataset_dir / "cases" / case_id, entry) for case_id, entry in labels.items()]


def _load_case(case_dir: Path, entry: CaseLabels) -> Case:
    after_dir, before_dir = case_dir / "after", case_dir / "before"
    files: dict[str, str] = {}
    changed: list[ChangedFileReviewInput] = []
    for path in sorted(after_dir.rglob("*")):
        if not path.is_file() or path.name.startswith("."):  # skip .DS_Store and the like
            continue
        name = path.relative_to(after_dir).as_posix()
        before = before_dir / name
        old = before.read_text(encoding="utf-8") if before.is_file() else None
        files[name] = path.read_text(encoding="utf-8")
        patch = make_patch(old, files[name])
        additions = sum(line.startswith("+") for line in patch.splitlines())
        deletions = sum(line.startswith("-") for line in patch.splitlines())
        changed.append(
            ChangedFileReviewInput(
                filename=name, status="added" if old is None else "modified",
                additions=additions, deletions=deletions, changes=additions + deletions,
                patch=patch,
            )
        )  # fmt: skip
    review_input = PullRequestReviewInput(
        # Neutral names: the model sees the title and the files, never the case id or labels.
        repository_owner="acme", repository_name="shop", pull_request_number=1,
        pull_request_title=entry.title, action="opened", head_commit_sha="eval",
        changed_files=changed,
    )  # fmt: skip
    return Case(case_dir.name, process_pull_request_diff(review_input), files, entry.expected)


def make_patch(before: str | None, after: str) -> str:
    """The change as GitHub's `patch` field shows it: hunks with 3 lines of context."""
    lines = difflib.unified_diff((before or "").splitlines(), after.splitlines(), lineterm="", n=3)
    return "\n".join(list(lines)[2:])  # drop the ---/+++ header, which GitHub leaves out


def cache_keys(model: str, rules_path: Path) -> dict[ReviewMode, str]:
    """Each mode's cache folder names what its results depend on: rules, model, or both."""
    rules = "semgrep-" + hashlib.sha256(rules_path.read_bytes()).hexdigest()[:12]
    return {"semgrep_only": rules, "llm_only": model, "hybrid": f"{model}+{rules}"}


def cache_path(cache_dir: Path, mode: ReviewMode, key: str, case_id: str) -> Path:
    return cache_dir / mode / key / f"{case_id}.json"


def load_results(
    cases: list[Case], cache_dir: Path, keys: dict[ReviewMode, str]
) -> dict[ReviewMode, dict[str, CaseResult]]:
    results: dict[ReviewMode, dict[str, CaseResult]] = {mode: {} for mode in MODES}
    for mode in MODES:
        for case in cases:
            path = cache_path(cache_dir, mode, keys[mode], case.id)
            if path.is_file():
                results[mode][case.id] = CaseResult.model_validate_json(path.read_bytes())
    return results


class BudgetExhausted(Exception):
    """This run has sent all the Gemini requests --max-calls allows."""


class BudgetTransport(httpx.BaseTransport):
    """Count every Gemini request against the run's budget, retries included, and pace them."""

    def __init__(
        self,
        max_requests: int,
        inner: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        min_interval: float = MIN_SECONDS_BETWEEN_REQUESTS,
    ) -> None:
        self.max_requests = max_requests
        self.sent = 0
        self.waited = 0.0  # seconds spent pacing; left out of the measured latency
        self._inner = inner or httpx.HTTPTransport()
        self._sleep = sleep
        self._min_interval = min_interval
        self._last_sent: float | None = None

    @property
    def exhausted(self) -> bool:
        return self.sent >= self.max_requests

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.exhausted:
            raise BudgetExhausted(BUDGET_USED.format(self.max_requests))
        if self._last_sent is not None:
            pause = self._min_interval - (time.monotonic() - self._last_sent)
            if pause > 0:
                started = time.monotonic()
                self._sleep(pause)
                self.waited += time.monotonic() - started
        self.sent += 1
        self._last_sent = time.monotonic()
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


@dataclass
class RunStats:
    max_calls: int
    requests: int = 0
    notes: list[str] = field(default_factory=list)  # why a phase stopped before finishing


def run_eval(
    cases: list[Case],
    cache_dir: Path,
    keys: dict[ReviewMode, str],
    settings: Settings,
    max_calls: int,
    semgrep_runner: SemgrepRunner = run_semgrep,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> RunStats:
    """Run every (mode, case) without a cached result: Semgrep first, then the LLM modes."""
    stats = RunStats(max_calls)
    jobs: list[tuple[ReviewMode, Case]] = [("semgrep_only", case) for case in cases]
    if stopped := _run_jobs(jobs, cache_dir, keys, settings, semgrep_runner):
        stats.notes.append(f"semgrep_only stopped: {stopped}")

    # Both LLM modes per case, in a fixed shuffled order: a partial run covers a mix of issue
    # kinds, and each case it finishes joins the all-modes comparison.
    order = sorted(cases, key=lambda case: hashlib.sha256(case.id.encode()).hexdigest())
    jobs = [
        (mode, case)
        for case in order
        for mode in ("llm_only", "hybrid")
        if not cache_path(cache_dir, mode, keys[mode], case.id).is_file()
    ]
    if not jobs:
        return stats
    api_key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
    if not api_key:
        stats.notes.append("LLM modes skipped: GEMINI_API_KEY is not set")
        return stats
    budget = BudgetTransport(max_calls, transport, sleep)
    with GeminiClient(
        api_key, settings.gemini_model, max_retries=LLM_MAX_RETRIES, transport=budget, sleep=sleep
    ) as llm:
        if stopped := _run_jobs(jobs, cache_dir, keys, settings, semgrep_runner, llm, budget):
            stats.notes.append(f"LLM modes stopped: {stopped}")
    stats.requests = budget.sent
    return stats


def _run_jobs(
    jobs: list[tuple[ReviewMode, Case]],
    cache_dir: Path,
    keys: dict[ReviewMode, str],
    settings: Settings,
    semgrep_runner: SemgrepRunner,
    llm: GeminiClient | None = None,
    budget: BudgetTransport | None = None,
) -> str | None:
    """Run and cache each job that has no result yet. Return why it stopped early, if it did."""
    failures = 0
    for mode, case in jobs:
        path = cache_path(cache_dir, mode, keys[mode], case.id)
        if path.is_file():
            continue
        if budget is not None and budget.exhausted:
            return BUDGET_USED.format(budget.max_requests)
        if llm is not None:
            llm.usage = TokenUsage()  # count this case's calls only
        paced = budget.waited if budget else 0.0
        started = time.monotonic()
        error = None
        try:
            outcome = run_review(case.diff, mode, case, llm, semgrep_runner=semgrep_runner)
        except BudgetExhausted as exc:  # mid-case: the case stays pending
            return str(exc)
        except LLMReviewError as exc:
            # The service would post no review, so the case scores as no findings.
            outcome, error = ReviewOutcome(findings=[]), f"LLMReviewError: {exc}"
        except (LLMClientError, SemgrepError) as exc:  # not cached: the case stays pending
            failures += 1
            reason = f"{type(exc).__name__}: {exc}"
            logger.warning("%s on %s failed: %s", mode, case.id, reason)
            if failures >= MAX_CONSECUTIVE_FAILURES:
                return f"{failures} cases failed in a row, the last with {reason}"
            continue
        failures = 0
        seconds = time.monotonic() - started - ((budget.waited if budget else 0.0) - paced)
        result = CaseResult(
            case=case.id, mode=mode, key=keys[mode],
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            latency_ms=max(round(seconds * 1000), 0), error=error, outcome=outcome,
            **usage_metrics(llm, settings),
        )  # fmt: skip
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".tmp")
        partial.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
        partial.replace(path)  # a run killed mid-write leaves no broken cache file
        logger.info("%s %s: %d findings, %.1f s", mode, case.id, len(outcome.findings), seconds)
    return None


def match(findings: list[Finding], labels: list[Label]) -> int:
    """Count true positives: pair findings with labels one to one, closest lines first.

    A pair needs the same file, the same category and lines at most LINE_TOLERANCE apart.
    """
    # shortcut: greedy pairing can miss the largest matching when one finding is near two labels
    # of the same file and category; tests/test_evals.py checks no case has such labels. Use
    # bipartite matching if one ever needs them.
    pairs = sorted(
        (abs(finding.line - label.line), i, j)
        for i, finding in enumerate(findings)
        for j, label in enumerate(labels)
        if finding.line is not None
        and finding.file == label.file
        and finding.category == label.category
        and abs(finding.line - label.line) <= LINE_TOLERANCE
    )
    used_findings: set[int] = set()
    used_labels: set[int] = set()
    for _, i, j in pairs:
        if i not in used_findings and j not in used_labels:
            used_findings.add(i)
            used_labels.add(j)
    return len(used_labels)


@dataclass
class Score:
    """One mode's totals over a set of cases. Ratios come from the summed counts (micro average)."""

    cases: int = 0
    tp: int = 0
    fp: int = 0
    fn: int = 0
    clean: int = 0
    clean_flagged: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0

    def add(self, result: CaseResult, labels: list[Label]) -> None:
        findings = result.outcome.findings
        tp = match(findings, labels)
        self.cases += 1
        self.tp += tp
        self.fp += len(findings) - tp
        self.fn += len(labels) - tp
        if not labels:
            self.clean += 1
            self.clean_flagged += bool(findings)
        self.cost_usd += result.estimated_cost_usd
        self.latency_ms += result.latency_ms

    @property
    def precision(self) -> float | None:
        return _ratio(self.tp, self.tp + self.fp)

    @property
    def recall(self) -> float | None:
        return _ratio(self.tp, self.tp + self.fn)

    @property
    def f1(self) -> float | None:
        # Same as 2PR/(P+R), and also defined when nothing was found.
        return _ratio(2 * self.tp, 2 * self.tp + self.fp + self.fn)


def _ratio(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def score(
    results: dict[str, CaseResult], labels: dict[str, list[Label]], case_ids: Iterable[str]
) -> Score:
    total = Score()
    for case_id in case_ids:
        total.add(results[case_id], labels[case_id])
    return total


TABLE_HEADER = (
    "| Mode | Cases | TP | FP | FN | Precision | Recall | F1 | Clean diffs flagged "
    "| Avg cost (USD) | Avg latency (s) |\n"
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
)


def _row(mode: str, cases: str, s: Score) -> str:
    def ratio(value: float | None) -> str:
        return "n/a" if value is None else f"{value:.2f}"

    cost = f"{s.cost_usd / s.cases:.4f}" if s.cases else "n/a"
    latency = f"{s.latency_ms / s.cases / 1000:.1f}" if s.cases else "n/a"
    return (
        f"| {mode} | {cases} | {s.tp} | {s.fp} | {s.fn} | {ratio(s.precision)} | "
        f"{ratio(s.recall)} | {ratio(s.f1)} | {s.clean_flagged} of {s.clean} | {cost} | {latency} |"
    )


def status_lines(
    cases: list[Case], results: dict[ReviewMode, dict[str, CaseResult]], stats: RunStats
) -> list[str]:
    total = len(cases)
    lines = [f"- {mode}: {total - len(results[mode])} of {total} cases pending" for mode in MODES]
    invalid = {mode: sum(r.error is not None for r in results[mode].values()) for mode in MODES}
    if any(invalid.values()):
        counts = ", ".join(f"{mode} {count}" for mode, count in invalid.items() if count)
        lines.append(f"- Model output invalid after its retry, scored as no findings: {counts}")
    lines.append(f"- Last run: {stats.requests} of {stats.max_calls} Gemini requests used.")
    return lines + [f"- {note}" for note in stats.notes]


def render_report(
    cases: list[Case],
    results: dict[ReviewMode, dict[str, CaseResult]],
    keys: dict[ReviewMode, str],
    model: str,
    stats: RunStats,
) -> str:
    labels = {case.id: case.labels for case in cases}
    total = len(cases)
    seeded = sum(bool(case.labels) for case in cases)
    common = [case.id for case in cases if all(case.id in results[mode] for mode in MODES)]
    lines = [
        "# Eval results",
        "",
        f"Written by `python -m evals.run` on {datetime.now(timezone.utc):%Y-%m-%d}. "
        "How to read it: [README.md](README.md).",
        "",
        f"- Dataset: {total} cases, {seeded} with seeded issues "
        f"({sum(len(case.labels) for case in cases)} labels) and {total - seeded} clean.",
        f"- Semgrep: pinned `p/default` (`{keys['semgrep_only']}`). LLM: `{model}`.",
        "- A finding matches a label when the file and the category are the same and the line is "
        f"within ±{LINE_TOLERANCE}. Each label and each finding is used once.",
        "- Cost: estimated at paid-tier list prices; the free tier costs $0. Latency: time per "
        "case, without the eval's pauses between Gemini requests.",
        "",
        f"## All modes on the same cases ({len(common)} of {total})",
        "",
    ]
    if common:
        lines += [TABLE_HEADER]
        lines += [_row(mode, str(len(common)), score(results[mode], labels, common)) for mode in MODES]
    else:
        lines.append("No case has finished in all three modes yet.")
    lines += ["", "## Each mode on every case it finished", "", TABLE_HEADER]
    lines += [
        _row(mode, f"{len(results[mode])} of {total}", score(results[mode], labels, results[mode]))
        for mode in MODES
    ]
    lines += ["", "## Status", "", *status_lines(cases, results, stats)]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Score the three review modes on evals/dataset.")
    parser.add_argument(
        "--max-calls", type=int, default=DEFAULT_MAX_CALLS,
        help="Gemini requests this run may send, retries included (default: %(default)s)",
    )  # fmt: skip
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    rules = Path(DEFAULT_SEMGREP_CONFIG)
    if not rules.is_file():
        raise SystemExit(f"{rules} is missing: create it as CLAUDE.md (Semgrep ruleset) describes")
    settings = get_settings()
    cases = load_cases()
    keys = cache_keys(settings.gemini_model, rules)
    stats = run_eval(cases, CACHE_DIR, keys, settings, args.max_calls)
    results = load_results(cases, CACHE_DIR, keys)
    report = render_report(cases, results, keys, settings.gemini_model, stats)
    RESULTS_PATH.write_text(report, encoding="utf-8")
    print("\n".join(status_lines(cases, results, stats)))
    print(f"Wrote {RESULTS_PATH.relative_to(EVALS_DIR.parent)}")


if __name__ == "__main__":
    main()
