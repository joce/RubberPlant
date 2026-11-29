module RubberPlant.Tests.DerivationTests

open Expecto
open RubberPlant
open RubberPlant.Model
open RubberPlant.Tests.TestUtil
open RubberPlant.Tests.CheckerTests

/// Every derivation step, formatted.
let steps (src: string) =
    let m, _ = compileOk src

    match Derivation.deriveSteps m with
    | Ok ss -> ss |> List.map LString.format
    | Error ds -> failtestf "derivation failed:\n%s" (formatDiags ds)

let derived src = steps src |> List.last

/// The derived string with this seed, a run parameter set by the host (§4.7).
let derivedWithSeed (seed: int64) (src: string) =
    let m, _ = compileOk src

    match Derivation.derive { m with Settings = { m.Settings with Seed = seed } } with
    | Ok s -> LString.format s
    | Error ds -> failtestf "derivation failed:\n%s" (formatDiags ds)

let drawing (src: string) =
    let m, _ = compileOk src

    match Derivation.derive m |> Result.bind (Derivation.interpret m) with
    | Ok s -> LString.format s
    | Error ds -> failtestf "failed:\n%s" (formatDiags ds)

let runtimeError (src: string) =
    let m, _ = compileOk src

    match Derivation.derive m with
    | Ok s -> failtestf "expected a runtime error, got %s" (LString.format s)
    | Error [ d ] -> d
    | Error ds -> failtestf "expected one error, got:\n%s" (formatDiags ds)

let count (name: string) (s: string) =
    s.Split([| ' '; '['; ']'; '+'; '-' |], System.StringSplitOptions.RemoveEmptyEntries)
    |> Array.filter ((=) name)
    |> Array.length

let d0l =
    testList
        "D0L"
        [ test "Anabaena catenula (ABOP §1.2, Fig 1.3)" {
              let src =
                  "settings { derivations = 4; }\naxiom: ar;\nar -> al br;\nal -> bl ar;\nbr -> ar;\nbl -> al;"

              Expect.equal
                  (steps src)
                  [ "ar"; "al br"; "bl ar ar"; "al al br al br"; "bl ar bl ar ar bl ar ar" ]
                  ""
          }

          test "Koch island, one step" {
              Expect.equal
                  (derived "settings { derivations = 1; }\naxiom: F-F-F-F;\nF -> F-F+F+F F-F-F+F;")
                  "F-F+F+F F-F-F+F-F-F+F+F F-F-F+F-F-F+F+F F-F-F+F-F-F+F+F F-F-F+F"
                  ""
          }

          test "modules without a rule are copied" {
              Expect.equal (derived "settings { derivations = 2; }\naxiom: A[B]C;\nA -> A A;") "A A A A[B]C" ""
          }

          test "identity is name plus parameter count" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A A(1) A(1,2);\nA(t) -> B;") "A B A(1,2)" ""
          }

          test "Fig 1.24a growth" {
              let s = derived "settings { derivations = 5; }\naxiom: F;\nF -> F[+F]F[-F]F;"
              Expect.equal (count "F" s) 3125 "5^5 segments"
          } ]

let parametric =
    testList
        "parametric"
        [ test "L-system 1.7 (ABOP Fig 1.32)" {
              let src =
                  "settings { derivations = 4; }\naxiom: B(2)A(4,4);\nA(x,y) :\n when y <= 3 -> A(x*2, x+y)\n else -> B(x) A(x/y, 0);\nB(x) :\n when x < 1 -> C\n else -> B(x-1);"

              Expect.equal
                  (steps src)
                  [ "B(2)A(4,4)"
                    "B(1)B(4)A(1,0)"
                    "B(0)B(3)A(2,1)"
                    "C B(2)A(4,3)"
                    "C B(1)A(8,7)" ]
                  ""
          }

          test "literal patterns" {
              let src =
                  "settings { derivations = 3; }\naxiom: F(1,0);\nF(x, 0) -> F(x,2) G;\nF(x, t) -> F(x, t-1);"

              Expect.equal (steps src) [ "F(1,0)"; "F(1,2)G"; "F(1,1)G"; "F(1,0)G" ] ""
          }

          test "negative literal pattern" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A(-1) A(1);\nA(-1) -> B;") "B A(1)" ""
          }

          test "guards: first true branch, then else" {
              let src = "settings { derivations = 1; }\naxiom: A(1) A(5) A(9);\nA(t) : when t < 3 -> L when t < 7 -> M else -> H;"
              Expect.equal (derived src) "L M H" ""
          }

          test "fall through to the next rule when no guard fires" {
              let src = "settings { derivations = 1; }\naxiom: A(1) A(9);\nA(t) : when t > 5 -> B;\nA(t) -> C;"
              Expect.equal (derived src) "C B" ""
          }

          test "defines are folded into rules" {
              Expect.equal (derived "let k = 2;\nsettings { derivations = 1; }\naxiom: A(3);\nA(x) -> A(x*k);") "A(6)" ""
          }

          test "built-in functions in degrees" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A;\nA -> B(sin(90), cos(180), atan2(1, 1), round(2.5), max(1, 2), round(-2.5));") "B(1,-1,45,3,2,-3)" ""
          }

          test "boolean operators" {
              let src = "settings { derivations = 1; }\naxiom: A(1, 0);\nA(x, y) -> B(x && y, x || y, !y, x == 1, x != 1);"
              Expect.equal (derived src) "B(0,1,1,1,0)" ""
          }

          test "&& short-circuits" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A(0);\nA(x) : when x != 0 && 1/x > 2 -> B else -> C;") "C" ""
          } ]

let context =
    testList
        "context-sensitive"
        [ let book = "settings { derivations = 1; }\naxiom: A B C [D E] [S G [H I [J K] L] M N O];\n"

          test "ABOP §1.8 example: B C < S > G [ H ] M" {
              Expect.equal (derived (book + "B C < S > G [ H ] M -> X;")) "A B C[D E][X G[H I[J K]L]M N O]" ""
          }

          test "left context skips sibling branches, not ancestors" {
              Expect.stringContains (derived (book + "A < S -> X;")) "[S G" "A is not the parent of S"
              Expect.stringContains (derived (book + "C < S -> X;")) "[X G" ""
          }

          test "right context skips unmentioned branches" {
              Expect.stringContains (derived (book + "S > G M -> X;")) "[X G" ""
              Expect.stringContains (derived (book + "S > G N -> X;")) "[S G" ""
          }

          test "right context fails at the end of a branch" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A[B]C;\nB > C -> X;") "A[B]C" ""
          }

          test "Fig 1.30a: acropetal signal" {
              let src =
                  "settings { derivations = 3; }\nignore: + -;\naxiom: Fb[+Fa]Fa[-Fa]Fa[+Fa]Fa;\nFb < Fa -> Fb;"

              Expect.equal
                  (steps src)
                  [ "Fb[+Fa]Fa[-Fa]Fa[+Fa]Fa"
                    "Fb[+Fb]Fb[-Fa]Fa[+Fa]Fa"
                    "Fb[+Fb]Fb[-Fb]Fb[+Fa]Fa"
                    "Fb[+Fb]Fb[-Fb]Fb[+Fb]Fb" ]
                  ""
          }

          test "Fig 1.30b: basipetal signal" {
              let src =
                  "settings { derivations = 1; }\nignore: + -;\naxiom: Fa[+Fa]Fa[-Fa]Fa[+Fa]Fb;\nFa > Fb -> Fb;"

              Expect.equal (derived src) "Fa[+Fa]Fa[-Fa]Fb[+Fa]Fb" ""
          }

          test "context parameters bind" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A(1) B(2) C(3);\nA(x) < B(y) > C(z) -> B(x+y+z);") "A(1)B(6)C(3)" ""
          }

          test "wildcard matches any module" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A + B;\n* < + > * -> -;") "A-B" ""
              Expect.equal (derived "settings { derivations = 1; }\naxiom: + B;\n* < + > * -> -;") "+B" "no left neighbor"
          }

          test "wildcard skips ignored modules" {
              Expect.equal (derived "settings { derivations = 1; }\nignore: F;\naxiom: A F + F B;\n* < + > * -> -;") "A F-F B" ""
              Expect.equal (derived "settings { derivations = 1; }\nignore: F;\naxiom: F + F;\n* < + > * -> -;") "F+F" "only ignored neighbors"
          }

          test "right context: branch order matters (no backtracking)" {
              let src = "settings { derivations = 1; }\naxiom: S [X] [G];\nS > [G] -> Y;"
              Expect.equal (derived src) "S[X][G]" "the formal [ matches the first branch only"
          }

          test "context rules are tried first" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: C A A;\nA -> B;\nC < A -> D;") "C D B" ""
          }

          test "Fig 1.31a derives" {
              let src = System.IO.File.ReadAllText(System.IO.Path.Combine(__SOURCE_DIRECTORY__, "../../examples/fig1-31a.rp"))
              let s = derived src
              Expect.isGreaterThan s.Length 1000 "a sizable plant"
          } ]

