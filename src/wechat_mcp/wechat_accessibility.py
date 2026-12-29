from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Iterator, Literal, Sequence, TypeVar
import unicodedata

import AppKit
import ApplicationServices as _AS_MOD
import objc
import Quartz
from ApplicationServices import (
    AXUIElementCopyAttributeValue,
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXValueCreate,
    AXValueGetType,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)
from PIL import Image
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
    kCGEventMouseMoved,
    kCGEventRightMouseDown,
    kCGEventRightMouseUp,
    kCGHIDEventTap,
    kCGMouseButtonRight,
    kCGMouseEventClickState,
    kCGScrollEventUnitPixel,
)

from .chat_history_dates import WECHAT_TIME_LIKE_RE, is_wechat_timestamp_like
from .chat_title_utils import (
    EMOJI_ATOM_PATTERN as _EMOJI_ATOM_PATTERN,
    EMOJI_CLUSTER_RE as _EMOJI_CLUSTER_RE,
    EMOJI_GROUP_RE as _EMOJI_GROUP_RE,
    EmojiEdgeFlags,
    SIDEBAR_SUBVIEW_FOLDER_NAMES,
    _INTERIOR_EMOJI_OCR_SYM_RE,
    _script_compact_fold,
    build_search_queries_for_chat_name,
    canonicalize_chat_title,
    detect_title_edge_emoji_pixels,
    emoji_stem_collision_key,
    fold_middle_dots,
    format_non_chat_folder_error,
    has_meaningful_elided_prefix,
    is_meaningful_elided_title,
    is_sidebar_aggregator_name,
    is_sidebar_subview_folder_name,
    matches_cjk_ocr_drift,
    matches_corrupted_elided_interior_emoji,
    matches_elided_chat_prefix,
    matches_emoji_ocr_chat_title,
    matches_emoji_ocr_chat_title_detail,
    matches_emoji_ocr_noise_stem,
    matches_latin_il_ocr_drift,
    matches_wecom_header_org_blur,
    normalize_chat_title as _normalize_chat_title,
    normalize_cjk_script,
    split_elided_chat_prefix,
    split_elided_chat_title,
    split_emoji_ocr_noise,
)
from . import wechat_vision as _wx_vis
from .logging_config import logger
from .operation_monitor import (
    OperationCancelledError,
    check_cancelled,
    uninterruptible_cleanup,
)
from .wechat_errors import (
    SearchPopupUnavailableError,
    WeChatOperationError,
    WindowCaptureError,
    find_wechat_operation_error,
)
from .wechat_input import (
    _get_live_frontmost_pid,
    cleanup_turn_input_state,
    clear_routed_focused_text,
    focus_frontmost_window,
    invalidate_slps_focus,
    is_hid_lease_active,
    is_in_foreground_lease,
    is_live_wechat_pid,
    is_macos_screen_locked,
    is_routed_backend_available,
    passive_click_context,
    post_routed_click,
    post_routed_key,
    post_routed_scroll,
    require_foreground_session,
    target_window_context,
    type_routed_unicode_text,
)
from .wechat_vision import (
    MAIN_WINDOW_TITLES,
    MainWindowLayout,
    OCRTextBox,
    Rect,
    WindowSnapshot,
    _visual_text_units as _wx_vis_units,
    capture_window,
    compute_region_signature,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_main_wechat_window,
    find_search_popup_window,
    is_primary_text_box,
    max_vertical_shift_for_profile,
    ocr_region,
    signatures_match,
)

_ORIG_CGEVENT_POST = CGEventPost
_ORIG_CAPTURE_WINDOW = capture_window
_ORIG_FIND_MAIN_WECHAT_WINDOW = find_main_wechat_window
_ORIG_FIND_SEARCH_POPUP_WINDOW = find_search_popup_window
_ORIG_LIST_WECHAT_OVERLAY_WINDOWS = _wx_vis.list_wechat_overlay_windows

WECHAT_BUNDLE_ID = "com.tencent.xinWeChat"

# macOS virtual keycodes used across WeChat and NSOpenPanel shortcuts
KEY_A = 0
KEY_F = 3
KEY_G = 5
KEY_Z = 6
KEY_V = 9
KEY_W = 13
KEY_1 = 18
KEY_2 = 19
KEY_4 = 21
KEY_RETURN = 36
KEY_DELETE = 51
KEY_ESCAPE = 53

FILE_TRANSFER_NAMES = frozenset(
    {
        "file transfer",
        "file transter",  # 1x-display Apple Vision OCR sf->st ligature misread
        "文件传输助手",
        "檔案傳輸助手",
        "文件傳輸助手",
    }
)


def _clean_builtin_ocr_typo(title: str) -> str:
    if title.strip().casefold() == "file transter":
        return "File Transfer"
    return title

_BUILTIN_CHAT_ALIAS_GROUPS: tuple[frozenset[str], ...] = (
    FILE_TRANSFER_NAMES,
    frozenset({"wechat team", "weixin team", "微信团队", "微信團隊"}),
    frozenset({"wechat pay", "weixin pay", "微信支付"}),
    frozenset({"service notifications", "服务通知", "服務通知"}),
    frozenset(
        {
            "subscriptions",
            "subscription accounts",
            "订阅号",
            "订阅号消息",
            "訂閱號",
            "訂閱號消息",
        }
    ),
    frozenset({"wechat sports", "werun", "微信运动", "微信運動"}),
    frozenset({"tencent news", "腾讯新闻", "騰訊新聞"}),
)

_SEARCH_NO_RESULTS_RE = re.compile(
    r"^(?:"
    r"No\s+results?\s+found"
    r"|No\s+chat\s+history\s+related\s+to\b.*"
    r"|无结果|無結果|无相关结果|無相關結果|暂无相关结果|暫無相關結果"
    r"|(?:未|没有|沒有)找到相[关關](?:结果|結果|聊天[记記][录錄])"
    r"|找不到相[关關](?:結果|结果|聊天[记記][录錄])"
    r"|(?:暂无|暫無)[与與].*相[关關]的聊天[记記][录錄]"
    r")$",
    re.IGNORECASE,
)

_CANONICAL_SEARCH_SECTIONS: dict[str, str] = {
    "most used": "Most used",
    "最常使用": "Most used",
    "常用": "Most used",
    "contacts": "Contacts",
    "联系人": "Contacts",
    "聯絡人": "Contacts",
    "group chats": "Group Chats",
    "群聊": "Group Chats",
    "群組": "Group Chats",
    "群组": "Group Chats",
    "chat history": "Chat History",
    "聊天记录": "Chat History",
    "聊天記錄": "Chat History",
    "chat files": "Chat Files",
    "聊天文件": "Chat Files",
    "聊天室檔案": "Chat Files",
    "微信檔案": "Chat Files",
    "files": "Files",
    "文件": "Files",
    "檔案": "Files",
    "favorites": "Favorites",
    "收藏": "Favorites",
    "official accounts": "Official Accounts",
    "公众号": "Official Accounts",
    "公眾號": "Official Accounts",
    "官方賬號": "Official Accounts",
    "官方帳號": "Official Accounts",
    "subscriptions": "Subscriptions",
    "订阅号": "Subscriptions",
    "訂閱號": "Subscriptions",
    "service accounts": "Service Accounts",
    "服务号": "Service Accounts",
    "服務號": "Service Accounts",
    "服務賬號": "Service Accounts",
    "服務帳號": "Service Accounts",
    "channels": "Channels",
    "视频号": "Channels",
    "影音號": "Channels",
    "moments": "Moments",
    "朋友圈": "Moments",
    "articles": "Articles",
    "文章": "Articles",
    "features": "Features",
    "功能": "Features",
    "mini programs": "Mini Programs",
    "小程序": "Mini Programs",
    "小程式": "Mini Programs",
    "recently used mini programs": "Mini Programs",
    "最近使用的小程序": "Mini Programs",
    "最近使用的小程式": "Mini Programs",
    "recent searches": "Recent Searches",
    "最近搜索": "Recent Searches",
    "最近在搜": "Recent Searches",
    "最近搜尋": "Recent Searches",
    "最近在搜尋": "Recent Searches",
    "internet search results": "Internet search results",
    "网络查找": "Internet search results",
    "搜一搜": "Internet search results",
    "搜尋網路結果": "Internet search results",
    "more": "More",
    "更多": "More",
    "search results": "Search Results",
    "搜索结果": "Search Results",
    "搜尋結果": "Search Results",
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
    "微信號:",
    "微信號：",
    "[Chat History]",
    "［Chat History］",
    "[聊天记录]",
    "［聊天记录］",
    "[聊天記錄]",
    "［聊天記錄］",
    "Nickname:",
    "Nickname：",
    "昵称:",
    "昵称：",
    "暱稱:",
    "暱稱：",
)

_ELIDED_NARROW_TIME_RE = re.compile(
    r"^(?:\d{1,2}[:：./-]?|(?:Ye|To|Ju|Mo|Tu|We|Th|Fr|Sa|Su|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|昨|前|今|刚|星|周|上|下|凌|早|中|傍|晚)[a-z]*)(?:\.{2,3}|…)$",
    re.IGNORECASE,
)
_VIEW_ALL_RE = re.compile(
    r"^(?:(?:View|Show)\s+A[lI1]{2}(?:\b|\s*[（(])|(?:查看全部|展开全部|顯示全部|展開全部)(?:$|\s*[（(\d]))",
    re.IGNORECASE,
)
_TIME_LIKE_RE = WECHAT_TIME_LIKE_RE


@dataclass(frozen=True)
class ScreenTarget:
    """Clickable visual target with global macOS screen center coordinates."""

    screen_x: float
    screen_y: float
    local_rect: Rect
    text: str = ""
    emoji_edges: EmojiEdgeFlags = EmojiEdgeFlags()
    search_popup_id: int | None = None


_MAIN_WINDOW_CACHE_MAX_AGE_S = 0.25
_LAST_ACTIVATE_WAS_ALREADY_ACTIVE = False
_TURN_CACHE = threading.local()


@dataclass
class _MainWindowCacheEntry:
    pid: int
    snapshot: WindowSnapshot
    layout: MainWindowLayout
    captured_at: float
    capture_fn: Any
    layout_fn: Any
    find_win_fn: Any


def invalidate_main_window_cache() -> None:
    """Invalidate any cached main-window or search-popup snapshot for the current turn."""
    _TURN_CACHE.entry = None
    _TURN_CACHE.search_popup = None
    _TURN_CACHE.last_main_target = None


@contextmanager
def wechat_turn_cache() -> Iterator[None]:
    """
    Enable short-lived (`<=0.25s`) main-window snapshot + layout reuse within a
    single serialized MCP tool invocation, clearing immediately on synthetic
    input or context exit.
    """
    depth = int(getattr(_TURN_CACHE, "depth", 0))
    if depth == 0:
        _TURN_CACHE.entry = None
        _TURN_CACHE.search_popup = None
        _TURN_CACHE.last_main_target = None
    _TURN_CACHE.depth = depth + 1
    try:
        yield
    finally:
        new_depth = max(0, int(getattr(_TURN_CACHE, "depth", 1)) - 1)
        _TURN_CACHE.depth = new_depth
        if new_depth == 0:
            _TURN_CACHE.entry = None
            _TURN_CACHE.search_popup = None
            _TURN_CACHE.last_main_target = None
            cleanup_turn_input_state()


def is_wechat_green_rgb(r: int, g: int, b: int) -> bool:
    """Return True when an RGB pixel exhibits WeChat's active green fill dominance."""
    return (g - r) >= 35 and (g - b) >= 20


def count_wechat_green_in_rect(
    image_1x: Image.Image,
    rect: Rect,
    step_x: int = 2,
    step_y: int = 2,
) -> tuple[int, int]:
    """
    Crop `rect` (clamped to `image_1x` bounds) and return `(green_hits, total_sampled)`
    sampled on a `(step_x, step_y)` grid without copying the full window frame.
    """
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return (0, 0)
    clamped = rect.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x))
    y0 = max(0, int(clamped.y))
    x1 = min(w, int(clamped.right))
    y1 = min(h, int(clamped.bottom))
    if x1 <= x0 or y1 <= y0:
        return (0, 0)

    crop = image_1x.crop((x0, y0, x1, y1))
    if crop.mode != "RGB":
        crop = crop.convert("RGB")
    cw, ch = crop.size
    raw = crop.tobytes()
    stride = cw * 3
    sx_step = max(1, int(step_x))
    sy_step = max(1, int(step_y))

    green_hits = 0
    total = 0
    for y in range(0, ch, sy_step):
        roff = y * stride
        for x in range(0, cw, sx_step):
            off = roff + x * 3
            total += 1
            if (raw[off + 1] - raw[off]) >= 35 and (raw[off + 1] - raw[off + 2]) >= 20:
                green_hits += 1
    return (green_hits, total)


def find_bottom_action_box(
    boxes: list[OCRTextBox],
    labels: frozenset[str] | tuple[str, ...],
    min_y: float,
) -> OCRTextBox | None:
    """Return the lowest OCR box at `rect.y >= min_y` whose stripped lowercase text matches `labels`."""
    label_set = (
        labels
        if isinstance(labels, frozenset)
        else frozenset(lbl.lower() for lbl in labels)
    )
    candidates = [
        b
        for b in boxes
        if b.rect.y >= min_y and b.text.strip().lower() in label_set
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda b: b.rect.y)


_MENU_ICON_PREFIX_RE = re.compile(
    r"^(?:[^\w\s]{1,3}|[A-Za-z0-9]{1,2}|[\(\[（［]?[\u2e80-\u9fff\uf900-\ufaff]{1,2}[\)\]）］]?)\s+"
)
_MENU_LEADING_NOISE_CHARS = "…. \t"
_MENU_TRAILING_NOISE_CHARS = "….·•>›▸▹▶▷►»＞ \t"
_T = TypeVar("_T")


def matches_menu_label(text: str, labels: frozenset[str]) -> bool:
    """
    Match a context-menu OCR string against casefolded `labels`, stripping trailing
    ellipses (`'...'` / `'…'`), submenu disclosure chevrons (`'Open With..>'`), and
    leading 1x SVG icon glyphs (e.g. `'G Quote'`, `'C Edit'`).
    """
    cleaned = " ".join(
        text.lstrip(_MENU_LEADING_NOISE_CHARS)
        .rstrip(_MENU_TRAILING_NOISE_CHARS)
        .split()
    )
    if not cleaned:
        return False
    if cleaned.casefold() in labels:
        return True
    stripped_icon = " ".join(
        _MENU_ICON_PREFIX_RE.sub("", cleaned)
        .lstrip(_MENU_LEADING_NOISE_CHARS)
        .rstrip(_MENU_TRAILING_NOISE_CHARS)
        .split()
    )
    return bool(stripped_icon) and stripped_icon.casefold() in labels


_CJK_OR_AT_ADJ_SPACE_RE = re.compile(
    r"(?:(?<=[^\x00-\x7f])|(?<=@))\s+|\s+(?=[^\x00-\x7f]|@)"
)


def _fold_cjk_or_at_spaces(text: str) -> str:
    return _CJK_OR_AT_ADJ_SPACE_RE.sub(
        "", fold_middle_dots(normalize_cjk_script(text))
    ).casefold()


def is_same_chat_name(
    current_title: str | None,
    target_name: str,
    *,
    allow_file_transfer_alias: bool = True,
    current_edges: EmojiEdgeFlags | None = None,
    allow_cjk_drift: bool = False,
    allow_current_elided: bool = False,
    allow_cross_lookalike_peel: bool = False,
) -> bool:
    """
    Return True when `current_title` matches `target_name` case- and CJK-script-insensitively
    (optionally treating `'File Transfer'` and `'文件传输助手'` as equivalent, tolerating
    Vision OCR approximations/noise of color emoji runs, matching a full open header
    `current_title` against an elided sidebar `target_name`, and—when opted in for header/window
    verification—tolerating 1-char non-discriminator CJK OCR drift and narrow elided headers).
    """
    if current_title is None:
        return False
    cur_clean = current_title.strip()
    tgt_clean = target_name.strip()
    if not cur_clean or not tgt_clean:
        return False
    cur_fold = cur_clean.casefold()
    tgt_fold = tgt_clean.casefold()
    if cur_fold == tgt_fold:
        return True
    _, cur_elided, _ = split_elided_chat_title(cur_clean)
    tgt_pref, tgt_elided, tgt_org = split_elided_chat_title(tgt_clean)
    if not cur_elided and not tgt_elided:
        if _fold_cjk_or_at_spaces(cur_clean) == _fold_cjk_or_at_spaces(tgt_clean):
            return True
    if matches_emoji_ocr_chat_title(cur_clean, tgt_clean) or matches_emoji_ocr_chat_title(
        tgt_clean, cur_clean
    ):
        return True
    if matches_emoji_ocr_noise_stem(
        cur_clean,
        tgt_clean,
        cand_edges=current_edges,
        allow_cross_lookalike_peel=allow_cross_lookalike_peel,
    ):
        return True
    if not cur_elided and not tgt_elided and matches_latin_il_ocr_drift(
        cur_clean, tgt_clean, is_prefix=False
    ):
        return True
    if allow_cjk_drift and not cur_elided and not tgt_elided and matches_cjk_ocr_drift(
        cur_clean, tgt_clean, is_prefix=False, max_diffs=2
    ):
        return True
    eff_cjk_diffs = 2 if allow_cjk_drift else 1
    if tgt_elided and matches_elided_chat_prefix(
        cur_clean,
        tgt_pref,
        full_edges=current_edges,
        elided_org=tgt_org,
        max_cjk_diffs=eff_cjk_diffs,
    ):
        return True
    if matches_corrupted_elided_interior_emoji(
        cur_clean, tgt_clean, full_edges=current_edges
    ):
        return True
    if allow_current_elided and cur_elided and _row_matches_elided_request(
        cur_clean,
        tgt_clean,
        row_edges=current_edges,
        max_cjk_diffs=eff_cjk_diffs,
    ):
        return True
    return allow_file_transfer_alias and _is_same_builtin_chat_alias(
        cur_clean, tgt_clean
    )


def poll_until(
    probe_fn: Callable[[], _T | None],
    *,
    timeout: float,
    interval: float,
    sleep_first: bool = False,
) -> _T | None:
    """
    Poll `probe_fn()` until it returns a non-`None` value or `timeout` elapses.

    Bounds total iterations by `max_polls = max(2, int(timeout / max(0.01, interval)) + 2)`
    so unit tests that monkeypatch `time.sleep` to a no-op never busy-spin, while
    invoking `probe_fn()` directly so caller-module monkeypatches remain active.
    """
    eff_timeout = max(0.0, float(timeout))
    eff_interval = max(0.0, float(interval))
    max_polls = max(2, int(eff_timeout / max(0.01, eff_interval)) + 2)
    deadline = time.monotonic() + eff_timeout

    for attempt in range(max_polls):
        if sleep_first and eff_interval > 0.0:
            time.sleep(eff_interval)
        result = probe_fn()
        if result is not None:
            return result
        if time.monotonic() >= deadline:
            break
        if not sleep_first and attempt + 1 < max_polls and eff_interval > 0.0:
            time.sleep(eff_interval)
    return None


def ax_get(element: Any, attribute: str) -> Any:
    err, value = AXUIElementCopyAttributeValue(element, attribute, None)
    if err != 0:
        return None
    return value


def _get_running_wechat_pid(required: bool = False) -> int | None:
    """Return the running WeChat process PID, optionally raising if WeChat is not running."""
    apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(
        WECHAT_BUNDLE_ID
    )
    if not apps:
        if required:
            raise WeChatOperationError(
                "wechat_not_running",
                "WeChat is not running",
                hint="Launch WeChat for Mac and sign in before calling WeChat-MCP tools.",
            )
        return None
    return int(apps[0].processIdentifier())


_ORIG_GET_RUNNING_WECHAT_PID = _get_running_wechat_pid


def _resolve_search_revalidation_pid(
    *, required_when_live: bool = False
) -> int | None:
    """
    Resolve the WeChat PID for live search-popup revalidation inside an active
    foreground search lease, remaining hermetic under `pytest` unless the test
    explicitly monkeypatched `_get_running_wechat_pid`.
    """
    if not is_in_foreground_lease():
        return None
    in_pytest = "PYTEST_CURRENT_TEST" in os.environ
    pid_mocked = _get_running_wechat_pid is not _ORIG_GET_RUNNING_WECHAT_PID
    if in_pytest and not pid_mocked:
        return None
    pid = _get_running_wechat_pid(required=(required_when_live and not in_pytest))
    if pid is None or int(pid) <= 0:
        return None
    if pid_mocked or is_live_wechat_pid(int(pid)):
        return int(pid)
    return None


def _resolve_main_window_bounds(pid: int) -> Rect:
    if find_main_wechat_window is not _ORIG_FIND_MAIN_WECHAT_WINDOW:
        return find_main_wechat_window(pid)["bounds"]
    return _wx_vis.find_main_wechat_window(pid)["bounds"]


def _find_search_popup(
    pid: int, main_bounds: Rect, *, min_height: float = 85.0
) -> dict[str, Any] | None:
    if find_search_popup_window is not _ORIG_FIND_SEARCH_POPUP_WINDOW:
        if min_height == 85.0:
            return find_search_popup_window(pid, main_bounds)
        try:
            return find_search_popup_window(pid, main_bounds, min_height=min_height)
        except TypeError:
            return find_search_popup_window(pid, main_bounds)
    return _wx_vis.find_search_popup_window(pid, main_bounds, min_height=min_height)


def _list_search_overlays(
    pid: int, main_bounds: Rect, *, min_height: float = 40.0
) -> list[dict[str, Any]]:
    """
    Return all visible `layer > 0` WeChat global-search overlay windows (`>= 180 x min_height`),
    preserving both a `<550pt` collapsed floating top search bar (`y <= main_bounds.y + 14`)
    and a separate results dropdown (`y > main_bounds.y + 14`) when both coexist.
    """
    if (
        find_search_popup_window is not _ORIG_FIND_SEARCH_POPUP_WINDOW
        or _wx_vis.find_search_popup_window is not _ORIG_FIND_SEARCH_POPUP_WINDOW
    ):
        single = _find_search_popup(pid, main_bounds, min_height=min_height)
        if single is None or single["bounds"].height < min_height:
            return []
        return [single]
    return [
        win
        for win in _wx_vis.list_wechat_overlay_windows(
            pid,
            min_width=180.0,
            min_height=min_height,
            include_aux_layer0=False,
        )
        if int(win.get("layer", 0)) > 0
        and (
            main_bounds.x - 50.0
            <= win["bounds"].x
            <= main_bounds.x + main_bounds.width * 0.65
        )
    ]


def _find_collapsed_search_input_bar(
    overlays: Sequence[dict[str, Any]], main_bounds: Rect
) -> dict[str, Any] | None:
    top_bars = [w for w in overlays if w["bounds"].y <= main_bounds.y + 14.0]
    if not top_bars:
        return None
    return min(top_bars, key=lambda w: w["bounds"].height)


def _find_search_results_popup(
    pid: int,
    main_bounds: Rect,
    *,
    include_short_dropdown: bool = False,
) -> dict[str, Any] | None:
    """
    Locate WeChat's search results popover while excluding a standalone `<85pt`
    collapsed top input bar (`y <= main_bounds.y + 14.0`).
    """
    if not include_short_dropdown:
        if (
            find_search_popup_window is not _ORIG_FIND_SEARCH_POPUP_WINDOW
            or _wx_vis.find_search_popup_window is not _ORIG_FIND_SEARCH_POPUP_WINDOW
        ):
            return _find_search_popup(pid, main_bounds, min_height=85.0)
        candidates = _list_search_overlays(pid, main_bounds, min_height=85.0)
    else:
        candidates = [
            w
            for w in _list_search_overlays(pid, main_bounds, min_height=40.0)
            if w["bounds"].height >= 85.0 or w["bounds"].y > main_bounds.y + 14.0
        ]
    if not candidates:
        return None
    return max(candidates, key=lambda w: w["bounds"].width * w["bounds"].height)


def _is_pure_emoji_or_symbol_chat_name(*names: str) -> bool:
    """Return True only when every non-empty title has zero alphanumeric/CJK characters after stripping emoji."""
    checked = False
    for name in names:
        cleaned = (name or "").strip()
        if not cleaned:
            continue
        checked = True
        stripped = _EMOJI_GROUP_RE.sub("", cleaned).strip()
        if any(ch.isalnum() for ch in stripped):
            return False
    return checked


def _has_wechat_layer_overlay_at(
    pid: int,
    sx: float,
    sy: float,
    *,
    exclude_wids: set[int] | frozenset[int] = frozenset(),
) -> bool:
    if (
        "PYTEST_CURRENT_TEST" in os.environ
        and _wx_vis.list_wechat_overlay_windows is _ORIG_LIST_WECHAT_OVERLAY_WINDOWS
    ):
        return False
    for win in _wx_vis.list_wechat_overlay_windows(
        pid,
        min_width=40.0,
        min_height=24.0,
        include_aux_layer0=False,
        exclude_window_ids=exclude_wids,
    ):
        if int(win.get("layer", 0)) > 0 and win["bounds"].contains_point(sx, sy):
            return True
    return False


