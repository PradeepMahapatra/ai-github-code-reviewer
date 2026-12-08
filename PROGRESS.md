# Progress

## Sessions

- [x] S1 Foundation: webhook receiver, HMAC-SHA256 verification, GitHub REST fetch, diff limits,
      review schemas, CLAUDE.md, this file
- [x] S2 LLM review engine
- [x] S3 Semgrep hybrid
- [x] S4 GitHub posting + async + caching
- [x] S5 eval harness (llm_only and hybrid results still pending: Gemini answered 503)
- [x] S6 Docker + CI (image build not yet run locally: no Docker in the build environment)
- [ ] S7 AWS deploy + README (deploy files and GitHub App auth done; waiting for AWS account verification)

## S7 part 1: deploy files + GitHub App auth (2026-12-08)

- `deploy/`: Terraform (t3.micro, EIP, SG, cloud-init with Docker + 2 GB swap), Caddy + prod compose,
  `deploy.sh`. Not applied yet: the AWS account is still being verified (CloudShell and EC2 refuse).
- GitHub App auth: `app/github_app.py` (JWT -> installation token, cached), `installation_id` parsed
  from webhooks, `review_job.github_token` picks App mode or the personal token.
  New dependency: `pyjwt[crypto]` (RS256 signing). Tests: 145 passed (9 new in test_github_app.py).
- To do: create the GitHub App (webhook URL = terraform `webhook_url` output, permissions Pull requests
  read/write + Contents read, event Pull request), `terraform apply`, `deploy.sh`, README rewrite.

## Live test + hybrid comment fix (2026-12-08)

Live test on `PradeepMahapatra/ai-review-playground` PR #1 (Cloudflare quick tunnel, local uvicorn):
- Webhook ping reached the server and passed the signature check (`{"status":"ignored","event":"ping"}`).
- `semgrep_only`: review posted with 2 inline comments on the right lines (SECRET_KEY line 7, f-string
  SQL line 14). First real run of GitHub posting.
- `hybrid` (real Gemini, gemini-3.5-flash-lite): review posted; triage "4 confirmed, 2 false positive".

Problem found: confirmed Semgrep matches were posted with Semgrep's generic text. On a Flask/sqlite3
file the SQL comment said "use Django QuerySets", with confidence 0.3 on a HIGH secret.

Fix:
- `CandidateVerdict.recommendation` (optional): the LLM's fix for this code. The triage prompt asks
  for a reason written as the reviewer's problem statement plus a fix in the code's own libraries.
- `llm_review.confirmed_finding`: a confirmed match is posted with the LLM's reason (naming the
  Semgrep rule), its recommendation (rule advice as fallback), and confidence of at least 0.8.
  `TriageDecision.finding` keeps Semgrep's original finding.
- Tests: 136 passed. The hybrid eval cache was deleted because the prompt changed; rerun
  `python -m evals.run --max-calls 50`. Matching uses file/category/line, so the numbers should move
  only if the new prompt changes which matches the LLM confirms.

## S6 log (2026-12-07)

Tests: 135 passed on Linux, Python 3.13. `ruff check .` passes.

Done:
- `requirements.txt` now pins runtime packages only (fastapi 0.165.2, httpx 0.29.0, pydantic 2.14.4,
  pydantic-settings 2.16.4, uvicorn 0.56.0). `requirements-dev.txt` adds pytest 9.2.0 and ruff 0.14.5.
  This fixes "pytest ships as a runtime dependency" from the S1 notes.
- `ruff.toml`: line length 100, excludes `evals/dataset/` (seeded bugs on purpose). Removed one unused
  import in `tests/test_evals.py`.
- `Dockerfile`: two stages on `python:3.13-slim`. The app and Semgrep 1.188.0 get separate venvs.
  Runs as uid 10001, `DATABASE_PATH=/data/reviews.db`, HEALTHCHECK on `/health` using the stdlib.
- `.dockerignore` is an allowlist (`app/`, `requirements.txt`), so `.env`, the licensed Semgrep rules,
  evals and `.venv` never enter the image.
- `docker-compose.yml`: one service; `.env` via `env_file`, SQLite in the `reviews-data` volume, and
  `./semgrep_rules` mounted read-only. SQLite needs no separate database container.
- `.github/workflows/ci.yml`: ruff + pytest on push/PR, then a Docker build; pushes to `main` publish
  to GHCR (lowercase name; `packages: write` only in that job). README has the CI badge.

Not verified yet:
- The image has not been built: no Docker here. Run `docker compose up --build` and
  `curl localhost:8000/health` on a machine with Docker Desktop.
