/// Built-in functions (§4.1). Trigonometry works in degrees, like the turtle.
module RubberPlant.Builtins

open System
open System.Globalization

/// Raised by built-ins on invalid domain arguments (caught by `Eval` as `RP0209`).
exception DomainError of string

type Builtin =
    | Sin
    | Cos
    | Tan
    | Asin
    | Acos
    | Atan
    | Atan2
    | Sqrt
    | Exp
    | Log
    | Abs
    | Floor
    | Ceil
    | Round
    | Min
    | Max
    | Clamp
    | Lerp
    | Smoothstep
    | Hash
    | Hash2
    | Noise3
    | Fbm3

let private table =
    [ "sin", Sin, 1
      "cos", Cos, 1
      "tan", Tan, 1
      "asin", Asin, 1
      "acos", Acos, 1
      "atan", Atan, 1
      "atan2", Atan2, 2
      "sqrt", Sqrt, 1
      "exp", Exp, 1
      "log", Log, 1
      "abs", Abs, 1
      "floor", Floor, 1
      "ceil", Ceil, 1
      "round", Round, 1
      "min", Min, 2
      "max", Max, 2
      "clamp", Clamp, 3
      "lerp", Lerp, 3
      "smoothstep", Smoothstep, 3
      "hash", Hash, 1
      "hash2", Hash2, 2
      "noise3", Noise3, 3
      "fbm3", Fbm3, 4 ]

/// Name → (function, arity) for scalar built-ins routed through `CCall`.
let byName: Map<string, Builtin * int> =
    table |> List.map (fun (n, b, a) -> n, (b, a)) |> Map.ofList

/// Built-ins compiled to dedicated typed/RNG `CExpr` nodes rather than `CCall`
/// (`v1.0-P1` §2.3, §4.1, §5.3). Protected uniformly by `isBuiltin`.
let specialBuiltinNames: Set<string> =
    set
        [ "vec3"
          "dot"
          "cross"
          "length"
          "normalize"
          "rotate_axis"
          "rand"
          "randn" ]

let isBuiltin name =
    byName.ContainsKey name || specialBuiltinNames.Contains name

// Sine, cosine and tangent in degrees, computed with + - * / only (language.md §4.1).
//
// IEEE 754 fixes the result of + - * / and sqrt to the last bit, but not of sin,
// cos and tan: Math.Sin calls the system's math library (glibc, Microsoft's CRT,
// ...), and their results differ in the last bit. So RubberPlant computes them
// itself, and gets the same bits on every platform. .NET never fuses a multiply
// and an add on its own, so the code below rounds the same way everywhere.
//
// 1. Reduce the angle to [0°, 45°]. In degrees this is exact: a % 360 is exact
//    (IEEE remainder), and r - 90k and 90 - x are exact subtractions (Sterbenz:
//    a - b is exact when b/2 <= a <= 2b). Quarter turns give exactly 0 and ±1.
// 2. Convert to radians as hi + lo, a double-double product with π/180, so the
//    conversion adds well under an ulp of error.
// 3. Evaluate fdlibm's kernels on [0, π/4], under an ulp of error.

// Coefficients of fdlibm's __kernel_sin and __kernel_cos (k_sin.c, k_cos.c;
// Copyright (C) 1993 by Sun Microsystems, Inc. Developed at SunPro, a Sun
// Microsystems, Inc. business. Permission to use, copy, modify, and distribute
// this software is freely granted, provided that this notice is preserved.)
// The kernels' structure follows FreeBSD's msun versions of the same files.
let private S1 = -1.66666666666666324348e-01 // 0xBFC55555 55555549
let private S2 = 8.33333333332248946124e-03 // 0x3F811111 1110F8A6
let private S3 = -1.98412698298579493134e-04 // 0xBF2A01A0 19C161D5
let private S4 = 2.75573137070700676789e-06 // 0x3EC71DE3 57B1FE7D
let private S5 = -2.50507602534068634195e-08 // 0xBE5AE5E6 8A2B9CEB
let private S6 = 1.58969099521155010221e-10 // 0x3DE5D93A 5ACFD57C
let private C1 = 4.16666666666666019037e-02 // 0x3FA55555 5555554C
let private C2 = -1.38888888888741095749e-03 // 0xBF56C16C 16C15177
let private C3 = 2.48015872894767294178e-05 // 0x3EFA01A0 19CB1590
let private C4 = -2.75573143513906633035e-07 // 0xBE927E4F 809C52AD
let private C5 = 2.08757232129817482790e-09 // 0x3E21EE9E BDB4B1C4
let private C6 = -1.13596475577881948265e-11 // 0xBDA8FAE9 BE8838D4

// Coefficients of fdlibm's __kernel_tan (k_tan.c; Copyright 2004 Sun
// Microsystems, Inc. All Rights Reserved. Permission to use, copy, modify, and
// distribute this software is freely granted, provided that this notice is
// preserved.) Transcribed from FreeBSD's lib/msun/src/k_tan.c.
let private T0 = 3.33333333333334091986e-01 // 0x3FD55555 55555563
let private T1 = 1.33333333333201242699e-01 // 0x3FC11111 1110FE7A
let private T2 = 5.39682539762260521377e-02 // 0x3FABA1BA 1BB341FE
let private T3 = 2.18694882948595424599e-02 // 0x3F9664F4 8406D637
let private T4 = 8.86323982359930005737e-03 // 0x3F8226E3 E96E8493
let private T5 = 3.59207910759131235356e-03 // 0x3F6D6D22 C9560328
let private T6 = 1.45620945432529025516e-03 // 0x3F57DBC8 FEE08315
let private T7 = 5.88041240820264096874e-04 // 0x3F4344D8 F2F26501
let private T8 = 2.46463134818469906812e-04 // 0x3F3026F7 1A8D1068
let private T9 = 7.81794442939557092300e-05 // 0x3F147E88 A03792A6
let private T10 = 7.14072491382608190305e-05 // 0x3F12B80F 32F0A7E9
let private T11 = -1.85586374855275456654e-05 // 0xBEF375CB DB605373
let private T12 = 2.59073051863633712884e-05 // 0x3EFB2A70 74BF7AD4
let private Pio4 = 7.85398163397448278999e-01 // 0x3FE921FB 54442D18
let private Pio4Lo = 3.06161699786838301793e-17 // 0x3C81A626 33145C07

/// About 0.6744 (high word 0x3FE59428): above it, __kernel_tan works on π/4 − x.
let private TanReflect = BitConverter.Int64BitsToDouble 0x3FE5942800000000L

/// π/180 = PiOver180Hi + PiOver180Lo, to about 2^-106.
let private PiOver180Hi = 0.017453292519943295 // 0x3F91DF46 A2529D39
let private PiOver180Lo = 2.9486522708701687e-19 // 0x3C15C1D8 BECDD291

/// PiOver180Hi split into two halves of at most 26 bits (Veltkamp), so their
/// products with the halves of a split x are exact.
let private PiOver180HiHead = 0.01745329238474369
let private PiOver180HiTail = 1.3519960498364902e-10

/// sin(hi + lo) for |hi + lo| <= π/4, with |lo| about half an ulp of hi.
let inline private kernelSin (hi: float) (lo: float) =
    let z = hi * hi
    let w = z * z
    let r = S2 + z * (S3 + z * S4) + z * w * (S5 + z * S6)
    let v = z * hi
    hi - ((z * (0.5 * lo - v * r) - lo) - v * S1)

/// cos(hi + lo) for |hi + lo| <= π/4, with |lo| about half an ulp of hi.
let inline private kernelCos (hi: float) (lo: float) =
    let z = hi * hi
    let w = z * z
    let r = z * (C1 + z * (C2 + z * C3)) + w * w * (C4 + z * (C5 + z * C6))
    let hz = 0.5 * z
    let w = 1.0 - hz
    w + (((1.0 - w) - hz) + (z * r - hi * lo))

