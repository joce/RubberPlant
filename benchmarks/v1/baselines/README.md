# BP.4 Zero-Training Baselines (`benchmarks/v1/`)

Committed compact summary JSONs and 3-axis 1–5 human visual grades for the frozen 45-task benchmark suite ([`../tasks.json`](../tasks.json), SHA-256 `ebc996be2b710709de2781eb4a8dd098897ed248d2677c7ce6e05d58d2c4070f`) using prompt pack SHA-256 `e25ad2e8cae5ca852a9a1c002969b7b54f17b4570e965cc833b3b761dbabfd00`. Full detailed analysis lives in [`docs/bp4-baseline-report.md`](../../../docs/bp4-baseline-report.md).

## Overall Summary (`n = 45`)

| Model | Thinking | Max Tokens | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | Avg Turns | Est. Cost (USD) | Wall Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini:gemini-4-carbon` | `medium` | 32768 | 0.933 | **1.000** | **1.000** | **1.000** | **1.000** | 0.867 (39/45) | 0.967 | 2.089 | \$16.15 | 11009.8s task-sum* |
| `gemini:gemini-4-neon` | `medium` | 32768 | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0.956** (43/45) | **0.988** | 2.067 | \$8.63 | 1058.3s |
| `gemini:gemini-4-hydrogen` | `medium` | 32768 | 0.978 | **1.000** | **1.000** | **1.000** | **1.000** | 0.933 (42/45) | 0.984 | 2.089 | \$3.34 | 395.8s |
| `gemini:gemini-3.5-flash-lite` | default (`minimal`) | 16384 | 0.800 | 0.889 | 0.844 | 0.889 | 0.844 | 0.400 (18/45) | 0.709 | 2.289 | \$0.47 | 71.3s |

*\*`gemini-4-carbon` completed 39/45 tasks under `--workers 4 --timeout 180` (with 180s read-timeout retries inflating per-task wall times on heavy `generation` tasks) and finished the remaining 6 tasks via `--resume --workers 2 --timeout 600` (`1515.4s` resumed wall time; `11009.8s` cumulative task wall-time across all 45 tasks).*

## Per-Category `assert-all` (`constraint_pass_all`)

| Category (`n = 15` each) | `gemini-4-carbon` (`medium`) | `gemini-4-neon` (`medium`) | `gemini-4-hydrogen` (`medium`) | `gemini-3.5-flash-lite` |
|---|---:|---:|---:|---:|
| `param_edit` | 0.800 (12/15) | **0.933** (14/15) | **0.933** (14/15) | 0.667 (10/15) |
| `struct_edit` | 0.867 (13/15) | **1.000** (15/15) | **1.000** (15/15) | 0.400 (6/15) |
| `generation` | **0.933** (14/15) | **0.933** (14/15) | 0.867 (13/15) | 0.133 (2/15) |

## Human Visual Grading Summary (`n = 45`, 1–5 Scale)

| Model | Plausibility | Fidelity | Fullness | Composite | `param_edit` | `struct_edit` | `generation` |
|---|---:|---:|---:|---:|---:|---:|---:|
| `gemini:gemini-4-carbon` | **3.422** | **4.467** | **3.533** | **3.807** | **3.689** | **3.489** | **4.244** |
| `gemini:gemini-4-neon` | 3.356 | 4.200 | 3.400 | 3.652 | 3.533 | 3.400 | 4.022 |
| `gemini:gemini-4-hydrogen` | 3.200 | 4.067 | 3.133 | 3.467 | 3.600 | 3.333 | 3.467 |
| `gemini:gemini-3.5-flash-lite` | 2.378 | 2.667 | 2.222 | 2.422 | 3.378 | 2.289 | 1.600 |

## Files

- [`gemini-4-carbon-medium.json`](gemini-4-carbon-medium.json) / [`gemini-4-carbon-medium.human_scores.json`](gemini-4-carbon-medium.human_scores.json) — Reasoning-heavy Gemini 4 baseline (`thinking_level="medium"`, `max_tokens=32768`, resumed with `--timeout 600`)
- [`gemini-4-neon-medium.json`](gemini-4-neon-medium.json) / [`gemini-4-neon-medium.human_scores.json`](gemini-4-neon-medium.human_scores.json) — Frontier baseline (`thinking_level="medium"`, `max_tokens=32768`)
- [`gemini-4-hydrogen-medium.json`](gemini-4-hydrogen-medium.json) / [`gemini-4-hydrogen-medium.human_scores.json`](gemini-4-hydrogen-medium.human_scores.json) — Mid-tier agentic baseline (`thinking_level="medium"`, `max_tokens=32768`)
- [`gemini-3.5-flash-lite.json`](gemini-3.5-flash-lite.json) / [`gemini-3.5-flash-lite.human_scores.json`](gemini-3.5-flash-lite.human_scores.json) — Low-latency lightweight baseline (`max_tokens=16384`)

## Human Visual Grades

All 4 full baselines (180/180 outputs across 45 tasks) have completed the blind 3-axis 1–5 visual grading pass per [`../rubric.md`](../rubric.md). Normalized scores (`*.human_scores.json`) and category aggregates (`human_visual`) are committed alongside the automated summaries above, with full cross-analysis in [`docs/bp4-baseline-report.md`](../../../docs/bp4-baseline-report.md#5-human-visual-grading-results-n--45--4--180-15-rubric).
