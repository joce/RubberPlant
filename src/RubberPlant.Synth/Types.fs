/// Shared types, wire serialization, deterministic RNG helpers, and AST
/// utilities for `RubberPlant.Synth` mutators (`docs/bp5-model-v1.md` §3.3).
///
/// Pure, deterministic (`RubberPlant.Rng` only), reflection-free, and Native AOT
/// compatible.
module RubberPlant.Synth.Types

open System
open System.Collections.Generic
open System.Globalization
open System.IO
open System.Text
open System.Text.Encodings.Web
open System.Text.Json
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model

/// All 17 deterministic mutation operations (`docs/bp5-model-v1.md` §3.3).
type MutationOp =
    | AlphaRename
    | ParamLetSingle
    | ParamLetMulti
    | ParamSettings
    | ParamFnConst
    | StructStripWeight
    | StructAddWeight
    | StructInlineFn
    | StructInlineAs
    | StructStripQueryP
    | StructTruncateOrder
    | StructStripGcOrgans
    | StructPolyGcSwap
    | FaultSyntax
    | FaultScope
    | FaultBudgetOrDomain
    | FaultWarningOrBlank

module MutationOp =
    /// Canonical wire name (snake_case) used across CLI `--op`, `batch --json`,
    /// JSON outputs, and Python bridge.
    let toWireName =
        function
        | AlphaRename -> "alpha_rename"
        | ParamLetSingle -> "param_let_single"
        | ParamLetMulti -> "param_let_multi"
        | ParamSettings -> "param_settings"
        | ParamFnConst -> "param_fn_const"
        | StructStripWeight -> "struct_strip_weight"
        | StructAddWeight -> "struct_add_weight"
        | StructInlineFn -> "struct_inline_fn"
        | StructInlineAs -> "struct_inline_as"
        | StructStripQueryP -> "struct_strip_query_p"
        | StructTruncateOrder -> "struct_truncate_order"
        | StructStripGcOrgans -> "struct_strip_gc_organs"
        | StructPolyGcSwap -> "struct_poly_gc_swap"
        | FaultSyntax -> "fault_syntax"
        | FaultScope -> "fault_scope"
        | FaultBudgetOrDomain -> "fault_budget_or_domain"
        | FaultWarningOrBlank -> "fault_warning_or_blank"

    let all: MutationOp list =
        [ AlphaRename
          ParamLetSingle
          ParamLetMulti
          ParamSettings
          ParamFnConst
          StructStripWeight
          StructAddWeight
          StructInlineFn
          StructInlineAs
          StructStripQueryP
          StructTruncateOrder
          StructStripGcOrgans
          StructPolyGcSwap
          FaultSyntax
          FaultScope
          FaultBudgetOrDomain
          FaultWarningOrBlank ]

    let private byWireName: Map<string, MutationOp> =
        all |> List.map (fun op -> toWireName op, op) |> Map.ofList

    let tryParse (s: string) : MutationOp option =
        if String.IsNullOrEmpty s then None else byWireName.TryFind s

    let direction =
        function
        | AlphaRename -> "invariant"
        | ParamLetSingle
        | ParamLetMulti
        | ParamSettings
        | ParamFnConst
        | StructAddWeight
        | StructPolyGcSwap -> "forward"
        | StructStripWeight
        | StructInlineFn
        | StructInlineAs
        | StructStripQueryP
        | StructTruncateOrder
        | StructStripGcOrgans -> "reverse_ablation"
        | FaultSyntax
        | FaultScope
        | FaultBudgetOrDomain
        | FaultWarningOrBlank -> "fault_inject"

/// Parameter tuning bounds matching `corpus/manifest.json` `tunable_params`.
type ParamBound =
    { Name: string
      Min: float
      Max: float
      Default: float
      Scale: string }

/// Output of a successfully applied mutation.
type MutationResult =
    { Op: MutationOp
      Direction: string
      BeforeSource: string
      AfterSource: string
      MetadataJson: string }

