"""Live `batch --json` integration tests for the BP.4 PR 3 agent loop and CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from rubberplant_ai.agent import (
    AgentConfig,
    AgentRunner,
    BatchVerificationBackend,
    load_prompt_pack,
)
from rubberplant_ai.bridge import CliWorker, ExecutionBudget, ViewerWorker, find_repo_root
from rubberplant_ai.clients import ImagePart, MockModelClient

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_all_eight_prompt_exemplars_compile_cleanly_live(version: str) -> None:
    repo_root = find_repo_root()
    examples_dir = repo_root / "examples"
    pack = load_prompt_pack(repo_root, version=version)  # type: ignore[arg-type]

    with CliWorker(repo_root=repo_root) as cli:
        for ex in pack.exemplars:
            resp = cli.check(source=ex.source, base_dir=examples_dir)
            assert resp.ok, f"[{version}] {ex.filename} failed check: {resp.stderr}"
            assert "warning RP03" not in resp.stderr, (
                f"[{version}] {ex.filename} emitted warnings: {resp.stderr}"
            )
            st = cli.stats(
                source=ex.source,
                base_dir=examples_dir,
                args=["--seed", "0"],
                budget=ExecutionBudget(),
            )
            assert st.ok and "warning RP03" not in st.stderr, (
                f"[{version}] {ex.filename} stats failed/warned: {st.stderr}"
            )


def test_live_batch_verification_catches_errors_warnings_budgets_and_blank_renders() -> None:
    repo_root = find_repo_root()
    examples_dir = repo_root / "examples"

    with (
        CliWorker(repo_root=repo_root) as cli,
        ViewerWorker(repo_root=repo_root) as viewer,
    ):
        backend = BatchVerificationBackend(cli, viewer)

        # 1. // comment syntax trap -> compile_error
        r_err = backend.verify(
            "// bad comment\naxiom: F;\n",
            base_dir=examples_dir,
            seed=0,
            budget=ExecutionBudget(),
            contact_sheet_size=768,
        )
        assert not r_err.ok and r_err.status == "compile_error"
        assert (r_err.check_ok, r_err.stats_ok, r_err.render_ok) == (False, False, False)

        # 2. RP0301 unreachable rule warning -> warning
        r_warn_compile = backend.verify(
            "axiom: F;\nF -> F F;\nF -> F;\n",
            base_dir=examples_dir,
            seed=0,
            budget=ExecutionBudget(),
            contact_sheet_size=768,
        )
        assert not r_warn_compile.ok and r_warn_compile.status == "warning"
        assert any("RP0301" in w for w in r_warn_compile.warnings)
        assert (r_warn_compile.check_ok, r_warn_compile.stats_ok, r_warn_compile.render_ok) == (
            True,
            True,
            False,
        )

        # 3. RP0305 unbalanced GC turtle warning -> warning
        r_warn_gc = backend.verify(
            "axiom: StartGC F;\n",
            base_dir=examples_dir,
            seed=0,
            budget=ExecutionBudget(),
            contact_sheet_size=768,
        )
        assert not r_warn_gc.ok and r_warn_gc.status == "warning"
        assert any("RP0305" in w for w in r_warn_gc.warnings)
        assert (r_warn_gc.check_ok, r_warn_gc.stats_ok, r_warn_gc.render_ok) == (
            True,
            False,
            False,
        )

        # 4. RP0206 module budget overrun -> budget_exceeded
        r_budget = backend.verify(
            "settings { derivations = 30; }\naxiom: F;\nF -> F F;\n",
            base_dir=examples_dir,
            seed=0,
            budget=ExecutionBudget(),
            contact_sheet_size=768,
        )
        assert not r_budget.ok and r_budget.status == "budget_exceeded"
        assert (r_budget.check_ok, r_budget.stats_ok, r_budget.render_ok) == (True, False, False)

        # 5. Empty geometry -> empty_geometry
        r_empty = backend.verify(
            "axiom: A;\nA -> empty;\n",
            base_dir=examples_dir,
            seed=0,
            budget=ExecutionBudget(),
            contact_sheet_size=768,
        )
        assert not r_empty.ok and r_empty.status == "empty_geometry"
        assert (r_empty.check_ok, r_empty.stats_ok, r_empty.render_ok) == (True, False, False)

        # 6. Zero-width non-GC !(0) F(1) -> caught by silhouette blank_render check
        r_blank = backend.verify(
            "axiom: !(0) F(1);\n",
            base_dir=examples_dir,
            seed=0,
            budget=ExecutionBudget(),
            contact_sheet_size=768,
        )
        assert not r_blank.ok and r_blank.status == "blank_render"
        assert r_blank.foreground_pixels == 0
        assert (r_blank.check_ok, r_blank.stats_ok, r_blank.render_ok) == (True, True, False)

        # 7. Clean 3D model -> ok with 768x768 PNG & foreground pixels > 0
        r_ok = backend.verify(
            "settings { derivations = 3; angle = 25; }\naxiom: !(0.5) F;\nF -> F[+F]F[-F]F;\n",
            base_dir=examples_dir,
            seed=0,
            budget=ExecutionBudget(),
            contact_sheet_size=768,
        )
        assert r_ok.ok and r_ok.status == "ok"
        assert r_ok.contact_sheet_png is not None
        assert r_ok.foreground_pixels is not None and r_ok.foreground_pixels > 0
        assert (r_ok.check_ok, r_ok.stats_ok, r_ok.render_ok) == (True, True, True)


def test_live_agent_generate_repair_and_edit_with_mock_client(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    examples_dir = repo_root / "examples"

    bad_draft = (
        "```rp\n// invalid comment\nsettings { derivations = 2; }\n"
        "axiom: F;\nF -> F[+F][-F];\n```"
    )
    fixed_v2 = (
        "```rp\n(* fixed comment *)\nsettings { derivations = 2; angle = 25; }\n"
        "axiom: !(0.4) F;\nF -> F[+F][-F];\n```"
    )

    client = MockModelClient([bad_draft, fixed_v2, "<ACCEPT/>"])
    trace_path = tmp_path / "traj.jsonl"
    artifacts_dir = tmp_path / "artifacts"

    with (
        CliWorker(repo_root=repo_root) as cli,
        ViewerWorker(repo_root=repo_root) as viewer,
    ):
        backend = BatchVerificationBackend(cli, viewer)
        runner = AgentRunner(client, backend, repo_root=repo_root)

        gen_res = runner.run_generate(
            "Make a small symmetric forked twig.",
            task_id="live_gen_repair",
            artifacts_dir=artifacts_dir,
            trace_jsonl=trace_path,
        )
        assert gen_res.final_status == "accepted"
        assert gen_res.final_ok is True
        assert [t.kind for t in gen_res.turns] == ["draft", "repair", "critique"]
        assert gen_res.turns[0].verification_status == "compile_error"
        assert gen_res.turns[1].verification_status == "ok"
        assert any(isinstance(p, ImagePart) for p in client.calls[2].messages[-1].parts)

        # Edit run against starter with vision + edit deltas
        starter = (
            "settings { derivations = 2; angle = 22; }\n"
            "let s = 1.0;\n"
            "axiom: !(0.5) F(s);\n"
            "F(x) -> F(x)[+F(x * 0.7)][-F(x * 0.7)];\n"
        )
        wider = (
            "settings { derivations = 2; angle = 38; }\n"
            "let s = 1.4;\n"
            "axiom: !(0.5) F(s);\n"
            "F(x) -> F(x)[+F(x * 0.85)][-F(x * 0.85)];\n"
        )
        edit_client = MockModelClient([f"```rp\n{wider}\n```", "<ACCEPT/>"])
        edit_res = AgentRunner(
            edit_client,
            backend,
            config=AgentConfig(seed=0),
            repo_root=repo_root,
        ).run_edit(
            starter,
            "Make the crown wider.",
            task_id="live_edit",
            base_dir=examples_dir,
            artifacts_dir=artifacts_dir,
            trace_jsonl=trace_path,
        )
        assert edit_res.final_status == "accepted"
        assert edit_res.starter_stats is not None
        assert any(isinstance(p, ImagePart) for p in edit_client.calls[0].messages[-1].parts)
        assert "Deltas vs starter:" in edit_client.calls[1].messages[-1].parts[0].text  # type: ignore[union-attr]

    rows = [json.loads(ln) for ln in trace_path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2
    assert rows[0]["task_id"] == "live_gen_repair"
    assert rows[1]["task_id"] == "live_edit"


def test_live_cli_generate_and_edit_subcommands(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    out_gen = tmp_path / "gen.rp"
    trace_file = tmp_path / "cli_trace.jsonl"

    proc_gen = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "generate",
            "Create a simple leaf.",
            "--model",
            "mock:smoke",
            "--mock-response",
            '```rp\ninclude L = "surfaces/leaf.s";\naxiom: \'(1) ~L(1);\n```',
            "--mock-response",
            "<ACCEPT/>",
            "-o",
            str(out_gen),
            "--trace-jsonl",
            str(trace_file),
            "--json",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc_gen.returncode == 0, proc_gen.stderr
    gen_json = json.loads(proc_gen.stdout)
    assert gen_json["final_status"] == "accepted"
    assert out_gen.is_file()
    assert "\r\n" not in out_gen.read_text(encoding="utf-8")

    # Edit with broken Turn 3: default fails (exit 1), --best-valid recovers Turn 2 (exit 0)
    out_edit = tmp_path / "edited.rp"
    proc_edit_fail = subprocess.run(
        [
            sys.executable,
            "-m",
            "rubberplant_ai.cli",
            "edit",
            str(out_gen),
            "Scale the leaf up.",
            "--base-dir",
            str(repo_root / "examples"),
            "--model",
            "mock:smoke",
            "--mock-response",
            "```rp\n// broken draft\naxiom: ~L;\n```",
            "--mock-response",
            '```rp\ninclude L = "surfaces/leaf.s";\naxiom: \'(1) ~L(2);\n```',
            "--mock-response",
            "```rp\n// broken critique refinement\naxiom: ~L;\n```",
            "--best-valid",
            "-o",
            str(out_edit),
            "--json",
        ],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc_edit_fail.returncode == 0, proc_edit_fail.stderr
    edit_json = json.loads(proc_edit_fail.stdout)
    assert edit_json["final_ok"] is False
    assert edit_json["used_best_valid"] is True
    assert edit_json["best_valid_turn"] == 2
    assert "~L(2)" in out_edit.read_text(encoding="utf-8")
