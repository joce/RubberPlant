/// Semantics-preserving alpha-renaming mutator (`docs/bp5-model-v1.md` §3.3).
///
/// Consistently renames user-defined identifiers (modules, `let`s, `fn`s,
/// `include` surface aliases, `ignore`/`consider` entries, and `fn`/rule
/// parameters) across the flat no-shadowing namespace while strictly protecting
/// all reserved turtle names, query modules, built-ins, settings, keywords,
/// `"module"`, `"_"`, and non-identifier symbol modules.
module RubberPlant.Synth.Rename

open System
open System.Collections.Generic
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Synth.Types

/// Complete reserved identifier set protected from alpha-renaming.
let reservedNames: Set<string> =
    let s = HashSet<string>(StringComparer.Ordinal)

    for n in Checker.turtleNames do
        s.Add n |> ignore

    for n in turtleModuleNames do
        s.Add n |> ignore

    for n in queryModuleNames do
        s.Add n |> ignore

    for kv in Builtins.byName do
        s.Add kv.Key |> ignore

    for n in Builtins.specialBuiltinNames do
        s.Add n |> ignore

    for k in SettingKey.all do
        s.Add(SettingKey.name k) |> ignore

    for k in Parser.keywords do
        s.Add k |> ignore

    for k in Parser.futureReservedNames do
        s.Add k |> ignore

    s.Add "_" |> ignore
    Set.ofSeq s

/// True iff `name` is an identifier eligible for alpha-renaming.
/// Non-identifier single-char symbol modules (`not (Unicode.startsName name)`)
/// and reserved names are skipped.
let isRenamable (name: string) : bool =
    not (String.IsNullOrEmpty name)
    && Unicode.startsName name
    && not (reservedNames.Contains name)

type private IdentKind =
    | KindModule
    | KindLet
    | KindFn
    | KindParam

let private modulePool =
    [| "Axis"
       "Bough"
       "Shoot"
       "Whorl"
       "Crown"
       "Spur"
       "Sprig"
       "Twig"
       "Node"
       "Blade"
       "Frond"
       "Limb"
       "Stalk"
       "Tip"
       "Tier"
       "Arch"
       "Crest"
       "Cane"
       "Organ"
       "Petal"
       "Pod"
       "Cone"
       "Bud"
       "Tuft"
       "Fan"
       "Spray"
       "Cluster"
       "Vault"
       "Runner"
       "Tendril"
       "Apex"
       "Leader"
       "Scion"
       "Pith"
       "Bract"
       "Calyx" |]

let private letPool =
    [| "stem_len"
       "trunk_rad"
       "limb_ang"
       "crown_rad"
       "tier_gap"
       "leaf_span"
       "droop_k"
       "taper_r"
       "spread_a"
       "fork_ang"
       "step_len"
       "curl_deg"
       "whorl_a"
       "bough_l"
       "twig_l"
       "blade_w"
       "blade_l"
       "base_h"
       "pitch_a"
       "lean_a"
       "reach_r"
       "arch_k"
       "tip_s"
       "organ_r" |]

let private fnPool =
    [| "eval_curve"
       "calc_span"
       "blend_rad"
       "shape_ang"
       "scale_step"
       "profile_w"
       "wave_off"
       "taper_fn"
       "reach_fn"
       "pitch_fn"
       "arch_fn"
       "bend_fn"
       "width_fn"
       "bound_ok"
       "jitter_fn"
       "ring_off" |]

let private paramPool =
    [| "u"
       "v"
       "k"
       "m"
       "n"
       "r"
       "d"
       "w"
       "t"
       "p"
       "q"
       "a"
       "b"
       "c"
       "s"
       "h"
       "i"
       "j"
       "e"
       "g"
       "x"
       "y"
       "z"
       "l" |]

