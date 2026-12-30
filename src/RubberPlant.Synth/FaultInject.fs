/// Fault-injection mutators (`docs/bp5-model-v1.md` §3.3):
/// `FaultSyntax`, `FaultScope`, `FaultBudgetOrDomain`, and `FaultWarningOrBlank`.
///
/// Direction is always `"fault_inject"`:
/// - `BeforeSource` = broken / faulted `.rp` source
/// - `AfterSource`  = clean canonical formatted `.rp` source
///
/// Every injected fault is self-verified against `Parser`, `Checker`, and
/// `Pipeline` so repair training pairs always exhibit genuine diagnostics.
module RubberPlant.Synth.FaultInject

open System
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Synth.Types

let private writeCodes (w: System.Text.Json.Utf8JsonWriter) (propName: string) (codes: string list) =
    w.WriteStartArray propName

    for c in codes |> List.distinct do
        w.WriteStringValue c

    w.WriteEndArray()

let private replaceFirst (needle: string) (replacement: string) (text: string) : string option =
    let idx = text.IndexOf(needle, StringComparison.Ordinal)

    if idx < 0 then
        None
    else
        Some(text.Substring(0, idx) + replacement + text.Substring(idx + needle.Length))

// 1. FaultSyntax --------------------------------------------------------------

let private syntaxCandidates (cleanSrc: string) : (string * string) list =
    let lines = cleanSrc.Split('\n')
    let cands = ResizeArray<string * string>()

    // (a) C++-style `//` comment (RubberPlant uses `(* ... *)`)
    let withComment =
        let axIdx = lines |> Array.tryFindIndex (fun l -> l.StartsWith "axiom:")

        match axIdx with
        | Some i ->
            let updated =
                [| yield! lines[0 .. i - 1]
                   yield "// growth model entry"
                   yield! lines[i..] |]

            String.Join("\n", updated)
        | None -> "// growth model\n" + cleanSrc

    cands.Add("cpp_comment", withComment)

    // (b) Missing semicolon on a `let`, `axiom:`, or simple rule line
    let semiIdx =
        lines
        |> Array.tryFindIndex (fun l ->
            let t = l.TrimEnd()
            t.EndsWith ";" && (t.StartsWith "let " || t.StartsWith "axiom:" || t.Contains " -> "))

    match semiIdx with
    | Some i ->
        let t = lines[i].TrimEnd()
        let copy = Array.copy lines
        copy[i] <- t.Substring(0, t.Length - 1)
        cands.Add("missing_semicolon", String.Join("\n", copy))
    | None -> ()

    // (c) Assignment `=` instead of `==` in a `when` guard (RP0005)
    let eqIdx =
        lines
        |> Array.tryFindIndex (fun l -> l.TrimStart().StartsWith "when " && l.Contains " == ")

    match eqIdx with
    | Some i ->
        match replaceFirst " == " " = " lines[i] with
        | Some brokenLine ->
            let copy = Array.copy lines
            copy[i] <- brokenLine
            cands.Add("assign_in_guard", String.Join("\n", copy))
        | None -> ()
    | None -> ()

    // (d) Single `&` instead of `&&` in a `when` guard (RP0005)
    let andIdx =
        lines
        |> Array.tryFindIndex (fun l -> l.TrimStart().StartsWith "when " && l.Contains " && ")

    match andIdx with
    | Some i ->
        match replaceFirst " && " " & " lines[i] with
        | Some brokenLine ->
            let copy = Array.copy lines
            copy[i] <- brokenLine
            cands.Add("single_and_in_guard", String.Join("\n", copy))
        | None -> ()
    | None -> ()

    // (e) Empty successor `-> ;` instead of `-> empty;` (RP0019)
    match replaceFirst " -> empty;" " -> ;" cleanSrc with
    | Some broken -> cands.Add("empty_successor", broken)
    | None ->
        let simpleRuleIdx =
            lines
            |> Array.tryFindIndex (fun l ->
                let t = l.TrimEnd()
                t.Contains " -> " && t.EndsWith ";" && not (t.TrimStart().StartsWith "when ") && not (t.TrimStart().StartsWith "else "))

        match simpleRuleIdx with
        | Some i ->
            let arrowPos = lines[i].IndexOf(" -> ", StringComparison.Ordinal)
            let copy = Array.copy lines
            copy[i] <- lines[i].Substring(0, arrowPos) + " -> ;"
            cands.Add("empty_successor", String.Join("\n", copy))
        | None -> ()

    // (f) Missing closing `}` in settings block (RP0016)
    let closeBraceIdx = lines |> Array.tryFindIndex (fun l -> l.Trim() = "}")

    match closeBraceIdx with
    | Some i ->
        let copy =
            [| yield! lines[0 .. i - 1]
               yield! lines[i + 1 ..] |]

        cands.Add("missing_brace", String.Join("\n", copy))
    | None -> ()

    // (g) Number token directly in module mode `2F` (RP0011)
    match replaceFirst "axiom: " "axiom: 2F " cleanSrc with
    | Some broken -> cands.Add("number_in_module_mode", broken)
    | None -> ()

    List.ofSeq cands

