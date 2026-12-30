/// Top-level pure entry points for `RubberPlant.Synth` mutators
/// (`docs/bp5-model-v1.md` §3.3).
module RubberPlant.Synth.Mutate

open RubberPlant
open RubberPlant.Ast
open RubberPlant.Synth.Types

[<Literal>]
let private V1NotApplicableMessage =
    "v1.0 P1 language features are not supported by v0.3 mutators"

/// Applies a mutation operation directly to a parsed `Ast.File`.
let mutateAst (op: MutationOp) (seed: int64) (bounds: ParamBound list) (file: File) : MutationOutcome =
    if hasV1Features file then
        NotApplicable V1NotApplicableMessage
    else
        match op with
        | AlphaRename -> Rename.mutate seed file
        | ParamLetSingle -> ParamMutate.mutateLetSingle seed bounds file
        | ParamLetMulti -> ParamMutate.mutateLetMulti seed bounds file
        | ParamSettings -> ParamMutate.mutateSettings seed file
        | ParamFnConst -> ParamMutate.mutateFnConst seed file
        | StructStripWeight -> StructMutate.mutateStripWeight seed file
        | StructAddWeight -> StructMutate.mutateAddWeight seed file
        | StructInlineFn -> StructMutate.mutateInlineFn seed file
        | StructInlineAs -> StructMutate.mutateInlineAs seed file
        | StructStripQueryP -> StructMutate.mutateStripQueryP seed file
        | StructTruncateOrder -> StructMutate.mutateTruncateOrder seed file
        | StructStripGcOrgans -> StructMutate.mutateStripGcOrgans seed file
        | StructPolyGcSwap -> StructMutate.mutatePolyGcSwap seed file
        | FaultSyntax -> FaultInject.mutateSyntax seed file
        | FaultScope -> FaultInject.mutateScope seed file
        | FaultBudgetOrDomain -> FaultInject.mutateBudgetOrDomain seed file
        | FaultWarningOrBlank -> FaultInject.mutateWarningOrBlank seed file

/// Parses `source` and applies `op` deterministically with `seed` and `bounds`.
/// Returns `Error diags` if `source` fails to parse.
let mutate
    (op: MutationOp)
    (seed: int64)
    (bounds: ParamBound list)
    (source: string)
    : Result<MutationOutcome, Diagnostic list> =
    Parser.parse source |> Result.map (mutateAst op seed bounds)

/// Composes `ParamLetSingle` / `ParamLetMulti` followed by `AlphaRename` in the
/// spec-mandated order (`docs/bp5-model-v1.md` §3.3):
/// runs parameter perturbation FIRST against original `bounds` keys, then applies
/// the exact same rename bijection to both `BeforeSource` and `AfterSource` and
/// remaps changed parameter names in `MetadataJson`.
let mutateLetThenRename
    (multi: bool)
    (paramSeed: int64)
    (renameSeed: int64)
    (bounds: ParamBound list)
    (file: File)
    : MutationOutcome =
    if hasV1Features file then
        NotApplicable V1NotApplicableMessage
    else
        let paramRes =
            if multi then
                ParamMutate.mutateLetMultiCore paramSeed bounds file
            else
                ParamMutate.mutateLetSingleCore paramSeed bounds file

        match paramRes with
        | Error reason -> NotApplicable reason
        | Ok(mutatedAst, changes) ->
            let renameMap = Rename.buildRenameMap renameSeed file
            let beforeRenamed = Rename.applyRenameMap renameMap file
            let afterRenamed = Rename.applyRenameMap renameMap mutatedAst

            let remappedChanges =
                changes
                |> List.map (fun c ->
                    { c with
                        Name = renameMap.TryFind c.Name |> Option.defaultValue c.Name })

            let meta =
                writeJsonObject (fun w ->
                    w.WriteStartArray "changes"

                    for c in remappedChanges do
                        w.WriteStartObject()
                        w.WriteString("name", c.Name)
                        w.WriteNumber("old", c.OldValue)
                        w.WriteNumber("new", c.NewValue)
                        w.WriteString("scale", c.Scale)
                        w.WriteEndObject()

                    w.WriteEndArray()
                    w.WriteStartObject "rename_map"

                    for kv in renameMap do
                        w.WriteString(kv.Key, kv.Value)

                    w.WriteEndObject())

            let op = if multi then ParamLetMulti else ParamLetSingle
            makeResult op beforeRenamed afterRenamed meta
