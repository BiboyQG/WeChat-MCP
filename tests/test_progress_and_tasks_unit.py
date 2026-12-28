from __future__ import annotations

import json
import os
import threading
import time
from typing import Any
from unittest.mock import patch

import anyio
from mcp.client.session import ClientSession
from mcp.server.runner import serve_dual_era_loop
from mcp.shared.exceptions import MCPError
from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher
from mcp.shared.message import SessionMessage
from mcp_types import CLIENT_CAPABILITIES_META_KEY, PROTOCOL_VERSION_META_KEY
from mcp_types.jsonrpc import (
    HEADER_MISMATCH,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    METHOD_NOT_FOUND,
)
from mcp_types import MISSING_REQUIRED_CLIENT_CAPABILITY
from PIL import Image
import pytest

import wechat_mcp.fetch_messages_by_chat_utils as fm_mod
import wechat_mcp.mcp_server as srv
from wechat_mcp.operation_monitor import (
    OperationCancelledError,
    OperationMonitor,
    bind_monitor,
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from wechat_mcp.tasks_extension import (
    TASKS_EXTENSION_ID,
    TaskManager,
    WeChatTasksExtension,
)
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def _modern_meta(*, with_tasks: bool = True, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    caps: dict[str, Any] = {}
    if with_tasks:
        caps["extensions"] = {TASKS_EXTENSION_ID: {}}
    meta: dict[str, Any] = {
        PROTOCOL_VERSION_META_KEY: "2026-07-28",
        CLIENT_CAPABILITIES_META_KEY: caps,
    }
    if extra:
        meta.update(extra)
    return meta


def test_operation_monitor_monotonic_progress_and_cleanup_shield() -> None:
    wakes: list[int] = []
    mon = OperationMonitor(
        mode="inline",
        min_progress_interval_sec=0.0,
    )
    with bind_monitor(mon):
        report_progress(5.0, 10.0, "step-1", force=True)
        first = mon.pop_pending_progress()
        assert first == (5.0, 10.0, "step-1")

        # Non-increasing progress value is bumped monotonically on the wire
        report_progress(3.0, 10.0, "sub-phase", force=True)
        second = mon.pop_pending_progress()
        assert second is not None
        assert second[0] > 5.0
        assert second[1] == 10.0
        assert second[2] == "sub-phase"

        mon.request_cancel("user_abort")
        with uninterruptible_cleanup():
            # Must not raise inside uninterruptible cleanup block
            check_cancelled()

        with pytest.raises(OperationCancelledError, match="user_abort"):
            check_cancelled()
    assert not wakes


def test_run_serialized_aborts_queued_cancelled_waiter_without_touching_gui() -> None:
    entered_body = False
    holder_ready = threading.Event()
    release_holder = threading.Event()

    def _hold_lock() -> None:
        with srv._WECHAT_GUI_LOCK:
            holder_ready.set()
            release_holder.wait(timeout=3.0)

    t_holder = threading.Thread(target=_hold_lock, daemon=True)
    t_holder.start()
    assert holder_ready.wait(timeout=1.0)

    mon = OperationMonitor(mode="inline")
    timer = threading.Timer(0.12, lambda: mon.request_cancel("queued_timeout"))
    timer.start()
    t0 = time.monotonic()
    try:
        with bind_monitor(mon):
            with pytest.raises(OperationCancelledError, match="queued_timeout"):
                with srv._run_serialized():
                    entered_body = True
        elapsed = time.monotonic() - t0
        assert elapsed < 0.8
        assert not entered_body
        assert mon.latest_message is not None
        assert "Waiting for active WeChat GUI operation" in mon.latest_message
    finally:
        timer.cancel()
        release_holder.set()
        t_holder.join(timeout=1.0)


@pytest.mark.anyio
async def test_progress_notifications_reset_client_idle_timeout_and_deliver_result() -> None:
    """
    Simulate an MCP client with a short idle timeout (0.35s) that resets its timer
    whenever `notifications/progress` arrives: a 5-step (0.75s) scan completes and
    returns its full result instead of timing out.
    """
    c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)
    s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)

    def _fake_resolve(chat_name: str) -> tuple[str | None, dict[str, Any] | None]:
        return chat_name, None

    def _fake_fetch(**kwargs: Any) -> dict[str, Any]:
        for step in range(5):
            check_cancelled()
            report_progress(
                float((step + 1) * 20),
                100.0,
                f"Scanned {(step + 1) * 20}/100 messages",
                force=True,
            )
            time.sleep(0.15)
        return {
            "messages": [{"sender": "OTHER", "text": "deep-page-ok"}],
            "returned_count": 1,
            "offset": kwargs.get("offset", 0),
            "limit": kwargs.get("limit", 50),
            "has_more": False,
            "next_offset": None,
        }

    progress_seen: list[tuple[float, float | None, str | None]] = []
    last_activity = [time.monotonic()]

    async def _on_progress(p: float, total: float | None, msg: str | None) -> None:
        last_activity[0] = time.monotonic()
        progress_seen.append((p, total, msg))

    with (
        patch.object(srv, "_resolve_or_open_chat", side_effect=_fake_resolve),
        patch.object(srv, "fetch_messages_page", side_effect=_fake_fetch),
    ):
        async with anyio.create_task_group() as tg:
            async def _serve() -> None:
                await serve_dual_era_loop(
                    srv.mcp._lowlevel_server,
                    c2s_recv,
                    s2c_send,
                    lifespan_state=None,
                )

            tg.start_soon(_serve)
            async with ClientSession(s2c_recv, c2s_send) as client:
                await client.initialize()

                # Watchdog enforcing 0.38s idle timeout reset by _on_progress
                done_flag = False
                result_box: list[Any] = []

                async def _watchdog(call_scope: anyio.CancelScope) -> None:
                    while not done_flag:
                        await anyio.sleep(0.05)
                        if not done_flag and (time.monotonic() - last_activity[0]) > 0.38:
                            call_scope.cancel()
                            return

                async with anyio.create_task_group() as call_tg:
                    call_tg.start_soon(_watchdog, call_tg.cancel_scope)
                    res = await client.call_tool(
                        "fetch_messages_by_chat",
                        {"chat_name": "ActiveGroup", "offset": 600, "limit": 50},
                        progress_callback=_on_progress,
                    )
                    done_flag = True
                    result_box.append(res)

                assert len(result_box) == 1
                assert not result_box[0].is_error
                payload = json.loads(result_box[0].content[0].text)
                assert payload["ok"] is True
                assert payload["messages"][0]["text"] == "deep-page-ok"
                assert len(progress_seen) >= 4
                assert [p[0] for p in progress_seen] == sorted(p[0] for p in progress_seen)

            tg.cancel_scope.cancel()


