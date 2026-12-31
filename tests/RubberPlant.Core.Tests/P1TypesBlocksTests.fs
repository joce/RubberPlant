module RubberPlant.Tests.P1TypesBlocksTests

open System
open System.Text.Json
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

let private deriveFormattedWithSeed (seed: int64) (src: string) =
    let m, _ = compileOk src
    let m = { m with Settings = { m.Settings with Seed = seed } }

    match Derivation.derive m with
    | Ok s -> Model.formatLString m s
    | Error ds -> failtestf "expected derive Ok, got:\n%s" (formatDiags ds)

let private deriveFormatted (src: string) = deriveFormattedWithSeed 0L src

let private drawingFormatted (src: string) =
    let m, _ = compileOk src

    match Derivation.derive m |> Result.bind (Derivation.interpret m) with
    | Ok s -> Model.formatLString m s
    | Error ds -> failtestf "expected interpret Ok, got:\n%s" (formatDiags ds)

let private runtimeErrorWith (limits: Limits) (seed: int64) (src: string) =
    let m, _ = compileOk src
    let m = { m with Settings = { m.Settings with Seed = seed } }

    match Derivation.deriveWith limits m with
    | Ok s -> failtestf "expected runtime error, got: %s" (Model.formatLString m s)
    | Error [ d ] -> d
    | Error ds -> failtestf "expected single runtime error, got:\n%s" (formatDiags ds)

let private runtimeError (src: string) = runtimeErrorWith Limits.defaults 0L src

let private parserTests =
    testList
        "P1 PR3 Parser"
        [ test "range .. vs leading-dot float vs postfix .field" {
              Expect.equal (exprOk ".33") "0.33" "leading-dot float"
              Expect.equal (exprOk "1.x") "1.x" "1.x parses as FieldAccess (Checker rejects RP0130)"
              Expect.equal (exprOk "-v.x") "(-v.x)" "postfix .field binds tighter than unary -"
              Expect.equal (exprOk "v.x ^ 2") "(v.x^2)" "postfix .field binds tighter than ^"
              Expect.equal (exprOk "2 ^ -v.x") "(2^(-v.x))" "^ takes unary rhs"
              Expect.equal (exprOk "s with { a = 1; }.a") "(s with {a=1}).a" "with and .field chain left-to-right"
              Expect.equal (exprOk "s with { a = 1; } with { b = 2; }") "((s with {a=1}) with {b=2})" "chained with"

              let f =
                  parseOk
                      """
axiom: A;
A -> do {
  for i in 0..10 { produce F(i); }
  for j in 0.5..10.5 { produce F(j); }
  for k in s.x..s.y { produce F(k); }
}
"""

              match rulesOf f with
              | [ Production(_, ProdBlock [ ForStmt("i", _, Num 0.0, Num 10.0, _, _); ForStmt("j", _, Num 0.5, Num 10.5, _, _); ForStmt("k", _, FieldAccess(Ident("s", _), "x", _), FieldAccess(Ident("s", _), "y", _), _, _) ], _) ] -> ()
              | r -> failtestf "unexpected %A" r
          }

          test "NoRecExpr disambiguates if flag { ... } from RecordLit" {
              let f =
                  parseOk
                      """
record Seg { x: float; }
axiom: A;
A -> do {
  let s = Seg { x = 1; };
  let flag = 1;
  if flag {
    produce F(s.x);
  }
  if (Seg { x = 2; }).x > 0 {
    produce F(2);
  }
  for i in 0..flag {
    produce F(i);
  }
}
"""

              match rulesOf f with
              | [ Production(_, ProdBlock stmts, _) ] -> Expect.equal stmts.Length 5 "5 statements parsed cleanly"
              | r -> failtestf "unexpected %A" r
          }

          test "IfExpr in Atom works inside when next to else -> and requires else { ... }" {
              let src =
                  """
axiom: A(1);
A(x) :
  when (if x > 0 { 2 } else if x == 0 { 1 } else { 0 }) + 1 > 2 -> F(1 + if x > 0 { 2 } else { 3 })
  else -> G;
"""

              let m, _ = compileOk src
              let res = Derivation.derive { m with Settings = { m.Settings with Derivations = 1 } }

              match res with
              | Ok s -> Expect.equal (LString.format s) "F(3)" "IfExpr evaluated cleanly"
              | Error ds -> failtestf "unexpected error:\n%s" (formatDiags ds)

              // Without parens inside when guard too
              let noParens =
                  """
settings { derivations = 1; }
axiom: A(1);
A(x) :
  when if x > 0 { 10 } else { 0 } > 5 -> F
  else -> G;
"""

              Expect.equal (deriveFormatted noParens) "F" "unparenthesized IfExpr next to else ->"
              expectParseError Codes.InvalidBlock (1, 19) "let x = if 1 { 2 };"
          }

          test "record fields allow setting names and built-in names" {
              let src =
                  """
record Seg {
  width: float;
  angle: float;
  taper: float;
  step: float;
  length: float;
  min: float;
}
let s = Seg { width = 1; angle = 2; taper = 3; step = 4; length = 5; min = 6; };
axiom: F(s.width + s.angle + s.taper + s.step + s.length + s.min);
"""

              Expect.equal (deriveFormatted src) "F(21)" "setting and builtin names work as record fields"
          }

          test "assignment operators inside expressions report RP0005" {
              for bad in
                  [ "let a = x += 1;"
                    "let a = x -= 1;"
                    "let a = x −= 1;"
                    "let a = x *= 2;"
                    "let a = x /= 2;"
                    "axiom: A; A -> do { if x += 1 { produce F; } }"
                    "axiom: A; A -> do { if x = 1 { produce F; } }" ] do
                  let d = parseErr bad
                  Expect.equal d.Code Codes.UseCOperator $"expected RP0005 for: %s{bad}"
          }

          test "simple-rule do { ... } rules, rejected in : branches and at rules, % rejected in as do" {
              expectParseError Codes.InvalidBlock (1, 15) "A : when 1 -> do { produce F; };"
              expectParseError Codes.InvalidBlock (1, 15) "A : when 1 as do { produce F; };"
              expectParseError Codes.InvalidBlock (1, 17) "A : weight 1 -> do { produce F; };"
              expectParseError Codes.InvalidBlock (1, 25) "A : when 1 -> F else -> do { produce G; };"
              expectParseError Codes.InvalidTimedRule (1, 11) "a at 1 -> do { produce a(0); }"
              expectParseError Codes.CutNotAllowed (1, 21) "A as do { produce F %; }"
              expectParseError Codes.InvalidBlock (1, 5) "let mut x = 1;"
              expectParseError Codes.ReservedName (1, 5) "let mut = 1;"
          }

          test "malformed record (RP0027), module (RP0031), and missing ; recovery before record/module (RP0002)" {
              expectParseError Codes.InvalidRecord (1, 10) "record R { }"
              expectParseError Codes.InvalidRecord (1, 14) "record R { x = float; }"
              expectParseError Codes.InvalidRecord (1, 21) "record R { x: float }"
              expectParseError Codes.InvalidRecord (1, 11) "let s = R { };"
              expectParseError Codes.InvalidRecord (1, 16) "let s = r with { };"
              expectParseError Codes.InvalidModuleDecl (1, 10) "module A();"
              expectParseError Codes.InvalidModuleDecl (1, 8) "module +(float);"
              expectParseError Codes.InvalidModuleDecl (1, 8) "module ?P(float);"
              expectParseError Codes.MissingSemicolon (2, 1) "let a = 1\nrecord R { x: float; }"
              expectParseError Codes.MissingSemicolon (2, 1) "let a = 1\nmodule A(float);"
              expectParseError Codes.MissingSemicolon (2, 1) "axiom: F\nrecord R { x: float; }"
              expectParseError Codes.MissingSemicolon (2, 1) "axiom: F\nmodule A(float);"
              expectParseError Codes.MissingSemicolon (2, 1) "module A(float)\naxiom: A(1);"
              expectParseError Codes.InvalidBlock (1, 11) "fn h(x) { produce F; }"
              expectParseError Codes.InvalidBlock (1, 11) "fn h(x) { produce_branch { produce F; } }"
              expectParseError Codes.MissingSemicolon (3, 3) "A -> do {\n  produce F\n  produce G;\n}"
              expectParseError Codes.MissingSemicolon (3, 3) "A as do {\n  produce F\n  produce G;\n}"
          } ]