/// The double with its low 32 bits cleared (fdlibm's SET_LOW_WORD(x, 0)).
let inline private clearLow (x: float) =
    BitConverter.Int64BitsToDouble(BitConverter.DoubleToInt64Bits x &&& 0xFFFFFFFF00000000L)

/// tan(hi + lo) when iy = 1, -1/tan(hi + lo) when iy = -1, for 0 < hi + lo <= π/4,
/// with |lo| about half an ulp of hi. fdlibm's __kernel_tan, for positive x.
let private kernelTan (hi: float) (lo: float) (iy: int) =
    let reflect = hi >= TanReflect
    // tan(π/4 - x) = (1 - tan x) / (1 + tan x): evaluate the polynomial on π/4 - x.
    let x, y = if reflect then (Pio4 - hi) + (Pio4Lo - lo), 0.0 else hi, lo
    let z = x * x
    let w = z * z
    let r = T1 + w * (T3 + w * (T5 + w * (T7 + w * (T9 + w * T11))))
    let v = z * (T2 + w * (T4 + w * (T6 + w * (T8 + w * (T10 + w * T12)))))
    let s = z * x
    let r = y + z * (s * (r + v) + y)
    let r = r + T0 * s
    let w = x + r

    if reflect then
        let v = float iy
        v - 2.0 * (x - (w * w / (w + v) - r))
    elif iy = 1 then
        w
    else
        // -1 / (x + r), accurately: z + v = x + r with z's low word cleared.
        let z = clearLow w
        let v = r - (z - x)
        let a = -1.0 / w
        let t = clearLow a
        let s = 1.0 + t * z
        t + a * (s + t * v)

/// Below this angle (2^-900 degrees), Dekker's partial products in toRadians
/// could underflow, and its error term would no longer be exact.
let private Tiny = Math.ScaleB(1.0, -900)

/// x degrees (Tiny <= x <= 45) in radians, as an unevaluated sum hi + lo.
let inline private toRadians (x: float) =
    let hi = x * PiOver180Hi
    // Dekker's product: x = xh + xl exactly, and err = x * PiOver180Hi - hi exactly.
    let t = 134217729.0 * x // 2^27 + 1
    let xh = t - (t - x)
    let xl = x - xh

    let err =
        ((xh * PiOver180HiHead - hi) + xh * PiOver180HiTail + xl * PiOver180HiHead)
        + xl * PiOver180HiTail

    struct (hi, err + x * PiOver180Lo)

/// Reduces a finite angle in degrees: |a| = 360 n + 90 k + x, with the quadrant k
/// in 0..3 and x in [0, 90). Exact: a % 360 is exact (IEEE remainder), and each
/// r - 90k is an exact subtraction (Sterbenz).
let inline private reduce (a: float) =
    let r = abs a
    // % calls into the runtime (fmod). Its result is exact by definition, so every
    // platform agrees on it, but most angles are already below 360: skip the call.
    let r = if r < 360.0 then r else r % 360.0

    if r < 90.0 then struct (0, r)
    elif r < 180.0 then struct (1, r - 90.0)
    elif r < 270.0 then struct (2, r - 180.0)
    else struct (3, r - 270.0)

/// Sine and cosine of an angle in degrees, with the same bits on every
/// platform, within an ulp of the exact values. Exact at multiples of 90°
/// (0 is +0), odd and even exactly. NaN for an infinite or NaN angle.
let sinCosDeg (a: float) : struct (float * float) =
    if not (Double.IsFinite a) then
        struct (nan, nan)
    else
        let struct (k, x) = reduce a

        let struct (sx, cx) =
            if x < Tiny then
                // sin x = x π/180 to far beyond double precision (the next term is
                // smaller by a factor of about 10^-540), and cos x = 1. A single
                // product is within 0.66 ulp (0.5 for its rounding, 0.15 for the missing
                // PiOver180Lo), subnormal results included.
                struct (x * PiOver180Hi, 1.0)
            elif x <= 45.0 then
                let struct (hi, lo) = toRadians x
                struct (kernelSin hi lo, kernelCos hi lo)
            else
                // sin x = cos(90 - x), and 90 - x is exact.
                let struct (hi, lo) = toRadians (90.0 - x)
                struct (kernelCos hi lo, kernelSin hi lo)

        let struct (s, c) =
            match k with
            | 0 -> struct (sx, cx)
            | 1 -> struct (cx, -sx)
            | 2 -> struct (-sx, -cx)
            | _ -> struct (-cx, sx)

        let s = if a < 0.0 then -s else s
        // + 0.0 turns -0 into +0, so exact zeros are always +0.
        struct (s + 0.0, c + 0.0)

/// Sine of an angle in degrees (see sinCosDeg).
let sinDeg (a: float) =
    let struct (s, _) = sinCosDeg a
    s

/// Cosine of an angle in degrees (see sinCosDeg).
let cosDeg (a: float) =
    let struct (_, c) = sinCosDeg a
    c

/// Tangent of an angle in degrees, with the same bits on every platform, within
/// an ulp of the exact value. Exact at multiples of 90°: 0 at multiples of 180°,
/// and at the poles the sign of sin / cos with cos = +0 (tan 90 = +∞, tan 270 =
/// tan -90 = -∞). Odd exactly. NaN for an infinite or NaN angle.
let tanDeg (a: float) =
    if not (Double.IsFinite a) then
        nan
    else
        let struct (k, x) = reduce a
        // tan(90k + x) is tan x for an even k, and -1/tan x for an odd k.
        let odd = k &&& 1 = 1

        let t =
            if x = 0.0 then
                if not odd then 0.0
                elif k = 1 then infinity
                else -infinity
            else
                // With y = 90 - x (exact) when x > 45: tan x = -(-1/tan y) and
                // -1/tan x = -tan y.
                let swapped = x > 45.0
                let y = if swapped then 90.0 - x else x
                let iy = if odd = swapped then 1 else -1

                let value =
                    if y < Tiny then
                        // Only reached for even k and no swap (iy = 1): see sinCosDeg.
                        let t = y * PiOver180Hi
                        if iy = 1 then t else -1.0 / t
                    else
                        let struct (hi, lo) = toRadians y
                        kernelTan hi lo iy

                if swapped then -value else value

        let t = if a < 0.0 then -t else t
        // + 0.0 turns -0 into +0.
        t + 0.0

// Natural exponential and logarithm, computed with IEEE-754 + - * / and bit
// manipulation only (language.md §4.1, v0.3-organs-animation.md §2.2), so they
// produce identical bits on Linux, Windows, and Windows Native AOT.

// Coefficients of fdlibm's __ieee754_exp (e_exp.c; Copyright (C) 2004 by Sun
// Microsystems, Inc. All rights reserved. Permission to use, copy, modify, and
// distribute this software is freely granted, provided that this notice is
// preserved.)
let private ExpOThreshold = 7.09782712893383973096e+02 // 0x40862E42 FEFA39EF
let private ExpUThreshold = -7.45133219101941108420e+02 // 0xC0874910 D52D3051
let private Ln2HiPos = 6.93147180369123816490e-01 // 0x3FE62E42 FEE00000
let private Ln2HiNeg = -6.93147180369123816490e-01 // 0xBFE62E42 FEE00000
let private Ln2LoPos = 1.90821492927058770002e-10 // 0x3DEA39EF 35793C76
let private Ln2LoNeg = -1.90821492927058770002e-10 // 0xBDEA39EF 35793C76
let private InvLn2 = 1.44269504088896338700e+00 // 0x3FF71547 652B82FE
let private ExpP1 = 1.66666666666666019037e-01 // 0x3FC55555 5555553E
let private ExpP2 = -2.77777777770155933842e-03 // 0xBF66C16C 16BEBD93
let private ExpP3 = 6.61375632143793436117e-05 // 0x3F11566A AF25DE2C
let private ExpP4 = -1.65339022054652515390e-06 // 0xBEBBBD41 C5D26BF1
let private ExpP5 = 4.13813679705723846039e-08 // 0x3E663769 72BEA4D0
let private TwoM1000 = BitConverter.Int64BitsToDouble 0x0170000000000000L // 2^-1000
let private Two512 = BitConverter.Int64BitsToDouble 0x5FF0000000000000L // 2^512