@pytest.mark.anyio
async def test_client_timeout_cancels_worker_and_releases_gui_lock_for_immediate_retry() -> None:
    c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)
    s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)

    executed_steps: list[str] = []

    def _fake_resolve(chat_name: str) -> tuple[str | None, dict[str, Any] | None]:
        return chat_name, None

    def _fake_fetch(**kwargs: Any) -> dict[str, Any]:
        is_slow = kwargs.get("limit") == 50
        steps = 15 if is_slow else 1
        tag = "slow" if is_slow else "fast"
        for s in range(steps):
            check_cancelled()
            time.sleep(0.12)
            check_cancelled()
            executed_steps.append(f"{tag}:{s + 1}")
        return {
            "messages": [{"sender": "OTHER", "text": f"{tag}-ok"}],
            "returned_count": 1,
            "offset": kwargs.get("offset", 0),
            "limit": kwargs.get("limit", 30),
            "has_more": False,
            "next_offset": None,
        }

    with (
        patch.object(srv, "_resolve_or_open_chat", side_effect=_fake_resolve),
        patch.object(srv, "fetch_messages_page", side_effect=_fake_fetch),
    ):
        async with anyio.create_task_group() as tg:
            async def _serve() -> None:
                await serve_dual_era_loop(
                    srv.mcp._lowlevel_server,
                    c2s_recv,
                    s2c_send,
                    lifespan_state=None,
                )

            tg.start_soon(_serve)
            async with ClientSession(s2c_recv, c2s_send) as client:
                await client.initialize()

                with pytest.raises(MCPError):
                    await client.call_tool(
                        "fetch_messages_by_chat",
                        {"chat_name": "BigGroup", "offset": 670, "limit": 50},
                        read_timeout_seconds=0.28,
                    )

                # Immediate retry with tight timeout succeeds because Call #1 aborted & released GUI lock
                retry_res = await client.call_tool(
                    "fetch_messages_by_chat",
                    {"chat_name": "BigGroup", "offset": 670, "limit": 30},
                    read_timeout_seconds=0.75,
                )
                assert not retry_res.is_error
                payload = json.loads(retry_res.content[0].text)
                assert payload["ok"] is True
                assert payload["messages"][0]["text"] == "fast-ok"

                await anyio.sleep(0.25)
                slow_steps = [s for s in executed_steps if s.startswith("slow:")]
                assert len(slow_steps) <= 3

            tg.cancel_scope.cancel()


