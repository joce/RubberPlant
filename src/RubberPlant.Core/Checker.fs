/// Static checks (`language.md` Appendix A.3, `v1.0-P1` §4) and compilation of
/// the AST into the checked model. Reports every error it finds, not just the first.
module RubberPlant.Checker

open System.Collections.Generic
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Spline
open RubberPlant.LString
open RubberPlant.Geometry

/// Maximum flattened `float` slots per `record`, `module`, or `fn` parameter list (`v1.0-P1` §4.3).
[<Literal>]
let MaxFlatSlots = 128

/// Maximum flattened `float` slots per rule or `fn` execution frame (`v1.0-P1` §4.3).
[<Literal>]
let MaxFrameSlots = 1024

/// Names the turtle predefines (§4.2). Symbols like `+` can't be identifiers anyway.
let turtleNames =
    [ "F"
      "f"
      "G"
      "StartGC"
      "EndGC"
      "ContourCircle"
      "ContourFlat"
      "ContourCup"
      "ContourV"
      "ScaleContour"
      "ContourSides"
      "Contour"
      "ContourBlend" ]

let private turtleNameSet = set turtleNames

let private isInvalidIncludeName (name: string) =
    Builtins.isBuiltin name
    || turtleModuleNames.Contains name
    || queryModuleNames.Contains name
    || turtleNameSet.Contains name
    || (SettingKey.tryParse name).IsSome

let private lineOf (p: Pos option) =
    match p with
    | Some p -> $"line %s{string p.Line}"
    | None -> "predefined by the turtle"

let inline private addSlotsCapped (cap: int) (acc: int) (delta: int) : int option =
    if delta < 0 || acc > cap - delta then None else Some(acc + delta)

// Collecting names ------------------------------------------------------------

let rec private actualModules (s: ActualString) : ActualModule seq =
    seq {
        for e in s do
            match e with
            | Module m -> yield m
            | Branch b -> yield! actualModules b
            | ActualElem.Cut -> ()
    }

let rec private stmtActualStrings (stmts: Stmt list) : ActualString list =
    stmts
    |> List.collect (function
        | ProduceStmt(elems, _) -> [ elems ]
        | ProduceBranchStmt(body, _) -> stmtActualStrings body
        | IfStmt(branches, elseBranch, _) ->
            (branches |> List.collect (fun (_, b, _) -> stmtActualStrings b))
            @ (elseBranch |> Option.map stmtActualStrings |> Option.defaultValue [])
        | ForStmt(_, _, _, _, body, _) -> stmtActualStrings body
        | ForChildrenStmt(arms, _) -> arms |> List.collect (fun a -> stmtActualStrings a.Body)
        | LocalLet _
        | AssignStmt _
        | ReturnStmt _
        | BreakStmt _
        | ContinueStmt _ -> [])

let rec private rightModules (r: RightElem list) : FormalModule seq =
    seq {
        for e in r do
            match e with
            | RModule m -> yield m
            | RAny -> ()
            | RBranch b -> yield! rightModules b
    }

let private headModules (h: Head) : FormalModule seq =
    seq {
        for e in h.Left do
            match e with
            | LModule m -> yield m
            | LAny -> ()

        yield h.Pred
        yield! rightModules h.Right
    }

let private successors (r: Rule) : ActualString list =
    match r with
    | Production(_, ProdSimple s, _)
    | Interpretation(_, InterpSimple s, _) -> [ s ]
    | Production(_, ProdBlock stmts, _)
    | Interpretation(_, InterpBlock stmts, _) -> stmtActualStrings stmts
    | Production(_, ProdGuarded(bs, e), _)
    | Interpretation(_, InterpGuarded(bs, e), _) -> (bs |> List.map _.Successor) @ Option.toList e
    | Production(_, ProdWeighted(bs, e), _) -> (bs |> List.map _.Successor) @ Option.toList e

let rec private stmtChildModules (stmts: Stmt list) : FormalModule seq =
    seq {
        for st in stmts do
            match st with
            | ForChildrenStmt(arms, _) ->
                for a in arms do
                    match a.Pattern with
                    | ChildModule fm -> yield fm
                    | ChildAny _ -> ()

                    yield! stmtChildModules a.Body
            | ProduceBranchStmt(body, _)
            | ForStmt(_, _, _, _, body, _) -> yield! stmtChildModules body
            | IfStmt(branches, elseBranch, _) ->
                for _, b, _ in branches do
                    yield! stmtChildModules b

                match elseBranch with
                | Some eb -> yield! stmtChildModules eb
                | None -> ()
            | LocalLet _
            | AssignStmt _
            | ProduceStmt _
            | ReturnStmt _
            | BreakStmt _
            | ContinueStmt _ -> ()
    }

let private ruleChildModules (r: Rule) : FormalModule seq =
    match r with
    | Production(_, ProdBlock stmts, _)
    | Interpretation(_, InterpBlock stmts, _) -> stmtChildModules stmts
    | _ -> Seq.empty

/// Every name used as a module, with the position of its first use
/// (`None` for names predefined by the turtle).
let private collectModules (file: File) : Dictionary<string, Pos option> =
    let modules = Dictionary<string, Pos option>()

    for n in turtleNames do
        modules[n] <- None

    let add name pos =
        if not (modules.ContainsKey name) then
            modules[name] <- Some pos

    let addRuleModules (r: Rule) =
        for m in headModules (Rule.head r) do
            add m.Name m.Pos

        for m in ruleChildModules r do
            add m.Name m.Pos

        for s in successors r do
            for m in actualModules s do
                add m.Name m.Pos

    for item in file do
        match item with
        | Axiom(a, _) ->
            for m in actualModules a do
                add m.Name m.Pos
        | Ignore(names, _)
        | Consider(names, _) ->
            for n, p in names do
                add n p
        | RuleItem r -> addRuleModules r
        | Group g ->
            match g.Filter with
            | Some(GroupIgnore(names, _))
            | Some(GroupConsider(names, _)) ->
                for n, p in names do
                    add n p
            | None -> ()

            for r in g.Rules do
                addRuleModules r
        | Include(name, namePos, _, _) ->
            if not (Builtins.isBuiltin name) then
                add name namePos
        | ModuleDeclItem decl ->
            if
                not (Builtins.isBuiltin decl.Name)
                && not (turtleNameSet.Contains decl.Name)
                && not (turtleModuleNames.Contains decl.Name)
                && not (queryModuleNames.Contains decl.Name)
            then
                add decl.Name decl.NamePos
        | TimedRuleItem r ->
            add r.Name r.NamePos

            for m in actualModules r.Successor do
                add m.Name m.Pos
        | Settings _
        | Let _
        | Fn _
        | Record _
        | Curve _
        | Contour _
        | Schedule _ -> ()

    modules

/// Names a module name could be confused with: anything that looks like an identifier.
let private isIdentLike (name: string) = Unicode.startsName name

// Checking --------------------------------------------------------------------

type private Context =
    { Modules: Dictionary<string, Pos option>
      /// All `let`s in the file, with their position (for "used before definition").
      AllDefines: Dictionary<string, Pos>
      /// All `fn`s in the file, with their name position (for forward/bare-value checks).
      AllFns: Dictionary<string, Pos>
      /// All `record`s in the file, with their name position (for forward/recursive checks).
      AllRecords: Dictionary<string, Pos>
      /// All `module` declarations in the file, with their name position.
      AllModuleDecls: Dictionary<string, Pos>
      /// All `curve` declarations in the file, with their name position.
      AllCurves: Dictionary<string, Pos>
      /// All `contour` declarations in the file, with their name position.
      AllContours: Dictionary<string, Pos>
      /// All `group` declarations in the file, with their name position.
      AllGroups: Dictionary<string, Pos>
      /// All `include` surface names in the file, with their name position.
      AllIncludes: Dictionary<string, Pos>
      Diags: ResizeArray<Diagnostic>
      mutable ErrorCount: int }

    member c.Error code pos msg =
        c.ErrorCount <- c.ErrorCount + 1
        c.Diags.Add(Diagnostic.error code (Some pos) msg)

    member c.Warn code pos msg =
        c.Diags.Add(Diagnostic.warning code (Some pos) msg)

type private LocalBinding =
    { SlotOffset: int
      SlotCount: int
      Type: RType
      IsMut: bool
      Kind: string }

type private BlockKind =
    | FnBlockKind
    | ProdBlockKind
    | InterpBlockKind

/// Static type & prelude environment visible at the current source point.
type private CheckEnv =
    { Records: ResizeArray<RecordSchema>
      RecordsByName: Map<string, RecordSchema>
      ModuleSchemas: Map<string, ModuleSchema>
      Defines: Map<string, RType * float[]>
      FnEnv: Map<string, int>
      FnBuf: CFn[]
      CurveEnv: Map<string, int>
      CurveBuf: CurveDef[]
      ContourEnv: Map<string, CustomContourData> }

let private slotCountOf (records: ResizeArray<RecordSchema>) (ty: RType) : int =
    match ty with
    | TFloat -> 1
    | TVec3 -> 3
    | TRecord id -> records[id].SlotCount

let private typeNameOf (records: ResizeArray<RecordSchema>) (ty: RType) : string =
    match ty with
    | TFloat -> "float"
    | TVec3 -> "Vec3"
    | TRecord id -> records[id].Name

let private zeroExprOf (records: ResizeArray<RecordSchema>) (ty: RType) : CExpr =
    match ty with
    | TFloat -> CNum 0.0
    | TVec3 -> CConst [| 0.0; 0.0; 0.0 |]
    | TRecord id -> CConst(Array.zeroCreate records[id].SlotCount)

let rec private exprHasInvalidRef (fnValid: ResizeArray<bool>) (curveValid: ResizeArray<bool>) (e: CExpr) : bool =
    match e with
    | CNum _
    | CConst _
    | CParam _
    | CSlice _ -> false
    | CFieldOf(target, _, _, _)
    | CVec3Neg target
    | CVec3Length target
    | CVec3Normalize target
    | CNeg target
    | CNot target -> exprHasInvalidRef fnValid curveValid target
    | CCurveCall(curveIdx, target) ->
        not curveValid[curveIdx] || exprHasInvalidRef fnValid curveValid target
    | CVec3Bin(_, a, b)
    | CVec3Scale(_, a, b)
    | CVec3Div(a, b)
    | CVec3Dot(a, b)
    | CVec3Cross(a, b)
    | CRand(a, b)
    | CRandn(a, b)
    | CBin(_, a, b) -> exprHasInvalidRef fnValid curveValid a || exprHasInvalidRef fnValid curveValid b
    | CVec3(a, b, c)
    | CVec3RotateAxis(a, b, c)
    | CVec3Lerp(a, b, c) ->
        exprHasInvalidRef fnValid curveValid a
        || exprHasInvalidRef fnValid curveValid b
        || exprHasInvalidRef fnValid curveValid c
    | CRecordLit(_, inits) -> inits |> Array.exists (fun (_, _, ex) -> exprHasInvalidRef fnValid curveValid ex)
    | CRecordWith(baseExpr, _, updates) ->
        exprHasInvalidRef fnValid curveValid baseExpr
        || (updates |> Array.exists (fun (_, _, ex) -> exprHasInvalidRef fnValid curveValid ex))
    | CIfExpr(branches, elseBranch, _) ->
        (branches
         |> Array.exists (fun (c, b) ->
             exprHasInvalidRef fnValid curveValid c || exprHasInvalidRef fnValid curveValid b))
        || exprHasInvalidRef fnValid curveValid elseBranch
    | CCall(_, args) -> args |> Array.exists (exprHasInvalidRef fnValid curveValid)
    | CUserCall(fnIdx, _, args) ->
        not fnValid[fnIdx] || (args |> Array.exists (exprHasInvalidRef fnValid curveValid))

let rec private stmtsHaveInvalidRef (fnValid: ResizeArray<bool>) (curveValid: ResizeArray<bool>) (stmts: CStmt[]) : bool =
    stmts
    |> Array.exists (function
        | CSLocalInit(_, _, ex)
        | CSAssign(_, _, _, ex)
        | CSReturn ex -> exprHasInvalidRef fnValid curveValid ex
        | CSIf(branches, elseBranch) ->
            (branches
             |> Array.exists (fun (c, b) ->
                 exprHasInvalidRef fnValid curveValid c || stmtsHaveInvalidRef fnValid curveValid b))
            || (elseBranch |> Option.exists (stmtsHaveInvalidRef fnValid curveValid))
        | CSFor(_, s, e, body) ->
            exprHasInvalidRef fnValid curveValid s
            || exprHasInvalidRef fnValid curveValid e
            || stmtsHaveInvalidRef fnValid curveValid body
        | CSProduce succ ->
            succ
            |> Array.exists (function
                | TMod(_, args) -> args |> Array.exists (exprHasInvalidRef fnValid curveValid)
                | TPush
                | TPop
                | TCut -> false)
        | CSProduceBranch body -> stmtsHaveInvalidRef fnValid curveValid body
        | CSForChildren arms -> arms |> Array.exists (fun a -> stmtsHaveInvalidRef fnValid curveValid a.Body)
        | CSBreak
        | CSContinue -> false)

let rec private exprPos (fallback: Pos) (e: Expr) : Pos =
    match e with
    | Num _ -> fallback
    | Ident(_, p)
    | Call(_, _, p)
    | FieldAccess(_, _, p)
    | RecordLit(_, _, _, p)
    | RecordWith(_, _, p)
    | IfExpr(_, _, p) -> p
    | Neg x
    | Not x -> exprPos fallback x
    | Binary(_, a, b) ->
        let pa = exprPos fallback a
        if pa <> fallback then pa else exprPos fallback b

let private resolveTypeRef
    (ctx: Context)
    (recordsByName: Map<string, RecordSchema>)
    (currentRecord: string option)
    (ty: TypeRef)
    : RType option =
    match ty with
    | TyFloat -> Some TFloat
    | TyVec3 -> Some TVec3
    | TyNamed(name, pos) ->
        match recordsByName.TryFind name with
        | Some schema -> Some(TRecord schema.Id)
        | None ->
            match currentRecord with
            | Some cur when cur = name ->
                ctx.Error Codes.UsedBeforeDefinition pos $"record `%s{name}` cannot reference itself recursively"
            | _ ->
                match ctx.AllRecords.TryGetValue name with
                | true, defPos ->
                    ctx.Error
                        Codes.UsedBeforeDefinition
                        pos
                        $"record `%s{name}` is used before its definition (line %s{string defPos.Line})"
                | false, _ -> ctx.Error Codes.UnknownType pos $"unknown type `%s{name}`"

            None

let private checkLocalNamespaceClash (ctx: Context) (role: string) (name: string) (pos: Pos) =
    match ctx.Modules.TryGetValue name with
    | true, mp ->
        ctx.Error
            Codes.NamespaceClash
            pos
            $"`%s{name}` is used as a module (%s{lineOf mp}) and as a %s{role} (line %s{string pos.Line})"
    | _ ->
        if ctx.AllDefines.ContainsKey name then
            ctx.Error
                Codes.NamespaceClash
                pos
                $"`%s{name}` is used as a `let` (line %s{string (ctx.AllDefines[name].Line)}) and as a %s{role} (line %s{string pos.Line})"
        elif ctx.AllFns.ContainsKey name then
            ctx.Error
                Codes.NamespaceClash
                pos
                $"`%s{name}` is used as a `fn` (line %s{string (ctx.AllFns[name].Line)}) and as a %s{role} (line %s{string pos.Line})"
        elif ctx.AllRecords.ContainsKey name then
            ctx.Error
                Codes.NamespaceClash
                pos
                $"`%s{name}` is used as a `record` (line %s{string (ctx.AllRecords[name].Line)}) and as a %s{role} (line %s{string pos.Line})"
        elif ctx.AllCurves.ContainsKey name then
            ctx.Error
                Codes.NamespaceClash
                pos
                $"`%s{name}` is used as a `curve` (line %s{string (ctx.AllCurves[name].Line)}) and as a %s{role} (line %s{string pos.Line})"
        elif ctx.AllContours.ContainsKey name then
            ctx.Error
                Codes.NamespaceClash
                pos
                $"`%s{name}` is used as a `contour` (line %s{string (ctx.AllContours[name].Line)}) and as a %s{role} (line %s{string pos.Line})"
        elif ctx.AllGroups.ContainsKey name then
            ctx.Error
                Codes.NamespaceClash
                pos
                $"`%s{name}` is used as a `group` (line %s{string (ctx.AllGroups[name].Line)}) and as a %s{role} (line %s{string pos.Line})"
        elif Builtins.isBuiltin name then
            ctx.Error Codes.NamespaceClash pos $"`%s{name}` is a built-in function and can't be a %s{role}"

