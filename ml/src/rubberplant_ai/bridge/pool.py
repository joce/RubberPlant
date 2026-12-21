"""Parallel worker pools over persistent CliWorker and ViewerWorker instances."""

from __future__ import annotations

import contextlib
import os
import queue
import threading
import weakref
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .budgets import DEFAULT_BUDGET, ExecutionBudget
from .errors import BridgeError
from .worker import BatchResponse, CliWorker, MutateResult, ViewerWorker


def default_cli_workers() -> int:
    """Compute default CliWorkerPool size: min(cpu_count // 2 or 2, 8)."""
    cpu = os.cpu_count() or 0
    return min((cpu // 2) or 2, 8)


class _WorkerPool[W: (CliWorker, ViewerWorker)]:
    """Fixed-size pool checking out one persistent worker per concurrent task."""

    def __init__(self, max_workers: int, factory: Callable[[], W]) -> None:
        if max_workers < 1:
            raise ValueError(f"max_workers must be >= 1, got {max_workers}")
        self.max_workers = max_workers
        self._workers = [factory() for _ in range(max_workers)]
        self._available: queue.Queue[W] = queue.Queue(maxsize=max_workers)
        for worker in self._workers:
            self._available.put(worker)
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="rp-pool",
        )
        self._lock = threading.Lock()
        self._closed = False
        self._close_done = threading.Event()
        self._closing = False
        self._finalizer = weakref.finalize(self, self._cleanup_on_gc, self._executor, self._workers)

    @staticmethod
    def _cleanup_on_gc(executor: ThreadPoolExecutor, workers: list[W]) -> None:
        executor.shutdown(wait=False, cancel_futures=True)
        for worker in workers:
            with contextlib.suppress(Exception):
                worker.close()

    def __enter__(self) -> _WorkerPool[W]:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def close(self) -> None:
        """Shutdown the executor and close all pooled worker processes."""
        with self._lock:
            if self._closed:
                should_wait = self._closing
                done = self._close_done
                do_close = False
            else:
                self._closed = True
                self._closing = True
                should_wait = False
                done = self._close_done
                do_close = True

        if not do_close:
            if should_wait:
                done.wait()
            return

        errors: list[Exception] = []
        try:
            self._executor.shutdown(wait=True)
            for worker in self._workers:
                try:
                    worker.close()
                except Exception as exc:
                    errors.append(exc)
            self._finalizer.detach()
        finally:
            with self._lock:
                self._closing = False
            done.set()

        if errors:
            raise errors[0]

    def submit[R](self, fn: Callable[[W], R]) -> Future[R]:
        """Run `fn(worker)` on an available worker and return its Future."""

        def _run() -> R:
            worker = self._available.get()
            try:
                return fn(worker)
            finally:
                self._available.put(worker)

        with self._lock:
            if self._closed:
                raise BridgeError("worker pool has been closed")
            return self._executor.submit(_run)

    def map[T, R](self, fn: Callable[[W, T], R], items: Iterable[T]) -> list[R]:
        """Apply `fn(worker, item)` in parallel, preserving input order."""
        futures = [self.submit(lambda w, item=it: fn(w, item)) for it in items]
        return [fut.result() for fut in futures]


class CliWorkerPool(_WorkerPool[CliWorker]):
    """Parallel pool of `CliWorker` processes."""

    def __init__(
        self,
        max_workers: int | None = None,
        *,
        binary: str | Path | Sequence[str] | None = None,
        timeout_s: float = 5.0,
        max_restarts: int = 2,
        default_budget: ExecutionBudget | None = DEFAULT_BUDGET,
        repo_root: Path | None = None,
        cwd: Path | None = None,
        append_batch_args: bool = True,
    ) -> None:
        workers = default_cli_workers() if max_workers is None else max_workers
        super().__init__(
            workers,
            lambda: CliWorker(
                binary=binary,
                timeout_s=timeout_s,
                max_restarts=max_restarts,
                default_budget=default_budget,
                repo_root=repo_root,
                cwd=cwd,
                append_batch_args=append_batch_args,
            ),
        )

    def check(self, **kwargs: Any) -> Future[BatchResponse]:
        return self.submit(lambda w: w.check(**kwargs))

    def fmt(self, **kwargs: Any) -> Future[BatchResponse]:
        return self.submit(lambda w: w.fmt(**kwargs))

    def mutate(self, *args: Any, **kwargs: Any) -> Future[MutateResult]:
        return self.submit(lambda w: w.mutate(*args, **kwargs))

    def derive(self, **kwargs: Any) -> Future[BatchResponse]:
        return self.submit(lambda w: w.derive(**kwargs))

    def stats(self, **kwargs: Any) -> Future[BatchResponse]:
        return self.submit(lambda w: w.stats(**kwargs))

    def render(self, **kwargs: Any) -> Future[BatchResponse]:
        return self.submit(lambda w: w.render(**kwargs))


class ViewerWorkerPool(_WorkerPool[ViewerWorker]):
    """Parallel pool of `ViewerWorker` OpenGL contexts (default 4, range 1..8)."""

    def __init__(
        self,
        max_workers: int = 4,
        *,
        binary: str | Path | Sequence[str] | None = None,
        timeout_s: float = 10.0,
        contact_sheet_timeout_s: float = 15.0,
        silhouette_timeout_s: float = 3.0,
        max_restarts: int = 2,
        default_budget: ExecutionBudget | None = DEFAULT_BUDGET,
        repo_root: Path | None = None,
        cwd: Path | None = None,
        append_batch_args: bool = True,
    ) -> None:
        if not 1 <= max_workers <= 8:
            raise ValueError(f"ViewerWorkerPool max_workers must be in 1..8, got {max_workers}")
        super().__init__(
            max_workers,
            lambda: ViewerWorker(
                binary=binary,
                timeout_s=timeout_s,
                contact_sheet_timeout_s=contact_sheet_timeout_s,
                silhouette_timeout_s=silhouette_timeout_s,
                max_restarts=max_restarts,
                default_budget=default_budget,
                repo_root=repo_root,
                cwd=cwd,
                append_batch_args=append_batch_args,
            ),
        )

    def load_and_silhouette(
        self, **kwargs: Any
    ) -> Future[tuple[BatchResponse, BatchResponse | None]]:
        return self.submit(lambda w: w.load_and_silhouette(**kwargs))

    def load_and_contact_sheet(
        self, **kwargs: Any
    ) -> Future[tuple[BatchResponse, BatchResponse | None]]:
        return self.submit(lambda w: w.load_and_contact_sheet(**kwargs))

    def load_and_snapshot(
        self, **kwargs: Any
    ) -> Future[tuple[BatchResponse, BatchResponse | None]]:
        return self.submit(lambda w: w.load_and_snapshot(**kwargs))
