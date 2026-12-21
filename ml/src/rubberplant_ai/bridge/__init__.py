"""Persistent `batch --json` worker bridge and pools for RubberPlant."""

from __future__ import annotations

from .budgets import CMAES_BUDGET, DEFAULT_BUDGET, ExecutionBudget, inject_budget_args
from .discovery import (
    BinarySource,
    BinarySpec,
    find_dotnet,
    find_repo_root,
    resolve_cli_binary,
    resolve_viewer_binary,
)
from .errors import (
    BinaryNotFoundError,
    BridgeError,
    ProtocolError,
    WorkerCrashedError,
    WorkerTimeoutError,
)
from .pool import CliWorkerPool, ViewerWorkerPool, default_cli_workers
from .worker import BatchResponse, CliWorker, MutateResult, ViewerWorker

__all__ = [
    "BatchResponse",
    "BinaryNotFoundError",
    "BinarySource",
    "BinarySpec",
    "BridgeError",
    "CMAES_BUDGET",
    "CliWorker",
    "CliWorkerPool",
    "DEFAULT_BUDGET",
    "ExecutionBudget",
    "MutateResult",
    "ProtocolError",
    "ViewerWorker",
    "ViewerWorkerPool",
    "WorkerCrashedError",
    "WorkerTimeoutError",
    "default_cli_workers",
    "find_dotnet",
    "find_repo_root",
    "inject_budget_args",
    "resolve_cli_binary",
    "resolve_viewer_binary",
]
