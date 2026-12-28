from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import os
import struct
import threading
import time
from typing import Any, Iterator, Literal

import AppKit
import objc
import Quartz

try:
    import ApplicationServices as _AS_MOD
except Exception:  # noqa: BLE001
    _AS_MOD = None  # type: ignore[assignment]

from .logging_config import logger

_ORIG_APPKIT = AppKit
from .wechat_errors import WeChatOperationError
from .wechat_vision import (
    Rect,
    find_main_wechat_window,
    find_wechat_window_by_id,
    list_all_wechat_cgwindows,
)

WECHAT_BUNDLE_ID = "com.tencent.xinWeChat"

ClickIntent = Literal["plain", "focus", "menu_open"]

_KEY_RETURN = 36
_KEY_DELETE = 51
_KEY_A = 0
_KEY_LEFT = 123
_KEY_RIGHT = 124
_KEY_DOWN = 125
_KEY_UP = 126

_MODIFIER_KEYCODES: tuple[tuple[int, int], ...] = (
    (Quartz.kCGEventFlagMaskCommand, 0x37),
    (Quartz.kCGEventFlagMaskShift, 0x38),
    (Quartz.kCGEventFlagMaskAlternate, 0x3A),
    (Quartz.kCGEventFlagMaskControl, 0x3B),
)

_FORCE_ROUTED_FOR_TESTS = False
_INPUT_STATE = threading.local()
_EVENT_GROUP_LOCK = threading.Lock()
_EVENT_GROUP_SEQ = 1000


@dataclass(frozen=True)
class WindowRouteTarget:
    """Resolved background event target in both global screen and window-local coordinates."""

    pid: int
    window_id: int
    layer: int
    bounds: Rect
    screen_x: float
    screen_y: float
    local_x: float
    local_y: float


class _NativeBindings:
    """Lazy `ctypes` bindings for macOS CoreGraphics/SkyLight per-window background routing."""

    _loaded = False
    _available = False
    _set_window_location: Any = None
    _get_process_for_pid: Any = None
    _get_process_pid: Any = None
    _slps_post_record: Any = None
    _slps_get_front_process: Any = None
    _slps_set_front_process: Any = None
    _ax_get_window: Any = None

    @classmethod
    def ensure_loaded(cls) -> bool:
        if cls._loaded:
            return cls._available
        cls._loaded = True
        try:
            cg_lib = ctypes.CDLL(
                "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
            )
            sl_lib = ctypes.CDLL(
                "/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight"
            )
            as_lib = ctypes.CDLL(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
            )

            set_win_loc = cg_lib.CGEventSetWindowLocation
            set_win_loc.argtypes = [ctypes.c_void_p, ctypes.c_double, ctypes.c_double]
            set_win_loc.restype = None

            get_psn = as_lib.GetProcessForPID
            get_psn.argtypes = [ctypes.c_int32, ctypes.POINTER(ctypes.c_uint32)]
            get_psn.restype = ctypes.c_int32

            slps_post = sl_lib.SLPSPostEventRecordTo
            slps_post.argtypes = [
                ctypes.POINTER(ctypes.c_uint32),
                ctypes.POINTER(ctypes.c_uint8),
            ]
            slps_post.restype = ctypes.c_int32

            cls._set_window_location = set_win_loc
            cls._get_process_for_pid = get_psn
            cls._slps_post_record = slps_post
            try:
                get_pid = as_lib.GetProcessPID
                get_pid.argtypes = [
                    ctypes.POINTER(ctypes.c_uint32),
                    ctypes.POINTER(ctypes.c_int32),
                ]
                get_pid.restype = ctypes.c_int32

                slps_get_front = sl_lib._SLPSGetFrontProcess
                slps_get_front.argtypes = [ctypes.POINTER(ctypes.c_uint32)]
                slps_get_front.restype = ctypes.c_int32

                slps_set_front = sl_lib._SLPSSetFrontProcessWithOptions
                slps_set_front.argtypes = [
                    ctypes.POINTER(ctypes.c_uint32),
                    ctypes.c_uint32,
                    ctypes.c_uint32,
                ]
                slps_set_front.restype = ctypes.c_int32

                cls._get_process_pid = get_pid
                cls._slps_get_front_process = slps_get_front
                cls._slps_set_front_process = slps_set_front
            except Exception:  # noqa: BLE001
                cls._get_process_pid = None
                cls._slps_get_front_process = None
                cls._slps_set_front_process = None
            try:
                ax_get_win = as_lib._AXUIElementGetWindow
                ax_get_win.argtypes = [
                    ctypes.c_void_p,
                    ctypes.POINTER(ctypes.c_uint32),
                ]
                ax_get_win.restype = ctypes.c_int32
                cls._ax_get_window = ax_get_win
            except Exception:  # noqa: BLE001
                cls._ax_get_window = None
            cls._available = True
        except Exception as exc:  # noqa: BLE001
            cls._available = False
            logger.warning(
                "CoreGraphics/SkyLight background routing symbols unavailable (%s); falling back to HID events",
                exc,
            )
        return cls._available

    @classmethod
    def set_window_location(cls, event: Any, local_x: float, local_y: float) -> None:
        if not cls.ensure_loaded():
            raise RuntimeError("CGEventSetWindowLocation is unavailable")
        cls._set_window_location(objc.pyobjc_id(event), float(local_x), float(local_y))

    @classmethod
    def post_slps_window_focus(cls, pid: int, window_id: int, *, active: bool) -> int:
        if not cls.ensure_loaded():
            return -1
        psn = (ctypes.c_uint32 * 2)(0, 0)
        rc = int(cls._get_process_for_pid(int(pid), psn))
        if rc != 0:
            return rc
        raw = bytearray(0xF8)
        raw[0x04] = 0xF8
        raw[0x08] = 0x0D
        raw[0x8A] = 0x01 if active else 0x02
        struct.pack_into("<I", raw, 0x3C, int(window_id) & 0xFFFFFFFF)
        rec = (ctypes.c_uint8 * 0xF8).from_buffer(raw)
        return int(cls._slps_post_record(psn, rec))

    @classmethod
    def get_frontmost_pid(cls) -> int | None:
        if (
            not cls.ensure_loaded()
            or cls._slps_get_front_process is None
            or cls._get_process_pid is None
        ):
            return None
        psn = (ctypes.c_uint32 * 2)(0, 0)
        if int(cls._slps_get_front_process(psn)) != 0:
            return None
        out_pid = ctypes.c_int32(0)
        if int(cls._get_process_pid(psn, ctypes.byref(out_pid))) != 0:
            return None
        return int(out_pid.value) if out_pid.value > 0 else None

    @classmethod
    def set_front_process(cls, pid: int, window_id: int = 0) -> bool:
        if (
            not cls.ensure_loaded()
            or cls._slps_set_front_process is None
            or cls._get_process_for_pid is None
        ):
            return False
        psn = (ctypes.c_uint32 * 2)(0, 0)
        if int(cls._get_process_for_pid(int(pid), psn)) != 0:
            return False
        # kCPSUserGenerated = 0x200 satisfies macOS 14-27 Cooperative Activation checks.
        return int(
            cls._slps_set_front_process(
                psn, int(max(0, window_id)) & 0xFFFFFFFF, 0x200
            )
        ) == 0

    @classmethod
    def get_ax_window_id(cls, ax_elem: Any) -> int:
        if not cls.ensure_loaded() or cls._ax_get_window is None or ax_elem is None:
            return 0
        out_wid = ctypes.c_uint32(0)
        try:
            if (
                int(cls._ax_get_window(objc.pyobjc_id(ax_elem), ctypes.byref(out_wid)))
                == 0
            ):
                return int(out_wid.value)
        except Exception:  # noqa: BLE001
            return 0
        return 0


