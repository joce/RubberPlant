module RubberPlant.Synth.Tests.MutateTests

open System
open System.IO
open System.Text.Json
open Expecto
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Model
open RubberPlant.Synth
open RubberPlant.Synth.Types

let private repoRoot = Path.GetFullPath(Path.Combine(__SOURCE_DIRECTORY__, "..", ".."))

let private loadManifestFiles (manifestRel: string) (baseRel: string) : (string * string * ParamBound list) list =
    let manifestPath = Path.Combine(repoRoot, manifestRel)
    let baseDir = Path.Combine(repoRoot, baseRel)
    use doc = JsonDocument.Parse(File.ReadAllText manifestPath)
    let root = doc.RootElement

    let entries =
        let mutable arr = Unchecked.defaultof<JsonElement>

        if root.TryGetProperty("families", &arr) then
            arr
        else
            root.GetProperty("species")

    [ for item in entries.EnumerateArray() do
          let relPath = item.GetProperty("path").GetString()
          let fullPath = Path.Combine(baseDir, relPath)

          let id =
              let mutable p = Unchecked.defaultof<JsonElement>

              if item.TryGetProperty("family_id", &p) then
                  p.GetString()
              elif item.TryGetProperty("species_id", &p) then
                  p.GetString()
              else
                  Path.GetFileNameWithoutExtension relPath

          let bounds =
              let mutable tp = Unchecked.defaultof<JsonElement>

              if item.TryGetProperty("tunable_params", &tp) && tp.ValueKind = JsonValueKind.Object then
                  [ for prop in tp.EnumerateObject() do
                        let v = prop.Value

                        { Name = prop.Name
                          Min = v.GetProperty("min").GetDouble()
                          Max = v.GetProperty("max").GetDouble()
                          Default = v.GetProperty("default").GetDouble()
                          Scale = v.GetProperty("scale").GetString() } ]
              else
                  []

          yield id, File.ReadAllText fullPath, bounds ]

let private loadArchetype (relPath: string) : string =
    File.ReadAllText(Path.Combine(repoRoot, relPath))

let private mustParse (src: string) : Ast.File =
    match Parser.parse src with
    | Ok ast -> ast
    | Error diags -> failtestf "parse failed: %A" diags

let private mustRun (seed: int64) (src: string) : Model * Diagnostic list * Pipeline.Output * Stats.Stats =
    let ast = mustParse src

    match compileAndAnalyze verifyLimits seed ast with
    | Ok res -> res
    | Error diags -> failtestf "compile/run failed: %A" diags

let private expectApplied (label: string) (res: Result<MutationOutcome, Diagnostic list>) : MutationResult =
    match res with
    | Ok(Applied r) -> r
    | Ok(NotApplicable reason) -> failtestf "%s: expected Applied, got NotApplicable(%s)" label reason
    | Ok(Failed reason) -> failtestf "%s: expected Applied, got Failed(%s)" label reason
    | Error diags -> failtestf "%s: expected Applied, got parse Error(%A)" label diags

let private expectNotApplicable (label: string) (res: Result<MutationOutcome, Diagnostic list>) =
    match res with
    | Ok(NotApplicable _) -> ()
    | Ok(Applied r) -> failtestf "%s: expected NotApplicable, got Applied(%s)" label r.MetadataJson
    | Ok(Failed reason) -> failtestf "%s: expected NotApplicable, got Failed(%s)" label reason
    | Error diags -> failtestf "%s: expected NotApplicable, got parse Error(%A)" label diags

let private parseJson (s: string) = JsonDocument.Parse s

[<Tests>]
let wireAndBoundsTests =
    testList
        "Synth.Types wire names and bounds JSON"
        [ test "all 17 MutationOp wire names round-trip strictly in snake_case" {
              Expect.equal MutationOp.all.Length 17 "exactly 17 mutation ops"
              let wireNames = MutationOp.all |> List.map MutationOp.toWireName
              Expect.equal (List.distinct wireNames).Length 17 "all wire names distinct"

              for op in MutationOp.all do
                  let wire = MutationOp.toWireName op
                  Expect.equal (MutationOp.tryParse wire) (Some op) $"round-trip %s{wire}"
                  Expect.isTrue (wire = wire.ToLowerInvariant()) $"lowercase snake_case: %s{wire}"

              for bad in [ ""; "AlphaRename"; "alpha-rename"; "unknown_op"; "ALPHA_RENAME" ] do
                  Expect.equal (MutationOp.tryParse bad) None $"rejects %s{bad}"
          }

          test "MutationOp directions match BP.5 spec" {
              Expect.equal (MutationOp.direction AlphaRename) "invariant" "alpha_rename"

              for op in [ ParamLetSingle; ParamLetMulti; ParamSettings; ParamFnConst; StructAddWeight; StructPolyGcSwap ] do
                  Expect.equal (MutationOp.direction op) "forward" $"forward: %A{op}"

              for op in [ StructStripWeight; StructInlineFn; StructInlineAs; StructStripQueryP; StructTruncateOrder; StructStripGcOrgans ] do
                  Expect.equal (MutationOp.direction op) "reverse_ablation" $"reverse_ablation: %A{op}"

              for op in [ FaultSyntax; FaultScope; FaultBudgetOrDomain; FaultWarningOrBlank ] do
                  Expect.equal (MutationOp.direction op) "fault_inject" $"fault_inject: %A{op}"
          }

          test "parseBoundsJson validates linear/log bounds and rejects invalid payloads" {
              let validJson =
                  """[{"name":"trunk_h","min":1.5,"max":5.0,"default":3.0,"scale":"linear","description":"height"},{"name":"step","min":0.2,"max":2.0,"default":0.8,"scale":"log"}]"""

              match parseBoundsJson validJson with
              | Error msg -> failtestf "unexpected error: %s" msg
              | Ok bs ->
                  Expect.equal bs.Length 2 "2 bounds"
                  Expect.equal bs[0].Name "trunk_h" "name 0"
                  Expect.equal bs[1].Scale "log" "scale 1"

              for bad in
                  [ ""
                    "{}"
                    "[123]"
                    """[{"name":"x","min":5,"max":2,"default":3,"scale":"linear"}]"""
                    """[{"name":"x","min":0,"max":2,"default":1,"scale":"log"}]"""
                    """[{"name":"x","min":1,"max":2,"default":1.5,"scale":"exp"}]"""
                    """[{"name":"","min":1,"max":2,"default":1.5,"scale":"linear"}]"""
                    """[{"name":"x","min":1,"max":2,"scale":"linear"}]"""
                    """[{"name":"x","min":1,"max":2,"default":1.5,"scale":"linear","extra":1}]"""
                    """[{"name":"x","name":"y","min":1,"max":2,"default":1.5,"scale":"linear"}]"""
                    """[{"name":"x","min":1,"max":2,"default":1.5,"scale":"linear"},{"name":"x","min":3,"max":4,"default":3.5,"scale":"linear"}]""" ] do
                  match parseBoundsJson bad with
                  | Ok _ -> failtestf "expected error for: %s" bad
                  | Error _ -> ()
          }

          test "tryNumericLiteral normalizes -0.0 to +0.0" {
              match tryNumericLiteral (Neg(Num 0.0)) with
              | Some v -> Expect.equal (BitConverter.DoubleToInt64Bits v) (BitConverter.DoubleToInt64Bits 0.0) "+0.0 bits"
              | None -> failtest "expected Some 0.0"
          } ]

