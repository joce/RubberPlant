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

let private keywords =
    set
        [ "as"
          "when"
          "else"
          "weight"
          "at"
          "settings"
          "let"
          "fn"
          "include"
          "ignore"
          "consider"
          "axiom"
          "empty" ]

let private reservedNames =
    SettingKey.all
    |> List.map SettingKey.name
    |> Set.ofList
    |> Set.add "module"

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
    | Num _
    | Ident _
    | Call _ -> 8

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

let rec private writeExpr (sb: StringBuilder) (expr: Expr) : Result<unit, string> =
    let writeChild (paren: bool) (child: Expr) =
        if paren then
            sb.Append '(' |> ignore

            match writeExpr sb child with
            | Error err -> Error err
            | Ok() ->
                sb.Append ')' |> ignore
                Ok()
        else
            writeExpr sb child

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

            match iterSep ", " sb (writeExpr sb) args with
            | Error err -> Error err
            | Ok() ->
                sb.Append ')' |> ignore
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
    let writeLeft () =
        if head.Left.IsEmpty then
            Ok()
        else
            match iterSep " " sb (writeLeftElem sb) head.Left with
            | Error err -> Error err
            | Ok() ->
                sb.Append " < " |> ignore
                Ok()

    let writeRight () =
        if head.Right.IsEmpty then
            Ok()
        else
            sb.Append " > " |> ignore
            writeRightElems sb head.Right

    match writeLeft () with
    | Error err -> Error err
    | Ok() ->
        match writeFormalModule sb head.Pred with
        | Error err -> Error err
        | Ok() -> writeRight ()

// Rules and prelude items -----------------------------------------------------

let private writeGuardBranches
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
                sb.Append "\n  when " |> ignore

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
                sb.Append "\n  else " |> ignore
                sb.Append arrow |> ignore
                sb.Append ' ' |> ignore

                match writeModuleString allowCut sb succ with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ';' |> ignore
                    Ok()

let private writeWeightBranches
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
                let guardRes =
                    match b.Guard with
                    | None ->
                        sb.Append "\n  weight " |> ignore
                        Ok()
                    | Some g ->
                        sb.Append "\n  when " |> ignore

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
                sb.Append "\n  else -> " |> ignore

                match writeModuleString true sb succ with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ';' |> ignore
                    Ok()

let private writeRule (sb: StringBuilder) (rule: Rule) : Result<unit, string> =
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
            | ProdGuarded(branches, elseBranch) -> writeGuardBranches true "->" sb branches elseBranch
            | ProdWeighted(branches, elseBranch) -> writeWeightBranches sb branches elseBranch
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
            | InterpGuarded(branches, elseBranch) -> writeGuardBranches false "as" sb branches elseBranch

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

                let writeParam (pName, _) =
                    match validateIdent "fn parameter" pName with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append pName |> ignore
                        Ok()

                match iterSep ", " sb writeParam decl.Params with
                | Error err -> Error err
                | Ok() ->
                    sb.Append ") = " |> ignore

                    match writeExpr sb decl.Body with
                    | Error err -> Error err
                    | Ok() ->
                        sb.Append ';' |> ignore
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
    | SecLet
    | SecFn
    | SecInclude
    | SecContextFilter
    | SecAxiom
    | SecProduction
    | SecInterpretation

let private itemSection =
    function
    | Settings _ -> SecSettings
    | Let _ -> SecLet
    | Fn _ -> SecFn
    | Include _ -> SecInclude
    | Ignore _
    | Consider _ -> SecContextFilter
    | Axiom _ -> SecAxiom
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
