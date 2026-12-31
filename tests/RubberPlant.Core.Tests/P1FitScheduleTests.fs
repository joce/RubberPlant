module RubberPlant.Tests.P1FitScheduleTests

open System
open System.Diagnostics
open Expecto
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Tests.TestUtil

let private compileOk (src: string) =
    match Pipeline.compile src with
    | Ok r -> r
    | Error ds -> failtestf "expected compile Ok, got:\n%s" (formatDiags ds)

let private compileErr (src: string) =
    match Pipeline.compile src with
    | Ok _ -> failtest "expected compile Error, got Ok"
    | Error ds -> ds

let private expectCompileCodes (expected: string list) (src: string) =
    let ds = compileErr src
    let actual = ds |> List.filter Diagnostic.isError |> List.map _.Code

    if actual <> expected then
        failtestf "expected codes %A, got %A:\n%s" expected actual (formatDiags ds)

let private expectCompileHasCode (code: string) (src: string) =
    let ds = compileErr src
    let actual = ds |> List.filter Diagnostic.isError |> List.map _.Code

    if not (List.contains code actual) then
        failtestf "expected code %s among %A:\n%s" code actual (formatDiags ds)

let private deriveFormattedWith (limits: Limits) (src: string) =
    let m, ws = compileOk src

    match Derivation.deriveWithTrace limits m with
    | Ok(s, trace) -> m, ws, Model.formatLString m s, trace
    | Error ds -> failtestf "expected derive Ok, got:\n%s" (formatDiags ds)

let private deriveFormatted (src: string) = deriveFormattedWith Limits.defaults src

let private deriveErrWith (limits: Limits) (src: string) =
    let m, _ = compileOk src

    match Derivation.deriveWith limits m with
    | Ok s -> failtestf "expected derive Error, got Ok: %s" (Model.formatLString m s)
    | Error ds -> ds

// ------------------------------------------------------------------ Parser & Checker

