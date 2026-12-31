/// The checked model: names resolved, constants folded, settings evaluated.
/// Everything downstream of the checker works on this, never on the AST.
module RubberPlant.Model

open RubberPlant.Ast
open RubberPlant.Builtins
open RubberPlant.LString
open RubberPlant.Geometry
open RubberPlant.Spline

type RType =
    | TFloat
    | TVec3
    | TRecord of recordId: int

type RecordFieldInfo =
    { Name: string
      Type: RType
      SlotOffset: int
      SlotCount: int }

type RecordSchema =
    { Id: int
      Name: string
      Fields: RecordFieldInfo[]
      FieldsByName: Map<string, RecordFieldInfo>
      SlotCount: int }

type ModuleParamSchema =
    { Type: RType
      SlotOffset: int
      SlotCount: int }

type ModuleSchema =
    { Name: string
      Params: ModuleParamSchema[]
      FlatArity: int }

type Vec3BinOp =
    | VAdd
    | VSub

/// Compiled scalar (`float`) or composite (`Vec3`/`record`) expression.
/// Scalar expressions run on the unboxed `evalFloat` fast path; composite
/// expressions write directly into a destination slice via `evalInto`.
type CExpr =
    | CNum of float
    /// Folded prelude `Vec3` or `record` constant (O(1) slice copy).
    | CConst of float[]
    | CParam of slot: int
    | CSlice of slotOffset: int * slotCount: int
    | CFieldOf of target: CExpr * targetWidth: int * fieldOffset: int * fieldWidth: int
    | CVec3 of x: CExpr * y: CExpr * z: CExpr
    | CVec3Bin of Vec3BinOp * CExpr * CExpr
    /// Preserves source operand evaluation order (`k * v` vs `v * k`) for `rand()` and errors.
    | CVec3Scale of scalarFirst: bool * scalar: CExpr * vec: CExpr
    | CVec3Div of CExpr * CExpr
    | CVec3Neg of CExpr
    | CVec3Dot of CExpr * CExpr
    | CVec3Cross of CExpr * CExpr
    | CVec3Length of CExpr
    | CVec3Normalize of CExpr
    | CVec3RotateAxis of v: CExpr * axis: CExpr * deg: CExpr
    | CVec3Lerp of a: CExpr * b: CExpr * t: CExpr
    | CRecordLit of slotCount: int * inits: (int * int * CExpr)[]
    | CRecordWith of baseExpr: CExpr * slotCount: int * updates: (int * int * CExpr)[]
    | CCurveCall of curveIdx: int * arg: CExpr
    | CRand of lo: CExpr * hi: CExpr
    | CRandn of mu: CExpr * sigma: CExpr
    | CIfExpr of branches: (CExpr * CExpr)[] * elseBranch: CExpr * slotCount: int
    | CCall of Builtin * CExpr[]
    | CUserCall of fnIndex: int * argWidths: int[] * args: CExpr[]
    | CNeg of CExpr
    | CNot of CExpr
    | CBin of BinOp * CExpr * CExpr

type CPattern =
    | Bind of slotOffset: int * slotCount: int
    | Literal of float
    | Skip of slotCount: int

type CFormal =
    { Name: string
      /// Logical parameter count from source (used by `Stats.RuleFiring.Arity`).
      LogicalArity: int
      /// Flattened float count matching `Mod(name, args)` at runtime.
      FlatArity: int
      Params: CPattern[] }

type CLeft =
    | CLModule of CFormal
    | CLAny

type CRight =
    | CRModule of CFormal
    | CRAny
    | CRBranch of CRight list

/// A successor: a flat template whose module arguments are expressions.
type CSym =
    | TPush
    | TPop
    | TCut
    | TMod of name: string * args: CExpr[]

type Successor = CSym[]

type CWeightBranch =
    { Guard: CExpr option
      Weight: CExpr
      Successor: Successor }

type CStmt =
    | CSLocalInit of slotOffset: int * slotCount: int * expr: CExpr
    | CSAssign of slotOffset: int * slotCount: int * op: AssignOp * expr: CExpr
    | CSIf of branches: (CExpr * CStmt[])[] * elseBranch: CStmt[] option
    | CSFor of varSlot: int * startExpr: CExpr * endExpr: CExpr * body: CStmt[]
    | CSForChildren of arms: CChildArm[]
    | CSProduce of Successor
    | CSProduceBranch of CStmt[]
    | CSReturn of expr: CExpr
    | CSBreak
    | CSContinue

