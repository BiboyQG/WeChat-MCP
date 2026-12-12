from __future__ import annotations

import argparse
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version
import logging
import threading
from typing import Any, Iterator, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .add_contact_by_wechat_id_utils import (
    add_contact_by_wechat_id as _add_contact_by_wechat_id,
)
from .edit_chat_info_utils import (
    ChatInfoEditError,
    edit_contact_info as _edit_contact_info,
    edit_group_chat_info as _edit_group_chat_info,
)
from .fetch_messages_by_chat_utils import fetch_messages_page
from .logging_config import logger
from .publish_moment_utils import publish_moment as _publish_moment
from .reply_to_messages_by_chat_utils import (
    QuoteReplyError,
    send_messages,
    send_quoted_messages,
)
from .wechat_accessibility import (
    FILE_TRANSFER_NAMES,
    get_current_chat_name,
    inspect_recent_chats,
    open_chat_for_contact,
    wechat_turn_cache,
)

try:
    _PACKAGE_VERSION = version("wechat-mcp-server")
except PackageNotFoundError:
    _PACKAGE_VERSION = "0.3.0"

_SERVER_INSTRUCTIONS = (
    "Automate WeChat for Mac via native Vision OCR and synthetic input. "
    "Recommended agent workflow: "
    "(1) Call list_recent_chats when you need the active chat title or visible recent sessions. "
    "(2) Call fetch_messages_by_chat(chat_name, limit=..., offset=0) before replying; if more older context "
    "is needed and has_more is true, call again with offset=next_offset so newer messages already in context "
    "are not duplicated. "
    "(3) When error_code is 'chat_not_found', pick an exact display name from candidates (or ask the user to "
    "disambiguate) instead of guessing. "
    "(4) Keep replies natural for instant messaging (no surrounding quotes or speaker prefixes); pass a "
    "list[str] to reply_to_messages_by_chat when sending multiple short bubbles in one turn, and set "
    "quote_message (with optional quote_sender / quote_occurrence) when quoting a specific earlier message. "
    "(5) Use edit_contact_info (remark / description) for 1-on-1 contacts and edit_group_chat_info "
    "(local group_remark / my_alias_in_group) for groups; after changing a remark, use the returned "
    "`chat_name` for subsequent calls."
)

mcp = MCPServer(
    "WeChat Helper MCP Server",
    version=_PACKAGE_VERSION,
    instructions=_SERVER_INSTRUCTIONS,
)
# mcp 2.x dispatches sync tools onto AnyIO worker threads; serialize physical
# WeChat window/clipboard interactions across concurrent tool invocations.
_WECHAT_GUI_LOCK = threading.RLock()

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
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
_GROUP_EDIT_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)


@contextmanager
def _run_serialized() -> Iterator[None]:
    """Serialize physical WeChat GUI operations and enable turn-scoped frame caching."""
    with _WECHAT_GUI_LOCK, wechat_turn_cache():
        yield


