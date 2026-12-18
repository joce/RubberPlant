"""Hardened deterministic assertion engine for BP.4 benchmarks."""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..bridge import CliWorker, ExecutionBudget, ViewerWorker
from .schema import (
    AssertionRole,
    BenchmarkTask,
    BranchOrderGrowthAssertion,
    EditPreservationAssertion,
    MultiSeedDistinctAssertion,
    QueryBoundaryResponseAssertion,
    SilhouetteBandRatioAssertion,
    SilhouetteWidthRatioAssertion,
    SourceContainsTokenAssertion,
    StatsDeltaVsStarterAssertion,
    StatsRangeAssertion,
    StatsRatioVsStarterAssertion,
)
from .silhouette import (
    combine_values,
    decode_silhouette_mask,
    fit_distance,
    mask_iou_diff,
    measure_band_widths,
    shared_camera_distance,
)
from .source_analysis import check_token_usage, inject_axiom_prefix

_STEP_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+)\])?$")
_WARNING_CODE_RE = re.compile(r"\bwarning\s+(RP03\d\d)\b")


@dataclass(frozen=True, slots=True)
class AssertionOutcome:
    """Result of evaluating a single task assertion."""

    kind: str
    role: AssertionRole
    passed: bool
    summary: str
    measured: Any = None
    expected: Any = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "role": self.role,
            "passed": self.passed,
            "summary": self.summary,
            "measured": _json_safe(self.measured),
            "expected": _json_safe(self.expected),
            "details": _json_safe(self.details),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AssertionOutcome:
        return cls(
            kind=str(data["kind"]),
            role=data["role"],
            passed=bool(data["passed"]),
            summary=str(data["summary"]),
            measured=data.get("measured"),
            expected=data.get("expected"),
            details=dict(data.get("details") or {}),
        )


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _as_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _total_primitives(geom: Mapping[str, Any]) -> int:
    total = 0
    for key in ("segment_count", "polygon_count", "gc_count", "surface_count"):
        v = geom.get(key, 0)
        if isinstance(v, int) and not isinstance(v, bool):
            total += v
    return total


def _foliage_primitives(geom: Mapping[str, Any]) -> int:
    total = 0
    for key in ("polygon_count", "gc_count", "surface_count"):
        v = geom.get(key, 0)
        if isinstance(v, int) and not isinstance(v, bool):
            total += v
    return total


def _axial_segment_count(stats: Mapping[str, Any]) -> int | None:
    """Total axial segment + GC span count summed across `geometry.branch_order`."""
    geom = stats.get("geometry")
    if not isinstance(geom, Mapping):
        return None
    bos = geom.get("branch_order")
    if not isinstance(bos, list):
        return None
    total = 0
    for entry in bos:
        if not isinstance(entry, Mapping):
            continue
        seg = entry.get("segment_count", 0)
        if isinstance(seg, int) and not isinstance(seg, bool):
            total += seg
    return total


def resolve_metric(stats: Mapping[str, Any], path: str) -> float | None:
    """Resolve a dotted/indexed metric path or virtual geometry metric from `stats`."""
    if path == "geometry.total_primitives":
        geom = stats.get("geometry")
        return float(_total_primitives(geom)) if isinstance(geom, Mapping) else None
    if path == "geometry.foliage_primitives":
        geom = stats.get("geometry")
        return float(_foliage_primitives(geom)) if isinstance(geom, Mapping) else None
    if path == "geometry.axial_segment_count":
        axial = _axial_segment_count(stats)
        return float(axial) if axial is not None else None
    if path == "geometry.lean_magnitude":
        geom = stats.get("geometry")
        if not isinstance(geom, Mapping):
            return None
        lean = geom.get("lean")
        if not isinstance(lean, (list, tuple)) or len(lean) != 2:
            return None
        lx, lz = _as_finite_float(lean[0]), _as_finite_float(lean[1])
        if lx is None or lz is None:
            return None
        return math.hypot(lx, lz)

    cur: Any = stats
    parts = path.split(".")
    for idx, part in enumerate(parts):
        if part == "length" and idx == len(parts) - 1:
            if isinstance(cur, (list, tuple)):
                return float(len(cur))
            return None
        m = _STEP_RE.match(part)
        if m is None or not isinstance(cur, Mapping):
            return None
        key, arr_idx = m.group(1), m.group(2)
        if key not in cur:
            return None
        cur = cur[key]
        if arr_idx is not None:
            if not isinstance(cur, (list, tuple)):
                return None
            i = int(arr_idx)
            if i < 0 or i >= len(cur):
                return None
            cur = cur[i]
    return _as_finite_float(cur)


def _branch_order_map(stats: Mapping[str, Any]) -> dict[int, dict[str, float]]:
    geom = stats.get("geometry")
    if not isinstance(geom, Mapping):
        return {}
    bos = geom.get("branch_order")
    if not isinstance(bos, list):
        return {}
    out: dict[int, dict[str, float]] = {}
    for entry in bos:
        if not isinstance(entry, Mapping):
            continue
        order = entry.get("order")
        if isinstance(order, bool) or not isinstance(order, int):
            continue
        seg = entry.get("segment_count", 0)
        poly = entry.get("polygon_count", 0)
        length = _as_finite_float(entry.get("total_length")) or 0.0
        out[order] = {
            "segment_count": float(
                seg if isinstance(seg, int) and not isinstance(seg, bool) else 0
            ),
            "polygon_count": float(
                poly if isinstance(poly, int) and not isinstance(poly, bool) else 0
            ),
            "total_length": length,
        }
    return out


@dataclass
class SilhouetteCache:
    """Per-starter cache of rendered binary masks keyed by `(az, el, dist_key, size)`."""

    masks: dict[tuple[float, float, str, int], np.ndarray] = field(default_factory=dict)


