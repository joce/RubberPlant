module RubberPlant.Core.Tests.P1MathNoiseTests

open System
open System.Security.Cryptography
open Expecto
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model

let private toBits (x: float) = BitConverter.DoubleToInt64Bits x
let private ofUBits (b: uint64) = BitConverter.Int64BitsToDouble(int64 b)

/// The error of `got`, in ulps of the exact value hi + lo (a double-double).
let private ulpError (got: float) (hiB: uint64, loB: uint64) =
    let hi, lo = ofUBits hiB, ofUBits loB

    if hi = 0.0 then
        if got = 0.0 then 0.0 else infinity
    else
        let a = abs hi
        let below = lo * float (sign hi) < 0.0
        let ulp = if below then a - Math.BitDecrement a else Math.BitIncrement a - a
        abs ((got - hi) - lo) / ulp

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

/// (x, (atanDeg(x) hi, lo)) computed with 140-digit Decimal arithmetic.
let private atanRef =
    [ 0x000730d67819e8d2UL, (0x0059c003c28a0fc7UL, 0x8000000000000005UL) // 1e-308
      0x01a56e1fc2f8f359UL, (0x02032f6f0525cd6bUL, 0x8000000008c65e37UL) // 1e-300
      0x3bc79ca10c924223UL, (0x3c25236ef1b4e0fdUL, 0x38a53e3232e94a3eUL) // 1e-20
      0x3e10000000000000UL, (0x3e6ca5dc1a63c1f8UL, 0xbb020dddc031e051UL) // 2^-30
      0x3e30000000000000UL, (0x3e8ca5dc1a63c1f8UL, 0xbb244ad2f241ab79UL) // 2^-28
      0x3ee4f8b588e368f1UL, (0x3f42c6517ef9a179UL, 0x3bdadad7b0eb0fefUL) // 1e-05
      0x3fb999999999999aUL, (0x4016d7a5ba394ac0UL, 0xbcade28ef31264b6UL) // 0.1
      0x3fdb851eb851eb85UL, (0x403744884d6c2d2fUL, 0x3cc02fe55c5cbcddUL) // 0.43
      0x3fdc000000000000UL, (0x4037a11ee6220071UL, 0xbc863c539bb8dcc2UL) // 0.4375
      0x3fe0000000000000UL, (0x403a90a731a61dc4UL, 0xbcc80b27b26e182bUL) // 0.5
      0x3fe5c28f5c28f5c3UL, (0x40411b9c20a23f80UL, 0x3ce1a64677f22cdaUL) // 0.68
      0x3fe6000000000000UL, (0x404141174800a666UL, 0x3cde004defca5108UL) // 0.6875
      0x3ff0000000000000UL, (0x4046800000000000UL, 0x2347d12a4670c123UL) // 1.0
      0x3ff2e147ae147ae1UL, (0x4048dc2d726bbca8UL, 0x3ce619c2fadeb975UL) // 1.18
      0x3ff3000000000000UL, (0x4048f31576268ca7UL, 0xbcd468b42b720cc4UL) // 1.1875
      0x3ff8000000000000UL, (0x404c27abde07f14eUL, 0xbce0d2a2cc792e6eUL) // 1.5
      0x400370a3d70a3d71UL, (0x4050e86e2e945b3fUL, 0xbcffcad9f8aec0e5UL) // 2.43
      0x4003800000000000UL, (0x4050ec6722e9d351UL, 0xbcf48361126c4880UL) // 2.4375
      0x4024000000000000UL, (0x40551285a45c6b54UL, 0x3cc2d123761c43c7UL) // 10.0
      0x40f86a0000000000UL, (0x40567ff69cd74083UL, 0x3ce7a1ce3d53bfe0UL) // 100000.0
      0x430c6bf526340000UL, (0x40567ffffffffffcUL, 0xbcc04c4a6427f3abUL) // 1e15
      0x4415af1d78b58c40UL, (0x4056800000000000UL, 0xbc25236ef1b4e0fdUL) // 1e20
      0xbfd7ae147ae147aeUL, (0xc0344df1fd32c599UL, 0xbccae57279df2b69UL) // -0.37
      0xbffbae147ae147aeUL, (0xc04dfc3c9025ecc4UL, 0x3cc1a2f62709a3f8UL) // -1.73
      0xc059000000000000UL, (0xc0565b54f8edb58bUL, 0x3ce8f5b8099f5c77UL) ] // -100.0

/// (x, (asinDeg(x) hi, lo)) computed with 140-digit Decimal arithmetic.
let private asinRef =
    [ 0x000730d67819e8d2UL, (0x0059c003c28a0fc7UL, 0x8000000000000005UL) // 1e-308
      0x01a56e1fc2f8f359UL, (0x02032f6f0525cd6bUL, 0x8000000008c65e37UL) // 1e-300
      0x3e10000000000000UL, (0x3e6ca5dc1a63c1f8UL, 0xbb01d49207fd18cdUL) // 2^-30
      0x3e30000000000000UL, (0x3e8ca5dc1a63c1f8UL, 0xbb20b6176ef5333aUL) // 2^-28
      0x3ee4f8b588e368f1UL, (0x3f42c6517efda99fUL, 0x3be6b9d5221cffb6UL) // 1e-05
      0x3fb999999999999aUL, (0x4016f4e91b081e45UL, 0xbc63d233b5c6ea8cUL) // 0.1
      0x3fd0000000000000UL, (0x402cf47c7a2c0560UL, 0xbcce8860616e3805UL) // 0.25
      0x3fdf5c28f5c28f5cUL, (0x403d57305aa658dbUL, 0x3cbce1b7696df6fdUL) // 0.49
      0x3fdfffff94a03595UL, (0x403dffff9100b9deUL, 0x3ca223e430403355UL) // 0.4999999
      0x3fe0000000000000UL, (0x403e000000000000UL, 0xa5457b3bbeb75612UL) // 0.5
      0x3fe0000035afe535UL, (0x403e00006eff469dUL, 0x3cb43d2edb1d6adeUL) // 0.5000001
      0x3fe6a09e667f3bccUL, (0x40467fffffffffffUL, 0x3ce23fd87c827c67UL) // sqrt(2)/2
      0x3febb67ae8584caaUL, (0x404dffffffffffffUL, 0x3cd86c484a11b534UL) // sqrt(3)/2
      0x3fef2b020c49ba5eUL, (0x405339fd290a745aUL, 0xbcfc7b95ade1259bUL) // 0.974
      0x3fef333333333333UL, (0x40534a54e64ac062UL, 0xbcfc164a0fc34489UL) // 0.975
      0x3fef3b645a1cac08UL, (0x40535b001a9c0d34UL, 0xbccd4148c2f5babbUL) // 0.976
      0x3feff7ced916872bUL, (0x4055dbff09a7ca0bUL, 0x3cd2a8af92ab2c9cUL) // 0.999
      0x3fefffffff768fa1UL, (0x40567fd604bee078UL, 0x3cc31ddebed13a6eUL) // 0.999999999
      0x3feffffffffffffeUL, (0x40567ffffaef8b65UL, 0xbcf59dfcf655f552UL) // 1 - 2^-52
      0xbfd3333333333333UL, (0xc03175257a72ef0fUL, 0xbcc682b5d2f2b2d1UL) // -0.3
      0xbfe0000000000000UL, (0xc03e000000000000UL, 0x25457b3bbeb75612UL) // -0.5
      0xbfef5c28f5c28f5cUL, (0xc053a162dc9efc37UL, 0xbccf620d8c84995dUL) ] // -0.98

