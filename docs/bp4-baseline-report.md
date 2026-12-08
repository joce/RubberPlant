# BP.4 Zero-Training Baseline Report (`benchmarks/v1/`)

Evaluates unfine-tuned multimodal LLMs (`gemini-4-carbon`, `gemini-4-neon`, `gemini-4-hydrogen`, `gemini-3.5-flash-lite`) with the 3-turn agentic editor/generator loop (`ml/src/rubberplant_ai/agent/`) on the frozen 45-task benchmark (`benchmarks/v1/tasks.json`), combining automated geometric assertions with a full 180-specimen human visual grading pass ([`benchmarks/v1/rubric.md`](../benchmarks/v1/rubric.md)) to establish the quantitative and visual baselines for **BP.5**.

---

## 1. Run Provenance & Harness Setup

- **Base git commits:**
  - `a2116d5fb2246abc80827b5acdea2f5efa02877a` (`joce/bp4-baselines`): `gemini-4-neon-medium`, `gemini-4-hydrogen-medium`, `gemini-3.5-flash-lite`, and `smoke` calibration.
  - `642c353c8a7b2b8b43f854540fe58eef3ae0c2d2` -> `74056a4cbaa4dda96e6cc17bf63a2ed9e83fd4df` (`joce/bp4-baselines`): `gemini-4-carbon-medium` (added `gemini-4-carbon` pricing and `--timeout` CLI option).
- **Frozen benchmark:** `benchmarks/v1/tasks.json` (`suite="full"`, `version=1`, `n=45`), SHA-256 `ebc996be2b710709de2781eb4a8dd098897ed248d2677c7ce6e05d58d2c4070f`
- **Prompt pack:** SHA-256 `e25ad2e8cae5ca852a9a1c002969b7b54f17b4570e965cc833b3b761dbabfd00` (`3,522` tokens total: `1,558` syntax/semantics digest + `1,963` tokens across 8 `examples/*.rp` exemplars)
- **Engine & render config:** seed `0`, `budget = 200,000` modules / `100,000` primitives, `768x768` 2×2 contact sheets, `384x384` assertion silhouettes (`margin=2.2`), `256x256` multi-seed silhouettes
- **Sampling settings:** `temperature=0.2`, `attach_starter_image=True`, vision enabled
- **Pre-full smoke calibration (`smoke.json`, 9 dev tasks):** Run first on `gemini:gemini-4-hydrogen` (`thinking_level=None`, `max_tokens=16384`), achieving `compile@1=0.778`, `compile@3=1.000`, `zero_warning=1.000`, `assert-all=1.000` (`9/9`), `estimated_usd` \$1.0224. Two insights from `smoke` and one from `carbon` shaped the full runs:
  1. Leaving `thinking_level` unset on Gemini 4 defaults to `"high"`, causing two Turn-1 `16384`-token `MAX_TOKENS` truncations on `generation` tasks (`smoke_gen_cypress`, `smoke_gen_tussock_grass`). Full Gemini 4 runs therefore pinned `thinking_level="medium"` and `max_tokens=32768`, eliminating all `MAX_TOKENS` truncations on Neon (`max_turn_out = 16,215`) and Hydrogen (`8,776`), whereas reasoning-heavy Carbon still hit `32,768` output tokens on 3 complex `generation` Turn-1 drafts (`gen_flattop_acacia`, `gen_saguaro_cactus`, `gen_fruiting_vine_trellis`) before repairing on Turns 2–3.
  2. Heavy `gemini-4-carbon` `generation` calls emitted `19,328–32,768` thinking+output tokens (`195–352s` per HTTP turn), exceeding the original hardcoded `180s` HTTP read timeout. After Carbon completed `39/45` tasks under `--workers 4 --timeout 180` (with timeout retries inflating per-task wall times on `gen_sword_fern_gc` [`901.1s`] and `gen_clipped_dome_topiary` [`1576.2s`]), `--timeout 600 --workers 2` was exposed on `rp-ai bench` (`74056a4c`) and the final 6 `generation` tasks completed cleanly via `--resume` in `1515.4s` (`11009.8s` cumulative sum of all 45 per-task wall times).
  3. Twig-addition preservation bounds on `smoke_struct_oak_add_twigs` and `struct_oak_add_secondary_twigs` were widened from `polygon_count_ratio` `[0.75, 5.00]` to `[0.75, 20.00]` before running any full baselines, since populating secondary twigs with leaf clusters naturally scales leaf polygon count `> 5x`.

