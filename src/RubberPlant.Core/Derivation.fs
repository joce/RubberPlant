/// Derivation (§4.4), context matching (§4.5) and interpretation (§4.6).
module RubberPlant.Derivation

open System.Collections.Generic
open RubberPlant.Model
open RubberPlant.Spline
open RubberPlant.LString
open RubberPlant.Rng

type RuleFiring =
    { /// 1-based line number of the production rule in the source file.
      Line: int
      /// Strict predecessor module name.
      Predecessor: string
      /// Strict predecessor parameter count.
      Arity: int
      /// Total times this production rule fired across all derivation steps.
      Count: int64 }

type DerivationTrace =
    { Steps: int
      Time: float option
      FixedPointReached: bool
      TotalRuleFirings: int64
      RuleFirings: RuleFiring list }

type private IndexedRule = { Index: int; Rule: CRule }

/// Rules by strict predecessor (name, parameter count), in the order they're
/// tried: rules with context first, then rules without; source order within
/// each group (§4.4).
type RuleIndex =
    private
        { Rules: Dictionary<struct (string * int), IndexedRule[]>
          HasContext: bool }

let buildIndex (rules: CRule list) : RuleIndex =
    let d = Dictionary<struct (string * int), IndexedRule[]>()
    let mutable hasContext = false

    rules
    |> List.mapi (fun i r ->
        if r.HasContext then
            hasContext <- true

        { Index = i; Rule = r })
    |> List.groupBy (fun ir -> struct (ir.Rule.Pred.Name, ir.Rule.Pred.FlatArity))
    |> List.iter (fun (key, rs) ->
        let withContext, without = rs |> List.partition (fun ir -> ir.Rule.HasContext)
        d[key] <- Array.ofList (withContext @ without))

    { Rules = d; HasContext = hasContext }

/// The string being rewritten, with its bracket partners precomputed.
type private Subject =
    { Str: LString
      Partner: int[]
      Context: ContextFilter }

/// Left context: walk toward the root. Skip ignored modules and complete
/// sibling branches; step out of the enclosing branch at a `[` (§4.5).
let private matchLeft (s: Subject) (left: CLeft list) (i: int) (binds: float[]) =
    let rec seek j =
        if j < 0 then
            -1
        else
            match s.Str[j] with
            | Pop -> seek (s.Partner[j] - 1)
            | Push -> seek (j - 1)
            | Cut when ContextFilter.skipsCut s.Context -> seek (j - 1)
            | Mod(n, _) when ContextFilter.skipsModule s.Context n -> seek (j - 1)
            | Cut
            | Mod _ -> j

    let rec go formals j =
        match formals with
        | [] -> true
        | f :: rest ->
            let k = seek j

            k >= 0
            && (match f, s.Str[k] with
                | CLAny, _ -> true
                | CLModule fm, Mod(n, a) -> Eval.matchFormal fm n a binds
                | CLModule _, _ -> false)
            && go rest (k - 1)

    go (List.rev left) (i - 1)

/// New left context (`<<`): walk toward the root through the already-rewritten
/// output prefix `out`, skipping closed sibling branches in O(1) via `outPartner`.
let private matchNewLeft
    (out: ResizeArray<Sym>)
    (outPartner: ResizeArray<int>)
    (context: ContextFilter)
    (left: CLeft list)
    (binds: float[])
    =
    let rec seek j =
        if j < 0 then
            -1
        else
            match out[j] with
            | Pop -> seek (outPartner[j] - 1)
            | Push -> seek (j - 1)
            | Cut when ContextFilter.skipsCut context -> seek (j - 1)
            | Mod(n, _) when ContextFilter.skipsModule context n -> seek (j - 1)
            | Cut
            | Mod _ -> j

    let rec go formals j =
        match formals with
        | [] -> true
        | f :: rest ->
            let k = seek j

            k >= 0
            && (match f, out[k] with
                | CLAny, _ -> true
                | CLModule fm, Mod(n, a) -> Eval.matchFormal fm n a binds
                | CLModule _, _ -> false)
            && go rest (k - 1)

    go (List.rev left) (out.Count - 1)

/// Right context: walk away from the root. A formal `[` enters an actual
/// branch; branches the formal string doesn't mention are skipped; the end
/// of the current branch fails the match (§4.5).
let private matchRight (s: Subject) (right: CRight list) (i: int) (binds: float[]) =
    let n = s.Str.Length

    let rec seekModule j =
        if j >= n then
            -1
        else
            match s.Str[j] with
            | Push -> seekModule (s.Partner[j] + 1)
            | Pop -> -1
            | Cut when ContextFilter.skipsCut s.Context -> seekModule (j + 1)
            | Mod(name, _) when ContextFilter.skipsModule s.Context name -> seekModule (j + 1)
            | Cut
            | Mod _ -> j

    let rec seekBranch j =
        if j >= n then
            -1
        else
            match s.Str[j] with
            | Push -> j
            | Cut when ContextFilter.skipsCut s.Context -> seekBranch (j + 1)
            | Mod(name, _) when ContextFilter.skipsModule s.Context name -> seekBranch (j + 1)
            | _ -> -1

    let rec go formals j =
        match formals with
        | [] -> true
        | CRBranch inner :: rest ->
            let k = seekBranch j
            k >= 0 && go inner (k + 1) && go rest (s.Partner[k] + 1)
        | f :: rest ->
            let k = seekModule j

            k >= 0
            && (match f, s.Str[k] with
                | CRAny, _ -> true
                | CRModule fm, Mod(name, a) -> Eval.matchFormal fm name a binds
                | _ -> false)
            && go rest (k + 1)

    go right (i + 1)

