# Post-ABOP Language Polish: Pinched Contours, Math Helpers, Pure `fn` & `?P`/`?H` Queries (BP.3.5)

Status: **proposed (spec locked for implementation)** (Phase 3.5 of [`battle-plan.md`](battle-plan.md), the final engine polish before `BP.4` seed corpus / CMA-ES and `BP.5` Model v1 training).

This document specifies **BP.3.5**:
1. **Pinched-end closed generalized cylinders** (`SweptMesh.fs` collapsed-pole welding for fruits, berries, buds, pods, and smooth twig tips),
2. **Positional-information math built-ins** (`clamp`, `lerp`, `smoothstep`) and **pure, non-recursive prelude `fn` helpers** (`fn profile(t) = …;`),
3. **Minimal environmentally-sensitive turtle queries** (`?P(x, y, z)` and `?H(hx, hy, hz)`, Prusinkiewicz et al. 1994) for root systems, ground-aware weeping branches, and crown-envelope shaping,
4. Shared `Ast`/`Model`/`Diagnostics` types, adversarial safety bounds, and a 3-PR implementation plan.

---

## 1. Scope, Architecture, and Pure-Core Boundary

### 1.1 Scope

| In BP.3.5 | Not in BP.3.5 (Deferred to `v1.0` / post–Model v1) |
|---|---|
| One-sided collapsed-pole welding in `SweptMesh.fs` for pinched `!(0)` closed `Circle` sweeps (smooth axial normals, watertight poles, glTF-validator clean) | Flat zero-length end-cap synthesis (`!(0) F(0)` remains filtered by coincident-section removal; smooth domes/tips use non-zero `F(ds)` steps) |
| Bit-identical IEEE-754 built-ins: `clamp(x, lo, hi)`, `lerp(a, b, t)`, `smoothstep(edge0, edge1, x)` with `RP0209` domain checks | Variadic or block-syntax piecewise `curve` helpers (nested `lerp`/`smoothstep`/`clamp` inside `fn` already covers multi-knot curves) |
| Pure, non-recursive prelude `fn` helpers (`fn name(p1, …) = expr;`, $\ge 1$ parameter) with source-order acyclic visibility and bounded execution (`RP0210`) | Stateful `rand()` expressions (breaks expression purity, compile-time prelude folding before host `--seed`, and `fn` referential transparency) |
| Minimal environmentally-sensitive turtle queries `?P(x, y, z)` and `?H(hx, hy, hz)` with interleaved stage `0..n` derivation, on-the-fly `as` support, and zero-overhead fast path | `?L`/`?U` frame queries (reserved via `?` prefix), imperative scripting (`Head : { … }`), and full Open L-systems / Space Colonization / light transport (`Měch 1996`, `Runions 2007`, `Palubicki 2009`) |
| 2–3 fruit/berry/bud/pod `.rp` exemplars + 3 `?P`/`?H` exemplars (root system, ground-aware weeping tree, crown-enveloped tree) | `Stats` JSON schema changes (existing `golden/stats-digests.txt` entries stay untouched) |

### 1.2 Pure-core / edge-I/O architecture & compilation order

```text
.rp file + overrides + Limits
  ──► Pipeline.compile          (Parser -> Checker: folds `let`, compiles `CFn[]`, sets `HasQueries`)
  ──► Pipeline.loadSurfaces     (pure callback for `include` `.s` files)
  ──► Derivation.deriveWithTrace
        ├── fast path (`not model.HasQueries`): unchanged parallel `->` rewrite loop
        └── query path (`model.HasQueries`):
              Stage 0: (if `hasQuery Axiom`) `populateQueries` on `Axiom` (shared `Turtle` kinematics + on-the-fly `as`)
              Stage k: `rewrite` -> (if `anyChanged && hasQueryOut`) `populateQueries`
   or TimedDerivation.deriveWithTrace (`at` models; `?P`/`?H` rejected statically)
  ──► Derivation.interpretWith  (`as` rules -> drawing string; sees final stage-n `?P`/`?H` in left context)
  ──► Turtle.interpretWithSurfacesTrace (ignores `?P`/`?H`; emits Geometry + TurtleTrace)
        ├──► Stats.analyze ──► Stats.toJson (UTF-8 JSON, unchanged schema)
        ├──► Svg.render    ──► string
        └──► Mesh.build    ──► Obj / Gltf / RubberPlant.Viewer
              └── SweptMesh.addCylinder (welded one-sided collapsed `Circle` poles)
```

**F# compilation-order update (`src/RubberPlant.Core/RubberPlant.Core.fsproj`):**
- Move `Turtle.fs` **before** `Derivation.fs` and `TimedDerivation.fs`.
- `Turtle.fs` depends only on `Model`, `LString`, `Geometry`, and `Builtins` (zero dependency on `Derivation.fs` or `TimedDerivation.fs`).
- Compiling `Turtle.fs` first lets `Derivation.fs` call `Turtle`'s exact kinematic primitives (`turn`, `pitch`, `roll`, `rollToHorizontal`, `bend`, `normalizeTropism`), guaranteeing **bit-identical** `(P, H)` between the query pass and final drawing with zero duplicated math—and automatically supporting `?P`/`?H` in `rubberplant derive`, `stats`, `render`, `batch`, and `RubberPlant.Viewer`.

---

## 2. Shared Core Types & Diagnostics

### 2.1 `src/RubberPlant.Core/Ast.fs`

Preserve `fn` declarations intact in the AST so `BP.5` (`RubberPlant.Synth`) can round-trip pretty-print and mutate `fn` bodies cleanly without losing structure:

```fsharp
/// Pure, non-recursive prelude helper: `fn name(p1, p2) = expr;` (BP.3.5).
type FnDecl =
    { Name: string
      NamePos: Pos
      Params: (string * Pos) list
      Body: Expr
      Pos: Pos }

type Item =
    | Settings of SettingEntry list * pos: Pos
    | Let of name: string * Expr * pos: Pos
    | Fn of FnDecl                                                      // BP.3.5
    | Include of name: string * namePos: Pos * path: string * pos: Pos
    | Ignore of (string * Pos) list * pos: Pos
    | Consider of (string * Pos) list * pos: Pos
    | Axiom of ActualString * pos: Pos
    | RuleItem of Rule
    | TimedRuleItem of TimedProduction
```

- `Ast.Expr` does **not** change: `Call(name, args, pos)` represents both built-in calls and user `fn` calls uniformly.
- `ActualModule` and `FormalModule` do **not** change: query modules are ordinary module names `"?P"` and `"?H"`.

### 2.2 `src/RubberPlant.Core/Model.fs`

```fsharp
/// A compiled pure user-defined prelude helper (BP.3.5).
/// Parameter slots `0 .. Arity - 1` index the call's argument array;
/// earlier `let` constants are already folded to `CNum`, and earlier `fn`
/// calls reference strictly smaller indices in `Model.Functions`.
type CFn =
    { Name: string
      Arity: int
      Body: CExpr
      Pos: Pos }

type CExpr =
    | CNum of float
    | CParam of slot: int
    | CCall of Builtin * CExpr[]
    | CUserCall of fnIndex: int * args: CExpr[]                         // BP.3.5
    | CNeg of CExpr
    | CNot of CExpr
    | CBin of BinOp * CExpr * CExpr

/// Environmentally-sensitive turtle query module names (BP.3.5).
/// Kept distinct from `turtleModuleNames` so timed DOL-systems cannot
/// pass `?P`/`?H` through untimed.
let queryModuleNames = set [ "?P"; "?H" ]

type Model =
    { Settings: Settings
      Functions: CFn[]                                                  // BP.3.5
      HasQueries: bool                                                  // BP.3.5
      Includes: IncludeDecl list
      Surfaces: Map<string, BezierSurface>
      Context: ContextFilter
      Axiom: LString
      Productions: CRule list
      TimedProductions: CTimedRule list
      Interpretations: CRule list }
```

### 2.3 New & Reused Diagnostic Codes (`src/RubberPlant.Core/Diagnostics.fs`)

| Code | Name | Severity | Meaning |
|---|---|---|---|
| `RP0025` | `InvalidQuery` | Error | Bare `?` or unknown `?X` (e.g., `?L`, `?U`, `?Pos`) in module mode; only `?P` and `?H` are supported. |
| `RP0026` | `InvalidFn` | Error | Malformed `fn` declaration (e.g., 0 parameters `fn f() = …;` — suggests `let`; or missing `(` / `)`). |
| `RP0101` | `NamespaceClash` *(existing)* | Error | Also covers `fn` name vs. module/turtle/`include`/`let`/built-in/param, and `fn` param vs. module/turtle/`include`/`let`/`fn`/built-in. |
| `RP0102` | `DuplicateParameter` *(existing)* | Error | Also covers duplicate parameter names inside one `fn` declaration. |
| `RP0107` | `WrongArity` *(existing)* | Error | Also covers calling a user `fn` with the wrong argument count. |
| `RP0111` | `NotAValue` *(existing)* | Error | Also covers referencing a `fn` name without `(…)` as a value. |
| `RP0113` | `DeclarationAfterRules` *(existing)* | Error | Also covers `fn` appearing after the first rule. |
| `RP0119` | `InvalidIncludeName` *(existing)* | Error | Also rejects `include ?P = …;` and `include ?H = …;`. |
| `RP0123` | `InvalidTimedModule` *(existing)* | Error | Also rejects `?P` / `?H` anywhere in a timed `at` model. |
| `RP0124` | `DuplicateFn` | Error | More than one `fn` declaration with the same name. |
| `RP0125` | `InvalidQueryArity` | Error | `?P` or `?H` used with arity $\neq 3$ in `axiom:`, production head/context/successor, or `as` left context. |
| `RP0126` | `QueryNotAllowed` | Error | `?P` or `?H` used as the strict predecessor of an `as` rule, in an `as` right context, or inside an `as` successor. |
| `RP0127` | `FnUsedBeforeDefinition` | Error | Calling a `fn` defined later in the file (forward reference) or calling a `fn` from inside its own body (recursion). |
| `RP0205` | `InvalidGeometry` *(existing)* | Error | Also triggered in the query pass on non-finite move/turn/tropism/elasticity or position overflow. |
| `RP0206` | `ModuleLimitExceeded` *(existing)* | Error | Also triggered in the query pass if on-the-fly `as` expansion exceeds `Limits.MaxModules`. |
| `RP0209` | `DomainError` | Error | Built-in domain violation: `clamp(x, lo, hi)` with `lo > hi` (or NaN bounds), or `smoothstep(edge0, edge1, x)` with `edge0 >= edge1` or non-finite edges. |
| `RP0210` | `EvalLimitExceeded` | Error | User `fn` evaluation exceeded call depth limit (`64`) or per-expression call count limit (`10_000`). |

### 2.4 `Stats.fs` Compatibility

`Stats` JSON schema does **not** change:
- `?P` and `?H` count normally in `derived_modules` and `rule_firings` (e.g., `{"line": 12, "predecessor": "?P", "arity": 3, "count": 42}`), and emit zero primitives in `Turtle.interpret`.
- Existing entries in `tests/RubberPlant.Backends.Tests/golden/stats-digests.txt` remain bit-identical.

---

## 3. Pinched-End Closed Generalized Cylinders (`SweptMesh.fs`)

### 3.1 Audit & Defect Root Cause

`SweptMesh.fs` already handles zero-area triangle skipping (`isNonDegenerateTri`), coincident-position dropping, 180° hairpin splitting, O(n) fallback normals for collapsed runs, local-frame scale safety, palette-boundary vertex duplication, and triangle-only vertex emission (`emitVert`).