let private collectUserIdents (file: File) : (string * IdentKind) list =
    let seen = Dictionary<string, IdentKind>(StringComparer.Ordinal)
    let order = ResizeArray<string>()

    let record (kind: IdentKind) (name: string) =
        if isRenamable name then
            if not (seen.ContainsKey name) then
                seen[name] <- kind
                order.Add name

    let rec walkExpr (e: Expr) =
        match e with
        | Num _ -> ()
        | Ident(name, _) ->
            // Expressions only reference `let`s or params; if not yet seen, treat as param.
            record KindParam name
        | Call(name, args, _) ->
            record KindFn name

            for a in args do
                walkExpr a
        | FieldAccess(t, _, _) -> walkExpr t
        | RecordLit(_, _, fields, _) ->
            for _, _, v in fields do
                walkExpr v
        | RecordWith(t, fields, _) ->
            walkExpr t

            for _, _, v in fields do
                walkExpr v
        | IfExpr(bs, eb, _) ->
            for c, b, _ in bs do
                walkExpr c
                walkExpr b

            walkExpr eb
        | Neg x
        | Not x -> walkExpr x
        | Binary(_, a, b) ->
            walkExpr a
            walkExpr b

    let rec walkActual (elems: ActualString) =
        for e in elems do
            match e with
            | Module m ->
                record KindModule m.Name

                for a in m.Args do
                    walkExpr a
            | Branch b -> walkActual b
            | Cut -> ()

    let walkFormal (fm: FormalModule) =
        record KindModule fm.Name

        for p in fm.Params do
            match p with
            | PVar(name, _) -> record KindParam name
            | PNum _
            | PWild -> ()

    let rec walkRight (elems: RightElem list) =
        for e in elems do
            match e with
            | RModule fm -> walkFormal fm
            | RAny -> ()
            | RBranch b -> walkRight b

    let walkHead (h: Head) =
        for e in h.Left do
            match e with
            | LModule fm -> walkFormal fm
            | LAny -> ()

        walkFormal h.Pred
        walkRight h.Right

    // Pass 1: record declarations first so each identifier gets its primary role.
    for item in file do
        match item with
        | Let(name, _, _) -> record KindLet name
        | Fn d -> record KindFn d.Name
        | Include(name, _, _, _) -> record KindModule name
        | TimedRuleItem tr -> record KindModule tr.Name
        | RuleItem r -> record KindModule (Rule.head r).Pred.Name
        | _ -> ()

    // Pass 2: walk all uses in source order for deterministic ordering.
    for item in file do
        match item with
        | Settings(entries, _) ->
            for entry in entries do
                match entry with
                | ScalarEntry(_, e, _)
                | VectorExprEntry(_, e, _) -> walkExpr e
                | VectorEntry(_, x, y, z, _) ->
                    walkExpr x
                    walkExpr y
                    walkExpr z
        | Let(name, e, _) ->
            record KindLet name
            walkExpr e
        | Fn d ->
            record KindFn d.Name

            for p in d.Params do
                record KindParam p.Name

            match d.Body with
            | FnExprBody body -> walkExpr body
            | FnBlockBody _ -> ()
        | Include(name, _, _, _) -> record KindModule name
        | Ignore(names, _)
        | Consider(names, _) ->
            for n, _ in names do
                record KindModule n
        | Axiom(succ, _) -> walkActual succ
        | RuleItem(Production(head, body, _)) ->
            walkHead head

            match body with
            | ProdSimple s -> walkActual s
            | ProdBlock _ -> ()
            | ProdGuarded(bs, e) ->
                for b in bs do
                    walkExpr b.Guard
                    walkActual b.Successor

                Option.iter walkActual e
            | ProdWeighted(bs, e) ->
                for b in bs do
                    Option.iter walkExpr b.Guard
                    walkExpr b.Weight
                    walkActual b.Successor

                Option.iter walkActual e
        | RuleItem(Interpretation(head, body, _)) ->
            walkHead head

            match body with
            | InterpSimple s -> walkActual s
            | InterpBlock _ -> ()
            | InterpGuarded(bs, e) ->
                for b in bs do
                    walkExpr b.Guard
                    walkActual b.Successor

                Option.iter walkActual e
        | TimedRuleItem tr ->
            record KindModule tr.Name
            walkExpr tr.TerminalAge
            walkActual tr.Successor
        | Record _
        | ModuleDeclItem _
        | Curve _
        | Contour _
        | Schedule _
        | Group _ -> ()

    [ for name in order -> name, seen[name] ]