let private parserAndCheckerTests =
    testList
        "Parser & Checker (FIT & schedule)"
        [ test "parses << and >> heads and rejects << + >> in the same rule head (RP0030)" {
              let ast =
                  parseOk
                      """
schedule {
  repeat derivations {
    run fwd;
    run bwd;
  }
}
axiom: A B C;
group fwd forward {
  A << B > C -> B;
}
group bwd backward {
  A < B >> [ C ] -> B;
}
"""

              let groups =
                  ast
                  |> List.choose (function
                      | Group g -> Some g
                      | _ -> None)

              Expect.equal groups.Length 2 "two groups"
              Expect.equal groups[0].Dir Forward "fwd direction"
              Expect.equal groups[1].Dir Backward "bwd direction"

              let h0 = Rule.head groups[0].Rules[0]
              Expect.equal h0.LeftKind NewContext "fwd LeftKind = NewContext"
              Expect.equal h0.RightKind OldContext "fwd RightKind = OldContext"

              let h1 = Rule.head groups[1].Rules[0]
              Expect.equal h1.LeftKind OldContext "bwd LeftKind = OldContext"
              Expect.equal h1.RightKind NewContext "bwd RightKind = NewContext"

              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "A << B >> C -> D;"
          }

          test "schedule parsing: init, repeat derivations, finalize, nested repeat NoRecExpr, and error codes" {
              let src =
                  """
let k = 2;
record Cfg { n: float; }
schedule {
  init { run setup; }
  repeat derivations {
    repeat k { run tick; }
    repeat (Cfg { n = 1; }).n { run tick; }
  }
  finalize { run fin; }
}
axiom: A;
group setup { A -> B; }
group tick { B -> C; }
group fin { C -> D; }
"""

              let m0, ws, out0, _ = deriveFormatted src
              Expect.isEmpty ws "no warnings"
              Expect.equal out0 "B" "init + finalize (0 repeat cycles) at derivations=0"
              let m1 = { m0 with Settings = { m0.Settings with Derivations = 1 } }
              let out1 = Expect.wantOk (Derivation.derive m1) "derive at derivations=1"
              Expect.equal (Model.formatLString m1 out1) "D" "init + repeat + finalize at derivations=1"

              // Missing repeat derivations -> RP0030
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { init { run g; } } axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { } axiom: A;"

              // Empty blocks -> RP0030
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { init { } repeat derivations { run g; } } axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { repeat derivations { } } axiom: A;"
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { repeat derivations { run g; } finalize { } } axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { repeat derivations { repeat 2 { } } } axiom: A;"

              // Out-of-order sections -> RP0030
              expectCompileCodes
                  [ Codes.InvalidGroupOrSchedule ]
                  "schedule { repeat derivations { run g; } init { run g; } } axiom: A; group g { A -> B; }"

              expectCompileCodes
                  [ Codes.InvalidGroupOrSchedule ]
                  "schedule { finalize { run g; } repeat derivations { run g; } } axiom: A; group g { A -> B; }"

              // Duplicate init / repeat derivations / finalize / schedule -> RP0131
              expectCompileCodes
                  [ Codes.DuplicateDeclaration ]
                  "schedule { init { run g; } init { run g; } repeat derivations { run g; } } axiom: A; group g { A -> B; }"

              expectCompileCodes
                  [ Codes.DuplicateDeclaration ]
                  "schedule { repeat derivations { run g; } repeat derivations { run g; } } axiom: A; group g { A -> B; }"

              expectCompileCodes
                  [ Codes.DuplicateDeclaration ]
                  "schedule { repeat derivations { run g; } finalize { run g; } finalize { run g; } } axiom: A; group g { A -> B; }"

              expectCompileCodes
                  [ Codes.DuplicateDeclaration ]
                  """
schedule { repeat derivations { run g; } }
schedule { repeat derivations { run g; } }
axiom: A;
group g { A -> B; }
"""

              // Missing `;` recovery before schedule and group -> RP0002
              expectCompileCodes [ Codes.MissingSemicolon ] "axiom: A\nschedule { repeat derivations { run g; } }\ngroup g { A -> B; }"
              expectCompileCodes [ Codes.MissingSemicolon ] "schedule { repeat derivations { run g; } }\naxiom: A\ngroup g backward { A -> B; }"
              expectCompileCodes [ Codes.MissingSemicolon ] "schedule { repeat derivations { run g } }\naxiom: A;\ngroup g { A -> B; }"
          }

          test "group parsing: default forward, } closes group & for_children, rejects as/at/bad direction, local filter errors" {
              // Default direction is Forward; empty group is valid; polygon `{ ... }` inside rule works while `}` closes group.
              let src =
                  """
settings { derivations = 1; }
schedule {
  repeat derivations {
    run g1;
    run empty_g;
    run bwd;
  }
}
axiom: A;
group g1 {
  A -> { F. F. };
}
group empty_g { }
group bwd backward {
  F -> do {
    for_children {
      * => { }
    }
    produce F;
  }
}
"""

              let m, ws = compileOk src
              Expect.isEmpty ws "no warnings"
              Expect.equal m.Groups[0].Dir Forward "default group dir is Forward"
              Expect.equal m.Groups[1].Rules.Length 0 "empty group ok"
              Expect.equal m.Groups[2].Dir Backward "backward group dir"

              // `}` at start of group closes group immediately (so `-> F;` outside is syntax error)
              expectCompileHasCode Codes.Syntax "schedule { repeat derivations { run g; } } axiom: A; group g { } -> F; }"

              // `}` at start of for_children closes for_children immediately -> empty arms (RP0032)
              expectCompileCodes
                  [ Codes.InvalidForChildren ]
                  """
schedule { repeat derivations { run g; } }
axiom: A;
group g backward {
  A -> do {
    for_children { } => { produce A; } }
    produce A;
  }
}
"""

              // Invalid direction / as / at inside group -> RP0030
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { repeat derivations { run g; } } axiom: A; group g sideways { A -> B; }"
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { repeat derivations { run g; } } axiom: A; group g { A as F; }"
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { repeat derivations { run g; } } axiom: A; group g { A at 1 -> B; }"

              // Group-local duplicate/mixed ignore/consider -> RP0115/RP0116/RP0117, and filter after rule -> RP0030
              expectCompileCodes [ Codes.DuplicateIgnore ] "schedule { repeat derivations { run g; } } axiom: A; group g { ignore: +; ignore: -; A -> B; }"
              expectCompileCodes [ Codes.DuplicateConsider ] "schedule { repeat derivations { run g; } } axiom: A; group g { consider: A; consider: B; A -> B; }"
              expectCompileCodes [ Codes.IgnoreAndConsider ] "schedule { repeat derivations { run g; } } axiom: A; group g { ignore: +; consider: A; A -> B; }"
              expectCompileCodes [ Codes.IgnoreAndConsider ] "schedule { repeat derivations { run g; } } axiom: A; group g { consider: A; ignore: +; A -> B; }"
              expectCompileCodes [ Codes.InvalidGroupOrSchedule ] "schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; ignore: +; }"

              // for_children syntax errors (RP0032 / RP0029)
              expectCompileCodes [ Codes.InvalidForChildren ] "schedule { repeat derivations { run g; } } axiom: A; group g backward { A -> do { for_children { } produce A; } }"
              expectCompileCodes [ Codes.InvalidForChildren ] "schedule { repeat derivations { run g; } } axiom: A; group g backward { A -> do { for_children { B { } } produce A; } }"
              expectCompileCodes [ Codes.InvalidForChildren ] "schedule { repeat derivations { run g; } } axiom: A; group g backward { A -> do { for_children { B => produce A; } produce A; } }"
              expectCompileCodes [ Codes.InvalidForChildren ] "axiom: A; A as do { for_children { * => { } } produce F; }"
              expectCompileCodes [ Codes.InvalidBlock ] "fn f(x) { for_children { * => { } } return x; } axiom: A;"
          }

          test "checker: prelude order, single-namespace clashes, strict coupling, direction rules, UnusedGroup, timed exclusion" {
              // schedule after rules/group -> RP0113
              expectCompileHasCode
                  Codes.DeclarationAfterRules
                  """
axiom: A;
group g { A -> B; }
schedule { repeat derivations { run g; } }
"""

              // axiom after group -> RP0113
              expectCompileHasCode
                  Codes.DeclarationAfterRules
                  """
schedule { repeat derivations { run g; } }
group g { A -> B; }
axiom: A;
"""

              // group name clashes with module, let, fn, record, builtin, local, duplicate group
              expectCompileHasCode Codes.NamespaceClash "schedule { repeat derivations { run A; } } axiom: A; group A { A -> B; }"
              expectCompileHasCode Codes.NamespaceClash "let g = 1; schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; }"
              expectCompileHasCode Codes.NamespaceClash "fn g(x) = x; schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; }"
              expectCompileHasCode Codes.NamespaceClash "record g { x: float; } schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; }"
              expectCompileHasCode Codes.NamespaceClash "schedule { repeat derivations { run sin; } } axiom: A; group sin { A -> B; }"
              expectCompileHasCode Codes.DuplicateDeclaration "schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; } group g { B -> C; }"

              // Strict group/schedule coupling -> RP0137
              expectCompileCodes [ Codes.InvalidSchedule ] "axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.InvalidSchedule ] "schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; } B -> C;"
              expectCompileCodes [ Codes.InvalidSchedule ] "schedule { repeat derivations { run missing; } } axiom: A; group g { A -> B; }"

              // `as` rules remain top-level in scheduled files (valid!)
              let mWithAs, wsWithAs =
                  compileOk
                      """
schedule { repeat derivations { run g; } }
axiom: A;
group g { A -> B; }
B as F;
"""

              Expect.isEmpty wsWithAs "no warnings for scheduled file with top-level as rule"
              Expect.equal mWithAs.Interpretations.Length 1 "one interpretation rule"

              // Direction rules -> RP0136
              expectCompileCodes [ Codes.InvalidContextDirection ] "axiom: A B; A << B -> C;"
              expectCompileCodes [ Codes.InvalidContextDirection ] "axiom: A B; A >> B -> C;"
              expectCompileCodes [ Codes.InvalidContextDirection ] "axiom: A B; A << B as F;"
              expectCompileCodes [ Codes.InvalidContextDirection ] "axiom: A B; A >> B as F;"
              expectCompileCodes
                  [ Codes.InvalidContextDirection ]
                  "schedule { repeat derivations { run g; } } axiom: A B; group g backward { A << B -> C; }"

              expectCompileCodes
                  [ Codes.InvalidContextDirection ]
                  "schedule { repeat derivations { run g; } } axiom: A B; group g forward { A >> B -> C; }"

              expectCompileCodes
                  [ Codes.InvalidContextDirection ]
                  "schedule { repeat derivations { run g; } } axiom: A; group g forward { A -> do { for_children { * => { } } produce A; } }"

              expectCompileCodes
                  [ Codes.InvalidContextDirection ]
                  "axiom: A; A -> do { for_children { * => { } } produce A; }"

              expectCompileCodes
                  [ Codes.InvalidContextDirection ]
                  """
schedule { repeat derivations { run g; } }
axiom: A;
group g backward {
  A -> do {
    for_children {
      * => {
        for_children { * => { } }
      }
    }
    produce A;
  }
}
"""

              // Schedule repeat count validation: rand -> RP0135, negative/fractional/overflow -> RP0137, non-float -> RP0128, forward let -> RP0104
              expectCompileHasCode Codes.RandNotAllowed "schedule { repeat derivations { repeat rand(1, 2) { run g; } } } axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.InvalidSchedule ] "schedule { repeat derivations { repeat -1 { run g; } } } axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.InvalidSchedule ] "schedule { repeat derivations { repeat 1.5 { run g; } } } axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.InvalidSchedule ] "schedule { repeat derivations { repeat 3000000000 { run g; } } } axiom: A; group g { A -> B; }"
              expectCompileCodes [ Codes.TypeMismatch ] "schedule { repeat derivations { repeat vec3(1, 0, 0) { run g; } } } axiom: A; group g { A -> B; }"
              expectCompileHasCode Codes.LetUsedBeforeDefinition "schedule { repeat derivations { repeat k { run g; } } } let k = 2; axiom: A; group g { A -> B; }"

              // UnusedGroup RP0308: warned when unreferenced, NOT warned when referenced under derivations=0 or repeat 0
              let _, wsUnused =
                  compileOk
                      """
schedule { repeat derivations { run used_g; } }
axiom: A;
group used_g { A -> B; }
group dead_g { B -> C; }
"""

              Expect.equal (wsUnused |> List.map _.Code) [ Codes.UnusedGroup ] "RP0308 on dead_g"

              let _, wsZero =
                  compileOk
                      """
settings { derivations = 0; }
schedule {
  repeat derivations {
    repeat 0 { run g; }
  }
}
axiom: A;
group g { A -> B; }
"""

              Expect.isEmpty wsZero "no false RP0308 under derivations=0 or repeat 0"

              // Per-group lintUnreachable: identical predecessors in different groups do NOT warn; duplicate inside one group DOES warn.
              let _, wsReach =
                  compileOk
                      """
schedule { repeat derivations { run g1; run g2; } }
axiom: A;
group g1 { A -> B; }
group g2 { A -> C; A -> D; }
"""

              Expect.equal (wsReach |> List.map _.Code) [ Codes.UnreachableRule ] "per-group RP0301 only inside g2"

              // Timed + group / schedule -> RP0120
              expectCompileHasCode
                  Codes.MixedTimedAndDiscrete
                  """
settings { time = 1; }
schedule { repeat derivations { run g; } }
axiom: A(0);
group g { A(x) -> A(x); }
"""

              expectCompileHasCode
                  Codes.MixedTimedAndDiscrete
                  """
schedule { repeat derivations { run g; } }
axiom: A(0);
group g { A(x) -> A(x); }
A at 1 -> A(0);
"""
          }

          test "for_children arm type-checking: module schemas, Contour rejected, shadowing, immutability, disjoint sibling reuse, slot cap" {
              // Typed module arm + disjoint sibling reuse of binding name `v`
              let srcOk =
                  """
settings { derivations = 1; }
record Seg { w: float; }
module I(Seg);
module L(float);
schedule { repeat derivations { run bwd; } }
axiom: I(Seg { w = 0; }) [ I(Seg { w = 2; }) ] [ L(3) ];
group bwd backward {
  I(s) -> do {
    let mut sum = 0;
    for_children {
      I(v) => { sum += v.w; }
      L(v) => { sum += v; }
    }
    if sum > 0 {
      produce I(s with { w = sum; });
    } else {
      produce I(s);
    }
  }
}
"""

              let _, ws, out, _ = deriveFormatted srcOk
              Expect.isEmpty ws "clean compile"
              Expect.equal out "I(Seg { w = 5; })[I(Seg { w = 2; })][L(3)]" "disjoint sibling arms reuse name and slots"

              // Wrong logical arity in for_children arm -> RP0138
              expectCompileCodes
                  [ Codes.UndeclaredTypedModule ]
                  """
record Seg { w: float; }
module I(Seg);
schedule { repeat derivations { run bwd; } }
axiom: I(Seg { w = 1; });
group bwd backward {
  I(s) -> do {
    for_children { I(a, b) => { } }
    produce I(s);
  }
}
"""

              // Numeric literal on non-float param in for_children arm -> RP0128
              expectCompileCodes
                  [ Codes.TypeMismatch ]
                  """
record Seg { w: float; }
module I(Seg);
schedule { repeat derivations { run bwd; } }
axiom: I(Seg { w = 1; });
group bwd backward {
  I(s) -> do {
    for_children { I(1) => { } }
    produce I(s);
  }
}
"""

              // Contour / ContourBlend in for_children arm -> RP0134
              expectCompileCodes
                  [ Codes.InvalidContour ]
                  """
schedule { repeat derivations { run bwd; } }
axiom: A;
group bwd backward {
  A -> do {
    for_children { Contour(c) => { } }
    produce A;
  }
}
"""

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  """
schedule { repeat derivations { run bwd; } }
axiom: A;
group bwd backward {
  A -> do {
    for_children { ContourBlend(a, b, t) => { } }
    produce A;
  }
}
"""

              // Shadowing outer param or local -> RP0140
              expectCompileCodes
                  [ Codes.LocalShadowing ]
                  """
schedule { repeat derivations { run bwd; } }
axiom: A(1);
group bwd backward {
  A(x) -> do {
    for_children { B(x) => { } }
    produce A(x);
  }
}
"""

              // Mutating immutable for_children binding -> RP0141
              expectCompileCodes
                  [ Codes.ImmutableAssignment ]
                  """
schedule { repeat derivations { run bwd; } }
axiom: A(1);
group bwd backward {
  A(x) -> do {
    for_children { B(c) => { c = 2; } }
    produce A(x);
  }
}
"""

              // Exceeding MaxFrameSlots = 1024 inside for_children arm -> RP0132
              let fields128 =
                  [ for i in 0..127 -> $"f%d{i}: float;" ] |> String.concat " "

              let inits128 =
                  [ for i in 0..127 -> $"f%d{i} = 0;" ] |> String.concat " "

              let locals7 =
                  [ for i in 0..6 -> $"let b%d{i} = r;" ] |> String.concat "\n"

              let overflowSrc =
                  $"""
record Big {{ %s{fields128} }}
module M(Big);
schedule {{ repeat derivations {{ run bwd; }} }}
axiom: M(Big {{ %s{inits128} }});
group bwd backward {{
  M(r) -> do {{
    %s{locals7}
    for_children {{
      M(c) => {{
        let extra = c;
      }}
    }}
    produce M(r);
  }}
}}
"""

              expectCompileHasCode Codes.FlatSlotLimitExceeded overflowSrc
          } ]

