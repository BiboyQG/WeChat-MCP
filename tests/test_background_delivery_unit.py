from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from PIL import Image, ImageDraw
import pytest
import Quartz

from conftest import make_dark_wechat_window, paint_text_box
import wechat_mcp.forwarded_messages_utils as fhist_mod
import wechat_mcp.list_recent_chats_utils as lrc_mod
import wechat_mcp.publish_moment_utils as pm_mod
import wechat_mcp.wechat_accessibility as wx_ax
from wechat_mcp.wechat_errors import WeChatOperationError
import wechat_mcp.wechat_input as wx_in
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


@pytest.fixture(autouse=True)
def _reset_input_delivery_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", False)
    wx_in._INPUT_STATE.__dict__.clear()
    yield
    wx_in._INPUT_STATE.__dict__.clear()


def test_click_intent_slps_routing_and_native_bindings_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)

    windows = [
        {
            "window_id": 100,
            "layer": 0,
            "title": "Weixin",
            "bounds": Rect(100.0, 100.0, 800.0, 600.0),
        },
        {
            "window_id": 250,
            "layer": 3,
            "title": "",
            "bounds": Rect(140.0, 140.0, 320.0, 240.0),
        },
        {
            "window_id": 301,
            "layer": 21,
            "title": "",
            "bounds": Rect(240.0, 240.0, 150.0, 120.0),
        },
    ]
    monkeypatch.setattr(wx_in, "list_all_wechat_cgwindows", lambda _p, **_kw: list(windows))
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _p, wid: next((w for w in windows if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(wx_in, "find_main_wechat_window", lambda _p: windows[0])
    monkeypatch.setattr(wx_in, "_set_window_location", lambda *_a: None)
    monkeypatch.setattr(wx_in, "_post_event_to_pid", lambda *_a: None)

    slps_calls: list[tuple[int, int, bool]] = []
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda pid, wid, *, active: (slps_calls.append((pid, wid, active)) or 0),
    )

    # 1. Passive navigation click updates last_keyboard_wid WITHOUT sending SLPS
    with wx_in.passive_click_context():
        assert wx_in.post_routed_click(555, 520.0, 180.0, button="left") is True
    assert slps_calls == []
    assert wx_in._INPUT_STATE.last_keyboard_wid == 100

    # 1b. Clicking inside unpinned layer-3 GlobalSearchPopup (250) must NOT promote 250 via SLPS
    #     (which would defocus main_wid's search QLineEdit) or clobber last_keyboard_wid (100).
    wx_in._INPUT_STATE.last_slps_active = (555, 100)
    assert wx_in.post_routed_click(555, 180.0, 180.0, button="left") is True
    assert slps_calls == []
    assert wx_in._INPUT_STATE.last_keyboard_wid == 100
    wx_in._INPUT_STATE.last_slps_active = None

    # 2. Clicking a layer-21 menu item when SLPS was not yet active backfills SLPS onto host (100), never 301
    assert wx_in.post_routed_click(555, 260.0, 260.0, button="left") is True
    assert slps_calls == [(555, 100, True)]

    # 3. Right-click inside passive_click_context STILL forces menu_open SLPS on host window
    wx_in._INPUT_STATE.__dict__.clear()
    slps_calls.clear()
    with wx_in.passive_click_context():
        assert wx_in.post_routed_click(555, 520.0, 180.0, button="right") is True
    assert slps_calls == [(555, 100, True)]

    # 4. Graceful HID fallback if private CoreGraphics/SkyLight symbols ever fail to load
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", False)
    monkeypatch.setattr(wx_in._NativeBindings, "_loaded", False)
    monkeypatch.setattr(wx_in._NativeBindings, "_available", False)
    monkeypatch.setattr(
        wx_in.ctypes,
        "CDLL",
        lambda _p: (_ for _ in ()).throw(OSError("missing symbol")),
    )
    assert wx_in.is_routed_backend_available() is False
    assert wx_in.is_hid_input_allowed() is True


def test_resolve_target_window_z_order_pinning_and_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    windows = [
        {
            "window_id": 200,
            "layer": 0,
            "title": "Chat History",
            "bounds": Rect(120.0, 120.0, 400.0, 400.0),
        },
        {
            "window_id": 100,
            "layer": 0,
            "title": "Weixin",
            "bounds": Rect(100.0, 100.0, 900.0, 700.0),
        },
        {
            "window_id": 300,
            "layer": 21,
            "title": "",
            "bounds": Rect(200.0, 200.0, 160.0, 120.0),
        },
    ]
    monkeypatch.setattr(
        wx_in,
        "list_all_wechat_cgwindows",
        lambda _pid, min_width=16.0, min_height=16.0, **_kw: list(windows),
    )

    # Layer 21 context menu beats both layer-0 windows regardless of list position
    hit_menu = wx_in.resolve_target_window_at_point(999, 240.0, 240.0)
    assert hit_menu is not None
    assert hit_menu.window_id == 300
    assert (hit_menu.local_x, hit_menu.local_y) == (40.0, 40.0)

    # Outside layer-21 menu, top-most layer-0 window (200) wins by Z-order
    hit_aux = wx_in.resolve_target_window_at_point(999, 150.0, 150.0)
    assert hit_aux is not None
    assert hit_aux.window_id == 200

    # Pinning main window (100) routes overlapping layer-0 points to 100,
    # while STILL allowing higher-layer context menus (layer=21) to take precedence!
    with wx_in.target_window_context(999, 100):
        hit_pinned = wx_in.resolve_target_window_at_point(999, 150.0, 150.0)
        assert hit_pinned is not None
        assert hit_pinned.window_id == 100
        assert (hit_pinned.local_x, hit_pinned.local_y) == (50.0, 50.0)

        hit_menu_while_pinned = wx_in.resolve_target_window_at_point(999, 240.0, 240.0)
        assert hit_menu_while_pinned is not None
        assert hit_menu_while_pinned.window_id == 300

    # Captured-window drift compensation: snapshot was taken at x=80,y=90 before window moved to x=100,y=100
    wx_in.note_captured_window(100, Rect(80.0, 90.0, 900.0, 700.0), layer=0)
    hit_drifted = wx_in.resolve_target_window_at_point(999, 90.0, 95.0)
    assert hit_drifted is not None
    assert hit_drifted.window_id == 100
    assert (hit_drifted.local_x, hit_drifted.local_y) == (10.0, 5.0)
    assert (hit_drifted.screen_x, hit_drifted.screen_y) == (110.0, 105.0)

    # Point outside all WeChat windows raises ui_target_out_of_bounds outside an external-dialog HID lease
    with pytest.raises(WeChatOperationError) as exc_out:
        wx_in.resolve_target_window_at_point(999, 2500.0, 2500.0)
    assert exc_out.value.error_code == "ui_target_out_of_bounds"

    # Inside allow_hid_input foreground lease, out-of-window point returns None for HID fallback
    with wx_in.require_foreground_session(
        None, reason="macos_save_panel", allow_hid_input=True
    ):
        assert wx_in.resolve_target_window_at_point(999, 2500.0, 2500.0) is None


def test_routed_click_scroll_keys_unicode_and_turn_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)

    windows = [
        {
            "window_id": 100,
            "layer": 0,
            "title": "Weixin",
            "bounds": Rect(100.0, 200.0, 800.0, 600.0),
        },
        {
            "window_id": 301,
            "layer": 21,
            "title": "",
            "bounds": Rect(300.0, 300.0, 150.0, 120.0),
        },
    ]
    monkeypatch.setattr(
        wx_in,
        "list_all_wechat_cgwindows",
        lambda _pid, **_kw: list(windows),
    )
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _pid, wid: next((w for w in windows if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(wx_in, "find_main_wechat_window", lambda _pid: windows[0])

    posted_events: list[tuple[int, int, int, tuple[float, float] | None]] = []
    win_locs: list[tuple[float, float]] = []
    slps_calls: list[tuple[int, int, bool]] = []

    monkeypatch.setattr(
        wx_in,
        "_set_window_location",
        lambda _ev, lx, ly: win_locs.append((round(lx, 1), round(ly, 1))),
    )
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda pid, wid, *, active: (slps_calls.append((pid, wid, active)) or 0),
    )

    def record_post(pid: int, ev: Any) -> None:
        ev_type = Quartz.CGEventGetType(ev)
        wid_field = Quartz.CGEventGetIntegerValueField(ev, 51)
        loc = Quartz.CGEventGetLocation(ev)
        posted_events.append((pid, ev_type, wid_field, (round(loc.x, 1), round(loc.y, 1))))

    monkeypatch.setattr(wx_in, "_post_event_to_pid", record_post)

    # 1. Left click on layer-0 window sets SLPS active BEFORE mouseDown and tracks last_keyboard_wid
    assert wx_in.post_routed_click(555, 180.0, 260.0, button="left") is True
    assert slps_calls == [(555, 100, True)]
    assert wx_in._INPUT_STATE.last_keyboard_wid == 100
    assert [e[1] for e in posted_events] == [
        Quartz.kCGEventMouseMoved,
        Quartz.kCGEventLeftMouseDown,
        Quartz.kCGEventLeftMouseUp,
    ]
    assert all(e[2] == 100 for e in posted_events)
    assert win_locs[-1] == (80.0, 60.0)

    # 2. Clicking layer-21 context menu item must NOT clobber last_keyboard_wid or emit SLPS
    posted_events.clear()
    assert wx_in.post_routed_click(555, 320.0, 330.0, button="left") is True
    assert slps_calls == [(555, 100, True)]
    assert wx_in._INPUT_STATE.last_keyboard_wid == 100
    assert all(e[2] == 301 for e in posted_events)

    # 3. Scroll routes wheel event without SLPS focus change
    posted_events.clear()
    assert wx_in.post_routed_scroll(555, 220.0, 300.0, -140) is True
    assert [e[1] for e in posted_events] == [
        Quartz.kCGEventMouseMoved,
        Quartz.kCGEventScrollWheel,
    ]

    # 4. UTF-16 surrogate-safe chunking & multi-line Shift+Return typing
    emoji_str = "A" * 15 + "🚀🎉" + "世界"
    chunks = wx_in.chunk_utf16_safe(emoji_str, max_utf16_units=16)
    assert "".join(chunks) == emoji_str
    for ch_piece in chunks:
        assert len(ch_piece.encode("utf-16-le")) // 2 <= 16

    # Control characters (e.g. tab) return False for pasteboard fallback
    assert wx_in.type_routed_unicode_text(555, "a\tb") is False

    posted_events.clear()
    typed_unicode: list[str] = []
    orig_set_uni = Quartz.CGEventKeyboardSetUnicodeString

    def spy_set_uni(ev: Any, length: int, text: str) -> None:
        if length > 0:
            typed_unicode.append(text)
        orig_set_uni(ev, length, text)

    monkeypatch.setattr(Quartz, "CGEventKeyboardSetUnicodeString", spy_set_uni)
    assert wx_in.type_routed_unicode_text(555, "第一行\nLine 2🚀") is True
    assert "".join(typed_unicode) == "第一行Line 2🚀"
    assert "\n" not in "".join(typed_unicode)

    # 5. Turn cleanup parks synthetic hover at (2, 2) and releases SLPS (active=False)
    class _FakeFrontApp:
        def processIdentifier(self) -> int:
            return 111  # User's editor, NOT WeChat (555)

    class _FakeWorkspace:
        def frontmostApplication(self) -> _FakeFrontApp:
            return _FakeFrontApp()

    fake_appkit = SimpleNamespace(
        NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: _FakeWorkspace()),
        NSRunningApplication=wx_in.AppKit.NSRunningApplication,
        NSApplicationActivateIgnoringOtherApps=wx_in.AppKit.NSApplicationActivateIgnoringOtherApps,
    )
    monkeypatch.setattr(wx_in, "AppKit", fake_appkit)
    wx_in.cleanup_turn_input_state()
    assert slps_calls[-1] == (555, 100, False)


