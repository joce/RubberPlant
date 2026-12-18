# RubberPlant (`.rp`) Language Digest

A `.rp` file has a **prelude** first, then **rules**. Newlines are ordinary whitespace; every statement and rule ends with `;` (only `settings { ... }` ends with `}`).

## 1. Critical Traps (Avoid These)
- **Comments:** Nested `(* ... *)` ONLY. **Never** `//` (`/` rolls right twice!) or `#` / `` ` `` (syntax errors).
- **Maximal munch:** Adjacent letters/digits/`_` form ONE name. `FF` is undefined; write `F F` for two segments. Symbols `+ - & ^ \ / | { } ! ' ~ $ .` are 1 char each. `[` `]` and `%` are structural.
- **Flat reserved namespace (no shadowing, case-sensitive):** Each name has one role. Keywords (`settings`, `let`, `fn`, `include`, `ignore`, `consider`, `axiom`, `module`, `as`, `when`, `else`, `weight`, `at`, `empty`), setting names (`derivations`, `angle`, `step`, `width`, `taper`, `tropism`, `elasticity`, `time`, `width_scale`), built-ins, module/turtle/`include` names, `let`, `fn`, and params **cannot collide**.
- **Strict source order:** All prelude items (`settings`, `let`, `fn`, `include`, `ignore:`/`consider:`, `axiom:`) precede the first rule and see ONLY earlier `let`/`fn`. `fn` takes >= 1 param and is **non-recursive** (use `let` for 0-arg constants).
- **Empty string:** Always write `empty` (`A -> empty;`), never `A -> ;` or `A -> B empty;`.
- **Operators & units:** Use `==`, `!=`, `&&`, `||`, `!` (never `=`, `&`, `|`). `^` is right-associative power (`-2^2 = -4`). All trig is in **degrees**.

## 2. Prelude & Rules
- `settings { derivations = 6; angle = 25; step = 1; width = 1; taper = 30; tropism = (0, -1, 0); elasticity = 0; }` (all optional; `width_scale = 1;` fixes mesh width; `time = t;` is for `at` models only, mutually exclusive with `derivations`/`->`).
- `let k = expr;` (scalar constant; vectors only exist in `tropism = (x, y, z);`).
- `fn name(p1, p2) = expr;` (pure non-recursive helper, >= 1 param).
- `include Name = "surfaces/<file>.s";` (loads a `.s` Bézier surface; instantiated via `~Name`).
- `ignore: A B;` or `consider: A B;` (at most one, non-empty, never both; skips/keeps modules in context matching).
- `axiom: <actual_string>;` (exactly one).
- **Productions (`->`):** Parallel rewrite every step: `Head -> succ;`, guarded `Head : when cond -> s1 else -> s2;`, stochastic `Head : weight 1 -> s1 weight 2 -> s2;` or `when c weight w -> s1 ... else -> sN;` (`else` only when every `weight` branch has `when`; weights >= 0, >= 1 positive).
- **Interpretations (`as`):** Single-pass homomorphism before drawing (never iterated; no `weight`/`%`): `Head as succ;` or `Head : when c as s1 else as s2;`.
- **Heads & Contexts:** `[ Left < ] Strict [ > Right ]`. Patterns: `ident`, `[ - ] number`, or `_`. Module identity = **name + arity**. Context rules match before context-free; `Left` has no `[ ]`; `*` matches 1 non-ignored module.
- **Cut `%`:** Only in `axiom:` or `->` successors; drops `%` and the rest of its branch next step.

## 3. Expressions & Built-ins (64-bit floats, non-zero = true)
- Math: `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2(y, x)`, `sqrt`, `exp`, `log`, `abs`, `floor`, `ceil`, `round`, `min(a, b)`, `max(a, b)`.
- Interpolation (`RP0209` on invalid bounds): `clamp(x, lo, hi)` (`lo <= hi`), `lerp(a, b, t)`, `smoothstep(edge0, edge1, x)` (`edge0 < edge1`, finite).
- Budgets: stay well below `200,000` modules and `100,000` primitives, avoid unreachable or mistyped rules, and keep geometry finite and non-empty.

## 4. 3D Turtle, Colors, Polygons, GCs, Surfaces & Queries
- **Frame (`+Y` up):** Start `P=(0,0,0)`, `H=(0,1,0)`, `L=(-1,0,0)`, `U=(0,0,1)`.
- **Moves:** `F` / `F(d)` draw+move (+polygon vertex), `f` / `f(d)` move (+polygon vertex), `G` / `G(d)` draw+move (NO polygon vertex), `.` record vertex inside `{ ... }`.
- **Turns (deg):** `+`/`-` yaw left/right, `&`/`^` pitch down/up, `\`/`/` roll left/right, `|` turn 180, `$` roll to horizontal (`L` horizontal, `U` up), `[`/`]` push/pop state. Break `TOP`-view wheel symmetry with golden-angle (`137.508`) + sinusoidal wobble jitter.
- **Width & Color:** `!(w)` sets width >= 0; bare `!` multiplies by `1 - taper/100`. **Warning:** non-GC `!(0) F(1)` draws zero triangles! `'(i)` sets palette color `0..7` (`0` black, `1` green, `2` brown, `3` yellow, `4` red, `5` blue, `6` purple, `7` orange); bare `'` increments.
- **Polygons:** `{ . ... }` (`{` starts empty; record vertices with `.`, `F`, `f`). Balance `{` and `}` (`RP0303`).
- **Generalized Cylinders (GCs):** Balance `StartGC`...`EndGC` at the same bracket depth (`RP0305`); to branch off a swept trunk, place `[ StartGC ... EndGC ]` beside a lockstep `f(...)` skeleton. Contours: `ContourCircle`, `ContourFlat`, `ContourCup(depth)`, `ContourV(depth)`, `ScaleContour(sL, sU)`, `ContourSides(n>=3)`. Pinched `!(0)` closed `ContourCircle` makes watertight fruits/buds.
- **Surfaces:** `include Leaf = "surfaces/leaf.s";` then `~Leaf`, `~Leaf(s)`, `~Leaf(sx, sy)`, or `~Leaf(sx, sy, sz)`. Available in `examples/surfaces/`: `leaf.s`, `petal.s`, `petal-cup.s`, `flower5.s`, `bud.s`, `bract.s`, `floret.s`, `disk.s`, `crocus.s`, `lilac.s`, `sphere.s`.
- **Queries (`?P`, `?H`):** `?P(x, y, z)` (position) and `?H(hx, hy, hz)` (heading) MUST have arity **3**; emit dummy `(0, 0, 0)` in `axiom:` and `->` successors. Only `?P` and `?H` exist. Forbidden as `as` strict predecessor/right context/successor, `include` name, or in `at` models (`as` left context like `?P(_, y, _) < Leaf as ...;` IS allowed). Erase finished queries with `?P(_, _, _) -> empty;`.

## 5. Output & Edit Contract
- Brief reasoning (optional), then **one** fenced ```` ```rp ```` block with the **complete** `.rp` file (never diffs).
- **Surgical edits:** Edit existing `let` constants and rules in place; preserve species architecture, grounding, and primitive scale unless asked to add/replace organs.
- **Critique turns ONLY:** Cross-check printed stats (`height`, `crown_width`, `aspect_ratio`, `bbox.min[1]`, `width_max`, counts/ratios) against every numeric requirement. If satisfied, emit no code block and end with `<ACCEPT/>` alone on the final line.
