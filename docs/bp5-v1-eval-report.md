# BP.5 Model v1 Evaluation Report (`Qwen3.5-4B` Local SFT & GRPO)

Evaluates **BP.5 Model v1** — fine-tuned **`Qwen/Qwen3.5-4B`** (`Q5_K_M` language GGUF paired with the untouched base `mmproj-Qwen3.5-4B-BF16.gguf`) running **100% locally at \$0 inference API cost** on an **RTX 4070 Laptop GPU (`8,188 MiB` VRAM, 64 GB RAM)** via `llama-server` — against the unfine-tuned `Qwen3.5-4B` zero-shot floor and BP.4 frontier Gemini 4 baselines across frozen **`benchmarks/v2/smoke.json`** (`n = 9`), **`benchmarks/v2/tasks.json`** (`n = 45`), and **`benchmarks/v2/gen_unseen.json`** (`n = 15` strictly unseen species).

Compact committed summaries and calibrated VLM judge JSONs live in [`benchmarks/v2/baselines/`](../benchmarks/v2/baselines/README.md); the BP.5 design specification is in [`docs/bp5-model-v1.md`](bp5-model-v1.md).

---

## Executive Summary & Exit-Criteria Scorecard

**Bottom line:** Fine-tuning `Qwen3.5-4B` on our leakage-proof `210`-species synthetic corpus (`45` `corpus/` train + `165` `synth_corpus/`) delivered **major, verified gains over unfine-tuned `Qwen3.5-4B` at \$0 local inference cost** — eliminating 100% of zero-shot repetition-loop extraction crashes (`66 → 0` across 180 fine-tuned tasks), lifting `tasks.json` `compile@3` from `60.0% → 93.3%`, lifting `tasks.json` calibrated VLM visual composite from `2.148 → 2.719`, lifting `gen_unseen.json` `assert-mean` **`9.6×`** (`0.055 → 0.527`) and VLM composite **`+1.02` points** (`1.133 → 2.156`), and proving genuine unseen-species synthesis with **`0/15` memorization flags** across every checkpoint — **while falling short of the ambitious frontier-parity BP.5 exit targets** (`>= 90%` `assert-all`, `>= 3.8` VLM, `< 10 min`).

