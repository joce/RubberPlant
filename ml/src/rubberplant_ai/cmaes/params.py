"""CMA-ES search space parameterization, periodic azimuth, and discrete counts (BP.4 §7.2)."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ..corpus.let_params import strip_comments_and_strings
from ..corpus.schema import FamilyEntry, TunableParamSpec
from .loss import compute_bound_violation

DiscreteKind = Literal["round", "floor", "ceil", "loop_count_lt", "loop_count_le"]

_SPATIAL_QUERY_VARS = frozenset({"x", "y", "z", "hx", "hy", "hz"})

WORLD_SCALE_UNOBSERVABILITY_NOTE = (
    "Single-view auto-fitted silhouettes (`--camera az,el,fit`, pad=1.15) are invariant to "
    "uniform global 3D scaling; absolute length/width parameters that scale the whole plant "
    "uniformly are unobservable up to a common scale factor, while ratios, angles, droop, "
    "and discrete counts remain identifiable."
)


def rp_round(value: float) -> int:
    """Match RubberPlant's `round(x)` semantics (`MidpointRounding.AwayFromZero`)."""
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"cannot round non-finite value: {value!r}")
    frac, whole = math.modf(f)
    if f >= 0.0:
        return int(whole) + (1 if frac >= 0.5 else 0)
    return int(whole) - (1 if frac <= -0.5 else 0)


def wrap_azimuth_deg(u_az: float) -> float:
    """Wrap an unbounded normalized azimuth coordinate `u_az` into `[0, 360)` degrees."""
    f = float(u_az)
    if not math.isfinite(f):
        return 0.0
    deg = 360.0 * (f % 1.0)
    return 0.0 if deg == 0.0 or deg >= 360.0 else deg


def circular_azimuth_error_deg(az_a: float, az_b: float) -> float:
    """Shortest angular distance in `[0, 180]` degrees between two finite azimuths."""
    a = float(az_a)
    b = float(az_b)
    if not (math.isfinite(a) and math.isfinite(b)):
        raise ValueError(f"azimuth values must be finite, got ({az_a!r}, {az_b!r})")
    diff = abs(((a % 360.0) - (b % 360.0)) % 360.0)
    return min(diff, 360.0 - diff)


@dataclass(frozen=True, slots=True)
class DiscreteParamInfo:
    """Metadata describing how a tunable `let` parameter acts as a discrete count in `.rp`."""

    name: str
    kind: DiscreteKind

    def effective_int(self, value: float) -> int:
        """Evaluate the effective integer count produced by `value` in RubberPlant."""
        f = float(value)
        if not math.isfinite(f):
            raise ValueError(f"cannot compute effective count for non-finite value: {value!r}")
        if self.kind == "round":
            return rp_round(f)
        if self.kind == "floor":
            return int(math.floor(f))
        if self.kind == "ceil":
            return int(math.ceil(f))
        if self.kind == "loop_count_lt":
            # `when k < count` for integer k = 0, 1, ... executes ceil(count) iterations.
            return max(0, int(math.ceil(f)))
        if self.kind == "loop_count_le":
            # `when k <= count` for integer k = 0, 1, ... executes floor(count) + 1 iterations.
            return max(0, int(math.floor(f)) + 1)
        raise ValueError(f"unknown discrete kind: {self.kind!r}")


def detect_discrete_params(
    source: str,
    tunable_params: Mapping[str, TunableParamSpec],
) -> dict[str, DiscreteParamInfo]:
    """Detect discrete rounded or integer loop-counter parameters in an `.rp` grammar."""
    stripped = strip_comments_and_strings(source)
    detected: dict[str, DiscreteParamInfo] = {}

    for pname, spec in tunable_params.items():
        esc = re.escape(pname)
        direct = re.search(rf"\b(round|floor|ceil)\s*\(\s*{esc}\s*\)", stripped)
        if direct is not None:
            kind_str = direct.group(1)
            assert kind_str in ("round", "floor", "ceil")
            detected[pname] = DiscreteParamInfo(name=pname, kind=kind_str)  # type: ignore[arg-type]
            continue

        # Detect integer loop-counter termination guards (`when k < count`) on integer-boxed params.
        is_int_box = (
            spec.min >= 1.0
            and float(spec.min).is_integer()
            and float(spec.max).is_integer()
            and float(spec.default).is_integer()
        )
        if not is_int_box:
            continue

        for guard_match in re.finditer(
            rf"\bwhen\b[^-\n;]*?\b([A-Za-z_][A-Za-z0-9_]*)\s*(<=|<)\s*{esc}\b",
            stripped,
        ):
            loop_var = guard_match.group(1)
            op = guard_match.group(2)
            if loop_var in _SPATIAL_QUERY_VARS:
                continue
            detected[pname] = DiscreteParamInfo(
                name=pname,
                kind="loop_count_lt" if op == "<" else "loop_count_le",
            )
            break

    return detected


