from __future__ import annotations

from contextlib import contextmanager
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import sys
import threading

import anyio
from mcp import Client, StdioServerParameters
from PIL import Image
import pytest

from conftest import make_dark_wechat_window, make_snapshot, paint_text_box
from wechat_mcp.edit_chat_info_utils import ChatInfoEditError
import wechat_mcp.logging_config as log_cfg
import wechat_mcp.mcp_server as server_mod
import wechat_mcp.reply_to_messages_by_chat_utils as reply_mod
import wechat_mcp.wechat_accessibility as wx_ax
from wechat_mcp.wechat_vision import MainWindowLayout, OCRTextBox, Rect, WindowSnapshot


def _extract_payload(call_result) -> dict:
    if getattr(call_result, "structured_content", None):
        return dict(call_result.structured_content)
    text_blocks = [c.text for c in call_result.content if hasattr(c, "text")]
    assert text_blocks
    return json.loads(text_blocks[0])


def test_mcp_v2_tools_annotations_schemas_and_ergonomics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    open_calls: list[str] = []
    sent_batches: list[list[str]] = []

    list_calls: list[tuple[int | None, bool]] = []
    monkeypatch.setattr(
        server_mod,
        "inspect_recent_chats",
        lambda limit=None, unread_only=False: (
            list_calls.append((limit, unread_only))
            or {
                "current_chat": "File Transfer",
                "sidebar_collapsed": False,
                "recent_chats": [
                    {
                        "chat_name": "File Transfer",
                        "time": "14:20",
                        "preview": "[Draft] notes",
                        "unread": False,
                        "has_draft": True,
                    },
                    {
                        "chat_name": "Lab Sync",
                        "time": "13:05",
                        "preview": "[Someone@me] [3 messages] Alice: review",
                        "unread": True,
                        "unread_badge": "dot",
                        "unread_count": 3,
                        "mentioned_me": True,
                    },
                ][: limit if limit is not None else 2],
                "returned_count": 1 if limit == 1 else 2,
                "scanned_count": 2,
                "has_more": False,
            }
        ),
    )
    monkeypatch.setattr(server_mod, "get_current_chat_name", lambda: "File Transfer")
    monkeypatch.setattr(
        server_mod,
        "open_chat_for_contact",
        lambda name: (
            open_calls.append(name)
            or {"error": "not found", "candidates": {"contacts": ["File Transfer"], "group_chats": []}}
        ),
    )
    fetch_calls: list[tuple[int, int, bool, bool]] = []
    monkeypatch.setattr(
        server_mod,
        "fetch_messages_page",
        lambda limit=50, offset=0, expand_forwarded=True, transcribe_voice=True: (
            fetch_calls.append((limit, offset, expand_forwarded, transcribe_voice))
            or {
                "messages": [{"sender": "ME", "text": f"msg@{offset}"}],
                "returned_count": 1,
                "offset": offset,
                "limit": limit,
                "has_more": offset < 50,
                "next_offset": (offset + 1) if offset < 50 else None,
            }
        ),
    )
    monkeypatch.setattr(
        server_mod,
        "send_messages",
        lambda msgs: (sent_batches.append(list(msgs)) or list(msgs)),
    )
    info_calls: list[str | None] = []
    monkeypatch.setattr(
        server_mod,
        "get_chat_info_for_open_chat",
        lambda resolved_chat=None: (
            info_calls.append(resolved_chat)
            or {
                "ok": True,
                "chat_name": resolved_chat or "File Transfer",
                "chat_type": "builtin",
                "drawer_available": False,
                "mute_notifications": None,
                "pin_to_top": None,
            }
        ),
    )
    dl_calls: list[dict[str, object]] = []
    search_calls: list[dict[str, object]] = []
    forward_calls: list[dict[str, object]] = []
    read_moments_calls: list[dict[str, object]] = []
    interact_moment_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        server_mod,
        "read_moments_workflow",
        lambda req: (
            read_moments_calls.append(
                {
                    "chat_name": req.chat_name,
                    "scope": req.scope,
                    "limit": req.limit,
                    "offset": req.offset,
                    "include_interactions": req.include_interactions,
                }
            )
            or {
                "ok": True,
                "scope": req.scope,
                "chat_name": req.chat_name,
                "self_nickname": "Tester",
                "order": "newest_first",
                "visibility_notice": None,
                "moments": [
                    {
                        "index": req.offset + 1,
                        "author": req.chat_name or "Alice",
                        "text": "Sunny afternoon walk",
                        "time": "2 hours ago",
                        "media_type": "image",
                        "media_count": 2,
                        "interactions_loaded": req.include_interactions,
                        **(
                            {
                                "likes": ["Bob"],
                                "comments": [
                                    {
                                        "comment_index": 1,
                                        "author": "Bob",
                                        "reply_to": None,
                                        "text": "Great view!",
                                    }
                                ],
                            }
                            if req.include_interactions
                            else {}
                        ),
                    }
                ],
                "returned_count": 1,
                "offset": req.offset,
                "limit": req.limit,
                "has_more": False,
                "next_offset": None,
            }
        ),
    )
    monkeypatch.setattr(
        server_mod,
        "interact_moment_workflow",
        lambda req: (
            interact_moment_calls.append(
                {
                    "action": req.action,
                    "chat_name": req.chat_name,
                    "scope": req.scope,
                    "query": req.query,
                    "author": req.author,
                    "occurrence": req.occurrence,
                    "comment_text": req.comment_text,
                    "reply_to_author": req.reply_to_author,
                    "confirm": req.confirm,
                }
            )
            or {
                "ok": True,
                "action": req.action,
                "scope": req.scope,
                "chat_name": req.chat_name,
                "status": "liked" if (req.confirm and req.action == "like") else "dry_run",
                "dry_run": not req.confirm,
                "requires_confirmation": not req.confirm,
                "acted": bool(req.confirm),
                "matched_moment": {
                    "author": req.author or req.chat_name or "Alice",
                    "time": "2 hours ago",
                    "text": req.query or "Sunny afternoon walk",
                    "media_type": "image",
                },
            }
        ),
    )
    monkeypatch.setattr(server_mod, "dismiss_stale_session_pickers", lambda: 0)
    monkeypatch.setattr(
        server_mod,
        "forward_message_from_open_chat",
        lambda *, resolved_from_chat, req, pre_cleaned=False: (
            forward_calls.append(
                {
                    "from_chat_name": resolved_from_chat,
                    "to_chat_names": list(req.to_chat_names),
                    "query": req.query,
                    "message_type": req.message_type,
                    "confirm_forward": req.confirm_forward,
                    "leave_message": req.leave_message,
                }
            )
            or {
                "ok": True,
                "status": "forwarded" if req.confirm_forward else "dry_run",
                "forwarded": req.confirm_forward,
                "dry_run": not req.confirm_forward,
                "requires_confirmation": not req.confirm_forward,
                "from_chat_name": resolved_from_chat,
                "to_chat_names": list(req.to_chat_names),
                "recipient_count": len(req.to_chat_names),
                "matched_message": {
                    "sender": req.sender or "ME",
                    "message_type": "text" if req.message_type == "any" else req.message_type,
                    "text": req.query or "hello",
                },
                "leave_message": req.leave_message,
            }
        ),
    )
    monkeypatch.setattr(
        server_mod,
        "search_chat_messages_workflow",
        lambda query, chat_name=None, limit=20, offset=0, max_chats=5: (
            search_calls.append(
                {
                    "query": query,
                    "chat_name": chat_name,
                    "limit": limit,
                    "offset": offset,
                    "max_chats": max_chats,
                }
            )
            or {
                "ok": True,
                "query": query.strip(),
                "scope": "chat" if chat_name else "global",
                "order": "newest_first",
                **({"chat_name": chat_name.strip(), "total_matches": 1} if chat_name else {}),
                "matches": [
                    {
                        "chat_name": (chat_name.strip() if chat_name else "File Transfer"),
                        "sender": "Alice",
                        "time": "14:20",
                        "text": f"hit:{query.strip()}",
                    }
                ],
                "matched_chats": [
                    {
                        "chat_name": (chat_name.strip() if chat_name else "File Transfer"),
                        "match_count": 1,
                        "returned_count": 1,
                    }
                ],
                "returned_count": 1,
                "offset": offset,
                "limit": limit,
                "has_more": False,
                "next_offset": None,
            }
        ),
    )
    monkeypatch.setattr(
        server_mod,
        "download_chat_media_from_open_chat",
        lambda resolved_chat, *, output_dir, query=None, media_type="any", sender=None, occurrence=1: (
            dl_calls.append(
                {
                    "chat_name": resolved_chat,
                    "output_dir": str(output_dir),
                    "query": query,
                    "media_type": media_type,
                    "sender": sender,
                    "occurrence": occurrence,
                }
            )
            or {
                "ok": True,
                "chat_name": resolved_chat,
                "saved_path": str(output_dir / "wechat_mcp_test_card.png"),
                "filename": "wechat_mcp_test_card.png",
                "media_type": "image" if media_type == "any" else media_type,
                "mime_type": "image/png",
                "size_bytes": 2116,
                "sender": sender or "ME",
                "matched_text": query,
                "width": 240,
                "height": 120,
            }
        ),
    )

    async def _run() -> None:
        async with Client(server_mod.mcp) as client:
            assert client.instructions and "offset=next_offset" in client.instructions
            tools_res = await client.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            assert set(by_name.keys()) == {
                "list_recent_chats",
                "fetch_messages_by_chat",
                "search_chat_messages",
                "search_chat_history",
                "get_chat_info",
                "download_chat_media",
                "read_chat_link",
                "reply_to_messages_by_chat",
                "forward_message_by_chat",
                "edit_contact_info",
                "edit_group_chat_info",
                "add_contact_by_wechat_id",
                "read_moments",
                "interact_moment",
                "publish_moment",
            }
            rm_props = by_name["read_moments"].input_schema["properties"]
            assert rm_props["limit"]["default"] == 10
            assert rm_props["offset"]["default"] == 0
            assert rm_props["include_interactions"]["default"] is True
            assert by_name["read_moments"].annotations.read_only_hint is True
            assert by_name["read_moments"].annotations.open_world_hint is False
            im_props = by_name["interact_moment"].input_schema["properties"]
            assert im_props["action"]["enum"] == [
                "like",
                "unlike",
                "comment",
                "reply_comment",
            ]
            assert im_props["confirm"]["default"] is False
            assert im_props["occurrence"]["default"] == 1
            assert by_name["interact_moment"].annotations.read_only_hint is False
            assert by_name["interact_moment"].annotations.open_world_hint is True
            link_props = by_name["read_chat_link"].input_schema["properties"]
            assert link_props["include_content"]["default"] is True
            assert link_props["max_scrolls"]["default"] == 2
            assert by_name["read_chat_link"].annotations.read_only_hint is True
            assert by_name["read_chat_link"].annotations.open_world_hint is True
            fwd_props = by_name["forward_message_by_chat"].input_schema["properties"]
            assert "to_chat_name" in fwd_props
            assert fwd_props["confirm_forward"]["default"] is False
            assert fwd_props["message_type"]["enum"] == [
                "any",
                "text",
                "image",
                "file",
                "card",
                "video",
            ]
            assert by_name["forward_message_by_chat"].annotations.read_only_hint is False
            assert by_name["forward_message_by_chat"].annotations.open_world_hint is True
            search_props = by_name["search_chat_messages"].input_schema["properties"]
            assert "query" in search_props
            assert search_props["limit"]["default"] == 20
            assert search_props["offset"]["default"] == 0
            assert search_props["max_chats"]["default"] == 5
            assert by_name["search_chat_messages"].annotations.read_only_hint is True
            assert by_name["search_chat_messages"].annotations.open_world_hint is False
            dl_props = by_name["download_chat_media"].input_schema["properties"]
            assert dl_props["media_type"]["enum"] == ["any", "image", "file"]
            assert dl_props["occurrence"]["default"] == 1
            assert by_name["download_chat_media"].annotations.read_only_hint is False
            assert by_name["download_chat_media"].annotations.open_world_hint is False
            assert "media_paths" in by_name["publish_moment"].input_schema["properties"]
            fetch_props = by_name["fetch_messages_by_chat"].input_schema["properties"]
            assert "expand_forwarded" in fetch_props
            assert fetch_props["expand_forwarded"]["default"] is True
            assert "transcribe_voice" in fetch_props
            assert fetch_props["transcribe_voice"]["default"] is True
            reply_props = by_name["reply_to_messages_by_chat"].input_schema["properties"]
            assert "quote_message" in reply_props
            assert "quote_sender" in reply_props
            assert "quote_occurrence" in reply_props
            assert "file_paths" in reply_props
            assert "group_name" not in by_name["edit_group_chat_info"].input_schema["properties"]

            # Read-only vs local/open-world action annotations
            assert by_name["list_recent_chats"].annotations.read_only_hint is True
            assert by_name["fetch_messages_by_chat"].annotations.read_only_hint is True
            assert by_name["get_chat_info"].annotations.read_only_hint is True
            assert by_name["reply_to_messages_by_chat"].annotations.read_only_hint is False
            assert by_name["edit_contact_info"].annotations.idempotent_hint is True
            assert by_name["edit_contact_info"].annotations.open_world_hint is False
            assert by_name["edit_group_chat_info"].annotations.idempotent_hint is True
            assert by_name["edit_group_chat_info"].annotations.open_world_hint is True
            assert by_name["add_contact_by_wechat_id"].annotations.read_only_hint is False

            # Explicit enum in JSON schema for privacy and no dead tags field
            add_props = by_name["add_contact_by_wechat_id"].input_schema["properties"]
            assert "tags" not in add_props
            assert add_props["privacy"]["enum"] == ["all", "chats_only"]

            # 1. list_recent_chats (schema, default call, filtered call, invalid arguments)
            list_props = by_name["list_recent_chats"].input_schema["properties"]
            assert "limit" in list_props
            assert list_props["unread_only"]["default"] is False
            r_list = _extract_payload(await client.call_tool("list_recent_chats", {}))
            assert r_list == {
                "ok": True,
                "current_chat": "File Transfer",
                "sidebar_collapsed": False,
                "recent_chats": [
                    {
                        "chat_name": "File Transfer",
                        "time": "14:20",
                        "preview": "[Draft] notes",
                        "unread": False,
                        "has_draft": True,
                    },
                    {
                        "chat_name": "Lab Sync",
                        "time": "13:05",
                        "preview": "[Someone@me] [3 messages] Alice: review",
                        "unread": True,
                        "unread_badge": "dot",
                        "unread_count": 3,
                        "mentioned_me": True,
                    },
                ],
                "returned_count": 2,
                "scanned_count": 2,
                "has_more": False,
            }
            assert list_calls[-1] == (None, False)
            r_list_lim = _extract_payload(
                await client.call_tool(
                    "list_recent_chats", {"limit": 1, "unread_only": True}
                )
            )
            assert r_list_lim["ok"] is True
            assert list_calls[-1] == (1, True)
            for bad_args in ({"limit": 0}, {"limit": 101}):
                r_bad_list = _extract_payload(
                    await client.call_tool("list_recent_chats", bad_args)
                )
                assert r_bad_list["ok"] is False
                assert r_bad_list["error_code"] == "invalid_argument"
            assert (
                server_mod.list_recent_chats(limit=True)["error_code"]  # type: ignore[arg-type]
                == "invalid_argument"
            )
            assert (
                server_mod.list_recent_chats(unread_only="yes")["error_code"]  # type: ignore[arg-type]
                == "invalid_argument"
            )

            # 2. fetch_messages_by_chat with omitted chat_name AND case-insensitive active match
            r_cur = _extract_payload(
                await client.call_tool("fetch_messages_by_chat", {"limit": 10})
            )
            assert r_cur["ok"] is True
            assert r_cur["chat_name"] == "File Transfer"
            assert r_cur["next_offset"] == 1

            # 2b. search_chat_messages (global, single-chat, and invalid arguments)
            r_search_global = _extract_payload(
                await client.call_tool("search_chat_messages", {"query": "发票"})
            )
            assert r_search_global["ok"] is True

            # 2a-moments. read_moments and interact_moment MCP schemas + validation
            r_rm = _extract_payload(
                await client.call_tool(
                    "read_moments", {"chat_name": "Alice", "limit": 5, "include_interactions": False}
                )
            )
            assert r_rm["ok"] is True
            assert r_rm["scope"] == "contact"
            assert read_moments_calls[-1] == {
                "chat_name": "Alice",
                "scope": "contact",
                "limit": 5,
                "offset": 0,
                "include_interactions": False,
            }
            r_rm_bad = _extract_payload(
                await client.call_tool(
                    "read_moments", {"scope": "timeline", "chat_name": "Alice"}
                )
            )
            assert r_rm_bad["ok"] is False
            assert r_rm_bad["error_code"] == "invalid_argument"

            r_im_dry = _extract_payload(
                await client.call_tool(
                    "interact_moment",
                    {"action": "like", "author": "Alice", "query": "Sunny"},
                )
            )
            assert r_im_dry["ok"] is True
            assert r_im_dry["dry_run"] is True
            assert interact_moment_calls[-1]["confirm"] is False
            r_im_bad = _extract_payload(
                await client.call_tool("interact_moment", {"action": "like"})
            )
            assert r_im_bad["ok"] is False
            assert r_im_bad["error_code"] == "invalid_argument"
            assert r_search_global["scope"] == "global"
            assert r_search_global["order"] == "newest_first"
            assert search_calls[-1] == {
                "query": "发票",
                "chat_name": None,
                "limit": 20,
                "offset": 0,
                "max_chats": 5,
            }
            r_search_chat = _extract_payload(
                await client.call_tool(
                    "search_chat_messages",
                    {"query": "发票", "chat_name": "File Transfer", "limit": 10, "offset": 5},
                )
            )
            assert r_search_chat["ok"] is True
            assert r_search_chat["scope"] == "chat"
            assert r_search_chat["chat_name"] == "File Transfer"
            for bad_search in (
                {"query": "   "},
                {"query": "ok", "offset": 5},
                {"query": "ok", "limit": 0},
                {"query": "ok", "max_chats": 25},
                {"query": "ok", "chat_name": "   "},
            ):
                r_bad_s = _extract_payload(
                    await client.call_tool("search_chat_messages", bad_search)
                )
                assert r_bad_s["ok"] is False
                assert r_bad_s["error_code"] == "invalid_argument"

            r_ci = _extract_payload(
                await client.call_tool(
                    "fetch_messages_by_chat",
                    {
                        "chat_name": "file transfer",
                        "limit": 10,
                        "offset": 10,
                        "expand_forwarded": False,
                        "transcribe_voice": False,
                    },
                )
            )
            assert r_ci["ok"] is True
            assert r_ci["offset"] == 10
            assert fetch_calls == [(10, 0, True, True), (10, 10, False, False)]
            assert open_calls == []  # Case-insensitive active-chat reuse avoided global search!
            assert (
                server_mod.fetch_messages_by_chat(transcribe_voice="no")["error_code"]  # type: ignore[arg-type]
                == "invalid_argument"
            )

            # 2b. get_chat_info active chat, case-insensitive reuse, invalid_argument, and chat_not_found
            r_info_cur = _extract_payload(
                await client.call_tool("get_chat_info", {})
            )
            assert r_info_cur["ok"] is True
            assert r_info_cur["chat_type"] == "builtin"
            assert info_calls[-1] is None

            r_info_ci = _extract_payload(
                await client.call_tool("get_chat_info", {"chat_name": "file transfer"})
            )
            assert r_info_ci["ok"] is True
            assert info_calls[-1] == "File Transfer"
            assert open_calls == []

            r_info_blank = _extract_payload(
                await client.call_tool("get_chat_info", {"chat_name": "   "})
            )
            assert r_info_blank["ok"] is False
            assert r_info_blank["error_code"] == "invalid_argument"

            r_info_miss = _extract_payload(
                await client.call_tool("get_chat_info", {"chat_name": "Unknown"})
            )
            assert r_info_miss["ok"] is False
            assert r_info_miss["error_code"] == "chat_not_found"

            # 2c. download_chat_media active chat, case-insensitive reuse, invalid_argument, and chat_not_found
            dl_tmp_dir = Path(__file__).resolve().parent
            r_dl_cur = _extract_payload(
                await client.call_tool(
                    "download_chat_media",
                    {"media_type": "image", "output_dir": str(dl_tmp_dir)},
                )
            )
            assert r_dl_cur["ok"] is True
            assert r_dl_cur["chat_name"] == "File Transfer"
            assert r_dl_cur["media_type"] == "image"
            assert dl_calls[-1]["chat_name"] == "File Transfer"

            r_dl_blank_q = _extract_payload(
                await client.call_tool(
                    "download_chat_media",
                    {"chat_name": "file transfer", "query": "   ", "output_dir": str(dl_tmp_dir)},
                )
            )
            assert r_dl_blank_q["ok"] is False
            assert r_dl_blank_q["error_code"] == "invalid_argument"

            r_dl_miss = _extract_payload(
                await client.call_tool(
                    "download_chat_media",
                    {"chat_name": "Unknown", "output_dir": str(dl_tmp_dir)},
                )
            )
            assert r_dl_miss["ok"] is False
            assert r_dl_miss["error_code"] == "chat_not_found"

            # 2d. forward_message_by_chat dry-run default, confirmed forward, deduplication, and errors
            r_fwd_dry = _extract_payload(
                await client.call_tool(
                    "forward_message_by_chat",
                    {
                        "to_chat_name": ["File Transfer", "文件传输助手"],
                        "query": "project spec",
                    },
                )
            )
            assert r_fwd_dry["ok"] is True
            assert r_fwd_dry["forwarded"] is False
            assert r_fwd_dry["dry_run"] is True
            assert r_fwd_dry["from_chat_name"] == "File Transfer"
            assert r_fwd_dry["to_chat_names"] == ["File Transfer"]
            assert forward_calls[-1]["confirm_forward"] is False

            r_fwd_real = _extract_payload(
                await client.call_tool(
                    "forward_message_by_chat",
                    {
                        "to_chat_name": "File Transfer",
                        "from_chat_name": "file transfer",
                        "query": "project spec",
                        "message_type": "file",
                        "leave_message": "FYI",
                        "confirm_forward": True,
                    },
                )
            )
            assert r_fwd_real["ok"] is True
            assert r_fwd_real["forwarded"] is True
            assert r_fwd_real["dry_run"] is False
            assert r_fwd_real["leave_message"] == "FYI"

            r_fwd_miss = _extract_payload(
                await client.call_tool(
                    "forward_message_by_chat",
                    {
                        "to_chat_name": "File Transfer",
                        "from_chat_name": "Unknown Source",
                        "query": "project spec",
                    },
                )
            )
            assert r_fwd_miss["ok"] is False
            assert r_fwd_miss["error_code"] == "chat_not_found"
            assert r_fwd_miss["which"] == "from_chat_name"

            for bad_fwd in (
                {"to_chat_name": "   "},
                {"to_chat_name": []},
                {"to_chat_name": [f"User{i}" for i in range(10)]},
                {"to_chat_name": "File Transfer", "from_chat_name": "  "},
                {"to_chat_name": "File Transfer", "query": "  "},
                {"to_chat_name": "File Transfer", "occurrence": 0},
                {"to_chat_name": "File Transfer", "leave_message": "   "},
            ):
                r_bad_f = _extract_payload(
                    await client.call_tool("forward_message_by_chat", bad_fwd)
                )
                assert r_bad_f["ok"] is False
                assert r_bad_f["error_code"] == "invalid_argument"

            # 3. Disambiguation candidates on missing chat
            r_miss = _extract_payload(
                await client.call_tool("fetch_messages_by_chat", {"chat_name": "Unknown"})
            )
            assert r_miss["ok"] is False
            assert r_miss["error_code"] == "chat_not_found"
            assert r_miss["candidates"]["contacts"] == ["File Transfer"]

            # 4. Multi-bubble reply_to_messages_by_chat in a single tool call
            r_send = _extract_payload(
                await client.call_tool(
                    "reply_to_messages_by_chat",
                    {
                        "chat_name": "file transfer",
                        "reply_message": ["Got it", "  ", "On my way!"],
                    },
                )
            )
            assert r_send == {
                "ok": True,
                "chat_name": "File Transfer",
                "sent": True,
                "sent_count": 2,
                "sent_messages": ["Got it", "On my way!"],
            }
            assert sent_batches == [["Got it", "On my way!"]]

            # 5. Quote reply validation & execution via MCP client
            r_bad_q = _extract_payload(
                await client.call_tool(
                    "reply_to_messages_by_chat",
                    {"chat_name": "file transfer", "quote_message": "earlier msg"},
                )
            )
            assert r_bad_q["ok"] is False
            assert r_bad_q["error_code"] == "invalid_argument"
            assert r_bad_q["sent"] is False

            monkeypatch.setattr(
                server_mod,
                "send_quoted_messages",
                lambda msgs, quote_message, quote_sender=None, quote_occurrence=1: (
                    list(msgs),
                    {"sender": quote_sender or "OTHER", "text": quote_message},
                ),
            )
            r_quoted = _extract_payload(
                await client.call_tool(
                    "reply_to_messages_by_chat",
                    {
                        "chat_name": "file transfer",
                        "reply_message": ["Agreed", "Will follow up"],
                        "quote_message": "bench + method",
                        "quote_sender": "OTHER",
                    },
                )
            )
            assert r_quoted == {
                "ok": True,
                "chat_name": "File Transfer",
                "sent": True,
                "sent_count": 2,
                "sent_messages": ["Agreed", "Will follow up"],
                "quoted": {"sender": "OTHER", "text": "bench + method"},
            }

            # 5b. File sending via reply_to_messages_by_chat (file-only, quoted+files, partial failure)
            tmp_a = Path(__file__).resolve()
            monkeypatch.setattr(
                server_mod,
                "ensure_composer_ready_for_files",
                lambda **_kw: None,
            )
            monkeypatch.setattr(
                server_mod,
                "send_files",
                lambda files, after_text_send=False: [str(p) for p in files],
            )
            r_file_only = _extract_payload(
                await client.call_tool(
                    "reply_to_messages_by_chat",
                    {"chat_name": "file transfer", "file_paths": str(tmp_a)},
                )
            )
            assert r_file_only == {
                "ok": True,
                "chat_name": "File Transfer",
                "sent": True,
                "sent_count": 1,
                "sent_messages": [],
                "sent_files": [str(tmp_a)],
            }

            r_quote_no_text_with_file = _extract_payload(
                await client.call_tool(
                    "reply_to_messages_by_chat",
                    {
                        "chat_name": "file transfer",
                        "quote_message": "bench + method",
                        "file_paths": [str(tmp_a)],
                    },
                )
            )
            assert r_quote_no_text_with_file["ok"] is False
            assert r_quote_no_text_with_file["error_code"] == "invalid_argument"
            assert r_quote_no_text_with_file["sent"] is False
            assert r_quote_no_text_with_file["sent_files"] == []

            r_quote_and_file = _extract_payload(
                await client.call_tool(
                    "reply_to_messages_by_chat",
                    {
                        "chat_name": "file transfer",
                        "reply_message": "See attached test script",
                        "quote_message": "bench + method",
                        "file_paths": [str(tmp_a)],
                    },
                )
            )
            assert r_quote_and_file == {
                "ok": True,
                "chat_name": "File Transfer",
                "sent": True,
                "sent_count": 2,
                "sent_messages": ["See attached test script"],
                "quoted": {"sender": "OTHER", "text": "bench + method"},
                "sent_files": [str(tmp_a)],
            }

            # Partial failure after quoted text + first file already sent preserves full progress ledger!
            def _fail_second_file(files, after_text_send=False):
                assert after_text_send is True
                raise reply_mod.FileSendError(
                    "file_rejected_by_wechat",
                    "File exceeds size limit",
                    sent_files=[str(files[0])],
                    failed_file=str(files[1]),
                )

            monkeypatch.setattr(server_mod, "send_files", _fail_second_file)
            r_partial = _extract_payload(
                await client.call_tool(
                    "reply_to_messages_by_chat",
                    {
                        "chat_name": "file transfer",
                        "reply_message": "Sending 2 files",
                        "quote_message": "bench + method",
                        "file_paths": [str(tmp_a), str(tmp_a)],
                    },
                )
            )
            assert r_partial["ok"] is False
            assert r_partial["error_code"] == "file_rejected_by_wechat"
            assert r_partial["sent"] is True
            assert r_partial["sent_count"] == 2
            assert r_partial["sent_messages"] == ["Sending 2 files"]
            assert r_partial["sent_files"] == [str(tmp_a)]
            assert r_partial["failed_file"] == str(tmp_a)
            assert r_partial["quoted"] == {"sender": "OTHER", "text": "bench + method"}

            # 6. edit_contact_info & edit_group_chat_info validation via MCP client
            r_no_fields = _extract_payload(
                await client.call_tool("edit_contact_info", {"chat_name": "Alice"})
            )
            assert r_no_fields["ok"] is False
            assert r_no_fields["error_code"] == "invalid_argument"

            r_ft_group = _extract_payload(
                await client.call_tool(
                    "edit_group_chat_info",
                    {"chat_name": "File Transfer", "group_remark": "My Files"},
                )
            )
            assert r_ft_group["ok"] is False
            assert r_ft_group["error_code"] == "unsupported_chat"

            monkeypatch.setattr(
                server_mod,
                "_edit_contact_info",
                lambda **_kw: (_ for _ in ()).throw(
                    ChatInfoEditError(
                        "chat_not_found",
                        "No exact contact match for 'Ali'.",
                        extra={
                            "chat_name": "Ali",
                            "candidates": {"contacts": ["Alice"], "group_chats": []},
                        },
                    )
                ),
            )
            r_miss_contact = _extract_payload(
                await client.call_tool(
                    "edit_contact_info",
                    {"chat_name": "  Ali  ", "remark": "Alice Lab"},
                )
            )
            assert r_miss_contact == {
                "ok": False,
                "error_code": "chat_not_found",
                "error": "No exact contact match for 'Ali'.",
                "chat_name": "Ali",
                "candidates": {"contacts": ["Alice"], "group_chats": []},
            }

    anyio.run(_run)


