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
- **Total external API spend (PR 4):** **\$1.9859** (`$1.5026` frontier `gen_unseen` inference + `$0.4833` across 3 calibrated VLM judge runs).

### BP.5 Zero-Shot Baseline Files

- [`bp5-local-smoke-matrix.json`](bp5-local-smoke-matrix.json) — 5-mode local RTX 4070 smoke matrix (`Qwen3.5-4B` Modes A/B/C + `Qwen3.5-9B` Modes D/E)
- [`qwen35-4b-zs-thinkoff-vis.json`](qwen35-4b-zs-thinkoff-vis.json) / [`qwen35-4b-zs-thinkoff-vis.vlm_judge_scores.json`](qwen35-4b-zs-thinkoff-vis.vlm_judge_scores.json) — `Qwen3.5-4B-Q5_K_M` zero-shot floor on `tasks.json` (`n = 45`)
- [`qwen35-4b-zs-gen-unseen-thinkoff-vis.json`](qwen35-4b-zs-gen-unseen-thinkoff-vis.json) / [`qwen35-4b-zs-gen-unseen-thinkoff-vis.vlm_judge_scores.json`](qwen35-4b-zs-gen-unseen-thinkoff-vis.vlm_judge_scores.json) — `Qwen3.5-4B-Q5_K_M` zero-shot floor on `gen_unseen.json` (`n = 15`)
- [`gemini-4-hydrogen-med-gen-unseen.json`](gemini-4-hydrogen-med-gen-unseen.json) / [`gemini-4-hydrogen-med-gen-unseen.vlm_judge_scores.json`](gemini-4-hydrogen-med-gen-unseen.vlm_judge_scores.json) — `gemini:gemini-4-hydrogen` (`medium`, `max_tokens=8192`) frontier reference on `gen_unseen.json` (`n = 15`)

---

# BP.5 Model v1 Fine-Tuning Milestones (`PR 9`)

Fine-tuned **`Qwen/Qwen3.5-4B`** (`bf16` language-only LoRA `r=32`, frozen vision tower + projector, quantized to `Q5_K_M` + untouched base `mmproj-BF16.gguf`) running 100% locally on RTX 4070 (`5,537 MiB` peak VRAM, `-c 49152 -np 2 --kv-unified`, `max_tokens=5120`, `enable_thinking=False`, **\$0 inference**). Full analysis, 45-task and 15-task matrices, diagnostic funnels, and Model v2 recommendations live in [`docs/bp5-v1-eval-report.md`](../../../docs/bp5-v1-eval-report.md).

## `tasks.json` (`n = 45`) & `gen_unseen.json` (`n = 15`) Model v1 Summary

| Suite | Checkpoint | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | VLM Plaus / Fid / 3D | VLM Comp (Ren) | Mem. (Max Sim) | Judge USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|
| `tasks.json` (`45`) | Zero-Shot `4B` | 0.578 | 0.600 | 0.489 | 0.511 | 0.489 | **0.200** (9/45) | 0.335 | 2.222 / 2.022 / 2.200 | 2.148 (3.349 on 22) | 0/8 (0.4271) | \$0.2914 |
| `tasks.json` (`45`) | **`sft_v1b_210`** (`2.0` ep) | **0.911** | **0.933** | **0.778** | **0.867** | **0.778** | 0.133 (6/45) | **0.465** | **3.000** / 2.222 / **2.933** | **2.719** (3.210 on 35) | 0/15 (0.5480) | \$0.4492 |
| `tasks.json` (`45`) | **`sft_v1c_210`** (`1.25` ep) | 0.822 | 0.867 | 0.689 | 0.800 | 0.689 | 0.178 (8/45) | 0.402 | 2.933 / 2.178 / 2.911 | 2.674 (**3.430** on 31) | 0/15 (0.6557) | \$0.4050 |
| `tasks.json` (`45`) | **`grpo_v1`** (`v1c` + GRPO) | 0.844 | 0.867 | 0.733 | 0.822 | 0.733 | 0.178 (8/45) | 0.420 | 2.911 / **2.311** / 2.867 | 2.696 (3.313 on 33) | 0/15 (0.5995) | \$0.4313 |
| `gen_unseen` (`15`) | Zero-Shot `4B` | 0.267 | 0.200 | 0.133 | 0.133 | 0.133 | 0.000 (0/15) | 0.055 | 1.133 / 1.133 / 1.133 | 1.133 (2.000 on 2) | 0/5 (0.4580) | \$0.0196 |
| `gen_unseen` (`15`) | **`sft_v1b_210`** (`2.0` ep) | **0.933** | **0.867** | **0.667** | **0.800** | **0.667** | **0.200** (3/15) | **0.527** | **2.200** / **2.133** / **2.133** | **2.156** (**2.733** on 10) | 0/15 (0.5912) | \$0.1142 |
| `gen_unseen` (`15`) | **`sft_v1c_210`** (`1.25` ep) | 0.533 | 0.600 | 0.400 | 0.400 | 0.400 | **0.200** (3/15) | 0.344 | 1.600 / 1.667 / 1.600 | 1.622 (2.556 on 6) | 0/15 (0.5676) | \$0.0717 |
| `gen_unseen` (`15`) | **`grpo_v1`** (`v1c` + GRPO) | 0.533 | 0.533 | 0.267 | 0.400 | 0.267 | 0.133 (2/15) | 0.233 | 1.467 / 1.600 / 1.267 | 1.444 (2.667 on 4) | 0/15 (0.6133) | \$0.0463 |