def _render_masks(
    viewer: ViewerWorker,
    *,
    source: str,
    base_dir: Path,
    seed: int,
    budget: ExecutionBudget,
    requests: list[tuple[float, float, float | None, int]],
    cache: SilhouetteCache | None = None,
) -> dict[tuple[float, float, str, int], np.ndarray]:
    """Load `source` once on `viewer` and render any uncached silhouette `(az, el, dist, size)`."""
    out: dict[tuple[float, float, str, int], np.ndarray] = {}
    pending: list[tuple[float, float, float | None, str, int]] = []

    for az, el, dist, size in requests:
        dist_key = "fit" if dist is None else f"{dist:.6f}"
        key = (float(az), float(el), dist_key, int(size))
        if cache is not None and key in cache.masks:
            out[key] = cache.masks[key]
        elif key not in out:
            pending.append((float(az), float(el), dist, dist_key, int(size)))

    if not pending:
        return out

    load_resp = viewer.load(
        source=source,
        base_dir=base_dir,
        args=["--seed", str(seed)],
        budget=budget,
    )
    if not load_resp.ok:
        raise RuntimeError(f"viewer load failed: {load_resp.stderr.strip()}")

    for az, el, _dist, dist_key, size in pending:
        key = (az, el, dist_key, size)
        cam_arg = f"{az:g},{el:g},{dist_key}"
        sil_resp = viewer.silhouette(inline_png=True, size=size, camera=cam_arg)
        if not sil_resp.ok or not sil_resp.png_bytes:
            raise RuntimeError(f"viewer silhouette({cam_arg}) failed: {sil_resp.stderr.strip()}")
        mask = decode_silhouette_mask(sil_resp.png_bytes)
        out[key] = mask
        if cache is not None:
            cache.masks[key] = mask
    return out


def _eval_stats_range(a: StatsRangeAssertion, stats: Mapping[str, Any]) -> AssertionOutcome:
    val = resolve_metric(stats, a.metric)
    expected = {"min": a.min, "max": a.max}
    if val is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"{a.metric} is missing or non-finite",
            measured=None,
            expected=expected,
        )
    ok = True
    if a.min is not None and val < a.min:
        ok = False
    if a.max is not None and val > a.max:
        ok = False
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=f"{a.metric}={val:.4g}",
        measured=val,
        expected=expected,
    )


def _eval_stats_ratio(
    a: StatsRatioVsStarterAssertion,
    cand_stats: Mapping[str, Any],
    starter_stats: Mapping[str, Any] | None,
) -> AssertionOutcome:
    expected = {"min_ratio": a.min_ratio, "max_ratio": a.max_ratio}
    if starter_stats is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"{a.metric}: starter_stats unavailable",
            expected=expected,
        )
    c_val = resolve_metric(cand_stats, a.metric)
    s_val = resolve_metric(starter_stats, a.metric)
    if c_val is None or s_val is None or abs(s_val) <= 1e-12:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"{a.metric}: invalid values (cand={c_val}, starter={s_val})",
            measured={"cand": c_val, "starter": s_val},
            expected=expected,
        )
    ratio = c_val / s_val
    ok = True
    if a.min_ratio is not None and ratio < a.min_ratio:
        ok = False
    if a.max_ratio is not None and ratio > a.max_ratio:
        ok = False
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=f"{a.metric} ratio={ratio:.3f} ({s_val:.3g} -> {c_val:.3g})",
        measured={"ratio": ratio, "cand": c_val, "starter": s_val},
        expected=expected,
    )


def _eval_stats_delta(
    a: StatsDeltaVsStarterAssertion,
    cand_stats: Mapping[str, Any],
    starter_stats: Mapping[str, Any] | None,
) -> AssertionOutcome:
    expected = {"min_delta": a.min_delta, "max_delta": a.max_delta}
    if starter_stats is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"{a.metric}: starter_stats unavailable",
            expected=expected,
        )
    c_val = resolve_metric(cand_stats, a.metric)
    s_val = resolve_metric(starter_stats, a.metric)
    if c_val is None or s_val is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"{a.metric}: missing value (cand={c_val}, starter={s_val})",
            measured={"cand": c_val, "starter": s_val},
            expected=expected,
        )
    delta = c_val - s_val
    ok = True
    if a.min_delta is not None and delta < a.min_delta:
        ok = False
    if a.max_delta is not None and delta > a.max_delta:
        ok = False
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=f"{a.metric} delta={delta:+.3g} ({s_val:.3g} -> {c_val:.3g})",
        measured={"delta": delta, "cand": c_val, "starter": s_val},
        expected=expected,
    )


def _eval_source_token(
    a: SourceContainsTokenAssertion,
    candidate_source: str,
    candidate_stats: Mapping[str, Any],
) -> AssertionOutcome:
    ok, reason = check_token_usage(
        candidate_source,
        a.token,
        stats=candidate_stats,
        require_used=a.require_used,
    )
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=reason,
        measured={"found_and_used": ok},
        expected={"token": a.token, "require_used": a.require_used},
    )


def _eval_silhouette_width_ratio(
    a: SilhouetteWidthRatioAssertion,
    *,
    starter_stats: Mapping[str, Any] | None,
    starter_masks: dict[tuple[float, float, str, int], np.ndarray],
    cand_masks: dict[tuple[float, float, str, int], np.ndarray],
) -> AssertionOutcome:
    expected = {"min_ratio": a.min_ratio, "max_ratio": a.max_ratio}
    if starter_stats is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="starter_stats unavailable for silhouette comparison",
            expected=expected,
        )
    s_geom = starter_stats.get("geometry")
    s_bbox = s_geom.get("bbox") if isinstance(s_geom, Mapping) else None
    s_extent = s_bbox.get("extent") if isinstance(s_bbox, Mapping) else None
    if not isinstance(s_extent, list) or len(s_extent) != 3:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="starter bbox.extent unavailable",
            expected=expected,
        )

    dist = shared_camera_distance(s_extent, a.views, camera_margin=a.camera_margin)
    dist_key = f"{dist:.6f}"
    view_ratios: list[float] = []
    per_view_details: list[dict[str, Any]] = []

    for az, el in a.views:
        key = (float(az), float(el), dist_key, a.size)
        s_mask = starter_masks.get(key)
        c_mask = cand_masks.get(key)
        if s_mask is None or c_mask is None:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=f"missing silhouette render for view ({az}, {el})",
                expected=expected,
            )
        s_widths = measure_band_widths(s_mask, a.bands, spread_metric=a.spread_metric)
        c_widths = measure_band_widths(c_mask, a.bands, spread_metric=a.spread_metric)
        s_agg = combine_values(s_widths, a.combine_bands)
        c_agg = combine_values(c_widths, a.combine_bands)
        if s_agg <= 1.0:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=f"starter silhouette too narrow in view ({az}, {el}): {s_agg:.2f}px",
                expected=expected,
            )
        ratio = c_agg / s_agg
        view_ratios.append(ratio)
        per_view_details.append(
            {
                "view": [az, el],
                "starter_band_widths": [round(v, 2) for v in s_widths],
                "cand_band_widths": [round(v, 2) for v in c_widths],
                "ratio": round(ratio, 4),
            }
        )

    agg_ratio = combine_values(view_ratios, a.combine_views)
    ok = True
    if a.min_ratio is not None and agg_ratio < a.min_ratio:
        ok = False
    if a.max_ratio is not None and agg_ratio > a.max_ratio:
        ok = False
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=f"visible canopy silhouette width ratio={agg_ratio:.3f}",
        measured=agg_ratio,
        expected=expected,
        details={"shared_dist": round(dist, 4), "views": per_view_details},
    )