def test_activate_wechat_and_foreground_session_focus_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    state = {"front_pid": 888, "wx_hidden": True, "activations": []}

    class _FakeApp:
        def __init__(self, pid: int, bundle_id: str) -> None:
            self._pid = pid
            self._bundle_id = bundle_id

        def processIdentifier(self) -> int:
            return self._pid

        def bundleIdentifier(self) -> str:
            return self._bundle_id

        def isHidden(self) -> bool:
            return state["wx_hidden"] if self._pid == 555 else False

        def unhide(self) -> None:
            state["wx_hidden"] = False
            state["activations"].append(("unhide", self._pid))

        def isActive(self) -> bool:
            return state["front_pid"] == self._pid

        def isTerminated(self) -> bool:
            return False

        def activateWithOptions_(self, _opts: int) -> bool:
            state["front_pid"] = self._pid
            state["activations"].append(("activate", self._pid))
            return True

    user_app = _FakeApp(888, "com.google.antigravity")
    wx_app = _FakeApp(555, wx_ax.WECHAT_BUNDLE_ID)

    class _FakeWS:
        def frontmostApplication(self) -> _FakeApp:
            return wx_app if state["front_pid"] == 555 else user_app

    fake_running_app = SimpleNamespace(
        runningApplicationsWithBundleIdentifier_=lambda bid: (
            [wx_app] if bid == wx_ax.WECHAT_BUNDLE_ID else []
        ),
        runningApplicationWithProcessIdentifier_=lambda pid: (
            wx_app if pid == 555 else user_app
        ),
    )
    fake_appkit = SimpleNamespace(
        NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: _FakeWS()),
        NSRunningApplication=fake_running_app,
        NSApplicationActivateIgnoringOtherApps=wx_in.AppKit.NSApplicationActivateIgnoringOtherApps,
    )
    monkeypatch.setattr(wx_ax, "AppKit", fake_appkit)
    monkeypatch.setattr(wx_in, "AppKit", fake_appkit)

    # 1. Unified activate_wechat unhides hidden WeChat without stealing focus
    assert wx_ax.activate_wechat() == 555
    assert state["activations"] == [("unhide", 555)]
    assert state["front_pid"] == 888

    # 2. require_foreground_session waits for active typing pause, borrows WeChat focus, and restores user_app (888)
    idle_samples = iter([0.05, 0.12, 0.30])
    idle_queries: list[int] = []
    monkeypatch.setattr(
        wx_in.Quartz,
        "CGEventSourceSecondsSinceLastEventType",
        lambda _state, ev_type: (idle_queries.append(int(ev_type)) or next(idle_samples, 0.5)),
    )
    state["activations"].clear()
    with wx_in.require_foreground_session(555, reason="global_search_popup"):
        assert state["front_pid"] == 555
    assert len(idle_queries) == 3
    assert state["front_pid"] == 888
    assert state["activations"] == [("activate", 555), ("activate", 888)]

    # 3. If user switched to another app mid-lease, require_foreground_session must NOT steal focus back
    state["activations"].clear()
    with wx_in.require_foreground_session(555, reason="global_search_popup"):
        state["front_pid"] = 999  # User clicked another app
    assert state["front_pid"] == 999
    assert state["activations"] == [("activate", 555)]

    # 4. Right-click context menu self-activation restores prior frontmost app immediately on layer-21 click
    state["front_pid"] = 888
    state["activations"].clear()
    menu_wins = [
        {"window_id": 100, "layer": 0, "title": "Weixin", "bounds": Rect(100, 100, 800, 600)},
        {"window_id": 301, "layer": 21, "title": "", "bounds": Rect(240, 240, 150, 120)},
    ]
    monkeypatch.setattr(wx_in, "list_all_wechat_cgwindows", lambda _p, **_kw: list(menu_wins))
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _p, wid: next((w for w in menu_wins if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(wx_in, "find_main_wechat_window", lambda _p: menu_wins[0])
    monkeypatch.setattr(wx_in, "_set_window_location", lambda *_a: None)
    monkeypatch.setattr(wx_in, "_post_slps_focus", lambda *_a, **_kw: 0)
    monkeypatch.setattr(
        wx_in,
        "_post_event_to_pid",
        lambda _p, ev: (
            state.__setitem__("front_pid", 555)
            if Quartz.CGEventGetType(ev) == Quartz.kCGEventRightMouseDown
            else None
        ),
    )
    assert wx_in.post_routed_click(555, 160.0, 180.0, button="right") is True
    assert state["front_pid"] == 555  # Simulates HIToolbox/NSMenu popup activation
    assert wx_in.post_routed_click(555, 260.0, 260.0, button="left") is True
    assert state["front_pid"] == 888  # Immediately restored to user_app on menu item click!
    assert state["activations"] == [("activate", 888)]

    # 5. Right-click NSMenu self-activation followed by require_foreground_session (e.g. Save As... NSSavePanel)
    #    adopts stolen_by_menu_prev_pid and restores user_app (888) upon exiting the lease!
    state["front_pid"] = 888
    state["activations"].clear()
    assert wx_in.post_routed_click(555, 160.0, 180.0, button="right") is True
    assert state["front_pid"] == 555
    with wx_in.require_foreground_session(555, reason="macos_save_panel", allow_hid_input=True):
        assert wx_in.post_routed_click(555, 260.0, 260.0, button="left") is True
        assert state["front_pid"] == 555
    assert state["front_pid"] == 888
    assert state["activations"] == [("activate", 888)]

    # 6. Right-click that does NOT spawn a menu / promote WeChat must NOT lock stale prev_pid
    #    when the user switches from app 888 -> app 999 before the next right-click.
    app_999 = _FakeApp(999, "dev.zed.Zed")
    fake_running_app.runningApplicationWithProcessIdentifier_ = lambda pid: (
        wx_app if pid == 555 else (app_999 if pid == 999 else user_app)
    )
    fake_appkit.NSWorkspace = SimpleNamespace(
        sharedWorkspace=lambda: SimpleNamespace(
            frontmostApplication=lambda: (
                wx_app if state["front_pid"] == 555 else (app_999 if state["front_pid"] == 999 else user_app)
            )
        )
    )
    state["front_pid"] = 888
    state["activations"].clear()
    monkeypatch.setattr(wx_in, "_post_event_to_pid", lambda *_a: None)  # No NSMenu self-activation
    assert wx_in.post_routed_click(555, 160.0, 180.0, button="right") is True
    assert state["front_pid"] == 888
    state["front_pid"] = 999  # User switches to Zed (999)
    monkeypatch.setattr(
        wx_in,
        "_post_event_to_pid",
        lambda _p, ev: (
            state.__setitem__("front_pid", 555)
            if Quartz.CGEventGetType(ev) == Quartz.kCGEventRightMouseDown
            else None
        ),
    )
    assert wx_in.post_routed_click(555, 160.0, 180.0, button="right") is True
    assert state["front_pid"] == 555
    assert wx_in.post_routed_click(555, 260.0, 260.0, button="left") is True
    assert state["front_pid"] == 999
    assert state["activations"] == [("activate", 999)]


def test_background_sidebar_scroll_open_and_rewind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    w, h = 920, 720
    bounds = Rect(0.0, 0.0, float(w), float(h))

    def make_sidebar_frame(step: int) -> tuple[WindowSnapshot, list[OCRTextBox]]:
        img = make_dark_wechat_window(
            w, h, nav_x=60, sidebar_x=300, header_y=52, composer_y=560
        )
        draw = ImageDraw.Draw(img)
        y_mark = 80 + step * 50
        draw.rectangle((72, y_mark, 106, y_mark + 34), fill=(70, 95, 130))
        if step == 0:
            r0 = Rect(116.0, 96.0, 110.0, 16.0)
            paint_text_box(img, r0, (235, 235, 240))
            box = OCRTextBox("Target Team...", r0, 0.99)
        else:
            r1 = Rect(116.0, 140.0, 130.0, 16.0)
            paint_text_box(img, r1, (235, 235, 240))
            box = OCRTextBox("Target Team Alpha", r1, 0.99)
        return WindowSnapshot(11, "Weixin", bounds, None, img), [box]

    scroll_pos = {"step": 0}
    scroll_deltas: list[int] = []
    clicked_points: list[tuple[float, float]] = []

    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: 555)
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 11, "title": "Weixin", "bounds": bounds},
    )
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: make_sidebar_frame(scroll_pos["step"])[0],
    )
    monkeypatch.setattr(
        wx_ax,
        "get_or_capture_main_window",
        lambda **_kw: (
            555,
            make_sidebar_frame(scroll_pos["step"])[0],
            wx_ax.detect_main_window_layout(make_sidebar_frame(0)[0].image_1x),
        ),
    )
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda *_a, **_kw: 1)

    def fake_post_scroll(_center: tuple[float, float], delta: int) -> None:
        scroll_deltas.append(delta)
        if delta < 0:
            scroll_pos["step"] = min(2, scroll_pos["step"] + 1)
        else:
            scroll_pos["step"] = 0

    monkeypatch.setattr(wx_ax, "post_scroll", fake_post_scroll)
    monkeypatch.setattr(
        wx_ax,
        "click_screen_point",
        lambda x, y: clicked_points.append((round(x, 1), round(y, 1))),
    )
    monkeypatch.setattr(lrc_mod, "_is_sidebar_bottom_visible", lambda *_a: False)
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap, _region=None: make_sidebar_frame(scroll_pos["step"])[1],
    )

    # Succeeds via background sidebar scroll + rewinds back to top (step == 0)
    res = wx_ax.open_chat_for_contact("Target Team Alpha")
    assert res == {"chat_name": "Target Team Alpha"}
    assert len(clicked_points) == 1
    assert scroll_pos["step"] == 0
    assert any(d < 0 for d in scroll_deltas) and any(d > 0 for d in scroll_deltas)

    # Direct lookup must consider its first frame, even when the caller saw
    # an older frame and any further wheel events would be stationary.
    scroll_pos["step"] = 1
    scroll_deltas.clear()
    clicked_points.clear()
    assert wx_ax._open_chat_via_background_sidebar_scroll(
        "Target Team Alpha", max_scrolls=15
    ) == {"chat_name": "Target Team Alpha"}
    assert len(clicked_points) == 1
    assert not scroll_deltas


