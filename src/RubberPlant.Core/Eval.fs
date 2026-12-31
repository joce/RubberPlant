/// Expression and scripting block evaluation (`language.md` §4.1, `v1.0-P1` §4.3, §5.3).
/// Scalar (`float`) expressions run on the unboxed `evalFloat` fast path; `Vec3` math runs
/// in stack-allocated struct triples; composite (`Vec3`/`record`) values write directly into
/// disjoint destination slices via `evalInto` with zero boxing.
module RubberPlant.Eval

open System
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Spline
open RubberPlant.LString
open RubberPlant.Rng

/// Raised inside the core and turned into a diagnostic at the API boundary.
exception EvalError of code: string * message: string

/// Internal wrapper indicating an error has already been tagged with its innermost failing `fn`.
exception private TaggedEvalError of code: string * message: string

/// Maximum active user `fn` call depth per evaluation (BP.3.5 §4.2).
[<Literal>]
let MaxFnCallDepth = 64

/// Maximum total user `fn` calls per top-level evaluation / rule firing (BP.3.5 §4.2).
[<Literal>]
let MaxFnCallsPerExpr = 10_000

/// Maximum total `for` loop iterations across all nested loops and called `fn`s per firing (`v1.0-P1` §3.4).
[<Literal>]
let MaxLoopItersPerFiring = 10_000

/// Maximum flat float slots per record/module (`v1.0-P1` §4.3), used to size per-call `CSAssign` scratch.
[<Literal>]
let private MaxScratchSlots = 128

/// Shared per-pass visit counter and cap for backward `for_children` loops (`v1.0-P1` §7.3).
/// `Cap < 0L` disables the cap (when `Limits.MaxModules = None`).
type ChildVisitBudget =
    { Cap: int64
      mutable Visits: int64 }

/// Matches a formal module against an actual runtime `Mod(name, args)` and binds
/// parameters into `binds`. Validates all `Literal` patterns before writing `Bind`
/// slots so failed matches never leave partial writes in `binds`.
let matchFormal (f: CFormal) (name: string) (args: float[]) (binds: float[]) : bool =
    if name <> f.Name || args.Length <> f.FlatArity then
        false
    else
        let mutable ok = true
        let mutable pIdx = 0
        let mutable aIdx = 0

        while ok && pIdx < f.Params.Length do
            match f.Params[pIdx] with
            | Bind(_, slotCount) -> aIdx <- aIdx + slotCount
            | Literal v ->
                ok <- args[aIdx] = v
                aIdx <- aIdx + 1
            | Skip slotCount -> aIdx <- aIdx + slotCount

            pIdx <- pIdx + 1

        if not ok then
            false
        else
            let mutable pIdx2 = 0
            let mutable aIdx2 = 0

            while pIdx2 < f.Params.Length do
                match f.Params[pIdx2] with
                | Bind(slotOffset, slotCount) ->
                    for k = 0 to slotCount - 1 do
                        binds[slotOffset + k] <- args[aIdx2 + k]

                    aIdx2 <- aIdx2 + slotCount
                | Literal _ -> aIdx2 <- aIdx2 + 1
                | Skip slotCount -> aIdx2 <- aIdx2 + slotCount

                pIdx2 <- pIdx2 + 1

            true

[<Struct>]
type private Flow =
    | Normal
    | Break
    | Continue
    | Return

/// Callback sink for `-> do { ... }` and `as do { ... }` rule blocks (never allocated for `fn`s).
type private RuleSink =
    { EmitSym: Sym -> unit
      EnsureRoom: unit -> unit
      GetCount: unit -> int
      Truncate: int -> unit
      ChildrenArena: ResizeArray<struct (Sym * int)>
      ChildrenHead: int
      VisitBudget: ChildVisitBudget
      mutable ProducedCount: int }

let inline private truth b = if b then 1.0 else 0.0

let inline private check (v: float) =
    if Double.IsNaN v then
        raise (EvalError(Codes.NotANumber, "the result is not a number (NaN)"))

    v

let inline private isValidForBound (x: float) =
    Double.IsFinite x && Math.Floor x = x && abs x <= Model.maxSeed

/// Number of flat `float` slots produced by `e`.
let exprSlotCount (fns: CFn[]) (e: CExpr) : int =
    match e with
    | CNum _
    | CParam _
    | CVec3Dot _
    | CVec3Length _
    | CCurveCall _
    | CRand _
    | CRandn _
    | CCall _
    | CNeg _
    | CNot _
    | CBin _ -> 1
    | CConst vals -> vals.Length
    | CSlice(_, w) -> w
    | CFieldOf(_, _, _, w) -> w
    | CVec3 _
    | CVec3Bin _
    | CVec3Scale _
    | CVec3Div _
    | CVec3Neg _
    | CVec3Cross _
    | CVec3Normalize _
    | CVec3RotateAxis _
    | CVec3Lerp _ -> 3
    | CRecordLit(w, _)
    | CRecordWith(_, w, _)
    | CIfExpr(_, _, w) -> w
    | CUserCall(idx, _, _) -> fns[idx].ReturnSlots

