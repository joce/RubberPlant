/// Parameter-perturbation mutators (`docs/bp5-model-v1.md` §3.3):
/// `ParamLetSingle`, `ParamLetMulti`, `ParamSettings`, and `ParamFnConst`.
///
/// Pure, deterministic (`RubberPlant.Rng` + `Builtins.log`/`Builtins.exp` only),
/// reflection-free, and Native AOT compatible.
module RubberPlant.Synth.ParamMutate

open System
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Synth.Types

type ParamChange =
    { Name: string
      OldValue: float
      NewValue: float
      Scale: string }

[<Literal>]
let private MaxExactIntFloat = 9_007_199_254_740_991.0 // 2^53 - 1

let private isWholeNumber (x: float) =
    Double.IsFinite x && Math.Floor x = x

let private isExactInteger (x: float) =
    isWholeNumber x && abs x <= MaxExactIntFloat

let private isIntegerBound (b: ParamBound) (cur: float) =
    isExactInteger b.Min
    && isExactInteger b.Max
    && isExactInteger b.Default
    && isExactInteger cur
    && Double.IsFinite(b.Max - b.Min)
    && (b.Max - b.Min) >= 1.0
    && (b.Max - b.Min) <= MaxExactIntFloat

let private looksLikeCountName (name: string) =
    let lower = name.ToLowerInvariant()

    lower.EndsWith "_n"
    || lower.Contains "count"
    || lower.Contains "tiers"
    || lower.Contains "segs"
    || lower.Contains "whorls"
    || lower.Contains "petals"
    || lower.Contains "depth"
    || lower.Contains "order"
    || lower.Contains "rings"

/// Samples a value in `[lo, hi]` strictly shifted away from `cur` by at least
/// `minFrac * (hi - lo)` when possible. Handles wide bounds where `hi - lo`
/// overflows double by scaling by `0.5` before sampling. Pure and deterministic via `Rng`.
let rec private sampleLinearAway (rng: byref<Rng.Rng>) (lo: float) (hi: float) (cur: float) (minFrac: float) : float =
    let span = hi - lo

    if not (Double.IsFinite span) then
        let sampled = sampleLinearAway &rng (lo * 0.5) (hi * 0.5) (cur * 0.5) minFrac
        sampled * 2.0
    else
        let gap = minFrac * span
        let leftHi = min hi (cur - gap)
        let rightLo = max lo (cur + gap)
        let leftLen = max 0.0 (leftHi - lo)
        let rightLen = max 0.0 (hi - rightLo)
        let totalLen = leftLen + rightLen

        if totalLen > 0.0 then
            let u = rngFloat &rng * totalLen

            if u <= leftLen then
                lo + u
            else
                rightLo + (u - leftLen)
        else
            lo + rngFloat &rng * span

/// Samples a new value for `bound` shifted meaningfully away from `cur`.
let private sampleFromBound (rng: byref<Rng.Rng>) (bound: ParamBound) (cur: float) : float option =
    if not (Double.IsFinite bound.Min && Double.IsFinite bound.Max && bound.Min < bound.Max) then
        None
    else
        let useLog = bound.Scale = "log" && bound.Min > 0.0 && bound.Max > 0.0

        let raw =
            if useLog then
                let logLo = Builtins.log bound.Min
                let logHi = Builtins.log bound.Max
                let curClamped = max bound.Min (min bound.Max (if cur > 0.0 then cur else bound.Default))
                let logCur = Builtins.log curClamped
                let sampledLog = sampleLinearAway &rng logLo logHi logCur 0.15
                Builtins.exp sampledLog
            else
                let curClamped = max bound.Min (min bound.Max cur)
                sampleLinearAway &rng bound.Min bound.Max curClamped 0.15

        let clamped = max bound.Min (min bound.Max raw)

        let finalVal =
            if isIntegerBound bound cur then
                let loI = int64 (Math.Ceiling bound.Min)
                let hiI = int64 (Math.Floor bound.Max)
                let curI = int64 (Math.Round(cur, MidpointRounding.AwayFromZero))
                let rounded = int64 (Math.Round(clamped, MidpointRounding.AwayFromZero))
                let candI = max loI (min hiI rounded)

                if candI <> curI then
                    float candI
                elif hiI > loI then
                    let span = hiI - loI
                    let curInRange = curI >= loI && curI <= hiI
                    let count = if curInRange then span else span + 1L
                    let k = int64 (Math.Floor(rngFloat &rng * float count))
                    let kClamped = max 0L (min (count - 1L) k)
                    let picked = loI + kClamped
                    float (if curInRange && picked >= curI then picked + 1L else picked)
                else
                    float candI
            else
                let cleaned = roundClean clamped
                let inRange = max bound.Min (min bound.Max cleaned)
                if inRange <> cur then inRange else clamped

        if Double.IsFinite finalVal && finalVal <> cur then
            Some(if finalVal = 0.0 then 0.0 else finalVal)
        else
            None