- **Total BP.5 external paid API spend (PR 4 + PR 9):** **\$3.5036** (`$1.9859` PR 4 + `$0.5634` `sft_v1b_210` judge + `$0.4767` `sft_v1c_210` judge + `$0.4776` `grpo_v1` judge; all local inference and `165`-species `synth_corpus/` authoring were \$0.00).

### BP.5 Model v1 Milestone Files

- [`qwen35-4b-sft-v1b-210.json`](qwen35-4b-sft-v1b-210.json) / [`qwen35-4b-sft-v1b-210.vlm_judge_scores.json`](qwen35-4b-sft-v1b-210.vlm_judge_scores.json) — Stage 1 SFT `sft_v1b_210` (`2.0` epochs) on `tasks.json` (`n = 45`)
- [`qwen35-4b-sft-v1b-210-gen-unseen.json`](qwen35-4b-sft-v1b-210-gen-unseen.json) / [`qwen35-4b-sft-v1b-210-gen-unseen.vlm_judge_scores.json`](qwen35-4b-sft-v1b-210-gen-unseen.vlm_judge_scores.json) — Stage 1 SFT `sft_v1b_210` on `gen_unseen.json` (`n = 15`)
- [`qwen35-4b-sft-v1c-210.json`](qwen35-4b-sft-v1c-210.json) / [`qwen35-4b-sft-v1c-210.vlm_judge_scores.json`](qwen35-4b-sft-v1c-210.vlm_judge_scores.json) — Stage 1 SFT `sft_v1c_210` (`1.25` epochs, Option A fixes) on `tasks.json` (`n = 45`)
- [`qwen35-4b-sft-v1c-210-gen-unseen.json`](qwen35-4b-sft-v1c-210-gen-unseen.json) / [`qwen35-4b-sft-v1c-210-gen-unseen.vlm_judge_scores.json`](qwen35-4b-sft-v1c-210-gen-unseen.vlm_judge_scores.json) — Stage 1 SFT `sft_v1c_210` on `gen_unseen.json` (`n = 15`)
- [`qwen35-4b-grpo-v1.json`](qwen35-4b-grpo-v1.json) / [`qwen35-4b-grpo-v1.vlm_judge_scores.json`](qwen35-4b-grpo-v1.vlm_judge_scores.json) — Stage 2 GRPO `grpo_v1` (`v1c` + 200 Native AOT GRPO steps) on `tasks.json` (`n = 45`)
- [`qwen35-4b-grpo-v1-gen-unseen.json`](qwen35-4b-grpo-v1-gen-unseen.json) / [`qwen35-4b-grpo-v1-gen-unseen.vlm_judge_scores.json`](qwen35-4b-grpo-v1-gen-unseen.vlm_judge_scores.json) — Stage 2 GRPO `grpo_v1` on `gen_unseen.json` (`n = 15`)

---

# BP.6 Model v2 Fine-Tuning Milestones (`PR 4`)

Fine-tuned **`Qwen/Qwen3.5-9B`** (`bf16` language-only LoRA `r=32`, frozen vision tower + projector, quantized to `Q4_K_M` + untouched base `mmproj-BF16.gguf`) with **bounded `<think>` scratchpads** (`--thinking-level low`, `--reasoning-budget 512`) and **Turn-1 early-exit best-of-$K$ verification** (`--draft-candidates 3`) running 100% locally on RTX 4070 (`6,987 MiB` peak VRAM, `-c 32768 -ctk q8_0 -ctv q8_0 -fa on -np 1`, `max_tokens=5120`, **\$0 inference**). Full analysis, `smoke.json` ablations, 45-task and 15-task matrices, Turn-2 `<think>` diagnostics, and Model v3 recommendations live in [`docs/bp6-v2-eval-report.md`](../../../docs/bp6-v2-eval-report.md).

## `tasks.json` (`n = 45`) & `gen_unseen.json` (`n = 15`) Model v2 Summary