def test_cancelled_fetch_preserves_committed_pagination_cache_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fm_mod.invalidate_pagination_cache()

    def _make_frame(idx: int) -> tuple[WindowSnapshot, Rect]:
        img = Image.new("RGB", (600, 500), (245, 245, 245))
        # Stamp unique pixels so frame signatures are distinct per screen
        for dx in range(20):
            for dy in range(20):
                img.putpixel((220 + dx, 120 + dy + idx * 30), ((idx * 53) % 255, 80, 140))
        snap = WindowSnapshot(
            window_id=101,
            title="Weixin",
            bounds=Rect(0.0, 0.0, 600.0, 500.0),
            cg_image=None,
            image_1x=img,
        )
        return snap, Rect(200.0, 60.0, 380.0, 380.0)

    snap0, area = _make_frame(0)
    snap1, _ = _make_frame(1)
    snap2, _ = _make_frame(2)
    frames = [snap0, snap1, snap2]
    pos = {"i": 0}
    mon = OperationMonitor(mode="inline")

    monkeypatch.setattr(fm_mod, "activate_wechat", lambda: 999)
    monkeypatch.setattr(fm_mod, "scroll_to_bottom", lambda _pid: (snap0, area, 1))
    monkeypatch.setattr(fm_mod, "ensure_main_window_frontmost", lambda *a, **k: None)
    monkeypatch.setattr(fm_mod, "find_main_wechat_window", lambda _pid: {"window_id": 101})

    def _fake_post_scroll(_pt: Any, delta: int) -> None:
        if delta > 0:
            pos["i"] = min(len(frames) - 1, pos["i"] + 1)
            if pos["i"] == 2:
                # Cancel right after scrolling onto screen 2 before screen 2 completes
                mon.request_cancel("mid_scan_timeout")
        else:
            pos["i"] = 0

    monkeypatch.setattr(fm_mod, "post_scroll", _fake_post_scroll)
    monkeypatch.setattr(fm_mod, "capture_window", lambda _w: frames[pos["i"]])
    monkeypatch.setattr(fm_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        fm_mod,
        "detect_message_bubbles",
        lambda _img, _area: [
            fm_mod.DetectedBubble(
                sender="OTHER",
                rect=Rect(250.0, 160.0, 180.0, 38.0),
            )
        ],
    )
    screen_texts = ["最新消息 alpha", "更早历史记录 bravo", "远古讨论归档 charlie"]
    monkeypatch.setattr(
        fm_mod,
        "ocr_region",
        lambda _snap, _reg, **kw: [
            OCRTextBox(
                text=screen_texts[pos["i"]],
                rect=Rect(256.0, 168.0, 150.0, 20.0),
                confidence=0.99,
            )
        ],
    )

    # Pre-seed a larger stale checkpoint from a DIFFERENT chat (`bottom_sig` mismatch)
    # to ensure cancelled scan on the new chat overwrites it instead of being dropped.
    fm_mod._PAGINATION_CACHE = fm_mod._PaginationCheckpoint(
        created_monotonic=time.monotonic(),
        env_key=("stale_other_env",),
        header_sig=b"other-header",
        bottom_sig=b"other-bottom",
        resume_sig=b"other-resume",
        resume_image_1x=snap0.image_1x,
        resume_profile=[],
        resume_scrolls=4,
        messages=tuple(
            fm_mod.ChatMessage(sender="OTHER", text=f"other-chat-msg-{k}")
            for k in range(6)
        ),
        exhausted=False,
        english_refined_rev=frozenset(range(6)),
        forwarded_done_rev=frozenset(),
        voice_done_rev=frozenset(),
        resume_visible_rev=frozenset(),
    )

    with bind_monitor(mon):
        with pytest.raises(OperationCancelledError, match="mid_scan_timeout"):
            fm_mod.fetch_messages_page(
                limit=20,
                offset=50,
                expand_forwarded=False,
                transcribe_voice=False,
            )

    # Rewound back to bottom AND saved committed frames 0..1 to _PAGINATION_CACHE
    assert pos["i"] == 0
    ckpt = fm_mod._PAGINATION_CACHE
    assert ckpt is not None
    assert ckpt.exhausted is False
    saved_texts = [m.text for m in ckpt.messages]
    assert "other-chat-msg-0" not in saved_texts
    assert "最新消息 alpha" in saved_texts
    assert "更早历史记录 bravo" in saved_texts
    assert "远古讨论归档 charlie" not in saved_texts
    fm_mod.invalidate_pagination_cache()