[<Tests>]
let alphaRenameTests =
    testList
        "Synth.Rename (AlphaRename)"
        [ test "protects all reserved identifiers, symbol modules, and include paths" {
              let src =
                  """settings { derivations = 2; angle = 25; step = 1; width = 0.2; taper = 10; elasticity = 0.1; tropism = (0, -1, 0); width_scale = 1; }
let my_len = 1.5;
let my_ang = 30;
fn my_curve(t) = clamp(smoothstep(0, 1, t) + sin(t) + cos(t) + lerp(0.5, 1.0, t), 0, 2);
include LeafSurf = "surfaces/leaf.s";
ignore: + -;
axiom: ContourSides(6) ContourCircle StartGC !(my_len * 0.2) F(my_len) EndGC ?P(0, 0, 0) ?H(0, 0, 0) Stem(my_len) ~LeafSurf;
?P(_, py, _) < Stem(len) :
  when py > -5 -> ContourCup(0.3) ScaleContour(1, 0.4) +(my_ang) F(len * my_curve(0.5)) @ Node(len * 0.8)
  else -> ContourV(0.2) ContourFlat F(len);
?P(_, _, _) -> empty;
?H(_, _, _) -> empty;
Node(s) as G(s) f(s * 0.2) { . +(30) f(s * 0.4) -(60) f(s * 0.4) };
"""

              let res = expectApplied "alpha_rename reserved test" (Mutate.mutate AlphaRename 42L [] src)
              Expect.equal res.Direction "invariant" "direction"
              Expect.stringContains res.AfterSource "include " "include preserved"
              Expect.stringContains res.AfterSource "\"surfaces/leaf.s\"" "include .s path never renamed"

              // All reserved names must remain intact in AfterSource
              for kept in
                  [ "ContourSides"
                    "ContourCircle"
                    "StartGC"
                    "EndGC"
                    "ContourCup"
                    "ScaleContour"
                    "ContourV"
                    "ContourFlat"
                    "?P"
                    "?H"
                    "clamp"
                    "smoothstep"
                    "sin"
                    "cos"
                    "lerp"
                    "@"
                    "~" ] do
                  Expect.stringContains res.AfterSource kept $"reserved token kept: %s{kept}"

              // Parse metadata rename_map and verify bijection + no reserved keys
              use doc = parseJson res.MetadataJson
              let rm = doc.RootElement.GetProperty "rename_map"
              let pairs = [ for p in rm.EnumerateObject() -> p.Name, p.Value.GetString() ]
              let keys = pairs |> List.map fst |> Set.ofList
              let vals = pairs |> List.map snd |> Set.ofList
              Expect.equal keys.Count vals.Count "strictly bijective"
              Expect.isTrue (Set.isEmpty (Set.intersect keys Rename.reservedNames)) "no reserved keys renamed"
              Expect.isTrue (Set.isEmpty (Set.intersect vals Rename.reservedNames)) "no reserved target names"

              for k, v in pairs do
                  Expect.notEqual k v $"actually renamed %s{k}"

              for userIdent in [ "my_len"; "my_ang"; "my_curve"; "LeafSurf"; "Stem"; "Node"; "t"; "py"; "len"; "s" ] do
                  Expect.isTrue (keys.Contains userIdent) $"user ident renamed: %s{userIdent}"

              // Verify bit-identical Stats.Geometry (excluding surface load since leaf.s isn't loaded)
              let _, _, _, sBefore = mustRun 0L res.BeforeSource
              let _, _, _, sAfter = mustRun 0L res.AfterSource
              Expect.equal sAfter.Geometry sBefore.Geometry "bit-identical geometry"
          }

          test "handles timed at rules and consider: cleanly" {
              let src =
                  """settings { time = 2.5; }
let rate = 1.5;
consider: Apex Seg;
axiom: Apex(0);
Apex at 1 -> Seg(0) Apex(0);
Seg(age) as F(rate * age);
"""

              let res = expectApplied "timed alpha_rename" (Mutate.mutate AlphaRename 9L [] src)
              let _, _, _, sBefore = mustRun 0L res.BeforeSource
              let _, _, _, sAfter = mustRun 0L res.AfterSource
              Expect.equal sAfter.Geometry sBefore.Geometry "timed geometry identical"
              Expect.equal sAfter.Derivation.TotalRuleFirings sBefore.Derivation.TotalRuleFirings "same firings"
          }

          test "returns NotApplicable when file has no user identifiers" {
              expectNotApplicable "no user idents" (Mutate.mutate AlphaRename 0L [] "axiom: F + F;\nF -> F - F;\n")
          }

          test "preserves bit-identical geometry and mapped rule_firings across all 67 corpus + landed synth_corpus archetypes" {
              let corpusEntries = loadManifestFiles "corpus/manifest.json" "corpus"
              let synthEntries = loadManifestFiles "synth_corpus/manifest.json" "synth_corpus"
              let allEntries = corpusEntries @ synthEntries
              Expect.equal corpusEntries.Length 67 "67 corpus families"
              Expect.isGreaterThanOrEqual synthEntries.Length 45 "at least 45 landed synth_corpus species"

              for idx, (fid, src, _) in List.indexed allEntries do
                  let seed = int64 (idx + 1)
                  let res = expectApplied $"alpha_rename %s{fid}" (Mutate.mutate AlphaRename seed [] src)
                  let res2 = expectApplied $"alpha_rename det %s{fid}" (Mutate.mutate AlphaRename seed [] src)
                  Expect.equal res2 res $"deterministic on %s{fid}"

                  use doc = parseJson res.MetadataJson

                  let renameMap =
                      [ for p in doc.RootElement.GetProperty("rename_map").EnumerateObject() ->
                            p.Name, p.Value.GetString() ]
                      |> Map.ofList

                  let _, _, _, sBefore = mustRun 0L res.BeforeSource
                  let _, _, _, sAfter = mustRun 0L res.AfterSource
                  Expect.equal sAfter.Geometry sBefore.Geometry $"bit-identical Stats.Geometry on %s{fid}"
                  Expect.equal sAfter.Derivation.Steps sBefore.Derivation.Steps $"steps on %s{fid}"
                  Expect.equal sAfter.Derivation.DerivedModules sBefore.Derivation.DerivedModules $"derived_modules on %s{fid}"
                  Expect.equal sAfter.Derivation.DrawingModules sBefore.Derivation.DrawingModules $"drawing_modules on %s{fid}"
                  Expect.equal sAfter.Derivation.TotalRuleFirings sBefore.Derivation.TotalRuleFirings $"total_rule_firings on %s{fid}"

                  let mappedBefore =
                      sBefore.Derivation.RuleFirings
                      |> List.map (fun rf ->
                          let mappedPred = renameMap.TryFind rf.Predecessor |> Option.defaultValue rf.Predecessor
                          mappedPred, rf.Arity, rf.Count)
                      |> List.sort

                  let afterFirings =
                      sAfter.Derivation.RuleFirings
                      |> List.map (fun rf -> rf.Predecessor, rf.Arity, rf.Count)
                      |> List.sort

                  Expect.equal afterFirings mappedBefore $"rule_firings bijection modulo line on %s{fid}"
          } ]

