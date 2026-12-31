/// Monotone 1D PCHIP curves and 2D centripetal Catmull-Rom contours (`v1.0-P1` §6).
/// Pure, cross-platform deterministic (IEEE `+ - * / sqrt` and `Builtins.lerp` only),
/// reflection-free, and Native AOT compatible.
module RubberPlant.Spline

open System
open RubberPlant.Geometry

/// Minimum and maximum knot counts for a 1D `curve` (§6.1).
[<Literal>]
let MinCurveKnots = 2

[<Literal>]
let MaxCurveKnots = 1024

/// Minimum and maximum point counts for a 2D `contour` (§6.2).
[<Literal>]
let MinOpenContourPoints = 2

[<Literal>]
let MinClosedContourPoints = 3

[<Literal>]
let MaxContourPoints = 512

/// Uniform parameter substeps per Catmull-Rom span when building the arc-length LUT (§6.2).
[<Literal>]
let ContourSubstepsPerSpan = 16

/// Precomputed Fritsch-Carlson / Butland monotone cubic Hermite (PCHIP) curve.
type CurveDef =
    { Name: string
      X: float[]
      Y: float[]
      /// Per-knot tangents `m_k`.
      M: float[] }

let inline private signOf (x: float) : int =
    if x > 0.0 then 1
    elif x < 0.0 then -1
    else 0

let inline private normZero (x: float) : float = if x = 0.0 then 0.0 else x

/// Fritsch-Butland non-centered 3-point endpoint slope, using normalized span widths
/// `u0, u1 in (0, 1]` so `c0 in [1, 2]` and `c1 in [0, 1]` never overflow (§6.1).
let private endpointSlope (h0: float) (h1: float) (d0: float) (d1: float) : float =
    if d0 = 0.0 then
        0.0
    else
        let hMax = max h0 h1
        let u0 = h0 / hMax
        let u1 = h1 / hMax
        let uSum = u0 + u1
        let c0 = (2.0 * u0 + u1) / uSum
        let c1 = u0 / uSum
        let s0 = signOf d0
        let s1 = signOf d1
        let dRaw = c0 * d0 - c1 * d1

        // Since c0 = 1 + c1, same-sign overflow in `c0 * d0` is resolved exactly via
        // `d0 + c1 * (d0 - d1)`, preserving straight lines and rejecting genuine overflows.
        let d =
            if not (Double.IsFinite dRaw) && s0 = s1 then
                d0 + c1 * (d0 - d1)
            else
                dRaw

        let sd = signOf d

        if Double.IsNaN d || sd <> s0 then
            0.0
        elif s0 <> s1 && (not (Double.IsFinite d) || abs d > 3.0 * abs d0) then
            3.0 * d0
        else
            d

