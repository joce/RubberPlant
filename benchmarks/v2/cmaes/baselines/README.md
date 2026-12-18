# BP.4 Stage 4C Image-Fitting Baselines (`benchmarks/v2/cmaes/`)

Committed compact evaluation summaries for the frozen synthetic silhouette-fitting benchmark ([`../targets.val.v2.json`](../targets.val.v2.json), SHA-256 `1b6cd533098eca29aae9cd94287ac057aa8512e547bf4b9843a1e47023ce3d49`; [`../targets.test.v2.json`](../targets.test.v2.json), SHA-256 `ffc51836f48e84acad53d4ead001eb4b3f8dd798304148dfb28b6390d98fa54b`).

All runs use `generations=50`, `sigma0=0.22`, `cma_seed=42`, `weights=(0.50, 0.35, 0.15)` (multi-scale IoU, symmetric Chamfer DT, morphological proportions), `CMAES_BUDGET`, and frozen starters under `benchmarks/v2/starters/`.

## Summary (`n = 11` per split)

| Baseline | Split | Regime | VLM Selector (`top-3` + FRONT sheets) | VLM Top-1 | VLM Top-3 | Final Exact Family | Init → Best Loss | Init → Fitted IoU | DT | Unseen 3D IoU | Cont. Unit MAE | Discrete Exact | Azimuth Err | VLM Cost (USD) |
|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| [`val_regime_a.json`](val_regime_a.json) | `val` | A (Oracle `0°`) | — | — | — | 11/11 | `0.2241 → 0.0668` | `0.573 → 0.824` | `0.0005` | **0.784** | `0.108` | 53.3% | — | \$0.00 |
| [`test_regime_a.json`](test_regime_a.json) | `test` | A (Oracle `0°`) | — | — | — | 11/11 | `0.2214 → 0.0584` | `0.576 → 0.846` | `0.0003` | **0.807** | `0.107` | 79.2% | — | \$0.00 |
| [`test_regime_b.json`](test_regime_b.json) | `test` | B (Oracle unknown az) | — | — | — | 11/11 | `0.2704 → 0.1104` | `0.492 → 0.743` | `0.0008` | **0.686** | `0.198` | 33.3% | `22.7°` | \$0.00 |
| [`test_regime_c_neon.json`](test_regime_c_neon.json) | `test` | C (End-to-end) | `gemini:gemini-4-neon` (`medium`) | 9/11 (81.8%) | **11/11 (100%)** | **11/11 (100%)** | `0.2302 → 0.0926` | `0.539 → 0.773` | `0.0007` | **0.735** | `0.142` | 29.2% | **`8.1°`** | \$0.85 |
| [`test_regime_c_hydrogen.json`](test_regime_c_hydrogen.json) | `test` | C (End-to-end) | `gemini:gemini-4-hydrogen` (`medium`) | 9/11 (81.8%) | **11/11 (100%)** | **11/11 (100%)** | `0.2351 → 0.1250` | `0.530 → 0.707` | `0.0011` | **0.659** | `0.213` | 8.3% | `19.8°` | \$0.38 |

## Key Findings

1. **Hybrid Stage-1 Top-3 + CMA-ES Reranking Achieves 100% (11/11) Family Identification Out of 67 Families:**
   Both `gemini-4-neon` and `gemini-4-hydrogen` hit `9/11` (81.8%) top-1 accuracy from pure binary silhouettes + FRONT-view catalog sheets ([`../catalog_sheet_1.png`](../catalog_sheet_1.png), [`../catalog_sheet_2.png`](../catalog_sheet_2.png)), missing top-1 on the exact same two silhouette-ambiguous families (`desert_gnarled_olive` and `fern_hartstongue_rosette`). Both placed the true family inside top-3 on **11/11 (100%)** targets, and CMA-ES optimization cleanly reranked the true family to `#1` on every target (`11/11`).
2. **VLM Warm-Start & Azimuth Hints Outperform Oracle Unknown-Azimuth Search (`neon` Regime C > Oracle Regime B):**
   With `gemini-4-neon` (`medium`) providing parameter warm-starts and `camera_hint.azimuth_deg`, end-to-end Regime C **beat Oracle Regime B** on every geometric metric: best loss `0.0926` vs `0.1104`, canonical IoU `0.773` vs `0.743`, unseen 3D IoU (Side +90, 3/4 Iso, Top-Down) `0.735` vs `0.686` (`+0.049`), continuous param MAE `0.142` vs `0.198`, and mean azimuth error `8.1°` vs `22.7°` (`2.8×` tighter) — for \$0.85 total API spend across all 11 targets (\$0.078/target).
3. **Strong 3D Generalization From Single-View Silhouettes, With Expected Fine-Filament Sensitivity:**
   Under known front view (`test` Regime A), CMA-ES recovers `0.846` fitted IoU and `0.807` unseen-3D IoU across Side +90, 3/4 Iso, and Top-Down views (`desert_gnarled_olive` `0.979`, `shrub_flowering_azalea` `0.987`, `palm_banana_clump` `0.982`, `conifer_pyramidal_fir` `0.881`). The hardest targets remain ultra-fine high-frequency filament canopies (`grass_papyrus_umbel` `0.552`/`0.371`, `grass_tussock_sedge` `0.370`/`0.339`, `fern_maidenhair` `0.454`/`0.367`), where 1-pixel tip shifts drop hard IoU despite tiny Chamfer DT (`0.001–0.002`).
