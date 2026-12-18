"""Offline unit and adversarial tests for frozen 4C CMA-ES targets & --targets-file."""

from __future__ import annotations

import io
import json
import math
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image

from rubberplant_ai.bench.schema import compute_text_sha256, load_starters_lock
from rubberplant_ai.bridge import BatchResponse, find_repo_root
from rubberplant_ai.cli import main as cli_main
from rubberplant_ai.clients import MockModelClient, ModelProfile, Pricing
from rubberplant_ai.cmaes import (
    CmaesConfig,
    build_catalog_thumbnail_sheets,
    build_cmaes_targets_set,
    load_cmaes_targets_file,
    run_cmaes_eval,
    validate_cmaes_targets,
)
from rubberplant_ai.corpus.let_params import parse_top_level_lets
from rubberplant_ai.corpus.schema import load_manifest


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


class _FakeEvalWorker:
    """In-memory fake ViewerWorker that renders deterministic silhouettes from top-level `let`s."""

    def __init__(self) -> None:
        self._loaded_source: str | None = None
        self.loaded_sources: list[str] = []
        self.cameras: list[str] = []

    def _render(self, camera: str) -> bytes:
        assert self._loaded_source is not None
        lets = parse_top_level_lets(self._loaded_source)
        vals = [float(decl.value) for decl in lets.values() if decl.value is not None]
        s1 = vals[0] if vals else 1.0
        s2 = vals[1] if len(vals) > 1 else 1.0
        az_str, el_str, _ = camera.split(",")
        az = float(az_str) % 360.0
        el = float(el_str)
        w_raw = 60.0 + 35.0 * abs(math.sin(s1)) + 20.0 * math.cos(math.radians(az))
        h_raw = 70.0 + 35.0 * abs(math.cos(s2)) * (1.0 - 0.2 * abs(math.sin(math.radians(el))))
        w = max(24, min(200, int(round(w_raw))))
        h = max(24, min(200, int(round(h_raw))))
        return _png_of_rect(w, h)

    def load(self, *, source: str | None = None, **_: Any) -> BatchResponse:
        assert source is not None
        self._loaded_source = source
        self.loaded_sources.append(source)
        return BatchResponse(exit_code=0, stdout="", stderr="")

    def silhouette(self, *, camera: str | None = "0,0,fit", **_: Any) -> BatchResponse:
        assert camera is not None
        self.cameras.append(camera)
        return BatchResponse(exit_code=0, stdout="", stderr="", png_bytes=self._render(camera))

    def contact_sheet(self, **_: Any) -> BatchResponse:
        return BatchResponse(exit_code=0, stdout="", stderr="", png_bytes=_png_of_rect(90, 120))

    def load_and_silhouette(
        self,
        *,
        source: str | None = None,
        camera: str | None = "0,0,fit",
        **_: Any,
    ) -> tuple[BatchResponse, BatchResponse | None]:
        lr = self.load(source=source)
        sr = self.silhouette(camera=camera)
        return lr, sr


class _FakeEvalPool:
    def __init__(self) -> None:
        self.worker = _FakeEvalWorker()

    def submit(self, fn: Callable[[Any], Any]) -> Future[Any]:
        fut: Future[Any] = Future()
        fut.set_result(fn(self.worker))
        return fut

    def map(self, fn: Callable[[Any, Any], Any], items: Iterable[Any]) -> list[Any]:
        return [fn(self.worker, it) for it in items]

    def load_and_silhouette(self, **kwargs: Any) -> Future[Any]:
        fut: Future[Any] = Future()
        fut.set_result(self.worker.load_and_silhouette(**kwargs))
        return fut

    def close(self) -> None:
        return None