def _eval_silhouette_band_ratio(
    a: SilhouetteBandRatioAssertion,
    *,
    cand_masks: dict[tuple[float, float, str, int], np.ndarray],
) -> AssertionOutcome:
    expected = {
        "min_ratio": a.min_ratio,
        "max_ratio": a.max_ratio,
        "upper_band": list(a.upper_band),
        "lower_band": list(a.lower_band),
    }
    ratios: list[float] = []
    per_view: list[dict[str, Any]] = []
    for az, el in a.views:
        key = (float(az), float(el), "fit", a.size)
        mask = cand_masks.get(key)
        if mask is None:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=f"missing silhouette render for view ({az}, {el})",
                expected=expected,
            )
        widths = measure_band_widths(
            mask, [a.upper_band, a.lower_band], spread_metric=a.spread_metric
        )
        w_up, w_lo = widths[0], widths[1]
        min_up = (
            a.min_upper_width_px if a.min_upper_width_px is not None else a.min_visible_width_px
        )
        min_lo = (
            a.min_lower_width_px if a.min_lower_width_px is not None else a.min_visible_width_px
        )
        if w_up < min_up or w_lo < min_lo:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=(
                    f"silhouette band too thin in view ({az}, {el}): "
                    f"upper={w_up:.1f}px, lower={w_lo:.1f}px"
                ),
                measured={"upper_px": w_up, "lower_px": w_lo},
                expected=expected,
            )
        ratio = w_up / max(w_lo, a.min_denominator_px)
        ratios.append(ratio)
        per_view.append(
            {
                "view": [az, el],
                "upper_px": round(w_up, 2),
                "lower_px": round(w_lo, 2),
                "ratio": round(ratio, 4),
            }
        )

    agg = combine_values(ratios, a.combine_views)
    ok = True
    if a.min_ratio is not None and agg < a.min_ratio:
        ok = False
    if a.max_ratio is not None and agg > a.max_ratio:
        ok = False
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=f"silhouette upper/lower band ratio={agg:.3f}",
        measured=agg,
        expected=expected,
        details={"views": per_view},
    )


