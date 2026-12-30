/// Canonical, round-tripping AST pretty-printer (`docs/bp5-model-v1.md` §3.2).
///
/// Pure, deterministic, reflection-free, and Native AOT compatible. Emits
/// UTF-8 LF-terminated `.rp` source preserving exact item ordering, expression
/// precedence/associativity, and IEEE-754 floating-point values, while rejecting
/// non-finite or unparseable synthetic AST shapes with `Error`.
module RubberPlant.Synth.PrettyPrint

open System
open System.Globalization
open System.Text
open RubberPlant.Ast
open RubberPlant

// Lexical validation matching `Parser.fs` / `docs/language.md` Appendix A.1 ---

let private keywords = Parser.keywords

let private reservedNames =
    SettingKey.all
    |> List.map SettingKey.name
    |> Set.ofList
    |> Set.union Parser.futureReservedNames

let private isModReserved (c: char) =
    match c with
    | '('
    | ')'
    | ','
    | '#'
    | ':'
    | '<'
    | '>'
    | '*'
    | '='
    | ';'
    | '`'
    | '≤'
    | '≥'
    | '≠' -> true
    | _ -> false

let private isUnnormalizedAlias (c: char) =
    match c with
    | '−'
    | '∧'
    | '∼'
    | '’'
    | '‘'
    | '→' -> true
    | _ -> false

let private isFullName (s: string) =
    if String.IsNullOrEmpty s then
        false
    else
        let first = Unicode.nameStartLength s 0

        if first = 0 then
            false
        else
            let mutable i = first
            let mutable step = Unicode.nameCharLength s i

            while step > 0 do
                i <- i + step
                step <- Unicode.nameCharLength s i

            i = s.Length

let private isValidIdent (s: string) =
    isFullName s
    && not (keywords.Contains s)
    && not (reservedNames.Contains s)
    && s <> "_"

let private isValidSymbol (s: string) =
    if String.IsNullOrEmpty s then
        false
    else
        let c0 = s[0]
        let c1 = if s.Length > 1 then s[1] else '\000'
        let struct (len, letter) = Unicode.scalarAt c0 c1

        if len <> s.Length then
            false
        elif len = 1 then
            not letter
            && not (Char.IsSurrogate c0)
            && not (Char.IsWhiteSpace c0)
            && not (Char.IsControl c0)
            && not (Unicode.isAsciiDigit c0)
            && c0 <> '_'
            && c0 <> '['
            && c0 <> ']'
            && c0 <> '%'
            && c0 <> '?'
            && c0 <> char 0xFEFF
            && not (isModReserved c0)
            && not (isUnnormalizedAlias c0)
        else
            let r = Rune(c0, c1)
            not letter && not (Rune.IsWhiteSpace r) && not (Rune.IsControl r)

let private isValidModuleName (s: string) =
    isValidIdent s || s = "?P" || s = "?H" || isValidSymbol s

let private isValidFieldName (s: string) =
    isFullName s
    && not (keywords.Contains s)
    && not (Parser.futureReservedNames.Contains s)
    && s <> "_"

let private validateFieldName (role: string) (s: string) : Result<unit, string> =
    if isValidFieldName s then
        Ok()
    else
        Error $"invalid %s{role} field name `%s{s}`"

let private validateIdent (role: string) (s: string) : Result<unit, string> =
    if isValidIdent s then
        Ok()
    else
        Error $"invalid %s{role} identifier `%s{s}`"

let private validateModuleName (role: string) (s: string) : Result<unit, string> =
    if isValidModuleName s then
        Ok()
    else
        Error $"invalid %s{role} module name `%s{s}`"

let private validateIncludePath (path: string) : Result<unit, string> =
    if String.IsNullOrEmpty path then
        Error "include path cannot be empty"
    elif path.IndexOf '"' >= 0 then
        Error "include path cannot contain `\"`"
    elif path.IndexOf '\n' >= 0 || path.IndexOf '\r' >= 0 then
        Error "include path cannot contain newline characters"
    elif path.IndexOf '\000' >= 0 then
        Error "include path cannot contain a NUL character"
    else
        Ok()

// Result sequencing helper ----------------------------------------------------

let private iterSep (sep: string) (sb: StringBuilder) (writeItem: 'a -> Result<unit, string>) (items: 'a list) =
    let rec go first rest =
        match rest with
        | [] -> Ok()
        | x :: xs ->
            if not first then
                sb.Append sep |> ignore

            match writeItem x with
            | Error err -> Error err
            | Ok() -> go false xs

    go true items

// Numbers and expressions -----------------------------------------------------

let private writeFiniteFloat (sb: StringBuilder) (v: float) : Result<unit, string> =
    if not (Double.IsFinite v) then
        Error "non-finite floating-point literal"
    else
        let clean = if v = 0.0 then 0.0 else v
        sb.Append(clean.ToString("R", CultureInfo.InvariantCulture)) |> ignore
        Ok()

let private normalizeExpr =
    function
    | Num x when x < 0.0 -> Neg(Num -x)
    | e -> e

let private exprPrec =
    function
    | Binary(Or, _, _) -> 0
    | Binary(And, _, _) -> 1
    | Not _ -> 2
    | Binary((Lt | Le | Gt | Ge | Eq | Ne), _, _) -> 3
    | Binary((Add | Sub), _, _) -> 4
    | Binary((Mul | Div | Mod), _, _) -> 5
    | Neg _ -> 6
    | Binary(Pow, _, _) -> 7
    | FieldAccess _
    | RecordWith _ -> 8
    | Num _
    | Ident _
    | Call _
    | RecordLit _
    | IfExpr _ -> 9