| BP.5 Exit Criterion ([`bp5-model-v1.md` §1.1](bp5-model-v1.md#11-concrete-exit-targets-model-v1-vs-frozen-baselines)) | Frontier Ceiling (`neon` `xhigh`) | Zero-Shot `4B` Floor | Best Local Model v1 Checkpoint | Target | Status |
|---|---|---|---|---|---|
| `compile@3` (`tasks.json`, `n=45`) | `1.000` | `0.600` | **`0.933`** (`sft_v1b_210`) / `0.867` (`grpo_v1`) | `>= 0.980` | **Close** (+33.3 pp vs ZS) |
| `zero_warning` (`tasks.json`, `n=45`) | `1.000` | `0.489` | **`0.778`** (`sft_v1b_210`) / `0.733` (`grpo_v1`) | `>= 0.950` | **Gap** (+28.9 pp vs ZS) |
| `constraint_pass_all` (`tasks.json`) | `1.000` | `0.200` | `0.178` (`sft_v1c_210`, `grpo_v1`) *(mean **`0.465`** `v1b`)* | `>= 0.900` | **Gap** (see §5) |
| `constraint_pass_all` (`gen_unseen.json`) | `0.933`* | `0.000` | **`0.200`** (`sft_v1b_210`, `sft_v1c_210`) *(mean **`0.527`** `v1b`, 9.6×)* | `>= 0.900` | **Gap** (8/15 union across 3 ckpts) |
| Calibrated VLM composite (`tasks.json`) | `3.963` | `2.148` (`3.349` ren) | **`2.719`** (`sft_v1b_210`) / `2.696` (`grpo_v1`; **`3.430`** ren `v1c`) | `>= 3.800` | **Gap** (+0.570 vs ZS) |
| Calibrated VLM composite (`gen_unseen.json`) | `3.778`* | `1.133` (`2.000` ren) | **`2.156`** (`sft_v1b_210`, `2.733` ren on `10/15`) | `>= 3.800` | **Gap** (+1.022 vs ZS) |
| Local RTX 4070 runtime (`45` tasks, \$0) | `14,611s` sum (\$36.57) | `3,349.6s` wall (`6,628.4s` sum) | **`3,132.0s` sum** (~26 min est. wall @ `-np 2`, `v1b`) / `4,830.3s` sum (`2,529.9s` = 42.2 min wall, `grpo_v1`) | `< 10 min` | **Gap** (-53% tokens vs ZS) |
| Concise outputs (`<= 3,500–5,120` tok/turn) | Up to `64,255` tok | `66` cap/extract fails | **`0`** extraction errors & **`0`** cap hits at `5,120` (`98.6%` of 429 turns `<= 3,500`; 6 in `3,959–4,886`) | `<= 3,500` | **Mostly met** (met at `5,120`) |
| External API spend (entire BP.5) | \$141.89 (BP.4) | — | **\$3.5036** total spent | `< $10.00` | **Met** (\$6.50 under budget) |

*\*`gen_unseen.json` frontier reference is `gemini:gemini-4-hydrogen` (`thinking_level="medium"`, `max_tokens=8192`).*

**Key architectural insight:** Model v1 validated the entire end-to-end pure-F# `RubberPlant.Synth` → leakage-proof multimodal SFT → Native AOT `linux-x64` GRPO → local GGUF pipeline cleanly under \$3.51 total external API spend, and pinpointed **four concrete bottlenecks** (`enable_thinking=False` arithmetic ceilings on quantitative `param_edit`, under-trained syntax at `1.25` epochs in `v1c`, high per-sample variance at 4B scale that best-of-K verification can exploit immediately, and `G=4` single-turn GRPO Q3–Q4 drift after peaking at step 100) that directly define Model v2 (§7).

---

## 1. BP.5 Campaign Scope, Training Runs & Spend Audit

### 1.1 Infrastructure & Data Milestones Landed on `master`

1. **Frozen unseen exam & `synth_corpus/` expansion (`#68`, `#69`, `#71`, `#72`, `#75`):** Locked `benchmarks/v2/gen_unseen.json` (`15` strictly unseen species across all 11 categories + `gen_unseen_subjects.json` + automated memorization audit at `< 0.72` structural similarity) and expanded `train`-only botanical topologies from `45` → **`210` distinct verified species** (`45` frozen `corpus/` train + `165` new `synth_corpus/` archetypes passing `rp-ai synth-corpus-validate`, authored via Antigravity subagents at **\$0 external API spend**).
2. **Pure F# `RubberPlant.Synth` (`#70`, `#74`):** Added `src/RubberPlant.Synth` (`--reflectionfree`, Native AOT compatible) with round-tripping `PrettyPrint.fs`, 17 deterministic `SplitMix64` mutators (`Rename.fs`, `ParamMutate.fs`, `StructMutate.fs`, `FaultInject.fs`), `fmt`/`mutate` CLI & `batch --json` commands, and Ubuntu 22.04 `linux-x64` Native AOT parity in CI.
3. **Leakage-proof dataset pipeline & training harness (`#73`, `#76`, `#78`, `#80`, `#81`):** Built `ml/src/rubberplant_ai/synth/` (`rp-ai synth-build`, two-level `rp-ai synth-validate` leakage gate) and standalone `ml/training/` (Stage 0 local RTX 4070 `Qwen3.5-0.8B` bf16 LoRA smoke test passing all 4 §6.1 gates, Stage 1 Colab bf16 language-only LoRA SFT with exact per-message `train` loss masking and `max_seq_length=22528` zero-truncation enforcement, and Stage 2 Colab GRPO over merged-SFT KL anchor + `linux-x64` Native AOT `CliWorkerPool`). Zero-shot local baselines landed in `#77`, and PR review workflow hardening landed in `#79`.

### 1.2 Trained Model v1 Checkpoints (Google Colab)

All checkpoints trained **bf16 language-only LoRA** (`load_in_4bit=False`, `r=32`, `alpha=64`, **`64,929,792` trainable params = `1.41%` of `4.60B`**, **`0` vision/projector trainable params** verified by `audit_language_only_lora`) on `unsloth/Qwen3.5-4B`, merged to bf16, and exported to `Q5_K_M` (`3.18 GB` GGUF) paired locally with the untouched base `mmproj-Qwen3.5-4B-BF16.gguf` (`5,537 MiB` peak VRAM at `-c 49152 -np 2 --kv-unified` on RTX 4070).

| Checkpoint | Dataset / Parent | Colab Hardware & Steps | Key Training Telemetry | Notes |
|---|---|---|---|---|
| **`sft_v1b_210`** | `bp5_v1b_full`: `6,000` train / `360` dev (`1,865` PNGs; `5,194` `synth_corpus` + `1,659` `corpus_train` + `507` `abop_example`), seed `4202` | Colab L4 (24 GB), `2.0` epochs (`750` steps, `lr=1e-4`, `bs=16`, `max_seq=22528`, max train `21,794` tok) | `eval_loss`: `0.1544` (100) → **`0.1417`** (300) → `0.1547` (750); train loss `0.3757 → 0.0313` | Strongest syntax stability; over-accepted Turn 1 (`32/35` `<ACCEPT/>`) and saw mild `AlphaRename` / `abop_example` leakage into generation style. |
| **`sft_v1c_210`** | `bp5_v1c_full` (PR `#80` Option A): `6,000` train / `360` dev (`2,069` PNGs; zero `AlphaRename`/`abop_example` on generation; 25/75 `<ACCEPT/>`/refine critique split; no pre-compile `stats` prose), seed `4203` | Colab L4 (24 GB), `1.25` epochs (`469` steps, `lr=1e-4`, `bs=16`, `max_seq=22528`, max train `21,153` tok) | `eval_loss`: `0.1090` (100) → **`0.1003`** (300) → `0.1062` (469); train loss `0.2733 → 0.0164` | Huge `struct_edit` (`2.5×` `assert-all`) and rendered generation VLM (`+1.12`) gains, more active Turn-2 refinements (`7` vs `3`), but `1.25` epochs left more parse/GC errors than `v1b`. |
| **`grpo_v1`** | Stage 2 GRPO initialized from merged bf16 **`sft_v1c_210`** (`grpo_train.jsonl`: `992/1,000` tasks after filtering 8 long starters; `350` param / `350` struct / `300` gen before filter) | Colab A100-40GB (~2h 50m), `200` steps (`800` rollouts, `G=4`, `4` Native AOT CLI workers, `beta=0.04`, `lr=5e-6`, `max_prompt=14336`, `max_comp=4096`) | Reward quarters (`mean_R` / `p_target` / `passed_gates`):<br>Q1 (1–50): `+0.950` / `0.472` / `72.0%`<br>Q2 (51–100): **`+1.052`** / **`0.535`** / **`74.5%`**<br>Q3 (101–150): `+0.871` / `0.450` / `70.0%`<br>Q4 (151–200): `+0.819` / `0.462` / `64.5%`<br>(`2` anti-cheat hits across `800` rollouts) | Beat `sft_v1c_210` on `smoke.json` (new best `0.637` `assert-mean`, `100%` `0-warn`) and `tasks.json` (`+4.4pp` `0-warn`, highest local VLM fidelity `2.311`, `-16.5%` wall time), though Q3–Q4 drifted downward from Q2 peak. |

> **Scope notes on optional items in [`docs/bp5-model-v1.md`](bp5-model-v1.md):**
> - **`sft_v1a_45` (45-family ablation):** Built and validated locally (`ml/runs/synth_datasets/bp5_v1a_45/`), then deferred on Colab so GPU hours could fund `sft_v1c_210` (Option A) and Stage 2 `grpo_v1` once `sft_v1b_210` surfaced higher-leverage data/epoch bottlenecks.
> - **Optional Stage `4C` Regime C check (`targets.test.v2.json`):** Deferred to Model v2 because Model v1 froze the vision tower + projector and trained exclusively on Prompt Pack `v2` `.rp` workflows rather than 67-family silhouette catalog sheet classification.

### 1.3 Complete BP.5 External Paid API Spend Audit

All local training (`Stage 0`), `synth_corpus/` authoring (`165` species), and local `Qwen3.5-4B` / `9B` benchmark inference cost **\$0.00** in external API spend:

| Campaign Component | Scope | Actual Spend (USD) |
|---|---|---:|
| Frontier `gen_unseen.json` reference (`PR 4`) | `gemini:gemini-4-hydrogen` (`medium`, `8192`) × 15 + VLM judge (`$0.1723`) | \$1.6749 |
| Zero-shot `Qwen3.5-4B` VLM judge (`PR 4`) | `tasks.json` (`$0.2914`) + `gen_unseen.json` (`$0.0196`) | \$0.3110 |
| `sft_v1b_210` VLM judge | `tasks.json` (`$0.4492`) + `gen_unseen.json` (`$0.1142`) | \$0.5634 |
| `sft_v1c_210` VLM judge | `tasks.json` (`$0.4050`) + `gen_unseen.json` (`$0.0717`) | \$0.4767 |
| `grpo_v1` VLM judge | `tasks.json` (`$0.4313`) + `gen_unseen.json` (`$0.0463`) | \$0.4776 |
| **Grand Total (BP.5 External Paid API)** | *(Google Colab compute units separate)* | **\$3.5036** *(cap \$10.00)* |

---

## 2. Dev Iteration Progression (`benchmarks/v2/smoke.json`, `n = 9`, \$0 Local Inference)

All hyperparameter and checkpoint triage stayed strictly on frozen `benchmarks/v2/smoke.json` (`3` `param_edit`, `3` `struct_edit`, `3` `generation`; `Qwen3.5-4B-Q5_K_M` + `mmproj-BF16`, `-c 49152 -np 2 --kv-unified`, `temperature=0.2`, `enable_thinking=False`):

| Checkpoint | `max_tokens` | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | Avg Turns | Wall Clock (Task-Sum) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Zero-Shot `Qwen3.5-4B` (Mode A) | 3500 | 0.222 | 0.333 | 0.333 | 0.333 | 0.333 | 0.111 (1/9) | 0.241 | 2.778 | 728.0s (1,353.0s) |
| `sft_v1b_210` | 3500 | 0.889 | 0.889 | 0.778 | 0.778 | 0.778 | 0.111 (1/9) | 0.514 | 2.222 | 411.8s (722.3s) |
| `sft_v1b_210` | 5120 | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0.222** (2/9) | 0.631 | **2.000** | **282.7s** (**521.1s**) |
| `sft_v1c_210` | 5120 | 0.889 | 0.889 | 0.889 | 0.889 | 0.889 | **0.222** (2/9) | 0.613 | 2.111 | 522.2s (921.7s) |
| **`grpo_v1`** | 5120 | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0.222** (2/9) | **0.637** | **2.000** | 396.0s (714.0s) |

**Dev takeaways:**
- Raising `max_tokens` from `3500 → 5120` eliminated the `smoke_param_larch_wider` truncation clip (which had hit `3,500` tokens on all 3 turns), and on the `5120` re-run (`temperature=0.2`), `smoke_gen_tussock_grass` (previously `RP0206` at `1,641` tokens) also stayed within budget — moving `sft_v1b_210` to `9/9` (`100%`) `compile@1`/`0-warn`/`render` and cutting wall time from `411.8s → 282.7s`. All subsequent full evaluations used `max_tokens=5120` (actual peak output stayed `<= 4,886` tokens with `0` cap hits).
- Stage 2 **`grpo_v1`** restored `sft_v1c_210` from `8/9` → **`9/9` (`100%`)** across `compile@1`, `compile@3`, `0-warn`, `budget`, and `render`, achieved the **highest `assert-mean` (`0.637`)** on `smoke.json` (lifting `struct_edit` `assert-mean` from `0.278 → 0.528`), and cut wall time **`-24.2%`** (`522.2s → 396.0s`).

---

## 3. Full Benchmark Results (`benchmarks/v2/tasks.json`, `n = 45`)

### 3.1 Overall Automated Metrics (`n = 45`)

| Model | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | Avg Turns | Output Tokens | Task-Sum Wall (Process Wall) | Inf. USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| *Frontier Ref:* `gemini-4-neon` (`xhigh`) | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 (45/45) | 1.000 | 2.022 | 2,191,445 | 14,611.1s | \$36.57 |
| *Frontier Ref:* `gemini-4-hydrogen` (`xhigh`) | 0.911 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 (45/45) | 1.000 | 2.089 | 2,747,928 | 10,899.6s | \$22.64 |
| Zero-Shot `Qwen3.5-4B-Q5_K_M` (`think=off`) | 0.578 | 0.600 | 0.489 | 0.511 | 0.489 | **0.200** (9/45) | 0.335 | 2.556 | 283,990 | 6,628.4s (3,349.6s) | **\$0.00** |
| **`sft_v1b_210`** (`Q5_K_M`, 2.0 ep) | **0.911** | **0.933** | **0.778** | **0.867** | **0.778** | 0.133 (6/45) | **0.465** | **2.244** | **132,399** | **3,132.0s** *(resumed)* | **\$0.00** |
| **`sft_v1c_210`** (`Q5_K_M`, 1.25 ep Option A) | 0.822 | 0.867 | 0.689 | 0.800 | 0.689 | 0.178 (8/45) | 0.402 | 2.356 | 192,222 | 5,743.9s (3,029.1s) | **\$0.00** |
| **`grpo_v1`** (`Q5_K_M`, `v1c` + 200 GRPO) | 0.844 | 0.867 | 0.733 | 0.822 | 0.733 | 0.178 (8/45) | 0.420 | 2.356 | 160,792 | 4,830.3s (2,529.9s) | **\$0.00** |

*Note: `sft_v1b_210` was resumed cleanly with `--resume` after pausing near the end (`wall_time_total_s = 330.8s` reflects only the resumed tail); its full 45-task cumulative duration is `overall.wall_time_s = 3,132.0s` (~26 min wall-clock with `--workers 2`).*

### 3.2 Per-Category Breakdown, `seen`/`unseen` Generation Split & Memorization Audit

| Slice (`n`) | Model | `compile@1` | `compile@3` | `0-warn` | `render` | `assert-all` | `assert-mean` |
|---|---|---:|---:|---:|---:|---:|---:|
| `param_edit` (`15`) | Zero-Shot `4B` | 0.933 | 0.933 | 0.933 | 0.933 | **0.467** (7/15) | **0.670** |
| `param_edit` (`15`) | `sft_v1b_210` | **1.000** | **1.000** | **1.000** | **1.000** | 0.267 (4/15) | 0.599 |
| `param_edit` (`15`) | `sft_v1c_210` | **1.000** | **1.000** | **1.000** | **1.000** | 0.000 (0/15) | 0.459 |
| `param_edit` (`15`) | `grpo_v1` | **1.000** | **1.000** | **1.000** | **1.000** | 0.133 (2/15) | 0.501 |
| `struct_edit` (`15`) | Zero-Shot `4B` | 0.400 | 0.533 | 0.400 | 0.400 | 0.133 (2/15) | 0.242 |
| `struct_edit` (`15`) | `sft_v1b_210` | **0.867** | **0.933** | **0.867** | **0.867** | 0.133 (2/15) | 0.442 |
| `struct_edit` (`15`) | `sft_v1c_210` | 0.800 | 0.867 | 0.800 | 0.800 | **0.333** (5/15) | **0.513** |
| `struct_edit` (`15`) | `grpo_v1` | **0.867** | 0.867 | **0.867** | **0.867** | 0.267 (4/15) | 0.493 |
| `generation` (`15`) | Zero-Shot `4B` | 0.400 | 0.333 | 0.133 | 0.133 | 0.000 (0/15) | 0.093 |
| `generation` (`15`) | `sft_v1b_210` | **0.867** | **0.867** | **0.467** | **0.467** | 0.000 (0/15) | **0.354** |
| `generation` (`15`) | `sft_v1c_210` | 0.667 | 0.733 | 0.267 | 0.267 | **0.200** (3/15) | 0.233 |
| `generation` (`15`) | `grpo_v1` | 0.667 | 0.733 | 0.333 | 0.333 | 0.133 (2/15) | 0.266 |
| `gen` → `seen_subject` (`12`) | Zero-Shot / `v1b` / `v1c` / `grpo` | 0.50 / **0.92** / 0.58 / 0.67 | 0.33 / **0.92** / 0.67 / 0.67 | 0.17 / **0.50** / 0.25 / 0.17 | 0.17 / **0.50** / 0.25 / 0.17 | 0.00 / 0.00 / **0.17** / 0.08 | 0.12 / **0.38** / 0.21 / 0.10 |
| `gen` → `unseen_subject` (`3`) | Zero-Shot / `v1b` / `v1c` / `grpo` | 0.00 / 0.67 / **1.00** / 0.67 | 0.33 / 0.67 / **1.00** / **1.00** | 0.00 / 0.33 / 0.33 / **1.00** | 0.00 / 0.33 / 0.33 / **1.00** | 0.00 / 0.00 / **0.33** / **0.33** | 0.00 / 0.27 / 0.33 / **0.91** |

- **Memorization audit (`210` `train` references, threshold `>= 0.72` normalized structural similarity):** **`0` flagged** across every run — Zero-Shot `0/8` (`max_sim = 0.4271`), `sft_v1b_210` `0/15` (`max_sim = 0.5480`), `sft_v1c_210` `0/15` (`max_sim = 0.6557`), `grpo_v1` `0/15` (`max_sim = 0.5995`). Notice also that on `tasks.json` `generation`, fine-tuned models actually outperformed on the `3` `unseen_subject` tasks (`grpo_v1`: `3/3` `0-warn`, `0.911` `assert-mean`) relative to the `12` `seen_subject` tasks — confirming zero template copy-pasting.

### 3.3 Calibrated Automated VLM Visual Judge (`tasks.json`, `n = 45`, 1–5 Scale)

Scored identically to BP.4 (`gemini:gemini-4-hydrogen`, `thinking_level="medium"`, `temperature=0.0`, `anchors_v1_dev.png`, fail-closed `1/1/1` on unrendered tasks):

| Model | Rendered | Plausibility | Fidelity | Fullness & Organs | Composite (All 45) | Composite (Rendered) | `param_edit` (Ren) | `struct_edit` (Ren) | `generation` (Ren) | Judge USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| *Frontier:* `gemini-4-neon` (`xhigh`) | 45/45 | 3.956 | 3.978 | 3.956 | 3.963 | 3.963 | 3.889 (3.889) | 4.000 (4.000) | 4.000 (4.000) | \$0.6066 |
| *Frontier:* `gemini-4-hydrogen` (`xhigh`) | 45/45 | 3.933 | 4.000 | 3.867 | 3.933 | 3.933 | 3.911 (3.911) | 3.933 (3.933) | 3.956 (3.956) | \$0.5733 |
| Zero-Shot `Qwen3.5-4B` (`think=off`) | 22/45 | 2.222 | 2.022 | 2.200 | 2.148 | 3.349 | 3.444 (3.619) | 1.867 (3.167) | 1.133 (2.000) | \$0.2914 |
| **`sft_v1b_210`** (`Q5_K_M`, 2.0 ep) | **35/45** | **3.000** | 2.222 | **2.933** | **2.719** | 3.210 | **3.622** (**3.622**) | **3.044** (3.359) | 1.489 (2.048) | \$0.4492 |
| **`sft_v1c_210`** (`Q5_K_M`, 1.25 ep) | 31/45 | 2.933 | 2.178 | 2.911 | 2.674 | **3.430** | 3.533 (3.533) | 2.911 (**3.389**) | **1.578** (**3.167**) | \$0.4050 |
| **`grpo_v1`** (`Q5_K_M`, `v1c` + GRPO) | 33/45 | 2.911 | **2.311** | 2.867 | 2.696 | 3.313 | 3.600 (3.600) | 2.933 (3.231) | 1.556 (2.667) | \$0.4313 |

---

## 4. Strictly Unseen-Species Generation (`benchmarks/v2/gen_unseen.json`, `n = 15`)

All 15 species in `gen_unseen.json` (`10` held-out `test`-split concepts + `5` out-of-corpus novel species) have **zero** overlap with `corpus/` train, `synth_corpus/`, `tasks.json`, or `smoke.json`.

### 4.1 Overall Automated & VLM Judge Summary (`n = 15`)

| Model | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | VLM Plaus / Fid / 3D | VLM Comp (Ren) | Mem. Flagged (Max Sim) | Inf. USD | Judge USD |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|---:|
| *Frontier:* `gemini-4-hydrogen` (`med`) | 0.600 | 1.000 | 1.000 | 1.000 | 1.000 | 0.933 (14/15) | 0.983 | 3.733 / 3.933 / 3.667 | 3.778 (3.778 on 15) | 0/15 (0.5244) | \$1.5026 | \$0.1723 |
| Zero-Shot `Qwen3.5-4B` (`think=off`) | 0.267 | 0.200 | 0.133 | 0.133 | 0.133 | 0.000 (0/15) | 0.055 | 1.133 / 1.133 / 1.133 | 1.133 (2.000 on 2) | 0/5 (0.4580) | **\$0.00** | \$0.0196 |
| **`sft_v1b_210`** (`Q5_K_M`, 2.0 ep) | **0.933** | **0.867** | **0.667** | **0.800** | **0.667** | **0.200** (3/15) | **0.527** | **2.200** / **2.133** / **2.133** | **2.156** (**2.733** on 10) | 0/15 (0.5912) | **\$0.00** | \$0.1142 |
| **`sft_v1c_210`** (`Q5_K_M`, 1.25 ep) | 0.533 | 0.600 | 0.400 | 0.400 | 0.400 | **0.200** (3/15) | 0.344 | 1.600 / 1.667 / 1.600 | 1.622 (2.556 on 6) | 0/15 (0.5676) | **\$0.00** | \$0.0717 |
| **`grpo_v1`** (`Q5_K_M`, `v1c` + GRPO) | 0.533 | 0.533 | 0.267 | 0.400 | 0.267 | 0.133 (2/15) | 0.233 | 1.467 / 1.600 / 1.267 | 1.444 (2.667 on 4) | 0/15 (0.6133) | **\$0.00** | \$0.0463 |

### 4.2 Paired 15-Task `gen_unseen.json` Matrix

Cell format: `` `STATUS(passed/total, final_status)` (Plaus/Fid/3D) `` where `(1/1/1)` is fail-closed skip on unrendered tasks.

| # | Task ID | Zero-Shot `4B` | `sft_v1b_210` | `sft_v1c_210` | `grpo_v1` | `gemini-4-hydrogen` (`med`) |
|---:|---|---|---|---|---|---|
| 1 | `unseen_gen_pyramidal_fir` | `ERR(0/8, failed)` (1/1/1) | `FAIL(5/8, accepted)` (3/2/3) | `ERR(0/8, failed)` (1/1/1) | `ERR(0/8, failed)` (1/1/1) | `PASS(8/8, accepted)` (4/4/4) |
| 2 | `unseen_gen_orchard_apple` | `ERR(0/10, failed)` (1/1/1) | `ERR(0/10, failed)` (1/1/1) | `ERR(0/10, failed)` (1/1/1) | **`PASS(10/10, accepted)`** (3/4/2) | `PASS(10/10, accepted)` (4/4/4) |
| 3 | `unseen_gen_pergola_wisteria` | `ERR(0/6, failed)` (1/1/1) | `FAIL(5/6, refined)` (2/2/2) | `ERR(0/6, failed)` (1/1/1) | `ERR(0/6, failed)` (1/1/1) | `PASS(6/6, refined)` (4/4/3) |
| 4 | `unseen_gen_banana_clump` | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | **`PASS(7/7, accepted)`** (3/3/2) | `ERR(0/7, failed)` (1/1/1) | `PASS(7/7, accepted)` (4/4/4) |
| 5 | `unseen_gen_hartstongue_fern` | `ERR(0/6, failed)` (1/1/1) | **`PASS(6/6, accepted)`** (2/2/2) | `FAIL(4/6, refined)` (3/3/3) | `ERR(0/6, failed)` (1/1/1) | `PASS(6/6, refined)` (4/4/4) |
| 6 | `unseen_gen_compound_umbel` | `ERR(0/5, failed)` (1/1/1) | **`PASS(5/5, accepted)`** (3/2/2) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, accepted)` (4/4/4) |
| 7 | `unseen_gen_trailing_gourd` | `FAIL(2/8, refined)` (2/2/2) | `ERR(0/8, failed)` (1/1/1) | `ERR(0/8, failed)` (1/1/1) | `ERR(0/8, failed)` (1/1/1) | `FAIL(6/8, repaired)` (3/3/2) |
| 8 | `unseen_gen_papyrus_clump` | `ERR(0/5, failed)` (1/1/1) | **`PASS(5/5, accepted)`** (4/4/3) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, accepted)` (4/4/4) |
| 9 | `unseen_gen_mangrove_props` | `ERR(0/5, failed)` (1/1/1) | `FAIL(0/5, refined)` (2/2/2) | `FAIL(3/5, refined)` (2/2/2) | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, accepted)` (4/4/4) |
| 10 | `unseen_gen_gnarled_olive` | `ERR(0/8, failed)` (1/1/1) | `FAIL(7/8, accepted)` (2/3/2) | `ERR(0/8, failed)` (1/1/1) | **`PASS(8/8, accepted)`** (3/3/2) | `PASS(8/8, refined)` (4/4/4) |
| 11 | `unseen_gen_hydrangea_shrub` | `ERR(0/8, failed)` (1/1/1) | `ERR(0/8, failed)` (1/1/1) | **`PASS(8/8, accepted)`** (2/2/2) | `ERR(0/8, failed)` (1/1/1) | `PASS(8/8, accepted)` (4/4/4) |
| 12 | `unseen_gen_ginkgo_tree` | `ERR(0/6, failed)` (1/1/1) | `FAIL(5/6, accepted)` (4/3/4) | **`PASS(6/6, refined)`** (3/4/4) | `FAIL(5/6, accepted)` (3/3/2) | `PASS(6/6, refined)` (4/4/4) |
| 13 | `unseen_gen_giant_sequoia` | `ERR(0/9, failed)` (1/1/1) | `ERR(0/9, failed)` (1/1/1) | `FAIL(8/9, accepted)` (2/2/2) | `FAIL(6/9, accepted)` (2/3/2) | `PASS(9/9, refined)` (3/4/4) |
| 14 | `unseen_gen_monstera_clump` | `ERR(0/8, failed)` (1/1/1) | `FAIL(7/8, accepted)` (3/3/4) | `ERR(0/8, failed)` (1/1/1) | `ERR(0/8, failed)` (1/1/1) | `PASS(8/8, refined)` (3/4/3) |
| 15 | `unseen_gen_joshua_tree` | `FAIL(4/7, refined)` (2/2/2) | `FAIL(6/7, accepted)` (3/4/3) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `PASS(7/7, refined)` (3/4/3) |

**Notable unseen-species finding:** Across the 3 fine-tuned `4B` checkpoints, **8 distinct strictly unseen species out of 15** achieved `100%` `assert-all` (`hartstongue_fern`, `compound_umbel`, `papyrus_clump` on `v1b`; `banana_clump`, `hydrangea_shrub`, `ginkgo_tree` on `v1c`; `orchard_apple`, `gnarled_olive` on `grpo_v1`) — with **zero overlap** between checkpoints, plus strong near-misses (`ginkgo_tree` 5/6 VLM `4/3/4`, `monstera_clump` 7/8 VLM `3/3/4`, `joshua_tree` 6/7 VLM `3/4/3`, `giant_sequoia` 8/9). That disjoint pass pattern is a direct signature of high single-sample variance at 4B scale rather than fundamental incapacity.

---

## 5. Deep Diagnostic & Failure-Mode Analysis

### 5.1 What Fine-Tuning Decisively Solved

1. **100% elimination of extraction & repetition-loop failures:** Zero-shot `Qwen3.5-4B` suffered **`66` extraction failures** (`34` `unclosed fenced code block` + `3` missing fence on `tasks.json`; `29` `unclosed fenced code block` on `gen_unseen.json`; `65/66` hit the `3,500`-token cap and `1` stopped at `3,496` tokens), accounting for **`23/36`** of its unrendered (`final_status == "failed"`) tasks across both suites (`13/23` on `tasks.json`, `10/13` on `gen_unseen.json`). Across all **180 fine-tuned evaluations** (`sft_v1b_210`, `sft_v1c_210`, `grpo_v1`), extraction errors dropped to **`0`** and max-token cap hits dropped to **`0`**.
2. **`100%` compile & 0-warn reliability on `param_edit`:** Every single fine-tuned checkpoint achieved **`15/15` (`100%`)** `compile@1`, `compile@3`, `zero_warning`, `budget_pass`, and `render_pass` on `param_edit`, with **`4.000`** VLM Plausibility and **`4.000`** VLM Fullness & Organs across all 3 checkpoints.
3. **`2×–2.5×` lift on `struct_edit`:** `compile@3` rose from `53.3% → 86.7–93.3%`, `0-warn` doubled (`40.0% → 80.0–86.7%`), VLM composite jumped `+1.04–1.18` points (`1.867 → 2.911–3.044`), and `sft_v1c_210` lifted `assert-all` **2.5×** (`13.3% → 33.3%`, `5/15`).
4. **Genuine unseen-species `generation` lift without memorization:** `gen_unseen.json` rose from `0%` `assert-all` / `0.055` `assert-mean` / `1.133` VLM (only `2/15` rendered) to **`20.0%` `assert-all` / `0.527` `assert-mean` / `2.156` VLM (`10/15` rendered)** on `sft_v1b_210`, while every fine-tuned run maintained `0/15` memorization flags (`max_sim <= 0.6557 < 0.72`).

### 5.2 Why Model v1 Plateaued Short of Frontier Parity (4 Root Causes)

1. **The `enable_thinking=False` Quantitative Arithmetic Bottleneck (`param_edit`):**
   Paradoxically, while fine-tuning lifted `param_edit` `compile@1` to `100%` and VLM Plausibility/Fullness to `4.000/4.000`, `param_edit` `assert-all` *regressed* from `46.7%` (zero-shot) to `26.7%` (`v1b`), `0.0%` (`v1c`), and `13.3%` (`grpo_v1`). Diagnostic inspection reveals why:
   - On `sft_v1b`/`v1c`/`grpo_v1`, `19–23` missed `param_edit` assertions were **`stats_ratio_vs_starter`** (`12–16`) and **`silhouette_width_ratio_vs_starter`** (`6–7`), while `edit_preservation` failed only `0–1` times (vs `3` zero-shot).
   - Because SFT rewarded conservative, surgical `let` tweaks paired with `<ACCEPT/>` on Turn 2 — and ran with **`enable_thinking=False`** (2–3 sentences before code, zero arithmetic scratchpad) — the 4B model consistently **under-adjusted nonlinear `let` parameters** (e.g., increasing `branch_len` by +15% when +35% crown width was required) and then prematurely emitted `<ACCEPT/>` on Turn 2 (`14/15` `accepted` on `v1b` and `grpo_v1`, `13/15` on `v1c`) instead of reading the numeric `stats` delta and iterating!
2. **Epoch vs. Dataset-Quality Trade-off (`sft_v1b_210` vs. `sft_v1c_210`):**
   Comparing `v1b` (`2.0` epochs, `750` steps, initial dataset) against `v1c` (`1.25` epochs, `469` steps, Option A dataset) cleanly isolates two opposing forces:
   - **Option A data fixes worked strongly on quality & critique:** On `tasks.json`, `sft_v1c_210` jumped rendered `generation` VLM composite by **`+1.12` full points** (`2.048 → 3.167`, e.g., `gen_stochastic_winter_birch` `PASS(7/7)` `4/3/4`, `gen_flattop_acacia` `PASS(6/6)` `3/4/3`), lifted `struct_edit` `assert-all` from `13.3% → 33.3%`, and doubled active Turn-2 refinements (`3/45 → 7/45`).
   - **Stopping at `1.25` epochs hurt syntax & GC balance:** Despite reaching a lower `sft_dev` eval loss (`0.1003` at step 300), `v1c`'s `469` steps under-trained `.rp` syntax durability compared to `v1b`'s `750` steps — causing `compile@3` to drop on `tasks.json` (`93.3% → 86.7%`) and `gen_unseen.json` (`86.7% → 60.0%`), with `RP0305` (unclosed `StartGC`, `13` turn hits), `RP0001` (syntax errors, `16` turn hits across both suites), and `RP0206` (budget overflow, `16` turn hits) resurging on from-scratch generation.
3. **Stage 2 GRPO (`grpo_v1`) Peaked Early & Drifted Under `G=4` Single-Turn Variance:**
   - Starting from merged `sft_v1c_210` (`beta=0.04` anchored cleanly to Stage 1 SFT), `grpo_v1` improved over `v1c` on `smoke.json` (`88.9% → 100%` `0-warn`, `0.613 → 0.637` `assert-mean`), `tasks.json` (`68.9% → 73.3%` `0-warn`, `0.402 → 0.420` `assert-mean`, highest local VLM `instruction_fidelity = 2.311`, `-16.5%` wall time), and `tasks.json` `param_edit` (`0% → 13.3%` `assert-all`).
   - However, `grpo_reward_log.jsonl` shows reward peaked in **Q2 (steps 51–100: `mean_R = +1.052`, `p_target = 0.535`, `passed_gates = 74.5%`)** and declined through **Q3–Q4 (steps 151–200: `mean_R = +0.819`, `passed_gates = 64.5%`, `gate2_compile` failures rising `20.0% → 27.0%`)**, pulling `gen_unseen` `render_pass` down from `40.0% → 26.7%`. Exporting final step `200` instead of early-stopping at the Q2 step-100 peak cost measurable accuracy.
4. **Remaining `RP0xxx` & Assertion Failure Funnel:**
   Across the rendered failures on `grpo_v1` (`tasks.json`):
   - **Unrendered (`12/45`):** `4` `RP0305` (unclosed `StartGC`), `2` `RP0206` (200k module budget overflow), `2` `RP0013` / `2` `RP0001` (syntax/malformed rule), `2` `RP0103` (arity mismatch).
   - **Rendered assertion misses (`25/45`):** `14` `stats_ratio_vs_starter`, `10` `source_contains_token` (9 in `struct_edit`), `7` `stats_range`, `6` `silhouette_width_ratio_vs_starter`, `4` `edit_preservation`, `3` `query_boundary_response`, `2` `branch_order_growth`, `2` `multi_seed_distinct`.

### 5.3 Local Wall-Time & Blind Human Grading Galleries

- **Wall time:** With `--workers 2` on RTX 4070 (`Q5_K_M`, `-c 49152 -np 2 --kv-unified`, `5,537 MiB` peak VRAM), 45-task process wall time fell from **`55.8 min`** (zero-shot, `6,628s` task-sum) to **`~26 min`** (`sft_v1b_210`, `3,132s` task-sum, `-53%` output tokens) and **`42.2 min`** (`grpo_v1`, `4,830s` task-sum, `-16.5%` vs `v1c`). Reaching `< 10 min` on 8 GB VRAM requires either prompt-lookup speculative decoding (`--lookup`) for edit copy-through, tighter Prompt Pack `v3` compression, or `Q4_K_M` / smaller active model bandwidth.
- **Blind human grading galleries (zero VLM scores shown):** Generated locally (gitignored, never committed) for direct side-by-side human review against BP.4 frontier galleries:
  - `benchmarks/v2/runs/bp5_sft_v1b_210_q5_full/blind_gallery.html`
  - `benchmarks/v2/runs/bp5_grpo_v1_q5_full/blind_gallery.html`
  - `benchmarks/v2/runs/bp5_grpo_v1_q5_gen_unseen/blind_gallery.html`

---

## 6. Paired 45-Task Matrix (`benchmarks/v2/tasks.json`)

Cell format: `` `STATUS(passed/total, final_status)` (Plaus/Fid/3D) `` where `(Plaus/Fid/3D)` are calibrated automated VLM judge scores (`1/1/1` = deterministic fail-closed skip on unrendered tasks).

| # | Task ID | Category | Zero-Shot `4B` | `sft_v1b_210` | `sft_v1c_210` | `grpo_v1` |
|---:|---|---|---|---|---|---|
| 1 | `param_fir_wider_crown` | `param_edit` | `PASS(3/3, refined)` (3/3/2) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(2/3, accepted)` (4/3/4) | `PASS(3/3, accepted)` (4/4/4) |
| 2 | `param_fir_narrower_spire` | `param_edit` | `PASS(3/3, accepted)` (4/4/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) |
| 3 | `param_apple_wider_vase` | `param_edit` | `FAIL(1/3, refined)` (3/3/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) |
| 4 | `param_apple_thick_trunk` | `param_edit` | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) | `FAIL(1/2, accepted)` (4/3/4) | `FAIL(1/2, accepted)` (4/4/4) |
| 5 | `param_wisteria_longer_racemes` | `param_edit` | `FAIL(3/4, refined)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) |
| 6 | `param_azalea_compact_mound` | `param_edit` | `FAIL(4/5, refined)` (4/4/4) | `FAIL(2/5, accepted)` (4/2/4) | `FAIL(4/5, accepted)` (4/3/4) | `FAIL(3/5, accepted)` (4/3/4) |
| 7 | `param_banana_tall_broad` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `FAIL(3/4, accepted)` (4/3/4) | `FAIL(3/4, accepted)` (4/3/4) | `FAIL(3/4, accepted)` (4/3/4) |
| 8 | `param_hartstongue_dense_rosette` | `param_edit` | `FAIL(1/3, accepted)` (4/3/4) | `FAIL(2/3, accepted)` (4/3/4) | `FAIL(1/3, accepted)` (4/3/4) | `FAIL(1/3, accepted)` (4/3/4) |
| 9 | `param_papyrus_tall_fireworks` | `param_edit` | `PASS(4/4, repaired)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `FAIL(1/4, refined)` (4/2/4) | `FAIL(1/4, accepted)` (4/3/4) |
| 10 | `param_umbel_wide_denser` | `param_edit` | `FAIL(2/4, refined)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) |
| 11 | `param_gourd_sprawl_big_fruit` | `param_edit` | `ERR(0/4, failed)` (1/1/1) | `PASS(4/4, accepted)` (4/4/4) | `FAIL(2/4, accepted)` (4/3/4) | `PASS(4/4, accepted)` (4/4/4) |
| 12 | `param_mangrove_deeper_roots` | `param_edit` | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, refined)` (4/2/4) | `FAIL(1/3, refined)` (4/2/4) | `FAIL(1/3, refined)` (4/2/4) |
| 13 | `param_olive_thick_broad` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(1/4, accepted)` (4/3/4) | `FAIL(1/4, accepted)` (4/2/4) |
| 14 | `param_oak_wider_crown` | `param_edit` | `FAIL(0/3, refined)` (2/2/3) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) |
| 15 | `param_pine_steeper_droop` | `param_edit` | `PASS(2/2, refined)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) |
| 16 | `struct_fir_stochastic` | `struct_edit` | `ERR(0/3, failed)` (1/1/1) | `PASS(3/3, accepted)` (4/2/4) | `PASS(3/3, accepted)` (4/2/4) | `PASS(3/3, accepted)` (4/2/4) |
| 17 | `struct_apple_stochastic` | `struct_edit` | `ERR(0/3, failed)` (1/1/1) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, refined)` (4/2/4) | `ERR(0/3, failed)` (1/1/1) |
| 18 | `struct_umbel_poly_to_cup_gc` | `struct_edit` | `FAIL(4/5, refined)` (4/4/3) | `FAIL(2/5, accepted)` (4/2/4) | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, accepted)` (4/4/3) |
| 19 | `struct_papyrus_add_subrays` | `struct_edit` | `ERR(0/2, failed)` (1/1/1) | `ERR(0/2, failed)` (1/1/1) | `ERR(0/2, failed)` (1/1/1) | `FAIL(0/2, refined)` (2/2/2) |
| 20 | `struct_fir_crown_prune_qp` | `struct_edit` | `FAIL(1/3, refined)` (4/2/4) | `FAIL(1/3, accepted)` (3/4/3) | `FAIL(1/3, accepted)` (4/3/4) | `FAIL(2/3, accepted)` (4/4/3) |
| 21 | `struct_apple_add_fn_taper` | `struct_edit` | `PASS(2/2, accepted)` (4/4/4) | `FAIL(1/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) |
| 22 | `struct_banana_add_stochastic` | `struct_edit` | `FAIL(0/3, refined)` (2/2/2) | `FAIL(1/3, accepted)` (4/2/4) | `ERR(0/3, failed)` (1/1/1) | `ERR(0/3, failed)` (1/1/1) |
| 23 | `struct_hartstongue_add_as_seasonal` | `struct_edit` | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, refined)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) |
| 24 | `struct_mangrove_add_stochastic_roots` | `struct_edit` | `ERR(0/4, failed)` (1/1/1) | `ERR(0/4, failed)` (1/1/1) | `PASS(4/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/2/4) |
| 25 | `struct_oak_add_secondary_twigs` | `struct_edit` | `ERR(0/2, failed)` (1/1/1) | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) |
| 26 | `struct_oak_poly_to_contourcup` | `struct_edit` | `PASS(5/5, accepted)` (3/3/2) | `PASS(5/5, accepted)` (4/4/3) | `PASS(5/5, accepted)` (4/4/2) | `PASS(5/5, accepted)` (4/4/3) |
| 27 | `struct_willow_ground_prune_qp` | `struct_edit` | `ERR(0/4, failed)` (1/1/1) | `FAIL(3/4, accepted)` (4/3/4) | `FAIL(1/4, accepted)` (2/2/2) | `FAIL(1/4, accepted)` (2/2/2) |
| 28 | `struct_shrub_stochastic_as_berries` | `struct_edit` | `ERR(0/7, failed)` (1/1/1) | `FAIL(2/7, accepted)` (4/2/4) | `FAIL(4/7, refined)` (4/2/4) | `FAIL(2/7, refined)` (4/2/4) |
| 29 | `struct_pine_add_fn_cones` | `struct_edit` | `ERR(0/5, failed)` (1/1/1) | `FAIL(1/5, accepted)` (4/2/4) | `FAIL(1/5, refined)` (4/2/4) | `FAIL(1/5, accepted)` (4/2/4) |
| 30 | `struct_vine_box_prune_qp` | `struct_edit` | `ERR(0/4, failed)` (1/1/1) | `FAIL(2/4, accepted)` (3/2/2) | `ERR(0/4, failed)` (1/1/1) | `FAIL(2/4, accepted)` (3/3/3) |
| 31 | `gen_flattop_acacia` | `generation` | `ERR(0/6, failed)` (1/1/1) | `ERR(0/6, failed)` (1/1/1) | `PASS(6/6, accepted)` (3/4/3) | `ERR(0/6, failed)` (1/1/1) |
| 32 | `gen_sword_fern_gc` | `generation` | `FAIL(3/5, refined)` (2/2/2) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) |
| 33 | `gen_cascade_bonsai` | `generation` | `FAIL(4/5, refined)` (2/2/2) | `FAIL(4/5, accepted)` (2/2/2) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) |
| 34 | `gen_fan_palm_crown` | `generation` | `ERR(0/4, failed)` (1/1/1) | `ERR(0/4, failed)` (1/1/1) | `ERR(0/4, failed)` (1/1/1) | `FAIL(1/4, refined)` (2/2/2) |
| 35 | `gen_flowering_azalea_bush` | `generation` | `ERR(0/5, failed)` (1/1/1) | `FAIL(4/5, accepted)` (3/2/2) | `PASS(5/5, accepted)` (3/4/3) | `PASS(5/5, accepted)` (2/3/3) |
| 36 | `gen_bamboo_grove` | `generation` | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) |
| 37 | `gen_saguaro_cactus` | `generation` | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) |
| 38 | `gen_tulip_bouquet` | `generation` | `ERR(0/7, failed)` (1/1/1) | `FAIL(6/7, accepted)` (2/2/2) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) |
| 39 | `gen_taproot_system` | `generation` | `ERR(0/4, failed)` (1/1/1) | `FAIL(2/4, refined)` (2/2/2) | `FAIL(2/4, refined)` (2/2/3) | `ERR(0/4, failed)` (1/1/1) |
| 40 | `gen_clipped_dome_topiary` | `generation` | `ERR(0/6, failed)` (1/1/1) | `FAIL(4/6, accepted)` (2/2/2) | `ERR(0/6, failed)` (1/1/1) | `ERR(0/6, failed)` (1/1/1) |
| 41 | `gen_orchid_raceme` | `generation` | `ERR(0/6, failed)` (1/1/1) | `FAIL(5/6, refined)` (2/2/2) | `ERR(0/6, failed)` (1/1/1) | `ERR(0/6, failed)` (1/1/1) |
| 42 | `gen_baobab_tree` | `generation` | `ERR(0/8, failed)` (1/1/1) | `ERR(0/8, failed)` (1/1/1) | `ERR(0/8, failed)` (1/1/1) | `FAIL(7/8, accepted)` (3/4/3) |
| 43 | `gen_fruiting_vine_trellis` | `generation` | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `FAIL(6/7, refined)` (2/2/2) |
| 44 | `gen_windswept_coastal_pine` | `generation` | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, refined)` (3/4/3) |
| 45 | `gen_stochastic_winter_birch` | `generation` | `ERR(0/7, failed)` (1/1/1) | `FAIL(6/7, accepted)` (2/2/2) | `PASS(7/7, accepted)` (4/3/4) | `ERR(0/7, failed)` (1/1/1) |

---

## 7. Actionable Recommendations for Model v2

Ranked by expected quality lift per compute hour, directly grounded in BP.5 measurements:

1. **Bounded Reasoning Scratchpad (`256–512` tok) for Quantitative Edits & Critique:**
   The single highest-leverage fix for `param_edit` (`4.000` visual plausibility yet `0–26.7%` `assert-all`) and premature Turn-2 `<ACCEPT/>` is restoring a short, bounded reasoning trace (`--reasoning-budget 512` or structured numeric delta check in SFT) so the model explicitly computes ratios against `starter_stats` (`crown_width_actual / starter_crown_width` vs requested target) before choosing `<ACCEPT/>` vs. refining `let` parameters.
2. **Test-Time Best-of-$K$ Sampling Over Native AOT Verification (\$0 Training Cost):**
   Because the three fine-tuned `4B` checkpoints solved **8/15 disjoint `gen_unseen` species** and `rubberplant batch --json` verifies candidates in ~10 ms, generating `K = 3..4` Turn-1 drafts and filtering out any `RP00xx`/`RP0206`/`RP0305` candidate before rendering immediately converts variance into reliability at zero API cost.
3. **Train Option A (`v1c`) to `1.75–2.0` Epochs With `load_best_model_at_end` + Scale Check on `Qwen3.5-9B`:**
   Combine `v1c`'s `+1.12` rendered generation VLM and `2.5×` `struct_edit` lift with `v1b`'s `2.0`-epoch syntax durability (`93.3%` `compile@3`), and run the escalation check budgeted in [`bp5-model-v1.md` §2.1](bp5-model-v1.md#21-candidate-slate--vram-math) on **`Qwen/Qwen3.5-9B`** (bf16 LoRA on Colab A100, `Q4_K_M` locally on RTX 4070) to test whether 9B resolves the `RP0305` / `source_contains_token` capacity ceiling.
4. **GRPO v2 Recipe (`G = 8`, Step-100 Early Selection, Multi-Turn Repair):**
   Start Stage 2 GRPO from a `>= 93%` `compile@3` SFT parent, raise `num_generations` from `4 → 8` (halving advantage variance on Colab A100), evaluate intermediate checkpoints every `50` steps on `smoke.json` (selecting the Q2 peak rather than final step `200`), and add explicit `RP0305` / `RP0206` targeted repair episodes plus stronger `param_edit` ratio-shaping rewards.
5. **Local Speedups (`< 10 min` Target):**
   Enable `llama-server` prompt-lookup decoding for verbatim starter copy-through on the 30 edit tasks and trim Prompt Pack `v2` (`7,498` real Qwen3.5 BPE tokens) into a leaner fine-tune-specific system prompt once syntax conventions are internalized in weights.