def test_auxiliary_window_raise_skipped_and_scroll_transport_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)

    ax_calls: list[str] = []
    monkeypatch.setattr(
        fhist_mod,
        "_find_matching_ax_window",
        lambda *_a, **_kw: (ax_calls.append("find_ax") or object()),
    )
    monkeypatch.setattr(
        pm_mod,
        "AXUIElementCreateApplication",
        lambda _pid: (ax_calls.append("pm_ax") or object()),
    )

    fhist_mod._raise_window_by_id(
        555, {"window_id": 1, "title": "Weixin", "bounds": Rect(0, 0, 500, 500)}
    )
    assert (
        pm_mod._raise_wechat_window(
            555,
            {"window_id": 2, "title": "Moments", "bounds": Rect(0, 0, 400, 500)},
        )
        is True
    )
    assert ax_calls == []

    # Auto-calibrated scroll polarity invalidates when transport flips routed <-> hid
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: 555)
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", -1)
    monkeypatch.setattr(wx_ax, "_CALIBRATED_SIGN_TRANSPORT", (-1, "routed"))
    monkeypatch.setattr(wx_ax, "is_routed_backend_available", lambda: False)
    wx_ax._sync_scroll_calibration_transport()
    assert wx_ax._CACHED_UPWARD_SCROLL_SIGN is None


