"""Pydantic v2 schema and digest helpers for `benchmarks/v1/` suites and assertions."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TaskCategory = Literal["param_edit", "struct_edit", "generation"]
AssertionRole = Literal["target", "preservation"]
CombineMode = Literal["mean", "min", "max"]
SpreadMetric = Literal["p90_p10", "median_span"]


def _reject_nonfinite_json_constant(constant: str) -> Any:
    raise ValueError(f"JSON non-finite numeric constant is forbidden: {constant!r}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = val
    return out


def _validate_finite(value: Any, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number, got {type(value).__name__}")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    return 0.0 if f == 0.0 else f


def _validate_optional_finite(value: Any, *, field_name: str) -> float | None:
    if value is None:
        return None
    return _validate_finite(value, field_name=field_name)


def _validate_ratio_pair(
    pair: tuple[float, float] | None, *, field_name: str, positive: bool = True
) -> tuple[float, float] | None:
    if pair is None:
        return None
    lo = _validate_finite(pair[0], field_name=f"{field_name}[0]")
    hi = _validate_finite(pair[1], field_name=f"{field_name}[1]")
    if positive and lo <= 0.0:
        raise ValueError(f"{field_name}[0] must be > 0, got {lo}")
    if lo > hi:
        raise ValueError(f"{field_name} expected min <= max, got {lo} > {hi}")
    return (lo, hi)


class StatsRangeAssertion(BaseModel):
    """Absolute numeric bounds on a `stats` JSON metric path (supports `.length`)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["stats_range"] = "stats_range"
    metric: str
    min: float | None = None
    max: float | None = None
    role: AssertionRole = "target"

    @field_validator("metric")
    @classmethod
    def _check_metric(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("metric must be non-empty")
        return s

    @field_validator("min", "max", mode="before")
    @classmethod
    def _check_bounds_finite(cls, value: Any, info: Any) -> float | None:
        return _validate_optional_finite(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _check_bounds_order(self) -> StatsRangeAssertion:
        if self.min is None and self.max is None:
            raise ValueError("stats_range requires at least one of 'min' or 'max'")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError(f"stats_range min ({self.min}) > max ({self.max})")
        return self


class StatsRatioVsStarterAssertion(BaseModel):
    """Ratio `candidate / starter` bounds on a `stats` metric path."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["stats_ratio_vs_starter"] = "stats_ratio_vs_starter"
    metric: str
    min_ratio: float | None = None
    max_ratio: float | None = None
    role: AssertionRole = "target"

    @field_validator("metric")
    @classmethod
    def _check_metric(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("metric must be non-empty")
        return s

    @field_validator("min_ratio", "max_ratio", mode="before")
    @classmethod
    def _check_finite(cls, value: Any, info: Any) -> float | None:
        return _validate_optional_finite(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _check_ratios(self) -> StatsRatioVsStarterAssertion:
        if self.min_ratio is None and self.max_ratio is None:
            raise ValueError(
                "stats_ratio_vs_starter requires at least one of 'min_ratio' or 'max_ratio'"
            )
        if self.min_ratio is not None and self.min_ratio <= 0.0:
            raise ValueError(f"min_ratio must be > 0, got {self.min_ratio}")
        if self.max_ratio is not None and self.max_ratio <= 0.0:
            raise ValueError(f"max_ratio must be > 0, got {self.max_ratio}")
        if (
            self.min_ratio is not None
            and self.max_ratio is not None
            and self.min_ratio > self.max_ratio
        ):
            raise ValueError(f"min_ratio ({self.min_ratio}) > max_ratio ({self.max_ratio})")
        return self


class StatsDeltaVsStarterAssertion(BaseModel):
    """Signed delta `candidate - starter` bounds on a `stats` metric path."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["stats_delta_vs_starter"] = "stats_delta_vs_starter"
    metric: str
    min_delta: float | None = None
    max_delta: float | None = None
    role: AssertionRole = "target"

    @field_validator("metric")
    @classmethod
    def _check_metric(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("metric must be non-empty")
        return s

    @field_validator("min_delta", "max_delta", mode="before")
    @classmethod
    def _check_finite(cls, value: Any, info: Any) -> float | None:
        return _validate_optional_finite(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _check_deltas(self) -> StatsDeltaVsStarterAssertion:
        if self.min_delta is None and self.max_delta is None:
            raise ValueError(
                "stats_delta_vs_starter requires at least one of 'min_delta' or 'max_delta'"
            )
        if (
            self.min_delta is not None
            and self.max_delta is not None
            and self.min_delta > self.max_delta
        ):
            raise ValueError(f"min_delta ({self.min_delta}) > max_delta ({self.max_delta})")
        return self


class SourceContainsTokenAssertion(BaseModel):
    """Comment/string-stripped source check requiring active token usage."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["source_contains_token"] = "source_contains_token"
    token: str
    require_used: bool = True
    role: AssertionRole = "target"

    @field_validator("token")
    @classmethod
    def _check_token(cls, value: str) -> str:
        s = value.strip()
        if not s:
            raise ValueError("token must be non-empty")
        return s


class SilhouetteWidthRatioAssertion(BaseModel):
    """Shared-fixed-camera visible canopy spread ratio vs starter across height bands."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["silhouette_width_ratio_vs_starter"] = "silhouette_width_ratio_vs_starter"
    min_ratio: float | None = None
    max_ratio: float | None = None
    bands: list[tuple[float, float]] = Field(default_factory=lambda: [(0.25, 0.55), (0.55, 0.85)])
    views: list[tuple[float, float]] = Field(default_factory=lambda: [(0.0, 0.0), (90.0, 0.0)])
    combine_views: CombineMode = "mean"
    combine_bands: CombineMode = "mean"
    spread_metric: SpreadMetric = "p90_p10"
    camera_margin: float = 2.2
    size: int = 384
    role: AssertionRole = "target"

    @field_validator("min_ratio", "max_ratio", mode="before")
    @classmethod
    def _check_ratios_finite(cls, value: Any, info: Any) -> float | None:
        return _validate_optional_finite(value, field_name=str(info.field_name))

    @field_validator("camera_margin", mode="before")
    @classmethod
    def _check_margin(cls, value: Any) -> float:
        val = _validate_finite(value, field_name="camera_margin")
        if val <= 1.0:
            raise ValueError(f"camera_margin must be > 1.0, got {val}")
        return val

    @field_validator("size")
    @classmethod
    def _check_size(cls, value: int) -> int:
        if isinstance(value, bool) or value < 128 or value > 2048:
            raise ValueError(f"silhouette size must be in [128, 2048], got {value}")
        return value

    @model_validator(mode="after")
    def _check_shape(self) -> SilhouetteWidthRatioAssertion:
        if self.min_ratio is None and self.max_ratio is None:
            raise ValueError("silhouette_width_ratio_vs_starter requires min_ratio or max_ratio")
        if self.min_ratio is not None and self.min_ratio <= 0.0:
            raise ValueError(f"min_ratio must be > 0, got {self.min_ratio}")
        if self.max_ratio is not None and self.max_ratio <= 0.0:
            raise ValueError(f"max_ratio must be > 0, got {self.max_ratio}")
        if (
            self.min_ratio is not None
            and self.max_ratio is not None
            and self.min_ratio > self.max_ratio
        ):
            raise ValueError(f"min_ratio ({self.min_ratio}) > max_ratio ({self.max_ratio})")
        if not self.bands:
            raise ValueError("bands must be non-empty")
        for idx, (lo, hi) in enumerate(self.bands):
            lo_f = _validate_finite(lo, field_name=f"bands[{idx}][0]")
            hi_f = _validate_finite(hi, field_name=f"bands[{idx}][1]")
            if not (0.0 <= lo_f < hi_f <= 1.0):
                raise ValueError(f"bands[{idx}] must satisfy 0 <= lo < hi <= 1, got {(lo, hi)}")
        if not self.views:
            raise ValueError("views must be non-empty")
        for idx, (az, el) in enumerate(self.views):
            _validate_finite(az, field_name=f"views[{idx}][0]")
            el_f = _validate_finite(el, field_name=f"views[{idx}][1]")
            if not (-90.0 <= el_f <= 90.0):
                raise ValueError(f"views[{idx}] elevation must be in [-90, 90], got {el_f}")
        return self


class SilhouetteBandRatioAssertion(BaseModel):
    """Single-model silhouette band width ratio `upper_band / lower_band` for generation."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["silhouette_band_ratio"] = "silhouette_band_ratio"
    upper_band: tuple[float, float]
    lower_band: tuple[float, float]
    min_ratio: float | None = None
    max_ratio: float | None = None
    min_visible_width_px: float = 2.5
    min_upper_width_px: float | None = None
    min_lower_width_px: float | None = None
    min_denominator_px: float = 4.0
    views: list[tuple[float, float]] = Field(default_factory=lambda: [(0.0, 0.0), (90.0, 0.0)])
    combine_views: CombineMode = "mean"
    spread_metric: SpreadMetric = "p90_p10"
    size: int = 384
    role: AssertionRole = "target"

    @field_validator("min_ratio", "max_ratio", mode="before")
    @classmethod
    def _check_ratios(cls, value: Any, info: Any) -> float | None:
        return _validate_optional_finite(value, field_name=str(info.field_name))

    @field_validator(
        "min_visible_width_px", "min_upper_width_px", "min_lower_width_px", "min_denominator_px",
        mode="before",
    )
    @classmethod
    def _check_min_px(cls, value: Any, info: Any) -> float | None:
        if value is None and info.field_name in ("min_upper_width_px", "min_lower_width_px"):
            return None
        val = _validate_finite(value, field_name=str(info.field_name))
        if val <= 0.0:
            raise ValueError(f"{info.field_name} must be > 0, got {val}")
        return val

    @field_validator("size")
    @classmethod
    def _check_size(cls, value: int) -> int:
        if isinstance(value, bool) or value < 128 or value > 2048:
            raise ValueError(f"silhouette size must be in [128, 2048], got {value}")
        return value

    @model_validator(mode="after")
    def _check_bands(self) -> SilhouetteBandRatioAssertion:
        if self.min_ratio is None and self.max_ratio is None:
            raise ValueError("silhouette_band_ratio requires min_ratio or max_ratio")
        if self.min_ratio is not None and self.min_ratio <= 0.0:
            raise ValueError(f"min_ratio must be > 0, got {self.min_ratio}")
        if self.max_ratio is not None and self.max_ratio <= 0.0:
            raise ValueError(f"max_ratio must be > 0, got {self.max_ratio}")
        if (
            self.min_ratio is not None
            and self.max_ratio is not None
            and self.min_ratio > self.max_ratio
        ):
            raise ValueError(f"min_ratio ({self.min_ratio}) > max_ratio ({self.max_ratio})")
        for name, band in (("upper_band", self.upper_band), ("lower_band", self.lower_band)):
            lo = _validate_finite(band[0], field_name=f"{name}[0]")
            hi = _validate_finite(band[1], field_name=f"{name}[1]")
            if not (0.0 <= lo < hi <= 1.0):
                raise ValueError(f"{name} must satisfy 0 <= lo < hi <= 1, got {band}")
        if not self.views:
            raise ValueError("views must be non-empty")
        for idx, (az, el) in enumerate(self.views):
            _validate_finite(az, field_name=f"views[{idx}][0]")
            el_f = _validate_finite(el, field_name=f"views[{idx}][1]")
            if not (-90.0 <= el_f <= 90.0):
                raise ValueError(f"views[{idx}] elevation must be in [-90, 90], got {el_f}")
        return self


class BranchOrderGrowthAssertion(BaseModel):
    """Non-empty higher-order branching check preventing `[ [ ... ] ]` wrapper cheats."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["branch_order_growth"] = "branch_order_growth"
    min_new_orders: int = 1
    min_existing_order_length_ratio: float = 0.40
    min_higher_segments: int = 8
    min_higher_length: float = 0.0
    min_higher_length_frac: float = 0.05
    min_added_segments: int = 8
    min_total_length_ratio: float = 1.05
    min_crown_width_ratio: float = 0.90
    min_horiz_spread_ratio: float = 0.75
    min_populated_orders: int | None = None
    min_higher_order: int | None = None
    min_order_segments: int = 3
    min_order_length: float = 0.05
    require_order0_populated: bool = True
    min_lateral_ratio: float = 0.08
    role: AssertionRole = "target"

    @model_validator(mode="after")
    def _check_fields(self) -> BranchOrderGrowthAssertion:
        if self.min_new_orders < 0:
            raise ValueError("min_new_orders must be >= 0")
        if self.min_added_segments < 0:
            raise ValueError("min_added_segments must be >= 0")
        if self.min_higher_segments < 1:
            raise ValueError("min_higher_segments must be >= 1")
        if self.min_order_segments < 1:
            raise ValueError("min_order_segments must be >= 1")
        if self.min_populated_orders is not None and self.min_populated_orders < 1:
            raise ValueError("min_populated_orders must be >= 1")
        if self.min_higher_order is not None and self.min_higher_order < 1:
            raise ValueError("min_higher_order must be >= 1")
        for fname in (
            "min_existing_order_length_ratio",
            "min_higher_length",
            "min_higher_length_frac",
            "min_total_length_ratio",
            "min_crown_width_ratio",
            "min_horiz_spread_ratio",
            "min_order_length",
            "min_lateral_ratio",
        ):
            val = _validate_finite(getattr(self, fname), field_name=fname)
            if val < 0.0:
                raise ValueError(f"{fname} must be >= 0, got {val}")
        return self


class EditPreservationAssertion(BaseModel):
    """Preservation invariants on edit tasks preventing unrelated replacement plants."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["edit_preservation"] = "edit_preservation"
    role: AssertionRole = "preservation"
    anchor_xz_origin: bool = True
    min_y_delta: tuple[float, float] | None = None
    min_y_abs: tuple[float, float] | None = None
    height_ratio: tuple[float, float] | None = None
    crown_width_ratio: tuple[float, float] | None = None
    segment_count_ratio: tuple[float, float] | None = None
    gc_count_ratio: tuple[float, float] | None = None
    polygon_count_ratio: tuple[float, float] | None = None
    total_primitives_ratio: tuple[float, float] | None = None
    total_length_ratio: tuple[float, float] | None = None
    width_max_ratio: tuple[float, float] | None = None
    trunk_order0_length_ratio: tuple[float, float] | None = None

    @model_validator(mode="after")
    def _check_bounds(self) -> EditPreservationAssertion:
        self.min_y_delta = _validate_ratio_pair(
            self.min_y_delta, field_name="min_y_delta", positive=False
        )
        self.min_y_abs = _validate_ratio_pair(
            self.min_y_abs, field_name="min_y_abs", positive=False
        )
        for fname in (
            "height_ratio",
            "crown_width_ratio",
            "segment_count_ratio",
            "gc_count_ratio",
            "polygon_count_ratio",
            "total_primitives_ratio",
            "total_length_ratio",
            "width_max_ratio",
            "trunk_order0_length_ratio",
        ):
            pair = getattr(self, fname)
            setattr(self, fname, _validate_ratio_pair(pair, field_name=fname, positive=True))
        return self


class QueryBoundaryResponseAssertion(BaseModel):
    """Metamorphic `?P`/`?H` boundary-shift test proving environmental query response."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["query_boundary_response"] = "query_boundary_response"
    mode: Literal["ground_prune", "crown_prune"]
    shift_down: float = 1.0
    shift_up: float = 2.0
    shift_lateral: float | None = None
    min_drop_frac: float = 0.08
    require_upward_growth: bool = False
    min_growth_frac: float = 0.05
    role: AssertionRole = "target"

    @model_validator(mode="after")
    def _check_params(self) -> QueryBoundaryResponseAssertion:
        self.shift_down = _validate_finite(self.shift_down, field_name="shift_down")
        self.shift_up = _validate_finite(self.shift_up, field_name="shift_up")
        self.shift_lateral = _validate_optional_finite(
            self.shift_lateral, field_name="shift_lateral"
        )
        self.min_drop_frac = _validate_finite(self.min_drop_frac, field_name="min_drop_frac")
        self.min_growth_frac = _validate_finite(self.min_growth_frac, field_name="min_growth_frac")
        if self.shift_down <= 0.0:
            raise ValueError("shift_down must be > 0")
        if self.shift_up <= 0.0:
            raise ValueError("shift_up must be > 0")
        if self.shift_lateral is not None and self.shift_lateral <= 0.0:
            raise ValueError("shift_lateral must be > 0 when set")
        if not (0.0 < self.min_drop_frac <= 1.0):
            raise ValueError("min_drop_frac must be in (0, 1]")
        if self.min_growth_frac < 0.0:
            raise ValueError("min_growth_frac must be >= 0")
        return self


class MultiSeedDistinctAssertion(BaseModel):
    """Hardened 6-seed stochastic check: determinism, >=2 distinct, meaningful delta."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["multi_seed_distinct"] = "multi_seed_distinct"
    seeds: list[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4, 5])
    min_distinct: int = 2
    min_relative_delta: float = 0.025
    min_silhouette_diff: float = 0.05
    visual_override_diff: float = 0.15
    silhouette_size: int = 256
    role: AssertionRole = "target"

    @field_validator("silhouette_size")
    @classmethod
    def _check_sil_size(cls, value: int) -> int:
        if isinstance(value, bool) or value < 128 or value > 1024:
            raise ValueError(f"silhouette_size must be in [128, 1024], got {value}")
        return value

    @model_validator(mode="after")
    def _check_seeds(self) -> MultiSeedDistinctAssertion:
        if len(self.seeds) < 2:
            raise ValueError("multi_seed_distinct requires at least 2 seeds")
        if len(set(self.seeds)) != len(self.seeds):
            raise ValueError("multi_seed_distinct seeds must be unique")
        for s in self.seeds:
            if isinstance(s, bool) or not isinstance(s, int):
                raise ValueError(f"seed must be an int, got {s!r}")
        if not (2 <= self.min_distinct <= len(self.seeds)):
            raise ValueError(
                f"min_distinct ({self.min_distinct}) must be in [2, {len(self.seeds)}]"
            )
        for fname in ("min_relative_delta", "min_silhouette_diff", "visual_override_diff"):
            val = _validate_finite(getattr(self, fname), field_name=fname)
            if val < 0.0:
                raise ValueError(f"{fname} must be >= 0, got {val}")
        return self


AssertionSpec = Annotated[
    StatsRangeAssertion
    | StatsRatioVsStarterAssertion
    | StatsDeltaVsStarterAssertion
    | SourceContainsTokenAssertion
    | SilhouetteWidthRatioAssertion
    | SilhouetteBandRatioAssertion
    | BranchOrderGrowthAssertion
    | EditPreservationAssertion
    | QueryBoundaryResponseAssertion
    | MultiSeedDistinctAssertion,
    Field(discriminator="kind"),
]


class BenchmarkTask(BaseModel):
    """One benchmark task definition in `smoke.json` or `tasks.json`."""

    model_config = ConfigDict(extra="forbid")

    id: str
    category: TaskCategory
    starter_path: str | None = None
    base_dir: str
    instruction: str
    seed: int = 0
    assertions: list[AssertionSpec]
    tags: list[str] = Field(default_factory=list)
    notes: str | None = None

    @field_validator("id", "base_dir", "instruction")
    @classmethod
    def _check_non_empty(cls, value: str, info: Any) -> str:
        s = value.strip()
        if not s:
            raise ValueError(f"{info.field_name} must be non-empty")
        return s

    @field_validator("seed", mode="before")
    @classmethod
    def _check_seed(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"seed must be an integer, got {type(value).__name__}")
        return value

    @model_validator(mode="after")
    def _check_category_contract(self) -> BenchmarkTask:
        if self.category in ("param_edit", "struct_edit"):
            if not self.starter_path or not self.starter_path.strip():
                raise ValueError(f"edit task {self.id!r} requires non-empty starter_path")
        elif self.category == "generation":
            if self.starter_path is not None:
                raise ValueError(f"generation task {self.id!r} must have starter_path=null")
            if self.base_dir != "examples":
                raise ValueError(
                    f"generation task {self.id!r} must set base_dir='examples', "
                    f"got {self.base_dir!r}"
                )
        if not self.assertions:
            raise ValueError(f"task {self.id!r} must define at least one assertion")
        return self


class BenchmarkSuite(BaseModel):
    """Root schema for `benchmarks/v1/smoke.json` and `benchmarks/v1/tasks.json`."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1] = 1
    suite: Literal["smoke", "full", "custom"]
    description: str = ""
    tasks: list[BenchmarkTask]

    @model_validator(mode="after")
    def _check_unique_task_ids(self) -> BenchmarkSuite:
        seen: set[str] = set()
        for t in self.tasks:
            if t.id in seen:
                raise ValueError(f"duplicate task id {t.id!r}")
            seen.add(t.id)
        return self


def compute_text_sha256(text: str) -> str:
    """Compute SHA-256 hex digest with LF-normalized line endings."""
    normalized = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file's raw bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_benchmark_suite(path: Path) -> BenchmarkSuite:
    """Load and strictly validate a benchmark suite JSON file."""
    raw = path.read_text(encoding="utf-8")
    payload = json.loads(
        raw,
        parse_constant=_reject_nonfinite_json_constant,
        object_pairs_hook=_reject_duplicate_json_keys,
    )
    return BenchmarkSuite.model_validate(payload)


__all__ = [
    "AssertionRole",
    "AssertionSpec",
    "BenchmarkSuite",
    "BenchmarkTask",
    "BranchOrderGrowthAssertion",
    "CombineMode",
    "EditPreservationAssertion",
    "MultiSeedDistinctAssertion",
    "QueryBoundaryResponseAssertion",
    "SilhouetteBandRatioAssertion",
    "SilhouetteWidthRatioAssertion",
    "SourceContainsTokenAssertion",
    "SpreadMetric",
    "StatsDeltaVsStarterAssertion",
    "StatsRangeAssertion",
    "StatsRatioVsStarterAssertion",
    "TaskCategory",
    "compute_file_sha256",
    "compute_text_sha256",
    "load_benchmark_suite",
]