def _eval_branch_order_growth(
    a: BranchOrderGrowthAssertion,
    cand_stats: Mapping[str, Any],
    starter_stats: Mapping[str, Any] | None,
) -> AssertionOutcome:
    c_geom = cand_stats.get("geometry")
    if not isinstance(c_geom, Mapping):
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="candidate geometry stats missing",
        )
    c_bo = _branch_order_map(cand_stats)
    c_total_len = _as_finite_float(c_geom.get("total_segment_length")) or 0.0
    c_seg_count = int(c_geom.get("segment_count", 0) or 0)
    c_bbox = c_geom.get("bbox") if isinstance(c_geom.get("bbox"), Mapping) else {}
    c_ext = c_bbox.get("extent") if isinstance(c_bbox.get("extent"), list) else [0.0, 0.0, 0.0]
    c_height = _as_finite_float(c_geom.get("height")) or 0.0
    c_cw = _as_finite_float(c_geom.get("crown_width")) or 0.0
    c_min_horiz = min(float(c_ext[0]), float(c_ext[2])) if len(c_ext) == 3 else 0.0

    if starter_stats is None:
        # Generation mode: lowest genuinely populated root order (>= min_order_length and
        # <= max_root_order when set, else 0) needs >= 1 segment; every other order needs
        # >= min_order_segments. Requiring >= min_order_length prevents microscopic stubs
        # at order 0 from spoofing max_root_order or masking a genuine order-1 root.
        min_root_len = max(a.min_order_length, 1e-6)
        root_order = min(
            (
                o
                for o, v in c_bo.items()
                if v["segment_count"] >= 1 and v["total_length"] >= min_root_len
            ),
            default=None,
        )
        single_seg_root = (
            root_order
            if (
                a.max_root_order is not None
                and root_order is not None
                and root_order <= a.max_root_order
            )
            else 0
        )
        populated = [
            o
            for o, v in sorted(c_bo.items())
            if v["total_length"] >= a.min_order_length
            and (
                (o == single_seg_root and v["segment_count"] >= 1)
                or (o != single_seg_root and v["segment_count"] >= a.min_order_segments)
            )
        ]
        failures: list[str] = []
        if a.max_root_order is not None:
            if (
                root_order is None
                or root_order > a.max_root_order
                or not any(o <= a.max_root_order for o in populated)
            ):
                failures.append(
                    f"no populated root order <= {a.max_root_order} (lowest={root_order})"
                )
        elif a.require_order0_populated:
            o0 = c_bo.get(0)
            if not o0 or o0["segment_count"] < 1 or o0["total_length"] <= 1e-6:
                failures.append("order 0 has no populated segments")
        if a.min_populated_orders is not None and len(populated) < a.min_populated_orders:
            failures.append(
                f"populated orders {len(populated)} < {a.min_populated_orders} ({populated})"
            )
        if a.min_higher_order is not None:
            hi_segs = sum(
                int(v["segment_count"]) for o, v in c_bo.items() if o >= a.min_higher_order
            )
            hi_len = sum(v["total_length"] for o, v in c_bo.items() if o >= a.min_higher_order)
            req_hi_len = max(a.min_higher_length, a.min_higher_length_frac * c_total_len)
            if hi_segs < a.min_higher_segments:
                failures.append(
                    f"order>={a.min_higher_order} segments={hi_segs} < {a.min_higher_segments}"
                )
            if hi_len < req_hi_len:
                failures.append(
                    f"order>={a.min_higher_order} length={hi_len:.2f} < {req_hi_len:.2f}"
                )
        lat_ratio = (c_min_horiz / c_height) if c_height > 1e-9 else 0.0
        if lat_ratio < a.min_lateral_ratio:
            failures.append(f"3D lateral ratio {lat_ratio:.3f} < {a.min_lateral_ratio:.3f}")
        ok = len(failures) == 0
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=ok,
            summary="branch order hierarchy ok" if ok else "; ".join(failures),
            measured={
                "populated_orders": populated,
                "root_order": root_order,
                "lateral_ratio": round(lat_ratio, 4),
            },
            expected={
                "min_populated_orders": a.min_populated_orders,
                "min_higher_order": a.min_higher_order,
                "max_root_order": a.max_root_order,
                "min_lateral_ratio": a.min_lateral_ratio,
            },
        )

    # Edit mode vs starter
    s_geom = starter_stats.get("geometry")
    if not isinstance(s_geom, Mapping):
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="starter geometry stats missing",
        )
    s_bo = _branch_order_map(starter_stats)
    s_total_len = _as_finite_float(s_geom.get("total_segment_length")) or 0.0
    s_seg_count = int(s_geom.get("segment_count", 0) or 0)
    s_cw = _as_finite_float(s_geom.get("crown_width")) or 0.0
    s_bbox = s_geom.get("bbox") if isinstance(s_geom.get("bbox"), Mapping) else {}
    s_ext = s_bbox.get("extent") if isinstance(s_bbox.get("extent"), list) else [0.0, 0.0, 0.0]
    s_min_horiz = min(float(s_ext[0]), float(s_ext[2])) if len(s_ext) == 3 else 0.0

    s_pop = [
        o for o, v in sorted(s_bo.items()) if v["segment_count"] >= 1 and v["total_length"] > 1e-6
    ]
    s_pop_set = set(s_pop)
    added_orders = [
        o
        for o, v in sorted(c_bo.items())
        if o not in s_pop_set
        and v["segment_count"] >= a.min_order_segments
        and v["total_length"] >= a.min_order_length
    ]
    c_pop = [
        o
        for o, v in sorted(c_bo.items())
        if (
            o in s_pop_set
            and v["segment_count"] >= 1
            and v["total_length"] > 1e-6
        )
        or (
            o not in s_pop_set
            and v["segment_count"] >= a.min_order_segments
            and v["total_length"] >= a.min_order_length
        )
    ]
    s_max_order = max(s_pop) if s_pop else 0

    failures = []
    # 1. Existing starter orders must retain meaningful length (catches `[ [ ... ] ]` shifts)
    for o in s_pop:
        s_len = s_bo[o]["total_length"]
        c_len = c_bo.get(o, {}).get("total_length", 0.0)
        ratio = c_len / s_len if s_len > 1e-9 else 1.0
        if ratio < a.min_existing_order_length_ratio:
            failures.append(
                f"order {o} length collapsed ({c_len:.2f} vs {s_len:.2f}, ratio={ratio:.2f})"
            )

    # 2. Populated higher-order growth (new orders beyond starter orders)
    new_orders = len(added_orders)
    if new_orders < a.min_new_orders:
        failures.append(
            f"new populated orders={new_orders} < {a.min_new_orders} "
            f"(starter={s_pop}, cand={c_pop})"
        )

    # 3. Real non-empty higher-order segments & length
    hi_segs = sum(int(v["segment_count"]) for o, v in c_bo.items() if o > s_max_order)
    hi_len = sum(v["total_length"] for o, v in c_bo.items() if o > s_max_order)
    req_hi_len = max(a.min_higher_length, a.min_higher_length_frac * s_total_len)
    if hi_segs < a.min_higher_segments:
        failures.append(
            f"higher-order (>{s_max_order}) segments={hi_segs} < {a.min_higher_segments}"
        )
    if hi_len < req_hi_len:
        failures.append(f"higher-order length={hi_len:.2f} < {req_hi_len:.2f}")

    # 4. Aggregate segment (or axial segment+GC span), length, and 3D spread growth
    if a.count_gc_spans:
        c_ax = _axial_segment_count(cand_stats)
        s_ax = _axial_segment_count(starter_stats)
        if c_ax is None or s_ax is None:
            added_segs = 0
            failures.append(
                f"axial_segment_count unavailable for count_gc_spans (cand={c_ax}, starter={s_ax})"
            )
        else:
            added_segs = c_ax - s_ax
            if added_segs < a.min_added_segments:
                failures.append(f"added segments={added_segs} < {a.min_added_segments}")
    else:
        added_segs = c_seg_count - s_seg_count
        if added_segs < a.min_added_segments:
            failures.append(f"added segments={added_segs} < {a.min_added_segments}")
    len_ratio = (c_total_len / s_total_len) if s_total_len > 1e-9 else 0.0
    if len_ratio < a.min_total_length_ratio:
        failures.append(f"total_segment_length ratio={len_ratio:.3f} < {a.min_total_length_ratio}")
    cw_ratio = (c_cw / s_cw) if s_cw > 1e-9 else 1.0
    if cw_ratio < a.min_crown_width_ratio:
        failures.append(f"crown_width ratio={cw_ratio:.3f} < {a.min_crown_width_ratio}")
    if s_min_horiz > 0.2:
        horiz_ratio = c_min_horiz / s_min_horiz
        if horiz_ratio < a.min_horiz_spread_ratio:
            failures.append(
                f"min(extent_x, extent_z) ratio={horiz_ratio:.3f} < {a.min_horiz_spread_ratio}"
            )

    ok = len(failures) == 0
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=(
            f"added order>{s_max_order} ({hi_segs} segs, len={hi_len:.2f})"
            if ok
            else "; ".join(failures)
        ),
        measured={
            "starter_orders": s_pop,
            "cand_orders": c_pop,
            "higher_segments": hi_segs,
            "higher_length": round(hi_len, 3),
            "added_segments": added_segs,
            "total_length_ratio": round(len_ratio, 3),
        },
        expected={
            "min_new_orders": a.min_new_orders,
            "min_higher_segments": a.min_higher_segments,
            "min_added_segments": a.min_added_segments,
            "min_total_length_ratio": a.min_total_length_ratio,
        },
    )


def _check_ratio_pair(
    label: str,
    c_val: float | None,
    s_val: float | None,
    bounds: tuple[float, float] | None,
    failures: list[str],
) -> None:
    if bounds is None:
        return
    if c_val is None or s_val is None or abs(s_val) <= 1e-12:
        failures.append(f"{label}: invalid values (cand={c_val}, starter={s_val})")
        return
    ratio = c_val / s_val
    if ratio < bounds[0] or ratio > bounds[1]:
        failures.append(f"{label} ratio={ratio:.3f} outside [{bounds[0]}, {bounds[1]}]")