/// Builds a deterministic collision-free bijection `oldName -> newName` for
/// all renamable identifiers in `file`.
let buildRenameMap (seed: int64) (file: File) : Map<string, string> =
    let idents = collectUserIdents file

    if idents.IsEmpty then
        Map.empty
    else
        let mutable rng = Rng.create seed
        let modOrder = rngShuffle &rng modulePool
        let letOrder = rngShuffle &rng letPool
        let fnOrder = rngShuffle &rng fnPool
        let paramOrder = rngShuffle &rng paramPool

        let used = HashSet<string>(reservedNames, StringComparer.Ordinal)

        // Reserve all existing names too so no new name collides with any
        // unrenamed identifier or creates an identity mapping.
        for oldName, _ in idents do
            used.Add oldName |> ignore

        let cursors = [| 0; 0; 0; 0 |]
        let mutable suffixCounter = 1

        let nextFrom (pool: string array) (slot: int) (fallbackPrefix: string) (oldName: string) =
            let mutable picked: string option = None

            while picked.IsNone && cursors[slot] < pool.Length do
                let cand = pool[cursors[slot]]
                cursors[slot] <- cursors[slot] + 1

                if cand <> oldName && isRenamable cand && used.Add cand then
                    picked <- Some cand

            while picked.IsNone do
                let baseName = pool[suffixCounter % pool.Length]
                let cand = $"%s{fallbackPrefix}%s{baseName}_%s{string suffixCounter}"
                suffixCounter <- suffixCounter + 1

                if cand <> oldName && isRenamable cand && used.Add cand then
                    picked <- Some cand

            picked.Value

        let mutable mapping = Map.empty<string, string>

        for oldName, kind in idents do
            let fresh =
                match kind with
                | KindModule -> nextFrom modOrder 0 "" oldName
                | KindLet -> nextFrom letOrder 1 "" oldName
                | KindFn -> nextFrom fnOrder 2 "" oldName
                | KindParam -> nextFrom paramOrder 3 "p_" oldName

            mapping <- mapping.Add(oldName, fresh)

        mapping

