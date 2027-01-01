module RubberPlant.Synth.Tests.PrettyPrintTests

open System
open System.IO
open System.Security.Cryptography
open System.Text
open Expecto
open RubberPlant
open RubberPlant.Ast
open RubberPlant.Geometry
open RubberPlant.Synth

let private repoRoot = Path.GetFullPath(Path.Combine(__SOURCE_DIRECTORY__, "..", ".."))
let private examplesDir = Path.Combine(repoRoot, "examples")
let private corpusDir = Path.Combine(repoRoot, "corpus", "archetypes")
let private fullStartersDir = Path.Combine(repoRoot, "benchmarks", "v2", "starters", "full")
let private smokeStartersDir = Path.Combine(repoRoot, "benchmarks", "v2", "starters", "smoke")
let private synthCorpusDir = Path.Combine(repoRoot, "synth_corpus", "archetypes")
let private seedsPath = Path.Combine(repoRoot, "tests", "RubberPlant.Backends.Tests", "golden", "seeds.txt")

let private dummyPos: Pos = { Line = 0; Column = 0 }

let private exampleSeeds =
    File.ReadAllLines seedsPath
    |> Array.filter (fun l -> l.Trim() <> "" && not (l.StartsWith "#"))
    |> Array.map (fun l ->
        match l.Split([| ' ' |], StringSplitOptions.RemoveEmptyEntries) with
        | [| name; seed |] -> name, int64 seed
        | _ -> failwithf "bad line in seeds.txt: %s" l)
    |> Map.ofArray

let private exampleSeedOf (name: string) =
    exampleSeeds |> Map.tryFind name |> Option.defaultValue 0L

// Structural AST normalization (strip Pos, normalize negative Num & -0.0) -----

let private normZero (v: float) = if v = 0.0 then 0.0 else v

let rec private normExpr (e: Expr) : Expr =
    match e with
    | Num v when v < 0.0 -> Neg(Num -v)
    | Num v -> Num(normZero v)
    | Ident(n, _) -> Ident(n, dummyPos)
    | Call(n, args, _) -> Call(n, List.map normExpr args, dummyPos)
    | FieldAccess(t, f, _) -> FieldAccess(normExpr t, f, dummyPos)
    | RecordLit(tn, _, fs, _) -> RecordLit(tn, dummyPos, fs |> List.map (fun (k, _, v) -> k, dummyPos, normExpr v), dummyPos)
    | RecordWith(t, fs, _) -> RecordWith(normExpr t, fs |> List.map (fun (k, _, v) -> k, dummyPos, normExpr v), dummyPos)
    | IfExpr(bs, eb, _) ->
        IfExpr(bs |> List.map (fun (c, b, _) -> normExpr c, normExpr b, dummyPos), normExpr eb, dummyPos)
    | Neg inner -> Neg(normExpr inner)
    | Not inner -> Not(normExpr inner)
    | Binary(op, l, r) -> Binary(op, normExpr l, normExpr r)

let private normActualMod (m: ActualModule) : ActualModule =
    { Name = m.Name
      Args = List.map normExpr m.Args
      Pos = dummyPos }

let rec private normActualElem =
    function
    | Module m -> Module(normActualMod m)
    | Branch es -> Branch(List.map normActualElem es)
    | Cut -> Cut

let private normActualStr = List.map normActualElem

let private normPattern =
    function
    | PVar(n, _) -> PVar(n, dummyPos)
    | PNum v -> PNum(normZero v)
    | PWild -> PWild

let private normFormalMod (m: FormalModule) : FormalModule =
    { Name = m.Name
      Params = List.map normPattern m.Params
      Pos = dummyPos }

let private normLeftElem =
    function
    | LModule m -> LModule(normFormalMod m)
    | LAny -> LAny

let rec private normRightElem =
    function
    | RModule m -> RModule(normFormalMod m)
    | RAny -> RAny
    | RBranch es -> RBranch(List.map normRightElem es)

let private normHead (h: Head) : Head =
    { Left = List.map normLeftElem h.Left
      LeftKind = h.LeftKind
      Pred = normFormalMod h.Pred
      Right = List.map normRightElem h.Right
      RightKind = h.RightKind }

let private normGuardBranch (b: GuardBranch) : GuardBranch =
    { Guard = normExpr b.Guard
      Successor = normActualStr b.Successor }

let private normWeightBranch (b: WeightBranch) : WeightBranch =
    { Guard = Option.map normExpr b.Guard
      Weight = normExpr b.Weight
      Successor = normActualStr b.Successor }

let private normLValue (lv: LValue) : LValue =
    { Root = lv.Root
      RootPos = dummyPos
      Fields = lv.Fields |> List.map (fun (n, _) -> n, dummyPos) }

let rec private normStmt (s: Stmt) : Stmt =
    match s with
    | LocalLet(isMut, name, _, value, _) -> LocalLet(isMut, name, dummyPos, normExpr value, dummyPos)
    | AssignStmt(lv, op, value, _) -> AssignStmt(normLValue lv, op, normExpr value, dummyPos)
    | IfStmt(branches, elseBranch, _) ->
        IfStmt(
            branches |> List.map (fun (c, b, _) -> normExpr c, List.map normStmt b, dummyPos),
            Option.map (List.map normStmt) elseBranch,
            dummyPos
        )
    | ForStmt(v, _, sExpr, eExpr, body, _) ->
        ForStmt(v, dummyPos, normExpr sExpr, normExpr eExpr, List.map normStmt body, dummyPos)
    | ForChildrenStmt(arms, _) ->
        ForChildrenStmt(
            arms
            |> List.map (fun a ->
                { Pattern =
                    match a.Pattern with
                    | ChildModule fm -> ChildModule(normFormalMod fm)
                    | ChildAny _ -> ChildAny dummyPos
                  Body = List.map normStmt a.Body
                  Pos = dummyPos }),
            dummyPos
        )
    | ProduceStmt(elems, _) -> ProduceStmt(normActualStr elems, dummyPos)
    | ProduceBranchStmt(body, _) -> ProduceBranchStmt(List.map normStmt body, dummyPos)
    | ReturnStmt(v, _) -> ReturnStmt(normExpr v, dummyPos)
    | BreakStmt _ -> BreakStmt dummyPos
    | ContinueStmt _ -> ContinueStmt dummyPos

let private normProdBody =
    function
    | ProdSimple s -> ProdSimple(normActualStr s)
    | ProdBlock stmts -> ProdBlock(List.map normStmt stmts)
    | ProdGuarded(bs, e) -> ProdGuarded(List.map normGuardBranch bs, Option.map normActualStr e)
    | ProdWeighted(bs, e) -> ProdWeighted(List.map normWeightBranch bs, Option.map normActualStr e)

let private normInterpBody =
    function
    | InterpSimple s -> InterpSimple(normActualStr s)
    | InterpBlock stmts -> InterpBlock(List.map normStmt stmts)
    | InterpGuarded(bs, e) -> InterpGuarded(List.map normGuardBranch bs, Option.map normActualStr e)

let private normRule =
    function
    | Production(h, b, _) -> Production(normHead h, normProdBody b, dummyPos)
    | Interpretation(h, b, _) -> Interpretation(normHead h, normInterpBody b, dummyPos)

let private normSettingEntry =
    function
    | ScalarEntry(k, e, _) -> ScalarEntry(k, normExpr e, dummyPos)
    | VectorEntry(k, x, y, z, _) -> VectorEntry(k, normExpr x, normExpr y, normExpr z, dummyPos)
    | VectorExprEntry(k, e, _) -> VectorExprEntry(k, normExpr e, dummyPos)

let private normTypeRef =
    function
    | TyFloat -> TyFloat
    | TyVec3 -> TyVec3
    | TyNamed(n, _) -> TyNamed(n, dummyPos)