// Coefficients of fdlibm's __ieee754_log (e_log.c; Copyright (C) 1993 by Sun
// Microsystems, Inc. Developed at SunPro, a Sun Microsystems, Inc. business.
// Permission to use, copy, modify, and distribute this software is freely
// granted, provided that this notice is preserved.)
let private Two54 = 18014398509481984.0 // 0x43500000 00000000 (2^54)
let private Lg1 = 6.666666666666735130e-01 // 0x3FE55555 55555593
let private Lg2 = 3.999999999940941908e-01 // 0x3FD99999 9997FA04
let private Lg3 = 2.857142874366239149e-01 // 0x3FD24924 94229359
let private Lg4 = 2.222219843214978396e-01 // 0x3FCC71C5 1D8E78AF
let private Lg5 = 1.818357216161805012e-01 // 0x3FC74664 96CB03DE
let private Lg6 = 1.531383769920937332e-01 // 0x3FC39A09 D078C69F
let private Lg7 = 1.479819860511658591e-01 // 0x3FC2F112 DF3E5244

/// Natural exponential e^x, with the same bits on every platform, within one
/// ulp of the exact value. Exact at 0 -> 1, -inf -> 0, +inf -> +inf, NaN -> NaN.
let exp (x: float) : float =
    let bits = BitConverter.DoubleToInt64Bits x
    let hx = int32 (bits >>> 32)
    let xsb = (uint32 hx) >>> 31
    let hxAbs = hx &&& 0x7fffffff
    let lx = uint32 (bits &&& 0xffffffffL)

    if hxAbs >= 0x7ff00000 then
        if ((hxAbs &&& 0xfffff) ||| int32 lx) <> 0 then
            nan
        elif xsb = 0u then
            infinity
        else
            0.0
    elif x > ExpOThreshold then
        infinity
    elif x < ExpUThreshold then
        0.0
    elif hxAbs < 0x3e300000 then
        // |x| < 2^-28: exp(x) = 1 + x within 0.51 ulp; exact for ±0 -> 1.0.
        1.0 + x
    else
        let k, hi, lo =
            if hxAbs > 0x3fd62e42 then
                // |x| > 0.5 * ln 2
                if hxAbs < 0x3ff0a2b2 then
                    // |x| < 1.5 * ln 2
                    let hi = x - (if xsb = 0u then Ln2HiPos else Ln2HiNeg)
                    let lo = if xsb = 0u then Ln2LoPos else Ln2LoNeg
                    let k = if xsb = 0u then 1 else -1
                    k, hi, lo
                else
                    let half = if xsb = 0u then 0.5 else -0.5
                    let k = int (InvLn2 * x + half)
                    let t = float k
                    k, x - t * Ln2HiPos, t * Ln2LoPos
            else
                0, x, 0.0

        let r = hi - lo
        let t = r * r
        let c = r - t * (ExpP1 + t * (ExpP2 + t * (ExpP3 + t * (ExpP4 + t * ExpP5))))

        let y =
            if k = 0 then
                1.0 - ((r * c) / (c - 2.0) - r)
            else
                1.0 - ((lo - (r * c) / (2.0 - c)) - hi)

        if k = 0 then
            y
        elif k >= -1021 then
            if k = 1024 then
                (y * Two512) * Two512
            else
                BitConverter.Int64BitsToDouble(BitConverter.DoubleToInt64Bits y + (int64 k <<< 52))
        else
            let scaled =
                BitConverter.Int64BitsToDouble(BitConverter.DoubleToInt64Bits y + (int64 (k + 1000) <<< 52))

            scaled * TwoM1000

/// Natural logarithm ln(x), with the same bits on every platform, within one
/// ulp of the exact value. Exact at 1 -> 0, ±0 -> -inf, +inf -> +inf, x < 0 or NaN -> NaN.
let log (x: float) : float =
    let bits = BitConverter.DoubleToInt64Bits x
    let hx = int32 (bits >>> 32)
    let lx = uint32 (bits &&& 0xffffffffL)

    if ((hx &&& 0x7fffffff) ||| int32 lx) = 0 then
        -infinity
    elif hx < 0 then
        nan
    elif hx >= 0x7ff00000 then
        if ((hx &&& 0xfffff) ||| int32 lx) <> 0 then
            nan
        else
            infinity
    else
        let mutable k = 0
        let mutable hx = hx
        let mutable lx = lx

        if hx < 0x00100000 then
            // Subnormal: normalize into normal range by multiplying by 2^54.
            k <- -54
            let scaledBits = BitConverter.DoubleToInt64Bits(x * Two54)
            hx <- int32 (scaledBits >>> 32)
            lx <- uint32 (scaledBits &&& 0xffffffffL)

        k <- k + (hx >>> 20) - 1023
        hx <- hx &&& 0x000fffff
        let i = (hx + 0x95f64) &&& 0x100000
        let xNorm = BitConverter.Int64BitsToDouble((int64 (hx ||| (i ^^^ 0x3ff00000)) <<< 32) ||| int64 lx)
        k <- k + (i >>> 20)
        let f = xNorm - 1.0

        if (0x000fffff &&& (2 + hx)) < 3 then
            // |f| < 2^-20: x is very close to a power of 2.
            if f = 0.0 then
                if k = 0 then
                    0.0
                else
                    let dk = float k
                    dk * Ln2HiPos + dk * Ln2LoPos
            else
                let r = f * f * (0.5 - 0.33333333333333333 * f)

                if k = 0 then
                    f - r
                else
                    let dk = float k
                    dk * Ln2HiPos - ((r - dk * Ln2LoPos) - f)
        else
            let s = f / (2.0 + f)
            let dk = float k
            let z = s * s
            let ii = hx - 0x6147a
            let w = z * z
            let jj = 0x6b851 - hx
            let t1 = w * (Lg2 + w * (Lg4 + w * Lg6))
            let t2 = z * (Lg1 + w * (Lg3 + w * (Lg5 + w * Lg7)))
            let r = t2 + t1

            if (ii ||| jj) > 0 then
                let hfsq = 0.5 * f * f

                if k = 0 then
                    f - (hfsq - s * (hfsq + r))
                else
                    dk * Ln2HiPos - ((hfsq - (s * (hfsq + r) + dk * Ln2LoPos)) - f)
            else if k = 0 then
                f - s * (f - r)
            else
                dk * Ln2HiPos - ((s * (f - r) - dk * Ln2LoPos) - f)

let private fmt (v: float) =
    v.ToString("R", CultureInfo.InvariantCulture)

// Inverse trig (atan, atan2, asin, acos) and pow, computed with IEEE-754
// + - * / sqrt and bit manipulation only (v1.0-P1 §5.1).

/// 180/π = RadToDegHi + RadToDegLo, to about 2^-106.
let private RadToDegHi = BitConverter.Int64BitsToDouble 0x404CA5DC1A63C1F8L
let private RadToDegLo = BitConverter.Int64BitsToDouble 0xBCE1E7AB456405F9L