/// New right context (`>>`): walk backward through `revOut` from `revOut.Count - 1`
/// down to `0` (exact left-to-right logical order over the already-rewritten suffix),
/// using `revOutPartner` to enter or skip right-hand `[ ... ]` branches in O(1).
let private matchNewRight
    (revOut: ResizeArray<Sym>)
    (revOutPartner: ResizeArray<int>)
    (context: ContextFilter)
    (right: CRight list)
    (binds: float[])
    =
    let rec seekModule j =
        if j < 0 then
            -1
        else
            match revOut[j] with
            | Push -> seekModule (revOutPartner[j] - 1)
            | Pop -> -1
            | Cut when ContextFilter.skipsCut context -> seekModule (j - 1)
            | Mod(name, _) when ContextFilter.skipsModule context name -> seekModule (j - 1)
            | Cut
            | Mod _ -> j

    let rec seekBranch j =
        if j < 0 then
            -1
        else
            match revOut[j] with
            | Push -> j
            | Cut when ContextFilter.skipsCut context -> seekBranch (j - 1)
            | Mod(name, _) when ContextFilter.skipsModule context name -> seekBranch (j - 1)
            | _ -> -1

    let rec go formals j =
        match formals with
        | [] -> true
        | CRBranch inner :: rest ->
            let k = seekBranch j
            k >= 0 && go inner (k - 1) && go rest (revOutPartner[k] - 1)
        | f :: rest ->
            let k = seekModule j

            k >= 0
            && (match f, revOut[k] with
                | CRAny, _ -> true
                | CRModule fm, Mod(name, a) -> Eval.matchFormal fm name a binds
                | _ -> false)
            && go rest (k - 1)

    go right (revOut.Count - 1)

