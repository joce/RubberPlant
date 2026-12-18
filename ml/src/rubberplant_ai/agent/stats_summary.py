"""Compact morphology stats summary, edit deltas, and unexercised-rule telemetry (BP.4 §4.3)."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any


def _as_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _as_int(val: Any) -> int | None:
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return val


def _fmt_num(val: float | None, *, digits: int = 3) -> str:
    if val is None:
        return "n/a"
    return f"{val:.{digits}g}"


def _fmt_vec3(vec: Any) -> str:
    if not isinstance(vec, list) or len(vec) != 3:
        return "n/a"
    coords = [_as_finite_float(v) for v in vec]
    if any(c is None for c in coords):
        return "n/a"
    return f"({coords[0]:.3g}, {coords[1]:.3g}, {coords[2]:.3g})"


def _max_branch_order(geom: Mapping[str, Any]) -> int:
    bos = geom.get("branch_order")
    if not isinstance(bos, list) or not bos:
        return 0
    orders = [_as_int(entry.get("order")) for entry in bos if isinstance(entry, Mapping)]
    valid = [o for o in orders if o is not None]
    return max(valid) if valid else 0


def _axial_segment_count(geom: Mapping[str, Any]) -> int | None:
    bos = geom.get("branch_order")
    if not isinstance(bos, list):
        return None
    total = 0
    for entry in bos:
        if not isinstance(entry, Mapping):
            continue
        seg = _as_int(entry.get("segment_count"))
        if seg is not None:
            total += seg
    return total


def find_unexercised_rules(stats: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return production rule firing entries with `count == 0`."""
    deriv = stats.get("derivation")
    if not isinstance(deriv, Mapping):
        return []
    firings = deriv.get("rule_firings")
    if not isinstance(firings, list):
        return []
    unexercised: list[dict[str, Any]] = []
    for entry in firings:
        if not isinstance(entry, Mapping):
            continue
        count = _as_int(entry.get("count"))
        if count == 0:
            unexercised.append(dict(entry))
    return unexercised


find_dead_rules = find_unexercised_rules


def _fmt_delta(
    label: str,
    cur: float | None,
    base: float | None,
    *,
    is_int: bool = False,
) -> str | None:
    if cur is None or base is None:
        return None
    diff = cur - base
    if is_int:
        diff_str = f"{int(round(diff)):+d}"
        cur_str = f"{int(round(cur))}"
        base_str = f"{int(round(base))}"
    else:
        diff_str = f"{diff:+.3g}"
        cur_str = f"{cur:.3g}"
        base_str = f"{base:.3g}"
    if abs(base) > 1e-12:
        pct = (diff / base) * 100.0
        if math.isfinite(pct):
            return f"{label}: {base_str} -> {cur_str} ({diff_str}, {pct:+.1f}%)"
    return f"{label}: {base_str} -> {cur_str} ({diff_str})"