let private normItem =
    function
    | Settings(es, _) -> Settings(List.map normSettingEntry es, dummyPos)
    | Let(n, e, _) -> Let(n, normExpr e, dummyPos)
    | Fn d ->
        Fn
            { Name = d.Name
              NamePos = dummyPos
              Params = d.Params |> List.map (fun p -> { Name = p.Name; NamePos = dummyPos; Type = Option.map normTypeRef p.Type })
              Body =
                match d.Body with
                | FnExprBody e -> FnExprBody(normExpr e)
                | FnBlockBody stmts -> FnBlockBody(List.map normStmt stmts)
              Pos = dummyPos }
    | Record r ->
        Record
            { Name = r.Name
              NamePos = dummyPos
              Fields =
                r.Fields
                |> List.map (fun f ->
                    { Name = f.Name
                      NamePos = dummyPos
                      Type = normTypeRef f.Type
                      Pos = dummyPos })
              Pos = dummyPos }
    | ModuleDeclItem md ->
        ModuleDeclItem
            { Name = md.Name
              NamePos = dummyPos
              ParamTypes = List.map normTypeRef md.ParamTypes
              Pos = dummyPos }
    | Include(n, _, path, _) -> Include(n, dummyPos, path, dummyPos)
    | Ignore(ns, _) -> Ignore(ns |> List.map (fun (n, _) -> n, dummyPos), dummyPos)
    | Consider(ns, _) -> Consider(ns |> List.map (fun (n, _) -> n, dummyPos), dummyPos)
    | Axiom(s, _) -> Axiom(normActualStr s, dummyPos)
    | RuleItem r -> RuleItem(normRule r)
    | TimedRuleItem t ->
        TimedRuleItem
            { Name = t.Name
              NamePos = dummyPos
              TerminalAge = normExpr t.TerminalAge
              Successor = normActualStr t.Successor
              Pos = dummyPos }
    | Curve c ->
        Curve
            { Name = c.Name
              NamePos = dummyPos
              Knots = c.Knots |> List.map (fun (x, y, _) -> normExpr x, normExpr y, dummyPos)
              Pos = dummyPos }
    | Contour c ->
        Contour
            { Name = c.Name
              NamePos = dummyPos
              Closed = c.Closed
              Points = c.Points |> List.map (fun (x, y, _) -> normExpr x, normExpr y, dummyPos)
              Pos = dummyPos }
    | Schedule sched ->
        let rec normSchedStmt =
            function
            | RunGroup(n, _) -> RunGroup(n, dummyPos)
            | RepeatBlock(c, body, _) -> RepeatBlock(normExpr c, List.map normSchedStmt body, dummyPos)

        Schedule
            { Init = Option.map (List.map normSchedStmt) sched.Init
              RepeatDerivations = List.map normSchedStmt sched.RepeatDerivations
              Finalize = Option.map (List.map normSchedStmt) sched.Finalize
              Pos = dummyPos }
    | Group g ->
        Group
            { Name = g.Name
              NamePos = dummyPos
              Dir = g.Dir
              Filter =
                g.Filter
                |> Option.map (function
                    | GroupIgnore(ns, _) -> GroupIgnore(ns |> List.map (fun (n, _) -> n, dummyPos), dummyPos)
                    | GroupConsider(ns, _) -> GroupConsider(ns |> List.map (fun (n, _) -> n, dummyPos), dummyPos))
              Rules = List.map normRule g.Rules
              Pos = dummyPos }

let private normFile (f: Ast.File) : Ast.File = List.map normItem f

// Bit-exact float/stats comparison helpers ------------------------------------

let private floatBits (x: float) = BitConverter.DoubleToInt64Bits x

let private vecBits (v: Vec3) =
    floatBits v.X, floatBits v.Y, floatBits v.Z

let private optFloatBits = Option.map floatBits

let private expectBitIdenticalGeometry (label: string) (a: Stats.GeometryStats) (b: Stats.GeometryStats) =
    let bboxBits (bb: Stats.BBox option) =
        bb |> Option.map (fun x -> vecBits x.Min, vecBits x.Max, vecBits x.Extent)

    let boBits (bo: Stats.BranchOrderStats list) =
        bo |> List.map (fun x -> x.Order, x.SegmentCount, floatBits x.TotalLength, x.PolygonCount)

    let leanBits (l: (float * float) option) =
        l |> Option.map (fun (x, z) -> floatBits x, floatBits z)

    Expect.equal (bboxBits b.BBox) (bboxBits a.BBox) $"%s{label}: bbox bit-identical"
    Expect.equal (optFloatBits b.Height) (optFloatBits a.Height) $"%s{label}: height bit-identical"
    Expect.equal (optFloatBits b.CrownWidth) (optFloatBits a.CrownWidth) $"%s{label}: crown_width bit-identical"
    Expect.equal (optFloatBits b.AspectRatio) (optFloatBits a.AspectRatio) $"%s{label}: aspect_ratio bit-identical"
    Expect.equal b.SegmentCount a.SegmentCount $"%s{label}: segment_count"
    Expect.equal b.PolygonCount a.PolygonCount $"%s{label}: polygon_count"
    Expect.equal b.GcCount a.GcCount $"%s{label}: gc_count"
    Expect.equal b.SurfaceCount a.SurfaceCount $"%s{label}: surface_count"
    Expect.equal (floatBits b.TotalSegmentLength) (floatBits a.TotalSegmentLength) $"%s{label}: total_segment_length bit-identical"
    Expect.equal (optFloatBits b.WidthMin) (optFloatBits a.WidthMin) $"%s{label}: width_min bit-identical"
    Expect.equal (optFloatBits b.WidthMax) (optFloatBits a.WidthMax) $"%s{label}: width_max bit-identical"
    Expect.equal (Option.map vecBits b.CenterOfMass) (Option.map vecBits a.CenterOfMass) $"%s{label}: center_of_mass bit-identical"
    Expect.equal (leanBits b.Lean) (leanBits a.Lean) $"%s{label}: lean bit-identical"
    Expect.equal (boBits b.BranchOrder) (boBits a.BranchOrder) $"%s{label}: branch_order bit-identical"

let private expectDerivationModuloLine (label: string) (a: Stats.DerivationStats) (b: Stats.DerivationStats) =
    Expect.equal b.Steps a.Steps $"%s{label}: steps"
    Expect.equal (optFloatBits b.Time) (optFloatBits a.Time) $"%s{label}: time bit-identical"
    Expect.equal b.DerivedModules a.DerivedModules $"%s{label}: derived_modules"
    Expect.equal b.DrawingModules a.DrawingModules $"%s{label}: drawing_modules"
    Expect.equal b.MaxBracketDepth a.MaxBracketDepth $"%s{label}: max_bracket_depth"
    Expect.equal b.FixedPointReached a.FixedPointReached $"%s{label}: fixed_point_reached"
    Expect.equal b.TotalRuleFirings a.TotalRuleFirings $"%s{label}: total_rule_firings"

    let firingsOf (d: Stats.DerivationStats) =
        d.RuleFirings |> List.map (fun rf -> rf.Predecessor, rf.Arity, rf.Count)

    Expect.equal (firingsOf b) (firingsOf a) $"%s{label}: rule_firings modulo line"

let private sha256Hex (text: string) =
    let bytes = Encoding.UTF8.GetBytes text
    Convert.ToHexString(SHA256.HashData bytes).ToLowerInvariant()

let private warningMultiset (diags: Diagnostic list) =
    diags |> List.map (fun d -> d.Severity, d.Code) |> List.sort