- CI has not run: nothing is pushed. The first push to `main` runs it and creates the GHCR package,
  which starts private; S7 must log in to GHCR on the server or make the package public.
- In CI, Semgrep is not installed and the tests do not need it. Inside the container, Semgrep needs
  the mounted ruleset; without it a review in `semgrep_only`/`hybrid` mode fails with a SemgrepError.

## S5 log (2026-12-07)

Tests: 135 passed (126 + 9 new). The tests mock Semgrep and Gemini; the eval run below used real
Semgrep and the real Gemini API.

Done:
- `evals/dataset/`: 46 small Python pull requests written for this project (with Claude Code), not
  taken from real ones.
  - 36 cases have seeded issues, with 37 labels: 18 SECURITY, 15 BUG and 4 PERFORMANCE.
  - 10 cases are clean near twins of seeded ones.
  - 26 files are new and 20 are modified (before/after pairs).
  - A test checks that titles and code carry no hint words and that each label is on an added line.
- `evals/run.py`, run with `python -m evals.run [--max-calls 18]`:
  - It builds GitHub-format patches with `difflib` and runs the service's own `run_review` in each
    mode.
  - It caches each (mode, case) result in `evals/cache/<mode>/<key>/`. The key is the ruleset hash,
    the model, or both. Runs resume across days and never repeat a finished call.
  - `BudgetTransport` counts every Gemini request against `--max-calls`, retries included, and
    spaces requests 13 s apart. The LLM modes stop after 2 failed cases in a row.
  - Matching: same file, same category, line within ±3, one to one. Precision, recall and F1 are
    micro-averaged. Also reported: clean diffs flagged, average cost and average latency.
  - `results.md` has two tables. One covers only the cases every mode finished (the fair
    comparison). The other covers each mode on every case it finished, with pending counts.
- `evals/README.md` explains the matching rules and formulas in plain words, with a worked example
  and the limitations.
- `review_job._usage` is now the public `usage_metrics`, so the eval estimates cost with the
  service's formula.

Results of the one run, with the prompts unchanged:

| Mode | Cases | TP | FP | FN | Precision | Recall | F1 | Clean diffs flagged | Avg latency |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| semgrep_only | 46 of 46 | 11 | 0 | 26 | 1.00 | 0.30 | 0.46 | 0 of 10 | 9.2 s |
| llm_only | 0 of 46 | | | | | | | | |
| hybrid | 0 of 46 | | | | | | | | |

- Semgrep found 11 of the 18 security issues and none of the 15 bugs or 4 performance issues. It
  reported nothing else: no false positive, and no clean case flagged.
- Its misses: an API key and a database password that match no provider pattern, `os.system` with
  a filename, path traversal, `random` for reset codes, a route without login, and an open
  redirect.
- Its latency is mostly Semgrep's start-up with 1073 rules: 8.8 to 10.8 s per case.
- The LLM modes have no results. The run's 4 Gemini requests all got 503 ("high demand"), so the
  breaker stopped after 2 cases with 14 requests unused. All 20 real requests to `gemini-3.8-flash`
  today got 503.

To continue: run `python -m evals.run` once a day. The LLM modes need about 92 requests (46 cases ×
2 modes, 1 request each), so about 6 days at 18 a day once Gemini answers.

Notes for next sessions:
- S6: CI security scans (Semgrep, CodeQL) must exclude `evals/dataset/`, which is vulnerable on
  purpose. The eval needs the ruleset and a Gemini key, so it is not a CI step; the tests cover the
  harness.
- If `gemini-3.8-flash` keeps answering 503 for days, set `GEMINI_MODEL` to another model. The
  cache is keyed by model, so results of two models never mix.
- `results.md` has no per-category recall and no per-case table. The cache files hold the data
  for both.
- Not used: the S4 `outcome_json` of real reviews, because no real review has been posted yet.

## S4 log (2026-12-07)

Tests: 126 passed (was 99). GitHub and Gemini are mocked with `httpx.MockTransport`. The real
server was also smoke-tested with a signed webhook and no GitHub token: it returned 202 in 55 ms,
then the job failed cleanly and recorded `MissingGitHubTokenError`. A redelivery claimed the commit
again.

