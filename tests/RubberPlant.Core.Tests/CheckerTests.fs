module RubberPlant.Tests.CheckerTests

open Expecto
open RubberPlant
open RubberPlant.Model
open RubberPlant.Tests.TestUtil

let compileOk (src: string) : Model * Diagnostic list =
    match Pipeline.compile src with
    | Ok r -> r
    | Error ds -> failtestf "expected a successful compile, got:\n%s" (formatDiags ds)

let compileErrors (src: string) : Diagnostic list =
    match Pipeline.compile src with
    | Ok(m, _) -> failtestf "expected errors, got a model:\n%A" m
    | Error ds -> ds |> List.filter Diagnostic.isError

/// Asserts that compiling `src` reports exactly these error codes.
let expectCodes (codes: string list) (src: string) =
    let ds = compileErrors src
    Expect.equal (ds |> List.map _.Code) codes (formatDiags ds)

/// Asserts a single error with this code at this line.
let expectError (code: string) (line: int) (src: string) =
    match compileErrors src with
    | [ d ] when d.Code = code && (d.Pos |> Option.map _.Line) = Some line -> ()
    | ds -> failtestf "expected %s at line %d, got:\n%s" code line (formatDiags ds)

/// Asserts a single error with this code whose message mentions every one of `parts`.
let expectMessage (code: string) (parts: string list) (src: string) =
    match compileErrors src with
    | [ d ] when d.Code = code ->
        for p in parts do
            Expect.stringContains d.Message p (formatDiags [ d ])
    | ds -> failtestf "expected one %s, got:\n%s" code (formatDiags ds)

let ax = "axiom: A;\n"