let private typeSystemTests =
    testList
        "P1 PR3 Static Types & Lowering"
        [ test "exponential record-DAG DoS is caught at 128 flat slots without Int32 overflow (RP0132)" {
              let sb = System.Text.StringBuilder()
              sb.AppendLine "record R0 { a: float; b: float; }" |> ignore

              for i = 1 to 10 do
                  sb.AppendLine $"record R%s{string i} {{ a: R%s{string (i - 1)}; b: R%s{string (i - 1)}; }}"
                  |> ignore

              sb.AppendLine "axiom: F;" |> ignore
              expectCompileHasCode Codes.FlatSlotLimitExceeded (sb.ToString())

              // Exact boundary: R6 has 2^7 = 128 slots -> OK; R7 has 256 -> RP0132
              let sbOk = System.Text.StringBuilder()
              sbOk.AppendLine "record R0 { a: float; b: float; }" |> ignore

              for i = 1 to 6 do
                  sbOk.AppendLine $"record R%s{string i} {{ a: R%s{string (i - 1)}; b: R%s{string (i - 1)}; }}"
                  |> ignore

              sbOk.AppendLine "axiom: F;" |> ignore
              let m, _ = compileOk (sbOk.ToString())
              Expect.equal m.Records[6].SlotCount 128 "R6 has exactly 128 flat slots"
          }

          test "module 128-slot cap, fn 128-param-slot cap, and 1024-frame-slot cap (RP0132)" {
              let big64 =
                  """
record R0 { a: float; b: float; }
record R1 { a: R0; b: R0; }
record R2 { a: R1; b: R1; }
record R3 { a: R2; b: R2; }
record R4 { a: R3; b: R3; }
record R5 { a: R4; b: R4; }
"""

              // module with 64 + 64 = 128 slots OK, 64 + 64 + 1 = 129 -> RP0132
              compileOk (big64 + "module M(R5, R5);\naxiom: F;") |> ignore
              expectCompileCodes [ Codes.FlatSlotLimitExceeded ] (big64 + "module M(R5, R5, float);\naxiom: F;")

              // fn params: 128 OK, 129 -> RP0132
              compileOk (big64 + "fn ok(x: R5, y: R5) = x.a.a.a.a.a.a;\naxiom: F;") |> ignore
              expectCompileCodes [ Codes.FlatSlotLimitExceeded ] (big64 + "fn bad(x: R5, y: R5, z: float) = z;\naxiom: F;")

              // Frame cap 1024: 16 * R5 = 1024 OK, 17 * R5 = 1088 -> RP0132
              let mkFrameTest count =
                  let lets =
                      [ for i in 1..count -> $"  let v%s{string i} = x;" ]
                      |> String.concat "\n"

                  big64 + $"fn h(x: R5) {{\n%s{lets}\n  return x.a.a.a.a.a.a;\n}}\naxiom: F;"

              // 1 param (64) + 15 locals (960) = 1024 slots -> OK
              compileOk (mkFrameTest 15) |> ignore
              // 1 param (64) + 16 locals (1024) = 1088 slots -> RP0132
              expectCompileCodes [ Codes.FlatSlotLimitExceeded ] (mkFrameTest 16)

              // Disjoint sibling scopes reuse frame slots so 20 sibling blocks of R5 stay well under 1024
              let siblings =
                  [ for i in 1..20 -> $"  if 1 {{ let v%s{string i} = x; }}" ]
                  |> String.concat "\n"

              compileOk (big64 + $"fn h(x: R5) {{\n%s{siblings}\n  return x.a.a.a.a.a.a;\n}}\naxiom: F;")
              |> ignore
          }

          test "source-order record/module visibility (RP0139), unknown types (RP0129), duplicates (RP0131), and after-rules (RP0113)" {
              expectCompileCodes [ Codes.UsedBeforeDefinition ] "record A { b: B; }\nrecord B { x: float; }\naxiom: F;"
              expectCompileCodes [ Codes.UsedBeforeDefinition ] "record A { self: A; }\naxiom: F;"
              expectCompileCodes [ Codes.UnknownType ] "record A { x: Missing; }\naxiom: F;"
              expectCompileCodes [ Codes.UnknownType ] "fn h(x: Missing) = 1;\naxiom: F;"
              expectCompileCodes [ Codes.UnknownType ] "let a = Missing { x = 1; };\naxiom: F;"
              expectCompileCodes [ Codes.DuplicateDeclaration ] "record A { x: float; }\nrecord A { y: float; }\naxiom: F;"
              expectCompileCodes [ Codes.DuplicateDeclaration ] "module M(float);\nmodule M(Vec3);\naxiom: F;"
              expectCompileCodes [ Codes.UsedBeforeDefinition ] "axiom: M(1);\nmodule M(float);"
              expectCompileCodes [ Codes.DeclarationAfterRules ] "axiom: A;\nA -> F;\nrecord R { x: float; }"
              expectCompileCodes [ Codes.DeclarationAfterRules ] "axiom: A;\nA -> F;\nmodule M(float);"
          }

          test "record field validation (RP0130), literal/with errors, and 1-field records" {
              let recDef = "record Seg { len: float; width: float; }\n"
              expectCompileCodes [ Codes.UnknownField ] (recDef + "let s = Seg { len = 1; };\naxiom: F;")
              expectCompileCodes [ Codes.UnknownField ] (recDef + "let s = Seg { len = 1; len = 2; width = 3; };\naxiom: F;")
              expectCompileCodes [ Codes.UnknownField ] (recDef + "let s = Seg { len = 1; width = 2; bogus = 3; };\naxiom: F;")
              expectCompileCodes [ Codes.UnknownField ] (recDef + "let s = Seg { len = 1; width = 2; };\nlet x = s.bogus;\naxiom: F;")
              expectCompileCodes [ Codes.UnknownField ] "let x = 1.x;\naxiom: F;"
              expectCompileCodes [ Codes.UnknownField ] "let v = vec3(1, 2, 3);\nlet x = v.w;\naxiom: F;"
              expectCompileCodes [ Codes.UnknownField ] "let v = vec3(1, 2, 3);\nlet w = v with { x = 2; };\naxiom: F;"
              expectCompileCodes [ Codes.UnknownField ] "record Bad { a: float; a: float; }\naxiom: F;"

              // 1-field record through let, fn, with, if, module, let mut, and .v
              let oneField =
                  """
settings { derivations = 1; }
record Box { v: float; }
module B(Box);
let b0 = Box { v = 10; };
fn bump(b: Box) {
  let mut cur = b;
  cur = cur with { v = cur.v + 5; };
  return cur;
}
axiom: B(if 1 { b0 } else { Box { v = 0; } });
B(x) -> do {
  let y = bump(x);
  produce B(y) F((Box { v = y.v * 2; }).v);
}
"""

              Expect.equal (deriveFormatted oneField) "B(Box { v = 15; })F(30)" "1-field record works end-to-end"
          }

          test "module signature enforcement (RP0138 / RP0128)" {
              expectCompileCodes
                  [ Codes.UndeclaredTypedModule ]
                  "module A(Vec3);\naxiom: A(vec3(1, 2, 3));\nA(x, y, z) -> A(vec3(x, y, z));"

              expectCompileCodes [ Codes.UndeclaredTypedModule ] "axiom: B(vec3(1, 2, 3));"
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "record R { x: float; }\naxiom: B(R { x = 1; });"
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "module F(float);\naxiom: F(1);"
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "module F(float);\naxiom: F;"
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "axiom: F;\nmodule F(float);"
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "module StartGC(float);\naxiom: F;"
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "include L = \"leaf.s\";\nmodule L(float);\naxiom: L;"
              expectCompileCodes [ Codes.TypeMismatch ] "module A(Vec3);\naxiom: A(1);"
              expectCompileCodes [ Codes.TypeMismatch ] "module A(Vec3);\naxiom: A(vec3(1, 2, 3));\nA(0) -> empty;"
          }

          test "ill-typed expressions and invalid fns never crash Checker constant evaluation" {
              let r6Prelude =
                  """
record R0 { a: float; b: float; }
record R1 { a: R0; b: R0; }
record R2 { a: R1; b: R1; }
record R3 { a: R2; b: R2; }
record R4 { a: R3; b: R3; }
record R5 { a: R4; b: R4; }
record R6 { a: R5; b: R5; }
let r0 = R0 { a = 0; b = 0; };
let r1 = R1 { a = r0; b = r0; };
let r2 = R2 { a = r1; b = r1; };
let r3 = R3 { a = r2; b = r2; };
let r4 = R4 { a = r3; b = r3; };
let r5 = R5 { a = r4; b = r4; };
let r6 = R6 { a = r5; b = r5; };
"""

              for expectedCode, src in
                  [ Codes.TypeMismatch, "axiom: F(if 0 { 1 } else { vec3(1, 2, 3) });"
                    Codes.TypeMismatch, "axiom: F(length(if 0 { vec3(1, 2, 3) } else { 1 }));"
                    Codes.TypeMismatch, "settings { angle = if 0 { 1 } else { vec3(1, 2, 3) }; }\naxiom: F;"
                    Codes.TypeMismatch,
                    "fn bad(x) { if x > 0 { return 1; } else { return vec3(1, 2, 3); } }\nlet z = bad(0);\naxiom: F;"
                    Codes.LocalShadowing,
                    "fn bad(x) { let y = 1; let y = vec3(1, 2, 3); return 0; }\nlet z = bad(0);\naxiom: F;"
                    Codes.InvalidControlFlow,
                    "fn bad(x) { if x > 0 { return 1; } }\nfn wrap(x) = bad(x);\nlet z = wrap(0);\naxiom: F;"
                    Codes.FlatSlotLimitExceeded,
                    r6Prelude + "fn bad(x: R6, y: float) = y;\nlet z = bad(r6, 1);\naxiom: F;"
                    Codes.TypeMismatch,
                    "record R { a: float; b: Vec3; }\nmodule M(float);\naxiom: M(if 0 { 1 } else { R { a = 1; b = vec3(0, 0, 0); } });"
                    Codes.TypeMismatch,
                    "settings { time = 1; }\naxiom: a(0);\na at (if 0 { 1 } else { vec3(1, 2, 3) }) -> a(0);" ] do
                  expectCompileHasCode expectedCode src
          }

          test "tropism Vec3 setting and scalar rejection (RP0128)" {
              expectCompileCodes [ Codes.TypeMismatch ] "settings { tropism = 1; }\naxiom: F;"
              expectCompileCodes [ Codes.TypeMismatch ] "settings { tropism = (1); }\naxiom: F;"

              let m, _ =
                  compileOk
                      """
let down = vec3(0, -1, 0);
settings { tropism = down; elasticity = 0.25; }
axiom: F;
"""

              Expect.equal m.Settings.Tropism (Geometry.Vec3.create 0.0 -1.0 0.0) "Vec3 let tropism"

              let m2, _ = compileOk "settings { tropism = -vec3(0, 1, 0); }\naxiom: F;"
              Expect.equal m2.Settings.Tropism (Geometry.Vec3.create 0.0 -1.0 0.0) "negated Vec3 tropism"
          }

          test "float-only comparisons/logic and invalid Vec3/record ops (RP0128)" {
              expectCompileCodes [ Codes.TypeMismatch ] "let a = vec3(1,0,0) == vec3(1,0,0);\naxiom: F;"
              expectCompileCodes [ Codes.TypeMismatch ] "let a = vec3(1,0,0) < vec3(2,0,0);\naxiom: F;"
              expectCompileCodes [ Codes.TypeMismatch ] "let a = !vec3(1,0,0);\naxiom: F;"
              expectCompileCodes [ Codes.TypeMismatch ] "let a = 1 / vec3(1, 2, 3);\naxiom: F;"
              expectCompileCodes [ Codes.TypeMismatch ] "let a = 1 + vec3(1, 2, 3);\naxiom: F;"
              expectCompileCodes [ Codes.TypeMismatch ] "let a = lerp(vec3(1, 0, 0), 2, 0.5);\naxiom: F;"
              expectCompileCodes [ Codes.TypeMismatch ] "record R { x: float; }\nlet a = -(R { x = 1; });\naxiom: F;"
          } ]