and CChildArm =
    { Formal: CFormal option
      Body: CStmt[] }

type Body =
    | Simple of Successor
    | Block of CStmt[]
    | Guarded of (CExpr * Successor) list * elseBranch: Successor option
    | Weighted of CWeightBranch list * elseBranch: Successor option

/// A compiled pure user-defined prelude helper (`BP.3.5` + `v1.0-P1`).
type CFn =
    { Name: string
      ParamTypes: RType[]
      ParamFlatSlots: int
      ReturnType: RType
      ReturnSlots: int
      FrameSlots: int
      Body: Choice<CExpr, CStmt[]>
      Pos: Pos }

    member f.Arity = f.ParamTypes.Length

type CRule =
    { Left: CLeft list
      LeftKind: ContextKind
      Pred: CFormal
      Right: CRight list
      RightKind: ContextKind
      /// Total flat float slots in this rule's frame (head bindings + locals).
      FrameSlots: int
      Body: Body
      Pos: Pos }

    member r.HasContext = not r.Left.IsEmpty || not r.Right.IsEmpty

type CGroup =
    { Name: string
      Dir: GroupDir
      Context: ContextFilter
      Rules: CRule list
      /// Global 0-based index offset into `RuleFirings` for deterministic telemetry.
      RuleIndexOffset: int
      Pos: Pos }

and ContextFilter =
    /// `ignore:`: every module except these (no list: every module).
    | IgnoreList of Set<string>
    /// `consider:` (v0.2): only these modules. The cut `%` can't be listed, so
    /// it is skipped.
    | ConsiderList of Set<string>

type CScheduleStep =
    | SRun of groupIndex: int
    | SRepeat of count: int * body: CScheduleStep[]

type CSchedule =
    { Init: CScheduleStep[]
      RepeatDerivations: CScheduleStep[]
      Finalize: CScheduleStep[] }

type IncludeDecl =
    { Name: string
      Path: string
      Pos: Pos }

type CTimedRule =
    { Name: string
      TerminalAge: float
      Successor: LString
      Pos: Pos }

type Settings =
    { Derivations: int
      Angle: float
      Step: float
      Width: float
      Taper: float
      /// Direction of the tropism vector T, as written (§4.7):
      /// finite and non-zero; the turtle normalizes it.
      Tropism: Vec3
      /// Elasticity e; 0 disables tropism.
      Elasticity: float
      /// v0.3: None unless timed model or `time = ...` set.
      Time: float option
      /// v0.3: None means "auto".
      WidthScale: float option
      /// Not a file setting: a run parameter supplied by the host (§4.7).
      Seed: int64 }

/// Seeds are integers that a float represents exactly: |seed| <= 2^53 - 1.
let maxSeed = 9007199254740991.0

let defaultSettings =
    { Derivations = 0
      Angle = 90.0
      Step = 1.0
      Width = 1.0
      Taper = 30.0
      Tropism = Vec3.create 0.0 -1.0 0.0
      Elasticity = 0.0
      Time = None
      WidthScale = None
      Seed = 0L }

module ContextFilter =
    let none = IgnoreList Set.empty

    /// True if context matching skips the module `name`.
    let skipsModule (f: ContextFilter) (name: string) =
        match f with
        | IgnoreList names -> names.Contains name
        | ConsiderList names -> not (names.Contains name)

    /// True if context matching skips the cut `%`: it can't be listed.
    let skipsCut (f: ContextFilter) =
        match f with
        | IgnoreList _ -> false
        | ConsiderList _ -> true

/// Predefined turtle module names and symbols (§5.2).
/// These pass through untimed in timed DOL-systems and cannot be `at` predecessors.
let turtleModuleNames =
    set
        [ "F"
          "f"
          "G"
          "."
          "$"
          "+"
          "-"
          "&"
          "^"
          "\\"
          "/"
          "|"
          "{"
          "}"
          "!"
          "'"
          "~"
          "Contour"
          "ContourBlend" ]