def format_stats_summary(
    stats: Mapping[str, Any],
    *,
    starter_stats: Mapping[str, Any] | None = None,
) -> str:
    """Format a compact summary of `rubberplant stats` (+ edit deltas & rule coverage)."""
    deriv = stats.get("derivation") if isinstance(stats.get("derivation"), Mapping) else {}
    geom = stats.get("geometry") if isinstance(stats.get("geometry"), Mapping) else {}
    bbox = geom.get("bbox") if isinstance(geom.get("bbox"), Mapping) else {}

    height = _as_finite_float(geom.get("height"))
    crown_width = _as_finite_float(geom.get("crown_width"))
    aspect = _as_finite_float(geom.get("aspect_ratio"))
    seg_count = _as_int(geom.get("segment_count")) or 0
    poly_count = _as_int(geom.get("polygon_count")) or 0
    gc_count = _as_int(geom.get("gc_count")) or 0
    surf_count = _as_int(geom.get("surface_count")) or 0
    total_len = _as_finite_float(geom.get("total_segment_length"))
    w_min = _as_finite_float(geom.get("width_min"))
    w_max = _as_finite_float(geom.get("width_max"))
    max_order = _max_branch_order(geom)
    axial_segs = _axial_segment_count(geom)
    axial_part = f", axial_segments={axial_segs}" if axial_segs is not None else ""

    steps = _as_int(deriv.get("steps")) or 0
    derived_mods = _as_int(deriv.get("derived_modules")) or 0
    drawing_mods = _as_int(deriv.get("drawing_modules")) or 0
    max_depth = _as_int(deriv.get("max_bracket_depth")) or 0
    total_firings = _as_int(deriv.get("total_rule_firings")) or 0
    rule_firings = deriv.get("rule_firings") if isinstance(deriv.get("rule_firings"), list) else []

    lines = [
        (
            f"- Geometry: height={_fmt_num(height)}, crown_width={_fmt_num(crown_width)}, "
            f"aspect_ratio={_fmt_num(aspect)}, max_branch_order={max_order}"
        ),
        (
            f"- BBox: min={_fmt_vec3(bbox.get('min'))}, max={_fmt_vec3(bbox.get('max'))}, "
            f"extent={_fmt_vec3(bbox.get('extent'))}"
        ),
        (
            f"- Primitives: segments={seg_count}{axial_part}, polygons={poly_count}, "
            f"gcs={gc_count}, surfaces={surf_count}, total_seg_len={_fmt_num(total_len)}, "
            f"width={_fmt_num(w_min)}..{_fmt_num(w_max)}"
        ),
        (
            f"- Derivation: steps={steps}, derived_modules={derived_mods}, "
            f"drawing_modules={drawing_mods}, max_bracket_depth={max_depth}, "
            f"total_rule_firings={total_firings}"
        ),
    ]

    lean = geom.get("lean")
    com = geom.get("center_of_mass")
    if com is not None or lean is not None:
        lean_str = "n/a"
        if isinstance(lean, list) and len(lean) == 2:
            lx, lz = _as_finite_float(lean[0]), _as_finite_float(lean[1])
            if lx is not None and lz is not None:
                lean_str = f"({lx:.3g}, {lz:.3g})"
        lines.append(f"- Balance: center_of_mass={_fmt_vec3(com)}, lean={lean_str}")

    unexercised = find_unexercised_rules(stats)
    if unexercised:
        unexercised_desc = ", ".join(
            f"line {d.get('line', '?')} {d.get('predecessor', '?')}/{d.get('arity', '?')}"
            for d in unexercised[:8]
        )
        if len(unexercised) > 8:
            unexercised_desc += f", ... (+{len(unexercised) - 8} more)"
        lines.append(
            "- Unexercised productions in this run (count == 0, informational): "
            f"{len(unexercised)} [{unexercised_desc}]"
        )
    else:
        lines.append(
            "- Unexercised productions in this run (count == 0): "
            f"0 (all {len(rule_firings)} production rules fired)"
        )

    if starter_stats is not None:
        s_geom = (
            starter_stats.get("geometry")
            if isinstance(starter_stats.get("geometry"), Mapping)
            else {}
        )
        s_bbox = s_geom.get("bbox") if isinstance(s_geom.get("bbox"), Mapping) else {}
        s_min = s_bbox.get("min") if isinstance(s_bbox.get("min"), list) else None
        c_min = bbox.get("min") if isinstance(bbox.get("min"), list) else None
        c_min_y = _as_finite_float(c_min[1]) if c_min and len(c_min) == 3 else None
        s_min_y = _as_finite_float(s_min[1]) if s_min and len(s_min) == 3 else None

        delta_items = [
            _fmt_delta("height", height, _as_finite_float(s_geom.get("height"))),
            _fmt_delta("crown_width", crown_width, _as_finite_float(s_geom.get("crown_width"))),
            _fmt_delta("aspect_ratio", aspect, _as_finite_float(s_geom.get("aspect_ratio"))),
            _fmt_delta(
                "segments",
                float(seg_count),
                _as_finite_float(s_geom.get("segment_count")),
                is_int=True,
            ),
            _fmt_delta(
                "axial_segments",
                float(axial_segs) if axial_segs is not None else None,
                float(s_ax) if (s_ax := _axial_segment_count(s_geom)) is not None else None,
                is_int=True,
            ),
            _fmt_delta("width_max", w_max, _as_finite_float(s_geom.get("width_max"))),
            _fmt_delta(
                "polygons",
                float(poly_count),
                _as_finite_float(s_geom.get("polygon_count")),
                is_int=True,
            ),
            _fmt_delta(
                "gcs",
                float(gc_count),
                _as_finite_float(s_geom.get("gc_count")),
                is_int=True,
            ),
            _fmt_delta(
                "surfaces",
                float(surf_count),
                _as_finite_float(s_geom.get("surface_count")),
                is_int=True,
            ),
            _fmt_delta(
                "total_seg_len",
                total_len,
                _as_finite_float(s_geom.get("total_segment_length")),
            ),
            _fmt_delta("min_y", c_min_y, s_min_y),
            _fmt_delta(
                "max_branch_order",
                float(max_order),
                float(_max_branch_order(s_geom)),
                is_int=True,
            ),
        ]
        deltas = [d for d in delta_items if d is not None]
        if deltas:
            lines.append("- Deltas vs starter: " + "; ".join(deltas))

    return "\n".join(lines)


__all__ = [
    "find_dead_rules",
    "find_unexercised_rules",
    "format_stats_summary",
]
