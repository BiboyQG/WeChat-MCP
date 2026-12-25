from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import contextvars
import threading
import time
from typing import Any, Literal


class OperationCancelledError(BaseException):
    """
    Cooperative cancellation signal raised inside synchronous WeChat worker threads.

    Inherits from `BaseException` (mirroring `asyncio.CancelledError`) so `except Exception:`
    tool boundaries never mistake a cancelled request or task for an application failure,
    while every `finally:` block still executes to restore WeChat windows and release locks.
    """


MonitorMode = Literal["noop", "inline", "grace", "task", "closed"]


class OperationMonitor:
    """
    Thread-safe bridge for cooperative cancellation and progress reporting between
    MCP async request/task lifecycles and synchronous macOS Vision/GUI worker threads.
    """

    def __init__(
        self,
        *,
        mode: MonitorMode = "inline",
        min_progress_interval_sec: float = 0.25,
        wakeup_fn: Callable[[], None] | None = None,
    ) -> None:
        now_ms = int(time.time() * 1000)
        self._lock = threading.Lock()
        self._cancel_event = threading.Event()
        self._cancel_reason: str | None = None
        self._cleanup_local = threading.local()
        self._mode: MonitorMode = mode
        self._min_interval_sec = max(0.0, float(min_progress_interval_sec))
        self._wakeup_fn = wakeup_fn
        self._task_observer: Callable[[str | None, int], None] | None = None

        self._last_emit_monotonic = 0.0
        self._last_wire_progress = 0.0
        self._has_emitted_wire = False
        self._pending_slot: tuple[float, float | None, str | None] | None = None

        self.latest_progress: float | None = None
        self.latest_total: float | None = None
        self.latest_message: str | None = None
        self.last_updated_epoch_ms: int = now_ms

    @property
    def mode(self) -> MonitorMode:
        with self._lock:
            return self._mode

    @property
    def cancel_reason(self) -> str | None:
        with self._lock:
            return self._cancel_reason

    def _cleanup_depth(self) -> int:
        return int(getattr(self._cleanup_local, "depth", 0))

    def request_cancel(self, reason: str = "Operation cancelled") -> None:
        """Signal cooperative cancellation to the bound worker thread."""
        if self._mode == "noop":
            return
        with self._lock:
            if self._cancel_reason is None:
                self._cancel_reason = reason
            self._cancel_event.set()

    def is_cancelled(self) -> bool:
        """Return True when cancellation was requested and not inside cleanup shielding."""
        if self._mode == "noop":
            return False
        if self._cleanup_depth() > 0:
            return False
        return self._cancel_event.is_set()

    @property
    def cancel_requested(self) -> bool:
        """Return True if cancellation was requested, even inside `uninterruptible_cleanup`."""
        if self._mode == "noop":
            return False
        return self._cancel_event.is_set()

    def check_cancelled(self) -> None:
        """Raise `OperationCancelledError` if cancellation was requested outside cleanup."""
        if self.is_cancelled():
            raise OperationCancelledError(self.cancel_reason or "Operation cancelled")

    @contextmanager
    def uninterruptible_cleanup(self) -> Iterator[None]:
        """Temporarily suppress `check_cancelled()` while restoring WeChat UI state in `finally`."""
        if self._mode == "noop":
            yield
            return
        prev = self._cleanup_depth()
        self._cleanup_local.depth = prev + 1
        try:
            yield
        finally:
            self._cleanup_local.depth = prev

    def report_progress(
        self,
        progress: float,
        total: float | None = None,
        message: str | None = None,
        *,
        force: bool = False,
    ) -> None:
        """
        Record operation progress from a synchronous worker thread.

        - In `"inline"` mode: coalesces into a 1-slot latest-wins buffer (enforcing
          strictly monotonic wire `progress`) and wakes the async progress pump without
          blocking the GUI thread on transport I/O.
        - In `"grace"` mode: records `latest_message` / `last_updated_epoch_ms` in memory
          without emitting `notifications/progress` so a subsequent task promotion starts
          with live status text while fast completions remain single-JSON responses.
        - In `"task"` mode: updates the bound `TaskRecord` status snapshot in O(1) memory.
        """
        if self._mode == "noop":
            return

        now_mono = time.monotonic()
        now_ms = int(time.time() * 1000)
        p_val = float(progress)
        t_val = float(total) if total is not None else None

        wakeup_fn: Callable[[], None] | None = None
        task_observer: Callable[[str | None, int], None] | None = None
        obs_msg: str | None = None
        obs_ms: int = now_ms

        with self._lock:
            self.latest_progress = p_val
            self.latest_total = t_val
            if message is not None:
                self.latest_message = message
            if now_ms > self.last_updated_epoch_ms:
                self.last_updated_epoch_ms = now_ms
            else:
                self.last_updated_epoch_ms += 1
            obs_msg = self.latest_message
            obs_ms = self.last_updated_epoch_ms

            if self._mode in ("closed", "grace"):
                return

            if self._mode == "task":
                task_observer = self._task_observer
            elif self._mode == "inline":
                is_terminal_step = t_val is not None and p_val >= t_val
                if (
                    not force
                    and self._has_emitted_wire
                    and not is_terminal_step
                    and (now_mono - self._last_emit_monotonic) < self._min_interval_sec
                ):
                    return

                if not self._has_emitted_wire:
                    wire_p = p_val
                elif p_val > self._last_wire_progress:
                    wire_p = p_val
                else:
                    wire_p = round(self._last_wire_progress + 0.001, 6)

                wire_t = (
                    max(t_val, wire_p)
                    if t_val is not None
                    else None
                )
                self._last_wire_progress = wire_p
                self._has_emitted_wire = True
                self._last_emit_monotonic = now_mono
                self._pending_slot = (wire_p, wire_t, self.latest_message)
                wakeup_fn = self._wakeup_fn

        if task_observer is not None:
            task_observer(obs_msg, obs_ms)
            return

        if wakeup_fn is not None:
            try:
                wakeup_fn()
            except BaseException:  # noqa: BLE001
                pass

    def pop_pending_progress(self) -> tuple[float, float | None, str | None] | None:
        """Atomically pop the latest coalesced inline progress event, if still in inline mode."""
        with self._lock:
            if self._mode != "inline":
                self._pending_slot = None
                return None
            item = self._pending_slot
            self._pending_slot = None
            return item

    def promote_to_task(
        self,
        observer: Callable[[str | None, int], None],
    ) -> tuple[str | None, int]:
        """
        Atomically transition from `"grace"` / `"inline"` to `"task"` mode so no
        further `notifications/progress` can be emitted on the original request stream.
        """
        with self._lock:
            self._mode = "task"
            self._pending_slot = None
            self._wakeup_fn = None
            self._task_observer = observer
            return (self.latest_message, self.last_updated_epoch_ms)

    def close(self) -> None:
        """Detach outbound hooks when an operation reaches a terminal state."""
        with self._lock:
            self._mode = "closed"
            self._pending_slot = None
            self._wakeup_fn = None
            self._task_observer = None


