# BP.4 Zero-Training Baseline Report (`benchmarks/v2/`)

Evaluates unfine-tuned frontier Gemini 4 models (`gemini-4-neon`, `gemini-4-hydrogen`, `gemini-4-carbon`) at each model's peak thinking ceiling on the frozen 45-task **`benchmarks/v2/`** evaluation suite ([`docs/bp4-benchmark-v2.md`](bp4-benchmark-v2.md)), alongside calibrated automated VLM visual scoring ([`benchmarks/v2/judge/calibration.v1.json`](../benchmarks/v2/judge/calibration.v1.json)) and the companion Stage `4C` hybrid VLM + CMA-ES silhouette-fitting benchmark ([`benchmarks/v2/cmaes/baselines/`](../benchmarks/v2/cmaes/baselines/README.md)). Together, these establish the frozen zero-training reference ceilings for **BP.5** fine-tuning comparisons.

---

## 1. Run Provenance, Configuration & Spend Audit

- **Frozen benchmark:** `benchmarks/v2/tasks.json` (`suite="full"`, `version=2`, `n=45`), SHA-256 `e9c045a0a952e73c5075de73e7badb9b33736dfaae2a62ea6961dbe28115dd60`
- **Frozen starter snapshots:** `benchmarks/v2/starters/{full,smoke}/` locked in [`benchmarks/v2/starters.lock.json`](../benchmarks/v2/starters.lock.json) (`corpus_split_version=2`, `snapshot_commit=1e6d2ff`; 11 `test` heroes + 5 full hero fixtures + 11 `val` heroes + 2 dev hero fixtures, zero `train` leakage)
- **Prompt Pack `v2`:** SHA-256 `d6f9078a6d831ac0d2797efea0f9ecb6792e292f64688fa15ab3bead59dd0fa4` (`3,892` tokens total: `1,523` `language_digest_v2.md` + `2,369` across 6 `examples/*.rp` files and 2 `train`-derived hero idioms)
- **Engine & render config:** seed `0`, `budget = 200,000` modules / `100,000` primitives, `768×768` 2×2 contact sheets, `384×384` assertion silhouettes (`margin=2.2`), `256×256` multi-seed silhouettes
- **Sampling & execution settings:** `temperature=0.2`, `max_tokens=65536`, `attach_starter_image=True`, `--timeout 900`, `--workers 2`, vision enabled
- **Pre-full smoke headroom check (`smoke.json`, 9 dev tasks):** Run first on `gemini:gemini-4-hydrogen` (`thinking_level="xhigh"`, `max_tokens=65536`), achieving `compile@1=1.000`, `compile@3=1.000`, `0-warn=1.000`, `assert-all=0.889` (`8/9`, sole miss `smoke_struct_dragon_stochastic` at `stats_rel=0.0119 < 0.025`), `0` `MAX_TOKENS` truncations, wall time `916.6s`, cost \$3.6114.
- **Pause/resume provenance:** All three full `v2` runs started on `joce/bp4-vlm-judge` and paused cleanly on Gemini AI Studio `HTTP 402` prepayment credit depletion (`hydrogen` at `43/45`, `neon` at `36/45`, `carbon` at `21/45`), then resumed cleanly with `--resume` after topping up credits (`git_sha = 68f8913c11dff9e025f9e0907d33e8ee074d236f`). `wall_time_total_s` records the resumed process wall time; `overall.wall_time_s` sums per-task durations across all 45 tasks.