def _is_same_builtin_chat_alias(name_a: str, name_b: str) -> bool:
    a_fold = name_a.strip().casefold()
    b_fold = name_b.strip().casefold()
    if not a_fold or not b_fold:
        return False
    return any(
        a_fold in grp and b_fold in grp for grp in _BUILTIN_CHAT_ALIAS_GROUPS
    )


def _effective_chat_header_rect(layout: MainWindowLayout) -> Rect | None:
    """
    Return `layout.chat_header`, or fall back to the top header strip above
    `layout.chat_pane` for composer-less views (`Service Notifications`,
    `WeChat Pay`, `Subscriptions`, and menu-only Official Accounts).
    """
    if layout.chat_header is not None:
        return layout.chat_header
    if layout.chat_pane.width >= 120.0 and layout.sidebar_search_bar.height >= 24.0:
        return Rect(
            layout.chat_pane.x,
            0.0,
            layout.chat_pane.width,
            layout.sidebar_search_bar.height,
        )
    return None


def _matches_opened_chat_header(
    eff_raw_hdr: str,
    canon_hdr: str,
    hdr_edges: EmojiEdgeFlags,
    *expected_names: str,
) -> bool:
    candidates = tuple(
        dict.fromkeys(
            s.strip() for s in (eff_raw_hdr, canon_hdr) if s and s.strip()
        )
    )
    targets = tuple(
        dict.fromkeys(t.strip() for t in expected_names if t and t.strip())
    )
    if not candidates or not targets:
        return False
    for cur in candidates:
        cur_norm = _normalize_chat_title(cur) or cur
        _, cur_elided, _ = split_elided_chat_title(cur_norm)
        cur_compact = _script_compact_fold(cur_norm)
        for tgt in targets:
            if is_same_chat_name(
                cur,
                tgt,
                current_edges=hdr_edges,
                allow_cjk_drift=True,
                allow_current_elided=True,
                allow_cross_lookalike_peel=True,
            ):
                return True
            if _row_matches_elided_request(
                cur, tgt, row_edges=hdr_edges, max_cjk_diffs=2
            ):
                return True
            if matches_wecom_header_org_blur(cur, tgt):
                return True
            tgt_norm = _normalize_chat_title(tgt) or tgt
            if _is_same_builtin_chat_alias(cur_norm, tgt_norm):
                return True
            _, tgt_elided, _ = split_elided_chat_title(tgt_norm)
            tgt_compact = _script_compact_fold(tgt_norm)
            if (
                not cur_elided
                and not tgt_elided
                and len(tgt_compact) >= 3
                and cur_compact == tgt_compact
            ):
                return True
    return False


def _resolve_routed_wechat_pid() -> int | None:
    """
    Return the running WeChat PID when window-routed background event delivery is active,
    no `allow_hid_input=True` external system dialog lease is active, and `CGEventPost`
    has not been monkeypatched by unit tests.
    """
    if not is_routed_backend_available():
        return None
    if is_hid_lease_active():
        return None
    if CGEventPost is not _ORIG_CGEVENT_POST:
        return None
    pid = _get_running_wechat_pid(required=False)
    if pid is None or not is_live_wechat_pid(pid):
        return None
    return pid


def activate_wechat() -> int:
    """
    Return WeChat's PID without stealing frontmost focus (unhiding silently if WeChat was
    hidden via `Cmd+H`), activating WeChat only inside an active `require_foreground_session`
    lease or if background routing symbols are unavailable.
    """
    global _LAST_ACTIVATE_WAS_ALREADY_ACTIVE
    apps = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(
        WECHAT_BUNDLE_ID
    )
    if not apps:
        _LAST_ACTIVATE_WAS_ALREADY_ACTIVE = False
        raise WeChatOperationError(
            "wechat_not_running",
            "WeChat is not running",
            hint="Launch WeChat for Mac and sign in before calling WeChat-MCP tools.",
        )

    app = apps[0]
    pid = int(app.processIdentifier())
    if is_routed_backend_available() and not is_in_foreground_lease():
        is_hidden_fn = getattr(app, "isHidden", None)
        if callable(is_hidden_fn) and bool(is_hidden_fn()):
            unhide_fn = getattr(app, "unhide", None)
            if callable(unhide_fn):
                unhide_fn()
                time.sleep(0.08)
        _LAST_ACTIVATE_WAS_ALREADY_ACTIVE = True
        logger.debug("Resolved WeChat in background without activation (pid=%s)", pid)
        return pid

    is_active_fn = getattr(app, "isActive", None)
    was_active = bool(is_active_fn()) if callable(is_active_fn) else False
    app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps)
    _LAST_ACTIVATE_WAS_ALREADY_ACTIVE = was_active
    if was_active:
        logger.debug(
            "WeChat already active (bundle_id=%s, pid=%s)", WECHAT_BUNDLE_ID, pid
        )
    else:
        logger.info("Activated WeChat (bundle_id=%s, pid=%s)", WECHAT_BUNDLE_ID, pid)
    return pid


def get_or_capture_main_window(
    *,
    post_activate_sleep: float = 0.0,
    activate_fn: Callable[[], int] | None = None,
    find_window_fn: Callable[[int], dict[str, Any]] | None = None,
    capture_fn: Callable[[dict[str, Any]], WindowSnapshot] | None = None,
    layout_fn: Callable[[Image.Image], MainWindowLayout] | None = None,
) -> tuple[int, WindowSnapshot, MainWindowLayout]:
    """
    Activate WeChat and capture `(pid, snapshot, layout)` for the main window,
    reusing an unmutated snapshot within `wechat_turn_cache()` if captured
    within the last `0.25s` by the identical capture/layout functions.
    """
    eff_activate = activate_fn or activate_wechat
    eff_find_win = find_window_fn or find_main_wechat_window
    eff_capture = capture_fn or capture_window
    eff_layout = layout_fn or detect_main_window_layout

    in_turn = int(getattr(_TURN_CACHE, "depth", 0)) > 0
    if in_turn:
        cached: _MainWindowCacheEntry | None = getattr(_TURN_CACHE, "entry", None)
        if (
            cached is not None
            and (time.monotonic() - cached.captured_at) <= _MAIN_WINDOW_CACHE_MAX_AGE_S
            and cached.capture_fn is eff_capture
            and cached.layout_fn is eff_layout
            and cached.find_win_fn is eff_find_win
        ):
            return cached.pid, cached.snapshot, cached.layout

    pid = eff_activate()
    was_already_active = (
        _LAST_ACTIVATE_WAS_ALREADY_ACTIVE if eff_activate is activate_wechat else False
    )
    if post_activate_sleep > 0.0 and not was_already_active:
        time.sleep(post_activate_sleep)

    main_win = eff_find_win(pid)
    snapshot = eff_capture(main_win)
    layout = eff_layout(snapshot.image_1x)
    _TURN_CACHE.last_main_target = (pid, snapshot.window_id)
    if in_turn:
        _TURN_CACHE.entry = _MainWindowCacheEntry(
            pid=pid,
            snapshot=snapshot,
            layout=layout,
            captured_at=time.monotonic(),
            capture_fn=eff_capture,
            layout_fn=eff_layout,
            find_win_fn=eff_find_win,
        )
    return pid, snapshot, layout


def get_wechat_ax_app() -> Any:
    """
    Activate WeChat and return its top-level AXUIElement application handle
    (used for OS-level AXMenuBar and top-level AXWindow focus/raise).
    """
    pid = activate_wechat()
    return AXUIElementCreateApplication(pid)


def _join_adjacent_text(left_text: str, right_text: str, gap_pt: float) -> str:
    if not left_text:
        return right_text
    if not right_text:
        return left_text
    l_ch, r_ch = left_text[-1], right_text[0]
    if l_ch.isalnum() and r_ch.isalnum():
        if l_ch.isascii() and r_ch.isascii() and gap_pt >= 3.0:
            return f"{left_text} {right_text}"
        if l_ch.isascii() != r_ch.isascii() and gap_pt >= 3.5:
            return f"{left_text} {right_text}"
    return f"{left_text}{right_text}"


_HEADER_TRAILING_COUNT_RE = re.compile(r"\s*[（(]\s*(\d+)\s*[)）]$")
_STANDALONE_HEADER_COUNT_RE = re.compile(r"^[（(]\s*(\d+)\s*[)）]$")


