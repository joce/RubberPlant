# BP.4 Zero-Training Baseline Report (`benchmarks/v1/`)

Evaluates unfine-tuned multimodal LLMs (`gemini-4-neon`, `gemini-4-hydrogen`, `gemini-3.5-flash-lite`) with the 3-turn agentic editor/generator loop (`ml/src/rubberplant_ai/agent/`) on the frozen 45-task benchmark (`benchmarks/v1/tasks.json`), establishing the quantitative and visual baselines for **BP.5**.

---

## 1. Run Provenance & Harness Setup

- **Base git commit:** `a2116d5fb2246abc80827b5acdea2f5efa02877a` (`joce/bp4-baselines`)
- **Frozen benchmark:** `benchmarks/v1/tasks.json` (`suite="full"`, `version=1`, `n=45`), SHA-256 `ebc996be2b710709de2781eb4a8dd098897ed248d2677c7ce6e05d58d2c4070f`
- **Prompt pack:** SHA-256 `e25ad2e8cae5ca852a9a1c002969b7b54f17b4570e965cc833b3b761dbabfd00` (`3,522` tokens total: `1,558` syntax/semantics digest + `1,963` tokens across 8 `examples/*.rp` exemplars)
- **Engine & render config:** seed `0`, `budget = 200,000` modules / `100,000` primitives, `768x768` 2×2 contact sheets, `384x384` assertion silhouettes (`margin=2.2`), `256x256` multi-seed silhouettes (`workers=4`)
- **Sampling settings:** `temperature=0.2`, `attach_starter_image=True`, vision enabled
- **Pre-full smoke calibration (`smoke.json`, 9 dev tasks):** Run first on `gemini:gemini-4-hydrogen` (`thinking_level=None`, `max_tokens=16384`), achieving `compile@1=0.778`, `compile@3=1.000`, `zero_warning=1.000`, `assert-all=1.000` (`9/9`), `estimated_usd` \$1.0224. Two insights from `smoke` informed the full runs:
  1. Leaving `thinking_level` unset on Gemini 4 defaults to `"high"`, causing two Turn-1 `16384`-token `MAX_TOKENS` truncations on `generation` tasks (`smoke_gen_cypress`, `smoke_gen_tussock_grass`). Full Gemini 4 runs therefore pinned `thinking_level="medium"` and `max_tokens=32768`, eliminating all `MAX_TOKENS` truncations (`max_turn_out = 16,215` for Neon, `8,776` for Hydrogen).
  2. Twig-addition preservation bounds on `smoke_struct_oak_add_twigs` and `struct_oak_add_secondary_twigs` were widened from `polygon_count_ratio` `[0.75, 5.00]` to `[0.75, 20.00]` before running any full baselines, since populating secondary twigs with leaf clusters naturally scales leaf polygon count `> 5x`.

| Baseline ID | Model Spec | Thinking | Max Tokens | Input Tokens | Cached Tokens | Output Tokens | Est. Cost (USD) | Wall Time | Avg Turns |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-neon-medium` | `gemini:gemini-4-neon` | `medium` | 32768 | 1,093,721 | 328,100 | 419,012 | \$8.6313 | 1058.3s | 2.067 |
| `gemini-4-hydrogen-medium` | `gemini:gemini-4-hydrogen` | `medium` | 32768 | 1,072,310 | 337,190 | 294,954 | \$3.3401 | 395.8s | 2.089 |
| `gemini-3.5-flash-lite` | `gemini:gemini-3.5-flash-lite` | default (`minimal`) | 16384 | 1,161,413 | 471,257 | 99,317 | \$0.4695 | 71.3s | 2.289 |

> **Total live benchmark spend across the 3 full baselines:** \$12.4409 (\$13.4632 including the 9-task smoke calibration). Compact artifacts live in [`benchmarks/v1/baselines/`](../benchmarks/v1/baselines/README.md).

---

## 2. Overall & Per-Category Results

### 2.1 Overall (`n = 45`)

| Model | `compile@1` | `compile@3` | `zero_warning` | `budget_pass` | `render_pass` | `constraint_pass_all` | `constraint_pass_mean` | `unexercised_rules_free` | `avg_unexercised` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-neon` (`medium`) | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0.9556** (43/45) | **0.9881** | 1.000 | 0.000 |
| `gemini-4-hydrogen` (`medium`) | 0.9778 | **1.000** | **1.000** | **1.000** | **1.000** | 0.9333 (42/45) | 0.9837 | 1.000 | 0.000 |
| `gemini-3.5-flash-lite` | 0.8000 | 0.8889 | 0.8444 | 0.8889 | 0.8444 | 0.4000 (18/45) | 0.7094 | 0.900 | 0.125 |

