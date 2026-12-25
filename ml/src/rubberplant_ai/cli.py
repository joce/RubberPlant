"""Minimal CLI entrypoint (`uv run --project ml rp-ai ...`)."""

from __future__ import annotations

import argparse
import json
import math
import platform
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .agent import (
    DEFAULT_PROMPT_PACK_VERSION,
    MAX_DRAFT_CANDIDATES,
    AgentConfig,
    AgentResult,
    AgentRunner,
    BatchVerificationBackend,
    load_prompt_pack,
    sanitize_task_id,
)
from .bench import (
    calibrate_judge_on_v1,
    generate_bench_gallery,
    judge_benchmark_run,
    load_benchmark_suite,
    run_benchmark,
    validate_benchmark_suites,
)
from .bench.judge import _atomic_write_json, _is_forbidden_human_scores_path
from .bridge import (
    CMAES_BUDGET,
    BridgeError,
    CliWorker,
    ExecutionBudget,
    ViewerWorker,
    find_dotnet,
    find_repo_root,
    resolve_cli_binary,
    resolve_viewer_binary,
)
from .clients import ClientError, RetryConfig, create_client
from .cmaes import (
    BinarizeConfig,
    CmaesConfig,
    LossWeights,
    fit_image,
    load_cmaes_targets_file,
    run_cmaes_eval,
)
from .corpus import (
    CATEGORIES,
    check_grammar_similarity,
    load_manifest,
    merge_fragments,
    merge_synth_fragments,
    render_corpus_review,
    render_synth_corpus_gallery,
    validate_corpus,
    validate_synth_corpus,
)
from .synth import (
    SynthBuildConfig,
    build_synth_dataset,
    validate_synth_dataset,
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _default_rid() -> str:
    machine = platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "x64"
    if sys.platform == "win32":
        return f"win-{arch}"
    if sys.platform == "darwin":
        return f"osx-{arch}"
    return f"linux-{arch}"


def _cmd_build_aot(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    dotnet = find_dotnet(for_sdk=True, repo_root=repo_root)
    rid = args.rid or _default_rid()

    targets: list[tuple[str, str, Path]] = []
    if args.target in {"all", "cli"}:
        targets.append(("cli", "src/RubberPlant.Cli", repo_root / "out" / "aot"))
    if args.target in {"all", "viewer"}:
        targets.append(("viewer", "src/RubberPlant.Viewer", repo_root / "out" / "aot-viewer"))

    for label, proj, out_dir in targets:
        cmd = [
            dotnet,
            "publish",
            proj,
            "-c",
            "Release",
            "-r",
            rid,
            "--nologo",
            "-o",
            str(out_dir),
        ]
        print(f"Publishing {label} ({rid}) -> {out_dir}", flush=True)
        proc = subprocess.run(cmd, cwd=str(repo_root), check=False)
        if proc.returncode != 0:
            return proc.returncode

    return 0


def _cmd_bridge_check(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    cli_spec = resolve_cli_binary(args.cli, repo_root=repo_root)

    report: dict[str, Any] = {
        "repo_root": str(repo_root),
        "cli": {"source": cli_spec.source, "argv": list(cli_spec.argv)},
    }

    with CliWorker(cli_spec.argv, repo_root=repo_root, append_batch_args=True) as cli:
        check_resp = cli.check(source="axiom: F;\nF -> F F;\n")
        if not check_resp.ok:
            raise RuntimeError(f"CLI check failed: {check_resp.stderr}")
        pid_before = cli.pid

        stats_resp = cli.stats(source="settings { derivations = 2; }\naxiom: F;\nF -> F F;\n")
        if not stats_resp.ok:
            raise RuntimeError(f"CLI stats failed: {stats_resp.stderr}")
        stats_json = stats_resp.json_stdout()

        budget_resp = cli.stats(source="settings { derivations = 40; }\naxiom: F;\nF -> F F;\n")
        if budget_resp.exit_code != 1 or "RP0206" not in budget_resp.stderr:
            raise RuntimeError(
                f"expected RP0206 exit=1, got exit={budget_resp.exit_code} "
                f"stderr={budget_resp.stderr!r}"
            )

        recovery_resp = cli.check(source="axiom: F;\n")
        if not recovery_resp.ok:
            raise RuntimeError(f"CLI recovery check failed: {recovery_resp.stderr}")
        pid_after = cli.pid
        if pid_before is None or pid_before != pid_after:
            raise RuntimeError(f"CLI worker did not stay persistent ({pid_before} -> {pid_after})")

        report["cli_smoke"] = {
            "pid": pid_after,
            "segment_count": stats_json["geometry"]["segment_count"],
            "budget_recovered": True,
        }

    if not args.skip_viewer:
        viewer_spec = resolve_viewer_binary(args.viewer, repo_root=repo_root)
        report["viewer"] = {"source": viewer_spec.source, "argv": list(viewer_spec.argv)}
        examples_dir = repo_root / "examples"

        with ViewerWorker(viewer_spec.argv, repo_root=repo_root, append_batch_args=True) as viewer:
            load_resp = viewer.load(
                source='include L = "surfaces/leaf.s";\naxiom: \'(1) ~L;\n',
                base_dir=examples_dir,
            )
            if not load_resp.ok:
                raise RuntimeError(f"Viewer load failed: {load_resp.stderr}")

            sil_resp = viewer.silhouette(
                inline_png=True,
                size=128,
                camera="0,0,fit",
                stats=True,
            )
            if not sil_resp.ok or sil_resp.png_bytes is None:
                raise RuntimeError(f"Viewer silhouette failed: {sil_resp.stderr}")
            if not sil_resp.png_bytes.startswith(_PNG_SIGNATURE):
                raise RuntimeError("Viewer silhouette did not emit a valid PNG signature")
            sil_stats = sil_resp.json_stdout()
            if sil_stats["geometry"]["surface_count"] != 1:
                raise RuntimeError(
                    f"expected surface_count=1, got {sil_stats['geometry']['surface_count']}"
                )

            report["viewer_smoke"] = {
                "pid": viewer.pid,
                "png_bytes": len(sil_resp.png_bytes),
                "surface_count": sil_stats["geometry"]["surface_count"],
            }

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"CLI ({report['cli']['source']}): {' '.join(report['cli']['argv'])}")
        print(
            f"  ok: pid={report['cli_smoke']['pid']} "
            f"segments={report['cli_smoke']['segment_count']} rp0206_recovered=True"
        )
        if "viewer" in report:
            print(f"Viewer ({report['viewer']['source']}): {' '.join(report['viewer']['argv'])}")
            print(
                f"  ok: pid={report['viewer_smoke']['pid']} "
                f"png_bytes={report['viewer_smoke']['png_bytes']} "
                f"surface_count={report['viewer_smoke']['surface_count']}"
            )
    return 0


def _parse_budget_limit(raw: str) -> int | str:
    if raw == "unlimited":
        return "unlimited"
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"expected positive integer or 'unlimited', got {raw!r}"
        ) from exc
    if val < 1:
        raise argparse.ArgumentTypeError(f"expected >= 1 or 'unlimited', got {val}")
    return val


def _parse_positive_timeout(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected positive number, got {raw!r}") from exc
    if not math.isfinite(val) or val <= 0.0:
        raise argparse.ArgumentTypeError(f"expected finite timeout > 0, got {raw!r}")
    return val


def _parse_draft_candidates(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"expected integer in 1..{MAX_DRAFT_CANDIDATES}, got {raw!r}"
        ) from exc
    if not 1 <= val <= MAX_DRAFT_CANDIDATES:
        raise argparse.ArgumentTypeError(
            f"expected integer in 1..{MAX_DRAFT_CANDIDATES}, got {val}"
        )
    return val


def _parse_non_negative_temp(raw: str) -> float:
    try:
        val = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected finite number >= 0, got {raw!r}") from exc
    if not math.isfinite(val) or val < 0.0:
        raise argparse.ArgumentTypeError(f"expected finite number >= 0, got {raw!r}")
    return 0.0 if val == 0.0 else val


def _parse_non_negative_int(raw: str) -> int:
    try:
        val = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"expected non-negative integer, got {raw!r}") from exc
    if val < 0:
        raise argparse.ArgumentTypeError(f"expected non-negative integer, got {val}")
    return val


def _add_agent_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--model",
        default="gemini:gemini-4-neon",
        help="Model spec `<provider>:<model>[@base_url]` (default: gemini:gemini-4-neon).",
    )
    p.add_argument("-o", "--output", default=None, help="Output `.rp` path (UTF-8 LF).")
    p.add_argument(
        "--base-dir",
        default=None,
        help="Base directory for relative `.s` includes (default: input dir or examples/).",
    )
    p.add_argument("--seed", type=int, default=0, help="RubberPlant RNG seed (default: 0).")
    p.add_argument(
        "--model-seed",
        type=_parse_non_negative_int,
        default=None,
        help="Optional non-negative LLM sampling seed.",
    )
    p.add_argument(
        "--temperature",
        type=_parse_non_negative_temp,
        default=0.2,
        help="Sampling temperature (default: 0.2).",
    )
    p.add_argument(
        "--max-tokens",
        type=int,
        default=4096,
        help="Max output tokens per LLM call (default: 4096).",
    )
    p.add_argument(
        "--thinking-level",
        default=None,
        help="Optional thinking level passed to provider adapter (e.g. low, medium, high, xhigh).",
    )
    p.add_argument(
        "--draft-candidates",
        type=_parse_draft_candidates,
        default=1,
        help=(
            f"Turn-1 early-exit best-of-K draft candidates in 1..{MAX_DRAFT_CANDIDATES} "
            "(default: 1)."
        ),
    )
    p.add_argument(
        "--draft-retry-temperature",
        type=_parse_non_negative_temp,
        default=None,
        help=(
            "Optional sampling temperature for Turn-1 retry candidates 2..K "
            "(default: max(temperature, 0.6))."
        ),
    )
    p.add_argument(
        "--prompt-pack",
        choices=("v1", "v2"),
        default=DEFAULT_PROMPT_PACK_VERSION,
        help=f"Prompt pack version (default: {DEFAULT_PROMPT_PACK_VERSION}).",
    )
    p.add_argument(
        "--no-vision",
        action="store_true",
        help="Disable contact-sheet PNG attachment (text + stats telemetry only).",
    )
    p.add_argument(
        "--best-valid",
        action="store_true",
        help="Interactive fallback: output the last valid `.rp` attempt if the final turn failed.",
    )
    p.add_argument(
        "--trace-jsonl",
        default=None,
        help="Optional JSONL trajectory log file to append the run record to.",
    )
    p.add_argument(
        "--artifacts-dir",
        default=None,
        help="Optional directory to save per-turn 768x768 contact-sheet PNG artifacts.",
    )
    p.add_argument("--task-id", default=None, help="Optional task identifier for trajectory logs.")
    p.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p.add_argument(
        "--max-modules",
        type=_parse_budget_limit,
        default=200_000,
        help="Engine --max-modules limit (default: 200000).",
    )
    p.add_argument(
        "--max-primitives",
        type=_parse_budget_limit,
        default=100_000,
        help="Engine --max-primitives limit (default: 100000).",
    )
    p.add_argument(
        "--mock-response",
        action="append",
        default=None,
        help="Scripted response for `mock:` provider testing (repeatable).",
    )
    p.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")