/// Validates knots and precomputes Fritsch-Carlson / Butland PCHIP tangents (§6.1).
/// Returns `Error msg` (surfaced as `RP0133`) on invalid knot counts, non-finite values,
/// non-strictly-increasing `x`, or non-finite span widths, secant slopes, or `h_k * M`.
let buildCurve (name: string) (knots: struct (float * float)[]) : Result<CurveDef, string> =
    let n = knots.Length

    if n < MinCurveKnots then
        Error $"curve `%s{name}` requires at least %s{string MinCurveKnots} knots, got %s{string n}"
    elif n > MaxCurveKnots then
        Error $"curve `%s{name}` exceeds maximum of %s{string MaxCurveKnots} knots (got %s{string n})"
    else
        let xs = Array.zeroCreate<float> n
        let ys = Array.zeroCreate<float> n
        let mutable err: string option = None
        let mutable i = 0

        while err.IsNone && i < n do
            let struct (x, y) = knots[i]

            if not (Double.IsFinite x && Double.IsFinite y) then
                err <- Some $"curve `%s{name}` knot %s{string (i + 1)} must have finite coordinates"
            else
                xs[i] <- x
                ys[i] <- y
                i <- i + 1

        match err with
        | Some msg -> Error msg
        | None ->
            let h = Array.zeroCreate<float> (n - 1)
            let delta = Array.zeroCreate<float> (n - 1)
            let mutable k = 0

            while err.IsNone && k < n - 1 do
                if not (xs[k] < xs[k + 1]) then
                    err <-
                        Some
                            $"curve `%s{name}` knot x-coordinates must be strictly increasing (knot %s{string (k + 1)} has x=%s{LString.formatNumber xs[k]} >= knot %s{string (k + 2)} x=%s{LString.formatNumber xs[k + 1]})"
                else
                    let hk = xs[k + 1] - xs[k]

                    if not (Double.IsFinite hk) || hk <= 0.0 then
                        err <- Some $"curve `%s{name}` span %s{string (k + 1)} width is non-finite (overflow)"
                    else
                        let dk = (ys[k + 1] - ys[k]) / hk

                        if not (Double.IsFinite dk) then
                            err <- Some $"curve `%s{name}` span %s{string (k + 1)} slope is non-finite (overflow)"
                        else
                            h[k] <- hk
                            delta[k] <- dk
                            k <- k + 1

            match err with
            | Some msg -> Error msg
            | None ->
                let m = Array.zeroCreate<float> n

                if n = 2 then
                    m[0] <- delta[0]
                    m[1] <- delta[0]
                else
                    for j = 1 to n - 2 do
                        let dPrev = delta[j - 1]
                        let dCurr = delta[j]

                        if dPrev = 0.0 || dCurr = 0.0 || signOf dPrev <> signOf dCurr then
                            m[j] <- 0.0
                        else
                            let hMax = max h[j - 1] h[j]
                            let u0 = h[j - 1] / hMax
                            let u1 = h[j] / hMax
                            let w1 = 2.0 * u1 + u0
                            let w2 = u1 + 2.0 * u0
                            let s = max (abs dPrev) (abs dCurr)
                            let a = dPrev / s
                            let b = dCurr / s
                            m[j] <- s * (((w1 + w2) * a * b) / (w1 * b + w2 * a))

                    m[0] <- endpointSlope h[0] h[1] delta[0] delta[1]
                    m[n - 1] <- endpointSlope h[n - 2] h[n - 3] delta[n - 2] delta[n - 3]

                let mutable valid = true
                let mutable j = 0

                while valid && j < n do
                    if not (Double.IsFinite m[j]) then
                        valid <- false

                    j <- j + 1

                let mutable sIdx = 0

                while valid && sIdx < n - 1 do
                    if not (Double.IsFinite(h[sIdx] * m[sIdx]) && Double.IsFinite(h[sIdx] * m[sIdx + 1])) then
                        valid <- false

                    sIdx <- sIdx + 1

                if not valid then
                    Error $"curve `%s{name}` has non-finite tangent or scaled slope (overflow)"
                else
                    Ok { Name = name; X = xs; Y = ys; M = m }

/// Evaluates a precomputed PCHIP curve at `x` (§6.1):
/// `NaN` returns `nan`; outside `[x_0, x_{n-1}]` clamps to `y_0`/`y_{n-1}`;
/// interior spans evaluate overflow-safe cubic Hermite clamped to `[min(y_k, y_{k+1}), max(y_k, y_{k+1})]`.
let evalCurve (c: CurveDef) (x: float) : float =
    if Double.IsNaN x then
        nan
    else
        let xs = c.X
        let ys = c.Y
        let n = xs.Length

        if x <= xs[0] then
            ys[0]
        elif x >= xs[n - 1] then
            ys[n - 1]
        else
            let mutable lo = 0
            let mutable hi = n - 2

            while lo < hi do
                let mid = lo + (hi - lo) / 2

                if xs[mid + 1] < x then
                    lo <- mid + 1
                else
                    hi <- mid

            let x0 = xs[lo]
            let x1 = xs[lo + 1]
            let y0 = ys[lo]
            let y1 = ys[lo + 1]

            if x = x0 then
                y0
            elif x = x1 then
                y1
            else
                let h = x1 - x0
                let t = (x - x0) / h
                let t2 = t * t
                let t3 = t2 * t
                let h01 = t2 * (3.0 - 2.0 * t)
                let baseY = Builtins.lerp y0 y1 h01
                let term1 = (t3 - 2.0 * t2 + t) * (h * c.M[lo])
                let term2 = (t3 - t2) * (h * c.M[lo + 1])
                let raw = baseY + (term1 + term2)
                let loY = min y0 y1
                let hiY = max y0 y1
                max loY (min hiY raw)

// 2D Centripetal Catmull-Rom Contours (§6.2) ----------------------------------

/// Power-of-two scale-safe 2D Euclidean distance between `a` and `b`.
let private dist2D (a: struct (float * float)) (b: struct (float * float)) : float =
    let struct (ax, ay) = a
    let struct (bx, by) = b
    let dx0 = bx - ax
    let dy0 = by - ay

    let struct (dx, dy, shift) =
        if Double.IsFinite dx0 && Double.IsFinite dy0 then
            struct (dx0, dy0, 0)
        else
            struct (0.5 * bx - 0.5 * ax, 0.5 * by - 0.5 * ay, 1)

    let m = max (abs dx) (abs dy)

    if m = 0.0 then
        0.0
    elif shift = 0 && m > 1e-150 && m < 1e150 then
        sqrt (dx * dx + dy * dy)
    else
        let e = Math.ILogB m
        let sx = Math.ScaleB(dx, -e)
        let sy = Math.ScaleB(dy, -e)
        Math.ScaleB(sqrt (sx * sx + sy * sy), e + shift)