def test_hid_lease_overlapping_panel_and_post_lease_slps_reacquire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Regression test:
    1. When `allow_hid_input=True` (NSOpenPanel / NSSavePanel centered over WeChat),
       `click_screen_point` at overlapping WeChat bounds MUST dispatch via HID (`CGEventPost`),
       never punching through into WeChat via `_post_event_to_pid`.
    2. Exiting `require_foreground_session` after a focus switch MUST clear `last_slps_active`
       so the next background key/click on that window re-establishes SLPS `active=True`.
    """
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    windows = [
        {
            "window_id": 100,
            "layer": 0,
            "title": "Weixin",
            "bounds": Rect(100.0, 100.0, 900.0, 700.0),
        },
        {
            "window_id": 202,
            "layer": 101,
            "title": "WeixinSend To",
            "bounds": Rect(180.0, 160.0, 744.0, 560.0),
        },
    ]
    monkeypatch.setattr(wx_in, "list_all_wechat_cgwindows", lambda _pid, **_kw: list(windows))
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _pid, wid: next((w for w in windows if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(wx_in, "find_main_wechat_window", lambda _pid: windows[0])
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: 555)
    monkeypatch.setattr(wx_in, "_set_window_location", lambda *_a: None)

    routed_wids: list[int] = []
    slps_calls: list[tuple[int, int, bool]] = []
    hid_posts: list[int] = []

    monkeypatch.setattr(
        wx_in,
        "_post_event_to_pid",
        lambda _pid, ev: routed_wids.append(Quartz.CGEventGetIntegerValueField(ev, 51)),
    )
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda pid, wid, *, active: (slps_calls.append((pid, wid, active)) or 0),
    )

    # Keep wx_ax.CGEventPost is wx_ax._ORIG_CGEVENT_POST so _resolve_routed_wechat_pid stays live,
    # while intercepting actual HID calls only during the allow_hid_input block via spy wrapper.
    state = {"front_pid": 888}

    class _FakeApp:
        def __init__(self, pid: int, bid: str) -> None:
            self._pid = pid
            self._bid = bid

        def processIdentifier(self) -> int:
            return self._pid

        def bundleIdentifier(self) -> str:
            return self._bid

        def isActive(self) -> bool:
            return state["front_pid"] == self._pid

        def isTerminated(self) -> bool:
            return False

        def activateWithOptions_(self, _o: int) -> bool:
            state["front_pid"] = self._pid
            return True

    user_app = _FakeApp(888, "com.apple.finder")
    wx_app = _FakeApp(555, wx_ax.WECHAT_BUNDLE_ID)
    fake_appkit = SimpleNamespace(
        NSWorkspace=SimpleNamespace(
            sharedWorkspace=lambda: SimpleNamespace(
                frontmostApplication=lambda: wx_app if state["front_pid"] == 555 else user_app
            )
        ),
        NSRunningApplication=SimpleNamespace(
            runningApplicationsWithBundleIdentifier_=lambda _b: [wx_app],
            runningApplicationWithProcessIdentifier_=lambda p: wx_app if p == 555 else user_app,
        ),
        NSApplicationActivateIgnoringOtherApps=wx_in.AppKit.NSApplicationActivateIgnoringOtherApps,
    )
    monkeypatch.setattr(wx_in, "AppKit", fake_appkit)
    monkeypatch.setattr(wx_ax, "AppKit", fake_appkit)

    # Background click on wid=100 (outside wid=202) primes SLPS active=True
    wx_ax.click_screen_point(120.0, 120.0)
    assert slps_calls == [(555, 100, True)]

    # Enter allow_hid_input=True foreground lease: _resolve_routed_wechat_pid() must return None!
    with wx_in.require_foreground_session(555, reason="macos_open_panel", allow_hid_input=True):
        assert wx_ax._resolve_routed_wechat_pid() is None
        monkeypatch.setattr(
            wx_ax,
            "CGEventPost",
            lambda tap, _ev: hid_posts.append(int(tap)),
        )
        routed_wids.clear()
        wx_ax.click_screen_point(450.0, 350.0)
        assert routed_wids == []
        assert len(hid_posts) == 2

    # Restore _ORIG_CGEVENT_POST and verify post-lease key on wid=100 re-acquires SLPS active=True!
    monkeypatch.setattr(wx_ax, "CGEventPost", wx_ax._ORIG_CGEVENT_POST)
    slps_calls.clear()
    wx_ax.press_escape()
    assert slps_calls == [(555, 100, True)]

    # Layer-101 SessionPickerWindow (wid=202) pinned via target_window_context updates SLPS & keyboard target
    slps_calls.clear()
    with wx_in.target_window_context(555, 202):
        wx_ax.click_screen_point(300.0, 260.0)
        assert wx_in.resolve_keyboard_window_id(555) == 202
    assert (555, 202, True) in slps_calls


def test_collapsed_sidebar_moments_and_occluded_aux_window_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Regression test:
    1. Collapsed narrow sidebar (`sb_w < 110pt`) in `_open_moments_timeline` must NOT call
       `_trigger_window_moments_menu()` during background execution.
    2. `focus_and_type_search` must anchor `Cmd+F` to `main_wid` even when `last_keyboard_wid`
       points to a still-open auxiliary `SearchMsgWindow`.
    3. `add_contact_by_wechat_id_utils._close_window_if_open` must route `Cmd+W` to the
       auxiliary dialog `wid` even when occluded behind `Weixin` main window.
    """
    import wechat_mcp.add_contact_by_wechat_id_utils as add_mod

    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(pm_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(add_mod.time, "sleep", lambda _s: None)

    narrow_bounds = Rect(0.0, 0.0, 500.0, 444.0)
    narrow_img = make_dark_wechat_window(
        500, 444, nav_x=60, sidebar_x=136, header_y=52, composer_y=340
    )
    narrow_win = {"window_id": 100, "layer": 0, "title": "Weixin", "bounds": narrow_bounds}
    aux_search_win = {
        "window_id": 250,
        "layer": 0,
        "title": "Search Chat History",
        "bounds": Rect(20.0, 20.0, 600.0, 500.0),
    }
    aux_add_win = {
        "window_id": 305,
        "layer": 0,
        "title": "Add Contacts",
        "bounds": Rect(40.0, 40.0, 360.0, 400.0),
    }
    # Main window (100) sits IN FRONT OF aux_add_win (305) in Z-order!
    live_wins = [narrow_win, aux_search_win, aux_add_win]

    monkeypatch.setattr(wx_in, "list_all_wechat_cgwindows", lambda _pid, **_kw: list(live_wins))
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _pid, wid: next((w for w in live_wins if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(wx_in, "find_main_wechat_window", lambda _pid: narrow_win)
    monkeypatch.setattr(wx_in, "_set_window_location", lambda *_a: None)

    slps_targets: list[int] = []
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda _pid, wid, *, active: (slps_targets.append(wid) if active else None) or 0,
    )
    monkeypatch.setattr(wx_in, "_post_event_to_pid", lambda *_a: None)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: 555)

    # 1. Collapsed sidebar Moments timeline in strict background mode: zero menu-bar foreground lease!
    monkeypatch.setattr(pm_mod, "list_wechat_windows", lambda _pid: [narrow_win])
    monkeypatch.setattr(pm_mod, "find_main_wechat_window", lambda _pid: narrow_win)
    monkeypatch.setattr(
        pm_mod,
        "capture_window",
        lambda _w: WindowSnapshot(100, "Weixin", narrow_bounds, None, narrow_img),
    )
    monkeypatch.setattr(pm_mod, "ocr_region", lambda *_a, **_kw: [])
    tl_win, _, is_st, _ = pm_mod._open_moments_timeline(555)
    assert tl_win["window_id"] == 100
    assert is_st is False

    # 2. focus_and_type_search sends Cmd+F to main_wid (100) even if last_keyboard_wid == 250
    wx_in._INPUT_STATE.last_keyboard_wid = 250
    wx_in._INPUT_STATE.last_slps_active = (555, 250)
    slps_targets.clear()
    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 555)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _pid: narrow_win)
    monkeypatch.setattr(
        wx_ax,
        "find_search_popup_window",
        lambda *_a, **_kw: {"window_id": 401, "layer": 3, "bounds": Rect(60, 60, 320, 220)},
    )
    monkeypatch.setattr(wx_ax, "_is_empty_search_popup", lambda _p: False)
    wx_ax.focus_and_type_search("Alice")
    assert 100 in slps_targets

    # 3. _close_window_if_open sends Cmd+W to occluded Add Contacts (305), never main_wid (100)
    slps_targets.clear()
    add_open = {"open": True}
    monkeypatch.setattr(
        add_mod,
        "_find_window_by_titles",
        lambda _pid, _t: aux_add_win if add_open["open"] else None,
    )
    orig_send_key = add_mod.send_key_with_modifiers

    def close_on_cmd_w(kc: int, fl: int) -> None:
        orig_send_key(kc, fl)
        add_open["open"] = False

    monkeypatch.setattr(add_mod, "send_key_with_modifiers", close_on_cmd_w)
    add_mod._close_window_if_open(555, ("Add Contacts",))
    assert slps_targets == [305]

    # 4. dismiss_search_popup_if_open routes Escape to main_wid (100), not stale aux wid (250)
    wx_in._INPUT_STATE.last_keyboard_wid = 250
    wx_in._INPUT_STATE.last_slps_active = (555, 250)
    slps_targets.clear()
    popup_state = {"open": True}
    monkeypatch.setattr(
        wx_ax,
        "find_search_popup_window",
        lambda *_a, **_kw: (
            {"window_id": 401, "layer": 3, "bounds": Rect(60, 60, 320, 220)}
            if popup_state["open"]
            else None
        ),
    )
    orig_esc = wx_ax.press_escape

    def close_popup_on_esc() -> None:
        orig_esc()
        popup_state["open"] = False

    monkeypatch.setattr(wx_ax, "press_escape", close_popup_on_esc)
    wx_ax.dismiss_search_popup_if_open()
    assert slps_targets == [100]

    # 5. _restore_chats_tab_if_switched after _open_media_composer failure routes Cmd+1
    #    to main_wid (100) OUTSIDE allow_hid_input=True (never global HID or standalone_wid)
    slps_targets.clear()
    hid_leak: list[int] = []
    monkeypatch.setattr(
        wx_ax, "CGEventPost", lambda tap, _ev: hid_leak.append(int(tap))
    )
    monkeypatch.setattr(wx_ax, "_ORIG_CGEVENT_POST", wx_ax.CGEventPost)
    standalone_win = {
        "window_id": 200,
        "layer": 0,
        "title": "Moments",
        "bounds": Rect(10.0, 10.0, 500.0, 444.0),
    }
    live_wins.append(standalone_win)
    monkeypatch.setattr(pm_mod, "_close_open_panel_if_present", lambda: None)
    monkeypatch.setattr(pm_mod, "_dismiss_save_draft_dialog_if_present", lambda _p: False)
    monkeypatch.setattr(
        pm_mod, "_find_open_composer_and_timeline", lambda _p: (None, standalone_win)
    )
    monkeypatch.setattr(pm_mod, "_stage_media_files", lambda _m: "/tmp/fake_stage")
    monkeypatch.setattr(
        pm_mod,
        "_open_moments_timeline",
        lambda _p, standalone=None: (
            standalone_win,
            WindowSnapshot(200, "Moments", standalone_win["bounds"], None, narrow_img),
            True,
            True,
        ),
    )
    monkeypatch.setattr(pm_mod, "list_wechat_windows", lambda _p: list(live_wins))
    monkeypatch.setattr(pm_mod, "_wait_for_open_panel", lambda **_kw: object())
    monkeypatch.setattr(
        pm_mod,
        "_select_staged_files_in_open_panel",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("panelboom")),
    )
    with pytest.raises(RuntimeError, match="panelboom"):
        pm_mod._open_media_composer(555, [])
    assert hid_leak == []
    assert slps_targets[-1] == 100