@dataclass(frozen=True, slots=True)
class ParamSpace:
    """Normalized `[0, 1]^d` parameter space (+ optional periodic azimuth) for CMA-ES."""

    names: tuple[str, ...]
    specs: tuple[TunableParamSpec, ...]
    optimize_azimuth: bool = False
    fixed_azimuth_deg: float = 0.0
    elevation_deg: float = 0.0

    def __post_init__(self) -> None:
        if len(self.names) != len(self.specs):
            raise ValueError("names and specs must have equal length")
        if not self.names:
            raise ValueError("ParamSpace requires at least 1 tunable parameter")
        if len(set(self.names)) != len(self.names):
            raise ValueError("ParamSpace parameter names must be unique")
        if not math.isfinite(self.fixed_azimuth_deg):
            raise ValueError(f"fixed_azimuth_deg must be finite, got {self.fixed_azimuth_deg!r}")
        if not math.isfinite(self.elevation_deg) or not (-90.0 <= self.elevation_deg <= 90.0):
            raise ValueError(f"elevation_deg must be in [-90, 90], got {self.elevation_deg!r}")

    @classmethod
    def from_family(
        cls,
        family: FamilyEntry,
        *,
        optimize_azimuth: bool = False,
        fixed_azimuth_deg: float = 0.0,
        elevation_deg: float = 0.0,
    ) -> ParamSpace:
        return cls.from_mapping(
            family.tunable_params,
            optimize_azimuth=optimize_azimuth,
            fixed_azimuth_deg=fixed_azimuth_deg,
            elevation_deg=elevation_deg,
        )

    @classmethod
    def from_mapping(
        cls,
        tunable_params: Mapping[str, TunableParamSpec],
        *,
        optimize_azimuth: bool = False,
        fixed_azimuth_deg: float = 0.0,
        elevation_deg: float = 0.0,
    ) -> ParamSpace:
        names = tuple(tunable_params.keys())
        specs = tuple(tunable_params[k] for k in names)
        return cls(
            names=names,
            specs=specs,
            optimize_azimuth=optimize_azimuth,
            fixed_azimuth_deg=fixed_azimuth_deg % 360.0,
            elevation_deg=elevation_deg,
        )

    @property
    def n_params(self) -> int:
        return len(self.names)

    @property
    def dim(self) -> int:
        return len(self.names) + (1 if self.optimize_azimuth else 0)

    def spec_map(self) -> dict[str, TunableParamSpec]:
        return dict(zip(self.names, self.specs, strict=True))

    def cma_bounds(self) -> list[list[float | None]]:
        """Per-coordinate `pycma` bounds (`[0, 1]` for `let`s, `[None, None]` for azimuth)."""
        lower: list[float | None] = [0.0] * self.n_params
        upper: list[float | None] = [1.0] * self.n_params
        if self.optimize_azimuth:
            lower.append(None)
            upper.append(None)
        return [lower, upper]

    def initial_u(
        self,
        warm_start: Mapping[str, float] | None = None,
        *,
        init_azimuth_deg: float | None = None,
        clamp_range: tuple[float, float] = (0.05, 0.95),
    ) -> list[float]:
        """Build initial normalized search vector clamped into `[0.05, 0.95]^d` (+ azimuth)."""
        lo, hi = clamp_range
        if not (0.0 <= lo <= hi <= 1.0):
            raise ValueError(f"invalid clamp_range: {clamp_range!r}")

        u_vec: list[float] = []
        for name, spec in zip(self.names, self.specs, strict=True):
            raw_val = spec.default
            if warm_start is not None and name in warm_start:
                ws = float(warm_start[name])
                if math.isfinite(ws):
                    raw_val = min(spec.max, max(spec.min, ws))
            u = spec.to_unit(raw_val)
            u_vec.append(min(hi, max(lo, u)))

        if self.optimize_azimuth:
            az = self.fixed_azimuth_deg if init_azimuth_deg is None else float(init_azimuth_deg)
            az_norm = (az % 360.0) / 360.0 if math.isfinite(az) else 0.0
            u_vec.append(az_norm)
        return u_vec

    def encode(
        self,
        param_values: Mapping[str, float],
        *,
        azimuth_deg: float | None = None,
    ) -> list[float]:
        """Encode concrete parameter values (and optional azimuth) to the normalized vector."""
        u_vec: list[float] = []
        for name, spec in zip(self.names, self.specs, strict=True):
            raw = float(param_values.get(name, spec.default))
            u_vec.append(spec.to_unit(raw))
        if self.optimize_azimuth:
            az = self.fixed_azimuth_deg if azimuth_deg is None else float(azimuth_deg)
            u_vec.append((az % 360.0) / 360.0)
        return u_vec

    def decode(self, u_vec: Sequence[float]) -> tuple[dict[str, float], float]:
        """Decode normalized CMA-ES vector into clamped `[a_i, b_i]` params and wrapped azimuth."""
        if len(u_vec) != self.dim:
            raise ValueError(f"expected vector of length {self.dim}, got {len(u_vec)}")
        params: dict[str, float] = {}
        for idx, (name, spec) in enumerate(zip(self.names, self.specs, strict=True)):
            u_i = float(u_vec[idx])
            if not math.isfinite(u_i):
                params[name] = spec.default
            else:
                params[name] = spec.from_unit(u_i)

        if self.optimize_azimuth:
            azimuth_deg = wrap_azimuth_deg(float(u_vec[self.n_params]))
        else:
            azimuth_deg = self.fixed_azimuth_deg % 360.0
        return params, azimuth_deg

    def bounded_slice(self, u_vec: Sequence[float]) -> Sequence[float]:
        """Return only the bounded `[0, 1]^d` coordinates, excluding periodic azimuth."""
        return u_vec[: self.n_params]

    def bound_violation(self, u_vec: Sequence[float]) -> float:
        """Compute finite `[0, 1]` box violation excluding the optional periodic azimuth."""
        return compute_bound_violation(self.bounded_slice(u_vec))


