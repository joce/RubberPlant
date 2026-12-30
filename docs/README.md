# docs

- [`language.md`](language.md): the RubberPlant L-system language specification.
- [`backends.md`](backends.md): geometry in 3D, mesh construction, and the output backends (SVG, OBJ, glTF).
- [`core-hardening.md`](core-hardening.md): execution budgets (`--max-modules`, `--max-primitives`) and `rubberplant stats` morphology telemetry (BP.1).
- [`viewer.md`](viewer.md): direct-from-`.rp` 3D GPU viewer, headless contact sheets/silhouettes, and batch protocol (BP.2).
- [`v0.3-organs-animation.md`](v0.3-organs-animation.md): generalized cylinders (closed & open contours), predefined bicubic Bézier surfaces (`.s` / `~H`), ABOP Chapters 4–6 (phyllotaxis & timed L-systems), and viewer developmental stepping (BP.3 / v0.3).
- [`bp3.5-language-polish.md`](bp3.5-language-polish.md): pinched-end closed generalized cylinders (`SweptMesh.fs`), `clamp`/`lerp`/`smoothstep`, pure non-recursive prelude `fn` helpers, and `?P`/`?H` environmentally-sensitive turtle queries (BP.3.5).
- [`bp4-zero-training-ai.md`](bp4-zero-training-ai.md): Python (`uv`) `batch --json` bridge, provider-agnostic LLM/VLM client, 3-call agent loop, frozen 45-task benchmark, 67-family botanical seed corpus (`45/11/11`, see [`corpus/GALLERY.md`](../corpus/GALLERY.md)), and hybrid VLM + CMA-ES silhouette fitter (BP.4).
- [`bp4-baseline-report.md`](bp4-baseline-report.md): BP.4 `benchmarks/v1/` zero-training baseline report and 180-specimen human visual grading analysis.
- [`bp4-benchmark-v2.md`](bp4-benchmark-v2.md): frozen `benchmarks/v2/` specification (snapshotted hero starters, evaluator `v2`, Prompt Pack `v2`, calibrated VLM visual judge, and `4C` CMA-ES evaluation closeout).
- [`bp4-v2-baseline-report.md`](bp4-v2-baseline-report.md): BP.4 `benchmarks/v2/` peak-thinking zero-training baseline report, calibrated VLM visual judge results, and Stage `4C` CMA-ES evaluation summary.
- [`bp5-model-v1.md`](bp5-model-v1.md): BP.5 specification covering `Qwen3.5-4B` base selection & local zero-shot baseline, frozen `gen_unseen.json`, pure F# `RubberPlant.Synth`, `train`-only `synth_corpus/` expansion, leakage-proof multi-turn synthetic datasets, and Colab bf16 LoRA SFT + gated Native AOT GRPO/RLVR.
- [`bp5-v1-eval-report.md`](bp5-v1-eval-report.md): BP.5 Model v1 evaluation report comparing local `Qwen3.5-4B` (`Zero-Shot`, `sft_v1b_210`, `sft_v1c_210`, `grpo_v1`) against frontier Gemini 4 baselines across `smoke.json`, `tasks.json`, and `gen_unseen.json`, with diagnostic funnels and Model v2 recommendations.
- [`bp6-model-v2.md`](bp6-model-v2.md): BP.6 Model v2 specification targeting local `Qwen3.5-9B` (`Q4_K_M` + base `mmproj`, `32k` quantized KV cache on RTX 4070) with bounded `<think>` scratchpads, quantitative Turn-2 Critique verification, `--draft-candidates 3` test-time filtering, and peak-selected Colab A100 GRPO.
- [`bp6-v2-eval-report.md`](bp6-v2-eval-report.md): BP.6 Model v2 evaluation report comparing local `Qwen3.5-9B` (`sft_v2_9b`, `grpo_v2_9b_step75`, `K=3`) against BP.5 Model v1 (`Qwen3.5-4B`) and frontier Gemini 4 baselines across `smoke.json`, `tasks.json`, and `gen_unseen.json`, with Turn-2 `<think>` diagnostics and Model v3 recommendations.
- [`roadmap.md`](roadmap.md): milestones.
- [`battle-plan.md`](battle-plan.md): completed `BP.1`–`BP.6` plan (core hardening, 3D viewer, ABOP `v0.3`, and AI/ML Models v1–v2).
- [`v1.0-battle-plan.md`](v1.0-battle-plan.md): master `v1.0` battle plan (`P1` pure scripting & signaling, `P2` spatial/soil/biomechanics, `P3A` vascular strands/strain bark/PBR/instancing/viewer, `P3B` morphoelastic leaves & flowers, `P3C` living coupled fruits, plus Post-`v1.0` parking lot).
- [`v1.0-p1-spec.md`](v1.0-p1-spec.md): detailed engineering specification for `v1.0-P1` (unified `{ ... }` pure scripting, `Vec3`/named `record`/`let mut`/`module` flat lowering, full `fdlibm` math & noise/`rand`, monotone `curve` & Catmull-Rom `contour`, `group`/`<<`/`>>`/`for_children`/`schedule`, and 6-PR plan).
- [`abop-notes.md`](abop-notes.md): ABOP errata candidates, `cpfg` verification findings, and modeling notes.
- [`fetch_refs.py`](fetch_refs.py): downloads and extracts the reference material.

## Reference material

The language follows *The Algorithmic Beauty of Plants* (Prusinkiewicz & Lindenmayer, 1990, "ABOP") and draws on the lpfg manual. Both are copyrighted and free to download from [algorithmicbotany.org](https://algorithmicbotany.org), so they're **not committed** here. To fetch and extract them locally:

```
uv run docs/fetch_refs.py               # download (if missing) + extract to markdown
uv run docs/fetch_refs.py --png 24 27   # render ABOP book pages 24 and 27 to PNG
```

Output (git-ignored):

| Path | Content |
|---|---|
| `docs/abop.pdf` | ABOP |
| `docs/abop/*.md` | ABOP text, one file per chapter, with `<!-- pdf p.N / book p.M -->` page markers |
| `docs/abop/pages/*.png` | rendered ABOP pages |
| `docs/lpfgman.pdf` | lpfg manual |
| `docs/lpfg/lpfgman.md` | lpfg manual text, with page markers |

The source of cpfg and lpfg (the software that made ABOP's figures, and its successor) is public in the [vlab repository](https://github.com/AlgorithmicBotany/vlab), and so is the [cpfg manual](https://algorithmicbotany.org/virtual_laboratory/docs/CPFGmanual.pdf). Use them to check how the original tools behave (`cpfg/interpret.c`, `cpfg/generate.c`, `lpfg/turtle.cpp`, `lpfg/lderive.cpp`). Clone them outside this repository; never commit them.
