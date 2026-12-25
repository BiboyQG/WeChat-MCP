from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
import contextvars
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import os
import secrets
import threading
import time
from typing import Any, Literal

import anyio
import anyio.lowlevel
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver import MCPServer, require_client_extension
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import MCP_NAME_HEADER, decode_header_value
from mcp_types import (
     CallToolRequestParams,
    CallToolResult,
    ErrorData,
    RequestParams,
)
from mcp_types import methods as _mcp_methods
from mcp_types.jsonrpc import HEADER_MISMATCH, INTERNAL_ERROR, INVALID_PARAMS
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import Field

from .logging_config import logger
from .operation_monitor import (
    OperationCancelledError,
    OperationMonitor,
    bind_monitor,
)

TASKS_EXTENSION_ID = "io.modelcontextprotocol/tasks"

TaskStatusLiteral = Literal[
    "working",
    "input_required",
    "completed",
    "failed",
    "cancelled",
]
_TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "cancelled"})
_MAX_UPDATE_ANSWER_BYTES = 64 * 1024
_MIN_TERMINAL_RETENTION_MS = 300_000


def _env_float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = float(raw.strip())
    except ValueError:
        return default
    if not (val >= minimum):
        return default
    return val


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, val)


def _iso_utc_from_ms(epoch_ms: int) -> str:
    return (
        datetime.fromtimestamp(epoch_ms / 1000.0, tz=UTC)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


class GetTaskParams(RequestParams):
    """Parameters for `tasks/get` (SEP-2663)."""

    task_id: str = Field(min_length=1)


class CancelTaskParams(RequestParams):
    """Parameters for `tasks/cancel` (SEP-2663)."""

    task_id: str = Field(min_length=1)


class UpdateTaskParams(RequestParams):
    """Parameters for `tasks/update` (SEP-2663)."""

    task_id: str = Field(min_length=1)
    input_responses: dict[str, Any]


@dataclass
class TaskRecord:
    """In-memory state machine for one SEP-2663 task."""

    task_id: str
    tool_name: str
    created_at_ms: int
    last_updated_at_ms: int
    ttl_ms: int
    poll_interval_ms: int
    monitor: OperationMonitor
    status: TaskStatusLiteral = "working"
    status_message: str | None = None
    result_payload: dict[str, Any] | None = None
    error_payload: dict[str, Any] | None = None
    input_requests: dict[str, dict[str, Any]] = field(default_factory=dict)


class _InFlightToolJob:
    """Tracks a background tool invocation before and after task promotion."""

    def __init__(
        self,
        *,
        tool_name: str,
        protocol_version: str,
        monitor: OperationMonitor,
    ) -> None:
        self.tool_name = tool_name
        self.protocol_version = protocol_version
        self.monitor = monitor
        self.done_event = asyncio.Event()
        self.lock = threading.Lock()
        self.promoted = False
        self.task_record: TaskRecord | None = None
        self.result: HandlerResult | None = None
        self.failure: BaseException | None = None
        self.future: asyncio.Task[None] | None = None


def _serialize_tool_result_for_task(
    result: HandlerResult,
    protocol_version: str,
) -> dict[str, Any]:
    if isinstance(result, CallToolResult):
        dumped = result.model_dump(by_alias=True, mode="json", exclude_none=True)
    elif hasattr(result, "model_dump"):
        dumped = result.model_dump(by_alias=True, mode="json", exclude_none=True)
    elif isinstance(result, dict):
        dumped = dict(result)
    else:
        dumped = {"content": [{"type": "text", "text": str(result)}], "isError": False}

    try:
        return _mcp_methods.serialize_server_result(
            "tools/call", protocol_version, dumped
        )
    except Exception:  # noqa: BLE001
        return dumped


class TaskManager:
    """
    Process-wide SEP-2663 task store and lifecycle coordinator.

    Supports bounded task storage, lazy TTL expiration (protecting active tasks and
    extending TTL on completion when a long scan finishes near its initial TTL),
    cooperative cancellation via `OperationMonitor`, and clean lifespan shutdown.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tasks: OrderedDict[str, TaskRecord] = OrderedDict()
        self._active_jobs: set[_InFlightToolJob] = set()
        self._shutting_down = False
        self._shutdown_inflight = 0
        self._lifespan_refs = 0

    @property
    def grace_seconds(self) -> float:
        return _env_float("WECHAT_MCP_TASK_GRACE_SECONDS", 5.0, minimum=0.0)

    @property
    def default_ttl_ms(self) -> int:
        return _env_int("WECHAT_MCP_TASK_TTL_MS", 600_000, minimum=1_000)

    @property
    def default_poll_interval_ms(self) -> int:
        return _env_int("WECHAT_MCP_TASK_POLL_INTERVAL_MS", 1_000, minimum=50)

    @property
    def max_tasks(self) -> int:
        return _env_int("WECHAT_MCP_MAX_TASKS", 128, minimum=1)

    @property
    def max_active_tasks(self) -> int:
        return _env_int("WECHAT_MCP_MAX_ACTIVE_TASKS", 16, minimum=1)

    def _sweep_expired_locked(self, now_ms: int) -> None:
        expired_ids = [
            tid
            for tid, rec in self._tasks.items()
            if rec.status in _TERMINAL_STATUSES
            and (rec.created_at_ms + rec.ttl_ms) <= now_ms
        ]
        for tid in expired_ids:
            self._tasks.pop(tid, None)

    def _describe_locked(
        self,
        rec: TaskRecord,
        *,
        result_type: Literal["task", "complete"],
        include_payload: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "resultType": result_type,
            "taskId": rec.task_id,
            "status": rec.status,
            "createdAt": _iso_utc_from_ms(rec.created_at_ms),
            "lastUpdatedAt": _iso_utc_from_ms(
                max(rec.created_at_ms, rec.last_updated_at_ms)
            ),
            "ttlMs": rec.ttl_ms,
        }
        if rec.status not in _TERMINAL_STATUSES:
            payload["pollIntervalMs"] = rec.poll_interval_ms
        if rec.status_message:
            payload["statusMessage"] = rec.status_message
        if include_payload:
            if rec.status == "input_required":
                payload["inputRequests"] = dict(rec.input_requests)
            elif rec.status == "completed" and rec.result_payload is not None:
                payload["result"] = rec.result_payload
            elif rec.status == "failed" and rec.error_payload is not None:
                payload["error"] = rec.error_payload
        return payload

    def spawn_job(
        self,
        *,
        tool_name: str,
        protocol_version: str,
        monitor: OperationMonitor,
        coro_factory: Callable[[], Any],
    ) -> _InFlightToolJob:
        job = _InFlightToolJob(
            tool_name=tool_name,
            protocol_version=protocol_version,
            monitor=monitor,
        )
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._shutting_down:
                raise MCPError(
                    code=INTERNAL_ERROR,
                    message="Server is shutting down and cannot accept new tool tasks",
                )
            max_active = self.max_active_tasks
            active_working = sum(
                1 for r in self._tasks.values() if r.status not in _TERMINAL_STATUSES
            )
            if len(self._active_jobs) >= max_active or active_working >= max_active:
                raise MCPError(
                    code=INTERNAL_ERROR,
                    message=(
                        f"Maximum concurrent background tasks ({max_active}) "
                        "reached; wait for active tasks to finish or cancel them."
                    ),
                )
            self._active_jobs.add(job)

        async def _runner() -> None:
            try:
                with bind_monitor(monitor):
                    res = await coro_factory()
                self._complete_job_success(job, res)
            except BaseException as exc:
                self._complete_job_failure(job, exc)
            finally:
                monitor.close()
                with self._lock:
                    self._active_jobs.discard(job)
                job.done_event.set()

        try:
            # Run in a fresh ContextVar map so any enclosing per-request AnyIO
            # CancelScope cannot abort the background task once CreateTaskResult returns.
            job.future = contextvars.Context().run(loop.create_task, _runner())
        except BaseException:
            with self._lock:
                self._active_jobs.discard(job)
            raise
        return job

    def promote_job(self, job: _InFlightToolJob) -> dict[str, Any] | None:
        """
        Atomically promote `job` to a stored SEP-2663 `TaskRecord` and return its
        `CreateTaskResult` wire dict, or `None` if `job` already finished just in time.
        """
        now_ms = int(time.time() * 1000)
        with self._lock, job.lock:
            if job.done_event.is_set() or job.result is not None or job.failure is not None:
                return None
            if self._shutting_down:
                job.monitor.request_cancel("Server shutting down")
                raise MCPError(
                    code=INTERNAL_ERROR,
                    message="Server is shutting down and cannot promote new tasks",
                )

            self._sweep_expired_locked(now_ms)
            max_active = self.max_active_tasks
            active_working = sum(
                1 for r in self._tasks.values() if r.status not in _TERMINAL_STATUSES
            )
            if active_working >= max_active:
                job.monitor.request_cancel("Active task capacity exceeded")
                raise MCPError(
                    code=INTERNAL_ERROR,
                    message=(
                        f"Maximum concurrent background tasks ({max_active}) "
                        "reached; wait for active tasks to finish or cancel them."
                    ),
                )
            max_cap = self.max_tasks
            if len(self._tasks) >= max_cap:
                for tid, rec in list(self._tasks.items()):
                    if rec.status in _TERMINAL_STATUSES:
                        self._tasks.pop(tid, None)
                        if len(self._tasks) < max_cap:
                            break
            if len(self._tasks) >= max_cap:
                job.monitor.request_cancel("Task store capacity exceeded")
                raise MCPError(
                    code=INTERNAL_ERROR,
                    message=f"Server task capacity ({max_cap}) reached",
                )

            task_id = secrets.token_urlsafe(24)
            while task_id in self._tasks:
                task_id = secrets.token_urlsafe(24)

            ttl_ms = self.default_ttl_ms
            poll_ms = self.default_poll_interval_ms
            record = TaskRecord(
                task_id=task_id,
                tool_name=job.tool_name,
                created_at_ms=now_ms,
                last_updated_at_ms=now_ms,
                ttl_ms=ttl_ms,
                poll_interval_ms=poll_ms,
                monitor=job.monitor,
                status="working",
            )

            def _on_progress(msg: str | None, updated_ms: int) -> None:
                with self._lock:
                    if record.status not in _TERMINAL_STATUSES:
                        if msg is not None:
                            record.status_message = msg
                        record.last_updated_at_ms = max(
                            record.last_updated_at_ms, updated_ms
                        )

            latest_msg, latest_ms = job.monitor.promote_to_task(_on_progress)
            record.status_message = (
                latest_msg or f"Running {job.tool_name} in background..."
            )
            record.last_updated_at_ms = max(now_ms, latest_ms)

            job.promoted = True
            job.task_record = record
            self._tasks[task_id] = record
            return self._describe_locked(
                record,
                result_type="task",
                include_payload=False,
            )

    def _ensure_terminal_retention_locked(self, rec: TaskRecord, now_ms: int) -> None:
        min_keep = min(rec.ttl_ms, _MIN_TERMINAL_RETENTION_MS)
        needed_ttl = (now_ms - rec.created_at_ms) + min_keep
        if needed_ttl > rec.ttl_ms:
            rec.ttl_ms = needed_ttl

    def _complete_job_success(self, job: _InFlightToolJob, result: HandlerResult) -> None:
        now_ms = int(time.time() * 1000)
        with self._lock, job.lock:
            job.result = result
            rec = job.task_record
            if rec is None:
                return
            serialized = _serialize_tool_result_for_task(result, job.protocol_version)
            rec.status = "completed"
            rec.result_payload = serialized
            rec.status_message = (
                "Completed with tool error"
                if serialized.get("isError") is True
                else "Completed"
            )
            rec.last_updated_at_ms = max(rec.last_updated_at_ms + 1, now_ms)
            self._ensure_terminal_retention_locked(rec, now_ms)

    def _complete_job_failure(self, job: _InFlightToolJob, exc: BaseException) -> None:
        now_ms = int(time.time() * 1000)
        with self._lock, job.lock:
            job.failure = exc
            rec = job.task_record
            if rec is None:
                return
            if isinstance(exc, OperationCancelledError) or job.monitor.cancel_requested:
                rec.status = "cancelled"
                rec.status_message = str(exc) or "Cancelled by client"
            elif isinstance(exc, MCPError):
                rec.status = "failed"
                err_dict = exc.error.model_dump(
                    by_alias=True, mode="json", exclude_none=True
                )
                rec.error_payload = err_dict
                rec.status_message = exc.error.message
            else:
                logger.exception(
                    "Background task %s (%s) raised unexpected protocol failure",
                    rec.task_id,
                    rec.tool_name,
                    exc_info=exc,
                )
                rec.status = "failed"
                rec.error_payload = ErrorData(
                    code=INTERNAL_ERROR,
                    message="Internal server error",
                ).model_dump(by_alias=True, mode="json", exclude_none=True)
                rec.status_message = "Internal server error"
            rec.last_updated_at_ms = max(rec.last_updated_at_ms + 1, now_ms)
            self._ensure_terminal_retention_locked(rec, now_ms)

    def _find_locked(self, task_id: str, now_ms: int) -> TaskRecord:
        self._sweep_expired_locked(now_ms)
        rec = self._tasks.get(task_id)
        if rec is None:
            raise MCPError(
                code=INVALID_PARAMS,
                message=f"Unknown or expired taskId: {task_id!r}",
            )
        return rec

    def get_task(self, task_id: str) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        with self._lock:
            rec = self._find_locked(task_id, now_ms)
            return self._describe_locked(
                rec,
                result_type="complete",
                include_payload=True,
            )

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        now_ms = int(time.time() * 1000)
        with self._lock:
            rec = self._find_locked(task_id, now_ms)
            should_signal = rec.status not in _TERMINAL_STATUSES
            monitor = rec.monitor
        if should_signal:
            monitor.request_cancel("Cancelled via tasks/cancel")
        return {}

    def update_task(self, task_id: str, input_responses: dict[str, Any]) -> dict[str, Any]:
        encoded_len = len(
            json.dumps(input_responses, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        if encoded_len > _MAX_UPDATE_ANSWER_BYTES:
            raise MCPError(
                code=INVALID_PARAMS,
                message=(
                    f"tasks/update inputResponses size ({encoded_len} bytes) exceeds "
                    f"{_MAX_UPDATE_ANSWER_BYTES}-byte limit"
                ),
            )
        now_ms = int(time.time() * 1000)
        with self._lock:
            rec = self._find_locked(task_id, now_ms)
            if rec.status == "input_required" and rec.input_requests:
                for key in list(input_responses):
                    rec.input_requests.pop(key, None)
                if not rec.input_requests:
                    rec.status = "working"
                    rec.last_updated_at_ms = max(rec.last_updated_at_ms + 1, now_ms)
        return {}

    def clear_for_tests(self) -> None:
        with self._lock:
            self._tasks.clear()

    def enter_lifespan(self) -> None:
        with self._lock:
            self._lifespan_refs += 1
            self._shutting_down = False

    def exit_lifespan(self) -> bool:
        """Decrement active lifespan count and return True when the last scope exited."""
        with self._lock:
            self._lifespan_refs = max(0, self._lifespan_refs - 1)
            return self._lifespan_refs == 0

    async def shutdown(self, timeout_sec: float = 3.0) -> None:
        with self._lock:
            if self._lifespan_refs > 0:
                return
            self._shutdown_inflight += 1
            self._shutting_down = True
            active = list(self._active_jobs)
            stale_task_ids = list(self._tasks)
            for rec in self._tasks.values():
                if rec.status not in _TERMINAL_STATUSES:
                    rec.monitor.request_cancel("Server shutting down")
        try:
            for job in active:
                job.monitor.request_cancel("Server shutting down")

            futures = [job.future for job in active if job.future is not None]
            if futures:
                with anyio.move_on_after(timeout_sec, shield=True):
                    await asyncio.gather(*futures, return_exceptions=True)
                for fut in futures:
                    if not fut.done():
                        fut.cancel()
        finally:
            with self._lock:
                self._shutdown_inflight = max(0, self._shutdown_inflight - 1)
                self._active_jobs.difference_update(active)
                for tid in stale_task_ids:
                    self._tasks.pop(tid, None)
                for job in active:
                    if job.task_record is not None:
                        self._tasks.pop(job.task_record.task_id, None)
                if self._shutdown_inflight == 0 or self._lifespan_refs > 0:
                    self._shutting_down = False


def _request_cancel_event(ctx: ServerRequestContext[Any, Any]) -> anyio.Event | None:
    outbound = getattr(ctx.session, "_request_outbound", None)
    ev = getattr(outbound, "cancel_requested", None)
    return ev if isinstance(ev, anyio.Event) else None


def _request_headers(ctx: ServerRequestContext[Any, Any]) -> Any | None:
    outbound = getattr(ctx.session, "_request_outbound", None)
    transport = getattr(outbound, "transport", None)
    if transport is not None:
        if getattr(transport, "kind", None) == "streamable-http":
            return getattr(transport, "headers", None)
        return None
    req = ctx.request
    return getattr(req, "headers", None)


def _validate_task_routing_headers(
    ctx: ServerRequestContext[Any, Any],
    task_id: Any,
) -> None:
    headers = _request_headers(ctx)
    if headers is None or task_id is None:
        return
    decoded = decode_header_value(headers.get(MCP_NAME_HEADER))
    if decoded != task_id:
        raise MCPError(
            code=HEADER_MISMATCH,
            message=f"{MCP_NAME_HEADER} header does not match the request body's 'taskId' parameter",
        )


def _client_declared_tasks(ctx: ServerRequestContext[Any, Any]) -> bool:
    if ctx.protocol_version not in MODERN_PROTOCOL_VERSIONS:
        return False
    caps = ctx.session.client_capabilities
    exts = caps.extensions if caps is not None else None
    return bool(exts and TASKS_EXTENSION_ID in exts)


class WeChatTasksExtension(Extension):
    """
    Official MCP Tasks extension (`io.modelcontextprotocol/tasks`, SEP-2663)
    combined with request-scoped `notifications/progress` and cooperative
    cancellation across all WeChat tools.
    """

    identifier = TASKS_EXTENSION_ID

    def __init__(self, manager: TaskManager | None = None) -> None:
        self.manager = manager or TaskManager()

    def methods(self) -> tuple[MethodBinding, ...]:
        modern = frozenset(MODERN_PROTOCOL_VERSIONS)
        return (
            MethodBinding(
                method="tasks/get",
                params_type=GetTaskParams,
                handler=self._handle_tasks_get,
                protocol_versions=modern,
            ),
            MethodBinding(
                method="tasks/cancel",
                params_type=CancelTaskParams,
                handler=self._handle_tasks_cancel,
                protocol_versions=modern,
            ),
            MethodBinding(
                method="tasks/update",
                params_type=UpdateTaskParams,
                handler=self._handle_tasks_update,
                protocol_versions=modern,
            ),
        )

    async def _handle_tasks_get(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: GetTaskParams,
    ) -> dict[str, Any]:
        _validate_task_routing_headers(ctx, params.task_id)
        require_client_extension(ctx, TASKS_EXTENSION_ID)
        return self.manager.get_task(params.task_id)

    async def _handle_tasks_cancel(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: CancelTaskParams,
    ) -> dict[str, Any]:
        _validate_task_routing_headers(ctx, params.task_id)
        require_client_extension(ctx, TASKS_EXTENSION_ID)
        return self.manager.cancel_task(params.task_id)

    async def _handle_tasks_update(
        self,
        ctx: ServerRequestContext[Any, Any],
        params: UpdateTaskParams,
    ) -> dict[str, Any]:
        _validate_task_routing_headers(ctx, params.task_id)
        require_client_extension(ctx, TASKS_EXTENSION_ID)
        return self.manager.update_task(params.task_id, params.input_responses)

    async def subscriptions_middleware(
        self,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        """
        Enforce SEP-2663 Streamable HTTP `Mcp-Name` routing header validation ahead of
        params validation on `tasks/*` and capability declaration (`-32021`) when a
        `2026-07-28` client requests `notifications.taskIds` on `subscriptions/listen`.
        """
        if ctx.protocol_version in MODERN_PROTOCOL_VERSIONS and isinstance(
            ctx.params, dict
        ):
            if ctx.method in ("tasks/get", "tasks/cancel", "tasks/update"):
                _validate_task_routing_headers(ctx, ctx.params.get("taskId"))
            elif ctx.method == "subscriptions/listen":
                notifications = ctx.params.get("notifications")
                if isinstance(notifications, dict) and "taskIds" in notifications:
                    require_client_extension(ctx, TASKS_EXTENSION_ID)
                    task_ids = notifications["taskIds"]
                    if not isinstance(task_ids, list) or not all(
                        isinstance(item, str) for item in task_ids
                    ):
                        raise MCPError(
                            code=INVALID_PARAMS,
                            message="notifications.taskIds must be an array of strings",
                        )
        return await call_next(ctx)

    async def intercept_tool_call(
        self,
        params: CallToolRequestParams,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        if _client_declared_tasks(ctx):
            return await self._run_task_capable_tool_call(params, ctx, call_next)
        return await self._run_inline_tool_call(ctx, call_next)

    async def _run_inline_tool_call(
        self,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        loop = asyncio.get_running_loop()
        wakeup_event = asyncio.Event()
        monitor = OperationMonitor(
            mode="inline",
            wakeup_fn=lambda: loop.call_soon_threadsafe(wakeup_event.set),
        )
        cancel_event = _request_cancel_event(ctx)
        finished = False

        async def _flush_pending() -> None:
            while (item := monitor.pop_pending_progress()) is not None:
                prog, tot, msg = item
                try:
                    await ctx.session.report_progress(prog, tot, msg)
                except BaseException:  # noqa: BLE001
                    return

        async def _progress_pump() -> None:
            while not finished:
                await wakeup_event.wait()
                wakeup_event.clear()
                await _flush_pending()

        async def _cancel_watcher() -> None:
            try:
                if cancel_event is not None:
                    await cancel_event.wait()
                    if not finished:
                        monitor.request_cancel("Client cancelled request")
                else:
                    await anyio.sleep_forever()
            except anyio.get_cancelled_exc_class():
                if not finished:
                    monitor.request_cancel("Client disconnected or cancelled request")
                raise

        cancelled_exc: OperationCancelledError | None = None
        result: HandlerResult | None = None
        async with anyio.create_task_group() as tg:
            tg.start_soon(_progress_pump)
            tg.start_soon(_cancel_watcher)
            try:
                with bind_monitor(monitor):
                    result = await call_next(ctx)
                finished = True
                await _flush_pending()
            except OperationCancelledError as exc:
                cancelled_exc = exc
            finally:
                finished = True
                monitor.close()
                wakeup_event.set()
                tg.cancel_scope.cancel()

        if cancelled_exc is not None:
            await anyio.lowlevel.checkpoint()
            if cancel_event is not None and cancel_event.is_set():
                return CallToolResult(content=[], is_error=True)
            raise MCPError(
                code=INTERNAL_ERROR,
                message=str(cancelled_exc) or "Operation cancelled",
            ) from None
        assert result is not None
        return result

    async def _run_task_capable_tool_call(
        self,
        params: CallToolRequestParams,
        ctx: ServerRequestContext[Any, Any],
        call_next: CallNext,
    ) -> HandlerResult:
        monitor = OperationMonitor(mode="grace")
        job = self.manager.spawn_job(
            tool_name=params.name,
            protocol_version=ctx.protocol_version,
            monitor=monitor,
            coro_factory=lambda: call_next(ctx),
        )
        grace_sec = self.manager.grace_seconds
        cancel_event = _request_cancel_event(ctx)

        if grace_sec > 0.0:
            grace_settled = False
            try:
                async with anyio.create_task_group() as tg:
                    async def _watch_inbound_cancel() -> None:
                        try:
                            if cancel_event is not None:
                                await cancel_event.wait()
                                if not grace_settled and not job.promoted:
                                    monitor.request_cancel("Client cancelled request")
                                    tg.cancel_scope.cancel()
                            else:
                                await anyio.sleep_forever()
                        except anyio.get_cancelled_exc_class():
                            if not grace_settled and not job.promoted and not job.done_event.is_set():
                                if cancel_event is not None and cancel_event.is_set():
                                    monitor.request_cancel("Client cancelled request")
                            raise

                    tg.start_soon(_watch_inbound_cancel)
                    try:
                        with anyio.move_on_after(grace_sec):
                            await job.done_event.wait()
                    finally:
                        grace_settled = True
                        tg.cancel_scope.cancel()
            except anyio.get_cancelled_exc_class():
                if not job.promoted:
                    monitor.request_cancel("Client disconnected before task creation")
                    if job.future is not None:
                        with anyio.move_on_after(2.0, shield=True):
                            await asyncio.gather(job.future, return_exceptions=True)
                raise

        if not job.done_event.is_set():
            if cancel_event is not None and cancel_event.is_set():
                monitor.request_cancel("Client cancelled request")
                if job.future is not None:
                    with anyio.move_on_after(2.0, shield=True):
                        await asyncio.gather(job.future, return_exceptions=True)
                await anyio.lowlevel.checkpoint()
                return CallToolResult(content=[], is_error=True)

            created_task = self.manager.promote_job(job)
            if created_task is not None:
                return created_task

        await job.done_event.wait()
        if job.failure is not None:
            if isinstance(job.failure, OperationCancelledError):
                await anyio.lowlevel.checkpoint()
                if cancel_event is not None and cancel_event.is_set():
                    return CallToolResult(content=[], is_error=True)
                raise MCPError(
                    code=INTERNAL_ERROR,
                    message=str(job.failure) or "Operation cancelled",
                ) from None
            raise job.failure
        assert job.result is not None
        return job.result


@asynccontextmanager
async def make_tasks_lifespan(
    extension: WeChatTasksExtension,
) -> AsyncIterator[None]:
    """
    Reference-counted server lifespan hook so multi-connection transports (such as SSE,
    which enters `Server.run` per connection) only shut down `TaskManager` when the last
    active server scope exits.
    """
    extension.manager.enter_lifespan()
    try:
        yield
    finally:
        if extension.manager.exit_lifespan():
            await extension.manager.shutdown()


def build_tasks_lifespan(
    extension: WeChatTasksExtension,
) -> Callable[[MCPServer[None]], AsyncIterator[None]]:
    @asynccontextmanager
    async def _lifespan(_server: MCPServer[None]) -> AsyncIterator[None]:
        async with make_tasks_lifespan(extension):
            yield

    return _lifespan
