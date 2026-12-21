"""Persistent NDJSON batch --json workers for rubberplant and rubberplant-viewer."""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import queue
import subprocess
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .budgets import DEFAULT_BUDGET, ExecutionBudget, inject_budget_args
from .discovery import BinarySpec, resolve_cli_binary, resolve_viewer_binary
from .errors import BridgeError, ProtocolError, WorkerCrashedError, WorkerTimeoutError

_MAX_LINE_BYTES = 64 * 1024 * 1024  # 64 MiB safety cap per NDJSON line
_STDERR_BUFFER_BYTES = 64 * 1024  # 64 KiB bounded process-stderr ring buffer
_READER_JOIN_TIMEOUT_S = 2.0
_WAIT_KILL_TIMEOUT_S = 5.0
_QUIT_WAIT_TIMEOUT_S = 2.0

_VIEWER_STATEFUL_COMMANDS = frozenset(
    {
        "reload",
        "step",
        "time",
        "fit",
        "snapshot",
        "contact-sheet",
        "silhouette",
        "sequence",
        "stats",
    }
)


@dataclass(frozen=True, slots=True)
class BatchResponse:
    """Parsed response from one `batch --json` NDJSON command."""

    exit_code: int
    stdout: str
    stderr: str
    png_bytes: bytes | None = None

    @property
    def ok(self) -> bool:
        """Return True iff the command exited with code 0."""
        return self.exit_code == 0

    def json_stdout(self) -> dict[str, Any]:
        """Parse `stdout` as a JSON object (e.g., `rubberplant stats` output)."""
        try:
            parsed = json.loads(self.stdout)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"stdout is not valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ProtocolError(f"expected JSON object in stdout, got {type(parsed).__name__}")
        return parsed


@dataclass(frozen=True, slots=True)
class MutateResult:
    """Parsed response from `rubberplant mutate` via `batch --json`."""

    exit_code: int
    ok: bool
    op: str | None = None
    direction: str | None = None
    before: str | None = None
    after: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None
    detail: str | None = None
    stderr: str = ""


