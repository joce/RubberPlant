"""Deterministic `stats`- & `MetadataJson`-grounded instructions, turns, and GRPO assertions.

Generates:
- Diverse natural botanical + quantitative user instructions for all 5 BP.5 §5.2 slices
  (`param_edit`, `struct_edit`, `generation`, `repair`, `critique`).
- Concise `train=true` assistant turns matching BP.5 §5.3: 2–4 crisp sentences (~80–150 tokens)
  referencing exact `let`/setting/`fn` symbols and `stats` telemetry, followed by ONE fenced
  ```` ```rp ```` block — or standalone `<ACCEPT/>` on the final line for Critique accept turns.
- Strictly CLI-only GRPO assertion lists (`AssertionRole`: `"target"` vs `"preservation"`,
  ZERO viewer-only `silhouette_*` assertions).
- Optional `--captions-json` override loading (e.g. from a `$0` Gemini Helium paraphrase pass).
"""

from __future__ import annotations

import json
import math
import random
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..bench.assertions import resolve_metric
from ..corpus.similarity import find_banned_token_hits
from .sources import SourceArchetype
from .tokens import detect_rp_features, format_thinking_response

# Strictly held-out unseen subject tokens (val + test + unseen tasks.json/smoke.json subjects
# that NEVER overlap corpus_train). Combined with `benchmarks/v2/gen_unseen_subjects.json`.
UNSEEN_BENCH_BANNED_TOKENS: frozenset[str] = frozenset(
    {
        # corpus/ val families
        "alder",
        "alnus",
        "larch",
        "larix",
        "baobab",
        "adansonia",
        "maidenhair",
        "adiantum",
        "lupine",
        "lupinus",
        "currant",
        "ribes",
        "sedge",
        "carex",
        "dragon_tree",
        "dracaena",
        "dahlia",
        "prostrate_juniper",
        "juniper",
        "juniperus",
        "jasmine",
        "trachelospermum",
        "jasminum",
        # test #11 & unseen tasks.json / smoke.json generation subjects & hero fixtures
        "azalea",
        "rhododendron",
        "grape",
        "grapevine",
        "vitis",
        "parthenocissus",
        "tussock_grass",
        "beech",
        "fagus",
        "viburnum",
        "scots",
        "sylvestris",
        # Unambiguous singular-only species plurals (do NOT add "umbels" — used in train cherry)
        "azaleas",
        "baobabs",
        "wisterias",
        "larches",
        "alders",
        "lupines",
        "currants",
        "sedges",
        "dahlias",
        "junipers",
        "beeches",
        "grapes",
        "grapevines",
        "viburnums",
    }
)

# Sanitization table for corpus_train descriptions that incidentally mention a held-out genus
# (e.g. `fruit_berry_bush` mentions `(Ribes uva-crispa)` while `fruit_currant_herb` is in val).
_DESCRIPTION_SANITIZE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\(\s*Ribes\s+[^)]+\)", re.IGNORECASE), ""),
    (re.compile(r"\bRibes\b", re.IGNORECASE), "gooseberry"),
)


@dataclass(frozen=True, slots=True)
class CaptionOverride:
    """Optional external paraphrase override for one record or caption key."""

    instruction: str | None = None
    assistant_rationale: str | None = None
    critique_rationale: str | None = None


def load_caption_overrides(path: Path | None) -> dict[str, CaptionOverride]:
    """Load an optional `--captions-json` override map (`key -> {instruction, ...}`)."""
    if path is None:
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"captions override JSON must be an object, got {type(raw).__name__}")
    out: dict[str, CaptionOverride] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("captions override keys must be non-empty strings")
        if isinstance(val, str):
            out[key] = CaptionOverride(instruction=val.strip() or None)
        elif isinstance(val, dict):
            instr = val.get("instruction")
            asst = val.get("assistant_rationale")
            crit = val.get("critique_rationale")
            for fname, fval in (
                ("instruction", instr),
                ("assistant_rationale", asst),
                ("critique_rationale", crit),
            ):
                if fval is not None and not isinstance(fval, str):
                    raise ValueError(
                        f"captions[{key!r}].{fname} must be a string or null, "
                        f"got {type(fval).__name__}"
                    )
            out[key] = CaptionOverride(
                instruction=instr.strip() if isinstance(instr, str) and instr.strip() else None,
                assistant_rationale=(
                    asst.strip() if isinstance(asst, str) and asst.strip() else None
                ),
                critique_rationale=crit.strip() if isinstance(crit, str) and crit.strip() else None,
            )
        else:
            raise ValueError(
                f"captions[{key!r}] must be a string or object, got {type(val).__name__}"
            )
    return out


def _clean_description(desc: str) -> str:
    cleaned = desc.strip()
    for pat, repl in _DESCRIPTION_SANITIZE_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).replace(" ,", ",").strip()
    return cleaned


def extract_geom_metrics(stats: Mapping[str, Any]) -> dict[str, float]:
    """Extract key scalar morphology metrics from a `rubberplant stats` JSON dict."""
    geom = stats.get("geometry") if isinstance(stats.get("geometry"), Mapping) else {}
    bbox = geom.get("bbox") if isinstance(geom.get("bbox"), Mapping) else {}
    bmin = bbox.get("min") if isinstance(bbox.get("min"), list) else [0.0, 0.0, 0.0]
    bmax = bbox.get("max") if isinstance(bbox.get("max"), list) else [0.0, 0.0, 0.0]

    def _f(val: Any, default: float = 0.0) -> float:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return default
        fv = float(val)
        return fv if math.isfinite(fv) else default

    bos = geom.get("branch_order") if isinstance(geom.get("branch_order"), list) else []
    max_order = 0
    for entry in bos:
        if isinstance(entry, Mapping):
            o = entry.get("order")
            if isinstance(o, int) and not isinstance(o, bool) and o > max_order:
                max_order = o

    height = _f(geom.get("height"))
    cw = _f(geom.get("crown_width"))
    aspect = _f(geom.get("aspect_ratio"))
    segs = _f(geom.get("segment_count"))
    polys = _f(geom.get("polygon_count"))
    gcs = _f(geom.get("gc_count"))
    surfs = _f(geom.get("surface_count"))
    axial = resolve_metric(stats, "geometry.axial_segment_count")
    lean_mag = resolve_metric(stats, "geometry.lean_magnitude")
    total_len = _f(geom.get("total_segment_length"))
    wmax = _f(geom.get("width_max"))
    min_y = _f(bmin[1]) if len(bmin) == 3 else 0.0
    max_y = _f(bmax[1]) if len(bmax) == 3 else 0.0

    return {
        "height": height,
        "crown_width": cw,
        "aspect_ratio": aspect,
        "segment_count": segs,
        "axial_segment_count": axial if axial is not None else segs,
        "polygon_count": polys,
        "gc_count": gcs,
        "surface_count": surfs,
        "total_primitives": segs + polys + gcs + surfs,
        "foliage_primitives": polys + gcs + surfs,
        "total_segment_length": total_len,
        "width_max": wmax,
        "min_y": min_y,
        "max_y": max_y,
        "max_branch_order": float(max_order),
        "lean_magnitude": lean_mag if lean_mag is not None else 0.0,
    }


def _fmt_num(val: float, digits: int = 3) -> str:
    if abs(val) < 1e-12:
        return "0"
    return f"{val:.{digits}g}"


def _pct_int(ratio: float) -> int:
    return max(5, int(round(abs(ratio - 1.0) * 100.0)))


def _conservative_target_ratio(ratio: float) -> tuple[str, float]:
    """Return `(direction, target_ratio)` with comfortable margin between 1.0 and `ratio`."""
    if ratio > 1.0:
        # Target ~55% of the observed increase, minimum +8%
        margin_ratio = round(1.0 + max(0.08, (ratio - 1.0) * 0.55), 2)
        margin_ratio = min(margin_ratio, round(ratio - 0.01, 2))
        if margin_ratio <= 1.02:
            margin_ratio = round(1.0 + (ratio - 1.0) * 0.5, 3)
        return "increase", margin_ratio
    margin_ratio = round(1.0 - max(0.08, (1.0 - ratio) * 0.55), 2)
    margin_ratio = max(margin_ratio, round(ratio + 0.01, 2))
    if margin_ratio >= 0.98:
        margin_ratio = round(1.0 - (1.0 - ratio) * 0.5, 3)
    return "decrease", margin_ratio


# Metric descriptors for natural botanical + quantitative phrasing
_AXIS_PHRASES: dict[str, tuple[str, str, str]] = {
    # metric_key -> (stats_path, increase_phrase, decrease_phrase)
    "height": (
        "geometry.height",
        "make the plant taller",
        "make the plant shorter and more compact",
    ),
    "crown_width": (
        "geometry.crown_width",
        "widen the horizontal canopy spread",
        "narrow the canopy width into a tighter silhouette",
    ),
    "width_max": (
        "geometry.width_max",
        "thicken the main stem/trunk diameter",
        "make the trunk and primary stems more slender",
    ),
    "total_segment_length": (
        "geometry.total_segment_length",
        "increase overall branch length and reach",
        "shorten total branch length for a tighter frame",
    ),
    "axial_segment_count": (
        "geometry.axial_segment_count",
        "increase axial branching segment density",
        "reduce axial segment count for a sparser frame",
    ),
    "gc_count": (
        "geometry.gc_count",
        "increase the number of swept generalized-cylinder organs/foliage",
        "reduce the generalized-cylinder organ density",
    ),
    "polygon_count": (
        "geometry.polygon_count",
        "increase polygon foliage density",
        "thin out the polygon leaf count",
    ),
    "aspect_ratio": (
        "geometry.aspect_ratio",
        "give the silhouette a taller, more upright aspect ratio",
        "give the silhouette a broader, lower aspect ratio",
    ),
}


@dataclass(frozen=True, slots=True)
class ParamDeltaAnalysis:
    """Measured morphological changes between `before_stats` and `after_stats`."""

    primary_axes: tuple[tuple[str, float, float, float], ...]  # (key, before, after, ratio)
    preserved_axes: tuple[tuple[str, float], ...]  # (key, ratio)
    lean_delta: float
    meaningful: bool


def analyze_param_deltas(
    before_stats: Mapping[str, Any],
    after_stats: Mapping[str, Any],
    *,
    min_rel_delta: float = 0.10,
) -> ParamDeltaAnalysis:
    """Identify meaningfully shifted primary axes (`>= 10%`) and preserved axes."""
    bm = extract_geom_metrics(before_stats)
    am = extract_geom_metrics(after_stats)

    shifted: list[tuple[str, float, float, float]] = []
    preserved: list[tuple[str, float]] = []

    check_keys = (
        "height",
        "crown_width",
        "width_max",
        "total_segment_length",
        "axial_segment_count",
        "gc_count",
        "polygon_count",
        "aspect_ratio",
    )
    for key in check_keys:
        bv, av = bm[key], am[key]
        if bv > 1e-6 and av > 1e-6:
            ratio = av / bv
            rel = abs(ratio - 1.0)
            if rel >= min_rel_delta:
                shifted.append((key, bv, av, ratio))
            elif rel <= 0.12 and key in ("height", "crown_width", "width_max"):
                preserved.append((key, ratio))

    # Prefer primary shape axes (height, crown_width, width_max, total_segment_length) first
    priority = {
        "height": 0,
        "crown_width": 0,
        "width_max": 1,
        "total_segment_length": 2,
        "gc_count": 2,
        "polygon_count": 2,
        "axial_segment_count": 3,
        "aspect_ratio": 4,
    }
    shifted.sort(key=lambda item: (priority.get(item[0], 5), -abs(item[3] - 1.0)))

    lean_delta = am["lean_magnitude"] - bm["lean_magnitude"]
    meaningful = bool(shifted) or abs(lean_delta) >= 0.12
    return ParamDeltaAnalysis(
        primary_axes=tuple(shifted[:2]),
        preserved_axes=tuple(preserved[:2]),
        lean_delta=lean_delta,
        meaningful=meaningful,
    )


