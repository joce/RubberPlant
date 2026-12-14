"""Offline unit tests for Stage 1/2 VLM selector, CMA-ES engine, unseen views & multi-seed."""

from __future__ import annotations

import io
import json
import math
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from rubberplant_ai.agent.verify import VerificationResult
from rubberplant_ai.bridge import BatchResponse, WorkerTimeoutError, find_repo_root
from rubberplant_ai.clients import ImagePart, MockModelClient, ModelProfile, Pricing
from rubberplant_ai.cmaes import (
    CmaesConfig,
    ParamSpace,
    PreparedTarget,
    SelectionParseError,
    adapt_family_for_cmaes,
    build_catalog_summary,
    evaluate_unseen_views,
    fit_family,
    parse_selection_response,
    select_families,
    validate_stochastic_seeds,
)
from rubberplant_ai.corpus.let_params import parse_top_level_lets
from rubberplant_ai.corpus.schema import TunableParamSpec, load_manifest


def _png_of_rect(w_px: int, h_px: int, *, cx: int = 128, cy: int = 128, size: int = 256) -> bytes:
    arr = np.zeros((size, size), dtype=np.uint8)
    x0 = max(0, cx - w_px // 2)
    x1 = min(size, cx + w_px // 2)
    y0 = max(0, cy - h_px // 2)
    y1 = min(size, cy + h_px // 2)
    arr[y0:y1, x0:x1] = 255
    buf = io.BytesIO()
    Image.fromarray(arr, mode="L").save(buf, format="PNG")
    return buf.getvalue()


def test_vlm_selection_parser_clamps_warm_start_dedups_and_rejects_bad_json() -> None:
    repo_root = find_repo_root()
    manifest = load_manifest(repo_root / "corpus" / "manifest.json")
    by_id = {f.family_id: f for f in manifest.families}

    fir = by_id["conifer_pyramidal_fir"]
    oak = by_id["broadleaf_spreading_oak"]
    raw = (
        "Here is my analysis of the silhouette:\n"
        "```json\n"
        + json.dumps(
            {
                "candidates": [
                    {"family_id": "nonexistent_plant", "confidence": 0.99},
                    {
                        "family_id": "conifer_pyramidal_fir",
                        "confidence": 1.4,
                        "rationale": "Narrow pyramidal outline",
                        "camera_hint": {"azimuth_deg": -45.0, "elevation_deg": 120.0},
                        "warm_start": {
                            "tier_step": 999.0,  # above max -> clamp
                            "crown_width": -5.0,  # below min -> clamp
                            "bogus_param": 1.0,  # unknown -> ignore
                            "whorl_pitch": True,  # bool -> ignore
                        },
                    },
                    {"family_id": "conifer_pyramidal_fir", "confidence": 0.5},  # duplicate
                    {"family_id": "broadleaf_spreading_oak", "confidence": 0.7},
                    {"family_id": "palm_agave_rosette", "confidence": 0.4},
                ],
                "out_of_catalog": False,
            }
        )
        + "\n```\n"
    )

    cands, out_of_cat, warns = parse_selection_response(raw, manifest, top_k=2)
    assert out_of_cat is False
    assert [c.family_id for c in cands] == ["conifer_pyramidal_fir", "broadleaf_spreading_oak"]
    assert cands[0].confidence == 1.0
    assert math.isclose(cands[0].azimuth_hint_deg, 315.0, abs_tol=1e-12)
    assert cands[0].elevation_hint_deg == 89.0
    assert cands[0].warm_start["tier_step"] == fir.tunable_params["tier_step"].max
    assert cands[0].warm_start["crown_width"] == fir.tunable_params["crown_width"].min
    assert "bogus_param" not in cands[0].warm_start
    assert "whorl_pitch" not in cands[0].warm_start
    assert len(warns) >= 4
    assert oak.family_id == cands[1].family_id

    # Flat single-object fallback
    flat = json.dumps({"family_id": "palm_agave_rosette", "confidence": 0.8})
    cands_flat, _, _ = parse_selection_response(flat, manifest, top_k=1)
    assert len(cands_flat) == 1 and cands_flat[0].family_id == "palm_agave_rosette"

    # Reject NaN and empty/unknown responses
    nan_resp = '{"candidates": [{"family_id": "palm_agave_rosette", "confidence": NaN}]}'
    with pytest.raises(SelectionParseError):
        parse_selection_response(nan_resp, manifest)
    with pytest.raises(SelectionParseError):
        parse_selection_response('{"candidates": [{"family_id": "made_up"}]}', manifest)
    with pytest.raises(SelectionParseError):
        parse_selection_response("no json here", manifest)


def test_select_families_with_mock_client_and_thumbnails() -> None:
    repo_root = find_repo_root()
    manifest = load_manifest(repo_root / "corpus" / "manifest.json")
    summary = build_catalog_summary(manifest, aspect_ratios={"conifer_pyramidal_fir": 0.45})
    assert "67 families" in summary
    assert "`conifer_pyramidal_fir` | ar=0.45" in summary

    resp_json = json.dumps(
        {
            "candidates": [
                {
                    "family_id": "conifer_pyramidal_fir",
                    "confidence": 0.91,
                    "rationale": "Tall conifer profile",
                    "camera_hint": {"azimuth_deg": 30.0, "elevation_deg": 0.0},
                    "warm_start": {"crown_width": 0.85},
                }
            ],
            "out_of_catalog": False,
        }
    )
    client = MockModelClient(
        [resp_json],
        profile=ModelProfile(
            provider="mock",
            provider_alias="mock",
            model="mock-v1",
            pricing=Pricing(input_per_million_usd=3.0, output_per_million_usd=15.0),
        ),
    )
    target_png = _png_of_rect(60, 180)
    sheet_png = _png_of_rect(120, 120)

    sel = select_families(
        client,
        target_png,
        manifest,
        top_k=3,
        thumbnail_sheets=[sheet_png],
    )
    assert len(sel.candidates) == 1
    assert sel.candidates[0].family_id == "conifer_pyramidal_fir"
    assert sel.candidates[0].warm_start == {"crown_width": 0.85}
    assert sel.estimated_usd is not None and sel.estimated_usd >= 0.0
    assert len(client.calls) == 1
    assert client.calls[0].max_tokens == 4096
    user_parts = client.calls[0].messages[1].parts
    img_parts = [p for p in user_parts if isinstance(p, ImagePart)]
    assert len(img_parts) == 2

    # Empty response from a thinking model hitting MAX_TOKENS surfaces a clear diagnostic
    from rubberplant_ai.clients import CompletionResult, Usage

    trunc_client = MockModelClient(
        [
            CompletionResult(
                text="",
                usage=Usage(input_tokens=5000, output_tokens=1024),
                latency_ms=100.0,
                model="gemini-4-neon",
                finish_reason="MAX_TOKENS",
            )
        ]
    )
    with pytest.raises(SelectionParseError, match="MAX_TOKENS"):
        select_families(trunc_client, target_png, manifest, top_k=1)


class _FakeVerifier:
    """Minimal VerificationBackend for testing Stage 2 adapt mode offline."""

    def verify(
        self,
        source: str,
        *,
        base_dir: Path | None = None,
        seed: int = 0,
        budget: Any = None,
        contact_sheet_size: int = 768,
    ) -> VerificationResult:
        del source, base_dir, seed, budget, contact_sheet_size
        return VerificationResult(
            ok=True,
            status="ok",
            check_ok=True,
            stats_ok=True,
            render_ok=True,
            stats={
                "geometry": {
                    "segment_count": 40,
                    "total_primitives": 60,
                    "height": 4.2,
                    "crown_width": 2.1,
                    "aspect_ratio": 0.5,
                },
                "rule_firings": [{"rule": "A", "count": 10}],
            },
            contact_sheet_png=_png_of_rect(80, 140),
            foreground_pixels=11200,
        )


def test_stage2_adapt_mode_extracts_bounded_lets_and_attaches_target_image() -> None:
    repo_root = find_repo_root()
    corpus_dir = repo_root / "corpus"
    manifest = load_manifest(corpus_dir / "manifest.json")
    starter_fam = next(f for f in manifest.families if f.family_id == "conifer_pyramidal_fir")
    starter_src = (corpus_dir / starter_fam.path).read_text(encoding="utf-8")

    adapted_rp = (
        "let tier_step = 0.60;\n"
        "let trunk_w = 0.35;\n"
        "let crown_width = 2.50;\n"  # intentionally above starter max 2.0592 -> widens box cleanly
        "let new_lean = 12.0;\n"
        "let new_taper = 0.8;\n"
        "settings { derivations = 2; }\n"
        "axiom: !(trunk_w) F(tier_step) +(new_lean) F(crown_width * new_taper);\n"
    )
    client = MockModelClient([f"```rp\n{adapted_rp}```", "<ACCEPT/>"])
    target_png = _png_of_rect(100, 160)

    adapted = adapt_family_for_cmaes(
        client=client,
        starter_family=starter_fam,
        starter_source=starter_src,
        target_image_png=target_png,
        verifier=_FakeVerifier(),  # type: ignore[arg-type]
        repo_root=repo_root,
    )
    assert adapted.family_id == "conifer_pyramidal_fir_adapted"
    assert len(adapted.tunable_params) == 5
    assert adapted.tunable_params["crown_width"].max == 2.50
    assert adapted.tunable_params["new_lean"].min < 12.0 < adapted.tunable_params["new_lean"].max

    # Turn 1 user message received starter contact sheet + target reference image
    turn1_imgs = [p for p in client.calls[0].messages[1].parts if isinstance(p, ImagePart)]
    assert len(turn1_imgs) == 2
    assert turn1_imgs[1].data == target_png


class _FakeViewerWorker:
    """In-memory mock ViewerWorker rendering rectangles determined by `let w` / `let h` + camera."""

    def __init__(self, worker_id: int = 0) -> None:
        self.worker_id = worker_id
        self._loaded_source: str | None = None
        self._loaded_seed: int = 0
        self.call_log: list[tuple[int, str, str | None]] = []

    def _render_from_loaded(self, camera: str) -> bytes:
        assert self._loaded_source is not None
        lets = parse_top_level_lets(self._loaded_source)
        w_val = float(lets["w"].value or 1.0)
        h_val = float(lets["h"].value or 1.0)
        az_str, el_str, _ = camera.split(",")
        az = float(az_str) % 360.0
        el = float(el_str)
        # Rotate width with azimuth cos/sin so azimuth is genuinely observable
        az_rad = math.radians(az)
        seed_jitter = 1.0 + 0.02 * self._loaded_seed
        w_scale = 50.0 * w_val * (0.75 + 0.25 * math.cos(az_rad)) * seed_jitter
        h_scale = 50.0 * h_val * (1.0 - 0.3 * abs(math.sin(math.radians(el)))) * seed_jitter
        eff_w = max(20, int(round(w_scale)))
        eff_h = max(20, int(round(h_scale)))
        return _png_of_rect(eff_w, eff_h)

    def load(
        self,
        *,
        source: str | None = None,
        args: Sequence[str] = (),
        **_: Any,
    ) -> BatchResponse:
        assert source is not None
        self.call_log.append((self.worker_id, "load", None))
        lets = parse_top_level_lets(source)
        w_val = float(lets["w"].value or 1.0)
        if w_val > 2.9:
            return BatchResponse(exit_code=1, stdout="", stderr="RP0206: module budget exceeded")
        if w_val < 0.25:
            raise WorkerTimeoutError("load", 1.0)
        self._loaded_source = source
        self._loaded_seed = 0
        if "--seed" in args:
            idx = list(args).index("--seed")
            self._loaded_seed = int(args[idx + 1])
        return BatchResponse(exit_code=0, stdout="", stderr="")

    def silhouette(
        self,
        *,
        camera: str | None = "0,0,fit",
        stats: bool = False,
        **_: Any,
    ) -> BatchResponse:
        assert camera is not None
        self.call_log.append((self.worker_id, "silhouette", camera))
        assert self._loaded_source is not None
        lets = parse_top_level_lets(self._loaded_source)
        h_val = float(lets["h"].value or 1.0)
        png = _png_of_rect(2, 2) if h_val < 0.25 else self._render_from_loaded(camera)
        stdout = (
            json.dumps(
                {
                    "geometry": {
                        "height": h_val * 2.0,
                        "crown_width": float(lets["w"].value or 1.0) * 2.0,
                        "aspect_ratio": float(lets["w"].value or 1.0) / max(0.1, h_val),
                    }
                }
            )
            if stats
            else ""
        )
        return BatchResponse(exit_code=0, stdout=stdout, stderr="", png_bytes=png)

    def load_and_silhouette(
        self,
        *,
        source: str | None = None,
        load_args: Sequence[str] = (),
        camera: str | None = "0,0,fit",
        stats: bool = False,
        **_: Any,
    ) -> tuple[BatchResponse, BatchResponse | None]:
        lresp = self.load(source=source, args=load_args)
        if not lresp.ok:
            return lresp, None
        sresp = self.silhouette(camera=camera, stats=stats)
        return lresp, sresp


class _FakePool:
    """Synchronous deterministic fake ViewerWorkerPool preserving worker ownership semantics."""

    def __init__(self, n_workers: int = 2) -> None:
        self.workers = [_FakeViewerWorker(i) for i in range(n_workers)]
        self._rr = 0

    def submit(self, fn: Callable[[Any], Any]) -> Future[Any]:
        w = self.workers[self._rr % len(self.workers)]
        self._rr += 1
        fut: Future[Any] = Future()
        fut.set_result(fn(w))
        return fut

    def map(self, fn: Callable[[Any, Any], Any], items: Iterable[Any]) -> list[Any]:
        return [fn(self.workers[i % len(self.workers)], it) for i, it in enumerate(items)]

    def close(self) -> None:
        return None


def test_cmaes_engine_deterministic_and_handles_penalties_and_azimuth() -> None:
    base_src = "let w = 1.0;\nlet h = 1.0;\naxiom: F;\n"
    space = ParamSpace.from_mapping(
        {
            "w": TunableParamSpec(min=0.2, max=3.0, default=1.0, scale="linear", description="w"),
            "h": TunableParamSpec(min=0.2, max=3.0, default=1.0, scale="linear", description="h"),
        },
        optimize_azimuth=True,
    )
    # Target corresponding to w=2.2, h=1.8, az=180 deg -> eff_w = 50*2.2*0.5=55, eff_h=90
    target_png = _png_of_rect(55, 90)
    target = PreparedTarget.from_png(target_png)

    cfg = CmaesConfig(generations=8, popsize=12, cma_seed=7, workers=2)
    res1 = fit_family(
        family_id="rect_test",
        base_source=base_src,
        space=space,
        target=target,
        config=cfg,
        pool=_FakePool(2),  # type: ignore[arg-type]
    )
    res2 = fit_family(
        family_id="rect_test",
        base_source=base_src,
        space=space,
        target=target,
        config=cfg,
        pool=_FakePool(2),  # type: ignore[arg-type]
    )

    assert res1.best_loss == res2.best_loss
    assert res1.best_params == res2.best_params
    assert res1.best_azimuth_deg == res2.best_azimuth_deg
    assert res1.best_loss < res1.initial_breakdown.total
    assert res1.best_breakdown.canonical_iou > res1.initial_breakdown.canonical_iou
    assert math.isfinite(res1.best_loss)


def test_unseen_views_exclusive_worker_ownership_and_multi_seed_validation() -> None:
    gt_src = "let w = 2.0;\nlet h = 1.5;\naxiom: F;\n"
    fit_src = "let w = 2.0;\nlet h = 1.5;\naxiom: F;\n"
    pool = _FakePool(2)

    unseen = evaluate_unseen_views(
        gt_source=gt_src,
        fitted_source=fit_src,
        gt_azimuth_deg=40.0,
        fitted_azimuth_deg=40.0,
        pool=pool,  # type: ignore[arg-type]
    )
    assert len(unseen.views) == 3
    assert [v.name for v in unseen.views] == ["side_90", "iso_34", "top_down"]
    assert unseen.views[0].gt_camera == "130.0000,0.0000,fit"
    assert unseen.views[1].gt_camera == "75.0000,25.0000,fit"
    assert unseen.views[2].gt_camera == "40.0000,90.0000,fit"
    assert unseen.mean_canonical_iou == 1.0
    assert unseen.mean_loss == 0.0

    # All 8 commands (load + 3 views for GT, load + 3 views for fitted) ran on ONE worker!
    assert len(pool.workers[0].call_log) == 8
    assert len(pool.workers[1].call_log) == 0

    # Multi-seed stochastic validation across seeds 1..5
    target = PreparedTarget.from_png(_png_of_rect(100, 75))
    ms = validate_stochastic_seeds(
        source=fit_src,
        target=target,
        azimuth_deg=0.0,
        seeds=(1, 2, 3, 4, 5),
        pool=pool,  # type: ignore[arg-type]
    )
    assert ms.seeds == (1, 2, 3, 4, 5)
    assert len(ms.items) == 5
    assert 0.0 < ms.canonical_iou_mean <= 1.0
    assert ms.aspect_ratio_mean is not None and math.isclose(ms.aspect_ratio_mean, 2.0 / 1.5)
    assert ms.height_mean == 3.0
    assert ms.crown_width_mean == 4.0


def test_adversarial_selector_json_adapt_failure_timeout_reload_and_cli_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from rubberplant_ai.cli import main as cli_main
    from rubberplant_ai.cmaes import AdaptModeError

    repo_root = find_repo_root()
    corpus_dir = repo_root / "corpus"
    manifest = load_manifest(corpus_dir / "manifest.json")

    # 1. Huge integer (> float max), prose braces, trailing non-JSON fence, string "false"
    huge_int = "9" * 400
    tricky = (
        "Considering {crown_width} and {tier_step}, here is the selection:\n"
        "```json\n"
        '{"candidates": [{"family_id": "conifer_pyramidal_fir", '
        f'"confidence": {huge_int}, "warm_start": {{"tier_step": {huge_int}}}}}, '
        '"out_of_catalog": "false"}\n'
        "```\n"
        "And a trailing non-JSON note:\n"
        "```\nnot json at all\n```\n"
    )
    cands, out_of_cat, warns = parse_selection_response(tricky, manifest, top_k=1)
    assert [c.family_id for c in cands] == ["conifer_pyramidal_fir"]
    assert cands[0].confidence is None
    assert cands[0].warm_start == {}
    assert out_of_cat is False
    assert any("non-numeric" in w for w in warns)

    # Prose braces before inline JSON (no fences)
    inline_prose = (
        'Note on {unclosed or {brace}: {"candidates": [{"family_id": "palm_agave_rosette"}]}'
    )
    cands2, _, _ = parse_selection_response(inline_prose, manifest, top_k=1)
    assert cands2[0].family_id == "palm_agave_rosette"

    # 2. Adapt mode MUST reject broken `.rp` when all turns fail verification (best_valid_rp=None)
    class _AlwaysFailVerifier:
        def verify(self, *_: Any, **__: Any) -> VerificationResult:
            return VerificationResult(
                ok=False,
                status="compile_error",
                check_ok=False,
                stats_ok=False,
                render_ok=False,
                diagnostics=("RP0101 syntax error",),
            )

    starter_fam = next(f for f in manifest.families if f.family_id == "conifer_pyramidal_fir")
    starter_src = (corpus_dir / starter_fam.path).read_text(encoding="utf-8")
    broken = "```rp\nlet x = 1;\naxiom: ???;\n```"
    client_fail = MockModelClient([broken, broken, broken])
    with pytest.raises(AdaptModeError):
        adapt_family_for_cmaes(
            client=client_fail,
            starter_family=starter_fam,
            starter_source=starter_src,
            target_image_png=_png_of_rect(80, 140),
            verifier=_AlwaysFailVerifier(),  # type: ignore[arg-type]
            repo_root=repo_root,
        )

    # 3. Unseen-view evaluator reloads model after a WorkerTimeoutError on view 1
    class _TimeoutFirstViewWorker(_FakeViewerWorker):
        def __init__(self) -> None:
            super().__init__(0)
            self._timed_out_once = False

        def silhouette(self, *, camera: str | None = "0,0,fit", **kwargs: Any) -> BatchResponse:
            if not self._timed_out_once and camera and camera.startswith("90."):
                self._timed_out_once = True
                self._loaded_source = None  # Simulate subprocess kill wiping loaded model
                raise WorkerTimeoutError("silhouette", 3.0)
            assert self._loaded_source is not None, "worker must reload after timeout!"
            return super().silhouette(camera=camera, **kwargs)

    src = "let w = 1.5;\nlet h = 1.5;\naxiom: F;\n"
    w_to = _TimeoutFirstViewWorker()
    unseen = evaluate_unseen_views(
        gt_source=src,
        fitted_source=src,
        worker=w_to,  # type: ignore[arg-type]
    )
    assert unseen.views[0].breakdown.is_penalty
    assert not unseen.views[1].breakdown.is_penalty
    assert not unseen.views[2].breakdown.is_penalty

    # 4. CLI invalid args return exit code 1 + clean JSON error (never uncaught traceback)
    dummy_png = tmp_path / "dummy.png"
    dummy_png.write_bytes(_png_of_rect(40, 40))
    for bad_argv in (
        ["fit", str(dummy_png), "--family", "palm_agave_rosette", "--generations", "0", "--json"],
        ["fit", str(dummy_png), "--family", "palm_agave_rosette", "--cma-seed", "0", "--json"],
        ["fit", str(dummy_png), "--family", "palm_agave_rosette", "--sigma0", "nan", "--json"],
        ["fit", str(dummy_png), "--family", "palm_agave_rosette", "--workers", "99", "--json"],
        ["fit", str(dummy_png), "--family", "palm_agave_rosette", "--top-k", "0", "--json"],
        ["cmaes-eval", "--regime", "A", "--generations", "0", "--json"],
    ):
        rc = cli_main(bad_argv)
        assert rc == 1
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] is False and out["error"]

    # 5. fit_image rejects penalty-only fits instead of writing a failed fitted.rp
    from rubberplant_ai.cmaes import fit_image

    class _AlwaysPenaltyWorker:
        def load_and_silhouette(self, **_: Any) -> tuple[BatchResponse, BatchResponse | None]:
            return BatchResponse(exit_code=1, stdout="", stderr="RP0206: budget exceeded"), None

    class _AlwaysPenaltyPool(_FakePool):
        def __init__(self) -> None:
            self.workers = [_AlwaysPenaltyWorker()]  # type: ignore[list-item]
            self._rr = 0

    fail_out = tmp_path / "penalty_only_out"
    with pytest.raises(RuntimeError, match="death-penalty"):
        fit_image(
            target_image=_png_of_rect(80, 140),
            manifest=manifest,
            corpus_dir=corpus_dir,
            family_id="conifer_pyramidal_fir",
            raw_mask=True,
            cmaes_config=CmaesConfig(generations=1, popsize=4, workers=1),
            out_dir=fail_out,
            pool=_AlwaysPenaltyPool(),  # type: ignore[arg-type]
        )
    assert not (fail_out / "fitted.rp").exists()