@pytest.mark.anyio
async def test_sep2663_tasks_lifecycle_capability_negotiation_and_cancel() -> None:
    srv._TASKS_EXTENSION.manager.clear_for_tests()
    c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage | Exception](64)
    s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage | Exception](64)
    client: JSONRPCDispatcher[Any] = JSONRPCDispatcher(s2c_recv, c2s_send)

    release_slow = threading.Event()
    slow_started = threading.Event()
    slow_cleaned_up = threading.Event()

    def _fake_resolve(chat_name: str) -> tuple[str | None, dict[str, Any] | None]:
        return chat_name, None

    def _fake_fetch(**kwargs: Any) -> dict[str, Any]:
        mode = kwargs.get("chat_name", "")
        offset = kwargs.get("offset", 0)
        if offset == 0:
            # Fast inline completion (< grace window)
            return {
                "messages": [{"sender": "OTHER", "text": "inline-fast"}],
                "returned_count": 1,
                "offset": 0,
                "limit": kwargs.get("limit", 10),
                "has_more": False,
                "next_offset": None,
            }
        if offset == 999:
            # Cancellable long task
            slow_started.set()
            try:
                for step in range(40):
                    check_cancelled()
                    report_progress(float(step), 40.0, f"Deep scan step {step}/40", force=True)
                    time.sleep(0.05)
            finally:
                slow_cleaned_up.set()
            return {
                "messages": [],
                "returned_count": 0,
                "offset": 999,
                "limit": 10,
                "has_more": False,
                "next_offset": None,
            }
        # Normal async task completion
        _ = mode
        for step in range(4):
            check_cancelled()
            report_progress(float(step + 1), 4.0, f"Scanning page step {step + 1}/4", force=True)
            time.sleep(0.08)
        release_slow.wait(timeout=0.05)
        return {
            "messages": [{"sender": "OTHER", "text": "task-completed-msg"}],
            "returned_count": 1,
            "offset": offset,
            "limit": kwargs.get("limit", 20),
            "has_more": False,
            "next_offset": None,
        }

    with (
        patch.dict(os.environ, {"WECHAT_MCP_TASK_GRACE_SECONDS": "0.12"}),
        patch.object(srv, "_resolve_or_open_chat", side_effect=_fake_resolve),
        patch.object(srv, "fetch_messages_page", side_effect=_fake_fetch),
    ):
        async with anyio.create_task_group() as tg:
            async def _run_srv() -> None:
                await serve_dual_era_loop(
                    srv.mcp._lowlevel_server,
                    c2s_recv,
                    s2c_send,
                    lifespan_state=None,
                )

            async def _run_cli(
                *, task_status: anyio.abc.TaskStatus[None] = anyio.TASK_STATUS_IGNORED
            ) -> None:
                await client.run(
                    lambda *_: anyio.sleep(0),  # type: ignore[arg-type,return-value]
                    lambda *_: anyio.sleep(0),
                    task_status=task_status,
                )

            tg.start_soon(_run_srv)
            await tg.start(_run_cli)

            # 1. Discovery advertises io.modelcontextprotocol/tasks
            disc = await client.send_raw_request(
                "server/discover", {"_meta": _modern_meta(with_tasks=False)}
            )
            assert TASKS_EXTENSION_ID in disc["capabilities"]["extensions"]

            # 2. Fast tool call (< 0.12s grace) returns inline CallToolResult(resultType="complete")
            fast_res = await client.send_raw_request(
                "tools/call",
                {
                    "name": "fetch_messages_by_chat",
                    "arguments": {"chat_name": "FastChat", "offset": 0, "limit": 10},
                    "_meta": _modern_meta(with_tasks=True),
                },
            )
            assert fast_res["resultType"] == "complete"
            assert json.loads(fast_res["content"][0]["text"])["messages"][0]["text"] == "inline-fast"

            # 3. Non-declaring client NEVER gets CreateTaskResult even when > grace window
            undeclared_res = await client.send_raw_request(
                "tools/call",
                {
                    "name": "fetch_messages_by_chat",
                    "arguments": {"chat_name": "SlowChat", "offset": 500, "limit": 20},
                    "_meta": _modern_meta(with_tasks=False),
                },
            )
            assert undeclared_res["resultType"] == "complete"
            assert json.loads(undeclared_res["content"][0]["text"])["messages"][0]["text"] == "task-completed-msg"

            # 4. Non-declaring client calling tasks/get, tasks/cancel, tasks/update, or
            #    subscriptions/listen(taskIds=...) gets -32021 MISSING_REQUIRED_CLIENT_CAPABILITY
            for method_name, extra_params in (
                ("tasks/get", {"taskId": "abc"}),
                ("tasks/cancel", {"taskId": "abc"}),
                ("tasks/update", {"taskId": "abc", "inputResponses": {}}),
                ("subscriptions/listen", {"notifications": {"taskIds": ["abc"]}}),
            ):
                with pytest.raises(MCPError) as cap_err:
                    await client.send_raw_request(
                        method_name,
                        {**extra_params, "_meta": _modern_meta(with_tasks=False)},
                    )
                assert cap_err.value.error.code == MISSING_REQUIRED_CLIENT_CAPABILITY
                assert (
                    TASKS_EXTENSION_ID
                    in cap_err.value.error.data["requiredCapabilities"]["extensions"]
                )

            # 5. Removed methods tasks/result & tasks/list return -32601 METHOD_NOT_FOUND
            for removed_method in ("tasks/result", "tasks/list"):
                with pytest.raises(MCPError) as mnf_err:
                    await client.send_raw_request(
                        removed_method,
                        {"_meta": _modern_meta(with_tasks=True)},
                    )
                assert mnf_err.value.error.code == METHOD_NOT_FOUND

            # 6. Declaring client on slow call gets flat CreateTaskResult(resultType="task")
            created = await client.send_raw_request(
                "tools/call",
                {
                    "name": "fetch_messages_by_chat",
                    "arguments": {"chat_name": "SlowChat", "offset": 500, "limit": 20},
                    "_meta": _modern_meta(with_tasks=True),
                },
            )
            assert created["resultType"] == "task"
            assert created["status"] == "working"
            assert isinstance(created["taskId"], str) and len(created["taskId"]) >= 16
            assert isinstance(created["ttlMs"], int)
            assert isinstance(created["pollIntervalMs"], int)
            assert "task" not in created  # flat SEP-2663 shape, not 2025 nested shape

            tid = created["taskId"]
            final_poll: dict[str, Any] | None = None
            for _ in range(30):
                polled = await client.send_raw_request(
                    "tasks/get",
                    {"taskId": tid, "_meta": _modern_meta(with_tasks=True)},
                )
                assert polled["resultType"] == "complete"
                if polled["status"] == "completed":
                    final_poll = polled
                    break
                await anyio.sleep(0.05)

            assert final_poll is not None
            assert final_poll["result"]["isError"] is False
            assert (
                json.loads(final_poll["result"]["content"][0]["text"])["messages"][0]["text"]
                == "task-completed-msg"
            )

            # Idempotent tasks/cancel & tasks/update on terminal task return empty complete ack
            ack_cancel = await client.send_raw_request(
                "tasks/cancel",
                {"taskId": tid, "_meta": _modern_meta(with_tasks=True)},
            )
            assert ack_cancel["resultType"] == "complete"
            ack_update = await client.send_raw_request(
                "tasks/update",
                {
                    "taskId": tid,
                    "inputResponses": {"unused_key": {"action": "accept"}},
                    "_meta": _modern_meta(with_tasks=True),
                },
            )
            assert ack_update["resultType"] == "complete"

            # 7. Tool-level error (isError=True / {"ok": False}) uses status="completed", NOT "failed"
            with patch.dict(os.environ, {"WECHAT_MCP_TASK_GRACE_SECONDS": "0"}):
                err_task = await client.send_raw_request(
                    "tools/call",
                    {
                        "name": "fetch_messages_by_chat",
                        "arguments": {"chat_name": "ValidChat", "offset": 0, "limit": 0},
                        "_meta": _modern_meta(with_tasks=True),
                    },
                )
                assert err_task["resultType"] == "task"
                err_tid = err_task["taskId"]
                for _ in range(20):
                    ep = await client.send_raw_request(
                        "tasks/get",
                        {"taskId": err_tid, "_meta": _modern_meta(with_tasks=True)},
                    )
                    if ep["status"] != "working":
                        assert ep["status"] == "completed"
                        assert json.loads(ep["result"]["content"][0]["text"])["ok"] is False
                        break
                    await anyio.sleep(0.03)

            # 8. tasks/cancel cooperatively stops a running task & releases GUI lock
            cancel_created = await client.send_raw_request(
                "tools/call",
                {
                    "name": "fetch_messages_by_chat",
                    "arguments": {"chat_name": "SlowChat", "offset": 999, "limit": 10},
                    "_meta": _modern_meta(with_tasks=True),
                },
            )
            assert cancel_created["resultType"] == "task"
            cancel_tid = cancel_created["taskId"]
            assert slow_started.wait(timeout=1.0)

            c_ack = await client.send_raw_request(
                "tasks/cancel",
                {"taskId": cancel_tid, "_meta": _modern_meta(with_tasks=True)},
            )
            assert c_ack["resultType"] == "complete"
            assert slow_cleaned_up.wait(timeout=1.0)

            cancelled_poll: dict[str, Any] | None = None
            for _ in range(20):
                cp = await client.send_raw_request(
                    "tasks/get",
                    {"taskId": cancel_tid, "_meta": _modern_meta(with_tasks=True)},
                )
                if cp["status"] == "cancelled":
                    cancelled_poll = cp
                    break
                await anyio.sleep(0.05)
            assert cancelled_poll is not None
            assert cancelled_poll["status"] == "cancelled"

            # 9. Unknown taskId returns -32602 INVALID_PARAMS
            for method_name, extra_params in (
                ("tasks/get", {"taskId": "does-not-exist"}),
                ("tasks/cancel", {"taskId": "does-not-exist"}),
                ("tasks/update", {"taskId": "does-not-exist", "inputResponses": {}}),
            ):
                with pytest.raises(MCPError) as unk_err:
                    await client.send_raw_request(
                        method_name,
                        {**extra_params, "_meta": _modern_meta(with_tasks=True)},
                    )
                assert unk_err.value.error.code == INVALID_PARAMS

            tg.cancel_scope.cancel()