| Baseline ID | Model Spec | Thinking | Max Tokens | Input Tokens | Cached Tokens | Output Tokens | Est. Cost (USD) | Wall Time (Process / Task-Sum) | Avg Turns |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-carbon-medium` | `gemini:gemini-4-carbon` | `medium` | 32768 | 1,106,253 | 491,645 | 679,787 | \$16.1525 | 1515.4s (6-task resume)* / 11009.8s | 2.089 |
| `gemini-4-neon-medium` | `gemini:gemini-4-neon` | `medium` | 32768 | 1,093,721 | 328,100 | 419,012 | \$8.6313 | 1058.3s / 4019.5s | 2.067 |
| `gemini-4-hydrogen-medium` | `gemini:gemini-4-hydrogen` | `medium` | 32768 | 1,072,310 | 337,190 | 294,954 | \$3.3401 | 395.8s / 1487.1s | 2.089 |
| `gemini-3.5-flash-lite` | `gemini:gemini-3.5-flash-lite` | default (`minimal`) | 16384 | 1,161,413 | 471,257 | 99,317 | \$0.4695 | 71.3s / 279.2s | 2.289 |

*\*`gemini-4-carbon-medium` recorded `1515.39s` (`summary["wall_time_s"]`) for the resumed final 6 tasks (`--workers 2 --timeout 600`) after the initial 39 tasks ran under `--workers 4 --timeout 180`; `overall["wall_time_s"] = 11009.75s` sums per-task durations across all 45 tasks.*

> **Total live benchmark spend across the 4 full baselines:** \$28.5934 (\$29.6157 including the 9-task smoke calibration). Compact artifacts live in [`benchmarks/v1/baselines/`](../benchmarks/v1/baselines/README.md).

---

## 2. Overall & Per-Category Results

### 2.1 Overall (`n = 45`)

| Model | `compile@1` | `compile@3` | `zero_warning` | `budget_pass` | `render_pass` | `constraint_pass_all` | `constraint_pass_mean` | `unexercised_rules_free` | `avg_unexercised` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-carbon` (`medium`) | 0.9333 | **1.000** | **1.000** | **1.000** | **1.000** | 0.8667 (39/45) | 0.9665 | 1.000 | 0.000 |
| `gemini-4-neon` (`medium`) | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **0.9556** (43/45) | **0.9881** | 1.000 | 0.000 |
| `gemini-4-hydrogen` (`medium`) | 0.9778 | **1.000** | **1.000** | **1.000** | **1.000** | 0.9333 (42/45) | 0.9837 | 1.000 | 0.000 |
| `gemini-3.5-flash-lite` | 0.8000 | 0.8889 | 0.8444 | 0.8889 | 0.8444 | 0.4000 (18/45) | 0.7094 | 0.900 | 0.125 |

### 2.2 Per-Category Breakdown (`n = 15` each)

| Category | Model | `compile@1` | `compile@3` | `zero_warning` | `render_pass` | `assert-all` | `assert-mean` | Avg Turns | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `param_edit` | `gemini-4-carbon` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | 0.8000 (12/15) | 0.9389 | 2.000 | \$3.0449 |
| `param_edit` | `gemini-4-neon` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | **0.9333** (14/15) | **0.9778** | 2.000 | \$2.0163 |
| `param_edit` | `gemini-4-hydrogen` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | **0.9333** (14/15) | **0.9778** | 2.000 | \$0.9424 |
| `param_edit` | `gemini-3.5-flash-lite` | 1.000 | 1.000 | 1.000 | 1.000 | 0.6667 (10/15) | 0.9144 | 2.000 | \$0.1515 |
| `struct_edit` | `gemini-4-carbon` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | 0.8667 (13/15) | 0.9738 | 2.000 | \$3.5546 |
| `struct_edit` | `gemini-4-neon` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | **1.0000** (15/15) | **1.0000** | 2.000 | \$2.5042 |
| `struct_edit` | `gemini-4-hydrogen` (`medium`) | 1.000 | 1.000 | 1.000 | 1.000 | **1.0000** (15/15) | **1.0000** | 2.000 | \$1.0835 |
| `struct_edit` | `gemini-3.5-flash-lite` | 0.600 | 0.6667 | 0.6667 | 0.6667 | 0.4000 (6/15) | 0.5722 | 2.400 | \$0.1963 |
| `generation` | `gemini-4-carbon` (`medium`) | 0.800 | 1.000 | 1.000 | 1.000 | **0.9333** (14/15) | **0.9867** | 2.267 | \$9.5530 |
| `generation` | `gemini-4-neon` (`medium`) | **1.000** | 1.000 | 1.000 | 1.000 | **0.9333** (14/15) | **0.9867** | 2.200 | \$4.1107 |
| `generation` | `gemini-4-hydrogen` (`medium`) | 0.9333 | 1.000 | 1.000 | 1.000 | 0.8667 (13/15) | 0.9733 | 2.267 | \$1.3142 |
| `generation` | `gemini-3.5-flash-lite` | 0.8000 | 1.000 | 0.8667 | 0.8667 | 0.1333 (2/15) | 0.6414 | 2.467 | \$0.1216 |