/// Outcome of running a mutator on a parsed AST.
type MutationOutcome =
    | Applied of MutationResult
    | NotApplicable of string
    | Failed of string

// JSON serialization & bounds parsing (zero reflection, Native AOT safe) ------

let compactJsonOptions =
    JsonWriterOptions(Indented = false, Encoder = JavaScriptEncoder.UnsafeRelaxedJsonEscaping)

let writeJsonObject (writeFields: Utf8JsonWriter -> unit) : string =
    use stream = new MemoryStream()

    (use w = new Utf8JsonWriter(stream, compactJsonOptions)
     w.WriteStartObject()
     writeFields w
     w.WriteEndObject())

    Encoding.UTF8.GetString(stream.ToArray())

/// Formats a `MutationOutcome` as single-line LF-terminated UTF-8 JSON.
let formatOutcomeJson (outcome: MutationOutcome) : string =
    use stream = new MemoryStream()

    (use w = new Utf8JsonWriter(stream, compactJsonOptions)
     w.WriteStartObject()

     match outcome with
     | Applied res ->
         w.WriteBoolean("ok", true)
         w.WriteString("op", MutationOp.toWireName res.Op)
         w.WriteString("direction", res.Direction)
         w.WriteString("before", res.BeforeSource)
         w.WriteString("after", res.AfterSource)
         w.WritePropertyName "metadata"
         w.WriteRawValue(if String.IsNullOrWhiteSpace res.MetadataJson then "{}" else res.MetadataJson)
     | NotApplicable detail ->
         w.WriteBoolean("ok", false)
         w.WriteString("reason", "not_applicable")
         w.WriteString("detail", detail)
     | Failed detail ->
         w.WriteBoolean("ok", false)
         w.WriteString("reason", "failed")
         w.WriteString("detail", detail)

     w.WriteEndObject())

    stream.WriteByte(byte '\n')
    Encoding.UTF8.GetString(stream.ToArray())

