# Roadmap

**Current version: `v1.0-P1`** (building on `v0.3.0`, `BP.3.5`, and `BP.4`–`BP.6`) — **Phase 1 of `v1.0` complete.** ABOP Chapters 1–6 and Chapter 8's L-system models, SVG/OBJ/glTF output, Native AOT CLI + `batch` / `batch --json`, execution budgets + `rubberplant stats`, the OpenGL 3.3 `RubberPlant.Viewer`, `BP.3.5` (`clamp`/`lerp`/`smoothstep`, `fn`, pinched-end pole welding, `?P`/`?H`), and **`v1.0-P1`** (unified `{ ... }` pure scripting, `Vec3`/named `record`/`let mut`/`module` zero-boxing flat lowering, full `fdlibm` determinism + stateless noise + rule `rand`/`randn`, monotone PCHIP `curve` & centripetal Catmull-Rom `contour`/`ContourBlend`, and `group`/`<<`/`>>`/`for_children`/`schedule` Fast Information Transfer) are implemented.

Version numbers below 1.0 are notional. What matters is the milestones and their order; see [`battle-plan.md`](battle-plan.md) for the post-ABOP phases (`BP.3.5`–`BP.6`).

| Version | Scope | Status |
|---|---|---|
| 0.1 | ABOP Chapter 1 | ✅ released |
| 0.2 | 3D output (OBJ, glTF); ABOP Chapters 2–3 | ✅ released |
| 0.3 | ABOP Chapters 4–6 & Ch 8 L-system closeout; budgets/`stats`; 3D GPU viewer; `BP.3.5`; `batch --json` (**ABOP L-system coverage complete**) | ✅ released |
| `BP.4` | Zero-training AI harness, 67-family botanical corpus, frozen `benchmarks/v2/`, calibrated VLM judge & `4C` CMA-ES baselines | ✅ complete ([`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md)) |
| `BP.5` | Synthetic dataset generation (`RubberPlant.Synth`), `165`-species `synth_corpus/`, and local `Qwen3.5-4B` Model v1 SFT + Native AOT GRPO | ✅ complete ([`bp5-v1-eval-report.md`](bp5-v1-eval-report.md)) |
| `BP.6` | Model v2: Turn-1 best-of-$K$ (`#83`), grounded `<think>` scratchpad dataset, and local `Qwen3.5-9B` SFT + peak-selected GRPO | ✅ complete ([`bp6-v2-eval-report.md`](bp6-v2-eval-report.md)) |
| `1.0-P1` | Pure built-in scripting (`{ ... }`, `let mut`, `Vec3`, `record`, `module`), full `fdlibm` math & noise/`rand`, PCHIP `curve` & Catmull-Rom `contour`, FIT (`group`/`<<`/`>>`/`for_children`/`schedule`), and 2 showcase heroes ([`v1.0-p1-spec.md`](v1.0-p1-spec.md)) | ✅ complete |
| `1.0-P2..P3C` | Next-gen procedural botany (`P2` spatial/soil/biomechanics → `P3A` strands/strain bark/PBR/instancing/viewer → `P3B` morphoelastic leaves & flowers → `P3C` living coupled fruits; [`v1.0-battle-plan.md`](v1.0-battle-plan.md)) | planned |

## 0.1: Chapter 1 ✅

- The language specification, [`language.md`](language.md).
- D0L-systems, turtle interpretation, branching (`[` `]`).
- Stochastic, context-sensitive and parametric L-systems, with the expression language.
- Interpretation (`as`) rules.
- A 3D turtle; backend-neutral geometry (segments, polygons).
- SVG backend, and the `rubberplant` CLI (`render`, `derive`, `check`).
- Every Chapter 1 figure as an example, each with a golden SVG checked in CI.

## 0.2: 3D output, Chapters 2–3 ✅

- ✅ Spec first: extend `language.md` for the turtle features of Chapters 2–3.
- ✅ Language: `consider:`, `tropism` and `elasticity` settings, `%` (cut), `empty`.
- ✅ Turtle: `$` (roll to horizontal), tropism, `G` and `.` (pulled forward from Ch 5),
  `{` starting an empty polygon.
- ✅ Checked against cpfg, the software that made ABOP's figures: `/` and `\` roll the way
  cpfg's do, tropism bends in cpfg's two steps, and SVG lines have straight ends. RubberPlant's
  3D geometry matches cpfg's for every Chapter 2 figure.
- ✅ The Chapter 2 figures as examples, with golden SVGs.
- ✅ `sin`, `cos` and `tan` give the same bits on every platform, so 3D output is reproducible.
- ✅ 3D geometry: segments are cylinders, as in ABOP's software, and polygons are triangulated
  ([`backends.md`](backends.md)).
- ✅ Mesh backends: OBJ and glTF (`.gltf`, `.glb`), checked with the Khronos glTF Validator in CI
  ([`backends.md`](backends.md)).
- ✅ The Chapter 3 figures as examples, with golden outputs, checked against cpfg.

## 0.3: Chapters 4–6, Ch 8 L-system closeout & tooling ✅

- ✅ Core hardening (`BP.1`, [`core-hardening.md`](core-hardening.md)): `--max-modules` / `--max-primitives` execution budgets and deterministic `rubberplant stats` JSON morphology telemetry.
- ✅ Direct-from-`.rp` 3D viewer (`BP.2`, [`viewer.md`](viewer.md)): OpenGL 3.3 `RubberPlant.Viewer` (interactive window with `--watch`, headless `snapshot` / 2×2 `contact-sheet` / binary `silhouette` / `sequence`, stateful `batch`, and Windows Native AOT).
- ✅ Generalized cylinders (`StartGC`/`EndGC`, closed `Circle` + open `Flat`/`UCup`/`VFold` contours), predefined bicubic Bézier `.s` surfaces (`include` + `~H`), `width_scale`, and deterministic `exp`/`log` (`BP.3`, [`v0.3-organs-animation.md`](v0.3-organs-animation.md)).
- ✅ ABOP Chapter 4 (phyllotaxis), Chapter 5 (organs & surfaces), Chapter 6 (timed DOL-systems `at`, `--time`, developmental stepping & `sequence`), and Chapter 8 L-system closeout (Eqs 8.1–8.2 / Fig 8.5 scale equivalence and Eq 8.4 / Fig 8.6 turtle composition).
- ✅ CLI startup time, which was about 180 ms of a typical run: a native (Native AOT)
  executable runs in about 35 ms, and `rubberplant batch` runs many commands in one
  process ([`README.md`](../README.md)).

## ABOP Scope Boundary (Out of Scope for `.rp`)

With `v0.3` and the Chapter 8 closeout, **100% of ABOP's string L-system chapters (Chapters 1–6 and Chapter 8's L-system models)** are covered. Two separate non-`Pfg` formalisms from the end of ABOP are explicitly **out of scope** for `.rp` (the former `0.4` slot is dropped):

- **Chapter 7 — Map & cellwork L-systems (`Mapl`):** Even in ABOP (Appendix A), planar/spherical cellular layers and 3D cellworks were simulated by a separate program (`Mapl`), not `Pfg`. Adding a second graph-rewriting and dynamic mass-spring/osmotic-pressure paradigm to `.rp` would permanently expand AST, parser, and `stats` complexity with zero reuse in `BP.3.5`–`BP.5` (`RubberPlant.Synth` and Model v1).
- **Chapter 8 — Iterated Function Systems (`Ifsg`):** Standalone affine-matrix / finite-automaton IFS rendering (`Ifsg`, Figs 8.2–8.3, 8.7–8.8) and Rayshade escape-time / distance-field scenes (Figs 8.4, 8.9) are outside `.rp`'s scope. Chapter 8's L-system results (Eqs 8.1–8.2 / Fig 8.5 elongating-internode vs decreasing-apex equivalence, Eq 8.4 / Fig 8.6 turtle composition, and Ch 1 fractals) work natively in `.rp` and are verified by examples and Core tests.

## Post-ABOP Language Polish (`BP.3.5`) ✅

- ✅ Deterministic positional-information built-ins (`clamp`, `lerp`, `smoothstep`) and pure, non-recursive prelude `fn` helpers ([`bp3.5-language-polish.md`](bp3.5-language-polish.md)).
- ✅ One-sided collapsed-pole welding in `SweptMesh.fs` for watertight `!(0)`-pinched closed `Circle` fruits, berries, buds, and seed pods.
- ✅ Minimal environmentally-sensitive turtle queries (`?P`/`?H`) with interleaved stage `0..n` kinematics, on-the-fly `as` interpretation, and zero-overhead fast path.

## Zero-Training AI, Corpus & Benchmark v2 (`BP.4`) ✅

- ✅ Python (`uv`) AI harness (`ml/`), persistent `batch --json` worker bridge, provider-agnostic LLM/VLM clients, and 3-call agent loop ([`bp4-zero-training-ai.md`](bp4-zero-training-ai.md)).
- ✅ 67 hero-grade botanical archetypes (`corpus/`) with locked `45 train / 11 val / 11 test` splits (`corpus/splits.v2.lock.json`) and CI `corpus-validate` gate.
- ✅ Truly frozen `benchmarks/v2/` suite (`45` full / `9` smoke + SHA-256 `starters.lock.json`), Prompt Pack `v2`, calibrated VLM judge, peak-thinking Gemini 4 baselines, and Stage `4C` hybrid VLM + CMA-ES baselines ([`bp4-benchmark-v2.md`](bp4-benchmark-v2.md), [`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md)).

## Synthetic Data & Local Model v1 (`BP.5`) ✅

- ✅ Pure F# `src/RubberPlant.Synth` (`PrettyPrint.fs`, 17 deterministic `SplitMix64` mutators, `fmt`/`mutate` CLI & `batch --json`, Linux Native AOT parity) and `165` new `train`-only `synth_corpus/` archetypes (`210` total train topologies) plus frozen 15-task `benchmarks/v2/gen_unseen.json`.
- ✅ Leakage-proof multi-turn SFT/GRPO pipeline (`ml/src/rubberplant_ai/synth/`, `ml/training/`), local RTX 4070 `Qwen3.5-0.8B` smoke test, and Colab bf16 language-only LoRA SFT (`sft_v1b_210`, `sft_v1c_210`) + Native AOT GRPO (`grpo_v1`) on `Qwen3.5-4B` under \$3.51 total external API spend ([`bp5-v1-eval-report.md`](bp5-v1-eval-report.md)).

## Model v2 (`BP.6`) ✅

- ✅ Opt-in Turn-1 early-exit best-of-$K$ verification (`--draft-candidates K`, `#83`), grounded bounded `<think>` synthetic dataset pipeline (`bp6_v2_9b`, `#85`), and `--enable-thinking` Qwen3.5 Jinja loss masking + peak-selected Native AOT GRPO training harness (`#86`).
- ✅ Trained `Qwen/Qwen3.5-9B` bf16 language-only LoRA SFT (`sft_v2_9b`, Colab G4 96 GB) + peak-selected Native AOT GRPO (`grpo_v2_9b_step75`, Colab A100-40GB), evaluated 100% locally on RTX 4070 (`Q4_K_M` + base `mmproj-BF16.gguf`, `6,987 MiB` VRAM, \$0 inference) under \$1.25 total external API spend ([`bp6-v2-eval-report.md`](bp6-v2-eval-report.md)).

## `1.0` (Next-Gen Procedural Botany)

Following `BP.6` (Model v2) is **`v1.0`**, specified in [`v1.0-battle-plan.md`](v1.0-battle-plan.md):

- ✅ **`v1.0-P1`** ([`v1.0-p1-spec.md`](v1.0-p1-spec.md)): Pure built-in scripting in `.rp` (unified `{ ... }` blocks on `-> do { ... }`, `as do { ... }`, and block `fn`, locally scoped value-copy `let mut`, `produce`/`produce_branch`, `Vec3`, named `record`s & `with`, optional `module` declarations with zero-boxing flat-`float[]` lowering, monotone PCHIP `curve`s & custom 2D Catmull-Rom `contour`s/`ContourBlend`, `group [forward|backward]` + `<<`/`>>` + $O(N)$ `for_children` + declarative `schedule`/`finalize`, full `fdlibm` determinism + stateless `hash`/`noise3`/`fbm3` + rule-only `rand`/`randn`, and 2 showcase heroes: `hero_p1_pipe_oak.rp` & `hero_p1_carbon_bough.rp`).
- **`v1.0-P2`:** Fixed-origin 3D light/shadow & soil voxels, self-pruning, space colonization, analytical SDF obstacles & climbing vines, shoot-root coupling, $O(N)$ cantilever biomechanics + reaction wood, and optional CLI Open L-systems JSON bridge.
- **`v1.0-P3A`:** Continuous PBR `material`s, hybrid vascular-strand fluted sweeps & welded branch collars, circumferential-strain procedural bark (macro displacement + embedded CPU-baked PBR maps in `.glb`), automatic glTF `EXT_mesh_gpu_instancing` (50k+ leaves) + `_WIND_DATA`, and upgraded OpenGL 3.3 PBR + soft-shadow + canopy-AO + translucency + wind `RubberPlant.Viewer`.
- **`v1.0-P3B`:** Morphoelastic / differential-growth leaves & flowers (venation relief/maps, margin buckling + optional bounded archetype relaxation, continuous bud-to-bloom unfolding).
- **`v1.0-P3C`:** Living physiologically coupled fruits (carpel-lobed & phyllotactic morphogenesis coupled to `P1` sugar-sink sizing, `P2` branch-load sag, and `P2` light-field ripening & sun-blush).

*(Multi-plant ecosystems, live interactive pruning, `v1.0` inverse botany, and `Model v3` — building on [`bp6-v2-eval-report.md`](bp6-v2-eval-report.md#7-actionable-recommendations-for-model-v3) — are parked cleanly for Post-`v1.0`.)*