/// (x, (acosDeg(x) hi, lo)) computed with 140-digit Decimal arithmetic.
let private acosRef =
    [ 0x01a56e1fc2f8f359UL, (0x4056800000000000UL, 0x2347d12a4670c123UL) // 1e-300
      0x3c50000000000000UL, (0x4056800000000000UL, 0xbcaca5dc1a63c1f8UL) // 2^-58
      0x3c70000000000000UL, (0x4056800000000000UL, 0xbccca5dc1a63c1f8UL) // 2^-56
      0x3ee4f8b588e368f1UL, (0x40567ff69cd74081UL, 0x3ce59829462adde3UL) // 1e-05
      0x3fd0000000000000UL, (0x4052e17070ba7f54UL, 0x3cce8860616e3805UL) // 0.25
      0x3fdffe5c91d14e3cUL, (0x404e00d8c8bbed21UL, 0xbce6350b1dddb184UL) // 0.4999
      0x3fe0000000000000UL, (0x404e000000000000UL, 0x25457b3bbecf273cUL) // 0.5
      0x3fe000d1b71758e2UL, (0x404dff273390e5dbUL, 0x3cd7487c356e6c95UL) // 0.5001
      0x3fe6a09e667f3bccUL, (0x4046800000000001UL, 0xbce23fd87c827c67UL) // sqrt(2)/2
      0x3fefae147ae147aeUL, (0x4020381f62cf53e3UL, 0x3cc86b8d50dd3730UL) // 0.99
      0x3fefffffff768fa1UL, (0x3f64fda08fc3fb39UL, 0xbc0debed13a6de05UL) // 0.999999999
      0x3feffffffffffffeUL, (0x3eb441d26d59dfcfUL, 0x3b5957d5463c4edcUL) // 1 - 2^-52
      0xbfd0000000000000UL, (0x405a1e8f8f4580acUL, 0xbcce8860616e3805UL) // -0.25
      0xbfdffe5c91d14e3cUL, (0x405dff939ba20970UL, 0xbcf4e57a7111273eUL) // -0.4999
      0xbfe0000000000000UL, (0x405e000000000000UL, 0xa5457b3bbee6f866UL) // -0.5
      0xbfe000d1b71758e2UL, (0x405e006c66378d12UL, 0x3cfa2de0f2a464dbUL) // -0.5001
      0xbfeccccccccccccdUL, (0x4063450ee3059885UL, 0x3d080e7c0a61e229UL) // -0.9
      0xbfefffffff768fa1UL, (0x40667feb025f703cUL, 0x3cc31ddebed13a6eUL) // -0.999999999
      0xbfeffffffffffffeUL, (0x40667ffffd77c5b2UL, 0x3d05310184d50557UL) ] // -(1 - 2^-52)

/// ((y, x), (atan2Deg(y, x) hi, lo)) computed with 140-digit Decimal arithmetic.
let private atan2Ref =
    [ (0x3ff0000000000000UL, 0x3ff0000000000000UL), (0x4046800000000000UL, 0x2347d12a4670c123UL) // (1, 1)
      (0x3ff0000000000000UL, 0xbff0000000000000UL), (0x4060e00000000000UL, 0x0000000000000000UL) // (1, -1)
      (0xbff0000000000000UL, 0xbff0000000000000UL), (0xc060e00000000000UL, 0x0000000000000000UL) // (-1, -1)
      (0xbff0000000000000UL, 0x3ff0000000000000UL), (0xc046800000000000UL, 0xa347d12a4670c123UL) // (-1, 1)
      (0x3ff0000000000000UL, 0x4008000000000000UL), (0x40326f58ce59e23cUL, 0x3cc80b27b26e182bUL) // (1, 3)
      (0x4008000000000000UL, 0xbff0000000000000UL), (0x405b1bd63396788fUL, 0x3cc80b27b26e182bUL) // (3, -1)
      (0xc004000000000000UL, 0xc010cccccccccccdUL), (0xc062a797cd340d8dUL, 0xbd090601c60af6a3UL) // (-2.5, -4.2)
      (0xbf50624dd2f1a9fcUL, 0x4059000000000000UL), (0xbf42c6517ef9a179UL, 0x3bcccbd4c11142fbUL) // (-0.001, 100)
      (0x01a56e1fc2f8f359UL, 0x01b56e1fc2f8f359UL), (0x403a90a731a61dc4UL, 0xbcc80b27b26e182bUL) // (1e-300, 2e-300)
      (0x7e37e43c8800759cUL, 0xfe37e43c8800759cUL), (0x4060e00000000000UL, 0x0000000000000000UL) // (1e300, -1e300)
      (0x4415af1d78b58c40UL, 0x3ff0000000000000UL), (0x4056800000000000UL, 0xbc25236ef1b4e0fdUL) // (1e20, 1)
      (0x3ff0000000000000UL, 0xc415af1d78b58c40UL), (0x4066800000000000UL, 0xbc25236ef1b4e0fdUL) // (1, -1e20)
      (0x3fe0000000000000UL, 0x3febb67ae8584caaUL), (0x403e000000000000UL, 0x3cd9e4eded7b92b4UL) // (0.5, sqrt(3)/2)
      (0xbfe0000000000000UL, 0xbfebb67ae8584caaUL), (0xc062c00000000000UL, 0x3cd9e4eded7b92b4UL) ] // (-0.5, -sqrt(3)/2)