def test_mcp_v2_stdio_transport_handshake() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "wechat_mcp.mcp_server", "--transport", "stdio"],
    )

    async def _run() -> None:
        async with Client(params) as client:
            tools_res = await client.list_tools()
            assert len(tools_res.tools) >= 5

    anyio.run(_run)


def test_mcp_v2_concurrent_tool_calls_are_serialized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    active_chat = {"name": None}
    sent_log: list[tuple[str | None, list[str]]] = []
    in_flight = {"count": 0, "max_seen": 0}
    arrived = {"count": 0}
    arrived_lock = threading.Lock()
    both_arrived = threading.Event()
    orig_run_serialized = server_mod._run_serialized

    @contextmanager
    def tracked_run_serialized():
        with arrived_lock:
            arrived["count"] += 1
            if arrived["count"] >= 2:
                both_arrived.set()
        with orig_run_serialized():
            yield

    def fake_get_current() -> str | None:
        return active_chat["name"]

    def fake_open_chat(target: str):
        in_flight["count"] += 1
        in_flight["max_seen"] = max(in_flight["max_seen"], in_flight["count"])
        both_arrived.wait(timeout=1.0)
        active_chat["name"] = target
        in_flight["count"] -= 1
        return {"chat_name": target}

    def fake_send_messages(msgs: list[str]) -> list[str]:
        sent_log.append((active_chat["name"], list(msgs)))
        return list(msgs)

    def fake_fetch_page(
        limit: int = 50,
        offset: int = 0,
        expand_forwarded: bool = True,
        transcribe_voice: bool = True,
    ):
        _ = (expand_forwarded, transcribe_voice)
        in_flight["count"] += 1
        in_flight["max_seen"] = max(in_flight["max_seen"], in_flight["count"])
        both_arrived.wait(timeout=1.0)
        in_flight["count"] -= 1
        return {
            "messages": [{"sender": "OTHER", "text": f"from {active_chat['name']}"}],
            "returned_count": 1,
            "offset": offset,
            "limit": limit,
            "has_more": False,
            "next_offset": None,
        }

    monkeypatch.setattr(server_mod, "_run_serialized", tracked_run_serialized)
    monkeypatch.setattr(server_mod, "get_current_chat_name", fake_get_current)
    monkeypatch.setattr(server_mod, "open_chat_for_contact", fake_open_chat)
    monkeypatch.setattr(server_mod, "send_messages", fake_send_messages)
    monkeypatch.setattr(server_mod, "fetch_messages_page", fake_fetch_page)

    async def _run() -> None:
        async with Client(server_mod.mcp) as client:
            async with anyio.create_task_group() as tg:
                tg.start_soon(
                    client.call_tool,
                    "reply_to_messages_by_chat",
                    {"chat_name": "Alice", "reply_message": "Hello Alice"},
                )
                tg.start_soon(
                    client.call_tool,
                    "fetch_messages_by_chat",
                    {"chat_name": "Bob"},
                )

    anyio.run(_run)
    assert both_arrived.is_set()
    assert in_flight["max_seen"] == 1
    assert sent_log == [("Alice", ["Hello Alice"])]