def _eval_edit_preservation(
    a: EditPreservationAssertion,
    cand_stats: Mapping[str, Any],
    starter_stats: Mapping[str, Any] | None,
) -> AssertionOutcome:
    if starter_stats is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="starter_stats unavailable for edit_preservation",
        )
    c_geom = cand_stats.get("geometry")
    s_geom = starter_stats.get("geometry")
    if not isinstance(c_geom, Mapping) or not isinstance(s_geom, Mapping):
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="geometry stats missing",
        )
    c_bbox = c_geom.get("bbox")
    s_bbox = s_geom.get("bbox")
    if not isinstance(c_bbox, Mapping) or not isinstance(s_bbox, Mapping):
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="bbox missing",
        )

    c_min = c_bbox.get("min")
    c_max = c_bbox.get("max")
    s_min = s_bbox.get("min")
    if (
        not isinstance(c_min, list)
        or not isinstance(c_max, list)
        or not isinstance(s_min, list)
        or len(c_min) != 3
        or len(c_max) != 3
        or len(s_min) != 3
    ):
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="bbox min/max malformed",
        )

    cx_min = _as_finite_float(c_min[0])
    cx_max = _as_finite_float(c_max[0])
    cy_min = _as_finite_float(c_min[1])
    cz_min = _as_finite_float(c_min[2])
    cz_max = _as_finite_float(c_max[2])
    sy_min = _as_finite_float(s_min[1])
    if (
        cx_min is None
        or cx_max is None
        or cy_min is None
        or cz_min is None
        or cz_max is None
        or sy_min is None
    ):
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="bbox min/max contains non-finite values",
        )

    failures: list[str] = []
    s_cw = _as_finite_float(s_geom.get("crown_width")) or 0.0
    if a.anchor_xz_origin:
        tol = max(0.35, 0.20 * max(s_cw, 0.5))
        if cx_min > tol or cx_max < -tol:
            failures.append(
                f"X footprint [{cx_min:.2f}, {cx_max:.2f}] detached from origin (tol={tol:.2f})"
            )
        if cz_min > tol or cz_max < -tol:
            failures.append(
                f"Z footprint [{cz_min:.2f}, {cz_max:.2f}] detached from origin (tol={tol:.2f})"
            )

    if a.min_y_delta is not None:
        dy = cy_min - sy_min
        if dy < a.min_y_delta[0] or dy > a.min_y_delta[1]:
            failures.append(
                f"min_y delta={dy:+.3f} outside [{a.min_y_delta[0]}, {a.min_y_delta[1]}]"
            )
    if a.min_y_abs is not None and (cy_min < a.min_y_abs[0] or cy_min > a.min_y_abs[1]):
        failures.append(f"min_y={cy_min:.3f} outside [{a.min_y_abs[0]}, {a.min_y_abs[1]}]")

    _check_ratio_pair(
        "height",
        _as_finite_float(c_geom.get("height")),
        _as_finite_float(s_geom.get("height")),
        a.height_ratio,
        failures,
    )
    _check_ratio_pair(
        "crown_width",
        _as_finite_float(c_geom.get("crown_width")),
        s_cw,
        a.crown_width_ratio,
        failures,
    )
    _check_ratio_pair(
        "segment_count",
        _as_finite_float(c_geom.get("segment_count")),
        _as_finite_float(s_geom.get("segment_count")),
        a.segment_count_ratio,
        failures,
    )
    if a.axial_segment_count_ratio is not None:
        c_ax = _axial_segment_count(cand_stats)
        s_ax = _axial_segment_count(starter_stats)
        _check_ratio_pair(
            "axial_segment_count",
            float(c_ax) if c_ax is not None else None,
            float(s_ax) if s_ax is not None else None,
            a.axial_segment_count_ratio,
            failures,
        )
    _check_ratio_pair(
        "gc_count",
        _as_finite_float(c_geom.get("gc_count")),
        _as_finite_float(s_geom.get("gc_count")),
        a.gc_count_ratio,
        failures,
    )
    _check_ratio_pair(
        "polygon_count",
        _as_finite_float(c_geom.get("polygon_count")),
        _as_finite_float(s_geom.get("polygon_count")),
        a.polygon_count_ratio,
        failures,
    )
    _check_ratio_pair(
        "total_primitives",
        float(_total_primitives(c_geom)),
        float(_total_primitives(s_geom)),
        a.total_primitives_ratio,
        failures,
    )
    _check_ratio_pair(
        "total_segment_length",
        _as_finite_float(c_geom.get("total_segment_length")),
        _as_finite_float(s_geom.get("total_segment_length")),
        a.total_length_ratio,
        failures,
    )
    _check_ratio_pair(
        "width_max",
        _as_finite_float(c_geom.get("width_max")),
        _as_finite_float(s_geom.get("width_max")),
        a.width_max_ratio,
        failures,
    )
    if a.trunk_order0_length_ratio is not None:
        c_o0 = _branch_order_map(cand_stats).get(0, {}).get("total_length")
        s_o0 = _branch_order_map(starter_stats).get(0, {}).get("total_length")
        _check_ratio_pair("trunk_order0_length", c_o0, s_o0, a.trunk_order0_length_ratio, failures)
    if a.trunk_base_length_ratio is not None:
        s_bo = _branch_order_map(starter_stats)
        c_bo = _branch_order_map(cand_stats)
        s_root = min(
            (
                o
                for o, v in s_bo.items()
                if v["segment_count"] >= 1 and v["total_length"] > 1e-6
            ),
            default=None,
        )
        if s_root is None:
            failures.append("trunk_base_length: starter has no populated branch order")
        else:
            s_len = s_bo[s_root]["total_length"]
            c_len = c_bo.get(s_root, {}).get("total_length")
            _check_ratio_pair(
                f"trunk_base_length(order={s_root})",
                c_len,
                s_len,
                a.trunk_base_length_ratio,
                failures,
            )

    ok = len(failures) == 0
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary="starter structure preserved" if ok else "; ".join(failures),
    )


def _run_stats_probe(
    cli: CliWorker,
    *,
    source: str,
    base_dir: Path,
    seed: int,
    budget: ExecutionBudget,
) -> tuple[bool, bool, dict[str, Any] | None, str]:
    """Run `cli.stats`, returning `(ok, is_budget_error, stats_json, stderr)`."""
    resp = cli.stats(
        source=source,
        base_dir=base_dir,
        args=["--seed", str(seed)],
        budget=budget,
    )
    if not resp.ok:
        is_budget = "RP0206" in resp.stderr or "RP0207" in resp.stderr
        return False, is_budget, None, resp.stderr.strip()
    if _WARNING_CODE_RE.search(resp.stderr):
        return False, False, None, resp.stderr.strip()
    return True, False, resp.json_stdout(), ""