### 2.2 Per-Category Breakdown (`n = 15` each)

| Category | Model | `compile@1` | `compile@3` | `zero_warning` | `render_pass` | `assert-all` | `assert-mean` | Avg Turns | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `param_edit` | `gemini-4-neon` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | 0.9333 (14/15) | 0.9778 | 2.000 | \$2.0163 |
| `param_edit` | `gemini-4-hydrogen` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | 0.9333 (14/15) | 0.9778 | 2.000 | \$0.9424 |
| `param_edit` | `gemini-3.5-flash-lite` | 1.000 | 1.000 | 1.000 | 1.000 | 0.6667 (10/15) | 0.9144 | 2.000 | \$0.1515 |
| `struct_edit` | `gemini-4-neon` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | **1.0000** (15/15) | **1.0000** | 2.000 | \$2.5042 |
| `struct_edit` | `gemini-4-hydrogen` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | **1.0000** (15/15) | **1.0000** | 2.000 | \$1.0835 |
| `struct_edit` | `gemini-3.5-flash-lite` | 0.600 | 0.6667 | 0.6667 | 0.6667 | 0.4000 (6/15) | 0.5722 | 2.400 | \$0.1963 |
| `generation` | `gemini-4-neon` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | **0.9333** (14/15) | **0.9867** | 2.200 | \$4.1107 |
| `generation` | `gemini-4-hydrogen` (`medium`) | 0.9333 | 1.000 | 1.000 | 1.000 | 0.8667 (13/15) | 0.9733 | 2.267 | \$1.3142 |
| `generation` | `gemini-3.5-flash-lite` | 0.8000 | 1.000 | 0.8667 | 0.8667 | 0.1333 (2/15) | 0.6414 | 2.467 | \$0.1216 |

**Headline takeaway:** Both `gemini-4-neon` (`95.6%`) and `gemini-4-hydrogen` (`93.3%`) clear `100%` `compile@3`, `0-warn`, and `struct_edit`, establishing a strong frontier visual-agent ceiling (\$3.34–\$8.63 per 45 tasks). In stark contrast, `gemini-3.5-flash-lite`—at roughly the compute/latency budget (`71s`, \$0.47) of the lightweight models targeted in **BP.5**—drops sharply on **`struct_edit` (`40.0%` `assert-all`, `66.7%` `compile@3`)** and **`generation` (`13.3%` `assert-all`)**.

---

## 3. Paired 45-Task Matrix

Status notation: `PASS(p/m, status)` when all `m` assertions passed; `FAIL(p/m, status)` when compilation succeeded (`final_ok=True`) but `m - p` assertions failed; `ERR(0/m, failed)` when the final turn failed compilation, budget, or warning checks (`final_ok=False`).

