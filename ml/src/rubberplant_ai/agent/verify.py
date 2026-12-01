"""Engine verification pipeline (`check` -> `stats` -> `contact-sheet` + non-bg check)."""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np
from PIL import Image, UnidentifiedImageError

from ..bridge import DEFAULT_BUDGET, BridgeError, CliWorker, ExecutionBudget, ViewerWorker

VerificationStatus = Literal[
    "ok",
    "compile_error",
    "runtime_error",
    "budget_exceeded",
    "warning",
    "empty_geometry",
    "blank_render",
    "viewer_error",
    "bridge_error",
]

_WARNING_CODE_RE = re.compile(r"\bwarning\s+(RP03\d\d)\b")
_SILHOUETTE_CAMERAS = ("35,25,fit", "0,0,fit", "0,90,fit")


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Outcome of running engine checks and headless rendering on one `.rp` candidate."""

    ok: bool
    status: VerificationStatus
    warnings: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()
    stats: dict[str, Any] | None = None
    contact_sheet_png: bytes | None = None
    foreground_pixels: int | None = None
    check_ok: bool = False
    stats_ok: bool = False
    render_ok: bool = False

    def __post_init__(self) -> None:
        if self.ok:
            object.__setattr__(self, "check_ok", True)
            object.__setattr__(self, "stats_ok", True)
            object.__setattr__(self, "render_ok", True)


class VerificationBackend(Protocol):
    """Protocol implemented by `BatchVerificationBackend` and offline test fakes."""

    def verify(
        self,
        source: str,
        *,
        base_dir: Path | None,
        seed: int,
        budget: ExecutionBudget,
        contact_sheet_size: int,
    ) -> VerificationResult: ...


def _split_diag_lines(stderr: str) -> list[str]:
    return [ln.strip() for ln in stderr.replace("\r\n", "\n").split("\n") if ln.strip()]


def _dedup_preserve_order(items: list[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _extract_warnings(stderr: str) -> list[str]:
    return [ln for ln in _split_diag_lines(stderr) if _WARNING_CODE_RE.search(ln)]


def _is_budget_error(stderr: str) -> bool:
    return "RP0206" in stderr or "RP0207" in stderr


def _check_non_empty_geometry(stats: dict[str, Any]) -> str | None:
    geom = stats.get("geometry")
    if not isinstance(geom, dict):
        return "stats output missing 'geometry' object"

    seg = geom.get("segment_count", 0)
    poly = geom.get("polygon_count", 0)
    gc = geom.get("gc_count", 0)
    surf = geom.get("surface_count", 0)
    prim_total = sum(
        v for v in (seg, poly, gc, surf) if isinstance(v, int) and not isinstance(v, bool)
    )
    if prim_total < 1:
        return "model produced 0 geometry primitives (no segments, polygons, GCs, or surfaces)"

    bbox = geom.get("bbox")
    if not isinstance(bbox, dict):
        return "model produced no finite bounding box (bbox is null)"

    height = geom.get("height")
    crown_width = geom.get("crown_width")
    if (
        not isinstance(height, (int, float))
        or isinstance(height, bool)
        or not math.isfinite(float(height))
    ):
        return "model geometry height is missing or non-finite"
    if (
        not isinstance(crown_width, (int, float))
        or isinstance(crown_width, bool)
        or not math.isfinite(float(crown_width))
    ):
        return "model geometry crown_width is missing or non-finite"

    if float(height) <= 0.0 and float(crown_width) <= 0.0:
        return "model has zero bounding-box extent (height <= 0 and crown_width <= 0)"
    return None


def _count_foreground_pixels(png_bytes: bytes) -> int:
    with Image.open(io.BytesIO(png_bytes)) as img:
        gray = img.convert("L") if img.mode != "L" else img
        arr = np.asarray(gray)
    return int(np.count_nonzero(arr > 0))


class BatchVerificationBackend:
    """Live `batch --json` verification via persistent `CliWorker` and `ViewerWorker`."""

    def __init__(self, cli: CliWorker, viewer: ViewerWorker) -> None:
        self._cli = cli
        self._viewer = viewer

    def verify(
        self,
        source: str,
        *,
        base_dir: Path | None,
        seed: int = 0,
        budget: ExecutionBudget = DEFAULT_BUDGET,
        contact_sheet_size: int = 768,
    ) -> VerificationResult:
        all_warnings: list[str] = []
        check_ok = False
        stats_ok = False
        render_ok = False
        stats: dict[str, Any] | None = None
        contact_sheet_png: bytes | None = None

        try:
            # 1. Static check (syntax, semantics, surface existence, RP0301/RP0307 warnings)
            check_resp = self._cli.check(source=source, base_dir=base_dir)
            all_warnings.extend(_extract_warnings(check_resp.stderr))
            if not check_resp.ok:
                diags = _dedup_preserve_order(
                    _split_diag_lines(check_resp.stderr) or ["rubberplant check failed"]
                )
                return VerificationResult(
                    ok=False,
                    status="compile_error",
                    warnings=_dedup_preserve_order(all_warnings),
                    diagnostics=diags,
                    check_ok=False,
                    stats_ok=False,
                    render_ok=False,
                )
            check_ok = True

            # 2. Bounded stats (derivation, turtle warnings RP0302..RP0306, geometry extent)
            stats_resp = self._cli.stats(
                source=source,
                base_dir=base_dir,
                args=["--seed", str(seed)],
                budget=budget,
            )
            all_warnings.extend(_extract_warnings(stats_resp.stderr))
            if not stats_resp.ok:
                diags = _dedup_preserve_order(
                    _split_diag_lines(stats_resp.stderr) or ["rubberplant stats failed"]
                )
                status: VerificationStatus = (
                    "budget_exceeded" if _is_budget_error(stats_resp.stderr) else "runtime_error"
                )
                return VerificationResult(
                    ok=False,
                    status=status,
                    warnings=_dedup_preserve_order(all_warnings),
                    diagnostics=diags,
                    check_ok=True,
                    stats_ok=False,
                    render_ok=False,
                )

            stats = stats_resp.json_stdout()
            empty_err = _check_non_empty_geometry(stats)
            stats_ok = empty_err is None
            dedup_warnings = _dedup_preserve_order(all_warnings)
            if dedup_warnings:
                return VerificationResult(
                    ok=False,
                    status="warning",
                    warnings=dedup_warnings,
                    diagnostics=dedup_warnings,
                    stats=stats,
                    check_ok=True,
                    stats_ok=stats_ok,
                    render_ok=False,
                )

            if empty_err is not None:
                return VerificationResult(
                    ok=False,
                    status="empty_geometry",
                    warnings=(),
                    diagnostics=(empty_err,),
                    stats=stats,
                    check_ok=True,
                    stats_ok=False,
                    render_ok=False,
                )

            # 3. Viewer load + 768x768 2x2 contact sheet
            load_resp, sheet_resp = self._viewer.load_and_contact_sheet(
                source=source,
                base_dir=base_dir,
                load_args=["--seed", str(seed)],
                budget=budget,
                inline_png=True,
                size=contact_sheet_size,
                stats=False,
            )
            load_warnings = _extract_warnings(load_resp.stderr)
            if not load_resp.ok:
                diags = _dedup_preserve_order(
                    _split_diag_lines(load_resp.stderr) or ["rubberplant-viewer load failed"]
                )
                load_status: VerificationStatus = (
                    "budget_exceeded" if _is_budget_error(load_resp.stderr) else "viewer_error"
                )
                return VerificationResult(
                    ok=False,
                    status=load_status,
                    warnings=_dedup_preserve_order(load_warnings),
                    diagnostics=diags,
                    stats=stats,
                    check_ok=True,
                    stats_ok=True,
                    render_ok=False,
                )
            if load_warnings:
                dedup_load_warnings = _dedup_preserve_order(load_warnings)
                return VerificationResult(
                    ok=False,
                    status="warning",
                    warnings=dedup_load_warnings,
                    diagnostics=dedup_load_warnings,
                    stats=stats,
                    check_ok=True,
                    stats_ok=True,
                    render_ok=False,
                )
            if sheet_resp is None or not sheet_resp.ok or not sheet_resp.png_bytes:
                err_lines = (
                    _split_diag_lines(sheet_resp.stderr)
                    if sheet_resp is not None and sheet_resp.stderr
                    else ["rubberplant-viewer contact-sheet failed"]
                )
                return VerificationResult(
                    ok=False,
                    status="viewer_error",
                    diagnostics=_dedup_preserve_order(err_lines),
                    stats=stats,
                    check_ok=True,
                    stats_ok=True,
                    render_ok=False,
                )

            contact_sheet_png = sheet_resp.png_bytes

            # 4. Non-background-pixel check via silhouette (immune to grid/labels/crosshair chrome)
            sil_size = max(128, contact_sheet_size // 2)
            fg_pixels = 0
            for cam in _SILHOUETTE_CAMERAS:
                sil_resp = self._viewer.silhouette(
                    inline_png=True,
                    size=sil_size,
                    camera=cam,
                )
                if not sil_resp.ok or not sil_resp.png_bytes:
                    err_lines = _split_diag_lines(sil_resp.stderr) or [
                        "rubberplant-viewer silhouette check failed"
                    ]
                    return VerificationResult(
                        ok=False,
                        status="viewer_error",
                        diagnostics=_dedup_preserve_order(err_lines),
                        stats=stats,
                        contact_sheet_png=contact_sheet_png,
                        check_ok=True,
                        stats_ok=True,
                        render_ok=False,
                    )
                try:
                    fg_pixels = _count_foreground_pixels(sil_resp.png_bytes)
                except (OSError, UnidentifiedImageError, ValueError) as exc:
                    return VerificationResult(
                        ok=False,
                        status="viewer_error",
                        diagnostics=(f"invalid silhouette PNG from viewer: {exc}",),
                        stats=stats,
                        contact_sheet_png=contact_sheet_png,
                        check_ok=True,
                        stats_ok=True,
                        render_ok=False,
                    )
                if fg_pixels > 0:
                    break

            if fg_pixels <= 0:
                return VerificationResult(
                    ok=False,
                    status="blank_render",
                    diagnostics=(
                        "rendered mesh produced 0 non-background foreground pixels "
                        "(e.g. non-GC zero-width !(0) F segments)",
                    ),
                    stats=stats,
                    contact_sheet_png=contact_sheet_png,
                    foreground_pixels=0,
                    check_ok=True,
                    stats_ok=True,
                    render_ok=False,
                )

            render_ok = True
            return VerificationResult(
                ok=True,
                status="ok",
                warnings=(),
                diagnostics=(),
                stats=stats,
                contact_sheet_png=contact_sheet_png,
                foreground_pixels=fg_pixels,
                check_ok=True,
                stats_ok=True,
                render_ok=True,
            )
        except BridgeError as exc:
            return VerificationResult(
                ok=False,
                status="bridge_error",
                warnings=_dedup_preserve_order(all_warnings),
                diagnostics=(str(exc),),
                stats=stats,
                contact_sheet_png=contact_sheet_png,
                check_ok=check_ok,
                stats_ok=stats_ok,
                render_ok=render_ok,
            )


__all__ = [
    "BatchVerificationBackend",
    "VerificationBackend",
    "VerificationResult",
    "VerificationStatus",
]