// ------------------------------------------------------------------ Forward & Backward FIT

let private fitTests =
    testList
        "FIT (<<, >>, group filters, %-cut dead mask)"
        [ test "forward << propagates signal across chain in 1 pass and skips sibling [ ... ] branches" {
              let src =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run prop; } }
axiom: S(10) [ B(0) [ C(0) ] ] D(0) E(0);
group prop forward {
  S(v) -> S(v + 1);
  S(v) << B(_) -> B(v);
  B(v) << C(_) -> C(v * 2);
  S(v) << D(_) -> D(v);
  D(v) << E(_) -> E(v + 5);
}
"""

              let _, _, out, _ = deriveFormatted src
              Expect.equal out "S(11)[B(11)[C(22)]]D(11)E(16)" "forward << cascades in 1 pass and skips closed sibling branches"
          }

          test "forward << combined with old > and speculative empty produce_branch rollback" {
              let src =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run fwd; } }
axiom: A(1) B(2) C(3);
group fwd forward {
  A(x) -> do {
    produce A(x * 10);
    produce_branch {
      if 0 {
        produce X;
      }
    }
  }
  A(a) << B(b) > C(c) -> B(a + b + c);
  C(c) -> C(c * 100);
}
"""

              let _, _, out, _ = deriveFormatted src
              // B sees NEW A(10) via `<<` (unaffected by rolled-back empty produce_branch) and OLD C(3) via `>`.
              Expect.equal out "A(10)B(15)C(300)" "forward << + old > + empty produce_branch rollback"
          }

          test "group-local ignore:/consider: overrides file-level filter; omitted filter inherits file-level" {
              let src =
                  """
settings { derivations = 1; }
ignore: +;
schedule {
  repeat derivations {
    run inherit_g;
    run override_ignore;
    run override_consider;
  }
}
axiom: A(1) + - B(0);

group inherit_g forward {
  (* Inherits `ignore: +;` so `-` blocks A << B. *)
  A(x) << B(_) -> B(x + 100);
}

group override_ignore forward {
  ignore: + -;
  (* Local ignore skips both `+` and `-`, so A(1) << B(0) fires! *)
  A(x) << B(_) -> B(x + 10);
}

group override_consider backward {
  consider: A B;
  (* Local consider ignores `+` and `-`, so A >> B(11) fires! *)
  A(_) >> B(y) -> A(y * 2);
}
"""

              let _, _, out, _ = deriveFormatted src
              Expect.equal out "A(22)+-B(11)" "group-local ignore/consider overrides and file-level fallback"
          }

          test "backward >> propagates right-to-left in 1 pass, enters [ ... ] branches, and combines with old <" {
              let src =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(1) [ B(2) C(3) ] D(4);
group bwd backward {
  D(d) -> D(d * 10);
  C(c) -> C(c * 10);
  B(b) >> C(c) -> B(b + c);
  A(a) >> [ B(b) C(c) ] D(d) -> A(a + b + c + d);
}
"""

              let _, _, out, _ = deriveFormatted src
              // D -> D(40), C -> C(30), B -> B(32), A sees [ B(32) C(30) ] D(40) -> A(1+32+30+40 = 103)
              Expect.equal out "A(103)[B(32)C(30)]D(40)" "backward >> enters branches and skips correctly"

              // Backward >> skipping branch + combined with old <
              let src2 =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: P(5) A(1) [ X ] D(4);
group bwd backward {
  P(p) -> P(p * 100);
  D(d) -> D(d * 10);
  P(p) < A(a) >> D(d) -> A(p + a + d);
}
"""

              let _, _, out2, _ = deriveFormatted src2
              // A sees OLD P(5) via `<` and NEW D(40) via `>>` (skipping [ X ]) -> A(46); then P -> P(500).
              Expect.equal out2 "P(500)A(46)[X]D(40)" "backward old < + new >> skipping branch"
          }

          test "backward %-cut pre-pass dead mask: dead modules never rewrite or leak into >> or for_children; old </> still see str" {
              // 1. A [ B % C [ D ] E ] F -> C, D, E are dead; B sees OLD C via `>` if checked, and A sees ONLY B and F in for_children & >>
              let src1 =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(0) [ B(1) % C(99) [ D(99) ] E(99) ] F(2);
group bwd backward {
  C(x) -> C(x + 1);
  D(x) -> D(x + 1);
  E(x) -> E(x + 1);
  B(b) > * C(c) -> B(b + c);
  A(_) -> do {
    let mut s = 0;
    for_children {
      B(v) => { s += v; }
      C(v) => { s += v * 1000; }
      D(v) => { s += v * 1000; }
      E(v) => { s += v * 1000; }
      F(v) => { s += v; }
    }
    produce A(s);
  }
}
"""

              let _, _, out1, trace1 = deriveFormatted src1
              // C, D, E are dead -> 0 firings on their rules; B is live and its OLD `>` reads str (sees C(99)!) -> B(100);
              // A's for_children sees B(100) and F(2) -> A(102)!
              Expect.equal out1 "A(102)[B(100)]F(2)" "A [ B % C [ D ] E ] F exact backward causality"
              Expect.equal trace1.RuleFirings[0].Count 0L "dead C rule never fired"
              Expect.equal trace1.RuleFirings[1].Count 0L "dead D rule never fired"
              Expect.equal trace1.RuleFirings[2].Count 0L "dead E rule never fired"

              // 2. Top-level cut: A % B [ C ] D -> B, C, D all dead; A >> B must NOT match!
              let src2 =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(1) % B(2) [ C(3) ] D(4);
group bwd backward {
  B(x) -> B(x + 10);
  A(a) >> B(_) -> A(a + 999);
  A(a) -> A(a + 1);
}
"""

              let _, _, out2, trace2 = deriveFormatted src2
              Expect.equal out2 "A(2)" "top-level A % B drops everything after %"
              Expect.equal trace2.RuleFirings[0].Count 0L "dead B never rewrote"
              Expect.equal trace2.RuleFirings[1].Count 0L "A >> B did not see dead B"

              // 3. Cut right after `[`: A [ % B ] C -> leaves empty `[ ]`, B dead, A's for_children sees C only!
              let src3 =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(0) [ % B(50) ] C(7);
group bwd backward {
  B(x) -> B(x + 1);
  A(_) -> do {
    let mut s = 0;
    for_children {
      B(v) => { s += v; }
      C(v) => { s += v; }
    }
    produce A(s);
  }
}
"""

              let _, _, out3, trace3 = deriveFormatted src3
              Expect.equal out3 "A(7)[]C(7)" "A [ % B ] C preserves empty branch and hides dead B"
              Expect.equal trace3.RuleFirings[0].Count 0L "dead B never fired"

              // 4. Nested % inside an already-dead branch: A [ B % C [ % D ] E ] F
              let src4 =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A [ B % C [ % D ] E ] F;
group bwd backward {
  D -> Z;
}
"""

              let _, _, out4, _ = deriveFormatted src4
              Expect.equal out4 "A[B]F" "nested % inside dead subtree handled cleanly"
          } ]