/// Type-checks and lowers an expression into `(CExpr, RType)`.
let rec private resolveExpr
    (ctx: Context)
    (env: CheckEnv)
    (currentFn: string option)
    (allowRand: bool)
    (locals: Map<string, LocalBinding>)
    (sitePos: Pos)
    (e: Expr)
    : CExpr * RType =
    let recur = resolveExpr ctx env currentFn allowRand locals sitePos
    let tyName ty = typeNameOf env.Records ty

    match e with
    | Num v -> CNum v, TFloat
    | Ident(name, pos) ->
        match locals.TryFind name, env.Defines.TryFind name with
        | Some b, _ ->
            if b.Type = TFloat then
                CParam b.SlotOffset, TFloat
            else
                CSlice(b.SlotOffset, b.SlotCount), b.Type
        | None, Some(ty, vals) ->
            if ty = TFloat then
                CNum vals[0], TFloat
            else
                CConst vals, ty
        | None, None ->
            if ctx.AllDefines.ContainsKey name then
                ctx.Error
                    Codes.LetUsedBeforeDefinition
                    pos
                    $"`%s{name}` is used before its definition (line %s{string (ctx.AllDefines[name].Line)})"
            elif ctx.AllFns.ContainsKey name then
                ctx.Error Codes.NotAValue pos $"`%s{name}` is a function; call it with arguments, e.g. `%s{name}(...)`"
            elif ctx.AllRecords.ContainsKey name then
                ctx.Error
                    Codes.NotAValue
                    pos
                    $"`%s{name}` is a record type, not a value; construct it with `%s{name} {{ ... }}`"
            elif ctx.AllCurves.ContainsKey name then
                ctx.Error
                    Codes.NotAValue
                    pos
                    $"`%s{name}` is a curve; call it with one argument, e.g. `%s{name}(x)`"
            elif ctx.AllContours.ContainsKey name then
                ctx.Error
                    Codes.NotAValue
                    pos
                    $"`%s{name}` is a contour, not a value; pass it to `Contour(%s{name})` or `ContourBlend(...)`"
            elif ctx.AllGroups.ContainsKey name then
                ctx.Error Codes.NotAValue pos $"`%s{name}` is a group, not a value"
            elif ctx.Modules.ContainsKey name then
                ctx.Error Codes.NotAValue pos $"`%s{name}` is a module, not a value"
            elif Builtins.isBuiltin name then
                ctx.Error Codes.NotAValue pos $"`%s{name}` is a function; call it with arguments, e.g. `%s{name}(x)`"
            else
                ctx.Error Codes.UnknownName pos $"unknown name `%s{name}`"

            CNum 0.0, TFloat
    | Neg inner ->
        let ce, ty = recur inner

        match ty with
        | TFloat -> CNeg ce, TFloat
        | TVec3 -> CVec3Neg ce, TVec3
        | _ ->
            ctx.Error
                Codes.TypeMismatch
                (exprPos sitePos inner)
                $"unary `-` expects `float` or `Vec3`, got `%s{tyName ty}`"

            CNum 0.0, TFloat
    | Not inner ->
        let ce, ty = recur inner

        if ty = TFloat then
            CNot ce, TFloat
        else
            ctx.Error
                Codes.TypeMismatch
                (exprPos sitePos inner)
                $"logical `!` expects `float`, got `%s{tyName ty}`"

            CNum 0.0, TFloat
    | Binary(op, a, b) ->
        let ca, ta = recur a
        let cb, tb = recur b
        let errPos = exprPos sitePos e

        match op with
        | Add
        | Sub ->
            match ta, tb with
            | TFloat, TFloat -> CBin(op, ca, cb), TFloat
            | TVec3, TVec3 -> CVec3Bin((if op = Add then VAdd else VSub), ca, cb), TVec3
            | _ ->
                let opSym = if op = Add then "+" else "-"

                ctx.Error
                    Codes.TypeMismatch
                    errPos
                    $"operator `%s{opSym}` requires matching `float` or `Vec3` operands, got `%s{tyName ta}` and `%s{tyName tb}`"

                CNum 0.0, TFloat
        | Mul ->
            match ta, tb with
            | TFloat, TFloat -> CBin(Mul, ca, cb), TFloat
            | TFloat, TVec3 -> CVec3Scale(true, ca, cb), TVec3
            | TVec3, TFloat -> CVec3Scale(false, cb, ca), TVec3
            | _ ->
                ctx.Error
                    Codes.TypeMismatch
                    errPos
                    $"operator `*` cannot multiply `%s{tyName ta}` and `%s{tyName tb}`"

                CNum 0.0, TFloat
        | Div ->
            match ta, tb with
            | TFloat, TFloat -> CBin(Div, ca, cb), TFloat
            | TVec3, TFloat -> CVec3Div(ca, cb), TVec3
            | _ ->
                ctx.Error
                    Codes.TypeMismatch
                    errPos
                    $"operator `/` requires `(float, float)` or `(Vec3, float)`, got `(%s{tyName ta}, %s{tyName tb})`"

                CNum 0.0, TFloat
        | BinOp.Mod
        | Pow
        | Lt
        | Le
        | Gt
        | Ge
        | Eq
        | Ne
        | And
        | Or ->
            if ta = TFloat && tb = TFloat then
                CBin(op, ca, cb), TFloat
            else
                ctx.Error
                    Codes.TypeMismatch
                    errPos
                    $"operator requires `float` operands, got `%s{tyName ta}` and `%s{tyName tb}`"

                CNum 0.0, TFloat
    | FieldAccess(target, field, fieldPos) ->
        let ct, tt = recur target

        match tt with
        | TVec3 ->
            let offOpt =
                match field with
                | "x" -> Some 0
                | "y" -> Some 1
                | "z" -> Some 2
                | _ -> None

            match offOpt with
            | None ->
                ctx.Error Codes.UnknownField fieldPos $"`Vec3` has no field `.%s{field}` (expected `.x`, `.y`, or `.z`)"
                CNum 0.0, TFloat
            | Some off ->
                match ct with
                | CSlice(baseOff, _) -> CParam(baseOff + off), TFloat
                | CConst vals -> CNum vals[off], TFloat
                | _ -> CFieldOf(ct, 3, off, 1), TFloat
        | TRecord rid ->
            let schema = env.Records[rid]

            match schema.FieldsByName.TryFind field with
            | None ->
                ctx.Error Codes.UnknownField fieldPos $"record `%s{schema.Name}` has no field `.%s{field}`"
                CNum 0.0, TFloat
            | Some fi ->
                match ct with
                | CSlice(baseOff, _) ->
                    if fi.Type = TFloat then
                        CParam(baseOff + fi.SlotOffset), TFloat
                    else
                        CSlice(baseOff + fi.SlotOffset, fi.SlotCount), fi.Type
                | CConst vals ->
                    if fi.Type = TFloat then
                        CNum vals[fi.SlotOffset], TFloat
                    else
                        CConst(Array.sub vals fi.SlotOffset fi.SlotCount), fi.Type
                | _ -> CFieldOf(ct, schema.SlotCount, fi.SlotOffset, fi.SlotCount), fi.Type
        | TFloat ->
            ctx.Error Codes.UnknownField fieldPos $"cannot access field `.%s{field}` on a `float`"
            CNum 0.0, TFloat
    | RecordLit(typeName, typePos, fields, pos) ->
        match env.RecordsByName.TryFind typeName with
        | None ->
            match ctx.AllRecords.TryGetValue typeName with
            | true, defPos ->
                ctx.Error
                    Codes.UsedBeforeDefinition
                    typePos
                    $"record `%s{typeName}` is used before its definition (line %s{string defPos.Line})"
            | false, _ -> ctx.Error Codes.UnknownType typePos $"unknown record type `%s{typeName}`"

            for _, fPos, fExpr in fields do
                resolveExpr ctx env currentFn allowRand locals fPos fExpr |> ignore

            CNum 0.0, TFloat
        | Some schema ->
            let seen = HashSet<string>()
            let inits = ResizeArray<int * int * CExpr>()

            for fName, fPos, fExpr in fields do
                let ce, ty = resolveExpr ctx env currentFn allowRand locals fPos fExpr

                match schema.FieldsByName.TryFind fName with
                | None ->
                    ctx.Error Codes.UnknownField fPos $"record `%s{schema.Name}` has no field `%s{fName}`"
                | Some fi ->
                    if not (seen.Add fName) then
                        ctx.Error
                            Codes.UnknownField
                            fPos
                            $"duplicate field `%s{fName}` in `%s{schema.Name}` literal"
                    elif ty <> fi.Type then
                        ctx.Error
                            Codes.TypeMismatch
                            fPos
                            $"field `%s{fName}` of `%s{schema.Name}` expects `%s{tyName fi.Type}`, got `%s{tyName ty}`"
                    else
                        inits.Add(fi.SlotOffset, fi.SlotCount, ce)

            for fi in schema.Fields do
                if not (seen.Contains fi.Name) then
                    ctx.Error
                        Codes.UnknownField
                        pos
                        $"missing field `%s{fi.Name}` in `%s{schema.Name}` literal"

            CRecordLit(schema.SlotCount, inits.ToArray()), TRecord schema.Id
    | RecordWith(target, fields, pos) ->
        let ct, tt = recur target

        match tt with
        | TRecord rid ->
            let schema = env.Records[rid]
            let seen = HashSet<string>()
            let updates = ResizeArray<int * int * CExpr>()

            for fName, fPos, fExpr in fields do
                let ce, ty = resolveExpr ctx env currentFn allowRand locals fPos fExpr

                match schema.FieldsByName.TryFind fName with
                | None ->
                    ctx.Error Codes.UnknownField fPos $"record `%s{schema.Name}` has no field `%s{fName}`"
                | Some fi ->
                    if not (seen.Add fName) then
                        ctx.Error
                            Codes.UnknownField
                            fPos
                            $"duplicate field `%s{fName}` in `with` update on `%s{schema.Name}`"
                    elif ty <> fi.Type then
                        ctx.Error
                            Codes.TypeMismatch
                            fPos
                            $"field `%s{fName}` of `%s{schema.Name}` expects `%s{tyName fi.Type}`, got `%s{tyName ty}`"
                    else
                        updates.Add(fi.SlotOffset, fi.SlotCount, ce)

            CRecordWith(ct, schema.SlotCount, updates.ToArray()), TRecord rid
        | _ ->
            ctx.Error Codes.UnknownField pos $"`with` requires a record value, got `%s{tyName tt}`"

            for _, fPos, fExpr in fields do
                resolveExpr ctx env currentFn allowRand locals fPos fExpr |> ignore

            CNum 0.0, TFloat
    | IfExpr(branches, elseBranch, pos) ->
        let compiledBranches = ResizeArray<CExpr * CExpr>()
        let mutable expectedTy: RType option = None

        for cond, body, bPos in branches do
            let cc, tc = resolveExpr ctx env currentFn allowRand locals bPos cond

            let safeCond =
                if tc <> TFloat then
                    ctx.Error Codes.TypeMismatch bPos $"`if` condition must be `float`, got `%s{tyName tc}`"
                    CNum 0.0
                else
                    cc

            let cb, tb = resolveExpr ctx env currentFn allowRand locals bPos body

            let safeBody =
                match expectedTy with
                | None ->
                    expectedTy <- Some tb
                    cb
                | Some exp when tb <> exp ->
                    ctx.Error
                        Codes.TypeMismatch
                        bPos
                        $"`if` branch type `%s{tyName tb}` does not match earlier branch type `%s{tyName exp}`"

                    zeroExprOf env.Records exp
                | Some _ -> cb

            compiledBranches.Add(safeCond, safeBody)

        let ce, te = resolveExpr ctx env currentFn allowRand locals pos elseBranch

        let resultTy, safeElse =
            match expectedTy with
            | None -> te, ce
            | Some exp ->
                if te <> exp then
                    ctx.Error
                        Codes.TypeMismatch
                        pos
                        $"`else` branch type `%s{tyName te}` does not match `if` branch type `%s{tyName exp}`"

                    exp, zeroExprOf env.Records exp
                else
                    exp, ce

        CIfExpr(compiledBranches.ToArray(), safeElse, slotCountOf env.Records resultTy), resultTy
    | Call(name, args, pos) ->
        let resolved = args |> List.map (resolveExpr ctx env currentFn allowRand locals pos)
        let cargs = resolved |> List.map fst |> Array.ofList
        let targs = resolved |> List.map snd |> Array.ofList

        let checkArity expected =
            if cargs.Length <> expected then
                let plural = if expected = 1 then "" else "s"

                ctx.Error
                    Codes.WrongArity
                    pos
                    $"`%s{name}` takes %s{string expected} argument%s{plural}, got %s{string cargs.Length}"

                false
            else
                true

        let checkArgTypes (expected: RType[]) =
            let mutable ok = true

            for i = 0 to expected.Length - 1 do
                if targs[i] <> expected[i] then
                    ctx.Error
                        Codes.TypeMismatch
                        pos
                        $"argument %s{string (i + 1)} of `%s{name}` expects `%s{tyName expected[i]}`, got `%s{tyName targs[i]}`"

                    ok <- false

            ok

        match name with
        | "vec3" ->
            if checkArity 3 && checkArgTypes [| TFloat; TFloat; TFloat |] then
                CVec3(cargs[0], cargs[1], cargs[2]), TVec3
            else
                CConst [| 0.0; 0.0; 0.0 |], TVec3
        | "dot" ->
            if checkArity 2 && checkArgTypes [| TVec3; TVec3 |] then
                CVec3Dot(cargs[0], cargs[1]), TFloat
            else
                CNum 0.0, TFloat
        | "cross" ->
            if checkArity 2 && checkArgTypes [| TVec3; TVec3 |] then
                CVec3Cross(cargs[0], cargs[1]), TVec3
            else
                CConst [| 0.0; 0.0; 0.0 |], TVec3
        | "length" ->
            if checkArity 1 && checkArgTypes [| TVec3 |] then
                CVec3Length cargs[0], TFloat
            else
                CNum 0.0, TFloat
        | "normalize" ->
            if checkArity 1 && checkArgTypes [| TVec3 |] then
                CVec3Normalize cargs[0], TVec3
            else
                CConst [| 0.0; 0.0; 0.0 |], TVec3
        | "rotate_axis" ->
            if checkArity 3 && checkArgTypes [| TVec3; TVec3; TFloat |] then
                CVec3RotateAxis(cargs[0], cargs[1], cargs[2]), TVec3
            else
                CConst [| 0.0; 0.0; 0.0 |], TVec3
        | "lerp" ->
            if not (checkArity 3) then
                CNum 0.0, TFloat
            else
                match targs[0], targs[1], targs[2] with
                | TFloat, TFloat, TFloat -> CCall(Builtins.Lerp, cargs), TFloat
                | TVec3, TVec3, TFloat -> CVec3Lerp(cargs[0], cargs[1], cargs[2]), TVec3
                | _ ->
                    ctx.Error
                        Codes.TypeMismatch
                        pos
                        $"`lerp` expects `(float, float, float)` or `(Vec3, Vec3, float)`, got `(%s{tyName targs[0]}, %s{tyName targs[1]}, %s{tyName targs[2]})`"

                    CNum 0.0, TFloat
        | "rand"
        | "randn" ->
            if not allowRand then
                ctx.Error
                    Codes.RandNotAllowed
                    pos
                    $"`%s{name}` is only allowed inside `->` production successors and `-> do {{ ... }}` bodies"

                ignore (checkArity 2)
                CNum 0.0, TFloat
            elif checkArity 2 && checkArgTypes [| TFloat; TFloat |] then
                (if name = "rand" then
                     CRand(cargs[0], cargs[1])
                 else
                     CRandn(cargs[0], cargs[1])),
                TFloat
            else
                CNum 0.0, TFloat
        | _ ->
            match Builtins.byName.TryFind name with
            | Some(f, arity) ->
                if checkArity arity && checkArgTypes (Array.create arity TFloat) then
                    CCall(f, cargs), TFloat
                else
                    CNum 0.0, TFloat
            | None ->
                match env.FnEnv.TryFind name with
                | Some fnIdx ->
                    let fn = env.FnBuf[fnIdx]

                    if checkArity fn.ParamTypes.Length && checkArgTypes fn.ParamTypes then
                        let argWidths = fn.ParamTypes |> Array.map (slotCountOf env.Records)
                        CUserCall(fnIdx, argWidths, cargs), fn.ReturnType
                    else
                        let retW = fn.ReturnSlots

                        (if fn.ReturnType = TFloat then
                             CNum 0.0
                         else
                             CConst(Array.zeroCreate retW)),
                        fn.ReturnType
                | None ->
                    match env.CurveEnv.TryFind name with
                    | Some curveIdx ->
                        if checkArity 1 && checkArgTypes [| TFloat |] then
                            CCurveCall(curveIdx, cargs[0]), TFloat
                        else
                            CNum 0.0, TFloat
                    | None ->
                        match currentFn with
                        | Some cur when cur = name ->
                            ctx.Error Codes.FnUsedBeforeDefinition pos $"`%s{name}` cannot call itself recursively"
                        | _ ->
                            match ctx.AllFns.TryGetValue name with
                            | true, defPos ->
                                ctx.Error
                                    Codes.FnUsedBeforeDefinition
                                    pos
                                    $"`%s{name}` is used before its definition (line %s{string defPos.Line})"
                            | false, _ ->
                                match ctx.AllCurves.TryGetValue name with
                                | true, defPos ->
                                    ctx.Error
                                        Codes.UsedBeforeDefinition
                                        pos
                                        $"curve `%s{name}` is used before its definition (line %s{string defPos.Line})"
                                | false, _ ->
                                    if ctx.AllContours.ContainsKey name then
                                        ctx.Error
                                            Codes.UnknownFunction
                                            pos
                                            $"`%s{name}` is a contour, not a function; use `Contour(%s{name})`"
                                    elif ctx.AllRecords.ContainsKey name then
                                        ctx.Error
                                            Codes.UnknownFunction
                                            pos
                                            $"`%s{name}` is a record type, not a function; use named construction `%s{name} {{ ... }}`"
                                    elif ctx.AllGroups.ContainsKey name then
                                        ctx.Error
                                            Codes.UnknownFunction
                                            pos
                                            $"`%s{name}` is a group, not a function; run it from `schedule` with `run %s{name};`"
                                    elif
                                        locals.ContainsKey name
                                        || env.Defines.ContainsKey name
                                        || ctx.AllDefines.ContainsKey name
                                        || ctx.Modules.ContainsKey name
                                    then
                                        ctx.Error Codes.UnknownFunction pos $"`%s{name}` is not a function"
                                    else
                                        ctx.Error Codes.UnknownFunction pos $"unknown function `%s{name}`"

                        CNum 0.0, TFloat

