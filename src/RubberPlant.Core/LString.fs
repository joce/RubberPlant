/// Runtime module strings: the axiom, derived strings and drawing strings.
module RubberPlant.LString

open System.Globalization
open System.Text

/// One element of a module string. Brackets are kept flat, as in the book,
/// which makes bracket-aware context matching a walk over an array.
type Sym =
    | Push
    | Pop
    /// The cut `%` (v0.2): the next derivation step drops the rest of its branch.
    | Cut
    | Mod of name: string * args: float[]

type LString = Sym[]

let formatNumber (v: float) =
    v.ToString("R", CultureInfo.InvariantCulture)

/// Formats a string using `formatArgs` for each `Mod(name, args)` (returning `None`
/// for unparenthesized modules or `Some "a,b"` for parenthesized argument text).
/// Names are separated by a space only where needed (`F F`); the empty string is `empty`.
let formatWith (formatArgs: string -> float[] -> string option) (s: LString) : string =
    let sb = StringBuilder()
    // Whether the text so far ends with a name character.
    let mutable afterName = false

    for sym in s do
        match sym with
        | Push ->
            sb.Append '[' |> ignore
            afterName <- false
        | Pop ->
            sb.Append ']' |> ignore
            afterName <- false
        | Cut ->
            sb.Append '%' |> ignore
            afterName <- false
        | Mod(name, args) ->
            if afterName && Unicode.startsName name then
                sb.Append ' ' |> ignore

            sb.Append name |> ignore

            match formatArgs name args with
            | Some argText ->
                sb.Append('(').Append(argText).Append(')') |> ignore
                afterName <- false
            | None -> afterName <- Unicode.endsName name

    if s.Length = 0 then "empty" else sb.ToString()

/// Formats a string so it can be read back as an axiom: names are separated
/// by a space only where needed (`F F`), everything else is concatenated.
/// The empty string is `empty`.
let format (s: LString) : string =
    formatWith
        (fun _ args ->
            if args.Length = 0 then
                None
            else
                Some(args |> Array.map formatNumber |> String.concat ","))
        s

/// For each bracket, the index of its partner (-1 for modules).
let matchBrackets (s: LString) : int[] =
    let partner = Array.create s.Length -1
    let stack = System.Collections.Generic.Stack<int>()

    for i in 0 .. s.Length - 1 do
        match s[i] with
        | Push -> stack.Push i
        | Pop ->
            let j = stack.Pop()
            partner[i] <- j
            partner[j] <- i
        | Cut
        | Mod _ -> ()

    partner
