"""Run Semgrep on PR files and map its results to review findings."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.ai_review_schemas import Category, Finding, Severity

logger = logging.getLogger(__name__)

# Pinned local copy of p/default; see CLAUDE.md for the date, checksum and download command.
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEMGREP_CONFIG = str(REPO_ROOT / "semgrep_rules" / "default.yml")
DEFAULT_SEMGREP_TIMEOUT_SECONDS = 300
CONTEXT_RADIUS = 3

SEVERITY_MAP = {
    "CRITICAL": Severity.CRITICAL,
    "ERROR": Severity.HIGH,
    "HIGH": Severity.HIGH,
    "WARNING": Severity.MEDIUM,
    "MEDIUM": Severity.MEDIUM,
    "LOW": Severity.LOW,
    "INFO": Severity.INFO,
}
CATEGORY_MAP = {
    "security": Category.SECURITY,
    "correctness": Category.BUG,
    "performance": Category.PERFORMANCE,
    "maintainability": Category.MAINTAINABILITY,
}
CONFIDENCE_MAP = {"HIGH": 0.9, "MEDIUM": 0.6, "LOW": 0.3}


class SemgrepError(Exception):
    """Raised when Semgrep is missing, fails, or returns unreadable output."""


@dataclass(frozen=True)
class SemgrepCandidate:
    finding: Finding
    rule_id: str
    end_line: int
    # Numbered source lines around the match, for the LLM triage prompt.
    context: str


def run_semgrep(
    files: dict[str, str],
    config: str = DEFAULT_SEMGREP_CONFIG,
    timeout: float = DEFAULT_SEMGREP_TIMEOUT_SECONDS,
) -> list[SemgrepCandidate]:
    """Scan {repo path: file text} with Semgrep and return its findings."""
    if not files:
        return []
    if shutil.which("semgrep") is None:
        raise SemgrepError("semgrep executable not found on PATH")

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        # An empty .semgrepignore replaces the default one, which skips tests/ and vendor/.
        (root / ".semgrepignore").write_text("", encoding="utf-8")
        for name, text in files.items():
            target = (root / name).resolve()
            if not target.is_relative_to(root) or target == root:
                logger.warning("Skipping unsafe path from pull request: %r", name)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

        config_file = Path(config).resolve()
        if config_file.is_file():
            # Semgrep prefixes local rule ids with the rule file's directory relative to the cwd.
            # Running from that directory keeps ids equal to the registry's (python.lang....).
            config, cwd = str(config_file), config_file.parent
        else:
            cwd = None  # a registry ruleset such as p/default
        command = [
            "semgrep", "scan", "--config", config, "--json", "--metrics=off",
            "--quiet", "--disable-version-check", str(root),
        ]  # fmt: skip
        # Semgrep is a Python app too: the service's PYTHONPATH would load the wrong packages.
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
        try:
            completed = subprocess.run(
                command, capture_output=True, text=True, timeout=timeout, check=False, env=env,
                cwd=cwd,
            )
        except subprocess.TimeoutExpired as exc:
            raise SemgrepError(f"semgrep timed out after {timeout}s") from exc
        if completed.returncode != 0:
            raise SemgrepError(
                f"semgrep exited with {completed.returncode}: {completed.stderr.strip()[:500]}"
            )
        try:
            payload = json.loads(completed.stdout)
            results = payload["results"]
        except (ValueError, KeyError, TypeError) as exc:
            raise SemgrepError("semgrep returned unreadable JSON") from exc
        if payload.get("errors"):
            logger.warning("semgrep reported %d errors", len(payload["errors"]))

        candidates = []
        for result in results:
            try:
                candidates.append(_to_candidate(result, root, files))
            except (KeyError, TypeError, ValueError) as exc:
                logger.warning("Skipping unreadable semgrep result: %s", type(exc).__name__)
        return candidates


def _to_candidate(
    result: dict[str, Any], root: Path, files: dict[str, str]
) -> SemgrepCandidate:
    name = Path(result["path"]).resolve().relative_to(root).as_posix()
    start, end = int(result["start"]["line"]), int(result["end"]["line"])
    extra = result["extra"]
    metadata = extra.get("metadata") or {}
    rule_id = str(result["check_id"])
    category = metadata.get("category")
    confidence = metadata.get("confidence")
    finding = Finding(
        severity=SEVERITY_MAP.get(str(extra.get("severity")).upper(), Severity.MEDIUM),
        category=CATEGORY_MAP.get(str(category).lower(), Category.QUALITY),
        file=name,
        line=start,
        problem=str(extra.get("message") or "").strip() or f"Semgrep rule {rule_id} matched.",
        recommendation=(
            f"Apply the suggested fix: {extra['fix']}"
            if extra.get("fix")
            else f"See Semgrep rule {rule_id}."
        ),
        confidence=CONFIDENCE_MAP.get(str(confidence).upper(), 0.5),
    )
    return SemgrepCandidate(
        finding=finding,
        rule_id=rule_id,
        end_line=end,
        context=_numbered_context(files[name], start, end),
    )


def _numbered_context(text: str, start: int, end: int) -> str:
    lines = text.splitlines()
    first = max(start - CONTEXT_RADIUS, 1)
    last = min(end + CONTEXT_RADIUS, len(lines))
    return "\n".join(f"{number:>5} | {lines[number - 1]}" for number in range(first, last + 1))
