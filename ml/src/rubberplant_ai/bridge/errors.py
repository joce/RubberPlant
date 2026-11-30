"""Exceptions raised by the RubberPlant batch --json worker bridge."""

from __future__ import annotations


class BridgeError(Exception):
    """Base exception for worker bridge failures."""


class BinaryNotFoundError(BridgeError):
    """Raised when the rubberplant or rubberplant-viewer binary cannot be resolved."""


class ProtocolError(BridgeError):
    """Raised on invalid request framing or invalid JSON payload parsing."""


class WorkerTimeoutError(BridgeError):
    """Raised when a batch --json command exceeds its wall-clock timeout."""

    def __init__(self, command: str, timeout_s: float, stderr_tail: str = "") -> None:
        self.command = command
        self.timeout_s = timeout_s
        self.stderr_tail = stderr_tail
        detail = f"worker timed out after {timeout_s:.3f}s on command {command!r}"
        if stderr_tail:
            detail = f"{detail}\nstderr tail:\n{stderr_tail}"
        super().__init__(detail)


class WorkerCrashedError(BridgeError):
    """Raised when a worker process crashes, closes unexpectedly, or violates NDJSON framing."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stderr_tail: str = "",
        restarts: int = 0,
    ) -> None:
        self.base_message = message
        self.returncode = returncode
        self.stderr_tail = stderr_tail
        self.restarts = restarts
        parts = [message]
        if returncode is not None:
            parts.append(f"returncode={returncode}")
        if restarts:
            parts.append(f"restarts={restarts}")
        full = "; ".join(parts)
        if stderr_tail:
            full = f"{full}\nstderr tail:\n{stderr_tail}"
        super().__init__(full)
