from __future__ import annotations

from typing import Any


class StructuredRuntimeError(RuntimeError):
    """
    Base `RuntimeError` carrying a structured `error_code`, `hint`, and `extra`
    metadata for deterministic MCP error serialization when uncaught.
    """

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        hint: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.hint = hint
        self.extra: dict[str, Any] = dict(extra) if extra else {}

    def __str__(self) -> str:
        return self.message

    def to_error_fields(self) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        if self.hint:
            fields["hint"] = self.hint
        if self.extra:
            fields.update(self.extra)
        fields.pop("ok", None)
        fields.pop("error_code", None)
        fields.pop("error", None)
        return fields


class WeChatOperationError(StructuredRuntimeError):
    """
    Non-retriable environment, permission, or focus-state error raised across
    WeChat-MCP vision and input layers while remaining a `RuntimeError` subclass.
    """


class WindowCaptureError(StructuredRuntimeError):
    """
    Retriable per-window capture failure (`RuntimeError` subclass, intentionally
    separate from `WeChatOperationError` so transient popup retry loops and domain
    wrappers preserve their recovery semantics while uncaught failures serialize
    as `error_code="window_capture_failed"`).
    """

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "window_capture_failed",
        hint: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(error_code, message, hint=hint, extra=extra)


class SearchPopupUnavailableError(StructuredRuntimeError):
    """
    Global search popup discovery failure (`RuntimeError` subclass, separate from
    `WeChatOperationError` so internal probe/fallback callers preserve `RuntimeError`
    recovery while uncaught failures serialize as `error_code="search_window_unavailable"`).
    """

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "search_window_unavailable",
        hint: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(error_code, message, hint=hint, extra=extra)


def find_wechat_operation_error(
    exc: BaseException | None,
) -> WeChatOperationError | None:
    """
    Walk `exc` and its `__cause__` / `__context__` chain to recover an underlying
    non-retriable `WeChatOperationError` even when re-wrapped by intermediate handlers.
    """
    seen: set[int] = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, WeChatOperationError):
            return cur
        seen.add(id(cur))
        cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__
    return None


def find_structured_runtime_error(
    exc: BaseException | None,
) -> StructuredRuntimeError | None:
    """
    Walk `exc` and its `__cause__` / `__context__` chain to recover any
    `StructuredRuntimeError` (including `WindowCaptureError` and
    `SearchPopupUnavailableError`) at top-level uncaught MCP error boundaries.
    """
    op_err = find_wechat_operation_error(exc)
    if op_err is not None:
        return op_err
    seen: set[int] = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, StructuredRuntimeError):
            return cur
        seen.add(id(cur))
        cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__
    return None
