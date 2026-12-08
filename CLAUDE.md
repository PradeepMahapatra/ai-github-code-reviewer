# AI GitHub Code Reviewer

FastAPI service that receives GitHub `pull_request` webhooks, verifies them, and reviews the PR in
the background: it fetches the changed files, runs Semgrep and/or Gemini, posts one PR review with
inline comments, and records each review's metrics in SQLite.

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

Request flow: `POST /webhook` -> signature check -> event filter -> parse -> claim the commit in
SQLite -> 202. Then, in a background task: GitHub fetch -> diff limits -> review pipeline -> post
one review -> record metrics.

| File | Role |
|------|------|
| `app/main.py` | FastAPI app; includes the health and webhook routers; sets up INFO logging for `app.*` |
| `app/routers/health.py` | `GET /health` |
| `app/routers/webhook.py` | `POST /webhook`: verifies `X-Hub-Signature-256`, requires `X-GitHub-Event` and `X-GitHub-Delivery`, handles only `pull_request` with action `opened`/`synchronize`/`reopened`. Claims (repo, PR, head SHA) in `ReviewStore` and queues `process_review` as a `BackgroundTasks` job. Status codes: 202 queued (body: status, delivery id, review id), 200 ignored or `duplicate`, 401 bad signature, 400 bad headers/payload |
| `app/webhook_security.py` | `is_valid_signature`: HMAC-SHA256 with `hmac.compare_digest`; fails closed when the secret is unset |
| `app/webhook_events.py` | `parse_pull_request_event`: payload dict -> `PullRequestEvent` |
| `app/review_job.py` | `process_review`: the background job. Skips the commit as `superseded` if the PR head moved. Runs the pipeline, posts the review (if GitHub answers 422, retries once with every finding in the body), and stores status and metrics. Never raises. `usage_metrics`: a client's calls, tokens and estimated cost (shared with the eval) |
| `app/review_publisher.py` | `build_review`: `ReviewOutcome` -> `ReviewDraft`. Findings on a diff line become inline comments (`line` + `side: RIGHT`); the rest, plus coverage notes and the triage verdicts, go in the summary body. Escapes `@mentions`, caps the body at 60,000 chars |
| `app/review_store.py` | `ReviewStore` (stdlib `sqlite3`, table `reviews`): `claim` (atomic upsert per repo + PR + head SHA; reclaims failed rows and rows pending over 30 min) and `finish` (status plus `ReviewMetrics`) |
| `app/github_client.py` | `GitHubApiClient` (sync `httpx`); maps failures to `GitHubClientError` subclasses. `get_file_content` reads a file at a ref (raw media type); `create_review` posts one `COMMENT` review. Retries rate limits (`retry-after`, `x-ratelimit-reset`, else 60 s doubling; gives up on waits over 300 s with `GitHubRateLimitError`) and GET 5xx (1, 2, 4 s). A POST is never retried after a 5xx |
| `app/review_service.py` | `retrieve_pull_request_review_input`: event + client -> `PullRequestReviewInput` |
| `app/review_models.py` | `ChangedFileReviewInput`, `PullRequestReviewInput` |
| `app/diff_processor.py` | `process_pull_request_diff`: caps files (50) and total patch chars (100,000), sets truncation flags. `added_line_numbers(patch)`: new-file line numbers of added lines; `commentable_lines(patch)`: added plus context lines, where a review comment can go |
| `app/llm_client.py` | `GeminiClient` (sync `httpx`, REST `generateContent`, structured JSON output). Retries 429/500/503 with backoff (honors `Retry-After`), logs tokens per call and sums them in `usage` (`TokenUsage`), maps failures to `LLMClientError` subclasses |
| `app/llm_review.py` | `review_processed_diff`: packs whole files into chunks (30,000 patch chars), one Gemini call per chunk, validates into `ReviewResult`, retries once with the validation errors, else `LLMReviewError` |
| `app/semgrep_runner.py` | `run_semgrep`: writes files to a temp dir, runs `semgrep scan --config semgrep_rules/default.yml --json --metrics=off`, maps results to `SemgrepCandidate` (a `Finding` plus rule id and numbered code context). Raises `SemgrepError` |
| `app/review_pipeline.py` | `run_review(diff, mode, ...) -> ReviewOutcome` (findings plus hybrid `triage` verdicts and reasons): `semgrep_only`, `llm_only` or `hybrid`, then `merge_findings` (same file + category, lines within 3; higher confidence wins). Semgrep matches are kept only if they touch an added line |
| `app/prompts/*.md` | Prompt text: `review_system.md` (system instruction), `hybrid_triage.md` (appended in hybrid mode), `fix_invalid_output.md` (`{errors}` placeholder). Edit these to change the prompt |
| `app/ai_review_schemas.py` | `Severity`, `Category`, `Finding`, `ReviewResult`, and for hybrid mode `CandidateVerdict`, `HybridReviewResult`: strict schemas for LLM output. `TriageDecision`, `ReviewOutcome`: pipeline result |
| `app/config.py` | `Settings` (pydantic-settings, reads env and `.env`), cached by `get_settings()`. `REVIEW_MODE`: `semgrep_only`, `llm_only` or `hybrid` (default). `DATABASE_PATH` (default `reviews.db`). `GEMINI_INPUT_USD_PER_MTOK`/`GEMINI_OUTPUT_USD_PER_MTOK`: list prices for the cost estimate |
| `app/github_pr_reviewer.py` | CLI: `python -m app.github_pr_reviewer OWNER REPO PR_NUMBER` |
| `evals/run.py` | Offline eval, no GitHub. Builds each case's diff with `difflib` in GitHub's patch format, runs the three modes through `run_review`, caches each (mode, case) result in `evals/cache/<mode>/<key>/` (key: ruleset hash, model, or both), scores findings against labels and writes `evals/results.md`. Gemini requests go through `BudgetTransport`: counted with retries, capped by `--max-calls`, 13 s apart. 2 failed cases in a row stop the LLM modes |
| `evals/dataset/` | 46 cases (`cases/<id>/after/<path>`, plus `before/<path>` for modified files) and `labels.json` (expected file, line, category per case; 10 clean cases). Intentionally vulnerable code |
| `evals/README.md` | Matching rules (same file and category, line within ±3, one to one), metric formulas, limitations |

