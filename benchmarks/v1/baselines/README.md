# BP.4 Zero-Training Baselines (`benchmarks/v1/`)

Committed compact summary JSONs for the frozen 45-task benchmark suite ([`../tasks.json`](../tasks.json), SHA-256 `ebc996be2b710709de2781eb4a8dd098897ed248d2677c7ce6e05d58d2c4070f`) using prompt pack SHA-256 `e25ad2e8cae5ca852a9a1c002969b7b54f17b4570e965cc833b3b761dbabfd00`. Full detailed analysis lives in [`docs/bp4-baseline-report.md`](../../../docs/bp4-baseline-report.md).

## Overall Summary (`n = 45`)

| Model | Thinking | Max Tokens | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | Avg Turns | Est. Cost (USD) | Wall Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini:gemini-4-neon` | `medium` | 32768 | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0.956** (43/45) | **0.988** | 2.067 | \$8.63 | 1058.3s |
| `gemini:gemini-4-hydrogen` | `medium` | 32768 | 0.978 | **1.000** | **1.000** | **1.000** | **1.000** | 0.933 (42/45) | 0.984 | 2.089 | \$3.34 | 395.8s |
| `gemini:gemini-3.5-flash-lite` | default (`minimal`) | 16384 | 0.800 | 0.889 | 0.844 | 0.889 | 0.844 | 0.400 (18/45) | 0.709 | 2.289 | \$0.47 | 71.3s |

## Per-Category `assert-all` (`constraint_pass_all`)

| Category (`n = 15` each) | `gemini-4-neon` (`medium`) | `gemini-4-hydrogen` (`medium`) | `gemini-3.5-flash-lite` |
|---|---:|---:|---:|
| `param_edit` | 0.933 (14/15) | 0.933 (14/15) | 0.667 (10/15) |
| `struct_edit` | **1.000** (15/15) | **1.000** (15/15) | 0.400 (6/15) |
| `generation` | 0.933 (14/15) | 0.867 (13/15) | 0.133 (2/15) |

## Files

- [`gemini-4-neon-medium.json`](gemini-4-neon-medium.json) — Frontier baseline (`thinking_level="medium"`, `max_tokens=32768`)
- [`gemini-4-hydrogen-medium.json`](gemini-4-hydrogen-medium.json) — Mid-tier agentic baseline (`thinking_level="medium"`, `max_tokens=32768`)
- [`gemini-3.5-flash-lite.json`](gemini-3.5-flash-lite.json) — Low-latency lightweight baseline (`max_tokens=16384`)

## Adding Human Visual Grades

Local standalone galleries (`--embed-images`) are generated under gitignored `benchmarks/v1/runs/*/gallery.html`. After completing the 3-axis 1–5 pass ([`../rubric.md`](../rubric.md)) in a browser and clicking **Export `human_scores.json`**, place the exported files (or their aggregated axis means) alongside these baselines when recording human scores.