| # | Task ID | Category | `gemini-4-neon` (`med`) | `gemini-4-hydrogen` (`med`) | `gemini-3.5-flash-lite` |
|---:|---|---|---|---|---|
| 1 | `param_fir_wider_crown` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` |
| 2 | `param_fir_narrower_spire` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` |
| 3 | `param_apple_wider_vase` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` |
| 4 | `param_apple_thick_trunk` | `param_edit` | `PASS(2/2, refined)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 5 | `param_wisteria_longer_racemes` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` |
| 6 | `param_azalea_compact_mound` | `param_edit` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `FAIL(4/5, accepted)` |
| 7 | `param_banana_tall_broad` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` |
| 8 | `param_hartstongue_dense_rosette` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `FAIL(2/3, accepted)` |
| 9 | `param_papyrus_tall_fireworks` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(3/4, accepted)` |
| 10 | `param_umbel_wide_denser` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, refined)` | `FAIL(3/4, accepted)` |
| 11 | `param_gourd_sprawl_big_fruit` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(3/4, accepted)` |
| 12 | `param_mangrove_deeper_roots` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, refined)` |
| 13 | `param_olive_thick_broad` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` |
| 14 | `param_oak_wider_crown` | `param_edit` | `FAIL(2/3, accepted)` | `FAIL(2/3, accepted)` | `PASS(3/3, refined)` |
| 15 | `param_pine_steeper_droop` | `param_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 16 | `struct_fir_stochastic` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `FAIL(2/3, accepted)` |
| 17 | `struct_apple_stochastic` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `ERR(0/3, failed)` |
| 18 | `struct_umbel_poly_to_cup_gc` | `struct_edit` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` |
| 19 | `struct_papyrus_add_subrays` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 20 | `struct_fir_crown_prune_qp` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `FAIL(2/3, accepted)` |
| 21 | `struct_apple_add_fn_taper` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 22 | `struct_banana_add_stochastic` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `ERR(0/3, failed)` |
| 23 | `struct_hartstongue_add_as_seasonal` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 24 | `struct_mangrove_add_stochastic_roots` | `struct_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `ERR(0/4, failed)` |
| 25 | `struct_oak_add_secondary_twigs` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 26 | `struct_oak_poly_to_contourcup` | `struct_edit` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, refined)` |
| 27 | `struct_willow_ground_prune_qp` | `struct_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(3/4, accepted)` |
| 28 | `struct_shrub_stochastic_as_berries` | `struct_edit` | `PASS(7/7, accepted)` | `PASS(7/7, accepted)` | `ERR(0/7, failed)` |
| 29 | `struct_pine_add_fn_cones` | `struct_edit` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `ERR(0/5, failed)` |
| 30 | `struct_vine_box_prune_qp` | `struct_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(2/4, accepted)` |
| 31 | `gen_flattop_acacia` | `generation` | `PASS(6/6, accepted)` | `PASS(6/6, repaired)` | `FAIL(4/6, accepted)` |
| 32 | `gen_sword_fern_gc` | `generation` | `PASS(5/5, refined)` | `FAIL(4/5, accepted)` | `FAIL(4/5, accepted)` |
| 33 | `gen_cascade_bonsai` | `generation` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `PASS(5/5, accepted)` |
| 34 | `gen_fan_palm_crown` | `generation` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(2/4, refined)` |
| 35 | `gen_flowering_azalea_bush` | `generation` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `FAIL(3/5, refined)` |
| 36 | `gen_bamboo_grove` | `generation` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `FAIL(4/5, accepted)` |
| 37 | `gen_saguaro_cactus` | `generation` | `PASS(7/7, refined)` | `PASS(7/7, accepted)` | `PASS(7/7, accepted)` |
| 38 | `gen_tulip_bouquet` | `generation` | `PASS(6/6, accepted)` | `PASS(6/6, refined)` | `ERR(0/6, failed)` |
| 39 | `gen_taproot_system` | `generation` | `PASS(4/4, refined)` | `PASS(4/4, accepted)` | `FAIL(1/4, repaired)` |
| 40 | `gen_clipped_dome_topiary` | `generation` | `PASS(6/6, repaired)` | `PASS(6/6, accepted)` | `FAIL(5/6, accepted)` |
| 41 | `gen_orchid_raceme` | `generation` | `FAIL(4/5, refined)` | `FAIL(4/5, accepted)` | `FAIL(4/5, refined)` |
| 42 | `gen_baobab_tree` | `generation` | `PASS(7/7, refined)` | `PASS(7/7, accepted)` | `FAIL(6/7, refined)` |
| 43 | `gen_fruiting_vine_trellis` | `generation` | `PASS(7/7, refined)` | `PASS(7/7, refined)` | `ERR(0/7, failed)` |
| 44 | `gen_windswept_coastal_pine` | `generation` | `PASS(5/5, refined)` | `PASS(5/5, accepted)` | `FAIL(4/5, accepted)` |
| 45 | `gen_stochastic_winter_birch` | `generation` | `PASS(7/7, refined)` | `PASS(7/7, accepted)` | `FAIL(5/7, accepted)` |