However, when a closed `Circle` sweep starts or ends at `!(0)` (or `ScaleContour(0, 0)`), every quad on the cap span has one degenerate triangle skipped and one non-degenerate wedge triangle kept:
- At a collapsed start ring (`k = 0`), triangle `j` is `(r0 + j, r1 + j', r1 + j)`.
- At a collapsed end ring (`k = m - 1`), triangle `j` is `(r0 + j, r0 + j', r1 + j')`.

Because each of the `s` coincident apex vertices `r_k + 0 … r_k + (s - 1)` is referenced by only **one** wedge triangle, each apex vertex receives a single wedge's face normal tilted sideways by $\pm 180^\circ/s$ from the meridian—producing:
1. Visible **pinwheel / star shading creases** on every meridian meeting the poles of rounded berries, fruits, and buds (and skewed shading on tapered twig tips).
2. A **non-manifold pole hole** (`s` disconnected apex vertices instead of one shared vertex).

### 3.2 One-Sided Collapsed-Pole Welding (`SweptMesh.fs`)

In `emitStrip` (after collecting `spanTriangles` for spans `k = 0 .. m - 2`), track per-row collapse and non-zero cross-sectional area:
- `isCollapsed[k]`: `strip.Closed && sL_k = 0.0 && sU_k = 0.0` (computed from the actual scaled `sL, sU` so underflow to `0.0` is caught automatically).
- `hasArea[k]`: `sL_k > 0.0 && sU_k > 0.0` (strictly positive enclosed area; excludes degenerate flat `ScaleContour(1, 0)` slits where front and back triangles cancel).
- `spanHasTris k`: `k >= 0 && k < m - 1 && spanTriangles[k].Count > 0`.

A row `k` is a **one-sided collapsed pole** iff:
1. `isCollapsed[k]` is `true`,
2. `hasPrev <> hasNext` (XOR: triangles exist on strictly one side of row `k`, where `hasPrev = spanHasTris (k - 1)` and `hasNext = spanHasTris k`), and
3. The adjacent active row (`k - 1` if `hasPrev`, else `k + 1`) satisfies `hasArea`.