/// Evaluates a constant scalar expression (prelude values).
let private evalConstFloat
    (ctx: Context)
    (curves: CurveDef[])
    (fns: CFn[])
    (pos: Pos)
    (what: string)
    (e: CExpr)
    : float option =
    try
        Some(Eval.evalWithCurves curves fns [||] e)
    with Eval.EvalError(code, msg) ->
        ctx.Error code pos $"in %s{what}: %s{msg}"
        None

/// Evaluates a constant expression (`float`, `Vec3`, or `record`) into `dst[dstOffset..]`.
let private evalConstInto
    (ctx: Context)
    (curves: CurveDef[])
    (fns: CFn[])
    (pos: Pos)
    (what: string)
    (dst: float[])
    (dstOffset: int)
    (e: CExpr)
    : bool =
    try
        Eval.evalConstInto curves fns dst dstOffset e
        true
    with Eval.EvalError(code, msg) ->
        ctx.Error code pos $"in %s{what}: %s{msg}"
        false

/// Resolves a contour identifier argument inside `Contour(name)` or `ContourBlend(c1, c2, t)` (`v1.0-P1` §6.2).
let private resolveContourArg
    (ctx: Context)
    (env: CheckEnv)
    (sitePos: Pos)
    (modName: string)
    (arg: Expr)
    : CustomContourData option =
    match arg with
    | Ident(cName, cPos) ->
        match env.ContourEnv.TryFind cName with
        | Some cData -> Some cData
        | None ->
            match ctx.AllContours.TryGetValue cName with
            | true, defPos ->
                ctx.Error
                    Codes.UsedBeforeDefinition
                    cPos
                    $"contour `%s{cName}` is used before its definition (line %s{string defPos.Line})"
            | false, _ ->
                ctx.Error
                    Codes.InvalidContour
                    cPos
                    $"`%s{modName}` expects a declared `contour` name, got `%s{cName}`"

            None
    | _ ->
        ctx.Error Codes.InvalidContour (exprPos sitePos arg) $"`%s{modName}` expects a `contour` identifier name"
        None

/// Validates and lowers `Contour(name)` or `ContourBlend(c1, c2, t)` (`v1.0-P1` §6.2).
/// Returns `Some (cargs, tExprOpt)` when `m` is `Contour` or `ContourBlend`, else `None`.
let private compileContourModule
    (ctx: Context)
    (env: CheckEnv)
    (allowRand: bool)
    (locals: Map<string, LocalBinding>)
    (m: ActualModule)
    : (CExpr[] * (CExpr * bool) option) option =
    if m.Name = "Contour" then
        if m.Args.Length <> 1 then
            ctx.Error
                Codes.InvalidContour
                m.Pos
                $"`Contour` expects 1 contour name argument, got %s{string m.Args.Length}"

            Some([| CNum 0.0 |], None)
        else
            let cOpt = resolveContourArg ctx env m.Pos "Contour" m.Args[0]
            let id = cOpt |> Option.map (fun c -> float c.Id) |> Option.defaultValue 0.0
            Some([| CNum id |], None)
    elif m.Name = "ContourBlend" then
        if m.Args.Length <> 3 then
            ctx.Error
                Codes.InvalidContour
                m.Pos
                $"`ContourBlend` expects 3 arguments `(c1, c2, t)`, got %s{string m.Args.Length}"

            Some([| CNum 0.0; CNum 0.0; CNum 0.0 |], None)
        else
            let c1Opt = resolveContourArg ctx env m.Pos "ContourBlend" m.Args[0]
            let c2Opt = resolveContourArg ctx env m.Pos "ContourBlend" m.Args[1]

            match c1Opt, c2Opt with
            | Some c1, Some c2 when c1.Closed <> c2.Closed ->
                let k1 = if c1.Closed then "closed" else "open"
                let k2 = if c2.Closed then "closed" else "open"

                ctx.Error
                    Codes.InvalidContour
                    m.Pos
                    $"`ContourBlend` cannot blend %s{k1} contour `%s{c1.Name}` with %s{k2} contour `%s{c2.Name}`"
            | _ -> ()

            let errsBefore = ctx.ErrorCount
            let ct, tTy = resolveExpr ctx env None allowRand locals m.Pos m.Args[2]
            let tOk =
                if tTy <> TFloat then
                    ctx.Error
                        Codes.TypeMismatch
                        (exprPos m.Pos m.Args[2])
                        $"blend factor `t` of `ContourBlend` must be `float`, got `%s{typeNameOf env.Records tTy}`"

                    false
                else
                    ctx.ErrorCount = errsBefore

            let id1 = c1Opt |> Option.map (fun c -> float c.Id) |> Option.defaultValue 0.0
            let id2 = c2Opt |> Option.map (fun c -> float c.Id) |> Option.defaultValue 0.0
            Some([| CNum id1; CNum id2; ct |], Some(ct, tOk))
    else
        None

let rec private compileActual
    (ctx: Context)
    (env: CheckEnv)
    (allowRand: bool)
    (locals: Map<string, LocalBinding>)
    (s: ActualString)
    : CSym list =
    s
    |> List.collect (function
        | Module m ->
            match compileContourModule ctx env allowRand locals m with
            | Some(cargs, _) -> [ TMod(m.Name, cargs) ]
            | None ->
                let resolved = m.Args |> List.map (resolveExpr ctx env None allowRand locals m.Pos)
                let cargs = resolved |> List.map fst |> Array.ofList
                let targs = resolved |> List.map snd |> Array.ofList

                match env.ModuleSchemas.TryFind m.Name with
                | Some schema ->
                    if cargs.Length <> schema.Params.Length then
                        ctx.Error
                            Codes.UndeclaredTypedModule
                            m.Pos
                            $"declared module `%s{m.Name}` expects %s{string schema.Params.Length} argument(s), got %s{string cargs.Length}"
                    else
                        for i = 0 to schema.Params.Length - 1 do
                            let expected = schema.Params[i].Type

                            if targs[i] <> expected then
                                ctx.Error
                                    Codes.TypeMismatch
                                    m.Pos
                                    $"argument %s{string (i + 1)} of module `%s{m.Name}` expects `%s{typeNameOf env.Records expected}`, got `%s{typeNameOf env.Records targs[i]}`"
                | None ->
                    match ctx.AllModuleDecls.TryGetValue m.Name with
                    | true, declPos ->
                        ctx.Error
                            Codes.UsedBeforeDefinition
                            m.Pos
                            $"module `%s{m.Name}` is used before its `module` declaration (line %s{string declPos.Line})"
                    | false, _ ->
                        for i = 0 to targs.Length - 1 do
                            if targs[i] <> TFloat then
                                ctx.Error
                                    Codes.UndeclaredTypedModule
                                    m.Pos
                                    $"module `%s{m.Name}` must be declared with `module %s{m.Name}(...);` to carry `%s{typeNameOf env.Records targs[i]}` arguments"

                [ TMod(m.Name, cargs) ]
        | Branch b -> TPush :: compileActual ctx env allowRand locals b @ [ TPop ]
        | ActualElem.Cut -> [ TCut ])

/// Compiles a rule head, assigning flat float parameter slots left to right.
let private compileHead (ctx: Context) (env: CheckEnv) (h: Head) =
    let locals = Dictionary<string, LocalBinding>()
    let mutable nextSlot = 0
    let mutable slotLimitReported = false

    let allocSlots (pos: Pos) (width: int) : int =
        match addSlotsCapped MaxFrameSlots nextSlot width with
        | Some next' ->
            let off = nextSlot
            nextSlot <- next'
            off
        | None ->
            if not slotLimitReported then
                slotLimitReported <- true

                ctx.Error
                    Codes.FlatSlotLimitExceeded
                    pos
                    $"rule frame exceeds maximum of %s{string MaxFrameSlots} flat float slots"

            0

    let compileFormal (m: FormalModule) : CFormal =
        if m.Name = "Contour" || m.Name = "ContourBlend" then
            ctx.Error
                Codes.InvalidContour
                m.Pos
                $"`%s{m.Name}` cannot appear in a rule head or context"

            // Bind any PVar names for error recovery so rule bodies don't cascade RP0103.
            for pat in m.Params do
                match pat with
                | PVar(name, pos) when not (locals.ContainsKey name) ->
                    let off = allocSlots pos 1

                    locals[name] <-
                        { SlotOffset = off
                          SlotCount = 1
                          Type = TFloat
                          IsMut = false
                          Kind = "parameter" }
                | _ -> ()

            { Name = m.Name
              LogicalArity = m.Params.Length
              FlatArity = m.Params.Length
              Params = [||] }
        else
            match env.ModuleSchemas.TryFind m.Name with
            | Some schema ->
                if m.Params.Length <> schema.Params.Length then
                    ctx.Error
                        Codes.UndeclaredTypedModule
                        m.Pos
                        $"declared module `%s{m.Name}` expects %s{string schema.Params.Length} parameter(s), got %s{string m.Params.Length}"

                    // Bind parameter names for error recovery so rule bodies don't cascade RP0103.
                    for pat in m.Params do
                        match pat with
                        | PVar(name, pos) when not (locals.ContainsKey name) ->
                            let off = allocSlots pos 1

                            locals[name] <-
                                { SlotOffset = off
                                  SlotCount = 1
                                  Type = TFloat
                                  IsMut = false
                                  Kind = "parameter" }
                        | _ -> ()

                    { Name = m.Name
                      LogicalArity = m.Params.Length
                      FlatArity = schema.FlatArity
                      Params = [||] }
                else
                    let ps =
                        m.Params
                        |> List.mapi (fun i pat ->
                            let pSchema = schema.Params[i]

                            match pat with
                            | PWild -> Skip pSchema.SlotCount
                            | PNum v ->
                                if pSchema.Type <> TFloat then
                                    ctx.Error
                                        Codes.TypeMismatch
                                        m.Pos
                                        $"literal numeric pattern on `%s{m.Name}` parameter %s{string (i + 1)} requires `float`, got `%s{typeNameOf env.Records pSchema.Type}`"

                                    Skip pSchema.SlotCount
                                else
                                    Literal v
                            | PVar(name, pos) ->
                                if locals.ContainsKey name then
                                    ctx.Error
                                        Codes.DuplicateParameter
                                        pos
                                        $"parameter `%s{name}` appears more than once in this rule's head"

                                    let existing = locals[name]
                                    Bind(existing.SlotOffset, existing.SlotCount)
                                else
                                    checkLocalNamespaceClash ctx "parameter" name pos
                                    let off = allocSlots pos pSchema.SlotCount

                                    locals[name] <-
                                        { SlotOffset = off
                                          SlotCount = pSchema.SlotCount
                                          Type = pSchema.Type
                                          IsMut = false
                                          Kind = "parameter" }

                                    Bind(off, pSchema.SlotCount))
                        |> Array.ofList

                    { Name = m.Name
                      LogicalArity = schema.Params.Length
                      FlatArity = schema.FlatArity
                      Params = ps }
            | None ->
                match ctx.AllModuleDecls.TryGetValue m.Name with
                | true, declPos ->
                    ctx.Error
                        Codes.UsedBeforeDefinition
                        m.Pos
                        $"module `%s{m.Name}` is used before its `module` declaration (line %s{string declPos.Line})"
                | false, _ -> ()

                let ps =
                    m.Params
                    |> List.map (function
                        | PWild -> Skip 1
                        | PNum v -> Literal v
                        | PVar(name, pos) ->
                            if locals.ContainsKey name then
                                ctx.Error
                                    Codes.DuplicateParameter
                                    pos
                                    $"parameter `%s{name}` appears more than once in this rule's head"

                                Bind(locals[name].SlotOffset, 1)
                            else
                                checkLocalNamespaceClash ctx "parameter" name pos
                                let off = allocSlots pos 1

                                locals[name] <-
                                    { SlotOffset = off
                                      SlotCount = 1
                                      Type = TFloat
                                      IsMut = false
                                      Kind = "parameter" }

                                Bind(off, 1))
                    |> Array.ofList

                { Name = m.Name
                  LogicalArity = ps.Length
                  FlatArity = ps.Length
                  Params = ps }

    let left =
        h.Left
        |> List.map (function
            | LModule m -> CLModule(compileFormal m)
            | LAny -> CLAny)

    let pred = compileFormal h.Pred

    let rec right elems =
        elems
        |> List.map (function
            | RModule m -> CRModule(compileFormal m)
            | RAny -> CRAny
            | RBranch b -> CRBranch(right b))

    let right = right h.Right
    let localMap = locals |> Seq.map (fun kv -> kv.Key, kv.Value) |> Map.ofSeq
    left, pred, right, localMap, nextSlot

