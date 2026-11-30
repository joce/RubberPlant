"""Command-scoped execution budget injection for batch --json commands."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

BudgetValue = int | Literal["unlimited"]


def _validate_budget_value(name: str, value: BudgetValue | None) -> None:
    if value is None:
        return
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer >= 1 or 'unlimited', got bool")
    if isinstance(value, int):
        if value < 1:
            raise ValueError(f"{name} must be >= 1, got {value}")
        return
    if value != "unlimited":
        raise ValueError(f"{name} must be an integer >= 1 or 'unlimited', got {value!r}")


@dataclass(frozen=True, slots=True)
class ExecutionBudget:
    """Execution guardrails mapped to `--max-modules` and `--max-primitives`."""

    max_modules: BudgetValue | None = 200_000
    max_primitives: BudgetValue | None = 100_000

    def __post_init__(self) -> None:
        _validate_budget_value("max_modules", self.max_modules)
        _validate_budget_value("max_primitives", self.max_primitives)


DEFAULT_BUDGET = ExecutionBudget(max_modules=200_000, max_primitives=100_000)
CMAES_BUDGET = ExecutionBudget(max_modules=150_000, max_primitives=80_000)

_CLI_MODULE_BUDGET_CMDS = frozenset({"derive", "stats", "render"})
_CLI_PRIMITIVE_BUDGET_CMDS = frozenset({"stats", "render"})


def _has_flag(args: Sequence[str], flag: str) -> bool:
    prefix = f"{flag}="
    return any(arg == flag or arg.startswith(prefix) for arg in args)


def inject_budget_args(
    target: Literal["cli", "viewer"],
    cmd: str,
    args: Sequence[str],
    budget: ExecutionBudget | None,
) -> list[str]:
    """Inject command-scoped default budget flags without overriding explicit caller flags."""
    out = list(args)
    if budget is None:
        return out

    if target == "cli":
        allow_modules = cmd in _CLI_MODULE_BUDGET_CMDS
        allow_primitives = cmd in _CLI_PRIMITIVE_BUDGET_CMDS
    elif target == "viewer":
        allow_modules = cmd == "load"
        allow_primitives = cmd == "load"
    else:
        raise ValueError(f"unknown target {target!r}")

    if allow_modules and budget.max_modules is not None and not _has_flag(out, "--max-modules"):
        out.extend(["--max-modules", str(budget.max_modules)])

    if (
        allow_primitives
        and budget.max_primitives is not None
        and not _has_flag(out, "--max-primitives")
    ):
        out.extend(["--max-primitives", str(budget.max_primitives)])

    return out