/// ((x, y), (pow(x, y) hi, lo)) computed with 140-digit Decimal arithmetic.
let private powRef =
    [ (0x4000000000000000UL, 0x3fe8000000000000UL), (0x3ffae89f995ad3adUL, 0x3c97a1cd345dcc81UL) // (2, 0.75)
      (0x3fe0000000000000UL, 0x3fe8000000000000UL), (0x3fe306fe0a31b715UL, 0x3c76f46ad23182e4UL) // (0.5, 0.75)
      (0x3ff3c0ca428c59fbUL, 0x4005bf0a8b145769UL), (0x3ffc5f1fb2361bb8UL, 0x3c62f716a13bbefcUL) // (1.23456..., e)
      (0x3fefffffffffffffUL, 0x426d1a94a2000000UL), (0x3fefff172ea9f069UL, 0xbc52f8bd23468becUL) // (1-eps, 1e12)
      (0x3ff0000000000001UL, 0x426d1a94a2000000UL), (0x3ff000e8db4340f8UL, 0x3c8c1e3cae640db9UL) // (1+eps, 1e12)
      (0x3ff0000000000001UL, 0xc26d1a94a2000000UL), (0x3feffe2e63f1c18bUL, 0x3c7e1f1beca40150UL) // (1+eps, -1e12)
      (0x400921fb54442d18UL, 0xc00c000000000000UL), (0x3f92a1f7884e6029UL, 0x3c2adbed389c8965UL) // (pi, -3.5)
      (0x000012688b70e62bUL, 0x3fe0000000000000UL), (0x1fc1297872d9cbaeUL, 0x9c6cae669413c95fUL) // (1e-310, 0.5)
      (0x000012688b70e62bUL, 0x3fd0000000000000UL), (0x2fd76f469c18674cUL, 0xac7683be4db09dd7UL) // (1e-310, 0.25)
      (0x000012688b70e62bUL, 0xbfe0000000000000UL), (0x601dd55745cbb7faUL, 0xdcadd410e524b9f5UL) // (1e-310, -0.5)
      (0x3ff6a09e667f3bcdUL, 0x4008000000000000UL), (0x4006a09e667f3bceUL, 0xbc908b2fb1366ea6UL) // (sqrt(2), 3)
      (0x3ffbb67ae8584caaUL, 0x3ff8000000000000UL), (0x40023c6e3224f9d0UL, 0xbc9347c7a6b818bcUL) // (sqrt(3), 1.5)
      (0x3fd7ae147ae147aeUL, 0x3fe8000000000000UL), (0x3fde5cb01d6150f3UL, 0xbc71845e3c0f29d1UL) // (0.37, 0.75)
      (0x3feb333333333333UL, 0x3fe0a3d70a3d70a4UL), (0x3fed68244659365aUL, 0x3c81a5977125ad96UL) // (0.85, 0.52)
      (0x4000000000000000UL, 0xc090c80000000000UL), (0x0000000000000001UL, 0x0000000000000000UL) // (2, -1074)
      (0x4000000000000000UL, 0xc08ff00000000000UL), (0x0010000000000000UL, 0x0000000000000000UL) // (2, -1022)
      (0x4000000000000000UL, 0x408ff80000000000UL), (0x7fe0000000000000UL, 0xe35a53a1c83d6a7cUL) // (2, 1023)
      (0x3fffffffffffffffUL, 0x408ff80000000000UL), (0x7fdffffffffffc01UL, 0x7a6fe803fffffeadUL) // (2-eps, 1023)
      (0x4024000000000000UL, 0x4073400000000000UL), (0x7fe1ccf385ebc8a0UL, 0xfc5c2a3c3d855605UL) // (10, 308)
      (0x4024000000000000UL, 0xc074300000000000UL), (0x0000000000000002UL, 0x0000000000000000UL) // (10, -323)
      (0xc004000000000000UL, 0x4008000000000000UL), (0xc02f400000000000UL, 0x0000000000000000UL) // (-2.5, 3)
      (0xc004000000000000UL, 0x4010000000000000UL), (0x4043880000000000UL, 0x0000000000000000UL) // (-2.5, 4)
      (0xc004000000000000UL, 0xc014000000000000UL), (0xbf84f8b588e368f1UL, 0x3c2ee78183f91e64UL) // (-2.5, -5)
      (0xbfe8000000000000UL, 0x4026000000000000UL), (0xbfa59fd800000000UL, 0xa2b8637f41fcad32UL) // (-0.75, 11)
      (0x3fefffffca501acbUL, 0x416312d000000000UL), (0x3fd78b5622a21056UL, 0x3c7237893e6e676eUL) // (0.9999999, 1e7)
      // Near-1 bases with 2^31 < |y| <= 2^64 (regression for splitting t in |x-1| < 2^-20 path)
      (0x3fefffffca501acbUL, 0x41fa5692d9bed81fUL), (0x002ffffffffffdcdUL, 0x8000000000000000UL) // (0.9999999, 7070100891.927764)
      (0xbfefffffca501acbUL, 0x41f0000000100000UL), (0x9934a31807cb2935UL, 0x95dec277b64a1ed1UL) // (-0.9999999, 2^32+1)
      (0x3ff000003fffffffUL, 0x41e618027a000000UL), (0x7fafb69a9ee8ae3bUL, 0x7c4bc002ed276afdUL) ] // (1+2^-22, 2965378000)

/// Cross-platform bit-exact SHA-256 digest over inverse trig, pow, and noise.
let private p1MathDigest () =
    let bytes =
        seq {
            for i in -200 .. 200 do
                let x = float i * 0.037
                yield! BitConverter.GetBytes(toBits (Builtins.atanDeg x))
                let u = max -1.0 (min 1.0 (float i / 200.0))
                yield! BitConverter.GetBytes(toBits (Builtins.asinDeg u))
                yield! BitConverter.GetBytes(toBits (Builtins.acosDeg u))
                yield! BitConverter.GetBytes(toBits (Builtins.atan2Deg x (1.23 - 0.5 * x)))

            for i in 1..150 do
                let x = float i * 0.073
                let y = -2.5 + float i * 0.041
                yield! BitConverter.GetBytes(toBits (Builtins.pow x y))

            for i in -50 .. 50 do
                let x = float i * 0.317
                yield! BitConverter.GetBytes(toBits (Builtins.hash x))
                yield! BitConverter.GetBytes(toBits (Builtins.hash2 x (x * 1.618 + 0.5)))
                yield! BitConverter.GetBytes(toBits (Builtins.noise3 x (x * 0.7 - 1.3) (x * 1.1 + 2.7)))
                yield! BitConverter.GetBytes(toBits (Builtins.fbm3 x (x * 0.7 - 1.3) (x * 1.1 + 2.7) 4.0))
        }
        |> Array.ofSeq

    Convert.ToHexString(SHA256.HashData bytes).ToLowerInvariant()