let private binOpText =
    function
    | Or -> "||"
    | And -> "&&"
    | Lt -> "<"
    | Le -> "<="
    | Gt -> ">"
    | Ge -> ">="
    | Eq -> "=="
    | Ne -> "!="
    | Add -> "+"
    | Sub -> "-"
    | Mul -> "*"
    | Div -> "/"
    | Mod -> "%"
    | Pow -> "^"

let private writeFieldAssign (writeExprFn: StringBuilder -> Expr -> Result<unit, string>) (sb: StringBuilder) (fName: string, _: Pos, value: Expr) : Result<unit, string> =
    match validateFieldName "record" fName with
    | Error err -> Error err
    | Ok() ->
        sb.Append fName |> ignore
        sb.Append " = " |> ignore

        match writeExprFn sb value with
        | Error err -> Error err
        | Ok() ->
            sb.Append ';' |> ignore
            Ok()

let rec private writeExprCore (noRec: bool) (sb: StringBuilder) (expr: Expr) : Result<unit, string> =
    let writeChild (paren: bool) (child: Expr) =
        if paren then
            sb.Append '(' |> ignore

            match writeExprCore false sb child with
            | Error err -> Error err
            | Ok() ->
                sb.Append ')' |> ignore
                Ok()
        else
            writeExprCore noRec sb child

    match normalizeExpr expr with
    | Num v -> writeFiniteFloat sb v
    | Ident(name, _) ->
        match validateIdent "expression" name with
        | Error err -> Error err
        | Ok() ->
            sb.Append name |> ignore
            Ok()
    | Call(name, args, _) ->
        match validateIdent "function call" name with
        | Error err -> Error err
        | Ok() ->
            sb.Append name |> ignore
            sb.Append '(' |> ignore

            match iterSep ", " sb (writeExprCore false sb) args with
            | Error err -> Error err
            | Ok() ->
                sb.Append ')' |> ignore
                Ok()
    | FieldAccess(target, field, _) ->
        let target = normalizeExpr target

        match writeChild (exprPrec target < 8) target with
        | Error err -> Error err
        | Ok() ->
            match validateFieldName "field access" field with
            | Error err -> Error err
            | Ok() ->
                sb.Append '.' |> ignore
                sb.Append field |> ignore
                Ok()
    | RecordLit(typeName, _, fields, _) ->
        if fields.IsEmpty then
            Error $"record literal `%s{typeName}` must have at least one field assignment"
        else
            match validateIdent "record literal" typeName with
            | Error err -> Error err
            | Ok() ->
                if noRec then
                    sb.Append '(' |> ignore

                sb.Append typeName |> ignore
                sb.Append " { " |> ignore

                match iterSep " " sb (writeFieldAssign (writeExprCore false) sb) fields with
                | Error err -> Error err
                | Ok() ->
                    sb.Append " }" |> ignore

                    if noRec then
                        sb.Append ')' |> ignore

                    Ok()
    | RecordWith(target, fields, _) ->
        if fields.IsEmpty then
            Error "`with` update must have at least one field assignment"
        else
            let target = normalizeExpr target

            match writeChild (exprPrec target < 8) target with
            | Error err -> Error err
            | Ok() ->
                sb.Append " with { " |> ignore

                match iterSep " " sb (writeFieldAssign (writeExprCore false) sb) fields with
                | Error err -> Error err
                | Ok() ->
                    sb.Append " }" |> ignore
                    Ok()
    | IfExpr(branches, elseBranch, _) ->
        if branches.IsEmpty then
            Error "`if` expression must have at least one branch"
        else
            let rec go first rest =
                match rest with
                | [] -> Ok()
                | (cond, body, _) :: tail ->
                    sb.Append(if first then "if " else " else if ") |> ignore

                    match writeExprCore true sb cond with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append " { " |> ignore

                        match writeExprCore false sb body with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append " }" |> ignore
                            go false tail

            match go true branches with
            | Error err -> Error err
            | Ok() ->
                sb.Append " else { " |> ignore

                match writeExprCore false sb elseBranch with
                | Error err -> Error err
                | Ok() ->
                    sb.Append " }" |> ignore
                    Ok()
    | Neg inner ->
        let inner = normalizeExpr inner
        sb.Append '-' |> ignore
        writeChild (exprPrec inner <= 6) inner
    | Not inner ->
        let inner = normalizeExpr inner
        sb.Append '!' |> ignore
        writeChild (exprPrec inner <= 2) inner
    | Binary(Pow, lhs, rhs) ->
        let lhs = normalizeExpr lhs
        let rhs = normalizeExpr rhs

        match writeChild (exprPrec lhs <= 7) lhs with
        | Error err -> Error err
        | Ok() ->
            sb.Append " ^ " |> ignore
            writeChild (exprPrec rhs < 6) rhs
    | Binary((Lt | Le | Gt | Ge | Eq | Ne) as op, lhs, rhs) ->
        let lhs = normalizeExpr lhs
        let rhs = normalizeExpr rhs

        match writeChild (exprPrec lhs <= 3) lhs with
        | Error err -> Error err
        | Ok() ->
            sb.Append ' ' |> ignore
            sb.Append(binOpText op) |> ignore
            sb.Append ' ' |> ignore
            writeChild (exprPrec rhs <= 3) rhs
    | Binary((Or | And | Add | Sub | Mul | Div | Mod) as op, lhs, rhs) as node ->
        let p = exprPrec node
        let lhs = normalizeExpr lhs
        let rhs = normalizeExpr rhs

        match writeChild (exprPrec lhs < p) lhs with
        | Error err -> Error err
        | Ok() ->
            sb.Append ' ' |> ignore
            sb.Append(binOpText op) |> ignore
            sb.Append ' ' |> ignore
            writeChild (exprPrec rhs <= p) rhs