/// RadToDegHi split into two Veltkamp halves (<= 26 bits each) for exact Dekker product.
let private RadToDegHiHead = BitConverter.Int64BitsToDouble 0x404CA5DC18000000L
let private RadToDegHiTail = BitConverter.Int64BitsToDouble 0x3E931E0FC0000000L

let private Pio2Hi = BitConverter.Int64BitsToDouble 0x3FF921FB54442D18L
let private Pio2Lo = BitConverter.Int64BitsToDouble 0x3C91A62633145C07L
let private PiHi = BitConverter.Int64BitsToDouble 0x400921FB54442D18L
let private PiLo = BitConverter.Int64BitsToDouble 0x3CA1A62633145C07L

/// Knuth TwoSum: exact `a + b = s + e` without ordering assumptions.
let inline private twoSum (a: float) (b: float) : struct (float * float) =
    let s = a + b
    let v = s - a
    struct (s, (a - (s - v)) + (b - v))

/// FastTwoSum: exact `a + b = s + e` when `|a| >= |b|`.
let inline private fastTwoSum (a: float) (b: float) : struct (float * float) =
    let s = a + b
    struct (s, (a - s) + b)

/// Converts a radian double-double `hi + lo` (|hi| <= π, |lo| << |hi|) to degrees
/// with double-double multiplication so exact special angles hit exact doubles.
let inline private radDDToDeg (hi: float) (lo: float) : float =
    if abs hi < Tiny then
        hi * RadToDegHi
    else
        let p = hi * RadToDegHi
        let t = 134217729.0 * hi // 2^27 + 1
        let xh = t - (t - hi)
        let xl = hi - xh

        let err =
            ((xh * RadToDegHiHead - p) + xh * RadToDegHiTail + xl * RadToDegHiHead)
            + xl * RadToDegHiTail

        p + (err + hi * RadToDegLo + lo * RadToDegHi)

// Coefficients of fdlibm's atan (s_atan.c; Copyright (C) 1993 by Sun
// Microsystems, Inc. Developed at SunPro, a Sun Microsystems, Inc. business.
// Permission to use, copy, modify, and distribute this software is freely
// granted, provided that this notice is preserved.)
let private AtanHi0 = BitConverter.Int64BitsToDouble 0x3FDDAC670561BB4FL // atan(0.5) hi
let private AtanHi1 = BitConverter.Int64BitsToDouble 0x3FE921FB54442D18L // atan(1.0) hi
let private AtanHi2 = BitConverter.Int64BitsToDouble 0x3FEF730BD281F69BL // atan(1.5) hi
let private AtanHi3 = BitConverter.Int64BitsToDouble 0x3FF921FB54442D18L // atan(inf) hi = pi/2
let private AtanLo0 = BitConverter.Int64BitsToDouble 0x3C7A2B7F222F65E2L // atan(0.5) lo
let private AtanLo1 = BitConverter.Int64BitsToDouble 0x3C81A62633145C07L // atan(1.0) lo
let private AtanLo2 = BitConverter.Int64BitsToDouble 0x3C7007887AF0CBBFL // atan(1.5) lo
let private AtanLo3 = BitConverter.Int64BitsToDouble 0x3C91A62633145C07L // atan(inf) lo

let private AT0 = BitConverter.Int64BitsToDouble 0x3FD555555555550DL
let private AT1 = BitConverter.Int64BitsToDouble 0xBFC999999998EBC4L
let private AT2 = BitConverter.Int64BitsToDouble 0x3FC24924920083FFL
let private AT3 = BitConverter.Int64BitsToDouble 0xBFBC71C6FE231671L
let private AT4 = BitConverter.Int64BitsToDouble 0x3FB745CDC54C206EL
let private AT5 = BitConverter.Int64BitsToDouble 0xBFB3B0F2AF749A6DL
let private AT6 = BitConverter.Int64BitsToDouble 0x3FB10D66A0D03D51L
let private AT7 = BitConverter.Int64BitsToDouble 0xBFADDE2D52DEFD9AL
let private AT8 = BitConverter.Int64BitsToDouble 0x3FA97B4B24760DEBL
let private AT9 = BitConverter.Int64BitsToDouble 0xBFA2B4442C6A6C2FL
let private AT10 = BitConverter.Int64BitsToDouble 0x3F90AD3AE322DA11L

/// Core fdlibm `atan(x)` in radians, returning a double-double `(hi, lo)`.
let private atanRadDD (x: float) : struct (float * float) =
    let bits = BitConverter.DoubleToInt64Bits x
    let hx = int32 (bits >>> 32)
    let ix = hx &&& 0x7fffffff
    let lx = uint32 (bits &&& 0xffffffffL)

    if ix >= 0x44100000 then
        // |x| >= 2^66, ±inf, or NaN
        if ix > 0x7ff00000 || (ix = 0x7ff00000 && lx <> 0u) then
            struct (nan, 0.0)
        elif hx > 0 then
            struct (AtanHi3, AtanLo3)
        else
            struct (-AtanHi3, -AtanLo3)
    elif ix < 0x3fdc0000 then
        // |x| < 7/16
        if ix < 0x3e200000 then
            // |x| < 2^-29: atan(x) = x well beyond double-double precision
            struct (x, 0.0)
        else
            let z = x * x
            let w = z * z
            let s1 = z * (AT0 + w * (AT2 + w * (AT4 + w * (AT6 + w * (AT8 + w * AT10)))))
            let s2 = w * (AT1 + w * (AT3 + w * (AT5 + w * (AT7 + w * AT9))))
            fastTwoSum x -(x * (s1 + s2))
    else
        let ax = abs x

        let struct (id, axReduced) =
            if ix < 0x3ff30000 then
                // |x| < 19/16
                if ix < 0x3fe60000 then
                    struct (0, (2.0 * ax - 1.0) / (2.0 + ax))
                else
                    struct (1, (ax - 1.0) / (ax + 1.0))
            elif ix < 0x40038000 then
                // |x| < 39/16
                struct (2, (ax - 1.5) / (1.0 + 1.5 * ax))
            else
                struct (3, -1.0 / ax)

        let z = axReduced * axReduced
        let w = z * z
        let s1 = z * (AT0 + w * (AT2 + w * (AT4 + w * (AT6 + w * (AT8 + w * AT10)))))
        let s2 = w * (AT1 + w * (AT3 + w * (AT5 + w * (AT7 + w * AT9))))
        let t = axReduced * (s1 + s2)

        let struct (hi0, lo0) =
            match id with
            | 0 -> struct (AtanHi0, AtanLo0)
            | 1 -> struct (AtanHi1, AtanLo1)
            | 2 -> struct (AtanHi2, AtanLo2)
            | _ -> struct (AtanHi3, AtanLo3)

        let struct (sHi, sLo) = twoSum hi0 axReduced
        let rLo = sLo + (lo0 - t)

        if hx < 0 then
            struct (-sHi, -rLo)
        else
            struct (sHi, rLo)

/// Arctangent of `x` in degrees, in `[-90°, 90°]`, bit-identical across platforms.
/// Exact at `0` (`±0`), `±1` (`±45°`), and `±∞` (`±90°`).
let atanDeg (x: float) : float =
    let struct (hi, lo) = atanRadDD x
    if Double.IsNaN hi then nan else radDDToDeg hi lo