def test_open_chat_first_screen_sidebar_turn_cache_and_fresh_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """
    Regression test: `open_chat_for_contact` first-screen sidebar hit must pin
    `target_window_context(pid, main_wid)` both inside `wechat_turn_cache()` (where
    `_TURN_CACHE.entry` is `_MainWindowCacheEntry`) and on a fresh `threading.Thread`
    where `_TURN_CACHE` has no initialized attributes.
    """
    import threading

    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    bounds = Rect(0.0, 0.0, 920.0, 720.0)
    img = make_dark_wechat_window(
        920, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=560
    )
    row_rect = Rect(116.0, 96.0, 130.0, 16.0)
    paint_text_box(img, row_rect, (235, 235, 240))
    row_box = OCRTextBox("File Transfer", row_rect, 0.99)

    # Overlapping auxiliary window (wid=999) sits in front of main window (wid=11)!
    wins = [
        {"window_id": 999, "layer": 0, "title": "Chat History", "bounds": bounds},
        {"window_id": 11, "layer": 0, "title": "Weixin", "bounds": bounds},
    ]
    monkeypatch.setattr(wx_in, "list_all_wechat_cgwindows", lambda _p, **_kw: list(wins))
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _p, wid: next((w for w in wins if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(wx_in, "_set_window_location", lambda *_a: None)
    slps_count = {"n": 0}
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda *_a, **_kw: (slps_count.__setitem__("n", slps_count["n"] + 1) or 0),
    )

    clicked_wids: list[int] = []
    monkeypatch.setattr(
        wx_in,
        "_post_event_to_pid",
        lambda _p, ev: clicked_wids.append(Quartz.CGEventGetIntegerValueField(ev, 51)),
    )

    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 555)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: 555)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _p: wins[1])
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: WindowSnapshot(11, "Weixin", bounds, None, img),
    )
    monkeypatch.setattr(wx_ax, "ocr_region", lambda *_a, **_kw: [row_box])

    # Case A: inside wechat_turn_cache() (_MainWindowCacheEntry dataclass) -> zero SLPS on sidebar click!
    with wx_ax.wechat_turn_cache():
        res_a = wx_ax.open_chat_for_contact("File Transfer")
    assert res_a == {"chat_name": "File Transfer"}
    assert set(clicked_wids) == {11}
    assert slps_count["n"] == 0

    # Case B: fresh thread without wechat_turn_cache()
    clicked_wids.clear()
    thread_out: dict[str, Any] = {}

    def _worker() -> None:
        thread_out["res"] = wx_ax.open_chat_for_contact("File Transfer")

    t = threading.Thread(target=_worker)
    t.start()
    t.join(timeout=5.0)
    assert thread_out.get("res") == {"chat_name": "File Transfer"}
    assert set(clicked_wids) == {11}