def is_routed_backend_available() -> bool:
    """Return True when CoreGraphics/SkyLight per-window background routing is available."""
    if _FORCE_ROUTED_FOR_TESTS:
        return True
    return _NativeBindings.ensure_loaded()


def is_in_foreground_lease() -> bool:
    """Return True while executing inside an active `require_foreground_session(activate_on_enter=True)` block."""
    return int(getattr(_INPUT_STATE, "active_lease_depth", 0)) > 0


def is_hid_lease_active() -> bool:
    """Return True while inside a `require_foreground_session(..., allow_hid_input=True)` block."""
    return bool(getattr(_INPUT_STATE, "lease_allow_hid", False))


def is_hid_input_allowed() -> bool:
    """Return True when desktop-global `kCGHIDEventTap` dispatch is currently permitted."""
    return is_hid_lease_active() or not is_routed_backend_available()


@contextmanager
def passive_click_context() -> Iterator[None]:
    """
    Mark enclosed pointer clicks on this thread as pure navigation/button clicks (`intent="plain"`),
    skipping `SLPS` key-window promotion so WeChat's window controls never flash active.
    """
    prev = getattr(_INPUT_STATE, "click_intent", "focus")
    _INPUT_STATE.click_intent = "plain"
    try:
        yield
    finally:
        _INPUT_STATE.click_intent = prev


def is_live_wechat_pid(pid: int | None) -> bool:
    """
    Return True when `pid` belongs to a live `com.tencent.xinWeChat` process
    (or `_FORCE_ROUTED_FOR_TESTS` is active in unit tests).
    """
    if pid is None or pid <= 0:
        return False
    if _FORCE_ROUTED_FOR_TESTS:
        return True
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    try:
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
            int(pid)
        )
        return app is not None and str(app.bundleIdentifier() or "") == WECHAT_BUNDLE_ID
    except Exception:  # noqa: BLE001
        return False


def _next_event_group() -> int:
    global _EVENT_GROUP_SEQ
    with _EVENT_GROUP_LOCK:
        _EVENT_GROUP_SEQ = (_EVENT_GROUP_SEQ + 1) & 0x7FFFFFFF
        if _EVENT_GROUP_SEQ == 0:
            _EVENT_GROUP_SEQ = 1
        return _EVENT_GROUP_SEQ


def _captured_map() -> dict[int, tuple[Rect, int]]:
    cmap: dict[int, tuple[Rect, int]] | None = getattr(
        _INPUT_STATE, "captured_windows", None
    )
    if cmap is None:
        cmap = {}
        _INPUT_STATE.captured_windows = cmap
    return cmap


def _slps_set() -> set[tuple[int, int]]:
    focused: set[tuple[int, int]] | None = getattr(_INPUT_STATE, "slps_focused", None)
    if focused is None:
        focused = set()
        _INPUT_STATE.slps_focused = focused
    return focused


def note_captured_window(window_id: int, bounds: Rect, layer: int = 0) -> None:
    """Record a captured window's geometry for accurate local-coordinate routing in this turn."""
    if window_id > 0:
        _captured_map()[int(window_id)] = (bounds, int(layer))


@contextmanager
def target_window_context(pid: int, window_id: int) -> Iterator[None]:
    """Pin background pointer/keyboard routing on this thread to `window_id` when unoccluded by overlays."""
    prev = getattr(_INPUT_STATE, "pinned_target", None)
    _INPUT_STATE.pinned_target = (int(pid), int(window_id))
    try:
        yield
    finally:
        _INPUT_STATE.pinned_target = prev


def _post_event_to_pid(pid: int, event: Any) -> None:
    Quartz.CGEventPostToPid(int(pid), event)


def _set_window_location(event: Any, local_x: float, local_y: float) -> None:
    _NativeBindings.set_window_location(event, local_x, local_y)


def _post_slps_focus(pid: int, window_id: int, *, active: bool) -> int:
    return _NativeBindings.post_slps_window_focus(pid, window_id, active=active)


def _create_private_event_source() -> Any:
    return Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)


def _stamp_pointer_routing_fields(
    event: Any,
    target: WindowRouteTarget,
    event_group: int,
) -> None:
    Quartz.CGEventSetLocation(event, Quartz.CGPoint(target.screen_x, target.screen_y))
    _set_window_location(event, target.local_x, target.local_y)
    Quartz.CGEventSetIntegerValueField(
        event, Quartz.kCGEventTargetUnixProcessID, int(target.pid)
    )
    Quartz.CGEventSetIntegerValueField(event, 51, int(target.window_id))
    Quartz.CGEventSetIntegerValueField(event, 58, int(event_group))
    Quartz.CGEventSetIntegerValueField(event, 91, int(target.window_id))
    Quartz.CGEventSetIntegerValueField(event, 92, int(target.window_id))


