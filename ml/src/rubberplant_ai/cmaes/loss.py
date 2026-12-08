"""Canonical 2D silhouette framing, tiny-blob guard, and composite CMA-ES loss (BP.4 §7.2)."""

from __future__ import annotations

import io
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from PIL import Image
from scipy import ndimage

CANVAS_SIZE = 256
CANONICAL_PAD = 1.15
MIN_FOREGROUND_PIXELS = 16
DEATH_PENALTY_BASE = 10.0
CANVAS_DIAGONAL = CANVAS_SIZE * math.sqrt(2.0)
_SOFT_IOU_EPS = 1e-8
_NONFINITE_VIOLATION = 100.0
_MAX_VIOLATION = 1e6
_MAX_WEIGHT_SUM = 1e6

MS_IOU_SCALES: tuple[tuple[int, float], ...] = (
    (256, 0.45),
    (64, 0.35),
    (16, 0.20),
)


@dataclass(frozen=True, slots=True)
class LossWeights:
    """Weights for the composite objective L = w_iou*L_ms-IoU + w_dt*L_DT + w_prop*L_2D-prop."""

    iou: float = 0.50
    dt: float = 0.35
    prop: float = 0.15

    def __post_init__(self) -> None:
        for name, val in (("iou", self.iou), ("dt", self.dt), ("prop", self.prop)):
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"loss weight {name!r} must be a number, got {type(val).__name__}")
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"loss weight {name!r} must be finite and >= 0, got {val!r}")
        total_w = self.iou + self.dt + self.prop
        if total_w <= 0.0:
            raise ValueError("at least one loss weight must be > 0")
        if not math.isfinite(total_w) or total_w > _MAX_WEIGHT_SUM:
            raise ValueError(f"sum of loss weights must be <= {_MAX_WEIGHT_SUM:g}, got {total_w!r}")

    def death_penalty_base(self, *, size: int = CANVAS_SIZE) -> float:
        """Finite death-penalty floor guaranteed strictly above any valid loss for these weights."""
        max_prop = 2.0 * math.log(max(2, int(size))) + 1.0 + math.sqrt(2.0)
        max_valid = self.iou + self.dt + self.prop * max_prop
        # Keep exact DEATH_PENALTY_BASE (10.0) for standard weights while scaling up for large ones.
        return max(DEATH_PENALTY_BASE, math.ceil(max_valid + 1.0))

    def to_dict(self) -> dict[str, float]:
        return {"iou": self.iou, "dt": self.dt, "prop": self.prop}

    @classmethod
    def parse(cls, text: str) -> LossWeights:
        """Parse comma-separated `w_iou,w_dt,w_prop` string."""
        parts = [p.strip() for p in text.split(",")]
        if len(parts) != 3:
            raise ValueError(f"expected 3 comma-separated weights (iou,dt,prop), got {text!r}")
        return cls(iou=float(parts[0]), dt=float(parts[1]), prop=float(parts[2]))


@dataclass(frozen=True, slots=True)
class MaskProportions:
    """2D morphology proportions measured on a canonical `256x256` binary silhouette."""

    aspect_ratio: float
    fill: float
    centroid_x: float
    centroid_y: float

    def to_dict(self) -> dict[str, float]:
        return {
            "aspect_ratio": self.aspect_ratio,
            "fill": self.fill,
            "centroid_x": self.centroid_x,
            "centroid_y": self.centroid_y,
        }


@dataclass(frozen=True, slots=True)
class LossBreakdown:
    """Detailed scalar loss and diagnostic metrics for one silhouette evaluation."""

    total: float
    ms_iou: float
    dt: float
    prop: float
    canonical_iou: float
    raw_fg_pixels: int
    is_penalty: bool = False
    penalty_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "ms_iou": self.ms_iou,
            "dt": self.dt,
            "prop": self.prop,
            "canonical_iou": self.canonical_iou,
            "raw_fg_pixels": self.raw_fg_pixels,
            "is_penalty": self.is_penalty,
            "penalty_reason": self.penalty_reason,
        }


