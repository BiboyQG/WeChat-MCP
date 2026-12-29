from __future__ import annotations

import argparse
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
import logging
import threading
import time
from typing import Any, Callable, Iterator, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .add_contact_by_wechat_id_utils import (
    add_contact_by_wechat_id as _add_contact_by_wechat_id,
)
from .chat_title_utils import (
    format_non_chat_folder_error,
    is_sidebar_aggregator_name,
)
from .download_chat_media_utils import (
    MediaDownloadError,
    download_chat_media_from_open_chat,
    validate_media_download_arguments,
)
from .edit_chat_info_utils import (
    ChatInfoEditError,
    edit_contact_info as _edit_contact_info,
    edit_group_chat_info as _edit_group_chat_info,
)
from .fetch_messages_by_chat_utils import (
    fetch_messages_page,
    invalidate_pagination_cache,
)
from .forward_message_by_chat_utils import (
    ForwardMessageError,
    dismiss_stale_session_pickers,
    forward_message_from_open_chat,
    validate_forward_arguments,
)
from .get_chat_info_utils import get_chat_info_for_open_chat
from .logging_config import logger
from .moments_vision import (
    MomentsError,
    validate_interact_moment_arguments,
    validate_read_moments_arguments,
)
from .moments_workflow import (
    interact_moment_workflow,
    read_moments_workflow,
)
from .operation_monitor import check_cancelled, report_progress
from .publish_moment_utils import publish_moment as _publish_moment
from .read_chat_link_utils import (
    ChatLinkError,
    read_chat_link_from_open_chat,
    validate_read_chat_link_arguments,
)
from .reply_to_messages_by_chat_utils import (
    FileSendError,
    QuoteReplyError,
    ensure_composer_ready_for_files,
    send_files,
    send_messages,
    send_quoted_messages,
    validate_reply_file_paths,
)
from .search_chat_history_utils import (
    HistoryCategory,
    SearchChatHistoryError,
    search_chat_history_workflow,
    validate_search_chat_history_arguments,
)
from .search_chat_messages_utils import (
    SearchChatMessagesError,
    search_chat_messages_workflow,
    validate_search_chat_messages_arguments,
)
from .tasks_extension import WeChatTasksExtension, build_tasks_lifespan
from .wechat_accessibility import (
    can_reuse_open_chat,
    get_current_chat_name,
    inspect_recent_chats,
    is_same_chat_name,
    matches_emoji_ocr_chat_title,
    open_chat_for_contact,
    wechat_turn_cache,
)
from .chat_history_dates import parse_iso_date_arg
from .wechat_errors import (
    find_structured_runtime_error,
    find_wechat_operation_error,
)

try:
    _PACKAGE_VERSION = version("wechat-mcp-server")
except PackageNotFoundError:
    _PACKAGE_VERSION = "2026.12.28.1"

_SERVER_INSTRUCTIONS = (
    "Automate WeChat for Mac via native Vision OCR and synthetic input. "
    "Recommended agent workflow: "
    "(1) Call list_recent_chats(limit=..., unread_only=..., offset=0, last_active_on=...) for inbox triage "
    "(unread red badges/counts, `mentioned_me`, `has_draft`, raw `time`, normalized ISO `last_message_date` / "
    "`last_message_at`, `time_status` in `'parsed' | 'unparsed' | 'empty_in_ui'`, and message previews "
    "without clicking or clearing unread state), or pass `last_active_on='YYYY-MM-DD'` to filter sessions "
    "whose latest cached sidebar activity matches that date (note: sidebar timestamps reflect ONLY each "
    "chat's latest cached summary, and `'empty_in_ui'` sessions lack a cached sidebar timestamp — use "
    "per-chat `search_chat_history` when checking whether a chat had earlier messages on a historical date). "
    "(2) Call search_chat_messages(query, chat_name=..., limit=..., offset=0, max_chats=...) to search "
    "WeChat's local full-text chat history across all chats or within one chat without switching the main "
    "chat pane or clearing unread badges (`newest_first`), and call search_chat_history(chat_name=..., "
    "category='all' | 'files' | 'media' | 'links' | 'music' | 'mini_programs' | 'channels', query=..., "
    "date_from='YYYY-MM-DD', date_to='YYYY-MM-DD', limit=..., offset=0) when filtering a chat's history "
    "by date range (including single-day message digests without a keyword, ordered `oldest_first`) or "
    "by content category (`files`, `media`, `links`, `music`, `mini_programs`, `channels`, ordered `newest_first`). "
    "(3) Call fetch_messages_by_chat(chat_name, limit=..., offset=0) before replying or when surrounding "
    "chronological context is needed (messages preceded by a canvas timestamp divider carry sparse `time`, "
    "group OTHER messages carry sparse `sender_name` when group nicknames "
    "are visible, forwarded 'Chat History' / '聊天记录' bundles are expanded automatically into "
    "`forwarded_messages` by default, and voice bubbles are natively transcribed via WeChat 'Audio to Text' / "
    "'语音转文字' into `text` with sparse `is_voice=True`, `voice_transcribed`, and `voice_duration_sec` "
    "without playing audio out loud — pass expand_forwarded=False or transcribe_voice=False during quick "
    "multi-chat triage or when unread voice red dots must remain untouched); "
    "if more older context is needed and has_more is true, call again with offset=next_offset so newer "
    "messages already in context are not duplicated. "
    "(4) When error_code is 'chat_not_found', pick an exact display name from candidates (or ask the user to "
    "disambiguate) instead of guessing. "
    "(5) Keep replies natural for instant messaging (no surrounding quotes or speaker prefixes); pass a "
    "list[str] to reply_to_messages_by_chat when sending multiple short bubbles in one turn, pass "
    "file_paths (1..9 local file/image paths) when sending images, PDFs, documents, or archives, and set "
    "quote_message (with optional quote_sender / quote_occurrence) when quoting a specific earlier message. "
    "(6) Use download_chat_media(chat_name, query=..., media_type=..., occurrence=..., "
    "forwarded_query=..., sub_index=...) to save an image bubble or file card from a chat or "
    "inside a forwarded 'Chat History' bundle to a local directory so multimodal agents or local "
    "tools can inspect images, PDFs, or documents directly, and use read_chat_link(chat_name, "
    "query=..., forwarded_query=..., sub_index=..., include_content=True) to extract the full "
    "http(s) URL and rendered article text from a rich link share card in a chat or forwarded bundle. "
    "(7) Use forward_message_by_chat(to_chat_name, from_chat_name=..., query=..., message_type=..., "
    "leave_message=..., confirm_forward=False) to forward a text bubble, image, video, file card, or "
    "share/forwarded-history card to 1..9 target chats natively without re-downloading; always run "
    "with `confirm_forward=False` first to dry-run-verify the matched message and target recipients "
    "(unless the user already explicitly confirmed the exact message and recipients), then re-call "
    "with `confirm_forward=True`. "
    "(8) Use get_chat_info(chat_name) for read-only contact/group metadata (member count, group notice, "
    "group remark, my alias, visible members, or contact WeChat ID/nickname/remark/description/tags), "
    "edit_contact_info (remark / description) for 1-on-1 contacts, and edit_group_chat_info "
    "(local group_remark / my_alias_in_group) for groups; after changing a remark, use the returned "
    "`chat_name` for subsequent calls. "
    "(9) Use read_moments(chat_name=..., scope='timeline' | 'contact' | 'self', limit=10, offset=0, "
    "include_interactions=True) to browse the global Moments timeline (`chat_name=None`), a specific "
    "1-on-1 contact's Moments album (`chat_name='...'`), or the user's own Moments album (`scope='self'`) "
    "in `newest_first` order with `offset=next_offset` pagination (pass `include_interactions=False` for "
    "faster album index scans when likes/comments are not needed). Use interact_moment(action='like' | "
    "'unlike' | 'comment' | 'reply_comment', chat_name=..., scope=..., query=..., author=..., "
    "comment_text=..., reply_to_author=..., reply_to_query=..., comment_index=..., confirm=False) to "
    "like/unlike, comment, or reply to another user's comment — always run with `confirm=False` first "
    "to dry-run-verify `matched_moment` (and `already_liked` / `matched_comment`) before re-calling with "
    "`confirm=True`, and use publish_moment(content=..., media_paths=..., publish=False) to draft or "
    "publish new Moments posts. "
    "Note: All WeChat tools share a single physical macOS WeChat GUI process and execute in strict FIFO "
    "order on the server; issue multi-chat batch queries sequentially rather than concurrently so queued "
    "wait times do not hit client-side request timeouts."
)

_TASKS_EXTENSION = WeChatTasksExtension()

mcp = MCPServer(
    "WeChat Helper MCP Server",
    version=_PACKAGE_VERSION,
    instructions=_SERVER_INSTRUCTIONS,
    extensions=[_TASKS_EXTENSION],
    middleware=[_TASKS_EXTENSION.subscriptions_middleware],
    lifespan=build_tasks_lifespan(_TASKS_EXTENSION),
)


@dataclass(eq=False, slots=True)
class _GuiLockWaiter:
    tid: int
    event: threading.Event
    granted: bool = False
    cancelled: bool = False