/// Parses `--bounds-json` (a JSON array of `{name, min, max, default, scale}` objects).
let parseBoundsJson (raw: string) : Result<ParamBound list, string> =
    if String.IsNullOrWhiteSpace raw then
        Error "bounds JSON cannot be empty"
    else
        try
            use doc = JsonDocument.Parse(raw, JsonDocumentOptions(MaxDepth = 16))
            let root = doc.RootElement

            if root.ValueKind <> JsonValueKind.Array then
                Error "bounds JSON must be a JSON array"
            else
                let out = ResizeArray<ParamBound>()
                let seenNames = HashSet<string>(StringComparer.Ordinal)
                let mutable err: string option = None
                let mutable idx = 0

                let fail msg =
                    if err.IsNone then
                        err <- Some $"bounds[%s{string idx}]: %s{msg}"

                for elem in root.EnumerateArray() do
                    if err.IsNone then
                        if elem.ValueKind <> JsonValueKind.Object then
                            fail "expected a JSON object"
                        else
                            let seen = HashSet<string>(StringComparer.Ordinal)
                            let mutable nameOpt: string option = None
                            let mutable minOpt: float option = None
                            let mutable maxOpt: float option = None
                            let mutable defOpt: float option = None
                            let mutable scaleOpt: string option = None

                            let readFinite (propName: string) (v: JsonElement) =
                                if v.ValueKind <> JsonValueKind.Number then
                                    fail $"'%s{propName}' must be a finite number"
                                    None
                                else
                                    let x = v.GetDouble()

                                    if not (Double.IsFinite x) then
                                        fail $"'%s{propName}' must be finite"
                                        None
                                    else
                                        Some x

                            for prop in elem.EnumerateObject() do
                                if not (seen.Add prop.Name) then
                                    fail $"duplicate property '%s{prop.Name}'"
                                elif err.IsNone then
                                    match prop.Name with
                                    | "name" ->
                                        if prop.Value.ValueKind = JsonValueKind.String then
                                            let s = prop.Value.GetString()

                                            if String.IsNullOrWhiteSpace s then
                                                fail "'name' must be a non-empty string"
                                            else
                                                nameOpt <- Some s
                                        else
                                            fail "'name' must be a string"
                                    | "min" -> minOpt <- readFinite "min" prop.Value
                                    | "max" -> maxOpt <- readFinite "max" prop.Value
                                    | "default" -> defOpt <- readFinite "default" prop.Value
                                    | "scale" ->
                                        if prop.Value.ValueKind = JsonValueKind.String then
                                            let s = prop.Value.GetString()

                                            if s = "linear" || s = "log" then
                                                scaleOpt <- Some s
                                            else
                                                fail $"'scale' must be 'linear' or 'log', got '%s{s}'"
                                        else
                                            fail "'scale' must be a string"
                                    | "description" ->
                                        // Allow optional corpus manifest description field cleanly.
                                        if
                                            prop.Value.ValueKind <> JsonValueKind.String
                                            && prop.Value.ValueKind <> JsonValueKind.Null
                                        then
                                            fail "'description' must be a string or null"
                                    | other -> fail $"unknown property '%s{other}'"

                            if err.IsNone then
                                match nameOpt, minOpt, maxOpt, defOpt, scaleOpt with
                                | None, _, _, _, _ -> fail "missing required property 'name'"
                                | _, None, _, _, _ -> fail "missing required property 'min'"
                                | _, _, None, _, _ -> fail "missing required property 'max'"
                                | _, _, _, None, _ -> fail "missing required property 'default'"
                                | _, _, _, _, None -> fail "missing required property 'scale'"
                                | Some n, Some lo, Some hi, Some defv, Some sc ->
                                    if not (seenNames.Add n) then
                                        fail $"duplicate bound name '%s{n}'"
                                    elif lo >= hi then
                                        fail "must have 'min' < 'max'"
                                    elif sc = "log" && lo <= 0.0 then
                                        fail "log-scale bound requires 'min' > 0"
                                    else
                                        out.Add
                                            { Name = n
                                              Min = lo
                                              Max = hi
                                              Default = defv
                                              Scale = sc }

                    idx <- idx + 1

                match err with
                | Some msg -> Error msg
                | None -> Ok(List.ofSeq out)
        with
        | :? JsonException as ex -> Error $"invalid bounds JSON: %s{ex.Message}"
        | :? InvalidOperationException as ex -> Error $"invalid bounds JSON: %s{ex.Message}"

// Deterministic RNG helpers (SplitMix64 via RubberPlant.Rng) ------------------

let rngFloat (rng: byref<Rng.Rng>) : float =
    let struct (u, next) = Rng.next rng
    rng <- next
    u

/// Uniform integer in `[0, count - 1]`. Requires `count > 0`.
let rngInt (rng: byref<Rng.Rng>) (count: int) : int =
    if count <= 1 then
        0
    else
        let u = rngFloat &rng
        let idx = int (Math.Floor(u * float count))
        if idx >= count then count - 1 elif idx < 0 then 0 else idx