**Headline takeaway:** All three Gemini 4 models clear `100%` `compile@3` and `0-warn`, with `gemini-4-neon` (`95.6%`) and `gemini-4-hydrogen` (`93.3%`) sweeping `struct_edit` (`15/15`) at \$3.34–\$8.63 per 45 tasks, while `gemini-4-carbon` (`86.7%`, \$16.15) ties `neon` on `generation` (`14/15`, sole solver of `gen_orchid_raceme`) and drops edits solely on `edit_preservation` over-editing. Crucially, the **blind human visual pass ([Section 5](#5-human-visual-grading-results-n--45--4--180-15-rubric)) reverses the Gemini 4 ranking**: `gemini-4-carbon` leads visually overall (`3.807` composite, `4.244` on `generation`), ahead of `gemini-4-neon` (`3.652`), `gemini-4-hydrogen` (`3.467`), and `gemini-3.5-flash-lite` (`2.422`, which drops sharply on `struct_edit` [`40.0%` `assert-all`] and `generation` [`13.3%` `assert-all`, `1.600` visual composite]).

---

## 3. Paired 45-Task Matrix

Status notation: `PASS(p/m, status)` when all `m` assertions passed; `FAIL(p/m, status)` when compilation succeeded (`final_ok=True`) but `m - p` assertions failed; `ERR(0/m, failed)` when the final turn failed compilation, budget, or warning checks (`final_ok=False`).

| # | Task ID | Category | `gemini-4-carbon` (`med`) | `gemini-4-neon` (`med`) | `gemini-4-hydrogen` (`med`) | `gemini-3.5-flash-lite` |
|---:|---|---|---|---|---|---|
| 1 | `param_fir_wider_crown` | `param_edit` | `FAIL(2/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` |
| 2 | `param_fir_narrower_spire` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` |
| 3 | `param_apple_wider_vase` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` |
| 4 | `param_apple_thick_trunk` | `param_edit` | `PASS(2/2, refined)` | `PASS(2/2, refined)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 5 | `param_wisteria_longer_racemes` | `param_edit` | `PASS(4/4, refined)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` |
| 6 | `param_azalea_compact_mound` | `param_edit` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `FAIL(4/5, accepted)` |
| 7 | `param_banana_tall_broad` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` |
| 8 | `param_hartstongue_dense_rosette` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `FAIL(2/3, accepted)` |
| 9 | `param_papyrus_tall_fireworks` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(3/4, accepted)` |
| 10 | `param_umbel_wide_denser` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, refined)` | `FAIL(3/4, accepted)` |
| 11 | `param_gourd_sprawl_big_fruit` | `param_edit` | `FAIL(3/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(3/4, accepted)` |
| 12 | `param_mangrove_deeper_roots` | `param_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, refined)` |
| 13 | `param_olive_thick_broad` | `param_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` |
| 14 | `param_oak_wider_crown` | `param_edit` | `FAIL(2/3, accepted)` | `FAIL(2/3, accepted)` | `FAIL(2/3, accepted)` | `PASS(3/3, refined)` |
| 15 | `param_pine_steeper_droop` | `param_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 16 | `struct_fir_stochastic` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `FAIL(2/3, accepted)` |
| 17 | `struct_apple_stochastic` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `ERR(0/3, failed)` |
| 18 | `struct_umbel_poly_to_cup_gc` | `struct_edit` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` |
| 19 | `struct_papyrus_add_subrays` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 20 | `struct_fir_crown_prune_qp` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `FAIL(2/3, accepted)` |
| 21 | `struct_apple_add_fn_taper` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 22 | `struct_banana_add_stochastic` | `struct_edit` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `PASS(3/3, accepted)` | `ERR(0/3, failed)` |
| 23 | `struct_hartstongue_add_as_seasonal` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 24 | `struct_mangrove_add_stochastic_roots` | `struct_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `ERR(0/4, failed)` |
| 25 | `struct_oak_add_secondary_twigs` | `struct_edit` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` | `PASS(2/2, accepted)` |
| 26 | `struct_oak_poly_to_contourcup` | `struct_edit` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, refined)` |
| 27 | `struct_willow_ground_prune_qp` | `struct_edit` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(3/4, accepted)` |
| 28 | `struct_shrub_stochastic_as_berries` | `struct_edit` | `FAIL(6/7, accepted)` | `PASS(7/7, accepted)` | `PASS(7/7, accepted)` | `ERR(0/7, failed)` |
| 29 | `struct_pine_add_fn_cones` | `struct_edit` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `ERR(0/5, failed)` |
| 30 | `struct_vine_box_prune_qp` | `struct_edit` | `FAIL(3/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(2/4, accepted)` |
| 31 | `gen_flattop_acacia` | `generation` | `PASS(6/6, refined)` | `PASS(6/6, accepted)` | `PASS(6/6, repaired)` | `FAIL(4/6, accepted)` |
| 32 | `gen_sword_fern_gc` | `generation` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `FAIL(4/5, accepted)` | `FAIL(4/5, accepted)` |
| 33 | `gen_cascade_bonsai` | `generation` | `FAIL(4/5, refined)` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `PASS(5/5, accepted)` |
| 34 | `gen_fan_palm_crown` | `generation` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `PASS(4/4, accepted)` | `FAIL(2/4, refined)` |
| 35 | `gen_flowering_azalea_bush` | `generation` | `PASS(5/5, accepted)` | `PASS(5/5, refined)` | `PASS(5/5, refined)` | `FAIL(3/5, refined)` |
| 36 | `gen_bamboo_grove` | `generation` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `PASS(5/5, accepted)` | `FAIL(4/5, accepted)` |
| 37 | `gen_saguaro_cactus` | `generation` | `PASS(7/7, repaired)` | `PASS(7/7, refined)` | `PASS(7/7, accepted)` | `PASS(7/7, accepted)` |
| 38 | `gen_tulip_bouquet` | `generation` | `PASS(6/6, accepted)` | `PASS(6/6, accepted)` | `PASS(6/6, refined)` | `ERR(0/6, failed)` |
| 39 | `gen_taproot_system` | `generation` | `PASS(4/4, accepted)` | `PASS(4/4, refined)` | `PASS(4/4, accepted)` | `FAIL(1/4, repaired)` |
| 40 | `gen_clipped_dome_topiary` | `generation` | `PASS(6/6, refined)` | `PASS(6/6, repaired)` | `PASS(6/6, accepted)` | `FAIL(5/6, accepted)` |
| 41 | `gen_orchid_raceme` | `generation` | `PASS(5/5, accepted)` | `FAIL(4/5, refined)` | `FAIL(4/5, accepted)` | `FAIL(4/5, refined)` |
| 42 | `gen_baobab_tree` | `generation` | `PASS(7/7, refined)` | `PASS(7/7, refined)` | `PASS(7/7, accepted)` | `FAIL(6/7, refined)` |
| 43 | `gen_fruiting_vine_trellis` | `generation` | `PASS(7/7, refined)` | `PASS(7/7, refined)` | `PASS(7/7, refined)` | `ERR(0/7, failed)` |
| 44 | `gen_windswept_coastal_pine` | `generation` | `PASS(5/5, accepted)` | `PASS(5/5, refined)` | `PASS(5/5, accepted)` | `FAIL(4/5, accepted)` |
| 45 | `gen_stochastic_winter_birch` | `generation` | `PASS(7/7, refined)` | `PASS(7/7, refined)` | `PASS(7/7, accepted)` | `FAIL(5/7, accepted)` |

**Paired cross-model observations:**
- **15 tasks passed by all 4 models:** 8 `param_edit`, 6 `struct_edit`, and 1 `generation` (`gen_saguaro_cactus`). Across all 45 tasks, **0 tasks failed all 4 models** (the union of all 4 baselines solves **45/45** tasks!).
- **Every `gemini-4` failure had at least one failing model only on `param_oak_wider_crown`:** All three Gemini 4 models failed `edit_preservation` on `param_oak_wider_crown` by inflating `polygon_count` above `[0.7, 2.2]` (`carbon` `18.384x`, `neon` `3.517x`, `hydrogen` `2.674x`), whereas `gemini-3.5-flash-lite` preserved topology cleanly (`3/3`).
- **`gemini-4-carbon` as sole solver of `gen_orchid_raceme` (5/5):** `carbon` constructed the orchid stem with bare `F` segments plus `StartGC` components (`seg=88, gc=17`), whereas `neon` (`seg=0, gc=38`) and `hydrogen` (`seg=0, gc=27`) used generalized cylinders exclusively (`segment_count=0 < 12`) and `3.5-flash-lite` used bare segments (`seg=14, gc=17`) but drooped below ground (`bbox.min[1] = -0.7727 < -0.20`).
- **`gemini-4-carbon` over-editing & trunk-representation misses:** Every edit failure on `carbon` (5/6 total failures) exceeded upper `edit_preservation` ratios (`param_fir_wider_crown` `seg=1.897x / gc=1.873x` vs `[0.65, 1.8]`; `param_gourd_sprawl_big_fruit` `seg=2.148x / gc=1.675x` vs `[0.75, 1.6]`; `param_oak_wider_crown` `poly=18.384x` vs `[0.7, 2.2]`; `struct_shrub_stochastic_as_berries` `seg=2.786x` vs `[0.5, 2.5]`; `struct_vine_box_prune_qp` `seg=2.669x` vs `[0.35, 1.3]`). Its sole `generation` miss (`gen_cascade_bonsai`, `4/5`) built the swept trunk with `StartGC ... EndGC` (`seg=0, gc=942`), triggering `branch_order_growth: order 0 has no populated segments` (`populated_orders = [1, 2, 3, 4, 5, 6]`, `lateral_ratio = 0.9068`).
- **`gemini-4-neon` vs `gemini-4-hydrogen` delta (`+2.2%`, 43 vs 42):** Identical on `param_edit` (`14/15`) and `struct_edit` (`15/15`); separated solely on `gen_sword_fern_gc`, where Hydrogen's overarching fronds dipped slightly below ground (`bbox.min[1] = -0.2735 < -0.25`) while Neon and Carbon curved fronds cleanly above `y = -0.25`.

---

## 4. Detailed Failure-Mode Breakdown (Targeting BP.5)

Across all turns and final submissions on `neon`, `hydrogen`, and `3.5-flash-lite`, **zero `extract_error` events** occurred (fenced `.rp` adherence is 100%); on `carbon`, **3 `extract_error` events** occurred exclusively on Turn-1 `generation` drafts that hit the `32,768` token cap (`gen_flattop_acacia`, `gen_saguaro_cactus`, `gen_fruiting_vine_trellis`), each recovering cleanly on Turns 2–3. Overall turn diagnostic events on Gemini 4 were rare (`carbon`: 1 `RP0206` on `gen_clipped_dome_topiary` Turn 1 + 1 `RP0004` on `gen_saguaro_cactus` Turn 2; `neon`: 2 `RP0206` + 1 `RP0305`; `hydrogen`: 2 `RP0206` + 1 `RP0127` + 1 `RP0305`, with 0 final failures).

The gap between frontier visual models (`neon` `95.6%`) and `gemini-3.5-flash-lite` (`40.0%`) concentrates into four concrete technical failure modes that **BP.5** training and data curation should target directly:

### 4.1 Syntax & Compiler Failures (`gemini-3.5-flash-lite`: 5 `struct_edit`, 2 `generation` final errors)

Turn-level `diagnostics` codes on `gemini-3.5-flash-lite` show exactly which RubberPlant rules small unfine-tuned models miss:

| Diagnostic | Turns Hit | Final Failures | Root Cause in Observed Outputs |
|---|---:|---:|---|
| `RP0001` | 10 turns | 2 tasks | Unexpected tokens around rule guards/delimiters (e.g., `struct_pine_add_fn_cones`: `unexpected '>'` / `expected ']'` from malformed `[...]` / rule body transitions; `struct_banana_add_stochastic`: `: ...` without `->` / `as`). |
| `RP0305` *(warning)* | 7 turns | 2 tasks | **Unclosed `StartGC` inside `[...]`** or invalid `ContourSides` (`gen_tulip_bouquet` Turn 2/3 regression, `gen_fruiting_vine_trellis` Turn 3; Turn 1/2 hit `ContourSides`). Unclosed `StartGC` blocks drop the malformed swept cylinder, leaving zero-warning gate `False`. |
| `RP0019` | 4 turns | 2 tasks | Bare `-> ;` empty RHS instead of `-> empty;` (`struct_apple_stochastic`, `struct_mangrove_add_stochastic_roots`). Repeated across all 3 turns without self-repair. |
| `RP0002` | 3 turns | 1 task | Missing `;` statement terminator before a new rule (`struct_shrub_stochastic_as_berries`). |
| `RP0206` | 1 turn | 0 tasks | Module expansion overflow on Turn 1 (repaired). (`carbon` hit 1 `RP0206` on `gen_clipped_dome_topiary` Turn 1; `neon` hit 2 on `gen_windswept_coastal_pine` Turn 1 and `gen_clipped_dome_topiary` Turn 2 critique; `hydrogen` hit 2 on `gen_clipped_dome_topiary` Turn 1 and `gen_flattop_acacia` Turn 2 critique — each repaired on the next turn.) |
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
- **Edit restraint (`edit_preservation`):** While `neon` and `hydrogen` failed `edit_preservation` once (`param_oak_wider_crown`: `polygon_count` `2.67x–3.52x` vs cap `[0.7, 2.2]`), `gemini-4-carbon` exceeded `edit_preservation` bounds on **5 tasks** (3 `param_edit`, 2 `struct_edit`, up to `18.384x` polygons on `param_oak_wider_crown` and `2.15x–2.79x` segments on `param_fir_wider_crown`, `param_gourd_sprawl_big_fruit`, `struct_shrub_stochastic_as_berries`, and `struct_vine_box_prune_qp`). Keeping starter topology and segment/polygon scale restrained during surgical edits is worth reinforcing explicitly in prompts and `BP.5` edit pairs.
- **Bare-`F` vs `StartGC` stems/trunks:** On `gen_orchid_raceme`, `neon` (`seg=0, gc=38`) and `hydrogen` (`seg=0, gc=27`) built the stem exclusively with `StartGC` splines rather than bare `F` segments (whereas `carbon` mixed both `seg=88, gc=17` and passed, and `3.5-flash-lite` had `seg=14, gc=17`); similarly on `gen_cascade_bonsai`, `carbon` (`seg=0, gc=942`) triggered `order 0 has no populated segments`. Future benchmarks (`v2`) should evaluate whether generalized-cylinder stems/trunks are intended to satisfy structural segment/order assertions alongside bare `F`.

---

## 5. Human Visual Grading Results (`n = 45 × 4 = 180`, 1–5 Rubric)

Every output across all 4 full baselines (`45 × 4 = 180` specimens) was graded 1–5 on `botanical_plausibility`, `instruction_fidelity`, and `fullness_and_organs` per [`benchmarks/v1/rubric.md`](../benchmarks/v1/rubric.md) (`142` written task notes across the 4 exports). Normalized score files are committed alongside the baseline summaries under [`benchmarks/v1/baselines/`](../benchmarks/v1/baselines/README.md).

### 5.1 Overall & Per-Category Visual Scores

| Model | Plausibility | Fidelity | Fullness | Composite | Head-to-Head vs Next (`W–T–L`) |
|---|---:|---:|---:|---:|---|
| `gemini-4-carbon` (`medium`) | **3.4222** | **4.4667** | **3.5333** | **3.8074** | `18–21–6` vs `neon`; `24–17–4` vs `hydrogen`; `35–7–3` vs `flash-lite` |
| `gemini-4-neon` (`medium`) | 3.3556 | 4.2000 | 3.4000 | 3.6519 | `17–26–2` vs `hydrogen`; `31–13–1` vs `flash-lite` |
| `gemini-4-hydrogen` (`medium`) | 3.2000 | 4.0667 | 3.1333 | 3.4667 | `31–14–0` vs `flash-lite` |
| `gemini-3.5-flash-lite` | 2.3778 | 2.6667 | 2.2222 | 2.4222 | — |

| Category (`n = 15`) | Model | Plausibility | Fidelity | Fullness | Composite |
|---|---|---:|---:|---:|---:|
| `param_edit` | `gemini-4-carbon` (`medium`) | **3.2667** | **4.4667** | **3.3333** | **3.6889** |
| `param_edit` | `gemini-4-neon` (`medium`) | 3.2000 | 4.1333 | 3.2667 | 3.5333 |
| `param_edit` | `gemini-4-hydrogen` (`medium`) | 3.2000 | 4.2667 | **3.3333** | 3.6000 |
| `param_edit` | `gemini-3.5-flash-lite` | **3.2667** | 3.8000 | 3.0667 | 3.3778 |
| `struct_edit` | `gemini-4-carbon` (`medium`) | 3.2000 | **4.1333** | **3.1333** | **3.4889** |
| `struct_edit` | `gemini-4-neon` (`medium`) | **3.2667** | 3.9333 | 3.0000 | 3.4000 |
| `struct_edit` | `gemini-4-hydrogen` (`medium`) | 3.2000 | 3.9333 | 2.8667 | 3.3333 |
| `struct_edit` | `gemini-3.5-flash-lite` | 2.3333 | 2.5333 | 2.0000 | 2.2889 |
| `generation` | `gemini-4-carbon` (`medium`) | **3.8000** | **4.8000** | **4.1333** | **4.2444** |
| `generation` | `gemini-4-neon` (`medium`) | 3.6000 | 4.5333 | 3.9333 | 4.0222 |
| `generation` | `gemini-4-hydrogen` (`medium`) | 3.2000 | 4.0000 | 3.2000 | 3.4667 |
| `generation` | `gemini-3.5-flash-lite` | 1.5333 | 1.6667 | 1.6000 | 1.6000 |

**Visual ranking insight:** `gemini-4-carbon` sweeps **first place on Composite and Fidelity in all three categories**, peaking on `generation` at **`3.800 / 4.800 / 4.133` (`4.244` composite, with 12/15 tasks at `5` fidelity and 0 below `4`; across all 45 tasks only 1 task scored below `4` fidelity)**—and even earning the only `5/5/5` of the entire evaluation (`gen_bamboo_grove`, *"Stunning"*). `gemini-4-neon` leads `struct_edit` plausibility (`3.267`) and trails Carbon narrowly on `generation` (`4.022`), while `gemini-4-hydrogen` stays competitive on edits (`3.600` / `3.333`) before lagging on open-ended `generation` (`3.467`). `gemini-3.5-flash-lite` matches Gemini 4 plausibility on `param_edit` (`3.267`, where the starter preserves plant anatomy) before collapsing on `generation` (`1.600` composite).

### 5.2 Automated Assertions vs. Human Visual Judgment

| Model | Automated Pass (`assert-all`) | Automated Fail (`assert-all=False`) |
|---|---|---|
| `gemini-4-carbon` (`medium`) | `n = 39`: `3.4359 / 4.4359 / 3.5641` (**`3.8120`**) | `n = 6`: `3.3333 / 4.6667 / 3.3333` (**`3.7778`**) |
| `gemini-4-neon` (`medium`) | `n = 43`: `3.3721 / 4.1860 / 3.4186` (**`3.6589`**) | `n = 2`: `3.0000 / 4.5000 / 3.0000` (**`3.5000`**) |
| `gemini-4-hydrogen` (`medium`) | `n = 42`: `3.2143 / 4.0714 / 3.1667` (**`3.4841`**) | `n = 3`: `3.0000 / 4.0000 / 2.6667` (**`3.2222`**) |
| `gemini-3.5-flash-lite` | `n = 18`: `2.7778 / 3.5000 / 2.6111` (**`2.9630`**) | `n = 27`: `2.1111 / 2.1111 / 1.9630` (**`2.0617`**) |

Comparing automated `constraint_pass_all` against human visual ratings exposes two complementary gaps in quantitative-only evaluation:

- **Evaluator false negatives on frontier models (assertion fails that look good visually):**
  - On `gemini-4-carbon`, the 6 tasks failing automated `edit_preservation` or `branch_order_growth` averaged **`4.667` fidelity / `3.778` composite**—actually *higher* fidelity than its 39 passing tasks (`4.436`):
    - `gen_cascade_bonsai` (`FAIL` on bare-`F` order-0 segment count) scored **`4/5/5`** (*"Great shape"*).
    - `param_gourd_sprawl_big_fruit` (`FAIL` on `segment_count` cap) scored **`4/5/4`**—the highest visual score across all 4 models.
    - `param_oak_wider_crown` (`FAIL` on `polygon_count` cap `18.384x`) scored **`3/5/3`**, outscoring `neon` (`2/4/2`), `hydrogen` (`2/4/2`), and passing `flash-lite` (`2/4/1`, *"overall terrible looking tree"*).
    - `param_fir_wider_crown` (`FAIL` on `segment_count` cap) tied `neon`/`hydrogen` at **`3/5/2`**.
  - On `gemini-4-neon`, `gen_orchid_raceme` (`FAIL` on bare-`F` segment count `0`) scored **`4/5/4`** (*"great looking flowers"*); on `gemini-4-hydrogen`, `gen_sword_fern_gc` (`FAIL` on `bbox.min[1] = -0.2735` vs `-0.25`) scored **`4/4/3`** (*"Good looking and quite plausible"*).
- **Evaluator false positives on `gemini-3.5-flash-lite` (all assertions pass, specimen fails visually):**
  - `gen_cascade_bonsai`: passed `5/5` automated assertions yet scored **`1/1/1`** (*"Doesn't look like a tree, bonzai or otherwise. Prompt about trunk going below rim not respected."*).
  - `gen_saguaro_cactus`: passed `7/7` automated assertions yet scored **`1/1/1`** (*"Utter failure"*).
  - `param_oak_wider_crown`: widened the crown (`crown_width` `1.616x`, passing `3/3` assertions) while leaving the weak starter's sparse topology untouched (`2/4/1`, *"overall terrible looking tree"*).

### 5.3 Paired 45-Task Visual Score Matrix (`Plausibility/Fidelity/Fullness`)

Each cell shows `<plausibility>/<fidelity>/<fullness>` alongside the automated result (`PASS`, `FAIL`, or `ERR`).

| # | Task ID | Category | `gemini-4-carbon` (`med`) | `gemini-4-neon` (`med`) | `gemini-4-hydrogen` (`med`) | `gemini-3.5-flash-lite` |
|---:|---|---|---|---|---|---|
| 1 | `param_fir_wider_crown` | `param_edit` | `3/5/2 (FAIL)` | `3/5/2 (PASS)` | `3/5/2 (PASS)` | `3/4/2 (PASS)` |
| 2 | `param_fir_narrower_spire` | `param_edit` | `3/4/2 (PASS)` | `3/5/2 (PASS)` | `3/5/2 (PASS)` | `3/4/2 (PASS)` |
| 3 | `param_apple_wider_vase` | `param_edit` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` |
| 4 | `param_apple_thick_trunk` | `param_edit` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` |
| 5 | `param_wisteria_longer_racemes` | `param_edit` | `2/4/3 (PASS)` | `2/4/3 (PASS)` | `2/4/3 (PASS)` | `2/4/3 (PASS)` |
| 6 | `param_azalea_compact_mound` | `param_edit` | `4/5/4 (PASS)` | `4/5/4 (PASS)` | `4/4/4 (PASS)` | `4/3/2 (FAIL)` |
| 7 | `param_banana_tall_broad` | `param_edit` | `3/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` |
| 8 | `param_hartstongue_dense_rosette` | `param_edit` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (FAIL)` |
| 9 | `param_papyrus_tall_fireworks` | `param_edit` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (FAIL)` |
| 10 | `param_umbel_wide_denser` | `param_edit` | `4/4/3 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (FAIL)` |
| 11 | `param_gourd_sprawl_big_fruit` | `param_edit` | `4/5/4 (FAIL)` | `3/3/3 (PASS)` | `3/5/4 (PASS)` | `4/3/3 (FAIL)` |
| 12 | `param_mangrove_deeper_roots` | `param_edit` | `3/5/4 (PASS)` | `3/4/4 (PASS)` | `3/5/4 (PASS)` | `3/3/4 (PASS)` |
| 13 | `param_olive_thick_broad` | `param_edit` | `3/5/4 (PASS)` | `3/4/4 (PASS)` | `3/4/4 (PASS)` | `3/4/4 (PASS)` |
| 14 | `param_oak_wider_crown` | `param_edit` | `3/5/3 (FAIL)` | `2/4/2 (FAIL)` | `2/4/2 (FAIL)` | `2/4/1 (PASS)` |
| 15 | `param_pine_steeper_droop` | `param_edit` | `3/5/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` |
| 16 | `struct_fir_stochastic` | `struct_edit` | `3/5/2 (PASS)` | `4/4/2 (PASS)` | `4/4/2 (PASS)` | `3/3/2 (FAIL)` |
| 17 | `struct_apple_stochastic` | `struct_edit` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `1/1/1 (ERR)` |
| 18 | `struct_umbel_poly_to_cup_gc` | `struct_edit` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/3/3 (PASS)` |
| 19 | `struct_papyrus_add_subrays` | `struct_edit` | `4/5/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` |
| 20 | `struct_fir_crown_prune_qp` | `struct_edit` | `3/5/2 (PASS)` | `3/4/2 (PASS)` | `3/4/2 (PASS)` | `3/4/2 (FAIL)` |
| 21 | `struct_apple_add_fn_taper` | `struct_edit` | `3/4/3 (PASS)` | `4/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` |
| 22 | `struct_banana_add_stochastic` | `struct_edit` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `1/1/1 (ERR)` |
| 23 | `struct_hartstongue_add_as_seasonal` | `struct_edit` | `4/3/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `4/4/4 (PASS)` |
| 24 | `struct_mangrove_add_stochastic_roots` | `struct_edit` | `3/4/4 (PASS)` | `3/4/4 (PASS)` | `3/4/4 (PASS)` | `1/1/1 (ERR)` |
| 25 | `struct_oak_add_secondary_twigs` | `struct_edit` | `3/4/3 (PASS)` | `2/4/2 (PASS)` | `2/4/1 (PASS)` | `2/3/1 (PASS)` |
| 26 | `struct_oak_poly_to_contourcup` | `struct_edit` | `2/4/2 (PASS)` | `2/4/1 (PASS)` | `2/4/1 (PASS)` | `2/4/1 (PASS)` |
| 27 | `struct_willow_ground_prune_qp` | `struct_edit` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/2/3 (FAIL)` |
| 28 | `struct_shrub_stochastic_as_berries` | `struct_edit` | `3/4/3 (FAIL)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `1/1/1 (ERR)` |
| 29 | `struct_pine_add_fn_cones` | `struct_edit` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `3/4/3 (PASS)` | `1/1/1 (ERR)` |
| 30 | `struct_vine_box_prune_qp` | `struct_edit` | `3/4/3 (FAIL)` | `3/3/3 (PASS)` | `3/3/2 (PASS)` | `2/2/2 (FAIL)` |
| 31 | `gen_flattop_acacia` | `generation` | `3/4/3 (PASS)` | `4/4/4 (PASS)` | `3/3/3 (PASS)` | `3/2/3 (FAIL)` |
| 32 | `gen_sword_fern_gc` | `generation` | `4/5/4 (PASS)` | `4/4/4 (PASS)` | `4/4/3 (FAIL)` | `1/2/1 (FAIL)` |
| 33 | `gen_cascade_bonsai` | `generation` | `4/5/5 (FAIL)` | `4/5/4 (PASS)` | `4/5/3 (PASS)` | `1/1/1 (PASS)` |
| 34 | `gen_fan_palm_crown` | `generation` | `4/5/5 (PASS)` | `4/5/4 (PASS)` | `4/5/4 (PASS)` | `2/2/2 (FAIL)` |
| 35 | `gen_flowering_azalea_bush` | `generation` | `4/4/4 (PASS)` | `4/4/4 (PASS)` | `3/4/4 (PASS)` | `2/3/3 (FAIL)` |
| 36 | `gen_bamboo_grove` | `generation` | `5/5/5 (PASS)` | `4/5/4 (PASS)` | `3/4/3 (PASS)` | `2/2/2 (FAIL)` |
| 37 | `gen_saguaro_cactus` | `generation` | `4/5/4 (PASS)` | `3/4/3 (PASS)` | `3/3/3 (PASS)` | `1/1/1 (PASS)` |
| 38 | `gen_tulip_bouquet` | `generation` | `3/4/4 (PASS)` | `3/4/4 (PASS)` | `3/4/3 (PASS)` | `1/1/1 (ERR)` |
| 39 | `gen_taproot_system` | `generation` | `4/5/5 (PASS)` | `4/5/4 (PASS)` | `3/4/3 (PASS)` | `1/1/1 (FAIL)` |
| 40 | `gen_clipped_dome_topiary` | `generation` | `4/5/5 (PASS)` | `3/5/4 (PASS)` | `3/4/4 (PASS)` | `2/2/1 (FAIL)` |
| 41 | `gen_orchid_raceme` | `generation` | `4/5/4 (PASS)` | `4/5/4 (FAIL)` | `3/4/3 (FAIL)` | `1/2/2 (FAIL)` |
| 42 | `gen_baobab_tree` | `generation` | `3/5/3 (PASS)` | `3/4/4 (PASS)` | `3/4/3 (PASS)` | `1/1/1 (FAIL)` |
| 43 | `gen_fruiting_vine_trellis` | `generation` | `3/5/3 (PASS)` | `3/4/4 (PASS)` | `2/3/2 (PASS)` | `1/1/1 (ERR)` |
| 44 | `gen_windswept_coastal_pine` | `generation` | `4/5/4 (PASS)` | `3/5/4 (PASS)` | `3/4/3 (PASS)` | `2/2/2 (FAIL)` |
| 45 | `gen_stochastic_winter_birch` | `generation` | `4/5/4 (PASS)` | `4/5/4 (PASS)` | `4/5/4 (PASS)` | `2/2/2 (FAIL)` |

### 5.4 Qualitative Findings & Implications for `corpus/`, `BP.5`, and `v2`

1. **Starter corpus ceiling on `param_edit` & `struct_edit` (`3.200–3.267` plausibility ceiling):**
   - While `gemini-4-carbon` and `gemini-4-neon` reach `3.600–3.800` plausibility on from-scratch `generation` (`gemini-4-hydrogen` remains at `3.200`), all three Gemini 4 models plateau around `3.20–3.27` on edits because specific benchmark starters (`corpus/archetypes/` test families and `benchmarks/v1/fixtures/`) carry visible artifacts noted across every model:
     - **Perfect symmetry in `TOP` view:** `conifer_pyramidal_fir` / `bench_pine_starter.rp` (`"super symmetric 6-branched star from above"`), `broadleaf_orchard_apple` (`"too regular when seen from the top"`, even after stochasticity edits), `bench_weeping_willow_starter.rp` (`"looks like a perfect star from above"`), and `root_aerial_prop` (`"Too regular spread of major roots from above"`).
     - **Organ & attachment flaws:** broad leaf-like polygons instead of needle clusters on fir/pine (`"needles look like bread leaves"` / `"needles look like leaves"`), oversized purple/plum-like fir cones, floating racemes in `weeping_pergola_wisteria` (`"floating racemes (initial condition)"`), sparse/flat oak foliage in `bench_oak_starter.rp` (`"overall terrible looking tree"`, `2/4/1`–`2/4/2` on edits), and occluded/thin trunk proportions on `desert_gnarled_olive`.
   - *Action:* Leave frozen `benchmarks/v1/tasks.json` starters unchanged so benchmark continuity stays exact, and use these findings to prioritize `corpus/` quality improvements before generating the `BP.5` synthetic fine-tuning dataset (e.g., phyllotactic jitter on whorls, needle fascicles instead of broad leaves on conifers, attached racemes, fuller oak foliage clusters).
2. **Remaining frontier `generation` visual gaps:**
   - Even at `4.244` composite, notes flag fine anatomical details that `BP.5` exemplars and reward shaping should encourage: longitudinal cactus ribs (`gen_saguaro_cactus` captured by Carbon's `StartGC` ridges, missed by Neon/Hydrogen), natural baobab bottle-trunk & crown branch placement (`gen_baobab_tree`, scored `3` plausibility across all three), vine attachment to trellis geometry (`gen_fruiting_vine_trellis` detached on Carbon/Hydrogen vs well-tracked on Neon), and realistic organ scale/density (tulip bloom curvature, azalea flower counts/size, boxwood-like square pruning restraint on `struct_vine_box_prune_qp`).
3. **Evaluator `v2` & VLM-judge calibration:**
   - Future benchmark revisions (`v2`) should count swept `StartGC` axial chains in `segment_count` / `branch_order_growth` (eliminating false negatives like `gen_cascade_bonsai` and `gen_orchid_raceme`) and revisit tight `edit_preservation` upper bounds where richer branching yields clearly superior specimens.
   - Any automated VLM visual judge introduced before **BP.5** must be calibrated against these 180 ground-truth human scores rather than treated as unvalidated ground truth.

### 5.5 Local Galleries & Committed Human Score Files

| Run | Tasks Graded | Committed Scores JSON | Local Gallery Path (Gitignored) |
|---|---:|---|---|
| `gemini-4-carbon` (`medium`) | 45/45 | [`gemini-4-carbon-medium.human_scores.json`](../benchmarks/v1/baselines/gemini-4-carbon-medium.human_scores.json) | `benchmarks/v1/runs/full_gemini-4-carbon_medium/gallery.html` |
| `gemini-4-neon` (`medium`) | 45/45 | [`gemini-4-neon-medium.human_scores.json`](../benchmarks/v1/baselines/gemini-4-neon-medium.human_scores.json) | `benchmarks/v1/runs/full_gemini-4-neon_medium/gallery.html` |
| `gemini-4-hydrogen` (`medium`) | 45/45 | [`gemini-4-hydrogen-medium.human_scores.json`](../benchmarks/v1/baselines/gemini-4-hydrogen-medium.human_scores.json) | `benchmarks/v1/runs/full_gemini-4-hydrogen_medium/gallery.html` |
| `gemini-3.5-flash-lite` | 45/45 | [`gemini-3.5-flash-lite.human_scores.json`](../benchmarks/v1/baselines/gemini-3.5-flash-lite.human_scores.json) | `benchmarks/v1/runs/full_gemini-3.5-flash-lite/gallery.html` |
| `smoke` (`gemini-4-hydrogen`) | Dev | — | `benchmarks/v1/runs/smoke_gemini-4-hydrogen/gallery.html` |
