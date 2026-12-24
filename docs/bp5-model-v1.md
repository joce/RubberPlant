# Synthetic Dataset Generation & Model v1 Fine-Tuning (BP.5)

Status: **implemented** (Phase 5 of [`battle-plan.md`](battle-plan.md), following the `BP.4` closeout in [`bp4-benchmark-v2.md`](bp4-benchmark-v2.md) and [`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md); empirical Model v1 results and gap analysis live in [`bp5-v1-eval-report.md`](bp5-v1-eval-report.md)).

This specification defines **BP.5**:
1. **Base model selection, local serving fixes & \$0 zero-shot baseline** (`Qwen/Qwen3.5-4B` primary VLM; `Qwen/Qwen3.5-9B` zero-shot capacity check; symmetric `chat_template_kwargs.enable_thinking` fix in `openai_compat.py`; frozen `benchmarks/v2/gen_unseen.json`),
2. **`RubberPlant.Synth` (pure F# library + CLI/batch integration + Colab `linux-x64` Native AOT):** round-tripping AST pretty-printer (`PrettyPrint.fs`), deterministic seeded parameter/structural/α-renaming/fault-injection mutators using `RubberPlant.Rng`, `fmt` / `mutate` commands in `RubberPlant.Cli` (`batch --json`) and `CliWorker`, and Ubuntu 22.04-compatible `linux-x64` Native AOT builds,
3. **`train`-only botanical archetype expansion (`synth_corpus/`):** growing the training topology pool from `45` → `~200–250` distinct visually-verified `.rp` plant species via Antigravity subagents (`Gemini Helium`, \$0 external API spend; optional `AgentRunner` fallback) while keeping the 67-family hand-crafted `corpus/` frozen,
4. **Leakage-proof multi-turn synthetic datasets (`ml/src/rubberplant_ai/synth/`):** `~5,500–6,800` curated, Prompt Pack `v2`-aligned multi-turn examples (`param_edit`, Reverse-Ablation `struct_edit`, `generation`, `Repair`, and `Critique` with `<ACCEPT/>` & refinement, with per-message `train` loss-masking flags) gated by a strict two-level automated leakage check (`rp-ai synth-validate`),
5. **Training & verifiable-reward pipeline (`ml/training/`):** local 8 GB RTX 4070 `Qwen3.5-0.8B` smoke-test harness → Colab L4/A100 bf16 LoRA SFT (language-only LoRA so base `mmproj` stays exact) → gated Stage 2 single-turn GRPO/RLVR over `linux-x64` Native AOT `rubberplant batch --json` with anti-reward-hacking guards and concise-output shaping,
6. **Strict evaluation discipline & prioritized PR execution plan:** `synth_corpus/` expansion (`45 → ~200–250` training species) up front right after locking `gen_unseen.json`, followed by zero-shot baseline, `RubberPlant.Synth`, dataset pipeline, and training; dev iteration strictly on `benchmarks/v2/smoke.json`; milestone evaluation on frozen `benchmarks/v2/tasks.json` (with `12 seen / 3 unseen` generation reporting + memorization audit), `benchmarks/v2/gen_unseen.json`, calibrated `rp-ai bench-judge`, and blind human `gallery.html`.

---

## 1. Goals, Hardware Split & Repository Layout

### 1.1 Concrete Exit Targets (Model v1 vs. Frozen Baselines)

Model v1 runs **100% locally at \$0 inference API cost** on an **RTX 4070 Laptop GPU (`8,188 MiB` total / `~7.9 GiB` free under Optimus, `256 GB/s`, `64 GB` host RAM)** via `llama-server` (`openai_compat`), trained with **bf16 LoRA** on **Google Colab (`L4 24 GB` / `A100 40–80 GB`)**:

| Metric | Frontier Ceiling (`gemini-4-neon` `xhigh`) | BP.5 Model v1 Target (Local RTX 4070, \$0) |
|---|---|---|
| `compile@3` | `1.000` (`45/45`) | **`>= 0.980`** (and strictly above unfine-tuned base) |
| `zero_warning` | `1.000` (`45/45`) | **`>= 0.950`** |
| `constraint_pass_all` (unseen edits + `gen_unseen.json`) | `1.000` on `tasks.json` | **`>= 0.900`** (decisively beating unfine-tuned base) |
| Calibrated VLM visual composite (1–5) | `3.963` (\$36.57 / `4.1 h`) | **`>= 3.800`** |
| Wall time per 45 tasks | `14,611 s` task-sum (~4.1 h) | **`< 10 min`** (`Qwen3.5-4B`, `-np 2` + prefix cache + prompt-lookup) |
| Output conciseness | Up to `64,255` tok/turn | **`<= 3,500` tok/turn** (`enable_thinking=False` + concise visible plan) |

> **Why `< 10 min` instead of `< 5 min` ([`bp4-v2-baseline-report.md` §8.1](bp4-v2-baseline-report.md#8-concrete-targets--evaluation-protocol-for-bp5-fine-tuning)):** Measured hero `.rp` files average `~1,300` tokens, and `AgentRunner` requires emitting the complete `.rp` file (never diffs). Across 45 tasks (~1.2–1.5 emitting turns), minimum total decode is `~65K–85K` tokens. At `256 GB/s` memory bandwidth, single-stream `4B Q4_K_M` (~65–80 tok/s) takes ~14–18 min; pairing `4B` with `llama-server` prefix caching (reusing the `3,892`-tok Prompt Pack `v2`), `-np 2` continuous batching (`--workers 2`), and prompt-lookup speculation (exploiting 80–95% verbatim copy on the 30 edit tasks) makes **`< 10 min`** (and `~5–8 min` in practice) physically realistic on 8 GB VRAM.

### 1.2 Directory & Ownership Layout

```text
RubberPlant/
├── src/
│   ├── RubberPlant.Core/                 # Pure F# core (minimal visibility export for reserved keywords if needed)
│   ├── RubberPlant.Backends/             # Pure F# backends (unchanged by BP.5)
│   ├── RubberPlant.Synth/                # NEW: Pure F# AST pretty-printer & mutators (AOT-safe)
│   │   ├── RubberPlant.Synth.fsproj      # References RubberPlant.Core only; --reflectionfree
│   │   ├── PrettyPrint.fs                # Canonical round-tripping Ast.File -> .rp text
│   │   ├── Rename.fs                     # Semantics-preserving identifier alpha-renaming
│   │   ├── ParamMutate.fs                # Seeded let / settings / fn numeric mutators
│   │   ├── StructMutate.fs               # Reverse AST Ablation + forward structural mutators
│   │   └── FaultInject.fs                # Controlled RP00xx-RP03xx fault injection
│   └── RubberPlant.Cli/                  # Adds `fmt` and `mutate` CLI + `batch --json` cmds
├── tests/
│   └── RubberPlant.Synth.Tests/          # NEW: Expecto round-trip, stats invariance & mutator tests
├── corpus/                               # FROZEN 67 hand-crafted hero families (45/11/11) — untouched
├── synth_corpus/                         # NEW: ~150-200 train-only visually-verified plant species
│   ├── species_plan.json                 # Planned disjoint species registry & held-out blocklist
│   ├── manifest.json                     # Metadata, split="train" only, provenance, SHA-256, let bounds
│   └── archetypes/<species_id>.rp        # Pure self-contained .rp (0 includes, 0 warnings)
├── benchmarks/v2/
│   ├── tasks.json                        # FROZEN 45-task suite (untouched)
│   ├── smoke.json                        # FROZEN 9-task dev suite (untouched)
│   ├── gen_unseen.json                   # NEW: Frozen 15-task truly unseen-species generation suite
│   ├── gen_unseen_subjects.json          # NEW: Disjoint subject blocklist (keeps BenchmarkTask extra="forbid")
│   ├── starters.lock.json                # FROZEN starter lockfile (untouched)
│   └── baselines/                        # Adds local zero-shot & BP.5 Model v1 compact summaries
├── scripts/
│   └── build-linux-aot.sh                # Reproducible Ubuntu 22.04 linux-x64 Native AOT build
└── ml/
    ├── pyproject.toml                    # Core CI deps stay lightweight (NEVER add torch/unsloth here)
    ├── src/rubberplant_ai/
    │   └── synth/                        # NEW: Dataset pipeline, leakage gate, captioning, exporter
    ├── training/                         # NEW: Standalone requirements.txt, local 0.8B smoke test, Colab SFT & GRPO
    └── runs/synth_datasets/              # Gitignored compiled JSONL + rendered PNGs (uploaded to Drive/HF)
```

- **Pure-core invariant:** `RubberPlant.Synth` performs zero I/O, uses `RubberPlant.Rng` (`SplitMix64`) exclusively for deterministic cross-platform seeding, honors `--reflectionfree` + `IsAotCompatible=true`, and obeys the Native AOT string-only printf rule in [`AGENTS.md`](../AGENTS.md).
- **Corpus immutability:** `corpus/` (`67` families, `splits.v2.lock.json`) is **never** modified by BP.5, preserving Stage `4C` CMA-ES compatibility and `benchmarks/v2/` provenance. All new training species live exclusively in `synth_corpus/`.
- **Clean CI packaging:** Heavy ML training dependencies (`torch`, `transformers>=5.0`, `trl`, `peft`, `unsloth`, `datasets`, `accelerate`) live strictly in standalone `ml/training/requirements.txt` (never in `ml/pyproject.toml` `[project.optional-dependencies]`), so `ml/uv.lock` and CI `uv sync --frozen --project ml` never resolve GPU/CUDA wheels.

### 1.3 End-to-End Architecture

```mermaid
flowchart LR
    T45["corpus/ (45 train families)"] --> Mut["RubberPlant.Synth (fmt, mutate, rename, fault)"]
    S200["synth_corpus/ (~150-200 train-only species)"] --> Mut
    ABOP["examples/ (3D botanical non-timed subset)"] --> Mut
    Mut --> Pipe["ml/synth (rp-ai synth-build + ViewerWorker)"]
    Pipe --> Gate["Two-Level Leakage Gate (rp-ai synth-validate)"]
    Gate --> Data["Prompt Pack v2 Multi-Turn JSONL + PNGs"]
    Data --> Smoke["Stage 0: Local RTX 4070 0.8B Smoke Test"]
    Smoke --> SFT["Stage 1: Colab L4/A100 bf16 LoRA SFT (Qwen3.5-4B)"]
    SFT --> GRPO["Stage 2 (Gated): Colab GRPO/RLVR"]
    GRPO -. "5-15 ms/rollout via linux-x64 Native AOT batch --json" .-> AOT["rubberplant (Ubuntu 22.04 AOT)"]
    GRPO --> GGUF["Merged Language GGUF + Base mmproj on RTX 4070"]
    GGUF --> Eval["smoke.json (dev) -> tasks.json + gen_unseen.json + bench-judge + gallery.html"]
```

---

## 2. Base Model Selection, Serving Fixes & \$0 Zero-Shot Baseline

### 2.1 Candidate Slate & VRAM Math

Measuring local BP.4 `v2` trajectory logs (`benchmarks/v2/runs/full_gemini-4-neon_xhigh/trajectories.jsonl`, gitignored) shows actual multi-turn context lengths reach **`5.6K–8.7K` text tokens on Turn 1** (prompt-only `~4.0K–7.2K` + output `~1.3K–3.5K`), **`7.4K–15.5K` text tokens (+ up to 2 `768×768` contact sheets ≈ `1.2K–1.5K` vision tokens) on Turn 2**, and **`~17K–20K` tokens on Turn 3**.

> **`llama-server` KV-slot rule:** In `llama.cpp`, `-c <total>` is **divided equally across `-np` parallel slots**. With concise BP.5 outputs (`<= 3,500` tok/turn, so Turn 2/3 fits in `<= 16K` tokens/slot), **`-c 32768 -np 2`** gives **`16,384` tokens per slot**; for single-slot long-context runs (e.g., unfine-tuned base models with thinking enabled), use **`-c 24576 -np 1`**.

| Role | Model (Apache 2.0) | Architecture | Local RTX 4070 (`7.9 GiB` free, `32K` total KV + `mmproj`) | Colab Training (`bf16` LoRA) |
|---|---|---|---|---|
| **Primary v1 target** | **`Qwen/Qwen3.5-4B`** | Native early-fusion VLM; **3:1 hybrid Gated DeltaNet + full attention** (~4× smaller KV cache) | `Q5_K_M` (~3.2 GB) or `Q8_0` (~4.5 GB) + `mmproj` (~0.8 GB) + `32K` Q8 KV (~0.7 GB) = **`~4.7–6.0 GB`**. Full GPU fit with `-np 2` (`16K`/slot) + Viewer headroom. | **SFT:** ~10–14 GB (`12K` seq) on **L4 (24 GB)**.<br>**GRPO (`G=4..8`):** **L4 / A100 40 GB**. |
| **Zero-shot capacity check** | **`Qwen/Qwen3.5-9B`** | Same hybrid GDN native VLM | `Q4_K_M` (~5.5 GB) + `mmproj` (~0.8 GB) + `24K` Q4/Q8 KV (~0.7 GB) = **`~7.0–7.4 GB`** (`-np 1` only; tight with OpenGL Viewer; ~32–38 tok/s). | **SFT (`12K` VLM):** **A100 (40–80 GB)**.<br>**GRPO:** **A100 80 GB**. |
| **Fallback** | `google/gemma-4-E4B-it` | Effective-4B native VLM (PLE) | ~5.5–6.0 GB at Q4 + `mmproj`; tighter KV budget. | Unsloth QAT/LoRA on L4. |

- **Precision mandate (Qwen3.5):** Always train with **bf16 LoRA (`load_in_4bit=False`)**, never 4-bit QLoRA, to avoid quantization divergence in Qwen3.5's Gated DeltaNet layers.
- **Escalation rule:** Train `Qwen3.5-4B` first. Escalate training to `Qwen3.5-9B` (on Colab A100) **only if** `4B` plateaus below targets on `smoke.json` after data enrichment (`SFT v1b`).

### 2.2 Required `openai_compat.py` Local Serving Fixes (PR 4)

Inspecting [`ml/src/rubberplant_ai/clients/openai_compat.py`](../ml/src/rubberplant_ai/clients/openai_compat.py#L159-L168) and [`ml/src/rubberplant_ai/clients/profiles.py`](../ml/src/rubberplant_ai/clients/profiles.py#L35-L54) revealed two bugs for local `llama-server` / Qwen3.5 inference:
1. When `thinking_level is None`, `"enable_thinking": False` is only injected if `has_images == True`—creating asymmetric thinking ON for Turn 1 `generation` and OFF for Turn 1 `edit`.
2. `llama-server` expects `chat_template_kwargs: {"enable_thinking": bool}` (not top-level `enable_thinking`), whereas `ollama` uses top-level `enable_thinking` (covered by `ml/tests/test_clients.py`).

**Required changes in `openai_compat.py` (with updated tests in `ml/tests/test_clients.py`):**
- **Explicit alias separation (respecting explicit caller `extra_body` overrides first):**
  - If `extra_body` already sets `enable_thinking` or `chat_template_kwargs.enable_thinking`, preserve it untouched.
  - Otherwise, validate `thinking_level` when provided: `"none" | "off" | "false" | "0"` → `False`; `"on" | "true" | "1" | "low" | "medium" | "high" | "xhigh"` → `True`; reject unrecognized strings with `ClientConfigError` (catching CLI typos early).
  - For **`llamacpp`**, **`llama-server`**, and local **`openai_compat`** (`is_local=True` and `provider_alias != "ollama"`): inject `"chat_template_kwargs": {**existing, "enable_thinking": enabled}` symmetrically on **all** turns (both text-only and multimodal), defaulting to `enabled = False` when `thinking_level is None`.
  - For **`ollama`**: inject top-level `"enable_thinking": enabled` symmetrically on **all** turns, defaulting to `enabled = False` when `thinking_level is None` (updating `test_clients.py` to assert symmetric behavior).
- **Canonical `llama-server` launch commands for RTX 4070:**
  ```bash
  # Fine-tuned concise model (2 concurrent workers, 16K context per slot):
  llama-server -m Qwen3.5-4B-v1-Q5_K_M.gguf --mmproj mmproj-Qwen3.5-4B-BF16.gguf \
    --jinja -c 32768 -np 2 -ngl 99 -fa on \
    --cache-type-k q8_0 --cache-type-v q8_0 --port 8080

  # Single-slot zero-shot / thinking baseline (24K context):
  llama-server -m Qwen3.5-4B-Q5_K_M.gguf --mmproj mmproj-Qwen3.5-4B-BF16.gguf \
    --jinja -c 24576 -np 1 -ngl 99 -fa on \
    --cache-type-k q8_0 --cache-type-v q8_0 --reasoning-budget 1024 --port 8080
  ```

### 2.3 Frozen `benchmarks/v2/gen_unseen.json` (`15` Truly Unseen-Species Tasks)

Auditing [`benchmarks/v2/tasks.json`](../benchmarks/v2/tasks.json#L681-L933) and [`benchmarks/v2/smoke.json`](../benchmarks/v2/smoke.json#L152-L207) against [`corpus/splits.v2.lock.json`](../corpus/splits.v2.lock.json) showed that `12/15` full `generation` tasks (and `2/3` `smoke.json` `generation` tasks, plus `smoke_gen_tussock_grass` loosely adjacent to `train:grass_ornamental_tuft`) ask for species already present in the `45` `train` families. To preserve frozen `tasks.json` comparability **and** rigorously prove unseen-species generation:

1. **Keep `tasks.json` and `smoke.json` 100% frozen.**
2. **Add `benchmarks/v2/gen_unseen.json`** (`version: 2`, `suite: "custom"`, `15` `generation` tasks, `base_dir: "examples"`, `starter_path: null`), covering all 11 botanical categories + every key `.rp` construct (`StartGC`, `ContourCircle`/`ContourCup`/`ContourV`, `fn`, `as`, `weight`, `?P`, `tropism`, multi-order branching), with **zero species overlap with `corpus/` `train`, `tasks.json` generation, `smoke.json` generation, or `synth_corpus/`**:
   - **10 subjects drawn from held-out `test`-split botanical concepts** (excluding `shrub_flowering_azalea`, which is already tested in `tasks.json:gen_flowering_azalea_bush`):
     1. `unseen_gen_pyramidal_fir` (`conifers`: conical whorled fir with upright `ContourCircle` cones, `height >= 5.0`)
     2. `unseen_gen_orchard_apple` (`broadleaf`: spreading vase orchard apple tree with `fn` taper and pinched `ContourCircle` apples)
     3. `unseen_gen_pergola_wisteria` (`weeping`: woody arbor/pergola draped with pendulous purple flower racemes via `as`)
     4. `unseen_gen_banana_clump` (`palms`: multi-stem tropical banana clump with broad `ContourCup` paddle leaves)
     5. `unseen_gen_hartstongue_fern` (`ferns`: ground-rosette fern of undivided wavy `StartGC` + `ContourCup` strap blades)
     6. `unseen_gen_compound_umbel` (`flowers`: herbaceous stalk branching into flat-topped compound umbel flower heads)
     7. `unseen_gen_trailing_gourd` (`fruiting_herbs`: ground-hugging `?P`-aware sprawling vine bearing ribbed `ContourCircle` gourds)
     8. `unseen_gen_papyrus_clump` (`grasses`: clump of upright culms topped by radial starburst umbel rays, `>= 3` orders)
     9. `unseen_gen_mangrove_props` (`roots`: coastal mangrove with arched aerial stilt roots plunging below `y = 0` via `?P` and leafy crown above)
     10. `unseen_gen_gnarled_olive` (`bonsai_desert`: thick twisted `StartGC` trunk Mediterranean olive with spreading crown and small fruits)
   - **5 genuinely out-of-corpus novel botanical subjects** (absent from `corpus/`, `tasks.json`, `smoke.json`, `examples/`, and `synth_corpus/`):
     11. `unseen_gen_hydrangea_shrub` (`shrubs`: rounded multi-stem woody *Hydrangea* garden shrub with broad opposite leaves and domed corymb flower clusters of `ContourCup` petals, `aspect_ratio <= 1.0`, `height` in `[1.0, 3.0]`)
     12. `unseen_gen_ginkgo_tree` (`broadleaf`: tall *Ginkgo biloba* with fan-shaped bilobed leaves & `weight` stochastic branches)
     13. `unseen_gen_giant_sequoia` (`conifers`: massive flared `StartGC` trunk with `fn` profile, bare lower bole, high rounded crown, `width_max >= 1.0`, `height >= 8.0`)
     14. `unseen_gen_monstera_clump` (`palms`: clumping tropical *Monstera* with thick arching petioles and broad deeply-notched/cupped `ContourCup` blades)
     15. `unseen_gen_joshua_tree` (`bonsai_desert`: Mojave *Yucca brevifolia* Joshua tree with fibrous `StartGC` trunk, irregular dichotomous Y-forks across `>= 3` orders, and spiky radiating terminal leaf rosettes)
3. **Companion subject lockfile (`benchmarks/v2/gen_unseen_subjects.json`) & validation:**
   - Because `BenchmarkTask` ([`schema.py`](../ml/src/rubberplant_ai/bench/schema.py#L590)) sets `extra="forbid"`, subject metadata and banned-keyword/genus tokens live cleanly in `benchmarks/v2/gen_unseen_subjects.json` (`task_id -> { subject_slug, banned_tokens }`).
   - Support `--suite gen_unseen` in `rp-ai bench` as shorthand for `benchmarks/v2/gen_unseen.json`.
   - `rp-ai bench-validate --bench-version v2` validates `gen_unseen.json` (15 unique `generation` task IDs disjoint from `smoke.json` and `tasks.json`, valid assertions, 1:1 coverage with `gen_unseen_subjects.json`, and zero `banned_tokens` collision with `corpus/` `train` or `synth_corpus/`).
   - Add an automated **memorization audit** to `rp-ai bench` summaries: for every `generation` task output, compute max normalized structural similarity ([`normalize_rules_tokens`](../ml/src/rubberplant_ai/corpus/similarity.py#L70-L96)) against all `corpus/` `train` and `synth_corpus/` `.rp` files and flag any match `>= 0.72`.

### 2.4 Zero-Shot Baseline Protocol (PR 4)

1. **`smoke.json` (`9` dev tasks, \$0):** Run `Qwen3.5-4B` (`Q5_K_M` + `mmproj`) across 3 modes (`thinking=off` + vision, `--reasoning-budget 1024` + vision, `thinking=off` + `--no-vision`) and `Qwen3.5-9B` (`Q4_K_M` + `mmproj`, `thinking=off` and `--reasoning-budget 1024`). Record VRAM peak, wall time, compile/warn/assert rates, and exact `RP0xxx` error taxonomy.
2. **Full zero-shot floor (\$0 inference + ~\$0.78 judge after approval):** Run winning base (`Qwen3.5-4B`) on `tasks.json` (`45` tasks) + `gen_unseen.json` (`15` tasks) and score with `rp-ai bench-judge`.
3. **Frontier reference on `gen_unseen.json` (~\$1.40 total after approval):** Run `gemini:gemini-4-hydrogen` (`thinking_level="medium"`, `max_tokens=8192`) once on `gen_unseen.json` + `rp-ai bench-judge` so `gen_unseen.json` has a concrete frontier reference line.

---

## 3. `RubberPlant.Synth` (Pure F# Core + CLI/Batch + Linux AOT)

### 3.1 Project & Native AOT Constraints

- **Project:** `src/RubberPlant.Synth/RubberPlant.Synth.fsproj` (`net10.0`, `<IsAotCompatible>true</IsAotCompatible>`, `<OtherFlags>$(OtherFlags) --reflectionfree</OtherFlags>`), referencing **only** `RubberPlant.Core`, added to [`RubberPlant.slnx`](../RubberPlant.slnx).
- **Test project:** `tests/RubberPlant.Synth.Tests/RubberPlant.Synth.Tests.fsproj` (Expecto, added to `RubberPlant.slnx` and [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)).
- **Determinism:** All randomness flows through `RubberPlant.Rng` (`SplitMix64`) with explicit `int64` seed. Zero `System.Random`, zero reflection, zero number-formatting `sprintf`/`$"%g"` calls.

### 3.2 Round-Tripping AST Pretty-Printer (`PrettyPrint.fs`, PR 5)

Signature: `PrettyPrint.formatFile : Ast.File -> Result<string, string>` (always LF `\n` terminated, UTF-8, no BOM; returns `Error` on unparseable/non-finite synthetic ASTs).

**Mandatory round-trip invariants (verified against [`Ast.fs`](../src/RubberPlant.Core/Ast.fs) & [`Parser.fs`](../src/RubberPlant.Core/Parser.fs)):**
1. **Expression precedence & associativity:**
   - `Or (0, left)` < `And (1, left)` < `Not (2, prefix)` < `Rel (3, non-assoc)` < `Add (4, left)` < `Mul (5, left)` < `Neg (6, prefix)` < `Pow (7, right)` < `Atom (8)`.
   - Parenthesize:
     - any child with strictly lower precedence than parent, **with the explicit grammar exception** that `Pow`'s right child (`Atom [ "^" Unary ]`) may be `Neg` or `Pow` without parentheses (`2 ^ -3`, `2 ^ 3 ^ 2`, or parenthesizing `2 ^ (-3)` is also accepted);
     - **both** children of `Rel` if child is `Rel` (non-associative: `(a < b) == 1`);
     - the **right** child of **every left-associative binary operator** (`Or`, `And`, `Add`, `Sub`, `Mul`, `Div`, `Mod`) whenever the right child has equal precedence (preserving both exact AST shape and IEEE-754 / modulo semantics, e.g., `a + (b + c)`, `a - (b - c)`, `8 * (5 % 3)`, `a / (b * c)`);
     - **left** child of `Pow` when child is `Pow` or `Neg` (`(a ^ b) ^ c`, `(-2) ^ 2`);
     - child of `Neg` when child is `Neg` (`-(-x)`) or lower than `Neg`.
2. **Exact float, literal & string formatting:**
   - Format finite floats with `(if v = 0.0 then 0.0 else v).ToString("R", CultureInfo.InvariantCulture)` (exact round-trip, eliminating `-0`). Return `Error` if any `Num` or `PNum` is NaN or infinite.
   - Normalize `Expr.Num x` where `x < 0.0` as `Neg(Num -x)` during formatting so precedence rules (e.g., `(-3.5) ^ 2`) hold even when an AST mutator constructs a negative `Num`.
   - Format negative `Pattern.PNum x` directly as `-<abs>`.
   - `Include` paths ([`Parser.fs`](../src/RubberPlant.Core/Parser.fs#L1264-L1300)): emit raw `"<path>"` with **no escape processing** (`\` is literal); reject empty paths or paths containing `"`, `\n`, `\r`, or `\000`.
3. **Collision-free module strings, calls & heads:**
   - Separate every adjacent `ActualElem` / `LeftElem` / `RightElem` with a single ASCII space, and place spaces around `<`, `>`, `->`, `as`, `at`, `:` (preventing maximal-munch merges like `F F → FF`, query suffix failures like `?P(0,0,0) A`, and `* < - > * -> +;` merging `-` + `>` into `->`).
   - Emit `empty` for empty top-level `ActualString`; emit `[ ]` for empty `Branch []` (never `[ empty ]`).
   - Emit `Call(name, [], _)` as `name()` (`sepBy`), whereas zero-arg `ActualModule` / `FormalModule` omits `()` (`sepBy1`).
   - Format empty `settings { }` cleanly (`many settingEntry`).
4. **Reject unparseable synthetic AST shapes explicitly:**
   - Return `Error` for `RBranch []`, empty `Ignore []`/`Consider []`, `Fn` with `Params = []`, empty `ProdGuarded []`/`ProdWeighted []`/`InterpGuarded []`, `ProdWeighted` with `Some else` and any unguarded branch (`RP0009`), or `Cut` inside `InterpBody` (`RP0020`).
5. **Prelude & rule formatting:**
   - Preserve exact item ordering in `Ast.File` (strict prelude source-order scoping).
   - Format `settings { ... }`, `let`, `fn`, `include`, `ignore:`, `consider:`, `axiom:`, simple rules, timed `at` rules, and multi-branch `:` rules (`when` / `weight` / `else`) with clean canonical 2-space indentation.
6. **Verification Gate (`RubberPlant.Synth.Tests`):**
   - Across all **`65` `examples/*.rp`** (passing `baseDir = examples/` for `.s` includes and seeds from `tests/RubberPlant.Backends.Tests/golden/seeds.txt`), all **`67` `corpus/archetypes/*.rp`**, all **`29` `benchmarks/v2/starters/{full,smoke}/*.rp`** (`16` `full` + `13` `smoke`), and adversarial AST edge cases (`(-2)^2`, `-2^2`, `a+(b+c)`, `a-(b-c)`, `8*(5%3)`, `a/(b*c)`, `(a^b)^c`, `(a<b)==1`, `empty`, `[ ]`, `%`, `at`, `include`, `ignore`/`consider`, `?P`/`?H`, negative `PNum`, `* < - > * -> +;`, empty `settings { }`, Unicode identifiers):
     1. **`parse → formatFile → parse`:** structurally identical AST (ignoring `Pos`, normalizing negative `Num`).
     2. **`original → formatted` semantic invariance:** bit-identical `Stats.Geometry`, identical `Stats.Derivation` scalars and `rule_firings` `(predecessor, arity, count)` **modulo `line`** (since comment stripping/reformatting changes source line numbers), and identical `Checker` warning `(Severity, Code)` multiset.
     3. **Idempotence (`fmt → parse → fmt`):** byte-identical formatted source **and** bit-identical `Stats.toJson false` SHA-256.

### 3.3 Deterministic Seeded Mutators (PR 6)

All mutators share a uniform pure F# contract:

```fsharp
type MutationOp =
    | AlphaRename
    | ParamLetSingle
    | ParamLetMulti
    | ParamSettings
    | ParamFnConst
    | StructStripWeight      // Reverse Ablation: stochastic -> deterministic starter
    | StructAddWeight        // Forward: deterministic -> stochastic (multi-seed verified)
    | StructInlineFn         // Reverse Ablation: beta-reduce one fn helper -> starter
    | StructInlineAs         // Reverse Ablation: inline context-free as rule -> starter
    | StructStripQueryP      // Reverse Ablation: disable ?P prune clause -> unpruned starter
    | StructTruncateOrder    // Reverse Ablation: drop terminal twig tier -> shallower starter
    | StructStripGcOrgans    // Reverse Ablation: strip pinched ContourCircle fruits/cones/buds
    | StructPolyGcSwap       // Swap { . } polygon leaves <-> StartGC ContourCup/ContourV blades
    | FaultSyntax            // Inject //, missing ;, = vs ==, FF munch, -> ;
    | FaultScope             // Inject let/module shadow, forward ref, bad ?P arity, ?P in as
    | FaultBudgetOrDomain    // Inject runaway derivations (RP0206) or inverted smoothstep (RP0209)
    | FaultWarningOrBlank    // Inject unclosed StartGC (RP0305), unclosed { (RP0303), shadowed rule (RP0301), !(0) F

type ParamBound =
    { Name: string
      Min: float
      Max: float
      Default: float
      Scale: string }        // "linear" | "log" (matches corpus/manifest.json directly)

type MutationResult =
    { Op: MutationOp
      Direction: string      // "forward" | "reverse_ablation" | "invariant" | "fault_inject"
      BeforeSource: string   // Canonical PrettyPrint output (for fault_inject: broken source; for reverse_ablation: simplified starter)
      AfterSource: string    // Canonical PrettyPrint output (for fault_inject: clean source; for reverse_ablation: hero target)
      MetadataJson: string } // Machine-readable diff (changed lets, stripped feature, rename map, fault kind, etc.)
```

**Design invariants & applicability guards across mutators:**
- **Formatting-leakage prevention:** For structural mutations (`Struct*`), both `BeforeSource` and `AfterSource` are emitted by `PrettyPrint.formatFile` (never raw-commented `Before` paired with pretty-printed `After`). For `ParamLet*`, preserve original starter formatting on both sides (or pretty-print both sides uniformly).
- **Direction conventions:**
  - `reverse_ablation`: `BeforeSource` = simplified starter `S`, `AfterSource` = hero target `H`.
  - `fault_inject`: `BeforeSource` = faulted/broken `.rp`, `AfterSource` = clean compiling `.rp` (so `(Before, diagnostics) -> After` directly forms a repair pair!).
  - `forward`: `BeforeSource` = original (formatted), `AfterSource` = mutated variant.
  - `invariant` (`AlphaRename`): `BeforeSource` = original (formatted), `AfterSource` = renamed `.rp`.
- **Soundness preconditions per structural mutator (return `not_applicable` when unmet):**
  - **`StructInlineFn`:** Capture-avoiding substitution of a non-recursive `fn` into every call site, removing its declaration; enforce an AST node expansion cap (e.g., `<= 4×` expression growth) to prevent exponential blowup on nested `fn(fn(x))` calls. Verify `Stats.Geometry` and `Stats.Derivation` match **modulo `rule_firings[*].line`**.
  - **`StructStripWeight`:** Group `ProdWeighted` branches by `Guard`; pick one deterministic winning branch *per guard group* (evaluating prelude-constant `Weight` expressions, with deterministic RNG tie-break on param-dependent weights) and preserve `elseBranch` cleanly as `ProdSimple` or `ProdGuarded`.
  - **`StructInlineAs`:** Applicable **only** to unconditional (`InterpSimple`), context-free (`Left = []`, `Right = []`), literal-free (`Params` contains no `PNum`) `as` rules whose module never appears as a production predecessor, context element, or `ignore:`/`consider:` entry, with an expansion-size guard.
  - **`StructStripQueryP`:** Applicable **only** when `?P` is used purely as a boundary prune/clamp sub-predicate in production guards (rejecting files where `?P`-bound vars appear in successor/weight expressions, `as` left contexts, right contexts, or as the sole entry of `ignore:`/`consider:`). Strips `?P(...) <` context and `?P(0,0,0)` emitters (and `?P(_, _, _) -> empty;` cleanup rules), simplifies *only* the `?P`-dependent sub-clause (`(s >= 2 && y <= 0.22) → 0` while preserving termination clauses like `s >= 8` or `k <= 0` so `StartGC` always closes!), and verifies `BeforeSource` compiles with `0` warnings and genuinely violates the boundary.
  - **`StructTruncateOrder`:** Truncates a terminal twig production by 1 order while keeping trunk + primary boughs intact and moving foliage up 1 tier, verifying `max_branch_order(Before) <= max_branch_order(After) - 1`.
  - **`StructStripGcOrgans`:** Removes invocations and now-unused rules of terminal organ modules emitting pinched closed `ContourCircle` (`!(0) ... EndGC`) fruits/cones/berries/buds.
- **α-Renaming (`Rename.fs`):**
  - Protects the complete reserved set: `Checker.turtleNames` (including `StartGC`, `EndGC`, `ContourCircle`, `ContourFlat`, `ContourCup`, `ContourV`, `ScaleContour`, `ContourSides`), `Model.turtleModuleNames`, `Model.queryModuleNames`, `Builtins`, `SettingKey.all`, `Parser.keywords` (exposed as a shared table in `Core`), `"module"`, and `"_"`. Skips non-identifier single-char symbol modules (`not (Unicode.startsName name)`).
  - Consistently renames user identifiers across `Let`, `Fn`, `Include`, `Ignore`, `Consider`, `Axiom`, `Production`, `Interpretation`, and `TimedRuleItem` (respecting the flat no-shadowing namespace).
  - **Composition ordering with `ParamMutate`:** Always run `ParamMutate` *before* `AlphaRename` (matching `manifest.json` `tunable_params` keys), then apply the **exact same** rename map to both `BeforeSource` and `AfterSource` and remap identifier names in `MetadataJson`.
  - Verified by Expecto tests to preserve **bit-identical `Stats.Geometry`** and identical `Stats.Derivation` after mapping `rule_firings[*].predecessor` via the rename bijection and ignoring `line`.

### 3.4 CLI, `batch --json`, and Python Bridge Commands

Extend [`src/RubberPlant.Cli/Program.fs`](../src/RubberPlant.Cli/Program.fs) (and [`CliWorker`](../ml/src/rubberplant_ai/bridge/worker.py#L641) / [`CliWorkerPool`](../ml/src/rubberplant_ai/bridge/pool.py) with `budget=None`):
1. **`rubberplant fmt <file.rp>`** (`batch --json`: `{"cmd":"fmt", "source":"..."}`):
   - Runs `Parser.parse` + `PrettyPrint.formatFile` only (no surface I/O or derivation).
   - Rejects unrelated model/render/budget flags (`--angle`, `-n`, `--time`, `--max-modules`, etc.) with **exit `2`** (matching `Program.fs` usage-error convention).
   - Prints canonical formatted `.rp` on `stdout` (`exit 0`), or parse diagnostic on `stderr` (`exit 1`).
2. **`rubberplant mutate <file.rp> --op <op-name> --seed <n> [--bounds-json <json> | --bounds-file <path>]`** (`batch --json`: `{"cmd":"mutate", "source":"...", "args":["--op","...","--seed","0",...]}`):
   - `--bounds-json` accepts a JSON array of `{ "name", "min", "max", "default", "scale": "linear"|"log" }` objects (safe over `batch --json` JSON arrays; `--bounds-file <path>` avoids Windows shell quoting in standalone CLI calls).
   - Rejects unrelated flags with **exit `2`**.
   - Prints single-line UTF-8 JSON `{ "ok": true, "op": ..., "direction": ..., "before": ..., "after": ..., "metadata": { ... } }` (`exit 0`), `{ "ok": false, "reason": "not_applicable" }` (`exit 0`) when the input lacks the targeted feature, or diagnostic on `stderr` (`exit 1` on parse error, `exit 2` on invalid `--op`/`--bounds-json`).

### 3.5 Self-Contained `linux-x64` Native AOT Binary for Colab

- Add `scripts/build-linux-aot.sh` using Docker image **`ubuntu:22.04`** (`--platform linux/amd64`, `glibc 2.35`, installing `ca-certificates`, `curl`, `clang`, `zlib1g-dev`, `libicu70`, and the `.NET 10` SDK matching `global.json` via `dotnet-install.sh --jsonfile /src/global.json`) to publish `src/RubberPlant.Cli -c Release -r linux-x64 -o out/aot-linux-x64`. Building on Ubuntu 22.04 prevents `GLIBC_2.38+` loader errors on Google Colab (`Ubuntu 22.04` / `24.04`).
- Enable Linux Native AOT golden verification in [`.github/workflows/ci.yml`](../.github/workflows/ci.yml#L62-L68) (`ubuntu-latest`, installing `clang` + `zlib1g-dev` alongside `windows-latest`) so Linux AOT trimming parity is continuously guarded by CI.
- In Colab GRPO, run `4–8` persistent `CliWorker` processes (`rubberplant batch --json`) alongside a bundled copy of `examples/surfaces/*.s` (`base_dir`), delivering **`~5–15 ms/rollout`** (`< 0.25 s` per 32-rollout GRPO batch) with zero `.NET` SDK install.

---

## 4. `train`-Only Botanical Archetype Expansion (`synth_corpus/`, PR 2 & PR 3a–3d)

### 4.1 Why Priority Early & Why Separate From `corpus/`

Mutating `45` `train` families alone covers `param_edit`, `struct_edit`, and `repair`, but creates severe template memorization on from-scratch `generation`. Expanding to **`~200–250` distinct `train`-only botanical topologies** (`45` hand-crafted `corpus/` train + `~150–200` newly authored `synth_corpus/` species) gives 4–5× topology diversity **before** running `RubberPlant.Synth` mutators—so every edit, repair, and generation slice benefits.

- **Frozen `corpus/` untouched:** `corpus/manifest.json` (`67` families) and `corpus/splits.v2.lock.json` remain untouched.
- **Zero external API spend via Antigravity subagents (`Gemini Helium`):** Authoring batches of ~10–15 species per worker using Antigravity `Gemini Helium` subagents on the user's subscription costs **\$0 in external API credits** and achieves higher visual quality than a blind 3-turn API loop because each worker directly compiles, checks `stats`, renders headless 2×2 `contact-sheet` PNGs via `rubberplant-viewer`, visually inspects the renders, and verifies zero leakage before committing its batch fragment.
- **Optional reproducible CLI fallback:** Keep a thin `rp-ai synth-author` helper supporting `AgentRunner` for standalone non-Antigravity reproduction if ever needed.

### 4.2 Authoring Contract & CI Quality Gate (`rp-ai synth-corpus-validate`)

- **Target volume & batching:** **`150–200` distinct plant species** stratified evenly across all 11 botanical categories (`~14–18` new species per category), landed in **3–4 clean category batches of ~40–50 species** (PR 3a–3d) rather than one giant PR, covering every key `.rp` idiom (`StartGC` smooth trunks/organs, `ContourCup`/`ContourV`/`ScaleContour`, pinched `!(0)` `ContourCircle` fruits/buds/cones, `fn` shaping helpers, `as` homomorphisms, `weight` stochasticity, `?P`/`?H` environmental pruning/roots, lateral `tropism`).
- **Disjoint species registry (`synth_corpus/species_plan.json`):** Every planned species ID and botanical/common name is checked *up front* for **zero species overlap** with:
  - all `11` `val` families and `11` `test` families in `corpus/splits.v2.lock.json`,
  - all `5 + 2` hero benchmark fixtures in `benchmarks/v2/starters/`,
  - all `15` `tasks.json` generation tasks, `3` `smoke.json` generation tasks, and all `15` `benchmarks/v2/gen_unseen_subjects.json` entries.
- **Per-species acceptance gate (`rp-ai synth-corpus-validate`, added to `.github/workflows/ci.yml` `python` job in PR 2):**
  1. Pure self-contained `.rp` (`0` `include`s, `0` `surface_count`, LF UTF-8 without BOM, `40–160` lines).
  2. `rubberplant check` passes with `0` errors and `0` `RP03xx` warnings.
  3. `rubberplant stats` succeeds within `DEFAULT_BUDGET` (`200k` modules / `100k` primitives), `50 <= total_primitives <= 80,000`, non-zero 3D extent, and all `5..10` declared `tunable_params` pass Latin-hypercube box probes (`>= 80%` valid without budget/warning/runtime failure).
  4. Non-blank headless 2×2 `contact-sheet` render + visual spot-check sign-off (by authoring subagent + gallery review).
  5. **Strict anti-leakage & de-duplication gate:** Zero SHA-256 match and **`< 0.72`** normalized structural similarity (`normalize_rules_tokens`) against every `val` family, `test` family, and `full`/`smoke` fixture, plus **`< 0.85`** against every other `synth_corpus/` species (preventing copy-paste templates inside `synth_corpus/`).

---

## 5. Leakage-Proof Synthetic Datasets (`ml/src/rubberplant_ai/synth/`, PR 7)

### 5.1 Two-Level Leakage & Integrity Gate (`rp-ai synth-validate`)

Every compiled training record carries explicit `provenance`:
```json
{
  "provenance": {
    "origin": "corpus_train | synth_corpus | abop_example",
    "source_family_ids": ["conifer_layered_cedar"],
    "mutation_ops": ["AlphaRename", "StructStripQueryP"],
    "seed": 4201
  }
}
```
`rp-ai synth-validate <dataset_dir>` **hard-fails** (exit `1`) if:
1. Any record lacks `provenance`, or references any `val`/`test` family in `corpus/splits.v2.lock.json`, any path under `benchmarks/v2/`, or any starter hash in `benchmarks/v2/starters.lock.json` or `benchmarks/v2/cmaes/targets.{val,test}.v2.json`.
2. Any `.rp` block inside any user or assistant turn matches any `val`, `test`, `full`-fixture, or `smoke`-fixture file by SHA-256, OR scores **`>= 0.72`** normalized structural similarity (`normalize_rules_tokens`) against any held-out file.
3. Any `generation` prompt shares a `banned_tokens` entry from `benchmarks/v2/gen_unseen_subjects.json` or verbatim instruction text from `tasks.json` / `smoke.json`.
4. Any SFT record violates:
   - assistant token cap (`> 3,500` estimated tokens per `train=true` assistant turn),
   - **total sequence budget** (`> 11,500` estimated total tokens including `~1,000` vision tokens per attached image for L4 `max_seq_length=12288`, ensuring zero silent truncation of target `.rp` or EOS!),
   - `extractor.py` parsing on any `train=true` assistant turn, or
   - presence of at least one `"train": true` assistant turn (and `"train": false` on all system/user turns and all faulted/under-shot Turn 1 turns).
5. Any `grpo_train.jsonl` record contains viewer-only `silhouette_*` assertions (incompatible with headless CLI-only GRPO) or exceeds the GRPO prompt budget (`> 7,800` estimated prompt tokens).

### 5.2 Dataset Mix (`~5,500–6,800` Curated Multi-Turn Examples)

Rather than `5,000–20,000` repetitive tweaks of 45 files, build a balanced, plausibility-filtered multi-turn corpus across all **`~200–250` `train` species** (`45` `corpus/` train + `~150–200` `synth_corpus/`):

| Slice | Share | Target Count | Construction | Vision Attached? |
|---|---:|---:|---|---|
| **1. `param_edit` (fwd + rev)** | ~20% | ~1,200 | Manifest-bounded 1–3-axis `let`, `settings`, and `fn` perturbations (applied *before* optional `AlphaRename` at 40% rate); filtered for meaningful delta (`>= 10%` on target axis) and `edit_preservation` on untouched axes | `starter.png` (`768×768`) on ~75%; text-only on ~25% |
| **2. `struct_edit` (Reverse Ablation + Fwd)** | ~24% | ~1,440 | `StructStripWeight`, `StructAddWeight`, `StructInlineFn`, `StructInlineAs`, `StructStripQueryP`, `StructTruncateOrder`, `StructStripGcOrgans`, `StructPolyGcSwap` + optional `AlphaRename` (40%); verified with task assertions (`multi_seed`, `?P` boundary shift, `branch_order_growth`, `require_used`) | `starter.png` (`768×768`) on ~75% |
| **3. From-scratch `generation`** | ~20% | ~1,200 | `45` `corpus/` train families (~38%, capped at `<= 12` variants each) + `~160–200` `synth_corpus/` species (~62%), with optional `ParamLetSingle` variants and **zero `AlphaRename` / zero bare 1990s `abop_example` stick figures** so from-scratch generation preserves clean semantic botanical identifiers and rich 3D geometry | Text-only Turn 1; `turn1.png` on Critique turns |
| **4. Multi-turn `Repair`** | ~14% | ~840 | `FaultInject` pairs (50% edit-mode with optional 35% `AlphaRename`, 50% generation-mode with zero `AlphaRename`), using real `rubberplant check`/`stats` stderr diagnostics; **Turn 1 broken draft has `"train": false`**, Turn 2 fix has `"train": true` | Matches Turn 1 |
| **5. Multi-turn `Critique` (`<ACCEPT/>` + refine)** | ~22% | ~1,320 | ~25% valid Turn 1 (`"train": true`) across `param_edit`/`struct_edit`/`generation` → diverse grounded `stats` cross-check + `<ACCEPT/>` (`"train": true`); ~75% flawed Turn 1 (`"train": false`) stratified across `param_undershoot`/`param_noop` (~25%), `struct_incomplete` (~30%), `gen_scale_miss` (~20%), and `gen_underdeveloped`/`gen_query_p_overshoot` (~25%) + real `turn1.png` + `format_stats_summary(..., starter_stats=starter_stats)` → refined Turn 2 (`"train": true`) | **`turn1.png` (`768×768`) + `format_stats_summary`** |

- **Instruction & caption authoring (\$0):**
  - Primary generator: deterministic `stats`-grounded + `MetadataJson`-grounded template bank with diverse phrasing (both quantitative constraints like `"widen crown_width by at least 30% while keeping height within 15%"` and botanical phrasing).
  - Linguistic enrichment: optional `Gemini Helium` subagent pass paraphrasing ~1,000 instruction/caption pairs from `(MetadataJson, before/after stats, contact sheets)` so natural phrasing diversity matches human benchmarks at \$0 API spend.

### 5.3 Frozen JSONL Schema & Prompt Pack `v2` Alignment (Contract Between PR 7 & PR 8)

Dataset serialization **must** call [`load_prompt_pack(version="v2")`](../ml/src/rubberplant_ai/agent/prompts/__init__.py#L147), `build_generate_user_prompt`, `build_edit_user_prompt` (passing `starter_stats_summary=format_stats_summary(starter_stats)` on Turn 1 edit, matching [`loop.py`](../ml/src/rubberplant_ai/agent/loop.py#L140-L172)), `build_repair_user_prompt`, `build_critique_user_prompt`, and [`format_stats_summary`](../ml/src/rubberplant_ai/agent/stats_summary.py#L107) (passing `starter_stats=starter_stats` on edit Critique turns, matching [`loop.py`](../ml/src/rubberplant_ai/agent/loop.py#L290)) directly—zero duplicated prompt strings.

**SFT JSONL record (`train.jsonl` / `sft_dev.jsonl`):**
```json
{
  "id": "synth_repair_000412",
  "schema_version": 1,
  "task_kind": "param_edit | struct_edit | generation | repair | critique",
  "prompt_pack_version": "v2",
  "prompt_pack_sha256": "<64-hex>",
  "messages": [
    { "role": "system", "train": false, "parts": [{ "type": "text", "text": "<Prompt Pack v2>" }] },
    {
      "role": "user",
      "train": false,
      "parts": [
        { "type": "text", "text": "<build_edit_user_prompt(...)>" },
        { "type": "image", "path": "images/synth_repair_000412_starter.png" }
      ]
    },
    {
      "role": "assistant",
      "train": false,
      "parts": [{ "type": "text", "text": "<fault-injected Turn 1 draft — MASKED from loss!>" }]
    },
    {
      "role": "user",
      "train": false,
      "parts": [{ "type": "text", "text": "<build_repair_user_prompt(diagnostics=...)>" }]
    },
    {
      "role": "assistant",
      "train": true,
      "parts": [{ "type": "text", "text": "<2-4 concise grounded sentences>\n\n```rp\n<fixed .rp>\n```" }]
    }
  ],
  "provenance": {
    "origin": "corpus_train",
    "source_family_ids": ["weeping_willow_canopy"],
    "mutation_ops": ["AlphaRename", "FaultWarningOrBlank"],
    "seed": 412
  },
  "estimated_tokens": { "total": 9840, "vision": 1000, "assistant_trained": 1420 }
}
```

**GRPO JSONL record (`grpo_train.jsonl`, `~1,000` single-turn verifiable tasks):**
```json
{
  "id": "grpo_param_000088",
  "schema_version": 1,
  "category": "param_edit | struct_edit | generation",
  "prompt_pack_version": "v2",
  "prompt_pack_sha256": "<64-hex>",
  "base_dir": "examples",
  "prompt_messages": [
    { "role": "system", "parts": [{ "type": "text", "text": "<Prompt Pack v2>" }] },
    { "role": "user", "parts": [{ "type": "text", "text": "<Turn 1 prompt (text-only for Stage 2A)>" }] }
  ],
  "starter_source": "<.rp or null>",
  "starter_stats": "<stats JSON object or null>",
  "seed": 0,
  "assertions": [ { "kind": "stats_ratio_vs_starter", "role": "target", "...": "..." } ],
  "provenance": { "origin": "synth_corpus", "source_family_ids": ["..."], "mutation_ops": ["..."], "seed": 88 }
}
```

- **Concise assistant turn contract:** Every `train=true` assistant turn contains **1–3 crisp sentences (~50–120 tokens)** describing exact `let`/grammar changes (on Draft/Repair) or grounded against actually observed Turn-1 `stats` (on Critique — never fabricating post-compile `stats` before compilation), followed by one fenced ```` ```rp ```` block (`<= 3,500` tokens total) or `<ACCEPT/>` alone on the final line (~60–110 tokens).
- **Internal `sft_dev.jsonl` hygiene:** Hold out `~5%` of `train` topologies (e.g., `10` `synth_corpus/` species + `3` `corpus/` train families) exclusively for training loss / overfitting monitoring—**never** use `corpus/val` or `smoke.json` for SFT loss.

---

## 6. Training & Verifiable-Reward Pipeline (`ml/training/`, PR 8 & PR 9)

Heavy ML training packages live strictly in standalone `ml/training/requirements.txt` (isolated from `ml/pyproject.toml` and `ml/uv.lock`).

### 6.1 Stage 0 — Local 8 GB RTX 4070 Smoke-Test Harness (\$0)

Before spending any Colab compute units, `ml/training/smoke_test_local.py` runs locally on the RTX 4070 Laptop using **`unsloth/Qwen3.5-0.8B`** (~3 GB VRAM bf16 LoRA, identical tokenizer/chat template/`FastVisionModel` collator to `Qwen3.5-4B`) on a deterministic 64-example slice covering all 5 task types + multimodal images:
1. **Per-message loss-masking unit check:** Asserts `100%` of `message["train"] == False` tokens (system, user, image tokens, **and** faulted/under-shot Turn 1 assistant turns) are masked (`label == -100`), and `100%` of `message["train"] == True` assistant turns (including EOS) are unmasked.
2. **Zero-truncation check:** Asserts zero examples exceed `max_seq_length` (never silently clipping closing ```` ``` ```` or EOS).
3. **20-step training check:** Asserts clean forward/backward with images, zero NaN gradients, and monotonic loss reduction (`loss_end < 0.7 * loss_start`).
4. **Export round-trip check:** Saves language-only LoRA adapter, reloads, merges to bf16, verifies GGUF conversion command paired with untouched base `mmproj`, and runs 1 live `rp-ai edit` smoke check against local `llama-server`.

### 6.2 Stage 1 — Colab bf16 LoRA SFT (L4 24 GB / A100 40–80 GB)

- **Notebook & script:** `ml/training/sft_train.py` + `ml/training/colab_sft_qwen35.ipynb`.
- **Base & LoRA config (`Qwen/Qwen3.5-4B`):**
  - `FastVisionModel.from_pretrained("unsloth/Qwen3.5-4B", max_seq_length=12288, load_in_4bit=False)` (`bf16=True`, `use_gradient_checkpointing="unsloth"`).
  - **Freeze both vision encoder AND multimodal projector** (`finetune_vision_layers=False`, `finetune_multimodal_projector=False`, `finetune_language_layers=True`, `r=32`, `lora_alpha=64`, `lora_dropout=0.0`, all language attention + MLP + GDN linear projections). Freezing the projector guarantees exact bit-level compatibility when pairing the merged language GGUF (`Q5_K_M` / `Q8_0`) with the untouched base `mmproj-BF16.gguf` in `llama-server`. *(Unfreezing the projector is a clean v1.1 option if ever needed, and requires re-exporting `mmproj-BF16.gguf` via `convert_hf_to_gguf.py --mmproj`.)*
  - Effective batch size `16` (`per_device_train_batch_size=1`, `gradient_accumulation_steps=16`), `adamw_8bit`, cosine LR `1e-4` (`5%` warmup), `1.25` epochs (~470 steps near the `sft_dev` eval-loss minimum, avoiding the 2-epoch over-memorization observed in `sft_v1b_210`).
  - Assert zero truncated examples at dataset tokenization (`max_seq_length=22528` on Colab L4/A100 for real Qwen3.5 BPE on Prompt Pack v2 + multi-turn `.rp`).
  - Copy dataset from Google Drive / private HF repo to `/content/` SSD at session start; save checkpoints every `100` steps to Drive (`save_total_limit=3`).
- **Controlled ablation & Option A iteration:**
  - **SFT v1a:** `45` `corpus/` train families only (baseline ablation).
  - **SFT v1b:** Initial full `210` species (`45` `corpus/` train + `165` `synth_corpus/`, 2.0 epochs).
  - **SFT v1c (`sft_v1c_210`):** Full `210` species with Option A dataset & epoch fixes (zero `AlphaRename`/`abop_example` on generation, 25/75 `<ACCEPT/>`/refine critique split covering `param_noop`/`param_undershoot`/`struct_incomplete`/`gen_scale_miss`/`gen_ablate`, no fabricated pre-compile `stats` prose, `1.25` epochs).
  - Merge LoRA → convert to GGUF (`Q5_K_M` and `Q8_0`) paired with base `mmproj-BF16.gguf` for local RTX 4070 eval.

### 6.3 Stage 2 — Gated Single-Turn GRPO / RLVR (`linux-x64` Native AOT)

- **Entry gate:** Run Stage 2 **only if** Stage 1 SFT already achieves strong visual plausibility on `smoke.json` (e.g., VLM composite `>= 3.4`) while leaving measurable headroom on `compile@1`/`compile@3`, `zero_warning`, `budget_pass`, or `constraint_pass_all`.
- **Config (`ml/training/grpo_train.py` + `colab_grpo_qwen35.ipynb`):**
  - Initialize language-only bf16 LoRA from the best Stage 1 SFT adapter (`Qwen3.5-4B`).
  - `TRL GRPOTrainer`: single-turn `Draft` rollouts over `grpo_train.jsonl` (~1,000 verifiable `train`-only tasks), `num_generations=4` (L4) or `8` (A100), **`max_prompt_length=8192`** (zero truncation across all single-turn edit & generation prompts), **`max_completion_length=3072`**, `beta (kl_coef)=0.04`, `lr=5e-6`, `200–400` optimizer steps.
  - **No OpenGL viewer inside the GRPO loop:** Reward evaluation runs exclusively through a `4–8`-worker persistent `CliWorkerPool` over the Ubuntu 22.04 `linux-x64` Native AOT `rubberplant batch --json` binary (`check`, `stats`, multi-seed `stats`, and `?P` shift-probe `stats`), with `examples/surfaces/*.s` bundled beside the binary so valid `.s` includes resolve cleanly.

**Hierarchical Verifiable Reward `R(y) ∈ [-1.00, +2.00]` (with anti-reward-hacking guards):**

Early-stop gates return **absolute total rewards**; passing rollouts sum Gate 1–4 + shaping + penalties (clamped to `[-1.00, +2.00]`):

| Stage | Condition | Reward / Early-Stop Return |
|---|---|---|
| **Gate 1 — Extraction** | Single valid ```` ```rp ```` block parsed by `extractor.py` | Fail → **return `-1.00` (stop)**; Pass → `+0.10` |
| **Gate 2 — Compile & 0-Warn** | `rubberplant check` exit 0 (`+0.20`) + zero `RP03xx` warnings (`+0.10`) | Compile fail → **return `-0.60` (stop)**; Pass → up to `+0.30` (cum. `+0.40`) |
| **Gate 3 — Budget & Geometry** | `stats` within `200k`/`100k` + finite bbox + `total_primitives >= 20` + `width_max > 0` | Budget/runtime error → **return `-0.40` (stop)**; empty / `< 20` prims / `width_max <= 0` → **return `-0.35` (stop)**; Pass → `+0.20` (cum. `+0.60`) |
| **Gate 3.5 — No-Op Edit Guard** | On `param_edit` / `struct_edit`: reject verbatim starter copy (whitespace-normalized) or `0` target assertions passed with identical `stats` | No-op copy → **return `-0.30` (stop)** |
| **Gate 4 — Role-Separated Assertions** | Split task assertions by `AssertionRole` (`target` vs `preservation`):<br>• `edit`: `+0.80 * p_target + s` (`s ∈ [0, 0.15]` smooth distance shaping on target ratios/ranges) **`+ 0.30 * p_pres * I[p_target > 0]`** (preservation credit gated on making real target progress!)<br>• `generation`: `+1.10 * p_target + s` | Up to `+1.25` (cum. `+1.85`) |
| **Anti-cheat guard** | On `param_edit`: normalized rule similarity vs starter (`normalize_rules_tokens`) `< 0.90` (valid `let`/`settings` edits score `1.000`; stops sneaking extra spikes/rules to game `crown_width`) | `-0.40` unconditional |
| **Concise-output shaping** | • **Positive bonus** (gated on `p_target` so failing stubs earn `0`): `+0.15 * p_target` when `tok <= 2,200`, linearly decaying to `0` at `2,800`<br>• **Overlong penalty** (**unconditional**, never multiplied by `p_target`): linear ramp from `0` at `2,800` to `-0.25` at `max_completion_length = 3,072` | `-0.25` to `+0.15` (exact max `+2.00`) |

- **No naive `count == 0` rule-firing penalty:** Consistent with Prompt Pack `v2` ([`prompts/__init__.py`](../ml/src/rubberplant_ai/agent/prompts/__init__.py#L303-L307)), dormant `?P`/stochastic branches legitimately have `count == 0` in one run; feature-presence gaming is prevented instead by `source_contains_token(require_used=True)` + multi-seed / `?P` boundary-response checks.
- **Visual-drift safeguard:** Every `100` GRPO steps, export checkpoint to local RTX 4070 and check `smoke.json` rendered contact sheets + `rp-ai bench-judge` (~\$0.12 per 9-task smoke check) to confirm GRPO improves constraints without trading away botanical aesthetics.

---

## 7. Evaluation Discipline & Budget Audit

1. **Dev loop (strictly `smoke.json`):** All hyperparameter, data-mix, and SFT/GRPO checkpoint decisions use `benchmarks/v2/smoke.json` (`9` dev tasks, \$0 inference) + `sft_dev.jsonl` loss. **Never iterate on `tasks.json` or `gen_unseen.json`.**
2. **Milestone evaluation (`Zero-Shot Base`, `SFT v1a`, `SFT v1b`, `GRPO v1`):**
   - Run `benchmarks/v2/tasks.json` (`45` tasks) + `benchmarks/v2/gen_unseen.json` (`15` tasks) locally (\$0 inference), reporting:
     - `tasks.json` overall + per-category (`param_edit`, `struct_edit`, `generation` split into `12 seen_subject` / `3 unseen_subject` + `train` similarity memorization audit),
     - `gen_unseen.json` (`15` strictly unseen species),
     - wall time, tokens/turn, peak VRAM.
   - Run calibrated `rp-ai bench-judge` (`gemini:gemini-4-hydrogen` `medium`, ~\$0.58 per 45 tasks + ~\$0.20 per 15 `gen_unseen` tasks).
   - Generate blind `gallery.html` (zero VLM scores shown) for final head-to-head human grading of the winning Model v1 checkpoint vs. `gemini-4-neon-xhigh` / `gemini-4-hydrogen-xhigh`.
   - Optional \$0 Stage `4C` Regime C check on [`targets.test.v2.json`](../benchmarks/v2/cmaes/targets.test.v2.json) using fine-tuned Model v1 as the top-3 VLM family selector.

### Estimated External API Spend (Entire BP.5 Campaign)

| Item | Scope | Est. Paid API Cost |
|---|---|---:|
| `synth_corpus/` (`~150–200` new `train` species + caption enrichment) | Antigravity `Gemini Helium` subagents (subscription) | **\$0.00** |
| Local zero-shot & fine-tuned benchmark inference | Local RTX 4070 (`llama-server`) | **\$0.00** |
| Frontier reference on `gen_unseen.json` | `gemini-4-hydrogen` (`medium`) × 15 + VLM judge | ~\$1.40 |
| Calibrated VLM judge on milestones (Base + SFT v1a/v1b + GRPO) | `rp-ai bench-judge` × 3–4 milestones (`60` tasks each) | ~\$2.35–\$3.15 |
| **Total external API spend** *(Colab L4/A100 compute units separate)* | | **~\$3.75–\$4.55** |

*(Per `AGENTS.md`, ask for explicit approval before executing any live paid API call.)*

---

## 8. Scoped PR Plan & `/teamwork` Parallelization Map

Every PR follows [`AGENTS.md`](../AGENTS.md): branch `joce/<topic>`, LF line endings, full Expecto + Python + CI parity, and an independent adversarial review pass before squash-merging.

| PR | Branch | Scope | Coupling & Recommended Mode |
|---|---|---|---|
| **PR 1** | `joce/bp5-spec` | Author `docs/bp5-model-v1.md` and link from `docs/README.md`, `docs/battle-plan.md`, and `docs/roadmap.md`. | **Sequential (`/plan`)** — spec lock. |
| **PR 2** | `joce/bp5-synth-corpus-scaffold` | Freeze `benchmarks/v2/gen_unseen.json` + `gen_unseen_subjects.json` + `--suite gen_unseen` + `bench-validate` & memorization audit; create `synth_corpus/` manifest schema, `species_plan.json` (`150–200` disjoint species across all 11 categories), and `rp-ai synth-corpus-validate` CI gate so leakage/quality checks run from species #1. | **Sequential (`/plan`)** — locks exam subjects & validator before batch authoring. |
| **PR 3a–3d** | `joce/bp5-synth-corpus-batch-{1..4}` | **Top priority:** Author, compile, visually inspect (2×2 contact sheets), and land **~150–200 visually verified `train`-only plant species** in 3–4 clean category batches (~40–50 species each) via Antigravity `Gemini Helium` subagents (\$0 external API spend), passing `rp-ai synth-corpus-validate` on every batch. | **Parallel Wave 1 (`/teamwork`, `share` workspaces)** — internal parallel workers per category batch; also parallelizable with PR 4 & PR 5! |
| **PR 4** | `joce/bp5-local-baseline` | Fix `openai_compat.py` local `chat_template_kwargs.enable_thinking` symmetry (separating `llamacpp`/`llama-server` vs `ollama`) + tests; run \$0 local zero-shot baselines (`Qwen3.5-4B` + `9B` smoke, winning base on `tasks.json` + `gen_unseen.json`, plus `gemini-4-hydrogen` `medium` reference on `gen_unseen.json` after approval). | **Parallel Wave 1 with PR 3a–3d & PR 5 (`/teamwork`, `share` workspaces)** — `ml/clients/` + `benchmarks/v2/baselines/`. |
| **PR 5** | `joce/bp5-synth-pretty-print` | Pure F# `src/RubberPlant.Synth` (`PrettyPrint.fs`) + `fmt` CLI/`batch --json` + `CliWorker.fmt` + exhaustive round-trip AST, semantic `stats`, & idempotence Expecto tests (`65` examples, `67` corpus, `29` starters, and landed `synth_corpus/` species + edge cases); add `scripts/build-linux-aot.sh` (Ubuntu 22.04) and Linux Native AOT golden parity (`clang` + `zlib1g-dev`) in CI. | **Parallel Wave 1 with PR 3a–3d & PR 4 (`/teamwork`, `share` workspaces)** — F# `src/` + `tests/` + CI + thin `bridge` method. |
| **PR 6** | `joce/bp5-synth-mutators` | Implement pure F# mutators (`Rename.fs`, `ParamMutate.fs`, `StructMutate.fs` [Reverse Ablation + Forward], `FaultInject.fs`) + `mutate` CLI/`batch --json` (`--bounds-json` / `--bounds-file`) + `CliWorker.mutate` + Expecto tests (determinism, α-rename `stats` invariance, `?P` unpruning, `fn` inlining, `weight` collapse/expansion, verified across `corpus/` + `synth_corpus/`). | **Sequential (`/plan`)** — tightly coupled to PR 5 (`PrettyPrint.fs`, `RubberPlant.Synth.fsproj`, `Program.fs`). |
| **PR 7** | `joce/bp5-dataset-pipeline` | Implement `ml/src/rubberplant_ai/synth/` (`rp-ai synth-build`, `rp-ai synth-validate`): multi-worker dataset generation across `corpus/` (`45` train) + `synth_corpus/` (`~150–200`), strict two-level leakage + total-token + per-message `train` gate, `stats`/metadata instruction generator + optional `Gemini Helium` caption enrichment, Prompt Pack `v2` JSONL/image exporter, offline tests. | **Parallel Wave 2 with PR 8 (`/teamwork`, `share` workspaces)** — synchronized by §5.3 JSONL schemas. |
| **PR 8** | `joce/bp5-train-harness` | Implement `ml/training/`: standalone `requirements.txt`, Unsloth `FastVisionModel` language-only bf16 LoRA SFT script & Colab notebook, per-message `train` loss-masking & zero-truncation tests, **local 8 GB RTX 4070 `Qwen3.5-0.8B` smoke test**, TRL `GRPOTrainer` + `linux-x64` Native AOT `CliWorkerPool` reward engine (with no-op guard & role-separated assertions) + anti-hack unit tests, GGUF merge/export runbook. | **Parallel Wave 2 with PR 7 (`/teamwork`, `share` workspaces)**. |
| **PR 9** | `joce/bp5-model-v1-eval` | Execute Stage 1 Colab SFT (`v1a` 45-only ablation vs. `v1b` full `200+` species) and gated Stage 2 GRPO; evaluate on `smoke.json` (dev) → frozen `tasks.json` + `gen_unseen.json` + `rp-ai bench-judge` + blind human `gallery.html` + optional `4C` Regime C check; commit compact baselines and `docs/bp5-v1-eval-report.md`. | **Sequential (`/plan`)** — empirical training & closeout. |