def _normalize_bounds_arg(
    bounds: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if isinstance(bounds, (str, bytes, bytearray)):
        raise ValueError(
            "bounds must be a sequence of mappings or a name->spec mapping, not str/bytes"
        )
    if isinstance(bounds, Mapping):
        out: list[dict[str, Any]] = []
        for name, spec in bounds.items():
            if not isinstance(spec, Mapping):
                raise ValueError(f"bounds[{name!r}] must be a mapping")
            entry = dict(spec)
            entry.setdefault("name", str(name))
            out.append(entry)
        return out
    out_list: list[dict[str, Any]] = []
    for idx, item in enumerate(bounds):
        if not isinstance(item, Mapping):
            raise ValueError(f"bounds[{idx}] must be a mapping")
        out_list.append(dict(item))
    return out_list


def _build_input_payload(
    *,
    cmd: str,
    file: str | Path | None,
    source: str | None,
    base_dir: str | Path | None,
    args: Sequence[str],
) -> dict[str, Any]:
    if (file is None) == (source is None):
        raise ValueError("exactly one of 'file' or 'source' must be provided")

    payload: dict[str, Any] = {"cmd": cmd}
    if file is not None:
        payload["file"] = str(file)
    else:
        payload["source"] = source

    if base_dir is not None:
        payload["base_dir"] = str(base_dir)
    if args:
        payload["args"] = [str(a) for a in args]
    return payload


class _OversizedLine:
    """Marker queued when a single stdout line exceeds _MAX_LINE_BYTES."""


_OVERSIZED_LINE = _OversizedLine()


class _ProcessHandle:
    """Owns one subprocess plus daemon stdout/stderr reader threads."""

    def __init__(self, argv: tuple[str, ...], *, cwd: Path | None) -> None:
        self.argv = argv
        self.proc = subprocess.Popen(
            list(argv),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=-1,
            cwd=str(cwd) if cwd is not None else None,
        )
        self._stop_event = threading.Event()
        self.stdout_queue: queue.Queue[bytes | _OversizedLine | None] = queue.Queue(maxsize=4)
        self._stdin_queue: queue.Queue[tuple[bytes, threading.Event] | None] = queue.Queue(
            maxsize=1
        )
        self._stdin_error: OSError | None = None
        self._stderr_lock = threading.Lock()
        self._stderr_chunks: deque[bytes] = deque()
        self._stderr_bytes = 0
        self._stderr_truncated = False
        self._closed_pipes = False

        self._stdin_thread = threading.Thread(
            target=self._drain_stdin,
            name=f"rp-stdin-{self.proc.pid}",
            daemon=True,
        )
        self._stdout_thread = threading.Thread(
            target=self._drain_stdout,
            name=f"rp-stdout-{self.proc.pid}",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr,
            name=f"rp-stderr-{self.proc.pid}",
            daemon=True,
        )
        self._stdin_thread.start()
        self._stdout_thread.start()
        self._stderr_thread.start()

    @property
    def pid(self) -> int:
        return self.proc.pid

    def poll(self) -> int | None:
        return self.proc.poll()

    def _enqueue_stdout(self, item: bytes | _OversizedLine | None) -> None:
        while not self._stop_event.is_set():
            try:
                self.stdout_queue.put(item, timeout=0.1)
                return
            except queue.Full:
                continue

    def _drain_stdout(self) -> None:
        stdout = self.proc.stdout
        if stdout is None:
            self._enqueue_stdout(None)
            return
        try:
            while not self._stop_event.is_set():
                line = stdout.readline(_MAX_LINE_BYTES + 1)
                if not line:
                    self._enqueue_stdout(None)
                    return
                if len(line) > _MAX_LINE_BYTES:
                    self._enqueue_stdout(_OVERSIZED_LINE)
                    return
                self._enqueue_stdout(line)
        except (OSError, ValueError):
            self._enqueue_stdout(None)

    def _drain_stderr(self) -> None:
        stderr = self.proc.stderr
        if stderr is None:
            return
        read_chunk = getattr(stderr, "read1", stderr.read)
        try:
            while not self._stop_event.is_set():
                chunk = read_chunk(4096)
                if not chunk:
                    return
                with self._stderr_lock:
                    self._stderr_chunks.append(chunk)
                    self._stderr_bytes += len(chunk)
                    while self._stderr_bytes > _STDERR_BUFFER_BYTES and self._stderr_chunks:
                        dropped = self._stderr_chunks.popleft()
                        self._stderr_bytes -= len(dropped)
                        self._stderr_truncated = True
        except (OSError, ValueError):
            return

    def _drain_stdin(self) -> None:
        stdin = self.proc.stdin
        if stdin is None:
            return
        try:
            while not self._stop_event.is_set():
                try:
                    item = self._stdin_queue.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    return
                line_bytes, done_ev = item
                try:
                    stdin.write(line_bytes)
                    stdin.flush()
                except OSError as exc:
                    self._stdin_error = exc
                    done_ev.set()
                    return
                except ValueError as exc:
                    self._stdin_error = OSError(str(exc))
                    done_ev.set()
                    return
                done_ev.set()
        except Exception as exc:  # pragma: no cover - defensive guard
            self._stdin_error = OSError(str(exc))

    def stderr_tail(self) -> str:
        with self._stderr_lock:
            raw = b"".join(self._stderr_chunks)
            truncated = self._stderr_truncated
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n")
        if truncated and text:
            return f"[...stderr truncated to last 64 KiB...]\n{text}"
        return text

    def write_line(self, line_bytes: bytes, deadline: float) -> None:
        if self._stdin_error is not None:
            raise self._stdin_error
        if not self._stdin_thread.is_alive():
            raise BrokenPipeError("worker stdin writer thread is not running")
        done_ev = threading.Event()
        while not self._stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out queuing request to worker stdin")
            try:
                self._stdin_queue.put((line_bytes, done_ev), timeout=min(remaining, 0.1))
                break
            except queue.Full:
                if not self._stdin_thread.is_alive():
                    raise self._stdin_error or BrokenPipeError("worker stdin closed") from None
        while not done_ev.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("timed out writing request to worker stdin")
            done_ev.wait(timeout=min(remaining, 0.1))
        if self._stdin_error is not None:
            raise self._stdin_error

    def read_line(self, deadline: float) -> bytes | _OversizedLine | None:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            try:
                return self.stdout_queue.get(timeout=min(remaining, 0.25))
            except queue.Empty:
                if time.monotonic() >= deadline:
                    raise

    def _close_pipes(self) -> None:
        if self._closed_pipes:
            return
        self._closed_pipes = True
        if self.proc.stdin is not None and not self._stdin_thread.is_alive():
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                self.proc.stdin.close()
        if self.proc.stdout is not None and not self._stdout_thread.is_alive():
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                self.proc.stdout.close()
        if self.proc.stderr is not None and not self._stderr_thread.is_alive():
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                self.proc.stderr.close()

    def _close_stdin(self) -> None:
        if self.proc.stdin is not None and not self._stdin_thread.is_alive():
            with contextlib.suppress(OSError, RuntimeError, ValueError):
                self.proc.stdin.close()

    def _signal_stdin_stop(self) -> None:
        with contextlib.suppress(queue.Full):
            self._stdin_queue.put_nowait(None)

    def kill(self, *, exit_grace_s: float = 0.0) -> int | None:
        if exit_grace_s > 0 and self.proc.poll() is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=exit_grace_s)
        self._stop_event.set()
        self._signal_stdin_stop()
        if self.proc.poll() is None:
            with contextlib.suppress(OSError):
                self.proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=_WAIT_KILL_TIMEOUT_S)
        self._stdin_thread.join(timeout=_READER_JOIN_TIMEOUT_S)
        self._stdout_thread.join(timeout=_READER_JOIN_TIMEOUT_S)
        self._stderr_thread.join(timeout=_READER_JOIN_TIMEOUT_S)
        self._close_pipes()
        return self.proc.poll()

    def close_gracefully(self) -> None:
        quit_bytes = b'{"cmd":"quit"}\n'
        try:
            if self.proc.poll() is None:
                with contextlib.suppress(OSError, TimeoutError):
                    self.write_line(quit_bytes, time.monotonic() + 0.5)
                self._stop_event.set()
                self._signal_stdin_stop()
                self._stdin_thread.join(timeout=0.5)
                self._close_stdin()
                try:
                    self.proc.wait(timeout=_QUIT_WAIT_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                        self.proc.terminate()
                        self.proc.wait(timeout=1.0)
        finally:
            if self.proc.poll() is None:
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    self.proc.kill()
                    self.proc.wait(timeout=_WAIT_KILL_TIMEOUT_S)
            self._stop_event.set()
            self._signal_stdin_stop()
            self._stdin_thread.join(timeout=_READER_JOIN_TIMEOUT_S)
            self._stdout_thread.join(timeout=_READER_JOIN_TIMEOUT_S)
            self._stderr_thread.join(timeout=_READER_JOIN_TIMEOUT_S)
            self._close_pipes()


class _HandleBox:
    """Mutable box holding the active process handle without referencing the worker."""

    def __init__(self) -> None:
        self.handle: _ProcessHandle | None = None


def _cleanup_handle_box(box: _HandleBox) -> None:
    handle = box.handle
    box.handle = None
    if handle is not None:
        handle.close_gracefully()


class _JsonBatchWorker:
    """Base persistent NDJSON worker with lazy spawn, timeouts, and crash recovery."""

    def __init__(
        self,
        spec: BinarySpec,
        *,
        default_timeout_s: float,
        max_restarts: int = 2,
        default_budget: ExecutionBudget | None = DEFAULT_BUDGET,
        cwd: Path | None = None,
        append_batch_args: bool = True,
    ) -> None:
        if default_timeout_s <= 0:
            raise ValueError(f"default_timeout_s must be > 0, got {default_timeout_s}")
        if max_restarts < 0:
            raise ValueError(f"max_restarts must be >= 0, got {max_restarts}")

        self.binary_spec = spec
        self.argv = spec.argv + (("batch", "--json") if append_batch_args else ())
        self.default_timeout_s = default_timeout_s
        self.max_restarts = max_restarts
        self.default_budget = default_budget
        self.cwd = cwd

        self._lock = threading.RLock()
        self._handle_box = _HandleBox()
        self._closed = False
        self._finalizer = weakref.finalize(self, _cleanup_handle_box, self._handle_box)

    @property
    def _handle(self) -> _ProcessHandle | None:
        return self._handle_box.handle

    @_handle.setter
    def _handle(self, value: _ProcessHandle | None) -> None:
        self._handle_box.handle = value

    @property
    def pid(self) -> int | None:
        """PID of the currently running subprocess, if spawned."""
        with self._lock:
            if self._handle is None or self._handle.poll() is not None:
                return None
            return self._handle.pid

    def __enter__(self) -> _JsonBatchWorker:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        """Gracefully stop the worker subprocess if running."""
        with self._lock:
            self._closed = True
            handle = self._handle
            self._handle = None
            self._on_process_reset()
        if handle is not None:
            handle.close_gracefully()
        self._finalizer.detach()

    def _on_process_reset(self) -> None:
        """Hook for subclasses to clear session state when the process terminates."""

    def _is_retryable_crash_locked(self, cmd: str, payload: Mapping[str, Any]) -> bool:
        del payload
        return cmd != "quit"

    def _on_response_locked(
        self, cmd: str, payload: Mapping[str, Any], resp: BatchResponse
    ) -> None:
        del cmd, payload, resp

    def _serialize_request(self, payload: Mapping[str, Any]) -> bytes:
        if not isinstance(payload, Mapping):
            raise ProtocolError(f"request payload must be a mapping, got {type(payload).__name__}")
        cmd = payload.get("cmd")
        if not isinstance(cmd, str) or not cmd:
            raise ProtocolError("request payload must include a non-empty string 'cmd'")
        try:
            text = json.dumps(
                dict(payload),
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
            if "\n" in text or "\r" in text:
                raise ProtocolError("serialized NDJSON request unexpectedly contained a newline")
            return f"{text}\n".encode("utf-8", errors="strict")
        except ProtocolError:
            raise
        except (TypeError, ValueError, UnicodeEncodeError) as exc:
            raise ProtocolError(f"failed to serialize JSON request: {exc}") from exc

    def _parse_response(self, raw_line: bytes, *, expect_inline_png: bool) -> BatchResponse:
        if not raw_line.endswith(b"\n"):
            raise ProtocolError("NDJSON response line missing trailing newline (truncated EOF)")
        try:
            text = raw_line.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ProtocolError(f"worker emitted invalid UTF-8: {exc}") from exc

        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProtocolError(f"worker emitted malformed JSON: {exc}") from exc

        if not isinstance(obj, dict):
            raise ProtocolError(f"expected JSON object response, got {type(obj).__name__}")

        exit_code = obj.get("exit")
        if isinstance(exit_code, bool) or not isinstance(exit_code, int):
            raise ProtocolError(f"invalid 'exit' field in response: {exit_code!r}")

        stdout_text = obj.get("stdout")
        stderr_text = obj.get("stderr")
        if not isinstance(stdout_text, str) or not isinstance(stderr_text, str):
            raise ProtocolError("response 'stdout' and 'stderr' fields must be strings")

        png_bytes: bytes | None = None
        if "png_base64" in obj and obj["png_base64"] is not None:
            b64_val = obj["png_base64"]
            if not isinstance(b64_val, str):
                raise ProtocolError("response 'png_base64' must be a string")
            try:
                png_bytes = base64.b64decode(b64_val, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ProtocolError(f"invalid base64 in 'png_base64': {exc}") from exc
        elif expect_inline_png and exit_code == 0:
            raise ProtocolError("inline_png=true succeeded (exit=0) without 'png_base64'")

        return BatchResponse(
            exit_code=exit_code,
            stdout=stdout_text,
            stderr=stderr_text,
            png_bytes=png_bytes,
        )

    def _spawn_locked(self) -> _ProcessHandle:
        try:
            handle = _ProcessHandle(self.argv, cwd=self.cwd)
        except OSError as exc:
            raise WorkerCrashedError(f"failed to launch {self.argv[0]}: {exc}") from exc
        self._handle = handle
        return handle

    def _kill_locked(self, *, exit_grace_s: float = 0.0) -> tuple[int | None, str]:
        handle = self._handle
        self._handle = None
        self._on_process_reset()
        if handle is None:
            return None, ""
        rc = handle.kill(exit_grace_s=exit_grace_s)
        return rc, handle.stderr_tail()

    def _send_once_locked(
        self,
        cmd: str,
        payload: Mapping[str, Any],
        line_bytes: bytes,
        *,
        can_retry: bool,
        expect_inline_png: bool,
        timeout_s: float,
    ) -> BatchResponse:
        if self._closed:
            raise BridgeError("worker has been closed")

        handle = self._handle
        if handle is None or handle.poll() is not None:
            if handle is not None:
                rc, tail = self._kill_locked()
                if not can_retry:
                    raise WorkerCrashedError(
                        f"worker exited before stateful command {cmd!r}",
                        returncode=rc,
                        stderr_tail=tail,
                    )
            handle = self._spawn_locked()

        deadline = time.monotonic() + timeout_s
        try:
            handle.write_line(line_bytes, deadline)
        except TimeoutError as exc:
            _, tail = self._kill_locked()
            raise WorkerTimeoutError(cmd, timeout_s, tail) from exc
        except OSError as exc:
            rc, tail = self._kill_locked()
            raise WorkerCrashedError(
                f"failed writing {cmd!r} request to worker stdin: {exc}",
                returncode=rc,
                stderr_tail=tail,
            ) from exc

        try:
            item = handle.read_line(deadline)
        except queue.Empty as exc:
            _, tail = self._kill_locked()
            raise WorkerTimeoutError(cmd, timeout_s, tail) from exc

        if item is None:
            rc, tail = self._kill_locked(exit_grace_s=0.25)
            raise WorkerCrashedError(
                f"worker closed stdout unexpectedly during {cmd!r}",
                returncode=rc,
                stderr_tail=tail,
            )
        if item is _OVERSIZED_LINE:
            rc, tail = self._kill_locked()
            raise WorkerCrashedError(
                f"worker response line exceeded {_MAX_LINE_BYTES} bytes during {cmd!r}",
                returncode=rc,
                stderr_tail=tail,
            )

        assert isinstance(item, bytes)
        try:
            resp = self._parse_response(item, expect_inline_png=expect_inline_png)
        except ProtocolError as exc:
            rc, tail = self._kill_locked()
            raise WorkerCrashedError(
                f"invalid NDJSON response during {cmd!r}: {exc}",
                returncode=rc,
                stderr_tail=tail,
            ) from exc

        self._on_response_locked(cmd, payload, resp)
        if cmd == "quit" and resp.exit_code == 0:
            handle.close_gracefully()
            self._handle = None
            self._on_process_reset()

        return resp

    def _request_internal(
        self,
        payload: Mapping[str, Any],
        *,
        timeout_s: float | None = None,
        max_restarts: int | None = None,
    ) -> BatchResponse:
        eff_timeout = self.default_timeout_s if timeout_s is None else timeout_s
        if eff_timeout <= 0:
            raise ValueError(f"timeout_s must be > 0, got {eff_timeout}")
        eff_restarts = self.max_restarts if max_restarts is None else max_restarts

        line_bytes = self._serialize_request(payload)
        cmd = str(payload["cmd"])
        expect_inline_png = payload.get("inline_png") is True

        with self._lock:
            can_retry = self._is_retryable_crash_locked(cmd, payload)
            restarts = 0
            while True:
                try:
                    return self._send_once_locked(
                        cmd,
                        payload,
                        line_bytes,
                        can_retry=can_retry,
                        expect_inline_png=expect_inline_png,
                        timeout_s=eff_timeout,
                    )
                except WorkerCrashedError as exc:
                    if not can_retry or restarts >= eff_restarts:
                        raise WorkerCrashedError(
                            exc.base_message,
                            returncode=exc.returncode,
                            stderr_tail=exc.stderr_tail,
                            restarts=restarts,
                        ) from exc
                    restarts += 1

    def request(
        self,
        payload: Mapping[str, Any],
        *,
        timeout_s: float | None = None,
    ) -> BatchResponse:
        """Send one NDJSON request and return its parsed response."""
        return self._request_internal(payload, timeout_s=timeout_s)


_SENTINEL_UNSET = object()


class CliWorker(_JsonBatchWorker):
    """Persistent `rubberplant batch --json` worker."""

    def __init__(
        self,
        binary: str | Path | Sequence[str] | None = None,
        *,
        timeout_s: float = 5.0,
        max_restarts: int = 2,
        default_budget: ExecutionBudget | None = DEFAULT_BUDGET,
        repo_root: Path | None = None,
        cwd: Path | None = None,
        append_batch_args: bool = True,
    ) -> None:
        spec = resolve_cli_binary(binary, repo_root=repo_root)
        super().__init__(
            spec,
            default_timeout_s=timeout_s,
            max_restarts=max_restarts,
            default_budget=default_budget,
            cwd=cwd,
            append_batch_args=append_batch_args,
        )

    def _run_model_cmd(
        self,
        cmd: Literal["check", "derive", "stats", "render", "fmt", "mutate"],
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        timeout_s: float | None = None,
    ) -> BatchResponse:
        eff_budget = self.default_budget if budget is _SENTINEL_UNSET else budget
        assert eff_budget is None or isinstance(eff_budget, ExecutionBudget)
        full_args = inject_budget_args("cli", cmd, args, eff_budget)
        payload = _build_input_payload(
            cmd=cmd,
            file=file,
            source=source,
            base_dir=base_dir,
            args=full_args,
        )
        return self.request(payload, timeout_s=timeout_s)

    def check(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        args: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._run_model_cmd(
            "check",
            file=file,
            source=source,
            base_dir=base_dir,
            args=args,
            budget=None,
            timeout_s=timeout_s,
        )

    def fmt(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        args: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._run_model_cmd(
            "fmt",
            file=file,
            source=source,
            base_dir=None,
            args=args,
            budget=None,
            timeout_s=timeout_s,
        )

    def mutate(
        self,
        source: str | None = None,
        op: str = "",
        *,
        file: str | Path | None = None,
        seed: int = 0,
        bounds: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] | None = None,
        extra_args: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> MutateResult:
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError(f"seed must be an integer, got {seed!r}")
        cli_args: list[str] = ["--op", str(op), "--seed", str(seed)]
        if bounds is not None:
            norm_bounds = _normalize_bounds_arg(bounds)
            cli_args.extend(
                [
                    "--bounds-json",
                    json.dumps(norm_bounds, separators=(",", ":"), allow_nan=False),
                ]
            )
        if extra_args:
            cli_args.extend(str(a) for a in extra_args)

        resp = self._run_model_cmd(
            "mutate",
            file=file,
            source=source,
            base_dir=None,
            args=cli_args,
            budget=None,
            timeout_s=timeout_s,
        )
        if not resp.ok:
            return MutateResult(
                exit_code=resp.exit_code,
                ok=False,
                reason="error",
                detail=resp.stderr.strip() or None,
                stderr=resp.stderr,
            )

        data = resp.json_stdout()
        ok_flag = data.get("ok")
        if ok_flag is True:
            metadata = data.get("metadata")
            if not isinstance(metadata, dict):
                raise ProtocolError(
                    f"expected JSON object for mutate metadata, got {type(metadata).__name__}"
                )
            req_fields: dict[str, str] = {}
            for field_name in ("op", "direction", "before", "after"):
                val = data.get(field_name)
                if not isinstance(val, str):
                    raise ProtocolError(
                        f"expected string for mutate '{field_name}', got {type(val).__name__}"
                    )
                req_fields[field_name] = val
            return MutateResult(
                exit_code=resp.exit_code,
                ok=True,
                op=req_fields["op"],
                direction=req_fields["direction"],
                before=req_fields["before"],
                after=req_fields["after"],
                metadata=metadata,
                stderr=resp.stderr,
            )
        if ok_flag is False:
            reason = data.get("reason")
            detail = data.get("detail")
            if reason is not None and not isinstance(reason, str):
                raise ProtocolError(
                    f"expected string or null for mutate 'reason', got {type(reason).__name__}"
                )
            if detail is not None and not isinstance(detail, str):
                raise ProtocolError(
                    f"expected string or null for mutate 'detail', got {type(detail).__name__}"
                )
            return MutateResult(
                exit_code=resp.exit_code,
                ok=False,
                reason=reason,
                detail=detail,
                stderr=resp.stderr,
            )
        raise ProtocolError(f"unexpected mutate response payload: {data!r}")

    def derive(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._run_model_cmd(
            "derive",
            file=file,
            source=source,
            base_dir=base_dir,
            args=args,
            budget=budget,
            timeout_s=timeout_s,
        )

    def stats(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._run_model_cmd(
            "stats",
            file=file,
            source=source,
            base_dir=base_dir,
            args=args,
            budget=budget,
            timeout_s=timeout_s,
        )

    def render(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._run_model_cmd(
            "render",
            file=file,
            source=source,
            base_dir=base_dir,
            args=args,
            budget=budget,
            timeout_s=timeout_s,
        )


_VIEWER_CONFIG_COMMANDS = frozenset({"camera", "size", "wireframe", "grid"})


class ViewerWorker(_JsonBatchWorker):
    """Persistent `rubberplant-viewer batch --json` worker."""

    def __init__(
        self,
        binary: str | Path | Sequence[str] | None = None,
        *,
        timeout_s: float = 10.0,
        contact_sheet_timeout_s: float = 15.0,
        silhouette_timeout_s: float = 3.0,
        max_restarts: int = 2,
        default_budget: ExecutionBudget | None = DEFAULT_BUDGET,
        repo_root: Path | None = None,
        cwd: Path | None = None,
        append_batch_args: bool = True,
    ) -> None:
        if contact_sheet_timeout_s <= 0 or silhouette_timeout_s <= 0:
            raise ValueError("viewer command timeouts must be > 0")
        spec = resolve_viewer_binary(binary, repo_root=repo_root)
        super().__init__(
            spec,
            default_timeout_s=timeout_s,
            max_restarts=max_restarts,
            default_budget=default_budget,
            cwd=cwd,
            append_batch_args=append_batch_args,
        )
        self.contact_sheet_timeout_s = contact_sheet_timeout_s
        self.silhouette_timeout_s = silhouette_timeout_s
        self._has_loaded = False
        self._has_config_state = False

    def _on_process_reset(self) -> None:
        self._has_loaded = False
        self._has_config_state = False

    def _is_retryable_crash_locked(self, cmd: str, payload: Mapping[str, Any]) -> bool:
        if cmd == "quit":
            return False
        if cmd == "load":
            args = payload.get("args") or ()
            keep_camera = "--keep-camera" in args
            return not self._has_config_state and not keep_camera
        if cmd in _VIEWER_CONFIG_COMMANDS:
            return not self._has_loaded and not self._has_config_state
        if cmd in _VIEWER_STATEFUL_COMMANDS:
            return False
        return False

    def _on_response_locked(
        self, cmd: str, payload: Mapping[str, Any], resp: BatchResponse
    ) -> None:
        del payload
        if not resp.ok:
            return
        if cmd == "load":
            self._has_loaded = True
        elif cmd in _VIEWER_CONFIG_COMMANDS:
            self._has_config_state = True

    def load(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        timeout_s: float | None = None,
        _max_restarts: int | None = None,
    ) -> BatchResponse:
        eff_budget = self.default_budget if budget is _SENTINEL_UNSET else budget
        assert eff_budget is None or isinstance(eff_budget, ExecutionBudget)
        full_args = inject_budget_args("viewer", "load", args, eff_budget)
        payload = _build_input_payload(
            cmd="load",
            file=file,
            source=source,
            base_dir=base_dir,
            args=full_args,
        )
        return self._request_internal(payload, timeout_s=timeout_s, max_restarts=_max_restarts)

    def reload(self, *, args: Sequence[str] = (), timeout_s: float | None = None) -> BatchResponse:
        payload: dict[str, Any] = {"cmd": "reload"}
        if args:
            payload["args"] = [str(a) for a in args]
        return self.request(payload, timeout_s=timeout_s)

    def stats(self, *, pretty: bool = False, timeout_s: float | None = None) -> BatchResponse:
        payload: dict[str, Any] = {"cmd": "stats"}
        if pretty:
            payload["args"] = ["--pretty"]
        return self.request(payload, timeout_s=timeout_s)

    def camera(
        self,
        azimuth_deg: float,
        elevation_deg: float,
        distance: float | Literal["fit"] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> BatchResponse:
        args = [str(azimuth_deg), str(elevation_deg)]
        if distance is not None:
            args.append(str(distance))
        return self.request({"cmd": "camera", "args": args}, timeout_s=timeout_s)

    def fit(self, *, timeout_s: float | None = None) -> BatchResponse:
        return self.request({"cmd": "fit"}, timeout_s=timeout_s)

    def size(
        self, width: int, height: int | None = None, *, timeout_s: float | None = None
    ) -> BatchResponse:
        args = [str(width)] if height is None else [str(width), str(height)]
        return self.request({"cmd": "size", "args": args}, timeout_s=timeout_s)

    def wireframe(self, enabled: bool, *, timeout_s: float | None = None) -> BatchResponse:
        return self.request(
            {"cmd": "wireframe", "args": ["on" if enabled else "off"]},
            timeout_s=timeout_s,
        )

    def grid(self, enabled: bool, *, timeout_s: float | None = None) -> BatchResponse:
        return self.request(
            {"cmd": "grid", "args": ["on" if enabled else "off"]},
            timeout_s=timeout_s,
        )

    def step(self, n: int, *, timeout_s: float | None = None) -> BatchResponse:
        return self.request({"cmd": "step", "args": [str(n)]}, timeout_s=timeout_s)

    def time(self, t: float, *, timeout_s: float | None = None) -> BatchResponse:
        return self.request({"cmd": "time", "args": [str(t)]}, timeout_s=timeout_s)

    def _render_cmd(
        self,
        cmd: Literal["snapshot", "contact-sheet", "silhouette"],
        *,
        output_path: str | Path | None = None,
        inline_png: bool = False,
        size: int | str | None = None,
        camera: str | None = None,
        stats: bool = False,
        pretty: bool = False,
        stats_out: str | Path | None = None,
        extra_args: Sequence[str] = (),
        timeout_s: float,
    ) -> BatchResponse:
        if inline_png and output_path is not None:
            raise ValueError("output_path cannot be set when inline_png=True")
        if not inline_png and output_path is None:
            raise ValueError("output_path is required when inline_png=False")

        args: list[str] = []
        if output_path is not None:
            args.append(str(output_path))
        if size is not None:
            args.extend(["--size", str(size)])
        if camera is not None:
            args.extend(["--camera", str(camera)])
        if stats:
            args.append("--stats")
        if pretty:
            args.append("--pretty")
        if stats_out is not None:
            args.extend(["--stats-out", str(stats_out)])
        args.extend(str(a) for a in extra_args)

        payload: dict[str, Any] = {"cmd": cmd}
        if inline_png:
            payload["inline_png"] = True
        if args:
            payload["args"] = args
        return self.request(payload, timeout_s=timeout_s)

    def snapshot(
        self,
        *,
        output_path: str | Path | None = None,
        inline_png: bool = False,
        size: int | str | None = None,
        camera: str | None = None,
        stats: bool = False,
        pretty: bool = False,
        stats_out: str | Path | None = None,
        args: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._render_cmd(
            "snapshot",
            output_path=output_path,
            inline_png=inline_png,
            size=size,
            camera=camera,
            stats=stats,
            pretty=pretty,
            stats_out=stats_out,
            extra_args=args,
            timeout_s=self.default_timeout_s if timeout_s is None else timeout_s,
        )

    def contact_sheet(
        self,
        *,
        output_path: str | Path | None = None,
        inline_png: bool = False,
        size: int | None = None,
        stats: bool = False,
        pretty: bool = False,
        stats_out: str | Path | None = None,
        args: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._render_cmd(
            "contact-sheet",
            output_path=output_path,
            inline_png=inline_png,
            size=size,
            stats=stats,
            pretty=pretty,
            stats_out=stats_out,
            extra_args=args,
            timeout_s=self.contact_sheet_timeout_s if timeout_s is None else timeout_s,
        )

    def silhouette(
        self,
        *,
        output_path: str | Path | None = None,
        inline_png: bool = False,
        size: int | str | None = None,
        camera: str | None = None,
        stats: bool = False,
        pretty: bool = False,
        stats_out: str | Path | None = None,
        args: Sequence[str] = (),
        timeout_s: float | None = None,
    ) -> BatchResponse:
        return self._render_cmd(
            "silhouette",
            output_path=output_path,
            inline_png=inline_png,
            size=size,
            camera=camera,
            stats=stats,
            pretty=pretty,
            stats_out=stats_out,
            extra_args=args,
            timeout_s=self.silhouette_timeout_s if timeout_s is None else timeout_s,
        )

    def _run_atomic_load_and_render(
        self,
        *,
        file: str | Path | None,
        source: str | None,
        base_dir: str | Path | None,
        load_args: Sequence[str],
        budget: ExecutionBudget | None | object,
        load_timeout_s: float | None,
        render_fn: Callable[[], BatchResponse],
    ) -> tuple[BatchResponse, BatchResponse | None]:
        load_args_tuple = tuple(load_args)
        with self._lock:
            can_retry = not self._has_config_state and "--keep-camera" not in load_args_tuple
            restarts = 0
            while True:
                try:
                    load_resp = self.load(
                        file=file,
                        source=source,
                        base_dir=base_dir,
                        args=load_args_tuple,
                        budget=budget,
                        timeout_s=load_timeout_s,
                        _max_restarts=0,
                    )
                    if not load_resp.ok:
                        return load_resp, None
                    render_resp = render_fn()
                    return load_resp, render_resp
                except WorkerCrashedError as exc:
                    if not can_retry or restarts >= self.max_restarts:
                        raise WorkerCrashedError(
                            exc.base_message,
                            returncode=exc.returncode,
                            stderr_tail=exc.stderr_tail,
                            restarts=restarts,
                        ) from exc
                    restarts += 1

    def load_and_contact_sheet(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        load_args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        output_path: str | Path | None = None,
        inline_png: bool = False,
        size: int | None = None,
        stats: bool = False,
        pretty: bool = False,
        stats_out: str | Path | None = None,
        load_timeout_s: float | None = None,
        render_timeout_s: float | None = None,
    ) -> tuple[BatchResponse, BatchResponse | None]:
        """Atomically load a model and render its 2x2 contact sheet (with crash respawn)."""
        return self._run_atomic_load_and_render(
            file=file,
            source=source,
            base_dir=base_dir,
            load_args=load_args,
            budget=budget,
            load_timeout_s=load_timeout_s,
            render_fn=lambda: self.contact_sheet(
                output_path=output_path,
                inline_png=inline_png,
                size=size,
                stats=stats,
                pretty=pretty,
                stats_out=stats_out,
                timeout_s=render_timeout_s,
            ),
        )

    def load_and_silhouette(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        load_args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        output_path: str | Path | None = None,
        inline_png: bool = True,
        size: int | str | None = 256,
        camera: str | None = "0,0,fit",
        stats: bool = False,
        pretty: bool = False,
        stats_out: str | Path | None = None,
        load_timeout_s: float | None = None,
        render_timeout_s: float | None = None,
    ) -> tuple[BatchResponse, BatchResponse | None]:
        """Atomically load a model and render a binary silhouette (with crash respawn)."""
        return self._run_atomic_load_and_render(
            file=file,
            source=source,
            base_dir=base_dir,
            load_args=load_args,
            budget=budget,
            load_timeout_s=load_timeout_s,
            render_fn=lambda: self.silhouette(
                output_path=output_path,
                inline_png=inline_png,
                size=size,
                camera=camera,
                stats=stats,
                pretty=pretty,
                stats_out=stats_out,
                timeout_s=render_timeout_s,
            ),
        )

    def load_and_snapshot(
        self,
        *,
        file: str | Path | None = None,
        source: str | None = None,
        base_dir: str | Path | None = None,
        load_args: Sequence[str] = (),
        budget: ExecutionBudget | None | object = _SENTINEL_UNSET,
        output_path: str | Path | None = None,
        inline_png: bool = False,
        size: int | str | None = None,
        camera: str | None = None,
        stats: bool = False,
        pretty: bool = False,
        stats_out: str | Path | None = None,
        load_timeout_s: float | None = None,
        render_timeout_s: float | None = None,
    ) -> tuple[BatchResponse, BatchResponse | None]:
        """Atomically load a model and render a shaded snapshot (with crash respawn)."""
        return self._run_atomic_load_and_render(
            file=file,
            source=source,
            base_dir=base_dir,
            load_args=load_args,
            budget=budget,
            load_timeout_s=load_timeout_s,
            render_fn=lambda: self.snapshot(
                output_path=output_path,
                inline_png=inline_png,
                size=size,
                camera=camera,
                stats=stats,
                pretty=pretty,
                stats_out=stats_out,
                timeout_s=render_timeout_s,
            ),
        )