class _FairReentrantLock:
    """
    Strictly FIFO, baton-passing re-entrant lock for WeChat GUI serialization.

    Eliminates LIFO lock barging and waiter starvation under concurrent MCP tool pools
    while preserving `threading.RLock` context-manager/acquire/release semantics and
    persistent-slot cooperative cancellation while queued.
    """

    def __init__(self) -> None:
        self._mutex = threading.Lock()
        self._owner: int | None = None
        self._count = 0
        self._waiters: deque[_GuiLockWaiter] = deque()

    def _release_locked(self) -> None:
        while self._waiters:
            nxt = self._waiters.popleft()
            if nxt.cancelled:
                continue
            self._owner = nxt.tid
            self._count = 1
            nxt.granted = True
            nxt.event.set()
            return
        self._owner = None
        self._count = 0

    def acquire(self, blocking: bool = True, timeout: float = -1.0) -> bool:
        if not blocking and timeout != -1.0:
            raise ValueError("can't specify a timeout for a non-blocking acquire")
        if blocking and timeout < 0.0 and timeout != -1.0:
            raise ValueError("timeout value must be a non-negative number")

        tid = threading.get_ident()
        with self._mutex:
            if self._owner == tid:
                self._count += 1
                return True
            if self._owner is None and not self._waiters:
                self._owner = tid
                self._count = 1
                return True
            if not blocking or timeout == 0.0:
                return False
            waiter = _GuiLockWaiter(tid=tid, event=threading.Event())
            self._waiters.append(waiter)

        wait_timeout: float | None = None if timeout < 0.0 else float(timeout)
        try:
            if waiter.event.wait(wait_timeout):
                return True
            with self._mutex:
                if waiter.granted:
                    return True
                waiter.cancelled = True
                try:
                    self._waiters.remove(waiter)
                except ValueError:
                    pass
                return False
        except BaseException:
            with self._mutex:
                if waiter.granted:
                    self._release_locked()
                else:
                    waiter.cancelled = True
                    try:
                        self._waiters.remove(waiter)
                    except ValueError:
                        pass
            raise

    def acquire_cancellable(
        self,
        *,
        check_cancel: Callable[[], None],
        on_contended: Callable[[], None],
        on_heartbeat: Callable[[float], None],
        poll_interval: float = 0.10,
        heartbeat_interval: float = 5.0,
    ) -> None:
        tid = threading.get_ident()
        with self._mutex:
            if self._owner == tid:
                self._count += 1
                return
            if self._owner is None and not self._waiters:
                self._owner = tid
                self._count = 1
                return
            waiter = _GuiLockWaiter(tid=tid, event=threading.Event())
            self._waiters.append(waiter)

        wait_start = time.monotonic()
        last_heartbeat = wait_start
        try:
            on_contended()
            while not waiter.event.wait(poll_interval):
                if waiter.event.is_set():
                    return
                check_cancel()
                if waiter.event.is_set():
                    return
                now = time.monotonic()
                if (now - last_heartbeat) >= heartbeat_interval:
                    last_heartbeat = now
                    on_heartbeat(now - wait_start)
        except BaseException:
            with self._mutex:
                if waiter.granted:
                    self._release_locked()
                else:
                    waiter.cancelled = True
                    try:
                        self._waiters.remove(waiter)
                    except ValueError:
                        pass
            raise

    def release(self) -> None:
        tid = threading.get_ident()
        with self._mutex:
            if self._owner != tid or self._count <= 0:
                raise RuntimeError("cannot release un-acquired lock")
            self._count -= 1
            if self._count == 0:
                self._release_locked()

    def __enter__(self) -> _FairReentrantLock:
        self.acquire()
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()


# mcp 2.x dispatches sync tools onto AnyIO worker threads; serialize physical
# WeChat window/clipboard interactions across concurrent tool invocations in strict FIFO order.
_WECHAT_GUI_LOCK = _FairReentrantLock()

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_READ_LINK_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
_ACTION_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=True,
)
_LOCAL_EDIT_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
_LOCAL_WRITE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)
_GROUP_EDIT_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)


@contextmanager
def _run_serialized() -> Iterator[None]:
    """
    Serialize physical WeChat GUI operations in strict FIFO order and enable turn-scoped
    frame caching, while allowing queued requests to cancel cleanly and emit keepalive progress.
    """
    check_cancelled()
    _WECHAT_GUI_LOCK.acquire_cancellable(
        check_cancel=check_cancelled,
        on_contended=lambda: report_progress(
            0.0,
            None,
            "Waiting for active WeChat GUI operation to finish...",
            force=True,
        ),
        on_heartbeat=lambda waited: report_progress(
            0.0,
            None,
            f"Waiting for active WeChat GUI operation ({waited:.0f}s)...",
            force=True,
        ),
    )
    try:
        check_cancelled()
        with wechat_turn_cache():
            yield
    finally:
        _WECHAT_GUI_LOCK.release()


def _error_payload(error_code: str, error: str, **extra: Any) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": error_code,
        "error": error,
        **extra,
    }


def _exception_error_payload(exc: BaseException, **default_extra: Any) -> dict[str, Any]:
    op_err = find_structured_runtime_error(exc)
    if op_err is not None:
        merged = {**default_extra, **op_err.to_error_fields()}
        return _error_payload(op_err.error_code, op_err.message, **merged)
    detail = str(exc).strip()
    return _error_payload(
        "unexpected_error",
        detail if detail else type(exc).__name__,
        **default_extra,
    )


def _reply_failure(
    chat_name: Any,
    error_code: str,
    error: str,
    extra: dict[str, Any] | None = None,
    *,
    sent_messages: list[str] | None = None,
    sent_files: list[str] | None = None,
    include_sent_files: bool = False,
) -> dict[str, Any]:
    sm = list(sent_messages) if sent_messages else []
    sf = list(sent_files) if sent_files else []
    merged_extra: dict[str, Any] = {
        **(extra or {}),
        "chat_name": chat_name,
        "sent": bool(sm or sf),
        "sent_count": len(sm) + len(sf),
        "sent_messages": sm,
    }
    if include_sent_files or bool(sf):
        merged_extra["sent_files"] = sf
    merged_extra.pop("ok", None)
    merged_extra.pop("error_code", None)
    merged_extra.pop("error", None)
    return _error_payload(error_code, error, **merged_extra)


def _run_chat_info_edit(
    tool_name: str,
    chat_name: str,
    action: Callable[[str], dict[str, Any]],
) -> dict[str, Any]:
    try:
        if not isinstance(chat_name, str) or not chat_name.strip():
            return _error_payload(
                "invalid_argument",
                "chat_name must be a non-empty string",
                chat_name=chat_name,
            )
        return action(chat_name)
    except ChatInfoEditError as c_exc:
        op_err = find_wechat_operation_error(c_exc)
        if op_err is not None:
            return _exception_error_payload(op_err, chat_name=chat_name)
        logger.warning(
            "%s failed for chat=%r (%s): %s",
            tool_name,
            chat_name,
            c_exc.error_code,
            c_exc.message,
        )
        extra = {"chat_name": chat_name, **(c_exc.extra or {})}
        return _error_payload(c_exc.error_code, c_exc.message, **extra)
    except Exception as exc:
        logger.exception("Error in %s for chat=%r: %s", tool_name, chat_name, exc)
        return _exception_error_payload(exc, chat_name=chat_name)