/// True when `e` is guaranteed to be a scalar (`TFloat`) expression suitable for `evalFloat`.
let inline private isDirectFloatExpr (fns: CFn[]) (e: CExpr) : bool =
    match e with
    | CNum _
    | CParam _
    | CVec3Dot _
    | CVec3Length _
    | CCurveCall _
    | CRand _
    | CRandn _
    | CCall _
    | CNeg _
    | CNot _
    | CBin _ -> true
    | CUserCall(idx, _, _) -> fns[idx].ReturnType = TFloat
    | _ -> false

/// Power-of-two scale-safe Euclidean length matching `SweptMesh.fs` and `Stats.fs`.
let private scaleSafeLength (x: float) (y: float) (z: float) : float =
    if Double.IsNaN x || Double.IsNaN y || Double.IsNaN z then
        check nan
    elif not (Double.IsFinite x && Double.IsFinite y && Double.IsFinite z) then
        infinity
    else
        let m = max (abs x) (max (abs y) (abs z))

        if m = 0.0 then
            0.0
        elif m > 1e-150 && m < 1e150 then
            sqrt (x * x + y * y + z * z)
        else
            let e = Math.ILogB m
            let sx = Math.ScaleB(x, -e)
            let sy = Math.ScaleB(y, -e)
            let sz = Math.ScaleB(z, -e)
            Math.ScaleB(sqrt (sx * sx + sy * sy + sz * sz), e)

/// Power-of-two scale-safe unit vector (`RP0209` on zero or non-finite input).
let private scaleSafeNormalize (what: string) (x: float) (y: float) (z: float) : struct (float * float * float) =
    if Double.IsNaN x || Double.IsNaN y || Double.IsNaN z then
        check nan |> ignore

    if not (Double.IsFinite x && Double.IsFinite y && Double.IsFinite z) then
        raise (EvalError(Codes.DomainError, $"`%s{what}` requires a finite non-zero vector"))

    let m = max (abs x) (max (abs y) (abs z))

    if m = 0.0 then
        raise (EvalError(Codes.DomainError, $"`%s{what}` requires a non-zero vector"))
    elif m > 1e-150 && m < 1e150 then
        let len = sqrt (x * x + y * y + z * z)
        struct (x / len, y / len, z / len)
    else
        let e = Math.ILogB m
        let sx = Math.ScaleB(x, -e)
        let sy = Math.ScaleB(y, -e)
        let sz = Math.ScaleB(z, -e)
        let slen = sqrt (sx * sx + sy * sy + sz * sz)
        struct (sx / slen, sy / slen, sz / slen)

