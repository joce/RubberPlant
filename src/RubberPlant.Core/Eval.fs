/// Expression evaluation (§4.1). All values are 64-bit floats; true is 1.
module RubberPlant.Eval

open RubberPlant.Ast
open RubberPlant.Model

/// Raised inside the core and turned into a diagnostic at the API boundary.
exception EvalError of code: string * message: string

/// Internal wrapper indicating an error has already been tagged with its innermost failing `fn`.
exception private TaggedEvalError of code: string * message: string

/// Maximum active user `fn` call depth per expression evaluation (BP.3.5 §4.2).
[<Literal>]
let MaxFnCallDepth = 64

/// Maximum total user `fn` calls per top-level expression evaluation (BP.3.5 §4.2).
[<Literal>]
let MaxFnCallsPerExpr = 10_000

let inline private truth b = if b then 1.0 else 0.0

let private check (v: float) =
    if System.Double.IsNaN v then
        raise (EvalError(Codes.NotANumber, "the result is not a number (NaN)"))

    v

let rec private evalCore (fns: CFn[]) (args: float[]) (depth: int) (calls: byref<int>) (e: CExpr) : float =
    match e with
    | CNum v -> v
    | CParam i -> args[i]
    | CNeg e -> -(evalCore fns args depth &calls e)
    | CNot e -> truth (evalCore fns args depth &calls e = 0.0)
    | CCall(f, xs) ->
        let vals = Array.zeroCreate<float> xs.Length

        for i = 0 to xs.Length - 1 do
            vals[i] <- evalCore fns args depth &calls xs[i]

        try
            Builtins.apply f vals |> check
        with Builtins.DomainError msg ->
            raise (EvalError(Codes.DomainError, msg))
    | CUserCall(idx, _, xs) ->
        let callArgs = Array.zeroCreate<float> xs.Length

        for i = 0 to xs.Length - 1 do
            callArgs[i] <- evalCore fns args depth &calls xs[i]

        let fn = fns[idx]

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

        try
            match fn.Body with
            | Choice1Of2 bodyExpr -> evalCore fns callArgs (depth + 1) &calls bodyExpr
            | Choice2Of2 _ -> failwith "block `fn` evaluation lands in PR 3"
        with EvalError(code, msg) ->
            raise (TaggedEvalError(code, $"%s{msg} (in `fn %s{fn.Name}` at line %s{string fn.Pos.Line})"))
    | CConst _
    | CSlice _
    | CFieldOf _
    | CVec3 _
    | CVec3Bin _
    | CVec3Scale _
    | CVec3Div _
    | CVec3Neg _
    | CVec3Dot _
    | CVec3Cross _
    | CVec3Length _
    | CVec3Normalize _
    | CVec3RotateAxis _
    | CVec3Lerp _
    | CRecordLit _
    | CRecordWith _
    | CCurveCall _
    | CRand _
    | CRandn _
    | CIfExpr _ -> failwith "v1.0 P1 expression evaluation lands in PRs 3-4"
    // && and || short-circuit, so `x != 0 && 1/x > 2` is safe.
    | CBin(And, a, b) -> truth (evalCore fns args depth &calls a <> 0.0 && evalCore fns args depth &calls b <> 0.0)
    | CBin(Or, a, b) -> truth (evalCore fns args depth &calls a <> 0.0 || evalCore fns args depth &calls b <> 0.0)
    | CBin(op, a, b) ->
        let x = evalCore fns args depth &calls a
        let y = evalCore fns args depth &calls b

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
        | Mod when y = 0.0 -> raise (EvalError(Codes.DivisionByZero, "division by zero"))
        | Div -> x / y |> check
        | Mod -> x % y |> check
        | Pow -> Builtins.pow x y |> check
        | And
        | Or -> failwith "unreachable"

/// Evaluates `e` with the compiled prelude functions and parameter bindings.
let eval (fns: CFn[]) (args: float[]) (e: CExpr) : float =
    let mutable calls = 0

    try
        evalCore fns args 0 &calls e
    with TaggedEvalError(code, msg) ->
        raise (EvalError(code, msg))

let isTrue (v: float) = v <> 0.0
