# RubberPlant L-system language

Status: **v1.0-P1, implemented** (`v0.1` covers ABOP Ch 1 §1.1–§1.10; `v0.2` adds Ch 2–3; `v0.3` adds Ch 4–6 & Ch 8 L-systems in [`v0.3-organs-animation.md`](v0.3-organs-animation.md); `BP.3.5` adds positional built-ins, `fn` helpers, pinched-end pole welding, and `?P`/`?H` queries in [`bp3.5-language-polish.md`](bp3.5-language-polish.md); **`v1.0-P1`** adds unified `{ ... }` pure scripting, `Vec3`/named `record`/`let mut`/`module` zero-boxing flat lowering, full `fdlibm` determinism + stateless noise + production-only `rand`/`randn`, monotone PCHIP `curve` & custom 2D Catmull-Rom `contour`/`ContourBlend`, and `group`/`<<`/`>>`/`for_children`/`schedule` Fast Information Transfer in [`v1.0-p1-spec.md`](v1.0-p1-spec.md)). Geometry and output backends are specified in [`backends.md`](backends.md).

Source of truth for semantics: *The Algorithmic Beauty of Plants* (Prusinkiewicz & Lindenmayer, 1990), "ABOP" below. Section refs like §1.8 point there.

---

## 1. Overview

A RubberPlant file (`.rp`) describes one L-system:

- a **prelude** of declarations, in any order:
  - `settings { … }`: derivation count, angle, step, … (optional, at most one)
  - `let name = expr;`: named constants (`float`, `Vec3`, or `record`; any number)
  - `fn name(p1, …) = expr;` / `fn name(p1: Type, …) { … }` **(BP.3.5 / v1.0-P1)**: pure, non-recursive expression or block helpers (any number, $\ge 1$ parameter)
  - `record Name { field: Type; … }` **(v1.0-P1)**: flat immutable value-type records (any number)
  - `module Name(Type, …);` **(v1.0-P1)**: optional single-signature typed module declarations (any number)
  - `curve name = [ (x, y), … ];` **(v1.0-P1)**: monotone 1D Fritsch-Carlson PCHIP curves (any number)
  - `contour name = closed|open [ (x, y), … ];` **(v1.0-P1)**: custom 2D centripetal Catmull-Rom cross-section contours (any number)
  - `schedule { … }` **(v1.0-P1)**: declarative multi-pass execution order (`init`, `repeat derivations`, `finalize`; optional, at most one)
  - `include Name = "path.s";` **(v0.3)**: predefined bicubic Bézier surface assets (any number)
  - `ignore: …;`: modules skipped during context matching (optional, at most one)
  - `consider: …;` **(v0.2)**: the only modules seen during context matching (optional, at most one; not with `ignore:`)
  - `axiom: …;`: the starting string (exactly one)
- **productions & groups**: rewrite rules (unscheduled parallel top-level `->` / `at` rules, or named `group name [forward|backward] { … }` blocks driven by `schedule`)
- **interpretation rules**: top-level `as` / `as do { … }` rewrite rules applied once before drawing; they never change the derived string

The prelude comes first and the rules/groups come last. Every simple statement and module-string rule ends with `;`, while `{ … }` blocks (`settings`, `record`, `schedule`, `group`, block `fn`, `-> do { … }`, `as do { … }`, `if`, `else`, `for`, `for_children`, `produce_branch`) never end with `;`. Newlines are ordinary whitespace, so layout is free.

Example (ABOP Fig 1.6, quadratic Koch island):

```
(* Quadratic Koch island *)
settings {
  derivations = 3;
  angle = 90;
}

axiom: F-F-F-F;
F -> F-F+F+F F-F-F+F;          (* book: F-F+F+FF-F-F+F *)
```

