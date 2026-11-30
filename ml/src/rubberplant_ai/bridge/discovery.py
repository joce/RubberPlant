"""Binary resolution for rubberplant and rubberplant-viewer."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .errors import BinaryNotFoundError

BinarySource = Literal["explicit", "env", "aot", "managed"]


@dataclass(frozen=True, slots=True)
class BinarySpec:
    """Resolved executable command prefix for launching a worker."""

    argv: tuple[str, ...]
    source: BinarySource


def find_repo_root(start: Path | None = None) -> Path:
    """Locate the RubberPlant repository root directory."""

    def _is_repo_root(path: Path) -> bool:
        return (path / "RubberPlant.slnx").is_file() or (
            (path / "src" / "RubberPlant.Cli").is_dir()
            and (path / "src" / "RubberPlant.Viewer").is_dir()
        )

    candidates: list[Path] = []
    if start is not None:
        candidates.append(start.resolve())
    else:
        candidates.append(Path.cwd().resolve())
        candidates.append(Path(__file__).resolve())

    for origin in candidates:
        current = origin if origin.is_dir() else origin.parent
        for folder in (current, *current.parents):
            if _is_repo_root(folder):
                return folder

    raise BinaryNotFoundError(
        "could not locate RubberPlant repository root (missing RubberPlant.slnx / src/)"
    )


def _dotnet_exe_name() -> str:
    return "dotnet.exe" if sys.platform == "win32" else "dotnet"


def find_dotnet(*, for_sdk: bool = False, repo_root: Path | None = None) -> str:
    """Resolve a dotnet executable path, preferring an SDK-compatible one when requested."""
    exe_name = _dotnet_exe_name()
    candidates: list[str] = []

    dotnet_root = os.environ.get("DOTNET_ROOT", "").strip()
    if dotnet_root:
        root_exe = Path(dotnet_root) / exe_name
        if root_exe.is_file():
            candidates.append(str(root_exe))

    which_dotnet = shutil.which("dotnet")
    if which_dotnet:
        candidates.append(which_dotnet)

    home_dotnet = Path.home() / ".dotnet" / exe_name
    if home_dotnet.is_file():
        candidates.append(str(home_dotnet))

    deduped: list[str] = []
    seen: set[str] = set()
    for c in candidates:
        norm = os.path.normcase(os.path.abspath(c))
        if norm not in seen:
            seen.add(norm)
            deduped.append(c)

    if not deduped:
        raise BinaryNotFoundError("could not find 'dotnet' executable on PATH or in ~/.dotnet")

    if not for_sdk:
        return deduped[0]

    cwd = str(repo_root) if repo_root is not None else None
    for candidate in deduped:
        try:
            proc = subprocess.run(
                [candidate, "--version"],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            if proc.returncode == 0:
                return candidate
        except OSError:
            continue

    return deduped[0]


def _spec_from_override(
    value: str | Path | Sequence[str],
    *,
    source: BinarySource,
    label: str,
) -> BinarySpec:
    if not isinstance(value, (str, Path)):
        argv = tuple(str(part) for part in value)
        if not argv or not argv[0].strip():
            raise BinaryNotFoundError(f"{label} command sequence must be non-empty")
        return BinarySpec(argv=argv, source=source)

    raw = str(value).strip()
    if not raw:
        raise BinaryNotFoundError(f"{label} path must be non-empty")

    path = Path(raw)
    if not path.is_file():
        resolved = shutil.which(raw)
        if resolved is None:
            raise BinaryNotFoundError(f"{label} binary does not exist: {raw}")
        path = Path(resolved)

    if path.suffix.lower() == ".dll":
        return BinarySpec(argv=(find_dotnet(), str(path)), source=source)
    return BinarySpec(argv=(str(path),), source=source)


def _resolve_binary(
    *,
    name: str,
    env_var: str,
    aot_rel_path: str,
    managed_rel_path: str,
    explicit: str | Path | Sequence[str] | None,
    repo_root: Path | None,
    env: Mapping[str, str] | None,
) -> BinarySpec:
    if explicit is not None:
        return _spec_from_override(explicit, source="explicit", label=f"explicit {name}")

    env_map = os.environ if env is None else env
    env_override = env_map.get(env_var, "").strip()
    if env_override:
        return _spec_from_override(env_override, source="env", label=env_var)

    root = find_repo_root() if repo_root is None else Path(repo_root)
    checked: list[Path] = []

    aot_path = root / aot_rel_path
    checked.append(aot_path)
    if aot_path.is_file():
        return BinarySpec(argv=(str(aot_path),), source="aot")

    managed_path = root / managed_rel_path
    checked.append(managed_path)
    if managed_path.is_file():
        return BinarySpec(argv=(find_dotnet(), str(managed_path)), source="managed")

    checked_str = ", ".join(str(p) for p in checked)
    raise BinaryNotFoundError(
        f"could not locate {name} binary; checked {checked_str} "
        f"(set {env_var} or run `uv run --project ml rp-ai build-aot`)"
    )


def resolve_cli_binary(
    explicit: str | Path | Sequence[str] | None = None,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> BinarySpec:
    """Resolve the `rubberplant` CLI binary (explicit -> env -> Native AOT -> Release managed)."""
    exe = "rubberplant.exe" if sys.platform == "win32" else "rubberplant"
    return _resolve_binary(
        name="rubberplant",
        env_var="RUBBERPLANT_CLI",
        aot_rel_path=f"out/aot/{exe}",
        managed_rel_path="src/RubberPlant.Cli/bin/Release/net10.0/rubberplant.dll",
        explicit=explicit,
        repo_root=repo_root,
        env=env,
    )


def resolve_viewer_binary(
    explicit: str | Path | Sequence[str] | None = None,
    *,
    repo_root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> BinarySpec:
    """Resolve `rubberplant-viewer` (explicit -> env -> Native AOT -> Release managed)."""
    exe = "rubberplant-viewer.exe" if sys.platform == "win32" else "rubberplant-viewer"
    return _resolve_binary(
        name="rubberplant-viewer",
        env_var="RUBBERPLANT_VIEWER",
        aot_rel_path=f"out/aot-viewer/{exe}",
        managed_rel_path="src/RubberPlant.Viewer/bin/Release/net10.0/rubberplant-viewer.dll",
        explicit=explicit,
        repo_root=repo_root,
        env=env,
    )
