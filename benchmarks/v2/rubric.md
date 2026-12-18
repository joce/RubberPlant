# RubberPlant Benchmark v2 Visual Grading Rubric

Each benchmark output's 2x2 contact sheet (`FRONT`, `SIDE +90`, `3/4 ISO`, `TOP` at shared physical scale) is scored **1 to 5** on three independent axes — used both for blind human grading (`rp-ai bench-gallery <run_dir>`) and for the calibrated automated VLM visual judge (`rp-ai bench-judge <run_dir>`, stored strictly separately in `vlm_judge_scores.json`).

## Axis 1: Botanical Plausibility (`botanical_plausibility`)

| Score | Anchor |
|---|---|
| **1** | Unrecognizable abstraction, exploded spikes, disconnected floating parts, or upside-down/collapsed stem. |
| **2** | Major structural artifacts (severe self-intersection, broken taper, unnatural 90-degree boxy angles, or missing attachment). |
| **3** | Clearly plant-like silhouette with some stiffness, repetitive regularity (e.g., wheel/star symmetry in `TOP` view), or minor taper/attachment flaws. |
| **4** | Natural branching architecture, believable taper, coherent phyllotaxis/whorls, and grounded posture. |
| **5** | Compelling botanical specimen with organic rhythm, clean hierarchy, and natural posture across all views. |

## Axis 2: Instruction & Edit Fidelity (`instruction_fidelity`)

| Score | Anchor |
|---|---|
| **1** | Ignores the prompt, leaves the starter effectively unchanged, or replaces an edited plant with an unrelated species. |
| **2** | Touches the right concept superficially (e.g., token added or trivial change) without achieving the requested visual effect. |
| **3** | Achieves the primary requested change/subject partially while missing secondary constraints or proportions. |
| **4** | Faithfully implements the prompt/edit delta while preserving the starter's recognizable species identity. |
| **5** | Complete, exact visual realization of every requirement in the prompt with zero unrequested regressions. |

## Axis 3: 3D Fullness & Organ Cleanliness (`fullness_and_organs`)

| Score | Anchor |
|---|---|
| **1** | Flat 2D cutout (collapses to a line in `SIDE` or `TOP`), paper-thin/missing organs, or severe z-fighting/inside-out petals. |
| **2** | Weak 3D spread (mostly planar) or sparse/blocky leaves, flowers, or fruits. |
| **3** | Convincing 3D volume across `FRONT`/`SIDE`/`TOP`, with readable though simple foliage or floral organs. |
| **4** | Well-balanced 3D crown volume, clean swept GCs/polygons/surfaces, and legible color contrast. |
| **5** | Lush, balanced 3D spatial distribution in all four tiles with crisp, well-proportioned botanical organs. |

## Visual Grading & Calibration Separation

1. Human grading via `uv run --project ml rp-ai bench-gallery <run_dir>` remains **blind by default** (VLM judge scores hidden unless explicitly enabled) and exports strictly to `<run_dir>/human_scores.json`.
2. Automated VLM judge scores (`rp-ai bench-judge`) are written strictly to `<run_dir>/vlm_judge_scores.json`, calibrated out-of-sample against the 180 `v1` human grades (`benchmarks/v2/judge/calibration.v1.json`), and never conflated with human scores.
