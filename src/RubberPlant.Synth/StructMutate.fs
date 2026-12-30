/// Structural mutators (`docs/bp5-model-v1.md` §3.3):
/// - `StructStripWeight` (reverse_ablation)
/// - `StructAddWeight` (forward)
/// - `StructInlineFn` (reverse_ablation)
/// - `StructInlineAs` (reverse_ablation)
/// - `StructStripQueryP` (reverse_ablation)
/// - `StructTruncateOrder` (reverse_ablation)
/// - `StructStripGcOrgans` (reverse_ablation)
/// - `StructPolyGcSwap` (forward)
///
/// Every mutator formats both `BeforeSource` and `AfterSource` via
/// `PrettyPrint.formatFile` (zero formatting leakage) and verifies strict
/// soundness preconditions via `Checker`, `Pipeline`, and `Stats`.
module RubberPlant.Synth.StructMutate

open System
open System.Collections.Generic
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Synth.Types

// Shared AST helpers ----------------------------------------------------------

let private checkBaseline (file: File) =
    match compileAndAnalyze verifyLimits 0L file with
    | Error _ -> None
    | Ok(model, cw, out, stats) ->
        let warns =
            effectiveWarnings model (cw @ out.Warnings)
            |> List.map _.Code
            |> Set.ofList

        Some(model, warns, stats)

let private verifyModel (baseWarns: Set<string>) (seed: int64) (file: File) =
    match compileAndAnalyze verifyLimits seed file with
    | Error _ -> None
    | Ok(model, cw, out, stats) ->
        let warns =
            effectiveWarnings model (cw @ out.Warnings)
            |> List.map _.Code
            |> Set.ofList

        if Set.isSubset warns baseWarns then
            Some(model, warns, stats)
        else
            None

let private derivationEqualModuloLine (a: Stats.DerivationStats) (b: Stats.DerivationStats) : bool =
    let normFirings (rfs: Derivation.RuleFiring list) =
        rfs
        |> List.map (fun r -> r.Predecessor, r.Arity, r.Count)
        |> List.sort

    a.Steps = b.Steps
    && a.Time = b.Time
    && a.DerivedModules = b.DerivedModules
    && a.DrawingModules = b.DrawingModules
    && a.MaxBracketDepth = b.MaxBracketDepth
    && a.FixedPointReached = b.FixedPointReached
    && a.TotalRuleFirings = b.TotalRuleFirings
    && normFirings a.RuleFirings = normFirings b.RuleFirings

/// Shared evaluation-work budget across prelude `let` and weighted-branch
/// evaluation so small adversarial inputs cannot monopolize a batch worker.
type private EvalBudget =
    { mutable RemainingSteps: int
      mutable RemainingFnCalls: int
      mutable Exhausted: bool }

let private createEvalBudget () : EvalBudget =
    { RemainingSteps = 50_000
      RemainingFnCalls = 10_000
      Exhausted = false }

/// Pure prelude expression evaluator for constant weights (returns `None` if
/// any rule parameter, shared work-budget exhaustion, or runtime error occurs).
let private tryEvalPreludeExpr
    (budget: EvalBudget)
    (lets: Map<string, float>)
    (fns: Map<string, FnDecl>)
    (expr: Expr)
    : float option =
    let rec eval (env: Map<string, float>) (depth: int) (e: Expr) : float option =
        if depth > 32 || budget.Exhausted then
            None
        elif budget.RemainingSteps <= 0 then
            budget.Exhausted <- true
            None
        else
            budget.RemainingSteps <- budget.RemainingSteps - 1
            match e with
            | Num v when Double.IsFinite v -> Some v
            | Num _ -> None
            | Ident(name, _) -> env.TryFind name
            | Neg x -> eval env depth x |> Option.map (~-)
            | Not x -> eval env depth x |> Option.map (fun v -> if v = 0.0 then 1.0 else 0.0)
            | Binary(And, a, b) ->
                match eval env depth a with
                | Some va when va = 0.0 -> Some 0.0
                | Some _ -> eval env depth b |> Option.map (fun vb -> if vb <> 0.0 then 1.0 else 0.0)
                | None -> None
            | Binary(Or, a, b) ->
                match eval env depth a with
                | Some va when va <> 0.0 -> Some 1.0
                | Some _ -> eval env depth b |> Option.map (fun vb -> if vb <> 0.0 then 1.0 else 0.0)
                | None -> None
            | Binary(op, a, b) ->
                match eval env depth a, eval env depth b with
                | Some x, Some y ->
                    let truth cond = if cond then 1.0 else 0.0

                    let res =
                        match op with
                        | Lt -> Some(truth (x < y))
                        | Le -> Some(truth (x <= y))
                        | Gt -> Some(truth (x > y))
                        | Ge -> Some(truth (x >= y))
                        | Eq -> Some(truth (x = y))
                        | Ne -> Some(truth (x <> y))
                        | Add -> Some(x + y)
                        | Sub -> Some(x - y)
                        | Mul -> Some(x * y)
                        | Div -> if y = 0.0 then None else Some(x / y)
                        | Mod -> if y = 0.0 then None else Some(x % y)
                        | Pow -> Some(Builtins.pow x y)
                        | And
                        | Or -> None

                    match res with
                    | Some r when Double.IsFinite r -> Some r
                    | _ -> None
                | _ -> None
            | Call(name, args, _) ->
                let vals = Array.zeroCreate<float> args.Length
                let mutable i = 0
                let mutable ok = true

                for arg in args do
                    if ok then
                        match eval env depth arg with
                        | Some v ->
                            vals[i] <- v
                            i <- i + 1
                        | None -> ok <- false

                if not ok then
                    None
                else
                    match Builtins.byName.TryFind name with
                    | Some(b, arity) when arity = vals.Length ->
                        try
                            let r = Builtins.apply b vals
                            if Double.IsFinite r then Some r else None
                        with Builtins.DomainError _ ->
                            None
                    | _ ->
                        match fns.TryFind name with
                        | Some decl when decl.Params.Length = vals.Length ->
                            match decl.Body with
                            | FnExprBody bodyExpr ->
                                if budget.RemainingFnCalls <= 0 then
                                    budget.Exhausted <- true
                                    None
                                else
                                    budget.RemainingFnCalls <- budget.RemainingFnCalls - 1
                                    let mutable fnEnv = lets

                                    for j = 0 to decl.Params.Length - 1 do
                                        fnEnv <- fnEnv.Add(decl.Params[j].Name, vals[j])

                                    eval fnEnv (depth + 1) bodyExpr
                            | FnBlockBody _ -> None
                        | _ -> None
            | FieldAccess _
            | RecordLit _
            | RecordWith _
            | IfExpr _ -> None

    eval lets 0 expr

let private collectPreludeEnv (budget: EvalBudget) (file: File) : Map<string, float> * Map<string, FnDecl> =
    let mutable lets = Map.empty<string, float>
    let mutable fns = Map.empty<string, FnDecl>

    for item in file do
        match item with
        | Let(name, e, _) ->
            match tryEvalPreludeExpr budget lets fns e with
            | Some v -> lets <- lets.Add(name, v)
            | None -> ()
        | Fn d -> fns <- fns.Add(d.Name, d)
        | _ -> ()

    lets, fns

let rec private substExpr (env: Map<string, Expr>) (expr: Expr) : Expr =
    match expr with
    | Num v -> Num v
    | Ident(n, p) ->
        match env.TryFind n with
        | Some e -> e
        | None -> Ident(n, p)
    | Call(n, args, p) -> Call(n, args |> List.map (substExpr env), p)
    | FieldAccess(t, f, fp) -> FieldAccess(substExpr env t, f, fp)
    | RecordLit(tn, tp, fs, p) -> RecordLit(tn, tp, fs |> List.map (fun (fn, fp, v) -> fn, fp, substExpr env v), p)
    | RecordWith(t, fs, p) -> RecordWith(substExpr env t, fs |> List.map (fun (fn, fp, v) -> fn, fp, substExpr env v), p)
    | IfExpr(bs, eb, p) ->
        IfExpr(bs |> List.map (fun (c, b, bp) -> substExpr env c, substExpr env b, bp), substExpr env eb, p)
    | Neg x -> Neg(substExpr env x)
    | Not x -> Not(substExpr env x)
    | Binary(op, a, b) -> Binary(op, substExpr env a, substExpr env b)

let private mapFileExprs (f: Expr -> Expr) (file: File) : File =
    let mapRule =
        function
        | Production(h, ProdSimple s, p) -> Production(h, ProdSimple(mapActualStringExprs f s), p)
        | Production(h, ProdBlock stmts, p) -> Production(h, ProdBlock stmts, p)
        | Production(h, ProdGuarded(bs, e), p) ->
            Production(
                h,
                ProdGuarded(
                    bs |> List.map (fun b -> { Guard = f b.Guard; Successor = mapActualStringExprs f b.Successor }),
                    Option.map (mapActualStringExprs f) e
                ),
                p
            )
        | Production(h, ProdWeighted(bs, e), p) ->
            Production(
                h,
                ProdWeighted(
                    bs
                    |> List.map (fun b ->
                        { Guard = Option.map f b.Guard
                          Weight = f b.Weight
                          Successor = mapActualStringExprs f b.Successor }),
                    Option.map (mapActualStringExprs f) e
                ),
                p
            )
        | Interpretation(h, InterpSimple s, p) -> Interpretation(h, InterpSimple(mapActualStringExprs f s), p)
        | Interpretation(h, InterpBlock stmts, p) -> Interpretation(h, InterpBlock stmts, p)
        | Interpretation(h, InterpGuarded(bs, e), p) ->
            Interpretation(
                h,
                InterpGuarded(
                    bs |> List.map (fun b -> { Guard = f b.Guard; Successor = mapActualStringExprs f b.Successor }),
                    Option.map (mapActualStringExprs f) e
                ),
                p
            )

    file
    |> List.map (function
        | Settings(entries, pos) ->
            Settings(
                entries
                |> List.map (function
                    | ScalarEntry(k, e, ep) -> ScalarEntry(k, f e, ep)
                    | VectorEntry(k, x, y, z, ep) -> VectorEntry(k, f x, f y, f z, ep)
                    | VectorExprEntry(k, e, ep) -> VectorExprEntry(k, f e, ep)),
                pos
            )
        | Let(n, e, pos) -> Let(n, f e, pos)
        | Fn d ->
            Fn
                { d with
                    Body =
                        match d.Body with
                        | FnExprBody body -> FnExprBody(f body)
                        | FnBlockBody _ as b -> b }
        | Axiom(a, pos) -> Axiom(mapActualStringExprs f a, pos)
        | RuleItem r -> RuleItem(mapRule r)
        | TimedRuleItem tr ->
            TimedRuleItem
                { tr with
                    TerminalAge = f tr.TerminalAge
                    Successor = mapActualStringExprs f tr.Successor }
        | other -> other)

let private mapRuleSuccessors (f: ActualString -> ActualString) (rule: Rule) : Rule =
    match rule with
    | Production(h, ProdSimple s, p) -> Production(h, ProdSimple(f s), p)
    | Production(h, ProdBlock stmts, p) -> Production(h, ProdBlock stmts, p)
    | Production(h, ProdGuarded(bs, e), p) ->
        Production(h, ProdGuarded(bs |> List.map (fun b -> { b with Successor = f b.Successor }), Option.map f e), p)
    | Production(h, ProdWeighted(bs, e), p) ->
        Production(h, ProdWeighted(bs |> List.map (fun b -> { b with Successor = f b.Successor }), Option.map f e), p)
    | Interpretation(h, InterpSimple s, p) -> Interpretation(h, InterpSimple(f s), p)
    | Interpretation(h, InterpBlock stmts, p) -> Interpretation(h, InterpBlock stmts, p)
    | Interpretation(h, InterpGuarded(bs, e), p) ->
        Interpretation(
            h,
            InterpGuarded(bs |> List.map (fun b -> { b with Successor = f b.Successor }), Option.map f e),
            p
        )

