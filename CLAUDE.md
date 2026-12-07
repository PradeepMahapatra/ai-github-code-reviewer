# AI GitHub Code Reviewer

FastAPI service that receives GitHub `pull_request` webhooks, verifies them, fetches the PR and its
changed files from the GitHub REST API, and bounds the diff for review.

Final goal: a hybrid reviewer. Semgrep finds candidate issues, an LLM filters false positives and
adds its own findings, results are posted as PR review comments, and an eval harness compares
precision/recall of Semgrep-only, LLM-only and hybrid. Dockerized, CI on GitHub Actions, deployed
on AWS. Session plan and status: [PROGRESS.md](PROGRESS.md).

## LLM provider

Google Gemini API, free tier (no billing). Settings: `GEMINI_API_KEY` (`SecretStr`) and
`GEMINI_MODEL` (default `gemini-3.8-flash`).

- Free-tier limits are low (as of 2026-12, about 5 requests/min and 20 requests/day per project;
  the current values are on AI Studio's Rate Limits page). Every LLM call must handle HTTP 429
  (`RESOURCE_EXHAUSTED`) with exponential backoff and a retry cap, and must honor `Retry-After`
  when the response sends it. After the last retry, fail the review cleanly; never crash the webhook.
- Tests must mock the LLM. No test may make a real Gemini API call or need `GEMINI_API_KEY`.

## Architecture

Request flow: `POST /webhook` -> signature check -> event filter -> parse -> GitHub fetch -> response.

| File | Role |
|------|------|
| `app/main.py` | FastAPI app; includes the health and webhook routers |
| `app/routers/health.py` | `GET /health` |
| `app/routers/webhook.py` | `POST /webhook`: verifies `X-Hub-Signature-256`, requires `X-GitHub-Event` and `X-GitHub-Delivery`, handles only `pull_request` with action `opened`/`synchronize`/`reopened`, fetches PR data. Status codes: 401 bad signature, 400 bad headers/payload, 502 GitHub failure |
| `app/webhook_security.py` | `is_valid_signature`: HMAC-SHA256 with `hmac.compare_digest`; fails closed when the secret is unset |
| `app/webhook_events.py` | `parse_pull_request_event`: payload dict -> `PullRequestEvent` |
| `app/github_client.py` | `GitHubApiClient` (sync `httpx`); maps failures to `GitHubClientError` subclasses. `get_file_content` reads a file at a ref (raw media type) |
| `app/review_service.py` | `retrieve_pull_request_review_input`: event + client -> `PullRequestReviewInput` |
| `app/review_models.py` | `ChangedFileReviewInput`, `PullRequestReviewInput` |
| `app/diff_processor.py` | `process_pull_request_diff`: caps files (50) and total patch chars (100,000), sets truncation flags. `added_line_numbers(patch)`: new-file line numbers of added lines. Not yet called by the webhook |
| `app/llm_client.py` | `GeminiClient` (sync `httpx`, REST `generateContent`, structured JSON output). Retries 429/500/503 with backoff (honors `Retry-After`), logs tokens per call, maps failures to `LLMClientError` subclasses |
| `app/llm_review.py` | `review_processed_diff`: packs whole files into chunks (30,000 patch chars), one Gemini call per chunk, validates into `ReviewResult`, retries once with the validation errors, else `LLMReviewError`. Not yet called by the webhook |
| `app/semgrep_runner.py` | `run_semgrep`: writes files to a temp dir, runs `semgrep scan --config semgrep_rules/default.yml --json --metrics=off`, maps results to `SemgrepCandidate` (a `Finding` plus rule id and numbered code context). Raises `SemgrepError` |
| `app/review_pipeline.py` | `run_review(diff, mode, ...) -> ReviewOutcome` (findings plus hybrid `triage` verdicts and reasons): `semgrep_only`, `llm_only` or `hybrid`, then `merge_findings` (same file + category, lines within 3; higher confidence wins). Semgrep matches are kept only if they touch an added line. Not yet called by the webhook |
| `app/prompts/*.md` | Prompt text: `review_system.md` (system instruction), `hybrid_triage.md` (appended in hybrid mode), `fix_invalid_output.md` (`{errors}` placeholder). Edit these to change the prompt |
| `app/ai_review_schemas.py` | `Severity`, `Category`, `Finding`, `ReviewResult`, and for hybrid mode `CandidateVerdict`, `HybridReviewResult`: strict schemas for LLM output. `TriageDecision`, `ReviewOutcome`: pipeline result |
| `app/config.py` | `Settings` (pydantic-settings, reads env and `.env`), cached by `get_settings()`. `REVIEW_MODE`: `semgrep_only`, `llm_only` or `hybrid` (default) |
| `app/github_pr_reviewer.py` | CLI: `python -m app.github_pr_reviewer OWNER REPO PR_NUMBER` |

## Run tests

```bash
source .venv/bin/activate
pip install -r requirements.txt
python -m pytest
```

All tests must pass before every commit.

## Conventions (from the existing code)

- Data passed between layers is a frozen Pydantic model (`ConfigDict(frozen=True)`) with `Field`
  constraints (`min_length=1`, `gt=0`, `ge=0`). LLM output schemas use `extra="forbid", strict=True`.
- Strict schemas reject enum strings from a dict. Parse LLM output with
  `ReviewResult.model_validate_json(raw_text)`, not `model_validate(json.loads(...))`.
- Errors: each module raises its own typed exceptions (see `GitHubClientError`). The router maps
  them to `HTTPException` with a generic `detail`, and logs only the exception type, never secrets or
  tokens.
- External HTTP is injectable for tests: `GitHubApiClient(transport=httpx.MockTransport(...))`,
  `GeminiClient(transport=..., sleep=...)`. Review-step tests use a fake client with a `generate`
  method. Semgrep tests monkeypatch `subprocess.run` and `shutil.which`; pipeline tests pass a
  fake `semgrep_runner`.
  Tests never call the real network.
- Route tests use `fastapi.testclient.TestClient` and `monkeypatch` the router's `get_settings`
  and `GitHubApiClient` with fakes.
- Type hints on every function, Python 3.12+ syntax (`str | None`, `list[...]`).
- Tests live in `tests/test_<module>.py`; pytest functions and `unittest.TestCase` are both used.
- Commit messages: `feat: ...`, `fix: ...`, `docs: ...` (conventional commits, lowercase).

## Rules

- Secrets only via environment variables. `.env` is git-ignored; `.env.example` is committed and
  lists every variable with an empty or dummy value. Add new variables to both `Settings` and
  `.env.example`. Store secrets as `SecretStr`.
- Keep all tests passing. New behavior gets tests in the matching `tests/test_*.py`.
- No new dependency without a stated reason in the commit message. Prefer the standard library and
  the installed packages (`fastapi`, `httpx`, `pydantic`, `pydantic-settings`, `uvicorn`, `pytest`).
- Webhook signature verification must stay ahead of any payload parsing.
- Semgrep is an external CLI on `PATH`, not in `requirements.txt` (its pinned dependencies would
  clash with the app's). Install it with `brew install semgrep` or `pipx install semgrep`. Tests
  must not need it. It runs without the service's `PYTHONPATH`/`PYTHONHOME`, which break it. It
  runs from the ruleset's directory, because Semgrep prefixes local rule ids with the ruleset's path
  relative to the cwd (`Users.<name>.….semgrep_rules.python...` instead of `python...`).

## Semgrep ruleset (pinned)

`semgrep_rules/default.yml` is a local copy of the registry ruleset `p/default`, pinned on
2026-12-07: 1073 rules, verified with Semgrep 1.188.0,
sha256 `43b45d8719a2f40ca83a0b88750ca4bd3583baa9b48380ef9d28d4c51bae966e`.

- It is git-ignored on purpose. The rules are under the Semgrep Rules License v1.0: "You may use the
  rules only for your own internal business purposes. This license does not allow you to distribute
  the rules, or to make them available to others as a service." This repo is public, so never
  commit or publish them.
- To create it on a new machine (this fetches the current registry version, so compare the sha256):
  `curl -sSf https://semgrep.dev/c/p/default -o semgrep_rules/default.yml`.
- Metadata seen in this copy: `category` is `security` for 1044 rules (also compatibility,
  portability, performance, correctness, caching). `confidence` is HIGH/MEDIUM/LOW. Severity is
  ERROR/WARNING/INFO/MEDIUM.
- Update [PROGRESS.md](PROGRESS.md) at the end of each session.