def _reply_failure(
    chat_name: Any,
    error_code: str,
    error: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if extra:
        payload.update(extra)
    payload.update(
        {
            "ok": False,
            "error_code": error_code,
            "error": error,
            "chat_name": chat_name,
            "sent": False,
            "sent_count": 0,
            "sent_messages": [],
        }
    )
    return payload


def _resolve_or_open_chat(target_name: str) -> tuple[str | None, dict[str, Any] | None]:
    """
    Ensure `target_name` is open in WeChat (reusing the active chat case-insensitively),
    returning `(resolved_chat_name, error_payload)`.
    """
    cleaned = target_name.strip()
    if not cleaned:
        return None, {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "chat_name must be a non-empty string",
            "chat_name": target_name,
        }

    current_chat = get_current_chat_name()
    same_chat = current_chat is not None and (
        current_chat.casefold() == cleaned.casefold()
        or (
            current_chat.casefold() in FILE_TRANSFER_NAMES
            and cleaned.casefold() in FILE_TRANSFER_NAMES
        )
    )
    logger.info(
        "Current chat title=%r, target=%r, same_chat=%s",
        current_chat,
        cleaned,
        same_chat,
    )
    if same_chat and current_chat is not None:
        return current_chat, None

    open_result = open_chat_for_contact(cleaned)
    if isinstance(open_result, dict) and open_result.get("error"):
        candidates = open_result.get("candidates", {"contacts": [], "group_chats": []})
        return None, {
            "ok": False,
            "error_code": "chat_not_found",
            "error": (
                f"No exact chat match for {cleaned!r}. "
                "Select an exact display name from `candidates` (or ask the user to clarify) and retry."
            ),
            "chat_name": cleaned,
            "candidates": candidates,
        }

    if isinstance(open_result, dict) and open_result.get("chat_name"):
        resolved = str(open_result["chat_name"])
    elif isinstance(open_result, str) and open_result.strip():
        resolved = open_result.strip()
    else:
        resolved = get_current_chat_name() or cleaned
    return resolved, None


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def list_recent_chats() -> dict[str, Any]:
    """
    Inspect WeChat's currently open chat and visible recent sessions in the left sidebar.

    Read-only single-frame snapshot (no clicks or scrolling). Use this first when the
    user refers to "the current chat", "recent messages", or an approximate contact/group
    name whose exact WeChat display title is unknown.

    Returns a dict with:
    - `ok`: bool
    - `current_chat`: active chat header title, or None if no chat pane is open
    - `sidebar_collapsed`: True when the window is shrunk to avatar-only sidebar mode (<110pt)
    - `recent_chats`: visible session display names ordered most-recent first (top-to-bottom)
    """
    with _run_serialized():
        try:
            logger.info("Tool list_recent_chats called")
            info = inspect_recent_chats()
            return {"ok": True, **info}
        except Exception as exc:
            logger.exception("Error in list_recent_chats: %s", exc)
            return {
                "ok": False,
                "error_code": "unexpected_error",
                "error": str(exc),
            }


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def fetch_messages_by_chat(
    chat_name: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """
    Fetch messages from a WeChat chat (contact or group) with non-overlapping pagination.

    Args:
    - `chat_name`: Exact display name of the contact or group. Omit or pass None to read
      from whichever chat is currently open in WeChat.
    - `limit`: Maximum number of messages to return in this page (`1..200`, default `50`).
    - `offset`: Number of newest messages at the bottom of the chat to skip (`>= 0`, default `0`).
      For example, after calling with `limit=50, offset=0`, pass `limit=50, offset=50` (or
      `offset=next_offset`) to fetch the *preceding* 50 older messages without re-returning
      the newest 50 messages already in your context window.

    Returns a dict with:
    - `ok`: bool
    - `chat_name`: resolved chat title
    - `messages`: list of `{"sender": "ME" | "OTHER" | "UNKNOWN", "text": str}` ordered oldest -> newest
    - `returned_count`, `offset`, `limit`
    - `has_more`: True if older messages exist above this page
    - `next_offset`: integer offset to pass on the next call when `has_more` is True, else None
    - On exact-match miss: `ok=False`, `error_code="chat_not_found"`, and `candidates`.
    """
    with _run_serialized():
        try:
            logger.info(
                "Tool fetch_messages_by_chat called (chat=%r, limit=%r, offset=%r)",
                chat_name,
                limit,
                offset,
            )
            if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 200):
                return {
                    "ok": False,
                    "error_code": "invalid_argument",
                    "error": "limit must be an integer between 1 and 200",
                    "chat_name": chat_name,
                }
            if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
                return {
                    "ok": False,
                    "error_code": "invalid_argument",
                    "error": "offset must be a non-negative integer",
                    "chat_name": chat_name,
                }

            if chat_name is None:
                resolved_chat = get_current_chat_name()
                if resolved_chat is None:
                    return {
                        "ok": False,
                        "error_code": "no_active_chat",
                        "error": (
                            "No chat is currently open in WeChat. Pass `chat_name` or "
                            "call `list_recent_chats` to inspect available sessions."
                        ),
                        "chat_name": None,
                    }
            else:
                resolved_chat, err_payload = _resolve_or_open_chat(chat_name)
                if err_payload is not None or resolved_chat is None:
                    return err_payload or {
                        "ok": False,
                        "error_code": "chat_not_found",
                        "error": f"Could not open chat {chat_name!r}",
                        "chat_name": chat_name,
                    }

            page = fetch_messages_page(limit=limit, offset=offset)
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
            return {
                "ok": False,
                "error_code": "unexpected_error",
                "error": str(exc),
                "chat_name": chat_name,
            }


@mcp.tool(annotations=_ACTION_ANNOTATIONS)
def reply_to_messages_by_chat(
    chat_name: str,
    reply_message: str | list[str] | None = None,
    quote_message: str | None = None,
    quote_sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    quote_occurrence: int = 1,
) -> dict[str, Any]:
    """
    Open a WeChat chat and optionally send one or multiple sequential reply bubbles,
    with optional quote-reply targeting an earlier message in the chat.

    Args:
    - `chat_name`: Exact contact or group display name (required to prevent sending to
      the wrong chat; call `list_recent_chats` first if you need the active chat's name).
    - `reply_message`:
      - `str`: send a single message bubble.
      - `list[str]`: send multiple short conversational bubbles in order within a single
        tool call (when `quote_message` is set, the first bubble carries the quote and
        remaining bubbles send right after it).
      - `None` or empty: open/focus `chat_name` without sending any message (invalid
        when `quote_message` is set).
    - `quote_message`: Optional text (exact message or distinctive substring from
      `fetch_messages_by_chat`) of the message bubble to quote. Short tokens (`<=4` ASCII
      chars like `"ok"` or `<=2` CJK chars like `"好的"`) match full bubble text only.
    - `quote_sender`: Optional sender filter (`"ME"`, `"OTHER"`, or `"UNKNOWN"`) to
      disambiguate repeated messages.
    - `quote_occurrence`: `1`-based match index scanning newest-to-oldest (`1` = most
      recent matching bubble, `2` = second most recent).

    Returns a dict with `ok`, `chat_name`, `sent`, `sent_count`, and `sent_messages`
    (plus `quoted` when `quote_message` is used, or `ok=False, error_code=...` on error).
    """
    with _run_serialized():
        logger.info(
            "Tool reply_to_messages_by_chat called for chat=%r (has_reply=%s, has_quote=%s)",
            chat_name,
            bool(reply_message),
            quote_message is not None,
        )
        try:
            if not isinstance(chat_name, str) or not chat_name.strip():
                return _reply_failure(
                    chat_name,
                    "invalid_argument",
                    "chat_name must be a non-empty string",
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
                )

            if quote_message is not None:
                if not isinstance(quote_message, str) or not quote_message.strip():
                    return _reply_failure(
                        chat_name,
                        "invalid_argument",
                        "quote_message must be a non-empty string when provided",
                    )
                if not bubbles:
                    return _reply_failure(
                        chat_name,
                        "invalid_argument",
                        "reply_message must be non-empty when quote_message is provided",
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
                    )

            resolved_chat, err_payload = _resolve_or_open_chat(chat_name)
            if err_payload is not None or resolved_chat is None:
                err_dict = err_payload or {}
                return _reply_failure(
                    err_dict.get("chat_name", chat_name),
                    str(err_dict.get("error_code", "chat_not_found")),
                    str(err_dict.get("error", f"Could not open chat {chat_name!r}")),
                    extra=err_dict,
                )

            if quote_message is not None:
                sent_messages, quoted_info = send_quoted_messages(
                    bubbles,
                    quote_message=quote_message,
                    quote_sender=quote_sender,
                    quote_occurrence=quote_occurrence,
                )
                return {
                    "ok": True,
                    "chat_name": resolved_chat,
                    "sent": bool(sent_messages),
                    "sent_count": len(sent_messages),
                    "sent_messages": sent_messages,
                    "quoted": quoted_info,
                }

            sent_messages = send_messages(bubbles) if bubbles else []
            return {
                "ok": True,
                "chat_name": resolved_chat,
                "sent": bool(sent_messages),
                "sent_count": len(sent_messages),
                "sent_messages": sent_messages,
            }
        except QuoteReplyError as q_exc:
            logger.warning(
                "Quote reply failed for chat=%r (%s): %s",
                chat_name,
                q_exc.error_code,
                q_exc.message,
            )
            return _reply_failure(chat_name, q_exc.error_code, q_exc.message)
        except Exception as exc:
            logger.exception(
                "Error in reply_to_messages_by_chat for chat=%r: %s",
                chat_name,
                exc,
            )
            return _reply_failure(chat_name, "unexpected_error", str(exc))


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
        try:
            if not isinstance(chat_name, str) or not chat_name.strip():
                return {
                    "ok": False,
                    "error_code": "invalid_argument",
                    "error": "chat_name must be a non-empty string",
                    "chat_name": chat_name,
                }
            return _edit_contact_info(
                chat_name=chat_name,
                remark=remark,
                description=description,
            )
        except ChatInfoEditError as c_exc:
            logger.warning(
                "edit_contact_info failed for chat=%r (%s): %s",
                chat_name,
                c_exc.error_code,
                c_exc.message,
            )
            payload: dict[str, Any] = {
                "ok": False,
                "error_code": c_exc.error_code,
                "error": c_exc.message,
                "chat_name": chat_name,
            }
            if c_exc.extra:
                payload.update(c_exc.extra)
            return payload
        except Exception as exc:
            logger.exception("Error in edit_contact_info for chat=%r: %s", chat_name, exc)
            return {
                "ok": False,
                "error_code": "unexpected_error",
                "error": str(exc),
                "chat_name": chat_name,
            }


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
        try:
            if not isinstance(chat_name, str) or not chat_name.strip():
                return {
                    "ok": False,
                    "error_code": "invalid_argument",
                    "error": "chat_name must be a non-empty string",
                    "chat_name": chat_name,
                }
            return _edit_group_chat_info(
                chat_name=chat_name,
                group_remark=group_remark,
                my_alias_in_group=my_alias_in_group,
            )
        except ChatInfoEditError as g_exc:
            logger.warning(
                "edit_group_chat_info failed for chat=%r (%s): %s",
                chat_name,
                g_exc.error_code,
                g_exc.message,
            )
            payload: dict[str, Any] = {
                "ok": False,
                "error_code": g_exc.error_code,
                "error": g_exc.message,
                "chat_name": chat_name,
            }
            if g_exc.extra:
                payload.update(g_exc.extra)
            return payload
        except Exception as exc:
            logger.exception(
                "Error in edit_group_chat_info for chat=%r: %s", chat_name, exc
            )
            return {
                "ok": False,
                "error_code": "unexpected_error",
                "error": str(exc),
                "chat_name": chat_name,
            }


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
            return {
                "ok": False,
                "error_code": "unexpected_error",
                "error": str(exc),
                "wechat_id": wechat_id,
            }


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
            return {
                "ok": False,
                "error_code": "unexpected_error",
                "error": str(exc),
                "content": content,
                "media_paths": media_paths or [],
            }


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