def _resolve_or_open_chat(target_name: str) -> tuple[str | None, dict[str, Any] | None]:
    """
    Ensure `target_name` is open in WeChat (reusing the active chat when unambiguous),
    returning `(resolved_chat_name, error_payload)`.
    """
    cleaned = target_name.strip()
    if not cleaned:
        return None, _error_payload(
            "invalid_argument",
            "chat_name must be a non-empty string",
            chat_name=target_name,
        )
    if is_sidebar_aggregator_name(cleaned):
        err_code, err_msg = format_non_chat_folder_error(cleaned)
        return None, _error_payload(
            err_code,
            err_msg,
            chat_name=cleaned,
            candidates={"contacts": [], "group_chats": []},
        )

    same_chat, current_chat = can_reuse_open_chat(
        cleaned, get_current_fn=get_current_chat_name
    )
    logger.info(
        "Current chat title=%r, target=%r, same_chat=%s",
        current_chat,
        cleaned,
        same_chat,
    )
    if same_chat and current_chat is not None:
        if (
            current_chat.casefold() != cleaned.casefold()
            and matches_emoji_ocr_chat_title(current_chat, cleaned)
        ):
            return cleaned, None
        return current_chat, None

    open_result = open_chat_for_contact(cleaned)
    if isinstance(open_result, dict) and open_result.get("error"):
        candidates = open_result.get("candidates", {"contacts": [], "group_chats": []})
        err_code = str(open_result.get("error_code") or "chat_not_found")
        err_msg = (
            str(open_result.get("error"))
            if err_code != "chat_not_found"
            else (
                f"No exact chat match for {cleaned!r}. "
                "Select an exact display name from `candidates` (or ask the user to clarify) and retry."
            )
        )
        return None, _error_payload(
            err_code,
            err_msg,
            chat_name=cleaned,
            candidates=candidates,
        )

    if isinstance(open_result, dict) and open_result.get("chat_name"):
        resolved = str(open_result["chat_name"])
    elif isinstance(open_result, str) and open_result.strip():
        resolved = open_result.strip()
    else:
        resolved = get_current_chat_name() or cleaned
    return resolved, None


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def list_recent_chats(
    limit: int | None = None,
    unread_only: bool = False,
    offset: int = 0,
    last_active_on: str | None = None,
) -> dict[str, Any]:
    """
    Inspect WeChat's currently open chat and recent sessions in the left sidebar,
    including unread red badges/counts, `[Someone@me]` / `[Draft]` indicators,
    raw & ISO-normalized last-message timestamps, and message previews.

    Zero-click read-only inspection: never clicks into chats, so unread badges stay
    untouched. With default arguments (`limit=None, unread_only=False, offset=0,
    last_active_on=None`), captures a single instant frame with zero scrolling; when
    `limit`, `offset`, `unread_only=True`, or `last_active_on` needs deeper rows below
    the visible fold, scrolls the sidebar downward and rewinds it back to the top
    automatically.

    Important sidebar timestamp semantics:
    - Each sidebar row only displays that conversation's **latest locally cached message
      time** (a chat active today has `last_message_date == today` even if it also had
      messages yesterday).
    - WeChat for Mac 4.2+ renders conversation stubs without a locally cached sidebar
      summary as single-line cards with no timestamp or preview (`time=None, preview=None,
      time_status="empty_in_ui"`). Do NOT treat `empty_in_ui` rows as proof that a chat
      had zero messages on an older date — call `search_chat_history` on specific chats
      when full historical date coverage is required.

    Args:
    - `limit`: Optional maximum number of chats to return (`1..100`). When `None` (default),
      returns all sessions visible on the first screen (`unread_only=False, last_active_on=None`),
      all unread sessions within the bounded top inbox scan (`unread_only=True`), or all
      matching sessions found before passing the `last_active_on` date horizon.
    - `unread_only`: When `True`, filters `recent_chats` to sessions with `unread=True`
      (numeric red badges, muted red dots, or `[Someone@me]` / `[有人@我]`), scanning past
      pinned read sessions at the top of the sidebar if needed.
    - `offset`: Number of matching sidebar sessions to skip from the top (`>= 0`, default `0`).
      Pass `offset=next_offset` to paginate deeper into the sidebar without re-returning
      earlier sessions.
    - `last_active_on`: Optional strict `'YYYY-MM-DD'` date filter returning only sessions
      with `time_status == "parsed"` and `last_message_date == last_active_on` (scanning past
      pinned chats and stopping automatically once unpinned sessions are consistently older).

    Returns a dict with:
    - `ok`: bool
    - `current_chat`: active chat header title, or None if no chat pane is open
    - `sidebar_collapsed`: True when shrunk to avatar-only sidebar mode (<110pt)
    - `recent_chats`: list of session dicts ordered top-to-bottom:
      `{"chat_name": str, "time": str | None, "last_message_date": str | None,
      "last_message_at": str | None, "time_status": "parsed" | "unparsed" | "empty_in_ui",
      "preview": str | None, "unread": bool}`
      plus sparse optional keys when active:
      `unread_badge` (`"number"` | `"dot"`), `unread_count` (`int`),
      `unread_count_capped` (`True`), `mentioned_me` (`True`), `has_draft` (`True`)
    - `returned_count`: number of session dicts in `recent_chats`
    - `scanned_count`: total unique sidebar sessions inspected across frames
    - `offset`: requested 0-based skip offset
    - `next_offset`: integer offset for the next page when `has_more` is True and `returned_count > 0`, else None
    - `has_more`: True when additional matching sessions may exist below the returned slice
    - When `last_active_on` is set, also includes `last_active_on`, `empty_time_count`,
      `unparsed_time_count`, `unknown_time_count` (and sparse `scan_truncated: True` if the
      scroll cap was reached before crossing the date horizon).
    """
    with _run_serialized():
        try:
            logger.info(
                "Tool list_recent_chats called (limit=%r, unread_only=%r, offset=%r, last_active_on=%r)",
                limit,
                unread_only,
                offset,
                last_active_on,
            )
            if limit is not None and (
                not isinstance(limit, int)
                or isinstance(limit, bool)
                or not (1 <= limit <= 100)
            ):
                return _error_payload(
                    "invalid_argument",
                    "limit must be an integer between 1 and 100 or None",
                )
            if not isinstance(unread_only, bool):
                return _error_payload(
                    "invalid_argument",
                    "unread_only must be a boolean",
                )
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                return _error_payload(
                    "invalid_argument",
                    "offset must be a non-negative integer",
                )
            try:
                parsed_active_on = parse_iso_date_arg(
                    last_active_on, "last_active_on"
                )
            except ValueError as ve:
                return _error_payload("invalid_argument", str(ve))

            extra_kwargs: dict[str, Any] = {}
            if offset != 0:
                extra_kwargs["offset"] = offset
            if parsed_active_on is not None:
                extra_kwargs["last_active_on"] = parsed_active_on.isoformat()
            info = inspect_recent_chats(
                limit=limit,
                unread_only=unread_only,
                **extra_kwargs,
            )
            return {"ok": True, **info}
        except Exception as exc:
            logger.exception("Error in list_recent_chats: %s", exc)
            return _exception_error_payload(exc)


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def fetch_messages_by_chat(
    chat_name: str | None = None,
    limit: int = 50,
    offset: int = 0,
    expand_forwarded: bool = True,
    transcribe_voice: bool = True,
) -> dict[str, Any]:
    """
    Fetch messages from a WeChat chat (contact or group) with non-overlapping pagination,
    automatically expanding forwarded multi-message (`Chat History` / `聊天记录`) bundles
    and natively transcribing voice messages (`Audio to Text` / `语音转文字`) by default.

    Args:
    - `chat_name`: Exact display name of the contact or group. Omit or pass None to read
      from whichever chat is currently open in WeChat.
    - `limit`: Maximum number of top-level messages to return in this page (`1..200`, default `50`).
    - `offset`: Number of newest top-level messages at the bottom of the chat to skip (`>= 0`, default `0`).
      For example, after calling with `limit=50, offset=0`, pass `limit=50, offset=50` (or
      `offset=next_offset`) to fetch the *preceding* 50 older messages without re-returning
      the newest 50 messages already in your context window. Each forwarded `Chat History` card
      or voice message (with its expanded transcript) always counts as 1 top-level message for
      `limit` / `offset` / `next_offset`.
    - `expand_forwarded`: When `True` (default), opens any forwarded `Chat History` / `聊天记录`
      cards falling within the returned `[offset, offset + limit)` page and attaches
      `forwarded_title`, `forwarded_messages` (`[{"sender", "time", "text"}]`), and
      `forwarded_truncated` alongside `sender` and `text`. Pass `False` to skip opening
      forwarded cards when doing fast multi-chat triage.
    - `transcribe_voice`: When `True` (default), triggers or reads WeChat's native
      `Audio to Text` / `语音转文字` transcript for any voice messages falling within the
      returned `[offset, offset + limit)` page without ever playing audio out loud
      (note: WeChat clears the voice bubble's unread red dot and keeps the transcript expanded;
      pass `False` to return `"[Voice 18\\"]"` placeholders with zero clicks and preserve voice red dots).

    Returns a dict with:
    - `ok`: bool
    - `chat_name`: resolved chat title
    - `messages`: list of `{"sender": "ME" | "OTHER" | "UNKNOWN", "text": str}` ordered oldest -> newest,
      with sparse `"sender_name": str` included on group `"OTHER"` messages when visible above the bubble,
      sparse `"time": str` included when a WeChat canvas timestamp divider (e.g. `"Yesterday 19:42"`,
      `"昨天 23:54"`, `"14:20"`) precedes the message in the scanned history,
      sparse `"is_voice": True`, `"voice_transcribed": bool` (plus `"voice_duration_sec": int` when legible
      and `"voice_error": str` on conversion failure) on voice messages (`"text"` holds the pure transcript
      when `voice_transcribed=True`, or `"[Voice 18\\"]"` / `"[Voice]"` otherwise), and
      `forwarded_title`, `forwarded_messages`, `forwarded_truncated` added on expanded forwarded cards
    - `returned_count`, `offset`, `limit`
    - `has_more`: True if older messages exist above this page
    - `next_offset`: integer offset to pass on the next call when `has_more` is True, else None
    - On exact-match miss: `ok=False`, `error_code="chat_not_found"`, and `candidates`.
    """
    with _run_serialized():
        try:
            logger.info(
                "Tool fetch_messages_by_chat called (chat=%r, limit=%r, offset=%r, expand_forwarded=%r, transcribe_voice=%r)",
                chat_name,
                limit,
                offset,
                expand_forwarded,
                transcribe_voice,
            )
            if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 200):
                return _error_payload(
                    "invalid_argument",
                    "limit must be an integer between 1 and 200",
                    chat_name=chat_name,
                )
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                return _error_payload(
                    "invalid_argument",
                    "offset must be a non-negative integer",
                    chat_name=chat_name,
                )
            if not isinstance(expand_forwarded, bool):
                return _error_payload(
                    "invalid_argument",
                    "expand_forwarded must be a boolean",
                    chat_name=chat_name,
                )
            if not isinstance(transcribe_voice, bool):
                return _error_payload(
                    "invalid_argument",
                    "transcribe_voice must be a boolean",
                    chat_name=chat_name,
                )

            if chat_name is None:
                resolved_chat = get_current_chat_name()
                if resolved_chat is None:
                    return _error_payload(
                        "no_active_chat",
                        (
                            "No chat is currently open in WeChat. Pass `chat_name` or "
                            "call `list_recent_chats` to inspect available sessions."
                        ),
                        chat_name=None,
                    )
                if is_sidebar_aggregator_name(resolved_chat):
                    err_code, err_msg = format_non_chat_folder_error(resolved_chat)
                    return _error_payload(err_code, err_msg, chat_name=resolved_chat)
            else:
                resolved_chat, err_payload = _resolve_or_open_chat(chat_name)
                if err_payload is not None or resolved_chat is None:
                    return err_payload or _error_payload(
                        "chat_not_found",
                        f"Could not open chat {chat_name!r}",
                        chat_name=chat_name,
                    )

            page = fetch_messages_page(
                limit=limit,
                offset=offset,
                expand_forwarded=expand_forwarded,
                transcribe_voice=transcribe_voice,
            )
            return {
                "ok": True,
                "chat_name": resolved_chat,
                **page,
            }
        except Exception as exc:
            logger.exception(
                "Error in fetch_messages_by_chat for chat=%r: %s",
                chat_name,
                exc,
            )
            return _exception_error_payload(exc, chat_name=chat_name)


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def search_chat_messages(
    query: str,
    chat_name: str | None = None,
    limit: int = 20,
    offset: int = 0,
    max_chats: int = 5,
) -> dict[str, Any]:
    """
    Search WeChat's local full-text chat history across all conversations or within
    a single conversation via WeChat's standalone `Search chat history` window.

    100% read-only and unread-safe: never switches the main WeChat window's active
    chat or clears unread red badges, and closes any newly opened search window
    automatically before returning. Note that matched messages are returned in
    `newest_first` (reverse chronological) order, unlike `fetch_messages_by_chat`
    which orders messages `oldest -> newest`.

    Args:
    - `query`: Required non-empty search keyword or phrase.
    - `chat_name`: Optional exact display name of a contact or group to restrict
      search results to one conversation. Omit or pass `None` to search globally
      across all local chat histories.
    - `limit`: Maximum number of matched messages to return (`1..100`, default `20`).
    - `offset`: Number of newest matches to skip (`>= 0`, default `0`) when paginating
      within a single `chat_name` (`offset > 0` requires passing `chat_name`).
    - `max_chats`: When `chat_name` is `None`, maximum number of matching sessions
      to expand for message details (`0..20`, default `5`, distributing `limit` fairly
      across sessions so a single high-volume group does not starve other matches;
      pass `0` to return `matched_chats` session counts/previews only).

    Returns a dict with:
    - `ok`: bool
    - `query`: normalized query string
    - `scope`: `"global"` or `"chat"`
    - `order`: `"newest_first"`
    - `chat_name`, `total_matches`: included when `scope == "chat"`
    - `matches`: list of `{"chat_name": str, "sender": str, "time": str | None, "text": str}`
      ordered newest -> oldest within each session
    - `matched_chats`: list of `{"chat_name": str, "match_count"?: int, "returned_count"?: int, ...}`
    - `returned_count`, `offset`, `limit`, `has_more`, `next_offset` (`int | None`)
    - On single-chat exact-match miss: `ok=False`, `error_code="chat_not_found"`, and
      `candidates={"contacts": [...], "group_chats": [...]}`.
    """
    try:
        validate_search_chat_messages_arguments(
            query=query,
            chat_name=chat_name,
            limit=limit,
            offset=offset,
            max_chats=max_chats,
        )
    except SearchChatMessagesError as v_exc:
        return _error_payload(v_exc.error_code, v_exc.message, **v_exc.extra)

    with _run_serialized():
        logger.info(
            "Tool search_chat_messages called (query=%r, chat=%r, limit=%r, offset=%r, max_chats=%r)",
            query,
            chat_name,
            limit,
            offset,
            max_chats,
        )
        try:
            return search_chat_messages_workflow(
                query=query,
                chat_name=chat_name,
                limit=limit,
                offset=offset,
                max_chats=max_chats,
            )
        except SearchChatMessagesError as s_exc:
            op_err = find_wechat_operation_error(s_exc)
            if op_err is not None:
                extra = {"chat_name": chat_name} if chat_name is not None else {}
                return _exception_error_payload(op_err, **extra)
            logger.warning(
                "search_chat_messages failed (%s) for query=%r chat=%r: %s",
                s_exc.error_code,
                query,
                chat_name,
                s_exc.message,
            )
            return _error_payload(s_exc.error_code, s_exc.message, **s_exc.extra)
        except Exception as exc:
            logger.exception(
                "Unexpected error in search_chat_messages (query=%r, chat=%r): %s",
                query,
                chat_name,
                exc,
            )
            extra = {"chat_name": chat_name} if chat_name is not None else {}
            return _exception_error_payload(exc, **extra)


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def search_chat_history(
    chat_name: str | None = None,
    category: HistoryCategory = "all",
    query: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """
    Browse or filter a WeChat conversation's full local history by date range (`YYYY-MM-DD`)
    and/or content category (`all`, `files`, `media`, `links`, `music`, `mini_programs`,
    `channels`) via WeChat's `Search Chat History` window without downloading attachments.

    Read-only behavior:
    - When `category == "all"` and `query` is non-empty, automatically uses WeChat's
      global `Search chat history` window without switching the main window's active
      chat or clearing unread red badges.
    - When `category != "all"` or `query` is `None`, opens the target session's
      `Search Chat History` window directly via the chat header's `[💬...]` history
      button (falling back to `Chat Info (...) -> Search Chat History` when needed) in
      background routed mode — supporting contacts, group chats, and built-in sessions
      such as `"File Transfer"` with zero foreground focus steal (switching to a
      non-active chat focuses that session in WeChat).

    Args:
    - `chat_name`: Exact display name of the contact or group. Omit or pass `None` to
      inspect whichever chat is currently open in WeChat.
    - `category`: Content filter tab: `"all"` (default), `"files"`, `"media"`, `"links"`,
      `"music"`, `"mini_programs"`, or `"channels"`.
    - `query`: Optional search keyword (`None` to list all items matching `date_from`/`date_to`
      or `category`; with `category="media"`, searches text inside images).
    - `date_from`: Optional inclusive start date `"YYYY-MM-DD"` (pass identical `date_from`
      and `date_to` to inspect a single day).
    - `date_to`: Optional inclusive end date `"YYYY-MM-DD"`.
    - `limit`: Maximum number of items to return (`1..100`, default `20`).
    - `offset`: Number of items to skip (`>= 0`, default `0`) for non-overlapping pagination.

    Returns a dict with:
    - `ok`, `chat_name` (true Unicode title when available), `category`, `query`,
      `date_from`, `date_to`
    - `order`: `"oldest_first"` when browsing a date timeline (`category == "all"`,
      `query=None`, `date_from != None`), else `"newest_first"`
    - `items`:
      - `"all"`: `{"chat_name", "sender", "time", "date", "text"}`
      - `"files"`: `{"chat_name", "category", "filename", "sender", "time", "date", "file_size", "size_bytes", "text"}`
      - `"links" | "music" | "mini_programs" | "channels"`:
        `{"chat_name", "category", "title", "source", "sender", "time", "date", "text"}`
      - `"media"`: `{"chat_name", "category", "time_bucket", "bucket_date_range", "media_kind", "duration"?, "text"}`
    - `returned_count`, `offset`, `limit`, `has_more`, `next_offset` (`int | None`)
    """
    try:
        validate_search_chat_history_arguments(
            chat_name=chat_name,
            category=category,
            query=query,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
    except SearchChatHistoryError as v_exc:
        return _error_payload(v_exc.error_code, v_exc.message, **v_exc.extra)

    with _run_serialized():
        logger.info(
            "Tool search_chat_history called (chat=%r, category=%r, query=%r, date_from=%r, date_to=%r, limit=%r, offset=%r)",
            chat_name,
            category,
            query,
            date_from,
            date_to,
            limit,
            offset,
        )
        try:
            return search_chat_history_workflow(
                chat_name=chat_name,
                category=category,
                query=query,
                date_from=date_from,
                date_to=date_to,
                limit=limit,
                offset=offset,
            )
        except SearchChatHistoryError as h_exc:
            op_err = find_wechat_operation_error(h_exc)
            if op_err is not None:
                extra = {"chat_name": chat_name} if chat_name is not None else {}
                return _exception_error_payload(op_err, **extra)
            logger.warning(
                "search_chat_history failed (%s) for chat=%r category=%r: %s",
                h_exc.error_code,
                chat_name,
                category,
                h_exc.message,
            )
            return _error_payload(h_exc.error_code, h_exc.message, **h_exc.extra)
        except Exception as exc:
            logger.exception(
                "Unexpected error in search_chat_history (chat=%r, category=%r): %s",
                chat_name,
                category,
                exc,
            )
            extra = {"chat_name": chat_name} if chat_name is not None else {}
            return _exception_error_payload(exc, **extra)


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def get_chat_info(
    chat_name: str | None = None,
) -> dict[str, Any]:
    """
    Inspect read-only metadata for a WeChat contact, group chat, or built-in session
    via WeChat's `Chat Info` (`...`) drawer (and 1-on-1 Contact Profile Card), closing
    any opened drawer or profile card automatically afterward.

    Args:
    - `chat_name`: Exact display name of the contact or group. Omit or pass `None` to
      inspect whichever chat is currently open in WeChat (switching to a non-active
      chat focuses that session in WeChat UI without modifying any settings or messages).

    Returns a dict with:
    - For `"group"` (`chat_type="group"`):
      `ok`, `chat_name`, `chat_type`, `member_count`, `group_name`, `group_notice`
      (read-only drawer preview; never clicks `Group Notice`), `group_notice_truncated`,
      `group_remark`, `my_alias_in_group`, `members` (visible member captions),
      `members_truncated`, `mute_notifications`, `pin_to_top`, `display_member_names`.
    - For `"contact"` (`chat_type="contact"`):
      `ok`, `chat_name`, `chat_type`, `nickname`, `wechat_id`, `remark`, `description`,
      `tags`, `region`, `source`, `mute_notifications`, `pin_to_top`.
    - For `"builtin"` (`chat_type="builtin"`, e.g. `"File Transfer"` / `"WeChat Team"`):
      `ok`, `chat_name`, `chat_type`, `drawer_available`, `mute_notifications`, `pin_to_top`.
    """
    with _run_serialized():
        logger.info("Tool get_chat_info called for chat=%r", chat_name)
        try:
            resolved_chat: str | None = None
            if chat_name is not None:
                if not isinstance(chat_name, str) or not chat_name.strip():
                    return _error_payload(
                        "invalid_argument",
                        "chat_name must be a non-empty string or None",
                        chat_name=chat_name,
                    )
                resolved_chat, err_payload = _resolve_or_open_chat(chat_name)
                if err_payload is not None or resolved_chat is None:
                    return err_payload or _error_payload(
                        "chat_not_found",
                        f"Could not open chat {chat_name!r}",
                        chat_name=chat_name,
                    )

            return get_chat_info_for_open_chat(resolved_chat=resolved_chat)
        except ChatInfoEditError as exc:
            op_err = find_wechat_operation_error(exc)
            if op_err is not None:
                return _exception_error_payload(op_err, chat_name=chat_name)
            logger.warning(
                "get_chat_info failed (%s) for chat=%r: %s",
                exc.error_code,
                chat_name,
                exc.message,
            )
            return _error_payload(
                exc.error_code,
                exc.message,
                chat_name=chat_name,
                **(exc.extra or {}),
            )
        except Exception as exc:
            logger.exception(
                "Unexpected error in get_chat_info for chat=%r: %s",
                chat_name,
                exc,
            )
            return _exception_error_payload(exc, chat_name=chat_name)


@mcp.tool(annotations=_LOCAL_WRITE_ANNOTATIONS)
def download_chat_media(
    chat_name: str | None = None,
    query: str | None = None,
    media_type: Literal["any", "image", "file"] = "any",
    sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    occurrence: int = 1,
    output_dir: str | None = None,
    forwarded_query: str | None = None,
    forwarded_occurrence: int | None = None,
    sub_index: int | list[int] | None = None,
    max_size_mb: float = 100.0,
) -> dict[str, Any]:
    """
    Save an image bubble or file card from a WeChat chat — or from inside a forwarded
    `Chat History` / `聊天记录` bundle — to a local directory and return its absolute
    file path and metadata so multimodal agents or local tools can inspect images,
    screenshots, PDFs, spreadsheets, or documents directly.

    Args:
    - `chat_name`: Exact display name of the contact or group. Omit or pass `None`
      to download from whichever chat is currently open in WeChat.
    - `query`: Optional filename, file extension (e.g. `".pdf"`, `".md"`), or visible text
      inside a file card or text-bearing screenshot. Omit or pass `None` to match
      any media item (including textless photos).
    - `media_type`: `"any"` (default, matches either images or files),
      `"image"` (photos, GIFs, screenshots), or `"file"` (file attachment cards).
      Stickers, videos, and voice bars are excluded automatically.
    - `sender`: Optional sender role filter (`"ME"`, `"OTHER"`, or `"UNKNOWN"`) on the
      top-level chat bubble (pass `"OTHER"` when targeting a forwarded card sent by
      another member in a group chat).
    - `occurrence`: `1`-based match index (`1` = newest matching bubble in the main chat,
      or `1` = first matching sub-item top-to-bottom inside a forwarded `Chat History` popup).
    - `output_dir`: Optional destination directory path. Defaults to
      `WECHAT_MCP_DOWNLOAD_DIR` (when set) or `~/Library/Caches/wechat_mcp/downloads`,
      allocating collision-safe `<stem>_1<ext>` filenames without overwriting existing files.
    - `forwarded_query`: Optional title, preview line substring, or sender nickname of a
      forwarded `Chat History` / `Group Chat History` / `聊天记录` card in the main chat.
      Setting any of `forwarded_query`, `forwarded_occurrence`, or `sub_index` activates
      forwarded-bundle extraction mode.
    - `forwarded_occurrence`: Optional `1`-based match index scanning newest-to-oldest
      among matching outer forwarded cards (defaults to `1` in forwarded mode).
    - `sub_index`: Optional `1`-based sub-message `index` from `fetch_messages_by_chat`'s
      `forwarded_messages` (e.g. `sub_index=5`, or `sub_index=[5, 2]` for a nested depth-2
      forwarded bundle).
    - `max_size_mb`: Zero-click size safety limit in MiB (`0.1..2048.0`, default `100.0`)
      for undownloaded file cards; oversized undownloaded files fail immediately with
      `error_code="file_too_large"` without triggering a download.

    Returns a dict with `ok`, `chat_name`, `saved_path`, `filename`, `media_type`,
    `mime_type`, `size_bytes`, `sender`, and `matched_text` (plus sparse `sender_name`
    on group `"OTHER"` messages, `width`/`height` on images, `original_filename` when
    sanitized or suffixed, and sparse `forwarded_title`, `sub_index`, `sub_sender`,
    `sub_time` when extracted from a forwarded bundle).
    """
    with _run_serialized():
        logger.info(
            "Tool download_chat_media called (chat=%r, query=%r, media_type=%r, sender=%r, occurrence=%r, output_dir=%r, forwarded_query=%r, forwarded_occurrence=%r, sub_index=%r, max_size_mb=%r)",
            chat_name,
            query,
            media_type,
            sender,
            occurrence,
            output_dir,
            forwarded_query,
            forwarded_occurrence,
            sub_index,
            max_size_mb,
        )
        effective_chat: Any = chat_name
        try:
            if chat_name is not None and (
                not isinstance(chat_name, str) or not chat_name.strip()
            ):
                return _error_payload(
                    "invalid_argument",
                    "chat_name must be a non-empty string or None",
                    chat_name=chat_name,
                )

            val_kwargs: dict[str, Any] = {
                "query": query,
                "media_type": media_type,
                "sender": sender,
                "occurrence": occurrence,
                "output_dir": output_dir,
            }
            has_fwd_args = (
                forwarded_query is not None
                or forwarded_occurrence is not None
                or sub_index is not None
            )
            has_custom_size = not (
                isinstance(max_size_mb, (int, float))
                and not isinstance(max_size_mb, bool)
                and float(max_size_mb) == 100.0
            )
            if has_fwd_args or has_custom_size:
                val_kwargs.update(
                    forwarded_query=forwarded_query,
                    forwarded_occurrence=forwarded_occurrence,
                    sub_index=sub_index,
                    max_size_mb=max_size_mb,
                )
            resolved_out_dir = validate_media_download_arguments(**val_kwargs)

            if chat_name is None:
                resolved_chat = get_current_chat_name()
                if resolved_chat is None:
                    return _error_payload(
                        "no_active_chat",
                        (
                            "No chat is currently open in WeChat. Pass `chat_name` or "
                            "call `list_recent_chats` to inspect available sessions."
                        ),
                        chat_name=None,
                    )
                if is_sidebar_aggregator_name(resolved_chat):
                    err_code, err_msg = format_non_chat_folder_error(resolved_chat)
                    return _error_payload(err_code, err_msg, chat_name=resolved_chat)
            else:
                resolved_chat, err_payload = _resolve_or_open_chat(chat_name)
                if err_payload is not None or resolved_chat is None:
                    return err_payload or _error_payload(
                        "chat_not_found",
                        f"Could not open chat {chat_name!r}",
                        chat_name=chat_name,
                    )
            effective_chat = resolved_chat

            dl_kwargs: dict[str, Any] = {
                "resolved_chat": resolved_chat,
                "output_dir": resolved_out_dir,
                "query": query.strip() if isinstance(query, str) else None,
                "media_type": media_type,
                "sender": sender,
                "occurrence": occurrence,
            }
            if has_fwd_args or has_custom_size:
                dl_kwargs.update(
                    forwarded_query=(
                        forwarded_query.strip()
                        if isinstance(forwarded_query, str)
                        else None
                    ),
                    forwarded_occurrence=forwarded_occurrence,
                    sub_index=sub_index,
                    max_size_mb=float(max_size_mb),
                )
            return download_chat_media_from_open_chat(**dl_kwargs)
        except MediaDownloadError as m_exc:
            op_err = find_wechat_operation_error(m_exc)
            if op_err is not None:
                return _exception_error_payload(op_err, chat_name=effective_chat)
            logger.warning(
                "download_chat_media failed for chat=%r (%s): %s",
                effective_chat,
                m_exc.error_code,
                m_exc.message,
            )
            return _error_payload(
                m_exc.error_code,
                m_exc.message,
                chat_name=effective_chat,
                **(m_exc.extra or {}),
            )
        except Exception as exc:
            logger.exception(
                "Unexpected error in download_chat_media for chat=%r: %s",
                effective_chat,
                exc,
            )
            return _exception_error_payload(exc, chat_name=effective_chat)


@mcp.tool(annotations=_READ_LINK_ANNOTATIONS)
def read_chat_link(
    chat_name: str | None = None,
    query: str | None = None,
    sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    occurrence: int = 1,
    forwarded_query: str | None = None,
    forwarded_occurrence: int | None = None,
    sub_index: int | list[int] | None = None,
    include_content: bool = True,
    max_scrolls: int = 2,
) -> dict[str, Any]:
    """
    Resolve the full `http(s)` URL — and optionally read the rendered article text —
    from a rich `[Link]` share card in a WeChat chat or inside a forwarded
    `Chat History` / `Group Chat History` / `聊天记录` bundle (`depth <= 2`).

    Opens WeChat's built-in browser window (`WeChat (Window)`), extracts the exact URL
    via the top-bar `(...)` -> `Copy Link` menu while preserving the system clipboard,
    optionally scrolls and OCRs up to `max_scrolls` additional viewports of rendered
    article body in the background, and closes any newly opened browser/forwarded
    windows while restoring the user's frontmost application.

    Args:
    - `chat_name`: Exact display name of the contact or group. Omit or pass `None`
      to read from whichever chat is currently open in WeChat.
    - `query`: Optional substring matching the link card's title, source attribution,
      or summary text.
    - `sender`: Optional sender role filter (`"ME"`, `"OTHER"`, or `"UNKNOWN"`) on the
      top-level chat bubble (pass `"OTHER"` when targeting a card sent by another member).
    - `occurrence`: `1`-based match index (`1` = newest matching link card in the main chat,
      or `1` = first matching link sub-item top-to-bottom inside a forwarded popup).
    - `forwarded_query`: Optional title, preview line substring, or sender nickname of a
      forwarded `Chat History` / `Group Chat History` / `聊天记录` card in the main chat.
      Setting any of `forwarded_query`, `forwarded_occurrence`, or `sub_index` activates
      forwarded-bundle link extraction mode.
    - `forwarded_occurrence`: Optional `1`-based match index scanning newest-to-oldest
      among matching outer forwarded cards (defaults to `1` in forwarded mode).
    - `sub_index`: Optional `1`-based sub-message `index` (`kind="link"`) from
      `fetch_messages_by_chat`'s `forwarded_messages` (e.g. `sub_index=6`, or
      `sub_index=[5, 3]` for a nested depth-2 forwarded bundle).
    - `include_content`: When `True` (default), OCRs the rendered article body inside
      WeChat's built-in browser window (helpful for WeChat Official Account `mp.weixin.qq.com`
      articles that block headless external scrapers). Pass `False` to extract only the URL.
    - `max_scrolls`: Number of downward scroll steps (`0..10`, default `2`) when
      `include_content=True` (`0` reads only the initial viewport).

    Returns a dict with `ok`, `chat_name`, `url`, `link_title`, `link_source`, `sender`,
    `matched_text`, `content`, and `content_truncated` (plus sparse `sender_name` on
    group `"OTHER"` messages, sparse `content_error` if URL extraction succeeded but
    article body OCR failed, and sparse `forwarded_title`, `sub_index`, `sub_sender`,
    `sub_time` when read from a forwarded bundle).
    """
    with _run_serialized():
        logger.info(
            "Tool read_chat_link called (chat=%r, query=%r, sender=%r, occurrence=%r, forwarded_query=%r, forwarded_occurrence=%r, sub_index=%r, include_content=%r, max_scrolls=%r)",
            chat_name,
            query,
            sender,
            occurrence,
            forwarded_query,
            forwarded_occurrence,
            sub_index,
            include_content,
            max_scrolls,
        )
        effective_chat: Any = chat_name
        try:
            if chat_name is not None and (
                not isinstance(chat_name, str) or not chat_name.strip()
            ):
                return _error_payload(
                    "invalid_argument",
                    "chat_name must be a non-empty string or None",
                    chat_name=chat_name,
                )
            req = validate_read_chat_link_arguments(
                query=query,
                sender=sender,
                occurrence=occurrence,
                forwarded_query=forwarded_query,
                forwarded_occurrence=forwarded_occurrence,
                sub_index=sub_index,
                include_content=include_content,
                max_scrolls=max_scrolls,
            )
            if chat_name is None:
                resolved_chat = get_current_chat_name()
                if resolved_chat is None:
                    return _error_payload(
                        "no_active_chat",
                        (
                            "No chat is currently open in WeChat. Pass `chat_name` or "
                            "call `list_recent_chats` to inspect available sessions."
                        ),
                        chat_name=None,
                    )
                if is_sidebar_aggregator_name(resolved_chat):
                    err_code, err_msg = format_non_chat_folder_error(resolved_chat)
                    return _error_payload(err_code, err_msg, chat_name=resolved_chat)
            else:
                resolved_chat, err_payload = _resolve_or_open_chat(chat_name)
                if err_payload is not None or resolved_chat is None:
                    return err_payload or _error_payload(
                        "chat_not_found",
                        f"Could not open chat {chat_name!r}",
                        chat_name=chat_name,
                    )
            effective_chat = resolved_chat
            return read_chat_link_from_open_chat(resolved_chat, req)
        except ChatLinkError as l_exc:
            op_err = find_wechat_operation_error(l_exc)
            if op_err is not None:
                return _exception_error_payload(op_err, chat_name=effective_chat)
            logger.warning(
                "read_chat_link failed for chat=%r (%s): %s",
                effective_chat,
                l_exc.error_code,
                l_exc.message,
            )
            return _error_payload(
                l_exc.error_code,
                l_exc.message,
                chat_name=effective_chat,
                **(l_exc.extra or {}),
            )
        except Exception as exc:
            logger.exception(
                "Unexpected error in read_chat_link for chat=%r: %s",
                effective_chat,
                exc,
            )
            return _exception_error_payload(exc, chat_name=effective_chat)


@mcp.tool(annotations=_ACTION_ANNOTATIONS)
def reply_to_messages_by_chat(
    chat_name: str,
    reply_message: str | list[str] | None = None,
    quote_message: str | None = None,
    quote_sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    quote_occurrence: int = 1,
    file_paths: str | list[str] | None = None,
) -> dict[str, Any]:
    """
    Open a WeChat chat and optionally send one or multiple sequential reply bubbles
    and/or local files/images, with optional quote-reply targeting an earlier message.

    Args:
    - `chat_name`: Exact contact or group display name (required to prevent sending to
      the wrong chat; call `list_recent_chats` first if you need the active chat's name).
    - `reply_message`:
      - `str`: send a single message bubble.
      - `list[str]`: send multiple short conversational bubbles in order within a single
        tool call (when `quote_message` is set, the first bubble carries the quote and
        remaining bubbles send right after it).
      - `None` or empty: open/focus `chat_name` without sending text (or send only
        `file_paths` when `file_paths` is provided; invalid when `quote_message` is set).
    - `quote_message`: Optional text (exact message or distinctive substring from
      `fetch_messages_by_chat`) of the message bubble to quote. Requires non-empty
      `reply_message` (when also sending `file_paths`, include a short text caption so
      the quoted text bubble sends first, followed by each file). Short tokens (`<=4`
      ASCII chars like `"ok"` or `<=2` CJK chars like `"好的"`) match full bubble text only.
    - `quote_sender`: Optional sender role filter (`"ME"`, `"OTHER"`, or `"UNKNOWN"`) to
      disambiguate repeated messages (pass `"OTHER"` for any contact or group member, not
      a member nickname).
    - `quote_occurrence`: `1`-based match index scanning newest-to-oldest (`1` = most
      recent matching bubble, `2` = second most recent).
    - `file_paths`: Optional local file path (`str`) or list of `1..9` local file paths
      (`list[str]`) to send sequentially into the chat (images, PDFs, documents, code,
      archives, audio/video; symbolic links resolve to their target canonical path).
      When combined with `reply_message`, text bubbles are sent first followed by files.
      Refuses with `error_code="composer_has_draft"` if the target composer already has
      an unsent user draft so unfinished drafts are never accidentally sent.

    Returns a dict with `ok`, `chat_name`, `sent`, `sent_count`, and `sent_messages`
    (plus sparse `sent_files` when `file_paths` is provided, and sparse `quoted` —
    carrying sparse `sender_name` on group `"OTHER"` quotes — when `quote_message` is
    used, or `ok=False, error_code=...` with accurate partial `sent_*` progress on error).
    """
    with _run_serialized():
        logger.info(
            "Tool reply_to_messages_by_chat called for chat=%r (has_reply=%s, has_quote=%s, has_files=%s)",
            chat_name,
            bool(reply_message),
            quote_message is not None,
            bool(file_paths),
        )
        effective_chat: Any = chat_name
        sent_messages: list[str] = []
        sent_files: list[str] = []
        quoted_info: dict[str, str] | None = None
        has_file_request = file_paths is not None and not (
            (isinstance(file_paths, str) and not file_paths.strip())
            or (isinstance(file_paths, list) and len(file_paths) == 0)
        )
        try:
            if not isinstance(chat_name, str) or not chat_name.strip():
                return _reply_failure(
                    chat_name,
                    "invalid_argument",
                    "chat_name must be a non-empty string",
                    include_sent_files=has_file_request,
                )

            if reply_message is None:
                bubbles: list[str] = []
            elif isinstance(reply_message, str):
                bubbles = [reply_message] if reply_message.strip() else []
            elif isinstance(reply_message, list) and all(
                isinstance(item, str) for item in reply_message
            ):
                bubbles = [item for item in reply_message if item.strip()]
            else:
                return _reply_failure(
                    chat_name,
                    "invalid_argument",
                    "reply_message must be a string, list of strings, or None",
                    include_sent_files=has_file_request,
                )

            resolved_files, has_file_request = validate_reply_file_paths(file_paths)

            if quote_message is not None:
                if not isinstance(quote_message, str) or not quote_message.strip():
                    return _reply_failure(
                        chat_name,
                        "invalid_argument",
                        "quote_message must be a non-empty string when provided",
                        include_sent_files=has_file_request,
                    )
                if not bubbles:
                    msg = (
                        "reply_message must be non-empty when quote_message is provided "
                        "(include a short reply_message caption alongside file_paths when quoting)"
                        if resolved_files
                        else "reply_message must be non-empty when quote_message is provided"
                    )
                    return _reply_failure(
                        chat_name,
                        "invalid_argument",
                        msg,
                        include_sent_files=has_file_request,
                    )
                if quote_sender is not None and quote_sender not in (
                    "ME",
                    "OTHER",
                    "UNKNOWN",
                ):
                    return _reply_failure(
                        chat_name,
                        "invalid_argument",
                        "quote_sender must be 'ME', 'OTHER', 'UNKNOWN', or None",
                        include_sent_files=has_file_request,
                    )
                if (
                    not isinstance(quote_occurrence, int)
                    or isinstance(quote_occurrence, bool)
                    or quote_occurrence < 1
                ):
                    return _reply_failure(
                        chat_name,
                        "invalid_argument",
                        "quote_occurrence must be an integer >= 1",
                        include_sent_files=has_file_request,
                    )

            resolved_chat, err_payload = _resolve_or_open_chat(chat_name)
            if err_payload is not None or resolved_chat is None:
                err_dict = err_payload or {}
                return _reply_failure(
                    err_dict.get("chat_name", chat_name),
                    str(err_dict.get("error_code", "chat_not_found")),
                    str(err_dict.get("error", f"Could not open chat {chat_name!r}")),
                    extra=err_dict,
                    include_sent_files=has_file_request,
                )
            effective_chat = resolved_chat

            if resolved_files:
                ensure_composer_ready_for_files(
                    preserve_quote_chip_for_quote_reply=(quote_message is not None)
                )

            if quote_message is not None:
                sent_messages, quoted_info = send_quoted_messages(
                    bubbles,
                    quote_message=quote_message,
                    quote_sender=quote_sender,
                    quote_occurrence=quote_occurrence,
                )
            elif bubbles:
                sent_messages = send_messages(bubbles)

            if resolved_files:
                sent_files = send_files(
                    resolved_files, after_text_send=bool(sent_messages)
                )

            if sent_messages or sent_files:
                invalidate_pagination_cache()

            result: dict[str, Any] = {
                "ok": True,
                "chat_name": resolved_chat,
                "sent": bool(sent_messages or sent_files),
                "sent_count": len(sent_messages) + len(sent_files),
                "sent_messages": sent_messages,
            }
            if quoted_info is not None:
                result["quoted"] = quoted_info
            if has_file_request:
                result["sent_files"] = sent_files
            return result
        except FileSendError as f_exc:
            op_err = find_wechat_operation_error(f_exc)
            logger.warning(
                "File send failed for chat=%r (%s): %s",
                effective_chat,
                op_err.error_code if op_err is not None else f_exc.error_code,
                op_err.message if op_err is not None else f_exc.message,
            )
            extra_err: dict[str, Any] = {}
            if quoted_info is not None:
                extra_err["quoted"] = quoted_info
            if f_exc.failed_file is not None:
                extra_err["failed_file"] = f_exc.failed_file
            if op_err is not None:
                extra_err.update(op_err.to_error_fields())
            return _reply_failure(
                effective_chat,
                op_err.error_code if op_err is not None else f_exc.error_code,
                op_err.message if op_err is not None else f_exc.message,
                extra=extra_err,
                sent_messages=sent_messages,
                sent_files=f_exc.sent_files,
                include_sent_files=True,
            )
        except QuoteReplyError as q_exc:
            op_err = find_wechat_operation_error(q_exc)
            logger.warning(
                "Quote reply failed for chat=%r (%s): %s",
                effective_chat,
                op_err.error_code if op_err is not None else q_exc.error_code,
                op_err.message if op_err is not None else q_exc.message,
            )
            return _reply_failure(
                effective_chat,
                op_err.error_code if op_err is not None else q_exc.error_code,
                op_err.message if op_err is not None else q_exc.message,
                extra=op_err.to_error_fields() if op_err is not None else None,
                sent_messages=sent_messages,
                sent_files=sent_files,
                include_sent_files=has_file_request,
            )
        except Exception as exc:
            logger.exception(
                "Error in reply_to_messages_by_chat for chat=%r: %s",
                effective_chat,
                exc,
            )
            op_err = find_structured_runtime_error(exc)
            extra_unexp: dict[str, Any] = (
                {"quoted": quoted_info} if quoted_info is not None else {}
            )
            if op_err is not None:
                extra_unexp.update(op_err.to_error_fields())
            detail = str(exc).strip()
            return _reply_failure(
                effective_chat,
                op_err.error_code if op_err is not None else "unexpected_error",
                op_err.message
                if op_err is not None
                else (detail if detail else type(exc).__name__),
                extra=extra_unexp or None,
                sent_messages=sent_messages,
                sent_files=sent_files,
                include_sent_files=has_file_request,
            )


@mcp.tool(annotations=_ACTION_ANNOTATIONS)
def forward_message_by_chat(
    to_chat_name: str | list[str],
    from_chat_name: str | None = None,
    query: str | None = None,
    message_type: Literal["any", "text", "image", "file", "card", "video"] = "any",
    sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    occurrence: int = 1,
    leave_message: str | None = None,
    confirm_forward: bool = False,
) -> dict[str, Any]:
    """
    Forward an existing text bubble, image/screenshot, video, file card, or link/forwarded
    `Chat History` card from a WeChat chat to 1..9 target contacts or group chats via
    WeChat's native `Forward...` dialog, gated by a dry-run confirmation check by default.

    Note: WeChat does not support natively forwarding voice messages (`error_code="voice_not_forwardable"`);
    call `fetch_messages_by_chat(transcribe_voice=True)` and send the transcript via
    `reply_to_messages_by_chat` instead.

    Args:
    - `to_chat_name`: Required target exact display name (`str`) or list of `1..9` exact
      display names (`list[str]`; duplicate aliases such as `"File Transfer"` / `"文件传输助手"`
      are deduplicated automatically).
    - `from_chat_name`: Optional source contact or group display name. Omit or pass `None`
      to forward from whichever chat is currently open in WeChat.
    - `query`: Optional text/filename/card-title keyword to match the source message
      (short tokens `<=4` ASCII / `<=2` CJK match full bubble text only). Omit or pass `None`
      to match the `occurrence`-th most recent message matching `message_type` and `sender`
      (e.g. `message_type="image", occurrence=1` for the newest photo).
    - `message_type`: `"any"` (default), `"text"`, `"image"`, `"file"`, `"card"` (links,
      Mini Programs, Official Accounts, Contact Cards, or forwarded `Chat History` bundles),
      or `"video"`.
    - `sender`: Optional sender role filter on the source message (`"ME"`, `"OTHER"`, or `"UNKNOWN"`).
    - `occurrence`: `1`-based match index scanning newest-to-oldest (`1` = most recent match).
    - `leave_message`: Optional note sent alongside the forwarded item (`"Attach a message"` /
      `"给朋友留言"`).
    - `confirm_forward`: Safety gate (`False` by default). When `False`, locates the source
      message, opens WeChat's forward picker, selects and verifies all `1..9` recipients in
      the right pane, then clicks `Cancel` without sending and returns `dry_run=True` +
      `matched_message` + `to_chat_names` for user confirmation. Pass `True` to execute the send.

    Returns a dict with `ok`, `status` (`"dry_run"` | `"forwarded"`), `forwarded`, `dry_run`,
    `requires_confirmation`, `from_chat_name`, `to_chat_names`, `recipient_count`,
    `matched_message` (`sender`, `message_type`, `text`, plus sparse `sender_name` and `filename`),
    and `leave_message` (or `ok=False, error_code=...` with `candidates` on exact-match miss).
    """
    try:
        req = validate_forward_arguments(
            to_chat_name=to_chat_name,
            from_chat_name=from_chat_name,
            query=query,
            message_type=message_type,
            sender=sender,
            occurrence=occurrence,
            leave_message=leave_message,
            confirm_forward=confirm_forward,
        )
    except ForwardMessageError as v_exc:
        return _error_payload(v_exc.error_code, v_exc.message, **(v_exc.extra or {}))

    with _run_serialized():
        logger.info(
            "Tool forward_message_by_chat called (from=%r, to=%r, query=%r, type=%r, sender=%r, occ=%r, has_leave=%s, confirm=%s)",
            req.from_chat_name,
            req.to_chat_names,
            req.query,
            req.message_type,
            req.sender,
            req.occurrence,
            req.leave_message is not None,
            req.confirm_forward,
        )
        effective_from: Any = req.from_chat_name
        try:
            dismiss_stale_session_pickers()
            if req.from_chat_name is None:
                resolved_from = get_current_chat_name()
                if resolved_from is None:
                    return _error_payload(
                        "no_active_chat",
                        (
                            "No chat is currently open in WeChat. Pass `from_chat_name` or "
                            "call `list_recent_chats` to inspect available sessions."
                        ),
                        from_chat_name=None,
                    )
                if is_sidebar_aggregator_name(resolved_from):
                    err_code, err_msg = format_non_chat_folder_error(resolved_from)
                    return _error_payload(
                        err_code,
                        err_msg,
                        which="from_chat_name",
                        from_chat_name=resolved_from,
                    )
            else:
                resolved_from, err_payload = _resolve_or_open_chat(req.from_chat_name)
                if err_payload is not None or resolved_from is None:
                    err_dict = dict(err_payload or {})
                    return _error_payload(
                        str(err_dict.get("error_code", "chat_not_found")),
                        str(
                            err_dict.get(
                                "error",
                                f"Could not open source chat {req.from_chat_name!r}",
                            )
                        ),
                        which="from_chat_name",
                        from_chat_name=req.from_chat_name,
                        candidates=err_dict.get(
                            "candidates", {"contacts": [], "group_chats": []}
                        ),
                    )
            effective_from = resolved_from
            fwd_res = forward_message_from_open_chat(
                resolved_from_chat=resolved_from,
                req=req,
                pre_cleaned=True,
            )
            if fwd_res.get("forwarded"):
                invalidate_pagination_cache()
            return fwd_res
        except ForwardMessageError as f_exc:
            op_err = find_wechat_operation_error(f_exc)
            if op_err is not None:
                return _exception_error_payload(op_err, from_chat_name=effective_from)
            logger.warning(
                "forward_message_by_chat failed for from=%r -> to=%r (%s): %s",
                effective_from,
                req.to_chat_names,
                f_exc.error_code,
                f_exc.message,
            )
            return _error_payload(
                f_exc.error_code,
                f_exc.message,
                from_chat_name=effective_from,
                **(f_exc.extra or {}),
            )
        except Exception as exc:
            logger.exception(
                "Unexpected error in forward_message_by_chat for from=%r -> to=%r: %s",
                effective_from,
                req.to_chat_names,
                exc,
            )
            return _exception_error_payload(exc, from_chat_name=effective_from)


@mcp.tool(annotations=_LOCAL_EDIT_ANNOTATIONS)
def edit_contact_info(
    chat_name: str,
    remark: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """
    Edit a 1-on-1 WeChat contact's local remark (`remark`) and/or description (`description`).

    Args:
    - `chat_name`: Current exact display name of the 1-on-1 contact.
    - `remark`: New remark / alias for this contact. Pass `None` to leave unchanged, or
      `""` (empty string) to clear the remark back to their original nickname.
    - `description`: New contact description note. Pass `None` to leave unchanged, or
      `""` to clear the description.

    Returns `{"ok": True, "chat_type": "contact", "previous_chat_name": ..., "chat_name": ...,
    "display_name_changed": bool, "updated_fields": [...]}` (use `chat_name` in subsequent tool calls).
    """
    with _run_serialized():
        logger.info(
            "Tool edit_contact_info called for chat=%r (has_remark=%s, has_description=%s)",
            chat_name,
            remark is not None,
            description is not None,
        )
        return _run_chat_info_edit(
            "edit_contact_info",
            chat_name,
            lambda name: _edit_contact_info(
                chat_name=name,
                remark=remark,
                description=description,
            ),
        )


@mcp.tool(annotations=_GROUP_EDIT_ANNOTATIONS)
def edit_group_chat_info(
    chat_name: str,
    group_remark: str | None = None,
    my_alias_in_group: str | None = None,
) -> dict[str, Any]:
    """
    Edit a WeChat group chat's local remark (`group_remark`) and/or your own nickname
    inside that group (`my_alias_in_group`).

    Args:
    - `chat_name`: Current exact display name of the group chat.
    - `group_remark`: Private local remark for the group (visible only to you; NEVER
      modifies the public `Group Name` seen by other members). Pass `None` to leave
      unchanged, or `""` to clear the local group remark.
    - `my_alias_in_group`: Your own display alias inside this group (visible to group
      members). Pass `None` to leave unchanged, or `""` to clear your custom group alias.

    Returns `{"ok": True, "chat_type": "group", "previous_chat_name": ..., "chat_name": ...,
    "display_name_changed": bool, "updated_fields": [...]}` (use `chat_name` in subsequent tool calls).
    """
    with _run_serialized():
        logger.info(
            "Tool edit_group_chat_info called for chat=%r (has_group_remark=%s, has_my_alias=%s)",
            chat_name,
            group_remark is not None,
            my_alias_in_group is not None,
        )
        return _run_chat_info_edit(
            "edit_group_chat_info",
            chat_name,
            lambda name: _edit_group_chat_info(
                chat_name=name,
                group_remark=group_remark,
                my_alias_in_group=my_alias_in_group,
            ),
        )


@mcp.tool(annotations=_ACTION_ANNOTATIONS)
def add_contact_by_wechat_id(
    wechat_id: str,
    friending_msg: str | None = None,
    remark: str | None = None,
    privacy: Literal["all", "chats_only"] = "all",
    hide_my_posts: bool = False,
    hide_their_posts: bool = False,
) -> dict[str, Any]:
    """
    Search for a user by WeChat ID (or phone number) and send a friend request.

    Args:
    - `wechat_id`: Target user's 6-20 character WeChat ID or bound phone number.
    - `friending_msg`: Optional verification greeting entered under "Send Friend Request".
    - `remark`: Optional remark / alias assigned to the contact.
    - `privacy`: `"all"` (default, selects "Chats, Moments, WeRun, etc." and applies
      `hide_my_posts` / `hide_their_posts`) or `"chats_only"` (selects "Chats Only").
    - `hide_my_posts`: Hide your Moments posts from this contact when `privacy == "all"`.
    - `hide_their_posts`: Hide their Moments posts when `privacy == "all"`.

    Returns `{"ok": True, "status": "request_sent" | "added", ...}` on success, or
    `{"ok": False, "error_code": "already_contact" | "user_not_found" | "search_entry_not_found" | ...}`
    with `stage` and `error` details.
    """
    with _run_serialized():
        logger.info(
            "Tool add_contact_by_wechat_id called for ID=%r (privacy=%r, hide_my_posts=%s, hide_their_posts=%s)",
            wechat_id,
            privacy,
            hide_my_posts,
            hide_their_posts,
        )
        try:
            return _add_contact_by_wechat_id(
                wechat_id=wechat_id,
                friending_msg=friending_msg,
                remark=remark,
                privacy=privacy,
                hide_my_posts=hide_my_posts,
                hide_their_posts=hide_their_posts,
            )
        except Exception as exc:
            logger.exception(
                "Error in add_contact_by_wechat_id for ID=%r: %s",
                wechat_id,
                exc,
            )
            return _exception_error_payload(exc, wechat_id=wechat_id)


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def read_moments(
    chat_name: str | None = None,
    scope: Literal["timeline", "contact", "self"] | None = None,
    limit: int = 10,
    offset: int = 0,
    include_interactions: bool = True,
) -> dict[str, Any]:
    """
    Read WeChat Moments posts in reverse chronological (`newest_first`) order from
    the global timeline, a specific 1-on-1 contact's personal Moments album, or the
    logged-in user's own Moments album, including timestamps, media counts, likes,
    and comment/reply threads.

    Args:
    - `chat_name`: Optional exact display name (remark or nickname) of a 1-on-1 contact
      whose personal Moments album should be opened. Omit or pass `None` for `"timeline"`
      or `"self"`. Must not be a group chat or built-in account (`error_code="chat_type_mismatch"`).
    - `scope`: `"timeline"` (global Discover -> Moments feed; default when `chat_name` is `None`),
      `"contact"` (a specific contact's Moments album; default when `chat_name` is provided),
      or `"self"` (the current logged-in account's own Moments album).
    - `limit`: Maximum number of Moments posts to return in this page (`1..30`, default `10`).
    - `offset`: Number of newest Moments posts to skip (`>= 0`, default `0`) for non-overlapping
      pagination (`offset=next_offset`).
    - `include_interactions`: When `True` (default), includes `likes` (`list[str]`) and
      `comments` (`[{"comment_index", "author", "reply_to", "text"}]`) on each returned post
      (drilling into each returned item's `Details` / `详情` view for `"contact"` and `"self"`
      albums and returning via `<` Back). Pass `False` for fast album caption/date/media scans
      without opening `Details`.

    Returns a dict with `ok`, `scope`, `chat_name`, `self_nickname`, `order` (`"newest_first"`),
    `visibility_notice` (e.g. `"Only 3 days of Moments are visible"` / `"朋友仅展示最近三天的朋友圈"`
    when present, else `None`), `moments` (`[{"index", "author", "text", "time", "media_type",
    "media_count", "interactions_loaded", "likes"?, "comments"?, "pinned"?, "location"?,
    "shared_title"?, ...}]`), `returned_count`, `offset`, `limit`, `has_more`, and `next_offset`.
    """
    try:
        req = validate_read_moments_arguments(
            chat_name=chat_name,
            scope=scope,
            limit=limit,
            offset=offset,
            include_interactions=include_interactions,
        )
    except MomentsError as v_exc:
        extra = {"chat_name": chat_name} if chat_name is not None else {}
        return _error_payload(v_exc.error_code, v_exc.message, **{**extra, **v_exc.extra})

    with _run_serialized():
        logger.info(
            "Tool read_moments called (chat=%r, scope=%r, limit=%r, offset=%r, include_interactions=%r)",
            req.chat_name,
            req.scope,
            req.limit,
            req.offset,
            req.include_interactions,
        )
        try:
            return read_moments_workflow(req)
        except MomentsError as m_exc:
            op_err = find_wechat_operation_error(m_exc)
            if op_err is not None:
                extra = {"chat_name": req.chat_name} if req.chat_name is not None else {}
                return _exception_error_payload(op_err, **extra)
            logger.warning(
                "read_moments failed (%s) for scope=%r chat=%r: %s",
                m_exc.error_code,
                req.scope,
                req.chat_name,
                m_exc.message,
            )
            extra = {"chat_name": req.chat_name} if req.chat_name is not None else {}
            return _error_payload(m_exc.error_code, m_exc.message, **{**extra, **m_exc.extra})
        except Exception as exc:
            logger.exception(
                "Unexpected error in read_moments (scope=%r, chat=%r): %s",
                req.scope,
                req.chat_name,
                exc,
            )
            extra = {"chat_name": req.chat_name} if req.chat_name is not None else {}
            return _exception_error_payload(exc, **extra)


@mcp.tool(annotations=_ACTION_ANNOTATIONS)
def interact_moment(
    action: Literal["like", "unlike", "comment", "reply_comment"],
    chat_name: str | None = None,
    scope: Literal["timeline", "contact", "self"] | None = None,
    query: str | None = None,
    author: str | None = None,
    occurrence: int = 1,
    comment_text: str | None = None,
    reply_to_author: str | None = None,
    reply_to_query: str | None = None,
    comment_index: int | None = None,
    comment_occurrence: int = 1,
    confirm: bool = False,
) -> dict[str, Any]:
    """
    Like, unlike, comment on, or reply to a comment on a WeChat Moment across the
    global timeline, a 1-on-1 contact's Moments album, or the user's own Moments album.

    Defaults to `confirm=False` (dry-run preview): locates the exact target Moment
    (and inspects live `Like` / `Cancel` state or matches the target comment) without
    mutating state, returning `matched_moment` (plus `already_liked` / `would_act` or
    `matched_comment`) so the user or agent can verify before re-calling with `confirm=True`.

    Args:
    - `action`: `"like"`, `"unlike"`, `"comment"`, or `"reply_comment"`.
    - `chat_name`: Optional 1-on-1 contact display name when targeting that contact's
      personal Moments album (`scope="contact"`). Omit or pass `None` for `"timeline"` or `"self"`.
    - `scope`: `"timeline"` (default when `chat_name` is `None`), `"contact"` (default when
      `chat_name` is set), or `"self"`.
    - `query`: Substring matching the Moment's caption text, shared link title, or location.
      On `scope="timeline"`, at least one of `author` or `query` is required (and pure-emoji
      `author` values also require `query`).
    - `author`: Optional author display name filter (`scope="timeline"` only).
    - `occurrence`: `1`-based match index scanning newest-to-oldest (`1` = newest matching Moment).
    - `comment_text`: Required non-empty comment or reply text for `action="comment"` and
      `action="reply_comment"` (must be `None` for `"like"` / `"unlike"`).
    - `reply_to_author`: Optional comment author display name when `action="reply_comment"`.
    - `reply_to_query`: Optional comment text substring when `action="reply_comment"`.
    - `comment_index`: Optional `1`-based `comment_index` from `read_moments` when
      `action="reply_comment"`. At least one of `reply_to_author`, `reply_to_query`, or
      `comment_index` is required for `"reply_comment"`. Replying to the logged-in user's
      own comment is blocked (`error_code="cannot_reply_to_self_comment"`) because clicking
      one's own comment in WeChat Moments triggers `Delete` instead of `Reply`.
    - `comment_occurrence`: `1`-based match index among comments matching `reply_to_author` /
      `reply_to_query` top-to-bottom (default `1`).
    - `confirm`: `False` (default) performs a zero-mutation dry-run verification; `True`
      executes the like, unlike (`status="already_liked"` / `"not_liked"` when already in
      the requested state), comment, or comment reply.

    Returns a dict with `ok`, `action`, `scope`, `chat_name`, `status` (`"dry_run"`,
    `"liked"`, `"already_liked"`, `"unliked"`, `"not_liked"`, `"commented"`, or `"replied"`),
    `dry_run`, `requires_confirmation`, `acted`, and `matched_moment` (plus `already_liked` /
    `would_act` on `"like"` / `"unlike"`, and `comment_text` / `matched_comment` on
    `"comment"` / `"reply_comment"`).
    """
    try:
        req = validate_interact_moment_arguments(
            action=action,
            chat_name=chat_name,
            scope=scope,
            query=query,
            author=author,
            occurrence=occurrence,
            comment_text=comment_text,
            reply_to_author=reply_to_author,
            reply_to_query=reply_to_query,
            comment_index=comment_index,
            comment_occurrence=comment_occurrence,
            confirm=confirm,
        )
    except MomentsError as v_exc:
        extra = {"chat_name": chat_name} if chat_name is not None else {}
        return _error_payload(v_exc.error_code, v_exc.message, **{**extra, **v_exc.extra})

    with _run_serialized():
        logger.info(
            "Tool interact_moment called (action=%r, scope=%r, chat=%r, author=%r, query=%r, occurrence=%r, confirm=%r)",
            req.action,
            req.scope,
            req.chat_name,
            req.author,
            req.query,
            req.occurrence,
            req.confirm,
        )
        try:
            return interact_moment_workflow(req)
        except MomentsError as m_exc:
            op_err = find_wechat_operation_error(m_exc)
            if op_err is not None:
                extra = {"chat_name": req.chat_name} if req.chat_name is not None else {}
                return _exception_error_payload(op_err, **extra)
            logger.warning(
                "interact_moment failed (%s) for action=%r scope=%r chat=%r: %s",
                m_exc.error_code,
                req.action,
                req.scope,
                req.chat_name,
                m_exc.message,
            )
            extra = {"chat_name": req.chat_name} if req.chat_name is not None else {}
            return _error_payload(m_exc.error_code, m_exc.message, **{**extra, **m_exc.extra})
        except Exception as exc:
            logger.exception(
                "Unexpected error in interact_moment (action=%r, scope=%r, chat=%r): %s",
                req.action,
                req.scope,
                req.chat_name,
                exc,
            )
            extra = {"chat_name": req.chat_name} if req.chat_name is not None else {}
            return _exception_error_payload(exc, **extra)


@mcp.tool(annotations=_ACTION_ANNOTATIONS)
def publish_moment(
    content: str = "",
    media_paths: list[str] | None = None,
    publish: bool = True,
) -> dict[str, Any]:
    """
    Publish a WeChat Moments post with text, local images/video, or both.

    Args:
    - `content`: Text caption for the Moment (required when `media_paths` is empty;
      optional when `media_paths` is provided).
    - `media_paths`: Optional list of local file paths — either 1..9 image files
      (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.heic`, `.bmp`, `.tiff`) attached in
      exact list order, OR 1 video file (`.mp4`, `.mov`, `.m4v`).
    - `publish`: If `True` (default), clicks "Post" to publish immediately; if `False`,
      populates the Moments composer and leaves the draft open for user review.

    Returns a dict with `ok`, `content`, `media_paths`, `media_count`, and `posted`.
    """
    with _run_serialized():
        logger.info(
            "Tool publish_moment called (content_length=%d, media_count=%d, publish=%s)",
            len(content) if isinstance(content, str) else -1,
            len(media_paths) if isinstance(media_paths, list) else 0,
            publish,
        )
        try:
            return _publish_moment(
                content=content,
                media_paths=media_paths,
                publish=publish,
            )
        except Exception as exc:
            logger.exception("Error in publish_moment: %s", exc)
            return _exception_error_payload(
                exc,
                content=content,
                media_paths=media_paths or [],
            )


def main() -> None:
    """
    Entry point for the WeChat MCP server.
    """
    parser = argparse.ArgumentParser(description="WeChat Helper MCP Server")
    parser.add_argument(
        "--mcp-debug",
        action="store_true",
        help="Enable detailed MCP protocol debugging logs",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "streamable-http", "sse"],
        default="stdio",
        help="Transport protocol to use (default: stdio)",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for streamable-http and sse transports (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Bind port for streamable-http and sse transports (default: 8000)",
    )

    args = parser.parse_args()

    if args.mcp_debug:
        logging.getLogger().setLevel(logging.DEBUG)
        for logger_name in ("mcp", "anyio", "httpx", "httpcore"):
            logging.getLogger(logger_name).setLevel(logging.DEBUG)
        logger.setLevel(logging.DEBUG)

        debug_formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - "
            "%(funcName)s:%(lineno)d - %(message)s"
        )
        for handler in logging.getLogger().handlers:
            handler.setFormatter(debug_formatter)
        for handler in logger.handlers:
            if isinstance(handler, logging.StreamHandler) and not isinstance(
                handler, logging.FileHandler
            ):
                handler.setLevel(logging.DEBUG)
                handler.setFormatter(debug_formatter)

    logger.info("Starting WeChat Helper MCP Server")
    logger.info("Transport: %s", args.transport)
    logger.info("MCP Debug mode: %s", args.mcp_debug)

    if args.transport == "stdio":
        mcp.run()
    elif args.transport == "streamable-http":
        mcp.run(transport="streamable-http", host=args.host, port=args.port)
    elif args.transport == "sse":
        mcp.run(transport="sse", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