**Paired cross-model observations:**
- **17 tasks passed by all 3 models:** 9 `param_edit`, 6 `struct_edit`, and 2 `generation` (`gen_cascade_bonsai`, `gen_saguaro_cactus`).
- **1 task failed by all 3 models (`gen_orchid_raceme`, 4/5 on every model):** Both `gemini-4-neon` (`seg=0, gc=38`) and `gemini-4-hydrogen` (`seg=0, gc=27`) constructed the entire orchid stem with generalized cylinders (`StartGC ... EndGC`) rather than bare `F` segments (`segment_count=0 < 12`). `gemini-3.5-flash-lite` did use `F` segments (`seg=14, gc=17`), but its arching basal leaf dipped to `bbox.min[1] = -0.7727 < -0.20`.
- **1 inverse frontier failure (`param_oak_wider_crown`):** Both `gemini-4-neon` (`polygon_count: 172 -> 605`, ratio `3.517`) and `gemini-4-hydrogen` (`172 -> 460`, ratio `2.674`) over-edited the scaffold on a parameter edit, exceeding `edit_preservation` (`[0.7, 2.2]`). `gemini-3.5-flash-lite` left topology untouched (`3/3`).
- **`gemini-4-neon` vs `gemini-4-hydrogen` delta (`+2.2%`, 43 vs 42):** Identical on `param_edit` (`14/15`) and `struct_edit` (`15/15`); separated solely on `gen_sword_fern_gc`, where Hydrogen's overarching fronds dipped slightly below ground (`bbox.min[1] = -0.2735 < -0.25`) while Neon curved fronds cleanly above `y = -0.25`.

---

## 4. Detailed Failure-Mode Breakdown (Targeting BP.5)

Across all turns and final submissions, **zero `extract_error` events** occurred on any model (fenced `.rp` adherence is 100%). The gap between `gemini-4-neon` (`95.6%`) and `gemini-3.5-flash-lite` (`40.0%`) concentrates into four concrete technical failure modes that `BP.5` training and data curation should target directly:

### 4.1 Syntax & Compiler Failures (`gemini-3.5-flash-lite`: 5 `struct_edit`, 2 `generation` final errors)

Turn-level `diagnostics` codes on `gemini-3.5-flash-lite` show exactly which RubberPlant rules small unfine-tuned models miss:

