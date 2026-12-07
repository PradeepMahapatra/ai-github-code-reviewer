# Eval harness

The harness runs the three review modes (`semgrep_only`, `llm_only`, `hybrid`) on a fixed set of
small pull requests whose issues are known in advance. For each mode it measures:

- how many of the known issues it finds (recall);
- how much of what it reports is right (precision);
- one number that balances the two (F1);
- how often it comments on code that has no issue;
- what each review costs and how long it takes.

It runs offline, without GitHub or the webhook: the harness builds each pull request's diff itself
and passes it to the same `run_review` pipeline the service uses. Semgrep runs locally; only the
LLM modes call Gemini. Results: [results.md](results.md).

## Run it

```bash
python -m evals.run                 # Semgrep on every case, then at most 18 Gemini requests
python -m evals.run --max-calls 0   # Semgrep only, no Gemini request
```

It needs `semgrep` on `PATH` and `semgrep_rules/default.yml` (see CLAUDE.md, "Semgrep ruleset").
The LLM modes also need `GEMINI_API_KEY` in `.env`.

A run does this:

1. Loads the cases from `evals/dataset/`.
2. Runs `semgrep_only` on every case that has no cached result.
3. Runs `llm_only` and then `hybrid` on one case after another. It stops when it has sent
   `--max-calls` requests (retries count too), or when 2 cases in a row fail with an API error,
   which means Gemini is down or the day's quota is used up.
4. Writes `results.md` from all cached results and prints how many cases each mode still has
   pending.

### Budget and cache

The Gemini free tier allows about 20 requests a day, so a run sends at most 18 by default. A case
usually needs 1 request. It needs 2 when the model's answer fails validation (the pipeline asks
once more), and 2 when Gemini answers 429 or 503 (the harness retries once). The harness waits at
least 13 seconds between requests, because the free tier also allows only about 5 requests a
minute.

Each finished (case, mode) pair is saved in `evals/cache/<mode>/<key>/<case>.json`, with its
findings, tokens, cost and latency. The key says what the result depends on: the ruleset's hash
for `semgrep_only`, the model name for `llm_only`, and both for `hybrid`. A new run skips every
cached pair, so you can run the harness once a day until nothing is pending. A case that fails
with an API error is not saved, and the next run tries it again.

The LLM modes go through the cases in a fixed shuffled order. So a partial run covers a mix of
security, bug and performance cases, and every case it finishes counts in the comparison of all
three modes.

The key does not include the prompts, the pipeline code or the case files. After you change one of
them, delete the affected folders (`evals/cache/llm_only`, `evals/cache/hybrid`, and also
`evals/cache/semgrep_only` if a case changed), or the old results stay in the report.

## Dataset

- `dataset/cases/<id>/after/<path>`: the file as the pull request leaves it.
- `dataset/cases/<id>/before/<path>`: the file before the pull request. Only modified files have
  one; a file without `before` is new in the pull request.
- `dataset/labels.json`: for each case, the pull request title and the expected findings, each
  with `file`, `line` (in the `after` file), `category` and `issue` (a note for people only).
  Clean cases have an empty list.

The harness turns each before/after pair into a diff the way GitHub does (a unified diff with 3
lines of context), so the pipeline gets the same input as for a real pull request.

There are 46 cases: 36 with a seeded issue (one of them has two) and 10 clean ones.

| Category | Labels | Seeded issues |
|---|---:|---|
| SECURITY | 18 | SQL, command and template injection; hardcoded secrets; `eval` on input; `pickle` and `yaml.load` on untrusted data; path traversal; MD5 passwords; TLS checks off; predictable reset codes; a route without login; open redirect |
| BUG | 15 | off-by-one errors; an unhandled error; a swallowed error; an unchecked payment result; leaked files and connections; a lock not released; a mutable default argument; division by zero; a possible `None`; naive vs aware datetimes; an endless loop; a wrong variable; a float list index |
| PERFORMANCE | 4 | N+1 queries; a list lookup inside a loop; a whole file read into memory; an unbounded cache |

The clean cases are near twins of seeded ones, written correctly (a parameterized query, a secret
from the environment, `yaml.safe_load`, and so on). They check whether a mode comments on code
that only looks risky.

The model sees the repository name `acme/shop`, the pull request title and the diff: never the case
id or the labels. Titles, names and comments give no hints: a test rejects words such as "TODO",
"insecure" or "injection".

To add a case, create its folders, add its entry to `labels.json`, then run
`python -m pytest tests/test_evals.py`. The tests check that each label points at an added line,
that the code compiles and that no hint words appear.

## How a finding is matched to a label

