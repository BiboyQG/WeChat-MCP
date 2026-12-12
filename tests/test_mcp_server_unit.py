from __future__ import annotations

import json
import sys
import time

import anyio
from mcp import Client, StdioServerParameters
import pytest

import wechat_mcp.mcp_server as server_mod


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

    monkeypatch.setattr(
        server_mod,
        "inspect_recent_chats",
        lambda: {
            "current_chat": "File Transfer",
            "sidebar_collapsed": False,
            "recent_chats": ["File Transfer", "Lab Sync"],
        },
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
    monkeypatch.setattr(
        server_mod,
        "fetch_messages_page",
        lambda limit=50, offset=0: {
            "messages": [{"sender": "ME", "text": f"msg@{offset}"}],
            "returned_count": 1,
            "offset": offset,
            "limit": limit,
            "has_more": offset < 50,
            "next_offset": (offset + 1) if offset < 50 else None,
        },
    )
    monkeypatch.setattr(
        server_mod,
        "send_messages",
        lambda msgs: (sent_batches.append(list(msgs)) or list(msgs)),
    )

    async def _run() -> None:
        async with Client(server_mod.mcp) as client:
            assert client.instructions and "offset=next_offset" in client.instructions
            tools_res = await client.list_tools()
            by_name = {t.name: t for t in tools_res.tools}
            assert set(by_name.keys()) == {
                "list_recent_chats",
                "fetch_messages_by_chat",
                "reply_to_messages_by_chat",
                "add_contact_by_wechat_id",
                "publish_moment",
            }
            assert "media_paths" in by_name["publish_moment"].input_schema["properties"]

            # Read-only vs external-action annotations
            assert by_name["list_recent_chats"].annotations.read_only_hint is True
            assert by_name["fetch_messages_by_chat"].annotations.read_only_hint is True
            assert by_name["reply_to_messages_by_chat"].annotations.read_only_hint is False
            assert by_name["add_contact_by_wechat_id"].annotations.read_only_hint is False

            # Explicit enum in JSON schema for privacy and no dead tags field
            add_props = by_name["add_contact_by_wechat_id"].input_schema["properties"]
            assert "tags" not in add_props
            assert add_props["privacy"]["enum"] == ["all", "chats_only"]

            # 1. list_recent_chats
            r_list = _extract_payload(await client.call_tool("list_recent_chats", {}))
            assert r_list == {
                "ok": True,
                "current_chat": "File Transfer",
                "sidebar_collapsed": False,
                "recent_chats": ["File Transfer", "Lab Sync"],
            }

            # 2. fetch_messages_by_chat with omitted chat_name AND case-insensitive active match
            r_cur = _extract_payload(
                await client.call_tool("fetch_messages_by_chat", {"limit": 10})
            )
            assert r_cur["ok"] is True
            assert r_cur["chat_name"] == "File Transfer"
            assert r_cur["next_offset"] == 1

            r_ci = _extract_payload(
                await client.call_tool(
                    "fetch_messages_by_chat",
                    {"chat_name": "file transfer", "limit": 10, "offset": 10},
                )
            )
            assert r_ci["ok"] is True
            assert r_ci["offset"] == 10
            assert open_calls == []  # Case-insensitive active-chat reuse avoided global search!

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

    def fake_get_current() -> str | None:
        return active_chat["name"]

    def fake_open_chat(target: str):
        in_flight["count"] += 1
        in_flight["max_seen"] = max(in_flight["max_seen"], in_flight["count"])
        time.sleep(0.06)
        active_chat["name"] = target
        in_flight["count"] -= 1
        return target

    def fake_send_messages(msgs: list[str]) -> list[str]:
        time.sleep(0.04)
        sent_log.append((active_chat["name"], list(msgs)))
        return list(msgs)

    def fake_fetch_page(limit: int = 50, offset: int = 0):
        time.sleep(0.05)
        return {
            "messages": [{"sender": "OTHER", "text": f"from {active_chat['name']}"}],
            "returned_count": 1,
            "offset": offset,
            "limit": limit,
            "has_more": False,
            "next_offset": None,
        }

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
        "add_contact_by_wechat_id",
        "publish_moment",
    ):
        assert tool_name in skill_md