[<Tests>]
let tests =
    testList
        "P1 fdlibm inverse trig, pow, and stateless noise"
        [ test "atanDeg is within 1 ULP across all reduction intervals and subnormals" {
              for xb, expected in atanRef do
                  let x = ofUBits xb
                  let got = Builtins.atanDeg x
                  Expect.isLessThanOrEqual (ulpError got expected) 1.0 $"atanDeg %.17g{x}"
          }

          test "asinDeg is within 1 ULP across [0, 0.5), [0.5, 0.975), [0.975, 1), and negatives" {
              for xb, expected in asinRef do
                  let x = ofUBits xb
                  let got = Builtins.asinDeg x
                  Expect.isLessThanOrEqual (ulpError got expected) 1.0 $"asinDeg %.17g{x}"
          }

          test "acosDeg is within 1 ULP across (-1, -0.5], (-0.5, 0.5), and [0.5, 1)" {
              for xb, expected in acosRef do
                  let x = ofUBits xb
                  let got = Builtins.acosDeg x
                  Expect.isLessThanOrEqual (ulpError got expected) 1.0 $"acosDeg %.17g{x}"
          }

          test "atan2Deg is within 1 ULP across all 4 quadrants and extreme scales" {
              for (yb, xb), expected in atan2Ref do
                  let y, x = ofUBits yb, ofUBits xb
                  let got = Builtins.atan2Deg y x
                  Expect.isLessThanOrEqual (ulpError got expected) 1.0 $"atan2Deg(%.17g{y}, %.17g{x})"
          }

          test "inverse trig exact special angles and IEEE special values" {
              // atanDeg exact points & odd symmetry
              Expect.equal (toBits (Builtins.atanDeg 0.0)) (toBits 0.0) "atan(0) = +0"
              Expect.equal (toBits (Builtins.atanDeg -0.0)) (toBits -0.0) "atan(-0) = -0"
              Expect.equal (toBits (Builtins.atanDeg 1.0)) (toBits 45.0) "atan(1) = 45"
              Expect.equal (toBits (Builtins.atanDeg -1.0)) (toBits -45.0) "atan(-1) = -45"
              Expect.equal (toBits (Builtins.atanDeg Double.PositiveInfinity)) (toBits 90.0) "atan(+inf) = 90"
              Expect.equal (toBits (Builtins.atanDeg Double.NegativeInfinity)) (toBits -90.0) "atan(-inf) = -90"
              Expect.isTrue (Double.IsNaN(Builtins.atanDeg nan)) "atan(NaN) = NaN"

              for x in [ 1e-300; 0.1; 0.5; 1.0; 1.5; 5.0; 1e20 ] do
                  Expect.equal (toBits (Builtins.atanDeg -x)) (toBits -(Builtins.atanDeg x)) $"atan odd at %g{x}"

              // asinDeg exact points & domain
              Expect.equal (toBits (Builtins.asinDeg 0.0)) (toBits 0.0) "asin(0) = +0"
              Expect.equal (toBits (Builtins.asinDeg -0.0)) (toBits -0.0) "asin(-0) = -0"
              Expect.equal (toBits (Builtins.asinDeg 0.5)) (toBits 30.0) "asin(0.5) = 30"
              Expect.equal (toBits (Builtins.asinDeg -0.5)) (toBits -30.0) "asin(-0.5) = -30"
              Expect.equal (toBits (Builtins.asinDeg 1.0)) (toBits 90.0) "asin(1) = 90"
              Expect.equal (toBits (Builtins.asinDeg -1.0)) (toBits -90.0) "asin(-1) = -90"
              Expect.isTrue (Double.IsNaN(Builtins.asinDeg 1.0000001)) "asin(>1) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.asinDeg -1.0000001)) "asin(<-1) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.asinDeg Double.PositiveInfinity)) "asin(+inf) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.asinDeg nan)) "asin(NaN) = NaN"

              for x in [ 1e-300; 0.1; 0.49; 0.5; 0.8; 0.99 ] do
                  Expect.equal (toBits (Builtins.asinDeg -x)) (toBits -(Builtins.asinDeg x)) $"asin odd at %g{x}"

              // acosDeg exact points & domain
              Expect.equal (toBits (Builtins.acosDeg 1.0)) (toBits 0.0) "acos(1) = 0"
              Expect.equal (toBits (Builtins.acosDeg 0.5)) (toBits 60.0) "acos(0.5) = 60"
              Expect.equal (toBits (Builtins.acosDeg 0.0)) (toBits 90.0) "acos(0) = 90"
              Expect.equal (toBits (Builtins.acosDeg -0.0)) (toBits 90.0) "acos(-0) = 90"
              Expect.equal (toBits (Builtins.acosDeg -0.5)) (toBits 120.0) "acos(-0.5) = 120"
              Expect.equal (toBits (Builtins.acosDeg -1.0)) (toBits 180.0) "acos(-1) = 180"
              Expect.isTrue (Double.IsNaN(Builtins.acosDeg 1.0000001)) "acos(>1) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.acosDeg -1.0000001)) "acos(<-1) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.acosDeg Double.NegativeInfinity)) "acos(-inf) = NaN"
              Expect.isTrue (Double.IsNaN(Builtins.acosDeg nan)) "acos(NaN) = NaN"

              // atan2Deg exact quadrants, zeros, infinities
              Expect.equal (toBits (Builtins.atan2Deg 0.0 0.0)) (toBits 0.0) "atan2(+0, +0) = +0"
              Expect.equal (toBits (Builtins.atan2Deg -0.0 0.0)) (toBits -0.0) "atan2(-0, +0) = -0"
              Expect.equal (toBits (Builtins.atan2Deg 0.0 -0.0)) (toBits 180.0) "atan2(+0, -0) = 180"
              Expect.equal (toBits (Builtins.atan2Deg -0.0 -0.0)) (toBits -180.0) "atan2(-0, -0) = -180"
              Expect.equal (toBits (Builtins.atan2Deg 0.0 -1.0)) (toBits 180.0) "atan2(+0, -1) = 180"
              Expect.equal (toBits (Builtins.atan2Deg -0.0 -1.0)) (toBits -180.0) "atan2(-0, -1) = -180"
              Expect.equal (toBits (Builtins.atan2Deg 1.0 0.0)) (toBits 90.0) "atan2(1, 0) = 90"
              Expect.equal (toBits (Builtins.atan2Deg -1.0 0.0)) (toBits -90.0) "atan2(-1, 0) = -90"
              Expect.equal (toBits (Builtins.atan2Deg 1.0 1.0)) (toBits 45.0) "atan2(1, 1) = 45"
              Expect.equal (toBits (Builtins.atan2Deg -1.0 1.0)) (toBits -45.0) "atan2(-1, 1) = -45"
              Expect.equal (toBits (Builtins.atan2Deg 1.0 -1.0)) (toBits 135.0) "atan2(1, -1) = 135"
              Expect.equal (toBits (Builtins.atan2Deg -1.0 -1.0)) (toBits -135.0) "atan2(-1, -1) = -135"
              Expect.equal (toBits (Builtins.atan2Deg Double.PositiveInfinity Double.PositiveInfinity)) (toBits 45.0) "atan2(+inf, +inf)"
              Expect.equal (toBits (Builtins.atan2Deg Double.NegativeInfinity Double.PositiveInfinity)) (toBits -45.0) "atan2(-inf, +inf)"
              Expect.equal (toBits (Builtins.atan2Deg Double.PositiveInfinity Double.NegativeInfinity)) (toBits 135.0) "atan2(+inf, -inf)"
              Expect.equal (toBits (Builtins.atan2Deg Double.NegativeInfinity Double.NegativeInfinity)) (toBits -135.0) "atan2(-inf, -inf)"
              Expect.equal (toBits (Builtins.atan2Deg 1.0 Double.PositiveInfinity)) (toBits 0.0) "atan2(1, +inf)"
              Expect.equal (toBits (Builtins.atan2Deg -1.0 Double.PositiveInfinity)) (toBits -0.0) "atan2(-1, +inf)"
              Expect.equal (toBits (Builtins.atan2Deg 1.0 Double.NegativeInfinity)) (toBits 180.0) "atan2(1, -inf)"
              Expect.equal (toBits (Builtins.atan2Deg -1.0 Double.NegativeInfinity)) (toBits -180.0) "atan2(-1, -inf)"
              Expect.equal (toBits (Builtins.atan2Deg Double.PositiveInfinity 5.0)) (toBits 90.0) "atan2(+inf, 5)"
              Expect.equal (toBits (Builtins.atan2Deg Double.NegativeInfinity -5.0)) (toBits -90.0) "atan2(-inf, -5)"
              Expect.isTrue (Double.IsNaN(Builtins.atan2Deg nan 1.0)) "atan2(NaN, 1)"
              Expect.isTrue (Double.IsNaN(Builtins.atan2Deg 1.0 nan)) "atan2(1, NaN)"
          }

          test "pow is within 1 ULP across normal, subnormal, near-1, huge exponents, and negative bases" {
              for (xb, yb), expected in powRef do
                  let x, y = ofUBits xb, ofUBits yb
                  let got = Builtins.pow x y
                  Expect.isLessThanOrEqual (ulpError got expected) 1.0 $"pow(%.17g{x}, %.17g{y})"
          }

          test "pow special cases, exact integer parity for negative bases, overflow/underflow" {
              // x^0 = 1 and 1^y = 1
              for x in [ 0.0; -0.0; 1.0; -1.0; 2.5; Double.PositiveInfinity; Double.NegativeInfinity; nan ] do
                  Expect.equal (toBits (Builtins.pow x 0.0)) (toBits 1.0) $"pow(%g{x}, 0) = 1"
                  Expect.equal (toBits (Builtins.pow x -0.0)) (toBits 1.0) $"pow(%g{x}, -0) = 1"

              for y in [ 0.0; 1.0; -1.0; 0.5; 100.0; Double.PositiveInfinity; Double.NegativeInfinity; nan ] do
                  Expect.equal (toBits (Builtins.pow 1.0 y)) (toBits 1.0) $"pow(1, %g{y}) = 1"

              // (-1)^(±inf) = 1 (IEEE-754-2008 / FreeBSD msun), (-1)^NaN = NaN
              Expect.equal (toBits (Builtins.pow -1.0 Double.PositiveInfinity)) (toBits 1.0) "(-1)^(+inf) = 1"
              Expect.equal (toBits (Builtins.pow -1.0 Double.NegativeInfinity)) (toBits 1.0) "(-1)^(-inf) = 1"
              Expect.isTrue (Double.IsNaN(Builtins.pow -1.0 nan)) "(-1)^NaN = NaN"

              // (-inf)^y special cases
              Expect.equal (toBits (Builtins.pow Double.NegativeInfinity 0.5)) (toBits Double.PositiveInfinity) "(-inf)^0.5 = +inf"
              Expect.equal (toBits (Builtins.pow Double.NegativeInfinity -0.5)) (toBits 0.0) "(-inf)^(-0.5) = +0"
              Expect.equal (toBits (Builtins.pow Double.NegativeInfinity 3.0)) (toBits Double.NegativeInfinity) "(-inf)^3 = -inf"
              Expect.equal (toBits (Builtins.pow Double.NegativeInfinity -3.0)) (toBits -0.0) "(-inf)^(-3) = -0"
              Expect.equal (toBits (Builtins.pow Double.NegativeInfinity 2.0)) (toBits Double.PositiveInfinity) "(-inf)^2 = +inf"
              Expect.equal (toBits (Builtins.pow Double.NegativeInfinity -2.0)) (toBits 0.0) "(-inf)^(-2) = +0"

              // x^1 = x, x^2 = x * x, x^-1 = 1 / x, x^0.5 = sqrt(x) for x >= 0
              for x in [ 0.0; 0.5; 1.37; 1e150; 1e-150 ] do
                  Expect.equal (toBits (Builtins.pow x 1.0)) (toBits x) $"x^1 at %g{x}"
                  Expect.equal (toBits (Builtins.pow x 2.0)) (toBits (x * x)) $"x^2 at %g{x}"
                  Expect.equal (toBits (Builtins.pow x -1.0)) (toBits (1.0 / x)) $"x^-1 at %g{x}"
                  Expect.equal (toBits (Builtins.pow x 0.5)) (toBits (sqrt x)) $"x^0.5 at %g{x}"

              Expect.equal (toBits (Builtins.pow -0.0 1.0)) (toBits -0.0) "(-0)^1 = -0"
              Expect.equal (toBits (Builtins.pow -0.0 2.0)) (toBits 0.0) "(-0)^2 = +0"
              Expect.equal (toBits (Builtins.pow -0.0 3.0)) (toBits -0.0) "(-0)^3 = -0"
              Expect.equal (toBits (Builtins.pow -0.0 0.5)) (toBits 0.0) "(-0)^0.5 = +0"
              Expect.equal (toBits (Builtins.pow -0.0 -1.0)) (toBits Double.NegativeInfinity) "(-0)^(-1) = -inf"
              Expect.equal (toBits (Builtins.pow -0.0 -0.5)) (toBits Double.PositiveInfinity) "(-0)^(-0.5) = +inf"
              Expect.equal (toBits (Builtins.pow 0.0 -3.0)) (toBits Double.PositiveInfinity) "0^(-3) = +inf"
              Expect.equal (toBits (Builtins.pow 0.0 -0.5)) (toBits Double.PositiveInfinity) "0^(-0.5) = +inf"
              Expect.equal (toBits (Builtins.pow -0.0 -3.0)) (toBits Double.NegativeInfinity) "(-0)^(-3) = -inf"
              Expect.equal (toBits (Builtins.pow -0.0 -2.0)) (toBits Double.PositiveInfinity) "(-0)^(-2) = +inf"

              // Exact integer parity for negative bases, including k = 20/21/52 and |y| >= 2^53
              Expect.equal (Builtins.pow -2.0 3.0) -8.0 "(-2)^3"
              Expect.equal (Builtins.pow -2.0 4.0) 16.0 "(-2)^4"
              Expect.equal (Builtins.pow -1.0 (float (1L <<< 20))) 1.0 "(-1)^(2^20) even"
              Expect.equal (Builtins.pow -1.0 (float ((1L <<< 20) + 1L))) -1.0 "(-1)^(2^20 + 1) odd"
              Expect.equal (Builtins.pow -1.0 (float (1L <<< 21))) 1.0 "(-1)^(2^21) even"
              Expect.equal (Builtins.pow -1.0 (float ((1L <<< 21) + 1L))) -1.0 "(-1)^(2^21 + 1) odd"
              Expect.equal (Builtins.pow -1.0 (Math.ScaleB(1.0, 52))) 1.0 "(-1)^(2^52) even"
              Expect.equal (Builtins.pow -1.0 (Math.ScaleB(1.0, 52) + 1.0)) -1.0 "(-1)^(2^52 + 1) odd"
              Expect.equal (Builtins.pow -1.0 (Math.ScaleB(1.0, 53))) 1.0 "(-1)^(2^53) even"
              Expect.equal (Builtins.pow -1.0 (Math.ScaleB(1.0, 53) + 2.0)) 1.0 "(-1)^(2^53 + 2) even"
              Expect.equal (Builtins.pow -1.0 1e30) 1.0 "(-1)^1e30 even"

              // Negative base + non-integer exponent -> NaN (and RP0202 in Eval)
              for x, y in [ -2.0, 0.5; -2.0, 1.5; -1.0, 0.25; -1.0, float (1L <<< 21) + 0.5; -0.5, -0.3 ] do
                  Expect.isTrue (Double.IsNaN(Builtins.pow x y)) $"pow(%g{x}, %g{y}) = NaN"
                  expectEvalCode Codes.NotANumber (fun () -> Eval.eval [||] [||] (CBin(Pow, CNum x, CNum y))) $"Eval pow(%g{x}, %g{y})"

              // Overflow & underflow boundaries (incl. exact Double.MaxValue / Double.Epsilon transitions)
              Expect.equal (Builtins.pow 2.0 1024.0) Double.PositiveInfinity "2^1024 = +inf"
              Expect.equal (Builtins.pow 2.0 -1074.0) Double.Epsilon "2^-1074 = Double.Epsilon"
              Expect.equal (Builtins.pow 2.0 -1075.0) 0.0 "2^-1075 = 0"
              Expect.isTrue (Double.IsFinite(Builtins.pow (Math.BitDecrement 2.0) 1024.0)) "(2-eps)^1024 finite near Double.MaxValue"
              Expect.equal (Builtins.pow (Math.BitIncrement 2.0) 1024.0) Double.PositiveInfinity "(2+eps)^1024 = +inf"
              Expect.equal (Builtins.pow 1.5 1e20) Double.PositiveInfinity "1.5^1e20 = +inf"
              Expect.equal (Builtins.pow 1.5 -1e20) 0.0 "1.5^-1e20 = 0"
              Expect.equal (Builtins.pow 0.5 1e20) 0.0 "0.5^1e20 = 0"
              Expect.equal (Builtins.pow 0.5 -1e20) Double.PositiveInfinity "0.5^-1e20 = +inf"
              Expect.equal (Builtins.pow 1.0000000000000002 1e30) Double.PositiveInfinity "near-1 huge y overflow"
              Expect.equal (Builtins.pow 1.0000000000000002 -1e30) 0.0 "near-1 huge -y underflow"
              Expect.equal (Builtins.pow -2.0 1025.0) Double.NegativeInfinity "(-2)^1025 = -inf"
              Expect.equal (Builtins.pow -2.0 1026.0) Double.PositiveInfinity "(-2)^1026 = +inf"
          }

          test "inverse trig and pow stay within 2 ULP of system Math across a broad sweep" {
              let ulpDist (a: float) (b: float) =
                  if a = b then 0L
                  elif Double.IsNaN a || Double.IsNaN b || Double.IsInfinity a || Double.IsInfinity b then Int64.MaxValue
                  elif (a < 0.0) <> (b < 0.0) then Int64.MaxValue
                  else abs (toBits a - toBits b)

              let radToDeg = 180.0 / Math.PI

              for i in -500 .. 500 do
                  let x = float i * 0.017
                  Expect.isLessThanOrEqual (ulpDist (Builtins.atanDeg x) (Math.Atan x * radToDeg)) 2L $"atan %g{x}"
                  let u = float i / 500.0
                  Expect.isLessThanOrEqual (ulpDist (Builtins.asinDeg u) (Math.Asin u * radToDeg)) 2L $"asin %g{u}"
                  Expect.isLessThanOrEqual (ulpDist (Builtins.acosDeg u) (Math.Acos u * radToDeg)) 2L $"acos %g{u}"

              for i in 1..200 do
                  let x = float i * 0.043
                  let y = -3.0 + float i * 0.037
                  Expect.isLessThanOrEqual (ulpDist (Builtins.pow x y) (Math.Pow(x, y))) 2L $"pow(%g{x}, %g{y})"
          }

          test "hash and hash2: non-zero salt, -0.0 normalization, asymmetry, range, and errors" {
              let h0 = Builtins.hash 0.0
              Expect.notEqual h0 0.0 "hash(0) <> 0"
              Expect.equal (toBits (Builtins.hash -0.0)) (toBits h0) "hash(-0.0) == hash(+0.0)"

              let vals = [ for i in -100 .. 100 -> Builtins.hash (float i * 0.37) ]

              for v in vals do
                  Expect.isGreaterThanOrEqual v 0.0 "hash >= 0"
                  Expect.isLessThan v 1.0 "hash < 1"

              Expect.isGreaterThan (vals |> List.distinct |> List.length) 190 "hash well-distributed"

              // hash2 asymmetry and -0.0 normalization
              Expect.notEqual (Builtins.hash2 1.0 2.0) (Builtins.hash2 2.0 1.0) "hash2 asymmetric"
              Expect.notEqual (Builtins.hash2 0.0 1.0) (Builtins.hash2 1.0 0.0) "hash2(0,1) <> hash2(1,0)"
              Expect.equal (toBits (Builtins.hash2 -0.0 3.0)) (toBits (Builtins.hash2 0.0 3.0)) "hash2(-0, y)"
              Expect.equal (toBits (Builtins.hash2 3.0 -0.0)) (toBits (Builtins.hash2 3.0 0.0)) "hash2(x, -0)"
              Expect.notEqual (Builtins.hash2 0.0 0.0) 0.0 "hash2(0,0) <> 0"

              for i in -20 .. 20 do
                  let h2 = Builtins.hash2 (float i * 0.25) (float i * -0.75 + 1.1)
                  Expect.isGreaterThanOrEqual h2 0.0 "hash2 >= 0"
                  Expect.isLessThan h2 1.0 "hash2 < 1"

              // NaN -> RP0202, ±inf -> RP0209
              Expect.isTrue (Double.IsNaN(Builtins.hash nan)) "hash(NaN)"
              Expect.isTrue (Double.IsNaN(Builtins.hash2 nan 1.0)) "hash2(NaN, 1)"
              Expect.isTrue (Double.IsNaN(Builtins.hash2 1.0 nan)) "hash2(1, NaN)"
              expectEvalCode Codes.NotANumber (fun () -> Eval.eval [||] [||] (CCall(Builtins.Hash, [| CNum nan |]))) "hash NaN -> RP0202"
              expectEvalCode Codes.NotANumber (fun () -> Eval.eval [||] [||] (CCall(Builtins.Hash2, [| CNum 1.0; CNum nan |]))) "hash2 NaN -> RP0202"

              expectDomainError (fun () -> Builtins.hash Double.PositiveInfinity) "hash(+inf)"
              expectDomainError (fun () -> Builtins.hash Double.NegativeInfinity) "hash(-inf)"
              expectDomainError (fun () -> Builtins.hash2 Double.PositiveInfinity 0.0) "hash2(+inf, 0)"
              expectDomainError (fun () -> Builtins.hash2 0.0 Double.NegativeInfinity) "hash2(0, -inf)"
              expectEvalCode Codes.DomainError (fun () -> Eval.eval [||] [||] (CCall(Builtins.Hash, [| CNum infinity |]))) "hash(+inf) -> RP0209"
          }

          test "noise3: bounds, lattice zeros, smoothness, far-field cutoff, and errors" {
              // Exact 0 at integer lattice vertices
              for ix in -3 .. 3 do
                  for iy in -3 .. 3 do
                      for iz in -3 .. 3 do
                          Expect.equal (Builtins.noise3 (float ix) (float iy) (float iz)) 0.0 $"lattice zero (%d{ix},%d{iy},%d{iz})"

              // Non-trivial smooth values in [-1, 1] across positive and negative space
              let mutable minV = 1.0
              let mutable maxV = -1.0

              for i in -100 .. 100 do
                  let x = float i * 0.137 + 0.25
                  let y = float i * -0.211 + 0.5
                  let z = float i * 0.073 + 0.33
                  let v = Builtins.noise3 x y z
                  Expect.isGreaterThanOrEqual v -1.0 "noise3 >= -1"
                  Expect.isLessThanOrEqual v 1.0 "noise3 <= 1"
                  minV <- min minV v
                  maxV <- max maxV v

              Expect.isLessThan minV -0.1 "noise3 spans negative values"
              Expect.isGreaterThan maxV 0.1 "noise3 spans positive values"

              // Smooth continuity
              let v0 = Builtins.noise3 1.3 2.7 -4.1
              let v1 = Builtins.noise3 (1.3 + 1e-6) 2.7 -4.1
              Expect.isLessThan (abs (v1 - v0)) 1e-4 "noise3 smooth"

              // Far-field deterministic cutoff |coord| >= 2^52 -> 0.0 (no int64 overflow)
              let cutoff = 4503599627370496.0
              let justInside = Math.BitDecrement cutoff
              let vInsidePos = Builtins.noise3 justInside 0.5 0.5
              let vInsideNeg = Builtins.noise3 -justInside 0.5 0.5
              Expect.isTrue (Double.IsFinite vInsidePos && vInsidePos >= -1.0 && vInsidePos <= 1.0) "noise3(+(2^52-0.5)) finite in [-1,1]"
              Expect.isTrue (Double.IsFinite vInsideNeg && vInsideNeg >= -1.0 && vInsideNeg <= 1.0) "noise3(-(2^52-0.5)) finite in [-1,1]"
              Expect.isLessThan (abs (Builtins.noise3 -Double.Epsilon 0.0 0.0)) 1e-12 "noise3 continuous across 0 at -Double.Epsilon"
              Expect.equal (Builtins.noise3 cutoff 0.5 0.5) 0.0 "noise3(+2^52)"
              Expect.equal (Builtins.noise3 -cutoff 0.5 0.5) 0.0 "noise3(-2^52)"
              Expect.equal (Builtins.noise3 1e20 0.5 0.5) 0.0 "noise3(1e20)"
              Expect.equal (Builtins.noise3 -1e20 0.5 0.5) 0.0 "noise3(-1e20)"
              Expect.equal (Builtins.noise3 0.5 Double.MaxValue 0.5) 0.0 "noise3(MaxValue)"

              // Errors
              Expect.isTrue (Double.IsNaN(Builtins.noise3 nan 0.0 0.0)) "noise3 NaN"
              expectEvalCode Codes.NotANumber (fun () -> Eval.eval [||] [||] (CCall(Builtins.Noise3, [| CNum 0.0; CNum nan; CNum 0.0 |]))) "noise3 NaN -> RP0202"
              expectDomainError (fun () -> Builtins.noise3 Double.PositiveInfinity 0.0 0.0) "noise3 +inf"
              expectDomainError (fun () -> Builtins.noise3 0.0 Double.NegativeInfinity 0.0) "noise3 -inf"
              expectEvalCode Codes.DomainError (fun () -> Eval.eval [||] [||] (CCall(Builtins.Noise3, [| CNum 0.0; CNum 0.0; CNum -infinity |]))) "noise3 -inf -> RP0209"
          }

          test "fbm3: bounds, 1-octave parity, per-octave cutoff on 1e308, and octaves domain errors (RP0209)" {
              // 1-octave equals noise3
              for x, y, z in [ 0.25, 0.5, 0.75; -1.3, 4.7, -2.9; 10.1, -0.4, 3.2 ] do
                  Expect.equal (toBits (Builtins.fbm3 x y z 1.0)) (toBits (Builtins.noise3 x y z)) $"fbm3(_,1) == noise3 at (%g{x},%g{y},%g{z})"

              // Valid octaves 1..16 stay in [-1, 1]
              for oct in 1..16 do
                  let v = Builtins.fbm3 1.23 -4.56 7.89 (float oct)
                  Expect.isGreaterThanOrEqual v -1.0 $"fbm3 oct=%d{oct} >= -1"
                  Expect.isLessThanOrEqual v 1.0 $"fbm3 oct=%d{oct} <= 1"

              // Per-octave cutoff before x * freq prevents spurious overflow on 1e308
              Expect.equal (Builtins.fbm3 1e308 0.0 0.0 4.0) 0.0 "fbm3(1e308, 0, 0, 4) = 0.0"
              Expect.equal (Builtins.fbm3 -Double.MaxValue 0.5 0.5 16.0) 0.0 "fbm3(-MaxValue, ..., 16) = 0.0"
              // Partial octave cutoff: at 2^51 + 0.5, octave 0 is below 2^52 while octave 1 (>= 2^52) contributes 0.0
              let halfCut = 2251799813685248.5
              let f2 = Builtins.fbm3 halfCut 0.25 0.75 2.0
              let expectedF2 = Builtins.noise3 halfCut 0.25 0.75 / 1.5
              Expect.equal (toBits f2) (toBits expectedF2) "partial octave cutoff matches exact weighted sum"

              // Invalid octaves -> DomainError (RP0209), winning even over NaN coordinates
              for badOct in [ 0.0; -1.0; 17.0; 2.5; 1.0001; nan; Double.PositiveInfinity; Double.NegativeInfinity ] do
                  expectDomainError (fun () -> Builtins.fbm3 0.5 0.5 0.5 badOct) $"fbm3 bad octaves=%g{badOct}"
                  expectDomainError (fun () -> Builtins.fbm3 nan 0.5 0.5 badOct) $"fbm3 bad octaves=%g{badOct} wins over NaN coord"

                  expectEvalCode
                      Codes.DomainError
                      (fun () -> Eval.eval [||] [||] (CCall(Builtins.Fbm3, [| CNum 0.5; CNum 0.5; CNum 0.5; CNum badOct |])))
                      $"Eval fbm3 octaves=%g{badOct} -> RP0209"

              // Valid octaves with NaN / ±inf coordinates
              Expect.isTrue (Double.IsNaN(Builtins.fbm3 nan 0.0 0.0 4.0)) "fbm3 NaN coord"
              expectEvalCode Codes.NotANumber (fun () -> Eval.eval [||] [||] (CCall(Builtins.Fbm3, [| CNum 0.0; CNum nan; CNum 0.0; CNum 4.0 |]))) "fbm3 NaN coord -> RP0202"
              expectDomainError (fun () -> Builtins.fbm3 Double.PositiveInfinity 0.0 0.0 4.0) "fbm3 +inf coord"
              expectEvalCode Codes.DomainError (fun () -> Eval.eval [||] [||] (CCall(Builtins.Fbm3, [| CNum 0.0; CNum 0.0; CNum infinity; CNum 4.0 |]))) "fbm3 +inf coord -> RP0209"
          }

          test "end-to-end .rp program uses atan/atan2/asin/acos/^ and hash/hash2/noise3/fbm3" {
              let src =
                  """
let a = atan(1) + acos(0.5) + asin(0.5) + atan2(1, -1);
let h = hash(0) + hash2(1, 2);
let n = noise3(0.25, 0.5, 0.75) + fbm3(0.25, 0.5, 0.75, 4);
let p = 2 ^ 3 + 4 ^ 0.5;
fn jitter(x) = fbm3(x, 0.5, 0.25, 3);
settings { derivations = 1; angle = a / 10; }
axiom: F(p + h + abs(n) + abs(jitter(1.5)));
F(l) -> F(l * 0.5);
"""

              match Pipeline.compile src |> Result.bind (fun (m, _) -> Pipeline.run m) with
              | Error ds -> failtestf "expected clean compile/run, got %A" ds
              | Ok out ->
                  Expect.floatClose Accuracy.veryHigh out.Model.Settings.Angle 27.0 "(45+60+30+135)/10 = 27"
                  Expect.isNonEmpty out.Geometry "emitted geometry"
          }

          test "P1 fdlibm and noise functions produce identical bits on every platform" {
              // Verified on Windows, Ubuntu, and Windows Native AOT.
              let got = p1MathDigest ()
              Expect.equal got "d465841b164ee9635f696f487a88a4de0979acae9f536e11b6aa38a0a0b6ba80" "P1 math or noise changed, or differs on this platform"
          } ]
