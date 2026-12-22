from __future__ import annotations

from typing import Any


class WeChatOperationError(RuntimeError):
    """
    Structured environment, window-state, or delivery-mode error raised across
    WeChat-MCP vision and input layers while remaining a `RuntimeError` subclass.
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


def find_wechat_operation_error(
    exc: BaseException | None,
) -> WeChatOperationError | None:
    """
    Walk `exc` and its `__cause__` / `__context__` chain to recover an underlying
    `WeChatOperationError` even when re-wrapped by intermediate error handlers.
    """
    seen: set[int] = set()
    cur = exc
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, WeChatOperationError):
            return cur
        seen.add(id(cur))
        cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__
    return None