def ensure_slps_key_window(pid: int, window_id: int) -> None:
    """Establish target-only in-process key-window authority without changing OS frontmost app."""
    focused = _slps_set()
    key = (int(pid), int(window_id))
    last_kb: tuple[int, int] | None = getattr(_INPUT_STATE, "last_slps_active", None)
    if last_kb == key:
        return
    if last_kb is not None and last_kb[0] == int(pid) and last_kb[1] != int(window_id):
        try:
            _post_slps_focus(last_kb[0], last_kb[1], active=False)
        except Exception:  # noqa: BLE001
            pass
    rc = _post_slps_focus(int(pid), int(window_id), active=True)
    if rc == 0:
        focused.add(key)
        _INPUT_STATE.last_slps_active = key
        time.sleep(0.012)


def invalidate_slps_focus(
    pid: int | None = None, window_id: int | None = None
) -> None:
    """
    Clear cached thread-local SLPS key-window state so the next focus/key action
    re-emits SLPS. When `(pid, window_id)` is given, clears only a matching same-window
    entry so cross-window switches still send `active=False` to the previous window.
    """
    if pid is not None and window_id is not None:
        if getattr(_INPUT_STATE, "last_slps_active", None) == (
            int(pid),
            int(window_id),
        ):
            _INPUT_STATE.last_slps_active = None
        return
    _INPUT_STATE.last_slps_active = None


def _is_pid_active(target_pid: int, app_obj: Any, ws: Any = None) -> bool:
    cur_front = _get_live_frontmost_pid(ws)
    if not _use_live_slps_frontmost():
        if cur_front > 0:
            return cur_front == int(target_pid)
        return app_obj is not None and bool(app_obj.isActive())
    if cur_front > 0 and cur_front != int(target_pid):
        return False
    if cur_front <= 0:
        return app_obj is not None and bool(app_obj.isActive())
    if _AS_MOD is not None:
        try:
            ax_app = _AS_MOD.AXUIElementCreateApplication(int(target_pid))
            timeout_fn = getattr(_AS_MOD, "AXUIElementSetMessagingTimeout", None)
            if callable(timeout_fn):
                timeout_fn(ax_app, 0.15)
            err, val = _AS_MOD.AXUIElementCopyAttributeValue(
                ax_app, "AXFrontmost", None
            )
            if err == 0:
                return bool(val)
        except Exception:  # noqa: BLE001
            pass
    return True


def _restore_menu_borrowed_focus_if_needed(wechat_pid: int | None = None) -> None:
    """
    If WeChat's native `NSMenu`/`QMenu` popup handler promoted WeChat to frontmost during a
    background right-click context menu, restore the user's prior frontmost app as soon as
    the context menu closes (provided the user did not switch to a third app).
    """
    prev_pid: int | None = getattr(_INPUT_STATE, "stolen_by_menu_prev_pid", None)
    wx_pid: int | None = wechat_pid or getattr(
        _INPUT_STATE, "stolen_by_menu_wx_pid", None
    )
    _INPUT_STATE.stolen_by_menu_prev_pid = None
    _INPUT_STATE.stolen_by_menu_wx_pid = None
    if prev_pid is None or wx_pid is None or prev_pid <= 0 or prev_pid == int(wx_pid):
        return
    try:
        cur_front = _get_live_frontmost_pid()
        if cur_front != int(wx_pid):
            return
        prev_app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
            int(prev_pid)
        )
        is_term = (
            getattr(prev_app, "isTerminated", None) if prev_app is not None else None
        )
        if callable(is_term) and bool(is_term()):
            return
        _INPUT_STATE.last_slps_active = None
        _activate_process(int(prev_pid), prev_app, window_id=0)
        deadline = time.monotonic() + 0.12
        while time.monotonic() < deadline:
            if _is_pid_active(int(prev_pid), prev_app):
                break
            time.sleep(0.015)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to restore focus after context menu: %s", exc)


def cleanup_turn_input_state() -> None:
    """
    Release any background `SLPS` pseudo-key window states, restore focus if a right-click
    context menu promoted WeChat, and park synthetic hover at turn exit so tooltips or
    deactivated floating panels never linger.
    """
    _restore_menu_borrowed_focus_if_needed()
    focused = list(_slps_set())
    _slps_set().clear()
    _INPUT_STATE.last_slps_active = None
    _INPUT_STATE.last_keyboard_wid = None
    _INPUT_STATE.captured_windows = {}

    if not focused:
        return

    front_pid = _get_live_frontmost_pid()

    for pid, wid in focused:
        if pid == front_pid or not is_live_wechat_pid(pid):
            continue
        try:
            live = find_wechat_window_by_id(pid, wid)
            if live is not None:
                b: Rect = live["bounds"]
                src = _create_private_event_source()
                park = WindowRouteTarget(
                    pid=pid,
                    window_id=wid,
                    layer=int(live.get("layer", 0)),
                    bounds=b,
                    screen_x=b.x + 2.0,
                    screen_y=b.y + 2.0,
                    local_x=2.0,
                    local_y=2.0,
                )
                mv = Quartz.CGEventCreateMouseEvent(
                    src,
                    Quartz.kCGEventMouseMoved,
                    Quartz.CGPoint(park.screen_x, park.screen_y),
                    Quartz.kCGMouseButtonLeft,
                )
                _stamp_pointer_routing_fields(mv, park, _next_event_group())
                Quartz.CGEventSetFlags(mv, 0)
                _post_event_to_pid(pid, mv)
            _post_slps_focus(pid, wid, active=False)
        except Exception:  # noqa: BLE001
            pass


