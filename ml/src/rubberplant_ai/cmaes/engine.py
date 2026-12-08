"""Parallel `pycma` CMA-ES silhouette optimization engine, multi-seed & unseen-view 3D eval."""

from __future__ import annotations

import math
import time
import warnings
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from ..bridge import (
    CMAES_BUDGET,
    ExecutionBudget,
    ViewerWorker,
    ViewerWorkerPool,
    WorkerTimeoutError,
)
from ..corpus.let_params import rewrite_let_values
from .loss import (
    CANVAS_SIZE,
    MIN_FOREGROUND_PIXELS,
    LossBreakdown,
    LossWeights,
    PreparedTarget,
    compute_loss,
    death_penalty,
    decode_silhouette_png,
)
from .params import ParamSpace

with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message=r"Could not import matplotlib\.pyplot.*",
        category=UserWarning,
    )
    import cma

# Unseen 3D views relative to the fitting azimuth (aligned to RubberPlant.Viewer Camera.fs).
UNSEEN_VIEWS: tuple[tuple[str, float, float], ...] = (
    ("side_90", 90.0, 0.0),
    ("iso_34", 35.0, 25.0),
    ("top_down", 0.0, 90.0),
)


def default_popsize(dim: int) -> int:
    """Default CMA-ES population size `max(12, 4 + floor(3 * ln(d)))` (BP.4 §7.2)."""
    if dim < 1:
        raise ValueError(f"dim must be >= 1, got {dim}")
    return max(12, 4 + int(math.floor(3.0 * math.log(dim))))


@dataclass(frozen=True, slots=True)
class CmaesConfig:
    """Hyperparameters, budgets, and seeds for one CMA-ES optimization run."""

    sigma0: float = 0.22
    generations: int = 50
    popsize: int | None = None
    cma_seed: int = 42
    engine_seed: int = 0
    silhouette_size: int = CANVAS_SIZE
    workers: int = 4
    budget: ExecutionBudget = CMAES_BUDGET
    loss_weights: LossWeights = field(default_factory=LossWeights)
    min_fg_pixels: int = MIN_FOREGROUND_PIXELS
    load_timeout_s: float = 10.0
    silhouette_timeout_s: float = 3.0
    validation_seeds: tuple[int, ...] = (1, 2, 3, 4, 5)

    def __post_init__(self) -> None:
        for name, val in (
            ("sigma0", self.sigma0),
            ("load_timeout_s", self.load_timeout_s),
            ("silhouette_timeout_s", self.silhouette_timeout_s),
        ):
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(f"{name} must be a finite number, got {type(val).__name__}")
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError(f"{name} must be finite and > 0, got {val!r}")
        for name, ival in (
            ("generations", self.generations),
            ("cma_seed", self.cma_seed),
            ("engine_seed", self.engine_seed),
            ("silhouette_size", self.silhouette_size),
            ("workers", self.workers),
            ("min_fg_pixels", self.min_fg_pixels),
        ):
            if isinstance(ival, bool) or not isinstance(ival, int):
                raise ValueError(f"{name} must be an int, got {type(ival).__name__}")
        if self.generations < 1:
            raise ValueError(f"generations must be >= 1, got {self.generations}")
        if self.popsize is not None:
            if isinstance(self.popsize, bool) or not isinstance(self.popsize, int):
                raise ValueError(f"popsize must be an int, got {type(self.popsize).__name__}")
            if self.popsize < 2:
                raise ValueError(f"popsize must be >= 2 when set, got {self.popsize}")
        if not 1 <= self.cma_seed <= (1 << 32) - 1:
            raise ValueError(
                f"cma_seed must be in 1..{(1 << 32) - 1} "
                f"(pycma treats seed=0 as random), got {self.cma_seed}"
            )
        if not 1 <= self.workers <= 8:
            raise ValueError(f"workers must be in 1..8, got {self.workers}")
        if self.silhouette_size < 16 or self.silhouette_size % 16 != 0:
            raise ValueError(
                f"silhouette_size must be a positive multiple of 16, got {self.silhouette_size}"
            )
        if self.min_fg_pixels < 1:
            raise ValueError(f"min_fg_pixels must be >= 1, got {self.min_fg_pixels}")