let private writeExpr (sb: StringBuilder) (expr: Expr) : Result<unit, string> = writeExprCore false sb expr

/// Writes an expression in a `NoRecExpr` position (`if`, `for`, `schedule repeat`),
/// parenthesizing any unparenthesized `RecordLit` so `{ ... }` never collides with the block brace.
let private writeExprNoRec (sb: StringBuilder) (expr: Expr) : Result<unit, string> = writeExprCore true sb expr

// Module strings, patterns and heads ------------------------------------------

let private writeActualModule (sb: StringBuilder) (m: ActualModule) : Result<unit, string> =
    match validateModuleName "actual" m.Name with
    | Error err -> Error err
    | Ok() ->
        sb.Append m.Name |> ignore

        if m.Args.IsEmpty then
            Ok()
        else
            sb.Append '(' |> ignore

            match iterSep ", " sb (writeExpr sb) m.Args with
            | Error err -> Error err
            | Ok() ->
                sb.Append ')' |> ignore
                Ok()

let rec private writeActualElems (allowCut: bool) (sb: StringBuilder) (elems: ActualElem list) : Result<unit, string> =
    let writeElem =
        function
        | Module m -> writeActualModule sb m
        | Branch [] ->
            sb.Append "[ ]" |> ignore
            Ok()
        | Branch inner ->
            sb.Append "[ " |> ignore

            match writeActualElems allowCut sb inner with
            | Error err -> Error err
            | Ok() ->
                sb.Append " ]" |> ignore
                Ok()
        | Cut ->
            if allowCut then
                sb.Append '%' |> ignore
                Ok()
            else
                Error "cut `%` is not allowed in interpretation (`as`) successors (RP0020)"

    iterSep " " sb writeElem elems

let private writeModuleString (allowCut: bool) (sb: StringBuilder) (elems: ActualString) : Result<unit, string> =
    if elems.IsEmpty then
        sb.Append "empty" |> ignore
        Ok()
    else
        writeActualElems allowCut sb elems

let private writePattern (sb: StringBuilder) (pat: Pattern) : Result<unit, string> =
    match pat with
    | PVar(name, _) ->
        match validateIdent "pattern" name with
        | Error err -> Error err
        | Ok() ->
            sb.Append name |> ignore
            Ok()
    | PNum v ->
        if not (Double.IsFinite v) then
            Error "non-finite floating-point pattern literal"
        else
            let clean = if v = 0.0 then 0.0 else v

            if clean < 0.0 then
                sb.Append '-' |> ignore
                sb.Append((-clean).ToString("R", CultureInfo.InvariantCulture)) |> ignore
            else
                sb.Append(clean.ToString("R", CultureInfo.InvariantCulture)) |> ignore

            Ok()
    | PWild ->
        sb.Append '_' |> ignore
        Ok()

let private writeFormalModule (sb: StringBuilder) (m: FormalModule) : Result<unit, string> =
    match validateModuleName "formal" m.Name with
    | Error err -> Error err
    | Ok() ->
        sb.Append m.Name |> ignore

        if m.Params.IsEmpty then
            Ok()
        else
            sb.Append '(' |> ignore

            match iterSep ", " sb (writePattern sb) m.Params with
            | Error err -> Error err
            | Ok() ->
                sb.Append ')' |> ignore
                Ok()

let private writeLeftElem (sb: StringBuilder) =
    function
    | LModule m -> writeFormalModule sb m
    | LAny ->
        sb.Append '*' |> ignore
        Ok()

let rec private writeRightElems (sb: StringBuilder) (elems: RightElem list) : Result<unit, string> =
    let writeElem =
        function
        | RModule m -> writeFormalModule sb m
        | RAny ->
            sb.Append '*' |> ignore
            Ok()
        | RBranch [] -> Error "empty branch `[ ]` is not allowed in a right context"
        | RBranch inner ->
            sb.Append "[ " |> ignore

            match writeRightElems sb inner with
            | Error err -> Error err
            | Ok() ->
                sb.Append " ]" |> ignore
                Ok()

    iterSep " " sb writeElem elems

