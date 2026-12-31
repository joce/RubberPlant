module RubberPlant.Tests.P1SplinesContoursTests

open System
open Expecto
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Geometry
open RubberPlant.Spline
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

let private runOk (src: string) =
    let m, ws = compileOk src

    match Pipeline.run m with
    | Ok out -> m, ws, out
    | Error ds -> failtestf "expected run Ok, got:\n%s" (formatDiags ds)

let private runErr (src: string) =
    let m, _ = compileOk src

    match Pipeline.run m with
    | Ok _ -> failtest "expected run Error, got Ok"
    | Error ds -> ds

let private pchipTests =
    testList
        "PCHIP 1D curve"
        [ test "exact knot interpolation and clamping outside [x_0, x_{n-1}]" {
              let knots = [| struct (0.0, 1.0); struct (0.25, 0.2); struct (0.7, 0.9); struct (1.0, 0.0) |]

              match Spline.buildCurve "w" knots with
              | Error msg -> failtestf "buildCurve failed: %s" msg
              | Ok c ->
                  for struct (x, y) in knots do
                      Expect.equal (Spline.evalCurve c x) y $"exact knot hit at x=%g{x}"

                  Expect.equal (Spline.evalCurve c -10.0) 1.0 "clamp below x_0"
                  Expect.equal (Spline.evalCurve c -infinity) 1.0 "clamp -inf to y_0"
                  Expect.equal (Spline.evalCurve c 10.0) 0.0 "clamp above x_{n-1}"
                  Expect.equal (Spline.evalCurve c infinity) 0.0 "clamp +inf to y_{n-1}"
                  Expect.isTrue (Double.IsNaN(Spline.evalCurve c nan)) "NaN propagates to NaN"
          }

          test "2-knot linear curve and 1024-knot max boundary curve" {
              match Spline.buildCurve "lin" [| struct (-2.0, 4.0); struct (6.0, 20.0) |] with
              | Error msg -> failtest msg
              | Ok c ->
                  Expect.floatClose Accuracy.veryHigh (Spline.evalCurve c 0.0) 8.0 "linear midpoint"
                  Expect.floatClose Accuracy.veryHigh (Spline.evalCurve c 2.0) 12.0 "linear halfway"

              let maxKnots = Array.init 1024 (fun i -> struct (float i, sin (float i * 0.1)))

              match Spline.buildCurve "maxk" maxKnots with
              | Error msg -> failtest msg
              | Ok c ->
                  for i in [ 0; 1; 511; 512; 1022; 1023 ] do
                      let struct (x, y) = maxKnots[i]
                      Expect.equal (Spline.evalCurve c x) y $"exact 1024-knot hit at %d{i}"
          }

          test "non-overshoot and monotonicity proof across 1,000 adversarial steep/flat/spike/oscillating curves" {
              let mutable rng = Rng.create 20260401L

              let nextU () =
                  let struct (u, r') = Rng.next rng
                  rng <- r'
                  u

              for trial = 0 to 999 do
                  let n = 2 + int (floor (nextU () * 15.0)) // 2..16 knots
                  let xs = Array.zeroCreate<float> n
                  let ys = Array.zeroCreate<float> n
                  let mutable curX = (nextU () - 0.5) * 10.0

                  for k = 0 to n - 1 do
                      if k > 0 then
                          // Mix tiny, moderate, and huge non-uniform spacings
                          let mode = int (floor (nextU () * 4.0))

                          let step =
                              match mode with
                              | 0 -> 1e-5 + nextU () * 1e-4
                              | 1 -> 0.01 + nextU () * 0.5
                              | 2 -> 1.0 + nextU () * 100.0
                              | _ -> 1000.0 + nextU () * 10000.0

                          curX <- curX + step

                      xs[k] <- curX

                      // Adversarial y patterns: steep steps, zero-floor plateaus, spikes, oscillations
                      let pat = trial % 5

                      ys[k] <-
                          match pat with
                          | 0 -> if k % 2 = 0 then 0.0 else 1000.0 * nextU () // zero-floor spikes
                          | 1 -> if k < n / 2 then 0.0 else 1.0 // steep step
                          | 2 -> if k % 3 = 0 then (if k % 2 = 0 then 1e6 else -1e6) else 0.0 // oscillating spikes
                          | 3 -> if k % 4 < 2 then 5.0 else 5.0 + 1e-9 * nextU () // flat plateaus + micro-steps
                          | _ -> (nextU () - 0.5) * 200.0

                  let knots = Array.init n (fun i -> struct (xs[i], ys[i]))

                  match Spline.buildCurve $"adv_%d{trial}" knots with
                  | Error msg -> failtestf "trial %d failed to build: %s" trial msg
                  | Ok c ->
                      // Exact knot hits
                      for k = 0 to n - 1 do
                          Expect.equal (Spline.evalCurve c xs[k]) ys[k] $"trial %d{trial} knot %d{k}"

                      // Dense interior check: strict non-overshoot + span monotonicity
                      for k = 0 to n - 2 do
                          let x0, x1 = xs[k], xs[k + 1]
                          let y0, y1 = ys[k], ys[k + 1]
                          let loY = min y0 y1
                          let hiY = max y0 y1
                          let inc = y1 >= y0
                          let mutable prevY = y0
                          let tol = 1e-11 * max 1.0 (max (abs y0) (abs y1))

                          for s = 1 to 23 do
                              let frac = float s / 24.0
                              let x = Builtins.lerp x0 x1 frac
                              let y = Spline.evalCurve c x
                              Expect.isTrue (Double.IsFinite y) $"trial %d{trial} span %d{k} finite"

                              if y < loY || y > hiY then
                                  failtestf
                                      "trial %d span %d overshot: x=%g y=%g not in [%g, %g]"
                                      trial
                                      k
                                      x
                                      y
                                      loY
                                      hiY

                              if inc then
                                  if y + tol < prevY then
                                      failtestf "trial %d span %d non-monotone inc: %g -> %g" trial k prevY y
                              else if y - tol > prevY then
                                  failtestf "trial %d span %d non-monotone dec: %g -> %g" trial k prevY y

                              prevY <- y
          }

          test "odd negation symmetry including zero neighbor slope (delta_1 = 0)" {
              let posKnots = [| struct (0.0, 0.0); struct (1.0, 2.5); struct (2.0, 2.5); struct (4.0, 1.0) |]
              let negKnots = posKnots |> Array.map (fun struct (x, y) -> struct (x, -y))

              match Spline.buildCurve "p" posKnots, Spline.buildCurve "n" negKnots with
              | Ok cp, Ok cn ->
                  for s = 0 to 40 do
                      let x = float s * 0.1
                      Expect.equal (Spline.evalCurve cn x) -(Spline.evalCurve cp x) $"odd symmetry at x=%g{x}"
              | a, b -> failtestf "expected Ok, got %A / %A" a b
          }

          test "extreme magnitude overflow checks (h=1e308, [0, 1e308, 0] RP0133, y=+-1e308 eval safety)" {
              // 1. Finite h = 1e308 with tiny secant slopes succeeds (normalized Brodlie weights never overflow).
              let hugeH = [| struct (-0.5e308, 0.0); struct (0.5e308, 1.0); struct (1.5e308, 2.0) |]

              match Spline.buildCurve "hugeH" hugeH with
              | Error msg -> failtestf "expected hugeH to succeed: %s" msg
              | Ok c ->
                  let mid = Spline.evalCurve c 0.0
                  Expect.isTrue (Double.IsFinite mid && mid >= 0.0 && mid <= 1.0) "hugeH eval finite & bounded"

              // 2. h_k overflow: x = [-1e308, 1e308] -> h = +inf -> Error (RP0133)
              Expect.isError
                  (Spline.buildCurve "hInf" [| struct (-1e308, 0.0); struct (1e308, 1.0) |])
                  "h overflow rejected"

              // 3. [0, 1e308, 0] and [0, -1e308, 0] endpoint 3*delta overflow -> Error (RP0133)
              Expect.isError
                  (Spline.buildCurve "spikePos" [| struct (0.0, 0.0); struct (1.0, 1e308); struct (2.0, 0.0) |])
                  "[0, 1e308, 0] rejected"

              Expect.isError
                  (Spline.buildCurve "spikeNeg" [| struct (0.0, 0.0); struct (1.0, -1e308); struct (2.0, 0.0) |])
                  "[0, -1e308, 0] rejected"

              // Symmetric delta_1 = 0 overflow rejection for both +1.5e308 and -1.5e308
              Expect.isError
                  (Spline.buildCurve "flatPos" [| struct (0.0, 0.0); struct (1.0, 1.5e308); struct (2.0, 1.5e308) |])
                  "+1.5e308 flat endpoint overflow rejected"

              Expect.isError
                  (Spline.buildCurve "flatNeg" [| struct (0.0, 0.0); struct (1.0, -1.5e308); struct (2.0, -1.5e308) |])
                  "-1.5e308 flat endpoint overflow rejected"

              // Same-sign large-slope exact straight line (d0 = d1 = 1.5e308): exact linear reproduction via d0 + c1*(d0-d1)
              match Spline.buildCurve "hugeLin" [| struct (0.0, -1.5e308); struct (1.0, 0.0); struct (2.0, 1.5e308) |] with
              | Error msg -> failtestf "hugeLin should succeed: %s" msg
              | Ok c ->
                  Expect.floatClose Accuracy.veryHigh (Spline.evalCurve c 0.5) -0.75e308 "exact straight-line midpoint -0.75e308"
                  Expect.floatClose Accuracy.veryHigh (Spline.evalCurve c 1.5) 0.75e308 "exact straight-line midpoint +0.75e308"

              // Same-sign genuinely overflowing endpoint slope (d0 = 1.5e308, d1 = 0.1e308 -> 2.2e308 > Double.MaxValue) -> RP0133
              Expect.isError
                  (Spline.buildCurve "sameSignOverflow" [| struct (0.0, 0.0); struct (1.0, 1.5e308); struct (2.0, 1.6e308) |])
                  "same-sign genuinely overflowing endpoint rejected"

              // 4. Valid y = +-1e308 eval overflow safety (Hermite uses Builtins.lerp, never 2*y overflow)
              for label, ks in
                  [ "const+1e308", [| struct (0.0, 1e308); struct (1.0, 1e308) |]
                    "const-1e308", [| struct (0.0, -1e308); struct (1.0, -1e308) |]
                    "ramp1e308", [| struct (0.0, -0.5e308); struct (1.0, 0.5e308) |]
                    "plateau0.5e308", [| struct (0.0, 0.0); struct (1.0, 0.5e308); struct (2.0, 0.5e308) |]
                    "highRange", [| struct (0.0, 1.0e308); struct (1.0, 1.5e308); struct (2.0, 1.5e308) |] ] do
                  match Spline.buildCurve label ks with
                  | Error msg -> failtestf "%s build failed: %s" label msg
                  | Ok c ->
                      for i = 0 to 20 do
                          let x = float i / 10.0
                          let y = Spline.evalCurve c x
                          Expect.isTrue (Double.IsFinite y) $"%s{label} finite at x=%g{x}"
          }

          test "RP0133 compile-time errors: <2 knots, >1024 knots, non-increasing x, overflow spike" {
              expectCompileCodes
                  [ Codes.InvalidCurve ]
                  "curve c = [(0, 1)];\naxiom: F;"

              let tooMany =
                  [ for i in 0..1024 -> $"(%d{i}, 1)" ] |> String.concat ", "

              expectCompileCodes
                  [ Codes.InvalidCurve ]
                  $"curve c = [%s{tooMany}];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidCurve ]
                  "curve c = [(0, 0), (1, 1), (1, 2)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidCurve ]
                  "curve c = [(0, 0), (2, 1), (1, 2)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidCurve ]
                  "curve c = [(0, 0), (1, 1e308), (2, 0)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidCurve ]
                  "curve c = [(-1e308, 0), (1e308, 1)];\naxiom: F;"
          }

          test "curve knot expressions reference let, fn, and earlier curves; curve usable everywhere" {
              let src =
                  """
let peak = 0.8;
fn half(x) = x * 0.5;
curve c1 = [(0, 0), (0.5, peak), (1, 1),];
fn lift(x) = c1(x) + 0.1;
curve c2 = [(0, 0), (0.5, half(lift(0.5))), (1, 1)];
let v0 = c2(0.5);
settings {
  derivations = 1;
  step = c1(1);
}
axiom: A(0.5);
A(t) -> do {
  let w = c1(t);
  produce !(w) F(v0);
}
"""

              let m, _, out = runOk src
              Expect.equal m.Curves.Length 2 "2 curves compiled"
              Expect.equal m.Settings.Step 1.0 "curve in settings"
              Expect.isGreaterThan out.Geometry.Length 0 "produced geometry"

              match out.Geometry with
              | [ Segment(p0, p1, w, _) ] ->
                  Expect.floatClose Accuracy.veryHigh w 0.8 "c1(0.5) = 0.8"
                  Expect.floatClose Accuracy.veryHigh (p1.Y - p0.Y) 0.45 "c2(0.5) = 0.5*(0.8+0.1) = 0.45"
              | other -> failtestf "expected 1 segment, got %A" other
          }

          test "curve diagnostics: NaN RP0202, forward/self ref RP0139, arity RP0107, type RP0128, bare RP0111, rand RP0135, clash RP0101, dup RP0131, after rules RP0113" {
              // Runtime NaN -> RP0202
              let nanErrs =
                  runErr
                      """
curve c = [(0, 0), (1, 1)];
settings { derivations = 1; }
axiom: A;
A -> F(c(sqrt(-1)));
"""

              Expect.equal (nanErrs |> List.map _.Code) [ Codes.NotANumber ] "NaN in curve call -> RP0202"

              // Direct Eval.evalWithCurves with CNum nan -> RP0202
              let c =
                  match Spline.buildCurve "c" [| struct (0.0, 0.0); struct (1.0, 1.0) |] with
                  | Ok c -> c
                  | Error msg -> failtest msg

              let mutable gotCode = ""

              try
                  Eval.evalWithCurves [| c |] [||] [||] (CCurveCall(0, CNum nan)) |> ignore
              with Eval.EvalError(code, _) ->
                  gotCode <- code

              Expect.equal gotCode Codes.NotANumber "direct eval CCurveCall(nan) -> RP0202"

              // Forward ref -> RP0139
              expectCompileCodes
                  [ Codes.UsedBeforeDefinition ]
                  "let x = c(0.5);\ncurve c = [(0, 0), (1, 1)];\naxiom: F;"

              // Self ref -> RP0139
              expectCompileCodes
                  [ Codes.UsedBeforeDefinition ]
                  "curve c = [(0, 0), (1, c(0.5))];\naxiom: F;"

              // Wrong arity -> RP0107
              expectCompileCodes
                  [ Codes.WrongArity ]
                  "curve c = [(0, 0), (1, 1)];\nlet x = c(0.1, 0.2);\naxiom: F;"

              expectCompileCodes
                  [ Codes.WrongArity ]
                  "curve c = [(0, 0), (1, 1)];\nlet x = c();\naxiom: F;"

              // Type mismatch -> RP0128
              expectCompileCodes
                  [ Codes.TypeMismatch ]
                  "curve c = [(0, 0), (1, 1)];\nlet x = c(vec3(1, 2, 3));\naxiom: F;"

              expectCompileCodes
                  [ Codes.TypeMismatch ]
                  "curve c = [(0, vec3(1, 2, 3)), (1, 1)];\naxiom: F;"

              // Bare curve as value -> RP0111
              expectCompileCodes
                  [ Codes.NotAValue ]
                  "curve c = [(0, 0), (1, 1)];\nlet x = c;\naxiom: F;"

              // rand inside curve -> RP0135
              expectCompileCodes
                  [ Codes.RandNotAllowed ]
                  "curve c = [(0, 0), (1, rand(0, 1))];\naxiom: F;"

              // Duplicate curve -> RP0131
              expectCompileCodes
                  [ Codes.DuplicateDeclaration ]
                  "curve c = [(0, 0), (1, 1)];\ncurve c = [(0, 1), (1, 0)];\naxiom: F;"

              // Namespace clashes -> RP0101
              expectCompileHasCode
                  Codes.NamespaceClash
                  "let c = 1;\ncurve c = [(0, 0), (1, 1)];\naxiom: F;"

              expectCompileHasCode
                  Codes.NamespaceClash
                  "curve c = [(0, 0), (1, 1)];\nfn c(x) = x;\naxiom: F;"

              expectCompileHasCode
                  Codes.NamespaceClash
                  "curve sin = [(0, 0), (1, 1)];\naxiom: F;"

              expectCompileHasCode
                  Codes.NamespaceClash
                  "curve F = [(0, 0), (1, 1)];\naxiom: F;"

              expectCompileHasCode
                  Codes.NamespaceClash
                  "curve c = [(0, 0), (1, 1)];\naxiom: A(1);\nA(c) -> F;"

              // Declaration after rules -> RP0113
              expectCompileCodes
                  [ Codes.DeclarationAfterRules ]
                  "axiom: A;\nA -> F;\ncurve c = [(0, 0), (1, 1)];"
          }

          test "curve evaluation in when, weight, as do { ... }, and ?P query passes (populateQueries)" {
              let src =
                  """
curve gain = [(0, 0), (1, 2)];
curve wt = [(0, 1), (1, 5)];
settings { derivations = 1; }
axiom: A(0.5) ?P(0, 0, 0);
A(x) :
  when gain(x) > 0.5 weight wt(x) -> B(gain(x))
  else -> F;
B(y) as do {
  produce F(gain(y * 0.5));
}
"""

              let _, ws, out = runOk src
              Expect.isEmpty ws "no warnings"
              // ?P(0,0,0) after B(1) which `as do` interprets as F(gain(0.5)) = F(1) -> ?P populated at Y=1
              let qp =
                  out.Derived
                  |> Array.tryPick (function
                      | LString.Mod("?P", args) -> Some args
                      | _ -> None)

              match qp with
              | Some [| x; y; z |] ->
                  Expect.floatClose Accuracy.veryHigh x 0.0 "?P.x"
                  Expect.floatClose Accuracy.veryHigh y 1.0 "?P.y reflects curve inside as do during populateQueries"
                  Expect.floatClose Accuracy.veryHigh z 0.0 "?P.z"
              | other -> failtestf "expected populated ?P, got %A" other
          } ]

let private contourTests =
    testList
        "Custom 2D contour"
        [ test "parser: contextual closed/open remain valid identifiers outside contour name =" {
              // 1. `open` and `closed` as `let` constants
              let asLets =
                  """
let open = 0.5;
let closed = 0.25;
contour open_c = open [(-open, 0), (0, closed), (open, 0),];
contour closed_c = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5),];
axiom: Contour(open_c) StartGC F(open + closed) EndGC;
"""

              let m, ws, out = runOk asLets
              Expect.isEmpty ws "no warnings"
              Expect.equal m.Contours.Length 2 "2 contours"
              Expect.isFalse m.Contours[0].Closed "open_c is open"
              Expect.isTrue m.Contours[1].Closed "closed_c is closed"
              Expect.isGreaterThan out.Geometry.Length 0 "geometry produced"

              // 2. `open` and `closed` as fn and rule parameters
              let asParams =
                  """
fn add_oc(open, closed) = open + closed;
settings { derivations = 1; }
axiom: A(1, 2);
A(open, closed) -> F(add_oc(open, closed));
"""

              let _, ws2, out2 = runOk asParams
              Expect.isEmpty ws2 "no warnings (params)"
              Expect.isGreaterThan out2.Geometry.Length 0 "params geometry"

              // 3. `open` and `closed` as module names
              let asModules =
                  """
settings { derivations = 1; }
axiom: open(1) closed(2);
open(x) -> F(x);
closed(y) -> F(y);
"""

              let _, ws3, out3 = runOk asModules
              Expect.isEmpty ws3 "no warnings (modules)"
              Expect.equal out3.Geometry.Length 2 "2 segments from open/closed modules"

              // 4. Even naming the contour itself `open` or `closed` works!
              let selfNamed =
                  """
contour open = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour closed = open [(-0.5, 0), (0.5, 0)];
axiom: Contour(open) StartGC F EndGC Contour(closed) StartGC F EndGC;
"""

              let m4, _, _ = runOk selfNamed
              Expect.equal m4.Contours[0].Name "open" "contour named `open`"
              Expect.isTrue m4.Contours[0].Closed "`open` contour is closed"
              Expect.equal m4.Contours[1].Name "closed" "contour named `closed`"
              Expect.isFalse m4.Contours[1].Closed "`closed` contour is open"
          }

          test "parser: malformed curve/contour -> RP0028, missing semicolon -> RP0002, wrong separator -> RP0015" {
              for bad in
                  [ "curve c = [];\naxiom: F;"
                    "contour c = closed [];\naxiom: F;"
                    "contour c = open [];\naxiom: F;"
                    "contour c = [(0, 0), (1, 1)];\naxiom: F;"
                    "contour c = round [(0, 0), (1, 1)];\naxiom: F;"
                    "curve c = [(0, 1), (2)];\naxiom: F;"
                    "curve c = (0, 1);\naxiom: F;"
                    "curve = [(0, 1), (1, 2)];\naxiom: F;"
                    "curve c = [(0, 1) (1, 2)];\naxiom: F;"
                    "curve c = [(0, 1), , (1, 2)];\naxiom: F;" ] do
                  expectCompileCodes [ Codes.InvalidCurveOrContour ] bad

              expectCompileCodes
                  [ Codes.WrongSeparator ]
                  "curve c : [(0, 0), (1, 1)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.WrongSeparator ]
                  "contour c : open [(-0.5, 0), (0.5, 0)];\naxiom: F;"

              // Missing `;` recovery before `curve` and `contour` (`statementAhead`)
              expectCompileCodes
                  [ Codes.MissingSemicolon ]
                  "let a = 1\ncurve c = [(0, 0), (1, 1)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.MissingSemicolon ]
                  "let a = 1\ncontour c = open [(-0.5, 0), (0.5, 0)];\naxiom: F;"
          }

          test "closed contour CCW canonicalization preserves pts[0] and strips duplicate closing & consecutive points" {
              // Clockwise square with consecutive duplicate and closing duplicate equal to pts[0]
              let cwSquare =
                  [| struct (0.5, 0.0)
                     struct (0.5, 0.0)
                     struct (0.0, -0.5)
                     struct (-0.5, 0.0)
                     struct (-0.5, 0.0)
                     struct (0.0, 0.5)
                     struct (0.5, 0.0) |]

              match Spline.buildContour 0 "sq" true cwSquare with
              | Error msg -> failtest msg
              | Ok c ->
                  Expect.equal c.Points.Length 4 "4 unique vertices after dedup & closing strip"
                  Expect.equal c.Points[0] (struct (0.5, 0.0)) "pts[0] preserved"
                  Expect.equal c.Points[1] (struct (0.0, 0.5)) "reversed to CCW (+U next)"
                  Expect.equal c.Points[2] (struct (-0.5, 0.0)) "CCW vertex 2"
                  Expect.equal c.Points[3] (struct (0.0, -0.5)) "CCW vertex 3"
                  Expect.floatClose Accuracy.high c.MaxDiamL 1.0 "MaxDiamL = 2 * 0.5"
                  Expect.floatClose Accuracy.high c.MaxDiamU 1.0 "MaxDiamU = 2 * 0.5"
          }

          test "open 2-point contour evaluates exact straight line" {
              match Spline.buildContour 0 "flat2" false [| struct (-0.5, 0.2); struct (0.5, 0.2) |] with
              | Error msg -> failtest msg
              | Ok c ->
                  Expect.floatClose Accuracy.veryHigh c.TotalLength 1.0 "total length 1"
                  let pts = Spline.resampleContour c 5
                  Expect.equal pts.Length 5 "5 resampled points"

                  for j = 0 to 4 do
                      let struct (x, y) = pts[j]
                      Expect.floatClose Accuracy.veryHigh x (-0.5 + 0.25 * float j) $"x[%d{j}]"
                      Expect.floatClose Accuracy.veryHigh y 0.2 $"y[%d{j}]"
          }

          test "RP0134 rejections: counts, zero area, tiny chord t_2 == t_1, +-1e308 coords, kind mismatch, rule heads" {
              // Too few points (raw and post-dedup)
              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour c = open [(0, 0)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour c = closed [(0, 0), (1, 0)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour c = closed [(0, 0), (1, 0), (0, 0)];\naxiom: F;"

              // > 512 points
              let tooManyPts =
                  [ for i in 0..512 -> $"(%g{cos (float i * 0.01)}, %g{sin (float i * 0.01)})" ]
                  |> String.concat ", "

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  $"contour c = open [%s{tooManyPts}];\naxiom: F;"

              // Zero enclosed area (collinear & bowtie)
              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour c = closed [(0, 0), (0.5, 0), (1, 0)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour c = closed [(-0.5, -0.5), (0.5, 0.5), (0.5, -0.5), (-0.5, 0.5)];\naxiom: F;"

              // Tiny relative chord where t_3 == t_2 (sqrt(d12) = 1e42, sqrt(d23) = 1e10 -> t2 + d23 == t2)
              // Rejected symmetrically in both forward and reversed point order.
              let tinyChord =
                  [| struct (0.0, 0.0)
                     struct (1e84, 0.0)
                     struct (1e84, 1e20) |]

              Expect.isError (Spline.buildContour 0 "tiny" false tinyChord) "tiny relative chord t_3 == t_2 rejected"

              Expect.isError
                  (Spline.buildContour 0 "tinyRev" false (Array.rev tinyChord))
                  "reversed tiny relative chord rejected symmetrically"

              // +-1e308 coordinate rejection (both closed and open reflected phantom overflow)
              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour c = closed [(-1e308, 0), (1e308, 0), (0, 1e308)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour c = open [(-1e308, 0), (1e308, 0)];\naxiom: F;"

              // ContourBlend closed/open mismatch -> RP0134
              expectCompileCodes
                  [ Codes.InvalidContour ]
                  """
contour c_closed = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour c_open = open [(-0.5, 0), (0.5, 0)];
axiom: ContourBlend(c_closed, c_open, 0.5) StartGC F EndGC;
"""

              // Unknown / non-contour arg / wrong arity -> RP0134
              expectCompileCodes [ Codes.InvalidContour ] "axiom: Contour(missing) F;"
              expectCompileCodes [ Codes.InvalidContour ] "let x = 1;\naxiom: Contour(x) F;"
              expectCompileCodes [ Codes.InvalidContour ] "axiom: Contour(0) F;"
              expectCompileCodes [ Codes.InvalidContour ] "axiom: Contour F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\naxiom: Contour(a, a) F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\naxiom: ContourBlend(a, a) F;"

              // ContourBlend non-float t -> RP0128; rand rejected in axiom/as/as do/at/contour -> RP0135, allowed in -> and -> do
              expectCompileCodes
                  [ Codes.TypeMismatch ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\naxiom: ContourBlend(a, a, vec3(1, 2, 3)) F;"

              expectCompileCodes
                  [ Codes.TypeMismatch ]
                  "contour a = open [(vec3(1, 2, 3), 0), (0.5, 0)];\naxiom: F;"

              expectCompileCodes
                  [ Codes.RandNotAllowed ]
                  "contour a = open [(-0.5, 0), (0.5, rand(0, 1))];\naxiom: F;"

              expectCompileCodes
                  [ Codes.RandNotAllowed ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\naxiom: ContourBlend(a, a, rand(0, 1)) F;"

              expectCompileCodes
                  [ Codes.RandNotAllowed ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\naxiom: A;\nA as ContourBlend(a, a, rand(0, 1)) F;"

              expectCompileCodes
                  [ Codes.RandNotAllowed ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\naxiom: A;\nA as do { produce ContourBlend(a, a, rand(0, 1)) F; }"

              expectCompileCodes
                  [ Codes.RandNotAllowed ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\nsettings { time = 1; }\naxiom: A(0);\nA at 1 -> ContourBlend(a, a, rand(0, 1)) A(0);"

              // Valid: rand inside -> and -> do { ... } ContourBlend, and contour calling earlier curve
              let randBlendOk =
                  """
curve c_y = [(0, 0), (1, 0.25)];
contour a = open [(-0.5, 0), (0.5, c_y(0))];
contour b = open [(-0.5, c_y(1)), (0.5, c_y(1))];
settings { derivations = 1; }
axiom: A B;
A -> ContourBlend(a, b, rand(0, 1)) StartGC F EndGC;
B -> do { produce ContourBlend(a, b, randn(0.5, 0.1)) StartGC F EndGC; }
"""

              let _, wsRand, outRand = runOk randBlendOk
              Expect.isEmpty wsRand "rand in -> ContourBlend valid"
              Expect.equal outRand.Geometry.Length 2 "2 GCs from -> and -> do"

              // Forward ref from contour to later curve -> RP0139
              expectCompileCodes
                  [ Codes.UsedBeforeDefinition ]
                  "contour a = open [(-0.5, 0), (0.5, c_y(1))];\ncurve c_y = [(0, 0), (1, 0.25)];\naxiom: F;"

              // Contour / ContourBlend rejected in rule heads, contexts, and `at` predecessors -> RP0134
              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "axiom: F;\nContour(c) -> F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "axiom: F;\nContourBlend(a, b, t) -> F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "axiom: A;\nContour(c) < A -> F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "axiom: A;\nA > [ ContourBlend(a, b, t) ] -> F;"

              expectCompileCodes
                  [ Codes.InvalidContour ]
                  "settings { time = 1; }\naxiom: A(0);\nContour at 1 -> F;"

              // Bare contour name in expression -> RP0111
              expectCompileCodes
                  [ Codes.NotAValue ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\nlet x = a;\naxiom: F;"

              // Contour called as function -> RP0106
              expectCompileCodes
                  [ Codes.UnknownFunction ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\nlet x = a(0.5);\naxiom: F;"

              // Forward ref to contour -> RP0139
              expectCompileCodes
                  [ Codes.UsedBeforeDefinition ]
                  "axiom: Contour(a) F;\ncontour a = open [(-0.5, 0), (0.5, 0)];"

              // Contour/ContourBlend cannot be declared via `module` (RP0138) or `include` (RP0119)
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "module Contour(float);\naxiom: F;"
              expectCompileCodes [ Codes.UndeclaredTypedModule ] "module ContourBlend(float, float, float);\naxiom: F;"
              expectCompileCodes [ Codes.InvalidIncludeName ] "include Contour = \"a.s\";\naxiom: F;"

              // Contour after rules -> RP0113; duplicate contour -> RP0131; clash with curve -> RP0101
              expectCompileCodes
                  [ Codes.DeclarationAfterRules ]
                  "axiom: A;\nA -> F;\ncontour a = open [(-0.5, 0), (0.5, 0)];"

              expectCompileCodes
                  [ Codes.DuplicateDeclaration ]
                  "contour a = open [(-0.5, 0), (0.5, 0)];\ncontour a = open [(-0.5, 0), (0.5, 0)];\naxiom: F;"

              expectCompileHasCode
                  Codes.NamespaceClash
                  "curve a = [(0, 0), (1, 1)];\ncontour a = open [(-0.5, 0), (0.5, 0)];\naxiom: F;"
          }

          test "Turtle: mid-GC Contour <-> ContourBlend morphing allowed, kind mismatch warns RP0305, invalid runtime -> RP0205" {
              let validMorph =
                  """
contour c1 = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour c2 = closed [(0.4, 0.4), (-0.4, 0.4), (-0.4, -0.4), (0.4, -0.4)];
axiom: Contour(c1) StartGC F(1) ContourBlend(c1, c2, -0.5) F(1) ContourBlend(c1, c2, 0.5) F(1) ContourBlend(c1, c2, 2.0) F(1) Contour(c2) F(1) EndGC;
"""

              let _, ws, out = runOk validMorph
              Expect.isEmpty ws "mid-GC same-kind morph has 0 warnings"
              Expect.isEmpty out.Warnings "0 turtle warnings"

              match out.Geometry with
              | [ GeneralizedCylinder gc ] ->
                  Expect.equal gc.Sections.Length 6 "6 sections"

                  match gc.Sections[0].Contour, gc.Sections[2].Contour, gc.Sections[3].Contour, gc.Sections[4].Contour, gc.Sections[5].Contour with
                  | Custom a, CustomBlend(_, _, t0), CustomBlend(_, _, tMid), CustomBlend(_, _, t1), Custom b ->
                      Expect.equal a.Name "c1" "start c1"
                      Expect.equal t0 0.0 "negative t clamped to 0"
                      Expect.equal tMid 0.5 "mid t = 0.5"
                      Expect.equal t1 1.0 "t > 1 clamped to 1"
                      Expect.equal b.Name "c2" "end c2"
                  | other -> failtestf "unexpected section contours: %A" other
              | other -> failtestf "expected 1 GC, got %A" other

              // Mid-GC closed -> open switch warns RP0305 and is ignored
              let closedToOpen =
                  """
contour c_closed = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour c_open = open [(-0.5, 0), (0.5, 0)];
axiom: Contour(c_closed) StartGC F(1) Contour(c_open) F(1) EndGC;
"""

              let _, _, outSwitch1 = runOk closedToOpen
              Expect.equal (outSwitch1.Warnings |> List.map _.Code) [ Codes.UnbalancedGC ] "closed->open emits RP0305"

              match outSwitch1.Geometry with
              | [ GeneralizedCylinder gc ] ->
                  for s in gc.Sections do
                      match s.Contour with
                      | Custom c -> Expect.equal c.Name "c_closed" "ignored switch kept c_closed"
                      | other -> failtestf "expected Custom c_closed, got %A" other
              | other -> failtestf "expected 1 GC, got %A" other

              // Mid-GC custom -> built-in Circle and Circle -> custom both emit RP0305 and ignore
              let customToBuiltin =
                  """
contour c_closed = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
axiom: Contour(c_closed) StartGC F(1) ContourCircle F(1) EndGC;
"""

              let _, _, outSwitch2 = runOk customToBuiltin
              Expect.equal (outSwitch2.Warnings |> List.map _.Code) [ Codes.UnbalancedGC ] "custom->Circle emits RP0305"

              let builtinToCustom =
                  """
contour c_closed = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
axiom: ContourCircle StartGC F(1) Contour(c_closed) F(1) EndGC;
"""

              let _, _, outSwitch3 = runOk builtinToCustom
              Expect.equal (outSwitch3.Warnings |> List.map _.Code) [ Codes.UnbalancedGC ] "Circle->custom emits RP0305"

              // Mid-GC ContourBlend mismatch (open blend inside closed GC) warns RP0305 and ignores
              let blendMismatch =
                  """
contour cc = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour co1 = open [(-0.5, 0), (0.5, 0)];
contour co2 = open [(-0.5, 0.2), (0.5, 0.2)];
axiom: Contour(cc) StartGC F(1) ContourBlend(co1, co2, 0.5) F(1) EndGC;
"""

              let _, _, outSwitch4 = runOk blendMismatch
              Expect.equal (outSwitch4.Warnings |> List.map _.Code) [ Codes.UnbalancedGC ] "closed->open ContourBlend emits RP0305"

              // Forked `[ ... ]` branch inside an active custom GC inherits variant and supports ContourBlend
              let forkedCustomGc =
                  """
contour c1 = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour c2 = closed [(0.4, 0.4), (-0.4, 0.4), (-0.4, -0.4), (0.4, -0.4)];
axiom: Contour(c1) StartGC F(1) [ +(30) ContourBlend(c1, c2, 0.5) F(1) ] Contour(c2) F(1) EndGC;
"""

              let _, _, outFork = runOk forkedCustomGc
              Expect.isEmpty outFork.Warnings "forked custom GC morph has 0 warnings"
              Expect.equal outFork.Geometry.Length 2 "trunk GC + forked branch GC"

              // Runtime non-finite blend factor -> RP0205
              let nonFiniteT =
                  runErr
                      """
contour c1 = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour c2 = closed [(0.4, 0.4), (-0.4, 0.4), (-0.4, -0.4), (0.4, -0.4)];
axiom: ContourBlend(c1, c2, 1e308 * 10) StartGC F EndGC;
"""

              Expect.equal (nonFiniteT |> List.map _.Code) [ Codes.InvalidGeometry ] "inf blend t -> RP0205"

              // Synthetic Turtle calls with invalid/out-of-range contour ID or missing args -> RP0205
              let cClosed =
                  match Spline.buildContour 0 "c0" true [| struct (0.5, 0.0); struct (0.0, 0.5); struct (-0.5, 0.0) |] with
                  | Ok c -> c
                  | Error msg -> failtest msg

              let cOpen =
                  match Spline.buildContour 1 "c1" false [| struct (-0.5, 0.0); struct (0.5, 0.0) |] with
                  | Ok c -> c
                  | Error msg -> failtest msg

              let contours = [| cClosed; cOpen |]

              for badSym in
                  [ LString.Mod("Contour", [||])
                    LString.Mod("Contour", [| -1.0 |])
                    LString.Mod("Contour", [| 2.0 |])
                    LString.Mod("Contour", [| 0.5 |])
                    LString.Mod("Contour", [| nan |])
                    LString.Mod("ContourBlend", [| 0.0; 1.0; 0.5 |]) // mixed closed/open
                    LString.Mod("ContourBlend", [| 0.0; 0.0; nan |])
                    LString.Mod("ContourBlend", [| 0.0; 0.0; infinity |])
                    LString.Mod("ContourBlend", [| 0.0; 0.0 |]) ] do
                  match
                      Turtle.interpretWithSurfacesAndContoursTrace
                          Limits.defaults
                          defaultSettings
                          Map.empty
                          contours
                          [| badSym |]
                  with
                  | Ok _ -> failtestf "expected RP0205 for %A" badSym
                  | Error ds -> Expect.equal (ds |> List.map _.Code) [ Codes.InvalidGeometry ] $"RP0205 for %A{badSym}"
          }

          test "Model.formatLString round-trips Contour and ContourBlend losslessly (derive -> axiom:)" {
              let prelude =
                  """
contour c1 = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5)];
contour c2 = closed [(0.4, 0.4), (-0.4, 0.4), (-0.4, -0.4), (0.4, -0.4)];
"""

              let src =
                  prelude
                  + """
settings { derivations = 1; }
axiom: A;
A -> Contour(c1) StartGC F(1) ContourBlend(c1, c2, 0.35) F(1) Contour(c2) F(1) EndGC;
"""

              let m1, _, out1 = runOk src
              let formatted = Model.formatLString m1 out1.Derived
              Expect.stringContains formatted "Contour(c1)" "formats Contour by name"
              Expect.stringContains formatted "ContourBlend(c1,c2,0.35)" "formats ContourBlend by names"

              // Feed formatted derived string back as `axiom:`
              let roundTripSrc = prelude + $"axiom: %s{formatted};\n"
              let _, _, out2 = runOk roundTripSrc
              Expect.equal out2.Derived out1.Derived "round-tripped LString matches bit-for-bit"
              Expect.equal out2.Geometry out1.Geometry "round-tripped Geometry matches bit-for-bit"
          }

          test "timed `at` model using curve and custom contour compiles and runs cleanly" {
              let src =
                  """
curve width_prof = [(0, 0.1), (0.5, 0.8), (1, 0.2)];
curve age_lim = [(0, 1.0), (1, 2.0)];
contour blade = open [(-0.5, 0), (0, 0.25), (0.5, 0)];
settings { time = 1.5; }
axiom: Contour(blade) S(0);
S at age_lim(0) -> Contour(blade) S(0) [ +(30) S(0.2) ];
S(a) as StartGC !(width_prof(a)) F(1) !(width_prof(a + 0.5)) F(1) EndGC;
"""

              let m, ws, out = runOk src
              Expect.isEmpty ws "no warnings"
              Expect.isEmpty out.Warnings "no turtle warnings"
              Expect.isTrue (Model.isTimed m) "timed model"
              Expect.isGreaterThan out.Geometry.Length 0 "timed model emitted GC geometry"

              for prim in out.Geometry do
                  match prim with
                  | GeneralizedCylinder gc ->
                      for sec in gc.Sections do
                          match sec.Contour with
                          | Custom c -> Expect.equal c.Name "blade" "timed Contour passed through untimed"
                          | other -> failtestf "expected Custom blade, got %A" other
                  | other -> failtestf "expected GeneralizedCylinder, got %A" other
          }

          test "Stats.analyze reports Geometry.effectiveWidth for Custom and CustomBlend contours" {
              let src =
                  """
contour wide = closed [(1.0, 0), (0, 0.5), (-1.0, 0), (0, -0.5)];
contour narrow = closed [(0.25, 0), (0, 0.25), (-0.25, 0), (0, -0.25)];
settings { width = 2; }
axiom: Contour(wide) StartGC F(1) ContourBlend(wide, narrow, 0.5) F(1) Contour(narrow) F(1) EndGC;
"""

              let _, _, out = runOk src

              match Stats.analyze out.Derived out.Drawing out.DerivationTrace out.Geometry out.TurtleTrace with
              | Error ds -> failtestf "Stats.analyze failed: %s" (formatDiags ds)
              | Ok st ->
                  Expect.equal st.Geometry.GcCount 1 "1 GC"
                  // wide: MaxDiamL = 2.0 -> width * 2.0 = 4.0; narrow: MaxDiamL = 0.5 -> width * 0.5 = 1.0
                  Expect.floatClose Accuracy.high st.Geometry.WidthMax.Value 4.0 "WidthMax = 2 * MaxDiamL(wide)"
                  Expect.floatClose Accuracy.high st.Geometry.WidthMin.Value 1.0 "WidthMin = 2 * MaxDiamL(narrow)"

              // Regression: !(0) with huge ScaleContour on wide Custom/CustomBlend must yield effectiveWidth = 0.0 (never 0 * +inf = NaN)
              let zeroHugeScale =
                  """
contour wide = closed [(5, 0), (0, 1), (-5, 0), (0, -1)];
contour narrow = closed [(2, 0), (0, 1), (-2, 0), (0, -1)];
settings { width = 1; }
axiom: Contour(wide) ScaleContour(1e308, 1) !(0) StartGC F(1) ContourBlend(wide, narrow, 0.5) F(1) !(1) ScaleContour(1, 1) F(1) EndGC;
"""

              let _, _, outZero = runOk zeroHugeScale

              match Stats.analyze outZero.Derived outZero.Drawing outZero.DerivationTrace outZero.Geometry outZero.TurtleTrace with
              | Error ds -> failtestf "Stats.analyze spuriously failed on 0 * huge ScaleContour: %s" (formatDiags ds)
              | Ok st ->
                  Expect.equal st.Geometry.WidthMin (Some 0.0) "0-width pinched section has effectiveWidth = 0.0"
                  Expect.floatClose Accuracy.high st.Geometry.WidthMax.Value 7.0 "WidthMax = 1 * lerp(10, 4, 0.5) = 7"
          } ]

[<Tests>]
let tests = testList "P1 PR4 Splines & Contours" [ pchipTests; contourTests ]