/// Picks the successor of a non-block rule whose head matched, or None if no branch
/// fires (every guard false and no `else`).
let private choose
    (curves: CurveDef[])
    (fns: CFn[])
    (body: Body)
    (binds: float[])
    (iters: byref<int>)
    (rng: byref<Rng>)
    : Successor option =
    match body with
    | Simple succ -> Some succ
    | Block _ -> failwith "unreachable: Block rules execute via Eval.execRuleBlock"
    | Guarded(branches, elseB) ->
        let mutable fired: Successor option = None
        let mutable rest = branches

        while fired.IsNone && not rest.IsEmpty do
            let g, succ = rest.Head
            rest <- rest.Tail

            if Eval.isTrue (Eval.evalExpr curves fns binds &iters &rng g) then
                fired <- Some succ

        Option.orElse elseB fired
    | Weighted(branches, elseB) ->
        let eligible = ResizeArray<CWeightBranch>()

        for b in branches do
            match b.Guard with
            | None -> eligible.Add b
            | Some g ->
                if Eval.isTrue (Eval.evalExpr curves fns binds &iters &rng g) then
                    eligible.Add b

        if eligible.Count = 0 then
            elseB
        else
            let weighted = ResizeArray<float * Successor>(eligible.Count)
            let mutable maxWeight = 0.0

            for b in eligible do
                let w = Eval.evalExpr curves fns binds &iters &rng b.Weight

                if w < 0.0 || System.Double.IsInfinity w then
                    raise (
                        Eval.EvalError(
                            Codes.InvalidWeight,
                            $"invalid weight %s{formatNumber w}: weights are finite and non-negative"
                        )
                    )

                if w > maxWeight then
                    maxWeight <- w

                weighted.Add(w, b.Successor)

            if maxWeight <= 0.0 then
                raise (Eval.EvalError(Codes.NoPositiveWeight, "no eligible branch has a positive weight"))

            // Scale by the largest weight so the sum can't overflow and tiny
            // (subnormal) weights still compare correctly. Zero weights never fire.
            let positive = ResizeArray<float * Successor>(weighted.Count)
            let mutable total = 0.0

            for w, succ in weighted do
                if w > 0.0 then
                    let scaled = w / maxWeight
                    total <- total + scaled
                    positive.Add(scaled, succ)

            let struct (u, rng') = Rng.next rng
            rng <- rng'
            let target = u * total
            let mutable acc = 0.0
            let mutable chosen = snd positive[positive.Count - 1]
            let mutable i = 0
            let mutable found = false

            while not found && i < positive.Count - 1 do
                let w, succ = positive[i]

                if target < acc + w then
                    chosen <- succ
                    found <- true
                else
                    acc <- acc + w
                    i <- i + 1

            Some chosen

/// Raised with a fully formed diagnostic; caught at the API boundary.
exception private RewriteError of Diagnostic

let private checkLimit (maxModules: int option) (count: int) (stage: string) =
    match maxModules with
    | Some limit when count > limit ->
        raise (
            RewriteError(
                Diagnostic.error
                    Codes.ModuleLimitExceeded
                    None
                    $"module limit of %s{string limit} exceeded in %s{stage} (%s{string count} symbols)"
            )
        )
    | _ -> ()

let private emit
    (curves: CurveDef[])
    (fns: CFn[])
    (addSym: Sym -> unit)
    (ensureRoom: unit -> unit)
    (succ: Successor)
    (binds: float[])
    (iters: byref<int>)
    (rng: byref<Rng>)
    =
    for t in succ do
        ensureRoom ()

        match t with
        | TPush -> addSym Push
        | TPop -> addSym Pop
        | TCut -> addSym Cut
        | TMod(name, args) -> addSym (Mod(name, Eval.evalSymArgs curves fns binds &iters &rng args))

let private symEqual (a: Sym) (b: Sym) =
    match a, b with
    | Push, Push
    | Pop, Pop
    | Cut, Cut -> true
    | Mod(n1, a1), Mod(n2, a2) ->
        if n1 <> n2 || a1.Length <> a2.Length then
            false
        else
            let mutable eq = true
            let mutable i = 0

            while eq && i < a1.Length do
                if a1[i] <> a2[i] then
                    eq <- false

                i <- i + 1

            eq
    | _ -> false

let private lstringEqual (a: LString) (b: LString) =
    if a.Length <> b.Length then
        false
    else
        let mutable eq = true
        let mutable i = 0

        while eq && i < a.Length do
            if not (symEqual a[i] b[i]) then
                eq <- false

            i <- i + 1

        eq

let private isQueryName (name: string) = name = "?P" || name = "?H"

let private hasQuery (str: LString) =
    let mutable found = false
    let mutable i = 0

    while not found && i < str.Length do
        match str[i] with
        | Mod(name, _) when isQueryName name -> found <- true
        | _ -> ()

        i <- i + 1

    found

/// Populates every `?P` and `?H` query module in `str` using shared `Turtle` kinematics.
/// When `interpIndex` is `Some`, honors `as` interpretation rules on the fly without mutating
/// the derived string and counts the post-`as` virtual string length against `maxModules`.
let private populateQueries
    (kctx: Turtle.KinematicContext)
    (curves: CurveDef[])
    (fns: CFn[])
    (interpIndex: RuleIndex option)
    (context: ContextFilter)
    (maxModules: int option)
    (stage: string)
    (str: LString)
    : LString =
    let out = Array.copy str
    let stack = Stack<Turtle.KinematicState>()
    let mutable k = Turtle.initialKinematicState

    let inline stepSym (sym: Sym) =
        match Turtle.stepKinematic kctx stack &k sym with
        | ValueNone -> ()
        | ValueSome diag -> raise (RewriteError diag)

    match interpIndex with
    | None ->
        checkLimit maxModules str.Length stage

        for i in 0 .. str.Length - 1 do
            match str[i] with
            | Mod("?P", _) ->
                out[i] <-
                    Mod(
                        "?P",
                        [| Turtle.normalizeZero k.P.X
                           Turtle.normalizeZero k.P.Y
                           Turtle.normalizeZero k.P.Z |]
                    )
            | Mod("?H", _) ->
                out[i] <-
                    Mod(
                        "?H",
                        [| Turtle.normalizeZero k.H.X
                           Turtle.normalizeZero k.H.Y
                           Turtle.normalizeZero k.H.Z |]
                    )
            | sym -> stepSym sym
    | Some index ->
        checkLimit maxModules 0 stage
        let mutable virtualCount = 0

        let ensureVirtualRoom () =
            match maxModules with
            | Some limit ->
                if virtualCount >= limit then
                    raise (
                        RewriteError(
                            Diagnostic.error
                                Codes.ModuleLimitExceeded
                                None
                                $"module limit of %s{string limit} exceeded during %s{stage}"
                        )
                    )

                virtualCount <- virtualCount + 1
            | None -> ()

        // `subject` wraps `out` so populated `?P`/`?H` values are immediately visible
        // to subsequent `as` left contexts; right contexts cannot reference `?P`/`?H` (RP0126).
        // Brackets never move, so `Partner` stays valid throughout the pass. Skip `matchBrackets`
        // entirely when no `as` rule uses left/right context.
        let subject =
            { Str = out
              Partner = if index.HasContext then matchBrackets out else [||]
              Context = context }

        let dummyRng = Rng.create 0L

        for i in 0 .. str.Length - 1 do
            match str[i] with
            | Mod("?P", _) ->
                ensureVirtualRoom ()

                out[i] <-
                    Mod(
                        "?P",
                        [| Turtle.normalizeZero k.P.X
                           Turtle.normalizeZero k.P.Y
                           Turtle.normalizeZero k.P.Z |]
                    )
            | Mod("?H", _) ->
                ensureVirtualRoom ()

                out[i] <-
                    Mod(
                        "?H",
                        [| Turtle.normalizeZero k.H.X
                           Turtle.normalizeZero k.H.Y
                           Turtle.normalizeZero k.H.Z |]
                    )
            | Mod(name, args) as m ->
                let mutable fired = false

                match index.Rules.TryGetValue(struct (name, args.Length)) with
                | false, _ -> ()
                | true, rules ->
                    let mutable r = 0

                    while not fired && r < rules.Length do
                        let rule = rules[r].Rule
                        let binds = Array.zeroCreate rule.FrameSlots
                        let mutable iters = 0
                        let mutable ruleRng = dummyRng

                        let headMatched =
                            Eval.matchFormal rule.Pred name args binds
                            && matchLeft subject rule.Left i binds
                            && matchRight subject rule.Right i binds

                        if headMatched then
                            try
                                match rule.Body with
                                | Block stmts ->
                                    let buf = ResizeArray<Sym>()

                                    let ensureBufRoom () =
                                        match maxModules with
                                        | Some limit when buf.Count >= limit - virtualCount ->
                                            raise (
                                                RewriteError(
                                                    Diagnostic.error
                                                        Codes.ModuleLimitExceeded
                                                        None
                                                        $"module limit of %s{string limit} exceeded during %s{stage}"
                                                )
                                            )
                                        | _ -> ()

                                    let blockFired =
                                        Eval.execRuleBlock
                                            curves
                                            fns
                                            binds
                                            &iters
                                            &ruleRng
                                            buf.Add
                                            ensureBufRoom
                                            (fun () -> buf.Count)
                                            (fun n -> buf.RemoveRange(n, buf.Count - n))
                                            stmts

                                    if blockFired then
                                        fired <- true
                                        virtualCount <- virtualCount + buf.Count

                                        for sym in buf do
                                            stepSym sym
                                | _ ->
                                    match choose curves fns rule.Body binds &iters &ruleRng with
                                    | Some succ ->
                                        fired <- true

                                        for t in succ do
                                            ensureVirtualRoom ()

                                            let sym =
                                                match t with
                                                | TPush -> Push
                                                | TPop -> Pop
                                                | TCut -> Cut
                                                | TMod(tName, tArgs) ->
                                                    Mod(
                                                        tName,
                                                        Eval.evalSymArgs curves fns binds &iters &ruleRng tArgs
                                                    )

                                            stepSym sym
                                    | None -> ()
                            with Eval.EvalError(code, msg) ->
                                let modText = format [| m |]

                                raise (
                                    RewriteError(
                                        Diagnostic.error
                                            code
                                            (Some rule.Pos)
                                            $"%s{msg} in the rule at line %s{string rule.Pos.Line}, interpreting (%s{stage}) `%s{modText}`"
                                    )
                                )

                        r <- r + 1

                if not fired then
                    ensureVirtualRoom ()
                    stepSym m
            | sym ->
                ensureVirtualRoom ()
                stepSym sym

    out

let rec private stmtsUseForChildren (stmts: CStmt[]) : bool =
    stmts
    |> Array.exists (function
        | CSForChildren _ -> true
        | CSIf(branches, elseBranch) ->
            (branches |> Array.exists (fun (_, b) -> stmtsUseForChildren b))
            || (elseBranch |> Option.exists stmtsUseForChildren)
        | CSFor(_, _, _, b)
        | CSProduceBranch b -> stmtsUseForChildren b
        | CSLocalInit _
        | CSAssign _
        | CSProduce _
        | CSReturn _
        | CSBreak
        | CSContinue -> false)

type private GroupPlan =
    { Index: RuleIndex
      HasNewLeft: bool
      HasNewRight: bool
      UsesForChildren: bool }

let private buildGroupPlan (g: CGroup) : GroupPlan =
    let hasNewLeft =
        g.Rules |> List.exists (fun r -> not r.Left.IsEmpty && r.LeftKind = Ast.NewContext)

    let hasNewRight =
        g.Rules |> List.exists (fun r -> not r.Right.IsEmpty && r.RightKind = Ast.NewContext)

    let usesForChildren =
        g.Rules
        |> List.exists (fun r ->
            match r.Body with
            | Block stmts -> stmtsUseForChildren stmts
            | _ -> false)

    { Index = buildIndex g.Rules
      HasNewLeft = hasNewLeft
      HasNewRight = hasNewRight
      UsesForChildren = usesForChildren }

let private initialOutCapacity (strLen: int) (maxModules: int option) =
    let doubled =
        if strLen > System.Array.MaxLength / 2 then
            System.Array.MaxLength
        else
            strLen * 2

    match maxModules with
    | Some limit -> min doubled (max 0 limit)
    | None -> doubled

/// One left-to-right rewriting pass over `str` (§4.4, `v1.0-P1` §7.2).
/// With `cut`, a `%` drops itself and the rest of its branch, unrewritten
/// (derivation, "Cutting branches"); otherwise it is copied (interpretation).
/// When `trackNewLeft` is true, maintains incremental `outPartner` + `openStack`
/// for O(1)-branch-skip `<<` new left context matching.
let private rewriteForward
    (curves: CurveDef[])
    (fns: CFn[])
    (index: RuleIndex)
    (context: ContextFilter)
    (ruleIndexOffset: int)
    (trackNewLeft: bool)
    (cut: bool)
    (trackQueries: bool)
    (counts: int64[] voption)
    (maxModules: int option)
    (stage: string)
    (what: string)
    (rng: Rng)
    (str: LString)
    =
    checkLimit maxModules 0 stage

    let subject =
        { Str = str
          Partner = matchBrackets str
          Context = context }

    let cap = initialOutCapacity str.Length maxModules
    let out = ResizeArray<Sym>(cap)
    let outPartner = if trackNewLeft then ResizeArray<int>(cap) else null
    let openStack = if trackNewLeft then Stack<int>() else null

    let ensureRoom () =
        match maxModules with
        | Some limit when out.Count >= limit ->
            raise (
                RewriteError(
                    Diagnostic.error
                        Codes.ModuleLimitExceeded
                        None
                        $"module limit of %s{string limit} exceeded during %s{stage}"
                )
            )
        | _ -> ()

    let mutable hasQueryOut = false

    let emitSym sym =
        if trackQueries then
            match sym with
            | Mod(name, _) when isQueryName name -> hasQueryOut <- true
            | _ -> ()

        let idx = out.Count
        out.Add sym

        if trackNewLeft then
            match sym with
            | Push ->
                openStack.Push idx
                outPartner.Add -1
            | Pop ->
                let j = openStack.Pop()
                outPartner[j] <- idx
                outPartner.Add j
            | Cut
            | Mod _ -> outPartner.Add -1

    let addSym sym =
        ensureRoom ()
        emitSym sym

    let getOutCount () = out.Count

    let truncateOut n =
        if trackNewLeft then
            for k = out.Count - 1 downto n do
                match out[k] with
                | Push -> openStack.Pop() |> ignore
                | Pop ->
                    let partnerIdx = outPartner[k]
                    outPartner[partnerIdx] <- -1
                    openStack.Push partnerIdx
                | Cut
                | Mod _ -> ()

            outPartner.RemoveRange(n, outPartner.Count - n)

        out.RemoveRange(n, out.Count - n)

    let mutable rng = rng
    let mutable next = 0
    let mutable anyChanged = false

    while next < str.Length do
        let i = next
        next <- i + 1

        match str[i] with
        | Push
        | Pop -> addSym str[i]
        | Cut when cut ->
            anyChanged <- true
            // Skip to the `]` that closes the branch (kept), or the end of the string.
            let rec branchEnd j =
                if j >= str.Length then
                    j
                else
                    match str[j] with
                    | Pop -> j
                    | Push -> branchEnd (subject.Partner[j] + 1)
                    | Cut
                    | Mod _ -> branchEnd (j + 1)

            next <- branchEnd (i + 1)
        | Cut -> addSym Cut
        | Mod(name, args) as m ->
            match index.Rules.TryGetValue(struct (name, args.Length)) with
            | false, _ -> addSym m
            | true, rules ->
                let mutable fired = false
                let mutable r = 0

                while not fired && r < rules.Length do
                    let indexed = rules[r]
                    let rule = indexed.Rule
                    let binds = Array.zeroCreate rule.FrameSlots

                    try
                        if
                            Eval.matchFormal rule.Pred name args binds
                            && (if rule.Left.IsEmpty then
                                    true
                                elif rule.LeftKind = Ast.NewContext then
                                    matchNewLeft out outPartner context rule.Left binds
                                else
                                    matchLeft subject rule.Left i binds)
                            && matchRight subject rule.Right i binds
                        then
                            let mutable iters = 0

                            match rule.Body with
                            | Block stmts ->
                                let blockFired =
                                    Eval.execRuleBlock
                                        curves
                                        fns
                                        binds
                                        &iters
                                        &rng
                                        emitSym
                                        ensureRoom
                                        getOutCount
                                        truncateOut
                                        stmts

                                if blockFired then
                                    fired <- true
                                    anyChanged <- true

                                    match counts with
                                    | ValueSome cs ->
                                        let slot = ruleIndexOffset + indexed.Index
                                        cs[slot] <- cs[slot] + 1L
                                    | ValueNone -> ()
                            | _ ->
                                match choose curves fns rule.Body binds &iters &rng with
                                | Some succ ->
                                    emit curves fns emitSym ensureRoom succ binds &iters &rng
                                    fired <- true
                                    anyChanged <- true

                                    match counts with
                                    | ValueSome cs ->
                                        let slot = ruleIndexOffset + indexed.Index
                                        cs[slot] <- cs[slot] + 1L
                                    | ValueNone -> ()
                                | None -> ()
                    with Eval.EvalError(code, msg) ->
                        let modText = format [| m |]

                        raise (
                            RewriteError(
                                Diagnostic.error
                                    code
                                    (Some rule.Pos)
                                    $"%s{msg} in the rule at line %s{string rule.Pos.Line}, %s{what} `%s{modText}`"
                            )
                        )

                    r <- r + 1

                if not fired then
                    addSym m

    struct (out.ToArray(), rng, anyChanged, hasQueryOut)

/// O(N) iterative pre-pass dead mask for `%` cuts in backward passes (`v1.0-P1` §7.2).
/// Returns `null` when `str` contains no `Cut`. Otherwise marks each `Cut` and every
/// doomed symbol up to (not including) the closing `Pop` of its enclosing branch (or
/// end of `str`), including nested `[ ... ]` subtrees.
let private computeBackwardDeadMask (str: LString) : bool[] =
    let mutable firstCut = -1
    let mutable k = 0

    while firstCut < 0 && k < str.Length do
        if str[k] = Cut then
            firstCut <- k

        k <- k + 1

    if firstCut < 0 then
        null
    else
        let isDead = Array.zeroCreate<bool> str.Length
        let mutable i = firstCut

        while i < str.Length do
            if str[i] = Cut then
                isDead[i] <- true
                let mutable j = i + 1
                let mutable nested = 0
                let mutable cutting = true

                while cutting && j < str.Length do
                    match str[j] with
                    | Push ->
                        isDead[j] <- true
                        nested <- nested + 1
                        j <- j + 1
                    | Pop ->
                        if nested = 0 then
                            cutting <- false
                        else
                            isDead[j] <- true
                            nested <- nested - 1
                            j <- j + 1
                    | Cut
                    | Mod _ ->
                        isDead[j] <- true
                        j <- j + 1

                i <- j
            else
                i <- i + 1

        isDead

/// One right-to-left rewriting pass over `str` (`v1.0-P1` §7.2–§7.3).
/// Computes the `%`-cut pre-pass dead mask, emits rewritten successors in reverse
/// onto `revOut` + incremental `revOutPartner` (for O(1) `>>` new right context),
/// maintains the O(N) arena-linked `childStack` when `plan.UsesForChildren = true`,
/// and reverses `revOut` once in O(N) at pass end.
let private rewriteBackward
    (curves: CurveDef[])
    (fns: CFn[])
    (plan: GroupPlan)
    (context: ContextFilter)
    (ruleIndexOffset: int)
    (trackQueries: bool)
    (counts: int64[] voption)
    (maxModules: int option)
    (stage: string)
    (what: string)
    (rng: Rng)
    (str: LString)
    =
    checkLimit maxModules 0 stage

    let isDead = computeBackwardDeadMask str
    let mutable anyChanged = not (isNull isDead)

    let subject =
        { Str = str
          Partner = if plan.Index.HasContext then matchBrackets str else [||]
          Context = context }

    let cap = initialOutCapacity str.Length maxModules
    let revOut = ResizeArray<Sym>(cap)
    let revOutPartner = if plan.HasNewRight then ResizeArray<int>(cap) else null
    let closeStack = if plan.HasNewRight then Stack<int>() else null

    let usesChildren = plan.UsesForChildren
    let arena = if usesChildren then ResizeArray<struct (Sym * int)>() else null
    let childStack = if usesChildren then Stack<struct (int * int)>() else null

    if usesChildren then
        childStack.Push(struct (-1, -1))

    let visitCap =
        match maxModules with
        | Some limit -> max 1_000_000L (10L * int64 limit)
        | None -> -1L

    let visitBudget: Eval.ChildVisitBudget = { Cap = visitCap; Visits = 0L }
    let ruleBuf = ResizeArray<Sym>()

    let ensureRevRoom () =
        match maxModules with
        | Some limit when revOut.Count >= limit ->
            raise (
                RewriteError(
                    Diagnostic.error
                        Codes.ModuleLimitExceeded
                        None
                        $"module limit of %s{string limit} exceeded during %s{stage}"
                )
            )
        | _ -> ()

    let ensureRuleBufRoom () =
        match maxModules with
        | Some limit when ruleBuf.Count >= limit - revOut.Count ->
            raise (
                RewriteError(
                    Diagnostic.error
                        Codes.ModuleLimitExceeded
                        None
                        $"module limit of %s{string limit} exceeded during %s{stage}"
                )
            )
        | _ -> ()

    let getRuleBufCount () = ruleBuf.Count
    let truncateRuleBuf n = ruleBuf.RemoveRange(n, ruleBuf.Count - n)

    let mutable hasQueryOut = false

    let pushRevSym sym =
        if trackQueries then
            match sym with
            | Mod(name, _) when isQueryName name -> hasQueryOut <- true
            | _ -> ()

        let idx = revOut.Count
        revOut.Add sym

        if plan.HasNewRight then
            match sym with
            | Pop ->
                closeStack.Push idx
                revOutPartner.Add -1
            | Push ->
                let j = closeStack.Pop()
                revOutPartner[j] <- idx
                revOutPartner.Add j
            | Cut
            | Mod _ -> revOutPartner.Add -1

    let feedChildEvent sym =
        match sym with
        | Pop -> childStack.Push(struct (-1, -1))
        | Push ->
            let struct (bHead, bTail) = childStack.Pop()

            if bHead <> -1 then
                let struct (pHead, pTail) = childStack.Pop()
                let struct (tailSym, _) = arena[bTail]
                arena[bTail] <- struct (tailSym, pHead)
                let newTail = if pTail = -1 then bTail else pTail
                childStack.Push(struct (bHead, newTail))
        | Cut ->
            if not (ContextFilter.skipsCut context) then
                let idx = arena.Count
                arena.Add(struct (Cut, -1))
                childStack.Pop() |> ignore
                childStack.Push(struct (idx, idx))
        | Mod(name, _) ->
            if not (ContextFilter.skipsModule context name) then
                let idx = arena.Count
                arena.Add(struct (sym, -1))
                childStack.Pop() |> ignore
                childStack.Push(struct (idx, idx))

    let commitRevSym sym =
        pushRevSym sym

        if usesChildren then
            feedChildEvent sym

    let commitRuleBuf () =
        for k = ruleBuf.Count - 1 downto 0 do
            commitRevSym ruleBuf[k]

        ruleBuf.Clear()

    let mutable rng = rng

    for i = str.Length - 1 downto 0 do
        if isNull isDead || not isDead[i] then
            match str[i] with
            | Push
            | Pop as b ->
                ensureRevRoom ()
                commitRevSym b
            | Cut -> ()
            | Mod(name, args) as m ->
                match plan.Index.Rules.TryGetValue(struct (name, args.Length)) with
                | false, _ ->
                    ensureRevRoom ()
                    commitRevSym m
                | true, rules ->
                    let mutable fired = false
                    let mutable r = 0

                    while not fired && r < rules.Length do
                        let indexed = rules[r]
                        let rule = indexed.Rule
                        let binds = Array.zeroCreate rule.FrameSlots

                        try
                            if
                                Eval.matchFormal rule.Pred name args binds
                                && matchLeft subject rule.Left i binds
                                && (if rule.Right.IsEmpty then
                                        true
                                    elif rule.RightKind = Ast.NewContext then
                                        matchNewRight revOut revOutPartner context rule.Right binds
                                    else
                                        matchRight subject rule.Right i binds)
                            then
                                let mutable iters = 0

                                match rule.Body with
                                | Block stmts ->
                                    ruleBuf.Clear()

                                    let childrenHead =
                                        if usesChildren then
                                            let struct (h, _) = childStack.Peek()
                                            h
                                        else
                                            -1

                                    let blockFired =
                                        Eval.execRuleBlockWithChildren
                                            curves
                                            fns
                                            binds
                                            &iters
                                            &rng
                                            ruleBuf.Add
                                            ensureRuleBufRoom
                                            getRuleBufCount
                                            truncateRuleBuf
                                            arena
                                            childrenHead
                                            visitBudget
                                            stmts

                                    if blockFired then
                                        commitRuleBuf ()
                                        fired <- true
                                        anyChanged <- true

                                        match counts with
                                        | ValueSome cs ->
                                            let slot = ruleIndexOffset + indexed.Index
                                            cs[slot] <- cs[slot] + 1L
                                        | ValueNone -> ()
                                | _ ->
                                    match choose curves fns rule.Body binds &iters &rng with
                                    | Some succ ->
                                        ruleBuf.Clear()
                                        emit curves fns ruleBuf.Add ensureRuleBufRoom succ binds &iters &rng
                                        commitRuleBuf ()
                                        fired <- true
                                        anyChanged <- true

                                        match counts with
                                        | ValueSome cs ->
                                            let slot = ruleIndexOffset + indexed.Index
                                            cs[slot] <- cs[slot] + 1L
                                        | ValueNone -> ()
                                    | None -> ()
                        with Eval.EvalError(code, msg) ->
                            let modText = format [| m |]

                            raise (
                                RewriteError(
                                    Diagnostic.error
                                        code
                                        (Some rule.Pos)
                                        $"%s{msg} in the rule at line %s{string rule.Pos.Line}, %s{what} `%s{modText}`"
                                )
                            )

                        r <- r + 1

                    if not fired then
                        ensureRevRoom ()
                        commitRevSym m

    let result = Array.zeroCreate<Sym> revOut.Count
    let last = revOut.Count - 1

    for k = 0 to last do
        result[k] <- revOut[last - k]

    struct (result, rng, anyChanged, hasQueryOut)

type private ScheduleState =
    { mutable Str: LString
      mutable Rng: Rng
      mutable Passes: int64
      mutable AnyChanged: bool }

/// Shared derivation loop driving both `deriveStepsWith` and `deriveWithTrace`.
let private deriveCore
    (limits: Limits)
    (model: Model)
    (counts: int64[] voption)
    (onStep: (LString -> unit) voption)
    : Result<LString * bool, Diagnostic list> =
    let interpIndex =
        if model.HasQueries && not model.Interpretations.IsEmpty then
            Some(buildIndex model.Interpretations)
        else
            None

    let mutable kctxOpt: Turtle.KinematicContext voption = ValueNone

    let getKctx () =
        match kctxOpt with
        | ValueSome c -> c
        | ValueNone ->
            match Turtle.initKinematics model.Settings with
            | Ok c ->
                kctxOpt <- ValueSome c
                c
            | Error d -> raise (RewriteError d)

    let mutable rng = Rng.create model.Settings.Seed
    let mutable current = model.Axiom
    let mutable fixedPointReached = false

    try
        checkLimit limits.MaxModules current.Length "the axiom"

        if model.HasQueries && hasQuery current then
            current <-
                populateQueries
                    (getKctx ())
                    model.Curves
                    model.Functions
                    interpIndex
                    model.Context
                    limits.MaxModules
                    "query pass (the axiom)"
                    current

        match model.Schedule with
        | None ->
            let index = buildIndex model.Productions

            match onStep with
            | ValueSome record -> record current
            | ValueNone -> ()

            for step in 1 .. model.Settings.Derivations do
                let stage = $"derivation step %s{string step}"

                let struct (rewritten, rng', anyChanged, hasQueryOut) =
                    rewriteForward
                        model.Curves
                        model.Functions
                        index
                        model.Context
                        0
                        false
                        true
                        model.HasQueries
                        counts
                        limits.MaxModules
                        stage
                        $"rewriting (%s{stage})"
                        rng
                        current

                let next =
                    if model.HasQueries && anyChanged && hasQueryOut then
                        populateQueries
                            (getKctx ())
                            model.Curves
                            model.Functions
                            interpIndex
                            model.Context
                            limits.MaxModules
                            $"query pass (%s{stage})"
                            rewritten
                    else
                        rewritten

                if step = model.Settings.Derivations && counts.IsSome then
                    fixedPointReached <- not anyChanged || lstringEqual current next

                rng <- rng'
                current <- next

                match onStep with
                | ValueSome record -> record current
                | ValueNone -> ()

            Ok(current, fixedPointReached)
        | Some sched ->
            let groupPlans = model.Groups |> Array.map buildGroupPlan

            let runSteps (phaseLabel: string) (countFirings: bool) (steps: CScheduleStep[]) (state: ScheduleState) =
                let rec go (xs: CScheduleStep[]) =
                    for s in xs do
                        match s with
                        | SRun gIdx ->
                            state.Passes <- state.Passes + 1L

                            match limits.MaxPasses with
                            | Some maxP when state.Passes > int64 maxP ->
                                raise (
                                    RewriteError(
                                        Diagnostic.error
                                            Codes.EvalLimitExceeded
                                            None
                                            $"pass limit of %s{string maxP} exceeded in %s{phaseLabel} (group `%s{model.Groups[gIdx].Name}`)"
                                    )
                                )
                            | _ -> ()

                            let g = model.Groups[gIdx]
                            let plan = groupPlans[gIdx]
                            let stage = $"%s{phaseLabel}, group `%s{g.Name}`"
                            let what = $"rewriting (%s{stage})"
                            let passCounts = if countFirings then counts else ValueNone

                            let struct (rewritten, rng', passChanged, hasQueryOut) =
                                match g.Dir with
                                | Ast.Forward ->
                                    rewriteForward
                                        model.Curves
                                        model.Functions
                                        plan.Index
                                        g.Context
                                        g.RuleIndexOffset
                                        plan.HasNewLeft
                                        true
                                        model.HasQueries
                                        passCounts
                                        limits.MaxModules
                                        stage
                                        what
                                        state.Rng
                                        state.Str
                                | Ast.Backward ->
                                    rewriteBackward
                                        model.Curves
                                        model.Functions
                                        plan
                                        g.Context
                                        g.RuleIndexOffset
                                        model.HasQueries
                                        passCounts
                                        limits.MaxModules
                                        stage
                                        what
                                        state.Rng
                                        state.Str

                            let nextStr =
                                if model.HasQueries && passChanged && hasQueryOut then
                                    populateQueries
                                        (getKctx ())
                                        model.Curves
                                        model.Functions
                                        interpIndex
                                        model.Context
                                        limits.MaxModules
                                        $"query pass (%s{stage})"
                                        rewritten
                                else
                                    rewritten

                            if passChanged then
                                state.AnyChanged <- true

                            state.Str <- nextStr
                            state.Rng <- rng'
                        | SRepeat(n, body) ->
                            for _ = 1 to n do
                                go body

                go steps

            let baseState: ScheduleState =
                { Str = current
                  Rng = rng
                  Passes = 0L
                  AnyChanged = false }

            // Stage 0: run `init` steps -> (base_0, rng_0, passCount_0).
            if sched.Init.Length > 0 then
                runSteps "init" true sched.Init baseState

            // Non-destructive `finalize` on a snapshot of `(base_k, rng_k, passCount_k)`.
            let displayFor (stepIdx: int) (countFinalize: bool) : LString =
                if sched.Finalize.Length = 0 then
                    baseState.Str
                else
                    let snapState: ScheduleState =
                        { Str = baseState.Str
                          Rng = baseState.Rng
                          Passes = baseState.Passes
                          AnyChanged = false }

                    runSteps $"finalize (step %s{string stepIdx})" countFinalize sched.Finalize snapState
                    snapState.Str

            if model.Settings.Derivations = 0 then
                let displayed0 = displayFor 0 counts.IsSome

                match onStep with
                | ValueSome record -> record displayed0
                | ValueNone -> ()

                Ok(displayed0, false)
            elif sched.RepeatDerivations.Length = 0 && onStep.IsNone then
                // O(1) short-circuit when `repeat derivations` pruned empty (e.g. `repeat 0`),
                // preventing CPU spin when `derivations = Int32.MaxValue` while `Passes = 0`.
                let displayed = displayFor model.Settings.Derivations counts.IsSome
                Ok(displayed, counts.IsSome)
            else
                match onStep with
                | ValueSome record -> record (displayFor 0 false)
                | ValueNone -> ()

                let mutable finalResult = baseState.Str

                for cycle in 1 .. model.Settings.Derivations do
                    let isLast = cycle = model.Settings.Derivations
                    let prevBase = if isLast && counts.IsSome then baseState.Str else null
                    baseState.AnyChanged <- false

                    if sched.RepeatDerivations.Length > 0 then
                        runSteps $"derivation step %s{string cycle}" true sched.RepeatDerivations baseState

                    if isLast then
                        if counts.IsSome then
                            fixedPointReached <- not baseState.AnyChanged || lstringEqual prevBase baseState.Str

                        let displayed = displayFor cycle counts.IsSome
                        finalResult <- displayed

                        match onStep with
                        | ValueSome record -> record displayed
                        | ValueNone -> ()
                    else
                        match onStep with
                        | ValueSome record -> record (displayFor cycle false)
                        | ValueNone -> ()

                Ok(finalResult, fixedPointReached)
    with RewriteError d ->
        Error [ d ]

/// All derivation steps under `limits`: the axiom, then each derived string (n + 1 strings).
let deriveStepsWith (limits: Limits) (model: Model) : Result<LString list, Diagnostic list> =
    let steps = ResizeArray<LString>()

    deriveCore limits model ValueNone (ValueSome steps.Add)
    |> Result.map (fun _ -> List.ofSeq steps)

/// All derivation steps: the axiom, then each derived string (n + 1 strings).
let deriveSteps (model: Model) : Result<LString list, Diagnostic list> = deriveStepsWith Limits.defaults model

/// The derived string and telemetry trace after `derivations` steps under `limits`,
/// without retaining intermediate strings.
let deriveWithTrace (limits: Limits) (model: Model) : Result<LString * DerivationTrace, Diagnostic list> =
    let totalProds =
        match model.Schedule with
        | None -> model.Productions.Length
        | Some _ -> model.Groups |> Array.sumBy (fun g -> g.Rules.Length)

    let counts = Array.zeroCreate<int64> totalProds

    deriveCore limits model (ValueSome counts) ValueNone
    |> Result.map (fun (current, fixedPointReached) ->
        let ruleFirings =
            match model.Schedule with
            | None ->
                model.Productions
                |> List.mapi (fun i r ->
                    { Line = r.Pos.Line
                      Predecessor = r.Pred.Name
                      Arity = r.Pred.LogicalArity
                      Count = counts[i] })
            | Some _ ->
                [ for g in model.Groups do
                      let mutable i = 0

                      for r in g.Rules do
                          yield
                              { Line = r.Pos.Line
                                Predecessor = r.Pred.Name
                                Arity = r.Pred.LogicalArity
                                Count = counts[g.RuleIndexOffset + i] }

                          i <- i + 1 ]

        let trace =
            { Steps = model.Settings.Derivations
              Time = None
              FixedPointReached = fixedPointReached
              TotalRuleFirings = Array.sum counts
              RuleFirings = ruleFirings }

        current, trace)

/// The derived string after `derivations` steps under `limits`, without retaining intermediate strings.
let deriveWith (limits: Limits) (model: Model) : Result<LString, Diagnostic list> =
    deriveWithTrace limits model |> Result.map fst

/// The derived string after `derivations` steps.
let derive (model: Model) : Result<LString, Diagnostic list> = deriveWith Limits.defaults model

/// Applies the interpretation (`as`) rules once under `limits`, producing the drawing
/// string. The derived string is left untouched (§4.6).
let interpretWith (limits: Limits) (model: Model) (derived: LString) : Result<LString, Diagnostic list> =
    try
        if model.Interpretations.IsEmpty then
            checkLimit limits.MaxModules derived.Length "interpretation"
            Ok derived
        else
            let index = buildIndex model.Interpretations
            // Interpretation rules have no weights, so the generator is never used.
            let struct (drawing, _, _, _) =
                rewriteForward
                    model.Curves
                    model.Functions
                    index
                    model.Context
                    0
                    false
                    false
                    false
                    ValueNone
                    limits.MaxModules
                    "interpretation"
                    "interpreting"
                    (Rng.create 0L)
                    derived

            Ok drawing
    with RewriteError d ->
        Error [ d ]

/// Applies the interpretation (`as`) rules once, producing the drawing
/// string. The derived string is left untouched (§4.6).
let interpret (model: Model) (derived: LString) : Result<LString, Diagnostic list> =
    interpretWith Limits.defaults model derived