let private runPipeline (label: string) (baseDir: string) (seed: int64) (source: string) =
    let readSurface (relPath: string) =
        let normalized =
            relPath.Replace('\\', Path.DirectorySeparatorChar).Replace('/', Path.DirectorySeparatorChar)

        let fullPath =
            if String.IsNullOrEmpty baseDir then
                normalized
            else
                Path.Combine(baseDir, normalized)

        try
            Ok(File.ReadAllText fullPath)
        with e ->
            Error e.Message

    let compileRes =
        match Pipeline.compile source with
        | Ok v -> v
        | Error ds ->
            let msg = ds |> List.map (Diagnostic.format label) |> String.concat "\n"
            failtestf "%s: compile failed:\n%s" label msg

    let model, checkerWarnings = compileRes

    let modelWithSurfaces, surfaceWarnings =
        match Pipeline.loadSurfaces readSurface model with
        | Ok v -> v
        | Error ds ->
            let msg = ds |> List.map (Diagnostic.format label) |> String.concat "\n"
            failtestf "%s: loadSurfaces failed:\n%s" label msg

    let seededModel =
        { modelWithSurfaces with
            Settings = { modelWithSurfaces.Settings with Seed = seed } }

    let output =
        match Pipeline.run seededModel with
        | Ok o -> o
        | Error ds ->
            let msg = ds |> List.map (Diagnostic.format label) |> String.concat "\n"
            failtestf "%s: run failed:\n%s" label msg

    let stats =
        match Stats.analyze output.Derived output.Drawing output.DerivationTrace output.Geometry output.TurtleTrace with
        | Ok s -> s
        | Error ds ->
            let msg = ds |> List.map (Diagnostic.format label) |> String.concat "\n"
            failtestf "%s: stats failed:\n%s" label msg

    checkerWarnings, (checkerWarnings @ surfaceWarnings @ output.Warnings), stats

let private verifyFullRoundTrip (label: string) (baseDir: string) (seed: int64) (source: string) =
    let ast1 =
        match Parser.parse source with
        | Ok ast -> ast
        | Error ds -> failtestf "%s: original parse failed: %A" label ds

    let fmt1 =
        match PrettyPrint.formatFile ast1 with
        | Ok s -> s
        | Error err -> failtestf "%s: formatFile failed: %s" label err

    Expect.isTrue (fmt1.EndsWith "\n") $"%s{label}: formatted output must end with LF"
    Expect.isFalse (fmt1.Contains "\r") $"%s{label}: formatted output must not contain CR"
    Expect.isFalse (fmt1.StartsWith(char 0xFEFF)) $"%s{label}: formatted output must not have BOM"

    let ast2 =
        match Parser.parse fmt1 with
        | Ok ast -> ast
        | Error ds -> failtestf "%s: re-parse failed:\n%s\nerrors: %A" label fmt1 ds

    Expect.equal (normFile ast2) (normFile ast1) $"%s{label}: parse -> formatFile -> parse AST equality"

    let fmt2 =
        match PrettyPrint.formatFile ast2 with
        | Ok s -> s
        | Error err -> failtestf "%s: second formatFile failed: %s" label err

    Expect.equal fmt2 fmt1 $"%s{label}: idempotent formatting (byte-identical)"

    // Semantic invariance: original -> fmt1 -> fmt2
    let checkWarn1, allWarn1, stats1 = runPipeline label baseDir seed source
    let checkWarn2, allWarn2, stats2 = runPipeline (label + " [fmt1]") baseDir seed fmt1
    let _, _, stats3 = runPipeline (label + " [fmt2]") baseDir seed fmt2

    Expect.equal (warningMultiset checkWarn2) (warningMultiset checkWarn1) $"%s{label}: Checker warnings multiset"
    Expect.equal (warningMultiset allWarn2) (warningMultiset allWarn1) $"%s{label}: all pipeline warnings multiset"
    expectBitIdenticalGeometry label stats1.Geometry stats2.Geometry
    expectDerivationModuloLine label stats1.Derivation stats2.Derivation

    // Idempotence on stats JSON SHA-256 (fmt1 vs fmt2)
    let json2 = Stats.toJson false stats2
    let json3 = Stats.toJson false stats3
    Expect.equal (sha256Hex json3) (sha256Hex json2) $"%s{label}: fmt1 vs fmt2 Stats.toJson SHA-256"
    Expect.equal json3 json2 $"%s{label}: fmt1 vs fmt2 Stats.toJson exact text"

let private verifyAstOnlyRoundTrip (label: string) (ast1: Ast.File) =
    let fmt1 =
        match PrettyPrint.formatFile ast1 with
        | Ok s -> s
        | Error err -> failtestf "%s: formatFile failed: %s" label err

    Expect.isTrue (fmt1.EndsWith "\n") $"%s{label}: ends with LF"
    Expect.isFalse (fmt1.Contains "\r") $"%s{label}: no CR"

    let ast2 =
        match Parser.parse fmt1 with
        | Ok ast -> ast
        | Error ds -> failtestf "%s: re-parse failed:\n%s\nerrors: %A" label fmt1 ds

    Expect.equal (normFile ast2) (normFile ast1) $"%s{label}: AST equality"

    let fmt2 =
        match PrettyPrint.formatFile ast2 with
        | Ok s -> s
        | Error err -> failtestf "%s: second formatFile failed: %s" label err

    Expect.equal fmt2 fmt1 $"%s{label}: idempotence"
    fmt1

let private verifySourceAstRoundTrip (label: string) (source: string) =
    let ast1 =
        match Parser.parse source with
        | Ok ast -> ast
        | Error ds -> failtestf "%s: parse failed: %A" label ds

    verifyAstOnlyRoundTrip label ast1

let private verifyExprRoundTrip (label: string) (expr: Expr) (expectedText: string option) =
    let formatted =
        match PrettyPrint.formatExpr expr with
        | Ok s -> s
        | Error err -> failtestf "%s: formatExpr failed: %s" label err

    match expectedText with
    | Some exp -> Expect.equal formatted exp $"%s{label}: formatted text"
    | None -> ()

    let parsed =
        match Parser.parseExpr formatted with
        | Ok e -> e
        | Error ds -> failtestf "%s: parseExpr(%s) failed: %A" label formatted ds

    Expect.equal (normExpr parsed) (normExpr expr) $"%s{label}: expression AST round-trip"

    let formatted2 =
        match PrettyPrint.formatExpr parsed with
        | Ok s -> s
        | Error err -> failtestf "%s: second formatExpr failed: %s" label err

    Expect.equal formatted2 formatted $"%s{label}: expression idempotence"

let private listRpFiles (dir: string) =
    if Directory.Exists dir then
        Directory.GetFiles(dir, "*.rp") |> Array.sort |> Array.toList
    else
        []

let private modElem name args =
    Module { Name = name; Args = args; Pos = dummyPos }

let private formal name ps =
    { Name = name; Params = ps; Pos = dummyPos }

let private simpleHead name ps =
    { Left = []
      LeftKind = OldContext
      Pred = formal name ps
      Right = []
      RightKind = OldContext }

[<Tests>]
let corpusRoundTripTests =
    let exampleFiles = listRpFiles examplesDir
    let corpusFiles = listRpFiles corpusDir
    let fullStarterFiles = listRpFiles fullStartersDir
    let smokeStarterFiles = listRpFiles smokeStartersDir
    let synthCorpusFiles = listRpFiles synthCorpusDir

    testList
        "PrettyPrint corpus round-trip"
        [ test "expected corpus file counts are present" {
              Expect.equal exampleFiles.Length 65 "65 examples/*.rp"
              Expect.equal corpusFiles.Length 67 "67 corpus/archetypes/*.rp"
              Expect.equal fullStarterFiles.Length 16 "16 benchmarks/v2/starters/full/*.rp"
              Expect.equal smokeStarterFiles.Length 13 "13 benchmarks/v2/starters/smoke/*.rp"
          }

          testList
              "examples (65)"
              [ for path in exampleFiles do
                    let name = Path.GetFileNameWithoutExtension path

                    yield
                        test name {
                            let src = File.ReadAllText path
                            verifyFullRoundTrip name examplesDir (exampleSeedOf name) src
                        } ]

          testList
              "corpus/archetypes (67)"
              [ for path in corpusFiles do
                    let name = Path.GetFileNameWithoutExtension path

                    yield
                        test name {
                            let src = File.ReadAllText path
                            verifyFullRoundTrip name corpusDir 0L src
                        } ]

          testList
              "benchmarks/v2/starters/full (16)"
              [ for path in fullStarterFiles do
                    let name = Path.GetFileNameWithoutExtension path

                    yield
                        test name {
                            let src = File.ReadAllText path
                            verifyFullRoundTrip name fullStartersDir 0L src
                        } ]

          testList
              "benchmarks/v2/starters/smoke (13)"
              [ for path in smokeStarterFiles do
                    let name = Path.GetFileNameWithoutExtension path

                    yield
                        test name {
                            let src = File.ReadAllText path
                            verifyFullRoundTrip name smokeStartersDir 0L src
                        } ]

          if not synthCorpusFiles.IsEmpty then
              testList
                  "synth_corpus/archetypes"
                  [ for path in synthCorpusFiles do
                        let name = Path.GetFileNameWithoutExtension path

                        yield
                            test name {
                                let src = File.ReadAllText path
                                verifyFullRoundTrip name synthCorpusDir 0L src
                            } ] ]

