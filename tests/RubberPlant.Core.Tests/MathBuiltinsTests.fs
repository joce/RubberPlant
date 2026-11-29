module RubberPlant.Core.Tests.MathBuiltinsTests

open System
open System.Security.Cryptography
open Expecto
open RubberPlant
open RubberPlant.Model

let private toBits (x: float) = BitConverter.DoubleToInt64Bits x

let private evalBuiltin (b: Builtins.Builtin) (a: float) (bArg: float) (c: float) =
    Eval.eval [||] [||] (CCall(b, [| CNum a; CNum bArg; CNum c |]))

let private expectDomainError (f: unit -> float) (label: string) =
    try
        let v = f ()
        failtestf "%s: expected DomainError, got %g" label v
    with Builtins.DomainError msg ->
        Expect.isNonEmpty msg $"%s{label}: non-empty error message"

let private expectEvalCode (code: string) (f: unit -> float) (label: string) =
    try
        let v = f ()
        failtestf "%s: expected EvalError(%s), got %g" label code v
    with Eval.EvalError(c, _) ->
        Expect.equal c code $"%s{label}: code"

/// Cross-platform bit-exact SHA-256 digest over a fixed grid of clamp/lerp/smoothstep inputs.
/// CI runs on both Ubuntu and Windows (plus Windows Native AOT), so any divergence fails immediately.
let private digest () =
    let bytes =
        seq {
            for i in -50 .. 50 do
                let x = float i * 0.037
                yield! BitConverter.GetBytes(toBits (Builtins.clamp x -0.5 0.75))
                yield! BitConverter.GetBytes(toBits (Builtins.lerp -1.25 3.75 x))
                yield! BitConverter.GetBytes(toBits (Builtins.lerp 1.25 3.75 x))
                yield! BitConverter.GetBytes(toBits (Builtins.smoothstep -0.25 1.35 x))

            yield! BitConverter.GetBytes(toBits (Builtins.lerp -1e308 1e308 0.25))
            yield! BitConverter.GetBytes(toBits (Builtins.lerp 1.0 1e-17 1.0))
            yield! BitConverter.GetBytes(toBits (Builtins.smoothstep -1e308 1e308 1e307))
        }
        |> Array.ofSeq

    Convert.ToHexString(SHA256.HashData bytes).ToLowerInvariant()