let private writeHead (sb: StringBuilder) (head: Head) : Result<unit, string> =
    if
        not head.Left.IsEmpty
        && head.LeftKind = NewContext
        && not head.Right.IsEmpty
        && head.RightKind = NewContext
    then
        Error "rule head cannot combine both `<<` and `>>` new-context operators (RP0030)"
    else
        let writeLeft () =
            if head.Left.IsEmpty then
                Ok()
            else
                match iterSep " " sb (writeLeftElem sb) head.Left with
                | Error err -> Error err
                | Ok() ->
                    let opText =
                        match head.LeftKind with
                        | OldContext -> " < "
                        | NewContext -> " << "

                    sb.Append opText |> ignore
                    Ok()

        let writeRight () =
            if head.Right.IsEmpty then
                Ok()
            else
                let opText =
                    match head.RightKind with
                    | OldContext -> " > "
                    | NewContext -> " >> "

                sb.Append opText |> ignore
                writeRightElems sb head.Right

        match writeLeft () with
        | Error err -> Error err
        | Ok() ->
            match writeFormalModule sb head.Pred with
            | Error err -> Error err
            | Ok() -> writeRight ()

// P1 types, statements, blocks, and schedules ---------------------------------

let private writeTypeRef (sb: StringBuilder) (ty: TypeRef) : Result<unit, string> =
    match ty with
    | TyFloat ->
        sb.Append "float" |> ignore
        Ok()
    | TyVec3 ->
        sb.Append "Vec3" |> ignore
        Ok()
    | TyNamed(name, _) ->
        match validateIdent "type" name with
        | Error err -> Error err
        | Ok() ->
            sb.Append name |> ignore
            Ok()

let private assignOpText =
    function
    | Assign -> "="
    | AddAssign -> "+="
    | SubAssign -> "-="
    | MulAssign -> "*="
    | DivAssign -> "/="

let private writeIndent (sb: StringBuilder) (depth: int) =
    for _ = 1 to depth do
        sb.Append "  " |> ignore

let private writeLValue (sb: StringBuilder) (lv: LValue) : Result<unit, string> =
    match validateIdent "assignment target" lv.Root with
    | Error err -> Error err
    | Ok() ->
        sb.Append lv.Root |> ignore

        let rec go =
            function
            | [] -> Ok()
            | (fName, _) :: rest ->
                match validateFieldName "assignment target" fName with
                | Error err -> Error err
                | Ok() ->
                    sb.Append '.' |> ignore
                    sb.Append fName |> ignore
                    go rest

        go lv.Fields

type private BlockKind =
    | FnBlock
    | ProdBlockKind
    | InterpBlockKind

let rec private writeStmtBlock (kind: BlockKind) (indent: int) (sb: StringBuilder) (stmts: Stmt list) : Result<unit, string> =
    if stmts.IsEmpty then
        sb.Append "{ }" |> ignore
        Ok()
    else
        sb.Append "{\n" |> ignore

        let rec go =
            function
            | [] -> Ok()
            | s :: rest ->
                match writeStmt kind (indent + 1) sb s with
                | Error err -> Error err
                | Ok() ->
                    sb.Append '\n' |> ignore
                    go rest

        match go stmts with
        | Error err -> Error err
        | Ok() ->
            writeIndent sb indent
            sb.Append '}' |> ignore
            Ok()

and private writeStmt (kind: BlockKind) (indent: int) (sb: StringBuilder) (stmt: Stmt) : Result<unit, string> =
    writeIndent sb indent

    match stmt with
    | LocalLet(isMut, name, _, value, _) ->
        match validateIdent "local let" name with
        | Error err -> Error err
        | Ok() ->
            sb.Append(if isMut then "let mut " else "let ") |> ignore
            sb.Append name |> ignore
            sb.Append " = " |> ignore

            match writeExpr sb value with
            | Error err -> Error err
            | Ok() ->
                sb.Append ';' |> ignore
                Ok()
    | AssignStmt(target, op, value, _) ->
        match writeLValue sb target with
        | Error err -> Error err
        | Ok() ->
            sb.Append ' ' |> ignore
            sb.Append(assignOpText op) |> ignore
            sb.Append ' ' |> ignore

            match writeExpr sb value with
            | Error err -> Error err
            | Ok() ->
                sb.Append ';' |> ignore
                Ok()
    | IfStmt(branches, elseBranch, _) ->
        if branches.IsEmpty then
            Error "`if` statement must have at least one branch"
        else
            let rec go first rest =
                match rest with
                | [] -> Ok()
                | (cond, body, _) :: tail ->
                    sb.Append(if first then "if " else " else if ") |> ignore

                    match writeExprNoRec sb cond with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append ' ' |> ignore

                        match writeStmtBlock kind indent sb body with
                        | Error err -> Error err
                        | Ok() -> go false tail

            match go true branches with
            | Error err -> Error err
            | Ok() ->
                match elseBranch with
                | None -> Ok()
                | Some eb ->
                    sb.Append " else " |> ignore
                    writeStmtBlock kind indent sb eb
    | ForStmt(varName, _, startExpr, endExpr, body, _) ->
        match validateIdent "for variable" varName with
        | Error err -> Error err
        | Ok() ->
            sb.Append "for " |> ignore
            sb.Append varName |> ignore
            sb.Append " in " |> ignore

            match writeExprNoRec sb startExpr with
            | Error err -> Error err
            | Ok() ->
                sb.Append ".." |> ignore

                match writeExprNoRec sb endExpr with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ' ' |> ignore
                    writeStmtBlock kind indent sb body
    | ForChildrenStmt(arms, _) ->
        if kind <> ProdBlockKind then
            Error "`for_children` is only allowed inside production `do { ... }` blocks"
        elif arms.IsEmpty then
            Error "`for_children` must have at least one arm"
        else
            sb.Append "for_children {\n" |> ignore

            let rec go =
                function
                | [] -> Ok()
                | arm :: tail ->
                    writeIndent sb (indent + 1)

                    let patRes =
                        match arm.Pattern with
                        | ChildModule fm when fm.Name = "}" ->
                            Error "module `}` cannot start a `for_children` arm inside `{ ... }`"
                        | ChildModule fm -> writeFormalModule sb fm
                        | ChildAny _ ->
                            sb.Append '*' |> ignore
                            Ok()

                    match patRes with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append " => " |> ignore

                        match writeStmtBlock ProdBlockKind (indent + 1) sb arm.Body with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append '\n' |> ignore
                            go tail

            match go arms with
            | Error err -> Error err
            | Ok() ->
                writeIndent sb indent
                sb.Append '}' |> ignore
                Ok()
    | ProduceStmt(elems, _) ->
        match kind with
        | FnBlock -> Error "`produce` is not allowed inside a `fn` block"
        | ProdBlockKind ->
            sb.Append "produce " |> ignore

            match writeModuleString true sb elems with
            | Error err -> Error err
            | Ok() ->
                sb.Append ';' |> ignore
                Ok()
        | InterpBlockKind ->
            sb.Append "produce " |> ignore

            match writeModuleString false sb elems with
            | Error err -> Error err
            | Ok() ->
                sb.Append ';' |> ignore
                Ok()
    | ProduceBranchStmt(body, _) ->
        match kind with
        | FnBlock -> Error "`produce_branch` is not allowed inside a `fn` block"
        | ProdBlockKind
        | InterpBlockKind ->
            sb.Append "produce_branch " |> ignore
            writeStmtBlock kind indent sb body
    | ReturnStmt(value, _) ->
        if kind <> FnBlock then
            Error "`return` is only allowed inside a `fn` block"
        else
            sb.Append "return " |> ignore

            match writeExpr sb value with
            | Error err -> Error err
            | Ok() ->
                sb.Append ';' |> ignore
                Ok()
    | BreakStmt _ ->
        sb.Append "break;" |> ignore
        Ok()
    | ContinueStmt _ ->
        sb.Append "continue;" |> ignore
        Ok()