| Diagnostic | Turns Hit | Final Failures | Root Cause in Observed Outputs |
|---|---:|---:|---|
| `RP0001` | 10 turns | 2 tasks | Unexpected tokens around rule guards/delimiters (e.g., `struct_pine_add_fn_cones`: `unexpected '>'` / `expected ']'` from malformed `[...]` / rule body transitions; `struct_banana_add_stochastic`: `: ...` without `->` / `as`). |
| `RP0305` *(warning)* | 7 turns | 2 tasks | **Unclosed `StartGC` inside `[...]`** or invalid `ContourSides` (`gen_tulip_bouquet` Turn 2/3 regression, `gen_fruiting_vine_trellis` Turn 3; Turn 1/2 hit `ContourSides`). Unclosed `StartGC` blocks drop the malformed swept cylinder, leaving zero-warning gate `False`. |
| `RP0019` | 4 turns | 2 tasks | Bare `-> ;` empty RHS instead of `-> empty;` (`struct_apple_stochastic`, `struct_mangrove_add_stochastic_roots`). Repeated across all 3 turns without self-repair. |
| `RP0002` | 3 turns | 1 task | Missing `;` statement terminator before a new rule (`struct_shrub_stochastic_as_berries`). |
| `RP0206` | 1 turn | 0 tasks | Module expansion overflow on Turn 1 (repaired). (`gemini-4-neon` and `gemini-4-hydrogen` also each hit 2 `RP0206` overflows: `neon` on `gen_windswept_coastal_pine` Turn 1 and `gen_clipped_dome_topiary` Turn 2 critique; `hydrogen` on `gen_clipped_dome_topiary` Turn 1 and `gen_flattop_acacia` Turn 2 critique — each repaired on the next turn.) |
| `RP0127` / `RP0018` | 2 turns | 0 tasks | Unknown function/identifier on draft turns, repaired via diagnostics. |

> Note: **BP.5 target #1 (compiler syntax & `StartGC` pairing):** Generate paired SFT examples explicitly highlighting `empty` (never blank `-> ;`), `;` rule terminators, `when` vs `weight` exclusivity (`RP0010`), and scoped `StartGC ... EndGC` pairing inside `[...]`—and use GRPO/RLVR compile+warning rewards (`check_ok && len(warnings) == 0`) so small models learn reliable self-repair instead of looping on `RP0019`/`RP0305`.

### 4.2 Stochastic Branching Magnitude (`weight` + `multi_seed_distinct`)
- On `struct_fir_stochastic` and `gen_stochastic_winter_birch`, `gemini-3.5-flash-lite` produced valid `.rp` files that failed `multi_seed_distinct`:
  - `gen_stochastic_winter_birch`: used deterministic rules without active `weight` alternatives (`distinct_outcomes = 1/6`).
  - `struct_fir_stochastic`: added `weight` clauses whose angle/length perturbation was too subtle (`stats_rel=0.0133 < 0.025`, `sil_diff=0.0450 < 0.0500`), leaving 6-seed geometry almost unchanged.
- Meanwhile, `struct_apple_stochastic`, `struct_banana_add_stochastic`, `struct_mangrove_add_stochastic_roots`, and `struct_shrub_stochastic_as_berries` failed compilation on `weight`/`RP0019`/`RP0001`/`RP0002`.

> Note: **BP.5 target #2 (`weight` grammar + noticeable geometric variance):** Include stochastic conversion pairs in `BP.5` training data that perturb visible branching angles/lengths/sub-tiers (`>= 8–15 deg` / `0.75x–1.25x`) while using `when ... weight ...` safely when guards exist.

### 4.3 Spatial Awareness, `?P` Queries & `stats` Reasoning (`stats_range`, `stats_ratio_vs_starter`, `silhouette_band_ratio`)
- **Insufficient parameter deltas (4 `param_edit` misses on `3.5-flash-lite`):** Under-edited `crown_width` (`1.13x`, `1.25x`, `1.09x`) or `width_max` (`1.28x`) relative to `1.15x–1.30x` targets (`1.15`, `1.20`, `1.25`, `1.30`) even with starter images and Turn-2 numerical `stats` feedback visible (`accept`ed on Turn 2 anyway).
- **`?P` environmental queries (3 `struct_edit` misses on `3.5-flash-lite`):**
  - `struct_fir_crown_prune_qp`: shifted/shortened trunk (`trunk_order0_length ratio=0.210`) instead of preserving the scaffold.
  - `struct_willow_ground_prune_qp`: curtains still reached `bbox.min[1] = -0.7432`.
  - `struct_vine_box_prune_qp`: blew past `crown_width` (`6.243`) and pruned away 80% of segments (`ratio=0.200`).