@pytest.mark.anyio
async def test_streamable_http_routing_headers_on_tasks_methods() -> None:
    """
    Verify SEP-2663 Streamable HTTP routing headers: matching `Mcp-Method` + `Mcp-Name`
    succeeds (200), while missing or mismatched `Mcp-Name` vs `params.taskId` returns `-32020` (400).
    """
    ext = WeChatTasksExtension(TaskManager())
    local_mcp = srv.MCPServer(
        "Test Tasks HTTP",
        version="1.0.0",
        extensions=[ext],
        middleware=[ext.subscriptions_middleware],
    )

    @local_mcp.tool()
    def slow_op() -> dict[str, Any]:
        time.sleep(0.15)
        return {"ok": True}

    app = local_mcp.streamable_http_app()

    async def _asgi_post(headers: dict[str, str], payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        body_bytes = json.dumps(payload).encode("utf-8")
        raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers.items()]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1:8000"),
                *raw_headers,
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8000),
        }
        sent_req = False
        status_code = 0
        chunks: list[bytes] = []

        async def _receive() -> dict[str, Any]:
            nonlocal sent_req
            if not sent_req:
                sent_req = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            await anyio.sleep_forever()
            return {"type": "http.disconnect"}

        async def _send(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))

        await app(scope, _receive, _send)
        return status_code, json.loads(b"".join(chunks).decode("utf-8"))

    with patch.dict(os.environ, {"WECHAT_MCP_TASK_GRACE_SECONDS": "0"}):
        async with app.router.lifespan_context(app):
            base_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2026-07-28",
            }
            c_status, c_body = await _asgi_post(
                {
                    **base_headers,
                    "Mcp-Method": "tools/call",
                    "Mcp-Name": "slow_op",
                },
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "slow_op",
                        "arguments": {},
                        "_meta": _modern_meta(with_tasks=True),
                    },
                },
            )
            assert c_status == 200
            task_id = c_body["result"]["taskId"]

            # Matching Mcp-Name == taskId succeeds
            ok_status, ok_body = await _asgi_post(
                {
                    **base_headers,
                    "Mcp-Method": "tasks/get",
                    "Mcp-Name": task_id,
                },
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tasks/get",
                    "params": {
                        "taskId": task_id,
                        "_meta": _modern_meta(with_tasks=True),
                    },
                },
            )
            assert ok_status == 200
            assert ok_body["result"]["taskId"] == task_id

            # Mismatched Mcp-Name != taskId is rejected with -32020 (HTTP 400)
            bad_status, bad_body = await _asgi_post(
                {
                    **base_headers,
                    "Mcp-Method": "tasks/get",
                    "Mcp-Name": f"{task_id}-mismatch",
                },
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tasks/get",
                    "params": {
                        "taskId": task_id,
                        "_meta": _modern_meta(with_tasks=True),
                    },
                },
            )
            assert bad_status == 400
            assert bad_body["error"]["code"] == HEADER_MISMATCH

            # Missing Mcp-Name header on tasks/get over Streamable HTTP is also rejected with -32020 (HTTP 400)
            missing_status, missing_body = await _asgi_post(
                {
                    **base_headers,
                    "Mcp-Method": "tasks/get",
                },
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tasks/get",
                    "params": {
                        "taskId": task_id,
                        "_meta": _modern_meta(with_tasks=True),
                    },
                },
            )
            assert missing_status == 400
            assert missing_body["error"]["code"] == HEADER_MISMATCH

            # Ladder order: Mcp-Name mismatch beats empty-string taskId schema validation (-32020 before -32602)
            ladder_status, ladder_body = await _asgi_post(
                {
                    **base_headers,
                    "Mcp-Method": "tasks/get",
                    "Mcp-Name": "wrong-header",
                },
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tasks/get",
                    "params": {
                        "taskId": "",
                        "_meta": _modern_meta(with_tasks=True),
                    },
                },
            )
            assert ladder_status == 400
            assert ladder_body["error"]["code"] == HEADER_MISMATCH