/// Definite-return check for block `fn`s (`v1.0-P1` §3.4 #6).
/// `for` loops do NOT satisfy definite return because `start > end` can execute 0 times.
let rec private definiteReturn (stmts: Stmt list) : bool =
    stmts
    |> List.exists (function
        | ReturnStmt _ -> true
        | IfStmt(branches, Some elseBranch, _) ->
            (branches |> List.forall (fun (_, b, _) -> definiteReturn b))
            && definiteReturn elseBranch
        | _ -> false)

/// Compiles a unified statement block (`fn { ... }`, `-> do { ... }`, or `as do { ... }`).
/// Reuses frame slots across disjoint sibling scopes while forbidding nested shadowing (`RP0140`).
let private compileBlock
    (ctx: Context)
    (env: CheckEnv)
    (kind: BlockKind)
    (groupDir: GroupDir option)
    (ownerName: string)
    (currentFn: string option)
    (allowRand: bool)
    (initialLocals: Map<string, LocalBinding>)
    (initialSlot: int)
    (stmts: Stmt list)
    : CStmt[] * int * RType option * bool =
    let mutable maxFrameSlots = initialSlot
    let mutable frameOverflowReported = false
    let mutable returnTypeOpt: RType option = None
    let mutable hasProduce = false

    let tyName ty = typeNameOf env.Records ty

    let allocSlots (nextSlot: int) (width: int) (pos: Pos) : int * int =
        match addSlotsCapped MaxFrameSlots nextSlot width with
        | Some next' ->
            if next' > maxFrameSlots then
                maxFrameSlots <- next'

            nextSlot, next'
        | None ->
            if not frameOverflowReported then
                frameOverflowReported <- true

                ctx.Error
                    Codes.FlatSlotLimitExceeded
                    pos
                    $"%s{ownerName} frame exceeds maximum of %s{string MaxFrameSlots} flat float slots"

            0, nextSlot

    let compileChildFormal (outerScope: Map<string, LocalBinding>) (startSlot: int) (fm: FormalModule) =
        let armBound = Dictionary<string, LocalBinding>()
        let mutable curScope = outerScope
        let mutable curSlot = startSlot

        let bindArmParam (name: string) (pos: Pos) (ty: RType) (width: int) : CPattern =
            if armBound.ContainsKey name then
                ctx.Error
                    Codes.DuplicateParameter
                    pos
                    $"parameter `%s{name}` appears more than once in this `for_children` arm pattern"

                let existing = armBound[name]
                Bind(existing.SlotOffset, existing.SlotCount)
            elif outerScope.ContainsKey name then
                ctx.Error
                    Codes.LocalShadowing
                    pos
                    $"`for_children` binding `%s{name}` shadows an outer parameter or variable in the same scope"

                Skip width
            else
                checkLocalNamespaceClash ctx "`for_children` binding" name pos
                let off, next' = allocSlots curSlot width pos
                curSlot <- next'

                let b =
                    { SlotOffset = off
                      SlotCount = width
                      Type = ty
                      IsMut = false
                      Kind = "`for_children` binding" }

                armBound[name] <- b
                curScope <- curScope.Add(name, b)
                Bind(off, width)

        if fm.Name = "Contour" || fm.Name = "ContourBlend" then
            ctx.Error
                Codes.InvalidContour
                fm.Pos
                $"`%s{fm.Name}` cannot appear in a `for_children` arm pattern"

            for pat in fm.Params do
                match pat with
                | PVar(name, pos) -> bindArmParam name pos TFloat 1 |> ignore
                | _ -> ()

            { Name = fm.Name
              LogicalArity = fm.Params.Length
              FlatArity = fm.Params.Length
              Params = [||] },
            curScope,
            curSlot
        else
            match env.ModuleSchemas.TryFind fm.Name with
            | Some schema ->
                if fm.Params.Length <> schema.Params.Length then
                    ctx.Error
                        Codes.UndeclaredTypedModule
                        fm.Pos
                        $"declared module `%s{fm.Name}` expects %s{string schema.Params.Length} parameter(s), got %s{string fm.Params.Length}"

                    for pat in fm.Params do
                        match pat with
                        | PVar(name, pos) -> bindArmParam name pos TFloat 1 |> ignore
                        | _ -> ()

                    { Name = fm.Name
                      LogicalArity = fm.Params.Length
                      FlatArity = schema.FlatArity
                      Params = [||] },
                    curScope,
                    curSlot
                else
                    let ps =
                        fm.Params
                        |> List.mapi (fun i pat ->
                            let pSchema = schema.Params[i]

                            match pat with
                            | PWild -> Skip pSchema.SlotCount
                            | PNum v ->
                                if pSchema.Type <> TFloat then
                                    ctx.Error
                                        Codes.TypeMismatch
                                        fm.Pos
                                        $"literal numeric pattern on `%s{fm.Name}` parameter %s{string (i + 1)} requires `float`, got `%s{tyName pSchema.Type}`"

                                    Skip pSchema.SlotCount
                                else
                                    Literal v
                            | PVar(name, pos) -> bindArmParam name pos pSchema.Type pSchema.SlotCount)
                        |> Array.ofList

                    { Name = fm.Name
                      LogicalArity = schema.Params.Length
                      FlatArity = schema.FlatArity
                      Params = ps },
                    curScope,
                    curSlot
            | None ->
                match ctx.AllModuleDecls.TryGetValue fm.Name with
                | true, declPos ->
                    ctx.Error
                        Codes.UsedBeforeDefinition
                        fm.Pos
                        $"module `%s{fm.Name}` is used before its `module` declaration (line %s{string declPos.Line})"
                | false, _ -> ()

                let ps =
                    fm.Params
                    |> List.map (function
                        | PWild -> Skip 1
                        | PNum v -> Literal v
                        | PVar(name, pos) -> bindArmParam name pos TFloat 1)
                    |> Array.ofList

                { Name = fm.Name
                  LogicalArity = ps.Length
                  FlatArity = ps.Length
                  Params = ps },
                curScope,
                curSlot

    let rec compileSeq
        (scope: Map<string, LocalBinding>)
        (nextSlot: int)
        (loopDepth: int)
        (inForChildren: bool)
        (items: Stmt list)
        : CStmt[] =
        let out = ResizeArray<CStmt>()
        let mutable curScope = scope
        let mutable curSlot = nextSlot

        let bindLocal (isMut: bool) (localKind: string) (name: string) (pos: Pos) (ty: RType) =
            let w = slotCountOf env.Records ty

            if curScope.ContainsKey name then
                ctx.Error
                    Codes.LocalShadowing
                    pos
                    $"local `%s{name}` shadows an outer parameter or variable in the same scope"

                curScope[name], false
            else
                checkLocalNamespaceClash ctx "local variable" name pos
                let off, next' = allocSlots curSlot w pos
                curSlot <- next'

                let b =
                    { SlotOffset = off
                      SlotCount = w
                      Type = ty
                      IsMut = isMut
                      Kind = localKind }

                curScope <- curScope.Add(name, b)
                b, true

        for st in items do
            match st with
            | LocalLet(isMut, name, namePos, value, _) ->
                let ce, ty = resolveExpr ctx env currentFn allowRand curScope namePos value
                let localKind = if isMut then "mutable local" else "immutable `let`"
                let b, isNew = bindLocal isMut localKind name namePos ty

                if isNew then
                    out.Add(CSLocalInit(b.SlotOffset, b.SlotCount, ce))
            | AssignStmt(target, op, value, pos) ->
                let ce, rhsTy = resolveExpr ctx env currentFn allowRand curScope pos value

                match curScope.TryFind target.Root with
                | None ->
                    if env.Defines.ContainsKey target.Root || ctx.AllDefines.ContainsKey target.Root then
                        ctx.Error
                            Codes.ImmutableAssignment
                            target.RootPos
                            $"cannot assign to prelude constant `%s{target.Root}`"
                    elif
                        ctx.AllFns.ContainsKey target.Root
                        || ctx.AllRecords.ContainsKey target.Root
                        || ctx.AllCurves.ContainsKey target.Root
                        || ctx.AllContours.ContainsKey target.Root
                        || ctx.AllGroups.ContainsKey target.Root
                        || ctx.Modules.ContainsKey target.Root
                        || Builtins.isBuiltin target.Root
                    then
                        ctx.Error Codes.NotAValue target.RootPos $"`%s{target.Root}` is not an assignable variable"
                    else
                        ctx.Error Codes.UnknownName target.RootPos $"unknown variable `%s{target.Root}`"
                | Some rootBinding ->
                    if not rootBinding.IsMut then
                        ctx.Error
                            Codes.ImmutableAssignment
                            target.RootPos
                            $"cannot assign to %s{rootBinding.Kind} `%s{target.Root}`; declare it with `let mut`"

                    let mutable curOff = rootBinding.SlotOffset
                    let mutable curWidth = rootBinding.SlotCount
                    let mutable curTy = rootBinding.Type
                    let mutable fieldsOk = true

                    for fName, fPos in target.Fields do
                        if fieldsOk then
                            match curTy with
                            | TVec3 ->
                                match fName with
                                | "x" ->
                                    curOff <- curOff + 0
                                    curWidth <- 1
                                    curTy <- TFloat
                                | "y" ->
                                    curOff <- curOff + 1
                                    curWidth <- 1
                                    curTy <- TFloat
                                | "z" ->
                                    curOff <- curOff + 2
                                    curWidth <- 1
                                    curTy <- TFloat
                                | _ ->
                                    ctx.Error
                                        Codes.UnknownField
                                        fPos
                                        $"`Vec3` has no field `.%s{fName}` (expected `.x`, `.y`, or `.z`)"

                                    fieldsOk <- false
                            | TRecord rid ->
                                let schema = env.Records[rid]

                                match schema.FieldsByName.TryFind fName with
                                | Some fi ->
                                    curOff <- curOff + fi.SlotOffset
                                    curWidth <- fi.SlotCount
                                    curTy <- fi.Type
                                | None ->
                                    ctx.Error
                                        Codes.UnknownField
                                        fPos
                                        $"record `%s{schema.Name}` has no field `.%s{fName}`"

                                    fieldsOk <- false
                            | TFloat ->
                                ctx.Error
                                    Codes.UnknownField
                                    fPos
                                    $"cannot access field `.%s{fName}` on a `float`"

                                fieldsOk <- false

                    if fieldsOk then
                        let opOk =
                            match op with
                            | Assign -> curTy = rhsTy
                            | AddAssign
                            | SubAssign -> (curTy = TFloat && rhsTy = TFloat) || (curTy = TVec3 && rhsTy = TVec3)
                            | MulAssign
                            | DivAssign -> (curTy = TFloat && rhsTy = TFloat) || (curTy = TVec3 && rhsTy = TFloat)

                        if not opOk then
                            let opStr =
                                match op with
                                | Assign -> "="
                                | AddAssign -> "+="
                                | SubAssign -> "-="
                                | MulAssign -> "*="
                                | DivAssign -> "/="

                            ctx.Error
                                Codes.TypeMismatch
                                pos
                                $"assignment `%s{opStr}` is not valid for LHS `%s{tyName curTy}` and RHS `%s{tyName rhsTy}`"
                        else
                            out.Add(CSAssign(curOff, curWidth, op, ce))
            | IfStmt(branches, elseBranch, _) ->
                let compiledBranches =
                    branches
                    |> List.map (fun (cond, body, bPos) ->
                        let cc, tc = resolveExpr ctx env currentFn allowRand curScope bPos cond

                        let safeCond =
                            if tc <> TFloat then
                                ctx.Error Codes.TypeMismatch bPos $"`if` condition must be `float`, got `%s{tyName tc}`"
                                CNum 0.0
                            else
                                cc

                        // Child scope discards inner bindings and reuses frame slots after branch exit.
                        let cb = compileSeq curScope curSlot loopDepth inForChildren body
                        safeCond, cb)
                    |> Array.ofList

                let compiledElse =
                    elseBranch |> Option.map (fun eb -> compileSeq curScope curSlot loopDepth inForChildren eb)

                out.Add(CSIf(compiledBranches, compiledElse))
            | ForStmt(varName, varPos, startExpr, endExpr, body, pos) ->
                let cStart, tStart = resolveExpr ctx env currentFn allowRand curScope pos startExpr
                let cEnd, tEnd = resolveExpr ctx env currentFn allowRand curScope pos endExpr

                let safeStart =
                    if tStart <> TFloat then
                        ctx.Error
                            Codes.TypeMismatch
                            pos
                            $"`for` start bound must be `float`, got `%s{tyName tStart}`"

                        CNum 0.0
                    else
                        cStart

                let safeEnd =
                    if tEnd <> TFloat then
                        ctx.Error Codes.TypeMismatch pos $"`for` end bound must be `float`, got `%s{tyName tEnd}`"
                        CNum 0.0
                    else
                        cEnd

                // Child scope: `varName` is immutable and does not leak past the loop.
                let childScope, varSlot, childNextSlot, varShadowed =
                    if curScope.ContainsKey varName then
                        ctx.Error
                            Codes.LocalShadowing
                            varPos
                            $"loop variable `%s{varName}` shadows an outer parameter or variable"

                        curScope, curScope[varName].SlotOffset, curSlot, true
                    else
                        checkLocalNamespaceClash ctx "loop variable" varName varPos
                        let off, next' = allocSlots curSlot 1 varPos

                        let vb =
                            { SlotOffset = off
                              SlotCount = 1
                              Type = TFloat
                              IsMut = false
                              Kind = "`for` variable" }

                        curScope.Add(varName, vb), off, next', false

                let compiledBody = compileSeq childScope childNextSlot (loopDepth + 1) inForChildren body

                if not varShadowed then
                    out.Add(CSFor(varSlot, safeStart, safeEnd, compiledBody))
            | BreakStmt pos ->
                if loopDepth = 0 then
                    ctx.Error
                        Codes.InvalidControlFlow
                        pos
                        "`break` can only be used inside a `for` or `for_children` loop"
                else
                    out.Add CSBreak
            | ContinueStmt pos ->
                if loopDepth = 0 then
                    ctx.Error
                        Codes.InvalidControlFlow
                        pos
                        "`continue` can only be used inside a `for` or `for_children` loop"
                else
                    out.Add CSContinue
            | ReturnStmt(value, pos) ->
                let ce, ty = resolveExpr ctx env currentFn allowRand curScope pos value

                if kind <> FnBlockKind then
                    ctx.Error Codes.InvalidControlFlow pos "`return` can only be used inside a `fn { ... }` block"
                else
                    match returnTypeOpt with
                    | None ->
                        returnTypeOpt <- Some ty
                        out.Add(CSReturn ce)
                    | Some exp when ty <> exp ->
                        ctx.Error
                            Codes.TypeMismatch
                            pos
                            $"inconsistent `return` type in %s{ownerName}: expected `%s{tyName exp}`, got `%s{tyName ty}`"
                    | Some _ -> out.Add(CSReturn ce)
            | ProduceStmt(elems, pos) ->
                if kind = FnBlockKind then
                    ctx.Error Codes.InvalidControlFlow pos "`produce` is not allowed inside a `fn` block"
                else
                    hasProduce <- true
                    let succ = compileActual ctx env allowRand curScope elems |> Array.ofList
                    out.Add(CSProduce succ)
            | ProduceBranchStmt(body, pos) ->
                if kind = FnBlockKind then
                    ctx.Error Codes.InvalidControlFlow pos "`produce_branch` is not allowed inside a `fn` block"
                else
                    let compiledBody = compileSeq curScope curSlot loopDepth inForChildren body
                    out.Add(CSProduceBranch compiledBody)
            | ForChildrenStmt(arms, pos) ->
                if kind <> ProdBlockKind || groupDir <> Some Backward then
                    ctx.Error
                        Codes.InvalidContextDirection
                        pos
                        "`for_children` is only allowed inside a `backward` group production"
                elif inForChildren then
                    ctx.Error
                        Codes.InvalidContextDirection
                        pos
                        "nested `for_children` inside `for_children` is not allowed"

                // Type-check every arm even after an enclosing direction error so static issues aren't hidden.
                // Disjoint sibling arms each start at `(curScope, curSlot)` and reuse frame slots cleanly.
                let compiledArms =
                    arms
                    |> List.map (fun arm ->
                        match arm.Pattern with
                        | ChildAny _ ->
                            let compiledBody = compileSeq curScope curSlot (loopDepth + 1) true arm.Body
                            { Formal = None; Body = compiledBody }
                        | ChildModule fm ->
                            let cFormal, armScope, armNextSlot = compileChildFormal curScope curSlot fm
                            let compiledBody = compileSeq armScope armNextSlot (loopDepth + 1) true arm.Body
                            { Formal = Some cFormal; Body = compiledBody })
                    |> Array.ofList

                out.Add(CSForChildren compiledArms)

        out.ToArray()

    let compiled = compileSeq initialLocals initialSlot 0 false stmts
    compiled, maxFrameSlots, returnTypeOpt, hasProduce