/// Two-argument arctangent `atan2(y, x)` in degrees, in `[-180°, 180°]`,
/// following SunPro/FreeBSD `e_atan2.c`, bit-identical across platforms.
let atan2Deg (y: float) (x: float) : float =
    let xBits = BitConverter.DoubleToInt64Bits x
    let yBits = BitConverter.DoubleToInt64Bits y
    let hx = int32 (xBits >>> 32)
    let lx = uint32 (xBits &&& 0xffffffffL)
    let hy = int32 (yBits >>> 32)
    let ly = uint32 (yBits &&& 0xffffffffL)
    let ix = hx &&& 0x7fffffff
    let iy = hy &&& 0x7fffffff

    if
        ix > 0x7ff00000
        || (ix = 0x7ff00000 && lx <> 0u)
        || iy > 0x7ff00000
        || (iy = 0x7ff00000 && ly <> 0u)
    then
        nan
    elif hx = 0x3ff00000 && lx = 0u then
        atanDeg y
    else
        let m = ((int32 ((uint32 hy) >>> 31)) &&& 1) ||| ((int32 ((uint32 hx) >>> 30)) &&& 2)

        if (iy ||| int32 ly) = 0 then
            // y = ±0
            match m with
            | 0
            | 1 -> y
            | 2 -> 180.0
            | _ -> -180.0
        elif (ix ||| int32 lx) = 0 then
            // x = ±0, y != 0
            if hy < 0 then -90.0 else 90.0
        elif ix = 0x7ff00000 then
            // x = ±inf
            if iy = 0x7ff00000 then
                match m with
                | 0 -> 45.0
                | 1 -> -45.0
                | 2 -> 135.0
                | _ -> -135.0
            else
                match m with
                | 0 -> 0.0
                | 1 -> -0.0
                | 2 -> 180.0
                | _ -> -180.0
        elif iy = 0x7ff00000 then
            // y = ±inf, x finite
            if hy < 0 then -90.0 else 90.0
        else
            let k = (iy - ix) >>> 20

            if k > 60 then
                // |y/x| > 2^60 -> ±90°
                if (m &&& 1) = 0 then 90.0 else -90.0
            elif hx < 0 && k < -60 then
                // |y/x| < 2^-60 and x < 0 -> ±180°
                if m = 2 then 180.0 else -180.0
            else
                let struct (zHi, zLo) = atanRadDD (abs (y / x))

                match m with
                | 0 -> radDDToDeg zHi zLo
                | 1 -> radDDToDeg -zHi -zLo
                | 2 ->
                    let struct (sHi, sLo) = twoSum PiHi -zHi
                    radDDToDeg sHi (sLo + (PiLo - zLo))
                | _ ->
                    let struct (sHi, sLo) = twoSum PiHi -zHi
                    -(radDDToDeg sHi (sLo + (PiLo - zLo)))

// Coefficients of fdlibm's __ieee754_asin / __ieee754_acos (e_asin.c, e_acos.c;
// Copyright (C) 1993 by Sun Microsystems, Inc. Developed at SunPro, a Sun
// Microsystems, Inc. business. Permission to use, copy, modify, and distribute
// this software is freely granted, provided that this notice is preserved.)
let private PS0 = BitConverter.Int64BitsToDouble 0x3FC5555555555555L
let private PS1 = BitConverter.Int64BitsToDouble 0xBFD4D61203EB6F7DL
let private PS2 = BitConverter.Int64BitsToDouble 0x3FC9C1550E884455L
let private PS3 = BitConverter.Int64BitsToDouble 0xBFA48228B5688F3BL
let private PS4 = BitConverter.Int64BitsToDouble 0x3F49EFE07501B288L
let private PS5 = BitConverter.Int64BitsToDouble 0x3F023DE10DFDF709L
let private QS1 = BitConverter.Int64BitsToDouble 0xC0033A271C8A2D4BL
let private QS2 = BitConverter.Int64BitsToDouble 0x40002AE59C598AC8L
let private QS3 = BitConverter.Int64BitsToDouble 0xBFE6066C1B8D0159L
let private QS4 = BitConverter.Int64BitsToDouble 0x3FB3B8C5B12E9282L

let inline private asinRational (z: float) : float =
    let p = z * (PS0 + z * (PS1 + z * (PS2 + z * (PS3 + z * (PS4 + z * PS5)))))
    let q = 1.0 + z * (QS1 + z * (QS2 + z * (QS3 + z * QS4)))
    p / q

/// Arcsine of `x` in degrees, in `[-90°, 90°]`, bit-identical across platforms.
/// Exact at `0` (`±0`), `±0.5` (`±30°`), `±1` (`±90°`). Returns `NaN` for `|x| > 1`.
let asinDeg (x: float) : float =
    let bits = BitConverter.DoubleToInt64Bits x
    let hx = int32 (bits >>> 32)
    let ix = hx &&& 0x7fffffff
    let lx = uint32 (bits &&& 0xffffffffL)

    if ix >= 0x3ff00000 then
        if ix = 0x3ff00000 && lx = 0u then
            if hx > 0 then 90.0 else -90.0
        else
            nan
    elif ix < 0x3fe00000 then
        // |x| < 0.5
        if ix < 0x3e200000 then
            // |x| < 2^-29
            radDDToDeg x 0.0
        else
            let w = asinRational (x * x)
            let struct (hi, lo) = fastTwoSum x (x * w)
            radDDToDeg hi lo
    else
        // 0.5 <= |x| < 1
        let t = (1.0 - abs x) * 0.5
        let r = asinRational t
        let s = sqrt t

        let degVal =
            if ix >= 0x3fef3333 then
                // |x| >= 0.975
                let struct (hi, lo) = twoSum Pio2Hi (-2.0 * s)
                radDDToDeg hi (lo + (Pio2Lo - 2.0 * (s * r)))
            else
                let w = clearLow s
                let c = (t - w * w) / (s + w)
                let struct (hi, lo) = twoSum Pio2Hi (-2.0 * w)
                radDDToDeg hi (lo + (Pio2Lo - 2.0 * (s * r + c)))

        if hx > 0 then degVal else -degVal

/// Arccosine of `x` in degrees, in `[0°, 180°]`, bit-identical across platforms.
/// Exact at `1` (`0°`), `0.5` (`60°`), `0` (`90°`), `-0.5` (`120°`), `-1` (`180°`).
/// Returns `NaN` for `|x| > 1`.
let acosDeg (x: float) : float =
    let bits = BitConverter.DoubleToInt64Bits x
    let hx = int32 (bits >>> 32)
    let ix = hx &&& 0x7fffffff
    let lx = uint32 (bits &&& 0xffffffffL)

    if ix >= 0x3ff00000 then
        if ix = 0x3ff00000 && lx = 0u then
            if hx > 0 then 0.0 else 180.0
        else
            nan
    elif ix < 0x3fe00000 then
        // |x| < 0.5
        if ix <= 0x3c600000 then
            90.0
        else
            let r = asinRational (x * x)
            let struct (hi, lo) = fastTwoSum Pio2Hi -x
            radDDToDeg hi (lo + (Pio2Lo - x * r))
    elif hx < 0 then
        // -1 < x <= -0.5
        let z = (1.0 + x) * 0.5
        let r = asinRational z
        let s = sqrt z
        let df = clearLow s
        let c = (z - df * df) / (s + df)
        let w = r * s + c
        let struct (hi, lo) = twoSum PiHi (-2.0 * df)
        radDDToDeg hi (lo + (PiLo - 2.0 * w))
    else
        // 0.5 <= x < 1
        let z = (1.0 - x) * 0.5
        let s = sqrt z
        let df = clearLow s
        let c = (z - df * df) / (s + df)
        let r = asinRational z
        let w = r * s + c
        let struct (hi, lo) = fastTwoSum (2.0 * df) (2.0 * w)
        radDDToDeg hi lo