[<Tests>]
let edgeCaseTests =
    let id n = Ident(n, dummyPos)

    testList
        "PrettyPrint adversarial edge cases"
        [ test "precedence and associativity round-trip" {
              // Pow vs Neg
              verifyExprRoundTrip "(-2)^2" (Binary(Pow, Neg(Num 2.0), Num 2.0)) (Some "(-2) ^ 2")
              verifyExprRoundTrip "-2^2" (Neg(Binary(Pow, Num 2.0, Num 2.0))) (Some "-2 ^ 2")
              verifyExprRoundTrip "synthetic negative Num ^ 2" (Binary(Pow, Num -3.5, Num 2.0)) (Some "(-3.5) ^ 2")
              verifyExprRoundTrip "synthetic Neg(Num -3.5)" (Neg(Num -3.5)) (Some "-(-3.5)")
              verifyExprRoundTrip "2 ^ -3" (Binary(Pow, Num 2.0, Neg(Num 3.0))) (Some "2 ^ -3")
              verifyExprRoundTrip "2 ^ 3 ^ 2 (right assoc)" (Binary(Pow, Num 2.0, Binary(Pow, Num 3.0, Num 2.0))) (Some "2 ^ 3 ^ 2")
              verifyExprRoundTrip "(a ^ b) ^ c (left parenthesized)" (Binary(Pow, Binary(Pow, id "a", id "b"), id "c")) (Some "(a ^ b) ^ c")
              verifyExprRoundTrip "2 ^ (-3) ^ 2" (Binary(Pow, Num 2.0, Binary(Pow, Neg(Num 3.0), Num 2.0))) (Some "2 ^ (-3) ^ 2")
              verifyExprRoundTrip "2 ^ -3 ^ 2" (Binary(Pow, Num 2.0, Neg(Binary(Pow, Num 3.0, Num 2.0)))) (Some "2 ^ -3 ^ 2")
              verifyExprRoundTrip "2 ^ (a * b)" (Binary(Pow, Num 2.0, Binary(Mul, id "a", id "b"))) (Some "2 ^ (a * b)")

              // Left-assoc binary ops must parenthesize equal-precedence right child
              verifyExprRoundTrip "a + (b + c)" (Binary(Add, id "a", Binary(Add, id "b", id "c"))) (Some "a + (b + c)")
              verifyExprRoundTrip "(a + b) + c" (Binary(Add, Binary(Add, id "a", id "b"), id "c")) (Some "a + b + c")
              verifyExprRoundTrip "a - (b - c)" (Binary(Sub, id "a", Binary(Sub, id "b", id "c"))) (Some "a - (b - c)")
              verifyExprRoundTrip "a - (b + c)" (Binary(Sub, id "a", Binary(Add, id "b", id "c"))) (Some "a - (b + c)")
              verifyExprRoundTrip "8 * (5 % 3)" (Binary(Mul, Num 8.0, Binary(Mod, Num 5.0, Num 3.0))) (Some "8 * (5 % 3)")
              verifyExprRoundTrip "a / (b * c)" (Binary(Div, id "a", Binary(Mul, id "b", id "c"))) (Some "a / (b * c)")
              verifyExprRoundTrip "a % (b % c)" (Binary(Mod, id "a", Binary(Mod, id "b", id "c"))) (Some "a % (b % c)")
              verifyExprRoundTrip "a && (b && c)" (Binary(And, id "a", Binary(And, id "b", id "c"))) (Some "a && (b && c)")
              verifyExprRoundTrip "(a && b) && c" (Binary(And, Binary(And, id "a", id "b"), id "c")) (Some "a && b && c")
              verifyExprRoundTrip "a || (b || c)" (Binary(Or, id "a", Binary(Or, id "b", id "c"))) (Some "a || (b || c)")
              verifyExprRoundTrip "(a || b) || c" (Binary(Or, Binary(Or, id "a", id "b"), id "c")) (Some "a || b || c")

              // Non-associative Rel
              verifyExprRoundTrip "(a < b) == 1" (Binary(Eq, Binary(Lt, id "a", id "b"), Num 1.0)) (Some "(a < b) == 1")
              verifyExprRoundTrip "1 == (a < b)" (Binary(Eq, Num 1.0, Binary(Lt, id "a", id "b"))) (Some "1 == (a < b)")
              verifyExprRoundTrip "(a <= b) != (c >= d)" (Binary(Ne, Binary(Le, id "a", id "b"), Binary(Ge, id "c", id "d"))) (Some "(a <= b) != (c >= d)")

              // Prefix Neg and Not
              verifyExprRoundTrip "-(-x)" (Neg(Neg(id "x"))) (Some "-(-x)")
              verifyExprRoundTrip "-(a + b)" (Neg(Binary(Add, id "a", id "b"))) (Some "-(a + b)")
              verifyExprRoundTrip "-(a * b)" (Neg(Binary(Mul, id "a", id "b"))) (Some "-(a * b)")
              verifyExprRoundTrip "a - -b" (Binary(Sub, id "a", Neg(id "b"))) (Some "a - -b")
              verifyExprRoundTrip "!(!x)" (Not(Not(id "x"))) (Some "!(!x)")
              verifyExprRoundTrip "!(a && b)" (Not(Binary(And, id "a", id "b"))) (Some "!(a && b)")
              verifyExprRoundTrip "!(a || b)" (Not(Binary(Or, id "a", id "b"))) (Some "!(a || b)")
              verifyExprRoundTrip "!a < b" (Not(Binary(Lt, id "a", id "b"))) (Some "!a < b")
              verifyExprRoundTrip "(!a) == b" (Binary(Eq, Not(id "a"), id "b")) (Some "(!a) == b")

              // Zero-arg Call emits ()
              verifyExprRoundTrip "zero-arg call" (Call("foo", [], dummyPos)) (Some "foo()")
              verifyExprRoundTrip "multi-arg call" (Call("clamp", [ id "x"; Num 0.0; Num 1.0 ], dummyPos)) (Some "clamp(x, 0, 1)")
          }

          test "exact finite float round-trip and -0.0 normalization" {
              let values =
                  [ 0.0
                    -0.0
                    1.0
                    -1.0
                    1.0 / 3.0
                    Math.PI
                    0.1 + 0.2
                    1e-300
                    -1e-300
                    Double.Epsilon
                    -Double.Epsilon
                    Double.MaxValue
                    Double.MinValue
                    1.2345678901234567 ]

              for v in values do
                  let expr = Num v
                  let txt =
                      match PrettyPrint.formatExpr expr with
                      | Ok s -> s
                      | Error e -> failtestf "failed for %A: %s" v e

                  if v = 0.0 then
                      Expect.equal txt "0" "-0.0 and 0.0 format as 0"

                  let parsed =
                      match Parser.parseExpr txt with
                      | Ok e -> e
                      | Error ds -> failtestf "parseExpr failed for %s: %A" txt ds

                  let evalVal =
                      match parsed with
                      | Num x -> x
                      | Neg(Num x) -> -x
                      | other -> failtestf "unexpected parsed expr %A" other

                  let expected = if v = 0.0 then 0.0 else v
                  Expect.equal (floatBits evalVal) (floatBits expected) $"bit-identical round-trip for %s{txt}"
          }

          test "semantic verification of (-2)^2 vs -2^2 and 8*(5%3) and a-(b-c)" {
              let src =
                  """settings { derivations = 0; }
let v1 = (-2) ^ 2;
let v2 = -2 ^ 2;
let v3 = 8 * (5 % 3);
let v4 = 10 - (4 - 1);
let v5 = 24 / (6 * 2);
let v6 = (2 ^ 3) ^ 2;
let v7 = 2 ^ 3 ^ 2;
let v8 = (1 < 2) == 1;
let v9 = 1 + (2 + 3);
axiom: F(v1) +(10) F(v2 + 10) +(10) F(v3) +(10) F(v4) +(10) F(v5) +(10) F(v6) +(10) F(v7) +(10) F(v8) +(10) F(v9);
"""

              verifyFullRoundTrip "expr_semantics" "" 0L src
              let _, _, stats = runPipeline "expr_semantics_check" "" 0L src
              // 4 + (-4 + 10) + 16 + 7 + 2 + 64 + 512 + 1 + 6 = 618
              Expect.floatClose Accuracy.veryHigh stats.Geometry.TotalSegmentLength 618.0 "exact precedence evaluation"
          }

          test "empty, empty branch [ ], cut %, empty settings { }, and zero-arg modules" {
              let src =
                  """settings { }
axiom: [ ] F [ A % B ] %;
A -> empty;
B -> [ ];
"""

              let formatted = verifySourceAstRoundTrip "empty_and_cut" src
              Expect.stringContains formatted "settings { }" "empty settings block"
              Expect.stringContains formatted "[ ]" "empty branch emitted as [ ]"
              Expect.isFalse (formatted.Contains "[ empty ]") "never emits [ empty ]"
              Expect.stringContains formatted "A -> empty;" "empty top-level successor"
              Expect.stringContains formatted "B -> [ ];" "empty branch successor"
              verifyFullRoundTrip "empty_and_cut_semantic" "" 0L src
          }

          test "collision-free spacing: * < - > * -> +, ?P/?H adjacency, negative PNum, include raw backslashes" {
              let src =
                  "ignore: + - ?P;\n"
                  + "axiom: ?P(0, 0, 0) ?H(0, 0, 0) A(-3.5, -0.25, 0) F F;\n"
                  + "* < - > * -> +;\n"
                  + "?P(x, y, _) ?H(hx, hy, _) < A(-3.5, -0.25, _) : when y > 0 -> F(x) else -> F(1);\n"
                  + "?P(_, _, _) -> empty;\n"
                  + "?H(_, _, _) -> empty;\n"

              let formatted = verifySourceAstRoundTrip "collisions" src
              Expect.stringContains formatted "* < - > * -> +;" "minus predecessor surrounded by spaces"
              Expect.stringContains formatted "?P(0, 0, 0) ?H(0, 0, 0) A(-3.5, -0.25, 0) F F;" "query & module spacing"
              verifyFullRoundTrip "collisions_semantic" "" 0L src

              // Raw include path with backslashes (no escaping) and symbol surface name
              let incSrc = "include @ = \"surfaces\\leaf.s\";\naxiom: ~@;\n"
              let incFmt = verifySourceAstRoundTrip "include_raw_backslash" incSrc
              Expect.stringContains incFmt "include @ = \"surfaces\\leaf.s\";" "backslash preserved verbatim"
          }

          test "timed at rules, consider, multi-branch weighted/guarded/interp, nested RBranch, fn, Unicode" {
              let timedSrc =
                  """settings { time = 2.5; width_scale = 0.5; }
let k = 2;
fn scale(x, y) = x * y;
axiom: a(0);
a at 1 -> s(0) a(0);
s(t) as F(scale(k, t));
"""

              verifyFullRoundTrip "timed_and_fn" "" 0L timedSrc

              let complexSrc =
                  """settings { derivations = 2; tropism = (0, -1, 0); elasticity = 0.1; }
consider: α β1 𝐀1;
let p = 0.5;
fn f1(x) = x + p;
let q = f1(1);
axiom: α(q) [ β1(1) [ 𝐀1 ] 🌿 ];
α(x) < β1(y) > [ 𝐀1 * ] :
  when x > 0 weight 0.7 -> F(y)
  when x > 0 weight 0.3 -> F(y * 2)
  else -> empty;
α(x) :
  weight 1 -> α(x + 1)
  when x > 1 weight 2 -> β1(x);
β1(x) :
  when x > 0 as F(x)
  else as [ ];
"""

              let formatted = verifySourceAstRoundTrip "complex_unicode" complexSrc
              // Exact prelude order preserved: let p -> fn f1 -> let q
              let idxP = formatted.IndexOf "let p = 0.5;"
              let idxF = formatted.IndexOf "fn f1(x) = x + p;"
              let idxQ = formatted.IndexOf "let q = f1(1);"
              Expect.isTrue (idxP >= 0 && idxF > idxP && idxQ > idxF) "prelude source order preserved"
              verifyFullRoundTrip "complex_unicode_semantic" "" 0L complexSrc
          }

          test "empty Ast.File round-trips cleanly" {
              let fmt = verifyAstOnlyRoundTrip "empty_file" []
              Expect.equal fmt "\n" "empty file formats as single LF"
          }

          test "synthetic negative PNum -0.0 normalizes cleanly" {
              let ast: Ast.File =
                  [ Axiom([ modElem "A" [ Num 0.0 ] ], dummyPos)
                    RuleItem(Production(simpleHead "A" [ PNum -0.0 ], ProdSimple [ modElem "F" [] ], dummyPos)) ]

              let fmt = verifyAstOnlyRoundTrip "neg_zero_pnum" ast
              Expect.stringContains fmt "A(0) -> F;" "-0.0 PNum formats as 0"
          } ]