let private compileRule (ctx: Context) (env: CheckEnv) (groupDir: GroupDir option) (rule: Rule) : CRule =
    let head = Rule.head rule
    let rulePos = Rule.pos rule

    if head.LeftKind = NewContext && not head.Left.IsEmpty && groupDir <> Some Forward then
        ctx.Error
            Codes.InvalidContextDirection
            rulePos
            "new left context `<<` is only allowed inside a `forward` group"

    if head.RightKind = NewContext && not head.Right.IsEmpty && groupDir <> Some Backward then
        ctx.Error
            Codes.InvalidContextDirection
            rulePos
            "new right context `>>` is only allowed inside a `backward` group"

    let left, pred, right, headLocals, headSlots = compileHead ctx env head

    let checkFloatExpr (allowRand: bool) (what: string) (e: Expr) : CExpr =
        let ce, ty = resolveExpr ctx env None allowRand headLocals rulePos e

        if ty <> TFloat then
            ctx.Error
                Codes.TypeMismatch
                (exprPos rulePos e)
                $"%s{what} must be `float`, got `%s{typeNameOf env.Records ty}`"

        ce

    let succ (allowRand: bool) s =
        compileActual ctx env allowRand headLocals s |> Array.ofList

    let guarded (allowRandSucc: bool) (bs: GuardBranch list) e =
        Guarded(
            bs
            |> List.map (fun b -> checkFloatExpr false "`when` guard" b.Guard, succ allowRandSucc b.Successor),
            Option.map (succ allowRandSucc) e
        )

    let body, frameSlots =
        match rule with
        | Production(_, ProdSimple s, _) -> Simple(succ true s), headSlots
        | Interpretation(_, InterpSimple s, _) -> Simple(succ false s), headSlots
        | Production(_, ProdBlock stmts, _) ->
            let compiled, maxSlots, _, hasProduce =
                compileBlock
                    ctx
                    env
                    ProdBlockKind
                    groupDir
                    $"rule at line %s{string rulePos.Line}"
                    None
                    true
                    headLocals
                    headSlots
                    stmts

            if not hasProduce then
                ctx.Warn
                    Codes.EmptyProductionBlock
                    rulePos
                    "production `do { ... }` block contains no `produce` statements and can never fire"

            Block compiled, maxSlots
        | Interpretation(_, InterpBlock stmts, _) ->
            let compiled, maxSlots, _, hasProduce =
                compileBlock
                    ctx
                    env
                    InterpBlockKind
                    None
                    $"interpretation rule at line %s{string rulePos.Line}"
                    None
                    false
                    headLocals
                    headSlots
                    stmts

            if not hasProduce then
                ctx.Warn
                    Codes.EmptyProductionBlock
                    rulePos
                    "interpretation `as do { ... }` block contains no `produce` statements and can never fire"

            Block compiled, maxSlots
        | Production(_, ProdGuarded(bs, e), _) -> guarded true bs e, headSlots
        | Interpretation(_, InterpGuarded(bs, e), _) -> guarded false bs e, headSlots
        | Production(_, ProdWeighted(bs, e), _) ->
            Weighted(
                bs
                |> List.map (fun b ->
                    { Guard = Option.map (checkFloatExpr false "`when` guard") b.Guard
                      Weight = checkFloatExpr false "`weight` expression" b.Weight
                      Successor = succ true b.Successor }),
                Option.map (succ true) e
            ),
            headSlots

    { Left = left
      LeftKind = head.LeftKind
      Pred = pred
      Right = right
      RightKind = head.RightKind
      FrameSlots = frameSlots
      Body = body
      Pos = rulePos }

/// A rule that fires whenever its predecessor matches: later rules without
/// context for the same module can never fire (§4.4, lint).
let private alwaysFires (r: CRule) =
    not r.HasContext
    && r.Pred.Params
       |> Array.forall (function
           | Literal _ -> false
           | _ -> true)
    && match r.Body with
       | Simple _ -> true
       | Block _ -> false
       | Guarded(_, e) -> e.IsSome
       | Weighted(bs, e) -> e.IsSome || bs |> List.exists (fun b -> b.Guard.IsNone)

let private lintUnreachable (ctx: Context) (rules: CRule list) =
    let firing = Dictionary<struct (string * int), CRule>()

    for r in rules do
        if not r.HasContext then
            let key = struct (r.Pred.Name, r.Pred.FlatArity)

            match firing.TryGetValue key with
            | true, first ->
                ctx.Warn
                    Codes.UnreachableRule
                    r.Pos
                    $"this rule never fires: the rule at line %s{string first.Pos.Line} always fires first"
            | _ ->
                if alwaysFires r then
                    firing[key] <- r

let private checkSettings
    (ctx: Context)
    (values: Map<ScalarKey, float * Pos>)
    (vectors: Map<VectorKey, Vec3 * Pos>)
    : Settings =
    let get key =
        values.TryFind key |> Option.map fst

    let isInteger (v: float) = v = System.Math.Floor v && not (System.Double.IsInfinity v)

    let invalid key msg =
        ctx.Error Codes.InvalidSetting (snd values[key]) msg

    let elasticity =
        match get Elasticity with
        | Some v when System.Double.IsFinite v -> v
        | Some v ->
            invalid Elasticity $"`elasticity` must be a finite number, got %s{formatNumber v}"
            defaultSettings.Elasticity
        | None -> defaultSettings.Elasticity

    let tropism =
        match vectors.TryFind Tropism with
        | Some(v, pos) ->
            let text = $"(%s{formatNumber v.X}, %s{formatNumber v.Y}, %s{formatNumber v.Z})"

            if not (System.Double.IsFinite v.X && System.Double.IsFinite v.Y && System.Double.IsFinite v.Z) then
                ctx.Error Codes.InvalidSetting pos $"the components of `tropism` must be finite, got %s{text}"
                defaultSettings.Tropism
            elif v = Vec3.zero then
                ctx.Error Codes.InvalidSetting pos "`tropism` gives a direction, so it can't be the zero vector"
                defaultSettings.Tropism
            else
                v
        | None -> defaultSettings.Tropism

    let derivations =
        match get Derivations with
        | Some v when v >= 0.0 && isInteger v && v <= float System.Int32.MaxValue -> int v
        | Some v ->
            invalid Derivations $"`derivations` must be a non-negative integer, got %s{formatNumber v}"
            0
        | None -> defaultSettings.Derivations

    let taper =
        match get Taper with
        | Some v when v >= 0.0 && v <= 100.0 -> v
        | Some v ->
            invalid Taper $"`taper` is a percentage and must be between 0 and 100, got %s{formatNumber v}"
            defaultSettings.Taper
        | None -> defaultSettings.Taper

    let width =
        match get Width with
        | Some v when v >= 0.0 && System.Double.IsFinite v -> v
        | Some v ->
            invalid Width $"`width` must be a finite, non-negative number, got %s{formatNumber v}"
            defaultSettings.Width
        | None -> defaultSettings.Width

    let time =
        match get Time with
        | Some v when v >= 0.0 && System.Double.IsFinite v -> Some v
        | Some v ->
            invalid Time $"`time` must be a finite, non-negative number, got %s{formatNumber v}"
            defaultSettings.Time
        | None -> defaultSettings.Time

    let widthScale =
        match get WidthScale with
        | Some v when v > 0.0 && System.Double.IsFinite v -> Some v
        | Some v ->
            invalid WidthScale $"`width_scale` must be a finite number greater than 0, got %s{formatNumber v}"
            defaultSettings.WidthScale
        | None -> defaultSettings.WidthScale

    { Derivations = derivations
      Angle = get Angle |> Option.defaultValue defaultSettings.Angle
      Step = get Step |> Option.defaultValue defaultSettings.Step
      Width = width
      Taper = taper
      Tropism = tropism
      Elasticity = elasticity
      Time = time
      WidthScale = widthScale
      // The seed is a run parameter, set by the host (§4.7).
      Seed = defaultSettings.Seed }

/// Intermediate schedule step with `repeat` counts evaluated at prelude source position
/// and `run` group names pending resolution against the rules section.
type private PendingScheduleStep =
    | PRun of name: string * pos: Pos
    | PRepeat of count: int * body: PendingScheduleStep[]

type private PendingSchedule =
    { Init: PendingScheduleStep[]
      RepeatDerivations: PendingScheduleStep[]
      Finalize: PendingScheduleStep[]
      Pos: Pos }

