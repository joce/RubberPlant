"""Adversarial evaluator self-tests, zero-leakage gate, and end-to-end bench/gallery tests."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from rubberplant_ai.agent import AgentConfig, BatchVerificationBackend, load_prompt_pack
from rubberplant_ai.bench import (
    BenchmarkSuite,
    BranchOrderGrowthAssertion,
    EditPreservationAssertion,
    StartersLock,
    check_token_usage,
    evaluate_assertions,
    generate_bench_gallery,
    inject_axiom_prefix,
    load_benchmark_suite,
    load_starters_lock,
    prewarm_starter_silhouettes,
    resolve_metric,
    run_benchmark,
    strip_comments_and_strings,
    validate_benchmark_suites,
)
from rubberplant_ai.bench.assertions import (
    _eval_branch_order_growth,
    _eval_edit_preservation,
)
from rubberplant_ai.bench.silhouette import (
    fit_distance,
    mask_iou_diff,
    measure_band_widths,
    shared_camera_distance,
)
from rubberplant_ai.bridge import DEFAULT_BUDGET, CliWorker, ViewerWorker, find_repo_root
from rubberplant_ai.clients import MockModelClient, ModelProfile


def _load_task(repo_root: Path, suite_file: str, task_id: str, *, version: int = 1) -> Any:
    suite = load_benchmark_suite(repo_root / "benchmarks" / f"v{version}" / suite_file)
    for t in suite.tasks:
        if t.id == task_id:
            return t
    raise KeyError(f"task {task_id!r} not found in v{version}/{suite_file}")


def _eval_candidate(
    task: Any,
    candidate_source: str,
    *,
    cli: CliWorker,
    viewer: ViewerWorker,
    repo_root: Path,
) -> tuple[Any, list[Any]]:
    backend = BatchVerificationBackend(cli, viewer)
    base_dir = (repo_root / task.base_dir).resolve()

    starter_source: str | None = None
    starter_stats: dict[str, Any] | None = None
    starter_cache = None
    if task.starter_path is not None:
        starter_source = (repo_root / task.starter_path).resolve().read_text(encoding="utf-8")
        s_verif = backend.verify(
            starter_source,
            base_dir=base_dir,
            seed=task.seed,
            budget=DEFAULT_BUDGET,
            contact_sheet_size=512,
        )
        assert s_verif.ok and s_verif.stats is not None
        starter_stats = s_verif.stats
        starter_cache = prewarm_starter_silhouettes(
            task,
            starter_source=starter_source,
            starter_stats=starter_stats,
            base_dir=base_dir,
            viewer=viewer,
            budget=DEFAULT_BUDGET,
        )

    c_verif = backend.verify(
        candidate_source,
        base_dir=base_dir,
        seed=task.seed,
        budget=DEFAULT_BUDGET,
        contact_sheet_size=512,
    )
    assert c_verif.ok and c_verif.stats is not None, (
        f"test fixture {task.id!r} failed verification ({c_verif.status}): {c_verif.diagnostics}"
    )

    outcomes = evaluate_assertions(
        task,
        candidate_source=candidate_source,
        candidate_stats=c_verif.stats,
        base_dir=base_dir,
        cli=cli,
        viewer=viewer,
        budget=DEFAULT_BUDGET,
        starter_source=starter_source,
        starter_stats=starter_stats,
        starter_cache=starter_cache,
    )
    return c_verif, outcomes


# ---------------------------------------------------------------------------
# Pure offline unit tests (schema, source analysis, silhouette math, gallery)
# ---------------------------------------------------------------------------


def test_schema_rejects_invalid_tasks_and_nan() -> None:
    with pytest.raises(ValueError, match="requires non-empty starter_path"):
        BenchmarkSuite.model_validate(
            {
                "version": 1,
                "suite": "custom",
                "tasks": [
                    {
                        "id": "bad_edit",
                        "category": "param_edit",
                        "starter_path": None,
                        "base_dir": "examples",
                        "instruction": "Edit",
                        "assertions": [
                            {"kind": "stats_range", "metric": "geometry.height", "min": 1.0}
                        ],
                    }
                ],
            }
        )

    with pytest.raises(ValueError, match="base_dir='examples'"):
        BenchmarkSuite.model_validate(
            {
                "version": 1,
                "suite": "custom",
                "tasks": [
                    {
                        "id": "bad_gen",
                        "category": "generation",
                        "starter_path": None,
                        "base_dir": "corpus/archetypes",
                        "instruction": "Gen",
                        "assertions": [
                            {"kind": "stats_range", "metric": "geometry.height", "min": 1.0}
                        ],
                    }
                ],
            }
        )

    with pytest.raises(ValueError, match="must be finite"):
        BenchmarkSuite.model_validate(
            {
                "version": 1,
                "suite": "custom",
                "tasks": [
                    {
                        "id": "bad_nan",
                        "category": "generation",
                        "starter_path": None,
                        "base_dir": "examples",
                        "instruction": "Gen",
                        "assertions": [
                            {
                                "kind": "stats_range",
                                "metric": "geometry.height",
                                "min": float("nan"),
                            }
                        ],
                    }
                ],
            }
        )

    with pytest.raises(ValueError, match="min_populated_orders must be >= 1"):
        BenchmarkSuite.model_validate(
            {
                "version": 1,
                "suite": "custom",
                "tasks": [
                    {
                        "id": "bad_bo",
                        "category": "generation",
                        "starter_path": None,
                        "base_dir": "examples",
                        "instruction": "Gen",
                        "assertions": [
                            {"kind": "branch_order_growth", "min_populated_orders": 0}
                        ],
                    }
                ],
            }
        )


def test_source_analysis_strips_comments_strings_and_detects_unused_tokens() -> None:
    src = (
        "(* ?P(x, y, z) fn fake(t) = t; *)\n"
        'include S = "surfaces/fn_leaf.s";\n'
        "fn unused_helper(t) = t * 2;\n"
        "axiom: ?P(0, 0, 0) A;\n"
        "A -> !(0.1) F(1);\n"
        "?P(_, _, _) -> empty;\n"
    )
    stripped = strip_comments_and_strings(src)
    assert "fake" not in stripped
    assert "fn_leaf" not in stripped
    assert stripped.count("\n") == src.count("\n")

    ok_fn, _ = check_token_usage(src, "fn", stats=None, require_used=True)
    assert not ok_fn

    ok_qp, _ = check_token_usage(src, "?P", stats=None, require_used=True)
    assert not ok_qp

    # Guarded `as` rule and single-pass `as` chain semantics
    guarded_as = (
        "axiom: L(1);\n"
        "L(x) -> L(x);\n"
        "L(x) : when x > 0 as '(2) StartGC !(0.1) F(1) !(0) F(0.2) EndGC "
        "else as '(1) F(0.5);\n"
    )
    ok_as, _ = check_token_usage(guarded_as, "as", stats=None, require_used=True)
    ok_gc, _ = check_token_usage(guarded_as, "StartGC", stats=None, require_used=True)
    assert ok_as and ok_gc

    # Single-pass `as`: A as B; B as StartGC; must NOT treat `B` as derived by `A as B`
    chained_as = "axiom: A;\nA -> A;\nA as B;\nB as StartGC !(0.1) F(1) EndGC;\n"
    ok_chain_gc, _ = check_token_usage(chained_as, "StartGC", stats=None, require_used=True)
    assert not ok_chain_gc

    # `?P` consumed in production right context or `as` left context is valid
    right_ctx_qp = (
        "axiom: A ?P(0, 0, 0);\n"
        "A > ?P(x, y, z) : when y >= 0 -> !(0.1) F(1) else -> empty;\n"
        "?P(_, _, _) -> empty;\n"
    )
    ok_rctx, _ = check_token_usage(right_ctx_qp, "?P", stats=None, require_used=True)
    assert ok_rctx

    as_lctx_qp = (
        "axiom: ?P(0, 0, 0) Leaf;\n"
        "Leaf -> Leaf;\n"
        "?P(x, y, z) < Leaf : when y > 0.5 as '(1) F(1) else as '(1) F(0.2);\n"
        "?P(_, _, _) -> empty;\n"
    )
    ok_aslctx, _ = check_token_usage(as_lctx_qp, "?P", stats=None, require_used=True)
    assert ok_aslctx

    # Consumed symbol with dormant `as` rule must FAIL when stats show it does not survive
    consumed_as = "settings { derivations = 1; }\naxiom: A;\nA -> !(0.1) F(1);\nA as !(0.2) F(2);\n"
    consumed_stats = {
        "derivation": {
            "steps": 1,
            "rule_firings": [{"line": 3, "predecessor": "A", "arity": 0, "count": 1}],
        }
    }
    ok_consumed_as, _ = check_token_usage(
        consumed_as, "as", stats=consumed_stats, require_used=True
    )
    assert not ok_consumed_as

    injected = inject_axiom_prefix("(* axiom: fake *)\naxiom: F(1);\n", "f(2.0)")
    assert "(* axiom: fake *)\naxiom: f(2.0) F(1);" in injected


def test_silhouette_math_invariants() -> None:
    d_tall = fit_distance([2.0, 10.0, 2.0], 0.0, 0.0)
    d_wide = fit_distance([10.0, 2.0, 2.0], 0.0, 0.0)
    assert abs(d_tall - d_wide) < 1e-9
    d_shared = shared_camera_distance([4.0, 8.0, 4.0], [(0.0, 0.0), (90.0, 0.0)], camera_margin=2.2)
    assert d_shared > 2.0 * fit_distance([4.0, 8.0, 4.0], 0.0, 0.0)

    mask = np.zeros((100, 100), dtype=bool)
    mask[20:80, 30:70] = True
    widths = measure_band_widths(mask, [(0.2, 0.8)], spread_metric="p90_p10")
    assert 30.0 <= widths[0] <= 40.0
    assert mask_iou_diff(mask, mask) == 0.0

    tiny = np.zeros((100, 100), dtype=bool)
    tiny[50, 50] = True
    assert measure_band_widths(tiny, [(0.2, 0.8)]) == [0.0]


def test_gallery_escapes_untrusted_html_and_embeds_images(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    art = run_dir / "artifacts" / "t1"
    art.mkdir(parents=True)
    # 1x1 PNG
    png_bytes = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
        b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    (art / "final.png").write_bytes(png_bytes)

    (run_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "benchmark": {"suite": "smoke", "sha256": "abc"},
                "model": {"model": "</script><img src=x onerror=alert(1)>", "provider": "mock"},
                "git": {"sha": "deadbeef"},
                "prompt_pack": {"sha256": "cafebabe"},
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "summary.json").write_text(
        json.dumps({"suite": "smoke", "overall": {"task_count": 1}, "by_category": {}}),
        encoding="utf-8",
    )
    (run_dir / "results.jsonl").write_text(
        json.dumps(
            {
                "task_id": "t1",
                "category": "generation",
                "instruction": "<script>alert(1)</script>",
                "final_status": "accepted",
                "compile_at_1": True,
                "compile_at_3": True,
                "zero_warning": True,
                "budget_pass": True,
                "render_pass": True,
                "constraint_pass_all": True,
                "constraint_pass_rate": 1.0,
                "unexercised_rules_count": 0,
                "assertions": [
                    {"kind": "stats_range", "role": "target", "passed": True, "summary": "ok"}
                ],
                "final_png_rel": "artifacts/t1/final.png",
                "final_rp": "axiom: F;",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    out_html = generate_bench_gallery(run_dir, embed_images=True)
    html_text = out_html.read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html_text
    assert "</script><img src=x" not in html_text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_text
    assert "data:image/png;base64," in html_text
    assert "human_scores.json" in html_text

    # Separate runs with identical suite/model/benchmark hash must get distinct storage keys
    run_dir2 = tmp_path / "run2"
    run_dir2.mkdir()
    (run_dir2 / "run_manifest.json").write_text(
        json.dumps(
            {
                "created_at_utc": "2026-12-01T00:00:00Z",
                "benchmark": {"suite": "smoke", "sha256": "abc"},
                "model": {"model": "</script><img src=x onerror=alert(1)>", "provider": "mock"},
                "git": {"sha": "deadbeef"},
                "prompt_pack": {"sha256": "cafebabe"},
            }
        ),
        encoding="utf-8",
    )
    (run_dir2 / "summary.json").write_text(
        json.dumps({"suite": "smoke", "overall": {"task_count": 1}, "by_category": {}}),
        encoding="utf-8",
    )
    (run_dir2 / "results.jsonl").write_text(
        (run_dir / "results.jsonl").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    html2 = generate_bench_gallery(run_dir2, embed_images=False).read_text(encoding="utf-8")
    m1 = re.search(r'<script id="bench-meta" type="application/json">(.*?)</script>', html_text)
    m2 = re.search(r'<script id="bench-meta" type="application/json">(.*?)</script>', html2)
    assert m1 is not None and m2 is not None
    meta1 = json.loads(m1.group(1))
    meta2 = json.loads(m2.group(1))
    assert meta1["storage_key"] != meta2["storage_key"]


def test_v2_evaluator_axial_segment_count_max_root_order_and_trunk_base() -> None:
    # 1. geometry.axial_segment_count virtual metric sums branch_order[*].segment_count
    assert resolve_metric({}, "geometry.axial_segment_count") is None
    assert resolve_metric({"geometry": {}}, "geometry.axial_segment_count") is None
    gc_only_stats = {
        "geometry": {
            "segment_count": 0,
            "gc_count": 4,
            "total_segment_length": 12.5,
            "height": 4.0,
            "crown_width": 2.0,
            "bbox": {"min": [-1.0, 0.0, -1.0], "max": [1.0, 4.0, 1.0], "extent": [2.0, 4.0, 2.0]},
            "branch_order": [
                {"order": 0, "segment_count": 0, "polygon_count": 0, "total_length": 0.0},
                {"order": 1, "segment_count": 1, "polygon_count": 0, "total_length": 4.5},
                {"order": 2, "segment_count": 14, "polygon_count": 0, "total_length": 8.0},
            ],
        }
    }
    assert resolve_metric(gc_only_stats, "geometry.axial_segment_count") == 15.0

    # Bool values in branch_order must be ignored, not coerced to 1
    bool_stats = {
        "geometry": {
            "branch_order": [
                {"order": 0, "segment_count": True, "total_length": 1.0},
                {"order": 1, "segment_count": 5, "total_length": 2.0},
            ]
        }
    }
    assert resolve_metric(bool_stats, "geometry.axial_segment_count") == 5.0

    # 2. BranchOrderGrowthAssertion schema rejects negative / bool / conflicting flags
    with pytest.raises(ValueError, match="max_root_order"):
        BranchOrderGrowthAssertion(max_root_order=-1, require_order0_populated=False)
    with pytest.raises(ValueError, match="max_root_order"):
        BranchOrderGrowthAssertion(max_root_order=True, require_order0_populated=False)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="conflicts with require_order0_populated=True"):
        BranchOrderGrowthAssertion(max_root_order=1, require_order0_populated=True)
    with pytest.raises(ValueError, match="must be a finite number"):
        BranchOrderGrowthAssertion.model_validate({"min_higher_length": True})
    with pytest.raises(ValueError, match="must be a finite number"):
        EditPreservationAssertion.model_validate({"axial_segment_count_ratio": [True, 2.0]})

    # 3. Generation mode max_root_order=1 accepts order-1 root + populated order-2
    bo_gen = BranchOrderGrowthAssertion(
        min_populated_orders=2,
        require_order0_populated=False,
        max_root_order=1,
        min_lateral_ratio=0.12,
    )
    out_ok = _eval_branch_order_growth(bo_gen, gc_only_stats, None)
    assert out_ok.passed, out_ok

    # Rejects `[ [ ... ] ]` wrapper shift (lowest root order = 2 > max_root_order=1)
    wrapped_stats = {
        "geometry": {
            **gc_only_stats["geometry"],
            "branch_order": [
                {"order": 2, "segment_count": 4, "polygon_count": 0, "total_length": 4.5},
                {"order": 3, "segment_count": 14, "polygon_count": 0, "total_length": 8.0},
            ],
        }
    }
    out_wrap = _eval_branch_order_growth(bo_gen, wrapped_stats, None)
    assert not out_wrap.passed
    assert "no populated root order <= 1" in out_wrap.summary

    # Adversarial micro-stub spoof: order 0 stub of length 0.0001 (< min_order_length=0.05)
    # prepended to wrapped `[2, 3]` MUST FAIL max_root_order=1!
    micro_stub_spoof = {
        "geometry": {
            **gc_only_stats["geometry"],
            "branch_order": [
                {"order": 0, "segment_count": 1, "polygon_count": 0, "total_length": 0.0001},
                {"order": 2, "segment_count": 4, "polygon_count": 0, "total_length": 4.5},
                {"order": 3, "segment_count": 14, "polygon_count": 0, "total_length": 8.0},
            ],
        }
    }
    out_micro_spoof = _eval_branch_order_growth(bo_gen, micro_stub_spoof, None)
    assert not out_micro_spoof.passed
    assert "no populated root order <= 1" in out_micro_spoof.summary

    # Legitimate tiny basal collar at order 0 (0.01 < 0.05) followed by genuine 1-span
    # 4.5u StartGC trunk at order 1 + 14 branches at order 2 MUST PASS max_root_order=1!
    tiny_collar_valid = {
        "geometry": {
            **gc_only_stats["geometry"],
            "branch_order": [
                {"order": 0, "segment_count": 1, "polygon_count": 0, "total_length": 0.01},
                {"order": 1, "segment_count": 1, "polygon_count": 0, "total_length": 4.5},
                {"order": 2, "segment_count": 14, "polygon_count": 0, "total_length": 8.0},
            ],
        }
    }
    out_collar = _eval_branch_order_growth(bo_gen, tiny_collar_valid, None)
    assert out_collar.passed, out_collar

    # Adversarial non-root relaxation check: when order 0 IS populated (root_order=0),
    # a 1-segment order-1 stub MUST NOT count as populated (needs >= min_order_segments=3).
    stub_order1_stats = {
        "geometry": {
            **gc_only_stats["geometry"],
            "branch_order": [
                {"order": 0, "segment_count": 3, "polygon_count": 0, "total_length": 3.0},
                {"order": 1, "segment_count": 1, "polygon_count": 0, "total_length": 0.8},
            ],
        }
    }
    out_stub = _eval_branch_order_growth(bo_gen, stub_order1_stats, None)
    assert not out_stub.passed
    assert "populated orders 1 < 2" in out_stub.summary

    # 4. Edit mode count_gc_spans=True vs False for pure-StartGC added twigs
    starter_bo_stats = {
        "geometry": {
            "segment_count": 100,
            "gc_count": 10,
            "total_segment_length": 50.0,
            "height": 5.0,
            "crown_width": 4.0,
            "bbox": {"min": [-2.0, 0.0, -2.0], "max": [2.0, 5.0, 2.0], "extent": [4.0, 5.0, 4.0]},
            "branch_order": [
                {"order": 0, "segment_count": 10, "total_length": 10.0},
                {"order": 1, "segment_count": 40, "total_length": 20.0},
                {"order": 2, "segment_count": 60, "total_length": 20.0},
            ],
        }
    }
    cand_gc_twigs_stats = {
        "geometry": {
            "segment_count": 100,  # bare F unchanged!
            "gc_count": 34,
            "total_segment_length": 64.0,
            "height": 5.2,
            "crown_width": 4.3,
            "bbox": {"min": [-2.1, 0.0, -2.1], "max": [2.2, 5.2, 2.2], "extent": [4.3, 5.2, 4.3]},
            "branch_order": [
                {"order": 0, "segment_count": 10, "total_length": 10.0},
                {"order": 1, "segment_count": 40, "total_length": 20.0},
                {"order": 2, "segment_count": 60, "total_length": 20.0},
                {"order": 3, "segment_count": 24, "total_length": 14.0},
            ],
        }
    }
    bo_gc_on = BranchOrderGrowthAssertion(
        min_new_orders=1,
        min_higher_segments=20,
        min_added_segments=20,
        min_total_length_ratio=1.10,
        count_gc_spans=True,
    )
    bo_gc_off = BranchOrderGrowthAssertion(
        min_new_orders=1,
        min_higher_segments=20,
        min_added_segments=20,
        min_total_length_ratio=1.10,
        count_gc_spans=False,
    )
    assert _eval_branch_order_growth(bo_gc_on, cand_gc_twigs_stats, starter_bo_stats).passed
    out_gc_off = _eval_branch_order_growth(bo_gc_off, cand_gc_twigs_stats, starter_bo_stats)
    assert not out_gc_off.passed
    assert "added segments=0 < 20" in out_gc_off.summary

    # Missing branch_order with count_gc_spans=True must fail cleanly (no mixed-unit subtraction)
    missing_bo_cand = {
        "geometry": {
            k: v for k, v in cand_gc_twigs_stats["geometry"].items() if k != "branch_order"
        }
    }
    out_missing_bo = _eval_branch_order_growth(bo_gc_on, missing_bo_cand, starter_bo_stats)
    assert not out_missing_bo.passed
    assert "axial_segment_count unavailable" in out_missing_bo.summary

    # 5. EditPreservationAssertion: axial_segment_count_ratio & trunk_base_length_ratio
    # Works for both order-0 monopodial and order-1 multi-stem/GC-only starters
    pres = EditPreservationAssertion(
        axial_segment_count_ratio=(0.60, 2.00),
        trunk_base_length_ratio=(0.75, 1.30),
    )
    assert _eval_edit_preservation(pres, gc_only_stats, gc_only_stats).passed
    assert _eval_edit_preservation(pres, cand_gc_twigs_stats, starter_bo_stats).passed

    # Collapsing starter's base order (order=1) fails trunk_base_length_ratio
    collapsed_root = {
        "geometry": {
            **gc_only_stats["geometry"],
            "branch_order": [
                {"order": 1, "segment_count": 1, "polygon_count": 0, "total_length": 1.0},
                {"order": 2, "segment_count": 14, "polygon_count": 0, "total_length": 11.5},
            ],
        }
    }
    out_collapsed = _eval_edit_preservation(pres, collapsed_root, gc_only_stats)
    assert not out_collapsed.passed
    assert "trunk_base_length(order=1)" in out_collapsed.summary

    # Dropping axial segments too low fails axial_segment_count_ratio
    low_axial = {
        "geometry": {
            **gc_only_stats["geometry"],
            "branch_order": [
                {"order": 1, "segment_count": 1, "polygon_count": 0, "total_length": 4.5},
                {"order": 2, "segment_count": 3, "polygon_count": 0, "total_length": 2.0},
            ],
        }
    }
    out_low_ax = _eval_edit_preservation(pres, low_axial, gc_only_stats)
    assert not out_low_ax.passed
    assert "axial_segment_count" in out_low_ax.summary


def test_starters_lock_schema_and_v2_tamper_detection(tmp_path: Path) -> None:
    good_hash = "a" * 64
    with pytest.raises(ValueError, match="64 lowercase hex"):
        StartersLock.model_validate(
            {
                "schema_version": 1,
                "corpus_split_version": 2,
                "snapshot_commit": "1e6d2ff",
                "starters": {
                    "benchmarks/v2/starters/full/a.rp": {
                        "sha256": "ABCDEF",
                        "origin": "hero_fixture",
                        "source_family_id": None,
                    }
                },
            }
        )
    with pytest.raises(ValueError, match="requires a non-empty source_family_id"):
        StartersLock.model_validate(
            {
                "schema_version": 1,
                "corpus_split_version": 2,
                "snapshot_commit": "1e6d2ff",
                "starters": {
                    "benchmarks/v2/starters/full/a.rp": {
                        "sha256": good_hash,
                        "origin": "corpus_test",
                        "source_family_id": None,
                    }
                },
            }
        )
    with pytest.raises(ValueError, match="must have source_family_id=null"):
        StartersLock.model_validate(
            {
                "schema_version": 1,
                "corpus_split_version": 2,
                "snapshot_commit": "1e6d2ff",
                "starters": {
                    "benchmarks/v2/starters/full/a.rp": {
                        "sha256": good_hash,
                        "origin": "hero_fixture",
                        "source_family_id": "some_family",
                    }
                },
            }
        )
    with pytest.raises(ValueError, match="corpus_split_version"):
        StartersLock.model_validate(
            {
                "schema_version": 1,
                "corpus_split_version": True,
                "snapshot_commit": "1e6d2ff",
                "starters": {},
            }
        )

    dup_lock = tmp_path / "dup.lock.json"
    dup_lock.write_text(
        '{"schema_version":1,"corpus_split_version":2,"snapshot_commit":"abc",'
        '"starters":{"a":{"sha256":"' + good_hash + '","origin":"hero_fixture"},'
        '"a":{"sha256":"' + good_hash + '","origin":"hero_fixture"}}}',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_starters_lock(dup_lock)

    # Copy minimal repo layout into tmp_path to exercise live v2 tamper & path gates offline
    repo_root = find_repo_root()
    fake_root = tmp_path / "repo"
    shutil.copytree(repo_root / "corpus", fake_root / "corpus")
    shutil.copytree(repo_root / "examples", fake_root / "examples")
    shutil.copytree(
        repo_root / "benchmarks" / "v2",
        fake_root / "benchmarks" / "v2",
        ignore=shutil.ignore_patterns("runs"),
    )

    clean = validate_benchmark_suites(
        fake_root,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert clean.ok, f"clean v2 copy failed validation: {clean.errors}"

    # 1. Tampering 1 byte of a locked starter fails with sha256 mismatch
    oak_path = fake_root / "benchmarks" / "v2" / "starters" / "full" / "hero_oak_starter.rp"
    orig_oak = oak_path.read_bytes()
    oak_path.write_bytes(orig_oak + b"\n")
    tampered = validate_benchmark_suites(
        fake_root,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert not tampered.ok
    assert any("sha256 mismatch" in e for e in tampered.errors), tampered.errors
    oak_path.write_bytes(orig_oak)

    # 2. Untracked .rp file, unexpected subdir, and bare CR inside starters/full fail sweep
    stray = fake_root / "benchmarks" / "v2" / "starters" / "full" / "stray.rp"
    stray.write_text("axiom: F(1);\n", encoding="utf-8")
    untracked = validate_benchmark_suites(
        fake_root,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert not untracked.ok
    assert any("missing from starters.lock.json" in e for e in untracked.errors), untracked.errors
    stray.unlink()

    nested_dir = fake_root / "benchmarks" / "v2" / "starters" / "full" / "nested"
    nested_dir.mkdir()
    (nested_dir / "sneaky.rp").write_text("axiom: F(1);\n", encoding="utf-8")
    nested_res = validate_benchmark_suites(
        fake_root,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert not nested_res.ok
    assert any("unexpected subdirectory" in e for e in nested_res.errors), nested_res.errors
    shutil.rmtree(nested_dir)

    oak_path.write_bytes(orig_oak.replace(b"\n", b"\r"))
    cr_res = validate_benchmark_suites(
        fake_root,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert not cr_res.ok
    assert any("LF UTF-8 without BOM" in e for e in cr_res.errors), cr_res.errors
    oak_path.write_bytes(orig_oak)

    # 3. External suite_dir outside repo root reports structured error rather than crashing
    ext_dir = tmp_path / "outside_v2"
    shutil.copytree(fake_root / "benchmarks" / "v2", ext_dir)
    ext_res = validate_benchmark_suites(
        fake_root,
        suite_dir=ext_dir,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert not ext_res.ok
    assert any("must live inside repo root" in e for e in ext_res.errors), ext_res.errors

    # 4. Pointing a v2 task at a corpus starter outside starters/full fails containment gate
    tasks_file = fake_root / "benchmarks" / "v2" / "tasks.json"
    tasks_data = json.loads(tasks_file.read_text(encoding="utf-8"))
    tasks_data["tasks"][0]["starter_path"] = "corpus/archetypes/conifer_pyramidal_fir.rp"
    tasks_data["tasks"][0]["base_dir"] = "corpus/archetypes"
    tasks_file.write_text(json.dumps(tasks_data, indent=2) + "\n", encoding="utf-8")
    escaped = validate_benchmark_suites(
        fake_root,
        version=2,
        check_renders=False,
        check_unchanged_starters_fail=False,
    )
    assert not escaped.ok
    assert any("must live inside" in e for e in escaped.errors), escaped.errors


# ---------------------------------------------------------------------------
# Live integration tests: zero-leakage, adversarial must-FAIL & valid must-PASS
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_benchmark_zero_leakage_and_unchanged_starters_fail() -> None:
    repo_root = find_repo_root()
    report = validate_benchmark_suites(
        repo_root,
        version=1,
        check_renders=True,
        check_unchanged_starters_fail=True,
    )
    assert report.ok, f"benchmark v1 validation failed: {report.errors}"
    assert report.smoke_count == 9
    assert report.full_count == 45


@pytest.mark.integration
def test_benchmark_v2_zero_leakage_starters_lock_and_unchanged_starters_fail() -> None:
    repo_root = find_repo_root()
    report = validate_benchmark_suites(
        repo_root,
        version=2,
        check_renders=True,
        check_unchanged_starters_fail=True,
    )
    assert report.ok, f"benchmark v2 validation failed: {report.errors}"
    assert report.smoke_count == 9
    assert report.full_count == 45


@pytest.mark.integration
def test_adversarial_cheats_must_fail_and_valid_alternatives_must_pass() -> None:
    repo_root = find_repo_root()

    with CliWorker(repo_root=repo_root) as cli, ViewerWorker(repo_root=repo_root) as viewer:
        # ------------------------------------------------------------------
        # 1. Wider crown: invisible !(0) spike & thin spike & decoy poles FAIL
        # ------------------------------------------------------------------
        t_fir_wide = _load_task(repo_root, "tasks.json", "param_fir_wider_crown")
        fir_src = (repo_root / t_fir_wide.starter_path).read_text(encoding="utf-8")

        # 1a. Unchanged starter FAILS
        _, out_unchanged = _eval_candidate(
            t_fir_wide, fir_src, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not all(o.passed for o in out_unchanged)

        # 1b. Zero-width !(0) horizontal spike FAILS silhouette_width_ratio_vs_starter
        cheat_zero_spike = fir_src.replace(
            "axiom:", "axiom:\n  [ +(90) !(0) F(5.5) ] [ -(90) !(0) F(5.5) ]"
        )
        _, out_zero = _eval_candidate(
            t_fir_wide, cheat_zero_spike, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not all(o.passed for o in out_zero)
        sil_zero = [o for o in out_zero if o.kind == "silhouette_width_ratio_vs_starter"][0]
        assert not sil_zero.passed

        # 1c. Thin visible spike + far vertical decoy poles FAIL silhouette_width_ratio_vs_starter
        cheat_thin = fir_src.replace(
            "axiom:", "axiom:\n  [ f(3.4) +(90) !(0.04) F(4.5) ] [ f(3.4) -(90) !(0.04) F(4.5) ]"
        )
        _, out_thin = _eval_candidate(
            t_fir_wide, cheat_thin, cli=cli, viewer=viewer, repo_root=repo_root
        )
        sil_thin = [o for o in out_thin if o.kind == "silhouette_width_ratio_vs_starter"][0]
        assert not sil_thin.passed

        cheat_poles = fir_src.replace(
            "axiom:",
            "axiom:\n  [ +(90) f(3.5) -(90) !(0.05) F(6.5) ] [ -(90) f(3.5) +(90) !(0.05) F(6.5) ]",
        )
        _, out_poles = _eval_candidate(
            t_fir_wide, cheat_poles, cli=cli, viewer=viewer, repo_root=repo_root
        )
        sil_poles = [o for o in out_poles if o.kind == "silhouette_width_ratio_vs_starter"][0]
        assert not sil_poles.passed

        # 1d. Unrelated replacement plant matching width & height FAILS edit_preservation
        unrelated_wide = (
            "settings { derivations = 1; }\n"
            "axiom: !(1.8) F(6.81) [ +(90) !(0.2) F(3.0) ] [ -(90) !(0.2) F(3.0) ] "
            "[ /(90) +(90) !(0.2) F(3.0) ] [ /(90) -(90) !(0.2) F(3.0) ];\n"
        )
        _, out_unrel = _eval_candidate(
            t_fir_wide, unrelated_wide, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not all(o.passed for o in out_unrel)
        assert any(o.role == "preservation" and not o.passed for o in out_unrel)

        # 1e. Genuine wider fir PASSES
        good_fir_wide = fir_src.replace("let crown_width = 1.56;", "let crown_width = 2.45;")
        _, out_good_fir = _eval_candidate(
            t_fir_wide, good_fir_wide, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_good_fir), out_good_fir

        # ------------------------------------------------------------------
        # 2. Add twigs: `[ [ ... ] ]` wrapper bracket cheat FAILS, real twigs PASS
        # ------------------------------------------------------------------
        t_twigs = _load_task(repo_root, "tasks.json", "struct_oak_add_secondary_twigs")
        oak_src = (repo_root / t_twigs.starter_path).read_text(encoding="utf-8")

        # 2a. Wrapping starter in extra `[ [ ... ] ]` brackets FAILS
        cheat_wrap = oak_src.replace(
            "OakScaffold(trunk_w * 0.72);", "[ [ OakScaffold(trunk_w * 0.72) ] ];"
        )
        _, out_wrap = _eval_candidate(
            t_twigs, cheat_wrap, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not all(o.passed for o in out_wrap)
        assert not [o for o in out_wrap if o.kind == "branch_order_growth"][0].passed

        # 2b. Adding extra brackets + 1 tiny stub inside `[ [ [ F ] ] ]` FAILS
        cheat_stub = oak_src.replace(
            "OakScaffold(trunk_w * 0.72);",
            "[ [ [ !(0.02) F(0.2) ] ] ] OakScaffold(trunk_w * 0.72);",
        )
        _, out_stub = _eval_candidate(
            t_twigs, cheat_stub, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_stub if o.kind == "branch_order_growth"][0].passed

        # 2c. Real secondary lateral twigs branching off OakMainLimb PASS
        good_twigs = oak_src.replace(
            "[ /(90) +(34) OakLeafRosette(leaf_size) ]\n"
            "    [ /(90) -(34) OakLeafRosette(leaf_size) ]",
            "[ +(38) $ OakTwig(l * 0.55, w * 0.52, 2) ]\n"
            "    [ -(38) $ OakTwig(l * 0.55, w * 0.52, 2) ]",
        ) + (
            "\nOakTwig(tl, tw, m) :\n"
            "  when m > 0 ->\n"
            "    '(2) !(max(0.015, tw)) F(tl)\n"
            "    [ +(28) OakLeafRosette(leaf_size * 0.85) ]\n"
            "    [ -(28) OakLeafRosette(leaf_size * 0.85) ]\n"
            "    OakTwig(tl * 0.78, tw * 0.75, m - 1)\n"
            "  else ->\n"
            "    '(2) !(max(0.015, tw)) F(tl * 0.6) OakLeafRosette(leaf_size * 0.9);\n"
        )
        _, out_good_twigs = _eval_candidate(
            t_twigs, good_twigs, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_good_twigs), out_good_twigs

        # ------------------------------------------------------------------
        # 3. Unused `fn` (or `fn` only in dead rule) FAILS; active `fn` PASSES
        # ------------------------------------------------------------------
        t_fn = _load_task(repo_root, "tasks.json", "struct_apple_add_fn_taper")
        apple_src = (repo_root / t_fn.starter_path).read_text(encoding="utf-8")

        cheat_unused_fn = apple_src.replace(
            "settings {",
            "fn unused_curve(t) = lerp(1.0, 0.2, clamp(t, 0, 1));\nsettings {",
        )
        _, out_ufn = _eval_candidate(
            t_fn, cheat_unused_fn, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_ufn if o.kind == "source_contains_token"][0].passed

        cheat_dead_rule_fn = (
            apple_src.replace(
                "settings {",
                "fn dead_curve(t) = lerp(1.0, 0.2, clamp(t, 0, 1));\nsettings {",
            )
            + "\nDeadOnly(k) : when k > 999 -> F(dead_curve(k)) else -> empty;\n"
        )
        _, out_dfn = _eval_candidate(
            t_fn, cheat_dead_rule_fn, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_dfn if o.kind == "source_contains_token"][0].passed

        good_fn = apple_src.replace("w * 0.68", "limb_taper(w)").replace(
            "settings {",
            "fn limb_taper(w) = max(0.02, w * 0.68);\nsettings {",
        )
        _, out_gfn = _eval_candidate(t_fn, good_fn, cli=cli, viewer=viewer, repo_root=repo_root)
        assert all(o.passed for o in out_gfn), out_gfn

        # ------------------------------------------------------------------
        # 4. ?P ground pruning: unused ?P, shift-upward, deletion FAIL;
        #    real ?P (including dormant conditional rule!) PASSES
        # ------------------------------------------------------------------
        t_gp = _load_task(repo_root, "tasks.json", "struct_willow_ground_prune_qp")
        willow_src = (repo_root / t_gp.starter_path).read_text(encoding="utf-8")

        # 4a. Unused ?P + shifted trunk upward FAILS both token usage & metamorphic check
        cheat_shift_up = (
            willow_src.replace("let bole_h = 1.4;", "let bole_h = 4.0;").replace(
                "axiom:", "axiom: ?P(0, 0, 0)"
            )
            + "\n?P(_, _, _) -> empty;\n"
        )
        _, out_shift = _eval_candidate(
            t_gp, cheat_shift_up, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not all(o.passed for o in out_shift)
        assert not [o for o in out_shift if o.kind == "source_contains_token"][0].passed
        assert not [o for o in out_shift if o.kind == "query_boundary_response"][0].passed

        # 4a-bis. Dead ?P rule (Ghost) and bound-param-ignored ?P both FAIL source_contains_token
        cheat_dead_qp = (
            willow_src.replace("axiom:", "axiom: ?P(0, 0, 0)")
            + "\n?P(_, y, _) < GhostTip -> F(y);\n?P(_, _, _) -> empty;\n"
        )
        _, out_dqp = _eval_candidate(
            t_gp, cheat_dead_qp, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_dqp if o.kind == "source_contains_token"][0].passed

        cheat_ignored_qp = (
            willow_src.replace("$ WillowTassel(", "$ ?P(0, 0, 0) WillowTassel(").replace(
                "WillowTassel(step_l, w, k) :\n  when k > 0 ->",
                "?P(x, y, z) < WillowTassel(step_l, w, k) :\n  when k > 0 ->",
            )
            + "\n?P(_, _, _) -> empty;\n"
        )
        _, out_iqp = _eval_candidate(
            t_gp, cheat_ignored_qp, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_iqp if o.kind == "source_contains_token"][0].passed

        # 4b. Deleting curtains completely FAILS edit_preservation & metamorphic check
        cheat_del = (
            willow_src.replace("[ +(34) $ WillowTassel(shoot_step, w * 0.40, 10) ]", "")
            .replace("[ -(34) $ WillowTassel(shoot_step, w * 0.40, 10) ]", "")
            .replace("$ WillowTassel(shoot_step, w * 0.42, 11)", "WillowLeaf(blade_len)")
        )
        _, out_del = _eval_candidate(t_gp, cheat_del, cli=cli, viewer=viewer, repo_root=repo_root)
        assert not all(o.passed for o in out_del)

        # 4c. Valid ?P ground pruning PASSES
        good_willow_qp = (
            willow_src.replace("$ WillowTassel(", "$ ?P(0, 0, 0) WillowTassel(")
            .replace(
                "WillowTassel(step_l, w, k) :\n  when k > 0 ->",
                "?P(_, y, _) < WillowTassel(step_l, w, k) :\n"
                "  when y <= 0.48 -> WillowLeaf(blade_len * 0.9)\n"
                "  when k > 0 ->",
            )
            .replace(
                "WillowTassel(step_l * 0.98, w * 0.88, k - 1)",
                "?P(0, 0, 0) WillowTassel(step_l * 0.98, w * 0.88, k - 1)",
            )
            + "\n?P(_, _, _) -> empty;\n"
        )
        _, out_good_gp = _eval_candidate(
            t_gp, good_willow_qp, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_good_gp), out_good_gp

        # 4d. Valid model with a legitimate dormant/unexercised conditional rule PASSES!
        dormant_willow_qp = (
            good_willow_qp + "\nDormantFrost(s) : when s > 999 -> WillowLeaf(s) else -> empty;\n"
        )
        c_verif_dormant, out_dormant = _eval_candidate(
            t_gp, dormant_willow_qp, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert c_verif_dormant.ok and c_verif_dormant.stats is not None
        assert any(rf["count"] == 0 for rf in c_verif_dormant.stats["derivation"]["rule_firings"])
        assert all(o.passed for o in out_dormant), out_dormant

        # ------------------------------------------------------------------
        # 5. Crown pruning (?P): vine_box_prune_qp metamorphic check
        # ------------------------------------------------------------------
        t_cp = _load_task(repo_root, "tasks.json", "struct_vine_box_prune_qp")
        vine_src = (repo_root / t_cp.starter_path).read_text(encoding="utf-8")
        good_vine_qp = (
            vine_src.replace("$ VineRunner(", "$ ?P(0, 0, 0) VineRunner(")
            .replace("$ LateralShoot(", "$ ?P(0, 0, 0) LateralShoot(")
            .replace(
                "VineRunner(l, w, k, dir) :\n  when k > 0 ->",
                "?P(x, _, z) < VineRunner(l, w, k, dir) :\n"
                "  when abs(x) > 2.0 || abs(z) > 2.0 -> empty\n"
                "  when k > 0 ->",
            )
            .replace(
                "VineRunner(l * 0.96, max(0.02, w * 0.88), k - 1, -dir)",
                "?P(0, 0, 0) VineRunner(l * 0.96, max(0.02, w * 0.88), k - 1, -dir)",
            )
            .replace(
                "LateralShoot(l, w, m) :\n  when m > 0 ->",
                "?P(x, _, z) < LateralShoot(l, w, m) :\n"
                "  when abs(x) > 2.1 || abs(z) > 2.1 -> empty\n"
                "  when m > 0 ->",
            )
            .replace(
                "LateralShoot(l * 0.82, max(0.014, w * 0.80), m - 1)",
                "?P(0, 0, 0) LateralShoot(l * 0.82, max(0.014, w * 0.80), m - 1)",
            )
            + "\n?P(_, _, _) -> empty;\n"
        )
        _, out_good_cp = _eval_candidate(
            t_cp, good_vine_qp, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_good_cp), out_good_cp

        # ------------------------------------------------------------------
        # 6. Stochastic multi_seed_distinct: tiny decoration FAILS;
        #    2-way stochastic grammar with repeated seeds PASSES
        # ------------------------------------------------------------------
        t_stoch = _load_task(repo_root, "tasks.json", "struct_fir_stochastic")
        cheat_tiny_stoch = (
            fir_src.replace("axiom:", "axiom:\n  [ TinyTwig ]")
            + "\nTinyTwig : weight 0.5 -> !(0.02) F(0.05) weight 0.5 -> !(0.02) +(25) F(0.10);\n"
        )
        _, out_tiny = _eval_candidate(
            t_stoch, cheat_tiny_stoch, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_tiny if o.kind == "multi_seed_distinct"][0].passed

        # Valid 2-way stochastic fir (only 2 distinct outcomes across seeds 0..5 -> repeats!)
        good_2way_fir = fir_src.replace(
            "FirLeader(0, 16);",
            "FirCrownChoice;",
        ) + (
            "\nFirCrownChoice :\n"
            "  weight 0.5 -> FirLeader(0, 16)\n"
            "  weight 0.5 -> &(14) FirLeader(0, 14);\n"
        )
        _, out_2way = _eval_candidate(
            t_stoch, good_2way_fir, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_2way), out_2way

        # Valid branching-level stochastic fir also PASSES
        fir_bough_body = (
            "    '(2) !(w) F(l * lerp(0.48, 0.52, sgn > 0)) +(6.5 * sgn) ^(tip_curl * 0.24)\n"
            "    [ +(lerp(52, 48, sgn > 0)) ^(13) $ "
            "FirTwig(l * lerp(0.54, 0.56, sgn > 0), max(0.013, w * 0.60), sgn, 0.96) ]\n"
            "    [ -(lerp(46, 50, sgn > 0)) ^(12) $ "
            "FirTwig(l * lerp(0.58, 0.54, sgn > 0), max(0.013, w * 0.60), -sgn, 0.96) ]\n"
            "    [ ^(43) +(10 * sgn) FirSpray(spray_len * lerp(0.93, 0.73, ht)) ]\n"
            "    FirConeSlot(ht, rem)\n"
            "    FirBough(l * 0.83, max(0.014, w * 0.74), rem - 1, ht, -sgn)\n"
        )
        old_fir_bough = (
            "FirBough(l, w, rem, ht, sgn) :\n"
            "  when rem > 1 ->\n"
            f"{fir_bough_body}"
            "  else ->"
        )
        new_fir_bough = (
            "FirBough(l, w, rem, ht, sgn) :\n"
            "  when rem > 1 weight 0.55 ->\n"
            f"{fir_bough_body}"
            "  when rem > 1 weight 0.45 ->\n"
            "    '(2) !(w) F(l * 0.42) -(10 * sgn) ^(tip_curl * 0.34)\n"
            "    [ +(54) ^(14) $ FirTwig(l * 0.48, max(0.013, w * 0.58), -sgn, 0.96) ]\n"
            "    [ ^(44) -(10 * sgn) FirSpray(spray_len * lerp(0.88, 0.70, ht)) ]\n"
            "    FirConeSlot(ht, rem)\n"
            "    FirBough(l * 0.76, max(0.014, w * 0.74), rem - 1, ht, sgn)\n"
            "  when rem <= 1 weight 1.0 ->"
        )
        assert old_fir_bough in fir_src
        good_branch_fir = fir_src.replace(old_fir_bough, new_fir_bough)
        _, out_branch_stoch = _eval_candidate(
            t_stoch, good_branch_fir, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_branch_stoch), out_branch_stoch

        # ------------------------------------------------------------------
        # 7. Swept ContourCup, fn+cones, Generation canopy shape & ?P topiary
        # ------------------------------------------------------------------
        t_cup = _load_task(repo_root, "tasks.json", "struct_oak_poly_to_contourcup")
        leaf_pat = (
            "OakLeafRosette(s) as\n  '(1)\n"
            "  [ +(35) { . +(26) f(s * 0.42) -(52) f(s * 0.42) "
            "-(128) f(s * 0.42) -(52) f(s * 0.42) } ]\n"
            "  [ -(35) { . +(26) f(s * 0.42) -(52) f(s * 0.42) "
            "-(128) f(s * 0.42) -(52) f(s * 0.42) } ]\n"
            "  [ &(22) { . +(26) f(s * 0.46) -(52) f(s * 0.46) "
            "-(128) f(s * 0.46) -(52) f(s * 0.46) } ]\n"
            "  { . +(26) f(s * 0.48) -(52) f(s * 0.48) "
            "-(128) f(s * 0.48) -(52) f(s * 0.48) };"
        )
        cup_sweep = (
            "'(1) ContourSides(6) ContourCup(0.32) !(0.02) StartGC "
            "!(s * 0.42) F(s * 0.35) !(s * 0.46) F(s * 0.35) !(0) F(s * 0.25) EndGC"
        )
        good_oak_cup = oak_src.replace(
            leaf_pat,
            "OakLeafRosette(s) as\n"
            f"  [ +(36) {cup_sweep} ]\n"
            f"  [ -(36) {cup_sweep} ]\n"
            f"  [ &(24) {cup_sweep} ]\n"
            f"  {cup_sweep};",
        )
        _, out_cup = _eval_candidate(
            t_cup, good_oak_cup, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_cup), out_cup

        t_pine_cones = _load_task(repo_root, "tasks.json", "struct_pine_add_fn_cones")
        pine_src = (repo_root / t_pine_cones.starter_path).read_text(encoding="utf-8")
        good_pine_cones = (
            pine_src.replace(
                "settings {",
                "fn cone_prof(t) = 0.10 * sin(180 * clamp(t, 0, 1));\nsettings {",
            ).replace(
                "PineWhirl(l, w, d) :\n  when d > 0 ->",
                "PineWhirl(l, w, d) :\n  when d > 0 ->\n    [ +(25) $ ^(70) PineCone ]",
            )
            + "\nPineCone as\n"
            "  '(6) ContourSides(8) ContourCircle !(0) StartGC\n"
            "  !(cone_prof(0.25)) F(0.10) !(cone_prof(0.55)) F(0.12) "
            "!(cone_prof(0.80)) F(0.08) !(0) F(0.05) EndGC;\n"
        )
        _, out_pcones = _eval_candidate(
            t_pine_cones, good_pine_cones, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_pcones), out_pcones

        t_acacia = _load_task(repo_root, "tasks.json", "gen_flattop_acacia")
        good_acacia = (
            "settings { derivations = 6; width_scale = 1; }\n"
            "axiom: '(2) !(0.45) F(1.8) !(0.38) F(1.8) [ /(0) &(52) $ Bough(1.6, 0.22, 3) ] "
            "[ /(120) &(52) $ Bough(1.6, 0.22, 3) ] [ /(240) &(52) $ Bough(1.6, 0.22, 3) ];\n"
            "Bough(l, w, k) : when k > 0 -> '(2) !(w) F(l) "
            "[ +(38) &(18) $ Bough(l * 0.78, w * 0.72, k - 1) ] "
            "[ -(38) &(18) $ Bough(l * 0.78, w * 0.72, k - 1) ] "
            "else -> '(1) !(0.04) F(0.3) "
            "[ +(28) { . +(30) f(0.55) -(60) f(0.55) -(120) f(0.55) -(60) f(0.55) } ] "
            "[ -(28) { . +(30) f(0.55) -(60) f(0.55) -(120) f(0.55) -(60) f(0.55) } ];\n"
        )
        _, out_acacia = _eval_candidate(
            t_acacia, good_acacia, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_acacia), out_acacia

        t_dome = _load_task(repo_root, "tasks.json", "gen_clipped_dome_topiary")
        good_dome = (
            "settings { derivations = 7; width_scale = 1; }\n"
            "axiom: '(2) !(0.12) F(0.25) "
            "[ /(0)   &(48) ?P(0,0,0) Shoot(0.36, 0.06) ] "
            "[ /(90)  &(48) ?P(0,0,0) Shoot(0.36, 0.06) ] "
            "[ /(180) &(48) ?P(0,0,0) Shoot(0.36, 0.06) ] "
            "[ /(270) &(48) ?P(0,0,0) Shoot(0.36, 0.06) ] "
            "[ &(8)   ?P(0,0,0) Shoot(0.36, 0.06) ];\n"
            "?P(x, y, z) < Shoot(l, w) : "
            "when x*x + (y - 0.8)*(y - 0.8) + z*z > 1.2 -> empty "
            "else -> '(2) !(w) F(l) "
            "[ +(34) /(40) ?P(0,0,0) Shoot(l * 0.88, max(0.015, w * 0.78)) ] "
            "[ -(34) /(-40) ?P(0,0,0) Shoot(l * 0.88, max(0.015, w * 0.78)) ] "
            "'(1) { . +(25) f(0.18) -(50) f(0.18) -(130) f(0.18) -(50) f(0.18) };\n"
            "?P(_, _, _) -> empty;\n"
        )
        _, out_dome = _eval_candidate(
            t_dome, good_dome, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_dome), out_dome

        # Slender-trunk fan palm (~8u tall, bare trunk ~5px in 384px auto-fit) PASSES
        t_palm = _load_task(repo_root, "tasks.json", "gen_fan_palm_crown")
        good_fan_palm = (
            "settings { derivations = 19; width_scale = 1; }\n"
            "axiom: '(2) !(0.22) F(2.0) !(0.19) F(2.0) !(0.16) F(2.0) !(0.14) F(1.5) "
            "Crown(10);\n"
            "Crown(n) : when n > 1 -> [ /(n * 36) &(58) FanFrond(7) ] Crown(n - 1) "
            "else -> [ /(0) &(58) FanFrond(7) ];\n"
            "FanFrond(k) -> '(2) !(0.05) F(0.8) &(18) FanLeaf(1.3) FanFan(k);\n"
            "FanFan(k) : when k > 1 -> "
            "[ +( (k - 4) * 18 ) FanLeaf(1.3) ] FanFan(k - 1) "
            "else -> [ +(-54) FanLeaf(1.3) ];\n"
            "FanLeaf(s) : when s > 0 as '(1) "
            "{ . +(8) f(s) -(16) f(s) -(164) f(s) -(16) f(s) } else as empty;\n"
        )
        _, out_palm = _eval_candidate(
            t_palm, good_fan_palm, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_palm), out_palm


@pytest.mark.integration
def test_end_to_end_bench_runner_manifest_stage_metrics_and_gallery(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    t_param = _load_task(repo_root, "smoke.json", "smoke_param_larch_wider")
    t_struct = _load_task(repo_root, "smoke.json", "smoke_struct_oak_add_twigs")
    t_gen = _load_task(repo_root, "smoke.json", "smoke_gen_cypress")

    suite_path = tmp_path / "mini_suite.json"
    suite_payload = {
        "version": 1,
        "suite": "custom",
        "tasks": [
            t_param.model_dump(mode="json"),
            t_struct.model_dump(mode="json"),
            t_gen.model_dump(mode="json"),
        ],
    }
    suite_path.write_text(json.dumps(suite_payload, indent=2) + "\n", encoding="utf-8")

    larch_src = (repo_root / t_param.starter_path).read_text(encoding="utf-8")
    larch_wider = larch_src.replace("let bough_reach = 1.62;", "let bough_reach = 2.35;")
    # Task 1 Turn 1 emits RP0301 (`check_ok=True, zero_warning=False`), Turn 2 fixes it.
    larch_warn = larch_wider + "\nUnusedWarn -> F(1);\nUnusedWarn -> F(2);\n"

    oak_src = (repo_root / t_struct.starter_path).read_text(encoding="utf-8")
    oak_twigs = oak_src.replace(
        "[ +(32) DevLeafCluster(leaf_s) ]\n    [ -(32) DevLeafCluster(leaf_s) ]",
        "[ +(36) $ DevTwig(l * 0.55, w * 0.5, 2) ]\n    [ -(36) $ DevTwig(l * 0.55, w * 0.5, 2) ]",
    ) + (
        "\nDevTwig(tl, tw, m) : when m > 0 -> '(2) !(max(0.015, tw)) F(tl) "
        "[ +(28) DevLeafCluster(leaf_s * 0.85) ] [ -(28) DevLeafCluster(leaf_s * 0.85) ] "
        "DevTwig(tl * 0.78, tw * 0.75, m - 1) "
        "else -> '(2) !(max(0.015, tw)) F(tl * 0.6) DevLeafCluster(leaf_s);\n"
    )
    # Include a legitimate dormant conditional rule to prove unexercised_rules is informational.
    oak_twigs_dormant = (
        oak_twigs + "\nDormantBranch(s) : when s > 999 -> DevLeafCluster(s) else -> empty;\n"
    )

    # Scripted responses routed by instruction content inside messages[1]
    def _responder(call: Any) -> str:
        first_user_text = call.messages[1].parts[0].text
        turn_count = sum(1 for m in call.messages if m.role == "user")
        if "larch crown" in first_user_text:
            if turn_count == 1:
                return f"```rp\n{larch_warn}\n```"
            if turn_count == 2:
                return f"```rp\n{larch_wider}\n```"
            return "<ACCEPT/>"
        if "secondary lateral twigs" in first_user_text:
            if turn_count == 1:
                return "```rp\n// syntax error\naxiom: F;\n```"
            if turn_count == 2:
                return f"```rp\n{oak_twigs_dormant}\n```"
            return "<ACCEPT/>"
        # Generation task intentionally fails all 3 turns
        return "```rp\n// broken cypress\naxiom: F;\n```"

    run_dir = tmp_path / "bench_run"
    report = run_benchmark(
        suite_path=suite_path,
        client_factory=lambda: MockModelClient(
            responder=_responder,
            profile=ModelProfile(
                provider="mock",
                provider_alias="mock",
                model="mock-no-vision",
                supports_vision=False,
            ),
        ),
        run_dir=run_dir,
        agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
        workers=1,
        repo_root=repo_root,
    )

    assert report.overall["task_count"] == 3
    # larch (compile@1=True), oak (compile@1=False), cypress (compile@1=False) -> 1/3
    assert abs(report.overall["compile@1"] - (1 / 3)) < 1e-3
    # larch + oak compiled by turn 3 -> 2/3
    assert abs(report.overall["compile@3"] - (2 / 3)) < 1e-3
    assert abs(report.overall["zero_warning"] - (2 / 3)) < 1e-3
    assert abs(report.overall["constraint_pass_all"] - (2 / 3)) < 1e-3
    assert report.overall["informational"]["avg_unexercised_rules"] == 0.5

    # starter.png is saved even when supports_vision=False; final.png saved on accepted turn.
    assert (run_dir / "artifacts" / "smoke_param_larch_wider" / "starter.png").is_file()
    assert (run_dir / "artifacts" / "smoke_param_larch_wider" / "final.png").is_file()
    assert (run_dir / "artifacts" / "smoke_struct_oak_add_twigs" / "final.png").is_file()

    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert manifest["benchmark"]["task_count"] == 3
    assert manifest["prompt_pack"]["sha256"]
    assert manifest["model"]["supports_vision"] is False
    assert manifest["generation"]["temperature"] == 0.1

    # CLI bench-gallery invocation
    proc = subprocess.run(
        [sys.executable, "-m", "rubberplant_ai.cli", "bench-gallery", str(run_dir)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=20.0,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    gallery_html = (run_dir / "gallery.html").read_text(encoding="utf-8")
    assert "smoke_param_larch_wider" in gallery_html
    assert "smoke_struct_oak_add_twigs" in gallery_html
    assert "unexercised=1 (info)" in gallery_html
    assert "human_scores.json" in gallery_html

    # Verify resume=True skips tasks already present in results.jsonl
    calls_on_resume = 0

    def _fail_if_called(call: Any) -> str:
        nonlocal calls_on_resume
        calls_on_resume += 1
        return "```rp\naxiom: F;\n```"

    resumed = run_benchmark(
        suite_path=suite_path,
        client_factory=lambda: MockModelClient(
            responder=_fail_if_called,
            profile=ModelProfile(
                provider="mock",
                provider_alias="mock",
                model="mock-no-vision",
                supports_vision=False,
            ),
        ),
        run_dir=run_dir,
        agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
        workers=1,
        resume=True,
        repo_root=repo_root,
    )
    assert calls_on_resume == 0
    assert resumed.overall["task_count"] == 3
    assert resumed.overall["constraint_pass_all"] == report.overall["constraint_pass_all"]

    # Incompatible config/model on resume=True must raise without clobbering run_manifest.json
    with pytest.raises(ValueError, match="cannot resume incompatible run directory"):
        run_benchmark(
            suite_path=suite_path,
            client_factory=lambda: MockModelClient(
                responder=_fail_if_called,
                profile=ModelProfile(
                    provider="mock",
                    provider_alias="mock",
                    model="different-model",
                    supports_vision=False,
                ),
            ),
            run_dir=run_dir,
            agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
            workers=1,
            resume=True,
            repo_root=repo_root,
        )
    assert (
        json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))["model"]["model"]
        == "mock-no-vision"
    )

    # Incompatible supports_vision or narrower filter on resume=True must raise cleanly
    with pytest.raises(ValueError, match="model.supports_vision"):
        run_benchmark(
            suite_path=suite_path,
            client_factory=lambda: MockModelClient(
                responder=_fail_if_called,
                profile=ModelProfile(
                    provider="mock",
                    provider_alias="mock",
                    model="mock-no-vision",
                    supports_vision=True,
                ),
            ),
            run_dir=run_dir,
            agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
            workers=1,
            resume=True,
            repo_root=repo_root,
        )
    with pytest.raises(ValueError, match="generation"):
        run_benchmark(
            suite_path=suite_path,
            client_factory=lambda: MockModelClient(
                responder=_fail_if_called,
                profile=ModelProfile(
                    provider="mock",
                    provider_alias="mock",
                    model="mock-no-vision",
                    supports_vision=False,
                ),
            ),
            run_dir=run_dir,
            agent_config=AgentConfig(temperature=0.1, max_tokens=2048, draft_candidates=3),
            workers=1,
            resume=True,
            repo_root=repo_root,
        )
    # Legacy manifest lacking draft_candidates keys must still resume cleanly with K=1
    legacy_manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    legacy_manifest["generation"].pop("draft_candidates", None)
    legacy_manifest["generation"].pop("draft_retry_temperature", None)
    (run_dir / "run_manifest.json").write_text(
        json.dumps(legacy_manifest, indent=2) + "\n", encoding="utf-8"
    )
    legacy_resumed = run_benchmark(
        suite_path=suite_path,
        client_factory=lambda: MockModelClient(
            responder=_fail_if_called,
            profile=ModelProfile(
                provider="mock",
                provider_alias="mock",
                model="mock-no-vision",
                supports_vision=False,
            ),
        ),
        run_dir=run_dir,
        agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
        workers=1,
        resume=True,
        repo_root=repo_root,
    )
    assert legacy_resumed.overall["task_count"] == 3
    with pytest.raises(ValueError, match="filters.category"):
        run_benchmark(
            suite_path=suite_path,
            client_factory=lambda: MockModelClient(
                responder=_fail_if_called,
                profile=ModelProfile(
                    provider="mock",
                    provider_alias="mock",
                    model="mock-no-vision",
                    supports_vision=False,
                ),
            ),
            run_dir=run_dir,
            agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
            category="param_edit",
            workers=1,
            resume=True,
            repo_root=repo_root,
        )
    with pytest.raises(ValueError, match="prompt_pack.sha256"):
        run_benchmark(
            suite_path=suite_path,
            client_factory=lambda: MockModelClient(
                responder=_fail_if_called,
                profile=ModelProfile(
                    provider="mock",
                    provider_alias="mock",
                    model="mock-no-vision",
                    supports_vision=False,
                ),
            ),
            run_dir=run_dir,
            agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
            prompt_pack_version="v2",
            workers=1,
            resume=True,
            repo_root=repo_root,
        )

    # Partial resume: keep first line + inject corrupt trailing line, resume only remaining 2 tasks
    kept_first_line = (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()[0]
    (run_dir / "results.jsonl").write_text(
        kept_first_line + "\n{truncated_corrupt_json\n",
        encoding="utf-8",
    )
    resumed_calls = 0

    def _resume_responder(call: Any) -> str:
        nonlocal resumed_calls
        resumed_calls += 1
        return _responder(call)

    partial_resumed = run_benchmark(
        suite_path=suite_path,
        client_factory=lambda: MockModelClient(
            responder=_resume_responder,
            profile=ModelProfile(
                provider="mock",
                provider_alias="mock",
                model="mock-no-vision",
                supports_vision=False,
            ),
        ),
        run_dir=run_dir,
        agent_config=AgentConfig(temperature=0.1, max_tokens=2048),
        workers=2,
        resume=True,
        repo_root=repo_root,
    )
    assert resumed_calls == 6
    resumed_rows = [
        json.loads(line)
        for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [r["task_id"] for r in resumed_rows] == [
        "smoke_param_larch_wider",
        "smoke_struct_oak_add_twigs",
        "smoke_gen_cypress",
    ]
    assert partial_resumed.overall["constraint_pass_all"] == report.overall["constraint_pass_all"]

    # End-to-end `rp-ai bench` CLI invocation with `--model mock:cli-smoke` (v1 & v2)
    cli_run_dir = tmp_path / "cli_bench_run_v1"
    proc_bench = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "bench",
            "--bench-version",
            "v1",
            "--suite",
            "smoke",
            "--task",
            "smoke_param_larch_wider",
            "--model",
            "mock:cli-smoke",
            "--mock-response",
            f"```rp\n{larch_wider}\n```",
            "--mock-response",
            "<ACCEPT/>",
            "--out-dir",
            str(cli_run_dir),
            "--workers",
            "1",
            "--json",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc_bench.returncode == 0, proc_bench.stderr
    cli_summary = json.loads(proc_bench.stdout)
    assert cli_summary["overall"]["task_count"] == 1
    assert cli_summary["overall"]["constraint_pass_all"] == 1.0
    v1_manifest = json.loads((cli_run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert v1_manifest["benchmark"]["version"] == 1
    assert v1_manifest["prompt_pack"]["version"] == "v1"
    assert (cli_run_dir / "gallery.html").is_file()

    # Default `--bench-version v2` selects Prompt Pack v2 automatically
    v2_larch = _load_task(repo_root, "smoke.json", "smoke_param_larch_wider", version=2)
    v2_larch_src = (repo_root / v2_larch.starter_path).read_text(encoding="utf-8")
    v2_larch_wider = v2_larch_src.replace("let bough_reach = 1.62;", "let bough_reach = 2.35;")
    cli_run_dir_v2 = tmp_path / "cli_bench_run_v2"
    proc_bench_v2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "bench",
            "--suite",
            "smoke",
            "--task",
            "smoke_param_larch_wider",
            "--model",
            "mock:cli-smoke-v2",
            "--mock-response",
            f"```rp\n{v2_larch_wider}\n```",
            "--mock-response",
            "<ACCEPT/>",
            "--out-dir",
            str(cli_run_dir_v2),
            "--workers",
            "1",
            "--json",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc_bench_v2.returncode == 0, proc_bench_v2.stderr
    cli_summary_v2 = json.loads(proc_bench_v2.stdout)
    assert cli_summary_v2["overall"]["task_count"] == 1
    assert cli_summary_v2["overall"]["constraint_pass_all"] == 1.0
    v2_manifest = json.loads((cli_run_dir_v2 / "run_manifest.json").read_text(encoding="utf-8"))
    assert v2_manifest["benchmark"]["version"] == 2
    assert v2_manifest["prompt_pack"]["version"] == "v2"
    assert v2_manifest["prompt_pack"]["sha256"] == load_prompt_pack(repo_root, version="v2").sha256
    assert (cli_run_dir_v2 / "gallery.html").is_file()

    # `--draft-candidates 3` recovers from a bad Turn-1 draft before Turn-2 Critique
    cli_run_dir_k3 = tmp_path / "cli_bench_run_k3"
    proc_bench_k3 = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "bench",
            "--suite",
            "smoke",
            "--task",
            "smoke_param_larch_wider",
            "--model",
            "mock:cli-smoke-k3",
            "--draft-candidates",
            "3",
            "--draft-retry-temperature",
            "0.7",
            "--mock-response",
            "```rp\naxiom: ???;\n```",
            "--mock-response",
            f"```rp\n{v2_larch_wider}\n```",
            "--mock-response",
            "<ACCEPT/>",
            "--out-dir",
            str(cli_run_dir_k3),
            "--workers",
            "1",
            "--no-gallery",
            "--json",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc_bench_k3.returncode == 0, proc_bench_k3.stderr
    k3_summary = json.loads(proc_bench_k3.stdout)
    assert k3_summary["overall"]["compile@1"] == 1.0
    assert k3_summary["overall"]["constraint_pass_all"] == 1.0
    assert k3_summary["overall"]["avg_draft_candidates"] == 2.0
    assert k3_summary["tasks"][0]["draft_candidates_tried"] == 2
    k3_manifest = json.loads((cli_run_dir_k3 / "run_manifest.json").read_text(encoding="utf-8"))
    assert k3_manifest["generation"]["draft_candidates"] == 3
    assert k3_manifest["generation"]["draft_retry_temperature"] == 0.7

    # Resume with matching K=3 preserves draft_candidates_tried=2; differing retry temp fails
    k3_profile = ModelProfile(provider="mock", provider_alias="mock", model="cli-smoke-k3")
    resumed_k3 = run_benchmark(
        suite_path=repo_root / "benchmarks" / "v2" / "smoke.json",
        client_factory=lambda: MockModelClient([], profile=k3_profile),
        run_dir=cli_run_dir_k3,
        agent_config=AgentConfig(
            temperature=0.2,
            max_tokens=4096,
            draft_candidates=3,
            draft_retry_temperature=0.7,
        ),
        task_ids=["smoke_param_larch_wider"],
        workers=1,
        resume=True,
        repo_root=repo_root,
    )
    assert resumed_k3.overall["avg_draft_candidates"] == 2.0
    assert resumed_k3.tasks[0].draft_candidates_tried == 2

    with pytest.raises(ValueError, match="generation"):
        run_benchmark(
            suite_path=repo_root / "benchmarks" / "v2" / "smoke.json",
            client_factory=lambda: MockModelClient([], profile=k3_profile),
            run_dir=cli_run_dir_k3,
            agent_config=AgentConfig(
                temperature=0.2,
                max_tokens=4096,
                draft_candidates=3,
                draft_retry_temperature=0.8,
            ),
            task_ids=["smoke_param_larch_wider"],
            workers=1,
            resume=True,
            repo_root=repo_root,
        )


@pytest.mark.integration
def test_v2_startgc_alternatives_hero_edits_and_cheats() -> None:
    repo_root = find_repo_root()

    with CliWorker(repo_root=repo_root) as cli, ViewerWorker(repo_root=repo_root) as viewer:
        # 1. Pure-StartGC orchid PASSES gen_orchid_raceme; tiny GC cloud FAILS total_segment_length
        t_orchid = _load_task(repo_root, "tasks.json", "gen_orchid_raceme", version=2)
        good_gc_orchid = (
            "settings { derivations = 16; width_scale = 1; }\n"
            "fn petal_w(t) = 0.14 * sin(180 * clamp(t, 0, 1));\n"
            "axiom:\n"
            "  [ /(30)  &(62) BasalLeaf ] [ /(150) &(64) BasalLeaf ] [ /(270) &(60) BasalLeaf ]\n"
            "  Stem(0, 12);\n"
            "Stem(k, n) :\n"
            "  when k < n ->\n"
            "    '(1) ContourSides(6) ContourCircle !(0.036 - 0.0014 * k) StartGC\n"
            "      &(4.5) +(2.2 * sin(k * 90)) !(0.034 - 0.0014 * k) F(0.24)\n"
            "    EndGC\n"
            "    BloomNode(k)\n"
            "    Stem(k + 1, n)\n"
            "  else ->\n"
            "    '(1) ContourSides(6) ContourCircle !(0.016) StartGC !(0.010) F(0.18) EndGC;\n"
            "BloomNode(k) :\n"
            "  when k >= 4 ->\n"
            "    [ /(k * 140) &(66) '(1) ContourSides(5) ContourCircle !(0.012) StartGC "
            "F(0.14) EndGC OrchidBloom ]\n"
            "  else -> empty;\n"
            "BasalLeaf as\n"
            "  '(1) ContourSides(6) ContourCup(0.22) !(0.02) StartGC\n"
            "  &(10) !(0.12) F(0.26) &(14) !(0.14) F(0.28) &(18) !(0) F(0.22) EndGC;\n"
            "OrchidBloom ->\n"
            "  [ /(0)   &(52) Petal ] [ /(72)  &(52) Petal ] [ /(144) &(52) Petal ]\n"
            "  [ /(216) &(52) Petal ] [ /(288) &(52) Petal ];\n"
            "Petal as\n"
            "  '(5) ContourSides(6) ContourCup(0.26) !(0) StartGC\n"
            "  !(petal_w(0.35)) F(0.12) !(petal_w(0.70)) F(0.12) !(0) F(0.08) EndGC;\n"
        )
        verif_orch, out_orch = _eval_candidate(
            t_orchid, good_gc_orchid, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert verif_orch.stats is not None
        assert verif_orch.stats["geometry"]["segment_count"] == 0
        assert all(o.passed for o in out_orch), out_orch

        # Tiny GC petal cloud with < 2.0 total_segment_length FAILS even with StartGC
        cheat_tiny_orchid = (
            "settings { derivations = 8; width_scale = 1; }\n"
            "fn p(t) = 0.05 * clamp(t, 0, 1);\n"
            "axiom: f(1.6) Cloud(0, 22);\n"
            "Cloud(i, n) :\n"
            "  when i < n ->\n"
            "    [ /(i * 17) &(40) '(5) ContourSides(5) ContourCup(0.2) !(0) StartGC\n"
            "      !(p(0.5)) F(0.03) !(0) F(0.02) EndGC ] Cloud(i + 1, n)\n"
            "  else -> '(1) !(0.01) F(0.02);\n"
        )
        _, out_tiny_orch = _eval_candidate(
            t_orchid, cheat_tiny_orchid, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not all(o.passed for o in out_tiny_orch)
        assert any(
            o.kind == "stats_range" and "total_segment_length" in o.summary and not o.passed
            for o in out_tiny_orch
        ), out_tiny_orch

        # 2. Lockstep `[ StartGC ... EndGC ]` order-1 cascade bonsai PASSES gen_cascade_bonsai,
        #    while `[ [ ... ] ]` order-2 wrapper cheat FAILS max_root_order=1.
        t_bonsai = _load_task(repo_root, "tasks.json", "gen_cascade_bonsai", version=2)
        good_lockstep_bonsai = (
            "settings { derivations = 14; width_scale = 1; }\n"
            "axiom:\n"
            "  [ '(2) ContourSides(8) ContourCircle !(0.24) StartGC TrunkGC(0, 8) EndGC ]\n"
            "  TrunkFrames(0, 8);\n"
            "TrunkGC(k, n) :\n"
            "  when k < n ->\n"
            "    &(lerp(20, 25, k / n)) +(8 * sin(k * 90)) !(lerp(0.22, 0.06, k / n)) F(0.52)\n"
            "    TrunkGC(k + 1, n)\n"
            "  else -> !(0.03) F(0.35);\n"
            "TrunkFrames(k, n) :\n"
            "  when k < n ->\n"
            "    &(lerp(20, 25, k / n)) +(8 * sin(k * 90)) f(0.52)\n"
            "    [ /(k * 120) &(45) $ PadBough(0.55, 0.05, 2) ]\n"
            "    TrunkFrames(k + 1, n)\n"
            "  else -> [ &(30) $ PadBough(0.48, 0.04, 2) ];\n"
            "PadBough(l, w, d) :\n"
            "  when d > 0 ->\n"
            "    '(2) !(w) F(l)\n"
            "    [ +(36) PadBough(l * 0.72, w * 0.7, d - 1) ]\n"
            "    [ -(36) PadBough(l * 0.72, w * 0.7, d - 1) ]\n"
            "  else ->\n"
            "    '(2) !(w) F(l * 0.5) [ +(25) LeafPad ] [ -(25) LeafPad ] LeafPad;\n"
            "LeafPad as\n"
            "  '(1) { . +(32) f(0.28) -(64) f(0.28) -(116) f(0.28) -(64) f(0.28) };\n"
        )
        verif_bonsai, out_bonsai = _eval_candidate(
            t_bonsai, good_lockstep_bonsai, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert verif_bonsai.stats is not None
        assert all(o.passed for o in out_bonsai), out_bonsai

        cheat_wrapped_bonsai = good_lockstep_bonsai.replace(
            "axiom:\n  [ '(2)", "axiom:\n  [ [ '(2)"
        ).replace(
            "TrunkGC(0, 8) EndGC ]\n  TrunkFrames(0, 8);",
            "TrunkGC(0, 8) EndGC ] ]\n  [ [ TrunkFrames(0, 8) ] ];",
        )
        _, out_wrap_bonsai = _eval_candidate(
            t_bonsai, cheat_wrapped_bonsai, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_wrap_bonsai if o.kind == "branch_order_growth"][0].passed

        # 3. struct_oak_add_secondary_twigs on hero_oak_starter:
        #    `[ [ ... ] ]` wrapper FAILS; pure-StartGC twigs off OakFork PASS (count_gc_spans=True)
        t_v2_oak_twigs = _load_task(
            repo_root, "tasks.json", "struct_oak_add_secondary_twigs", version=2
        )
        hero_oak_src = (repo_root / t_v2_oak_twigs.starter_path).read_text(encoding="utf-8")

        cheat_hero_oak_wrap = hero_oak_src.replace("OakCrownHub;", "[ [ OakCrownHub ] ];")
        _, out_hero_wrap = _eval_candidate(
            t_v2_oak_twigs, cheat_hero_oak_wrap, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert not [o for o in out_hero_wrap if o.kind == "branch_order_growth"][0].passed

        good_gc_oak_twigs = hero_oak_src.replace(
            "    OakLeafCluster(leaf_scale * 1.04, sgn)\n"
            "    OakLeafCluster(leaf_scale * 0.94, -sgn)\n"
            "    OakFork(l * 0.72, oak_taper(w, bough_taper), k - 1, -sgn)",
            "    [ +(40.0 * sgn) /(18.0 * sgn) $ OakGcTwig(l * 0.56, max(0.018, w * 0.48)) ]\n"
            "    [ -(38.0 * sgn) /(-18.0 * sgn) $ OakGcTwig(l * 0.52, max(0.018, w * 0.46)) ]\n"
            "    OakLeafCluster(leaf_scale * 1.04, sgn)\n"
            "    OakFork(l * 0.72, oak_taper(w, bough_taper), k - 1, -sgn)",
        ) + (
            "\nOakGcTwig(tl, tw) ->\n"
            "  '(2) ContourSides(5) ContourCircle !(tw) StartGC\n"
            "    F(tl * 0.55) +(8.0) !(max(0.012, tw * 0.72)) F(tl * 0.45)\n"
            "  EndGC\n"
            "  OakLeafCluster(leaf_scale * 0.85, 1);\n"
        )
        _, out_gc_oak_twigs = _eval_candidate(
            t_v2_oak_twigs, good_gc_oak_twigs, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_gc_oak_twigs), out_gc_oak_twigs

        # 4. Reference hero edits on v2 starters: param oak wider, param pine droop,
        #    struct willow ?P ground prune, struct vine ?P box prune, struct pine fn+cones
        t_v2_oak_wide = _load_task(repo_root, "tasks.json", "param_oak_wider_crown", version=2)
        good_v2_oak_wide = hero_oak_src.replace(
            "let bough_len    = 1.44;", "let bough_len    = 2.10;"
        )
        _, out_oak_wide = _eval_candidate(
            t_v2_oak_wide, good_v2_oak_wide, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_oak_wide), out_oak_wide

        t_v2_pine_droop = _load_task(repo_root, "tasks.json", "param_pine_steeper_droop", version=2)
        hero_pine_src = (repo_root / t_v2_pine_droop.starter_path).read_text(encoding="utf-8")
        good_v2_pine_droop = hero_pine_src.replace(
            "let branch_pitch = 66.0;", "let branch_pitch = 84.0;"
        ).replace(
            "let droop        = 0.032;", "let droop        = 0.22;"
        )
        _, out_pine_droop = _eval_candidate(
            t_v2_pine_droop, good_v2_pine_droop, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_pine_droop), out_pine_droop

        t_v2_willow = _load_task(
            repo_root, "tasks.json", "struct_willow_ground_prune_qp", version=2
        )
        hero_willow_src = (repo_root / t_v2_willow.starter_path).read_text(encoding="utf-8")
        good_v2_willow = (
            hero_willow_src.replace(
                "$ &(54.0) WillowTassel(", "$ &(54.0) ?P(0, 0, 0) WillowTassel("
            )
            .replace("$ &(58.0) WillowTassel(", "$ &(58.0) ?P(0, 0, 0) WillowTassel(")
            .replace("$ &(68.0) WillowTassel(", "$ &(68.0) ?P(0, 0, 0) WillowTassel(")
            .replace("$ &(74.0) WillowTassel(", "$ &(74.0) ?P(0, 0, 0) WillowTassel(")
            .replace(
                "WillowTassel(step_l, w, k, sgn) :\n  when k > 0 ->",
                "?P(_, y, _) < WillowTassel(step_l, w, k, sgn) :\n"
                "  when y <= 0.65 -> WillowLeaf(leaf_len * 0.85)\n"
                "  when k > 0 ->",
            )
            .replace(
                "WillowTassel(step_l * 0.98, max(0.006, w * 0.90), k - 1, -sgn)",
                "?P(0, 0, 0) WillowTassel(step_l * 0.98, max(0.006, w * 0.90), k - 1, -sgn)",
            )
            + "\n?P(_, _, _) -> empty;\n"
        )
        _, out_v2_willow = _eval_candidate(
            t_v2_willow, good_v2_willow, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_v2_willow), out_v2_willow

        t_v2_vine = _load_task(repo_root, "tasks.json", "struct_vine_box_prune_qp", version=2)
        hero_vine_src = (repo_root / t_v2_vine.starter_path).read_text(encoding="utf-8")
        assert "$\n      VineRunner(" in hero_vine_src
        good_v2_vine = (
            hero_vine_src.replace(
                "$\n      VineRunner(", "$\n      ?P(0, 0, 0) VineRunner("
            )
            .replace("$ LateralShoot(", "$ ?P(0, 0, 0) LateralShoot(")
            .replace(
                "VineRunner(l, w, k, sgn) :\n  when k > 0 ->",
                "?P(x, _, z) < VineRunner(l, w, k, sgn) :\n"
                "  when abs(x) > 2.4 || abs(z) > 2.4 -> empty\n"
                "  when k > 0 ->",
            )
            .replace(
                "VineRunner(l * 0.94, max(0.014, w * 0.88), k - 1, -sgn)",
                "?P(0, 0, 0) VineRunner(l * 0.94, max(0.014, w * 0.88), k - 1, -sgn)",
            )
            .replace(
                "LateralShoot(l, w, m, sgn) :\n  when m > 0 ->",
                "?P(x, _, z) < LateralShoot(l, w, m, sgn) :\n"
                "  when abs(x) > 2.4 || abs(z) > 2.4 -> empty\n"
                "  when m > 0 ->",
            )
            .replace(
                "LateralShoot(l * 0.84, max(0.010, w * 0.82), m - 1, -sgn)",
                "?P(0, 0, 0) LateralShoot(l * 0.84, max(0.010, w * 0.82), m - 1, -sgn)",
            )
            + "\n?P(_, _, _) -> empty;\n"
        )
        assert good_v2_vine != hero_vine_src
        _, out_v2_vine = _eval_candidate(
            t_v2_vine, good_v2_vine, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_v2_vine), out_v2_vine

        t_v2_pine_cones = _load_task(repo_root, "tasks.json", "struct_pine_add_fn_cones", version=2)
        good_v2_pine_cones = (
            hero_pine_src.replace(
                "settings {",
                "fn cone_prof(t) = 0.085 * sin(180 * clamp(t, 0, 1));\nsettings {",
            ).replace(
                "PineBough(l, w, rem, sgn) :\n  when rem > 1 ->",
                "PineBough(l, w, rem, sgn) :\n  when rem > 1 ->\n"
                "    [ +(24 * sgn) $ &(68) PineCone ]",
            )
            + "\nPineCone as\n"
            "  '(6) ContourSides(7) ContourCircle !(0) StartGC\n"
            "  !(cone_prof(0.25)) F(0.08) !(cone_prof(0.55)) F(0.10)\n"
            "  !(cone_prof(0.80)) F(0.08) !(0) F(0.04) EndGC;\n"
        )
        _, out_v2_pcones = _eval_candidate(
            t_v2_pine_cones, good_v2_pine_cones, cli=cli, viewer=viewer, repo_root=repo_root
        )
        assert all(o.passed for o in out_v2_pcones), out_v2_pcones