Example (ABOP Fig 1.26, plant with flowers; the book's undefined `‘` symbol is omitted):

```
settings { derivations = 5; angle = 18; }

axiom: plant;
plant     -> internode + [ plant + flower ] - - //
             [ - - leaf ] internode [ + + leaf ] -
             [ plant flower ] + + plant flower;
internode -> F seg [ // & & leaf ] [ // ^ ^ leaf ] F seg;
seg       -> seg F seg;
leaf      -> [ ' { +f-f f-f+ | +f-f f-f } ];
flower    -> [ & & & pedicel / wedge //// wedge ////
             wedge //// wedge //// wedge ];
pedicel   -> F F;
wedge     -> [ ^F ] [ { & & & & -f+f | -f+f } ];
```

---

## 2. Lexical structure

### 2.1 Source text

- UTF-8. Line endings `\n` or `\r\n`.
- **Comments**: block comments only, F#/OCaml style: `(* … *)`. They can span lines and **nest**, so commenting out a block that already contains comments works. An unterminated comment is an error that points at its opening `(*`.
- There are no end-of-line comments. (`//` couldn't work anyway: `/` is the roll symbol and `//` is common.)
- `(*` can't start anything valid in module or expression mode (`(` followed by a binary `*`), so the comment opener is unambiguous everywhere.

### 2.2 Statements and rules

A file is a **prelude** (declarations) followed by **rules**. Both are terminated explicitly, never by newlines: newlines are ordinary whitespace everywhere, so layout is free.

**Prelude statements**, in any order and freely interleaved:

| Statement | Form | Count |
|---|---|---|
| settings | `settings { key = expr; … }` | at most one (optional) |
| constant | `let name = expr;` | any number |
| helper function **(BP.3.5 / v1.0-P1)** | `fn name(p1[: T], …) = expr;` or `fn name(p1[: T], …) { … }` | any number ($\ge 1$ parameter) |
| record type **(v1.0-P1)** | `record Name { field: Type; … }` | any number (non-empty) |
| typed module **(v1.0-P1)** | `module Name(Type, …);` | any number ($\ge 1$ parameter) |
| 1D PCHIP curve **(v1.0-P1)** | `curve name = [ (x, y), … ];` | any number ($\ge 2$ knots) |
| 2D contour **(v1.0-P1)** | `contour name = closed\|open [ (x, y), … ];` | any number ($\ge 2$ open / $\ge 3$ closed) |
| pass schedule **(v1.0-P1)** | `schedule { [init { … }] repeat derivations { … } [finalize { … }] }` | at most one (optional) |
| surface include **(v0.3)** | `include Name = "path.s";` | any number |
| ignore list | `ignore: modules;` | at most one (optional), non-empty |
| consider list **(v0.2)** | `consider: modules;` | at most one (optional), non-empty; not together with `ignore:` |
| axiom | `axiom: modules;` | exactly one |

- `=` introduces an **expression**, pair list (`curve`/`contour`), or quoted path (`include`); `:` introduces a **module string** (or field/parameter type annotation).
- Simple declarations (`let`, expression `fn`, `module`, `curve`, `contour`, `include`, `ignore:`, `consider:`, `axiom:`) end with `;`. Block declarations (`settings`, `record`, `schedule`, block `fn`) end with `}`, never `;`.
- Grouping is a style choice, not a rule. By convention `axiom:` is the last item of the prelude, just before the rules or `group` blocks.
- Source-order visibility applies across the prelude: `let`, `fn`, `record`, `module`, `curve`, and `contour` can only reference declarations defined earlier in the prelude (§4.2).
- **The prelude must come before every rule and `group`.** A prelude statement after the first rule or `group` is an error ("declaration after rules").

**Rules and groups** (productions, named groups, and interpretation rules):
- Module-string and `:`-branched rules end with `;`; `-> do { … }`, `as do { … }`, and `group name { … }` end with `}`, never `;`.
- Newlines are ordinary whitespace inside rules and blocks. Layout is free: wrap long successors anywhere, align columns, or put several statements on one line.
- `->` and the rule keywords (`as`, `when`, `else`, `weight`) can't appear inside a successor. A missing `;` is therefore always detected and reported as "missing `;`?".
- `#` is a reserved character with no meaning anywhere, so it is an error (§2.4).

### 2.3 Lexer modes

Tokenization depends on position, so the lexer switches cleanly between module, expression, and **(v1.0-P1)** statement/block modes.

| Mode | Where | Unit |
|---|---|---|
| **module mode** | after `axiom:` / `ignore:` / `consider:`, after `produce`, rule heads/contexts/successors, `for_children` arm patterns | names, symbols, brackets, `%`, `?P`/`?H` |
| **expression mode** | module `( … )`, guards, weights, `let`/`fn`/`curve`/`contour`/`settings` values, `if`/`for`/`return`/`LValue <op>=` expressions | numbers, identifiers, field access, operators |
| **statement mode** **(v1.0-P1)** | inside `-> do { … }`, `as do { … }`, `fn (…) { … }`, `if`/`else`/`for`/`produce_branch`/`for_children` arm `{ … }` | statements (`let [mut]`, assignments, `if`, `for`, `for_children`, `produce`, `produce_branch`, `return`, `break`, `continue`) |

Mode switches:
- module mode → expression mode: `(` after a module name (trivia may come between: `F (1)` is `F(1)`), `when`, `weight`, the `=` of `let`, expression `fn`, `curve`, `contour`, or settings entries.
- expression mode → module mode: the matching `)` of a module's parameter list, or the `->` / `as` / `weight` that ends a guard or weight.
- `axiom`, `ignore` and `consider` switch to module mode at their `:`. The `;` ends the string, and the lexer returns to prelude/group mode.
- `-> do {`, `as do {`, and `fn (…) {` enter **statement mode** until the matching `}`. Inside statement mode, `let [mut] x =`, `LValue <op>=`, `return`, `if`, `for i in`, and `..` enter expression mode; `;` and `{` return to statement mode; `produce` enters **module mode** until `;`.
- Inside `for_children { … }`, each arm begins in **module mode** (`FormalModule` or `*`), and `=> {` enters statement mode until matching `}`.
- Inside `settings { … }`, `record`, `RecordLit`, `with`, `schedule`, and `group`, `{` and `}` are structural delimiters, never turtle polygon symbols. At the start of an item inside `group { … }` or an arm inside `for_children { … }`, `}` always closes the enclosing block (taking precedence over the turtle polygon-close module `}`).
- **(v0.2 / v1.0-P1)** A vector setting (`tropism`) accepts either the legacy 3-tuple `( Expr , Expr , Expr )` (detected by speculative lookahead on `( Expr ,`) or any constant `Vec3` expression (e.g., `tropism = vec3(0, -1, 0);`).

The same characters mean different things per mode. `+ - & ^ / | < > !` are turtle symbols in module mode and operators in expression mode (ABOP §1.10.3 notes this ambiguity too). In rule heads, `<<` is matched before `<`, and `>>` before `>`. In expression mode, `0..10` and `s.x..s.y` tokenize `..` cleanly because `Number` requires a digit immediately after `.` and postfix `.` does not match before another `.`.

### 2.4 Module mode tokens

```
ModuleToken = Name | Symbol | QueryModule
Name        = (Letter | "_") (Letter | Digit | "_")*
QueryModule = "?P" | "?H"          (* BP.3.5: not followed by a name char *)
Symbol      = any single non-whitespace character that is not a Letter, Digit, "_", a bracket, "%", "?", or reserved
```

- **Names** are maximal runs: a letter or `_`, then letters, digits or `_`. Letters include Unicode letters. `F`, `FF`, `Fl`, `seg`, `_tmp` and `apex2` are each **one** name.
- **Query modules** **(BP.3.5)**: `?` is reserved as the query-module prefix in module mode. `?P` (position) and `?H` (heading), when not immediately followed by a name character, lex as 2-character module names (`"?P"`, `"?H"`). Bare `?` or any other `?X` (such as `?L`, `?U`, `?Pos`) is a syntax error (`RP0025`).
- **Symbols** are always **one character** and are self-delimiting: `+ - & ^ \ / | { } ! ' ~ $ . @`, and so on.
- **Brackets** `[` and `]` are one-character tokens too, but structural: they delimit branches and are never module names (§3.3).
- **Cut** `%` **(v0.2)** is a one-character structural token as well, like the brackets: it can only appear in an axiom or a production successor, never in an `as` successor, a head, a context or an `ignore:` / `consider:` list, and it takes no parameters (§3.3, §4.4). (In expression mode `%` is still the remainder operator.)
- **(v0.2)** The keyword `empty` is the empty string (ABOP's `ε`): `S -> empty;` erases `S`. It is the only way to write an empty axiom or successor, and it must be the whole string: `S -> ;` is a syntax error that suggests `empty`, and `S -> A empty B;` is a syntax error. An empty branch `[ ]` is still allowed. `derive` prints an empty string as `empty`, so its output can be read back as an axiom.
- **Reserved in module mode**: ``( ) , # : < > * = ; ` `` and the arrow `->`. `#` has no meaning anywhere, so it is an error. (cpfg used `#` to increase width; it may get a meaning in rules later.) The backtick `` ` `` (book's `‘`) has no defined meaning (§7), so using it is an error. `:` is also the colon after `axiom` / `ignore` and the start of a branch list. `<` and `>` only matter in predecessors, and `*` only as a context wildcard, but they are reserved everywhere to keep the lexer simple.
- **Digits** can't start a name, and a bare number is a syntax error in module mode. Numbers only appear inside `( … )`.

**Tokenization rule: maximal munch, no declarations.**
1. Skip whitespace.
2. If the input starts with `->`, emit an arrow.
3. If it starts with a letter or `_`, consume the longest name.
4. If it starts with `?`, consume `?P` or `?H` (not followed by a name character), or report an invalid query (`RP0025`).
5. Otherwise emit a bracket, the cut `%` (v0.2), or one symbol character, or report a reserved character.

Tokenization never depends on declarations or other context. Whitespace is only needed **between two names**.

| Source | Tokens |
|---|---|
| `F-F+F` | `F` `-` `F` `+` `F` |
| `FF` | `FF` (one name) |
| `F F` | `F` `F` |
| `Fb[+Fa]Fa` | `Fb` `[` `+` `Fa` `]` `Fa` |
| `//` | `/` `/` |
| `B(2)A(4,4)` | `B(2)` `A(4,4)`: `)` ends the first module |
| `seg F seg` | `seg` `F` `seg` |
| `- -> +` | `-` `->` `+` |
| `~H(1)` | `~` `H(1)` |
| `F?P(0,0,0)A` | `F` `?P(0,0,0)` `A` |

Transcribing book text: put spaces between adjacent letters that are separate modules. `FF` → `F F`, `FlFl` → `Fl Fl`, and `ABC` → `A B C`.

### 2.5 Expression and statement mode tokens

```
Number       = Digits [ "." Digits ] [ Exponent ] | "." Digits [ Exponent ]
Exponent     = ("e" | "E") [ "+" | "-" ] Digits
Ident        = (Letter | "_") (Letter | Digit | "_")*
Operator     = "+" | "-" | "*" | "/" | "%" | "^"
             | "<" | "<=" | ">" | ">=" | "==" | "!="
             | "!" | "&&" | "||"
AssignOp     = "=" | "+=" | "-=" | "*=" | "/="       (* statements only; RP0005 in Expr *)
RangeOp      = ".."                                  (* `for` ranges *)
ArmArrow     = "=>"                                  (* `for_children` arms *)
ExprReserved = "=" | "+=" | "-=" | "*=" | "/=" | "&" | "|" | "#"
Punct        = "(" | ")" | "{" | "}" | "[" | "]" | "," | ":" | ";" | "."
```

`.33` is a valid number (ABOP writes probabilities that way).

`->` is a single token in expression mode too, so `when y > 3 -> …` and `weight 1 -> …` end cleanly. An expression also ends at any keyword (`as`, `weight`, …), since an identifier can't directly follow a complete expression.

### 2.6 Keywords

All global keywords are **fully reserved**: none can be used as a module name, `let` name, `fn` name, `record`/`curve`/`contour`/`group` name, parameter name, or field name.

**Declaration keywords:**

```
settings  let  fn  include  ignore  consider  axiom
record  module  curve  contour  group  schedule          (* v1.0-P1 *)
```

**Rule keywords:**

```
as  when  else  weight  at                               (* at: v0.3 *)
```

**Scripting, scheduling & built-in type keywords (v1.0-P1):**

```
run  init  finalize  repeat  forward  backward
do  if  for  in  with  mut  return  break  continue
produce  produce_branch  for_children
float  Vec3
```

**Future-reserved keywords (v1.0-P1, reserved for P2/P3A):**

```
world  material                                          (* RP0013 everywhere *)
```

**String keyword (v0.2)**, wherever a module string is expected (axiom, successors, `produce`):

```
empty
```

**Contextual keywords (v1.0-P1, never globally reserved):**

```
closed  open                                             (* recognized only immediately after `contour <Ident> =` *)
```

**Setting names** are reserved in the global namespace (never a module, `let`, `fn`, parameter, `record`, `curve`, `contour`, or `group` name), but **(v1.0-P1)** are valid inside the **field-local namespace (`FieldName`)** of `record` declarations, record literals, `with` updates, `.field` access, and `LValue`s:

```
derivations  angle  step  width  taper
tropism  elasticity                                      (* v0.2 *)
time  width_scale                                        (* v0.3 *)
```

**Built-in function names** are reserved in the global namespace (§4.1), and are likewise valid as `FieldName`s (e.g., `s.length`, `s.width`). There are no built-in constants.

### 2.7 Unicode aliases

So book text can be pasted with minimal editing, the lexer normalizes:

| Book | RubberPlant |
|---|---|
| `→` | `->` |
| `−` (U+2212 minus) | `-` |
| `∧` | `^` |
| `∼` | `~` |
| `’` (U+2019) | `'` |
| `‘` (U+2018) | `` ` `` (reserved; error) |
| `≤` / `≥` / `≠` | `<=` / `>=` / `!=` |

Subscripts can't survive plain text, so book `F`<sub>l</sub> is written as the name `Fl`, plus an interpretation rule if it should draw like `F` (§4.6).

---

## 3. Grammar

EBNF. Quoted strings are literal tokens. This section explains the grammar piece by piece; the complete, authoritative version is in [Appendix A](#appendix-a-complete-grammar).

### 3.1 File

```ebnf
File        = { Prelude } { TopRule } EndOfFile ;
Prelude     = Settings | Let | Fn | Include | Ignore | Consider
            | RecordDecl | ModuleDecl | CurveDecl | ContourDecl
            | ScheduleDecl | Axiom ;
TopRule     = GroupDecl | Rule ;
Rule        = Production | TimedProduction | Interpretation ;
```

The prelude items can come in any order, and can be interleaved. Their counts are checked after parsing: at most one `settings`, at most one `ignore` or `consider` (not both), at most one `schedule`, and exactly one `axiom`. All of them come before the first rule or `group`.

### 3.2 Prelude

```ebnf
Settings      = "settings" "{" { SettingEntry } "}" ;
SettingEntry  = ScalarKey "=" Expr ";"
              | VectorKey "=" ( Vector | Expr ) ";" ;    (* v0.2 tuple + v1.0-P1 Vec3 Expr *)
ScalarKey     = "derivations" | "angle" | "step" | "width" | "taper"
              | "elasticity"                             (* v0.2 *)
              | "time" | "width_scale" ;                 (* v0.3 *)
VectorKey     = "tropism" ;                              (* v0.2 *)
Vector        = "(" Expr "," Expr "," Expr ")" ;

Let           = "let" Ident "=" Expr ";" ;

Fn            = "fn" Ident "(" FnParam { "," FnParam } ")"
                ( "=" Expr ";" | "{" { FnStmt } "}" ) ;  (* BP.3.5 / v1.0-P1 *)
FnParam       = Ident [ ":" TypeName ] ;                 (* omitted type defaults to float *)

RecordDecl    = "record" Ident "{" RecordField { RecordField } "}" ;     (* v1.0-P1 *)
RecordField   = FieldName ":" TypeName ";" ;

ModuleDecl    = "module" Ident "(" TypeName { "," TypeName } ")" ";" ;   (* v1.0-P1 *)

CurveDecl     = "curve" Ident "=" "[" Pair { "," Pair } [ "," ] "]" ";" ; (* v1.0-P1 *)
ContourDecl   = "contour" Ident "=" ( "closed" | "open" )
                "[" Pair { "," Pair } [ "," ] "]" ";" ;                  (* v1.0-P1 *)
Pair          = "(" Expr "," Expr ")" ;

ScheduleDecl  = "schedule" "{" [ InitBlock ] RepeatDeriv [ FinalizeBlock ] "}" ; (* v1.0-P1 *)
InitBlock     = "init" "{" ScheduleStmt { ScheduleStmt } "}" ;
RepeatDeriv   = "repeat" "derivations" "{" ScheduleStmt { ScheduleStmt } "}" ;
FinalizeBlock = "finalize" "{" ScheduleStmt { ScheduleStmt } "}" ;
ScheduleStmt  = "run" Ident ";"
              | "repeat" NoRecExpr "{" ScheduleStmt { ScheduleStmt } "}" ;

Include       = "include" ModuleName "=" StringLit ";" ; (* v0.3 *)
Ignore        = "ignore" ":" ModuleName { ModuleName } ";" ;
Consider      = "consider" ":" ModuleName { ModuleName } ";" ; (* v0.2 *)
Axiom         = "axiom" ":" ActualString ";" ;
```

`let` defines an immutable global constant (`float`, `Vec3`, or `record`), evaluated once in source order (§4.2). **(BP.3.5 / v1.0-P1)** `fn` defines a pure, non-recursive helper of one or more parameters (defaulting untyped parameters to `float`), written either as a one-liner `= expr;` or as a `{ … }` block ending every path with explicit `return expr;`. Neither `let` nor `fn` is a macro: no text substitution happens. `ignore:` and `consider:` can't be empty, so omit them when there's nothing to list.

**(v0.2 / v1.0-P1)** `tropism` accepts either the legacy 3-tuple `( Expr , Expr , Expr )` or any constant `Vec3`-typed expression (such as `vec3(0, -1, 0)` or a `Vec3` `let` constant); every other setting key requires a `float` expression.

### 3.3 Module strings

```ebnf
ActualString  = "empty" | ActualElem { ActualElem } ;   (* axiom, successors; "empty": v0.2 *)
ActualElem    = ActualModule | "[" { ActualElem } "]" | "%" ;   (* "%": v0.2 *)
ActualModule  = ModuleName [ "(" Expr { "," Expr } ")" ] ;

LeftContext   = LeftElem { LeftElem } ;           (* no brackets: a path toward the root *)
LeftElem      = FormalModule | "*" ;
RightContext  = RightElem { RightElem } ;
RightElem     = FormalModule | "*" | "[" RightContext "]" ;
FormalModule  = ModuleName [ "(" Pattern { "," Pattern } ")" ] ;   (* see 3.4.1 *)

ModuleName    = Name | Symbol | QueryModule ;     (* see 2.4; never "[" or "]" *)
```

`[` and `]` are structural, not module names: the grammar itself guarantees that axioms, successors and right contexts have **balanced brackets**, and that left contexts have none. `ignore:` and `consider:` lists can't contain brackets either.

**(v0.2)** The cut `%` is structural too. The grammar only allows it in an `ActualString` (axioms and production successors), so it can't be rewritten (no head can name it), can't be matched as context, can't be listed in `ignore:` / `consider:`, can't have parameters, and can't appear in an `as` successor, where it would have no effect (§4.4).

```ebnf
InterpString  = "empty" | InterpElem { InterpElem } ;   (* as successors: no cut; v0.2 *)
InterpElem    = ActualModule | "[" { InterpElem } "]" ;
```

### 3.4 Rules, groups & unified `{ ... }` scripting

Two kinds of rule: **productions** (`->`, applied at derivation passes) and **interpretation rules** (`as`, applied once before drawing, §4.6). The grammar keeps them separate, so one rule can't mix `->` and `as` branches. **(v1.0-P1)** Simple rules may use unified `{ … }` scripting blocks (`Head -> do { … }` and `Head as do { … }`, with no trailing `;`), while `:` branched rules (`when`/`weight`/`else`) remain strictly module-string-only. Scheduled models organize productions into named `group` blocks (`forward` default, or `backward`) with optional group-local `ignore:`/`consider:` filters.

```ebnf
GroupDecl       = "group" Ident [ "forward" | "backward" ] "{"
                  [ Ignore | Consider ] { Production } "}" ;           (* v1.0-P1 *)

Production      = Head "->" "do" "{" { ProdStmt } "}"                  (* v1.0-P1; no `;` *)
                | Head "->" ActualString ";"
                | Head ":" ProdBranches ";" ;
TimedProduction = ModuleName "at" Expr "->" ActualString ";" ;         (* v0.3 *)
Interpretation  = Head "as" "do" "{" { InterpStmt } "}"                (* v1.0-P1; no `;` *)
                | Head "as" InterpString ";"
                | Head ":" InterpBranches ";" ;

Head            = [ LeftContext ( "<" | "<<" ) ] FormalModule
                  [ ( ">" | ">>" ) RightContext ] ;

(* production branches: all guarded, or all weighted *)
ProdBranches   = GuardBranch  { GuardBranch }  [ ProdElse ]
               | GWeightBranch { GWeightBranch } [ ProdElse ]          (* every branch guarded: else allowed *)
               | { GWeightBranch } UWeightBranch { WeightBranch } ;    (* some branch unguarded: no else *)
GuardBranch    = "when" Expr "->" ActualString ;
GWeightBranch  = "when" Expr "weight" Expr "->" ActualString ;
UWeightBranch  = "weight" Expr "->" ActualString ;
WeightBranch   = GWeightBranch | UWeightBranch ;
ProdElse       = "else" "->" ActualString ;

(* interpretation branches: guards only, no weights *)
InterpBranches = InterpGuard { InterpGuard } [ InterpElse ] ;
InterpGuard    = "when" Expr "as" InterpString ;
InterpElse     = "else" "as" InterpString ;
```

Inside `{ … }` scripting blocks (`fn`, `-> do`, `as do`), simple statements end with `;` and block statements (`if`/`else`, `for`, `produce_branch`, `for_children`) end with `}`:
- `let [mut] x = expr;` and `LValue (=|+=|-=|*=|/=) expr;` (locally scoped value-copy mutability; zero aliasing, §4.1),
- `if cond { … } else if cond { … } else { … }` (conditions use `NoRecExpr`, preventing `Ident { … }` record-literal ambiguity),
- `for i in start..end { … }` (inclusive integer range, bounded to `10_000` iterations per firing/eval, with `break;` and `continue;`),
- `produce <ActualString|InterpString>;` (appends to rule output and continues; `produce empty;` erases; 0 `produce`s falls through) and `produce_branch { … }` (compile-time balanced `[ … ]` wrapper that rolls back its speculative `[` if 0 `produce`s execute inside, including on `break;`/`continue;`),
- `for_children { FormalModule | * => { … } }` (in `backward` groups only; $O(N)$ left-to-right iteration over direct child modules, §4.4),
- `return expr;` (in block `fn`s only; required on every control-flow path).

What the grammar enforces:
- A rule is **either** a production **or** an interpretation, never both.
- **Simple form** (`Head -> succ` / `Head as succ`): one unconditional successor, no colon.
- **Branch form** (`Head : …`): the colon opens a branch list. A branch list has at least one `when` or `weight` branch.
- A production's branches are **all deterministic** (`when`) or **all stochastic** (`weight`). Stochastic branches may also have a guard.
- `else` is optional, and only allowed **last**.
- In a weighted rule, `else` is only allowed if **every** branch has a guard. An unguarded weighted branch is always eligible, so `else` could never fire.
- Interpretation rules have no weights. (Random appearance would be redrawn independently every time the string is drawn. Revisit later if needed.)

Checked at evaluation time, not by the grammar:
- Weights are finite, non-negative numbers, and at least one is positive when evaluated.

Examples:

```
F -> F[+F]F[-F]F;                        (* D0L *)
b < a -> b;                              (* 1L, left context *)
Fu < Fa > Fa -> Fu;                      (* 2L, multi-letter names *)
* < + > * -> -;                          (* wildcard contexts *)
B(0) -> C;                               (* literal pattern *)
A(_, y) -> A(1, y);                      (* wildcard pattern *)

A(t) : when t > 5 -> B(t+1);             (* one guard *)
A(x, y) :
    when y <= 3 -> A(x*2, x+y)
    when y <= 9 -> A(x, y-1)
    else        -> B(x) A(x/y, 0);
A(x) < B(y) > C(z) : when x+y+z > 10 -> E((x+y)/2) F((y+z)/2);

F :                                      (* stochastic (no else: branches unguarded) *)
    weight 1 -> F[+F]F[-F]F
    weight 1 -> F[+F]F
    weight 1 -> F[-F]F;
A(t) :                                   (* guarded + weighted *)
    when t > 3 weight 2 -> B(t)
    when t > 3 weight 1 -> C(t)
    else                -> A(t+1);

Fl as F;                                 (* interpretation *)
leaf(s) :
    when s < 1 as F
    else       as [ { +f-f f-f+ } ];
```

### 3.4.1 Parameter patterns

Formal parameters in a head (strict predecessor and contexts) are patterns:

```ebnf
FormalModule = ModuleName [ "(" Pattern { "," Pattern } ")" ] ;
Pattern      = Ident                       (* binds the value *)
             | [ "-" ] Number              (* matches only that exact value *)
             | "_" ;                       (* matches anything, binds nothing *)
```

- A literal pattern compares with exact float equality. That's safe for integer-like counters (`a(0)`), and risky for computed values.
- `_` can appear several times in one head.
- A plain `_` in a pattern is the wildcard. Names that start with `_` (`_tmp`) are ordinary identifiers.
### 3.5 Expressions

Precedence from lowest to highest:

```ebnf
Expr        = Or ;
Or          = And     { "||" And } ;
And         = Not     { "&&" Not } ;
Not         = "!" Not | Rel ;
Rel         = Add     [ RelOp Add ] ;                     (* non-associative *)
RelOp       = "<" | "<=" | ">" | ">=" | "==" | "!=" ;
Add         = Mul     { ("+" | "-") Mul } ;
Mul         = Unary   { ("*" | "/" | "%") Unary } ;
Unary       = "-" Unary | Pow ;
Pow         = Postfix [ "^" Unary ] ;                     (* right-assoc; -2^2 = -4 *)
Postfix     = Atom    { "." FieldName
                      | "with" "{" FieldAssign { FieldAssign } "}" } ;
FieldAssign = FieldName "=" Expr ";" ;
Atom        = Number
            | Ident "(" [ Expr { "," Expr } ] ")"         (* built-in, `fn`, or `curve` call *)
            | Ident "{" FieldAssign { FieldAssign } "}"   (* named record literal; omitted in NoRecExpr *)
            | Ident
            | "(" Expr ")"
            | IfExpr ;
IfExpr      = "if" NoRecExpr "{" Expr "}"
              { "else" "if" NoRecExpr "{" Expr "}" }
              "else" "{" Expr "}" ;
```

- C-style operators, one spelling each: `==` for equality, `&&`, `||` and `!` for logic.
- `=`, `+=`, `-=`, `*=`, `/=`, `&`, and `|` are rejected inside expressions (`=` suggests `==`, compound assignment operators report statement-only usage).
- `IfExpr` wraps every branch in `{ Expr }` and requires `else { Expr }`, so it is self-delimited and never collides with rule-branch `else ->`.
- In `if <NoRecExpr> { … }`, `for i in <NoRecExpr>..<NoRecExpr> { … }`, and `schedule` `repeat <NoRecExpr> { … }`, top-level `Ident { … }` record literals are disabled so the grammar stays LL(1) (`(Seg { … }).len` works inside parentheses).
- Transcribing ABOP: `t=0` → `t == 0`, `a & b` → `a && b`, `a | b` → `a || b`.

---

## 4. Semantics

### 4.1 Values, static types & built-in functions

- **Static value types (v1.0-P1):** Every expression has one of three static value types: `float` (64-bit IEEE-754 double), `Vec3` (three `float` components `.x`, `.y`, `.z`), or a user-declared flat non-recursive `record Name { field: Type; … }` (containing `float`, `Vec3`, or earlier `record` fields, capped at `128` flattened float slots per record/module and `1024` flat slots per rule/`fn` frame, `RP0132`).
- **Zero-boxing flat lowering:** `Vec3` and `record` values have pure copy-by-value semantics with zero heap references or aliasing, and compile directly to contiguous flat `float[]` slices inside `Mod(name, args)`. Untyped modules remain `float`-only (`v0.3` compatible); modules carrying `Vec3` or `record` arguments declare a single fixed signature via `module Name(Type, …);` (`RP0138`).
- **Named records & local mutability:** `Seg { len = l; width = w; }` requires every field of `Seg` exactly once (evaluated left-to-right in written order). `s with { width = w; }` returns a copy with updated fields. Inside `fn { … }`, `-> do { … }`, and `as do { … }`, locally scoped `let mut x = expr;` permits `=`, `+=`, `-=`, `*=`, `/=` (including nested fields `s.dir.y = …;`) with strict value-copy semantics and zero aliasing (`RP0141` on immutable targets; `RP0140` on nested shadowing).
- Relational and logical operators (`< <= > >= == != && || !`) operate on `float` only (`RP0128`) and return `1` (true) or `0` (false). Any non-zero `float` is true (ABOP §1.10.1).
- Division by zero (`RP0201`), or a NaN result (`RP0202`), is a runtime error reporting the production and module involved.
- Infinite results are allowed in expressions (`log(0)` is −∞) and rejected where finite values are required: weights (§4.4), widths/turtle parameters (§5.2), `Vec3`/noise/RNG inputs, and curve/contour definitions.

**Built-in functions:**
- **Math (`float`):** `sin cos tan asin acos atan atan2 sqrt exp log abs floor ceil round min max` (v0.1), `clamp lerp smoothstep` **(BP.3.5)**. Trigonometry is in **degrees**, matching the turtle. `round` rounds halves away from zero. `clamp` requires `lo <= hi`, `smoothstep` requires finite `edge0 < edge1` (`RP0209`).
- **`Vec3` operations (v1.0-P1):** `vec3(x, y, z)`, component access `.x`/`.y`/`.z`, `a + b`, `a - b`, `-v`, `k * v`, `v * k`, `v / k`, `dot(a, b)`, `cross(a, b)`, `length(v)` (power-of-two scale-safe), `normalize(v)` (zero/non-finite → `RP0209`), `rotate_axis(v, axis, deg)` (Rodrigues rotation via deterministic `sinCosDeg`; zero/non-finite `axis` → `RP0209`), and overloaded `lerp(a, b, t)` on `(Vec3, Vec3, float) -> Vec3`.
- **Stateless deterministic hashing & noise (v1.0-P1, usable everywhere):**
  - `hash(x)` / `hash2(x, y)` → `[0, 1)` via SplitMix64 on IEEE-754 bit patterns (`-0.0` normalized to `+0.0`; `hash(0) ≠ 0`; `hash2` asymmetric; non-finite → `RP0209`).
  - `noise3(x, y, z)` → `[-1, 1]` Improved Perlin 3D gradient noise using a fixed SplitMix64 lattice hash and 12 canonical edge gradients (returns `0.0` when any coordinate has `|c| >= 2^52`; non-finite → `RP0209`).
  - `fbm3(x, y, z, octaves)` → `[-1, 1]` normalized fractional Brownian motion (lacunarity `2.0`, persistence `0.5`; `octaves` must be a finite integer in `[1, 16]`, else `RP0209`; per-octave `>= 2^52` cutoff avoids overflow).
- **Seeded production-only RNG (v1.0-P1):**
  - `rand(lo, hi)` (`lo <= hi`, finite) and `randn(mu, sigma)` (`sigma >= 0`, finite; Box-Muller drawing 2 uniforms unconditionally via `1.0 - u1`, `Builtins.log`, and `Builtins.sinCosDeg`), threaded through the derivation's `SplitMix64` RNG (`RP0209` on invalid domain).
  - Allowed **only** inside `->` production successor expressions and `-> do { … }` bodies (`RP0135` in `let`, `fn`, `settings`, `axiom:`, `curve`, `contour`, `schedule`, `when`, `weight`, `as`, or `at`). Draws executed before a 0-`produce` fallthrough advance the RNG monotonically.

**Complete cross-platform determinism (v0.2 → v1.0-P1).** IEEE 754 fixes `+ − × ÷` and `sqrt` to the last bit, but system `libm` transcendentals vary across OSes. RubberPlant implements **every** transcendental built-in itself using pure IEEE-754 `fdlibm`/FreeBSD `msun` algorithms (`sin`, `cos`, `tan`, `exp`, `log`, and in **v1.0-P1** `asin`, `acos`, `atan`, `atan2`, and `pow` backing `^` with ≤ 0.51 ULP error, keeping `x ^ 0.5 -> sqrt` exact), plus deterministic `clamp`, `lerp`, `smoothstep`, `hash`/`hash2`/`noise3`/`fbm3`, `rand`/`randn`, PCHIP curves, and Catmull-Rom contours. Every computation in Core and Backends produces bit-identical results across Linux, Windows, and Native AOT.

### 4.1.1 Curves & custom contours (v1.0-P1)

- **Monotone 1D `curve name = [ (x0, y0), … ];`:** Precomputes Fritsch-Carlson / Butland monotone cubic Hermite (PCHIP) tangents at compile time (`2..1024` finite knots with strictly increasing `x_i` and finite slopes/tangents, `RP0133`). Calling `name(x)` evaluates in $O(\log n)$ using IEEE `+ - * /` only, hits every knot exactly, clamps outside `[x_0, x_{n-1}]` to `y_0`/`y_{n-1}`, and never overshoots `[min(y_k, y_{k+1}), max(y_k, y_{k+1})]`.
- **Custom 2D `contour name = closed|open [ (x0, y0), … ];`:** Precomputes a centripetal Catmull-Rom ($\alpha = 0.5$) arc-length LUT in normalized diameter space (`+x` along `+L`, `+y` along `+U`; `2..512` open / `3..512` closed finite points, non-zero area for `closed` auto-canonicalized to CCW winding preserving `Points[0]`, `RP0134`). Referenced exclusively via turtle modules `Contour(name)` and `ContourBlend(c1, c2, t)` (§5.2, [`backends.md` §4.6](backends.md#46-generalized-cylinders-custom-2d-contours--0-pole-welding-v03--bp35--v10-p1)).

### 4.2 Names and scope

- `let` constants are immutable global constants (`float`, `Vec3`, or `record`; not macros). They are evaluated in **source order**, and may reference only earlier prelude declarations (`let`, `fn`, `record`, `curve`). A forward reference is an error (`RP0104` / `RP0139`). Settings aren't values and can't be referenced.
- **(BP.3.5 / v1.0-P1)** `fn name(p1[: Type], …) = expr;` or `fn name(p1[: Type], …) { … }` defines a pure, non-recursive helper of one or more parameters (defaulting untyped parameters to `float`). Its body sees only its own parameters, local variables, and strictly earlier `let`s/`fn`s/`record`s/`curve`s (never itself and never later declarations), so the call graph is statically acyclic. Calls are call-by-value and bounded deterministically (max call depth `64`, max `10_000` user `fn` calls per top-level expression evaluation, shared `10_000` `for`-loop iteration cap per firing/eval, `RP0210`). Block `fn`s must end every control-flow path with `return expr;` of a uniform inferred return type (`RP0142` / `RP0128`).
- **Source order everywhere in the prelude.** Every prelude statement (`settings`, `let`, `fn`, `record`, `module`, `curve`, `contour`, `axiom:`) sees only declarations defined **before** it (`RP0104` / `RP0127` / `RP0139`), while `schedule` and `axiom:` may reference `group`s and rules defined after the prelude. Rules and `group`s come after the whole prelude, so they see every prelude declaration.
- Formal parameters are bound by a rule head, `fn` parameter list, `for` header, or `for_children` arm pattern. Nested local shadowing within a rule or `fn` is forbidden (`RP0140`), while disjoint sibling scopes (sequential `for` loops, separate `if`/`else` branches, separate `for_children` arms) may reuse local variable names freely.
- **One global namespace + field-local namespace.** Outside record fields (`FieldName`), a name has exactly one role in the file:
  - a module name (used anywhere in the file, predefined by the turtle, declared via `module` or `include`)
  - a `let` constant
  - a `fn` helper **(BP.3.5 / v1.0-P1)**
  - a `record` type, `curve`, `contour`, or `group` **(v1.0-P1)**
  - a formal parameter or local variable (of a rule or `fn`)
  - a built-in function (`sin`, `max`, `clamp`, `vec3`, `noise3`, `rand`, …)
  - a setting name (`derivations`, `angle`, `step`, `width`, `taper`, `tropism`, `elasticity`, `time`, `width_scale`)
  - a global keyword (§2.6)

  Any clash in the global namespace is a compile-time error (`RP0101`). Record field names live in a separate per-record field namespace (`FieldName`), where setting names and built-in names are permitted.
- Names are case-sensitive. Each `let` (`RP0105`), `fn` (`RP0124`), or `record`/`module`/`curve`/`contour`/`group` (`RP0131`) name is defined at most once.

### 4.3 Modules

- A module is a name plus zero or more parameters: `A`, `F(1.5)`, `I(Seg { len = 1; width = 0.2; })`.
- **Untyped modules (`v0.3`):** Undeclared modules take `float` parameters only; their identity is `(name, parameter count)`. Passing a `Vec3` or `record` to an undeclared module is an error (`RP0138`).
- **Typed modules (`v1.0-P1`):** Declaring `module Name(Type, …);` fixes a single logical signature for `Name` across the entire file (`axiom:`, heads, contexts, successors, `produce`, `for_children`, `as`). Wrong logical arity raises `RP0138`; wrong parameter type raises `RP0128`. `Name` cannot name a predefined turtle module, `?P`/`?H`, or an `include` surface (`RP0138`).
- **Lossless `derive` formatting (`Model.formatLString`):** `rubberplant derive` formats typed modules back into `vec3(…)` and `Record { f = v; }` syntax, and formats `Contour`/`ContourBlend` back into their declared contour names, so derived strings parse cleanly back as an `axiom:`.
- The turtle looks at the module name only and reads its expected parameters (§5.2). `F`, `F(2)` and `F(2, 3)` all draw a segment (extra parameters warn `RP0302`).

### 4.4 Derivation

One derivation step rewrites every module of the current string **in parallel** (ABOP §1.2). For each module *m*:

1. **Matching rules.** A production *matches* *m* when its strict predecessor matches *m* (name, parameter count, patterns; §3.4.1, §4.3) and its contexts match (§4.5). Bind the head's parameters.
2. **Order.** Try matching rules **with context first**, then rules without context (ABOP §1.8). Within each group, use source order.
3. **Branches.** For the first rule in that order that *fires*:
   - **Simple form:** always fires.
   - **Block form (`-> do { … }`, v1.0-P1):** fires iff ≥ 1 `produce` statement executes (including `produce empty;`); executing 0 `produce` statements falls through to the next matching rule (while preserving any `rand`/`randn` RNG advances).
   - **Guarded:** the first `when` branch whose guard is true fires. Otherwise `else` fires if present.
   - **Weighted:** the eligible branches are those whose guard is true, or that have no guard. If there are any, pick one at random with probability proportional to its weight (weights are normalized and don't need to sum to 1; a zero weight never fires). Otherwise `else` fires if present.
   - If nothing fires (every guard is false and there is no `else`), **fall through** to the next matching rule.
4. **No rule fires:** *m* is copied unchanged (identity production).
5. Evaluate the successor's parameter expressions with the bound values, and substitute the result for *m*.

Consequences:
- Stochastic alternatives for one predecessor go in **one** weighted rule. A second unguarded rule for the same predecessor never fires; that's a lint warning.
- Book systems whose conditions are mutually exclusive work the same whatever the rule order.

Randomness comes from an explicit seed, supplied by the host (CLI), not by the file. The same seed and source always produce the same result.

`derivations = n` (in `settings`) runs *n* steps starting from the axiom.

#### Timed DOL-systems (v0.3)

Models written for continuous-time animation (ABOP §6.1–6.2) replace discrete `->` rules and `derivations` with **timed productions** `a at <const-expr> -> <const-succ>;` and `settings { time = <expr>; }` (overridable via CLI `--time <t>`):
- Every non-turtle module carries a single age parameter (`a(tau)`), with `0 <= τ <= β` in the axiom and `0 <= α < β` in successors (`β > 0` unique per dividing module; non-dividing modules age continuously without dividing).
- Turtle symbols and brackets pass through untimed and cannot be `at` predecessors.
- Continuous growth curves are expressed in `as` interpretation rules (`a(tau) as F(A * exp(B * tau));`).

See [`v0.3-organs-animation.md` §5.2](v0.3-organs-animation.md#52-abop-chapter-6-timed-dol-systems) for the complete static checks, A1–A3 derivation semantics, and division budget rules.

#### Cutting branches (v0.2)

`%` cuts off the remainder of a branch (ABOP §3.3.1, Fig 3.5: petals fall when the fruit forms). As in cpfg and lpfg (checked in their source: `generate.c`, `lderive.cpp`), the cut happens in the derivation step **after** the one that produced the `%`. When a step meets a `%` in the string it is rewriting, it drops that `%` and everything after it up to the end of its branch: up to, but not including, the `]` that closes the branch containing the `%`, or to the end of the string at the top level. The dropped modules aren't rewritten, and complete branches inside the dropped part go with it, so brackets stay balanced.

```
string at step n:     A [ B % C [ D ] E ] F
string at step n+1:   a [ b ] f              (a, b, f: the successors of A, B, F)
```

Consequences:
- The `%` and the doomed part stay in the string for one step: `derive` prints them, and the turtle draws them, because the turtle ignores `%` (as cpfg does by default, and lpfg always). In Capsella (Fig 3.5) the newest fruit keeps its petals for one step, as in the book.
- A `%` in the axiom takes effect in the first step; with `derivations = 0` nothing is cut.
- During context matching, a `%` in the string is a module that no formal module can name (the grammar keeps `%` out of heads and contexts), so only `*` matches it. It can't be listed in `ignore:` or `consider:`.
- `%` has no effect on drawing, so the grammar keeps it out of `as` successors (§3.3). cpfg ignores it there too.

#### Environmentally-sensitive turtle queries (`?P` / `?H`) (BP.3.5)

Models using `?P(x, y, z)` (current 3D position) or `?H(hx, hy, hz)` (current 3D heading) run a lightweight kinematic turtle pass between derivation steps (Prusinkiewicz, James & Měch 1994). Models without query modules take the standard zero-overhead path.

- **Strict arity 3:** `?P` and `?H` always take 3 parameters in `axiom:`, production heads/contexts/successors, and `as` left contexts (`RP0125` otherwise). In `axiom:` and production successors, argument expressions (commonly `0, 0, 0`) are evaluated and then overwritten by the query pass.
- **Stage `0 .. n` invariant:** The query pass runs on the axiom before step 1 when the axiom contains query modules (stage 0) and after each derivation step `1 .. n` (skipped when a step left the string unchanged or emitted no query modules), honoring `as` rules on the fly when present and counting the post-`as` virtual string length against `MaxModules` (`RP0206`).
- **Disallowed positions:** `?P` and `?H` cannot be the strict predecessor of an `as` rule, appear in an `as` right context, or appear in an `as` successor (`RP0126`), cannot be an `include` surface name (`RP0119`), and cannot appear anywhere in timed `at` models (`RP0123`). They may appear in `ignore:` / `consider:` lists and `as` left contexts.
- During final turtle drawing (§5), `?P` and `?H` are ignored and emit no geometry. See [`bp3.5-language-polish.md` §5](bp3.5-language-polish.md#5-minimal-environmentally-sensitive-turtle-queries-p--h) for complete kinematics, `%` cut, and fixed-point semantics.

#### Fast Information Transfer (`group`, `<<`/`>>`, `for_children`, `schedule`) (v1.0-P1)

Scheduled models partition productions into named `group name [forward|backward] { … }` blocks driven by a prelude `schedule { … }` block (`RP0137` if `group` and `schedule` are not paired or if ungrouped `->` rules are mixed with them; `as` rules remain top-level):

- **Group-local context filter:** An optional `ignore:` or `consider:` at the top of a `group` overrides the file-level filter for that group; otherwise the group inherits the file-level filter.
- **Forward & backward new contexts (`<<` / `>>`):**
  - `forward` groups (default) rewrite left-to-right; `<<` matches the **newly rewritten** left context (while `<` / `>` match the pre-pass input string). `<<` is valid only in `forward` groups (`RP0136`).
  - `backward` groups rewrite right-to-left; `>>` matches the **newly rewritten** right context. `>>` and `for_children` are valid only in `backward` groups (`RP0136`), and `<<` and `>>` cannot appear in the same rule head (`RP0030`).
  - **Backward `%`-cut causality:** Before a `backward` pass scans right-to-left, an $O(N)$ pre-pass marks every `%` cut and the remainder of its branch dead; dead symbols never rewrite and never leak into `>>` or `for_children`.
- **$O(N)$ `for_children { … }`:** Inside a `backward` group's `-> do { … }` block, `for_children` iterates in canonical left-to-right order over all direct non-skipped child modules (both inside `[ … ]` branches and on the continuing axis) using an arena-linked branch-entry stack with $O(1)$ prepend-splicing. The first matching arm executes (`*` matches any non-skipped child, including `%` under `ignore:`); `break;` and `continue;` control iteration; nesting `for_children` inside `for_children` is forbidden (`RP0136`).
- **Declarative `schedule` & `MaxPasses`:**
  - `init { … }` runs once before cycle 1 (producing `base_0`).
  - `repeat derivations { … }` runs `derivations` biological growth cycles (`1..N`), supporting nested `repeat <const-expr> { … }` sub-loops (compile-time pruned when count is `0`).
  - `finalize { … }` runs on a **non-destructive snapshot** of `(base_k, rng_k, passCount_k)` for each displayed developmental step `k` (`0..N`), so `RubberPlant.Viewer` stepping, `Derivation.deriveStepsWith`, and `rubberplant derive -n k` are bit-identical without mutating state carried into cycle `k + 1`.
  - Every executed `run <group>;` counts toward the `--max-passes` budget (default `10_000`, `RP0210`). When `HasQueries` is true, `?P`/`?H` kinematics update automatically after any pass that modifies a query-bearing string.
  - See [`v1.0-p1-spec.md` §7](v1.0-p1-spec.md#7-fast-information-transfer-group--for_children-schedule) for complete FIT and scheduling semantics.

### 4.5 Context matching

**Ignore list.** Modules listed in `ignore:` don't exist during context matching (ABOP §1.8, `#ignore`). Brackets can't be ignored.

**Consider list (v0.2).** `consider:` is the complement of `ignore:` (ABOP L-system 3.3, `#consider`; lpfg §2.2.4): when it is given, **only** the listed modules exist during context matching, and every other module is skipped as if it were ignored. Brackets always exist. A file has at most one of `ignore:` and `consider:`; both is an error. Neither list affects the strict predecessor: a rule for `A(t)` matches every `A(t)` whether or not `A` is listed. Below, "ignored" means "listed in `ignore:`" or "not listed in `consider:`".

**Wildcard.** `*` as a context element matches any single module that isn't ignored (ABOP Fig 1.31). There must be one: `*` never matches nothing, and never a bracket.

**Left context** (ABOP §1.8, Fig 1.29). Match the formal left context right-to-left, walking left from *m*:
- Skip ignored modules.
- Skip complete bracketed branches `[ … ]` found to the left. They are siblings, not ancestors.
- On a `[`, step past it and keep going: the module before a branch is its parent.
- The left context is a path toward the root, so it contains no brackets (enforced by the grammar, §3.3).

**Right context.** Match the formal right context left-to-right, walking right from *m*:
- Skip ignored modules.
- A formal `[` matches the next actual `[` (after ignored modules); the match continues inside that branch, and a formal `]` returns to the parent axis. Branch order matters: if that branch doesn't match, later sibling branches aren't tried.
- When the formal string expects a module but the actual string has a `[` that the formal doesn't mention, skip the whole branch.
- On an unmatched actual `]` (end of the current branch), matching fails.

Example from ABOP: the head `B C < S > G [ H ] M` matches `S` in `A B C [D E] [S G [H I [J K] L] M N O]`. Matching skips `[DE]` on the left, and skips `I[JK]L` inside the `[H…]` branch on the right.

**Parameters** in contexts bind like those of the strict predecessor.

### 4.6 Interpretation rules

`Head as Successor` rules ("draw *Head* as *Successor*") translate the final derived string into a temporary **drawing string** for the turtle. L-Py calls this the *interpretation* or *homomorphism* section.

```mermaid
flowchart LR
    A["axiom"] -->|"-> rules<br/>(one derivation step)"| S["derived string"]
    S -->|"repeat n times"| S
    S -->|"as rules<br/>(once)"| D["drawing string<br/>(temporary)"]
    D --> T["turtle"]
    T --> G["geometry"]
    G --> B["backend<br/>(SVG, OBJ, glTF…)"]
```

- `->` productions build the derived string. That's the **model**: what the plant *is*.
- `as` rules produce a throwaway copy for drawing. That's the **appearance**: how the plant *looks*.
- The derived string is never modified by `as` rules.

Example (ABOP Fig 1.10a, dragon curve):

```
axiom: Fl;
Fl -> Fl + Fr +;
Fr -> - Fl - Fr;
Fl as F;
Fr as F;
```

```
step 0:   Fl
step 1:   Fl + Fr +
step 2:   Fl + Fr + + - Fl - Fr +      ← derived string
drawing:  F + F + + - F - F +          ← after as rules; the turtle draws this
```

`Fl` and `Fr` rewrite differently but look the same. Without the `as` rules the turtle would ignore both and draw nothing. Writing `Fl -> F` as a production would also fail, because `Fl` would disappear and the curve would stop growing.

Interpretation rules:

1. **Use the same matching as productions**: contexts, patterns, guards. Appearance can depend on state:
   ```
   leaf(age) :
       when age < 3 as F(0.5)                         (* young leaf: short stub *)
       else         as [ { +f-f f-f+ | +f-f f-f } ];  (* mature leaf: polygon *)
   ```
2. **Are applied in a single parallel pass and never iterated.** The output of an `as` rule isn't translated again:
   ```
   A as B;
   B as F;
   ```
   An `A` draws as `B` (invisible to the turtle), **not** as `F`. Modules without a matching `as` rule pass through unchanged. (lpfg allows deeper translation via `maximum depth:`; we may add that later.)
3. **Never feed back** into the derived string. Step *n*+1 is derived from the derived string, never from the drawing string. **(BP.3.5)** When a model uses `?P` / `?H` queries, the intermediate kinematic query pass honors matching `as` rules on the fly solely to advance turtle position/heading without mutating the derived string. When animating, final interpretation runs separately on each displayed step.

### 4.7 Settings

The optional `settings { … }` block holds scalar and vector configuration. Every key is optional and has a default. An unknown key, or a key set twice, is an error.


| Key | Meaning | Default |
|---|---|---|
| `derivations` | number of derivation steps *n* | `0` |
| `angle` | default angle increment δ, degrees | `90` |
| `step` | default step length *d* | `1` |
| `width` | initial line width; finite and non-negative | `1` |
| `taper` | width decrement applied by each bare `!`, as a **percentage**: the width is multiplied by (1 − taper/100). Must be in [0, 100]. | `30` |
| `tropism` **(v0.2 / v1.0-P1)** | direction of the tropism vector **T**, in world coordinates (§5.1); either `(x, y, z)` or a constant `Vec3` expression (e.g., `vec3(0, -1, 0)`) with finite components, not all zero. Only its direction matters: it is normalized (§5.5). | `(0, -1, 0)` (gravity) |
| `elasticity` **(v0.2)** | elasticity *e*: how strongly segments bend toward **T** (§5.5). Finite; negative values bend away from **T**. `0` disables tropism. | `0` |
| `time` **(v0.3)** | target evaluation time *t* for timed DOL-systems (finite, `>= 0`). Mutually exclusive with `derivations` and discrete `->` rules. | `0` (timed models) |
| `width_scale` **(v0.3)** | fixed mesh width multiplier *k* (finite, `> 0`), overriding automatic SVG-matched width scaling (useful for world-unit leaves and Ch 6 animations). | auto |

A CLI flag overrides the file value. The random **seed** isn't part of the language; it is a run parameter supplied by the host (default `0`): an integer with \|seed\| ≤ 2<sup>53</sup> − 1 (exact as a float).

---

## 5. Turtle interpretation

### 5.1 State

The turtle state is:
- position **P** (3D)
- orientation frame **H** (heading), **L** (left), **U** (up), with **H** × **L** = **U** (ABOP §1.5)
- line width
- color index
- an optional polygon being collected

**Initial state:** P = (0,0,0), H = (0,1,0) (facing up, ABOP Fig 1.5), L = (−1,0,0), U = (0,0,1). Looking down −U onto the XY plane, this gives ABOP's 2D behavior: `+` turns counter-clockwise.

**World coordinates (v0.2).** The world is right-handed with **+Y up**: the turtle starts growing upward, the direction opposite to gravity is **V** = (0, 1, 0) (used by `$`, §5.2), and gravity is (0, −1, 0). This matches ABOP's tropism vectors (Table 2.3 gives gravity as (0, −1, 0)) and glTF's convention, so backends never convert axes. Front views look down −Z, with +X to the right.

Rotations use ABOP's matrices R<sub>U</sub> and R<sub>L</sub> (§1.5) with **H, L, U as the rows** of the frame: [H; L; U]′ = R · [H; L; U]. (Read with H, L, U as columns, ABOP's printed equation would turn `+` the wrong way.) R<sub>H</sub> follows cpfg instead (see below). Concretely, for an angle *a*:

| Rotation | Effect |
|---|---|
| R<sub>U</sub>(*a*), turn left | H′ = H cos *a* + L sin *a*; L′ = L cos *a* − H sin *a* |
| R<sub>L</sub>(*a*), pitch down | H′ = H cos *a* − U sin *a*; U′ = U cos *a* + H sin *a* |
| R<sub>H</sub>(*a*), roll left | L′ = L cos *a* + U sin *a*; U′ = U cos *a* − L sin *a* |

**Roll direction (v0.2).** `+`, `-`, `&` and `^` turn the same way as in cpfg, the software that made ABOP's figures. For the roll, ABOP's printed R<sub>H</sub> read the same way would turn the opposite way from cpfg (cpfg's frame starts with U = (0, 0, −1), and its `/` turns L toward that U, so toward −Z). RubberPlant follows cpfg: with the printed matrix, every divergence spiral winds the other way and the 3D trees of Chapter 2 don't match the book (checked against Figs 2.6a and 2.6c, which match line for line with cpfg's roll). So `/` turns L toward −U, and `\` toward +U.

### 5.2 Symbols

When a turtle symbol has parameters, the first parameter overrides the default (ABOP §1.10.3). Extra parameters are ignored, with one warning per module name and parameter count. The value a symbol consumes, whether its parameter or the setting it defaults to, must be finite, and so must the turtle's position; otherwise it's a runtime error, so backends only ever receive finite geometry. Unused parameters (the extra ones, or any parameter of `|`, `{`, `}`) are ignored, even if they aren't finite. The initial width (from the `width` setting or a command-line override) must be finite and non-negative.

| Symbol | Default | With parameter `(a)` | Effect |
|---|---|---|---|
| `F` | move *d*, draw | move *a*, draw | Draw a segment from P to P + a·H. Inside `{ }`, records a vertex. Then applies tropism (§5.5) |
| `f` | move *d* | move *a* | Move without drawing. Inside `{ }`, records a vertex. Then applies tropism (§5.5) |
| `G` **(v0.2)** | move *d*, draw | move *a*, draw | Like `F`, but never records a polygon vertex (ABOP Ch 5, p. 122, Fig 5.4). Applies tropism |
| `.` **(v0.2)** | — | — | Record the current P as a vertex of the innermost open polygon (ABOP Ch 5, p. 122) |
| `$` **(v0.2)** | — | — | Roll to horizontal: rotate around H so that L is horizontal and U points up (ABOP Ch 2, p. 57, Fig 2.6) |
| `%` **(v0.2)** | — | — | Cut. No effect on the turtle: the cut happens in the next derivation step (§4.4) |
| `+` | turn δ | turn *a* | Turn left: R<sub>U</sub>(a) |
| `-` | turn δ | turn *a* | Turn right: R<sub>U</sub>(−a) |
| `&` | pitch δ | pitch *a* | Pitch down: R<sub>L</sub>(a) |
| `^` | pitch δ | pitch *a* | Pitch up: R<sub>L</sub>(−a) |
| `\` | roll δ | roll *a* | Roll left: R<sub>H</sub>(a) |
| `/` | roll δ | roll *a* | Roll right: R<sub>H</sub>(−a) |
| `\|` | — | — | Turn around: R<sub>U</sub>(180°) |
| `[` | — | — | Push the full state |
| `]` | — | — | Pop the state. No line drawn |
| `{` | — | — | Start a new, empty polygon (ABOP p. 127). **(v0.2)** v0.1 also recorded P as the first vertex; it no longer does |
| `}` | — | — | Close and emit a filled polygon |
| `!` | width × (1 − taper/100) | width := *a* (*a* ≥ 0) | Change line width (ABOP Fig 1.25, Appendix B; parametric form from Ch 2). Bare `!` compounds: with `taper = 30`, `! !` gives width × 0.49. ABOP has no increment symbol; grow width with `!(w)` |
| `'` | color + 1 | color := *a*, truncated toward zero | Next color index (ABOP Fig 1.25). The index is a 32-bit signed integer: `'(a)` truncates, then saturates to [−2<sup>31</sup>, 2<sup>31</sup> − 1]; bare `'` stops at 2<sup>31</sup> − 1. How indices map to colors is up to the backend (SVG: a fixed palette that wraps around) |


Every other module is **ignored** by the turtle. That's what makes node-rewriting symbols like `L`, `R`, `X` and `A` work (ABOP §1.4.2).

#### v0.3 & v1.0-P1 turtle modules (generalized cylinders, custom contours & surfaces)

See [`v0.3-organs-animation.md` §3–§4](v0.3-organs-animation.md) and [`v1.0-p1-spec.md` §6.2](v1.0-p1-spec.md#62-custom-2d-contour-splinefs-turtlefs-sweptmeshfs-statsfs) for full sweep, frame-transport, and patch-tessellation rules:

| Symbol | Parameters | Effect |
|---|---|---|
| `StartGC` / `EndGC` | — | Open/close a generalized cylinder swept across `F`/`G` moves (locks contour kind & `Sides` at `StartGC`; `[` automatically forks an active GC and `]` or `EndGC` closes it cleanly). |
| `ContourCircle` / `ContourFlat` | — | Select closed circular (default) or open flat ribbon contour. |
| `ContourCup` / `ContourV` | `[depth]` (default `0.5`) | Select open U-cup or V-fold contour (same-kind `depth` can morph mid-GC). |
| `Contour` **(v1.0-P1)** | `(name)` | Select a prelude-declared custom 2D `contour` (`closed` or `open`); may transition mid-GC with other custom contours or `ContourBlend` of the same `closed`/`open` kind. |
| `ContourBlend` **(v1.0-P1)** | `(c1, c2, t)` | Smoothly morph between two custom `contour`s of the same `closed`/`open` kind by blend factor `t` (clamped to `[0, 1]`) mid-GC. |
| `ScaleContour` | `(sL, sU)` (`>= 0`, default `(1, 1)`) | Multiplicative aspect ratio applied on top of `Width` (`!(w)` / `!`). |
| `ContourSides` | `(n)` (`>= 3`) | Facets around subsequent generalized cylinders (custom contours are uniformly arc-length-resampled to `n` points). |
| `~` + surface `H` | `~H`, `~H(s)`, `~H(sx, sy)`, `~H(sx, sy, sz)` | Instantiate predefined `.s` surface declared via `include H = "path.s";` at `P` in `(-L, H, U)` without moving the turtle. |

*(If `~` is not followed by an `include`-declared surface name, it warns `RP0306` and leaves the following symbol unconsumed. Switching between `closed` and `open` or custom and built-in contours mid-GC warns `RP0305` and is ignored.)*

**(v0.2) Details of the new symbols:**

- **`G`** is `F` minus the polygon vertex. ABOP introduces it in Chapter 5 but Chapter 3 already uses it: Capsella (Fig 3.5) builds its fruit as a polygon on a `G` framework, and Mycelis (L-systems 3.2–3.3) draws dormant branches with it ("G is interpreted here in the same way as F"). It is pulled forward to 0.2 for those figures. lpfg's `g` (`f` without a vertex) isn't added: no figure up to Chapter 3 needs it. Files that used `G` or `.` as plain, non-drawing modules now draw with them.
- **`.`** outside any polygon does nothing, with one warning per drawing. Extra parameters are ignored, like for every turtle symbol.
- **`$`** sets L′ = (**V** × H) / |**V** × H| and U′ = H × L′, with **V** = (0, 1, 0) (ABOP p. 57 gives these formulas). H is unchanged. U′ is the part of **V** perpendicular to H, so it points up. When H is vertical (|**V** × H| < 10<sup>−9</sup>), every L is already horizontal and the formula is undefined; `$` then does nothing, like cpfg's roll-to-horizontal (`@v`), so a roll given to a vertical stem (a divergence angle, for example) is kept. lpfg's `RollToVert` resets L to (−1, 0, 0) instead, which would discard it.
- **`%`** does nothing when drawn. The doomed part of the branch is drawn until the next derivation step removes it (§4.4), as in cpfg and lpfg.

### 5.3 Polygons

**(v0.2)** `{` starts an **empty** polygon: ABOP defines it as "creating an empty current polygon" (p. 127), and cpfg does the same. The turtle's position when `{` is read isn't a vertex unless something records it, which is why ABOP's polygons often start with `{ .`. Between `{` and `}`:
- `f` and `F` moves add their end point as a vertex.
- `F` still draws its segment.
- **(v0.2)** `G` moves and draws, but adds no vertex; `.` adds the current position as a vertex. Together they build a polygon on a framework of lines that aren't its edges (ABOP Ch 5, p. 122, Fig 5.4).
- Every recorded point is a vertex, even if it repeats the previous one; the mesh builder drops such repeats ([`backends.md`](backends.md) §4.3).
- `[` and `]` inside a polygon save and restore the turtle state, but not the vertex list. One polygon is collected per `{`.
- At `}`, the vertex list becomes a filled polygon in the current color.
- Nested `{` starts a new polygon (a stack of polygons).
- `{` and `}` are turtle modules, not structural brackets, so they can be unbalanced. A `}` with no open polygon is ignored, and polygons still open at the end of the string are dropped. Each kind of imbalance gives one warning per drawing, however many times it occurs.

### 5.4 Output

The turtle produces backend-neutral **geometry**:
- `Segment(p0, p1, width, color)`
- `Polygon(vertices, color)`
- `GeneralizedCylinder(sides, sections)` **(v0.3)**
- `Surface(instance)` **(v0.3)**

**(v0.2)** In 3D a segment is an **open cylinder** (a tube without end caps) of diameter `width` from p0 to p1, as in ABOP's own software (cpfg's and lpfg's cylinder line style). Mesh backends tessellate it; the SVG backend draws a line with straight (butt) ends, like the book's figures. Polygons are flat-shaded, two-sided, and may be concave. Widths are in *width units*: pixels for SVG, and world units times a scale factor for mesh backends (ABOP's widths are line widths in pixels, as in Fig 2.6, where a trunk 1 unit long is 10 wide).

Backends (SVG, OBJ, glTF, …) consume this geometry; see [`backends.md`](backends.md). Scale and framing are backend concerns; SVG fits the drawing to the viewport, which replaces ABOP's "decrease *d* between images". SVG line widths are in pixels, so it reserves half the widest line around the drawing; if the image is too small for that, rendering fails rather than clipping.

### 5.5 Tropism (v0.2)

ABOP Ch 2 (p. 58, Fig 2.8, Fig 2.9) bends branches by "slightly rotating the turtle in the direction of a predefined tropism vector **T** after drawing each segment", by α = *e* · |H × **T**|. RubberPlant computes this the way cpfg does (`bend` in `interpret.c`), in two rotations. With **T̂** = **T** / |**T**| and *e* from the settings (§4.7), after every move (`F`, `f` and `G`):

1. **Toward U.** Let *s*<sub>1</sub> = *e* · (**T̂** · U), clamped to [−1, 1], and *c*<sub>1</sub> = √(1 − *s*<sub>1</sub><sup>2</sup>). Then H′ = *c*<sub>1</sub> H + *s*<sub>1</sub> U and U′ = *c*<sub>1</sub> U − *s*<sub>1</sub> H. L is unchanged.
2. **Toward L.** Let *s*<sub>2</sub> = *e* · (**T̂** · L), clamped to [−1, 1], and *c*<sub>2</sub> = √(1 − *s*<sub>2</sub><sup>2</sup>), with the L of step 1 (unchanged). Then H″ = *c*<sub>2</sub> H′ + *s*<sub>2</sub> L and L′ = *c*<sub>2</sub> L − *s*<sub>2</sub> H′. U′ is unchanged.

Each step turns H toward the component of **T̂** along U, then along L, so H turns toward **T**; a negative *e* turns it away. When H is parallel to **T**, both components are zero and nothing happens; *e* = 0 disables tropism.

Notes:
- **Why two rotations.** This is cpfg's computation, and cpfg made ABOP's figures: with it, RubberPlant's Fig 2.8 geometry matches cpfg's segment for segment. (cpfg's frame starts with U = (0, 0, −1); written in RubberPlant's frame, its rotations are the ones above.) A single rotation around H × **T̂** by sin α = *e* · |H × **T̂**| agrees to first order but drifts from cpfg on strong, tilted tropisms (by up to 1.25% of the tree's height on Fig 2.8d). The two-step bend depends slightly on the turtle's roll; that is cpfg's behavior too.
- **No angle unit is involved.** *e* is a plain coefficient, and the formula gives the sine of each bend. For the small bends of ABOP's tables, sin α ≈ α (in radians), which is the book's formula. Nothing in the language is written in radians.
- **Clamped.** cpfg takes the square root of a negative number when *e* · (**T̂** · U) or *e* · (**T̂** · L) exceeds 1 in magnitude; RubberPlant clamps the sine to [−1, 1] instead, so a strong elasticity turns H by at most 90° per step.
- **T is normalized**, as in cpfg and lpfg: the vector gives the direction, and *e* alone gives the strength. ABOP's Table 2.3 vectors are unit vectors anyway.
- **Every move bends, `f` included**, as in cpfg and lpfg. ABOP says "after drawing each segment", but its figures were made with cpfg.
- Order within a move: the segment is emitted (for `F` and `G`) and the polygon vertex recorded (for `F` and `f`), then the frame bends. The bend affects the next move.
- The frame stays orthonormal: each step is a rotation in the plane of two of its vectors.

---

## 6. Book → RubberPlant cheat sheet

| ABOP | RubberPlant |
|---|---|
| `n=5, δ=18°` | `settings { derivations = 5; angle = 18; }` |
| `ω : F` | `axiom: F;` |
| `p1 : F → FF` | `F -> F F;` (no labels) |
| `#define R 1.456` | `let R = 1.456;` (a constant, not a macro) |
| `#ignore: +-F` | `ignore: + - F;` |
| `F` with probability .33 above the arrow | `F : weight .33 -> … weight .33 -> …;` (one rule) |
| `A(t) : t>5 → …` | `A(t) : when t > 5 -> …;` |
| `t=0`, `&`, `\|` in conditions | `t == 0`, `&&`, `\|\|` |
| `A : * → …` | `A -> …;` |
| several rules for `B(x)` with exclusive conditions | `B(x) : when … -> … else -> …;` |
| `FF`, `F1F1F1` (adjacent single letters) | `F F`, separate with spaces |
| `F`<sub>l</sub>, `F`<sub>r</sub> | names `Fl`, `Fr` + `Fl as F;` |
| bold **plant** | name `plant` |
| `/* comment */` | `(* comment *)` |
| one rule per line | every statement ends with `;`; newlines are whitespace |
| `#consider: M S T V` **(v0.2)** | `consider: M S T V;` |
| `→ ε` (empty successor) **(v0.2)** | `-> empty;` |
| indexed symbols `K`<sub>i</sub> `→` `K`<sub>i+1</sub>, `A`<sub>7</sub> **(v0.2)** | parametric `K(i) -> K(i+1);`, `A(7)` |
| `#define r`<sub>1</sub> `0.9`, `d`<sub>1</sub>, `l`<sub>r</sub> **(v0.2)** | `let r1 = 0.9;`, `d1`, `lr` |
| `(t=m)&(c<e)`, `!(t=2)` **(v0.2)** | `t == m && c < e`, `t != 2` |
| `#include K` and `∼K(t)` (predefined surface, Ch 5) **(v0.3)** | `include K = "path.s";` and `~K(t)` |
| tropism **T**, *e* (Table 2.3) **(v0.2)** | `settings { tropism = (0, -1, 0); elasticity = 0.22; }` |

### Worked examples

ABOP L-system 1.7 (parametric):

```
settings { derivations = 4; }
axiom: B(2)A(4,4);
A(x,y) :
    when y <= 3 -> A(x*2, x+y)
    else        -> B(x) A(x/y, 0);
B(x) :
    when x < 1  -> C
    else        -> B(x-1);
```

ABOP Fig 1.30a (acropetal signal):

```
settings { derivations = 6; angle = 22.5; }
ignore: + -;
axiom: Fb[+Fa]Fa[-Fa]Fa[+Fa]Fa;
Fb < Fa -> Fb;
Fa as F;
Fb as F;
```

ABOP Fig 1.31a (Hogeweg & Hesper). The book's symbols `0` and `1` can't be names (names can't start with a digit), so they become `a` and `b`:

```
settings { derivations = 30; angle = 22.5; }
ignore: + - F;
axiom: F b F b F b;
a < a > a -> a;
a < a > b -> b[+F b F b];
a < b > a -> b;
a < b > b -> b;
b < a > a -> a;
b < a > b -> b F b;
b < b > a -> a;
b < b > b -> a;
* < + > * -> -;
* < - > * -> +;
```

ABOP Fig 1.37b (row of trees):

```
settings { derivations = 10; angle = 86; }
let c = 1;
let p = 0.3;
let q = c - p;
let h = (p*q)^0.5;
axiom: F(1,0);
F(x, 0) -> F(x*p,2) + F(x*h,1) - - F(x*h,1) + F(x*q,0);   (* literal pattern for t = 0 *)
F(x, t) -> F(x, t-1);
```

**(v0.2)** ABOP Fig 2.6a (monopodial tree; `$` keeps branch planes horizontal):

```
settings { derivations = 10; }
let r1 = 0.9;     (* contraction ratio for the trunk *)
let r2 = 0.6;     (* contraction ratio for branches *)
let a0 = 45;      (* branching angle from the trunk *)
let a2 = 45;      (* branching angle for lateral axes *)
let d  = 137.5;   (* divergence angle *)
let wr = 0.707;   (* width decrease rate *)
axiom: A(1, 10);
A(l, w) -> !(w) F(l) [ &(a0) B(l*r2, w*wr) ] /(d) A(l*r1, w*wr);
B(l, w) -> !(w) F(l) [ -(a2) $ C(l*r2, w*wr) ] C(l*r1, w*wr);
C(l, w) -> !(w) F(l) [ +(a2) $ B(l*r2, w*wr) ] B(l*r1, w*wr);
```

**(v0.2)** ABOP Fig 2.8a (ternary branching with tropism, Table 2.3 row a):

```
settings {
  derivations = 6;
  tropism = (0, -1, 0);
  elasticity = 0.22;
}
let d1 = 94.74;   (* divergence angle 1 *)
let d2 = 132.63;  (* divergence angle 2 *)
let a  = 18.95;   (* branching angle *)
let lr = 1.109;   (* elongation rate *)
let vr = 1.732;   (* width increase rate *)
axiom: !(1) F(200) /(45) A;
A    -> !(vr) F(50) [ &(a) F(50) A ] /(d1) [ &(a) F(50) A ] /(d2) [ &(a) F(50) A ];
F(l) -> F(l*lr);
!(w) -> !(w*vr);
```

**(v0.2)** ABOP Fig 3.5 (Capsella bursa-pastoris; `.`, `G` and `%`). The number of steps is chosen per example:

```
settings { derivations = 34; angle = 18; }
axiom: I(9) a(13);
a(t) :
    when t > 0  -> [ &(70) L ] /(137.5) I(10) a(t-1)
    when t == 0 -> [ &(70) L ] /(137.5) I(10) A;
A -> [ &(18) u(4) F F I(10) I(5) X(5) K K K K ] /(137.5) I(8) A;
I(t) :
    when t > 0  -> F I(t-1)
    when t == 0 -> F;
u(t) :
    when t > 0  -> &(9) u(t-1)
    when t == 0 -> &(9);
L -> [ { . - F I(7) + F I(7) + F I(7) } ] [ { . + F I(7) - F I(7) - F I(7) } ];
K -> [ & { . + F I(2) - - F I(2) } ] [ & { . - F I(2) + + F I(2) } ] /(90);
X(t) :
    when t > 0  -> X(t-1)
    when t == 0 -> ^(50) [ [ - G G G G + + [ G G G [ + + G { . ] . ] . ] .
                   + + G G G G . - - G G G . - - G . } ] %;
```

**(v0.2)** ABOP L-system 3.3 (Mycelis muralis, model III; `consider:`). `K` is a predefined surface in the book; a stand-in `as` rule draws it:

```
settings { derivations = 49; }   (* the book gives no n for model III; from 49 on, it no longer changes *)
consider: M S T V;
axiom: I(20) F A(0);
S < A(t) -> T V K;
V < A(t) -> T V K;
A(t) :
    when t > 0  -> A(t-1)
    when t == 0 -> M [ +(30) G ] F /(180) A(2);
S < M -> S;
S > T -> T;
T < G -> F A(2);
V < M -> S;
T > V -> W;
W -> V;
I(t) :
    when t > 0  -> I(t-1)
    when t == 0 -> S;
K as [ '(4) { -(45) f +(90) f +(90) f } ];   (* stand-in flower: a red triangle *)
```

---

## 7. Open questions

None.

Not modeled yet (see [`v1.0-battle-plan.md`](v1.0-battle-plan.md) for `v1.0-P2`–`P3C` plans):
- **Spatial fields, obstacles & biomechanics (`v1.0-P2`):** `world { … }` blocks (`world` reserved now), 3D light/soil voxels, space colonization, SDF obstacles, and cantilever biomechanics.
- **PBR materials, strands & morphoelastic organs (`v1.0-P3A`–`P3C`):** `material { … }` blocks (`material` reserved now), vascular-strand bark, GPU instancing, and native leaf/flower/fruit surface generators.
- **Partial L-systems** (ABOP §3.1.1, §3.3): they are nondeterministic and have no geometry. They can be written as `weight` rules plus `as` rules, but the book's diagrams aren't transcribed as examples. The developmental sequences that the book prints in full (the signal example of §3.1.2, the lily-of-the-valley sequence of §3.3.1) are derivation tests instead.
- **L-system schemata** (ABOP §3.1) give topology and timing but no geometry, by design: the book says a schema "must be completed with geometric information" before it can be drawn (p. 68), and does so for the crocus (Fig 3.2). Examples that draw a schema complete it with marked additions, in its productions where nothing else can reach (a branch's angle) and in `as` rules otherwise.
- **Developmental sequences in one image** (Figs 3.5, 3.9, 3.10, 3.14, 3.17 show several stages side by side): handled via `RubberPlant.Viewer` developmental stepping and `sequence` export (**v0.3**, [`v0.3-organs-animation.md`](v0.3-organs-animation.md#53-rubberplantviewer-developmental-stepping--sequence)). Each `.rp` example renders one stage, chosen with `derivations`.
- **Views** (v0.2): backends draw a front view looking down −Z (`RubberPlant.Viewer` provides free 3D cameras and 2×2 `contact-sheet` rendering).

Temporary decisions (may be revisited):
- **Multiple L-systems per file and namespaces**: deferred to Post-`v1.0` scene composition (`P4`).
- **`` ` `` (book's `‘`, Fig 1.26)**: no meaning, not in ABOP's symbol table. Reserved; using it is an error.
- **`#`**: no meaning anywhere; reserved, using it is an error.
- **`seed`**: not part of the language; a host (CLI) parameter.
- **`taper`**: name and 30% default chosen for now (ABOP never gives the decrement amount for `!`).
- **Elasticity is global** (v0.2): a setting, not part of the turtle state.
- **No `g`** (v0.2): lpfg's `f` without a polygon vertex; no figure needs it.

---

## Appendix A. Complete grammar

This appendix is the **authoritative** grammar (`v1.0-P1`, matching [`v1.0-p1-spec.md` §3](v1.0-p1-spec.md#3-exact-ebnf-grammar--two-mode-lexer-specification) and [`Parser.fs`](../src/RubberPlant.Core/Parser.fs)). §2 and §3 explain it piece by piece; if they disagree with this appendix, the appendix wins.

Notation: ISO-style EBNF. `"x"` is a literal, `{ x }` means zero or more, `[ x ]` optional, `( x | y )` alternatives, `? … ?` a prose description. `(* … *)` is an EBNF comment (also our language's comment syntax).

### A.1 Lexical grammar

Characters and trivia:

```ebnf
Letter        = ? any Unicode letter (general category L*) ? ;
Digit         = "0" | "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" ;
Digits        = Digit { Digit } ;
Newline       = "\n" | "\r\n" ;
Space         = " " | "\t" ;

Comment       = "(*" { Comment | CommentChar } "*)" ;         (* nests *)
CommentChar   = ? any character, unless it starts "(*" or "*)" ? ;

Trivia        = Space | Newline | Comment ;    (* between tokens; newlines are never significant *)
```

Tokens shared across modes:

```ebnf
Name          = ( Letter | "_" ) { Letter | Digit | "_" } ;    (* maximal munch *)
Arrow         = "->" ;
```

Reserved names and namespaces:

```ebnf
DeclKeyword    = "settings" | "let" | "fn" | "include" | "ignore" | "consider" | "axiom"
               | "record" | "module" | "curve" | "contour" | "group" | "schedule" ;
RuleKeyword    = "as" | "when" | "else" | "weight" | "at" ;
ScriptKeyword  = "run" | "init" | "finalize" | "repeat" | "forward" | "backward"
               | "do" | "if" | "for" | "in" | "with" | "mut"
               | "return" | "break" | "continue"
               | "produce" | "produce_branch" | "for_children" ;
TypeKeyword    = "float" | "Vec3" ;
StringKeyword  = "empty" ;
FutureReserved = "world" | "material" ;              (* RP0013 everywhere, incl. FieldName *)
SettingName    = "derivations" | "angle" | "step" | "width" | "taper"
               | "tropism" | "elasticity" | "time" | "width_scale" ;
BuiltinName    = "sin" | "cos" | "tan" | "asin" | "acos" | "atan" | "atan2" | "sqrt"
               | "exp" | "log" | "abs" | "floor" | "ceil" | "round" | "min" | "max"
               | "clamp" | "lerp" | "smoothstep"
               | "hash" | "hash2" | "noise3" | "fbm3"
               | "vec3" | "dot" | "cross" | "length" | "normalize" | "rotate_axis"
               | "rand" | "randn" ;
Keyword        = DeclKeyword | RuleKeyword | ScriptKeyword | TypeKeyword | StringKeyword ;
Reserved       = Keyword | FutureReserved | SettingName ;  (* BuiltinName also reserved globally *)
Wildcard       = "_" ;                               (* a lone "_"; only valid as a Pattern *)
FieldName      = Name ;                              (* not Keyword, not FutureReserved, not "_" *)
StringLit      = '"' ? non-empty single-line, NUL-free path ? '"' ; (* only after `include ModuleName =` *)
```

*(Contextual keywords `"closed"` and `"open"` are recognized only immediately after `contour <Ident> =` and are ordinary identifiers everywhere else.)*

Module mode (after `axiom:` / `ignore:` / `consider:`, after `produce`, rule heads/contexts/successors, `for_children` arm patterns):

```ebnf
QueryModule   = "?P" | "?H" ;        (* BP.3.5: not immediately followed by a name char; other `?` forms are errors *)
Symbol        = ? any single character that is not whitespace, Letter, Digit, "_",
                  a Bracket, the Cut, "?", or a ModReserved character ? ;
Bracket       = "[" | "]" ;
Cut           = "%" ;                (* structural, like brackets *)
ContextOp     = "<" | "<<" | ">" | ">>" ;   (* "<<" matched before "<"; ">>" before ">" in Head *)
ModReserved   = "(" | ")" | "," | "#" | ":" | "<" | ">" | "*" | "=" | ";" | "`" ;
                (* "(" ")" "," ":" "<" ">" "*" ";" are punctuation;
                   "#" "=" "`" have no meaning and are errors;
                   at item start inside `group { ... }` or arm start inside `for_children { ... }`,
                   "}" closes the enclosing block instead of lexing as a Symbol *)
```

Expression & statement modes:

```ebnf
Number        = ( Digits [ "." Digits ] | "." Digits ) [ Exponent ] ;
Exponent      = ( "e" | "E" ) [ "+" | "-" ] Digits ;
Ident         = Name ;               (* not Reserved, not a lone "_" *)
Operator      = "+" | "-" | "*" | "/" | "%" | "^"
              | "<" | "<=" | ">" | ">=" | "==" | "!="
              | "!" | "&&" | "||" ;
AssignOp      = "=" | "+=" | "-=" | "*=" | "/=" ;          (* statements only; rejected in Expr as RP0005 *)
RangeOp       = ".." ;                                     (* `for` ranges; "." postfix does not match before "." *)
ArmArrow      = "=>" ;                                     (* `for_children` arms only *)
ExprReserved  = "=" | "+=" | "-=" | "*=" | "/=" | "&" | "|" | "#" ;
Punct         = "(" | ")" | "{" | "}" | "[" | "]" | "," | ":" | ";" | "." ;
```

Unicode normalization, applied before tokenizing (outside comments):

```ebnf
(* "→" ⇒ "->"   "−" (U+2212) ⇒ "-"   "∧" ⇒ "^"   "∼" ⇒ "~"
   "’" (U+2019) ⇒ "'"   "‘" (U+2018) ⇒ "`" (reserved, error)
   "≤" ⇒ "<="   "≥" ⇒ ">="   "≠" ⇒ "!="   "−=" ⇒ "-=" *)
```

### A.2 Syntactic grammar

File structure & prelude:

```ebnf
File            = { Prelude } { TopRule } EndOfFile ;
Prelude         = Settings | Let | Fn | Include | Ignore | Consider
                | RecordDecl | ModuleDecl | CurveDecl | ContourDecl
                | ScheduleDecl | Axiom ;
TopRule         = GroupDecl | Rule ;

TypeName        = "float" | "Vec3" | Ident ;

Settings        = "settings" "{" { SettingEntry } "}" ;
SettingEntry    = ScalarKey "=" Expr ";"
                | VectorKey "=" ( Vector | Expr ) ";" ;    (* legacy 3-tuple `(x, y, z)` + Vec3 Expr *)
ScalarKey       = "derivations" | "angle" | "step" | "width" | "taper"
                | "elasticity" | "time" | "width_scale" ;
VectorKey       = "tropism" ;
Vector          = "(" Expr "," Expr "," Expr ")" ;

Let             = "let" Ident "=" Expr ";" ;

Fn              = "fn" Ident "(" FnParam { "," FnParam } ")"
                  ( "=" Expr ";" | "{" { FnStmt } "}" ) ;
FnParam         = Ident [ ":" TypeName ] ;

RecordDecl      = "record" Ident "{" RecordField { RecordField } "}" ;
RecordField     = FieldName ":" TypeName ";" ;

ModuleDecl      = "module" Ident "(" TypeName { "," TypeName } ")" ";" ;

CurveDecl       = "curve" Ident "=" "[" Pair { "," Pair } [ "," ] "]" ";" ;
ContourDecl     = "contour" Ident "=" ( "closed" | "open" )
                  "[" Pair { "," Pair } [ "," ] "]" ";" ;
Pair            = "(" Expr "," Expr ")" ;

ScheduleDecl    = "schedule" "{" [ InitBlock ] RepeatDeriv [ FinalizeBlock ] "}" ;
InitBlock       = "init" "{" ScheduleStmt { ScheduleStmt } "}" ;
RepeatDeriv     = "repeat" "derivations" "{" ScheduleStmt { ScheduleStmt } "}" ;
FinalizeBlock   = "finalize" "{" ScheduleStmt { ScheduleStmt } "}" ;
ScheduleStmt    = "run" Ident ";"
                | "repeat" NoRecExpr "{" ScheduleStmt { ScheduleStmt } "}" ;

Include         = "include" ModuleName "=" StringLit ";" ;
Ignore          = "ignore" ":" ModuleName { ModuleName } ";" ;
Consider        = "consider" ":" ModuleName { ModuleName } ";" ;
Axiom           = "axiom" ":" ActualString ";" ;
```

Module strings:

```ebnf
ModuleName      = Name | Symbol | QueryModule ;  (* Name: not Reserved, not a BuiltinName, not a lone "_" *)

ActualString    = "empty" | ActualElem { ActualElem } ;      (* axioms, production successors, `produce` in `-> do` *)
ActualElem      = ActualModule | "[" { ActualElem } "]" | "%" ;
InterpString    = "empty" | InterpElem { InterpElem } ;      (* `as` successors & `produce` in `as do`: no cut *)
InterpElem      = ActualModule | "[" { InterpElem } "]" ;
ActualModule    = ModuleName [ "(" Expr { "," Expr } ")" ] ;

LeftContext     = LeftElem { LeftElem } ;
LeftElem        = FormalModule | "*" ;
RightContext    = RightElem { RightElem } ;
RightElem       = FormalModule | "*" | "[" RightContext "]" ;

FormalModule    = ModuleName [ "(" Pattern { "," Pattern } ")" ] ;
Pattern         = Ident | [ "-" ] Number | Wildcard ;
```

Groups & rules:

```ebnf
GroupDecl       = "group" Ident [ "forward" | "backward" ] "{"
                  [ Ignore | Consider ]
                  { Production }
                  "}" ;

Rule            = Production | TimedProduction | Interpretation ;

Head            = [ LeftContext ( "<" | "<<" ) ] FormalModule
                  [ ( ">" | ">>" ) RightContext ] ;

Production      = Head "->" "do" "{" { ProdStmt } "}"        (* no trailing `;` *)
                | Head "->" ActualString ";"
                | Head ":" ProdBranches ";" ;                (* `:` rules strictly module-string-only *)

TimedProduction = ModuleName "at" Expr "->" ActualString ";" ;

ProdBranches    = GuardBranch { GuardBranch } [ ProdElse ]
                | GWeightBranch { GWeightBranch } [ ProdElse ]
                | { GWeightBranch } UWeightBranch { WeightBranch } ;
GuardBranch     = "when" Expr "->" ActualString ;
GWeightBranch   = "when" Expr "weight" Expr "->" ActualString ;
UWeightBranch   = "weight" Expr "->" ActualString ;
WeightBranch    = GWeightBranch | UWeightBranch ;
ProdElse        = "else" "->" ActualString ;

Interpretation  = Head "as" "do" "{" { InterpStmt } "}"      (* no trailing `;` *)
                | Head "as" InterpString ";"
                | Head ":" InterpBranches ";" ;
InterpBranches  = InterpGuard { InterpGuard } [ InterpElse ] ;
InterpGuard     = "when" Expr "as" InterpString ;
InterpElse      = "else" "as" InterpString ;
```

Statements (parameterized by block kind $S \in \{\text{FnStmt}, \text{ProdStmt}, \text{InterpStmt}\}$):

```ebnf
BaseStmt(S)     = "let" [ "mut" ] Ident "=" Expr ";"
                | LValue AssignOp Expr ";"
                | "if" NoRecExpr "{" { S } "}"
                  { "else" "if" NoRecExpr "{" { S } "}" }
                  [ "else" "{" { S } "}" ]
                | "for" Ident "in" NoRecExpr ".." NoRecExpr "{" { S } "}"
                | "break" ";"
                | "continue" ";" ;

LValue          = Ident { "." FieldName } ;
AssignOp        = "=" | "+=" | "-=" | "*=" | "/=" ;

FnStmt          = BaseStmt(FnStmt) | "return" Expr ";" ;
ProdStmt        = BaseStmt(ProdStmt)
                | "produce" ActualString ";"
                | "produce_branch" "{" { ProdStmt } "}"
                | "for_children" "{" ChildArm { ChildArm } "}" ;
InterpStmt      = BaseStmt(InterpStmt)
                | "produce" InterpString ";"                 (* no `%` cut *)
                | "produce_branch" "{" { InterpStmt } "}" ;

ChildArm        = ( FormalModule | "*" ) "=>" "{" { ProdStmt } "}" ;
```

Expressions (lowest to highest precedence; `NoRecExpr` is identical to `Expr` except top-level `Ident "{" … "}"` record literals are omitted from `Atom`, still allowed inside `"(" Expr ")"`):

```ebnf
Expr            = Or ;
Or              = And { "||" And } ;
And             = Not { "&&" Not } ;
Not             = "!" Not | Rel ;
Rel             = Add [ RelOp Add ] ;                        (* non-associative *)
RelOp           = "<" | "<=" | ">" | ">=" | "==" | "!=" ;
Add             = Mul { ( "+" | "-" ) Mul } ;
Mul             = Unary { ( "*" | "/" | "%" ) Unary } ;
Unary           = "-" Unary | Pow ;
Pow             = Postfix [ "^" Unary ] ;                    (* right-assoc; -2^2 = -4 *)
Postfix         = Atom { "." FieldName
                       | "with" "{" FieldAssign { FieldAssign } "}" } ;
FieldAssign     = FieldName "=" Expr ";" ;

Atom            = Number
                | Ident "(" [ Expr { "," Expr } ] ")"        (* built-in / `fn` / `curve` call *)
                | Ident "{" FieldAssign { FieldAssign } "}"  (* named record literal; omitted in NoRecExpr *)
                | Ident
                | "(" Expr ")"
                | IfExpr ;

IfExpr          = "if" NoRecExpr "{" Expr "}"
                  { "else" "if" NoRecExpr "{" Expr "}" }
                  "else" "{" Expr "}" ;
```

### A.3 Constraints outside the grammar

These can't be expressed in a context-free grammar. They're checked after parsing, or at evaluation time.

**After parsing (compile-time errors):**
- **Prelude counts:** exactly one `axiom:` (its string may be `empty`); at most one `settings` block; at most one file-level `ignore:` or `consider:` (never both); at most one `schedule` block (and at most one `init`, `repeat derivations`, and `finalize` inside it).
- **Prelude before rules/groups:** a prelude statement after the first rule or `group` is an error ("declaration after rules").
- **Settings keys:** each key at most once. `tropism` requires a `(float, float, float)` tuple or constant `Vec3` expression (`RP0128`); all other keys require constant `float` expressions.
- **Reserved words & global namespace:** `Reserved` and `BuiltinName` are never a module, `let`, `fn`, `record`, `curve`, `contour`, `group`, parameter, or local variable name. Outside `FieldName`, every name has a single unique role (`RP0101`).
- **Source-order prelude visibility:** `let`, `fn`, `record`, `module`, `curve`, and `contour` are visible strictly after their source position in the prelude (including in `axiom:`, forbidding self-recursive `record`s and `fn`s, `RP0104`/`RP0127`/`RP0139`).
- **Static typing & flat-slot caps:** All expressions, `if`/`else` branches, `fn` `return`s, `AssignOp`s, record field initializers/updates, and module arguments must type-check (`RP0128`–`RP0130`). Each `record`, declared `module`, and `fn` parameter list is capped at `128` flat float slots; each rule/`fn` frame is capped at `1024` flat float slots (`RP0132`).
- **Typed modules (`module`):** Declared modules have one fixed signature across the file and cannot name identifier turtle modules or `include` surfaces (`RP0138`). Undeclared modules accept `float` arguments only (`RP0138`).
- **Local mutability & control flow:** Nested local shadowing is forbidden (`RP0140`). Assignments (`=`, `+=`, `-=`, `*=`, `/=`) require a `let mut` root (`RP0141`). Block `fn`s require definite `return expr;` on every path; `return` is forbidden outside block `fn`s; `break`/`continue` are forbidden outside `for`/`for_children` (`RP0142`).
- **Curves & contours:** `curve` requires `2..1024` finite knots with strictly increasing `x` and finite PCHIP slopes/tangents (`RP0133`). `contour` requires `2..512` (`open`) or `3..512` (`closed`) finite points with positive arc length, non-zero area (`closed`), and non-degenerate relative centripetal chords (`RP0134`). `Contour`/`ContourBlend` require valid contour names (matching `closed`/`open` kind in `ContourBlend`) and cannot appear in rule heads or formal patterns (`RP0134`).
- **Seeded RNG placement:** `rand` and `randn` are allowed only in `->` production successors and `-> do { … }` bodies (`RP0135`).
- **FIT & scheduling:** `group` and `schedule` are strictly coupled (`RP0137`): if either is present, a `schedule` is required, all `->` productions must live inside named `group`s, `as` rules remain top-level, and every `run` must target a declared `group` (`RP0308` warns on unused groups). `<<` is valid only in `forward` groups; `>>` and `for_children` only in `backward` groups; nested `for_children` is forbidden (`RP0136`); `<<` and `>>` cannot appear in the same head (`RP0030`). Nested `repeat <expr>` counts must fold to a finite non-negative integer `<= Int32.MaxValue` (`RP0137`).
- **(v0.3) `include`:** surface names are unique and valid module names (never a keyword, builtin, setting, turtle module, or query module `?P`/`?H`).
- **(v0.3) Timed DOL-systems:** `at` rules and `settings { time = …; }` are mutually exclusive with discrete `->` rules, `settings { derivations = …; }`, `group`, and `schedule` (`RP0120`/`RP0123`); `at` rules cannot use `do { … }` or `<<`/`>>` (`RP0024`), and `rand`/`randn` are forbidden in `at` models (`RP0135`), while pure `v1.0-P1` prelude declarations and `as do { … }` are permitted.
- **(BP.3.5) Query modules (`?P`, `?H`):** strict arity 3 in `axiom:`, production heads/contexts/successors, and `as` left contexts; disallowed as `as` predecessors, `as` right contexts, `as` successors, or anywhere in timed models.

**At evaluation time (runtime errors):**
- Weights are finite and non-negative, and at least one eligible weight is positive.
- Turtle parameters are finite, `!(w)` has *w* ≥ 0, `ScaleContour(sL, sU)` has `sL, sU >= 0`, `ContourSides(n)` truncates to `>= 3`, `ContourBlend` `t` is finite (clamped to `[0, 1]`), and the turtle's position stays finite (including during `?P`/`?H` query passes).
- No division by zero (`RP0201`), no NaN results (`RP0202`), no built-in/range domain errors (`RP0209`: `clamp` `lo > hi`, `smoothstep` `edge0 >= edge1`, `normalize(0)`, `rotate_axis(_, 0, _)`, non-finite `hash`/`hash2`/`noise3`/`fbm3`, `fbm3` `octaves` not integer in `[1, 16]`, `rand` `lo > hi`, `randn` `sigma < 0`, `for` non-integer/non-finite bounds or `|bound| > 2^53 - 1`).
- Deterministic resource caps (`RP0206`/`RP0207`/`RP0210`): `MaxModules` (default `1_000_000`), `MaxPrimitives` (default `250_000`), `MaxPasses` (default `10_000`), user `fn` call depth `64`, `10_000` `fn` calls per top-level expression, shared `10_000` `for`-loop iterations per firing/eval, and per-pass `for_children` visit budget.
- `taper` is in `[0, 100]`; `derivations` is a non-negative integer; `width` is finite and non-negative; `time` **(v0.3)** is finite and non-negative; `width_scale` **(v0.3)** is finite and positive; `elasticity` and the components of `tropism` are finite, and `tropism` isn't the zero vector; the host-supplied seed is an integer with `|seed| <= 2^53 - 1`.

### A.4 Parsing notes

- **Lexer modes.** Module mode, expression mode, and statement mode tokenize differently (§2.3). The parser drives every switch deterministically from grammar position.
- **Lookahead.** `GuardBranch` and `GWeightBranch` share `"when" Expr` (decided on `->` vs `weight`), and `VectorKey` settings peek speculatively for `( Expr ,` to distinguish legacy 3-tuples from `Vec3` expressions. `NoRecExpr` keeps `if`, `for`, and `schedule` `repeat` headers LL(1).
- **No line sensitivity.** Newlines are trivia everywhere.
- **`(*`** always opens a nested block comment in every mode. It can't start anything valid in the grammar.
