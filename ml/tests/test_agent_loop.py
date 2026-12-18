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