def _emit_agent_result(args: argparse.Namespace, result: AgentResult) -> int:
    selected = result.selected_rp(best_valid=bool(args.best_valid))
    used_best_valid = bool(
        args.best_valid and not result.final_ok and result.best_valid_rp is not None
    )
    succeeded = result.final_ok or used_best_valid

    out_path: Path | None = Path(args.output) if args.output else None
    wrote_output = False
    if succeeded and out_path is not None and selected is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        normalized = selected.replace("\r\n", "\n").replace("\r", "\n")
        if not normalized.endswith("\n"):
            normalized += "\n"
        out_path.write_text(normalized, encoding="utf-8", newline="\n")
        wrote_output = True

    if args.json:
        draft_candidates_tried = (
            len(result.turns[0].draft_candidates)
            if result.turns and result.turns[0].draft_candidates is not None
            else 1
        )
        payload = {
            "task_id": result.task_id,
            "mode": result.mode,
            "model": result.model,
            "provider": result.provider,
            "final_status": result.final_status,
            "final_ok": result.final_ok,
            "used_best_valid": used_best_valid,
            "best_valid_turn": result.best_valid_turn,
            "selected_rp": selected,
            "final_rp": result.final_rp,
            "output_path": str(out_path) if wrote_output else None,
            "turns": len(result.turns),
            "draft_candidates": result.draft_candidates,
            "draft_candidates_tried": draft_candidates_tried,
            "total_usage": {
                "input_tokens": result.total_usage.input_tokens,
                "output_tokens": result.total_usage.output_tokens,
                "cached_tokens": result.total_usage.cached_tokens,
            },
            "total_latency_ms": result.total_latency_ms,
        }
        print(json.dumps(payload, indent=2))
    elif out_path is not None:
        status_note = f" (best-valid turn {result.best_valid_turn})" if used_best_valid else ""
        if wrote_output:
            print(
                f"[{result.final_status}{status_note}] wrote {out_path} "
                f"({len(result.turns)} turn(s))"
            )
        else:
            print(
                f"[{result.final_status}] no valid .rp produced ({len(result.turns)} turn(s))",
                file=sys.stderr,
            )
    else:
        status_note = f" (best-valid turn {result.best_valid_turn})" if used_best_valid else ""
        print(
            f"[{result.final_status}{status_note}] {len(result.turns)} turn(s)",
            file=sys.stderr,
        )
        if succeeded and selected is not None:
            sys.stdout.write(selected)

    return 0 if succeeded else 1


def _run_agent_cli(args: argparse.Namespace, *, mode: str) -> int:
    repo_root = find_repo_root()
    budget = ExecutionBudget(
        max_modules=args.max_modules,
        max_primitives=args.max_primitives,
    )
    config = AgentConfig(
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        seed=args.seed,
        model_seed=args.model_seed,
        thinking_level=args.thinking_level,
        budget=budget,
        draft_candidates=args.draft_candidates,
        draft_retry_temperature=args.draft_retry_temperature,
    )
    supports_vision: bool | None = False if args.no_vision else None
    client = create_client(
        args.model,
        supports_vision=supports_vision,
        mock_responses=args.mock_response,
    )
    trace_path = Path(args.trace_jsonl) if args.trace_jsonl else None
    artifacts_dir = Path(args.artifacts_dir) if args.artifacts_dir else None

    with (
        CliWorker(args.cli, default_budget=budget, repo_root=repo_root) as cli,
        ViewerWorker(args.viewer, default_budget=budget, repo_root=repo_root) as viewer,
    ):
        verifier = BatchVerificationBackend(cli, viewer)
        pack = load_prompt_pack(repo_root, version=args.prompt_pack)
        runner = AgentRunner(
            client, verifier, prompt_pack=pack, config=config, repo_root=repo_root
        )
        if mode == "edit":
            input_path = Path(args.input)
            starter_source = (
                input_path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            )
            base_dir = (Path(args.base_dir) if args.base_dir else input_path.parent).resolve()
            task_id = args.task_id or input_path.stem
            result = runner.run_edit(
                starter_source,
                args.instruction,
                task_id=task_id,
                base_dir=base_dir,
                artifacts_dir=artifacts_dir,
                trace_jsonl=trace_path,
            )
        else:
            base_dir = (
                Path(args.base_dir) if args.base_dir else (repo_root / "examples")
            ).resolve()
            task_id = args.task_id or "generate"
            result = runner.run_generate(
                args.instruction,
                task_id=task_id,
                base_dir=base_dir,
                artifacts_dir=artifacts_dir,
                trace_jsonl=trace_path,
            )

    return _emit_agent_result(args, result)


def _cmd_edit(args: argparse.Namespace) -> int:
    return _run_agent_cli(args, mode="edit")


def _cmd_generate(args: argparse.Namespace) -> int:
    return _run_agent_cli(args, mode="generate")