let mutateSyntax (seed: int64) (file: File) : MutationOutcome =
    match Checker.check file, PrettyPrint.formatFile file with
    | Error _, _ -> NotApplicable "input does not compile cleanly"
    | _, Error err -> Failed $"pretty-printing clean AST failed: %s{err}"
    | Ok _, Ok cleanSrc ->
        let mutable rng = Rng.create seed
        let candidates = rngShuffle &rng (Array.ofList (syntaxCandidates cleanSrc))
        let mutable found: (string * string * string list) option = None
        let mutable i = 0

        while found.IsNone && i < candidates.Length do
            let kind, broken = candidates[i]

            match Parser.parse broken with
            | Error diags when not diags.IsEmpty ->
                found <- Some(kind, broken, diags |> List.map _.Code)
            | _ -> ()

            i <- i + 1

        match found with
        | Some(kind, brokenSrc, codes) ->
            let meta =
                writeJsonObject (fun w ->
                    w.WriteString("fault_kind", kind)
                    writeCodes w "error_codes" codes)

            Applied
                { Op = FaultSyntax
                  Direction = MutationOp.direction FaultSyntax
                  BeforeSource = brokenSrc
                  AfterSource = cleanSrc
                  MetadataJson = meta }
        | None -> NotApplicable "could not construct a syntax-failing fault for this file"

// 2. FaultScope ---------------------------------------------------------------

let private firstUserModuleName (file: File) : string option =
    file
    |> List.tryPick (function
        | RuleItem r ->
            let n = (Rule.head r).Pred.Name
            if Rename.isRenamable n then Some n else None
        | TimedRuleItem tr -> if Rename.isRenamable tr.Name then Some tr.Name else None
        | _ -> None)

let private replaceOneIdentInExpr (target: string) (replacement: string) (expr: Expr) : Expr * bool =
    let mutable doneFlag = false

    let rec go =
        function
        | Ident(n, p) when not doneFlag && n = target ->
            doneFlag <- true
            Ident(replacement, p)
        | Ident _ as e -> e
        | Num _ as e -> e
        | Neg x -> Neg(go x)
        | Not x -> Not(go x)
        | Binary(op, a, b) -> Binary(op, go a, go b)
        | Call(n, args, p) -> Call(n, args |> List.map go, p)
        | FieldAccess(t, f, fp) -> FieldAccess(go t, f, fp)
        | RecordLit(tn, tp, fs, p) -> RecordLit(tn, tp, fs |> List.map (fun (fn, fp, v) -> fn, fp, go v), p)
        | RecordWith(t, fs, p) -> RecordWith(go t, fs |> List.map (fun (fn, fp, v) -> fn, fp, go v), p)
        | IfExpr(bs, eb, p) -> IfExpr(bs |> List.map (fun (c, b, bp) -> go c, go b, bp), go eb, p)

    let res = go expr
    res, doneFlag

let private prependElemToRule (elem: ActualElem) (rule: Rule) : Rule =
    match rule with
    | Production(h, ProdSimple s, p) -> Production(h, ProdSimple(elem :: s), p)
    | Production(h, ProdGuarded(b :: bs, e), p) ->
        Production(h, ProdGuarded({ b with Successor = elem :: b.Successor } :: bs, e), p)
    | Production(h, ProdWeighted(b :: bs, e), p) ->
        Production(h, ProdWeighted({ b with Successor = elem :: b.Successor } :: bs, e), p)
    | Interpretation(h, InterpSimple s, p) -> Interpretation(h, InterpSimple(elem :: s), p)
    | Interpretation(h, InterpGuarded(b :: bs, e), p) ->
        Interpretation(h, InterpGuarded({ b with Successor = elem :: b.Successor } :: bs, e), p)
    | other -> other

