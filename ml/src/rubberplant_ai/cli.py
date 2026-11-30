"""Minimal CLI entrypoint (`uv run --project ml rp-ai ...`)."""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .bridge import (
    CliWorker,
    ViewerWorker,
    find_dotnet,
    find_repo_root,
    resolve_cli_binary,
    resolve_viewer_binary,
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

        budget_resp = cli.stats(
            source="settings { derivations = 40; }\naxiom: F;\nF -> F F;\n"
        )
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

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