let stochastic =
    let plant seed =
        derivedWithSeed
            seed
            "settings { derivations = 5; }\naxiom: F;\nF : weight 1 -> F[+F]F[-F]F weight 1 -> F[+F]F weight 1 -> F[-F]F;"

    testList
        "stochastic"
        [ test "same seed, same result" { Expect.equal (plant 7L) (plant 7L) "" }
          test "different seeds differ" { Expect.notEqual (plant 1L) (plant 2L) "" }

          test "weights are proportional" {
              let src =
                  "settings { derivations = 14; }\naxiom: X(12);\nX(n) : when n > 0 -> X(n-1) X(n-1) else -> Y;\nY : weight 1 -> B weight 3 -> C;"

              let s = derived src
              let b, c = count "B" s, count "C" s
              Expect.equal (b + c) 4096 ""
              Expect.isTrue (abs (c - 3072) < 120) $"about 3/4 should be C, got %d{c}"
          }

          test "guarded weights: else when nothing is eligible" {
              let src = "settings { derivations = 1; }\naxiom: A(0) A(5);\nA(t) : when t > 3 weight 2 -> B when t > 3 weight 1 -> B else -> E;"
              Expect.equal (derived src) "E B" ""
          }

          test "zero weight never fires" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A A A A;\nA : weight 0 -> B weight 1 -> C;") "C C C C" ""
          }

          test "negative weight" {
              let d = runtimeError "settings { derivations = 1; }\naxiom: A;\nA : weight -1 -> B weight 1 -> C;"
              Expect.equal d.Code Codes.InvalidWeight ""
          }

          test "subnormal weights: a zero weight never fires" {
              for seed in 0L..20L do
                  Expect.equal (derivedWithSeed seed "settings { derivations = 1; }\naxiom: A;\nA : weight 5e-324 -> B weight 0 -> C;") "B" ""
          }

          test "huge weights don't overflow" {
              let s = derived "settings { derivations = 1; }\naxiom: A A A A A A A A;\nA : weight 1e308 -> B weight 1e308 -> C;"
              Expect.isTrue (s.Contains "B" && s.Contains "C") s
          }

          test "infinite weight" {
              let d = runtimeError "settings { derivations = 1; }\naxiom: A;\nA : weight exp(1000) -> B;"
              Expect.equal d.Code Codes.InvalidWeight ""
          }

          test "no positive weight" {
              let d = runtimeError "settings { derivations = 1; }\naxiom: A;\nA : weight 0 -> B;"
              Expect.equal d.Code Codes.NoPositiveWeight ""
          } ]

let runtime =
    testList
        "runtime errors"
        [ test "division by zero reports the rule and module" {
              let d = runtimeError "settings { derivations = 1; }\naxiom: A(0);\n\nA(x) -> B(1/x);"
              Expect.equal d.Code Codes.DivisionByZero ""
              Expect.equal (d.Pos |> Option.map _.Line) (Some 4) ""
              Expect.stringContains d.Message "`A(0)`" ""
          }

          test "NaN" {
              let d = runtimeError "settings { derivations = 1; }\naxiom: A(-1);\nA(x) -> B(sqrt(x));"
              Expect.equal d.Code Codes.NotANumber ""
          }

          test "modulo by zero" {
              let d = runtimeError "settings { derivations = 1; }\naxiom: A(3);\nA(x) -> B(x % 0);"
              Expect.equal d.Code Codes.DivisionByZero ""
          } ]

let interpretation =
    testList
        "interpretation (§4.6)"
        [ test "dragon curve (§4.6)" {
              let src = "settings { derivations = 2; }\naxiom: Fl;\nFl -> Fl + Fr +;\nFr -> - Fl - Fr;\nFl as F;\nFr as F;"
              Expect.equal (derived src) "Fl+Fr++-Fl-Fr+" "derived string"
              Expect.equal (drawing src) "F+F++-F-F+" "drawing string"
          }

          test "applied once, never iterated" {
              Expect.equal (drawing "axiom: A B;\nA as B;\nB as F;") "B F" ""
          }

          test "guards and contexts" {
              let src = "axiom: leaf(1) leaf(5) X Y;\nleaf(a) : when a < 3 as F(0.5) else as G;\nX < Y as Z;"
              Expect.equal (drawing src) "F(0.5)G X Z" ""
          }

          test "never feeds back into derivation" {
              let src = "settings { derivations = 2; }\naxiom: A;\nA -> A B;\nB as F;"
              Expect.equal (derived src) "A B B" ""
              Expect.equal (drawing src) "A F F" ""
          } ]

let format =
    testList
        "LString.format"
        [ test "spaces only between names" {
              Expect.equal (derived "axiom: F F + f [ - G(1, 2.5) ] H;") "F F+f[-G(1,2.5)]H" ""
          } ]

let cut =
    testList
        "cut % (v0.2)"
        [ test "the spec's example: one step drops the rest of the branch" {
              let src =
                  "settings { derivations = 1; }\naxiom: A [ B % C [ D ] E ] F;\nA -> a; B -> b; C -> c; D -> d; E -> e; F -> f;"

              Expect.equal (steps src) [ "A[B%C[D]E]F"; "a[b]f" ] ""
          }

          test "a produced % survives one step, then cuts" {
              let src = "settings { derivations = 3; }\naxiom: A;\nA -> B [ C % D ] E;\nC -> X;\nD -> Y;"
              Expect.equal (steps src) [ "A"; "B[C%D]E"; "B[X]E"; "B[X]E" ] ""
          }

          test "nested branches" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A [ B [ C % D ] E ] F;") "A[B[C]E]F" ""
          }

          test "complete branches inside the cut part go with it" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A [ B % C [ D % ] [ E ] G ] F;") "A[B]F" ""
          }

          test "at the top level, to the end of the string" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A % B [ C ] D;") "A" ""
          }

          test "the cut part isn't rewritten" {
              // B(1/0) would be a division by zero if it were rewritten.
              Expect.equal (derived "settings { derivations = 1; }\naxiom: % A(0);\nA(x) -> B(1/x);") "empty" ""
          }

          test "in the axiom: nothing is cut with derivations = 0" {
              Expect.equal (steps "axiom: A [ B % C ] D;") [ "A[B%C]D" ] ""
          }

          test "in the axiom: cut in the first step" {
              Expect.equal (steps "settings { derivations = 1; }\naxiom: A [ B % C ] D;") [ "A[B%C]D"; "A[B]D" ] ""
          }

          test "the cut part draws until the next step: interpretation doesn't cut" {
              let src = "axiom: A [ % B ] % C;\nB as F;\nC as F;"
              Expect.equal (drawing src) "A[%F]%F" ""
          }

          test "only * matches % in a context" {
              let star = "settings { derivations = 1; }\naxiom: A % B;\nA > * -> X;"
              Expect.equal (derived star) "X" "A's right neighbor is %"
              let named = "settings { derivations = 1; }\naxiom: A % B;\nA > B -> X;"
              Expect.equal (derived named) "A" "% hides B"
              let left = "axiom: A % B;\n* < B as X;"
              Expect.equal (drawing left) "A%X" "* to the left of B"
          }

          test "consider: skips %" {
              let src = "settings { derivations = 1; }\nconsider: B;\naxiom: A % B;\nA > B -> X;"
              Expect.equal (derived src) "X" ""
          }

          test "ignore: doesn't skip %" {
              // `*` must consume `%`; then `B` matches after the ignored `C`.
              let star = "settings { derivations = 1; }\nignore: C;\naxiom: A % C B;\nA > * B -> X;"
              Expect.equal (derived star) "X" "* matched %, then B"
              let named = "settings { derivations = 1; }\nignore: C;\naxiom: A % C B;\nA > B -> X;"
              Expect.equal (derived named) "A" "% hides B"
          } ]