def _find_header_blank_split_x(
    image_1x: Image.Image,
    region: Rect,
    min_rel_x: float,
    max_rel_x: float,
) -> float | None:
    """Find the midpoint of the widest vertical blank column run inside `[x + min_rel_x, x + max_rel_x]`."""
    w, h = image_1x.size
    clamped = region.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x + min_rel_x))
    x1 = min(w, int(clamped.x + max_rel_x))
    y0 = max(0, int(clamped.y))
    y1 = min(h, int(clamped.bottom))
    span_h = y1 - y0
    if x1 - x0 < 12 or span_h < 8:
        return None
    pad_top = min(7, max(0, (span_h - 6) // 4)) if span_h >= 16 else 0
    pad_bot = min(5, max(0, (span_h - 6) // 5)) if span_h >= 16 else 0
    sy0 = y0 + pad_top
    sy1 = max(sy0 + 4, y1 - pad_bot)
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return None
    rs = sorted(px[sx, sy0][0] for sx in range(x0, x1, max(1, (x1 - x0) // 16)))
    gs = sorted(px[sx, sy0][1] for sx in range(x0, x1, max(1, (x1 - x0) // 16)))
    bs = sorted(px[sx, sy0][2] for sx in range(x0, x1, max(1, (x1 - x0) // 16)))
    if not rs:
        return None
    mid = len(rs) // 2
    bg_r, bg_g, bg_b = rs[mid], gs[mid], bs[mid]

    best_run: tuple[int, int] | None = None
    run_start: int | None = None
    for x in range(x0, x1):
        has_ink = any(
            max(abs(px[x, y][0] - bg_r), abs(px[x, y][1] - bg_g), abs(px[x, y][2] - bg_b)) >= 18
            for y in range(sy0, sy1)
        )
        if not has_ink:
            if run_start is None:
                run_start = x
        else:
            if run_start is not None and (x - run_start) >= 3:
                if best_run is None or (x - run_start) > (best_run[1] - best_run[0]):
                    best_run = (run_start, x)
            run_start = None
    if run_start is not None and (x1 - run_start) >= 3:
        if best_run is None or (x1 - run_start) > (best_run[1] - best_run[0]):
            best_run = (run_start, x1)
    if best_run is None:
        return None
    return (best_run[0] + best_run[1]) * 0.5


def _join_overlapping_or_adjacent_header_text(
    left_text: str, right_text: str, gap_pt: float
) -> str:
    if not left_text:
        return right_text
    if not right_text:
        return left_text
    if gap_pt >= -2.0:
        return _join_adjacent_text(left_text, right_text, gap_pt)

    lt = left_text.rstrip()
    rt = right_text.lstrip()
    max_ov = min(len(lt), len(rt))
    for k in range(max_ov, 1, -1):
        if lt[-k:].casefold() == rt[:k].casefold():
            return f"{lt}{rt[k:]}"
    l_words = lt.split(" ")
    r_words = rt.split(" ")
    max_w = min(len(l_words), len(r_words))
    for kw in range(max_w, 0, -1):
        if [w.casefold() for w in l_words[-kw:]] == [w.casefold() for w in r_words[:kw]]:
            tail_rest = " ".join(r_words[kw:])
            return f"{lt} {tail_rest}".rstrip() if tail_rest else lt
    return _join_adjacent_text(left_text, right_text, 0.0)


def _ocr_header_title_region(
    snapshot: WindowSnapshot, title_region: Rect, right_cutoff: float
) -> list[OCRTextBox]:
    if title_region.width <= 620.0:
        return ocr_region(snapshot, title_region)
    cropped_rect, raw_ink_right = _wx_vis.find_horizontal_ink_bounds(
        snapshot.image_1x, title_region, max_width=620.0
    )
    if raw_ink_right <= title_region.x + 600.0:
        return ocr_region(snapshot, cropped_rect)

    span_right = min(right_cutoff, raw_ink_right + 28.0)
    tile_w = 560.0
    overlap = 64.0
    merged: list[OCRTextBox] = []
    cur_x = title_region.x
    for _ in range(3):
        if cur_x >= span_right - 8.0:
            break
        rem_w = span_right - cur_x
        if rem_w <= tile_w:
            tile_rect = Rect(cur_x, title_region.y, rem_w, title_region.height)
            next_x = span_right
        else:
            split_x = _find_header_blank_split_x(
                snapshot.image_1x,
                Rect(cur_x, title_region.y, rem_w, title_region.height),
                360.0,
                tile_w,
            )
            if split_x is not None and split_x > cur_x + 120.0:
                tile_rect = Rect(
                    cur_x, title_region.y, split_x - cur_x, title_region.height
                )
                next_x = split_x
            else:
                tile_rect = Rect(cur_x, title_region.y, tile_w, title_region.height)
                next_x = cur_x + (tile_w - overlap)
        t_boxes = ocr_region(snapshot, tile_rect)
        for tb in t_boxes:
            dup = False
            for idx_p, pb in enumerate(merged):
                h_inter = min(pb.rect.right, tb.rect.right) - max(pb.rect.x, tb.rect.x)
                v_inter = min(pb.rect.bottom, tb.rect.bottom) - max(
                    pb.rect.y, tb.rect.y
                )
                min_w = max(1.0, min(pb.rect.width, tb.rect.width))
                min_h = max(1.0, min(pb.rect.height, tb.rect.height))
                if h_inter / min_w >= 0.45 and v_inter / min_h >= 0.35:
                    # Only treat `tb` as a duplicate when it does not extend meaningfully
                    # further right with new trailing words or member count `(N)`.
                    if tb.rect.x >= pb.rect.x - 4.0 and tb.rect.right <= pb.rect.right + 8.0:
                        dup = True
                        break
                    if pb.rect.x >= tb.rect.x - 4.0 and pb.rect.right <= tb.rect.right + 8.0:
                        merged[idx_p] = tb
                        dup = True
                        break
            if not dup:
                merged.append(tb)
        cur_x = next_x
    merged.sort(key=lambda b: (b.rect.y, b.rect.x))
    return merged


def extract_chat_title_count_and_edges_from_header(
    snapshot: WindowSnapshot, chat_header: Rect
) -> tuple[str | None, int | None, str | None, EmojiEdgeFlags]:
    """
    Extract `(canonical_title, trailing_member_count, raw_normalized_title, emoji_edges)`
    from `chat_header` in a single OCR pass while excluding right-aligned action icons.
    """
    right_pad = min(135.0, max(46.0, chat_header.width * 0.24))
    right_cutoff = max(chat_header.x + 40.0, chat_header.right - right_pad)
    title_region = Rect(
        x=chat_header.x + 6.0,
        y=chat_header.y + 2.0,
        width=right_cutoff - (chat_header.x + 6.0),
        height=max(10.0, chat_header.height - 4.0),
    )
    boxes = _ocr_header_title_region(snapshot, title_region, right_cutoff)
    bright_boxes = [
        b
        for b in boxes
        if is_primary_text_box(
            snapshot.image_1x, b.rect, dark_min_bright=170, light_max_dark=120
        )
        and b.rect.x < right_cutoff
    ]
    if not bright_boxes:
        return (None, None, None, EmojiEdgeFlags())

    bright_boxes.sort(key=lambda b: b.rect.x)
    first = bright_boxes[0]
    base_cy = first.rect.center[1]
    combined_text = first.text
    x0 = first.rect.x
    y0 = first.rect.y
    prev_right = first.rect.right
    y1 = first.rect.bottom

    for box in bright_boxes[1:]:
        cy = box.rect.center[1]
        gap = box.rect.x - prev_right
        if abs(cy - base_cy) > 12.0 or gap > 36.0:
            break
        combined_text = _join_overlapping_or_adjacent_header_text(
            combined_text, box.text, gap
        )
        x0 = min(x0, box.rect.x)
        y0 = min(y0, box.rect.y)
        prev_right = max(prev_right, box.rect.right)
        y1 = max(y1, box.rect.bottom)

    count: int | None = None
    matched_side_count = False
    title_right = prev_right
    for box in sorted(boxes, key=lambda b: b.rect.x):
        if (
            box.rect.x >= right_cutoff
            or abs(box.rect.center[1] - base_cy) > 12.0
            or not (-2.0 <= (box.rect.x - prev_right) <= 28.0)
        ):
            continue
        m_side = _STANDALONE_HEADER_COUNT_RE.match(box.text.strip())
        if m_side is not None:
            count = int(m_side.group(1))
            matched_side_count = True
            break

    raw_trimmed = combined_text.strip()
    if not matched_side_count:
        m_cnt = _HEADER_TRAILING_COUNT_RE.search(raw_trimmed)
        if m_cnt is not None:
            count = int(m_cnt.group(1))
            if len(raw_trimmed) > 0:
                frac = _wx_vis_units(raw_trimmed[: m_cnt.start()]) / max(
                    1.0, _wx_vis_units(raw_trimmed)
                )
                title_right = max(x0 + 8.0, x0 + (prev_right - x0) * frac)

    raw_normalized = (
        raw_trimmed if matched_side_count else _normalize_chat_title(raw_trimmed)
    )
    if not raw_normalized:
        return (None, count, None, EmojiEdgeFlags())

    title_rect = Rect(x0, y0, max(8.0, title_right - x0), max(8.0, y1 - y0))
    edges = detect_title_edge_emoji_pixels(
        snapshot.image_1x,
        title_rect,
        col_min_x=chat_header.x + 6.0,
        col_max_x=right_cutoff,
    )
    canonical = canonicalize_chat_title(raw_normalized, edges=edges)
    return (canonical or raw_normalized, count, raw_normalized, edges)


def extract_chat_title_and_count_from_header(
    snapshot: WindowSnapshot, chat_header: Rect
) -> tuple[str | None, int | None]:
    """
    Extract `(normalized_title, trailing_member_count)` from `chat_header` in a single
    OCR pass while excluding right-aligned header action icons (`...`, call buttons).
    """
    title, count, _, _ = extract_chat_title_count_and_edges_from_header(
        snapshot, chat_header
    )
    return (title, count)


def extract_chat_title_from_header(
    snapshot: WindowSnapshot, chat_header: Rect
) -> str | None:
    """
    Extract the active chat title from the chat header region while excluding
    right-aligned header action icons ('...', add member, voice/video buttons).
    """
    title, _ = extract_chat_title_and_count_from_header(snapshot, chat_header)
    return title


def _detect_chat_header_history_control(
    image_1x: Image.Image, chat_header: Rect
) -> tuple[float, float, int, int] | None:
    """
    Internal helper returning `(bubble_cx, bubble_cy, bubble_x0, chevron_x1)` for
    WeChat 4.x's top-right `[💬...] ⌄` chat-history control inside `chat_header`.
    """
    w, h = image_1x.size
    if w <= 16 or h <= 16 or chat_header.width < 120.0 or chat_header.height < 24.0:
        return None

    clamped = chat_header.clamp(float(w), float(h))
    scan_w = min(168.0, max(72.0, clamped.width - 36.0))
    x0 = max(0, int(clamped.right - scan_w))
    x1 = min(w, int(clamped.right) - 12)
    y0 = max(0, int(clamped.y) + 11)
    y1 = min(h, int(clamped.bottom) - 10)
    if x1 - x0 < 28 or y1 - y0 < 12:
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return None

    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    for sx in range(x0, x1, max(1, (x1 - x0) // 20)):
        for sy in (y0, y1 - 1):
            r, g, b = px[sx, sy]
            rs.append(r)
            gs.append(g)
            bs.append(b)
    if not rs:
        return None
    mid = len(rs) // 2
    bg_r = sorted(rs)[mid]
    bg_g = sorted(gs)[mid]
    bg_b = sorted(bs)[mid]

    cols: list[tuple[int, int, int, int]] = []
    for x in range(x0, x1):
        ys = [
            y
            for y in range(y0, y1)
            if max(
                abs(px[x, y][0] - bg_r),
                abs(px[x, y][1] - bg_g),
                abs(px[x, y][2] - bg_b),
            )
            >= 26
            and (max(px[x, y]) - min(px[x, y])) <= 45
        ]
        if ys:
            cols.append((x, min(ys), max(ys), len(ys)))

    if len(cols) < 2:
        return None

    spans: list[list[tuple[int, int, int, int]]] = [[cols[0]]]
    for col in cols[1:]:
        if col[0] - spans[-1][-1][0] <= 1:
            spans[-1].append(col)
        else:
            spans.append([col])

    for idx in range(len(spans) - 2, -1, -1):
        b_sp = spans[idx]
        c_sp = spans[idx + 1]
        bx0, bx1 = b_sp[0][0], b_sp[-1][0]
        if idx > 0 and (bx0 - spans[idx - 1][-1][0] - 1) < 8:
            continue
        cx0, cx1 = c_sp[0][0], c_sp[-1][0]
        gap = cx0 - bx1 - 1
        if not (4 <= gap <= 13):
            continue
        bw = bx1 - bx0 + 1
        by0 = min(c[1] for c in b_sp)
        by1 = max(c[2] for c in b_sp)
        bh = by1 - by0 + 1
        bhits = sum(c[3] for c in b_sp)
        cw = cx1 - cx0 + 1
        cy0 = min(c[1] for c in c_sp)
        cy1 = max(c[2] for c in c_sp)
        ch = cy1 - cy0 + 1
        chits = sum(c[3] for c in c_sp)
        if not (13 <= bw <= 25 and 11 <= bh <= 23 and 36 <= bhits <= 240):
            continue
        if not (0.70 <= (bw / float(bh)) <= 1.60):
            continue
        inner_cols = [c for c in b_sp if bx0 + 2 <= c[0] <= bx1 - 2 and c[3] >= 2]
        if len(inner_cols) < max(6, int((bw - 4) * 0.75)):
            continue
        if not (4 <= cw <= 10 and 2 <= ch <= 8 and 5 <= chits <= 38 and ch <= bh * 0.58):
            continue
        b_cy = (by0 + by1) * 0.5
        c_cy = (cy0 + cy1) * 0.5
        if abs(c_cy - b_cy) > 6.0:
            continue
        is_rightmost_slot = (idx + 1 == len(spans) - 1) and (cx1 >= clamped.right - 54.0)
        has_right_icons = (
            (idx + 1 < len(spans) - 1)
            and (10 <= (spans[idx + 2][0][0] - cx1 - 1) <= 36)
            and (clamped.right - 140.0 <= cx1 <= clamped.right - 46.0)
        )
        if is_rightmost_slot or has_right_icons:
            return ((bx0 + bx1) * 0.5, b_cy, bx0, cx1)

    return None


def detect_chat_header_history_button(
    image_1x: Image.Image, chat_header: Rect
) -> tuple[float, float] | None:
    """
    Detect the window-local center `(cx, cy)` of WeChat 4.x's top-right `[💬...]`
    chat-history speech-bubble icon (paired with a trailing `⌄` chevron `4..13pt`
    to its right) inside `chat_header` across Dark and Light Mode.

    Supports 3-slot contact/group headers (`[💬...] ⌄` + call + `...`), 2-slot
    headers (`[💬...] ⌄` + `...`), and 1-slot drawerless built-in headers such as
    `File Transfer` (`[💬...] ⌄` alone).
    """
    ctrl = _detect_chat_header_history_control(image_1x, chat_header)
    return (ctrl[0], ctrl[1]) if ctrl is not None else None


def detect_chat_header_more_button(
    image_1x: Image.Image, chat_header: Rect
) -> tuple[float, float] | None:
    """
    Detect the window-local center `(cx, cy)` of the top-right `...` (Chat Info)
    three-dot icon inside `chat_header`, returning `None` when the header has no
    `...` icon (e.g. `File Transfer`, `WeChat Team`, or service notification views).
    """
    w, h = image_1x.size
    if w <= 16 or h <= 16 or chat_header.width < 48.0 or chat_header.height < 20.0:
        return None

    clamped = chat_header.clamp(float(w), float(h))
    scan_w = min(96.0, max(36.0, clamped.width * 0.42))
    x0 = max(0, int(clamped.right - scan_w))
    x1 = min(w, int(clamped.right) - 6)
    y0 = max(0, int(clamped.y) + 8)
    y1 = min(h, int(clamped.bottom) - 8)
    if x1 - x0 < 12 or y1 - y0 < 8:
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return None

    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    for sx in range(x0, x1, max(1, (x1 - x0) // 16)):
        for sy in (y0, y1 - 1):
            r, g, b = px[sx, sy]
            rs.append(r)
            gs.append(g)
            bs.append(b)
    if not rs:
        return None
    rs.sort()
    gs.sort()
    bs.sort()
    mid = len(rs) // 2
    bg_r, bg_g, bg_b = rs[mid], gs[mid], bs[mid]

    active_cols: list[tuple[int, float, int]] = []
    for x in range(x0, x1):
        hits = 0
        sum_y = 0.0
        for y in range(y0, y1):
            r, g, b = px[x, y]
            if (
                max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 28
                and (max(r, g, b) - min(r, g, b)) <= 45
            ):
                hits += 1
                sum_y += y
        if hits >= 2:
            active_cols.append((x, sum_y / hits, hits))

    if not active_cols:
        return None

    # Group foreground columns across the ~3-6pt gaps between the three '...' dots.
    clusters: list[list[tuple[int, float, int]]] = [[active_cols[0]]]
    for col in active_cols[1:]:
        if col[0] - clusters[-1][-1][0] <= 7:
            clusters[-1].append(col)
        else:
            clusters.append([col])

    min_cx = (
        clamped.right - 52.0
        if clamped.width >= 100.0
        else clamped.x + clamped.width * 0.45
    )
    hist_ctrl = _detect_chat_header_history_control(image_1x, chat_header)
    for cluster in reversed(clusters):
        c_x0, c_x1 = cluster[0][0], cluster[-1][0]
        span_w = c_x1 - c_x0 + 1
        total_hits = sum(c[2] for c in cluster)
        # Exclude both the `[💬...]` speech bubble and its trailing `⌄` chevron
        # (including merged clusters when `gap <= 6`) so drawerless `[💬...] ⌄`
        # headers never masquerade as `...`.
        if (
            hist_ctrl is not None
            and c_x0 <= hist_ctrl[3] + 1
            and c_x1 >= hist_ctrl[2] - 1
        ):
            continue
        if 6 <= span_w <= 34 and total_hits >= 4:
            cx = sum(c[0] * c[2] for c in cluster) / total_hits
            cy = sum(c[1] * c[2] for c in cluster) / total_hits
            if cx >= min_cx:
                return (float(cx), float(cy))

    return None


def locate_chat_header_more_button(
    image_1x: Image.Image, chat_header: Rect
) -> tuple[float, float]:
    """
    Locate the window-local center `(cx, cy)` of the top-right `...` (Chat Info)
    button inside `chat_header`, falling back to the standard right-edge slot.
    """
    detected = detect_chat_header_more_button(image_1x, chat_header)
    if detected is not None:
        return detected
    fallback_x = max(chat_header.x + 16.0, chat_header.right - 26.0)
    fallback_y = chat_header.center[1]
    return (fallback_x, fallback_y)


def get_current_chat_name() -> str | None:
    """Return the display name of the currently open chat via header OCR."""
    _, snapshot, layout = get_or_capture_main_window(post_activate_sleep=0.1)
    if layout.chat_header is None:
        logger.info("No chat header detected in WeChat main window")
        return None

    title = extract_chat_title_from_header(snapshot, layout.chat_header)
    if title is None:
        logger.warning("Could not locate current chat title via header OCR")
    return title


_ORIG_GET_CURRENT_CHAT_NAME = get_current_chat_name


def can_reuse_open_chat(
    target_name: str,
    *,
    allow_file_transfer_alias: bool = True,
    get_current_fn: Callable[[], str | None] | None = None,
) -> tuple[bool, str | None]:
    """
    Check whether the currently open chat matches `target_name` and is safe to reuse
    without bypassing sibling-group disambiguation in the visible sidebar.
    """
    cleaned = target_name.strip()
    if not cleaned or is_sidebar_aggregator_name(cleaned):
        return (False, None)
    _, req_is_elided, _ = split_elided_chat_title(cleaned)
    eff_get_cur = get_current_fn or get_current_chat_name
    if eff_get_cur is not _ORIG_GET_CURRENT_CHAT_NAME:
        cur = eff_get_cur()
        if (
            cur is not None
            and not is_sidebar_aggregator_name(cur)
            and (
                is_same_chat_name(
                    cur,
                    cleaned,
                    allow_file_transfer_alias=allow_file_transfer_alias,
                    allow_cjk_drift=req_is_elided,
                    allow_current_elided=False,
                )
                or matches_wecom_header_org_blur(cur, cleaned)
            )
        ):
            return (True, canonicalize_chat_title(cur, requested_name=cleaned) or cur)
        return (False, cur)

    _, snapshot, layout = get_or_capture_main_window(post_activate_sleep=0.1)
    if layout.chat_header is None:
        return (False, None)
    canon_hdr, _, raw_hdr, hdr_edges = extract_chat_title_count_and_edges_from_header(
        snapshot, layout.chat_header
    )
    if raw_hdr is None and canon_hdr is None:
        return (False, None)

    eff_raw = raw_hdr or canon_hdr or ""
    if is_sidebar_aggregator_name(eff_raw):
        return (False, canon_hdr)
    matched = (
        is_same_chat_name(
            eff_raw,
            cleaned,
            allow_file_transfer_alias=allow_file_transfer_alias,
            current_edges=hdr_edges,
            allow_cjk_drift=req_is_elided,
            allow_current_elided=False,
        )
        or (
            canon_hdr is not None
            and is_same_chat_name(
                canon_hdr,
                cleaned,
                allow_file_transfer_alias=allow_file_transfer_alias,
                current_edges=hdr_edges,
                allow_cjk_drift=req_is_elided,
                allow_current_elided=False,
            )
        )
        or matches_wecom_header_org_blur(eff_raw, cleaned)
        or (
            canon_hdr is not None
            and matches_wecom_header_org_blur(canon_hdr, cleaned)
        )
    )
    if not matched:
        return (False, canon_hdr)

    norm_req = _normalize_chat_title(cleaned) or cleaned
    is_p1_exact = (
        not split_elided_chat_title(norm_req)[1]
        and (
            _fold_cjk_or_at_spaces(eff_raw) == _fold_cjk_or_at_spaces(norm_req)
            or (
                allow_file_transfer_alias
                and _is_same_builtin_chat_alias(eff_raw, norm_req)
            )
        )
    )
    if not is_p1_exact and layout.sidebar_list.width >= 110.0:
        try:
            from .list_recent_chats_utils import extract_sidebar_chat_rows

            sb_rows = extract_sidebar_chat_rows(
                snapshot, layout.sidebar_list, ocr_fn=ocr_region, detect_badges=False
            )
            sb_matches = [
                r
                for r in sb_rows
                if not getattr(r, "is_non_chat_folder", False)
                and (
                    is_same_chat_name(
                        r.raw_ocr_title or r.chat_name,
                        cleaned,
                        allow_file_transfer_alias=allow_file_transfer_alias,
                        current_edges=r.emoji_edges,
                        allow_cjk_drift=req_is_elided,
                    )
                    or _row_matches_elided_request(
                        r.raw_ocr_title or r.chat_name,
                        cleaned,
                        row_edges=r.emoji_edges,
                    )
                )
            ]
            if len(sb_matches) >= 2:
                return (False, canon_hdr)
        except Exception:  # noqa: BLE001
            pass

    resolved = canonicalize_chat_title(
        _clean_builtin_ocr_typo(eff_raw), requested_name=cleaned, edges=hdr_edges
    )
    return (True, _clean_builtin_ocr_typo(resolved or canon_hdr or ""))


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


def _elided_stem_key(title: str) -> str | None:
    """Return normalized compact prefix key when `title` ends with an ellipsis, else None."""
    pref, is_el, org = split_elided_chat_title(_normalize_chat_title(title))
    if not is_el or not pref:
        return None
    return _script_compact_fold(f"{pref}@{org}" if org else pref)


def search_query_for_chat_name(chat_name: str) -> str:
    """Strip trailing narrow-column ellipsis before pasting `chat_name` into WeChat `Cmd+F`."""
    cleaned = chat_name.strip()
    pref, is_el, _org = split_elided_chat_title(cleaned)
    if is_el and len(re.sub(r"\s+", "", pref)) >= 2:
        return pref
    return cleaned


_SUBVIEW_CHEVRON_PREFIX_RE = re.compile(r"^[<‹＜«〈《←⟨❮くㄑ>›＞»〉》\s]+")
_SUBVIEW_OCR_DROPPED_ALIASES = frozenset({"折群聊", "折叠群", "收纳群组", "收纳群聊"})


def _matches_subview_header_title(text: str) -> bool:
    if is_sidebar_subview_folder_name(text):
        return True
    folded = _script_compact_fold(text)
    if folded in _SUBVIEW_OCR_DROPPED_ALIASES:
        return True
    pref, is_el, _ = split_elided_chat_title(text)
    if is_el and pref:
        p_fold = _script_compact_fold(pref)
        cjk_n = sum(1 for ch in p_fold if ord(ch) > 127)
        if len(p_fold) >= 6 or cjk_n >= 3:
            for folder_name in SIDEBAR_SUBVIEW_FOLDER_NAMES:
                if _script_compact_fold(folder_name).startswith(p_fold):
                    return True
    return False


def _sidebar_search_bar_needs_subview_ocr(
    image_1x: Image.Image | None, sb_bar: Rect
) -> bool:
    """
    Zero-OCR pixel gate returning True only when `sidebar_search_bar` lacks WeChat's
    normal search pill fill band and carries primary header contrast (`< Minimized Groups`).
    """
    if image_1x is None or sb_bar.width < 110.0 or sb_bar.height < 24.0:
        return False
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return False
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return False

    clamped = sb_bar.clamp(float(w), float(h))
    if clamped.width < 110.0 or clamped.height < 24.0:
        return False

    corner_pts = (
        (min(w - 1, max(0, int(clamped.x + 5))), min(h - 1, max(0, int(clamped.y + 5)))),
        (
            min(w - 1, max(0, int(clamped.x + 5))),
            min(h - 1, max(0, int(clamped.bottom - 5))),
        ),
        (
            min(w - 1, max(0, int(clamped.right - 5))),
            min(h - 1, max(0, int(clamped.y + 5))),
        ),
    )
    mrs = sorted(px[cx, cy][0] for cx, cy in corner_pts)
    mgs = sorted(px[cx, cy][1] for cx, cy in corner_pts)
    mbs = sorted(px[cx, cy][2] for cx, cy in corner_pts)
    mr, mg, mb = mrs[1], mgs[1], mbs[1]

    # Sample glyph-free upper and lower inner search-pill padding bands (`y ~ 17, 38`).
    band_x0 = max(0, int(clamped.x + 18.0))
    band_x1 = min(w, int(max(clamped.x + 36.0, clamped.right - 54.0)))
    band_ys = (
        min(h - 1, max(0, int(round(clamped.y + clamped.height * 0.33)))),
        min(h - 1, max(0, int(round(clamped.y + clamped.height * 0.73)))),
    )
    pill_hits = 0
    pill_total = 0
    for by in band_ys:
        for bx in range(band_x0, band_x1, 3):
            pill_total += 1
            r, g, b = px[bx, by]
            d = max(abs(r - mr), abs(g - mg), abs(b - mb))
            if 5 <= d <= 38:
                pill_hits += 1
    if pill_total >= 6 and (pill_hits / pill_total) >= 0.65:
        return False

    lx0 = max(0, int(clamped.x + 8.0))
    lx1 = min(w, int(min(clamped.right - 12.0, clamped.x + 155.0)))
    ly0 = max(0, int(clamped.y + 10.0))
    ly1 = min(h, int(clamped.bottom - 10.0))
    max_left_c = 0
    for ly in range(ly0, ly1, 2):
        for lx in range(lx0, lx1, 2):
            r, g, b = px[lx, ly]
            d = max(abs(r - mr), abs(g - mg), abs(b - mb))
            if d > max_left_c:
                max_left_c = d
                if max_left_c >= 72:
                    return True
    return False


def detect_sidebar_subview(
    snapshot: WindowSnapshot,
    sb_bar: Rect,
    *,
    ocr_fn: Callable[..., list[OCRTextBox]] | None = None,
) -> tuple[str, tuple[float, float]] | None:
    """
    Detect when WeChat's left sidebar is trapped inside a sub-view such as
    `< Minimized Groups` (`< 折叠的群聊`), returning `(folder_title, back_button_local_xy)`.
    """
    if not _sidebar_search_bar_needs_subview_ocr(snapshot.image_1x, sb_bar):
        return None
    eff_ocr = ocr_fn if ocr_fn is not None else ocr_region
    boxes = [
        b
        for b in eff_ocr(snapshot, sb_bar)
        if (
            sb_bar.x - 2.0 <= b.rect.x
            and b.rect.right <= sb_bar.right + 8.0
            and sb_bar.y - 2.0 <= b.rect.center[1] <= sb_bar.bottom + 2.0
        )
    ]
    if not boxes:
        return None

    chevron_boxes = [
        b
        for b in boxes
        if b.rect.x <= sb_bar.x + 36.0
        and b.rect.width <= 24.0
        and bool(_SUBVIEW_CHEVRON_PREFIX_RE.fullmatch(b.text.strip()))
    ]
    merged = _cluster_and_merge_lines(boxes, cy_tolerance=8.0, max_gap=24.0)
    for ln in (*merged, *boxes):
        cleaned = _SUBVIEW_CHEVRON_PREFIX_RE.sub("", ln.text.strip()).strip()
        if cleaned and _matches_subview_header_title(cleaned):
            if chevron_boxes:
                cb = min(chevron_boxes, key=lambda b: b.rect.x)
                back_pt = cb.rect.center
            else:
                back_pt = (sb_bar.x + 18.0, ln.rect.center[1])
            return (cleaned, back_pt)
    return None


def ensure_sidebar_root_view(
    pid: int | None,
    snapshot: WindowSnapshot,
    layout: MainWindowLayout,
) -> tuple[WindowSnapshot, MainWindowLayout]:
    """
    Return to WeChat's root chat list if the left sidebar is currently inside a
    sub-view (`< Minimized Groups`), performing zero OCR and zero clicks otherwise.
    """
    sub = detect_sidebar_subview(snapshot, layout.sidebar_search_bar)
    if sub is None:
        return (snapshot, layout)

    sub_name, back_local = sub
    logger.info(
        "Sidebar is inside sub-view %r; clicking '<' back button to restore root chat list",
        sub_name,
    )

    def _click_back(
        snap_cur: WindowSnapshot,
        local_pt: tuple[float, float],
        *,
        with_slps_focus: bool = False,
    ) -> None:
        sx, sy = snap_cur.to_screen_point(local_pt[0], local_pt[1])
        if (
            with_slps_focus
            and pid is not None
            and snap_cur.window_id > 0
            and is_live_wechat_pid(pid)
            and not is_in_foreground_lease()
            and not _has_wechat_layer_overlay_at(pid, sx, sy)
        ):
            invalidate_slps_focus(pid, snap_cur.window_id)
            with target_window_context(pid, snap_cur.window_id):
                click_screen_point(sx, sy)
            time.sleep(0.14)
            return
        with passive_click_context():
            if pid is not None and snap_cur.window_id > 0:
                with target_window_context(pid, snap_cur.window_id):
                    click_screen_point(sx, sy)
            else:
                click_screen_point(sx, sy)

    _click_back(snapshot, back_local)
    retried = False
    latest_pair: list[tuple[WindowSnapshot, MainWindowLayout]] = [(snapshot, layout)]

    def _exited() -> tuple[WindowSnapshot, MainWindowLayout] | None:
        nonlocal retried
        invalidate_main_window_cache()
        try:
            _, s_now, lay_now = get_or_capture_main_window()
        except Exception:  # noqa: BLE001
            return None
        latest_pair[0] = (s_now, lay_now)
        cur_sub = detect_sidebar_subview(s_now, lay_now.sidebar_search_bar)
        if cur_sub is None:
            return (s_now, lay_now)
        if not retried:
            retried = True
            sb_now = lay_now.sidebar_search_bar
            _click_back(
                s_now, (sb_now.x + 18.0, sb_now.center[1]), with_slps_focus=True
            )
        return None

    recovered = poll_until(_exited, timeout=0.85, interval=0.12, sleep_first=True)
    invalidate_main_window_cache()
    return recovered if recovered is not None else latest_pair[0]


def _targets_from_sidebar_rows(rows: Sequence[Any]) -> dict[str, ScreenTarget]:
    """
    Build a `chat_name -> ScreenTarget` map from `extract_sidebar_chat_rows` while
    excluding non-chat folder rows, duplicate elided stems, duplicate normalized titles,
    or colliding P3 emoji stems that appear >=2 times on the same sidebar frame so
    sibling groups never silently overwrite each other.
    """
    elided_counts: dict[str, int] = {}
    exact_counts: dict[str, int] = {}
    p3_counts: dict[str, int] = {}
    for row in rows:
        raw_t = str(getattr(row, "raw_ocr_title", "") or row.chat_name)
        if getattr(row, "is_non_chat_folder", False) or is_sidebar_aggregator_name(raw_t):
            continue
        edges = getattr(row, "emoji_edges", EmojiEdgeFlags())
        ekey = _elided_stem_key(raw_t)
        if ekey is not None:
            elided_counts[ekey] = elided_counts.get(ekey, 0) + 1
        else:
            nkey = _script_compact_fold(_normalize_chat_title(raw_t) or raw_t)
            if nkey:
                exact_counts[nkey] = exact_counts.get(nkey, 0) + 1
            pkey = emoji_stem_collision_key(raw_t, edges=edges)
            if pkey is not None:
                p3_counts[pkey] = p3_counts.get(pkey, 0) + 1

    results: dict[str, ScreenTarget] = {}
    for row in rows:
        raw_t = str(getattr(row, "raw_ocr_title", "") or row.chat_name)
        if getattr(row, "is_non_chat_folder", False) or is_sidebar_aggregator_name(raw_t):
            continue
        edges = getattr(row, "emoji_edges", EmojiEdgeFlags())
        ekey = _elided_stem_key(raw_t)
        if ekey is not None:
            if elided_counts.get(ekey, 0) > 1:
                continue
        else:
            nkey = _script_compact_fold(_normalize_chat_title(raw_t) or raw_t)
            if nkey and exact_counts.get(nkey, 0) > 1:
                continue
            pkey = emoji_stem_collision_key(raw_t, edges=edges)
            if pkey is not None and p3_counts.get(pkey, 0) > 1:
                continue
        if row.chat_name not in results:
            results[row.chat_name] = row.screen_target
    return results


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
    from .list_recent_chats_utils import extract_sidebar_chat_rows

    rows = extract_sidebar_chat_rows(
        snapshot,
        sidebar_list,
        ocr_fn=ocr_region,
        detect_badges=False,
    )
    results = _targets_from_sidebar_rows(rows)

    logger.info("Collected %d chat targets from sidebar via OCR", len(results))
    return results


def collect_chat_elements() -> dict[str, ScreenTarget]:
    """Collect visible chat targets from the left session list keyed by display name."""
    pid, snapshot, layout = get_or_capture_main_window()
    snapshot, layout = ensure_sidebar_root_view(pid, snapshot, layout)
    return extract_sidebar_chat_targets(snapshot, layout.sidebar_list)


def inspect_recent_chats(
    limit: int | None = None,
    unread_only: bool = False,
    *,
    offset: int = 0,
    last_active_on: str | None = None,
    max_scrolls: int | None = None,
    today: Any = None,
) -> dict[str, Any]:
    """
    Inspect WeChat's currently active chat title and left-sidebar session rows
    (unread badges, `@me` / draft flags, timestamps, and message previews),
    optionally scrolling downward and rewinding to the top without clicking.
    """
    from .list_recent_chats_utils import (
        inspect_recent_chats as _inspect_recent_chats_impl,
    )

    return _inspect_recent_chats_impl(
        limit=limit,
        unread_only=unread_only,
        offset=offset,
        last_active_on=last_active_on,
        max_scrolls=max_scrolls,
        today=today,
    )


def _row_matches_elided_request(
    row_title: str,
    requested_name: str,
    *,
    row_edges: EmojiEdgeFlags | None = None,
    max_cjk_diffs: int = 1,
) -> bool:
    """
    Match a narrow-column elided WeChat row (`'<prefix>…'` or WeCom `'<prefix>…@Org'`)
    against `requested_name` (full untruncated title, ellipsis-stripped prefix, or
    differently elided title).
    """
    norm_row = _normalize_chat_title(row_title) or row_title.strip()
    norm_req = _normalize_chat_title(requested_name) or requested_name.strip()
    row_pref, row_elided, row_org = split_elided_chat_title(norm_row)
    req_pref, req_elided, req_org = split_elided_chat_title(norm_req)
    if row_elided and has_meaningful_elided_prefix(row_pref, wecom_org=row_org):
        if not req_elided:
            if matches_elided_chat_prefix(
                norm_req,
                row_pref,
                full_edges=row_edges,
                elided_org=row_org,
                max_cjk_diffs=max_cjk_diffs,
            ):
                return True
            if (
                row_org is None
                and _script_compact_fold(row_pref) == _script_compact_fold(norm_req)
            ):
                return True
        elif has_meaningful_elided_prefix(req_pref, wecom_org=req_org):
            if (
                row_org is not None
                and req_org is not None
                and _script_compact_fold(row_org) != _script_compact_fold(req_org)
                and not matches_cjk_ocr_drift(row_org, req_org, is_prefix=False)
            ):
                return False
            return (
                matches_elided_chat_prefix(
                    row_pref,
                    req_pref,
                    full_edges=row_edges,
                    max_cjk_diffs=max_cjk_diffs,
                )
                or matches_elided_chat_prefix(
                    req_pref,
                    row_pref,
                    full_edges=row_edges,
                    max_cjk_diffs=max_cjk_diffs,
                )
                or (
                    row_org is not None
                    and req_org is not None
                    and _script_compact_fold(row_pref).startswith(
                        _script_compact_fold(req_pref)
                    )
                )
                or (
                    row_org is not None
                    and req_org is not None
                    and _script_compact_fold(req_pref).startswith(
                        _script_compact_fold(row_pref)
                    )
                )
            )
    elif req_elided and has_meaningful_elided_prefix(req_pref, wecom_org=req_org):
        return matches_elided_chat_prefix(
            norm_row,
            req_pref,
            full_edges=row_edges,
            elided_org=req_org,
            max_cjk_diffs=max_cjk_diffs,
        )
    elif not row_elided and not req_elided and matches_corrupted_elided_interior_emoji(
        norm_row, norm_req, full_edges=row_edges
    ):
        return True
    return False


def _same_elided_literal(title_a: str, title_b: str) -> bool:
    """Return True when both titles carry trailing ellipsis with the same prefix (and WeCom org)."""
    pref_a, el_a, org_a = split_elided_chat_title(_normalize_chat_title(title_a))
    pref_b, el_b, org_b = split_elided_chat_title(_normalize_chat_title(title_b))
    return (
        el_a
        and el_b
        and bool(pref_a)
        and (
            _script_compact_fold(pref_a) == _script_compact_fold(pref_b)
            or matches_latin_il_ocr_drift(pref_a, pref_b, is_prefix=False)
        )
        and _script_compact_fold(org_a or "") == _script_compact_fold(org_b or "")
    )


def find_chat_element_by_name(
    chat_name: str,
    *,
    allow_elided: bool = True,
) -> ScreenTarget | None:
    """Find a visible sidebar chat target matching chat_name (P1 exact/CI/alias, P2 compact/emoji, P3 unique emoji-OCR/CJK-drift stem, P4 unique elided prefix)."""
    chat_elements = collect_chat_elements()
    cleaned = chat_name.strip()
    if not cleaned or is_sidebar_aggregator_name(cleaned):
        return None
    _, req_elided, _ = split_elided_chat_title(cleaned)
    if req_elided:
        if not allow_elided and is_meaningful_elided_title(cleaned):
            return None
        elided_matches = [
            el
            for name, el in chat_elements.items()
            if _same_elided_literal(name, cleaned)
            or _row_matches_elided_request(name, cleaned, row_edges=el.emoji_edges)
        ]
        return elided_matches[0] if len(elided_matches) == 1 else None

    if chat_name in chat_elements and not split_elided_chat_title(chat_name)[1]:
        return chat_elements[chat_name]

    lowered = {
        name.lower(): el
        for name, el in chat_elements.items()
        if not split_elided_chat_title(name)[1]
    }
    target_low = cleaned.lower()
    if target_low in lowered:
        return lowered[target_low]
    for cand_low, cand_el in lowered.items():
        if _is_same_builtin_chat_alias(cand_low, cleaned):
            return cand_el
    target_compact = _script_compact_fold(cleaned)
    if len(target_compact) >= 3:
        ws_hits = [
            el
            for name, el in chat_elements.items()
            if not split_elided_chat_title(name)[1]
            and (
                _script_compact_fold(name) == target_compact
                or matches_emoji_ocr_chat_title(el.text or name, cleaned)
            )
        ]
        if len(ws_hits) == 1:
            return ws_hits[0]
        if allow_elided:
            p3_hits = [
                el
                for name, el in chat_elements.items()
                if not split_elided_chat_title(name)[1]
                and (
                    matches_emoji_ocr_noise_stem(
                        el.text or name, cleaned, cand_edges=el.emoji_edges
                    )
                    or matches_latin_il_ocr_drift(
                        el.text or name, cleaned, is_prefix=False
                    )
                )
            ]
            if len(p3_hits) == 1:
                return p3_hits[0]
            if len(p3_hits) > 1:
                return None
            elided_hits = [
                el
                for name, el in chat_elements.items()
                if _row_matches_elided_request(
                    name, cleaned, row_edges=el.emoji_edges
                )
            ]
            if len(elided_hits) == 1:
                return elided_hits[0]
    return None


def send_key_with_modifiers(keycode: int, flags: int) -> None:
    invalidate_main_window_cache()
    routed_pid = _resolve_routed_wechat_pid()
    if routed_pid is not None:
        post_routed_key(routed_pid, keycode, flags)
        return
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


@contextmanager
def preserve_general_pasteboard(pb: Any | None = None) -> Iterator[Any]:
    """
    Snapshot `pb` (defaulting to `NSPasteboard.generalPasteboard()`) on entry and
    restore all original items (or clear if originally empty) unconditionally on exit.
    """
    target_pb = AppKit.NSPasteboard.generalPasteboard() if pb is None else pb
    saved_items = _snapshot_pasteboard(target_pb)
    try:
        yield target_pb
    finally:
        _restore_pasteboard(target_pb, saved_items)


def write_file_urls_to_pasteboard(
    pb: Any, file_paths: Sequence[Path | str]
) -> bool:
    """
    Write one or more resolved local file `NSURL` objects onto `pb`, allowing
    macOS `pasteboardd` to grant sandbox read access to WeChat while preserving
    original filenames.
    """
    urls = [
        AppKit.NSURL.fileURLWithPath_isDirectory_(str(Path(p)), False)
        for p in file_paths
    ]
    if not urls:
        return False
    pb.clearContents()
    return bool(pb.writeObjects_(urls))


def paste_text(text: str, select_all: bool = False) -> None:
    """
    Enter text into the currently focused WeChat input field.

    When background window-routed delivery is active, types Unicode directly via
    `CGEventKeyboardSetUnicodeString` + `CGEventPostToPid` without touching
    `NSPasteboard`; falls back to lossless `NSPasteboard` + `Cmd+V` for control
    characters or external system file dialogs.
    """
    invalidate_main_window_cache()
    routed_pid = _resolve_routed_wechat_pid()
    if routed_pid is not None and type_routed_unicode_text(
        routed_pid, text, select_all=select_all
    ):
        return

    with preserve_general_pasteboard() as pb:
        pb.clearContents()
        pb.setString_forType_(text, AppKit.NSPasteboardTypeString)
        time.sleep(0.06)
        if select_all:
            if routed_pid is not None:
                clear_routed_focused_text(routed_pid)
            else:
                send_key_with_modifiers(KEY_A, kCGEventFlagMaskCommand)  # Cmd+A
                time.sleep(0.05)
        send_key_with_modifiers(KEY_V, kCGEventFlagMaskCommand)  # Cmd+V
        time.sleep(0.12)


def clear_focused_text() -> None:
    """
    Select all and delete text in the currently focused Qt/macOS input field
    (`Cmd+A` followed by `Delete`), avoiding empty-pasteboard `Cmd+V` no-ops.
    """
    invalidate_main_window_cache()
    routed_pid = _resolve_routed_wechat_pid()
    if routed_pid is not None:
        clear_routed_focused_text(routed_pid)
        return
    send_key_with_modifiers(KEY_A, kCGEventFlagMaskCommand)
    time.sleep(0.05)
    send_key_with_modifiers(KEY_DELETE, 0)
    time.sleep(0.08)


def press_return() -> None:
    """Synthesize a Return key press (keycode 36)."""
    send_key_with_modifiers(KEY_RETURN, 0)


def press_escape() -> None:
    """Synthesize an Escape key press (keycode 53)."""
    send_key_with_modifiers(KEY_ESCAPE, 0)


def dismiss_search_popup_if_open() -> None:
    """Press Escape only if WeChat's floating search results or collapsed search bar is open."""
    pid = _get_running_wechat_pid(required=False)
    if pid is None:
        return
    try:
        main_win = find_main_wechat_window(pid)
    except RuntimeError:
        return
    main_wid = int(main_win.get("window_id", 0))
    for _ in range(2):
        overlays = _list_search_overlays(pid, main_win["bounds"], min_height=40.0)
        if not overlays:
            break
        top_bar = _find_collapsed_search_input_bar(overlays, main_win["bounds"])
        esc_wid = (
            int(top_bar.get("window_id", 0)) if top_bar is not None else main_wid
        ) or main_wid
        if esc_wid > 0:
            with target_window_context(pid, esc_wid):
                press_escape()
        else:
            press_escape()
        invalidate_slps_focus()
        time.sleep(0.15)


def click_screen_point(cx: float, cy: float) -> None:
    """Synthesize a single left mouse click at global macOS screen coordinates (cx, cy)."""
    invalidate_main_window_cache()
    routed_pid = _resolve_routed_wechat_pid()
    if routed_pid is not None and post_routed_click(
        routed_pid, float(cx), float(cy), button="left"
    ):
        return
    saved_cursor = None
    if (
        is_hid_lease_active()
        and CGEventPost is _ORIG_CGEVENT_POST
        and "PYTEST_CURRENT_TEST" not in os.environ
    ):
        try:
            probe_ev = Quartz.CGEventCreate(None)
            if probe_ev is not None:
                saved_cursor = Quartz.CGEventGetLocation(probe_ev)
        except Exception:  # noqa: BLE001
            saved_cursor = None
    pt = CGPoint(float(cx), float(cy))
    event_down = CGEventCreateMouseEvent(None, kCGEventLeftMouseDown, pt, 0)
    CGEventSetIntegerValueField(event_down, kCGMouseEventClickState, 1)
    event_up = CGEventCreateMouseEvent(None, kCGEventLeftMouseUp, pt, 0)
    CGEventSetIntegerValueField(event_up, kCGMouseEventClickState, 1)
    try:
        if saved_cursor is not None:
            event_move = CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, pt, 0)
            CGEventPost(kCGHIDEventTap, event_move)
            time.sleep(0.015)
        CGEventPost(kCGHIDEventTap, event_down)
        if saved_cursor is not None:
            time.sleep(0.025)
        CGEventPost(kCGHIDEventTap, event_up)
        if saved_cursor is not None:
            time.sleep(0.035)
    finally:
        if saved_cursor is not None:
            try:
                Quartz.CGWarpMouseCursorPosition(saved_cursor)
                Quartz.CGAssociateMouseAndMouseCursorPosition(True)
            except Exception:  # noqa: BLE001
                pass


def right_click_screen_point(cx: float, cy: float) -> None:
    """
    Move hover focus to `(cx, cy)` and synthesize a right mouse click
    (`kCGEventRightMouseDown`/`Up` with `kCGMouseButtonRight`) to open Qt context menus.
    """
    invalidate_main_window_cache()
    routed_pid = _resolve_routed_wechat_pid()
    if routed_pid is not None and post_routed_click(
        routed_pid, float(cx), float(cy), button="right"
    ):
        return
    pt = CGPoint(float(cx), float(cy))
    move_evt = CGEventCreateMouseEvent(None, kCGEventMouseMoved, pt, 0)
    CGEventPost(kCGHIDEventTap, move_evt)
    time.sleep(0.03)
    down_evt = CGEventCreateMouseEvent(
        None, kCGEventRightMouseDown, pt, kCGMouseButtonRight
    )
    CGEventSetIntegerValueField(down_evt, kCGMouseEventClickState, 1)
    up_evt = CGEventCreateMouseEvent(
        None, kCGEventRightMouseUp, pt, kCGMouseButtonRight
    )
    CGEventSetIntegerValueField(up_evt, kCGMouseEventClickState, 1)
    CGEventPost(kCGHIDEventTap, down_evt)
    time.sleep(0.03)
    CGEventPost(kCGHIDEventTap, up_evt)


def long_press_screen_point(
    cx: float, cy: float, hold_seconds: float = 2.2
) -> None:
    """Synthesize a long left mouse press at global macOS screen coordinates (cx, cy)."""
    invalidate_main_window_cache()
    routed_pid = _resolve_routed_wechat_pid()
    if routed_pid is not None and post_routed_click(
        routed_pid,
        float(cx),
        float(cy),
        button="left",
        hold_seconds=max(0.025, float(hold_seconds)),
    ):
        return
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
    with passive_click_context():
        if isinstance(target, ScreenTarget):
            if target.search_popup_id is not None:
                pid = _resolve_search_revalidation_pid(required_when_live=True)
                if pid is not None:
                    live = _live_search_popup(pid, _resolve_main_window_bounds(pid))
                    b = live["bounds"]
                    x, y = target.local_rect.center
                    if (
                        live["window_id"] != target.search_popup_id
                        or not b.contains_point(target.screen_x, target.screen_y)
                        or abs((b.x + x) - target.screen_x) > 1.5
                        or abs((b.y + y) - target.screen_y) > 1.5
                    ):
                        raise WeChatOperationError(
                            "search_interrupted",
                            "WeChat search results moved or changed before click.",
                        )
            click_screen_point(target.screen_x, target.screen_y)
        else:
            click_screen_point(float(target[0]), float(target[1]))


_EMPTY_SEARCH_HEADERS = frozenset(
    {"recent searches", "最近搜索", "最近在搜", "最近搜尋", "最近在搜尋"}
)


def _is_empty_search_popup(popup_info: dict[str, Any]) -> bool:
    """Return True if the search popover is still displaying the empty-query 'Recent Searches' view."""
    try:
        psnap = capture_window(popup_info)
        top_region = Rect(0.0, 0.0, psnap.bounds.width, min(130.0, psnap.bounds.height))
        for box in ocr_region(psnap, top_region):
            if box.text.strip().lower() in _EMPTY_SEARCH_HEADERS:
                _TURN_CACHE.search_popup = None
                return True
    except Exception as exc:  # noqa: BLE001
        _TURN_CACHE.search_popup = None
        if find_wechat_operation_error(exc) is not None:
            raise
        return False
    _TURN_CACHE.search_popup = (
        popup_info["window_id"],
        popup_info["bounds"],
        psnap,
        time.monotonic(),
        capture_window,
    )
    return False


def _is_no_results_search_popup(popup_info: dict[str, Any]) -> bool:
    """Return True when a short (`<85pt`) search popover displays an explicit 'No results found' banner."""
    try:
        psnap = capture_window(popup_info)
        for box in ocr_region(psnap):
            cleaned = " ".join(box.text.strip().split())
            if cleaned and _SEARCH_NO_RESULTS_RE.match(cleaned):
                _TURN_CACHE.search_popup = None
                return True
    except Exception as exc:  # noqa: BLE001
        _TURN_CACHE.search_popup = None
        if find_wechat_operation_error(exc) is not None:
            raise
    return False


def _check_search_focus(pid: int) -> None:
    """A foreground lease does not prevent the user from switching apps or locking the screen."""
    if not (is_in_foreground_lease() and is_live_wechat_pid(pid)):
        return
    if is_macos_screen_locked():
        raise WeChatOperationError(
            "search_interrupted",
            "WeChat cannot acquire foreground focus for global search while the macOS screen is locked.",
            hint="Unlock the macOS screen (or disable screen auto-lock) and retry.",
            extra={"screen_locked": True},
        )
    front_pid = _get_live_frontmost_pid()
    if front_pid > 0 and front_pid != int(pid):
        raise WeChatOperationError(
            "search_interrupted",
            "WeChat lost focus during global search.",
            hint="Retry when WeChat can stay in front until search results open.",
        )


def _type_in_search_field(
    pid: int,
    main_win: dict[str, Any],
    text: str,
    *,
    after_pill_click: bool = False,
    sidebar_search_bar: Rect | None = None,
    capture_out: list[tuple[WindowSnapshot, Rect]] | None = None,
) -> bool:
    """Wait for Cmd+F or a direct search-pill click to focus search before replacing text."""
    bounds = main_win["bounds"]
    poll_timeout = (
        0.42
        if (after_pill_click and sidebar_search_bar is not None and sidebar_search_bar.width < 110.0)
        else (0.24 if after_pill_click else 0.32)
    )
    overlays = poll_until(
        lambda: _list_search_overlays(pid, bounds, min_height=40.0) or None,
        timeout=poll_timeout,
        interval=0.06,
        sleep_first=True,
    )
    _check_search_focus(pid)
    wid = int(main_win.get("window_id", 0))
    top_bar = _find_collapsed_search_input_bar(overlays or [], bounds)
    if top_bar is not None:
        # Collapsed mode uses a separate floating top input, not the main window.
        cb = top_bar["bounds"]
        wid = int(top_bar.get("window_id", 0)) or wid
        invalidate_slps_focus(pid, wid)
        with target_window_context(pid, wid):
            click_screen_point(cb.x + min(110.0, cb.width * 0.40), cb.y + 28.0)
        time.sleep(0.08)
    else:
        bar = sidebar_search_bar
        snap: WindowSnapshot | None = None
        can_probe_layout = (
            "PYTEST_CURRENT_TEST" not in os.environ
            or capture_window is not _ORIG_CAPTURE_WINDOW
        )
        if not overlays:
            if bar is None or not after_pill_click:
                snap = capture_window(main_win)
                bar = detect_main_window_layout(snap.image_1x).sidebar_search_bar
                if capture_out is not None:
                    capture_out.clear()
                    capture_out.append((snap, bar))
            if not after_pill_click:
                # Stage 1 (Cmd+F): with empty Recent Searches, only type if the wide
                # inline search bar shows active green focus; never paste blindly.
                if (
                    bar.width < 110.0
                    or snap is None
                    or count_wechat_green_in_rect(snap.image_1x, bar, 1, 1)[0] < 12
                ):
                    return False
            elif bar.width < 110.0:
                # Stage 2 in collapsed (<550pt) mode: main window has no inline search
                # QLineEdit, so fail-closed instead of typing into the chat composer.
                return False
        else:
            # Results dropdown (`y > bounds.y + 14`) exists without a top floating input bar:
            # verify collapsed narrow windows never fall through to `main_wid`'s chat composer.
            if bar is None and bounds.width < 560.0 and can_probe_layout:
                snap = capture_window(main_win)
                bar = detect_main_window_layout(snap.image_1x).sidebar_search_bar
                if capture_out is not None:
                    capture_out.clear()
                    capture_out.append((snap, bar))
            if bar is not None and bar.width < 110.0:
                return False

    _check_search_focus(pid)
    with target_window_context(pid, wid):
        # Replace the selection directly. The generic multiline clear sequence
        # would also send Delete and arrow keys while the popup is open.
        send_key_with_modifiers(KEY_A, kCGEventFlagMaskCommand)
        time.sleep(0.03)
        _check_search_focus(pid)
        paste_text(text)
    return True


def _raise_main_for_search(pid: int, main_win: dict[str, Any]) -> None:
    """Expose the actual main window; activating the app alone can leave it covered."""
    _check_search_focus(pid)
    ax_win = find_ax_window_by_id(
        pid,
        int(main_win["window_id"]),
        expected_title=str(main_win.get("title") or ""),
        expected_bounds=main_win["bounds"],
        exclude_main=False,
    )
    if ax_win is not None:
        try:
            AXUIElementPerformAction(ax_win, "AXRaise")
        except Exception:  # noqa: BLE001
            pass
    invalidate_main_window_cache()


def focus_and_type_search(text: str) -> None:
    """
    Focus WeChat's global search input via Command+F (with direct search-pill click
    verification when the popup is missing or still showing empty 'Recent Searches')
    and paste the query text.
    """
    pid = _resolve_routed_wechat_pid() if is_in_foreground_lease() else None
    if pid is None:
        pid = activate_wechat()
        if not _LAST_ACTIVATE_WAS_ALREADY_ACTIVE:
            time.sleep(0.12)

    main_win = find_main_wechat_window(pid)
    main_wid = int(main_win.get("window_id", 0))
    if is_in_foreground_lease() and main_wid > 0 and is_live_wechat_pid(pid):
        _raise_main_for_search(pid, main_win)

    _check_search_focus(pid)
    # Command+F focuses the global search field across all WeChat window sizes
    # (in collapsed <550pt mode it animates open a floating top search bar).
    with target_window_context(pid, main_wid):
        send_key_with_modifiers(KEY_F, kCGEventFlagMaskCommand)
    main_win = find_main_wechat_window(pid)
    stage1_cap: list[tuple[WindowSnapshot, Rect]] = []
    if _type_in_search_field(pid, main_win, text, capture_out=stage1_cap):
        time.sleep(0.30)
        _check_search_focus(pid)
        popup = _find_search_results_popup(pid, main_win["bounds"])
        if popup is not None and not _is_empty_search_popup(popup):
            return
        if popup is None and find_search_popup_window is _ORIG_FIND_SEARCH_POPUP_WINDOW:
            short_popup = _find_search_results_popup(
                pid, main_win["bounds"], include_short_dropdown=True
            )
            if short_popup is not None and _is_no_results_search_popup(short_popup):
                return

    logger.debug("Search query not populated after Cmd+F; clicking search bar region")
    main_win = find_main_wechat_window(pid)
    if (
        stage1_cap
        and stage1_cap[0][0].window_id == int(main_win.get("window_id", 0))
        and stage1_cap[0][0].bounds == main_win["bounds"]
    ):
        snap, sb = stage1_cap[0]
    else:
        snap = capture_window(main_win)
        sb = detect_main_window_layout(snap.image_1x).sidebar_search_bar
    if sb.width >= 110.0 and detect_sidebar_subview(snap, sb) is not None:
        lay_cur = detect_main_window_layout(snap.image_1x)
        snap, lay_cur = ensure_sidebar_root_view(pid, snap, lay_cur)
        sb = lay_cur.sidebar_search_bar
        main_win = find_main_wechat_window(pid)
    pill_x = (
        sb.center[0]
        if sb.width < 110.0
        else (sb.x + min(104.0, max(28.0, (sb.width - 46.0) * 0.45)))
    )
    sx, sy = snap.to_screen_point(pill_x, sb.y + sb.height * 0.52)
    _check_search_focus(pid)
    cur_overlays = _list_search_overlays(pid, main_win["bounds"], min_height=40.0)
    search_excl = frozenset(
        int(w["window_id"]) for w in cur_overlays if int(w.get("window_id", 0)) > 0
    )
    if _has_wechat_layer_overlay_at(pid, sx, sy, exclude_wids=search_excl):
        raise WeChatOperationError(
            "search_window_unavailable",
            "WeChat's global search field is occluded by an active overlay window.",
        )
    if _find_collapsed_search_input_bar(cur_overlays, main_win["bounds"]) is None:
        click_wid = int(main_win.get("window_id", main_wid))
        invalidate_slps_focus(pid, click_wid)
        with target_window_context(pid, click_wid):
            click_screen_point(sx, sy)
    if _type_in_search_field(
        pid,
        main_win,
        text,
        after_pill_click=True,
        sidebar_search_bar=sb,
    ):
        time.sleep(0.30)
        _check_search_focus(pid)
        return

    _check_search_focus(pid)
    raise WeChatOperationError(
        "search_window_unavailable",
        "Could not open WeChat's floating global search bar in collapsed window mode.",
    )


@dataclass
class SearchEntry:
    element: ScreenTarget
    text: str
    y: float
    is_header: bool = False
    is_view_all: bool = False
    is_multi_hit: bool = False
    emoji_edges: EmojiEdgeFlags = EmojiEdgeFlags()


_POPUP_RELATED_COUNT_RE = re.compile(
    r"^(?:"
    r"(\d+)\s+related\s+mess[a-z()]*(?:\s+i[a-z]*)?(?:\s+t[a-z]*)?\s*(?:[.•·]{2,4}|…)?"
    r"|(?:共\s*)?(\d+)\s*[条條则則]\s*相[关關](?:聊天[记記]?[录錄]?)?\s*(?:[.•·]{2,4}|…)?"
    r")$",
    re.IGNORECASE,
)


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


def extract_search_entries_from_popup(
    popup_snap: WindowSnapshot,
    *,
    ocr_boxes: list[OCRTextBox] | None = None,
) -> list[SearchEntry]:
    """
    Parse OCR observations inside WeChat 4.x's floating search popover into
    section headers, 'View All' controls, and primary result cards while
    filtering avatar logos, timestamps, and secondary subtitles ('Include:...').
    """
    boxes = ocr_region(popup_snap) if ocr_boxes is None else ocr_boxes
    if not boxes:
        return []

    popup_w = popup_snap.bounds.width

    def can_merge_popup_boxes(prev: OCRTextBox, box: OCRTextBox, gap: float) -> bool:
        if prev.rect.x >= 65.0 and box.rect.x >= 65.0:
            raw_b = box.text.strip()
            if box.rect.x > popup_w - 95.0 and box.rect.width < 85.0:
                if is_wechat_timestamp_like(raw_b) or bool(
                    _ELIDED_NARROW_TIME_RE.match(raw_b)
                ):
                    return False
                if (
                    gap > 16.0
                    and not raw_b.startswith(("@", "＠"))
                    and not is_primary_text_box(
                        popup_snap.image_1x,
                        box.rect,
                        dark_min_bright=175,
                        light_max_dark=120,
                    )
                ):
                    return False
            return gap <= 32.0
        if gap > 16.0:
            return False
        if prev.rect.x < 65.0 and box.rect.x < 65.0:
            return True
        if prev.rect.x < 65.0 <= box.rect.x:
            combined = _join_adjacent_text(prev.text, box.text, gap)
            return _is_section_or_view_all_prefix(combined)
        return False

    merged = _cluster_and_merge_lines(
        boxes,
        cy_tolerance=7.0,
        max_gap=32.0,
        can_merge=can_merge_popup_boxes,
    )

    entries: list[SearchEntry] = []
    last_card_y: float | None = None

    for box in merged:
        txt = box.text.strip()
        if not txt:
            continue
        if _SEARCH_NO_RESULTS_RE.match(" ".join(txt.split())):
            continue

        # Left margin column (x < 65): section headers, View All links, or avatar logos.
        if box.rect.x < 65.0:
            if is_view_all_text(txt):
                sx, sy = popup_snap.rect_to_screen_center(box.rect)
                entries.append(
                    SearchEntry(
                        element=ScreenTarget(
                            sx, sy, box.rect, txt, search_popup_id=popup_snap.window_id
                        ),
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
                        element=ScreenTarget(
                            sx, sy, box.rect, txt, search_popup_id=popup_snap.window_id
                        ),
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

        m_rel_cnt = _POPUP_RELATED_COUNT_RE.match(txt)
        if m_rel_cnt is not None:
            cnt_val = int(m_rel_cnt.group(1) or m_rel_cnt.group(2))
            if (
                entries
                and not entries[-1].is_header
                and not entries[-1].is_view_all
                and last_card_y is not None
                and 8.0 <= (box.rect.y - last_card_y) <= 68.0
            ):
                entries[-1].is_multi_hit = cnt_val >= 2
            continue

        # Geometric secondary subtitle check: card stride is ~58-65pt, whereas a
        # second line inside the same card sits 14..33pt below the primary title.
        if last_card_y is not None and 12.0 <= (box.rect.y - last_card_y) <= 33.0:
            continue

        sx, sy = popup_snap.rect_to_screen_center(box.rect)
        edges = detect_title_edge_emoji_pixels(
            popup_snap.image_1x,
            box.rect,
            col_min_x=65.0,
            col_max_x=max(75.0, popup_w - 88.0),
        )
        entries.append(
            SearchEntry(
                element=ScreenTarget(
                    sx, sy, box.rect, txt, emoji_edges=edges, search_popup_id=popup_snap.window_id
                ),
                text=txt,
                y=float(box.rect.y),
                emoji_edges=edges,
            )
        )
        last_card_y = box.rect.y

    entries.sort(key=lambda e: e.y)
    return entries


def get_search_list(timeout: float = 2.5) -> dict[str, Any]:
    """
    Wait for and return the CGWindow metadata dict for WeChat's global search popover.
    """
    pid = _get_running_wechat_pid(required=True)
    assert pid is not None
    main_win = find_main_wechat_window(pid)
    bounds = main_win["bounds"]
    polls = 0

    def _probe_popup() -> dict[str, Any] | None:
        nonlocal polls
        check_cancelled()
        _check_search_focus(pid)
        popup = _find_search_results_popup(pid, bounds)
        if popup is not None:
            return popup
        polls += 1
        if find_search_popup_window is _ORIG_FIND_SEARCH_POPUP_WINDOW and polls >= 3:
            short_popup = _find_search_results_popup(
                pid, bounds, include_short_dropdown=True
            )
            if short_popup is not None and _is_no_results_search_popup(short_popup):
                return {**short_popup, "no_results": True}
        return None

    try:
        popup = poll_until(
            _probe_popup,
            timeout=timeout,
            interval=0.1,
        )
    except OperationCancelledError:
        with uninterruptible_cleanup():
            try:
                dismiss_search_popup_if_open()
            except Exception:  # noqa: BLE001
                pass
        raise
    if popup is not None:
        return popup

    _check_search_focus(pid)
    if find_search_popup_window is _ORIG_FIND_SEARCH_POPUP_WINDOW and polls < 3:
        short_popup = _find_search_results_popup(
            pid, bounds, include_short_dropdown=True
        )
        if short_popup is not None and _is_no_results_search_popup(short_popup):
            return {**short_popup, "no_results": True}

    raise SearchPopupUnavailableError(
        "Could not find WeChat global search results popup window",
        hint="Ensure WeChat's main window is visible and unlocked, then retry.",
    )


def _live_search_popup(pid: int, main_bounds: Rect) -> dict[str, Any]:
    """Re-resolve a transient results window; never fall through to the sidebar."""
    _check_search_focus(pid)
    popup = poll_until(
        lambda: _find_search_results_popup(
            pid, main_bounds, include_short_dropdown=True
        ),
        timeout=0.20,
        interval=0.05,
    )
    if popup is None:
        raise WeChatOperationError(
            "search_interrupted",
            "WeChat closed the global search popup before selection.",
            hint="Retry with the search popup left open until results appear.",
        )
    return popup


def _read_search_popup(
    pid: int,
    main_bounds: Rect,
    read: Callable[[dict[str, Any]], _T],
) -> tuple[dict[str, Any], _T]:
    """Retry once if a popup is replaced between discovery and capture."""
    popup = _live_search_popup(pid, main_bounds)
    try:
        return popup, read(popup)
    except RuntimeError as exc:
        if find_wechat_operation_error(exc) is not None:
            raise
        fresh = _live_search_popup(pid, main_bounds)
        if fresh["window_id"] == popup["window_id"]:
            raise
        return fresh, read(fresh)


def _collect_search_entries(search_list: dict[str, Any] | WindowSnapshot) -> list[SearchEntry]:
    """Capture the global search popup window and collect structured SearchEntry rows."""
    if isinstance(search_list, WindowSnapshot):
        return extract_search_entries_from_popup(search_list)

    if isinstance(search_list, dict) and search_list.get("no_results"):
        _TURN_CACHE.search_popup = None
        pid_chk = _resolve_search_revalidation_pid(required_when_live=False)
        if pid_chk is not None:
            _check_search_focus(pid_chk)
        return []

    cached = getattr(_TURN_CACHE, "search_popup", None)
    _TURN_CACHE.search_popup = None

    def capture_current(popup: dict[str, Any]) -> WindowSnapshot:
        if (
            cached is not None
            and time.monotonic() - cached[3] <= _MAIN_WINDOW_CACHE_MAX_AGE_S
            and cached[4] is capture_window
            and popup.get("window_id") == cached[0]
            and popup.get("bounds") == cached[1]
        ):
            return cached[2]
        return capture_window(popup)

    pid = _resolve_search_revalidation_pid(required_when_live=True)
    if pid is None:
        popup_snap = capture_current(search_list)
    else:
        _, popup_snap = _read_search_popup(
            pid, _resolve_main_window_bounds(pid), capture_current
        )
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


def _find_exact_match_in_entries_with_status(
    entries: list[SearchEntry],
    contact_name: str,
    default_section: str | None = None,
    expected_kind: Literal["contact", "group"] | None = None,
    allow_most_used_fallback: bool = True,
    *,
    allow_fuzzy_stems: bool = True,
    require_emoji_evidence: bool = False,
) -> tuple[Any | None, bool]:
    """
    Match `contact_name` across `entries` using strict 4-tier precedence
    (P1 exact/CI -> P2 compact/real-emoji -> P3 emoji-OCR noise stem -> P4 elided prefix),
    returning `(matched_target_or_none, is_ambiguous_stem_collision)`.
    """
    target = contact_name.strip()
    target_lower = target.lower()
    target_compact = _script_compact_fold(target)
    headers = _build_section_headers(entries)

    contact_exact = None
    contact_ci = None
    contact_ws_ev: list[ScreenTarget] = []
    contact_ws_empty: list[ScreenTarget] = []
    contact_p3: list[ScreenTarget] = []
    contact_elided: list[ScreenTarget] = []
    most_used_exact = None
    most_used_ci = None
    most_used_ws_ev: list[ScreenTarget] = []
    most_used_ws_empty: list[ScreenTarget] = []
    most_used_p3: list[ScreenTarget] = []
    most_used_elided: list[ScreenTarget] = []
    group_exact = None
    group_ci = None
    group_ws_ev: list[ScreenTarget] = []
    group_ws_empty: list[ScreenTarget] = []
    group_p3: list[ScreenTarget] = []
    group_elided: list[ScreenTarget] = []
    feature_match = None

    target_meaningful_elided = is_meaningful_elided_title(target)

    for entry in entries:
        if entry.is_header or entry.is_view_all:
            continue
        section = _classify_section(entry, headers, default_section=default_section)
        entry_clean = entry.text.strip()
        _, l_n, t_n = split_emoji_ocr_noise(entry_clean)
        either_elided = target_meaningful_elided or is_meaningful_elided_title(
            entry_clean
        )
        is_exact = not either_elided and entry_clean == target
        is_ci = not either_elided and entry_clean.lower() == target_lower
        em_matched, em_nonempty = (
            matches_emoji_ocr_chat_title_detail(entry_clean, target)
            if (not either_elided and not is_ci)
            else (False, False)
        )
        has_emoji_evidence = (
            entry.emoji_edges.any_box_emoji
            or bool(l_n or t_n)
            or em_nonempty
            or bool(_EMOJI_CLUSTER_RE.search(entry_clean))
            or bool(_INTERIOR_EMOJI_OCR_SYM_RE.search(entry_clean))
        )
        if require_emoji_evidence and not has_emoji_evidence:
            continue

        is_compact_eq = (
            not either_elided
            and not is_ci
            and len(target_compact) >= 3
            and _script_compact_fold(entry_clean) == target_compact
        )
        is_ws_ev = not either_elided and not is_ci and (
            is_compact_eq or (em_matched and has_emoji_evidence)
        )
        is_ws_empty = (
            allow_fuzzy_stems
            and not either_elided
            and not is_ci
            and not is_ws_ev
            and em_matched
        )
        is_ws_any = is_ws_ev or (not either_elided and not is_ci and em_matched)
        is_p3 = (
            allow_fuzzy_stems
            and not either_elided
            and not is_ci
            and not is_ws_any
            and (
                matches_emoji_ocr_noise_stem(
                    entry_clean, target, cand_edges=entry.emoji_edges
                )
                or matches_latin_il_ocr_drift(entry_clean, target, is_prefix=False)
            )
        )
        is_elided = (
            allow_fuzzy_stems
            and not is_ci
            and not is_ws_any
            and not is_p3
            and (
                _same_elided_literal(entry_clean, target)
                or _row_matches_elided_request(
                    entry_clean, target, row_edges=entry.emoji_edges
                )
            )
        )
        is_file_transfer_alias = (
            expected_kind is None
            and section
            in (
                "Contacts",
                "Features",
                "Most used",
                "Official Accounts",
                "Service Accounts",
            )
            and _is_same_builtin_chat_alias(entry_clean, target)
        )
        if not (
            is_ci
            or is_ws_ev
            or is_ws_empty
            or is_p3
            or is_elided
            or is_file_transfer_alias
        ):
            continue

        if section == "Contacts":
            if is_exact and contact_exact is None:
                contact_exact = entry.element
            elif is_ci and contact_ci is None:
                contact_ci = entry.element
            elif is_ws_ev:
                contact_ws_ev.append(entry.element)
            elif is_ws_empty:
                contact_ws_empty.append(entry.element)
            elif is_p3:
                contact_p3.append(entry.element)
            elif is_elided:
                contact_elided.append(entry.element)
            elif is_file_transfer_alias and feature_match is None:
                feature_match = entry.element
        elif section == "Most used" and (
            is_ci or is_ws_ev or is_ws_empty or is_p3 or is_elided
        ):
            if is_exact and most_used_exact is None:
                most_used_exact = entry.element
            elif is_ci and most_used_ci is None:
                most_used_ci = entry.element
            elif is_ws_ev:
                most_used_ws_ev.append(entry.element)
            elif is_ws_empty:
                most_used_ws_empty.append(entry.element)
            elif is_p3:
                most_used_p3.append(entry.element)
            elif is_elided:
                most_used_elided.append(entry.element)
        elif section == "Group Chats":
            if is_exact and group_exact is None:
                group_exact = entry.element
            elif is_ci and group_ci is None:
                group_ci = entry.element
            elif is_ws_ev:
                group_ws_ev.append(entry.element)
            elif is_ws_empty:
                group_ws_empty.append(entry.element)
            elif is_p3:
                group_p3.append(entry.element)
            elif is_elided:
                group_elided.append(entry.element)
        elif is_file_transfer_alias:
            if feature_match is None:
                feature_match = entry.element

    u_contact_ws_ev = contact_ws_ev[0] if len(contact_ws_ev) == 1 else None
    u_most_ws_ev = most_used_ws_ev[0] if len(most_used_ws_ev) == 1 else None
    u_group_ws_ev = group_ws_ev[0] if len(group_ws_ev) == 1 else None
    u_contact_ws_empty = contact_ws_empty[0] if len(contact_ws_empty) == 1 else None
    u_most_ws_empty = most_used_ws_empty[0] if len(most_used_ws_empty) == 1 else None
    u_group_ws_empty = group_ws_empty[0] if len(group_ws_empty) == 1 else None
    u_contact_p3 = contact_p3[0] if len(contact_p3) == 1 else None
    u_most_p3 = most_used_p3[0] if len(most_used_p3) == 1 else None
    u_group_p3 = group_p3[0] if len(group_p3) == 1 else None
    u_contact_elided = contact_elided[0] if len(contact_elided) == 1 else None
    u_most_elided = most_used_elided[0] if len(most_used_elided) == 1 else None
    u_group_elided = group_elided[0] if len(group_elided) == 1 else None

    if expected_kind == "contact":
        no_group_conflict = (
            group_exact is None
            and group_ci is None
            and not group_ws_ev
            and not group_ws_empty
            and not group_p3
            and not group_elided
        )
        p1 = contact_exact or contact_ci or (
            (most_used_exact or most_used_ci)
            if (allow_most_used_fallback and no_group_conflict)
            else None
        )
        if p1 is not None:
            return (p1, False)
        if len(contact_ws_ev) > 1 or (
            allow_most_used_fallback
            and no_group_conflict
            and len(most_used_ws_ev) > 1
        ):
            return (None, True)
        p2a = u_contact_ws_ev or (
            u_most_ws_ev if (allow_most_used_fallback and no_group_conflict) else None
        )
        if p2a is not None:
            return (p2a, False)
        if len(contact_ws_empty) > 1 or (
            allow_most_used_fallback
            and no_group_conflict
            and len(most_used_ws_empty) > 1
        ):
            return (None, True)
        p2b = u_contact_ws_empty or (
            u_most_ws_empty
            if (allow_most_used_fallback and no_group_conflict)
            else None
        )
        if p2b is not None:
            return (p2b, False)
        if len(contact_p3) > 1 or (
            allow_most_used_fallback
            and no_group_conflict
            and len(most_used_p3) > 1
        ):
            return (None, True)
        p3_hit = u_contact_p3 or (
            u_most_p3 if (allow_most_used_fallback and no_group_conflict) else None
        )
        if p3_hit is not None:
            return (p3_hit, False)
        if len(contact_elided) > 1 or (
            allow_most_used_fallback
            and no_group_conflict
            and len(most_used_elided) > 1
        ):
            return (None, True)
        el_hit = u_contact_elided or (
            u_most_elided if (allow_most_used_fallback and no_group_conflict) else None
        )
        return (el_hit, False)

    if expected_kind == "group":
        no_contact_conflict = (
            contact_exact is None
            and contact_ci is None
            and not contact_ws_ev
            and not contact_ws_empty
            and not contact_p3
            and not contact_elided
        )
        p1 = group_exact or group_ci or (
            (most_used_exact or most_used_ci)
            if (allow_most_used_fallback and no_contact_conflict)
            else None
        )
        if p1 is not None:
            return (p1, False)
        if len(group_ws_ev) > 1 or (
            allow_most_used_fallback
            and no_contact_conflict
            and len(most_used_ws_ev) > 1
        ):
            return (None, True)
        p2a = u_group_ws_ev or (
            u_most_ws_ev
            if (allow_most_used_fallback and no_contact_conflict)
            else None
        )
        if p2a is not None:
            return (p2a, False)
        if len(group_ws_empty) > 1 or (
            allow_most_used_fallback
            and no_contact_conflict
            and len(most_used_ws_empty) > 1
        ):
            return (None, True)
        p2b = u_group_ws_empty or (
            u_most_ws_empty
            if (allow_most_used_fallback and no_contact_conflict)
            else None
        )
        if p2b is not None:
            return (p2b, False)
        if len(group_p3) > 1 or (
            allow_most_used_fallback
            and no_contact_conflict
            and len(most_used_p3) > 1
        ):
            return (None, True)
        p3_hit = u_group_p3 or (
            u_most_p3 if (allow_most_used_fallback and no_contact_conflict) else None
        )
        if p3_hit is not None:
            return (p3_hit, False)
        if len(group_elided) > 1 or (
            allow_most_used_fallback
            and no_contact_conflict
            and len(most_used_elided) > 1
        ):
            return (None, True)
        el_hit = u_group_elided or (
            u_most_elided
            if (allow_most_used_fallback and no_contact_conflict)
            else None
        )
        return (el_hit, False)

    p1_any = (
        contact_exact
        or contact_ci
        or most_used_exact
        or most_used_ci
        or group_exact
        or group_ci
        or feature_match
    )
    if p1_any is not None:
        return (p1_any, False)

    ws_ev_ambig = (len(contact_ws_ev) + len(group_ws_ev)) > 1 or len(most_used_ws_ev) > 1
    if ws_ev_ambig:
        return (None, True)
    p2a_any = u_contact_ws_ev or u_group_ws_ev or u_most_ws_ev
    if p2a_any is not None:
        return (p2a_any, False)

    ws_empty_ambig = (len(contact_ws_empty) + len(group_ws_empty)) > 1 or len(
        most_used_ws_empty
    ) > 1
    if ws_empty_ambig:
        return (None, True)
    p2b_any = u_contact_ws_empty or u_group_ws_empty or u_most_ws_empty
    if p2b_any is not None:
        return (p2b_any, False)

    p3_ambig = (len(contact_p3) + len(group_p3)) > 1 or len(most_used_p3) > 1
    if p3_ambig:
        return (None, True)
    p3_fallback = u_contact_p3 or u_group_p3 or u_most_p3
    if p3_fallback is not None:
        return (p3_fallback, False)

    elided_ambig = (len(contact_elided) + len(group_elided)) > 1 or len(
        most_used_elided
    ) > 1
    if elided_ambig:
        return (None, True)
    return (u_contact_elided or u_group_elided or u_most_elided, False)


def _find_exact_match_in_entries(
    entries: list[SearchEntry],
    contact_name: str,
    default_section: str | None = None,
    expected_kind: Literal["contact", "group"] | None = None,
    allow_most_used_fallback: bool = True,
) -> Any | None:
    matched, _ = _find_exact_match_in_entries_with_status(
        entries,
        contact_name,
        default_section=default_section,
        expected_kind=expected_kind,
        allow_most_used_fallback=allow_most_used_fallback,
    )
    return matched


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
            check_cancelled()
            logger.info("Expanding %s section via %r", section_title, entry.text)
            click_element_center(entry.element)
            time.sleep(0.35)
            return True
    return False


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


def _scroll_search_popup(
    popup_info: dict[str, Any],
    center: tuple[float, float] | None,
    *,
    down: bool,
) -> None:
    def calibrate(popup: dict[str, Any]) -> int:
        b = popup["bounds"]
        return get_upward_scroll_sign(
            window_info=popup, scroll_area=Rect(0.0, 0.0, b.width, b.height)
        )

    # OCR and calibration can each outlive the original layer-3 window.
    pid = _resolve_search_revalidation_pid(required_when_live=True)
    if pid is not None:
        main_bounds = _resolve_main_window_bounds(pid)
        _, sign = _read_search_popup(pid, main_bounds, calibrate)
        popup_info = _live_search_popup(pid, main_bounds)
        center = get_list_center(popup_info)
    else:
        sign = calibrate(popup_info)
    bounds: Rect = popup_info["bounds"]
    lines = (
        compute_scroll_lines(bounds.height * 0.45, min_lines=3, max_lines=16)
        if down
        else compute_scroll_lines(bounds.height * 0.65, min_lines=4, max_lines=24)
    )
    post_scroll(center or get_list_center(popup_info), (-sign if down else sign) * lines)
    time.sleep(0.24 if down else 0.20)


def scroll_popup_down(
    popup_info: dict[str, Any],
    center: tuple[float, float] | None = None,
) -> None:
    """Scroll a floating search results popup downward by ~45% of its height."""
    _scroll_search_popup(popup_info, center, down=True)


def scroll_popup_up(
    popup_info: dict[str, Any],
    center: tuple[float, float] | None = None,
) -> None:
    """Scroll a floating search results popup upward toward the top section."""
    _scroll_search_popup(popup_info, center, down=False)


def _resolved_element_title(element: Any, fallback_name: str) -> str:
    cleaned_fallback = fallback_name.strip()
    raw = _clean_builtin_ocr_typo(str(getattr(element, "text", "") or "").strip())
    edges = getattr(element, "emoji_edges", None)
    if raw:
        norm = _normalize_chat_title(raw) or raw
        if (
            norm.casefold() != cleaned_fallback.casefold()
            and matches_emoji_ocr_chat_title(norm, cleaned_fallback)
        ):
            return cleaned_fallback
        _, raw_elided = split_elided_chat_prefix(norm)
        _, fb_elided = split_elided_chat_prefix(cleaned_fallback)
        if (
            raw_elided
            and not fb_elided
            and len(cleaned_fallback) > len(norm)
            and _row_matches_elided_request(norm, cleaned_fallback)
        ):
            return cleaned_fallback
        return canonicalize_chat_title(
            norm, requested_name=cleaned_fallback, edges=edges
        )
    return cleaned_fallback


def _merge_search_candidates_dedup(
    entries: list[SearchEntry],
    default_sec: str | None,
    aggregated_contacts: list[str],
    aggregated_groups: list[str],
    seen_contact_stems: set[str],
    seen_group_stems: set[str],
) -> None:
    """
    Append candidate titles from `entries`, keeping distinct same-frame rows separate
    while deduplicating cross-frame emoji-OCR drift variants of the same row.
    """
    headers = _build_section_headers(entries)
    frame_contact_stems: dict[str, int] = {}
    frame_group_stems: dict[str, int] = {}
    for entry in entries:
        if entry.is_header or entry.is_view_all:
            continue
        sec = _classify_section(entry, headers, default_section=default_sec)
        skey = emoji_stem_collision_key(entry.text, edges=entry.emoji_edges)
        if skey is None:
            continue
        if sec in ("Contacts", "Most used"):
            frame_contact_stems[skey] = frame_contact_stems.get(skey, 0) + 1
        elif sec == "Group Chats":
            frame_group_stems[skey] = frame_group_stems.get(skey, 0) + 1

    new_c_stems: set[str] = set()
    new_g_stems: set[str] = set()
    for entry in entries:
        if entry.is_header or entry.is_view_all:
            continue
        sec = _classify_section(entry, headers, default_section=default_sec)
        skey = emoji_stem_collision_key(entry.text, edges=entry.emoji_edges)
        if sec in ("Contacts", "Most used"):
            multi_same_frame = skey is not None and frame_contact_stems.get(skey, 0) > 1
            if skey is not None and not multi_same_frame and skey in seen_contact_stems:
                continue
            disp = (
                entry.text.strip()
                if multi_same_frame
                else (canonicalize_chat_title(entry.text, edges=entry.emoji_edges) or entry.text.strip())
            )
            if disp and disp not in aggregated_contacts:
                aggregated_contacts.append(disp)
            if skey is not None and not multi_same_frame:
                new_c_stems.add(skey)
        elif sec == "Group Chats":
            multi_same_frame = skey is not None and frame_group_stems.get(skey, 0) > 1
            if skey is not None and not multi_same_frame and skey in seen_group_stems:
                continue
            disp = (
                entry.text.strip()
                if multi_same_frame
                else (canonicalize_chat_title(entry.text, edges=entry.emoji_edges) or entry.text.strip())
            )
            if disp and disp not in aggregated_groups:
                aggregated_groups.append(disp)
            if skey is not None and not multi_same_frame:
                new_g_stems.add(skey)
    seen_contact_stems.update(new_c_stems)
    seen_group_stems.update(new_g_stems)


def _select_contact_from_search_results_ex(
    contact_name: str,
    expected_kind: Literal["contact", "group"] | None = None,
    *,
    require_emoji_evidence: bool = False,
) -> tuple[str | None, dict[str, list[str]], bool]:
    """
    Extended `_select_contact_from_search_results` returning
    `(matched_chat_title_or_none, candidates, saw_ambiguous_collision)`.
    """
    check_cancelled()
    try:
        return _select_contact_from_search_results_inner(
            contact_name,
            expected_kind=expected_kind,
            require_emoji_evidence=require_emoji_evidence,
        )
    except BaseException:
        with uninterruptible_cleanup():
            try:
                dismiss_search_popup_if_open()
            except Exception:  # noqa: BLE001
                pass
        raise


def _select_contact_from_search_results_inner(
    contact_name: str,
    expected_kind: Literal["contact", "group"] | None = None,
    *,
    require_emoji_evidence: bool = False,
) -> tuple[str | None, dict[str, list[str]], bool]:
    search_list = get_search_list()

    aggregated_contacts: list[str] = []
    aggregated_groups: list[str] = []
    seen_contact_stems: set[str] = set()
    seen_group_stems: set[str] = set()
    explicit_opposite: set[str] = set()
    target_section_hits = 0
    saw_ambiguous = False
    opposite_sec = "Group Chats" if expected_kind == "contact" else "Contacts"
    wanted_sec = "Contacts" if expected_kind == "contact" else "Group Chats"
    expanded_sections: set[str] = set()
    seen_sections: list[str] = []
    prev_bottom_section: str | None = None
    strict_section_first = expected_kind is not None
    target_sections: tuple[str, ...] = (
        ("Contacts",)
        if expected_kind == "contact"
        else ("Group Chats",)
        if expected_kind == "group"
        else ("Contacts", "Group Chats")
    )

    def update_candidates(
        entries: list[SearchEntry], default_sec: str | None
    ) -> None:
        if strict_section_first:
            hdrs = _build_section_headers(entries)
            for e in entries:
                if not e.is_header and not e.is_view_all:
                    e_sec = _classify_section(e, hdrs, default_section=default_sec)
                    e_txt = e.text.strip()
                    if e_sec == opposite_sec:
                        explicit_opposite.add(e_txt)
                    elif e_sec == wanted_sec and (
                        is_same_chat_name(
                            e_txt,
                            contact_name,
                            allow_file_transfer_alias=False,
                            current_edges=e.emoji_edges,
                        )
                        or _row_matches_elided_request(e_txt, contact_name)
                    ):
                        nonlocal target_section_hits
                        target_section_hits += 1
        _merge_search_candidates_dedup(
            entries,
            default_sec,
            aggregated_contacts,
            aggregated_groups,
            seen_contact_stems,
            seen_group_stems,
        )

    def _has_unexpanded_view_all(
        entries: list[SearchEntry], default_sec: str | None
    ) -> bool:
        hdrs = _build_section_headers(entries)
        for e in entries:
            if e.is_view_all:
                sec = _classify_section(e, hdrs, default_section=default_sec)
                if sec in target_sections and sec not in expanded_sections:
                    return True
        return False

    entries = _collect_search_entries(search_list)
    top_sec, bottom_sec = _resolve_frame_sections(entries, seen_sections, None)
    update_candidates(entries, top_sec)
    # Try P1/P2a strict match immediately; defer P2b/P3/P4 if View All(...) can still reveal a 2nd sibling.
    p12_el, p12_amb = _find_exact_match_in_entries_with_status(
        entries,
        contact_name,
        default_section=top_sec,
        expected_kind=expected_kind,
        allow_most_used_fallback=not strict_section_first,
        allow_fuzzy_stems=False,
        require_emoji_evidence=require_emoji_evidence,
    )
    if p12_el is not None:
        check_cancelled()
        logger.info("Found exact match for %s in initial search results", contact_name)
        click_element_center(p12_el)
        return (
            _resolved_element_title(p12_el, contact_name),
            {
                "contacts": aggregated_contacts[:15],
                "group_chats": aggregated_groups[:15],
            },
            False,
        )
    if p12_amb and not _has_unexpanded_view_all(entries, top_sec):
        saw_ambiguous = True

    if not _has_unexpanded_view_all(entries, top_sec):
        p34_el, amb0 = _find_exact_match_in_entries_with_status(
            entries,
            contact_name,
            default_section=top_sec,
            expected_kind=expected_kind,
            allow_most_used_fallback=not strict_section_first,
            allow_fuzzy_stems=True,
            require_emoji_evidence=require_emoji_evidence,
        )
        if amb0:
            saw_ambiguous = True
        elif p34_el is not None:
            check_cancelled()
            logger.info("Found unique stem/elided match for %s in initial search results", contact_name)
            click_element_center(p34_el)
            return (
                _resolved_element_title(p34_el, contact_name),
                {
                    "contacts": aggregated_contacts[:15],
                    "group_chats": aggregated_groups[:15],
                },
                False,
            )

    top_most_used_el, top_mu_amb = (
        _find_exact_match_in_entries_with_status(
            entries,
            contact_name,
            default_section=top_sec,
            expected_kind=expected_kind,
            allow_most_used_fallback=True,
            require_emoji_evidence=require_emoji_evidence,
        )
        if strict_section_first
        else (None, False)
    )
    if top_mu_amb:
        saw_ambiguous = True

    # Anchor top-of-scroll default to the topmost known section in case expanding clips y=0.
    prev_bottom_section = seen_sections[0] if seen_sections else None
    for sec in target_sections:
        check_cancelled()
        if sec not in expanded_sections and _expand_section_in_entries(
            entries, sec, default_section=top_sec
        ):
            expanded_sections.add(sec)
            search_list = get_search_list()
            entries = _collect_search_entries(search_list)
            if not entries:
                break
            top_sec, bottom_sec = _resolve_frame_sections(
                entries, seen_sections, prev_bottom_section
            )
            update_candidates(entries, top_sec)
            element, amb_exp = _find_exact_match_in_entries_with_status(
                entries,
                contact_name,
                default_section=top_sec,
                expected_kind=expected_kind,
                allow_most_used_fallback=not strict_section_first,
                require_emoji_evidence=require_emoji_evidence,
            )
            if amb_exp:
                saw_ambiguous = True
            elif element is not None and not saw_ambiguous:
                check_cancelled()
                logger.info(
                    "Found match for %s after expanding %s",
                    contact_name,
                    sec,
                )
                click_element_center(element)
                return (
                    _resolved_element_title(element, contact_name),
                    {
                        "contacts": aggregated_contacts[:15],
                        "group_chats": aggregated_groups[:15],
                    },
                    False,
                )

    center = get_list_center(search_list)
    last_signature: tuple[tuple[str, float], ...] | None = None
    stable = 0
    scrolled_steps = 0

    for step in range(80):
        check_cancelled()
        if step > 0:
            entries = _collect_search_entries(search_list)
            if not entries:
                break

            top_sec, bottom_sec = _resolve_frame_sections(
                entries, seen_sections, prev_bottom_section
            )
            update_candidates(entries, top_sec)

            expanded_now = False
            for sec in target_sections:
                check_cancelled()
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

            element, amb_sc = _find_exact_match_in_entries_with_status(
                entries,
                contact_name,
                default_section=top_sec,
                expected_kind=expected_kind,
                allow_most_used_fallback=not strict_section_first,
                require_emoji_evidence=require_emoji_evidence,
            )
            if amb_sc:
                saw_ambiguous = True
            elif element is not None and not saw_ambiguous:
                check_cancelled()
                logger.info(
                    "Found match for %s while scrolling search results",
                    contact_name,
                )
                click_element_center(element)
                return (
                    _resolved_element_title(element, contact_name),
                    {
                        "contacts": aggregated_contacts[:15],
                        "group_chats": aggregated_groups[:15],
                    },
                    False,
                )

        # Like zero-click chat verification, stop once we reach history/web
        # suggestions. These are not selectable contact or group results.
        headers = _build_section_headers(entries)
        if not entries or "Chat History" in headers or "Internet search results" in headers:
            break

        sig = tuple((e.text, round(e.y, 0)) for e in entries[-4:])
        if sig == last_signature:
            stable += 1
            if stable >= 3:
                break
        else:
            last_signature = sig
            stable = 0

        check_cancelled()
        prev_bottom_section = bottom_sec
        scroll_popup_down(search_list, center=center)
        scrolled_steps += 1

    if top_most_used_el is not None and expected_kind is not None:
        if (
            saw_ambiguous
            or target_section_hits > 1
            or any(
                is_same_chat_name(opp, contact_name, allow_file_transfer_alias=False)
                or _row_matches_elided_request(opp, contact_name)
                for opp in explicit_opposite
            )
        ):
            top_most_used_el = None

    if top_most_used_el is not None and not saw_ambiguous:
        live_most_used = top_most_used_el
        if scrolled_steps > 0:
            prev_top_sig: tuple[tuple[str, float], ...] | None = None
            for _ in range(max(12, scrolled_steps + 4)):
                check_cancelled()
                scroll_popup_up(search_list, center=center)
                top_entries = _collect_search_entries(search_list)
                if not top_entries:
                    break
                cur_top_sig = tuple((e.text, round(e.y, 0)) for e in top_entries[:4])
                if cur_top_sig == prev_top_sig:
                    break
                prev_top_sig = cur_top_sig
            top_entries = _collect_search_entries(search_list)
            live_most_used, amb_top = _find_exact_match_in_entries_with_status(
                top_entries,
                contact_name,
                default_section=None,
                expected_kind=expected_kind,
                allow_most_used_fallback=True,
                require_emoji_evidence=require_emoji_evidence,
            )
            if amb_top:
                live_most_used = None
                saw_ambiguous = True
        if live_most_used is not None:
            check_cancelled()
            logger.info(
                "Using unambiguous 'Most used' fallback for %s (expected_kind=%s)",
                contact_name,
                expected_kind,
            )
            click_element_center(live_most_used)
            return (
                _resolved_element_title(live_most_used, contact_name),
                {
                    "contacts": aggregated_contacts[:15],
                    "group_chats": aggregated_groups[:15],
                },
                False,
            )

    dismiss_search_popup_if_open()
    return (
        None,
        {
            "contacts": aggregated_contacts[:15],
            "group_chats": aggregated_groups[:15],
        },
        saw_ambiguous,
    )


def _select_contact_from_search_results(
    contact_name: str,
    expected_kind: Literal["contact", "group"] | None = None,
) -> tuple[str | None, dict[str, list[str]]]:
    matched, cands, _ = _select_contact_from_search_results_ex(
        contact_name, expected_kind=expected_kind
    )
    return (matched, cands)


_ORIG_FIND_CHAT_ELEMENT_BY_NAME = find_chat_element_by_name
_ORIG_COLLECT_CHAT_ELEMENTS = collect_chat_elements
_ORIG_SELECT_CONTACT_FROM_SEARCH_RESULTS = _select_contact_from_search_results


def _match_scrollable_sidebar_target(
    targets: dict[str, ScreenTarget],
    chat_name: str,
    *,
    allow_elided: bool = True,
) -> tuple[str, ScreenTarget] | None:
    """
    Match `chat_name` against visible `sidebar_list` OCR targets, preferring exact
    or emoji-lookalike matches before falling back to a unique elided-prefix match.
    """
    cleaned = chat_name.strip()
    if not cleaned or is_sidebar_aggregator_name(cleaned):
        return None
    _, want_ellipsis, _ = split_elided_chat_title(cleaned)
    if want_ellipsis:
        if not allow_elided and is_meaningful_elided_title(cleaned):
            return None
        el_matches = [
            (title, el)
            for title, el in targets.items()
            if _same_elided_literal(title, cleaned)
            or _row_matches_elided_request(title, cleaned, row_edges=el.emoji_edges)
        ]
        return el_matches[0] if len(el_matches) == 1 else None

    if cleaned in targets and not split_elided_chat_title(cleaned)[1]:
        return cleaned, targets[cleaned]

    target_low = cleaned.casefold()
    target_compact = _script_compact_fold(cleaned)
    emoji_hits: list[tuple[str, ScreenTarget]] = []
    p3_hits: list[tuple[str, ScreenTarget]] = []
    elided_hits: list[tuple[str, ScreenTarget]] = []
    for title, el in targets.items():
        t_low = title.strip().casefold()
        if not split_elided_chat_title(title)[1]:
            if t_low == target_low:
                return title, el
            if _is_same_builtin_chat_alias(title, cleaned):
                return title, el
            if len(target_compact) >= 3 and _script_compact_fold(title) == target_compact:
                emoji_hits.append((title, el))
            elif matches_emoji_ocr_chat_title(el.text or title, cleaned):
                emoji_hits.append((title, el))
            elif allow_elided and (
                matches_emoji_ocr_noise_stem(
                    el.text or title, cleaned, cand_edges=el.emoji_edges
                )
                or matches_latin_il_ocr_drift(
                    el.text or title, cleaned, is_prefix=False
                )
            ):
                p3_hits.append((title, el))
        if allow_elided and _row_matches_elided_request(
            title, cleaned, row_edges=el.emoji_edges
        ):
            elided_hits.append((title, el))
    if len(emoji_hits) == 1:
        return emoji_hits[0]
    if len(p3_hits) == 1:
        return p3_hits[0]
    if len(p3_hits) > 1:
        return None
    if len(elided_hits) == 1:
        return elided_hits[0]
    return None


def _click_and_verify_sidebar_target(
    element: ScreenTarget,
    chat_name: str,
    target_ctx: tuple[int, int] | None,
    *,
    pre_snapshot: WindowSnapshot | None = None,
    pre_layout: MainWindowLayout | None = None,
    allow_elided: bool = True,
) -> dict[str, Any] | None:
    """
    Click a matched sidebar row in the background, verifying on live WeChat that the
    chat pane rendered and that the active `chat_header` switched to the target chat
    (with at most one guarded SLPS focus retry when an unfocused background Qt window
    swallows the initial passive click).
    """
    resolved_sidebar = _resolved_element_title(element, chat_name)
    is_live_sidebar_verify = (
        find_chat_element_by_name is _ORIG_FIND_CHAT_ELEMENT_BY_NAME
        and collect_chat_elements is _ORIG_COLLECT_CHAT_ELEMENTS
        and target_ctx is not None
        and target_ctx[1] > 0
        and is_live_wechat_pid(target_ctx[0])
    )
    allow_empty_emoji_hdr = _is_pure_emoji_or_symbol_chat_name(
        chat_name, resolved_sidebar
    )
    if pre_snapshot is None and is_live_sidebar_verify and allow_empty_emoji_hdr:
        try:
            _, pre_snapshot, pre_layout = get_or_capture_main_window(
                activate_fn=lambda: int(target_ctx[0])  # type: ignore[index]
            )
        except Exception:  # noqa: BLE001
            pre_snapshot, pre_layout = None, None
    eff_pre_lay = (
        pre_layout
        if pre_layout is not None
        else (
            detect_main_window_layout(pre_snapshot.image_1x)
            if pre_snapshot is not None
            else None
        )
    )
    pre_sidebar_sig = (
        compute_region_signature(
            pre_snapshot.image_1x,
            eff_pre_lay.sidebar_list,
            grid_size=(48, 72),
            insets=(4, 4, 14, 4),
        )
        if pre_snapshot is not None and eff_pre_lay is not None
        else None
    )
    pre_pane_open = bool(eff_pre_lay is not None and eff_pre_lay.chat_header is not None)
    pre_pane_sig = (
        compute_region_signature(pre_snapshot.image_1x, eff_pre_lay.chat_pane)
        if pre_snapshot is not None and eff_pre_lay is not None
        else None
    )

    with passive_click_context():
        if target_ctx is not None and target_ctx[1] > 0:
            with target_window_context(target_ctx[0], target_ctx[1]):
                click_element_center(element)
        else:
            click_element_center(element)
    time.sleep(0.35)
    if is_live_sidebar_verify:
        assert target_ctx is not None
        retried_focus_click = False
        last_seen_hdr = ""
        last_chk_snap: WindowSnapshot | None = None
        last_chk_lay: MainWindowLayout | None = None
        saw_open_pane = False

        _SUBVIEW_ABORT_SENTINEL = "__ABORT_SIDEBAR_SUBVIEW__"

        def _pane_ready() -> str | None:
            nonlocal retried_focus_click, last_seen_hdr, last_chk_snap, last_chk_lay, saw_open_pane
            _check_search_focus(target_ctx[0])
            invalidate_main_window_cache()
            try:
                _, s_chk, lay_chk = get_or_capture_main_window()
            except Exception:  # noqa: BLE001
                return None
            last_chk_snap = s_chk
            last_chk_lay = lay_chk
            if detect_sidebar_subview(s_chk, lay_chk.sidebar_search_bar) is not None:
                with uninterruptible_cleanup():
                    ensure_sidebar_root_view(target_ctx[0], s_chk, lay_chk)
                return _SUBVIEW_ABORT_SENTINEL
            eff_hdr_rect = _effective_chat_header_rect(lay_chk)
            if eff_hdr_rect is not None:
                canon_hdr, _, raw_hdr, hdr_edges = (
                    extract_chat_title_count_and_edges_from_header(s_chk, eff_hdr_rect)
                )
            else:
                canon_hdr, raw_hdr, hdr_edges = None, None, EmojiEdgeFlags()
            hdr = (canon_hdr or "").strip()
            eff_raw_hdr = (raw_hdr or hdr).strip()
            last_seen_hdr = hdr
            if lay_chk.chat_header is not None or bool(eff_raw_hdr):
                saw_open_pane = True
            if eff_raw_hdr and _matches_opened_chat_header(
                eff_raw_hdr, hdr, hdr_edges, chat_name, resolved_sidebar
            ):
                cleaned_hdr = _clean_builtin_ocr_typo(eff_raw_hdr)
                return (
                    canonicalize_chat_title(
                        cleaned_hdr, requested_name=chat_name, edges=hdr_edges
                    )
                    or _clean_builtin_ocr_typo(hdr)
                )

            if not retried_focus_click and not is_in_foreground_lease():
                retried_focus_click = True
                retry_pt: tuple[float, float] | None = None
                if (
                    s_chk.window_id == target_ctx[1]
                    and lay_chk.sidebar_list.width >= 110.0
                ):
                    cx, cy = element.local_rect.center
                    cur_sidebar_sig = compute_region_signature(
                        s_chk.image_1x,
                        lay_chk.sidebar_list,
                        grid_size=(48, 72),
                        insets=(4, 4, 14, 4),
                    )
                    if (
                        pre_sidebar_sig is not None
                        and pre_snapshot is not None
                        and abs(s_chk.bounds.width - pre_snapshot.bounds.width) <= 1.5
                        and abs(s_chk.bounds.height - pre_snapshot.bounds.height) <= 1.5
                        and abs((s_chk.bounds.x + cx) - element.screen_x) <= 1.5
                        and abs((s_chk.bounds.y + cy) - element.screen_y) <= 1.5
                        and lay_chk.sidebar_list.contains_point(cx, cy)
                        and signatures_match(cur_sidebar_sig, pre_sidebar_sig)
                    ):
                        retry_pt = (s_chk.bounds.x + cx, s_chk.bounds.y + cy)
                    else:
                        fresh_targets = extract_sidebar_chat_targets(
                            s_chk, lay_chk.sidebar_list
                        )
                        relocated = _match_scrollable_sidebar_target(
                            fresh_targets, chat_name, allow_elided=allow_elided
                        )
                        if relocated is not None:
                            retry_pt = (relocated[1].screen_x, relocated[1].screen_y)

                    if retry_pt is not None and not _has_wechat_layer_overlay_at(
                        target_ctx[0], retry_pt[0], retry_pt[1]
                    ):
                        invalidate_slps_focus(target_ctx[0], target_ctx[1])
                        with target_window_context(target_ctx[0], target_ctx[1]):
                            click_screen_point(retry_pt[0], retry_pt[1])
                        time.sleep(0.16)
            return None

        live_hdr = poll_until(_pane_ready, timeout=1.45, interval=0.14)
        if live_hdr == _SUBVIEW_ABORT_SENTINEL:
            return None
        if live_hdr:
            return {"chat_name": live_hdr}
        pane_changed = (
            allow_empty_emoji_hdr
            and pre_pane_sig is not None
            and last_chk_snap is not None
            and last_chk_lay is not None
            and (
                not pre_pane_open
                or not signatures_match(
                    compute_region_signature(
                        last_chk_snap.image_1x, last_chk_lay.chat_pane
                    ),
                    pre_pane_sig,
                )
            )
        )
        if saw_open_pane and not last_seen_hdr and pane_changed:
            return {"chat_name": resolved_sidebar}
        logger.info(
            "Sidebar click on %r did not open matching header for %r (header=%r); falling back to global search",
            getattr(element, "text", ""),
            chat_name,
            last_seen_hdr,
        )
        return None
    return {"chat_name": resolved_sidebar}


def _open_chat_via_background_sidebar_scroll(
    chat_name: str,
    max_scrolls: int = 16,
) -> dict[str, Any] | None:
    """
    Scroll WeChat's `layer=0` session sidebar in the background to locate and click
    a recent conversation without invoking the `hidesOnDeactivate` `layer=3` global
    search popover, always rewinding the sidebar back to the top on exit.
    """
    if is_sidebar_aggregator_name(chat_name):
        return None
    check_cancelled()
    pid, snapshot, layout = get_or_capture_main_window()
    snapshot, layout = ensure_sidebar_root_view(pid, snapshot, layout)
    sb = layout.sidebar_list
    if sb.width < 110.0 or max_scrolls <= 0:
        return None

    from .list_recent_chats_utils import (
        _detect_row_unread_badge,
        _is_sidebar_bottom_visible,
        _measure_frame_avatars,
        _pair_overlap_score,
        extract_sidebar_chat_rows,
    )

    _, req_was_elided, _ = split_elided_chat_title(chat_name.strip())

    def _is_fuzzy_sidebar_row(row: Any) -> bool:
        raw_t = str(getattr(row, "raw_ocr_title", "") or row.chat_name)
        if getattr(row, "is_non_chat_folder", False) or is_sidebar_aggregator_name(raw_t):
            return False
        edges = getattr(row, "emoji_edges", EmojiEdgeFlags())
        return (
            _same_elided_literal(raw_t, chat_name)
            or _row_matches_elided_request(raw_t, chat_name, row_edges=edges)
            or matches_emoji_ocr_noise_stem(raw_t, chat_name, cand_edges=edges)
            or (
                not split_elided_chat_title(raw_t)[1]
                and matches_latin_il_ocr_drift(raw_t, chat_name, is_prefix=False)
            )
        )

    def _row_is_unread_on_snapshot(
        snap_f: WindowSnapshot, sb_f: Rect, rows_f: list[Any], cand_row: Any
    ) -> bool:
        if getattr(cand_row, "unread", False) or getattr(cand_row, "mentioned_me", False):
            return True
        if req_was_elided:
            return False
        try:
            rgb = (
                snap_f.image_1x
                if snap_f.image_1x.mode == "RGB"
                else snap_f.image_1x.convert("RGB")
            )
            px = rgb.load()
            w_f, h_f = rgb.size
            if px is None or w_f <= 0 or h_f <= 0:
                return False
            idx_r = rows_f.index(cand_row)
            av_geoms = _measure_frame_avatars(px, w_f, h_f, sb_f, rows_f)
            _detect_row_unread_badge(
                snap_f,
                px,
                w_f,
                h_f,
                sb_f,
                cand_row,
                av_geoms[idx_r],
                [],
                ocr_region,
                use_native_batch_ocr=True,
            )
            return bool(cand_row.unread)
        except Exception:  # noqa: BLE001
            return False

    rows0 = extract_sidebar_chat_rows(
        snapshot, sb, ocr_fn=ocr_region, detect_badges=True
    )
    initial_hit = _match_scrollable_sidebar_target(
        _targets_from_sidebar_rows(rows0), chat_name, allow_elided=False
    )
    if initial_hit is not None:
        check_cancelled()
        return _click_and_verify_sidebar_target(
            initial_hit[1],
            chat_name,
            (pid, snapshot.window_id),
            pre_snapshot=snapshot,
            pre_layout=layout,
            allow_elided=False,
        )
    top_elided_rows = [row for row in rows0 if _is_fuzzy_sidebar_row(row)]
    initial_bottom_visible = _is_sidebar_bottom_visible(
        snapshot.image_1x, sb, rows0
    )

    start_sig_0 = compute_region_signature(
        snapshot.image_1x, sb, grid_size=(48, 72), insets=(4, 4, 14, 4)
    )
    top_sig_0 = start_sig_0
    last_sig = top_sig_0
    main_win: dict[str, Any] = {
        "window_id": snapshot.window_id,
        "title": snapshot.title,
        "bounds": snapshot.bounds,
    }
    needs_rewind = False
    rewound_to_top = False
    already_at_true_top = False
    attempted_fuzzy_click = False
    start_fuzzy_row = top_elided_rows[0] if len(top_elided_rows) == 1 else None
    start_fuzzy_sy: float | None = (
        start_fuzzy_row.screen_target.screen_y
        if start_fuzzy_row is not None
        else None
    )
    saw_ambiguous_elided = len(top_elided_rows) > 1
    matched_fuzzy: tuple[int, Any, bool] | None = (
        (0, start_fuzzy_row, bool(start_fuzzy_row.unread))
        if start_fuzzy_row is not None
        else None
    )
    tracked_elided_sy: float | None = start_fuzzy_sy
    upward_sign: int | None = None
    scrolled_steps = 0
    stationary = 0

    with target_window_context(pid, snapshot.window_id):
        try:
            check_cancelled()
            _sync_scroll_calibration_transport()
            if _CACHED_UPWARD_SCROLL_SIGN is None:
                needs_rewind = True
            upward_sign = get_upward_scroll_sign(main_win, sb)
            while (
                not initial_bottom_visible
                and scrolled_steps < max_scrolls
                and sb.width >= 110.0
            ):
                check_cancelled()
                step_px = (
                    max(60.0, sb.height * 0.45)
                    if sb.height < 260.0
                    else max(115.0, min(sb.height * 0.50, sb.height - 140.0))
                )
                step_lines = compute_scroll_lines(step_px, min_lines=3, max_lines=36)
                center = snapshot.rect_to_screen_center(sb)
                needs_rewind = True
                post_scroll(center, -upward_sign * step_lines)
                scrolled_steps += 1
                time.sleep(0.16)
                check_cancelled()

                main_win = find_main_wechat_window(pid)
                prev_bounds = snapshot.bounds
                snapshot = capture_window(main_win)
                if (snapshot.bounds.width, snapshot.bounds.height) != (
                    prev_bounds.width,
                    prev_bounds.height,
                ):
                    layout = detect_main_window_layout(snapshot.image_1x)
                    sb = layout.sidebar_list
                    if sb.width < 110.0:
                        break

                cur_sig = compute_region_signature(
                    snapshot.image_1x, sb, grid_size=(48, 72), insets=(4, 4, 14, 4)
                )
                if signatures_match(cur_sig, last_sig):
                    stationary += 1
                    if stationary >= 2:
                        break
                    continue
                stationary = 0
                last_sig = cur_sig

                frame_rows = extract_sidebar_chat_rows(
                    snapshot, sb, ocr_fn=ocr_region, detect_badges=False
                )
                targets = _targets_from_sidebar_rows(frame_rows)
                hit = _match_scrollable_sidebar_target(
                    targets, chat_name, allow_elided=False
                )
                if hit is not None:
                    check_cancelled()
                    matched_title, target_el = hit
                    logger.info(
                        "Found chat %r in sidebar after %d background scroll step(s)",
                        chat_name,
                        scrolled_steps,
                    )
                    return _click_and_verify_sidebar_target(
                        target_el,
                        chat_name,
                        (pid, snapshot.window_id),
                        pre_snapshot=snapshot,
                        pre_layout=layout,
                        allow_elided=False,
                    )
                if not saw_ambiguous_elided:
                    frame_elided = [row for row in frame_rows if _is_fuzzy_sidebar_row(row)]
                    if len(frame_elided) > 1:
                        saw_ambiguous_elided = True
                    elif len(frame_elided) == 1:
                        cur_row = frame_elided[0]
                        cur_sy = cur_row.screen_target.screen_y
                        if matched_fuzzy is None:
                            is_unr = _row_is_unread_on_snapshot(
                                snapshot, sb, frame_rows, cur_row
                            )
                            matched_fuzzy = (scrolled_steps, cur_row, is_unr)
                            tracked_elided_sy = cur_sy
                        elif (
                            tracked_elided_sy is not None
                            and 8.0 <= (tracked_elided_sy - cur_sy) <= step_px * 1.55
                            and _pair_overlap_score(matched_fuzzy[1], cur_row) >= 1.5
                        ):
                            matched_fuzzy = (
                                scrolled_steps,
                                cur_row,
                                matched_fuzzy[2],
                            )
                            tracked_elided_sy = cur_sy
                        else:
                            saw_ambiguous_elided = True
                    else:
                        tracked_elided_sy = None
                if _is_sidebar_bottom_visible(snapshot.image_1x, sb, frame_rows):
                    break

            # Rewind to the true top and probe whether `start_sig_0` was actually
            # mid-scroll (e.g. left scrolled partway down by a prior action) BEFORE
            # clicking any fuzzy/elided candidate so exact matches and sibling
            # collisions above `start_sig_0` are always checked first.
            phase1_steps = scrolled_steps
            if sb.width >= 110.0:
                eff_up_probe = upward_sign if upward_sign is not None else 1
                cur_probe_sig = compute_region_signature(
                    snapshot.image_1x,
                    sb,
                    grid_size=(48, 72),
                    insets=(4, 4, 14, 4),
                )
                prev_up = cur_probe_sig
                up_stat = 0
                confirmed_start_is_top = False
                max_up_bursts = max(12, scrolled_steps + max_scrolls + 4)
                for _ in range(max_up_bursts):
                    check_cancelled()
                    at_start_before = signatures_match(cur_probe_sig, start_sig_0)
                    center = snapshot.rect_to_screen_center(sb)
                    needs_rewind = True
                    for b_i in range(3):
                        post_scroll(center, eff_up_probe * 90)
                        if b_i < 2:
                            time.sleep(0.015)
                    time.sleep(0.10)
                    check_cancelled()
                    main_win = find_main_wechat_window(pid)
                    snapshot = capture_window(main_win)
                    cur_probe_sig = compute_region_signature(
                        snapshot.image_1x,
                        sb,
                        grid_size=(48, 72),
                        insets=(4, 4, 14, 4),
                    )
                    if at_start_before and signatures_match(
                        cur_probe_sig, start_sig_0
                    ):
                        confirmed_start_is_top = True
                        break
                    if signatures_match(cur_probe_sig, prev_up):
                        up_stat += 1
                        if up_stat >= 2:
                            break
                    else:
                        up_stat = 0
                    prev_up = cur_probe_sig

                true_top_sig = cur_probe_sig
                top_sig_0 = true_top_sig
                last_sig = true_top_sig
                already_at_true_top = True
                rewound_to_top = True

                if not confirmed_start_is_top and not signatures_match(
                    true_top_sig, start_sig_0
                ):
                    # Sidebar started mid-scroll! Check true-top rows and scan down to `start_sig_0`.
                    true_top_rows = extract_sidebar_chat_rows(
                        snapshot, sb, ocr_fn=ocr_region, detect_badges=True
                    )
                    top_hit = _match_scrollable_sidebar_target(
                        _targets_from_sidebar_rows(true_top_rows),
                        chat_name,
                        allow_elided=False,
                    )
                    if top_hit is not None:
                        check_cancelled()
                        return _click_and_verify_sidebar_target(
                            top_hit[1],
                            chat_name,
                            (pid, snapshot.window_id),
                            pre_snapshot=snapshot,
                            pre_layout=layout,
                            allow_elided=False,
                        )
                    true_top_elided = [
                        r for r in true_top_rows if _is_fuzzy_sidebar_row(r)
                    ]
                    # Always replace `top_elided_rows` with true-top rows so stale
                    # mid-scroll `start_sig_0` coordinates can never be clicked at top.
                    top_elided_rows = true_top_elided
                    saw_ambiguous_above = len(true_top_elided) > 1
                    above_fuzzy: tuple[int, Any, bool] | None = None
                    above_tracked_sy: float | None = None
                    if len(true_top_elided) == 1:
                        tr0 = true_top_elided[0]
                        above_fuzzy = (
                            0,
                            tr0,
                            bool(tr0.unread or tr0.mentioned_me),
                        )
                        above_tracked_sy = tr0.screen_target.screen_y

                    step_px_a = (
                        max(60.0, sb.height * 0.45)
                        if sb.height < 260.0
                        else max(115.0, min(sb.height * 0.50, sb.height - 140.0))
                    )
                    reached_start_sig = False
                    reached_bottom_above = _is_sidebar_bottom_visible(
                        snapshot.image_1x, sb, true_top_rows
                    )
                    above_budget = max_scrolls + phase1_steps
                    above_steps = 0
                    above_stat = 0
                    while (
                        not reached_bottom_above
                        and above_steps < above_budget
                        and sb.width >= 110.0
                    ):
                        check_cancelled()
                        step_px_a = (
                            max(60.0, sb.height * 0.45)
                            if sb.height < 260.0
                            else max(115.0, min(sb.height * 0.50, sb.height - 140.0))
                        )
                        step_lines_a = compute_scroll_lines(
                            step_px_a, min_lines=3, max_lines=36
                        )
                        already_at_true_top = False
                        rewound_to_top = False
                        post_scroll(
                            snapshot.rect_to_screen_center(sb),
                            -eff_up_probe * step_lines_a,
                        )
                        above_steps += 1
                        scrolled_steps += 1
                        time.sleep(0.16)
                        check_cancelled()
                        main_win = find_main_wechat_window(pid)
                        snapshot = capture_window(main_win)
                        a_sig = compute_region_signature(
                            snapshot.image_1x,
                            sb,
                            grid_size=(48, 72),
                            insets=(4, 4, 14, 4),
                        )
                        if signatures_match(a_sig, last_sig):
                            above_stat += 1
                            if above_stat >= 2:
                                reached_bottom_above = True
                                break
                            continue
                        above_stat = 0
                        last_sig = a_sig

                        a_rows = extract_sidebar_chat_rows(
                            snapshot, sb, ocr_fn=ocr_region, detect_badges=False
                        )
                        a_hit = _match_scrollable_sidebar_target(
                            _targets_from_sidebar_rows(a_rows),
                            chat_name,
                            allow_elided=False,
                        )
                        if a_hit is not None:
                            check_cancelled()
                            return _click_and_verify_sidebar_target(
                                a_hit[1],
                                chat_name,
                                (pid, snapshot.window_id),
                                pre_snapshot=snapshot,
                                pre_layout=layout,
                                allow_elided=False,
                            )
                        if signatures_match(a_sig, start_sig_0):
                            reached_start_sig = True
                            break
                        if not saw_ambiguous_above:
                            a_elided = [
                                r for r in a_rows if _is_fuzzy_sidebar_row(r)
                            ]
                            if len(a_elided) > 1:
                                saw_ambiguous_above = True
                            elif len(a_elided) == 1:
                                cand_a = a_elided[0]
                                cand_sy = cand_a.screen_target.screen_y
                                if above_fuzzy is None:
                                    is_unr_a = _row_is_unread_on_snapshot(
                                        snapshot, sb, a_rows, cand_a
                                    )
                                    above_fuzzy = (above_steps, cand_a, is_unr_a)
                                    above_tracked_sy = cand_sy
                                elif (
                                    above_tracked_sy is not None
                                    and 8.0 <= (above_tracked_sy - cand_sy) <= step_px_a * 1.65
                                    and _pair_overlap_score(above_fuzzy[1], cand_a)
                                    >= 1.5
                                ):
                                    above_fuzzy = (
                                        above_steps,
                                        cand_a,
                                        above_fuzzy[2],
                                    )
                                    above_tracked_sy = cand_sy
                                else:
                                    saw_ambiguous_above = True
                            else:
                                above_tracked_sy = None
                        if _is_sidebar_bottom_visible(
                            snapshot.image_1x, sb, a_rows
                        ):
                            reached_bottom_above = True
                            break

                    saw_ambiguous_elided = (
                        saw_ambiguous_elided or saw_ambiguous_above
                    )
                    if not reached_start_sig and reached_bottom_above:
                        matched_fuzzy = above_fuzzy
                    elif above_fuzzy is not None and not saw_ambiguous_elided:
                        if matched_fuzzy is None:
                            matched_fuzzy = above_fuzzy
                        elif (
                            reached_start_sig
                            and start_fuzzy_row is not None
                            and start_fuzzy_sy is not None
                            and above_tracked_sy is not None
                            and 8.0
                            <= (above_tracked_sy - start_fuzzy_sy)
                            <= step_px_a * 1.65
                            and _pair_overlap_score(
                                above_fuzzy[1], start_fuzzy_row
                            )
                            >= 1.5
                        ):
                            matched_fuzzy = (
                                above_fuzzy[0],
                                above_fuzzy[1],
                                bool(matched_fuzzy[2] or above_fuzzy[2]),
                            )
                        else:
                            saw_ambiguous_elided = True

                # Entire sidebar `[true_top .. bottom]` has now been scanned with zero
                # exact matches. Click the unique fuzzy/elided match if unambiguous.
                if (
                    not saw_ambiguous_elided
                    and matched_fuzzy is not None
                    and (req_was_elided or not matched_fuzzy[2])
                    and sb.width >= 110.0
                ):
                    attempted_fuzzy_click = True
                    cur_rows_now = extract_sidebar_chat_rows(
                        snapshot, sb, ocr_fn=ocr_region, detect_badges=False
                    )
                    cur_hits_now = [
                        r for r in cur_rows_now if _is_fuzzy_sidebar_row(r)
                    ]
                    if len(cur_hits_now) > 1:
                        saw_ambiguous_elided = True
                    elif len(cur_hits_now) == 1:
                        check_cancelled()
                        clicked = _click_and_verify_sidebar_target(
                            cur_hits_now[0].screen_target,
                            chat_name,
                            (pid, snapshot.window_id),
                            pre_snapshot=snapshot,
                            pre_layout=layout,
                            allow_elided=True,
                        )
                        if clicked is not None:
                            return clicked
                    else:
                        if not already_at_true_top:
                            prev_loc_up = last_sig
                            loc_up_stat = 0
                            for _ in range(max(10, scrolled_steps + 4)):
                                check_cancelled()
                                center = snapshot.rect_to_screen_center(sb)
                                for b_i in range(3):
                                    post_scroll(center, eff_up_probe * 90)
                                    if b_i < 2:
                                        time.sleep(0.015)
                                time.sleep(0.10)
                                main_win = find_main_wechat_window(pid)
                                snapshot = capture_window(main_win)
                                loc_sig = compute_region_signature(
                                    snapshot.image_1x,
                                    sb,
                                    grid_size=(48, 72),
                                    insets=(4, 4, 14, 4),
                                )
                                last_sig = loc_sig
                                if signatures_match(loc_sig, top_sig_0):
                                    already_at_true_top = True
                                    rewound_to_top = True
                                    break
                                if signatures_match(loc_sig, prev_loc_up):
                                    loc_up_stat += 1
                                    if loc_up_stat >= 2:
                                        break
                                else:
                                    loc_up_stat = 0
                                prev_loc_up = loc_sig

                        top_chk_rows = extract_sidebar_chat_rows(
                            snapshot, sb, ocr_fn=ocr_region, detect_badges=False
                        )
                        top_chk_hits = [
                            r for r in top_chk_rows if _is_fuzzy_sidebar_row(r)
                        ]
                        if len(top_chk_hits) == 1:
                            check_cancelled()
                            clicked = _click_and_verify_sidebar_target(
                                top_chk_hits[0].screen_target,
                                chat_name,
                                (pid, snapshot.window_id),
                                pre_snapshot=snapshot,
                                pre_layout=layout,
                                allow_elided=True,
                            )
                            if clicked is not None:
                                return clicked
                        elif len(top_chk_hits) == 0:
                            step_px_loc = (
                                max(60.0, sb.height * 0.45)
                                if sb.height < 260.0
                                else max(
                                    115.0,
                                    min(sb.height * 0.50, sb.height - 140.0),
                                )
                            )
                            down_lines_loc = compute_scroll_lines(
                                step_px_loc, min_lines=3, max_lines=36
                            )
                            loc_stat = 0
                            for _ in range(max(max_scrolls, matched_fuzzy[0] + 2)):
                                check_cancelled()
                                already_at_true_top = False
                                rewound_to_top = False
                                post_scroll(
                                    snapshot.rect_to_screen_center(sb),
                                    -eff_up_probe * down_lines_loc,
                                )
                                scrolled_steps += 1
                                time.sleep(0.16)
                                check_cancelled()
                                main_win = find_main_wechat_window(pid)
                                snapshot = capture_window(main_win)
                                d_sig = compute_region_signature(
                                    snapshot.image_1x,
                                    sb,
                                    grid_size=(48, 72),
                                    insets=(4, 4, 14, 4),
                                )
                                if signatures_match(d_sig, last_sig):
                                    loc_stat += 1
                                    if loc_stat >= 2:
                                        break
                                    continue
                                loc_stat = 0
                                last_sig = d_sig
                                d_rows = extract_sidebar_chat_rows(
                                    snapshot,
                                    sb,
                                    ocr_fn=ocr_region,
                                    detect_badges=False,
                                )
                                d_hits = [
                                    r
                                    for r in d_rows
                                    if _is_fuzzy_sidebar_row(r)
                                ]
                                if len(d_hits) == 1:
                                    check_cancelled()
                                    clicked = _click_and_verify_sidebar_target(
                                        d_hits[0].screen_target,
                                        chat_name,
                                        (pid, snapshot.window_id),
                                        pre_snapshot=snapshot,
                                        pre_layout=layout,
                                        allow_elided=True,
                                    )
                                    if clicked is not None:
                                        return clicked
                                    break
                                if _is_sidebar_bottom_visible(
                                    snapshot.image_1x, sb, d_rows
                                ):
                                    break
        finally:
            with uninterruptible_cleanup():
                if needs_rewind and not already_at_true_top and sb.width >= 110.0:
                    try:
                        eff_sign = (
                            upward_sign
                            if upward_sign is not None
                            else (_CACHED_UPWARD_SCROLL_SIGN or 1)
                        )
                        prev_rew = last_sig
                        rew_stat = 0
                        for _ in range(max(10, scrolled_steps + 4)):
                            center = snapshot.rect_to_screen_center(sb)
                            for burst_i in range(3):
                                post_scroll(center, eff_sign * 90)
                                if burst_i < 2:
                                    time.sleep(0.015)
                            time.sleep(0.10)
                            main_win = find_main_wechat_window(pid)
                            snapshot = capture_window(main_win)
                            rew_sig = compute_region_signature(
                                snapshot.image_1x,
                                sb,
                                grid_size=(48, 72),
                                insets=(4, 4, 14, 4),
                            )
                            if top_sig_0 and signatures_match(rew_sig, top_sig_0):
                                rewound_to_top = True
                                break
                            if prev_rew and signatures_match(rew_sig, prev_rew):
                                rew_stat += 1
                                if rew_stat >= 2:
                                    rewound_to_top = bool(
                                        top_sig_0 and signatures_match(rew_sig, top_sig_0)
                                    )
                                    break
                            else:
                                rew_stat = 0
                            prev_rew = rew_sig
                    except Exception as exc:  # noqa: BLE001
                        logger.debug(
                            "Failed to rewind sidebar after background chat lookup: %s",
                            exc,
                        )
                if needs_rewind:
                    invalidate_main_window_cache()

    if (
        len(top_elided_rows) == 1
        and not saw_ambiguous_elided
        and not attempted_fuzzy_click
        and rewound_to_top
        and (req_was_elided or not top_elided_rows[0].unread)
    ):
        check_cancelled()
        try:
            top_rows_now = extract_sidebar_chat_rows(
                snapshot, sb, ocr_fn=ocr_region, detect_badges=False
            )
            top_hits_now = [r for r in top_rows_now if _is_fuzzy_sidebar_row(r)]
        except Exception:  # noqa: BLE001
            return None
        if len(top_hits_now) != 1:
            return None
        logger.info(
            "Using unique top-sidebar elided match %r for %r after exact sidebar scan",
            top_hits_now[0].chat_name,
            chat_name,
        )
        return _click_and_verify_sidebar_target(
            top_hits_now[0].screen_target,
            chat_name,
            (pid, snapshot.window_id),
            pre_snapshot=snapshot,
            pre_layout=layout,
            allow_elided=True,
        )
    return None


def open_chat_for_contact(
    chat_name: str,
    expected_kind: Literal["contact", "group"] | None = None,
    force_search: bool = False,
) -> dict[str, Any] | None:
    """
    Open a chat for a given name (contact or group).

    First checks the visible left session list sidebar via OCR and bounded background
    sidebar scrolling; if still not found, briefly borrows foreground focus via
    `require_foreground_session` to query WeChat's `Cmd+F` global search popover and
    immediately restores the user's active application.
    """
    logger.info(
        "Opening chat for name: %s (expected_kind=%s, force_search=%s)",
        chat_name,
        expected_kind,
        force_search,
    )
    if is_sidebar_aggregator_name(chat_name):
        err_code, err_msg = format_non_chat_folder_error(chat_name)
        return {
            "error": err_msg,
            "error_code": err_code,
            "chat_name": chat_name.strip(),
            "candidates": {"contacts": [], "group_chats": []},
        }
    check_cancelled()

    can_scroll_sidebar = False
    if not force_search:
        can_scroll_sidebar = (
            find_chat_element_by_name is _ORIG_FIND_CHAT_ELEMENT_BY_NAME
            and collect_chat_elements is _ORIG_COLLECT_CHAT_ELEMENTS
            and _resolve_routed_wechat_pid() is not None
        )
        if can_scroll_sidebar:
            element = find_chat_element_by_name(chat_name, allow_elided=False)
        else:
            element = find_chat_element_by_name(chat_name)
        if element is not None:
            check_cancelled()
            logger.info("Found chat %r in sidebar, clicking center", chat_name)
            cached = getattr(_TURN_CACHE, "entry", None)
            target_ctx = (
                (cached.pid, cached.snapshot.window_id)
                if cached is not None and cached.snapshot.window_id > 0
                else (
                    getattr(_TURN_CACHE, "last_main_target", None)
                    if (
                        find_chat_element_by_name is _ORIG_FIND_CHAT_ELEMENT_BY_NAME
                        and collect_chat_elements is _ORIG_COLLECT_CHAT_ELEMENTS
                    )
                    else None
                )
            )
            verified = _click_and_verify_sidebar_target(
                element,
                chat_name,
                target_ctx,
                pre_snapshot=cached.snapshot if cached is not None else None,
                pre_layout=cached.layout if cached is not None else None,
                allow_elided=not can_scroll_sidebar,
            )
            if verified is not None:
                return verified

        elif can_scroll_sidebar:
            scrolled_open = _open_chat_via_background_sidebar_scroll(chat_name)
            if scrolled_open is not None:
                return scrolled_open

    check_cancelled()
    logger.info("Chat %r not used from sidebar, using global search", chat_name)
    in_pytest = "PYTEST_CURRENT_TEST" in os.environ
    pid_mocked = _get_running_wechat_pid is not _ORIG_GET_RUNNING_WECHAT_PID
    search_pid = (
        None
        if (in_pytest and not pid_mocked)
        else _get_running_wechat_pid(required=False)
    )
    use_ex = (
        _select_contact_from_search_results is _ORIG_SELECT_CONTACT_FROM_SEARCH_RESULTS
    )
    lease_extra: dict[str, Any] = {"chat_name": chat_name}
    cached_for_lease = getattr(_TURN_CACHE, "entry", None)
    if cached_for_lease is not None and cached_for_lease.snapshot.window_id > 0:
        lease_extra["window_id"] = int(cached_for_lease.snapshot.window_id)
    elif search_pid is not None and is_live_wechat_pid(search_pid):
        try:
            lease_extra["window_id"] = int(
                find_main_wechat_window(search_pid).get("window_id") or 0
            )
        except Exception:  # noqa: BLE001
            pass

    with require_foreground_session(
        search_pid,
        reason="global_search_popup",
        extra=lease_extra,
    ):
        check_cancelled()
        if can_scroll_sidebar and search_pid is not None and is_live_wechat_pid(search_pid):
            # A fully covered Qt window may accept the click or wheel but keep
            # returning pre-input pixels. Recheck once inside the existing lease.
            main_win = find_main_wechat_window(search_pid)
            _raise_main_for_search(search_pid, main_win)
            time.sleep(0.12)
            check_cancelled()
            _check_search_focus(search_pid)
            same, title = can_reuse_open_chat(chat_name)
            if same and title:
                return {"chat_name": title}
            fresh = find_chat_element_by_name(chat_name, allow_elided=False)
            if fresh is not None:
                check_cancelled()
                _check_search_focus(search_pid)
                fresh_cached = getattr(_TURN_CACHE, "entry", None)
                verified = _click_and_verify_sidebar_target(
                    fresh,
                    chat_name,
                    (search_pid, main_win["window_id"]),
                    pre_snapshot=(
                        fresh_cached.snapshot if fresh_cached is not None else None
                    ),
                    pre_layout=(
                        fresh_cached.layout if fresh_cached is not None else None
                    ),
                    allow_elided=False,
                )
                if verified is not None:
                    return verified

        pre_search_pane_open = False
        pre_search_pane_sig: bytes | None = None
        if search_pid is not None and is_live_wechat_pid(search_pid):
            pre_cached = getattr(_TURN_CACHE, "entry", None)
            pre_s = pre_cached.snapshot if pre_cached is not None else None
            pre_l = pre_cached.layout if pre_cached is not None else None
            if (
                (pre_s is None or pre_l is None)
                and _is_pure_emoji_or_symbol_chat_name(chat_name)
            ):
                try:
                    _, pre_s, pre_l = get_or_capture_main_window(
                        activate_fn=lambda: int(search_pid)
                    )
                except Exception:  # noqa: BLE001
                    pre_s, pre_l = None, None
            if pre_s is not None and pre_l is not None:
                pre_search_pane_open = pre_l.chat_header is not None
                pre_search_pane_sig = compute_region_signature(
                    pre_s.image_1x, pre_l.chat_pane
                )

        initial_queries = build_search_queries_for_chat_name(
            chat_name, zero_candidates_on_first=False
        )
        first_q = initial_queries[0][0] if initial_queries else search_query_for_chat_name(chat_name)

        try:
            check_cancelled()
            focus_and_type_search(first_q)
            if use_ex:
                matched_title, candidates, saw_amb = _select_contact_from_search_results_ex(
                    chat_name, expected_kind=expected_kind, require_emoji_evidence=False
                )
            else:
                matched_title, candidates = _select_contact_from_search_results(
                    chat_name, expected_kind=expected_kind
                )
                saw_amb = False

            if matched_title is None and not saw_amb and use_ex:
                zero_first = not (
                    candidates.get("contacts") or candidates.get("group_chats")
                )
                fb_queries = build_search_queries_for_chat_name(
                    chat_name, zero_candidates_on_first=zero_first
                )[1:]
                for fb_q, req_ev in fb_queries:
                    check_cancelled()
                    dismiss_search_popup_if_open()
                    time.sleep(0.12)
                    check_cancelled()
                    focus_and_type_search(fb_q)
                    matched_title, fb_cands, fb_amb = _select_contact_from_search_results_ex(
                        chat_name,
                        expected_kind=expected_kind,
                        require_emoji_evidence=req_ev,
                    )
                    for k_sec in ("contacts", "group_chats"):
                        for c_item in fb_cands.get(k_sec, []):
                            if c_item not in candidates[k_sec]:
                                candidates[k_sec].append(c_item)
                        candidates[k_sec] = candidates[k_sec][:15]
                    if fb_amb:
                        saw_amb = True
                        break
                    if matched_title is not None:
                        break

            if (
                matched_title is None
                and not saw_amb
                and expected_kind is None
                and chat_name.strip().lower() in FILE_TRANSFER_NAMES
            ):
                for alt_query in ("File", "文件传输助手"):
                    check_cancelled()
                    if alt_query.lower() == chat_name.strip().lower():
                        continue
                    dismiss_search_popup_if_open()
                    time.sleep(0.12)
                    check_cancelled()
                    focus_and_type_search(alt_query)
                    matched_title, _ = _select_contact_from_search_results(chat_name)
                    if matched_title is not None:
                        break

            if matched_title is not None:
                logger.info("Opened chat for %s via search results", chat_name)
                if search_pid is not None and is_live_wechat_pid(search_pid):
                    popup_closed = False
                    last_hdr = ""
                    last_snap: WindowSnapshot | None = None
                    last_lay: MainWindowLayout | None = None
                    saw_open_pane = False
                    check_popup_live = (
                        _wx_vis.find_search_popup_window is not _ORIG_FIND_SEARCH_POPUP_WINDOW
                        or find_search_popup_window is not _ORIG_FIND_SEARCH_POPUP_WINDOW
                        or "PYTEST_CURRENT_TEST" not in os.environ
                    )

                    def _verify_selected_header() -> str | None:
                        nonlocal popup_closed, last_hdr, last_snap, last_lay, saw_open_pane
                        check_cancelled()
                        _check_search_focus(search_pid)
                        invalidate_main_window_cache()
                        if get_current_chat_name is not _ORIG_GET_CURRENT_CHAT_NAME:
                            popup_closed = True
                            live_cur = (get_current_chat_name() or "").strip()
                            last_hdr = live_cur
                            if live_cur:
                                saw_open_pane = True
                            if live_cur and _matches_opened_chat_header(
                                live_cur,
                                live_cur,
                                EmojiEdgeFlags(),
                                chat_name,
                                matched_title,
                            ):
                                return (
                                    canonicalize_chat_title(
                                        live_cur, requested_name=chat_name
                                    )
                                    or live_cur
                                )
                            return None

                        try:
                            _, s_chk, lay_chk = get_or_capture_main_window(
                                activate_fn=lambda: int(search_pid)
                            )
                        except Exception:  # noqa: BLE001
                            return None
                        last_snap = s_chk
                        last_lay = lay_chk
                        if check_popup_live:
                            if (
                                _list_search_overlays(
                                    search_pid, s_chk.bounds, min_height=40.0
                                )
                            ):
                                popup_closed = False
                                return None
                        popup_closed = True
                        eff_hdr_rect = _effective_chat_header_rect(lay_chk)
                        if eff_hdr_rect is None:
                            last_hdr = ""
                            return None
                        canon_hdr, _, raw_hdr, hdr_edges = (
                            extract_chat_title_count_and_edges_from_header(
                                s_chk, eff_hdr_rect
                            )
                        )
                        hdr = (canon_hdr or "").strip()
                        eff_raw = (raw_hdr or hdr).strip()
                        last_hdr = eff_raw
                        if lay_chk.chat_header is not None or bool(eff_raw):
                            saw_open_pane = True
                        if eff_raw and _matches_opened_chat_header(
                            eff_raw, hdr, hdr_edges, chat_name, matched_title
                        ):
                            cleaned_hdr = _clean_builtin_ocr_typo(eff_raw)
                            return (
                                canonicalize_chat_title(
                                    cleaned_hdr,
                                    requested_name=chat_name,
                                    edges=hdr_edges,
                                )
                                or _clean_builtin_ocr_typo(hdr)
                            )
                        return None

                    verified_hdr = poll_until(
                        _verify_selected_header,
                        timeout=1.4,
                        interval=0.14,
                        sleep_first=True,
                    )
                    if verified_hdr:
                        matched_title = verified_hdr
                    else:
                        _check_search_focus(search_pid)
                        pane_changed = (
                            _is_pure_emoji_or_symbol_chat_name(
                                chat_name, matched_title
                            )
                            and pre_search_pane_sig is not None
                            and last_snap is not None
                            and last_lay is not None
                            and (
                                not pre_search_pane_open
                                or not signatures_match(
                                    compute_region_signature(
                                        last_snap.image_1x, last_lay.chat_pane
                                    ),
                                    pre_search_pane_sig,
                                )
                            )
                        )
                        if not (
                            popup_closed
                            and not last_hdr
                            and saw_open_pane
                            and pane_changed
                        ):
                            raise WeChatOperationError(
                                "search_interrupted",
                                "Could not verify the selected chat header.",
                            )
                else:
                    time.sleep(0.4)
                return {"chat_name": matched_title}

            if saw_amb:
                amb_msg = (
                    f"Multiple chats match {chat_name!r} after stripping emoji/OCR noise. "
                    "Pass the full Unicode emoji name or set a distinct remark to disambiguate."
                )
                logger.warning(
                    "open_chat_for_contact(%s) detected ambiguous sibling chats",
                    chat_name,
                )
                return {
                    "error": amb_msg,
                    "error_code": "ambiguous_chat_match",
                    "chat_name": chat_name,
                    "candidates": candidates,
                }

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
            with uninterruptible_cleanup():
                try:
                    dismiss_search_popup_if_open()
                except Exception:  # noqa: BLE001
                    pass
            logger.exception(
                "Error while selecting chat %s from search results: %s",
                chat_name,
                exc,
            )
            raise
        except BaseException:
            with uninterruptible_cleanup():
                try:
                    dismiss_search_popup_if_open()
                except Exception:  # noqa: BLE001
                    pass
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


_AX_GET_WINDOW_LOCK = threading.Lock()
_AX_GET_WINDOW_LOADED = False
_AX_GET_WINDOW_FN: Any = None
_AXUIELEMENT_REF_TYPE: Any = getattr(_AS_MOD, "AXUIElementRef", None)


def _get_ax_window_fn() -> Any:
    global _AX_GET_WINDOW_LOADED, _AX_GET_WINDOW_FN
    if _AX_GET_WINDOW_LOADED:
        return _AX_GET_WINDOW_FN
    with _AX_GET_WINDOW_LOCK:
        if not _AX_GET_WINDOW_LOADED:
            try:
                ns: dict[str, Any] = {}
                objc.loadBundleFunctions(
                    _AS_MOD.__bundle__,
                    ns,
                    [("_AXUIElementGetWindow", b"i^{__AXUIElement=}o^I")],
                )
                _AX_GET_WINDOW_FN = ns.get("_AXUIElementGetWindow")
            except Exception:  # noqa: BLE001
                _AX_GET_WINDOW_FN = None
            _AX_GET_WINDOW_LOADED = True
    return _AX_GET_WINDOW_FN


def get_ax_window_id(ax_win: Any) -> int | None:
    """Return the exact `CGWindowID` backing an `AXUIElementRef`, or `None` on non-AX fakes."""
    if ax_win is None:
        return None
    if _AXUIELEMENT_REF_TYPE is not None and type(ax_win) is not _AXUIELEMENT_REF_TYPE:
        return None
    fn = _get_ax_window_fn()
    if fn is None:
        return None
    try:
        err, wid = fn(ax_win, None)
        if int(err) == 0 and int(wid) > 0:
            return int(wid)
    except Exception:  # noqa: BLE001
        return None
    return None


def find_ax_window_by_id(
    pid: int,
    window_id: int,
    *,
    expected_title: str = "",
    expected_bounds: Rect | None = None,
    exclude_main: bool = True,
) -> Any | None:
    """
    Bind a WeChat `CGWindowID` to its live `AXWindow` `AXUIElement`:
    - Tier 1: exact 1-to-1 `_AXUIElementGetWindow(ax_win) == window_id` (immune to
      Stage Manager thumbnail `cg_bounds` vs logical `AXSize` divergence).
    - Tier 2 fallback (unit-test fakes or unavailable private symbol): unique exact
      `AXTitle` match (without `L1 <= 48` size filtering), falling back to `(pos, size)`
      L1 proximity `<= 48pt`.
    """
    try:
        app_ref = AXUIElementCreateApplication(int(pid))
        ax_windows = list(ax_get(app_ref, "AXWindows") or [])
    except Exception:  # noqa: BLE001
        return None
    if not ax_windows:
        return None

    target_wid = int(window_id)
    unresolved: list[Any] = []
    for ax_win in ax_windows:
        awid = get_ax_window_id(ax_win)
        if awid == target_wid:
            return ax_win
        if awid is None:
            unresolved.append(ax_win)
    if not unresolved:
        return None

    want_title = expected_title.strip()
    eff_exclude_main = exclude_main and (want_title not in MAIN_WINDOW_TITLES)
    filtered: list[tuple[str, Any]] = []
    for ax_win in unresolved:
        ax_t = str(ax_get(ax_win, "AXTitle") or "").strip()
        if eff_exclude_main and ax_t in MAIN_WINDOW_TITLES:
            continue
        filtered.append((ax_t, ax_win))

    if want_title:
        exact_matches = [ax_w for ax_t, ax_w in filtered if ax_t == want_title]
        if len(exact_matches) == 1:
            return exact_matches[0]
        pool = [(want_title, ax_w) for ax_w in exact_matches] if exact_matches else filtered
    else:
        pool = filtered

    if expected_bounds is not None:
        ranked: list[tuple[int, float, Any]] = []
        for ax_t, ax_w in pool:
            pos = axvalue_to_point(ax_get(ax_w, "AXPosition"))
            sz = axvalue_to_size(ax_get(ax_w, "AXSize"))
            if pos is None or sz is None:
                continue
            dist = (
                abs(pos[0] - expected_bounds.x)
                + abs(pos[1] - expected_bounds.y)
                + abs(sz[0] - expected_bounds.width)
                + abs(sz[1] - expected_bounds.height)
            )
            t_rank = 0 if (want_title and ax_t == want_title) else 1
            if dist <= 48.0:
                ranked.append((t_rank, dist, ax_w))
        if ranked:
            ranked.sort(key=lambda item: (item[0], item[1]))
            return ranked[0][2]

    return None


def ax_set_window_position(ax_win: Any, x: float, y: float) -> bool:
    """Set `kAXPositionAttribute` on `ax_win` in logical Quartz screen coordinates."""
    if ax_win is None:
        return False
    try:
        pt_val = AXValueCreate(kAXValueCGPointType, Quartz.CGPoint(float(x), float(y)))
        if pt_val is None:
            return False
        return int(AXUIElementSetAttributeValue(ax_win, "AXPosition", pt_val)) == 0
    except Exception:  # noqa: BLE001
        return False


def ax_set_window_size(ax_win: Any, width: float, height: float) -> bool:
    """Set `kAXSizeAttribute` on `ax_win` in logical points."""
    if ax_win is None:
        return False
    try:
        sz_val = AXValueCreate(
            kAXValueCGSizeType, Quartz.CGSize(float(width), float(height))
        )
        if sz_val is None:
            return False
        return int(AXUIElementSetAttributeValue(ax_win, "AXSize", sz_val)) == 0
    except Exception:  # noqa: BLE001
        return False


def ax_unminimize_window_if_needed(ax_win: Any) -> bool:
    """Clear `AXMinimized` on `ax_win` when minimized to the Dock."""
    if ax_win is None:
        return False
    try:
        if bool(ax_get(ax_win, "AXMinimized")):
            return int(AXUIElementSetAttributeValue(ax_win, "AXMinimized", False)) == 0
    except Exception:  # noqa: BLE001
        return False
    return False


def is_stage_manager_enabled() -> bool:
    """
    Return True when macOS Stage Manager (`com.apple.WindowManager` `GloballyEnabled`)
    is currently active, synchronizing preferences in long-lived MCP server processes
    and returning `False` by default inside `pytest` so unit tests stay host-hermetic.
    """
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    try:
        import CoreFoundation

        CoreFoundation.CFPreferencesAppSynchronize("com.apple.WindowManager")
        val = CoreFoundation.CFPreferencesCopyAppValue(
            "GloballyEnabled", "com.apple.WindowManager"
        )
        if val is None:
            return False
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return val != 0
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "yes", "on")
        return bool(val)
    except Exception:  # noqa: BLE001
        return False


@dataclass
class WindowRecoveryState:
    """Mutable session-level record of window un-shelving / geometry normalization."""

    attempted_recovery: bool = False
    used_foreground_lease: bool = False
    moved_position: bool = False
    resized_window: bool = False
    original_ax_position: tuple[float, float] | None = None
    original_ax_size: tuple[float, float] | None = None
    stage_reached: str = "fast_path"


@dataclass(frozen=True)
class NormalizedWindowSession:
    """Validated, capturable window dictionary + initial `WindowSnapshot` + recovery metadata."""

    window: dict[str, Any]
    snapshot: WindowSnapshot
    state: WindowRecoveryState


def ensure_window_capturable(
    pid: int,
    window_info: dict[str, Any],
    *,
    anchor_bounds: Rect | None = None,
    session_stack: ExitStack | None = None,
    recovery_state: WindowRecoveryState | None = None,
    min_width: float = 420.0,
    min_height: float = 420.0,
    default_size: tuple[float, float] = (560.0, 720.0),
    reason: str = "expand_collapsed_window",
) -> NormalizedWindowSession:
    """
    Ensure `window_info` is expanded, positioned on an active display, and capturable:
    - Fast Path: healthy geometry captures directly with 0 extra `list_wechat_windows` / AX calls.
    - Stage 1 (Background, 0 focus steal): normalizes `AXSize` / `AXPosition` onto
      `anchor_bounds`'s display and issues `AXRaise`, recovering multi-display Stage Manager
      thumbnails and off-screen windows left behind by disconnected monitors.
    - Stage 2 (Scoped `require_foreground_session` fallback): promotes `(pid, wid)` onto
      the active Stage Manager stage when another app owns the single display's stage,
      holding the lease inside `session_stack` until the caller's `finally` cleanup.
    """
    state = recovery_state if recovery_state is not None else WindowRecoveryState()
    wid = int(window_info["window_id"])
    w_title = str(window_info.get("title") or "")
    cur_bounds: Rect = window_info["bounds"]

    check_displays = is_live_wechat_pid(pid) or (
        _wx_vis.get_active_display_bounds is not _wx_vis._ORIG_GET_ACTIVE_DISPLAY_BOUNDS
    )
    displays = _wx_vis.get_active_display_bounds() if check_displays else []

    last_err: Exception | None = None
    if _wx_vis.is_window_geometry_usable(
        cur_bounds, displays, min_width=min_width, min_height=min_height
    ):
        try:
            snap0 = _wx_vis.capture_window(window_info)
            return NormalizedWindowSession(
                window=window_info, snapshot=snap0, state=state
            )
        except Exception as exc:  # noqa: BLE001
            if find_wechat_operation_error(exc) is not None:
                raise
            last_err = exc

    state.attempted_recovery = True
    if state.stage_reached == "fast_path":
        state.stage_reached = "stage1"

    expected_final_size: list[tuple[float, float] | None] = [None]
    prev_usable_bounds: list[Rect | None] = [None]

    def _normalize_via_ax(ax_w: Any, *, set_main: bool) -> None:
        if ax_w is None:
            return
        ax_unminimize_window_if_needed(ax_w)
        cur_pos = axvalue_to_point(ax_get(ax_w, "AXPosition"))
        cur_sz = axvalue_to_size(ax_get(ax_w, "AXSize"))
        if state.original_ax_position is None and cur_pos is not None:
            state.original_ax_position = cur_pos
        if state.original_ax_size is None and cur_sz is not None:
            state.original_ax_size = cur_sz

        t_disp = _wx_vis.select_target_display(anchor_bounds, displays)
        bw, bh = cur_sz if cur_sz is not None else default_size
        max_w = (
            max(min_width, t_disp.width - 32.0)
            if t_disp is not None
            else max(bw, default_size[0])
        )
        max_h = (
            max(min_height, t_disp.height - 60.0)
            if t_disp is not None
            else max(bh, default_size[1])
        )
        need_resize = (
            cur_sz is None
            or bw < min_width
            or bh < min_height
            or (t_disp is not None and (bw > max_w or bh > max_h))
        )
        tw = min(max(bw, default_size[0]), max_w) if need_resize else bw
        th = min(max(bh, default_size[1]), max_h) if need_resize else bh
        expected_final_size[0] = (tw, th)
        if need_resize and cur_sz != (tw, th):
            if ax_set_window_size(ax_w, tw, th):
                state.resized_window = True

        if t_disp is not None:
            ax_rect = (
                Rect(cur_pos[0], cur_pos[1], tw, th) if cur_pos is not None else None
            )
            pos_ok = ax_rect is not None and _wx_vis.is_window_geometry_usable(
                ax_rect, [t_disp], min_width=min_width, min_height=min_height
            )
            if not pos_ok:
                dest = _wx_vis.compute_target_window_origin(
                    (tw, th), anchor_bounds, [t_disp]
                )
                if dest is not None and ax_set_window_position(ax_w, dest[0], dest[1]):
                    state.moved_position = True

        try:
            AXUIElementPerformAction(ax_w, "AXRaise")
        except Exception:  # noqa: BLE001
            pass
        if set_main:
            try:
                AXUIElementSetAttributeValue(ax_w, "AXMain", True)
            except Exception:  # noqa: BLE001
                pass

    def _find_live_usable() -> dict[str, Any] | None:
        live = next(
            (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == wid),
            None,
        )
        if live is None:
            return None
        b: Rect = live["bounds"]
        if not _wx_vis.is_window_geometry_usable(
            b, displays, min_width=min_width, min_height=min_height
        ):
            prev_usable_bounds[0] = None
            return None
        exp_sz = expected_final_size[0]
        prev_b = prev_usable_bounds[0]
        prev_usable_bounds[0] = b
        if exp_sz is not None and (
            b.width < exp_sz[0] - 6.0 or b.height < exp_sz[1] - 6.0
        ):
            # Still mid-flight in Stage Manager's ~0.25s zoom animation unless settled across 2 polls.
            if prev_b is None or (
                abs(b.width - prev_b.width) > 1.5
                or abs(b.height - prev_b.height) > 1.5
            ):
                return None
        if not live.get("title") and w_title:
            return {**live, "title": w_title}
        return live

    # Stage 1: Background zero-focus-steal normalization + AXRaise
    ax_win = find_ax_window_by_id(
        pid,
        wid,
        expected_title=w_title,
        expected_bounds=cur_bounds,
        exclude_main=True,
    )
    _normalize_via_ax(ax_win, set_main=False)
    live1 = poll_until(_find_live_usable, timeout=0.50, interval=0.06, sleep_first=True)
    if live1 is not None:
        if is_live_wechat_pid(pid):
            time.sleep(0.08)
        live1b = _find_live_usable() or live1
        try:
            snap1 = _wx_vis.capture_window(live1b)
            return NormalizedWindowSession(
                window=live1b, snapshot=snap1, state=state
            )
        except Exception as exc:  # noqa: BLE001
            if find_wechat_operation_error(exc) is not None:
                raise
            last_err = exc

    # Stage 2: Session-scoped foreground lease fallback (single-display Stage Manager)
    state.stage_reached = "stage2"
    local_stack = ExitStack()
    active_stack = session_stack if session_stack is not None else local_stack
    try:
        with target_window_context(pid, wid):
            if not is_in_foreground_lease():
                active_stack.enter_context(
                    require_foreground_session(
                        pid,
                        reason=reason,
                        allow_hid_input=False,
                        activate_on_enter=True,
                        extra={"window_id": wid},
                    )
                )
                state.used_foreground_lease = True
            focus_frontmost_window(pid, wid)
            ax_win2 = ax_win or find_ax_window_by_id(
                pid,
                wid,
                expected_title=w_title,
                expected_bounds=cur_bounds,
                exclude_main=True,
            )
            _normalize_via_ax(ax_win2, set_main=True)

        live2 = poll_until(
            _find_live_usable, timeout=0.75, interval=0.06, sleep_first=True
        )
        if live2 is not None:
            if is_live_wechat_pid(pid):
                time.sleep(0.08)
            live2b = _find_live_usable() or live2
            try:
                snap2 = _wx_vis.capture_window(live2b)
                return NormalizedWindowSession(
                    window=live2b, snapshot=snap2, state=state
                )
            except Exception as exc:  # noqa: BLE001
                if find_wechat_operation_error(exc) is not None:
                    raise
                last_err = exc
    finally:
        local_stack.close()

    if last_err is not None:
        raise last_err
    latest_win = next(
        (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == wid),
        window_info,
    )
    raise WindowCaptureError(
        f"WeChat window {wid} remained collapsed or off-screen ({latest_win['bounds']}) "
        "after Stage 1/2 normalization.",
        extra={"window_id": wid},
    )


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
_CALIBRATED_SIGN_TRANSPORT: tuple[int, str] | None = None
_PIXEL_SCROLL_UNIT_PX: int = 14


def _active_scroll_transport_tag() -> str:
    if (
        is_routed_backend_available()
        and CGEventPost is _ORIG_CGEVENT_POST
        and is_live_wechat_pid(_get_running_wechat_pid(required=False))
    ):
        return "routed"
    return "hid"


def _sync_scroll_calibration_transport() -> None:
    global _CACHED_UPWARD_SCROLL_SIGN, _CACHED_PX_PER_LINE, _CALIBRATED_SIGN_TRANSPORT
    if _CACHED_UPWARD_SCROLL_SIGN is None or _CALIBRATED_SIGN_TRANSPORT is None:
        return
    cal_sign, cal_tag = _CALIBRATED_SIGN_TRANSPORT
    if cal_sign == _CACHED_UPWARD_SCROLL_SIGN and cal_tag != _active_scroll_transport_tag():
        _CACHED_UPWARD_SCROLL_SIGN = None
        _CACHED_PX_PER_LINE = 14.0
        _CALIBRATED_SIGN_TRANSPORT = None


def compute_scroll_lines(
    target_pixels: float, min_lines: int = 2, max_lines: int = 64
) -> int:
    """
    Convert a desired logical-pixel scroll step into `post_scroll` units using the
    empirically calibrated pixels-per-unit gain (adapting to smooth-scroll tools like Mos).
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
    global _CACHED_UPWARD_SCROLL_SIGN, _CACHED_PX_PER_LINE, _CALIBRATED_SIGN_TRANSPORT
    _sync_scroll_calibration_transport()
    if _CACHED_UPWARD_SCROLL_SIGN is not None:
        return _CACHED_UPWARD_SCROLL_SIGN

    snap0 = capture_window(window_info)
    center = snap0.rect_to_screen_center(scroll_area)
    prof0 = compute_row_profile(snap0.image_1x, scroll_area)
    if len(prof0) < 32:
        return 1

    # Two-step additive probe stays well inside max_shift even on compact/short viewports
    # with smooth-scroll tools, rejects periodic bubble aliasing via dy1 + dy2 ~= dy_total,
    # and restores viewport cleanly.
    probe = max(1, min(4, len(prof0) // 220))
    cal_ratio = 0.72 if len(prof0) < 140 else 0.5
    max_measurable = max_vertical_shift_for_profile(len(prof0), cal_ratio)
    boundary_fallback_sign: int | None = None
    boundary_fallback_gain: float | None = None

    for trial_delta in (probe, -probe):
        post_scroll(center, trial_delta)
        time.sleep(0.20)
        snap1 = capture_window(window_info)
        prof1 = compute_row_profile(snap1.image_1x, scroll_area)
        dy1 = estimate_vertical_shift(prof0, prof1, max_shift_ratio=cal_ratio)
        if dy1 == 0:
            prof0 = prof1
            continue

        post_scroll(center, trial_delta)
        time.sleep(0.20)
        snap2 = capture_window(window_info)
        prof2 = compute_row_profile(snap2.image_1x, scroll_area)
        dy2 = estimate_vertical_shift(prof1, prof2, max_shift_ratio=cal_ratio)
        dy_tot = estimate_vertical_shift(prof0, prof2, max_shift_ratio=cal_ratio)

        stepped_restore = (abs(dy1) + abs(dy2)) > max_measurable
        prof_mid: list[Any] | None = None
        if stepped_restore:
            post_scroll(center, -trial_delta)
            time.sleep(0.20)
            prof_mid = compute_row_profile(
                capture_window(window_info).image_1x, scroll_area
            )
            post_scroll(center, -trial_delta)
            time.sleep(0.20)
        else:
            post_scroll(center, -2 * trial_delta)
            time.sleep(0.22)
        prof_restored: list[Any] | None = None

        same_dir_two_step = dy2 != 0 and (dy1 > 0) == (dy2 > 0)
        if same_dir_two_step and not stepped_restore:
            consistent_two_step = (
                dy_tot == 0
                or abs(dy_tot - (dy1 + dy2)) <= max(10, abs(dy1 + dy2) // 3)
            )
        elif same_dir_two_step and prof_mid is not None:
            # Total two-step displacement exceeds estimate_vertical_shift's window;
            # confirm polarity via the single-step intermediate restore displacement.
            dy_back_check = estimate_vertical_shift(
                prof2, prof_mid, max_shift_ratio=cal_ratio
            )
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
            _CALIBRATED_SIGN_TRANSPORT = (
                _CACHED_UPWARD_SCROLL_SIGN,
                _active_scroll_transport_tag(),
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
            dy_back = estimate_vertical_shift(
                prof2, ref_prof, max_shift_ratio=cal_ratio
            )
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
        _CALIBRATED_SIGN_TRANSPORT = (
            _CACHED_UPWARD_SCROLL_SIGN,
            _active_scroll_transport_tag(),
        )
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
    Post a pixel-unit scroll-wheel event at the given global screen position.

    WeChat 4.2 clamps discrete `kCGScrollEventUnitLine` events to a fixed ~90pt notch
    regardless of magnitude, whereas `kCGScrollEventUnitPixel` scrolls smoothly by the
    requested pixel distance. Scaling `delta_lines` by `_PIXEL_SCROLL_UNIT_PX` preserves
    unit semantics while enabling multi-bubble half-page steps and fast bottom parking.
    """
    invalidate_main_window_cache()
    _sync_scroll_calibration_transport()
    cx, cy = center
    pixel_delta = int(round(delta_lines * _PIXEL_SCROLL_UNIT_PX))
    routed_pid = _resolve_routed_wechat_pid()
    if routed_pid is not None and post_routed_scroll(
        routed_pid, float(cx), float(cy), pixel_delta
    ):
        return
    event = CGEventCreateScrollWheelEvent(
        None, kCGScrollEventUnitPixel, 1, pixel_delta
    )
    CGEventSetLocation(event, CGPoint(float(cx), float(cy)))
    CGEventPost(kCGHIDEventTap, event)
