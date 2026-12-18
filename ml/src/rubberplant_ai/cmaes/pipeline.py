"""End-to-end Image -> L-System fitting pipeline, visual strips, and evaluation harness."""

from __future__ import annotations

import hashlib
import html
import io
import json
import math
import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from ..agent import AgentConfig, BatchVerificationBackend, sanitize_task_id
from ..bridge import (
    BridgeError,
    CliWorker,
    ViewerWorker,
    ViewerWorkerPool,
    WorkerTimeoutError,
    find_repo_root,
)
from ..clients import ClientError, ModelClient
from ..corpus.let_params import has_weight_keyword, rewrite_let_values
from ..corpus.schema import CorpusManifest, FamilyEntry, SplitName, load_manifest
from .binarize import BinarizeConfig, ImageSource, binarize_image, load_pil_image
from .engine import (
    CmaesConfig,
    CmaesFitResult,
    MultiSeedValidationResult,
    UnseenViewsResult,
    evaluate_unseen_views,
    fit_family,
    validate_stochastic_seeds,
)
from .loss import (
    CANVAS_SIZE,
    PreparedTarget,
    decode_silhouette_png,
)
from .params import ParamRecoveryReport, ParamSpace, compute_param_recovery
from .selector import (
    AdaptedFamilyResult,
    FamilyProposal,
    VlmSelectionResult,
    adapt_family_for_cmaes,
    select_families,
)
from .targets import (
    load_cmaes_targets_file,
    sample_synthetic_params,
    validate_cmaes_targets,
)

EvalRegime = Literal["A", "B", "C", "real"]

_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp"})


@dataclass(frozen=True, slots=True)
class FitPipelineResult:
    """Complete result of fitting a target image via VLM/oracle + CMA-ES."""

    target_label: str
    mode: Literal["oracle", "vlm", "vlm_adapt", "oracle_adapt"]
    selected_family_id: str
    winning_fit: CmaesFitResult
    candidate_fits: tuple[CmaesFitResult, ...]
    vlm_selection: VlmSelectionResult | None = None
    adapted: AdaptedFamilyResult | None = None
    multi_seed: MultiSeedValidationResult | None = None
    fitted_rp_path: str | None = None
    comparison_png_path: str | None = None
    elapsed_s: float = 0.0

    def to_dict(self, *, include_source: bool = False) -> dict[str, Any]:
        return {
            "target_label": self.target_label,
            "mode": self.mode,
            "selected_family_id": self.selected_family_id,
            "winning_fit": self.winning_fit.to_dict(include_source=include_source),
            "candidate_fits": [
                {
                    "family_id": f.family_id,
                    "best_loss": f.best_loss,
                    "canonical_iou": f.best_breakdown.canonical_iou,
                    "dt": f.best_breakdown.dt,
                    "initial_loss": f.initial_breakdown.total,
                    "initial_iou": f.initial_breakdown.canonical_iou,
                    "best_azimuth_deg": f.best_azimuth_deg,
                    "elapsed_s": round(f.elapsed_s, 3),
                }
                for f in self.candidate_fits
            ],
            "vlm_selection": self.vlm_selection.to_dict() if self.vlm_selection else None,
            "adapted": self.adapted.to_dict() if self.adapted else None,
            "multi_seed": self.multi_seed.to_dict() if self.multi_seed else None,
            "fitted_rp_path": self.fitted_rp_path,
            "comparison_png_path": self.comparison_png_path,
            "elapsed_s": round(self.elapsed_s, 3),
        }


@dataclass(frozen=True, slots=True)
class EvalItemResult:
    """Evaluation outcome for one synthetic or real target in `cmaes-eval`."""

    item_id: str
    regime: EvalRegime
    gt_family_id: str | None
    gt_category: str | None
    gt_split: str | None
    selected_family_id: str
    vlm_top1_hit: bool | None
    vlm_topk_hit: bool | None
    initial_loss: float
    initial_iou: float
    best_loss: float
    canonical_iou: float
    dt: float
    ms_iou: float
    prop: float
    gt_azimuth_deg: float | None
    fitted_azimuth_deg: float
    unseen_views: UnseenViewsResult | None = None
    param_recovery: ParamRecoveryReport | None = None
    multi_seed: MultiSeedValidationResult | None = None
    vlm_estimated_usd: float | None = None
    comparison_png_rel: str | None = None
    fitted_rp_rel: str | None = None
    elapsed_s: float = 0.0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "regime": self.regime,
            "gt_family_id": self.gt_family_id,
            "gt_category": self.gt_category,
            "gt_split": self.gt_split,
            "selected_family_id": self.selected_family_id,
            "vlm_top1_hit": self.vlm_top1_hit,
            "vlm_topk_hit": self.vlm_topk_hit,
            "initial_loss": self.initial_loss,
            "initial_iou": self.initial_iou,
            "best_loss": self.best_loss,
            "canonical_iou": self.canonical_iou,
            "dt": self.dt,
            "ms_iou": self.ms_iou,
            "prop": self.prop,
            "gt_azimuth_deg": self.gt_azimuth_deg,
            "fitted_azimuth_deg": self.fitted_azimuth_deg,
            "unseen_views": self.unseen_views.to_dict() if self.unseen_views else None,
            "param_recovery": self.param_recovery.to_dict() if self.param_recovery else None,
            "multi_seed": self.multi_seed.to_dict() if self.multi_seed else None,
            "vlm_estimated_usd": self.vlm_estimated_usd,
            "comparison_png_rel": self.comparison_png_rel,
            "fitted_rp_rel": self.fitted_rp_rel,
            "elapsed_s": round(self.elapsed_s, 3),
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class CmaesEvalReport:
    """Aggregate report written by `run_cmaes_eval`."""

    run_dir: str
    regime: EvalRegime
    split: str | None
    items: tuple[EvalItemResult, ...]
    summary: dict[str, Any]
    gallery_html: str | None = None
    elapsed_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_dir": self.run_dir,
            "regime": self.regime,
            "split": self.split,
            "summary": self.summary,
            "gallery_html": self.gallery_html,
            "elapsed_s": round(self.elapsed_s, 3),
        }


def _target_to_png_bytes(source: ImageSource) -> bytes:
    img = load_pil_image(source)
    buf = io.BytesIO()
    img.convert("RGBA").save(buf, format="PNG")
    return buf.getvalue()