let private scopeCandidates (file: File) (isTimed: bool) : (string * File) list =
    let cands = ResizeArray<string * File>()

    // (a) let / module namespace shadow (RP0101)
    let shadowTarget = defaultArg (firstUserModuleName file) "F"
    let shadowFile = Let(shadowTarget, Num 1.0, synthPos) :: file
    cands.Add("let_module_shadow", shadowFile)

    // (b) Forward reference of a `let` (RP0104 or RP0113)
    let letIndices =
        file
        |> List.indexed
        |> List.choose (fun (i, item) ->
            match item with
            | Let(n, _, _) -> Some(i, n)
            | _ -> None)

    let itemMentionsLet (letName: string) (item: Item) =
        let s = Set.singleton letName

        match item with
        | Settings(entries, _) ->
            entries
            |> List.exists (function
                | ScalarEntry(_, e, _)
                | VectorExprEntry(_, e, _) -> exprMentionsAny s e
                | VectorEntry(_, x, y, z, _) -> exprMentionsAny s x || exprMentionsAny s y || exprMentionsAny s z)
        | Let(_, e, _) -> exprMentionsAny s e
        | Fn d ->
            match d.Body with
            | FnExprBody body -> exprMentionsAny s body
            | FnBlockBody _ -> false
        | Axiom(a, _) -> collectActualModules a |> List.exists (fun m -> m.Args |> List.exists (exprMentionsAny s))
        | _ -> false

    let mutable addedForwardLet = false

    for i, name in letIndices do
        if not addedForwardLet then
            let laterUse =
                file
                |> List.indexed
                |> List.tryFind (fun (j, it) -> j > i && itemMentionsLet name it)

            match laterUse with
            | Some(j, _) ->
                // Move Let i right after item j
                let itemI = file[i]
                let withoutI = file |> List.indexed |> List.filter (fun (k, _) -> k <> i) |> List.map snd
                let insertAt = j // index after removing i < j
                let moved = withoutI[.. insertAt - 1] @ [ itemI ] @ withoutI[insertAt..]
                cands.Add("forward_ref_let", moved)
                addedForwardLet <- true
            | None -> ()

    if not addedForwardLet && not letIndices.IsEmpty then
        // Move first let to the end (after rules -> RP0113)
        let i, _ = letIndices.Head
        let itemI = file[i]
        let moved = (file |> List.indexed |> List.filter (fun (k, _) -> k <> i) |> List.map snd) @ [ itemI ]
        cands.Add("declaration_after_rules", moved)

    // (c) Forward/self reference of a `fn` (RP0127)
    let fnIdxOpt =
        file
        |> List.tryFindIndex (function
            | Fn _ -> true
            | _ -> false)

    match fnIdxOpt with
    | Some i ->
        match file[i] with
        | Fn d ->
            match d.Body with
            | FnExprBody body ->
                let selfCall =
                    Call(d.Name, d.Params |> List.map (fun p -> Ident(p.Name, synthPos)), synthPos)

                let brokenFn =
                    file
                    |> List.mapi (fun k it ->
                        if k = i then Fn { d with Body = FnExprBody(Binary(Add, body, selfCall)) } else it)

                cands.Add("recursive_fn_ref", brokenFn)
            | FnBlockBody _ -> ()
        | _ -> ()
    | None -> ()

    // (d) Bad `?P` arity `?P(0, 0)` (RP0125) on discrete models
    if not isTimed then
        let badQueryMod =
            Module
                { Name = "?P"
                  Args = [ Num 0.0; Num 0.0 ]
                  Pos = synthPos }

        let badQueryFile =
            file
            |> List.map (function
                | Axiom(a, p) -> Axiom(badQueryMod :: a, p)
                | other -> other)

        cands.Add("bad_query_p_arity", badQueryFile)

    // (e) `?P` inside `as` interpretation rule (RP0126) on discrete models
    if not isTimed then
        let asIdxOpt =
            file
            |> List.tryFindIndex (function
                | RuleItem(Interpretation _) -> true
                | _ -> false)

        match asIdxOpt with
        | Some i ->
            let queryMod =
                Module
                    { Name = "?P"
                      Args = [ Num 0.0; Num 0.0; Num 0.0 ]
                      Pos = synthPos }

            let brokenAs =
                file
                |> List.mapi (fun k it ->
                    if k = i then
                        match it with
                        | RuleItem r -> RuleItem(prependElemToRule queryMod r)
                        | _ -> it
                    else
                        it)

            cands.Add("query_p_in_as", brokenAs)
        | None -> ()

    // (f) Duplicate `let` binding (RP0105)
    match letIndices with
    | (i, _) :: _ ->
        let dupFile = file[..i] @ [ file[i] ] @ file[i + 1 ..]
        cands.Add("duplicate_let", dupFile)
    | [] -> ()

    // (g) Unknown identifier in a rule or `let` (RP0103)
    match letIndices with
    | (_, name) :: _ ->
        let mutable replaced = false

        let mapExpr e =
            if replaced then
                e
            else
                let r, ok = replaceOneIdentInExpr name "undeclared_param" e
                if ok then replaced <- true
                r

        let unknownFile =
            file
            |> List.map (function
                | Axiom(a, p) -> Axiom(mapActualStringExprs mapExpr a, p)
                | RuleItem(Production(h, ProdSimple s, p)) ->
                    RuleItem(Production(h, ProdSimple(mapActualStringExprs mapExpr s), p))
                | RuleItem(Production(h, ProdGuarded(bs, e), p)) ->
                    RuleItem(
                        Production(
                            h,
                            ProdGuarded(
                                bs |> List.map (fun b -> { Guard = mapExpr b.Guard; Successor = mapActualStringExprs mapExpr b.Successor }),
                                Option.map (mapActualStringExprs mapExpr) e
                            ),
                            p
                        )
                    )
                | other -> other)

        if replaced then
            cands.Add("unknown_ident", unknownFile)
    | [] -> ()

    List.ofSeq cands