/// Checks a parsed file and compiles it into a model. On success, also
/// returns the warnings.
let check (file: File) : Result<Model * Diagnostic list, Diagnostic list> =
    let modules = collectModules file
    let allDefines = Dictionary<string, Pos>()
    let allFns = Dictionary<string, Pos>()
    let allRecords = Dictionary<string, Pos>()
    let allModuleDecls = Dictionary<string, Pos>()
    let allCurves = Dictionary<string, Pos>()
    let allContours = Dictionary<string, Pos>()
    let allGroups = Dictionary<string, Pos>()
    let allIncludes = Dictionary<string, Pos>()
    let diags = ResizeArray<Diagnostic>()

    let ctx =
        { Modules = modules
          AllDefines = allDefines
          AllFns = allFns
          AllRecords = allRecords
          AllModuleDecls = allModuleDecls
          AllCurves = allCurves
          AllContours = allContours
          AllGroups = allGroups
          AllIncludes = allIncludes
          Diags = diags
          ErrorCount = 0 }

    // Pre-scan `include` surface names so `module` declarations can reject them regardless of order.
    for item in file do
        match item with
        | Include(name, namePos, _, _) ->
            if not (allIncludes.ContainsKey name) then
                allIncludes[name] <- namePos
        | _ -> ()

    // `let`s: unique, and not clashing with modules or built-ins.
    for item in file do
        match item with
        | Let(name, _, pos) ->
            match allDefines.TryGetValue name with
            | true, first ->
                ctx.Error Codes.DuplicateLet pos $"`%s{name}` is already defined (line %s{string first.Line})"
            | _ -> allDefines[name] <- pos

            match modules.TryGetValue name with
            | true, mp ->
                ctx.Error
                    Codes.NamespaceClash
                    pos
                    $"`%s{name}` is used as a module (%s{lineOf mp}) and as a `let` (line %s{string pos.Line})"
            | _ ->
                if Builtins.isBuiltin name then
                    ctx.Error Codes.NamespaceClash pos $"`%s{name}` is a built-in function and can't be a `let`"
        | _ -> ()

    // `fn`s: unique, and not clashing with modules, `let`s, or built-ins.
    for item in file do
        match item with
        | Fn decl ->
            match allFns.TryGetValue decl.Name with
            | true, first ->
                ctx.Error
                    Codes.DuplicateFn
                    decl.NamePos
                    $"function `%s{decl.Name}` is already defined (line %s{string first.Line})"
            | _ ->
                allFns[decl.Name] <- decl.NamePos

                match modules.TryGetValue decl.Name with
                | true, mp ->
                    ctx.Error
                        Codes.NamespaceClash
                        decl.NamePos
                        $"`%s{decl.Name}` is used as a module (%s{lineOf mp}) and as a `fn` (line %s{string decl.NamePos.Line})"
                | _ ->
                    if allDefines.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `let` (line %s{string (allDefines[decl.Name].Line)}) and as a `fn` (line %s{string decl.NamePos.Line})"
                    elif Builtins.isBuiltin decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is a built-in function and can't be a `fn`"
        | _ -> ()

    // `record`s: unique, and not clashing with modules, `let`s, `fn`s, or built-ins.
    for item in file do
        match item with
        | Record decl ->
            match allRecords.TryGetValue decl.Name with
            | true, first ->
                ctx.Error
                    Codes.DuplicateDeclaration
                    decl.NamePos
                    $"record `%s{decl.Name}` is already defined (line %s{string first.Line})"
            | _ ->
                allRecords[decl.Name] <- decl.NamePos

                match modules.TryGetValue decl.Name with
                | true, mp ->
                    ctx.Error
                        Codes.NamespaceClash
                        decl.NamePos
                        $"`%s{decl.Name}` is used as a module (%s{lineOf mp}) and as a `record` (line %s{string decl.NamePos.Line})"
                | _ ->
                    if allDefines.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `let` (line %s{string (allDefines[decl.Name].Line)}) and as a `record` (line %s{string decl.NamePos.Line})"
                    elif allFns.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `fn` (line %s{string (allFns[decl.Name].Line)}) and as a `record` (line %s{string decl.NamePos.Line})"
                    elif Builtins.isBuiltin decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is a built-in function and can't be a `record`"
        | _ -> ()

    // `curve`s: unique, and not clashing with modules, `let`s, `fn`s, `record`s, or built-ins.
    for item in file do
        match item with
        | Curve decl ->
            match allCurves.TryGetValue decl.Name with
            | true, first ->
                ctx.Error
                    Codes.DuplicateDeclaration
                    decl.NamePos
                    $"curve `%s{decl.Name}` is already defined (line %s{string first.Line})"
            | _ ->
                allCurves[decl.Name] <- decl.NamePos

                match modules.TryGetValue decl.Name with
                | true, mp ->
                    ctx.Error
                        Codes.NamespaceClash
                        decl.NamePos
                        $"`%s{decl.Name}` is used as a module (%s{lineOf mp}) and as a `curve` (line %s{string decl.NamePos.Line})"
                | _ ->
                    if allDefines.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `let` (line %s{string (allDefines[decl.Name].Line)}) and as a `curve` (line %s{string decl.NamePos.Line})"
                    elif allFns.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `fn` (line %s{string (allFns[decl.Name].Line)}) and as a `curve` (line %s{string decl.NamePos.Line})"
                    elif allRecords.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `record` (line %s{string (allRecords[decl.Name].Line)}) and as a `curve` (line %s{string decl.NamePos.Line})"
                    elif Builtins.isBuiltin decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is a built-in function and can't be a `curve`"
        | _ -> ()

    // `contour`s: unique, and not clashing with modules, `let`s, `fn`s, `record`s, `curve`s, or built-ins.
    for item in file do
        match item with
        | Contour decl ->
            match allContours.TryGetValue decl.Name with
            | true, first ->
                ctx.Error
                    Codes.DuplicateDeclaration
                    decl.NamePos
                    $"contour `%s{decl.Name}` is already defined (line %s{string first.Line})"
            | _ ->
                allContours[decl.Name] <- decl.NamePos

                match modules.TryGetValue decl.Name with
                | true, mp ->
                    ctx.Error
                        Codes.NamespaceClash
                        decl.NamePos
                        $"`%s{decl.Name}` is used as a module (%s{lineOf mp}) and as a `contour` (line %s{string decl.NamePos.Line})"
                | _ ->
                    if allDefines.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `let` (line %s{string (allDefines[decl.Name].Line)}) and as a `contour` (line %s{string decl.NamePos.Line})"
                    elif allFns.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `fn` (line %s{string (allFns[decl.Name].Line)}) and as a `contour` (line %s{string decl.NamePos.Line})"
                    elif allRecords.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `record` (line %s{string (allRecords[decl.Name].Line)}) and as a `contour` (line %s{string decl.NamePos.Line})"
                    elif allCurves.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `curve` (line %s{string (allCurves[decl.Name].Line)}) and as a `contour` (line %s{string decl.NamePos.Line})"
                    elif Builtins.isBuiltin decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is a built-in function and can't be a `contour`"
        | _ -> ()

    // `group`s: unique, and not clashing with modules, `let`s, `fn`s, `record`s, `curve`s, `contour`s, or built-ins.
    for item in file do
        match item with
        | Group decl ->
            match allGroups.TryGetValue decl.Name with
            | true, first ->
                ctx.Error
                    Codes.DuplicateDeclaration
                    decl.NamePos
                    $"group `%s{decl.Name}` is already defined (line %s{string first.Line})"
            | _ ->
                allGroups[decl.Name] <- decl.NamePos

                match modules.TryGetValue decl.Name with
                | true, mp ->
                    ctx.Error
                        Codes.NamespaceClash
                        decl.NamePos
                        $"`%s{decl.Name}` is used as a module (%s{lineOf mp}) and as a `group` (line %s{string decl.NamePos.Line})"
                | _ ->
                    if allDefines.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `let` (line %s{string (allDefines[decl.Name].Line)}) and as a `group` (line %s{string decl.NamePos.Line})"
                    elif allFns.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `fn` (line %s{string (allFns[decl.Name].Line)}) and as a `group` (line %s{string decl.NamePos.Line})"
                    elif allRecords.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `record` (line %s{string (allRecords[decl.Name].Line)}) and as a `group` (line %s{string decl.NamePos.Line})"
                    elif allCurves.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `curve` (line %s{string (allCurves[decl.Name].Line)}) and as a `group` (line %s{string decl.NamePos.Line})"
                    elif allContours.ContainsKey decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is used as a `contour` (line %s{string (allContours[decl.Name].Line)}) and as a `group` (line %s{string decl.NamePos.Line})"
                    elif Builtins.isBuiltin decl.Name then
                        ctx.Error
                            Codes.NamespaceClash
                            decl.NamePos
                            $"`%s{decl.Name}` is a built-in function and can't be a `group`"
        | _ -> ()

    // `module` declarations: unique, and cannot name turtle/query/`include` or built-in names.
    // Invalid names are NOT recorded in `allModuleDecls` (nor `moduleSchemas` below) so valid uses
    // of those turtle/surface modules don't cascade spurious RP0138/RP0139 errors.
    for item in file do
        match item with
        | ModuleDeclItem decl ->
            if
                turtleNameSet.Contains decl.Name
                || turtleModuleNames.Contains decl.Name
                || queryModuleNames.Contains decl.Name
            then
                ctx.Error
                    Codes.UndeclaredTypedModule
                    decl.NamePos
                    $"cannot declare `module` for predefined turtle or query name `%s{decl.Name}`"
            elif allIncludes.ContainsKey decl.Name then
                ctx.Error
                    Codes.UndeclaredTypedModule
                    decl.NamePos
                    $"cannot declare `module` for `include` surface `%s{decl.Name}` (line %s{string (allIncludes[decl.Name].Line)})"
            elif Builtins.isBuiltin decl.Name then
                ctx.Error
                    Codes.NamespaceClash
                    decl.NamePos
                    $"`%s{decl.Name}` is a built-in function and can't be a `module`"
            else
                match allModuleDecls.TryGetValue decl.Name with
                | true, first ->
                    ctx.Error
                        Codes.DuplicateDeclaration
                        decl.NamePos
                        $"module `%s{decl.Name}` is already declared (line %s{string first.Line})"
                | _ -> allModuleDecls[decl.Name] <- decl.NamePos
        | _ -> ()

    // Modules named like built-in functions.
    for kv in modules do
        match kv.Value with
        | Some pos when isIdentLike kv.Key && Builtins.isBuiltin kv.Key ->
            ctx.Error Codes.NamespaceClash pos $"`%s{kv.Key}` is a built-in function and can't be used as a module"
        | _ -> ()

    // Everything else, in source order: `record`, `module`, `let`, `fn`, `curve`, and `contour`
    // are only visible after definition.
    let records = ResizeArray<RecordSchema>()
    let mutable recordsByName = Map.empty<string, RecordSchema>
    let mutable moduleSchemas = Map.empty<string, ModuleSchema>
    let mutable defines = Map.empty<string, RType * float[]>
    let mutable fnEnv = Map.empty<string, int>
    let mutable fnBuf: CFn[] = [||]
    let mutable fnCount = 0
    let fnValid = ResizeArray<bool>()
    let mutable curveEnv = Map.empty<string, int>
    let mutable curveBuf: CurveDef[] = [||]
    let mutable curveCount = 0
    let curveValid = ResizeArray<bool>()
    let contours = ResizeArray<CustomContourData>()
    let mutable contourEnv = Map.empty<string, CustomContourData>

    let currentEnv () =
        { Records = records
          RecordsByName = recordsByName
          ModuleSchemas = moduleSchemas
          Defines = defines
          FnEnv = fnEnv
          FnBuf = fnBuf
          CurveEnv = curveEnv
          CurveBuf = curveBuf
          ContourEnv = contourEnv }

    let appendFn (compiled: CFn) (isValid: bool) =
        if fnCount = fnBuf.Length then
            let newCap = if fnBuf.Length = 0 then 4 else fnBuf.Length * 2
            let next = Array.zeroCreate<CFn> newCap
            System.Array.Copy(fnBuf, next, fnCount)
            fnBuf <- next

        fnBuf[fnCount] <- compiled
        fnCount <- fnCount + 1
        fnValid.Add isValid

    let appendCurve (compiled: CurveDef) (isValid: bool) =
        if curveCount = curveBuf.Length then
            let newCap = if curveBuf.Length = 0 then 4 else curveBuf.Length * 2
            let next = Array.zeroCreate<CurveDef> newCap
            System.Array.Copy(curveBuf, next, curveCount)
            curveBuf <- next

        curveBuf[curveCount] <- compiled
        curveCount <- curveCount + 1
        curveValid.Add isValid

    let mutable settingsSeen = Map.empty<SettingKey, Pos>
    let mutable scalars = Map.empty<ScalarKey, float * Pos>
    let mutable vectors = Map.empty<VectorKey, Vec3 * Pos>
    let mutable settingsBlock: Pos option = None
    let mutable ignoreList: Pos option = None
    let mutable considerList: Pos option = None
    let mutable axiom: (LString * Pos) option = None
    let mutable firstRule: Pos option = None
    let listed = HashSet<string>()
    let includesSeen = Dictionary<string, Pos>()
    let includes = ResizeArray<IncludeDecl>()
    let productions = ResizeArray<CRule>()
    let interpretations = ResizeArray<CRule>()
    let rawGroups = ResizeArray<GroupDecl * CRule list>()
    let seenGroupNames = HashSet<string>()
    let mutable pendingSchedule: PendingSchedule option = None
    let timedRules = ResizeArray<CTimedRule * (ActualModule * float option list) list * bool>()
    let timedByName = Dictionary<string, CTimedRule>()
    let mutable firstDiscretePos: Pos option = None
    let mutable firstTimedPos: Pos option = None
    let mutable axiomTimedInfo: ((ActualModule * float option list) list * bool * Pos) option = None

    let recordDiscrete p =
        if firstDiscretePos.IsNone then
            firstDiscretePos <- Some p

    let recordTimed p =
        if firstTimedPos.IsNone then
            firstTimedPos <- Some p

    let evalModuleString (what: string) (s: ActualString) =
        let env = currentEnv ()
        let checkedMods = ResizeArray<ActualModule * float option list>()
        let mutable hasCut = false

        let rec walk (elems: ActualString) : Sym list =
            elems
            |> List.collect (function
                | Module m ->
                    match compileContourModule ctx env false Map.empty m with
                    | Some(cargs, tInfo) ->
                        match m.Name, cargs, tInfo with
                        | "Contour", [| CNum id |], None ->
                            checkedMods.Add(m, [ Some id ])
                            [ Mod("Contour", [| id |]) ]
                        | "ContourBlend", [| CNum id1; CNum id2; _ |], Some(ct, tOk) ->
                            let tVal =
                                if tOk && not (exprHasInvalidRef fnValid curveValid ct) then
                                    evalConstFloat ctx curveBuf fnBuf m.Pos what ct |> Option.defaultValue 0.0
                                else
                                    0.0

                            checkedMods.Add(m, [ Some id1; Some id2; Some tVal ])
                            [ Mod("ContourBlend", [| id1; id2; tVal |]) ]
                        | _ ->
                            let zeros = Array.zeroCreate<float> cargs.Length
                            checkedMods.Add(m, List.replicate cargs.Length None)
                            [ Mod(m.Name, zeros) ]
                    | None ->
                        let resolved =
                            m.Args
                            |> List.map (fun arg ->
                                let errsBefore = ctx.ErrorCount
                                let ce, ty = resolveExpr ctx env None false Map.empty m.Pos arg
                                let argOk = ctx.ErrorCount = errsBefore && not (exprHasInvalidRef fnValid curveValid ce)
                                ce, ty, argOk)

                        match env.ModuleSchemas.TryFind m.Name with
                        | Some schema ->
                            if resolved.Length <> schema.Params.Length then
                                ctx.Error
                                    Codes.UndeclaredTypedModule
                                    m.Pos
                                    $"declared module `%s{m.Name}` expects %s{string schema.Params.Length} argument(s), got %s{string resolved.Length}"

                                checkedMods.Add(m, [])
                                [ Mod(m.Name, Array.zeroCreate schema.FlatArity) ]
                            else
                                let flat = Array.zeroCreate<float> schema.FlatArity
                                let scalarVals = ResizeArray<float option>()

                                for i = 0 to schema.Params.Length - 1 do
                                    let ce, ty, argOk = resolved[i]
                                    let ps = schema.Params[i]

                                    if ty <> ps.Type then
                                        ctx.Error
                                            Codes.TypeMismatch
                                            m.Pos
                                            $"argument %s{string (i + 1)} of module `%s{m.Name}` expects `%s{typeNameOf env.Records ps.Type}`, got `%s{typeNameOf env.Records ty}`"

                                        scalarVals.Add None
                                    elif not argOk then
                                        scalarVals.Add None
                                    else
                                        let ok = evalConstInto ctx curveBuf fnBuf m.Pos what flat ps.SlotOffset ce

                                        if ps.Type = TFloat then
                                            scalarVals.Add(if ok then Some flat[ps.SlotOffset] else None)
                                        else
                                            scalarVals.Add None

                                checkedMods.Add(m, List.ofSeq scalarVals)
                                [ Mod(m.Name, flat) ]
                        | None ->
                            match ctx.AllModuleDecls.TryGetValue m.Name with
                            | true, declPos ->
                                ctx.Error
                                    Codes.UsedBeforeDefinition
                                    m.Pos
                                    $"module `%s{m.Name}` is used before its `module` declaration (line %s{string declPos.Line})"
                            | false, _ -> ()

                            let vals =
                                resolved
                                |> List.map (fun (ce, ty, argOk) ->
                                    if ty <> TFloat then
                                        ctx.Error
                                            Codes.UndeclaredTypedModule
                                            m.Pos
                                            $"module `%s{m.Name}` must be declared with `module %s{m.Name}(...);` to carry `%s{typeNameOf env.Records ty}` arguments"

                                        None
                                    elif not argOk then
                                        None
                                    else
                                        evalConstFloat ctx curveBuf fnBuf m.Pos what ce)

                            checkedMods.Add(m, vals)
                            [ Mod(m.Name, vals |> List.map (Option.defaultValue 0.0) |> Array.ofList) ]
                | Branch b -> Push :: walk b @ [ Pop ]
                | ActualElem.Cut ->
                    hasCut <- true
                    [ Sym.Cut ])

        let syms = walk s |> Array.ofList
        syms, List.ofSeq checkedMods, hasCut

    for item in file do
        match firstRule, item with
        | Some r,
          (Settings(_, p)
          | Let(_, _, p)
          | Fn { Pos = p }
          | Record { Pos = p }
          | ModuleDeclItem { Pos = p }
          | Curve { Pos = p }
          | Contour { Pos = p }
          | Schedule { Pos = p }
          | Include(_, _, _, p)
          | Ignore(_, p)
          | Consider(_, p)
          | Axiom(_, p)) ->
            ctx.Error
                Codes.DeclarationAfterRules
                p
                $"declaration after rules: `settings`, `record`, `module`, `let`, `fn`, `curve`, `contour`, `schedule`, `include`, `ignore:`, `consider:` and `axiom:` must come before the first rule or `group` (line %s{string r.Line})"
        | _ -> ()

        match item with
        | Settings(entries, pos) ->
            match settingsBlock with
            | Some first ->
                ctx.Error Codes.DuplicateSettings pos $"there is already a `settings` block (line %s{string first.Line})"
            | None ->
                settingsBlock <- Some pos
                let env = currentEnv ()

                for entry in entries do
                    let key = SettingEntry.key entry
                    let pos = SettingEntry.pos entry
                    let what = $"`%s{SettingKey.name key}`"

                    let evalScalarSetting e =
                        let errsBefore = ctx.ErrorCount
                        let ce, ty = resolveExpr ctx env None false Map.empty pos e

                        if ty <> TFloat then
                            ctx.Error
                                Codes.TypeMismatch
                                pos
                                $"%s{what} expects `float`, got `%s{typeNameOf env.Records ty}`"

                            None
                        elif ctx.ErrorCount <> errsBefore || exprHasInvalidRef fnValid curveValid ce then
                            None
                        else
                            evalConstFloat ctx curveBuf fnBuf pos what ce

                    match key with
                    | ScalarKey Derivations -> recordDiscrete pos
                    | ScalarKey Time -> recordTimed pos
                    | _ -> ()

                    match settingsSeen.TryFind key with
                    | Some first ->
                        ctx.Error Codes.DuplicateSetting pos $"%s{what} is already set (line %s{string first.Line})"
                    | None ->
                        settingsSeen <- settingsSeen.Add(key, pos)

                        match entry with
                        | ScalarEntry(k, e, _) ->
                            match evalScalarSetting e with
                            | Some v -> scalars <- scalars.Add(k, (v, pos))
                            | None -> ()
                        | VectorEntry(k, x, y, z, _) ->
                            let before = ctx.ErrorCount

                            match evalScalarSetting x, evalScalarSetting y, evalScalarSetting z with
                            | Some x, Some y, Some z when ctx.ErrorCount = before ->
                                vectors <- vectors.Add(k, (Vec3.create x y z, pos))
                            | _ -> ()
                        | VectorExprEntry(k, e, _) ->
                            let before = ctx.ErrorCount
                            let ce, ty = resolveExpr ctx env None false Map.empty pos e

                            if ty <> TVec3 then
                                ctx.Error
                                    Codes.TypeMismatch
                                    pos
                                    $"%s{what} expects `Vec3` or a `(x, y, z)` vector, got `%s{typeNameOf env.Records ty}`"
                            elif ctx.ErrorCount = before && not (exprHasInvalidRef fnValid curveValid ce) then
                                let dst = Array.zeroCreate<float> 3

                                if evalConstInto ctx curveBuf fnBuf pos what dst 0 ce then
                                    vectors <- vectors.Add(k, (Vec3.create dst[0] dst[1] dst[2], pos))
        | Record decl ->
            if not (recordsByName.ContainsKey decl.Name) then
                let seenFields = HashSet<string>()
                let fieldInfos = ResizeArray<RecordFieldInfo>()
                let mutable fieldsByName = Map.empty<string, RecordFieldInfo>
                let mutable slotOffset = 0
                let mutable overflowReported = false

                for f in decl.Fields do
                    if not (seenFields.Add f.Name) then
                        ctx.Error
                            Codes.UnknownField
                            f.NamePos
                            $"duplicate field `%s{f.Name}` in `record %s{decl.Name}`"
                    else
                        let fType =
                            resolveTypeRef ctx recordsByName (Some decl.Name) f.Type
                            |> Option.defaultValue TFloat

                        let fWidth = slotCountOf records fType

                        let effOffset =
                            match addSlotsCapped MaxFlatSlots slotOffset fWidth with
                            | Some nextOff ->
                                let off = slotOffset
                                slotOffset <- nextOff
                                off
                            | None ->
                                if not overflowReported then
                                    overflowReported <- true

                                    ctx.Error
                                        Codes.FlatSlotLimitExceeded
                                        f.Pos
                                        $"record `%s{decl.Name}` exceeds maximum of %s{string MaxFlatSlots} flat float slots"

                                0

                        let fi =
                            { Name = f.Name
                              Type = fType
                              SlotOffset = effOffset
                              SlotCount = fWidth }

                        fieldInfos.Add fi
                        fieldsByName <- fieldsByName.Add(f.Name, fi)

                let totalSlots = if overflowReported then MaxFlatSlots else max 1 slotOffset

                let schema =
                    { Id = records.Count
                      Name = decl.Name
                      Fields = fieldInfos.ToArray()
                      FieldsByName = fieldsByName
                      SlotCount = totalSlots }

                records.Add schema
                recordsByName <- recordsByName.Add(decl.Name, schema)
        | ModuleDeclItem decl ->
            if not (moduleSchemas.ContainsKey decl.Name) then
                let paramInfos = ResizeArray<ModuleParamSchema>()
                let mutable slotOffset = 0
                let mutable overflowReported = false

                for tyRef in decl.ParamTypes do
                    let pType = resolveTypeRef ctx recordsByName None tyRef |> Option.defaultValue TFloat
                    let pWidth = slotCountOf records pType

                    let effOffset =
                        match addSlotsCapped MaxFlatSlots slotOffset pWidth with
                        | Some nextOff ->
                            let off = slotOffset
                            slotOffset <- nextOff
                            off
                        | None ->
                            if not overflowReported then
                                overflowReported <- true

                                ctx.Error
                                    Codes.FlatSlotLimitExceeded
                                    decl.Pos
                                    $"module `%s{decl.Name}` exceeds maximum of %s{string MaxFlatSlots} flat float slots"

                            0

                    paramInfos.Add
                        { Type = pType
                          SlotOffset = effOffset
                          SlotCount = pWidth }

                if allModuleDecls.ContainsKey decl.Name then
                    let schema =
                        { Name = decl.Name
                          Params = paramInfos.ToArray()
                          FlatArity = if overflowReported then MaxFlatSlots else max 1 slotOffset }

                    moduleSchemas <- moduleSchemas.Add(decl.Name, schema)
        | Let(name, e, pos) ->
            if not (defines.ContainsKey name) then
                let env = currentEnv ()
                let before = ctx.ErrorCount
                let ce, ty = resolveExpr ctx env None false Map.empty pos e
                let w = slotCountOf records ty
                let dst = Array.zeroCreate<float> w

                if ctx.ErrorCount = before && not (exprHasInvalidRef fnValid curveValid ce) then
                    evalConstInto ctx curveBuf fnBuf pos $"`let %s{name}`" dst 0 ce |> ignore

                // On error, still define the name with its inferred type so it doesn't cascade.
                defines <- defines.Add(name, (ty, dst))
        | Fn decl ->
            if not (fnEnv.ContainsKey decl.Name) then
                let fnErrsBefore = ctx.ErrorCount
                let paramLocals = Dictionary<string, LocalBinding>()
                let paramTypes = ResizeArray<RType>()
                let mutable paramSlots = 0
                let mutable paramCapReported = false

                for p in decl.Params do
                    let pName, pPos = p.Name, p.NamePos

                    let pType =
                        match p.Type with
                        | None -> TFloat
                        | Some tyRef -> resolveTypeRef ctx recordsByName None tyRef |> Option.defaultValue TFloat

                    let pWidth = slotCountOf records pType
                    paramTypes.Add pType

                    let off =
                        match addSlotsCapped MaxFlatSlots paramSlots pWidth with
                        | Some nextSlots ->
                            let o = paramSlots
                            paramSlots <- nextSlots
                            o
                        | None ->
                            if not paramCapReported then
                                paramCapReported <- true

                                ctx.Error
                                    Codes.FlatSlotLimitExceeded
                                    pPos
                                    $"`fn %s{decl.Name}` parameters exceed maximum of %s{string MaxFlatSlots} flat float slots"

                            0

                    if paramLocals.ContainsKey pName then
                        ctx.Error
                            Codes.DuplicateParameter
                            pPos
                            $"parameter `%s{pName}` appears more than once in `fn %s{decl.Name}`"
                    else
                        checkLocalNamespaceClash ctx "parameter" pName pPos

                        paramLocals[pName] <-
                            { SlotOffset = off
                              SlotCount = pWidth
                              Type = pType
                              IsMut = false
                              Kind = "parameter" }

                let effParamSlots = if paramCapReported then MaxFlatSlots else paramSlots
                let env = currentEnv ()
                let localMap = paramLocals |> Seq.map (fun kv -> kv.Key, kv.Value) |> Map.ofSeq

                let body, retType, frameSlots =
                    match decl.Body with
                    | FnExprBody bodyExpr ->
                        let ce, rTy = resolveExpr ctx env (Some decl.Name) false localMap decl.Pos bodyExpr
                        Choice1Of2 ce, rTy, effParamSlots
                    | FnBlockBody stmts ->
                        let compiled, maxSlots, retTyOpt, _ =
                            compileBlock
                                ctx
                                env
                                FnBlockKind
                                None
                                $"`fn %s{decl.Name}`"
                                (Some decl.Name)
                                false
                                localMap
                                effParamSlots
                                stmts

                        if not (definiteReturn stmts) then
                            ctx.Error
                                Codes.InvalidControlFlow
                                decl.Pos
                                $"`fn %s{decl.Name}` does not return a value on all code paths"

                        Choice2Of2 compiled, defaultArg retTyOpt TFloat, maxSlots

                let idx = fnCount
                let retSlots = slotCountOf records retType

                let callsInvalid =
                    match body with
                    | Choice1Of2 ce -> exprHasInvalidRef fnValid curveValid ce
                    | Choice2Of2 stmts -> stmtsHaveInvalidRef fnValid curveValid stmts

                let isFnValid = (ctx.ErrorCount = fnErrsBefore) && not callsInvalid

                appendFn
                    { Name = decl.Name
                      ParamTypes = paramTypes.ToArray()
                      ParamFlatSlots = effParamSlots
                      ReturnType = retType
                      ReturnSlots = retSlots
                      FrameSlots = frameSlots
                      Body = body
                      Pos = decl.Pos }
                    isFnValid

                fnEnv <- fnEnv.Add(decl.Name, idx)
        | Curve decl ->
            if not (curveEnv.ContainsKey decl.Name) then
                let env = currentEnv ()
                let errsBefore = ctx.ErrorCount
                let knotVals = ResizeArray<struct (float * float)>(decl.Knots.Length)
                let mutable allEvalOk = true

                for xExpr, yExpr, pairPos in decl.Knots do
                    let evalCoord (coordName: string) (e: Expr) =
                        let b = ctx.ErrorCount
                        let ce, ty = resolveExpr ctx env None false Map.empty pairPos e

                        if ty <> TFloat then
                            ctx.Error
                                Codes.TypeMismatch
                                (exprPos pairPos e)
                                $"%s{coordName} coordinate in `curve %s{decl.Name}` must be `float`, got `%s{typeNameOf records ty}`"

                            None
                        elif ctx.ErrorCount <> b || exprHasInvalidRef fnValid curveValid ce then
                            None
                        else
                            evalConstFloat ctx curveBuf fnBuf pairPos $"`curve %s{decl.Name}`" ce

                    match evalCoord "x" xExpr, evalCoord "y" yExpr with
                    | Some x, Some y -> knotVals.Add(struct (x, y))
                    | _ -> allEvalOk <- false

                let idx = curveCount

                let dummyCurve: CurveDef =
                    { Name = decl.Name
                      X = [| 0.0; 1.0 |]
                      Y = [| 0.0; 0.0 |]
                      M = [| 0.0; 0.0 |] }

                if allEvalOk && ctx.ErrorCount = errsBefore then
                    match Spline.buildCurve decl.Name (knotVals.ToArray()) with
                    | Ok curveDef -> appendCurve curveDef true
                    | Error msg ->
                        ctx.Error Codes.InvalidCurve decl.Pos msg
                        appendCurve dummyCurve false
                else
                    if decl.Knots.Length < Spline.MinCurveKnots || decl.Knots.Length > Spline.MaxCurveKnots then
                        ctx.Error
                            Codes.InvalidCurve
                            decl.Pos
                            $"curve `%s{decl.Name}` requires between %s{string Spline.MinCurveKnots} and %s{string Spline.MaxCurveKnots} knots, got %s{string decl.Knots.Length}"

                    appendCurve dummyCurve false

                curveEnv <- curveEnv.Add(decl.Name, idx)
        | Contour decl ->
            if not (contourEnv.ContainsKey decl.Name) then
                let env = currentEnv ()
                let errsBefore = ctx.ErrorCount
                let ptVals = ResizeArray<struct (float * float)>(decl.Points.Length)
                let mutable allEvalOk = true

                for xExpr, yExpr, pairPos in decl.Points do
                    let evalCoord (coordName: string) (e: Expr) =
                        let b = ctx.ErrorCount
                        let ce, ty = resolveExpr ctx env None false Map.empty pairPos e

                        if ty <> TFloat then
                            ctx.Error
                                Codes.TypeMismatch
                                (exprPos pairPos e)
                                $"%s{coordName} coordinate in `contour %s{decl.Name}` must be `float`, got `%s{typeNameOf records ty}`"

                            None
                        elif ctx.ErrorCount <> b || exprHasInvalidRef fnValid curveValid ce then
                            None
                        else
                            evalConstFloat ctx curveBuf fnBuf pairPos $"`contour %s{decl.Name}`" ce

                    match evalCoord "x" xExpr, evalCoord "y" yExpr with
                    | Some x, Some y -> ptVals.Add(struct (x, y))
                    | _ -> allEvalOk <- false

                let dummyContour: CustomContourData =
                    { Id = contours.Count
                      Name = decl.Name
                      Closed = decl.Closed
                      Points = [||]
                      Lut = [||]
                      TotalLength = 1.0
                      MaxDiamL = 1.0
                      MaxDiamU = 1.0 }

                if allEvalOk && ctx.ErrorCount = errsBefore then
                    match Spline.buildContour contours.Count decl.Name decl.Closed (ptVals.ToArray()) with
                    | Ok cData ->
                        contours.Add cData
                        contourEnv <- contourEnv.Add(decl.Name, cData)
                    | Error msg ->
                        ctx.Error Codes.InvalidContour decl.Pos msg
                        contourEnv <- contourEnv.Add(decl.Name, dummyContour)
                else
                    let minPts =
                        if decl.Closed then
                            Spline.MinClosedContourPoints
                        else
                            Spline.MinOpenContourPoints

                    if decl.Points.Length < minPts || decl.Points.Length > Spline.MaxContourPoints then
                        ctx.Error
                            Codes.InvalidContour
                            decl.Pos
                            $"contour `%s{decl.Name}` requires between %s{string minPts} and %s{string Spline.MaxContourPoints} points, got %s{string decl.Points.Length}"

                    contourEnv <- contourEnv.Add(decl.Name, dummyContour)
        | Schedule decl ->
            recordDiscrete decl.Pos

            match pendingSchedule with
            | Some first ->
                ctx.Error
                    Codes.DuplicateDeclaration
                    decl.Pos
                    $"there is already a `schedule` block (line %s{string first.Pos.Line})"
            | None ->
                let env = currentEnv ()

                let rec checkSchedStmts (stmts: ScheduleStmt list) : PendingScheduleStep[] =
                    stmts
                    |> List.map (function
                        | RunGroup(name, pos) -> PRun(name, pos)
                        | RepeatBlock(countExpr, body, pos) ->
                            let errsBefore = ctx.ErrorCount
                            let ce, ty = resolveExpr ctx env None false Map.empty pos countExpr

                            let count =
                                if ty <> TFloat then
                                    ctx.Error
                                        Codes.TypeMismatch
                                        (exprPos pos countExpr)
                                        $"`repeat` count in `schedule` must be `float`, got `%s{typeNameOf records ty}`"

                                    0
                                elif ctx.ErrorCount <> errsBefore || exprHasInvalidRef fnValid curveValid ce then
                                    0
                                else
                                    match evalConstFloat ctx curveBuf fnBuf pos "`schedule` repeat count" ce with
                                    | None -> 0
                                    | Some v ->
                                        if
                                            System.Double.IsFinite v
                                            && System.Math.Floor v = v
                                            && v >= 0.0
                                            && v <= float System.Int32.MaxValue
                                        then
                                            int v
                                        else
                                            ctx.Error
                                                Codes.InvalidSchedule
                                                pos
                                                $"`repeat` count in `schedule` must be a finite non-negative integer <= %s{string System.Int32.MaxValue}, got %s{formatNumber v}"

                                            0

                            PRepeat(count, checkSchedStmts body))
                    |> Array.ofList

                let initSteps = decl.Init |> Option.map checkSchedStmts |> Option.defaultValue [||]
                let repSteps = checkSchedStmts decl.RepeatDerivations
                let finSteps = decl.Finalize |> Option.map checkSchedStmts |> Option.defaultValue [||]

                pendingSchedule <-
                    Some
                        { Init = initSteps
                          RepeatDerivations = repSteps
                          Finalize = finSteps
                          Pos = decl.Pos }
        | Group decl ->
            if firstRule.IsNone then
                firstRule <- Some decl.Pos

            recordDiscrete decl.Pos
            let env = currentEnv ()
            let compiledRules = decl.Rules |> List.map (compileRule ctx env (Some decl.Dir))

            if seenGroupNames.Add decl.Name then
                rawGroups.Add(decl, compiledRules)
        | Ignore(names, pos) ->
            match ignoreList, considerList with
            | Some first, _ ->
                ctx.Error Codes.DuplicateIgnore pos $"there is already an `ignore:` list (line %s{string first.Line})"
            | None, Some other ->
                ctx.Error
                    Codes.IgnoreAndConsider
                    pos
                    $"a file can't have both `ignore:` and `consider:`; there is already a `consider:` list (line %s{string other.Line})"
            | None, None ->
                ignoreList <- Some pos

                for n, _ in names do
                    listed.Add n |> ignore
        | Consider(names, pos) ->
            match considerList, ignoreList with
            | Some first, _ ->
                ctx.Error Codes.DuplicateConsider pos $"there is already a `consider:` list (line %s{string first.Line})"
            | None, Some other ->
                ctx.Error
                    Codes.IgnoreAndConsider
                    pos
                    $"a file can't have both `ignore:` and `consider:`; there is already an `ignore:` list (line %s{string other.Line})"
            | None, None ->
                considerList <- Some pos

                for n, _ in names do
                    listed.Add n |> ignore
        | Axiom(a, pos) ->
            match axiom with
            | Some(_, first) -> ctx.Error Codes.DuplicateAxiom pos $"the axiom is already set (line %s{string first.Line})"
            | None ->
                let syms, mods, hasCut = evalModuleString "`axiom:`" a
                axiom <- Some(syms, pos)
                axiomTimedInfo <- Some(mods, hasCut, pos)
        | RuleItem r ->
            if firstRule.IsNone then
                firstRule <- Some(Rule.pos r)

            let compiled = compileRule ctx (currentEnv ()) None r

            match r with
            | Production _ ->
                recordDiscrete (Rule.pos r)
                productions.Add compiled
            | Interpretation _ -> interpretations.Add compiled
        | Include(name, namePos, path, pos) ->
            if isInvalidIncludeName name then
                ctx.Error
                    Codes.InvalidIncludeName
                    namePos
                    $"`%s{name}` is reserved or predefined and can't be an `include` surface name"
            else
                match includesSeen.TryGetValue name with
                | true, first ->
                    ctx.Error
                        Codes.DuplicateInclude
                        namePos
                        $"surface `%s{name}` is already included (line %s{string first.Line})"
                | false, _ ->
                    includesSeen[name] <- namePos
                    includes.Add { Name = name; Path = path; Pos = pos }
        | TimedRuleItem r ->
            if firstRule.IsNone then
                firstRule <- Some r.Pos

            recordTimed r.Pos

            let badTimedSchema =
                match moduleSchemas.TryFind r.Name with
                | Some s -> s.Params.Length <> 1 || s.Params[0].Type <> TFloat
                | None -> false

            if r.Name = "Contour" || r.Name = "ContourBlend" then
                ctx.Error
                    Codes.InvalidContour
                    r.NamePos
                    $"`%s{r.Name}` cannot be the predecessor of an `at` production"
            elif turtleModuleNames.Contains r.Name then
                ctx.Error
                    Codes.InvalidTimedModule
                    r.NamePos
                    $"turtle symbol `%s{r.Name}` cannot be the predecessor of an `at` production"
            elif queryModuleNames.Contains r.Name then
                ctx.Error
                    Codes.InvalidTimedModule
                    r.NamePos
                    $"query module `%s{r.Name}` cannot be the predecessor of an `at` production"
            elif badTimedSchema then
                ctx.Error
                    Codes.InvalidTimedModule
                    r.NamePos
                    $"timed module `%s{r.Name}` must have a single `float` age parameter"

            let env = currentEnv ()
            let errsBefore = ctx.ErrorCount
            let cAge, ageTy = resolveExpr ctx env None false Map.empty r.Pos r.TerminalAge

            let betaOpt =
                if ageTy <> TFloat then
                    ctx.Error
                        Codes.TypeMismatch
                        r.Pos
                        $"terminal age for `%s{r.Name}` must be `float`, got `%s{typeNameOf records ageTy}`"

                    None
                elif ctx.ErrorCount <> errsBefore || exprHasInvalidRef fnValid curveValid cAge then
                    None
                else
                    evalConstFloat ctx curveBuf fnBuf r.Pos $"`%s{r.Name} at ...`" cAge

            let beta =
                match betaOpt with
                | Some b ->
                    if not (System.Double.IsFinite b) || b <= 0.0 then
                        ctx.Error
                            Codes.InvalidTimedAge
                            r.Pos
                            $"terminal age for `%s{r.Name}` must be finite and greater than 0, got %s{formatNumber b}"

                    b
                | None -> 0.0

            let succSyms, succMods, succHasCut =
                evalModuleString $"the successor of `%s{r.Name} at ...`" r.Successor

            let compiled: CTimedRule =
                { Name = r.Name
                  TerminalAge = beta
                  Successor = succSyms
                  Pos = r.Pos }

            match timedByName.TryGetValue r.Name with
            | true, first ->
                ctx.Error
                    Codes.DuplicateTimedRule
                    r.NamePos
                    $"there is already an `at` production for `%s{r.Name}` (line %s{string first.Pos.Line})"
            | _ -> timedByName[r.Name] <- compiled

            timedRules.Add(compiled, succMods, succHasCut)

    let isMixed = firstTimedPos.IsSome && firstDiscretePos.IsSome
    let isTimed = firstTimedPos.IsSome && not isMixed

    if isMixed then
        let conflictPos = max firstTimedPos.Value firstDiscretePos.Value

        ctx.Error
            Codes.MixedTimedAndDiscrete
            conflictPos
            "cannot mix timed (`at`, `time`) and discrete (`->`, `derivations`) constructs in the same model"
    elif isTimed then
        let checkTimedMods
            (inAxiom: bool)
            (sitePos: Pos)
            (hasCut: bool)
            (mods: (ActualModule * float option list) list)
            =
            if hasCut then
                ctx.Error
                    Codes.InvalidTimedModule
                    sitePos
                    "the cut `%` cannot appear in a timed `axiom:` or `at` successor"

            for m, vals in mods do
                if queryModuleNames.Contains m.Name then
                    ctx.Error
                        Codes.InvalidTimedModule
                        m.Pos
                        $"query module `%s{m.Name}` cannot appear in a timed model"
                elif not (turtleModuleNames.Contains m.Name) then
                    let badTypedSchema =
                        match moduleSchemas.TryFind m.Name with
                        | Some s -> s.Params.Length <> 1 || s.Params[0].Type <> TFloat
                        | None -> false

                    if badTypedSchema then
                        ctx.Error
                            Codes.InvalidTimedModule
                            m.Pos
                            $"timed module `%s{m.Name}` must have a single `float` age parameter"
                    elif m.Args.Length <> 1 then
                        ctx.Error
                            Codes.InvalidTimedModule
                            m.Pos
                            $"timed module `%s{m.Name}` must have arity 1 (its `float` age parameter), got %s{string m.Args.Length}"
                    else
                        match vals with
                        | [ Some tau ] ->
                            if not (System.Double.IsFinite tau) then
                                ctx.Error
                                    Codes.InvalidTimedAge
                                    m.Pos
                                    $"age of `%s{m.Name}` must be finite, got %s{formatNumber tau}"
                            elif tau < 0.0 then
                                ctx.Error
                                    Codes.InvalidTimedAge
                                    m.Pos
                                    $"age of `%s{m.Name}` must be non-negative, got %s{formatNumber tau}"
                            else
                                match timedByName.TryGetValue m.Name with
                                | true, rule when System.Double.IsFinite rule.TerminalAge && rule.TerminalAge > 0.0 ->
                                    let beta = rule.TerminalAge

                                    if inAxiom && tau > beta then
                                        ctx.Error
                                            Codes.InvalidTimedAge
                                            m.Pos
                                            $"initial age of `%s{m.Name}` in `axiom:` must satisfy 0 <= tau <= %s{formatNumber beta}, got %s{formatNumber tau}"
                                    elif not inAxiom && tau >= beta then
                                        ctx.Error
                                            Codes.InvalidTimedAge
                                            m.Pos
                                            $"successor age of `%s{m.Name}` must satisfy 0 <= alpha < %s{formatNumber beta} (ABOP C2), got %s{formatNumber tau}"
                                | _ -> ()
                        | _ -> ()

        match axiomTimedInfo with
        | Some(mods, hasCut, axPos) -> checkTimedMods true axPos hasCut mods
        | None -> ()

        for rule, succMods, succHasCut in timedRules do
            checkTimedMods false rule.Pos succHasCut succMods

        for item in file do
            match item with
            | Ignore(names, _)
            | Consider(names, _) ->
                for n, p in names do
                    if queryModuleNames.Contains n then
                        ctx.Error
                            Codes.InvalidTimedModule
                            p
                            $"query module `%s{n}` cannot appear in a timed model"
            | RuleItem r ->
                for m in headModules (Rule.head r) do
                    if queryModuleNames.Contains m.Name then
                        ctx.Error
                            Codes.InvalidTimedModule
                            m.Pos
                            $"query module `%s{m.Name}` cannot appear in a timed model"

                for s in successors r do
                    for m in actualModules s do
                        if queryModuleNames.Contains m.Name then
                            ctx.Error
                                Codes.InvalidTimedModule
                                m.Pos
                                $"query module `%s{m.Name}` cannot appear in a timed model"
            | _ -> ()

    if not isTimed then
        let checkQueryArity (name: string) (arity: int) (pos: Pos) =
            if queryModuleNames.Contains name && arity <> 3 then
                ctx.Error
                    Codes.InvalidQueryArity
                    pos
                    $"query module `%s{name}` must have arity 3, got %s{string arity}"

        for item in file do
            match item with
            | Axiom(a, _) ->
                for m in actualModules a do
                    checkQueryArity m.Name m.Args.Length m.Pos
            | RuleItem(Production(h, _, _) as r) ->
                for m in headModules h do
                    checkQueryArity m.Name m.Params.Length m.Pos

                for m in ruleChildModules r do
                    checkQueryArity m.Name m.Params.Length m.Pos

                for s in successors r do
                    for m in actualModules s do
                        checkQueryArity m.Name m.Args.Length m.Pos
            | Group g ->
                for r in g.Rules do
                    for m in headModules (Rule.head r) do
                        checkQueryArity m.Name m.Params.Length m.Pos

                    for m in ruleChildModules r do
                        checkQueryArity m.Name m.Params.Length m.Pos

                    for s in successors r do
                        for m in actualModules s do
                            checkQueryArity m.Name m.Args.Length m.Pos
            | RuleItem(Interpretation(h, _, _) as r) ->
                for e in h.Left do
                    match e with
                    | LModule m -> checkQueryArity m.Name m.Params.Length m.Pos
                    | LAny -> ()

                if queryModuleNames.Contains h.Pred.Name then
                    ctx.Error
                        Codes.QueryNotAllowed
                        h.Pred.Pos
                        $"query module `%s{h.Pred.Name}` cannot be the predecessor of an `as` interpretation rule"

                for m in rightModules h.Right do
                    if queryModuleNames.Contains m.Name then
                        ctx.Error
                            Codes.QueryNotAllowed
                            m.Pos
                            $"query module `%s{m.Name}` cannot appear in the right context of an `as` interpretation rule"

                for s in successors r do
                    for m in actualModules s do
                        if queryModuleNames.Contains m.Name then
                            ctx.Error
                                Codes.QueryNotAllowed
                                m.Pos
                                $"query module `%s{m.Name}` cannot appear in an `as` interpretation successor"
            | _ -> ()

    let checkedSettings =
        let s = checkSettings ctx scalars vectors

        if isTimed then
            { s with Time = Some(defaultArg s.Time 0.0) }
        else
            s

    let context =
        if considerList.IsSome then
            ConsiderList(Set.ofSeq listed)
        else
            IgnoreList(Set.ofSeq listed)

    // Assemble compiled `group`s with resolved local-or-inherited context filters and sequential rule offsets.
    let groupIndexByName = Dictionary<string, int>()
    let mutable nextRuleOffset = 0

    let compiledGroups =
        [| for idx = 0 to rawGroups.Count - 1 do
               let decl, rules = rawGroups[idx]
               groupIndexByName[decl.Name] <- idx

               let gContext =
                   match decl.Filter with
                   | Some(GroupIgnore(names, _)) -> IgnoreList(names |> List.map fst |> Set.ofList)
                   | Some(GroupConsider(names, _)) -> ConsiderList(names |> List.map fst |> Set.ofList)
                   | None -> context

               let offset = nextRuleOffset
               nextRuleOffset <- nextRuleOffset + rules.Length

               yield
                   { Name = decl.Name
                     Dir = decl.Dir
                     Context = gContext
                     Rules = rules
                     RuleIndexOffset = offset
                     Pos = decl.Pos } |]

    // Strict `group` / `schedule` coupling (`v1.0-P1` §7.1, RP0137).
    let hasGroups = compiledGroups.Length > 0
    let hasSchedule = pendingSchedule.IsSome

    if hasGroups && not hasSchedule then
        ctx.Error
            Codes.InvalidSchedule
            compiledGroups[0].Pos
            "file declares `group` blocks without a `schedule { ... }` block"

    if (hasGroups || hasSchedule) && productions.Count > 0 then
        for r in productions do
            ctx.Error
                Codes.InvalidSchedule
                r.Pos
                "ungrouped `->` productions are not allowed in a scheduled file; move this rule into a `group` block"

    // Resolve `schedule` group references, emit static `RP0308` before pruning `repeat 0`,
    // and prune `SRepeat(0, _)` and recursively empty `SRepeat` blocks at compile time (§7.4).
    let compiledSchedule =
        match pendingSchedule with
        | None -> None
        | Some sched ->
            let referencedGroups = HashSet<int>()

            let rec resolveSteps (steps: PendingScheduleStep[]) : CScheduleStep[] =
                steps
                |> Array.choose (function
                    | PRun(name, pos) ->
                        match groupIndexByName.TryGetValue name with
                        | true, gIdx ->
                            referencedGroups.Add gIdx |> ignore
                            Some(SRun gIdx)
                        | false, _ ->
                            ctx.Error Codes.InvalidSchedule pos $"unknown group `%s{name}` in `schedule`"
                            None
                    | PRepeat(count, body) -> Some(SRepeat(count, resolveSteps body)))

            let rawInit = resolveSteps sched.Init
            let rawRepeat = resolveSteps sched.RepeatDerivations
            let rawFinalize = resolveSteps sched.Finalize

            for i = 0 to compiledGroups.Length - 1 do
                if not (referencedGroups.Contains i) then
                    let g = compiledGroups[i]

                    ctx.Warn
                        Codes.UnusedGroup
                        g.Pos
                        $"group `%s{g.Name}` is declared but never referenced in `schedule`"

            let rec pruneSteps (steps: CScheduleStep[]) : CScheduleStep[] =
                steps
                |> Array.choose (function
                    | SRun _ as s -> Some s
                    | SRepeat(0, _) -> None
                    | SRepeat(n, body) ->
                        let pruned = pruneSteps body
                        if pruned.Length = 0 then None else Some(SRepeat(n, pruned)))

            Some
                { Init = pruneSteps rawInit
                  RepeatDerivations = pruneSteps rawRepeat
                  Finalize = pruneSteps rawFinalize }

    if axiom.IsNone then
        diags.Add(Diagnostic.error Codes.MissingAxiom None "missing `axiom:`")

    lintUnreachable ctx (List.ofSeq productions)
    lintUnreachable ctx (List.ofSeq interpretations)

    for g in compiledGroups do
        lintUnreachable ctx g.Rules

    let all = diags |> List.ofSeq |> List.sortBy (fun d -> d.Pos)

    if all |> List.exists Diagnostic.isError then
        Error all
    else
        let compiledFunctions =
            if fnCount = 0 then [||]
            elif fnCount = fnBuf.Length then fnBuf
            else Array.sub fnBuf 0 fnCount

        let compiledCurves =
            if curveCount = 0 then [||]
            elif curveCount = curveBuf.Length then curveBuf
            else Array.sub curveBuf 0 curveCount

        let hasQueries =
            let symIsQuery =
                function
                | Mod(name, _) -> queryModuleNames.Contains name
                | _ -> false

            let csymIsQuery =
                function
                | TMod(name, _) -> queryModuleNames.Contains name
                | _ -> false

            let succHasQuery (s: Successor) = s |> Array.exists csymIsQuery

            let rec stmtsHaveQuery (stmts: CStmt[]) =
                stmts
                |> Array.exists (function
                    | CSProduce s -> succHasQuery s
                    | CSProduceBranch b -> stmtsHaveQuery b
                    | CSIf(bs, eb) ->
                        (bs |> Array.exists (fun (_, b) -> stmtsHaveQuery b))
                        || (eb |> Option.exists stmtsHaveQuery)
                    | CSFor(_, _, _, b) -> stmtsHaveQuery b
                    | CSForChildren arms -> arms |> Array.exists (fun a -> stmtsHaveQuery a.Body)
                    | CSLocalInit _
                    | CSAssign _
                    | CSReturn _
                    | CSBreak
                    | CSContinue -> false)

            let bodyHasQuery =
                function
                | Simple s -> succHasQuery s
                | Block stmts -> stmtsHaveQuery stmts
                | Guarded(bs, e) ->
                    (bs |> List.exists (fun (_, s) -> succHasQuery s))
                    || (e |> Option.exists succHasQuery)
                | Weighted(bs, e) ->
                    (bs |> List.exists (fun b -> succHasQuery b.Successor))
                    || (e |> Option.exists succHasQuery)

            (fst axiom.Value |> Array.exists symIsQuery)
            || (productions |> Seq.exists (fun r -> bodyHasQuery r.Body))
            || (compiledGroups |> Array.exists (fun g -> g.Rules |> List.exists (fun r -> bodyHasQuery r.Body)))

        Ok(
            { Settings = checkedSettings
              Records = records.ToArray()
              ModuleSchemas = moduleSchemas
              Curves = compiledCurves
              Contours = contours.ToArray()
              Functions = compiledFunctions
              HasQueries = hasQueries
              Includes = List.ofSeq includes
              Surfaces = Map.empty
              Context = context
              Axiom = fst axiom.Value
              Productions = List.ofSeq productions
              TimedProductions = timedRules |> Seq.map (fun (r, _, _) -> r) |> List.ofSeq
              Interpretations = List.ofSeq interpretations
              Groups = compiledGroups
              Schedule = compiledSchedule },
            all
        )