def _letterbox_rgb_tile(im: Image.Image, size: int) -> Image.Image:
    """Composite alpha onto white and letterbox-resize `im` into a square RGB tile."""
    if im.mode in {"RGBA", "LA", "PA", "RGBa", "La"} or "transparency" in im.info:
        rgba = im.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        rgb = Image.alpha_composite(bg, rgba).convert("RGB")
    else:
        rgb = im.convert("RGB")
    w, h = rgb.size
    if w == size and h == size:
        return rgb
    scale = float(size) / float(max(1, w, h))
    nw = max(1, min(size, int(round(w * scale))))
    nh = max(1, min(size, int(round(h * scale))))
    resized = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
    if nw == size and nh == size:
        return resized
    tile = Image.new("RGB", (size, size), (255, 255, 255))
    tile.paste(resized, ((size - nw) // 2, (size - nh) // 2))
    return tile


def _mask_to_rgb_tile(mask_f32: np.ndarray, size: int = CANVAS_SIZE) -> Image.Image:
    u8 = (mask_f32 > 0.5).astype(np.uint8) * 255
    img = Image.fromarray(u8, mode="L").convert("RGB")
    if img.size != (size, size):
        img = img.resize((size, size), Image.Resampling.NEAREST)
    return img


def render_comparison_strip(
    *,
    target_input_png: bytes,
    canonical_target_mask: np.ndarray,
    fitted_source: str,
    fitted_azimuth_deg: float,
    fitted_elevation_deg: float,
    fitted_seed: int,
    base_dir: Path | None,
    pool: ViewerWorkerPool,
    config: CmaesConfig,
    caption: str = "",
    tile_size: int = CANVAS_SIZE,
) -> bytes:
    """Render 4-panel strip: Target Input | Canonical Target | Fitted Silhouette | 2x2 Sheet."""
    cam = f"{fitted_azimuth_deg % 360.0:.4f},{fitted_elevation_deg:.4f},fit"

    def _render_pair(worker: ViewerWorker) -> tuple[bytes | None, bytes | None]:
        def _load() -> bool:
            try:
                resp = worker.load(
                    source=fitted_source,
                    base_dir=base_dir,
                    args=["--seed", str(fitted_seed)],
                    budget=config.budget,
                    timeout_s=config.load_timeout_s,
                )
            except WorkerTimeoutError:
                return False
            return resp.ok

        if not _load():
            return None, None

        sil_bytes: bytes | None = None
        needs_reload = False
        try:
            sil_resp = worker.silhouette(
                inline_png=True,
                size=config.silhouette_size,
                camera=cam,
                stats=False,
                timeout_s=config.silhouette_timeout_s,
            )
            if sil_resp.ok:
                sil_bytes = sil_resp.png_bytes
        except WorkerTimeoutError:
            needs_reload = True

        sheet_bytes: bytes | None = None
        if not needs_reload or _load():
            try:
                sheet_resp = worker.contact_sheet(
                    inline_png=True,
                    size=tile_size * 2,
                    stats=False,
                )
                if sheet_resp.ok:
                    sheet_bytes = sheet_resp.png_bytes
            except WorkerTimeoutError:
                sheet_bytes = None
        return sil_bytes, sheet_bytes

    sil_bytes, sheet_bytes = pool.submit(_render_pair).result()

    with Image.open(io.BytesIO(target_input_png)) as im:
        target_tile = _letterbox_rgb_tile(im, tile_size)

    canon_tile = _mask_to_rgb_tile(canonical_target_mask, size=tile_size)

    if sil_bytes is not None:
        with Image.open(io.BytesIO(sil_bytes)) as im:
            fit_sil_tile = im.convert("RGB").resize(
                (tile_size, tile_size), Image.Resampling.NEAREST
            )
    else:
        fit_sil_tile = Image.new("RGB", (tile_size, tile_size), (60, 20, 20))

    if sheet_bytes is not None:
        with Image.open(io.BytesIO(sheet_bytes)) as im:
            sheet_tile = im.convert("RGB").resize((tile_size, tile_size), Image.Resampling.LANCZOS)
    else:
        sheet_tile = Image.new("RGB", (tile_size, tile_size), (40, 40, 46))

    pad = 10
    header_h = 34 if caption else 10
    label_h = 22
    tiles = [
        ("Target Input", target_tile),
        ("Canonical Target", canon_tile),
        ("Fitted Silhouette", fit_sil_tile),
        ("Fitted 2x2 Shaded", sheet_tile),
    ]
    canvas_w = pad + len(tiles) * (tile_size + pad)
    canvas_h = header_h + label_h + tile_size + pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (24, 28, 34))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    if caption:
        draw.text((pad, 10), caption, fill=(235, 240, 248), font=font)

    for idx, (label, tile) in enumerate(tiles):
        x = pad + idx * (tile_size + pad)
        draw.text((x + 4, header_h + 3), label, fill=(200, 210, 224), font=font)
        canvas.paste(tile, (x, header_h + label_h))

    out_buf = io.BytesIO()
    canvas.save(out_buf, format="PNG")
    return out_buf.getvalue()


def fit_image(
    *,
    target_image: ImageSource,
    manifest: CorpusManifest,
    corpus_dir: Path,
    target_label: str = "target",
    family_id: str | None = None,
    client: ModelClient | None = None,
    top_k: int = 1,
    adapt: bool = False,
    adapt_instruction_hint: str | None = None,
    thumbnail_sheets: Sequence[bytes | Path] = (),
    binarize_config: BinarizeConfig | None = None,
    raw_mask: bool = False,
    optimize_azimuth: bool = False,
    azimuth_deg: float | None = None,
    elevation_deg: float | None = None,
    cmaes_config: CmaesConfig | None = None,
    agent_config: AgentConfig | None = None,
    engine_seed_override: int | None = None,
    thinking_level: str | None = None,
    validate_stochastic: bool = True,
    family_source_overrides: Mapping[str, Path] | None = None,
    family_seed_overrides: Mapping[str, int] | None = None,
    out_dir: Path | None = None,
    pool: ViewerWorkerPool | None = None,
    cli_binary: str | Path | Sequence[str] | None = None,
    viewer_binary: str | Path | Sequence[str] | None = None,
    repo_root: Path | None = None,
) -> FitPipelineResult:
    """Fit a target plant image/silhouette to the best `.rp` grammar via VLM/oracle + CMA-ES."""
    if family_id is None and client is None:
        raise ValueError("either family_id (oracle mode) or client (VLM selector) must be provided")
    if adapt and client is None:
        raise ValueError("adapt=True requires a ModelClient")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError(f"top_k must be >= 1, got {top_k!r}")
    if azimuth_deg is not None and not math.isfinite(float(azimuth_deg)):
        raise ValueError(f"azimuth_deg must be finite, got {azimuth_deg!r}")
    if elevation_deg is not None and (
        not math.isfinite(float(elevation_deg)) or not (-90.0 <= float(elevation_deg) <= 90.0)
    ):
        raise ValueError(f"elevation_deg must be in [-90, 90], got {elevation_deg!r}")

    cfg = CmaesConfig() if cmaes_config is None else cmaes_config
    t0 = time.monotonic()

    target_png = _target_to_png_bytes(target_image)
    if raw_mask:
        if isinstance(target_image, np.ndarray):
            target_mask = target_image
        else:
            target_mask = decode_silhouette_png(target_png)
    else:
        target_mask = binarize_image(target_image, binarize_config)
    prepared = PreparedTarget.from_mask(target_mask, size=cfg.silhouette_size)

    by_id = {f.family_id: f for f in manifest.families}
    vlm_selection: VlmSelectionResult | None = None
    proposals: list[FamilyProposal] = []

    if family_id is not None:
        if family_id not in by_id:
            raise KeyError(f"unknown family_id {family_id!r} in corpus manifest")
        proposals.append(
            FamilyProposal(
                family_id=family_id,
                confidence=1.0,
                rationale="oracle",
                azimuth_hint_deg=0.0 if azimuth_deg is None else float(azimuth_deg),
                elevation_hint_deg=0.0 if elevation_deg is None else float(elevation_deg),
                warm_start={},
            )
        )
        mode: Literal["oracle", "vlm", "vlm_adapt", "oracle_adapt"] = (
            "oracle_adapt" if adapt else "oracle"
        )
    else:
        assert client is not None
        vlm_selection = select_families(
            client,
            target_png,
            manifest,
            top_k=top_k,
            thumbnail_sheets=thumbnail_sheets,
            thinking_level=thinking_level,
        )
        proposals.extend(vlm_selection.candidates)
        mode = "vlm_adapt" if adapt else "vlm"

    owns_pool = pool is None
    active_pool = (
        ViewerWorkerPool(
            max_workers=cfg.workers,
            binary=viewer_binary,
            default_budget=cfg.budget,
            silhouette_timeout_s=cfg.silhouette_timeout_s,
            timeout_s=cfg.load_timeout_s,
            repo_root=repo_root,
        )
        if owns_pool
        else pool
    )
    assert active_pool is not None

    adapted_result: AdaptedFamilyResult | None = None
    candidate_fits: list[CmaesFitResult] = []
    winning_stochastic = False
    winning_base_dir: Path | None = corpus_dir / "archetypes"

    try:
        if adapt:
            assert client is not None
            top_prop = proposals[0]
            starter_fam = by_id[top_prop.family_id]
            starter_path = (
                family_source_overrides[starter_fam.family_id].resolve()
                if family_source_overrides and starter_fam.family_id in family_source_overrides
                else (corpus_dir / starter_fam.path).resolve()
            )
            starter_src = starter_path.read_text(encoding="utf-8")
            eff_agent_cfg = (
                agent_config
                if agent_config is not None
                else AgentConfig(thinking_level=thinking_level)
            )
            with CliWorker(cli_binary, repo_root=repo_root) as cli_w:
                def _run_adapt(vw: ViewerWorker) -> AdaptedFamilyResult:
                    verifier = BatchVerificationBackend(cli_w, vw)
                    return adapt_family_for_cmaes(
                        client=client,
                        starter_family=starter_fam,
                        starter_source=starter_src,
                        target_image_png=target_png,
                        verifier=verifier,
                        instruction_hint=adapt_instruction_hint,
                        agent_config=eff_agent_cfg,
                        base_dir=starter_path.parent,
                        artifacts_dir=(out_dir / "adapt_artifacts") if out_dir else None,
                        repo_root=repo_root,
                    )

                adapted_result = active_pool.submit(_run_adapt).result()

            eff_az = (
                float(azimuth_deg)
                if azimuth_deg is not None
                else top_prop.azimuth_hint_deg
            )
            eff_el = (
                float(elevation_deg)
                if elevation_deg is not None
                else top_prop.elevation_hint_deg
            )
            space = ParamSpace.from_mapping(
                adapted_result.tunable_params,
                optimize_azimuth=optimize_azimuth,
                fixed_azimuth_deg=eff_az,
                elevation_deg=eff_el,
            )
            fam_cfg = CmaesConfig(
                sigma0=cfg.sigma0,
                generations=cfg.generations,
                popsize=cfg.popsize,
                cma_seed=cfg.cma_seed,
                engine_seed=(
                    engine_seed_override
                    if engine_seed_override is not None
                    else (
                        family_seed_overrides[starter_fam.family_id]
                        if family_seed_overrides and starter_fam.family_id in family_seed_overrides
                        else starter_fam.default_seed
                    )
                ),
                silhouette_size=cfg.silhouette_size,
                workers=cfg.workers,
                budget=cfg.budget,
                loss_weights=cfg.loss_weights,
                min_fg_pixels=cfg.min_fg_pixels,
                load_timeout_s=cfg.load_timeout_s,
                silhouette_timeout_s=cfg.silhouette_timeout_s,
                validation_seeds=cfg.validation_seeds,
            )
            fit_res = fit_family(
                family_id=adapted_result.family_id,
                base_source=adapted_result.source,
                space=space,
                target=prepared,
                base_dir=starter_path.parent,
                init_azimuth_deg=eff_az,
                config=fam_cfg,
                pool=active_pool,
            )
            candidate_fits.append(fit_res)
            winning_stochastic = has_weight_keyword(adapted_result.source)
            winning_base_dir = starter_path.parent
        else:
            for prop in proposals:
                fam = by_id[prop.family_id]
                rp_path = (
                    family_source_overrides[fam.family_id].resolve()
                    if family_source_overrides and fam.family_id in family_source_overrides
                    else (corpus_dir / fam.path).resolve()
                )
                base_src = rp_path.read_text(encoding="utf-8")
                eff_az = (
                    float(azimuth_deg)
                    if azimuth_deg is not None
                    else prop.azimuth_hint_deg
                )
                eff_el = (
                    float(elevation_deg)
                    if elevation_deg is not None
                    else prop.elevation_hint_deg
                )
                space = ParamSpace.from_family(
                    fam,
                    optimize_azimuth=optimize_azimuth,
                    fixed_azimuth_deg=eff_az,
                    elevation_deg=eff_el,
                )
                fam_cfg = CmaesConfig(
                    sigma0=cfg.sigma0,
                    generations=cfg.generations,
                    popsize=cfg.popsize,
                    cma_seed=cfg.cma_seed,
                    engine_seed=(
                        engine_seed_override
                        if engine_seed_override is not None
                        else (
                            family_seed_overrides[fam.family_id]
                            if family_seed_overrides and fam.family_id in family_seed_overrides
                            else fam.default_seed
                        )
                    ),
                    silhouette_size=cfg.silhouette_size,
                    workers=cfg.workers,
                    budget=cfg.budget,
                    loss_weights=cfg.loss_weights,
                    min_fg_pixels=cfg.min_fg_pixels,
                    load_timeout_s=cfg.load_timeout_s,
                    silhouette_timeout_s=cfg.silhouette_timeout_s,
                    validation_seeds=cfg.validation_seeds,
                )
                fit_res = fit_family(
                    family_id=fam.family_id,
                    base_source=base_src,
                    space=space,
                    target=prepared,
                    base_dir=rp_path.parent,
                    warm_start=prop.warm_start or None,
                    init_azimuth_deg=eff_az,
                    config=fam_cfg,
                    pool=active_pool,
                )
                candidate_fits.append(fit_res)

        valid_fits = [r for r in candidate_fits if not r.best_breakdown.is_penalty]
        if not valid_fits:
            reasons = ", ".join(
                f"{r.family_id}:{r.best_breakdown.penalty_reason or 'penalty'}"
                for r in candidate_fits
            )
            raise RuntimeError(
                f"all {len(candidate_fits)} candidate family fit(s) produced only "
                f"death-penalty evaluations ({reasons})"
            )
        best_fit = min(valid_fits, key=lambda r: r.best_loss)
        if not adapt:
            win_fam = by_id[best_fit.family_id]
            winning_stochastic = win_fam.stochastic
            win_rp_path = (
                family_source_overrides[win_fam.family_id].resolve()
                if family_source_overrides and win_fam.family_id in family_source_overrides
                else (corpus_dir / win_fam.path).resolve()
            )
            winning_base_dir = win_rp_path.parent

        multi_seed: MultiSeedValidationResult | None = None
        if validate_stochastic and winning_stochastic:
            multi_seed = validate_stochastic_seeds(
                source=best_fit.best_source,
                target=prepared,
                azimuth_deg=best_fit.best_azimuth_deg,
                elevation_deg=best_fit.elevation_deg,
                base_dir=winning_base_dir,
                seeds=cfg.validation_seeds,
                config=cfg,
                pool=active_pool,
            )

        fitted_rp_path: str | None = None
        comparison_png_path: str | None = None
        if out_dir is not None:
            out_dir.mkdir(parents=True, exist_ok=True)
            rp_out = out_dir / "fitted.rp"
            rp_text = best_fit.best_source.replace("\r\n", "\n").replace("\r", "\n")
            if not rp_text.endswith("\n"):
                rp_text += "\n"
            rp_out.write_text(rp_text, encoding="utf-8", newline="\n")
            fitted_rp_path = str(rp_out)

            caption = (
                f"{target_label} -> {best_fit.family_id} | "
                f"loss={best_fit.best_loss:.4f} IoU={best_fit.best_breakdown.canonical_iou:.3f} "
                f"DT={best_fit.best_breakdown.dt:.4f} az={best_fit.best_azimuth_deg:.1f}deg"
            )
            strip_bytes = render_comparison_strip(
                target_input_png=target_png,
                canonical_target_mask=prepared.canonical_mask,
                fitted_source=best_fit.best_source,
                fitted_azimuth_deg=best_fit.best_azimuth_deg,
                fitted_elevation_deg=best_fit.elevation_deg,
                fitted_seed=best_fit.engine_seed,
                base_dir=winning_base_dir,
                pool=active_pool,
                config=cfg,
                caption=caption,
            )
            strip_out = out_dir / "comparison.png"
            strip_out.write_bytes(strip_bytes)
            comparison_png_path = str(strip_out)

        elapsed_s = time.monotonic() - t0
        result = FitPipelineResult(
            target_label=target_label,
            mode=mode,
            selected_family_id=best_fit.family_id,
            winning_fit=best_fit,
            candidate_fits=tuple(candidate_fits),
            vlm_selection=vlm_selection,
            adapted=adapted_result,
            multi_seed=multi_seed,
            fitted_rp_path=fitted_rp_path,
            comparison_png_path=comparison_png_path,
            elapsed_s=elapsed_s,
        )
        if out_dir is not None:
            (out_dir / "fit_result.json").write_text(
                json.dumps(result.to_dict(), indent=2) + "\n",
                encoding="utf-8",
                newline="\n",
            )
        return result
    finally:
        if owns_pool:
            active_pool.close()


def _generate_eval_gallery(
    run_dir: Path,
    items: Sequence[EvalItemResult],
    summary: dict[str, Any],
) -> Path:
    rows: list[str] = []
    for it in items:
        img_html = (
            f'<img src="{html.escape(it.comparison_png_rel)}" alt="{html.escape(it.item_id)}" '
            'style="max-width:100%;border-radius:6px;display:block;">'
            if it.comparison_png_rel
            else "<em>No comparison strip</em>"
        )
        unseen_str = (
            f"{it.unseen_views.mean_canonical_iou:.3f} (DT {it.unseen_views.mean_dt:.4f})"
            if it.unseen_views is not None
            else "n/a"
        )
        vlm_str = (
            f"top1={it.vlm_top1_hit}, topk={it.vlm_topk_hit}"
            if it.vlm_top1_hit is not None
            else "oracle"
        )
        rows.append(
            f"""
            <div class="card">
              <div class="hdr">
                <strong>{html.escape(it.item_id)}</strong>
                <span>gt={html.escape(str(it.gt_family_id or "real"))} &rarr;
                fit={html.escape(it.selected_family_id)} ({html.escape(vlm_str)})</span>
              </div>
              <div class="metrics">
                Loss: {it.initial_loss:.4f} &rarr; <b>{it.best_loss:.4f}</b> |
                Canonical IoU: {it.initial_iou:.3f} &rarr; <b>{it.canonical_iou:.3f}</b> |
                DT: <b>{it.dt:.4f}</b> |
                Unseen 3D IoU: <b>{unseen_str}</b> |
                az: {it.fitted_azimuth_deg:.1f}&deg; |
                {it.elapsed_s:.1f}s
              </div>
              {img_html}
            </div>
            """
        )

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>RubberPlant CMA-ES Eval — {html.escape(str(summary.get("regime", "")))}</title>
<style>
  body {{ font-family: system-ui, sans-serif; background: #14181f; color: #e6edf3; margin: 24px; }}
  h1 {{ margin-top: 0; }}
  pre {{ background: #1e2430; padding: 12px; border-radius: 8px; overflow-x: auto; }}
  .card {{
    background: #1c222d; border: 1px solid #303846;
    border-radius: 8px; padding: 14px; margin-bottom: 18px;
  }}
  .hdr {{ display: flex; justify-content: space-between; margin-bottom: 6px; }}
  .metrics {{ font-size: 0.92rem; color: #b8c4d4; margin-bottom: 10px; }}
</style>
</head>
<body>
  <h1>RubberPlant CMA-ES Evaluation ({html.escape(str(summary.get("regime", "")))})</h1>
  <pre>{html.escape(json.dumps(summary, indent=2))}</pre>
  {''.join(rows)}
</body>
</html>
"""
    out_path = run_dir / "gallery.html"
    out_path.write_text(doc, encoding="utf-8", newline="\n")
    return out_path


def _aggregate_eval_summary(
    *,
    regime: EvalRegime,
    split: str | None,
    items: Sequence[EvalItemResult],
    config: CmaesConfig,
) -> dict[str, Any]:
    valid = [it for it in items if it.error is None]
    n = len(valid)

    def _avg(vals: Sequence[float]) -> float | None:
        return round(sum(vals) / len(vals), 4) if vals else None

    unseen_ious = [
        it.unseen_views.mean_canonical_iou for it in valid if it.unseen_views is not None
    ]
    unseen_dts = [it.unseen_views.mean_dt for it in valid if it.unseen_views is not None]
    cont_maes = [
        it.param_recovery.continuous_unit_mae
        for it in valid
        if it.param_recovery is not None and it.param_recovery.continuous_unit_mae is not None
    ]
    disc_exact = [
        it.param_recovery.discrete_exact_rate
        for it in valid
        if it.param_recovery is not None and it.param_recovery.discrete_exact_rate is not None
    ]
    az_errs = [
        it.param_recovery.azimuth_error_deg
        for it in valid
        if it.param_recovery is not None and it.param_recovery.azimuth_error_deg is not None
    ]
    top1_hits = [it.vlm_top1_hit for it in valid if it.vlm_top1_hit is not None]
    topk_hits = [it.vlm_topk_hit for it in valid if it.vlm_topk_hit is not None]
    vlm_costs = [it.vlm_estimated_usd for it in valid if it.vlm_estimated_usd is not None]

    return {
        "regime": regime,
        "split": split,
        "item_count": len(items),
        "succeeded": n,
        "failed": len(items) - n,
        "loss_weights": config.loss_weights.to_dict(),
        "generations": config.generations,
        "sigma0": config.sigma0,
        "cma_seed": config.cma_seed,
        "mean_initial_loss": _avg([it.initial_loss for it in valid]),
        "mean_best_loss": _avg([it.best_loss for it in valid]),
        "mean_initial_iou": _avg([it.initial_iou for it in valid]),
        "mean_canonical_iou": _avg([it.canonical_iou for it in valid]),
        "mean_dt": _avg([it.dt for it in valid]),
        "mean_unseen_3d_iou": _avg(unseen_ious),
        "mean_unseen_3d_dt": _avg(unseen_dts),
        "mean_continuous_param_unit_mae": _avg(cont_maes),
        "mean_discrete_count_exact_rate": _avg(disc_exact),
        "mean_azimuth_error_deg": _avg(az_errs),
        "vlm_top1_accuracy": (
            round(sum(1 for h in top1_hits if h) / len(top1_hits), 4) if top1_hits else None
        ),
        "vlm_topk_accuracy": (
            round(sum(1 for h in topk_hits if h) / len(topk_hits), 4) if topk_hits else None
        ),
        "total_vlm_usd": round(sum(vlm_costs), 6) if vlm_costs else None,
        "mean_elapsed_s": _avg([it.elapsed_s for it in valid]),
    }


def run_cmaes_eval(
    *,
    regime: EvalRegime,
    run_dir: Path,
    manifest_path: Path | None = None,
    corpus_dir: Path | None = None,
    split: SplitName | None = None,
    family_ids: Sequence[str] | None = None,
    targets_per_family: int = 1,
    targets_file: Path | None = None,
    real_dir: Path | None = None,
    client: ModelClient | None = None,
    top_k: int = 3,
    adapt: bool = False,
    thumbnail_sheets: Sequence[bytes | Path] = (),
    binarize_config: BinarizeConfig | None = None,
    cmaes_config: CmaesConfig | None = None,
    eval_seed: int | None = None,
    eval_unseen_views_flag: bool = True,
    validate_stochastic: bool = True,
    thinking_level: str | None = None,
    on_item_done: Callable[[int, int, EvalItemResult], None] | None = None,
    pool: ViewerWorkerPool | None = None,
    cli_binary: str | Path | Sequence[str] | None = None,
    viewer_binary: str | Path | Sequence[str] | None = None,
    repo_root: Path | None = None,
) -> CmaesEvalReport:
    """Run Stage 4C evaluation ladder (Regimes A, B, C on val/test, frozen targets, or real)."""
    if regime == "C" and client is None:
        raise ValueError("Regime C requires a ModelClient")
    if targets_file is not None and regime == "real":
        raise ValueError("--targets-file cannot be combined with regime='real'")
    if targets_file is not None and targets_per_family != 1:
        raise ValueError(
            f"--targets-file requires targets_per_family=1, got {targets_per_family}"
        )
    if regime == "real":
        if real_dir is None or not Path(real_dir).is_dir():
            raise ValueError("regime='real' requires an existing --real-dir directory")
        if client is None and (not family_ids or len(family_ids) != 1):
            raise ValueError(
                "regime='real' requires either a ModelClient or a single oracle --family"
            )
        if adapt and client is None:
            raise ValueError("adapt=True requires a ModelClient")
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError(f"top_k must be >= 1, got {top_k!r}")
    if isinstance(targets_per_family, bool) or not isinstance(targets_per_family, int):
        raise ValueError(
            f"targets_per_family must be an int, got {type(targets_per_family).__name__}"
        )
    if targets_per_family < 1:
        raise ValueError(f"targets_per_family must be >= 1, got {targets_per_family}")

    root = find_repo_root() if repo_root is None else Path(repo_root).resolve()
    eff_manifest = (root / "corpus" / "manifest.json") if manifest_path is None else manifest_path
    eff_corpus = eff_manifest.resolve().parent if corpus_dir is None else corpus_dir.resolve()
    manifest = load_manifest(eff_manifest)
    cfg = CmaesConfig() if cmaes_config is None else cmaes_config

    by_id = {f.family_id: f for f in manifest.families}
    if family_ids:
        unknown = [fid for fid in family_ids if fid not in by_id]
        if unknown:
            raise ValueError(f"unknown family_id(s) in --family: {', '.join(unknown)}")

    # Load and validate frozen targets file BEFORE creating output directories or workers.
    targets_file_label: str | None = None
    targets_sha256: str | None = None
    effective_eval_seed = 1337 if eval_seed is None else eval_seed
    resolved_split: SplitName = "val" if split is None else split
    frozen_work_items: list[
        tuple[str, FamilyEntry, Path, str, int, dict[str, float], float]
    ] | None = None
    source_overrides: dict[str, Path] | None = None

    if targets_file is not None:
        resolved_tf = Path(targets_file).resolve()
        target_set, targets_sha256 = load_cmaes_targets_file(resolved_tf)
        if split is not None and split != target_set.split:
            raise ValueError(
                f"split={split!r} disagrees with targets file split={target_set.split!r}"
            )
        if eval_seed is not None and eval_seed != target_set.eval_seed:
            raise ValueError(
                f"eval_seed={eval_seed!r} disagrees with targets file "
                f"eval_seed={target_set.eval_seed!r}"
            )
        resolved_all = validate_cmaes_targets(target_set, manifest=manifest, repo_root=root)
        source_overrides = {rt.family.family_id: rt.starter_abs_path for rt in resolved_all}
        if family_ids:
            available_fids = {rt.family.family_id for rt in resolved_all}
            missing_in_targets = [fid for fid in family_ids if fid not in available_fids]
            if missing_in_targets:
                raise ValueError(
                    f"family_id(s) not present in {resolved_tf.name}: "
                    f"{', '.join(missing_in_targets)}"
                )
            wanted_ids = set(family_ids)
            filtered = [rt for rt in resolved_all if rt.family.family_id in wanted_ids]
        else:
            filtered = resolved_all
        frozen_work_items = [
            (
                rt.target.item_id,
                rt.family,
                rt.starter_abs_path,
                rt.base_source,
                rt.target.engine_seed,
                dict(rt.target.gt_params),
                0.0 if regime == "A" else rt.target.gt_azimuth_deg,
            )
            for rt in filtered
        ]
        targets_file_label = (
            resolved_tf.relative_to(root).as_posix()
            if resolved_tf.is_relative_to(root)
            else str(resolved_tf)
        )
        effective_eval_seed = target_set.eval_seed
        effective_split: str | None = None if family_ids else target_set.split
    else:
        effective_split = None if (regime == "real" or family_ids) else resolved_split

    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    items_dir = run_dir / "items"
    items_dir.mkdir(parents=True, exist_ok=True)
    results_jsonl = run_dir / "results.jsonl"
    results_jsonl.write_text("", encoding="utf-8", newline="\n")

    def _record_item(idx: int, total: int, item_res: EvalItemResult) -> None:
        results.append(item_res)
        with results_jsonl.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(item_res.to_dict()) + "\n")
        if on_item_done is not None:
            on_item_done(idx, total, item_res)

    def _total_fit_usd(fit_res: FitPipelineResult) -> float | None:
        parts: list[float] = []
        if fit_res.vlm_selection and fit_res.vlm_selection.estimated_usd is not None:
            parts.append(fit_res.vlm_selection.estimated_usd)
        if fit_res.adapted and fit_res.adapted.agent_result.estimated_usd is not None:
            parts.append(fit_res.adapted.agent_result.estimated_usd)
        return round(sum(parts), 6) if parts else None

    effective_adapt = bool(adapt) if regime == "real" else False

    t0 = time.monotonic()
    results: list[EvalItemResult] = []
    rng = random.Random(effective_eval_seed)

    owns_pool = pool is None
    active_pool = (
        ViewerWorkerPool(
            max_workers=cfg.workers,
            binary=viewer_binary,
            default_budget=cfg.budget,
            silhouette_timeout_s=cfg.silhouette_timeout_s,
            timeout_s=cfg.load_timeout_s,
            repo_root=root,
        )
        if owns_pool
        else pool
    )
    assert active_pool is not None

    try:
        if regime == "real":
            assert real_dir is not None
            image_paths = sorted(
                p
                for p in Path(real_dir).iterdir()
                if p.is_file() and p.suffix.lower() in _IMAGE_EXTENSIONS
            )
            if not image_paths:
                raise ValueError(f"no images found in {real_dir}")
            oracle_fid = family_ids[0] if (family_ids and (client is None or adapt)) else None
            total_n = len(image_paths)
            seen_ids: set[str] = set()
            for idx, img_path in enumerate(image_paths, start=1):
                base_id = sanitize_task_id(img_path.stem)
                item_id = base_id
                if item_id in seen_ids:
                    ext_tag = img_path.suffix.lstrip(".").lower() or str(idx)
                    item_id = sanitize_task_id(f"{base_id}_{ext_tag}")
                    suffix_n = 2
                    while item_id in seen_ids:
                        item_id = sanitize_task_id(f"{base_id}_{suffix_n}")
                        suffix_n += 1
                seen_ids.add(item_id)
                item_out = items_dir / item_id
                item_t0 = time.monotonic()
                try:
                    fit_res = fit_image(
                        target_image=img_path,
                        manifest=manifest,
                        corpus_dir=eff_corpus,
                        target_label=item_id,
                        family_id=oracle_fid,
                        client=client,
                        top_k=top_k,
                        adapt=effective_adapt,
                        thumbnail_sheets=thumbnail_sheets,
                        binarize_config=binarize_config,
                        optimize_azimuth=True,
                        cmaes_config=cfg,
                        thinking_level=thinking_level,
                        validate_stochastic=validate_stochastic,
                        out_dir=item_out,
                        pool=active_pool,
                        cli_binary=cli_binary,
                        viewer_binary=viewer_binary,
                        repo_root=root,
                    )
                    wf = fit_res.winning_fit
                    item_res = EvalItemResult(
                        item_id=item_id,
                        regime="real",
                        gt_family_id=None,
                        gt_category=None,
                        gt_split=None,
                        selected_family_id=fit_res.selected_family_id,
                        vlm_top1_hit=None,
                        vlm_topk_hit=None,
                        initial_loss=wf.initial_breakdown.total,
                        initial_iou=wf.initial_breakdown.canonical_iou,
                        best_loss=wf.best_loss,
                        canonical_iou=wf.best_breakdown.canonical_iou,
                        dt=wf.best_breakdown.dt,
                        ms_iou=wf.best_breakdown.ms_iou,
                        prop=wf.best_breakdown.prop,
                        gt_azimuth_deg=None,
                        fitted_azimuth_deg=wf.best_azimuth_deg,
                        multi_seed=fit_res.multi_seed,
                        vlm_estimated_usd=_total_fit_usd(fit_res),
                        comparison_png_rel=(
                            str(Path(fit_res.comparison_png_path).relative_to(run_dir).as_posix())
                            if fit_res.comparison_png_path
                            else None
                        ),
                        fitted_rp_rel=(
                            str(Path(fit_res.fitted_rp_path).relative_to(run_dir).as_posix())
                            if fit_res.fitted_rp_path
                            else None
                        ),
                        elapsed_s=fit_res.elapsed_s,
                    )
                except (
                    BridgeError,
                    ClientError,
                    KeyError,
                    OSError,
                    RuntimeError,
                    ValueError,
                ) as exc:
                    item_res = EvalItemResult(
                        item_id=item_id,
                        regime="real",
                        gt_family_id=None,
                        gt_category=None,
                        gt_split=None,
                        selected_family_id="",
                        vlm_top1_hit=None,
                        vlm_topk_hit=None,
                        initial_loss=10.0,
                        initial_iou=0.0,
                        best_loss=10.0,
                        canonical_iou=0.0,
                        dt=1.0,
                        ms_iou=1.0,
                        prop=0.0,
                        gt_azimuth_deg=None,
                        fitted_azimuth_deg=0.0,
                        elapsed_s=time.monotonic() - item_t0,
                        error=str(exc),
                    )
                _record_item(idx, total_n, item_res)
        else:
            if frozen_work_items is not None:
                work_items = frozen_work_items
            else:
                wanted_ids = set(family_ids) if family_ids else None
                selected_families = [
                    f
                    for f in manifest.families
                    if (wanted_ids is not None and f.family_id in wanted_ids)
                    or (wanted_ids is None and f.split == resolved_split)
                ]
                if not selected_families:
                    raise ValueError(
                        f"no families matched split={resolved_split!r} / family_ids={family_ids!r}"
                    )

                work_items = []
                for fam in selected_families:
                    rp_path = (eff_corpus / fam.path).resolve()
                    base_src = rp_path.read_text(encoding="utf-8")
                    for t_idx in range(targets_per_family):
                        item_id = (
                            f"{fam.family_id}_t{t_idx}"
                            if targets_per_family > 1
                            else fam.family_id
                        )
                        gt_params = sample_synthetic_params(fam, rng)
                        gt_az = 0.0 if regime == "A" else round(rng.uniform(25.0, 335.0), 2)
                        work_items.append(
                            (
                                item_id,
                                fam,
                                rp_path,
                                base_src,
                                fam.default_seed,
                                gt_params,
                                gt_az,
                            )
                        )

            total_n = len(work_items)
            for idx, (
                item_id,
                fam,
                rp_path,
                base_src,
                engine_seed,
                gt_params,
                gt_az,
            ) in enumerate(work_items, start=1):
                item_out = items_dir / item_id
                gt_src = rewrite_let_values(base_src, gt_params)
                item_t0 = time.monotonic()

                # Render synthetic ground-truth target silhouette on one worker.
                gt_cam = f"{gt_az:.4f},0.0000,fit"
                try:
                    load_resp, sil_resp = active_pool.load_and_silhouette(
                        source=gt_src,
                        base_dir=rp_path.parent,
                        load_args=["--seed", str(engine_seed)],
                        budget=cfg.budget,
                        inline_png=True,
                        size=cfg.silhouette_size,
                        camera=gt_cam,
                        stats=False,
                        load_timeout_s=cfg.load_timeout_s,
                        render_timeout_s=cfg.silhouette_timeout_s,
                    ).result()
                except BridgeError as exc:
                    load_resp = None
                    sil_resp = None
                    gt_err = f"failed to render synthetic target: {exc}"
                else:
                    gt_err = (
                        f"failed to render synthetic target: {load_resp.stderr.strip()}"
                        if (
                            not load_resp.ok
                            or sil_resp is None
                            or not sil_resp.ok
                            or not sil_resp.png_bytes
                        )
                        else ""
                    )

                if gt_err:
                    item_res = EvalItemResult(
                        item_id=item_id,
                        regime=regime,
                        gt_family_id=fam.family_id,
                        gt_category=fam.category,
                        gt_split=fam.split,
                        selected_family_id="",
                        vlm_top1_hit=None,
                        vlm_topk_hit=None,
                        initial_loss=10.0,
                        initial_iou=0.0,
                        best_loss=10.0,
                        canonical_iou=0.0,
                        dt=1.0,
                        ms_iou=1.0,
                        prop=0.0,
                        gt_azimuth_deg=gt_az,
                        fitted_azimuth_deg=0.0,
                        elapsed_s=time.monotonic() - item_t0,
                        error=gt_err,
                    )
                    _record_item(idx, total_n, item_res)
                    continue

                assert sil_resp is not None and sil_resp.png_bytes is not None
                gt_png = sil_resp.png_bytes
                opt_az = regime in {"B", "C"}
                try:
                    fit_res = fit_image(
                        target_image=gt_png,
                        manifest=manifest,
                        corpus_dir=eff_corpus,
                        target_label=item_id,
                        family_id=fam.family_id if regime in {"A", "B"} else None,
                        client=client if regime == "C" else None,
                        top_k=top_k,
                        adapt=False,
                        thumbnail_sheets=thumbnail_sheets,
                        raw_mask=True,
                        optimize_azimuth=opt_az,
                        azimuth_deg=0.0 if regime == "A" else None,
                        elevation_deg=0.0,
                        cmaes_config=cfg,
                        engine_seed_override=engine_seed if regime in {"A", "B"} else None,
                        thinking_level=thinking_level,
                        validate_stochastic=validate_stochastic,
                        family_source_overrides=(
                            {**source_overrides, fam.family_id: rp_path}
                            if source_overrides is not None
                            else None
                        ),
                        family_seed_overrides=(
                            {fam.family_id: engine_seed} if regime == "C" else None
                        ),
                        out_dir=item_out,
                        pool=active_pool,
                        cli_binary=cli_binary,
                        viewer_binary=viewer_binary,
                        repo_root=root,
                    )
                    wf = fit_res.winning_fit

                    vlm_top1: bool | None = None
                    vlm_topk: bool | None = None
                    if fit_res.vlm_selection is not None:
                        cand_ids = [c.family_id for c in fit_res.vlm_selection.candidates]
                        vlm_top1 = bool(cand_ids and cand_ids[0] == fam.family_id)
                        vlm_topk = fam.family_id in cand_ids

                    unseen_res: UnseenViewsResult | None = None
                    if eval_unseen_views_flag:
                        unseen_res = evaluate_unseen_views(
                            gt_source=gt_src,
                            fitted_source=wf.best_source,
                            gt_azimuth_deg=gt_az,
                            fitted_azimuth_deg=wf.best_azimuth_deg,
                            gt_seed=engine_seed,
                            fitted_seed=wf.engine_seed,
                            base_dir=rp_path.parent,
                            config=cfg,
                            pool=active_pool,
                        )

                    param_rec: ParamRecoveryReport | None = None
                    if fit_res.selected_family_id == fam.family_id:
                        space = ParamSpace.from_family(fam, optimize_azimuth=opt_az)
                        param_rec = compute_param_recovery(
                            space,
                            base_src,
                            gt_params,
                            wf.best_params,
                            target_azimuth_deg=gt_az if opt_az else None,
                            fitted_azimuth_deg=wf.best_azimuth_deg if opt_az else None,
                        )

                    item_res = EvalItemResult(
                        item_id=item_id,
                        regime=regime,
                        gt_family_id=fam.family_id,
                        gt_category=fam.category,
                        gt_split=fam.split,
                        selected_family_id=fit_res.selected_family_id,
                        vlm_top1_hit=vlm_top1,
                        vlm_topk_hit=vlm_topk,
                        initial_loss=wf.initial_breakdown.total,
                        initial_iou=wf.initial_breakdown.canonical_iou,
                        best_loss=wf.best_loss,
                        canonical_iou=wf.best_breakdown.canonical_iou,
                        dt=wf.best_breakdown.dt,
                        ms_iou=wf.best_breakdown.ms_iou,
                        prop=wf.best_breakdown.prop,
                        gt_azimuth_deg=gt_az,
                        fitted_azimuth_deg=wf.best_azimuth_deg,
                        unseen_views=unseen_res,
                        param_recovery=param_rec,
                        multi_seed=fit_res.multi_seed,
                        vlm_estimated_usd=_total_fit_usd(fit_res),
                        comparison_png_rel=(
                            str(Path(fit_res.comparison_png_path).relative_to(run_dir).as_posix())
                            if fit_res.comparison_png_path
                            else None
                        ),
                        fitted_rp_rel=(
                            str(Path(fit_res.fitted_rp_path).relative_to(run_dir).as_posix())
                            if fit_res.fitted_rp_path
                            else None
                        ),
                        elapsed_s=fit_res.elapsed_s,
                    )
                except (
                    BridgeError,
                    ClientError,
                    KeyError,
                    OSError,
                    RuntimeError,
                    ValueError,
                ) as exc:
                    item_res = EvalItemResult(
                        item_id=item_id,
                        regime=regime,
                        gt_family_id=fam.family_id,
                        gt_category=fam.category,
                        gt_split=fam.split,
                        selected_family_id="",
                        vlm_top1_hit=None,
                        vlm_topk_hit=None,
                        initial_loss=10.0,
                        initial_iou=0.0,
                        best_loss=10.0,
                        canonical_iou=0.0,
                        dt=1.0,
                        ms_iou=1.0,
                        prop=0.0,
                        gt_azimuth_deg=gt_az,
                        fitted_azimuth_deg=0.0,
                        elapsed_s=time.monotonic() - item_t0,
                        error=str(exc),
                    )
                _record_item(idx, total_n, item_res)
    finally:
        if owns_pool:
            active_pool.close()

    summary = _aggregate_eval_summary(
        regime=regime,
        split=effective_split,
        items=results,
        config=cfg,
    )
    if targets_file_label is not None:
        summary["targets_file"] = targets_file_label
        summary["targets_sha256"] = targets_sha256
    if family_ids:
        summary["family_ids"] = list(family_ids)
    elapsed_s = time.monotonic() - t0
    summary["elapsed_s"] = round(elapsed_s, 3)

    sheet_records: list[dict[str, str]] = []
    for sh in thumbnail_sheets:
        if isinstance(sh, (bytes, bytearray)):
            sheet_records.append(
                {"path": "<bytes>", "sha256": hashlib.sha256(bytes(sh)).hexdigest()}
            )
        else:
            sp = Path(sh).resolve()
            label = sp.relative_to(root).as_posix() if sp.is_relative_to(root) else str(sp)
            sha = hashlib.sha256(sp.read_bytes()).hexdigest() if sp.is_file() else ""
            sheet_records.append({"path": label, "sha256": sha})

    manifest_out = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "regime": regime,
        "split": effective_split,
        "family_ids": list(family_ids) if family_ids else None,
        "eval_seed": effective_eval_seed,
        "targets_file": targets_file_label,
        "targets_sha256": targets_sha256,
        "targets_per_family": targets_per_family,
        "top_k": top_k,
        "adapt": effective_adapt,
        "thumbnail_sheets": sheet_records,
        "cmaes_config": {
            "sigma0": cfg.sigma0,
            "generations": cfg.generations,
            "popsize": cfg.popsize,
            "cma_seed": cfg.cma_seed,
            "silhouette_size": cfg.silhouette_size,
            "workers": cfg.workers,
            "loss_weights": cfg.loss_weights.to_dict(),
        },
        "model": (
            f"{client.profile.provider}:{client.profile.model}"
            if client is not None
            else None
        ),
        "thinking_level": thinking_level,
    }
    (run_dir / "eval_manifest.json").write_text(
        json.dumps(manifest_out, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    (run_dir / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    gallery_path = _generate_eval_gallery(run_dir, results, summary)

    return CmaesEvalReport(
        run_dir=str(run_dir),
        regime=regime,
        split=effective_split,
        items=tuple(results),
        summary=summary,
        gallery_html=str(gallery_path),
        elapsed_s=elapsed_s,
    )


__all__ = [
    "CmaesEvalReport",
    "EvalItemResult",
    "EvalRegime",
    "FitPipelineResult",
    "fit_image",
    "render_comparison_strip",
    "run_cmaes_eval",
    "sample_synthetic_params",
]