let mutateScope (seed: int64) (file: File) : MutationOutcome =
    match Checker.check file, PrettyPrint.formatFile file with
    | Error _, _ -> NotApplicable "input does not compile cleanly"
    | _, Error err -> Failed $"pretty-printing clean AST failed: %s{err}"
    | Ok(model, _), Ok cleanSrc ->
        let mutable rng = Rng.create seed
        let candidates = rngShuffle &rng (Array.ofList (scopeCandidates file (Model.isTimed model)))
        let mutable found: (string * string * string list) option = None
        let mutable i = 0

        while found.IsNone && i < candidates.Length do
            let kind, brokenAst = candidates[i]

            match PrettyPrint.formatFile brokenAst with
            | Ok brokenSrc ->
                match Parser.parse brokenSrc with
                | Ok reparsed ->
                    match Checker.check reparsed with
                    | Error diags ->
                        let errCodes = diags |> List.filter Diagnostic.isError |> List.map _.Code

                        if not errCodes.IsEmpty then
                            found <- Some(kind, brokenSrc, errCodes)
                    | Ok _ -> ()
                | Error _ -> ()
            | Error _ -> ()

            i <- i + 1

        match found with
        | Some(kind, brokenSrc, codes) ->
            let meta =
                writeJsonObject (fun w ->
                    w.WriteString("fault_kind", kind)
                    writeCodes w "error_codes" codes)

            Applied
                { Op = FaultScope
                  Direction = MutationOp.direction FaultScope
                  BeforeSource = brokenSrc
                  AfterSource = cleanSrc
                  MetadataJson = meta }
        | None -> NotApplicable "could not construct a scope/checker fault for this file"

// 3. FaultBudgetOrDomain ------------------------------------------------------

let private swapBuiltinArgs (builtinName: string) (idxA: int) (idxB: int) (file: File) : File option =
    let mutable swapped = false

    let rec walkExpr (e: Expr) : Expr =
        match e with
        | Call(n, args, p) when not swapped && n = builtinName && args.Length > max idxA idxB ->
            let arr = Array.ofList args
            let tmp = arr[idxA]
            arr[idxA] <- arr[idxB]
            arr[idxB] <- tmp
            swapped <- true
            Call(n, List.ofArray arr, p)
        | Call(n, args, p) -> Call(n, args |> List.map walkExpr, p)
        | Neg x -> Neg(walkExpr x)
        | Not x -> Not(walkExpr x)
        | Binary(op, a, b) -> Binary(op, walkExpr a, walkExpr b)
        | FieldAccess(t, f, fp) -> FieldAccess(walkExpr t, f, fp)
        | RecordLit(tn, tp, fs, p) -> RecordLit(tn, tp, fs |> List.map (fun (fn, fp, v) -> fn, fp, walkExpr v), p)
        | RecordWith(t, fs, p) -> RecordWith(walkExpr t, fs |> List.map (fun (fn, fp, v) -> fn, fp, walkExpr v), p)
        | IfExpr(bs, eb, p) -> IfExpr(bs |> List.map (fun (c, b, bp) -> walkExpr c, walkExpr b, bp), walkExpr eb, p)
        | Num _
        | Ident _ -> e

    let mapRule =
        function
        | Production(h, ProdSimple s, p) -> Production(h, ProdSimple(mapActualStringExprs walkExpr s), p)
        | Production(h, ProdBlock stmts, p) -> Production(h, ProdBlock stmts, p)
        | Production(h, ProdGuarded(bs, e), p) ->
            Production(
                h,
                ProdGuarded(
                    bs |> List.map (fun b -> { Guard = walkExpr b.Guard; Successor = mapActualStringExprs walkExpr b.Successor }),
                    Option.map (mapActualStringExprs walkExpr) e
                ),
                p
            )
        | Production(h, ProdWeighted(bs, e), p) ->
            Production(
                h,
                ProdWeighted(
                    bs
                    |> List.map (fun b ->
                        { Guard = Option.map walkExpr b.Guard
                          Weight = walkExpr b.Weight
                          Successor = mapActualStringExprs walkExpr b.Successor }),
                    Option.map (mapActualStringExprs walkExpr) e
                ),
                p
            )
        | Interpretation(h, InterpSimple s, p) -> Interpretation(h, InterpSimple(mapActualStringExprs walkExpr s), p)
        | Interpretation(h, InterpBlock stmts, p) -> Interpretation(h, InterpBlock stmts, p)
        | Interpretation(h, InterpGuarded(bs, e), p) ->
            Interpretation(
                h,
                InterpGuarded(
                    bs |> List.map (fun b -> { Guard = walkExpr b.Guard; Successor = mapActualStringExprs walkExpr b.Successor }),
                    Option.map (mapActualStringExprs walkExpr) e
                ),
                p
            )

    let mutated =
        file
        |> List.map (function
            | Settings(entries, pos) ->
                Settings(
                    entries
                    |> List.map (function
                        | ScalarEntry(k, e, ep) -> ScalarEntry(k, walkExpr e, ep)
                        | VectorEntry(k, x, y, z, ep) -> VectorEntry(k, walkExpr x, walkExpr y, walkExpr z, ep)
                        | VectorExprEntry(k, e, ep) -> VectorExprEntry(k, walkExpr e, ep)),
                    pos
                )
            | Let(n, e, pos) -> Let(n, walkExpr e, pos)
            | Fn d ->
                Fn
                    { d with
                        Body =
                            match d.Body with
                            | FnExprBody body -> FnExprBody(walkExpr body)
                            | FnBlockBody _ as b -> b }
            | Axiom(a, pos) -> Axiom(mapActualStringExprs walkExpr a, pos)
            | RuleItem r -> RuleItem(mapRule r)
            | TimedRuleItem tr -> TimedRuleItem { tr with TerminalAge = walkExpr tr.TerminalAge; Successor = mapActualStringExprs walkExpr tr.Successor }
            | other -> other)

    if swapped then Some mutated else None

