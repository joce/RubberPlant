"""Live engine integration tests against real rubberplant & rubberplant-viewer batch --json."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from rubberplant_ai.bridge import (
    CliWorker,
    CliWorkerPool,
    ExecutionBudget,
    ViewerWorker,
    ViewerWorkerPool,
    find_repo_root,
)

pytestmark = pytest.mark.integration

_LEAF_SOURCE = 'include L = "surfaces/leaf.s";\naxiom: \'(1) ~L;\n'


def test_live_cli_worker_inline_base_dir_budget_and_pool(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    examples_dir = repo_root / "examples"

    with CliWorker(repo_root=repo_root) as cli:
        # 1. Valid inline source
        ok_resp = cli.check(source="axiom: F;\nF -> F F;\n")
        assert ok_resp.ok
        pid = cli.pid
        assert pid is not None

        # 2. Syntax error labels <inline>
        err_resp = cli.check(source="axiom: ???;\n")
        assert err_resp.exit_code == 1
        assert "<inline>" in err_resp.stderr

        # 3. Empty source -> RP0110
        empty_resp = cli.check(source="")
        assert empty_resp.exit_code == 1
        assert "RP0110" in empty_resp.stderr

        # 4. Inline source + base_dir resolves surfaces/leaf.s
        surf_resp = cli.stats(source=_LEAF_SOURCE, base_dir=examples_dir)
        assert surf_resp.ok
        assert surf_resp.json_stdout()["geometry"]["surface_count"] == 1

        # 5. derive injects only --max-modules (no usage error from --max-primitives)
        derive_resp = cli.derive(source="settings { derivations = 2; }\naxiom: F;\nF -> F F;\n")
        assert derive_resp.ok
        assert derive_resp.stdout.strip() == "F F F F"

        # 6. render inline source to temp SVG
        svg_path = tmp_path / "out.svg"
        render_resp = cli.render(source="axiom: F;\n", args=["-o", str(svg_path)])
        assert render_resp.ok
        assert svg_path.is_file() and "<svg" in svg_path.read_text(encoding="utf-8")

        # 7. RP0206 & RP0207 recovery without killing worker
        rp0206 = cli.stats(source="settings { derivations = 40; }\naxiom: F;\nF -> F F;\n")
        assert rp0206.exit_code == 1
        assert "RP0206" in rp0206.stderr
        assert cli.pid == pid

        rp0207 = cli.stats(
            source="settings { derivations = 3; }\naxiom: F;\nF -> F F;\n",
            budget=ExecutionBudget(max_modules=100, max_primitives=2),
        )
        assert rp0207.exit_code == 1
        assert "RP0207" in rp0207.stderr
        assert cli.pid == pid

        # 8. fmt inline source (no surface I/O, idempotent, syntax error -> 1, bad flag -> 2)
        fmt_resp = cli.fmt(
            source='(* note *)\ninclude L = "surfaces/missing.s";\naxiom: F-F;\nF->F+F;\n'
        )
        assert fmt_resp.ok
        assert fmt_resp.stderr == ""
        assert fmt_resp.stdout == (
            'include L = "surfaces/missing.s";\n\naxiom: F - F;\n\nF -> F + F;\n'
        )
        assert cli.fmt(source=fmt_resp.stdout).stdout == fmt_resp.stdout

        fmt_err = cli.fmt(source="axiom: ???;\n")
        assert fmt_err.exit_code == 1
        assert "<inline>" in fmt_err.stderr
        assert fmt_err.stdout == ""

        fmt_usage = cli.fmt(source="axiom: F;\n", args=["--angle", "30"])
        assert fmt_usage.exit_code == 2

        # 9. mutate inline source (alpha_rename, param_let_single, not_applicable, errors)
        mut_src = (
            "settings { derivations = 2; }\n"
            "let stem_h = 2.0;\n"
            "axiom: Stem(stem_h);\n"
            "Stem(l) -> F(l) [ +(25) F(l * 0.6) ] Stem(l * 0.8);\n"
        )
        m_ren = cli.mutate(mut_src, "alpha_rename", seed=4)
        assert m_ren.exit_code == 0 and m_ren.ok
        assert m_ren.op == "alpha_rename" and m_ren.direction == "invariant"
        assert m_ren.before is not None and m_ren.after is not None
        assert "rename_map" in m_ren.metadata
        assert cli.stats(source=m_ren.after).json_stdout()["geometry"] == (
            cli.stats(source=m_ren.before).json_stdout()["geometry"]
        )

        m_param = cli.mutate(
            mut_src,
            "param_let_single",
            seed=2,
            bounds={"stem_h": {"min": 1.0, "max": 4.0, "default": 2.0, "scale": "log"}},
        )
        assert m_param.exit_code == 0 and m_param.ok
        assert m_param.metadata["changes"][0]["name"] == "stem_h"
        assert 1.0 <= m_param.metadata["changes"][0]["new"] <= 4.0

        m_na = cli.mutate(mut_src, "struct_strip_weight", seed=0)
        assert m_na.exit_code == 0 and not m_na.ok and m_na.reason == "not_applicable"

        m_parse_err = cli.mutate("axiom: ???;\n", "alpha_rename", seed=0)
        assert m_parse_err.exit_code == 1 and not m_parse_err.ok
        assert "<inline>" in m_parse_err.stderr

        m_bad_op = cli.mutate(mut_src, "not_an_op", seed=0)
        assert m_bad_op.exit_code == 2 and not m_bad_op.ok

        # Healthy immediately afterward
        assert cli.stats(source="axiom: F;\n").ok
        assert cli.pid == pid

    # Pool concurrent stats, fmt, and mutate
    with CliWorkerPool(max_workers=2, repo_root=repo_root) as pool:
        results = pool.map(
            lambda w, n: w.stats(
                source=f"settings {{ derivations = {n}; }}\naxiom: F;\nF -> F F;\n"
            ),
            [0, 1, 2, 3],
        )
        assert [r.json_stdout()["geometry"]["segment_count"] for r in results] == [1, 2, 4, 8]

        fmt_fut = pool.fmt(source="axiom: F-F;\n")
        fmt_pool_resp = fmt_fut.result(timeout=5.0)
        assert fmt_pool_resp.ok
        assert fmt_pool_resp.stdout == "axiom: F - F;\n"

        mut_futs = [
            pool.mutate(
                "let h = 2.0;\naxiom: Stem(h);\nStem(l) -> F(l);\n",
                "alpha_rename",
                seed=s,
            )
            for s in (0, 1, 2)
        ]
        mut_res = [f.result(timeout=5.0) for f in mut_futs]
        assert all(r.ok and r.op == "alpha_rename" for r in mut_res)


def test_live_viewer_worker_inline_png_recovery_and_pool(tmp_path: Path) -> None:
    repo_root = find_repo_root()
    examples_dir = repo_root / "examples"

    with ViewerWorker(repo_root=repo_root) as viewer:
        load_resp = viewer.load(source=_LEAF_SOURCE, base_dir=examples_dir)
        assert load_resp.ok
        pid = viewer.pid
        assert pid is not None

        # Inline silhouette + stats
        sil_resp = viewer.silhouette(
            inline_png=True,
            size=128,
            camera="0,0,fit",
            stats=True,
        )
        assert sil_resp.ok
        assert sil_resp.png_bytes is not None
        assert sil_resp.json_stdout()["geometry"]["surface_count"] == 1

        with Image.open(io.BytesIO(sil_resp.png_bytes)) as img:
            assert img.mode == "L"
            assert img.size == (128, 128)
            arr = np.asarray(img)
            unique_vals = set(np.unique(arr).tolist())
            assert unique_vals == {0, 255}

        # Inline contact-sheet + disk contact-sheet
        sheet_inline = viewer.contact_sheet(inline_png=True, size=256)
        assert sheet_inline.ok and sheet_inline.png_bytes is not None
        with Image.open(io.BytesIO(sheet_inline.png_bytes)) as img:
            assert img.mode == "RGB"
            assert img.size == (256, 256)

        sheet_file = tmp_path / "sheet.png"
        sheet_disk = viewer.contact_sheet(output_path=sheet_file, size=256)
        assert sheet_disk.ok
        assert sheet_file.is_file() and sheet_file.read_bytes() == sheet_inline.png_bytes

        # Failed load (RP0206) preserves PID and previously loaded scene
        fail_load = viewer.load(source="settings { derivations = 40; }\naxiom: F;\nF -> F F;\n")
        assert fail_load.exit_code == 1
        assert "RP0206" in fail_load.stderr
        assert viewer.pid == pid

        recovered_stats = viewer.stats()
        assert recovered_stats.ok
        assert recovered_stats.json_stdout()["geometry"]["surface_count"] == 1

    # Pool concurrent silhouettes
    with ViewerWorkerPool(max_workers=2, repo_root=repo_root) as pool:
        sources = [
            "axiom: F(1);\n",
            "axiom: F(1) [+F(0.6)] [-F(0.6)];\n",
            "axiom: F(1) &(30) F(1);\n",
            "axiom: +(20) F(1) /(45) F(1);\n",
        ]
        pairs = pool.map(
            lambda w, src: w.load_and_silhouette(source=src, size=128, camera="0,0,fit"),
            sources,
        )
        for load_r, sil_r in pairs:
            assert load_r.ok
            assert sil_r is not None and sil_r.ok and sil_r.png_bytes is not None
            with Image.open(io.BytesIO(sil_r.png_bytes)) as img:
                assert img.mode == "L"
                assert img.size == (128, 128)


def test_rp_ai_bridge_check_cli_json() -> None:
    repo_root = find_repo_root()
    proc = subprocess.run(
        [sys.executable, "-m", "rubberplant_ai.cli", "bridge-check", "--json"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=30.0,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["cli_smoke"]["budget_recovered"] is True
    assert data["viewer_smoke"]["surface_count"] == 1
