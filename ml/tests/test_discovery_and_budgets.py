"""Unit tests for binary resolution precedence and command-scoped budget injection."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from rubberplant_ai.bridge import (
    CMAES_BUDGET,
    DEFAULT_BUDGET,
    BinaryNotFoundError,
    ExecutionBudget,
    find_repo_root,
    inject_budget_args,
    resolve_cli_binary,
    resolve_viewer_binary,
)


def _make_fake_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src" / "RubberPlant.Cli" / "bin" / "Release" / "net10.0").mkdir(parents=True)
    (repo / "src" / "RubberPlant.Viewer" / "bin" / "Release" / "net10.0").mkdir(parents=True)
    (repo / "out" / "aot").mkdir(parents=True)
    (repo / "out" / "aot-viewer").mkdir(parents=True)
    (repo / "RubberPlant.slnx").write_text("", encoding="utf-8")
    return repo


def test_find_repo_root_from_repo() -> None:
    root = find_repo_root()
    assert (root / "RubberPlant.slnx").is_file()
    assert (root / "src" / "RubberPlant.Cli").is_dir()


def test_resolution_precedence_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_fake_repo(tmp_path)
    cli_exe = "rubberplant.exe" if sys.platform == "win32" else "rubberplant"
    aot_bin = repo / "out" / "aot" / cli_exe
    managed_dll = (
        repo / "src" / "RubberPlant.Cli" / "bin" / "Release" / "net10.0" / "rubberplant.dll"
    )
    env_bin = tmp_path / "env-rubberplant.exe"
    explicit_bin = tmp_path / "explicit-rubberplant.exe"

    # Nothing exists yet -> BinaryNotFoundError
    with pytest.raises(BinaryNotFoundError):
        resolve_cli_binary(repo_root=repo, env={})

    # Managed fallback
    managed_dll.write_bytes(b"dll")
    monkeypatch.setattr(
        "rubberplant_ai.bridge.discovery.find_dotnet",
        lambda **_: "/usr/bin/dotnet",
    )
    spec = resolve_cli_binary(repo_root=repo, env={})
    assert spec.source == "managed"
    assert spec.argv == ("/usr/bin/dotnet", str(managed_dll))

    # AOT beats managed
    aot_bin.write_bytes(b"exe")
    spec = resolve_cli_binary(repo_root=repo, env={})
    assert spec.source == "aot"
    assert spec.argv == (str(aot_bin),)

    # Env beats AOT
    env_bin.write_bytes(b"env")
    spec = resolve_cli_binary(repo_root=repo, env={"RUBBERPLANT_CLI": str(env_bin)})
    assert spec.source == "env"
    assert spec.argv == (str(env_bin),)

    # Explicit beats env
    explicit_bin.write_bytes(b"exp")
    spec = resolve_cli_binary(
        explicit=explicit_bin,
        repo_root=repo,
        env={"RUBBERPLANT_CLI": str(env_bin)},
    )
    assert spec.source == "explicit"
    assert spec.argv == (str(explicit_bin),)


def test_resolution_precedence_viewer_and_dll_wrapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_fake_repo(tmp_path)
    viewer_exe = "rubberplant-viewer.exe" if sys.platform == "win32" else "rubberplant-viewer"
    aot_bin = repo / "out" / "aot-viewer" / viewer_exe
    managed_dll = (
        repo
        / "src"
        / "RubberPlant.Viewer"
        / "bin"
        / "Release"
        / "net10.0"
        / "rubberplant-viewer.dll"
    )
    managed_dll.write_bytes(b"dll")
    monkeypatch.setattr("rubberplant_ai.bridge.discovery.find_dotnet", lambda **_: "dotnet")

    spec = resolve_viewer_binary(repo_root=repo, env={})
    assert spec.source == "managed"
    assert spec.argv == ("dotnet", str(managed_dll))

    aot_bin.write_bytes(b"exe")
    spec = resolve_viewer_binary(repo_root=repo, env={})
    assert spec.source == "aot"
    assert spec.argv == (str(aot_bin),)

    # Explicit .dll gets wrapped with dotnet
    custom_dll = tmp_path / "custom.dll"
    custom_dll.write_bytes(b"dll")
    spec = resolve_viewer_binary(explicit=custom_dll, repo_root=repo, env={})
    assert spec.source == "explicit"
    assert spec.argv == ("dotnet", str(custom_dll))

    # Explicit command sequence passes straight through
    spec = resolve_viewer_binary(explicit=[sys.executable, "mock.py"], repo_root=repo, env={})
    assert spec.source == "explicit"
    assert spec.argv == (sys.executable, "mock.py")


def test_missing_override_raises_instead_of_falling_back(tmp_path: Path) -> None:
    repo = _make_fake_repo(tmp_path)
    cli_exe = "rubberplant.exe" if sys.platform == "win32" else "rubberplant"
    (repo / "out" / "aot" / cli_exe).write_bytes(b"exe")

    with pytest.raises(BinaryNotFoundError):
        resolve_cli_binary(explicit=tmp_path / "does-not-exist", repo_root=repo, env={})

    with pytest.raises(BinaryNotFoundError):
        resolve_cli_binary(
            repo_root=repo,
            env={"RUBBERPLANT_CLI": str(tmp_path / "missing-env-bin")},
        )


def test_execution_budget_validation() -> None:
    with pytest.raises(ValueError):
        ExecutionBudget(max_modules=0)
    with pytest.raises(ValueError):
        ExecutionBudget(max_primitives=-5)
    with pytest.raises(ValueError):
        ExecutionBudget(max_modules=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        ExecutionBudget(max_primitives="infinite")  # type: ignore[arg-type]

    unlim = ExecutionBudget(max_modules="unlimited", max_primitives="unlimited")
    assert unlim.max_modules == "unlimited"
    assert ExecutionBudget(max_modules=150_000, max_primitives=80_000) == CMAES_BUDGET


@pytest.mark.parametrize(
    ("target", "cmd", "expected"),
    [
        ("cli", "check", []),
        ("cli", "fmt", []),
        ("cli", "derive", ["--max-modules", "200000"]),
        ("cli", "stats", ["--max-modules", "200000", "--max-primitives", "100000"]),
        ("cli", "render", ["--max-modules", "200000", "--max-primitives", "100000"]),
        ("viewer", "load", ["--max-modules", "200000", "--max-primitives", "100000"]),
        ("viewer", "contact-sheet", []),
        ("viewer", "silhouette", []),
        ("viewer", "snapshot", []),
        ("viewer", "stats", []),
        ("viewer", "camera", []),
    ],
)
def test_command_scoped_budget_injection(
    target: str, cmd: str, expected: list[str]
) -> None:
    result = inject_budget_args(target, cmd, [], DEFAULT_BUDGET)  # type: ignore[arg-type]
    assert result == expected


def test_budget_injection_preserves_caller_overrides_and_none() -> None:
    args = ["--seed", "7", "--max-modules", "500"]
    out = inject_budget_args("cli", "stats", args, DEFAULT_BUDGET)
    assert out == ["--seed", "7", "--max-modules", "500", "--max-primitives", "100000"]

    out_eq = inject_budget_args("viewer", "load", ["--max-primitives=42"], CMAES_BUDGET)
    assert out_eq == ["--max-primitives=42", "--max-modules", "150000"]

    assert inject_budget_args("cli", "stats", ["--seed", "1"], None) == ["--seed", "1"]