/// Heuristic perturbation bound when no explicit `ParamBound` is supplied.
let private heuristicBound (name: string) (cur: float) : ParamBound =
    if cur = 0.0 then
        { Name = name
          Min = -0.35
          Max = 0.35
          Default = 0.0
          Scale = "linear" }
    elif isWholeNumber cur && cur >= 2.0 && cur <= 40.0 && looksLikeCountName name then
        let step = max 1.0 (Math.Round(cur * 0.30, MidpointRounding.AwayFromZero))
        let lo = max 2.0 (cur - step)
        let hi = cur + step

        { Name = name
          Min = lo
          Max = hi
          Default = cur
          Scale = "linear" }
    elif cur > 0.0 then
        { Name = name
          Min = roundClean (cur * 0.65)
          Max = roundClean (cur * 1.40)
          Default = cur
          Scale = "log" }
    else
        { Name = name
          Min = roundClean (cur * 1.40)
          Max = roundClean (cur * 0.65)
          Default = cur
          Scale = "linear" }

let private checkBaseline (file: File) : (int * Set<string>) option =
    match compileAndAnalyze verifyLimits 0L file with
    | Error _ -> None
    | Ok(model, cw, out, stats) ->
        let warns =
            effectiveWarnings model (cw @ out.Warnings)
            |> List.map _.Code
            |> Set.ofList

        Some(totalPrimitives stats.Geometry, warns)

let private verifyPerturbed (basePrims: int) (baseWarnCodes: Set<string>) (file: File) : bool =
    match compileAndAnalyze verifyLimits 0L file with
    | Error _ -> false
    | Ok(model, cw, out, stats) ->
        let warns =
            effectiveWarnings model (cw @ out.Warnings)
            |> List.map _.Code
            |> Set.ofList

        let noNewWarnings = Set.isSubset warns baseWarnCodes
        let primsOk = basePrims = 0 || totalPrimitives stats.Geometry > 0
        noNewWarnings && primsOk

let private replaceLets (replacements: Map<string, float>) (file: File) : File =
    file
    |> List.map (function
        | Let(name, e, pos) ->
            match replacements.TryFind name with
            | Some v -> Let(name, makeNumericExpr v, pos)
            | None -> Let(name, e, pos)
        | other -> other)

let serializeParamChanges (changes: ParamChange list) : string =
    writeJsonObject (fun w ->
        w.WriteStartArray "changes"

        for c in changes do
            w.WriteStartObject()
            w.WriteString("name", c.Name)
            w.WriteNumber("old", c.OldValue)
            w.WriteNumber("new", c.NewValue)
            w.WriteString("scale", c.Scale)
            w.WriteEndObject()

        w.WriteEndArray())

let private collectEligibleLets (bounds: ParamBound list) (file: File) : (string * float * ParamBound) list =
    let literalLets =
        file
        |> List.choose (function
            | Let(name, expr, _) ->
                match tryNumericLiteral expr with
                | Some v -> Some(name, v)
                | None -> None
            | _ -> None)

    if bounds.IsEmpty then
        literalLets |> List.map (fun (n, v) -> n, v, heuristicBound n v)
    else
        let byName = bounds |> List.map (fun b -> b.Name, b) |> Map.ofList

        literalLets
        |> List.choose (fun (n, v) ->
            match byName.TryFind n with
            | Some b -> Some(n, v, b)
            | None -> None)

