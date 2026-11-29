# RubberPlant → AI/ML L-System Battle Plan

> **Current state:** `BP.1`, `BP.2`, `BP.3` (`v0.3`), the ABOP Ch 8 L-system closeout, and **`BP.3.5` (post-ABOP language polish)** are **implemented** — **ABOP string L-system coverage is complete** (Ch 1–6 + Ch 8 L-systems; Ch 7 `Mapl` and Ch 8 `Ifsg` explicitly out of scope for `.rp`), alongside execution budgets + `rubberplant stats`, Native AOT + `batch`, direct-from-`.rp` OpenGL 3.3 `RubberPlant.Viewer` (headless + interactive + `--watch`), generalized cylinders (closed + open contours, with pinched `!(0)` closed-`Circle` pole welding), predefined `.s` bicubic Bézier surfaces, timed DOL-systems, `clamp`/`lerp`/`smoothstep`, pure prelude `fn` helpers, and `?P`/`?H` environmental queries.
> **Next up:** `BP.4` (Zero-training AI + seed corpus + CMA-ES) → `BP.5` (Synthetic data + Model v1 training).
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

## Phase 4 (`BP.4`): Zero-Training Agent Loop, Seed Corpus & Hybrid Image Search

**Spec:** [`bp4-zero-training-ai.md`](bp4-zero-training-ai.md) (`draft`).
**Goal:** Discover how far pretrained models + RubberPlant’s verifier/viewer go *with zero training*, build a rigorous evaluation benchmark, and solve the grammar-diversity bottleneck.

### 4A. Agentic L-System Editor & Generator (Python Harness)
- Thin Python orchestrator talking to `rubberplant batch` + `RubberPlant.Viewer` (headless).
- **Iterative loop (2–3 turns max):**
  1. Prompt a strong pretrained coding/VLM model with a compact [`language.md`](language.md) reference + 8 exemplar `.rp` files + user request (edit or create).
  2. Run `check` + budgeted `stats`; feed any compiler/budget errors straight back to the model.
  3. Render a 2×2 contact sheet PNG + `stats` JSON; let the VLM critique against the request and refine once.
- **Benchmark suite (save this for Phase 5!):** ~30–50 graded tasks split across:
  - *Parameter edits* ("wider crown, same height", "droopier branches")
  - *Structural edits* ("add secondary twigs", "make branching stochastic")
  - *From-scratch text generation* ("tall narrow spruce", "weeping willow", "fruiting shrub", "taproot system")
  - Track compile rate, budget pass rate, measured `stats` compliance, and human/VLM visual rating.

### 4B. Seed Library Expansion (~12 → ~40–60 Distinct Plant Families)
- Use the editor loop + manual curation to build a clean corpus of **40–60 genuinely distinct plant archetypes** (conifers, broadleaf deciduous, weeping trees, shrubs/bushes, palms, ferns, grasses, flowering & fruiting herbaceous plants, root systems, bonsai/gnarled forms), each written idiomatically with descriptive `let` constants, pure `fn` profiles, and swept/`.s` organs.

### 4C. Hybrid Image → L-System (VLM Proposal + CMA-ES)
- Given a target image (start with held-out synthetic renders for ground-truth testing, then move to real tree silhouettes/photos):
  1. VLM selects or adapts a `.rp` grammar family with exposed numerical `let` constants.
  2. **CMA-ES** optimizes those constants in parallel across headless `RubberPlant.Viewer` workers against a loss combining **multi-scale silhouette IoU + distance transform + `stats` proportions** (fixed seed during search, multi-seed verification at the end).

### Exit Criteria
- Documented zero-training baseline scores across your benchmark suite (showing exactly where unfine-tuned models struggle).
- 40–60 clean, diverse `.rp` grammar families checked into a dataset/archetypes directory.
- Working CMA-ES parameter fitter matching held-out synthetic tree silhouettes.

---

## Phase 5 (`BP.5`): Synthetic Dataset & Model Fine-Tuning (Model v1)

**Goal:** Train a compact model (e.g., Qwen3.5-4B or 7B–8B VLM/code model) that genuinely understands `.rp` L-systems and beats unfine-tuned baselines on **unseen grammar families**.

### 5A. F# AST Pretty-Printer & Controlled Mutator (`RubberPlant.Synth`)
- Pure round-tripping pretty-printer for [`Ast.fs`](../src/RubberPlant.Core/Ast.fs) (verified against all examples).
- Type-safe synthetic generators:
  - **Parameter variations:** Systematic sampling of `let` constants, angles, contraction ratios, tropism, `fn` parameters, and seeds.
  - **Structural variations:** Controlled grammar mutations (adding/pruning branching tiers, toggling stochastic `weight` branches, swapping monopodial/sympodial patterns) filtered immediately by `check` + budgets + `stats` plausibility.
- **Strict train/val/test split by grammar family**—never split by rendered image or parameter tweak.

### 5B. Geometry-Grounded Training Datasets (Generated Locally on RTX 4070)
1. **Edit dataset (start here):** Mutate a seed `.rp` → run both before & after through `stats` + `RubberPlant.Viewer` → discard broken/trivial/exploded pairs → generate natural-language edit instructions grounded in the *actual measured geometric delta* (optionally enriched by a VLM viewing before/after contact sheets).
2. **Generation dataset:** 5,000–20,000 diverse, plausibility-filtered plants across all 40–60+ families → 2×2 contact sheets + single-view shaded renders + `stats`-grounded captions.

### 5C. Training Pipeline (Smoke-Test Local → Train in Colab / Cloud)
1. **Local sanity check (RTX 4070, 8 GB):** Verify tokenization, formatting, loss decrease, and checkpointing on a tiny model/subset so zero compute units are wasted debugging.
2. **Stage 1 — Supervised Fine-Tuning (Colab L4 24 GB / A100 40–80 GB):** Upload local dataset to Google Drive / private HF repo (copying to `/content/` SSD at session start; checkpointing regularly to Drive). Run bf16 LoRA directly on `.rp` text for both editing (`(source, instruction) → edited_source`) and generation (`(description [, image]) → source`).
3. **Stage 2 — Verifiable-Reward RL (GRPO / RLVR, optional high-upside pass):** Drop a self-contained Native AOT `linux-x64` `rubberplant` binary straight into Colab (zero .NET SDK install) and use `rubberplant batch` (~10 ms/rollout) as the reward function:
   - Compiles with 0 errors/warnings?
   - Within module/primitive budget?
   - Matches target `stats` deltas / silhouette IoU?
4. **Evaluation:** Score on the Phase 4 benchmark and held-out grammar families against both the unfine-tuned base model and your frontier baseline.

### Exit Criteria
- Fine-tuned 4B–8B model runs locally on your RTX 4070 (quantized) and outperforms the unfine-tuned base model on unseen grammar families for compile rate, edit fidelity, and visual match.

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
| **BP.4** | Next | AI/ML track | Zero-training AI | Python agent editor, 40–60 seed families, CMA-ES image fitter, benchmark | **Yes** (CMA-ES loss & eval design) | **Yes — killer fit** (40–60 plant families + harness + CMA-ES in parallel) | `/teamwork` + `/boost` |
| **BP.5** | Upcoming | AI/ML track | Model v1 training | F# AST mutator, RTX 4070 synthetic data, Colab LoRA (+ Native AOT GRPO) | **Yes** (family splits, leakage prevention, GRPO rewards) | **Yes** (mutator, dataset builder, eval harness) | `/boost` (design) → `/teamwork` (pipeline) |