| Baseline ID | Model Spec | Thinking | Max Tokens | Input Tokens | Cached Tokens | Output Tokens | Est. Cost (USD) | Task-Sum Wall Time | Avg Turns |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-neon-xhigh` | `gemini:gemini-4-neon` | `xhigh` | 65536 | 1,382,515 | 157,541 | 2,191,445 | \$36.5702 | 14,611.1s | 2.022 |
| `gemini-4-hydrogen-xhigh` | `gemini:gemini-4-hydrogen` | `xhigh` | 65536 | 1,359,397 | 7,551 | 2,747,928 | \$22.6378 | 10,899.6s | 2.089 |
| `gemini-4-carbon-high` | `gemini:gemini-4-carbon` | `high` | 65536 *(32768 cap)* | 1,487,512 | 154,436 | 2,976,269 | \$64.8886 | 27,400.3s | 2.689 |

### Complete BP.4 `v2` API Spend Audit

| Campaign Component | Scope | Actual Spend (USD) |
|---|---|---:|
| `smoke_gemini-4-hydrogen_xhigh` | 9 dev tasks (`xhigh`, `65536`) | \$3.6114 |
| `full_gemini-4-neon_xhigh` | 45 `v2` tasks (`xhigh`, `65536`) | \$36.5702 |
| `full_gemini-4-hydrogen_xhigh` | 45 `v2` tasks (`xhigh`, `65536`) | \$22.6378 |
| `full_gemini-4-carbon_high` | 45 `v2` tasks (`high`, `65536`, 32k API cap) | \$64.8886 |
| VLM judge calibration on `v1` | 4 candidate configs × 180 specimens (`calibration.v1.json`) | \$11.3285 |
| Calibrated VLM judge on `v2` | 3 baselines × 45 tasks (`123` rendered + `12` skipped) | \$1.6209 |
| Stage `4C` Regime C (`test`) | `neon` (\$0.8546) + `hydrogen` (\$0.3780) × 11 targets | \$1.2325 |
| Stage `4C` Regimes `val` A, `test` A, `test` B | 33 targets on local GPU (`CMAES_BUDGET`) | \$0.0000 |
| **Grand Total** | | **\$141.8900** |

---

## 2. Automated Evaluation Results (`n = 45`)

### 2.1 Overall (`n = 45`)

| Model | `compile@1` | `compile@3` | `zero_warning` | `budget_pass` | `render_pass` | `constraint_pass_all` | `constraint_pass_mean` | `unexercised_rules_free` | Turns @ Cap |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-neon` (`xhigh`) | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** (45/45) | **1.000** | 1.000 | `0` (max `64,255`) |
| `gemini-4-hydrogen` (`xhigh`) | 0.911 | **1.000** | **1.000** | **1.000** | **1.000** | **1.000** (45/45) | **1.000** | 1.000 | `4` @ 65,536 *(all recovered)* |
| `gemini-4-carbon` (`high`) | 0.311 | 0.733 | 0.733 | 0.733 | 0.733 | 0.711 (32/45) | 0.730 | 1.000* | `62` @ 32,768 *(12 failed)* |

*\*Among the `33` tasks where `carbon/high` escaped its `32,768` API output cap, `unexercised_rules_free = 1.000`, `zero_warning = 1.000`, and **`constraint_pass_all = 32/33 (97.0%)`**.*

### 2.2 Per-Category Breakdown (`n = 15` each)

| Category | Model | `compile@1` | `compile@3` | `zero_warning` | `assert-all` | `assert-mean` | Avg Turns | Cost (USD) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `param_edit` | `gemini-4-neon` (`xhigh`) | **1.000** | **1.000** | **1.000** | **1.000** (15/15) | **1.000** | 2.000 | \$8.8199 |
| `param_edit` | `gemini-4-hydrogen` (`xhigh`) | **1.000** | **1.000** | **1.000** | **1.000** (15/15) | **1.000** | 2.000 | \$5.2873 |
| `param_edit` | `gemini-4-carbon` (`high`) | 0.467 | 0.867 | 0.867 | 0.867 (13/15) | 0.867 | 2.533 | \$18.4762 |
| `struct_edit` | `gemini-4-neon` (`xhigh`) | **1.000** | **1.000** | **1.000** | **1.000** (15/15) | **1.000** | 2.000 | \$10.8878 |
| `struct_edit` | `gemini-4-hydrogen` (`xhigh`) | 0.933 | **1.000** | **1.000** | **1.000** (15/15) | **1.000** | 2.067 | \$7.3767 |
| `struct_edit` | `gemini-4-carbon` (`high`) | 0.400 | 0.867 | 0.867 | 0.800 (12/15) | 0.857 | 2.600 | \$18.3157 |
| `generation` | `gemini-4-neon` (`xhigh`) | **1.000** | **1.000** | **1.000** | **1.000** (15/15) | **1.000** | 2.067 | \$16.8625 |
| `generation` | `gemini-4-hydrogen` (`xhigh`) | 0.800 | **1.000** | **1.000** | **1.000** (15/15) | **1.000** | 2.200 | \$9.9738 |
| `generation` | `gemini-4-carbon` (`high`) | 0.067 | 0.467 | 0.467 | 0.467 (7/15) | 0.467 | 2.933 | \$28.0966 |