| Suite | Checkpoint | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | VLM Plaus / Fid / 3D | VLM Comp (Ren) | Mem. (Max Sim) | Judge USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|
| `tasks.json` (`45`) | BP.5 `sft_v1b_210` (`4B`, `K=1`) | **0.911** | 0.933 | 0.778 | 0.867 | 0.778 | 0.133 (6/45) | 0.465 | 3.000 / 2.222 / 2.933 | 2.719 (3.210 on 35) | 0/15 (0.5480) | \$0.4492 |
| `tasks.json` (`45`) | BP.5 `grpo_v1` (`4B`, `K=1`) | 0.844 | 0.867 | 0.733 | 0.822 | 0.733 | 0.178 (8/45) | 0.420 | 2.911 / 2.311 / 2.867 | 2.696 (3.313 on 33) | 0/15 (0.5995) | \$0.4313 |
| `tasks.json` (`45`) | **`sft_v2_9b`** (`9B`, `2.0` ep, `K=3`) | **0.911** | **0.956** | **0.889** | **0.933** | **0.889** | 0.222 (10/45) | **0.577** | **3.267** / **2.644** / **3.311** | **3.074** (**3.333** on 40) | 0/15 (0.5910) | \$0.5094 |
| `tasks.json` (`45`) | **`grpo_v2_9b_step75`** (`9B`, `K=3`) | 0.889 | 0.911 | 0.844 | 0.889 | 0.844 | **0.267** (**12/45**) | 0.554 | 3.133 / 2.511 / 3.089 | 2.911 (3.263 on 38) | 0/15 (0.6143) | \$0.4903 |
| `gen_unseen` (`15`) | BP.5 Best (`4B`, `sft_v1b_210`, `K=1`) | **0.933** | 0.867 | 0.667 | **0.800** | 0.667 | **0.200** (3/15) | 0.527 | **2.200** / **2.133** / **2.133** | **2.156** (**2.733** on 10) | 0/15 (0.5912) | \$0.1142 |
| `gen_unseen` (`15`) | **`sft_v2_9b`** (`9B`, `2.0` ep, `K=3`) | 0.867 | 0.800 | **0.733** | **0.800** | **0.733** | **0.200** (3/15) | **0.623** | 2.067 / 2.067 / **2.133** | 2.089 (2.485 on 11) | 0/15 (0.5570) | \$0.1239 |
| `gen_unseen` (`15`) | **`grpo_v2_9b_step75`** (`9B`, `K=3`) | 0.867 | **0.933** | 0.667 | **0.800** | 0.667 | **0.200** (3/15) | 0.573 | 2.000 / **2.133** / **2.133** | 2.089 (2.633 on 10) | 0/15 (0.6686) | \$0.1206 |

- **Total BP.6 external paid API spend (PR 4):** **\$1.2442** (`$0.6333` `sft_v2_9b` judge + `$0.6109` `grpo_v2_9b_step75` judge; hard cap `$5.00`; all dataset synthesis and local `Qwen3.5-9B` inference were `$0.00`).

### BP.6 Model v2 Milestone Files

- [`qwen35-9b-sft-v2.json`](qwen35-9b-sft-v2.json) / [`qwen35-9b-sft-v2.vlm_judge_scores.json`](qwen35-9b-sft-v2.vlm_judge_scores.json) — Stage 1 SFT `sft_v2_9b` (`2.0` epochs, bounded `<think>`, `K=3`) on `tasks.json` (`n = 45`)
- [`qwen35-9b-sft-v2-gen-unseen.json`](qwen35-9b-sft-v2-gen-unseen.json) / [`qwen35-9b-sft-v2-gen-unseen.vlm_judge_scores.json`](qwen35-9b-sft-v2-gen-unseen.vlm_judge_scores.json) — Stage 1 SFT `sft_v2_9b` (`K=3`) on `gen_unseen.json` (`n = 15`)
- [`qwen35-9b-grpo-v2-step75.json`](qwen35-9b-grpo-v2-step75.json) / [`qwen35-9b-grpo-v2-step75.vlm_judge_scores.json`](qwen35-9b-grpo-v2-step75.vlm_judge_scores.json) — Stage 2 peak-selected GRPO `grpo_v2_9b_step75` (`sft_v2_9b` + peak `checkpoint-75` Native AOT GRPO, `K=3`) on `tasks.json` (`n = 45`)
- [`qwen35-9b-grpo-v2-step75-gen-unseen.json`](qwen35-9b-grpo-v2-step75-gen-unseen.json) / [`qwen35-9b-grpo-v2-step75-gen-unseen.vlm_judge_scores.json`](qwen35-9b-grpo-v2-step75-gen-unseen.vlm_judge_scores.json) — Stage 2 peak-selected GRPO `grpo_v2_9b_step75` (`K=3`) on `gen_unseen.json` (`n = 15`)