let rec private writeScheduleStmt (indent: int) (sb: StringBuilder) (stmt: ScheduleStmt) : Result<unit, string> =
    writeIndent sb indent

    match stmt with
    | RunGroup(name, _) ->
        match validateIdent "group" name with
        | Error err -> Error err
        | Ok() ->
            sb.Append "run " |> ignore
            sb.Append name |> ignore
            sb.Append ';' |> ignore
            Ok()
    | RepeatBlock(count, body, _) ->
        if body.IsEmpty then
            Error "`repeat` block in `schedule` cannot be empty"
        else
            sb.Append "repeat " |> ignore

            match writeExprNoRec sb count with
            | Error err -> Error err
            | Ok() ->
                sb.Append " {\n" |> ignore

                let rec go =
                    function
                    | [] -> Ok()
                    | s :: rest ->
                        match writeScheduleStmt (indent + 1) sb s with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append '\n' |> ignore
                            go rest

                match go body with
                | Error err -> Error err
                | Ok() ->
                    writeIndent sb indent
                    sb.Append '}' |> ignore
                    Ok()

let private writeScheduleSection (label: string) (sb: StringBuilder) (stmts: ScheduleStmt list) : Result<unit, string> =
    if stmts.IsEmpty then
        Error $"`%s{label}` block in `schedule` cannot be empty"
    else
        sb.Append "  " |> ignore
        sb.Append label |> ignore
        sb.Append " {\n" |> ignore

        let rec go =
            function
            | [] -> Ok()
            | s :: rest ->
                match writeScheduleStmt 2 sb s with
                | Error err -> Error err
                | Ok() ->
                    sb.Append '\n' |> ignore
                    go rest

        match go stmts with
        | Error err -> Error err
        | Ok() ->
            sb.Append "  }" |> ignore
            Ok()

// Rules and prelude items -----------------------------------------------------

let private writeGuardBranches
    (indent: int)
    (allowCut: bool)
    (arrow: string)
    (sb: StringBuilder)
    (branches: GuardBranch list)
    (elseBranch: ActualString option)
    : Result<unit, string> =
    if branches.IsEmpty then
        Error "guarded rule must have at least one `when` branch"
    else
        sb.Append " :" |> ignore

        let rec go (rest: GuardBranch list) =
            match rest with
            | [] -> Ok()
            | b :: tail ->
                sb.Append '\n' |> ignore
                writeIndent sb (indent + 1)
                sb.Append "when " |> ignore

                match writeExpr sb b.Guard with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ' ' |> ignore
                    sb.Append arrow |> ignore
                    sb.Append ' ' |> ignore

                    match writeModuleString allowCut sb b.Successor with
                    | Error err -> Error err
                    | Ok() -> go tail

        match go branches with
        | Error err -> Error err
        | Ok() ->
            match elseBranch with
            | None ->
                sb.Append ';' |> ignore
                Ok()
            | Some succ ->
                sb.Append '\n' |> ignore
                writeIndent sb (indent + 1)
                sb.Append "else " |> ignore
                sb.Append arrow |> ignore
                sb.Append ' ' |> ignore

                match writeModuleString allowCut sb succ with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ';' |> ignore
                    Ok()