/// Fisher-Yates shuffle returning a new array deterministically.
let rngShuffle (rng: byref<Rng.Rng>) (items: 'a array) : 'a array =
    let arr = Array.copy items

    for i = arr.Length - 1 downto 1 do
        let j = rngInt &rng (i + 1)
        let tmp = arr[i]
        arr[i] <- arr[j]
        arr[j] <- tmp

    arr

/// Synthetic placeholder position for newly constructed AST nodes.
let synthPos: Pos = { Line = 1; Column = 1 }

/// Safety verification limits matching the Python bridge default budget.
let verifyLimits: Limits =
    { MaxModules = Some 200_000
      MaxPrimitives = Some 100_000
      MaxPasses = Limits.defaults.MaxPasses }

/// Total geometric primitives emitted in `Stats.Geometry`.
let totalPrimitives (g: Stats.GeometryStats) : int =
    g.SegmentCount + g.PolygonCount + g.GcCount + g.SurfaceCount

/// Maximum branch order observed in `Stats.Geometry` (`-1` if no primitives).
let maxBranchOrder (g: Stats.GeometryStats) : int =
    if g.BranchOrder.IsEmpty then
        -1
    else
        g.BranchOrder |> List.map _.Order |> List.max

/// Evaluates `file` under `limits` (with optional `seed`) and returns
/// `(model, checkerWarnings, output, stats)`.
let compileAndAnalyze
    (limits: Limits)
    (seed: int64)
    (file: File)
    : Result<Model * Diagnostic list * Pipeline.Output * Stats.Stats, Diagnostic list> =
    match Checker.check file with
    | Error diags -> Error diags
    | Ok(model, checkWarnings) ->
        let seeded =
            { model with
                Settings = { model.Settings with Seed = seed } }

        match Pipeline.runWith limits seeded with
        | Error diags -> Error diags
        | Ok output ->
            match
                Stats.analyze
                    output.Derived
                    output.Drawing
                    output.DerivationTrace
                    output.Geometry
                    output.TurtleTrace
            with
            | Error diags -> Error diags
            | Ok stats -> Ok(seeded, checkWarnings, output, stats)

/// Filters out `RP0306` undeclared-surface warnings only when a model declares
/// `include` files (since `mutate` runs purely in memory without surface I/O).
let effectiveWarnings (model: Model) (warnings: Diagnostic list) : Diagnostic list =
    if model.Includes.IsEmpty then
        warnings
    else
        warnings |> List.filter (fun w -> w.Code <> Codes.UndeclaredSurface)

/// Formats a float to 4 significant digits cleanly while keeping round-trip finiteness.
let roundClean (v: float) : float =
    if not (Double.IsFinite v) || v = 0.0 then
        0.0
    else
        let s = v.ToString("G4", CultureInfo.InvariantCulture)

        match Double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture) with
        | true, parsed when Double.IsFinite parsed -> if parsed = 0.0 then 0.0 else parsed
        | _ -> v

// AST structural helpers ------------------------------------------------------

let private v1BuiltinCalls: Set<string> = Builtins.specialBuiltinNames

let private isV1ContourModule (name: string) =
    name = "Contour" || name = "ContourBlend"

let rec private exprHasV1Features (e: Expr) : bool =
    match e with
    | Num _
    | Ident _ -> false
    | Call(name, args, _) -> v1BuiltinCalls.Contains name || (args |> List.exists exprHasV1Features)
    | FieldAccess _
    | RecordLit _
    | RecordWith _
    | IfExpr _ -> true
    | Neg x
    | Not x -> exprHasV1Features x
    | Binary(_, a, b) -> exprHasV1Features a || exprHasV1Features b

let rec private actualStringHasV1Features (elems: ActualString) : bool =
    elems
    |> List.exists (function
        | Module m -> isV1ContourModule m.Name || (m.Args |> List.exists exprHasV1Features)
        | Branch b -> actualStringHasV1Features b
        | Cut -> false)

let rec private rightHasV1Features (elems: RightElem list) : bool =
    elems
    |> List.exists (function
        | RModule fm -> isV1ContourModule fm.Name
        | RAny -> false
        | RBranch b -> rightHasV1Features b)

let private headHasV1Features (h: Head) : bool =
    h.LeftKind = NewContext
    || h.RightKind = NewContext
    || isV1ContourModule h.Pred.Name
    || (h.Left
        |> List.exists (function
            | LModule fm -> isV1ContourModule fm.Name
            | LAny -> false))
    || rightHasV1Features h.Right