let private vec3AndRngTests =
    testList
        "P1 PR3 Vec3 & Seeded RNG"
        [ test "Vec3 arithmetic, dot, cross, scale-safe length/normalize, rotate_axis, and overloaded lerp" {
              let src =
                  """
let a = vec3(1, 2, 3);
let b = vec3(4, 5, 6);
let sum = a + b;
let diff = b - a;
let neg = -a;
let sc1 = 2 * a;
let sc2 = a * 2;
let dv = sc1 / 2;
let dp = dot(a, b);
let cr = cross(vec3(1, 0, 0), vec3(0, 1, 0));
let huge = normalize(vec3(1e300, 0, 0));
let tiny = normalize(vec3(0, 1e-320, 0));
let hugeLen = length(vec3(3e300, 4e300, 0));
let rot90 = rotate_axis(vec3(1, 0, 0), vec3(0, 0, 2), 90);
let lv = lerp(vec3(0, 10, 20), vec3(10, 20, 30), 0.25);
let ls = lerp(0, 10, 0.25);
axiom:
  F(sum.x, sum.y, sum.z)
  F(diff.x, diff.y, diff.z)
  F(neg.x, neg.y, neg.z)
  F(dv.x, dv.y, dv.z)
  F(dp)
  F(cr.x, cr.y, cr.z)
  F(huge.x, tiny.y)
  F(rot90.x, rot90.y, rot90.z)
  F(lv.x, lv.y, lv.z, ls);
"""

              let m, _ = compileOk src

              let argsOf idx =
                  match m.Axiom[idx] with
                  | LString.Mod("F", xs) -> xs
                  | s -> failtestf "unexpected sym %A" s

              Expect.equal (argsOf 0) [| 5.0; 7.0; 9.0 |] "a + b"
              Expect.equal (argsOf 1) [| 3.0; 3.0; 3.0 |] "b - a"
              Expect.equal (argsOf 2) [| -1.0; -2.0; -3.0 |] "-a"
              Expect.equal (argsOf 3) [| 1.0; 2.0; 3.0 |] "(2*a)/2"
              Expect.equal (argsOf 4) [| 32.0 |] "dot"
              Expect.equal (argsOf 5) [| 0.0; 0.0; 1.0 |] "cross"
              Expect.equal (argsOf 6) [| 1.0; 1.0 |] "scale-safe normalize at 1e300 and 1e-320"
              Expect.equal (argsOf 7) [| 0.0; 1.0; 0.0 |] "rotate_axis 90 deg exact"
              Expect.equal (argsOf 8) [| 2.5; 12.5; 22.5; 2.5 |] "overloaded lerp"

              // Runtime errors: / 0 (RP0201), normalize(0)/normalize(inf)/rotate_axis(_,0,_) (RP0209), rotate_axis(_,_,inf) (RP0202)
              expectCompileCodes [ Codes.DivisionByZero ] "let v = vec3(1, 2, 3) / 0;\naxiom: F;"
              expectCompileCodes [ Codes.DomainError ] "let v = normalize(vec3(0, 0, 0));\naxiom: F;"
              expectCompileCodes [ Codes.DomainError ] "let v = normalize(vec3(1e308 * 2, 0, 0));\naxiom: F;"
              expectCompileCodes [ Codes.DomainError ] "let v = rotate_axis(vec3(1, 0, 0), vec3(0, 0, 0), 45);\naxiom: F;"
              expectCompileCodes [ Codes.NotANumber ] "let v = rotate_axis(vec3(1, 0, 0), vec3(0, 1, 0), 1e308 * 2);\naxiom: F;"
          }

          test "rand/randn placement restrictions (RP0135)" {
              for bad in
                  [ "let x = rand(0, 1);\naxiom: F;"
                    "let x = randn(0, 1);\naxiom: F;"
                    "fn f(x) = rand(0, x);\naxiom: F;"
                    "fn f(x) { return randn(0, x); }\naxiom: F;"
                    "settings { angle = rand(0, 90); }\naxiom: F;"
                    "axiom: F(rand(0, 1));"
                    "axiom: A;\nA : when rand(0, 1) > 0.5 -> F;"
                    "axiom: A;\nA : weight rand(1, 2) -> F;"
                    "axiom: A;\nA as F(rand(0, 1));"
                    "axiom: A;\nA as do { produce F(randn(0, 1)); }"
                    "settings { time = 1; }\naxiom: a(0);\na at 1 -> a(rand(0, 0.5));" ] do
                  expectCompileHasCode Codes.RandNotAllowed bad
          }

          test "rand/randn domain checks, v * k vs k * v draw order, sigma = 0 draw-count invariance, and 0-produce RNG commit" {
              // Domain checks (RP0209)
              let d1 = runtimeError "settings { derivations = 1; }\naxiom: A;\nA -> F(rand(5, 2));"
              Expect.equal d1.Code Codes.DomainError "rand lo > hi -> RP0209"
              let d2 = runtimeError "settings { derivations = 1; }\naxiom: A;\nA -> F(rand(0, 1e308 * 2));"
              Expect.equal d2.Code Codes.DomainError "rand non-finite -> RP0209"
              let d3 = runtimeError "settings { derivations = 1; }\naxiom: A;\nA -> F(randn(0, -1));"
              Expect.equal d3.Code Codes.DomainError "randn sigma < 0 -> RP0209"
              let d4 = runtimeError "settings { derivations = 1; }\naxiom: A;\nA -> F(randn(1e308 * 2, 1));"
              Expect.equal d4.Code Codes.DomainError "randn non-finite -> RP0209"

              // k * v vs v * k preserves written left-to-right draw order
              let kFirst =
                  """
settings { derivations = 1; }
module V(Vec3);
axiom: A;
A -> V(rand(1, 10) * vec3(rand(1, 10), 0, 0));
"""

              let vFirst =
                  """
settings { derivations = 1; }
module V(Vec3);
axiom: A;
A -> V(vec3(rand(1, 10), 0, 0) * rand(1, 10));
"""

              // Test with asymmetric vector (u1 * (u2, 1, 0) != (u1, 1, 0) * u2 because y component is u1 vs u2!)
              let kFirstAsym =
                  """
settings { derivations = 1; }
module V(Vec3);
axiom: A;
A -> V(rand(1, 10) * vec3(rand(1, 10), 1, 0));
"""

              let vFirstAsym =
                  """
settings { derivations = 1; }
module V(Vec3);
axiom: A;
A -> V(vec3(rand(1, 10), 1, 0) * rand(1, 10));
"""

              let rK = deriveFormattedWithSeed 42L kFirstAsym
              let rV = deriveFormattedWithSeed 42L vFirstAsym
              Expect.notEqual rK rV "k * v and v * k evaluate operands in written left-to-right order"
              ignore (deriveFormattedWithSeed 42L kFirst, deriveFormattedWithSeed 42L vFirst)

              // randn(mu, 0) consumes 2 draws just like randn(mu, 1), so downstream rand draw is bit-identical
              let rngSweep (sigma: string) =
                  let src =
                      $"""
settings {{ derivations = 1; }}
axiom: A;
A -> F(randn(5, %s{sigma})) G(rand(0, 1));
"""

                  let m, _ = compileOk src
                  let m = { m with Settings = { m.Settings with Seed = 7L } }

                  match Derivation.derive m with
                  | Ok [| LString.Mod("F", [| fVal |]); LString.Mod("G", [| gVal |]) |] -> fVal, gVal
                  | r -> failtestf "unexpected %A" r

              let f0, g0 = rngSweep "0"
              let _, g1 = rngSweep "1"
              Expect.equal f0 5.0 "randn(5, 0) = 5"
              Expect.equal (BitConverter.DoubleToInt64Bits g0) (BitConverter.DoubleToInt64Bits g1) "sigma=0 consumes exact same 2 draws"

              // 0-produce fallthrough commits Rng monotonically forward so rule 2 gets a fresh draw (not rule 1's draw!)
              let fallthrough =
                  """
settings { derivations = 1; }
axiom: A;
A -> do {
  let u = rand(0, 1);
  if u < -1 { produce X(u); }
}
A -> F(rand(0, 1));
"""

              let direct =
                  """
settings { derivations = 1; }
axiom: A;
A -> do {
  let _discard = rand(0, 1);
  produce F(rand(0, 1));
}
"""

              let firstDrawOnly =
                  """
settings { derivations = 1; }
axiom: A;
A -> F(rand(0, 1));
"""

              let sFall = deriveFormattedWithSeed 123L fallthrough
              let sDirect = deriveFormattedWithSeed 123L direct
              let sFirst = deriveFormattedWithSeed 123L firstDrawOnly
              Expect.equal sFall sDirect "0-produce fallthrough advances Rng monotonically"
              Expect.notEqual sFall sFirst "fallback rule receives second draw, not first"
          } ]