/// Environmentally-sensitive turtle query module names (BP.3.5).
/// Kept distinct from `turtleModuleNames` so timed DOL-systems cannot
/// pass `?P`/`?H` through untimed.
let queryModuleNames = set [ "?P"; "?H" ]

type Model =
    { Settings: Settings
      Records: RecordSchema[]
      ModuleSchemas: Map<string, ModuleSchema>
      Curves: CurveDef[]
      Contours: CustomContourData[]
      Functions: CFn[]
      HasQueries: bool
      Includes: IncludeDecl list
      Surfaces: Map<string, BezierSurface>
      Context: ContextFilter
      Axiom: LString
      Productions: CRule list
      TimedProductions: CTimedRule list
      Interpretations: CRule list
      Groups: CGroup[]
      Schedule: CSchedule option }

module Model =
    let isTimed (m: Model) =
        m.Settings.Time.IsSome || not m.TimedProductions.IsEmpty

    let private tryContourIndex (contours: CustomContourData[]) (v: float) =
        if System.Double.IsFinite v && System.Math.Floor v = v && v >= 0.0 && v < float contours.Length then
            Some(int v)
        else
            None

    /// Formats an L-string using `model`'s declared `module`/`record` schemas and
    /// custom `contour` names so `rubberplant derive` output round-trips as `axiom:`.
    /// Untyped `v0.3` modules format identically to `LString.format`.
    let formatLString (model: Model) (s: LString) : string =
        let rec formatValue (ty: RType) (args: float[]) (offset: int) : string =
            match ty with
            | TFloat -> formatNumber args[offset]
            | TVec3 ->
                $"vec3(%s{formatNumber args[offset]},%s{formatNumber args[offset + 1]},%s{formatNumber args[offset + 2]})"
            | TRecord rid ->
                let schema = model.Records[rid]

                let fields =
                    schema.Fields
                    |> Array.map (fun f -> $"%s{f.Name} = %s{formatValue f.Type args (offset + f.SlotOffset)};")
                    |> String.concat " "

                $"%s{schema.Name} {{ %s{fields} }}"

        let formatMod (name: string) (args: float[]) : string option =
            if name = "Contour" && args.Length = 1 && model.Contours.Length > 0 then
                match tryContourIndex model.Contours args[0] with
                | Some id -> Some model.Contours[id].Name
                | None -> Some(formatNumber args[0])
            elif name = "ContourBlend" && args.Length = 3 && model.Contours.Length > 0 then
                match tryContourIndex model.Contours args[0], tryContourIndex model.Contours args[1] with
                | Some id1, Some id2 ->
                    Some $"%s{model.Contours[id1].Name},%s{model.Contours[id2].Name},%s{formatNumber args[2]}"
                | _ -> Some(args |> Array.map formatNumber |> String.concat ",")
            else
                match model.ModuleSchemas.TryFind name with
                | Some schema when schema.FlatArity = args.Length ->
                    Some(
                        schema.Params
                        |> Array.map (fun p -> formatValue p.Type args p.SlotOffset)
                        |> String.concat ","
                    )
                | _ when args.Length = 0 -> None
                | _ -> Some(args |> Array.map formatNumber |> String.concat ",")

        LString.formatWith formatMod s

/// Formats an L-string using `model`'s declared `module`/`record` schemas and
/// custom `contour` names (alias of `Model.Model.formatLString`).
let formatLString (model: Model) (s: LString) : string = Model.formatLString model s

/// Execution budgets guarding against runaway derivation or geometry (core-hardening.md §2).
/// Budgets never alter the output of a model that stays within them.
type Limits =
    { /// Maximum number of symbols (`Sym`) in an L-string (axiom, derivation, interpretation).
      MaxModules: int option
      /// Maximum number of primitives emitted by the turtle.
      MaxPrimitives: int option
      /// Maximum number of scheduled `run` passes (`v1.0-P1` §7.4).
      MaxPasses: int option }

module Limits =
    let defaults =
        { MaxModules = Some 1_000_000
          MaxPrimitives = Some 250_000
          MaxPasses = Some 10_000 }

    let unlimited =
        { MaxModules = None
          MaxPrimitives = None
          MaxPasses = None }