let consider =
    testList
        "consider: (v0.2)"
        [ test "only listed modules exist during context matching" {
              let src = "settings { derivations = 1; }\nconsider: S;\naxiom: S A B A;\nS < A -> X;"
              Expect.equal (derived src) "S X B X" "A and B are skipped"
              let ignoreNothing = "settings { derivations = 1; }\naxiom: S A B A;\nS < A -> X;"
              Expect.equal (derived ignoreNothing) "S X B A" "without consider:"
          }

          test "right context" {
              let src = "settings { derivations = 1; }\nconsider: T;\naxiom: A F F [ G ] T;\nA > T -> X;"
              Expect.equal (derived src) "X F F[G]T" "skips modules and branches"
          }

          test "brackets always exist" {
              let src = "settings { derivations = 1; }\nconsider: S;\naxiom: A [ S ];\nA > S -> X;"
              Expect.equal (derived src) "A[S]" "S is in a branch, not on A's axis"
              let branch = "settings { derivations = 1; }\nconsider: S;\naxiom: A B [ C S ];\nA > [ S ] -> X;"
              Expect.equal (derived branch) "X B[C S]" ""
          }

          test "* matches only listed modules" {
              Expect.equal (derived "settings { derivations = 1; }\nconsider: S;\naxiom: B A;\n* < A -> X;") "B A" ""
              Expect.equal (derived "settings { derivations = 1; }\nconsider: S;\naxiom: S B A;\n* < A -> X;") "S B X" ""
          }

          test "the strict predecessor isn't affected" {
              Expect.equal (derived "settings { derivations = 1; }\nconsider: S;\naxiom: A;\nA -> X;") "X" ""
          }

          test "interpretation rules use it too" {
              Expect.equal (drawing "consider: S;\naxiom: S B A;\nS < A as F;") "S B F" ""
          } ]

let emptyString =
    testList
        "empty (v0.2)"
        [ test "erasing a module" {
              Expect.equal (derived "settings { derivations = 1; }\naxiom: A B [ A ];\nA -> empty;") "B[]" ""
          }

          test "an empty string formats as empty" {
              Expect.equal (steps "settings { derivations = 2; }\naxiom: A;\nA -> empty;") [ "A"; "empty"; "empty" ] ""
              Expect.equal (steps "axiom: empty;") [ "empty" ] ""
          }

          test "interpretation to empty" { Expect.equal (drawing "axiom: A B;\nA as empty;") "B" "" } ]

/// Developmental sequences that ABOP prints in full (backends.md §9).
let book =
    testList
        "book derivation sequences (v0.2)"
        [ test "signal model, ABOP §3.1.2 (d = 4, m = 2, u = 1)" {
              // The L-system of book p. 67, as printed (ε is written `empty`).
              //
              // Book erratum: strings 9 and 10 printed on p. 68 don't follow from these
              // productions. At step 9, p6 erases S(1) and p8 rewrites a(2) (left
              // context S(1)) into I[L]A, so the string gains a fourth internode. The
              // book prints `I[L]I[L]I[L]A` and `I[L]I[L]I[L]K`, which would need
              // p8: S(i) < a(j) -> A. We keep the book's productions: strings 1-8 are
              // the book's, strings 9-10 are what its productions derive.
              let src =
                  """
settings { derivations = 9; }
let d = 4;
let m = 2;
let u = 1;
axiom: D(1) a(1);
a(i) :
    when i < m  -> a(i+1)
    when i == m -> I[L]a(1);
D(i) :
    when i < d  -> D(i+1)
    when i == d -> S(1);
S(i) :
    when i < u  -> S(i+1)
    when i == u -> empty;
S(i) < I : when i == u -> I S(1);
S(i) < a(j) -> I[L]A;
A -> K;
"""

              Expect.equal
                  (steps src)
                  [ "D(1)a(1)"
                    "D(2)a(2)"
                    "D(3)I[L]a(1)"
                    "D(4)I[L]a(2)"
                    "S(1)I[L]I[L]a(1)"
                    "I S(1)[L]I[L]a(2)"
                    "I[L]I S(1)[L]I[L]a(1)"
                    "I[L]I[L]I S(1)[L]a(2)"
                    "I[L]I[L]I[L]I[L]A" // book: I[L]I[L]I[L]A (erratum)
                    "I[L]I[L]I[L]I[L]K" ] // book: I[L]I[L]I[L]K (erratum)
                  ""
          }

          test "lily-of-the-valley, ABOP §3.3.1 (K_i as K(i))" {
              let src = "settings { derivations = 4; }\naxiom: A;\nA -> I[I K(0)]A;\nK(i) -> K(i+1);"

              Expect.equal
                  (steps src)
                  [ "A"
                    "I[I K(0)]A"
                    "I[I K(1)]I[I K(0)]A"
                    "I[I K(2)]I[I K(1)]I[I K(0)]A"
                    "I[I K(3)]I[I K(2)]I[I K(1)]I[I K(0)]A" ]
                  ""
          } ]

