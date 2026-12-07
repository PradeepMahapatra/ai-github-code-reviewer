# Progress

## Sessions

- [x] S1 Foundation: webhook receiver, HMAC-SHA256 verification, GitHub REST fetch, diff limits,
      review schemas, CLAUDE.md, this file
- [ ] S2 LLM review engine
- [ ] S3 Semgrep hybrid
- [ ] S4 GitHub posting + async + caching
- [ ] S5 eval harness
- [ ] S6 Docker + CI
- [ ] S7 AWS deploy + README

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
- S2: `DiffProcessor` is not wired into the webhook. Files without a patch (binary or too large)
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