def _eval_query_boundary_response(
    a: QueryBoundaryResponseAssertion,
    *,
    candidate_source: str,
    candidate_stats: Mapping[str, Any],
    starter_stats: Mapping[str, Any] | None,
    base_dir: Path,
    seed: int,
    budget: ExecutionBudget,
    cli: CliWorker,
) -> AssertionOutcome:
    try:
        if a.mode == "ground_prune":
            ctrl_src = inject_axiom_prefix(candidate_source, "f(0)")
            down_src = inject_axiom_prefix(candidate_source, f"f({-a.shift_down:g})")
            up_src = inject_axiom_prefix(candidate_source, f"f({a.shift_up:g})")
        else:
            ref_geom = (
                starter_stats.get("geometry")
                if isinstance(starter_stats, Mapping)
                and isinstance(starter_stats.get("geometry"), Mapping)
                else candidate_stats.get("geometry", {})
            )
            ref_cw = (
                _as_finite_float(ref_geom.get("crown_width"))
                if isinstance(ref_geom, Mapping)
                else None
            )
            shift_x = (
                a.shift_lateral
                if a.shift_lateral is not None
                else max(1.5, 0.75 * (ref_cw if ref_cw is not None else 2.0))
            )
            ctrl_src = inject_axiom_prefix(candidate_source, "+(90) f(0) -(90)")
            down_src = inject_axiom_prefix(candidate_source, f"+(90) f({shift_x:g}) -(90)")
            up_src = None
    except ValueError as exc:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"metamorphic probe injection failed: {exc}",
        )

    ctrl_ok, _, ctrl_stats, ctrl_err = _run_stats_probe(
        cli, source=ctrl_src, base_dir=base_dir, seed=seed, budget=budget
    )
    if not ctrl_ok or ctrl_stats is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"control probe failed: {ctrl_err}",
        )

    ctrl_geom = ctrl_stats.get("geometry", {})
    ctrl_len = _as_finite_float(ctrl_geom.get("total_segment_length")) or 0.0
    ctrl_prims = _total_primitives(ctrl_geom)
    ctrl_h = _as_finite_float(ctrl_geom.get("height")) or 0.0
    if ctrl_prims < 1:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary="control probe produced empty geometry",
        )

    prune_ok, _, prune_stats, prune_err = _run_stats_probe(
        cli, source=down_src, base_dir=base_dir, seed=seed, budget=budget
    )
    if not prune_ok or prune_stats is None:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"boundary-push probe failed: {prune_err}",
        )

    p_geom = prune_stats.get("geometry", {})
    p_len = _as_finite_float(p_geom.get("total_segment_length")) or 0.0
    p_prims = _total_primitives(p_geom)

    len_drop = ((ctrl_len - p_len) / ctrl_len) if ctrl_len > 1e-9 else 0.0
    prim_drop = ((ctrl_prims - p_prims) / ctrl_prims) if ctrl_prims > 0 else 0.0
    max_drop = max(len_drop, prim_drop)

    failures: list[str] = []
    if max_drop < a.min_drop_frac:
        failures.append(
            f"boundary shift did not prune growth (len_drop={len_drop:.3f}, "
            f"prim_drop={prim_drop:.3f} < {a.min_drop_frac:.3f})"
        )

    up_details: dict[str, Any] = {}
    if a.mode == "ground_prune" and a.require_upward_growth and up_src is not None:
        up_ok, up_budget, up_stats, up_err = _run_stats_probe(
            cli, source=up_src, base_dir=base_dir, seed=seed, budget=budget
        )
        if up_budget:
            # Hitting module/primitive budget when lifted above ground proves longer growth!
            up_details = {"up_budget_triggered": True}
        elif not up_ok or up_stats is None:
            failures.append(f"upward-lift probe failed: {up_err}")
        else:
            u_geom = up_stats.get("geometry", {})
            u_len = _as_finite_float(u_geom.get("total_segment_length")) or 0.0
            u_h = _as_finite_float(u_geom.get("height")) or 0.0
            u_min_y = None
            u_bbox = u_geom.get("bbox")
            if isinstance(u_bbox, Mapping) and isinstance(u_bbox.get("min"), list):
                u_min_y = _as_finite_float(u_bbox["min"][1])
            # Lifting root by +shift_up gives pruned branches room so height or length increases.
            len_growth = ((u_len - ctrl_len) / ctrl_len) if ctrl_len > 1e-9 else 0.0
            h_growth = ((u_h - ctrl_h) / ctrl_h) if ctrl_h > 1e-9 else 0.0
            max_growth = max(len_growth, h_growth)
            up_details = {
                "len_growth": round(len_growth, 4),
                "height_growth": round(h_growth, 4),
                "up_min_y": u_min_y,
            }
            if max_growth < a.min_growth_frac:
                failures.append(
                    f"upward lift f(+{a.shift_up:g}) did not extend growth "
                    f"(len={len_growth:.3f}, height={h_growth:.3f} < {a.min_growth_frac:.3f})"
                )

    ok = len(failures) == 0
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=(f"{a.mode} responsive (drop={max_drop:.1%})" if ok else "; ".join(failures)),
        measured={"len_drop": round(len_drop, 4), "prim_drop": round(prim_drop, 4), **up_details},
        expected={"mode": a.mode, "min_drop_frac": a.min_drop_frac},
    )


def _geom_signature(geom: Mapping[str, Any]) -> tuple[Any, ...]:
    bbox = geom.get("bbox") if isinstance(geom.get("bbox"), Mapping) else {}
    com = geom.get("center_of_mass") or [0.0, 0.0, 0.0]
    ext = bbox.get("extent") or [0.0, 0.0, 0.0]
    return (
        int(geom.get("segment_count", 0) or 0),
        int(geom.get("polygon_count", 0) or 0),
        int(geom.get("gc_count", 0) or 0),
        int(geom.get("surface_count", 0) or 0),
        round(float(geom.get("total_segment_length", 0.0) or 0.0), 5),
        round(float(geom.get("height", 0.0) or 0.0), 5),
        round(float(geom.get("crown_width", 0.0) or 0.0), 5),
        tuple(round(float(v), 5) for v in com),
        tuple(round(float(v), 5) for v in ext),
    )