let private ruleHasV1Features (rule: Rule) : bool =
    match rule with
    | Production(h, body, _) ->
        headHasV1Features h
        || match body with
           | ProdSimple s -> actualStringHasV1Features s
           | ProdBlock _ -> true
           | ProdGuarded(bs, e) ->
               (bs |> List.exists (fun b -> exprHasV1Features b.Guard || actualStringHasV1Features b.Successor))
               || (e |> Option.exists actualStringHasV1Features)
           | ProdWeighted(bs, e) ->
               (bs
                |> List.exists (fun b ->
                    Option.exists exprHasV1Features b.Guard
                    || exprHasV1Features b.Weight
                    || actualStringHasV1Features b.Successor))
               || (e |> Option.exists actualStringHasV1Features)
    | Interpretation(h, body, _) ->
        headHasV1Features h
        || match body with
           | InterpSimple s -> actualStringHasV1Features s
           | InterpBlock _ -> true
           | InterpGuarded(bs, e) ->
               (bs |> List.exists (fun b -> exprHasV1Features b.Guard || actualStringHasV1Features b.Successor))
               || (e |> Option.exists actualStringHasV1Features)

/// Returns `true` if `file` uses any `v1.0-P1` AST feature, `Contour`/`ContourBlend`
/// module, or `Vec3`/`rand`/`randn` built-in call (`docs/v1.0-p1-spec.md` §8.1).
let hasV1Features (file: File) : bool =
    file
    |> List.exists (function
        | Record _
        | ModuleDeclItem _
        | Curve _
        | Contour _
        | Schedule _
        | Group _ -> true
        | Settings(entries, _) ->
            entries
            |> List.exists (function
                | VectorExprEntry _ -> true
                | ScalarEntry(_, e, _) -> exprHasV1Features e
                | VectorEntry(_, x, y, z, _) ->
                    exprHasV1Features x || exprHasV1Features y || exprHasV1Features z)
        | Let(_, e, _) -> exprHasV1Features e
        | Fn d ->
            (d.Params |> List.exists (fun p -> p.Type.IsSome))
            || match d.Body with
               | FnBlockBody _ -> true
               | FnExprBody e -> exprHasV1Features e
        | Include(name, _, _, _) -> isV1ContourModule name
        | Ignore(names, _)
        | Consider(names, _) -> names |> List.exists (fun (n, _) -> isV1ContourModule n)
        | Axiom(a, _) -> actualStringHasV1Features a
        | RuleItem r -> ruleHasV1Features r
        | TimedRuleItem tr ->
            isV1ContourModule tr.Name
            || exprHasV1Features tr.TerminalAge
            || actualStringHasV1Features tr.Successor)

let rec exprNodeCount (e: Expr) : int =
    match e with
    | Num _
    | Ident _ -> 1
    | Neg x
    | Not x -> 1 + exprNodeCount x
    | Binary(_, a, b) -> 1 + exprNodeCount a + exprNodeCount b
    | Call(_, args, _) -> 1 + (args |> List.sumBy exprNodeCount)
    | FieldAccess(t, _, _) -> 1 + exprNodeCount t
    | RecordLit(_, _, fields, _) -> 1 + (fields |> List.sumBy (fun (_, _, v) -> exprNodeCount v))
    | RecordWith(t, fields, _) -> 1 + exprNodeCount t + (fields |> List.sumBy (fun (_, _, v) -> exprNodeCount v))
    | IfExpr(bs, eb, _) ->
        1 + exprNodeCount eb + (bs |> List.sumBy (fun (c, b, _) -> exprNodeCount c + exprNodeCount b))

