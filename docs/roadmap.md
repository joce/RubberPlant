# Roadmap

**Current status: `v0.3` + `BP.3.5` implemented — ABOP string L-system coverage and pre-ML language polish complete.** ABOP Chapters 1–6 and the Chapter 8 self-similar L-system models are implemented, with SVG, OBJ, and glTF output, Native AOT CLI + `batch`, execution budgets + `rubberplant stats`, the OpenGL 3.3 `RubberPlant.Viewer`, and `BP.3.5` (`clamp`/`lerp`/`smoothstep`, pure prelude `fn` helpers, pinched `!(0)` closed-`Circle` pole welding, and `?P`/`?H` environmental queries).

Version numbers below 1.0 are notional. What matters is the milestones and their order; see [`battle-plan.md`](battle-plan.md) for the post-ABOP phases (`BP.3.5`–`BP.5`).

| Version | Scope | Status |
|---|---|---|
| 0.1 | ABOP Chapter 1 | ✅ released |
| 0.2 | 3D output (OBJ, glTF); ABOP Chapters 2–3 | ✅ released |
| 0.3 | ABOP Chapters 4–6 & Ch 8 L-system closeout; budgets/`stats`; 3D GPU viewer (**ABOP L-system coverage complete**) | ✅ implemented |
| `BP.3.5` | Post-ABOP language polish (`clamp`/`lerp`/`smoothstep`, pure `fn`, pinched `!(0)` pole welding, `?P`/`?H` queries) | ✅ implemented |
| `BP.4`–`BP.5` | AI/ML workflows (zero-training agent loop, seed corpus, CMA-ES, synthetic data & Model v1 training) | next ([`battle-plan.md`](battle-plan.md)) |
| 1.0 | L-Py / lpfg-level capability, including scripting (post-Model v1) | planned |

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

## Next: AI/ML (`BP.4`–`BP.5`) → `1.0`

Next up are [`battle-plan.md`](battle-plan.md) Phases `BP.4`–`BP.5` (zero-training agent loop, seed corpus, CMA-ES, synthetic data & Model v1 training), followed by `1.0`:

Feature parity with L-Py / lpfg, including scripting: an extension point where
expression evaluation can call host functions, in the spirit of lpfg's
`Head : { … produce …; }` rules. The scripting language (F# scripts, Lua,
Python, …) is still to be chosen. The lpfg manual (`lpfg/lpfgman.md`, see
[`README.md`](README.md)) is the reference.