**Headline automated result:**
- **`gemini-4-neon` (`xhigh`)** achieves a clean **45/45 (100.0%) sweep** across every single automated gate (`compile@1=100%`, `compile@3=100%`, `0-warn=100%`, `assert-all=100%`, `avg_turns=2.022`, `0` output truncations) for \$36.57. Its only 3-turn task across the entire benchmark was `gen_clipped_dome_topiary`, where the Turn-1 draft compiled cleanly (`check_ok=True`) yet hit `RP0206` (`200,000` module budget exceeded at step 9), self-repaired cleanly on Turn 2, and visually refined on Turn 3 (`final_status="refined"`).
- **`gemini-4-hydrogen` (`xhigh`)** also sweeps **45/45 (100.0%)** `compile@3`, `0-warn`, and `assert-all` at **38% lower cost** (\$22.64). All four of its `compile@1` misses (`struct_vine_box_prune_qp`, `gen_flattop_acacia`, `gen_flowering_azalea_bush`, `gen_saguaro_cactus`) occurred when Turn 1 hit `65,536` output tokens; each self-repaired cleanly on Turns 2–3 (`gen_flattop_acacia` also resolved a Turn-2 `RP0206` module overflow on Turn 3).

---

## 3. Deep Dive: `gemini-4-carbon`'s Hard `32,768` Output-Token Server Cap

Running `gemini-4-carbon` at its maximum API `thinking_level="high"` exposed a major API-side operational constraint:

1. **Server-side 32k cap despite `max_tokens=65536`:** While `gemini-4-neon` emitted up to `64,255` output tokens in a single turn and `gemini-4-hydrogen` up to `65,536`, **`gemini-4-carbon` never exceeded `32,768` output tokens** on any turn across all 45 tasks.
2. **Severe thinking-chain starvation:** Across 45 tasks (`121` total turns), **62 turns (`51.2%`) hit `32,768` tokens** on `carbon/high`. On Turn 1 alone, `31/45` tasks hit `32,768` before emitting a closed `.rp` block (`compile@1 = 31.1%`).
3. **12 of 13 failures were pure truncation failures:** Eleven tasks (`param_apple_wider_vase`, `param_mangrove_deeper_roots`, `struct_papyrus_add_subrays`, `struct_fir_crown_prune_qp`, `gen_flattop_acacia`, `gen_sword_fern_gc`, `gen_cascade_bonsai`, `gen_saguaro_cactus`, `gen_clipped_dome_topiary`, `gen_fruiting_vine_trellis`, `gen_windswept_coastal_pine`) emitted `3 × 32,768 = 98,304` tokens of hidden reasoning with zero visible text (`empty model output`), and one (`gen_flowering_azalea_bush`) truncated mid-fence (`unclosed fenced code block`) — burning \$2.04–\$2.11 per failed task (\$24.89 wasted on empty/truncated failures alone).
4. **High intrinsic accuracy whenever output fit inside 32k:** Of the `33` tasks that produced valid `.rp` output, `carbon/high` passed **`32/33` (`97.0%`)** `assert-all` (`13/13` `param_edit`, `12/13` `struct_edit`, `7/7` `generation`). Its sole non-truncation miss across the entire suite was `struct_shrub_stochastic_as_berries` (`axial_segment_count ratio = 3.827` vs upper cap `3.50`, `6/7` assertions passed).

> **Operational takeaway:** Never pair `gemini-4-carbon` with `thinking_level="high"` on long multi-turn code-generation workloads unless the provider raises Carbon's output cap from `32,768` to `>= 65,536`. For `carbon`, `thinking_level="medium"` (which achieved `100%` `compile@3` and top human visual quality at \$16.15 in `v1`) remains the only reliable operating point.

---

## 4. Calibrated Automated VLM Visual Judge Results (`n = 135`)

