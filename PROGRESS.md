# Progress

## Sessions

- [x] S1 Foundation: webhook receiver, HMAC-SHA256 verification, GitHub REST fetch, diff limits,
      review schemas, CLAUDE.md, this file
- [x] S2 LLM review engine
- [x] S3 Semgrep hybrid
- [ ] S4 GitHub posting + async + caching
- [ ] S5 eval harness
- [ ] S6 Docker + CI
- [ ] S7 AWS deploy + README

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