// Coefficients of fdlibm's __ieee754_pow (e_pow.c; Copyright (C) 2004 by Sun
// Microsystems, Inc. All rights reserved. Permission to use, copy, modify, and
// distribute this software is freely granted, provided that this notice is
// preserved.) Follows FreeBSD msun's lib/msun/src/e_pow.c.
let private Two53 = 9007199254740992.0 // 0x43400000 00000000 (2^53)
let private PowDpH1 = BitConverter.Int64BitsToDouble 0x3FE2B80340000000L
let private PowDpL1 = BitConverter.Int64BitsToDouble 0x3E4CFDEB43CFD006L
let private PowL1 = BitConverter.Int64BitsToDouble 0x3FE3333333333303L
let private PowL2 = BitConverter.Int64BitsToDouble 0x3FDB6DB6DB6FABFFL
let private PowL3 = BitConverter.Int64BitsToDouble 0x3FD55555518F264DL
let private PowL4 = BitConverter.Int64BitsToDouble 0x3FD17460A91D4101L
let private PowL5 = BitConverter.Int64BitsToDouble 0x3FCD864A93C9DB65L
let private PowL6 = BitConverter.Int64BitsToDouble 0x3FCA7E284A454EEFL
let private PowLg2 = BitConverter.Int64BitsToDouble 0x3FE62E42FEFA39EFL
let private PowLg2H = BitConverter.Int64BitsToDouble 0x3FE62E4300000000L
let private PowLg2L = BitConverter.Int64BitsToDouble 0xBE205C610CA86C39L
let private PowOvt = BitConverter.Int64BitsToDouble 0x3C971547652B82FEL
let private PowCp = BitConverter.Int64BitsToDouble 0x3FEEC709DC3A03FDL
let private PowCpH = BitConverter.Int64BitsToDouble 0x3FEEC709E0000000L
let private PowCpL = BitConverter.Int64BitsToDouble 0xBE3E2FE0145B01F5L
let private PowIvln2 = BitConverter.Int64BitsToDouble 0x3FF71547652B82FEL
let private PowIvln2H = BitConverter.Int64BitsToDouble 0x3FF7154760000000L
let private PowIvln2L = BitConverter.Int64BitsToDouble 0x3E54AE0BF85DDF44L

/// Scales a positive normal double `z` (near 1) by `2^n` using pure bit ops
/// and `Two512`/`TwoM1000`, matching `exp`.
let inline private scalePow2 (z: float) (n: int) : float =
    if n > 1023 then
        if n = 1024 then
            (z * Two512) * Two512
        else
            infinity
    elif n >= -1021 then
        BitConverter.Int64BitsToDouble(BitConverter.DoubleToInt64Bits z + (int64 n <<< 52))
    elif n >= -1075 then
        let scaled =
            BitConverter.Int64BitsToDouble(BitConverter.DoubleToInt64Bits z + (int64 (n + 1000) <<< 52))

        scaled * TwoM1000
    else
        0.0

/// Exponentiation `x ^ y`, following SunPro/FreeBSD `msun` `e_pow.c` (< 1 ULP),
/// bit-identical across Linux, Windows, and Windows Native AOT.
let pow (x: float) (y: float) : float =
    let xBits = BitConverter.DoubleToInt64Bits x
    let yBits = BitConverter.DoubleToInt64Bits y
    let hx = int32 (xBits >>> 32)
    let lx = uint32 (xBits &&& 0xffffffffL)
    let hy = int32 (yBits >>> 32)
    let ly = uint32 (yBits &&& 0xffffffffL)
    let ix = hx &&& 0x7fffffff
    let iy = hy &&& 0x7fffffff

    // y = ±0 -> 1.0 (even when x is NaN)
    if (iy ||| int32 ly) = 0 then
        1.0
    // x = +1.0 -> 1.0 (even when y is NaN or ±inf)
    elif hx = 0x3ff00000 && lx = 0u then
        1.0
    // x or y is NaN -> NaN
    elif
        ix > 0x7ff00000
        || (ix = 0x7ff00000 && lx <> 0u)
        || iy > 0x7ff00000
        || (iy = 0x7ff00000 && ly <> 0u)
    then
        nan
    else
        // Determine whether y is an odd (1), even (2), or non-integer (0) when x < 0.
        let yisint =
            if hx < 0 then
                if iy >= 0x43400000 then
                    // |y| >= 2^53: every IEEE double is an even integer
                    2
                elif iy >= 0x3ff00000 then
                    let k = (iy >>> 20) - 0x3ff

                    if k > 20 then
                        let j = ly >>> (52 - k)
                        if (j <<< (52 - k)) = ly then 2 - int (j &&& 1u) else 0
                    elif ly = 0u then
                        let j = iy >>> (20 - k)
                        if (j <<< (20 - k)) = iy then 2 - int (j &&& 1) else 0
                    else
                        0
                else
                    0
            else
                0

        // Special values of y
        if ly = 0u && iy = 0x7ff00000 then
            // y = ±inf
            if ((ix - 0x3ff00000) ||| int32 lx) = 0 then
                // (-1)^(±inf) = 1.0 (IEEE-754-2008 / FreeBSD msun)
                1.0
            elif ix >= 0x3ff00000 then
                if hy >= 0 then infinity else 0.0
            elif hy < 0 then
                infinity
            else
                0.0
        elif ly = 0u && iy = 0x3ff00000 then
            // y = ±1
            if hy < 0 then 1.0 / x else x
        elif hy = 0x40000000 && ly = 0u then
            // y = 2
            x * x
        elif hy = 0x3fe00000 && ly = 0u && hx >= 0 then
            // y = 0.5, x >= +0
            sqrt x
        else
            let ax = abs x

            // Special values of x: ±inf, ±0, ±1
            if lx = 0u && (ix = 0x7ff00000 || ix = 0 || ix = 0x3ff00000) then
                let mutable z = ax

                if hy < 0 then
                    z <- 1.0 / z

                if hx < 0 then
                    if ((ix - 0x3ff00000) ||| yisint) = 0 then
                        // (-1)^non-int -> NaN
                        nan
                    elif yisint = 1 then
                        -z
                    else
                        z
                else
                    z
            elif hx < 0 && yisint = 0 then
                // finite negative x with non-integer y -> NaN
                nan
            else
                let s = if hx < 0 && yisint = 1 then -1.0 else 1.0

                // Compute (t1, t2) = log2(|x|)
                let mutable overflow = false
                let mutable underflow = false
                let mutable t1 = 0.0
                let mutable t2 = 0.0

                if iy > 0x41e00000 then
                    // |y| > 2^31
                    if iy > 0x43f00000 then
                        // |y| > 2^64 (always even -> s = 1)
                        if ix <= 0x3fefffff then
                            if hy < 0 then overflow <- true else underflow <- true
                        elif ix >= 0x3ff00000 then
                            if hy > 0 then overflow <- true else underflow <- true
                    elif ix < 0x3fefffff then
                        if hy < 0 then overflow <- true else underflow <- true
                    elif ix > 0x3ff00000 then
                        if hy > 0 then overflow <- true else underflow <- true
                    else
                        // |x - 1| < 2^-20: split t into (tH, tL) so PowIvln2H * tH is exact
                        // (t can have up to 33 significant bits while PowIvln2H has 24).
                        let t = ax - 1.0
                        let w = (t * t) * (0.5 - t * (0.3333333333333333333333 - t * 0.25))
                        let tH = clearLow t
                        let tL = t - tH
                        let u = PowIvln2H * tH
                        let v = (tL * PowIvln2H + t * PowIvln2L) - w * PowIvln2
                        t1 <- clearLow (u + v)
                        t2 <- v - (t1 - u)
                else
                    let mutable n = 0
                    let mutable axWork = ax
                    let mutable ixWork = ix
                    let mutable lxWork = lx

                    if ixWork < 0x00100000 then
                        // Subnormal x: scale up by 2^53
                        axWork <- axWork * Two53
                        n <- n - 53
                        let scaledBits = BitConverter.DoubleToInt64Bits axWork
                        ixWork <- int32 (scaledBits >>> 32)
                        lxWork <- uint32 (scaledBits &&& 0xffffffffL)

                    n <- n + ((ixWork >>> 20) - 0x3ff)
                    let j = ixWork &&& 0x000fffff
                    ixWork <- j ||| 0x3ff00000

                    let k =
                        if j < 0x0003988e then
                            // ax < sqrt(3/2)
                            0
                        elif j < 0x000bb67a then
                            // ax < sqrt(3)
                            1
                        else
                            n <- n + 1
                            ixWork <- ixWork - 0x00100000
                            0

                    axWork <- BitConverter.Int64BitsToDouble((int64 ixWork <<< 32) ||| int64 lxWork)
                    let bpK = if k = 0 then 1.0 else 1.5
                    let dpHK = if k = 0 then 0.0 else PowDpH1
                    let dpLK = if k = 0 then 0.0 else PowDpL1

                    let u = axWork - bpK
                    let v = 1.0 / (axWork + bpK)
                    let ss = u * v
                    let sH = clearLow ss
                    let tH = BitConverter.Int64BitsToDouble(int64 (((ixWork >>> 1) ||| 0x20000000) + 0x00080000 + (k <<< 18)) <<< 32)
                    let tL = axWork - (tH - bpK)
                    let sL = v * ((u - sH * tH) - sH * tL)
                    let s2 = ss * ss
                    let mutable r = s2 * s2 * (PowL1 + s2 * (PowL2 + s2 * (PowL3 + s2 * (PowL4 + s2 * (PowL5 + s2 * PowL6)))))
                    r <- r + sL * (sH + ss)
                    let s2 = sH * sH
                    let tH2 = clearLow (3.0 + s2 + r)
                    let tL2 = r - ((tH2 - 3.0) - s2)
                    let u2 = sH * tH2
                    let v2 = sL * tH2 + tL2 * ss
                    let pH = clearLow (u2 + v2)
                    let pL = v2 - (pH - u2)
                    let zH = PowCpH * pH
                    let zL = PowCpL * pH + pL * PowCp + dpLK
                    let t = float n
                    t1 <- clearLow (((zH + zL) + dpHK) + t)
                    t2 <- zL - (((t1 - t) - dpHK) - zH)

                if overflow then
                    s * infinity
                elif underflow then
                    s * 0.0
                else
                    // Split y into y1 + y2 and compute (p_h, p_l) = (y1 + y2) * (t1 + t2)
                    let y1 = clearLow y
                    let pL = (y - y1) * t1 + y * t2
                    let pH = y1 * t1
                    let z = pL + pH
                    let zBits = BitConverter.DoubleToInt64Bits z
                    let j = int32 (zBits >>> 32)
                    let i = uint32 (zBits &&& 0xffffffffL)

                    let finishPow2 (zBitsHi: int32) (pHIn: float) =
                        let aa = zBitsHi &&& 0x7fffffff
                        let mutable n = 0
                        let mutable pHAdj = pHIn

                        if aa > 0x3fe00000 then
                            let k = (aa >>> 20) - 0x3ff
                            let j2 = zBitsHi + (0x00100000 >>> (k + 1))
                            let k2 = ((j2 &&& 0x7fffffff) >>> 20) - 0x3ff
                            let t = BitConverter.Int64BitsToDouble(int64 (j2 &&& ~~~(0x000fffff >>> k2)) <<< 32)
                            let n0 = ((j2 &&& 0x000fffff) ||| 0x00100000) >>> (20 - k2)
                            n <- if j2 < 0 then -n0 else n0
                            pHAdj <- pHIn - t

                        let tRem = pL + pHAdj
                        let tRemH = clearLow tRem
                        let u = tRemH * PowLg2H
                        let v = (pL - (tRemH - pHAdj)) * PowLg2 + tRemH * PowLg2L
                        let zExp = u + v
                        let w = v - (zExp - u)
                        let tt = zExp * zExp
                        let t1Exp = zExp - tt * (ExpP1 + tt * (ExpP2 + tt * (ExpP3 + tt * (ExpP4 + tt * ExpP5))))
                        let rExp = (zExp * t1Exp) / (t1Exp - 2.0) - (w + zExp * w)
                        let zFinal = 1.0 - (rExp - zExp)
                        let scaled = if n = 0 then zFinal else scalePow2 zFinal n
                        s * scaled

                    if j >= 0x40900000 then
                        // z >= 1024
                        if ((j - 0x40900000) ||| int32 i) <> 0 then
                            s * infinity
                        elif pL + PowOvt > z - pH then
                            s * infinity
                        else
                            finishPow2 j pH
                    elif (j &&& 0x7fffffff) >= 0x4090cc00 then
                        // z <= -1075
                        if ((j - int32 0xc090cc00u) ||| int32 i) <> 0 then
                            s * 0.0
                        elif pL <= z - pH then
                            s * 0.0
                        else
                            finishPow2 j pH
                    else
                        finishPow2 j pH

