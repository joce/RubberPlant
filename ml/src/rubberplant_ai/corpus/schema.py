"""Pydantic manifest schema & parameter mapping for `corpus/manifest.json` (BP.4 §6)."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .let_params import is_valid_rp_let_ident

CATEGORIES: tuple[str, ...] = (
    "conifers",
    "broadleaf",
    "weeping",
    "shrubs",
    "palms",
    "ferns",
    "grasses",
    "flowers",
    "fruiting_herbs",
    "roots",
    "bonsai_desert",
)

SPLITS: tuple[str, ...] = ("train", "val", "test")

EXPECTED_PER_CATEGORY_SPLITS: dict[str, int] = {
    "train": 4,
    "val": 1,
    "test": 1,
}

MIN_TUNABLE_PARAMS = 5
MAX_TUNABLE_PARAMS = 10
MAX_SAFE_SEED = (1 << 53) - 1

CategorySlug = Literal[
    "conifers",
    "broadleaf",
    "weeping",
    "shrubs",
    "palms",
    "ferns",
    "grasses",
    "flowers",
    "fruiting_herbs",
    "roots",
    "bonsai_desert",
]
SplitName = Literal["train", "val", "test"]
ParamScale = Literal["linear", "log"]

FAMILY_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def _reject_nonfinite_json_constant(constant: str) -> Any:
    raise ValueError(f"JSON non-finite numeric constant is forbidden: {constant!r}")


def _validate_finite_number(value: Any, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number, got {type(value).__name__}")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    return 0.0 if f == 0.0 else f


class TunableParamSpec(BaseModel):
    """Bounds, scale, and default for one continuous top-level `let` parameter."""

    model_config = ConfigDict(extra="forbid")

    min: float
    max: float
    default: float
    scale: ParamScale = "linear"
    description: str

    @field_validator("min", "max", "default", mode="before")
    @classmethod
    def _check_number(cls, value: Any, info: Any) -> float:
        return _validate_finite_number(value, field_name=str(info.field_name))

    @field_validator("description")
    @classmethod
    def _check_description(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("description must be non-empty")
        if len(stripped) > 240:
            raise ValueError(f"description exceeds 240 chars ({len(stripped)})")
        return stripped

    @model_validator(mode="after")
    def _check_bounds(self) -> TunableParamSpec:
        if self.min >= self.max:
            raise ValueError(f"expected min < max, got min={self.min} >= max={self.max}")
        if not (self.min <= self.default <= self.max):
            raise ValueError(
                f"expected min <= default <= max, got {self.min} <= {self.default} <= {self.max}"
            )
        if self.scale == "log" and self.min <= 0.0:
            raise ValueError(f"log-scale parameter requires min > 0, got min={self.min}")
        return self

    def from_unit(self, u: float) -> float:
        """Map `u in [0, 1]` to `[min, max]` with overflow-safe 1-ULP clamping (BP.4 §7.2)."""
        u_f = _validate_finite_number(u, field_name="u")
        u_clamped = min(1.0, max(0.0, u_f))
        if u_clamped == 0.0:
            return 0.0 if self.min == 0.0 else self.min
        if u_clamped == 1.0:
            return 0.0 if self.max == 0.0 else self.max
        if self.scale == "log":
            log_min = math.log(self.min)
            log_max = math.log(self.max)
            log_val = min(log_max, max(log_min, (1.0 - u_clamped) * log_min + u_clamped * log_max))
            try:
                raw = math.exp(log_val)
            except OverflowError:
                raw = self.max
        elif self.min <= 0.0 <= self.max:
            raw = (1.0 - u_clamped) * self.min + u_clamped * self.max
        else:
            raw = self.min + u_clamped * (self.max - self.min)
        clamped = min(self.max, max(self.min, raw))
        return 0.0 if clamped == 0.0 else clamped

    def to_unit(self, value: float) -> float:
        """Map a parameter value in `[min, max]` back to `[0, 1]` without overflow."""
        val_f = _validate_finite_number(value, field_name="value")
        val_clamped = min(self.max, max(self.min, val_f))
        if val_clamped == self.min:
            return 0.0
        if val_clamped == self.max:
            return 1.0
        if self.scale == "log":
            log_min = math.log(self.min)
            log_max = math.log(self.max)
            denom = log_max - log_min
            if denom == 0.0:
                u = (val_clamped - self.min) / (self.max - self.min)
            else:
                u = (math.log(val_clamped) - log_min) / denom
        else:
            span = self.max - self.min
            if math.isfinite(span):
                u = (val_clamped - self.min) / span
            else:
                u = (0.5 * val_clamped - 0.5 * self.min) / (0.5 * self.max - 0.5 * self.min)
        u_clamped = min(1.0, max(0.0, u))
        return 0.0 if u_clamped == 0.0 else u_clamped


class FamilyEntry(BaseModel):
    """Metadata and continuous tunable `let` box for one corpus plant family."""

    model_config = ConfigDict(extra="forbid")

    family_id: str
    category: CategorySlug
    split: SplitName
    path: str
    description: str
    tags: list[str]
    default_seed: int = 0
    stochastic: bool
    features: list[str]
    tunable_params: dict[str, TunableParamSpec]

    @field_validator("stochastic", mode="before")
    @classmethod
    def _check_stochastic(cls, value: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"stochastic must be a boolean, got {type(value).__name__}")
        return value

    @field_validator("family_id")
    @classmethod
    def _check_family_id(cls, value: str) -> str:
        if FAMILY_ID_RE.fullmatch(value) is None:
            raise ValueError(
                f"invalid family_id {value!r}: expected lowercase snake_case matching "
                f"{FAMILY_ID_RE.pattern}"
            )
        return value

    @field_validator("description")
    @classmethod
    def _check_description(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("description must be non-empty")
        if len(stripped) > 240:
            raise ValueError(f"description exceeds 240 chars ({len(stripped)})")
        return stripped

    @field_validator("tags", "features")
    @classmethod
    def _check_string_list(cls, values: list[str], info: Any) -> list[str]:
        field_name = str(info.field_name)
        if not values:
            raise ValueError(f"{field_name} must be non-empty")
        seen: set[str] = set()
        out: list[str] = []
        for item in values:
            if _TAG_RE.fullmatch(item) is None:
                raise ValueError(
                    f"invalid entry {item!r} in {field_name}: expected lowercase token "
                    f"matching {_TAG_RE.pattern}"
                )
            if item in seen:
                raise ValueError(f"duplicate entry {item!r} in {field_name}")
            seen.add(item)
            out.append(item)
        return out

    @field_validator("default_seed", mode="before")
    @classmethod
    def _check_default_seed(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"default_seed must be an int, got {type(value).__name__}")
        if abs(value) > MAX_SAFE_SEED:
            raise ValueError(f"default_seed exceeds |seed| <= {MAX_SAFE_SEED}: {value}")
        return value

    @field_validator("tunable_params")
    @classmethod
    def _check_tunable_params(
        cls, params: dict[str, TunableParamSpec]
    ) -> dict[str, TunableParamSpec]:
        count = len(params)
        if not (MIN_TUNABLE_PARAMS <= count <= MAX_TUNABLE_PARAMS):
            raise ValueError(
                f"expected {MIN_TUNABLE_PARAMS}..{MAX_TUNABLE_PARAMS} tunable_params, got {count}"
            )
        for key in params:
            if not is_valid_rp_let_ident(key):
                raise ValueError(
                    f"tunable_params key {key!r} is not a valid non-reserved `.rp` `let` identifier"
                )
        return params

    @model_validator(mode="after")
    def _check_canonical_path(self) -> FamilyEntry:
        expected = f"archetypes/{self.family_id}.rp"
        if self.path != expected:
            raise ValueError(f"path must be {expected!r}, got {self.path!r}")
        return self


class CorpusManifest(BaseModel):
    """Root schema for `corpus/manifest.json` (`split_version = 1`)."""

    model_config = ConfigDict(extra="forbid")

    split_version: Literal[1]
    families: list[FamilyEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_unique_family_ids(self) -> CorpusManifest:
        seen: set[str] = set()
        for entry in self.families:
            if entry.family_id in seen:
                raise ValueError(f"duplicate family_id {entry.family_id!r}")
            seen.add(entry.family_id)
        return self

    def check_stratification(
        self,
        *,
        fragment: bool = False,
        allow_partial: bool = False,
    ) -> list[str]:
        """Verify stratified `4 train / 1 val / 1 test` counts per category."""
        errors: list[str] = []
        if not self.families:
            return ["manifest contains 0 families"]

        by_cat: dict[str, Counter[str]] = {}
        for fam in self.families:
            by_cat.setdefault(fam.category, Counter())[fam.split] += 1

        if not fragment:
            for cat in CATEGORIES:
                if cat not in by_cat:
                    errors.append(f"missing category {cat!r}")
            expected_total = len(CATEGORIES) * sum(EXPECTED_PER_CATEGORY_SPLITS.values())
            if len(self.families) != expected_total:
                errors.append(
                    f"expected {expected_total} total families, got {len(self.families)}"
                )

        for cat, counts in sorted(by_cat.items()):
            for split, target in EXPECTED_PER_CATEGORY_SPLITS.items():
                actual = counts.get(split, 0)
                if allow_partial:
                    if actual > target:
                        errors.append(
                            f"category {cat!r} split {split!r} exceeds {target}: got {actual}"
                        )
                elif actual != target:
                    errors.append(
                        f"category {cat!r} split {split!r} expected {target}, got {actual}"
                    )

        return errors


def load_manifest(path: Path) -> CorpusManifest:
    """Load and validate a `CorpusManifest` JSON file, rejecting non-finite constants."""
    raw_text = path.read_text(encoding="utf-8")
    payload = json.loads(raw_text, parse_constant=_reject_nonfinite_json_constant)
    return CorpusManifest.model_validate(payload)


__all__ = [
    "CATEGORIES",
    "CategorySlug",
    "CorpusManifest",
    "EXPECTED_PER_CATEGORY_SPLITS",
    "FAMILY_ID_RE",
    "FamilyEntry",
    "MAX_SAFE_SEED",
    "MAX_TUNABLE_PARAMS",
    "MIN_TUNABLE_PARAMS",
    "ParamScale",
    "SPLITS",
    "SplitName",
    "TunableParamSpec",
    "load_manifest",
]