// ------------------------------------------------------------------ for_children

let private forChildrenTests =
    testList
        "O(N) arena-linked for_children"
        [ test "0, 1, 2, and 100 children in exact left-to-right document order" {
              let runCount (childrenStr: string) =
                  let src =
                      $"""
settings {{ derivations = 1; }}
schedule {{ repeat derivations {{ run bwd; }} }}
axiom: P(0, 0) %s{childrenStr};
group bwd backward {{
  P(_, _) -> do {{
    let mut cnt = 0;
    let mut weighted = 0;
    for_children {{
      C(v) => {{
        cnt += 1;
        weighted += cnt * v;
      }}
    }}
    produce P(cnt, weighted);
  }}
}}
"""

                  let _, _, out, _ = deriveFormatted src
                  out

              Expect.equal (runCount "") "P(0,0)" "0 children"
              Expect.equal (runCount "C(7)") "P(1,7)C(7)" "1 child"
              Expect.equal (runCount "[ C(10) ] C(20)") "P(2,50)[C(10)]C(20)" "2 children left-to-right (1*10 + 2*20 = 50)"

              let c100 = [ for i in 1..100 -> $"[ C(%d{i}) ]" ] |> String.concat ""
              // sum_{i=1..100} i^2 = 100 * 101 * 201 / 6 = 338350
              let out100 = runCount c100
              Expect.stringStarts out100 "P(100,338350)[" "100 children exact left-to-right order"
          }

          test "multi-accumulator Pipe-Model area + Horton-Strahler branch order in single backward pass" {
              // Binary tree of depth 2:
              // Root -> [ B1 -> [ L1 ] L2 ] B2 -> [ L3 ] L4
              // Leaves have (area=1, order=1); B1/B2 each have two order-1 children -> (area=2, order=2);
              // Root has two order-2 children -> (area=4, order=3)!
              let src =
                  """
settings { derivations = 1; }
record Node { area: float; ord: float; }
module N(Node);
schedule { repeat derivations { run strahler; } }
axiom: N(Node { area = 0; ord = 0; }) [ N(Node { area = 0; ord = 0; }) [ N(Node { area = 1; ord = 1; }) ] N(Node { area = 1; ord = 1; }) ] N(Node { area = 0; ord = 0; }) [ N(Node { area = 1; ord = 1; }) ] N(Node { area = 1; ord = 1; });

group strahler backward {
  N(s) -> do {
    let mut sum_area = 0;
    let mut max_ord = 0;
    let mut max_cnt = 0;
    for_children {
      N(c) => {
        sum_area += c.area;
        if c.ord > max_ord {
          max_ord = c.ord;
          max_cnt = 1;
        } else if c.ord == max_ord {
          max_cnt += 1;
        }
      }
    }
    if sum_area > 0 {
      let next_ord = if max_cnt >= 2 { max_ord + 1 } else { max_ord };
      produce N(s with { area = sum_area; ord = next_ord; });
    } else {
      produce N(s);
    }
  }
}
"""

              let _, _, out, _ = deriveFormatted src
              Expect.stringStarts out "N(Node { area = 4; ord = 3; })[N(Node { area = 2; ord = 2; })" "exact Horton-Strahler + pipe area in 1 backward pass"
          }

          test "* arm matches non-skipped Cut under IgnoreList, skips Cut under ConsiderList, and unmatched children are skipped" {
              // Under IgnoreList (default): B -> % emits Cut into childStack; A's `*` arm sees Cut!
              let srcIgnore =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(0) [ X(5) ] B C(10);
group bwd backward {
  B -> %;
  A(_) -> do {
    let mut seen_any = 0;
    let mut seen_x = 0;
    for_children {
      X(v) => { seen_x += v; }
      * => { seen_any += 1; }
    }
    produce A(seen_x * 10 + seen_any);
  }
}
"""

              let _, _, outIgnore, _ = deriveFormatted srcIgnore
              // X(5) matches X arm; B -> % puts Cut into childStack (masking C(10)) and matches `*` arm -> 5*10 + 1 = 51!
              Expect.equal outIgnore "A(51)[X(5)]%C(10)" "Cut matched by * arm under IgnoreList"

              // Under ConsiderList: skipsCut = true so B -> % is transparent and A sees C(10) directly!
              let srcConsider =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(0) [ X(5) ] B C(10);
group bwd backward {
  consider: A X C;
  B -> %;
  A(_) -> do {
    let mut seen_c = 0;
    let mut seen_any = 0;
    for_children {
      C(v) => { seen_c += v; }
      * => { seen_any += 1; }
    }
    produce A(seen_c * 10 + seen_any);
  }
}
"""

              let _, _, outConsider, _ = deriveFormatted srcConsider
              // X(5) matches `*` (1); B -> % is skipped under ConsiderList; C(10) matches C arm -> 10*10 + 1 = 101!
              Expect.equal outConsider "A(101)[X(5)]%C(10)" "Cut transparent under ConsiderList"

              // Unmatched child silently skipped when no `*` arm present
              let srcSkip =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(0) [ U(9) ] [ K(4) ] K(6);
group bwd backward {
  A(_) -> do {
    let mut sum = 0;
    for_children {
      K(v) => { sum += v; }
    }
    produce A(sum);
  }
}
"""

              let _, _, outSkip, _ = deriveFormatted srcSkip
              Expect.equal outSkip "A(10)[U(9)][K(4)]K(6)" "unmatched U(9) skipped cleanly"
          }

          test "break and continue in for_children (including inside produce_branch keeping brackets balanced)" {
              let src =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A [ C(1) ] [ C(2) ] [ C(3) ] [ C(4) ] C(5);
group bwd backward {
  A -> do {
    let mut sum = 0;
    for_children {
      C(v) => {
        if v == 2 {
          continue;
        }
        produce_branch {
          if v == 4 {
            (* Empty produce_branch hitting break must roll back speculative `[`! *)
            break;
          }
          produce M(v);
        }
        sum += v;
      }
    }
    produce S(sum);
  }
}
"""

              let _, _, out, _ = deriveFormatted src
              // v=1 -> [M(1)], sum=1; v=2 -> continue; v=3 -> [M(3)], sum=4; v=4 -> empty produce_branch rolled back + break!
              Expect.equal out "[M(1)][M(3)]S(4)[C(1)][C(2)][C(3)][C(4)]C(5)" "continue, break, and balanced produce_branch epilogue"

              // Also test non-empty produce_branch hitting break (must emit matching `]` before breaking!).
              let src2 =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A [ C(1) ] [ C(2) ] C(3);
group bwd backward {
  A -> do {
    for_children {
      C(v) => {
        produce_branch {
          produce M(v);
          if v == 2 {
            break;
          }
        }
      }
    }
    produce Done;
  }
}
"""

              let _, _, out2, _ = deriveFormatted src2
              Expect.equal out2 "[M(1)][M(2)]Done[C(1)][C(2)]C(3)" "non-empty produce_branch closes ] before break"
          }

          test "multi-symbol and empty successor updates to childStack" {
              // B -> X [ Y ] Z exposes only X to A; E -> empty exposes its children to A; G -> [ P ] Q exposes P and Q to A.
              let src =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A(0) [ B ] [ E [ W(3) ] ] G;
group bwd backward {
  B -> X(10) [ Y(99) ] Z(88);
  E -> empty;
  G -> [ P(4) ] Q(5);
  A(_) -> do {
    let mut s = 0;
    for_children {
      X(v) => { s += v; }
      Y(v) => { s += v * 1000; }
      Z(v) => { s += v * 1000; }
      W(v) => { s += v; }
      P(v) => { s += v; }
      Q(v) => { s += v; }
    }
    produce A(s);
  }
}
"""

              let _, _, out, _ = deriveFormatted src
              // Children of A: X(10) (from B), W(3) (exposed by E -> empty), P(4) and Q(5) (from G -> [ P ] Q). Sum = 22.
              Expect.equal out "A(22)[X(10)[Y(99)]Z(88)][[W(3)]][P(4)]Q(5)" "exact childStack transitions on multi-symbol & erasing successors"
          }

          test "10,000-deep nested-bracket linear scaling test (O(1) prepend-splice, no O(N^2) blowup)" {
              // Build P(0) [ [ ... [ C(1) ] C(2) ] ... C(10000) ] directly on Model.Axiom:
              // Every closing/opening level carries a sibling C(k), so a naive list-copy on Push
              // would copy 1 + 2 + ... + 10,000 = 50,000,000 elements (O(N^2)), whereas the
              // arena-linked O(1) prepend-splice completes in milliseconds and preserves exact
              // left-to-right order (1, 2, ..., 10000).
              let depth = 10_000

              let src =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: P(0, 0);
group bwd backward {
  P(_, _) -> do {
    let mut cnt = 0;
    let mut ordered_ok = 1;
    for_children {
      C(v) => {
        cnt += 1;
        if v != cnt {
          ordered_ok = 0;
        }
      }
    }
    produce P(cnt, ordered_ok);
  }
}
"""

              let m0, _ = compileOk src
              let syms = ResizeArray<LString.Sym>(depth * 3 + 2)
              syms.Add(LString.Mod("P", [| 0.0; 0.0 |]))

              for _ = 1 to depth do
                  syms.Add LString.Push

              syms.Add(LString.Mod("C", [| 1.0 |]))

              for k = 2 to depth do
                  syms.Add LString.Pop
                  syms.Add(LString.Mod("C", [| float k |]))

              syms.Add LString.Pop

              let m = { m0 with Axiom = syms.ToArray() }
              let sw = Stopwatch.StartNew()
              let derived = Expect.wantOk (Derivation.derive m) "10,000-deep derive ok"
              sw.Stop()

              match derived[0] with
              | LString.Mod("P", [| cnt; orderedOk |]) ->
                  Expect.equal cnt (float depth) "saw all 10,000 nested children"
                  Expect.equal orderedOk 1.0 "exact left-to-right order across 10,000 nested levels"
              | other -> failtestf "expected P(10000, 1), got %A" other

              Expect.isLessThan sw.ElapsedMilliseconds 2000L $"10,000-deep nested brackets must be linear, took %d{sw.ElapsedMilliseconds} ms"
          }

          test "adversarial self-erasing chain M^2000 ([A])^2000 hits for_children visit budget (RP0210)" {
              // 2000 M's followed by 2000 [A] branches -> 2000 * 2000 = 4,000,000 visits > max(1_000_000, 10 * 10_000) = 1_000_000.
              let ms = String.replicate 2000 "M "
              let brs = String.replicate 2000 "[A]"

              let src =
                  $"""
settings {{ derivations = 1; }}
schedule {{ repeat derivations {{ run erase; }} }}
axiom: %s{ms}%s{brs};
group erase backward {{
  M -> do {{
    let mut c = 0;
    for_children {{
      A => {{ c += 1; }}
    }}
    produce empty;
  }}
}}
"""

              let limits = { Limits.defaults with MaxModules = Some 10_000 }
              let ds = deriveErrWith limits src
              Expect.equal (ds |> List.map _.Code) [ Codes.EvalLimitExceeded ] "erasing chain trips RP0210 visit cap"
          } ]

// ------------------------------------------------------------------ Schedule, MaxPasses, ?P/?H

let private scheduleTests =
    testList
        "Declarative schedule, MaxPasses, non-destructive finalize & ?P/?H"
        [ test "init + repeat derivations + nested repeat + finalize, and compile-time repeat 0 pruning" {
              let src =
                  """
settings { derivations = 2; }
let sub = 3;
schedule {
  init { run seed; }
  repeat derivations {
    repeat sub { run inc; }
    repeat 2147483647 {
      repeat 0 { run inc; }
    }
  }
  finalize { run mark; }
}
axiom: A(0);
group seed { A(x) -> A(x + 1); }
group inc { A(x) -> A(x + 1); }
group mark { A(x) -> M(x * 10); }
"""

              let m, ws = compileOk src
              Expect.isEmpty ws "no warnings"
              // Verify repeat 2147483647 { repeat 0 { run inc; } } was pruned away at compile time!
              Expect.equal m.Schedule.Value.RepeatDerivations.Length 1 "empty huge repeat pruned at compile time"

              let sw = Stopwatch.StartNew()
              let derived, trace = Expect.wantOk (Derivation.deriveWithTrace Limits.defaults m) "derive ok"
              sw.Stop()
              // init: A(1); cycle 1: 3*inc -> A(4); cycle 2: 3*inc -> A(7); finalize: M(70).
              Expect.equal (Model.formatLString m derived) "M(70)" "init + 2*3 inc + finalize"
              Expect.isLessThan sw.ElapsedMilliseconds 1000L "pruned repeat 2^31-1 instant"
              Expect.equal trace.Steps 2 "trace Steps = derivations"
              Expect.isFalse trace.FixedPointReached "not at fixed point"
              Expect.equal trace.RuleFirings.Length 3 "all 3 group rules reported in source order"
              Expect.equal (trace.RuleFirings |> List.map _.Count) [ 1L; 6L; 1L ] "exact firing counts across init/repeat/finalize"
          }

          test "non-destructive finalize parity: deriveStepsWith[k] == derive -n k (including RNG & MaxPasses snapshot parity)" {
              let src =
                  """
settings { derivations = 4; }
schedule {
  init { run setup; }
  repeat derivations {
    run grow;
  }
  finalize {
    (* Mutates A -> Rendered AND draws from RNG! Must NOT corrupt base_k, rng_k, or passCount_k for cycle k+1. *)
    run render_pass;
  }
}
axiom: A(0);
group setup { A(n) -> A(n + 1); }
group grow { A(n) -> A(n + 1 + rand(0, 1)); }
group render_pass { A(n) -> R(n, rand(10, 20)); }
"""

              let m, _ = compileOk src
              let seeded = { m with Settings = { m.Settings with Seed = 42L } }
              // Exact pass budget for derivations=4: 1 (init) + 4 (grow) + 1 (finalize) = 6 passes!
              // If deriveStepsWith leaked snapshot finalize passes into passCount, it would need 1 + 4 + 5 = 10 passes and FAIL!
              let tightLimits = { Limits.defaults with MaxPasses = Some 6 }

              let steps = Expect.wantOk (Derivation.deriveStepsWith tightLimits seeded) "deriveStepsWith succeeds at exact MaxPasses=6"
              Expect.equal steps.Length 5 "steps 0..4"

              for k = 0 to 4 do
                  let mk = { seeded with Settings = { seeded.Settings with Derivations = k } }
                  let single = Expect.wantOk (Derivation.deriveWith tightLimits mk) $"derive -n %d{k} ok"
                  Expect.equal (Model.formatLString mk steps[k]) (Model.formatLString mk single) $"step %d{k} bit-identical to derive -n %d{k}"
          }

          test "MaxPasses limit triggers RP0210 cleanly" {
              let src =
                  """
settings { derivations = 5; }
schedule {
  init { run g; }
  repeat derivations { run g; }
  finalize { run g; }
}
axiom: A(0);
group g { A(n) -> A(n + 1); }
"""
              // Total passes = 1 + 5 + 1 = 7
              let ds = deriveErrWith { Limits.defaults with MaxPasses = Some 6 } src
              Expect.equal (ds |> List.map _.Code) [ Codes.EvalLimitExceeded ] "MaxPasses=6 fails on 7 passes with RP0210"

              let _, _, out, _ = deriveFormattedWith { Limits.defaults with MaxPasses = Some 7 } src
              Expect.equal out "A(7)" "MaxPasses=7 succeeds exactly"
          }

          test "FixedPointReached is false at derivations=0 and accurate at N>=1" {
              let src =
                  """
settings { derivations = 0; }
schedule {
  repeat derivations { run noop; }
  finalize { run mark; }
}
axiom: A(1);
group noop { A(x) : when x < 0 -> A(x); }
group mark { A(x) -> M(x); }
"""

              let m0, _, out0, trace0 = deriveFormatted src
              Expect.equal out0 "M(1)" "finalize runs at derivations=0"
              Expect.isFalse trace0.FixedPointReached "FixedPointReached = false at derivations = 0"

              let m1 = { m0 with Settings = { m0.Settings with Derivations = 1 } }
              let _, trace1 = Expect.wantOk (Derivation.deriveWithTrace Limits.defaults m1) "n=1 ok"
              Expect.isTrue trace1.FixedPointReached "FixedPointReached = true when cycle N makes no change"

              // Also true when rules fire but base_{N-1} == base_N structurally (e.g. A -> B then B -> A in one cycle)
              let srcCycle =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run g1; run g2; } }
axiom: A;
group g1 { A -> B; }
group g2 { B -> A; }
"""

              let _, _, outC, traceC = deriveFormatted srcCycle
              Expect.equal outC "A" "cycle returns to A"
              Expect.isTrue traceC.FixedPointReached "FixedPointReached = true when base_{N-1} == base_N"
          }

          test "RuleFirings reports logical Arity for typed modules across groups in source order" {
              let src =
                  """
settings { derivations = 1; }
record Seg { len: float; width: float; }
module I(Seg);
schedule { repeat derivations { run g1; run g2; } }
axiom: I(Seg { len = 1; width = 0.2; });
group g1 {
  I(s) -> I(s with { len = s.len + 1; });
}
group g2 backward {
  I(s) -> I(s with { width = s.width * 2; });
}
"""

              let _, _, out, trace = deriveFormatted src
              Expect.equal out "I(Seg { len = 2; width = 0.4; })" "both groups ran"
              Expect.equal (trace.RuleFirings |> List.map (fun r -> r.Predecessor, r.Arity, r.Count)) [ "I", 1, 1L; "I", 1, 1L ] "logical arity = 1 (not flat arity 2)"
          }

          test "?P/?H populated between run grow and run prune within one cycle, honoring on-the-fly as do { ... }" {
              let src =
                  """
settings { derivations = 1; step = 1; }
schedule {
  repeat derivations {
    run grow;
    run prune;
  }
}
axiom: Seed;

group grow forward {
  (* Emits a custom Stem(3) module interpreted by `as do { ... }` as F(3) followed by ?P(0,0,0) and Tip! *)
  Seed -> Stem(3) ?P(0, 0, 0) Tip;
}

group prune forward {
  (* Sees updated ?P(0, 3, 0) immediately in the same cycle! *)
  ?P(x, y, z) < Tip -> Tag(x, y, z);
}

Stem(len) as do {
  produce F(len);
}
"""

              let m, ws = compileOk src
              Expect.isEmpty ws "no warnings"
              Expect.isTrue m.HasQueries "HasQueries detects ?P inside group rule"

              let out = Expect.wantOk (Pipeline.run m) "pipeline ok"
              Expect.equal (Model.formatLString m out.Derived) "Stem(3)?P(0,3,0)Tag(0,3,0)" "?P populated between grow and prune using on-the-fly as do { ... }"
              Expect.equal (Model.formatLString m out.Drawing) "F(3)?P(0,3,0)Tag(0,3,0)" "drawing string applies as do { ... }"
          }

          test "pruned empty repeat derivations with derivations = 2147483647 completes in O(1) with FixedPointReached = true" {
              let src =
                  """
settings { derivations = 2147483647; }
schedule {
  init { run setup; }
  repeat derivations {
    repeat 0 { run setup; }
  }
  finalize { run mark; }
}
axiom: A(1);
group setup { A(x) -> A(x + 1); }
group mark { A(x) -> M(x); }
"""

              let m, ws = compileOk src
              Expect.isEmpty ws "no warnings"
              Expect.equal m.Schedule.Value.RepeatDerivations.Length 0 "repeat derivations pruned empty"

              let sw = Stopwatch.StartNew()
              let derived, trace = Expect.wantOk (Derivation.deriveWithTrace Limits.defaults m) "derive ok"
              sw.Stop()
              Expect.equal (Model.formatLString m derived) "M(2)" "init + finalize ran once"
              Expect.isTrue trace.FixedPointReached "FixedPointReached = true for pruned empty cycle"
              Expect.isLessThan sw.ElapsedMilliseconds 500L $"O(1) short-circuit, took %d{sw.ElapsedMilliseconds} ms"
          }

          test "sequential for_children loops, nested for <-> for_children, 0-produce fallthrough, and visit-cap boundaries" {
              // Two sequential for_children loops reusing binding names + for inside for_children + for_children inside for
              let srcLoops =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: P(0) [ C(1) ] [ C(2) ] C(3);
group bwd backward {
  P(_) -> do {
    let mut s1 = 0;
    for_children {
      C(v) => {
        for i in 1..v {
          if i == 3 { break; }
          s1 += i;
        }
      }
    }
    let mut s2 = 0;
    for rep in 1..2 {
      for_children {
        C(v) => {
          if v == 2 { break; }
          s2 += v * rep;
        }
      }
    }
    produce P(s1 * 100 + s2);
  }
}
"""
              // Loop 1: v=1 -> 1; v=2 -> 1+2=3; v=3 -> 1+2=3 (break at i=3); s1 = 7.
              // Loop 2: rep=1: v=1 -> +1, v=2 -> break (exits for_children only!); rep=2: v=1 -> +2, v=2 -> break; s2 = 3.
              let _, _, outLoops, _ = deriveFormatted srcLoops
              Expect.equal outLoops "P(703)[C(1)][C(2)]C(3)" "sequential for_children + nested for break scoping"

              // 0-produce fallthrough in backward for_children rule advances RNG monotonically without mutating revOut/childStack/anyChanged
              let srcFallthrough =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: P(0) [ C(4) ] C(6);
group bwd backward {
  P(_) -> do {
    let r = rand(0, 1);
    let mut s = 0;
    for_children { C(v) => { s += v; } }
    if s < 0 { produce P(r); }
  }
  P(_) -> do {
    let r = rand(0, 1);
    let mut s = 0;
    for_children { C(v) => { s += v; } }
    produce P(s + if r >= 0 && r < 1 { 100 } else { 0 });
  }
}
"""

              let mFall, _, outFall, traceFall = deriveFormatted srcFallthrough
              Expect.equal outFall "P(110)[C(4)]C(6)" "second rule sees untouched children after 0-produce fallthrough"
              Expect.equal (traceFall.RuleFirings |> List.map _.Count) [ 0L; 1L ] "only second rule counted as firing"

              // Verify RNG advanced monotonically during 0-produce fallthrough (differs from single-rule draw)
              let srcDirect =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: P(0) [ C(4) ] C(6);
group bwd backward {
  P(_) -> do {
    let r = rand(0, 1);
    produce P(r);
  }
}
"""

              let srcFallRng =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: P(0) [ C(4) ] C(6);
group bwd backward {
  P(_) -> do {
    let _discard = rand(0, 1);
    if 0 { produce P(0); }
  }
  P(_) -> do {
    let r = rand(0, 1);
    produce P(r);
  }
}
"""

              let _, _, dDirect, _ = deriveFormatted srcDirect
              let _, _, dFallRng, _ = deriveFormatted srcFallRng
              Expect.notEqual dFallRng dDirect "0-produce fallthrough advances RNG monotonically"

              // MaxModules = Some Int32.MaxValue and None both work cleanly without int32 overflow in visit cap
              let mBig = mFall
              Expect.isOk (Derivation.deriveWith { Limits.defaults with MaxModules = Some Int32.MaxValue } mBig) "MaxModules = Int32.MaxValue ok"
              Expect.isOk (Derivation.deriveWith { Limits.defaults with MaxModules = None } mBig) "MaxModules = None (unbounded) ok"
          }

          test "exact MaxModules boundary with produce_branch, backward %-cut edge topologies, and ?P in init/finalize" {
              // Empty produce_branch rollback at exact MaxModules limit succeeds in both forward (<<) and backward;
              // non-empty produce_branch exceeding limit triggers RP0206.
              let srcFwdBoundary =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run fwd; } }