def test_covered_sidebar_rechecks_header_after_raise_without_replaying_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext

    img = make_dark_wechat_window(900, 700, header_y=52, composer_y=540)
    bounds = Rect(0, 0, 900, 700)
    snap = WindowSnapshot(11, "Weixin", bounds, None, img)
    layout = wx_ax.detect_main_window_layout(img)
    rect = Rect(116, 96, 80, 16)
    paint_text_box(img, rect, (235, 235, 240))
    events = []
    ocr_calls = {"n": 0}
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_: 123)
    monkeypatch.setattr(wx_ax, "_resolve_routed_wechat_pid", lambda: 123)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _: True)
    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 123)
    monkeypatch.setattr(wx_ax, "capture_window", lambda _: snap)
    monkeypatch.setattr(wx_ax, "detect_main_window_layout", lambda _: layout)
    monkeypatch.setattr(
        wx_ax, "find_main_wechat_window", lambda _: {"window_id": 11, "bounds": bounds}
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_: (ocr_calls.__setitem__("n", ocr_calls["n"] + 1) or [OCRTextBox("Target", rect, 1.0)]),
    )
    monkeypatch.setattr(
        wx_ax, "extract_chat_title_count_and_edges_from_header",
        lambda *_: ("Target" if "raise" in events else "Previous", None, None, wx_ax.EmojiEdgeFlags()),
    )
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda *_: events.append("click"))
    monkeypatch.setattr(wx_ax, "require_foreground_session", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(wx_ax, "_raise_main_for_search", lambda *_: events.append("raise"))
    monkeypatch.setattr(wx_ax, "focus_and_type_search", lambda _: pytest.fail("unneeded Cmd+F"))
    with wx_ax.wechat_turn_cache():
        assert wx_ax.open_chat_for_contact("Target") == {"chat_name": "Target"}
    # 1 passive click + 1 zero-OCR SLPS retry click before raise, then 0 clicks after raise and 0 Cmd+F
    assert events == ["click", "click", "raise"]
    assert ocr_calls["n"] == 1


def test_sidebar_post_escape_slps_retry_relocation_overlay_and_header_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    bounds = Rect(0.0, 0.0, 920.0, 720.0)
    win_meta = {"window_id": 11, "layer": 0, "title": "Weixin", "bounds": bounds}
    img_base = make_dark_wechat_window(
        920, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=560
    )
    row_rect_0 = Rect(116.0, 96.0, 120.0, 16.0)
    paint_text_box(img_base, row_rect_0, (235, 235, 240))

    monkeypatch.setattr(wx_in, "list_all_wechat_cgwindows", lambda _p, **_kw: [win_meta])
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _p, wid: win_meta if wid == 11 else None,
    )
    monkeypatch.setattr(wx_in, "find_main_wechat_window", lambda _p: win_meta)
    monkeypatch.setattr(wx_in, "_set_window_location", lambda *_a: None)
    monkeypatch.setattr(wx_in, "_post_event_to_pid", lambda *_a: None)

    slps_activations: list[tuple[int, int]] = []
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda pid, wid, *, active: (
            slps_activations.append((pid, wid)) if active else None
        )
        or 0,
    )

    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 555)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: 555)
    monkeypatch.setattr(wx_ax, "_resolve_routed_wechat_pid", lambda: 555)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _pid: True)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _p: win_meta)

    # 1. dismiss_search_popup_if_open clears cached last_slps_active after Escape
    popup_open = {"open": True}
    monkeypatch.setattr(
        wx_ax,
        "find_search_popup_window",
        lambda *_a, **_kw: (
            {"window_id": 88, "layer": 3, "bounds": Rect(60.0, 52.0, 360.0, 320.0)}
            if popup_open["open"]
            else None
        ),
    )
    orig_escape = wx_ax.press_escape

    def fake_escape() -> None:
        orig_escape()
        popup_open["open"] = False

    monkeypatch.setattr(wx_ax, "press_escape", fake_escape)
    with wx_ax.wechat_turn_cache():
        wx_ax.dismiss_search_popup_if_open()
        assert getattr(wx_in._INPUT_STATE, "last_slps_active", None) is None

        # Even if last_slps_active was cached as (555, 11), swallowed passive click
        # triggers invalidate_slps_focus() + 1 background SLPS retry with 0 foreground lease!
        wx_in._INPUT_STATE.last_slps_active = (555, 11)
        slps_activations.clear()
        clicks: list[tuple[float, float]] = []
        orig_click = wx_ax.click_screen_point

        def record_click(cx: float, cy: float) -> None:
            clicks.append((round(cx, 1), round(cy, 1)))
            orig_click(cx, cy)

        monkeypatch.setattr(wx_ax, "click_screen_point", record_click)
        monkeypatch.setattr(
            wx_ax,
            "capture_window",
            lambda _w: WindowSnapshot(11, "Weixin", bounds, None, img_base),
        )
        monkeypatch.setattr(
            wx_ax,
            "ocr_region",
            lambda *_a, **_kw: [OCRTextBox("Target", row_rect_0, 0.99)],
        )
        monkeypatch.setattr(
            wx_ax,
            "extract_chat_title_count_and_edges_from_header",
            lambda *_a: (
                ("Target", None, "Target", wx_ax.EmojiEdgeFlags())
                if len(clicks) >= 2
                else ("", None, "", wx_ax.EmojiEdgeFlags())
            ),
        )
        monkeypatch.setattr(
            wx_ax,
            "require_foreground_session",
            lambda *_a, **_kw: pytest.fail("must not borrow foreground focus"),
        )
        res = wx_ax.open_chat_for_contact("Target")
        assert res == {"chat_name": "Target"}
        assert len(clicks) == 2
        assert slps_activations == [(555, 11)]

    # 2. Sidebar shifted by incoming message -> retry re-OCRs and clicks NEW coordinates
    img_shifted = make_dark_wechat_window(
        920, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=560
    )
    new_top_rect = Rect(116.0, 96.0, 120.0, 16.0)
    shifted_target_rect = Rect(116.0, 164.0, 120.0, 16.0)
    paint_text_box(img_shifted, new_top_rect, (120, 220, 140))
    paint_text_box(img_shifted, Rect(74.0, 152.0, 34.0, 34.0), (90, 150, 230))
    paint_text_box(img_shifted, shifted_target_rect, (235, 235, 240))

    clicks.clear()
    phase = {"after_first_click": False}
    monkeypatch.setattr(
        wx_ax,
        "click_screen_point",
        lambda cx, cy: (
            clicks.append((round(cx, 1), round(cy, 1))),
            phase.__setitem__("after_first_click", True),
        )[-1],
    )
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: WindowSnapshot(
            11,
            "Weixin",
            bounds,
            None,
            img_shifted if phase["after_first_click"] else img_base,
        ),
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_a, **_kw: (
            [
                OCRTextBox("Incoming", new_top_rect, 0.99),
                OCRTextBox("Target", shifted_target_rect, 0.99),
            ]
            if phase["after_first_click"]
            else [OCRTextBox("Target", row_rect_0, 0.99)]
        ),
    )
    monkeypatch.setattr(
        wx_ax,
        "extract_chat_title_count_and_edges_from_header",
        lambda *_a: (
            ("Target", None, "Target", wx_ax.EmojiEdgeFlags())
            if len(clicks) >= 2
            else ("Previous", None, "Previous", wx_ax.EmojiEdgeFlags())
        ),
    )
    with wx_ax.wechat_turn_cache():
        assert wx_ax.open_chat_for_contact("Target") == {"chat_name": "Target"}
    assert len(clicks) == 2
    assert clicks[0][1] == round(row_rect_0.center[1], 1)
    assert clicks[1][1] == round(shifted_target_rect.center[1], 1)

    # 3. WeChat layer > 0 overlay covering retry point aborts retry click
    clicks.clear()
    phase["after_first_click"] = False
    monkeypatch.setattr(
        wx_ax._wx_vis,
        "list_wechat_overlay_windows",
        lambda *_a, **_kw: [{"window_id": 701, "layer": 3, "bounds": Rect(60.0, 60.0, 260.0, 200.0)}],
    )
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: WindowSnapshot(11, "Weixin", bounds, None, img_base),
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_a, **_kw: [OCRTextBox("Target", row_rect_0, 0.99)],
    )
    el = wx_ax.ScreenTarget(
        row_rect_0.center[0], row_rect_0.center[1], row_rect_0, text="Target"
    )
    assert (
        wx_ax._click_and_verify_sidebar_target(
            el, "Target", (555, 11), pre_snapshot=WindowSnapshot(11, "Weixin", bounds, None, img_base)
        )
        is None
    )
    assert len(clicks) == 1  # retry aborted due to layer>0 overlay

    # 4. Composer-less view (chat_header=None, e.g. Service Notifications) & pure-emoji changed-pane check
    monkeypatch.setattr(wx_ax._wx_vis, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    img_no_comp = make_dark_wechat_window(
        920, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=None
    )
    lay_no_comp = wx_ax.detect_main_window_layout(img_no_comp)
    assert lay_no_comp.chat_header is None
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: WindowSnapshot(11, "Weixin", bounds, None, img_no_comp),
    )
    monkeypatch.setattr(
        wx_ax,
        "extract_chat_title_count_and_edges_from_header",
        lambda *_a: ("Service Notifications", None, "Service Notifications", wx_ax.EmojiEdgeFlags()),
    )
    sn_el = wx_ax.ScreenTarget(160.0, 104.0, row_rect_0, text="Service Notifications")
    assert wx_ax._click_and_verify_sidebar_target(
        sn_el, "Service Notifications", (555, 11)
    ) == {"chat_name": "Service Notifications"}

    # Pure-emoji empty header: frozen pane -> rejected (None); changed pane -> accepted
    img_pane_a = make_dark_wechat_window(
        920, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=560
    )
    img_pane_b = img_pane_a.copy()
    paint_text_box(img_pane_b, Rect(360.0, 180.0, 260.0, 90.0), (65, 185, 95))
    monkeypatch.setattr(
        wx_ax,
        "extract_chat_title_count_and_edges_from_header",
        lambda *_a: (None, None, None, wx_ax.EmojiEdgeFlags()),
    )
    emoji_el = wx_ax.ScreenTarget(160.0, 104.0, row_rect_0, text="🎉")
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: WindowSnapshot(11, "Weixin", bounds, None, img_pane_a),
    )
    monkeypatch.setattr(wx_ax, "ocr_region", lambda *_a, **_kw: [])
    assert (
        wx_ax._click_and_verify_sidebar_target(
            emoji_el,
            "🎉",
            (555, 11),
            pre_snapshot=WindowSnapshot(11, "Weixin", bounds, None, img_pane_a),
        )
        is None
    )
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: WindowSnapshot(11, "Weixin", bounds, None, img_pane_b),
    )
    assert wx_ax._click_and_verify_sidebar_target(
        emoji_el,
        "🎉",
        (555, 11),
        pre_snapshot=WindowSnapshot(11, "Weixin", bounds, None, img_pane_a),
    ) == {"chat_name": "🎉"}

    # Non-emoji target ("Alice") MUST NOT pass empty-header fallback even if chat_pane changed (e.g. misclicked "🎉")!
    alice_el = wx_ax.ScreenTarget(160.0, 104.0, row_rect_0, text="Alice")
    assert (
        wx_ax._click_and_verify_sidebar_target(
            alice_el,
            "Alice",
            (555, 11),
            pre_snapshot=WindowSnapshot(11, "Weixin", bounds, None, img_pane_a),
        )
        is None
    )

    # Scoped invalidate_slps_focus(pid, wid) preserves different active window for active=False deactivation
    slps_events: list[tuple[int, int, bool]] = []
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda pid, wid, *, active: slps_events.append((pid, wid, active)) or 0,
    )
    wx_in._INPUT_STATE.last_slps_active = (555, 99)
    wx_in.invalidate_slps_focus(555, 11)
    assert wx_in._INPUT_STATE.last_slps_active == (555, 99)
    wx_in.ensure_slps_key_window(555, 11)
    assert slps_events == [(555, 99, False), (555, 11, True)]


