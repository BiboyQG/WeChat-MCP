from __future__ import annotations

import sys

import anyio
from mcp import Client, StdioServerParameters
import pytest

import wechat_mcp.mcp_server as server_mod
from wechat_mcp.fetch_messages_by_chat_utils import ChatMessage


def test_mcp_v2_in_process_client_lists_and_calls_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server_mod, "get_current_chat_name", lambda: "File Transfer")
    monkeypatch.setattr(
        server_mod,
        "fetch_recent_messages",
        lambda **kwargs: [ChatMessage(sender="ME", text="hello v2")],
    )

    async def _run() -> None:
        async with Client(server_mod.mcp) as client:
            tools_res = await client.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            assert "fetch_messages_by_chat" in tool_names
            assert "reply_to_messages_by_chat" in tool_names
            assert "add_contact_by_wechat_id" in tool_names

            call_res = await client.call_tool(
                "fetch_messages_by_chat",
                {"chat_name": "File Transfer"},
            )
            assert call_res.is_error is False

    anyio.run(_run)


def test_mcp_v2_stdio_transport_handshake() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "wechat_mcp.mcp_server", "--transport", "stdio"],
    )

    async def _run() -> None:
        async with Client(params) as client:
            tools_res = await client.list_tools()
            assert len(tools_res.tools) >= 4

    anyio.run(_run)


def test_mcp_v2_concurrent_tool_calls_are_serialized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    active_chat = {"name": None}
    sent_log: list[tuple[str | None, str]] = []
    in_flight = {"count": 0, "max_seen": 0}

    def fake_get_current() -> str | None:
        return active_chat["name"]

    def fake_open_chat(target: str):
        in_flight["count"] += 1
        in_flight["max_seen"] = max(in_flight["max_seen"], in_flight["count"])
        time.sleep(0.06)
        active_chat["name"] = target
        in_flight["count"] -= 1
        return target

    def fake_send(msg: str) -> None:
        time.sleep(0.04)
        sent_log.append((active_chat["name"], msg))

    def fake_fetch(**_kw):
        time.sleep(0.05)
        return [ChatMessage(sender="OTHER", text=f"from {active_chat['name']}")]

    monkeypatch.setattr(server_mod, "get_current_chat_name", fake_get_current)
    monkeypatch.setattr(server_mod, "open_chat_for_contact", fake_open_chat)
    monkeypatch.setattr(server_mod, "send_message", fake_send)
    monkeypatch.setattr(server_mod, "fetch_recent_messages", fake_fetch)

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
    assert in_flight["max_seen"] == 1
    assert sent_log == [("Alice", "Hello Alice")]

