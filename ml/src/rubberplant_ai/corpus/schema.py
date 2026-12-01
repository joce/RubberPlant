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
_SPLIT_LOCK_FILENAME_RE = re.compile(r"^splits\.v([1-9][0-9]*)\.lock\.json$")


def _reject_nonfinite_json_constant(constant: str) -> Any:
    raise ValueError(f"JSON non-finite numeric constant is forbidden: {constant!r}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = val
    return out


def _load_strict_json(path: Path) -> Any:
    raw_text = path.read_text(encoding="utf-8")
    return json.loads(
        raw_text,
        parse_constant=_reject_nonfinite_json_constant,
        object_pairs_hook=_reject_duplicate_json_keys,
    )


def _validate_split_version(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"split_version must be an integer >= 1, got {value!r}")
    return value


def split_lock_filename(split_version: int) -> str:
    """Return canonical split lockfile name (`splits.v<N>.lock.json`) for `split_version`."""
    ver = _validate_split_version(split_version)
    return f"splits.v{ver}.lock.json"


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


class SplitLock(BaseModel):
    """Authoritative `family_id -> split` lockfile schema (`corpus/splits.v<N>.lock.json`)."""

    model_config = ConfigDict(extra="forbid")

    split_version: int
    splits: dict[str, SplitName]

    @field_validator("split_version", mode="before")
    @classmethod
    def _check_split_version(cls, value: Any) -> int:
        return _validate_split_version(value)

    @field_validator("splits")
    @classmethod
    def _check_splits(cls, splits: dict[str, SplitName]) -> dict[str, SplitName]:
        if not splits:
            raise ValueError("splits mapping must be non-empty")
        for fid in splits:
            if FAMILY_ID_RE.fullmatch(fid) is None:
                raise ValueError(
                    f"invalid family_id {fid!r} in splits lockfile: expected lowercase snake_case "
                    f"matching {FAMILY_ID_RE.pattern}"
                )
        return splits

    @classmethod
    def from_manifest(cls, manifest: CorpusManifest) -> SplitLock:
        """Build a canonical `SplitLock` snapshot from a `CorpusManifest`."""
        return cls(
            split_version=manifest.split_version,
            splits={
                fam.family_id: fam.split
                for fam in sorted(manifest.families, key=lambda f: f.family_id)
            },
        )

    def to_json_text(self) -> str:
        """Serialize the lockfile deterministically with LF line endings."""
        payload = {
            "split_version": self.split_version,
            "splits": dict(sorted(self.splits.items())),
        }
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


class CorpusManifest(BaseModel):
    """Root schema for `corpus/manifest.json` (`split_version >= 1`)."""

    model_config = ConfigDict(extra="forbid")

    split_version: int
    families: list[FamilyEntry] = Field(default_factory=list)

    @field_validator("split_version", mode="before")
    @classmethod
    def _check_split_version(cls, value: Any) -> int:
        return _validate_split_version(value)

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
        """Verify stratified `>=4 train / 1 val / 1 test` counts per category."""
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
            if len(self.families) < expected_total:
                errors.append(
                    f"expected at least {expected_total} total families, got {len(self.families)}"
                )

        for cat, counts in sorted(by_cat.items()):
            for split, target in EXPECTED_PER_CATEGORY_SPLITS.items():
                actual = counts.get(split, 0)
                if allow_partial:
                    if split != "train" and actual > target:
                        errors.append(
                            f"category {cat!r} split {split!r} exceeds {target}: got {actual}"
                        )
                elif split == "train":
                    if actual < target:
                        errors.append(
                            f"category {cat!r} split {split!r} expected >= {target}, got {actual}"
                        )
                elif actual != target:
                    errors.append(
                        f"category {cat!r} split {split!r} expected {target}, got {actual}"
                    )

        return errors

    def check_split_lock(self, lock: SplitLock, *, fragment: bool = False) -> list[str]:
        """Verify existing family splits match `lock` and only `train` additions occur."""
        if self.split_version != lock.split_version:
            return [
                f"manifest split_version={self.split_version} does not match lockfile "
                f"split_version={lock.split_version}; expected "
                f"{split_lock_filename(self.split_version)!r}"
            ]

        errors: list[str] = []
        manifest_splits = {fam.family_id: fam.split for fam in self.families}

        for fid, locked_split in sorted(lock.splits.items()):
            if fid not in manifest_splits:
                if not fragment:
                    errors.append(
                        f"locked family {fid!r} (split={locked_split!r}) is missing from manifest"
                    )
            elif manifest_splits[fid] != locked_split:
                errors.append(
                    f"split immutability violation for {fid!r}: locked as {locked_split!r}, "
                    f"got {manifest_splits[fid]!r} (bump split_version and commit a new lockfile "
                    "if intentional)"
                )

        for fid, actual_split in sorted(manifest_splits.items()):
            if fid not in lock.splits and actual_split != "train":
                errors.append(
                    f"new unlocked family {fid!r} has split={actual_split!r}; only 'train' "
                    f"additions are permitted under locked split_version={lock.split_version}"
                )

        return errors


def load_manifest(path: Path) -> CorpusManifest:
    """Load and validate a `CorpusManifest` JSON file, rejecting non-finite constants."""
    payload = _load_strict_json(path)
    return CorpusManifest.model_validate(payload)


def load_split_lock(path: Path) -> SplitLock:
    """Load and validate a `SplitLock` JSON file and verify its versioned filename."""
    payload = _load_strict_json(path)
    lock = SplitLock.model_validate(payload)
    match = _SPLIT_LOCK_FILENAME_RE.fullmatch(path.name)
    if match is not None:
        expected_ver = int(match.group(1))
        if lock.split_version != expected_ver:
            raise ValueError(
                f"split lockfile {path.name!r} declares split_version={lock.split_version}, "
                f"expected {expected_ver}"
            )
    return lock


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
    "SplitLock",
    "SplitName",
    "TunableParamSpec",
    "load_manifest",
    "load_split_lock",
    "split_lock_filename",
]