def test_committed_v2_cmaes_targets_and_catalog_sheets_integrity() -> None:
    repo_root = find_repo_root()
    manifest = load_manifest(repo_root / "corpus" / "manifest.json")
    lock = load_starters_lock(repo_root / "benchmarks" / "v2" / "starters.lock.json")
    cmaes_dir = repo_root / "benchmarks" / "v2" / "cmaes"

    val_ts, val_sha = load_cmaes_targets_file(cmaes_dir / "targets.val.v2.json")
    test_ts, test_sha = load_cmaes_targets_file(cmaes_dir / "targets.test.v2.json")
    assert len(val_sha) == 64 and len(test_sha) == 64 and val_sha != test_sha

    val_resolved = validate_cmaes_targets(
        val_ts, manifest=manifest, repo_root=repo_root, starters_lock=lock
    )
    test_resolved = validate_cmaes_targets(
        test_ts, manifest=manifest, repo_root=repo_root, starters_lock=lock
    )

    manifest_val_ids = {f.family_id for f in manifest.families if f.split == "val"}
    manifest_test_ids = {f.family_id for f in manifest.families if f.split == "test"}
    assert {r.family.family_id for r in val_resolved} == manifest_val_ids
    assert {r.family.family_id for r in test_resolved} == manifest_test_ids
    assert len(val_resolved) == 11 and len(test_resolved) == 11
    assert val_ts.eval_seed == 1337 and test_ts.eval_seed == 2026

    # Zero overlap between val and test target starters or families
    val_paths = {r.target.starter_path for r in val_resolved}
    test_paths = {r.target.starter_path for r in test_resolved}
    assert not (val_paths & test_paths)

    # Deterministic regeneration matches committed manifests exactly
    regen_val = build_cmaes_targets_set(
        manifest=manifest, split="val", eval_seed=1337, starters_lock=lock, repo_root=repo_root
    )
    regen_test = build_cmaes_targets_set(
        manifest=manifest, split="test", eval_seed=2026, starters_lock=lock, repo_root=repo_root
    )
    assert regen_val.model_dump() == val_ts.model_dump()
    assert regen_test.model_dump() == test_ts.model_dump()

    # Catalog thumbnail overview sheets exist and are valid PNGs
    for idx in (1, 2):
        sp = cmaes_dir / f"catalog_sheet_{idx}.png"
        assert sp.is_file()
        with Image.open(sp) as im:
            assert im.format == "PNG"
            assert im.size[0] >= 1000 and im.size[1] >= 1000

    # Committed compact 4C baselines match frozen target digests and 11/11 coverage
    baselines_dir = cmaes_dir / "baselines"
    for fname, expected_split, expected_tsha in (
        ("val_regime_a.json", "val", val_sha),
        ("test_regime_a.json", "test", test_sha),
        ("test_regime_b.json", "test", test_sha),
        ("test_regime_c_neon.json", "test", test_sha),
        ("test_regime_c_hydrogen.json", "test", test_sha),
    ):
        bp = baselines_dir / fname
        assert bp.is_file(), f"missing committed baseline {bp}"
        bdata = json.loads(bp.read_text(encoding="utf-8"))
        assert bdata["summary"]["split"] == expected_split
        assert bdata["summary"]["targets_sha256"] == expected_tsha
        assert bdata["summary"]["item_count"] == 11
        assert bdata["summary"]["succeeded"] == 11
        assert len(bdata["items"]) == 11