@dataclass(frozen=True, slots=True)
class PreparedTarget:
    """Precomputed canonical target mask, pooled grids, EDT, and 2D proportions."""

    size: int
    pad: float
    raw_fg_pixels: int
    canonical_mask: np.ndarray  # float32 in {0.0, 1.0}, shape (size, size)
    canonical_bool: np.ndarray  # bool, shape (size, size)
    pooled_grids: tuple[tuple[int, float, np.ndarray], ...]
    edt: np.ndarray  # float64 EDT on ~canonical_bool
    proportions: MaskProportions

    @classmethod
    def from_mask(
        cls,
        mask: np.ndarray,
        *,
        size: int = CANVAS_SIZE,
        pad: float = CANONICAL_PAD,
        scales: Sequence[tuple[int, float]] = MS_IOU_SCALES,
    ) -> PreparedTarget:
        norm = normalize_binary_mask(mask)
        raw_fg = int(np.count_nonzero(norm))
        if raw_fg == 0:
            raise ValueError("target mask contains 0 foreground pixels")
        canonical = canonicalize_mask(norm, size=size, pad=pad)
        canonical_bool = canonical > 0.5
        if not np.any(canonical_bool):
            raise ValueError("canonicalized target mask contains 0 foreground pixels")
        pooled = _precompute_pooled_grids(canonical, scales=scales)
        edt = np.asarray(ndimage.distance_transform_edt(~canonical_bool), dtype=np.float64)
        props = compute_proportions(canonical_bool)
        return cls(
            size=size,
            pad=pad,
            raw_fg_pixels=raw_fg,
            canonical_mask=canonical,
            canonical_bool=canonical_bool,
            pooled_grids=pooled,
            edt=edt,
            proportions=props,
        )

    @classmethod
    def from_png(
        cls,
        png_bytes: bytes,
        *,
        size: int = CANVAS_SIZE,
        pad: float = CANONICAL_PAD,
        scales: Sequence[tuple[int, float]] = MS_IOU_SCALES,
    ) -> PreparedTarget:
        return cls.from_mask(
            decode_silhouette_png(png_bytes),
            size=size,
            pad=pad,
            scales=scales,
        )


def normalize_binary_mask(mask: np.ndarray) -> np.ndarray:
    """Normalize a 2D bool, `{0, 255}` uint8, or `{0.0, 1.0}` float mask to float32 `{0, 1}`."""
    arr = np.asarray(mask)
    if arr.ndim != 2 or arr.shape[0] == 0 or arr.shape[1] == 0:
        raise ValueError(f"expected non-empty 2D mask, got shape {arr.shape}")
    if arr.dtype == np.bool_:
        return arr.astype(np.float32)
    if np.issubdtype(arr.dtype, np.floating):
        if not np.all(np.isfinite(arr)):
            raise ValueError("mask contains non-finite float values")
        return (arr > 0.5).astype(np.float32)
    return (arr > 0).astype(np.float32)


def decode_silhouette_png(png_bytes: bytes) -> np.ndarray:
    """Decode a grayscale silhouette PNG (`{0, 255}`) into a float32 `{0.0, 1.0}` 2D array."""
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L") if img.mode != "L" else img
        arr = np.asarray(gray, dtype=np.uint8)
    return (arr > 0).astype(np.float32)


def canonicalize_mask(
    mask: np.ndarray,
    *,
    size: int = CANVAS_SIZE,
    pad: float = CANONICAL_PAD,
) -> np.ndarray:
    """Crop to tight foreground bbox and pad/resize into `size x size` (`pad=1.15`)."""
    if size < 16 or size % 16 != 0:
        raise ValueError(f"canonical canvas size must be a positive multiple of 16, got {size}")
    if not math.isfinite(pad) or pad < 1.0:
        raise ValueError(f"pad must be finite and >= 1.0, got {pad!r}")

    norm = normalize_binary_mask(mask)
    ys, xs = np.nonzero(norm > 0.5)
    if ys.size == 0:
        raise ValueError("cannot canonicalize an empty foreground mask")

    y0 = int(ys.min())
    y1 = int(ys.max())
    x0 = int(xs.min())
    x1 = int(xs.max())

    crop = (norm[y0 : y1 + 1, x0 : x1 + 1] > 0.5).astype(np.uint8) * 255
    bh, bw = crop.shape
    avail = size / pad
    scale = avail / float(max(bw, bh))
    new_w = max(1, min(size, int(round(bw * scale))))
    new_h = max(1, min(size, int(round(bh * scale))))

    crop_img = Image.fromarray(crop, mode="L")
    resized = crop_img.resize((new_w, new_h), Image.Resampling.NEAREST)
    resized_arr = (np.asarray(resized, dtype=np.uint8) > 0).astype(np.float32)

    canvas = np.zeros((size, size), dtype=np.float32)
    ox = (size - new_w) // 2
    oy = (size - new_h) // 2
    canvas[oy : oy + new_h, ox : ox + new_w] = resized_arr
    return canvas