def test_task_manager_protocol_failure_maps_to_failed_status() -> None:
    mgr = TaskManager()

    async def _run() -> None:
        mon = OperationMonitor(mode="grace")

        async def _boom() -> Any:
            await anyio.sleep(0.05)
            raise MCPError(code=INTERNAL_ERROR, message="Simulated JSON-RPC fault")

        job = mgr.spawn_job(
            tool_name="broken_tool",
            protocol_version="2026-07-28",
            monitor=mon,
            coro_factory=_boom,
        )
        created = mgr.promote_job(job)
        assert created is not None
        tid = created["taskId"]
        await job.done_event.wait()
        snap = mgr.get_task(tid)
        assert snap["status"] == "failed"
        assert snap["error"]["code"] == INTERNAL_ERROR
        assert snap["error"]["message"] == "Simulated JSON-RPC fault"

    anyio.run(_run)


@pytest.mark.anyio
async def test_grace_window_burst_enforces_max_active_tasks_and_nested_lifespan() -> None:
    from wechat_mcp.tasks_extension import make_tasks_lifespan

    ext = WeChatTasksExtension(TaskManager())
    release_jobs = anyio.Event()

    async def _slow_coro() -> Any:
        await release_jobs.wait()
        return {"ok": True}

    with patch.dict(
        os.environ,
        {
            "WECHAT_MCP_MAX_ACTIVE_TASKS": "2",
            "WECHAT_MCP_TASK_GRACE_SECONDS": "0.08",
        },
    ):
        async with make_tasks_lifespan(ext):
            async with make_tasks_lifespan(ext):
                j1 = ext.manager.spawn_job(
                    tool_name="t1",
                    protocol_version="2026-07-28",
                    monitor=OperationMonitor(mode="grace"),
                    coro_factory=_slow_coro,
                )
                j2 = ext.manager.spawn_job(
                    tool_name="t2",
                    protocol_version="2026-07-28",
                    monitor=OperationMonitor(mode="grace"),
                    coro_factory=_slow_coro,
                )
                with pytest.raises(MCPError) as burst_err:
                    ext.manager.spawn_job(
                        tool_name="t3",
                        protocol_version="2026-07-28",
                        monitor=OperationMonitor(mode="grace"),
                        coro_factory=_slow_coro,
                    )
                assert burst_err.value.error.code == INTERNAL_ERROR

                c1 = ext.manager.promote_job(j1)
                c2 = ext.manager.promote_job(j2)
                assert c1 is not None and c2 is not None

            # Inner lifespan (e.g. one SSE connection closing) must NOT wipe active tasks!
            still_alive = ext.manager.get_task(c1["taskId"])
            assert still_alive["status"] == "working"
            release_jobs.set()
            await j1.done_event.wait()
            await j2.done_event.wait()


def test_report_progress_is_nonblocking_when_event_loop_stopped() -> None:
    import asyncio

    loop = asyncio.new_event_loop()
    ev = asyncio.Event()
    loop.run_until_complete(asyncio.sleep(0))
    # Loop is now stopped (not running) and not yet closed: report_progress must return immediately
    mon = OperationMonitor(
        mode="inline",
        min_progress_interval_sec=0.0,
        wakeup_fn=lambda: loop.call_soon_threadsafe(ev.set),
    )
    done = threading.Event()

    def _worker() -> None:
        mon.report_progress(1.0, 5.0, "tick", force=True)
        done.set()

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    assert done.wait(timeout=0.5)
    loop.close()
    # Even after loop.close(), RuntimeError inside wakeup_fn is swallowed safely
    mon.report_progress(2.0, 5.0, "tick-after-close", force=True)


@pytest.mark.anyio
async def test_sse_request_context_does_not_require_streamable_http_mcp_name_header() -> None:
    """
    On `--transport sse`, `SseServerTransport` populates `ctx.request` (Starlette POST
    request without `Mcp-Name`) while `dctx.transport.kind == 'jsonrpc'`. Verify `tasks/get`
    succeeds without falsely triggering Streamable HTTP `Mcp-Name` header rejection.
    """
    from types import SimpleNamespace
    from mcp.shared.message import ServerMessageMetadata

    ext = WeChatTasksExtension(TaskManager())
    local_mcp = srv.MCPServer(
        "Test Tasks SSE",
        version="1.0.0",
        extensions=[ext],
        middleware=[ext.subscriptions_middleware],
    )

    @local_mcp.tool()
    def sse_slow() -> dict[str, Any]:
        time.sleep(0.08)
        return {"ok": True}

    c2s_send, c2s_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)
    s2c_send, s2c_recv = anyio.create_memory_object_stream[SessionMessage | Exception](32)

    # Inject a fake Starlette request (with headers lacking Mcp-Name) via ServerMessageMetadata,
    # mirroring SseServerTransport._handle_post_message.
    fake_http_req = SimpleNamespace(headers={"content-type": "application/json"})

    with patch.dict(os.environ, {"WECHAT_MCP_TASK_GRACE_SECONDS": "0"}):
        async with anyio.create_task_group() as tg:
            async def _serve() -> None:
                await serve_dual_era_loop(
                    local_mcp._lowlevel_server,
                    c2s_recv,
                    s2c_send,
                    lifespan_state=None,
                )

            tg.start_soon(_serve)

            from mcp_types import JSONRPCRequest

            await c2s_send.send(
                SessionMessage(
                    message=JSONRPCRequest(
                        jsonrpc="2.0",
                        id=1,
                        method="tools/call",
                        params={
                            "name": "sse_slow",
                            "arguments": {},
                            "_meta": _modern_meta(with_tasks=True),
                        },
                    ),
                    metadata=ServerMessageMetadata(request_context=fake_http_req),
                )
            )
            first_reply = await s2c_recv.receive()
            tid = first_reply.message.result["taskId"]

            await c2s_send.send(
                SessionMessage(
                    message=JSONRPCRequest(
                        jsonrpc="2.0",
                        id=2,
                        method="tasks/get",
                        params={
                            "taskId": tid,
                            "_meta": _modern_meta(with_tasks=True),
                        },
                    ),
                    metadata=ServerMessageMetadata(request_context=fake_http_req),
                )
            )
            second_reply = await s2c_recv.receive()
            assert hasattr(second_reply.message, "result")
            assert second_reply.message.result["taskId"] == tid
            tg.cancel_scope.cancel()


