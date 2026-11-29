/// The checked model: names resolved, constants folded, settings evaluated.
/// Everything downstream of the checker works on this, never on the AST.
module RubberPlant.Model

open RubberPlant.Ast
open RubberPlant.Builtins
open RubberPlant.LString
open RubberPlant.Geometry

/// A resolved expression. Formal parameters are slots into the rule's
/// or `fn`'s binding array; defines are folded to numbers.
type CExpr =
    | CNum of float
    | CParam of slot: int
    | CCall of Builtin * CExpr[]
    | CUserCall of fnIndex: int * args: CExpr[]
    | CNeg of CExpr
    | CNot of CExpr
    | CBin of BinOp * CExpr * CExpr

/// A compiled pure user-defined prelude helper (BP.3.5).
/// Parameter slots `0 .. Arity - 1` index the call's argument array;
/// earlier `let` constants are already folded to `CNum`, and earlier `fn`
/// calls reference strictly smaller indices in `Model.Functions`.
type CFn =
    { Name: string
      Arity: int
      Body: CExpr
      Pos: Pos }

type CPattern =
    | Bind of slot: int
    | Literal of float
    | Skip

type CFormal = { Name: string; Params: CPattern[] }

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

type Body =
    | Simple of Successor
    | Guarded of (CExpr * Successor) list * elseBranch: Successor option
    | Weighted of CWeightBranch list * elseBranch: Successor option

type CRule =
    { Left: CLeft list
      Pred: CFormal
      Right: CRight list
      /// Number of parameter slots bound by the head.
      Slots: int
      Body: Body
      Pos: Pos }

    member r.HasContext = not r.Left.IsEmpty || not r.Right.IsEmpty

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

/// Which modules exist during context matching (§4.5). Brackets always do.
type ContextFilter =
    /// `ignore:`: every module except these (no list: every module).
    | IgnoreList of Set<string>
    /// `consider:` (v0.2): only these modules. The cut `%` can't be listed, so
    /// it is skipped.
    | ConsiderList of Set<string>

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
    set [ "F"; "f"; "G"; "."; "$"; "+"; "-"; "&"; "^"; "\\"; "/"; "|"; "{"; "}"; "!"; "'"; "~" ]

/// Environmentally-sensitive turtle query module names (BP.3.5).
/// Kept distinct from `turtleModuleNames` so timed DOL-systems cannot
/// pass `?P`/`?H` through untimed.
let queryModuleNames = set [ "?P"; "?H" ]

type Model =
    { Settings: Settings
      Functions: CFn[]
      HasQueries: bool
      Includes: IncludeDecl list
      Surfaces: Map<string, BezierSurface>
      Context: ContextFilter
      Axiom: LString
      Productions: CRule list
      TimedProductions: CTimedRule list
      Interpretations: CRule list }

module Model =
    let isTimed (m: Model) =
        m.Settings.Time.IsSome || not m.TimedProductions.IsEmpty

/// Execution budgets guarding against runaway derivation or geometry (core-hardening.md §2).
/// Budgets never alter the output of a model that stays within them.
type Limits =
    { /// Maximum number of symbols (`Sym`) in an L-string (axiom, derivation, interpretation).
      MaxModules: int option
      /// Maximum number of primitives emitted by the turtle.
      MaxPrimitives: int option }

module Limits =
    let defaults =
        { MaxModules = Some 1_000_000
          MaxPrimitives = Some 250_000 }

    let unlimited =
        { MaxModules = None
          MaxPrimitives = None }
