from __future__ import annotations

import argparse
from importlib.metadata import PackageNotFoundError, version
import logging
import threading
from typing import Any

from mcp.server.mcpserver import MCPServer

from .logging_config import logger
from .add_contact_by_wechat_id_utils import (
    add_contact_by_wechat_id as _add_contact_by_wechat_id,
)
from .fetch_messages_by_chat_utils import ChatMessage, fetch_recent_messages
from .publish_moment_utils import (
    publish_moment_without_media as _publish_moment_without_media,
)
from .reply_to_messages_by_chat_utils import send_message
from .wechat_accessibility import get_current_chat_name, open_chat_for_contact

try:
    _PACKAGE_VERSION = version("wechat-mcp-server")
except PackageNotFoundError:
    _PACKAGE_VERSION = "0.2.0"

mcp = MCPServer("WeChat Helper MCP Server", version=_PACKAGE_VERSION)
# mcp 2.x dispatches sync tools onto AnyIO worker threads; serialize physical
# WeChat window/clipboard interactions across concurrent tool invocations.
_WECHAT_GUI_LOCK = threading.RLock()


@mcp.tool()
def fetch_messages_by_chat(
    chat_name: str,
    last_n: int = 50,
) -> list[dict[str, Any]]:
    """
    Fetch recent messages for a specific chat (contact or group).

    This will:
    - Look for the chat in the left sidebar session list
    - If found, click it to open the chat
    - If not found, search for the chat via the search box
    - Once the chat is open, retrieve recent messages from that chat
    """
    with _WECHAT_GUI_LOCK:
        try:
            logger.info("Tool fetch_messages_by_chat called for chat=%s", chat_name)
            current_chat = get_current_chat_name()
            same_chat = current_chat == chat_name if current_chat is not None else False
            logger.info(
                "Current chat title=%r, target=%r, same_chat=%s",
                current_chat,
                chat_name,
                same_chat,
            )
            if not same_chat:
                open_result = open_chat_for_contact(chat_name)
                if isinstance(open_result, dict) and open_result.get("error"):
                    # No exact match; surface candidates instead of forcing a chat.
                    logger.info(
                        "open_chat_for_contact returned candidates for chat=%s; "
                        "skipping message fetch",
                        chat_name,
                    )
                    enriched = dict(open_result)
                    enriched.setdefault("tool", "fetch_messages_by_chat")
                    return [enriched]

            messages: list[ChatMessage] = fetch_recent_messages(last_n=last_n)
            result = [msg.to_dict() for msg in messages]
            logger.info("Returning %d messages for chat=%s", len(result), chat_name)
            return result
        except Exception as exc:
            logger.exception(
                "Error in fetch_messages_by_chat for chat=%s: %s",
                chat_name,
                exc,
            )
            return [
                {
                    "error": str(exc),
                    "chat_name": chat_name,
                }
            ]


@mcp.tool()
def reply_to_messages_by_chat(
    chat_name: str,
    reply_message: str | None = None,
) -> dict[str, Any]:
    """
    Optionally send a reply to a chat (contact or group).

    This tool is designed to be driven by the LLM using this MCP:
    - Call fetch_messages_by_chat first to inspect conversation history.
    - Have the LLM compose a reply string.
    - Call this tool with that reply string to send it.

    If reply_message is None or empty, no message is sent; the tool still
    ensures the chat is open.
    """
    logger.info(
        "Tool reply_to_messages_by_chat called for chat=%s (has_reply=%s)",
        chat_name,
        bool(reply_message),
    )
    with _WECHAT_GUI_LOCK:
        try:
            current_chat = get_current_chat_name()
            same_chat = current_chat == chat_name if current_chat is not None else False
            logger.info(
                "Current chat title=%r, target=%r, same_chat=%s",
                current_chat,
                chat_name,
                same_chat,
            )
            if not same_chat:
                open_result = open_chat_for_contact(chat_name)
                if isinstance(open_result, dict) and open_result.get("error"):
                    logger.info(
                        "open_chat_for_contact returned candidates for chat=%s; "
                        "skipping reply send",
                        chat_name,
                    )
                    enriched: dict[str, Any] = {
                        "error": open_result.get("error"),
                        "chat_name": chat_name,
                        "candidates": open_result.get("candidates", {}),
                        "reply_message": reply_message,
                        "sent": False,
                        "tool": "reply_to_messages_by_chat",
                    }
                    return enriched

            sent = False
            if reply_message is not None and reply_message.strip():
                send_message(reply_message)
                sent = True
                logger.info(
                    "Reply sent to chat=%s; message length=%d",
                    chat_name,
                    len(reply_message),
                )

            return {
                "chat_name": chat_name,
                "reply_message": reply_message,
                "sent": sent,
            }
        except Exception as exc:
            logger.exception(
                "Error in reply_to_messages_by_chat for chat=%s: %s",
                chat_name,
                exc,
            )
            return {
                "error": str(exc),
                "chat_name": chat_name,
            }


