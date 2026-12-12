from __future__ import annotations

import time
from typing import Any

from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    kAXChildrenAttribute,
    kAXMainAttribute,
    kAXMenuBarAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXRaiseAction,
    kAXSizeAttribute,
    kAXTitleAttribute,
    kAXWindowsAttribute,
)
from PIL import Image
import Quartz

from .logging_config import logger
from .wechat_accessibility import (
    activate_wechat,
    ax_get,
    axvalue_to_point,
    axvalue_to_size,
    click_screen_point,
    get_wechat_ax_app,
    long_press_screen_point,
    paste_text,
    send_key_with_modifiers,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    detect_main_window_layout,
    find_main_wechat_window,
    list_wechat_windows,
    ocr_region,
)


def _raise_wechat_window(pid: int, win_info: dict[str, Any]) -> bool:
    """
    Raise a specific top-level WeChat window above other WeChat windows via AXWindow
    matching on title/bounds so clicks and pastes never hit an occluding main window.
    """
    try:
        ax_app = AXUIElementCreateApplication(pid)
        ax_windows = ax_get(ax_app, kAXWindowsAttribute) or []
        target_bounds: Rect = win_info["bounds"]
        target_title = str(win_info.get("title", "") or "")

        best_ax_win = None
        best_dist = 1e9
        for ax_win in ax_windows:
            pos = axvalue_to_point(ax_get(ax_win, kAXPositionAttribute))
            size = axvalue_to_size(ax_get(ax_win, kAXSizeAttribute))
            if pos is not None and size is not None:
                dist = (
                    abs(pos[0] - target_bounds.x)
                    + abs(pos[1] - target_bounds.y)
                    + abs(size[0] - target_bounds.width)
                    + abs(size[1] - target_bounds.height)
                )
                if dist < best_dist and dist <= 40.0:
                    best_dist = dist
                    best_ax_win = ax_win
            elif target_title and ax_get(ax_win, kAXTitleAttribute) == target_title:
                if best_ax_win is None:
                    best_ax_win = ax_win

        if best_ax_win is not None:
            raise_err = AXUIElementPerformAction(best_ax_win, kAXRaiseAction)
            main_err = AXUIElementSetAttributeValue(
                best_ax_win, kAXMainAttribute, True
            )
            if raise_err == 0 or main_err == 0:
                time.sleep(0.12)
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def is_moments_composer_boxes(bounds: Rect, boxes: list[OCRTextBox]) -> bool:
    """
    Identify the compact text-only Moments composer dialog (~360x400, titled 'Moments')
    by its dimensions and bottom 'Cancel' + 'Post' action row, distinguishing it from
    a full standalone Moments timeline window (also titled 'Moments').
    """
    if not (240.0 <= bounds.width <= 560.0 and 240.0 <= bounds.height <= 620.0):
        return False
    bottom_cutoff = bounds.height * 0.62
    bottom_labels = {
        b.text.strip().lower() for b in boxes if b.rect.y >= bottom_cutoff
    }
    return "cancel" in bottom_labels and "post" in bottom_labels


def _has_say_something_placeholder(boxes: list[OCRTextBox]) -> bool:
    return any(
        b.rect.y <= 120.0 and b.text.strip().lower().startswith("say something")
        for b in boxes
    )


def _is_post_button_enabled(
    image_1x: Image.Image, boxes: list[OCRTextBox], bounds: Rect
) -> bool:
    """
    Check whether the bottom 'Post' button has turned active WeChat green (indicating
    non-empty content is present in the composer, even if the user literally typed
    'Say something...' or pure emojis).
    """
    post_boxes = [
        b
        for b in boxes
        if b.text.strip().lower() == "post" and b.rect.y >= bounds.height * 0.62
    ]
    if not post_boxes:
        return not _has_say_something_placeholder(boxes)

    post_rect = max(post_boxes, key=lambda b: b.rect.y).rect
    rgb = image_1x.convert("RGB")
    w, h = rgb.size
    raw = rgb.tobytes()
    stride = w * 3
    x0 = max(0, int(post_rect.x) - 18)
    x1 = min(w, int(post_rect.right) + 18)
    y0 = max(0, int(post_rect.y) - 8)
    y1 = min(h, int(post_rect.bottom) + 8)
    green_hits = 0
    for y in range(y0, y1, 2):
        roff = y * stride
        for x in range(x0, x1, 2):
            off = roff + x * 3
            if raw[off + 1] - raw[off] >= 35 and raw[off + 1] - raw[off + 2] >= 20:
                green_hits += 1
    return green_hits >= 8