def _cmd_corpus_validate(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    manifest_path = (
        Path(args.manifest) if args.manifest else (repo_root / "corpus" / "manifest.json")
    )
    corpus_dir = Path(args.corpus_dir) if args.corpus_dir else None
    split_lock_path = Path(args.split_lock) if args.split_lock else None
    try:
        report = validate_corpus(
            manifest_path,
            corpus_dir=corpus_dir,
            split_lock_path=split_lock_path,
            fragment=bool(args.fragment),
            allow_partial=bool(args.allow_partial),
            category=args.category,
            family_ids=args.family,
            latin_samples=args.latin_samples,
            max_workers=args.workers,
            cli_binary=args.cli,
            repo_root=repo_root,
        )
    except (BridgeError, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "global_errors": [str(exc)], "families": []}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for err in report.global_errors:
            print(f"[GLOBAL ERROR] {err}", file=sys.stderr)
        for fam in report.families:
            if fam.ok:
                print(
                    f"[PASS] {fam.family_id} ({fam.category}/{fam.split}) "
                    f"prims={fam.primitive_count} "
                    f"probes={fam.probes_passed}/{fam.probes_run}"
                )
            else:
                print(
                    f"[FAIL] {fam.family_id} ({fam.category}/{fam.split}): "
                    + "; ".join(fam.errors),
                    file=sys.stderr,
                )
        print(
            f"corpus-validate: {report.passed_count}/{len(report.families)} passed "
            f"in {report.elapsed_s:.2f}s"
        )

    return 0 if report.ok else 1


def _cmd_corpus_render(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    manifest_path = (
        Path(args.manifest) if args.manifest else (repo_root / "corpus" / "manifest.json")
    )
    corpus_dir = Path(args.corpus_dir) if args.corpus_dir else None
    out_dir = Path(args.out_dir) if args.out_dir else (repo_root / "ml" / "runs" / "corpus-review")
    try:
        report = render_corpus_review(
            manifest_path,
            out_dir,
            corpus_dir=corpus_dir,
            fragment=bool(args.fragment),
            category=args.category,
            family_ids=args.family,
            size=args.size,
            max_workers=args.workers,
            montage=not bool(args.no_montage),
            viewer_binary=args.viewer,
            repo_root=repo_root,
        )
    except (BridgeError, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "families": []}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for fam in report.families:
            if not fam.ok:
                print(
                    f"[RENDER FAIL] {fam.family_id}: {fam.error}",
                    file=sys.stderr,
                )
        passed = sum(1 for f in report.families if f.ok)
        print(
            f"corpus-render: {passed}/{len(report.families)} rendered to {report.out_dir} "
            f"in {report.elapsed_s:.2f}s"
        )
        if report.html_gallery:
            print(f"  gallery: {report.html_gallery}")
        for sheet in report.overview_sheets:
            print(f"  overview: {sheet}")

    return 0 if report.ok else 1


def _cmd_corpus_merge(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    output_path = Path(args.output) if args.output else (repo_root / "corpus" / "manifest.json")
    fragment_paths = [Path(p) for p in args.fragments]
    try:
        merged = merge_fragments(fragment_paths, output_path)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    print(f"Merged {len(merged.families)} families -> {output_path.resolve()}")

    if args.check_similarity:
        corpus_dir = output_path.resolve().parent
        matches = check_grammar_similarity(
            merged,
            corpus_dir,
            examples_dir=repo_root / "examples",
            warn_threshold=args.warn_threshold,
        )
        if not matches:
            print(f"Similarity check: 0 pairs >= {args.warn_threshold:.2f}")
        else:
            print(f"Similarity warnings (>= {args.warn_threshold:.2f}): {len(matches)}")
            for m in matches:
                tag = "CROSS-SPLIT" if m.cross_split else "same-split"
                print(
                    f"  [{tag}] {m.left_id} ({m.left_split}) <-> {m.right_id} ({m.right_split}): "
                    f"jaccard={m.jaccard_3gram:.3f}, seq={m.sequence_ratio:.3f}"
                )
    return 0


def _cmd_synth_corpus_validate(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    manifest_path = Path(args.manifest) if args.manifest else None
    plan_path = Path(args.plan) if args.plan else None
    synth_dir = Path(args.synth_dir) if args.synth_dir else None
    try:
        report = validate_synth_corpus(
            manifest_path,
            plan_path=plan_path,
            synth_dir=synth_dir,
            fragment=bool(args.fragment),
            category=args.category,
            batch=args.batch,
            species_ids=args.species,
            latin_samples=args.latin_samples,
            max_workers=args.workers,
            cli_binary=args.cli,
            repo_root=repo_root,
        )
    except (BridgeError, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "global_errors": [str(exc)], "species": []}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for err in report.global_errors:
            print(f"[GLOBAL ERROR] {err}", file=sys.stderr)
        for sp in report.species:
            if sp.ok:
                print(
                    f"[PASS] {sp.species_id} ({sp.category}/{sp.batch}) "
                    f"lines={sp.line_count} prims={sp.primitive_count} "
                    f"probes={sp.probes_passed}/{sp.probes_run}"
                )
            else:
                print(
                    f"[FAIL] {sp.species_id} ({sp.category}/{sp.batch}): "
                    + "; ".join(sp.errors),
                    file=sys.stderr,
                )
        print(
            f"synth-corpus-validate: ok={report.ok} plan={report.plan_count} "
            f"landed={report.passed_count}/{len(report.species)} in {report.elapsed_s:.2f}s"
        )
    return 0 if report.ok else 1


def _cmd_synth_corpus_merge(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    output_path = (
        Path(args.output) if args.output else (repo_root / "synth_corpus" / "manifest.json")
    )
    append_to = Path(args.append_to) if args.append_to else None
    fragment_paths = [Path(p) for p in args.fragments]
    try:
        merged = merge_synth_fragments(
            fragment_paths,
            output_path,
            append_to=append_to,
            replace=bool(args.replace),
        )
    except (OSError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    print(f"Merged {len(merged.species)} synth_corpus species -> {output_path.resolve()}")
    return 0


def _cmd_synth_corpus_render(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    manifest_path = Path(args.manifest) if args.manifest else None
    synth_dir = Path(args.synth_dir) if args.synth_dir else None
    out_dir = (
        Path(args.out_dir)
        if args.out_dir
        else (repo_root / "ml" / "runs" / "synth-corpus-gallery")
    )
    try:
        report = render_synth_corpus_gallery(
            manifest_path,
            out_dir,
            synth_dir=synth_dir,
            fragment=bool(args.fragment),
            category=args.category,
            batch=args.batch,
            species_ids=args.species,
            size=args.size,
            max_workers=args.workers,
            montage=not bool(args.no_montage),
            viewer_binary=args.viewer,
            repo_root=repo_root,
        )
    except (BridgeError, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc), "species": []}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for sp in report.species:
            if not sp.ok:
                print(f"[RENDER FAIL] {sp.species_id}: {sp.error}", file=sys.stderr)
        passed = sum(1 for s in report.species if s.ok)
        print(
            f"synth-corpus-render: {passed}/{len(report.species)} rendered to {report.out_dir} "
            f"in {report.elapsed_s:.2f}s"
        )
        if report.html_gallery:
            print(f"  gallery: {report.html_gallery}")
        for sheet in report.batch_sheets:
            print(f"  batch_sheet: {sheet}")
    return 0 if report.ok else 1


def _cmd_synth_build(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    out_dir = (
        Path(args.out_dir)
        if args.out_dir
        else (repo_root / "ml" / "runs" / "synth_datasets" / "synth_v1")
    )
    target_sft = 40 if args.smoke and args.target_sft is None else (
        6000 if args.target_sft is None else int(args.target_sft)
    )
    target_grpo = 12 if args.smoke and args.target_grpo is None else (
        1000 if args.target_grpo is None else int(args.target_grpo)
    )
    config = SynthBuildConfig(
        out_dir=out_dir,
        seed=int(args.seed),
        target_sft=target_sft,
        target_grpo=target_grpo,
        ablation_45_only=bool(args.ablation_45_only),
        workers=args.workers,
        render=not bool(args.no_render),
        cli_binary=args.cli,
        viewer_binary=args.viewer,
        captions_json=Path(args.captions_json) if args.captions_json else None,
        extra_repair_traces=(
            Path(args.extra_repair_traces) if args.extra_repair_traces else None
        ),
        repo_root=repo_root,
        thinking=bool(args.thinking),
    )
    try:
        report = build_synth_dataset(config)
    except (BridgeError, OSError, RuntimeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(
            f"synth-build -> {report.out_dir} (seed={report.seed}, "
            f"ablation_45_only={report.ablation_45_only}, render={report.render_enabled}, "
            f"thinking={report.thinking_mode})"
        )
        print(
            f"  train={report.train_count} {report.train_slice_counts} | "
            f"sft_dev={report.sft_dev_count} | grpo={report.grpo_count} | "
            f"images={report.images_written} in {report.elapsed_s:.2f}s"
        )
    return 0


def _cmd_synth_validate(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve() if args.repo_root else find_repo_root()
    expect_thinking: bool | None = (
        None
        if args.expect_thinking == "auto"
        else (args.expect_thinking == "true")
    )
    try:
        report = validate_synth_dataset(
            Path(args.dataset_dir),
            repo_root=repo_root,
            expect_thinking=expect_thinking,
        )
    except (OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "errors": [str(exc)]}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for err in report.errors:
            print(f"[FAIL] {err}", file=sys.stderr)
        for warn in report.warnings:
            print(f"[WARN] {warn}", file=sys.stderr)
        print(
            f"synth-validate: ok={report.ok} thinking={report.thinking_mode} "
            f"train={report.train_count} sft_dev={report.sft_dev_count} "
            f"grpo={report.grpo_count} rp_blocks={report.rp_blocks_checked} "
            f"errors={len(report.errors)} in {report.elapsed_s:.2f}s"
        )
    return 0 if report.ok else 1


def _cmd_bench(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    bench_ver = args.bench_version
    if args.suite == "smoke":
        suite_path = repo_root / "benchmarks" / bench_ver / "smoke.json"
        suite_label = "smoke"
    elif args.suite == "full":
        suite_path = repo_root / "benchmarks" / bench_ver / "tasks.json"
        suite_label = "full"
    elif args.suite == "gen_unseen":
        suite_path = repo_root / "benchmarks" / bench_ver / "gen_unseen.json"
        suite_label = "gen_unseen"
    else:
        suite_path = Path(args.suite)
        suite_label = sanitize_task_id(suite_path.stem)
        if suite_path.is_file():
            try:
                loaded_ver = load_benchmark_suite(suite_path).version
                bench_ver = f"v{loaded_ver}"
            except (OSError, ValueError):
                pass

    if args.out_dir:
        run_dir = Path(args.out_dir)
    else:
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        safe_model = sanitize_task_id(args.model)
        run_dir = (
            repo_root / "benchmarks" / bench_ver / "runs" / f"{stamp}_{suite_label}_{safe_model}"
        )

    budget = ExecutionBudget(
        max_modules=args.max_modules,
        max_primitives=args.max_primitives,
    )
    config = AgentConfig(
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        seed=args.seed,
        model_seed=args.model_seed,
        thinking_level=args.thinking_level,
        budget=budget,
        draft_candidates=args.draft_candidates,
        draft_retry_temperature=args.draft_retry_temperature,
    )
    supports_vision: bool | None = False if args.no_vision else None

    retry_cfg = RetryConfig(
        max_retries=5,
        base_delay_s=2.0,
        max_delay_s=60.0,
        timeout_s=args.timeout,
    )

    def _make_client() -> Any:
        return create_client(
            args.model,
            supports_vision=supports_vision,
            retry=retry_cfg,
            mock_responses=args.mock_response,
        )

    def _log_progress(idx: int, total: int, res: Any) -> None:
        passed = sum(1 for a in res.assertions if a.passed)
        total_a = len(res.assertions)
        usd = f"${res.estimated_usd:.4f}" if res.estimated_usd is not None else "n/a"
        cands_note = (
            f" cands={res.draft_candidates_tried}/{args.draft_candidates}"
            if args.draft_candidates > 1
            else ""
        )
        print(
            f"[{idx}/{total}] {res.task_id} ({res.category}) status={res.final_status} "
            f"assert={passed}/{total_a}{cands_note} cost={usd} time={res.wall_time_s:.1f}s",
            file=sys.stderr,
            flush=True,
        )

    try:
        report = run_benchmark(
            suite_path=suite_path,
            client_factory=_make_client,
            run_dir=run_dir,
            agent_config=config,
            prompt_pack_version=args.prompt_pack,
            category=args.category,
            task_ids=args.task,
            workers=args.workers,
            cli_binary=args.cli,
            viewer_binary=args.viewer,
            repo_root=repo_root,
            resume=bool(args.resume),
            on_task_done=_log_progress,
        )
        if not args.no_gallery:
            generate_bench_gallery(Path(report.run_dir))
    except (BridgeError, ClientError, OSError, RuntimeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_summary_dict(), indent=2))
    else:
        ov = report.overall
        print(
            f"bench ({report.suite}, {report.provider}:{report.model}): "
            f"n={ov['task_count']} compile@1={ov['compile@1']:.3f} "
            f"compile@3={ov['compile@3']:.3f} 0-warn={ov['zero_warning']:.3f} "
            f"assert-all={ov['constraint_pass_all']:.3f} "
            f"assert-mean={ov['constraint_pass_mean']:.3f} "
            f"wall={report.wall_time_s:.2f}s"
        )
        for cat, grp in report.by_category.items():
            print(
                f"  {cat}: n={grp['task_count']} compile@1={grp['compile@1']:.3f} "
                f"compile@3={grp['compile@3']:.3f} assert-all={grp['constraint_pass_all']:.3f} "
                f"assert-mean={grp['constraint_pass_mean']:.3f}"
            )
        print(f"  run_dir: {report.run_dir}")
    return 0


def _cmd_bench_gallery(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    out_path = Path(args.output) if args.output else None
    try:
        gallery_path = generate_bench_gallery(
            run_dir,
            out_path=out_path,
            embed_images=bool(args.embed_images),
            show_vlm_judge=bool(args.show_vlm_judge),
        )
    except (OSError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    print(f"wrote {gallery_path}")
    return 0


def _cmd_bench_judge(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    retry_cfg = RetryConfig(
        max_retries=5,
        base_delay_s=2.0,
        max_delay_s=60.0,
        timeout_s=args.timeout,
    )

    def _make_client() -> Any:
        return create_client(
            args.model,
            retry=retry_cfg,
            mock_responses=args.mock_response,
        )

    try:
        payload = judge_benchmark_run(
            Path(args.run_dir),
            client_factory=_make_client,
            thinking_level=args.thinking_level,
            max_tokens=args.max_tokens,
            workers=args.workers,
            resume=bool(args.resume),
            out_path=Path(args.output) if args.output else None,
            task_ids=args.task,
            anchors_image_path=Path(args.anchors) if args.anchors else None,
            use_default_anchors=not bool(args.no_anchors),
            repo_root=repo_root,
        )
    except (ClientError, OSError, RuntimeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        ov = payload["summary"]["overall"]
        usd = ov.get("estimated_usd")
        usd_s = f"${usd:.4f}" if isinstance(usd, (int, float)) else "n/a"
        print(
            f"bench-judge ({payload['judge_provider']}:{payload['judge_model']} "
            f"think={payload['judge_thinking_level']}): "
            f"n={ov['judged_count']} (rendered={ov['rendered_count']}, "
            f"failed={ov['skipped_failed_count']}) "
            f"plaus={ov.get('botanical_plausibility', 0):.3f} "
            f"fid={ov.get('instruction_fidelity', 0):.3f} "
            f"3d={ov.get('fullness_and_organs', 0):.3f} "
            f"comp={ov.get('composite', 0):.3f} usd={usd_s}"
        )
    return 0


def _cmd_bench_judge_calibrate(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    retry_cfg = RetryConfig(
        max_retries=5,
        base_delay_s=2.0,
        max_delay_s=60.0,
        timeout_s=args.timeout,
    )

    def _make_client() -> Any:
        return create_client(
            args.model,
            retry=retry_cfg,
            mock_responses=args.mock_response,
        )

    try:
        out_path = Path(args.output).resolve() if args.output else None
        if out_path is not None and _is_forbidden_human_scores_path(out_path):
            raise ValueError(
                f"refusing to write calibration report into human scores file {out_path.name!r}"
            )
        report = calibrate_judge_on_v1(
            v1_runs_dir=Path(args.v1_runs_dir),
            v1_baselines_dir=Path(args.v1_baselines_dir),
            client_factory=_make_client,
            thinking_level=args.thinking_level,
            max_tokens=args.max_tokens,
            workers=args.workers,
            calibration_slice=args.slice,
            cache_dir=Path(args.cache_dir) if args.cache_dir else None,
            resume=not bool(args.no_resume),
            anchors_image_path=Path(args.anchors) if args.anchors else None,
            use_default_anchors=not bool(args.no_anchors),
            repo_root=repo_root,
        )
        if out_path is not None:
            _atomic_write_json(out_path, report)
    except (ClientError, OSError, RuntimeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        ho = report["slices"]["held_out"]
        ho_r = report["slices"]["held_out_rendered"]
        dev = report["slices"]["dev"]
        gate = report["acceptance_gate"]
        usd = report["cost"].get("estimated_usd")
        usd_s = f"${usd:.4f}" if isinstance(usd, (int, float)) else "n/a"
        print(
            f"bench-judge-calibrate ({report['judge_provider']}:{report['judge_model']} "
            f"think={report['judge_thinking_level']} slice={report['calibration_slice']}): "
            f"gate_passed={gate['passed']} usd={usd_s}"
        )
        if dev.get("n"):
            dc = dev["composite"]
            print(
                f"  dev (n={dev['n']}): rho={dc['spearman_rho']} "
                f"r={dc['pearson_r']} mae={dc['mae']} bias={dc['mean_bias']:+.3f}"
            )
        if ho.get("n"):
            hc = ho["composite"]
            hrc = ho_r.get("composite") or {}
            rk = ho["ranking"]
            print(
                f"  held_out (n={ho['n']}): rho={hc['spearman_rho']} "
                f"rendered_rho={hrc.get('spearman_rho')} "
                f"r={hc['pearson_r']} mae={hc['mae']} bias={hc['mean_bias']:+.3f} "
                f"overall_strict={rk['overall_strict_match']} "
                f"gen_no_inv={rk['generation_no_inversion']} "
                f"gen_tie={rk['generation_vlm_has_tie']}"
            )
    return 0


def _cmd_bench_validate(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    ver_int = None if args.bench_version is None else int(args.bench_version.lstrip("v"))
    try:
        report = validate_benchmark_suites(
            repo_root,
            suite_dir=Path(args.suite_dir) if args.suite_dir else None,
            version=ver_int,  # type: ignore[arg-type]
            smoke_path=Path(args.smoke) if args.smoke else None,
            tasks_path=Path(args.tasks) if args.tasks else None,
            check_renders=not bool(args.no_renders),
            check_unchanged_starters_fail=not bool(args.skip_starter_fail_check),
            cli_binary=args.cli,
            viewer_binary=args.viewer,
        )
    except (BridgeError, OSError, RuntimeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "errors": [str(exc)]}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        for err in report.errors:
            print(f"[ERROR] {err}", file=sys.stderr)
        for warn in report.warnings:
            print(f"[WARN] {warn}", file=sys.stderr)
        unseen_part = f" gen_unseen={report.gen_unseen_count}" if report.gen_unseen_count else ""
        print(
            f"bench-validate: ok={report.ok} smoke={report.smoke_count} "
            f"full={report.full_count}{unseen_part} errors={len(report.errors)}"
        )
    return 0 if report.ok else 1


def _parse_loss_weights(raw: str) -> LossWeights:
    try:
        return LossWeights.parse(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _cmd_fit(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    manifest_path = (
        Path(args.manifest) if args.manifest else (repo_root / "corpus" / "manifest.json")
    )
    corpus_dir = Path(args.corpus_dir) if args.corpus_dir else manifest_path.resolve().parent
    target_path = Path(args.target)
    out_dir = Path(args.out_dir) if args.out_dir else None

    try:
        manifest = load_manifest(manifest_path)
        bin_cfg = BinarizeConfig(
            mode=args.binarize_mode,
            alpha_threshold=args.alpha_threshold,
            luminance_threshold=args.luminance_threshold,
            invert=args.invert,
            min_speckle_area=args.min_speckle_area,
            max_hole_area=args.max_hole_area,
        )
        cma_cfg = CmaesConfig(
            sigma0=args.sigma0,
            generations=args.generations,
            popsize=args.popsize,
            cma_seed=args.cma_seed,
            workers=args.workers,
            budget=CMAES_BUDGET,
            loss_weights=args.weights,
        )

        client: Any = None
        if args.family is None or args.adapt:
            supports_vision: bool | None = False if args.no_vision else None
            retry_cfg = RetryConfig(
                max_retries=4,
                base_delay_s=2.0,
                max_delay_s=60.0,
                timeout_s=args.timeout,
            )
            client = create_client(
                args.model,
                supports_vision=supports_vision,
                retry=retry_cfg,
                mock_responses=args.mock_response,
            )

        result = fit_image(
            target_image=target_path,
            manifest=manifest,
            corpus_dir=corpus_dir,
            target_label=target_path.stem,
            family_id=args.family,
            client=client,
            top_k=args.top_k,
            adapt=bool(args.adapt),
            adapt_instruction_hint=args.adapt_hint,
            thumbnail_sheets=[Path(p) for p in (args.thumbnail_sheet or ())],
            binarize_config=bin_cfg,
            raw_mask=bool(args.raw_mask),
            optimize_azimuth=bool(args.optimize_azimuth),
            azimuth_deg=args.azimuth,
            elevation_deg=args.elevation,
            cmaes_config=cma_cfg,
            engine_seed_override=args.seed,
            thinking_level=args.thinking_level,
            validate_stochastic=not bool(args.no_validate_stochastic),
            out_dir=out_dir,
            cli_binary=args.cli,
            viewer_binary=args.viewer,
            repo_root=repo_root,
        )
    except (BridgeError, ClientError, KeyError, OSError, RuntimeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.output:
        rp_out = Path(args.output)
        rp_out.parent.mkdir(parents=True, exist_ok=True)
        rp_text = result.winning_fit.best_source.replace("\r\n", "\n").replace("\r", "\n")
        if not rp_text.endswith("\n"):
            rp_text += "\n"
        rp_out.write_text(rp_text, encoding="utf-8", newline="\n")

    if args.json:
        print(json.dumps(result.to_dict(include_source=not bool(args.output)), indent=2))
    else:
        wf = result.winning_fit
        print(
            f"fit ({result.mode}): family={result.selected_family_id} "
            f"loss={wf.initial_breakdown.total:.4f}->{wf.best_loss:.4f} "
            f"iou={wf.initial_breakdown.canonical_iou:.3f}->{wf.best_breakdown.canonical_iou:.3f} "
            f"dt={wf.best_breakdown.dt:.4f} az={wf.best_azimuth_deg:.1f}deg "
            f"evals={wf.total_evals} time={result.elapsed_s:.2f}s"
        )
        if result.multi_seed is not None:
            ms = result.multi_seed
            print(
                f"  multi-seed ({len(ms.seeds)}): "
                f"iou={ms.canonical_iou_mean:.3f}+/-{ms.canonical_iou_std:.3f} "
                f"dt={ms.dt_mean:.4f}+/-{ms.dt_std:.4f}"
            )
        if result.fitted_rp_path:
            print(f"  fitted_rp: {result.fitted_rp_path}")
        if result.comparison_png_path:
            print(f"  comparison: {result.comparison_png_path}")
    return 0


def _cmd_cmaes_eval(args: argparse.Namespace) -> int:
    repo_root = find_repo_root()
    manifest_path = (
        Path(args.manifest) if args.manifest else (repo_root / "corpus" / "manifest.json")
    )
    corpus_dir = Path(args.corpus_dir) if args.corpus_dir else manifest_path.resolve().parent

    if args.out_dir:
        run_dir = Path(args.out_dir)
    else:
        stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        if args.targets_file:
            tag = f"{args.regime}_{sanitize_task_id(Path(args.targets_file).stem)}"
        else:
            eff_split_tag = args.split or "val"
            tag = args.regime if args.regime == "real" else f"{args.regime}_{eff_split_tag}"
        run_dir = repo_root / "ml" / "runs" / f"{stamp}_cmaes_{tag}"

    try:
        targets_file_path = Path(args.targets_file) if args.targets_file else None
        if targets_file_path is not None:
            if args.regime == "real":
                raise ValueError("--targets-file cannot be combined with regime='real'")
            if args.targets_per_family != 1:
                raise ValueError(
                    f"--targets-file requires targets_per_family=1, got {args.targets_per_family}"
                )
            if args.split is not None or args.eval_seed is not None:
                loaded_ts, _ = load_cmaes_targets_file(targets_file_path)
                if args.split is not None and loaded_ts.split != args.split:
                    raise ValueError(
                        f"--split {args.split!r} disagrees with targets file "
                        f"split {loaded_ts.split!r}"
                    )
                if args.eval_seed is not None and loaded_ts.eval_seed != args.eval_seed:
                    raise ValueError(
                        f"--eval-seed {args.eval_seed!r} disagrees with targets file "
                        f"eval_seed {loaded_ts.eval_seed!r}"
                    )
        bin_cfg = BinarizeConfig(
            mode=args.binarize_mode,
            invert=args.invert,
        )
        cma_cfg = CmaesConfig(
            sigma0=args.sigma0,
            generations=args.generations,
            popsize=args.popsize,
            cma_seed=args.cma_seed,
            workers=args.workers,
            budget=CMAES_BUDGET,
            loss_weights=args.weights,
        )

        client: Any = None
        needs_client = args.regime == "C" or (
            args.regime == "real" and (not args.family or bool(args.adapt))
        )
        if needs_client:
            retry_cfg = RetryConfig(
                max_retries=4,
                base_delay_s=2.0,
                max_delay_s=60.0,
                timeout_s=args.timeout,
            )
            client = create_client(
                args.model,
                retry=retry_cfg,
                mock_responses=args.mock_response,
            )

        def _log_item(idx: int, total: int, it: Any) -> None:
            unseen = (
                f" unseen_iou={it.unseen_views.mean_canonical_iou:.3f}"
                if it.unseen_views is not None
                else ""
            )
            err = f" ERROR={it.error}" if it.error else ""
            print(
                f"[{idx}/{total}] {it.item_id} -> {it.selected_family_id} "
                f"loss={it.initial_loss:.4f}->{it.best_loss:.4f} "
                f"iou={it.initial_iou:.3f}->{it.canonical_iou:.3f} "
                f"dt={it.dt:.4f}{unseen}{err} ({it.elapsed_s:.1f}s)",
                file=sys.stderr,
                flush=True,
            )

        report = run_cmaes_eval(
            regime=args.regime,
            run_dir=run_dir,
            manifest_path=manifest_path,
            corpus_dir=corpus_dir,
            split=args.split,
            family_ids=args.family,
            targets_per_family=args.targets_per_family,
            targets_file=targets_file_path,
            real_dir=Path(args.real_dir) if args.real_dir else None,
            client=client,
            top_k=args.top_k,
            adapt=bool(args.adapt),
            thumbnail_sheets=[Path(p) for p in (args.thumbnail_sheet or ())],
            binarize_config=bin_cfg,
            cmaes_config=cma_cfg,
            eval_seed=args.eval_seed,
            eval_unseen_views_flag=not bool(args.no_unseen_views),
            validate_stochastic=not bool(args.no_validate_stochastic),
            thinking_level=args.thinking_level,
            on_item_done=_log_item,
            cli_binary=args.cli,
            viewer_binary=args.viewer,
            repo_root=repo_root,
        )
    except (BridgeError, ClientError, KeyError, OSError, RuntimeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        s = report.summary
        print(
            f"cmaes-eval (regime={s['regime']}, split={s['split']}, "
            f"n={s['succeeded']}/{s['item_count']}): "
            f"loss={s['mean_initial_loss']}->{s['mean_best_loss']} "
            f"iou={s['mean_initial_iou']}->{s['mean_canonical_iou']} "
            f"dt={s['mean_dt']} unseen_iou={s['mean_unseen_3d_iou']} "
            f"wall={report.elapsed_s:.2f}s"
        )
        print(f"  run_dir: {report.run_dir}")
        if report.gallery_html:
            print(f"  gallery: {report.gallery_html}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rp-ai",
        description="RubberPlant AI bridge, evaluation, and optimization utilities.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_aot = sub.add_parser(
        "build-aot",
        help="Publish Native AOT binaries to out/aot and out/aot-viewer.",
    )
    p_aot.add_argument(
        "--target",
        choices=("all", "cli", "viewer"),
        default="all",
        help="Which binary to publish (default: all).",
    )
    p_aot.add_argument(
        "--rid",
        default=None,
        help="RuntimeIdentifier override (e.g. win-x64, linux-x64).",
    )
    p_aot.set_defaults(func=_cmd_build_aot)

    p_check = sub.add_parser(
        "bridge-check",
        help="Resolve CLI/Viewer binaries and run a live batch --json smoke check.",
    )
    p_check.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_check.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_check.add_argument(
        "--skip-viewer",
        action="store_true",
        help="Only verify the CLI worker bridge.",
    )
    p_check.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")
    p_check.set_defaults(func=_cmd_bridge_check)

    p_edit = sub.add_parser(
        "edit",
        help="Edit an existing `.rp` file using the bounded 3-call agent loop.",
    )
    p_edit.add_argument("input", help="Path to the starter `.rp` file.")
    p_edit.add_argument("instruction", help="Natural-language edit instruction.")
    _add_agent_common_args(p_edit)
    p_edit.set_defaults(func=_cmd_edit)

    p_gen = sub.add_parser(
        "generate",
        help="Generate a `.rp` file from scratch using the bounded 3-call agent loop.",
    )
    p_gen.add_argument("instruction", help="Natural-language plant generation instruction.")
    _add_agent_common_args(p_gen)
    p_gen.set_defaults(func=_cmd_generate)

    p_cv = sub.add_parser(
        "corpus-validate",
        help="Validate corpus manifest, `.rp` `let` sync, defaults, and parameter-box probes.",
    )
    p_cv.add_argument(
        "--manifest",
        default=None,
        help="Path to corpus manifest or fragment JSON (default: corpus/manifest.json).",
    )
    p_cv.add_argument(
        "--corpus-dir",
        default=None,
        help="Base corpus directory containing `archetypes/` (default: manifest dir or corpus/).",
    )
    p_cv.add_argument(
        "--split-lock",
        default=None,
        help="Optional split lockfile path (default: <corpus_dir>/splits.v<N>.lock.json).",
    )
    p_cv.add_argument(
        "--fragment",
        action="store_true",
        help="Validate a category fragment without requiring all categories or 1:1 disk sweep.",
    )
    p_cv.add_argument(
        "--allow-partial",
        action="store_true",
        help="With --fragment, allow < 4/1/1 families while still enforcing upper bounds.",
    )
    p_cv.add_argument(
        "--category",
        choices=CATEGORIES,
        default=None,
        help="Filter validation to a single category slug.",
    )
    p_cv.add_argument(
        "--family",
        action="append",
        default=None,
        help="Filter validation to one or more specific family_id(s).",
    )
    p_cv.add_argument(
        "--latin-samples",
        type=int,
        default=5,
        help="Number of deterministic Latin-hypercube probes per family (default: 5).",
    )
    p_cv.add_argument(
        "--workers",
        type=int,
        default=None,
        help="CliWorkerPool size (default: min(cpu_count // 2 or 2, 8)).",
    )
    p_cv.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_cv.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")
    p_cv.set_defaults(func=_cmd_corpus_validate)

    p_cr = sub.add_parser(
        "corpus-render",
        help="Render 2x2 contact sheets and overview grids via ViewerWorkerPool.",
    )
    p_cr.add_argument(
        "--manifest",
        default=None,
        help="Path to corpus manifest or fragment JSON (default: corpus/manifest.json).",
    )
    p_cr.add_argument(
        "--corpus-dir",
        default=None,
        help="Base corpus directory containing `archetypes/` (default: manifest dir or corpus/).",
    )
    p_cr.add_argument(
        "--fragment",
        action="store_true",
        help="Resolve archetypes relative to `<repo>/corpus` when --corpus-dir is omitted.",
    )
    p_cr.add_argument(
        "--category",
        choices=CATEGORIES,
        default=None,
        help="Filter rendering to a single category slug.",
    )
    p_cr.add_argument(
        "--family",
        action="append",
        default=None,
        help="Filter rendering to one or more specific family_id(s).",
    )
    p_cr.add_argument(
        "--out-dir",
        default=None,
        help="Output directory for PNG contact sheets and HTML gallery.",
    )
    p_cr.add_argument("--size", type=int, default=512, help="Contact-sheet square size (px).")
    p_cr.add_argument(
        "--workers",
        type=int,
        default=4,
        help="ViewerWorkerPool size in 1..8 (default: 4).",
    )
    p_cr.add_argument(
        "--no-montage",
        action="store_true",
        help="Skip category/overview montage generation and HTML gallery.",
    )
    p_cr.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_cr.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")
    p_cr.set_defaults(func=_cmd_corpus_render)

    p_cm = sub.add_parser(
        "corpus-merge",
        help="Merge category manifest fragments into corpus/manifest.json.",
    )
    p_cm.add_argument("fragments", nargs="+", help="Paths to category fragment JSON files.")
    p_cm.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output manifest path (default: corpus/manifest.json).",
    )
    p_cm.add_argument(
        "--check-similarity",
        action="store_true",
        help="Run structural rule-similarity check across families and prompt exemplars.",
    )
    p_cm.add_argument(
        "--warn-threshold",
        type=float,
        default=0.72,
        help="Similarity warning threshold (default: 0.72).",
    )
    p_cm.set_defaults(func=_cmd_corpus_merge)

    p_scv = sub.add_parser(
        "synth-corpus-validate",
        help="Validate synth_corpus/ species_plan, manifest, .rp quality, and anti-leakage.",
    )
    p_scv.add_argument(
        "--manifest",
        default=None,
        help="Path to synth_corpus manifest/fragment JSON (default: synth_corpus/manifest.json).",
    )
    p_scv.add_argument(
        "--plan",
        default=None,
        help="Path to species_plan.json (default: <synth_dir>/species_plan.json).",
    )
    p_scv.add_argument(
        "--synth-dir",
        default=None,
        help="Base synth_corpus directory containing `archetypes/`.",
    )
    p_scv.add_argument(
        "--fragment",
        action="store_true",
        help="Validate a batch/category fragment without requiring a full 1:1 disk sweep.",
    )
    p_scv.add_argument(
        "--category",
        choices=CATEGORIES,
        default=None,
        help="Filter validation to one category slug.",
    )
    p_scv.add_argument(
        "--batch", default=None, help="Filter validation to one batch (e.g. batch_1)."
    )
    p_scv.add_argument(
        "--species",
        action="append",
        default=None,
        help="Filter validation to specific species_id(s) (repeatable).",
    )
    p_scv.add_argument(
        "--latin-samples",
        type=int,
        default=5,
        help="Deterministic Latin-hypercube probes per species (default: 5).",
    )
    p_scv.add_argument("--workers", type=int, default=None, help="CliWorkerPool size.")
    p_scv.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_scv.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")
    p_scv.set_defaults(func=_cmd_synth_corpus_validate)

    p_scm = sub.add_parser(
        "synth-corpus-merge",
        help="Merge synth_corpus batch fragments into synth_corpus/manifest.json.",
    )
    p_scm.add_argument("fragments", nargs="+", help="Paths to synth_corpus fragment JSON files.")
    p_scm.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output manifest path (default: synth_corpus/manifest.json).",
    )
    p_scm.add_argument(
        "--append-to",
        default=None,
        help="Optional existing manifest JSON to preserve and append new fragments into.",
    )
    p_scm.add_argument(
        "--replace",
        action="store_true",
        help="Allow later fragments to overwrite duplicate species_ids.",
    )
    p_scm.set_defaults(func=_cmd_synth_corpus_merge)

    p_scr = sub.add_parser(
        "synth-corpus-render",
        help="Render 2x2 contact sheets, montages, and HTML gallery for synth_corpus/.",
    )
    p_scr.add_argument(
        "--manifest",
        default=None,
        help="Path to synth_corpus manifest/fragment JSON (default: synth_corpus/manifest.json).",
    )
    p_scr.add_argument(
        "--synth-dir",
        default=None,
        help="Base synth_corpus directory containing `archetypes/`.",
    )
    p_scr.add_argument(
        "--fragment",
        action="store_true",
        help="Resolve archetypes relative to `<repo>/synth_corpus` when --synth-dir is omitted.",
    )
    p_scr.add_argument(
        "--category",
        choices=CATEGORIES,
        default=None,
        help="Filter rendering to one category slug.",
    )
    p_scr.add_argument(
        "--batch", default=None, help="Filter rendering to one batch (e.g. batch_1)."
    )
    p_scr.add_argument(
        "--species",
        action="append",
        default=None,
        help="Filter rendering to specific species_id(s) (repeatable).",
    )
    p_scr.add_argument(
        "--out-dir", default=None, help="Output directory for PNGs and HTML gallery."
    )
    p_scr.add_argument("--size", type=int, default=512, help="Contact-sheet square size (px).")
    p_scr.add_argument("--workers", type=int, default=4, help="ViewerWorkerPool size 1..8 (4).")
    p_scr.add_argument("--no-montage", action="store_true", help="Skip montages and HTML gallery.")
    p_scr.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_scr.add_argument("--json", action="store_true", help="Print machine-readable JSON summary.")
    p_scr.set_defaults(func=_cmd_synth_corpus_render)

    p_sb = sub.add_parser(
        "synth-build",
        help="Build leakage-proof Prompt Pack v2 SFT + GRPO synthetic datasets (BP.5 §5.2).",
    )
    p_sb.add_argument(
        "--out-dir",
        default=None,
        help="Output dataset directory (default: ml/runs/synth_datasets/synth_v1).",
    )
    p_sb.add_argument("--seed", type=int, default=42, help="Master deterministic seed (42).")
    p_sb.add_argument(
        "--target-sft",
        type=int,
        default=None,
        help="Target SFT train record count (default: 6000; 40 with --smoke).",
    )
    p_sb.add_argument(
        "--target-grpo",
        type=int,
        default=None,
        help="Target GRPO single-turn record count (default: 1000; 12 with --smoke).",
    )
    p_sb.add_argument(
        "--smoke",
        action="store_true",
        help="Small smoke-build preset (40 SFT + 12 GRPO unless explicitly overridden).",
    )
    p_sb.add_argument(
        "--ablation-45-only",
        action="store_true",
        help="Build SFT v1a using ONLY the 45 locked corpus_train families.",
    )
    p_sb.add_argument("--workers", type=int, default=None, help="CliWorkerPool size (1..8).")
    p_sb.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_sb.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_sb.add_argument(
        "--no-render",
        action="store_true",
        help="Skip viewer contact-sheet rendering (text-only fast build / testing).",
    )
    p_sb.add_argument(
        "--captions-json",
        default=None,
        help="Optional JSON file overriding instructions/rationales by caption key.",
    )
    p_sb.add_argument(
        "--extra-repair-traces",
        default=None,
        help="Optional JSONL of real train-only failed->fixed repair traces to ingest.",
    )
    p_sb.add_argument(
        "--thinking",
        action="store_true",
        help="Emit BP.6 grounded `<think>...</think>` scratchpads on trained assistant turns.",
    )
    p_sb.add_argument("--json", action="store_true", help="Print machine-readable JSON manifest.")
    p_sb.set_defaults(func=_cmd_synth_build)

    p_sv = sub.add_parser(
        "synth-validate",
        help="Run strict two-level leakage & integrity gate on a compiled synthetic dataset.",
    )
    p_sv.add_argument(
        "dataset_dir",
        help="Dataset directory containing train.jsonl / sft_dev.jsonl / grpo_train.jsonl.",
    )
    p_sv.add_argument(
        "--repo-root",
        default=None,
        help="Optional repository root override (default: auto-detected).",
    )
    p_sv.add_argument(
        "--expect-thinking",
        choices=("auto", "true", "false"),
        default="auto",
        help="Require or auto-detect BP.6 thinking-mode contract (default: auto).",
    )
    p_sv.add_argument("--json", action="store_true", help="Print machine-readable JSON report.")
    p_sv.set_defaults(func=_cmd_synth_validate)

    p_b = sub.add_parser(
        "bench",
        help="Run a benchmark suite (smoke, full, or gen_unseen) and write manifest/summary.",
    )
    p_b.add_argument(
        "--suite",
        default="smoke",
        help="Suite: 'smoke', 'full', 'gen_unseen', or path to suite JSON (default: smoke).",
    )
    p_b.add_argument(
        "--bench-version",
        choices=("v1", "v2"),
        default="v2",
        help="Benchmark directory version for --suite smoke|full|gen_unseen (default: v2).",
    )
    p_b.add_argument(
        "--prompt-pack",
        choices=("v1", "v2"),
        default=None,
        help="Prompt pack override (default: matches suite version).",
    )
    p_b.add_argument(
        "--model",
        default="gemini:gemini-4-neon",
        help="Model spec `<provider>:<model>[@base_url]`.",
    )
    p_b.add_argument(
        "--out-dir",
        default=None,
        help="Output run directory (default: benchmarks/<ver>/runs/<timestamp>_<suite>_<model>).",
    )
    p_b.add_argument(
        "--category",
        choices=("param_edit", "struct_edit", "generation"),
        default=None,
        help="Filter tasks to one category.",
    )
    p_b.add_argument(
        "--task",
        action="append",
        default=None,
        help="Filter to specific task_id(s) (repeatable).",
    )
    p_b.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Number of exclusive (CliWorker, ViewerWorker) slots in 1..4 (default: 2).",
    )
    p_b.add_argument("--seed", type=int, default=0, help="Default engine seed (default: 0).")
    p_b.add_argument(
        "--model-seed",
        type=_parse_non_negative_int,
        default=None,
        help="Optional non-negative LLM sampling seed.",
    )
    p_b.add_argument(
        "--temperature",
        type=_parse_non_negative_temp,
        default=0.2,
        help="Sampling temperature.",
    )
    p_b.add_argument("--max-tokens", type=int, default=4096, help="Max output tokens.")
    p_b.add_argument("--thinking-level", default=None, help="Optional thinking level.")
    p_b.add_argument(
        "--draft-candidates",
        type=_parse_draft_candidates,
        default=1,
        help=(
            f"Turn-1 early-exit best-of-K draft candidates in 1..{MAX_DRAFT_CANDIDATES} "
            "(default: 1)."
        ),
    )
    p_b.add_argument(
        "--draft-retry-temperature",
        type=_parse_non_negative_temp,
        default=None,
        help=(
            "Optional sampling temperature for Turn-1 retry candidates 2..K "
            "(default: max(temperature, 0.6))."
        ),
    )
    p_b.add_argument("--no-vision", action="store_true", help="Disable image attachments.")
    p_b.add_argument("--no-gallery", action="store_true", help="Skip generating gallery.html.")
    p_b.add_argument(
        "--resume",
        action="store_true",
        help="Resume an interrupted --out-dir run, skipping tasks already in results.jsonl.",
    )
    p_b.add_argument(
        "--timeout",
        type=_parse_positive_timeout,
        default=180.0,
        help="Per-request HTTP timeout in seconds (default: 180.0).",
    )
    p_b.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_b.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_b.add_argument(
        "--max-modules",
        type=_parse_budget_limit,
        default=200_000,
        help="Engine --max-modules limit (default: 200000).",
    )
    p_b.add_argument(
        "--max-primitives",
        type=_parse_budget_limit,
        default=100_000,
        help="Engine --max-primitives limit (default: 100000).",
    )
    p_b.add_argument(
        "--mock-response",
        action="append",
        default=None,
        help="Scripted response for `mock:` provider testing (repeatable).",
    )
    p_b.add_argument("--json", action="store_true", help="Print machine-readable summary JSON.")
    p_b.set_defaults(func=_cmd_bench)

    p_bg = sub.add_parser(
        "bench-gallery",
        help="Generate standalone HTML visual grading gallery for a benchmark run directory.",
    )
    p_bg.add_argument("run_dir", help="Benchmark run directory containing results.jsonl.")
    p_bg.add_argument("-o", "--output", default=None, help="Optional output HTML path.")
    p_bg.add_argument(
        "--embed-images",
        action="store_true",
        help="Embed contact-sheet PNGs as base64 data URIs inside the HTML file.",
    )
    p_bg.add_argument(
        "--show-vlm-judge",
        action="store_true",
        help="Show read-only vlm_judge_scores.json on cards (hidden by default for blind grading).",
    )
    p_bg.set_defaults(func=_cmd_bench_gallery)

    p_bj = sub.add_parser(
        "bench-judge",
        help="Score a benchmark run's contact sheets with a calibrated VLM visual judge.",
    )
    p_bj.add_argument("run_dir", help="Benchmark run directory containing results.jsonl.")
    p_bj.add_argument(
        "--model",
        required=True,
        help="Vision-capable judge model spec `<provider>:<model>[@base_url]`.",
    )
    p_bj.add_argument(
        "--thinking-level",
        default=None,
        help="Optional provider thinking level (e.g., low, medium).",
    )
    p_bj.add_argument(
        "--max-tokens",
        type=int,
        default=4096,
        help="Max output tokens per judge call (default: 4096).",
    )
    p_bj.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Per-request HTTP timeout in seconds (default: 180).",
    )
    p_bj.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Number of parallel judge workers (default: 4).",
    )
    p_bj.add_argument(
        "--resume",
        action="store_true",
        help="Resume an existing vlm_judge_scores.json without re-judging completed tasks.",
    )
    p_bj.add_argument(
        "--task",
        action="append",
        default=None,
        help="Judge only specific task ID(s) (repeatable).",
    )
    p_bj.add_argument(
        "-o",
        "--output",
        default=None,
        help="Optional output JSON path (default: <run_dir>/vlm_judge_scores.json).",
    )
    p_bj.add_argument(
        "--anchors",
        default=None,
        help="Optional explicit visual calibration anchor PNG path.",
    )
    p_bj.add_argument(
        "--no-anchors",
        action="store_true",
        help="Disable default benchmarks/v2/judge/anchors_v1_dev.png attachment (zero-shot).",
    )
    p_bj.add_argument(
        "--mock-response",
        action="append",
        default=None,
        help="Scripted response for `mock:` provider testing (repeatable).",
    )
    p_bj.add_argument("--json", action="store_true", help="Print full JSON report.")
    p_bj.set_defaults(func=_cmd_bench_judge)

    p_bjc = sub.add_parser(
        "bench-judge-calibrate",
        help="Calibrate a candidate VLM visual judge against the 180 v1 human grades.",
    )
    p_bjc.add_argument(
        "--v1-runs-dir",
        default="benchmarks/v1/runs",
        help="Directory containing local v1 benchmark run folders (default: benchmarks/v1/runs).",
    )
    p_bjc.add_argument(
        "--v1-baselines-dir",
        default="benchmarks/v1/baselines",
        help="Directory containing v1 *.human_scores.json files (default: benchmarks/v1/baselines)",
    )
    p_bjc.add_argument(
        "--model",
        required=True,
        help="Vision-capable judge model spec `<provider>:<model>[@base_url]`.",
    )
    p_bjc.add_argument(
        "--thinking-level",
        default=None,
        help="Optional provider thinking level (e.g., low, medium).",
    )
    p_bjc.add_argument(
        "--max-tokens",
        type=int,
        default=4096,
        help="Max output tokens per judge call (default: 4096).",
    )
    p_bjc.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Per-request HTTP timeout in seconds (default: 180).",
    )
    p_bjc.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Number of parallel judge workers (default: 4).",
    )
    p_bjc.add_argument(
        "--slice",
        choices=("dev", "held_out", "all"),
        default="all",
        help="Calibration slice to judge (default: all = 24 dev + 156 held_out).",
    )
    p_bjc.add_argument(
        "--cache-dir",
        default=None,
        help="Optional cache directory for resumable per-model judge outputs.",
    )
    p_bjc.add_argument(
        "--anchors",
        default=None,
        help="Optional explicit visual calibration anchor PNG path.",
    )
    p_bjc.add_argument(
        "--no-anchors",
        action="store_true",
        help="Disable default benchmarks/v2/judge/anchors_v1_dev.png attachment (zero-shot).",
    )
    p_bjc.add_argument(
        "--no-resume",
        action="store_true",
        help="Ignore cached per-model judge outputs and re-score from scratch.",
    )
    p_bjc.add_argument(
        "-o",
        "--output",
        default=None,
        help="Optional output path to write calibration JSON report.",
    )
    p_bjc.add_argument(
        "--mock-response",
        action="append",
        default=None,
        help="Scripted response for `mock:` provider testing (repeatable).",
    )
    p_bjc.add_argument("--json", action="store_true", help="Print full calibration JSON report.")
    p_bjc.set_defaults(func=_cmd_bench_judge_calibrate)

    p_bv = sub.add_parser(
        "bench-validate",
        help="Validate smoke.json + tasks.json zero-leakage and starter integrity.",
    )
    p_bv.add_argument(
        "--suite-dir",
        default=None,
        help="Optional directory containing smoke.json, tasks.json, and starters.lock.json.",
    )
    p_bv.add_argument(
        "--bench-version",
        choices=("v1", "v2"),
        default=None,
        help="Benchmark version to validate (default: v2 when present, else v1).",
    )
    p_bv.add_argument("--smoke", default=None, help="Optional path to smoke.json.")
    p_bv.add_argument("--tasks", default=None, help="Optional path to tasks.json.")
    p_bv.add_argument(
        "--no-renders",
        action="store_true",
        help="Skip viewer render checks (CLI check/stats only).",
    )
    p_bv.add_argument(
        "--skip-starter-fail-check",
        action="store_true",
        help="Skip verifying that unchanged starters fail edit task assertions.",
    )
    p_bv.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_bv.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_bv.add_argument("--json", action="store_true", help="Print machine-readable JSON report.")
    p_bv.set_defaults(func=_cmd_bench_validate)

    p_fit = sub.add_parser(
        "fit",
        help="Fit a target plant image or silhouette via VLM selector + parallel pycma CMA-ES.",
    )
    p_fit.add_argument("target", help="Path to target plant image or silhouette PNG.")
    p_fit.add_argument(
        "--family",
        default=None,
        help="Oracle corpus family_id (omit to use Stage 1 VLM catalog selection).",
    )
    p_fit.add_argument(
        "--model",
        default="gemini:gemini-4-neon",
        help="VLM spec `<provider>:<model>[@base_url]` (default: gemini:gemini-4-neon).",
    )
    p_fit.add_argument(
        "--top-k",
        type=int,
        default=1,
        help="Number of top VLM candidate families to fit (default: 1; e.g. 1 or 3).",
    )
    p_fit.add_argument(
        "--adapt",
        action="store_true",
        help="Enable Stage 2 out-of-catalog adaptation via the 4A agent loop before CMA-ES.",
    )
    p_fit.add_argument("--adapt-hint", default=None, help="Optional text hint for Stage 2 adapt.")
    p_fit.add_argument(
        "--thumbnail-sheet",
        action="append",
        default=None,
        help="Optional catalog thumbnail PNG path attached to VLM selection (repeatable).",
    )
    p_fit.add_argument("--manifest", default=None, help="Path to corpus/manifest.json.")
    p_fit.add_argument("--corpus-dir", default=None, help="Base corpus directory.")
    p_fit.add_argument(
        "--binarize-mode",
        choices=("auto", "alpha", "otsu", "threshold"),
        default="auto",
        help="Binarization mode for input image (default: auto).",
    )
    p_fit.add_argument(
        "--raw-mask",
        action="store_true",
        help="Skip binarizer and decode input PNG directly as a `{0, 255}` silhouette.",
    )
    p_fit.add_argument(
        "--invert",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Force or disable foreground inversion during binarization.",
    )
    p_fit.add_argument("--alpha-threshold", type=int, default=128, help="Alpha threshold (0..255).")
    p_fit.add_argument(
        "--luminance-threshold",
        type=int,
        default=128,
        help="Fixed luminance threshold for --binarize-mode threshold (0..255).",
    )
    p_fit.add_argument("--min-speckle-area", type=int, default=8, help="Speckle removal area (px).")
    p_fit.add_argument(
        "--max-hole-area",
        type=int,
        default=16,
        help="Max interior pinhole area to fill (0=off, -1=all holes; default: 16).",
    )
    p_fit.add_argument(
        "--optimize-azimuth",
        action="store_true",
        help="Jointly optimize periodic camera azimuth alongside `let` parameters.",
    )
    p_fit.add_argument("--azimuth", type=float, default=None, help="Initial/fixed azimuth (deg).")
    p_fit.add_argument("--elevation", type=float, default=None, help="Fixed elevation (deg).")
    p_fit.add_argument(
        "--generations", type=int, default=50, help="CMA-ES generations (default: 50)."
    )
    p_fit.add_argument("--popsize", type=int, default=None, help="Optional CMA-ES population size.")
    p_fit.add_argument("--sigma0", type=float, default=0.22, help="Initial CMA-ES sigma0 (0.22).")
    p_fit.add_argument("--cma-seed", type=int, default=42, help="Pinned pycma RNG seed (42).")
    p_fit.add_argument(
        "--seed", type=int, default=None, help="Optional RubberPlant --seed override."
    )
    p_fit.add_argument(
        "--weights",
        type=_parse_loss_weights,
        default=LossWeights(),
        help="Composite loss weights `iou,dt,prop` (default: 0.50,0.35,0.15).",
    )
    p_fit.add_argument("--workers", type=int, default=4, help="ViewerWorkerPool size 1..8 (4).")
    p_fit.add_argument(
        "--no-validate-stochastic",
        action="store_true",
        help="Skip 5-seed validation for stochastic families.",
    )
    p_fit.add_argument("--out-dir", default=None, help="Directory for fitted.rp & comparison.png.")
    p_fit.add_argument("-o", "--output", default=None, help="Optional explicit output `.rp` path.")
    p_fit.add_argument("--thinking-level", default=None, help="Optional VLM thinking level.")
    p_fit.add_argument(
        "--timeout",
        type=_parse_positive_timeout,
        default=180.0,
        help="Per-request HTTP timeout in seconds (default: 180.0).",
    )
    p_fit.add_argument("--no-vision", action="store_true", help="Disable VLM image attachments.")
    p_fit.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_fit.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_fit.add_argument(
        "--mock-response",
        action="append",
        default=None,
        help="Scripted response for `mock:` provider testing (repeatable).",
    )
    p_fit.add_argument("--json", action="store_true", help="Print machine-readable JSON result.")
    p_fit.set_defaults(func=_cmd_fit)

    p_ce = sub.add_parser(
        "cmaes-eval",
        help="Evaluate hybrid VLM + CMA-ES fitter on val/test synthetic regimes or real images.",
    )
    p_ce.add_argument(
        "--regime",
        choices=("A", "B", "C", "real"),
        default="A",
        help="Evaluation regime: A (oracle front), B (oracle unknown az), C (VLM+CMA-ES), real.",
    )
    p_ce.add_argument(
        "--split",
        choices=("val", "test"),
        default=None,
        help="Corpus split for regimes A/B/C (default: val; inferred from --targets-file).",
    )
    p_ce.add_argument(
        "--targets-file",
        default=None,
        help="Path to frozen CMA-ES target manifest JSON (benchmarks/v2/cmaes/targets.*.json).",
    )
    p_ce.add_argument(
        "--family",
        action="append",
        default=None,
        help="Filter to specific family_id(s) (repeatable).",
    )
    p_ce.add_argument(
        "--targets-per-family",
        type=int,
        default=1,
        help="Synthetic ground-truth targets per family (default: 1).",
    )
    p_ce.add_argument(
        "--real-dir",
        default=None,
        help="Directory of real plant images for --regime real.",
    )
    p_ce.add_argument(
        "--model",
        default="gemini:gemini-4-neon",
        help="VLM spec for --regime C or real (default: gemini:gemini-4-neon).",
    )
    p_ce.add_argument("--top-k", type=int, default=3, help="Top-K VLM candidates (default: 3).")
    p_ce.add_argument(
        "--adapt",
        action="store_true",
        help="Enable Stage 2 adapt mode during --regime real.",
    )
    p_ce.add_argument(
        "--thumbnail-sheet",
        action="append",
        default=None,
        help="Optional catalog thumbnail PNG path attached to VLM selection (repeatable).",
    )
    p_ce.add_argument("--manifest", default=None, help="Path to corpus/manifest.json.")
    p_ce.add_argument("--corpus-dir", default=None, help="Base corpus directory.")
    p_ce.add_argument(
        "--binarize-mode",
        choices=("auto", "alpha", "otsu", "threshold"),
        default="auto",
        help="Binarization mode for --regime real (default: auto).",
    )
    p_ce.add_argument(
        "--invert",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Force or disable foreground inversion for --regime real.",
    )
    p_ce.add_argument("--generations", type=int, default=50, help="CMA-ES generations (50).")
    p_ce.add_argument("--popsize", type=int, default=None, help="Optional CMA-ES population size.")
    p_ce.add_argument("--sigma0", type=float, default=0.22, help="Initial CMA-ES sigma0 (0.22).")
    p_ce.add_argument("--cma-seed", type=int, default=42, help="Pinned pycma RNG seed (42).")
    p_ce.add_argument(
        "--eval-seed",
        type=int,
        default=None,
        help="Synthetic target RNG seed (default: 1337; inferred from --targets-file).",
    )
    p_ce.add_argument(
        "--weights",
        type=_parse_loss_weights,
        default=LossWeights(),
        help="Composite loss weights `iou,dt,prop` (default: 0.50,0.35,0.15).",
    )
    p_ce.add_argument("--workers", type=int, default=4, help="ViewerWorkerPool size 1..8 (4).")
    p_ce.add_argument("--out-dir", default=None, help="Output directory for eval artifacts.")
    p_ce.add_argument(
        "--no-unseen-views",
        action="store_true",
        help="Skip held-out unseen-view 3D evaluation.",
    )
    p_ce.add_argument(
        "--no-validate-stochastic",
        action="store_true",
        help="Skip 5-seed validation for stochastic families.",
    )
    p_ce.add_argument("--thinking-level", default=None, help="Optional VLM thinking level.")
    p_ce.add_argument(
        "--timeout",
        type=_parse_positive_timeout,
        default=180.0,
        help="Per-request HTTP timeout in seconds (default: 180.0).",
    )
    p_ce.add_argument("--cli", default=None, help="Explicit rubberplant CLI binary path.")
    p_ce.add_argument("--viewer", default=None, help="Explicit rubberplant-viewer binary path.")
    p_ce.add_argument(
        "--mock-response",
        action="append",
        default=None,
        help="Scripted response for `mock:` provider testing (repeatable).",
    )
    p_ce.add_argument("--json", action="store_true", help="Print machine-readable summary JSON.")
    p_ce.set_defaults(func=_cmd_cmaes_eval)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