/// Runs `ParamLetSingle` and returns the mutated AST + structured changes
/// (usable directly by `ParamMutate` + `AlphaRename` composition).
let mutateLetSingleCore
    (seed: int64)
    (bounds: ParamBound list)
    (file: File)
    : Result<File * ParamChange list, string> =
    match checkBaseline file with
    | None -> Error "input does not compile and run cleanly within budget"
    | Some(basePrims, baseWarns) ->
        let eligible = collectEligibleLets bounds file

        if eligible.IsEmpty then
            if bounds.IsEmpty then
                Error "no numeric literal `let` bindings found"
            else
                Error "no numeric literal `let` bindings match supplied bounds"
        else
            let mutable rng = Rng.create seed
            let shuffled = rngShuffle &rng (Array.ofList eligible)
            let mutable found: (File * ParamChange list) option = None
            let mutable i = 0

            while found.IsNone && i < shuffled.Length do
                let name, cur, bound = shuffled[i]
                let mutable attempt = 0

                while found.IsNone && attempt < 6 do
                    match sampleFromBound &rng bound cur with
                    | Some newVal ->
                        let candidate = replaceLets (Map.ofList [ name, newVal ]) file

                        if verifyPerturbed basePrims baseWarns candidate then
                            found <-
                                Some(
                                    candidate,
                                    [ { Name = name
                                        OldValue = cur
                                        NewValue = newVal
                                        Scale = bound.Scale } ]
                                )
                    | None -> ()

                    attempt <- attempt + 1

                i <- i + 1

            match found with
            | Some res -> Ok res
            | None -> Error "no safe parameter perturbation passed compilation and budget checks"

/// Runs `ParamLetMulti` (2-3 distinct `let` bindings) and returns the mutated AST + changes.
let mutateLetMultiCore
    (seed: int64)
    (bounds: ParamBound list)
    (file: File)
    : Result<File * ParamChange list, string> =
    match checkBaseline file with
    | None -> Error "input does not compile and run cleanly within budget"
    | Some(basePrims, baseWarns) ->
        let eligible = collectEligibleLets bounds file

        if eligible.Length < 2 then
            Error "fewer than 2 eligible numeric literal `let` bindings found"
        else
            let mutable rng = Rng.create seed
            let targetCount = if eligible.Length = 2 then 2 else 2 + rngInt &rng 2
            let arr = Array.ofList eligible
            let mutable found: (File * ParamChange list) option = None
            let mutable attempt = 0

            while found.IsNone && attempt < 16 do
                let order = rngShuffle &rng arr
                let count = if attempt < 10 then targetCount else 2
                let picked = order[0 .. count - 1]
                let mutable changes = []
                let mutable repl = Map.empty<string, float>
                let mutable okAll = true

                for name, cur, bound in picked do
                    if okAll then
                        match sampleFromBound &rng bound cur with
                        | Some newVal ->
                            repl <- repl.Add(name, newVal)

                            changes <-
                                { Name = name
                                  OldValue = cur
                                  NewValue = newVal
                                  Scale = bound.Scale }
                                :: changes
                        | None -> okAll <- false

                if okAll && changes.Length >= 2 then
                    let candidate = replaceLets repl file

                    if verifyPerturbed basePrims baseWarns candidate then
                        found <- Some(candidate, List.rev changes)

                attempt <- attempt + 1

            match found with
            | Some res -> Ok res
            | None -> Error "no safe multi-parameter perturbation passed compilation and budget checks"

let mutateLetSingle (seed: int64) (bounds: ParamBound list) (file: File) : MutationOutcome =
    match mutateLetSingleCore seed bounds file with
    | Error reason -> NotApplicable reason
    | Ok(mutated, changes) -> makeResult ParamLetSingle file mutated (serializeParamChanges changes)