def resolve_target_window_at_point(
    pid: int, sx: float, sy: float
) -> WindowRouteTarget | None:
    """
    Resolve the exact WeChat `CGWindow` at global screen coordinates `(sx, sy)` ordered
    by `(-layer, z_order)` so context menus (`layer=21`) and popovers (`layer=3`) take
    precedence over standard (`layer=0`) windows.

    Returns `None` only when `is_hid_input_allowed()` is True and `(sx, sy)` targets an
    external macOS dialog (such as `NSOpenPanel` / `NSSavePanel`); raises
    `WeChatOperationError("ui_target_out_of_bounds", ...)` outside an external-dialog lease.
    """
    live_windows = list_all_wechat_cgwindows(pid, min_width=16.0, min_height=16.0)
    by_id = {int(w["window_id"]): w for w in live_windows}
    captured = _captured_map()

    def _build_target(win: dict[str, Any], ref_bounds: Rect | None = None) -> WindowRouteTarget:
        wid = int(win["window_id"])
        live_b: Rect = win["bounds"]
        origin_b = ref_bounds if ref_bounds is not None else live_b
        lx = max(0.0, min(live_b.width - 1.0, float(sx) - origin_b.x))
        ly = max(0.0, min(live_b.height - 1.0, float(sy) - origin_b.y))
        return WindowRouteTarget(
            pid=int(pid),
            window_id=wid,
            layer=int(win.get("layer", 0)),
            bounds=live_b,
            screen_x=live_b.x + lx,
            screen_y=live_b.y + ly,
            local_x=lx,
            local_y=ly,
        )

    ordered = [
        w
        for _, w in sorted(
            enumerate(live_windows),
            key=lambda pair: (-int(pair[1].get("layer", 0)), pair[0]),
        )
    ]

    pinned: tuple[int, int] | None = getattr(_INPUT_STATE, "pinned_target", None)
    if pinned is not None and pinned[0] == int(pid) and pinned[1] in by_id:
        p_win = by_id[pinned[1]]
        p_layer = int(p_win.get("layer", 0))
        cap_b = captured.get(pinned[1], (p_win["bounds"], p_layer))[0]
        higher_hit = next(
            (
                w
                for w in ordered
                if int(w.get("layer", 0)) > p_layer
                and w["bounds"].contains_point(sx, sy)
            ),
            None,
        )
        if higher_hit is not None:
            return _build_target(higher_hit)
        if p_win["bounds"].contains_point(sx, sy):
            return _build_target(p_win)
        if cap_b.contains_point(sx, sy):
            return _build_target(p_win, ref_bounds=cap_b)

    for win in ordered:
        if win["bounds"].contains_point(sx, sy):
            return _build_target(win)

    for wid, (cap_bounds, _cap_layer) in reversed(list(captured.items())):
        if wid in by_id and cap_bounds.contains_point(sx, sy):
            return _build_target(by_id[wid], ref_bounds=cap_bounds)

    if is_hid_input_allowed():
        return None

    raise WeChatOperationError(
        "ui_target_out_of_bounds",
        (
            f"Target point ({sx:.1f}, {sy:.1f}) is outside all visible WeChat windows "
            "and no external system dialog lease is active."
        ),
        extra={"reason": "external_system_window"},
    )


def resolve_keyboard_window_id(pid: int) -> int:
    """Resolve the active target `CGWindowID` for background keyboard delivery."""
    pinned: tuple[int, int] | None = getattr(_INPUT_STATE, "pinned_target", None)
    if pinned is not None and pinned[0] == int(pid):
        if find_wechat_window_by_id(pid, pinned[1]) is not None:
            return pinned[1]

    last_wid: int | None = getattr(_INPUT_STATE, "last_keyboard_wid", None)
    if last_wid is not None and find_wechat_window_by_id(pid, last_wid) is not None:
        return last_wid

    main_win = find_main_wechat_window(pid)
    return int(main_win["window_id"])


def post_routed_click(
    pid: int,
    sx: float,
    sy: float,
    *,
    button: Literal["left", "right"] = "left",
    hold_seconds: float = 0.025,
    intent: ClickIntent | None = None,
) -> bool:
    """
    Dispatch a window-routed left/right mouse click (or long-press) to `pid` without
    warping the physical cursor or activating WeChat.

    `SLPS` key-window promotion is driven by click intent rather than layer alone:
    - `"plain"` (`passive_click_context()`): updates `last_keyboard_wid` without `SLPS`
      so pure navigation/button clicks never flash WeChat's traffic-light controls.
    - `"focus"` (default for left clicks): promotes `target.window_id` via `SLPS` before
      `mouseDown` so Qt `QLineEdit` / `QTextEdit` widgets receive `focusWidget`.
    - `"menu_open"` (automatic for right clicks): promotes the host window via `SLPS`
      before opening a `layer=21` context menu so subsequent menu item clicks register.
    """
    target = resolve_target_window_at_point(pid, sx, sy)
    if target is None:
        return False

    eff_intent: ClickIntent = (
        "menu_open"
        if button == "right"
        else (intent or getattr(_INPUT_STATE, "click_intent", "focus"))
    )
    pinned: tuple[int, int] | None = getattr(_INPUT_STATE, "pinned_target", None)
    if target.layer == 0 or pinned == (int(pid), target.window_id):
        _INPUT_STATE.last_keyboard_wid = target.window_id
        if eff_intent in ("focus", "menu_open"):
            ensure_slps_key_window(pid, target.window_id)
    elif getattr(_INPUT_STATE, "last_slps_active", None) is None:
        ensure_slps_key_window(pid, resolve_keyboard_window_id(pid))

    is_right = button == "right"
    if is_right and not is_in_foreground_lease():
        cur_front = _get_live_frontmost_pid()
        if cur_front > 0 and cur_front != int(pid):
            _wait_for_user_typing_pause()
            cur_front = _get_live_frontmost_pid()
            if cur_front > 0 and cur_front != int(pid):
                _INPUT_STATE.stolen_by_menu_prev_pid = int(cur_front)
                _INPUT_STATE.stolen_by_menu_wx_pid = int(pid)

    src = _create_private_event_source()
    grp = _next_event_group()
    cg_btn = Quartz.kCGMouseButtonRight if is_right else Quartz.kCGMouseButtonLeft
    down_type = (
        Quartz.kCGEventRightMouseDown if is_right else Quartz.kCGEventLeftMouseDown
    )
    up_type = Quartz.kCGEventRightMouseUp if is_right else Quartz.kCGEventLeftMouseUp
    btn_num = 1 if is_right else 0

    def _emit(ev_type: int, click_state: int) -> None:
        ev = Quartz.CGEventCreateMouseEvent(
            src,
            ev_type,
            Quartz.CGPoint(target.screen_x, target.screen_y),
            cg_btn,
        )
        _stamp_pointer_routing_fields(ev, target, grp)
        Quartz.CGEventSetFlags(ev, 0)
        Quartz.CGEventSetIntegerValueField(ev, 1, int(click_state))
        Quartz.CGEventSetIntegerValueField(ev, 3, int(btn_num))
        Quartz.CGEventSetIntegerValueField(ev, 7, 3)
        _post_event_to_pid(pid, ev)

    _emit(Quartz.kCGEventMouseMoved, 0)
    time.sleep(0.012)
    _emit(down_type, 1)
    try:
        time.sleep(max(0.025, float(hold_seconds)))
    finally:
        _emit(up_type, 1)
    if (
        not is_right
        and target.layer >= 20
        and not is_in_foreground_lease()
        and getattr(_INPUT_STATE, "stolen_by_menu_prev_pid", None) is not None
    ):
        time.sleep(0.04)
        _restore_menu_borrowed_focus_if_needed(int(pid))
    return True