// 1. StructStripWeight (reverse_ablation) -------------------------------------

let mutateStripWeight (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(_, baseWarns, baseStats) ->
        let hasWeighted =
            file
            |> List.exists (function
                | RuleItem(Production(_, ProdWeighted _, _)) -> true
                | _ -> false)

        if not hasWeighted then
            NotApplicable "no weighted (`weight`) productions found"
        else
            let evalBudget = createEvalBudget ()
            let lets, fns = collectPreludeEnv evalBudget file
            let mutable rng = Rng.create seed
            let strippedRules = ResizeArray<string * int>()

            let groupByGuard (branches: WeightBranch list) : (Expr option * WeightBranch list) list =
                let groups = ResizeArray<Expr option * ResizeArray<WeightBranch>>()

                for b in branches do
                    let mutable matched = false

                    for i = 0 to groups.Count - 1 do
                        let gOpt, list = groups[i]

                        if not matched && exprOptionEqualIgnorePos gOpt b.Guard then
                            list.Add b
                            matched <- true

                    if not matched then
                        let nl = ResizeArray<WeightBranch>()
                        nl.Add b
                        groups.Add(b.Guard, nl)

                [ for gOpt, list in groups -> gOpt, List.ofSeq list ]

            let pickWinner (grp: WeightBranch list) : WeightBranch * int =
                match grp with
                | [ single ] -> single, 0
                | _ ->
                    let evals = grp |> List.map (fun b -> tryEvalPreludeExpr evalBudget lets fns b.Weight)

                    if evals |> List.forall Option.isSome then
                        let ws = evals |> List.map Option.get
                        let maxW = List.max ws

                        let bestIdxs =
                            ws
                            |> List.indexed
                            |> List.choose (fun (idx, w) -> if w = maxW then Some idx else None)
                            |> Array.ofList

                        let chosenIdx = bestIdxs[rngInt &rng bestIdxs.Length]
                        grp[chosenIdx], chosenIdx
                    else
                        let chosenIdx = rngInt &rng grp.Length
                        grp[chosenIdx], chosenIdx

            let strippedFile =
                file
                |> List.map (function
                    | RuleItem(Production(head, ProdWeighted(branches, elseBranch), pos)) ->
                        let groups = groupByGuard branches
                        let guardedWinners = ResizeArray<GuardBranch>()
                        let mutable unguardedWinner: ActualString option = None
                        let mutable firstPickedIdx = 0
                        let mutable recorded = false

                        for gOpt, grp in groups do
                            let winner, wIdx = pickWinner grp

                            if not recorded then
                                firstPickedIdx <- wIdx
                                recorded <- true

                            match gOpt with
                            | Some g -> guardedWinners.Add { Guard = g; Successor = winner.Successor }
                            | None -> unguardedWinner <- Some winner.Successor

                        strippedRules.Add(head.Pred.Name, firstPickedIdx)

                        let newBody =
                            if guardedWinners.Count = 0 then
                                match unguardedWinner with
                                | Some succ -> ProdSimple succ
                                | None -> ProdSimple(defaultArg elseBranch [])
                            else
                                let finalElse =
                                    match unguardedWinner with
                                    | Some succ -> Some succ
                                    | None -> elseBranch

                                ProdGuarded(List.ofSeq guardedWinners, finalElse)

                        RuleItem(Production(head, newBody, pos))
                    | other -> other)

            match verifyModel baseWarns 0L strippedFile, verifyModel baseWarns 1L strippedFile with
            | Some(_, _, s0), Some(_, _, s1) when
                s0.Geometry = s1.Geometry
                && (totalPrimitives baseStats.Geometry = 0 || totalPrimitives s0.Geometry > 0)
                ->
                let meta =
                    writeJsonObject (fun w ->
                        w.WriteStartArray "stripped_rules"

                        for name, chosenIdx in strippedRules do
                            w.WriteStartObject()
                            w.WriteString("rule", name)
                            w.WriteNumber("chosen_branch_index", chosenIdx)
                            w.WriteEndObject()

                        w.WriteEndArray())

                makeResult StructStripWeight strippedFile file meta
            | _ -> NotApplicable "stripped deterministic starter failed verification checks"

// 2. StructAddWeight (forward) ------------------------------------------------

let private flipTurnName =
    function
    | "+" -> Some "-"
    | "-" -> Some "+"
    | "/" -> Some "\\"
    | "\\" -> Some "/"
    | _ -> None

let private isScalableTurtleCmd =
    function
    | "+"
    | "-"
    | "&"
    | "^"
    | "/"
    | "\\"
    | "F" -> true
    | _ -> false

/// Builds a geometry-preserving-balance stochastic variant of `succ`.
let private buildStochasticVariant (rng: byref<Rng.Rng>) (succ: ActualString) : (ActualString * string) option =
    let scaleFactor = if rngInt &rng 2 = 0 then 1.22 else 0.78
    let mutable mutated = false
    let mutable kind = ""

    // Pass 1: try scaling an explicit turn/pitch/roll/F argument.
    let rec scaleOne (elems: ActualString) : ActualString =
        elems
        |> List.map (function
            | Module m when not mutated && isScalableTurtleCmd m.Name && m.Args.Length = 1 ->
                mutated <- true
                kind <- $"scale_%s{m.Name}"
                Module { m with Args = [ Binary(Mul, m.Args[0], Num scaleFactor) ] }
            | Branch b when not mutated -> Branch(scaleOne b)
            | other -> other)

    let v1 = scaleOne succ

    if mutated then
        Some(v1, kind)
    else
        // Pass 2: flip a turn symbol `+` <-> `-` or `/` <-> `\`
        let rec flipOne (elems: ActualString) : ActualString =
            elems
            |> List.map (function
                | Module m when not mutated ->
                    match flipTurnName m.Name with
                    | Some flipped ->
                        mutated <- true
                        kind <- "flip_turn"
                        Module { m with Name = flipped }
                    | None -> Module m
                | Branch b when not mutated -> Branch(flipOne b)
                | other -> other)

        let v2 = flipOne succ

        if mutated then
            Some(v2, kind)
        else
            // Pass 3: insert a subtle turn `+(12)` before drawing if `F` is present
            let hasDraw =
                collectActualModules succ
                |> List.exists (fun m -> m.Name = "F" || m.Name = "G")

            if hasDraw then
                let turnMod = Module { Name = "+"; Args = [ Num 12.0 ]; Pos = synthPos }
                Some(turnMod :: succ, "insert_turn")
            else
                None

let private conjoinGuards (guards: Expr list) : Expr =
    match guards with
    | [] -> Num 1.0
    | first :: rest -> List.fold (fun acc g -> Binary(And, acc, g)) first rest

let mutateAddWeight (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(baseModel, baseWarns, baseStats) ->
        let alreadyWeighted =
            file
            |> List.exists (function
                | RuleItem(Production(_, ProdWeighted _, _)) -> true
                | _ -> false)

        if Model.isTimed baseModel then
            NotApplicable "weighted productions are not allowed in timed models"
        elif alreadyWeighted then
            NotApplicable "input already contains weighted (`weight`) productions"
        else
            let firedSet =
                baseStats.Derivation.RuleFirings
                |> List.filter (fun rf -> rf.Count > 0L)
                |> List.map (fun rf -> rf.Predecessor, rf.Arity)
                |> Set.ofList

            let candidates =
                file
                |> List.indexed
                |> List.choose (fun (idx, item) ->
                    match item with
                    | RuleItem(Production(head, (ProdSimple _ | ProdGuarded _ as body), pos)) when
                        firedSet.Contains(head.Pred.Name, head.Pred.Params.Length)
                        ->
                        Some(idx, head, body, pos)
                    | _ -> None)

            if candidates.IsEmpty then
                NotApplicable "no fired deterministic productions available to make stochastic"
            else
                let mutable rng = Rng.create seed
                let shuffled = rngShuffle &rng (Array.ofList candidates)
                let mutable found: (File * string * string * float list) option = None
                let mutable i = 0

                while found.IsNone && i < shuffled.Length do
                    let idx, head, body, pos = shuffled[i]

                    let candidateBodies =
                        match body with
                        | ProdSimple s ->
                            match buildStochasticVariant &rng s with
                            | Some(v, kind) ->
                                [ ProdWeighted(
                                      [ { Guard = None; Weight = Num 0.55; Successor = s }
                                        { Guard = None; Weight = Num 0.45; Successor = v } ],
                                      None
                                  ),
                                  kind,
                                  [ 0.55; 0.45 ] ]
                            | None -> []
                        | ProdGuarded(branches, elseBranch) ->
                            // Try splitting each branch whose successor can be varied, preserving
                            // exact mutual exclusivity of guards (RP0009 safe).
                            branches
                            |> List.indexed
                            |> List.choose (fun (bIdx, targetB) ->
                                match buildStochasticVariant &rng targetB.Successor with
                                | None -> None
                                | Some(variantSucc, kind) ->
                                    let wBranches = ResizeArray<WeightBranch>()
                                    let prevGuards = ResizeArray<Expr>()

                                    for j = 0 to branches.Length - 1 do
                                        let bj = branches[j]

                                        let disjointGuard =
                                            let negPrevs = [ for pg in prevGuards -> Not pg ]
                                            conjoinGuards (negPrevs @ [ bj.Guard ])

                                        if j = bIdx then
                                            wBranches.Add
                                                { Guard = Some disjointGuard
                                                  Weight = Num 0.55
                                                  Successor = bj.Successor }

                                            wBranches.Add
                                                { Guard = Some disjointGuard
                                                  Weight = Num 0.45
                                                  Successor = variantSucc }
                                        else
                                            wBranches.Add
                                                { Guard = Some disjointGuard
                                                  Weight = Num 1.0
                                                  Successor = bj.Successor }

                                        prevGuards.Add bj.Guard

                                    Some(ProdWeighted(List.ofSeq wBranches, elseBranch), kind, [ 0.55; 0.45 ]))
                        | ProdBlock _
                        | ProdWeighted _ -> []

                    for newBody, kind, weights in candidateBodies do
                        if found.IsNone then
                            let candidateFile =
                                file
                                |> List.mapi (fun k it ->
                                    if k = idx then RuleItem(Production(head, newBody, pos)) else it)

                            match
                                verifyModel baseWarns 0L candidateFile,
                                verifyModel baseWarns 1L candidateFile,
                                verifyModel baseWarns 2L candidateFile,
                                verifyModel baseWarns 3L candidateFile
                            with
                            | Some(_, _, s0), Some(_, _, s1), Some(_, _, s2), Some(_, _, s3) ->
                                let distinctGeoms =
                                    [ s0.Geometry; s1.Geometry; s2.Geometry; s3.Geometry ]
                                    |> List.distinct

                                let allNonEmpty =
                                    totalPrimitives s0.Geometry > 0
                                    && totalPrimitives s1.Geometry > 0
                                    && totalPrimitives s2.Geometry > 0
                                    && totalPrimitives s3.Geometry > 0

                                if distinctGeoms.Length >= 2 && allNonEmpty then
                                    found <- Some(candidateFile, head.Pred.Name, kind, weights)
                            | _ -> ()

                    i <- i + 1

                match found with
                | Some(afterFile, ruleName, kind, weights) ->
                    let meta =
                        writeJsonObject (fun w ->
                            w.WriteString("target_rule", ruleName)
                            w.WriteString("variant_kind", kind)
                            w.WriteStartArray "weights"

                            for wt in weights do
                                w.WriteNumberValue wt

                            w.WriteEndArray())

                    makeResult StructAddWeight file afterFile meta
                | None -> NotApplicable "no deterministic production produced multi-seed stochastic variation"

// 3. StructInlineFn (reverse_ablation) ----------------------------------------

/// Analytically computes the post-substitution AST node count of `substExpr env body`
/// without allocating any substituted AST, bailing out early once `cap + 1` is exceeded.
let private estimateSubstNodeCount (argSizes: Map<string, int>) (cap: int) (body: Expr) : int =
    let rec go (acc: int) (e: Expr) : int =
        if acc > cap then
            acc
        else
            match e with
            | Num _ -> acc + 1
            | Ident(n, _) ->
                match argSizes.TryFind n with
                | Some sz -> acc + sz
                | None -> acc + 1
            | Neg x
            | Not x -> go (acc + 1) x
            | Binary(_, a, b) ->
                let acc1 = go (acc + 1) a
                go acc1 b
            | Call(_, args, _) ->
                let mutable cur = acc + 1

                for a in args do
                    cur <- go cur a

                cur
            | FieldAccess(t, _, _) -> go (acc + 1) t
            | RecordLit(_, _, fields, _) ->
                let mutable cur = acc + 1

                for _, _, v in fields do
                    cur <- go cur v

                cur
            | RecordWith(t, fields, _) ->
                let mutable cur = go (acc + 1) t

                for _, _, v in fields do
                    cur <- go cur v

                cur
            | IfExpr(bs, eb, _) ->
                let mutable cur = go (acc + 1) eb

                for c, b, _ in bs do
                    cur <- go (go cur c) b

                cur

    go 0 body

let private inlineFnInExpr (decl: FnDecl) (bodyExpr: Expr) (expr: Expr) : Expr * int * int * bool =
    let paramNames = decl.Params |> List.map _.Name
    let arity = paramNames.Length
    let beforeSize = exprNodeCount expr
    let maxAllowed = max 32 (4 * beforeSize)
    let mutable callCount = 0
    let mutable overflow = false

    let rec go (e: Expr) : Expr * int =
        if overflow then
            e, maxAllowed + 1
        else
            match e with
            | Call(n, args, _) when n = decl.Name && args.Length = arity ->
                let inlinedPairs = args |> List.map go

                if overflow then
                    e, maxAllowed + 1
                else
                    callCount <- callCount + 1

                    let argSizes =
                        List.zip paramNames (inlinedPairs |> List.map snd)
                        |> Map.ofList

                    let estNodes = estimateSubstNodeCount argSizes maxAllowed bodyExpr

                    if estNodes > maxAllowed then
                        overflow <- true
                        e, estNodes
                    else
                        let env =
                            List.zip paramNames (inlinedPairs |> List.map fst)
                            |> Map.ofList

                        let beta = substExpr env bodyExpr
                        beta, estNodes
            | Call(n, args, p) ->
                let pairs = args |> List.map go
                let total = 1 + (pairs |> List.sumBy snd)
                if total > maxAllowed then overflow <- true
                Call(n, pairs |> List.map fst, p), total
            | FieldAccess(t, f, fp) ->
                let t', st = go t
                let total = 1 + st
                if total > maxAllowed then overflow <- true
                FieldAccess(t', f, fp), total
            | RecordLit(tn, tp, fs, p) ->
                let pairs = fs |> List.map (fun (fn, fp, v) -> let v', sv = go v in (fn, fp, v'), sv)
                let total = 1 + (pairs |> List.sumBy snd)
                if total > maxAllowed then overflow <- true
                RecordLit(tn, tp, pairs |> List.map fst, p), total
            | RecordWith(t, fs, p) ->
                let t', st = go t
                let pairs = fs |> List.map (fun (fn, fp, v) -> let v', sv = go v in (fn, fp, v'), sv)
                let total = 1 + st + (pairs |> List.sumBy snd)
                if total > maxAllowed then overflow <- true
                RecordWith(t', pairs |> List.map fst, p), total
            | IfExpr(bs, eb, p) ->
                let eb', seb = go eb
                let pairs = bs |> List.map (fun (c, b, bp) -> let c', sc = go c in let b', sb = go b in (c', b', bp), sc + sb)
                let total = 1 + seb + (pairs |> List.sumBy snd)
                if total > maxAllowed then overflow <- true
                IfExpr(pairs |> List.map fst, eb', p), total
            | Neg x ->
                let x', sz = go x
                let total = 1 + sz
                if total > maxAllowed then overflow <- true
                Neg x', total
            | Not x ->
                let x', sz = go x
                let total = 1 + sz
                if total > maxAllowed then overflow <- true
                Not x', total
            | Binary(op, a, b) ->
                let a', sa = go a
                let b', sb = go b
                let total = 1 + sa + sb
                if total > maxAllowed then overflow <- true
                Binary(op, a', b'), total
            | Num _
            | Ident _ -> e, 1

    let result, finalSize = go expr

    if not overflow && finalSize > maxAllowed then
        overflow <- true

    result, finalSize, callCount, overflow

let mutateInlineFn (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(_, baseWarns, baseStats) ->
        let fnDecls =
            file
            |> List.indexed
            |> List.choose (fun (idx, item) ->
                match item with
                | Fn d ->
                    match d.Body with
                    | FnExprBody bodyExpr -> Some(idx, d, bodyExpr)
                    | FnBlockBody _ -> None
                | _ -> None)

        if fnDecls.IsEmpty then
            NotApplicable "no `fn` helper declarations found"
        else
            let origTotalNodes = fileExprNodeCount file
            let maxFileNodes = max 64 (4 * origTotalNodes)
            let mutable rng = Rng.create seed
            let shuffled = rngShuffle &rng (Array.ofList fnDecls)
            let mutable found: (File * FnDecl * int) option = None
            let mutable i = 0

            while found.IsNone && i < shuffled.Length do
                let fnIdx, decl, bodyExpr = shuffled[i]
                let mutable totalCalls = 0
                let mutable runningFileNodes = 0
                let mutable overflow = false

                let inlineExpr (e: Expr) =
                    if overflow then
                        e
                    else
                        let res, sz, cnt, ov = inlineFnInExpr decl bodyExpr e
                        totalCalls <- totalCalls + cnt
                        runningFileNodes <- runningFileNodes + sz

                        if ov || runningFileNodes > maxFileNodes then
                            overflow <- true

                        res

                let withoutDecl =
                    file
                    |> List.indexed
                    |> List.filter (fun (k, _) -> k <> fnIdx)
                    |> List.map snd

                let candidate = mapFileExprs inlineExpr withoutDecl

                if not overflow && totalCalls > 0 && runningFileNodes <= maxFileNodes then
                    match verifyModel baseWarns 0L candidate with
                    | Some(_, _, candStats) when
                        candStats.Geometry = baseStats.Geometry
                        && derivationEqualModuloLine candStats.Derivation baseStats.Derivation
                        ->
                        found <- Some(candidate, decl, totalCalls)
                    | _ -> ()

                i <- i + 1

            match found with
            | Some(beforeFile, decl, calls) ->
                let meta =
                    writeJsonObject (fun w ->
                        w.WriteString("inlined_fn", decl.Name)
                        w.WriteNumber("call_sites", calls)
                        w.WriteNumber("arity", decl.Params.Length))

                makeResult StructInlineFn beforeFile file meta
            | None -> NotApplicable "no `fn` helper met inlining expansion and equivalence guards"

// 4. StructInlineAs (reverse_ablation) ----------------------------------------

let rec private collectRightModNames (acc: HashSet<string>) (elems: RightElem list) =
    for e in elems do
        match e with
        | RModule fm -> acc.Add fm.Name |> ignore
        | RAny -> ()
        | RBranch b -> collectRightModNames acc b

let private collectHeadContextNames (acc: HashSet<string>) (h: Head) =
    for e in h.Left do
        match e with
        | LModule fm -> acc.Add fm.Name |> ignore
        | LAny -> ()

    collectRightModNames acc h.Right

/// Analytically checks post-inlining element and expression node counts before
/// allocating any expanded `ActualString` for `StructInlineAs`.
let private estimateInlineAsExpansion
    (targetName: string)
    (paramsList: Pattern list)
    (body: ActualString)
    (origElems: int)
    (origExprs: int)
    (maxElems: int)
    (maxAddedElems: int)
    (maxExprs: int)
    (file: File)
    : bool =
    let bodyElemCount = actualElemCount body
    let bodyMods = collectActualModules body
    let bodyExprCount = actualStringExprNodeCount body
    let mutable curElems = origElems - bodyElemCount
    let mutable curExprs = origExprs - bodyExprCount
    let mutable ok = true

    let rec scan (elems: ActualString) =
        for e in elems do
            if ok then
                match e with
                | Module m when m.Name = targetName && m.Args.Length = paramsList.Length ->
                    curElems <- curElems + (bodyElemCount - 1)

                    if curElems > maxElems || (curElems - origElems) > maxAddedElems then
                        ok <- false
                    else
                        let callArgExprs = m.Args |> List.sumBy exprNodeCount
                        let mutable argSizeMap = Map.empty<string, int>

                        for pat, arg in List.zip paramsList m.Args do
                            match pat with
                            | PVar(pn, _) -> argSizeMap <- argSizeMap.Add(pn, exprNodeCount arg)
                            | PWild
                            | PNum _ -> ()

                        let exprCap = max 1 (maxExprs - curExprs + callArgExprs)
                        let mutable expandedExprs = 0

                        for bm in bodyMods do
                            for ba in bm.Args do
                                if expandedExprs <= exprCap then
                                    expandedExprs <- expandedExprs + estimateSubstNodeCount argSizeMap (exprCap - expandedExprs) ba

                        curExprs <- curExprs - callArgExprs + expandedExprs

                        if curExprs > maxExprs then
                            ok <- false
                | Branch b -> scan b
                | Module _
                | Cut -> ()

    for item in file do
        if ok then
            match item with
            | Axiom(a, _) -> scan a
            | RuleItem(Production _ as r) ->
                for s in ruleSuccessors r do
                    scan s
            | TimedRuleItem tr -> scan tr.Successor
            | _ -> ()

    ok && curElems <= maxElems && (curElems - origElems) <= maxAddedElems && curExprs <= maxExprs

let private inlineAsInString
    (targetName: string)
    (paramsList: Pattern list)
    (body: ActualString)
    (elems: ActualString)
    : ActualString * int =
    let mutable count = 0

    let rec go (xs: ActualString) : ActualString =
        xs
        |> List.collect (function
            | Module m when m.Name = targetName && m.Args.Length = paramsList.Length ->
                count <- count + 1
                let mutable env = Map.empty<string, Expr>

                for pat, arg in List.zip paramsList m.Args do
                    match pat with
                    | PVar(pn, _) -> env <- env.Add(pn, arg)
                    | PWild
                    | PNum _ -> ()

                mapActualStringExprs (substExpr env) body
            | Branch b -> [ Branch(go b) ]
            | other -> [ other ])

    let res = go elems
    res, count

let mutateInlineAs (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(_, baseWarns, baseStats) ->
        let prodPreds = HashSet<string>(StringComparer.Ordinal)
        let includeNames = HashSet<string>(StringComparer.Ordinal)
        let contextNames = HashSet<string>(StringComparer.Ordinal)
        let filterNames = HashSet<string>(StringComparer.Ordinal)
        let interpCounts = Dictionary<string, int>(StringComparer.Ordinal)
        let interpBodyUses = HashSet<string>(StringComparer.Ordinal)

        for item in file do
            match item with
            | Include(name, _, _, _) -> includeNames.Add name |> ignore
            | Ignore(names, _)
            | Consider(names, _) ->
                for n, _ in names do
                    filterNames.Add n |> ignore
            | TimedRuleItem tr -> prodPreds.Add tr.Name |> ignore
            | RuleItem(Production(h, _, _)) ->
                prodPreds.Add h.Pred.Name |> ignore
                collectHeadContextNames contextNames h
            | RuleItem(Interpretation(h, _, _) as r) ->
                collectHeadContextNames contextNames h

                let prev =
                    match interpCounts.TryGetValue h.Pred.Name with
                    | true, c -> c
                    | _ -> 0

                interpCounts[h.Pred.Name] <- prev + 1

                for s in ruleSuccessors r do
                    for m in collectActualModules s do
                        interpBodyUses.Add m.Name |> ignore
            | _ -> ()

        let allInterpPreds = Set.ofSeq interpCounts.Keys
        let allProdPreds = Set.ofSeq prodPreds

        let eligible =
            file
            |> List.indexed
            |> List.choose (fun (idx, item) ->
                match item with
                | RuleItem(Interpretation(head, InterpSimple body, _)) ->
                    let name = head.Pred.Name
                    let arity = head.Pred.Params.Length

                    let literalFree =
                        head.Pred.Params
                        |> List.forall (function
                            | PNum _ -> false
                            | _ -> true)

                    let bodyModNames = collectActualModules body |> List.map _.Name |> Set.ofList

                    // Single-pass `as` semantics: body must not reference ANY `as` predecessor
                    // OR any production predecessor (which wouldn't fire during `as` expansion),
                    // and `name` must not appear inside another `as` rule body.
                    let singlePassSafe =
                        Set.isEmpty (Set.intersect bodyModNames allInterpPreds)
                        && Set.isEmpty (Set.intersect bodyModNames allProdPreds)
                        && not (interpBodyUses.Contains name)

                    let contextFree = head.Left.IsEmpty && head.Right.IsEmpty
                    let uniqueInterp = interpCounts[name] = 1
                    let notProdOrCtx =
                        not (prodPreds.Contains name)
                        && not (includeNames.Contains name)
                        && not (contextNames.Contains name)
                        && not (filterNames.Contains name)
                        && not (List.contains name Checker.turtleNames)
                        && not (turtleModuleNames.Contains name)
                        && not (queryModuleNames.Contains name)

                    if contextFree && literalFree && uniqueInterp && notProdOrCtx && singlePassSafe then
                        // Check every call site has matching arity.
                        let callArities =
                            file
                            |> List.collect (function
                                | Axiom(a, _) -> collectActualModules a
                                | RuleItem(Production _ as r) -> ruleSuccessors r |> List.collect collectActualModules
                                | TimedRuleItem tr -> collectActualModules tr.Successor
                                | _ -> [])
                            |> List.filter (fun m -> m.Name = name)
                            |> List.map (fun m -> m.Args.Length)

                        if not callArities.IsEmpty && callArities |> List.forall ((=) arity) then
                            Some(idx, head.Pred, body)
                        else
                            None
                    else
                        None
                | _ -> None)

        if eligible.IsEmpty then
            NotApplicable "no eligible context-free literal-free `as` rules found"
        else
            let origElems = fileActualElemCount file
            let origExprs = fileExprNodeCount file
            let maxElems = max 100 (4 * origElems)
            let maxAddedElems = 350
            let maxExprs = max 100 (4 * origExprs) + 500
            let mutable rng = Rng.create seed
            let shuffled = rngShuffle &rng (Array.ofList eligible)
            let mutable found: (File * FormalModule * int) option = None
            let mutable i = 0

            while found.IsNone && i < shuffled.Length do
                let ruleIdx, pred, body = shuffled[i]

                let withinPreCheck =
                    estimateInlineAsExpansion
                        pred.Name
                        pred.Params
                        body
                        origElems
                        origExprs
                        maxElems
                        maxAddedElems
                        maxExprs
                        file

                if withinPreCheck then
                    let mutable calls = 0

                    let inlineStr (s: ActualString) =
                        let res, c = inlineAsInString pred.Name pred.Params body s
                        calls <- calls + c
                        res

                    let candidate =
                        file
                        |> List.indexed
                        |> List.choose (fun (k, item) ->
                            if k = ruleIdx then
                                None
                            else
                                match item with
                                | Axiom(a, p) -> Some(Axiom(inlineStr a, p))
                                | RuleItem(Production _ as r) -> Some(RuleItem(mapRuleSuccessors inlineStr r))
                                | TimedRuleItem tr -> Some(TimedRuleItem { tr with Successor = inlineStr tr.Successor })
                                | other -> Some other)

                    if calls > 0 then
                        match verifyModel baseWarns 0L candidate with
                        | Some(_, _, candStats) when candStats.Geometry = baseStats.Geometry ->
                            found <- Some(candidate, pred, calls)
                        | _ -> ()

                i <- i + 1

            match found with
            | Some(beforeFile, pred, calls) ->
                let meta =
                    writeJsonObject (fun w ->
                        w.WriteString("inlined_as", pred.Name)
                        w.WriteNumber("call_sites", calls)
                        w.WriteNumber("arity", pred.Params.Length))

                makeResult StructInlineAs beforeFile file meta
            | None -> NotApplicable "no `as` rule met expansion and geometry-equivalence guards"

// 5. StructStripQueryP (reverse_ablation) -------------------------------------

let private isNumConst (target: float) =
    function
    | Num v -> v = target
    | _ -> false

let rec private simplifyBoolExpr (e: Expr) : Expr =
    match e with
    | Not x ->
        match simplifyBoolExpr x with
        | Num v -> Num(if v = 0.0 then 1.0 else 0.0)
        | Not inner -> inner
        | s -> Not s
    | Binary(And, a, b) ->
        let sa = simplifyBoolExpr a
        let sb = simplifyBoolExpr b

        match sa, sb with
        | Num v, _ when v = 0.0 -> Num 0.0
        | _, Num v when v = 0.0 -> Num 0.0
        | Num v, x when v <> 0.0 -> x
        | x, Num v when v <> 0.0 -> x
        | _ -> Binary(And, sa, sb)
    | Binary(Or, a, b) ->
        let sa = simplifyBoolExpr a
        let sb = simplifyBoolExpr b

        match sa, sb with
        | Num v, _ when v <> 0.0 -> Num 1.0
        | _, Num v when v <> 0.0 -> Num 1.0
        | Num v, x when v = 0.0 -> x
        | x, Num v when v = 0.0 -> x
        | _ -> Binary(Or, sa, sb)
    | other -> other

type private QueryPPolarity =
    { /// For each `?P`-bound var, whether `var <= c` / `var < c` is a stop condition
      /// (`true` => unpruned sets `<=`/`<` to 0 and `>`/`>=` to 1;
      ///  `false` => unpruned sets `>=`/`>` to 0 and `<`/`<=` to 1).
      LowStopVars: Set<string>
      HighStopVars: Set<string>
      /// Helper functions taking `?P` vars that return true when INSIDE bounds (e.g. `in_box`).
      InsideFns: Set<string>
      /// Helper functions taking `?P` vars that return true when OUTSIDE bounds.
      OutsideFns: Set<string> }

let private inferQueryPPolarity
    (qVars: Set<string>)
    (branches: (Expr * bool) list)
    : QueryPPolarity =
    let lowStop = HashSet<string>(StringComparer.Ordinal)
    let highStop = HashSet<string>(StringComparer.Ordinal)
    let insideFns = HashSet<string>(StringComparer.Ordinal)
    let outsideFns = HashSet<string>(StringComparer.Ordinal)

    let rec inspect (stopBranch: bool) (negated: bool) (e: Expr) =
        let isStopContext = if negated then not stopBranch else stopBranch

        match e with
        | Not inner -> inspect stopBranch (not negated) inner
        | Binary((And | Or), a, b) ->
            inspect stopBranch negated a
            inspect stopBranch negated b
        | Call(fnName, args, _) when args |> List.exists (exprMentionsAny qVars) ->
            if isStopContext then
                outsideFns.Add fnName |> ignore
            else
                insideFns.Add fnName |> ignore
        | Binary((Lt | Le | Gt | Ge) as op, lhs, rhs) ->
            let lhsQ = exprMentionsAny qVars lhs
            let rhsQ = exprMentionsAny qVars rhs

            if lhsQ || rhsQ then
                let vars = HashSet<string>(StringComparer.Ordinal)
                collectExprIdents vars (if lhsQ then lhs else rhs)

                let effOp =
                    if lhsQ then
                        op
                    else
                        match op with
                        | Lt -> Gt
                        | Le -> Ge
                        | Gt -> Lt
                        | Ge -> Le
                        | other -> other

                let isLowCmp = effOp = Lt || effOp = Le

                for v in vars do
                    if qVars.Contains v then
                        if (isLowCmp && isStopContext) || (not isLowCmp && not isStopContext) then
                            lowStop.Add v |> ignore
                        else
                            highStop.Add v |> ignore
        | _ -> ()

    for g, isRecursive in branches do
        inspect (not isRecursive) false g

    { LowStopVars = Set.ofSeq lowStop
      HighStopVars = Set.ofSeq highStop
      InsideFns = Set.ofSeq insideFns
      OutsideFns = Set.ofSeq outsideFns }

let private disableQueryPInGuard
    (qVars: Set<string>)
    (pol: QueryPPolarity)
    (isRecursiveBranch: bool)
    (guard: Expr)
    : Expr =
    let rec rewrite (negated: bool) (e: Expr) : Expr =
        let stopCtx = if negated then isRecursiveBranch else not isRecursiveBranch

        match e with
        | Not inner -> Not(rewrite (not negated) inner)
        | Binary(And, a, b) -> Binary(And, rewrite negated a, rewrite negated b)
        | Binary(Or, a, b) -> Binary(Or, rewrite negated a, rewrite negated b)
        | Call(fnName, args, _) when args |> List.exists (exprMentionsAny qVars) ->
            if pol.InsideFns.Contains fnName && not (pol.OutsideFns.Contains fnName) then
                Num 1.0
            elif pol.OutsideFns.Contains fnName && not (pol.InsideFns.Contains fnName) then
                Num 0.0
            else
                Num(if stopCtx then 0.0 else 1.0)
        | Binary((Lt | Le | Gt | Ge | Eq | Ne) as op, lhs, rhs) when
            exprMentionsAny qVars lhs || exprMentionsAny qVars rhs
            ->
            let lhsQ = exprMentionsAny qVars lhs
            let qSide = if lhsQ then lhs else rhs
            let vars = HashSet<string>(StringComparer.Ordinal)
            collectExprIdents vars qSide
            let qMentioned = vars |> Seq.filter qVars.Contains |> List.ofSeq

            let effOp =
                if lhsQ then
                    op
                else
                    match op with
                    | Lt -> Gt
                    | Le -> Ge
                    | Gt -> Lt
                    | Ge -> Le
                    | other -> other

            let allLowStop =
                not qMentioned.IsEmpty
                && qMentioned |> List.forall (fun v -> pol.LowStopVars.Contains v && not (pol.HighStopVars.Contains v))

            let allHighStop =
                not qMentioned.IsEmpty
                && qMentioned |> List.forall (fun v -> pol.HighStopVars.Contains v && not (pol.LowStopVars.Contains v))

            let evalTruth =
                if allLowStop then
                    match effOp with
                    | Lt
                    | Le -> 0.0
                    | Gt
                    | Ge -> 1.0
                    | _ -> if stopCtx then 0.0 else 1.0
                elif allHighStop then
                    match effOp with
                    | Gt
                    | Ge -> 0.0
                    | Lt
                    | Le -> 1.0
                    | _ -> if stopCtx then 0.0 else 1.0
                else
                    if stopCtx then 0.0 else 1.0

            Num evalTruth
        | other -> other

    rewrite false guard |> simplifyBoolExpr

let rec private stripQueryPModules (elems: ActualString) : ActualString * int =
    let mutable removed = 0

    let rec go (xs: ActualString) : ActualString =
        xs
        |> List.collect (function
            | Module m when m.Name = "?P" ->
                removed <- removed + 1
                []
            | Branch b -> [ Branch(go b) ]
            | other -> [ other ])

    let res = go elems
    res, removed

let private bboxViolatedOrChanged (beforeG: Stats.GeometryStats) (afterG: Stats.GeometryStats) : bool =
    if beforeG = afterG then
        false
    else
        let eps = 1e-4

        let bboxExpanded =
            match beforeG.BBox, afterG.BBox with
            | Some b, Some a ->
                b.Min.X < a.Min.X - eps
                || b.Min.Y < a.Min.Y - eps
                || b.Min.Z < a.Min.Z - eps
                || b.Max.X > a.Max.X + eps
                || b.Max.Y > a.Max.Y + eps
                || b.Max.Z > a.Max.Z + eps
            | _ -> false

        bboxExpanded
        || beforeG.TotalSegmentLength > afterG.TotalSegmentLength + eps
        || totalPrimitives beforeG <> totalPrimitives afterG

let mutateStripQueryP (_seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(_, baseWarns, baseStats) ->
        // Check strict preconditions on `?P` usage across the file.
        let mutable hasQueryPLeft = false
        let mutable rejectedReason: string option = None

        let reject msg =
            if rejectedReason.IsNone then
                rejectedReason <- Some msg

        let rec rightHasQueryP (elems: RightElem list) =
            elems
            |> List.exists (function
                | RModule fm -> fm.Name = "?P"
                | RAny -> false
                | RBranch b -> rightHasQueryP b)

        for item in file do
            match item with
            | Ignore(names, _)
            | Consider(names, _) ->
                let qOnly = names |> List.forall (fun (n, _) -> n = "?P")
                if qOnly then reject "`?P` is the sole entry of `ignore:`/`consider:`"
            | RuleItem(Interpretation(h, _, _) as r) ->
                if h.Left |> List.exists (function LModule fm -> fm.Name = "?P" | _ -> false) then
                    reject "`?P` appears in an `as` left context"

                if rightHasQueryP h.Right then
                    reject "`?P` appears in an `as` right context"

                if ruleSuccessors r |> List.exists (collectActualModules >> List.exists (fun m -> m.Name = "?P")) then
                    reject "`?P` appears in an `as` successor"
            | RuleItem(Production(h, body, _)) ->
                if h.Pred.Name = "?P" then
                    let isPureCleanup =
                        h.Left.IsEmpty
                        && h.Right.IsEmpty
                        && match body with
                           | ProdSimple [] -> true
                           | _ -> false

                    if not isPureCleanup then
                        reject "`?P` predecessor production is not a pure context-free `-> empty;` cleanup rule"

                if rightHasQueryP h.Right then
                    reject "`?P` appears in a production right context"

                let qpFormals =
                    h.Left
                    |> List.choose (function
                        | LModule fm when fm.Name = "?P" -> Some fm
                        | _ -> None)

                if not qpFormals.IsEmpty then
                    hasQueryPLeft <- true
                    let qVars = HashSet<string>(StringComparer.Ordinal)

                    for fm in qpFormals do
                        for pat in fm.Params do
                            match pat with
                            | PVar(n, _) -> qVars.Add n |> ignore
                            | PWild -> ()
                            | PNum _ -> reject "`?P` left context contains a numeric literal pattern"

                    let qVarSet = Set.ofSeq qVars

                    let succUsesQ (s: ActualString) =
                        collectActualModules s
                        |> List.exists (fun m -> m.Args |> List.exists (exprMentionsAny qVarSet))

                    match body with
                    | ProdSimple s ->
                        if succUsesQ s then
                            reject "`?P`-bound variable used in production successor"
                    | ProdBlock _ -> reject "`?P` rule uses a P1 `do { ... }` block"
                    | ProdGuarded(bs, e) ->
                        if bs |> List.exists (fun b -> succUsesQ b.Successor) || (e |> Option.exists succUsesQ) then
                            reject "`?P`-bound variable used in production successor"
                    | ProdWeighted(bs, e) ->
                        if
                            bs |> List.exists (fun b -> exprMentionsAny qVarSet b.Weight || succUsesQ b.Successor)
                            || (e |> Option.exists succUsesQ)
                        then
                            reject "`?P`-bound variable used in production weight or successor"
            | _ -> ()

        match rejectedReason with
        | Some msg -> NotApplicable msg
        | None when not hasQueryPLeft -> NotApplicable "no `?P` left-context pruning rules found"
        | None ->
            // Build static production reachability to classify recursive vs stop branches.
            let prodCalls = Dictionary<string, HashSet<string>>(StringComparer.Ordinal)

            for item in file do
                match item with
                | RuleItem(Production(h, _, _) as r) ->
                    let set =
                        match prodCalls.TryGetValue h.Pred.Name with
                        | true, s -> s
                        | _ ->
                            let s = HashSet<string>(StringComparer.Ordinal)
                            prodCalls[h.Pred.Name] <- s
                            s

                    for succ in ruleSuccessors r do
                        for m in collectActualModules succ do
                            set.Add m.Name |> ignore
                | _ -> ()

            let canReach (start: string) (target: string) : bool =
                let visited = HashSet<string>(StringComparer.Ordinal)
                let queue = Queue<string>()
                queue.Enqueue start
                visited.Add start |> ignore
                let mutable reached = false

                while not reached && queue.Count > 0 do
                    let cur = queue.Dequeue()

                    match prodCalls.TryGetValue cur with
                    | true, nexts ->
                        for nxt in nexts do
                            if nxt = target then
                                reached <- true
                            elif visited.Add nxt then
                                queue.Enqueue nxt
                    | _ -> ()

                reached

            let succIsRecursive (predName: string) (s: ActualString) : bool =
                collectActualModules s
                |> List.exists (fun m -> m.Name = predName || canReach m.Name predName)

            let mutable transformOk = true
            let mutable removedEmitters = 0
            let strippedRuleNames = ResizeArray<string>()

            let stripEmitters (s: ActualString) =
                let res, cnt = stripQueryPModules s
                removedEmitters <- removedEmitters + cnt
                res

            let transformedItems = ResizeArray<Item>()

            for item in file do
                match item with
                | Ignore(names, pos) ->
                    let kept = names |> List.filter (fun (n, _) -> n <> "?P")
                    transformedItems.Add(Ignore(kept, pos))
                | Consider(names, pos) ->
                    let kept = names |> List.filter (fun (n, _) -> n <> "?P")
                    transformedItems.Add(Consider(kept, pos))
                | Axiom(a, pos) -> transformedItems.Add(Axiom(stripEmitters a, pos))
                | RuleItem(Production(h, _, _)) when h.Pred.Name = "?P" ->
                    // Drop `?P(_, _, _) -> empty;` cleanup rule.
                    ()
                | RuleItem(Production(h, body, pos)) ->
                    let qpFormals =
                        h.Left
                        |> List.choose (function
                            | LModule fm when fm.Name = "?P" -> Some fm
                            | _ -> None)

                    if qpFormals.IsEmpty then
                        let newBody =
                            match body with
                            | ProdSimple s -> ProdSimple(stripEmitters s)
                            | ProdBlock stmts -> ProdBlock stmts
                            | ProdGuarded(bs, e) ->
                                ProdGuarded(
                                    bs |> List.map (fun b -> { b with Successor = stripEmitters b.Successor }),
                                    Option.map stripEmitters e
                                )
                            | ProdWeighted(bs, e) ->
                                ProdWeighted(
                                    bs |> List.map (fun b -> { b with Successor = stripEmitters b.Successor }),
                                    Option.map stripEmitters e
                                )

                        transformedItems.Add(RuleItem(Production(h, newBody, pos)))
                    else
                        strippedRuleNames.Add h.Pred.Name

                        let qVars =
                            qpFormals
                            |> List.collect (fun fm ->
                                fm.Params
                                |> List.choose (function
                                    | PVar(n, _) -> Some n
                                    | _ -> None))
                            |> Set.ofList

                        let newHead =
                            { h with
                                Left =
                                    h.Left
                                    |> List.filter (function
                                        | LModule fm -> fm.Name <> "?P"
                                        | LAny -> true) }

                        let newBodyOpt =
                            match body with
                            | ProdSimple s -> Some(ProdSimple(stripEmitters s))
                            | ProdBlock _ -> None
                            | ProdGuarded(bs, e) ->
                                let pol =
                                    inferQueryPPolarity
                                        qVars
                                        (bs |> List.map (fun b -> b.Guard, succIsRecursive h.Pred.Name b.Successor))

                                let simplified =
                                    bs
                                    |> List.map (fun b ->
                                        let g' = disableQueryPInGuard qVars pol (succIsRecursive h.Pred.Name b.Successor) b.Guard
                                        if exprMentionsAny qVars g' then transformOk <- false
                                        { Guard = g'; Successor = stripEmitters b.Successor })

                                let kept = ResizeArray<GuardBranch>()
                                let mutable finalElse = Option.map stripEmitters e
                                let mutable hitAlwaysTrue = false

                                for b in simplified do
                                    if not hitAlwaysTrue then
                                        if isNumConst 0.0 b.Guard then
                                            ()
                                        elif isNumConst 1.0 b.Guard then
                                            finalElse <- Some b.Successor
                                            hitAlwaysTrue <- true
                                        else
                                            kept.Add b

                                if kept.Count = 0 then
                                    match finalElse with
                                    | Some s -> Some(ProdSimple s)
                                    | None -> None
                                else
                                    Some(ProdGuarded(List.ofSeq kept, finalElse))
                            | ProdWeighted(bs, e) ->
                                let pol =
                                    inferQueryPPolarity
                                        qVars
                                        (bs
                                         |> List.choose (fun b ->
                                             b.Guard
                                             |> Option.map (fun g -> g, succIsRecursive h.Pred.Name b.Successor)))

                                let simplified =
                                    bs
                                    |> List.choose (fun b ->
                                        let isRec = succIsRecursive h.Pred.Name b.Successor

                                        match b.Guard with
                                        | None -> Some { b with Successor = stripEmitters b.Successor }
                                        | Some g ->
                                            let g' = disableQueryPInGuard qVars pol isRec g
                                            if exprMentionsAny qVars g' then transformOk <- false

                                            if isNumConst 0.0 g' then
                                                None
                                            elif isNumConst 1.0 g' then
                                                Some
                                                    { b with
                                                        Guard = None
                                                        Successor = stripEmitters b.Successor }
                                            else
                                                Some
                                                    { b with
                                                        Guard = Some g'
                                                        Successor = stripEmitters b.Successor })

                                let finalElse =
                                    if simplified |> List.exists (fun b -> b.Guard.IsNone) then
                                        None
                                    else
                                        Option.map stripEmitters e

                                match simplified, finalElse with
                                | [], Some s -> Some(ProdSimple s)
                                | [], None -> None
                                | [ single ], None when single.Guard.IsNone -> Some(ProdSimple single.Successor)
                                | bs', elseOpt -> Some(ProdWeighted(bs', elseOpt))

                        match newBodyOpt with
                        | Some nb -> transformedItems.Add(RuleItem(Production(newHead, nb, pos)))
                        | None -> transformOk <- false
                | other -> transformedItems.Add other

            if not transformOk then
                NotApplicable "`?P` guard could not be cleanly simplified without leaving `?P`-bound variables"
            else
                let candidateFile = List.ofSeq transformedItems

                match verifyModel baseWarns 0L candidateFile with
                | Some(_, candWarns, candStats) when
                    candWarns.IsEmpty
                    && totalPrimitives candStats.Geometry > 0
                    && bboxViolatedOrChanged candStats.Geometry baseStats.Geometry
                    ->
                    let meta =
                        writeJsonObject (fun w ->
                            w.WriteStartArray "stripped_rules"

                            for r in strippedRuleNames do
                                w.WriteStringValue r

                            w.WriteEndArray()
                            w.WriteNumber("removed_emitters", removedEmitters)
                            w.WriteNumber("before_segment_length", candStats.Geometry.TotalSegmentLength)
                            w.WriteNumber("after_segment_length", baseStats.Geometry.TotalSegmentLength))

                    makeResult StructStripQueryP candidateFile file meta
                | _ -> NotApplicable "unpruned `?P` starter failed 0-warning or boundary-violation verification"

// 6. StructTruncateOrder (reverse_ablation) -----------------------------------

let private computeStaticDepths (file: File) : Map<string, int * int> =
    // Compute (minDepth, maxDepth) of bracket nesting at which each module is invoked.
    let edges = Dictionary<string, ResizeArray<string * int>>(StringComparer.Ordinal)

    let addEdge (src: string) (dst: string) (delta: int) =
        let list =
            match edges.TryGetValue src with
            | true, l -> l
            | _ ->
                let l = ResizeArray<string * int>()
                edges[src] <- l
                l

        list.Add(dst, delta)

    let rec walk (src: string) (depth: int) (elems: ActualString) =
        for e in elems do
            match e with
            | Module m -> addEdge src m.Name depth
            | Branch b -> walk src (depth + 1) b
            | Cut -> ()

    for item in file do
        match item with
        | Axiom(a, _) -> walk "__AXIOM__" 0 a
        | RuleItem r ->
            let p = (Rule.head r).Pred.Name

            for s in ruleSuccessors r do
                walk p 0 s
        | TimedRuleItem tr -> walk tr.Name 0 tr.Successor
        | _ -> ()

    let minD = Dictionary<string, int>(StringComparer.Ordinal)
    let maxD = Dictionary<string, int>(StringComparer.Ordinal)
    minD["__AXIOM__"] <- 0
    maxD["__AXIOM__"] <- 0

    // Bounded relaxation (cap depth at 16 so recursive rules stay bounded).
    for _ = 1 to 12 do
        let snap = [ for kv in minD -> kv.Key, kv.Value, maxD[kv.Key] ]

        for src, lo, hi in snap do
            match edges.TryGetValue src with
            | true, outs ->
                for dst, d in outs do
                    let nLo = min 16 (lo + d)
                    let nHi = min 16 (hi + d)

                    match minD.TryGetValue dst with
                    | true, oldLo ->
                        if nLo < oldLo then
                            minD[dst] <- nLo

                        if nHi > maxD[dst] then
                            maxD[dst] <- nHi
                    | _ ->
                        minD[dst] <- nLo
                        maxD[dst] <- nHi
            | _ -> ()

    [ for kv in minD do
          if kv.Key <> "__AXIOM__" then
              yield kv.Key, (kv.Value, maxD[kv.Key]) ]
    |> Map.ofList

let rec private elemContainsBranch (elems: ActualString) : bool =
    elems
    |> List.exists (function
        | Branch _ -> true
        | _ -> false)

let rec private stripNestedBranchesPromotingFirstLeaf (leafNames: Set<string>) (elems: ActualString) : ActualString =
    // Remove `[ ... ]` sub-branches from a twig production, preserving the axial stem.
    // If no unbracketed leaf call remains in the axial stem, promote one leaf call unbracketed.
    let mutable promotedLeaf: ActualModule option = None

    let rec findLeaf (xs: ActualString) =
        xs
        |> List.tryPick (function
            | Module m when leafNames.Contains m.Name -> Some m
            | Branch b -> findLeaf b
            | _ -> None)

    let kept =
        elems
        |> List.collect (function
            | Branch b ->
                if promotedLeaf.IsNone then
                    promotedLeaf <- findLeaf b

                []
            | other -> [ other ])

    let keptHasLeaf =
        collectActualModules kept
        |> List.exists (fun m -> leafNames.Contains m.Name)

    if keptHasLeaf then
        kept
    else
        match promotedLeaf with
        | Some leaf -> kept @ [ Module leaf ]
        | None -> kept

let private tryDecrementRecursiveDepth (targetName: string) (paramIdx: int) (file: File) : File option =
    let mutable changed = false

    let rec mapStr (elems: ActualString) : ActualString =
        elems
        |> List.map (function
            | Module m when m.Name = targetName && paramIdx < m.Args.Length ->
                match tryNumericLiteral m.Args[paramIdx] with
                | Some v when Math.Floor v = v && v >= 2.0 && (v - 1.0) < v ->
                    changed <- true
                    let arr = Array.ofList m.Args
                    arr[paramIdx] <- Num(v - 1.0)
                    Module { m with Args = List.ofArray arr }
                | _ -> Module m
            | Branch b -> Branch(mapStr b)
            | other -> other)

    let updated =
        file
        |> List.map (function
            | Axiom(a, p) -> Axiom(mapStr a, p)
            | RuleItem(Production(h, _, _) as r) when h.Pred.Name <> targetName ->
                RuleItem(mapRuleSuccessors mapStr r)
            | other -> other)

    if changed then Some updated else None

let mutateTruncateOrder (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(baseModel, baseWarns, baseStats) ->
        let afterOrder = maxBranchOrder baseStats.Geometry

        if Model.isTimed baseModel || afterOrder < 2 || totalPrimitives baseStats.Geometry = 0 then
            NotApplicable "model has fewer than 2 branch orders to truncate"
        else
            let depths = computeStaticDepths file

            let interpNames =
                file
                |> List.choose (function
                    | RuleItem(Interpretation(h, _, _)) -> Some h.Pred.Name
                    | _ -> None)
                |> Set.ofList

            let firedSet =
                baseStats.Derivation.RuleFirings
                |> List.filter (fun rf -> rf.Count > 0L)
                |> List.map _.Predecessor
                |> Set.ofList

            let candidates = ResizeArray<string * string * File>()

            // Strategy 1: Decrement depth parameter on recursive productions that branch recursively
            for item in file do
                match item with
                | RuleItem(Production(h, _, _) as r) when firedSet.Contains h.Pred.Name ->
                    let recCallsInBranch =
                        ruleSuccessors r
                        |> List.exists (fun s ->
                            s
                            |> List.exists (function
                                | Branch b -> collectActualModules b |> List.exists (fun m -> m.Name = h.Pred.Name)
                                | _ -> false))

                    if recCallsInBranch then
                        for pIdx = 0 to h.Pred.Params.Length - 1 do
                            match tryDecrementRecursiveDepth h.Pred.Name pIdx file with
                            | Some f -> candidates.Add("decrement_recursive_depth", h.Pred.Name, f)
                            | None -> ()
                | _ -> ()

            // Strategy 2: Flatten deepest fired twig productions (depth >= 1) by stripping their
            // nested `[ ... ]` sub-branches while moving foliage up 1 tier.
            let twigProds =
                file
                |> List.indexed
                |> List.choose (fun (idx, item) ->
                    match item with
                    | RuleItem(Production(h, _, _) as r) when
                        firedSet.Contains h.Pred.Name
                        && (ruleSuccessors r |> List.exists elemContainsBranch)
                        ->
                        match depths.TryFind h.Pred.Name with
                        | Some(loD, hiD) when loD >= 1 -> Some(hiD, idx, h.Pred.Name, r)
                        | _ -> None
                    | _ -> None)
                |> List.sortByDescending (fun (hiD, _, _, _) -> hiD)

            for _, idx, name, r in twigProds do
                let flattened =
                    file
                    |> List.mapi (fun k it ->
                        if k = idx then
                            RuleItem(mapRuleSuccessors (stripNestedBranchesPromotingFirstLeaf interpNames) r)
                        else
                            it)

                candidates.Add("flatten_twig_tier", name, flattened)

            // Strategy 3: Flatten deepest fired `as` interpretation rule that contains nested `[ ... ]`
            let deepAsRules =
                file
                |> List.indexed
                |> List.choose (fun (idx, item) ->
                    match item with
                    | RuleItem(Interpretation(h, _, _) as r) when
                        ruleSuccessors r |> List.exists elemContainsBranch
                        ->
                        match depths.TryFind h.Pred.Name with
                        | Some(loD, hiD) when loD >= 1 -> Some(hiD, idx, h.Pred.Name, r)
                        | _ -> None
                    | _ -> None)
                |> List.sortByDescending (fun (hiD, _, _, _) -> hiD)

            for _, idx, name, r in deepAsRules do
                let flattened =
                    file
                    |> List.mapi (fun k it ->
                        if k = idx then
                            RuleItem(mapRuleSuccessors (stripNestedBranchesPromotingFirstLeaf Set.empty) r)
                        else
                            it)

                candidates.Add("flatten_foliage_as", name, flattened)

            if candidates.Count = 0 then
                NotApplicable "no multi-order branching production found to truncate"
            else
                let mutable rng = Rng.create seed
                let shuffled = rngShuffle &rng (candidates.ToArray())

                // Evaluate shuffled candidates, short-circuiting immediately on the first
                // exact -1 branch-order drop (keeping a shallower fallback if none hit -1).
                let mutable exactMatch: (string * string * File * int) option = None
                let mutable fallbackMatch: (string * string * File * int) option = None
                let mutable idx = 0

                while exactMatch.IsNone && idx < shuffled.Length do
                    let strat, ruleName, candFile = shuffled[idx]

                    match verifyModel baseWarns 0L candFile with
                    | Some(_, _, candStats) ->
                        let beforeOrder = maxBranchOrder candStats.Geometry
                        let beforePrims = totalPrimitives candStats.Geometry

                        let heightOk =
                            match candStats.Geometry.Height, baseStats.Geometry.Height with
                            | Some bh, Some ah when ah > 0.0 -> bh >= 0.35 * ah
                            | _ -> true

                        if beforeOrder <= afterOrder - 1 && beforeOrder >= 1 && beforePrims > 0 && heightOk then
                            if beforeOrder = afterOrder - 1 then
                                exactMatch <- Some(strat, ruleName, candFile, beforeOrder)
                            elif fallbackMatch.IsNone then
                                fallbackMatch <- Some(strat, ruleName, candFile, beforeOrder)
                    | None -> ()

                    idx <- idx + 1

                match Option.orElse fallbackMatch exactMatch with
                | None -> NotApplicable "no branch-order truncation preserved a valid shallower skeleton"
                | Some(strat, ruleName, beforeFile, beforeOrder) ->
                    let meta =
                        writeJsonObject (fun w ->
                            w.WriteString("strategy", strat)
                            w.WriteString("target_rule", ruleName)
                            w.WriteNumber("before_max_order", beforeOrder)
                            w.WriteNumber("after_max_order", afterOrder))

                    makeResult StructTruncateOrder beforeFile file meta

// 7. StructStripGcOrgans (reverse_ablation) -----------------------------------

let private hasPinchedCircleGc (elems: ActualString) : bool =
    let rec scan (xs: ActualString) : bool =
        let mods =
            xs
            |> List.choose (function
                | Module m -> Some m
                | _ -> None)

        let hasCircle = mods |> List.exists (fun m -> m.Name = "ContourCircle")
        let startIdx = mods |> List.tryFindIndex (fun m -> m.Name = "StartGC")
        let endIdx = mods |> List.tryFindIndexBack (fun m -> m.Name = "EndGC")

        let hasPinch =
            mods
            |> List.exists (fun m ->
                m.Name = "!"
                && m.Args.Length = 1
                && match tryNumericLiteral m.Args[0] with
                   | Some v -> v >= 0.0 && v <= 0.002
                   | None -> false)

        let here =
            match startIdx, endIdx with
            | Some s, Some e when s < e && hasCircle && hasPinch -> true
            | _ -> false

        here
        || xs
           |> List.exists (function
               | Branch b -> scan b
               | _ -> false)

    scan elems

let private isNonDrawingHelper (name: string) =
    match name with
    | "+"
    | "-"
    | "&"
    | "^"
    | "\\"
    | "/"
    | "|"
    | "$"
    | "!"
    | "'"
    | "f"
    | "ContourCircle"
    | "ContourFlat"
    | "ContourCup"
    | "ContourV"
    | "ScaleContour"
    | "ContourSides" -> true
    | _ -> false

/// Single-pass O(N) removal of `targets` from `elems`, returning
/// `(cleanedElems, hadAnyTarget, hasAnySubstantiveRemaining)`.
let rec private removeTargetModuleCleanCore
    (targets: Set<string>)
    (elems: ActualString)
    : ActualString * bool * bool =
    let acc = ResizeArray<ActualElem>()
    let mutable anyTarget = false
    let mutable anySubstantive = false

    for e in elems do
        match e with
        | Module m when targets.Contains m.Name -> anyTarget <- true
        | Module m ->
            acc.Add(Module m)

            if not (isNonDrawingHelper m.Name) then
                anySubstantive <- true
        | Branch b ->
            let b', bHadTarget, bHasSub = removeTargetModuleCleanCore targets b

            if bHadTarget then
                anyTarget <- true

            if bHadTarget && not bHasSub then
                // Branch existed solely to position/style stripped organ(s): drop cleanly.
                ()
            else
                acc.Add(Branch b')

                if bHasSub then
                    anySubstantive <- true
        | Cut ->
            acc.Add Cut
            anySubstantive <- true

    List.ofSeq acc, anyTarget, anySubstantive

let private removeTargetModuleClean (targets: Set<string>) (elems: ActualString) : ActualString =
    let res, _, _ = removeTargetModuleCleanCore targets elems
    res

let private isRuleAllEmpty (r: Rule) : bool =
    ruleSuccessors r |> List.forall List.isEmpty

let private groupRulesByPred (file: File) : Map<string, Rule list> =
    file
    |> List.choose (function
        | RuleItem r -> Some((Rule.head r).Pred.Name, r)
        | _ -> None)
    |> List.groupBy fst
    |> List.map (fun (name, grp) -> name, grp |> List.map snd)
    |> Map.ofList

let mutateStripGcOrgans (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(_, baseWarns, baseStats) ->
        if baseStats.Geometry.GcCount = 0 then
            NotApplicable "model emits no generalized cylinders"
        else
            let timedNames =
                file
                |> List.choose (function
                    | TimedRuleItem tr -> Some tr.Name
                    | _ -> None)
                |> Set.ofList

            let prodPredNames =
                file
                |> List.choose (function
                    | RuleItem(Production(h, _, _)) -> Some h.Pred.Name
                    | TimedRuleItem tr -> Some tr.Name
                    | _ -> None)
                |> Set.ofList

            let allInvocations =
                file
                |> List.collect (function
                    | Axiom(a, _) -> collectActualModules a
                    | RuleItem r -> ruleSuccessors r |> List.collect collectActualModules
                    | TimedRuleItem tr -> collectActualModules tr.Successor
                    | _ -> [])
                |> List.map _.Name
                |> Set.ofList

            let rulesByName = groupRulesByPred file

            // Group rules by `Pred.Name` and require EVERY rule for `name` (and zero
            // `TimedRuleItem`s) to satisfy the terminal pinched-GC organ condition.
            let organCandidates =
                rulesByName
                |> Map.toList
                |> List.choose (fun (name, rules) ->
                    if timedNames.Contains name || not (allInvocations.Contains name) then
                        None
                    else
                        let allTerminalAndPinched =
                            rules
                            |> List.forall (fun r ->
                                let succs = ruleSuccessors r

                                let callsProd =
                                    succs
                                    |> List.collect collectActualModules
                                    |> List.exists (fun m -> prodPredNames.Contains m.Name)

                                let nonEmptySuccs = succs |> List.filter (fun s -> not s.IsEmpty)

                                not callsProd
                                && nonEmptySuccs |> List.forall hasPinchedCircleGc)

                        let anyHasOrgan =
                            rules
                            |> List.exists (fun r -> ruleSuccessors r |> List.exists hasPinchedCircleGc)

                        if allTerminalAndPinched && anyHasOrgan then Some name else None)

            if organCandidates.IsEmpty then
                NotApplicable "no terminal pinched `ContourCircle` GC organ modules found"
            else
                let mutable rng = Rng.create seed
                let shuffled = rngShuffle &rng (Array.ofList organCandidates)
                let basePrims = totalPrimitives baseStats.Geometry

                // Try stripping all detected pinched organs together first if > 1, then each individually.
                let attempts =
                    [ if shuffled.Length > 1 then
                          yield Array.toList shuffled
                      for o in shuffled do
                          yield [ o ] ]

                let initiallyEmpty =
                    rulesByName
                    |> Map.toList
                    |> List.choose (fun (name, rules) ->
                        if rules |> List.forall isRuleAllEmpty then Some name else None)
                    |> Set.ofList

                let mutable found: (File * string list * string list * int * int) option = None

                for organList in attempts do
                    if found.IsNone then
                        let mutable toRemove = Set.ofList organList
                        let removedRules = ResizeArray<string>()
                        let mutable currentFile = file
                        let mutable progress = true

                        while progress do
                            progress <- false

                            let stripped =
                                currentFile
                                |> List.choose (function
                                    | RuleItem r when toRemove.Contains((Rule.head r).Pred.Name) ->
                                        removedRules.Add((Rule.head r).Pred.Name)
                                        None
                                    | Axiom(a, p) -> Some(Axiom(removeTargetModuleClean toRemove a, p))
                                    | RuleItem r ->
                                        Some(RuleItem(mapRuleSuccessors (removeTargetModuleClean toRemove) r))
                                    | TimedRuleItem tr ->
                                        Some(TimedRuleItem { tr with Successor = removeTargetModuleClean toRemove tr.Successor })
                                    | other -> Some other)

                            // Group all remaining rules by `Pred.Name` and only prune a wrapper
                            // module when ALL of its rules are context-free, newly-empty productions
                            // (and it has no `TimedRuleItem`).
                            let strippedByName = groupRulesByPred stripped

                            let newlyEmpty =
                                strippedByName
                                |> Map.toList
                                |> List.choose (fun (name, rules) ->
                                    if
                                        toRemove.Contains name
                                        || initiallyEmpty.Contains name
                                        || queryModuleNames.Contains name
                                        || timedNames.Contains name
                                    then
                                        None
                                    else
                                        let allEmptyContextFreeProds =
                                            rules
                                            |> List.forall (function
                                                | Production(h, _, _) as r ->
                                                    h.Left.IsEmpty && h.Right.IsEmpty && isRuleAllEmpty r
                                                | Interpretation _ -> false)

                                        if allEmptyContextFreeProds then Some name else None)
                                |> Set.ofList

                            currentFile <- stripped

                            if not newlyEmpty.IsEmpty then
                                toRemove <- Set.union toRemove newlyEmpty
                                progress <- true

                        match verifyModel baseWarns 0L currentFile with
                        | Some(_, _, candStats) ->
                            let candPrims = totalPrimitives candStats.Geometry

                            if
                                candPrims > 0
                                && candPrims < basePrims
                                && candStats.Geometry.GcCount < baseStats.Geometry.GcCount
                            then
                                found <-
                                    Some(
                                        currentFile,
                                        organList,
                                        List.ofSeq removedRules |> List.distinct,
                                        baseStats.Geometry.GcCount - candStats.Geometry.GcCount,
                                        basePrims - candPrims
                                    )
                        | None -> ()

                match found with
                | Some(beforeFile, organs, removedRules, gcDelta, primDelta) ->
                    let meta =
                        writeJsonObject (fun w ->
                            w.WriteStartArray "stripped_organs"

                            for o in organs do
                                w.WriteStringValue o

                            w.WriteEndArray()
                            w.WriteStartArray "removed_rules"

                            for r in removedRules do
                                w.WriteStringValue r

                            w.WriteEndArray()
                            w.WriteNumber("gc_delta", gcDelta)
                            w.WriteNumber("primitives_delta", primDelta))

                    makeResult StructStripGcOrgans beforeFile file meta
                | None -> NotApplicable "stripping pinched GC organs did not preserve a valid non-empty plant"

// 8. StructPolyGcSwap (forward) -----------------------------------------------

/// Estimates a blade length expression from a sequence of `f`/`F` step modules.
let private estimateBladeLength (stepNames: Set<string>) (paramNames: Set<string>) (mods: ActualModule list) : Expr =
    let steps =
        mods
        |> List.filter (fun m -> stepNames.Contains m.Name && m.Args.Length = 1)
        |> List.map (fun m -> m.Args[0])

    let mutable paramScale = Map.empty<string, float>
    let mutable constSum = 0.0
    let mutable anyFound = false

    let addScale (p: string) (k: float) =
        anyFound <- true
        let prev = paramScale.TryFind p |> Option.defaultValue 0.0
        paramScale <- paramScale.Add(p, prev + abs k)

    for e in steps do
        match e with
        | Num v ->
            anyFound <- true
            constSum <- constSum + abs v
        | Ident(n, _) when paramNames.Contains n -> addScale n 1.0
        | Binary(Mul, Ident(n, _), Num k)
        | Binary(Mul, Num k, Ident(n, _)) when paramNames.Contains n -> addScale n k
        | Binary(Div, Ident(n, _), Num k) when paramNames.Contains n && k <> 0.0 -> addScale n (1.0 / k)
        | _ -> ()

    let isPolygon = stepNames.Contains "f" && not (stepNames.Contains "F")
    let divisor = if isPolygon then 2.4 else 1.0

    if not paramScale.IsEmpty then
        let bestParam, totalK =
            paramScale
            |> Map.toList
            |> List.maxBy snd

        let effK = roundClean (max 0.35 (min 2.0 (totalK / divisor)))

        if abs (effK - 1.0) < 0.08 then
            Ident(bestParam, synthPos)
        else
            Binary(Mul, Ident(bestParam, synthPos), Num effK)
    elif anyFound && constSum > 0.0 then
        Num(roundClean (max 0.06 (min 3.0 (constSum / divisor))))
    else
        Num 0.32

let private makeGcBladeElems (useCup: bool) (lenExpr: Expr) : ActualElem list =
    let wExpr = Binary(Mul, lenExpr, Num 0.36)
    let m name args = Module { Name = name; Args = args; Pos = synthPos }

    let contour =
        if useCup then
            [ m "ContourCup" [ Num 0.28 ]; m "ScaleContour" [ Num 1.0; Num 0.28 ] ]
        else
            [ m "ContourV" [ Num 0.24 ]; m "ScaleContour" [ Num 1.0; Num 0.30 ] ]

    [ Branch(
          [ m "ContourSides" [ Num 6.0 ] ]
          @ contour
          @ [ m "!" [ Binary(Mul, wExpr, Num 0.22) ]
              m "StartGC" []
              m "F" [ Binary(Mul, lenExpr, Num 0.18) ]
              m "!" [ wExpr ]
              m "F" [ Binary(Mul, lenExpr, Num 0.34) ]
              m "!" [ Binary(Mul, wExpr, Num 0.72) ]
              m "F" [ Binary(Mul, lenExpr, Num 0.28) ]
              m "!" [ Num 0.0 ]
              m "F" [ Binary(Mul, lenExpr, Num 0.20) ]
              m "EndGC" [] ]
      ) ]

let private makePolyLeafElems (lenExpr: Expr) : ActualElem list =
    let m name args = Module { Name = name; Args = args; Pos = synthPos }

    [ m "{" []
      m "." []
      m "+" [ Num 28.0 ]
      m "f" [ Binary(Mul, lenExpr, Num 0.48) ]
      m "-" [ Num 28.0 ]
      m "f" [ Binary(Mul, lenExpr, Num 0.52) ]
      m "-" [ Num 152.0 ]
      m "f" [ Binary(Mul, lenExpr, Num 0.52) ]
      m "-" [ Num 28.0 ]
      m "f" [ Binary(Mul, lenExpr, Num 0.48) ]
      m "}" [] ]

let rec private replacePolygonSpanWithGc
    (useCup: bool)
    (paramNames: Set<string>)
    (elems: ActualString)
    : ActualString * bool =
    let rec scan (acc: ActualElem list) (rest: ActualElem list) (swapped: bool) =
        match rest with
        | [] -> List.rev acc, swapped
        | Module m :: tail when m.Name = "{" ->
            // Find matching `}` at same level.
            let inner = ResizeArray<ActualElem>()
            let mutable cur = tail
            let mutable depth = 1
            let mutable closed = false

            while not closed && not cur.IsEmpty do
                match cur with
                | Module m2 :: t when m2.Name = "{" ->
                    depth <- depth + 1
                    inner.Add(Module m2)
                    cur <- t
                | Module m2 :: t when m2.Name = "}" ->
                    depth <- depth - 1

                    if depth = 0 then
                        closed <- true
                        cur <- t
                    else
                        inner.Add(Module m2)
                        cur <- t
                | x :: t ->
                    inner.Add x
                    cur <- t
                | [] -> ()

            if closed then
                let innerMods = collectActualModules (List.ofSeq inner)
                let lenExpr = estimateBladeLength (set [ "f" ]) paramNames innerMods
                let gcElems = makeGcBladeElems useCup lenExpr
                scan (List.rev gcElems @ acc) cur true
            else
                scan (Module m :: acc) tail swapped
        | Branch b :: tail ->
            let b', bSwapped = replacePolygonSpanWithGc useCup paramNames b
            scan (Branch b' :: acc) tail (swapped || bSwapped)
        | x :: tail -> scan (x :: acc) tail swapped

    scan [] elems false

let private isGcBladeSetupMod (name: string) =
    name = "ContourCup"
    || name = "ContourV"
    || name = "ContourFlat"
    || name = "ScaleContour"
    || name = "ContourSides"

let private isGcTrailingStyleToken (name: string) =
    isGcBladeSetupMod name || name = "ContourCircle" || name = "!" || name = "'"

/// Collects only the contiguous trailing run of style/contour tokens immediately
/// preceding `StartGC` (since `acc` is reversed), never crossing into earlier GCs.
let private trailingGcSetupMods (revAcc: ActualElem list) : ActualModule list =
    let rec go acc =
        function
        | Module x :: rest when isGcTrailingStyleToken x.Name -> go (x :: acc) rest
        | _ -> acc

    go [] revAcc

/// Drops `isGcBladeSetupMod` only within the contiguous trailing style run
/// immediately preceding the swapped `StartGC`, preserving earlier GCs' setup.
let private stripTrailingGcBladeSetup (revAcc: ActualElem list) : ActualElem list =
    let rec go prefix =
        function
        | Module x :: rest when isGcTrailingStyleToken x.Name ->
            if isGcBladeSetupMod x.Name then
                go prefix rest
            else
                go (Module x :: prefix) rest
        | remainder -> (List.rev prefix) @ remainder

    go [] revAcc

let rec private replaceGcSpanWithPoly
    (fileHasBladeContour: bool)
    (paramNames: Set<string>)
    (elems: ActualString)
    : ActualString * bool =
    let rec scan (acc: ActualElem list) (rest: ActualElem list) (swapped: bool) =
        match rest with
        | [] -> List.rev acc, swapped
        | Module m :: tail when m.Name = "StartGC" ->
            let inner = ResizeArray<ActualElem>()
            let mutable cur = tail
            let mutable closed = false

            while not closed && not cur.IsEmpty do
                match cur with
                | Module m2 :: t when m2.Name = "EndGC" ->
                    closed <- true
                    cur <- t
                | x :: t ->
                    inner.Add x
                    cur <- t
                | [] -> ()

            if closed then
                let setupMods = trailingGcSetupMods acc
                let innerMods = collectActualModules (List.ofSeq inner)

                let hasCupOrV =
                    (setupMods @ innerMods)
                    |> List.exists (fun x -> x.Name = "ContourCup" || x.Name = "ContourV")

                let hasCircle =
                    (setupMods @ innerMods)
                    |> List.exists (fun x -> x.Name = "ContourCircle")

                let hasPinch =
                    innerMods
                    |> List.exists (fun x ->
                        x.Name = "!"
                        && x.Args.Length = 1
                        && match tryNumericLiteral x.Args[0] with
                           | Some v -> v = 0.0
                           | None -> false)

                if hasCupOrV || (fileHasBladeContour && not hasCircle && hasPinch) then
                    let lenExpr = estimateBladeLength (set [ "F" ]) paramNames innerMods
                    let polyElems = makePolyLeafElems lenExpr
                    let cleanedAcc = stripTrailingGcBladeSetup acc
                    scan (List.rev polyElems @ cleanedAcc) cur true
                else
                    scan (Module m :: acc) tail swapped
            else
                scan (Module m :: acc) tail swapped
        | Branch b :: tail ->
            let b', bSwapped = replaceGcSpanWithPoly fileHasBladeContour paramNames b
            scan (Branch b' :: acc) tail (swapped || bSwapped)
        | x :: tail -> scan (x :: acc) tail swapped

    scan [] elems false

let mutatePolyGcSwap (seed: int64) (file: File) : MutationOutcome =
    match checkBaseline file with
    | None -> NotApplicable "input does not compile and run cleanly within budget"
    | Some(baseModel, baseWarns, baseStats) ->
        if Model.isTimed baseModel then
            NotApplicable "polygon/GC swap not applicable to timed models"
        else
            let fileHasBladeContour =
                file
                |> List.exists (function
                    | Axiom(a, _) ->
                        collectActualModules a
                        |> List.exists (fun m -> m.Name = "ContourCup" || m.Name = "ContourV")
                    | RuleItem r ->
                        ruleSuccessors r
                        |> List.collect collectActualModules
                        |> List.exists (fun m -> m.Name = "ContourCup" || m.Name = "ContourV")
                    | _ -> false)

            let mutable rng = Rng.create seed
            let candidates = ResizeArray<string * string * string * File>()

            for idx, item in List.indexed file do
                match item with
                | RuleItem(Interpretation(head, InterpSimple body, pos)) ->
                    let paramNames =
                        head.Pred.Params
                        |> List.choose (function
                            | PVar(n, _) -> Some n
                            | _ -> None)
                        |> Set.ofList

                    let bodyMods = collectActualModules body
                    let hasPoly = bodyMods |> List.exists (fun m -> m.Name = "{")
                    let hasGc = bodyMods |> List.exists (fun m -> m.Name = "StartGC")

                    if hasPoly && not hasGc then
                        let useCup = rngInt &rng 2 = 0
                        let swappedBody, ok = replacePolygonSpanWithGc useCup paramNames body

                        if ok then
                            let cand =
                                file
                                |> List.mapi (fun k it ->
                                    if k = idx then RuleItem(Interpretation(head, InterpSimple swappedBody, pos)) else it)

                            candidates.Add(
                                "poly_to_gc",
                                head.Pred.Name,
                                (if useCup then "ContourCup" else "ContourV"),
                                cand
                            )

                    if hasGc then
                        let swappedBody, ok = replaceGcSpanWithPoly fileHasBladeContour paramNames body

                        if ok then
                            let cand =
                                file
                                |> List.mapi (fun k it ->
                                    if k = idx then RuleItem(Interpretation(head, InterpSimple swappedBody, pos)) else it)

                            candidates.Add("gc_to_poly", head.Pred.Name, "polygon", cand)
                | RuleItem(Production(head, ProdSimple body, pos)) ->
                    let paramNames =
                        head.Pred.Params
                        |> List.choose (function
                            | PVar(n, _) -> Some n
                            | _ -> None)
                        |> Set.ofList

                    let bodyMods = collectActualModules body
                    let hasPoly = bodyMods |> List.exists (fun m -> m.Name = "{")
                    let hasGc = bodyMods |> List.exists (fun m -> m.Name = "StartGC")

                    if hasPoly && not hasGc then
                        let useCup = rngInt &rng 2 = 0
                        let swappedBody, ok = replacePolygonSpanWithGc useCup paramNames body

                        if ok then
                            let cand =
                                file
                                |> List.mapi (fun k it ->
                                    if k = idx then RuleItem(Production(head, ProdSimple swappedBody, pos)) else it)

                            candidates.Add(
                                "poly_to_gc",
                                head.Pred.Name,
                                (if useCup then "ContourCup" else "ContourV"),
                                cand
                            )

                    if hasGc then
                        let swappedBody, ok = replaceGcSpanWithPoly fileHasBladeContour paramNames body

                        if ok then
                            let cand =
                                file
                                |> List.mapi (fun k it ->
                                    if k = idx then RuleItem(Production(head, ProdSimple swappedBody, pos)) else it)

                            candidates.Add("gc_to_poly", head.Pred.Name, "polygon", cand)
                | _ -> ()

            if candidates.Count = 0 then
                NotApplicable "no polygon leaf or ContourCup/ContourV GC blade rules found to swap"
            else
                let shuffled = rngShuffle &rng (candidates.ToArray())
                let mutable found: (string * string * string * File) option = None
                let mutable i = 0

                while found.IsNone && i < shuffled.Length do
                    let swapDir, ruleName, contourName, candFile = shuffled[i]

                    match verifyModel baseWarns 0L candFile with
                    | Some(_, _, candStats) when totalPrimitives candStats.Geometry > 0 ->
                        let swappedOk =
                            if swapDir = "poly_to_gc" then
                                candStats.Geometry.GcCount > baseStats.Geometry.GcCount
                                && candStats.Geometry.PolygonCount < baseStats.Geometry.PolygonCount
                            else
                                candStats.Geometry.PolygonCount > baseStats.Geometry.PolygonCount
                                && candStats.Geometry.GcCount < baseStats.Geometry.GcCount

                        if swappedOk then
                            found <- Some(swapDir, ruleName, contourName, candFile)
                    | _ -> ()

                    i <- i + 1

                match found with
                | Some(swapDir, ruleName, contourName, afterFile) ->
                    let meta =
                        writeJsonObject (fun w ->
                            w.WriteString("swap_direction", swapDir)
                            w.WriteString("target_rule", ruleName)
                            w.WriteString("contour", contourName))

                    makeResult StructPolyGcSwap file afterFile meta
                | None -> NotApplicable "no polygon/GC blade swap passed geometry verification"