All 135 `v2` outputs (`3` models × `45` tasks) were scored with the winning calibrated VLM judge from [`benchmarks/v2/judge/calibration.v1.json`](../benchmarks/v2/judge/calibration.v1.json): **`gemini:gemini-4-hydrogen`** (`thinking_level="medium"`, `temperature=0.0`, `max_tokens=4096`, `dev`-only visual anchor sheet [`anchors_v1_dev.png`](../benchmarks/v2/judge/anchors_v1_dev.png); held-out `v1` `n=156` calibration Spearman $\rho = 0.8381$, rendered-only $\rho = 0.8127$, MAE `0.2863`, strict 4-model ranking match). Total judging spend across all 3 baselines was **\$1.6209** (12 fail-closed `1/1/1` scores on `carbon/high` made 0 API calls).

### 4.1 Overall & Per-Category VLM Visual Scores (1–5 Scale)

| Model | Rendered | Plausibility | Fidelity | Fullness & Organs | Composite (All 45) | Composite (Rendered) | `param_edit` | `struct_edit` | `generation` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-neon` (`xhigh`) | 45/45 | **3.956** | 3.978 | **3.956** | **3.963** | **3.963** | 3.889 | **4.000** | **4.000** |
| `gemini-4-hydrogen` (`xhigh`) | 45/45 | 3.933 | **4.000** | 3.867 | 3.933 | 3.933 | **3.911** | 3.933 | 3.956 |
| `gemini-4-carbon` (`high`) | 33/45 | 3.156 | 3.200 | 3.156 | 3.170 | 3.960 | 3.556 | 3.556 | 2.400 |

### 4.2 Paired Rendered-Only Comparison (`n = 33` Tasks Where Carbon Escaped 32k Cap)

| Model | All 33 Rendered | `param_edit` (13) | `struct_edit` (13) | `generation` (7) |
|---|---:|---:|---:|---:|
| `gemini-4-carbon` (`high`) | **3.960** (`3.939 / 4.000 / 3.939`) | **3.949** | 3.949 | **4.000** |
| `gemini-4-neon` (`xhigh`) | **3.960** (`3.939 / 3.970 / 3.970`) | 3.897 | **4.000** | **4.000** |
| `gemini-4-hydrogen` (`xhigh`) | 3.939 (`3.939 / 4.000 / 3.879`) | **3.949** | 3.923 | 3.952 |

### 4.3 Visual Spot-Checks & Honest Upper-End Judge Saturation Analysis

Inspecting the raw VLM score histograms alongside contact sheets (`gen_orchid_raceme`, `gen_cascade_bonsai`, `gen_baobab_tree`, `param_azalea_compact_mound`) yields two crucial findings:

1. **Zero low-quality visual collapses across all 123 rendered outputs:** Every rendered specimen scored `3` or `4` on every axis (`0` ones, `0` twos). Visual spot-checks confirm dramatic craftsmanship gains over `v1`:
   - `gen_orchid_raceme` (`neon` & `carbon`): arching smooth-GC stem with 3D purple petals, orange labellum lips, apical buds, basal rosette leaves, and aerial roots.
   - `gen_cascade_bonsai` (`neon` & `hydrogen`): gnarled smooth-GC cascade trunk diving past `y = 0` with exposed root flare and tiered horizontal 3D foliage pads.
   - `gen_baobab_tree` (`neon` & `carbon`): thick bottle-shaped smooth-GC trunk with buttressed roots, stout radial limbs, and full palmate canopy.
2. **Upper-end saturation at `4` on hero-grade specimens:** Across all `123` rendered `v2` specimens, the calibrated VLM judge emitted **zero `5`s** (`neon`: `43/45` `4`s on plausibility, `44/45` `4`s on fidelity, `43/45` `4`s on fullness; `hydrogen`: `42/45`, `45/45`, `39/45`; `carbon`: `31/33`, `33/33`, `31/33`). On `param_azalea_compact_mound` — the single largest `neon` vs `hydrogen` VLM gap (`3/3/3` vs `4/4/4`) — direct inspection shows nearly indistinguishable lush compact flowering mounds, reflecting jitter near the `3`/`4` boundary rather than a genuine 1-point visual defect.
3. **Methodology conclusion:** Consistent with the caveat already surfaced in `calibration.v1.json` (`generation_vlm_has_tie=True`), the calibrated VLM judge is **highly effective for screening large quality gaps (`1.0–3.8`) during BP.5 training**, while **blind human grading remains the final arbiter** for tight frontier comparisons above `~3.9`. Blind human grading galleries (zero VLM scores shown) have been generated locally at `benchmarks/v2/runs/full_*/gallery.html` alongside `gallery_with_vlm.html` for inspection.

---

## 5. `v1` → `v2` Comparison

| Metric | `neon` (`v1` `med` → `v2` `xhigh`) | `hydrogen` (`v1` `med` → `v2` `xhigh`) | `carbon` (`v1` `med` → `v2` `high`) |
|---|---:|---:|---:|
| `compile@1` | `1.000 → 1.000` | `0.978 → 0.911` *(4× 65k cap)* | `0.933 → 0.311` *(32k API cap)* |
| `compile@3` / `0-warn` | `1.000 → 1.000` | `1.000 → 1.000` | `1.000 → 0.733` |
| `assert-all` | `0.956 (43/45) → 1.000 (45/45)` | `0.933 (42/45) → 1.000 (45/45)` | `0.867 (39/45) → 0.711 (32/45)` *(97.0% rendered)* |
| VLM Plausibility *(all / rendered)* | `3.538* → 3.956` (`+0.42`) | `3.436* → 3.933` (`+0.50`) | `3.590* → 3.156 / 3.939` |
| VLM Fullness & Organs *(all / rendered)* | `3.590* → 3.956` (`+0.37`) | `3.513* → 3.867` (`+0.35`) | `3.692* → 3.156 / 3.939` |
| VLM Composite *(all / rendered)* | `3.692* → 3.963` (`+0.27`) | `3.641* → 3.933` (`+0.29`) | `3.752* → 3.170 / 3.960` |
| API Cost (45 tasks) | `\$8.63 → \$36.57` (`4.2×`) | `\$3.34 → \$22.64` (`6.8×`) | `\$16.15 → \$64.89` (`4.0×`) |

*\*`v1` VLM figures from the held-out `n=39` per-model calibration slice in `benchmarks/v2/judge/calibration.v1.json` (on `v1`, blind human plausibility averaged `3.20–3.42` due to the 5 weak custom fixtures).*

**What moved the needle from `v1` to `v2`:**
1. **Eliminating `StartGC` false negatives:** `gen_cascade_bonsai` and `gen_orchid_raceme` now pass cleanly whenever models build smooth `StartGC ... EndGC` stems/trunks (`axial_segment_count` / `max_root_order`).
2. **Shattering the `~3.2` plausibility ceiling:** Replacing the 5 weak `v1` custom fixtures with snapshotted hero starters + Prompt Pack `v2`'s two `train`-derived hero idioms (`hero_conifer_whorl.rp`, `hero_gc_trunk_organ.rp`) and surgical-edit restraint lifted VLM plausibility and 3D fullness by **`+0.35` to `+0.50` points** on `neon` and `hydrogen` (and eliminated every single `edit_preservation` over-editing failure on `neon` and `hydrogen`, including `param_oak_wider_crown`, which all three Gemini 4 models had failed in `v1`).
3. **Thinking-level cost/quality frontier:** Peak `xhigh` thinking pushed `neon` and `hydrogen` from `93–96%` to **`100.0%` (`45/45`) `assert-all`**, at `4.2×–6.8×` higher API cost. On `carbon`, pushing from `medium` to `high` backfired purely because of Carbon's hard `32,768` server output cap.

---

## 6. Paired 45-Task Matrix

Cell format: `` `STATUS(passed/total, final_status)` (Plaus/Fid/3D) `` where `(Plaus/Fid/3D)` are automated VLM judge scores (`1/1/1` = deterministic fail-closed skip on unrendered tasks).

| # | Task ID | Category | `gemini-4-carbon` (`high`) | `gemini-4-neon` (`xhigh`) | `gemini-4-hydrogen` (`xhigh`) |
|---:|---|---|---|---|---|
| 1 | `param_fir_wider_crown` | `param_edit` | `PASS(3/3, repaired)` (4/4/4) | `PASS(3/3, refined)` (4/4/4) | `PASS(3/3, refined)` (4/4/4) |
| 2 | `param_fir_narrower_spire` | `param_edit` | `PASS(3/3, accepted)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) |
| 3 | `param_apple_wider_vase` | `param_edit` | `ERR(0/3, failed)` (1/1/1) | `PASS(3/3, refined)` (4/4/4) | `PASS(3/3, accepted)` (3/4/3) |
| 4 | `param_apple_thick_trunk` | `param_edit` | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (3/4/3) |
| 5 | `param_wisteria_longer_racemes` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 6 | `param_azalea_compact_mound` | `param_edit` | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, accepted)` (3/3/3) | `PASS(5/5, accepted)` (4/4/4) |
| 7 | `param_banana_tall_broad` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 8 | `param_hartstongue_dense_rosette` | `param_edit` | `PASS(3/3, accepted)` (4/4/4) | `PASS(3/3, accepted)` (3/4/4) | `PASS(3/3, accepted)` (4/4/4) |
| 9 | `param_papyrus_tall_fireworks` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 10 | `param_umbel_wide_denser` | `param_edit` | `PASS(4/4, refined)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 11 | `param_gourd_sprawl_big_fruit` | `param_edit` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 12 | `param_mangrove_deeper_roots` | `param_edit` | `ERR(0/3, failed)` (1/1/1) | `PASS(3/3, accepted)` (4/4/3) | `PASS(3/3, accepted)` (4/4/4) |
| 13 | `param_olive_thick_broad` | `param_edit` | `PASS(4/4, repaired)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 14 | `param_oak_wider_crown` | `param_edit` | `PASS(3/3, refined)` (4/4/4) | `PASS(3/3, refined)` (4/4/4) | `PASS(3/3, refined)` (4/4/4) |
| 15 | `param_pine_steeper_droop` | `param_edit` | `PASS(2/2, accepted)` (3/4/3) | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) |
| 16 | `struct_fir_stochastic` | `struct_edit` | `PASS(3/3, refined)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) |
| 17 | `struct_apple_stochastic` | `struct_edit` | `PASS(3/3, accepted)` (4/4/4) | `PASS(3/3, refined)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) |
| 18 | `struct_umbel_poly_to_cup_gc` | `struct_edit` | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, accepted)` (4/4/3) |
| 19 | `struct_papyrus_add_subrays` | `struct_edit` | `ERR(0/2, failed)` (1/1/1) | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) |
| 20 | `struct_fir_crown_prune_qp` | `struct_edit` | `ERR(0/3, failed)` (1/1/1) | `PASS(3/3, refined)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) |
| 21 | `struct_apple_add_fn_taper` | `struct_edit` | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) |
| 22 | `struct_banana_add_stochastic` | `struct_edit` | `PASS(3/3, accepted)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) | `PASS(3/3, accepted)` (4/4/4) |
| 23 | `struct_hartstongue_add_as_seasonal` | `struct_edit` | `PASS(2/2, refined)` (4/4/4) | `PASS(2/2, refined)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) |
| 24 | `struct_mangrove_add_stochastic_roots` | `struct_edit` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 25 | `struct_oak_add_secondary_twigs` | `struct_edit` | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, accepted)` (4/4/4) | `PASS(2/2, refined)` (4/4/3) |
| 26 | `struct_oak_poly_to_contourcup` | `struct_edit` | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, refined)` (4/4/4) |
| 27 | `struct_willow_ground_prune_qp` | `struct_edit` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 28 | `struct_shrub_stochastic_as_berries` | `struct_edit` | `FAIL(6/7, repaired)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) |
| 29 | `struct_pine_add_fn_cones` | `struct_edit` | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, accepted)` (4/4/4) | `PASS(5/5, accepted)` (4/4/4) |
| 30 | `struct_vine_box_prune_qp` | `struct_edit` | `PASS(4/4, accepted)` (3/4/3) | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, accepted)` (4/4/3) |
| 31 | `gen_flattop_acacia` | `generation` | `ERR(0/6, failed)` (1/1/1) | `PASS(6/6, refined)` (4/4/4) | `PASS(6/6, repaired)` (4/4/3) |
| 32 | `gen_sword_fern_gc` | `generation` | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, refined)` (4/4/4) | `PASS(5/5, refined)` (4/4/4) |
| 33 | `gen_cascade_bonsai` | `generation` | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, refined)` (4/4/4) | `PASS(5/5, refined)` (4/4/4) |
| 34 | `gen_fan_palm_crown` | `generation` | `PASS(4/4, accepted)` (4/4/4) | `PASS(4/4, refined)` (4/4/4) | `PASS(4/4, refined)` (4/4/4) |
| 35 | `gen_flowering_azalea_bush` | `generation` | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, refined)` (4/4/4) | `PASS(5/5, refined)` (4/4/4) |
| 36 | `gen_bamboo_grove` | `generation` | `PASS(7/7, repaired)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) | `PASS(7/7, accepted)` (4/4/4) |
| 37 | `gen_saguaro_cactus` | `generation` | `ERR(0/7, failed)` (1/1/1) | `PASS(7/7, refined)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) |
| 38 | `gen_tulip_bouquet` | `generation` | `PASS(7/7, repaired)` (4/4/4) | `PASS(7/7, accepted)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) |
| 39 | `gen_taproot_system` | `generation` | `PASS(4/4, repaired)` (4/4/4) | `PASS(4/4, refined)` (4/4/4) | `PASS(4/4, accepted)` (4/4/4) |
| 40 | `gen_clipped_dome_topiary` | `generation` | `ERR(0/6, failed)` (1/1/1) | `PASS(6/6, refined)` (4/4/4) | `PASS(6/6, refined)` (4/4/4) |
| 41 | `gen_orchid_raceme` | `generation` | `PASS(6/6, refined)` (4/4/4) | `PASS(6/6, refined)` (4/4/4) | `PASS(6/6, refined)` (4/4/4) |
| 42 | `gen_baobab_tree` | `generation` | `PASS(8/8, refined)` (4/4/4) | `PASS(8/8, refined)` (4/4/4) | `PASS(8/8, refined)` (3/4/4) |
| 43 | `gen_fruiting_vine_trellis` | `generation` | `ERR(0/7, failed)` (1/1/1) | `PASS(7/7, refined)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) |
| 44 | `gen_windswept_coastal_pine` | `generation` | `ERR(0/5, failed)` (1/1/1) | `PASS(5/5, refined)` (4/4/4) | `PASS(5/5, refined)` (4/4/4) |
| 45 | `gen_stochastic_winter_birch` | `generation` | `PASS(7/7, repaired)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) | `PASS(7/7, refined)` (4/4/4) |