/// Applies a rename map consistently across every AST construct in `file`.
/// `Include` `.s` file paths are strictly preserved.
let applyRenameMap (renameMap: Map<string, string>) (file: File) : File =
    if renameMap.IsEmpty then
        file
    else
        let mapName (name: string) =
            match renameMap.TryFind name with
            | Some fresh -> fresh
            | None -> name

        let rec mapExpr (e: Expr) : Expr =
            match e with
            | Num v -> Num v
            | Ident(n, p) -> Ident(mapName n, p)
            | Call(n, args, p) -> Call(mapName n, args |> List.map mapExpr, p)
            | FieldAccess(t, f, fp) -> FieldAccess(mapExpr t, f, fp)
            | RecordLit(tn, tp, fs, p) -> RecordLit(tn, tp, fs |> List.map (fun (fn, fp, v) -> fn, fp, mapExpr v), p)
            | RecordWith(t, fs, p) -> RecordWith(mapExpr t, fs |> List.map (fun (fn, fp, v) -> fn, fp, mapExpr v), p)
            | IfExpr(bs, eb, p) ->
                IfExpr(bs |> List.map (fun (c, b, bp) -> mapExpr c, mapExpr b, bp), mapExpr eb, p)
            | Neg x -> Neg(mapExpr x)
            | Not x -> Not(mapExpr x)
            | Binary(op, a, b) -> Binary(op, mapExpr a, mapExpr b)

        let rec mapActual (elems: ActualString) : ActualString =
            elems
            |> List.map (function
                | Module m ->
                    Module
                        { m with
                            Name = mapName m.Name
                            Args = m.Args |> List.map mapExpr }
                | Branch b -> Branch(mapActual b)
                | Cut -> Cut)

        let mapPattern =
            function
            | PVar(n, p) -> PVar(mapName n, p)
            | PNum v -> PNum v
            | PWild -> PWild

        let mapFormal (fm: FormalModule) : FormalModule =
            { fm with
                Name = mapName fm.Name
                Params = fm.Params |> List.map mapPattern }

        let rec mapRight (elems: RightElem list) : RightElem list =
            elems
            |> List.map (function
                | RModule fm -> RModule(mapFormal fm)
                | RAny -> RAny
                | RBranch b -> RBranch(mapRight b))

        let mapHead (h: Head) : Head =
            { Left =
                h.Left
                |> List.map (function
                    | LModule fm -> LModule(mapFormal fm)
                    | LAny -> LAny)
              LeftKind = h.LeftKind
              Pred = mapFormal h.Pred
              Right = mapRight h.Right
              RightKind = h.RightKind }

        let mapRule (r: Rule) : Rule =
            match r with
            | Production(head, body, pos) ->
                let newBody =
                    match body with
                    | ProdSimple s -> ProdSimple(mapActual s)
                    | ProdBlock _ as b -> b
                    | ProdGuarded(bs, e) ->
                        ProdGuarded(
                            bs
                            |> List.map (fun b ->
                                { Guard = mapExpr b.Guard
                                  Successor = mapActual b.Successor }),
                            Option.map mapActual e
                        )
                    | ProdWeighted(bs, e) ->
                        ProdWeighted(
                            bs
                            |> List.map (fun b ->
                                { Guard = Option.map mapExpr b.Guard
                                  Weight = mapExpr b.Weight
                                  Successor = mapActual b.Successor }),
                            Option.map mapActual e
                        )

                Production(mapHead head, newBody, pos)
            | Interpretation(head, body, pos) ->
                let newBody =
                    match body with
                    | InterpSimple s -> InterpSimple(mapActual s)
                    | InterpBlock _ as b -> b
                    | InterpGuarded(bs, e) ->
                        InterpGuarded(
                            bs
                            |> List.map (fun b ->
                                { Guard = mapExpr b.Guard
                                  Successor = mapActual b.Successor }),
                            Option.map mapActual e
                        )

                Interpretation(mapHead head, newBody, pos)

        file
        |> List.map (function
            | Settings(entries, pos) ->
                let mapped =
                    entries
                    |> List.map (function
                        | ScalarEntry(k, e, ep) -> ScalarEntry(k, mapExpr e, ep)
                        | VectorEntry(k, x, y, z, ep) -> VectorEntry(k, mapExpr x, mapExpr y, mapExpr z, ep)
                        | VectorExprEntry(k, e, ep) -> VectorExprEntry(k, mapExpr e, ep))

                Settings(mapped, pos)
            | Let(n, e, pos) -> Let(mapName n, mapExpr e, pos)
            | Fn d ->
                Fn
                    { d with
                        Name = mapName d.Name
                        Params = d.Params |> List.map (fun p -> { p with Name = mapName p.Name })
                        Body =
                            match d.Body with
                            | FnExprBody e -> FnExprBody(mapExpr e)
                            | FnBlockBody _ as b -> b }
            | Include(n, np, path, pos) -> Include(mapName n, np, path, pos)
            | Ignore(names, pos) -> Ignore(names |> List.map (fun (n, p) -> mapName n, p), pos)
            | Consider(names, pos) -> Consider(names |> List.map (fun (n, p) -> mapName n, p), pos)
            | Axiom(succ, pos) -> Axiom(mapActual succ, pos)
            | RuleItem r -> RuleItem(mapRule r)
            | TimedRuleItem tr ->
                TimedRuleItem
                    { tr with
                        Name = mapName tr.Name
                        TerminalAge = mapExpr tr.TerminalAge
                        Successor = mapActual tr.Successor }
            | (Record _ | ModuleDeclItem _ | Curve _ | Contour _ | Schedule _ | Group _) as other -> other)

/// Serializes `renameMap` to JSON `{"rename_map":{...}}` sorted by key.
let serializeRenameMetadata (renameMap: Map<string, string>) : string =
    writeJsonObject (fun w ->
        w.WriteStartObject "rename_map"

        for kv in renameMap do
            w.WriteString(kv.Key, kv.Value)

        w.WriteEndObject())

/// Runs the `AlphaRename` invariant mutator on `file`.
let mutate (seed: int64) (file: File) : MutationOutcome =
    let renameMap = buildRenameMap seed file

    if renameMap.IsEmpty then
        NotApplicable "no user-defined identifiers to rename"
    else
        let renamed = applyRenameMap renameMap file
        makeResult AlphaRename file renamed (serializeRenameMetadata renameMap)
