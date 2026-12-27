# BP.6 Model v2 Evaluation Report (`Qwen3.5-9B`, Bounded Thinking & Peak-Selected GRPO)

Evaluates **BP.6 Model v2** — fine-tuned **`Qwen/Qwen3.5-9B`** (`Q4_K_M` language GGUF paired with the untouched base `mmproj-BF16.gguf`) with **bounded `<think>` scratchpads** (`--thinking-level low`, `--reasoning-budget 512`), **Turn-1 early-exit best-of-$K$ verification** (`--draft-candidates 3`), and **peak-selected Native AOT GRPO** running **100% locally at \$0 inference API cost** on an **RTX 4070 Laptop GPU (`8,188 MiB` VRAM, 64 GB RAM)** via `llama-server` — against BP.5 Model v1 (`Qwen3.5-4B`), unfine-tuned `Qwen3.5-9B`, and BP.4 frontier Gemini 4 baselines across frozen **`benchmarks/v2/smoke.json`** (`n = 9`), **`benchmarks/v2/tasks.json`** (`n = 45`), and **`benchmarks/v2/gen_unseen.json`** (`n = 15` strictly unseen species).

Compact committed summaries and calibrated VLM judge JSONs live in [`benchmarks/v2/baselines/`](../benchmarks/v2/baselines/README.md); the BP.6 design specification is in [`docs/bp6-model-v2.md`](bp6-model-v2.md).

---

## Executive Summary & Exit-Criteria Scorecard

**Bottom line:** Upgrading from BP.5 `Qwen3.5-4B` (`think=off`, `K=1`) to BP.6 **`Qwen3.5-9B` (`Q4_K_M`, bounded `<think>`, `K=3`)** at **\$0 local inference cost** (`$1.2442` total external API spend across the entire BP.6 campaign) delivered **new all-time local RubberPlant records across every primary `tasks.json` metric** — lifting `compile@3` to **`95.6%`** (`+2.2 pp`), `zero_warning`/`render_pass` to **`88.9%`** (`+11.1 pp`), `constraint_pass_all` by **`+50%` relative** (`0.178 → 0.267`, `12/45` on `grpo_v2_9b_step75`, `17/45` union across Stage 1 + Stage 2), `constraint_pass_mean` to **`0.577`** (`+11.2 pp`), calibrated VLM visual composite by **`+0.356` points** (`2.719 → 3.074` on `sft_v2_9b`), `param_edit` VLM composite to **`3.689`** (`5/15` `assert-all`, `4.000` Plausibility / `4.000` Fullness), `gen_unseen.json` `assert-mean` to **`0.623`** (`+9.7 pp`, `compile@3 = 93.3%` on GRPO), and `smoke.json` `K=3` to **`100%` `0-warn` / `100%` `generation` (`3/3`) / `0.556` `assert-all` / `0.824` `assert-mean`** with **`0` memorization flags**, **`0` winning-turn extraction errors**, and **`0` stray/unclosed `<think>` tags** — **while falling short of the aggressive BP.6 `>= 0.650` `assert-all` and `>= 3.400` VLM targets.**