A finding counts as finding a label when all of these are true:

1. **Same file.**
2. **Same category.** A finding in the right place with the wrong category does not count. The
   category is part of the claim: "a bug on line 14" is not "SQL injection on line 14".
3. **Line within ±3** of the label's line. An issue often spans a few lines (the query is built on
   one line and run on the next), and tools point at different lines of it. 3 is also the window
   the pipeline uses to merge duplicate findings.
4. **One to one.** A label is matched by at most one finding, and a finding matches at most one
   label. When two findings report the same issue, one is a true positive and the other a false
   positive, because a duplicate comment is noise for the pull request author. Pairs are made
   closest first.

A finding without a line number never matches.

## Metrics, in simple words

For each mode the harness adds up three counts over its cases:

- **TP, true positive:** a finding that matches a label. An issue found.
- **FP, false positive:** a finding that matches no label. Noise, or a real issue the labels do
  not list (see the limitations).
- **FN, false negative:** a label that no finding matches. An issue missed.

Then it computes:

| Metric | Formula | Question it answers |
|---|---|---|
| Precision | TP / (TP + FP) | Of everything the reviewer reported, how much was right? 1.00 means no noise. "n/a" when the mode reported nothing. |
| Recall | TP / (TP + FN) | Of the real issues, how many did it find? 1.00 means it missed nothing. |
| F1 | 2 × P × R / (P + R), which equals 2TP / (2TP + FP + FN) | One number for both. It is a harmonic mean, so it is low when either one is low: a reviewer that flags every line has high recall, low precision and a low F1. |
| Clean diffs flagged | clean cases with at least one finding | How often it comments on a pull request that needs no comment, for example "2 of 10". |
| Avg cost (USD) | (input tokens × input price + (output + thinking tokens) × output price) / cases | What a review would cost at paid-tier list prices (`GEMINI_*_USD_PER_MTOK`). The free tier costs $0, and Semgrep always costs $0. |
| Avg latency (s) | total time / cases | How long one review takes, without the harness's own pauses between requests. It includes Semgrep's start-up in `semgrep_only` and `hybrid`. |

The counts are added up over all cases first, and the ratios come from the totals (a "micro
average"). So every finding and every label weighs the same. The other way, averaging each case's
own precision (a "macro average"), breaks on cases with no findings, where precision is 0 / 0.

The harness scores the findings the service would post: after the pipeline's merge of duplicates,
and in `hybrid` mode after the LLM has dropped the Semgrep candidates it judged false positives.
When the model's answer stays invalid after its retry, the service would post nothing, so the case
counts as "no findings". `results.md` lists how many cases that happened to.

### Worked example

Case `orders_sorting` has one label: `app/orders.py`, line 14, SECURITY (the `ORDER BY` column comes
from the request). Say a mode reports three findings:

| Finding | Result | Why |
|---|---|---|
| SECURITY, `app/orders.py:15` | TP | same file and category, 1 line from the label |
| SECURITY, `app/orders.py:16` | FP | also close, but the label is already matched: a duplicate |
| QUALITY, `app/orders.py:3` | FP | no label there |

So TP = 1, FP = 2, FN = 0. Precision = 1 / 3 = 0.33, recall = 1 / 1 = 1.00,
F1 = 2 × 1 / (2 × 1 + 2 + 0) = 0.50.

## The two tables in results.md

- **All modes on the same cases:** only the cases every mode has finished. Use this table to
  compare modes, because each mode answers the same questions.
- **Each mode on every case it finished:** more data for each mode, but the modes may cover
  different cases (Semgrep finishes all of them in one run, the LLM modes about 9 a day). Do not
  compare its rows with each other until nothing is pending.

## Limitations

- **Small and hand-written.** 46 cases with 37 labels, written for this project (with Claude Code,
  in session S5), not taken from real pull requests. One label is worth about 3 points of recall.
  Textbook issues in 10 to 20 lines are easier to spot than issues in real pull requests.
- **Incomplete labels.** Only the seeded issues are labelled. If a mode finds a real issue that
  nobody labelled, it counts as a false positive, so precision is a lower bound.
- **Strict category.** A correct catch under another category counts as one FP plus one FN.
- **±3 lines** is a choice. A finding 4 lines away from the issue counts as a miss.
- **One run per case.** LLM answers vary between runs, and the cache keeps the first one.
- **Not tuned to this set.** The prompts were not changed for this dataset. Tuning a prompt on
  these cases and then reporting on them would overstate the results: tune on other cases.
- **Semgrep's ruleset is mostly security rules** (1044 of 1073), so it is expected to find few
  bugs and performance issues.