def _precompute_pooled_grids(
    canonical_mask: np.ndarray,
    *,
    scales: Sequence[tuple[int, float]] = MS_IOU_SCALES,
) -> tuple[tuple[int, float, np.ndarray], ...]:
    size = canonical_mask.shape[0]
    if canonical_mask.shape != (size, size):
        raise ValueError(f"expected square canonical mask, got {canonical_mask.shape}")
    if not scales:
        raise ValueError("scales must be non-empty")

    f64 = canonical_mask.astype(np.float64, copy=False)
    out: list[tuple[int, float, np.ndarray]] = []
    for res, weight in scales:
        if res <= 0 or size % res != 0:
            raise ValueError(f"scale {res} does not evenly divide canvas size {size}")
        if not math.isfinite(weight) or weight < 0.0:
            raise ValueError(f"invalid scale weight {weight!r} for scale {res}")
        if res == size:
            grid = f64
        else:
            factor = size // res
            grid = f64.reshape(res, factor, res, factor).mean(axis=(1, 3))
        out.append((res, float(weight), grid))
    return tuple(out)


def compute_proportions(canonical_bool: np.ndarray) -> MaskProportions:
    """Compute tight-bbox aspect ratio, fill density, and normalized centroid on canonical grid."""
    size = canonical_bool.shape[0]
    if canonical_bool.shape != (size, size) or size < 2:
        raise ValueError(f"expected square canvas >= 2x2, got {canonical_bool.shape}")
    ys, xs = np.nonzero(canonical_bool)
    if ys.size == 0:
        raise ValueError("cannot compute proportions on an empty mask")

    bw = int(xs.max()) - int(xs.min()) + 1
    bh = int(ys.max()) - int(ys.min()) + 1
    fg = int(ys.size)
    denom = float(size - 1)
    return MaskProportions(
        aspect_ratio=float(bw) / float(bh),
        fill=float(fg) / float(bw * bh),
        centroid_x=float(xs.mean()) / denom,
        centroid_y=float(ys.mean()) / denom,
    )


def compute_bound_violation(u_bounded: Sequence[float]) -> float:
    """Compute finite non-negative `[0, 1]` box violation over bounded coordinates only."""
    violation = 0.0
    for val in u_bounded:
        f = float(val)
        if not math.isfinite(f):
            violation += _NONFINITE_VIOLATION
        elif f < 0.0:
            violation += -f
        elif f > 1.0:
            violation += f - 1.0
    return min(_MAX_VIOLATION, violation)


def death_penalty(
    u_bounded: Sequence[float] = (),
    *,
    base: float = DEATH_PENALTY_BASE,
    reason: str = "failure",
    raw_fg_pixels: int = 0,
) -> LossBreakdown:
    """Construct a finite death-penalty `LossBreakdown` (`10.0 + bound_violation`)."""
    violation = compute_bound_violation(u_bounded)
    total = float(base) + violation
    if not math.isfinite(total):
        total = float(DEATH_PENALTY_BASE) + _MAX_VIOLATION
    return LossBreakdown(
        total=total,
        ms_iou=1.0,
        dt=1.0,
        prop=0.0,
        canonical_iou=0.0,
        raw_fg_pixels=max(0, int(raw_fg_pixels)),
        is_penalty=True,
        penalty_reason=reason,
    )


