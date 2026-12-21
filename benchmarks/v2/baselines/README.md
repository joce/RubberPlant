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

---

# BP.5 Local Zero-Shot & `gen_unseen` Baselines (`PR 4`)

Unfine-tuned local open-weights floors on an **RTX 4070 Laptop GPU (`8,188 MiB` VRAM, 64 GB RAM)** via `llama-server` (`openai_compat`, \$0 inference), plus the frontier reference line on [`../gen_unseen.json`](../gen_unseen.json) (`n = 15` strictly unseen species).

## Local Zero-Shot `smoke.json` Matrix (`n = 9`, \$0 Inference)

| Mode | Model | Thinking | Vision | `llama-server` Config | Peak VRAM | `compile@1` | `compile@3` | `0-warn` | `assert-all` | `assert-mean` | Wall Time |
|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| **A** | `Qwen3.5-4B-Q5_K_M` + `mmproj-BF16` | `off` | yes | `-c 49152 -np 2 --kv-unified` | 5,233 MiB | 0.222 | 0.333 | 0.333 | 0.111 | 0.241 | 728.0s |
| **B** | `Qwen3.5-4B-Q5_K_M` + `mmproj-BF16` | `1024` | yes | `-c 49152 -np 2 --kv-unified --reasoning-budget 1024` | 5,233 MiB | 0.333 | 0.444 | **0.444** | 0.111 | 0.270 | 969.2s |
| **C** | `Qwen3.5-4B-Q5_K_M` + `mmproj-BF16` | `off` | no | `-c 49152 -np 2 --kv-unified` | 5,233 MiB | 0.222 | 0.333 | 0.333 | 0.111 | 0.148 | 798.9s |
| **D** | `Qwen3.5-9B-Q4_K_M` + `mmproj-BF16` | `off` | yes | `-c 24576 -np 1` | 6,811 MiB | 0.222 | 0.444 | 0.222 | **0.222** | 0.222 | 1,555.0s |
| **E** | `Qwen3.5-9B-Q4_K_M` + `mmproj-BF16` | `1024` | yes | `-c 24576 -np 1 --reasoning-budget 1024` | 6,811 MiB | **0.556** | **0.556** | **0.444** | 0.111 | **0.293** | 1,698.3s |

- **Takeaways:** Vision lifts `4B` zero-shot `assert-mean` from `0.148 -> 0.241` while running faster; `Qwen3.5-4B` runs ~2× faster than `9B` with `2.7 GiB` free VRAM (`-np 2 --kv-unified`) and matches `9B` on `0-warn` (`0.444`), confirming `Qwen3.5-4B` as the primary BP.5 fine-tuning target.

## Full Zero-Shot Floor (`tasks.json`, `n = 45`) & Unseen Generation (`gen_unseen.json`, `n = 15`)

| Suite | Model | Thinking | `compile@1` | `compile@3` | `0-warn` | `assert-all` | `assert-mean` | VLM Judge Comp. (Rendered) | Inf. USD | Judge USD |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `tasks.json` (`n=45`) | `Qwen3.5-4B-Q5_K_M` (zero-shot) | `off` | 0.578 | 0.600 | 0.489 | 0.200 (9/45) | 0.335 | 2.148 (3.349 on 22/45) | \$0.00 | \$0.2914 |
| `gen_unseen.json` (`n=15`) | `Qwen3.5-4B-Q5_K_M` (zero-shot) | `off` | 0.267 | 0.200 | 0.133 | 0.000 (0/15) | 0.055 | 1.133 (2.000 on 2/15) | \$0.00 | \$0.0196 |
| `gen_unseen.json` (`n=15`) | `gemini:gemini-4-hydrogen` (ref.) | `medium` (`8192`) | 0.600 | **1.000** | **1.000** | **0.933** (14/15) | **0.983** | **3.778** (3.778 on 15/15) | \$1.5026 | \$0.1723 |

- **`Qwen3.5-4B` zero-shot category breakdown (`tasks.json`):** `param_edit` `assert-all = 0.467` (7/15, `compile@3 = 0.933`), `struct_edit` `assert-all = 0.133` (2/15, `compile@3 = 0.533`), `generation` **`assert-all = 0.000`** (0/15 — 0/12 `seen_subject`, 0/3 `unseen_subject`, max train similarity `0.4271`, 0 flagged).
- **Dominant zero-shot failure modes targeted by BP.5 SFT/GRPO:** `unclosed fenced code block` from 3,500-token repetition loops (63 turns across 60 tasks), `RP0126` undeclared/shadowed identifiers (76 diagnostics), `RP0206` module-budget overruns (12), and `RP0019`/`RP0013`/`RP0101`/`RP0305` syntax/GC closure traps.
- **Total external API spend (PR 4):** **\$1.9859** (`\$1.5026` frontier `gen_unseen` inference + `\$0.4833` across 3 calibrated VLM judge runs).

### BP.5 Baseline Files

- [`bp5-local-smoke-matrix.json`](bp5-local-smoke-matrix.json) — 5-mode local RTX 4070 smoke matrix (`Qwen3.5-4B` Modes A/B/C + `Qwen3.5-9B` Modes D/E)
- [`qwen35-4b-zs-thinkoff-vis.json`](qwen35-4b-zs-thinkoff-vis.json) / [`qwen35-4b-zs-thinkoff-vis.vlm_judge_scores.json`](qwen35-4b-zs-thinkoff-vis.vlm_judge_scores.json) — `Qwen3.5-4B-Q5_K_M` zero-shot floor on `tasks.json` (`n = 45`)
- [`qwen35-4b-zs-gen-unseen-thinkoff-vis.json`](qwen35-4b-zs-gen-unseen-thinkoff-vis.json) / [`qwen35-4b-zs-gen-unseen-thinkoff-vis.vlm_judge_scores.json`](qwen35-4b-zs-gen-unseen-thinkoff-vis.vlm_judge_scores.json) — `Qwen3.5-4B-Q5_K_M` zero-shot floor on `gen_unseen.json` (`n = 15`)
- [`gemini-4-hydrogen-med-gen-unseen.json`](gemini-4-hydrogen-med-gen-unseen.json) / [`gemini-4-hydrogen-med-gen-unseen.vlm_judge_scores.json`](gemini-4-hydrogen-med-gen-unseen.vlm_judge_scores.json) — `gemini:gemini-4-hydrogen` (`medium`, `max_tokens=8192`) frontier reference on `gen_unseen.json` (`n = 15`)