let private writeWeightBranches
    (indent: int)
    (sb: StringBuilder)
    (branches: WeightBranch list)
    (elseBranch: ActualString option)
    : Result<unit, string> =
    if branches.IsEmpty then
        Error "weighted production must have at least one branch"
    elif elseBranch.IsSome && branches |> List.exists (fun b -> b.Guard.IsNone) then
        Error "weighted production cannot have an `else` branch when any branch is unguarded (RP0009)"
    else
        sb.Append " :" |> ignore

        let rec go (rest: WeightBranch list) =
            match rest with
            | [] -> Ok()
            | b :: tail ->
                sb.Append '\n' |> ignore
                writeIndent sb (indent + 1)

                let guardRes =
                    match b.Guard with
                    | None ->
                        sb.Append "weight " |> ignore
                        Ok()
                    | Some g ->
                        sb.Append "when " |> ignore

                        match writeExpr sb g with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append " weight " |> ignore
                            Ok()

                match guardRes with
                | Error err -> Error err
                | Ok() ->
                    match writeExpr sb b.Weight with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append " -> " |> ignore

                        match writeModuleString true sb b.Successor with
                        | Error err -> Error err
                        | Ok() -> go tail

        match go branches with
        | Error err -> Error err
        | Ok() ->
            match elseBranch with
            | None ->
                sb.Append ';' |> ignore
                Ok()
            | Some succ ->
                sb.Append '\n' |> ignore
                writeIndent sb (indent + 1)
                sb.Append "else -> " |> ignore

                match writeModuleString true sb succ with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ';' |> ignore
                    Ok()

let private writeRuleAt (indent: int) (sb: StringBuilder) (rule: Rule) : Result<unit, string> =
    match rule with
    | Production(head, body, _) ->
        match writeHead sb head with
        | Error err -> Error err
        | Ok() ->
            match body with
            | ProdSimple succ ->
                sb.Append " -> " |> ignore

                match writeModuleString true sb succ with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ';' |> ignore
                    Ok()
            | ProdBlock stmts ->
                sb.Append " -> do " |> ignore
                writeStmtBlock ProdBlockKind indent sb stmts
            | ProdGuarded(branches, elseBranch) -> writeGuardBranches indent true "->" sb branches elseBranch
            | ProdWeighted(branches, elseBranch) -> writeWeightBranches indent sb branches elseBranch
    | Interpretation(head, body, _) ->
        match writeHead sb head with
        | Error err -> Error err
        | Ok() ->
            match body with
            | InterpSimple succ ->
                sb.Append " as " |> ignore

                match writeModuleString false sb succ with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ';' |> ignore
                    Ok()
            | InterpBlock stmts ->
                sb.Append " as do " |> ignore
                writeStmtBlock InterpBlockKind indent sb stmts
            | InterpGuarded(branches, elseBranch) -> writeGuardBranches indent false "as" sb branches elseBranch

let private writeRule (sb: StringBuilder) (rule: Rule) : Result<unit, string> = writeRuleAt 0 sb rule

let private writeSettingEntry (sb: StringBuilder) (entry: SettingEntry) : Result<unit, string> =
    match entry with
    | ScalarEntry(key, value, _) ->
        sb.Append "  " |> ignore
        sb.Append(SettingKey.name (ScalarKey key)) |> ignore
        sb.Append " = " |> ignore

        match writeExpr sb value with
        | Error err -> Error err
        | Ok() ->
            sb.Append ';' |> ignore
            Ok()
    | VectorEntry(key, x, y, z, _) ->
        sb.Append "  " |> ignore
        sb.Append(SettingKey.name (VectorKey key)) |> ignore
        sb.Append " = (" |> ignore

        match iterSep ", " sb (writeExpr sb) [ x; y; z ] with
        | Error err -> Error err
        | Ok() ->
            sb.Append ");" |> ignore
            Ok()
    | VectorExprEntry(key, value, _) ->
        sb.Append "  " |> ignore
        sb.Append(SettingKey.name (VectorKey key)) |> ignore
        sb.Append " = " |> ignore

        match writeExpr sb value with
        | Error err -> Error err
        | Ok() ->
            sb.Append ';' |> ignore
            Ok()

let private writePair (sb: StringBuilder) (x: Expr, y: Expr, _: Pos) : Result<unit, string> =
    sb.Append '(' |> ignore

    match writeExpr sb x with
    | Error err -> Error err
    | Ok() ->
        sb.Append ", " |> ignore

        match writeExpr sb y with
        | Error err -> Error err
        | Ok() ->
            sb.Append ')' |> ignore
            Ok()

