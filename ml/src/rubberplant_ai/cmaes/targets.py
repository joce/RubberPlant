"""Frozen synthetic CMA-ES target manifests and catalog thumbnail sheet builder (BP.4 v2 §5)."""

from __future__ import annotations

import json
import math
import random
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..agent import sanitize_task_id
from ..bench.schema import (
    StartersLock,
    compute_file_sha256,
    compute_text_sha256,
    load_starters_lock,
)
from ..corpus.let_params import scan_prelude
from ..corpus.schema import CATEGORIES, MAX_SAFE_SEED, CorpusManifest, FamilyEntry

_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
TargetSplit = Literal["val", "test"]


def _reject_nonfinite_json_constant(constant: str) -> Any:
    raise ValueError(f"JSON non-finite numeric constant is forbidden: {constant!r}")


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON key {key!r}")
        out[key] = val
    return out


def _validate_finite_float(value: Any, *, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number, got {type(value).__name__}")
    try:
        f = float(value)
    except OverflowError as exc:
        raise ValueError(f"{field_name} overflows float range: {value!r}") from exc
    if not math.isfinite(f):
        raise ValueError(f"{field_name} must be finite, got {value!r}")
    return 0.0 if f == 0.0 else f


def _validate_strict_int(value: Any, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an int, got {type(value).__name__}")
    return int(value)


def sample_synthetic_params(
    family: FamilyEntry,
    rng: random.Random,
    *,
    margin: float = 0.15,
    min_default_delta: float = 0.15,
    round_digits: int | None = None,
) -> dict[str, float]:
    """Deterministically sample a non-default parameter vector inside `[margin, 1-margin]^d`."""
    params: dict[str, float] = {}
    lo = margin
    hi = 1.0 - margin
    for name, spec in family.tunable_params.items():
        u_def = spec.to_unit(spec.default)
        chosen = rng.uniform(lo, hi)
        for _ in range(8):
            if abs(chosen - u_def) >= min_default_delta:
                break
            chosen = rng.uniform(lo, hi)
        val = spec.from_unit(chosen)
        if round_digits is not None:
            val = min(spec.max, max(spec.min, round(val, round_digits)))
        params[name] = 0.0 if val == 0.0 else val
    return params


class FrozenCmaesTarget(BaseModel):
    """One frozen synthetic ground-truth target for reproducible 4C CMA-ES evaluation."""

    model_config = ConfigDict(extra="forbid")

    item_id: str
    family_id: str
    category: str
    split: TargetSplit
    starter_path: str
    starter_sha256: str
    engine_seed: int = 0
    gt_params: dict[str, float] = Field(min_length=1)
    gt_azimuth_deg: float

    @field_validator("item_id")
    @classmethod
    def _check_item_id(cls, value: str) -> str:
        s = value.strip()
        if not s or sanitize_task_id(s) != s:
            raise ValueError(f"item_id must be a clean path-safe identifier, got {value!r}")
        return s

    @field_validator("family_id", "category")
    @classmethod
    def _check_non_empty(cls, value: str, info: Any) -> str:
        s = value.strip()
        if not s:
            raise ValueError(f"{info.field_name} must be non-empty")
        return s

    @field_validator("starter_path")
    @classmethod
    def _check_starter_path(cls, value: str) -> str:
        s = value.strip().replace("\\", "/")
        parts = s.split("/")
        if (
            not s
            or "\x00" in s
            or s.startswith("/")
            or s.endswith("/")
            or ":" in s
            or not s.endswith(".rp")
            or any(seg in ("", ".", "..") for seg in parts)
        ):
            raise ValueError(
                f"starter_path must be a canonical repo-relative .rp path, got {value!r}"
            )
        return s

    @field_validator("starter_sha256")
    @classmethod
    def _check_sha(cls, value: str) -> str:
        if not _SHA256_RE.fullmatch(value):
            raise ValueError(f"starter_sha256 must be 64 lowercase hex chars, got {value!r}")
        return value

    @field_validator("engine_seed", mode="before")
    @classmethod
    def _check_seed(cls, value: Any) -> int:
        seed = _validate_strict_int(value, field_name="engine_seed")
        if abs(seed) > MAX_SAFE_SEED:
            raise ValueError(
                f"engine_seed must satisfy |seed| <= {MAX_SAFE_SEED}, got {seed}"
            )
        return seed

    @field_validator("gt_azimuth_deg", mode="before")
    @classmethod
    def _check_azimuth(cls, value: Any) -> float:
        az = _validate_finite_float(value, field_name="gt_azimuth_deg")
        if not (0.0 <= az < 360.0):
            raise ValueError(f"gt_azimuth_deg must be in [0, 360), got {az!r}")
        return az

    @field_validator("gt_params", mode="before")
    @classmethod
    def _check_gt_params(cls, value: Any) -> dict[str, float]:
        if not isinstance(value, Mapping) or not value:
            raise ValueError("gt_params must be a non-empty object mapping param names to numbers")
        out: dict[str, float] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError(f"gt_params key must be a non-empty string, got {k!r}")
            out[k] = _validate_finite_float(v, field_name=f"gt_params[{k!r}]")
        return out


class FrozenCmaesTargetSet(BaseModel):
    """Frozen collection of synthetic 4C CMA-ES targets for a corpus split (`val` or `test`)."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    benchmark_version: Literal[2] = 2
    split: TargetSplit
    corpus_split_version: int = Field(default=2, ge=1)
    eval_seed: int
    targets: list[FrozenCmaesTarget] = Field(min_length=1)

    @field_validator(
        "schema_version", "benchmark_version", "corpus_split_version", "eval_seed", mode="before"
    )
    @classmethod
    def _check_ints(cls, value: Any, info: Any) -> int:
        return _validate_strict_int(value, field_name=str(info.field_name))

    @model_validator(mode="after")
    def _check_uniqueness_and_split(self) -> FrozenCmaesTargetSet:
        seen_ids: set[str] = set()
        for t in self.targets:
            if t.item_id in seen_ids:
                raise ValueError(f"duplicate item_id in targets file: {t.item_id!r}")
            seen_ids.add(t.item_id)
            if t.split != self.split:
                raise ValueError(
                    f"target {t.item_id!r} declares split={t.split!r}, "
                    f"expected suite split={self.split!r}"
                )
        return self


@dataclass(frozen=True, slots=True)
class ResolvedCmaesTarget:
    """Validated frozen target resolved to its corpus FamilyEntry and verified starter source."""

    target: FrozenCmaesTarget
    family: FamilyEntry
    starter_abs_path: Path
    base_source: str


def load_cmaes_targets_file(path: Path) -> tuple[FrozenCmaesTargetSet, str]:
    """Load and schema-validate a frozen CMA-ES targets JSON file plus its SHA-256."""
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"CMA-ES targets file not found: {resolved}")
    raw_text = resolved.read_text(encoding="utf-8")
    data = json.loads(
        raw_text,
        parse_constant=_reject_nonfinite_json_constant,
        object_pairs_hook=_reject_duplicate_json_keys,
    )
    target_set = FrozenCmaesTargetSet.model_validate(data)
    return target_set, compute_file_sha256(resolved)


def validate_cmaes_targets(
    target_set: FrozenCmaesTargetSet,
    *,
    manifest: CorpusManifest,
    repo_root: Path,
    starters_lock: StartersLock | None = None,
) -> list[ResolvedCmaesTarget]:
    """Verify frozen targets against corpus manifest, starter lockfile, hashes, and param boxes."""
    root = Path(repo_root).resolve()
    if target_set.corpus_split_version != manifest.split_version:
        raise ValueError(
            f"targets file corpus_split_version={target_set.corpus_split_version} "
            f"!= manifest split_version={manifest.split_version}"
        )

    eff_lock = starters_lock
    if eff_lock is None:
        default_lock_path = root / "benchmarks" / "v2" / "starters.lock.json"
        if default_lock_path.is_file():
            eff_lock = load_starters_lock(default_lock_path)
    if eff_lock is not None and eff_lock.corpus_split_version != manifest.split_version:
        raise ValueError(
            f"starters.lock.json corpus_split_version={eff_lock.corpus_split_version} "
            f"!= manifest split_version={manifest.split_version}"
        )

    by_id = {f.family_id: f for f in manifest.families}
    expected_origin = "corpus_val" if target_set.split == "val" else "corpus_test"
    expected_subdir = "smoke" if target_set.split == "val" else "full"
    expected_prefix = f"benchmarks/v2/starters/{expected_subdir}/"
    seen_starter_by_family: dict[str, Path] = {}
    resolved_list: list[ResolvedCmaesTarget] = []

    for target in target_set.targets:
        fam = by_id.get(target.family_id)
        if fam is None:
            raise ValueError(
                f"target {target.item_id!r} references unknown family_id {target.family_id!r}"
            )
        if fam.split != target_set.split:
            raise ValueError(
                f"target {target.item_id!r} family {fam.family_id!r} has manifest "
                f"split={fam.split!r} != {target_set.split!r}"
            )
        if fam.category != target.category:
            raise ValueError(
                f"target {target.item_id!r} category={target.category!r} "
                f"!= manifest category={fam.category!r}"
            )

        # Reject symlinks on the leaf starter AND every intermediate path component under root.
        cur_p = root
        for part in target.starter_path.split("/"):
            cur_p = cur_p / part
            if cur_p.is_symlink():
                raise ValueError(
                    f"target {target.item_id!r} starter path contains a symlink component: {cur_p}"
                )
        raw_sp = root / target.starter_path
        sp = raw_sp.resolve()
        if not sp.is_relative_to(root):
            raise ValueError(f"target {target.item_id!r} starter escapes repo root: {sp}")
        if not sp.is_file():
            raise FileNotFoundError(
                f"target {target.item_id!r} starter not found: {target.starter_path}"
            )
        rel_key = sp.relative_to(root).as_posix()
        if rel_key != target.starter_path:
            raise ValueError(
                f"target {target.item_id!r} starter_path {target.starter_path!r} "
                f"does not match canonical path {rel_key!r}"
            )
        if not rel_key.startswith(expected_prefix):
            raise ValueError(
                f"target {target.item_id!r} starter {rel_key!r} must live under "
                f"{expected_prefix!r} (never mutable corpus/)"
            )
        prev_sp = seen_starter_by_family.get(fam.family_id)
        if prev_sp is not None and prev_sp != sp:
            raise ValueError(
                f"target {target.item_id!r} conflicts with earlier starter_path for "
                f"family {fam.family_id!r}"
            )
        seen_starter_by_family[fam.family_id] = sp

        raw_bytes = sp.read_bytes()
        if b"\r" in raw_bytes or raw_bytes.startswith(b"\xef\xbb\xbf"):
            raise ValueError(
                f"target {target.item_id!r} starter {target.starter_path} "
                "must be LF UTF-8 without BOM"
            )
        src = raw_bytes.decode("utf-8")
        lets, includes = scan_prelude(src)
        if includes:
            raise ValueError(
                f"target {target.item_id!r} starter {target.starter_path} must have 0 includes"
            )
        actual_sha = compute_text_sha256(src)
        if actual_sha != target.starter_sha256:
            raise ValueError(
                f"target {target.item_id!r} starter sha256 mismatch: "
                f"disk={actual_sha[:12]} != target={target.starter_sha256[:12]}"
            )

        if eff_lock is not None:
            lock_entry = eff_lock.starters.get(rel_key)
            if lock_entry is None:
                raise ValueError(
                    f"target {target.item_id!r} starter {rel_key} "
                    "is missing from starters.lock.json"
                )
            if lock_entry.sha256 != actual_sha:
                raise ValueError(
                    f"target {target.item_id!r} starter sha256 disagrees with starters.lock.json"
                )
            if lock_entry.origin != expected_origin:
                raise ValueError(
                    f"target {target.item_id!r} starter origin={lock_entry.origin!r} "
                    f"!= expected {expected_origin!r}"
                )
            if lock_entry.source_family_id != fam.family_id:
                raise ValueError(
                    f"target {target.item_id!r} starter lock source_family_id="
                    f"{lock_entry.source_family_id!r} != {fam.family_id!r}"
                )

        expected_keys = set(fam.tunable_params.keys())
        got_keys = set(target.gt_params.keys())
        if got_keys != expected_keys:
            missing = sorted(expected_keys - got_keys)
            extra = sorted(got_keys - expected_keys)
            raise ValueError(
                f"target {target.item_id!r} gt_params keys mismatch "
                f"(missing={missing}, extra={extra})"
            )
        for pname, spec in fam.tunable_params.items():
            pval = target.gt_params[pname]
            if not (spec.min <= pval <= spec.max):
                raise ValueError(
                    f"target {target.item_id!r} gt_params[{pname!r}]={pval} "
                    f"outside [{spec.min}, {spec.max}]"
                )
            decl = lets.get(pname)
            if decl is None or not decl.is_numeric_literal or decl.value_span is None:
                raise ValueError(
                    f"target {target.item_id!r} starter {rel_key} is missing numeric-literal "
                    f"`let {pname}` required by gt_params"
                )

        resolved_list.append(
            ResolvedCmaesTarget(
                target=target,
                family=fam,
                starter_abs_path=sp,
                base_source=src,
            )
        )
    return resolved_list


def build_cmaes_targets_set(
    *,
    manifest: CorpusManifest,
    split: TargetSplit,
    eval_seed: int,
    starters_lock: StartersLock,
    repo_root: Path,
) -> FrozenCmaesTargetSet:
    """Deterministically build a frozen 4C target manifest for all families in `split`."""
    root = Path(repo_root).resolve()
    subdir = "smoke" if split == "val" else "full"
    fams = sorted(
        (f for f in manifest.families if f.split == split),
        key=lambda f: f.family_id,
    )
    if not fams:
        raise ValueError(f"no families found for split={split!r}")

    rng = random.Random(eval_seed)
    targets: list[FrozenCmaesTarget] = []
    for fam in fams:
        starter_rel = f"benchmarks/v2/starters/{subdir}/{fam.family_id}.rp"
        entry = starters_lock.starters.get(starter_rel)
        if entry is None:
            raise FileNotFoundError(
                f"locked starter missing for {split} family {fam.family_id!r}: {starter_rel}"
            )
        sp = (root / starter_rel).resolve()
        src = sp.read_text(encoding="utf-8")
        actual_sha = compute_text_sha256(src)
        if actual_sha != entry.sha256:
            raise ValueError(f"locked starter sha256 mismatch on disk for {starter_rel}")

        gt_params = sample_synthetic_params(fam, rng, round_digits=6)
        gt_az = round(rng.uniform(25.0, 335.0), 2)
        targets.append(
            FrozenCmaesTarget(
                item_id=fam.family_id,
                family_id=fam.family_id,
                category=fam.category,
                split=split,
                starter_path=starter_rel,
                starter_sha256=actual_sha,
                engine_seed=fam.default_seed,
                gt_params=gt_params,
                gt_azimuth_deg=gt_az,
            )
        )

    target_set = FrozenCmaesTargetSet(
        schema_version=1,
        benchmark_version=2,
        split=split,
        corpus_split_version=manifest.split_version,
        eval_seed=eval_seed,
        targets=targets,
    )
    validate_cmaes_targets(
        target_set,
        manifest=manifest,
        repo_root=root,
        starters_lock=starters_lock,
    )
    return target_set


def build_catalog_thumbnail_sheets(
    manifest: CorpusManifest,
    *,
    gallery_4pov_dir: Path,
    out_dir: Path,
    cols: int = 6,
    rows: int = 6,
    tile_size: int = 192,
) -> list[Path]:
    """Compose labeled FRONT-view catalog overview PNG sheets (zero split labels) for Stage 1."""
    if cols < 1 or rows < 1 or tile_size < 32:
        raise ValueError("cols, rows must be >= 1 and tile_size >= 32")

    # Map family_id -> 4pov image path (files are named `<NN>_<family_id>.webp`).
    img_by_family: dict[str, Path] = {}
    for p in sorted(Path(gallery_4pov_dir).glob("*.webp")):
        stem = p.stem
        parts = stem.split("_", 1)
        fid = parts[1] if len(parts) == 2 and parts[0].isdigit() else stem
        img_by_family[fid] = p

    by_cat: dict[str, list[FamilyEntry]] = {}
    for fam in manifest.families:
        by_cat.setdefault(fam.category, []).append(fam)
    ordered_cats = [c for c in CATEGORIES if c in by_cat] + [
        c for c in sorted(by_cat) if c not in CATEGORIES
    ]
    ordered_fams: list[FamilyEntry] = [
        fam for cat in ordered_cats for fam in sorted(by_cat[cat], key=lambda f: f.family_id)
    ]

    missing = [f.family_id for f in ordered_fams if f.family_id not in img_by_family]
    if missing:
        raise FileNotFoundError(
            f"missing 4pov gallery images in {gallery_4pov_dir} for: {', '.join(missing[:8])}"
        )

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    per_sheet = cols * rows
    pad = 6
    label_h = 20
    header_h = 28
    font = ImageFont.load_default()
    written: list[Path] = []

    total_sheets = (len(ordered_fams) + per_sheet - 1) // per_sheet
    for sheet_idx in range(total_sheets):
        chunk = ordered_fams[sheet_idx * per_sheet : (sheet_idx + 1) * per_sheet]
        used_rows = (len(chunk) + cols - 1) // cols
        canvas_w = pad + cols * (tile_size + pad)
        canvas_h = header_h + pad + used_rows * (label_h + tile_size + pad)
        canvas = Image.new("RGB", (canvas_w, canvas_h), (24, 28, 34))
        draw = ImageDraw.Draw(canvas)
        draw.text(
            (pad, 7),
            (
                f"RubberPlant Botanical Catalog - Sheet {sheet_idx + 1}/{total_sheets} "
                f"(FRONT views, {len(chunk)} families)"
            ),
            fill=(235, 240, 248),
            font=font,
        )

        for idx, fam in enumerate(chunk):
            r = idx // cols
            c = idx % cols
            x = pad + c * (tile_size + pad)
            y = header_h + pad + r * (label_h + tile_size + pad)

            draw.rectangle([x, y, x + tile_size - 1, y + label_h - 1], fill=(38, 45, 56))
            label = fam.family_id
            draw.text((x + 4, y + 4), label[:30], fill=(225, 234, 246), font=font)

            with Image.open(img_by_family[fam.family_id]) as raw_im:
                rgb = raw_im.convert("RGB")
                w, h = rgb.size
                # 4pov layout: top header bar (h - w px), then 2x2 quadrants; top-left is FRONT.
                top_bar = max(0, h - w)
                quad = min(w // 2, (h - top_bar) // 2)
                front_crop = rgb.crop((0, top_bar, quad, top_bar + quad))
                tile = front_crop.resize((tile_size, tile_size), Image.Resampling.LANCZOS)
                canvas.paste(tile, (x, y + label_h))

        sheet_path = out_dir / f"catalog_sheet_{sheet_idx + 1}.png"
        canvas.save(sheet_path, format="PNG", optimize=True)
        written.append(sheet_path)

    return written


__all__ = [
    "FrozenCmaesTarget",
    "FrozenCmaesTargetSet",
    "ResolvedCmaesTarget",
    "TargetSplit",
    "build_catalog_thumbnail_sheets",
    "build_cmaes_targets_set",
    "load_cmaes_targets_file",
    "sample_synthetic_params",
    "validate_cmaes_targets",
]