---

## 7. Companion Stage `4C` Image-Fitting Evaluation (`benchmarks/v2/cmaes/`)

Full per-target JSONs live in [`benchmarks/v2/cmaes/baselines/`](../benchmarks/v2/cmaes/baselines/README.md), evaluated against frozen manifests [`targets.val.v2.json`](../benchmarks/v2/cmaes/targets.val.v2.json) (`n=11`, `seed=1337`) and [`targets.test.v2.json`](../benchmarks/v2/cmaes/targets.test.v2.json) (`n=11`, `seed=2026`) with `generations=50`, `sigma0=0.22`, `cma_seed=42`, and loss weights `(0.50, 0.35, 0.15)`:

| Baseline (`n = 11`) | Split | Regime | VLM Top-1 | VLM Top-3 | Final Exact Family | Init → Best Loss | Init → Fitted IoU | DT | Unseen 3D IoU | Cont. Unit MAE | Discrete Exact | Azimuth Err | VLM Cost |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `val_regime_a` | `val` | A (Oracle `0°`) | — | — | 11/11 | `0.2241 → 0.0668` | `0.573 → 0.824` | `0.0005` | **0.784** | `0.108` | 53.3% | — | \$0.00 |
| `test_regime_a` | `test` | A (Oracle `0°`) | — | — | 11/11 | `0.2214 → 0.0584` | `0.576 → 0.846` | `0.0003` | **0.807** | `0.107` | 79.2% | — | \$0.00 |
| `test_regime_b` | `test` | B (Oracle unknown az) | — | — | 11/11 | `0.2704 → 0.1104` | `0.492 → 0.743` | `0.0008` | **0.686** | `0.198` | 33.3% | `22.7°` | \$0.00 |
| `test_regime_c_neon` | `test` | C (`neon`, `med`, top-3) | 9/11 (81.8%) | **11/11 (100%)** | **11/11 (100%)** | `0.2302 → 0.0926` | `0.539 → 0.773` | `0.0007` | **0.735** | `0.142` | 29.2% | **`8.1°`** | \$0.85 |
| `test_regime_c_hydrogen` | `test` | C (`hydrogen`, `med`, top-3) | 9/11 (81.8%) | **11/11 (100%)** | **11/11 (100%)** | `0.2351 → 0.1250` | `0.530 → 0.707` | `0.0011` | **0.659** | `0.213` | 8.3% | `19.8°` | \$0.38 |

