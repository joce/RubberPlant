"""Shared fixed-camera framing and binary silhouette canopy metrics."""

from __future__ import annotations

import io
import math
from collections.abc import Sequence

import numpy as np
from PIL import Image

from .schema import CombineMode, SpreadMetric

_FOV_Y_DEG = 35.0
_FIT_PADDING = 1.15
_CLEARANCE_FRACTION = 0.02
_UNIT_BOX_HALF_EXTENT = 1.0 / math.sqrt(3.0)


def fit_distance(
    extent: Sequence[float],
    azimuth_deg: float,
    elevation_deg: float,
    *,
    aspect: float = 1.0,
    fov_y_deg: float = _FOV_Y_DEG,
    pad: float = _FIT_PADDING,
) -> float:
    """Analytical port of `RubberPlant.Viewer.Camera.fitDistance`."""
    if len(extent) != 3:
        raise ValueError(f"expected 3D extent, got len={len(extent)}")
    hx = 0.5 * float(extent[0])
    hy = 0.5 * float(extent[1])
    hz = 0.5 * float(extent[2])
    r = math.sqrt(hx * hx + hy * hy + hz * hz)
    if not math.isfinite(r) or r <= 0.0:
        hx = hy = hz = _UNIT_BOX_HALF_EXTENT
        r = 1.0

    az = math.radians(azimuth_deg)
    el = math.radians(elevation_deg)
    sin_az, cos_az = math.sin(az), math.cos(az)
    sin_el, cos_el = math.sin(el), math.cos(el)
    dir_v = (sin_az * cos_el, sin_el, cos_az * cos_el)
    right_v = (cos_az, 0.0, -sin_az)
    up_v = (
        dir_v[1] * right_v[2] - dir_v[2] * right_v[1],
        dir_v[2] * right_v[0] - dir_v[0] * right_v[2],
        dir_v[0] * right_v[1] - dir_v[1] * right_v[0],
    )

    ty = math.tan(math.radians(0.5 * fov_y_deg))
    tx = aspect * ty
    clearance = _CLEARANCE_FRACTION * r
    max_dist = 0.0
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            for sz in (-1.0, 1.0):
                cx, cy, cz = sx * hx, sy * hy, sz * hz
                xi = cx * right_v[0] + cy * right_v[1] + cz * right_v[2]
                yi = cx * up_v[0] + cy * up_v[1] + cz * up_v[2]
                zi = cx * dir_v[0] + cy * dir_v[1] + cz * dir_v[2]
                lateral = max(pad * abs(yi) / ty, pad * abs(xi) / tx)
                d = zi + max(lateral, clearance)
                if d > max_dist:
                    max_dist = d
    return max_dist


def shared_camera_distance(
    reference_extent: Sequence[float],
    views: Sequence[tuple[float, float]],
    *,
    camera_margin: float = 2.2,
) -> float:
    """Compute one fixed camera distance big enough for starter + wider candidates."""
    if not views:
        raise ValueError("views must be non-empty")
    return camera_margin * max(fit_distance(reference_extent, az, el) for az, el in views)


def decode_silhouette_mask(png_bytes: bytes) -> np.ndarray:
    """Decode viewer grayscale PNG into a 2D boolean foreground mask."""
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L") if img.mode != "L" else img
        return np.asarray(gray) > 0


def measure_band_widths(
    mask: np.ndarray,
    bands: Sequence[tuple[float, float]],
    *,
    spread_metric: SpreadMetric = "p90_p10",
) -> list[float]:
    """Measure visible horizontal spread across bottom-up normalized canopy height bands."""
    ys, _ = np.nonzero(mask)
    if len(ys) < 16:
        return [0.0 for _ in bands]

    if len(ys) >= 20:
        r_top = int(np.floor(np.percentile(ys, 1)))
        r_bot = int(np.ceil(np.percentile(ys, 99)))
    else:
        r_top = int(ys.min())
        r_bot = int(ys.max())
    span_h = max(1, r_bot - r_top)

    widths: list[float] = []
    for lo, hi in bands:
        row_hi = r_bot - int(round(lo * span_h))
        row_lo = r_bot - int(round(hi * span_h))
        row_lo = max(0, min(row_lo, row_hi))
        row_hi = min(mask.shape[0] - 1, max(row_lo, row_hi))
        sub = mask[row_lo : row_hi + 1]
        _, sx = np.nonzero(sub)
        if len(sx) < 8:
            widths.append(0.0)
            continue
        if spread_metric == "p90_p10":
            widths.append(float(np.percentile(sx, 90) - np.percentile(sx, 10)))
        else:
            spans = []
            for row in sub:
                cols = np.nonzero(row)[0]
                spans.append(int(cols[-1] - cols[0] + 1) if len(cols) > 0 else 0)
            widths.append(float(np.median(np.asarray(spans, dtype=float))))
    return widths


def combine_values(values: Sequence[float], mode: CombineMode) -> float:
    """Aggregate band or view measurements by `mean`, `min`, or `max`."""
    if not values:
        return 0.0
    if mode == "min":
        return float(min(values))
    if mode == "max":
        return float(max(values))
    return float(sum(values) / len(values))


def mask_iou_diff(mask_a: np.ndarray, mask_b: np.ndarray) -> float:
    """Return `1.0 - IoU` between two binary masks (0.0 if both are empty)."""
    if mask_a.shape != mask_b.shape:
        raise ValueError(f"mask shapes differ: {mask_a.shape} vs {mask_b.shape}")
    inter = int(np.logical_and(mask_a, mask_b).sum())
    union = int(np.logical_or(mask_a, mask_b).sum())
    if union == 0:
        return 0.0
    return 1.0 - (inter / union)


__all__ = [
    "combine_values",
    "decode_silhouette_mask",
    "fit_distance",
    "mask_iou_diff",
    "measure_band_widths",
    "shared_camera_distance",
]
