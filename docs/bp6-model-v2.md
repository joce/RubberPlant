# BP.6 Specification: Model v2 (`Qwen3.5-9B`, Bounded Thinking & Peak-Selected GRPO)

**Status:** Implemented (`BP.6`; full local `Qwen3.5-9B` evaluation, Turn-2 `<think>` diagnostics, and Model v3 recommendations in [`bp6-v2-eval-report.md`](bp6-v2-eval-report.md)).
**Goal:** Train **Model v2** — a bf16 language-only LoRA fine-tune of **`Qwen/Qwen3.5-9B`** with **short bounded thinking (`~150–450` tokens)**, **quantitative Turn-2 Critique verification**, and **peak-selected Native AOT GRPO** — that runs **100% locally at \$0 inference API cost** on an **RTX 4070 Laptop (`8,188 MiB` VRAM, `Q4_K_M` + untouched base `mmproj-BF16.gguf`, `32k` quantized KV cache)** with Turn-1 best-of-$K$ (`--draft-candidates 3`), closing Model v1's quantitative editing and unseen-species gaps.

---

## 1. Empirical Motivation & Exit Targets

### 1.1 What BP.5 Model v1 + Phase A (`#83`) Proved

Before locking in Model v2's architecture, we ran three **\$0 local RTX 4070 experiments** (`A1`, `A2`, `A3`) using the opt-in Turn-1 early-exit best-of-$K$ verifier (`--draft-candidates 3`, merged in `#83`):

| Local RTX 4070 Experiment (\$0) | Suite (`n`) | `compile@3` | `0-warn` | `param_edit` Pass | `struct_edit` Pass | `gen` Pass | Overall `assert-all` | `assert-mean` |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| BP.5 `sft_v1b_210` (`4B`, `think=off`, `K=1`, `5.1k` tok) | `gen_unseen` (`15`) | `0.867` | `0.667` | — | — | `3/15` | `0.200` | `0.527` |
| **Phase A2:** `sft_v1b_210` (`4B`, `think=off`, `K=3`, `3.5k` tok) | `gen_unseen` (`15`) | **`1.000`** | **`0.933`** | — | — | **`4/15`** *(+6 at 1 miss)* | **`0.267`** | **`0.768`** |
| BP.5 `sft_v1b_210` (`4B`, `think=off`, `K=1`, `3.5k` tok) | `smoke` (`9`) | `0.889` | `0.778` | `0/3` | `0/3` | `1/3` | `0.111` | `0.514` |
| BP.5 `sft_v1b_210` (`4B`, `think=off`, `K=1`, `5.1k` tok) | `smoke` (`9`) | `1.000` | `1.000` | `0/3` | `0/3` | `2/3` | `0.222` | `0.631` |
| **Phase A1:** `sft_v1b_210` (`4B`, `think=off`, `K=3`, `3.5k` tok) | `smoke` (`9`) | `0.889` | `0.778` | `0/3` | `0/3` | `0/3` | `0.000` | `0.497` |
| BP.5 Zero-Shot `Qwen3.5-9B` (`think=1024`, `K=1`, `4.5k` tok) | `smoke` (`9`) | `0.556` | `0.444` | `1/3` | `0/3` | `0/3` | `0.111` | `0.293` |
| **Phase A3:** Zero-Shot `Qwen3.5-9B` (`think=1024`, `K=3`, `4.5k` tok) | `smoke` (`9`) | `0.667` | `0.556` | **`2/3`** | **`1/3`** | `0/3` | **`0.333`** | `0.450` |

Four findings directly dictate every BP.6 design decision:

1. **Test-time best-of-$K$ (`K=3`) is a permanent \$0 win on unseen generation (`A2`):** Averaging only `1.73` drafts/plant (`+27%` wall time), `K=3` lifted `sft_v1b_210` on strictly unseen species from `66.7% → 93.3%` `0-warn` (`14/15` rendered), `86.7% → 100%` `compile@3`, and `0.527 → 0.768` `assert-mean` (`0/15` memorization flags, `max_sim = 0.5657`).
2. **Turning thinking off (`enable_thinking=False`) caused Model v1's quantitative edit ceiling (`A1` vs. `A3`):** Even when fine-tuned `4B` compiled `100%` cleanly on `smoke.json`, it passed `0/6` edit tasks (`0/3` `param_edit`, `0/3` `struct_edit`), under-adjusting `let` values, copying starters verbatim (`smoke_struct_dragon_stochastic` hit `noop_starter` on all 3 tries), and prematurely emitting `<ACCEPT/>` on Turn 2.
3. **Unfine-tuned `Qwen3.5-9B` + bounded thinking already solves quantitative edits (`A3`):** Without any fine-tuning, `9B` + thinking + `K=3` passed **`3/6` edit tasks** (`2/3` `param_edit` — hitting `3/3` on `dragon_thick_tall` and actively refining Turn 2 to `4/4` on `lupine_taller_denser` — plus `1/3` `struct_edit` at `2/2` on `beech_add_twigs`). Its remaining failures were plain `.rp` compile errors (`RP0001`, `RP0002`, `RP0018`, `RP0019`, `RP0103`), unclosed `StartGC` warnings (`RP0305`), and `4,500`-token clipping on `conifer_drooping_larch.rp` (`smoke_param_larch_wider`) — the exact weaknesses SFT + `max_tokens=5120` eliminate.
4. **Hardware feasibility confirmed on RTX 4070 Laptop (`8,188 MiB` VRAM):** `Qwen3.5-9B-Q4_K_M` + untouched `mmproj-BF16.gguf` ran with **`32,768`-token context** in **`6,987 MiB` VRAM** (`6.82 GiB`, `1,201 MiB` headroom) using quantized KV cache (`-c 32768 -ctk q8_0 -ctv q8_0 -fa on -np 1`), resolving the `24k` Turn-3 context overflow (`25,440` prompt tokens) encountered during `A3`.

### 1.2 Concrete Exit Targets (Model v2 vs. Model v1 & Frontier)

All milestones are evaluated on the **frozen** `benchmarks/v2/` suites (`tasks.json`, `n=45`; `gen_unseen.json`, `n=15`) at **\$0 local inference cost** (`Qwen3.5-9B-Q4_K_M`, `--draft-candidates 3`, `--max-tokens 5120`, `--thinking-level low`, `--reasoning-budget 512`):

| Metric | Model v1 Best (`4B`, `K=1`) | Frontier Ref (`neon` `xhigh` / `hydro` `med`) | **BP.6 Model v2 Target (`9B`, `K=3`)** |
|---|---:|---:|---:|
| `compile@3` (`tasks.json` / `gen_unseen.json`) | `0.933` / `0.867` | `1.000` / `1.000` | **`>= 0.980` / `>= 0.950`** |
| `zero_warning` & `render_pass` (`tasks` / `gen_unseen`) | `0.778` / `0.667` | `1.000` / `1.000` | **`>= 0.950` / `>= 0.933`** |
| `constraint_pass_all` (`tasks.json`, `n=45`) | `0.178` (`8/45`) | `1.000` (`45/45`) | **`>= 0.650`** *(stretch `>= 0.800`)* |
| `constraint_pass_all` (`gen_unseen.json`, `n=15`) | `0.200` (`3/15`) | `0.933` (`14/15`) | **`>= 0.533`** (`>= 8/15`) |
| `constraint_pass_mean` (`tasks` / `gen_unseen`) | `0.465` / `0.527` | `1.000` / `0.983` | **`>= 0.800` / `>= 0.850`** |
| Calibrated VLM composite (`tasks` / `gen_unseen`) | `2.719` / `2.156` | `3.963` / `3.778` | **`>= 3.400` / `>= 3.200`** |
| Memorization flags (`max_sim < 0.72`) | `0/15` / `0/15` | `0/15` / `0/15` | **`0/15` / `0/15`** |
| Extraction errors (`tasks` + `gen_unseen`) | `0` | `0` | **`0`** |
| Thinking conciseness (under `--reasoning-budget 512`) | N/A (`think=off`) | Up to `64k` tok | **`median <= 400` tok, `0` unclosed `<think>`** |
| External paid API spend (all of BP.6) | \$3.50 | \$141.89 (BP.4) | **`<= $5.00` cap** (`~$1.30–$2.00` est.) |

---

## 2. Base Model, Precision & Hardware Budget

### 2.1 Base Model & Language-Only LoRA Invariant

- **Base checkpoint:** `unsloth/Qwen3.5-9B` (`~9.4B` total parameters including vision tower + projector).
- **Training precision:** **`bf16` LoRA (`load_in_4bit=False`)** — strictly preserving Qwen3.5 Gated DeltaNet (`GDN`) linear-attention precision (avoiding 4-bit QLoRA accuracy loss).
- **Frozen vision & projector invariant:** Identical to BP.5 (`finetune_vision_layers=False`, `finetune_multimodal_projector=False`, enforced by `audit_language_only_lora` and `audit_reloaded_lora_model` with **0 trainable vision/projector params**). This guarantees exact drop-in pairing of the merged fine-tuned language GGUF with the untouched base `mmproj-BF16.gguf` (`921.7 MB`, `C:\Users\jocel\models\qwen35-9b\mmproj-BF16.gguf`).

### 2.2 Training Hardware Requirements (Colab A100 Required)