def post_routed_scroll(
    pid: int,
    sx: float,
    sy: float,
    pixel_delta: int,
) -> bool:
    """
    Dispatch a window-routed pixel scroll-wheel event to `pid` without moving the
    physical cursor or raising/activating WeChat.
    """
    target = resolve_target_window_at_point(pid, sx, sy)
    if target is None:
        return False

    src = _create_private_event_source()
    grp = _next_event_group()

    mv = Quartz.CGEventCreateMouseEvent(
        src,
        Quartz.kCGEventMouseMoved,
        Quartz.CGPoint(target.screen_x, target.screen_y),
        Quartz.kCGMouseButtonLeft,
    )
    _stamp_pointer_routing_fields(mv, target, grp)
    Quartz.CGEventSetFlags(mv, 0)
    _post_event_to_pid(pid, mv)
    time.sleep(0.008)

    ev = Quartz.CGEventCreateScrollWheelEvent(
        src, Quartz.kCGScrollEventUnitPixel, 1, int(pixel_delta)
    )
    _stamp_pointer_routing_fields(ev, target, grp)
    Quartz.CGEventSetFlags(ev, 0)
    _post_event_to_pid(pid, ev)
    return True


def post_routed_key(
    pid: int,
    keycode: int,
    flags: int = 0,
    *,
    window_id: int | None = None,
) -> None:
    """
    Dispatch a process-routed virtual key press with isolated modifier keyDown/keyUp
    framing after establishing `SLPS` target-window keyboard focus.
    """
    wid = int(window_id) if window_id is not None else resolve_keyboard_window_id(pid)
    ensure_slps_key_window(pid, wid)
    src = _create_private_event_source()
    eff_flags = int(flags)

    active_mods: list[tuple[int, int]] = []
    running_mask = 0
    for mask, mod_kc in _MODIFIER_KEYCODES:
        if eff_flags & mask:
            running_mask |= mask
            active_mods.append((running_mask, mod_kc))
            md = Quartz.CGEventCreateKeyboardEvent(src, mod_kc, True)
            Quartz.CGEventSetFlags(md, running_mask)
            Quartz.CGEventSetIntegerValueField(
                md, Quartz.kCGEventTargetUnixProcessID, int(pid)
            )
            _post_event_to_pid(pid, md)
            time.sleep(0.002)

    for is_down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(src, int(keycode), is_down)
        Quartz.CGEventSetFlags(ev, eff_flags)
        Quartz.CGEventSetIntegerValueField(
            ev, Quartz.kCGEventTargetUnixProcessID, int(pid)
        )
        _post_event_to_pid(pid, ev)
        time.sleep(0.002)

    for mask_before, mod_kc in reversed(active_mods):
        for m_bit, candidate_kc in _MODIFIER_KEYCODES:
            if candidate_kc == mod_kc:
                running_mask &= ~m_bit
                break
        mu = Quartz.CGEventCreateKeyboardEvent(src, mod_kc, False)
        Quartz.CGEventSetFlags(mu, running_mask)
        Quartz.CGEventSetIntegerValueField(
            mu, Quartz.kCGEventTargetUnixProcessID, int(pid)
        )
        _post_event_to_pid(pid, mu)
        time.sleep(0.001)

    if (
        int(keycode) == 53
        and eff_flags == 0
        and not is_in_foreground_lease()
        and getattr(_INPUT_STATE, "stolen_by_menu_prev_pid", None) is not None
    ):
        time.sleep(0.03)
        if not any(
            int(w.get("layer", 0)) >= 20
            for w in list_all_wechat_cgwindows(pid, min_width=32.0, min_height=20.0)
        ):
            _restore_menu_borrowed_focus_if_needed(int(pid))


def clear_routed_focused_text(pid: int) -> None:
    """
    Select all and clear text in the focused Qt 6 input field (`QLineEdit` or `QTextEdit`)
    in the background using `Cmd+A -> Delete` followed by an idempotent cursor-range clear.
    """
    wid = resolve_keyboard_window_id(pid)
    post_routed_key(pid, _KEY_A, Quartz.kCGEventFlagMaskCommand, window_id=wid)
    time.sleep(0.03)
    post_routed_key(pid, _KEY_DELETE, 0, window_id=wid)
    time.sleep(0.025)

    # Idempotent non-menu-equivalent fallback covering multiline QTextEdit and single-line QLineEdit
    cmd = Quartz.kCGEventFlagMaskCommand
    cmd_shift = Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskShift
    post_routed_key(pid, _KEY_UP, cmd, window_id=wid)
    post_routed_key(pid, _KEY_LEFT, cmd, window_id=wid)
    post_routed_key(pid, _KEY_DOWN, cmd_shift, window_id=wid)
    post_routed_key(pid, _KEY_RIGHT, cmd_shift, window_id=wid)
    post_routed_key(pid, _KEY_DELETE, 0, window_id=wid)
    time.sleep(0.03)


