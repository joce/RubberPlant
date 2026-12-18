# Benchmark v2, Calibrated VLM Judge & 4C Eval Closeout (`BP.4` → `BP.5`)

Status: **implemented** (`#61`–`#65`, final results in [`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md); closes out **BP.4** from [`bp4-zero-training-ai.md`](bp4-zero-training-ai.md) and [`bp4-baseline-report.md`](bp4-baseline-report.md) after the 67-archetype hero upgrade in `#57`/`#58`, establishing a truly frozen evaluation baseline for **BP.5**).

This specification defines:
1. **Truly frozen `benchmarks/v2/`** with snapshotted hero starters (`benchmarks/v2/starters/{full,smoke}/`), a SHA-256 lockfile (`starters.lock.json`), and 5+2 new hero-grade custom fixtures replacing the weak `v1` fixtures,
2. **Evaluator `v2` fixes & bound recalibration** (pure Python, zero F# `Stats.fs` / golden churn) resolving the `StartGC` false negatives (`gen_orchid_raceme`, `gen_cascade_bonsai`) and empty-order-0 multi-stem/skinned-trunk heroes,
3. **Prompt Pack `v2` (`< 4,000` tokens)** adding surgical edit-restraint & `stats`-check reminders and swapping 2 sparse ABOP exemplars for 2 concise `train`-derived hero idioms,
4. **Calibrated automated VLM visual judge (`rp-ai bench-judge`)** tuned and validated out-of-sample against the 180 blind human grades in `benchmarks/v1/baselines/*.human_scores.json`,
5. **Companion `4C` image-fitting benchmark (`benchmarks/v2/cmaes/`)** with frozen synthetic targets over the 11 held-out `test` heroes (Regimes A, B, and C),
6. **3-model Gemini 4 peak-thinking zero-training baseline slate** (`gemini-4-carbon` at `thinking_level="high"`, `gemini-4-neon` at `"xhigh"`, `gemini-4-hydrogen` at `"xhigh"`, dropping `gemini-3.5-flash-lite`).

Historical `benchmarks/v1/` files and baselines remain **untouched** as an archival record.

---

## 1. Frozen Suite Layout, Starter Snapshots & Zero-Drift Validation

### 1.1 Directory Layout

```text
benchmarks/
├── v1/                                   # Frozen historical record (untouched)
└── v2/                                   # Truly frozen BP.4/BP.5 evaluation suite
    ├── tasks.json                        # 45 frozen tasks (version=2, suite="full", 15/15/15)
    ├── smoke.json                        # 9 frozen dev tasks (version=2, suite="smoke", 3/3/3)
    ├── rubric.md                         # 3-axis 1-5 visual rubric (shared by human gallery & judge)
    ├── starters.lock.json                # SHA-256 lock + provenance for every snapshotted starter
    ├── starters/
    │   ├── full/                         # 11 test-hero snapshots + 5 hero benchmark fixtures (16 .rp)
    │   └── smoke/                        # val-hero snapshots + 2 hero dev fixtures (.rp)
    ├── judge/
    │   └── calibration.v1.json           # Out-of-sample VLM judge calibration on 180 v1 human grades
    ├── baselines/                        # Committed compact summaries, vlm_judge_scores, human_scores
    └── cmaes/
        ├── targets.val.v2.json           # Frozen 11 val synthetic targets (loss calibration)
        ├── targets.test.v2.json          # Frozen 11 held-out test synthetic targets (Regimes A/B/C)
        └── baselines/                    # Committed compact 4C Regime A/B/C summary JSONs
```

- Ephemeral run outputs under `benchmarks/v2/runs/` are gitignored (matching `benchmarks/v1/runs/`).
- **Zero silent drift:** Every edit task in `benchmarks/v2/tasks.json` sets `starter_path` and `base_dir` strictly inside `benchmarks/v2/starters/full/`, and every edit task in `benchmarks/v2/smoke.json` points strictly inside `benchmarks/v2/starters/smoke/`. Future refinements to `corpus/archetypes/` can never silently change `v2` task inputs or invalidate historical `v2` baselines.

### 1.2 `starters.lock.json` & `bench-validate` Contract

`benchmarks/v2/starters.lock.json` records exact provenance and content hashes:

```json
{
  "schema_version": 1,
  "corpus_split_version": 2,
  "snapshot_commit": "1e6d2ff",
  "starters": {
    "benchmarks/v2/starters/full/conifer_pyramidal_fir.rp": {
      "sha256": "<64-hex>",
      "origin": "corpus_test",
      "source_family_id": "conifer_pyramidal_fir"
    },
    "benchmarks/v2/starters/full/hero_oak_starter.rp": {
      "sha256": "<64-hex>",
      "origin": "hero_fixture",
      "source_family_id": null
    }
  }
}
```

`rp-ai bench-validate` (extended with `--bench-version v1|v2` / `--suite-dir`, defaulting to `benchmarks/v2` once landed, and added as a gate in `.github/workflows/ci.yml`'s `python` job) enforces:
1. **Exact lock integrity:** Every file under `benchmarks/v2/starters/{full,smoke}/` is listed 1:1 in `starters.lock.json`, matches its locked LF-normalized SHA-256, is UTF-8 LF without BOM, and contains `0` `include`s and `0` `surface_count`.
2. **Strict BP.5 zero-leakage:** Checked against live `corpus/manifest.json` + `corpus/splits.v2.lock.json` (`45 train / 11 val / 11 test`), `examples/*.rp`, and Prompt Pack `v2` idioms:
   - No `full` starter matches any `train` family, `val` family, `examples/*.rp`, or prompt-pack idiom by content hash.
   - No `smoke` starter matches any `train` family, `test` family, `examples/*.rp`, or prompt-pack idiom by content hash.
   - Zero path or content-hash overlap between `smoke` and `full`.
   - Every `hero_fixture` / `dev_hero_fixture` passes `< 0.72` trigram-Jaccard and `SequenceMatcher` structural similarity against all `train` families, `examples/*.rp`, prompt-pack idioms, and opposite-split (`val` or `test`) families.
3. **Starter health & non-triviality:** Every edit starter compiles with `0` errors and `0` warnings, renders non-blank contact sheets, stays well below `DEFAULT_BUDGET` (`200k`/`100k`), and **fails** its own task's assertions when submitted unchanged.

### 1.3 Replacing the 5+2 Weak `v1` Fixtures With Hero-Grade Fixtures

In `v1`, all 5 custom `full` fixtures (`40–54` lines, `gc=0`) and 2 `smoke` dev fixtures caused the `~3.2` plausibility ceiling noted in [`bp4-baseline-report.md` §5.4](bp4-baseline-report.md#54-qualitative-findings--implications-for-corpus-bp5-and-v2) (star symmetry in `TOP` view, flat broad-leaf pine needles, sparse oak foliage). In `v2`, they are replaced by 5 hero-grade `full` fixtures and 2 hero-grade `smoke` dev fixtures (`~70–110` lines, natural taper, golden-angle/wobble asymmetry, rich 3D organs, visually signed off via `2×2` contact sheets before locking):

| `v2` Fixture (`starters/{full,smoke}/`) | Replaces (`v1`) | Tasks Served | Deliberate Structural Hook (Ensures Unchanged Starter Fails) |
|---|---|---|---|
| `full/hero_oak_starter.rp` | `bench_oak_starter.rp` | `param_oak_wider_crown`, `struct_oak_add_secondary_twigs`, `struct_oak_poly_to_contourcup` | Flared `StartGC` bole + organic primary boughs (stops before fine secondary twigs so order `>= 3` growth is clean) + rich lobed `{ . }` polygon leaves (no `ContourCup`). |
| `full/hero_pine_starter.rp` | `bench_pine_starter.rp` | `param_pine_steeper_droop`, `struct_pine_add_fn_cones` | Asymmetric staggered bough whorls + fine 3D needle-fascicle tufts (no broad polygon leaves), deliberately no `fn` helpers and no `ContourCircle` cones. |
| `full/hero_shrub_starter.rp` | `bench_shrub_starter.rp` | `struct_shrub_stochastic_as_berries` | Deterministic multi-stem woody woodland shrub with inline `{ . }` polygon leaves; deliberately no `weight`, no `as`, and no `ContourCircle` berries. |
| `full/hero_willow_starter.rp` | `bench_weeping_willow_starter.rp` | `struct_willow_ground_prune_qp` | Organic asymmetric weeping willow with slender lance-leaf curtains deliberately lacking `?P` so outer tassels plunge below `y = 0` (`bbox.min[1] ~ -1.8`). |
| `full/hero_vine_arbor_starter.rp` | `bench_vine_arbor_starter.rp` | `struct_vine_box_prune_qp` | Vigorous climbing woody vine over a minimal vertical frame/arbor with curling tendrils and 3D leaves, deliberately sprawling past `|x|, |z| > 3.5` without `?P`. |
| `smoke/dev_hero_beech_starter.rp` | `dev_simple_oak.rp` | `smoke_struct_beech_add_twigs` | Hero spreading beech stopping at primary boughs + serrated leaf fans (clean target for `branch_order_growth`). |
| `smoke/dev_hero_weeping_birch_starter.rp` | `dev_weeping_canopy.rp` | `smoke_struct_weeping_ground_prune` | Hero weeping silver birch with drooping unpruned catkins/twigs plunging below `y = 0` (no `?P`). |

---

## 2. Evaluator `v2` Upgrades & Task Recalibration

### 2.1 Fixing `StartGC` & Multi-Stem False Negatives (Pure Python, Zero F# Churn)

Auditing [`Stats.fs`](../src/RubberPlant.Core/Stats.fs#L318-L363) alongside all 22 upgraded `val`/`test` hero archetypes revealed two key facts:
- `Stats.fs` **already** aggregates both bare `Segment` primitives and `GeneralizedCylinder` spans (`iterGcSpans`) into `branch_order[o].segment_count`, `branch_order[o].total_length`, and `total_segment_length`. Only top-level `geometry.segment_count` counts bare `Segment`s exclusively.
- Six upgraded `val`/`test` hero archetypes (`weeping_pergola_wisteria`, `shrub_flowering_azalea`, `palm_banana_clump`, `desert_gnarled_olive`, `broadleaf_multistem_alder`, `flower_lupine_spike`) have `branch_order[0].segment_count == 0` because multi-stem clumps, pergolas, and lockstep `[ StartGC ... EndGC ]` trunk skins start inside `[ ... ]` (order `1` or `2`); two (`palm_dragon_tree`, `desert_baobab_tree`) have `geometry.segment_count == 0` (100% `StartGC`).

Therefore, **no changes to F# `Stats.fs` or backend goldens are needed**. All evaluator upgrades live cleanly in `ml/src/rubberplant_ai/bench/`:

1. **Virtual metric `geometry.axial_segment_count` (`assertions.py`):**
   - Resolves to `sum(int(bo["segment_count"]) for bo in geometry["branch_order"])`, counting bare `F` segments and `StartGC` spans uniformly.
   - Used in `v2` generation tasks (`gen_orchid_raceme`, `gen_tulip_bouquet`, `gen_taproot_system`, `gen_bamboo_grove`, `gen_clipped_dome_topiary`, `gen_stochastic_winter_birch`, `smoke_gen_tussock_grass`, `smoke_gen_bell_flower_gc`) so models using `StartGC` stems/trunks pass cleanly alongside bare-`F` stems.
   - *Anti-cheat guard:* Because GC leaves/petals/berries also contribute spans to `branch_order`, woody/branched generation tasks always pair `axial_segment_count` with `branch_order_growth` (multi-order length + 3D lateral spread) and/or `geometry.total_segment_length`, preventing a disconnected cloud of GC organs from spoofing an axial stem.

2. **`BranchOrderGrowthAssertion` (`branch_order_growth`) additions (`schema.py`, `assertions.py`):**
   - **`max_root_order: int | None = None` (generation mode):** When set (e.g., `max_root_order: 1` with `require_order0_populated: false` on `v2` generation tasks), requires `populated` to contain at least one order `<= max_root_order` with `segment_count >= 1` and `total_length > 1e-6`. This accepts lockstep `[ StartGC ... EndGC ]` trunk skins and multi-stem shrubs at order `1` (resolving Carbon's `gen_cascade_bonsai` false negative) while still rejecting `[ [ [ ... ] ] ]` nested-wrapper cheats! When `max_root_order` is `None`, existing `require_order0_populated` behavior is preserved verbatim for `v1` compatibility.
   - **`count_gc_spans: bool = False` (edit mode):** When `True` (used in `v2` edit tasks), computes `added_segments` from `axial_segment_count` (`c_axial - s_axial`) instead of bare `segment_count` alone, matching `hi_segs` and `hi_len` which already count GC spans via `branch_order`.

3. **`EditPreservationAssertion` (`edit_preservation`) additions (`schema.py`, `assertions.py`):**
   - **`axial_segment_count_ratio: tuple[float, float] | None = None`:** Ratio bounds on `geometry.axial_segment_count` vs starter (allowing surgical edits that refine segments into `StartGC` or vice versa without false negatives).
   - **`trunk_base_length_ratio: tuple[float, float] | None = None`:** Finds the starter's lowest populated branch order `r = min(o for o in s_bo if seg >= 1 and len > 1e-6)` and enforces `c_bo[r].total_length / s_bo[r].total_length` within bounds (so `r = 0` for monopodial trees, `r = 1` for `shrub_flowering_azalea` / `palm_banana_clump` / `desert_gnarled_olive`, and `r = 2` for `weeping_pergola_wisteria`), preserving the primary scaffold without breaking on multi-stem or `[ StartGC ... EndGC ]` starters.

4. **Schema versioning (`schema.py`, `runner.py`, `cli.py`):**
   - `BenchmarkSuite.version: Literal[1, 2] = 1`.
   - `rp-ai bench` supports `--bench-version v1|v2` (defaulting to `v2` once `benchmarks/v2/` lands; explicit `--suite <path>` always works).

### 2.2 Recalibrating Task Bounds & Instructions for Hero Starters

All 45 `full` tasks (15 `param_edit`, 15 `struct_edit`, 15 `generation`) and 9 `smoke` tasks (3/3/3) keep `v1`'s balanced botanical & language-feature coverage, with targeted adjustments for the upgraded ~100-line hero starters:

- **Widened `edit_preservation` upper primitive caps where `v1` caused false negatives:**
  - In `v1`, 5/6 Carbon failures were over-editing upper caps (`1.60x–2.50x`) on specimens that humans rated `4–5` fidelity (`param_gourd_sprawl_big_fruit`, `param_fir_wider_crown`, `param_oak_wider_crown`, `struct_shrub_stochastic_as_berries`, `struct_vine_box_prune_qp`).
  - In `v2`, lower preservation bounds remain strict (`0.60x–0.75x` on structural counts/lengths; `height_ratio`, `crown_width_ratio`, `min_y_delta`, `anchor_xz_origin` stay tight), while upper primitive/axial-segment caps on widening/sprawl/addition edits are recalibrated to `2.5x–4.0x` (and `polygon_count_ratio` up to `4.0x` on widening edits where denser canopies naturally add leaves), blocking wholesale species replacement or budget blowup without punishing legitimate botanical refinement.
- **Starter-specific updates verified against live hero `stats`:**
  - `conifer_pyramidal_fir` (`seg=18,270, poly=0, gc=15`): needle clusters are now `F` segments rather than polygons; widening/narrowing/stochastic/`?P` preservation assertions track `axial_segment_count_ratio` and `gc_count_ratio` cleanly within the `100k` primitive budget.
  - `grass_papyrus_umbel` (`seg=20,592, bo` orders `0..3`): `struct_papyrus_add_subrays` explicitly instructs branching secondary sub-rays off `RaySeg` that themselves carry branching spikelet tips (populating `branch_order >= 4`) while staying within `100k` primitives (verified with a reference hand-crafted solution during PR 2!).
  - `flower_compound_umbel` (`poly=3,600, gc=144`): `struct_umbel_poly_to_cup_gc` requires `polygon_count == 0`, active `StartGC` + `ContourCup`, and `gc_count >= 800` (well above the starter's `144` stem/involucre GCs).
  - `root_aerial_prop` (`bbox.min[1] = -1.74` vs `-1.65` in `v1`): `param_mangrove_deeper_roots` updates absolute depth target from `<= -2.15` to `<= -2.25` (matching `delta <= -0.50`).
  - `gen_sword_fern_gc`: keep `bbox.min[1]` grounded in `[-0.35, 0.25]` (slight margin over `-0.25` to eliminate `-0.27` minor frond-tip false negatives while still catching deep droop failures like `-5.76`).
- **Verification rule for PR 2:** Every modified assertion primitive gets both **valid-alternative** tests and **adversarial cheat** tests in `ml/tests/test_bench_evaluator.py`, and high-density edit tasks (`param_fir_wider_crown`, `struct_papyrus_add_subrays`, `struct_umbel_poly_to_cup_gc`, `struct_oak_add_secondary_twigs`) are sanity-checked with concrete reference edits to verify budget headroom and realistic bounds.

---

## 3. Prompt Pack `v2` (`< 4,000` Tokens, Zero `val`/`test` Leakage)

To keep context comfortable for future 8K–16K local 4B–8B models in BP.5 while addressing the `v1` failure modes in [`bp4-baseline-report.md` §4](bp4-baseline-report.md#4-detailed-failure-mode-breakdown-targeting-bp5):

1. **Versioned loader (`ml/src/rubberplant_ai/agent/prompts/`):**
   - `load_prompt_pack(repo_root, version="v2")` loads Prompt Pack `v2` (default for `benchmarks/v2/`); `version="v1"` remains available for historical `v1` reproduction. `run_manifest.json` records `prompt_pack.version` alongside `prompt_pack.sha256`.
2. **Targeted `language_digest.md` (`v2`) additions (~100 tokens):**
   - **Surgical edit restraint:** When editing, modify existing `let` parameters and rules in place; preserve the starter's species identity, grounding, and primitive scale unless asked to add or replace organs.
   - **Telemetry check before `<ACCEPT/>`:** On critique turns, cross-check the printed morphology stats (`height`, `crown_width`, `aspect_ratio`, `bbox.min[1]`, `width_max`, primitive counts, ratios vs starter) against every numeric requirement in the instruction before emitting `<ACCEPT/>`.
   - **`StartGC` scoping & natural 3D layout:** Always close `StartGC` with `EndGC` at the same bracket depth (`RP0305`); when branching off a swept trunk, place `[ StartGC ... EndGC ]` beside a lockstep `f(...)` skeleton; break `TOP`-view wheel symmetry with golden-angle (`137.508`) + sinusoidal wobble jitter.
3. **Exemplar swap (8 exemplars total, strictly `<= 4,000` tokens):**
   - Drop the 2 smallest redundant ABOP files (`fig2-6a.rp`, `stochastic.rp`).
   - Keep the 6 high-signal `examples/*.rp` files (`fig2-8a.rp`, `fig3-5-capsella.rp`, `fig4-4-sunflower.rp`, `organ-berry-cluster.rp`, `query-crown-tree.rp`, `query-weeping-tree.rp`).
   - Add **2 concise self-contained `train`-derived hero idioms** (~22–28 lines, ~200–240 tokens each, stored in `ml/src/rubberplant_ai/agent/prompts/idioms/` and tested via `rubberplant check` + `stats` in `test_prompt_pack.py`):
     1. `hero_conifer_whorl.rp` *(distilled from `train:conifer_layered_cedar`)*: golden-angle + wobble whorl jitter, `weight` stochastic branching, `$` horizontal shelf boughs, and 3D `as` needle-fascicle sprays.
     2. `hero_gc_trunk_organ.rp` *(distilled from `train:palm_cycad_crown` & `train:palm_agave_rosette`)*: lockstep `[ StartGC ... EndGC ]` tapered trunk skin + `f(...)` skeleton, `fn` `lerp`/`smoothstep` profile curves, and `ContourCup` / `ContourV` + `ScaleContour` swept organs.
   - Neither source `train` family overlaps any `tasks.json` or `smoke.json` generation subject, and `bench-validate` verifies zero overlap with `val`/`test`/fixtures.
   - Hard budget assertion in `test_prompt_pack.py`: `pack.total_tokens <= 4000`.

---

## 4. Calibrated Automated VLM Visual Judge (`rp-ai bench-judge`)

### 4.1 Architecture & Strict Separation From Human Grades

- **Module:** `ml/src/rubberplant_ai/bench/judge.py`, exposed via:
  - `uv run --project ml rp-ai bench-judge <run_dir> --model <spec> [--thinking-level ...] [--workers 4] [--resume]`
  - `uv run --project ml rp-ai bench-judge-calibrate --v1-runs-dir benchmarks/v1/runs --v1-baselines-dir benchmarks/v1/baselines --model <spec> ...`
- **Output isolation:** Writes `<run_dir>/vlm_judge_scores.json` (same per-task axis keys as `human_scores.json` plus `judge_model`, `judge_prompt_sha256`, `rationale`, `usage`, `estimated_usd`), **never** touching `human_scores.json`. `gallery.html` displays VLM scores only when explicitly requested (`--show-vlm-judge`) so human visual grading stays blind by default.
- **Fail-closed non-rendered handling:** Any task with `final_ok == False` or missing `final.png` deterministically scores `1 / 1 / 1` (`rationale: "failed compile/budget/render gate"`) with `0` API calls.
- **Anti-leakage & anti-anchoring inputs:** Each judge call receives:
  - The verbatim 3-axis 1–5 anchor definitions from `rubric.md`,
  - Task `category` and `instruction`,
  - Compact morphology `stats` (and starter-vs-final numeric deltas for edit tasks),
  - `starter.png` (for edit tasks) + `final.png` (`768×768` 2×2 contact sheet).
  - **Explicitly excluded:** candidate model name and automated assertion pass/fail results (so the judge scores visuals independently rather than echoing assertions or showing model-name bias).
- **Strict JSON output:** Requests a single JSON object `{ "botanical_plausibility": int, "instruction_fidelity": int, "fullness_and_organs": int, "rationale": str }` at `temperature = 0.0`, strictly validating `1..5` integer bounds (retrying once on parse error).

### 4.2 Calibration Protocol on the 180 `v1` Human Grades

All 180 `v1` human-graded specimens (`4` models × `45` tasks in `benchmarks/v1/baselines/*.human_scores.json`) have matching `starter.png` / `final.png` contact sheets on disk (`173` rendered + `7` `flash-lite` compile failures).

1. **Deterministic stratified split (`24 dev / 156 held-out`):**
   - **Dev slice (`n = 24`):** 2 tasks per category (`6` tasks total) × all `4` models — pinned by explicit task IDs spanning easy, borderline, and `v1` false-negative/false-positive cases — used only to verify/refine the judge prompt if needed.
   - **Held-out validation slice (`n = 156`):** Remaining `39` tasks × `4` models — untouched during prompt tuning; used for unbiased out-of-sample evaluation.
2. **Candidate judges evaluated:** `gemini:gemini-4-neon` (`thinking_level="low"` and/or `"medium"`) and `gemini:gemini-4-hydrogen` (`thinking_level="low"` / `"medium"`), comparing accuracy vs. cost.
3. **Reported calibration metrics (committed to `benchmarks/v2/judge/calibration.v1.json`):**
   - Per-axis and composite **Spearman $\rho$**, **Pearson $r$**, **MAE**, **RMSE**, and **quadratic-weighted Cohen's $\kappa$** on both the held-out `n = 156` slice (all specimens) and rendered-only (`final_ok == True`) specimens so the 7 trivial `1/1/1` errors don't artificially inflate correlation.
   - **Per-model signed bias** (`mean(vlm - human)`) across `carbon`, `neon`, `hydrogen`, and `flash-lite` to detect and quantify any self-preference bias!
   - **Model-level ranking concordance** (checking strict 4-model overall ranking `carbon > neon > hydrogen > flash-lite` and zero-inversion generation ranking, with any ties reported explicitly).
   - **Acceptance gate before using on `v2`:** Held-out composite Spearman $\rho \ge 0.80$ (and $\ge 0.72$ on rendered-only specimens), composite MAE $\le 0.55$, strict 4-model overall ranking match, and zero-inversion 4-model generation ranking match. *(Optionally calibrated with a compact visual reference anchor sheet drawn strictly from the `24`-specimen `dev` slice — zero `held_out` leakage — committed under `benchmarks/v2/judge/`.)*

---

## 5. Companion `4C` Image-Fitting Benchmark (`benchmarks/v2/cmaes/`)

`ml/src/rubberplant_ai/cmaes/` (`#55`, `#56`) is implemented and all 67 upgraded hero archetypes pass `CMAES_BUDGET` (`#58`), but no frozen `4C` baseline has been run yet. Including `4C` closes out BP.4's final exit criterion cleanly:

1. **Frozen synthetic target manifests:**
   - `benchmarks/v2/cmaes/targets.val.v2.json` (`11` `val` heroes, `1` deterministic out-of-default target each, `eval_seed = 1337`).
   - `benchmarks/v2/cmaes/targets.test.v2.json` (`11` held-out `test` heroes, `1` deterministic out-of-default target each, `eval_seed = 2026`).
   - Each target entry pins `item_id`, `family_id`, `starter_path` (snapshotted under `benchmarks/v2/starters/`), `starter_sha256`, `engine_seed`, `gt_params`, and `gt_azimuth_deg` (`0.0` for Regime A; deterministic in `[25°, 335°]` for Regimes B/C).
2. **Harness extension:** Add `--targets-file <path>` to `run_cmaes_eval` / `rp-ai cmaes-eval` so `BP.4` and `BP.5` evaluate against the exact same frozen ground-truth parameters and starter sources.
3. **Committed baselines (`benchmarks/v2/cmaes/baselines/`):**
   - `val` loss-weight sanity check (`0.50, 0.35, 0.15`),
   - Held-out `test` **Regime A** (Oracle family, known `(0°, 0°)` view — local GPU, \$0),
   - Held-out `test` **Regime B** (Oracle family, unknown azimuth — local GPU, \$0),
   - Held-out `test` **Regime C** (End-to-end VLM top-3 + CMA-ES with `gemini:gemini-4-neon` and `gemini:gemini-4-hydrogen`, attaching rendered corpus overview thumbnail sheets — < \$1 API spend).

---

## 6. Model Slate, Estimated Spend & Implementation Sequence

### 6.1 `v2` Agent Baseline Slate

Per user direction, drop `gemini-3.5-flash-lite` (weak `v1` results) and run the **3 Gemini 4 models** at each model's **peak thinking ceiling** (`max_tokens=65536`, `temperature=0.2`, `attach_starter_image=True`, `--timeout 900`, `--workers 2` on Carbon/Neon) so `v2` captures the true unfine-tuned frontier ceiling. Validate token usage and cost headroom on `smoke.json` (9 dev tasks) first before launching the 45-task runs:

| Run | Suite | Model Spec | Thinking | Max Tokens / Timeout / Workers | Est. API Cost |
|---|---|---|---|---|---:|
| Smoke calibration | `smoke.json` (9) | `gemini:gemini-4-hydrogen` (+ Carbon/Neon spot-check if needed) | `xhigh` | `65536` / `900s` / `2` | ~\$2–\$4 |
| Full baseline 1 | `tasks.json` (45) | `gemini:gemini-4-carbon` | `high` *(Carbon API max)* | `65536` / `900s` / `2` | ~\$40–\$65 |
| Full baseline 2 | `tasks.json` (45) | `gemini:gemini-4-neon` | `xhigh` | `65536` / `900s` / `2` | ~\$25–\$45 |
| Full baseline 3 | `tasks.json` (45) | `gemini:gemini-4-hydrogen` | `xhigh` | `65536` / `900s` / `2–4` | ~\$10–\$20 |
| VLM judge calibration | `v1` (173 rendered × 2 judges) | `neon` + `hydrogen` | `low`/`medium` | `4096` / `180s` / `4` | ~\$3–\$6 |
| VLM judge on `v2` | `v2` (3 × 45 = 135) | Calibrated winner | Calibrated | `4096` / `180s` / `4` | ~\$1.50–\$2.50 |
| `4C` Regime C | `targets.test.v2.json` (11 × 2) | `neon` + `hydrogen` | `medium` | `4096` / `180s` / `2` | ~\$0.50–\$1.00 |
| **Total** | | | | | **~\$82–\$144** |

*(Actual peak-thinking output token expansion will be measured on `smoke.json` first and reported before launching the full 45-task runs; an unfine-tuned BP.5 local open-weights candidate such as Qwen3.5/Gemma-4 can be added later at \$0 API cost via `ollama:`/`llamacpp:` once BP.5 base-model selection begins.)*

### 6.2 Scoped PR Plan

Every PR follows `AGENTS.md` (LF-only, `ruff` + `pytest` + `corpus-validate` + `bench-validate`, independent adversarial review pass before merge, **ask before executing any live paid API run and before merging**):

| PR | Branch | Scope | Live Paid API Calls? |
|---|---|---|---|
| **PR 1** | `joce/bp4-bench-v2-spec` | Author `docs/bp4-benchmark-v2.md` and link from `docs/README.md`. | None |
| **PR 2** | `joce/bp4-bench-v2-suite` | Evaluator `v2` upgrades (`axial_segment_count`, `max_root_order`, `count_gc_spans`, `trunk_base_length_ratio`), Prompt Pack `v2` (`< 4,000` tok), 5+2 visually verified hero fixtures, snapshotted `benchmarks/v2/starters/` + `starters.lock.json`, recalibrated `tasks.json`/`smoke.json`/`rubric.md`, CI `bench-validate` gate, adversarial unit tests. | None |
| **PR 3** | `joce/bp4-vlm-judge` | `judge.py`, `rp-ai bench-judge` & `bench-judge-calibrate`, gallery support, offline unit tests; *(after approval)* calibrate on 180 `v1` human grades and commit `benchmarks/v2/judge/calibration.v1.json`. | Yes (~\$3–\$6, after approval) |
| **PR 4** | `joce/bp4-v2-baselines` | *(After approval)* Run peak-thinking `smoke` headroom check, then 3 Gemini 4 `v2` full baselines (`carbon`/`high`, `neon`/`xhigh`, `hydrogen`/`xhigh`, `max_tokens=65536`, `--timeout 900`) + calibrated VLM judge; commit compact `benchmarks/v2/baselines/` and `docs/bp4-v2-baseline-report.md` (plus generate local HTML galleries for optional human grading). | Yes (~\$79–\$137, after approval) |
| **PR 5** | `joce/bp4-v2-cmaes-eval` | `--targets-file` support in `cmaes-eval` + unit tests, freeze `benchmarks/v2/cmaes/targets.{val,test}.v2.json`; *(after approval)* run `val` check + held-out `test` Regimes A/B/C, commit `benchmarks/v2/cmaes/baselines/`, and append `4C` section to `docs/bp4-v2-baseline-report.md`. | Yes (< \$1, after approval) |