[<Tests>]
let tests =
    testList
        "Math built-ins (clamp, lerp, smoothstep)"
        [ test "clamp exactness, endpoints, lo = hi (-0.0 preservation), infinities, and subnormals" {
              Expect.equal (Builtins.clamp 0.5 0.0 1.0) 0.5 "inside"
              Expect.equal (Builtins.clamp -2.0 0.0 1.0) 0.0 "below lo"
              Expect.equal (Builtins.clamp 5.0 0.0 1.0) 1.0 "above hi"
              Expect.equal (Builtins.clamp 0.0 0.0 1.0) 0.0 "at lo"
              Expect.equal (Builtins.clamp 1.0 0.0 1.0) 1.0 "at hi"

              // lo = hi: returns value numerically equal to lo, preserving IEEE -0.0 when x = -0.0
              Expect.equal (Builtins.clamp 5.0 2.0 2.0) 2.0 "lo = hi above"
              Expect.equal (Builtins.clamp -5.0 2.0 2.0) 2.0 "lo = hi below"
              Expect.equal (toBits (Builtins.clamp -0.0 0.0 0.0)) (toBits -0.0) "lo = hi = 0 preserves -0.0"

              // Infinities and huge/subnormal values
              Expect.equal (Builtins.clamp Double.PositiveInfinity 0.0 1.0) 1.0 "clamp(+inf, 0, 1) = 1"
              Expect.equal (Builtins.clamp Double.NegativeInfinity 0.0 1.0) 0.0 "clamp(-inf, 0, 1) = 0"
              Expect.equal (Builtins.clamp 42.0 Double.NegativeInfinity Double.PositiveInfinity) 42.0 "infinite bounds"
              Expect.equal (Builtins.clamp 1e308 -1e308 1e308) 1e308 "1e308"
              Expect.equal (Builtins.clamp 5e-324 0.0 1e-320) 5e-324 "subnormal"

              // Monotonicity
              let mutable prev = -infinity

              for i in -100 .. 100 do
                  let v = Builtins.clamp (float i * 0.05) -1.5 2.25
                  Expect.isGreaterThanOrEqual v prev $"monotonic at i=%d{i}"
                  prev <- v
          }

          test "clamp NaN propagation and RP0209 domain errors" {
              Expect.isTrue (Double.IsNaN(Builtins.clamp nan 0.0 1.0)) "clamp(NaN, 0, 1) = NaN"
              expectEvalCode Codes.NotANumber (fun () -> evalBuiltin Builtins.Clamp nan 0.0 1.0) "Eval clamp NaN -> RP0202"

              expectDomainError (fun () -> Builtins.clamp 0.5 2.0 1.0) "lo > hi"
              expectDomainError (fun () -> Builtins.clamp 0.5 Double.PositiveInfinity 1.0) "+inf > 1"
              expectDomainError (fun () -> Builtins.clamp 0.5 nan 1.0) "NaN lo"
              expectDomainError (fun () -> Builtins.clamp 0.5 0.0 nan) "NaN hi"
              expectDomainError (fun () -> Builtins.clamp nan 2.0 1.0) "lo > hi wins over NaN x"
              expectDomainError (fun () -> Builtins.clamp nan nan 1.0) "NaN lo wins over NaN x"

              expectEvalCode Codes.DomainError (fun () -> evalBuiltin Builtins.Clamp 0.5 2.0 1.0) "Eval lo > hi -> RP0209"
          }

          test "lerp exactness, endpoints, identity, monotonicity, extrapolation, overflow safety, and subnormals" {
              // Exact endpoints and identity
              Expect.equal (Builtins.lerp 1.0 1e-17 1.0) 1e-17 "lerp(1, 1e-17, 1) = 1e-17 exact"
              Expect.equal (Builtins.lerp 1.0 1e-17 0.0) 1.0 "lerp(1, 1e-17, 0) = 1 exact"
              Expect.equal (Builtins.lerp 0.3 0.3 0.1) 0.3 "lerp(0.3, 0.3, 0.1) = 0.3 exact"
              Expect.equal (Builtins.lerp -0.3 -0.3 0.7) -0.3 "negative identity exact"

              for a, b in [ 0.0, 1.0; -2.0, 3.0; 1.0, 5.0; 5.0, 1.0; -5.0, -1.0; 1e-320, 3e-320 ] do
                  Expect.equal (Builtins.lerp a b 0.0) a $"endpoint t=0 for (%g{a}, %g{b})"
                  Expect.equal (Builtins.lerp a b 1.0) b $"endpoint t=1 for (%g{a}, %g{b})"

              // Overflow safety on opposite-sign and same-sign huge values
              Expect.equal (Builtins.lerp -1e308 1e308 0.5) 0.0 "lerp(-1e308, 1e308, 0.5) = 0"
              Expect.equal (Builtins.lerp 1e308 -1e308 0.5) 0.0 "lerp(1e308, -1e308, 0.5) = 0"
              Expect.isTrue (Double.IsFinite(Builtins.lerp -1e308 1e308 0.25)) "lerp(-1e308, 1e308, 0.25) finite"
              Expect.equal (Builtins.lerp 1e308 1e308 0.5) 1e308 "same-sign huge identity"
              Expect.isTrue (Double.IsFinite(Builtins.lerp 1e308 1.5e308 0.5)) "same-sign huge midpoint finite"

              // Extrapolation
              Expect.floatClose Accuracy.veryHigh (Builtins.lerp 1.0 3.0 -0.5) 0.0 "t < 0"
              Expect.floatClose Accuracy.veryHigh (Builtins.lerp 1.0 3.0 1.5) 4.0 "t > 1"
              Expect.floatClose Accuracy.veryHigh (Builtins.lerp 3.0 1.0 1.5) 0.0 "descending t > 1"
              Expect.floatClose Accuracy.veryHigh (Builtins.lerp -2.0 2.0 2.0) 6.0 "opposite-sign extrapolation"

              // Subnormals
              Expect.equal (Builtins.lerp 5e-324 5e-324 0.5) 5e-324 "subnormal identity"
              Expect.isTrue (Double.IsFinite(Builtins.lerp 5e-324 1e-320 0.5)) "subnormal midpoint"

              // Monotonicity (same-sign ascending/descending, opposite-sign, and tight ULP intervals)
              for a, b in [ 1.0, 2.0
                            2.0, 1.0
                            -3.0, 5.0
                            5.0, -3.0
                            1.0, 1.0 + 3.0 * Math.ScaleB(1.0, -52) ] do
                  let ascending = b >= a
                  let mutable prev = Builtins.lerp a b 0.0

                  for i in 1..200 do
                      let t = float i / 200.0
                      let cur = Builtins.lerp a b t

                      if ascending then
                          Expect.isGreaterThanOrEqual cur prev $"monotonic asc (%g{a},%g{b}) at %g{t}"
                      else
                          Expect.isLessThanOrEqual cur prev $"monotonic desc (%g{a},%g{b}) at %g{t}"

                      prev <- cur
          }

          test "lerp NaN propagation and symmetric infinity behavior" {
              // Leading NaN guard catches NaN even when t = 1 or t = 0
              Expect.isTrue (Double.IsNaN(Builtins.lerp nan 2.0 1.0)) "lerp(NaN, 2, 1) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.lerp nan 2.0 0.0)) "lerp(NaN, 2, 0) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.lerp 1.0 nan 0.0)) "lerp(1, NaN, 0) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.lerp 1.0 2.0 nan)) "lerp(1, 2, NaN) = NaN"

              // Symmetric infinity: lerp(±inf, b, 1) = NaN regardless of sign of b
              for a in [ Double.PositiveInfinity; Double.NegativeInfinity ] do
                  for b in [ -2.0; 0.0; 2.0 ] do
                      Expect.isTrue (Double.IsNaN(Builtins.lerp a b 1.0)) $"lerp(%g{a}, %g{b}, 1) = NaN"

              Expect.isTrue (Double.IsNaN(Builtins.lerp 1.0 Double.PositiveInfinity 0.0)) "lerp(1, +inf, 0) = NaN"
              Expect.equal (Builtins.lerp 1.0 Double.PositiveInfinity 1.0) Double.PositiveInfinity "lerp(1, +inf, 1) = +inf"
              Expect.equal (Builtins.lerp -1.0 Double.NegativeInfinity 1.0) Double.NegativeInfinity "lerp(-1, -inf, 1) = -inf"
              Expect.equal (Builtins.lerp 1.0 2.0 Double.PositiveInfinity) Double.PositiveInfinity "lerp(1, 2, +inf) = +inf"
              Expect.equal (Builtins.lerp 1.0 2.0 Double.NegativeInfinity) Double.NegativeInfinity "lerp(1, 2, -inf) = -inf"
              Expect.isTrue (Double.IsNaN(Builtins.lerp 0.0 1.0 Double.PositiveInfinity)) "lerp(0, 1, +inf) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.lerp 1.0 1.0 Double.PositiveInfinity)) "lerp(1, 1, +inf) = NaN"

              expectEvalCode Codes.NotANumber (fun () -> evalBuiltin Builtins.Lerp nan 2.0 1.0) "Eval lerp NaN -> RP0202"
              expectEvalCode
                  Codes.NotANumber
                  (fun () -> evalBuiltin Builtins.Lerp Double.PositiveInfinity 2.0 1.0)
                  "Eval lerp(+inf, 2, 1) -> RP0202"
          }

          test "smoothstep exactness, monotonicity, overflow-safe halving, subnormals, and RP0209" {
              Expect.equal (Builtins.smoothstep 0.0 1.0 -1.0) 0.0 "below edge0"
              Expect.equal (Builtins.smoothstep 0.0 1.0 0.0) 0.0 "at edge0"
              Expect.equal (Builtins.smoothstep 0.0 1.0 0.5) 0.5 "midpoint"
              Expect.equal (Builtins.smoothstep 0.0 1.0 0.25) 0.15625 "quarter"
              Expect.equal (Builtins.smoothstep 0.0 1.0 0.75) 0.84375 "three-quarter"
              Expect.equal (Builtins.smoothstep 0.0 1.0 1.0) 1.0 "at edge1"
              Expect.equal (Builtins.smoothstep 0.0 1.0 2.0) 1.0 "above edge1"
              Expect.equal (Builtins.smoothstep 0.0 1.0 Double.NegativeInfinity) 0.0 "x = -inf -> 0"
              Expect.equal (Builtins.smoothstep 0.0 1.0 Double.PositiveInfinity) 1.0 "x = +inf -> 1"

              // Overflow-safe halving when edge1 - edge0 overflows Double.MaxValue
              Expect.equal (Builtins.smoothstep -1e308 1e308 0.0) 0.5 "smoothstep(-1e308, 1e308, 0) = 0.5"
              Expect.equal (Builtins.smoothstep -Double.MaxValue Double.MaxValue 0.0) 0.5 "smoothstep(-MaxValue, MaxValue, 0) = 0.5"
              Expect.floatClose Accuracy.veryHigh (Builtins.smoothstep -1e308 1e308 -5e307) 0.15625 "huge quarter"
              Expect.floatClose Accuracy.veryHigh (Builtins.smoothstep -1e308 1e308 5e307) 0.84375 "huge three-quarter"

              // Subnormal edges
              Expect.equal (Builtins.smoothstep 0.0 1e-318 5e-319) 0.5 "subnormal midpoint"

              // Monotonicity
              let mutable prev = 0.0

              for i in -10 .. 210 do
                  let x = -2.0 + 6.0 * (float i / 200.0)
                  let cur = Builtins.smoothstep -1.0 3.0 x
                  Expect.isGreaterThanOrEqual cur prev $"monotonic at i=%d{i}"
                  Expect.isGreaterThanOrEqual cur 0.0 "in [0, 1]"
                  Expect.isLessThanOrEqual cur 1.0 "in [0, 1]"
                  prev <- cur

              // NaN x -> NaN (RP0202)
              Expect.isTrue (Double.IsNaN(Builtins.smoothstep 0.0 1.0 nan)) "smoothstep(0, 1, NaN) = NaN"
              expectEvalCode Codes.NotANumber (fun () -> evalBuiltin Builtins.Smoothstep 0.0 1.0 nan) "Eval NaN x -> RP0202"

              // Domain errors (RP0209)
              expectDomainError (fun () -> Builtins.smoothstep 1.0 1.0 0.5) "edge0 = edge1"
              expectDomainError (fun () -> Builtins.smoothstep 1.0 0.0 0.5) "edge0 > edge1"
              expectDomainError (fun () -> Builtins.smoothstep Double.NegativeInfinity 1.0 0.5) "edge0 = -inf"
              expectDomainError (fun () -> Builtins.smoothstep 0.0 Double.PositiveInfinity 0.5) "edge1 = +inf"
              expectDomainError (fun () -> Builtins.smoothstep nan 1.0 0.5) "edge0 = NaN"
              expectDomainError (fun () -> Builtins.smoothstep 0.0 nan 0.5) "edge1 = NaN"
              expectDomainError (fun () -> Builtins.smoothstep 1.0 0.0 nan) "bad edges win over NaN x"

              expectEvalCode
                  Codes.DomainError
                  (fun () -> evalBuiltin Builtins.Smoothstep 1.0 0.0 0.5)
                  "Eval edge0 > edge1 -> RP0209"
          }

          test "clamp, lerp, and smoothstep are bit-identical across platforms" {
              // Verified on Linux, Windows, and Windows Native AOT.
              Expect.equal
                  (digest ())
                  "695e7c3d751aee748fd0a4c69f68b43344d92316d73ca5184861b495ae36e484"
                  "clamp, lerp, or smoothstep changed, or differs on this platform"
          } ]