[<Tests>]
let paramMutateTests =
    testList
        "Synth.ParamMutate"
        [ test "ParamLetSingle respects linear and log bounds, integer-like rounding, and determinism" {
              let src =
                  """settings { derivations = 3; angle = 25; }
let trunk_h = 4.0;
let step_k = 1.0;
let count_n = 5;
axiom: A(count_n);
A(k) : when k > 0 -> F(trunk_h * 0.25) [ +(25) F(step_k) ] A(k - 1) else -> F(step_k);
"""

              let bounds =
                  [ { Name = "trunk_h"; Min = 2.0; Max = 8.0; Default = 4.0; Scale = "linear" }
                    { Name = "step_k"; Min = 0.4; Max = 2.5; Default = 1.0; Scale = "log" }
                    { Name = "count_n"; Min = 2.0; Max = 8.0; Default = 5.0; Scale = "linear" } ]

              for seed in [ 0L; 1L; 2L; 3L; 4L; 5L ] do
                  let r1 = expectApplied $"single seed %d{seed}" (Mutate.mutate ParamLetSingle seed bounds src)
                  let r2 = expectApplied $"single det %d{seed}" (Mutate.mutate ParamLetSingle seed bounds src)
                  Expect.equal r2 r1 "deterministic"
                  Expect.equal r1.Direction "forward" "direction"
                  Expect.notEqual r1.BeforeSource r1.AfterSource "source changed"

                  use doc = parseJson r1.MetadataJson
                  let changes = doc.RootElement.GetProperty "changes"
                  Expect.equal (changes.GetArrayLength()) 1 "exactly 1 changed let"
                  let c = changes[0]
                  let name = c.GetProperty("name").GetString()
                  let oldV = c.GetProperty("old").GetDouble()
                  let newV = c.GetProperty("new").GetDouble()
                  let b = bounds |> List.find (fun x -> x.Name = name)
                  Expect.isGreaterThanOrEqual newV b.Min "new >= min"
                  Expect.isLessThanOrEqual newV b.Max "new <= max"
                  Expect.notEqual newV oldV "actually shifted"

                  if name = "count_n" then
                      Expect.equal (Math.Floor newV) newV "integer count stayed integer"

                  let _, cw, out, stats = mustRun 0L r1.AfterSource
                  Expect.isEmpty (cw @ out.Warnings) "0 warnings"
                  Expect.isGreaterThan (totalPrimitives stats.Geometry) 0 "non-empty geometry"
          }

          test "ParamLetSingle returns NotApplicable when no lets match bounds" {
              let src = "let a = 2.0;\naxiom: F(a);\n"

              let unmatched =
                  [ { Name = "nonexistent"; Min = 1.0; Max = 3.0; Default = 2.0; Scale = "linear" } ]

              expectNotApplicable "unmatched bounds" (Mutate.mutate ParamLetSingle 0L unmatched src)
              expectNotApplicable "no lets" (Mutate.mutate ParamLetSingle 0L [] "axiom: F;\n")
          }

          test "ParamLetMulti perturbs 2 to 3 distinct lets and returns NotApplicable for < 2 lets" {
              let cedar = loadArchetype "corpus/archetypes/conifer_layered_cedar.rp"
              let r = expectApplied "cedar multi" (Mutate.mutate ParamLetMulti 3L [] cedar)
              use doc = parseJson r.MetadataJson
              let changes = doc.RootElement.GetProperty "changes"
              let count = changes.GetArrayLength()
              Expect.isTrue (count = 2 || count = 3) $"expected 2 or 3 changes, got %d{count}"
              let names = [ for i in 0 .. count - 1 -> changes[i].GetProperty("name").GetString() ]
              Expect.equal (List.distinct names).Length count "all changed lets distinct"
              let _, cw, out, stats = mustRun 0L r.AfterSource
              Expect.isEmpty (cw @ out.Warnings) "0 warnings"
              Expect.isGreaterThan (totalPrimitives stats.Geometry) 0 "non-empty geometry"

              expectNotApplicable "only 1 let" (Mutate.mutate ParamLetMulti 0L [] "let a = 1.0;\naxiom: F(a);\n")
          }

          test "ParamSettings perturbs settings cleanly and handles tropism + scalars" {
              let src =
                  """settings { derivations = 3; angle = 25; elasticity = 0.2; tropism = (0, -1, 0); }
axiom: F;
F -> F [ + F ] [ - F ];
"""

              for seed in [ 0L; 1L; 2L; 3L ] do
                  let r = expectApplied $"settings seed %d{seed}" (Mutate.mutate ParamSettings seed [] src)
                  Expect.notEqual r.BeforeSource r.AfterSource "settings changed"
                  let _, cw, out, stats = mustRun 0L r.AfterSource
                  Expect.isEmpty (cw @ out.Warnings) "0 warnings"
                  Expect.isGreaterThan (totalPrimitives stats.Geometry) 0 "non-empty geometry"

              expectNotApplicable "no settings" (Mutate.mutate ParamSettings 0L [] "axiom: F;\n")
          }

          test "ParamFnConst perturbs safe literals inside fn while guarding smoothstep/clamp domains" {
              let magnolia = loadArchetype "synth_corpus/archetypes/broadleaf_southern_magnolia.rp"
              let r = expectApplied "magnolia fn const" (Mutate.mutate ParamFnConst 5L [] magnolia)
              Expect.notEqual r.BeforeSource r.AfterSource "fn const changed"
              use doc = parseJson r.MetadataJson
              Expect.notEqual (doc.RootElement.GetProperty("old").GetDouble()) (doc.RootElement.GetProperty("new").GetDouble()) "value changed"
              let _, cw, out, stats = mustRun 0L r.AfterSource
              Expect.isEmpty (cw @ out.Warnings) "0 warnings"
              Expect.isGreaterThan (totalPrimitives stats.Geometry) 0 "non-empty geometry"

              // File with no fn -> NotApplicable
              expectNotApplicable "no fn" (Mutate.mutate ParamFnConst 0L [] "axiom: F;\n")
              // File where fn only has protected clamp(x, 0, 1) and smoothstep(0, 1, x) -> NotApplicable
              let onlyGuarded = "fn shape(x) = smoothstep(0, 1, clamp(x, 0, 1));\naxiom: F(shape(0.5));\n"
              let _, _, _, _ = mustRun 0L onlyGuarded
              expectNotApplicable "only protected domain constants" (Mutate.mutate ParamFnConst 0L [] onlyGuarded)

              // P0-1 regression: smoothstep/clamp with compound non-literal edge must keep literal_index synchronized
              for label, src, expectedKept in
                  [ "smoothstep(0, t+1, t) + 2.5",
                    "fn shape(t) = smoothstep(0.0, t + 1.0, t) + 2.5;\naxiom: F(shape(0.5));\n",
                    "smoothstep(0, t + 1, t)"
                    "clamp(t, 0, t+1) + 2.5",
                    "fn shape(t) = clamp(t, 0.0, t + 1.0) + 2.5;\naxiom: F(shape(0.5));\n",
                    "clamp(t, 0, t + 1)"
                    "smoothstep(t-1, 1, t) + 2.5",
                    "fn shape(t) = smoothstep(t - 1.0, 1.0, t) + 2.5;\naxiom: F(shape(0.5));\n",
                    "smoothstep(t - 1, 1, t)" ] do
                  let rf = expectApplied label (Mutate.mutate ParamFnConst 0L [] src)
                  Expect.stringContains rf.AfterSource expectedKept $"kept compound domain call intact: %s{label}"
                  use doc = parseJson rf.MetadataJson
                  Expect.floatClose Accuracy.veryHigh (doc.RootElement.GetProperty("old").GetDouble()) 2.5 $"old == 2.5 (%s{label})"
                  Expect.equal (doc.RootElement.GetProperty("literal_index").GetInt32()) 2 $"literal_index == 2 (%s{label})"
                  Expect.notEqual (doc.RootElement.GetProperty("new").GetDouble()) 2.5 $"mutated 2.5 (%s{label})"
                  let _, cw, out, _ = mustRun 0L rf.AfterSource
                  Expect.isEmpty (cw @ out.Warnings) $"0 warnings (%s{label})"
          }

          test "ParamLetSingle handles adversarial large integer bounds and +/-1e308 wide bounds without overflow or OOM" {
              // P0-2a: large integers exceeding Int32.MaxValue (1e10 .. 1e12)
              let srcBig = "let big_n = 500000000000;\naxiom: F(1 + 0 * big_n);\n"
              let boundsBig = [ { Name = "big_n"; Min = 1e10; Max = 1e12; Default = 5e11; Scale = "linear" } ]

              for seed in 0L .. 4L do
                  let r = expectApplied $"big_n seed %d{seed}" (Mutate.mutate ParamLetSingle seed boundsBig srcBig)
                  use doc = parseJson r.MetadataJson
                  let ch = doc.RootElement.GetProperty "changes"
                  let newV = ch[0].GetProperty("new").GetDouble()
                  Expect.isTrue (Double.IsFinite newV) "finite"
                  Expect.isGreaterThanOrEqual newV 1e10 "new >= 1e10"
                  Expect.isLessThanOrEqual newV 1e12 "new <= 1e12"
                  Expect.equal (Math.Floor newV) newV "integer"
                  Expect.notEqual newV 5e11 "shifted"

              // P0-2b: huge span [0, 1_000_000_000] must be O(1) without allocating a 1B-element array
              let srcHuge = "let huge_n = 500000000;\naxiom: F(1 + 0 * huge_n);\n"
              let boundsHuge = [ { Name = "huge_n"; Min = 0.0; Max = 1_000_000_000.0; Default = 500_000_000.0; Scale = "linear" } ]
              let sw = Diagnostics.Stopwatch.StartNew()

              for seed in 0L .. 4L do
                  let r = expectApplied $"huge_n seed %d{seed}" (Mutate.mutate ParamLetSingle seed boundsHuge srcHuge)
                  use doc = parseJson r.MetadataJson
                  let ch = doc.RootElement.GetProperty "changes"
                  let newV = ch[0].GetProperty("new").GetDouble()
                  Expect.isGreaterThanOrEqual newV 0.0 "new >= 0"
                  Expect.isLessThanOrEqual newV 1_000_000_000.0 "new <= 1e9"
                  Expect.equal (Math.Floor newV) newV "integer"
                  Expect.notEqual newV 500_000_000.0 "shifted"

              sw.Stop()
              Expect.isLessThan sw.ElapsedMilliseconds 2000L "O(1) fast sampling for 1e9 integer range"

              // P1-3: wide float bounds [-1e308, 1e308] where (hi - lo) overflows double
              let srcWide = "let wide_x = 0.0;\naxiom: F(1 + 0 * wide_x);\n"
              let boundsWide = [ { Name = "wide_x"; Min = -1e308; Max = 1e308; Default = 0.0; Scale = "linear" } ]

              for seed in 0L .. 4L do
                  let r = expectApplied $"wide_x seed %d{seed}" (Mutate.mutate ParamLetSingle seed boundsWide srcWide)
                  use doc = parseJson r.MetadataJson
                  let ch = doc.RootElement.GetProperty "changes"
                  let newV = ch[0].GetProperty("new").GetDouble()
                  Expect.isTrue (Double.IsFinite newV) "finite wide sample"
                  Expect.isGreaterThanOrEqual newV -1e308 "new >= -1e308"
                  Expect.isLessThanOrEqual newV 1e308 "new <= 1e308"
                  Expect.notEqual newV 0.0 "shifted away from 0"
          }

          test "ParamMutate + AlphaRename composition preserves exact geometries and remaps metadata names" {
              let cedar = loadArchetype "corpus/archetypes/conifer_layered_cedar.rp"
              let cedarAst = mustParse cedar

              let bounds =
                  [ { Name = "trunk_h"; Min = 5.85; Max = 11.4; Default = 8.6; Scale = "linear" }
                    { Name = "bough_reach"; Min = 2.01; Max = 4.07; Default = 2.95; Scale = "log" } ]

              let unrenamed = expectApplied "unrenamed param" (Ok(Mutate.mutateAst ParamLetSingle 7L bounds cedarAst))
              let composed = expectApplied "composed param+rename" (Ok(Mutate.mutateLetThenRename false 7L 19L bounds cedarAst))

              let _, _, _, gBefore1 = mustRun 0L unrenamed.BeforeSource
              let _, _, _, gAfter1 = mustRun 0L unrenamed.AfterSource
              let _, _, _, gBefore2 = mustRun 0L composed.BeforeSource
              let _, _, _, gAfter2 = mustRun 0L composed.AfterSource

              Expect.equal gBefore2.Geometry gBefore1.Geometry "Before geometry bit-identical after rename"
              Expect.equal gAfter2.Geometry gAfter1.Geometry "After geometry bit-identical after rename"

              use docU = parseJson unrenamed.MetadataJson
              use docC = parseJson composed.MetadataJson
              let changesU = docU.RootElement.GetProperty "changes"
              let changesC = docC.RootElement.GetProperty "changes"
              let oldName = changesU[0].GetProperty("name").GetString()
              let newName = changesC[0].GetProperty("name").GetString()
              let mapped = docC.RootElement.GetProperty("rename_map").GetProperty(oldName).GetString()
              Expect.equal newName mapped "metadata parameter name remapped cleanly"
          } ]

