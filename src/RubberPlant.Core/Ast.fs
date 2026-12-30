/// Syntax tree, mirroring the grammar of `docs/language.md`, Appendix A.2.
module RubberPlant.Ast

type BinOp =
    | Or
    | And
    | Lt
    | Le
    | Gt
    | Ge
    | Eq
    | Ne
    | Add
    | Sub
    | Mul
    | Div
    | Mod
    | Pow

type Expr =
    | Num of float
    | Ident of name: string * pos: Pos
    | Call of name: string * args: Expr list * pos: Pos
    | FieldAccess of target: Expr * field: string * fieldPos: Pos
    | RecordLit of typeName: string * typePos: Pos * fields: (string * Pos * Expr) list * pos: Pos
    | RecordWith of target: Expr * fields: (string * Pos * Expr) list * pos: Pos
    | IfExpr of branches: (Expr * Expr * Pos) list * elseBranch: Expr * pos: Pos
    | Neg of Expr
    | Not of Expr
    | Binary of BinOp * Expr * Expr

// Module strings ----------------------------------------------------------

type ActualModule =
    { Name: string
      Args: Expr list
      Pos: Pos }

/// `ActualElem = ActualModule | "[" ActualString "]" | "%"`: brackets are
/// structural, so a successor is a tree and is always balanced. The cut `%`
/// (v0.2) is structural too; the parser keeps it out of `as` successors.
type ActualElem =
    | Module of ActualModule
    | Branch of ActualElem list
    | Cut

/// A module string. The empty list is `empty` (v0.2).
type ActualString = ActualElem list

type Pattern =
    | PVar of name: string * pos: Pos
    | PNum of float
    | PWild

type FormalModule =
    { Name: string
      Params: Pattern list
      Pos: Pos }

/// A left context is a path toward the root: no brackets.
type LeftElem =
    | LModule of FormalModule
    | LAny

type RightElem =
    | RModule of FormalModule
    | RAny
    | RBranch of RightElem list

type TypeRef =
    | TyFloat
    | TyVec3
    | TyNamed of name: string * pos: Pos

type RecordFieldDecl =
    { Name: string
      NamePos: Pos
      Type: TypeRef
      Pos: Pos }

type RecordDecl =
    { Name: string
      NamePos: Pos
      Fields: RecordFieldDecl list
      Pos: Pos }

type ModuleDecl =
    { Name: string
      NamePos: Pos
      ParamTypes: TypeRef list
      Pos: Pos }

type CurveDecl =
    { Name: string
      NamePos: Pos
      Knots: (Expr * Expr * Pos) list
      Pos: Pos }

type ContourDecl =
    { Name: string
      NamePos: Pos
      Closed: bool
      Points: (Expr * Expr * Pos) list
      Pos: Pos }

type GroupDir =
    | Forward
    | Backward

type ContextKind =
    | OldContext
    | NewContext

type Head =
    { Left: LeftElem list
      LeftKind: ContextKind
      Pred: FormalModule
      Right: RightElem list
      RightKind: ContextKind }

// Scripting statements (`v1.0-P1`) ----------------------------------------

type AssignOp =
    | Assign
    | AddAssign
    | SubAssign
    | MulAssign
    | DivAssign

type LValue =
    { Root: string
      RootPos: Pos
      Fields: (string * Pos) list }

type ChildPattern =
    | ChildModule of FormalModule
    | ChildAny of pos: Pos

type ChildArm =
    { Pattern: ChildPattern
      Body: Stmt list
      Pos: Pos }

and Stmt =
    | LocalLet of isMut: bool * name: string * namePos: Pos * value: Expr * pos: Pos
    | AssignStmt of target: LValue * op: AssignOp * value: Expr * pos: Pos
    | IfStmt of branches: (Expr * Stmt list * Pos) list * elseBranch: Stmt list option * pos: Pos
    | ForStmt of varName: string * varPos: Pos * startExpr: Expr * endExpr: Expr * body: Stmt list * pos: Pos
    | ForChildrenStmt of arms: ChildArm list * pos: Pos
    | ProduceStmt of elems: ActualString * pos: Pos
    | ProduceBranchStmt of body: Stmt list * pos: Pos
    | ReturnStmt of value: Expr * pos: Pos
    | BreakStmt of pos: Pos
    | ContinueStmt of pos: Pos

// Rules -------------------------------------------------------------------

type GuardBranch = { Guard: Expr; Successor: ActualString }

type WeightBranch =
    { Guard: Expr option
      Weight: Expr
      Successor: ActualString }

type ProdBody =
    /// `Head -> succ`
    | ProdSimple of ActualString
    /// `Head -> do { ... }` (`v1.0-P1`)
    | ProdBlock of Stmt list
    /// `Head : when … -> … [else -> …]`
    | ProdGuarded of GuardBranch list * elseBranch: ActualString option
    /// `Head : [when …] weight … -> … [else -> …]`. The parser only allows an
    /// `else` when every branch is guarded.
    | ProdWeighted of WeightBranch list * elseBranch: ActualString option