def compute_moments_text_input_point(
    bounds: Rect, boxes: list[OCRTextBox]
) -> tuple[float, float]:
    """
    Compute a safe window-local click point inside the Moments composer text area,
    staying above the emoji button (~y=108) and metadata rows ('Mention', 'Visible To').
    """
    for box in boxes:
        if box.rect.y <= 110.0 and box.text.strip().lower().startswith(
            "say something"
        ):
            return (
                max(bounds.width * 0.35, min(bounds.width * 0.75, box.rect.center[0])),
                min(90.0, box.rect.center[1] + 6.0),
            )

    meta_ys = [
        b.rect.y
        for b in boxes
        if b.rect.y >= 120.0
        and b.text.strip().lower()
        in ("mention", "visible to", "location", "cancel", "post")
    ]
    upper_limit = min(meta_ys) if meta_ys else bounds.height * 0.50
    return (bounds.width * 0.42, max(36.0, min(68.0, upper_limit * 0.28)))


def locate_moments_camera_button(
    image_1x: Image.Image, is_standalone: bool = False
) -> tuple[float, float]:
    """
    Locate the Moments 'Post' (camera) icon in the top-right toolbar of either:
    - Embedded Moments view inside the main 'Weixin' window (4 right-aligned icons:
      Refresh ~W-168, Bell ~W-124, Camera ~W-80, Pop-out ~W-31), or
    - Standalone 'Moments' timeline window (Camera ~W-32 when 3 icons, or ~W-80 when 4).

    Falls back to deterministic right-anchored toolbar coordinates when a bright
    cover photo reduces white-icon contrast.
    """
    rgb = image_1x.convert("RGB")
    w, h = rgb.size
    raw = rgb.tobytes()
    stride = w * 3

    x_start = max(0, w - 230)
    y_start = 16
    y_end = min(40, h)
    if y_end <= y_start:
        return (float(w) - (32.0 if is_standalone else 80.0), 28.0)

    def _extract_clusters(dark_icons: bool) -> list[tuple[int, int, float, float]]:
        def _is_icon_px(r: int, g: int, b: int) -> bool:
            if max(r, g, b) - min(r, g, b) > 32:
                return False
            if dark_icons:
                return r <= 95 and g <= 95 and b <= 95
            return r >= 185 and g >= 185 and b >= 185

        active_cols: list[int] = []
        for x in range(x_start, max(x_start, w - 8)):
            hits = 0
            for y in range(y_start, y_end):
                off = y * stride + x * 3
                if _is_icon_px(raw[off], raw[off + 1], raw[off + 2]):
                    hits += 1
            if hits >= 2:
                active_cols.append(x)

        grouped: list[list[int]] = []
        for x in active_cols:
            if not grouped or x - grouped[-1][1] > 6:
                grouped.append([x, x])
            else:
                grouped[-1][1] = x

        found_clusters: list[tuple[int, int, float, float]] = []
        for x0, x1 in grouped:
            span = x1 - x0 + 1
            if not (7 <= span <= 28):
                continue
            ys: list[int] = []
            for y in range(y_start, y_end):
                roff = y * stride
                for x in range(x0, x1 + 1):
                    off = roff + x * 3
                    if _is_icon_px(raw[off], raw[off + 1], raw[off + 2]):
                        ys.append(y)
            cy = (sum(ys) / len(ys)) if ys else 28.0
            found_clusters.append((x0, x1, (x0 + x1) / 2.0, cy))
        return found_clusters

    # Check whether the topbar background itself is predominantly neutral-bright (>= 185),
    # in which case icons are dark strokes and running dark_icons=False would slice background gaps.
    neutral_bright_bg = 0
    bg_samples = 0
    lum_samples: list[int] = []
    if 28 < h:
        roff_28 = 28 * stride
        for x in range(x_start, max(x_start + 1, w - 8), 6):
            r = raw[roff_28 + x * 3]
            g = raw[roff_28 + x * 3 + 1]
            b = raw[roff_28 + x * 3 + 2]
            bg_samples += 1
            lum_samples.append((r + g + b) // 3)
            if r >= 185 and g >= 185 and b >= 185 and max(r, g, b) - min(r, g, b) <= 32:
                neutral_bright_bg += 1

    if bg_samples > 0 and neutral_bright_bg * 2 >= bg_samples:
        clusters = _extract_clusters(dark_icons=True)
    else:
        clusters = _extract_clusters(dark_icons=False)
        if not clusters and lum_samples:
            lum_samples.sort()
            if lum_samples[len(lum_samples) // 2] >= 185:
                clusters = _extract_clusters(dark_icons=True)

    if not is_standalone:
        in_camera_slot = [
            (cx, cy)
            for _, _, cx, cy in clusters
            if 58.0 <= (w - cx) <= 102.0
        ]
        if in_camera_slot:
            return min(
                in_camera_slot,
                key=lambda pt: abs((w - pt[0]) - 80.0) + abs(pt[1] - 28.0),
            )
        return (float(w) - 80.0, 28.0)

    # Standalone Moments window: distinguish 4-icon toolbar (with dock/pop-in button)
    # from 3-icon toolbar (Refresh, Bell, Camera at rightmost slot) without false-matching title text.
    if len(clusters) >= 4:
        c4, c3, c2, c1 = clusters[-4], clusters[-3], clusters[-2], clusters[-1]
        d1, d2, d3, d4 = w - c1[2], w - c2[2], w - c3[2], w - c4[2]
        cys = (c1[3], c2[3], c3[3], c4[3])
        if (
            20.0 <= d1 <= 44.0
            and 66.0 <= d2 <= 94.0
            and 110.0 <= d3 <= 138.0
            and 152.0 <= d4 <= 182.0
            and (max(cys) - min(cys)) <= 4.5
        ):
            return (c2[2], c2[3])
    if clusters and (w - clusters[-1][2]) <= 55.0:
        return (clusters[-1][2], clusters[-1][3])
    return (float(w) - 32.0, 28.0)


def _trigger_window_moments_menu() -> bool:
    """Invoke macOS native Menu Bar 'Window -> Moments' if present."""
    try:
        ax_app = get_wechat_ax_app()
        menubar = ax_get(ax_app, kAXMenuBarAttribute)
        if menubar is None:
            return False
        for menu_bar_item in ax_get(menubar, kAXChildrenAttribute) or []:
            if ax_get(menu_bar_item, kAXTitleAttribute) != "Window":
                continue
            for submenu in ax_get(menu_bar_item, kAXChildrenAttribute) or []:
                for item in ax_get(submenu, kAXChildrenAttribute) or []:
                    if ax_get(item, kAXTitleAttribute) == "Moments":
                        err = AXUIElementPerformAction(item, kAXPressAction)
                        return err == 0
    except Exception:  # noqa: BLE001
        return False
    return False


def _find_open_composer_and_timeline(
    pid: int,
) -> tuple[tuple[WindowSnapshot, list[OCRTextBox]] | None, dict[str, Any] | None]:
    """
    Inspect visible 'Moments'-titled windows and classify them into an active
    composer dialog (if any) and/or a standalone Moments timeline window (if any).
    """
    composer: tuple[WindowSnapshot, list[OCRTextBox]] | None = None
    standalone_timeline: dict[str, Any] | None = None

    for win in list_wechat_windows(pid):
        if win["title"] != "Moments":
            continue
        b: Rect = win["bounds"]
        if 240.0 <= b.width <= 560.0 and 240.0 <= b.height <= 620.0:
            snap = capture_window(win)
            boxes = ocr_region(snap)
            if is_moments_composer_boxes(b, boxes):
                composer = (snap, boxes)
                continue
        if b.width >= 360.0 and b.height >= 420.0:
            standalone_timeline = win

    return composer, standalone_timeline


def _is_discover_row_selected(
    image_1x: Image.Image,
    row_rect: Rect,
    sidebar_span: tuple[float, float] | None = None,
) -> bool:
    """
    Check whether a row in WeChat 4.2's 'Discover' sidebar is already highlighted
    with WeChat's green selection background (clicking an already-selected row
    in WeChat 4.2 deselects it into a blank right pane).
    """
    rgb = image_1x.convert("RGB")
    w, h = rgb.size
    raw = rgb.tobytes()
    stride = w * 3
    x0 = max(0, int(row_rect.x) - 18)
    x1 = min(w, int(row_rect.right) + 32)
    if sidebar_span is not None:
        x0 = max(x0, max(0, int(sidebar_span[0])))
        x1 = min(x1, min(w, int(sidebar_span[1])))
    y0 = max(0, int(row_rect.y) - 6)
    y1 = min(h, int(row_rect.bottom) + 6)
    if x1 <= x0 or y1 <= y0:
        return False

    green_hits = 0
    total = 0
    for y in range(y0, y1, 2):
        roff = y * stride
        for x in range(x0, x1, 3):
            off = roff + x * 3
            r, g, b = raw[off], raw[off + 1], raw[off + 2]
            total += 1
            if g - r >= 35 and g - b >= 20:
                green_hits += 1
    return total > 0 and (green_hits / total) >= 0.15


def _is_discover_header_text(text: str) -> bool:
    norm = text.strip().lower()
    return norm == "discover" or (norm.startswith("disc") and norm.endswith("..."))


def _discover_sidebar_span(image_1x: Image.Image) -> tuple[float, float]:
    try:
        layout = detect_main_window_layout(image_1x)
        return layout.nav_rail.right, max(68.0, layout.sidebar_list.width)
    except Exception:  # noqa: BLE001
        return 48.0, min(280.0, max(76.0, float(image_1x.width) * 0.28))


def _open_moments_timeline(pid: int) -> tuple[dict[str, Any], bool, bool]:
    """
    Ensure WeChat's Moments timeline is visible (either in an existing standalone
    'Moments' window or embedded in the main 'Weixin' window via Cmd+4 / Window->Moments),
    returning `(window_info, is_standalone, switched_from_non_discover)`.
    """
    _, standalone = _find_open_composer_and_timeline(pid)
    if standalone is not None:
        if not _raise_wechat_window(pid, standalone):
            _trigger_window_moments_menu()
            time.sleep(0.2)
        b: Rect = standalone["bounds"]
        click_screen_point(b.center[0], b.y + 12.0)
        time.sleep(0.2)
        return standalone, True, False

    main_win = find_main_wechat_window(pid)
    main_snap = capture_window(main_win)
    sb_x, sb_w = _discover_sidebar_span(main_snap.image_1x)
    top_sidebar = ocr_region(main_snap, Rect(sb_x, 0.0, sb_w, 56.0))
    was_discover = any(
        _is_discover_header_text(b.text) for b in top_sidebar
    )

    # Switch to Moments (Cmd+4 = virtual keycode 21; menu fallback if needed)
    send_key_with_modifiers(21, Quartz.kCGEventFlagMaskCommand)
    time.sleep(0.45)

    _, standalone = _find_open_composer_and_timeline(pid)
    if standalone is not None:
        return standalone, True, not was_discover

    main_win = find_main_wechat_window(pid)
    main_snap = capture_window(main_win)
    sb_x, sb_w = _discover_sidebar_span(main_snap.image_1x)
    sidebar_boxes = ocr_region(
        main_snap,
        Rect(sb_x, 0.0, sb_w, min(380.0, main_snap.bounds.height)),
    )
    has_discover = any(
        _is_discover_header_text(b.text) for b in sidebar_boxes
    )
    if not has_discover:
        if _trigger_window_moments_menu():
            time.sleep(0.45)
            _, standalone = _find_open_composer_and_timeline(pid)
            if standalone is not None:
                return standalone, True, not was_discover
            main_win = find_main_wechat_window(pid)
            main_snap = capture_window(main_win)
            sb_x, sb_w = _discover_sidebar_span(main_snap.image_1x)
            sidebar_boxes = ocr_region(
                main_snap,
                Rect(sb_x, 0.0, sb_w, min(380.0, main_snap.bounds.height)),
            )
            has_discover = any(
                _is_discover_header_text(b.text) for b in sidebar_boxes
            )

    moments_row = next(
        (
            b
            for b in sidebar_boxes
            if b.rect.y >= 42.0 and b.text.strip().lower() == "moments"
        ),
        None,
    )
    if moments_row is None and not has_discover:
        raise RuntimeError(
            "Could not open WeChat Moments view (neither standalone window nor Discover sidebar appeared)"
        )

    # In collapsed narrow windows (e.g. 500x444, sidebar_w ~ 76pt), the 'Moments' label is
    # elided in the first Discover row (y=56..94) while 'Disc...' confirms Discover mode.
    target_row_rect = (
        moments_row.rect
        if moments_row is not None
        else Rect(sb_x + 4.0, 56.0, max(20.0, sb_w - 8.0), 36.0)
    )
    if not _is_discover_row_selected(
        main_snap.image_1x, target_row_rect, sidebar_span=(sb_x, sb_x + sb_w)
    ):
        click_screen_point(*main_snap.rect_to_screen_center(target_row_rect))
        time.sleep(0.4)
        _, standalone = _find_open_composer_and_timeline(pid)
        if standalone is not None:
            return standalone, True, not was_discover

    return find_main_wechat_window(pid), False, not was_discover


def _wait_for_composer_window(
    pid: int, before_wids: set[int], timeout: float = 4.0
) -> tuple[WindowSnapshot, list[OCRTextBox]] | None:
    end = time.time() + timeout
    while time.time() < end:
        for win in list_wechat_windows(pid):
            if win["window_id"] not in before_wids or win["title"] == "Moments":
                b: Rect = win["bounds"]
                if not (240.0 <= b.width <= 560.0 and 240.0 <= b.height <= 620.0):
                    continue
                snap = capture_window(win)
                boxes = ocr_region(snap)
                if is_moments_composer_boxes(b, boxes):
                    return snap, boxes
        time.sleep(0.2)
    return None


def _open_or_reuse_moments_composer(
    pid: int, timeout: float = 4.5
) -> tuple[WindowSnapshot, list[OCRTextBox], bool]:
    existing, _ = _find_open_composer_and_timeline(pid)
    if existing is not None:
        comp_win = _find_window_by_id(pid, existing[0].window_id)
        if comp_win is not None:
            _raise_wechat_window(pid, comp_win)
        logger.info(
            "Reusing already-open Moments composer window (wid=%d)",
            existing[0].window_id,
        )
        return existing[0], existing[1], False

    timeline_win, is_standalone, switched_tab = _open_moments_timeline(pid)
    before_wids = {w["window_id"] for w in list_wechat_windows(pid)}

    tl_snap = capture_window(timeline_win)
    cam_x, cam_y = locate_moments_camera_button(
        tl_snap.image_1x, is_standalone=is_standalone
    )
    sx, sy = tl_snap.to_screen_point(cam_x, cam_y)
    logger.info(
        "Long-pressing Moments camera button at local=(%.1f, %.1f) screen=(%.1f, %.1f)",
        cam_x,
        cam_y,
        sx,
        sy,
    )
    long_press_screen_point(sx, sy, hold_seconds=1.4)
    time.sleep(0.35)

    found = _wait_for_composer_window(pid, before_wids, timeout=timeout)
    if found is not None:
        return found[0], found[1], switched_tab

    # Retry once at deterministic right-anchored offset in case cover photo obscured icon cluster
    retry_snap = tl_snap
    if is_standalone:
        still_standalone = _find_window_by_id(pid, timeline_win["window_id"])
        if still_standalone is None:
            # First press hit dock-in button and merged Moments back into main Weixin window
            retry_snap = capture_window(find_main_wechat_window(pid))
            fallback_x = retry_snap.bounds.width - 80.0
        else:
            tried_rightmost = abs((tl_snap.bounds.width - cam_x) - 32.0) <= 18.0
            fallback_x = tl_snap.bounds.width - (80.0 if tried_rightmost else 32.0)
    else:
        fallback_x = tl_snap.bounds.width - 80.0

    if (
        retry_snap.window_id != tl_snap.window_id
        or abs(fallback_x - cam_x) > 6.0
        or abs(28.0 - cam_y) > 5.0
    ):
        fsx, fsy = retry_snap.to_screen_point(fallback_x, 28.0)
        logger.info(
            "Retrying Moments camera long-press at fallback local=(%.1f, 28.0)",
            fallback_x,
        )
        long_press_screen_point(fsx, fsy, hold_seconds=1.4)
        time.sleep(0.35)
        found = _wait_for_composer_window(pid, before_wids, timeout=2.5)
        if found is not None:
            return found[0], found[1], switched_tab

    if switched_tab:
        send_key_with_modifiers(18, Quartz.kCGEventFlagMaskCommand)
        time.sleep(0.2)

    raise RuntimeError(
        "Timed out waiting for Moments text composer dialog after long-pressing camera button"
    )


def _find_window_by_id(pid: int, window_id: int) -> dict[str, Any] | None:
    for win in list_wechat_windows(pid):
        if win["window_id"] == window_id:
            return win
    return None


def publish_moment_without_media(
    content: str, publish: bool = True
) -> dict[str, Any]:
    """
    Publish a Moments post containing only text (no media) via Vision OCR.

    High-level flow:
    - Activate WeChat and open the Moments view (standalone 'Moments' window or
      embedded WeChat 4.2+ Discover -> Moments view via Cmd+4).
    - Long-press the top-right camera ('Post') button for 1.4s to open the
      text-only Moments composer window.
    - Focus the composer text area and paste `content` via clipboard.
    - If `publish` is False, leave the composer open with the draft and return
      `{"content": content, "posted": False}`.
    - If `publish` is True, click 'Post' in the composer, verify the composer
      closes, and return `{"content": content, "posted": True}`.
    """
    if not isinstance(content, str) or not content.strip():
        return {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "content must be a non-empty string",
            "content": content,
            "stage": "validate_input",
        }

    logger.info(
        "Starting publish_moment_without_media (content_length=%d, publish=%s)",
        len(content),
        publish,
    )

    try:
        pid = activate_wechat()
        composer_snap, composer_boxes, switched_tab = _open_or_reuse_moments_composer(pid)
        composer_wid = composer_snap.window_id

        had_existing_draft = _is_post_button_enabled(
            composer_snap.image_1x, composer_boxes, composer_snap.bounds
        )
        text_pt = compute_moments_text_input_point(
            composer_snap.bounds, composer_boxes
        )
        click_screen_point(*composer_snap.to_screen_point(*text_pt))
        time.sleep(0.15)

        if had_existing_draft:
            # Explicitly clear prior draft so 'Post' transitions to disabled gray first,
            # guaranteeing an unfocused paste can never accidentally post stale draft text.
            for _ in range(2):
                send_key_with_modifiers(0, Quartz.kCGEventFlagMaskCommand)
                time.sleep(0.06)
                send_key_with_modifiers(51, 0)
                time.sleep(0.16)
                chk_win = _find_window_by_id(pid, composer_wid)
                if chk_win is None:
                    return {
                        "ok": False,
                        "error_code": "ui_step_failed",
                        "error": "Moments composer window closed unexpectedly while clearing existing draft",
                        "content": content,
                        "stage": "set_text",
                    }
                chk_snap = capture_window(chk_win)
                chk_boxes = ocr_region(chk_snap)
                if not _is_post_button_enabled(
                    chk_snap.image_1x, chk_boxes, chk_snap.bounds
                ):
                    break
                retry_clear_pt = compute_moments_text_input_point(
                    chk_snap.bounds, chk_boxes
                )
                click_screen_point(*chk_snap.to_screen_point(*retry_clear_pt))
                time.sleep(0.15)
            else:
                return {
                    "ok": False,
                    "error_code": "ui_step_failed",
                    "error": "Could not clear existing draft in Moments composer before updating text",
                    "content": content,
                    "stage": "set_text",
                }

        paste_text(content, select_all=not had_existing_draft)
        time.sleep(0.25)

        refreshed_win = _find_window_by_id(pid, composer_wid)
        if refreshed_win is None:
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": "Moments composer window closed unexpectedly while entering text",
                "content": content,
                "stage": "set_text",
            }

        refreshed_snap = capture_window(refreshed_win)
        refreshed_boxes = ocr_region(refreshed_snap)
        if not _is_post_button_enabled(
            refreshed_snap.image_1x, refreshed_boxes, refreshed_snap.bounds
        ):
            # Retry focus + paste once if first click only activated the dialog
            retry_pt = compute_moments_text_input_point(
                refreshed_snap.bounds, refreshed_boxes
            )
            click_screen_point(*refreshed_snap.to_screen_point(*retry_pt))
            time.sleep(0.15)
            paste_text(content, select_all=True)
            time.sleep(0.25)
            refreshed_win = _find_window_by_id(pid, composer_wid) or refreshed_win
            refreshed_snap = capture_window(refreshed_win)
            refreshed_boxes = ocr_region(refreshed_snap)
            if not _is_post_button_enabled(
                refreshed_snap.image_1x, refreshed_boxes, refreshed_snap.bounds
            ):
                return {
                    "ok": False,
                    "error_code": "ui_step_failed",
                    "error": "Failed to populate text into Moments composer ('Post' remained disabled)",
                    "content": content,
                    "stage": "set_text",
                }

        if not publish:
            logger.info(
                "Moments composer text updated; publish=False so leaving draft open"
            )
            return {
                "ok": True,
                "content": content,
                "posted": False,
            }

        post_candidates = [
            b
            for b in refreshed_boxes
            if b.text.strip().lower() == "post"
            and b.rect.y >= refreshed_snap.bounds.height * 0.62
        ]
        if not post_candidates:
            error_msg = "Could not find 'Post' button in Moments composer"
            logger.warning(error_msg)
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": error_msg,
                "content": content,
                "stage": "post_button",
            }

        post_box = max(post_candidates, key=lambda b: b.rect.y)
        logger.info("Clicking 'Post' button in Moments composer at %s", post_box.rect)
        click_screen_point(*refreshed_snap.rect_to_screen_center(post_box.rect))

        close_deadline = time.time() + 3.5
        while time.time() < close_deadline:
            if _find_window_by_id(pid, composer_wid) is None:
                break
            time.sleep(0.15)

        if _find_window_by_id(pid, composer_wid) is not None:
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": "Moments composer window remained open after clicking 'Post'",
                "content": content,
                "stage": "post_button",
            }

        if switched_tab:
            # Restore main window back to Chats tab (Cmd+1 = keycode 18)
            send_key_with_modifiers(18, Quartz.kCGEventFlagMaskCommand)
            time.sleep(0.2)

        logger.info("Moments post submitted successfully")
        return {
            "ok": True,
            "content": content,
            "posted": True,
        }
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error while publishing moment without media: %s", exc)
        return {
            "ok": False,
            "error_code": "unexpected_error",
            "error": str(exc),
            "content": content,
            "stage": "unexpected_error",
        }