let private blockAndControlFlowTests =
    testList
        "P1 PR3 Scripting Blocks, Alias Safety, Loops & produce_branch"
        [ test "alias-safe CSAssign (self-swap with, cross, vec3 swizzle, nested fn with own CSAssign, produce non-aliasing)" {
              let src =
                  """
settings { derivations = 1; }
record Pair { a: float; b: float; }
module P(Pair);
module V(Vec3);

fn helper(p: Pair) {
  let mut q = p;
  q = q with { a = q.b + 10; b = q.a + 20; };
  return q.a;
}

axiom: A;
A -> do {
  let mut s = Pair { a = 1; b = 2; };
  s = s with { a = s.b; b = s.a; };
  let mut v = vec3(1, 2, 3);
  v = vec3(v.y, v.z, v.x);
  let mut u = vec3(1, 0, 0);
  u = cross(u, vec3(0, 1, 0));
  let mut s2 = Pair { a = 3; b = 4; };
  s2 = s2 with { a = helper(s2); b = s2.a; };
  produce P(s);
  s.a = 99;
  produce P(s) P(s2) V(v) V(u);
}
"""

              let expected =
                  "P(Pair { a = 2; b = 1; })P(Pair { a = 99; b = 1; })P(Pair { a = 14; b = 3; })V(vec3(2,3,1))V(vec3(0,0,1))"

              Expect.equal (deriveFormatted src) expected "all alias-sensitive assignments and emits preserve value semantics"
          }

          test "field assignment, compound assignment (+=, -=, *=, /=), and /= 0 (RP0201)" {
              let src =
                  """
settings { derivations = 1; }
record Seg { len: float; dir: Vec3; }
module I(Seg);
axiom: A;
A -> do {
  let mut x = 10;
  x += 5;
  x -= 3;
  x *= 2;
  x /= 4;
  let mut s = Seg { len = x; dir = vec3(1, 2, 3); };
  s.len += 1;
  s.dir += vec3(3, 2, 1);
  s.dir -= vec3(1, 1, 1);
  s.dir *= 2;
  s.dir /= 2;
  s.dir.y = 42;
  produce I(s);
}
"""

              Expect.equal (deriveFormatted src) "I(Seg { len = 7; dir = vec3(3,42,3); })" "field and compound assign"

              let div0Float =
                  runtimeError "settings { derivations = 1; }\naxiom: A;\nA -> do { let mut x = 1; x /= 0; produce F(x); }"

              Expect.equal div0Float.Code Codes.DivisionByZero "float /= 0 -> RP0201"

              let div0Vec =
                  runtimeError
                      "settings { derivations = 1; }\naxiom: A;\nA -> do { let mut v = vec3(1, 2, 3); v /= 0; produce F(v.x); }"

              Expect.equal div0Vec.Code Codes.DivisionByZero "Vec3 /= 0 -> RP0201"
          }

          test "immutability (RP0141), nested shadowing (RP0140) vs disjoint sibling reuse" {
              expectCompileCodes [ Codes.ImmutableAssignment ] "axiom: A;\nA -> do { let x = 1; x = 2; produce F; }"
              expectCompileCodes [ Codes.ImmutableAssignment ] "axiom: A(1);\nA(x) -> do { x = 2; produce F; }"
              expectCompileCodes [ Codes.ImmutableAssignment ] "fn h(x) { x = 2; return x; }\naxiom: F;"
              expectCompileCodes [ Codes.ImmutableAssignment ] "let c = 1;\naxiom: A;\nA -> do { c = 2; produce F; }"
              expectCompileCodes [ Codes.ImmutableAssignment ] "axiom: A;\nA -> do { for i in 0..2 { i = 5; } produce F; }"

              expectCompileCodes [ Codes.LocalShadowing ] "axiom: A(1);\nA(x) -> do { let x = 2; produce F(x); }"
              expectCompileCodes [ Codes.LocalShadowing ] "axiom: A;\nA -> do { let x = 1; if 1 { let x = 2; } produce F(x); }"
              expectCompileCodes [ Codes.LocalShadowing ] "axiom: A;\nA -> do { let i = 1; for i in 0..2 { produce F(i); } }"

              // Disjoint sibling scopes MAY reuse local names
              let siblingOk =
                  """
settings { derivations = 1; }
axiom: A;
A -> do {
  if 1 { let tmp = 10; produce F(tmp); } else { let tmp = 20; produce F(tmp); }
  for i in 1..2 { produce G(i); }
  for i in 3..4 { produce H(i); }
}
"""

              Expect.equal (deriveFormatted siblingOk) "F(10)G(1)G(2)H(3)H(4)" "sibling scope name reuse works"
          }

          test "control-flow checks (RP0142), inconsistent return type (RP0128), RP0309 warning, and alwaysFires = false" {
              expectCompileCodes [ Codes.InvalidControlFlow ] "fn h(x) { let y = x; }\naxiom: F;"
              expectCompileCodes [ Codes.InvalidControlFlow ] "fn h(x) { if x > 0 { return 1; } }\naxiom: F;"
              expectCompileCodes [ Codes.InvalidControlFlow ] "fn h(x) { for i in 0..x { return i; } }\naxiom: F;"
              expectCompileCodes [ Codes.InvalidControlFlow ] "axiom: A;\nA -> do { return 1; produce F; }"
              expectCompileCodes [ Codes.InvalidControlFlow ] "axiom: A;\nA -> do { break; produce F; }"
              expectCompileCodes [ Codes.InvalidControlFlow ] "axiom: A;\nA -> do { continue; produce F; }"
              expectCompileCodes [ Codes.TypeMismatch ] "fn h(x) { if x > 0 { return 1; } else { return vec3(1, 2, 3); } }\naxiom: F;"

              // EmptyProductionBlock warning RP0309 and NO false RP0301 on following rule
              let srcWarn =
                  """
settings { derivations = 1; }
axiom: A;
A -> do { let x = 1; }
A -> F;
"""

              let _, warnings = compileOk srcWarn
              Expect.equal (warnings |> List.map _.Code) [ Codes.EmptyProductionBlock ] "only RP0309, no false RP0301"
              Expect.equal (deriveFormatted srcWarn) "F" "empty do block falls through to fallback rule"

              // produce empty; marks rule fired (does NOT fall through)
              let srcErase =
                  """
settings { derivations = 1; }
axiom: A;
A -> do { produce empty; }
A -> F;
"""

              let _, w2 = compileOk srcErase
              Expect.isEmpty w2 "no warnings"
              Expect.equal (deriveFormatted srcErase) "empty" "produce empty fires and erases without fallthrough"
          }

          test "produce_branch commit, rollback, produce empty, nested, and break/continue epilogue bracket safety" {
              let src =
                  """
settings { derivations = 1; }
axiom: A;
A -> do {
  produce_branch {
    if 0 { produce X; }
  }
  produce_branch {
    produce empty;
  }
  for i in 1..4 {
    produce_branch {
      if i == 2 { continue; }
      produce F(i);
      if i == 3 { break; }
    }
  }
  for j in 1..3 {
    produce_branch {
      if j == 2 { break; }
      produce G(j);
    }
  }
}
"""

              let m, _ = compileOk src
              let res = Derivation.derive m

              match res with
              | Ok syms ->
                  // Every Push has a matching Pop (matchBrackets throws if unbalanced!)
                  let partners = LString.matchBrackets syms
                  Expect.isTrue (partners.Length = syms.Length) "brackets strictly balanced"
                  Expect.equal (Model.formatLString m syms) "[][F(1)][F(3)][G(1)]" "exact produce_branch output"
              | Error ds -> failtestf "unexpected error:\n%s" (formatDiags ds)

              // MaxModules boundary on produce_branch { produce empty; }: [] needs 2 symbols
              let pbEmpty = "settings { derivations = 1; }\naxiom: A;\nA -> do { produce_branch { produce empty; } }"
              let dLim1 = runtimeErrorWith { Limits.defaults with MaxModules = Some 1 } 0L pbEmpty
              Expect.equal dLim1.Code Codes.ModuleLimitExceeded "limit 1 rejects []"
              let mLim2, _ = compileOk pbEmpty

              match Derivation.deriveWith { Limits.defaults with MaxModules = Some 2 } mLim2 with
              | Ok s -> Expect.equal (LString.format s) "[]" "limit 2 accepts []"
              | Error ds -> failtestf "expected ok at limit 2:\n%s" (formatDiags ds)
          }

          test "for stepping near 2^53 - 1, start > end = 0 iters, domain errors (RP0209), and shared 10_000 cap (RP0210)" {
              // Stepping near 2^53 - 1 (int64 stepping never stalls on float rounding)
              let nearMax =
                  """
settings { derivations = 1; }
axiom: A;
A -> do {
  let mut count = 0;
  for i in 9007199254740989..9007199254740991 {
    count += 1;
  }
  for j in 5..2 {
    count += 100;
  }
  produce F(count);
}
"""

              Expect.equal (deriveFormatted nearMax) "F(3)" "3 exact iterations near 2^53 - 1 and 0 when start > end"

              // Non-integer / out-of-range / non-finite bounds -> RP0209
              for badRange in [ "0.5..2"; "0..2.5"; "0..9007199254740992"; "0..1e308 * 2" ] do
                  let d =
                      runtimeError
                          $"settings {{ derivations = 1; }}\naxiom: A;\nA -> do {{ for i in %s{badRange} {{ produce F; }} }}"

                  Expect.equal d.Code Codes.DomainError $"bad range %s{badRange} -> RP0209"

              // Shared 10,000-iteration cap across for -> fn -> for: 100 * (1 + 99) = 10,000 passes; +1 fails!
              let mkSharedCap (extra: int) =
                  $"""
settings {{ derivations = 1; }}
fn inner(n) {{
  let mut s = 0;
  for k in 1..n {{
    s += 1;
  }}
  return s;
}}
axiom: A;
A -> do {{
  let mut total = 0;
  for i in 1..100 {{
    total += inner(99);
  }}
  for j in 1..%s{string extra} {{
    total += 1;
  }}
  produce F(total);
}}
"""

              Expect.equal (deriveFormatted (mkSharedCap 0)) "F(9900)" "exactly 10,000 shared iterations succeeds"
              let dCap = runtimeError (mkSharedCap 1)
              Expect.equal dCap.Code Codes.EvalLimitExceeded "10,001 shared iterations across for -> fn -> for fails RP0210"
          } ]

