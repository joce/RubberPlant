/// Monotone 1D PCHIP curves and 2D Catmull-Rom contours (`v1.0-P1` §6).
/// Minimal type stub in PR 2; full construction and evaluation land in PR 4.
module RubberPlant.Spline

/// Precomputed Fritsch-Carlson / Butland monotone cubic Hermite (PCHIP) curve.
type CurveDef =
    { Name: string
      X: float[]
      Y: float[]
      /// Per-knot tangents `m_k`.
      M: float[] }