- **3D coordinate & silhouette failures (`generation`, 13/15 failed on `3.5-flash-lite`):**
  - Missing below-ground geometry: `gen_taproot_system` grew purely above ground (`bbox.min[1]=0, bbox.max[1]=6.5`) with zero segments (`seg=0`).
  - Ground-plane/droop overshoot: `gen_sword_fern_gc` (`-5.762`), `gen_flowering_azalea_bush` (`-0.6131`), `gen_orchid_raceme` (`-0.7727`).
  - Under-populated foliage / wrong silhouette aspect: `gen_clipped_dome_topiary` (`foliage_primitives=0`), `gen_baobab_tree` (`foliage_primitives=1`), `gen_fan_palm_crown` (`foliage_primitives=13`, band ratio `1.290 < 1.60`), `gen_flattop_acacia` (`aspect_ratio=1.282 > 1.10`, band ratio `1.122 < 1.50`), `gen_bamboo_grove` (`aspect_ratio=1.222`), `gen_windswept_coastal_pine` (`lean_magnitude=0.1442`).

> Note: **BP.5 target #3 (`stats` self-critique + spatial 3D framing):** `gemini-3.5-flash-lite` frequently emitted `<ACCEPT/>` on Turn 2 *while failing quantitative `stats` constraints printed in the Turn-2 critique prompt* (`param_*`, `gen_clipped_dome_topiary`, `gen_sword_fern_gc`, `gen_bamboo_grove`, `gen_windswept_coastal_pine`). Training critique turns that explicitly compare `(stats.height, crown_width, bbox.min[1], foliage_primitives)` against the instruction before emitting `<ACCEPT/>` is a high-leverage win for small VLMs.

### 4.4 Edit Restraint & Bare-`F` vs `StartGC` Representation
- Both `gemini-4-neon` and `gemini-4-hydrogen` failed `param_oak_wider_crown` by inflating `polygon_count` `2.67x–3.52x` (`edit_preservation` cap `[0.7, 2.2]`) on what was strictly a parameter edit. Keeping topology untouched on `param_edit` tasks is worth enforcing explicitly in prompt & `BP.5` edit pairs.
- On `gen_orchid_raceme`, all 3 models built stems with `StartGC` splines (`seg=0`, `gc > 0`), revealing a natural bias whenever prompts ask for smooth herbaceous stems; future benchmarks (`v2`) should track `total_branch_length` or `segment_count + gc_count` if generalized-cylinder stems are intended to be valid.

---

## 5. Human Visual Grading Galleries (`rubric.md`, Pending)

Embedded standalone galleries (self-contained `.html` with `starter.png` + `final.png` contact sheets, morphology delta tables, assertion badges, and 3-axis 1–5 rating controls exporting `human_scores.json` per [`benchmarks/v1/rubric.md`](../benchmarks/v1/rubric.md)) are generated under gitignored `benchmarks/v1/runs/`:

| Run | Tasks | Gallery Path (Local, Gitignored) | Human Pass Status |
|---|---:|---|---|
| `gemini-4-neon` (`medium`) | 45 | `benchmarks/v1/runs/full_gemini-4-neon_medium/gallery.html` | Pending 1–5 grading pass |
| `gemini-4-hydrogen` (`medium`) | 45 | `benchmarks/v1/runs/full_gemini-4-hydrogen_medium/gallery.html` | Pending 1–5 grading pass |
| `gemini-3.5-flash-lite` | 45 | `benchmarks/v1/runs/full_gemini-3.5-flash-lite/gallery.html` | Pending 1–5 grading pass |
| `smoke` (`gemini-4-hydrogen`) | 9 | `benchmarks/v1/runs/smoke_gemini-4-hydrogen/gallery.html` | Dev calibration run |

To record human scores after grading in a browser, export `human_scores.json` from each gallery and summarize alongside `benchmarks/v1/baselines/*.json`.