@mcp.tool()
def add_contact_by_wechat_id(
    wechat_id: str,
    friending_msg: str | None = None,
    remark: str | None = None,
    tags: str | None = None,
    privacy: str | None = None,
    hide_my_posts: bool = False,
    hide_their_posts: bool = False,
) -> dict[str, Any]:
    """
    Add a new contact using a WeChat ID.

    This tool automates the WeChat flow:
    - Type the given WeChat ID into the global search box.
    - Click the "Search Weixin ID" card in the search results popup.
    - In the "Add Contacts" window, click "Add to Contacts".
    - In the "Send Friend Request" window, optionally customize the
      friending message, remark, and privacy options, then confirm.

    The `privacy` argument controls the "Privacy" section of the
    friend-request window:
    - "all" (default) selects "Chats, Moments, WeRun, etc." and applies
      the `hide_my_posts` / `hide_their_posts` flags.
    - "chats_only" selects "Chats Only" and ignores the hide flags.
    """
    logger.info(
        "Tool add_contact_by_wechat_id called for ID=%s (privacy=%r, hide_my_posts=%s, hide_their_posts=%s)",
        wechat_id,
        privacy,
        hide_my_posts,
        hide_their_posts,
    )
    with _WECHAT_GUI_LOCK:
        try:
            result = _add_contact_by_wechat_id(
                wechat_id=wechat_id,
                friending_msg=friending_msg,
                remark=remark,
                tags=tags,
                privacy=privacy,
                hide_my_posts=hide_my_posts,
                hide_their_posts=hide_their_posts,
            )
            return result
        except Exception as exc:
            logger.exception(
                "Error in add_contact_by_wechat_id for ID=%s: %s",
                wechat_id,
                exc,
            )
            return {
                "error": str(exc),
                "wechat_id": wechat_id,
            }


@mcp.tool()
def publish_moment_without_media(
    content: str,
    publish: bool = True,
) -> dict[str, Any]:
    """
    Publish a Moments post containing only text (no media).

    This will:
    - Open the main WeChat window and click the "Moments" button.
    - Long-press the "Post" button in the Moments window to open the
      composer sheet.
    - Fill the text entry area with the provided content.
    - If `publish` is True (default), click the "Post" button in the
      sheet to publish the moment; if False, leave the composer open
      without sending.
    """
    logger.info(
        "Tool publish_moment_without_media called (content_length=%d, publish=%s)",
        len(content) if isinstance(content, str) else -1,
        publish,
    )
    with _WECHAT_GUI_LOCK:
        try:
            result = _publish_moment_without_media(content=content, publish=publish)
            return result
        except Exception as exc:
            logger.exception("Error in publish_moment_without_media: %s", exc)
            return {
                "error": str(exc),
                "content": content,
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
        for logger_name in ("mcp", "anyio", "httpx", "httpx2"):
            logging.getLogger(logger_name).setLevel(logging.DEBUG)
        logger.setLevel(logging.DEBUG)

        debug_formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - "
            "%(funcName)s:%(lineno)d - %(message)s"
        )
        for handler in logging.getLogger().handlers:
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