let rec exprEqualIgnorePos (a: Expr) (b: Expr) : bool =
    let fieldsEqual fs1 fs2 =
        List.length fs1 = List.length fs2
        && List.forall2 (fun (n1, _, e1) (n2, _, e2) -> n1 = n2 && exprEqualIgnorePos e1 e2) fs1 fs2

    match a, b with
    | Num x, Num y -> BitConverter.DoubleToInt64Bits(if x = 0.0 then 0.0 else x) = BitConverter.DoubleToInt64Bits(if y = 0.0 then 0.0 else y)
    | Ident(x, _), Ident(y, _) -> x = y
    | Call(f1, a1, _), Call(f2, a2, _) ->
        f1 = f2 && a1.Length = a2.Length && List.forall2 exprEqualIgnorePos a1 a2
    | FieldAccess(t1, f1, _), FieldAccess(t2, f2, _) -> f1 = f2 && exprEqualIgnorePos t1 t2
    | RecordLit(n1, _, fs1, _), RecordLit(n2, _, fs2, _) -> n1 = n2 && fieldsEqual fs1 fs2
    | RecordWith(t1, fs1, _), RecordWith(t2, fs2, _) -> exprEqualIgnorePos t1 t2 && fieldsEqual fs1 fs2
    | IfExpr(bs1, eb1, _), IfExpr(bs2, eb2, _) ->
        bs1.Length = bs2.Length
        && exprEqualIgnorePos eb1 eb2
        && List.forall2 (fun (c1, b1, _) (c2, b2, _) -> exprEqualIgnorePos c1 c2 && exprEqualIgnorePos b1 b2) bs1 bs2
    | Neg x, Neg y -> exprEqualIgnorePos x y
    | Not x, Not y -> exprEqualIgnorePos x y
    | Binary(o1, l1, r1), Binary(o2, l2, r2) ->
        o1 = o2 && exprEqualIgnorePos l1 l2 && exprEqualIgnorePos r1 r2
    | _ -> false

let exprOptionEqualIgnorePos (a: Expr option) (b: Expr option) : bool =
    match a, b with
    | None, None -> true
    | Some x, Some y -> exprEqualIgnorePos x y
    | _ -> false

let rec collectExprIdents (acc: HashSet<string>) (e: Expr) =
    match e with
    | Num _ -> ()
    | Ident(name, _) -> acc.Add name |> ignore
    | Call(_, args, _) ->
        for a in args do
            collectExprIdents acc a
    | FieldAccess(t, _, _) -> collectExprIdents acc t
    | RecordLit(_, _, fields, _) ->
        for _, _, v in fields do
            collectExprIdents acc v
    | RecordWith(t, fields, _) ->
        collectExprIdents acc t

        for _, _, v in fields do
            collectExprIdents acc v
    | IfExpr(bs, eb, _) ->
        for c, b, _ in bs do
            collectExprIdents acc c
            collectExprIdents acc b

        collectExprIdents acc eb
    | Neg x
    | Not x -> collectExprIdents acc x
    | Binary(_, a, b) ->
        collectExprIdents acc a
        collectExprIdents acc b

let exprMentionsAny (names: Set<string>) (e: Expr) : bool =
    let rec go =
        function
        | Num _ -> false
        | Ident(n, _) -> names.Contains n
        | Call(_, args, _) -> args |> List.exists go
        | FieldAccess(t, _, _) -> go t
        | RecordLit(_, _, fields, _) -> fields |> List.exists (fun (_, _, v) -> go v)
        | RecordWith(t, fields, _) -> go t || (fields |> List.exists (fun (_, _, v) -> go v))
        | IfExpr(bs, eb, _) -> go eb || (bs |> List.exists (fun (c, b, _) -> go c || go b))
        | Neg x
        | Not x -> go x
        | Binary(_, a, b) -> go a || go b

    go e

let rec mapActualStringExprs (f: Expr -> Expr) (elems: ActualString) : ActualString =
    elems
    |> List.map (function
        | Module m -> Module { m with Args = m.Args |> List.map f }
        | Branch b -> Branch(mapActualStringExprs f b)
        | Cut -> Cut)

let rec collectActualModules (elems: ActualString) : ActualModule list =
    elems
    |> List.collect (function
        | Module m -> [ m ]
        | Branch b -> collectActualModules b
        | Cut -> [])

let rec actualElemCount (elems: ActualString) : int =
    elems
    |> List.sumBy (function
        | Module _
        | Cut -> 1
        | Branch b -> 1 + actualElemCount b)

let rec actualStringExprNodeCount (elems: ActualString) : int =
    elems
    |> List.sumBy (function
        | Module m -> m.Args |> List.sumBy exprNodeCount
        | Branch b -> actualStringExprNodeCount b
        | Cut -> 0)

