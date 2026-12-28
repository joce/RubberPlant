# RubberPlant → AI/ML L-System Battle Plan

> **Current state:** `BP.1`–`BP.6` are **implemented** on `master`: ABOP string L-system coverage (`v0.3`) and `BP.3.5` post-ABOP polish are complete, `RubberPlant.Viewer` and `batch --json` are live, **`BP.4`** established frozen `benchmarks/v2/` and frontier baselines ([`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md)), **`BP.5`** landed `RubberPlant.Synth`, `165` new `train`-only `synth_corpus/` species (`210` total train topologies), frozen `gen_unseen.json`, the leakage-proof SFT/GRPO training harness, and local `Qwen3.5-4B` Model v1 evaluations ([`bp5-v1-eval-report.md`](bp5-v1-eval-report.md)), and **`BP.6`** landed Turn-1 best-of-$K$ (`--draft-candidates K`), bounded `<think>` synthesis/training, and local `Qwen3.5-9B` Model v2 SFT + peak-selected GRPO evaluations ([`bp6-v2-eval-report.md`](bp6-v2-eval-report.md)).
> **Next up:** **`v1.0`** procedural botany ([`v1.0-battle-plan.md`](v1.0-battle-plan.md)); **Model v3** (rejection-sampled non-templated `<think>` traces + Turn-2 Critique GRPO, see [`bp6-v2-eval-report.md` §7](bp6-v2-eval-report.md#7-actionable-recommendations-for-model-v3)) is parked for Post-`v1.0`.
> **Hardware split:** Local **RTX 4070 Laptop (8 GB VRAM, 64 GB RAM)** for fast 3D rendering, synthetic dataset generation, local small-model inference, and training-script smoke tests; **Google Colab compute units (L4 24 GB / A100 40–80 GB)** (or rented 24–48 GB cloud GPU, ~USD 20–50 fallback) for real fine-tuning runs.

---

## Guiding Principles

1. **Spec first, code second.** Every phase begins with a short spec doc before writing code, matching [`roadmap.md`](roadmap.md) and [`language.md`](language.md).
2. **One repo, one language (`.rp`).** All F# projects (`RubberPlant.Core`, `RubberPlant.Backends`, `RubberPlant.Cli`, `RubberPlant.Viewer`, `RubberPlant.Synth`) live together in `RubberPlant`. Models author and edit `.rp` directly—never raw `.s` control-point dumps and never verbose JSON ASTs.
3. **Pure F# core, thin I/O shells.** Computation, budgets, geometry metrics, and AST mutation stay pure and deterministic in F#; rendering, agent orchestration, and ML training stay decoupled at the edges.
4. **Measure before training.** Push zero-training agents and black-box optimization (CMA-ES) first so every fine-tuning run has a concrete baseline to beat.
5. **Treat Model v1 as an iteration, not a lock-in.** Synthetic datasets + Colab LoRA runs take hours, not months—keep v1’s target language pure, bounded, and declarative, and let real Model v1 findings inform `v1.0` (scripting / space colonization) and Model v2.

---

## Target Architecture

```mermaid
flowchart LR
    RP[".rp Source / Mutator"] --> Core["RubberPlant.Core (Parse, Check, Derive, Budgets, Turtle)"]
    Core --> Stats["rubberplant stats (JSON Morphology)"]
    Core --> Mesh["RubberPlant.Backends (Mesh: GenCyl, Polygons, Surfaces)"]
    Mesh --> Export["OBJ / glTF / GLB"]
    Mesh --> Viewer["RubberPlant.Viewer (F# GPU: Window + Headless)"]
    Viewer --> Views["2x2 Contact Sheet PNG + Silhouettes"]
    Stats --> Agent["Python Harness: Agent Editor / CMA-ES / Dataset Gen"]
    Views --> Agent
    Agent --> Train["Colab / Cloud Training (SFT LoRA -> GRPO/RLVR)"]
    Train -. "Verifiable Reward Loop (Native AOT linux-x64)" .-> Core
```

---

## Phase 1 (`BP.1`): Core Hardening & Morphology Telemetry ✅

**Status:** Implemented on `master`.
- Execution guardrails (`--max-modules`, `--max-primitives`) with generous defaults on by default, safe under `rubberplant batch`.
- Deterministic `rubberplant stats` JSON morphology report over `Derived` + `Geometry`.

---

## Phase 2 (`BP.2`): Direct-from-`.rp` CLI-Driven 3D Viewer ✅

**Status:** Implemented on `master` (`#28`–`#33`).
- `src/RubberPlant.Viewer` (OpenGL 3.3): direct in-memory `.rp` → `Core` → `Mesh.build` → GPU buffers (zero OBJ/glTF round-trip).
- Headless offscreen batch mode (single views, 2×2 contact sheets, silhouettes, `stats`) + interactive window with `--watch` auto-reload, Layer 1/2 GPU tests, and CI Mesa checks.

---

## Phase 3 (`BP.3`): ABOP v0.3 (Chapters 4–6) & High-Quality 3D Output ✅

**Status:** Implemented on `master` (`#34`–`#41`).
- Generalized cylinders (`SweptMesh.fs`: closed `Circle` + open `Flat`, `UCup`, `VFold` contours with zero-trig parallel transport and collapsed-ring normal handling).
- Predefined bicubic Bézier `.s` surfaces (`~H`) + v0.3 `.s` organ assets.
- ABOP Ch 4 phyllotaxis, Ch 5 organs, Ch 6 timed DOL-systems (`at`, `TimedDerivation`, `--time`), and viewer developmental stepping / headless frame sequences.

---

## ABOP Coverage Complete (Ch 8 Closeout; Ch 7 `Mapl` & Ch 8 `Ifsg` Out of Scope) ✅

**Status:** Complete ([`roadmap.md`](roadmap.md)).
- `v0.3` covers all of ABOP's string L-system features (Chapters 1–6), and the Ch 8 closeout adds `examples/fig8-5a-elongating-leaf.rp`, `examples/fig8-5b-decreasing-leaf.rp`, and Core tests verifying Eq (8.1)↔(8.2) scale equivalence and Eq (8.4) / Fig 8.6 turtle composition with zero language changes.
- **Explicitly out of scope for `.rp`:** ABOP Ch 7 map/cellwork L-systems (`Mapl`) and Ch 8 standalone IFS tooling (`Ifsg`). Even ABOP ran those in separate programs outside `Pfg`; adding a second graph/physics or IFS paradigm to `.rp` would add permanent AST/parser/`stats` complexity with zero reuse in `BP.3.5`–`BP.5` (and extra surface area to exclude from `RubberPlant.Synth` and Model v1).

---

## Phase 3.5 (`BP.3.5`): High-Gain Post-ABOP Language Polish (Pre-`BP.4` / Pre-`BP.5`) ✅

**Status:** Implemented ([`bp3.5-language-polish.md`](bp3.5-language-polish.md)).
**Goal:** Pull in the highest-leverage post-1990 procedural botany features that stay **100% pure, deterministic, and bounded** in `.rp`—giving a big leap in botanical expressiveness (fruits, buds, smooth profiles, root systems, crown shaping) right before authoring the 40–60 seed plant families (`BP.4`) and training Model v1 (`BP.5`).

### Scope (`RubberPlant.Core` + `RubberPlant.Backends` verification)
1. **Verify & showcase pinched-end closed generalized cylinders (fruits, berries, buds, pods, smooth twig tips):**
   - [`SweptMesh.fs`](../src/RubberPlant.Backends/SweptMesh.fs) already handles collapsed rings with O(n) fallback normals (`#41`). Verify clean pinching at `!(0)` on both ends of a closed `Circle` sweep (no degenerate/inverted tip normals or glTF validator warnings) and add 2–3 fruit/bud/berry exemplar patterns.
2. **Positional-information math helpers & pure `fn` definitions (Prusinkiewicz 2001, lightweight):**
   - Add pure built-ins to [`Builtins.fs`](../src/RubberPlant.Core/Builtins.fs): `clamp(x, lo, hi)`, `lerp(a, b, t)`, `smoothstep(edge0, edge1, x)` (all exact/deterministic across platforms).
   - Add pure, non-recursive user-defined expression helpers (`fn profile(t) = …;`) in the prelude so authors and models get clean reusable shaping curves (crown taper, leaf/petal width profiles, fruit profiles) without imperative scripting or messy repeated expressions.
   - *(Optional check: consider whether a tiny piecewise-linear `curve` helper or deterministic seeded `rand()` expression adds clear value once `fn` + `smoothstep` are tested.)*
3. **Minimal environmentally-sensitive turtle queries (`?P` / `?H`, Prusinkiewicz 1994):**
   - Allow a module to query its current 3D position `?P(x, y, z)` and heading `?H(hx, hy, hz)` by running a lightweight turtle pass between derivation steps **only when a model uses query modules** (zero overhead for standard L-systems).
   - Unlocks **root systems** (staying below `y = 0`, branching density by soil depth), **ground-aware weeping branches** (stopping before clipping `y = 0`), and **crown envelopes** (pruning/shaping canopies to target silhouettes—especially valuable for `BP.4` CMA-ES matching).

### Explicitly Deferred to `v1.0` / Model v2 (Do NOT add before `BP.5`)
- **Bona fide imperative scripting (`Head : { … }`):** Breaks safe bounded execution in ~10 ms `batch`/GRPO loops, complicates type-safe AST mutation (`BP.5`) and `let`-parameter optimization (`BP.4`), and dilutes a small 4B model’s training signal. Revisit in `v1.0` after Model v1.
- **Full Open L-systems / Space Colonization / Light Transport (Měch 1996, Runions 2007, Palubicki 2009):** Major 3D spatial-simulation subsystem (voxels/KD-trees, light casting, multi-pass resource flux). Keep out of Model v1’s critical path; revisit for `v1.0` / Model v2.

### Exit Criteria
- `clamp`, `lerp`, `smoothstep`, and pure `fn` helpers are specced in [`language.md`](language.md), implemented, deterministic across platforms, and tested.
- Pinched `!(0)` closed contours render cleanly for fruits/buds/berries and pass glTF validation.
- `?P` / `?H` queries work cleanly with budgets, tested with at least one root system, one ground-aware weeping tree, and one crown-enveloped tree.

---

## Phase 4 (`BP.4`): Zero-Training Agent Loop, Seed Corpus & Hybrid Image Search ✅

**Status:** Implemented on `master` (`#48`–`#58`, `#61`–`#65`; specs [`bp4-zero-training-ai.md`](bp4-zero-training-ai.md) & [`bp4-benchmark-v2.md`](bp4-benchmark-v2.md); reports [`bp4-baseline-report.md`](bp4-baseline-report.md) & [`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md)).
- **4A (Harness, frozen `benchmarks/v2/`, calibrated judge & baselines):** `ml/` Python orchestrator over `batch --json` + headless `RubberPlant.Viewer`, Prompt Pack `v2` (`3,892` tok), frozen `benchmarks/v2/` (`45` full / `9` smoke + SHA-256 `starters.lock.json`), calibrated VLM judge (`gemini-4-hydrogen` `medium`, held-out Spearman $\rho = 0.8381$), and peak-thinking Gemini 4 baselines (`gemini-4-neon` `xhigh` ceiling: `45/45` `compile@1`/`compile@3`/`0-warn`/`assert-all`, `3.963` VLM composite).
- **4B (Botanical seed corpus):** 67 hero-grade archetypes passing `corpus-validate` and `CMAES_BUDGET`, locked in `corpus/splits.v2.lock.json` (`45 train / 11 val / 11 test`).
- **4C (Hybrid VLM + CMA-ES image fitter):** Frozen `targets.{val,test}.v2.json` (`11` targets each) and Regimes A/B/C baselines (`11/11` exact family recovery out of 67 families; `neon` Regime C beating Oracle unknown-azimuth Regime B at `0.773` fitted IoU / `0.735` unseen 3D IoU / `8.1°` azimuth error).

---

## Phase 5 (`BP.5`): Synthetic Dataset & Model Fine-Tuning (Model v1) ✅

**Status:** Implemented ([`bp5-model-v1.md`](bp5-model-v1.md); results & gap analysis in [`bp5-v1-eval-report.md`](bp5-v1-eval-report.md)).
**Goal:** Train a compact native VLM (**`Qwen/Qwen3.5-4B`**, bf16 LoRA; `Qwen/Qwen3.5-9B` zero-shot capacity check) that genuinely understands `.rp` L-systems, runs locally on an RTX 4070 Laptop (`8 GB` VRAM, `< 10 min / 45 tasks`, \$0 inference cost), and decisively beats unfine-tuned baselines on **unseen grammar families** (`benchmarks/v2/tasks.json` edits + `benchmarks/v2/gen_unseen.json`).

### 5A. `train`-Only Archetype Expansion (`synth_corpus/`), `gen_unseen.json` & Zero-Shot Baseline *(Up Front)*
- Lock frozen 15-task `benchmarks/v2/gen_unseen.json` + `gen_unseen_subjects.json` (resolving the `12/15` `train`-subject overlap in `tasks.json` generation prompts without mutating `tasks.json`) and add the `rp-ai synth-corpus-validate` CI gate.
- **`synth_corpus/` expansion (`~150–200` new `train`-only species, prioritized first in 3–4 clean batches):** Expand training topology diversity from `45` → `~200–250` distinct visually-verified plant species via Antigravity `Gemini Helium` subagents (\$0 external API spend), keeping the 67-family `corpus/` frozen.
- Fix local `openai_compat.py` symmetric `chat_template_kwargs.enable_thinking` and run \$0 local zero-shot baselines (`Qwen3.5-4B` / `9B`) before training.

### 5B. `RubberPlant.Synth` & Leakage-Proof Multi-Turn Datasets
- Pure F# `src/RubberPlant.Synth` (`IsAotCompatible`, `--reflectionfree`):
  - Round-tripping AST pretty-printer (`PrettyPrint.fs`, verified for AST & semantic `stats` invariance across all `examples/`, `corpus/`, `synth_corpus/`, and `benchmarks/v2/starters/`).
  - Deterministic seeded mutators (`Rename.fs` α-renaming, `ParamMutate.fs`, `StructMutate.fs` **Reverse AST Ablation** + forward mutations, `FaultInject.fs`) exposed via `rubberplant fmt` / `mutate` (`batch --json`).
  - Ubuntu 22.04-compatible `linux-x64` Native AOT CLI build for ~5–15 ms/rollout Colab verification.
- **Curated multi-turn SFT dataset (`~5,500–6,800` examples, Prompt Pack `v2`-aligned):** Balanced across `param_edit` (fwd+rev), Reverse-Ablation `struct_edit`, capped-per-family `generation`, synthetic/real `Repair`, and `Critique` (`<ACCEPT/>` + visual/stats refinement, with per-message `train` loss masking) with concise `<= 3,500`-token outputs (`enable_thinking=False` + 2–4 grounded reasoning lines), enforced by a strict two-level leakage gate (`rp-ai synth-validate`).

### 5C. Training Pipeline (Smoke-Test Local → Colab bf16 LoRA SFT → Gated GRPO)
1. **Stage 0 — Local sanity check (RTX 4070, 8 GB):** 20-step `Qwen3.5-0.8B` bf16 LoRA smoke test verifying per-message `train` loss masking, zero truncation, vision collation, loss decrease, and GGUF/`llama-server` round-trip.
2. **Stage 1 — Supervised Fine-Tuning (Colab L4 24 GB / A100):** Language-only bf16 LoRA (`load_in_4bit=False` per Qwen3.5 GDN precision guidance, frozen vision encoder & projector for exact base `mmproj` parity, `12K` context) comparing `45`-only (`v1a`) vs. `200+`-species (`v1b`).
3. **Stage 2 — Verifiable-Reward RL (GRPO / RLVR, gated on Stage 1):** Single-turn `Draft` GRPO over the Ubuntu 22.04 `linux-x64` Native AOT `rubberplant batch --json` pool (~5–15 ms/rollout, no OpenGL inside loop) with hierarchical compile/0-warn/budget/role-separated assertion rewards, anti-reward-hacking & no-op guards, and concise-output shaping.
4. **Evaluation:** Iterate strictly on `benchmarks/v2/smoke.json`; evaluate milestones on frozen `tasks.json` (with `12 seen / 3 unseen` generation breakdown + memorization audit), `gen_unseen.json`, `rp-ai bench-judge`, and blind human `gallery.html`.

### Exit Criteria
- Fine-tuned `Qwen3.5-4B` (GGUF + base `mmproj`) runs locally on RTX 4070 (`< 10 min / 45 tasks`, \$0 inference) and hits `>= 98%` `compile@3`, `>= 95%` `0-warn`, `>= 90%` `constraint_pass_all` on unseen edits + `gen_unseen.json`, and `>= 3.8` calibrated VLM composite, decisively outperforming the unfine-tuned base model.

---

## Phase 6 (`BP.6`): Model v2 (`Qwen3.5-9B`, Bounded Thinking & Peak-Selected GRPO) ✅

**Status:** Implemented ([`bp6-model-v2.md`](bp6-model-v2.md); results, Turn-2 `<think>` diagnostics, and Model v3 recommendations in [`bp6-v2-eval-report.md`](bp6-v2-eval-report.md)).
**Goal:** Close BP.5 Model v1's quantitative editing (`param_edit` / `struct_edit`) and unseen-species gaps by upgrading to **`Qwen/Qwen3.5-9B`** (bf16 language-only LoRA on Colab G4/A100, `Q4_K_M` + untouched base `mmproj-BF16.gguf` locally in `6,987 MiB` VRAM on RTX 4070 with `32k` quantized KV cache), restoring short bounded `<think>` scratchpads (`<= 512` tok) with explicit Turn-2 numeric ratio verification, and running peak-selected Native AOT GRPO (`save_steps=25`, `G=8` on A100-80GB / `G=4, ga=8` on A100-40GB) alongside `--draft-candidates 3`.
- **Outcome:** Set new local records on `tasks.json` (`95.6%` `compile@3`, `88.9%` `0-warn`, `0.577` `assert-mean`, `3.074` VLM composite on `sft_v2_9b`; `26.7%` `assert-all`, `3.689` `param_edit` VLM on `grpo_v2_9b_step75`), `gen_unseen.json` (`93.3%` `compile@3` on GRPO, `0.623` `assert-mean` on SFT, `0/15` memorization flags), and `smoke.json` `K=3` (`100%` `0-warn`, `0.556` `assert-all`, `0.824` `assert-mean`) at **\$1.2442** total external API spend (cap `$5.00`), while pinpointing rote templated `<think>` Turn-2 over-acceptance as the key Model v3 target.

---

## Antigravity Workflow & Execution Strategy

### Workspace Setup ✅
- **Project workspace:** `C:/code/RubberPlant` open as a Project in Antigravity.
- **Durable Rules + Skills:** Always-on invariants live in [`AGENTS.md`](../AGENTS.md) and on-demand runbooks live in `.agents/skills/` (`verify-and-goldens`, `cpfg-verification`).
- **Scoped conversations:** One conversation per spec or PR, grounded in `docs/` files in git; use `@` mentions for files or prior conversations, `/compact` on long threads, and `/learn` whenever you correct a recurring convention.

### Slash Command Map by Phase

- **`/grill-me`** — Before drafting any new spec (interactive interview to nail down edge cases and design choices).
- **`/plan`** — Before implementing a single well-scoped PR.
- **`/boost`** — Deep thinking, math/architecture rigor, and multi-perspective verification on hard design problems.
- **`/teamwork`** — Parallel swarm of workers when work splits cleanly into independent tracks.
- **`/goal`** — Long unattended verification loops (e.g., grinding examples until `cpfg` diffs, glTF validator, and tests all pass).

| Step | Status | Roadmap Alignment | Focus | Key Deliverable | `/boost` | `/teamwork` | Recommended Primary Mode |
|---|---|---|---|---|---|---|---|
| **BP.1** | ✅ Done | `v0.3` (tooling) | Core hardening | Budgets (`--max-modules`/`--max-primitives`) + `rubberplant stats` | No | No | `/grill-me` → `/plan` |
| **BP.2** | ✅ Done | `v0.3` (tooling) | 3D viewer | `RubberPlant.Viewer` (OpenGL 3.3, window + headless, 2×2 contact sheet) | Spec | Optional | `/boost` → `/plan` |
| **BP.3** | ✅ Done | `v0.3` (ABOP Ch 4–6) | ABOP v0.3 + 3D | Generalized cylinders (closed + open), `.s` compat, Ch 4–6, timed DOL | Yes | Yes | `/boost` → `/teamwork` / `/goal` |
| **Ch 8** | ✅ Done | `v0.3` (ABOP closeout) | Finish ABOP | `fig8-5a`/`fig8-5b` examples + Eq (8.1)↔(8.2) & Eq (8.4) tests *(Ch 7 `Mapl` & Ch 8 `Ifsg` out of scope)* | No | No | Direct 1-PR closeout |
| **BP.3.5** | ✅ Done | Pre-ML polish | Post-ABOP gains | `clamp`/`lerp`/`smoothstep`, pure `fn` helpers, pinched `!(0)` pole welding, `?P`/`?H` queries | **Yes** *(interleaved `?P`/`?H` semantics & `fn` scoping)* | No *(tight core PRs)* | `/grill-me` or `/boost` (spec) → `/plan` |
| **BP.4** | ✅ Done | AI/ML track | Zero-training AI | `ml/` agent harness, 67 hero families, frozen `benchmarks/v2/`, calibrated VLM judge, peak Gemini 4 & `4C` CMA-ES baselines | Yes | Yes | `/boost` + `/teamwork` |
| **BP.5** | ✅ Done | AI/ML track | Model v1 training | F# AST mutator (`RubberPlant.Synth`), `165` `synth_corpus/` species, leakage-proof SFT/GRPO harness, local `Qwen3.5-4B` v1 eval ([`bp5-v1-eval-report.md`](bp5-v1-eval-report.md)) | **Yes** (family splits, leakage prevention, GRPO rewards) | **Yes** (mutator, dataset builder, eval harness) | `/boost` (design) → `/teamwork` (pipeline) |
| **BP.6** | ✅ Done | AI/ML track | Model v2 (`9B` + thinking) | Turn-1 best-of-$K$ (`#83`), grounded `<think>` scratchpad dataset, `Qwen3.5-9B` bf16 LoRA SFT + peak-selected GRPO ([`bp6-v2-eval-report.md`](bp6-v2-eval-report.md)) | **Yes** (`<think>` loss masking, GRPO thinking budget, A100 VRAM math) | Optional (dataset vs. harness) | `/boost` (spec) → `/plan` (PRs 2–4) |
