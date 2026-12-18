# BP.4 Zero-Training Baselines (`benchmarks/v2/`)

Committed compact summary JSONs and calibrated automated VLM visual judge scores (`*.vlm_judge_scores.json`, strictly isolated from `*.human_scores.json`) for the frozen 45-task `v2` benchmark suite ([`../tasks.json`](../tasks.json), SHA-256 `e9c045a0a952e73c5075de73e7badb9b33736dfaae2a62ea6961dbe28115dd60`) using Prompt Pack `v2` (SHA-256 `d6f9078a6d831ac0d2797efea0f9ecb6792e292f64688fa15ab3bead59dd0fa4`, `3,892` tokens). Full analysis lives in [`docs/bp4-v2-baseline-report.md`](../../../docs/bp4-v2-baseline-report.md).

## Overall Automated Summary (`n = 45`, Peak Thinking Slate)

| Model | Thinking | Max Tokens | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | Avg Turns | Est. Cost (USD) | Task-Sum Wall Time |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini:gemini-4-neon` | `xhigh` | 65536 | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** (45/45) | **1.000** | **2.022** | \$36.57 | 14,611.1s |
| `gemini:gemini-4-hydrogen` | `xhigh` | 65536 | 0.911 | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** (45/45) | **1.000** | 2.089 | **\$22.64** | 10,899.6s |
| `gemini:gemini-4-carbon` | `high`* | 65536 (32768 cap*) | 0.311 | 0.733 | 0.733 | 0.733 | 0.733 | 0.711 (32/45) | 0.730 | 2.689 | \$64.89 | 27,400.3s |

*\*`gemini-4-carbon`'s API endpoint hard-caps output tokens at `32,768` even when `maxOutputTokens = 65536` is requested (`62` turns hit `32,768`). All `12` compile/render failures on `carbon/high` were `3 × 32,768` server-capped truncations; among the `33` tasks that escaped the 32k ceiling, `carbon/high` passed `32/33` (`97.0%`) `assert-all`.*

## Per-Category `assert-all` (`constraint_pass_all`)

| Category (`n = 15` each) | `gemini-4-neon` (`xhigh`) | `gemini-4-hydrogen` (`xhigh`) | `gemini-4-carbon` (`high`) |
|---|---:|---:|---:|
| `param_edit` | **1.000** (15/15) | **1.000** (15/15) | 0.867 (13/15) |
| `struct_edit` | **1.000** (15/15) | **1.000** (15/15) | 0.800 (12/15) |
| `generation` | **1.000** (15/15) | **1.000** (15/15) | 0.467 (7/15) |

## Calibrated Automated VLM Visual Judge Summary (`n = 45`, 1–5 Scale)

> **Note:** These are **automated VLM visual judge scores** (`gemini:gemini-4-hydrogen`, `thinking_level="medium"`, visual calibration sheet [`../judge/anchors_v1_dev.png`](../judge/anchors_v1_dev.png), calibrated in [`../judge/calibration.v1.json`](../judge/calibration.v1.json)), **not** human grades. See [`docs/bp4-v2-baseline-report.md`](../../../docs/bp4-v2-baseline-report.md#4-calibrated-automated-vlm-visual-judge-results-n--135) for upper-end `4`-score saturation analysis and blind human grading instructions.

| Model | Rendered | Plausibility | Fidelity | Fullness & Organs | Composite (All 45) | Composite (Rendered Only) | `param_edit` | `struct_edit` | `generation` | Judge Cost (USD) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini:gemini-4-neon` (`xhigh`) | 45/45 | **3.956** | 3.978 | **3.956** | **3.963** | **3.963** | 3.889 | **4.000** | **4.000** | \$0.6066 |
| `gemini:gemini-4-hydrogen` (`xhigh`) | 45/45 | 3.933 | **4.000** | 3.867 | 3.933 | 3.933 | **3.911** | 3.933 | 3.956 | \$0.5733 |
| `gemini:gemini-4-carbon` (`high`) | 33/45 | 3.156 | 3.200 | 3.156 | 3.170 | 3.960 | 3.556 | 3.556 | 2.400 | \$0.4411 |

## Files

- [`gemini-4-neon-xhigh.json`](gemini-4-neon-xhigh.json) / [`gemini-4-neon-xhigh.vlm_judge_scores.json`](gemini-4-neon-xhigh.vlm_judge_scores.json) — Frontier peak-thinking baseline (`thinking_level="xhigh"`, `max_tokens=65536`)
- [`gemini-4-hydrogen-xhigh.json`](gemini-4-hydrogen-xhigh.json) / [`gemini-4-hydrogen-xhigh.vlm_judge_scores.json`](gemini-4-hydrogen-xhigh.vlm_judge_scores.json) — High-throughput peak-thinking baseline (`thinking_level="xhigh"`, `max_tokens=65536`)
- [`gemini-4-carbon-high.json`](gemini-4-carbon-high.json) / [`gemini-4-carbon-high.vlm_judge_scores.json`](gemini-4-carbon-high.vlm_judge_scores.json) — Reasoning-heavy peak-thinking baseline (`thinking_level="high"`, `max_tokens=65536`, subject to Carbon's `32,768` API output cap)