let ruleSuccessors (rule: Rule) : ActualString list =
    match rule with
    | Production(_, ProdSimple s, _)
    | Interpretation(_, InterpSimple s, _) -> [ s ]
    | Production(_, ProdBlock _, _)
    | Interpretation(_, InterpBlock _, _) -> []
    | Production(_, ProdGuarded(bs, e), _)
    | Interpretation(_, InterpGuarded(bs, e), _) -> (bs |> List.map _.Successor) @ Option.toList e
    | Production(_, ProdWeighted(bs, e), _) -> (bs |> List.map _.Successor) @ Option.toList e

let ruleExprs (rule: Rule) : Expr list =
    let succExprs (s: ActualString) =
        collectActualModules s |> List.collect _.Args

    match rule with
    | Production(_, ProdSimple s, _)
    | Interpretation(_, InterpSimple s, _) -> succExprs s
    | Production(_, ProdBlock _, _)
    | Interpretation(_, InterpBlock _, _) -> []
    | Production(_, ProdGuarded(bs, e), _)
    | Interpretation(_, InterpGuarded(bs, e), _) ->
        (bs |> List.collect (fun b -> b.Guard :: succExprs b.Successor))
        @ (Option.toList e |> List.collect succExprs)
    | Production(_, ProdWeighted(bs, e), _) ->
        (bs
         |> List.collect (fun b ->
             Option.toList b.Guard @ [ b.Weight ] @ succExprs b.Successor))
        @ (Option.toList e |> List.collect succExprs)

let fileExprNodeCount (file: File) : int =
    file
    |> List.sumBy (function
        | Settings(entries, _) ->
            entries
            |> List.sumBy (function
                | ScalarEntry(_, e, _)
                | VectorExprEntry(_, e, _) -> exprNodeCount e
                | VectorEntry(_, x, y, z, _) -> exprNodeCount x + exprNodeCount y + exprNodeCount z)
        | Let(_, e, _) -> exprNodeCount e
        | Fn d ->
            match d.Body with
            | FnExprBody e -> exprNodeCount e
            | FnBlockBody _ -> 0
        | Axiom(a, _) -> actualStringExprNodeCount a
        | RuleItem r -> ruleExprs r |> List.sumBy exprNodeCount
        | TimedRuleItem tr -> exprNodeCount tr.TerminalAge + actualStringExprNodeCount tr.Successor
        | Include _
        | Ignore _
        | Consider _
        | Record _
        | ModuleDeclItem _
        | Curve _
        | Contour _
        | Schedule _
        | Group _ -> 0)

let fileActualElemCount (file: File) : int =
    file
    |> List.sumBy (function
        | Axiom(a, _) -> actualElemCount a
        | RuleItem r -> ruleSuccessors r |> List.sumBy actualElemCount
        | TimedRuleItem tr -> actualElemCount tr.Successor
        | _ -> 0)

let tryNumericLiteral (e: Expr) : float option =
    match e with
    | Num v when Double.IsFinite v -> Some(if v = 0.0 then 0.0 else v)
    | Neg(Num v) when Double.IsFinite v ->
        let nv = -v
        Some(if nv = 0.0 then 0.0 else nv)
    | _ -> None

let makeNumericExpr (v: float) : Expr =
    let clean = if v = 0.0 then 0.0 else v
    if clean < 0.0 then Neg(Num -clean) else Num clean

let formatChecked (file: File) : Result<string, string> = PrettyPrint.formatFile file

/// Normalizes a `MutationResult` pair by formatting both sides cleanly.
let makeResult
    (op: MutationOp)
    (beforeFile: File)
    (afterFile: File)
    (metadataJson: string)
    : MutationOutcome =
    match PrettyPrint.formatFile beforeFile, PrettyPrint.formatFile afterFile with
    | Ok beforeSrc, Ok afterSrc ->
        Applied
            { Op = op
              Direction = MutationOp.direction op
              BeforeSource = beforeSrc
              AfterSource = afterSrc
              MetadataJson = metadataJson }
    | Error err, _ -> Failed $"pretty-printing before AST failed: %s{err}"
    | _, Error err -> Failed $"pretty-printing after AST failed: %s{err}"