let mutateLetMulti (seed: int64) (bounds: ParamBound list) (file: File) : MutationOutcome =
    match mutateLetMultiCore seed bounds file with
    | Error reason -> NotApplicable reason
    | Ok(mutated, changes) -> makeResult ParamLetMulti file mutated (serializeParamChanges changes)

// ParamSettings ---------------------------------------------------------------

type private SettingCandidate =
    | ScalarCand of key: ScalarKey * cur: float * priority: int
    | TropismCand of x: float * y: float * z: float * priority: int

let private settingPriority =
    function
    | Angle -> 0
    | Elasticity -> 0
    | Step -> 1
    | Width -> 1
    | Taper -> 1
    | Derivations -> 2
    | Time -> 2
    | WidthScale -> 3

let private sampleScalarSetting (rng: byref<Rng.Rng>) (key: ScalarKey) (cur: float) : float option =
    match key with
    | Derivations ->
        let curI = int (Math.Round(cur, MidpointRounding.AwayFromZero))

        let deltas =
            rngShuffle &rng [| 1; -1; 2; -2 |]
            |> Array.choose (fun d ->
                let next = curI + d
                if next >= 1 && next <> curI then Some(float next) else None)

        if deltas.Length > 0 then Some deltas[0] else None
    | Angle ->
        let span = max 8.0 (abs cur * 0.35)
        let lo = cur - span
        let hi = cur + span
        let v = roundClean (sampleLinearAway &rng lo hi cur 0.25)
        if Double.IsFinite v && v <> cur && v <> 0.0 then Some v else None
    | Step
    | Width
    | WidthScale ->
        if cur > 0.0 then
            let b =
                { Name = SettingKey.name (ScalarKey key)
                  Min = roundClean (cur * 0.68)
                  Max = roundClean (cur * 1.40)
                  Default = cur
                  Scale = "log" }

            sampleFromBound &rng b cur
        else
            let v = roundClean (0.15 + rngFloat &rng * 0.35)
            Some v
    | Taper ->
        let lo = max 0.0 (cur - 22.0)
        let hi = min 95.0 (cur + 22.0)

        if hi - lo >= 4.0 then
            let v = roundClean (sampleLinearAway &rng lo hi cur 0.25)
            if Double.IsFinite v && v >= 0.0 && v <= 100.0 && v <> cur then Some v else None
        else
            None
    | Elasticity ->
        if cur = 0.0 then
            Some(roundClean (0.06 + rngFloat &rng * 0.20))
        else
            let b =
                if cur > 0.0 then
                    { Name = "elasticity"
                      Min = roundClean (cur * 0.55)
                      Max = roundClean (cur * 1.55)
                      Default = cur
                      Scale = "log" }
                else
                    { Name = "elasticity"
                      Min = roundClean (cur * 1.55)
                      Max = roundClean (cur * 0.55)
                      Default = cur
                      Scale = "linear" }

            sampleFromBound &rng b cur
    | Time ->
        if cur > 0.0 then
            let b =
                { Name = "time"
                  Min = roundClean (cur * 0.70)
                  Max = roundClean (cur * 1.35)
                  Default = cur
                  Scale = "log" }

            sampleFromBound &rng b cur
        else
            Some(roundClean (0.5 + rngFloat &rng * 1.5))

let private replaceSettingEntry (newEntry: SettingEntry) (file: File) : File =
    let targetKey = SettingEntry.key newEntry

    file
    |> List.map (function
        | Settings(entries, pos) ->
            let updated =
                entries
                |> List.map (fun e -> if SettingEntry.key e = targetKey then newEntry else e)

            Settings(updated, pos)
        | other -> other)

