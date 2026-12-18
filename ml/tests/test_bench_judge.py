"""Offline unit tests for the calibrated VLM visual judge, gallery isolation, and calibration."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from rubberplant_ai.bench import (
    DEV_CALIBRATION_TASK_IDS,
    JUDGE_AXES,
    JudgeParseError,
    build_judge_system_prompt,
    build_judge_user_message,
    calibrate_judge_on_v1,
    compute_calibration_metrics,
    compute_file_sha256,
    generate_bench_gallery,
    judge_benchmark_run,
    parse_judge_response,
    quadratic_weighted_kappa,
)
from rubberplant_ai.bench.judge import _match_v1_runs_to_baselines
from rubberplant_ai.bridge import find_repo_root
from rubberplant_ai.clients import ImagePart, MockModelClient, ModelProfile, Pricing, TextPart

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _sample_stats(
    *, height: float, cw: float, segs: int, ax_segs: int, wmax: float
) -> dict[str, Any]:
    return {
        "derivation": {"steps": 10, "derived_modules": 100, "drawing_modules": 200},
        "geometry": {
            "bbox": {
                "min": [-cw / 2, 0.0, -cw / 2],
                "max": [cw / 2, height, cw / 2],
                "extent": [cw, height, cw],
            },
            "height": height,
            "crown_width": cw,
            "aspect_ratio": height / cw,
            "segment_count": segs,
            "polygon_count": 20,
            "gc_count": 4,
            "surface_count": 0,
            "total_segment_length": 40.0,
            "width_min": 0.02,
            "width_max": wmax,
            "center_of_mass": [0.0, height * 0.5, 0.0],
            "lean": [0.02, -0.01],
            "branch_order": [
                {"order": 0, "segment_count": 2, "total_length": 4.0, "polygon_count": 0},
                {
                    "order": 1,
                    "segment_count": max(0, ax_segs - 2),
                    "total_length": 36.0,
                    "polygon_count": 20,
                },
            ],
        },
    }


def _make_run_dir(
    run_dir: Path, *, model: str, rows: list[dict[str, Any]], think: str | None = "medium"
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    for row in rows:
        tid = row["task_id"]
        art = run_dir / "artifacts" / tid
        art.mkdir(parents=True, exist_ok=True)
        if row.get("starter_png_rel"):
            (run_dir / row["starter_png_rel"]).write_bytes(_TINY_PNG)
        if (
            row.get("final_ok")
            and row.get("final_png_rel")
            and not str(row["final_png_rel"]).startswith("..")
        ):
            (run_dir / row["final_png_rel"]).write_bytes(_TINY_PNG)
    (run_dir / "run_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "benchmark": {"suite": "full", "sha256": "benchsha"},
                "model": {"provider": "gemini", "model": model},
                "generation": {"thinking_level": think},
                "git": {"sha": "deadbeef"},
                "prompt_pack": {"sha256": "packsha"},
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "summary.json").write_text(
        json.dumps(
            {
                "suite": "full",
                "model": model,
                "overall": {"task_count": len(rows)},
                "by_category": {},
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "results.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )


def test_judge_prompt_and_zero_leakage_user_message() -> None:
    repo_root = find_repo_root()
    prompt, sha = build_judge_system_prompt(repo_root / "benchmarks" / "v2" / "rubric.md")
    assert len(sha) == 64
    assert "Axis 1: Botanical Plausibility" in prompt
    assert "Axis 2: Instruction & Edit Fidelity" in prompt
    assert "Axis 3: 3D Fullness & Organ Cleanliness" in prompt
    # Deterministic hash (and visual anchor sheet alters hash and attaches Calibration Sheet)
    assert build_judge_system_prompt(repo_root / "benchmarks" / "v2" / "rubric.md")[1] == sha
    anchors_p = repo_root / "benchmarks" / "v2" / "judge" / "anchors_v1_dev.png"
    assert anchors_p.is_file()
    anchored_prompt, anchored_sha = build_judge_system_prompt(
        repo_root / "benchmarks" / "v2" / "rubric.md",
        anchors_image_path=anchors_p,
    )
    assert anchored_sha != sha
    assert "Visual Calibration Reference Sheet" in anchored_prompt
    assert "Panel D" not in prompt
    assert "Panel A" not in prompt
    with pytest.raises(FileNotFoundError):
        build_judge_system_prompt(repo_root / "benchmarks" / "v2" / "missing_rubric.md")
    with pytest.raises(FileNotFoundError):
        build_judge_system_prompt(
            repo_root / "benchmarks" / "v2" / "rubric.md",
            anchors_image_path=repo_root / "benchmarks" / "v2" / "missing_anchors.png",
        )

    starter_st = _sample_stats(height=5.0, cw=3.0, segs=40, ax_segs=45, wmax=0.30)
    final_st = _sample_stats(height=5.2, cw=4.5, segs=0, ax_segs=60, wmax=0.45)

    edit_msg = build_judge_user_message(
        category="param_edit",
        instruction="Widen the crown by 35%.",
        final_stats=final_st,
        starter_stats=starter_st,
        final_png=_TINY_PNG,
        starter_png=_TINY_PNG,
        anchors_png=_TINY_PNG,
    )
    imgs = [p for p in edit_msg.parts if isinstance(p, ImagePart)]
    texts = "\n".join(p.text for p in edit_msg.parts if isinstance(p, TextPart))
    assert len(imgs) == 3
    assert "Calibration Reference Sheet" in texts
    assert "axial_segments=60" in texts
    assert "width_max: 0.3 -> 0.45" in texts
    assert "crown_width: 3 -> 4.5" in texts
    assert "STARTER plant" in texts
    # No candidate model or assertion verdict leakage
    assert "constraint_pass" not in texts
    assert "silhouette_width_ratio" not in texts
    assert "gemini-4-carbon" not in texts

    gen_msg = build_judge_user_message(
        category="generation",
        instruction="Create an arching orchid.",
        final_stats=final_st,
        starter_stats=None,
        final_png=_TINY_PNG,
        starter_png=None,
    )
    assert len([p for p in gen_msg.parts if isinstance(p, ImagePart)]) == 1


def test_parse_judge_response_strict_validation() -> None:
    good = parse_judge_response(
        '{"botanical_plausibility": 4, "instruction_fidelity": 5, '
        '"fullness_and_organs": 3, "rationale": "Natural taper and clear edit."}'
    )
    assert (
        good.botanical_plausibility,
        good.instruction_fidelity,
        good.fullness_and_organs,
    ) == (4, 5, 3)
    assert good.composite == 4.0

    fenced = parse_judge_response(
        'Here is my score:\n```json\n{"botanical_plausibility": 2, "instruction_fidelity": 3, '
        '"fullness_and_organs": 2, "rationale": "Stiff symmetry in TOP view."}\n```'
    )
    assert fenced.botanical_plausibility == 2

    # RubberPlant polygon `{ . }` braces in surrounding prose must NOT break JSON extraction
    prose_with_rp = (
        'The leaf uses `{ . }` polygons with good volume. '
        '{"botanical_plausibility": 4, "instruction_fidelity": 4, '
        '"fullness_and_organs": 4, "rationale": "Clean `{ . }` polygons."}'
    )
    assert parse_judge_response(prose_with_rp).botanical_plausibility == 4

    # Conflicting duplicate JSON score objects must fail closed (both unfenced & separately fenced)
    conflicting = (
        '{"botanical_plausibility": 4, "instruction_fidelity": 4, '
        '"fullness_and_organs": 4, "rationale": "first"} '
        '{"botanical_plausibility": 2, "instruction_fidelity": 2, '
        '"fullness_and_organs": 2, "rationale": "second"}'
    )
    with pytest.raises(JudgeParseError, match="conflicting"):
        parse_judge_response(conflicting)

    conflicting_fenced = (
        '```json\n{"botanical_plausibility": 1, "instruction_fidelity": 1, '
        '"fullness_and_organs": 1, "rationale": "draft"}\n```\n'
        '```json\n{"botanical_plausibility": 5, "instruction_fidelity": 5, '
        '"fullness_and_organs": 5, "rationale": "final"}\n```'
    )
    with pytest.raises(JudgeParseError, match="conflicting"):
        parse_judge_response(conflicting_fenced)

    long_rat = parse_judge_response(
        json.dumps(
            {
                "botanical_plausibility": 5,
                "instruction_fidelity": 5,
                "fullness_and_organs": 5,
                "rationale": "x " * 400,
            }
        )
    )
    assert len(long_rat.rationale) <= 600 and long_rat.rationale.endswith("...")

    bad_payloads = [
        "no json here",
        json.dumps(
            {
                "botanical_plausibility": 0,
                "instruction_fidelity": 3,
                "fullness_and_organs": 3,
                "rationale": "bad",
            }
        ),
        json.dumps(
            {
                "botanical_plausibility": 6,
                "instruction_fidelity": 3,
                "fullness_and_organs": 3,
                "rationale": "bad",
            }
        ),
        json.dumps(
            {
                "botanical_plausibility": 3.5,
                "instruction_fidelity": 3,
                "fullness_and_organs": 3,
                "rationale": "bad",
            }
        ),
        json.dumps(
            {
                "botanical_plausibility": True,
                "instruction_fidelity": 3,
                "fullness_and_organs": 3,
                "rationale": "bad",
            }
        ),
        json.dumps(
            {
                "botanical_plausibility": "4",
                "instruction_fidelity": 3,
                "fullness_and_organs": 3,
                "rationale": "bad",
            }
        ),
        json.dumps(
            {"botanical_plausibility": 3, "instruction_fidelity": 3, "rationale": "missing axis"}
        ),
        json.dumps(
            {
                "botanical_plausibility": 3,
                "instruction_fidelity": 3,
                "fullness_and_organs": 3,
                "rationale": "   ",
            }
        ),
        (
            '{"botanical_plausibility": 3, "botanical_plausibility": 4, '
            '"instruction_fidelity": 3, "fullness_and_organs": 3, "rationale": "dup"}'
        ),
        (
            '{"botanical_plausibility": NaN, "instruction_fidelity": 3, '
            '"fullness_and_organs": 3, "rationale": "nan"}'
        ),
    ]
    for bad in bad_payloads:
        with pytest.raises(JudgeParseError):
            parse_judge_response(bad)


def test_judge_benchmark_run_fail_closed_retry_resume_and_isolation(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    secret = tmp_path / "escape.png"
    secret.write_bytes(_TINY_PNG)
    st = _sample_stats(height=4.0, cw=2.5, segs=30, ax_segs=30, wmax=0.25)

    rows = [
        {
            "task_id": "t_edit_retry",
            "category": "param_edit",
            "instruction": "Widen crown",
            "final_ok": True,
            "starter_png_rel": "artifacts/t_edit_retry/starter.png",
            "final_png_rel": "artifacts/t_edit_retry/final.png",
            "starter_stats": st,
            "final_stats": st,
            "constraint_pass_all": False,  # must never leak to judge!
            "assertions": [
                {"kind": "edit_preservation", "passed": False, "summary": "SECRET_FAIL"}
            ],
        },
        {
            "task_id": "t_gen_ok",
            "category": "generation",
            "instruction": "Create a fern",
            "final_ok": True,
            "final_png_rel": "artifacts/t_gen_ok/final.png",
            "final_stats": st,
            "constraint_pass_all": True,
        },
        {
            "task_id": "t_failed_compile",
            "category": "generation",
            "instruction": "Broken task",
            "final_ok": False,
            "final_png_rel": None,
            "final_stats": None,
        },
        {
            "task_id": "t_path_escape",
            "category": "generation",
            "instruction": "Escape test",
            "final_ok": True,
            "final_png_rel": "../escape.png",
            "final_stats": st,
        },
    ]
    _make_run_dir(run_dir, model="gemini-4-carbon", rows=rows)

    # Refuse writing into human_scores.json, *.human_scores.json, and case variants
    vision_profile = ModelProfile(
        provider="mock",
        provider_alias="mock",
        model="mock-judge-v1",
        supports_vision=True,
        pricing=Pricing(input_per_million_usd=1.0, output_per_million_usd=2.0),
    )
    for bad_name in ("human_scores.json", "Human_Scores.json", "model.human_scores.json"):
        with pytest.raises(ValueError, match="refusing to write"):
            judge_benchmark_run(
                run_dir,
                client_factory=lambda: MockModelClient(["{}"], profile=vision_profile),
                out_path=run_dir / bad_name,
            )

    # Refuse non-vision judge model
    novision_profile = ModelProfile(
        provider="mock", provider_alias="mock", model="text-only", supports_vision=False
    )
    with pytest.raises(ValueError, match="vision-capable"):
        judge_benchmark_run(
            run_dir,
            client_factory=lambda: MockModelClient(["{}"], profile=novision_profile),
        )

    calls_seen: list[str] = []

    def _responder(call: Any) -> str:
        all_txt = "\n".join(
            p.text for m in call.messages for p in m.parts if isinstance(p, TextPart)
        )
        # Ensure zero assertion/model-name leakage
        assert "SECRET_FAIL" not in all_txt
        assert "gemini-4-carbon" not in all_txt
        calls_seen.append(all_txt)
        if "Widen crown" in all_txt:
            # Fail parse on attempt 1, succeed on attempt 2
            if "could not be parsed" not in all_txt:
                return "I give it 4 out of 5!"
            return (
                '{"botanical_plausibility": 4, "instruction_fidelity": 5, '
                '"fullness_and_organs": 4, "rationale": "Wide organic crown."}'
            )
        return (
            '{"botanical_plausibility": 3, "instruction_fidelity": 4, '
            '"fullness_and_organs": 3, "rationale": "Decent 3D fern rosette."}'
        )

    res = judge_benchmark_run(
        run_dir,
        client_factory=lambda: MockModelClient(responder=_responder, profile=vision_profile),
        thinking_level="low",
        workers=1,
    )

    # Only 2 rendered valid tasks called API (2 calls for retry + 1 for gen = 3 calls total);
    # t_failed_compile and t_path_escape scored 1/1/1 with 0 API calls!
    assert len(calls_seen) == 3
    assert res["scores"]["t_edit_retry"]["attempts"] == 2
    assert res["scores"]["t_edit_retry"]["instruction_fidelity"] == 5
    assert res["scores"]["t_gen_ok"]["attempts"] == 1
    assert res["scores"]["t_failed_compile"]["skipped_api"] is True
    assert res["scores"]["t_failed_compile"]["composite"] == 1.0
    assert res["scores"]["t_path_escape"]["skipped_api"] is True
    assert res["scores"]["t_path_escape"]["composite"] == 1.0
    assert res["summary"]["overall"]["judged_count"] == 4
    assert res["summary"]["overall"]["rendered_count"] == 2
    assert res["summary"]["overall"]["skipped_failed_count"] == 2
    assert (run_dir / "vlm_judge_scores.json").is_file()
    assert not (run_dir / "human_scores.json").exists()

    # Resume with matching judge makes 0 API calls
    resumed_calls = 0

    def _fail_if_called(_call: Any) -> str:
        nonlocal resumed_calls
        resumed_calls += 1
        return "{}"

    resumed = judge_benchmark_run(
        run_dir,
        client_factory=lambda: MockModelClient(responder=_fail_if_called, profile=vision_profile),
        thinking_level="low",
        workers=1,
        resume=True,
    )
    assert resumed_calls == 0
    assert resumed["scores"] == res["scores"]

    # Resume with mismatched thinking_level raises without clobbering file
    with pytest.raises(ValueError, match="judge_thinking_level"):
        judge_benchmark_run(
            run_dir,
            client_factory=lambda: MockModelClient(
                responder=_fail_if_called, profile=vision_profile
            ),
            thinking_level="medium",
            workers=1,
            resume=True,
        )

    # Resume rejects overwritten candidate run with different prompt_pack or generation config
    manifest_p = run_dir / "run_manifest.json"
    orig_manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
    for _mutated_key, mutate_fn, expected_msg in (
        (
            "prompt_pack",
            lambda m: {**m, "prompt_pack": {"sha256": "different_pack"}},
            "prompt_pack_sha256",
        ),
        (
            "generation",
            lambda m: {**m, "generation": {"thinking_level": "xhigh"}},
            "candidate_config_sha256",
        ),
    ):
        manifest_p.write_text(json.dumps(mutate_fn(orig_manifest)), encoding="utf-8")
        with pytest.raises(ValueError, match=expected_msg):
            judge_benchmark_run(
                run_dir,
                client_factory=lambda: MockModelClient(
                    responder=_fail_if_called, profile=vision_profile
                ),
                thinking_level="low",
                workers=1,
                resume=True,
            )
    manifest_p.write_text(json.dumps(orig_manifest), encoding="utf-8")

    # Resume invalidates & re-judges changed final.png AND re-scores a task that fails rendering,
    # while still keeping unchanged tasks cached (1 API call total for the changed rendered task).
    alt_png = _TINY_PNG + b"\x00"
    (run_dir / "artifacts" / "t_gen_ok" / "final.png").write_bytes(alt_png)
    mutated_rows = [dict(r) for r in rows]
    mutated_rows[0]["final_ok"] = False  # t_edit_retry now fails rendering
    (run_dir / "results.jsonl").write_text(
        "\n".join(json.dumps(r) for r in mutated_rows) + "\n",
        encoding="utf-8",
    )
    rejudged_calls: list[str] = []

    def _rejudge_responder(call: Any) -> str:
        txt = "\n".join(p.text for m in call.messages for p in m.parts if isinstance(p, TextPart))
        rejudged_calls.append(txt)
        return (
            '{"botanical_plausibility": 5, "instruction_fidelity": 5, '
            '"fullness_and_organs": 5, "rationale": "Updated high-quality fern."}'
        )

    resumed_after_change = judge_benchmark_run(
        run_dir,
        client_factory=lambda: MockModelClient(
            responder=_rejudge_responder, profile=vision_profile
        ),
        thinking_level="low",
        workers=1,
        resume=True,
    )
    assert len(rejudged_calls) == 1
    assert "Create a fern" in rejudged_calls[0]
    assert resumed_after_change["scores"]["t_gen_ok"]["botanical_plausibility"] == 5
    assert resumed_after_change["scores"]["t_edit_retry"]["skipped_api"] is True
    assert resumed_after_change["scores"]["t_edit_retry"]["composite"] == 1.0
    assert resumed_after_change["scores"]["t_failed_compile"]["skipped_api"] is True

    # Double parse failure raises JudgeParseError cleanly
    with pytest.raises(JudgeParseError):
        judge_benchmark_run(
            run_dir,
            client_factory=lambda: MockModelClient(
                ["not json", "still not json"], profile=vision_profile
            ),
            task_ids=["t_gen_ok"],
            workers=1,
            out_path=tmp_path / "fail_out.json",
        )


def test_gallery_blind_by_default_and_show_vlm_judge_escapes_html(tmp_path: Path) -> None:
    run_dir = tmp_path / "gal_run"
    st = _sample_stats(height=4.0, cw=2.5, segs=30, ax_segs=30, wmax=0.25)
    _make_run_dir(
        run_dir,
        model="gemini-4-neon",
        rows=[
            {
                "task_id": "t1",
                "category": "generation",
                "instruction": "Make a palm",
                "final_status": "accepted",
                "final_ok": True,
                "compile_at_1": True,
                "compile_at_3": True,
                "zero_warning": True,
                "budget_pass": True,
                "render_pass": True,
                "constraint_pass_all": True,
                "constraint_pass_rate": 1.0,
                "assertions": [],
                "final_png_rel": "artifacts/t1/final.png",
                "final_stats": st,
                "final_rp": "axiom: F(1);",
            }
        ],
    )
    (run_dir / "vlm_judge_scores.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "judge_model": "judge<script>alert(1)</script>",
                "scores": {
                    "t1": {
                        "botanical_plausibility": 4,
                        "instruction_fidelity": 5,
                        "fullness_and_organs": 4,
                        "rationale": "Crisp crown <img src=x onerror=alert(2)>",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    # Default gallery MUST remain blind (zero VLM judge data in HTML!)
    blind_html = generate_bench_gallery(run_dir).read_text(encoding="utf-8")
    assert '<section class="panel-sec vlm-judge-box">' not in blind_html
    assert "VLM Judge (automated" not in blind_html
    assert "Crisp crown" not in blind_html
    assert "human_scores.json" in blind_html

    # Explicit show_vlm_judge=True renders escaped read-only VLM judge box
    shown_html = generate_bench_gallery(
        run_dir, out_path=run_dir / "gallery_with_vlm.html", show_vlm_judge=True
    ).read_text(encoding="utf-8")
    assert "vlm-judge-box" in shown_html
    assert "Plaus=4 · Fid=5 · 3D=4" in shown_html
    assert "<script>alert(1)</script>" not in shown_html
    assert "<img src=x onerror=alert(2)>" not in shown_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in shown_html
    assert "&lt;img src=x onerror=alert(2)&gt;" in shown_html
    assert "human_scores.json" in shown_html


def test_calibration_metrics_qwk_rank_concordance_and_gate() -> None:
    assert quadratic_weighted_kappa([1, 2, 3, 4, 5], [1, 2, 3, 4, 5]) == 1.0
    assert quadratic_weighted_kappa([3, 3, 3], [3, 3, 3]) == 1.0
    qwk_near = quadratic_weighted_kappa([1, 2, 3, 4, 5], [2, 2, 3, 4, 4])
    qwk_far = quadratic_weighted_kappa([1, 2, 3, 4, 5], [5, 4, 3, 2, 1])
    assert qwk_near is not None and qwk_far is not None and qwk_near > qwk_far

    # Build a synthetic 4-model x 12-task dataset (6 dev + 6 held-out across categories)
    held_tasks = [
        ("param_a", "param_edit"),
        ("param_b", "param_edit"),
        ("struct_a", "struct_edit"),
        ("struct_b", "struct_edit"),
        ("gen_a", "generation"),
        ("gen_b", "generation"),
    ]
    dev_tasks = [
        (tid, "generation" if tid.startswith("gen") else f"{tid.split('_')[0]}_edit")
        for tid in DEV_CALIBRATION_TASK_IDS
    ]
    model_base = {"carbon": 5, "neon": 4, "hydrogen": 3, "flash-lite": 1}

    perfect_records: list[dict[str, Any]] = []
    for mk, base in model_base.items():
        for tid, cat in [*dev_tasks, *held_tasks]:
            s = min(5, max(1, base))
            sc = {ax: s for ax in JUDGE_AXES}
            perfect_records.append(
                {
                    "model_key": mk,
                    "task_id": tid,
                    "category": cat,
                    "final_ok": mk != "flash-lite" or tid != "gen_b",
                    "human": sc,
                    "vlm": dict(sc),
                }
            )

    # Partial synthetic dataset (<156 held-out specimens) MUST fail default acceptance gate
    # unless coverage thresholds are explicitly overridden for unit tests.
    rep_partial = compute_calibration_metrics(perfect_records)
    assert rep_partial["acceptance_gate"]["checks"]["held_out_coverage_complete"] is False
    assert rep_partial["acceptance_gate"]["passed"] is False

    rep_ok = compute_calibration_metrics(
        perfect_records, min_held_out_models=4, min_held_out_specimens=24
    )
    assert rep_ok["acceptance_gate"]["passed"] is True
    ho = rep_ok["slices"]["held_out"]
    assert ho["composite"]["spearman_rho"] == 1.0
    assert ho["composite"]["mae"] == 0.0
    assert ho["ranking"]["human_overall"] == ["carbon", "neon", "hydrogen", "flash-lite"]
    assert ho["ranking"]["overall_strict_match"] is True
    assert ho["ranking"]["overall_no_inversion"] is True
    assert ho["ranking"]["overall_vlm_has_tie"] is False
    assert ho["ranking"]["generation_strict_match"] is True
    assert ho["ranking"]["generation_no_inversion"] is True

    # Constant judge (3/3/3 everywhere) MUST fail strict_match even if model names sort nicely
    const_records = [{**r, "vlm": {ax: 3 for ax in JUDGE_AXES}} for r in perfect_records]
    rep_const = compute_calibration_metrics(const_records)
    assert rep_const["acceptance_gate"]["passed"] is False
    assert rep_const["slices"]["held_out"]["ranking"]["overall_strict_match"] is False
    assert rep_const["slices"]["held_out"]["ranking"]["overall_vlm_has_tie"] is True

    # Self-preference bias flipping neon above carbon MUST fail acceptance gate & show bias!
    biased_records = []
    for r in perfect_records:
        vlm = dict(r["vlm"])
        if r["model_key"] == "carbon":
            vlm = {ax: 3 for ax in JUDGE_AXES}
        elif r["model_key"] == "neon":
            vlm = {ax: 5 for ax in JUDGE_AXES}
        biased_records.append({**r, "vlm": vlm})

    rep_bad = compute_calibration_metrics(biased_records)
    assert rep_bad["acceptance_gate"]["passed"] is False
    assert rep_bad["slices"]["held_out"]["ranking"]["overall_strict_match"] is False
    assert rep_bad["slices"]["held_out"]["ranking"]["overall_no_inversion"] is False
    assert rep_bad["slices"]["held_out"]["per_model"]["neon"]["signed_bias"] == 1.0
    assert rep_bad["slices"]["held_out"]["per_model"]["carbon"]["signed_bias"] == -2.0


def test_cli_bench_judge_and_calibrate_end_to_end(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    runs_dir = tmp_path / "runs"
    base_dir = tmp_path / "baselines"
    runs_dir.mkdir()
    base_dir.mkdir()

    st = _sample_stats(height=4.0, cw=2.5, segs=20, ax_segs=20, wmax=0.25)
    t_dev = DEV_CALIBRATION_TASK_IDS[0]
    t_ho = "gen_bamboo_grove"

    for stem, model_name, think, score_val in (
        ("m-high", "model-high", "medium", 5),
        ("m-low", "model-low", None, 2),
    ):
        rdir = runs_dir / f"full_{stem}"
        rows = [
            {
                "task_id": t_dev,
                "category": "param_edit",
                "instruction": "Edit azalea",
                "final_ok": True,
                "starter_png_rel": f"artifacts/{t_dev}/starter.png",
                "final_png_rel": f"artifacts/{t_dev}/final.png",
                "starter_stats": st,
                "final_stats": st,
            },
            {
                "task_id": t_ho,
                "category": "generation",
                "instruction": "Create bamboo",
                "final_ok": True,
                "final_png_rel": f"artifacts/{t_ho}/final.png",
                "final_stats": st,
            },
        ]
        _make_run_dir(rdir, model=model_name, rows=rows, think=think)
        (base_dir / f"{stem}.json").write_text(
            json.dumps(
                {"model": model_name, "run_manifest": {"generation": {"thinking_level": think}}}
            ),
            encoding="utf-8",
        )
        (base_dir / f"{stem}.human_scores.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "model": model_name,
                    "scores": {
                        t_dev: {ax: score_val for ax in JUDGE_AXES},
                        t_ho: {ax: score_val for ax in JUDGE_AXES},
                    },
                }
            ),
            encoding="utf-8",
        )

    mock_json = (
        '{"botanical_plausibility": 4, "instruction_fidelity": 4, '
        '"fullness_and_organs": 4, "rationale": "Clean mock score."}'
    )

    # 1. `rp-ai bench-judge` CLI
    proc_j = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "bench-judge",
            str(runs_dir / "full_m-high"),
            "--model",
            "mock:judge-cli",
            "--mock-response",
            mock_json,
            "--mock-response",
            mock_json,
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
    assert proc_j.returncode == 0, proc_j.stderr
    j_out = json.loads(proc_j.stdout)
    assert j_out["summary"]["overall"]["judged_count"] == 2
    assert (runs_dir / "full_m-high" / "vlm_judge_scores.json").is_file()

    # 2. `rp-ai bench-gallery --show-vlm-judge` CLI
    gal_out = tmp_path / "gal_vlm.html"
    proc_g = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "bench-gallery",
            str(runs_dir / "full_m-high"),
            "--show-vlm-judge",
            "-o",
            str(gal_out),
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=20.0,
        check=False,
    )
    assert proc_g.returncode == 0, proc_g.stderr
    assert "Clean mock score." in gal_out.read_text(encoding="utf-8")

    # 3. `rp-ai bench-judge-calibrate` CLI + namespaced cache check
    cal_out = tmp_path / "cal.json"
    cal_cache = tmp_path / "cache"
    proc_c = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "bench-judge-calibrate",
            "--v1-runs-dir",
            str(runs_dir),
            "--v1-baselines-dir",
            str(base_dir),
            "--model",
            "mock:judge-cal",
            "--thinking-level",
            "low",
            "--mock-response",
            mock_json,
            "--mock-response",
            mock_json,
            "--cache-dir",
            str(cal_cache),
            "--workers",
            "1",
            "-o",
            str(cal_out),
            "--json",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc_c.returncode == 0, proc_c.stderr
    cal_data = json.loads(proc_c.stdout)
    assert cal_data["slices"]["dev"]["n"] == 2
    assert cal_data["slices"]["held_out"]["n"] == 2
    assert cal_out.is_file()
    cache_matches = list(cal_cache.glob("mock_judge-cal_low_*/m-high.vlm_judge_scores.json"))
    assert len(cache_matches) == 1

    # Verify calibrate_judge_on_v1 also matches real local benchmarks/v1/ runs if present
    v1_runs = repo_root / "benchmarks" / "v1" / "runs"
    v1_base = repo_root / "benchmarks" / "v1" / "baselines"
    if (v1_runs / "full_gemini-4-carbon_medium" / "results.jsonl").is_file():
        vision_profile = ModelProfile(
            provider="mock", provider_alias="mock", model="mock-v1-check", supports_vision=True
        )
        dev_only = calibrate_judge_on_v1(
            v1_runs_dir=v1_runs,
            v1_baselines_dir=v1_base,
            client_factory=lambda: MockModelClient(
                responder=lambda _: mock_json, profile=vision_profile
            ),
            calibration_slice="dev",
            cache_dir=tmp_path / "real_v1_cache",
            workers=2,
            repo_root=repo_root,
        )
        assert dev_only["slices"]["dev"]["n"] == 24
        assert dev_only["slices"]["held_out"]["n"] == 0


def test_parallel_cancellation_missing_starter_empty_retry_and_run_matching(
    tmp_path: Path,
) -> None:
    # 1. Parallel mid-run failure cancels queued work and persists already-completed scores
    run_dir = tmp_path / "par_run"
    st = _sample_stats(height=4.0, cw=2.5, segs=20, ax_segs=20, wmax=0.25)
    rows = [
        {
            "task_id": f"t_{i}",
            "category": "generation",
            "instruction": f"Gen plant {i}",
            "final_ok": True,
            "final_png_rel": f"artifacts/t_{i}/final.png",
            "final_stats": st,
        }
        for i in range(6)
    ]
    _make_run_dir(run_dir, model="gemini-4-neon", rows=rows)
    vision_profile = ModelProfile(
        provider="mock", provider_alias="mock", model="mock-par", supports_vision=True
    )

    def _par_responder(call: Any) -> str:
        txt = "\n".join(p.text for m in call.messages for p in m.parts if isinstance(p, TextPart))
        if "Gen plant 1" in txt:
            return "unparseable garbage"
        if "Gen plant 0" in txt and "IMPORTANT:" not in txt:
            # Test empty response retry path (must NOT append empty assistant message)
            return ""
        return (
            '{"botanical_plausibility": 4, "instruction_fidelity": 4, '
            '"fullness_and_organs": 4, "rationale": "ok"}'
        )

    out_p = run_dir / "vlm_judge_scores.json"
    with pytest.raises(JudgeParseError):
        judge_benchmark_run(
            run_dir,
            client_factory=lambda: MockModelClient(
                responder=_par_responder, profile=vision_profile
            ),
            workers=2,
            out_path=out_p,
        )
    assert out_p.is_file()
    saved = json.loads(out_p.read_text(encoding="utf-8"))
    assert "t_0" in saved["scores"]
    assert saved["scores"]["t_0"]["attempts"] == 2
    assert "t_1" not in saved["scores"]

    # 2. Edit task missing starter.png must fail fast instead of silently running as generation
    bad_edit_dir = tmp_path / "missing_starter"
    _make_run_dir(
        bad_edit_dir,
        model="gemini-4-neon",
        rows=[
            {
                "task_id": "edit_no_starter",
                "category": "param_edit",
                "instruction": "Widen",
                "final_ok": True,
                "starter_png_rel": None,
                "final_png_rel": "artifacts/edit_no_starter/final.png",
                "final_stats": st,
            }
        ],
    )
    with pytest.raises(FileNotFoundError, match="starter.png"):
        judge_benchmark_run(
            bad_edit_dir,
            client_factory=lambda: MockModelClient(
                responder=lambda _: '{"botanical_plausibility":4,"instruction_fidelity":4,'
                '"fullness_and_organs":4,"rationale":"ok"}',
                profile=vision_profile,
            ),
            workers=1,
        )

    # 3. _match_v1_runs_to_baselines must NOT match wrong thinking_level via fallback
    r_root = tmp_path / "m_runs"
    b_root = tmp_path / "m_base"
    r_root.mkdir()
    b_root.mkdir()
    _make_run_dir(r_root / "full_low", model="gemini-4-neon", rows=rows[:1], think="low")
    (b_root / "neon-high.json").write_text(
        json.dumps({"run_manifest": {"generation": {"thinking_level": "high"}}}),
        encoding="utf-8",
    )
    (b_root / "neon-high.human_scores.json").write_text(
        json.dumps({"model": "gemini-4-neon", "scores": {"t_0": {ax: 4 for ax in JUDGE_AXES}}}),
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError, match="thinking_level='high'"):
        _match_v1_runs_to_baselines(r_root, b_root)

    # 4. Singleton run with mismatched provenance hash must raise ValueError
    (b_root / "neon-high.json").unlink()
    (b_root / "neon-high.human_scores.json").unlink()
    (b_root / "neon-low.json").write_text(
        json.dumps({"run_manifest": {"generation": {"thinking_level": "low"}}}),
        encoding="utf-8",
    )
    (b_root / "neon-low.human_scores.json").write_text(
        json.dumps(
            {
                "model": "gemini-4-neon",
                "benchmark_sha256": "WRONG_BENCH_SHA",
                "scores": {"t_0": {ax: 4 for ax in JUDGE_AXES}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="provenance mismatch"):
        _match_v1_runs_to_baselines(r_root, b_root)

    # 5. `bench-judge-calibrate -o *.human_scores.json` must fail fast before API calls
    repo_root = find_repo_root()
    proc_bad_out = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "bench-judge-calibrate",
            "--v1-runs-dir",
            str(r_root),
            "--v1-baselines-dir",
            str(b_root),
            "--model",
            "mock:never-called",
            "-o",
            str(tmp_path / "foo.human_scores.json"),
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=20.0,
        check=False,
    )
    assert proc_bad_out.returncode == 1
    assert "refusing to write" in proc_bad_out.stderr
    assert not (tmp_path / "foo.human_scores.json").exists()


def test_committed_v1_calibration_artifact_integrity() -> None:
    repo_root = find_repo_root()
    cal_path = repo_root / "benchmarks" / "v2" / "judge" / "calibration.v1.json"
    anchors_path = repo_root / "benchmarks" / "v2" / "judge" / "anchors_v1_dev.png"
    rubric_path = repo_root / "benchmarks" / "v2" / "rubric.md"
    assert cal_path.is_file() and anchors_path.is_file()

    cal = json.loads(cal_path.read_text(encoding="utf-8"))
    sel = cal["selected_judge"]
    assert sel["acceptance_gate"]["passed"] is True
    assert sel["visual_anchors_sha256"] == compute_file_sha256(anchors_path)
    _, live_prompt_sha = build_judge_system_prompt(rubric_path, anchors_image_path=anchors_path)
    assert sel["judge_prompt_sha256"] == live_prompt_sha
    # Every anchor source must belong strictly to the dev slice (zero held_out leakage)
    dev_set = set(DEV_CALIBRATION_TASK_IDS)
    assert len(cal["visual_anchor_sources"]) == 4
    for src in cal["visual_anchor_sources"]:
        assert src["slice"] == "dev"
        assert src["task_id"] in dev_set