def compute_loss(
    target: PreparedTarget,
    candidate_mask: np.ndarray,
    *,
    weights: LossWeights | None = None,
    min_fg_pixels: int = MIN_FOREGROUND_PIXELS,
    u_bounded: Sequence[float] = (),
) -> LossBreakdown:
    """Compute composite silhouette loss between `target` and raw `candidate_mask`."""
    w = LossWeights() if weights is None else weights
    penalty_base = w.death_penalty_base(size=target.size)
    norm_cand = normalize_binary_mask(candidate_mask)
    raw_fg = int(np.count_nonzero(norm_cand))
    if raw_fg < min_fg_pixels:
        return death_penalty(
            u_bounded,
            base=penalty_base,
            reason=f"tiny_foreground({raw_fg}<{min_fg_pixels})",
            raw_fg_pixels=raw_fg,
        )

    cand_canon = canonicalize_mask(norm_cand, size=target.size, pad=target.pad)
    cand_bool = cand_canon > 0.5
    if not np.any(cand_bool):
        return death_penalty(
            u_bounded,
            base=penalty_base,
            reason="empty_canonical_foreground",
            raw_fg_pixels=raw_fg,
        )

    # 1. Exact binary canonical IoU at full resolution
    inter_bin = int(np.logical_and(cand_bool, target.canonical_bool).sum())
    union_bin = int(np.logical_or(cand_bool, target.canonical_bool).sum())
    canonical_iou = float(inter_bin) / float(union_bin) if union_bin > 0 else 0.0

    # 2. Multi-scale area-average pooled soft IoU
    cand_f64 = cand_canon.astype(np.float64, copy=False)
    l_ms_iou = 0.0
    for res, alpha_s, target_grid in target.pooled_grids:
        if res == target.size:
            cand_grid = cand_f64
        else:
            factor = target.size // res
            cand_grid = cand_f64.reshape(res, factor, res, factor).mean(axis=(1, 3))
        inter = float(np.minimum(cand_grid, target_grid).sum())
        union = float(np.maximum(cand_grid, target_grid).sum())
        soft_iou = (inter + _SOFT_IOU_EPS) / (union + _SOFT_IOU_EPS)
        l_ms_iou += alpha_s * (1.0 - soft_iou)

    # 3. Normalized bidirectional distance transform (Chamfer)
    cand_edt = np.asarray(ndimage.distance_transform_edt(~cand_bool), dtype=np.float64)
    d_c_to_t = float(target.edt[cand_bool].mean())
    d_t_to_c = float(cand_edt[target.canonical_bool].mean())
    diag = float(target.size) * math.sqrt(2.0)
    l_dt = 0.5 * (d_c_to_t + d_t_to_c) / diag

    # 4. 2D morphology proportions (strictly symmetric log-ratio difference)
    c_props = compute_proportions(cand_bool)
    t_props = target.proportions
    l_prop = (
        abs(math.log(c_props.aspect_ratio) - math.log(t_props.aspect_ratio))
        + abs(c_props.fill - t_props.fill)
        + math.hypot(
            c_props.centroid_x - t_props.centroid_x,
            c_props.centroid_y - t_props.centroid_y,
        )
    )

    total = w.iou * l_ms_iou + w.dt * l_dt + w.prop * l_prop
    if not math.isfinite(total):
        return death_penalty(
            u_bounded,
            base=penalty_base,
            reason="nonfinite_loss",
            raw_fg_pixels=raw_fg,
        )

    return LossBreakdown(
        total=float(total),
        ms_iou=float(l_ms_iou),
        dt=float(l_dt),
        prop=float(l_prop),
        canonical_iou=float(canonical_iou),
        raw_fg_pixels=raw_fg,
        is_penalty=False,
        penalty_reason=None,
    )


def compute_mask_pair_loss(
    mask_a: np.ndarray,
    mask_b: np.ndarray,
    *,
    weights: LossWeights | None = None,
    min_fg_pixels: int = MIN_FOREGROUND_PIXELS,
    size: int = CANVAS_SIZE,
    pad: float = CANONICAL_PAD,
) -> LossBreakdown:
    """Convenience helper computing symmetric composite loss between two raw masks."""
    target = PreparedTarget.from_mask(mask_a, size=size, pad=pad)
    return compute_loss(target, mask_b, weights=weights, min_fg_pixels=min_fg_pixels)


__all__ = [
    "CANONICAL_PAD",
    "CANVAS_DIAGONAL",
    "CANVAS_SIZE",
    "DEATH_PENALTY_BASE",
    "LossBreakdown",
    "LossWeights",
    "MIN_FOREGROUND_PIXELS",
    "MS_IOU_SCALES",
    "MaskProportions",
    "PreparedTarget",
    "canonicalize_mask",
    "compute_bound_violation",
    "compute_loss",
    "compute_mask_pair_loss",
    "compute_proportions",
    "death_penalty",
    "decode_silhouette_png",
    "normalize_binary_mask",
]