| BP.6 Exit Criterion ([`bp6-model-v2.md` §1.2](bp6-model-v2.md#12-concrete-exit-targets-model-v2-vs-model-v1--frontier)) | BP.5 Model v1 Best (`4B`, `K=1`) | Frontier Ref (`neon` `xhigh` / `hydro` `med`*) | Best Local Model v2 Checkpoint (`9B`, `K=3`) | BP.6 Target | Status |
|---|---|---|---|---|---|
| `compile@3` (`tasks.json` / `gen_unseen.json`) | `0.933` / `0.867` | `1.000` / `1.000` | **`0.956`** (`sft_v2_9b`) / **`0.933`** (`grpo_step75`) | `>= 0.980` / `>= 0.950` | **Close** (+2.2 / +6.7 pp vs v1) |
| `zero_warning` & `render_pass` (`tasks` / `gen_unseen`) | `0.778` / `0.667` | `1.000` / `1.000` | **`0.889`** (`sft_v2_9b`) / **`0.733`** (`sft_v2_9b`) | `>= 0.950` / `>= 0.933` | **Improved** (+11.1 / +6.7 pp vs v1) |
| `constraint_pass_all` (`tasks.json`, `n=45`) | `0.178` (`8/45`) | `1.000` (`45/45`) | **`0.267`** (`12/45`, `grpo_step75`; `10/45` `sft_v2_9b`) | `>= 0.650` | **Gap** (+50% rel. vs v1; `17/45` union) |
| `constraint_pass_all` (`gen_unseen.json`, `n=15`) | `0.200` (`3/15`) | `0.933` (`14/15`)* | **`0.200`** (`3/15`, both; `5/15` union) | `>= 0.533` | **Gap** (matched v1 `all`; +9.7 pp `mean`) |
| `constraint_pass_mean` (`tasks` / `gen_unseen`) | `0.465` / `0.527` | `1.000` / `0.983` | **`0.577`** (`sft_v2_9b`) / **`0.623`** (`sft_v2_9b`) | `>= 0.800` / `>= 0.850` | **Improved** (+11.2 / +9.7 pp vs v1) |
| Calibrated VLM composite (`tasks` / `gen_unseen`) | `2.719` / `2.156` | `3.963` / `3.778`* | **`3.074`** (`sft_v2_9b`, `2.911` `grpo`) / **`2.089`** (both) | `>= 3.400` / `>= 3.200` | **Improved** (`+0.356` on `tasks`) |
| Memorization flags (`max_sim < 0.72`) | `0/15` / `0/15` | `0/15` / `0/15` | **`0/15`** (`0.591–0.614`) / **`0/15`** (`0.557–0.669`) | `0/15` / `0/15` | **Met** |
| Extraction errors (`tasks` + `gen_unseen`) | `0` | `0` | **`0`** on winning turns (`0` across all `178` GRPO calls; `3` discarded `K=3` SFT drafts) | `0` | **Met** (GRPO & all winning turns) |
| Thinking conciseness (`--reasoning-budget 512`) | N/A (`think=off`) | Up to `64k` tok | **`median 104–132` tok, `max 196` tok, `0` unclosed `<think>`** | `median <= 400`, `0` unclosed | **Met** |
| External paid API spend (all of BP.6) | \$3.5036 | \$141.89 (BP.4) | **\$1.2442** total spent | `<= $5.00` cap | **Met** (\$3.76 under cap) |

*\*`gen_unseen.json` frontier reference is `gemini:gemini-4-hydrogen` (`thinking_level="medium"`, `max_tokens=8192`).*

**Single biggest diagnostic lesson of BP.6:** Inspecting Turn-2 `<think>` traces revealed *exact* proof of why quantitative `param_edit` plateaued below `>= 0.650` even with bounded thinking enabled: training 2.0 epochs on **deterministic 4-line synthetic `<think>` templates** (`train_loss → 0.0154`) turned Turn-2 thinking into a rote checklist where the model literally wrote `crown_width 0.81x (-18.7%)` against a `+30%` target and still emitted `Every requested edit and preserved dimension passes -> accept. <ACCEPT/>` (`15/15` `param_edit` tasks accepted on Turn 2 across both checkpoints!). Meanwhile, Turn-1 GRPO (`grpo_v2_9b_step75`) proved that reinforcement over exact engine telemetry immediately lifts `param_edit` (`2/15 → 5/15` `assert-all`, `0.556 → 0.650` `assert-mean`) and `struct_edit` (`4/15 → 5/15`) while cutting total wall time by `-23%` — pointing directly to **rejection-sampled/distilled non-templated `<think>` traces + Turn-2 Critique GRPO** for Model v3 (§7).

---

## 1. BP.6 Campaign Scope, Training Runs & Spend Audit

### 1.1 Infrastructure & Pipeline Milestones Landed on `master`

1. **Phase A — Test-time Turn-1 best-of-$K$ verification (`#83`):** Added opt-in `--draft-candidates K` early-exit verification to `AgentRunner` and `rp-ai bench`, verifying each candidate against `rubberplant batch --json` in ~10 ms and immediately keeping the first zero-warning, in-budget, non-noop draft.
2. **BP.6 Spec (`#84`):** Locked [`docs/bp6-model-v2.md`](bp6-model-v2.md) following Phase A's `A1`/`A2`/`A3` RTX 4070 experiments (`sft_v1b_210` `K=3` on `gen_unseen` lifted `0-warn` `66.7% → 93.3%` and `assert-mean` `0.527 → 0.768`; zero-shot `9B` `think=1024` `K=3` proved `9B` + bounded thinking solves `3/6` `smoke.json` edits before fine-tuning).
3. **Thinking-mode synthetic dataset builder & validator (`#85`):** Added `--thinking` mode to `ml/src/rubberplant_ai/synth/` (`captions.py`, `builder.py`, `tokens.py`, `validate.py`) and built **`bp6_v2_9b`** (`6,000` train SFT / `360` dev / `1,000` GRPO / `2,228` PNGs, seed `4206`, `origin_counts`: `5,448` `synth_corpus` + `1,664` `corpus_train` + `248` `abop_example`; `sft_think_tokens` `min=54 / median=126 / max=196 <= 480`; `0` validation errors, `0` leaks, `$0.00` API spend). In `train.jsonl`, the `1,440` `critique` records contained `540` `param` Refine (`338` `ParamLetMulti` + `202` `ParamLetSingle`) vs. `147` `param` Accept (`79% / 21%`), with Turn 1 of `<ACCEPT/>` records marked `train=false` and zero `<think>` tags for bit-exact Qwen3.5 Jinja history parity.
4. **Bounded-thinking training harness & 9B Colab presets (`#86`):** Added `--enable-thinking` to `ml/training/` (`dataset.py` paired-sentinel Qwen3.5 Jinja loss masking, `sft_train.py`, `grpo_reward.py` decoupled `answer_tokens` + `think_tokens` shaping, `grpo_train.py` step-aligned 25-step peak checkpoint selection + intermediate merge-to-`Q4_K_M` export, and A100/G4 VRAM-adaptive Colab presets). Passed all 5 Stage 0 RTX 4070 `Qwen3.5-0.8B` thinking gates (Gate 1 `<think>\n` prefill masked to `-100`, Gate 2 `0` vision/projector LoRA params, Gate 3 `0` truncation at `22,528`, Gate 4 smoothed loss `0.3921 → 0.2324` with `0` NaN/Inf, Gate 5 `llama-server --reasoning-budget 512` live round-trip).

### 1.2 Trained Model v2 Checkpoints (Google Colab)

Both checkpoints trained **bf16 language-only LoRA** (`load_in_4bit=False`, `r=32`, `alpha=64`, **`86,556,672` trainable params = `0.9115%` of `9,496,370,416`**, **`0` vision/projector trainable params** verified by `audit_language_only_lora`) on `unsloth/Qwen3.5-9B`, merged to `bf16`, and exported to **`Q4_K_M`** (`5.43 GiB` / `5,832 MB` GGUF) paired locally with the untouched base `mmproj-BF16.gguf` (`921.7 MB`), running in **`6,987 / 8,188 MiB` VRAM** (`1,201 MiB` headroom) at `-c 32768 -ctk q8_0 -ctv q8_0 -fa on -np 1 --reasoning-budget 512`.

| Checkpoint | Dataset / Parent | Colab Hardware & Schedule | Key Training Telemetry | Notes |
|---|---|---|---|---|
| **`sft_v2_9b`** | `bp6_v2_9b`: `6,000` train / `360` dev (`2,228` PNGs; `1,200` `param_edit` / `1,440` `struct_edit` / `1,080` `generation` / `840` `repair` / `1,440` `critique`), seed `4206` | Colab **G4 (96 GB Blackwell)** (~7h 15m), `2.0` epochs (`750` steps, `lr=8e-5`, `bs=16`, `max_seq=22528`, `train_max_tokens=20,587`, `enable_thinking=True`) | `eval_loss`: `0.10047` (100) → `0.09085` (200) → **`0.09025` (300, min)** → `0.09140` (400) → `0.09457` (500) → `0.09450` (600) → `0.09656` (700) → `0.09659` (750); `train_loss`: `0.3646 → 0.0154` (mean `0.0599`) | Local `smoke.json` ablation proved final `step 750` (`0.889` `0-warn`, `0.333` `assert-all`, `0.631` `assert-mean`) decisively beat min-`eval_loss` `checkpoint-300` (`0.667` `0-warn`, `0.111` `assert-all`, `0.458` `assert-mean`) as the Stage 2 GRPO parent. |
| **`grpo_v2_9b_step75`** | Stage 2 GRPO initialized from merged bf16 **`sft_v2_9b`** (`grpo_train.jsonl`: `996/1,000` tasks after filtering `4` long starters; `prompt_max_tokens = 11,238 <= 14,336`) | Colab **A100-40GB** (`G=4, grad_accum=8`, `150` optimizer steps / `300` batches / `1,200` rollouts, `4` Native AOT CLI workers, `beta=0.04`, `lr=5e-6`, `max_comp=4608`, `enable_thinking=True`) | **6 step-aligned 25-step windows (`200` rollouts each, `0` anti-cheat hits across all `1,200` rollouts):**<br>W1 (`1–25`): `R=+1.0443`, `p_target=0.5232`, `pass=74.5%`, `think=145.3`<br>W2 (`26–50`): `R=+0.8965`, `p_target=0.4451`, `pass=70.5%`, `think=149.4`<br>**W3 (`51–75`, auto-selected peak `checkpoint-75`):** **`R=+1.0599`, `p_target=0.5261`, `pass=76.0%`, `think=142.3`**<br>W4 (`76–100`): `R=+1.0422`, `p_target=0.4975`, `pass=78.0%`, `think=148.7`<br>W5 (`101–125`): `R=+0.8832`, `p_target=0.4844`, `pass=66.0%`, `think=146.2`<br>W6 (`126–150`): `R=+1.0423`, `p_target=0.5000`, `pass=79.0%`, `think=147.6` | Auto-selected peak `checkpoint-75` merged cleanly to `Q4_K_M` GGUF (`Qwen3.5-9B-grpo_v2_9b_step75-Q4_K_M.gguf`). Lifted `smoke.json` `K=3` to `100%` `0-warn` / `0.556` `assert-all` / `0.824` `assert-mean` and set the new local `tasks.json` `assert-all` record (`12/45`, `0.267`) while cutting task-sum wall time by **`-22.9%`**. |

### 1.3 Complete BP.6 External Paid API Spend Audit

All dataset synthesis (`bp6_v2_9b`), Stage 0 local training, and all nine local RTX 4070 benchmark runs cost **\$0.00** in external API spend:

| Campaign Component | Scope | Actual Spend (USD) |
|---|---|---:|
| `sft_v2_9b` calibrated VLM judge (`tasks.json`, `n=45`) | `gemini:gemini-4-hydrogen` (`medium`), `40/45` rendered | \$0.5094 (`$0.509357`) |
| `sft_v2_9b` calibrated VLM judge (`gen_unseen.json`, `n=15`) | `gemini:gemini-4-hydrogen` (`medium`), `11/15` rendered | \$0.1239 (`$0.123949`) |
| `grpo_v2_9b_step75` calibrated VLM judge (`tasks.json`, `n=45`) | `gemini:gemini-4-hydrogen` (`medium`), `38/45` rendered | \$0.4903 (`$0.490338`) |
| `grpo_v2_9b_step75` calibrated VLM judge (`gen_unseen.json`, `n=15`) | `gemini:gemini-4-hydrogen` (`medium`), `10/15` rendered | \$0.1206 (`$0.120585`) |
| **Grand Total (BP.6 External Paid API)** | *(Google Colab Pro+ compute units separate)* | **\$1.2442** *(cap \$5.00)* |

---

## 2. Dev Iteration Progression (`benchmarks/v2/smoke.json`, `n = 9`, \$0 Local Inference)

All checkpoint selection and `K=1` vs. `K=3` ablations stayed strictly on frozen `benchmarks/v2/smoke.json` (`3` `param_edit`, `3` `struct_edit`, `3` `generation`; local RTX 4070 `Qwen3.5-9B-Q4_K_M` + `mmproj-BF16.gguf`, `temperature=0.2`, `--workers 1`):

| Checkpoint / Experiment | Thinking / `K` / `max_tok` | `compile@1` | `compile@3` | `0-warn` | `assert-all` | `assert-mean` | `param` / `struct` / `gen` `assert-mean` | Avg Turns (`Cand`) | Process Wall (Task-Sum) |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|
| Zero-Shot `9B` (BP.5 Mode D) | `off` / `K=1` / `3500` | 0.222 | 0.444 | 0.222 | 0.222 (2/9) | 0.222 | — | 2.78 (1.00) | 1,555.0s (1,552.3s) |
| Zero-Shot `9B` (BP.5 Mode E) | `1024` / `K=1` / `4500` | 0.556 | 0.556 | 0.444 | 0.111 (1/9) | 0.293 | — | 2.67 (1.00) | 1,698.3s (1,692.0s) |
| Zero-Shot `9B` (Phase A3) | `1024` / `K=3` / `4500` | — | 0.667 | 0.556 | 0.333 (3/9) | 0.450 | *(2/3 param, 1/3 struct, 0/3 gen pass)* | — | — |
| `sft_v2_9b` (`checkpoint-300` LoRA) | `512` / `K=1` / `5120` | 1.000 | 1.000 | 0.667 | 0.111 (1/9) | 0.458 | `0.583` / `0.167` / `0.625` | 2.33 (1.00) | 1,255.1s (1,242.1s) |
| `sft_v2_9b` (`step 750`, merged `Q4_K_M`) | `512` / `K=1` / `5120` | 0.889 | 0.889 | 0.889 | 0.333 (3/9) | 0.631 | `0.667` / `0.694` / `0.533` | 2.11 (1.00) | 992.1s (978.3s) |
| `sft_v2_9b` (`step 750`, merged `Q4_K_M`) | `512` / `K=3` / `5120` | **1.000** | **1.000** | 0.778 | 0.222 (2/9) | 0.580 | `0.667` / `0.806` / `0.267` | 2.22 (1.67) | 1,504.0s (1,494.2s) |
| `grpo_v2_9b_step75` (`Q4_K_M`) | `512` / `K=1` / `5120` | 0.667 | 0.889 | 0.889 | 0.111 (1/9) | 0.529 | `0.667` / `0.361` / `0.558` | 2.44 (1.00) | 1,087.5s (1,058.8s) |
| **`grpo_v2_9b_step75` (`Q4_K_M`)** | **`512` / `K=3` / `5120`** | **1.000** | **1.000** | **1.000** | **0.556** (5/9) | **0.824** | **`0.667` / `0.806` / `1.000`** | **2.00** (1.56) | **907.2s** (**893.5s**) |

**Dev takeaways:**
- **`step 750` decisively beat `checkpoint-300` (despite `checkpoint-300` having minimum `eval_loss` `0.09025`):** Evaluating `checkpoint-300` via runtime `--lora` confirmed BP.5's finding that SFT `eval_loss` bottoms well before `.rp` syntax and `StartGC`/`RP0301` durability saturate (`checkpoint-300` suffered `RP0206`, `RP0301`, and `RP0305` warnings and scored `0.111` `assert-all` / `0.458` `assert-mean`, vs. `step 750`'s `0.889` `0-warn`, `0.333` `assert-all`, and `0.631` `assert-mean`).
- **GRPO + `K=3` synergy:** On `smoke.json`, `grpo_v2_9b_step75` (`K=3`) hit **`9/9` (`100%`)** across `compile@1`, `compile@3`, `0-warn`, `budget`, and `render`, **`3/3` (`100%`)** `generation` `assert-all`, **`5/9` (`55.6%`)** overall `assert-all`, and **`0.824`** `assert-mean` — beating every prior local run while cutting `K=3` wall time **`-39.7%`** (`1,504.0s → 907.2s`).

---

## 3. Full Benchmark Results (`benchmarks/v2/tasks.json`, `n = 45`)

### 3.1 Overall Automated Metrics (`n = 45`)

| Model | Config (`Think` / `K`) | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | Avg Turns (`Cand`) | Output Tokens | Task-Sum Wall (Process Wall) | Inf. USD |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| *Frontier Ref:* `gemini-4-neon` | `xhigh` / `K=1` | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 (45/45) | 1.000 | 2.022 (1.00) | 2,191,445 | 14,611.1s | \$36.57 |
| *Frontier Ref:* `gemini-4-hydrogen` | `xhigh` / `K=1` | 0.911 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 (45/45) | 1.000 | 2.089 (1.00) | 2,747,928 | 10,899.6s | \$22.64 |
| BP.5 Zero-Shot `4B` (`Q5_K_M`) | `off` / `K=1` | 0.578 | 0.600 | 0.489 | 0.511 | 0.489 | 0.200 (9/45) | 0.335 | 2.556 (1.00) | 283,990 | 6,628.4s (3,349.6s) | **\$0.00** |
| BP.5 `sft_v1b_210` (`4B`, `Q5_K_M`) | `off` / `K=1` | **0.911** | 0.933 | 0.778 | 0.867 | 0.778 | 0.133 (6/45) | 0.465 | 2.244 (1.00) | **132,399** | **3,132.0s** *(resumed)* | **\$0.00** |
| BP.5 `grpo_v1` (`4B`, `Q5_K_M`) | `off` / `K=1` | 0.844 | 0.867 | 0.733 | 0.822 | 0.733 | 0.178 (8/45) | 0.420 | 2.356 (1.00) | 160,792 | 4,830.3s (2,529.9s) | **\$0.00** |
| **BP.6 `sft_v2_9b` (`9B`, `Q4_K_M`)** | **`512` / `K=3`** | **0.911** | **0.956** | **0.889** | **0.933** | **0.889** | 0.222 (10/45) | **0.577** | **2.178** (1.64) | 204,339 | 7,442.4s *(resumed)* | **\$0.00** |
| **BP.6 `grpo_v2_9b_step75` (`9B`, `Q4_K_M`)** | **`512` / `K=3`** | 0.889 | 0.911 | 0.844 | 0.889 | 0.844 | **0.267** (**12/45**) | 0.554 | 2.200 (**1.51**) | 211,087 | 5,737.8s (5,846.3s) | **\$0.00** |

*Note: `sft_v2_9b` on `tasks.json` was resumed cleanly via `--resume` after an overnight power outage at `41/45` tasks (`wall_time_total_s = 977.4s` in the baseline JSON reflects only the resumed 4-task tail; `overall.wall_time_s = 7,442.4s` is the exact cumulative 45-task wall time at `--workers 1`). Stage 2 `grpo_v2_9b_step75` ran uninterrupted in `5,846.3s` (`97.4 min` wall-clock, `5,737.8s` task-sum — **`-22.9%`** faster than `sft_v2_9b`).*

### 3.2 Per-Category Breakdown, `seen`/`unseen` Generation Split & Memorization Audit

| Slice (`n`) | Model | `compile@1` | `compile@3` | `0-warn` | `render` | `assert-all` | `assert-mean` | Avg `Cand` |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `param_edit` (`15`) | BP.5 `sft_v1b_210` (`4B`) / `grpo_v1` (`4B`) | 1.000 / 1.000 | 1.000 / 1.000 | 1.000 / 1.000 | 1.000 / 1.000 | 0.267 / 0.133 | 0.599 / 0.501 | 1.00 / 1.00 |
| `param_edit` (`15`) | **BP.6 `sft_v2_9b` (`9B`, `K=3`)** | **1.000** | **1.000** | **1.000** | **1.000** | 0.133 (2/15) | 0.556 | **1.00** |
| `param_edit` (`15`) | **BP.6 `grpo_v2_9b_step75` (`9B`, `K=3`)** | **1.000** | **1.000** | **1.000** | **1.000** | **0.333** (**5/15**) | **0.650** | **1.00** |
| `struct_edit` (`15`) | BP.5 `sft_v1b_210` (`4B`) / `grpo_v1` (`4B`) | 0.867 / 0.867 | 0.933 / 0.867 | 0.867 / 0.867 | 0.867 / 0.867 | 0.133 / 0.267 | 0.442 / 0.493 | 1.00 / 1.00 |
| `struct_edit` (`15`) | **BP.6 `sft_v2_9b` (`9B`, `K=3`)** | 0.800 | **0.933** | **0.933** | **0.933** | 0.267 (4/15) | **0.600** | 1.60 |
| `struct_edit` (`15`) | **BP.6 `grpo_v2_9b_step75` (`9B`, `K=3`)** | 0.800 | 0.867 | 0.867 | 0.867 | **0.333** (**5/15**) | 0.578 | 1.47 |
| `generation` (`15`) | BP.5 `sft_v1b_210` (`4B`) / `grpo_v1` (`4B`) | 0.867 / 0.667 | 0.867 / 0.733 | 0.467 / 0.333 | 0.467 / 0.333 | 0.000 / 0.133 | 0.354 / 0.266 | 1.00 / 1.00 |
| `generation` (`15`) | **BP.6 `sft_v2_9b` (`9B`, `K=3`)** | **0.933** | **0.933** | **0.733** | **0.733** | **0.267** (**4/15**) | **0.574** | 2.33 |
| `generation` (`15`) | **BP.6 `grpo_v2_9b_step75` (`9B`, `K=3`)** | 0.867 | 0.867 | 0.667 | 0.667 | 0.133 (2/15) | 0.435 | 2.07 |
| `gen` → `seen_subject` (`12`) | `sft_v2_9b` / `grpo_v2_9b_step75` | **1.000** / 0.833 | **1.000** / 0.833 | **0.750** / 0.667 | **0.750** / 0.667 | **0.250** (3/12) / 0.167 (2/12) | **0.568** / 0.446 | 2.42 / 1.92 |
| `gen` → `unseen_subject` (`3`) | `sft_v2_9b` / `grpo_v2_9b_step75` | 0.667 / **1.000** | 0.667 / **1.000** | 0.667 / 0.667 | 0.667 / 0.667 | **0.333** (1/3) / 0.000 (0/3) | **0.600** / 0.391 | 2.00 / 2.67 |

- **Memorization audit (`210` `train` references, threshold `>= 0.72` normalized structural similarity):** **`0/15` flagged** on both checkpoints — `sft_v2_9b` (`max_sim = 0.5910`), `grpo_v2_9b_step75` (`max_sim = 0.6143`).

### 3.3 Calibrated Automated VLM Visual Judge (`tasks.json`, `n = 45`, 1–5 Scale)

Scored identically to BP.4 and BP.5 (`gemini:gemini-4-hydrogen`, `thinking_level="medium"`, `temperature=0.0`, `anchors_v1_dev.png`, fail-closed `1/1/1` on unrendered tasks):

| Model | Rendered | Plausibility | Fidelity | Fullness & Organs | Composite (All 45) | Composite (Rendered) | `param_edit` (Ren) | `struct_edit` (Ren) | `generation` (Ren) | Judge USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| *Frontier:* `gemini-4-neon` (`xhigh`) | 45/45 | 3.956 | 3.978 | 3.956 | 3.963 | 3.963 | 3.889 (3.889) | 4.000 (4.000) | 4.000 (4.000) | \$0.6066 |
| *Frontier:* `gemini-4-hydrogen` (`xhigh`) | 45/45 | 3.933 | 4.000 | 3.867 | 3.933 | 3.933 | 3.911 (3.911) | 3.933 (3.933) | 3.956 (3.956) | \$0.5733 |
| BP.5 Zero-Shot `4B` (`think=off`) | 22/45 | 2.222 | 2.022 | 2.200 | 2.148 | 3.349 | 3.444 (3.619) | 1.867 (3.167) | 1.133 (2.000) | \$0.2914 |
| BP.5 `sft_v1b_210` (`4B`, `K=1`) | 35/45 | 3.000 | 2.222 | 2.933 | 2.719 | 3.210 | 3.622 (3.622) | 3.044 (3.359) | 1.489 (2.048) | \$0.4492 |
| BP.5 `grpo_v1` (`4B`, `K=1`) | 33/45 | 2.911 | 2.311 | 2.867 | 2.696 | 3.313 | 3.600 (3.600) | 2.933 (3.231) | 1.556 (**2.667**) | \$0.4313 |
| **BP.6 `sft_v2_9b` (`9B`, `K=3`)** | **40/45** | **3.267** | **2.644** | **3.311** | **3.074** | **3.333** | 3.667 (3.667) | **3.378** (**3.548**) | **2.178** (2.606) | \$0.5094 |
| **BP.6 `grpo_v2_9b_step75` (`9B`, `K=3`)** | 38/45 | 3.133 | 2.511 | 3.089 | 2.911 | 3.263 | **3.689** (**3.689**) | 3.200 (3.538) | 1.844 (2.267) | \$0.4903 |

- **Highlights:** `sft_v2_9b` is the **first local model to cross `3.0` calibrated VLM composite on `tasks.json` (`3.074`, `+0.356` over BP.5 best)**, lifting `struct_edit` to **`3.378` (`3.548` rendered)** and `generation` to **`2.178`** (`+0.689` over `sft_v1b_210`), including a perfect **`4/4/4`** visual score on `gen_windswept_coastal_pine` (`PASS(5/5)`). Meanwhile, `grpo_v2_9b_step75` set the **all-time local `param_edit` VLM record (`3.689`: `4.000` Plausibility / `3.067` Fidelity / `4.000` Fullness)** and **`struct_edit` Fidelity record (`2.733`)**, while trading off `generation` VLM (`2.178 → 1.844`) due to `2` extra unrendered tasks and slightly weaker foliage fullness on rendered drafts.

---

## 4. Strictly Unseen-Species Generation (`benchmarks/v2/gen_unseen.json`, `n = 15`)

All 15 species in `gen_unseen.json` (`10` held-out `test`-split concepts + `5` out-of-corpus novel species) have **zero** overlap with `corpus/` train, `synth_corpus/`, `tasks.json`, or `smoke.json`.

### 4.1 Overall Automated & VLM Judge Summary (`n = 15`)

| Model | `compile@1` | `compile@3` | `0-warn` | `budget` | `render` | `assert-all` | `assert-mean` | VLM Plaus / Fid / 3D | VLM Comp (Ren) | Mem. Flagged (Max Sim) | Inf. USD | Judge USD |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|---|---:|---:|
| *Frontier:* `gemini-4-hydrogen` (`med`) | 0.600 | 1.000 | 1.000 | 1.000 | 1.000 | 0.933 (14/15) | 0.983 | 3.733 / 3.933 / 3.667 | 3.778 (3.778 on 15) | 0/15 (0.5244) | \$1.5026 | \$0.1723 |
| BP.5 Zero-Shot `4B` (`K=1`) | 0.267 | 0.200 | 0.133 | 0.133 | 0.133 | 0.000 (0/15) | 0.055 | 1.133 / 1.133 / 1.133 | 1.133 (2.000 on 2) | 0/5 (0.4580) | **\$0.00** | \$0.0196 |
| BP.5 `sft_v1b_210` (`4B`, `K=1`) | **0.933** | 0.867 | 0.667 | **0.800** | 0.667 | **0.200** (3/15) | 0.527 | **2.200** / **2.133** / **2.133** | **2.156** (**2.733** on 10) | 0/15 (0.5912) | **\$0.00** | \$0.1142 |
| BP.5 `grpo_v1` (`4B`, `K=1`) | 0.533 | 0.533 | 0.267 | 0.400 | 0.267 | 0.133 (2/15) | 0.233 | 1.467 / 1.600 / 1.267 | 1.444 (2.667 on 4) | 0/15 (0.6133) | **\$0.00** | \$0.0463 |
| **BP.6 `sft_v2_9b` (`9B`, `K=3`)** | 0.867 | 0.800 | **0.733** | **0.800** | **0.733** | **0.200** (3/15) | **0.623** | 2.067 / 2.067 / **2.133** | 2.089 (2.485 on 11) | 0/15 (0.5570) | **\$0.00** | \$0.1239 |
| **BP.6 `grpo_v2_9b_step75` (`9B`, `K=3`)** | 0.867 | **0.933** | 0.667 | **0.800** | 0.667 | **0.200** (3/15) | 0.573 | 2.000 / **2.133** / **2.133** | 2.089 (2.633 on 10) | 0/15 (0.6686) | **\$0.00** | \$0.1206 |

*Note: For reference, Phase A2 (`sft_v1b_210` `4B` + `K=3`, unjudged dev check in [`bp6-model-v2.md` §1.1](bp6-model-v2.md#11-what-bp5-model-v1--phase-a-83-proved)) hit `0.933` `0-warn` and `0.768` `assert-mean` on `gen_unseen.json`, showing that `bp6_v2_9b`'s smaller `generation` slice (`18%` vs. `v1b`'s `22%` / `v1c`'s `20%`) and `RP0305` `ContourSides` warnings left clear headroom on strictly unseen species despite `9B`'s stronger rendered fidelity (`0.850–0.859` `assert-mean` conditional on rendering).*

### 4.2 Paired 15-Task `gen_unseen.json` Matrix

Cell format: `` `STATUS(passed/total, final_status)` (Plaus/Fid/3D) `` where `(1/1/1)` is fail-closed skip on unrendered tasks.

| # | Task ID | BP.5 `sft_v1b_210` (`4B`, `K=1`) | BP.6 `sft_v2_9b` (`9B`, `K=3`) | BP.6 `grpo_v2_9b_step75` (`9B`, `K=3`) | `gemini-4-hydrogen` (`med`) |
|---:|---|---|---|---|---|
| 1 | `unseen_gen_pyramidal_fir` | `FAIL(5/8, accepted)` (3/2/3) | `ERR(0/8, failed)` (1/1/1) | `FAIL(6/8, refined)` (2/3/3) | `PASS(8/8, accepted)` (4/4/4) |
| 2 | `unseen_gen_orchard_apple` | `ERR(0/10, failed)` (1/1/1) | `FAIL(4/10, refined)` (3/2/3) | **`PASS(10/10, accepted)`** (4/4/4) | `PASS(10/10, accepted)` (4/4/4) |
| 3 | `unseen_gen_pergola_wisteria` | `FAIL(5/6, refined)` (2/2/2) | `FAIL(5/6, accepted)` (2/2/2) | `ERR(0/6, failed)` (1/1/1) | `PASS(6/6, refined)` (4/4/3) |
| 4 | `unseen_gen_banana_clump` | `ERR(0/7, failed)` (1/1/1) | `FAIL(6/7, refined)` (3/3/4) | `FAIL(4/7, refined)` (2/2/3) | `PASS(7/7, accepted)` (4/4/4) |
| 5 | `unseen_gen_hartstongue_fern` | `PASS(6/6, accepted)` (2/2/2) | `FAIL(5/6, accepted)` (2/3/3) | `ERR(0/6, failed)` (1/1/1) | `PASS(6/6, refined)` (4/4/4) |
| 6 | `unseen_gen_compound_umbel` | `PASS(5/5, accepted)` (3/2/2) | **`PASS(5/5, accepted)`** (3/2/3) | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, accepted)` (4/4/4) |
| 7 | `unseen_gen_trailing_gourd` | `ERR(0/8, failed)` (1/1/1) | `FAIL(7/8, refined)` (2/2/2) | `ERR(0/8, failed)` (1/1/1) | `FAIL(6/8, repaired)` (3/3/2) |
| 8 | `unseen_gen_papyrus_clump` | `PASS(5/5, accepted)` (4/4/3) | `ERR(0/5, failed)` (1/1/1) | **`PASS(5/5, refined)`** (4/4/4) | `PASS(5/5, accepted)` (4/4/4) |
| 9 | `unseen_gen_mangrove_props` | `FAIL(0/5, refined)` (2/2/2) | `FAIL(4/5, refined)` (2/2/2) | `FAIL(4/5, accepted)` (2/2/2) | `PASS(5/5, accepted)` (4/4/4) |
| 10 | `unseen_gen_gnarled_olive` | `FAIL(7/8, accepted)` (2/3/2) | `FAIL(7/8, accepted)` (3/3/2) | `ERR(0/8, failed)` (1/1/1) | `PASS(8/8, refined)` (4/4/4) |
| 11 | `unseen_gen_hydrangea_shrub` | `ERR(0/8, failed)` (1/1/1) | `FAIL(7/8, refined)` (2/2/3) | `FAIL(7/8, accepted)` (3/2/3) | `PASS(8/8, accepted)` (4/4/4) |
| 12 | `unseen_gen_ginkgo_tree` | `FAIL(5/6, accepted)` (4/3/4) | **`PASS(6/6, accepted)`** (2/3/2) | `FAIL(5/6, accepted)` (2/2/2) | `PASS(6/6, refined)` (4/4/4) |
| 13 | `unseen_gen_giant_sequoia` | `ERR(0/9, failed)` (1/1/1) | `ERR(0/9, failed)` (1/1/1) | `FAIL(8/9, refined)` (2/3/2) | `PASS(9/9, refined)` (3/4/4) |
| 14 | `unseen_gen_monstera_clump` | `FAIL(7/8, accepted)` (3/3/4) | `ERR(0/8, failed)` (1/1/1) | `FAIL(7/8, accepted)` (2/2/2) | `PASS(8/8, refined)` (3/4/3) |
| 15 | `unseen_gen_joshua_tree` | `FAIL(6/7, accepted)` (3/4/3) | **`PASS(7/7, accepted)`** (3/3/2) | **`PASS(7/7, refined)`** (2/3/2) | `PASS(7/7, refined)` (3/4/3) |

**Notable unseen-species highlights:**
- **Frontier-matching perfect visual scores on unseen species:** `grpo_v2_9b_step75` earned perfect **`4/4/4`** VLM grades on both `unseen_gen_orchard_apple` (`PASS(10/10, accepted)`) and `unseen_gen_papyrus_clump` (`PASS(5/5, refined)`), matching `gemini-4-hydrogen` (`med`).
- **One-assertion near-misses dominate rendered failures:** Across the two `9B` checkpoints, `5/15` distinct unseen species achieved `100%` `assert-all`, and `12` rendered task-runs across `10` species (`9` additional species beyond the `5/15` union, plus `ginkgo_tree` on GRPO) missed by **only 1 assertion** (`banana_clump` 6/7 VLM `3/3/4`, `trailing_gourd` 7/8 — ahead of `gemini-4-hydrogen`'s 6/8 — `giant_sequoia` 8/9, `hydrangea_shrub` 7/8 on both, `gnarled_olive` 7/8, `monstera_clump` 7/8, `mangrove_props` 4/5 on both, `pergola_wisteria` 5/6, `hartstongue_fern` 5/6, `ginkgo_tree` 5/6). Conditional on rendering, BP.6 `assert-mean` reached **`0.850`** (`sft_v2_9b`, 11 rendered) and **`0.859`** (`grpo_v2_9b_step75`, 10 rendered).

---

## 5. Deep Diagnostic, Thinking-Discipline & Root-Cause Analysis

### 5.1 Thinking Discipline & Output Conciseness Audit

Bounded thinking worked **mechanically as designed** across all four milestone runs (`120` total evaluations, `269` winning turns, `355` total LLM calls including rejected `K=3` draft candidates):

| Run | Winning Turns (All Calls) | Think Est. Tok (`min / med / p90 / max`) | Stray / Unclosed `<think>` | Winning-Turn Extract / Cap Hits | All-Call `>= 5120` Cap Hits | Max Single-Call Output Tok (`Selected Max`) |
|---|---:|---|---:|---:|---:|---:|
| `sft_v2_9b` (`tasks.json`) | 98 (127) | `48 / 130 / 157 / 195` | `0` / `0` | `0` / `0` | `1`* (`sel=False`) | `5,120`* (`4,120` selected) |
| `sft_v2_9b` (`gen_unseen.json`) | 35 (50) | `57 / 106 / 138 / 161` | `0` / `0` | `0` / `0` | `2`* (`sel=False`) | `5,120`* (`2,811` selected) |
| `grpo_v2_9b_step75` (`tasks.json`) | 99 (122) | `57 / 132 / 160 / 196` | `0` / `0` | `0` / `0` | **`0`** | **`4,150`** (`4,150` selected) |
| `grpo_v2_9b_step75` (`gen_unseen.json`) | 37 (56) | `49 / 104 / 138 / 164` | `0` / `0` | `0` / `0` | **`0`** | **`3,123`** (`2,613` selected) |

*\*All `3` calls reaching `5,120` tokens on `sft_v2_9b` (`gen_tulip_bouquet` cand 0, `unseen_gen_pergola_wisteria` cand 0, `unseen_gen_papyrus_clump` cand 2) were discarded Turn-1 draft candidates (`selected=False`) caught cleanly by `--draft-candidates 3`. Stage 2 GRPO eliminated all `5,120`-token cap hits completely (`0/178` calls).*

### 5.2 Why Model v2 Still Plateaued Below `0.650` `assert-all` (3 Root Causes)

1. **Rote Templated `<think>` Overfitting Broke Turn-2 Quantitative Critique (Primary Bottleneck):**
   Despite `bp6_v2_9b/train.jsonl` dedicating **`79%`** of `param` critique records (`540` Refine vs. `147` Accept) to undershoot refinement, **both `sft_v2_9b` and `grpo_v2_9b_step75` emitted `<ACCEPT/>` on `15/15` (`100%`) of `tasks.json` `param_edit` tasks** (and `13/13` critiqued out of `14` rendered `struct_edit` tasks on `sft_v2_9b`, `11/13` critiqued on `grpo_v2_9b_step75`), while actively refining `generation` on Critique turns (`5/11` critiqued on `tasks` and `6/12` critiqued / `5/11` final-rendered on `gen_unseen` for `sft_v2_9b`; `5/10` and `5/10` critiqued for `grpo_v2_9b_step75`).
   Actual Turn-2 `<think>` traces from `grpo_v2_9b_step75` expose the exact mechanism:

   ```text
   [param_apple_wider_vase] Turn-2 <think> (request: "at least 30% wider"):
   1. Checking Turn-1 telemetry against starter for: Open up the orchard apple tree into a noticeably wider vase canopy (at least 30% wider in both crown width and visible upper-canopy silhouette)...
   2. Observed ratios: height 1.02x (+2.2%), crown_width 0.81x (-18.7%), width_max 1.00x, gc=514, 0 warnings.
   3. Visual check of the contact sheet confirms balanced 3D spread with no artifacts.
   4. Every requested edit and preserved dimension passes -> accept.
   -> Output: <ACCEPT/>
   ```

   Identical behavior occurred on `param_oak_wider_crown` (read `crown_width 0.86x (-14.7%)` for a `+35%` request → emitted `<ACCEPT/>`) and `param_wisteria_longer_racemes` (`total_segment_length` ratio `1.119` vs `1.120` — `0.1%` shy → emitted `<ACCEPT/>`). Because SFT trained for `2.0` epochs (`train_loss → 0.0154`) on deterministic 4-line synthetic `<think>` templates (`126`-token median), `9B` memorized the shallow surface cue distinguishing synthetic undershoot prompts from self-authored Turn-1 summaries instead of actually evaluating the arithmetic inequality `0.81 < 1.30`, and compressed its native reasoning budget from `~400–800` tokens (in Phase A3) down to `~104–132` rote tokens.

2. **Turn-1-Only GRPO Lifted Edits (`param`/`struct`) While Slightly Trading Off `generation` Reliability:**
   - Stage 2 GRPO (`grpo_v2_9b_step75`) delivered a clear win on Turn-1 quantitative edits — jumping `tasks.json` `param_edit` `assert-all` from **`13.3% → 33.3%`** (`2/15 → 5/15`) and `assert-mean` **`0.556 → 0.650`**, lifting `struct_edit` `assert-all` **`26.7% → 33.3%`** (`4/15 → 5/15`), setting the all-time local `tasks.json` `assert-all` record (**`12/45`, `26.7%`**), and cutting wall time **`-22.9%`**.
   - However, because GRPO ran only on single-turn Turn-1 Draft (`G=4` on A100-40GB, `350` param / `350` struct / `300` gen before filtering), it **never trained Turn-2 Critique** and slightly traded off `generation` `0-warn` (`73.3% → 66.7%` on both `tasks.json` and `gen_unseen.json`), pulling `tasks.json` overall VLM composite slightly below Stage 1 (`3.074 → 2.911`).

3. **Remaining `RP0xxx` & Assertion Failure Funnel (`tasks.json` + `gen_unseen.json`):**
   - **Unrendered failures on `sft_v2_9b` (`5/45` `tasks` + `4/15` `gen_unseen`):** `3` `RP0305` (GC nesting / `ContourSides` inside active GC), `2` `RP0001` (syntax), `2` `RP0004` (invalid token in module string), `1` `RP0113` (declaration after rules), `1` `RP0206`+`RP0301` (module budget + unreachable rule).
   - **Unrendered failures on `grpo_v2_9b_step75` (`7/45` `tasks` + `5/15` `gen_unseen`):** **`5` `RP0305`** (`4` of which were **`cannot change ContourSides inside an active generalized cylinder`** and `1` unclosed `StartGC`), `2` `RP0001`, `1` `RP0010` (mixed `when`/`weight`), `1` `RP0011` (bare number in module string), `1` `RP0103` (unknown name), `1` `RP0205` (negative width), `1` `RP0206` (module budget). Notice how **`ContourSides` inside an active `StartGC`** became the #1 single warning code (`4/12` unrendered failures on GRPO!).
   - **Rendered assertion misses on `grpo_v2_9b_step75` (`tasks.json`, `26` rendered non-passing tasks):** `19` `stats_range` (`14` in `generation`, `4` `struct_edit`, `1` `param_edit`), `9` `source_contains_token` (all in `struct_edit`), `8` `stats_ratio_vs_starter` (`param_edit`, down from `12` on `sft_v2_9b`), `6` `silhouette_width_ratio_vs_starter` (`param_edit`), `3` `query_boundary_response`, `2` `stats_delta_vs_starter`, `2` `multi_seed_distinct`, `2` `branch_order_growth`, `2` `silhouette_band_ratio`.

### 5.3 Local RTX 4070 Runtime & Blind Human Grading Galleries

- **Runtime (`--workers 1`, `Q4_K_M`, `6,987 / 8,188 MiB` VRAM, `-c 32768 -ctk q8_0 -ctv q8_0 -fa on`):** `grpo_v2_9b_step75` averaged **`127.5s` / task** task-sum (`95.6 min` task-sum / `97.4 min` process wall, `1.51` drafts/task, `1.00` draft/task on `param_edit`) and **`168.9s` / task** task-sum (`42.2 min` task-sum / `43.8 min` process wall, `2.27` drafts/task). That is **`~3.3×` faster per task** than unfine-tuned Phase A3 (`~7 min/task`), though still well above a `< 10 min` interactive target at 9B single-slot bandwidth.
- **Blind human grading galleries (zero VLM scores shown):** Generated locally (gitignored under `ml/runs/`) for direct visual inspection against BP.4 frontier and BP.5 Model v1 galleries:
  - `ml/runs/bp6_sft_v2_9b_tasks_k3/blind_gallery.html`
  - `ml/runs/bp6_sft_v2_9b_gen_unseen_k3/blind_gallery.html`
  - `ml/runs/bp6_grpo_v2_9b_step75_tasks_k3/blind_gallery.html`
  - `ml/runs/bp6_grpo_v2_9b_step75_gen_unseen_k3/blind_gallery.html`

---

## 6. Paired 45-Task Matrix (`benchmarks/v2/tasks.json`)

Cell format: `` `STATUS(passed/total, final_status)` (Plaus/Fid/3D) `` where `(Plaus/Fid/3D)` are calibrated automated VLM judge scores (`1/1/1` = deterministic fail-closed skip on unrendered tasks). Across `sft_v2_9b` and `grpo_v2_9b_step75`, **`17/45` distinct tasks** achieved `100%` `assert-all` (`5` `param_edit`, `6` `struct_edit`, `6` `generation`).

| # | Task ID | Category | BP.5 `sft_v1b_210` (`4B`) | BP.5 `grpo_v1` (`4B`) | BP.6 `sft_v2_9b` (`9B`, `K=3`) | BP.6 `grpo_v2_9b_step75` (`9B`, `K=3`) |
|---:|---|---|---|---|---|---|
| 1 | `param_fir_wider_crown` | `param_edit` | `FAIL(1/3, accepted)` (4/2/4) | `PASS(3/3, accepted)` (4/4/4) | `FAIL(2/3, accepted)` (4/4/4) | `FAIL(1/3, accepted)` (4/2/4) |
| 2 | `param_fir_narrower_spire` | `param_edit` | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/3/4) | **`PASS(3/3, accepted)`** (4/4/4) |
| 3 | `param_apple_wider_vase` | `param_edit` | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) |
| 4 | `param_apple_thick_trunk` | `param_edit` | `PASS(2/2, accepted)` (4/4/4) | `FAIL(1/2, accepted)` (4/4/4) | **`PASS(2/2, accepted)`** (4/4/4) | **`PASS(2/2, accepted)`** (4/4/4) |
| 5 | `param_wisteria_longer_racemes` | `param_edit` | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(3/4, accepted)` (4/4/4) |
| 6 | `param_azalea_compact_mound` | `param_edit` | `FAIL(2/5, accepted)` (4/2/4) | `FAIL(3/5, accepted)` (4/3/4) | **`PASS(5/5, accepted)`** (4/4/4) | **`PASS(5/5, accepted)`** (4/4/4) |
| 7 | `param_banana_tall_broad` | `param_edit` | `FAIL(3/4, accepted)` (4/3/4) | `FAIL(3/4, accepted)` (4/3/4) | `FAIL(3/4, accepted)` (4/3/4) | **`PASS(4/4, accepted)`** (4/4/4) |
| 8 | `param_hartstongue_dense_rosette` | `param_edit` | `FAIL(2/3, accepted)` (4/3/4) | `FAIL(1/3, accepted)` (4/3/4) | `FAIL(1/3, accepted)` (4/3/4) | `FAIL(2/3, accepted)` (4/3/4) |
| 9 | `param_papyrus_tall_fireworks` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `FAIL(1/4, accepted)` (4/3/4) | `FAIL(3/4, accepted)` (4/4/4) | **`PASS(4/4, accepted)`** (4/4/4) |
| 10 | `param_umbel_wide_denser` | `param_edit` | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) |
| 11 | `param_gourd_sprawl_big_fruit` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) |
| 12 | `param_mangrove_deeper_roots` | `param_edit` | `FAIL(1/3, refined)` (4/2/4) | `FAIL(1/3, refined)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) |
| 13 | `param_olive_thick_broad` | `param_edit` | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(1/4, accepted)` (4/2/4) | `FAIL(2/4, accepted)` (4/3/4) | `FAIL(2/4, accepted)` (4/3/4) |
| 14 | `param_oak_wider_crown` | `param_edit` | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) | `FAIL(1/3, accepted)` (4/2/4) |
| 15 | `param_pine_steeper_droop` | `param_edit` | `PASS(2/2, accepted)` (4/4/4) | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) |
| 16 | `struct_fir_stochastic` | `struct_edit` | `PASS(3/3, accepted)` (4/2/4) | `PASS(3/3, accepted)` (4/2/4) | `ERR(0/3, failed)` (1/1/1) | `ERR(0/3, failed)` (1/1/1) |
| 17 | `struct_apple_stochastic` | `struct_edit` | `FAIL(1/3, accepted)` (4/2/4) | `ERR(0/3, failed)` (1/1/1) | **`PASS(3/3, accepted)`** (4/2/4) | **`PASS(3/3, accepted)`** (4/4/4) |
| 18 | `struct_umbel_poly_to_cup_gc` | `struct_edit` | `FAIL(2/5, accepted)` (4/2/4) | `PASS(5/5, accepted)` (4/4/3) | `FAIL(2/5, accepted)` (4/2/4) | **`PASS(5/5, refined)`** (4/4/4) |
| 19 | `struct_papyrus_add_subrays` | `struct_edit` | `ERR(0/2, failed)` (1/1/1) | `FAIL(0/2, refined)` (2/2/2) | `FAIL(1/2, accepted)` (4/2/4) | **`PASS(2/2, accepted)`** (4/4/4) |
| 20 | `struct_fir_crown_prune_qp` | `struct_edit` | `FAIL(1/3, accepted)` (3/4/3) | `FAIL(2/3, accepted)` (4/4/3) | `FAIL(2/3, accepted)` (4/4/4) | `FAIL(2/3, accepted)` (3/4/3) |
| 21 | `struct_apple_add_fn_taper` | `struct_edit` | `FAIL(1/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) | `FAIL(1/2, accepted)` (4/4/4) | `FAIL(1/2, accepted)` (4/4/4) |
| 22 | `struct_banana_add_stochastic` | `struct_edit` | `FAIL(1/3, accepted)` (4/2/4) | `ERR(0/3, failed)` (1/1/1) | `FAIL(2/3, accepted)` (4/2/4) | `FAIL(2/3, accepted)` (4/2/4) |
| 23 | `struct_hartstongue_add_as_seasonal` | `struct_edit` | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) | **`PASS(2/2, accepted)`** (4/2/4) | **`PASS(2/2, accepted)`** (4/2/4) |
| 24 | `struct_mangrove_add_stochastic_roots` | `struct_edit` | `ERR(0/4, failed)` (1/1/1) | `FAIL(2/4, accepted)` (4/2/4) | `FAIL(2/4, accepted)` (4/4/4) | `ERR(0/4, failed)` (1/1/1) |
| 25 | `struct_oak_add_secondary_twigs` | `struct_edit` | `FAIL(1/2, accepted)` (4/2/4) | `FAIL(1/2, accepted)` (4/2/4) | **`PASS(2/2, accepted)`** (4/4/4) | `FAIL(1/2, accepted)` (4/2/4) |
| 26 | `struct_oak_poly_to_contourcup` | `struct_edit` | `PASS(5/5, accepted)` (4/4/3) | `PASS(5/5, accepted)` (4/4/3) | **`PASS(5/5, accepted)`** (4/4/3) | **`PASS(5/5, accepted)`** (3/4/3) |
| 27 | `struct_willow_ground_prune_qp` | `struct_edit` | `FAIL(3/4, accepted)` (4/3/4) | `FAIL(1/4, accepted)` (2/2/2) | `FAIL(1/4, accepted)` (3/2/4) | `FAIL(3/4, accepted)` (4/3/4) |
| 28 | `struct_shrub_stochastic_as_berries` | `struct_edit` | `FAIL(2/7, accepted)` (4/2/4) | `FAIL(2/7, refined)` (4/2/4) | `FAIL(4/7, accepted)` (4/2/4) | `FAIL(1/7, accepted)` (4/2/4) |
| 29 | `struct_pine_add_fn_cones` | `struct_edit` | `FAIL(1/5, accepted)` (4/2/4) | `FAIL(1/5, accepted)` (4/2/4) | `FAIL(1/5, accepted)` (4/2/4) | `FAIL(1/5, refined)` (4/2/4) |
| 30 | `struct_vine_box_prune_qp` | `struct_edit` | `FAIL(2/4, accepted)` (3/2/2) | `FAIL(2/4, accepted)` (3/3/3) | `FAIL(3/4, repaired)` (4/3/4) | `FAIL(1/4, accepted)` (4/2/3) |
| 31 | `gen_flattop_acacia` | `generation` | `ERR(0/6, failed)` (1/1/1) | `ERR(0/6, failed)` (1/1/1) | `FAIL(4/6, refined)` (3/3/3) | `FAIL(3/6, refined)` (2/2/2) |
| 32 | `gen_sword_fern_gc` | `generation` | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) | `ERR(0/5, failed)` (1/1/1) |
| 33 | `gen_cascade_bonsai` | `generation` | `FAIL(4/5, accepted)` (2/2/2) | `ERR(0/5, failed)` (1/1/1) | `FAIL(3/5, refined)` (2/2/2) | `FAIL(4/5, refined)` (3/2/2) |
| 34 | `gen_fan_palm_crown` | `generation` | `ERR(0/4, failed)` (1/1/1) | `FAIL(1/4, refined)` (2/2/2) | **`PASS(4/4, accepted)`** (2/2/2) | `FAIL(2/4, accepted)` (2/2/3) |
| 35 | `gen_flowering_azalea_bush` | `generation` | `FAIL(4/5, accepted)` (3/2/2) | `PASS(5/5, accepted)` (2/3/3) | `FAIL(4/5, accepted)` (3/4/4) | `FAIL(3/5, refined)` (2/2/2) |
| 36 | `gen_bamboo_grove` | `generation` | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `FAIL(5/7, refined)` (2/2/2) | **`PASS(7/7, accepted)`** (2/3/2) |
| 37 | `gen_saguaro_cactus` | `generation` | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) |
| 38 | `gen_tulip_bouquet` | `generation` | `FAIL(6/7, accepted)` (2/2/2) | `ERR(0/7, failed)` (1/1/1) | **`PASS(7/7, accepted)`** (3/3/3) | `ERR(0/7, failed)` (1/1/1) |
| 39 | `gen_taproot_system` | `generation` | `FAIL(2/4, refined)` (2/2/2) | `ERR(0/4, failed)` (1/1/1) | `FAIL(2/4, accepted)` (2/2/2) | `FAIL(1/4, accepted)` (2/2/2) |
| 40 | `gen_clipped_dome_topiary` | `generation` | `FAIL(4/6, accepted)` (2/2/2) | `ERR(0/6, failed)` (1/1/1) | `FAIL(3/6, refined)` (2/2/3) | `FAIL(3/6, refined)` (2/2/2) |
| 41 | `gen_orchid_raceme` | `generation` | `FAIL(5/6, refined)` (2/2/2) | `ERR(0/6, failed)` (1/1/1) | `FAIL(5/6, accepted)` (2/3/2) | `ERR(0/6, failed)` (1/1/1) |
| 42 | `gen_baobab_tree` | `generation` | `ERR(0/8, failed)` (1/1/1) | `FAIL(7/8, accepted)` (3/4/3) | **`PASS(8/8, refined)`** (2/3/2) | `ERR(0/8, failed)` (1/1/1) |
| 43 | `gen_fruiting_vine_trellis` | `generation` | `ERR(0/7, failed)` (1/1/1) | `FAIL(6/7, refined)` (2/2/2) | `ERR(0/7, failed)` (1/1/1) | `FAIL(4/7, refined)` (2/2/2) |
| 44 | `gen_windswept_coastal_pine` | `generation` | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, refined)` (3/4/3) | **`PASS(5/5, accepted)`** (4/4/4) | `FAIL(4/5, accepted)` (3/2/2) |
| 45 | `gen_stochastic_winter_birch` | `generation` | `FAIL(6/7, accepted)` (2/2/2) | `ERR(0/7, failed)` (1/1/1) | `ERR(0/7, failed)` (1/1/1) | **`PASS(7/7, accepted)`** (4/2/4) |