@dataclass(frozen=True, slots=True)
class DiscreteParamError:
    """Parameter recovery error for one discrete rounded/loop-count parameter."""

    name: str
    kind: DiscreteKind
    target_raw: float
    fitted_raw: float
    target_int: int
    fitted_int: int
    abs_int_error: int
    exact_match: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "target_raw": self.target_raw,
            "fitted_raw": self.fitted_raw,
            "target_int": self.target_int,
            "fitted_int": self.fitted_int,
            "abs_int_error": self.abs_int_error,
            "exact_match": self.exact_match,
        }


@dataclass(frozen=True, slots=True)
class ContinuousParamError:
    """Parameter recovery error for one continuous parameter."""

    name: str
    scale: str
    target: float
    fitted: float
    unit_abs_error: float
    abs_error: float
    rel_error: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "scale": self.scale,
            "target": self.target,
            "fitted": self.fitted,
            "unit_abs_error": self.unit_abs_error,
            "abs_error": self.abs_error,
            "rel_error": self.rel_error,
        }


@dataclass(frozen=True, slots=True)
class ParamRecoveryReport:
    """Separated discrete-count and continuous parameter-recovery metrics."""

    discrete_params: tuple[DiscreteParamError, ...]
    continuous_params: tuple[ContinuousParamError, ...]
    discrete_exact_rate: float | None
    discrete_int_mae: float | None
    continuous_unit_mae: float | None
    continuous_rel_mae: float | None
    azimuth_error_deg: float | None
    world_scale_note: str = WORLD_SCALE_UNOBSERVABILITY_NOTE

    def to_dict(self) -> dict[str, Any]:
        return {
            "discrete_params": [p.to_dict() for p in self.discrete_params],
            "continuous_params": [p.to_dict() for p in self.continuous_params],
            "discrete_exact_rate": self.discrete_exact_rate,
            "discrete_int_mae": self.discrete_int_mae,
            "continuous_unit_mae": self.continuous_unit_mae,
            "continuous_rel_mae": self.continuous_rel_mae,
            "azimuth_error_deg": self.azimuth_error_deg,
            "world_scale_note": self.world_scale_note,
        }