| Environment | VRAM | Stage 1 SFT (`9B` bf16 LoRA) | Stage 2 GRPO (`9B` bf16 LoRA, `150` steps / `1,200` rollouts) | Local Inference (`Q4_K_M` + `mmproj-BF16.gguf`) |
|---|---:|---|---|---|
| **RTX 4070 Laptop** (Local) | `8,188 MiB` | Stage 0 `Qwen3.5-0.8B` smoke test only | No | **Yes** (`6,987 / 8,188 MiB` @ `-c 32768 -ctk q8_0 -ctv q8_0 -fa on -np 1`) |
| **Colab L4** | `24 GB` | **No** (`~18.8 GB` bf16 weights alone → OOM at `22k` ctx) | **No** | — |
| **Colab A100-40GB** | `40 GB` | **Yes** (`~29–33 GB` peak, `bs=1`, `ga=16`, ~2.5–3.5h / 750 steps) | **Yes — safe preset** (`G=4`, `ga=8` → `300` batches, `4` CLI workers, ~33–38 GB with fused/chunked logits, ~7–9h; use `--resume-from-checkpoint auto`) | — |
| **Colab A100-80GB** | `80 GB` | **Yes** (comfortable headroom, ~2–3h / 750 steps) | **Yes — preferred preset** (`G=8`, `ga=8` → `150` batches, `8` CLI workers, ~45–55 GB, ~3.5–5.5h) | — |

> **Operational guard:** Because `Qwen3.5-9B` in `bf16` cannot run on a 24 GB L4, both Colab notebooks (`colab_sft_qwen35.ipynb`, `colab_grpo_qwen35.ipynb`) check `torch.cuda.get_device_properties(0).total_memory` up front and fail fast with a clear message if Colab falls back to an L4 (`< 36 GB`), while automatically selecting `G=8` on `>= 70 GB` GPUs (A100-80GB) and `G=4, grad_accum=8` on `36–70 GB` GPUs (A100-40GB). On A100-40GB GRPO, fused/chunked Unsloth logits are required (unfused fp32 logits over `248,320` vocab × `4,608` completion tokens would otherwise add ~4.6 GB per tensor).

### 2.3 Local RTX 4070 Serving & Runtime Expectations

Export merged `bf16` weights to **`Q4_K_M`** (`5.68 GB`, exact size verified on `C:\Users\jocel\models\qwen35-9b\Qwen3.5-9B-Q4_K_M.gguf`) and pair with `mmproj-BF16.gguf`:

```text
llama-server -m Qwen3.5-9B-<variant>-Q4_K_M.gguf \
  --mmproj C:\Users\jocel\models\qwen35-9b\mmproj-BF16.gguf \
  --host 127.0.0.1 --port 8081 -ngl 99 \
  -c 32768 -ctk q8_0 -ctv q8_0 -fa on -np 1 \
  --reasoning-budget 512 --alias Qwen3.5-9B-<variant>-Q4_K_M
```

- **Benchmark flags:** `--draft-candidates 3 --max-tokens 5120 --thinking-level low --workers 1 --timeout 360`.
- **Expected local speed after SFT:** Unfine-tuned `9B` averaged ~7 min/task in `A3` because `7/9` tasks failed draft #1 clean verification (`6/9` exhausted `K=3` and ran 5 LLM calls, while `dragon_thick_tall` ran 4). Once SFT lifts Turn-1 clean pass rate above `90%` (so `K=3` averages `~1.1–1.2` drafts) and bounds thinking to `~150–450` tokens (under `--reasoning-budget 512`), typical latency drops to **~1.5–2.5 min/task** (`~45–90s` for generation).
- **Optional post-training speed check:** Test `llama-server` prompt-lookup / n-gram speculative decoding (`--lookup`) on edit tasks after Model v2 weights are frozen (purely inference-side, zero retraining).

---

## 3. Bounded Thinking Template & Loss-Masking Contract

Model v1 hardcoded `enable_thinking=False` across `ml/training/dataset.py`, `sft_train.py`, and `grpo_train.py`. Model v2 adds an explicit, opt-in **`--enable-thinking`** pipeline mode (default `False` so all BP.5 tests and v1 artifacts remain 100% reproducible) verified against the actual `tokenizer.chat_template` inside `Qwen3.5-9B-Q4_K_M.gguf` for **token-for-token parity** between SFT, GRPO, and `llama-server` inference:

### 3.1 Exact Turn Format, Multi-Turn History & Jinja Alignment