[<Tests>]
let rejectionTests =
    let expectFormatError (label: string) (file: Ast.File) =
        match PrettyPrint.formatFile file with
        | Error _ -> ()
        | Ok s -> failtestf "%s: expected Error, but got Ok:\n%s" label s

    testList
        "PrettyPrint rejects unparseable synthetic AST shapes"
        [ test "RBranch [] (top-level and nested)" {
              let h1 =
                  { Left = []
                    LeftKind = OldContext
                    Pred = formal "A" []
                    Right = [ RBranch [] ]
                    RightKind = OldContext }

              let h2 =
                  { Left = []
                    LeftKind = OldContext
                    Pred = formal "A" []
                    Right = [ RBranch [ RModule(formal "B" []); RBranch [] ] ]
                    RightKind = OldContext }

              expectFormatError "top-level RBranch []" [ RuleItem(Production(h1, ProdSimple [], dummyPos)) ]
              expectFormatError "nested RBranch []" [ RuleItem(Production(h2, ProdSimple [], dummyPos)) ]
          }

          test "empty Ignore and Consider" {
              expectFormatError "Ignore []" [ Ignore([], dummyPos) ]
              expectFormatError "Consider []" [ Consider([], dummyPos) ]
          }

          test "Fn with empty Params" {
              let badFn =
                  Fn
                      { Name = "f"
                        NamePos = dummyPos
                        Params = []
                        Body = FnExprBody(Num 1.0)
                        Pos = dummyPos }

              expectFormatError "Fn Params = []" [ badFn ]
          }

          test "empty ProdGuarded, ProdWeighted, InterpGuarded" {
              let h = simpleHead "A" []
              expectFormatError "ProdGuarded ([], None)" [ RuleItem(Production(h, ProdGuarded([], None), dummyPos)) ]
              expectFormatError "ProdGuarded ([], Some [])" [ RuleItem(Production(h, ProdGuarded([], Some []), dummyPos)) ]
              expectFormatError "ProdWeighted ([], None)" [ RuleItem(Production(h, ProdWeighted([], None), dummyPos)) ]
              expectFormatError "ProdWeighted ([], Some [])" [ RuleItem(Production(h, ProdWeighted([], Some []), dummyPos)) ]
              expectFormatError "InterpGuarded ([], None)" [ RuleItem(Interpretation(h, InterpGuarded([], None), dummyPos)) ]
              expectFormatError "InterpGuarded ([], Some [])" [ RuleItem(Interpretation(h, InterpGuarded([], Some []), dummyPos)) ]
          }

          test "ProdWeighted with Some else and unguarded branch (RP0009)" {
              let h = simpleHead "A" []

              let unguardedOnly =
                  ProdWeighted([ { Guard = None; Weight = Num 1.0; Successor = [] } ], Some [])

              let mixed =
                  ProdWeighted(
                      [ { Guard = Some(Num 1.0); Weight = Num 1.0; Successor = [] }
                        { Guard = None; Weight = Num 2.0; Successor = [] } ],
                      Some [ modElem "F" [] ]
                  )

              expectFormatError "all-unguarded weighted + else" [ RuleItem(Production(h, unguardedOnly, dummyPos)) ]
              expectFormatError "mixed guarded/unguarded weighted + else" [ RuleItem(Production(h, mixed, dummyPos)) ]
          }

          test "Cut inside InterpBody (RP0020)" {
              let h = simpleHead "A" []

              expectFormatError
                  "Cut in InterpSimple"
                  [ RuleItem(Interpretation(h, InterpSimple [ Cut ], dummyPos)) ]

              expectFormatError
                  "nested Cut in InterpSimple"
                  [ RuleItem(Interpretation(h, InterpSimple [ Branch [ modElem "F" []; Branch [ Cut ] ] ], dummyPos)) ]

              expectFormatError
                  "Cut in InterpGuarded branch"
                  [ RuleItem(Interpretation(h, InterpGuarded([ { Guard = Num 1.0; Successor = [ Cut ] } ], None), dummyPos)) ]

              expectFormatError
                  "Cut in InterpGuarded else"
                  [ RuleItem(
                        Interpretation(
                            h,
                            InterpGuarded([ { Guard = Num 1.0; Successor = [ modElem "F" [] ] } ], Some [ Branch [ Cut ] ]),
                            dummyPos
                        )
                    ) ]
          }

          test "non-finite floats in Expr.Num and Pattern.PNum" {
              for bad in [ nan; infinity; -infinity ] do
                  expectFormatError $"Let Num %A{bad}" [ Let("x", Num bad, dummyPos) ]
                  expectFormatError $"PNum %A{bad}" [ RuleItem(Production(simpleHead "A" [ PNum bad ], ProdSimple [], dummyPos)) ]
                  Expect.isError (PrettyPrint.formatExpr (Num bad)) $"formatExpr %A{bad}"
          }

          test "invalid Include paths" {
              for bad in [ ""; "a\"b.s"; "a\nb.s"; "a\rb.s"; "a\000b.s" ] do
                  expectFormatError $"Include path %A{bad}" [ Include("L", dummyPos, bad, dummyPos) ]
          }

          test "invalid synthetic identifiers and module names" {
              let loneSurrogate = string (char 0xD800)
              let bom = string (char 0xFEFF)

              for badId in [ ""; "let"; "empty"; "module"; "world"; "material"; "record"; "curve"; "Vec3"; "angle"; "_"; "a b"; "1x"; loneSurrogate; bom ] do
                  expectFormatError $"Let %A{badId}" [ Let(badId, Num 1.0, dummyPos) ]
                  expectFormatError $"Ident %A{badId}" [ Let("ok", Ident(badId, dummyPos), dummyPos) ]
                  expectFormatError $"Call %A{badId}" [ Let("ok", Call(badId, [], dummyPos), dummyPos) ]
                  expectFormatError $"PVar %A{badId}" [ RuleItem(Production(simpleHead "A" [ PVar(badId, dummyPos) ], ProdSimple [], dummyPos)) ]

                  expectFormatError
                      $"Fn param %A{badId}"
                      [ Fn
                            { Name = "ok"
                              NamePos = dummyPos
                              Params = [ { Name = badId; NamePos = dummyPos; Type = None } ]
                              Body = FnExprBody(Num 1.0)
                              Pos = dummyPos } ]

              for badMod in [ ""; "let"; "empty"; "module"; "world"; "material"; "record"; "curve"; "Vec3"; "angle"; "_"; "?"; "?X"; "["; "]"; "%"; "->"; "a b"; "−"; loneSurrogate; bom ] do
                  expectFormatError $"ActualModule %A{badMod}" [ Axiom([ modElem badMod [] ], dummyPos) ]
                  expectFormatError $"FormalModule %A{badMod}" [ RuleItem(Production(simpleHead badMod [], ProdSimple [], dummyPos)) ]
                  expectFormatError $"Ignore %A{badMod}" [ Ignore([ badMod, dummyPos ], dummyPos) ]
                  expectFormatError $"Consider %A{badMod}" [ Consider([ badMod, dummyPos ], dummyPos) ]
                  expectFormatError $"Include %A{badMod}" [ Include(badMod, dummyPos, "leaf.s", dummyPos) ]

                  expectFormatError
                      $"TimedRule %A{badMod}"
                      [ TimedRuleItem
                            { Name = badMod
                              NamePos = dummyPos
                              TerminalAge = Num 1.0
                              Successor = []
                              Pos = dummyPos } ]
          }

          test "P1 synthetic AST nodes format cleanly with canonical LF and nested NoRecExpr parens" {
              let recLit = RecordLit("Seg", dummyPos, [ "len", dummyPos, Num 1.0; "width", dummyPos, Num 0.1 ], dummyPos)
              let nestedRecCond = Binary(Gt, FieldAccess(recLit, "len", dummyPos), Num 0.0)
              let nestedRecBound = FieldAccess(recLit, "len", dummyPos)

              let p1File: Ast.File =
                  [ Record
                        { Name = "Seg"
                          NamePos = dummyPos
                          Fields =
                            [ { Name = "len"; NamePos = dummyPos; Type = TyFloat; Pos = dummyPos }
                              { Name = "width"; NamePos = dummyPos; Type = TyFloat; Pos = dummyPos }
                              { Name = "angle"; NamePos = dummyPos; Type = TyFloat; Pos = dummyPos }
                              { Name = "length"; NamePos = dummyPos; Type = TyFloat; Pos = dummyPos } ]
                          Pos = dummyPos }
                    ModuleDeclItem
                        { Name = "I"
                          NamePos = dummyPos
                          ParamTypes = [ TyNamed("Seg", dummyPos); TyVec3 ]
                          Pos = dummyPos }
                    Curve
                        { Name = "taper_c"
                          NamePos = dummyPos
                          Knots = [ Num 0.0, Num 1.0, dummyPos; Num 1.0, Num 0.0, dummyPos ]
                          Pos = dummyPos }
                    Contour
                        { Name = "blade"
                          NamePos = dummyPos
                          Closed = false
                          Points = [ Num -0.5, Num 0.0, dummyPos; Num 0.5, Num 0.0, dummyPos ]
                          Pos = dummyPos }
                    Settings([ VectorExprEntry(Tropism, Call("vec3", [ Num 0.0; Neg(Num 1.0); Num 0.0 ], dummyPos), dummyPos) ], dummyPos)
                    Let("chosen", IfExpr([ nestedRecCond, recLit, dummyPos ], recLit, dummyPos), dummyPos)
                    Schedule
                        { Init = Some [ RunGroup("setup", dummyPos) ]
                          RepeatDerivations = [ RepeatBlock(nestedRecBound, [ RunGroup("grow", dummyPos) ], dummyPos) ]
                          Finalize = None
                          Pos = dummyPos }
                    Group
                        { Name = "grow"
                          NamePos = dummyPos
                          Dir = Backward
                          Filter = Some(GroupIgnore([ "+", dummyPos ], dummyPos))
                          Rules =
                            [ Production(
                                  { Left = []
                                    LeftKind = OldContext
                                    Pred = formal "I" [ PVar("s", dummyPos) ]
                                    Right = [ RModule(formal "I" [ PVar("r", dummyPos) ]) ]
                                    RightKind = NewContext },
                                  ProdBlock
                                      [ LocalLet(true, "x", dummyPos, FieldAccess(Ident("s", dummyPos), "width", dummyPos), dummyPos)
                                        AssignStmt({ Root = "x"; RootPos = dummyPos; Fields = [] }, AddAssign, Num 1.0, dummyPos)
                                        IfStmt(
                                            [ nestedRecCond, [ ProduceStmt([ modElem "F" [ Ident("x", dummyPos) ] ], dummyPos) ], dummyPos ],
                                            None,
                                            dummyPos
                                        )
                                        ForStmt("k", dummyPos, Num 0.0, nestedRecBound, [ ProduceStmt([ modElem "F" [ Ident("k", dummyPos) ] ], dummyPos) ], dummyPos) ],
                                  dummyPos
                              ) ]
                          Pos = dummyPos } ]

              match PrettyPrint.formatFile p1File with
              | Error err -> failtestf "expected P1 PrettyPrint Ok, got Error: %s" err
              | Ok text ->
                  Expect.isFalse (text.Contains "\r") "LF only"
                  Expect.stringContains text "record Seg {" "record"
                  Expect.stringContains text "  width: float;" "setting name accepted as FieldName"
                  Expect.stringContains text "  angle: float;" "setting name accepted as FieldName"
                  Expect.stringContains text "  length: float;" "builtin name accepted as FieldName"
                  Expect.stringContains text "module I(Seg, Vec3);" "module decl"
                  Expect.stringContains text "curve taper_c = [(0, 1), (1, 0)];" "curve"
                  Expect.stringContains text "contour blade = open [(-0.5, 0), (0.5, 0)];" "contour"
                  Expect.stringContains text "if (Seg { len = 1; width = 0.1; }).len > 0 { Seg { len = 1; width = 0.1; } } else { Seg { len = 1; width = 0.1; } }" "IfExpr wraps NoRecExpr condition but not branch body"
                  Expect.stringContains text "repeat (Seg { len = 1; width = 0.1; }).len {" "repeat NoRecExpr wraps nested RecordLit"
                  Expect.stringContains text "if (Seg { len = 1; width = 0.1; }).len > 0 {" "if stmt NoRecExpr wraps nested RecordLit"
                  Expect.stringContains text "for k in 0..(Seg { len = 1; width = 0.1; }).len {" "for bound NoRecExpr wraps nested RecordLit"
                  Expect.stringContains text ">> I(r) -> do {" "NewContext >> and ProdBlock"
          }

          test "P1 synthetic AST rejections (invalid FieldName, << + >>, block-kind statements, Group rules)" {
              for badField in [ "record"; "if"; "world"; "material"; "module"; "_" ] do
                  expectFormatError $"FieldAccess %s{badField}" [ Let("a", FieldAccess(Ident("s", dummyPos), badField, dummyPos), dummyPos) ]

                  expectFormatError
                      $"RecordField %s{badField}"
                      [ Record
                            { Name = "R"
                              NamePos = dummyPos
                              Fields = [ { Name = badField; NamePos = dummyPos; Type = TyFloat; Pos = dummyPos } ]
                              Pos = dummyPos } ]

              // Combined << and >> in one head (RP0030)
              let badHead =
                  { Left = [ LAny ]
                    LeftKind = NewContext
                    Pred = formal "A" []
                    Right = [ RAny ]
                    RightKind = NewContext }

              expectFormatError "combined << and >>" [ RuleItem(Production(badHead, ProdSimple [], dummyPos)) ]

              // Interpretation inside Group (RP0030)
              expectFormatError
                  "Interpretation inside Group"
                  [ Group
                        { Name = "g"
                          NamePos = dummyPos
                          Dir = Forward
                          Filter = None
                          Rules = [ Interpretation(simpleHead "A" [], InterpSimple [], dummyPos) ]
                          Pos = dummyPos } ]

              // Leading `}` module in Group and ForChildrenStmt
              expectFormatError
                  "leading } in Group"
                  [ Group
                        { Name = "g"
                          NamePos = dummyPos
                          Dir = Forward
                          Filter = None
                          Rules = [ Production(simpleHead "}" [], ProdSimple [], dummyPos) ]
                          Pos = dummyPos } ]

              expectFormatError
                  "leading } in ForChildrenStmt"
                  [ RuleItem(
                        Production(
                            simpleHead "A" [],
                            ProdBlock [ ForChildrenStmt([ { Pattern = ChildModule(formal "}" []); Body = []; Pos = dummyPos } ], dummyPos) ],
                            dummyPos
                        )
                    ) ]

              // Block-kind statement legality
              expectFormatError
                  "ReturnStmt in ProdBlock"
                  [ RuleItem(Production(simpleHead "A" [], ProdBlock [ ReturnStmt(Num 1.0, dummyPos) ], dummyPos)) ]

              expectFormatError
                  "ForChildrenStmt in InterpBlock"
                  [ RuleItem(
                        Interpretation(
                            simpleHead "A" [],
                            InterpBlock [ ForChildrenStmt([ { Pattern = ChildAny dummyPos; Body = []; Pos = dummyPos } ], dummyPos) ],
                            dummyPos
                        )
                    ) ]

              expectFormatError
                  "ProduceStmt in FnBlock"
                  [ Fn
                        { Name = "f"
                          NamePos = dummyPos
                          Params = [ { Name = "x"; NamePos = dummyPos; Type = None } ]
                          Body = FnBlockBody [ ProduceStmt([], dummyPos) ]
                          Pos = dummyPos } ]
          }

          test "PR 3 full syntax parse -> PrettyPrint.formatFile -> re-parse round-trip (incl. RecordLit in NoRecExpr)" {
              let src =
                  """
settings {
  derivations = 2;
  tropism = vec3(0, -1, 0);
  elasticity = 0.2;
}

record Seg {
  len: float;
  width: float;
  dir: Vec3;
}

module I(Seg, Vec3);

let base_seg = Seg { len = 1.5; width = 0.2; dir = vec3(0, 1, 0); };

fn step_seg(s: Seg, k) {
  let mut cur = s;
  cur.len += k;
  cur.dir *= 1;
  cur.dir /= 1;
  cur.dir -= vec3(0, 0, 0);
  cur = cur with { width = if (Seg { len = k; width = 0.1; dir = vec3(0, 1, 0); }).len > 0 { cur.width * 0.9 } else { cur.width }; };
  for i in 0..(Seg { len = 2; width = 0.1; dir = vec3(0, 1, 0); }).len {
    if i == 1 {
      continue;
    } else if i == 2 {
      break;
    } else {
      cur.len += 0.1;
    }
  }
  return cur;
}

fn dir_len(v: Vec3) = length(v);

axiom: I(base_seg, vec3(0, 1, 0));

I(s, v) -> do {
  let next = step_seg(s, 0.5);
  if (Seg { len = next.len; width = next.width; dir = v; }).len > 0 {
    produce I(next, rotate_axis(v, vec3(0, 0, 1), 15));
    produce_branch {
      produce +(20) F(next.len + dir_len(v) + rand(0, 0.1));
    }
  } else {
    produce empty;
  }
}

I(s, _) as do {
  produce !(s.width) F(s.len);
}
"""

              match Parser.parse src with
              | Error ds -> failtestf "parse failed: %A" ds
              | Ok ast1 ->
                  match PrettyPrint.formatFile ast1 with
                  | Error err -> failtestf "formatFile failed: %s" err
                  | Ok formatted ->
                      Expect.isFalse (formatted.Contains "\r") "LF only"

                      match Parser.parse formatted with
                      | Error ds -> failtestf "re-parse failed:\n%s\nerrors: %A" formatted ds
                      | Ok ast2 ->
                          Expect.equal (normFile ast2) (normFile ast1) "AST round-trip modulo Pos"

                          match PrettyPrint.formatFile ast2 with
                          | Error err -> failtestf "second format failed: %s" err
                          | Ok formatted2 -> Expect.equal formatted2 formatted "canonical idempotence"

                          // Also verify compiled derivation output matches bit-for-bit
                          match Checker.check ast1, Checker.check ast2 with
                          | Ok(m1, _), Ok(m2, _) ->
                              let o1 = Pipeline.run m1
                              let o2 = Pipeline.run m2

                              match o1, o2 with
                              | Ok r1, Ok r2 ->
                                  Expect.equal (Model.formatLString m2 r2.Derived) (Model.formatLString m1 r1.Derived) "derived matches"
                                  Expect.equal (Model.formatLString m2 r2.Drawing) (Model.formatLString m1 r1.Drawing) "drawing matches"
                              | a, b -> failtestf "pipeline mismatch: %A vs %A" a b
                          | a, b -> failtestf "checker mismatch: %A vs %A" a b
          }

          test "PR 4 curve, contour, Contour, and ContourBlend parse -> PrettyPrint -> re-parse round-trip + Mutate NotApplicable" {
              let src =
                  """
let peak = 0.75;
curve taper_c = [(0, 1), (0.5, peak), (1, 0),];
contour bark = closed [(0.5, 0), (0, 0.5), (-0.5, 0), (0, -0.5),];
contour square = closed [(0.45, 0.45), (-0.45, 0.45), (-0.45, -0.45), (0.45, -0.45)];
contour blade = open [(-0.5, 0), (0, 0.2), (0.5, 0)];

settings {
  derivations = 1;
}

axiom: A;

A -> Contour(bark) StartGC !(taper_c(0)) F(1) ContourBlend(bark, square, 0.5) !(taper_c(0.5)) F(1) Contour(square) !(taper_c(1)) F(1) EndGC [ +(30) Contour(blade) StartGC F(1) EndGC ];
"""

              match Parser.parse src with
              | Error ds -> failtestf "parse failed: %A" ds
              | Ok ast1 ->
                  Expect.isTrue (Types.hasV1Features ast1) "hasV1Features detects curve/contour"

                  match Mutate.mutateAst Types.MutationOp.AlphaRename 0L [] ast1 with
                  | Types.NotApplicable _ -> ()
                  | other -> failtestf "expected NotApplicable on P1 curve/contour AST, got %A" other

                  match PrettyPrint.formatFile ast1 with
                  | Error err -> failtestf "formatFile failed: %s" err
                  | Ok formatted ->
                      Expect.isFalse (formatted.Contains "\r") "LF only"

                      match Parser.parse formatted with
                      | Error ds -> failtestf "re-parse failed:\n%s\nerrors: %A" formatted ds
                      | Ok ast2 ->
                          Expect.equal (normFile ast2) (normFile ast1) "AST round-trip modulo Pos"

                          match PrettyPrint.formatFile ast2 with
                          | Error err -> failtestf "second format failed: %s" err
                          | Ok formatted2 -> Expect.equal formatted2 formatted "canonical idempotence"

                          match Checker.check ast1, Checker.check ast2 with
                          | Ok(m1, _), Ok(m2, _) ->
                              match Pipeline.run m1, Pipeline.run m2 with
                              | Ok r1, Ok r2 ->
                                  Expect.equal (Model.formatLString m2 r2.Derived) (Model.formatLString m1 r1.Derived) "derived matches"
                                  Expect.equal r2.Geometry r1.Geometry "geometry matches bit-for-bit"
                              | a, b -> failtestf "pipeline mismatch: %A vs %A" a b
                          | a, b -> failtestf "checker mismatch: %A vs %A" a b
          }

          test "PR 5 group, <</>>, for_children, and schedule (incl. repeat k and RecordLit in NoRecExpr) parse -> PrettyPrint -> re-parse round-trip + Mutate NotApplicable" {
              let src =
                  """
settings {
  derivations = 2;
}

record Seg {
  len: float;
  area: float;
}

module I(Seg);

let k = 2;

schedule {
  init {
    run setup;
  }
  repeat derivations {
    run grow;
    repeat k {
      run pipe;
    }
    repeat (Seg { len = 1; area = 0; }).len {
      run vigor;
    }
  }
  finalize {
    run fin;
  }
}

axiom: I(Seg { len = 1; area = 1; });

group setup forward {
  I(s) -> I(s) [ I(s) ] I(s);
}

group grow {
  ignore: + -;
  I(s) -> I(s with { len = s.len + 0.5; });
}

group pipe backward {
  consider: I;
  I(s) >> [ I(_) ] I(_) -> do {
    let mut sum = 0;
    for_children {
      I(c) => {
        sum += c.area;
      }
      * => { }
    }
    produce I(s with { area = if sum > 0 { sum } else { s.area }; });
  }
}

group vigor forward {
  I(p) << I(s) -> I(s with { len = (s.len + p.len) * 0.5; });
}

group fin backward {
  I(s) -> I(s with { area = s.area + 1; });
}

I(s) as do {
  produce !(s.area * 0.1) F(s.len);
}
"""

              match Parser.parse src with
              | Error ds -> failtestf "parse failed: %A" ds
              | Ok ast1 ->
                  Expect.isTrue (Types.hasV1Features ast1) "hasV1Features detects group/schedule/FIT"

                  match Mutate.mutateAst Types.MutationOp.AlphaRename 0L [] ast1 with
                  | Types.NotApplicable _ -> ()
                  | other -> failtestf "expected NotApplicable on P1 FIT/schedule AST, got %A" other

                  match PrettyPrint.formatFile ast1 with
                  | Error err -> failtestf "formatFile failed: %s" err
                  | Ok formatted ->
                      Expect.isFalse (formatted.Contains "\r") "LF only"
                      Expect.stringContains formatted "repeat (Seg { len = 1; area = 0; }).len {" "RecordLit parenthesized in NoRecExpr"
                      Expect.stringContains formatted "I(p) << I(s)" "new left context formatted"
                      Expect.stringContains formatted "I(s) >> [ I(_) ] I(_)" "new right context formatted"
                      Expect.stringContains formatted "for_children {" "for_children formatted"

                      match Parser.parse formatted with
                      | Error ds -> failtestf "re-parse failed:\n%s\nerrors: %A" formatted ds
                      | Ok ast2 ->
                          Expect.equal (normFile ast2) (normFile ast1) "AST round-trip modulo Pos"

                          match PrettyPrint.formatFile ast2 with
                          | Error err -> failtestf "second format failed: %s" err
                          | Ok formatted2 -> Expect.equal formatted2 formatted "canonical idempotence"

                          match Checker.check ast1, Checker.check ast2 with
                          | Ok(m1, _), Ok(m2, _) ->
                              match Pipeline.run m1, Pipeline.run m2 with
                              | Ok r1, Ok r2 ->
                                  Expect.equal (Model.formatLString m2 r2.Derived) (Model.formatLString m1 r1.Derived) "derived matches"
                                  Expect.equal (Model.formatLString m2 r2.Drawing) (Model.formatLString m1 r1.Drawing) "drawing matches"
                                  Expect.equal r2.Geometry r1.Geometry "geometry matches bit-for-bit"
                              | a, b -> failtestf "pipeline mismatch: %A vs %A" a b
                          | a, b -> failtestf "checker mismatch: %A vs %A" a b
          } ]