def build_param_edit_instruction(
    source: SourceArchetype,
    op: str,
    metadata: Mapping[str, Any],
    before_stats: Mapping[str, Any],
    after_stats: Mapping[str, Any],
    rng: random.Random,
    *,
    override: CaptionOverride | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Generate a grounded `param_edit` user instruction + verified CLI-only GRPO assertions."""
    delta = analyze_param_deltas(before_stats, after_stats)
    bm = extract_geom_metrics(before_stats)
    am = extract_geom_metrics(after_stats)
    assertions: list[dict[str, Any]] = []
    clauses: list[str] = []

    if delta.primary_axes:
        for key, _bv, _av, ratio in delta.primary_axes:
            stats_path, inc_phrase, dec_phrase = _AXIS_PHRASES[key]
            direction, target_ratio = _conservative_target_ratio(ratio)
            pct = _pct_int(target_ratio)
            if direction == "increase":
                phrase = rng.choice(
                    [
                        f"{inc_phrase} (`{key}` +{pct}%, >= {target_ratio:.2f}x starter)",
                        f"{inc_phrase}, raising `{key}` to >= {target_ratio:.2f}x starter",
                        f"increase `{key}` by at least {pct}% to {inc_phrase}",
                    ]
                )
                assertions.append(
                    {
                        "kind": "stats_ratio_vs_starter",
                        "metric": stats_path,
                        "min_ratio": target_ratio,
                        "role": "target",
                    }
                )
            else:
                phrase = rng.choice(
                    [
                        f"{dec_phrase} (`{key}` -{pct}%, <= {target_ratio:.2f}x starter)",
                        f"{dec_phrase}, bringing `{key}` to <= {target_ratio:.2f}x starter",
                        f"reduce `{key}` by at least {pct}% to {dec_phrase}",
                    ]
                )
                assertions.append(
                    {
                        "kind": "stats_ratio_vs_starter",
                        "metric": stats_path,
                        "max_ratio": target_ratio,
                        "role": "target",
                    }
                )
            clauses.append(phrase)
    elif abs(delta.lean_delta) >= 0.12:
        if delta.lean_delta > 0:
            target_lean = round(bm["lean_magnitude"] + delta.lean_delta * 0.55, 3)
            clauses.append(
                "increase the plant's lateral wind lean via `tropism` "
                f"(`lean_magnitude >= {target_lean:.2f}`)"
            )
            assertions.append(
                {
                    "kind": "stats_range",
                    "metric": "geometry.lean_magnitude",
                    "min": target_lean,
                    "role": "target",
                }
            )
        else:
            target_lean = round(bm["lean_magnitude"] + delta.lean_delta * 0.55, 3)
            clauses.append(
                "straighten the plant's lateral lean "
                f"(`lean_magnitude <= {max(0.02, target_lean):.2f}`)"
            )
            assertions.append(
                {
                    "kind": "stats_range",
                    "metric": "geometry.lean_magnitude",
                    "max": max(0.02, target_lean),
                    "role": "target",
                }
            )

    # Preservation clause + EditPreservationAssertion
    pres_spec: dict[str, Any] = {
        "kind": "edit_preservation",
        "role": "preservation",
        "anchor_xz_origin": True,
    }
    pres_clauses: list[str] = []
    primary_keys = {k for k, _, _, _ in delta.primary_axes}

    for axis_key, ratio_field in (
        ("height", "height_ratio"),
        ("crown_width", "crown_width_ratio"),
        ("width_max", "width_max_ratio"),
    ):
        if axis_key in primary_keys:
            continue
        bv, av = bm[axis_key], am[axis_key]
        if bv > 1e-6 and av > 1e-6:
            r = av / bv
            if 0.85 <= r <= 1.15:
                lo = round(min(0.80, r - 0.15), 2)
                hi = round(max(1.22, r + 0.15), 2)
                pres_spec[ratio_field] = [max(0.10, lo), hi]
                if len(pres_clauses) < 2:
                    pres_clauses.append(f"keeping `{axis_key}` within ~20% of the starter")

    min_y_dy = am["min_y"] - bm["min_y"]
    if abs(min_y_dy) <= 0.30:
        span = max(0.35, round(abs(min_y_dy) + 0.25, 2))
        pres_spec["min_y_delta"] = [-span, span]

    # Always bound total primitives generously so replacement hacks fail
    if bm["total_primitives"] > 0 and am["total_primitives"] > 0:
        pr = am["total_primitives"] / bm["total_primitives"]
        lo_p = round(max(0.05, min(0.60, pr * 0.70)), 2)
        hi_p = round(max(1.80, pr * 1.50, pr + 0.20), 2)
        if lo_p >= pr:
            lo_p = round(max(0.01, pr * 0.5), 3)
        pres_spec["total_primitives_ratio"] = [lo_p, hi_p]
    assertions.append(pres_spec)

    if op == "param_settings" and metadata.get("setting") == "tropism":
        setting_hint = " by tuning the `settings` tropism vector"
    elif op == "param_settings":
        setting_hint = " by tuning numeric `settings` values"
    elif op == "param_fn_const":
        setting_hint = " by adjusting the shaping constants inside the prelude `fn` helper"
    else:
        setting_hint = (
            " by tuning the existing prelude `let` parameters without rewriting the branching rules"
        )

    target_text = " and ".join(clauses) if clauses else f"re-proportion the {source.title}"
    pres_text = (
        f", while {' and '.join(pres_clauses)}"
        if pres_clauses
        else ", while preserving the plant's core branching structure and origin anchoring"
    )

    templates = [
        f"Edit this {source.title} to {target_text}{setting_hint}{pres_text}.",
        f"Adjust the {source.title} starter{setting_hint} so that you {target_text}{pres_text}.",
        (
            f"Modify the {source.title} morphology to {target_text}{pres_text}. "
            "Keep the existing L-system rule topology intact."
        ),
        f"Tune this {source.title}{setting_hint}: {target_text}{pres_text}.",
    ]
    instruction = (
        override.instruction if (override and override.instruction) else rng.choice(templates)
    )
    return instruction, assertions


def _fmt_signed_pct(ratio: float) -> str:
    if not math.isfinite(ratio):
        return "+0.0%"
    pct = (ratio - 1.0) * 100.0
    if abs(pct) < 0.05:
        pct = 0.0
    sign = "+" if pct >= 0.0 else ""
    return f"{sign}{pct:.1f}%"


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _extract_derivations_hint(source_text: str) -> int | None:
    m = re.search(r"\bderivations\s*=\s*(\d+)\b", source_text)
    return int(m.group(1)) if m else None


def _condense_instruction(instruction: str, *, max_chars: int = 190) -> str:
    one_line = " ".join(instruction.split()).strip()
    if len(one_line) <= max_chars:
        return one_line
    return one_line[: max_chars - 3].rstrip() + "..."


def _build_param_edit_think(
    op: str,
    metadata: Mapping[str, Any],
    before_stats: Mapping[str, Any],
    after_stats: Mapping[str, Any],
    *,
    instruction: str,
    use_instruction_goal: bool = False,
    rng: random.Random,
) -> str:
    """Build grounded Turn-1 `param_edit` `<think>` scratchpad (no fake post-compile stats)."""
    bm = extract_geom_metrics(before_stats)
    # Match build_param_edit_instruction's 0.10 threshold so <think> aligns with preserved axes
    delta = analyze_param_deltas(before_stats, after_stats, min_rel_delta=0.10)

    goal_bits: list[str] = []
    if not use_instruction_goal:
        for key, bv, _av, ratio in delta.primary_axes[:2]:
            _, inc_p, dec_p = _AXIS_PHRASES[key]
            direction, target_ratio = _conservative_target_ratio(ratio)
            pct = _pct_int(target_ratio)
            target_val = bv * target_ratio
            arrow = ">=" if direction == "increase" else "<="
            sign = "+" if direction == "increase" else "-"
            goal_bits.append(
                f"{inc_p if direction == 'increase' else dec_p} "
                f"(`{key}` {arrow} {_fmt_num(target_val)}, ~{sign}{pct}%)"
            )
    goal_line = (
        "; ".join(goal_bits)
        if goal_bits
        else (_condense_instruction(instruction) or "adjust the plant's proportions as requested")
    )

    preserved_names = [f"`{k}`" for k, _ in delta.preserved_axes[:3]]
    pres_clause = (
        f"keep {', '.join(preserved_names)} steady"
        if preserved_names
        else "keep untouched axes and rule topology intact"
    )

    param_steps: list[str] = []
    if op in ("param_let_single", "param_let_multi"):
        for ch in metadata.get("changes") or []:
            if isinstance(ch, Mapping) and "name" in ch:
                name = str(ch["name"])
                ov = _safe_float(ch.get("old"))
                nv = _safe_float(ch.get("new"))
                if ov is None or nv is None:
                    continue
                if abs(ov) > 1e-9 and (ov * nv) > 0.0:
                    fac = nv / ov
                    param_steps.append(
                        f"`{name}`: {_fmt_num(ov)} -> {_fmt_num(nv)} "
                        f"({fac:.2f}x, {_fmt_signed_pct(fac)})"
                    )
                else:
                    param_steps.append(f"`{name}`: {_fmt_num(ov)} -> {_fmt_num(nv)}")
    elif op == "param_settings":
        setting = metadata.get("setting")
        old_s = metadata.get("old")
        new_s = metadata.get("new")
        if setting is not None and old_s is not None and new_s is not None:
            param_steps.append(f"`settings.{setting}`: {old_s} -> {new_s}")
        elif setting is not None:
            param_steps.append(f"`settings.{setting}`")
    elif op == "param_fn_const":
        fn_name = str(metadata.get("fn", "helper"))
        ov = _safe_float(metadata.get("old"))
        nv = _safe_float(metadata.get("new"))
        if ov is not None and nv is not None:
            fac_txt = f" ({nv / ov:.2f}x)" if (abs(ov) > 1e-9 and (ov * nv) > 0.0) else ""
            param_steps.append(
                f"`fn {fn_name}` constant: {_fmt_num(ov)} -> {_fmt_num(nv)}{fac_txt}"
            )
        else:
            param_steps.append(f"`fn {fn_name}` shaping constant")
    param_line = "; ".join(param_steps) if param_steps else "scale prelude constants decisively"

    base_stats_line = (
        f"height={_fmt_num(bm['height'])}, crown_width={_fmt_num(bm['crown_width'])}, "
        f"width_max={_fmt_num(bm['width_max'])}, prims={int(bm['total_primitives'])}"
    )

    styles = [
        (
            f"Goal: {goal_line}; {pres_clause}.\n"
            f"Starter stats: {base_stats_line}.\n"
            f"Parameter math: adjust {param_line}. Because branching lengths/angles compound "
            "across orders, a decisive scale avoids under-shooting the requested ratio.\n"
            "Safety check: production rules, derivation structure, and StartGC/EndGC balance stay "
            "unchanged -> within budget and 0 warnings."
        ),
        (
            f"1. Target: {goal_line} ({pres_clause}).\n"
            f"2. Baseline measurements: {base_stats_line}.\n"
            f"3. Plan: update {param_line} directly in the prelude/header rather than editing "
            "rules, keeping non-target dimensions stable.\n"
            "4. Check: no extra branching calls introduced, widths stay positive, StartGC/EndGC "
            "pairs untouched."
        ),
        (
            f"Inspecting starter telemetry ({base_stats_line}) against the request ({goal_line}):\n"
            f"- Edit parameters: {param_line}.\n"
            f"- Preservation: {pres_clause}; leave axiom and production graph intact.\n"
            "- Sanity: module/primitive counts stay bounded and warning-free."
        ),
        (
            f"Need to {goal_line} while making sure we {pres_clause}.\n"
            f"Current starter has {base_stats_line}.\n"
            f"Computing decisive parameter change: {param_line}.\n"
            "All rule definitions, brackets, and generalized cylinder scopes remain identical."
        ),
        (
            f"Task check: {goal_line}.\n"
            f"From starter stats ({base_stats_line}), tune {param_line} so the requested "
            f"proportion shift crosses the threshold cleanly while we {pres_clause}.\n"
            "Verify: syntax intact, no runaway derivations, no RP03xx warnings."
        ),
        (
            f"Baseline: {base_stats_line}. Objective: {goal_line}.\n"
            f"Strategy: modify {param_line} (surgical prelude/setting change, no rule rewrites) "
            f"to {pres_clause}.\n"
            "Invariants: derivation depth bounded, all widths > 0, clean `.rp` output."
        ),
    ]
    return rng.choice(styles)


def build_param_edit_assistant_turn(
    op: str,
    metadata: Mapping[str, Any],
    before_stats: Mapping[str, Any],
    after_stats: Mapping[str, Any],
    after_source: str,
    *,
    override: CaptionOverride | None = None,
    thinking: bool = False,
    rng: random.Random | None = None,
    instruction: str = "",
) -> str:
    """Generate a concise 2–3 sentence grounded assistant response + fenced ```rp block.

    Describes the exact symbol/value edits and intended morphological direction without
    fabricating exact post-compile `stats` telemetry before the compiler has run.
    """
    delta = analyze_param_deltas(
        before_stats, after_stats, min_rel_delta=0.10 if thinking else 0.06
    )
    dir_notes: list[str] = []
    for key, _bv, _av, ratio in delta.primary_axes[:2]:
        _, inc_phrase, dec_phrase = _AXIS_PHRASES[key]
        dir_notes.append(inc_phrase if ratio > 1.0 else dec_phrase)
    goal_clause = (
        f" to {' and '.join(dir_notes)}"
        if dir_notes
        else " to match the requested proportions"
    )

    if override and override.assistant_rationale:
        rationale = override.assistant_rationale
    elif op in ("param_let_single", "param_let_multi"):
        changes = metadata.get("changes") or []
        change_strs: list[str] = []
        for c in changes:
            if isinstance(c, Mapping) and "name" in c:
                ov = _safe_float(c.get("old"))
                nv = _safe_float(c.get("new"))
                if ov is not None and nv is not None:
                    change_strs.append(f"`{c['name']}` ({_fmt_num(ov)} -> {_fmt_num(nv)})")
        joined = ", ".join(change_strs) if change_strs else "the prelude `let` constants"
        rationale = (
            f"I updated {joined} in the prelude{goal_clause} while keeping the existing "
            "branching productions and rule topology unchanged."
        )
    elif op == "param_settings":
        setting = str(metadata.get("setting", "settings"))
        old_v = metadata.get("old")
        new_v = metadata.get("new")
        rationale = (
            f"I adjusted `{setting}` in the `settings` block from `{old_v}` to `{new_v}`"
            f"{goal_clause} while leaving the branching productions intact."
        )
    elif op == "param_fn_const":
        fn_name = str(metadata.get("fn", "helper"))
        ov_fn = _safe_float(metadata.get("old"))
        nv_fn = _safe_float(metadata.get("new"))
        old_v = _fmt_num(ov_fn if ov_fn is not None else 0.0)
        new_v = _fmt_num(nv_fn if nv_fn is not None else 0.0)
        rationale = (
            f"I tuned the shaping constant in `fn {fn_name}` from `{old_v}` to `{new_v}`"
            f"{goal_clause} without altering the production topology."
        )
    else:
        rationale = (
            f"I updated the prelude parameters{goal_clause} while preserving the branching rules."
        )

    answer = f"{rationale}\n\n```rp\n{after_source.rstrip()}\n```"
    if not thinking:
        return answer
    eff_rng = rng if rng is not None else random.Random(0)
    think = _build_param_edit_think(
        op,
        metadata,
        before_stats,
        after_stats,
        instruction=instruction,
        use_instruction_goal=bool(override and override.instruction),
        rng=eff_rng,
    )
    return format_thinking_response(think, answer)


def build_struct_edit_instruction_and_assertions(
    source: SourceArchetype,
    op: str,
    metadata: Mapping[str, Any],
    before_stats: Mapping[str, Any],
    after_stats: Mapping[str, Any],
    rng: random.Random,
    *,
    override: CaptionOverride | None = None,
    query_mode_override: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Generate grounded `struct_edit` instruction + strictly CLI-only GRPO assertions."""
    bm = extract_geom_metrics(before_stats)
    am = extract_geom_metrics(after_stats)
    assertions: list[dict[str, Any]] = []

    def _ratio_window(bv: float, av: float, *, pad: float = 0.25) -> list[float] | None:
        if bv <= 1e-6 or av <= 1e-6:
            return None
        r = av / bv
        lo = round(max(0.05, min(r * (1.0 - pad), r - 0.15)), 2)
        if lo >= r:
            lo = round(max(0.01, r * 0.5), 3)
        hi = round(max(r * (1.0 + pad), r + 0.15), 2)
        return [lo, hi]

    pres: dict[str, Any] = {
        "kind": "edit_preservation",
        "role": "preservation",
        "anchor_xz_origin": True,
    }
    if (hr := _ratio_window(bm["height"], am["height"])) is not None:
        pres["height_ratio"] = hr
    if (cwr := _ratio_window(bm["crown_width"], am["crown_width"])) is not None:
        pres["crown_width_ratio"] = cwr

    if op in ("struct_strip_weight", "struct_add_weight"):
        rule_hint = ""
        if op == "struct_add_weight" and metadata.get("target_rule"):
            rule_hint = f" (for example on `{metadata['target_rule']}`)"
        templates = [
            (
                f"Convert this deterministic {source.title} into a stochastic L-system using "
                f"`weight` alternatives{rule_hint} so different RNG seeds produce distinct organic "
                "branching silhouettes while preserving overall height and canopy proportions."
            ),
            (
                f"Add stochastic variation with `weight` production branches{rule_hint} to this "
                f"{source.title}, ensuring multiple seeds yield visibly different geometries while "
                f"keeping the plant's scale and structure intact."
            ),
        ]
        assertions.append(
            {
                "kind": "source_contains_token",
                "token": "weight",
                "require_used": True,
                "role": "target",
            }
        )
        assertions.append(
            {
                "kind": "multi_seed_distinct",
                "seeds": [0, 1, 2, 3, 4, 5],
                "min_distinct": 2,
                "min_relative_delta": 0.015,
                "min_silhouette_diff": 0.05,
                "role": "target",
            }
        )
        assertions.append(pres)
    elif op == "struct_inline_fn":
        fn_name = str(metadata.get("inlined_fn", "shape_fn"))
        templates = [
            (
                f"Refactor the repeated inline math expressions in this {source.title} into a "
                f"reusable prelude `fn` helper function (e.g., `fn {fn_name}`) while preserving "
                "identical 3D plant geometry and primitive counts."
            ),
            (
                f"Extract the duplicated shaping calculation in this {source.title} into a "
                "top-level `fn` helper called from the rules, keeping the resulting geometry "
                "and proportions unchanged."
            ),
        ]
        assertions.append(
            {
                "kind": "source_contains_token",
                "token": "fn",
                "require_used": True,
                "role": "target",
            }
        )
        pres["height_ratio"] = [0.92, 1.08]
        pres["crown_width_ratio"] = [0.92, 1.08]
        if bm["total_primitives"] > 0:
            pres["total_primitives_ratio"] = [0.92, 1.08]
        assertions.append(pres)
    elif op == "struct_inline_as":
        as_name = str(metadata.get("inlined_as", "Organ"))
        templates = [
            (
                f"Refactor this {source.title} by introducing a dedicated `as` interpretation "
                f"(homomorphism) rule (such as `{as_name}`) for the repeated drawing geometry so "
                "the growth productions stay clean while emitting identical 3D geometry."
            ),
            (
                f"Extract the repeated leaf/organ drawing commands in this {source.title} into a "
                "reusable `as` homomorphism rule without changing the plant's geometry or scale."
            ),
        ]
        assertions.append(
            {
                "kind": "source_contains_token",
                "token": "as",
                "require_used": True,
                "role": "target",
            }
        )
        pres["height_ratio"] = [0.92, 1.08]
        pres["crown_width_ratio"] = [0.92, 1.08]
        if bm["total_primitives"] > 0:
            pres["total_primitives_ratio"] = [0.92, 1.08]
        assertions.append(pres)
    elif op == "struct_strip_query_p":
        is_ground = (
            query_mode_override == "ground_prune"
            if query_mode_override is not None
            else (bm["min_y"] < am["min_y"] - 0.08)
        )
        if is_ground:
            min_y_lo = round(am["min_y"] - 0.35, 2)
            min_y_hi = round(am["min_y"] + 0.35, 2)
            templates = [
                (
                    f"Notice this {source.title} currently reaches `min_y={_fmt_num(bm['min_y'])}`."
                    " Add environmental `?P(x, y, z)` position queries so branches stop near the "
                    f"ground (`bbox.min[1]` in `[{min_y_lo}, {min_y_hi}]`) while preserving the "
                    "upper canopy."
                ),
                (
                    f"Add environmental `?P` position-query pruning to this {source.title} so "
                    f"downward shoots halt near ground (`bbox.min[1]` in `[{min_y_lo}, {min_y_hi}]`"
                    ") without stripping the rest of the crown."
                ),
            ]
            assertions.append(
                {
                    "kind": "source_contains_token",
                    "token": "?P",
                    "require_used": True,
                    "role": "target",
                }
            )
            assertions.append(
                {
                    "kind": "stats_range",
                    "metric": "geometry.bbox.min[1]",
                    "min": min_y_lo,
                    "max": min_y_hi,
                    "role": "target",
                }
            )
            assertions.append(
                {
                    "kind": "query_boundary_response",
                    "mode": "ground_prune",
                    "shift_down": 1.0,
                    "shift_up": 2.0,
                    "min_drop_frac": 0.05,
                    "require_upward_growth": False,
                    "role": "target",
                }
            )
        else:
            templates = [
                (
                    f"Add environmental `?P(x, y, z)` boundary pruning to this {source.title} so "
                    f"shoots extending outside the target crown envelope are clipped cleanly while "
                    f"keeping dense interior branching."
                ),
                (
                    f"Use `?P` position queries in this {source.title} to enforce a spatial crown "
                    f"boundary that prunes exterior shoots while preserving the inner structure."
                ),
            ]
            assertions.append(
                {
                    "kind": "source_contains_token",
                    "token": "?P",
                    "require_used": True,
                    "role": "target",
                }
            )
            assertions.append(
                {
                    "kind": "query_boundary_response",
                    "mode": "crown_prune",
                    "min_drop_frac": 0.05,
                    "role": "target",
                }
            )
        assertions.append(pres)
    elif op == "struct_truncate_order":
        before_ord = int(metadata.get("before_max_order", int(bm["max_branch_order"])))
        after_ord = int(metadata.get("after_max_order", int(am["max_branch_order"])))
        added_ax = max(1, int(am["axial_segment_count"] - bm["axial_segment_count"]))
        min_added = max(2, int(added_ax * 0.40))
        templates = [
            (
                f"Expand this {source.title} by adding a finer hierarchical branching tier "
                f"(growing `max_branch_order` from {before_ord} to at least {after_ord} with real "
                "secondary twigs and foliage) while keeping the trunk and primary scaffold intact."
            ),
            (
                f"Add an extra higher-order tier of lateral twigs to this {source.title} so "
                f"`max_branch_order` reaches at least {after_ord} (adding >= {min_added} axial "
                "segments), preserving the primary bough scaffold."
            ),
        ]
        use_gc = am["gc_count"] > bm["gc_count"] or am["segment_count"] <= bm["segment_count"]
        len_ratio = (
            am["total_segment_length"] / bm["total_segment_length"]
            if bm["total_segment_length"] > 1e-6
            else 1.05
        )
        assertions.append(
            {
                "kind": "branch_order_growth",
                "min_new_orders": 1,
                "min_existing_order_length_ratio": 0.35,
                "min_higher_segments": max(2, min(min_added, 12)),
                "min_higher_length_frac": 0.02,
                "min_added_segments": min(min_added, max(2, added_ax - 1)),
                "min_total_length_ratio": round(max(1.01, min(1.05, (1.0 + len_ratio) * 0.5)), 2),
                "min_crown_width_ratio": round(
                    max(0.70, min(0.90, (am["crown_width"] / max(bm["crown_width"], 1e-6)) * 0.85)),
                    2,
                ),
                "min_horiz_spread_ratio": 0.65,
                "count_gc_spans": use_gc,
                "role": "target",
            }
        )
        assertions.append(pres)
    elif op == "struct_strip_gc_organs":
        gc_delta = max(1, int(metadata.get("gc_delta", am["gc_count"] - bm["gc_count"])))
        min_gc_delta = max(1, int(math.floor(gc_delta * 0.55)))
        organ_word = {
            "conifers": "cones",
            "flowers": "flower buds or capsules",
            "fruiting_herbs": "fruits or berries",
        }.get(source.category, "fruits, cones, or buds")
        templates = [
            (
                f"Add 3D pinched generalized-cylinder {organ_word} (`StartGC` + `ContourCircle` "
                f"with `!(0)` closed tips) distributed along the branches of this {source.title}, "
                f"raising `gc_count` by at least {min_gc_delta} while preserving the woody frame."
            ),
            (
                f"Populate this {source.title} with closed `StartGC` + `ContourCircle` "
                f"{organ_word} (raising `gc_count` by at least {min_gc_delta}), leaving the trunk, "
                "limbs, and overall crown proportions intact."
            ),
        ]
        assertions.append(
            {
                "kind": "source_contains_token",
                "token": "StartGC",
                "require_used": True,
                "role": "target",
            }
        )
        assertions.append(
            {
                "kind": "source_contains_token",
                "token": "ContourCircle",
                "require_used": True,
                "role": "target",
            }
        )
        assertions.append(
            {
                "kind": "stats_delta_vs_starter",
                "metric": "geometry.gc_count",
                "min_delta": float(min_gc_delta),
                "role": "target",
            }
        )
        assertions.append(pres)
    elif op == "struct_poly_gc_swap":
        swap_dir = str(metadata.get("swap_direction", "poly_to_gc"))
        contour = str(metadata.get("contour", "ContourCup"))
        target_rule = str(metadata.get("target_rule", "leaf"))
        if swap_dir == "poly_to_gc":
            gc_gain = max(1, int((am["gc_count"] - bm["gc_count"]) * 0.55))
            templates = [
                (
                    f"Upgrade the flat `{{ . }}` polygon leaves in `{target_rule}` of this "
                    f"{source.title} to sculpted 3D generalized-cylinder blades using `StartGC` "
                    f"and `{contour}` (`gc_count` increasing by at least {gc_gain}), preserving "
                    "the woody skeleton."
                ),
                (
                    f"Replace the polygon foliage in `{target_rule}` of this {source.title} with "
                    f"swept `StartGC` + `{contour}` blades (adding at least {gc_gain} GCs) while "
                    f"keeping overall height and canopy width consistent."
                ),
            ]
            assertions.append(
                {
                    "kind": "source_contains_token",
                    "token": "StartGC",
                    "require_used": True,
                    "role": "target",
                }
            )
            assertions.append(
                {
                    "kind": "source_contains_token",
                    "token": contour,
                    "require_used": True,
                    "role": "target",
                }
            )
            assertions.append(
                {
                    "kind": "stats_delta_vs_starter",
                    "metric": "geometry.gc_count",
                    "min_delta": float(gc_gain),
                    "role": "target",
                }
            )
        else:
            poly_gain = max(1, int((am["polygon_count"] - bm["polygon_count"]) * 0.55))
            templates = [
                (
                    f"Convert the swept generalized-cylinder blades in `{target_rule}` of this "
                    f"{source.title} into lightweight `{{ . }}` polygon leaves (`polygon_count` "
                    f"increasing by at least {poly_gain} and `gc_count` decreasing), preserving "
                    "the branching structure."
                ),
                (
                    f"Simplify the generalized-cylinder foliage in `{target_rule}` of this "
                    f"{source.title} to flat `{{ . }}` polygon leaves (adding at least {poly_gain} "
                    f"polygons and lowering `gc_count`) while keeping canopy proportions intact."
                ),
            ]
            assertions.append(
                {
                    "kind": "stats_delta_vs_starter",
                    "metric": "geometry.polygon_count",
                    "min_delta": float(poly_gain),
                    "role": "target",
                }
            )
            assertions.append(
                {
                    "kind": "stats_delta_vs_starter",
                    "metric": "geometry.gc_count",
                    "max_delta": -1.0,
                    "role": "target",
                }
            )
        assertions.append(pres)
    else:
        templates = [
            (
                f"Perform the requested structural refinement on this {source.title} "
                "while preserving scale."
            )
        ]
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.total_primitives",
                "min": max(1.0, am["total_primitives"] * 0.5),
                "role": "target",
            }
        )
        assertions.append(pres)

    instruction = (
        override.instruction if (override and override.instruction) else rng.choice(templates)
    )
    return instruction, assertions


def _build_struct_edit_think(
    op: str,
    metadata: Mapping[str, Any],
    before_stats: Mapping[str, Any],
    after_source: str,
    *,
    rng: random.Random,
) -> str:
    """Build grounded Turn-1 `struct_edit` `<think>` scratchpad with grammar invariants."""
    bm = extract_geom_metrics(before_stats)
    deriv = _extract_derivations_hint(after_source)
    deriv_note = f"`derivations = {deriv}`" if deriv is not None else "bounded derivations"
    base_line = (
        f"height={_fmt_num(bm['height'])}, crown_width={_fmt_num(bm['crown_width'])}, "
        f"orders={int(bm['max_branch_order']) + 1}, gc={int(bm['gc_count'])}, "
        f"poly={int(bm['polygon_count'])}"
    )

    if op in ("struct_strip_weight", "struct_add_weight"):
        rules = [
            str(r.get("rule"))
            for r in (metadata.get("stripped_rules") or [])
            if isinstance(r, Mapping) and r.get("rule")
        ]
        target = ", ".join(f"`{r}`" for r in rules[:3]) or (
            f"`{metadata['target_rule']}`" if metadata.get("target_rule") else "active branch rule"
        )
        plan = f"add stochastic `weight` alternatives on {target}"
        invariants = (
            "`weight` branches go strictly after `:` (never inside module strings), "
            "with distinct branch angles/lengths so different seeds diverge cleanly while "
            "preserving starter scale"
        )
    elif op == "struct_inline_fn":
        fn_name = str(metadata.get("inlined_fn", "shape_fn"))
        sites = metadata.get("call_sites", 1)
        plan = f"extract repeated shaping math across {sites} site(s) into prelude `fn {fn_name}`"
        invariants = (
            "place pure non-recursive `fn` in the prelude before rules, call it identically at "
            "each site so height, crown_width, and primitive counts stay unchanged"
        )
    elif op == "struct_inline_as":
        as_name = str(metadata.get("inlined_as", "Organ"))
        sites = metadata.get("call_sites", 1)
        plan = f"move repeated drawing body from {sites} site(s) into `{as_name} as ...`"
        invariants = (
            "single-pass `as` homomorphism emits drawing commands directly (no chained `as`), "
            "keeping 3D geometry identical to starter"
        )
    elif op == "struct_strip_query_p":
        rules = [str(r) for r in (metadata.get("stripped_rules") or [])][:3]
        target = ", ".join(f"`{r}`" for r in rules) or "active shoot rules"
        plan = (
            f"insert `?P(0, 0, 0)` query emitters and left-context `?P(x, y, z) <` "
            f"guards on {target}"
        )
        invariants = (
            "every `?P(0, 0, 0)` must precede its guarded apex, use `empty` when pruning, and "
            "include `?P(_, _, _) -> empty;` cleanup (never place `?P` inside `as` rules)"
        )
    elif op == "struct_truncate_order":
        target = str(metadata.get("target_rule", "twig"))
        plan = f"add a higher-order lateral twig tier off `{target}` inside bracketed `[ ... ]`"
        invariants = (
            "keep trunk and primary scaffold intact, use real axial `F` or GC spans at the new "
            "order, and verify branching factor stays well below 200k modules"
        )
    elif op == "struct_strip_gc_organs":
        organs = [str(o) for o in (metadata.get("stripped_organs") or [])][:3]
        target = ", ".join(f"`{o}`" for o in organs) or "terminal organ rules"
        plan = f"attach pinched `StartGC` + `ContourCircle` organs ({target}) on branch nodes"
        invariants = (
            "balance `StartGC` and `EndGC` inside the exact same `[ ... ]` scope (avoid RP0305), "
            "pinch ends with `!(0)` on closed `ContourCircle`, and preserve woody scaffold"
        )
    elif op == "struct_poly_gc_swap":
        target = str(metadata.get("target_rule", "leaf"))
        contour = str(metadata.get("contour", "ContourCup"))
        if metadata.get("swap_direction") == "poly_to_gc":
            plan = f"replace `{target}` polygon leaves with `StartGC` + `{contour}` swept blades"
            invariants = (
                "keep `StartGC` and `EndGC` balanced in the same bracket level (no RP0305), "
                "set positive blade widths, and preserve trunk/branch skeleton"
            )
        else:
            plan = f"simplify `{target}` swept GC blades into `{{ . }}` polygon leaves"
            invariants = (
                "keep `{ ... }` polygons closed with valid `.` vertices (no RP0303/RP0304) "
                "and preserve canopy dimensions"
            )
    else:
        plan = "apply the requested structural grammar transformation"
        invariants = "preserve starter scaffold, balance brackets/GCs, stay within module budget"

    styles = [
        (
            f"Starter baseline: {base_line}.\n"
            f"Structural plan: {plan}.\n"
            f"Grammar invariants: {invariants}.\n"
            f"Budget check: {deriv_note}; keep untouched prelude constants and trunk rules intact."
        ),
        (
            f"1. Inspect starter ({base_line}) and target structural edit.\n"
            f"2. Action: {plan}.\n"
            f"3. Rules check: {invariants}.\n"
            f"4. Verify {deriv_note} stays bounded and warning-free."
        ),
        (
            f"Target grammar upgrade: {plan} (base: {base_line}).\n"
            f"- Key invariants: {invariants}.\n"
            f"- Preservation & budget: keep existing frame, {deriv_note}, zero RP03xx warnings."
        ),
        (
            f"Current scaffold has {base_line}. To fulfill the edit cleanly, {plan}.\n"
            f"Double-check constraints: {invariants}.\n"
            f"Sanity: {deriv_note}, all statements semicolon-terminated, non-empty 3D geometry."
        ),
        (
            f"Planning structural refactor on starter ({base_line}): {plan}.\n"
            f"Must satisfy: {invariants}.\n"
            f"Keeping {deriv_note} and primary proportions preserved with 0 warnings."
        ),
        (
            f"Edit breakdown: {plan}.\n"
            f"Baseline metrics: {base_line}. Invariants to enforce: {invariants}.\n"
            f"Confirm {deriv_note}, valid syntax, and preserved anchor/silhouette."
        ),
    ]
    return rng.choice(styles)


def build_struct_edit_assistant_turn(
    op: str,
    metadata: Mapping[str, Any],
    before_stats: Mapping[str, Any],
    after_stats: Mapping[str, Any],
    after_source: str,
    *,
    override: CaptionOverride | None = None,
    thinking: bool = False,
    rng: random.Random | None = None,
) -> str:
    """Generate concise 2–3 sentence grounded assistant response for `struct_edit`.

    Focuses on the concrete grammar edit without fabricating exact post-compile `stats`
    telemetry before compilation.
    """
    del after_stats

    if override and override.assistant_rationale:
        rationale = override.assistant_rationale
    elif op == "struct_strip_weight":
        rules = [
            str(r.get("rule"))
            for r in (metadata.get("stripped_rules") or [])
            if isinstance(r, Mapping) and r.get("rule")
        ]
        rtxt = ", ".join(f"`{r}`" for r in rules[:3]) or "the branching productions"
        rationale = (
            f"I introduced stochastic `weight` alternatives on {rtxt} so different RNG seeds "
            "produce distinct organic branching silhouettes while keeping the overall scaffold "
            "and proportions aligned with the starter."
        )
    elif op == "struct_add_weight":
        target_rule = str(metadata.get("target_rule", "branch"))
        rationale = (
            f"I split `{target_rule}` into stochastic `weight` alternatives (0.55 / 0.45) to add "
            "controlled multi-seed asymmetry while preserving the starter scale and structure."
        )
    elif op == "struct_inline_fn":
        fn_name = str(metadata.get("inlined_fn", "helper"))
        sites = metadata.get("call_sites", 1)
        rationale = (
            f"I factored the repeated shaping expression across {sites} call site(s) into a "
            f"reusable prelude helper `fn {fn_name}`, keeping the resulting geometry unchanged."
        )
    elif op == "struct_inline_as":
        as_name = str(metadata.get("inlined_as", "Organ"))
        sites = metadata.get("call_sites", 1)
        rationale = (
            f"I extracted the repeated drawing body from {sites} site(s) into a dedicated "
            f"`{as_name} as ...` homomorphism rule while preserving identical 3D geometry."
        )
    elif op == "struct_strip_query_p":
        rules = [str(r) for r in (metadata.get("stripped_rules") or [])][:3]
        rtxt = ", ".join(f"`{r}`" for r in rules) or "the active growth rules"
        rationale = (
            f"I added `?P(0, 0, 0)` query emitters and left-context `?P` boundary guards on {rtxt} "
            "(with a `?P(_, _, _) -> empty;` cleanup rule) so out-of-bounds shoots prune cleanly "
            "while keeping the interior canopy intact."
        )
    elif op == "struct_truncate_order":
        target_rule = str(metadata.get("target_rule", "twig"))
        rationale = (
            f"I extended `{target_rule}` with an additional higher-order lateral twig tier to "
            "populate finer axial branches while preserving the trunk and primary scaffold."
        )
    elif op == "struct_strip_gc_organs":
        organs = [str(o) for o in (metadata.get("stripped_organs") or [])][:3]
        otxt = ", ".join(f"`{o}`" for o in organs) or "the terminal organ rules"
        rationale = (
            f"I added closed pinched `StartGC` + `ContourCircle` organ rules ({otxt}) onto the "
            "terminal branch nodes while leaving the woody skeleton and proportions intact."
        )
    elif op == "struct_poly_gc_swap":
        target_rule = str(metadata.get("target_rule", "leaf"))
        contour = str(metadata.get("contour", "ContourCup"))
        if metadata.get("swap_direction") == "poly_to_gc":
            rationale = (
                f"I upgraded the `{target_rule}` flat polygon leaves to swept `StartGC` + "
                f"`{contour}` generalized-cylinder blades while preserving the branching frame."
            )
        else:
            rationale = (
                f"I simplified the swept generalized-cylinder blades in `{target_rule}` into "
                "lightweight `{ . }` polygon leaves while keeping the canopy proportions intact."
            )
    else:
        rationale = (
            "I applied the requested structural grammar edit while preserving core proportions."
        )

    answer = f"{rationale}\n\n```rp\n{after_source.rstrip()}\n```"
    if not thinking:
        return answer
    eff_rng = rng if rng is not None else random.Random(0)
    think = _build_struct_edit_think(op, metadata, before_stats, after_source, rng=eff_rng)
    return format_thinking_response(think, answer)


def build_generation_instruction_and_assertions(
    source: SourceArchetype,
    stats: Mapping[str, Any],
    source_text: str,
    rng: random.Random,
    *,
    banned_tokens: frozenset[str] | set[str] = UNSEEN_BENCH_BANNED_TOKENS,
    override: CaptionOverride | None = None,
    required_feature_hint: str | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Generate a botanical + quantitative `generation` instruction + CLI-only assertions."""
    m = extract_geom_metrics(stats)
    feats = detect_rp_features(source_text)
    assertions: list[dict[str, Any]] = []

    desc_clean = _clean_description(source.description)
    # Strip any lingering banned token from subject text defensively
    title_clean = source.title
    if find_banned_token_hits(title_clean, banned_tokens):
        title_clean = f"{source.category.replace('_', ' ')} specimen"
    if find_banned_token_hits(desc_clean, banned_tokens):
        desc_clean = f"a 3D {source.category.replace('_', ' ')} botanical specimen"

    # Quantitative constraints bracketing the actual target stats — EVERY asserted bound
    # is stated explicitly in `spec_bits` so GRPO rollouts never face hidden bounds!
    spec_bits: list[str] = []
    if m["height"] >= 0.4:
        h_min = round(m["height"] * 0.65, 2)
        h_max = round(m["height"] * 1.60, 2)
        spec_bits.append(f"`height` in `[{h_min}, {h_max}]` (around {_fmt_num(m['height'])})")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.height",
                "min": h_min,
                "max": h_max,
                "role": "target",
            }
        )

    if m["crown_width"] >= 0.25:
        cw_min = round(m["crown_width"] * 0.60, 2)
        spec_bits.append(f"`crown_width >= {cw_min}`")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.crown_width",
                "min": cw_min,
                "role": "target",
            }
        )

    if 0.15 <= m["aspect_ratio"] <= 8.0:
        ar_lo = round(max(0.08, m["aspect_ratio"] * 0.55), 2)
        ar_hi = round(m["aspect_ratio"] * 1.75, 2)
        spec_bits.append(f"`aspect_ratio` in `[{ar_lo}, {ar_hi}]`")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.aspect_ratio",
                "min": ar_lo,
                "max": ar_hi,
                "role": "target",
            }
        )

    if m["total_primitives"] >= 20:
        p_min = max(15, int(m["total_primitives"] * 0.50))
        spec_bits.append(f"`total_primitives >= {p_min}`")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.total_primitives",
                "min": float(p_min),
                "role": "target",
            }
        )

    # Grounding or subterranean roots/cascade check
    if m["min_y"] < -0.5:
        y_cap = round(m["min_y"] * 0.60, 2)
        spec_bits.append(f"extending below ground (`bbox.min[1] <= {y_cap}`)")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.bbox.min[1]",
                "max": y_cap,
                "role": "target",
            }
        )
    elif -0.35 <= m["min_y"] <= 0.35:
        y_lo = round(min(-0.35, m["min_y"] - 0.25), 2)
        y_hi = round(max(0.35, m["min_y"] + 0.25), 2)
        spec_bits.append(f"grounded near `y = 0` (`bbox.min[1]` in `[{y_lo}, {y_hi}]`)")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.bbox.min[1]",
                "min": y_lo,
                "max": y_hi,
                "role": "target",
            }
        )

    # Pick genuine language feature requirements present in the target `.rp`.
    # Every asserted token is also emitted in `feat_phrases`, and `required_feature_hint`
    # guarantees Critique-refine Turn 1 prompts explicitly ask for the ablated feature!
    feat_phrases: list[str] = []
    added_tokens: set[str] = set()

    def _add_token_assertion(tok: str) -> None:
        if tok not in added_tokens:
            added_tokens.add(tok)
            assertions.append(
                {
                    "kind": "source_contains_token",
                    "token": tok,
                    "require_used": True,
                    "role": "target",
                }
            )

    if required_feature_hint == "multi_order" and m["max_branch_order"] >= 1:
        ord_min = int(m["max_branch_order"])
        spec_bits.append(f"multi-order branching (`max_branch_order >= {ord_min}`)")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.max_branch_order",
                "min": float(ord_min),
                "role": "target",
            }
        )

    if "StartGC" in feats and m["gc_count"] >= 2:
        gc_min = max(2, int(m["gc_count"] * 0.50))
        if required_feature_hint == "StartGC_organs" and "ContourCircle" in feats:
            contour_tok: str | None = "ContourCircle"
        elif required_feature_hint == "sculpted_gc" and "ContourCup" in feats:
            contour_tok = "ContourCup"
        elif required_feature_hint == "sculpted_gc" and "ContourV" in feats:
            contour_tok = "ContourV"
        elif "ContourCup" in feats:
            contour_tok = "ContourCup"
        elif "ContourV" in feats:
            contour_tok = "ContourV"
        elif "ContourCircle" in feats:
            contour_tok = "ContourCircle"
        else:
            contour_tok = None
        if contour_tok:
            if required_feature_hint == "StartGC_organs":
                feat_phrases.append(
                    f"pinched 3D `StartGC` + `{contour_tok}` organs (`gc_count >= {gc_min}`)"
                )
            elif required_feature_hint == "sculpted_gc":
                feat_phrases.append(
                    f"sculpted 3D `StartGC` + `{contour_tok}` foliage blades "
                    f"(`gc_count >= {gc_min}`)"
                )
            else:
                feat_phrases.append(
                    f"generalized cylinders (`StartGC` + `{contour_tok}`, `gc_count >= {gc_min}`)"
                )
            _add_token_assertion("StartGC")
            _add_token_assertion(contour_tok)
        else:
            feat_phrases.append(f"`StartGC` generalized cylinders (`gc_count >= {gc_min}`)")
            _add_token_assertion("StartGC")
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.gc_count",
                "min": float(gc_min),
                "role": "target",
            }
        )

    # Emit `?P` explicitly whenever present (never masked by `weight`!)
    if "?P" in feats and (required_feature_hint == "?P" or len(feat_phrases) < 2):
        feat_phrases.append("environmental `?P` spatial boundary pruning")
        _add_token_assertion("?P")

    if "weight" in feats and (required_feature_hint == "weight" or len(feat_phrases) < 2):
        feat_phrases.append("stochastic `weight` branching alternatives")
        _add_token_assertion("weight")

    if not feat_phrases or (len(feat_phrases) < 2 and required_feature_hint is None):
        if "fn" in feats:
            feat_phrases.append("at least one `fn` profile/shaping helper")
            _add_token_assertion("fn")
        elif "as" in feats:
            feat_phrases.append("`as` homomorphism rules for organs or foliage")
            _add_token_assertion("as")

    if not assertions:
        assertions.append(
            {
                "kind": "stats_range",
                "metric": "geometry.total_primitives",
                "min": 1.0,
                "role": "target",
            }
        )

    spec_summary = (
        ", ".join(spec_bits) if spec_bits else f"height around {_fmt_num(m['height'])}"
    )
    feat_summary = f" using {' and '.join(feat_phrases)}" if feat_phrases else ""

    templates = [
        f"Create a 3D {title_clean} ({spec_summary}){feat_summary}. Botanical form: {desc_clean}",
        (
            f"Build a complete `.rp` model of a {title_clean}{feat_summary}, "
            f"targeting {spec_summary}. {desc_clean}"
        ),
        f"Design a procedural 3D {title_clean} with {spec_summary}{feat_summary}: {desc_clean}",
        (
            f"Author an L-system for a {title_clean} ({desc_clean}) "
            f"meeting {spec_summary}{feat_summary}."
        ),
    ]
    instruction = (
        override.instruction if (override and override.instruction) else rng.choice(templates)
    )

    # Final safety guard: never emit a banned token in a generation prompt
    if find_banned_token_hits(instruction, banned_tokens):
        instruction = (
            f"Create a 3D {source.category.replace('_', ' ')} plant ({spec_summary}){feat_summary}."
        )
    return instruction, assertions


def _build_generation_think(
    source: SourceArchetype,
    stats: Mapping[str, Any],
    source_text: str,
    *,
    instruction: str,
    banned_tokens: frozenset[str] | set[str],
    rng: random.Random,
) -> str:
    """Build grounded Turn-1 `generation` `<think>` blueprint (no banned tokens or fake stats)."""
    m = extract_geom_metrics(stats)
    feats = sorted(detect_rp_features(source_text))
    deriv = _extract_derivations_hint(source_text)
    orders = int(m["max_branch_order"]) + 1
    cat_label = source.category.replace("_", " ")
    title_safe = source.title
    if find_banned_token_hits(title_safe, banned_tokens):
        title_safe = f"{cat_label} specimen"

    instr_brief = _condense_instruction(instruction, max_chars=170)
    if find_banned_token_hits(instr_brief, banned_tokens):
        instr_brief = f"build a 3D {cat_label} matching the requested dimensions and organs"

    feat_clause = (
        ", ".join(f"`{f}`" for f in feats[:5]) if feats else "tapered segments and foliage"
    )
    deriv_clause = (
        f"`derivations = {deriv}` with bounded countdown counters"
        if deriv is not None
        else "bounded derivation depth"
    )
    gc_note = (
        "balance every `StartGC` and `EndGC` inside the exact same `[ ... ]` bracket scope "
        "(avoid RP0305)"
        if "StartGC" in feats
        else "keep positive widths `!(w > 0)` and balanced `[ ... ]` / `{ ... }` scopes"
    )
    qp_note = (
        " Include `?P(0, 0, 0)` emitters with `?P(_, _, _) -> empty;` cleanup."
        if "?P" in feats
        else ""
    )

    styles = [
        (
            f"Subject: {title_safe} ({cat_label}). Request: {instr_brief}.\n"
            f"Architecture: {orders} branching tier(s) with semantic `let` prelude constants, "
            f"using {feat_clause}.\n"
            f"Budget & safety: {deriv_clause} so module count stays well below 200k; {gc_note}; "
            f"use `empty` for empty successors.{qp_note}"
        ),
        (
            f"1. Form plan for {title_safe}: match target silhouette/height/spread from prompt.\n"
            f"2. Structure: {orders} order(s), semantic `let` prelude, idioms: {feat_clause}.\n"
            f"3. Complexity: {deriv_clause} to prevent exponential RP0206 blowup.\n"
            f"4. Syntax checklist: semicolons on all rules, {gc_note}.{qp_note}"
        ),
        (
            f"Designing a 3D {title_safe} from scratch ({instr_brief}):\n"
            f"- Hierarchy: {orders} branch order(s) + rich foliage/organs via {feat_clause}.\n"
            f"- Budget: {deriv_clause}, keeping primitives cleanly bounded.\n"
            f"- Invariants: {gc_note}; positive segment widths; valid `empty` keyword.{qp_note}"
        ),
        (
            f"Blueprint ({title_safe}): construct primary stem/trunk scaffold, then expand across "
            f"{orders} tier(s) with {feat_clause} for the requested dimensions and 3D fullness.\n"
            f"Guardrails: {deriv_clause}, {gc_note}, and zero uninitialized symbols.{qp_note}"
        ),
        (
            f"Plan for {title_safe} ({cat_label}):\n"
            f"Organize prelude `let` parameters for overall scale, branching angles, and taper; "
            f"build {orders} branching order(s) using {feat_clause}.\n"
            f"Verify {deriv_clause} stays far under the 200k module limit and {gc_note}.{qp_note}"
        ),
        (
            f"Target: {instr_brief}.\n"
            f"Approach: clean semantic `.rp` for {title_safe} with {orders} tier(s) and "
            f"{feat_clause}.\n"
            f"Checks: {deriv_clause}; {gc_note}; all rules terminate with `;`.{qp_note}"
        ),
    ]
    chosen = rng.choice(styles)
    if find_banned_token_hits(chosen, banned_tokens):
        chosen = (
            f"Blueprint ({cat_label}): build {orders} branching tier(s) using {feat_clause} "
            f"with semantic `let` constants. Guardrails: {deriv_clause}; {gc_note}.{qp_note}"
        )
    return chosen


def build_generation_assistant_turn(
    source: SourceArchetype,
    stats: Mapping[str, Any],
    source_text: str,
    *,
    override: CaptionOverride | None = None,
    thinking: bool = False,
    rng: random.Random | None = None,
    instruction: str = "",
    banned_tokens: frozenset[str] | set[str] = UNSEEN_BENCH_BANNED_TOKENS,
) -> str:
    """Generate a concise 2–3 sentence grounded assistant response for `generation`."""
    m = extract_geom_metrics(stats)
    feats = sorted(detect_rp_features(source_text))
    feat_list = ", ".join(f"`{f}`" for f in feats[:4])

    title_safe = source.title
    if find_banned_token_hits(title_safe, banned_tokens):
        title_safe = f"{source.category.replace('_', ' ')} specimen"

    if override and override.assistant_rationale:
        rationale = override.assistant_rationale
    else:
        feat_clause = f" using {feat_list}" if feat_list else ""
        orders = int(m["max_branch_order"]) + 1
        rationale = (
            f"I designed a complete 3D {title_safe} L-system{feat_clause} with semantic prelude "
            f"parameters, tapered woody/stem proportions, and balanced 3D structure across "
            f"{orders} branching order(s) matching the requested dimensions and features."
        )
    answer = f"{rationale}\n\n```rp\n{source_text.rstrip()}\n```"
    if not thinking:
        return answer
    eff_rng = rng if rng is not None else random.Random(0)
    think = _build_generation_think(
        source,
        stats,
        source_text,
        instruction=instruction,
        banned_tokens=banned_tokens,
        rng=eff_rng,
    )
    return format_thinking_response(think, answer)


def build_repair_draft_turn(broken_source: str, rng: random.Random) -> str:
    """Build masked (`train=False`) broken Turn 1 assistant draft for a `repair` conversation."""
    lead = rng.choice(
        [
            "Here is my initial `.rp` implementation matching the requested geometry.",
            "I drafted the updated `.rp` L-system below.",
            "Below is the `.rp` draft implementing the requested plant structure.",
        ]
    )
    return f"{lead}\n\n```rp\n{broken_source.rstrip()}\n```"


def build_repair_fix_turn(
    op: str,
    metadata: Mapping[str, Any],
    status: str,
    diagnostics: Sequence[str],
    clean_stats: Mapping[str, Any],
    clean_source: str,
    *,
    override: CaptionOverride | None = None,
    thinking: bool = False,
    rng: random.Random | None = None,
    banned_tokens: frozenset[str] | set[str] | None = None,
) -> str:
    """Build concise (`train=True`) Turn 2 repair explanation + fixed `.rp` block."""
    del clean_stats
    fault_kind = str(metadata.get("fault_kind", status))
    codes = list(metadata.get("error_codes") or metadata.get("warning_codes") or [])
    code_str = ", ".join(f"`{c}`" for c in codes[:3]) if codes else f"`{status}`"
    first_diag = diagnostics[0][:120] if diagnostics else fault_kind

    fix_descriptions = {
        "cpp_comment": "replaced the invalid `//` comment with valid `.rp` syntax",
        "missing_semicolon": "restored the missing terminating `;`",
        "assign_in_guard": "changed `=` to equality comparison `==` in the `when` guard",
        "single_and_in_guard": "changed `&` to logical `&&` in the `when` guard",
        "empty_successor": "replaced the empty `-> ;` successor with `-> empty;`",
        "missing_brace": "closed the `settings { ... }` block with `}`",
        "number_in_module_mode": "removed the invalid stray number token in module position",
        "let_module_shadow": "removed the `let` binding that shadowed a module name",
        "forward_ref_let": "moved the `let` declaration before its first prelude reference",
        "declaration_after_rules": (
            "moved the `let` declaration back into the prelude before the rules"
        ),
        "recursive_fn_ref": "removed the invalid self-recursive `fn` call",
        "bad_query_p_arity": "removed the invalid 2-argument `?P(0, 0)` query module",
        "query_p_in_as": "removed the forbidden `?P` query from the `as` interpretation rule",
        "duplicate_let": "removed the duplicate `let` declaration",
        "unknown_ident": "restored the declared `let` identifier name",
        "inverted_smoothstep": (
            "fixed the `smoothstep(edge0, edge1, x)` argument order so `edge0 < edge1`"
        ),
        "inverted_clamp": "fixed the `clamp(x, lo, hi)` bounds so `lo <= hi`",
        "runaway_derivations": (
            "restored bounded `derivations` and removed the runaway split to stay within "
            "module/primitive budgets"
        ),
        "domain_inverted_smoothstep": (
            "removed the invalid `smoothstep(1, 0, ...)` domain error expression"
        ),
        "domain_div_zero": "removed the division-by-zero expression",
        "domain_sqrt_neg": "removed the negative `sqrt` domain error expression",
        "unclosed_gc": "restored balanced `StartGC` ... `EndGC` markers (`RP0305`)",
        "unclosed_polygon": "restored balanced `{` ... `}` polygon markers (`RP0303`)",
        "shadowed_rule": (
            "removed the catch-all rule that shadowed subsequent productions (`RP0301`)"
        ),
        "blank_geometry": (
            "restored visible drawing commands (`F`, polygons, and GCs) so geometry is "
            "non-empty"
        ),
        "vertex_outside_polygon": "removed the stray `.` vertex outside `{ ... }` (`RP0304`)",
    }
    fix_desc = fix_descriptions.get(
        fault_kind, f"resolved the {code_str} issue reported by `{first_diag}`"
    )

    if override and override.assistant_rationale:
        rationale = override.assistant_rationale
    else:
        rationale = (
            f"The previous attempt failed with {code_str} (`{fault_kind}`). "
            f"I {fix_desc} so the `.rp` compiles cleanly with 0 warnings and stays within "
            "the derivation and primitive budgets."
        )
    answer = f"{rationale}\n\n```rp\n{clean_source.rstrip()}\n```"
    if not thinking:
        return answer

    eff_rng = rng if rng is not None else random.Random(0)
    think_diag = diagnostics[0][:140] if diagnostics else fault_kind
    if banned_tokens and find_banned_token_hits(think_diag, banned_tokens):
        think_diag = f"{status} ({fault_kind})"
    styles = [
        (
            f"Diagnostic ({status}): {think_diag}\n"
            f"Root cause: {code_str} (`{fault_kind}`).\n"
            f"Surgical fix: {fix_desc}, leaving the valid plant scaffold and parameters intact.\n"
            "Verify: 0 errors, 0 RP03xx warnings, bounded derivations, non-empty geometry."
        ),
        (
            f"1. Engine reported {code_str} (`{status}`): {think_diag}\n"
            f"2. Cause: `{fault_kind}` in the previous draft.\n"
            f"3. Fix: {fix_desc} without stripping valid branches or organs.\n"
            "4. Confirm complete `.rp` compiles cleanly within budget."
        ),
        (
            f"Repair triage for `{status}` ({code_str}):\n"
            f"- Failing line/detail: {think_diag}\n"
            f"- Action: {fix_desc}.\n"
            "- Check: syntax, scopes (`[...]`, `{...}`, `StartGC`/`EndGC`), and budgets all clean."
        ),
        (
            f"Previous attempt hit {code_str} (`{fault_kind}`): {think_diag}\n"
            f"To resolve cleanly, {fix_desc} while keeping the rest of the L-system unchanged.\n"
            "Emit the complete fixed `.rp` file."
        ),
        (
            f"Error analysis: `{status}` triggered by `{fault_kind}` ({code_str}) — {think_diag}\n"
            f"Plan: {fix_desc}; verify zero warnings and positive visible widths."
        ),
        (
            f"Inspecting stderr ({code_str}): {think_diag}\n"
            f"Identified `{fault_kind}`; applying minimal repair ({fix_desc}) so derivation and "
            "rendering succeed cleanly."
        ),
    ]
    chosen = eff_rng.choice(styles)
    if banned_tokens and find_banned_token_hits(chosen, banned_tokens):
        chosen = (
            f"Diagnostic ({status}): {code_str}.\n"
            f"Surgical fix: {fix_desc}; confirm 0 errors, 0 warnings, and bounded derivations."
        )
    return format_thinking_response(chosen, answer)