@dataclass(frozen=True, slots=True)
class GenerationSummary:
    """Per-generation telemetry emitted during CMA-ES optimization."""

    generation: int
    best_loss: float
    gen_best_loss: float
    gen_mean_loss: float
    sigma: float
    penalties: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation": self.generation,
            "best_loss": round(self.best_loss, 6),
            "gen_best_loss": round(self.gen_best_loss, 6),
            "gen_mean_loss": round(self.gen_mean_loss, 6),
            "sigma": round(self.sigma, 6),
            "penalties": self.penalties,
        }


@dataclass(frozen=True, slots=True)
class CmaesFitResult:
    """Complete result of fitting one `.rp` grammar family to a target silhouette."""

    family_id: str
    best_loss: float
    best_breakdown: LossBreakdown
    initial_breakdown: LossBreakdown
    best_u: tuple[float, ...]
    best_params: dict[str, float]
    best_azimuth_deg: float
    elevation_deg: float
    best_source: str
    generations_run: int
    popsize: int
    total_evals: int
    penalty_evals: int
    elapsed_s: float
    cma_seed: int
    engine_seed: int
    stop_reason: dict[str, Any] = field(default_factory=dict)
    history: tuple[GenerationSummary, ...] = field(default_factory=tuple)

    def to_dict(self, *, include_source: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "family_id": self.family_id,
            "best_loss": self.best_loss,
            "best_breakdown": self.best_breakdown.to_dict(),
            "initial_breakdown": self.initial_breakdown.to_dict(),
            "best_u": list(self.best_u),
            "best_params": dict(self.best_params),
            "best_azimuth_deg": self.best_azimuth_deg,
            "elevation_deg": self.elevation_deg,
            "generations_run": self.generations_run,
            "popsize": self.popsize,
            "total_evals": self.total_evals,
            "penalty_evals": self.penalty_evals,
            "elapsed_s": round(self.elapsed_s, 3),
            "cma_seed": self.cma_seed,
            "engine_seed": self.engine_seed,
            "stop_reason": dict(self.stop_reason),
            "history": [h.to_dict() for h in self.history],
        }
        if include_source:
            payload["best_source"] = self.best_source
        return payload


@dataclass(frozen=True, slots=True)
class SeedValidationItem:
    """Metrics for one held-out stochastic seed re-evaluation."""

    seed: int
    breakdown: LossBreakdown
    aspect_ratio: float | None = None
    height: float | None = None
    crown_width: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "breakdown": self.breakdown.to_dict(),
            "aspect_ratio": self.aspect_ratio,
            "height": self.height,
            "crown_width": self.crown_width,
        }


@dataclass(frozen=True, slots=True)
class MultiSeedValidationResult:
    """Aggregated mean ± std stability metrics over held-out seeds (`1..5`)."""

    seeds: tuple[int, ...]
    items: tuple[SeedValidationItem, ...]
    canonical_iou_mean: float
    canonical_iou_std: float
    dt_mean: float
    dt_std: float
    loss_mean: float
    loss_std: float
    aspect_ratio_mean: float | None
    aspect_ratio_std: float | None
    height_mean: float | None
    height_std: float | None
    crown_width_mean: float | None
    crown_width_std: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "seeds": list(self.seeds),
            "items": [i.to_dict() for i in self.items],
            "canonical_iou_mean": self.canonical_iou_mean,
            "canonical_iou_std": self.canonical_iou_std,
            "dt_mean": self.dt_mean,
            "dt_std": self.dt_std,
            "loss_mean": self.loss_mean,
            "loss_std": self.loss_std,
            "aspect_ratio_mean": self.aspect_ratio_mean,
            "aspect_ratio_std": self.aspect_ratio_std,
            "height_mean": self.height_mean,
            "height_std": self.height_std,
            "crown_width_mean": self.crown_width_mean,
            "crown_width_std": self.crown_width_std,
        }


