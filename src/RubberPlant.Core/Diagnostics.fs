namespace RubberPlant

/// A 1-based source position.
[<Struct>]
type Pos = { Line: int; Column: int }

[<RequireQualifiedAccess>]
type Severity =
    | Error
    | Warning

/// A compiler-style message: `file.rp(12,5): error RP0012: message`.
type Diagnostic =
    { Severity: Severity
      Code: string
      Message: string
      Pos: Pos option }

/// Stable diagnostic codes. Tests match on codes, not on message text.
module Codes =
    // Syntax (parser)
    [<Literal>]
    let Syntax = "RP0001"

    [<Literal>]
    let MissingSemicolon = "RP0002"

    [<Literal>]
    let UnterminatedComment = "RP0003"

    [<Literal>]
    let ReservedChar = "RP0004"

    [<Literal>]
    let UseCOperator = "RP0005"

    // RP0006-RP0008 retired (directives).

    [<Literal>]
    let ElseAfterUnguardedWeight = "RP0009"

    [<Literal>]
    let MixedBranches = "RP0010"

    [<Literal>]
    let NumberInModuleMode = "RP0011"

    [<Literal>]
    let BracketNotAllowed = "RP0012"

    [<Literal>]
    let ReservedName = "RP0013"

    [<Literal>]
    let UnknownSetting = "RP0014"

    /// `:` where `=` is needed, or the reverse.
    [<Literal>]
    let WrongSeparator = "RP0015"

    [<Literal>]
    let MissingBrace = "RP0016"

    [<Literal>]
    let EmptyIgnore = "RP0017"

    /// A keyword where it has no meaning, e.g. `let` inside a successor.
    [<Literal>]
    let MisplacedKeyword = "RP0018"

    /// A missing module string (`S -> ;`: write `empty`), or `empty` that
    /// isn't the whole string.
    [<Literal>]
    let EmptyString = "RP0019"

    /// The cut `%` where the grammar doesn't allow it, or with parameters.
    [<Literal>]
    let CutNotAllowed = "RP0020"

    /// A vector where a setting takes a single value, or the reverse.
    [<Literal>]
    let SettingShape = "RP0021"

    [<Literal>]
    let EmptyConsider = "RP0022"

    /// Unterminated, empty, or multiline/NUL string literal in `include` (v0.3).
    [<Literal>]
    let InvalidStringLiteral = "RP0023"

    /// Malformed `at` production (v0.3).
    [<Literal>]
    let InvalidTimedRule = "RP0024"

    /// Bare `?` or unknown `?X` query module in module mode (BP.3.5).
    [<Literal>]
    let InvalidQuery = "RP0025"

    /// Malformed `fn` declaration (BP.3.5).
    [<Literal>]
    let InvalidFn = "RP0026"

    /// Malformed `record` declaration, record literal, or `with` update (v1.0-P1).
    [<Literal>]
    let InvalidRecord = "RP0027"

    /// Malformed `curve` or `contour` declaration (v1.0-P1).
    [<Literal>]
    let InvalidCurveOrContour = "RP0028"

    /// Malformed `{ ... }` scripting block or statement (v1.0-P1).
    [<Literal>]
    let InvalidBlock = "RP0029"

    /// Malformed `group` or `schedule` declaration (v1.0-P1).
    [<Literal>]
    let InvalidGroupOrSchedule = "RP0030"

    /// Malformed `module Name(Type, ...);` declaration (v1.0-P1).
    [<Literal>]
    let InvalidModuleDecl = "RP0031"

    /// Malformed `for_children { ... }` statement (v1.0-P1).
    [<Literal>]
    let InvalidForChildren = "RP0032"

    // Static checks (checker)
    [<Literal>]
    let NamespaceClash = "RP0101"

    [<Literal>]
    let DuplicateParameter = "RP0102"

    [<Literal>]
    let UnknownName = "RP0103"

    [<Literal>]
    let LetUsedBeforeDefinition = "RP0104"

    [<Literal>]
    let DuplicateLet = "RP0105"

    [<Literal>]
    let UnknownFunction = "RP0106"

    [<Literal>]
    let WrongArity = "RP0107"

    [<Literal>]
    let DuplicateSetting = "RP0108"

    [<Literal>]
    let DuplicateAxiom = "RP0109"

    [<Literal>]
    let MissingAxiom = "RP0110"

    [<Literal>]
    let NotAValue = "RP0111"

    [<Literal>]
    let InvalidSetting = "RP0112"

    [<Literal>]
    let DeclarationAfterRules = "RP0113"

    [<Literal>]
    let DuplicateSettings = "RP0114"

    [<Literal>]
    let DuplicateIgnore = "RP0115"

    [<Literal>]
    let IgnoreAndConsider = "RP0116"

    [<Literal>]
    let DuplicateConsider = "RP0117"

    [<Literal>]
    let DuplicateInclude = "RP0118"

    [<Literal>]
    let InvalidIncludeName = "RP0119"

    [<Literal>]
    let MixedTimedAndDiscrete = "RP0120"

    [<Literal>]
    let DuplicateTimedRule = "RP0121"

    [<Literal>]
    let InvalidTimedAge = "RP0122"

    [<Literal>]
    let InvalidTimedModule = "RP0123"

    [<Literal>]
    let DuplicateFn = "RP0124"

    [<Literal>]
    let InvalidQueryArity = "RP0125"

    [<Literal>]
    let QueryNotAllowed = "RP0126"

    [<Literal>]
    let FnUsedBeforeDefinition = "RP0127"

    [<Literal>]
    let TypeMismatch = "RP0128"

    [<Literal>]
    let UnknownType = "RP0129"

    [<Literal>]
    let UnknownField = "RP0130"

    [<Literal>]
    let DuplicateDeclaration = "RP0131"

    [<Literal>]
    let FlatSlotLimitExceeded = "RP0132"

    [<Literal>]
    let InvalidCurve = "RP0133"

    [<Literal>]
    let InvalidContour = "RP0134"

    [<Literal>]
    let RandNotAllowed = "RP0135"

    [<Literal>]
    let InvalidContextDirection = "RP0136"

    [<Literal>]
    let InvalidSchedule = "RP0137"

    [<Literal>]
    let UndeclaredTypedModule = "RP0138"

    [<Literal>]
    let UsedBeforeDefinition = "RP0139"

    [<Literal>]
    let LocalShadowing = "RP0140"

    [<Literal>]
    let ImmutableAssignment = "RP0141"

    [<Literal>]
    let InvalidControlFlow = "RP0142"

    // Evaluation (derivation, interpretation)
    [<Literal>]
    let DivisionByZero = "RP0201"

    [<Literal>]
    let NotANumber = "RP0202"

    [<Literal>]
    let InvalidWeight = "RP0203"

    [<Literal>]
    let NoPositiveWeight = "RP0204"

    [<Literal>]
    let InvalidGeometry = "RP0205"

    [<Literal>]
    let ModuleLimitExceeded = "RP0206"

    [<Literal>]
    let PrimitiveLimitExceeded = "RP0207"

    [<Literal>]
    let SurfaceLoadError = "RP0208"

    [<Literal>]
    let DomainError = "RP0209"

    [<Literal>]
    let EvalLimitExceeded = "RP0210"

    // Warnings
    [<Literal>]
    let UnreachableRule = "RP0301"

    [<Literal>]
    let ExtraTurtleParameters = "RP0302"

    [<Literal>]
    let UnbalancedPolygon = "RP0303"

    /// `.` with no open polygon.
    [<Literal>]
    let VertexOutsidePolygon = "RP0304"

    [<Literal>]
    let UnbalancedGC = "RP0305"

    [<Literal>]
    let UndeclaredSurface = "RP0306"

    [<Literal>]
    let InvalidSurfaceNeighbor = "RP0307"

    [<Literal>]
    let UnusedGroup = "RP0308"

    [<Literal>]
    let EmptyProductionBlock = "RP0309"

module Diagnostic =
    let error code pos message =
        { Severity = Severity.Error
          Code = code
          Message = message
          Pos = pos }

    let warning code pos message =
        { Severity = Severity.Warning
          Code = code
          Message = message
          Pos = pos }

    /// Formats a diagnostic in the compiler style understood by editors and CI.
    let format (file: string) (d: Diagnostic) =
        let sev =
            match d.Severity with
            | Severity.Error -> "error"
            | Severity.Warning -> "warning"

        match d.Pos with
        | Some p -> $"%s{file}(%s{string p.Line},%s{string p.Column}): %s{sev} %s{d.Code}: %s{d.Message}"
        | None -> $"%s{file}: %s{sev} %s{d.Code}: %s{d.Message}"

    let isError d = d.Severity = Severity.Error