def _eval_multi_seed_distinct(
    a: MultiSeedDistinctAssertion,
    *,
    candidate_source: str,
    base_dir: Path,
    budget: ExecutionBudget,
    cli: CliWorker,
    viewer: ViewerWorker | None,
) -> AssertionOutcome:
    runs: dict[int, dict[str, Any]] = {}
    for seed in a.seeds:
        ok, _, st, err = _run_stats_probe(
            cli, source=candidate_source, base_dir=base_dir, seed=seed, budget=budget
        )
        if not ok or st is None:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=f"seed={seed} failed verification: {err}",
            )
        geom = st.get("geometry")
        if not isinstance(geom, Mapping) or _total_primitives(geom) < 1:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=f"seed={seed} produced empty geometry",
            )
        runs[seed] = dict(geom)

    # Verify same-seed determinism on seeds[0]
    det_ok, _, det_st, det_err = _run_stats_probe(
        cli, source=candidate_source, base_dir=base_dir, seed=a.seeds[0], budget=budget
    )
    if not det_ok or det_st is None or det_st.get("geometry") != runs[a.seeds[0]]:
        return AssertionOutcome(
            kind=a.kind,
            role=a.role,
            passed=False,
            summary=f"non-deterministic across repeated runs of seed={a.seeds[0]} ({det_err})",
        )

    sigs = {seed: _geom_signature(geom) for seed, geom in runs.items()}
    rep_by_sig: dict[tuple[Any, ...], int] = {}
    for seed in a.seeds:
        rep_by_sig.setdefault(sigs[seed], seed)

    lens = [float(g.get("total_segment_length", 0.0) or 0.0) for g in runs.values()]
    prims = [float(_total_primitives(g)) for g in runs.values()]
    cws = [float(g.get("crown_width", 0.0) or 0.0) for g in runs.values()]
    hs = [float(g.get("height", 0.0) or 0.0) for g in runs.values()]
    coms = [g.get("center_of_mass") or [0.0, 0.0, 0.0] for g in runs.values()]

    mean_len = sum(lens) / len(lens)
    mean_prim = sum(prims) / len(prims)
    mean_cw = sum(cws) / len(cws)
    mean_h = sum(hs) / len(hs)
    scale = max(mean_h, mean_cw, 1e-9)

    com_spread = 0.0
    for i in range(len(coms)):
        for j in range(i + 1, len(coms)):
            d = math.dist(coms[i], coms[j])
            if d > com_spread:
                com_spread = d

    rel_len = (max(lens) - min(lens)) / max(mean_len, 1e-9)
    rel_prim = (max(prims) - min(prims)) / max(mean_prim, 1.0)
    rel_cw = (max(cws) - min(cws)) / max(mean_cw, 1e-9)
    rel_h = (max(hs) - min(hs)) / max(mean_h, 1e-9)
    rel_com = com_spread / scale
    max_rel = max(rel_len, rel_prim, rel_cw, rel_h, rel_com)

    max_sil_diff: float | None = None
    sil_distinct_count: int | None = None
    if viewer is not None:
        ref_bbox = runs[a.seeds[0]].get("bbox")
        ref_ext = ref_bbox.get("extent") if isinstance(ref_bbox, Mapping) else None
        if not isinstance(ref_ext, list) or len(ref_ext) != 3:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary="seed=0 bbox.extent missing for multi-seed silhouette check",
            )
        views = [(0.0, 0.0), (90.0, 0.0), (35.0, 25.0)]
        dist = 1.6 * max(fit_distance(ref_ext, az, el) for az, el in views)
        seeds_to_render = list(rep_by_sig.values()) if len(rep_by_sig) >= 2 else list(a.seeds)
        rendered: dict[int, list[np.ndarray]] = {}
        try:
            for seed in seeds_to_render:
                masks = _render_masks(
                    viewer,
                    source=candidate_source,
                    base_dir=base_dir,
                    seed=seed,
                    budget=budget,
                    requests=[(az, el, dist, a.silhouette_size) for az, el in views],
                )
                rendered[seed] = [
                    masks[(az, el, f"{dist:.6f}", a.silhouette_size)] for az, el in views
                ]
        except RuntimeError as exc:
            return AssertionOutcome(
                kind=a.kind,
                role=a.role,
                passed=False,
                summary=f"multi-seed viewer render failed: {exc}",
            )

        pair_diffs: list[float] = []
        distinct_seeds_vis = [seeds_to_render[0]]
        for i in range(len(seeds_to_render)):
            si = seeds_to_render[i]
            for j in range(i + 1, len(seeds_to_render)):
                sj = seeds_to_render[j]
                d_ij = max(
                    mask_iou_diff(rendered[si][k], rendered[sj][k]) for k in range(len(views))
                )
                pair_diffs.append(d_ij)
        for s in seeds_to_render[1:]:
            if all(
                max(mask_iou_diff(rendered[s][k], rendered[prev][k]) for k in range(len(views)))
                >= a.min_silhouette_diff
                for prev in distinct_seeds_vis
            ):
                distinct_seeds_vis.append(s)

        max_sil_diff = max(pair_diffs) if pair_diffs else 0.0
        sil_distinct_count = len(distinct_seeds_vis)

    distinct_count = (
        max(len(rep_by_sig), sil_distinct_count)
        if sil_distinct_count is not None
        else len(rep_by_sig)
    )
    failures: list[str] = []
    if distinct_count < a.min_distinct:
        failures.append(
            f"distinct outcomes across {len(a.seeds)} seeds={distinct_count} < {a.min_distinct}"
        )

    if max_sil_diff is not None:
        if max_sil_diff < a.min_silhouette_diff:
            failures.append(
                f"visual silhouette delta={max_sil_diff:.4f} < {a.min_silhouette_diff:.4f}"
            )
        if max_rel < a.min_relative_delta and max_sil_diff < a.visual_override_diff:
            failures.append(
                f"stochastic delta too small (stats_rel={max_rel:.4f} < {a.min_relative_delta}, "
                f"sil_diff={max_sil_diff:.4f} < {a.visual_override_diff})"
            )
    elif max_rel < a.min_relative_delta:
        failures.append(f"stats relative delta={max_rel:.4f} < {a.min_relative_delta}")

    ok = len(failures) == 0
    return AssertionOutcome(
        kind=a.kind,
        role=a.role,
        passed=ok,
        summary=(
            f"{distinct_count}/{len(a.seeds)} distinct seeds "
            f"(stats_rel={max_rel:.3f}, sil_diff={max_sil_diff:.3f})"
            if max_sil_diff is not None and ok
            else (
                f"{distinct_count}/{len(a.seeds)} distinct seeds (stats_rel={max_rel:.3f})"
                if ok
                else "; ".join(failures)
            )
        ),
        measured={
            "distinct_count": distinct_count,
            "stats_rel_delta": round(max_rel, 4),
            "max_silhouette_diff": round(max_sil_diff, 4) if max_sil_diff is not None else None,
        },
        expected={
            "seeds": a.seeds,
            "min_distinct": a.min_distinct,
            "min_relative_delta": a.min_relative_delta,
            "min_silhouette_diff": a.min_silhouette_diff,
        },
    )