1. **Inference parity (`AgentRunner` + `llama-server`):**
   - `OpenAICompatClient` sends `chat_template_kwargs: {"enable_thinking": True}` when `--thinking-level low` is passed.
   - `llama-server` runs with `--reasoning-budget 512`, returning the scratchpad in `message.reasoning_content` and the post-`</think>` response in `message.content`.
   - On Turn 2 (Critique / Repair), `AgentRunner` appends **only** `completion.text` (`content`, **without** Turn 1's `<think>` block) to `history`.

2. **SFT record contract (`train.jsonl` / `sft_dev.jsonl` when built with `--thinking`):**
   - **All non-final assistant turns MUST have `train=false` and ZERO `<think>` tags:**
     - In Qwen3.5's Jinja `chat_template`, historical assistant turns (`loop.index0 <= ns.last_query_index`) have `<think>...</think>` stripped automatically.
     - Therefore, `--thinking` mode switches Turn 1 of Critique `<ACCEPT/>` records from `train=true` (BP.5 behavior in `builder.py:_assemble_accept` and `smoke_test_local.py`) to **`train=false` with zero `<think>` tags** — matching `repair`, Critique Refine, and `AgentRunner`'s real Turn-2 prompt history bit-for-bit! (Turn-1 draft training is already densely covered by the dedicated `param_edit`, `struct_edit`, and `generation` slices.)
   - **Every `train=true` (final) assistant turn** uses trimmed canonical formatting matching Qwen3.5 Jinja's `|trim` filter — starting with **exactly one** closed `<think>` block followed by `\n\n` and the standard Prompt Pack `v2` answer:

     ````text
     <think>
     <trimmed grounded scratchpad, ~120–280 tokens, hard cap <= 480 tokens>
     </think>

     <1–2 sentence summary>
     ```rp
     ...complete .rp source...
     ```
     ````

     *(Or, for Critique Accept turns: `<think>\n<trimmed metric & visual check>\n</think>\n\n<ACCEPT/>`.)*
   - **Prompt Pack `v2` remains frozen (identical SHA-256)** so all benchmark manifests and comparisons remain apples-to-apples with BP.4 and BP.5.

3. **Qwen3.5 Jinja prefill probe & paired-sentinel loss masking (`ml/training/dataset.py`):**
   - Verified directly on `Qwen3.5-9B`'s `tokenizer.chat_template`:
     - `add_generation_prompt=True, enable_thinking=True` emits `<|im_start|>assistant\n<think>\n`.
     - `add_generation_prompt=False` for `loop.index0 > ns.last_query_index` checks `if '</think>' in content`: when `</think>` is present it emits `<|im_start|>assistant\n<think>\n{think|trim}\n</think>\n\n{answer|trim}<|im_end|>`; when `</think>` is **absent** it unconditionally injects `<think>\n\n</think>\n\n`!
   - Consequently, `ml/training/dataset.py` MUST handle `enable_thinking=True` cleanly without breaking on that Jinja branch:
     - **Probe (`_detect_think_open_prefill`):** Probe with a **closed** thinking assistant message (`<think>\nTHINK_PROBE\n</think>\n\nANSWER_PROBE`) against `add_generation_prompt=True, enable_thinking=True` to detect the exact injected opening prefix (`"<think>\n"`). Never prepend `assistant_prefill` into `messages_to_hf_format` when `enable_thinking=True` (doing so would corrupt `train=false` historical turns).
     - **Paired-sentinel span alignment (`_find_char_span_by_sentinel`):** When `enable_thinking=True`, replace the trained assistant message with a paired closed sentinel `<think>\n{sent_think}\n</think>\n\n{sent_answer}` so Jinja takes its `</think>` branch instead of injecting `<think>\n\n</think>\n\n`. Locate the exact start right **after** `<|im_start|>assistant\n<think>\n` (masking the prompt-injected `<think>\n` to `-100`) and unmask the entire `{think}\n</think>\n\n{answer}<|im_end|>` span (plus any trailing turn-closing token) for cross-entropy loss.
     - **Verified in Stage 0 & unit tests:** Tested with both mock Qwen3.5 Jinja templates in `ml/tests/test_training_harness.py` and the real `Qwen3.5-0.8B` tokenizer in `smoke_test_local.py --enable-thinking`.

---

## 4. Upgraded Synthetic Dataset (`bp6_v2_9b`, \$0 API Cost)

Generated deterministically via **`rp-ai synth-build --thinking`** on the existing **210 locked `train` topologies** (`45` `corpus/` train + `165` `synth_corpus/`), keeping all BP.5 Option A cleanliness rules (zero `AlphaRename` / `abop_example` on `generation`, zero pre-compile `stats` leakage in Draft prose, zero overlap with `val`/`test`/`benchmarks/v2/`).

### 4.1 Dataset Scale & Slice Mix (`6,000` Train / `360` Dev / `1,000` GRPO)

| SFT Slice | BP.5 `v1c` Share | **BP.6 `v2` Share (`n=6,000`)** | Key Model v2 Upgrade |
|---|---:|---:|---|
| `param_edit` | `20%` (`1,200`) | **`20%` (`1,200`)** | Grounded `<think>` arithmetic: starter metric → target `%` → exact `let`/setting scaling factor & nonlinear coupling → budget check. |
| `struct_edit` | `24%` (`1,440`) | **`24%` (`1,440`)** | Grounded `<think>` structural plan: target rule(s), grammar invariants (`?P(_, _, _) -> empty;`, `weight` after `:`, balanced `StartGC`/`EndGC`, `fn` call site), preservation check. |
| `generation` | `20%` (`1,200`) | **`18%` (`1,080`)** | Grounded `<think>` species blueprint: silhouette proportions, branch orders, organ idioms (`StartGC`/`ContourCup`/polygons), explicit `b^d << 200k` budget check; zero `AlphaRename`/`abop_example`. |
| `repair` | `14%` (`840`) | **`14%` (`840`)** | Grounded `<think>` triage quoting exact `RP0xxx` code + line, oversampling BP.5/A3's top failures (`RP0305` unclosed `StartGC`, `RP0206` budget, `RP0018` `weight`, `RP0019` `empty`, `RP0103` arity). |
| `critique` | `22%` (`1,320`) | **`24%` (`1,440`)** | `25%` `<ACCEPT/>` (with Turn 1 `train=false`, zero `<think>`) / `75%` Refine, with **`>= 45%` of Refine episodes dedicated to `param_undershoot` & `param_noop`** so Turn-2 `<think>` explicitly compares `Deltas vs starter:` against the requested `%` target before deciding `<ACCEPT/>` vs. refining! |

### 4.2 Grounded `<think>` Scratchpad Design (Zero Hallucination, Zero API Spend)

All `<think>` blocks are synthesized deterministically in `ml/src/rubberplant_ai/synth/captions.py` directly from exact engine `before_stats`, `after_stats`, `MetadataJson`, AST symbol diffs, and `RP0xxx` diagnostics — guaranteeing **100% factual arithmetic** at **\$0.00 API cost**:

- **Anti-boilerplate diversity:** Each of the 5 slices uses 6–8 distinct natural scratchpad phrasing styles (varied ordering, wording, and concise bullet vs. compact prose) seeded deterministically so the model internalizes the *verification procedure* rather than memorizing a single canned template.
- **Strict length discipline:** Every generated `<think>` block targets **`120–280` tokens** (`<= 480` token hard gate via `estimate_text_tokens` in `rp-ai synth-validate`), teaching the model to finish thinking well inside the `512`-token inference budget.
- **Zero fenced blocks inside `<think>`:** Scratchpads reference symbols inline with single backticks only (never triple backticks/tildes), preventing parser ambiguity.
- **Concrete example (`critique` → `param_undershoot`):**

  ````text
  <think>
  Requested: widen crown_width by at least +28% while keeping height within +-15% and preserving structure.
  Telemetry check (Deltas vs starter): crown_width 3.10 -> 3.44 (+11.0%), height 5.21 -> 5.24 (+0.6%).
  Shortfall: +11.0% is well short of +28% (need >= 3.97). Do NOT accept.
  Fix: `bough_len` only moved 1.44 -> 1.62; increase `bough_len` further to 2.08 so radial span crosses +35% while trunk height stays stable.
  Safety check: `derivations` unchanged, StartGC/EndGC balanced, 0 warnings.
  </think>

  Turn 1 only widened the crown by +11.0%, short of the requested increase. Scaling `bough_len` further to `2.08` reaches the target canopy spread while preserving trunk height.
  ```rp
  ...
  ```
  ````

- **Concrete example (`critique` → `<ACCEPT/>`):**

  ```text
  <think>
  Requested: widen crown_width by at least +28% while keeping height near starter.
  Telemetry check: crown_width 3.10 -> 4.35 (+40.3%, meets >= +28%), height 5.21 -> 5.18 (-0.6%, preserved), 0 warnings, 3D silhouette balanced across all four views.
  All quantitative and botanical constraints are satisfied -> accept.
  </think>

  <ACCEPT/>
  ```

### 4.3 Updated Validation & Token Gates (`tokens.py`, `validate.py`)

Keep the two distinct token-budget layers explicitly separated:

- **Heuristic build-time pre-filters (`ml/src/rubberplant_ai/synth/tokens.py`, using `estimate_text_tokens` = `ceil(chars / 3.5)`):**
  - `MAX_ASSISTANT_TRAINED_TOKENS`: bump from `3,500 → 4,096` (accommodating `<= 480`-token `<think>` + full `.rp` code).
  - `MAX_SFT_TOTAL_TOKENS`: keep heuristic pre-filter tight (`11,500`, or up to `11,800` if needed for `<think>` headroom) so real Qwen3.5 BPE sequence lengths stay strictly under **`sft_train.py:--max-seq-length 22528`** (verified zero-truncation on the real `Qwen3.5-9B` tokenizer before Step 1).
  - `MAX_THINK_TOKENS`: **`480`** (measured with `tokens.py:estimate_text_tokens(think_body)`).
- **New `rp-ai synth-validate` checks (`validate.py` reads `thinking_mode` from `build_manifest.json`, with optional `--expect-thinking` CLI override):**
  1. Every non-final assistant message has `train=false` and contains **zero** `<think>` or `</think>` substrings.
  2. Every `train=true` (final) assistant message starts with `<think>\n`, contains **exactly one** `<think>` and **exactly one** `\n</think>\n\n`, has trimmed non-empty `think_body` with `estimate_text_tokens(think_body) <= 480`, and contains **zero** fenced code blocks (` ``` ` / `~~~`) inside `think_body`.
  3. Strip `<think>...</think>\n\n` **before** running `extract_response` on both Turn-2 critique accept checks and general response extraction; require clean `code` (or critique `accept`).
  4. Scan `think_body` on `generation` and generation-Critique records against `gen_banned_tokens` (`UNSEEN_BENCH_BANNED_TOKENS` + `gen_unseen_subjects.json`) alongside user prompts; preserve all existing two-level leakage gates (0 family/starter/eval overlap, normalized structural similarity `< 0.72` vs. all held-out starters/evals).

---

## 5. Training Pipeline (Stage 0 → Stage 1 SFT → Stage 2 Peak-Selected GRPO)

### 5.1 Stage 0 — Local RTX 4070 Thinking-Mode Smoke Test (`smoke_test_local.py`)

Before spending any Colab compute units, run a 20-step local bf16 LoRA smoke test on **`unsloth/Qwen3.5-0.8B`** using a 40-example `--thinking` smoke dataset (`rp-ai synth-build --smoke --thinking --no-render`, with `--enable-thinking --max-seq-length 22528`):

1. **Gate 1 (Thinking loss-mask audit):** Confirm `<think>\n` prefill is masked to `-100`, while `<think>` body, `</think>`, `.rp` code / `<ACCEPT/>`, and `<|im_end|>` have active loss; confirm `0` `<think>` tokens and `train=false` on all historical non-final assistant turns (including Critique `<ACCEPT/>` Turn 1).
2. **Gate 2 (Language-only LoRA audit):** Confirm `0` trainable vision/projector parameters (`audit_language_only_lora`).
3. **Gate 3 (Zero truncation):** Confirm `0` truncated sequences across all 5 slices at `--max-seq-length 22528`.
4. **Gate 4 (Convergence):** Confirm `loss_end < 0.7 * loss_start` across 20 steps with `0` NaN/Inf.
5. **Gate 5 (GGUF & `--reasoning-budget 512` round-trip):** Confirm exported model served via `llama-server --reasoning-budget 512` and queried with `--thinking-level low` cleanly populates `reasoning_content` and emits valid fenced `.rp` in `content`.

### 5.2 Stage 1 — Colab A100 bf16 LoRA SFT (`sft_v2_9b`)

- **Model:** `unsloth/Qwen3.5-9B`, `bf16` (`load_in_4bit=False`), language-only LoRA (`r=32`, `alpha=64`, `lora_dropout=0.0`).
- **Schedule:** **`2.0` epochs (`750` steps at `per_device_batch_size=1`, `grad_accum=16`)** — matching `v1b`'s durable 2.0-epoch syntax convergence rather than `v1c`'s under-trained `1.25` epochs — with cosine LR (`lr=8e-5`, 5% warmup, `adamw_8bit`), `--max-seq-length 22528`, `--enable-thinking`.
- **Checkpointing:** `save_steps=100`, `eval_steps=100`, **`save_total_limit=6`** synced to Google Drive on every save (retaining `checkpoint-200` through `checkpoint-700` plus `final_adapter` at `750`, so `checkpoint-300` — where BP.5 `eval_loss` bottomed — is never pruned!).
- **Stage 1 → Stage 2 Gate:** Export `sft_v2_9b` to `Q4_K_M` GGUF and evaluate locally on `benchmarks/v2/smoke.json` (`K=1` and `K=3`). Proceed to Stage 2 GRPO if `sft_v2_9b` achieves `>= 88.9%` `0-warn` on `smoke.json` and leaves measurable headroom on `assert-all` / `assert-mean`.

### 5.3 Stage 2 — Colab A100 Peak-Selected GRPO (`grpo_v2_9b`)

Initialized from the **merged bf16 `sft_v2_9b`** base (so `beta=0.04` KL anchors strictly to Stage 1 SFT, never zero-shot base), over the `~1,000`-task text-only CLI-only `grpo_train.jsonl` with `--enable-thinking`, **`--max-prompt-length 14336`**, **`--max-completion-length 4608`**, and `--starter-token-margin 900`:

1. **Thinking-aware reward engine (`ml/training/grpo_reward.py`):**
   - Add `enable_thinking: bool = False` flag (default `False` for v1 parity).
   - When `enable_thinking=True`:
     - **Strict `<think>...</think>` parser (`parse_thinking_completion`):** Handles both prompt-prefilled completions (where the prompt ends in `<think>\n`, so the completion starts inside `<think>` and closes with `</think>`) and standalone `<think>...</think>` completions. Rejects missing `</think>` OR duplicate/stray `<think>`/`</think>` tags in the post-`</think>` answer as **Gate 1 FAIL (`-1.00`)**.
     - **Post-`</think>` extraction:** Runs `extract_response` strictly on the post-`</think>` answer text so illustrative snippets inside `<think>` can never hijack extraction.
     - **Decoupled thinking-budget shaping (prevents thinking collapse!):**
       - Score `compute_concise_shaping` (`+0.15 * p_target` bonus and `eff_zero` decay) on **`answer_tokens` (post-`</think>`)** rather than total tokens, so a crisp 200–512-token `<think>` trace never loses its conciseness bonus or gets pushed to collapse to an empty `</think>`!
       - Apply a separate **thinking-budget penalty** on `think_tokens`: `0.0` for `think_tokens <= 512`, linear ramp `0.0 → -0.20` over `512..1024`, clamped `-0.20` above `1024`.
       - Keep a **total-length pre-truncation ramp** (`0.0 → -0.25` over the final `384` tokens before `max_completion_length = 4608`) on total `completion_tokens`.
       - Note on `mask_truncated_completions=True` (`grpo_train.py`): rollouts that truncate at `4,608` without EOS have their own loss masked by TRL (shifting group-baseline advantage for sibling completions), while the `512..1024` thinking-budget penalty and non-truncated unclosed-`<think>` Gate-1 penalties apply direct negative gradients *before* truncation.
     - Preserve all BP.5 hierarchical gates (`check` → `stats`/0-warn/budget/non-empty → no-op guard → role-separated target/preservation assertions + smooth progress shaping + `PARAM_EDIT_SIMILARITY_FLOOR = 0.90` anti-cheat).

2. **Preventing BP.5's Q2 → Q4 Drift (Step-Aligned Peak Checkpoint Selection):**
   - Cap run at **`max_steps = 150`** (`save_steps = 25`, `save_total_limit = 6`, preserving **every** checkpoint `25, 50, 75, 100, 125, 150` on Drive!).
   - Hardware-adaptive group size:
     - **A100-80GB:** `num_generations = 8`, `grad_accum = 8` (`1` batch/step → `150` batches, `1,200` rollouts), `cli_workers = 8`.
     - **A100-40GB fallback:** `num_generations = 4`, `grad_accum = 8` (`2` batches/step → `300` batches, `1,200` rollouts), `cli_workers = 4`.
   - **Optimizer-step logging:** `grpo_reward_log.jsonl` records true optimizer `step = ceil(batch / (eff_grad_accum // num_generations))` alongside `batch` and `mean_think_tokens` so 25-step window summaries (`steps 1–25`, `26–50`, ..., `126–150`) align 1-to-1 with `checkpoint-25..150` on **both** `G=8` and `G=4` presets!
   - **Intermediate peak-checkpoint merge & `Q4_K_M` GGUF export:** Add a clean checkpoint-merge helper (`--export-checkpoint <path>` or standalone notebook cell) that loads any selected peak `checkpoint-<N>` onto the **merged Stage 1 SFT bf16 base** (fixing ephemeral `/content/...` `base_model_name_or_path` references), merges to `bf16`, and quantizes to **`Q4_K_M`** GGUF (paired with `mmproj-BF16.gguf`) so we verify the top 1–2 checkpoints locally on `smoke.json` before promoting the winner to `tasks.json` + `gen_unseen.json`!

---

## 6. Evaluation Discipline, Frozen Assets & Budget Audit

- **Frozen assets (NEVER modified):** `corpus/` (67 families + `splits.v2.lock.json`), `synth_corpus/` (`165` train species), `benchmarks/v2/{tasks,smoke,gen_unseen,gen_unseen_subjects,starters.lock}.json`, and Prompt Pack `v2` (`ml/src/rubberplant_ai/agent/prompts/`).
- **Clean ablations on `smoke.json`:** Evaluate `sft_v2_9b` with both `K=1` and `K=3` on `smoke.json` to isolate model gain vs. test-time `K=3` gain cleanly.
- **Full milestones (`tasks.json` `n=45` + `gen_unseen.json` `n=15`):** Run at `--draft-candidates 3 --max-tokens 5120 --thinking-level low`, score with calibrated `rp-ai bench-judge` (`gemini:gemini-4-hydrogen`, `medium`), generate local blind human `gallery.html` files, and commit compact milestone JSONs + `docs/bp6-v2-eval-report.md`.

### External Paid API Budget Estimate (Hard Cap: **\$5.00**)

| Component | Scope | Estimated External USD |
|---|---|---:|
| Dataset synthesis (`bp6_v2_9b`, 6k SFT + 1k GRPO + PNGs) | Local F# + Python (\$0 deterministic `<think>`) | \$0.00 |
| Stage 0 smoke test + Stage 1 SFT + Stage 2 GRPO | Local RTX 4070 + Colab Pro+ A100 compute units | \$0.00 |
| Local RTX 4070 benchmark runs (`smoke`, `tasks`, `gen_unseen`) | Local `llama-server` (`Q4_K_M` + base `mmproj-BF16.gguf`) | \$0.00 |
| `sft_v2_9b` calibrated VLM judge (`tasks.json` + `gen_unseen.json`) | `gemini-4-hydrogen` (`medium`) × `60` tasks | ~\$0.62 |
| `grpo_v2_9b` (peak) calibrated VLM judge (`tasks.json` + `gen_unseen.json`) | `gemini-4-hydrogen` (`medium`) × `60` tasks | ~\$0.67 |
| Contingency buffer (e.g., judging an alternate checkpoint) | Up to 1 extra full suite | ~\$0.70 |
| **Total Estimated External Paid API Spend** | **Hard cap: \$5.00** | **~\$1.30–\$2.00** |

---

## 7. Scoped Execution Plan (One PR Per Step)

| PR | Branch | Scope | Verification Gate |
|---|---|---|---|
| **PR 1 (Spec)** | `joce/bp6-model-v2-spec` | Add `docs/bp6-model-v2.md` and link from `docs/README.md`, `docs/roadmap.md`, `docs/battle-plan.md`. | Spec review + CI green. |
| **PR 2 (Thinking Dataset)** | `joce/bp6-thinking-dataset` | Add `--thinking` mode to `ml/src/rubberplant_ai/synth/` (`captions.py`, `builder.py`, `tokens.py`, `validate.py`) and `ml/src/rubberplant_ai/cli.py`: grounded `<think>` scratchpads, `train=false` Critique `<ACCEPT/>` Turn 1, stronger `param_undershoot`/`param_noop` Critique Refine coverage, and strict manifest/validation gates; build & validate local `bp6_v2_9b` dataset. | `ruff`, `pytest`, `rp-ai synth-validate` (`0` errors, `0` leaks, `<= 480` think tokens). |
| **PR 3 (Thinking Harness & 9B Colab)** | `joce/bp6-thinking-training-9b` | Add `--enable-thinking` to `ml/training/` (`dataset.py`, `sft_train.py`, `grpo_reward.py`, `grpo_train.py`, `smoke_test_local.py`) with paired-sentinel Qwen3.5 Jinja loss masking, decoupled `answer_tokens` + `think_tokens` GRPO reward shaping, step-aligned peak-checkpoint selection + intermediate merge-to-`Q4_K_M` helper, A100 VRAM guard/presets, and synced Colab notebooks. | `ruff`, `pytest ml/tests/test_training_harness.py`, Stage 0 local RTX 4070 `0.8B` thinking smoke test (all 5 gates pass). |
| **Colab & Local Runs** | *(no code PR)* | Sync dataset + notebooks to Drive → run Colab A100 `sft_v2_9b` → local RTX 4070 eval → gated Colab A100 `grpo_v2_9b` (peak checkpoint) → local RTX 4070 eval + `rp-ai bench-judge` + blind galleries. | Stage 1 & Stage 2 gates + budget `<= $5.00`. |
| **PR 4 (Model v2 Eval Report)** | `joce/bp6-model-v2-eval` | Commit compact `benchmarks/v2/baselines/qwen35-9b-*` summaries + VLM judge JSONs, write `docs/bp6-v2-eval-report.md`, and update `docs/README.md`, `roadmap.md`, `battle-plan.md`. | `ruff`, `pytest`, `bench-validate`, independent review, CI green. |