let private setDerivations (n: int) (file: File) : File =
    let hasSettings =
        file
        |> List.exists (function
            | Settings _ -> true
            | _ -> false)

    if hasSettings then
        file
        |> List.map (function
            | Settings(entries, pos) ->
                let hasDeriv =
                    entries
                    |> List.exists (fun e -> SettingEntry.key e = ScalarKey Derivations)

                let updated =
                    if hasDeriv then
                        entries
                        |> List.map (fun e ->
                            if SettingEntry.key e = ScalarKey Derivations then
                                ScalarEntry(Derivations, Num(float n), synthPos)
                            else
                                e)
                    else
                        ScalarEntry(Derivations, Num(float n), synthPos) :: entries

                Settings(updated, pos)
            | other -> other)
    else
        Settings([ ScalarEntry(Derivations, Num(float n), synthPos) ], synthPos) :: file

let private makeRunawayCandidate (file: File) : File list =
    let out = ResizeArray<File>()

    // Try 1: Simply bumping derivations high (works on non-halting exponential grammars)
    out.Add(setDerivations 45 file)

    // Try 2: Inject an exponential runaway split into axiom + rule with derivations = 24
    let freshName =
        let existing =
            file
            |> List.collect (function
                | RuleItem r -> [ (Rule.head r).Pred.Name ]
                | Let(n, _, _) -> [ n ]
                | Fn d -> [ d.Name ]
                | _ -> [])
            |> Set.ofList

        let mutable cand = "RunawaySplit"
        let mutable k = 1

        while existing.Contains cand do
            cand <- $"RunawaySplit_%s{string k}"
            k <- k + 1

        cand

    let splitMod =
        Module
            { Name = freshName
              Args = []
              Pos = synthPos }

    let splitRule =
        RuleItem(
            Production(
                { Left = []
                  LeftKind = OldContext
                  Pred = { Name = freshName; Params = []; Pos = synthPos }
                  Right = []
                  RightKind = OldContext },
                ProdSimple [ splitMod; Branch [ splitMod ] ],
                synthPos
            )
        )

    let withRunaway =
        (setDerivations 24 file
         |> List.map (function
             | Axiom(a, p) -> Axiom(a @ [ splitMod ], p)
             | other -> other))
        @ [ splitRule ]

    out.Add withRunaway
    List.ofSeq out

let private injectDomainExprInFirstLetOrAxiom (badExpr: Expr) (file: File) : File =
    let hasLet =
        file
        |> List.exists (function
            | Let _ -> true
            | _ -> false)

    if hasLet then
        let mutable doneFlag = false

        file
        |> List.map (function
            | Let(n, e, p) when not doneFlag ->
                doneFlag <- true
                Let(n, Binary(Add, e, badExpr), p)
            | other -> other)
    else
        // Put a let right before axiom
        let badLet = Let("bad_domain_val", badExpr, synthPos)
        badLet :: file