## Storage

SQLite through the standard library's `sqlite3`: no new dependency and no database server. It suits
one service process, and the claim is a single atomic `INSERT ... ON CONFLICT ... RETURNING`. Each
call opens its own connection, because the webhook and the job run on different threads. The
`reviews` table is both the per-commit cache and the metrics log. Columns:
- status: `pending`, `posted`, `failed`, `superseded`.
- latency, LLM calls, input/output/thinking tokens and the estimated cost.
- counts: findings, inline comments, summary-only findings, Semgrep candidates, rejected candidates.
- the GitHub review id, the error (type plus message of this project's own exceptions), and the
  outcome JSON.

The estimated cost uses paid-tier list prices with thinking tokens billed as output. On the free
tier the real cost is 0. Move to Postgres when the service runs more than one instance, or on
storage that is wiped on redeploy (S7).

## Run tests

```bash
source .venv/bin/activate
pip install -r requirements-dev.txt   # runtime pins + pytest + ruff
ruff check .
python -m pytest
```

All tests and `ruff check .` must pass before every commit; CI runs both.

## GitHub auth

- GitHub App mode when `GITHUB_APP_ID` and `GITHUB_APP_PRIVATE_KEY_PATH` are both set:
  `app/github_app.py` signs an RS256 JWT (9 min) and exchanges it for an installation token
  (1 h, cached per installation, renewed 5 min early). The installation id comes from the webhook.
- Otherwise `GITHUB_TOKEN` (a personal token) is used: fine for local tests, not for other users' repos.
- Private keys (`*.pem`) are git-ignored. In production the key is mounted read-only at
  `/run/secrets/github-app.pem`, owned by the container user (uid 10001), mode 400.

## Deploy (S7)

- `deploy/terraform`: one t3.micro in ap-south-1 (standard CPU credits), Elastic IP, SSH from the
  deployer's IP only. Hostname `<ip-with-dashes>.sslip.io`; Caddy gets the certificate.
- `deploy/deploy.sh <ip>` copies compose, Caddyfile, ruleset, `deploy/.env.production` and
  `deploy/github-app.pem`, then pulls the GHCR image and restarts. The GHCR package must be public.
- Terraform state is local and git-ignored; `terraform destroy` removes everything.

## Docker and CI

- `requirements.txt` holds pinned runtime packages only; `requirements-dev.txt` adds pytest and ruff.
  Bump a pin only after the tests pass with the new version.
- `docker compose up --build` runs the service on port 8000 with `.env`, the review DB in the
  `reviews-data` volume, and `./semgrep_rules` mounted read-only at `/app/semgrep_rules`.
- The image never contains the Semgrep ruleset (license) or `.env`: `.dockerignore` is an allowlist.
  Semgrep 1.188.0 lives in its own venv at `/opt/semgrep`. The container runs as uid 10001.
- `.github/workflows/ci.yml`: lint + tests on every push and PR, then a Docker build. Pushes to
  `main` publish `ghcr.io/pradeepmahapatra/ai-github-code-reviewer:latest` and `:sha-<commit>`.

## Run the eval

```bash
python -m evals.run                 # Semgrep on every case, then at most 18 Gemini requests
python -m evals.run --max-calls 0   # Semgrep only
```

Finished results are cached and reused; run it once a day until nothing is pending. The cache key
does not include the prompts, the pipeline or the cases: after changing one, delete the affected
`evals/cache/<mode>/` folders. Do not tune prompts on this dataset and then report on it.

## Conventions (from the existing code)

- Data passed between layers is a frozen Pydantic model (`ConfigDict(frozen=True)`) with `Field`
  constraints (`min_length=1`, `gt=0`, `ge=0`). LLM output schemas use `extra="forbid", strict=True`.
- Strict schemas reject enum strings from a dict. Parse LLM output with
  `ReviewResult.model_validate_json(raw_text)`, not `model_validate(json.loads(...))`.
- Errors: each module raises its own typed exceptions (see `GitHubClientError`). The router maps
  them to `HTTPException` with a generic `detail`, and logs only the exception type, never secrets or
  tokens. The review job logs and stores the type plus the message for this project's exceptions
  (their messages hold no secrets), and only the type for any other exception.
- External HTTP is injectable for tests: `GitHubApiClient(transport=httpx.MockTransport(...))`,
  `GeminiClient(transport=..., sleep=...)`. Review-step tests use a fake client with a `generate`
  method. Semgrep tests monkeypatch `subprocess.run` and `shutil.which`; pipeline tests pass a
  fake `semgrep_runner`. Review-job tests run the real clients on `httpx.MockTransport`
  (GitHub and Gemini), patch `review_job.run_review` with a fake `semgrep_runner`, and use a
  `tmp_path` database. Pass `sleep=` to both clients so retries do not really wait.
  Eval tests build a two-case dataset in `tmp_path` and call `run_eval` with a fake
  `semgrep_runner` and a Gemini `httpx.MockTransport`. Tests never call the real network.
- Route tests use `fastapi.testclient.TestClient` and `monkeypatch` the router's `get_settings`
  (with a `tmp_path` `database_path`) and `process_review` (records the queued jobs).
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
- `evals/dataset/` is vulnerable on purpose. Exclude it from security scans of this repo (CI in S6),
  and never use its fake secrets anywhere.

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