let budgets =
    let deriveErr limits src =
        let m, _ = compileOk src

        match Derivation.deriveWith limits m with
        | Ok s -> failtestf "expected RP0206, got %s" (LString.format s)
        | Error [ d ] -> d
        | Error ds -> failtestf "expected one error, got:\n%s" (formatDiags ds)

    let stepsErr limits src =
        let m, _ = compileOk src

        match Derivation.deriveStepsWith limits m with
        | Ok ss -> failtestf "expected RP0206, got %d steps" ss.Length
        | Error [ d ] -> d
        | Error ds -> failtestf "expected one error, got:\n%s" (formatDiags ds)

    testList
        "budgets"
        [ test "axiom exceeding max-modules fails with RP0206 even at 0 derivations" {
              let limits = { Limits.defaults with MaxModules = Some 3 }
              let d1 = deriveErr limits "axiom: F F F F;"
              Expect.equal d1.Code Codes.ModuleLimitExceeded "deriveWith"
              Expect.stringContains d1.Message "axiom" "names stage"

              let d2 = stepsErr limits "axiom: F F F F;"
              Expect.equal d2.Code Codes.ModuleLimitExceeded "deriveStepsWith"

              let m, _ = compileOk "axiom: F F F;"
              Expect.isOk (Derivation.deriveWith limits m) "exact boundary succeeds"
              Expect.isOk (Derivation.deriveStepsWith limits m) "exact boundary succeeds (steps)"
          }

          test "derivation boundary: count == limit succeeds, limit + 1 fails" {
              let m, _ = compileOk "settings { derivations = 3; }\naxiom: F;\nF -> F F;"
              // 2^3 = 8 symbols
              Expect.isOk (Derivation.deriveWith { Limits.defaults with MaxModules = Some 8 } m) "exact limit"
              Expect.isOk (Derivation.deriveStepsWith { Limits.defaults with MaxModules = Some 8 } m) "exact limit (steps)"

              let d = deriveErr { Limits.defaults with MaxModules = Some 7 } "settings { derivations = 3; }\naxiom: F;\nF -> F F;"
              Expect.equal d.Code Codes.ModuleLimitExceeded "RP0206"
              Expect.stringContains d.Message "derivation step 3" "names failing step"
          }

          test "exponentially exploding grammar fails fast under default limits" {
              // 2^40 > 1e12 symbols: must abort mid-step, never OOM.
              let d = deriveErr Limits.defaults "settings { derivations = 40; }\naxiom: F;\nF -> F F;"
              Expect.equal d.Code Codes.ModuleLimitExceeded "RP0206"
              Expect.stringContains d.Message "derivation step 20" "aborts at step 20 (2^20 = 1,048,576 > 1,000,000)"
          }

          test "bracket-only growth counts against max-modules" {
              // Keeps Mod count = 1 while growing `[` and `]` linearly/exponentially.
              let src = "settings { derivations = 5; }\naxiom: A;\nA -> [][][][]A;"
              // After 5 steps: 5*8 + 1 = 41 symbols (1 Mod, 40 brackets).
              let d = deriveErr { Limits.defaults with MaxModules = Some 20 } src
              Expect.equal d.Code Codes.ModuleLimitExceeded "brackets are counted"
          }

          test "as interpretation enforces max-modules" {
              let m, _ = compileOk "axiom: A;\nA as F F F F;"
              let derived =
                  match Derivation.deriveWith Limits.defaults m with
                  | Ok s -> s
                  | Error ds -> failtestf "unexpected: %s" (formatDiags ds)

              Expect.isOk (Derivation.interpretWith { Limits.defaults with MaxModules = Some 4 } m derived) "exact limit"

              match Derivation.interpretWith { Limits.defaults with MaxModules = Some 3 } m derived with
              | Error [ d ] ->
                  Expect.equal d.Code Codes.ModuleLimitExceeded "RP0206"
                  Expect.stringContains d.Message "interpretation" "names stage"
              | r -> failtestf "expected RP0206, got %A" r
          }

          test "interpretWith enforces max-modules even without as rules" {
              let m, _ = compileOk "axiom: F F F F;"

              match Derivation.interpretWith { Limits.defaults with MaxModules = Some 3 } m m.Axiom with
              | Error [ d ] -> Expect.equal d.Code Codes.ModuleLimitExceeded "RP0206"
              | r -> failtestf "expected RP0206, got %A" r
          }

          test "cut (%) counts when emitted and dropped symbols do not count on next step" {
              // Step 1: A -> [% F F F] (6 symbols); step 2: % drops F F F leaving [] (2 symbols).
              let m, _ = compileOk "settings { derivations = 2; }\naxiom: A;\nA -> [% F F F];"
              Expect.isOk (Derivation.deriveWith { Limits.defaults with MaxModules = Some 6 } m) "6 symbols at step 1"
              let d = deriveErr { Limits.defaults with MaxModules = Some 5 } "settings { derivations = 2; }\naxiom: A;\nA -> [% F F F];"
              Expect.equal d.Code Codes.ModuleLimitExceeded "step 1 hits 6 symbols"
          }

          test "zero and negative limits in Core API behave consistently" {
              let emptyModel, _ = compileOk "axiom: empty;"
              let interpEmpty, _ = compileOk "axiom: A;\nA as empty;"
              let zeroLimit = { Limits.defaults with MaxModules = Some 0 }
              let negLimit = { Limits.defaults with MaxModules = Some -1 }

              Expect.isOk (Derivation.deriveWith zeroLimit emptyModel) "empty fits in 0"
              Expect.equal (deriveErr negLimit "axiom: empty;").Code Codes.ModuleLimitExceeded "negative fails on empty axiom"

              match Derivation.interpretWith negLimit interpEmpty [||] with
              | Error [ d ] -> Expect.equal d.Code Codes.ModuleLimitExceeded "negative fails in interpretWith with as rules"
              | r -> failtestf "expected RP0206, got %A" r

              match Derivation.interpretWith negLimit interpEmpty interpEmpty.Axiom with
              | Error [ d ] -> Expect.equal d.Code Codes.ModuleLimitExceeded "negative fails when as rewrites to empty"
              | r -> failtestf "expected RP0206, got %A" r
          }

          test "Limits.unlimited disables module budget" {
              let m, _ = compileOk "settings { derivations = 4; }\naxiom: F;\nF -> F F;"
              Expect.isOk (Derivation.deriveWith Limits.unlimited m) "unlimited"
          } ]

let bp35 =
    testList
        "BP.3.5 fn evaluation, call-by-value, attribution, and limits"
        [ test "fn works in guards, weights, production successors, and as interpretation rules" {
              let src =
                  """
settings { derivations = 3; }
fn ramp(t) = lerp(1, 5, smoothstep(0, 2, clamp(t, 0, 2)));
fn step_ok(t) = t < 2;
axiom: A(0);
A(t) :
  when step_ok(t) weight ramp(t) -> B(ramp(t)) A(t + 1)
  else                           -> C(ramp(t));
B(x) as F(x * 2);
C(x) as F(x + 10);
"""

              Expect.equal (derived src) "B(1)B(3)C(5)" "derived with fn in guard/weight/succ"
              Expect.equal (drawing src) "F(2)F(6)F(15)" "as rules evaluate fn"
          }

          test "call-by-value: k(1/0) reports RP0201 without blaming fn k" {
              let src =
                  """
settings { derivations = 1; }
fn k(x) = 42;
axiom: A(0);
A(x) -> F(k(1 / x));
"""

              let d = runtimeError src
              Expect.equal d.Code Codes.DivisionByZero "RP0201"
              Expect.equal (d.Pos |> Option.map _.Line) (Some 5) "rule line"
              Expect.isFalse (d.Message.Contains "fn k") $"must not blame k: %s{d.Message}"
          }

          test "innermost-only fn error tagging across RP0201, RP0202, and RP0209" {
              let nestedDiv =
                  """
settings { derivations = 1; }
fn bad(x) = 1 / x;
fn mid(x) = bad(x);
fn top(x) = mid(x);
axiom: A(0);
A(x) -> F(top(x));
"""

              let d1 = runtimeError nestedDiv
              Expect.equal d1.Code Codes.DivisionByZero "RP0201"
              Expect.stringContains d1.Message "fn bad" "tags innermost fn bad"
              Expect.isFalse (d1.Message.Contains "fn mid") $"no outer mid tag: %s{d1.Message}"
              Expect.isFalse (d1.Message.Contains "fn top") $"no outer top tag: %s{d1.Message}"

              let nestedDomain =
                  """
settings { derivations = 1; }
fn bad(x) = clamp(x, 2, 1);
fn outer(x) = bad(x);
axiom: A(0.5);
A(x) -> F(outer(x));
"""

              let d2 = runtimeError nestedDomain
              Expect.equal d2.Code Codes.DomainError "RP0209"
              Expect.stringContains d2.Message "fn bad" "tags innermost fn bad"
              Expect.isFalse (d2.Message.Contains "fn outer") $"no outer tag: %s{d2.Message}"

              let nestedNan =
                  """
settings { derivations = 1; }
fn bad(x) = sqrt(x);
fn outer(x) = bad(x);
axiom: A(-1);
A(x) -> F(outer(x));
"""

              let d3 = runtimeError nestedNan
              Expect.equal d3.Code Codes.NotANumber "RP0202"
              Expect.stringContains d3.Message "fn bad" "tags innermost fn bad"
              Expect.isFalse (d3.Message.Contains "fn outer") $"no outer tag: %s{d3.Message}"

              // Error in argument to inner g inside h blames h, not g
              let argInCaller =
                  """
settings { derivations = 1; }
fn g(x) = x;
fn h(x) = g(1 / x);
axiom: A(0);
A(x) -> F(h(x));
"""

              let d4 = runtimeError argInCaller
              Expect.equal d4.Code Codes.DivisionByZero "RP0201"
              Expect.stringContains d4.Message "fn h" "tags caller h"
              Expect.isFalse (d4.Message.Contains "fn g") $"must not blame g: %s{d4.Message}"
          }

          test "runtime RP0209 domain errors in rules report rule line" {
              let d1 = runtimeError "settings { derivations = 1; }\naxiom: A(2, 1);\nA(lo, hi) -> F(clamp(0.5, lo, hi));"
              Expect.equal d1.Code Codes.DomainError "clamp RP0209"
              Expect.equal (d1.Pos |> Option.map _.Line) (Some 3) "rule line"

              let d2 =
                  runtimeError "settings { derivations = 1; }\naxiom: A(1, 0);\nA(e0, e1) -> F(smoothstep(e0, e1, 0.5));"

              Expect.equal d2.Code Codes.DomainError "smoothstep RP0209"
              Expect.equal (d2.Pos |> Option.map _.Line) (Some 3) "rule line"
          }

          test "exponential DAG DoS fails fast with RP0210 during derivation" {
              let sb = System.Text.StringBuilder()
              sb.AppendLine("settings { derivations = 1; }") |> ignore
              sb.AppendLine("fn f0(x) = x + 1;") |> ignore

              for i in 1..30 do
                  sb.AppendLine($"fn f%d{i}(x) = f%d{i - 1}(x) + f%d{i - 1}(x);") |> ignore

              sb.AppendLine("axiom: A(1);") |> ignore
              sb.AppendLine("A(x) -> F(f30(x));") |> ignore

              let m, _ = compileOk (sb.ToString())
              let sw = System.Diagnostics.Stopwatch.StartNew()

              match Derivation.derive m with
              | Error [ d ] ->
                  sw.Stop()
                  Expect.equal d.Code Codes.EvalLimitExceeded "RP0210"
                  Expect.isLessThan sw.Elapsed.TotalMilliseconds 500.0 "aborts in milliseconds"
              | r -> failtestf "expected RP0210, got %A" r
          }

          test "call depth guard: depth 64 succeeds, depth 65 raises RP0210 without stack overflow" {
              let buildChain (n: int) (inPrelude: bool) =
                  let sb = System.Text.StringBuilder()
                  sb.AppendLine("settings { derivations = 1; }") |> ignore
                  sb.AppendLine("fn f1(x) = x + 1;") |> ignore

                  for i in 2..n do
                      sb.AppendLine($"fn f%d{i}(x) = f%d{i - 1}(x) + 1;") |> ignore

                  if inPrelude then
                      sb.AppendLine($"let res = f%d{n}(0);") |> ignore
                      sb.AppendLine("axiom: F(res);") |> ignore
                  else
                      sb.AppendLine("axiom: A(0);") |> ignore
                      sb.AppendLine($"A(x) -> F(f%d{n}(x));") |> ignore

                  sb.ToString()

              // depth = 64 succeeds in both prelude and derivation
              let m64p, _ = compileOk (buildChain 64 true)
              Expect.equal (LString.format m64p.Axiom) "F(64)" "depth 64 prelude"
              Expect.equal (derived (buildChain 64 false)) "F(64)" "depth 64 derivation"

              // depth = 65 fails with RP0210 in both prelude and derivation (innermost-only tag)
              expectCodes [ Codes.EvalLimitExceeded ] (buildChain 65 true)
              let d65 = runtimeError (buildChain 65 false)
              Expect.equal d65.Code Codes.EvalLimitExceeded "depth 65 derivation -> RP0210"
              let tagCount = (d65.Message.Split([| "in `fn" |], System.StringSplitOptions.None).Length) - 1
              Expect.isLessThanOrEqual tagCount 1 $"innermost-only tag on RP0210: %s{d65.Message}"
          }

          test "call count boundary: 10000 calls per expression succeeds, 10001 fails with RP0210" {
              let header =
                  """
settings { derivations = 1; }
fn c1(x) = x;
fn c10(x) = c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x);
fn c100(x) = c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x);
fn c1000(x) = c100(x)+c100(x)+c100(x)+c100(x)+c100(x)+c100(x)+c100(x)+c100(x)+c100(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c10(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x)+c1(x);
axiom: A(1);
"""

              let expr10k = "c1000(x)+c1000(x)+c1000(x)+c1000(x)+c1000(x)+c1000(x)+c1000(x)+c1000(x)+c1000(x)+c1000(x)"
              // Two separate top-level expressions of 10,000 calls each both succeed
              let okSrc = header + $"A(x) -> F(%s{expr10k}) F(%s{expr10k});"
              let okRes = derived okSrc
              Expect.equal okRes "F(9000)F(9000)" "10000 calls succeeds with exact value"

              let failSrc = header + $"A(x) -> F(%s{expr10k} + c1(x));"
              let d = runtimeError failSrc
              Expect.equal d.Code Codes.EvalLimitExceeded "10001 calls -> RP0210"
          } ]