@dataclass(frozen=True, slots=True)
class UnseenViewScore:
    """Score for one held-out unseen 3D camera view."""

    name: str
    gt_camera: str
    fitted_camera: str
    breakdown: LossBreakdown

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "gt_camera": self.gt_camera,
            "fitted_camera": self.fitted_camera,
            "breakdown": self.breakdown.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class UnseenViewsResult:
    """Aggregate held-out unseen-view 3D evaluation across Side +90, 3/4 Iso, Top-Down."""

    views: tuple[UnseenViewScore, ...]
    mean_canonical_iou: float
    mean_dt: float
    mean_loss: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "views": [v.to_dict() for v in self.views],
            "mean_canonical_iou": self.mean_canonical_iou,
            "mean_dt": self.mean_dt,
            "mean_loss": self.mean_loss,
        }


def _classify_load_failure(stderr: str) -> str:
    if "RP0206" in stderr:
        return "budget_RP0206"
    if "RP0207" in stderr:
        return "budget_RP0207"
    if "RP0209" in stderr:
        return "domain_RP0209"
    if "RP01" in stderr:
        return "compile_error"
    return "load_failed"


def _camera_spec(azimuth_deg: float, elevation_deg: float) -> str:
    return f"{azimuth_deg % 360.0:.4f},{elevation_deg:.4f},fit"


def _eval_candidate_on_worker(
    worker: ViewerWorker,
    *,
    u_vec: Sequence[float],
    space: ParamSpace,
    base_source: str,
    base_dir: Path | None,
    target: PreparedTarget,
    config: CmaesConfig,
) -> tuple[LossBreakdown, dict[str, float], float, str]:
    u_bounded = space.bounded_slice(u_vec)
    penalty_base = config.loss_weights.death_penalty_base(size=target.size)
    params, az_deg = space.decode(u_vec)
    try:
        cand_source = rewrite_let_values(base_source, params)
    except (KeyError, ValueError):
        return (
            death_penalty(u_bounded, base=penalty_base, reason="rewrite_error"),
            params,
            az_deg,
            base_source,
        )

    cam = _camera_spec(az_deg, space.elevation_deg)
    try:
        load_resp, sil_resp = worker.load_and_silhouette(
            source=cand_source,
            base_dir=base_dir,
            load_args=["--seed", str(config.engine_seed)],
            budget=config.budget,
            inline_png=True,
            size=config.silhouette_size,
            camera=cam,
            stats=False,
            load_timeout_s=config.load_timeout_s,
            render_timeout_s=config.silhouette_timeout_s,
        )
    except WorkerTimeoutError:
        return (
            death_penalty(u_bounded, base=penalty_base, reason="timeout"),
            params,
            az_deg,
            cand_source,
        )

    if not load_resp.ok:
        return (
            death_penalty(
                u_bounded,
                base=penalty_base,
                reason=_classify_load_failure(load_resp.stderr),
            ),
            params,
            az_deg,
            cand_source,
        )

    if sil_resp is None or not sil_resp.ok or sil_resp.png_bytes is None:
        return (
            death_penalty(u_bounded, base=penalty_base, reason="render_failed"),
            params,
            az_deg,
            cand_source,
        )

    try:
        raw_mask = decode_silhouette_png(sil_resp.png_bytes)
    except Exception:
        return (
            death_penalty(u_bounded, base=penalty_base, reason="png_decode_failed"),
            params,
            az_deg,
            cand_source,
        )

    bd = compute_loss(
        target,
        raw_mask,
        weights=config.loss_weights,
        min_fg_pixels=config.min_fg_pixels,
        u_bounded=u_bounded,
    )
    return bd, params, az_deg, cand_source


