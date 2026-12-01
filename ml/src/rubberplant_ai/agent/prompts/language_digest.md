# RubberPlant (`.rp`) Language Digest

A `.rp` file has a **prelude** first, then **rules**. Newlines are ordinary whitespace; every statement and rule ends with `;` (only `settings { ... }` ends with `}`).

## 1. Critical Traps (Avoid These)
- **Comments:** Nested `(* ... *)` ONLY. **Never** `//` (`/` is roll-right, so `//` rolls twice!) and **never** `#` or `` ` `` (syntax errors).
- **Maximal munch:** Adjacent letters/digits/`_` form ONE name. `FF` is one undefined module; write `F F` for two segments. Symbols `+ - & ^ \ / | { } ! ' ~ $ .` are 1 char each (no spaces needed). `[` `]` and `%` are structural.
- **Flat reserved namespace (no shadowing, case-sensitive):** A name has strictly one role in the file. Keywords (`settings`, `let`, `fn`, `include`, `ignore`, `consider`, `axiom`, `module`, `as`, `when`, `else`, `weight`, `at`, `empty`), setting names (`derivations`, `angle`, `step`, `width`, `taper`, `tropism`, `elasticity`, `time`, `width_scale`), built-ins, module/turtle/`include` names, `let`, `fn`, and formal parameters **cannot collide** (e.g. never name a module `angle`, `step`, `min`, or a `let` `F`).
- **Strict source order:** All prelude items (`settings`, `let`, `fn`, `include`, `ignore:`/`consider:`, `axiom:`) MUST come before the first rule. `let`, `fn`, `settings`, and `axiom:` see ONLY earlier `let` and `fn` declarations. `fn` requires >= 1 parameter and is **non-recursive** (use `let` for 0-arg constants).
- **Empty string:** Always write `empty` (`A -> empty;`), never `A -> ;` or `A -> B empty;`.
- **Operators & units:** Use `==`, `!=`, `&&`, `||`, `!` (never `=`, `&`, `|`). `^` is right-associative power (`-2^2 = -4`). All trig is in **degrees**.

## 2. Prelude & Rules
- `settings { derivations = 6; angle = 25; step = 1; width = 1; taper = 30; tropism = (0, -1, 0); elasticity = 0; }` (all optional; add `width_scale = 1;` to fix mesh width or omit for auto; `time = t;` is for timed `at` models only, mutually exclusive with `derivations` and `->`).
- `let k = expr;` (numeric constant; vectors only exist as `tropism = (x, y, z);`).
- `fn name(p1, p2) = expr;` (pure non-recursive helper, >= 1 param).
- `include Name = "surfaces/<file>.s";` (loads a `.s` Bézier surface; instantiated via `~Name`).
- `ignore: A B;` or `consider: A B;` (at most one, non-empty, never both; skips/keeps modules in context matching).
- `axiom: <actual_string>;` (exactly one).
- **Productions (`->`):** Parallel rewrite every step.
  - Simple: `Head -> succ;`
  - Guarded: `Head : when cond -> succ1 else -> succ2;` (`else` optional, must be last; if all guards false and no `else`, falls through to later rule or stays unchanged).
  - Stochastic: `Head : weight 1 -> s1 weight 2 -> s2;` or `when c weight w -> s1 ... else -> sN;` (`else` allowed ONLY when every `weight` branch has `when`; weights >= 0, >= 1 positive).
- **Interpretations (`as`):** Single-pass homomorphism before drawing (never iterated, never feeds back into derivation; no `weight`, no `%`). Supports `Head as succ;` and `Head : when c as s1 else as s2;`.
- **Heads & Contexts:** `[ Left < ] Strict [ > Right ]`. Patterns in heads: `ident`, literal `[ - ] number`, or `_` (wildcard). Module identity = **name + arity** (`A`, `A(1)`, `A(1,2)` are distinct). Context rules match before context-free rules; `Left` has no `[ ]`; `*` matches 1 non-ignored module.
- **Cut `%`:** Only in `axiom:` or `->` successors; drops `%` and the rest of its branch on the *next* derivation step.

## 3. Expressions & Built-ins (64-bit floats, non-zero = true)
- Math: `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `atan2(y, x)`, `sqrt`, `exp`, `log`, `abs`, `floor`, `ceil`, `round`, `min(a, b)`, `max(a, b)`.
- Interpolation (`RP0209` on invalid bounds): `clamp(x, lo, hi)` (`lo <= hi`), `lerp(a, b, t)`, `smoothstep(edge0, edge1, x)` (`edge0 < edge1`, finite).
- Budgets: stay well below `200,000` modules and `100,000` primitives, avoid unreachable or mistyped rules, and keep geometry finite and non-empty.

## 4. 3D Turtle, Colors, Polygons, GCs, Surfaces & Queries
- **Frame (`+Y` up):** Start `P=(0,0,0)`, `H=(0,1,0)`, `L=(-1,0,0)`, `U=(0,0,1)`.
- **Moves:** `F` / `F(d)` draw+move (+polygon vertex), `f` / `f(d)` move (+polygon vertex), `G` / `G(d)` draw+move (NO polygon vertex), `.` record vertex inside `{ ... }`.
- **Turns (deg):** `+`/`-` yaw left/right, `&`/`^` pitch down/up, `\`/`/` roll left/right, `|` turn 180, `$` roll to horizontal (`L` horizontal, `U` up), `[`/`]` push/pop state.
- **Width & Color:** `!(w)` sets width >= 0; bare `!` multiplies by `1 - taper/100`. **Warning:** non-GC `!(0) F(1)` draws zero triangles! `'(i)` sets palette color `0..7` (`0` black, `1` green, `2` brown, `3` yellow, `4` red, `5` blue, `6` purple, `7` orange); bare `'` increments.
- **Polygons:** `{ . ... }` (`{` starts empty; record vertices with `.`, `F`, `f`). Balance `{` and `}` (`RP0303`).
- **Generalized Cylinders (GCs):** `StartGC` ... `EndGC` (must balance, else `RP0305`). Contours: `ContourCircle`, `ContourFlat`, `ContourCup(depth)`, `ContourV(depth)`, `ScaleContour(sL, sU)`, `ContourSides(n>=3)`. Pinched `!(0)` at start/end of closed `ContourCircle` creates watertight fruits/berries/buds.
- **Surfaces:** `include Leaf = "surfaces/leaf.s";` then `~Leaf`, `~Leaf(s)`, `~Leaf(sx, sy)`, or `~Leaf(sx, sy, sz)`. Available in `examples/surfaces/`: `leaf.s`, `petal.s`, `petal-cup.s`, `flower5.s`, `bud.s`, `bract.s`, `floret.s`, `disk.s`, `crocus.s`, `lilac.s`, `sphere.s`.
- **Queries (`?P`, `?H`):** `?P(x, y, z)` (world position) and `?H(hx, hy, hz)` (heading) MUST have arity **3** everywhere; emit dummy `(0, 0, 0)` in `axiom:` and `->` successors. Only `?P` and `?H` exist. Forbidden as `as` strict predecessor, `as` right context, `as` successor, `include` name, or in timed `at` models (`as` left context like `?P(_, y, _) < Leaf as ...;` IS allowed). Erase finished queries with `?P(_, _, _) -> empty;`.

## 5. Output Contract
- Give optional brief reasoning, then **one** fenced ```` ```rp ```` block containing the **complete** `.rp` file (never diffs).
- On **Critique** turns ONLY, if the current model satisfies the task with no issues, output no code block and end with `<ACCEPT/>` alone on the final line.