axiom: A;
group fwd forward {
  A -> do {
    produce B;
    produce_branch {
      if 0 { produce X; }
    }
  }
  B << C -> D;
}
"""

              let _, _, outFwd, _ = deriveFormattedWith { Limits.defaults with MaxModules = Some 1 } srcFwdBoundary
              Expect.equal outFwd "B" "forward empty produce_branch rollback succeeds at exact MaxModules=1"

              let srcBwdBoundary =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A;
group bwd backward {
  A -> do {
    produce B;
    produce_branch {
      if 0 { produce X; }
    }
  }
}
"""

              let _, _, outBwd, _ = deriveFormattedWith { Limits.defaults with MaxModules = Some 1 } srcBwdBoundary
              Expect.equal outBwd "B" "backward empty produce_branch rollback succeeds at exact MaxModules=1"

              let srcBwdOver =
                  """
settings { derivations = 1; }
schedule { repeat derivations { run bwd; } }
axiom: A;
group bwd backward {
  A -> do {
    produce_branch {
      produce empty;
    }
  }
}
"""
              // produce_branch { produce empty; } emits `[` and `]` -> 2 symbols, fails at MaxModules=1 (RP0206), ok at 2.
              let dsOver = deriveErrWith { Limits.defaults with MaxModules = Some 1 } srcBwdOver
              Expect.equal (dsOver |> List.map _.Code) [ Codes.ModuleLimitExceeded ] "produce_branch { produce empty; } needs 2 slots (RP0206 at 1)"
              let _, _, outOver2, _ = deriveFormattedWith { Limits.defaults with MaxModules = Some 2 } srcBwdOver
              Expect.equal outOver2 "[]" "succeeds at MaxModules=2"

              // Backward %-cut edge topologies with 0 rules firing: anyChanged = true, FixedPointReached = false on cutting step
              for ax, expected in [ "%", "empty"; "[ % ]", "[]"; "A [ B % ] C", "A[B]C" ] do
                  let srcCut =
                      $"""
settings {{ derivations = 1; }}
schedule {{ repeat derivations {{ run bwd; }} }}
axiom: %s{ax};
group bwd backward {{ }}
"""

                  let _, _, outCut, traceCut = deriveFormatted srcCut
                  Expect.equal outCut expected $"backward cut topology `%s{ax}`"
                  Expect.isFalse traceCut.FixedPointReached $"cut changed string so FixedPointReached = false for `%s{ax}`"

              // ?P populated in init AND finalize without corrupting base_k
              let srcQueryPhases =
                  """
settings { derivations = 1; step = 1; }
schedule {
  init { run init_g; }
  repeat derivations { run step_g; }
  finalize { run fin_g; }
}
axiom: Seed;
group init_g forward {
  Seed -> F(2) ?P(0, 0, 0) Tip;
}
group step_g forward {
  ?P(_, y, _) < Tip -> F(y) ?P(0, 0, 0) Tip;
}
group fin_g forward {
  ?P(_, y, _) < Tip -> Fin(y);
}
"""

              let mQ, _ = compileOk srcQueryPhases
              let stepsQ = Expect.wantOk (Derivation.deriveStepsWith Limits.defaults mQ) "deriveStepsWith ?P in init/finalize"
              // Step 0: init -> F(2) ?P(0,2,0) Tip; finalize snapshot -> F(2) ?P(0,2,0) Fin(2)
              // Step 1: base_0 (still Tip!) -> F(2) ?P(0,2,0) F(2) ?P(0,4,0) Tip; finalize -> F(2) ?P(0,2,0) F(2) ?P(0,4,0) Fin(4)
              Expect.equal (Model.formatLString mQ stepsQ[0]) "F(2)?P(0,2,0)Fin(2)" "step 0 ?P in init + non-destructive finalize"
              Expect.equal (Model.formatLString mQ stepsQ[1]) "F(2)?P(0,2,0)F(2)?P(0,4,0)Fin(4)" "step 1 ?P across cycle + finalize"
          }

          test "additional static diagnostics: duplicate for_children param, RP0101 clashes, RP0125 query arity, repeat 0 unknown group, non-finite repeat" {
              // Duplicate param inside one for_children arm -> RP0102
              expectCompileCodes
                  [ Codes.DuplicateParameter ]
                  """
schedule { repeat derivations { run bwd; } }
axiom: A;
group bwd backward {
  A -> do {
    for_children { B(x, x) => { } }
    produce A;
  }
}
"""

              // for_children binding clashing with outer decl -> RP0101
              expectCompileCodes
                  [ Codes.NamespaceClash ]
                  """
let k = 1;
schedule { repeat derivations { run bwd; } }
axiom: A;
group bwd backward {
  A -> do {
    for_children { B(k) => { } }
    produce A;
  }
}
"""

              // ?P wrong arity inside for_children -> RP0125
              expectCompileCodes
                  [ Codes.InvalidQueryArity ]
                  """
schedule { repeat derivations { run bwd; } }
axiom: A;
group bwd backward {
  A -> do {
    for_children { ?P(x, y) => { } }
    produce A;
  }
}
"""

              // group name clashing with curve, contour, include, local variable -> RP0101
              expectCompileHasCode Codes.NamespaceClash "curve g = [(0, 0), (1, 1)]; schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; }"
              expectCompileHasCode Codes.NamespaceClash "contour g = open [(0, 0), (1, 0)]; schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; }"
              expectCompileHasCode Codes.NamespaceClash "include g = \"leaf.s\"; schedule { repeat derivations { run g; } } axiom: A; group g { A -> B; }"
              expectCompileHasCode Codes.NamespaceClash "schedule { repeat derivations { run g; } } axiom: A; group g { A -> do { let g = 1; produce A; } }"

              // Unknown group inside repeat 0 -> RP0137 (resolved before pruning!)
              expectCompileCodes
                  [ Codes.InvalidSchedule ]
                  "schedule { repeat derivations { repeat 0 { run missing; } } } axiom: A; group g { A -> B; }"

              // Division by zero / NaN / overflow in schedule repeat count -> RP0201 / RP0202 / RP0137
              expectCompileCodes
                  [ Codes.DivisionByZero ]
                  "schedule { repeat derivations { repeat (1 / 0) { run g; } } } axiom: A; group g { A -> B; }"

              expectCompileCodes
                  [ Codes.NotANumber ]
                  "schedule { repeat derivations { repeat sqrt(-1) { run g; } } } axiom: A; group g { A -> B; }"

              expectCompileCodes
                  [ Codes.InvalidSchedule ]
                  "schedule { repeat derivations { repeat (1e308 * 10) { run g; } } } axiom: A; group g { A -> B; }"
          } ]

[<Tests>]
let tests =
    testList
        "P1 FIT & schedule"
        [ parserAndCheckerTests
          fitTests
          forChildrenTests
          scheduleTests ]