let private writeItem (sb: StringBuilder) (item: Item) : Result<unit, string> =
    match item with
    | Settings([], _) ->
        sb.Append "settings { }" |> ignore
        Ok()
    | Settings(entries, _) ->
        sb.Append "settings {\n" |> ignore

        match iterSep "\n" sb (writeSettingEntry sb) entries with
        | Error err -> Error err
        | Ok() ->
            sb.Append "\n}" |> ignore
            Ok()
    | Let(name, value, _) ->
        match validateIdent "let" name with
        | Error err -> Error err
        | Ok() ->
            sb.Append "let " |> ignore
            sb.Append name |> ignore
            sb.Append " = " |> ignore

            match writeExpr sb value with
            | Error err -> Error err
            | Ok() ->
                sb.Append ';' |> ignore
                Ok()
    | Fn decl ->
        if decl.Params.IsEmpty then
            Error $"function `fn %s{decl.Name}` must have at least one parameter"
        else
            match validateIdent "fn" decl.Name with
            | Error err -> Error err
            | Ok() ->
                sb.Append "fn " |> ignore
                sb.Append decl.Name |> ignore
                sb.Append '(' |> ignore

                let writeParam (p: FnParam) =
                    match validateIdent "fn parameter" p.Name with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append p.Name |> ignore

                        match p.Type with
                        | None -> Ok()
                        | Some ty ->
                            sb.Append ": " |> ignore
                            writeTypeRef sb ty

                match iterSep ", " sb writeParam decl.Params with
                | Error err -> Error err
                | Ok() ->
                    match decl.Body with
                    | FnExprBody expr ->
                        sb.Append ") = " |> ignore

                        match writeExpr sb expr with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append ';' |> ignore
                            Ok()
                    | FnBlockBody stmts ->
                        sb.Append ") " |> ignore
                        writeStmtBlock FnBlock 0 sb stmts
    | Record decl ->
        if decl.Fields.IsEmpty then
            Error $"record `%s{decl.Name}` must have at least one field"
        else
            match validateIdent "record" decl.Name with
            | Error err -> Error err
            | Ok() ->
                sb.Append "record " |> ignore
                sb.Append decl.Name |> ignore
                sb.Append " {\n" |> ignore

                let writeField (f: RecordFieldDecl) =
                    match validateFieldName "record" f.Name with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append "  " |> ignore
                        sb.Append f.Name |> ignore
                        sb.Append ": " |> ignore

                        match writeTypeRef sb f.Type with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append ';' |> ignore
                            Ok()

                match iterSep "\n" sb writeField decl.Fields with
                | Error err -> Error err
                | Ok() ->
                    sb.Append "\n}" |> ignore
                    Ok()
    | ModuleDeclItem decl ->
        if decl.ParamTypes.IsEmpty then
            Error $"module declaration `%s{decl.Name}` must have at least one parameter type"
        else
            match validateIdent "module declaration" decl.Name with
            | Error err -> Error err
            | Ok() ->
                sb.Append "module " |> ignore
                sb.Append decl.Name |> ignore
                sb.Append '(' |> ignore

                match iterSep ", " sb (writeTypeRef sb) decl.ParamTypes with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ");" |> ignore
                    Ok()
    | Curve decl ->
        if decl.Knots.IsEmpty then
            Error $"curve `%s{decl.Name}` must have at least one knot"
        else
            match validateIdent "curve" decl.Name with
            | Error err -> Error err
            | Ok() ->
                sb.Append "curve " |> ignore
                sb.Append decl.Name |> ignore
                sb.Append " = [" |> ignore

                match iterSep ", " sb (writePair sb) decl.Knots with
                | Error err -> Error err
                | Ok() ->
                    sb.Append "];" |> ignore
                    Ok()
    | Contour decl ->
        if decl.Points.IsEmpty then
            Error $"contour `%s{decl.Name}` must have at least one point"
        else
            match validateIdent "contour" decl.Name with
            | Error err -> Error err
            | Ok() ->
                sb.Append "contour " |> ignore
                sb.Append decl.Name |> ignore
                sb.Append(if decl.Closed then " = closed [" else " = open [") |> ignore

                match iterSep ", " sb (writePair sb) decl.Points with
                | Error err -> Error err
                | Ok() ->
                    sb.Append "];" |> ignore
                    Ok()
    | Schedule decl ->
        sb.Append "schedule {\n" |> ignore

        let sections =
            [ match decl.Init with
              | Some stmts -> yield "init", stmts
              | None -> ()
              yield "repeat derivations", decl.RepeatDerivations
              match decl.Finalize with
              | Some stmts -> yield "finalize", stmts
              | None -> () ]

        match iterSep "\n" sb (fun (lbl, stmts) -> writeScheduleSection lbl sb stmts) sections with
        | Error err -> Error err
        | Ok() ->
            sb.Append "\n}" |> ignore
            Ok()
    | Group decl ->
        match validateIdent "group" decl.Name with
        | Error err -> Error err
        | Ok() ->
            sb.Append "group " |> ignore
            sb.Append decl.Name |> ignore
            sb.Append(match decl.Dir with Forward -> " forward" | Backward -> " backward") |> ignore

            if decl.Filter.IsNone && decl.Rules.IsEmpty then
                sb.Append " { }" |> ignore
                Ok()
            else
                sb.Append " {\n" |> ignore

                let filterRes =
                    match decl.Filter with
                    | None -> Ok()
                    | Some(GroupIgnore([], _)) -> Error "`ignore:` in `group` requires at least one module name"
                    | Some(GroupConsider([], _)) -> Error "`consider:` in `group` requires at least one module name"
                    | Some(GroupIgnore(names, _)) ->
                        sb.Append "  ignore: " |> ignore

                        let writeListed (n, _) =
                            match validateModuleName "ignore" n with
                            | Error err -> Error err
                            | Ok() ->
                                sb.Append n |> ignore
                                Ok()

                        match iterSep " " sb writeListed names with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append ";\n" |> ignore
                            Ok()
                    | Some(GroupConsider(names, _)) ->
                        sb.Append "  consider: " |> ignore

                        let writeListed (n, _) =
                            match validateModuleName "consider" n with
                            | Error err -> Error err
                            | Ok() ->
                                sb.Append n |> ignore
                                Ok()

                        match iterSep " " sb writeListed names with
                        | Error err -> Error err
                        | Ok() ->
                            sb.Append ";\n" |> ignore
                            Ok()

                match filterRes with
                | Error err -> Error err
                | Ok() ->
                    let rec goRules =
                        function
                        | [] -> Ok()
                        | Interpretation _ :: _ ->
                            Error "interpretation rules (`as`) are not allowed inside a `group` block (RP0030)"
                        | (Production(head, _, _) as r) :: rest ->
                            let startsWithCloseBrace =
                                match head.Left with
                                | LModule fm :: _ -> fm.Name = "}"
                                | [] -> head.Pred.Name = "}"
                                | _ -> false

                            if startsWithCloseBrace then
                                Error "module `}` cannot start a rule inside a `group` block"
                            else
                                sb.Append "  " |> ignore

                                match writeRuleAt 1 sb r with
                                | Error err -> Error err
                                | Ok() ->
                                    sb.Append '\n' |> ignore
                                    goRules rest

                    match goRules decl.Rules with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append '}' |> ignore
                        Ok()
    | Include(name, _, path, _) ->
        match validateModuleName "include surface" name with
        | Error err -> Error err
        | Ok() ->
            match validateIncludePath path with
            | Error err -> Error err
            | Ok() ->
                sb.Append "include " |> ignore
                sb.Append name |> ignore
                sb.Append " = \"" |> ignore
                sb.Append path |> ignore
                sb.Append "\";" |> ignore
                Ok()
    | Ignore([], _) -> Error "`ignore:` requires at least one module name"
    | Ignore(names, _) ->
        sb.Append "ignore: " |> ignore

        let writeListed (n, _) =
            match validateModuleName "ignore" n with
            | Error err -> Error err
            | Ok() ->
                sb.Append n |> ignore
                Ok()

        match iterSep " " sb writeListed names with
        | Error err -> Error err
        | Ok() ->
            sb.Append ';' |> ignore
            Ok()
    | Consider([], _) -> Error "`consider:` requires at least one module name"
    | Consider(names, _) ->
        sb.Append "consider: " |> ignore

        let writeListed (n, _) =
            match validateModuleName "consider" n with
            | Error err -> Error err
            | Ok() ->
                sb.Append n |> ignore
                Ok()

        match iterSep " " sb writeListed names with
        | Error err -> Error err
        | Ok() ->
            sb.Append ';' |> ignore
            Ok()
    | Axiom(succ, _) ->
        sb.Append "axiom: " |> ignore

        match writeModuleString true sb succ with
        | Error err -> Error err
        | Ok() ->
            sb.Append ';' |> ignore
            Ok()
    | RuleItem rule -> writeRule sb rule
    | TimedRuleItem tr ->
        match validateModuleName "timed production" tr.Name with
        | Error err -> Error err
        | Ok() ->
            sb.Append tr.Name |> ignore
            sb.Append " at " |> ignore

            match writeExpr sb tr.TerminalAge with
            | Error err -> Error err
            | Ok() ->
                sb.Append " -> " |> ignore

                match writeModuleString true sb tr.Successor with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ';' |> ignore
                    Ok()