[<Tests>]
let structMutateTests =
    testList
        "Synth.StructMutate (all 8 structural ops)"
        [ test "StructStripWeight strips stochasticity cleanly on corpus & unit multi-guard fixtures" {
              // Real stochastic archetypes
              for path in [ "corpus/archetypes/conifer_layered_cedar.rp"; "corpus/archetypes/weeping_willow_canopy.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"strip_weight %s{path}" (Mutate.mutate StructStripWeight 0L [] src)
                  Expect.equal r.Direction "reverse_ablation" "direction"
                  Expect.isFalse (r.BeforeSource.Contains "weight ") "no weight remains in starter"
                  let _, cw0, out0, s0 = mustRun 0L r.BeforeSource
                  let _, _, _, s1 = mustRun 1L r.BeforeSource
                  Expect.isEmpty (cw0 @ out0.Warnings) "0 warnings"
                  Expect.equal s0.Geometry s1.Geometry "starter is deterministic across seeds"

              // Unit test: prelude-constant weight selects heavier branch, preserves elseBranch & guard groups
              let mixed =
                  """let hi = 0.8;
let lo = 0.2;
settings { derivations = 2; }
axiom: A(2);
A(k) :
  when k > 1 weight lo -> F(1) A(k - 1)
  when k > 1 weight hi -> F(5) A(k - 1)
  else -> F(2);
"""

              let r = expectApplied "const weight winner" (Mutate.mutate StructStripWeight 0L [] mixed)
              Expect.stringContains r.BeforeSource "F(5)" "picked higher weight branch (0.8 > 0.2)"
              Expect.stringContains r.BeforeSource "else -> F(2);" "preserved elseBranch"

              // Deterministic file -> NotApplicable
              let det = loadArchetype "corpus/archetypes/conifer_pyramidal_fir.rp"
              expectNotApplicable "deterministic file" (Mutate.mutate StructStripWeight 0L [] det)

              // Codex P2 regression: exponential fn DAG in unused weighted branch must abort promptly
              let expFns =
                  [ yield "fn f0(x) = x;"
                    for i in 1..30 do
                        yield $"fn f%d{i}(x) = f%d{i - 1}(x) + f%d{i - 1}(x);" ]
                  |> String.concat "\n"

              let expSrc =
                  expFns
                  + "\nsettings { derivations = 1; }\naxiom: F(1);\nUnused : weight f30(1) -> F(1) weight 1 -> F(2);\n"

              let sw = System.Diagnostics.Stopwatch.StartNew()
              let _ = expectApplied "bounded weight eval" (Mutate.mutate StructStripWeight 0L [] expSrc)
              sw.Stop()
              Expect.isLessThan sw.ElapsedMilliseconds 2000L "exponential weight DAG must not hang"

              // Shared file-wide budget regression: prelude `let` calls consume the same
              // 10,000 fn-call budget as `pickWinner`. One `let` calling `g12(1)` (8,191 calls)
              // stays within budget so `pickWinner` always picks `F(2)`, whereas two `let`s
              // calling `g12(1)` (16,382 > 10,000) exhaust the shared budget before `pickWinner`
              // evaluates `weight 0.001` vs `weight 1000`, forcing RNG fallback across seeds.
              let g12Fns =
                  [ yield "fn g0(x) = x;"
                    for i in 1..12 do
                        yield $"fn g%d{i}(x) = g%d{i - 1}(x) + g%d{i - 1}(x);" ]
                  |> String.concat "\n"

              let withinBudgetSrc =
                  g12Fns
                  + "\nlet v1 = g12(1);\nsettings { derivations = 1; }\naxiom: A;\n"
                  + "A :\n  weight 0.001 -> F(1)\n  weight 1000 -> F(2);\n"

              let alwaysF2WithinBudget =
                  [ 0L .. 7L ]
                  |> List.forall (fun s ->
                      let r = expectApplied $"within budget seed %d{s}" (Mutate.mutate StructStripWeight s [] withinBudgetSrc)
                      r.BeforeSource.Contains "F(2)" && not (r.BeforeSource.Contains "F(1)"))

              Expect.isTrue alwaysF2WithinBudget "within-budget prelude leaves pickWinner able to pick F(2)"

              let sharedSrc =
                  g12Fns
                  + "\nlet v1 = g12(1);\nlet v2 = g12(1);\nsettings { derivations = 1; }\naxiom: A;\n"
                  + "A :\n  weight 0.001 -> F(1)\n  weight 1000 -> F(2);\n"

              let sw2 = System.Diagnostics.Stopwatch.StartNew()

              let pickedF1 =
                  [ 0L .. 15L ]
                  |> List.exists (fun s ->
                      let r = expectApplied $"shared budget seed %d{s}" (Mutate.mutate StructStripWeight s [] sharedSrc)
                      r.BeforeSource.Contains "F(1)")

              sw2.Stop()
              Expect.isLessThan sw2.ElapsedMilliseconds 2000L "shared budget must bound multi-let/multi-branch eval"
              Expect.isTrue pickedF1 "prelude exhaustion must propagate to pickWinner (RNG fallback can pick F(1))"
          }

          test "StructAddWeight adds RP0009-safe multi-seed stochasticity to deterministic files" {
              for path in [ "corpus/archetypes/conifer_pyramidal_fir.rp"; "corpus/archetypes/broadleaf_orchard_apple.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"add_weight %s{path}" (Mutate.mutate StructAddWeight 2L [] src)
                  Expect.equal r.Direction "forward" "direction"
                  Expect.stringContains r.AfterSource "weight " "added weighted branches"
                  let _, cw, out, s0 = mustRun 0L r.AfterSource
                  Expect.isEmpty (cw @ out.Warnings) "0 warnings"

                  let geoms = [ for s in 0L .. 3L -> let _, _, _, st = mustRun s r.AfterSource in st.Geometry ]
                  Expect.isGreaterThanOrEqual (List.distinct geoms).Length 2 "multi-seed geometric variation"
                  Expect.isGreaterThan (totalPrimitives s0.Geometry) 0 "non-empty geometry"

              // P1-4 regression: already-stochastic file must return NotApplicable
              let alreadyStoch = loadArchetype "corpus/archetypes/conifer_layered_cedar.rp"
              expectNotApplicable "already stochastic corpus" (Mutate.mutate StructAddWeight 0L [] alreadyStoch)

              let unitStoch = "settings { derivations = 2; }\naxiom: A;\nA : weight 0.5 -> F(1) A weight 0.5 -> F(2) A;\nB -> F(1);\n"
              expectNotApplicable "already stochastic unit" (Mutate.mutate StructAddWeight 0L [] unitStoch)
          }

          test "StructInlineFn preserves bit-identical geometry and blocks exponential blowup without OOM" {
              for path in [ "corpus/archetypes/conifer_layered_cedar.rp"; "synth_corpus/archetypes/broadleaf_southern_magnolia.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"inline_fn %s{path}" (Mutate.mutate StructInlineFn 1L [] src)
                  Expect.equal r.Direction "reverse_ablation" "direction"
                  let _, cwB, outB, sB = mustRun 0L r.BeforeSource
                  let _, _, _, sA = mustRun 0L r.AfterSource
                  Expect.isEmpty (cwB @ outB.Warnings) "0 warnings"
                  Expect.equal sB.Geometry sA.Geometry "bit-identical Stats.Geometry"
                  Expect.equal sB.Derivation.TotalRuleFirings sA.Derivation.TotalRuleFirings "identical firing count"

              // P1-5 regression: 30-level nested quadrupling fn (4^30 ~= 1e18 AST nodes if materialized)
              // must reject cleanly in O(depth) time without OOM.
              let nested30 =
                  let mutable call = "1"

                  for _ = 1 to 30 do
                      call <- $"dup(%s{call})"

                  $"fn dup(x) = x + x + x + x;\naxiom: F(min(1, %s{call}));\n"

              let sw = Diagnostics.Stopwatch.StartNew()
              expectNotApplicable "30-level exponential fn blowup blocked fast" (Mutate.mutate StructInlineFn 0L [] nested30)
              sw.Stop()
              Expect.isLessThan sw.ElapsedMilliseconds 2000L "pre-check bailed out without allocating"
              expectNotApplicable "no fn" (Mutate.mutate StructInlineFn 0L [] "axiom: F;\n")
          }

          test "StructInlineAs preserves geometry and enforces all soundness preconditions" {
              for path in [ "corpus/archetypes/broadleaf_orchard_apple.rp"; "corpus/archetypes/shrub_box_hedge.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"inline_as %s{path}" (Mutate.mutate StructInlineAs 0L [] src)
                  Expect.equal r.Direction "reverse_ablation" "direction"
                  let _, cwB, outB, sB = mustRun 0L r.BeforeSource
                  let _, _, _, sA = mustRun 0L r.AfterSource
                  Expect.isEmpty (cwB @ outB.Warnings) "0 warnings"
                  Expect.equal sB.Geometry sA.Geometry "bit-identical Stats.Geometry"

              // Negative preconditions must all return NotApplicable:
              // 1. Guarded as rule
              expectNotApplicable
                  "guarded as"
                  (Mutate.mutate StructInlineAs 0L [] "axiom: L(1);\nL(x) : when x > 0 as F(x) else as F(1);\n")

              // 2. Context-sensitive as rule
              expectNotApplicable
                  "context as"
                  (Mutate.mutate StructInlineAs 0L [] "axiom: F L;\nF < L as F(2);\n")

              // 3. Literal pattern in as rule
              expectNotApplicable
                  "literal param as"
                  (Mutate.mutate StructInlineAs 0L [] "axiom: L(0);\nL(0) as F(2);\n")

              // 4. Module also a production predecessor
              expectNotApplicable
                  "as + prod same module"
                  (Mutate.mutate StructInlineAs 0L [] "settings { derivations = 1; }\naxiom: L;\nL -> L;\nL as F;\n")

              // 5. Module in ignore:
              expectNotApplicable
                  "as module in ignore"
                  (Mutate.mutate StructInlineAs 0L [] "ignore: L;\naxiom: L;\nL as F;\n")

              // 6. Chained single-pass `as` (`A as B; B as F;`) must NOT break single-pass semantics
              let chained = "axiom: A;\nA as B;\nB as F;\n"
              expectNotApplicable "single-pass chained as" (Mutate.mutate StructInlineAs 0L [] chained)

              // 7. P1-7 regression: `as` body references a production predecessor (`A as B; B -> F(2);`)
              let activatesProd = "settings { derivations = 2; }\naxiom: A;\nB -> F(2);\nA as B;\n"
              expectNotApplicable "as body mentions prod pred" (Mutate.mutate StructInlineAs 0L [] activatesProd)

              // 8. P1-7 regression: `include` surface alias must not be inlined/removed
              let includeAs = "include Surf = \"surfaces/leaf.s\";\naxiom: ~Surf;\nSurf as F;\n"
              expectNotApplicable "include alias as" (Mutate.mutate StructInlineAs 0L [] includeAs)
          }

          test "StructStripQueryP disables ?P boundary pruning cleanly and rejects non-prune ?P uses" {
              for path in
                  [ "corpus/archetypes/weeping_willow_canopy.rp"
                    "corpus/archetypes/shrub_box_hedge.rp"
                    "corpus/archetypes/shrub_zigzag_bramble.rp"
                    "synth_corpus/archetypes/weeping_silver_pear.rp"
                    "synth_corpus/archetypes/weeping_spanish_moss.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"strip_query_p %s{path}" (Mutate.mutate StructStripQueryP 0L [] src)
                  Expect.equal r.Direction "reverse_ablation" "direction"
                  Expect.isFalse (r.BeforeSource.Contains "?P") "all ?P tokens stripped"
                  let _, cwB, outB, sB = mustRun 0L r.BeforeSource
                  let _, _, _, sA = mustRun 0L r.AfterSource
                  Expect.isEmpty (cwB @ outB.Warnings) $"0 warnings on unpruned %s{path}"
                  Expect.notEqual sB.Geometry sA.Geometry $"boundary violated on %s{path}"

              // Non-triggering ?P guard (stripping ?P produces identical geometry -> no boundary violation)
              expectNotApplicable
                  "non-triggering ?P guard"
                  (Mutate.mutate StructStripQueryP 0L [] (loadArchetype "synth_corpus/archetypes/weeping_fuchsia_basket.rp"))

              // Negative preconditions:
              // 1. ?P-bound var used in successor (real corpus files)
              for path in [ "corpus/archetypes/fruit_trailing_gourd.rp"; "synth_corpus/archetypes/broadleaf_banyan_fig.rp" ] do
                  expectNotApplicable $"successor uses ?P var: %s{path}" (Mutate.mutate StructStripQueryP 0L [] (loadArchetype path))

              // 2. ?P-bound var used in weight
              let weightUsesP =
                  """settings { derivations = 2; }
axiom: F ?P(0, 0, 0) A;
?P(_, y, _) < A : when y > 0 weight y -> F else -> F;
?P(_, _, _) -> empty;
"""

              expectNotApplicable "weight uses ?P var" (Mutate.mutate StructStripQueryP 0L [] weightUsesP)

              // 3. ?P in `as` left context
              let asLeftP = "axiom: F ?P(0, 0, 0) A;\n?P(_, y, _) < A as F(1);\n"
              expectNotApplicable "?P in as left" (Mutate.mutate StructStripQueryP 0L [] asLeftP)

              // 4. ?P as sole entry of ignore:
              let soleIgnoreP =
                  """settings { derivations = 2; }
ignore: ?P;
axiom: F ?P(0, 0, 0) A(2);
?P(_, y, _) < A(n) : when y <= 0 -> empty when n > 0 -> F ?P(0, 0, 0) A(n - 1) else -> empty;
?P(_, _, _) -> empty;
"""

              expectNotApplicable "?P sole ignore" (Mutate.mutate StructStripQueryP 0L [] soleIgnoreP)

              // 5. P2-11 regression: non-cleanup ?P predecessor production must be rejected
              let nonCleanupP =
                  """settings { derivations = 2; }
axiom: F ?P(0, 0, 0) A(2);
?P(_, y, _) < A(n) : when y <= 2 -> empty when n > 0 -> F ?P(0, 0, 0) A(n - 1) else -> empty;
?P(_, _, _) -> F(0.5);
"""

              expectNotApplicable "non-cleanup ?P prod" (Mutate.mutate StructStripQueryP 0L [] nonCleanupP)
          }

          test "StructTruncateOrder strictly reduces max_branch_order while keeping valid skeleton" {
              for path in
                  [ "corpus/archetypes/conifer_layered_cedar.rp"
                    "corpus/archetypes/broadleaf_orchard_apple.rp"
                    "corpus/archetypes/conifer_pyramidal_fir.rp"
                    "synth_corpus/archetypes/broadleaf_southern_magnolia.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"truncate_order %s{path}" (Mutate.mutate StructTruncateOrder 0L [] src)
                  Expect.equal r.Direction "reverse_ablation" "direction"
                  let _, cwB, outB, sB = mustRun 0L r.BeforeSource
                  let _, _, _, sA = mustRun 0L r.AfterSource
                  Expect.isEmpty (cwB @ outB.Warnings) $"0 warnings on %s{path}"
                  let oB = maxBranchOrder sB.Geometry
                  let oA = maxBranchOrder sA.Geometry
                  Expect.isLessThanOrEqual oB (oA - 1) $"max_branch_order dropped (%d{oB} <= %d{oA - 1}) on %s{path}"
                  Expect.isGreaterThanOrEqual oB 1 $"kept primary branching on %s{path}"
                  Expect.isGreaterThan (totalPrimitives sB.Geometry) 0 "non-empty plant"

              // Flat 0-order grammar -> NotApplicable
              expectNotApplicable "flat 0-order" (Mutate.mutate StructTruncateOrder 0L [] "axiom: F F F;\n")
          }

          test "StructStripGcOrgans strips pinched ContourCircle fruits/cones/thorns cleanly" {
              for path in
                  [ "corpus/archetypes/broadleaf_orchard_apple.rp"
                    "corpus/archetypes/conifer_pyramidal_fir.rp"
                    "corpus/archetypes/palm_agave_rosette.rp"
                    "corpus/archetypes/shrub_zigzag_bramble.rp"
                    "synth_corpus/archetypes/broadleaf_southern_magnolia.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"strip_gc_organs %s{path}" (Mutate.mutate StructStripGcOrgans 0L [] src)
                  Expect.equal r.Direction "reverse_ablation" "direction"
                  let _, cwB, outB, sB = mustRun 0L r.BeforeSource
                  let _, _, _, sA = mustRun 0L r.AfterSource
                  Expect.isEmpty (cwB @ outB.Warnings) $"0 warnings on %s{path}"
                  Expect.isLessThan (totalPrimitives sB.Geometry) (totalPrimitives sA.Geometry) $"fewer primitives on %s{path}"
                  Expect.isLessThan sB.Geometry.GcCount sA.Geometry.GcCount $"fewer GCs on %s{path}"
                  Expect.isGreaterThan (totalPrimitives sB.Geometry) 0 "non-empty plant"

              // No pinched ContourCircle organs -> NotApplicable
              let cedar = loadArchetype "corpus/archetypes/conifer_layered_cedar.rp"
              expectNotApplicable "cedar no pinched organs" (Mutate.mutate StructStripGcOrgans 0L [] cedar)

              // P1-6a regression: multi-rule Twig(0) -> Apple; Twig(n) -> F(1) Twig(n - 1);
              // Stripping Apple must NOT prune Twig's recursive skeleton rule!
              let multiRuleWrapper =
                  """settings { derivations = 4; }
axiom: Twig(3);
Twig(0) -> Apple;
Twig(n) -> F(1) Twig(n - 1);
Apple as ContourCircle StartGC !(0) F(0.1) !(0.1) F(0.1) !(0) F(0.1) EndGC;
"""

              let rTwig = expectApplied "multi-rule Twig keeps skeleton" (Mutate.mutate StructStripGcOrgans 0L [] multiRuleWrapper)
              Expect.stringContains rTwig.BeforeSource "Twig(n)" "Twig skeleton rule preserved"
              Expect.isFalse (rTwig.BeforeSource.Contains "Apple") "Apple removed"
              let _, cwT, outT, sT = mustRun 0L rTwig.BeforeSource
              Expect.isEmpty (cwT @ outT.Warnings) "0 warnings"
              Expect.equal sT.Geometry.SegmentCount 3 "all 3 Twig skeleton segments preserved"
              Expect.equal sT.Geometry.GcCount 0 "Apple GC removed"

              // P1-6b regression: multi-rule Shoot(0) -> pinched GC; Shoot(n) -> F(1) Shoot(n - 1);
              // Shoot carries primary branch recursion in rule 2 so it must NOT be treated as a terminal organ!
              let multiRuleSelf =
                  """settings { derivations = 4; }
axiom: Shoot(3);
Shoot(0) -> ContourCircle StartGC !(0) F(0.1) !(0.1) F(0.1) !(0) F(0.1) EndGC;
Shoot(n) -> F(1) Shoot(n - 1);
"""

              expectNotApplicable "multi-rule recursive Shoot not stripped" (Mutate.mutate StructStripGcOrgans 0L [] multiRuleSelf)
          }

          test "StructPolyGcSwap swaps polygon leaves <-> ContourCup/ContourV blades both ways" {
              // poly_to_gc
              for path in [ "corpus/archetypes/shrub_box_hedge.rp"; "corpus/archetypes/broadleaf_orchard_apple.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"poly_to_gc %s{path}" (Mutate.mutate StructPolyGcSwap 0L [] src)
                  Expect.equal r.Direction "forward" "direction"
                  let _, cwA, outA, sA = mustRun 0L r.AfterSource
                  let _, _, _, sB = mustRun 0L r.BeforeSource
                  Expect.isEmpty (cwA @ outA.Warnings) $"0 warnings on %s{path}"
                  Expect.isGreaterThan sA.Geometry.GcCount sB.Geometry.GcCount "more GCs"
                  Expect.isLessThan sA.Geometry.PolygonCount sB.Geometry.PolygonCount "fewer polygons"

              // gc_to_poly
              for path in [ "synth_corpus/archetypes/broadleaf_southern_magnolia.rp"; "corpus/archetypes/weeping_willow_canopy.rp" ] do
                  let src = loadArchetype path
                  let r = expectApplied $"gc_to_poly %s{path}" (Mutate.mutate StructPolyGcSwap 0L [] src)
                  Expect.equal r.Direction "forward" "direction"
                  let _, cwA, outA, sA = mustRun 0L r.AfterSource
                  let _, _, _, sB = mustRun 0L r.BeforeSource
                  Expect.isEmpty (cwA @ outA.Warnings) $"0 warnings on %s{path}"
                  Expect.isGreaterThan sA.Geometry.PolygonCount sB.Geometry.PolygonCount "more polygons"
                  Expect.isLessThan sA.Geometry.GcCount sB.Geometry.GcCount "fewer GCs"

              // P2-12 regression: gc_to_poly must NOT strip ContourSides/ScaleContour of an earlier GC in the same rule
              let twoGcs =
                  """axiom: Organ(0.4);
Organ(s) as ContourSides(8) ContourCircle !(0.05) StartGC F(s) EndGC ContourSides(6) ContourCup(0.3) ScaleContour(1, 0.3) !(0.08) StartGC F(s * 0.5) !(0) F(s * 0.5) EndGC;
"""

              let rTwo = expectApplied "two GCs preserve earlier setup" (Mutate.mutate StructPolyGcSwap 0L [] twoGcs)
              Expect.stringContains rTwo.AfterSource "ContourSides(8) ContourCircle" "earlier GC setup preserved"
              Expect.isFalse (rTwo.AfterSource.Contains "ContourCup") "swapped blade ContourCup stripped"
              let _, cw2, out2, s2 = mustRun 0L rTwo.AfterSource
              Expect.isEmpty (cw2 @ out2.Warnings) "0 warnings"
              Expect.equal s2.Geometry.GcCount 1 "earlier circular GC kept"
              Expect.equal s2.Geometry.PolygonCount 1 "blade swapped to polygon"

              // Incompatible nested-StartGC fern must be safely rejected
              let fern = loadArchetype "corpus/archetypes/fern_arching_sword.rp"
              expectNotApplicable "nested GC fern rejected" (Mutate.mutate StructPolyGcSwap 0L [] fern)
          } ]

[<Tests>]
let faultInjectTests =
    testList
        "Synth.FaultInject (all 4 fault ops)"
        [ test "FaultSyntax always produces Before failing Parser.parse and clean After" {
              let files =
                  [ loadArchetype "corpus/archetypes/conifer_layered_cedar.rp"
                    loadArchetype "corpus/archetypes/broadleaf_orchard_apple.rp"
                    loadArchetype "corpus/archetypes/shrub_box_hedge.rp" ]

              let mutable kindsSeen = Set.empty<string>

              for src in files do
                  for seed in 0L .. 6L do
                      let r = expectApplied $"fault_syntax seed %d{seed}" (Mutate.mutate FaultSyntax seed [] src)
                      Expect.equal r.Direction "fault_inject" "direction"

                      match Parser.parse r.BeforeSource with
                      | Error diags -> Expect.isNonEmpty diags "parse error reported"
                      | Ok _ -> failtestf "BeforeSource unexpectedly parsed for seed %d" seed

                      let _, cwA, outA, _ = mustRun 0L r.AfterSource
                      Expect.isEmpty (cwA @ outA.Warnings) "AfterSource clean"
                      use doc = parseJson r.MetadataJson
                      kindsSeen <- kindsSeen.Add(doc.RootElement.GetProperty("fault_kind").GetString())

              Expect.isGreaterThanOrEqual kindsSeen.Count 3 $"diverse syntax fault kinds: %A{kindsSeen}"
          }

          test "FaultScope always produces Before parsing cleanly and failing Checker.check" {
              let files =
                  [ loadArchetype "corpus/archetypes/conifer_layered_cedar.rp"
                    loadArchetype "corpus/archetypes/shrub_box_hedge.rp" ]

              let mutable kindsSeen = Set.empty<string>

              for src in files do
                  for seed in 0L .. 7L do
                      let r = expectApplied $"fault_scope seed %d{seed}" (Mutate.mutate FaultScope seed [] src)
                      Expect.equal r.Direction "fault_inject" "direction"
                      let beforeAst = mustParse r.BeforeSource

                      match Checker.check beforeAst with
                      | Error diags -> Expect.isTrue (diags |> List.exists Diagnostic.isError) "checker error reported"
                      | Ok _ -> failtestf "BeforeSource unexpectedly checked cleanly for seed %d" seed

                      let _, cwA, outA, _ = mustRun 0L r.AfterSource
                      Expect.isEmpty (cwA @ outA.Warnings) "AfterSource clean"
                      use doc = parseJson r.MetadataJson
                      kindsSeen <- kindsSeen.Add(doc.RootElement.GetProperty("fault_kind").GetString())

              Expect.isGreaterThanOrEqual kindsSeen.Count 3 $"diverse scope fault kinds: %A{kindsSeen}"
          }

          test "FaultBudgetOrDomain triggers RP02xx domain or budget failure on Before" {
              let files =
                  [ loadArchetype "corpus/archetypes/conifer_layered_cedar.rp"
                    loadArchetype "corpus/archetypes/broadleaf_orchard_apple.rp" ]

              let mutable kindsSeen = Set.empty<string>

              for src in files do
                  for seed in 0L .. 6L do
                      let r = expectApplied $"fault_budget_or_domain seed %d{seed}" (Mutate.mutate FaultBudgetOrDomain seed [] src)
                      Expect.equal r.Direction "fault_inject" "direction"
                      let beforeAst = mustParse r.BeforeSource

                      let failedWithRp02 =
                          match Checker.check beforeAst with
                          | Error diags -> diags |> List.exists (fun d -> d.Code.StartsWith "RP02")
                          | Ok(m, _) ->
                              match Pipeline.runWith Limits.defaults m with
                              | Error diags -> diags |> List.exists (fun d -> d.Code.StartsWith "RP02")
                              | Ok _ -> false

                      Expect.isTrue failedWithRp02 $"expected RP02xx failure on seed %d{seed}"
                      let _, cwA, outA, _ = mustRun 0L r.AfterSource
                      Expect.isEmpty (cwA @ outA.Warnings) "AfterSource clean"
                      use doc = parseJson r.MetadataJson
                      kindsSeen <- kindsSeen.Add(doc.RootElement.GetProperty("fault_kind").GetString())

              Expect.isGreaterThanOrEqual kindsSeen.Count 3 $"diverse budget/domain fault kinds: %A{kindsSeen}"

              // P1-8 regression: already-failing runtime input must return NotApplicable (never emit broken AfterSource)
              let alreadyRunaway = "settings { derivations = 40; }\naxiom: F;\nF -> F F;\n"
              expectNotApplicable "already-runaway input" (Mutate.mutate FaultBudgetOrDomain 0L [] alreadyRunaway)

              let alreadyDivZero = "settings { derivations = 1; }\naxiom: A;\nA -> F(1 / 0);\n"
              expectNotApplicable "already-div-zero input" (Mutate.mutate FaultBudgetOrDomain 0L [] alreadyDivZero)
          }

          test "FaultWarningOrBlank triggers RP03xx warning or 0-primitive blank geometry on Before" {
              let files =
                  [ loadArchetype "corpus/archetypes/broadleaf_orchard_apple.rp"
                    loadArchetype "corpus/archetypes/shrub_box_hedge.rp" ]

              let mutable kindsSeen = Set.empty<string>

              for src in files do
                  for seed in 0L .. 6L do
                      let r = expectApplied $"fault_warning_or_blank seed %d{seed}" (Mutate.mutate FaultWarningOrBlank seed [] src)
                      Expect.equal r.Direction "fault_inject" "direction"
                      let _, cwB, outB, sB = mustRun 0L r.BeforeSource
                      let _, cwA, outA, sA = mustRun 0L r.AfterSource
                      Expect.isEmpty (cwA @ outA.Warnings) "AfterSource clean"
                      Expect.isGreaterThan (totalPrimitives sA.Geometry) 0 "After non-empty"

                      let hasRp03 = (cwB @ outB.Warnings) |> List.exists (fun d -> d.Code.StartsWith "RP03")
                      let isBlank = totalPrimitives sB.Geometry = 0
                      Expect.isTrue (hasRp03 || isBlank) $"expected RP03xx warning or 0 primitives on seed %d{seed}"
                      use doc = parseJson r.MetadataJson
                      kindsSeen <- kindsSeen.Add(doc.RootElement.GetProperty("fault_kind").GetString())

              Expect.isGreaterThanOrEqual kindsSeen.Count 3 $"diverse warning/blank fault kinds: %A{kindsSeen}"
          } ]

[<Tests>]
let v1GuardTests =
    let baseV03Src =
        """settings { derivations = 2; angle = 25; }
let trunk_h = 1.5;
let tip_s = 0.8;
fn scale_w(x) = x * 0.5;
axiom: A(trunk_h);
A(l) -> F(l) [ +(25) A(l * tip_s) ] F(scale_w(l));
"""

    let baseV03Ast = mustParse baseV03Src

    let p1Cases: (string * Ast.File) list =
        [ "Record item",
          Record
              { Name = "Seg"
                NamePos = synthPos
                Fields = [ { Name = "len"; NamePos = synthPos; Type = TyFloat; Pos = synthPos } ]
                Pos = synthPos }
          :: baseV03Ast
          "ModuleDeclItem",
          ModuleDeclItem
              { Name = "A"
                NamePos = synthPos
                ParamTypes = [ TyFloat ]
                Pos = synthPos }
          :: baseV03Ast
          "Curve item",
          Curve
              { Name = "c"
                NamePos = synthPos
                Knots = [ Num 0.0, Num 0.0, synthPos; Num 1.0, Num 1.0, synthPos ]
                Pos = synthPos }
          :: baseV03Ast
          "Contour item",
          Contour
              { Name = "ct"
                NamePos = synthPos
                Closed = false
                Points = [ Num -0.5, Num 0.0, synthPos; Num 0.5, Num 0.0, synthPos ]
                Pos = synthPos }
          :: baseV03Ast
          "Schedule item",
          Schedule
              { Init = None
                RepeatDerivations = [ RunGroup("g", synthPos) ]
                Finalize = None
                Pos = synthPos }
          :: baseV03Ast
          "Group item",
          Group
              { Name = "g"
                NamePos = synthPos
                Dir = Forward
                Filter = None
                Rules = []
                Pos = synthPos }
          :: baseV03Ast
          "Typed FnParam",
          Fn
              { Name = "tf"
                NamePos = synthPos
                Params = [ { Name = "x"; NamePos = synthPos; Type = Some TyFloat } ]
                Body = FnExprBody(Ident("x", synthPos))
                Pos = synthPos }
          :: baseV03Ast
          "FnBlockBody",
          Fn
              { Name = "bf"
                NamePos = synthPos
                Params = [ { Name = "x"; NamePos = synthPos; Type = None } ]
                Body = FnBlockBody [ ReturnStmt(Ident("x", synthPos), synthPos) ]
                Pos = synthPos }
          :: baseV03Ast
          "ProdBlock",
          baseV03Ast
          @ [ RuleItem(
                  Production(
                      { Left = []
                        LeftKind = OldContext
                        Pred = { Name = "B"; Params = []; Pos = synthPos }
                        Right = []
                        RightKind = OldContext },
                      ProdBlock [ ProduceStmt([], synthPos) ],
                      synthPos
                  )
              ) ]
          "InterpBlock",
          baseV03Ast
          @ [ RuleItem(
                  Interpretation(
                      { Left = []
                        LeftKind = OldContext
                        Pred = { Name = "B"; Params = []; Pos = synthPos }
                        Right = []
                        RightKind = OldContext },
                      InterpBlock [ ProduceStmt([], synthPos) ],
                      synthPos
                  )
              ) ]
          "NewContext <<",
          baseV03Ast
          @ [ RuleItem(
                  Production(
                      { Left = [ LAny ]
                        LeftKind = NewContext
                        Pred = { Name = "B"; Params = []; Pos = synthPos }
                        Right = []
                        RightKind = OldContext },
                      ProdSimple [],
                      synthPos
                  )
              ) ]
          "NewContext >>",
          baseV03Ast
          @ [ RuleItem(
                  Production(
                      { Left = []
                        LeftKind = OldContext
                        Pred = { Name = "B"; Params = []; Pos = synthPos }
                        Right = [ RAny ]
                        RightKind = NewContext },
                      ProdSimple [],
                      synthPos
                  )
              ) ]
          "VectorExprEntry",
          Settings([ VectorExprEntry(Tropism, Ident("v", synthPos), synthPos) ], synthPos) :: baseV03Ast
          "FieldAccess expr", Let("fx", FieldAccess(Ident("v", synthPos), "x", synthPos), synthPos) :: baseV03Ast
          "RecordLit expr",
          Let("rl", RecordLit("Seg", synthPos, [ "len", synthPos, Num 1.0 ], synthPos), synthPos) :: baseV03Ast
          "RecordWith expr",
          Let("rw", RecordWith(Ident("s", synthPos), [ "len", synthPos, Num 2.0 ], synthPos), synthPos) :: baseV03Ast
          "IfExpr expr",
          Let("ie", IfExpr([ Num 1.0, Num 2.0, synthPos ], Num 3.0, synthPos), synthPos) :: baseV03Ast
          "Contour module",
          mustParse "axiom: Contour(1) F;\nF -> F;"
          "ContourBlend module",
          mustParse "axiom: ContourBlend(1, 2, 0.5) F;\nF -> F;"
          "Contour in rule head/context",
          mustParse "axiom: A;\nContour(i) < A > [ ContourBlend(a, b, t) ] -> F;"
          "Contour in Ignore",
          mustParse "ignore: Contour;\naxiom: F;"
          "ContourBlend in Consider",
          mustParse "consider: ContourBlend;\naxiom: F;"
          "Contour in Include",
          Include("Contour", synthPos, "leaf.s", synthPos) :: baseV03Ast
          "ContourBlend in TimedRuleItem",
          TimedRuleItem
              { Name = "ContourBlend"
                NamePos = synthPos
                TerminalAge = Num 1.0
                Successor = []
                Pos = synthPos }
          :: baseV03Ast
          "Call vec3", mustParse "let v = vec3(1, 2, 3);\naxiom: F;"
          "Call dot", mustParse "let d = dot(a, b);\naxiom: F;"
          "Call cross", mustParse "let c = cross(a, b);\naxiom: F;"
          "Call length", mustParse "let l = length(v);\naxiom: F;"
          "Call normalize", mustParse "let n = normalize(v);\naxiom: F;"
          "Call rotate_axis", mustParse "let r = rotate_axis(v, u, 45);\naxiom: F;"
          "Call rand", mustParse "axiom: A;\nA -> F(rand(0.5, 1.5));"
          "Call randn", mustParse "axiom: A;\nA -> F(randn(1.0, 0.1));" ]

    testList
        "v1.0-P1 Synth guards"
        [ test "hasV1Features returns false on v0.3 files including scalar hash/noise3/fbm3 calls" {
              Expect.isFalse (hasV1Features baseV03Ast) "plain v0.3"

              let noiseV03 =
                  mustParse
                      """settings { derivations = 1; }
let h = hash(1) + hash2(1, 2) + noise3(0.5, 0.5, 0.5) + fbm3(0.5, 0.5, 0.5, 3);
axiom: F(1 + abs(h));
"""

              Expect.isFalse (hasV1Features noiseV03) "scalar hash/noise3/fbm3 allowed in v0.3"
          }

          test "hasV1Features detects every P1 AST node, Contour/ContourBlend, and Vec3/rand/randn calls" {
              for label, ast in p1Cases do
                  Expect.isTrue (hasV1Features ast) $"hasV1Features should be true for %s{label}"
          }

          test "all 17 mutators and mutateLetThenRename return NotApplicable on P1 inputs" {
              for label, ast in p1Cases do
                  for op in MutationOp.all do
                      match Mutate.mutateAst op 0L [] ast with
                      | NotApplicable msg ->
                          Expect.stringContains msg "v1.0 P1" $"%s{label} / %s{MutationOp.toWireName op}"
                      | other -> failtestf "%s / %A: expected NotApplicable, got %A" label op other

                  for multi in [ false; true ] do
                      match Mutate.mutateLetThenRename multi 0L 1L [] ast with
                      | NotApplicable msg -> Expect.stringContains msg "v1.0 P1" $"%s{label} / mutateLetThenRename(%b{multi})"
                      | other -> failtestf "%s / mutateLetThenRename(%b): expected NotApplicable, got %A" label multi other
          }

          test "Rename.reservedNames protects all new P1 keywords, world/material, and all 12 new built-ins" {
              let mustProtect =
                  [ "record"
                    "curve"
                    "contour"
                    "group"
                    "schedule"
                    "run"
                    "init"
                    "finalize"
                    "repeat"
                    "forward"
                    "backward"
                    "do"
                    "if"
                    "for"
                    "in"
                    "with"
                    "mut"
                    "return"
                    "break"
                    "continue"
                    "produce"
                    "produce_branch"
                    "for_children"
                    "float"
                    "Vec3"
                    "world"
                    "material"
                    "vec3"
                    "dot"
                    "cross"
                    "length"
                    "normalize"
                    "rotate_axis"
                    "hash"
                    "hash2"
                    "noise3"
                    "fbm3"
                    "rand"
                    "randn" ]

              for name in mustProtect do
                  Expect.isTrue (Rename.reservedNames.Contains name) $"Rename.reservedNames contains %s{name}"
          } ]
