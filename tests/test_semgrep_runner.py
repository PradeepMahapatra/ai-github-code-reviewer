from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app import semgrep_runner
from app.ai_review_schemas import Category, Severity
from app.semgrep_runner import SemgrepError, run_semgrep

SOURCE = "\n".join(f"line {n}" for n in range(1, 11)) + "\n"


def semgrep_result(root: str, path: str, **extra: object) -> dict[str, object]:
    return {
        "check_id": "python.lang.security.audit.eval-detected",
        "path": f"{root}/{path}",
        "start": {"line": 5, "col": 1, "offset": 0},
        "end": {"line": 6, "col": 1, "offset": 0},
        "extra": {
            "message": "Detected eval() on dynamic input.",
            "severity": "ERROR",
            "metadata": {"category": "security", "confidence": "HIGH"},
            "lines": "requires login",
            **extra,
        },
    }


@pytest.fixture
def fake_semgrep(monkeypatch):
    """Replace the semgrep binary; the test sets calls['results'] or calls['returncode']."""
    calls: dict[str, object] = {"returncode": 0}
    monkeypatch.setattr(semgrep_runner.shutil, "which", lambda _: "/usr/bin/semgrep")

    def fake_run(command, **kwargs):
        root = command[-1]
        calls["command"] = command
        calls["env"] = kwargs["env"]
        calls["cwd"] = kwargs["cwd"]
        calls["files"] = sorted(
            p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_file()
        )
        calls["semgrepignore"] = (Path(root) / ".semgrepignore").read_text()
        results = [semgrep_result(root, path, **extra) for path, extra in calls.get("results", [])]
        return subprocess.CompletedProcess(
            command, calls["returncode"], stdout=json.dumps({"results": results, "errors": []}),
            stderr="boom",
        )

    monkeypatch.setattr(semgrep_runner.subprocess, "run", fake_run)
    return calls


def test_results_map_to_findings_with_context(fake_semgrep, monkeypatch) -> None:
    monkeypatch.setenv("PYTHONPATH", "/app/site-packages")
    fake_semgrep["results"] = [("src/app.py", {}), ("tests/t.py", {"fix": "ast.literal_eval(x)"})]

    candidates = run_semgrep({"src/app.py": SOURCE, "tests/t.py": SOURCE})

    assert fake_semgrep["files"] == [".semgrepignore", "src/app.py", "tests/t.py"]
    assert fake_semgrep["semgrepignore"] == ""
    assert "--metrics=off" in fake_semgrep["command"]
    assert "PYTHONPATH" not in fake_semgrep["env"]
    config = fake_semgrep["command"][fake_semgrep["command"].index("--config") + 1]
    assert config.endswith("semgrep_rules/default.yml")

    first, second = candidates
    assert first.finding.file == "src/app.py"
    assert (first.finding.line, first.end_line) == (5, 6)
    assert first.finding.severity is Severity.HIGH
    assert first.finding.category is Category.SECURITY
    assert first.finding.confidence == 0.9
    assert first.rule_id == "python.lang.security.audit.eval-detected"
    assert first.context.splitlines()[0] == "    2 | line 2"
    assert first.context.splitlines()[-1] == "    9 | line 9"
    assert second.finding.file == "tests/t.py"
    assert "ast.literal_eval(x)" in second.finding.recommendation


def test_local_ruleset_runs_from_its_own_directory(fake_semgrep, tmp_path) -> None:
    rules = tmp_path / "rules.yml"
    rules.write_text("rules: []\n")

    run_semgrep({"a.py": SOURCE}, config=str(rules))
    # Semgrep prefixes rule ids with the ruleset's directory relative to the cwd.
    assert fake_semgrep["cwd"] == rules.resolve().parent

    run_semgrep({"a.py": SOURCE}, config="p/default")
    assert fake_semgrep["cwd"] is None
    assert "p/default" in fake_semgrep["command"]


def test_unknown_metadata_uses_defaults(fake_semgrep) -> None:
    fake_semgrep["results"] = [("a.py", {"severity": "WARNING", "metadata": {}})]

    (candidate,) = run_semgrep({"a.py": SOURCE})

    assert candidate.finding.severity is Severity.MEDIUM
    assert candidate.finding.category is Category.QUALITY
    assert candidate.finding.confidence == 0.5


def test_path_traversal_is_not_written(fake_semgrep) -> None:
    run_semgrep({"../escape.py": "x", "ok.py": "y"})

    assert fake_semgrep["files"] == [".semgrepignore", "ok.py"]


def test_nonzero_exit_raises(fake_semgrep) -> None:
    fake_semgrep["returncode"] = 7

    with pytest.raises(SemgrepError, match="exited with 7"):
        run_semgrep({"a.py": SOURCE})


def test_timeout_raises(monkeypatch) -> None:
    monkeypatch.setattr(semgrep_runner.shutil, "which", lambda _: "/usr/bin/semgrep")

    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(semgrep_runner.subprocess, "run", fake_run)

    with pytest.raises(SemgrepError, match="timed out"):
        run_semgrep({"a.py": SOURCE}, timeout=1)


def test_missing_binary_raises(monkeypatch) -> None:
    monkeypatch.setattr(semgrep_runner.shutil, "which", lambda _: None)

    with pytest.raises(SemgrepError, match="not found"):
        run_semgrep({"a.py": SOURCE})


def test_no_files_skips_semgrep() -> None:
    assert run_semgrep({}) == []