// Pure stateless hashing and 3D gradient noise (`v1.0-P1` §5.2) ---------------

let inline private splitMix64 (z0: uint64) : uint64 =
    let mutable z = z0
    z <- (z ^^^ (z >>> 30)) * 0xBF58476D1CE4E5B9UL
    z <- (z ^^^ (z >>> 27)) * 0x94D049BB133111EBUL
    z ^^^ (z >>> 31)

let inline private toUnit01 (h: uint64) : float =
    float (h >>> 11) * (1.0 / 9007199254740992.0)

/// Far-field cutoff `2^52` beyond which sub-integer precision is lost and
/// `noise3` deterministically returns `0.0` without `int64` overflow.
[<Literal>]
let private NoiseFarField = 4503599627370496.0

/// Pure stateless 1D hash in `[0, 1)`. Normalizes `-0.0` -> `+0.0`, non-zero salt
/// ensures `hash(0) <> 0`. `NaN` -> `nan` (`RP0202`), `±inf` -> `DomainError` (`RP0209`).
let hash (x: float) : float =
    if Double.IsNaN x then
        nan
    elif not (Double.IsFinite x) then
        raise (DomainError $"`hash` requires a finite argument, got %s{fmt x}")
    else
        let nx = if x = 0.0 then 0.0 else x
        let b = uint64 (BitConverter.DoubleToInt64Bits nx)
        toUnit01 (splitMix64 (b + 0x9E3779B97F4A7C15UL))

/// Pure stateless asymmetric 2D hash in `[0, 1)`. Normalizes `-0.0` -> `+0.0`.
/// `NaN` -> `nan` (`RP0202`), `±inf` -> `DomainError` (`RP0209`).
let hash2 (x: float) (y: float) : float =
    if Double.IsNaN x || Double.IsNaN y then
        nan
    elif not (Double.IsFinite x && Double.IsFinite y) then
        raise (DomainError $"`hash2` requires finite arguments, got (%s{fmt x}, %s{fmt y})")
    else
        let nx = if x = 0.0 then 0.0 else x
        let ny = if y = 0.0 then 0.0 else y
        let bx = uint64 (BitConverter.DoubleToInt64Bits nx)
        let by = uint64 (BitConverter.DoubleToInt64Bits ny)
        let h = splitMix64 (bx + 0x9E3779B97F4A7C15UL)
        let h = splitMix64 (h ^^^ (by + 0x517CC1B727220A95UL))
        toUnit01 h

let inline private fade (t: float) : float =
    t * t * t * (t * (t * 6.0 - 15.0) + 10.0)

let inline private grad3 (gx: int64) (gy: int64) (gz: int64) (dx: float) (dy: float) (dz: float) : float =
    let h0 = splitMix64 (uint64 gx + 0x9E3779B97F4A7C15UL)
    let h1 = splitMix64 (h0 ^^^ (uint64 gy + 0x517CC1B727220A95UL))
    let h2 = splitMix64 (h1 ^^^ (uint64 gz + 0x94D049BB133111EBUL))

    match int (h2 % 12UL) with
    | 0 -> dx + dy
    | 1 -> -dx + dy
    | 2 -> dx - dy
    | 3 -> -dx - dy
    | 4 -> dx + dz
    | 5 -> -dx + dz
    | 6 -> dx - dz
    | 7 -> -dx - dz
    | 8 -> dy + dz
    | 9 -> -dy + dz
    | 10 -> dy - dz
    | _ -> -dy - dz