def prewarm_starter_silhouettes(
    task: BenchmarkTask,
    *,
    starter_source: str,
    starter_stats: Mapping[str, Any],
    base_dir: Path,
    viewer: ViewerWorker,
    budget: ExecutionBudget,
) -> SilhouetteCache:
    """Render and cache all starter silhouettes needed by `task` under one `viewer.load`."""
    cache = SilhouetteCache()
    s_geom = starter_stats.get("geometry")
    s_bbox = s_geom.get("bbox") if isinstance(s_geom, Mapping) else None
    s_extent = s_bbox.get("extent") if isinstance(s_bbox, Mapping) else None
    if not isinstance(s_extent, list) or len(s_extent) != 3:
        return cache

    requests: list[tuple[float, float, float | None, int]] = []
    for assertion in task.assertions:
        if isinstance(assertion, SilhouetteWidthRatioAssertion):
            dist = shared_camera_distance(
                s_extent, assertion.views, camera_margin=assertion.camera_margin
            )
            for az, el in assertion.views:
                requests.append((az, el, dist, assertion.size))
    if requests:
        _render_masks(
            viewer,
            source=starter_source,
            base_dir=base_dir,
            seed=task.seed,
            budget=budget,
            requests=requests,
            cache=cache,
        )
    return cache


def evaluate_assertions(
    task: BenchmarkTask,
    *,
    candidate_source: str,
    candidate_stats: Mapping[str, Any],
    base_dir: Path,
    cli: CliWorker,
    viewer: ViewerWorker | None,
    budget: ExecutionBudget,
    starter_source: str | None = None,
    starter_stats: Mapping[str, Any] | None = None,
    starter_cache: SilhouetteCache | None = None,
) -> list[AssertionOutcome]:
    """Evaluate all deterministic and viewer-based assertions for `task`."""
    starter_reqs: list[tuple[float, float, float | None, int]] = []
    cand_reqs: list[tuple[float, float, float | None, int]] = []

    s_extent: list[float] | None = None
    if isinstance(starter_stats, Mapping):
        s_geom = starter_stats.get("geometry")
        s_bbox = s_geom.get("bbox") if isinstance(s_geom, Mapping) else None
        raw_ext = s_bbox.get("extent") if isinstance(s_bbox, Mapping) else None
        if isinstance(raw_ext, list) and len(raw_ext) == 3:
            s_extent = [float(v) for v in raw_ext]

    for assertion in task.assertions:
        if isinstance(assertion, SilhouetteWidthRatioAssertion) and s_extent is not None:
            dist = shared_camera_distance(
                s_extent, assertion.views, camera_margin=assertion.camera_margin
            )
            for az, el in assertion.views:
                starter_reqs.append((az, el, dist, assertion.size))
                cand_reqs.append((az, el, dist, assertion.size))
        elif isinstance(assertion, SilhouetteBandRatioAssertion):
            for az, el in assertion.views:
                cand_reqs.append((az, el, None, assertion.size))

    starter_masks: dict[tuple[float, float, str, int], np.ndarray] = {}
    cand_masks: dict[tuple[float, float, str, int], np.ndarray] = {}
    viewer_render_err: str | None = None

    if (starter_reqs or cand_reqs) and viewer is None:
        viewer_render_err = "ViewerWorker is required for silhouette assertions"
    elif viewer is not None:
        try:
            if starter_reqs and starter_source is not None:
                starter_masks = _render_masks(
                    viewer,
                    source=starter_source,
                    base_dir=base_dir,
                    seed=task.seed,
                    budget=budget,
                    requests=starter_reqs,
                    cache=starter_cache,
                )
            elif starter_reqs and starter_cache is not None:
                starter_masks = copy.copy(starter_cache.masks)
            if cand_reqs:
                cand_masks = _render_masks(
                    viewer,
                    source=candidate_source,
                    base_dir=base_dir,
                    seed=task.seed,
                    budget=budget,
                    requests=cand_reqs,
                )
        except RuntimeError as exc:
            viewer_render_err = str(exc)

    outcomes: list[AssertionOutcome] = []
    for assertion in task.assertions:
        if isinstance(assertion, StatsRangeAssertion):
            outcomes.append(_eval_stats_range(assertion, candidate_stats))
        elif isinstance(assertion, StatsRatioVsStarterAssertion):
            outcomes.append(_eval_stats_ratio(assertion, candidate_stats, starter_stats))
        elif isinstance(assertion, StatsDeltaVsStarterAssertion):
            outcomes.append(_eval_stats_delta(assertion, candidate_stats, starter_stats))
        elif isinstance(assertion, SourceContainsTokenAssertion):
            outcomes.append(_eval_source_token(assertion, candidate_source, candidate_stats))
        elif isinstance(assertion, SilhouetteWidthRatioAssertion):
            if viewer_render_err is not None:
                outcomes.append(
                    AssertionOutcome(
                        kind=assertion.kind,
                        role=assertion.role,
                        passed=False,
                        summary=viewer_render_err,
                    )
                )
            else:
                outcomes.append(
                    _eval_silhouette_width_ratio(
                        assertion,
                        starter_stats=starter_stats,
                        starter_masks=starter_masks,
                        cand_masks=cand_masks,
                    )
                )
        elif isinstance(assertion, SilhouetteBandRatioAssertion):
            if viewer_render_err is not None:
                outcomes.append(
                    AssertionOutcome(
                        kind=assertion.kind,
                        role=assertion.role,
                        passed=False,
                        summary=viewer_render_err,
                    )
                )
            else:
                outcomes.append(_eval_silhouette_band_ratio(assertion, cand_masks=cand_masks))
        elif isinstance(assertion, BranchOrderGrowthAssertion):
            outcomes.append(_eval_branch_order_growth(assertion, candidate_stats, starter_stats))
        elif isinstance(assertion, EditPreservationAssertion):
            outcomes.append(_eval_edit_preservation(assertion, candidate_stats, starter_stats))
        elif isinstance(assertion, QueryBoundaryResponseAssertion):
            outcomes.append(
                _eval_query_boundary_response(
                    assertion,
                    candidate_source=candidate_source,
                    candidate_stats=candidate_stats,
                    starter_stats=starter_stats,
                    base_dir=base_dir,
                    seed=task.seed,
                    budget=budget,
                    cli=cli,
                )
            )
        elif isinstance(assertion, MultiSeedDistinctAssertion):
            outcomes.append(
                _eval_multi_seed_distinct(
                    assertion,
                    candidate_source=candidate_source,
                    base_dir=base_dir,
                    budget=budget,
                    cli=cli,
                    viewer=viewer,
                )
            )
        else:  # pragma: no cover - exhaustive Union guard
            raise TypeError(f"unsupported assertion type: {type(assertion)!r}")

    return outcomes


__all__ = [
    "AssertionOutcome",
    "SilhouetteCache",
    "evaluate_assertions",
    "prewarm_starter_silhouettes",
    "resolve_metric",
]