For every one-sided collapsed pole row `k` (with adjacent active span `adjSpan = if hasPrev then k - 1 else k` and adjacent active row `adjRow = if hasPrev then k - 1 else k + 1`):
1. **Weld indices:** Rewrite every vertex index in `spanTriangles[adjSpan]` that lies in `[r_k, r_k + ringLen - 1]` to the single canonical pole vertex `pole = r_k`. Because the other two vertices of each cap triangle lie on `adjRow` with distinct `j` and `j'`, all three indices of every cap triangle remain strictly distinct.
2. **Sum area-weighted cap normals & isolate from the generic normal loop:** Accumulate `poleSum = Σ accumNormals[r_k + j]` and `sumLen = Σ scaleSafeLength(n_tri)` over all cap triangles incident to row `k` (using power-of-two `scaleSafeLength` matching `Stats.fs`/`Mesh.fs` so `~1e-200` cap normals never underflow `Vec3.length`). Clear `accumNormals[r_k + 0 .. r_k + ringLen - 1]` to `Vec3.zero`, mark `usedVerts[pole] = true` and `usedVerts[r_k + j] = false` for `j > 0`, write `normals[pole]` and `hasNormal[pole] = true` directly, and skip welded pole rows in the generic normal normalization loop (so cancellation fallbacks are never overwritten and stale wedge normals on `j > 0` never pollute `prevSec`/`nextSec` fallback lookups).
3. **Stokes-theorem guarantee & axial fallback:** Pass `tangents` into `emitStrip`. When all `ringLen` cap triangles survived `isNonDegenerateTri` (`spanTriangles[adjSpan].Count = ringLen`), Stokes' theorem guarantees the summed cap cross products telescope to exact $\mp 2\,\text{Area}(\text{ring}_{\text{adj}})\,\mathbf{T}_{\text{adj}}$—specifically $\sum (v_{\text{adj},j'} - P_k) \times (v_{\text{adj},j} - P_k) = -2\,\text{Area}\,\mathbf{T}_{\text{adj}}$ at a start pole and $\sum (v_{\text{adj},j} - P_k) \times (v_{\text{adj},j'} - P_k) = +2\,\text{Area}\,\mathbf{T}_{\text{adj}}$ at an end pole—for every $s \ge 3$, every ellipse `(sL, sU)`, and any curved spine. Accept `SweptMesh.normalize poleSum` when `spanTriangles[adjSpan].Count = ringLen` and `scaleSafeLength poleSum > 1e-12 * sumLen` (and finite); otherwise fall back deterministically to the adjacent ring's axis `if hasNext then -tangents[k + 1] else tangents[k - 1]` (which is immune to invisible bends across consecutive `!(0)` zero-width gaps and agrees with `∓tangents[k]` at sweep ends).

### 3.3 Edge Cases & Golden Impact

- **Watertight closed topology:** A berry/fruit/bud (`!(0) StartGC … !(0) F(ds) EndGC`) with $m \ge 3$ sections welds to $1 + (m-2)s + 1$ vertices and $2(m-2)s$ triangles, achieving closed-sphere Euler characteristic $V - E + F = 2$ and passing Khronos `gltf-validator` with 0 errors and 0 warnings.
- **Interior two-sided pinch (hourglass / beaded pod, `!(0.5) F !(0) F !(0.5) F`):** `hasPrev && hasNext` is `true` (not a one-sided pole), so per-meridian vertices are preserved and opposing `+T` / `-T` components never cancel the outward radial normal.
- **Consecutive `!(0)` gaps (`!(0.5) F !(0) F !(0) F !(0.5) F`):** The first `!(0)` is a top pole (`hasPrev && not hasNext`) and the second is a bottom pole (`not hasPrev && hasNext`), cleanly emitting two separate watertight lobes along one GC.
- **Flat circular slit (`ScaleContour(1, 0)` on `Circle`):** `hasArea` is `false` on the slit ring, so welding does not trigger and opposing `±N_U` faces never cancel into noise.
- **Mid-sweep color switch (`'`):** A one-sided pole belongs to strictly one span, so it never straddles a palette boundary.
- **Coincident `!(0) F(0)`:** Consecutive coincident positions remain filtered ([`SweptMesh.fs`](../src/RubberPlant.Backends/SweptMesh.fs#L459-L463)); fruit/bud profiles advance with non-zero `F(ds)` steps.
- **Intentional golden update:** [`examples/organ-fern-pinna.rp`](../examples/organ-fern-pinna.rp) and [`examples/organ-petiole-leaf.rp`](../examples/organ-petiole-leaf.rp) already terminate `ContourCircle` sweeps with `!(0)`, so PR 2 intentionally updates their mesh digests in `golden/mesh-digests.txt`.

---

## 4. Positional-Information Math Built-ins & Pure `fn` Helpers

### 4.1 Deterministic Built-ins (`Builtins.fs` + `Eval.fs`)

Add three 3-argument built-ins to `Builtins.Builtin` and `Builtins.byName`: `clamp`, `lerp`, and `smoothstep`. All three use strictly IEEE-754 `+ - * /` and comparisons (never platform `libm`), guaranteeing **bit-identical** results on Linux, Windows, and Windows Native AOT.

| Built-in | Arity | Exact definition & edge-case behavior |
|---|---|---|
| `clamp(x, lo, hi)` | 3 | If `Double.IsNaN lo \|\| Double.IsNaN hi \|\| lo > hi`: raise **`RP0209` (`DomainError`)**. Otherwise `if Double.IsNaN x then nan elif x < lo then lo elif x > hi then hi else x`. Handles `lo = hi` (returns a value numerically equal to `lo`, preserving IEEE `-0.0` when `x = -0.0` and `lo = hi = 0.0`) and `x = ±∞` (`clamp(+∞, 0, 1) = 1`, `clamp(-∞, 0, 1) = 0`) cleanly. |
| `lerp(a, b, t)` | 3 | C++20 `std::lerp` branchy IEEE-754 form with leading `NaN` guard:<br>• If `Double.IsNaN a \|\| Double.IsNaN b \|\| Double.IsNaN t`: `nan` (`RP0202`)<br>• Else if `(a <= 0.0 && b >= 0.0) \|\| (a >= 0.0 && b <= 0.0)`: `t * b + (1.0 - t) * a`<br>• Else if `t = 1.0 && Double.IsFinite a`: `b`<br>• Else: `let x = a + t * (b - a)` and `if (t > 1.0) = (b > a) then Math.Max(b, x) else Math.Min(b, x)` (uses `Math.Max`/`Math.Min` so `NaN` propagates rather than being swallowed).<br>For finite inputs, guarantees exact `lerp(a, b, 0) = a`, exact `lerp(a, b, 1) = b`, exact `lerp(a, a, t) = a`, monotonicity, no `(b - a)` overflow on opposite-sign huge values, and clean extrapolation for `t < 0` or `t > 1`. |
| `smoothstep(edge0, edge1, x)` | 3 | If `not (Double.IsFinite edge0 && Double.IsFinite edge1) \|\| edge0 >= edge1`: raise **`RP0209` (`DomainError`)** (immediately catches swapped-argument errors such as `smoothstep(x, 0, 1)`; descending ramps are written `1 - smoothstep(0, 1, x)`).<br>Otherwise:<br>• If `Double.IsNaN x`: `nan` (`RP0202`)<br>• If `x <= edge0`: `0.0`<br>• If `x >= edge1`: `1.0`<br>• Else (`edge0 < x < edge1`, `x` finite): compute `span = edge1 - edge0`; if `Double.IsFinite span` then `rawT = (x - edge0) / span` else `rawT = (0.5 * x - 0.5 * edge0) / (0.5 * edge1 - 0.5 * edge0)`; clamp `t` to `[0.0, 1.0]`; return `t * t * (3.0 - 2.0 * t)`. |

- `Builtins.fs` raises `exception DomainError of string` (formatted with `CultureInfo.InvariantCulture` string conversion—Native AOT safe, never `%g`/`%f`), which `Eval.fs` catches and re-raises as `EvalError(Codes.DomainError, msg)` so call sites (prelude `let`/`settings`/`axiom:` or production/interpretation rules) report the exact source location.

### 4.2 Pure, Non-Recursive `fn` Helpers

#### Syntax & grammar
- Add `"fn"` to `DeclKeyword` (fully reserved everywhere—cannot be a module name, `let` name, `fn` name, or parameter name).
- Prelude declaration (freely interleaved with `settings`, `let`, `include`, `ignore:`, `consider:`, `axiom:`; must appear before the first rule—`RP0113` otherwise):
  ```ebnf
  Fn = "fn" Ident "(" Ident { "," Ident } ")" "=" Expr ";" ;
  ```
- **At least one parameter is required by the grammar:** `fn k() = 1;` or `fn k = 1;` fails at parse time with **`RP0026` (`InvalidFn`)** suggesting `let` for named constants ("one spelling per meaning", keeping tunable constants cleanly visible as `let`s for BP.4 CMA-ES and BP.5 mutators).
- Formal parameters are `Ident` (not `Pattern`), so `_` and numeric literals are rejected at parse time (`RP0013` / `RP0026`).
- Update `Parser.statementAhead` to recognize `"fn" Name "("` so a missing `;` before a `fn` declaration reports `RP0002` (`MissingSemicolon`).

#### Source-order visibility & static non-recursion
- Mirrors `let` in [`language.md` §4.2](language.md#42-names-and-scope):
  - Inside `fn f(p1, …) = body;`, `body` sees its own formal parameters, all `let`s defined **earlier**, and all `fn`s defined **earlier**—never `f` itself and never later `let`s or `fn`s.
  - Because every `fn` can only reference strictly earlier `fn`s, the call graph is **statically a DAG** (strict topological order by source position). Direct and mutual recursion are impossible by construction:
    - Self-call inside `f`'s own body → `RP0127` (`FnUsedBeforeDefinition`): ``"`f` cannot call itself recursively"``.
    - Forward call to a later `g` → `RP0127` (`FnUsedBeforeDefinition`): ``"`g` is used before its definition (line N)"``.
  - Every prelude statement after `fn f(…)` (`let`, later `fn`, `settings`, `axiom:`) and every rule (`->`, `as`, `at`) can call `f(…)`.

#### Single-namespace rules ([`language.md` §4.2](language.md#42-names-and-scope))
- `fn` names occupy a dedicated role in the file's single namespace:
  - Duplicate `fn` name → `RP0124` (`DuplicateFn`).
  - Clash with any module name (or predefined turtle name or `include` surface), `let` constant, built-in function, or formal parameter (of any rule or `fn`) → `RP0101` (`NamespaceClash`).
  - Clash with a keyword or setting name → `RP0013` (`ReservedName`, at parse time).
- `fn` formal parameters share the local "formal parameter" role with rule head parameters:
  - Distinct within one `fn` → `RP0102` (`DuplicateParameter`).
  - Cannot clash with any module/turtle/`include`, `let`, `fn`, or built-in → `RP0101` (`NamespaceClash`).
  - May reuse the same local parameter name (e.g., `t`, `x`) across different `fn`s and rules—each `fn` and rule is its own local scope.
- Referencing a `fn` name without `(…)` as a value (including forward references checked against `ctx.AllFns`) → `RP0111` (`NotAValue`, matching built-ins).
- Calling a `fn` with the wrong argument count → `RP0107` (`WrongArity`, matching built-ins).
- `Checker.fs` checks `fn`-vs-`let` clashes in one direction only so `let k = 1; fn k(x) = x;` emits a single `RP0101` diagnostic.

#### Compilation, evaluation semantics & bounded execution
- **No AST inlining:** Each `fn` is compiled once in source order into `Model.Functions: CFn[]` (folding earlier `let`s to `CNum` and resolving earlier `fn` calls to `CUserCall(idx, args)`). This avoids exponential compile-time AST blowup and keeps `Ast.File` clean for BP.5.
- **Call-by-value (eager) evaluation:** `Eval.eval (fns: CFn[]) (args: float[]) (e: CExpr)` evaluates each argument of `CUserCall(idx, xs)` once left-to-right (using imperative `for` loops rather than closures so the stack `byref<int>` call counter stays zero-allocation) before evaluating `fns[idx].Body` with the evaluated argument array (so `k(1/0)` always reports `RP0201`, and `sq(heavy)` evaluates `heavy` once).
- **Deterministic DoS & stack-safety bounds (`Eval.fs`):**
  - Track `depth: int` (active user-`fn` frame depth: caller arguments evaluate at `depth`, and `fns[idx].Body` evaluates at `depth + 1`) and `calls: byref<int>` on the stack, checked **only** on `CUserCall` (zero overhead when a model uses no `fn`s):
    - `MaxFnCallDepth = 64`: active depth `<= 64` succeeds; `depth + 1 > 64` raises `RP0210` (guarantees zero `StackOverflowException` on Windows' 1 MB thread stack).
    - `MaxFnCallsPerExpr = 10_000`: up to `10_000` user-`fn` calls per top-level expression succeed; call `10_001` raises `RP0210` (stops exponential non-recursive DAGs such as `fn f1(x)=f0(x)+f0(x); … fn f30(x)=f29(x)+f29(x);` in microseconds in both `Pipeline.compile` and `Derivation`).
  - **Clean error attribution:** `try … with EvalError` wraps only the evaluation of `fns[idx].Body` (not caller argument evaluation, so `k(1/0)` never blames `k`) and tags only the innermost failing `fn` once (preserving the error code `RP0201`/`RP0202`/`RP0209`/`RP0210` without repeating 64-deep nested `"in fn ..."` prefixes).

### 4.3 Rationale for Deferring `curve` and `rand()`
- **`rand()` deferred:** `Eval.eval` is strictly pure, and the host supplies `--seed` *after* `Pipeline.compile` has already evaluated prelude `let`s, `settings`, and `axiom:`. Stateful `rand()` would break compile-time prelude evaluation, break `fn` referential transparency, and create order-dependent RNG traps across guards, short-circuit `&&`/`||`, and `as` rules. `weight` branches cover stochasticity cleanly for Model v1.
- **`curve` deferred:** Multi-knot piecewise-linear and $C^1$-smooth curves are already expressible in `fn` by nesting `lerp(..., y_i, clamp((t - x_{i-1}) / (x_i - x_{i-1}), 0, 1))` (or `smoothstep`). Revisit only if BP.4 authoring reveals a real gap.

---

## 5. Minimal Environmentally-Sensitive Turtle Queries (`?P` / `?H`)

Following Prusinkiewicz, James & Měch (1994), *"Synthetic Topiary"* (SIGGRAPH '94), RubberPlant adds two read-only 3D query modules:
- **`?P(x, y, z)`**: populated with the turtle's current 3D world position $\mathbf{P} = (P_x, P_y, P_z)$.
- **`?H(hx, hy, hz)`**: populated with the turtle's current 3D heading vector $\mathbf{H} = (H_x, H_y, H_z)$.

### 5.1 Lexing, Arity & Allowed Positions

- **Lexing (`Parser.fs`):** Reserve `?` as the query-module prefix in module mode (`Symbol` excludes `?`):
  - `?P` and `?H` (not immediately followed by a name character, so `?Pos` is not split into `?P` + `os`) lex as 2-character module names `"?P"` and `"?H"`.
  - Bare `?` or any unknown `?X` (`?L`, `?U`, `?p`, `?Pos`, …) fails immediately with **`RP0025` (`InvalidQuery`)**: *"unknown query module; supported queries are `?P` (position) and `?H` (heading)"*.
  - `LString.format` already round-trips `?P(x,y,z)` and `?H(hx,hy,hz)` cleanly (`Unicode.startsName "?P" = false`, `Unicode.endsName "?P" = true`).
  - Update the symbol-list test in `ParserTests.fs` to reflect `?` being reserved for queries.
- **Strict arity 3 everywhere:**
  - `?P` and `?H` always have arity 3 in `axiom:`, production heads/contexts/successors, `as` contexts, and `derive` output—matching Prusinkiewicz 1994, `lpfg` (`GetPos`/`GetHead`), [`language.md` §4.3](language.md#43-modules) (module identity = name + arity), and lossless `derive` → `axiom:` round-tripping.
  - Using `?P` or `?H` with any arity $\neq 3$ is a compile-time error (**`RP0125` `InvalidQueryArity`**).
  - In `axiom:` and production successors, authors emit dummy parameters such as `?P(0, 0, 0)` / `?H(0, 0, 0)`. Those argument expressions are still checked and evaluated (so errors like `?P(1/0, 0, 0)` are never silently hidden), and the query pass immediately overwrites the 3 values with `(P.X, P.Y, P.Z)` or `(H.X, H.Y, H.Z)`.
- **Allowed vs. forbidden positions:**

| Position | Allowed? | Diagnostic if forbidden |
|---|---|---|
| `axiom:` | Yes (arity 3) | `RP0125` if arity $\neq 3$ |
| `->` production head (left context, strict predecessor, right context) | Yes (arity 3) | `RP0125` if arity $\neq 3$ |
| `->` production successor | Yes (arity 3) | `RP0125` if arity $\neq 3$ |
| `ignore:` / `consider:` | Yes (name only: `?P`, `?H`) | — |
| `as` interpretation **left** context (`?P(_, y, _) < Leaf as …;`) | Yes (arity 3) | `RP0125` if arity $\neq 3$ |
| `as` interpretation **right** context (`A > ?P(_, y, _) as …;`) | **No** *(breaks left-to-right causality & idempotence)* | `RP0126` (`QueryNotAllowed`) |
| `as` strict predecessor (`?P(x, y, z) as …;`) | **No** | `RP0126` (`QueryNotAllowed`) |
| `as` successor (`A as ?P(0, 0, 0) F;`) | **No** | `RP0126` (`QueryNotAllowed`) |
| `include` surface name (`include ?P = "…";`) | **No** (`isInvalidIncludeName` checks `queryModuleNames`) | `RP0119` (`InvalidIncludeName`) |
| Timed `at` models (`settings { time = …; }` / `at` rules) | **No** (anywhere: `axiom:`, `at`, `as`, `ignore:`, `consider:`) | `RP0123` (`InvalidTimedModule`, short-circuiting the timed arity-1 check) |

### 5.2 Shared Lightweight Kinematics (`Turtle.fs`)

Expose a lightweight pure kinematic API in `Turtle.fs` (sharing the exact vector rotation and tropism helpers used by `Turtle.interpretWithSurfacesTrace` so there is one source of truth, while keeping the existing public `Turtle.turn` / `pitch` / `roll` / `rollToHorizontal` / `bend` wrappers on `Turtle.State` delegating to the same helpers):

```fsharp
[<Struct>]
type KinematicState =
    { P: Vec3
      H: Vec3
      L: Vec3
      U: Vec3 }
```

- Initial state: `P = (0, 0, 0)`, `H = (0, 1, 0)`, `L = (-1, 0, 0)`, `U = (0, 0, 1)`.
- Validates `settings.Tropism` (finite, non-zero) and `settings.Elasticity` (finite) up front (`RP0205`), matching `Turtle.interpretWithSurfacesTrace`.
- Only the 12 kinematic commands + brackets mutate `KinematicState`:
  - `F`, `f`, `G`: consume arg 0 (or `settings.Step`, must be finite → `RP0205`), advance `P' = P + d * H` (must be finite → `RP0205`), then apply `bend tHat settings.Elasticity`.
  - `+`, `-`, `&`, `^`, `\`, `/`: consume arg 0 (or `settings.Angle`, must be finite → `RP0205`), apply `turn` / `pitch` / `roll`.
  - `|`: `turn 180.0`; `$`: `rollToHorizontal`.
  - `[` / `]`: push / pop `KinematicState`.
- Non-kinematic commands (`!`, `'`, `{`, `}`, `.`, `%`, `StartGC`, `EndGC`, `Contour*`, `ScaleContour`, `ContourSides`, `~`, `?P`, `?H`, user modules) are no-ops: zero primitives allocated, no `Surface` meshes needed, no duplicate drawing warnings, and full compatibility with `rubberplant derive` (which has no `--max-primitives` flag).
- Normalize `-0.0` to `+0.0` on every coordinate written into `?P` / `?H` so `LString.format` and cross-platform digests stay clean.

### 5.3 Interleaved Derivation Semantics (`Derivation.fs`)

#### Zero-overhead fast path
- `Checker.fs` computes `Model.HasQueries = true` iff `"?P"` or `"?H"` appears in `axiom:` or any `->` production successor.
- When `model.HasQueries = false`, `Derivation.deriveStepsWith` and `Derivation.deriveWithTrace` run the exact existing loop with **zero** extra passes, allocations, or overhead.

#### Stage `0 .. n` invariant (when `model.HasQueries = true`)
At every stage $k \in \{0, 1, \dots, n\}$, the derived string $S_k$ has every `?P` and `?H` populated to the exact turtle `(P, H)` at that position:
1. **Stage 0 (axiom):** If `hasQuery axiom`, run `S_0 = populateQueries(axiom)` (stage `"query pass (the axiom)"`) before step 1—and in `Derivation.deriveStepsWith`, populate `current = S_0` *before* initializing `steps = ResizeArray [ current ]`. If `axiom` contains no `?P`/`?H`, Stage 0 is skipped (matching Stage `k`'s `hasQueryOut` guard). This ensures step 1 sees true axiom positions, `derivations = 0` prints populated queries, and step composition $D(D(\omega, k), m) = D(\omega, k + m)$ holds.
2. **Stage $k \in \{1 \dots n\}$:**
   - Run the normal parallel `rewrite` pass on $S_{k-1}$, also tracking `hasQueryOut: bool` in O(1) as symbols are emitted.
   - If `anyChanged && hasQueryOut`, run `S_k = populateQueries(rewritten)` (stage `"query pass (derivation step k)"`); otherwise `S_k = rewritten`.
     - Skipping when `not anyChanged` is mathematically exact because `as` right contexts cannot reference `?P`/`?H` (`RP0126`), making `populateQueries` strictly causal, pure, deterministic, and unconditionally idempotent (`populateQueries(populateQueries(s)) = populateQueries(s)`), and $S_{k-1}$ was already populated.
     - Skipping when `not hasQueryOut` avoids wasted turtle passes after all query modules have been pruned.
3. **`FixedPointReached`:** Evaluated at `step = derivations` as `not anyChanged || lstringEqual current next` *after* `populateQueries`, so rewritten query modules that land at unchanged positions still reach fixed point accurately.
4. **Final drawing (`Pipeline.runWith`):** `Derivation.interpretWith` runs once on $S_n$ (so `as` left contexts like `?P(_, y, _) < Leaf as …;` read final stage-$n$ positions/headings), and `Turtle.interpretWithSurfacesTrace` ignores `?P`/`?H` cleanly.

#### On-the-fly `as` interpretation inside `populateQueries`
- If `model.Interpretations.IsEmpty`: walk `str` directly in a single pass, updating `out[i]` in place on `?P` / `?H` (no `matchBrackets`, no rule lookup).
- If `not model.Interpretations.IsEmpty`:
  - Precompute `interpIndex = buildIndex model.Interpretations` once before the `1 .. derivations` loop.
  - Copy `out = Array.copy str` and compute `partner = matchBrackets out`.
  - Walk `i = 0 .. str.Length - 1` left-to-right:
    - On `?P` / `?H`, write the current `(k.P)` / `(k.H)` into `out[i]` (immediately visible to subsequent `as` left contexts; right contexts cannot reference `?P`/`?H` by `RP0126`).
    - On any other `Mod(name, args)`, if an `as` rule in `interpIndex` matches at index `i` (with `out` as subject), wrap guard and successor evaluation in `try … with Eval.EvalError(code, msg)` → `RewriteError` at `Some rule.Pos` (matching `Derivation.rewrite`), and step `KinematicState` / stack across the matched successor without mutating `out`; otherwise step directly on `str[i]`.
  - Count the **post-`as` virtual drawing-string length** (`succ.Length` when an `as` rule fires, `1` for any unrewritten symbol / bracket / cut / query) against `limits.MaxModules`, raising `RP0206` (`ModuleLimitExceeded` in `stage`) if exceeded—matching `Derivation.interpretWith`'s exact symbol boundary so an exploding `as` rule cannot bypass budgets and valid models at `MaxModules` never fail spuriously.

#### Interaction with `%` cuts and CLI overrides
- **`%` cuts:** The query turtle ignores `%` (matching `Turtle.fs`), and `%` executes on the next derivation step ([`language.md` §4.4](language.md#cutting-branches-v02)). Idioms such as `?P(x, y, z) : when !in_crown(x, y, z) -> %;` work naturally.
- **CLI overrides:** `Cli` applies `--angle`, `--step`, `--tropism`, `--elasticity` to `model.Settings` before derivation, so overrides automatically affect the query pass in `derive`, `stats`, `render`, `batch`, and `RubberPlant.Viewer`.

### 5.4 Worked `.rp` Patterns Unlocked by BP.3.5

**Pinched berry / fruit with `fn` profile:**
```
settings { derivations = 10; width_scale = 1; }
let segs = 10;
fn berry_w(t) = 0.75 * sin(180 * clamp(t, 0, 1)) * lerp(1.15, 0.85, smoothstep(0.2, 0.85, t));

axiom: '(4) ContourSides(14) ContourCircle !(0) StartGC B(0);
B(k) :
  when k < segs - 1 -> !(berry_w((k + 1) / segs)) F(0.12) B(k + 1)
  else              -> !(0) F(0.10) EndGC;
```

**Ground-aware weeping branch (`?P` + `?H`):**
```
settings { derivations = 16; tropism = (0, -1, 0); elasticity = 0.25; }
axiom: !(0.4) F(3) [ &(50) ?P(0, 0, 0) ?H(0, 0, 0) W(0.4, 0.12) ];

?P(_, y, _) ?H(_, hy, _) < W(l, w) :
  when y <= 0.35 && hy < 0 -> empty
  else                     -> !(w) F(l) ?P(0, 0, 0) ?H(0, 0, 0) W(l * 0.96, w * 0.96);
?P(_, _, _) -> empty;
?H(_, _, _) -> empty;
```

**Crown-enveloped tree (`fn` + `?P`):**
```
let cy = 5.0;
let rx = 2.8;
let ry = 3.2;
fn in_crown(x, y, z) = (x / rx)^2 + ((y - cy) / ry)^2 + (z / rx)^2 <= 1;

?P(x, y, z) < Bud(l, w) :
  when !in_crown(x, y, z) -> empty
  else -> !(w) F(l) [ &(38) ?P(0, 0, 0) Bud(l * 0.78, w * 0.72) ] /(137.5) ?P(0, 0, 0) Bud(l * 0.86, w * 0.80);
?P(_, _, _) -> empty;
```

---

## 6. Testing, Verification & 3-PR Implementation Plan

### 6.1 Verification Matrix

- **Core unit tests (`RubberPlant.Core.Tests`):**
  - `Builtins`: `clamp`, `lerp`, `smoothstep` exactness, monotonicity, endpoint preservation (`lerp(1, 1e-17, 1) = 1e-17`, `lerp(0.3, 0.3, 0.1) = 0.3`), extrapolation, `±1e308` overflow safety, subnormals, `±∞` inputs (including symmetric `lerp(±∞, b, 1) = NaN`), `NaN` propagation (including `lerp(NaN, 2, 1)`), and `RP0209` domain errors (`lo > hi`, `edge0 >= edge1`, infinite edges).
  - `Parser` / `Checker` / `Eval` (`fn`): valid prelude interleaving, `>= 1` param enforcement (`RP0026`), missing `;` recovery before `fn` (`RP0002`), source-order visibility, self-recursion and forward reference (`RP0127`), duplicate `fn` (`RP0124`), single-namespace clashes (`RP0101` with modules, turtle, `include`, `let`, built-ins, rule params, `fn` params — single diagnostic on `let`/`fn` clash), local parameter reuse across different `fn`s and rules, wrong arity (`RP0107`), bare `fn` value including forward bare `fn` (`RP0111`), declaration after rules (`RP0113`), call-by-value error evaluation (`k(1/0)` without blaming `k`), innermost-only `fn` error tagging, exponential DAG DoS (`f30` → `RP0210` in milliseconds in both `compile` and `derive`), and deep chain depth guard (`depth = 64` succeeds, `depth = 65` → `RP0210`, no stack overflow).
  - `Parser` / `Checker` / `Derivation` (`?P` / `?H`): lexing `?P`/`?H`, rejecting bare `?`/`?L`/`?U`/`?Pos` (`RP0025`), `LString.format` round-tripping, strict arity 3 (`RP0125`), rejecting `as` strict predecessor, `as` right context, and `as` successor (`RP0126`), `include ?P` (`RP0119`), timed `at` rejection across `axiom:`, `at`, `as`, and `ignore:`/`consider:` (`RP0123`), stage `0` axiom population (`derivations = 0`, `deriveStepsWith` index 0, and query-free axiom skip), step-composition invariant $D(D(\omega, k), m) = D(\omega, k + m)$, query-pass idempotence, `FixedPointReached`, `ignore:`/`consider:` interactions, `%` cuts triggered by `?P`/`?H`, on-the-fly `as` rules (including `as` left context reading `?P`, `EvalError` attribution inside `as`, and exact virtual-length `MaxModules` `RP0206` parity with `interpretWith`), tropism/CLI override parity with `Turtle.interpret`, `-0.0` normalization, non-finite position overflow (`RP0205`), and zero-overhead fast path (`HasQueries = false`).
- **Backends tests (`RubberPlant.Backends.Tests`):**
  - `SweptMesh`: pinched-both-ends closed `Circle` (watertight vertex/triangle count, $V - E + F = 2$, exact `-T` / `+T` smooth axial pole normals on straight, curved, and elliptical sweeps), tiny `~1e-100` cap scale-safe normal handling, partial-cap fallback, interior hourglass two-sided pinch (no normal cancellation), consecutive `!(0)` multi-lobe sweep with angled zero-width gap, `ScaleContour(1, 0)` flat circular slit guard, mid-sweep color switch, linear-time 5000-section test, and Khronos `gltf-validator` on all new `.gltf`/`.glb` outputs.
- **Examples & CI parity:**
  - PR 2 adds 2–3 fruit/berry/bud/pod examples in `examples/` showcasing `fn` + `clamp`/`lerp`/`smoothstep` + pinched `!(0)` closed `Circle` sweeps; updates `golden/mesh-digests.txt` (including intentional pole-weld updates for `organ-fern-pinna` and `organ-petiole-leaf`), SVG goldens, and `golden/stats-digests.txt`.
  - PR 3 adds 3 `?P`/`?H` examples in `examples/`: a **root system** (below `y = 0`, depth-modulated branching), a **ground-aware weeping tree** (stopping above `y = 0` via `?P`/`?H`), and a **crown-enveloped tree** (pruned to an explicit 3D envelope via `fn` + `?P`); updates goldens, passes Khronos `gltf-validator`, and passes Windows Native AOT build + golden verification.

### 6.2 3-PR Implementation Sequence

| PR | Branch | Scope | Dependencies |
|---|---|---|---|
| **PR 1** | `joce/bp3.5-spec` | Author `docs/bp3.5-language-polish.md` and update `docs/language.md`, `docs/backends.md`, `docs/README.md`. | — |
| **PR 2** | `joce/bp3.5-math-fn-pinched` | `clamp`/`lerp`/`smoothstep` (`Builtins.fs`, `Eval.fs`, `RP0209`); pure non-recursive `fn` (`Ast.fs`, `Parser.fs`, `Model.fs`, `Checker.fs`, `Eval.fs`, `RP0026`/`RP0124`/`RP0127`/`RP0210`); `SweptMesh.fs` one-sided collapsed-pole welding; unit & mesh tests; 2–3 fruit/berry/bud/pod examples + goldens + glTF Validator + Native AOT check. | PR 1 |
| **PR 3** | `joce/bp3.5-queries` | `?P`/`?H` lexing & static checks (`Parser.fs`, `Model.fs`, `Checker.fs`, `RP0025`/`RP0125`/`RP0126`); move `Turtle.fs` before `Derivation.fs` and expose shared `KinematicState`; `Derivation.fs` interleaved stage `0..n` query pass (`HasQueries` fast path, on-the-fly `as`, `MaxModules` budget); unit & CLI tests; 3 examples (root system, ground-aware weeping tree, crown-enveloped tree) + goldens + glTF Validator + Native AOT check. | PR 2 |
