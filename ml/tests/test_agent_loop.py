"""Offline unit tests for 3-turn AgentRunner state machine, stats summary, and JSONL traces."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rubberplant_ai.agent import (
    AgentConfig,
    AgentRunner,
    VerificationResult,
    find_dead_rules,
    find_unexercised_rules,
    format_stats_summary,
    load_prompt_pack,
    sanitize_task_id,
)
from rubberplant_ai.bridge import ExecutionBudget, find_repo_root
from rubberplant_ai.clients import (
    CompletionResult,
    ImagePart,
    MockModelClient,
    ModelProfile,
    Pricing,
    Usage,
)

_FAKE_PNG = b"\x89PNG\r\n\x1a\nFAKE_CONTACT_SHEET"


def _make_stats(
    *,
    height: float = 4.0,
    crown_width: float = 2.0,
    segments: int = 10,
    dead_rule: bool = False,
) -> dict[str, Any]:
    firings = [
        {"line": 5, "predecessor": "A", "arity": 0, "count": 5},
        {"line": 6, "predecessor": "B", "arity": 0, "count": 0 if dead_rule else 3},
    ]
    return {
        "derivation": {
            "steps": 4,
            "time": None,
            "derived_modules": 40,
            "drawing_modules": 40,
            "max_bracket_depth": 2,
            "fixed_point_reached": False,
            "total_rule_firings": 8 if not dead_rule else 5,
            "rule_firings": firings,
        },
        "geometry": {
            "bbox": {
                "min": [-crown_width / 2, 0.0, -crown_width / 2],
                "max": [crown_width / 2, height, crown_width / 2],
                "extent": [crown_width, height, crown_width],
            },
            "height": height,
            "crown_width": crown_width,
            "aspect_ratio": height / crown_width if crown_width else None,
            "segment_count": segments,
            "polygon_count": 4,
            "gc_count": 1,
            "surface_count": 0,
            "total_segment_length": float(segments),
            "width_min": 0.1,
            "width_max": 0.5,
            "center_of_mass": [0.0, height / 2, 0.0],
            "lean": [0.0, 0.0],
            "branch_order": [
                {"order": 0, "segment_count": 4, "total_length": 4.0, "polygon_count": 0},
                {
                    "order": 1,
                    "segment_count": segments - 4,
                    "total_length": 6.0,
                    "polygon_count": 4,
                },
            ],
        },
    }


@dataclass
class _ScriptedVerifier:
    outcomes: dict[str, VerificationResult]
    calls: list[tuple[str, Path | None, int]]

    def __init__(self, outcomes: dict[str, VerificationResult]) -> None:
        self.outcomes = outcomes
        self.calls = []

    def verify(
        self,
        source: str,
        *,
        base_dir: Path | None,
        seed: int,
        budget: ExecutionBudget,
        contact_sheet_size: int,
    ) -> VerificationResult:
        del budget, contact_sheet_size
        self.calls.append((source.strip(), base_dir, seed))
        key = source.strip()
        if key in self.outcomes:
            return self.outcomes[key]
        return VerificationResult(
            ok=False,
            status="compile_error",
            diagnostics=(f"unmocked: {key}",),
        )


def _ok_verif(
    *,
    height: float = 4.0,
    crown_width: float = 2.0,
    dead_rule: bool = False,
) -> VerificationResult:
    return VerificationResult(
        ok=True,
        status="ok",
        stats=_make_stats(height=height, crown_width=crown_width, dead_rule=dead_rule),
        contact_sheet_png=_FAKE_PNG,
        foreground_pixels=1234,
    )


def _err_verif(
    status: str = "compile_error",
    diag: str = "syntax error",
    *,
    check_ok: bool = False,
    stats_ok: bool = False,
    render_ok: bool = False,
) -> VerificationResult:
    return VerificationResult(
        ok=False,
        status=status,  # type: ignore[arg-type]
        diagnostics=(diag,),
        check_ok=check_ok,
        stats_ok=stats_ok,
        render_ok=render_ok,
    )


def _completion(text: str, *, thinking: str | None = None) -> CompletionResult:
    return CompletionResult(
        text=text,
        usage=Usage(input_tokens=100, output_tokens=30, cached_tokens=20),
        latency_ms=12.5,
        model="mock-v1",
        finish_reason="stop",
        thinking=thinking,
    )


def test_branch_turn1_clean_then_accept_2_calls(tmp_path: Path) -> None:
    v1 = "axiom: F;"
    verifier = _ScriptedVerifier({v1: _ok_verif()})
    client = MockModelClient(
        [_completion(f"```rp\n{v1}\n```", thinking="drafted"), "<ACCEPT/>"],
        profile=ModelProfile(
            provider="mock",
            provider_alias="mock",
            model="mock-v1",
            supports_vision=True,
            pricing=Pricing(input_per_million_usd=1.0, output_per_million_usd=4.0),
        ),
    )
    runner = AgentRunner(client, verifier, prompt_pack=load_prompt_pack(find_repo_root()))
    trace_path = tmp_path / "traces.jsonl"
    artifacts_dir = tmp_path / "artifacts"

    res = runner.run_generate(
        "Make a stem.",
        task_id="../weird/task:01",
        artifacts_dir=artifacts_dir,
        trace_jsonl=trace_path,
    )

    assert res.final_status == "accepted"
    assert res.final_ok is True
    assert res.final_rp == f"{v1}\n"
    assert res.best_valid_turn == 1
    assert len(res.turns) == 2
    assert res.turns[0].kind == "draft"
    assert res.turns[0].thinking == "drafted"
    assert res.turns[1].kind == "critique"
    assert res.turns[1].extract_kind == "accept"
    assert res.estimated_usd is not None and res.estimated_usd > 0

    # Turn 2 received contact-sheet ImagePart
    assert any(isinstance(p, ImagePart) for p in client.calls[1].messages[-1].parts)
    # Generate defaults base_dir to examples/
    assert verifier.calls[0][1] == find_repo_root() / "examples"

    # JSONL trajectory & PNG artifact checks
    lines = trace_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["final_status"] == "accepted"
    assert row["turns"][0]["png_path"] is not None
    assert Path(row["turns"][0]["png_path"]).is_file()
    # Never embed raw PNG bytes/base64 inside JSONL
    assert "FAKE_CONTACT_SHEET" not in lines[0]


def test_branch_turn1_clean_then_refine_2_calls() -> None:
    v1 = "axiom: F;"
    v2 = "axiom: F F;"
    verifier = _ScriptedVerifier({v1: _ok_verif(height=1.0), v2: _ok_verif(height=2.0)})
    client = MockModelClient([f"```rp\n{v1}\n```", f"```rp\n{v2}\n```"])
    runner = AgentRunner(client, verifier)

    res = runner.run_generate("Tall stem")
    assert res.final_status == "refined"
    assert res.final_ok is True
    assert res.final_rp == f"{v2}\n"
    assert res.best_valid_turn == 2
    assert len(res.turns) == 2


def test_branch_turn1_clean_critique_breaks_then_final_repair_succeeds_and_fails() -> None:
    v1 = "axiom: F;"
    v2_bad = "axiom: // bad;"
    v3_good = "axiom: F F F;"
    verifier = _ScriptedVerifier({
        v1: _ok_verif(),
        v2_bad: _err_verif("compile_error", "unexpected /"),
        v3_good: _ok_verif(height=3.0),
    })

    # Success on Turn 3 Final Repair
    client_ok = MockModelClient(
        [f"```rp\n{v1}\n```", f"```rp\n{v2_bad}\n```", f"```rp\n{v3_good}\n```"]
    )
    res_ok = AgentRunner(client_ok, verifier).run_generate("Tree")
    assert res_ok.final_status == "repaired"
    assert res_ok.final_ok is True
    assert res_ok.final_rp == f"{v3_good}\n"
    assert [t.kind for t in res_ok.turns] == ["draft", "critique", "final_repair"]

    # Failure on Turn 3 Final Repair (extract_error): final_ok=False, best_valid remains Turn 1
    client_fail = MockModelClient([f"```rp\n{v1}\n```", f"```rp\n{v2_bad}\n```", "<ACCEPT/>"])
    res_fail = AgentRunner(client_fail, verifier).run_generate("Tree")
    assert res_fail.final_status == "failed"
    assert res_fail.final_ok is False
    assert res_fail.final_rp is None
    assert res_fail.best_valid_turn == 1
    assert res_fail.best_valid_rp == f"{v1}\n"
    assert res_fail.selected_rp(best_valid=False) is None
    assert res_fail.selected_rp(best_valid=True) == f"{v1}\n"


def test_branch_draft_fail_repair_succeeds_first_visual_critique_all_outcomes() -> None:
    v1_bad = "axiom: ???;"
    v2_good = "axiom: F(2);"
    v3_refined = "axiom: F(3);"
    v3_bad = "axiom: !(0) F(1);"
    verifier = _ScriptedVerifier({
        v1_bad: _err_verif("compile_error", "RP0004"),
        v2_good: _ok_verif(height=2.0),
        v3_refined: _ok_verif(height=3.0),
        v3_bad: _err_verif("blank_render", "0 foreground pixels"),
    })

    # 1. Accept on Turn 3 First Visual Critique
    c1 = MockModelClient([f"```rp\n{v1_bad}\n```", f"```rp\n{v2_good}\n```", "<ACCEPT/>"])
    r1 = AgentRunner(c1, verifier).run_generate("Plant")
    assert r1.final_status == "accepted"
    assert r1.final_ok is True
    assert r1.final_rp == f"{v2_good}\n"
    assert [t.kind for t in r1.turns] == ["draft", "repair", "critique"]
    assert "First Visual Critique" in c1.calls[2].messages[-1].parts[0].text  # type: ignore[union-attr]

    # 2. Refine on Turn 3 First Visual Critique
    c2 = MockModelClient(
        [f"```rp\n{v1_bad}\n```", f"```rp\n{v2_good}\n```", f"```rp\n{v3_refined}\n```"]
    )
    r2 = AgentRunner(c2, verifier).run_generate("Plant")
    assert r2.final_status == "refined"
    assert r2.final_ok is True
    assert r2.final_rp == f"{v3_refined}\n"
    assert r2.best_valid_turn == 3

    # 3. Turn 3 breaks -> honest final_ok=False, best_valid=Turn 2 (never exceeds 3 calls)
    c3 = MockModelClient(
        [f"```rp\n{v1_bad}\n```", f"```rp\n{v2_good}\n```", f"```rp\n{v3_bad}\n```"]
    )
    r3 = AgentRunner(c3, verifier).run_generate("Plant")
    assert len(c3.calls) == 3
    assert r3.final_status == "failed"
    assert r3.final_ok is False
    assert r3.final_rp == f"{v3_bad}\n"
    assert r3.best_valid_turn == 2
    assert r3.best_valid_rp == f"{v2_good}\n"
    assert r3.selected_rp(best_valid=False) == f"{v3_bad}\n"
    assert r3.selected_rp(best_valid=True) == f"{v2_good}\n"


def test_branch_double_repair_success_and_failure_including_extract_errors() -> None:
    v2_bad = "axiom: ;"
    v3_good = "axiom: F;"
    verifier = _ScriptedVerifier({
        v2_bad: _err_verif("compile_error", "RP0019: write empty"),
        v3_good: _ok_verif(),
    })

    # Turn 1 extract_error (<ACCEPT/> forbidden) -> Turn 2 compile_error -> Turn 3 succeeds
    c_ok = MockModelClient(["<ACCEPT/>", f"```rp\n{v2_bad}\n```", f"```rp\n{v3_good}\n```"])
    r_ok = AgentRunner(c_ok, verifier).run_generate("Plant")
    assert [t.kind for t in r_ok.turns] == ["draft", "repair", "final_repair"]
    assert r_ok.turns[0].extract_kind == "extract_error"
    assert r_ok.final_status == "repaired"
    assert r_ok.final_ok is True

    # Turn 1 extract_error -> Turn 2 <ACCEPT/> extract_error -> Turn 3 compile_error -> failed
    c_fail = MockModelClient(["no fence", "<ACCEPT/>", f"```rp\n{v2_bad}\n```"])
    r_fail = AgentRunner(c_fail, verifier).run_generate("Plant")
    assert len(c_fail.calls) == 3
    assert r_fail.final_status == "failed"
    assert r_fail.final_ok is False
    assert r_fail.best_valid_rp is None


def test_edit_deltas_dead_rules_and_no_vision_mode(tmp_path: Path) -> None:
    starter = "axiom: F(1);"
    edited = "axiom: F(2);"
    verifier = _ScriptedVerifier({
        starter: _ok_verif(height=1.0, crown_width=0.0, dead_rule=False),
        edited: _ok_verif(height=2.0, crown_width=3.0, dead_rule=True),
    })

    no_vision_client = MockModelClient(
        [f"```rp\n{edited}\n```", "<ACCEPT/>"],
        profile=ModelProfile(
            provider="mock",
            provider_alias="mock",
            model="text-only",
            supports_vision=False,
        ),
    )
    runner = AgentRunner(
        no_vision_client,
        verifier,
        config=AgentConfig(seed=7),
    )
    res = runner.run_edit(
        starter,
        "Make it twice as tall and 3 wide.",
        base_dir=tmp_path,
        artifacts_dir=tmp_path / "arts",
    )

    assert res.final_status == "accepted"
    assert res.starter_stats is not None
    # Verify supports_vision=False NEVER sends ImagePart on Turn 1 or Turn 2
    for call in no_vision_client.calls:
        for msg in call.messages:
            assert not any(isinstance(p, ImagePart) for p in msg.parts)

    # Verify Turn 2 critique prompt contains edit deltas & informational unexercised rule telemetry
    turn2_text = no_vision_client.calls[1].messages[-1].parts[0].text  # type: ignore[union-attr]
    assert "Deltas vs starter:" in turn2_text
    assert "+100.0%" in turn2_text
    assert "Unexercised productions in this run (count == 0, informational): 1" in turn2_text
    assert "B/0" in turn2_text
    assert "Dead rules" not in turn2_text

    # Alias compatibility: find_dead_rules and find_unexercised_rules return identical results
    sample_dead_stats = _make_stats(dead_rule=True)
    assert find_dead_rules(sample_dead_stats) == find_unexercised_rules(sample_dead_stats)
    assert len(find_unexercised_rules(sample_dead_stats)) == 1

    # Also verify format_stats_summary directly handles zero/None safely
    zero_summary = format_stats_summary(
        _make_stats(height=2.0, crown_width=0.0),
        starter_stats=_make_stats(height=0.0, crown_width=0.0),
    )
    assert "Deltas vs starter:" in zero_summary
    assert "Unexercised productions in this run (count == 0): 0" in zero_summary


def test_sanitize_task_id() -> None:
    assert sanitize_task_id("../../etc/passwd") == "etc_passwd"
    assert sanitize_task_id("...") == "task"
    assert sanitize_task_id("param_wider_crown_01") == "param_wider_crown_01"


def test_broken_starter_and_bridge_error_recovery() -> None:
    from rubberplant_ai.agent.verify import BatchVerificationBackend
    from rubberplant_ai.bridge import WorkerTimeoutError

    class _TimeoutCli:
        def check(self, **_kwargs: Any) -> Any:
            raise WorkerTimeoutError("check", 5.0, "stalled")

    class _DummyViewer:
        pass

    backend = BatchVerificationBackend(_TimeoutCli(), _DummyViewer())  # type: ignore[arg-type]
    timeout_res = backend.verify("axiom: F;", base_dir=None)
    assert not timeout_res.ok and timeout_res.status == "bridge_error"
    assert "stalled" in timeout_res.diagnostics[0]

    broken_starter = "axiom: ;"
    fixed = "axiom: F;"
    verifier = _ScriptedVerifier({
        broken_starter: _err_verif("compile_error", "RP0019"),
        fixed: _ok_verif(),
    })
    client = MockModelClient([f"```rp\n{fixed}\n```", "<ACCEPT/>"])
    res = AgentRunner(client, verifier).run_edit(broken_starter, "Fix the empty axiom.")
    assert res.final_status == "accepted"
    assert res.starter_stats is None
    turn1_text = client.calls[0].messages[-1].parts[0].text  # type: ignore[union-attr]
    assert "Starter diagnostics:" in turn1_text
    assert "RP0019" in turn1_text


def test_trace_sanitizes_non_finite_floats_and_verify_handles_corrupt_png(tmp_path: Path) -> None:
    from rubberplant_ai.agent.trace import AgentResult, append_trajectory_jsonl
    from rubberplant_ai.agent.verify import BatchVerificationBackend
    from rubberplant_ai.bridge import BatchResponse

    trace_path = tmp_path / "nan_trace.jsonl"
    res = AgentResult(
        task_id="nan_test",
        mode="generate",
        model="mock-v1",
        provider="mock",
        supports_vision=False,
        instruction="test",
        starter_source=None,
        starter_stats={"geometry": {"height": float("nan"), "crown_width": float("inf")}},
        total_latency_ms=float("inf"),
        estimated_usd=float("nan"),
    )
    append_trajectory_jsonl(trace_path, res)
    loaded = json.loads(trace_path.read_text(encoding="utf-8").strip())
    assert loaded["total_latency_ms"] is None
    assert loaded["estimated_usd"] is None
    assert loaded["starter_stats"]["geometry"]["height"] is None

    class _OkCli:
        def check(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="")

        def stats(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(
                exit_code=0,
                stdout=json.dumps(_make_stats(height=1.0, crown_width=1.0)),
                stderr="",
            )

    class _CorruptPngViewer:
        def load_and_contact_sheet(self, **_kwargs: Any) -> tuple[BatchResponse, BatchResponse]:
            return (
                BatchResponse(exit_code=0, stdout="", stderr=""),
                BatchResponse(exit_code=0, stdout="", stderr="", png_bytes=_FAKE_PNG),
            )

        def silhouette(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="", png_bytes=b"NOT_A_PNG")

    backend = BatchVerificationBackend(_OkCli(), _CorruptPngViewer())  # type: ignore[arg-type]
    verif = backend.verify("axiom: F;", base_dir=None)
    assert not verif.ok and verif.status == "viewer_error"
    assert "invalid silhouette PNG" in verif.diagnostics[0]


def test_cli_offline_failure_does_not_clobber_output_and_strips_bom(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
) -> None:
    import rubberplant_ai.cli as cli_mod

    starter_file = tmp_path / "starter.rp"
    starter_file.write_bytes(b"\xef\xbb\xbfaxiom: F;\r\n")
    out_file = tmp_path / "out.rp"
    out_file.write_text("KEEP_ME\n", encoding="utf-8", newline="\n")

    class _DummyCtx:
        def __enter__(self) -> _DummyCtx:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

    captured_sources: list[str] = []

    class _FakeVerifier:
        def __init__(self, _cli: Any, _viewer: Any) -> None:
            pass

        def verify(self, source: str, **_kwargs: Any) -> VerificationResult:
            captured_sources.append(source)
            if "GOOD" in source:
                return _ok_verif()
            if "F;" in source:
                return _ok_verif()
            return _err_verif("compile_error", "RP0001")

    monkeypatch.setattr(cli_mod, "CliWorker", lambda *_a, **_kw: _DummyCtx())
    monkeypatch.setattr(cli_mod, "ViewerWorker", lambda *_a, **_kw: _DummyCtx())
    monkeypatch.setattr(cli_mod, "BatchVerificationBackend", _FakeVerifier)

    # Failure without --best-valid exits 1 and NEVER clobbers existing out_file
    rc_fail = cli_mod.main(
        [
            "edit",
            str(starter_file),
            "Break it.",
            "--model",
            "mock:smoke",
            "--no-vision",
            "--mock-response",
            "```rp\nBAD1\n```",
            "--mock-response",
            "```rp\nBAD2\n```",
            "--mock-response",
            "```rp\nBAD3\n```",
            "-o",
            str(out_file),
        ]
    )
    assert rc_fail == 1
    assert out_file.read_text(encoding="utf-8") == "KEEP_ME\n"
    # BOM and CRLF were stripped from starter before passing to verifier
    assert captured_sources[0] == "axiom: F;\n"

    # Success writes output and exits 0
    rc_ok = cli_mod.main(
        [
            "generate",
            "Good plant",
            "--model",
            "mock:smoke",
            "--max-modules",
            "50000",
            "--max-primitives",
            "25000",
            "--mock-response",
            "```rp\nGOOD\n```",
            "--mock-response",
            "<ACCEPT/>",
            "-o",
            str(out_file),
            "--json",
        ]
    )
    assert rc_ok == 0
    assert out_file.read_text(encoding="utf-8") == "GOOD\n"
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["final_status"] == "accepted"
    assert out_json["output_path"] == str(out_file)


def test_artifact_paths_stay_distinct_across_repeated_runs(tmp_path: Path) -> None:
    v1 = "axiom: F;"
    verifier = _ScriptedVerifier({v1: _ok_verif()})
    c1 = MockModelClient([f"```rp\n{v1}\n```", "<ACCEPT/>"])
    c2 = MockModelClient([f"```rp\n{v1}\n```", "<ACCEPT/>"])
    artifacts_dir = tmp_path / "artifacts"
    trace_path = tmp_path / "traces.jsonl"

    r1 = AgentRunner(c1, verifier).run_generate(
        "Stem 1",
        task_id="generate",
        artifacts_dir=artifacts_dir,
        trace_jsonl=trace_path,
    )
    r2 = AgentRunner(c2, verifier).run_generate(
        "Stem 2",
        task_id="generate",
        artifacts_dir=artifacts_dir,
        trace_jsonl=trace_path,
    )

    p1 = r1.turns[0].png_path
    p2 = r2.turns[0].png_path
    assert p1 is not None and p2 is not None
    assert p1 != p2
    assert Path(p1).is_file() and Path(p2).is_file()


def test_verification_result_stage_flags_across_post_compile_failures() -> None:
    from rubberplant_ai.agent.verify import BatchVerificationBackend
    from rubberplant_ai.bridge import BatchResponse, WorkerCrashedError, WorkerTimeoutError

    # VerificationResult(ok=True, status="ok") auto-sets all stage flags to True
    ok_res = VerificationResult(ok=True, status="ok")
    assert ok_res.check_ok is True
    assert ok_res.stats_ok is True
    assert ok_res.render_ok is True

    # 1. check BridgeError -> check_ok=False, stats_ok=False, render_ok=False
    class _CheckCrashCli:
        def check(self, **_kwargs: Any) -> BatchResponse:
            raise WorkerTimeoutError("check", 5.0, "check stalled")

    r_check_err = BatchVerificationBackend(_CheckCrashCli(), object()).verify(  # type: ignore[arg-type]
        "axiom: F;", base_dir=None
    )
    assert r_check_err.status == "bridge_error"
    assert (r_check_err.check_ok, r_check_err.stats_ok, r_check_err.render_ok) == (
        False,
        False,
        False,
    )

    # 2. stats BridgeError after clean check -> check_ok=True, stats_ok=False, render_ok=False
    class _StatsCrashCli:
        def check(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="")

        def stats(self, **_kwargs: Any) -> BatchResponse:
            raise WorkerCrashedError("stats boom", returncode=1)

    r_stats_err = BatchVerificationBackend(_StatsCrashCli(), object()).verify(  # type: ignore[arg-type]
        "axiom: F;", base_dir=None
    )
    assert r_stats_err.status == "bridge_error"
    assert (r_stats_err.check_ok, r_stats_err.stats_ok, r_stats_err.render_ok) == (
        True,
        False,
        False,
    )

    # 3. Ok CLI helper for viewer failure cases
    class _OkCli:
        def check(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="")

        def stats(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(
                exit_code=0,
                stdout=json.dumps(_make_stats(height=2.0, crown_width=1.0)),
                stderr="",
            )

    # 3a. viewer.load_and_contact_sheet BridgeError -> check_ok=True, stats_ok=True, render_ok=False
    class _LoadCrashViewer:
        def load_and_contact_sheet(self, **_kwargs: Any) -> tuple[BatchResponse, BatchResponse]:
            raise WorkerCrashedError("gl init crash", returncode=11)

    r_load_bridge = BatchVerificationBackend(_OkCli(), _LoadCrashViewer()).verify(  # type: ignore[arg-type]
        "axiom: F;", base_dir=None
    )
    assert r_load_bridge.status == "bridge_error"
    assert (r_load_bridge.check_ok, r_load_bridge.stats_ok, r_load_bridge.render_ok) == (
        True,
        True,
        False,
    )
    assert r_load_bridge.stats is not None

    # 3b. viewer.silhouette BridgeError after contact_sheet -> preserves stats + contact_sheet_png
    class _SilCrashViewer:
        def load_and_contact_sheet(self, **_kwargs: Any) -> tuple[BatchResponse, BatchResponse]:
            return (
                BatchResponse(exit_code=0, stdout="", stderr=""),
                BatchResponse(exit_code=0, stdout="", stderr="", png_bytes=_FAKE_PNG),
            )

        def silhouette(self, **_kwargs: Any) -> BatchResponse:
            raise WorkerTimeoutError("silhouette", 3.0, "gl hang")

    r_sil_bridge = BatchVerificationBackend(_OkCli(), _SilCrashViewer()).verify(  # type: ignore[arg-type]
        "axiom: F;", base_dir=None
    )
    assert r_sil_bridge.status == "bridge_error"
    assert (r_sil_bridge.check_ok, r_sil_bridge.stats_ok, r_sil_bridge.render_ok) == (
        True,
        True,
        False,
    )
    assert r_sil_bridge.stats is not None
    assert r_sil_bridge.contact_sheet_png == _FAKE_PNG

    # 3c. viewer_error on failed contact sheet -> check_ok=True, stats_ok=True, render_ok=False
    class _FailedSheetViewer:
        def load_and_contact_sheet(self, **_kwargs: Any) -> tuple[BatchResponse, BatchResponse]:
            return (
                BatchResponse(exit_code=0, stdout="", stderr=""),
                BatchResponse(exit_code=1, stdout="", stderr="gl render failed"),
            )

    r_sheet_err = BatchVerificationBackend(_OkCli(), _FailedSheetViewer()).verify(  # type: ignore[arg-type]
        "axiom: F;", base_dir=None
    )
    assert r_sheet_err.status == "viewer_error"
    assert (r_sheet_err.check_ok, r_sheet_err.stats_ok, r_sheet_err.render_ok) == (
        True,
        True,
        False,
    )

    # 3d. empty_geometry -> check_ok=True, stats_ok=False, render_ok=False
    class _EmptyCli:
        def check(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="")

        def stats(self, **_kwargs: Any) -> BatchResponse:
            empty_stats = _make_stats(height=0.0, crown_width=0.0, segments=0)
            empty_stats["geometry"]["polygon_count"] = 0
            empty_stats["geometry"]["gc_count"] = 0
            return BatchResponse(exit_code=0, stdout=json.dumps(empty_stats), stderr="")

    r_empty = BatchVerificationBackend(_EmptyCli(), object()).verify(  # type: ignore[arg-type]
        "axiom: A;", base_dir=None
    )
    assert r_empty.status == "empty_geometry"
    assert (r_empty.check_ok, r_empty.stats_ok, r_empty.render_ok) == (True, False, False)

    # 3e. blank_render -> check_ok=True, stats_ok=True, render_ok=False
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("L", (16, 16), 0).save(buf, format="PNG")
    black_png = buf.getvalue()

    class _BlankViewer:
        def load_and_contact_sheet(self, **_kwargs: Any) -> tuple[BatchResponse, BatchResponse]:
            return (
                BatchResponse(exit_code=0, stdout="", stderr=""),
                BatchResponse(exit_code=0, stdout="", stderr="", png_bytes=_FAKE_PNG),
            )

        def silhouette(self, **_kwargs: Any) -> BatchResponse:
            return BatchResponse(exit_code=0, stdout="", stderr="", png_bytes=black_png)

    r_blank = BatchVerificationBackend(_OkCli(), _BlankViewer()).verify(  # type: ignore[arg-type]
        "axiom: !(0) F(1);", base_dir=None
    )
    assert r_blank.status == "blank_render"
    assert (r_blank.check_ok, r_blank.stats_ok, r_blank.render_ok) == (True, True, False)


def test_agent_result_serializes_run_config_and_turn_stage_flags(tmp_path: Path) -> None:
    from rubberplant_ai.agent.trace import AgentResult, append_trajectory_jsonl

    v1 = "axiom: F;"
    v2 = "axiom: F F;"
    verifier = _ScriptedVerifier({
        v1: _err_verif(
            "viewer_error",
            "headless gl crash",
            check_ok=True,
            stats_ok=True,
            render_ok=False,
        ),
        v2: _ok_verif(),
    })
    pack = load_prompt_pack(find_repo_root())
    cfg = AgentConfig(
        temperature=0.35,
        max_tokens=2048,
        seed=42,
        model_seed=99,
        thinking_level="medium",
        budget=ExecutionBudget(max_modules=150_000, max_primitives="unlimited"),
        contact_sheet_size=512,
    )
    client = MockModelClient([f"```rp\n{v1}\n```", f"```rp\n{v2}\n```", "<ACCEPT/>"])
    trace_path = tmp_path / "config_trace.jsonl"

    res = AgentRunner(client, verifier, prompt_pack=pack, config=cfg).run_generate(
        "Stem",
        task_id="cfg_test",
        trace_jsonl=trace_path,
    )

    assert res.final_status == "accepted"
    assert res.turns[0].verification_status == "viewer_error"
    assert (res.turns[0].check_ok, res.turns[0].stats_ok, res.turns[0].render_ok) == (
        True,
        True,
        False,
    )
    assert (res.turns[1].check_ok, res.turns[1].stats_ok, res.turns[1].render_ok) == (
        True,
        True,
        True,
    )
    # Turn 3 is <ACCEPT/> (no verification executed)
    assert res.turns[2].verification_status is None
    assert (res.turns[2].check_ok, res.turns[2].stats_ok, res.turns[2].render_ok) == (
        False,
        False,
        False,
    )

    row = json.loads(trace_path.read_text(encoding="utf-8").strip())
    assert row["engine_seed"] == 42
    assert row["model_seed"] == 99
    assert row["temperature"] == 0.35
    assert row["max_tokens"] == 2048
    assert row["thinking_level"] == "medium"
    assert row["budget"] == {"max_modules": 150_000, "max_primitives": "unlimited"}
    assert row["contact_sheet_size"] == 512
    assert row["prompt_pack_hash"] == pack.sha256
    assert len(row["prompt_pack_hash"]) == 64
    assert row["turns"][0]["check_ok"] is True
    assert row["turns"][0]["stats_ok"] is True
    assert row["turns"][0]["render_ok"] is False

    # Backward compatibility: minimal AgentResult constructor + NaN temperature sanitization
    minimal = AgentResult(
        task_id="compat",
        mode="generate",
        model="mock-v1",
        provider="mock",
        supports_vision=False,
        instruction="x",
        starter_source=None,
        starter_stats=None,
        temperature=float("nan"),
    )
    compat_path = tmp_path / "compat.jsonl"
    append_trajectory_jsonl(compat_path, minimal)
    compat_row = json.loads(compat_path.read_text(encoding="utf-8").strip())
    assert compat_row["temperature"] is None
    assert compat_row["budget"] is None
    assert compat_row["prompt_pack_hash"] is None


def test_format_stats_summary_includes_axial_segments_and_width_max_delta() -> None:
    starter = _make_stats(height=4.0, crown_width=2.0, segments=10)
    cand = _make_stats(height=5.0, crown_width=2.5, segments=0)
    cand["geometry"]["width_max"] = 0.75
    cand["geometry"]["branch_order"] = [
        {"order": 0, "segment_count": 0, "total_length": 0.0, "polygon_count": 0},
        {"order": 1, "segment_count": 18, "total_length": 12.0, "polygon_count": 0},
    ]
    summary = format_stats_summary(cand, starter_stats=starter)
    assert "segments=0, axial_segments=18" in summary
    assert "axial_segments: 10 -> 18 (+8, +80.0%)" in summary
    assert "width_max: 0.5 -> 0.75 (+0.25, +50.0%)" in summary


def test_agent_config_validates_draft_candidates_and_retry_temperature() -> None:
    import math

    import pytest

    for bad_k in (0, -1, 17, True, False):
        with pytest.raises(ValueError, match="draft_candidates"):
            AgentConfig(draft_candidates=bad_k)  # type: ignore[arg-type]

    for bad_temp in (-0.1, float("nan"), float("inf"), True, 10**400):
        with pytest.raises(ValueError, match="draft_retry_temperature"):
            AgentConfig(draft_retry_temperature=bad_temp)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="temperature"):
            AgentConfig(temperature=bad_temp)  # type: ignore[arg-type]

    for bad_seed in (-1, -2, True, False, 1.5):
        with pytest.raises(ValueError, match="model_seed"):
            AgentConfig(model_seed=bad_seed)  # type: ignore[arg-type]

    # Canonicalizes -0.0 -> +0.0 and int -> float
    valid = AgentConfig(
        temperature=-0.0,
        draft_candidates=3,
        draft_retry_temperature=1,  # type: ignore[arg-type]
        model_seed=0,
    )
    assert valid.temperature == 0.0 and not math.copysign(1.0, valid.temperature) < 0
    assert type(valid.temperature) is float
    assert valid.draft_retry_temperature == 1.0 and type(valid.draft_retry_temperature) is float
    assert valid.draft_candidates == 3
    assert valid.model_seed == 0


def test_draft_candidates_early_exit_retry_diversity_and_honest_accounting(
    tmp_path: Path,
) -> None:
    bad1 = "axiom: BAD;"
    good2 = "axiom: F(2);"
    verifier = _ScriptedVerifier({
        bad1: _err_verif("compile_error", "RP0001"),
        good2: _ok_verif(height=2.0),
    })
    c0 = CompletionResult(
        text=f"```rp\n{bad1}\n```",
        usage=Usage(input_tokens=100, output_tokens=40, cached_tokens=10),
        latency_ms=11.0,
        model="mock-v1",
        finish_reason="stop",
    )
    c1 = CompletionResult(
        text=f"```rp\n{good2}\n```",
        usage=Usage(input_tokens=100, output_tokens=50, cached_tokens=95),
        latency_ms=14.0,
        model="mock-v1",
        finish_reason="stop",
        thinking="recovered on cand 1",
    )
    c_accept = CompletionResult(
        text="<ACCEPT/>",
        usage=Usage(input_tokens=150, output_tokens=5, cached_tokens=120),
        latency_ms=4.0,
        model="mock-v1",
        finish_reason="stop",
    )
    client = MockModelClient([c0, c1, c_accept])
    cfg = AgentConfig(
        temperature=0.2,
        model_seed=42,
        draft_candidates=3,
    )
    trace_path = tmp_path / "draft_k.jsonl"
    artifacts_dir = tmp_path / "arts"

    res = AgentRunner(client, verifier, config=cfg).run_generate(
        "Tall stem",
        task_id="k3_recover",
        artifacts_dir=artifacts_dir,
        trace_jsonl=trace_path,
    )

    # Early exit after candidate 1 (never drew candidate 2), then Turn 2 <ACCEPT/>
    assert res.final_status == "accepted"
    assert res.final_ok is True
    assert res.final_rp == f"{good2}\n"
    assert len(res.turns) == 2
    assert len(client.calls) == 3

    # Retry diversity: cand 0 uses (0.2, seed=42), cand 1 bumps to (0.6, seed=43)
    assert client.calls[0].temperature == 0.2
    assert client.calls[0].seed == 42
    assert client.calls[1].temperature == 0.6
    assert client.calls[1].seed == 43
    assert client.calls[2].temperature == 0.2
    assert client.calls[2].seed == 42

    # Turn 2 history only contains winning candidate 1, never rejected candidate 0
    turn2_roles = [m.role for m in client.calls[2].messages]
    assert turn2_roles == ["system", "user", "assistant", "user"]
    turn2_assistant_text = client.calls[2].messages[2].parts[0].text  # type: ignore[union-attr]
    assert good2 in turn2_assistant_text
    assert bad1 not in turn2_assistant_text

    # Honest accounting: Turn 1 usage & latency sum both candidate calls
    t1 = res.turns[0]
    assert t1.usage == Usage(input_tokens=200, output_tokens=90, cached_tokens=105)
    assert t1.latency_ms == 25.0
    assert t1.thinking == "recovered on cand 1"
    assert t1.draft_candidates is not None
    assert len(t1.draft_candidates) == 2
    assert t1.draft_candidates[0]["selected"] is False
    assert t1.draft_candidates[0]["verification_status"] == "compile_error"
    assert t1.draft_candidates[1]["selected"] is True
    assert t1.draft_candidates[1]["verification_status"] == "ok"

    # Total usage includes Turn 1 (both candidates) + Turn 2
    assert res.total_usage == Usage(input_tokens=350, output_tokens=95, cached_tokens=225)
    assert res.total_latency_ms == 29.0

    # Only one turn1.png artifact was persisted for the selected winner
    pngs = list(artifacts_dir.rglob("*.png"))
    assert len(pngs) == 1
    assert pngs[0].name == "turn1.png"

    row = json.loads(trace_path.read_text(encoding="utf-8").strip())
    assert row["draft_candidates"] == 3
    assert row["draft_retry_temperature"] is None
    assert len(row["turns"][0]["draft_candidates"]) == 2
    assert "draft_candidates" not in row["turns"][1]

    # Early exit on candidate 0 draws only 1 Turn-1 LLM call; explicit retry temp honored
    c_fast = MockModelClient([f"```rp\n{good2}\n```", "<ACCEPT/>"])
    r_fast = AgentRunner(
        c_fast,
        verifier,
        config=AgentConfig(temperature=0.8, draft_candidates=3),
    ).run_generate("Fast stem")
    assert r_fast.final_status == "accepted"
    assert len(c_fast.calls) == 2
    assert r_fast.turns[0].draft_candidates is not None
    assert len(r_fast.turns[0].draft_candidates) == 1

    # Explicit retry temp override and high base temperature preservation
    c_override = MockModelClient([f"```rp\n{bad1}\n```", f"```rp\n{good2}\n```", "<ACCEPT/>"])
    AgentRunner(
        c_override,
        verifier,
        config=AgentConfig(temperature=0.2, draft_candidates=3, draft_retry_temperature=0.9),
    ).run_generate("Override temp")
    assert c_override.calls[0].temperature == 0.2
    assert c_override.calls[1].temperature == 0.9

    c_high_base = MockModelClient([f"```rp\n{bad1}\n```", f"```rp\n{good2}\n```", "<ACCEPT/>"])
    AgentRunner(
        c_high_base,
        verifier,
        config=AgentConfig(temperature=0.85, draft_candidates=3),
    ).run_generate("High base temp")
    assert c_high_base.calls[0].temperature == 0.85
    assert c_high_base.calls[1].temperature == 0.85


def test_draft_candidates_all_fail_picks_least_broken_candidate() -> None:
    v_compile = "axiom: BAD;"
    v_budget = "axiom: HUGE;"
    v_warn = "axiom: WARN;"
    v_fixed = "axiom: F(3);"
    verifier = _ScriptedVerifier({
        v_compile: _err_verif("compile_error", "RP0001"),
        v_budget: _err_verif("budget_exceeded", "RP0206", check_ok=True, stats_ok=False),
        v_warn: VerificationResult(
            ok=False,
            status="warning",
            warnings=("warning RP0305: width clamped",),
            diagnostics=("warning RP0305: width clamped",),
            stats=_make_stats(),
            check_ok=True,
            stats_ok=True,
            render_ok=False,
        ),
        v_fixed: _ok_verif(height=3.0),
    })

    # Candidate 0: extract_error, Candidate 1: compile_error, Candidate 2: warning (stats_ok=True)
    # Candidate 2 must be selected to feed Turn 2 Repair.
    client = MockModelClient([
        "not fenced",
        f"```rp\n{v_compile}\n```",
        f"```rp\n{v_warn}\n```",
        f"```rp\n{v_fixed}\n```",
        "<ACCEPT/>",
    ])
    res = AgentRunner(client, verifier, config=AgentConfig(draft_candidates=3)).run_generate(
        "Tree"
    )
    assert res.final_status == "accepted"
    assert res.turns[0].verification_status == "warning"
    assert res.turns[0].extracted_rp == f"{v_warn}\n"
    assert res.turns[0].draft_candidates is not None
    assert [c["selected"] for c in res.turns[0].draft_candidates] == [False, False, True]
    repair_prompt = client.calls[3].messages[-1].parts[0].text  # type: ignore[union-attr]
    assert "RP0305" in repair_prompt

    # Also verify budget_exceeded (check_ok=True) beats compile_error (check_ok=False)
    client2 = MockModelClient([
        f"```rp\n{v_compile}\n```",
        f"```rp\n{v_budget}\n```",
        f"```rp\n{v_fixed}\n```",
        "<ACCEPT/>",
    ])
    res2 = AgentRunner(client2, verifier, config=AgentConfig(draft_candidates=2)).run_generate(
        "Tree"
    )
    assert res2.turns[0].verification_status == "budget_exceeded"
    assert res2.turns[0].extracted_rp == f"{v_budget}\n"


def test_draft_candidates_edit_mode_skips_and_lazily_verifies_noop_starter() -> None:
    starter = "axiom: F(1);"
    edited = "axiom: F(2);"
    bad = "axiom: BAD;"
    verifier = _ScriptedVerifier({
        starter: _ok_verif(height=1.0),
        edited: _ok_verif(height=2.0),
        bad: _err_verif("compile_error", "RP0001"),
    })

    # Case A: Candidate 0 is a literal no-op copy -> skipped without verifying, Candidate 1 wins
    c_skip = MockModelClient([
        f"```rp\n{starter}\r\n```",
        f"```rp\n{edited}\n```",
        "<ACCEPT/>",
    ])
    res_skip = AgentRunner(c_skip, verifier, config=AgentConfig(draft_candidates=3)).run_edit(
        starter, "Make it taller."
    )
    assert res_skip.final_status == "accepted"
    assert res_skip.final_rp == f"{edited}\n"
    assert res_skip.turns[0].draft_candidates is not None
    assert res_skip.turns[0].draft_candidates[0]["verification_status"] == "noop_starter"
    assert res_skip.turns[0].draft_candidates[0]["noop_starter"] is True
    assert res_skip.turns[0].draft_candidates[1]["selected"] is True
    # Verifier called only twice: once for starter pre-check, once for edited cand 1 (never cand 0)
    assert [call[0] for call in verifier.calls] == [starter, edited]

    # Case B: Candidate 0 is no-op, Candidates 1 & 2 fail compile -> lazy verify of no-op beats bad
    verifier.calls.clear()
    c_fallback = MockModelClient([
        f"```rp\n{starter}\n```",
        f"```rp\n{bad}\n```",
        f"```rp\n{bad}\n```",
        f"```rp\n{edited}\n```",
    ])
    res_fb = AgentRunner(c_fallback, verifier, config=AgentConfig(draft_candidates=3)).run_edit(
        starter, "Make it taller."
    )
    assert res_fb.final_status == "refined"
    assert res_fb.final_rp == f"{edited}\n"
    assert res_fb.turns[0].verification_status == "ok"
    assert res_fb.turns[0].draft_candidates is not None
    assert res_fb.turns[0].draft_candidates[0]["selected"] is True
    assert res_fb.turns[0].draft_candidates[0]["verification_status"] == "ok"
    assert res_fb.turns[1].kind == "critique"

    # Case C: All K candidates are no-op copies -> reuses starter_verif (0 extra verifies)
    verifier.calls.clear()
    c_all_noop = MockModelClient([
        f"```rp\n{starter}\n```",
        f"```rp\n{starter}\n```",
        "<ACCEPT/>",
    ])
    res_all = AgentRunner(c_all_noop, verifier, config=AgentConfig(draft_candidates=2)).run_edit(
        starter, "Make it taller."
    )
    assert res_all.final_status == "accepted"
    assert res_all.turns[0].draft_candidates is not None
    assert [c["selected"] for c in res_all.turns[0].draft_candidates] == [True, False]
    assert len(verifier.calls) == 1

    # Case D: UTF-8 BOM-prefixed starter is still detected as no-op and skipped
    verifier.calls.clear()
    bom_starter = f"\ufeff{starter}\n"
    verifier.outcomes[bom_starter.strip()] = _ok_verif(height=1.0)
    c_bom = MockModelClient([f"```rp\n{starter}\n```", f"```rp\n{edited}\n```", "<ACCEPT/>"])
    res_bom = AgentRunner(c_bom, verifier, config=AgentConfig(draft_candidates=2)).run_edit(
        bom_starter, "Make it taller."
    )
    assert res_bom.final_status == "accepted"
    assert res_bom.final_rp == f"{edited}\n"
    assert res_bom.turns[0].draft_candidates is not None
    assert res_bom.turns[0].draft_candidates[0]["noop_starter"] is True
    assert res_bom.turns[0].draft_candidates[1]["selected"] is True


def test_draft_candidates_rank_statuses_broken_starter_seed_wrap_and_k1_parity(
    tmp_path: Path,
) -> None:
    # 1. Tier-5 actionable warning strictly beats viewer-stage bridge_error/viewer_error
    v_bridge_vis = "axiom: BRIDGE_V;"
    v_viewer_err = "axiom: VIEWER_E;"
    v_warn = "axiom: WARN_OK;"
    v_blank = "axiom: BLANK;"
    v_fixed = "axiom: F(4);"
    verifier = _ScriptedVerifier({
        v_bridge_vis: _err_verif("bridge_error", "gl timeout", check_ok=True, stats_ok=True),
        v_viewer_err: _err_verif("viewer_error", "gl crash", check_ok=True, stats_ok=True),
        v_warn: VerificationResult(
            ok=False,
            status="warning",
            warnings=("warning RP0305: width clamped",),
            diagnostics=("warning RP0305: width clamped",),
            stats=_make_stats(),
            check_ok=True,
            stats_ok=True,
            render_ok=False,
        ),
        v_blank: _err_verif("blank_render", "0 fg pixels", check_ok=True, stats_ok=True),
        v_fixed: _ok_verif(height=4.0),
    })

    c_t5 = MockModelClient([
        f"```rp\n{v_bridge_vis}\n```",
        f"```rp\n{v_viewer_err}\n```",
        f"```rp\n{v_warn}\n```",
        f"```rp\n{v_fixed}\n```",
        "<ACCEPT/>",
    ])
    res_t5 = AgentRunner(
        c_t5,
        verifier,
        config=AgentConfig(draft_candidates=3, model_seed=2_147_483_647),
    ).run_generate("Tree")
    assert res_t5.turns[0].verification_status == "warning"
    assert res_t5.turns[0].extracted_rp == f"{v_warn}\n"
    # INT32_MAX wraps cleanly into non-negative int32 across retries (2147483647 -> 0 -> 1)
    assert [call.seed for call in c_t5.calls[:3]] == [2_147_483_647, 0, 1]

    # blank_render beats warning in tier 5
    c_blank = MockModelClient([
        f"```rp\n{v_warn}\n```",
        f"```rp\n{v_blank}\n```",
        f"```rp\n{v_fixed}\n```",
        "<ACCEPT/>",
    ])
    res_blank = AgentRunner(c_blank, verifier, config=AgentConfig(draft_candidates=2)).run_generate(
        "Tree"
    )
    assert res_blank.turns[0].verification_status == "blank_render"

    # 2. Tier-4 ordering: empty_geometry > runtime_error > stats-stage bridge_error
    v_bridge_s = "axiom: BRIDGE_S;"
    v_runtime = "axiom: RUNTIME;"
    v_empty = "axiom: EMPTY;"
    verifier_t4 = _ScriptedVerifier({
        v_bridge_s: _err_verif("bridge_error", "cli crash", check_ok=True, stats_ok=False),
        v_runtime: _err_verif("runtime_error", "div0", check_ok=True, stats_ok=False),
        v_empty: _err_verif("empty_geometry", "0 prims", check_ok=True, stats_ok=False),
        v_fixed: _ok_verif(),
    })
    c_t4 = MockModelClient([
        f"```rp\n{v_bridge_s}\n```",
        f"```rp\n{v_runtime}\n```",
        f"```rp\n{v_empty}\n```",
        f"```rp\n{v_fixed}\n```",
        "<ACCEPT/>",
    ])
    res_t4 = AgentRunner(c_t4, verifier_t4, config=AgentConfig(draft_candidates=3)).run_generate(
        "Tree"
    )
    assert res_t4.turns[0].verification_status == "empty_geometry"

    # 3. Broken starter: genuine edit attempt beats unchanged no-op copy of same error tier
    broken_starter = "axiom: ;"
    broken_edit = "axiom: ???;"
    verifier_brk = _ScriptedVerifier({
        broken_starter: _err_verif("compile_error", "RP0019"),
        broken_edit: _err_verif("compile_error", "RP0004"),
        v_fixed: _ok_verif(),
    })
    c_brk = MockModelClient([
        f"```rp\n{broken_starter}\n```",
        f"```rp\n{broken_edit}\n```",
        f"```rp\n{v_fixed}\n```",
        "<ACCEPT/>",
    ])
    res_brk = AgentRunner(
        c_brk, verifier_brk, config=AgentConfig(draft_candidates=2)
    ).run_edit(broken_starter, "Fix empty axiom.")
    assert res_brk.turns[0].extracted_rp == f"{broken_edit}\n"
    assert res_brk.final_status == "accepted"

    # 4. All-extract_error Turn 1 falls back cleanly to Turn 2 Repair
    c_ext = MockModelClient(["no fence 1", "<ACCEPT/>", f"```rp\n{v_fixed}\n```", "<ACCEPT/>"])
    res_ext = AgentRunner(c_ext, verifier, config=AgentConfig(draft_candidates=2)).run_generate(
        "Tree"
    )
    assert res_ext.turns[0].extract_kind == "extract_error"
    assert res_ext.turns[1].kind == "repair"
    assert res_ext.final_status == "accepted"

    # 5. K=1 parity: draft_candidates omitted from TurnRecord JSON, edit no-op not retried
    k1_trace = tmp_path / "k1_parity.jsonl"
    starter = "axiom: F(1);"
    v_k1 = _ScriptedVerifier({starter: _ok_verif(height=1.0)})
    c_k1 = MockModelClient([f"```rp\n{starter}\n```", "<ACCEPT/>"])
    res_k1 = AgentRunner(c_k1, v_k1, config=AgentConfig(draft_candidates=1)).run_edit(
        starter, "Edit", trace_jsonl=k1_trace
    )
    assert res_k1.final_status == "accepted"
    assert res_k1.turns[0].draft_candidates is None
    assert len(c_k1.calls) == 2
    row_k1 = json.loads(k1_trace.read_text(encoding="utf-8").strip())
    assert "draft_candidates" not in row_k1["turns"][0]


def test_cli_draft_candidates_edit_generate_and_invalid_flags(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
) -> None:
    import pytest

    import rubberplant_ai.cli as cli_mod

    class _DummyCtx:
        def __enter__(self) -> _DummyCtx:
            return self

        def __exit__(self, *_: Any) -> None:
            pass

    class _FakeVerifier:
        def __init__(self, _cli: Any, _viewer: Any) -> None:
            pass

        def verify(self, source: str, **_kwargs: Any) -> VerificationResult:
            if "GOOD" in source or "F(1);" in source:
                return _ok_verif()
            return _err_verif("compile_error", "RP0001")

    monkeypatch.setattr(cli_mod, "CliWorker", lambda *_a, **_kw: _DummyCtx())
    monkeypatch.setattr(cli_mod, "ViewerWorker", lambda *_a, **_kw: _DummyCtx())
    monkeypatch.setattr(cli_mod, "BatchVerificationBackend", _FakeVerifier)

    # rp-ai generate with --draft-candidates 3 emits telemetry in --json
    rc_gen = cli_mod.main([
        "generate",
        "Good plant",
        "--model",
        "mock:smoke",
        "--draft-candidates",
        "3",
        "--draft-retry-temperature",
        "0.75",
        "--mock-response",
        "```rp\nBAD\n```",
        "--mock-response",
        "```rp\nGOOD\n```",
        "--mock-response",
        "<ACCEPT/>",
        "--json",
    ])
    assert rc_gen == 0
    gen_json = json.loads(capsys.readouterr().out)
    assert gen_json["draft_candidates"] == 3
    assert gen_json["draft_candidates_tried"] == 2
    assert gen_json["final_status"] == "accepted"

    # rp-ai edit with --draft-candidates 2 skips no-op starter copy
    starter_file = tmp_path / "starter.rp"
    starter_file.write_text("axiom: F(1);\n", encoding="utf-8", newline="\n")
    rc_edit = cli_mod.main([
        "edit",
        str(starter_file),
        "Change it",
        "--model",
        "mock:smoke",
        "--no-vision",
        "--draft-candidates",
        "2",
        "--mock-response",
        "```rp\naxiom: F(1);\n```",
        "--mock-response",
        "```rp\nGOOD\n```",
        "--mock-response",
        "<ACCEPT/>",
        "--json",
    ])
    assert rc_edit == 0
    edit_json = json.loads(capsys.readouterr().out)
    assert edit_json["draft_candidates"] == 2
    assert edit_json["draft_candidates_tried"] == 2

    # Invalid CLI flag values exit 2 across generate/edit/bench
    for bad_argv in (
        ["generate", "x", "--draft-candidates", "0"],
        ["generate", "x", "--draft-candidates", "17"],
        ["generate", "x", "--temperature", "-0.1"],
        ["generate", "x", "--temperature", "nan"],
        ["generate", "x", "--draft-retry-temperature", "inf"],
        ["generate", "x", "--model-seed", "-1"],
        ["edit", str(starter_file), "x", "--draft-candidates", "0"],
        ["bench", "--draft-candidates", "99"],
        ["bench", "--temperature", "-1"],
        ["bench", "--model-seed", "-2"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            cli_mod.main(bad_argv)
        assert exc_info.value.code == 2