[<Tests>]
let tests =
    testList
        "Checker"
        [ test "all spec examples check" {
              for name, src in ParserTests.specExamples do
                  let src = if src.Contains "axiom:" then src else ax + src

                  match Pipeline.compile src with
                  | Ok _ -> ()
                  | Error ds -> failtestf "%s:\n%s" name (formatDiags ds)
          }

          test "settings and defaults" {
              let m, _ = compileOk "settings { derivations = 4; angle = 360/8; }\naxiom: F;"
              Expect.equal m.Settings.Derivations 4 ""
              Expect.equal m.Settings.Angle 45.0 ""
              Expect.equal m.Settings.Step 1.0 "default step"
              Expect.equal m.Settings.Width 1.0 "default width"
              Expect.equal m.Settings.Taper 30.0 "default taper"
              Expect.equal m.Settings.Seed 0L "default seed (a run parameter)"
          }

          test "lets are evaluated in source order" {
              let m, _ =
                  compileOk "let c = 1;\nlet p = 0.3;\nlet q = c - p;\nlet h = (p*q)^0.5;\naxiom: F(h, q);"

              match m.Axiom with
              | [| LString.Mod("F", [| h; q |]) |] ->
                  Expect.floatClose Accuracy.veryHigh h (sqrt 0.21) ""
                  Expect.floatClose Accuracy.veryHigh q 0.7 ""
              | a -> failtestf "unexpected axiom %A" a
          }

          test "settings can use earlier lets and built-in functions" {
              let m, _ = compileOk "let n = 3;\nsettings { derivations = n + 1; angle = 360 / round(7.2); }\naxiom: F;"
              Expect.equal m.Settings.Derivations 4 ""
              Expect.floatClose Accuracy.veryHigh m.Settings.Angle (360.0 / 7.0) ""
          }

          test "settings can't use parameters" {
              expectError Codes.UnknownName 1 "settings { angle = x; }\naxiom: A(1);\nA(x) -> B;"
          }

          test "settings can't use later lets" {
              expectError Codes.LetUsedBeforeDefinition 1 "settings { angle = a; }\nlet a = 1;\naxiom: F;"
          }

          test "interleaved prelude" {
              let m, _ =
                  compileOk
                      "let a = 1; settings { angle = a * 10; } let b = 2; ignore: F; let c = a + b; axiom: F(c); F(x) -> F(x);"

              Expect.equal m.Settings.Angle 10.0 ""
              Expect.equal m.Context (IgnoreList(set [ "F" ])) ""
              Expect.equal m.Axiom [| LString.Mod("F", [| 3.0 |]) |] ""
          }

          test "interleaved prelude: no forward references" {
              expectError
                  Codes.LetUsedBeforeDefinition
                  1
                  "let a = 1; settings { angle = b; } let b = 2; axiom: F; F -> F;"
          }

          test "seed is an ordinary name" { compileOk "axiom: seed(1);\nseed(x) -> F(x);" |> ignore }
          test "v0.2: empty axiom" {
              let m, _ = compileOk "axiom: empty;"
              Expect.isEmpty m.Axiom ""
          }

          test "v0.2: cut in the axiom" {
              let m, _ = compileOk "axiom: A [ % ] %;"
              Expect.equal m.Axiom [| LString.Mod("A", [||]); LString.Push; LString.Cut; LString.Pop; LString.Cut |] ""
          }

          test "v0.2: tropism and elasticity defaults" {
              let m, _ = compileOk "axiom: F;"
              Expect.equal m.Settings.Tropism (Geometry.Vec3.create 0.0 -1.0 0.0) "gravity"
              Expect.equal m.Settings.Elasticity 0.0 "tropism off"
          }

          test "v0.2: tropism and elasticity values" {
              let m, _ =
                  compileOk "let e = 0.22;\nsettings { tropism = (-0.02, -1 + 0, cos(90)); elasticity = -e; }\naxiom: F;"

              Expect.equal m.Settings.Tropism.X -0.02 ""
              Expect.equal m.Settings.Tropism.Y -1.0 ""
              Expect.floatClose Accuracy.veryHigh m.Settings.Tropism.Z 0.0 ""
              Expect.equal m.Settings.Elasticity -0.22 "negative: bends away from T"
          }

          test "v0.2: tropism is stored as written, not normalized" {
              let m, _ = compileOk "settings { tropism = (0, 0, 3); }\naxiom: F;"
              Expect.equal m.Settings.Tropism (Geometry.Vec3.create 0.0 0.0 3.0) ""
          }

          test "v0.2: tropism can't be the zero vector" {
              expectError Codes.InvalidSetting 1 "settings { tropism = (0, 0, 0); }\naxiom: F;"
              expectError Codes.InvalidSetting 1 "settings { tropism = (0, -0, 0); }\naxiom: F;"
          }

          test "v0.2: tropism components are finite" {
              expectError Codes.InvalidSetting 1 "settings { tropism = (0, exp(1000), 0); }\naxiom: F;"
          }

          test "v0.2: tropism components are constant expressions" {
              expectCodes [ Codes.DivisionByZero; Codes.UnknownName ] "settings { tropism = (x, 1/0, 0); }\naxiom: F;"
              expectError Codes.LetUsedBeforeDefinition 1 "settings { tropism = (0, k, 0); }\nlet k = 1;\naxiom: F;"
          }

          test "v0.2: elasticity is finite" {
              expectError Codes.InvalidSetting 1 "settings { elasticity = -exp(1000); }\naxiom: F;"
          }

          test "v0.2: tropism set twice" {
              expectError Codes.DuplicateSetting 1 "settings { tropism = (0, -1, 0); tropism = (1, 0, 0); }\naxiom: F;"
          }

          test "v0.2: consider:" {
              let m, _ = compileOk "consider: M S;\naxiom: A;"
              Expect.equal m.Context (ConsiderList(set [ "M"; "S" ])) ""
          }

          test "v0.2: no list means every module is considered" {
              let m, _ = compileOk "axiom: A;"
              Expect.equal m.Context (IgnoreList Set.empty) ""
          }

          test "v0.2: not both ignore: and consider:" {
              expectError Codes.IgnoreAndConsider 3 "axiom: A;\nignore: F;\nconsider: G;"
              expectError Codes.IgnoreAndConsider 3 "axiom: A;\nconsider: G;\nignore: F;"
          }

          test "v0.2: duplicate consider:" {
              expectError Codes.DuplicateConsider 3 "axiom: A;\nconsider: F;\nconsider: G;"
          }

          test "v0.2: consider: after rules" {
              expectError Codes.DeclarationAfterRules 3 "axiom: A;\nA -> B;\nconsider: F;"
          }

          test "v0.2: consider: names are modules" {
              expectError Codes.NamespaceClash 1 "let M = 1;\nconsider: M;\naxiom: A;"
              expectError Codes.NamespaceClash 2 "axiom: A;\nconsider: sin;"
          }


          test "missing axiom" { expectCodes [ Codes.MissingAxiom ] "A -> B;" }
          test "duplicate axiom" { expectError Codes.DuplicateAxiom 2 "axiom: A;\naxiom: B;" }

          test "duplicate settings block" {
              expectError Codes.DuplicateSettings 3 "axiom: A;\nsettings { angle = 3; }\nsettings { step = 2; }"
          }

          test "duplicate ignore" { expectError Codes.DuplicateIgnore 3 "axiom: A;\nignore: F;\nignore: G;" }

          test "setting set twice" {
              expectError Codes.DuplicateSetting 4 "axiom: A;\nsettings {\n  angle = 3;\n  angle = 4;\n}"
          }

          test "declaration after rules" {
              for stmt in [ "let k = 1;"; "settings { angle = 3; }"; "ignore: F;" ] do
                  expectError Codes.DeclarationAfterRules 3 $"axiom: A;\nA -> B;\n%s{stmt}"

              expectError Codes.DeclarationAfterRules 2 "A -> B;\naxiom: A;"
              expectError Codes.DeclarationAfterRules 1 "A -> B; axiom: A;"
          }

          test "duplicate let" { expectError Codes.DuplicateLet 3 "axiom: A;\nlet a = 1;\nlet a = 2;" }

          test "let used before its definition" {
              expectError Codes.LetUsedBeforeDefinition 2 "axiom: A;\nlet a = b;\nlet b = 1;"
          }

          test "axiom sees only earlier lets" {
              expectError Codes.LetUsedBeforeDefinition 1 "axiom: F(k);\nlet k = 2;"

              let m, _ = compileOk "let k = 2;\naxiom: F(k);"
              Expect.equal m.Axiom [| LString.Mod("F", [| 2.0 |]) |] "earlier let is visible"
          }

          test "let using itself" { expectError Codes.LetUsedBeforeDefinition 2 "axiom: A;\nlet a = a + 1;" }

          test "rule using a later let" {
              expectCodes
                  [ Codes.LetUsedBeforeDefinition; Codes.DeclarationAfterRules ]
                  "axiom: A;\nA -> B(k);\nlet k = 1;"
          }

          test "unknown name" { expectError Codes.UnknownName 2 "axiom: A;\nA(x) -> B(y);" }
          test "module used as a value" { expectError Codes.NotAValue 2 "axiom: A;\nA(x) -> B(A);" }
          test "function used as a value" { expectError Codes.NotAValue 2 "axiom: A;\nA(x) -> B(sin);" }
          test "unknown function" { expectError Codes.UnknownFunction 2 "axiom: A;\nA(x) -> B(foo(x));" }
          test "parameter called as a function" { expectError Codes.UnknownFunction 2 "axiom: A;\nA(x) -> B(x(1));" }
          test "wrong arity in a constant expression doesn't crash" {
              expectError Codes.WrongArity 2 "axiom: A;\nsettings { angle = sin(); }"
              expectError Codes.WrongArity 1 "axiom: F(atan2(1));"
          }

          test "wrong arity" { expectError Codes.WrongArity 2 "axiom: A;\nA(x) -> B(atan2(x));" }
          test "duplicate parameter" { expectError Codes.DuplicateParameter 2 "axiom: A;\nA(x, x) -> B;" }
          test "duplicate parameter across contexts" { expectError Codes.DuplicateParameter 2 "axiom: A;\nA(x) < B(x) -> C;" }
          test "repeated wildcard is fine" { compileOk "axiom: A;\nA(_, _) -> B;" |> ignore }

          test "same parameter name in different rules is fine" {
              compileOk "axiom: A(1) B(2);\nA(x) -> A(x + 1);\nB(x) -> B(x * 2);" |> ignore
          }

          test "namespace: module and let" {
              expectMessage Codes.NamespaceClash [ "module (line 1)"; "`let` (line 2)" ] "axiom: L;\nlet L = 3;"
          }

          test "namespace: module and let, let first (modules aren't declared)" {
              expectMessage Codes.NamespaceClash [ "module (line 3)"; "`let` (line 1)" ] "let L = 3;\naxiom: A;\nA -> L;"
          }

          test "namespace: module and parameter" {
              expectMessage Codes.NamespaceClash [ "module (line 2)"; "parameter (line 2)" ] "axiom: A;\nA(B) -> B;"
              expectMessage Codes.NamespaceClash [ "module (line 1)"; "parameter (line 2)" ] "axiom: B;\nA(B) -> A;"
          }

          test "namespace: let and parameter" {
              expectMessage Codes.NamespaceClash [ "`let` (line 2)"; "parameter (line 3)" ] "axiom: A;\nlet k = 1;\nA(k) -> A;"
          }

          test "namespace: turtle F as parameter" { expectError Codes.NamespaceClash 2 "axiom: A;\nA(F) -> A;" }

          test "namespace: turtle F as let" {
              expectMessage Codes.NamespaceClash [ "predefined by the turtle"; "`let` (line 2)" ] "axiom: A;\nlet F = 1;"
          }

          test "namespace: built-in as let" { expectError Codes.NamespaceClash 2 "axiom: A;\nlet sin = 1;" }
          test "namespace: built-in as module" { expectError Codes.NamespaceClash 1 "axiom: max;" }
          test "namespace: built-in as parameter" { expectError Codes.NamespaceClash 2 "axiom: A;\nA(cos) -> A;" }
          test "case-sensitive names" { compileOk "axiom: H(1);\nH(h) -> H(h + 1);" |> ignore }

          test "derivations must be a non-negative integer" {
              expectError Codes.InvalidSetting 2 "axiom: A;\nsettings { derivations = 2.5; }"
              expectError Codes.InvalidSetting 2 "axiom: A;\nsettings { derivations = -1; }"
          }

          test "taper must be in [0, 100]" { expectError Codes.InvalidSetting 2 "axiom: A;\nsettings { taper = 120; }" }

          test "width must be finite and non-negative" {
              expectError Codes.InvalidSetting 2 "axiom: A;\nsettings { width = -1; }"
              compileOk "axiom: A;\nsettings { width = 0; }" |> ignore
          }

          test "time setting defaults to None and must be finite and non-negative" {
              let m0, _ = compileOk "axiom: A;"
              Expect.isNone m0.Settings.Time "default time is None"

              let mZero, _ = compileOk "axiom: A(0);\nsettings { time = 0; }"
              Expect.equal mZero.Settings.Time (Some 0.0) "time = 0 allowed"

              let mPos, _ = compileOk "axiom: A(0);\nsettings { time = 2.5; }"
              Expect.equal mPos.Settings.Time (Some 2.5) "time = 2.5"

              expectError Codes.InvalidSetting 2 "axiom: A(0);\nsettings { time = -1; }"
              expectError Codes.InvalidSetting 2 "axiom: A(0);\nsettings { time = exp(1000); }"
          }

          test "width_scale setting defaults to None and must be finite and greater than 0" {
              let m0, _ = compileOk "axiom: A;"
              Expect.isNone m0.Settings.WidthScale "default width_scale is None"

              let mPos, _ = compileOk "axiom: A;\nsettings { width_scale = 1; }"
              Expect.equal mPos.Settings.WidthScale (Some 1.0) "width_scale = 1"

              expectError Codes.InvalidSetting 2 "axiom: A;\nsettings { width_scale = 0; }"
              expectError Codes.InvalidSetting 2 "axiom: A;\nsettings { width_scale = -1; }"
              expectError Codes.InvalidSetting 2 "axiom: A;\nsettings { width_scale = exp(1000); }"
          }

          test "invalid setting points at its entry" {
              expectError Codes.InvalidSetting 3 "axiom: A;\nsettings {\n  taper = 120;\n}"
          }

          test "axiom evaluation error points at the failing module" {
              match compileErrors "axiom:\n  F\n  G(1/0);" with
              | [ d ] when d.Code = Codes.DivisionByZero ->
                  Expect.equal (d.Pos |> Option.map (fun p -> p.Line, p.Column)) (Some(3, 3)) (formatDiags [ d ])
              | ds -> failtestf "expected one division by zero, got:\n%s" (formatDiags ds)
          }

          test "division by zero in a let" { expectError Codes.DivisionByZero 2 "axiom: A;\nlet a = 1/0;" }
          test "NaN in a setting" { expectError Codes.NotANumber 2 "axiom: A;\nsettings { angle = sqrt(-1); }" }

          test "reports several errors" {
              expectCodes [ Codes.UnknownName; Codes.UnknownName ] "axiom: A;\nA -> B(x);\nB -> C(y);"
          }

          test "unreachable rule warning" {
              let _, warnings = compileOk "axiom: A;\nA -> B;\nA -> C;"

              match warnings with
              | [ w ] ->
                  Expect.equal w.Code Codes.UnreachableRule ""
                  Expect.equal (w.Pos |> Option.map _.Line) (Some 3) ""
              | ws -> failtestf "unexpected warnings:\n%s" (formatDiags ws)
          }

          test "no unreachable warning after a literal pattern, guard or context" {
              let _, warnings =
                  compileOk "axiom: A(0);\nA(0) -> B;\nA(t) : when t > 1 -> C;\nB < A(t) -> D;\nA(t) -> A(t+1);"

              Expect.isEmpty warnings ""
          }

          test "rule order: context rules first" {
              let m, _ = compileOk "axiom: A;\nA -> B;\nC < A -> D;"
              Expect.equal (m.Productions |> List.map _.HasContext) [ false; true ] "source order kept in the model"
          }

          test "v0.3: timed model compiles, sets default time = 0, keeps as rules" {
              let m, _ = compileOk "axiom: a(0) [ +(45) s(0) ];\na at 1 -> a(0) s(0);\na(t) as F(t);\ns(t) as F(1 - exp(-t));"
              Expect.isTrue (Model.isTimed m) "isTimed"
              Expect.equal m.Settings.Time (Some 0.0) "default timed Time = Some 0.0"
              Expect.equal m.TimedProductions.Length 1 "one timed production"
              Expect.equal m.TimedProductions[0].Name "a" "predecessor"
              Expect.equal m.TimedProductions[0].TerminalAge 1.0 "terminal age"
              Expect.equal m.Interpretations.Length 2 "as rules preserved"
          }

          test "v0.3: mixed timed and discrete constructs -> RP0120" {
              expectError Codes.MixedTimedAndDiscrete 1 "settings { time = 1; derivations = 2; }\naxiom: a(0);"
              expectError Codes.MixedTimedAndDiscrete 1 "settings { derivations = 2; time = 1; }\naxiom: a(0);"
              expectError Codes.MixedTimedAndDiscrete 3 "settings { time = 1; }\naxiom: a(0);\na -> b;"
              expectError Codes.MixedTimedAndDiscrete 3 "settings { derivations = 1; }\naxiom: a(0);\na at 1 -> a(0);"
              expectError Codes.MixedTimedAndDiscrete 3 "axiom: a(0);\na -> b;\nc at 1 -> c(0);"
              expectError Codes.MixedTimedAndDiscrete 3 "axiom: a(0);\na at 1 -> a(0);\nb -> c;"
          }

          test "v0.3: duplicate at rule -> RP0121" {
              expectError Codes.DuplicateTimedRule 3 "axiom: a(0);\na at 1 -> a(0);\na at 2 -> a(0);"
          }

          test "v0.3: invalid timed terminal age and module ages -> RP0122" {
              expectError Codes.InvalidTimedAge 2 "axiom: a(0);\na at 0 -> a(0);"
              expectError Codes.InvalidTimedAge 2 "axiom: a(0);\na at -1 -> a(0);"
              expectError Codes.InvalidTimedAge 2 "axiom: a(0);\na at exp(1000) -> a(0);"
              expectError Codes.InvalidTimedAge 1 "axiom: a(-0.1);\na at 1 -> a(0);"
              expectError Codes.InvalidTimedAge 1 "axiom: a(1.1);\na at 1 -> a(0);"
              // tau = beta is allowed in axiom:
              compileOk "axiom: a(1);\na at 1 -> a(0);" |> ignore
              // C2: 0 <= alpha < beta in at successors (alpha = beta is rejected)
              expectError Codes.InvalidTimedAge 2 "axiom: a(0);\na at 1 -> a(1);"
              expectError Codes.InvalidTimedAge 2 "axiom: a(0);\na at 1 -> a(-0.1);"
              expectError Codes.InvalidTimedAge 2 "axiom: a(0);\na at 1 -> a(0) b(0.5);\nb at 0.5 -> b(0);"
              // Non-dividing modules require finite >= 0
              compileOk "settings { time = 1; }\naxiom: s(100);" |> ignore
              expectError Codes.InvalidTimedAge 2 "settings { time = 1; }\naxiom: s(-0.1);"
              expectError Codes.InvalidTimedAge 2 "settings { time = 1; }\naxiom: s(exp(1000));"
              expectError Codes.InvalidTimedAge 2 "axiom: a(0);\na at 1 -> s(-1);"
          }

          test "v0.3: invalid timed modules, turtle rules, and cut -> RP0123" {
              // Turtle modules cannot be at predecessors
              for t in [ "F"; "f"; "G"; "+"; "-"; "!"; "'" ] do
                  expectError Codes.InvalidTimedModule 2 $"axiom: a(0);\n%s{t} at 1 -> a(0);"

              // Cut % not allowed in timed axiom or at successor
              expectError Codes.InvalidTimedModule 2 "settings { time = 1; }\naxiom: [ % a(0) ];"
              expectError Codes.InvalidTimedModule 2 "axiom: a(0);\na at 1 -> [ % a(0) ];"

              // Non-turtle modules in timed axiom and at successors must have arity 1
              expectError Codes.InvalidTimedModule 2 "settings { time = 1; }\naxiom: a;"
              expectError Codes.InvalidTimedModule 2 "settings { time = 1; }\naxiom: a(0, 1);"
              expectError Codes.InvalidTimedModule 2 "axiom: a(0);\na at 1 -> b;"
              expectError Codes.InvalidTimedModule 2 "axiom: a(0);\na at 1 -> b(0, 1);"

              // Turtle symbols pass through without arity-1 restriction, and `as` rules remain normal
              compileOk "axiom: +(30) F a(0) !;\na at 1 -> [ -(45) F(2) a(0) ];\na(t) as K(t, 2);\nK(t, s) as F(t * s);"
              |> ignore
          }

          test "v0.3: timed rules participate in namespace and prelude-order checks" {
              expectError Codes.NamespaceClash 1 "let a = 1;\naxiom: b(0);\na at 1 -> b(0);"
              expectError Codes.NamespaceClash 1 "let b = 1;\naxiom: a(0);\na at 1 -> b(0);"
              expectError Codes.DeclarationAfterRules 2 "a at 1 -> a(0);\naxiom: a(0);"
          }

          testList
              "v0.3 include"
              [ test "populates Model.Includes in source order and allows rules and as rules" {
                    let m, _ =
                        compileOk
                            "include L = \"leaf.s\";\ninclude K = \"petal.s\";\naxiom: ~L(1) K(1);\nL(t) -> L(t+1);\nK(t) as ~K(t);"

                    Expect.equal
                        (m.Includes |> List.map (fun d -> d.Name, d.Path, d.Pos.Line))
                        [ "L", "leaf.s", 1; "K", "petal.s", 2 ]
                        "source order"
                }
                test "clashes with let and rule parameters (RP0101)" {
                    expectError Codes.NamespaceClash 2 "include L = \"leaf.s\";\nlet L = 3;\naxiom: F;"
                    expectError Codes.NamespaceClash 3 "include L = \"leaf.s\";\naxiom: A(1);\nA(L) -> F;"
                }
                test "duplicate include name (RP0118)" {
                    expectError Codes.DuplicateInclude 2 "include L = \"a.s\";\ninclude L = \"b.s\";\naxiom: F;"
                }
                test "invalid include names: builtin, turtle, turtle symbol (RP0119)" {
                    expectError Codes.InvalidIncludeName 1 "include sin = \"a.s\";\naxiom: F;"
                    expectError Codes.InvalidIncludeName 1 "include F = \"a.s\";\naxiom: F;"
                    expectError Codes.InvalidIncludeName 1 "include + = \"a.s\";\naxiom: F;"
                    expectError Codes.InvalidIncludeName 1 "include ~ = \"a.s\";\naxiom: F;"
                }
                test "include after rules (RP0113)" {
                    expectError Codes.DeclarationAfterRules 3 "axiom: A;\nA -> B;\ninclude L = \"a.s\";"
                }
                test "~ passes through untimed in timed models" {
                    let m, _ = compileOk "include L = \"leaf.s\";\nsettings { time = 1; }\naxiom: a(0);\na at 1 -> a(0);\na(t) as ~L(t);"
                    Expect.isTrue (Model.isTimed m) "timed model with include"
                    compileOk "settings { time = 1; }\naxiom: ~ a(0);" |> ignore
                } ]

          testList
              "BP.3.5 fn and math built-ins"
              [ test "valid prelude interleaving, compiled CFn[], and calls from let/settings/axiom/rules" {
                    let src =
                        """
let scale = 2;
fn sq(x) = x * x;
let s2 = sq(scale + 1);
fn blend(t) = lerp(1, s2, smoothstep(0, 1, clamp(t, 0, 1)));
settings { angle = blend(0.5) * 10; derivations = 2; }
axiom: F(blend(0.25)) A(0.5);
A(t) -> F(blend(t)) A(clamp(t + 0.25, 0, 1));
F(t) as F(sq(t));
"""

                    let m, ws = compileOk src
                    Expect.isEmpty ws "no warnings"
                    Expect.equal m.Functions.Length 2 "two compiled CFns"
                    Expect.equal m.Functions[0].Name "sq" "fn 0"
                    Expect.equal m.Functions[0].Arity 1 "fn 0 arity"
                    Expect.equal m.Functions[1].Name "blend" "fn 1"
                    Expect.equal m.Functions[1].Arity 1 "fn 1 arity"
                    // s2 = 9, blend(0.5) = lerp(1, 9, 0.5) = 5 -> angle = 50
                    Expect.floatClose Accuracy.veryHigh m.Settings.Angle 50.0 "settings called fn"

                    match m.Axiom with
                    | [| LString.Mod("F", [| v |]); LString.Mod("A", [| 0.5 |]) |] ->
                        // smoothstep(0, 1, 0.25) = 0.15625, lerp(1, 9, 0.15625) = 2.25
                        Expect.floatClose Accuracy.veryHigh v 2.25 "axiom called fn"
                    | a -> failtestf "unexpected axiom %A" a
                }

                test "source-order visibility: self-recursion, mutual recursion, and forward calls -> RP0127" {
                    expectMessage
                        Codes.FnUsedBeforeDefinition
                        [ "h"; "recursively" ]
                        "fn h(x) = h(x - 1);\naxiom: F;"

                    expectError Codes.FnUsedBeforeDefinition 1 "fn a(x) = b(x);\nfn b(x) = a(x);\naxiom: F;"
                    expectError Codes.FnUsedBeforeDefinition 1 "let y = h(1);\nfn h(x) = x;\naxiom: F;"
                    expectError Codes.FnUsedBeforeDefinition 1 "settings { angle = h(1); }\nfn h(x) = x;\naxiom: F;"
                    expectError Codes.FnUsedBeforeDefinition 1 "axiom: F(h(1));\nfn h(x) = x;"
                    expectError Codes.LetUsedBeforeDefinition 1 "fn h(x) = x + k;\nlet k = 1;\naxiom: F;"
                }

                test "duplicate fn -> RP0124" {
                    expectError Codes.DuplicateFn 2 "fn h(x) = x;\nfn h(y) = y * 2;\naxiom: F;"
                }

                test "single-namespace clashes with fn and fn params -> RP0101 (single diagnostic on let/fn)" {
                    // let/fn clash emits exactly ONE RP0101 in either declaration order
                    expectCodes [ Codes.NamespaceClash ] "let k = 1;\nfn k(x) = x;\naxiom: F;"
                    expectCodes [ Codes.NamespaceClash ] "fn k(x) = x;\nlet k = 1;\naxiom: F;"

                    // fn vs module, turtle (F, f, StartGC), include, built-in, rule param
                    expectError Codes.NamespaceClash 1 "fn A(x) = x;\naxiom: A;"
                    expectError Codes.NamespaceClash 1 "fn F(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn f(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn StartGC(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 2 "include Leaf = \"leaf.s\";\nfn Leaf(x) = x;\naxiom: ~Leaf;"
                    expectError Codes.NamespaceClash 1 "fn sin(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn clamp(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn lerp(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn smoothstep(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 3 "fn h(x) = x;\naxiom: A(1);\nA(h) -> F;"

                    // fn param vs module, turtle, include, let (earlier & later), fn (earlier, self, later), built-in
                    expectError Codes.NamespaceClash 1 "fn h(A) = A;\naxiom: A;"
                    expectError Codes.NamespaceClash 1 "fn h(F) = F;\naxiom: F;"
                    expectError Codes.NamespaceClash 2 "include Leaf = \"leaf.s\";\nfn h(Leaf) = Leaf;\naxiom: ~Leaf;"
                    expectError Codes.NamespaceClash 2 "let k = 1;\nfn h(k) = k;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn h(k) = k;\nlet k = 1;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn h(h) = h;\naxiom: F;"
                    expectError Codes.NamespaceClash 2 "fn g(x) = x;\nfn h(g) = g;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn h(g) = g;\nfn g(x) = x;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn h(sin) = sin;\naxiom: F;"
                    expectError Codes.NamespaceClash 1 "fn h(clamp) = clamp;\naxiom: F;"

                    // modules named like new built-ins
                    expectError Codes.NamespaceClash 1 "axiom: clamp;"
                    expectError Codes.NamespaceClash 1 "axiom: lerp;"
                    expectError Codes.NamespaceClash 1 "axiom: smoothstep;"
                }

                test "duplicate fn parameter -> RP0102 and local parameter reuse across fns/rules succeeds" {
                    expectError Codes.DuplicateParameter 1 "fn h(x, x) = x;\naxiom: F;"

                    let m, _ =
                        compileOk
                            "fn h(t) = t * 2;\nfn g(t) = h(t) + 1;\naxiom: A(3);\nA(t) -> F(g(t));\nF(t) as F(h(t));"

                    Expect.equal m.Functions.Length 2 "two fns share local param name t"
                }

                test "wrong arity (RP0107), bare fn value including forward bare fn (RP0111), declaration after rules (RP0113)" {
                    expectError Codes.WrongArity 2 "fn h(x) = x;\nlet a = h();\naxiom: F;"
                    expectError Codes.WrongArity 2 "fn h(x) = x;\nlet a = h(1, 2);\naxiom: F;"
                    expectError Codes.WrongArity 2 "fn h(x, y) = x + y;\nlet a = h(1);\naxiom: F;"
                    expectError Codes.WrongArity 1 "let a = clamp(1, 2);\naxiom: F;"
                    expectError Codes.WrongArity 1 "let a = lerp(1, 2);\naxiom: F;"
                    expectError Codes.WrongArity 1 "let a = smoothstep(0, 1);\naxiom: F;"
                    expectError Codes.UnknownFunction 1 "fn h(x) = x(1);\naxiom: F;"
                    // Calling a fn with duplicate params from a prelude let reports RP0102 without IndexOutOfRangeException
                    expectError Codes.DuplicateParameter 1 "fn h(x, x, y) = y;\nlet z = h(1, 2, 3);\naxiom: F;"

                    // Bare fn as value (after definition, forward, and inside own body)
                    expectError Codes.NotAValue 2 "fn h(x) = x;\nlet y = h;\naxiom: F;"
                    expectError Codes.NotAValue 1 "let y = h;\nfn h(x) = x;\naxiom: F;"
                    expectError Codes.NotAValue 1 "fn h(x) = h + x;\naxiom: F;"

                    // Declaration after rules
                    expectError Codes.DeclarationAfterRules 3 "axiom: A;\nA -> B;\nfn h(x) = x;"
                }

                test "2000 fn declarations compile in linear time without quadratic reallocation" {
                    let sb = System.Text.StringBuilder()

                    for i in 1..2000 do
                        sb.AppendLine($"fn fn%d{i}(x) = x + %d{i};") |> ignore

                    sb.AppendLine("let last = fn2000(1);") |> ignore
                    sb.AppendLine("axiom: F(last);") |> ignore

                    let sw = System.Diagnostics.Stopwatch.StartNew()
                    let m, _ = compileOk (sb.ToString())
                    sw.Stop()

                    Expect.equal m.Functions.Length 2000 "2000 compiled functions"
                    Expect.equal (LString.format m.Axiom) "F(2001)" "fn2000(1) = 2001"
                    Expect.isLessThan sw.Elapsed.TotalSeconds 2.0 "compiles in linear time"
                }

                test "compile-time domain error (RP0209) and call-by-value attribution in prelude" {
                    expectError Codes.DomainError 1 "let a = clamp(0.5, 2, 1);\naxiom: F;"
                    expectError Codes.DomainError 1 "let a = smoothstep(1, 0, 0.5);\naxiom: F;"
                    expectError Codes.DomainError 1 "settings { angle = smoothstep(1, 1, 0.5); }\naxiom: F;"
                    expectError Codes.DomainError 1 "axiom: F(clamp(0.5, 2, 1));"

                    // k(1/0) fails with RP0201 without blaming k
                    match compileErrors "fn k(x) = 42;\nlet a = k(1 / 0);\naxiom: F;" with
                    | [ d ] ->
                        Expect.equal d.Code Codes.DivisionByZero "RP0201"
                        Expect.equal (d.Pos |> Option.map _.Line) (Some 2) "points at let"
                        Expect.isFalse (d.Message.Contains "fn k") $"must not blame k: %s{d.Message}"
                    | ds -> failtestf "expected single RP0201, got:\n%s" (formatDiags ds)
                }

                test "compile-time exponential DAG DoS fails fast with RP0210" {
                    let sb = System.Text.StringBuilder()
                    sb.AppendLine("fn f0(x) = x + 1;") |> ignore

                    for i in 1..30 do
                        sb.AppendLine($"fn f%d{i}(x) = f%d{i - 1}(x) + f%d{i - 1}(x);") |> ignore

                    sb.AppendLine("let boom = f30(1);") |> ignore
                    sb.AppendLine("axiom: F;") |> ignore

                    let sw = System.Diagnostics.Stopwatch.StartNew()
                    let ds = compileErrors (sb.ToString())
                    sw.Stop()

                    Expect.equal (ds |> List.map _.Code) [ Codes.EvalLimitExceeded ] "RP0210"
                    Expect.isLessThan sw.Elapsed.TotalMilliseconds 500.0 "fails in milliseconds"
                }

                test "timed models can call fn helpers in settings, axiom, at rules, and as rules" {
                    let src =
                        """
fn dur(k) = clamp(k, 0.5, 2.0);
fn grow(tau) = lerp(0.5, 2.5, smoothstep(0, 1, tau));
settings { time = dur(1.5); }
axiom: a(0);
a at dur(1.0) -> a(0) b(0);
a(tau) as F(grow(tau));
b(tau) as F(grow(tau * 0.5));
"""

                    let m, _ = compileOk src
                    Expect.isTrue (Model.isTimed m) "timed model"
                    Expect.equal m.Settings.Time (Some 1.5) "settings time used fn"
                    Expect.equal m.TimedProductions[0].TerminalAge 1.0 "at terminal age used fn"
                } ]

          testList
              "BP.3.5 queries (?P / ?H)"
              [ test "Model.queryModuleNames is distinct from turtleModuleNames and HasQueries tracks axiom and -> successors" {
                    Expect.equal Model.queryModuleNames (set [ "?P"; "?H" ]) "queryModuleNames"
                    Expect.isEmpty (Set.intersect Model.queryModuleNames Model.turtleModuleNames) "disjoint from turtleModuleNames"

                    let mNone, _ = compileOk "axiom: F;\nF -> F F;"
                    Expect.isFalse mNone.HasQueries "no queries"

                    // Query only in ignore / consider / -> head / as left context -> HasQueries = false
                    let mHeadOnly, _ =
                        compileOk
                            "ignore: ?P ?H;\naxiom: F A;\n?P(x, y, z) < A > ?H(hx, hy, hz) -> F(x + hx);\n?P(_, y, _) < A as F(y);"

                    Expect.isFalse mHeadOnly.HasQueries "head/ignore/as-left only does not set HasQueries"

                    // Query in axiom (including nested branch) -> HasQueries = true
                    let mAxiomP, _ = compileOk "axiom: [ ?P(0, 0, 0) ];"
                    Expect.isTrue mAxiomP.HasQueries "axiom ?P"

                    let mAxiomH, _ = compileOk "axiom: F ?H(0, 0, 0);"
                    Expect.isTrue mAxiomH.HasQueries "axiom ?H"

                    // Query in -> successor (simple, guarded, guarded else, weighted, weighted else) -> HasQueries = true
                    for src in
                        [ "axiom: A;\nA -> [ ?P(0, 0, 0) F ];"
                          "axiom: A;\nA : when 1 -> ?H(0, 0, 0) else -> F;"
                          "axiom: A;\nA : when 0 -> F else -> ?P(0, 0, 0);"
                          "axiom: A;\nA : weight 1 -> ?H(0, 0, 0);"
                          "axiom: A;\nA : when 0 weight 1 -> F else -> ?P(0, 0, 0);" ] do
                        let m, _ = compileOk src
                        Expect.isTrue m.HasQueries $"HasQueries true for: %s{src}"
                }

                test "enforces strict arity 3 (RP0125) in axiom, -> heads/contexts/successors, and as left contexts" {
                    // axiom: arity 0, 1, 2, 4 (top-level and branched)
                    expectError Codes.InvalidQueryArity 1 "axiom: ?P;"
                    expectError Codes.InvalidQueryArity 1 "axiom: ?H(1);"
                    expectError Codes.InvalidQueryArity 1 "axiom: [ ?P(1, 2) ];"
                    expectError Codes.InvalidQueryArity 1 "axiom: ?H(1, 2, 3, 4);"

                    // -> production heads & contexts
                    expectError Codes.InvalidQueryArity 2 "axiom: F;\n?P(x, y) -> empty;"
                    expectError Codes.InvalidQueryArity 2 "axiom: F;\n?H(x, y) < A -> B;"
                    expectError Codes.InvalidQueryArity 2 "axiom: F;\nA > ?P(x) -> B;"
                    expectError Codes.InvalidQueryArity 2 "axiom: F;\nA > [ ?H ] -> B;"

                    // -> production successors (simple, guarded, weighted, else)
                    expectError Codes.InvalidQueryArity 2 "axiom: A;\nA -> ?P(0, 0);"
                    expectError Codes.InvalidQueryArity 2 "axiom: A;\nA : when 1 -> ?H(0) else -> F;"
                    expectError Codes.InvalidQueryArity 2 "axiom: A;\nA : when 1 -> F else -> [ ?P ];"
                    expectError Codes.InvalidQueryArity 2 "axiom: A;\nA : weight 1 -> ?H(0, 0, 0, 0);"

                    // as interpretation left context (arity != 3 -> RP0125; arity 3 -> allowed)
                    expectError Codes.InvalidQueryArity 2 "axiom: A;\n?P(x, y) < A as F;"
                    expectError Codes.InvalidQueryArity 2 "axiom: A;\n?H < A as F;"
                    let _, ws = compileOk "axiom: ?P(0, 0, 0) ?H(0, 0, 0) A;\n?P(_, y, _) ?H(_, hy, _) < A as F(y + hy);"
                    Expect.isEmpty ws "arity 3 in as left context is valid"
                }

                test "rejects ?P/?H as as strict predecessor, as right context, and as successor with RP0126" {
                    // strict predecessor (arity 3 and wrong arity both emit RP0126, not RP0125)
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: F;\n?P(x, y, z) as F;"
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: F;\n?H(x) as F;"

                    // as right context (top-level, branched, and wrong arity)
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: A;\nA > ?P(x, y, z) as F;"
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: A;\nA > [ ?H(x, y, z) ] as F;"
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: A;\nA > ?P(x) as F;"

                    // as successor (simple, guarded, else, branched, wrong arity)
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: A;\nA as ?P(0, 0, 0) F;"
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: A;\nA as [ ?H(0, 0, 0) ];"
                    expectCodes [ Codes.QueryNotAllowed ] "axiom: A;\nA : when 1 as F else as ?P(0);"
                }

                test "rejects include ?P / include ?H with RP0119 and allows ?P/?H in ignore:/consider:" {
                    expectCodes [ Codes.InvalidIncludeName ] "include ?P = \"leaf.s\";\naxiom: F;"
                    expectCodes [ Codes.InvalidIncludeName ] "include ?H = \"leaf.s\";\naxiom: F;"

                    let mIgn, ws1 = compileOk "ignore: ?P ?H;\naxiom: F ?P(0, 0, 0) A;\nF < A -> B;"
                    Expect.isEmpty ws1 "ignore ?P ?H valid"
                    Expect.equal mIgn.Context (IgnoreList(set [ "?P"; "?H" ])) "ignore set"

                    let mCons, ws2 = compileOk "consider: ?P A;\naxiom: F ?P(0, 0, 0) A;\n?P(_, y, _) < A -> F(y);"
                    Expect.isEmpty ws2 "consider ?P valid"
                    Expect.equal mCons.Context (ConsiderList(set [ "?P"; "A" ])) "consider set"
                }

                test "rejects ?P/?H anywhere in timed models with RP0123 and short-circuits arity-1 check" {
                    // axiom (arity 3 and arity 1): single RP0123, never timed arity-1 or RP0125
                    for src in
                        [ "settings { time = 1; }\naxiom: ?P(0, 0, 0) a(0);\na at 1 -> a(0) a(0);"
                          "settings { time = 1; }\naxiom: ?H(0) a(0);\na at 1 -> a(0) a(0);"
                          "settings { time = 1; }\naxiom: ?P(0, 0, 0) a(0);" ] do
                        let ds = compileErrors src
                        Expect.equal (ds |> List.map _.Code) [ Codes.InvalidTimedModule ] $"single RP0123: %s{src}"
                        Expect.stringContains ds[0].Message "query module" "mentions query module (short-circuited arity-1)"

                    // at predecessor
                    for src in
                        [ "axiom: a(0);\n?P at 1 -> a(0);"
                          "axiom: a(0);\n?H at 1 -> a(0);" ] do
                        let ds = compileErrors src
                        Expect.equal (ds |> List.map _.Code) [ Codes.InvalidTimedModule ] $"at pred RP0123: %s{src}"

                    // at successor (arity 3 and arity 1)
                    for src in
                        [ "axiom: a(0);\na at 1 -> ?P(0, 0, 0) a(0);"
                          "axiom: a(0);\na at 1 -> ?H(0) a(0);" ] do
                        let ds = compileErrors src
                        Expect.equal (ds |> List.map _.Code) [ Codes.InvalidTimedModule ] $"at succ RP0123: %s{src}"
                        Expect.stringContains ds[0].Message "query module" "short-circuited arity-1"

                    // as rules (left context, strict pred, right context, successor)
                    for src in
                        [ "axiom: a(0);\na at 1 -> a(0);\n?P(x, y, z) < a(t) as F(t);"
                          "axiom: a(0);\na at 1 -> a(0);\n?H(x, y, z) as F;"
                          "axiom: a(0);\na at 1 -> a(0);\na(t) > ?P(x, y, z) as F(t);"
                          "axiom: a(0);\na at 1 -> a(0);\na(t) as ?H(0, 0, 0) F(t);" ] do
                        let ds = compileErrors src
                        Expect.equal (ds |> List.map _.Code) [ Codes.InvalidTimedModule ] $"timed as RP0123: %s{src}"

                    // ignore: and consider:
                    expectCodes [ Codes.InvalidTimedModule ] "settings { time = 1; }\nignore: ?P;\naxiom: a(0);"
                    expectCodes [ Codes.InvalidTimedModule ] "settings { time = 1; }\nconsider: a ?H;\naxiom: a(0);"
                }

                test "dummy arguments of ?P/?H in axiom are still checked and evaluated" {
                    expectCodes [ Codes.DivisionByZero ] "axiom: ?P(1 / 0, 0, 0);"
                    expectCodes [ Codes.UnknownName ] "axiom: ?H(nope, 0, 0);"
                }

                test "mixed timed+discrete models with queries and include ?P in timed model" {
                    // include ?P in timed model emits RP0119 cleanly without spurious RP0123
                    expectCodes [ Codes.InvalidIncludeName ] "settings { time = 1; }\ninclude ?P = \"leaf.s\";\naxiom: a(0);"

                    // Mixed model with `?P at 1` reports both RP0123 (at pred) and RP0120 (mixed)
                    let dsMixedAt = compileErrors "settings { derivations = 1; }\naxiom: a(0);\n?P at 1 -> a(0);"
                    Expect.contains (dsMixedAt |> List.map _.Code) Codes.InvalidTimedModule "RP0123 on ?P at"
                    Expect.contains (dsMixedAt |> List.map _.Code) Codes.MixedTimedAndDiscrete "RP0120 mixed"

                    // Mixed model with valid arity-3 ?P in axiom reports RP0120 (no spurious RP0125)
                    expectCodes [ Codes.MixedTimedAndDiscrete ] "settings { time = 1; }\naxiom: ?P(0, 0, 0) a(0);\na(x) -> a(x);"
                } ]

          testList
              "v1.0-P1 built-in protection and noise checks"
              [ test "Builtins.isBuiltin protects all 12 new P1 built-ins against namespace clashes, bare value use, and include" {
                    let allNew =
                        [ "vec3"
                          "dot"
                          "cross"
                          "length"
                          "normalize"
                          "rotate_axis"
                          "hash"
                          "hash2"
                          "noise3"
                          "fbm3"
                          "rand"
                          "randn" ]

                    for name in allNew do
                        Expect.isTrue (Builtins.isBuiltin name) $"Builtins.isBuiltin %s{name}"
                        expectError Codes.NamespaceClash 1 $"let %s{name} = 1;\naxiom: F;"
                        expectError Codes.NamespaceClash 1 $"fn %s{name}(x) = x;\naxiom: F;"
                        expectError Codes.NamespaceClash 1 $"axiom: %s{name};"
                        expectError Codes.NamespaceClash 2 $"axiom: A(1);\nA(%s{name}) -> F;"
                        expectError Codes.NotAValue 1 $"let k = %s{name};\naxiom: F;"
                        expectError Codes.InvalidIncludeName 1 $"include %s{name} = \"leaf.s\";\naxiom: F;"
                }

                test "hash, hash2, noise3, fbm3 validate arity (RP0107) and domain errors in prelude (RP0209)" {
                    expectError Codes.WrongArity 1 "let x = hash(1, 2);\naxiom: F;"
                    expectError Codes.WrongArity 1 "let x = hash2(1);\naxiom: F;"
                    expectError Codes.WrongArity 1 "let x = noise3(1, 2);\naxiom: F;"
                    expectError Codes.WrongArity 1 "let x = fbm3(1, 2, 3);\naxiom: F;"
                    expectError Codes.DomainError 1 "let x = fbm3(0, 0, 0, 0);\naxiom: F;"
                    expectError Codes.DomainError 1 "let x = fbm3(0, 0, 0, 17);\naxiom: F;"
                    expectError Codes.DomainError 1 "let x = fbm3(0, 0, 0, 2.5);\naxiom: F;"
                    expectError Codes.DomainError 1 "let x = hash(1e308 * 10);\naxiom: F;"
                    expectError Codes.DomainError 1 "let x = noise3(1e308 * 10, 0, 0);\naxiom: F;"

                    let m, ws =
                        compileOk
                            "let a = hash(0);\nlet b = hash2(1, 2);\nlet c = noise3(0.5, 0.5, 0.5);\nlet d = fbm3(1e308, 0, 0, 4);\naxiom: F(a + b + c + d);"

                    Expect.isEmpty ws "no warnings"
                    Expect.equal m.Axiom.Length 1 "axiom compiled"
                } ] ]