**Key `4C` takeaways:**
- **100% (11/11) family recovery out of 67 families:** Both `neon` and `hydrogen` placed the true family inside top-3 on all 11 held-out silhouettes (missing top-1 on the exact same two silhouette-ambiguous families, `desert_gnarled_olive` and `fern_hartstongue_rosette`), and CMA-ES optimization cleanly reranked the true family to `#1` on **11/11** targets.
- **VLM warm-start beats Oracle unknown-azimuth search:** `neon` Regime C beat Oracle Regime B across every geometric metric (`IoU 0.773` vs `0.743`, unseen 3D IoU `0.735` vs `0.686`, continuous param MAE `0.142` vs `0.198`, azimuth error `8.1°` vs `22.7°`) at \$0.078/target.
- **Remaining `4C` challenge:** High-frequency fine-filament species (`grass_papyrus_umbel`, `grass_tussock_sedge`, `fern_maidenhair`) remain the hardest silhouette-IoU targets (`0.37–0.55` fitted IoU) even with small Chamfer DT (`0.001–0.002`).

---

## 8. Concrete Targets & Evaluation Protocol for BP.5 Fine-Tuning

With **BP.4** closed out, **BP.5** inherits a frozen, drift-proof evaluation bar:

1. **Frontier ceiling to approach locally:** `gemini-4-neon` (`xhigh`) sets the zero-training ceiling at **`100.0%` `compile@1` / `compile@3` / `0-warn` / `assert-all`** and **`3.963`** calibrated VLM composite — at **\$36.57** and **4.1 hours** of cumulative model latency per 45 tasks. A fine-tuned local open-weights VLM (`8B–32B`) that achieves `>= 98%` `compile@3`, `>= 95%` `0-warn`, `>= 90%` `assert-all`, and `>= 3.8` calibrated VLM visual composite at **\$0 API cost** and **< 5 minutes** wall time per 45 tasks will represent a decisive win in cost, speed, and privacy.
2. **Keep training data strictly isolated:** All BP.5 SFT/GRPO data generation must source exclusively from the `45` `train` families locked in `corpus/splits.v2.lock.json` (plus synthetic variations of them), leaving `benchmarks/v2/starters/` (`val` + `test` + hero fixtures) and `benchmarks/v2/cmaes/targets.test.v2.json` completely untouched.
3. **Two-tier visual evaluation during BP.5:** Use `rp-ai bench-judge` (`gemini:gemini-4-hydrogen`, `medium`, ~\$0.58 per 45-task run) for fast automated visual screening across every training checkpoint, and reserve blind human grading via `gallery.html` for final head-to-head comparison between top BP.5 checkpoints and `gemini-4-neon-xhigh` / `gemini-4-hydrogen-xhigh`.
4. **Budget-aware generation rewards:** Even frontier `xhigh` models occasionally triggered `RP0206` (`200,000` module overflow on `gen_clipped_dome_topiary` / `gen_flattop_acacia`) or long thinking chains (`45k–65k` output tokens). BP.5 RLVR/GRPO should reward concise, clean `.rp` output (`< 4,000` tokens) with `check_ok && zero_warnings && budget_pass && assertions_pass`.