def test_issue62_63_live_active_split_brain_wid_resolution_and_3tier_escalation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_in.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_in, "is_routed_backend_available", lambda: True)
    monkeypatch.setattr(wx_in, "is_live_wechat_pid", lambda pid: pid == 888)
    monkeypatch.setattr(wx_in, "_wait_for_user_typing_pause", lambda *_a, **_kw: None)

    state: dict[str, Any] = {
        "slps_front": 888,  # split-brain: SLPS reports WeChat, but AXFrontmost is still False!
        "ax_frontmost": False,
        "hidden": True,
        "events": [],
        "set_front_calls": [],
    }

    class _FakeAS:
        @staticmethod
        def AXUIElementCreateApplication(pid: int) -> tuple[str, int]:
            return ("ax_app", pid)

        @staticmethod
        def AXUIElementSetMessagingTimeout(_el: Any, _t: float) -> int:
            return 0

        @staticmethod
        def AXUIElementCopyAttributeValue(
            el: Any, attr: str, _out: Any
        ) -> tuple[int, Any]:
            if attr == "AXFrontmost":
                if el == ("ax_app", 888):
                    return (0, state["ax_frontmost"])
                return (0, state["slps_front"] == el[1])
            if attr == "AXWindows":
                return (0, [("ax_win", 4242)])
            return (-1, None)

        @staticmethod
        def AXUIElementSetAttributeValue(el: Any, attr: str, val: Any) -> int:
            state["events"].append(("ax_set", el, attr, val))
            return 0

        @staticmethod
        def AXUIElementPerformAction(el: Any, action: str) -> int:
            state["events"].append(("ax_act", el, action))
            return 0

    class _FakeOpenCfg:
        def __init__(self) -> None:
            self.activates = False

        @classmethod
        def configuration(cls) -> "_FakeOpenCfg":
            return cls()

        def setActivates_(self, v: bool) -> None:
            self.activates = bool(v)

        def setAddsToRecentItems_(self, _v: bool) -> None:
            pass

    class _FakeAppObj:
        def __init__(self, pid: int) -> None:
            self._pid = pid

        def processIdentifier(self) -> int:
            return self._pid

        def isActive(self) -> bool:
            # Simulates stale False in non-NSRunLoop MCP process even after activation!
            return False

        def isHidden(self) -> bool:
            return bool(state["hidden"]) if self._pid == 888 else False

        def unhide(self) -> None:
            state["hidden"] = False
            state["events"].append(("unhide", self._pid))

        def bundleURL(self) -> str:
            return "file:///Applications/WeChat.app"

        def isTerminated(self) -> bool:
            return False

        def activateWithOptions_(self, _opts: int) -> bool:
            state["events"].append(("activate", self._pid))
            if self._pid != 888:
                state["slps_front"] = self._pid
            return True

    class _FakeWS:
        def frontmostApplication(self) -> _FakeAppObj:
            return _FakeAppObj(state["slps_front"])

        def openApplicationAtURL_configuration_completionHandler_(
            self, url: str, cfg: _FakeOpenCfg, handler: Any
        ) -> None:
            state["events"].append(("ws_open", url, cfg.activates))
            if cfg.activates:
                state["ax_frontmost"] = True
                state["slps_front"] = 888
            if callable(handler):
                handler(None, None)

    class _FakeAppKit:
        NSApplicationActivateIgnoringOtherApps = 2
        NSWorkspaceOpenConfiguration = _FakeOpenCfg

        class NSWorkspace:
            @staticmethod
            def sharedWorkspace() -> _FakeWS:
                return _FakeWS()

        class NSRunningApplication:
            @staticmethod
            def runningApplicationWithProcessIdentifier_(pid: int) -> _FakeAppObj:
                return _FakeAppObj(int(pid))

    fake_clock = [100.0]

    def _fake_monotonic() -> float:
        fake_clock[0] += 0.15
        return fake_clock[0]

    monkeypatch.setattr(wx_in.time, "monotonic", _fake_monotonic)
    monkeypatch.setattr(wx_in, "_AS_MOD", _FakeAS)
    monkeypatch.setattr(wx_in, "AppKit", _FakeAppKit)
    monkeypatch.setattr(wx_in, "_use_live_slps_frontmost", lambda: True)
    monkeypatch.setattr(
        wx_in._NativeBindings,
        "get_frontmost_pid",
        classmethod(lambda _cls: state["slps_front"]),
    )
    monkeypatch.setattr(
        wx_in._NativeBindings,
        "set_front_process",
        classmethod(
            lambda _cls, pid, window_id=0: (
                state["set_front_calls"].append((int(pid), int(window_id))),
                state.__setitem__("slps_front", int(pid)),
                True,
            )[-1]
        ),
    )
    monkeypatch.setattr(
        wx_in._NativeBindings,
        "get_ax_window_id",
        classmethod(lambda _cls, el: int(el[1]) if isinstance(el, tuple) else 0),
    )
    monkeypatch.setattr(
        wx_in,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 4242, "bounds": Rect(100, 80, 900, 700)},
    )

    # 1. Cold-start `_resolve_activation_wid` falls back to live `find_main_wechat_window` (`4242`),
    #    while `extra["window_id"]` overrides it:
    wx_in._INPUT_STATE.pinned_target = None
    wx_in._INPUT_STATE.last_keyboard_wid = 0
    assert wx_in._resolve_activation_wid(888) == 4242
    assert wx_in._resolve_activation_wid(888, {"window_id": 9191}) == 9191

    # 2. Split-brain (`slps_front == 888` from menu borrow, `ax_frontmost == False`, `menu_prev == 111`):
    #    `_is_pid_active` returns False, `require_foreground_session` escalates Tier 1 -> Tier 2 -> Tier 3
    #    using `wid=4242`, confirms `AXFrontmost == True` despite stale `isActive() == False`,
    #    and restores `origin_pid == 111` on exit!
    wx_in._INPUT_STATE.stolen_by_menu_prev_pid = 111
    wx_in._INPUT_STATE.stolen_by_menu_wx_pid = 888
    assert wx_in._is_pid_active(888, _FakeAppObj(888), _FakeWS()) is False

    with wx_in.require_foreground_session(888, reason="test_split_brain_escalation"):
        assert state["ax_frontmost"] is True
        assert wx_in._is_pid_active(888, _FakeAppObj(888), _FakeWS()) is True
        assert (888, 4242) in state["set_front_calls"]
        assert ("unhide", 888) in state["events"]
        assert ("ax_set", ("ax_app", 888), "AXFrontmost", True) in state["events"]
        assert ("ax_set", ("ax_win", 4242), "AXMain", True) in state["events"]
        assert ("ax_act", ("ax_win", 4242), "AXRaise") in state["events"]
        assert ("ws_open", "file:///Applications/WeChat.app", True) in state["events"]

    # Previous user frontmost app `111` restored on exit!
    assert state["slps_front"] == 111
    assert state["set_front_calls"][-1] == (111, 0)

    # 3. `is_macos_screen_locked()` fast-returns `False` in `ensure_foreground_active`:
    sess_dict: dict[str, Any] = {"CGSSessionScreenIsLocked": True}
    monkeypatch.setattr(
        wx_in.Quartz, "CGSessionCopyCurrentDictionary", lambda: sess_dict, raising=False
    )
    assert wx_in.is_macos_screen_locked() is True
    state["events"].clear()
    assert wx_in.ensure_foreground_active(888, _FakeAppObj(888), _FakeWS()) is False
    assert state["events"] == []  # Zero futile Tier 1/2/3 calls while screen is locked!

    sess_dict.clear()
    sess_dict["kCGSSessionOnConsoleKey"] = True
    assert wx_in.is_macos_screen_locked() is False


