"""Calibrated automated VLM visual judge and v1 human-grade calibration (BP.4 v2 §4)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from scipy.stats import pearsonr, spearmanr

from ..agent.trace import sanitize_task_id
from ..bridge import find_repo_root
from ..clients import ImagePart, Message, ModelClient, TextPart, Usage
from .schema import compute_file_sha256, compute_text_sha256

JUDGE_AXES: tuple[str, str, str] = (
    "botanical_plausibility",
    "instruction_fidelity",
    "fullness_and_organs",
)

# Deterministic stratified dev slice (2 tasks per category x 4 v1 models = 24 specimens)
# spanning easy, borderline, v1 false-negative, and v1 false-positive cases.
# The remaining 39 tasks x 4 models (156 specimens) form the untouched held-out slice.
DEV_CALIBRATION_TASK_IDS: tuple[str, ...] = (
    "param_azalea_compact_mound",
    "param_gourd_sprawl_big_fruit",
    "struct_oak_add_secondary_twigs",
    "struct_vine_box_prune_qp",
    "gen_cascade_bonsai",
    "gen_flattop_acacia",
)

CalibrationSlice = Literal["dev", "held_out", "all"]

ACCEPTANCE_MIN_HELD_OUT_SPEARMAN = 0.80
ACCEPTANCE_MIN_HELD_OUT_RENDERED_SPEARMAN = 0.72
ACCEPTANCE_MAX_HELD_OUT_MAE = 0.55
ACCEPTANCE_MIN_HELD_OUT_MODELS = 4
ACCEPTANCE_MIN_HELD_OUT_SPECIMENS = 156

_FENCE_TAGGED_JSON_RE = re.compile(r"```(?:json|JSON)\s*\n(.*?)```", re.DOTALL)
_FENCE_ANY_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)

_DEFAULT_RUBRIC_ANCHORS = "\n".join(
    [
        "## Axis 1: Botanical Plausibility (`botanical_plausibility`)",
        "- 1: Unrecognizable abstraction, exploded spikes, disconnected floating parts, "
        "or upside-down/collapsed stem.",
        "- 2: Major structural artifacts (severe self-intersection, broken taper, "
        "unnatural 90-degree boxy angles, or missing attachment).",
        "- 3: Clearly plant-like silhouette with some stiffness, repetitive regularity "
        "(e.g., wheel/star symmetry in `TOP` view), or minor taper/attachment flaws.",
        "- 4: Natural branching architecture, believable taper, coherent phyllotaxis/whorls, "
        "and grounded posture.",
        "- 5: Compelling botanical specimen with organic rhythm, clean hierarchy, "
        "and natural posture across all views.",
        "",
        "## Axis 2: Instruction & Edit Fidelity (`instruction_fidelity`)",
        "- 1: Ignores the prompt, leaves the starter effectively unchanged, or replaces "
        "an edited plant with an unrelated species.",
        "- 2: Touches the right concept superficially (e.g., token added or trivial change) "
        "without achieving the requested visual effect.",
        "- 3: Achieves the primary requested change/subject partially while missing "
        "secondary constraints or proportions.",
        "- 4: Faithfully implements the prompt/edit delta while preserving the starter's "
        "recognizable species identity.",
        "- 5: Complete, exact visual realization of every requirement in the prompt "
        "with zero unrequested regressions.",
        "",
        "## Axis 3: 3D Fullness & Organ Cleanliness (`fullness_and_organs`)",
        "- 1: Flat 2D cutout (collapses to a line in `SIDE` or `TOP`), paper-thin/missing "
        "organs, or severe z-fighting/inside-out petals.",
        "- 2: Weak 3D spread (mostly planar) or sparse/blocky leaves, flowers, or fruits.",
        "- 3: Convincing 3D volume across `FRONT`/`SIDE`/`TOP`, with readable though "
        "simple foliage or floral organs.",
        "- 4: Well-balanced 3D crown volume, clean swept GCs/polygons/surfaces, and "
        "legible color contrast.",
        "- 5: Lush, balanced 3D spatial distribution in all four tiles with crisp, "
        "well-proportioned botanical organs.",
    ]
)


class JudgeParseError(ValueError):
    """Raised when a VLM judge response cannot be parsed into valid 1..5 integer scores."""


def _json_safe(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _reject_nonfinite(constant: str) -> Any:
    raise JudgeParseError(f"non-finite JSON constant is forbidden: {constant!r}")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise JudgeParseError(f"duplicate JSON key {k!r}")
        out[k] = v
    return out


def _as_finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _as_int(val: Any) -> int | None:
    if isinstance(val, bool) or not isinstance(val, int):
        return None
    return val


def _extract_rubric_anchors(rubric_path: Path | None) -> str:
    """Load the 3-axis rubric anchor definitions from `rubric.md` (fallback to embedded copy)."""
    if rubric_path is not None:
        if not rubric_path.is_file():
            raise FileNotFoundError(f"rubric file not found: {rubric_path}")
        text = rubric_path.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\r", "\n")
        start = text.find("## Axis 1:")
        end = text.find("## Visual Grading & Calibration Separation")
        if start != -1:
            section = text[start:end].strip() if end != -1 else text[start:].strip()
            if section:
                return section
    return _DEFAULT_RUBRIC_ANCHORS


def build_judge_system_prompt(
    rubric_path: Path | None = None,
    *,
    anchors_image_path: Path | None = None,
) -> tuple[str, str]:
    """Return `(system_prompt, sha256)` for the calibrated 3-axis visual judge."""
    anchors = _extract_rubric_anchors(rubric_path)
    anchor_note = ""
    anchor_hash_suffix = ""
    if anchors_image_path is not None:
        if not anchors_image_path.is_file():
            raise FileNotFoundError(f"visual anchors image not found: {anchors_image_path}")
        anchor_hash_suffix = f"\nanchors_sha256={compute_file_sha256(anchors_image_path)}"
        anchor_note = (
            "## Visual Calibration Reference Sheet\n"
            "When a 4-panel Calibration Reference Sheet is attached, use it to anchor your "
            "1-5 ratings (scores are Plausibility / Fidelity / 3D Fullness & Organs):\n"
            "- Panel A (1/1/1): Unrecognizable/malformed blob that misses the requested plant.\n"
            "- Panel B (2/4/1): Sparse skeletal tree with rigid '+' cross symmetry in TOP view "
            "and tiny scattered leaf chips (Fidelity=4 because twigs were added, yet "
            "Plausibility=2 and 3D Fullness=1).\n"
            "- Panel C (3/3/3): Recognizable plant silhouette, yet stiff thin stem and oversized "
            "coarse foliage blobs.\n"
            "- Panel D (4/5/5): Natural sinuous posture, exact prompt realization (Fidelity=5), "
            "and lush organic 3D foliage pads across all 4 views (3D Fullness=5).\n\n"
        )
        guideline_4 = (
            "4. Use the full 1-5 scale calibrated to the reference sheet above: award 5 on "
            "`instruction_fidelity` when every requirement is cleanly and completely realized "
            "(like Panel D); award 1-2 on plausibility/fullness when geometry is broken, flat, "
            "skeletal, or cross-symmetric (like Panels A and B).\n"
        )
    else:
        guideline_4 = (
            "4. Use the full 1-5 scale honestly: reserve 5 for genuinely standout specimens or "
            "exact, regression-free realizations; use 3 for clearly plant-like but stiff/simple "
            "specimens; use 1-2 for broken, flat, or severely flawed geometry.\n"
        )

    prompt = (
        "You are an impartial botanical visualization judge evaluating 3D procedural plant "
        "models rendered as 2x2 orthographic/perspective contact sheets "
        "(FRONT, SIDE +90, 3/4 ISO, TOP at shared physical scale).\n\n"
        "Score the candidate specimen on three independent integer axes from 1 to 5 using "
        "these exact rubric anchors:\n\n"
        f"{anchors}\n\n"
        f"{anchor_note}"
        "## Judging Guidelines\n"
        "1. Inspect ALL FOUR views (FRONT, SIDE +90, 3/4 ISO, TOP). Penalize wheel/star "
        "radial symmetry in TOP view, flat 2D collapse in SIDE view, floating/disconnected "
        "organs, broken taper, or wrong foliage type (e.g. broad paddle leaves on a conifer).\n"
        "2. For EDIT tasks (when both Starter and Final contact sheets are provided):\n"
        "   - Score `botanical_plausibility` and `fullness_and_organs` on the FINAL plant's "
        "actual botanical quality and organ craftsmanship (do NOT award 5 merely because an "
        "average starter remained intact; reflect real visual flaws even if inherited).\n"
        "   - Score `instruction_fidelity` on how accurately and cleanly the requested edit "
        "was realized relative to the starter (use both images and the numeric deltas), "
        "while preserving the starter's recognizable species identity.\n"
        "3. For GENERATION tasks (Final contact sheet only): score all three axes on how well "
        "the generated 3D plant embodies the requested species, silhouette, posture, and detail.\n"
        f"{guideline_4}"
        "5. Output ONLY a single valid JSON object matching this exact schema (no prose "
        "before or after, no markdown fences):\n"
        '{"botanical_plausibility": <int 1..5>, "instruction_fidelity": <int 1..5>, '
        '"fullness_and_organs": <int 1..5>, "rationale": "<concise 1-2 sentence justification>"}'
    )
    return prompt, compute_text_sha256(prompt + anchor_hash_suffix)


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


def _max_populated_branch_order(geom: Mapping[str, Any]) -> int:
    bos = geom.get("branch_order")
    if not isinstance(bos, list):
        return 0
    orders = [
        o
        for entry in bos
        if isinstance(entry, Mapping)
        and (o := _as_int(entry.get("order"))) is not None
        and (_as_int(entry.get("segment_count")) or 0) > 0
    ]
    return max(orders) if orders else 0


def _fmt_num(val: float | None) -> str:
    return "n/a" if val is None else f"{val:.3g}"


def _fmt_vec3(vec: Any) -> str:
    if not isinstance(vec, list) or len(vec) != 3:
        return "n/a"
    coords = [_as_finite_float(v) for v in vec]
    if any(c is None for c in coords):
        return "n/a"
    return f"({coords[0]:.3g}, {coords[1]:.3g}, {coords[2]:.3g})"


def _fmt_delta(
    label: str, cur: float | None, base: float | None, *, is_int: bool = False
) -> str | None:
    if cur is None or base is None:
        return None
    diff = cur - base
    if not math.isfinite(diff):
        return None
    if is_int:
        b_s, c_s, d_s = f"{int(round(base))}", f"{int(round(cur))}", f"{int(round(diff)):+d}"
    else:
        b_s, c_s, d_s = f"{base:.3g}", f"{cur:.3g}", f"{diff:+.3g}"
    if abs(base) > 1e-12:
        pct = (diff / base) * 100.0
        if math.isfinite(pct):
            return f"{label}: {b_s} -> {c_s} ({d_s}, {pct:+.1f}%)"
    return f"{label}: {b_s} -> {c_s} ({d_s})"


def format_judge_morphology(
    final_stats: Mapping[str, Any] | None,
    starter_stats: Mapping[str, Any] | None = None,
) -> str:
    """Format strictly neutral morphology metrics (never model name or assertion verdicts)."""
    if not isinstance(final_stats, Mapping):
        return "- Morphology stats unavailable."
    geom = final_stats.get("geometry") if isinstance(final_stats.get("geometry"), Mapping) else {}
    bbox = geom.get("bbox") if isinstance(geom.get("bbox"), Mapping) else {}
    height = _as_finite_float(geom.get("height"))
    cw = _as_finite_float(geom.get("crown_width"))
    ar = _as_finite_float(geom.get("aspect_ratio"))
    segs = _as_int(geom.get("segment_count")) or 0
    ax_segs = _axial_segment_count(geom)
    polys = _as_int(geom.get("polygon_count")) or 0
    gcs = _as_int(geom.get("gc_count")) or 0
    surfs = _as_int(geom.get("surface_count")) or 0
    tot_len = _as_finite_float(geom.get("total_segment_length"))
    w_min = _as_finite_float(geom.get("width_min"))
    w_max = _as_finite_float(geom.get("width_max"))
    max_ord = _max_populated_branch_order(geom)
    ax_str = f", axial_segments={ax_segs}" if ax_segs is not None else ""

    lines = [
        (
            f"- Final geometry: height={_fmt_num(height)}, crown_width={_fmt_num(cw)}, "
            f"aspect_ratio={_fmt_num(ar)}, max_branch_order={max_ord}"
        ),
        (
            f"- Final BBox: min={_fmt_vec3(bbox.get('min'))}, max={_fmt_vec3(bbox.get('max'))}, "
            f"extent={_fmt_vec3(bbox.get('extent'))}"
        ),
        (
            f"- Final primitives: segments={segs}{ax_str}, polygons={polys}, gcs={gcs}, "
            f"surfaces={surfs}, total_seg_len={_fmt_num(tot_len)}, "
            f"width={_fmt_num(w_min)}..{_fmt_num(w_max)}"
        ),
    ]
    lean = geom.get("lean")
    com = geom.get("center_of_mass")
    if com is not None or lean is not None:
        lean_str = "n/a"
        if isinstance(lean, list) and len(lean) == 2:
            lx, lz = _as_finite_float(lean[0]), _as_finite_float(lean[1])
            if lx is not None and lz is not None:
                lean_str = f"({lx:.3g}, {lz:.3g}), mag={math.hypot(lx, lz):.3g}"
        lines.append(f"- Final balance: center_of_mass={_fmt_vec3(com)}, lean={lean_str}")

    if isinstance(starter_stats, Mapping):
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
        s_ax = _axial_segment_count(s_geom)
        c_com = com if isinstance(com, list) and len(com) == 3 else None
        s_com = s_geom.get("center_of_mass")
        s_com = s_com if isinstance(s_com, list) and len(s_com) == 3 else None
        c_com_y = _as_finite_float(c_com[1]) if c_com else None
        s_com_y = _as_finite_float(s_com[1]) if s_com else None

        delta_items = [
            _fmt_delta("height", height, _as_finite_float(s_geom.get("height"))),
            _fmt_delta("crown_width", cw, _as_finite_float(s_geom.get("crown_width"))),
            _fmt_delta("aspect_ratio", ar, _as_finite_float(s_geom.get("aspect_ratio"))),
            _fmt_delta("width_max", w_max, _as_finite_float(s_geom.get("width_max"))),
            _fmt_delta(
                "segments", float(segs), _as_finite_float(s_geom.get("segment_count")), is_int=True
            ),
            _fmt_delta(
                "axial_segments",
                float(ax_segs) if ax_segs is not None else None,
                float(s_ax) if s_ax is not None else None,
                is_int=True,
            ),
            _fmt_delta(
                "polygons", float(polys), _as_finite_float(s_geom.get("polygon_count")), is_int=True
            ),
            _fmt_delta("gcs", float(gcs), _as_finite_float(s_geom.get("gc_count")), is_int=True),
            _fmt_delta(
                "total_seg_len", tot_len, _as_finite_float(s_geom.get("total_segment_length"))
            ),
            _fmt_delta("min_y", c_min_y, s_min_y),
            _fmt_delta("com_y", c_com_y, s_com_y),
            _fmt_delta(
                "max_branch_order",
                float(max_ord),
                float(_max_populated_branch_order(s_geom)),
                is_int=True,
            ),
        ]
        deltas = [d for d in delta_items if d is not None]
        if deltas:
            lines.append("- Deltas vs starter: " + "; ".join(deltas))

    return "\n".join(lines)


def build_judge_user_message(
    *,
    category: str,
    instruction: str,
    final_stats: Mapping[str, Any] | None,
    starter_stats: Mapping[str, Any] | None,
    final_png: bytes,
    starter_png: bytes | None = None,
    anchors_png: bytes | None = None,
) -> Message:
    """Build a zero-leakage multimodal user message for one specimen."""
    morph_text = format_judge_morphology(final_stats, starter_stats=starter_stats)
    parts: list[TextPart | ImagePart] = []
    if anchors_png is not None:
        parts.append(
            TextPart(
                "Calibration Reference Sheet (4 labeled anchor levels A=1/1/1, B=2/4/1, "
                "C=3/3/3, D=4/5/5 — for scale calibration only, do NOT score this sheet):"
            )
        )
        parts.append(ImagePart(data=anchors_png, mime_type="image/png"))
    parts.append(
        TextPart(
            f"\nCandidate Specimen to Score:\n"
            f"Task category: {category}\n"
            f"Instruction: {instruction}\n\n"
            f"Morphology telemetry:\n{morph_text}"
        )
    )
    if starter_png is not None:
        parts.append(
            TextPart("\nImage 1 — STARTER plant 2x2 contact sheet (FRONT, SIDE +90, 3/4 ISO, TOP):")
        )
        parts.append(ImagePart(data=starter_png, mime_type="image/png"))
        parts.append(
            TextPart(
                "\nImage 2 — FINAL candidate plant 2x2 contact sheet "
                "(FRONT, SIDE +90, 3/4 ISO, TOP):"
            )
        )
    else:
        parts.append(
            TextPart(
                "\nImage — FINAL generated plant 2x2 contact sheet "
                "(FRONT, SIDE +90, 3/4 ISO, TOP):"
            )
        )
    parts.append(ImagePart(data=final_png, mime_type="image/png"))
    parts.append(
        TextPart(
            "\nReturn ONLY the JSON object with integer 1..5 scores for "
            "`botanical_plausibility`, `instruction_fidelity`, `fullness_and_organs`, "
            "and a concise `rationale`."
        )
    )
    return Message(role="user", parts=list(parts))


@dataclass(frozen=True, slots=True)
class ParsedJudgeScore:
    """Validated integer 1..5 scores and rationale from one VLM judge response."""

    botanical_plausibility: int
    instruction_fidelity: int
    fullness_and_organs: int
    rationale: str

    @property
    def composite(self) -> float:
        return round(
            (self.botanical_plausibility + self.instruction_fidelity + self.fullness_and_organs)
            / 3.0,
            4,
        )


def _validate_score_dict(parsed_obj: dict[str, Any]) -> ParsedJudgeScore:
    vals: dict[str, int] = {}
    for axis in JUDGE_AXES:
        if axis not in parsed_obj:
            raise JudgeParseError(f"missing required axis {axis!r}")
        raw_val = parsed_obj[axis]
        if isinstance(raw_val, bool) or not isinstance(raw_val, int):
            raise JudgeParseError(
                f"axis {axis!r} must be an integer 1..5, got {raw_val!r} ({type(raw_val).__name__})"
            )
        if not (1 <= raw_val <= 5):
            raise JudgeParseError(f"axis {axis!r} out of range 1..5: {raw_val}")
        vals[axis] = raw_val

    rationale_raw = parsed_obj.get("rationale")
    if not isinstance(rationale_raw, str) or not rationale_raw.strip():
        raise JudgeParseError("rationale must be a non-empty string")
    rationale = " ".join(rationale_raw.strip().split())
    if len(rationale) > 600:
        rationale = rationale[:597].rstrip() + "..."

    return ParsedJudgeScore(
        botanical_plausibility=vals["botanical_plausibility"],
        instruction_fidelity=vals["instruction_fidelity"],
        fullness_and_organs=vals["fullness_and_organs"],
        rationale=rationale,
    )


def _decode_json_objects_in_text(text: str) -> tuple[list[dict[str, Any]], Exception | None]:
    decoder = json.JSONDecoder(
        parse_constant=_reject_nonfinite,
        object_pairs_hook=_reject_duplicate_keys,
    )
    found: list[dict[str, Any]] = []
    last_err: Exception | None = None
    idx = 0
    n = len(text)
    while idx < n:
        pos = text.find("{", idx)
        if pos == -1:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
        except (ValueError, JudgeParseError) as exc:
            last_err = exc
            idx = pos + 1
            continue
        if isinstance(obj, dict):
            found.append(obj)
        idx = max(end, pos + 1)
    return found, last_err


def parse_judge_response(raw_text: str) -> ParsedJudgeScore:
    """Parse and strictly validate a judge JSON object with integer `1..5` scores."""
    stripped = raw_text.strip()
    if not stripped:
        raise JudgeParseError("empty judge response")

    # Prefer fenced JSON blocks first; fall back to raw-decoding every `{...}` in the response
    # so RubberPlant polygon syntax `{ . }` in surrounding prose never corrupts extraction.
    search_texts: list[str] = []
    for m in _FENCE_TAGGED_JSON_RE.finditer(stripped):
        search_texts.append(m.group(1).strip())
    for m in _FENCE_ANY_RE.finditer(stripped):
        body = m.group(1).strip()
        if body not in search_texts:
            search_texts.append(body)
    search_texts.append(stripped)

    last_err: Exception | None = None
    for block in search_texts:
        objs, decode_err = _decode_json_objects_in_text(block)
        if decode_err is not None:
            last_err = decode_err
        valid_scores: list[ParsedJudgeScore] = []
        for obj in objs:
            try:
                valid_scores.append(_validate_score_dict(obj))
            except JudgeParseError as exc:
                last_err = exc
        if len(valid_scores) == 1:
            return valid_scores[0]
        if len(valid_scores) > 1:
            # Allow identical repeats; fail closed on conflicting score objects.
            unique_tuples = {
                (s.botanical_plausibility, s.instruction_fidelity, s.fullness_and_organs)
                for s in valid_scores
            }
            if len(unique_tuples) == 1:
                return valid_scores[0]
            raise JudgeParseError(
                f"ambiguous judge response contained {len(valid_scores)} conflicting score objects"
            )

    raise JudgeParseError(f"failed to parse judge JSON: {last_err or 'no JSON object found'}")


def _safe_load_png(run_dir: Path, rel_path: Any) -> bytes | None:
    if not isinstance(rel_path, str) or not rel_path.strip():
        return None
    try:
        resolved_dir = run_dir.resolve()
        full = (resolved_dir / rel_path).resolve()
        if not full.is_relative_to(resolved_dir) or not full.is_file():
            return None
        return full.read_bytes()
    except (OSError, ValueError):
        return None


def _compute_candidate_config_sha256(manifest: Mapping[str, Any]) -> str | None:
    if not manifest:
        return None
    config_view = {
        "benchmark": manifest.get("benchmark"),
        "prompt_pack": manifest.get("prompt_pack"),
        "model": manifest.get("model"),
        "generation": manifest.get("generation"),
        "engine": manifest.get("engine"),
        "render": manifest.get("render"),
    }
    canonical = json.dumps(
        _json_safe(config_view),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return compute_text_sha256(canonical)


def _compute_specimen_sha256(task_row: Mapping[str, Any], run_dir: Path) -> str:
    final_ok = bool(task_row.get("final_ok"))
    category = str(task_row.get("category") or "")
    is_edit = category in ("param_edit", "struct_edit")
    final_png = _safe_load_png(run_dir, task_row.get("final_png_rel")) if final_ok else None
    rendered_ok = final_ok and final_png is not None
    starter_png = (
        _safe_load_png(run_dir, task_row.get("starter_png_rel"))
        if (rendered_ok and is_edit)
        else None
    )
    payload = {
        "task_id": str(task_row.get("task_id") or ""),
        "category": category,
        "instruction": str(task_row.get("instruction") or ""),
        "final_ok": rendered_ok,
        "final_png_sha256": hashlib.sha256(final_png).hexdigest() if rendered_ok else None,
        "starter_png_sha256": (
            hashlib.sha256(starter_png).hexdigest() if starter_png is not None else None
        ),
        "morphology_text": (
            format_judge_morphology(
                task_row.get("final_stats"),
                task_row.get("starter_stats") if is_edit else None,
            )
            if rendered_ok
            else None
        ),
    }
    canonical = json.dumps(
        _json_safe(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return compute_text_sha256(canonical)


def judge_single_specimen(
    task_row: Mapping[str, Any],
    *,
    run_dir: Path,
    client: ModelClient,
    system_prompt: str,
    thinking_level: str | None = None,
    max_tokens: int = 4096,
    anchors_png: bytes | None = None,
) -> dict[str, Any]:
    """Judge one benchmark task row; fail-closed 1/1/1 with 0 API calls if unrendered."""
    final_ok = bool(task_row.get("final_ok"))
    final_png = _safe_load_png(run_dir, task_row.get("final_png_rel")) if final_ok else None
    specimen_sha = _compute_specimen_sha256(task_row, run_dir)

    if not final_ok or final_png is None:
        return {
            "botanical_plausibility": 1,
            "instruction_fidelity": 1,
            "fullness_and_organs": 1,
            "composite": 1.0,
            "rationale": "failed compile/budget/render gate",
            "specimen_sha256": specimen_sha,
            "final_ok": False,
            "skipped_api": True,
            "attempts": 0,
            "usage": {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0},
            "estimated_usd": 0.0,
            "latency_ms": 0.0,
        }

    category = str(task_row.get("category") or "")
    is_edit = category in ("param_edit", "struct_edit")
    starter_png = (
        _safe_load_png(run_dir, task_row.get("starter_png_rel")) if is_edit else None
    )
    if is_edit and starter_png is None:
        raise FileNotFoundError(
            f"edit task {task_row.get('task_id')!r} is missing readable starter.png "
            f"(starter_png_rel={task_row.get('starter_png_rel')!r})"
        )
    user_msg = build_judge_user_message(
        category=category,
        instruction=str(task_row.get("instruction") or ""),
        final_stats=task_row.get("final_stats"),
        starter_stats=task_row.get("starter_stats") if is_edit else None,
        final_png=final_png,
        starter_png=starter_png,
        anchors_png=anchors_png,
    )

    messages: list[Message] = [
        Message.text("system", system_prompt),
        user_msg,
    ]

    total_usage = Usage()
    total_usd: float | None = 0.0
    t0 = time.monotonic()
    last_err: Exception | None = None
    parsed: ParsedJudgeScore | None = None
    attempts = 0

    for attempt in range(1, 3):
        attempts = attempt
        comp = client.complete(
            messages,
            temperature=0.0,
            max_tokens=max_tokens,
            thinking_level=thinking_level,
        )
        total_usage = Usage(
            input_tokens=total_usage.input_tokens + comp.usage.input_tokens,
            output_tokens=total_usage.output_tokens + comp.usage.output_tokens,
            cached_tokens=total_usage.cached_tokens + comp.usage.cached_tokens,
        )
        pricing = client.profile.pricing
        usd = pricing.estimate_usd(comp.usage) if pricing is not None else None
        if usd is None or total_usd is None:
            total_usd = None
        else:
            total_usd += usd

        try:
            parsed = parse_judge_response(comp.text)
            break
        except JudgeParseError as exc:
            last_err = exc
            if attempt == 1:
                prev_text = comp.text.strip()
                if prev_text:
                    messages.append(Message.text("assistant", prev_text[:1500]))
                    repair_text = (
                        f"Your previous response could not be parsed ({exc}). "
                        "Reply ONLY with a single valid JSON object containing integer 1..5 "
                        'scores for "botanical_plausibility", "instruction_fidelity", '
                        '"fullness_and_organs", and a non-empty string "rationale".'
                    )
                    messages.append(Message.text("user", repair_text))
                else:
                    # Avoid sending an empty assistant message (rejected by some APIs).
                    messages = [
                        Message.text("system", system_prompt),
                        Message(
                            role="user",
                            parts=[
                                *user_msg.parts,
                                TextPart(
                                    "\nIMPORTANT: Reply immediately with ONLY the raw JSON object "
                                    "(no extra commentary) containing integer 1..5 scores and a "
                                    "short rationale."
                                ),
                            ],
                        ),
                    ]

    latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
    if parsed is None:
        raise JudgeParseError(
            f"task {task_row.get('task_id')!r} failed judge JSON parsing after {attempts} "
            f"attempts: {last_err}"
        )

    return {
        "botanical_plausibility": parsed.botanical_plausibility,
        "instruction_fidelity": parsed.instruction_fidelity,
        "fullness_and_organs": parsed.fullness_and_organs,
        "composite": parsed.composite,
        "rationale": parsed.rationale,
        "specimen_sha256": specimen_sha,
        "final_ok": True,
        "skipped_api": False,
        "attempts": attempts,
        "usage": {
            "input_tokens": total_usage.input_tokens,
            "output_tokens": total_usage.output_tokens,
            "cached_tokens": total_usage.cached_tokens,
        },
        "estimated_usd": round(total_usd, 6) if total_usd is not None else None,
        "latency_ms": latency_ms,
    }


def _row_composite(row: Mapping[str, Any]) -> float:
    return sum(float(row[ax]) for ax in JUDGE_AXES) / 3.0


def _aggregate_judge_scores(
    scores: Mapping[str, Mapping[str, Any]],
    task_categories: Mapping[str, str],
) -> dict[str, Any]:
    def _summarize(ids: list[str]) -> dict[str, Any]:
        if not ids:
            return {"judged_count": 0}
        rows = [scores[tid] for tid in ids]
        rendered = [r for r in rows if not r.get("skipped_api")]
        out: dict[str, Any] = {
            "judged_count": len(rows),
            "rendered_count": len(rendered),
            "skipped_failed_count": len(rows) - len(rendered),
        }
        for axis in JUDGE_AXES:
            vals = [float(r[axis]) for r in rows]
            out[axis] = round(sum(vals) / len(vals), 4)
        comps = [_row_composite(r) for r in rows]
        out["composite"] = round(sum(comps) / len(comps), 4)
        if rendered:
            out["rendered_composite"] = round(
                sum(_row_composite(r) for r in rendered) / len(rendered), 4
            )
        out["total_input_tokens"] = sum(
            _as_int((r.get("usage") or {}).get("input_tokens")) or 0 for r in rows
        )
        out["total_output_tokens"] = sum(
            _as_int((r.get("usage") or {}).get("output_tokens")) or 0 for r in rows
        )
        out["total_cached_tokens"] = sum(
            _as_int((r.get("usage") or {}).get("cached_tokens")) or 0 for r in rows
        )
        usds = [_as_finite_float(r.get("estimated_usd")) for r in rows]
        out["estimated_usd"] = (
            round(sum(u for u in usds if u is not None), 6)
            if all(u is not None for u in usds)
            else None
        )
        return out

    all_ids = [tid for tid in task_categories if tid in scores]
    by_cat: dict[str, Any] = {}
    for cat in ("param_edit", "struct_edit", "generation"):
        c_ids = [tid for tid in all_ids if task_categories.get(tid) == cat]
        if c_ids:
            by_cat[cat] = _summarize(c_ids)
    return {
        "overall": _summarize(all_ids),
        "by_category": by_cat,
    }


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        json.dumps(_json_safe(dict(payload)), indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    )
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            fh.write(text)
            tmp_path = Path(fh.name)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        raise


def _close_clients_safely(clients: Sequence[ModelClient]) -> None:
    for cli in clients:
        close_fn = getattr(cli, "close", None)
        if callable(close_fn):
            with contextlib.suppress(Exception):
                close_fn()


def _is_forbidden_human_scores_path(path: Path) -> bool:
    low = path.name.lower()
    return low == "human_scores.json" or low.endswith(".human_scores.json")


def _validate_existing_score_entry(sc: Any) -> dict[str, Any] | None:
    if not isinstance(sc, dict):
        return None
    for ax in JUDGE_AXES:
        val = _as_int(sc.get(ax))
        if val is None or not (1 <= val <= 5):
            return None
    normalized = dict(sc)
    normalized["composite"] = round(_row_composite(normalized), 4)
    return normalized


def judge_benchmark_run(
    run_dir: Path,
    *,
    client_factory: Callable[[], ModelClient],
    thinking_level: str | None = None,
    max_tokens: int = 4096,
    workers: int = 4,
    resume: bool = False,
    out_path: Path | None = None,
    task_ids: Sequence[str] | None = None,
    rubric_path: Path | None = None,
    anchors_image_path: Path | None = None,
    use_default_anchors: bool = True,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Run the VLM visual judge over a benchmark `run_dir` and write `vlm_judge_scores.json`."""
    if workers < 1:
        raise ValueError(f"workers must be >= 1, got {workers}")

    resolved_dir = Path(run_dir).resolve()
    results_path = resolved_dir / "results.jsonl"
    manifest_path = resolved_dir / "run_manifest.json"
    if not results_path.is_file():
        raise FileNotFoundError(f"missing results.jsonl in {resolved_dir}")

    target_path = (
        (resolved_dir / "vlm_judge_scores.json")
        if out_path is None
        else Path(out_path).resolve()
    )
    if _is_forbidden_human_scores_path(target_path):
        raise ValueError(f"refusing to write VLM judge scores into {target_path.name!r}")

    resolved_root: Path | None = None
    try:
        resolved_root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    except FileNotFoundError:
        resolved_root = None

    if rubric_path is None and resolved_root is not None:
        candidate_rubric = resolved_root / "benchmarks" / "v2" / "rubric.md"
        if candidate_rubric.is_file():
            rubric_path = candidate_rubric

    eff_anchors_path = anchors_image_path
    if eff_anchors_path is not None and not eff_anchors_path.is_file():
        raise FileNotFoundError(f"visual anchors image not found: {eff_anchors_path}")
    if eff_anchors_path is None and use_default_anchors and resolved_root is not None:
        candidate_anchors = resolved_root / "benchmarks" / "v2" / "judge" / "anchors_v1_dev.png"
        if candidate_anchors.is_file():
            eff_anchors_path = candidate_anchors
    anchors_png = eff_anchors_path.read_bytes() if eff_anchors_path is not None else None
    anchors_sha = compute_file_sha256(eff_anchors_path) if eff_anchors_path is not None else None

    system_prompt, prompt_sha = build_judge_system_prompt(
        rubric_path,
        anchors_image_path=eff_anchors_path,
    )
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    )
    rows: list[dict[str, Any]] = [
        json.loads(line)
        for line in results_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    task_order: list[str] = []
    row_by_id: dict[str, dict[str, Any]] = {}
    cat_by_id: dict[str, str] = {}
    for r in rows:
        tid = str(r["task_id"])
        if tid in row_by_id:
            raise ValueError(f"duplicate task_id {tid!r} in {results_path}")
        task_order.append(tid)
        row_by_id[tid] = r
        cat_by_id[tid] = str(r.get("category") or "")

    if task_ids is not None:
        wanted = set(task_ids)
        selected_ids = [tid for tid in task_order if tid in wanted]
        missing = sorted(wanted - set(selected_ids))
        if missing:
            raise ValueError(f"unknown task_id(s) for {resolved_dir}: {missing}")
    else:
        selected_ids = list(task_order)

    if not selected_ids:
        raise ValueError("no tasks selected for judging")

    bench_meta = manifest.get("benchmark") or {}
    model_meta = manifest.get("model") or {}
    git_meta = manifest.get("git") or {}
    pack_meta = manifest.get("prompt_pack") or {}
    expected_suite = bench_meta.get("suite") or "unknown"
    expected_model = model_meta.get("model") or "unknown"
    expected_provider = model_meta.get("provider") or "unknown"
    expected_bench_sha = bench_meta.get("sha256")
    expected_pack_sha = pack_meta.get("sha256")
    expected_candidate_cfg_sha = _compute_candidate_config_sha256(manifest)

    created_clients: list[ModelClient] = []
    try:
        probe_client = client_factory()
        created_clients.append(probe_client)
        profile = probe_client.profile

        if not profile.supports_vision:
            raise ValueError(
                f"VLM judge requires a vision-capable model, but "
                f"{profile.provider}:{profile.model} has supports_vision=False"
            )

        existing_scores: dict[str, dict[str, Any]] = {}
        existing_payload: dict[str, Any] | None = None
        dropped_stale = False
        if resume and target_path.is_file():
            try:
                prev = json.loads(target_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ValueError(f"cannot resume unreadable {target_path}: {exc}") from exc
            if not isinstance(prev, dict):
                raise ValueError(f"cannot resume malformed {target_path}: expected JSON object")
            mismatches: list[str] = []
            if prev.get("judge_model") != profile.model:
                mismatches.append(f"judge_model={prev.get('judge_model')!r} != {profile.model!r}")
            if prev.get("judge_provider") != profile.provider:
                mismatches.append(
                    f"judge_provider={prev.get('judge_provider')!r} != {profile.provider!r}"
                )
            if prev.get("judge_thinking_level") != thinking_level:
                mismatches.append(
                    f"judge_thinking_level={prev.get('judge_thinking_level')!r} "
                    f"!= {thinking_level!r}"
                )
            if prev.get("judge_max_tokens") != max_tokens:
                mismatches.append(
                    f"judge_max_tokens={prev.get('judge_max_tokens')!r} != {max_tokens!r}"
                )
            if prev.get("judge_prompt_sha256") != prompt_sha:
                mismatches.append("judge_prompt_sha256 mismatch")
            if prev.get("visual_anchors_sha256") != anchors_sha:
                mismatches.append("visual_anchors_sha256 mismatch")
            if prev.get("suite") != expected_suite:
                mismatches.append(f"suite={prev.get('suite')!r} != {expected_suite!r}")
            if prev.get("model") != expected_model:
                mismatches.append(f"model={prev.get('model')!r} != {expected_model!r}")
            if prev.get("provider") != expected_provider:
                mismatches.append(f"provider={prev.get('provider')!r} != {expected_provider!r}")
            if prev.get("benchmark_sha256") != expected_bench_sha:
                mismatches.append("benchmark_sha256 mismatch")
            if prev.get("prompt_pack_sha256") != expected_pack_sha:
                mismatches.append("prompt_pack_sha256 mismatch")
            if prev.get("candidate_config_sha256") != expected_candidate_cfg_sha:
                mismatches.append("candidate_config_sha256 mismatch")
            if mismatches:
                raise ValueError(
                    f"cannot resume incompatible vlm_judge_scores.json ({target_path}): "
                    + "; ".join(mismatches)
                )
            prev_scores = prev.get("scores")
            if not isinstance(prev_scores, dict):
                raise ValueError(f"cannot resume malformed {target_path}: missing 'scores' object")
            for tid, sc in prev_scores.items():
                valid_entry = _validate_existing_score_entry(sc)
                if valid_entry is None:
                    raise ValueError(
                        f"cannot resume malformed {target_path}: invalid score entry for {tid!r}"
                    )
                tid_str = str(tid)
                if tid_str not in row_by_id:
                    dropped_stale = True
                    continue
                cur_specimen_sha = _compute_specimen_sha256(row_by_id[tid_str], resolved_dir)
                if valid_entry.get("specimen_sha256") != cur_specimen_sha:
                    dropped_stale = True
                    continue
                existing_scores[tid_str] = valid_entry
            existing_payload = prev

        def _build_payload(cur_scores: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
            ordered_scores = {tid: cur_scores[tid] for tid in task_order if tid in cur_scores}
            summary = _aggregate_judge_scores(ordered_scores, cat_by_id)
            return {
                "schema_version": 1,
                "judged_at_utc": datetime.now(UTC).isoformat(),
                "suite": expected_suite,
                "model": expected_model,
                "provider": expected_provider,
                "git_sha": git_meta.get("sha"),
                "prompt_pack_sha256": expected_pack_sha,
                "benchmark_sha256": expected_bench_sha,
                "candidate_config_sha256": expected_candidate_cfg_sha,
                "judge_model": profile.model,
                "judge_provider": profile.provider,
                "judge_thinking_level": thinking_level,
                "judge_temperature": 0.0,
                "judge_max_tokens": max_tokens,
                "judge_prompt_sha256": prompt_sha,
                "visual_anchors_sha256": anchors_sha,
                "summary": summary,
                "scores": ordered_scores,
            }

        pending_ids = [tid for tid in selected_ids if tid not in existing_scores]
        if not pending_ids and existing_payload is not None and not dropped_stale:
            return existing_payload

        scores_map: dict[str, dict[str, Any]] = dict(existing_scores)
        if not pending_ids:
            final_payload = _build_payload(scores_map)
            _atomic_write_json(target_path, final_payload)
            return final_payload

        eff_workers = min(workers, len(pending_ids))
        # Construct all worker clients on the main thread (reusing probe_client)
        # so client_factory need not be thread-safe.
        for _ in range(eff_workers - 1):
            created_clients.append(client_factory())

        if eff_workers == 1:
            for tid in pending_ids:
                res = judge_single_specimen(
                    row_by_id[tid],
                    run_dir=resolved_dir,
                    client=created_clients[0],
                    system_prompt=system_prompt,
                    thinking_level=thinking_level,
                    max_tokens=max_tokens,
                    anchors_png=anchors_png,
                )
                scores_map[tid] = res
                _atomic_write_json(target_path, _build_payload(scores_map))
            return _build_payload(scores_map)

        # Parallel execution with explicit cancellation & persistence of all completed scores
        cancel_event = threading.Event()
        write_lock = threading.Lock()
        client_pool: list[ModelClient] = list(created_clients)
        pool_lock = threading.Lock()

        def _run_one(tid: str) -> tuple[str, dict[str, Any]] | None:
            if cancel_event.is_set():
                return None
            with pool_lock:
                worker_client = client_pool.pop()
            try:
                if cancel_event.is_set():
                    return None
                res = judge_single_specimen(
                    row_by_id[tid],
                    run_dir=resolved_dir,
                    client=worker_client,
                    system_prompt=system_prompt,
                    thinking_level=thinking_level,
                    max_tokens=max_tokens,
                    anchors_png=anchors_png,
                )
                return tid, res
            finally:
                with pool_lock:
                    client_pool.append(worker_client)

        first_error: BaseException | None = None
        with ThreadPoolExecutor(max_workers=eff_workers) as pool:
            futs: dict[Future[tuple[str, dict[str, Any]] | None], str] = {
                pool.submit(_run_one, tid): tid for tid in pending_ids
            }
            for fut in as_completed(futs):
                if fut.cancelled():
                    continue
                try:
                    item = fut.result()
                except BaseException as exc:
                    if first_error is None:
                        first_error = exc
                    cancel_event.set()
                    for other in futs:
                        if other is not fut:
                            other.cancel()
                    continue
                if item is None:
                    continue
                done_tid, res = item
                with write_lock:
                    scores_map[done_tid] = res
                    _atomic_write_json(target_path, _build_payload(scores_map))

        if first_error is not None:
            raise first_error
        return _build_payload(scores_map)
    finally:
        _close_clients_safely(created_clients)


# ---------------------------------------------------------------------------
# Calibration statistics and v1 human-grade evaluation protocol (§4.2)
# ---------------------------------------------------------------------------


def quadratic_weighted_kappa(
    y_true: Sequence[int],
    y_pred: Sequence[int],
    *,
    min_rating: int = 1,
    max_rating: int = 5,
) -> float | None:
    """Compute exact quadratic-weighted Cohen's kappa on discrete ratings `[min..max]`."""
    n = len(y_true)
    if n == 0 or n != len(y_pred):
        return None
    k = max_rating - min_rating + 1
    if k < 2:
        return None
    obs = np.zeros((k, k), dtype=np.float64)
    for a, b in zip(y_true, y_pred, strict=True):
        ia = int(a) - min_rating
        ib = int(b) - min_rating
        if not (0 <= ia < k and 0 <= ib < k):
            raise ValueError(f"rating out of [{min_rating}, {max_rating}]: {(a, b)}")
        obs[ia, ib] += 1.0
    hist_true = obs.sum(axis=1)
    hist_pred = obs.sum(axis=0)
    expected = np.outer(hist_true, hist_pred) / float(n)
    idx = np.arange(k, dtype=np.float64)
    weights = ((idx[:, None] - idx[None, :]) ** 2) / float((k - 1) ** 2)
    num = float((weights * obs).sum())
    den = float((weights * expected).sum())
    if den <= 1e-12:
        return 1.0 if num <= 1e-12 else 0.0
    val = 1.0 - (num / den)
    return round(val, 4) if math.isfinite(val) else None


def _safe_corr(fn: Callable[[Any, Any], Any], a: np.ndarray, b: np.ndarray) -> float | None:
    if a.size < 2 or not (np.isfinite(a).all() and np.isfinite(b).all()):
        return None
    if float(np.std(a)) <= 1e-12 or float(np.std(b)) <= 1e-12:
        return None
    res = fn(a, b)
    stat = float(res.statistic)
    return round(stat, 4) if math.isfinite(stat) else None


def _axis_metrics(
    human_vals: Sequence[float],
    vlm_vals: Sequence[float],
    *,
    discrete_range: tuple[int, int] | None = None,
) -> dict[str, Any]:
    if not human_vals or len(human_vals) != len(vlm_vals):
        return {"n": 0}
    h = np.asarray(human_vals, dtype=np.float64)
    v = np.asarray(vlm_vals, dtype=np.float64)
    diff = v - h
    out: dict[str, Any] = {
        "n": int(h.size),
        "human_mean": round(float(np.mean(h)), 4),
        "vlm_mean": round(float(np.mean(v)), 4),
        "mean_bias": round(float(np.mean(diff)), 4),
        "mae": round(float(np.mean(np.abs(diff))), 4),
        "rmse": round(float(np.sqrt(np.mean(diff**2))), 4),
        "spearman_rho": _safe_corr(spearmanr, h, v),
        "pearson_r": _safe_corr(pearsonr, h, v),
    }
    if discrete_range is not None:
        lo, hi = discrete_range
        out["qwk"] = quadratic_weighted_kappa(
            [int(round(x)) for x in human_vals],
            [int(round(x)) for x in vlm_vals],
            min_rating=lo,
            max_rating=hi,
        )
    return out


def _compare_model_rankings(
    models: Sequence[str],
    human_exact: Mapping[str, float],
    vlm_exact: Mapping[str, float],
    *,
    tol: float = 1e-12,
) -> dict[str, Any]:
    """Compare model rankings using exact unrounded means without alphabetical tie bias."""
    if len(models) < 2:
        order = list(models)
        return {
            "human_order": order,
            "vlm_order": order,
            "strict_match": False,
            "no_inversion": False,
            "human_has_tie": False,
            "vlm_has_tie": False,
            "inversions": 0,
        }

    def _sgn(diff: float) -> int:
        if diff > tol:
            return 1
        if diff < -tol:
            return -1
        return 0

    strict_ok = True
    no_inversion = True
    human_has_tie = False
    vlm_has_tie = False
    inversions = 0
    m_list = list(models)
    for i in range(len(m_list)):
        for j in range(i + 1, len(m_list)):
            a, b = m_list[i], m_list[j]
            hs = _sgn(human_exact[a] - human_exact[b])
            vs = _sgn(vlm_exact[a] - vlm_exact[b])
            if hs == 0:
                human_has_tie = True
            if vs == 0:
                vlm_has_tie = True
            if hs != vs:
                strict_ok = False
            if hs != 0 and vs == -hs:
                no_inversion = False
                inversions += 1

    human_order = sorted(m_list, key=lambda mk: (-human_exact[mk], mk))
    vlm_order = sorted(m_list, key=lambda mk: (-vlm_exact[mk], mk))
    return {
        "human_order": human_order,
        "vlm_order": vlm_order,
        "strict_match": strict_ok,
        "no_inversion": no_inversion,
        "human_has_tie": human_has_tie,
        "vlm_has_tie": vlm_has_tie,
        "inversions": inversions,
    }


def compute_calibration_metrics(
    paired_records: Sequence[Mapping[str, Any]],
    *,
    dev_task_ids: Sequence[str] = DEV_CALIBRATION_TASK_IDS,
    min_held_out_models: int = ACCEPTANCE_MIN_HELD_OUT_MODELS,
    min_held_out_specimens: int = ACCEPTANCE_MIN_HELD_OUT_SPECIMENS,
) -> dict[str, Any]:
    """Compute full stratified calibration statistics, per-model bias, and rank concordance."""
    dev_set = set(dev_task_ids)

    def _slice_stats(recs: list[Mapping[str, Any]]) -> dict[str, Any]:
        if not recs:
            return {"n": 0}
        by_axis: dict[str, Any] = {}
        for axis in JUDGE_AXES:
            by_axis[axis] = _axis_metrics(
                [float(r["human"][axis]) for r in recs],
                [float(r["vlm"][axis]) for r in recs],
                discrete_range=(1, 5),
            )
        h_comp = [sum(float(r["human"][ax]) for ax in JUDGE_AXES) / 3.0 for r in recs]
        v_comp = [sum(float(r["vlm"][ax]) for ax in JUDGE_AXES) / 3.0 for r in recs]
        comp_metrics = _axis_metrics(h_comp, v_comp)
        comp_metrics["sum_qwk"] = quadratic_weighted_kappa(
            [int(round(3.0 * x)) for x in h_comp],
            [int(round(3.0 * x)) for x in v_comp],
            min_rating=3,
            max_rating=15,
        )

        # Per-model signed bias & exact unrounded ranking concordance
        models = sorted({str(r["model_key"]) for r in recs})
        per_model: dict[str, Any] = {}
        h_overall_exact: dict[str, float] = {}
        v_overall_exact: dict[str, float] = {}
        h_gen_exact: dict[str, float] = {}
        v_gen_exact: dict[str, float] = {}
        for mk in models:
            m_recs = [r for r in recs if str(r["model_key"]) == mk]
            mh = [sum(float(r["human"][ax]) for ax in JUDGE_AXES) / 3.0 for r in m_recs]
            mv = [sum(float(r["vlm"][ax]) for ax in JUDGE_AXES) / 3.0 for r in m_recs]
            h_mean = sum(mh) / len(mh)
            v_mean = sum(mv) / len(mv)
            h_overall_exact[mk] = h_mean
            v_overall_exact[mk] = v_mean

            g_recs = [r for r in m_recs if str(r.get("category")) == "generation"]
            gh = [sum(float(r["human"][ax]) for ax in JUDGE_AXES) / 3.0 for r in g_recs]
            gv = [sum(float(r["vlm"][ax]) for ax in JUDGE_AXES) / 3.0 for r in g_recs]
            if gh:
                h_gen_exact[mk] = sum(gh) / len(gh)
                v_gen_exact[mk] = sum(gv) / len(gv)

            axis_bias = {
                ax: round(
                    sum(float(r["vlm"][ax]) - float(r["human"][ax]) for r in m_recs) / len(m_recs),
                    4,
                )
                for ax in JUDGE_AXES
            }
            per_model[mk] = {
                "n": len(m_recs),
                "human_composite": round(h_mean, 4),
                "vlm_composite": round(v_mean, 4),
                "signed_bias": round(v_mean - h_mean, 4),
                "axis_signed_bias": axis_bias,
                "generation_human_composite": (
                    round(h_gen_exact[mk], 4) if mk in h_gen_exact else None
                ),
                "generation_vlm_composite": (
                    round(v_gen_exact[mk], 4) if mk in v_gen_exact else None
                ),
            }

        ov_rk = _compare_model_rankings(models, h_overall_exact, v_overall_exact)
        gen_models = [mk for mk in models if mk in h_gen_exact]
        gen_rk = _compare_model_rankings(gen_models, h_gen_exact, v_gen_exact)

        return {
            "n": len(recs),
            "axes": by_axis,
            "composite": comp_metrics,
            "per_model": per_model,
            "ranking": {
                "human_overall": ov_rk["human_order"],
                "vlm_overall": ov_rk["vlm_order"],
                "overall_strict_match": ov_rk["strict_match"],
                "overall_no_inversion": ov_rk["no_inversion"],
                "overall_human_has_tie": ov_rk["human_has_tie"],
                "overall_vlm_has_tie": ov_rk["vlm_has_tie"],
                "overall_inversions": ov_rk["inversions"],
                "human_generation": gen_rk["human_order"],
                "vlm_generation": gen_rk["vlm_order"],
                "generation_strict_match": gen_rk["strict_match"],
                "generation_no_inversion": gen_rk["no_inversion"],
                "generation_human_has_tie": gen_rk["human_has_tie"],
                "generation_vlm_has_tie": gen_rk["vlm_has_tie"],
                "generation_inversions": gen_rk["inversions"],
            },
        }

    all_recs = list(paired_records)
    dev_recs = [r for r in all_recs if str(r["task_id"]) in dev_set]
    held_recs = [r for r in all_recs if str(r["task_id"]) not in dev_set]
    held_rendered = [r for r in held_recs if bool(r.get("final_ok"))]
    all_rendered = [r for r in all_recs if bool(r.get("final_ok"))]

    slices = {
        "dev": _slice_stats(dev_recs),
        "held_out": _slice_stats(held_recs),
        "held_out_rendered": _slice_stats(held_rendered),
        "all": _slice_stats(all_recs),
        "all_rendered": _slice_stats(all_rendered),
    }

    held = slices["held_out"]
    held_rend = slices["held_out_rendered"]
    ho_rho = (held.get("composite") or {}).get("spearman_rho")
    ho_rend_rho = (held_rend.get("composite") or {}).get("spearman_rho")
    ho_mae = (held.get("composite") or {}).get("mae")
    ho_rk = held.get("ranking") or {}

    ho_n = int(held.get("n") or 0)
    ho_models = len(held.get("per_model") or {})
    coverage_ok = ho_models >= min_held_out_models and ho_n >= min_held_out_specimens

    gate_checks = {
        "held_out_coverage_complete": coverage_ok,
        "held_out_composite_spearman_ge_0_80": (
            ho_rho is not None and ho_rho >= ACCEPTANCE_MIN_HELD_OUT_SPEARMAN
        ),
        "held_out_rendered_composite_spearman_ge_0_72": (
            ho_rend_rho is not None and ho_rend_rho >= ACCEPTANCE_MIN_HELD_OUT_RENDERED_SPEARMAN
        ),
        "held_out_composite_mae_le_0_55": (
            ho_mae is not None and ho_mae <= ACCEPTANCE_MAX_HELD_OUT_MAE
        ),
        "held_out_overall_strict_rank_match": bool(ho_rk.get("overall_strict_match")),
        "held_out_generation_no_inversion": bool(ho_rk.get("generation_no_inversion")),
    }
    return {
        "dev_task_ids": list(dev_task_ids),
        "slices": slices,
        "acceptance_gate": {
            "passed": all(gate_checks.values()),
            "checks": gate_checks,
        },
    }


def _match_v1_runs_to_baselines(
    v1_runs_dir: Path,
    v1_baselines_dir: Path,
) -> list[tuple[str, Path, Path]]:
    """Pair each `*.human_scores.json` in `v1_baselines_dir` with its matching `v1` run dir."""
    runs_index: dict[tuple[str, str | None], list[tuple[Path, dict[str, Any]]]] = {}
    for run_dir in sorted(v1_runs_dir.iterdir()):
        if not run_dir.is_dir():
            continue
        manifest_p = run_dir / "run_manifest.json"
        results_p = run_dir / "results.jsonl"
        if not manifest_p.is_file() or not results_p.is_file():
            continue
        m = json.loads(manifest_p.read_text(encoding="utf-8"))
        if (m.get("benchmark") or {}).get("suite") != "full":
            continue
        model_name = str((m.get("model") or {}).get("model") or "")
        think = (m.get("generation") or {}).get("thinking_level")
        key = (model_name, str(think) if think is not None else None)
        runs_index.setdefault(key, []).append((run_dir, m))

    def _disambiguate(
        cands: list[tuple[Path, dict[str, Any]]], hs: Mapping[str, Any], hs_name: str
    ) -> Path:
        # Always enforce every provenance hash present in `*.human_scores.json`, even on singletons,
        # so a mismatched experiment run can never be silently paired with archived human grades.
        filtered = list(cands)
        for hs_field, path_keys in (
            ("benchmark_sha256", ("benchmark", "sha256")),
            ("prompt_pack_sha256", ("prompt_pack", "sha256")),
            ("git_sha", ("git", "sha")),
        ):
            want = hs.get(hs_field)
            if not want:
                continue
            narrowed = [
                (rd, m)
                for rd, m in filtered
                if ((m.get(path_keys[0]) or {}).get(path_keys[1])) == want
            ]
            if not narrowed:
                raise ValueError(
                    f"provenance mismatch for {hs_name}: no candidate run matches "
                    f"{hs_field}={want!r} (checked {[rd.name for rd, _ in filtered]})"
                )
            filtered = narrowed
        if len(filtered) == 1:
            return filtered[0][0]
        raise ValueError(
            f"ambiguous v1 run directories for {hs_name}: "
            f"{[rd.name for rd, _ in filtered]}"
        )

    pairs: list[tuple[str, Path, Path]] = []
    for hs_path in sorted(v1_baselines_dir.glob("*.human_scores.json")):
        hs = json.loads(hs_path.read_text(encoding="utf-8"))
        stem = hs_path.name.removesuffix(".human_scores.json")
        model_name = str(hs.get("model") or "")
        summary_p = v1_baselines_dir / f"{stem}.json"
        think: str | None = None
        think_explicit = False
        if summary_p.is_file():
            sdata = json.loads(summary_p.read_text(encoding="utf-8"))
            gen_block = (
                (sdata.get("run_manifest") or {}).get("generation")
                or sdata.get("generation")
                or {}
            )
            if "thinking_level" in gen_block:
                think_explicit = True
                t_val = gen_block.get("thinking_level")
                think = str(t_val) if t_val is not None else None

        exact_cands = runs_index.get((model_name, think), [])
        if exact_cands:
            matched = _disambiguate(exact_cands, hs, hs_path.name)
        elif not think_explicit and think is None:
            # Only fall back to unique model match when baseline summary omitted thinking_level.
            model_cands = [
                item for (mn, _), items in runs_index.items() if mn == model_name for item in items
            ]
            if not model_cands:
                raise FileNotFoundError(
                    f"no matching full v1 run directory in {v1_runs_dir} for {hs_path.name} "
                    f"(model={model_name!r}, thinking_level=None)"
                )
            matched = _disambiguate(model_cands, hs, hs_path.name)
        else:
            raise FileNotFoundError(
                f"no matching full v1 run directory in {v1_runs_dir} for {hs_path.name} "
                f"(model={model_name!r}, thinking_level={think!r})"
            )
        pairs.append((stem, hs_path, matched))

    if not pairs:
        raise FileNotFoundError(f"no *.human_scores.json files found in {v1_baselines_dir}")
    return pairs


def calibrate_judge_on_v1(
    *,
    v1_runs_dir: Path,
    v1_baselines_dir: Path,
    client_factory: Callable[[], ModelClient],
    thinking_level: str | None = None,
    max_tokens: int = 4096,
    workers: int = 4,
    calibration_slice: CalibrationSlice = "all",
    cache_dir: Path | None = None,
    resume: bool = True,
    rubric_path: Path | None = None,
    anchors_image_path: Path | None = None,
    use_default_anchors: bool = True,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Run one candidate VLM judge over `v1` human-graded runs and report calibration metrics."""
    pairs = _match_v1_runs_to_baselines(
        Path(v1_runs_dir).resolve(),
        Path(v1_baselines_dir).resolve(),
    )
    resolved_root: Path | None = None
    try:
        resolved_root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    except FileNotFoundError:
        resolved_root = None

    eff_rubric = rubric_path
    if eff_rubric is None and resolved_root is not None:
        cand_r = resolved_root / "benchmarks" / "v2" / "rubric.md"
        if cand_r.is_file():
            eff_rubric = cand_r
    eff_anchors = anchors_image_path
    if eff_anchors is None and use_default_anchors and resolved_root is not None:
        cand_a = resolved_root / "benchmarks" / "v2" / "judge" / "anchors_v1_dev.png"
        if cand_a.is_file():
            eff_anchors = cand_a
    _, prompt_sha = build_judge_system_prompt(eff_rubric, anchors_image_path=eff_anchors)

    probe_client = client_factory()
    try:
        probe_profile = probe_client.profile
    finally:
        _close_clients_safely([probe_client])
    if not probe_profile.supports_vision:
        raise ValueError(
            f"VLM judge calibration requires a vision-capable model, but "
            f"{probe_profile.provider}:{probe_profile.model} has supports_vision=False"
        )

    judge_slug = sanitize_task_id(
        f"{probe_profile.provider}_{probe_profile.model}_"
        f"{thinking_level or 'default'}_{prompt_sha[:12]}"
    )
    base_cache = (
        Path(cache_dir).resolve()
        if cache_dir is not None
        else Path(v1_runs_dir).resolve() / "_judge_calibration_cache"
    )
    eff_cache = base_cache / judge_slug
    eff_cache.mkdir(parents=True, exist_ok=True)

    dev_set = set(DEV_CALIBRATION_TASK_IDS)
    paired_records: list[dict[str, Any]] = []
    total_input = 0
    total_output = 0
    total_cached = 0
    total_usd: float | None = 0.0
    judge_meta: dict[str, Any] = {}

    for model_key, hs_path, run_dir in pairs:
        hs_data = json.loads(hs_path.read_text(encoding="utf-8"))
        human_scores: dict[str, Any] = hs_data.get("scores") or {}
        run_rows = {
            str(r["task_id"]): r
            for r in (
                json.loads(line)
                for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        }
        if calibration_slice == "dev":
            selected = [tid for tid in run_rows if tid in dev_set and tid in human_scores]
        elif calibration_slice == "held_out":
            selected = [tid for tid in run_rows if tid not in dev_set and tid in human_scores]
        else:
            selected = [tid for tid in run_rows if tid in human_scores]

        cache_file = eff_cache / f"{model_key}.vlm_judge_scores.json"
        judged = judge_benchmark_run(
            run_dir,
            client_factory=client_factory,
            thinking_level=thinking_level,
            max_tokens=max_tokens,
            workers=workers,
            resume=resume,
            out_path=cache_file,
            task_ids=selected,
            rubric_path=eff_rubric,
            anchors_image_path=eff_anchors,
            use_default_anchors=use_default_anchors,
            repo_root=repo_root,
        )
        judge_meta = {
            "judge_model": judged["judge_model"],
            "judge_provider": judged["judge_provider"],
            "judge_thinking_level": judged["judge_thinking_level"],
            "judge_temperature": judged["judge_temperature"],
            "judge_max_tokens": judged["judge_max_tokens"],
            "judge_prompt_sha256": judged["judge_prompt_sha256"],
            "visual_anchors_sha256": judged.get("visual_anchors_sha256"),
        }
        vlm_scores = judged["scores"]
        for tid in selected:
            h_sc = human_scores[tid]
            v_sc = vlm_scores[tid]
            row = run_rows[tid]
            paired_records.append(
                {
                    "model_key": model_key,
                    "task_id": tid,
                    "category": str(row.get("category") or ""),
                    "final_ok": bool(row.get("final_ok")) and not bool(v_sc.get("skipped_api")),
                    "human": {ax: int(h_sc[ax]) for ax in JUDGE_AXES},
                    "vlm": {ax: int(v_sc[ax]) for ax in JUDGE_AXES},
                }
            )
            u = v_sc.get("usage") or {}
            total_input += _as_int(u.get("input_tokens")) or 0
            total_output += _as_int(u.get("output_tokens")) or 0
            total_cached += _as_int(u.get("cached_tokens")) or 0
            u_usd = _as_finite_float(v_sc.get("estimated_usd"))
            if u_usd is None or total_usd is None:
                total_usd = None
            else:
                total_usd += u_usd

    metrics = compute_calibration_metrics(paired_records)
    return {
        "schema_version": 1,
        "calibrated_at_utc": datetime.now(UTC).isoformat(),
        "calibration_slice": calibration_slice,
        **judge_meta,
        "cost": {
            "total_input_tokens": total_input,
            "total_output_tokens": total_output,
            "total_cached_tokens": total_cached,
            "estimated_usd": round(total_usd, 6) if total_usd is not None else None,
        },
        **metrics,
    }


__all__ = [
    "ACCEPTANCE_MAX_HELD_OUT_MAE",
    "ACCEPTANCE_MIN_HELD_OUT_RENDERED_SPEARMAN",
    "ACCEPTANCE_MIN_HELD_OUT_SPEARMAN",
    "CalibrationSlice",
    "DEV_CALIBRATION_TASK_IDS",
    "JUDGE_AXES",
    "JudgeParseError",
    "ParsedJudgeScore",
    "build_judge_system_prompt",
    "build_judge_user_message",
    "calibrate_judge_on_v1",
    "compute_calibration_metrics",
    "format_judge_morphology",
    "judge_benchmark_run",
    "judge_single_specimen",
    "parse_judge_response",
    "quadratic_weighted_kappa",
]