def fit_family(
    *,
    family_id: str,
    base_source: str,
    space: ParamSpace,
    target: PreparedTarget,
    base_dir: Path | None = None,
    warm_start: Mapping[str, float] | None = None,
    init_azimuth_deg: float | None = None,
    config: CmaesConfig | None = None,
    pool: ViewerWorkerPool | None = None,
    viewer_binary: str | Path | Sequence[str] | None = None,
    repo_root: Path | None = None,
) -> CmaesFitResult:
    """Run parallel `pycma` CMA-ES fitting for one `.rp` grammar family against `target`."""
    cfg = CmaesConfig() if config is None else config
    eff_popsize = default_popsize(space.dim) if cfg.popsize is None else cfg.popsize
    u0 = space.initial_u(warm_start, init_azimuth_deg=init_azimuth_deg)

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

    t0 = time.monotonic()
    try:
        # Evaluate the starting point (`default` or warm-start) so baseline improvement is exact.
        init_bd, init_params, init_az, init_src = active_pool.submit(
            lambda w: _eval_candidate_on_worker(
                w,
                u_vec=u0,
                space=space,
                base_source=base_source,
                base_dir=base_dir,
                target=target,
                config=cfg,
            )
        ).result()

        best_bd = init_bd
        best_u = tuple(float(v) for v in u0)
        best_params = init_params
        best_az = init_az
        best_source = init_src

        total_evals = 1
        penalty_evals = 1 if init_bd.is_penalty else 0

        opts: dict[str, Any] = {
            "bounds": space.cma_bounds(),
            "seed": cfg.cma_seed,
            "popsize": eff_popsize,
            "maxiter": cfg.generations,
            "verbose": -9,
            "verb_disp": 0,
            "verb_log": 0,
        }
        es = cma.CMAEvolutionStrategy(u0, cfg.sigma0, opts)

        history: list[GenerationSummary] = []
        generations_run = 0
        stop_reason: dict[str, Any] = {}

        penalty_base = cfg.loss_weights.death_penalty_base(size=target.size)
        for gen in range(1, cfg.generations + 1):
            candidates = [list(map(float, x)) for x in es.ask()]
            eval_results = active_pool.map(
                lambda w, x: _eval_candidate_on_worker(
                    w,
                    u_vec=x,
                    space=space,
                    base_source=base_source,
                    base_dir=base_dir,
                    target=target,
                    config=cfg,
                ),
                candidates,
            )

            fitnesses: list[float] = []
            gen_penalties = 0
            for cand_u, (bd, params, az_deg, cand_src) in zip(
                candidates, eval_results, strict=True
            ):
                fit_val = bd.total
                if not math.isfinite(fit_val):
                    bd = death_penalty(
                        space.bounded_slice(cand_u),
                        base=penalty_base,
                        reason="nonfinite_guard",
                    )
                    fit_val = bd.total
                fitnesses.append(fit_val)
                total_evals += 1
                if bd.is_penalty:
                    penalty_evals += 1
                    gen_penalties += 1
                if (bd.is_penalty, bd.total) < (best_bd.is_penalty, best_bd.total):
                    best_bd = bd
                    best_u = tuple(cand_u)
                    best_params = params
                    best_az = az_deg
                    best_source = cand_src

            es.tell(candidates, fitnesses)
            generations_run = gen
            history.append(
                GenerationSummary(
                    generation=gen,
                    best_loss=best_bd.total,
                    gen_best_loss=min(fitnesses),
                    gen_mean_loss=sum(fitnesses) / len(fitnesses),
                    sigma=float(es.sigma),
                    penalties=gen_penalties,
                )
            )
            stopped = es.stop()
            if stopped:
                stop_reason = {str(k): _json_primitive(v) for k, v in stopped.items()}
                break

        elapsed_s = time.monotonic() - t0
        return CmaesFitResult(
            family_id=family_id,
            best_loss=best_bd.total,
            best_breakdown=best_bd,
            initial_breakdown=init_bd,
            best_u=best_u,
            best_params=best_params,
            best_azimuth_deg=best_az,
            elevation_deg=space.elevation_deg,
            best_source=best_source,
            generations_run=generations_run,
            popsize=eff_popsize,
            total_evals=total_evals,
            penalty_evals=penalty_evals,
            elapsed_s=elapsed_s,
            cma_seed=cfg.cma_seed,
            engine_seed=cfg.engine_seed,
            stop_reason=stop_reason,
            history=tuple(history),
        )
    finally:
        if owns_pool:
            active_pool.close()


