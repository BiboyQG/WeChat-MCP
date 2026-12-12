from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Callable

import AppKit
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXValueGetType,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from Quartz import (
    CGEventCreateKeyboardEvent,
    CGEventCreateMouseEvent,
    CGEventCreateScrollWheelEvent,
    CGEventPost,
    CGEventSetFlags,
    CGEventSetIntegerValueField,
    CGEventSetLocation,
    CGPoint,
    kCGEventFlagMaskCommand,
    kCGEventLeftMouseDown,
    kCGEventLeftMouseUp,
    kCGHIDEventTap,
    kCGMouseEventClickState,
    kCGScrollEventUnitLine,
)

from .logging_config import logger
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_main_wechat_window,
    find_search_popup_window,
    is_primary_text_box,
    max_region_brightness,
    ocr_region,
)

WECHAT_BUNDLE_ID = "com.tencent.xinWeChat"

FILE_TRANSFER_NAMES = frozenset({"file transfer", "文件传输助手"})

_CANONICAL_SEARCH_SECTIONS: dict[str, str] = {
    "most used": "Most used",
    "最常使用": "Most used",
    "常用": "Most used",
    "contacts": "Contacts",
    "联系人": "Contacts",
    "group chats": "Group Chats",
    "群聊": "Group Chats",
    "chat history": "Chat History",
    "聊天记录": "Chat History",
    "chat files": "Chat Files",
    "聊天文件": "Chat Files",
    "files": "Files",
    "文件": "Files",
    "favorites": "Favorites",
    "收藏": "Favorites",
    "official accounts": "Official Accounts",
    "公众号": "Official Accounts",
    "subscriptions": "Subscriptions",
    "订阅号": "Subscriptions",
    "service accounts": "Service Accounts",
    "服务号": "Service Accounts",
    "channels": "Channels",
    "视频号": "Channels",
    "moments": "Moments",
    "朋友圈": "Moments",
    "articles": "Articles",
    "文章": "Articles",
    "features": "Features",
    "功能": "Features",
    "mini programs": "Mini Programs",
    "小程序": "Mini Programs",
    "recently used mini programs": "Mini Programs",
    "最近使用的小程序": "Mini Programs",
    "recent searches": "Recent Searches",
    "最近搜索": "Recent Searches",
    "internet search results": "Internet search results",
    "网络查找": "Internet search results",
    "搜一搜": "Internet search results",
    "more": "More",
    "更多": "More",
    "search results": "Search Results",
    "搜索结果": "Search Results",
}

KNOWN_SEARCH_SECTIONS = frozenset(
    {*_CANONICAL_SEARCH_SECTIONS.keys(), *_CANONICAL_SEARCH_SECTIONS.values()}
)

SEARCH_SUBTITLE_PREFIXES = (
    "Include:",
    "Include：",
    "包含:",
    "包含：",
    "Weixin ID:",
    "Weixin ID：",
    "WeChat ID:",
    "WeChat ID：",
    "微信号:",
    "微信号：",
    "[Chat History]",
    "［Chat History］",
    "[聊天记录]",
    "［聊天记录］",
    "Nickname:",
    "Nickname：",
    "昵称:",
    "昵称：",
)