let inline private evalCatmullRomAxis
    (v0: float)
    (v1: float)
    (v2: float)
    (v3: float)
    (u01: float)
    (u12: float)
    (u23: float)
    (u02: float)
    (u13: float)
    : float =
    let a1 = Builtins.lerp v0 v1 u01
    let a2 = Builtins.lerp v1 v2 u12
    let a3 = Builtins.lerp v2 v3 u23
    let b1 = Builtins.lerp a1 a2 u02
    let b2 = Builtins.lerp a2 a3 u13
    Builtins.lerp b1 b2 u12

/// Validates control points, canonicalizes closed contours to CCW winding (preserving `pts[0]`),
/// and builds the dense centripetal Catmull-Rom arc-length LUT (§6.2).
/// Returns `Error msg` (surfaced as `RP0134`) on invalid counts, non-finite values, zero area/length,
/// or degenerate relative chords.
let buildContour
    (id: int)
    (name: string)
    (closed: bool)
    (rawPoints: struct (float * float)[])
    : Result<CustomContourData, string> =
    let minPts = if closed then MinClosedContourPoints else MinOpenContourPoints
    let kindLabel = if closed then "closed" else "open"

    if rawPoints.Length < minPts then
        Error $"%s{kindLabel} contour `%s{name}` requires at least %s{string minPts} points, got %s{string rawPoints.Length}"
    elif rawPoints.Length > MaxContourPoints then
        Error $"contour `%s{name}` exceeds maximum of %s{string MaxContourPoints} points (got %s{string rawPoints.Length})"
    else
        let dedup = ResizeArray<struct (float * float)>(rawPoints.Length)
        let mutable err: string option = None
        let mutable i = 0

        while err.IsNone && i < rawPoints.Length do
            let struct (x, y) = rawPoints[i]

            if not (Double.IsFinite x && Double.IsFinite y) then
                err <- Some $"contour `%s{name}` point %s{string (i + 1)} must have finite coordinates"
            else
                let pt = struct (normZero x, normZero y)

                if dedup.Count = 0 || dedup[dedup.Count - 1] <> pt then
                    dedup.Add pt

                i <- i + 1

        match err with
        | Some msg -> Error msg
        | None ->
            if closed then
                while dedup.Count > 1 && dedup[dedup.Count - 1] = dedup[0] do
                    dedup.RemoveAt(dedup.Count - 1)

            if dedup.Count < minPts then
                Error
                    $"%s{kindLabel} contour `%s{name}` requires at least %s{string minPts} distinct points after removing duplicates, got %s{string dedup.Count}"
            else
                let pts = dedup.ToArray()
                let n = pts.Length

                let geomErr =
                    if closed then
                        let struct (x0, y0) = pts[0]
                        let mutable rawPerim = 0.0

                        for k = 0 to n - 1 do
                            rawPerim <- rawPerim + dist2D pts[k] pts[(k + 1) % n]

                        if not (Double.IsFinite rawPerim) || rawPerim <= 0.0 then
                            Some $"closed contour `%s{name}` must have a finite positive perimeter"
                        else
                            let relDirect =
                                pts |> Array.map (fun struct (x, y) -> struct (x - x0, y - y0))

                            let rel =
                                if
                                    relDirect
                                    |> Array.forall (fun struct (x, y) -> Double.IsFinite x && Double.IsFinite y)
                                then
                                    relDirect
                                else
                                    pts |> Array.map (fun struct (x, y) -> struct (0.5 * x - 0.5 * x0, 0.5 * y - 0.5 * y0))

                            let maxC =
                                rel |> Array.fold (fun acc struct (x, y) -> max acc (max (abs x) (abs y))) 0.0

                            if not (Double.IsFinite maxC) || maxC <= 0.0 then
                                Some $"closed contour `%s{name}` has degenerate coordinates"
                            else
                                let e = Math.ILogB maxC

                                let work =
                                    rel
                                    |> Array.map (fun struct (x, y) ->
                                        struct (Math.ScaleB(x, -e), Math.ScaleB(y, -e)))

                                let mutable workPerim = 0.0
                                let mutable area2 = 0.0

                                for k = 0 to n - 1 do
                                    let struct (ax, ay) = work[k]
                                    let struct (bx, by) = work[(k + 1) % n]
                                    let dx = bx - ax
                                    let dy = by - ay
                                    workPerim <- workPerim + sqrt (dx * dx + dy * dy)
                                    area2 <- area2 + (ax * by - bx * ay)

                                let signedArea = 0.5 * area2

                                if
                                    not (Double.IsFinite workPerim && Double.IsFinite signedArea)
                                    || workPerim <= 0.0
                                    || abs signedArea <= 1e-12 * workPerim * workPerim
                                then
                                    Some $"closed contour `%s{name}` must enclose a non-zero area"
                                else
                                    // Canonicalize to CCW outward winding while keeping pts[0] anchored.
                                    if signedArea < 0.0 then
                                        let mutable l = 1
                                        let mutable r = n - 1

                                        while l < r do
                                            let tmp = pts[l]
                                            pts[l] <- pts[r]
                                            pts[r] <- tmp
                                            l <- l + 1
                                            r <- r - 1

                                    None
                    else
                        let mutable polyLen = 0.0

                        for k = 0 to n - 2 do
                            polyLen <- polyLen + dist2D pts[k] pts[k + 1]

                        if not (Double.IsFinite polyLen) || polyLen <= 0.0 then
                            Some $"open contour `%s{name}` must have finite positive length"
                        else
                            None

                match geomErr with
                | Some msg -> Error msg
                | None ->
                    let spanCount = if closed then n else n - 1
                    let lutLen = spanCount * ContourSubstepsPerSpan + 1
                    let lut = Array.zeroCreate<struct (float * float * float)> lutLen
                    let struct (startX, startY) = pts[0]
                    lut[0] <- struct (0.0, startX, startY)

                    let mutable prevX = startX
                    let mutable prevY = startY
                    let mutable cumLen = 0.0
                    let mutable maxAbsX = abs startX
                    let mutable maxAbsY = abs startY
                    let mutable spanErr: string option = None
                    let mutable spanIdx = 0

                    while spanErr.IsNone && spanIdx < spanCount do
                        let p1 = pts[spanIdx]
                        let p2 = pts[(spanIdx + 1) % n]

                        let p0 =
                            if closed then
                                pts[(spanIdx - 1 + n) % n]
                            elif spanIdx > 0 then
                                pts[spanIdx - 1]
                            else
                                let struct (x0, y0) = pts[0]
                                let struct (x1, y1) = pts[1]
                                struct (x0 + (x0 - x1), y0 + (y0 - y1))

                        let p3 =
                            if closed then
                                pts[(spanIdx + 2) % n]
                            elif spanIdx + 2 < n then
                                pts[spanIdx + 2]
                            else
                                let struct (xa, ya) = pts[n - 1]
                                let struct (xb, yb) = pts[n - 2]
                                struct (xa + (xa - xb), ya + (ya - yb))

                        let struct (p0x, p0y) = p0
                        let struct (p1x, p1y) = p1
                        let struct (p2x, p2y) = p2
                        let struct (p3x, p3y) = p3

                        if
                            not (
                                Double.IsFinite p0x
                                && Double.IsFinite p0y
                                && Double.IsFinite p3x
                                && Double.IsFinite p3y
                            )
                        then
                            spanErr <- Some $"contour `%s{name}` span %s{string (spanIdx + 1)} has non-finite endpoint reflection (overflow)"
                        else
                            let d01 = sqrt (dist2D p0 p1)
                            let d12 = sqrt (dist2D p1 p2)
                            let d23 = sqrt (dist2D p2 p3)
                            let t0 = -d01
                            let t1 = 0.0
                            let t2 = d12
                            let t3 = d12 + d23

                            if
                                not (
                                    Double.IsFinite t0
                                    && Double.IsFinite t2
                                    && Double.IsFinite t3
                                    && t0 < t1
                                    && t1 < t2
                                    && t2 < t3
                                )
                            then
                                spanErr <-
                                    Some
                                        $"contour `%s{name}` span %s{string (spanIdx + 1)} has degenerate or non-finite centripetal knots"
                            else
                                let dt01 = t1 - t0
                                let dt23 = t3 - t2
                                let dt02 = t2 - t0
                                let dt13 = t3 - t1

                                if
                                    not (
                                        Double.IsFinite dt01
                                        && Double.IsFinite dt23
                                        && Double.IsFinite dt02
                                        && Double.IsFinite dt13
                                        && dt01 > 0.0
                                        && dt23 > 0.0
                                        && dt02 > t2
                                        && dt13 > 0.0
                                    )
                                then
                                    spanErr <-
                                        Some
                                            $"contour `%s{name}` span %s{string (spanIdx + 1)} has degenerate centripetal knot spacing"
                                else
                                    let baseIdx = spanIdx * ContourSubstepsPerSpan
                                    let mutable step = 1

                                    while spanErr.IsNone && step <= ContourSubstepsPerSpan do
                                        let struct (sx, sy) =
                                            if step = ContourSubstepsPerSpan then
                                                p2
                                            else
                                                let u = float step / float ContourSubstepsPerSpan
                                                let t = Builtins.lerp t1 t2 u
                                                let u01 = (t - t0) / dt01
                                                let u23 = (t - t2) / dt23
                                                let u02 = (t - t0) / dt02
                                                let u13 = (t - t1) / dt13
                                                let x = evalCatmullRomAxis p0x p1x p2x p3x u01 u u23 u02 u13
                                                let y = evalCatmullRomAxis p0y p1y p2y p3y u01 u u23 u02 u13
                                                struct (x, y)

                                        if not (Double.IsFinite sx && Double.IsFinite sy) then
                                            spanErr <-
                                                Some
                                                    $"contour `%s{name}` evaluated to non-finite coordinates (overflow)"
                                        else
                                            let segLen = dist2D (struct (prevX, prevY)) (struct (sx, sy))
                                            cumLen <- cumLen + segLen

                                            if not (Double.IsFinite segLen && Double.IsFinite cumLen) then
                                                spanErr <-
                                                    Some
                                                        $"contour `%s{name}` arc length is non-finite (overflow)"
                                            else
                                                let cx = normZero sx
                                                let cy = normZero sy
                                                lut[baseIdx + step] <- struct (cumLen, cx, cy)
                                                prevX <- cx
                                                prevY <- cy

                                                if abs cx > maxAbsX then
                                                    maxAbsX <- abs cx

                                                if abs cy > maxAbsY then
                                                    maxAbsY <- abs cy

                                                step <- step + 1

                        spanIdx <- spanIdx + 1

                    match spanErr with
                    | Some msg -> Error msg
                    | None ->
                        let maxDiamL = 2.0 * maxAbsX
                        let maxDiamU = 2.0 * maxAbsY

                        if
                            not (Double.IsFinite cumLen && Double.IsFinite maxDiamL && Double.IsFinite maxDiamU)
                            || cumLen <= 0.0
                        then
                            Error $"contour `%s{name}` has non-finite extents or zero arc length"
                        else
                            Ok
                                { Id = id
                                  Name = name
                                  Closed = closed
                                  Points = pts
                                  Lut = lut
                                  TotalLength = cumLen
                                  MaxDiamL = maxDiamL
                                  MaxDiamU = maxDiamU }