type private ItemSection =
    | SecSettings
    | SecRecord
    | SecModuleDecl
    | SecLet
    | SecFn
    | SecCurve
    | SecContour
    | SecInclude
    | SecContextFilter
    | SecSchedule
    | SecAxiom
    | SecGroup
    | SecProduction
    | SecInterpretation

let private itemSection =
    function
    | Settings _ -> SecSettings
    | Record _ -> SecRecord
    | ModuleDeclItem _ -> SecModuleDecl
    | Let _ -> SecLet
    | Fn _ -> SecFn
    | Curve _ -> SecCurve
    | Contour _ -> SecContour
    | Include _ -> SecInclude
    | Ignore _
    | Consider _ -> SecContextFilter
    | Schedule _ -> SecSchedule
    | Axiom _ -> SecAxiom
    | Group _ -> SecGroup
    | RuleItem(Production _)
    | TimedRuleItem _ -> SecProduction
    | RuleItem(Interpretation _) -> SecInterpretation

/// Formats an expression to canonical RubberPlant syntax.
let formatExpr (expr: Expr) : Result<string, string> =
    let sb = StringBuilder()

    match writeExpr sb expr with
    | Error err -> Error err
    | Ok() -> Ok(sb.ToString())

/// Formats an AST file to canonical UTF-8 LF-terminated RubberPlant syntax.
/// Preserves exact item ordering and returns `Error` on non-finite literals
/// or unparseable synthetic AST shapes.
let formatFile (file: File) : Result<string, string> =
    match file with
    | [] -> Ok "\n"
    | items ->
        let sb = StringBuilder()

        let rec go (prevSec: ItemSection option) (rest: Item list) =
            match rest with
            | [] ->
                sb.Append '\n' |> ignore
                Ok(sb.ToString())
            | item :: tail ->
                let sec = itemSection item

                match prevSec with
                | None -> ()
                | Some p when p <> sec -> sb.Append "\n\n" |> ignore
                | Some _ -> sb.Append '\n' |> ignore

                match writeItem sb item with
                | Error err -> Error err
                | Ok() -> go (Some sec) tail

        go None items