_NOOP_MONITOR = OperationMonitor(mode="noop")

_CURRENT_MONITOR: contextvars.ContextVar[OperationMonitor] = contextvars.ContextVar(
    "wechat_mcp_operation_monitor",
    default=_NOOP_MONITOR,
)


def current_monitor() -> OperationMonitor:
    """Return the `OperationMonitor` bound to the current task/thread, or a no-op monitor."""
    return _CURRENT_MONITOR.get()


@contextmanager
def bind_monitor(monitor: OperationMonitor) -> Iterator[OperationMonitor]:
    """Bind `monitor` into `ContextVar` for the current async task and child worker threads."""
    token = _CURRENT_MONITOR.set(monitor)
    try:
        yield monitor
    finally:
        _CURRENT_MONITOR.reset(token)


def check_cancelled() -> None:
    """Raise `OperationCancelledError` if the active MCP request or task was cancelled."""
    _CURRENT_MONITOR.get().check_cancelled()


def is_cancelled() -> bool:
    """Return True if the active MCP request or task was cancelled outside cleanup."""
    return _CURRENT_MONITOR.get().is_cancelled()


def report_progress(
    progress: float,
    total: float | None = None,
    message: str | None = None,
    *,
    force: bool = False,
) -> None:
    """Report progress to the active MCP request (`notifications/progress`) or SEP-2663 task."""
    _CURRENT_MONITOR.get().report_progress(progress, total, message, force=force)


@contextmanager
def uninterruptible_cleanup() -> Iterator[None]:
    """Shield `finally` UI-restoration steps from being interrupted by `check_cancelled()`."""
    with _CURRENT_MONITOR.get().uninterruptible_cleanup():
        yield