def build_critique_accept_turn(
    stats: Mapping[str, Any],
    *,
    starter_stats: Mapping[str, Any] | None = None,
    has_image: bool = False,
    rng: random.Random,
    override: CaptionOverride | None = None,
    thinking: bool = False,
    instruction: str = "",
    banned_tokens: frozenset[str] | set[str] = UNSEEN_BENCH_BANNED_TOKENS,
) -> str:
    """Generate a concise grounded Critique `<ACCEPT/>` assistant turn (`train=True`)."""
    m = extract_geom_metrics(stats)
    if override and override.critique_rationale:
        body = override.critique_rationale.rstrip()
        non_empty = [ln.strip() for ln in body.splitlines() if ln.strip()]
        if not non_empty or non_empty[-1] != "<ACCEPT/>":
            body = f"{body}\n<ACCEPT/>"
        if not thinking:
            return body
        think_override = "\n".join(
            ln for ln in body.splitlines() if ln.strip() != "<ACCEPT/>"
        ).strip()
        if not think_override or (
            starter_stats is None and find_banned_token_hits(think_override, banned_tokens)
        ):
            think_override = (
                "Verified telemetry, 0 warnings, and target constraints; accepting current model."
            )
        return format_thinking_response(think_override, "<ACCEPT/>")

    visual_choices = (
        [
            "The 2x2 renders show a cohesive 3D silhouette across front, side, iso, and top views.",
            "All four contact-sheet views show clean branching proportions and visible foliage.",
            "Visual check of the contact sheet confirms balanced 3D spread with no artifacts.",
            "The multi-view renders match the requested silhouette and proportion shifts cleanly.",
        ]
        if has_image
        else [
            "The morphology metrics confirm balanced 3D extent and clean proportions.",
            "The reported dimensions and primitive counts confirm the target morphology.",
            "Geometry stats verify clean grounding, branching spread, and zero warnings.",
        ]
    )
    visual_note = rng.choice(visual_choices)

    if starter_stats is not None:
        sm = extract_geom_metrics(starter_stats)
        h_ratio = (m["height"] / sm["height"]) if sm["height"] > 1e-6 else 1.0
        cw_ratio = (m["crown_width"] / sm["crown_width"]) if sm["crown_width"] > 1e-6 else 1.0
        w_ratio = (m["width_max"] / sm["width_max"]) if sm["width_max"] > 1e-6 else 1.0
        delta_choices = [
            (
                f"Verified against the starter: `height` moved {_fmt_num(sm['height'])} -> "
                f"{_fmt_num(m['height'])} ({h_ratio:.2f}x) and `crown_width` moved "
                f"{_fmt_num(sm['crown_width'])} -> {_fmt_num(m['crown_width'])} ({cw_ratio:.2f}x), "
                f"with {int(m['total_primitives'])} primitives and 0 warnings."
            ),
            (
                f"Telemetry confirms the requested edit landed cleanly (`height` {h_ratio:.2f}x "
                f"at {_fmt_num(m['height'])}, `crown_width` {cw_ratio:.2f}x at "
                f"{_fmt_num(m['crown_width'])}, `width_max={_fmt_num(m['width_max'])}`, 0 warn)."
            ),
            (
                f"Stats show `height={_fmt_num(m['height'])}` (vs {_fmt_num(sm['height'])} base), "
                f"`crown_width={_fmt_num(m['crown_width'])}` (vs {_fmt_num(sm['crown_width'])}), "
                f"`gc_count={int(m['gc_count'])}`, and 0 warnings."
            ),
        ]
        delta_line = rng.choice(delta_choices)
        if thinking:
            req_brief = (
                _condense_instruction(instruction, max_chars=160)
                or "the requested edit and preservation targets"
            )
            sh_s, mh_s = _fmt_num(sm["height"]), _fmt_num(m["height"])
            scw_s, mcw_s = _fmt_num(sm["crown_width"]), _fmt_num(m["crown_width"])
            sw_s, mw_s = _fmt_num(sm["width_max"]), _fmt_num(m["width_max"])
            hp_s = _fmt_signed_pct(h_ratio)
            cwp_s = _fmt_signed_pct(cw_ratio)
            wp_s = _fmt_signed_pct(w_ratio)
            prims_n = int(m["total_primitives"])
            ords_n = int(m["max_branch_order"]) + 1
            think_styles = [
                (
                    f"Request check: {req_brief}\n"
                    f"Deltas vs starter: height {sh_s} -> {mh_s} ({hp_s}), "
                    f"crown_width {scw_s} -> {mcw_s} ({cwp_s}), "
                    f"width_max {sw_s} -> {mw_s} ({wp_s}), prims={prims_n}, 0 warnings.\n"
                    f"Visual/3D check: {visual_note}\n"
                    "All target shifts and preservation constraints are met -> emit `<ACCEPT/>`."
                ),
                (
                    f"1. Checking Turn-1 telemetry against starter for: {req_brief}\n"
                    f"2. Observed ratios: height {h_ratio:.2f}x ({hp_s}), "
                    f"crown_width {cw_ratio:.2f}x ({cwp_s}), "
                    f"width_max {w_ratio:.2f}x, gc={int(m['gc_count'])}, 0 warnings.\n"
                    f"3. {visual_note}\n"
                    "4. Every requested edit and preserved dimension passes -> accept."
                ),
                (
                    f"Evaluating edit outcome ({req_brief}):\n"
                    f"- height: {sh_s} -> {mh_s} ({hp_s})\n"
                    f"- crown_width: {scw_s} -> {mcw_s} ({cwp_s})\n"
                    f"- prims={prims_n}, orders={ords_n}, 0 warnings.\n"
                    f"- {visual_note} No shortfall remaining -> accept."
                ),
            ]
            return format_thinking_response(rng.choice(think_styles), "<ACCEPT/>")
    else:
        delta_choices = [
            (
                f"Verified telemetry: `height={_fmt_num(m['height'])}`, "
                f"`crown_width={_fmt_num(m['crown_width'])}`, "
                f"`aspect_ratio={_fmt_num(m['aspect_ratio'])}`, "
                f"{int(m['total_primitives'])} primitives, 0 warnings."
            ),
            (
                f"Stats fall squarely inside the target bounds (`height={_fmt_num(m['height'])}`, "
                f"`crown_width={_fmt_num(m['crown_width'])}`, `min_y={_fmt_num(m['min_y'])}`, "
                f"`max_branch_order={int(m['max_branch_order'])}`, 0 warnings)."
            ),
            (
                f"Measured geometry (`height={_fmt_num(m['height'])}`, "
                f"`aspect_ratio={_fmt_num(m['aspect_ratio'])}`, `gc_count={int(m['gc_count'])}`, "
                f"`total_primitives={int(m['total_primitives'])}`) satisfies every constraint."
            ),
        ]
        delta_line = rng.choice(delta_choices)
        if thinking:
            req_brief = (
                _condense_instruction(instruction, max_chars=160)
                or "requested botanical silhouette, bounds, and organ features"
            )
            if find_banned_token_hits(req_brief, banned_tokens):
                req_brief = "requested botanical silhouette, bounds, and organ features"
            mh_s = _fmt_num(m["height"])
            mcw_s = _fmt_num(m["crown_width"])
            mar_s = _fmt_num(m["aspect_ratio"])
            mmy_s = _fmt_num(m["min_y"])
            prims_n = int(m["total_primitives"])
            gc_n = int(m["gc_count"])
            ords_n = int(m["max_branch_order"]) + 1
            think_styles = [
                (
                    f"Checking Turn-1 generation against prompt ({req_brief}):\n"
                    f"Telemetry: height={mh_s}, crown_width={mcw_s}, aspect_ratio={mar_s}, "
                    f"min_y={mmy_s}, prims={prims_n}, gc={gc_n}, 0 warnings.\n"
                    f"{visual_note}\n"
                    "All quantitative bounds and required features pass -> emit `<ACCEPT/>`."
                ),
                (
                    f"1. Verify measured stats: height={mh_s}, crown_width={mcw_s}, "
                    f"aspect_ratio={mar_s}, orders={ords_n}, prims={prims_n}.\n"
                    f"2. Zero warnings; {visual_note}\n"
                    "3. Matches prompt requirements cleanly -> accept."
                ),
                (
                    f"Audit of current model ({req_brief}):\n"
                    f"- Dimensions: height={mh_s}, crown_width={mcw_s}, min_y={mmy_s}.\n"
                    f"- Richness: {prims_n} prims, {gc_n} GCs, 0 warnings.\n"
                    f"- {visual_note} Ready to accept."
                ),
            ]
            chosen_think = rng.choice(think_styles)
            if find_banned_token_hits(chosen_think, banned_tokens):
                chosen_think = (
                    f"Telemetry verified: height={_fmt_num(m['height'])}, "
                    f"crown_width={_fmt_num(m['crown_width'])}, "
                    f"prims={int(m['total_primitives'])}, 0 warnings. {visual_note} "
                    "All constraints satisfied -> accept."
                )
            return format_thinking_response(chosen_think, "<ACCEPT/>")

    closing = rng.choice(
        [
            "Every target metric and preservation constraint is satisfied.",
            "No further refinement is needed; all requested features and bounds are met.",
            "All geometric, structural, and visual requirements pass with zero warnings.",
            "The model meets every quantitative target and botanical proportion cleanly.",
        ]
    )
    return f"{delta_line} {visual_note} {closing}\n<ACCEPT/>"


