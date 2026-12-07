# Eval results

Written by `python -m evals.run` on 2026-12-07. How to read it: [README.md](README.md).

- Dataset: 46 cases, 36 with seeded issues (37 labels) and 10 clean.
- Semgrep: pinned `p/default` (`semgrep-43b45d8719a2`). LLM: `gemini-3.8-flash`.
- A finding matches a label when the file and the category are the same and the line is within ±3. Each label and each finding is used once.
- Cost: estimated at paid-tier list prices; the free tier costs $0. Latency: time per case, without the eval's pauses between Gemini requests.

## All modes on the same cases (0 of 46)

No case has finished in all three modes yet.

## Each mode on every case it finished

| Mode | Cases | TP | FP | FN | Precision | Recall | F1 | Clean diffs flagged | Avg cost (USD) | Avg latency (s) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| semgrep_only | 46 of 46 | 11 | 0 | 26 | 1.00 | 0.30 | 0.46 | 0 of 10 | 0.0000 | 9.2 |
| llm_only | 0 of 46 | 0 | 0 | 0 | n/a | n/a | n/a | 0 of 0 | n/a | n/a |
| hybrid | 0 of 46 | 0 | 0 | 0 | n/a | n/a | n/a | 0 of 0 | n/a | n/a |

## Status

- semgrep_only: 0 of 46 cases pending
- llm_only: 46 of 46 cases pending
- hybrid: 46 of 46 cases pending
- Last run: 4 of 18 Gemini requests used.
- LLM modes stopped: 2 cases failed in a row, the last with GeminiApiError: Gemini API error (503): This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.
