# Eval results

Written by `python -m evals.run` on 2026-12-07. How to read it: [README.md](README.md).

- Dataset: 46 cases, 36 with seeded issues (37 labels) and 10 clean.
- Semgrep: pinned `p/default` (`semgrep-43b45d8719a2`). LLM: `gemini-3.5-flash-lite`.
- A finding matches a label when the file and the category are the same and the line is within ±3. Each label and each finding is used once.
- Cost: estimated at paid-tier list prices; the free tier costs $0. Latency: time per case, without the eval's pauses between Gemini requests.

## All modes on the same cases (10 of 46)

| Mode | Cases | TP | FP | FN | Precision | Recall | F1 | Clean diffs flagged | Avg cost (USD) | Avg latency (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| semgrep_only | 10 | 2 | 0 | 5 | 1.00 | 0.29 | 0.44 | 0 of 3 | 0.0000 | 9.1 |
| llm_only | 10 | 7 | 1 | 0 | 0.88 | 1.00 | 0.93 | 1 of 3 | 0.0008 | 3.3 |
| hybrid | 10 | 7 | 1 | 0 | 0.88 | 1.00 | 0.93 | 1 of 3 | 0.0010 | 13.1 |

## Each mode on every case it finished

| Mode | Cases | TP | FP | FN | Precision | Recall | F1 | Clean diffs flagged | Avg cost (USD) | Avg latency (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| semgrep_only | 46 of 46 | 11 | 0 | 26 | 1.00 | 0.30 | 0.46 | 0 of 10 | 0.0000 | 9.2 |
| llm_only | 12 of 46 | 9 | 1 | 0 | 0.90 | 1.00 | 0.95 | 1 of 3 | 0.0009 | 3.5 |
| hybrid | 13 of 46 | 10 | 1 | 0 | 0.91 | 1.00 | 0.95 | 1 of 3 | 0.0010 | 13.0 |

## Status

- semgrep_only: 0 of 46 cases pending
- llm_only: 34 of 46 cases pending
- hybrid: 33 of 46 cases pending
- Last run: 40 of 40 Gemini requests used.
- LLM modes stopped: this run sent all 40 Gemini requests that --max-calls allows