def test_cmaes_targets_adversarial_validation_failures(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    manifest = load_manifest(repo_root / "corpus" / "manifest.json")
    base_data = json.loads(
        (repo_root / "benchmarks" / "v2" / "cmaes" / "targets.test.v2.json").read_text(
            encoding="utf-8"
        )
    )

    def _write(name: str, payload: Any) -> Path:
        p = tmp_path / name
        p.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8", newline="\n")
        return p

    # 1. Tampered starter_sha256 fails closed
    bad_sha = json.loads(json.dumps(base_data))
    bad_sha["targets"][0]["starter_sha256"] = "0" * 64
    ts, _ = load_cmaes_targets_file(_write("bad_sha.json", bad_sha))
    with pytest.raises(ValueError, match="sha256 mismatch"):
        validate_cmaes_targets(ts, manifest=manifest, repo_root=repo_root)

    # 2. Out-of-bounds gt_params fails closed
    bad_box = json.loads(json.dumps(base_data))
    first_key = next(iter(bad_box["targets"][0]["gt_params"].keys()))
    bad_box["targets"][0]["gt_params"][first_key] = 999999.0
    ts, _ = load_cmaes_targets_file(_write("bad_box.json", bad_box))
    with pytest.raises(ValueError, match="outside"):
        validate_cmaes_targets(ts, manifest=manifest, repo_root=repo_root)

    # 3. Missing gt_params key fails closed
    bad_missing = json.loads(json.dumps(base_data))
    del bad_missing["targets"][0]["gt_params"][first_key]
    ts, _ = load_cmaes_targets_file(_write("bad_missing.json", bad_missing))
    with pytest.raises(ValueError, match="keys mismatch"):
        validate_cmaes_targets(ts, manifest=manifest, repo_root=repo_root)

    # 4. Path traversal in starter_path rejected at schema load
    bad_path = json.loads(json.dumps(base_data))
    bad_path["targets"][0]["starter_path"] = "../outside.rp"
    with pytest.raises(ValueError, match="repo-relative"):
        load_cmaes_targets_file(_write("bad_path.json", bad_path))

    # 5. Non-finite JSON constant (NaN) and duplicate keys rejected
    nan_file = tmp_path / "nan.json"
    nan_file.write_text(
        json.dumps(base_data).replace(
            f'"eval_seed": {base_data["eval_seed"]}', '"eval_seed": NaN'
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="non-finite"):
        load_cmaes_targets_file(nan_file)

    dup_file = tmp_path / "dup.json"
    dup_file.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_cmaes_targets_file(dup_file)

    # 6. Duplicate item_id rejected
    dup_item = json.loads(json.dumps(base_data))
    dup_item["targets"][1]["item_id"] = dup_item["targets"][0]["item_id"]
    with pytest.raises(ValueError, match="duplicate item_id"):
        load_cmaes_targets_file(_write("dup_item.json", dup_item))

    # 7. Bool in gt_params or gt_azimuth_deg >= 360 rejected
    bad_bool = json.loads(json.dumps(base_data))
    bad_bool["targets"][0]["gt_params"][first_key] = True
    with pytest.raises(ValueError, match="finite number"):
        load_cmaes_targets_file(_write("bad_bool.json", bad_bool))

    bad_az = json.loads(json.dumps(base_data))
    bad_az["targets"][0]["gt_azimuth_deg"] = 360.0
    with pytest.raises(ValueError, match="in \\[0, 360\\)"):
        load_cmaes_targets_file(_write("bad_az.json", bad_az))

    # 8. P1/P2/P3 adversarial checks: mutable corpus path, dot/case-bypass path, huge int overflow,
    # trailing newline SHA, out-of-range engine_seed, bool schema_version, missing numeric let.
    bad_mutable = json.loads(json.dumps(base_data))
    fid0 = bad_mutable["targets"][0]["family_id"]
    bad_mutable["targets"][0]["starter_path"] = f"corpus/archetypes/{fid0}.rp"
    ts, _ = load_cmaes_targets_file(_write("bad_mutable.json", bad_mutable))
    with pytest.raises(ValueError, match="benchmarks/v2/starters/full/"):
        validate_cmaes_targets(ts, manifest=manifest, repo_root=repo_root)

    bad_dot = json.loads(json.dumps(base_data))
    bad_dot["targets"][0]["starter_path"] = "./" + bad_dot["targets"][0]["starter_path"]
    with pytest.raises(ValueError, match="canonical repo-relative"):
        load_cmaes_targets_file(_write("bad_dot.json", bad_dot))

    huge_file = tmp_path / "huge.json"
    huge_file.write_text(
        json.dumps(base_data).replace(
            f'"gt_azimuth_deg": {base_data["targets"][0]["gt_azimuth_deg"]}',
            f'"gt_azimuth_deg": {"9" * 400}',
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="overflows float"):
        load_cmaes_targets_file(huge_file)

    bad_sha_nl = json.loads(json.dumps(base_data))
    bad_sha_nl["targets"][0]["starter_sha256"] += "\n"
    with pytest.raises(ValueError, match="64 lowercase hex"):
        load_cmaes_targets_file(_write("bad_sha_nl.json", bad_sha_nl))

    bad_seed = json.loads(json.dumps(base_data))
    bad_seed["targets"][0]["engine_seed"] = 10**20
    with pytest.raises(ValueError, match="engine_seed"):
        load_cmaes_targets_file(_write("bad_seed.json", bad_seed))

    bad_schema_bool = json.loads(json.dumps(base_data))
    bad_schema_bool["schema_version"] = True
    with pytest.raises(ValueError, match="schema_version"):
        load_cmaes_targets_file(_write("bad_schema_bool.json", bad_schema_bool))

    # Starter missing required numeric-literal `let` fails upfront in validate_cmaes_targets
    sb = tmp_path / "sb_missing_let"
    (sb / "benchmarks" / "v2" / "starters" / "full").mkdir(parents=True)
    bad_rp = sb / "benchmarks" / "v2" / "starters" / "full" / f"{fid0}.rp"
    bad_src = "settings { derivations = 1; }\naxiom: F(1);\n"
    bad_rp.write_text(bad_src, encoding="utf-8", newline="\n")
    bad_let_payload = {
        "schema_version": 1,
        "benchmark_version": 2,
        "split": "test",
        "corpus_split_version": manifest.split_version,
        "eval_seed": 2026,
        "targets": [
            {
                **base_data["targets"][0],
                "starter_sha256": compute_text_sha256(bad_src),
            }
        ],
    }
    ts_let, _ = load_cmaes_targets_file(_write("bad_let.json", bad_let_payload))
    with pytest.raises(ValueError, match="missing numeric-literal"):
        validate_cmaes_targets(ts_let, manifest=manifest, repo_root=sb)


def test_run_cmaes_eval_targets_file_regimes_a_b_c_and_cli_guards(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = find_repo_root()
    test_targets_path = repo_root / "benchmarks" / "v2" / "cmaes" / "targets.test.v2.json"
    ts, expected_sha = load_cmaes_targets_file(test_targets_path)
    first_target = ts.targets[0]

    # Create a custom sentinel frozen starter inside a sandbox repo_root to prove fit_image
    # uses the frozen starter override rather than mutable corpus/archetypes/.
    sandbox_root = tmp_path / "repo"
    corpus_dir = sandbox_root / "corpus"
    (corpus_dir / "archetypes").mkdir(parents=True)
    frozen_dir = sandbox_root / "benchmarks" / "v2" / "starters" / "full"
    frozen_dir.mkdir(parents=True)

    real_manifest = json.loads(
        (repo_root / "corpus" / "manifest.json").read_text(encoding="utf-8")
    )
    (corpus_dir / "manifest.json").write_text(json.dumps(real_manifest), encoding="utf-8")
    fam_entry = next(
        f for f in real_manifest["families"] if f["family_id"] == first_target.family_id
    )
    real_src = (repo_root / first_target.starter_path).read_text(encoding="utf-8")
    frozen_src = "(* FROZEN_SENTINEL *)\n" + real_src
    corpus_src = "(* MUTATED_CORPUS_SHOULD_NOT_BE_USED *)\n" + real_src
    frozen_rp = frozen_dir / f"{first_target.family_id}.rp"
    frozen_rp.write_text(frozen_src, encoding="utf-8", newline="\n")
    (corpus_dir / fam_entry["path"]).write_text(corpus_src, encoding="utf-8", newline="\n")

    sandbox_targets = tmp_path / "targets.sandbox.json"
    sandbox_payload = {
        "schema_version": 1,
        "benchmark_version": 2,
        "split": "test",
        "corpus_split_version": real_manifest["split_version"],
        "eval_seed": 2026,
        "targets": [
            {
                **first_target.model_dump(mode="json"),
                "starter_sha256": compute_text_sha256(frozen_src),
            }
        ],
    }
    sandbox_targets.write_text(
        json.dumps(sandbox_payload, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    cfg = CmaesConfig(generations=2, popsize=4, cma_seed=42, workers=1)

    # Regime A: forces GT azimuth 0.0 deg & uses frozen starter
    pool_a = _FakeEvalPool()
    rep_a = run_cmaes_eval(
        regime="A",
        run_dir=tmp_path / "run_a",
        manifest_path=corpus_dir / "manifest.json",
        corpus_dir=corpus_dir,
        targets_file=sandbox_targets,
        cmaes_config=cfg,
        eval_unseen_views_flag=False,
        validate_stochastic=False,
        pool=pool_a,  # type: ignore[arg-type]
        repo_root=sandbox_root,
    )
    assert rep_a.summary["succeeded"] == 1
    assert rep_a.items[0].gt_azimuth_deg == 0.0
    assert rep_a.summary["targets_sha256"]
    assert all("FROZEN_SENTINEL" in s for s in pool_a.worker.loaded_sources)
    assert not any("MUTATED_CORPUS" in s for s in pool_a.worker.loaded_sources)

    # Regime B: uses frozen non-zero gt_azimuth_deg and optimizes azimuth
    pool_b = _FakeEvalPool()
    rep_b = run_cmaes_eval(
        regime="B",
        run_dir=tmp_path / "run_b",
        manifest_path=corpus_dir / "manifest.json",
        corpus_dir=corpus_dir,
        targets_file=sandbox_targets,
        cmaes_config=cfg,
        eval_unseen_views_flag=False,
        validate_stochastic=False,
        pool=pool_b,  # type: ignore[arg-type]
        repo_root=sandbox_root,
    )
    assert rep_b.items[0].gt_azimuth_deg == first_target.gt_azimuth_deg
    assert pool_b.worker.cameras[0].startswith(f"{first_target.gt_azimuth_deg:.4f},")

    # Regime C: VLM selector picks frozen family and fit_image uses frozen starter override
    pool_c = _FakeEvalPool()
    vlm_resp = json.dumps(
        {
            "candidates": [
                {
                    "family_id": first_target.family_id,
                    "confidence": 0.95,
                    "rationale": "Exact silhouette match",
                    "camera_hint": {"azimuth_deg": 100.0, "elevation_deg": 0.0},
                }
            ],
            "out_of_catalog": False,
        }
    )
    client = MockModelClient(
        [vlm_resp],
        profile=ModelProfile(
            provider="mock",
            provider_alias="mock",
            model="mock-vlm",
            pricing=Pricing(input_per_million_usd=1.0, output_per_million_usd=2.0),
        ),
    )
    rep_c = run_cmaes_eval(
        regime="C",
        run_dir=tmp_path / "run_c",
        manifest_path=corpus_dir / "manifest.json",
        corpus_dir=corpus_dir,
        targets_file=sandbox_targets,
        client=client,
        top_k=1,
        cmaes_config=cfg,
        eval_unseen_views_flag=False,
        validate_stochastic=False,
        pool=pool_c,  # type: ignore[arg-type]
        repo_root=sandbox_root,
    )
    assert rep_c.items[0].vlm_top1_hit is True
    assert rep_c.items[0].vlm_topk_hit is True
    assert all("FROZEN_SENTINEL" in s for s in pool_c.worker.loaded_sources)
    em = json.loads((tmp_path / "run_c" / "eval_manifest.json").read_text(encoding="utf-8"))
    assert em["targets_sha256"] and em["split"] == "test"

    # Verify explicit split/eval_seed/partial-family mismatches fail closed in Python API
    with pytest.raises(ValueError, match="disagrees with targets file split"):
        run_cmaes_eval(
            regime="A",
            run_dir=tmp_path / "bad_split",
            manifest_path=corpus_dir / "manifest.json",
            corpus_dir=corpus_dir,
            split="val",
            targets_file=sandbox_targets,
            cmaes_config=cfg,
            pool=pool_a,  # type: ignore[arg-type]
            repo_root=sandbox_root,
        )
    with pytest.raises(ValueError, match="disagrees with targets file eval_seed"):
        run_cmaes_eval(
            regime="A",
            run_dir=tmp_path / "bad_seed",
            manifest_path=corpus_dir / "manifest.json",
            corpus_dir=corpus_dir,
            eval_seed=9999,
            targets_file=sandbox_targets,
            cmaes_config=cfg,
            pool=pool_a,  # type: ignore[arg-type]
            repo_root=sandbox_root,
        )
    with pytest.raises(ValueError, match="not present in"):
        run_cmaes_eval(
            regime="A",
            run_dir=tmp_path / "bad_partial_fam",
            manifest_path=corpus_dir / "manifest.json",
            corpus_dir=corpus_dir,
            family_ids=[first_target.family_id, "palm_dragon_tree"],
            targets_file=sandbox_targets,
            cmaes_config=cfg,
            pool=pool_a,  # type: ignore[arg-type]
            repo_root=sandbox_root,
        )

    # Verify real CLI guards fail cleanly with exact error text EVEN with GEMINI_API_KEY unset
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    for bad_argv, expected_substr in (
        (
            [
                "cmaes-eval",
                "--regime",
                "real",
                "--real-dir",
                str(tmp_path),
                "--targets-file",
                str(test_targets_path),
                "--json",
            ],
            "cannot be combined with regime='real'",
        ),
        (
            [
                "cmaes-eval",
                "--regime",
                "A",
                "--split",
                "val",
                "--targets-file",
                str(test_targets_path),
                "--json",
            ],
            "disagrees with targets file split",
        ),
        (
            [
                "cmaes-eval",
                "--regime",
                "C",
                "--eval-seed",
                "9999",
                "--targets-file",
                str(test_targets_path),
                "--json",
            ],
            "disagrees with targets file eval_seed",
        ),
        (
            [
                "cmaes-eval",
                "--regime",
                "A",
                "--targets-file",
                str(test_targets_path),
                "--targets-per-family",
                "2",
                "--json",
            ],
            "requires targets_per_family=1",
        ),
    ):
        rc = cli_main(bad_argv)
        assert rc == 1
        err_obj = json.loads(capsys.readouterr().out)
        assert err_obj["ok"] is False
        assert expected_substr in err_obj["error"]

    # Also test build_catalog_thumbnail_sheets cleanly on a tiny subset into tmp_path
    sheet_paths = build_catalog_thumbnail_sheets(
        load_manifest(repo_root / "corpus" / "manifest.json"),
        gallery_4pov_dir=repo_root / "corpus" / "gallery" / "4pov",
        out_dir=tmp_path / "sheets",
        cols=6,
        rows=6,
        tile_size=64,
    )
    assert len(sheet_paths) == 2
    assert all(p.is_file() for p in sheet_paths)
    assert len(expected_sha) == 64