let private budgetOrDomainCandidates (file: File) (isTimed: bool) : (string * File) list =
    let cands = ResizeArray<string * File>()

    match swapBuiltinArgs "smoothstep" 0 1 file with
    | Some f -> cands.Add("inverted_smoothstep", f)
    | None -> ()

    match swapBuiltinArgs "clamp" 1 2 file with
    | Some f -> cands.Add("inverted_clamp", f)
    | None -> ()

    if not isTimed then
        for r in makeRunawayCandidate file do
            cands.Add("runaway_derivations", r)

    cands.Add(
        "domain_inverted_smoothstep",
        injectDomainExprInFirstLetOrAxiom (Call("smoothstep", [ Num 1.0; Num 0.0; Num 0.5 ], synthPos)) file
    )

    cands.Add(
        "domain_div_zero",
        injectDomainExprInFirstLetOrAxiom (Binary(Div, Num 1.0, Num 0.0)) file
    )

    cands.Add(
        "domain_sqrt_neg",
        injectDomainExprInFirstLetOrAxiom (Call("sqrt", [ Neg(Num 1.0) ], synthPos)) file
    )

    List.ofSeq cands

let private isBudgetOrDomainCode (code: string) =
    code = Codes.DivisionByZero
    || code = Codes.NotANumber
    || code = Codes.InvalidWeight
    || code = Codes.NoPositiveWeight
    || code = Codes.InvalidGeometry
    || code = Codes.ModuleLimitExceeded
    || code = Codes.PrimitiveLimitExceeded
    || code = Codes.DomainError
    || code = Codes.EvalLimitExceeded

let mutateBudgetOrDomain (seed: int64) (file: File) : MutationOutcome =
    match compileAndAnalyze verifyLimits 0L file, PrettyPrint.formatFile file with
    | Error _, _ -> NotApplicable "input does not compile and run cleanly within budget"
    | _, Error err -> Failed $"pretty-printing clean AST failed: %s{err}"
    | Ok(model, _, _, _), Ok cleanSrc ->
        let mutable rng = Rng.create seed
        let candidates = rngShuffle &rng (Array.ofList (budgetOrDomainCandidates file (Model.isTimed model)))
        let mutable found: (string * string * string list) option = None
        let mutable i = 0

        while found.IsNone && i < candidates.Length do
            let kind, brokenAst = candidates[i]

            match PrettyPrint.formatFile brokenAst with
            | Ok brokenSrc ->
                match Parser.parse brokenSrc with
                | Ok reparsed ->
                    match Checker.check reparsed with
                    | Error diags ->
                        let codes = diags |> List.filter Diagnostic.isError |> List.map _.Code

                        if codes |> List.exists isBudgetOrDomainCode then
                            found <- Some(kind, brokenSrc, codes)
                    | Ok(m, _) ->
                        match Pipeline.runWith Limits.defaults m with
                        | Error diags ->
                            let codes = diags |> List.filter Diagnostic.isError |> List.map _.Code

                            if codes |> List.exists isBudgetOrDomainCode then
                                found <- Some(kind, brokenSrc, codes)
                        | Ok _ -> ()
                | Error _ -> ()
            | Error _ -> ()

            i <- i + 1

        match found with
        | Some(kind, brokenSrc, codes) ->
            let meta =
                writeJsonObject (fun w ->
                    w.WriteString("fault_kind", kind)
                    writeCodes w "error_codes" codes)

            Applied
                { Op = FaultBudgetOrDomain
                  Direction = MutationOp.direction FaultBudgetOrDomain
                  BeforeSource = brokenSrc
                  AfterSource = cleanSrc
                  MetadataJson = meta }
        | None -> NotApplicable "could not construct a budget or domain fault for this file"

// 4. FaultWarningOrBlank ------------------------------------------------------