@pytest.mark.anyio
async def test_overlapping_shutdown_and_reconnect_preserves_new_connection_tasks() -> None:
    mgr = TaskManager()
    cleanup_entered = anyio.Event()
    release_cleanup = anyio.Event()
    release_new = anyio.Event()

    async def _job_old_coro() -> Any:
        try:
            await anyio.sleep_forever()
        finally:
            cleanup_entered.set()
            with anyio.CancelScope(shield=True):
                await release_cleanup.wait()

    async def _job_new_coro() -> Any:
        await release_new.wait()
        return {"ok": True}

    mgr.enter_lifespan()
    j_old = mgr.spawn_job(
        tool_name="old_tool",
        protocol_version="2026-07-28",
        monitor=OperationMonitor(mode="grace"),
        coro_factory=_job_old_coro,
    )
    c_old = mgr.promote_job(j_old)
    assert c_old is not None

    assert mgr.exit_lifespan() is True

    async with anyio.create_task_group() as tg:
        async def _do_shutdown() -> None:
            await mgr.shutdown(timeout_sec=2.0)

        tg.start_soon(_do_shutdown)
        await anyio.sleep(0.02)
        if j_old.future is not None:
            j_old.future.cancel()
        await cleanup_entered.wait()

        # Reconnecting SSE session enters lifespan while old shutdown is still awaiting j_old cleanup
        mgr.enter_lifespan()
        j_new = mgr.spawn_job(
            tool_name="new_tool",
            protocol_version="2026-07-28",
            monitor=OperationMonitor(mode="grace"),
            coro_factory=_job_new_coro,
        )
        c_new = mgr.promote_job(j_new)
        assert c_new is not None

        release_cleanup.set()

    # Old task was purged, while new session's task and active job count remain intact
    with pytest.raises(MCPError):
        mgr.get_task(c_old["taskId"])
    alive = mgr.get_task(c_new["taskId"])
    assert alive["status"] == "working"

    release_new.set()
    await j_new.done_event.wait()
    assert mgr.exit_lifespan() is True
    await mgr.shutdown()


def test_fair_reentrant_gui_lock_strict_fifo_no_barging_and_cancel_handoff() -> None:
    lock = srv._FairReentrantLock()

    # 1. Re-entrancy and RLock error contract:
    with pytest.raises(ValueError):
        lock.acquire(blocking=False, timeout=0.5)
    with pytest.raises(ValueError):
        lock.acquire(blocking=True, timeout=-2.0)
    with pytest.raises(RuntimeError):
        lock.release()

    with lock:
        assert lock.acquire(blocking=False) is True
        lock.release()

    # 2. Strict FIFO across 8 queued threads + blocking=False bargers + cancelled mid-queue waiter:
    hold_initial = threading.Event()
    release_initial = threading.Event()
    entered_order: list[int] = []
    order_lock = threading.Lock()
    enqueued_events = [threading.Event() for _ in range(7)]
    cancel_mid = OperationMonitor(mode="inline")

    def _holder() -> None:
        with lock:
            hold_initial.set()
            release_initial.wait(timeout=3.0)

    t0 = threading.Thread(target=_holder, daemon=True)
    t0.start()
    assert hold_initial.wait(timeout=1.0)

    stop_barger = threading.Event()

    def _queued_worker(idx: int) -> None:
        mon = cancel_mid if idx == 2 else OperationMonitor(mode="inline")
        with bind_monitor(mon):
            try:
                lock.acquire_cancellable(
                    check_cancel=check_cancelled,
                    on_contended=lambda: enqueued_events[idx].set(),
                    on_heartbeat=lambda _w: None,
                    poll_interval=0.04,
                    heartbeat_interval=5.0,
                )
            except OperationCancelledError:
                return
            try:
                with order_lock:
                    entered_order.append(idx)
                time.sleep(0.015)
                if idx == 6:
                    stop_barger.set()
            finally:
                lock.release()

    workers: list[threading.Thread] = []
    for idx in range(7):
        tw = threading.Thread(target=_queued_worker, args=(idx,), daemon=True)
        tw.start()
        assert enqueued_events[idx].wait(timeout=1.0)
        workers.append(tw)

    # Cancel waiter #2 while queued, and have an aggressive barger spin `acquire(blocking=False)`:
    cancel_mid.request_cancel("mid_queue_abort")
    time.sleep(0.08)
    barger_stole = [False]

    def _barger() -> None:
        while not stop_barger.is_set():
            if lock.acquire(blocking=False):
                try:
                    if not stop_barger.is_set():
                        barger_stole[0] = True
                finally:
                    lock.release()
                return
            time.sleep(0.002)

    tb = threading.Thread(target=_barger, daemon=True)
    tb.start()

    release_initial.set()
    for tw in workers:
        tw.join(timeout=3.0)
    stop_barger.set()
    tb.join(timeout=1.0)
    t0.join(timeout=1.0)

    assert entered_order == [0, 1, 3, 4, 5, 6]
    assert barger_stole[0] is False