let rec private evalFloat
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (depth: int)
    (calls: byref<int>)
    (iters: byref<int>)
    (rng: byref<Rng>)
    (e: CExpr)
    : float =
    match e with
    | CNum v -> v
    | CParam i -> frame[i]
    | CNeg e -> -(evalFloat curves fns frame depth &calls &iters &rng e)
    | CNot e -> truth (evalFloat curves fns frame depth &calls &iters &rng e = 0.0)
    | CCall(f, xs) ->
        let vals = Array.zeroCreate<float> xs.Length

        for i = 0 to xs.Length - 1 do
            vals[i] <- evalFloat curves fns frame depth &calls &iters &rng xs[i]

        try
            Builtins.apply f vals |> check
        with Builtins.DomainError msg ->
            raise (EvalError(Codes.DomainError, msg))
    | CVec3Dot(a, b) ->
        let struct (ax, ay, az) = evalVec3 curves fns frame depth &calls &iters &rng a
        let struct (bx, by, bz) = evalVec3 curves fns frame depth &calls &iters &rng b
        ax * bx + ay * by + az * bz |> check
    | CVec3Length v ->
        let struct (vx, vy, vz) = evalVec3 curves fns frame depth &calls &iters &rng v
        scaleSafeLength vx vy vz
    | CCurveCall(curveIdx, argExpr) ->
        let x = evalFloat curves fns frame depth &calls &iters &rng argExpr |> check
        Spline.evalCurve curves[curveIdx] x |> check
    | CRand(loExpr, hiExpr) ->
        let lo = evalFloat curves fns frame depth &calls &iters &rng loExpr |> check
        let hi = evalFloat curves fns frame depth &calls &iters &rng hiExpr |> check

        if not (Double.IsFinite lo && Double.IsFinite hi) || lo > hi then
            raise (
                EvalError(
                    Codes.DomainError,
                    $"`rand` requires finite bounds with `lo <= hi`, got lo=%s{formatNumber lo}, hi=%s{formatNumber hi}"
                )
            )

        let struct (u, rng') = Rng.next rng
        rng <- rng'
        Builtins.lerp lo hi u |> check
    | CRandn(muExpr, sigmaExpr) ->
        let mu = evalFloat curves fns frame depth &calls &iters &rng muExpr |> check
        let sigma = evalFloat curves fns frame depth &calls &iters &rng sigmaExpr |> check

        if not (Double.IsFinite mu && Double.IsFinite sigma) || sigma < 0.0 then
            raise (
                EvalError(
                    Codes.DomainError,
                    $"`randn` requires finite `mu` and `sigma >= 0`, got mu=%s{formatNumber mu}, sigma=%s{formatNumber sigma}"
                )
            )

        // Always consume 2 uniforms even when sigma = 0 so parameter sweeps never perturb downstream draws.
        let struct (u1, rng1) = Rng.next rng
        let struct (u2, rng2) = Rng.next rng1
        rng <- rng2
        let r = sqrt (-2.0 * Builtins.log (1.0 - u1))
        let struct (_, c) = Builtins.sinCosDeg (360.0 * u2)
        mu + sigma * r * c |> check
    | CFieldOf(target, targetWidth, fieldOffset, 1) ->
        if targetWidth = 3 && isVec3Expr target then
            let struct (x, y, z) = evalVec3 curves fns frame depth &calls &iters &rng target

            match fieldOffset with
            | 0 -> x
            | 1 -> y
            | _ -> z
        else
            let tmp = Array.zeroCreate<float> targetWidth
            evalInto curves fns frame depth &calls &iters &rng tmp 0 target
            tmp[fieldOffset]
    | CIfExpr(branches, elseBranch, 1) ->
        let mutable i = 0
        let mutable chosen = elseBranch
        let mutable matched = false

        while not matched && i < branches.Length do
            let cond, body = branches[i]

            if evalFloat curves fns frame depth &calls &iters &rng cond <> 0.0 then
                chosen <- body
                matched <- true
            else
                i <- i + 1

        evalFloat curves fns frame depth &calls &iters &rng chosen
    | CUserCall(idx, argWidths, xs) ->
        let fn = fns[idx]
        let callFrame = Array.zeroCreate<float> fn.FrameSlots
        let mutable off = 0

        for i = 0 to xs.Length - 1 do
            let w = argWidths[i]

            if w = 1 && isDirectFloatExpr fns xs[i] then
                callFrame[off] <- evalFloat curves fns frame depth &calls &iters &rng xs[i]
            else
                evalInto curves fns frame depth &calls &iters &rng callFrame off xs[i]

            off <- off + w

        checkFnBudget fn depth &calls

        try
            match fn.Body with
            | Choice1Of2 bodyExpr -> evalFloat curves fns callFrame (depth + 1) &calls &iters &rng bodyExpr
            | Choice2Of2 bodyStmts ->
                let mutable retVal = 0.0
                let mutable scratch: float[] = null
                let nullSink = Unchecked.defaultof<RuleSink>

                execStmts curves fns callFrame (depth + 1) &calls &iters &rng &scratch nullSink null 0 &retVal bodyStmts
                |> ignore

                retVal
        with EvalError(code, msg) ->
            raise (TaggedEvalError(code, $"%s{msg} (in `fn %s{fn.Name}` at line %s{string fn.Pos.Line})"))
    // && and || short-circuit, so `x != 0 && 1/x > 2` is safe.
    | CBin(And, a, b) ->
        truth (
            evalFloat curves fns frame depth &calls &iters &rng a <> 0.0
            && evalFloat curves fns frame depth &calls &iters &rng b <> 0.0
        )
    | CBin(Or, a, b) ->
        truth (
            evalFloat curves fns frame depth &calls &iters &rng a <> 0.0
            || evalFloat curves fns frame depth &calls &iters &rng b <> 0.0
        )
    | CBin(op, a, b) ->
        let x = evalFloat curves fns frame depth &calls &iters &rng a
        let y = evalFloat curves fns frame depth &calls &iters &rng b

        match op with
        | Lt -> truth (x < y)
        | Le -> truth (x <= y)
        | Gt -> truth (x > y)
        | Ge -> truth (x >= y)
        | Eq -> truth (x = y)
        | Ne -> truth (x <> y)
        | Add -> x + y |> check
        | Sub -> x - y |> check
        | Mul -> x * y |> check
        | Div
        | BinOp.Mod when y = 0.0 -> raise (EvalError(Codes.DivisionByZero, "division by zero"))
        | Div -> x / y |> check
        | BinOp.Mod -> x % y |> check
        | Pow -> Builtins.pow x y |> check
        | And
        | Or -> failwith "unreachable"
    | CConst _
    | CSlice _
    | CFieldOf _
    | CVec3 _
    | CVec3Bin _
    | CVec3Scale _
    | CVec3Div _
    | CVec3Neg _
    | CVec3Cross _
    | CVec3Normalize _
    | CVec3RotateAxis _
    | CVec3Lerp _
    | CRecordLit _
    | CRecordWith _
    | CIfExpr _ -> failwith "non-scalar expression passed to evalFloat"

and private isVec3Expr (e: CExpr) : bool =
    match e with
    | CVec3 _
    | CVec3Bin _
    | CVec3Scale _
    | CVec3Div _
    | CVec3Neg _
    | CVec3Cross _
    | CVec3Normalize _
    | CVec3RotateAxis _
    | CVec3Lerp _ -> true
    | _ -> false

and private checkFnBudget (fn: CFn) (depth: int) (calls: byref<int>) =
    if depth + 1 > MaxFnCallDepth then
        raise (
            EvalError(
                Codes.EvalLimitExceeded,
                $"maximum `fn` call depth (%s{string MaxFnCallDepth}) exceeded calling `%s{fn.Name}`"
            )
        )

    calls <- calls + 1

    if calls > MaxFnCallsPerExpr then
        raise (
            EvalError(
                Codes.EvalLimitExceeded,
                $"maximum `fn` call count (%s{string MaxFnCallsPerExpr}) exceeded calling `%s{fn.Name}`"
            )
        )

/// Stack-allocated `Vec3` evaluator avoiding intermediate 3-float array allocations.
and private evalVec3
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (depth: int)
    (calls: byref<int>)
    (iters: byref<int>)
    (rng: byref<Rng>)
    (e: CExpr)
    : struct (float * float * float) =
    match e with
    | CConst vals -> struct (vals[0], vals[1], vals[2])
    | CSlice(off, _) -> struct (frame[off], frame[off + 1], frame[off + 2])
    | CVec3(ex, ey, ez) ->
        let x = evalFloat curves fns frame depth &calls &iters &rng ex |> check
        let y = evalFloat curves fns frame depth &calls &iters &rng ey |> check
        let z = evalFloat curves fns frame depth &calls &iters &rng ez |> check
        struct (x, y, z)
    | CVec3Bin(op, a, b) ->
        let struct (ax, ay, az) = evalVec3 curves fns frame depth &calls &iters &rng a
        let struct (bx, by, bz) = evalVec3 curves fns frame depth &calls &iters &rng b

        match op with
        | VAdd -> struct (check (ax + bx), check (ay + by), check (az + bz))
        | VSub -> struct (check (ax - bx), check (ay - by), check (az - bz))
    | CVec3Scale(scalarFirst, sExpr, vExpr) ->
        let struct (k, vx, vy, vz) =
            if scalarFirst then
                let k = evalFloat curves fns frame depth &calls &iters &rng sExpr
                let struct (vx, vy, vz) = evalVec3 curves fns frame depth &calls &iters &rng vExpr
                struct (k, vx, vy, vz)
            else
                let struct (vx, vy, vz) = evalVec3 curves fns frame depth &calls &iters &rng vExpr
                let k = evalFloat curves fns frame depth &calls &iters &rng sExpr
                struct (k, vx, vy, vz)

        struct (check (vx * k), check (vy * k), check (vz * k))
    | CVec3Div(vExpr, sExpr) ->
        let struct (vx, vy, vz) = evalVec3 curves fns frame depth &calls &iters &rng vExpr
        let k = evalFloat curves fns frame depth &calls &iters &rng sExpr

        if k = 0.0 then
            raise (EvalError(Codes.DivisionByZero, "division by zero"))

        struct (check (vx / k), check (vy / k), check (vz / k))
    | CVec3Neg vExpr ->
        let struct (vx, vy, vz) = evalVec3 curves fns frame depth &calls &iters &rng vExpr
        struct (check -vx, check -vy, check -vz)
    | CVec3Cross(a, b) ->
        let struct (ax, ay, az) = evalVec3 curves fns frame depth &calls &iters &rng a
        let struct (bx, by, bz) = evalVec3 curves fns frame depth &calls &iters &rng b

        struct (
            check (ay * bz - az * by),
            check (az * bx - ax * bz),
            check (ax * by - ay * bx)
        )
    | CVec3Normalize vExpr ->
        let struct (vx, vy, vz) = evalVec3 curves fns frame depth &calls &iters &rng vExpr
        scaleSafeNormalize "normalize" vx vy vz
    | CVec3RotateAxis(vExpr, axisExpr, degExpr) ->
        let struct (vx, vy, vz) = evalVec3 curves fns frame depth &calls &iters &rng vExpr
        let struct (ax, ay, az) = evalVec3 curves fns frame depth &calls &iters &rng axisExpr
        let deg = evalFloat curves fns frame depth &calls &iters &rng degExpr
        let struct (kx, ky, kz) = scaleSafeNormalize "rotate_axis" ax ay az
        let struct (s, c) = Builtins.sinCosDeg deg
        let s = check s
        let c = check c
        let cx = ky * vz - kz * vy
        let cy = kz * vx - kx * vz
        let cz = kx * vy - ky * vx
        let d = (kx * vx + ky * vy + kz * vz) * (1.0 - c)
        struct (check (vx * c + cx * s + kx * d), check (vy * c + cy * s + ky * d), check (vz * c + cz * s + kz * d))
    | CVec3Lerp(aExpr, bExpr, tExpr) ->
        let struct (ax, ay, az) = evalVec3 curves fns frame depth &calls &iters &rng aExpr
        let struct (bx, by, bz) = evalVec3 curves fns frame depth &calls &iters &rng bExpr
        let t = evalFloat curves fns frame depth &calls &iters &rng tExpr

        struct (
            Builtins.lerp ax bx t |> check,
            Builtins.lerp ay by t |> check,
            Builtins.lerp az bz t |> check
        )
    | CIfExpr(branches, elseBranch, 3) ->
        let mutable i = 0
        let mutable chosen = elseBranch
        let mutable matched = false

        while not matched && i < branches.Length do
            let cond, body = branches[i]

            if evalFloat curves fns frame depth &calls &iters &rng cond <> 0.0 then
                chosen <- body
                matched <- true
            else
                i <- i + 1

        evalVec3 curves fns frame depth &calls &iters &rng chosen
    | CFieldOf(target, targetWidth, fieldOffset, 3) ->
        let tmp = Array.zeroCreate<float> targetWidth
        evalInto curves fns frame depth &calls &iters &rng tmp 0 target
        struct (tmp[fieldOffset], tmp[fieldOffset + 1], tmp[fieldOffset + 2])
    | CUserCall _ ->
        let tmp = Array.zeroCreate<float> 3
        evalInto curves fns frame depth &calls &iters &rng tmp 0 e
        struct (tmp[0], tmp[1], tmp[2])
    | _ -> failwith "non-Vec3 expression passed to evalVec3"

/// Destination-passing evaluator for any expression (`TFloat`, `TVec3`, or `TRecord`),
/// writing its flattened floats directly into `dst[dstOffset..]`.
and private evalInto
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (depth: int)
    (calls: byref<int>)
    (iters: byref<int>)
    (rng: byref<Rng>)
    (dst: float[])
    (dstOffset: int)
    (e: CExpr)
    : unit =
    match e with
    | CNum _
    | CParam _
    | CVec3Dot _
    | CVec3Length _
    | CCurveCall _
    | CRand _
    | CRandn _
    | CCall _
    | CNeg _
    | CNot _
    | CBin _ -> dst[dstOffset] <- evalFloat curves fns frame depth &calls &iters &rng e
    | CConst vals -> Array.Copy(vals, 0, dst, dstOffset, vals.Length)
    | CSlice(slotOff, slotCount) -> Array.Copy(frame, slotOff, dst, dstOffset, slotCount)
    | CFieldOf(target, targetWidth, fieldOffset, fieldWidth) ->
        let tmp = Array.zeroCreate<float> targetWidth
        evalInto curves fns frame depth &calls &iters &rng tmp 0 target
        Array.Copy(tmp, fieldOffset, dst, dstOffset, fieldWidth)
    | CVec3 _
    | CVec3Bin _
    | CVec3Scale _
    | CVec3Div _
    | CVec3Neg _
    | CVec3Cross _
    | CVec3Normalize _
    | CVec3RotateAxis _
    | CVec3Lerp _ ->
        let struct (x, y, z) = evalVec3 curves fns frame depth &calls &iters &rng e
        dst[dstOffset] <- x
        dst[dstOffset + 1] <- y
        dst[dstOffset + 2] <- z
    | CRecordLit(_, inits) ->
        for i = 0 to inits.Length - 1 do
            let fOff, _, fExpr = inits[i]
            evalInto curves fns frame depth &calls &iters &rng dst (dstOffset + fOff) fExpr
    | CRecordWith(baseExpr, _, updates) ->
        evalInto curves fns frame depth &calls &iters &rng dst dstOffset baseExpr

        for i = 0 to updates.Length - 1 do
            let fOff, _, fExpr = updates[i]
            evalInto curves fns frame depth &calls &iters &rng dst (dstOffset + fOff) fExpr
    | CIfExpr(branches, elseBranch, _) ->
        let mutable i = 0
        let mutable chosen = elseBranch
        let mutable matched = false

        while not matched && i < branches.Length do
            let cond, body = branches[i]

            if evalFloat curves fns frame depth &calls &iters &rng cond <> 0.0 then
                chosen <- body
                matched <- true
            else
                i <- i + 1

        evalInto curves fns frame depth &calls &iters &rng dst dstOffset chosen
    | CUserCall(idx, argWidths, xs) ->
        let fn = fns[idx]

        if fn.ReturnType = TFloat then
            dst[dstOffset] <- evalFloat curves fns frame depth &calls &iters &rng e
        else
            let callFrame = Array.zeroCreate<float> fn.FrameSlots
            let mutable off = 0

            for i = 0 to xs.Length - 1 do
                let w = argWidths[i]

                if w = 1 && isDirectFloatExpr fns xs[i] then
                    callFrame[off] <- evalFloat curves fns frame depth &calls &iters &rng xs[i]
                else
                    evalInto curves fns frame depth &calls &iters &rng callFrame off xs[i]

                off <- off + w

            checkFnBudget fn depth &calls

            try
                match fn.Body with
                | Choice1Of2 bodyExpr -> evalInto curves fns callFrame (depth + 1) &calls &iters &rng dst dstOffset bodyExpr
                | Choice2Of2 bodyStmts ->
                    let mutable dummyRetFloat = 0.0
                    let mutable scratch: float[] = null
                    let nullSink = Unchecked.defaultof<RuleSink>

                    execStmts
                        curves
                        fns
                        callFrame
                        (depth + 1)
                        &calls
                        &iters
                        &rng
                        &scratch
                        nullSink
                        dst
                        dstOffset
                        &dummyRetFloat
                        bodyStmts
                    |> ignore
            with EvalError(code, msg) ->
                raise (TaggedEvalError(code, $"%s{msg} (in `fn %s{fn.Name}` at line %s{string fn.Pos.Line})"))

and private evalSymArgsCore
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (depth: int)
    (calls: byref<int>)
    (iters: byref<int>)
    (rng: byref<Rng>)
    (args: CExpr[])
    : float[] =
    if args.Length = 0 then
        [||]
    else
        let mutable totalSlots = 0
        let mutable allDirectScalar = true

        for i = 0 to args.Length - 1 do
            let e = args[i]
            let w = exprSlotCount fns e
            totalSlots <- totalSlots + w

            if w <> 1 || not (isDirectFloatExpr fns e) then
                allDirectScalar <- false

        if allDirectScalar then
            let res = Array.zeroCreate<float> args.Length

            for i = 0 to args.Length - 1 do
                res[i] <- evalFloat curves fns frame depth &calls &iters &rng args[i]

            res
        else
            let res = Array.zeroCreate<float> totalSlots
            let mutable off = 0

            for i = 0 to args.Length - 1 do
                let e = args[i]
                let w = exprSlotCount fns e
                evalInto curves fns frame depth &calls &iters &rng res off e
                off <- off + w

            res

/// Unified statement executor for both block `fn`s (`sink = null`) and rule `do { ... }` blocks.
and private execStmts
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (depth: int)
    (calls: byref<int>)
    (iters: byref<int>)
    (rng: byref<Rng>)
    (scratch: byref<float[]>)
    (sink: RuleSink)
    (retDst: float[])
    (retOffset: int)
    (retFloat: byref<float>)
    (stmts: CStmt[])
    : Flow =
    let mutable flow = Normal
    let mutable idx = 0

    while flow = Normal && idx < stmts.Length do
        match stmts[idx] with
        | CSLocalInit(slotOffset, slotCount, expr) ->
            if slotCount = 1 && isDirectFloatExpr fns expr then
                frame[slotOffset] <- evalFloat curves fns frame depth &calls &iters &rng expr
            else
                evalInto curves fns frame depth &calls &iters &rng frame slotOffset expr
        | CSAssign(slotOffset, slotCount, op, expr) ->
            match op with
            | Assign ->
                if slotCount = 1 && isDirectFloatExpr fns expr then
                    frame[slotOffset] <- evalFloat curves fns frame depth &calls &iters &rng expr
                else
                    // Alias-safe composite assignment: evaluate RHS into a per-call 128-float
                    // scratch buffer before copying into `frame[slotOffset..]`.
                    if isNull scratch then
                        scratch <- Array.zeroCreate<float> MaxScratchSlots

                    evalInto curves fns frame depth &calls &iters &rng scratch 0 expr
                    Array.Copy(scratch, 0, frame, slotOffset, slotCount)
            | AddAssign
            | SubAssign ->
                if slotCount = 1 then
                    let rhs = evalFloat curves fns frame depth &calls &iters &rng expr

                    let next =
                        if op = AddAssign then
                            frame[slotOffset] + rhs
                        else
                            frame[slotOffset] - rhs

                    frame[slotOffset] <- check next
                else
                    let struct (rx, ry, rz) = evalVec3 curves fns frame depth &calls &iters &rng expr

                    let struct (nx, ny, nz) =
                        if op = AddAssign then
                            struct (
                                check (frame[slotOffset] + rx),
                                check (frame[slotOffset + 1] + ry),
                                check (frame[slotOffset + 2] + rz)
                            )
                        else
                            struct (
                                check (frame[slotOffset] - rx),
                                check (frame[slotOffset + 1] - ry),
                                check (frame[slotOffset + 2] - rz)
                            )

                    frame[slotOffset] <- nx
                    frame[slotOffset + 1] <- ny
                    frame[slotOffset + 2] <- nz
            | MulAssign
            | DivAssign ->
                let k = evalFloat curves fns frame depth &calls &iters &rng expr

                if op = DivAssign && k = 0.0 then
                    raise (EvalError(Codes.DivisionByZero, "division by zero"))

                if slotCount = 1 then
                    let next =
                        if op = MulAssign then
                            frame[slotOffset] * k
                        else
                            frame[slotOffset] / k

                    frame[slotOffset] <- check next
                else
                    let struct (nx, ny, nz) =
                        if op = MulAssign then
                            struct (
                                check (frame[slotOffset] * k),
                                check (frame[slotOffset + 1] * k),
                                check (frame[slotOffset + 2] * k)
                            )
                        else
                            struct (
                                check (frame[slotOffset] / k),
                                check (frame[slotOffset + 1] / k),
                                check (frame[slotOffset + 2] / k)
                            )

                    frame[slotOffset] <- nx
                    frame[slotOffset + 1] <- ny
                    frame[slotOffset + 2] <- nz
        | CSIf(branches, elseBranch) ->
            let mutable bi = 0
            let mutable taken = false

            while not taken && bi < branches.Length do
                let cond, body = branches[bi]

                if evalFloat curves fns frame depth &calls &iters &rng cond <> 0.0 then
                    flow <- execStmts curves fns frame depth &calls &iters &rng &scratch sink retDst retOffset &retFloat body
                    taken <- true
                else
                    bi <- bi + 1

            if not taken then
                match elseBranch with
                | Some eb ->
                    flow <- execStmts curves fns frame depth &calls &iters &rng &scratch sink retDst retOffset &retFloat eb
                | None -> ()
        | CSFor(varSlot, startExpr, endExpr, body) ->
            let startVal = evalFloat curves fns frame depth &calls &iters &rng startExpr
            let endVal = evalFloat curves fns frame depth &calls &iters &rng endExpr

            if not (isValidForBound startVal) then
                raise (
                    EvalError(
                        Codes.DomainError,
                        $"`for` start bound must be a finite integer with |bound| <= 2^53 - 1, got %s{formatNumber startVal}"
                    )
                )

            if not (isValidForBound endVal) then
                raise (
                    EvalError(
                        Codes.DomainError,
                        $"`for` end bound must be a finite integer with |bound| <= 2^53 - 1, got %s{formatNumber endVal}"
                    )
                )

            let startI = int64 startVal
            let endI = int64 endVal

            if startI <= endI then
                let mutable k = startI
                let mutable doneLoop = false

                while not doneLoop do
                    iters <- iters + 1

                    if iters > MaxLoopItersPerFiring then
                        raise (
                            EvalError(
                                Codes.EvalLimitExceeded,
                                $"maximum `for` loop iteration count (%s{string MaxLoopItersPerFiring}) exceeded"
                            )
                        )

                    frame[varSlot] <- float k

                    match execStmts curves fns frame depth &calls &iters &rng &scratch sink retDst retOffset &retFloat body with
                    | Normal
                    | Continue -> ()
                    | Break -> doneLoop <- true
                    | Return ->
                        flow <- Return
                        doneLoop <- true

                    if not doneLoop then
                        if k = endI then
                            doneLoop <- true
                        else
                            k <- k + 1L
        | CSProduce succ ->
            sink.ProducedCount <- sink.ProducedCount + 1

            for t in succ do
                sink.EnsureRoom()

                match t with
                | TPush -> sink.EmitSym Push
                | TPop -> sink.EmitSym Pop
                | TCut -> sink.EmitSym Cut
                | TMod(name, args) ->
                    let vals = evalSymArgsCore curves fns frame depth &calls &iters &rng args
                    sink.EmitSym(Mod(name, vals))
        | CSProduceBranch body ->
            let beforeLen = sink.GetCount()
            let beforeProduces = sink.ProducedCount
            // Speculatively emit Push without failing MaxModules on an empty branch;
            // committed branches check EnsureRoom on every CSProduce symbol and on Pop.
            sink.EmitSym Push
            let innerFlow = execStmts curves fns frame depth &calls &iters &rng &scratch sink retDst retOffset &retFloat body

            // Always run commit/rollback epilogue on normal exit AND on break/continue
            // before propagating control flow outward (never leaving an unmatched `[`).
            if sink.ProducedCount > beforeProduces then
                sink.EnsureRoom()
                sink.EmitSym Pop
            else
                sink.Truncate beforeLen

            flow <- innerFlow
        | CSReturn expr ->
            if isNull retDst then
                retFloat <- evalFloat curves fns frame depth &calls &iters &rng expr
            else
                evalInto curves fns frame depth &calls &iters &rng retDst retOffset expr

            flow <- Return
        | CSBreak -> flow <- Break
        | CSContinue -> flow <- Continue
        | CSForChildren arms ->
            let arena = sink.ChildrenArena
            let budget = sink.VisitBudget
            let mutable cur = sink.ChildrenHead
            let mutable doneLoop = false

            while cur <> -1 && not doneLoop do
                budget.Visits <- budget.Visits + 1L

                if budget.Cap >= 0L && budget.Visits > budget.Cap then
                    raise (
                        EvalError(
                            Codes.EvalLimitExceeded,
                            $"maximum `for_children` visit count (%s{string budget.Cap}) exceeded in pass"
                        )
                    )

                let struct (childSym, nextIdx) = arena[cur]
                cur <- nextIdx

                let mutable matched = false
                let mutable ai = 0

                while not matched && ai < arms.Length do
                    let arm = arms[ai]

                    let armMatches =
                        match arm.Formal with
                        | None -> true
                        | Some fm ->
                            match childSym with
                            | Mod(cName, cArgs) -> matchFormal fm cName cArgs frame
                            | _ -> false

                    if armMatches then
                        matched <- true

                        match
                            execStmts
                                curves
                                fns
                                frame
                                depth
                                &calls
                                &iters
                                &rng
                                &scratch
                                sink
                                retDst
                                retOffset
                                &retFloat
                                arm.Body
                        with
                        | Normal
                        | Continue -> ()
                        | Break -> doneLoop <- true
                        | Return ->
                            flow <- Return
                            doneLoop <- true
                    else
                        ai <- ai + 1

        idx <- idx + 1

    flow

/// Evaluates scalar `e` with the compiled prelude curves, functions, and parameter bindings (no RNG).
let evalWithCurves (curves: CurveDef[]) (fns: CFn[]) (args: float[]) (e: CExpr) : float =
    let mutable calls = 0
    let mutable iters = 0
    let mutable rng = Rng.create 0L

    try
        evalFloat curves fns args 0 &calls &iters &rng e
    with TaggedEvalError(code, msg) ->
        raise (EvalError(code, msg))

/// Evaluates scalar `e` with the compiled prelude functions and parameter bindings (no curves, no RNG).
let eval (fns: CFn[]) (args: float[]) (e: CExpr) : float = evalWithCurves [||] fns args e

/// Evaluates constant prelude expression `e` (`TFloat`, `TVec3`, or `TRecord`) directly into `dst[dstOffset..]`.
let evalConstInto (curves: CurveDef[]) (fns: CFn[]) (dst: float[]) (dstOffset: int) (e: CExpr) : unit =
    let mutable calls = 0
    let mutable iters = 0
    let mutable rng = Rng.create 0L

    try
        evalInto curves fns [||] 0 &calls &iters &rng dst dstOffset e
    with TaggedEvalError(code, msg) ->
        raise (EvalError(code, msg))

/// Evaluates scalar `e` with a fresh per-expression `fn` call budget (`MaxFnCallsPerExpr`)
/// while sharing per-firing `iters` and `rng` state.
let evalExpr
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (iters: byref<int>)
    (rng: byref<Rng>)
    (e: CExpr)
    : float =
    let mutable calls = 0

    try
        evalFloat curves fns frame 0 &calls &iters &rng e
    with TaggedEvalError(code, msg) ->
        raise (EvalError(code, msg))

/// Evaluates and flattens a `TMod`'s argument expressions into a runtime `float[]`,
/// giving each top-level argument expression its own `MaxFnCallsPerExpr` budget while
/// sharing per-firing `iters` and `rng` state.
let evalSymArgs
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (iters: byref<int>)
    (rng: byref<Rng>)
    (args: CExpr[])
    : float[] =
    if args.Length = 0 then
        [||]
    else
        try
            let mutable totalSlots = 0
            let mutable allDirectScalar = true

            for i = 0 to args.Length - 1 do
                let e = args[i]
                let w = exprSlotCount fns e
                totalSlots <- totalSlots + w

                if w <> 1 || not (isDirectFloatExpr fns e) then
                    allDirectScalar <- false

            if allDirectScalar then
                let res = Array.zeroCreate<float> args.Length

                for i = 0 to args.Length - 1 do
                    let mutable calls = 0
                    res[i] <- evalFloat curves fns frame 0 &calls &iters &rng args[i]

                res
            else
                let res = Array.zeroCreate<float> totalSlots
                let mutable off = 0

                for i = 0 to args.Length - 1 do
                    let e = args[i]
                    let w = exprSlotCount fns e
                    let mutable calls = 0
                    evalInto curves fns frame 0 &calls &iters &rng res off e
                    off <- off + w

                res
        with TaggedEvalError(code, msg) ->
            raise (EvalError(code, msg))

/// Executes a `-> do { ... }` or `as do { ... }` rule block with an optional
/// backward `for_children` arena view, returning `true` iff at least one `produce`
/// statement executed (`produce empty;` counts as firing). `rng` advances
/// monotonically even when 0 `produce` statements execute.
let execRuleBlockWithChildren
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (iters: byref<int>)
    (rng: byref<Rng>)
    (emitSym: Sym -> unit)
    (ensureRoom: unit -> unit)
    (getCount: unit -> int)
    (truncate: int -> unit)
    (childrenArena: ResizeArray<struct (Sym * int)>)
    (childrenHead: int)
    (visitBudget: ChildVisitBudget)
    (stmts: CStmt[])
    : bool =
    let mutable calls = 0
    let mutable scratch: float[] = null
    let mutable dummyRetFloat = 0.0

    let sink =
        { EmitSym = emitSym
          EnsureRoom = ensureRoom
          GetCount = getCount
          Truncate = truncate
          ChildrenArena = childrenArena
          ChildrenHead = childrenHead
          VisitBudget = visitBudget
          ProducedCount = 0 }

    try
        execStmts curves fns frame 0 &calls &iters &rng &scratch sink null 0 &dummyRetFloat stmts
        |> ignore

        sink.ProducedCount > 0
    with TaggedEvalError(code, msg) ->
        raise (EvalError(code, msg))

/// Executes a `-> do { ... }` or `as do { ... }` rule block without `for_children`.
let execRuleBlock
    (curves: CurveDef[])
    (fns: CFn[])
    (frame: float[])
    (iters: byref<int>)
    (rng: byref<Rng>)
    (emitSym: Sym -> unit)
    (ensureRoom: unit -> unit)
    (getCount: unit -> int)
    (truncate: int -> unit)
    (stmts: CStmt[])
    : bool =
    execRuleBlockWithChildren
        curves
        fns
        frame
        &iters
        &rng
        emitSym
        ensureRoom
        getCount
        truncate
        null
        -1
        Unchecked.defaultof<ChildVisitBudget>
        stmts

let isTrue (v: float) = v <> 0.0