def chunk_utf16_safe(line: str, max_utf16_units: int = 16) -> list[str]:
    """
    Split `line` into chunks of at most `max_utf16_units` UTF-16 code units without
    ever splitting supplementary-plane surrogate pairs (Emoji / rare CJK).
    """
    if not line:
        return []
    limit = max(2, int(max_utf16_units))
    chunks: list[str] = []
    buf: list[str] = []
    units = 0
    for ch in line:
        ch_units = 2 if ord(ch) > 0xFFFF else 1
        if buf and units + ch_units > limit:
            chunks.append("".join(buf))
            buf = [ch]
            units = ch_units
        else:
            buf.append(ch)
            units += ch_units
    if buf:
        chunks.append("".join(buf))
    return chunks


def type_routed_unicode_text(
    pid: int,
    text: str,
    *,
    select_all: bool = False,
) -> bool:
    """
    Type Unicode text (CJK, ASCII, Emoji, and multi-line paragraphs) directly into the
    focused WeChat input widget via `CGEventKeyboardSetUnicodeString` + `CGEventPostToPid`,
    never touching `NSPasteboard.generalPasteboard()`.

    Multi-line `\n` breaks are emitted as `Shift+Return` soft newlines so WeChat's
    composer never submits prematurely. Returns `False` if `text` contains tabs or raw
    control characters (`< 0x20`), allowing callers to fall back to clipboard paste.
    """
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if any(ord(ch) < 32 and ch != "\n" for ch in normalized):
        return False

    wid = resolve_keyboard_window_id(pid)
    ensure_slps_key_window(pid, wid)
    if select_all:
        clear_routed_focused_text(pid)

    if not normalized:
        return True

    src = _create_private_event_source()
    lines = normalized.split("\n")
    for line_idx, line in enumerate(lines):
        for chunk in chunk_utf16_safe(line, max_utf16_units=16):
            utf16_units = len(chunk.encode("utf-16-le")) // 2
            kd = Quartz.CGEventCreateKeyboardEvent(src, 0, True)
            Quartz.CGEventSetFlags(kd, 0)
            Quartz.CGEventKeyboardSetUnicodeString(kd, utf16_units, chunk)
            Quartz.CGEventSetIntegerValueField(
                kd, Quartz.kCGEventTargetUnixProcessID, int(pid)
            )
            _post_event_to_pid(pid, kd)
            time.sleep(0.002)

            ku = Quartz.CGEventCreateKeyboardEvent(src, 0, False)
            Quartz.CGEventSetFlags(ku, 0)
            Quartz.CGEventKeyboardSetUnicodeString(ku, 0, "")
            Quartz.CGEventSetIntegerValueField(
                ku, Quartz.kCGEventTargetUnixProcessID, int(pid)
            )
            _post_event_to_pid(pid, ku)
            time.sleep(0.003)

        if line_idx + 1 < len(lines):
            post_routed_key(
                pid, _KEY_RETURN, Quartz.kCGEventFlagMaskShift, window_id=wid
            )
            time.sleep(0.015)

    time.sleep(0.06)
    return True


def _wait_for_user_typing_pause(
    max_wait_s: float = 0.45,
    quiet_threshold_s: float = 0.24,
) -> None:
    """
    Wait briefly if the user pressed a physical key moments ago so temporary foreground
    leases (`Cmd+F` popover, Contact Profile Card, or `NSOpenPanel`) avoid interrupting
    active typing mid-word.
    """
    query_idle = getattr(Quartz, "CGEventSourceSecondsSinceLastEventType", None)
    if not callable(query_idle):
        return
    deadline = time.monotonic() + max(0.0, float(max_wait_s))
    while time.monotonic() < deadline:
        try:
            idle_s = float(
                query_idle(
                    Quartz.kCGEventSourceStateCombinedSessionState,
                    Quartz.kCGEventKeyDown,
                )
            )
        except Exception:  # noqa: BLE001
            return
        if idle_s < 0.0 or idle_s >= quiet_threshold_s:
            return
        time.sleep(0.03)


def _use_live_slps_frontmost() -> bool:
    return (
        AppKit is _ORIG_APPKIT
        and not _FORCE_ROUTED_FOR_TESTS
        and "PYTEST_CURRENT_TEST" not in os.environ
    )


def is_macos_screen_locked() -> bool:
    """
    Return True when the macOS console session is locked (`CGSSessionScreenIsLocked`
    or `kCGSSessionOnConsoleKey == False`), during which WindowServer blocks apps
    from acquiring frontmost focus for transient popups (`Cmd+F`, `Qt::Popup`).
    """
    if not _use_live_slps_frontmost():
        return False
    query_fn = getattr(Quartz, "CGSessionCopyCurrentDictionary", None)
    if not callable(query_fn):
        return False
    try:
        sess = query_fn()
        if not sess:
            return False
        if bool(sess.get("CGSSessionScreenIsLocked")):
            return True
        on_console = sess.get("kCGSSessionOnConsoleKey")
        if on_console is not None and not bool(on_console):
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _get_live_frontmost_pid(ws: Any = None) -> int:
    if _use_live_slps_frontmost():
        slps_pid = _NativeBindings.get_frontmost_pid()
        if slps_pid is not None:
            return slps_pid
    try:
        eff_ws = ws if ws is not None else AppKit.NSWorkspace.sharedWorkspace()
        front_app = eff_ws.frontmostApplication()
        return int(front_app.processIdentifier()) if front_app is not None else -1
    except Exception:  # noqa: BLE001
        return -1


def _activate_process(pid: int, app_obj: Any, *, window_id: int = 0) -> None:
    if _use_live_slps_frontmost():
        _NativeBindings.set_front_process(int(pid), window_id=window_id)
    if app_obj is not None:
        app_obj.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)