def test_plugin_bundle_and_skill_manifests_stay_consistent() -> None:
    from pathlib import Path
    import tomllib

    repo_root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_version = pyproject["project"]["version"]

    plugin_dir = repo_root / "plugins" / "wechat-mcp"
    agy_manifest = json.loads(
        (plugin_dir / "plugin.json").read_text(encoding="utf-8")
    )
    claude_manifest = json.loads(
        (plugin_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    marketplace = json.loads(
        (repo_root / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8")
    )
    mcp_cfg = json.loads(
        (plugin_dir / "mcp_config.json").read_text(encoding="utf-8")
    )
    skill_md = (
        plugin_dir / "skills" / "wechat" / "SKILL.md"
    ).read_text(encoding="utf-8")

    assert agy_manifest["name"] == "wechat-mcp"
    assert claude_manifest["name"] == "wechat-mcp"
    assert agy_manifest["version"] == pkg_version
    assert claude_manifest["version"] == pkg_version
    assert server_mod._PACKAGE_VERSION == pkg_version
    assert marketplace["plugins"][0]["name"] == "wechat-mcp"
    assert marketplace["plugins"][0]["source"] == "./plugins/wechat-mcp"
    assert "wechat-mcp" in mcp_cfg["mcpServers"]
    assert mcp_cfg["mcpServers"]["wechat-mcp"]["command"] == "uvx"
    assert (plugin_dir / agy_manifest["logo"]).is_file()
    assert (plugin_dir / claude_manifest["icon"]).is_file()
    assert skill_md.startswith("---\nname: wechat\ndescription:")
    for tool_name in (
        "list_recent_chats",
        "fetch_messages_by_chat",
        "reply_to_messages_by_chat",
        "edit_contact_info",
        "edit_group_chat_info",
        "add_contact_by_wechat_id",
        "read_moments",
        "interact_moment",
        "publish_moment",
    ):
        assert tool_name in skill_md


def test_logging_no_root_propagation_and_readonly_cwd_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert server_mod.logger.propagate is False

    root_logger = logging.getLogger()
    leaked_records: list[logging.LogRecord] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if record.name.startswith("wechat_mcp"):
                leaked_records.append(record)

    capture_handler = _CaptureHandler(level=logging.DEBUG)
    root_logger.addHandler(capture_handler)
    try:
        server_mod.logger.debug("debug message stays off root RichHandler")
        server_mod.logger.info("info message prints once via wechat_mcp handler")
    finally:
        root_logger.removeHandler(capture_handler)
    assert leaked_records == []

    # Simulate macOS GUI MCP host launching with read-only cwd (e.g. '/') and no WECHAT_MCP_LOG_DIR
    fake_ro_cwd = tmp_path / "readonly_root"
    fake_home = tmp_path / "home_dir"
    fake_ro_cwd.mkdir()
    fake_home.mkdir()
    monkeypatch.delenv("WECHAT_MCP_LOG_DIR", raising=False)
    monkeypatch.chdir(fake_ro_cwd)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))

    orig_mkdir = Path.mkdir

    def fake_mkdir(self: Path, *args, **kwargs) -> None:
        if self == (fake_ro_cwd / "logs").resolve():
            raise OSError(30, "Read-only file system")
        orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", fake_mkdir)

    formatter = logging.Formatter("%(message)s")
    fh, log_file, err = log_cfg._create_file_handler(formatter)
    try:
        assert err is None
        assert isinstance(fh, RotatingFileHandler)
        assert fh.maxBytes == 5_242_880
        assert fh.backupCount == 3
        assert log_file == (
            fake_home / "Library" / "Logs" / "wechat_mcp" / "wechat_mcp.log"
        ).resolve()
    finally:
        if fh is not None:
            fh.close()

    # If even the fallback directory is unwritable, _create_file_handler degrades cleanly without raising.
    def always_ro_mkdir(self: Path, *args, **kwargs) -> None:
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(Path, "mkdir", always_ro_mkdir)
    fh_none, file_none, err_ro = log_cfg._create_file_handler(formatter)
    assert fh_none is None
    assert file_none is None
    assert isinstance(err_ro, OSError)


def test_turn_scoped_frame_cache_reuses_unchanged_frame_and_invalidates_on_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img = make_dark_wechat_window(
        964, 741, nav_x=60, sidebar_x=300, header_y=51, composer_y=540
    )
    hdr_rect = Rect(316.0, 18.0, 74.0, 16.0)
    sb_rect = Rect(116.0, 68.0, 56.0, 15.0)
    paint_text_box(img, hdr_rect, (230, 230, 232))
    paint_text_box(img, sb_rect, (230, 230, 232))

    bounds = Rect(100.0, 50.0, 964.0, 741.0)
    layout = MainWindowLayout(
        window_size=(964, 741),
        nav_rail=Rect(0.0, 0.0, 60.0, 741.0),
        sidebar_search_bar=Rect(60.0, 0.0, 240.0, 51.0),
        sidebar_list=Rect(60.0, 51.0, 240.0, 690.0),
        chat_pane=Rect(300.0, 0.0, 664.0, 741.0),
        chat_header=Rect(300.0, 0.0, 664.0, 51.0),
        message_area=Rect(300.0, 51.0, 664.0, 489.0),
        composer_area=Rect(300.0, 540.0, 664.0, 201.0),
    )
    counts = {"capture": 0, "layout": 0, "capture_alt": 0}

    def fake_activate() -> int:
        return 4321

    def fake_find_win(_pid: int) -> dict:
        return {"window_id": 1, "title": "Weixin", "bounds": bounds}

    def fake_capture(_win: dict) -> WindowSnapshot:
        counts["capture"] += 1
        return make_snapshot(img, bounds)

    def fake_capture_alt(_win: dict) -> WindowSnapshot:
        counts["capture_alt"] += 1
        return make_snapshot(img, bounds)

    def fake_layout(_img: Image.Image) -> MainWindowLayout:
        counts["layout"] += 1
        return layout

    def fake_ocr(_snap: WindowSnapshot, region: Rect | None = None):
        if region is not None and region.y < 10.0:
            return [OCRTextBox("Alice", hdr_rect, 0.99)]
        return [OCRTextBox("Bob", sb_rect, 0.99)]

    for target_mod in (wx_ax, reply_mod):
        monkeypatch.setattr(target_mod, "activate_wechat", fake_activate)
        monkeypatch.setattr(target_mod, "find_main_wechat_window", fake_find_win)
        monkeypatch.setattr(target_mod, "capture_window", fake_capture)
        monkeypatch.setattr(target_mod, "detect_main_window_layout", fake_layout)
    monkeypatch.setattr(wx_ax, "ocr_region", fake_ocr)
    monkeypatch.setattr(wx_ax, "CGEventPost", lambda _tap, _ev: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    with wx_ax.wechat_turn_cache():
        assert wx_ax.get_current_chat_name() == "Alice"
        assert list(wx_ax.collect_chat_elements().keys()) == ["Bob"]
        ix, iy = reply_mod.find_input_field()
        assert ix > bounds.x + 300.0 and iy > bounds.y + 540.0
        # All 3 read-only queries shared a single window capture and layout pass!
        assert counts["capture"] == 1
        assert counts["layout"] == 1

        # Synthetic click immediately invalidates the turn-scoped frame cache.
        wx_ax.click_screen_point(ix, iy)
        reply_mod.find_input_field()
        assert counts["capture"] == 2
        assert counts["layout"] == 2

        # Swapping capture_window monkeypatch mid-turn never collides with cached entry.
        monkeypatch.setattr(wx_ax, "capture_window", fake_capture_alt)
        assert wx_ax.get_current_chat_name() == "Alice"
        assert counts["capture_alt"] == 1

    # Outside wechat_turn_cache(), caching is disabled so consecutive reads capture fresh frames.
    monkeypatch.setattr(wx_ax, "capture_window", fake_capture)
    before_outside = counts["capture"]
    assert wx_ax.get_current_chat_name() == "Alice"
    assert wx_ax.get_current_chat_name() == "Alice"
    assert counts["capture"] == before_outside + 2

    # When open_chat_for_contact returns {"chat_name": ...}, _resolve_or_open_chat skips a 2nd header OCR.
    header_calls = 0

    def count_current_chat() -> str:
        nonlocal header_calls
        header_calls += 1
        return "Alice"

    monkeypatch.setattr(server_mod, "get_current_chat_name", count_current_chat)
    monkeypatch.setattr(
        server_mod,
        "open_chat_for_contact",
        lambda _name: {"chat_name": "文件传输助手"},
    )
    resolved_name, err_payload = server_mod._resolve_or_open_chat("File Transfer")
    assert err_payload is None
    assert resolved_name == "文件传输助手"
    assert header_calls == 1


def test_mcp_server_surfaces_structured_wechat_operation_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wechat_mcp.search_chat_messages_utils import SearchChatMessagesError
    from wechat_mcp.wechat_errors import WeChatOperationError

    sharing_err = WeChatOperationError(
        "window_sharing_disabled",
        "WeChat window has kCGWindowSharingState=0",
        hint="Disable Hide current window when taking screenshot",
    )

    monkeypatch.setattr(
        server_mod,
        "inspect_recent_chats",
        lambda **_kw: (_ for _ in ()).throw(sharing_err),
    )
    r_list = server_mod.list_recent_chats()
    assert r_list["ok"] is False
    assert r_list["error_code"] == "window_sharing_disabled"
    assert "截图" in r_list["hint"] or "screenshot" in r_list["hint"]

    # Re-wrapped SearchChatMessagesError(...) from WeChatOperationError preserves underlying error_code
    def wrapped_search(**_kw):
        try:
            raise WeChatOperationError(
                "window_minimized",
                "WeChat main window is minimized",
                hint="Unminimize from Dock",
            )
        except Exception as exc:
            raise SearchChatMessagesError(
                "search_window_unavailable", f"Unavailable: {exc}"
            ) from exc

    monkeypatch.setattr(server_mod, "search_chat_messages_workflow", wrapped_search)
    r_search = server_mod.search_chat_messages(query="hello")
    assert r_search["ok"] is False
    assert r_search["error_code"] == "window_minimized"
    assert r_search["hint"] == "Unminimize from Dock"

    # reply_to_messages_by_chat preserves structured error_code + partial sent_messages
    monkeypatch.setattr(
        server_mod,
        "_resolve_or_open_chat",
        lambda _name: ("Alice", None),
    )
    monkeypatch.setattr(server_mod, "send_messages", lambda msgs: list(msgs))
    monkeypatch.setattr(
        server_mod,
        "ensure_composer_ready_for_files",
        lambda **_kw: None,
    )

    def fail_files(_files, **_kw):
        raise WeChatOperationError(
            "ui_target_out_of_bounds",
            "Target outside WeChat window",
            extra={"reason": "external_system_window"},
        )

    monkeypatch.setattr(server_mod, "send_files", fail_files)
    monkeypatch.setattr(
        server_mod,
        "validate_reply_file_paths",
        lambda _fp: ([Path("/tmp/a.txt")], True),
    )
    r_reply = server_mod.reply_to_messages_by_chat(
        chat_name="Alice",
        reply_message="hello",
        file_paths=["/tmp/a.txt"],
    )
    assert r_reply["ok"] is False
    assert r_reply["error_code"] == "ui_target_out_of_bounds"
    assert r_reply["sent"] is True
    assert r_reply["sent_messages"] == ["hello"]
    assert r_reply["sent_files"] == []
    assert r_reply["reason"] == "external_system_window"

    # Nested catch sites re-raise WeChatOperationError instead of downgrading to fallback errors
    import wechat_mcp.add_contact_by_wechat_id_utils as add_mod
    import wechat_mcp.search_chat_messages_utils as search_mod

    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: (_ for _ in ()).throw(sharing_err),
    )
    with pytest.raises(WeChatOperationError) as e_pop:
        wx_ax._is_empty_search_popup(
            {"window_id": 7, "bounds": Rect(0.0, 0.0, 300.0, 200.0)}
        )
    assert e_pop.value.error_code == "window_sharing_disabled"

    monkeypatch.setattr(
        add_mod,
        "get_search_list",
        lambda: (_ for _ in ()).throw(
            WeChatOperationError("window_minimized", "Minimized")
        ),
    )
    monkeypatch.setattr(add_mod, "dismiss_search_popup_if_open", lambda: None)
    with pytest.raises(WeChatOperationError) as e_add:
        add_mod._click_search_weixin_id_card()
    assert e_add.value.error_code == "window_minimized"

    monkeypatch.setattr(search_mod._wx_ax, "get_current_chat_name", lambda: "Other")
    monkeypatch.setattr(
        search_mod._wx_ax,
        "inspect_recent_chats",
        lambda **_kw: (_ for _ in ()).throw(sharing_err),
    )
    with pytest.raises(WeChatOperationError) as e_ver:
        search_mod.verify_chat_exists_zero_click("Alice")
    assert e_ver.value.error_code == "window_sharing_disabled"


def test_mcp_server_cli_unified_mode_has_no_delivery_mode_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started: list[dict[str, Any]] = []
    monkeypatch.setattr(
        server_mod.mcp,
        "run",
        lambda **kw: started.append(dict(kw)),
    )
    monkeypatch.setattr(sys, "argv", ["wechat-mcp", "--transport", "stdio"])
    server_mod.main()
    assert started == [{}]

    monkeypatch.setattr(
        sys,
        "argv",
        ["wechat-mcp", "--transport", "stdio", "--delivery-mode", "background"],
    )
    with pytest.raises(SystemExit):
        server_mod.main()


def test_structured_runtime_errors_and_list_recent_chats_extended_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wechat_mcp.wechat_errors import SearchPopupUnavailableError, WindowCaptureError

    cap_payload = server_mod._exception_error_payload(
        WindowCaptureError(
            "screencapture -l fallback failed",
            hint="Keep window on-screen.",
            extra={"window_id": 42, "capture_failure_reason": "window_offscreen"},
        ),
        chat_name="Alice",
    )
    assert cap_payload["ok"] is False
    assert cap_payload["error_code"] == "window_capture_failed"
    assert cap_payload["capture_failure_reason"] == "window_offscreen"
    assert cap_payload["chat_name"] == "Alice"

    pop_payload = server_mod._exception_error_payload(
        SearchPopupUnavailableError("popup missing", hint="Unlock screen.")
    )
    assert pop_payload["error_code"] == "search_window_unavailable"
    assert pop_payload["hint"] == "Unlock screen."

    empty_payload = server_mod._exception_error_payload(RuntimeError())
    assert empty_payload["error_code"] == "unexpected_error"
    assert empty_payload["error"] == "RuntimeError"

    # list_recent_chats argument validation & extended parameter forwarding
    assert server_mod.list_recent_chats(offset=-1)["error_code"] == "invalid_argument"
    assert server_mod.list_recent_chats(offset=True)["error_code"] == "invalid_argument"  # type: ignore[arg-type]
    assert (
        server_mod.list_recent_chats(last_active_on="12/28/2026")["error_code"]
        == "invalid_argument"
    )

    seen_kw: dict[str, object] = {}

    def fake_inspect(
        limit: int | None = None,
        unread_only: bool = False,
        **kw: object,
    ) -> dict[str, object]:
        seen_kw.update({"limit": limit, "unread_only": unread_only, **kw})
        return {
            "current_chat": "File Transfer",
            "sidebar_collapsed": False,
            "recent_chats": [],
            "returned_count": 0,
            "scanned_count": 5,
            "offset": int(kw.get("offset", 0)),  # type: ignore[arg-type]
            "next_offset": None,
            "has_more": False,
            "last_active_on": kw.get("last_active_on"),
            "empty_time_count": 1,
            "unparsed_time_count": 0,
            "unknown_time_count": 1,
        }

    monkeypatch.setattr(server_mod, "inspect_recent_chats", fake_inspect)
    ok_res = server_mod.list_recent_chats(
        limit=10, unread_only=False, offset=5, last_active_on="2026-12-28"
    )
    assert ok_res["ok"] is True
    assert seen_kw == {
        "limit": 10,
        "unread_only": False,
        "offset": 5,
        "last_active_on": "2026-12-28",
    }

    # verify_chat_exists_zero_click, publish_moment, and add_contact_by_wechat_id propagate WindowCaptureError
    import wechat_mcp.add_contact_by_wechat_id_utils as add_mod
    import wechat_mcp.publish_moment_utils as pub_mod
    import wechat_mcp.search_chat_messages_utils as scm_mod

    win_cap_err = WindowCaptureError("popup off-screen")
    monkeypatch.setattr(scm_mod._wx_ax, "get_current_chat_name", lambda: "Other")
    monkeypatch.setattr(
        scm_mod._wx_ax,
        "inspect_recent_chats",
        lambda **_kw: {"recent_chats": []},
    )
    monkeypatch.setattr(scm_mod._wx_ax, "activate_wechat", lambda: 123)
    monkeypatch.setattr(scm_mod._wx_ax, "is_live_wechat_pid", lambda _p: False)
    monkeypatch.setattr(scm_mod._wx_ax, "focus_and_type_search", lambda _q: None)
    monkeypatch.setattr(
        scm_mod._wx_ax,
        "get_search_list",
        lambda **_kw: (_ for _ in ()).throw(win_cap_err),
    )
    monkeypatch.setattr(scm_mod._wx_ax, "dismiss_search_popup_if_open", lambda: None)
    with pytest.raises(WindowCaptureError):
        scm_mod.verify_chat_exists_zero_click("Alice")

    monkeypatch.setattr(
        pub_mod, "activate_wechat", lambda: (_ for _ in ()).throw(win_cap_err)
    )
    assert (
        server_mod.publish_moment(content="hi", publish=False)["error_code"]
        == "window_capture_failed"
    )
    monkeypatch.setattr(
        add_mod, "activate_wechat", lambda: (_ for _ in ()).throw(win_cap_err)
    )
    assert (
        server_mod.add_contact_by_wechat_id(wechat_id="wxid_test")["error_code"]
        == "window_capture_failed"
    )







