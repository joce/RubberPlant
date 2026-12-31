/// Backend-neutral geometry produced by the turtle (§5.4).
module RubberPlant.Geometry

[<Struct>]
type Vec3 =
    { X: float
      Y: float
      Z: float }

    static member (+)(a: Vec3, b: Vec3) = { X = a.X + b.X; Y = a.Y + b.Y; Z = a.Z + b.Z }
    static member (-)(a: Vec3, b: Vec3) = { X = a.X - b.X; Y = a.Y - b.Y; Z = a.Z - b.Z }
    static member (*)(k: float, a: Vec3) = { X = k * a.X; Y = k * a.Y; Z = k * a.Z }

module Vec3 =
    let create x y z = { X = x; Y = y; Z = z }
    let zero = create 0.0 0.0 0.0

    let dot (a: Vec3) (b: Vec3) = a.X * b.X + a.Y * b.Y + a.Z * b.Z

    let cross (a: Vec3) (b: Vec3) =
        create (a.Y * b.Z - a.Z * b.Y) (a.Z * b.X - a.X * b.Z) (a.X * b.Y - a.Y * b.X)

    let length (a: Vec3) = sqrt (dot a a)

    let isFinite (a: Vec3) =
        System.Double.IsFinite a.X && System.Double.IsFinite a.Y && System.Double.IsFinite a.Z

/// Immutable, pre-validated 2D contour definition shared between `Model.Contours`
/// and `Geometry.CrossSection` (zero per-section array allocation).
type CustomContourData =
    { Id: int
      Name: string
      Closed: bool
      /// Control points in normalized diameter space (+x along +L, +y along +U).
      /// Closed contours are canonicalized to CCW winding preserving Points[0].
      Points: struct (float * float)[]
      /// Precomputed arc-length-parameterized dense Catmull-Rom LUT samples
      /// `(cumArcLen, x, y)` for exact deterministic resampling in `SweptMesh`.
      Lut: struct (float * float * float)[]
      TotalLength: float
      /// Normalized bounding diameters: `2 * max |x|` and `2 * max |y|` over the LUT.
      MaxDiamL: float
      MaxDiamU: float }

type ContourKind =
    | Circle
    | Flat
    | UCup of depth: float
    | VFold of depth: float
    | Custom of CustomContourData
    | CustomBlend of c1: CustomContourData * c2: CustomContourData * t: float

type CrossSection =
    { P: Vec3
      H: Vec3
      L: Vec3
      U: Vec3
      Width: float
      ScaleL: float
      ScaleU: float
      Color: int
      Contour: ContourKind }

let inline private axisEffectiveWidth (w: float) (scale: float) (diam: float) : float =
    if w = 0.0 && System.Double.IsFinite scale && System.Double.IsFinite diam then
        0.0
    else
        let sd = scale * diam
        if System.Double.IsFinite sd then w * sd else (w * scale) * diam

/// Centralized effective contour width shared by `Mesh.fs`, `Svg.fs`, and `Stats.fs`
/// (`v1.0-P1` §1.2, §6.2). Preserves exact `v0.3` bits on built-in contours.
let effectiveWidth (s: CrossSection) : float =
    match s.Contour with
    | Circle
    | Flat
    | UCup _
    | VFold _ ->
        if s.ScaleL = 1.0 && s.ScaleU = 1.0 then
            s.Width
        else
            s.Width * max s.ScaleL s.ScaleU
    | Custom c -> max (axisEffectiveWidth s.Width s.ScaleL c.MaxDiamL) (axisEffectiveWidth s.Width s.ScaleU c.MaxDiamU)
    | CustomBlend(c1, c2, t) ->
        let diamL = Builtins.lerp c1.MaxDiamL c2.MaxDiamL t
        let diamU = Builtins.lerp c1.MaxDiamU c2.MaxDiamU t
        max (axisEffectiveWidth s.Width s.ScaleL diamL) (axisEffectiveWidth s.Width s.ScaleU diamU)

type GeneralizedCylinder =
    { Sides: int
      Sections: CrossSection list }

type PatchNeighbors =
    { TopLeft: string option // AL
      Top: string option // A
      TopRight: string option // AR
      Left: string option // L
      Right: string option // R
      BottomLeft: string option // BL
      Bottom: string option // B
      BottomRight: string option // BR
    }

type BezierPatch =
    { Name: string
      Neighbors: PatchNeighbors
      /// 4x4 grid indexed [i * 4 + j] where i = 0..3 (s/u axis), j = 0..3 (t/v axis),
      /// transformed into canonical surface space (Y = HEADING, X = HEADING x UP, Z = X x Y).
      ControlPoints: Vec3[] }

type BezierSurface =
    { Name: string
      DefaultDivisions: int * int
      EndPoint: Vec3
      Patches: BezierPatch[] }

type SurfaceInstance =
    { Surface: BezierSurface
      Origin: Vec3
      /// Right-handed basis columns: X = -L_t, Y = H_t, Z = U_t.
      AxisX: Vec3
      AxisY: Vec3
      AxisZ: Vec3
      Scale: Vec3
      Color: int }

type Primitive =
    | Segment of p0: Vec3 * p1: Vec3 * width: float * color: int
    | Polygon of vertices: Vec3 list * color: int
    | GeneralizedCylinder of GeneralizedCylinder
    | Surface of SurfaceInstance

type Geometry = Primitive list