def _resolve_activation_wid(
    pid: int, extra: dict[str, Any] | None = None
) -> int:
    if extra:
        try:
            ext_wid = int(extra.get("window_id") or 0)
            if ext_wid > 0:
                return ext_wid
        except (TypeError, ValueError):
            pass
    pinned_pair: tuple[int, int] | None = getattr(_INPUT_STATE, "pinned_target", None)
    if (
        pinned_pair is not None
        and pinned_pair[0] == int(pid)
        and int(pinned_pair[1]) > 0
    ):
        return int(pinned_pair[1])
    last_wid = int(getattr(_INPUT_STATE, "last_keyboard_wid", 0) or 0)
    if last_wid > 0 and (
        not _use_live_slps_frontmost()
        or find_wechat_window_by_id(int(pid), last_wid) is not None
    ):
        return last_wid
    if _use_live_slps_frontmost():
        try:
            main_win = find_main_wechat_window(int(pid))
            return int(main_win.get("window_id") or 0)
        except Exception:  # noqa: BLE001
            return 0
    return 0


def _find_ax_window_for_activation(ax_app: Any, target_wid: int) -> Any:
    if _AS_MOD is None or ax_app is None:
        return None
    try:
        err, raw_wins = _AS_MOD.AXUIElementCopyAttributeValue(
            ax_app, "AXWindows", None
        )
        wins = list(raw_wins) if (err == 0 and raw_wins) else []
    except Exception:  # noqa: BLE001
        wins = []
    if target_wid > 0:
        for w in wins:
            if _NativeBindings.get_ax_window_id(w) == int(target_wid):
                return w
    if wins:
        return wins[0]
    for attr in ("AXMainWindow", "AXFocusedWindow"):
        try:
            err, val = _AS_MOD.AXUIElementCopyAttributeValue(ax_app, attr, None)
            if err == 0 and val is not None:
                return val
        except Exception:  # noqa: BLE001
            continue
    return None


def ensure_foreground_active(
    pid: int,
    app_obj: Any = None,
    ws: Any = None,
    *,
    window_id: int = 0,
) -> bool:
    """
    Activate `pid` (`window_id`) as the true Cocoa/WindowServer frontmost application
    inside a foreground session, escalating across 3 tiers on live macOS when macOS
    Cooperative Activation or split-brain SLPS focus leaves `AXFrontmost == False`.
    """
    if is_macos_screen_locked():
        logger.warning(
            "macOS screen is locked (CGSSessionScreenIsLocked); skipping foreground activation escalation for pid=%s",
            pid,
        )
        return False
    eff_ws = ws if ws is not None else AppKit.NSWorkspace.sharedWorkspace()
    eff_app = (
        app_obj
        if app_obj is not None
        else AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
            int(pid)
        )
    )
    eff_wid = (
        int(window_id)
        if int(window_id or 0) > 0
        else _resolve_activation_wid(int(pid))
    )
    live_mode = _use_live_slps_frontmost()

    # Tier 1: SLPS kCPSUserGenerated + NSRunningApplication.activateWithOptions_
    _activate_process(int(pid), eff_app, window_id=eff_wid)
    t1_deadline = time.monotonic() + (0.24 if live_mode else 0.28)
    while time.monotonic() < t1_deadline:
        if _is_pid_active(int(pid), eff_app, eff_ws):
            return True
        time.sleep(0.02)
    if not live_mode:
        return _is_pid_active(int(pid), eff_app, eff_ws)

    # Tier 2: unhide (if Cmd+H hidden) + AXFrontmost=True + AXMain/AXRaise + SLPS
    try:
        is_hidden = (
            getattr(eff_app, "isHidden", None) if eff_app is not None else None
        )
        if callable(is_hidden) and bool(is_hidden()):
            unhide_fn = getattr(eff_app, "unhide", None)
            if callable(unhide_fn):
                unhide_fn()
    except Exception:  # noqa: BLE001
        pass
    if _AS_MOD is not None:
        try:
            ax_app = _AS_MOD.AXUIElementCreateApplication(int(pid))
            timeout_fn = getattr(_AS_MOD, "AXUIElementSetMessagingTimeout", None)
            if callable(timeout_fn):
                timeout_fn(ax_app, 0.15)
            _AS_MOD.AXUIElementSetAttributeValue(ax_app, "AXFrontmost", True)
            ax_win = _find_ax_window_for_activation(ax_app, eff_wid)
            if ax_win is not None:
                _AS_MOD.AXUIElementSetAttributeValue(ax_win, "AXMain", True)
                _AS_MOD.AXUIElementPerformAction(ax_win, "AXRaise")
        except Exception as exc:  # noqa: BLE001
            logger.debug("Tier-2 AX foreground promotion warning: %s", exc)
    _activate_process(int(pid), eff_app, window_id=eff_wid)
    t2_deadline = time.monotonic() + 0.28
    while time.monotonic() < t2_deadline:
        if _is_pid_active(int(pid), eff_app, eff_ws):
            return True
        time.sleep(0.02)

    # Tier 3: Cooperative-Activation-compliant LaunchServices NSWorkspaceOpenConfiguration
    try:
        bundle_url = (
            eff_app.bundleURL()
            if eff_app is not None and hasattr(eff_app, "bundleURL")
            else None
        )
        open_cfg_cls = getattr(AppKit, "NSWorkspaceOpenConfiguration", None)
        open_fn = getattr(
            eff_ws,
            "openApplicationAtURL_configuration_completionHandler_",
            None,
        )
        if (
            bundle_url is not None
            and open_cfg_cls is not None
            and callable(open_fn)
        ):
            cfg = open_cfg_cls.configuration()
            cfg.setActivates_(True)
            if hasattr(cfg, "setAddsToRecentItems_"):
                cfg.setAddsToRecentItems_(False)
            done_evt = threading.Event()
            open_fn(bundle_url, cfg, lambda *_cb_args: done_evt.set())
            done_evt.wait(timeout=0.15)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Tier-3 NSWorkspace foreground activation warning: %s", exc)
    _NativeBindings.set_front_process(int(pid), window_id=eff_wid)
    t3_deadline = time.monotonic() + 0.38
    while time.monotonic() < t3_deadline:
        if _is_pid_active(int(pid), eff_app, eff_ws):
            return True
        time.sleep(0.025)

    logger.warning(
        "Foreground activation escalation did not confirm active state for pid=%s wid=%s",
        pid,
        eff_wid,
    )
    return _is_pid_active(int(pid), eff_app, eff_ws)