let mutateSettings (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(basePrims, baseWarns) ->
        let candidates =
            file
            |> List.collect (function
                | Settings(entries, _) ->
                    entries
                    |> List.choose (function
                        | ScalarEntry(k, e, _) ->
                            tryNumericLiteral e |> Option.map (fun v -> ScalarCand(k, v, settingPriority k))
                        | VectorEntry(Tropism, x, y, z, _) ->
                            match tryNumericLiteral x, tryNumericLiteral y, tryNumericLiteral z with
                            | Some vx, Some vy, Some vz -> Some(TropismCand(vx, vy, vz, 0))
                            | _ -> None
                        | VectorExprEntry _ -> None)
                | _ -> [])

        if candidates.IsEmpty then
            NotApplicable "no numeric literal settings entries found to perturb"
        else
            let mutable rng = Rng.create seed

            // Group by priority so geometry-impacting settings are preferred over `width_scale`.
            let ordered =
                candidates
                |> List.groupBy (function
                    | ScalarCand(_, _, p) -> p
                    | TropismCand(_, _, _, p) -> p)
                |> List.sortBy fst
                |> List.collect (fun (_, grp) -> rngShuffle &rng (Array.ofList grp) |> Array.toList)

            let mutable found: (File * string) option = None
            let mutable idx = 0

            while found.IsNone && idx < ordered.Length do
                match ordered[idx] with
                | ScalarCand(k, cur, _) ->
                    let mutable attempt = 0

                    while found.IsNone && attempt < 6 do
                        match sampleScalarSetting &rng k cur with
                        | Some newVal ->
                            let entry = ScalarEntry(k, makeNumericExpr newVal, synthPos)
                            let candidate = replaceSettingEntry entry file

                            if verifyPerturbed basePrims baseWarns candidate then
                                let meta =
                                    writeJsonObject (fun w ->
                                        w.WriteString("setting", SettingKey.name (ScalarKey k))
                                        w.WriteNumber("old", cur)
                                        w.WriteNumber("new", newVal))

                                found <- Some(candidate, meta)
                        | None -> ()

                        attempt <- attempt + 1
                | TropismCand(vx, vy, vz, _) ->
                    let mutable attempt = 0

                    while found.IsNone && attempt < 6 do
                        let dx = roundClean ((if rngInt &rng 2 = 0 then 1.0 else -1.0) * (0.20 + rngFloat &rng * 0.45))
                        let dz = roundClean ((if rngInt &rng 2 = 0 then 1.0 else -1.0) * (0.10 + rngFloat &rng * 0.30))
                        let nx = roundClean (vx + dx)
                        let nz = roundClean (vz + dz)

                        if not (nx = 0.0 && vy = 0.0 && nz = 0.0) && (nx <> vx || nz <> vz) then
                            let entry =
                                VectorEntry(Tropism, makeNumericExpr nx, makeNumericExpr vy, makeNumericExpr nz, synthPos)

                            let candidate = replaceSettingEntry entry file

                            if verifyPerturbed basePrims baseWarns candidate then
                                let meta =
                                    writeJsonObject (fun w ->
                                        w.WriteString("setting", "tropism")
                                        w.WriteStartArray "old"
                                        w.WriteNumberValue vx
                                        w.WriteNumberValue vy
                                        w.WriteNumberValue vz
                                        w.WriteEndArray()
                                        w.WriteStartArray "new"
                                        w.WriteNumberValue nx
                                        w.WriteNumberValue vy
                                        w.WriteNumberValue nz
                                        w.WriteEndArray())

                                found <- Some(candidate, meta)

                        attempt <- attempt + 1

                idx <- idx + 1

            match found with
            | Some(mutated, meta) -> makeResult ParamSettings file mutated meta
            | None -> NotApplicable "no safe setting perturbation passed compilation and budget checks"

// ParamFnConst ----------------------------------------------------------------

type private FnLitSite =
    { FnItemIndex: int
      FnName: string
      LitIndex: int
      Current: float
      MinBound: float option
      MaxBound: float option }

let private collectFnLiteralSites (fnItemIndex: int) (decl: FnDecl) : FnLitSite list =
    let sites = ResizeArray<FnLitSite>()
    let mutable counter = 0

    let addSite (cur: float) (lo: float option) (hi: float option) =
        let idx = counter
        counter <- counter + 1

        if Double.IsFinite cur && cur <> 0.0 then
            let validBounds =
                match lo, hi with
                | Some a, Some b -> a < b
                | _ -> true

            if validBounds then
                sites.Add
                    { FnItemIndex = fnItemIndex
                      FnName = decl.Name
                      LitIndex = idx
                      Current = cur
                      MinBound = lo
                      MaxBound = hi }

    let skipLiteral () = counter <- counter + 1

    let rec skipExpr (e: Expr) =
        match e with
        | Num _
        | Neg(Num _) -> counter <- counter + 1
        | Neg inner
        | Not inner -> skipExpr inner
        | Ident _ -> ()
        | Binary(_, a, b) ->
            skipExpr a
            skipExpr b
        | Call(_, args, _) ->
            for a in args do
                skipExpr a
        | FieldAccess(t, _, _) -> skipExpr t
        | RecordLit(_, _, fields, _) ->
            for _, _, v in fields do
                skipExpr v
        | RecordWith(t, fields, _) ->
            skipExpr t

            for _, _, v in fields do
                skipExpr v
        | IfExpr(bs, eb, _) ->
            for c, b, _ in bs do
                skipExpr c
                skipExpr b

            skipExpr eb

    let rec walk (lo: float option) (hi: float option) (e: Expr) =
        match e with
        | Num v -> addSite (if v = 0.0 then 0.0 else v) lo hi
        | Neg(Num v) ->
            let nv = -v
            addSite (if nv = 0.0 then 0.0 else nv) lo hi
        | Neg inner -> walk None None inner
        | Not inner -> walk None None inner
        | Ident _ -> ()
        | Binary((Div | Mod), a, b) ->
            walk None None a

            match tryNumericLiteral b with
            | Some v when v > 0.0 -> addSite v (Some(max 0.05 (v * 0.5))) None
            | Some v when v < 0.0 -> addSite v None (Some(min -0.05 (v * 0.5)))
            | Some _ -> skipLiteral ()
            | None -> walk None None b
        | Binary(_, a, b) ->
            walk None None a
            walk None None b
        | Call("smoothstep", [ e0; e1; x ], _) ->
            // Guard smoothstep edges so e0 < e1 strictly holds, keeping `counter`
            // strictly synchronized with `replaceNthLiteral`.
            match tryNumericLiteral e0, tryNumericLiteral e1 with
            | Some v0, Some v1 ->
                if v0 = 0.0 || v1 - v0 < 0.12 then
                    skipLiteral ()
                else
                    addSite v0 None (Some(v1 - 0.05))

                if v1 = 1.0 || v1 - v0 < 0.12 then
                    skipLiteral ()
                else
                    addSite v1 (Some(v0 + 0.05)) None
            | Some _, None ->
                skipLiteral ()
                skipExpr e1
            | None, Some _ ->
                skipExpr e0
                skipLiteral ()
            | None, None ->
                skipExpr e0
                skipExpr e1

            walk None None x
        | Call("clamp", [ x; loExpr; hiExpr ], _) ->
            walk None None x

            // Protect normalized clamp(x, 0, 1) and dynamic bounds while keeping
            // `counter` strictly synchronized with `replaceNthLiteral`.
            match tryNumericLiteral loExpr, tryNumericLiteral hiExpr with
            | Some v0, Some v1 ->
                if (v0 = 0.0 && v1 = 1.0) || v1 - v0 < 0.12 then
                    skipLiteral ()
                    skipLiteral ()
                else
                    addSite v0 None (Some(v1 - 0.05))
                    addSite v1 (Some(v0 + 0.05)) None
            | Some _, None ->
                skipLiteral ()
                skipExpr hiExpr
            | None, Some _ ->
                skipExpr loExpr
                skipLiteral ()
            | None, None ->
                skipExpr loExpr
                skipExpr hiExpr
        | Call(("sqrt" | "log"), [ arg ], _) ->
            match tryNumericLiteral arg with
            | Some v when v > 0.0 -> addSite v (Some 0.05) None
            | Some _ -> skipLiteral ()
            | None -> walk None None arg
        | Call(_, args, _) ->
            for a in args do
                walk None None a
        | FieldAccess(t, _, _) -> walk None None t
        | RecordLit(_, _, fields, _) ->
            for _, _, v in fields do
                walk None None v
        | RecordWith(t, fields, _) ->
            walk None None t

            for _, _, v in fields do
                walk None None v
        | IfExpr(bs, eb, _) ->
            for c, b, _ in bs do
                walk None None c
                walk None None b

            walk None None eb

    match decl.Body with
    | FnExprBody body -> walk None None body
    | FnBlockBody _ -> ()

    List.ofSeq sites

let private replaceNthLiteral (targetIdx: int) (newVal: float) (expr: Expr) : Expr =
    let mutable counter = 0

    let rec go (e: Expr) : Expr =
        match e with
        | Num _
        | Neg(Num _) ->
            let idx = counter
            counter <- counter + 1
            if idx = targetIdx then makeNumericExpr newVal else e
        | Neg inner -> Neg(go inner)
        | Not inner -> Not(go inner)
        | Ident _ -> e
        | Binary(op, a, b) -> Binary(op, go a, go b)
        | Call(name, args, pos) -> Call(name, args |> List.map go, pos)
        | FieldAccess(t, f, fp) -> FieldAccess(go t, f, fp)
        | RecordLit(tn, tp, fs, p) -> RecordLit(tn, tp, fs |> List.map (fun (fn, fp, v) -> fn, fp, go v), p)
        | RecordWith(t, fs, p) -> RecordWith(go t, fs |> List.map (fun (fn, fp, v) -> fn, fp, go v), p)
        | IfExpr(bs, eb, p) -> IfExpr(bs |> List.map (fun (c, b, bp) -> go c, go b, bp), go eb, p)

    go expr

let mutateFnConst (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(basePrims, baseWarns) ->
        let allSites =
            file
            |> List.indexed
            |> List.collect (fun (idx, item) ->
                match item with
                | Fn decl -> collectFnLiteralSites idx decl
                | _ -> [])

        if allSites.IsEmpty then
            NotApplicable "no safe numeric literals found inside `fn` bodies"
        else
            let mutable rng = Rng.create seed
            let shuffled = rngShuffle &rng (Array.ofList allSites)
            let mutable found: (File * FnLitSite * float) option = None
            let mutable i = 0

            while found.IsNone && i < shuffled.Length do
                let site = shuffled[i]
                let cur = site.Current
                let rawLo = if cur > 0.0 then cur * 0.68 else cur * 1.35
                let rawHi = if cur > 0.0 then cur * 1.35 else cur * 0.68
                let lo = match site.MinBound with Some m -> max m rawLo | None -> rawLo
                let hi = match site.MaxBound with Some m -> min m rawHi | None -> rawHi

                if hi > lo then
                    let b =
                        { Name = site.FnName
                          Min = lo
                          Max = hi
                          Default = max lo (min hi cur)
                          Scale = if lo > 0.0 && hi > 0.0 then "log" else "linear" }

                    let mutable attempt = 0

                    while found.IsNone && attempt < 5 do
                        match sampleFromBound &rng b cur with
                        | Some newVal ->
                            let candidate =
                                file
                                |> List.mapi (fun idx item ->
                                    if idx = site.FnItemIndex then
                                        match item with
                                        | Fn decl ->
                                            match decl.Body with
                                            | FnExprBody body ->
                                                Fn
                                                    { decl with
                                                        Body = FnExprBody(replaceNthLiteral site.LitIndex newVal body) }
                                            | FnBlockBody _ -> Fn decl
                                        | other -> other
                                    else
                                        item)

                            if verifyPerturbed basePrims baseWarns candidate then
                                found <- Some(candidate, site, newVal)
                        | None -> ()

                        attempt <- attempt + 1

                i <- i + 1

            match found with
            | Some(mutated, site, newVal) ->
                let meta =
                    writeJsonObject (fun w ->
                        w.WriteString("fn", site.FnName)
                        w.WriteNumber("literal_index", site.LitIndex)
                        w.WriteNumber("old", site.Current)
                        w.WriteNumber("new", newVal))

                makeResult ParamFnConst file mutated meta
            | None -> NotApplicable "no safe `fn` literal perturbation passed compilation and budget checks"