def compute_param_recovery(
    space: ParamSpace,
    source: str,
    target_params: Mapping[str, float],
    fitted_params: Mapping[str, float],
    *,
    target_azimuth_deg: float | None = None,
    fitted_azimuth_deg: float | None = None,
) -> ParamRecoveryReport:
    """Evaluate parameter recovery, separating discrete rounded counts from continuous params."""
    spec_map = space.spec_map()
    discrete_map = detect_discrete_params(source, spec_map)

    disc_errors: list[DiscreteParamError] = []
    cont_errors: list[ContinuousParamError] = []

    for name, spec in zip(space.names, space.specs, strict=True):
        if name not in target_params or name not in fitted_params:
            continue
        t_val = float(target_params[name])
        f_val = float(fitted_params[name])

        if name in discrete_map:
            info = discrete_map[name]
            t_int = info.effective_int(t_val)
            f_int = info.effective_int(f_val)
            err = abs(f_int - t_int)
            disc_errors.append(
                DiscreteParamError(
                    name=name,
                    kind=info.kind,
                    target_raw=t_val,
                    fitted_raw=f_val,
                    target_int=t_int,
                    fitted_int=f_int,
                    abs_int_error=err,
                    exact_match=(err == 0),
                )
            )
        else:
            u_t = spec.to_unit(t_val)
            u_f = spec.to_unit(f_val)
            abs_err = abs(f_val - t_val)
            rel_err = abs_err / abs(t_val) if abs(t_val) > 1e-12 else None
            cont_errors.append(
                ContinuousParamError(
                    name=name,
                    scale=spec.scale,
                    target=t_val,
                    fitted=f_val,
                    unit_abs_error=abs(u_f - u_t),
                    abs_error=abs_err,
                    rel_error=rel_err,
                )
            )

    disc_exact_rate = (
        sum(1 for d in disc_errors if d.exact_match) / len(disc_errors)
        if disc_errors
        else None
    )
    disc_mae = (
        sum(d.abs_int_error for d in disc_errors) / len(disc_errors)
        if disc_errors
        else None
    )
    cont_unit_mae = (
        sum(c.unit_abs_error for c in cont_errors) / len(cont_errors)
        if cont_errors
        else None
    )
    rel_vals = [c.rel_error for c in cont_errors if c.rel_error is not None]
    cont_rel_mae = (sum(rel_vals) / len(rel_vals)) if rel_vals else None

    az_err: float | None = None
    if target_azimuth_deg is not None and fitted_azimuth_deg is not None:
        az_err = circular_azimuth_error_deg(target_azimuth_deg, fitted_azimuth_deg)

    return ParamRecoveryReport(
        discrete_params=tuple(disc_errors),
        continuous_params=tuple(cont_errors),
        discrete_exact_rate=disc_exact_rate,
        discrete_int_mae=disc_mae,
        continuous_unit_mae=cont_unit_mae,
        continuous_rel_mae=cont_rel_mae,
        azimuth_error_deg=az_err,
    )


__all__ = [
    "ContinuousParamError",
    "DiscreteKind",
    "DiscreteParamError",
    "DiscreteParamInfo",
    "ParamRecoveryReport",
    "ParamSpace",
    "WORLD_SCALE_UNOBSERVABILITY_NOTE",
    "circular_azimuth_error_deg",
    "compute_param_recovery",
    "detect_discrete_params",
    "rp_round",
    "wrap_azimuth_deg",
]