def _build_critique_refine_think(
    kind: str,
    turn1_stats: Mapping[str, Any],
    *,
    starter_stats: Mapping[str, Any] | None,
    detail_hint: str,
    failed_metrics: Sequence[str],
    geometry_invariant: bool,
    has_image: bool,
    instruction: str,
    let_changes_hint: Sequence[tuple[str, float, float, float]],
    banned_tokens: frozenset[str] | set[str],
    rng: random.Random,
) -> str:
    """Build quantitative Turn-2 Critique Refine `<think>` (real Turn-1/starter stats only)."""
    m1 = extract_geom_metrics(turn1_stats)
    obs_label = "contact sheet + telemetry" if has_image else "stats telemetry"
    req_brief = (
        _condense_instruction(instruction, max_chars=160)
        or "requested dimensions and botanical features"
    )
    if starter_stats is None and find_banned_token_hits(req_brief, banned_tokens):
        req_brief = "requested dimensions and botanical features"

    delta_summary = ""
    if starter_stats is not None:
        sm = extract_geom_metrics(starter_stats)
        hr = (m1["height"] / sm["height"]) if sm["height"] > 1e-6 else 1.0
        cwr = (m1["crown_width"] / sm["crown_width"]) if sm["crown_width"] > 1e-6 else 1.0
        wr = (m1["width_max"] / sm["width_max"]) if sm["width_max"] > 1e-6 else 1.0
        sh_s, h1_s = _fmt_num(sm["height"]), _fmt_num(m1["height"])
        scw_s, cw1_s = _fmt_num(sm["crown_width"]), _fmt_num(m1["crown_width"])
        sw_s, w1_s = _fmt_num(sm["width_max"]), _fmt_num(m1["width_max"])
        delta_summary = (
            f"height {sh_s} -> {h1_s} ({_fmt_signed_pct(hr)}), "
            f"crown_width {scw_s} -> {cw1_s} ({_fmt_signed_pct(cwr)}), "
            f"width_max {sw_s} -> {w1_s} ({_fmt_signed_pct(wr)})"
        )

    let_steps = [
        f"`{name}`: {_fmt_num(t1_v)} -> {_fmt_num(tgt_v)} (starter {_fmt_num(st_v)})"
        for name, st_v, t1_v, tgt_v in let_changes_hint[:3]
    ]
    let_plan = "; ".join(let_steps) if let_steps else (detail_hint or "prelude parameters")
    h1_txt = _fmt_num(m1["height"])
    cw1_txt = _fmt_num(m1["crown_width"])
    ar1_txt = _fmt_num(m1["aspect_ratio"])
    my1_txt = _fmt_num(m1["min_y"])
    gc1_n = int(m1["gc_count"])
    poly1_n = int(m1["polygon_count"])
    ord1_n = int(m1["max_branch_order"]) + 1
    prims1_n = int(m1["total_primitives"])

    if kind == "param_noop":
        styles = [
            (
                f"Request: {req_brief}\n"
                f"Telemetry check ({obs_label}, Deltas vs starter): {delta_summary}.\n"
                "Verdict: Turn 1 left the starter unchanged (0.0% delta across all axes) -> "
                "Do NOT accept!\n"
                f"Corrective math: update {let_plan} decisively while keeping rules intact."
            ),
            (
                f"1. Compare Deltas vs starter ({delta_summary}) to request ({req_brief}).\n"
                "2. All ratios are 1.00x (no-op copy of starter) -> refine, never `<ACCEPT/>`.\n"
                f"3. Apply target parameter values: {let_plan}.\n"
                "4. Confirm 0 warnings and preserved branching structure."
            ),
            (
                f"Audit ({obs_label}): Turn 1 produced zero change vs starter ({delta_summary}).\n"
                f"Shortfall: requested shift ({req_brief}) is unmet. Reject `<ACCEPT/>`.\n"
                f"Fix: modify {let_plan} in the prelude so target ratios cross the threshold."
            ),
        ]
    elif kind == "param_undershoot":
        styles = [
            (
                f"Request: {req_brief}\n"
                f"Telemetry check ({obs_label}, Deltas vs starter): {delta_summary}.\n"
                "Shortfall: Turn 1 moved in the right direction but under-shot the requested "
                "magnitude -> Do NOT accept!\n"
                f"Corrective step: push {let_plan} further, keeping untouched axes/rules intact."
            ),
            (
                f"1. Read Deltas vs starter: {delta_summary}.\n"
                f"2. Compare to target ({req_brief}): Turn 1 is still short of required ratio.\n"
                f"3. Do not emit `<ACCEPT/>`; adjust {let_plan} decisively to close the gap.\n"
                "4. Check: derivation depth and StartGC/EndGC balance remain safe."
            ),
            (
                f"Checking {obs_label} for edit ({req_brief}):\n"
                f"- Observed vs starter: {delta_summary}.\n"
                "- Diagnosis: under-adjusted prelude params; accepting now fails target checks.\n"
                f"- Refinement: update {let_plan} and preserve branching topology."
            ),
        ]
    elif kind == "struct_incomplete":
        pres_note = (
            "keep overall dimensions invariant vs starter"
            if geometry_invariant
            else "keep trunk/scaffold proportions aligned with starter"
        )
        feat_lbl = detail_hint or "the requested structural feature"
        styles = [
            (
                f"Request: {req_brief}\n"
                f"Audit ({obs_label}): observed gc={gc1_n}, poly={poly1_n}, "
                f"orders={ord1_n}, min_y={my1_txt}.\n"
                f"Gap: Turn 1 omitted {feat_lbl} -> Do NOT accept!\n"
                f"Fix: implement {detail_hint or 'the missing construct'} cleanly and {pres_note}."
            ),
            (
                f"1. Inspect current `.rp` and {obs_label} against request ({req_brief}).\n"
                f"2. Missing construct: {detail_hint or 'requested grammar feature'} "
                f"(gc={gc1_n}, orders={ord1_n}).\n"
                f"3. Reject `<ACCEPT/>`; add {detail_hint or 'the feature'} with valid `.rp` "
                f"invariants and {pres_note}."
            ),
        ]
    elif kind == "gen_scale_miss":
        miss_txt = ", ".join(f"`{fm}`" for fm in failed_metrics) or "target dimensions"
        scale_lbl = detail_hint or "prelude length/spread constants"
        styles = [
            (
                f"Request: {req_brief}\n"
                f"Telemetry check ({obs_label}): height={h1_txt}, crown_width={cw1_txt}, "
                f"aspect_ratio={ar1_txt}.\n"
                f"Gap: Turn 1 missed requested bounds on {miss_txt} -> Do NOT accept!\n"
                f"Fix: rescale {scale_lbl} so every dimension lands inside target bounds "
                "with 0 warnings."
            ),
            (
                f"1. Compare Turn-1 metrics (height={h1_txt}, crown_width={cw1_txt}, "
                f"aspect={ar1_txt}) to requested bounds ({miss_txt}).\n"
                "2. Out of range -> reject `<ACCEPT/>`.\n"
                f"3. Rescale {detail_hint or 'prelude scale parameters'} to hit target bounds."
            ),
        ]
    elif kind == "gen_query_p_overshoot":
        qp_lbl = detail_hint or "environmental `?P` pruning"
        styles = [
            (
                f"Request: {req_brief}\n"
                f"Telemetry check ({obs_label}): min_y={my1_txt}, crown_width={cw1_txt}, "
                f"prims={prims1_n}.\n"
                "Gap: Turn 1 lacks `?P(x, y, z)` pruning so shoots overshoot -> Do NOT accept!\n"
                f"Fix: add {qp_lbl} with `?P(_, _, _) -> empty;` cleanup."
            ),
            (
                f"1. Inspect {obs_label} (min_y={my1_txt}, crown_width={cw1_txt}) vs {req_brief}.\n"
                "2. Missing `?P` spatial boundary guards; shoots extend past bounds -> refine.\n"
                f"3. Add {qp_lbl} and `?P(_, _, _) -> empty;` so out-of-bounds apices clip cleanly."
            ),
            (
                f"Boundary audit ({obs_label}): min_y={my1_txt}, crown_width={cw1_txt}, "
                f"prims={prims1_n}.\n"
                f"- Missing {qp_lbl}; do not emit `<ACCEPT/>`.\n"
                "- Add `?P(0, 0, 0)` emitters + left-context guards with cleanup rule."
            ),
        ]
    else:
        detail_lbl = detail_hint or "target detail"
        styles = [
            (
                f"Request: {req_brief}\n"
                f"Telemetry check ({obs_label}): orders={ord1_n}, prims={prims1_n}, gc={gc1_n}.\n"
                f"Gap: Turn 1 is underdeveloped (missing {detail_lbl}) -> Do NOT accept!\n"
                f"Fix: add {detail_hint or 'the missing branching/organ structure'} while keeping "
                "derivations bounded and 0 warnings."
            ),
            (
                f"1. Review {obs_label}: orders={ord1_n}, prims={prims1_n}, gc={gc1_n}.\n"
                f"2. Compared to request ({req_brief}), Turn 1 still lacks {detail_lbl}.\n"
                "3. Reject `<ACCEPT/>`; expand the grammar cleanly with bounded derivations."
            ),
            (
                f"Silhouette & feature check ({obs_label}): {ord1_n} order(s), {prims1_n} prims, "
                f"{gc1_n} GCs.\n"
                f"- Shortfall: omitted {detail_lbl}. Do NOT accept.\n"
                f"- Refinement: integrate {detail_lbl} cleanly with 0 RP03xx warnings."
            ),
        ]

    chosen = rng.choice(styles)
    if starter_stats is None and find_banned_token_hits(chosen, banned_tokens):
        chosen = (
            f"Telemetry check ({obs_label}): height={_fmt_num(m1['height'])}, "
            f"crown_width={_fmt_num(m1['crown_width'])}, prims={int(m1['total_primitives'])}. "
            "Turn 1 falls short of target constraints -> Do NOT accept; refine `.rp` cleanly."
        )
    return chosen


