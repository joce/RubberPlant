"""Live Mesa/headless viewer integration tests for CMA-ES silhouette fitting (BP.4 §8.1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rubberplant_ai.bridge import CMAES_BUDGET, ViewerWorker, ViewerWorkerPool, find_repo_root
from rubberplant_ai.cli import main as cli_main
from rubberplant_ai.cmaes import (
    CmaesConfig,
    ParamSpace,
    PreparedTarget,
    evaluate_unseen_views,
    fit_family,
)
from rubberplant_ai.corpus.let_params import rewrite_let_values
from rubberplant_ai.corpus.schema import load_manifest

pytestmark = pytest.mark.integration


def test_live_cmaes_synthetic_recovery_determinism_and_unseen_views(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    corpus_dir = repo_root / "corpus"
    manifest = load_manifest(corpus_dir / "manifest.json")
    fam = next(f for f in manifest.families if f.family_id == "desert_saguaro_cactus")
    rp_path = (corpus_dir / fam.path).resolve()
    base_src = rp_path.read_text(encoding="utf-8")

    # Perturb key silhouette-shaping parameters away from defaults for a clean synthetic target.
    gt_params = {k: spec.default for k, spec in fam.tunable_params.items()}
    for idx, (k, spec) in enumerate(fam.tunable_params.items()):
        gt_params[k] = spec.from_unit(0.82 if idx % 2 == 0 else 0.18)
    gt_src = rewrite_let_values(base_src, gt_params)

    with ViewerWorker(default_budget=CMAES_BUDGET, repo_root=repo_root) as vw:
        load_resp, sil_resp = vw.load_and_silhouette(
            source=gt_src,
            base_dir=rp_path.parent,
            load_args=["--seed", str(fam.default_seed)],
            budget=CMAES_BUDGET,
            inline_png=True,
            size=256,
            camera="0,0,fit",
        )
        assert load_resp.ok, load_resp.stderr
        assert sil_resp is not None and sil_resp.ok and sil_resp.png_bytes is not None
        target_png = sil_resp.png_bytes

    target = PreparedTarget.from_png(target_png)
    space = ParamSpace.from_family(fam, optimize_azimuth=False)
    cfg = CmaesConfig(
        generations=5,
        popsize=12,
        cma_seed=42,
        engine_seed=fam.default_seed,
        workers=2,
    )

    with ViewerWorkerPool(max_workers=2, default_budget=CMAES_BUDGET, repo_root=repo_root) as pool:
        res1 = fit_family(
            family_id=fam.family_id,
            base_source=base_src,
            space=space,
            target=target,
            base_dir=rp_path.parent,
            config=cfg,
            pool=pool,
        )
        res2 = fit_family(
            family_id=fam.family_id,
            base_source=base_src,
            space=space,
            target=target,
            base_dir=rp_path.parent,
            config=cfg,
            pool=pool,
        )

        # Deterministic trajectory across identical seeds
        assert res1.best_loss == res2.best_loss
        assert res1.best_params == res2.best_params
        assert not res1.best_breakdown.is_penalty

        # CMA-ES strictly lowers composite loss and improves canonical IoU over defaults
        assert res1.best_loss < res1.initial_breakdown.total
        assert res1.best_breakdown.canonical_iou > res1.initial_breakdown.canonical_iou

        # Held-out unseen-view 3D evaluation across Side +90, 3/4 Iso, Top-Down
        unseen = evaluate_unseen_views(
            gt_source=gt_src,
            fitted_source=res1.best_source,
            gt_azimuth_deg=0.0,
            fitted_azimuth_deg=0.0,
            gt_seed=fam.default_seed,
            fitted_seed=fam.default_seed,
            base_dir=rp_path.parent,
            config=cfg,
            pool=pool,
        )
        assert len(unseen.views) == 3
        assert all(not v.breakdown.is_penalty for v in unseen.views)
        assert 0.0 < unseen.mean_canonical_iou <= 1.0

    # End-to-end CLI `rp-ai fit` in oracle mode writes fitted.rp, comparison.png, fit_result.json
    target_file = tmp_path / "target.png"
    target_file.write_bytes(target_png)
    out_dir = tmp_path / "fit_out"
    rc = cli_main(
        [
            "fit",
            str(target_file),
            "--family",
            fam.family_id,
            "--raw-mask",
            "--generations",
            "2",
            "--popsize",
            "12",
            "--workers",
            "2",
            "--out-dir",
            str(out_dir),
            "--json",
        ]
    )
    assert rc == 0
    assert (out_dir / "fitted.rp").is_file()
    assert (out_dir / "comparison.png").is_file()
    fit_json = json.loads((out_dir / "fit_result.json").read_text(encoding="utf-8"))
    assert fit_json["selected_family_id"] == fam.family_id
    win = fit_json["winning_fit"]
    assert win["best_loss"] < win["initial_breakdown"]["total"]