type InterpBody =
    /// `Head as succ`
    | InterpSimple of ActualString
    /// `Head as do { ... }` (`v1.0-P1`)
    | InterpBlock of Stmt list
    /// `Head : when … as … [else as …]`
    | InterpGuarded of GuardBranch list * elseBranch: ActualString option

type Rule =
    | Production of Head * ProdBody * pos: Pos
    | Interpretation of Head * InterpBody * pos: Pos

/// `ModuleName "at" Expr "->" ActualString` (v0.3, ABOP Ch 6 timed DOL-systems).
type TimedProduction =
    { Name: string
      NamePos: Pos
      TerminalAge: Expr
      Successor: ActualString
      Pos: Pos }

// Groups and schedule (`v1.0-P1`) -----------------------------------------

type ScheduleStmt =
    | RunGroup of name: string * pos: Pos
    | RepeatBlock of count: Expr * body: ScheduleStmt list * pos: Pos

type ScheduleDecl =
    { Init: ScheduleStmt list option
      RepeatDerivations: ScheduleStmt list
      Finalize: ScheduleStmt list option
      Pos: Pos }

type GroupFilter =
    | GroupIgnore of (string * Pos) list * Pos
    | GroupConsider of (string * Pos) list * Pos

type GroupDecl =
    { Name: string
      NamePos: Pos
      Dir: GroupDir
      Filter: GroupFilter option
      Rules: Rule list
      Pos: Pos }

// Prelude and file --------------------------------------------------------

/// Settings whose value is a single expression.
type ScalarKey =
    | Derivations
    | Angle
    | Step
    | Width
    | Taper
    | Elasticity
    /// v0.3: finite >= 0
    | Time
    /// v0.3: finite > 0
    | WidthScale

/// Settings whose value is a vector `(x, y, z)` (v0.2) or `Vec3` expression (`v1.0-P1`).
type VectorKey = Tropism

type SettingKey =
    | ScalarKey of ScalarKey
    | VectorKey of VectorKey

/// One entry of a `settings` block, at the key's position. The grammar
/// decides the shape of the value from the key (§3.2).
type SettingEntry =
    | ScalarEntry of ScalarKey * Expr * pos: Pos
    | VectorEntry of VectorKey * x: Expr * y: Expr * z: Expr * pos: Pos
    | VectorExprEntry of VectorKey * Expr * pos: Pos

type FnParam =
    { Name: string
      NamePos: Pos
      /// `None` defaults to `TyFloat` (`v0.3` compatible).
      Type: TypeRef option }

type FnBody =
    | FnExprBody of Expr
    | FnBlockBody of Stmt list

/// Pure, non-recursive prelude helper: `fn name(p1, p2) = expr;` or `fn name(...) { ... }`.
type FnDecl =
    { Name: string
      NamePos: Pos
      Params: FnParam list
      Body: FnBody
      Pos: Pos }

type Item =
    | Settings of SettingEntry list * pos: Pos
    | Let of name: string * Expr * pos: Pos
    /// `fn name(p1, …) = expr;` or `fn name(…) { … }`
    | Fn of FnDecl
    | Record of RecordDecl
    | ModuleDeclItem of ModuleDecl
    | Curve of CurveDecl
    | Contour of ContourDecl
    | Schedule of ScheduleDecl
    /// `include Name = "path.s";` (v0.3)
    | Include of name: string * namePos: Pos * path: string * pos: Pos
    | Ignore of (string * Pos) list * pos: Pos
    /// `consider:` (v0.2)
    | Consider of (string * Pos) list * pos: Pos
    | Axiom of ActualString * pos: Pos
    | Group of GroupDecl
    | RuleItem of Rule
    /// Timed `at` production (v0.3)
    | TimedRuleItem of TimedProduction

type File = Item list

module SettingKey =
    let name =
        function
        | ScalarKey Derivations -> "derivations"
        | ScalarKey Angle -> "angle"
        | ScalarKey Step -> "step"
        | ScalarKey Width -> "width"
        | ScalarKey Taper -> "taper"
        | ScalarKey Elasticity -> "elasticity"
        | ScalarKey Time -> "time"
        | ScalarKey WidthScale -> "width_scale"
        | VectorKey Tropism -> "tropism"

    let all =
        [ ScalarKey Derivations
          ScalarKey Angle
          ScalarKey Step
          ScalarKey Width
          ScalarKey Taper
          VectorKey Tropism
          ScalarKey Elasticity
          ScalarKey Time
          ScalarKey WidthScale ]

    let tryParse (s: string) = all |> List.tryFind (fun k -> name k = s)

module SettingEntry =
    let key =
        function
        | ScalarEntry(k, _, _) -> ScalarKey k
        | VectorEntry(k, _, _, _, _)
        | VectorExprEntry(k, _, _) -> VectorKey k

    let pos =
        function
        | ScalarEntry(_, _, p)
        | VectorEntry(_, _, _, _, p)
        | VectorExprEntry(_, _, p) -> p

module Rule =
    let head =
        function
        | Production(h, _, _)
        | Interpretation(h, _, _) -> h

    let pos =
        function
        | Production(_, _, p)
        | Interpretation(_, _, p) -> p