Done:
- Posting: one `COMMENT` review per commit, with `commit_id` = the reviewed head SHA.
  - A finding becomes an inline comment when its line is an added or context line in its file's
    patch (`commentable_lines`). The comment uses `line` + `side: RIGHT`, so GitHub places it; no
    `position` counting through hunk headers and `\ No newline` markers.
  - Every other finding goes in the summary body: line between hunks, file not in the PR, no line.
  - The body also holds coverage notes (file cap, diff cut, files without a patch) and the hybrid
    triage verdicts with reasons, in a `<details>` block.
  - If GitHub still answers 422, the job posts once more with every finding in the body.
  - `@mentions` in model output are neutralized, so they don't notify anyone.
- Async: the webhook verifies, parses, claims the commit, queues `process_review` with
  `BackgroundTasks` and returns 202 with only ids. It no longer echoes patches into GitHub's
  delivery log. The job re-fetches the PR and marks the commit `superseded` if the head moved.
- Cache: the `reviews` table is unique on (repository, PR, head SHA). A redelivery, or a reopen with
  no new commits, gets 200 `duplicate`. A failed review, or one pending for over 30 min (its worker
  died), is claimed again.
- Metrics, stored per review in SQLite:
  - latency, LLM calls, and input/output/thinking tokens;
  - the estimated cost at paid list price, with thinking billed as output;
  - findings, inline comments, summary-only findings, and Semgrep candidates and rejections;
  - the GitHub review id, the error, and the outcome JSON.
- Why SQLite and not Postgres: it is in the standard library, needs no server, and the claim is one
  atomic upsert. This is one process. Move to Postgres when several instances run (S7).
- Rate limits:
  - A GitHub 403/429 rate limit waits for `retry-after`, else `x-ratelimit-reset`, else 60 s
    doubling. A wait over 300 s raises `GitHubRateLimitError`.
  - A GET 5xx retries after 1, 2 and 4 s.
  - A POST is never retried after a 5xx, because it may have been applied.
  - Network errors are not retried; a redelivery retries the whole review.
- `get_changed_files` no longer re-checks the repository: one GitHub call fewer per review.
- `app/main.py` enables INFO logs for `app.*`, so uvicorn shows the job's result lines.

Decided: when Gemini fails (for example 503 after its retries), the review fails and nothing is
posted. The row says why, and a redelivery or the next push retries. No Semgrep-only fallback is
posted.