def test_navigation_scroll_cancellation_rewinds_sidebar_and_dismisses_search_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import make_dark_wechat_window, make_snapshot, paint_text_box
    import wechat_mcp.list_recent_chats_utils as lrc_utils
    import wechat_mcp.wechat_accessibility as wx_ax

    # 1. `_open_chat_via_background_sidebar_scroll` cancelled mid-scroll rewinds to top & never clicks:
    img_top = make_dark_wechat_window(900, 620)
    img_mid = make_dark_wechat_window(900, 620)
    paint_text_box(img_top, Rect(116.0, 84.0, 110.0, 16.0), (232, 232, 236))
    paint_text_box(img_mid, Rect(116.0, 210.0, 110.0, 16.0), (232, 232, 236))
    snap_top = make_snapshot(img_top, window_id=77, x=100.0, y=100.0)
    snap_mid = make_snapshot(img_mid, window_id=77, x=100.0, y=100.0)
    lay = wx_ax.detect_main_window_layout(img_top)

    mon1 = OperationMonitor(mode="inline")
    scroll_state = {"pos": 0, "rewound_bursts": 0}

    def _fake_cap(_w: Any) -> WindowSnapshot:
        return snap_top if scroll_state["pos"] == 0 else snap_mid

    def _fake_scroll(_pt: Any, delta: int) -> None:
        if delta < 0:
            scroll_state["pos"] = 1
            mon1.request_cancel("sidebar_timeout")
        else:
            scroll_state["rewound_bursts"] += 1
            scroll_state["pos"] = 0

    def _fake_rows(s_arg: WindowSnapshot, _sb: Rect, **_kw: Any) -> list[Any]:
        r = Rect(116.0, 84.0 if s_arg is snap_top else 210.0, 110.0, 16.0)
        return [
            lrc_utils.SidebarChatRow(
                chat_name="華夏香檳店客…",
                title_rect=r,
                screen_target=wx_ax.ScreenTarget(271.0, 192.0, r, "華夏香檳店客…"),
                raw_ocr_title="華夏香檳店客…",
            )
        ]

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (321, _fake_cap(None), lay))
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _p: {"window_id": 77, "title": "Weixin", "bounds": snap_top.bounds})
    monkeypatch.setattr(wx_ax, "capture_window", _fake_cap)
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda *_a: 1)
    monkeypatch.setattr(wx_ax, "post_scroll", _fake_scroll)
    monkeypatch.setattr(lrc_utils, "extract_sidebar_chat_rows", _fake_rows)
    monkeypatch.setattr(lrc_utils, "_is_sidebar_bottom_visible", lambda *_a: False)
    monkeypatch.setattr(
        wx_ax, "_click_and_verify_sidebar_target", lambda *_a, **_kw: pytest.fail("must not click after cancel")
    )

    with bind_monitor(mon1):
        with pytest.raises(OperationCancelledError, match="sidebar_timeout"):
            wx_ax._open_chat_via_background_sidebar_scroll("華夏香檳店客…")
    assert scroll_state["pos"] == 0
    assert scroll_state["rewound_bursts"] >= 3

    # 2. `_select_contact_from_search_results_ex` cancelled mid-scroll dismisses search popup:
    real_get_search_list = wx_ax.get_search_list
    mon2 = OperationMonitor(mode="inline")
    dismissed = {"n": 0}
    popup_meta = {"window_id": 88, "bounds": Rect(120.0, 52.0, 340.0, 420.0)}
    monkeypatch.setattr(wx_ax, "get_search_list", lambda **_kw: popup_meta)
    monkeypatch.setattr(
        wx_ax,
        "_collect_search_entries",
        lambda _s: [
            wx_ax.SearchEntry(wx_ax.ScreenTarget(160, 80, Rect(20, 80, 80, 14), "Contacts"), "Contacts", 80.0, is_header=True),
            wx_ax.SearchEntry(wx_ax.ScreenTarget(200, 120, Rect(80, 120, 90, 16), "OtherUser"), "OtherUser", 120.0),
        ],
    )
    monkeypatch.setattr(
        wx_ax,
        "scroll_popup_down",
        lambda *_a, **_kw: mon2.request_cancel("popup_timeout"),
    )
    monkeypatch.setattr(
        wx_ax,
        "dismiss_search_popup_if_open",
        lambda: dismissed.__setitem__("n", dismissed["n"] + 1),
    )
    with bind_monitor(mon2):
        with pytest.raises(OperationCancelledError, match="popup_timeout"):
            wx_ax._select_contact_from_search_results_ex("MissingTarget")
    assert dismissed["n"] == 1

    # 3. Direct `get_search_list()` cancellation (e.g. from `add_contact_by_wechat_id`) also dismisses popup:
    mon3 = OperationMonitor(mode="inline")
    mon3.request_cancel("search_list_poll_cancelled")
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_kw: 321)
    with bind_monitor(mon3):
        with pytest.raises(OperationCancelledError, match="search_list_poll_cancelled"):
            real_get_search_list(timeout=0.5)
    assert dismissed["n"] == 2

