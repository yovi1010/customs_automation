"""Bounded asynchronous OCR work queue with reviewable per-file state."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass

from customs_assistant.batch.sse_events import (
    OcrExecutionStatus,
    OcrFileExecutionState,
)

OcrOperation = Callable[[], Awaitable[str]]
OcrStateCallback = Callable[[OcrFileExecutionState], None]


class OcrTerminalFailureError(RuntimeError):
    """Raised when bounded OCR work exhausts retries or times out.

    Args:
        error_category: Safe exception class name or timeout label.
        timed_out: Whether the last attempt hit the per-file timeout.
    """

    def __init__(self, error_category: str, *, timed_out: bool = False) -> None:
        super().__init__(
            "OCR timed out." if timed_out else "OCR verification requires manual review."
        )
        self.error_category = error_category or ("timeout" if timed_out else "failed")
        self.timed_out = timed_out


class OcrNonRetryableFailureError(RuntimeError):
    """Terminal provider failure that the OCR queue must not retry."""

    def __init__(self, error_category: str) -> None:
        super().__init__("OCR verification requires manual review.")
        self.error_category = error_category or "failed"


@dataclass(frozen=True)
class OcrQueueRequest:
    """One file-scoped OCR operation submitted to the bounded queue."""

    file_id: int
    operation: OcrOperation


@dataclass(frozen=True)
class _QueuedOcrWork:
    """Internal queue item carrying its caller-visible completion future."""

    request: OcrQueueRequest
    future: asyncio.Future[str]


class BoundedOcrQueue:
    """Run OCR operations with bounded workers, queue depth, retry, and timeout."""

    def __init__(
        self,
        *,
        max_concurrency: int,
        max_queue_depth: int,
        timeout_seconds: float,
        max_attempts: int,
        retry_backoff_seconds: float,
        state_callback: OcrStateCallback,
    ) -> None:
        """Initialize one event-loop-owned queue.

        Args:
            max_concurrency: Maximum simultaneous OCR operations.
            max_queue_depth: Maximum work items waiting behind active workers.
            timeout_seconds: Per-attempt timeout.
            max_attempts: Maximum attempts per file.
            retry_backoff_seconds: Delay between attempts.
            state_callback: PII-safe state sink invoked for each transition.
        """

        self.max_concurrency = max(1, max_concurrency)
        self.max_queue_depth = max(self.max_concurrency, max_queue_depth)
        self.timeout_seconds = max(0.01, timeout_seconds)
        self.max_attempts = max(1, max_attempts)
        self.retry_backoff_seconds = max(0.0, retry_backoff_seconds)
        self._state_callback = state_callback
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[_QueuedOcrWork] = asyncio.Queue(
            maxsize=self.max_queue_depth
        )
        self._futures: dict[int, asyncio.Future[str]] = {}
        self._workers: list[asyncio.Task[None]] = []
        self._feeders: set[asyncio.Task[None]] = set()
        self._operation_tasks: dict[int, asyncio.Task[str]] = {}

    @property
    def pending_depth(self) -> int:
        """Return the number of work items waiting behind active workers."""

        return self._queue.qsize()

    def submit_many(
        self,
        requests: Iterable[OcrQueueRequest],
    ) -> dict[int, asyncio.Future[str]]:
        """Coalesce and enqueue file work without blocking the request handler."""

        self._ensure_workers()
        new_work: list[_QueuedOcrWork] = []
        submitted: dict[int, asyncio.Future[str]] = {}
        loop = asyncio.get_running_loop()
        for request in requests:
            existing = self._futures.get(request.file_id)
            if existing is not None:
                submitted[request.file_id] = existing
                continue
            future: asyncio.Future[str] = loop.create_future()
            self._futures[request.file_id] = future
            submitted[request.file_id] = future
            self._publish(
                OcrFileExecutionState(
                    file_id=request.file_id,
                    status=OcrExecutionStatus.QUEUED,
                    max_attempts=self.max_attempts,
                )
            )
            new_work.append(_QueuedOcrWork(request=request, future=future))
        if new_work:
            feeder = asyncio.create_task(self._feed(new_work))
            self._feeders.add(feeder)
            feeder.add_done_callback(self._feeders.discard)
        return submitted

    def reset(self, file_id: int) -> None:
        """Allow an explicitly requested retry after terminal failure."""

        existing = self._futures.get(file_id)
        if existing is not None and not existing.done():
            return
        self._futures.pop(file_id, None)

    def cancel(self, file_id: int) -> None:
        """Cancel caller-visible work for a deleted or reset upload."""

        if self._loop.is_closed():
            self._futures.pop(file_id, None)
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if running_loop is not self._loop:
            self._loop.call_soon_threadsafe(self._cancel_on_owner_loop, file_id)
            return
        self._cancel_on_owner_loop(file_id)

    def _cancel_on_owner_loop(self, file_id: int) -> None:
        """Cancel one future from the queue's owning event loop."""

        future = self._futures.pop(file_id, None)
        if future is not None and not future.done():
            future.cancel()
        operation_task = self._operation_tasks.pop(file_id, None)
        if operation_task is not None and not operation_task.done():
            operation_task.cancel()

    async def shutdown(self) -> None:
        """Cancel queue-owned tasks, primarily for deterministic tests."""

        for feeder in tuple(self._feeders):
            feeder.cancel()
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._feeders, *self._workers, return_exceptions=True)
        self._feeders.clear()
        self._workers.clear()

    def _ensure_workers(self) -> None:
        """Start the fixed worker pool once for this event loop."""

        if self._workers:
            return
        self._workers = [
            asyncio.create_task(self._worker())
            for _index in range(self.max_concurrency)
        ]

    async def _feed(self, work_items: list[_QueuedOcrWork]) -> None:
        """Apply queue-depth backpressure while feeding a packet."""

        for work in work_items:
            if work.future.cancelled():
                continue
            await self._queue.put(work)

    async def _worker(self) -> None:
        """Process queued files until the owning event loop shuts down."""

        while True:
            work = await self._queue.get()
            try:
                if not work.future.cancelled():
                    await self._run_with_retry(work)
            finally:
                self._queue.task_done()

    async def _run_with_retry(self, work: _QueuedOcrWork) -> None:
        """Run one file with bounded attempts and a per-attempt timeout."""

        last_error_category = ""
        timed_out = False
        for attempt in range(1, self.max_attempts + 1):
            if work.future.cancelled():
                return
            self._publish(
                OcrFileExecutionState(
                    file_id=work.request.file_id,
                    status=OcrExecutionStatus.RUNNING,
                    attempts=attempt,
                    max_attempts=self.max_attempts,
                )
            )
            operation_task = asyncio.create_task(work.request.operation())
            self._operation_tasks[work.request.file_id] = operation_task
            try:
                text = await asyncio.wait_for(
                    operation_task,
                    timeout=self.timeout_seconds,
                )
            except TimeoutError:
                timed_out = True
                last_error_category = "timeout"
            except asyncio.CancelledError:
                if work.future.cancelled():
                    return
                if not work.future.done():
                    work.future.cancel()
                raise
            except Exception as exc:
                timed_out = False
                last_error_category = exc.__class__.__name__
                if isinstance(exc, OcrNonRetryableFailureError):
                    self._publish(
                        OcrFileExecutionState(
                            file_id=work.request.file_id,
                            status=OcrExecutionStatus.FAILED,
                            attempts=attempt,
                            max_attempts=self.max_attempts,
                            error_category=exc.error_category,
                        )
                    )
                    if not work.future.done():
                        work.future.set_exception(exc)
                    return
            else:
                if work.future.cancelled():
                    return
                self._publish(
                    OcrFileExecutionState(
                        file_id=work.request.file_id,
                        status=OcrExecutionStatus.COMPLETED,
                        attempts=attempt,
                        max_attempts=self.max_attempts,
                    )
                )
                if not work.future.done():
                    work.future.set_result(text)
                return
            finally:
                if self._operation_tasks.get(work.request.file_id) is operation_task:
                    self._operation_tasks.pop(work.request.file_id, None)

            if work.future.cancelled():
                return
            if attempt < self.max_attempts:
                self._publish(
                    OcrFileExecutionState(
                        file_id=work.request.file_id,
                        status=OcrExecutionStatus.RETRYING,
                        attempts=attempt,
                        max_attempts=self.max_attempts,
                        error_category=last_error_category,
                    )
                )
                if self.retry_backoff_seconds:
                    await asyncio.sleep(self.retry_backoff_seconds)
                if work.future.cancelled():
                    return

        if work.future.cancelled():
            return
        self._publish(
            OcrFileExecutionState(
                file_id=work.request.file_id,
                status=(
                    OcrExecutionStatus.TIMED_OUT
                    if timed_out
                    else OcrExecutionStatus.FAILED
                ),
                attempts=self.max_attempts,
                max_attempts=self.max_attempts,
                error_category=last_error_category,
            )
        )
        if not work.future.done():
            work.future.set_exception(
                OcrTerminalFailureError(
                    last_error_category,
                    timed_out=timed_out,
                )
            )

    def _publish(self, state: OcrFileExecutionState) -> None:
        """Publish one immutable state snapshot to the application boundary."""

        self._state_callback(state.model_copy(deep=True))