let rec private removeFirstModuleNamed (target: string) (elems: ActualString) : ActualString * bool =
    let rec go acc rest =
        match rest with
        | [] -> List.rev acc, false
        | Module m :: tail when m.Name = target -> (List.rev acc) @ tail, true
        | Branch b :: tail ->
            let b', removed = removeFirstModuleNamed target b

            if removed then
                (List.rev acc) @ (Branch b' :: tail), true
            else
                go (Branch b :: acc) tail
        | x :: tail -> go (x :: acc) tail

    go [] elems

let private dropFirstModuleInFile (target: string) (file: File) : File option =
    let mutable dropped = false

    let tryDrop (s: ActualString) =
        if dropped then
            s
        else
            let s', ok = removeFirstModuleNamed target s
            if ok then dropped <- true
            s'

    let mapRule =
        function
        | Production(h, ProdSimple s, p) -> Production(h, ProdSimple(tryDrop s), p)
        | Production(h, ProdBlock stmts, p) -> Production(h, ProdBlock stmts, p)
        | Production(h, ProdGuarded(bs, e), p) ->
            Production(
                h,
                ProdGuarded(
                    bs |> List.map (fun b -> { b with Successor = tryDrop b.Successor }),
                    Option.map tryDrop e
                ),
                p
            )
        | Production(h, ProdWeighted(bs, e), p) ->
            Production(
                h,
                ProdWeighted(
                    bs |> List.map (fun b -> { b with Successor = tryDrop b.Successor }),
                    Option.map tryDrop e
                ),
                p
            )
        | Interpretation(h, InterpSimple s, p) -> Interpretation(h, InterpSimple(tryDrop s), p)
        | Interpretation(h, InterpBlock stmts, p) -> Interpretation(h, InterpBlock stmts, p)
        | Interpretation(h, InterpGuarded(bs, e), p) ->
            Interpretation(
                h,
                InterpGuarded(
                    bs |> List.map (fun b -> { b with Successor = tryDrop b.Successor }),
                    Option.map tryDrop e
                ),
                p
            )

    let mutated =
        file
        |> List.map (function
            | Axiom(a, p) -> Axiom(tryDrop a, p)
            | RuleItem r -> RuleItem(mapRule r)
            | TimedRuleItem tr -> TimedRuleItem { tr with Successor = tryDrop tr.Successor }
            | other -> other)

    if dropped then Some mutated else None

let rec private stripDrawingElems (elems: ActualString) : ActualString =
    elems
    |> List.collect (function
        | Module m ->
            match m.Name with
            | "F"
            | "G" -> [ Module { m with Name = "f" } ]
            | "{"
            | "}"
            | "."
            | "StartGC"
            | "EndGC"
            | "~" -> []
            | _ -> [ Module m ]
        | Branch b -> [ Branch(stripDrawingElems b) ]
        | Cut -> [ Cut ])

let private makeBlankGeometry (file: File) : File =
    let mapRule =
        function
        | Production(h, ProdSimple s, p) -> Production(h, ProdSimple(stripDrawingElems s), p)
        | Production(h, ProdBlock stmts, p) -> Production(h, ProdBlock stmts, p)
        | Production(h, ProdGuarded(bs, e), p) ->
            Production(
                h,
                ProdGuarded(
                    bs |> List.map (fun b -> { b with Successor = stripDrawingElems b.Successor }),
                    Option.map stripDrawingElems e
                ),
                p
            )
        | Production(h, ProdWeighted(bs, e), p) ->
            Production(
                h,
                ProdWeighted(
                    bs |> List.map (fun b -> { b with Successor = stripDrawingElems b.Successor }),
                    Option.map stripDrawingElems e
                ),
                p
            )
        | Interpretation(h, InterpSimple s, p) -> Interpretation(h, InterpSimple(stripDrawingElems s), p)
        | Interpretation(h, InterpBlock stmts, p) -> Interpretation(h, InterpBlock stmts, p)
        | Interpretation(h, InterpGuarded(bs, e), p) ->
            Interpretation(
                h,
                InterpGuarded(
                    bs |> List.map (fun b -> { b with Successor = stripDrawingElems b.Successor }),
                    Option.map stripDrawingElems e
                ),
                p
            )

    file
    |> List.map (function
        | Axiom(a, p) -> Axiom(stripDrawingElems a, p)
        | RuleItem r -> RuleItem(mapRule r)
        | TimedRuleItem tr -> TimedRuleItem { tr with Successor = stripDrawingElems tr.Successor }
        | other -> other)

let private warningOrBlankCandidates (file: File) (isTimed: bool) : (string * File) list =
    let cands = ResizeArray<string * File>()

    // (a) Unclosed StartGC (RP0305)
    match dropFirstModuleInFile "EndGC" file with
    | Some f -> cands.Add("unclosed_gc", f)
    | None ->
        if not isTimed then
            let startGcMod = Module { Name = "StartGC"; Args = []; Pos = synthPos }

            let withOpenGc =
                file
                |> List.map (function
                    | Axiom(a, p) -> Axiom(startGcMod :: a, p)
                    | other -> other)

            cands.Add("unclosed_gc", withOpenGc)

    // (b) Unclosed `{` polygon (RP0303)
    match dropFirstModuleInFile "}" file with
    | Some f -> cands.Add("unclosed_polygon", f)
    | None ->
        let openPoly = Module { Name = "{"; Args = []; Pos = synthPos }
        let vtx = Module { Name = "."; Args = []; Pos = synthPos }

        let withOpenPoly =
            file
            |> List.map (function
                | Axiom(a, p) -> Axiom(openPoly :: vtx :: a, p)
                | other -> other)

        cands.Add("unclosed_polygon", withOpenPoly)

    // (c) Shadowed rule (RP0301)
    let shadowTargetIdx =
        file
        |> List.tryFindIndex (function
            | RuleItem(Production(h, _, _))
            | RuleItem(Interpretation(h, _, _)) when h.Left.IsEmpty && h.Right.IsEmpty -> true
            | _ -> false)

    match shadowTargetIdx with
    | Some i ->
        match file[i] with
        | RuleItem(Production(h, _, _)) ->
            let wildHead =
                { Left = []
                  LeftKind = OldContext
                  Pred =
                    { Name = h.Pred.Name
                      Params = List.replicate h.Pred.Params.Length PWild
                      Pos = synthPos }
                  Right = []
                  RightKind = OldContext }

            let catcher = RuleItem(Production(wildHead, ProdSimple [], synthPos))
            let shadowed = file[.. i - 1] @ [ catcher ] @ file[i..]
            cands.Add("shadowed_rule", shadowed)
        | RuleItem(Interpretation(h, _, _)) ->
            let wildHead =
                { Left = []
                  LeftKind = OldContext
                  Pred =
                    { Name = h.Pred.Name
                      Params = List.replicate h.Pred.Params.Length PWild
                      Pos = synthPos }
                  Right = []
                  RightKind = OldContext }

            let catcher = RuleItem(Interpretation(wildHead, InterpSimple [], synthPos))
            let shadowed = file[.. i - 1] @ [ catcher ] @ file[i..]
            cands.Add("shadowed_rule", shadowed)
        | _ -> ()
    | None -> ()

    // (d) Blank geometry (0 primitives: F/G -> f, strip polygons/GC/surfaces)
    cands.Add("blank_geometry", makeBlankGeometry file)

    // (e) Vertex outside polygon `.` (RP0304)
    let strayDot = Module { Name = "."; Args = []; Pos = synthPos }

    let withDot =
        file
        |> List.map (function
            | Axiom(a, p) -> Axiom(strayDot :: a, p)
            | other -> other)

    cands.Add("vertex_outside_polygon", withDot)

    List.ofSeq cands

let mutateWarningOrBlank (seed: int64) (file: File) : MutationOutcome =
    match compileAndAnalyze verifyLimits 0L file, PrettyPrint.formatFile file with
    | Error _, _ -> NotApplicable "input does not compile and run cleanly within budget"
    | _, Error err -> Failed $"pretty-printing clean AST failed: %s{err}"
    | Ok(baseModel, baseCw, baseOut, baseStats), Ok cleanSrc ->
        let basePrims = totalPrimitives baseStats.Geometry

        let baseWarnSet =
            effectiveWarnings baseModel (baseCw @ baseOut.Warnings)
            |> List.map _.Code
            |> Set.ofList

        let mutable rng = Rng.create seed
        let candidates = rngShuffle &rng (Array.ofList (warningOrBlankCandidates file (Model.isTimed baseModel)))
        let mutable found: (string * string * string list * int) option = None
        let mutable i = 0

        while found.IsNone && i < candidates.Length do
            let kind, brokenAst = candidates[i]

            match PrettyPrint.formatFile brokenAst with
            | Ok brokenSrc ->
                match Parser.parse brokenSrc with
                | Ok reparsed ->
                    match compileAndAnalyze verifyLimits 0L reparsed with
                    | Ok(m, cw, out, stats) ->
                        let allWarns =
                            effectiveWarnings m (cw @ out.Warnings)
                            |> List.map _.Code
                            |> List.distinct

                        let newRp03 =
                            allWarns
                            |> List.filter (fun c -> c.StartsWith "RP03" && not (baseWarnSet.Contains c))

                        let prims = totalPrimitives stats.Geometry
                        let isBlank = basePrims > 0 && prims = 0

                        if not newRp03.IsEmpty || isBlank then
                            found <- Some(kind, brokenSrc, allWarns, prims)
                    | Error _ -> ()
                | Error _ -> ()
            | Error _ -> ()

            i <- i + 1

        match found with
        | Some(kind, brokenSrc, warnCodes, primsBefore) ->
            let meta =
                writeJsonObject (fun w ->
                    w.WriteString("fault_kind", kind)
                    writeCodes w "warning_codes" warnCodes
                    w.WriteNumber("primitives_before", primsBefore)
                    w.WriteNumber("primitives_after", basePrims))

            Applied
                { Op = FaultWarningOrBlank
                  Direction = MutationOp.direction FaultWarningOrBlank
                  BeforeSource = brokenSrc
                  AfterSource = cleanSrc
                  MetadataJson = meta }
        | None -> NotApplicable "could not construct a warning or blank-geometry fault for this file"
