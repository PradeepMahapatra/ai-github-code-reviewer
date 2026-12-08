# Eval results

Written by `python -m evals.run` on 2026-12-08. How to read it: [README.md](README.md).

- Dataset: 46 cases, 36 with seeded issues (37 labels) and 10 clean.
- Semgrep: pinned `p/default` (`semgrep-43b45d8719a2`). LLM: `gemini-3.5-flash-lite`.
- A finding matches a label when the file and the category are the same and the line is within ±3. Each label and each finding is used once.
- Cost: estimated at paid-tier list prices; the free tier costs $0. Latency: time per case, without the eval's pauses between Gemini requests.

## All modes on the same cases (41 of 46)

| Mode | Cases | TP | FP | FN | Precision | Recall | F1 | Clean diffs flagged | Avg cost (USD) | Avg latency (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| semgrep_only | 41 | 10 | 0 | 22 | 1.00 | 0.31 | 0.48 | 0 of 10 | 0.0000 | 9.2 |
| llm_only | 41 | 29 | 3 | 3 | 0.91 | 0.91 | 0.91 | 2 of 10 | 0.0008 | 5.4 |
| hybrid | 41 | 29 | 3 | 3 | 0.91 | 0.91 | 0.91 | 1 of 10 | 0.0012 | 14.5 |

## Each mode on every case it finished

| Mode | Cases | TP | FP | FN | Precision | Recall | F1 | Clean diffs flagged | Avg cost (USD) | Avg latency (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| semgrep_only | 46 of 46 | 11 | 0 | 26 | 1.00 | 0.30 | 0.46 | 0 of 10 | 0.0000 | 9.2 |
| llm_only | 46 of 46 | 34 | 3 | 3 | 0.92 | 0.92 | 0.92 | 2 of 10 | 0.0008 | 5.3 |
| hybrid | 41 of 46 | 29 | 3 | 3 | 0.91 | 0.91 | 0.91 | 1 of 10 | 0.0012 | 14.5 |

## Status

- semgrep_only: 0 of 46 cases pending
- llm_only: 0 of 46 cases pending
- hybrid: 5 of 46 cases pending
- Last run: 50 of 50 Gemini requests used.
- LLM modes stopped: this run sent all 50 Gemini requests that --max-calls allows