/// Clamps `x` to `[lo, hi]` using IEEE-754 comparisons only (BP.3.5 §4.1).
/// Raises `DomainError` when `lo > hi` or either bound is NaN.
let clamp (x: float) (lo: float) (hi: float) : float =
    if Double.IsNaN lo || Double.IsNaN hi || lo > hi then
        raise (DomainError $"`clamp` requires `lo <= hi`, got lo=%s{fmt lo}, hi=%s{fmt hi}")
    elif Double.IsNaN x then
        nan
    elif x < lo then
        lo
    elif x > hi then
        hi
    else
        x

/// Exact, monotonic IEEE-754 linear interpolation following C++20 `std::lerp`
/// with a leading NaN guard (BP.3.5 §4.1).
let lerp (a: float) (b: float) (t: float) : float =
    if Double.IsNaN a || Double.IsNaN b || Double.IsNaN t then
        nan
    elif (a <= 0.0 && b >= 0.0) || (a >= 0.0 && b <= 0.0) then
        t * b + (1.0 - t) * a
    elif t = 1.0 && Double.IsFinite a then
        b
    else
        let x = a + t * (b - a)

        if (t > 1.0) = (b > a) then
            Math.Max(b, x)
        else
            Math.Min(b, x)

/// Cubic Hermite ramp on `[edge0, edge1]` using IEEE-754 arithmetic only (BP.3.5 §4.1).
/// Raises `DomainError` when edges are non-finite or `edge0 >= edge1`.
let smoothstep (edge0: float) (edge1: float) (x: float) : float =
    if not (Double.IsFinite edge0 && Double.IsFinite edge1) || edge0 >= edge1 then
        raise (
            DomainError
                $"`smoothstep` requires finite edges with `edge0 < edge1`, got edge0=%s{fmt edge0}, edge1=%s{fmt edge1}"
        )
    elif Double.IsNaN x then
        nan
    elif x <= edge0 then
        0.0
    elif x >= edge1 then
        1.0
    else
        let span = edge1 - edge0

        let rawT =
            if Double.IsFinite span then
                (x - edge0) / span
            else
                (0.5 * x - 0.5 * edge0) / (0.5 * edge1 - 0.5 * edge0)

        let t = if rawT < 0.0 then 0.0 elif rawT > 1.0 then 1.0 else rawT
        t * t * (3.0 - 2.0 * t)

/// Improved Perlin 3D gradient noise in `[-1, 1]` over an infinite `int64`
/// SplitMix64 lattice (`v1.0-P1` §5.2). Returns `0.0` when any `|coord| >= 2^52`.
let noise3 (x: float) (y: float) (z: float) : float =
    if Double.IsNaN x || Double.IsNaN y || Double.IsNaN z then
        nan
    elif not (Double.IsFinite x && Double.IsFinite y && Double.IsFinite z) then
        raise (DomainError $"`noise3` requires finite arguments, got (%s{fmt x}, %s{fmt y}, %s{fmt z})")
    elif abs x >= NoiseFarField || abs y >= NoiseFarField || abs z >= NoiseFarField then
        0.0
    else
        let ix = int64 (Math.Floor x)
        let iy = int64 (Math.Floor y)
        let iz = int64 (Math.Floor z)
        let fx = x - float ix
        let fy = y - float iy
        let fz = z - float iz
        let u = fade fx
        let v = fade fy
        let w = fade fz
        let ix1 = ix + 1L
        let iy1 = iy + 1L
        let iz1 = iz + 1L
        let fx1 = fx - 1.0
        let fy1 = fy - 1.0
        let fz1 = fz - 1.0

        let x00 = lerp (grad3 ix iy iz fx fy fz) (grad3 ix1 iy iz fx1 fy fz) u
        let x10 = lerp (grad3 ix iy1 iz fx fy1 fz) (grad3 ix1 iy1 iz fx1 fy1 fz) u
        let x01 = lerp (grad3 ix iy iz1 fx fy fz1) (grad3 ix1 iy iz1 fx1 fy fz1) u
        let x11 = lerp (grad3 ix iy1 iz1 fx fy1 fz1) (grad3 ix1 iy1 iz1 fx1 fy1 fz1) u
        let y0 = lerp x00 x10 v
        let y1 = lerp x01 x11 v
        let res = lerp y0 y1 w
        if res < -1.0 then -1.0 elif res > 1.0 then 1.0 else res

/// Normalized fractal Brownian motion over `noise3` in `[-1, 1]` (`v1.0-P1` §5.2).
/// `octaves` must be a finite exact integer in `[1, 16]` (`RP0209`).
let fbm3 (x: float) (y: float) (z: float) (octaves: float) : float =
    if
        not (Double.IsFinite octaves)
        || Math.Floor octaves <> octaves
        || octaves < 1.0
        || octaves > 16.0
    then
        raise (DomainError $"`fbm3` requires integer `octaves` in [1, 16], got %s{fmt octaves}")
    elif Double.IsNaN x || Double.IsNaN y || Double.IsNaN z then
        nan
    elif not (Double.IsFinite x && Double.IsFinite y && Double.IsFinite z) then
        raise (DomainError $"`fbm3` requires finite coordinates, got (%s{fmt x}, %s{fmt y}, %s{fmt z})")
    else
        let n = int octaves
        let ax = abs x
        let ay = abs y
        let az = abs z
        let mutable sum = 0.0
        let mutable amp = 1.0
        let mutable ampSum = 0.0
        let mutable freq = 1.0

        for _ = 0 to n - 1 do
            // Exact power-of-two far-field pre-check before `coord * freq` avoids
            // spurious overflow on large finite coordinates (e.g. `1e308`).
            let limit = NoiseFarField / freq

            if ax < limit && ay < limit && az < limit then
                sum <- sum + amp * noise3 (x * freq) (y * freq) (z * freq)

            ampSum <- ampSum + amp
            amp <- amp * 0.5
            freq <- freq * 2.0

        let res = sum / ampSum
        if res < -1.0 then -1.0 elif res > 1.0 then 1.0 else res

let apply (f: Builtin) (args: float[]) : float =
    match f with
    | Sin -> sinDeg args[0]
    | Cos -> cosDeg args[0]
    | Tan -> tanDeg args[0]
    | Asin -> asinDeg args[0]
    | Acos -> acosDeg args[0]
    | Atan -> atanDeg args[0]
    | Atan2 -> atan2Deg args[0] args[1]
    | Sqrt -> Math.Sqrt args[0]
    | Exp -> exp args[0]
    | Log -> log args[0]
    | Abs -> Math.Abs args[0]
    | Floor -> Math.Floor args[0]
    | Ceil -> Math.Ceiling args[0]
    // C's round: halves go away from zero (not .NET's default banker's rounding).
    | Round -> Math.Round(args[0], MidpointRounding.AwayFromZero)
    | Min -> Math.Min(args[0], args[1])
    | Max -> Math.Max(args[0], args[1])
    | Clamp -> clamp args[0] args[1] args[2]
    | Lerp -> lerp args[0] args[1] args[2]
    | Smoothstep -> smoothstep args[0] args[1] args[2]
    | Hash -> hash args[0]
    | Hash2 -> hash2 args[0] args[1]
    | Noise3 -> noise3 args[0] args[1] args[2]
    | Fbm3 -> fbm3 args[0] args[1] args[2] args[3]