let bp35Queries =
    let deriveWithTraceOk (src: string) =
        let m, _ = compileOk src

        match Derivation.deriveWithTrace Limits.defaults m with
        | Ok r -> r
        | Error ds -> failtestf "derivation failed:\n%s" (formatDiags ds)

    let deriveErr (limits: Limits) (src: string) =
        let m, _ = compileOk src

        match Derivation.deriveWith limits m with
        | Ok s -> failtestf "expected error, got: %s" (LString.format s)
        | Error [ d ] -> d
        | Error ds -> failtestf "expected single error, got:\n%s" (formatDiags ds)

    let deriveStepsOk (src: string) =
        let m, _ = compileOk src

        match Derivation.deriveSteps m with
        | Ok ss -> ss
        | Error ds -> failtestf "deriveSteps failed:\n%s" (formatDiags ds)

    let extractQueryArgs (name: string) (s: LString.LString) =
        s
        |> Array.choose (function
            | LString.Mod(n, args) when n = name -> Some args
            | _ -> None)

    testList
        "BP.3.5 queries (?P / ?H)"
        [ test "stage 0 axiom population: derivations = 0, deriveStepsWith index 0, and query-free axiom skip" {
              // derivations = 0 populates ?P and ?H in both derive and deriveStepsWith[0]
              let src0 = "settings { derivations = 0; }\naxiom: F(2) +(90) F(3) ?P(0, 0, 0) ?H(0, 0, 0);"
              Expect.equal (derived src0) "F(2)+(90)F(3)?P(-3,2,0)?H(-1,0,0)" "derive at n=0"
              let steps = deriveStepsOk src0
              Expect.equal steps.Length 1 "one step"
              Expect.equal (LString.format steps[0]) "F(2)+(90)F(3)?P(-3,2,0)?H(-1,0,0)" "deriveStepsWith index 0 populated"

              // Query-free axiom skip: HasQueries = true from production, but axiom has no ?P/?H
              // so Stage 0 is skipped and `A as F(1/0)` does NOT run at n = 0.
              let skipSrc =
                  """
settings { derivations = 0; }
axiom: A;
A -> ?P(0, 0, 0);
A as F(1 / 0);
"""

              let mSkip, _ = compileOk skipSrc
              Expect.isTrue mSkip.HasQueries "HasQueries = true from production"
              Expect.equal (derived skipSrc) "A" "stage 0 skipped for query-free axiom"
              Expect.equal (deriveStepsOk skipSrc |> List.map LString.format) [ "A" ] "deriveStepsWith skips stage 0"
          }

          test "all 12 kinematic commands, brackets, tropism, and non-kinematic no-ops match Turtle.interpret bit-for-bit" {
              let src =
                  """
settings {
  derivations = 0;
  angle = 35;
  step = 1.25;
  tropism = (0.3, -1.0, 0.2);
  elasticity = 0.22;
}
axiom:
  !(5) '(2) ContourSides(8) ContourCircle StartGC
  F +(20) f(0.8) -(15) G(1.5)
  [ &(40) /(55) F(1.1) $ ?P(0, 0, 0) ?H(0, 0, 0) F(0.9) ^ \(30) | ?P(0, 0, 0) ?H(0, 0, 0) ]
  { . f(0.5) +(45) f(0.5) }
  ScaleContour(1.2, 0.7) ContourCup(0.4) ~ % UserMod(99)
  F(1.3) &(25) /(137.5) $ F(0.7)
  EndGC
  ?P(0, 0, 0) ?H(0, 0, 0);
"""

              let m, ws = compileOk src
              Expect.isEmpty ws "no compile warnings"
              let derivedStr = Derivation.derive m |> Expect.wantOk <| "derive"
              let ps = extractQueryArgs "?P" derivedStr
              let hs = extractQueryArgs "?H" derivedStr
              Expect.equal ps.Length 3 "3 ?P queries"
              Expect.equal hs.Length 3 "3 ?H queries"

              // Run an equivalent string through Turtle.interpretWithTrace, inserting a 1-unit
              // probe segment `[ F(1) ]` at each query point (before tropism bends that probe's H,
              // the segment start is exact P and `(p1 - p0)` is exact H!).
              let probeSrc =
                  """
settings {
  derivations = 0;
  angle = 35;
  step = 1.25;
  tropism = (0.3, -1.0, 0.2);
  elasticity = 0.22;
}
axiom:
  F +(20) f(0.8) -(15) G(1.5)
  [ &(40) /(55) F(1.1) $ [ F(1) ] F(0.9) ^ \(30) | [ F(1) ] ]
  { . f(0.5) +(45) f(0.5) }
  F(1.3) &(25) /(137.5) $ F(0.7)
  [ F(1) ];
"""

              let pm, _ = compileOk probeSrc
              let pout = Pipeline.run pm |> Expect.wantOk <| "probe run"

              let segs =
                  pout.Geometry
                  |> List.choose (function
                      | Geometry.Segment(a, b, _, _) -> Some(a, b)
                      | _ -> None)

              // Segments: F(0), G(1), F1.1(2), probe0(3), F0.9(4), probe1(5), F1.3(6), F0.7(7), probe2(8)
              let probes = [ segs[3]; segs[5]; segs[8] ]

              for idx, (p0, p1) in List.indexed probes do
                  let h = p1 - p0
                  let qp = ps[idx]
                  let qh = hs[idx]
                  Expect.equal qp[0] (Turtle.normalizeZero p0.X) $"P[%d{idx}].X bit-identical"
                  Expect.equal qp[1] (Turtle.normalizeZero p0.Y) $"P[%d{idx}].Y bit-identical"
                  Expect.equal qp[2] (Turtle.normalizeZero p0.Z) $"P[%d{idx}].Z bit-identical"
                  Expect.floatClose Accuracy.veryHigh qh[0] h.X $"H[%d{idx}].X matches"
                  Expect.floatClose Accuracy.veryHigh qh[1] h.Y $"H[%d{idx}].Y matches"
                  Expect.floatClose Accuracy.veryHigh qh[2] h.Z $"H[%d{idx}].Z matches"

              // Full Pipeline.run silently ignores ?P/?H with zero warnings on clean query model.
              let cleanOut =
                  Pipeline.run (compileOk "axiom: F(1) ?P(0, 0, 0) ?H(0, 0, 0) F(1);" |> fst)
                  |> Expect.wantOk
                  <| "clean run"

              Expect.isEmpty cleanOut.Warnings "no warnings from ?P/?H in Turtle.interpret"
              Expect.equal cleanOut.Geometry.Length 2 "only the 2 F segments emitted"
          }

          test "step-composition invariant D(D(w, k), m) = D(w, k + m) and query-pass idempotence" {
              let makeSrc (n: int) (axiomStr: string) =
                  $"""
settings {{ derivations = %d{n}; tropism = (0, -1, 0); elasticity = 0.18; }}
axiom: %s{axiomStr};
?P(_, y, _) ?H(_, hy, _) < A(l) :
  when y < 2.5 && hy > 0 -> Stem(l) [ &(35) ?P(0, 0, 0) ?H(0, 0, 0) A(l * 0.85) ] /(137.5) ?P(0, 0, 0) ?H(0, 0, 0) A(l * 0.9)
  else                   -> End;
?P(_, _, _) -> empty;
?H(_, _, _) -> empty;
?P(_, y, _) < Stem(l) as F(l * (1 + 0.05 * y));
Stem(l) as F(l);
"""

              let initial = "Stem(1) ?P(0, 0, 0) ?H(0, 0, 0) A(0.8)"
              let d5 = derived (makeSrc 5 initial)
              let d2 = derived (makeSrc 2 initial)
              let d2Then3 = derived (makeSrc 3 d2)
              Expect.equal d2Then3 d5 "D(D(w, 2), 3) = D(w, 5) bit-identical"

              // Idempotence: running 0 steps on already-populated D(w, 2) leaves it bit-identical
              let d2Again = derived (makeSrc 0 d2)
              Expect.equal d2Again d2 "populateQueries(populateQueries(s)) = populateQueries(s)"

              // deriveStepsWith[k] matches deriveWith at step k
              let allSteps = deriveStepsOk (makeSrc 5 initial) |> List.map LString.format
              Expect.equal allSteps.Length 6 "steps 0..5"
              Expect.equal allSteps[2] d2 "step 2 matches"
              Expect.equal allSteps[5] d5 "step 5 matches"
          }

          test "FixedPointReached is evaluated after populateQueries" {
              // 1. Rewritten query landing at identical position reaches fixed point
              let srcSame =
                  """
settings { derivations = 2; }
axiom: F(1) ?P(0, 0, 0);
?P(x, y, z) -> ?P(0, 0, 0);
"""

              let s1, tr1 = deriveWithTraceOk srcSame
              Expect.equal (LString.format s1) "F(1)?P(0,1,0)" "populated"
              Expect.isTrue tr1.FixedPointReached "fixed point reached after populateQueries"

              // 2. Unchanged pass (not anyChanged) reaches fixed point
              let srcNoChange =
                  """
settings { derivations = 2; }
axiom: F(1) ?P(0, 0, 0);
A -> B;
"""

              let s2, tr2 = deriveWithTraceOk srcNoChange
              Expect.equal (LString.format s2) "F(1)?P(0,1,0)" "unchanged"
              Expect.isTrue tr2.FixedPointReached "not anyChanged -> fixed point"

              // 3. Moving position prevents fixed point even when ?P stays untouched
              let srcMoving =
                  """
settings { derivations = 2; }
axiom: F(1) ?P(0, 0, 0);
F(l) -> F(l + 1);
"""

              let s3, tr3 = deriveWithTraceOk srcMoving
              Expect.equal (LString.format s3) "F(3)?P(0,3,0)" "moved to y=3"
              Expect.isFalse tr3.FixedPointReached "moving position -> not fixed point"
          }

          test "ignore: and consider: interact cleanly with ?P and ?H" {
              // ignore: + - allows ?P < A to see across turns
              let ignTurn =
                  """
settings { derivations = 1; }
ignore: + -;
axiom: F(2) ?P(0, 0, 0) +(45) A;
?P(_, y, _) < A -> B(y);
?P(_, _, _) -> empty;
"""

              Expect.equal (derived ignTurn) "F(2)+(45)B(2)" "ignore + skips turn before A"

              // ignore: ?P hides ?P from other context rules
              let ignQuery =
                  """
settings { derivations = 1; }
ignore: ?P;
axiom: F(1) X(7) ?P(0, 0, 0) A;
X(v) < A -> B(v);
"""

              Expect.equal (derived ignQuery) "F(1)X(7)?P(0,1,0)B(7)" "ignore ?P lets X see A"

              // consider: ?P A sees only ?P and A
              let consQuery =
                  """
settings { derivations = 1; }
consider: ?P A;
axiom: F(3) ?P(0, 0, 0) G(1) +(30) A;
?P(_, y, _) < A -> B(y);
?P(_, _, _) -> empty;
"""

              Expect.equal (derived consQuery) "F(3)G(1)+(30)B(3)" "consider ?P A skips G and +"
          }

          test "cut (%) triggered by ?P/?H and % ignored by query turtle until next step" {
              // ?P triggers % on step 1; % drops trailing branch content on step 2
              let srcCut =
                  """
settings { derivations = 2; }
axiom: F(2) [ ?P(0, 0, 0) A B ] F(1);
?P(_, y, _) : when y >= 2 -> %;
"""

              let steps = deriveStepsOk srcCut |> List.map LString.format
              Expect.equal steps[0] "F(2)[?P(0,2,0)A B]F(1)" "stage 0"
              Expect.equal steps[1] "F(2)[%A B]F(1)" "step 1 emits %"
              Expect.equal steps[2] "F(2)[]F(1)" "step 2 cuts A B"

              // % in axiom is ignored by query turtle at stage 0 (matching Turtle.fs), then cuts at step 1
              let srcExistingCut =
                  """
settings { derivations = 1; }
axiom: F(1) [ % F(4) ?P(0, 0, 0) ] F(1);
"""

              let steps2 = deriveStepsOk srcExistingCut |> List.map LString.format
              Expect.equal steps2[0] "F(1)[%F(4)?P(0,5,0)]F(1)" "stage 0 query turtle ignores %"
              Expect.equal steps2[1] "F(1)[]F(1)" "step 1 executes %"
          }

          test "on-the-fly as interpretation in populateQueries: left-context visibility, EvalError, and exact MaxModules parity" {
              // 1. Populated ?P is immediately visible to subsequent `as` left contexts without mutating derived string
              let srcAs =
                  """
settings { derivations = 1; }
axiom: F(2) ?P(0, 0, 0) Step ?P(0, 0, 0) Done;
?P(_, y, _) < Done -> Mark(y);
?P(_, y, _) < Step as F(y);
"""

              let dStr = derived srcAs
              Expect.equal dStr "F(2)?P(0,2,0)Step?P(0,4,0)Mark(4)" "second ?P sees y=4 from on-the-fly as, Step unmutated"
              Expect.equal (drawing srcAs) "F(2)?P(0,2,0)F(2)?P(0,4,0)Mark(4)" "final drawing expands Step"

              // 2. EvalError inside `as` guard and inside `as` successor args attributes to Some rule.Pos
              let asGuardErr =
                  """
settings { derivations = 0; }
axiom: A(0) ?P(0, 0, 0);
A(x) : when 1 / x > 0 as F(1);
"""

              let dg = deriveErr Limits.defaults asGuardErr
              Expect.equal dg.Code Codes.DivisionByZero "as guard RP0201"
              Expect.equal (dg.Pos |> Option.map _.Line) (Some 4) "points at as rule line"

              let asSuccErr =
                  """
settings { derivations = 0; }
axiom: A(0) ?P(0, 0, 0);
A(x) as NonKinematic(1 / x);
"""

              let ds = deriveErr Limits.defaults asSuccErr
              Expect.equal ds.Code Codes.DivisionByZero "as successor non-kinematic arg RP0201"
              Expect.equal (ds.Pos |> Option.map _.Line) (Some 4) "points at as rule line"

              // 3. Exact virtual-length MaxModules parity with Derivation.interpretWith
              // `A` expands to 4 symbols (`F F F F`), `?P` counts as 1 -> virtual length = 5
              let budgetSrc =
                  """
settings { derivations = 0; }
axiom: A ?P(0, 0, 0);
A as F F F F;
"""

              let mBudget, _ = compileOk budgetSrc
              Expect.isOk (Derivation.deriveWith { Limits.defaults with MaxModules = Some 5 } mBudget) "exact virtual length 5 succeeds"
              Expect.isOk (Derivation.interpretWith { Limits.defaults with MaxModules = Some 5 } mBudget mBudget.Axiom) "interpretWith agrees at 5"

              let dLim = deriveErr { Limits.defaults with MaxModules = Some 4 } budgetSrc
              Expect.equal dLim.Code Codes.ModuleLimitExceeded "virtual length 5 fails at limit 4"
              Expect.stringContains dLim.Message "query pass (the axiom)" "names query pass stage"

              match Derivation.interpretWith { Limits.defaults with MaxModules = Some 4 } mBudget mBudget.Axiom with
              | Error [ d ] -> Expect.equal d.Code Codes.ModuleLimitExceeded "interpretWith agrees at 4"
              | r -> failtestf "expected RP0206, got %A" r

              // `A as empty;` counts 0 toward virtual length
              let emptyAsSrc =
                  """
settings { derivations = 0; }
axiom: A ?P(0, 0, 0);
A as empty;
"""

              let mEmptyAs, _ = compileOk emptyAsSrc
              // Axiom has 2 symbols (fits in limit 2); virtual length is 0 + 1 = 1
              Expect.isOk (Derivation.deriveWith { Limits.defaults with MaxModules = Some 2 } mEmptyAs) "as empty counts 0"

              // Limit check happens before evaluating overflowing symbol's args (matching interpretWith)
              let orderSrc1 =
                  """
settings { derivations = 0; }
axiom: A ?P(0, 0, 0);
A as F(1) F(1) F(1 / 0);
"""

              let orderSrc2 =
                  """
settings { derivations = 0; }
axiom: A ?P(0, 0, 0);
A as F(1 / 0) F(1) F(1);
"""

              Expect.equal (deriveErr { Limits.defaults with MaxModules = Some 2 } orderSrc1).Code Codes.ModuleLimitExceeded "overflowing symbol triggers RP0206 before eval"
              Expect.equal (deriveErr { Limits.defaults with MaxModules = Some 2 } orderSrc2).Code Codes.DivisionByZero "in-budget symbol triggers RP0201"
          }

          test "-0.0 normalization in ?P and ?H coordinates" {
              // +(90) +(90) produces H.X = 0 * (-1) = -0.0 in raw arithmetic; must normalize to +0.0
              let src = "settings { derivations = 0; }\naxiom: +(90) +(90) F(0) ?P(0, 0, 0) ?H(0, 0, 0);"
              let m, _ = compileOk src
              let s = Derivation.derive m |> Expect.wantOk <| "derive"
              let formatted = LString.format s
              Expect.isFalse (formatted.Contains "-0") $"must not contain -0: %s{formatted}"
              Expect.equal formatted "+(90)+(90)F(0)?P(0,0,0)?H(0,-1,0)" "clean +0.0 formatting"

              for q in [ "?P"; "?H" ] do
                  for args in extractQueryArgs q s do
                      for v in args do
                          if v = 0.0 then
                              Expect.equal (System.BitConverter.DoubleToInt64Bits v) 0L $"%s{q} zero must be +0.0"
          }

          test "RP0205 non-finite move/turn/overflow/settings in query pass and dummy arg eval in productions" {
              // Position overflow
              Expect.equal (deriveErr Limits.defaults "axiom: F(1e308) F(1e308) ?P(0, 0, 0);").Code Codes.InvalidGeometry "position overflow"
              // Non-finite move & turn args
              Expect.equal (deriveErr Limits.defaults "axiom: F(exp(1000)) ?P(0, 0, 0);").Code Codes.InvalidGeometry "non-finite F"
              Expect.equal (deriveErr Limits.defaults "axiom: +(log(0)) ?P(0, 0, 0);").Code Codes.InvalidGeometry "non-finite +"
              // Non-finite default step / angle consumed
              Expect.equal (deriveErr Limits.defaults "settings { step = exp(1000); }\naxiom: F ?P(0, 0, 0);").Code Codes.InvalidGeometry "non-finite step"
              Expect.equal (deriveErr Limits.defaults "settings { angle = exp(1000); }\naxiom: + ?P(0, 0, 0);").Code Codes.InvalidGeometry "non-finite angle"
              // Non-finite inside on-the-fly `as`
              Expect.equal (deriveErr Limits.defaults "axiom: A ?P(0, 0, 0);\nA as F(exp(1000));").Code Codes.InvalidGeometry "non-finite in as"

              // Invalid tropism / elasticity overridden directly on Model.Settings
              let mBase, _ = compileOk "axiom: F(1) ?P(0, 0, 0);"

              match Derivation.derive { mBase with Settings = { mBase.Settings with Tropism = Geometry.Vec3.zero } } with
              | Error [ d ] -> Expect.equal d.Code Codes.InvalidGeometry "zero tropism -> RP0205"
              | r -> failtestf "expected RP0205, got %A" r

              match Derivation.derive { mBase with Settings = { mBase.Settings with Elasticity = infinity } } with
              | Error [ d ] -> Expect.equal d.Code Codes.InvalidGeometry "infinite elasticity -> RP0205"
              | r -> failtestf "expected RP0205, got %A" r

              // Dummy arguments in production successor are still evaluated
              let dDummy = runtimeError "settings { derivations = 1; }\naxiom: A(0);\nA(x) -> ?P(1 / x, 0, 0);"
              Expect.equal dDummy.Code Codes.DivisionByZero "production dummy arg evaluated"
              Expect.equal (dDummy.Pos |> Option.map _.Line) (Some 3) "points at production line"
          }

          test "zero-overhead fast path when HasQueries = false skips kinematics entirely" {
              let m, _ = compileOk "settings { derivations = 2; }\naxiom: F A;\nA -> F A;\nA as F(1 / 0);"
              Expect.isFalse m.HasQueries "HasQueries = false"

              // Even with invalid Tropism on Settings and failing `as` rule, Derivation.derive
              // takes the fast path without touching kinematics or `as`.
              let badTropism = { m with Settings = { m.Settings with Tropism = Geometry.Vec3.zero } }
              let s = Derivation.derive badTropism |> Expect.wantOk <| "fast path ignores kinematics"
              Expect.equal (LString.format s) "F F F A" "derived cleanly on fast path"
          }

          test "settings overrides (angle, step, tropism, elasticity) flow into query pass" {
              let src = "settings { derivations = 1; angle = 90; step = 1; }\naxiom: + F ?P(0, 0, 0) A;\n?P(x, y, _) < A -> M(x, y);"
              let m, _ = compileOk src
              let defStr = Derivation.derive m |> Expect.wantOk <| "default"
              Expect.equal (LString.format defStr) "+F?P(-1,0,0)M(-1,0)" "default settings"

              let overridden =
                  { m with
                      Settings =
                          { m.Settings with
                              Angle = 0.0
                              Step = 3.0
                              Tropism = Geometry.Vec3.create 1.0 0.0 0.0
                              Elasticity = 0.5 } }

              let ovStr = Derivation.derive overridden |> Expect.wantOk <| "overridden"
              // First move is along H=(0,1,0) by 3.0 -> P=(0,3,0) (tropism bends AFTER move)
              Expect.equal (LString.format ovStr) "+F?P(0,3,0)M(0,3)" "overridden angle & step"

              // Second move reflects bent heading from overridden tropism & elasticity
              let src2 = "settings { derivations = 0; }\naxiom: F(1) F(1) ?P(0, 0, 0);"
              let m2, _ = compileOk src2
              let m2Ov = { m2 with Settings = { m2.Settings with Tropism = Geometry.Vec3.create 1.0 0.0 0.0; Elasticity = 0.5 } }
              let s2 = Derivation.derive m2Ov |> Expect.wantOk <| "tropism override"
              let p = (extractQueryArgs "?P" s2)[0]
              // After first F(1): P=(0,1,0), bent toward +X by sin=0.5, cos=sqrt(3)/2 -> second F(1) lands at (0.5, 1 + sqrt(3)/2, 0)
              Expect.floatClose Accuracy.veryHigh p[0] 0.5 "bent X"
              Expect.floatClose Accuracy.veryHigh p[1] (1.0 + sqrt 0.75) "bent Y"
          }

          test "on-the-fly as edge cases: kinematic overrides, guard fall-through, 1-pass non-iteration, right-context, and immutability" {
              // 1. Overriding & suppressing kinematic F inside on-the-fly `as`
              let ovF = "settings { derivations = 0; }\naxiom: F(2) ?P(0, 0, 0);\nF(l) as F(l * 3);"
              Expect.equal (derived ovF) "F(2)?P(0,6,0)" "F(l) as F(l*3) overrides kinematics"

              let supF = "settings { derivations = 0; }\naxiom: F(2) ?P(0, 0, 0);\nF(l) as empty;"
              Expect.equal (derived supF) "F(2)?P(0,0,0)" "F(l) as empty suppresses kinematics"

              // 2. Guard fall-through across two `as` rules and 1-pass non-iteration (`A as B; B as F(5);`)
              let fallThrough =
                  """
settings { derivations = 0; }
axiom: A(0) ?P(0, 0, 0) C ?P(0, 0, 0);
A(x) : when x > 0 as F(10);
A(x) as F(3);
C as D;
D as F(5);
"""

              Expect.equal (derived fallThrough) "A(0)?P(0,3,0)C?P(0,3,0)" "guard falls through to rule 2; C as D does not iterate to F(5)"

              // 3. `as` right-context matching (`*` and non-query module across ignored `?P`)
              let rightCtx =
                  """
settings { derivations = 0; }
ignore: ?P;
axiom: A ?P(0, 0, 0) B ?P(0, 0, 0);
A > B as F(5);
B > * as F(2);
"""

              Expect.equal (derived rightCtx) "A?P(0,5,0)B?P(0,5,0)" "A > B matches across ignored ?P; B > * fails at end"

              let rightStar =
                  """
settings { derivations = 0; }
axiom: A ?P(0, 0, 0);
A > * as F(4);
"""

              Expect.equal (derived rightStar) "A?P(0,4,0)" "A > * matches ?P as wildcard"

              // 4. Model.Axiom stays unmutated across repeated Derivation.derive calls
              let mImm, _ = compileOk "settings { derivations = 0; }\naxiom: F(3) ?P(0, 0, 0);"
              Expect.equal (LString.format mImm.Axiom) "F(3)?P(0,0,0)" "axiom starts at 0,0,0"
              let r1 = Derivation.derive mImm |> Expect.wantOk <| "run 1"
              let r2 = Derivation.derive mImm |> Expect.wantOk <| "run 2"
              Expect.equal (LString.format r1) "F(3)?P(0,3,0)" "run 1 populated"
              Expect.equal (LString.format r2) "F(3)?P(0,3,0)" "run 2 identical"
              Expect.equal (LString.format mImm.Axiom) "F(3)?P(0,0,0)" "Model.Axiom unmutated"

              // 5. Mid-derivation `hasQueryOut = false` transition skips query pass on later steps
              let pruneSrc =
                  """
settings { derivations = 2; }
axiom: ?P(0, 0, 0) A;
?P(_, _, _) -> empty;
A -> B;
B as F(1 / 0);
"""

              // Step 1 prunes ?P and turns A -> B (hasQueryOut = false -> query pass skipped!).
              // Step 2 has no changes -> skips query pass -> `B as F(1/0)` never runs in `derive`!
              Expect.equal (derived pruneSrc) "B" "query pass skipped once queries are pruned"
          }

          test "adversarial numeric/budget edge cases and included surface ~S parity in query pass" {
              // Negative and zero MaxModules on query model
              Expect.equal (deriveErr { Limits.defaults with MaxModules = Some -1 } "axiom: ?P(0, 0, 0);").Code Codes.ModuleLimitExceeded "negative limit"
              Expect.equal (deriveErr { Limits.defaults with MaxModules = Some 0 } "axiom: ?P(0, 0, 0);").Code Codes.ModuleLimitExceeded "zero limit"

              // Subnormal tropism normalizes cleanly without underflow/division-by-zero
              let mSub, _ = compileOk "settings { derivations = 0; }\naxiom: F(1) F(1) ?P(0, 0, 0);"
              let subRes =
                  Derivation.derive
                      { mSub with
                          Settings =
                              { mSub.Settings with
                                  Tropism = Geometry.Vec3.create 1e-320 0.0 0.0
                                  Elasticity = 0.5 } }
                  |> Expect.wantOk
                  <| "subnormal tropism"

              let pSub = (extractQueryArgs "?P" subRes)[0]
              Expect.floatClose Accuracy.veryHigh pSub[0] 0.5 "subnormal tropism normalized to (1,0,0)"

              // NaN tropism / NaN elasticity raise RP0205
              match Derivation.derive { mSub with Settings = { mSub.Settings with Tropism = Geometry.Vec3.create nan 1.0 0.0 } } with
              | Error [ d ] -> Expect.equal d.Code Codes.InvalidGeometry "NaN tropism -> RP0205"
              | r -> failtestf "expected RP0205, got %A" r

              match Derivation.derive { mSub with Settings = { mSub.Settings with Elasticity = nan } } with
              | Error [ d ] -> Expect.equal d.Code Codes.InvalidGeometry "NaN elasticity -> RP0205"
              | r -> failtestf "expected RP0205, got %A" r

              // Included `.s` surface `~S` in a query model matches `Pipeline.run` bit-for-bit
              let pts =
                  [ for i in 0..3 do
                        for j in 0..3 -> $"%g{float j / 3.0} %g{float i / 3.0} 0" ]
                  |> String.concat "\n"

              let surfText =
                  $"0 1 0 1 0 0\nCONTACT POINT: 0 0 0\nEND POINT: 0 1 0\nHEADING: 0 1 0\nUP: 0 0 1\nSIZE: 1\np0\n%s{pts}\n"

              let mSurfRaw, _ = compileOk "include S = \"leaf.s\";\naxiom: F(2) ~S(1.5) +(90) F(3) ?P(0, 0, 0) ?H(0, 0, 0);"
              let mSurf, _ = Pipeline.loadSurfaces (fun _ -> Ok surfText) mSurfRaw |> Expect.wantOk <| "load surface"
              let outSurf = Pipeline.run mSurf |> Expect.wantOk <| "run with ~S"
              Expect.isEmpty outSurf.Warnings "no warnings with ~S and ?P/?H"
              Expect.equal (LString.format outSurf.Derived) "F(2)~S(1.5)+(90)F(3)?P(-3,2,0)?H(-1,0,0)" "~S does not disturb query kinematics"
          } ]

[<Tests>]
let tests =
    testList "Derivation" [ d0l; parametric; context; stochastic; runtime; interpretation; format; cut; consider; emptyString; book; budgets; bp35; bp35Queries ]