Gemini is still not verified live. Today 16 real requests to `gemini-3.8-flash` all got 503 ("high
demand"). One was a plain prompt with no schema, so the cause is the model's capacity, not our
request format.

This closes these S1 notes: DiffProcessor wired in, blocking calls off the event loop, no patch
echo, deduplication, and rate limits told apart. Still open from S1: `get_pull_request` still
checks the repository (one extra call, for the clear `RepositoryNotFoundError`). Also open: the
CLI's `GITHUB_TOKEN` fallback, and files without a patch still take one of the 50 file slots.

Notes for next sessions:
- S5: `outcome_json` keeps the findings and triage of every real review, usable as eval data.
- S6/S7: `reviews.db` must sit on storage that survives redeploys. A task lost on restart is only
  reclaimed by a redelivery after 30 min. For several instances, use Postgres and a queue (e.g. SQS).
- The review is posted as the token's owner. With a personal token on your own PR, it appears as
  your own comment review.
- Price defaults are 2026 list prices. Set `GEMINI_*_USD_PER_MTOK` to 1.50 / 7.50 on 2027-01-01.
- The merge tie-break note from the verification pass is still open.

## Verified against real tools (2026-12-07, before S4)

Tests: 99 passed (98 + 1 new). The S1–S3 branches were fast-forwarded into `main`. Work now
happens on `main`, one commit per session. This closes the first three S3 notes below.

Semgrep 1.188.0 (Homebrew) with the pinned ruleset, on a sample Flask file. The sample has a
hardcoded `SECRET_KEY` (line 6) and an f-string SQL query built from `request.args` (line 14).
- 6 results, 0 errors. `extra.severity`, `extra.metadata.category` and
  `extra.metadata.confidence` exist in real output, so the S3 mapping is unchanged. All 6 have
  category `security`, confidence LOW or MEDIUM, and severity ERROR or WARNING.
- `extra.lines` and `extra.fingerprint` are `"requires login"` without a Semgrep account. The code
  does not read them: it builds the context from the file text.
- Without the empty `.semgrepignore`, Semgrep skips `tests/` and `vendor/`. With it, both are
  scanned.
- `semgrep_only` returns 2 findings: the secret (HIGH, line 6) and one SQL injection (MEDIUM,
  line 11). The 4 matches on line 14 were merged into the line-11 one.

Fixed:
- Semgrep crashed when the service ran with `PYTHONPATH` set (`No module named
  'pydantic_core._pydantic_core'`): Semgrep's own Python loaded the service's packages.
  `run_semgrep` now drops `PYTHONPATH` and `PYTHONHOME` from Semgrep's environment.
- With a local ruleset, Semgrep prefixes rule ids with the ruleset's path relative to the cwd, for
  example `Users.<name>.Desktop.….semgrep_rules.python...`. That would put a local path into PR
  comments and make ids differ between machines. `run_semgrep` now runs from the ruleset's
  directory, so ids match the registry's.
- Hybrid triage is returned, not only logged. `run_review` returns `ReviewOutcome(findings,
  triage)`. Each `TriageDecision` holds the rule id, the Semgrep finding, `is_true_positive` and
  `reason`. Both are None when the LLM gave no verdict, and the candidate is then kept.

Pinned ruleset: `semgrep_rules/default.yml`. The date, sha256 and download command are in
CLAUDE.md. It is git-ignored: the Semgrep Rules License forbids distributing the rules, and this
repo is public.

Gemini is NOT verified yet. `GEMINI_API_KEY` loads from `.env`: it is present in `Settings` and not
set in the shell, and it was never printed. The hybrid call on the sample got HTTP 503 ("This model
is currently experiencing high demand") on all 13 attempts. There were 3 runs, with waits of 90 s
and 5 min between them. Backoff and retries worked as designed. No auth or request error came
back, but no model output was parsed.

Notes for next sessions:
- Before S4 relies on it: run one real hybrid call and check that the output parses.
- S4: a 503 can last for many minutes, so a review that needs Gemini can fail for a long time.
  Decide whether to post the `semgrep_only` result, retry later, or both.
- S4/S5: `merge_findings` keeps the earlier finding on a confidence tie. On the sample, it kept the
  Django rule (MEDIUM, line 11, Django advice) over the Flask rule (HIGH, line 14, the line with
  the bug).
- S6: CI and the Docker image must download the ruleset at build time and check its sha256, or use
  a ruleset whose license allows redistribution. Tests do not need it.

## S3 log (2026-12-07)

Tests: 98 passed (74 + 24 new). Semgrep and Gemini are mocked; neither ran for real.

Done:
- `GitHubApiClient.get_file_content` fetches each changed file at the PR head SHA. It returns None
  for 404 and non-UTF-8 files.
- `app/semgrep_runner.py` writes the files to a temp dir and runs `p/default` there. An empty
  `.semgrepignore` stops Semgrep's default skip of `tests/` and `vendor/`. Unsafe paths (`..`) are
  not written. Results map to `Finding`:
  - severity: ERROR -> HIGH, WARNING -> MEDIUM, INFO -> INFO.
  - category: from `metadata.category` (security, correctness, performance, maintainability), else
    QUALITY.
  - confidence: from `metadata.confidence` (HIGH 0.9, MEDIUM 0.6, LOW 0.3), else 0.5.
- Matches are kept only if they touch a line the PR adds (`added_line_numbers`). Otherwise Semgrep
  would report every old issue in a touched file.
- Hybrid: one Gemini call per chunk, with the diff plus that chunk's candidates and 3 lines of code
  context. The output is `HybridReviewResult`: a true/false verdict with a reason per candidate, plus
  new findings. Verdicts and reasons are logged. A candidate with no verdict is kept (fail open).
- `merge_findings` runs in all three modes: same file, same category, lines within 3. The higher
  confidence wins; on a tie, the earlier one wins, so a confirmed Semgrep finding beats the LLM's.
- `REVIEW_MODE` setting (`.env.example` updated), default `hybrid`.

Notes for next sessions:
- Semgrep is not installed on this machine. Install it, then run `p/default` once on a real PR.
  Check that `metadata.category`/`confidence` really appear in registry rules. If they don't, every
  Semgrep finding lands in QUALITY with confidence 0.5, and dedupe across categories won't match.
- `p/default` is fetched from the Semgrep registry on each run, so it needs network access. For S6
  Docker or CI, pin a downloaded ruleset to make evals repeatable.
- Triage reasons are only logged. S5 may want them returned, to measure how accurate the triage is.
- Hybrid mode uses the same number of Gemini requests as llm_only: one per chunk.
- A truncated patch loses its later added lines, so Semgrep matches there are dropped.
- S4: reuse `added_line_numbers` to drop LLM findings on lines outside the diff before posting.
- S4: `GitHubApiClient` must be open while `run_review` runs, because it fetches file contents.

## S2 log (2026-12-07)

Tests: 74 passed (58 + 16 new). Gemini is mocked in every test; no real API call was made.

Done:
- `app/llm_client.py`: `GeminiClient` calls REST `v1beta/models/{model}:generateContent` with plain
  `httpx`. No SDK dependency, same pattern as `GitHubApiClient`. It sends the key in the
  `x-goog-api-key` header, never the URL. Structured output uses
  `generationConfig.responseFormat.text` with `ReviewResult.model_json_schema()`. Thought parts are
  skipped. Token usage is logged per call: input, output, thinking, and finish reason.
- Errors: 429/500/503 retry up to 3 times. The wait is `Retry-After`, else 2 s, 4 s, 8 s, capped at
  60 s. Other 4xx raise `GeminiApiError` at once. Timeouts raise `GeminiTimeoutError` and are not
  retried. Blocked or empty responses raise `GeminiResponseError`.
- `app/llm_review.py`: `review_processed_diff` skips files with no patch and packs whole files into
  chunks of up to 30,000 patch chars, one call each. Invalid output gets one retry that sends back the
  model turn and the validation errors. A second failure raises `LLMReviewError`.
- Prompts live in `app/prompts/`. The system prompt marks diff content as untrusted data.

Notes for next sessions:
- Not tested against the live API. Run one manual call with a real key before S4. The REST docs show
  `responseFormat.text` with `mimeType: "APPLICATION_JSON"`. They do not say whether the older
  `responseMimeType` + `responseJsonSchema` still work.
- Quota: each chunk is 1 request, plus 1 when output is invalid. With about 20 requests/day free,
  a 100,000-char diff (4 chunks) uses a fifth of the daily quota. Raise `max_chunk_chars` if quality
  holds: Gemini's context window is much larger than 30,000 chars.
- Any chunk failure fails the whole review, and findings from earlier chunks are lost. S4 should decide
  whether to post partial results.
- `line` is computed by the model from hunk headers and may be wrong. S4 must check that each line
  is inside a diff hunk before posting, and drop findings whose `file` is not in the PR.
- No `thinkingLevel` is set (model default). Gemini 3 ignores `temperature`, so none is sent.
- A patch containing the literal `=== END FILE ===` could fake a file boundary. The risk is low,
  because the system prompt treats all of it as data.

## S1 log (2026-12-07)

Tests: 58 passed (55 existing + 3 new).

LLM provider decided (2026-12-07): Google Gemini API, free tier. Config loads `GEMINI_API_KEY` and
`GEMINI_MODEL` (default `gemini-3.8-flash`). The Bedrock placeholders are removed.

Fixed:
- `GitHubApiClient.get_changed_files` read only GitHub's default first page (30 files), so larger
  PRs were silently cut. It now requests `per_page=100`, which covers `DiffProcessor`'s 50-file cap.
- A 200 response with missing fields or a non-JSON body raised a raw `KeyError`/`ValueError`, so
  the webhook returned a 500. It now raises `GitHubApiError`, and the webhook returns a 502.
- `requirements.txt` had no trailing newline.

Known weak spots, deferred to the session that owns them:
- S4: `DiffProcessor` is not wired into the webhook. Files without a patch (binary or too large)
  still take one of the 50 file slots.
- S4: the `async` webhook handler makes 4 blocking `httpx` calls, which blocks the event loop.
  GitHub also times out webhook deliveries after 10 s.
- S4: `_ensure_repository` runs before each fetch, so one webhook costs 4 GitHub calls instead of 2.
- S4: the webhook response echoes every patch back to GitHub, which stores it in the delivery log.
  Return an id or status only.
- S4: no dedup by `X-GitHub-Delivery`, so a redelivery is reviewed again.
- S4: a rate-limit 403/429 is not told apart from other API errors, so nothing backs off or retries.
- S4: `GitHubApiClient` falls back to `os.getenv("GITHUB_TOKEN")`, not `Settings`, so the CLI
  ignores `.env`.
- S6: `requirements.txt` is unpinned, and `pytest` ships as a runtime dependency.
  Versions tested: fastapi 0.141.1, httpx 0.28.1, pydantic 2.13.5, pydantic-settings 2.15.0,
  uvicorn 0.54.0, pytest 9.1.1.
- S6: Starlette warns that `TestClient` on `httpx` is deprecated in favor of `httpx2`.
- S7: README "Current Status" still says "Initial project setup".
- Local: `.venv` points to `/opt/homebrew/opt/python@3.13`, which is no longer installed.
  Recreate it with `python3.13 -m venv .venv`.