def build_critique_refine_turn(
    kind: str,
    turn1_stats: Mapping[str, Any],
    target_stats: Mapping[str, Any],
    target_source: str,
    *,
    starter_stats: Mapping[str, Any] | None = None,
    detail_hint: str = "",
    failed_metrics: Sequence[str] = (),
    geometry_invariant: bool = False,
    has_image: bool = False,
    override: CaptionOverride | None = None,
    thinking: bool = False,
    rng: random.Random | None = None,
    instruction: str = "",
    let_changes_hint: Sequence[tuple[str, float, float, float]] = (),
    banned_tokens: frozenset[str] | set[str] = UNSEEN_BENCH_BANNED_TOKENS,
) -> str:
    """Generate a concise grounded Critique refinement turn (`train=True`) fixing Turn 1.

    References ONLY Turn 1's actual observed `stats` (and starter baseline when editing)
    plus the concrete parameter/grammar adjustment — never fabricating post-Turn-2 `stats`.
    """
    del target_stats
    m1 = extract_geom_metrics(turn1_stats)

    if override and override.critique_rationale:
        rationale = override.critique_rationale
    else:
        obs_src = "contact sheet and stats telemetry" if has_image else "stats telemetry"
        if kind == "param_noop":
            rationale = (
                f"Checking the {obs_src}, Turn 1 left the starter unchanged and under-shot the "
                f"target edit (`height={_fmt_num(m1['height'])}`, "
                f"`crown_width={_fmt_num(m1['crown_width'])}`, "
                f"`width_max={_fmt_num(m1['width_max'])}` are still at 1.00x starter). "
                f"I applied the required adjustments to {detail_hint or 'the prelude parameters'} "
                "so every requested target metric moves into range while keeping the rules intact."
            )
        elif kind == "param_undershoot":
            rationale = (
                f"Checking the {obs_src}, Turn 1 under-shot the target edit "
                f"(`height={_fmt_num(m1['height'])}`, `crown_width={_fmt_num(m1['crown_width'])}`, "
                f"`width_max={_fmt_num(m1['width_max'])}`). "
                f"I pushed {detail_hint or 'the prelude parameters'} further so all requested "
                "target proportions land cleanly without altering the branching topology."
            )
        elif kind == "struct_incomplete":
            rationale = (
                f"Reviewing the {obs_src} alongside the current `.rp`, Turn 1 did not yet "
                f"complete the requested structural change "
                f"({detail_hint or 'missing target feature'}; "
                f"observed `gc_count={int(m1['gc_count'])}`, "
                f"`polygon_count={int(m1['polygon_count'])}`, "
                f"`max_branch_order={int(m1['max_branch_order'])}`, "
                f"`min_y={_fmt_num(m1['min_y'])}`). "
                "I updated the `.rp` grammar to implement the missing structural feature cleanly "
                "while preserving the core scaffold."
            )
        elif kind == "gen_scale_miss":
            failed_clause = (
                f" on {', '.join(f'`{fm}`' for fm in failed_metrics)}" if failed_metrics else ""
            )
            rationale = (
                f"Comparing the {obs_src} against the requested bounds, Turn 1 missed the target "
                f"scale{failed_clause} (`height={_fmt_num(m1['height'])}`, "
                f"`crown_width={_fmt_num(m1['crown_width'])}`, "
                f"`aspect_ratio={_fmt_num(m1['aspect_ratio'])}`). "
                f"I rescaled {detail_hint or 'the prelude length and spread parameters'} so the "
                "plant's dimensions land squarely inside every requested range."
            )
        elif kind == "gen_query_p_overshoot":
            rationale = (
                f"Reviewing the {obs_src}, Turn 1 omits environmental `?P` spatial pruning, so "
                f"shoots overshoot the requested boundary (`min_y={_fmt_num(m1['min_y'])}`, "
                f"`crown_width={_fmt_num(m1['crown_width'])}`, "
                f"`total_primitives={int(m1['total_primitives'])}`). "
                f"I added {detail_hint or 'environmental `?P` boundary pruning'} so shoots "
                "clip cleanly at the boundary while preserving interior fullness."
            )
        else:
            rationale = (
                f"The {obs_src} shows Turn 1 is still underdeveloped "
                f"(`max_branch_order={int(m1['max_branch_order'])}`, "
                f"`total_primitives={int(m1['total_primitives'])}`, "
                f"`gc_count={int(m1['gc_count'])}`). "
                f"I added the missing {detail_hint or 'structural detail'} to complete the "
                "requested botanical form and feature set."
            )
        if starter_stats is not None and "starter" not in rationale:
            sm = extract_geom_metrics(starter_stats)
            if geometry_invariant:
                rationale += (
                    f" Overall dimensions remain invariant relative to starter "
                    f"(`height={_fmt_num(sm['height'])}`, "
                    f"`crown_width={_fmt_num(sm['crown_width'])}`)."
                )
            else:
                rationale += (
                    f" Relative to starter (`height={_fmt_num(sm['height'])}`, "
                    f"`crown_width={_fmt_num(sm['crown_width'])}`), "
                    "this moves the edit onto target."
                )

    answer = f"{rationale}\n\n```rp\n{target_source.rstrip()}\n```"
    if not thinking:
        return answer
    eff_rng = rng if rng is not None else random.Random(0)
    think = _build_critique_refine_think(
        kind,
        turn1_stats,
        starter_stats=starter_stats,
        detail_hint=detail_hint,
        failed_metrics=failed_metrics,
        geometry_invariant=geometry_invariant,
        has_image=has_image,
        instruction=instruction,
        let_changes_hint=let_changes_hint,
        banned_tokens=banned_tokens,
        rng=eff_rng,
    )
    return format_thinking_response(think, answer)


__all__ = [
    "UNSEEN_BENCH_BANNED_TOKENS",
    "CaptionOverride",
    "ParamDeltaAnalysis",
    "analyze_param_deltas",
    "build_critique_accept_turn",
    "build_critique_refine_turn",
    "build_generation_assistant_turn",
    "build_generation_instruction_and_assertions",
    "build_param_edit_assistant_turn",
    "build_param_edit_instruction",
    "build_repair_draft_turn",
    "build_repair_fix_turn",
    "build_struct_edit_assistant_turn",
    "build_struct_edit_instruction_and_assertions",
    "extract_geom_metrics",
    "load_caption_overrides",
]