---

## 7. Actionable Recommendations for Model v3

Ranked by expected impact on `assert-all` and VLM composite, directly grounded in BP.6's Turn-2 `<think>` traces and GRPO telemetry:

1. **Replace Deterministic `<think>` Templates With Rejection-Sampled Genuine Reasoning Traces:**
   BP.6 proved that deterministic 4-line `<think>` templates overfit by epoch 2 (`train_loss → 0.0154`), suppressing `9B`'s native arithmetic reasoning into rote `<ACCEPT/>` scripts. For Model v3, synthesize `<think>` via **rejection-sampled self-rollouts from unfine-tuned `Qwen3.5-9B`** (at \$0 local cost) and/or a small budget of frontier-distilled `train`-only trajectories — keeping only traces whose final `.rp` or `<ACCEPT/>`/Refine decision passes exact Native AOT assertions!
2. **Add Turn-2 Critique GRPO Over Real On-Policy Turn-1 Rollouts:**
   Stage 2 GRPO lifted Turn-1 `param_edit` (`2/15 → 5/15`) and `struct_edit` (`4/15 → 5/15`) immediately, but Turn 2 remained untouched by RL. Adding a dedicated Turn-2 Critique GRPO stage over real Turn-1 policy rollouts — rewarding `<ACCEPT/>` **only** when Turn-1 assertions already pass (`+1.0`) and penalizing false `<ACCEPT/>` when ratios miss (`-1.0`) while rewarding a Turn-2 refinement that crosses the threshold (`+1.5`) — directly attacks the `15/15` premature-accept failure mode.
3. **Target `RP0305` (`ContourSides` Inside Active GC) & Run `G = 8` Balanced GRPO:**
   Add explicit `RP0305` (`ContourSides` placement before `StartGC`, never inside an active cylinder) fault-injection examples to `RubberPlant.Synth` `FaultInject.fs`, balance `generation` sampling weight inside `grpo_train.jsonl`, and run `G = 8` on Colab G4/A100-80GB so `generation` `0-warn` rises alongside `param_edit`/`struct_edit` instead of trading off.
4. **Upgrade Local Test-Time Search & Throughput (`--lookup` + Best-of-$K$ Telemetry Ranking):**
   On edit tasks, `K=3` currently exits on the first clean-compiling candidate (`avg_draft_candidates = 1.00` on `param_edit`, so `K=3` never even sampled a 2nd candidate!). Extending `--draft-candidates` with an optional non-noop / telemetry-delta check plus `llama-server` prompt-lookup decoding (`--lookup`) for starter copy-through can improve both edit accuracy and RTX 4070 latency without retraining.