/// Resamples a precomputed custom contour to `sides` (`>= 3`) points uniformly spaced
/// by arc length using binary search in `c.Lut` and `Builtins.lerp` (§6.2).
let resampleContour (c: CustomContourData) (sides: int) : struct (float * float)[] =
    if sides < 3 then
        invalidArg (nameof sides) "contour sides must be at least 3"

    let lut = c.Lut
    let last = lut.Length - 1
    let totalLen = c.TotalLength

    let sampleAt (targetS: float) : struct (float * float) =
        if targetS <= 0.0 then
            let struct (_, x, y) = lut[0]
            struct (x, y)
        elif targetS >= totalLen then
            let struct (_, x, y) = lut[last]
            struct (x, y)
        else
            let mutable lo = 0
            let mutable hi = last - 1

            while lo < hi do
                let mid = lo + (hi - lo) / 2
                let struct (sMidNext, _, _) = lut[mid + 1]

                if sMidNext < targetS then
                    lo <- mid + 1
                else
                    hi <- mid

            let struct (s0, x0, y0) = lut[lo]
            let struct (s1, x1, y1) = lut[lo + 1]

            if targetS <= s0 then
                struct (x0, y0)
            elif targetS >= s1 || s1 <= s0 then
                struct (x1, y1)
            else
                let u = (targetS - s0) / (s1 - s0)
                struct (Builtins.lerp x0 x1 u, Builtins.lerp y0 y1 u)

    let out = Array.zeroCreate<struct (float * float)> sides
    let struct (_, x0, y0) = lut[0]
    out[0] <- struct (x0, y0)

    if c.Closed then
        let denom = float sides

        for j = 1 to sides - 1 do
            out[j] <- sampleAt ((float j / denom) * totalLen)
    else
        let denom = float (sides - 1)

        for j = 1 to sides - 2 do
            out[j] <- sampleAt ((float j / denom) * totalLen)

        let struct (_, xEnd, yEnd) = lut[last]
        out[sides - 1] <- struct (xEnd, yEnd)

    out