_VIEW_ALL_RE = re.compile(
    r"^(?:View\s+A[lI1]{2}(?:\b|\s*[（(])|(?:查看全部|展开全部)(?:$|\s*[（(\d]))",
    re.IGNORECASE,
)
_TIME_LIKE_RE = re.compile(
    r"^(?:"
    r"(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)?\s*\d{1,2}:\d{2}(?:\s?[AP]M)?"
    r"|(?:Yesterday|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
    r"|Mon|Tue|Wed|Thu|Fri|Sat|Sun"
    r"|昨天|前天|(?:星期|周)[一二三四五六日天])"
    r"(?:\s+(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}:\d{2}(?:\s?[AP]M)?)?"
    r"|\d{1,2}/\d{1,2}(?:/\d{2,4})?"
    r"|\d{2,4}/\d{1,2}/\d{1,2}"
    r"|\d{4}-\d{1,2}-\d{1,2}"
    r"|(?:\d{2,4}年)?\d{1,2}月\d{1,2}日"
    r")$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ScreenTarget:
    """Clickable visual target with global macOS screen center coordinates."""

    screen_x: float
    screen_y: float
    local_rect: Rect
    text: str = ""


def ax_get(element: Any, attribute: str) -> Any:
    err, value = AXUIElementCopyAttributeValue(element, attribute, None)
    if err != 0:
        return None
    return value


def activate_wechat() -> int:
    """Bring WeChat to the foreground and return its process identifier (PID)."""
    apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(
        WECHAT_BUNDLE_ID
    )
    if not apps:
        raise RuntimeError("WeChat is not running")

    app = apps[0]
    app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
    pid = int(app.processIdentifier())
    logger.info("Activated WeChat (bundle_id=%s, pid=%s)", WECHAT_BUNDLE_ID, pid)
    return pid


def get_wechat_ax_app() -> Any:
    """
    Activate WeChat and return its top-level AXUIElement application handle
    (used for OS-level AXMenuBar and top-level AXWindow focus/raise).
    """
    pid = activate_wechat()
    return AXUIElementCreateApplication(pid)


def _normalize_chat_title(name: str) -> str:
    """
    Normalize a WeChat chat title by stripping trailing group member counts
    such as "My Group (23)", "My Group(23)", or fullwidth "My Group（23）".
    """
    name = name.strip()
    name = re.sub(r"\s*[（(]\d+[)）]$", "", name).strip()
    return name


def _join_adjacent_text(left_text: str, right_text: str, gap_pt: float) -> str:
    if not left_text:
        return right_text
    if not right_text:
        return left_text
    if (
        gap_pt >= 3.0
        and left_text[-1].isascii()
        and left_text[-1].isalnum()
        and right_text[0].isascii()
        and right_text[0].isalnum()
    ):
        return f"{left_text} {right_text}"
    return f"{left_text}{right_text}"


def extract_chat_title_from_header(
    snapshot: WindowSnapshot, chat_header: Rect
) -> str | None:
    """
    Extract the active chat title from the chat header region while excluding
    right-aligned header action icons ('...', add member, voice/video buttons).
    """
    right_cutoff = max(chat_header.x + 80.0, chat_header.right - 135.0)
    title_region = Rect(
        x=chat_header.x + 6.0,
        y=chat_header.y + 2.0,
        width=right_cutoff - (chat_header.x + 6.0),
        height=max(10.0, chat_header.height - 4.0),
    )
    boxes = ocr_region(snapshot, title_region)
    bright_boxes = [
        b
        for b in boxes
        if is_primary_text_box(
            snapshot.image_1x, b.rect, dark_min_bright=170, light_max_dark=120
        )
        and b.rect.x < right_cutoff
    ]
    if not bright_boxes:
        return None

    bright_boxes.sort(key=lambda b: b.rect.x)
    first = bright_boxes[0]
    base_cy = first.rect.center[1]
    combined_text = first.text
    prev_right = first.rect.right

    for box in bright_boxes[1:]:
        cy = box.rect.center[1]
        gap = box.rect.x - prev_right
        if abs(cy - base_cy) > 12.0 or gap > 36.0:
            break
        combined_text = _join_adjacent_text(combined_text, box.text, gap)
        prev_right = max(prev_right, box.rect.right)

    normalized = _normalize_chat_title(combined_text)
    return normalized or None


def get_current_chat_name() -> str | None:
    """Return the display name of the currently open chat via header OCR."""
    pid = activate_wechat()
    time.sleep(0.1)
    main_win = find_main_wechat_window(pid)
    snapshot = capture_window(main_win)
    layout = detect_main_window_layout(snapshot.image_1x)
    if layout.chat_header is None:
        logger.info("No chat header detected in WeChat main window")
        return None

    title = extract_chat_title_from_header(snapshot, layout.chat_header)
    if title is None:
        logger.warning("Could not locate current chat title via header OCR")
    return title


def _cluster_and_merge_lines(
    boxes: list[OCRTextBox],
    cy_tolerance: float = 8.0,
    max_gap: float = 18.0,
    can_merge: Callable[[OCRTextBox, OCRTextBox, float], bool] | None = None,
) -> list[OCRTextBox]:
    """
    Cluster OCR boxes into horizontal visual lines by vertical center tolerance,
    then sort each cluster strictly left-to-right by rect.x before merging
    adjacent fragments so 1-2pt vertical jitter never scrambles word order.
    """
    if not boxes:
        return []

    by_cy = sorted(boxes, key=lambda b: b.rect.center[1])
    row_clusters: list[list[OCRTextBox]] = []
    cluster_cys: list[float] = []

    for box in by_cy:
        cy = box.rect.center[1]
        best_idx: int | None = None
        best_dist = cy_tolerance + 1.0
        for idx, mean_cy in enumerate(cluster_cys):
            dist = abs(cy - mean_cy)
            if dist <= cy_tolerance and dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx is None:
            row_clusters.append([box])
            cluster_cys.append(cy)
        else:
            cluster = row_clusters[best_idx]
            cluster.append(box)
            cluster_cys[best_idx] = sum(b.rect.center[1] for b in cluster) / len(
                cluster
            )

    merged_lines: list[OCRTextBox] = []
    for _, cluster in sorted(
        zip(cluster_cys, row_clusters), key=lambda pair: pair[0]
    ):
        cluster.sort(key=lambda b: b.rect.x)
        line_acc: list[OCRTextBox] = [cluster[0]]
        for box in cluster[1:]:
            prev = line_acc[-1]
            gap = box.rect.x - prev.rect.right
            allow = -4.0 <= gap <= max_gap and (
                can_merge(prev, box, gap) if can_merge is not None else True
            )
            if allow:
                rect = Rect(
                    x=prev.rect.x,
                    y=min(prev.rect.y, box.rect.y),
                    width=max(prev.rect.right, box.rect.right) - prev.rect.x,
                    height=max(prev.rect.bottom, box.rect.bottom)
                    - min(prev.rect.y, box.rect.y),
                )
                line_acc[-1] = OCRTextBox(
                    text=_join_adjacent_text(prev.text, box.text, gap),
                    rect=rect,
                    confidence=min(prev.confidence, box.confidence),
                )
            else:
                line_acc.append(box)
        merged_lines.extend(line_acc)

    return merged_lines


def extract_sidebar_chat_targets(
    snapshot: WindowSnapshot, sidebar_list: Rect
) -> dict[str, ScreenTarget]:
    """
    Extract visible chat rows from the left session list sidebar, separating
    bright row titles from avatar/unread badges, right-aligned timestamps, and
    dimmer second-line message previews.

    When WeChat is shrunk below ~550pt wide, the sidebar collapses into a ~76pt
    avatar-only strip with no text titles; return `{}` immediately so callers
    use global search (Cmd+F).
    """
    if sidebar_list.width < 110.0:
        logger.info(
            "Sidebar collapsed to %.0fpt (<110pt avatar-only mode); skipping sidebar OCR",
            sidebar_list.width,
        )
        return {}

    boxes = ocr_region(snapshot, sidebar_list)
    if not boxes:
        return {}

    # Avatar + unread numeric badge occupy [sidebar_list.x, sidebar_list.x + 48].
    avatar_right_cutoff = sidebar_list.x + 48.0
    title_max_start_x = sidebar_list.x + min(98.0, sidebar_list.width * 0.44)
    time_min_start_x = sidebar_list.x + sidebar_list.width * 0.56

    filtered: list[OCRTextBox] = []
    for box in boxes:
        if box.rect.x < avatar_right_cutoff:
            continue
        in_right_edge = box.rect.right >= sidebar_list.right - 36.0
        if (box.rect.x >= time_min_start_x and in_right_edge) or (
            box.rect.x > sidebar_list.x + 64.0
            and (in_right_edge or box.rect.x >= time_min_start_x)
            and _TIME_LIKE_RE.match(box.text)
        ):
            continue
        filtered.append(box)

    lines = _cluster_and_merge_lines(filtered, cy_tolerance=8.0, max_gap=18.0)

    results: dict[str, ScreenTarget] = {}
    last_title_y: float | None = None

    for line in lines:
        if line.rect.x > title_max_start_x:
            continue
        # Any line 12..38pt below an accepted row title is that row's message preview.
        if last_title_y is not None and (line.rect.y - last_title_y) < 38.0:
            continue

        if not is_primary_text_box(
            snapshot.image_1x, line.rect, dark_min_bright=175, light_max_dark=120
        ):
            continue

        chat_name = line.text.strip()
        if not chat_name:
            continue

        last_title_y = line.rect.y
        if chat_name not in results:
            sx, sy = snapshot.rect_to_screen_center(line.rect)
            results[chat_name] = ScreenTarget(
                screen_x=sx,
                screen_y=sy,
                local_rect=line.rect,
                text=chat_name,
            )

    logger.info("Collected %d chat targets from sidebar via OCR", len(results))
    return results


def collect_chat_elements() -> dict[str, ScreenTarget]:
    """Collect visible chat targets from the left session list keyed by display name."""
    pid = activate_wechat()
    main_win = find_main_wechat_window(pid)
    snapshot = capture_window(main_win)
    layout = detect_main_window_layout(snapshot.image_1x)
    return extract_sidebar_chat_targets(snapshot, layout.sidebar_list)


def inspect_recent_chats() -> dict[str, Any]:
    """
    Capture a single read-only snapshot of WeChat's main window to report the
    currently active chat title and the visible recent session names ordered
    top-to-bottom.
    """
    pid = activate_wechat()
    time.sleep(0.08)
    main_win = find_main_wechat_window(pid)
    snapshot = capture_window(main_win)
    layout = detect_main_window_layout(snapshot.image_1x)
    current_chat = (
        extract_chat_title_from_header(snapshot, layout.chat_header)
        if layout.chat_header is not None
        else None
    )
    sidebar_collapsed = layout.sidebar_list.width < 110.0
    targets = extract_sidebar_chat_targets(snapshot, layout.sidebar_list)
    return {
        "current_chat": current_chat,
        "sidebar_collapsed": sidebar_collapsed,
        "recent_chats": list(targets.keys()),
    }


def find_chat_element_by_name(chat_name: str) -> ScreenTarget | None:
    """Find a visible sidebar chat target matching chat_name (exact, case-insensitive, or File Transfer alias)."""
    chat_elements = collect_chat_elements()
    if chat_name in chat_elements:
        return chat_elements[chat_name]

    lowered = {name.lower(): el for name, el in chat_elements.items()}
    target_low = chat_name.strip().lower()
    if target_low in lowered:
        return lowered[target_low]
    if target_low in FILE_TRANSFER_NAMES:
        for alias in FILE_TRANSFER_NAMES:
            if alias in lowered:
                return lowered[alias]
    return None


def send_key_with_modifiers(keycode: int, flags: int) -> None:
    event_down = CGEventCreateKeyboardEvent(None, keycode, True)
    CGEventSetFlags(event_down, flags)
    event_up = CGEventCreateKeyboardEvent(None, keycode, False)
    CGEventSetFlags(event_up, flags)
    CGEventPost(kCGHIDEventTap, event_down)
    CGEventPost(kCGHIDEventTap, event_up)


def _snapshot_pasteboard(pb: Any) -> list[list[tuple[str, Any]]]:
    """Deep-copy all items and representations currently on an NSPasteboard."""
    saved: list[list[tuple[str, Any]]] = []
    for item in pb.pasteboardItems() or []:
        reps: list[tuple[str, Any]] = []
        for ptype in item.types() or []:
            data = item.dataForType_(ptype)
            if data is not None:
                reps.append((str(ptype), AppKit.NSData.dataWithData_(data)))
        if reps:
            saved.append(reps)
    return saved


def _restore_pasteboard(pb: Any, saved: list[list[tuple[str, Any]]]) -> None:
    """Restore previously snapshotted NSPasteboard items (or leave empty if originally empty)."""
    pb.clearContents()
    if not saved:
        return
    restored_items: list[Any] = []
    for reps in saved:
        new_item = AppKit.NSPasteboardItem.alloc().init()
        for ptype, data in reps:
            new_item.setData_forType_(data, ptype)
        restored_items.append(new_item)
    if restored_items:
        pb.writeObjects_(restored_items)


def paste_text(text: str, select_all: bool = False) -> None:
    """
    Paste text into the currently focused WeChat input via NSPasteboard + Cmd+V,
    restoring all original pasteboard items (or clearing if originally empty).
    """
    pb = AppKit.NSPasteboard.generalPasteboard()
    saved_items = _snapshot_pasteboard(pb)
    try:
        pb.clearContents()
        pb.setString_forType_(text, AppKit.NSPasteboardTypeString)
        time.sleep(0.06)
        if select_all:
            send_key_with_modifiers(0, kCGEventFlagMaskCommand)  # Cmd+A
            time.sleep(0.05)
        send_key_with_modifiers(9, kCGEventFlagMaskCommand)  # Cmd+V
        time.sleep(0.12)
    finally:
        _restore_pasteboard(pb, saved_items)


def press_escape() -> None:
    """Synthesize an Escape key press (keycode 53)."""
    send_key_with_modifiers(53, 0)


def dismiss_search_popup_if_open() -> None:
    """Press Escape only if WeChat's floating search results or collapsed search bar is open."""
    apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(
        WECHAT_BUNDLE_ID
    )
    if not apps:
        return
    pid = int(apps[0].processIdentifier())
    try:
        main_win = find_main_wechat_window(pid)
    except RuntimeError:
        return
    for _ in range(2):
        if find_search_popup_window(pid, main_win["bounds"], min_height=40.0) is None:
            break
        press_escape()
        time.sleep(0.15)


def click_screen_point(cx: float, cy: float) -> None:
    """Synthesize a single left mouse click at global macOS screen coordinates (cx, cy)."""
    pt = CGPoint(float(cx), float(cy))
    event_down = CGEventCreateMouseEvent(None, kCGEventLeftMouseDown, pt, 0)
    CGEventSetIntegerValueField(event_down, kCGMouseEventClickState, 1)
    event_up = CGEventCreateMouseEvent(None, kCGEventLeftMouseUp, pt, 0)
    CGEventSetIntegerValueField(event_up, kCGMouseEventClickState, 1)
    CGEventPost(kCGHIDEventTap, event_down)
    CGEventPost(kCGHIDEventTap, event_up)


def long_press_screen_point(
    cx: float, cy: float, hold_seconds: float = 2.2
) -> None:
    """Synthesize a long left mouse press at global macOS screen coordinates (cx, cy)."""
    pt = CGPoint(float(cx), float(cy))
    event_down = CGEventCreateMouseEvent(None, kCGEventLeftMouseDown, pt, 0)
    CGEventSetIntegerValueField(event_down, kCGMouseEventClickState, 1)
    CGEventPost(kCGHIDEventTap, event_down)
    try:
        time.sleep(max(0.0, hold_seconds))
    finally:
        event_up = CGEventCreateMouseEvent(None, kCGEventLeftMouseUp, pt, 0)
        CGEventSetIntegerValueField(event_up, kCGMouseEventClickState, 1)
        CGEventPost(kCGHIDEventTap, event_up)


def click_element_center(target: ScreenTarget | tuple[float, float]) -> None:
    """Synthesize a left mouse click at the visual center of a ScreenTarget or coordinate pair."""
    if isinstance(target, ScreenTarget):
        click_screen_point(target.screen_x, target.screen_y)
    else:
        click_screen_point(float(target[0]), float(target[1]))


_EMPTY_SEARCH_HEADERS = frozenset({"recent searches", "最近搜索"})


def _is_empty_search_popup(popup_info: dict[str, Any]) -> bool:
    """Return True if the search popover is still displaying the empty-query 'Recent Searches' view."""
    try:
        psnap = capture_window(popup_info)
        top_region = Rect(0.0, 0.0, psnap.bounds.width, min(130.0, psnap.bounds.height))
        for box in ocr_region(psnap, top_region):
            if box.text.strip().lower() in _EMPTY_SEARCH_HEADERS:
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def focus_and_type_search(text: str) -> None:
    """
    Focus WeChat's global search input via Command+F (with direct search-pill click
    verification when the popup is missing or still showing empty 'Recent Searches')
    and paste the query text.
    """
    pid = activate_wechat()
    time.sleep(0.12)

    # Command+F focuses the global search field across all WeChat window sizes
    # (in collapsed <550pt mode it animates open a floating top search bar).
    send_key_with_modifiers(3, kCGEventFlagMaskCommand)
    time.sleep(0.28)
    main_win = find_main_wechat_window(pid)
    collapsed_bar = find_search_popup_window(pid, main_win["bounds"], min_height=40.0)
    if (
        collapsed_bar is not None
        and collapsed_bar["bounds"].y <= main_win["bounds"].y + 14.0
    ):
        click_screen_point(
            collapsed_bar["bounds"].x + 110.0, collapsed_bar["bounds"].y + 28.0
        )
        time.sleep(0.08)
    paste_text(text, select_all=True)
    time.sleep(0.38)

    # Fallback: if a populated search results popup (>=85pt tall) did not appear,
    # or is still showing the empty-input 'Recent Searches' overlay, click the search
    # bar pill (or magnifying-glass button in collapsed mode) directly and re-paste.
    main_win = find_main_wechat_window(pid)
    popup = find_search_popup_window(pid, main_win["bounds"])
    if popup is None or _is_empty_search_popup(popup):
        logger.debug("Search query not populated after Cmd+F; clicking search bar region")
        snap = capture_window(main_win)
        layout = detect_main_window_layout(snap.image_1x)
        sb = layout.sidebar_search_bar
        pill_x = sb.center[0] if sb.width < 110.0 else (sb.x + sb.width * 0.42)
        pill_y = sb.y + sb.height * 0.52
        sx, sy = snap.to_screen_point(pill_x, pill_y)
        click_screen_point(sx, sy)
        time.sleep(0.24)
        collapsed_bar = find_search_popup_window(
            pid, main_win["bounds"], min_height=40.0
        )
        if (
            collapsed_bar is not None
            and collapsed_bar["bounds"].y <= main_win["bounds"].y + 14.0
        ):
            click_screen_point(
                collapsed_bar["bounds"].x + 110.0, collapsed_bar["bounds"].y + 28.0
            )
            time.sleep(0.08)
        paste_text(text, select_all=True)
        time.sleep(0.42)


@dataclass
class SearchEntry:
    element: ScreenTarget
    text: str
    y: float
    is_header: bool = False
    is_view_all: bool = False


def is_view_all_text(text: str) -> bool:
    """Match 'View All(...)' including Apple Vision sans-serif variants like 'View AII(18)'."""
    return bool(_VIEW_ALL_RE.match(text.strip()))


def _is_known_search_section(text: str) -> bool:
    return text.strip().lower() in _CANONICAL_SEARCH_SECTIONS


def _is_section_or_view_all_prefix(candidate: str) -> bool:
    stripped = candidate.strip()
    if is_view_all_text(stripped):
        return True
    lower = stripped.lower()
    is_non_ascii_prefix = len(lower) >= 2 and not lower.isascii()
    return any(
        sec == lower
        or sec.startswith(f"{lower} ")
        or (is_non_ascii_prefix and sec.startswith(lower))
        for sec in _CANONICAL_SEARCH_SECTIONS
    )


def extract_search_entries_from_popup(popup_snap: WindowSnapshot) -> list[SearchEntry]:
    """
    Parse OCR observations inside WeChat 4.x's floating search popover into
    section headers, 'View All' controls, and primary result cards while
    filtering avatar logos, timestamps, and secondary subtitles ('Include:...').
    """
    boxes = ocr_region(popup_snap)
    if not boxes:
        return []

    popup_w = popup_snap.bounds.width

    def can_merge_popup_boxes(prev: OCRTextBox, box: OCRTextBox, gap: float) -> bool:
        if prev.rect.x >= 65.0 and box.rect.x >= 65.0:
            return True
        if prev.rect.x < 65.0 and box.rect.x < 65.0:
            return True
        if prev.rect.x < 65.0 <= box.rect.x:
            combined = _join_adjacent_text(prev.text, box.text, gap)
            return _is_section_or_view_all_prefix(combined)
        return False

    merged = _cluster_and_merge_lines(
        boxes,
        cy_tolerance=7.0,
        max_gap=16.0,
        can_merge=can_merge_popup_boxes,
    )

    entries: list[SearchEntry] = []
    last_card_y: float | None = None

    for box in merged:
        txt = box.text.strip()
        if not txt:
            continue

        # Left margin column (x < 65): section headers, View All links, or avatar logos.
        if box.rect.x < 65.0:
            if is_view_all_text(txt):
                sx, sy = popup_snap.rect_to_screen_center(box.rect)
                entries.append(
                    SearchEntry(
                        element=ScreenTarget(sx, sy, box.rect, txt),
                        text=txt,
                        y=float(box.rect.y),
                        is_view_all=True,
                    )
                )
                last_card_y = None
                continue

            if _is_known_search_section(txt) and not is_primary_text_box(
                popup_snap.image_1x, box.rect, dark_min_bright=175, light_max_dark=120
            ):
                sx, sy = popup_snap.rect_to_screen_center(box.rect)
                entries.append(
                    SearchEntry(
                        element=ScreenTarget(sx, sy, box.rect, txt),
                        text=txt,
                        y=float(box.rect.y),
                        is_header=True,
                    )
                )
                last_card_y = None
            # Otherwise it is text inside a square avatar icon; skip it.
            continue

        # Right-aligned timestamp in Chat History rows.
        if box.rect.x > popup_w - 95.0 and box.rect.width < 85.0:
            continue

        # Explicit secondary subtitle line ("Include:...", "[Chat History]...", etc.).
        if txt.startswith(SEARCH_SUBTITLE_PREFIXES):
            continue

        # Geometric secondary subtitle check: card stride is ~58-65pt, whereas a
        # second line inside the same card sits 14..33pt below the primary title.
        if last_card_y is not None and 12.0 <= (box.rect.y - last_card_y) <= 33.0:
            continue

        sx, sy = popup_snap.rect_to_screen_center(box.rect)
        entries.append(
            SearchEntry(
                element=ScreenTarget(sx, sy, box.rect, txt),
                text=txt,
                y=float(box.rect.y),
            )
        )
        last_card_y = box.rect.y

    entries.sort(key=lambda e: e.y)
    return entries


def get_search_list(timeout: float = 2.5) -> dict[str, Any]:
    """
    Wait for and return the CGWindow metadata dict for WeChat's global search popover.
    """
    apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(
        WECHAT_BUNDLE_ID
    )
    if not apps:
        raise RuntimeError("WeChat is not running")
    pid = int(apps[0].processIdentifier())
    main_win = find_main_wechat_window(pid)

    end = time.time() + timeout
    while time.time() < end:
        popup = find_search_popup_window(pid, main_win["bounds"])
        if popup is not None:
            return popup
        time.sleep(0.1)

    raise RuntimeError("Could not find WeChat global search results popup window")


def _collect_search_entries(search_list: dict[str, Any] | WindowSnapshot) -> list[SearchEntry]:
    """Capture the global search popup window and collect structured SearchEntry rows."""
    if isinstance(search_list, WindowSnapshot):
        popup_snap = search_list
    else:
        apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(
            WECHAT_BUNDLE_ID
        )
        if apps:
            pid = int(apps[0].processIdentifier())
            main_win = find_main_wechat_window(pid)
            refreshed = find_search_popup_window(pid, main_win["bounds"])
            if refreshed is not None:
                search_list = refreshed
        popup_snap = capture_window(search_list)
    return extract_search_entries_from_popup(popup_snap)


def _canonical_search_section(title: str | None) -> str | None:
    """Normalize English/Chinese search popup section headers into canonical keys."""
    if title is None:
        return None
    stripped = title.strip()
    return _CANONICAL_SEARCH_SECTIONS.get(stripped.lower(), stripped)


def _build_section_headers(entries: list[SearchEntry]) -> dict[str, float]:
    """Map verified canonical section headers to their vertical Y coordinate within the search popup."""
    headers: dict[str, float] = {}
    for entry in entries:
        if entry.is_header and _is_known_search_section(entry.text):
            canonical = _canonical_search_section(entry.text)
            if canonical is not None:
                headers[canonical] = entry.y
    return headers


def _classify_section(
    entry: SearchEntry,
    headers: dict[str, float],
    default_section: str | None = None,
) -> str | None:
    """
    Determine which canonical section an entry belongs to by picking the closest header
    above it, falling back to default_section when the active header has scrolled off top.
    """
    section: str | None = _canonical_search_section(default_section)
    best_y = float("-inf")
    for title, header_y in headers.items():
        if header_y <= entry.y and header_y > best_y:
            section = title
            best_y = header_y
    return section


def _find_exact_match_in_entries(
    entries: list[SearchEntry],
    contact_name: str,
    default_section: str | None = None,
) -> Any | None:
    """
    Look for an exact match (case-sensitive first, then case-insensitive) in the
    current snapshot of search results.

    Preference order:
    1. Exact match under "Contacts"
    2. Exact match under "Group Chats"
    3. Built-in "File Transfer" under "Features" when explicitly requested

    Entries under "Chat History", "Official Accounts", "Service Accounts",
    "Internet search results", or "More" are ignored.
    """
    target = contact_name.strip()
    target_lower = target.lower()
    headers = _build_section_headers(entries)

    contact_exact = None
    contact_ci = None
    most_used_exact = None
    most_used_ci = None
    group_exact = None
    group_ci = None
    feature_match = None

    for entry in entries:
        if entry.is_header or entry.is_view_all:
            continue
        section = _classify_section(entry, headers, default_section=default_section)
        entry_clean = entry.text.strip()
        is_exact = entry_clean == target
        is_ci = entry_clean.lower() == target_lower
        is_file_transfer_alias = (
            section in ("Contacts", "Features", "Most used")
            and target_lower in FILE_TRANSFER_NAMES
            and entry_clean.lower() in FILE_TRANSFER_NAMES
        )
        if not (is_ci or is_file_transfer_alias):
            continue

        if section == "Contacts":
            if is_exact and contact_exact is None:
                contact_exact = entry.element
            elif is_ci and contact_ci is None:
                contact_ci = entry.element
            elif is_file_transfer_alias and feature_match is None:
                feature_match = entry.element
        elif section == "Most used" and is_ci:
            if is_exact and most_used_exact is None:
                most_used_exact = entry.element
            elif most_used_ci is None:
                most_used_ci = entry.element
        elif section == "Group Chats":
            if is_exact and group_exact is None:
                group_exact = entry.element
            elif group_ci is None:
                group_ci = entry.element
        elif is_file_transfer_alias:
            if feature_match is None:
                feature_match = entry.element

    return (
        contact_exact
        or contact_ci
        or most_used_exact
        or most_used_ci
        or group_exact
        or group_ci
        or feature_match
    )


def _summarize_search_candidates(
    entries: list[SearchEntry],
    default_section: str | None = None,
) -> dict[str, list[str]]:
    """Summarize up to 15 candidate names from each of 'Contacts' and 'Group Chats'."""
    headers = _build_section_headers(entries)
    contacts: list[str] = []
    group_chats: list[str] = []

    for entry in entries:
        if entry.is_header or entry.is_view_all:
            continue

        section = _classify_section(entry, headers, default_section=default_section)
        if section in ("Contacts", "Most used"):
            if entry.text not in contacts:
                contacts.append(entry.text)
        elif section == "Group Chats":
            if entry.text not in group_chats:
                group_chats.append(entry.text)

    return {
        "contacts": contacts[:15],
        "group_chats": group_chats[:15],
    }


def _expand_section_in_entries(
    entries: list[SearchEntry],
    section_title: str,
    default_section: str | None = None,
) -> bool:
    """Click 'View All(...)' under section_title if visible in entries; return True if clicked."""
    headers = _build_section_headers(entries)
    for entry in entries:
        if not entry.is_view_all:
            continue
        section = _classify_section(entry, headers, default_section=default_section)
        if section == section_title:
            logger.info("Expanding %s section via %r", section_title, entry.text)
            click_element_center(entry.element)
            time.sleep(0.35)
            return True
    return False


def _expand_section_if_needed(
    search_list: dict[str, Any],
    section_title: str,
    default_section: str | None = None,
) -> bool:
    """If a 'View All(...)' row exists under section_title, click it to expand."""
    entries = _collect_search_entries(search_list)
    return _expand_section_in_entries(
        entries, section_title, default_section=default_section
    )


def _resolve_frame_sections(
    entries: list[SearchEntry],
    seen_sections: list[str],
    prev_bottom_section: str | None,
) -> tuple[str | None, str | None]:
    """
    Resolve (top_default_section, current_bottom_section) across downward scroll
    frames even after upper section headers scroll above y=0.
    """
    headers_map = _build_section_headers(entries)
    ordered_headers = [
        t for t, _ in sorted(headers_map.items(), key=lambda kv: kv[1])
    ]

    if ordered_headers:
        first_hdr = ordered_headers[0]
        if first_hdr in seen_sections:
            idx = seen_sections.index(first_hdr)
            top_section = seen_sections[idx - 1] if idx > 0 else None
        else:
            top_section = prev_bottom_section
    else:
        top_section = prev_bottom_section

    for hdr in ordered_headers:
        if hdr not in seen_sections:
            seen_sections.append(hdr)

    bottom_section = ordered_headers[-1] if ordered_headers else top_section
    return top_section, bottom_section


def _select_contact_from_search_results(
    contact_name: str,
) -> tuple[bool, dict[str, list[str]]]:
    """
    Select an exact match from WeChat's global search popover, preferring Contacts
    over Group Chats and preserving section context while scrolling expanded results.
    """
    search_list = get_search_list()

    aggregated_contacts: list[str] = []
    aggregated_groups: list[str] = []
    expanded_sections: set[str] = set()
    seen_sections: list[str] = []
    prev_bottom_section: str | None = None

    def update_candidates(
        entries: list[SearchEntry], default_sec: str | None
    ) -> None:
        partial = _summarize_search_candidates(entries, default_section=default_sec)
        for name in partial["contacts"]:
            if name not in aggregated_contacts:
                aggregated_contacts.append(name)
        for name in partial["group_chats"]:
            if name not in aggregated_groups:
                aggregated_groups.append(name)

    entries = _collect_search_entries(search_list)
    top_sec, _ = _resolve_frame_sections(entries, seen_sections, None)
    update_candidates(entries, top_sec)
    element = _find_exact_match_in_entries(
        entries, contact_name, default_section=top_sec
    )
    if element is not None:
        logger.info("Found exact match for %s in initial search results", contact_name)
        click_element_center(element)
        return True, {
            "contacts": aggregated_contacts[:15],
            "group_chats": aggregated_groups[:15],
        }

    for sec in ("Contacts", "Group Chats"):
        if _expand_section_if_needed(search_list, sec, default_section=None):
            expanded_sections.add(sec)

    # Anchor top-of-scroll default to the topmost known section in case expanding clipped y=0.
    prev_bottom_section = seen_sections[0] if seen_sections else None
    search_list = get_search_list()
    center = get_list_center(search_list)
    last_signature: tuple[tuple[str, float], ...] | None = None
    stable = 0

    for _ in range(80):
        entries = _collect_search_entries(search_list)
        if not entries:
            break

        top_sec, bottom_sec = _resolve_frame_sections(
            entries, seen_sections, prev_bottom_section
        )
        update_candidates(entries, top_sec)

        # If Group Chats (or Contacts) View All scrolled into view later, expand and refresh immediately.
        expanded_now = False
        for sec in ("Contacts", "Group Chats"):
            if sec not in expanded_sections and _expand_section_in_entries(
                entries, sec, default_section=top_sec
            ):
                expanded_sections.add(sec)
                expanded_now = True
                search_list = get_search_list()
                center = get_list_center(search_list)
                entries = _collect_search_entries(search_list)
                if not entries:
                    break
                top_sec, bottom_sec = _resolve_frame_sections(
                    entries, seen_sections, prev_bottom_section
                )
                update_candidates(entries, top_sec)
        if not entries:
            break
        if expanded_now:
            last_signature = None
            stable = 0

        element = _find_exact_match_in_entries(
            entries, contact_name, default_section=top_sec
        )
        if element is not None:
            logger.info(
                "Found exact match for %s while scrolling search results",
                contact_name,
            )
            click_element_center(element)
            return True, {
                "contacts": aggregated_contacts[:15],
                "group_chats": aggregated_groups[:15],
            }

        sig = tuple((e.text, round(e.y, 0)) for e in entries[-4:])
        if sig == last_signature:
            stable += 1
            if stable >= 3:
                break
        else:
            last_signature = sig
            stable = 0

        prev_bottom_section = bottom_sec
        popup_bounds: Rect = search_list["bounds"]
        downward_sign = -get_upward_scroll_sign(
            window_info=search_list,
            scroll_area=Rect(0.0, 0.0, popup_bounds.width, popup_bounds.height),
        )
        step_lines = compute_scroll_lines(
            popup_bounds.height * 0.45, min_lines=3, max_lines=16
        )
        post_scroll(center, downward_sign * step_lines)
        time.sleep(0.24)

    # Dismiss the search popover only if still open so active chat stays selected.
    dismiss_search_popup_if_open()
    return False, {
        "contacts": aggregated_contacts[:15],
        "group_chats": aggregated_groups[:15],
    }


def open_chat_for_contact(chat_name: str) -> dict[str, Any] | None:
    """
    Open a chat for a given name (contact or group).

    First checks the visible left session list sidebar via OCR; if not found,
    opens global search (Cmd+F) and searches Contacts / Group Chats for an
    exact match, returning structured candidates when no exact match exists.
    """
    logger.info("Opening chat for name: %s", chat_name)

    element = find_chat_element_by_name(chat_name)
    if element is not None:
        logger.info("Found chat %r in sidebar, clicking center", chat_name)
        click_element_center(element)
        time.sleep(0.35)
        return None

    logger.info("Chat %r not visible in sidebar, using global search", chat_name)
    focus_and_type_search(chat_name)

    try:
        found, candidates = _select_contact_from_search_results(chat_name)
        if not found and chat_name.strip().lower() in FILE_TRANSFER_NAMES:
            # In WeChat 4.2 global search, multi-word 'File Transfer' can omit the
            # 'Features' section when group/history matches exist, and localized builds
            # index either 'File' ('Features -> File Transfer') or '文件传输助手'.
            for alt_query in ("File", "文件传输助手"):
                if alt_query.lower() == chat_name.strip().lower():
                    continue
                dismiss_search_popup_if_open()
                time.sleep(0.12)
                focus_and_type_search(alt_query)
                found, _ = _select_contact_from_search_results(chat_name)
                if found:
                    break
        if found:
            logger.info("Opened chat for %s via search results", chat_name)
            time.sleep(0.4)
            return None

        error_msg = (
            "Could not find an exact match for the requested chat name in "
            "WeChat's Contacts or Group Chats search results. Returning "
            "related contact and group names so the LLM can choose a more "
            "specific chat to open."
        )
        logger.warning(
            "open_chat_for_contact(%s) returning candidates instead of opening a chat",
            chat_name,
        )
        return {
            "error": error_msg,
            "chat_name": chat_name,
            "candidates": candidates,
        }
    except Exception as exc:
        dismiss_search_popup_if_open()
        logger.exception(
            "Error while selecting chat %s from search results: %s",
            chat_name,
            exc,
        )
        raise


def axvalue_to_point(ax_value: Any) -> tuple[float, float] | None:
    if ax_value is None or AXValueGetType(ax_value) != kAXValueCGPointType:
        return None
    ok, cg_point = AXValueGetValue(ax_value, kAXValueCGPointType, None)
    if not ok:
        return None
    return float(cg_point.x), float(cg_point.y)


def axvalue_to_size(ax_value: Any) -> tuple[float, float] | None:
    if ax_value is None or AXValueGetType(ax_value) != kAXValueCGSizeType:
        return None
    ok, cg_size = AXValueGetValue(ax_value, kAXValueCGSizeType, None)
    if not ok:
        return None
    return float(cg_size.width), float(cg_size.height)


def get_list_center(target: dict[str, Any] | Rect) -> tuple[float, float]:
    """
    Compute the global on-screen center point of a CGWindow dict or Rect
    for scroll-wheel dispatch.
    """
    if isinstance(target, dict) and isinstance(target.get("bounds"), Rect):
        return target["bounds"].center
    if isinstance(target, Rect):
        return target.center
    raise TypeError(f"Unsupported scroll target type: {type(target)!r}")


_CACHED_UPWARD_SCROLL_SIGN: int | None = None
_CACHED_PX_PER_LINE: float = 14.0


def compute_scroll_lines(
    target_pixels: float, min_lines: int = 2, max_lines: int = 35
) -> int:
    """
    Convert a desired logical-pixel scroll step into CGEvent line units using the
    empirically calibrated pixels-per-line gain (adapting to smooth-scroll tools like Mos).
    """
    px_per_line = max(6.0, _CACHED_PX_PER_LINE)
    return max(min_lines, min(max_lines, int(round(target_pixels / px_per_line))))


def get_upward_scroll_sign(
    window_info: dict[str, Any],
    scroll_area: Rect,
) -> int:
    """
    Determine whether +delta (+1) or -delta (-1) scrolls a WeChat viewport UPWARDS
    (towards older content / top of list), automatically adapting to Natural Scrolling
    settings and third-party wheel reversers/accelerators such as Mos or LinearMouse.

    Also caches the measured pixels-per-line gain so short and tall viewports scroll
    by consistent fractional viewport steps.
    """
    global _CACHED_UPWARD_SCROLL_SIGN, _CACHED_PX_PER_LINE
    if _CACHED_UPWARD_SCROLL_SIGN is not None:
        return _CACHED_UPWARD_SCROLL_SIGN

    snap0 = capture_window(window_info)
    center = snap0.rect_to_screen_center(scroll_area)
    prof0 = compute_row_profile(snap0.image_1x, scroll_area)
    if len(prof0) < 60:
        return 1

    # Two-step additive probe stays well inside max_shift even on 444pt-tall windows
    # with smooth-scroll tools (probe=1 -> 2 lines total ~45px << max_shift=88px),
    # rejects periodic bubble aliasing via dy1 + dy2 ~= dy_total, and restores viewport.
    probe = max(1, min(4, len(prof0) // 220))
    max_measurable = min(900, len(prof0) // 2)
    boundary_fallback_sign: int | None = None
    boundary_fallback_gain: float | None = None

    for trial_delta in (probe, -probe):
        post_scroll(center, trial_delta)
        time.sleep(0.28)
        snap1 = capture_window(window_info)
        prof1 = compute_row_profile(snap1.image_1x, scroll_area)
        dy1 = estimate_vertical_shift(prof0, prof1)
        if dy1 == 0:
            prof0 = prof1
            continue

        post_scroll(center, trial_delta)
        time.sleep(0.28)
        snap2 = capture_window(window_info)
        prof2 = compute_row_profile(snap2.image_1x, scroll_area)
        dy2 = estimate_vertical_shift(prof1, prof2)
        dy_tot = estimate_vertical_shift(prof0, prof2)

        stepped_restore = (abs(dy1) + abs(dy2)) > max_measurable
        prof_mid: list[Any] | None = None
        if stepped_restore:
            post_scroll(center, -trial_delta)
            time.sleep(0.28)
            prof_mid = compute_row_profile(
                capture_window(window_info).image_1x, scroll_area
            )
            post_scroll(center, -trial_delta)
            time.sleep(0.28)
        else:
            post_scroll(center, -2 * trial_delta)
            time.sleep(0.30)
        prof_restored: list[Any] | None = None

        same_dir_two_step = dy2 != 0 and (dy1 > 0) == (dy2 > 0)
        if same_dir_two_step and not stepped_restore:
            consistent_two_step = (
                dy_tot == 0
                or abs(dy_tot - (dy1 + dy2)) <= max(10, abs(dy1 + dy2) // 3)
            )
        elif same_dir_two_step and prof_mid is not None:
            # Total two-step displacement exceeds estimate_vertical_shift's n//2 window;
            # confirm polarity via the single-step intermediate restore displacement.
            dy_back_check = estimate_vertical_shift(prof2, prof_mid)
            consistent_two_step = dy_back_check != 0 and (dy_back_check > 0) != (
                dy1 > 0
            )
        else:
            consistent_two_step = False

        if consistent_two_step:
            moved_up = dy1 > 0
            _CACHED_UPWARD_SCROLL_SIGN = (
                (1 if trial_delta > 0 else -1)
                if moved_up
                else (-1 if trial_delta > 0 else 1)
            )
            a1, a2 = abs(dy1), abs(dy2)
            if min(a1, a2) * 2 < max(a1, a2):
                # Step 2 partially clamped against scroll boundary; use the unclipped step
                gain = max(a1, a2) / abs(trial_delta)
            else:
                gain = (a1 + a2) / (abs(trial_delta) * 2)
            _CACHED_PX_PER_LINE = max(8.0, min(96.0, gain))
            logger.info(
                "Calibrated upward scroll sign: %+d (trial=%+d, dy1=%d, dy2=%d, dy_tot=%d, px_per_line=%.1f)",
                _CACHED_UPWARD_SCROLL_SIGN,
                trial_delta,
                dy1,
                dy2,
                dy_tot,
                _CACHED_PX_PER_LINE,
            )
            return _CACHED_UPWARD_SCROLL_SIGN

        prof_restored = compute_row_profile(
            capture_window(window_info).image_1x, scroll_area
        )
        if (
            boundary_fallback_sign is None
            and dy2 == 0
            and dy_tot != 0
            and (dy_tot > 0) == (dy1 > 0)
            and abs(dy_tot - dy1) <= max(6, abs(dy1) // 4)
        ):
            ref_prof = prof_mid if prof_mid is not None else prof_restored
            back_steps = 1 if prof_mid is not None else 2
            dy_back = estimate_vertical_shift(prof2, ref_prof)
            if dy_back != 0 and (dy_back > 0) != (dy1 > 0):
                moved_up = dy1 > 0
                boundary_fallback_sign = (
                    (1 if trial_delta > 0 else -1)
                    if moved_up
                    else (-1 if trial_delta > 0 else 1)
                )
                boundary_fallback_gain = max(
                    abs(dy1) / abs(trial_delta),
                    abs(dy_back) / (back_steps * abs(trial_delta)),
                )
        prof0 = prof_restored

    if boundary_fallback_sign is not None:
        _CACHED_UPWARD_SCROLL_SIGN = boundary_fallback_sign
        if boundary_fallback_gain is not None:
            _CACHED_PX_PER_LINE = max(
                _CACHED_PX_PER_LINE, min(96.0, boundary_fallback_gain)
            )
        logger.info(
            "Calibrated upward scroll sign via short-headroom boundary round-trip: %+d (px_per_line=%.1f)",
            _CACHED_UPWARD_SCROLL_SIGN,
            _CACHED_PX_PER_LINE,
        )
        return _CACHED_UPWARD_SCROLL_SIGN

    return 1


def post_scroll(center: tuple[float, float], delta_lines: int) -> None:
    """
    Post a scroll-wheel event at the given global screen position.

    - Positive delta_lines scrolls upwards towards older content.
    - Negative delta_lines scrolls downwards towards newer content.
    """
    cx, cy = center
    event = CGEventCreateScrollWheelEvent(
        None, kCGScrollEventUnitLine, 1, int(delta_lines)
    )
    CGEventSetLocation(event, CGPoint(float(cx), float(cy)))
    CGEventPost(kCGHIDEventTap, event)