def focus_frontmost_window(pid: int, window_id: int) -> bool:
    """
    Promote `window_id` inside an already-active `require_foreground_session` lease
    so macOS Stage Manager pulls a shelved auxiliary window onto the active stage
    even when `pid` is already the frontmost application.
    """
    if (
        not is_in_foreground_lease()
        or not _use_live_slps_frontmost()
        or pid <= 0
        or window_id <= 0
    ):
        return False
    return _NativeBindings.set_front_process(int(pid), window_id=int(window_id))


@contextmanager
def require_foreground_session(
    pid: int | None,
    *,
    reason: str,
    allow_hid_input: bool = False,
    activate_on_enter: bool = True,
    extra: dict[str, Any] | None = None,
) -> Iterator[None]:
    """
    Temporarily borrow frontmost application status ONLY for the narrow operations that
    macOS `WindowServer` / Cocoa strictly block when `NSApp.isActive` is False
    (`GlobalSearchPopup` `layer=3`, 1-on-1 `ContactProfilePopover`, `layer=101` Carbon
    menus, and Powerbox `NSOpenPanel` / `NSSavePanel` sheets), or guard against WeChat
    self-activating auxiliary windows (`activate_on_enter=False`), then immediately
    restore the user's previous frontmost application on exit whenever no active
    foreground lease remains.
    """
    _ = reason
    depth = int(getattr(_INPUT_STATE, "lease_depth", 0))
    prev_active_depth = int(getattr(_INPUT_STATE, "active_lease_depth", 0))
    prev_allow_hid = bool(getattr(_INPUT_STATE, "lease_allow_hid", False))
    _INPUT_STATE.lease_depth = depth + 1
    if activate_on_enter:
        _INPUT_STATE.active_lease_depth = prev_active_depth + 1
    if allow_hid_input:
        _INPUT_STATE.lease_allow_hid = True

    if not is_routed_backend_available() or not is_live_wechat_pid(pid):
        try:
            yield
        finally:
            _INPUT_STATE.lease_depth = depth
            _INPUT_STATE.active_lease_depth = prev_active_depth
            _INPUT_STATE.lease_allow_hid = prev_allow_hid
            if depth == 0:
                _INPUT_STATE.lease_origin_pid = None
                _INPUT_STATE.lease_origin_app = None
        return

    assert pid is not None
    ws: Any = None
    switched_focus = False

    try:
        ws = AppKit.NSWorkspace.sharedWorkspace()
        menu_prev: int | None = getattr(_INPUT_STATE, "stolen_by_menu_prev_pid", None)
        menu_wx: int | None = getattr(_INPUT_STATE, "stolen_by_menu_wx_pid", None)
        _INPUT_STATE.stolen_by_menu_prev_pid = None
        _INPUT_STATE.stolen_by_menu_wx_pid = None

        live_front = _get_live_frontmost_pid(ws)
        cand_pid = live_front if live_front > 0 else None
        cand_app = (
            AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
                cand_pid
            )
            if cand_pid is not None
            else ws.frontmostApplication()
        )
        if cand_pid is None and cand_app is not None:
            cand_pid = int(cand_app.processIdentifier())

        if (
            cand_pid == int(pid)
            and menu_wx == int(pid)
            and menu_prev is not None
            and menu_prev > 0
            and menu_prev != int(pid)
        ):
            cand_pid = int(menu_prev)
            cand_app = (
                AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
                    cand_pid
                )
            )
            switched_focus = True

        # Snapshot or refresh the user's non-WeChat frontmost app whenever a non-WeChat
        # app is currently frontmost (handling user app switches between nested leases).
        if depth == 0 or (cand_pid is not None and cand_pid != int(pid)):
            _INPUT_STATE.lease_origin_pid = cand_pid
            _INPUT_STATE.lease_origin_app = cand_app

        wx_app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
            int(pid)
        )
        if (
            activate_on_enter
            and wx_app is not None
            and not _is_pid_active(int(pid), wx_app, ws)
        ):
            _wait_for_user_typing_pause()
            rechecked_front = _get_live_frontmost_pid(ws)
            rechecked_wx_active = _is_pid_active(int(pid), wx_app, ws)
            if rechecked_front > 0 and (
                rechecked_front != int(pid)
                or (rechecked_wx_active and depth == 0 and not switched_focus)
            ):
                _INPUT_STATE.lease_origin_pid = rechecked_front
                _INPUT_STATE.lease_origin_app = (
                    AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(
                        rechecked_front
                    )
                    or getattr(_INPUT_STATE, "lease_origin_app", None)
                )
            if not rechecked_wx_active:
                target_wid = _resolve_activation_wid(int(pid), extra)
                ensure_foreground_active(
                    int(pid), wx_app, ws, window_id=target_wid
                )
                switched_focus = True
        yield
    finally:
        _INPUT_STATE.lease_depth = depth
        _INPUT_STATE.active_lease_depth = prev_active_depth
        _INPUT_STATE.lease_allow_hid = prev_allow_hid
        origin_pid: int | None = getattr(_INPUT_STATE, "lease_origin_pid", None)
        origin_app: Any = getattr(_INPUT_STATE, "lease_origin_app", None)
        if depth == 0:
            _INPUT_STATE.lease_origin_pid = None
            _INPUT_STATE.lease_origin_app = None
        if prev_active_depth == 0:
            cur_front_pid = _get_live_frontmost_pid(ws)
            if switched_focus or (
                origin_pid is not None
                and origin_pid != int(pid)
                and cur_front_pid == int(pid)
            ):
                _INPUT_STATE.last_slps_active = None
                if origin_pid is not None and origin_pid != int(pid):
                    try:
                        is_term = (
                            getattr(origin_app, "isTerminated", None)
                            if origin_app is not None
                            else None
                        )
                        still_alive = not (callable(is_term) and bool(is_term()))
                        if still_alive and cur_front_pid == int(pid):
                            _activate_process(origin_pid, origin_app, window_id=0)
                            restore_dl = time.monotonic() + 0.15
                            while time.monotonic() < restore_dl:
                                if _is_pid_active(origin_pid, origin_app, ws):
                                    break
                                time.sleep(0.015)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Failed to restore previous frontmost app focus: %s", exc)