let private integrationTests =
    testList
        "P1 PR3 Timed, ?P/?H as do, Model.formatLString & Stats Arity"
        [ test "timed at model with pure P1 prelude (record, Vec3, block fn) and as do { ... }" {
              let src =
                  """
record Organ { scale: float; dir: Vec3; }
fn grow_organ(age) {
  let mut org = Organ { scale = age; dir = vec3(0, 1, 0); };
  org.scale *= 2;
  return org;
}
settings { time = 1.5; tropism = vec3(0, -1, 0); }
axiom: a(0);
a at 1 -> s(0) a(0);
s(age) as do {
  let o = grow_organ(age);
  produce_branch {
    produce F(o.scale);
  }
}
"""

              let m, _ = compileOk src

              match Pipeline.run m with
              | Ok output ->
                  Expect.equal (Model.formatLString m output.Derived) "s(0.5)a(0.5)" "timed derivation"
                  Expect.equal (Model.formatLString m output.Drawing) "[F(1)]a(0.5)" "as do block drew organ"
                  Expect.isGreaterThan output.Geometry.Length 0 "turtle emitted segment"
              | Error ds -> failtestf "unexpected error:\n%s" (formatDiags ds)

              // 1-field record module cannot bypass timed float-age validation (RP0123)
              expectCompileHasCode
                  Codes.InvalidTimedModule
                  """
record Box { v: float; }
module a(Box);
settings { time = 1; }
axiom: a(Box { v = -1; });
a at 1 -> a(Box { v = 2; });
"""

              // Declared non-float module on an `at` predecessor is also rejected even if unused in axiom/successor
              expectCompileHasCode
                  Codes.InvalidTimedModule
                  """
module a(Vec3);
settings { time = 1; }
axiom: b(0);
a at 1 -> b(0);
"""
          }

          test "on-the-fly as do { ... } in ?P/?H query passes (incl. produce_branch, fallthrough, MaxModules)" {
              let src =
                  """
settings { derivations = 1; angle = 90; step = 1; }
axiom: A(2) ?P(0, 0, 0) B;
A(n) as do {
  for i in 1..n {
    produce F(1);
  }
  produce_branch {
    if 0 { produce +(90) F(10); }
  }
}
?P(_, y, _) < B -> do {
  produce F(y);
}
?P(_, _, _) -> empty;
"""

              // A(2) expands via `as do` to F(1) F(1) (moving turtle to y = 2), empty produce_branch rolls back!
              Expect.equal (deriveFormatted src) "A(2)F(2)" "?P sees turtle position from on-the-fly as do { ... }"

              // `produce ?P(0,0,0)` inside `-> do { ... }` sets Model.HasQueries = true and populates on step 1
              let dynQuery =
                  """
settings { derivations = 2; }
axiom: S;
S -> do {
  produce F(3) ?P(0, 0, 0) T;
}
?P(_, y, _) < T -> F(y);
?P(_, _, _) -> empty;
"""

              let mDyn, _ = compileOk dynQuery
              Expect.isTrue mDyn.HasQueries "HasQueries detects ?P inside -> do { ... }"
              Expect.equal (deriveFormatted dynQuery) "F(3)F(3)" "query emitted by -> do is populated"

              // MaxModules counts virtual symbols emitted by on-the-fly `as do { ... }`
              let qLimSrc =
                  """
axiom: A ?P(0, 0, 0);
A as do {
  for i in 1..4 { produce F; }
}
"""

              let dQ = runtimeErrorWith { Limits.defaults with MaxModules = Some 4 } 0L qLimSrc
              Expect.equal dQ.Code Codes.ModuleLimitExceeded "4 virtual F + 1 ?P = 5 > limit 4 -> RP0206"
          }

          test "Model.formatLString lossless round-trip (derive -> axiom:) and Stats.RuleFiring.Arity" {
              let prelude =
                  """
record Inner { d: Vec3; w: float; }
record Seg { len: float; inner: Inner; }
module I(Seg, Vec3);
"""

              let src =
                  prelude
                  + """
settings { derivations = 1; }
axiom: I(Seg { len = 1.5; inner = Inner { d = vec3(0, 1, 0); w = 0.25; }; }, vec3(-1, 0, 2));
I(s, v) -> do {
  let s2 = s with { len = s.len + 0.5; };
  produce I(s2, v + vec3(1, 2, -2)) F(s2.len);
}
"""

              let m, _ = compileOk src

              match Pipeline.run m with
              | Error ds -> failtestf "unexpected error:\n%s" (formatDiags ds)
              | Ok output ->
                  let formatted = Model.formatLString m output.Derived

                  Expect.equal
                      formatted
                      "I(Seg { len = 2; inner = Inner { d = vec3(0,1,0); w = 0.25; }; },vec3(0,2,0))F(2)"
                      "Model.formatLString formats nested records and Vec3"

                  // Re-compile formatted string as axiom: -> bit-identical LString!
                  let roundTripSrc = prelude + $"axiom: %s{formatted};"
                  let m2, _ = compileOk roundTripSrc
                  Expect.equal m2.Axiom output.Derived "Model.formatLString round-trips losslessly through axiom:"

                  // Stats.RuleFiring.Arity reports LOGICAL arity (2 for I(s, v)), NOT flat arity (8)!
                  Expect.equal output.DerivationTrace.RuleFirings.Length 1 "one production rule"
                  Expect.equal output.DerivationTrace.RuleFirings[0].Predecessor "I" "predecessor name"
                  Expect.equal output.DerivationTrace.RuleFirings[0].Arity 2 "logical arity = 2 (not flat 8)"
                  Expect.equal output.DerivationTrace.RuleFirings[0].Count 1L "fired once"

                  match Stats.analyze output.Derived output.Drawing output.DerivationTrace output.Geometry output.TurtleTrace with
                  | Error ds -> failtestf "stats failed:\n%s" (formatDiags ds)
                  | Ok st ->
                      let json = Stats.toJson false st
                      use doc = JsonDocument.Parse json
                      let rf = doc.RootElement.GetProperty("derivation").GetProperty("rule_firings")[0]
                      Expect.equal (rf.GetProperty("arity").GetInt32()) 2 "JSON rule_firings[0].arity is logical arity 2"
          } ]

[<Tests>]
let tests =
    testList
        "P1 PR3 Types & Blocks"
        [ parserTests
          typeSystemTests
          vec3AndRngTests
          blockAndControlFlowTests
          integrationTests ]