def _json_primitive(value: Any) -> Any:
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (list, tuple)):
        return [_json_primitive(v) for v in value]
    return str(value)


def _mean_std(values: Sequence[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    arr = np.asarray(values, dtype=np.float64)
    return float(arr.mean()), float(arr.std(ddof=0))


def _opt_mean_std(values: Sequence[float | None]) -> tuple[float | None, float | None]:
    present = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if not present:
        return None, None
    return _mean_std(present)


def _eval_one_validation_seed(
    worker: ViewerWorker,
    *,
    seed: int,
    source: str,
    base_dir: Path | None,
    target: PreparedTarget,
    azimuth_deg: float,
    elevation_deg: float,
    config: CmaesConfig,
) -> SeedValidationItem:
    cam = _camera_spec(azimuth_deg, elevation_deg)
    penalty_base = config.loss_weights.death_penalty_base(size=target.size)
    try:
        load_resp, sil_resp = worker.load_and_silhouette(
            source=source,
            base_dir=base_dir,
            load_args=["--seed", str(seed)],
            budget=config.budget,
            inline_png=True,
            size=config.silhouette_size,
            camera=cam,
            stats=True,
            load_timeout_s=config.load_timeout_s,
            render_timeout_s=config.silhouette_timeout_s,
        )
    except WorkerTimeoutError:
        return SeedValidationItem(
            seed=seed, breakdown=death_penalty(base=penalty_base, reason="timeout")
        )

    if not load_resp.ok:
        return SeedValidationItem(
            seed=seed,
            breakdown=death_penalty(
                base=penalty_base, reason=_classify_load_failure(load_resp.stderr)
            ),
        )
    if sil_resp is None or not sil_resp.ok or sil_resp.png_bytes is None:
        return SeedValidationItem(
            seed=seed, breakdown=death_penalty(base=penalty_base, reason="render_failed")
        )

    try:
        raw_mask = decode_silhouette_png(sil_resp.png_bytes)
    except (OSError, ValueError):
        return SeedValidationItem(
            seed=seed, breakdown=death_penalty(base=penalty_base, reason="png_decode_failed")
        )
    bd = compute_loss(
        target,
        raw_mask,
        weights=config.loss_weights,
        min_fg_pixels=config.min_fg_pixels,
    )

    aspect_ratio: float | None = None
    height: float | None = None
    crown_width: float | None = None
    try:
        stats = sil_resp.json_stdout()
        geom = stats.get("geometry") or {}
        if "aspect_ratio" in geom and geom["aspect_ratio"] is not None:
            aspect_ratio = float(geom["aspect_ratio"])
        if "height" in geom and geom["height"] is not None:
            height = float(geom["height"])
        if "crown_width" in geom and geom["crown_width"] is not None:
            crown_width = float(geom["crown_width"])
    except Exception:
        pass

    return SeedValidationItem(
        seed=seed,
        breakdown=bd,
        aspect_ratio=aspect_ratio,
        height=height,
        crown_width=crown_width,
    )


def validate_stochastic_seeds(
    *,
    source: str,
    target: PreparedTarget,
    azimuth_deg: float,
    elevation_deg: float = 0.0,
    base_dir: Path | None = None,
    seeds: Sequence[int] = (1, 2, 3, 4, 5),
    config: CmaesConfig | None = None,
    pool: ViewerWorkerPool | None = None,
    viewer_binary: str | Path | Sequence[str] | None = None,
    repo_root: Path | None = None,
) -> MultiSeedValidationResult:
    """Re-evaluate a fitted stochastic `.rp` across held-out seeds `1..5` (BP.4 §7.2)."""
    if not seeds:
        raise ValueError("seeds must be non-empty")
    cfg = CmaesConfig() if config is None else config
    owns_pool = pool is None
    active_pool = (
        ViewerWorkerPool(
            max_workers=min(cfg.workers, len(seeds)),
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

    try:
        items = active_pool.map(
            lambda w, s: _eval_one_validation_seed(
                w,
                seed=int(s),
                source=source,
                base_dir=base_dir,
                target=target,
                azimuth_deg=azimuth_deg,
                elevation_deg=elevation_deg,
                config=cfg,
            ),
            list(seeds),
        )
    finally:
        if owns_pool:
            active_pool.close()

    iou_m, iou_s = _mean_std([it.breakdown.canonical_iou for it in items])
    dt_m, dt_s = _mean_std([it.breakdown.dt for it in items])
    loss_m, loss_s = _mean_std([it.breakdown.total for it in items])
    ar_m, ar_s = _opt_mean_std([it.aspect_ratio for it in items])
    h_m, h_s = _opt_mean_std([it.height for it in items])
    cw_m, cw_s = _opt_mean_std([it.crown_width for it in items])

    return MultiSeedValidationResult(
        seeds=tuple(int(s) for s in seeds),
        items=tuple(items),
        canonical_iou_mean=iou_m,
        canonical_iou_std=iou_s,
        dt_mean=dt_m,
        dt_std=dt_s,
        loss_mean=loss_m,
        loss_std=loss_s,
        aspect_ratio_mean=ar_m,
        aspect_ratio_std=ar_s,
        height_mean=h_m,
        height_std=h_s,
        crown_width_mean=cw_m,
        crown_width_std=cw_s,
    )


def _render_views_exclusively(
    worker: ViewerWorker,
    *,
    source: str,
    base_dir: Path | None,
    seed: int,
    base_azimuth_deg: float,
    views: Sequence[tuple[str, float, float]],
    config: CmaesConfig,
) -> dict[str, tuple[str, bytes | None, str | None]]:
    """Load `source` once on an exclusively owned `ViewerWorker` and render all `views`."""
    results: dict[str, tuple[str, bytes | None, str | None]] = {}
    def _load_model() -> str | None:
        try:
            load_resp = worker.load(
                source=source,
                base_dir=base_dir,
                args=["--seed", str(seed)],
                budget=config.budget,
                timeout_s=config.load_timeout_s,
            )
        except WorkerTimeoutError:
            return "timeout"
        if not load_resp.ok:
            return _classify_load_failure(load_resp.stderr)
        return None

    load_err = _load_model()
    if load_err is not None:
        for name, daz, el in views:
            cam = _camera_spec(base_azimuth_deg + daz, el)
            results[name] = (cam, None, load_err)
        return results

    needs_reload = False
    for name, daz, el in views:
        cam = _camera_spec(base_azimuth_deg + daz, el)
        if needs_reload:
            reload_err = _load_model()
            if reload_err is not None:
                results[name] = (cam, None, reload_err)
                continue
            needs_reload = False
        try:
            sil_resp = worker.silhouette(
                inline_png=True,
                size=config.silhouette_size,
                camera=cam,
                stats=False,
                timeout_s=config.silhouette_timeout_s,
            )
        except WorkerTimeoutError:
            # Worker subprocess was killed on timeout; reload before the next view.
            needs_reload = True
            results[name] = (cam, None, "timeout")
            continue
        if not sil_resp.ok or sil_resp.png_bytes is None:
            results[name] = (cam, None, "render_failed")
        else:
            results[name] = (cam, sil_resp.png_bytes, None)
    return results


def evaluate_unseen_views(
    *,
    gt_source: str,
    fitted_source: str,
    gt_azimuth_deg: float = 0.0,
    fitted_azimuth_deg: float = 0.0,
    gt_seed: int = 0,
    fitted_seed: int = 0,
    base_dir: Path | None = None,
    views: Sequence[tuple[str, float, float]] = UNSEEN_VIEWS,
    config: CmaesConfig | None = None,
    pool: ViewerWorkerPool | None = None,
    worker: ViewerWorker | None = None,
    viewer_binary: str | Path | Sequence[str] | None = None,
    repo_root: Path | None = None,
) -> UnseenViewsResult:
    """Render and score fitted `.rp` against ground truth on held-out 3D views.

    Holds exclusive single-worker ownership across each multi-view render sequence so
    stateful `load` + `silhouette` commands never interleave.
    """
    if not views:
        raise ValueError("views must be non-empty")
    cfg = CmaesConfig() if config is None else config

    def _run_on_exclusive_worker(w: ViewerWorker) -> tuple[
        dict[str, tuple[str, bytes | None, str | None]],
        dict[str, tuple[str, bytes | None, str | None]],
    ]:
        gt_renders = _render_views_exclusively(
            w,
            source=gt_source,
            base_dir=base_dir,
            seed=gt_seed,
            base_azimuth_deg=gt_azimuth_deg,
            views=views,
            config=cfg,
        )
        fit_renders = _render_views_exclusively(
            w,
            source=fitted_source,
            base_dir=base_dir,
            seed=fitted_seed,
            base_azimuth_deg=fitted_azimuth_deg,
            views=views,
            config=cfg,
        )
        return gt_renders, fit_renders

    if worker is not None:
        gt_renders, fit_renders = _run_on_exclusive_worker(worker)
    elif pool is not None:
        gt_renders, fit_renders = pool.submit(_run_on_exclusive_worker).result()
    else:
        with ViewerWorker(
            viewer_binary,
            default_budget=cfg.budget,
            silhouette_timeout_s=cfg.silhouette_timeout_s,
            timeout_s=cfg.load_timeout_s,
            repo_root=repo_root,
        ) as owned_worker:
            gt_renders, fit_renders = _run_on_exclusive_worker(owned_worker)

    scored: list[UnseenViewScore] = []
    penalty_base = cfg.loss_weights.death_penalty_base(size=cfg.silhouette_size)
    for name, _, _ in views:
        gt_cam, gt_png, gt_err = gt_renders[name]
        fit_cam, fit_png, fit_err = fit_renders[name]
        if gt_png is None:
            bd = death_penalty(base=penalty_base, reason=f"gt_{gt_err or 'render_failed'}")
        elif fit_png is None:
            bd = death_penalty(base=penalty_base, reason=f"fitted_{fit_err or 'render_failed'}")
        else:
            try:
                gt_target = PreparedTarget.from_png(gt_png, size=cfg.silhouette_size)
                fit_mask = decode_silhouette_png(fit_png)
                bd = compute_loss(
                    gt_target,
                    fit_mask,
                    weights=cfg.loss_weights,
                    min_fg_pixels=cfg.min_fg_pixels,
                )
            except (OSError, ValueError) as exc:
                bd = death_penalty(base=penalty_base, reason=f"view_eval_error({exc})")
        scored.append(
            UnseenViewScore(
                name=name,
                gt_camera=gt_cam,
                fitted_camera=fit_cam,
                breakdown=bd,
            )
        )

    mean_iou = sum(v.breakdown.canonical_iou for v in scored) / len(scored)
    mean_dt = sum(v.breakdown.dt for v in scored) / len(scored)
    mean_loss = sum(v.breakdown.total for v in scored) / len(scored)
    return UnseenViewsResult(
        views=tuple(scored),
        mean_canonical_iou=float(mean_iou),
        mean_dt=float(mean_dt),
        mean_loss=float(mean_loss),
    )


__all__ = [
    "CmaesConfig",
    "CmaesFitResult",
    "GenerationSummary",
    "MultiSeedValidationResult",
    "SeedValidationItem",
    "UNSEEN_VIEWS",
    "UnseenViewScore",
    "UnseenViewsResult",
    "default_popsize",
    "evaluate_unseen_views",
    "fit_family",
    "validate_stochastic_seeds",
]
