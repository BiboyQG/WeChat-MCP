from __future__ import annotations

import calendar
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, timedelta
import math
import re
import time
from typing import Any, Literal

from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    kAXCloseButtonAttribute,
    kAXMainAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXRaiseAction,
    kAXSizeAttribute,
    kAXTitleAttribute,
    kAXWindowsAttribute,
)
from PIL import Image, ImageDraw, ImageFont, ImageStat
import Quartz

from . import wechat_accessibility as _wx_ax
from . import wechat_vision as _wx_vis
from .chat_history_dates import (
    parse_history_date_banner,
    parse_iso_date_arg,
    resolve_date_timeline_entry_date,
    resolve_media_bucket_range,
    resolve_wechat_date_with_year_flag,
)
from .chat_title_utils import (
    canonicalize_chat_title,
    format_non_chat_folder_error,
    is_sidebar_aggregator_name,
    normalize_cjk_script,
)
from .edit_chat_info_utils import (
    OpenedDrawer,
    _capture_open_drawer,
    _clean_label_text,
    _close_drawer_and_overlays,
    _snapshot_overlay_ids,
)
from .forwarded_messages_utils import (
    ForwardedSubMessage,
    _is_point_unoccluded_for_window,
    _raise_window_by_id,
    ensure_main_window_frontmost,
    merge_newer_forwarded_messages,
    parse_wechat_size_to_bytes,
)
from .get_chat_info_utils import BUILTIN_NO_DRAWER_CHAT_NAMES
from .logging_config import logger
from .operation_monitor import (
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from .publish_moment_utils import _detect_nav_rail_icon_slots
from .search_chat_messages_utils import (
    MAX_SEARCH_LEFT_SCROLLS,
    SearchChatMessagesError,
    _DETAIL_TIMESTAMP_RE,
    _LeftPaneSingleClicker,
    _NO_RESULTS_RE,
    _locate_and_click_chat_history_in_popup,
    _normalize_search_timestamp,
    _scroll_left_pane,
    _select_left_row_and_wait_detail,
    _wait_for_search_msg_window,
    close_owned_search_msg_window,
    detect_search_msg_window_layout,
    is_matching_search_chat_name,
    is_primary_or_highlight_text_box,
    parse_search_detail_entries,
    parse_search_msg_left_rows,
    verify_chat_exists_zero_click,
)
from .wechat_errors import (
    WeChatOperationError,
    find_structured_runtime_error,
    find_wechat_operation_error,
)
from .wechat_input import (
    ensure_foreground_active,
    focus_frontmost_window,
    invalidate_slps_focus,
    is_in_foreground_lease,
    is_macos_screen_locked,
    passive_click_context,
    require_foreground_session,
    target_window_context,
    type_routed_unicode_text,
)
from .wechat_vision import (
    MAIN_WINDOW_TITLES,
    OCRTextBox,
    Rect,
    WindowSnapshot,
    _find_horizontal_divider,
    _visual_text_units,
    compute_region_signature,
    compute_row_profile,
    estimate_vertical_shift,
    is_aux_preview_window_title,
    is_chat_history_window_title,
    is_per_chat_search_window_title,
    is_primary_text_box,
    is_search_msg_window_title,
    parse_per_chat_search_window_title,
    signatures_match,
)

_ORIG_LIST_WECHAT_WINDOWS = _wx_vis.list_wechat_windows
_ORIG_FIND_WECHAT_WINDOW_BY_ID = _wx_vis.find_wechat_window_by_id

HistoryCategory = Literal[
    "all", "files", "media", "links", "music", "mini_programs", "channels"
]

VALID_HISTORY_CATEGORIES: tuple[str, ...] = (
    "all",
    "files",
    "media",
    "links",
    "music",
    "mini_programs",
    "channels",
)

_DEFAULT_MAX_HISTORY_SCROLLS = 35
MAX_HISTORY_SCROLLS = _DEFAULT_MAX_HISTORY_SCROLLS
MAX_HISTORY_SCROLLS_CAP = 250
MAX_FASTFORWARD_SCROLLS = 60
MAX_CALENDAR_MONTHS_SCAN = 36


def _compute_history_max_scrolls(needed_count: int) -> int:
    """Scale per-chat history scroll budget with `needed_count` (`offset + limit + 1`)."""
    base = max(0, int(MAX_HISTORY_SCROLLS))
    if base < _DEFAULT_MAX_HISTORY_SCROLLS:
        return base
    cap = max(MAX_HISTORY_SCROLLS_CAP, base)
    return min(cap, max(base, math.ceil(max(1, needed_count) * 0.85) + 16))

_HISTORY_EMPTY_RE = re.compile(
    r"^(?:"
    r"No\s+content|No\s+results?\s+found|No\s+chat\s+history.*"
    r"|无内容|無內容|暂无内容|暫無內容|无结果|無結果|无相关结果|無相關結果|暂无相关结果|暫無相關結果"
    r"|(?:未|没有|沒有)找到相[关關](?:结果|結果|聊天[记記][录錄]|内容|內容)"
    r")$",
    re.IGNORECASE,
)

_DRAWER_SEARCH_HISTORY_LABELS = frozenset(
    {
        "search chat history",
        "查找聊天内容",
        "尋找聊天內容",
        "查找聊天记录",
        "尋找聊天記錄",
        "搜索聊天记录",
        "搜尋聊天記錄",
    }
)
_DRAWER_FORBIDDEN_CLEAR_LABELS = frozenset(
    {
        "clear chat history",
        "清空聊天记录",
        "清空聊天記錄",
    }
)

_TAB_ALIASES: dict[str, tuple[str, ...]] = {
    "files": ("files", "文件", "檔案"),
    "media": (
        "media",
        "photos & videos",
        "图片与视频",
        "圖片與影片",
        "图片和视频",
    ),
    "links": ("links", "链接", "連結"),
    "music": ("music & audio", "music", "音乐与音频", "音樂與音訊", "音乐", "音樂"),
    "mini_programs": ("mini programs", "小程序", "小程式"),
    "channels": ("channels", "视频号", "影音號"),
    "date": ("date", "日期"),
}
_ORDERED_TAB_KEYS: tuple[str, ...] = (
    "files",
    "media",
    "links",
    "music",
    "mini_programs",
    "channels",
    "date",
)
_SEARCH_PLACEHOLDER_RE = re.compile(
    r"^(?:[QqOo0•·∙●🔍🔎]\s*)?(?:[|｜丨¦]\s*)?(?:search(?:\s+for\s+text\s+in\s+images)?|搜索|搜尋)(?:\s*[|｜丨¦🎤🎙])?$",
    re.IGNORECASE,
)
_PIPE_SPLIT_RE = re.compile(r"\s*[|｜丨¦]\s*")
_VIDEO_DURATION_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
_OK_LABELS = frozenset({"ok", "confirm", "确定", "確定", "完成"})
_CANCEL_LABELS = frozenset({"cancel", "取消"})
_TRIM_TAB_CHEVRONS_RE = re.compile(r"^[<＜‹«\s]+|[>＞›»\s]+$")


class SearchChatHistoryError(Exception):
    """Structured domain error raised during per-chat history & category/date search."""

    def __init__(
        self,
        error_code: str,
        message: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.extra = dict(extra) if extra else {}


@dataclass(frozen=True)
class PerChatHistoryLayout:
    """Detected geometry of WeChat's standalone `Chat history of/with "<chat>"` window."""

    window_size: tuple[int, int]
    divider_y: float
    search_bar: Rect
    tab_bar: Rect
    list_area: Rect


def validate_search_chat_history_arguments(
    chat_name: Any = None,
    category: Any = "all",
    query: Any = None,
    date_from: Any = None,
    date_to: Any = None,
    limit: Any = 20,
    offset: Any = 0,
) -> tuple[str | None, str, str | None, date | None, date | None, int, int]:
    """Validate and normalize `search_chat_history` inputs before any GUI access."""
    cleaned_chat: str | None = None
    if chat_name is not None:
        if not isinstance(chat_name, str) or not chat_name.strip():
            raise SearchChatHistoryError(
                "invalid_argument",
                "chat_name must be a non-empty string or None",
                {"chat_name": chat_name},
            )
        cleaned_chat = chat_name.strip()
        if is_sidebar_aggregator_name(cleaned_chat):
            err_code, err_msg = format_non_chat_folder_error(cleaned_chat)
            raise SearchChatHistoryError(
                err_code,
                err_msg,
                {"chat_name": cleaned_chat},
            )

    if not isinstance(category, str) or category.strip().lower() not in VALID_HISTORY_CATEGORIES:
        raise SearchChatHistoryError(
            "invalid_argument",
            f"category must be one of {list(VALID_HISTORY_CATEGORIES)}",
        )
    norm_cat = category.strip().lower()

    cleaned_query: str | None = None
    if query is not None:
        if not isinstance(query, str) or not query.strip():
            raise SearchChatHistoryError(
                "invalid_argument",
                "query must be a non-empty string or None",
            )
        cleaned_query = query.strip()

    try:
        parsed_from = parse_iso_date_arg(date_from, "date_from")
        parsed_to = parse_iso_date_arg(date_to, "date_to")
    except ValueError as exc:
        raise SearchChatHistoryError("invalid_argument", str(exc)) from exc

    if parsed_from is not None and parsed_to is not None and parsed_from > parsed_to:
        raise SearchChatHistoryError(
            "invalid_argument",
            f"date_from ({parsed_from.isoformat()}) cannot be after date_to ({parsed_to.isoformat()})",
        )

    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise SearchChatHistoryError(
            "invalid_argument",
            "limit must be an integer between 1 and 100",
        )
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise SearchChatHistoryError(
            "invalid_argument",
            "offset must be a non-negative integer",
        )

    return (
        cleaned_chat,
        norm_cat,
        cleaned_query,
        parsed_from,
        parsed_to,
        limit,
        offset,
    )


def detect_per_chat_history_layout(image_1x: Image.Image) -> PerChatHistoryLayout:
    """Detect the search bar, category tab strip, and scrollable content list."""
    w, h = image_1x.size
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    raw = rgb.tobytes()

    x_start = min(max(8, w - 12), 16)
    x_end = max(x_start + 12, w - 16)
    x_samples = range(x_start, x_end, max(2, (x_end - x_start) // 140))
    div_y = _find_horizontal_divider(
        raw,
        w,
        y_min=min(108, max(72, h - 40)),
        y_max=min(176, max(120, h - 32)),
        x_samples=x_samples,
        min_edge_ratio=0.70,
        pick_first=True,
    )
    divider_y = float(div_y if div_y is not None else 138.0)
    search_bar = Rect(16.0, 42.0, max(40.0, float(w) - 32.0), 48.0)
    tab_y0 = 92.0
    tab_bar = Rect(12.0, tab_y0, max(40.0, float(w) - 24.0), max(24.0, divider_y - tab_y0))
    list_area = Rect(
        0.0,
        divider_y + 2.0,
        float(w),
        max(40.0, float(h) - (divider_y + 2.0)),
    )
    return PerChatHistoryLayout(
        window_size=(w, h),
        divider_y=divider_y,
        search_bar=search_bar,
        tab_bar=tab_bar,
        list_area=list_area,
    )


def _is_history_empty_boxes(boxes: list[OCRTextBox]) -> bool:
    for b in boxes:
        cleaned = " ".join(b.text.strip().split())
        if cleaned and (_HISTORY_EMPTY_RE.match(cleaned) or _NO_RESULTS_RE.match(cleaned)):
            return True
    return False


def _list_all_pid_cgwindows(
    pid: int,
    *,
    min_width: float = 28.0,
    min_height: float = 24.0,
) -> list[dict[str, Any]]:
    """List all visible on-screen CGWindows owned by `pid` across all window layers."""
    opts = (
        Quartz.kCGWindowListOptionOnScreenOnly
        | Quartz.kCGWindowListExcludeDesktopElements
    )
    raw_list = Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []
    out: list[dict[str, Any]] = []
    for info in raw_list:
        if info.get("kCGWindowOwnerPID") != pid:
            continue
        if float(info.get("kCGWindowAlpha", 1.0)) <= 0.01:
            continue
        b_dict = info.get("kCGWindowBounds") or {}
        bw = float(b_dict.get("Width", 0.0))
        bh = float(b_dict.get("Height", 0.0))
        if bw < min_width or bh < min_height:
            continue
        out.append(
            {
                "window_id": int(info.get("kCGWindowNumber", 0)),
                "layer": int(info.get("kCGWindowLayer", 0)),
                "title": str(info.get("kCGWindowName") or ""),
                "bounds": Rect(
                    float(b_dict.get("X", 0.0)),
                    float(b_dict.get("Y", 0.0)),
                    bw,
                    bh,
                ),
            }
        )
    return out


@dataclass
class _PerChatSessionState:
    """Tracks per-chat history window ownership & normalization state for `finally:` cleanup."""

    pwid: int | None = None
    owned_by_us: bool = False
    clicked_open_trigger: bool = False
    closed: bool = False
    reused_window_at_top: bool = True
    recovery: _wx_ax.WindowRecoveryState = field(
        default_factory=_wx_ax.WindowRecoveryState
    )


def _should_use_ax_window_fallback(pid: int) -> bool:
    """Return True when live `AXWindows` fallback discovery is allowed without bypassing unit-test mocks."""
    if (
        _probe_per_chat_window_via_ax
        is not _ORIG_PROBE_PER_CHAT_WINDOW_VIA_AX
    ):
        return True
    return (
        _wx_ax.is_live_wechat_pid(pid)
        and _wx_vis.list_wechat_windows is _ORIG_LIST_WECHAT_WINDOWS
    )


def _snapshot_live_ax_window_ids(pid: int) -> set[int] | None:
    if not _wx_ax.is_live_wechat_pid(pid):
        return None
    wids: set[int] = set()
    try:
        app_ref = AXUIElementCreateApplication(pid)
        for ax_win in _wx_ax.ax_get(app_ref, kAXWindowsAttribute) or []:
            awid = _wx_ax.get_ax_window_id(ax_win)
            if awid is not None and awid > 0:
                wids.add(awid)
    except Exception:  # noqa: BLE001
        return None
    return wids or None


def _probe_per_chat_window_via_ax(
    pid: int,
    main_wid: int,
    *,
    target_chats: Sequence[str],
    pre_ax_wids: set[int] | None = None,
) -> tuple[dict[str, Any], str, bool] | None:
    """
    Controlled `AXWindows` fallback for live `UniqueChatSearchMsgWindow` discovery when
    a window is minimized to the Dock, on another Space, or its `kCGWindowName` lags `AXTitle`.
    Never uses `kCGWindowListOptionAll` (which exposes closed Qt zombie windows).
    """
    cleaned_targets = [t.strip() for t in target_chats if t and t.strip()]
    try:
        app_ref = AXUIElementCreateApplication(pid)
        ax_windows = list(_wx_ax.ax_get(app_ref, kAXWindowsAttribute) or [])
    except Exception:  # noqa: BLE001
        return None
    if not ax_windows:
        return None

    onscreen_by_id = {
        int(w["window_id"]): w for w in _wx_vis.list_wechat_windows(pid)
    }
    matches: list[tuple[dict[str, Any], str, bool]] = []
    for ax_win in ax_windows:
        awid = _wx_ax.get_ax_window_id(ax_win)
        if awid is None or awid <= 0 or awid == main_wid:
            continue
        ax_t = str(_wx_ax.ax_get(ax_win, kAXTitleAttribute) or "").strip()
        if not ax_t or ax_t in MAIN_WINDOW_TITLES:
            continue
        is_new = bool(pre_ax_wids) and awid not in pre_ax_wids
        parsed = parse_per_chat_search_window_title(ax_t)
        matched_title: str | None = None
        if parsed is not None:
            true_t = parsed[0]
            if any(
                _wx_ax.is_same_chat_name(
                    true_t,
                    tc,
                    allow_cjk_drift=(pre_ax_wids is not None)
                    or _wx_ax.split_elided_chat_prefix(tc)[1],
                    allow_current_elided=False,
                )
                for tc in cleaned_targets
            ):
                matched_title = true_t
        elif is_new and is_per_chat_search_window_title(ax_t):
            matched_title = cleaned_targets[0] if cleaned_targets else ax_t

        if matched_title is None:
            continue

        is_min = bool(_wx_ax.ax_get(ax_win, "AXMinimized"))
        live_cg = onscreen_by_id.get(awid)
        if live_cg is not None and not is_min:
            win_dict = {
                "window_id": awid,
                "title": str(live_cg.get("title") or ax_t),
                "bounds": live_cg["bounds"],
            }
        else:
            pos = _wx_ax.axvalue_to_point(
                _wx_ax.ax_get(ax_win, kAXPositionAttribute)
            ) or (0.0, 0.0)
            # Zero-size bounds ensures `ensure_window_capturable` enters Stage 1 unminimize/move/raise.
            win_dict = {
                "window_id": awid,
                "title": ax_t,
                "bounds": Rect(pos[0], pos[1], 0.0, 0.0),
            }
        matches.append((win_dict, matched_title, is_new))

    if pre_ax_wids is not None:
        new_matches = [m for m in matches if m[2]]
        if new_matches:
            return new_matches[0]
    if len(matches) == 1:
        return matches[0]
    return None


_ORIG_PROBE_PER_CHAT_WINDOW_VIA_AX = _probe_per_chat_window_via_ax


def _classify_window_title_tag(
    title: str,
    wid: int,
    main_wid: int,
    target_chats: Sequence[str],
) -> str:
    """Classify a WeChat window title into a privacy-safe diagnostic enum tag."""
    cleaned = title.strip()
    if wid == main_wid or cleaned in MAIN_WINDOW_TITLES:
        return "main"
    if not cleaned:
        return "empty"
    parsed = parse_per_chat_search_window_title(cleaned)
    if parsed is not None:
        if any(
            _wx_ax.is_same_chat_name(parsed[0], tc)
            or _wx_ax._row_matches_elided_request(parsed[0], tc)
            for tc in target_chats
            if tc
        ):
            return "per_chat_target"
        return "per_chat_other"
    if is_per_chat_search_window_title(cleaned):
        return "per_chat_generic"
    if is_search_msg_window_title(cleaned, case_insensitive=True):
        return "search_msg"
    if is_chat_history_window_title(cleaned):
        return "chat_history_popup"
    if is_aux_preview_window_title(cleaned):
        return "aux_preview"
    return "other"


def _log_history_window_diagnostics(
    pid: int,
    main_wid: int,
    main_bounds: Rect | None,
    target_chats: Sequence[str],
    reason: str,
) -> None:
    """Log privacy-redacted candidate WeChat window geometry when opening/expanding fails."""
    try:
        displays = (
            _wx_vis.get_active_display_bounds()
            if _wx_ax.is_live_wechat_pid(pid)
            else []
        )
        ax_by_id: dict[int, tuple[tuple[float, float] | None, tuple[float, float] | None, str]] = {}
        if _wx_ax.is_live_wechat_pid(pid):
            try:
                app_ref = AXUIElementCreateApplication(pid)
                for ax_w in _wx_ax.ax_get(app_ref, kAXWindowsAttribute) or []:
                    awid = _wx_ax.get_ax_window_id(ax_w)
                    if awid is not None and awid > 0:
                        ax_by_id[awid] = (
                            _wx_ax.axvalue_to_point(
                                _wx_ax.ax_get(ax_w, kAXPositionAttribute)
                            ),
                            _wx_ax.axvalue_to_size(
                                _wx_ax.ax_get(ax_w, kAXSizeAttribute)
                            ),
                            str(_wx_ax.ax_get(ax_w, kAXTitleAttribute) or ""),
                        )
            except Exception:  # noqa: BLE001
                pass

        cands: list[str] = []
        seen_ids: set[int] = set()
        raw_cgs = (
            list(_wx_vis._iter_visible_wechat_cgwindows(pid))
            if _wx_ax.is_live_wechat_pid(pid)
            else list(_wx_vis.list_wechat_windows(pid))
        )
        for w in raw_cgs[:12]:
            wid = int(w["window_id"])
            seen_ids.add(wid)
            ax_info = ax_by_id.get(wid)
            raw_t = str(w.get("title") or (ax_info[2] if ax_info else ""))
            tag = _classify_window_title_tag(raw_t, wid, main_wid, target_chats)
            cands.append(
                f"(wid={wid}, layer={w.get('layer', 0)}, tag={tag}, cg={w['bounds']}, "
                f"ax_pos={ax_info[0] if ax_info else None}, ax_size={ax_info[1] if ax_info else None}, "
                f"sharing={w.get('sharing_state', 1)})"
            )
        for awid, (apos, asz, atitle) in list(ax_by_id.items())[:6]:
            if awid in seen_ids:
                continue
            tag = _classify_window_title_tag(atitle, awid, main_wid, target_chats)
            cands.append(
                f"(wid={awid}, layer=ax_only, tag={tag}, ax_pos={apos}, ax_size={asz})"
            )
        logger.warning(
            "Per-chat history window unavailable (reason=%s, main_wid=%d, main_bounds=%s, displays=%s, windows=[%s])",
            reason,
            main_wid,
            main_bounds,
            displays,
            "; ".join(cands),
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("Failed to collect history window diagnostics: %s", exc)


def _capture_live_per_chat_window(
    pid: int,
    pwid: int,
    fallback_win: dict[str, Any] | None = None,
    *,
    main_bounds: Rect | None = None,
    session_stack: ExitStack | None = None,
    recovery_state: _wx_ax.WindowRecoveryState | None = None,
) -> tuple[dict[str, Any], WindowSnapshot] | None:
    """Refresh `pwid` and capture it, automatically re-expanding if Stage Manager re-shelved it."""
    live = next(
        (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == pwid),
        fallback_win,
    )
    if live is None:
        return None
    norm = _wx_ax.ensure_window_capturable(
        pid,
        live,
        anchor_bounds=main_bounds,
        session_stack=session_stack,
        recovery_state=recovery_state,
        reason="expand_per_chat_history_window",
    )
    return (norm.window, norm.snapshot)


def _close_per_chat_history_window(pid: int, target_wid: int, main_wid: int) -> None:
    """Close an owned `UniqueChatSearchMsgWindow` via `AXCloseButton` -> safe expanded red button."""
    if target_wid == main_wid:
        return

    def _get_live() -> dict[str, Any] | None:
        return next(
            (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == target_wid),
            None,
        )

    def _gone() -> bool | None:
        if _get_live() is not None:
            return None
        if _wx_ax.is_live_wechat_pid(pid):
            if _wx_ax.find_ax_window_by_id(pid, target_wid, exclude_main=True) is not None:
                return None
        return True

    live = _get_live()
    if live is None and not _wx_ax.is_live_wechat_pid(pid):
        return

    live_title = str(live.get("title") or "").strip() if live is not None else ""
    live_bounds: Rect | None = live["bounds"] if live is not None else None
    try:
        ax_target = _wx_ax.find_ax_window_by_id(
            pid,
            target_wid,
            expected_title=live_title,
            expected_bounds=live_bounds,
            exclude_main=True,
        )
        if ax_target is not None:
            cbtn = _wx_ax.ax_get(ax_target, kAXCloseButtonAttribute)
            if cbtn is not None:
                AXUIElementPerformAction(cbtn, kAXPressAction)
                if _wx_ax.poll_until(_gone, timeout=0.45, interval=0.06, sleep_first=True):
                    return
    except Exception:  # noqa: BLE001
        pass

    wins = _wx_vis.list_wechat_windows(pid)
    live = next((w for w in wins if int(w["window_id"]) == target_wid), None)
    if live is None:
        return
    b: Rect = live["bounds"]
    # Never click traffic-light coordinates on a tiny Stage Manager side-strip thumbnail!
    if (
        b.width >= 240.0
        and b.height >= 200.0
        and _is_point_unoccluded_for_window(wins, target_wid, b.x + 18.5, b.y + 19.0)
    ):
        with target_window_context(pid, target_wid), passive_click_context():
            _wx_ax.click_screen_point(b.x + 18.5, b.y + 19.0)
        _wx_ax.poll_until(_gone, timeout=0.40, interval=0.06, sleep_first=True)


def _find_existing_per_chat_window(
    pid: int,
    main_wid: int,
    target_chat: str | None,
) -> tuple[dict[str, Any], str] | None:
    """Return `(window_dict, true_unicode_title)` if `target_chat`'s history window is already open."""
    if not target_chat or not target_chat.strip():
        return None
    cleaned_target = target_chat.strip()
    _, req_is_elided = _wx_ax.split_elided_chat_prefix(cleaned_target)
    candidates: list[tuple[dict[str, Any], str]] = []
    for w in _wx_vis.list_wechat_windows(pid):
        wid = int(w["window_id"])
        if wid == main_wid:
            continue
        parsed = parse_per_chat_search_window_title(str(w.get("title") or ""))
        if parsed is None:
            continue
        true_title, _ = parsed
        if _wx_ax.is_same_chat_name(
            true_title,
            cleaned_target,
            allow_cjk_drift=req_is_elided,
            allow_current_elided=False,
        ):
            candidates.append((w, true_title))
    if len(candidates) == 1:
        return candidates[0]
    if not candidates and _should_use_ax_window_fallback(pid):
        ax_hit = _probe_per_chat_window_via_ax(
            pid, main_wid, target_chats=(cleaned_target,)
        )
        if ax_hit is not None:
            return (ax_hit[0], ax_hit[1])
    return None


def _type_text_without_select_all(pid: int, wid: int, text: str) -> None:
    """Insert `text` at the current cursor position WITHOUT `Cmd+A` so an active category chip stays intact."""
    _wx_ax.invalidate_main_window_cache()
    if _wx_ax._resolve_routed_wechat_pid() is not None:
        with target_window_context(pid, wid):
            if type_routed_unicode_text(pid, text, select_all=False):
                time.sleep(0.10)
                return
    with _wx_ax.preserve_general_pasteboard() as pb:
        pb.clearContents()
        import AppKit

        pb.setString_forType_(text, AppKit.NSPasteboardTypeString)
        time.sleep(0.06)
        with target_window_context(pid, wid):
            _wx_ax.send_key_with_modifiers(
                _wx_ax.KEY_V, Quartz.kCGEventFlagMaskCommand
            )
        time.sleep(0.12)


def _get_calibrated_upward_sign(
    pid: int,
    win_id: int,
    snap: WindowSnapshot,
    scroll_area: Rect,
) -> int:
    """Return calibrated upward scroll polarity, calibrating lazily on cold start before scrolling."""
    if _wx_ax._CACHED_UPWARD_SCROLL_SIGN is not None:
        return _wx_ax._CACHED_UPWARD_SCROLL_SIGN
    if not _wx_ax.is_live_wechat_pid(pid):
        return 1
    with target_window_context(pid, win_id):
        return _wx_ax.get_upward_scroll_sign(
            {"window_id": win_id, "title": snap.title, "bounds": snap.bounds},
            scroll_area,
        )


def _ocr_top_chrome_boxes(
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
) -> list[OCRTextBox]:
    """
    OCR the full upright header chrome (`0 .. divider_y + 42pt`) in one pass so
    Apple Vision never flips isolated 5-letter tab labels 180° on thin ribbon crops.
    """
    w, h = layout.window_size
    top_rect = Rect(0.0, 0.0, float(w), min(float(h), layout.divider_y + 42.0))
    return _wx_vis.ocr_region(snap, top_rect)


def _search_bar_boxes_from_chrome(
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
) -> list[OCRTextBox]:
    return [
        b
        for b in _ocr_top_chrome_boxes(snap, layout)
        if layout.search_bar.y - 4.0 <= b.rect.center[1] <= layout.search_bar.bottom + 4.0
    ]


def _tab_bar_boxes_from_chrome(
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
) -> list[OCRTextBox]:
    return [
        b
        for b in _ocr_top_chrome_boxes(snap, layout)
        if layout.tab_bar.y - 4.0 <= b.rect.center[1] <= layout.tab_bar.bottom + 4.0
    ]


_STANDALONE_SEARCH_LENS_RE = re.compile(r"^[QqOo0•·∙●🔍🔎]$")
_CHIP_CLOSE_TOKENS = ("×", "✕", "✖", "x", "X", "メ")
_CHIP_TRAILING_CLOSE_RE = re.compile(
    r"(?:\s*[×✕✖メ]|(?:\s+|(?<=[^\x00-\x7f]))[xX])$"
)
_CHIP_GLUED_ASCII_CLOSE_RE = re.compile(r"(?<=[A-Za-z])[xX]$")
_FUSED_CHIP_AND_PLACEHOLDER_RE = re.compile(
    r"^(?P<chip>.+?(?:\s*[×✕✖メ]|\s+[xX]|(?:(?<=[A-Za-z])|(?<=[^\x00-\x7f]))[xX]))\s*[|｜丨]?\s*"
    r"(?P<ph>(?:search(?:\s+for\s+text\s+in\s+images)?|搜索|搜尋)(?:\s*[🎤🎙])?)$",
    re.IGNORECASE,
)
_CHIP_ICON_STRONG_RE = re.compile(
    r"^(?:[QqOo0•·∙●🔍🔎]\s+)?(?:[^\w\s]{1,3}\s*|[品⊞田口日目回器吕吅囗国白四山〇コロ冂匚凵ㅁㄷQ0O]\s*|[A-Za-z0-9]{1,2}\s+|[\u2e80-\u9fff\uf900-\ufaff]\s+)"
)
_CHIP_ICON_WEAK_RE = re.compile(
    r"^(?:[QqOo0•·∙●🔍🔎]\s+)?(?:[^\w\s]{1,3}\s*|[品⊞田口日目回器吕吅囗国白四山〇コロ冂匚凵ㅁㄷ]\s*|[QOo0]\s*(?=[\u2e80-\u9fff\uf900-\ufaff])|(?![aAiI]\s)[A-Za-z0-9]\s+)"
)


@dataclass(frozen=True)
class _SearchBarChipMatch:
    """Detected active filter chip (`[ ⊞ <Category|Date> × ]`) inside `search_bar`."""

    tab_key: str
    chip_rect: Rect
    close_pt: tuple[float, float]
    alt_close_pt: tuple[float, float] | None


def _match_chip_core_to_tab_key(
    core_text: str,
    *,
    has_close: bool,
    tab_keys: Sequence[str],
    require_icon: bool = False,
) -> str | None:
    cleaned = " ".join(core_text.strip().split())
    if not cleaned:
        return None
    low = cleaned.casefold()
    # Step 1: exact alias match BEFORE icon stripping so `"日期"` never loses leading `'日'`.
    if not require_icon:
        for tk in tab_keys:
            if any(low == al.casefold() for al in _TAB_ALIASES[tk]):
                return tk
    # Step 2: strip controlled leading chip-icon glyph and require exact full-string match.
    icon_re = _CHIP_ICON_STRONG_RE if has_close else _CHIP_ICON_WEAK_RE
    stripped = icon_re.sub("", cleaned, count=1).strip()
    if not stripped or stripped == cleaned:
        return None
    s_low = stripped.casefold()
    for tk in tab_keys:
        if any(s_low == al.casefold() for al in _TAB_ALIASES[tk]):
            return tk
    return None


def _detect_any_search_bar_chip(
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    *,
    sb_boxes: list[OCRTextBox] | None = None,
    tab_keys: Sequence[str] = _ORDERED_TAB_KEYS,
) -> _SearchBarChipMatch | None:
    """
    Detect an active category or `Date` filter chip at the left of `layout.search_bar`
    and return its `(tab_key, chip_rect, close_pt, alt_close_pt)` across fused, split,
    and pale-omitted `'×'` Vision OCR variants without false-matching plain search words.
    """
    boxes = (
        _search_bar_boxes_from_chrome(snap, layout)
        if sb_boxes is None
        else sb_boxes
    )
    if not boxes:
        return None
    ordered = sorted(
        (b for b in boxes if b.text and b.text.strip()),
        key=lambda item: item.rect.x,
    )
    if not ordered:
        return None

    close_boxes = [
        b
        for b in ordered
        if " ".join(b.text.strip().split()) in _CHIP_CLOSE_TOKENS
    ]
    has_placeholder = any(
        _SEARCH_PLACEHOLDER_RE.match(" ".join(b.text.strip().split()))
        for b in ordered
    )

    def _build_hit(
        tk: str,
        base_rect: Rect,
        *,
        inline_close: bool,
        sep_cb: OCRTextBox | None,
        right_neighbor_x: float | None,
    ) -> _SearchBarChipMatch:
        cy = base_rect.center[1]
        in_x = max(base_rect.x + 4.0, base_rect.right - 6.0)
        out_x = min(base_rect.right + 10.0, layout.search_bar.right - 8.0)
        if right_neighbor_x is not None:
            out_x = min(out_x, max(base_rect.right + 2.0, right_neighbor_x - 8.0))
        if sep_cb is not None:
            merged_r = max(base_rect.right, sep_cb.rect.right)
            c_rect = Rect(
                base_rect.x,
                min(base_rect.y, sep_cb.rect.y),
                max(8.0, merged_r - base_rect.x),
                max(base_rect.bottom, sep_cb.rect.bottom)
                - min(base_rect.y, sep_cb.rect.y),
            )
            return _SearchBarChipMatch(
                tab_key=tk,
                chip_rect=c_rect,
                close_pt=sep_cb.rect.center,
                alt_close_pt=(in_x, cy),
            )
        if inline_close:
            return _SearchBarChipMatch(
                tab_key=tk,
                chip_rect=base_rect,
                close_pt=(in_x, cy),
                alt_close_pt=(out_x, cy),
            )
        return _SearchBarChipMatch(
            tab_key=tk,
            chip_rect=base_rect,
            close_pt=(out_x, cy),
            alt_close_pt=(in_x, cy),
        )

    candidates: list[tuple[str, Rect, float | None]] = []
    for idx, b in enumerate(ordered):
        txt = " ".join(b.text.strip().split())
        if not txt or _SEARCH_PLACEHOLDER_RE.match(txt) or b.rect.x > 175.0:
            continue
        if txt in _CHIP_CLOSE_TOKENS:
            continue
        m_fused = _FUSED_CHIP_AND_PLACEHOLDER_RE.match(txt)
        if m_fused is not None:
            chip_part = m_fused.group("chip").strip()
            tot_u = max(1.0, _visual_text_units(txt))
            chip_u = _visual_text_units(chip_part)
            est_w = max(24.0, b.rect.width * min(0.92, max(0.18, chip_u / tot_u)))
            sub_r = Rect(b.rect.x, b.rect.y, est_w, b.rect.height)
            candidates.append((chip_part, sub_r, sub_r.right + 10.0))
            continue

        nxt_x = next(
            (
                nb.rect.x
                for nb in ordered[idx + 1 :]
                if nb not in close_boxes and nb.rect.x > b.rect.right - 2.0
            ),
            None,
        )
        candidates.append((txt, b.rect, nxt_x))

        # Multi-word chip split fallback (e.g. `['品 Mini', 'Programs ×']`)
        if idx + 1 < len(ordered):
            nb = ordered[idx + 1]
            ntxt = " ".join(nb.text.strip().split())
            gap = nb.rect.x - b.rect.right
            if (
                ntxt
                and nb not in close_boxes
                and not _SEARCH_PLACEHOLDER_RE.match(ntxt)
                and abs(nb.rect.center[1] - b.rect.center[1]) <= 6.0
                and -2.0 <= gap <= 14.0
            ):
                comb_r = Rect(
                    b.rect.x,
                    min(b.rect.y, nb.rect.y),
                    max(12.0, nb.rect.right - b.rect.x),
                    max(b.rect.bottom, nb.rect.bottom) - min(b.rect.y, nb.rect.y),
                )
                nxt_after = next(
                    (
                        xb.rect.x
                        for xb in ordered[idx + 2 :]
                        if xb not in close_boxes and xb.rect.x > nb.rect.right - 2.0
                    ),
                    None,
                )
                candidates.append((f"{txt} {ntxt}", comb_r, nxt_after))

    for cand_txt, cand_rect, nxt_x in candidates:
        sep_cb = next(
            (
                cb
                for cb in close_boxes
                if cand_rect.right - 6.0 <= cb.rect.x <= cand_rect.right + 34.0
                and abs(cb.rect.center[1] - cand_rect.center[1]) <= 8.0
            ),
            None,
        )
        stripped_close = _CHIP_TRAILING_CLOSE_RE.sub("", cand_txt).strip()
        inline_close = stripped_close != cand_txt
        core = stripped_close if inline_close else cand_txt
        matched_tk = _match_chip_core_to_tab_key(
            core,
            has_close=(inline_close or sep_cb is not None or has_placeholder),
            tab_keys=tab_keys,
        )
        if (
            matched_tk is None
            and not inline_close
            and _CHIP_GLUED_ASCII_CLOSE_RE.search(core) is not None
        ):
            glued_core = core[:-1].strip()
            matched_tk = _match_chip_core_to_tab_key(
                glued_core,
                has_close=True,
                tab_keys=tab_keys,
                require_icon=True,
            )
            if matched_tk is not None:
                inline_close = True
        if matched_tk is not None:
            return _build_hit(
                matched_tk,
                cand_rect,
                inline_close=inline_close,
                sep_cb=sep_cb,
                right_neighbor_x=nxt_x,
            )

    return None


def _are_search_bar_boxes_only_placeholder(sb_boxes: Sequence[OCRTextBox]) -> bool:
    """Return True when `sb_boxes` represents an empty, unfiltered `'Q Search'` bar."""
    non_empty = [
        (b, " ".join(b.text.strip().split()))
        for b in sb_boxes
        if b.text and b.text.strip()
    ]
    if not non_empty:
        return False
    ph_boxes = [b for b, t in non_empty if _SEARCH_PLACEHOLDER_RE.match(t)]
    if not ph_boxes:
        return False
    min_ph_x = min(b.rect.x for b in ph_boxes)
    for b, t in non_empty:
        if _SEARCH_PLACEHOLDER_RE.match(t):
            continue
        if _STANDALONE_SEARCH_LENS_RE.match(t) and b.rect.x <= min(56.0, min_ph_x + 4.0):
            continue
        if t in ("|", "｜", "丨", "¦") and b.rect.x <= min_ph_x + 6.0:
            continue
        return False
    return True


def _is_per_chat_search_bar_unfiltered(
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    *,
    sb_boxes: list[OCRTextBox] | None = None,
) -> bool:
    """Return True when `search_bar` has neither an active category/date chip nor query text."""
    boxes = (
        _search_bar_boxes_from_chrome(snap, layout)
        if sb_boxes is None
        else sb_boxes
    )
    non_empty = [b for b in boxes if b.text and b.text.strip()]
    if not non_empty:
        return True
    if _detect_any_search_bar_chip(snap, layout, sb_boxes=non_empty) is not None:
        return False
    return _are_search_bar_boxes_only_placeholder(non_empty)


def _reset_reused_per_chat_window(
    pid: int,
    pwid: int,
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    *,
    capture_live_fn: Callable[[], WindowSnapshot | None] | None = None,
    session_state: _PerChatSessionState | None = None,
) -> WindowSnapshot:
    """
    Clear any stale category/`Date` filter chip (via passive background click on its `'×'`)
    and residual search text, then scroll back to top with bounded signature verification.
    """
    def _cap_now() -> WindowSnapshot | None:
        if capture_live_fn is not None:
            return capture_live_fn()
        live_w = next(
            (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == pwid),
            None,
        )
        return _wx_vis.capture_window(live_w) if live_w is not None else None

    sb_boxes = _search_bar_boxes_from_chrome(snap, layout)

    # Phase A: Passively click `'×'` on any active `[ ⊞ <Category|Date> × ]` chip (0 focus steal).
    chip_hit = _detect_any_search_bar_chip(snap, layout, sb_boxes=sb_boxes)
    if chip_hit is not None:
        for attempt, click_pt in enumerate(
            [pt for pt in (chip_hit.close_pt, chip_hit.alt_close_pt) if pt is not None]
        ):
            with target_window_context(pid, pwid), passive_click_context():
                _wx_ax.click_screen_point(*snap.to_screen_point(click_pt[0], click_pt[1]))

            latest_after_chip: list[WindowSnapshot] = []

            def _probe_chip_cleared() -> WindowSnapshot | None:
                cs = _cap_now()
                if cs is None:
                    return None
                latest_after_chip.append(cs)
                cl = detect_per_chat_history_layout(cs.image_1x)
                if _detect_any_search_bar_chip(cs, cl) is None:
                    return cs
                return None

            cleared_s = _wx_ax.poll_until(
                _probe_chip_cleared,
                timeout=0.55 if attempt == 0 else 0.45,
                interval=0.10,
                sleep_first=True,
            )
            if cleared_s is not None:
                snap = cleared_s
                layout = detect_per_chat_history_layout(snap.image_1x)
                sb_boxes = _search_bar_boxes_from_chrome(snap, layout)
                break
            if latest_after_chip:
                snap = latest_after_chip[-1]
                layout = detect_per_chat_history_layout(snap.image_1x)
                sb_boxes = _search_bar_boxes_from_chrome(snap, layout)
            else:
                time.sleep(0.18)
                break

    # Phase B: Clear any remaining non-placeholder keyword text in `search_bar`.
    non_empty_sb = [b for b in sb_boxes if b.text and b.text.strip()]
    if non_empty_sb and not _are_search_bar_boxes_only_placeholder(non_empty_sb):
        click_x = max(210.0, float(layout.window_size[0]) - 88.0)
        click_y = layout.search_bar.center[1]
        with target_window_context(pid, pwid):
            _wx_ax.click_screen_point(*snap.to_screen_point(click_x, click_y))
            time.sleep(0.06)
            _wx_ax.clear_focused_text()
            for _ in range(3):
                _wx_ax.send_key_with_modifiers(_wx_ax.KEY_DELETE, 0)
                time.sleep(0.05)
        time.sleep(0.24)
        after_txt = _cap_now()
        if after_txt is not None:
            snap = after_txt
            layout = detect_per_chat_history_layout(snap.image_1x)

    # Phase C: Bounded scroll-to-top convergence (1 burst when already at top or static mock).
    up_sign = _get_calibrated_upward_sign(pid, pwid, snap, layout.list_area)
    prev_sig = compute_region_signature(
        snap.image_1x, layout.list_area, grid_size=(64, 64), insets=(8, 6, 18, 6)
    )
    at_top = False
    for _ in range(3):
        check_cancelled()
        center_pt = snap.to_screen_point(
            layout.list_area.center[0], layout.list_area.center[1]
        )
        with target_window_context(pid, pwid):
            for _ in range(4):
                _wx_ax.post_scroll(center_pt, up_sign * 75)
                time.sleep(0.04)
        time.sleep(0.18)
        next_snap = _cap_now()
        if next_snap is None:
            at_top = False
            break
        snap = next_snap
        layout = detect_per_chat_history_layout(snap.image_1x)
        cur_sig = compute_region_signature(
            snap.image_1x, layout.list_area, grid_size=(64, 64), insets=(8, 6, 18, 6)
        )
        if signatures_match(prev_sig, cur_sig):
            at_top = True
            break
        prev_sig = cur_sig

    if session_state is not None:
        session_state.reused_window_at_top = at_top
    return snap


def _split_merged_box_valleys(
    image_1x: Image.Image,
    rect: Rect,
) -> list[tuple[float, float]]:
    """Split a merged horizontal tab-bar OCR box into individual tab X spans across `>=10pt` blank gaps."""
    w, h = image_1x.size
    clamped = rect.clamp(float(w), float(h))
    x0, y0 = max(0, int(clamped.x)), max(0, int(clamped.y))
    x1, y1 = min(w, int(clamped.right)), min(h, int(clamped.bottom))
    if x1 - x0 < 20 or y1 - y0 < 6:
        return [(clamped.x, clamped.right)]

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return [(clamped.x, clamped.right)]

    bgs: list[tuple[int, int, int]] = []
    bg_y = max(0, y0 - 2)
    for sx in range(x0, x1, max(1, (x1 - x0) // 16)):
        bgs.append(px[sx, bg_y])
    bg_r = sorted(c[0] for c in bgs)[len(bgs) // 2]
    bg_g = sorted(c[1] for c in bgs)[len(bgs) // 2]
    bg_b = sorted(c[2] for c in bgs)[len(bgs) // 2]

    fg_col: list[bool] = []
    for x in range(x0, x1):
        hits = 0
        for y in range(y0, y1):
            r, g, b = px[x, y]
            if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 20:
                hits += 1
        fg_col.append(hits >= 1)

    spans: list[tuple[float, float]] = []
    i = 0
    n = len(fg_col)
    while i < n:
        if not fg_col[i]:
            i += 1
            continue
        seg_start = i
        seg_end = i
        j = i + 1
        while j < n:
            if fg_col[j]:
                seg_end = j
                j += 1
            else:
                gap_end = j
                while gap_end < n and not fg_col[gap_end]:
                    gap_end += 1
                if gap_end < n and (gap_end - j) < 10:
                    seg_end = gap_end
                    j = gap_end + 1
                else:
                    break
        spans.append((float(x0 + seg_start), float(x0 + seg_end + 1)))
        i = seg_end + 1
    return spans or [(clamped.x, clamped.right)]


_ALL_ASCII_TAB_ALIASES: tuple[str, ...] = tuple(
    sorted(
        {
            al.casefold()
            for k in _ORDERED_TAB_KEYS
            for al in _TAB_ALIASES[k]
            if al.isascii()
        },
        key=len,
        reverse=True,
    )
)
_SORTED_TAB_ALIAS_PAIRS: tuple[tuple[str, str], ...] = tuple(
    sorted(
        [(al, k) for k in _ORDERED_TAB_KEYS for al in _TAB_ALIASES[k]],
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
)


def _match_tabs_in_merged_label(cleaned: str) -> list[tuple[int, int, str]]:
    """
    Match non-overlapping tab labels inside `cleaned` (longest alias first), handling
    glued Vision OCR tokens such as `'LinksMusic'`, `'MusicMini Programs'`, and `'ChannelsDate'`.
    """
    low_clean = cleaned.casefold()
    occupied = [False] * len(cleaned)
    found: list[tuple[int, int, str]] = []
    seen_keys: set[str] = set()
    for al, cand_key in _SORTED_TAB_ALIAS_PAIRS:
        if cand_key in seen_keys:
            continue
        al_low = al.casefold()
        start_pos = 0
        while True:
            idx = low_clean.find(al_low, start_pos)
            if idx < 0:
                break
            end = idx + len(al)
            start_pos = idx + 1
            if any(occupied[idx:end]):
                continue
            if al.isascii():
                left_ok = (
                    idx == 0
                    or not cleaned[idx - 1].isalpha()
                    or (cleaned[idx - 1].islower() and cleaned[idx].isupper())
                    or any(low_clean[:idx].endswith(o) for o in _ALL_ASCII_TAB_ALIASES)
                )
                right_ok = (
                    end == len(cleaned)
                    or not cleaned[end].isalpha()
                    or (cleaned[end - 1].islower() and cleaned[end].isupper())
                    or any(low_clean[end:].startswith(o) for o in _ALL_ASCII_TAB_ALIASES)
                )
                if not (left_ok and right_ok):
                    continue
            for k_i in range(idx, end):
                occupied[k_i] = True
            seen_keys.add(cand_key)
            found.append((idx, end, cand_key))
            break
    found.sort(key=lambda item: item[0])
    return found


def locate_per_chat_filter_tab(
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    tab_key: str,
    *,
    tab_boxes: list[OCRTextBox] | None = None,
) -> tuple[float, float] | None:
    """
    Locate window-local `(cx, cy)` of `tab_key` inside `layout.tab_bar`, handling
    trailing `'Date＞'` chevron merges and glued/multi-tab merged boxes (`'LinksMusic'`, `'MusicMini Programs'`).
    """
    aliases = _TAB_ALIASES[tab_key]
    boxes = (
        _tab_bar_boxes_from_chrome(snap, layout)
        if tab_boxes is None
        else tab_boxes
    )
    if not boxes:
        return None

    for box in boxes:
        raw = " ".join(box.text.strip().split())
        if not raw:
            continue
        has_lead_chev = bool(re.match(r"^[<＜‹«]", raw))
        has_trail_chev = bool(re.search(r"[>＞›»]$", raw))
        cleaned = _TRIM_TAB_CHEVRONS_RE.sub("", raw).strip()
        if not cleaned:
            continue
        eff_x0 = box.rect.x + (18.0 if has_lead_chev and box.rect.width > 34.0 else 0.0)
        eff_x1 = box.rect.right - (
            20.0 if has_trail_chev and box.rect.width > 36.0 else 0.0
        )
        eff_rect = Rect(eff_x0, box.rect.y, max(12.0, eff_x1 - eff_x0), box.rect.height)
        low = cleaned.casefold()

        if any(low == al.casefold() for al in aliases):
            return (eff_rect.center[0], eff_rect.center[1])

        found_tabs = _match_tabs_in_merged_label(cleaned)
        target_idx = next(
            (idx for idx, it in enumerate(found_tabs) if it[2] == tab_key),
            None,
        )
        if target_idx is None:
            continue

        valleys = _split_merged_box_valleys(snap.image_1x, eff_rect)
        if len(valleys) == len(found_tabs):
            vx0, vx1 = valleys[target_idx]
            return ((vx0 + vx1) * 0.5, eff_rect.center[1])

        t_start, t_end, _ = found_tabs[target_idx]
        total_u = max(1.0, _visual_text_units(cleaned))
        pre_u = _visual_text_units(cleaned[:t_start])
        mid_u = _visual_text_units(cleaned[t_start:t_end])
        frac = (pre_u + 0.5 * mid_u) / total_u
        cx = eff_rect.x + eff_rect.width * min(0.95, max(0.05, frac))
        return (cx, eff_rect.center[1])

    return None


def _detect_search_bar_chip_right(
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    tab_key: str,
) -> float | None:
    """Return the window-local right edge `x` of an active `[ ⊞ <Category> × ]` chip, or `None`."""
    hit = _detect_any_search_bar_chip(snap, layout, tab_keys=(tab_key,))
    return hit.chip_rect.right if hit is not None else None


def _activate_category_tab(
    pid: int,
    pwid: int,
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    tab_key: str,
    *,
    capture_live_fn: Callable[[], WindowSnapshot | None] | None = None,
) -> tuple[WindowSnapshot, PerChatHistoryLayout, float]:
    """Click `tab_key`, verify the search-bar category chip & list refresh, and return `(snap, layout, chip_right)`."""
    def _cap_now() -> WindowSnapshot | None:
        if capture_live_fn is not None:
            return capture_live_fn()
        live_w = next(
            (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == pwid),
            None,
        )
        return _wx_vis.capture_window(live_w) if live_w is not None else None

    tb = _tab_bar_boxes_from_chrome(snap, layout)
    pt = locate_per_chat_filter_tab(snap, layout, tab_key, tab_boxes=tb)
    if pt is None:
        is_scrolled_right = any(
            bool(re.match(r"^[<＜‹«]", b.text.strip())) and b.rect.x <= 42.0
            for b in tb
        ) or (locate_per_chat_filter_tab(snap, layout, "files", tab_boxes=tb) is None)
        if is_scrolled_right:
            with target_window_context(pid, pwid), passive_click_context():
                _wx_ax.click_screen_point(
                    *snap.to_screen_point(18.0, layout.tab_bar.center[1])
                )
            time.sleep(0.28)
            scrolled_snap = _cap_now()
            if scrolled_snap is not None:
                snap = scrolled_snap
                layout = detect_per_chat_history_layout(snap.image_1x)
                pt = locate_per_chat_filter_tab(snap, layout, tab_key)
    if pt is None:
        raise SearchChatHistoryError(
            "category_tab_not_found",
            f"Could not locate filter tab {tab_key!r} in WeChat Search Chat History window",
        )

    pre_list_sig = compute_region_signature(
        snap.image_1x, layout.list_area, grid_size=(64, 64), insets=(8, 6, 16, 6)
    )
    with target_window_context(pid, pwid), passive_click_context():
        _wx_ax.click_screen_point(*snap.to_screen_point(pt[0], pt[1]))

    settled_chip_r: list[float] = []
    latest_snap = [snap]

    def _probe_ready() -> WindowSnapshot | None:
        cs = _cap_now()
        if cs is None:
            return None
        latest_snap[0] = cs
        cl = detect_per_chat_history_layout(cs.image_1x)
        cr = _detect_search_bar_chip_right(cs, cl, tab_key)
        if cr is None:
            return None
        settled_chip_r.append(cr)
        new_sig = compute_region_signature(
            cs.image_1x, cl.list_area, grid_size=(64, 64), insets=(8, 6, 16, 6)
        )
        if not signatures_match(new_sig, pre_list_sig) or len(settled_chip_r) >= 2:
            return cs
        return None

    ready = _wx_ax.poll_until(_probe_ready, timeout=1.5, interval=0.14, sleep_first=True)
    if ready is None and not settled_chip_r:
        raise SearchChatHistoryError(
            "category_tab_not_found",
            f"Clicked filter tab {tab_key!r}, but WeChat did not activate the category filter chip",
        )
    time.sleep(0.10)
    final_live = _cap_now()
    final_s = final_live if final_live is not None else (ready or latest_snap[0])
    final_l = detect_per_chat_history_layout(final_s.image_1x)
    chip_r = settled_chip_r[-1] if settled_chip_r else 135.0
    return (final_s, final_l, chip_r)


def _read_single_digit_month_header(dsnap: WindowSnapshot) -> int | None:
    """
    Fallback reader for single-digit Month headers (`[ 1 ]`..`[ 9 ]`) inside
    `Select send date` when Apple Vision omits the isolated 1-digit token on `1x` frames.
    """
    if dsnap.cg_image is None:
        return None
    pil_1x = (
        dsnap.image_1x
        if dsnap.image_1x.mode == "RGB"
        else dsnap.image_1x.convert("RGB")
    )
    w, h = pil_1x.size
    if w < 220 or h < 260:
        return None
    sx, sy = w / 328.0, h / 408.0
    crop = pil_1x.crop(
        (int(166.0 * sx), int(74.0 * sy), int(250.0 * sx), int(104.0 * sy))
    )
    cw, ch = crop.size
    if cw < 24 or ch < 14:
        return None
    px = crop.load()
    if px is None:
        return None
    bg = px[max(0, cw - 6), ch // 2]
    xs = [
        x
        for y in range(4, max(5, ch - 4))
        for x in range(6, min(cw - 14, 56))
        if max(
            abs(px[x, y][0] - bg[0]),
            abs(px[x, y][1] - bg[1]),
            abs(px[x, y][2] - bg[2]),
        )
        >= 60
    ]
    if not xs:
        return None
    mx = max(xs)
    up = crop.resize((cw * 2, ch * 2), Image.Resampling.BICUBIC)
    fg = (240, 240, 240) if (bg[0] + bg[1] + bg[2]) < 384 else (25, 25, 25)
    ImageDraw.Draw(up).text(
        ((mx + 7) * 2, max(0, ch - 16)),
        "item",
        fill=fg,
        font=_get_calendar_dropdown_anchor_font(),
    )

    import io
    import Cocoa

    buf = io.BytesIO()
    up.save(buf, format="PNG")
    ns_data = Cocoa.NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
    src = Quartz.CGImageSourceCreateWithData(ns_data, None)
    if src is None:
        return None
    aug_cg = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if aug_cg is None:
        return None
    aug_snap = WindowSnapshot(
        window_id=dsnap.window_id,
        title=dsnap.title,
        bounds=Rect(0.0, 0.0, float(cw), float(ch)),
        cg_image=aug_cg,
        image_1x=crop,
    )
    for b in _wx_vis.ocr_region(
        aug_snap,
        uses_language_correction=False,
    ):
        m_d = re.match(r"^(\d{1,2})(?!\d)", b.text.strip())
        if m_d is not None:
            val = int(m_d.group(1))
            if 1 <= val <= 12:
                return val
    return None


def _read_calendar_year_month(
    dsnap: WindowSnapshot,
    dboxes: list[OCRTextBox] | None = None,
) -> tuple[int | None, int | None]:
    w, h = dsnap.image_1x.size
    boxes = (
        _wx_vis.ocr_region(dsnap, Rect(0.0, 58.0, float(w), min(64.0, float(h))))
        if dboxes is None
        else [b for b in dboxes if 56.0 <= b.rect.center[1] <= 116.0]
    )
    cur_y: int | None = None
    cur_m: int | None = None
    for b in sorted(boxes, key=lambda item: item.rect.x):
        for m_num in re.finditer(r"\d{1,4}", b.text):
            val = int(m_num.group(0))
            if 1998 <= val <= 2100 and cur_y is None:
                cur_y = val
            elif (
                1 <= val <= 12
                and (
                    b.rect.x >= w * 0.42
                    or (cur_y is not None and b.rect.right >= w * 0.45)
                )
                and cur_m is None
            ):
                cur_m = val
    if cur_m is None and cur_y is not None and dsnap.cg_image is not None:
        cur_m = _read_single_digit_month_header(dsnap)
    return (cur_y, cur_m)


def _find_live_ephemeral_window(
    pid: int,
    wid: int,
    *,
    min_width: float = 28.0,
    min_height: float = 24.0,
) -> dict[str, Any] | None:
    """Locate a live transient `layer >= 1` popup/dropdown by `wid` without stale fallback."""
    return next(
        (
            x
            for x in _list_all_pid_cgwindows(
                pid, min_width=min_width, min_height=min_height
            )
            if int(x["window_id"]) == int(wid)
        ),
        None,
    )


def _capture_live_ephemeral_window(
    pid: int,
    wid: int,
    *,
    min_width: float = 28.0,
    min_height: float = 24.0,
) -> tuple[dict[str, Any], WindowSnapshot] | None:
    """
    Capture a transient popup/dropdown only while it remains mapped in WindowServer,
    returning `None` cleanly if it closes before or concurrently during capture.
    """
    live = _find_live_ephemeral_window(
        pid, wid, min_width=min_width, min_height=min_height
    )
    if live is None:
        return None
    try:
        return (live, _wx_vis.capture_window(live))
    except Exception as exc:  # noqa: BLE001
        if find_wechat_operation_error(exc) is not None:
            raise
        if (
            _find_live_ephemeral_window(
                pid, wid, min_width=min_width, min_height=min_height
            )
            is None
        ):
            return None
        raise SearchChatHistoryError(
            "date_picker_unavailable",
            f"Failed to capture calendar popup window (wid={wid}): {exc}",
        ) from exc


def _is_ephemeral_point_targetable(
    pid: int,
    wid: int,
    sx: float,
    sy: float,
    *,
    min_width: float = 28.0,
    min_height: float = 24.0,
) -> bool:
    """
    Verify that transient popup `wid` is still alive, contains `(sx, sy)`, and is not
    covered at `(sx, sy)` by any higher-layer WeChat window (`w.layer > wid.layer`).
    """
    all_wins = _list_all_pid_cgwindows(pid, min_width=16.0, min_height=16.0)
    live = next(
        (
            w
            for w in all_wins
            if int(w["window_id"]) == int(wid)
            and w["bounds"].width >= min_width
            and w["bounds"].height >= min_height
        ),
        None,
    )
    if live is None or not live["bounds"].contains_point(sx, sy):
        return False
    live_layer = int(live.get("layer", 1))
    return not any(
        int(w["window_id"]) != int(wid)
        and int(w.get("layer", 0)) > live_layer
        and w["bounds"].contains_point(sx, sy)
        for w in all_wins
    )


def _should_hold_date_lease_for_session(
    session_stack: ExitStack | None,
    recovery_state: _wx_ax.WindowRecoveryState | None,
) -> bool:
    """
    Return True when a foreground lease acquired for `Select send date` should stay on
    `session_stack` until workflow exit so macOS Stage Manager does not re-shelf `pwid`
    mid-scan upon returning focus to another app.
    """
    if session_stack is None:
        return False
    if recovery_state is not None and (
        recovery_state.attempted_recovery or recovery_state.used_foreground_lease
    ):
        return True
    return _wx_ax.is_stage_manager_enabled()


_CALENDAR_DROPDOWN_ANCHOR_FONT: Any = None


def _get_calendar_dropdown_anchor_font() -> Any:
    global _CALENDAR_DROPDOWN_ANCHOR_FONT
    if _CALENDAR_DROPDOWN_ANCHOR_FONT is not None:
        return _CALENDAR_DROPDOWN_ANCHOR_FONT
    for font_path in (
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ):
        try:
            _CALENDAR_DROPDOWN_ANCHOR_FONT = ImageFont.truetype(font_path, 26)
            return _CALENDAR_DROPDOWN_ANCHOR_FONT
        except Exception:  # noqa: BLE001
            continue
    _CALENDAR_DROPDOWN_ANCHOR_FONT = ImageFont.load_default()
    return _CALENDAR_DROPDOWN_ANCHOR_FONT


def _ocr_single_digit_dropdown_fallback(
    msnap: WindowSnapshot,
) -> list[OCRTextBox]:
    """
    Fallback OCR for `Select send date` Month dropdown frames containing only isolated
    single digits (`1..9`), which Apple `VNRecognizeTextRequest` drops when no 2+ char
    word appears in the popup. Anchors each unclipped glyph row with a synthetic `'item'`
    token at `2x` resolution so Vision reads `'5 item'` cleanly while preserving exact
    1x row click coordinates.
    """
    if msnap.cg_image is None:
        return []
    pil_1x = msnap.image_1x if msnap.image_1x.mode == "RGB" else msnap.image_1x.convert("RGB")
    w, h = pil_1x.size
    if w < 32 or h < 28:
        return []
    px = pil_1x.load()
    if px is None:
        return []

    active_rows: list[tuple[int, int]] = []
    bg_x = min(w - 1, max(0, w - 28))
    max_scan_x = min(w - 20, 112)
    for y in range(12, max(13, h - 14)):
        bg = px[bg_x, y]
        xs = [
            x
            for x in range(16, max_scan_x)
            if max(
                abs(px[x, y][0] - bg[0]),
                abs(px[x, y][1] - bg[1]),
                abs(px[x, y][2] - bg[2]),
            )
            >= 60
        ]
        if xs:
            active_rows.append((y, max(xs)))
    if not active_rows:
        return []

    bands: list[tuple[int, int, int]] = []
    for y, mx in active_rows:
        if bands and y - bands[-1][1] <= 3:
            bands[-1] = (bands[-1][0], y, max(bands[-1][2], mx))
        else:
            bands.append((y, y, mx))

    up = pil_1x.resize((w * 2, h * 2), Image.Resampling.BICUBIC)
    draw = ImageDraw.Draw(up)
    font = _get_calendar_dropdown_anchor_font()
    painted = 0
    for y0, y1, mx in bands:
        bh = y1 - y0 + 1
        if 7 <= bh <= 24 and mx + 36 < w:
            cy = (y0 + y1) // 2
            bg = px[bg_x, cy]
            fg = (240, 240, 240) if (bg[0] + bg[1] + bg[2]) < 384 else (25, 25, 25)
            draw.text(((mx + 8) * 2, max(0, y0 * 2 - 4)), "item", fill=fg, font=font)
            painted += 1
    if painted == 0:
        return []

    import io
    import Cocoa

    buf = io.BytesIO()
    up.save(buf, format="PNG")
    ns_data = Cocoa.NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
    src = Quartz.CGImageSourceCreateWithData(ns_data, None)
    if src is None:
        return []
    aug_cg = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    if aug_cg is None:
        return []
    aug_snap = WindowSnapshot(
        window_id=msnap.window_id,
        title=msnap.title,
        bounds=msnap.bounds,
        cg_image=aug_cg,
        image_1x=pil_1x,
    )
    raw_boxes = _wx_vis.ocr_region(
        aug_snap,
        uses_language_correction=False,
    )
    out: list[OCRTextBox] = []
    for b in raw_boxes:
        m_lead = re.match(r"^(\d{1,2})(?!\d)", b.text.strip())
        if m_lead is not None:
            out.append(
                OCRTextBox(
                    text=m_lead.group(1),
                    rect=Rect(
                        b.rect.x,
                        b.rect.y,
                        min(b.rect.width, 28.0),
                        b.rect.height,
                    ),
                    confidence=b.confidence,
                )
            )
    return out


def _select_calendar_dropdown_number(
    pid: int,
    dpop_info: dict[str, Any],
    dsnap: WindowSnapshot,
    *,
    is_year: bool,
    target_val: int,
    clamp_to_min_year: bool = False,
    clamp_to_min: bool = False,
) -> tuple[int | None, bool]:
    """
    Open the Year or Month combo-box dropdown inside `Select send date` via passive
    routed click (preserving `pwid` key-window focus so `Qt::Popup` `dpop_wid` never
    auto-dismisses), scroll if needed, and click `target_val` (or the smallest available
    option `>= target_val` when `clamp_to_min` / `clamp_to_min_year` is True).

    Returns `(selected_value_or_none, menu_opened)`.
    """
    allow_clamp = clamp_to_min or (is_year and clamp_to_min_year)
    dpop_wid = int(dpop_info["window_id"])
    dpop_layer = int(dpop_info.get("layer", 3))
    w, h = dsnap.image_1x.size
    click_lx = (96.0 if is_year else 212.0) * (w / 328.0)
    click_ly = 88.0 * (h / 408.0)

    pre_ids = {int(x["window_id"]) for x in _list_all_pid_cgwindows(pid)}
    with target_window_context(pid, dpop_wid), passive_click_context():
        _wx_ax.click_screen_point(*dsnap.to_screen_point(click_lx, click_ly))

    def _find_menu() -> dict[str, Any] | None:
        wins = [
            x
            for x in _list_all_pid_cgwindows(pid, min_width=32.0, min_height=24.0)
            if int(x["window_id"]) not in pre_ids and int(x["layer"]) >= dpop_layer
        ]
        return wins[0] if wins else None

    menu_win = _wx_ax.poll_until(_find_menu, timeout=1.1, interval=0.08, sleep_first=True)
    if menu_win is None:
        return (None, False)
    mwid = int(menu_win["window_id"])
    up_sign: int | None = _wx_ax._CACHED_UPWARD_SCROLL_SIGN

    try:
        for _ in range(10):
            check_cancelled()
            cap_m = _capture_live_ephemeral_window(
                pid, mwid, min_width=32.0, min_height=24.0
            )
            if cap_m is None:
                break
            _, msnap = cap_m
            mboxes = _wx_vis.ocr_region(
                msnap,
                uses_language_correction=False,
            )
            num_boxes: list[tuple[int, OCRTextBox]] = []
            for b in mboxes:
                m_d = re.search(r"\d{1,4}", b.text.strip())
                if m_d is not None:
                    val = int(m_d.group(0))
                    if (is_year and 1998 <= val <= 2100) or (not is_year and 1 <= val <= 12):
                        num_boxes.append((val, b))
            if not is_year and not any(v == target_val for v, _ in num_boxes):
                seen_vals = {v for v, _ in num_boxes}
                for b in _ocr_single_digit_dropdown_fallback(msnap):
                    val = int(b.text)
                    if 1 <= val <= 12 and val not in seen_vals:
                        num_boxes.append((val, b))
                        seen_vals.add(val)
            if not num_boxes:
                break
            num_boxes.sort(key=lambda pair: pair[1].rect.center[1])
            exact = next((b for v, b in num_boxes if v == target_val), None)
            if exact is not None:
                opt_pt = msnap.rect_to_screen_center(exact.rect)
                if not _is_ephemeral_point_targetable(
                    pid, mwid, opt_pt[0], opt_pt[1], min_width=32.0, min_height=24.0
                ):
                    break
                with target_window_context(pid, mwid), passive_click_context():
                    _wx_ax.click_screen_point(*opt_pt)
                time.sleep(0.20)
                return (target_val, True)

            vals = [v for v, _ in num_boxes]
            min_v, max_v = min(vals), max(vals)
            if min_v < target_val < max_v:
                if allow_clamp:
                    next_val, next_box = min(
                        (pair for pair in num_boxes if pair[0] >= target_val),
                        key=lambda pair: pair[0],
                    )
                    opt_pt = msnap.rect_to_screen_center(next_box.rect)
                    if not _is_ephemeral_point_targetable(
                        pid, mwid, opt_pt[0], opt_pt[1], min_width=32.0, min_height=24.0
                    ):
                        break
                    with target_window_context(pid, mwid), passive_click_context():
                        _wx_ax.click_screen_point(*opt_pt)
                    time.sleep(0.20)
                    return (next_val, True)
                break
            is_ascending = len(num_boxes) < 2 or num_boxes[-1][0] >= num_boxes[0][0]
            want_up = (target_val < min_v) if is_ascending else (target_val > max_v)
            menu_area = Rect(0.0, 0.0, float(msnap.image_1x.width), float(msnap.image_1x.height))
            if up_sign is None:
                up_sign = _get_calibrated_upward_sign(pid, mwid, msnap, menu_area)
            prev_sig = compute_region_signature(
                msnap.image_1x,
                menu_area,
                grid_size=(24, 32),
            )
            scroll_dir = up_sign if want_up else -up_sign
            with target_window_context(pid, mwid):
                _wx_ax.post_scroll(
                    msnap.to_screen_point(
                        msnap.bounds.width * 0.5, msnap.bounds.height * 0.5
                    ),
                    scroll_dir * 8,
                )
            time.sleep(0.18)
            cap_m2 = _capture_live_ephemeral_window(
                pid, mwid, min_width=32.0, min_height=24.0
            )
            if cap_m2 is None:
                break
            _, msnap2 = cap_m2
            new_sig = compute_region_signature(
                msnap2.image_1x,
                Rect(0.0, 0.0, float(msnap2.image_1x.width), float(msnap2.image_1x.height)),
                grid_size=(24, 32),
            )
            if signatures_match(prev_sig, new_sig):
                if allow_clamp and target_val < min_v:
                    min_box = min(num_boxes, key=lambda pair: pair[0])[1]
                    opt_pt = msnap.rect_to_screen_center(min_box.rect)
                    if not _is_ephemeral_point_targetable(
                        pid, mwid, opt_pt[0], opt_pt[1], min_width=32.0, min_height=24.0
                    ):
                        break
                    with target_window_context(pid, mwid), passive_click_context():
                        _wx_ax.click_screen_point(*opt_pt)
                    time.sleep(0.20)
                    return (min_v, True)
                break
    finally:
        with uninterruptible_cleanup():
            try:
                if (
                    _find_live_ephemeral_window(
                        pid, mwid, min_width=32.0, min_height=24.0
                    )
                    is not None
                ):
                    # Click static title header inside `dpop_wid` so `mwid` closes WITHOUT dismissing `dpop_wid`!
                    hdr_pt = dsnap.to_screen_point(
                        64.0 * (w / 328.0), 48.0 * (h / 408.0)
                    )
                    if _is_ephemeral_point_targetable(
                        pid,
                        dpop_wid,
                        hdr_pt[0],
                        hdr_pt[1],
                        min_width=220.0,
                        min_height=260.0,
                    ):
                        with target_window_context(pid, dpop_wid), passive_click_context():
                            _wx_ax.click_screen_point(*hdr_pt)
                    else:
                        with target_window_context(pid, mwid):
                            _wx_ax.press_escape()
                    _wx_ax.poll_until(
                        lambda: (
                            True
                            if _find_live_ephemeral_window(
                                pid, mwid, min_width=32.0, min_height=24.0
                            )
                            is None
                            else None
                        ),
                        timeout=0.25,
                        interval=0.05,
                        sleep_first=True,
                    )
            except Exception:  # noqa: BLE001
                pass
    return (None, True)


def _calibrate_calendar_grid(
    dsnap: WindowSnapshot,
    dboxes: list[OCRTextBox],
    year: int,
    month: int,
) -> tuple[int, list[float], list[float]]:
    """
    Calibrate `(firstweekday, col_xs[7], row_ys[6])` for `Select send date`,
    restricting OCR day samples strictly to `140 <= cy <= 336` so header month `'12'`
    at `y ~ 84` never pollutes grid regression.
    """
    w, h = dsnap.image_1x.size
    sx_scale = w / 328.0
    sy_scale = h / 408.0
    default_cols = [(61.0 + c * 31.7) * sx_scale for c in range(7)]
    default_rows = [(155.0 + r * 31.7) * sy_scale for r in range(6)]

    max_day = calendar.monthrange(year, month)[1]
    day_samples: list[tuple[int, float, float]] = []
    for b in dboxes:
        cx, cy = b.rect.center
        if not (138.0 * sy_scale <= cy <= 336.0 * sy_scale):
            continue
        txt = b.text.strip()
        if re.fullmatch(r"\d{1,2}", txt) and b.rect.width <= 38.0 * sx_scale:
            d_val = int(txt)
            if 1 <= d_val <= max_day:
                day_samples.append((d_val, cx, cy))

    best_fw = 0
    best_err = float("inf")
    for fw in (0, 6):
        weeks = calendar.Calendar(firstweekday=fw).monthdayscalendar(year, month)
        pos_map = {
            d: (r_i, c_i)
            for r_i, wk in enumerate(weeks)
            for c_i, d in enumerate(wk)
            if d > 0
        }
        err = 0.0
        matched = 0
        for d_val, cx, cy in day_samples:
            rc = pos_map.get(d_val)
            if rc is not None and rc[0] < 6:
                err += abs(cx - default_cols[rc[1]]) + abs(cy - default_rows[rc[0]])
                matched += 1
        if matched > 0:
            avg_err = err / float(matched)
            if avg_err < best_err:
                best_err = avg_err
                best_fw = fw

    weeks_best = calendar.Calendar(firstweekday=best_fw).monthdayscalendar(year, month)
    pos_best = {
        d: (r_i, c_i)
        for r_i, wk in enumerate(weeks_best)
        for c_i, d in enumerate(wk)
        if d > 0
    }
    col_offsets: list[float] = []
    row_offsets: list[float] = []
    for d_val, cx, cy in day_samples:
        rc = pos_best.get(d_val)
        if rc is not None and rc[0] < 6:
            dx = cx - default_cols[rc[1]]
            dy = cy - default_rows[rc[0]]
            if abs(dx) <= 14.0 and abs(dy) <= 14.0:
                col_offsets.append(dx)
                row_offsets.append(dy)
    med_dx = sorted(col_offsets)[len(col_offsets) // 2] if col_offsets else 0.0
    med_dy = sorted(row_offsets)[len(row_offsets) // 2] if row_offsets else 0.0
    cols = [x + med_dx for x in default_cols]
    rows = [y + med_dy for y in default_rows]
    return (best_fw, cols, rows)


def _select_earliest_active_date_in_range(
    pid: int,
    pwid: int,
    snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    date_from: date,
    eff_to: date,
    *,
    session_stack: ExitStack | None = None,
    recovery_state: _wx_ax.WindowRecoveryState | None = None,
    capture_live_fn: Callable[[], WindowSnapshot | None] | None = None,
) -> bool:
    """
    Open `Select send date` inside a Stage-Manager-aware foreground lease, locate the
    earliest active bright day in `[date_from, eff_to]`, click it (handling both WeChat
    4.2.1's immediate `<50ms` auto-commit close and persistent `OK`-confirmation dialogs
    without stale-window capture), and return `True` (`False` when 0 active days exist).
    """
    cur_snap = snap
    cur_layout = layout
    pt = locate_per_chat_filter_tab(cur_snap, cur_layout, "date")
    if pt is None and capture_live_fn is None:
        raise SearchChatHistoryError(
            "date_picker_unavailable",
            "Could not locate 'Date' filter tab in Search Chat History window",
        )

    hold_for_session = _should_hold_date_lease_for_session(
        session_stack, recovery_state
    )
    committed = False
    pre_list_sig = compute_region_signature(
        cur_snap.image_1x, cur_layout.list_area, grid_size=(64, 64), insets=(8, 6, 16, 6)
    )

    if is_macos_screen_locked():
        raise SearchChatHistoryError(
            "date_picker_unavailable",
            "WeChat's 'Select send date' dialog cannot open while the macOS screen is locked.",
            {
                "screen_locked": True,
                "hint": "Unlock the macOS screen (or disable screen auto-lock) and retry.",
            },
        )

    with ExitStack() as local_lease:
        was_already_in_lease = is_in_foreground_lease()
        if not was_already_in_lease:
            target_stack = (
                session_stack
                if (hold_for_session and session_stack is not None)
                else local_lease
            )
            with target_window_context(pid, pwid):
                target_stack.enter_context(
                    require_foreground_session(
                        pid,
                        reason="open_select_send_date_dialog",
                        allow_hid_input=False,
                        activate_on_enter=True,
                        extra={"window_id": pwid},
                    )
                )
            if (
                target_stack is session_stack
                and recovery_state is not None
            ):
                recovery_state.used_foreground_lease = True
        elif _wx_ax.is_live_wechat_pid(pid):
            ensure_foreground_active(pid, window_id=pwid)

        focus_frontmost_window(pid, pwid)
        if _wx_ax.is_live_wechat_pid(pid):
            time.sleep(0.06)
            if capture_live_fn is not None:
                live_pw = _wx_vis.find_wechat_window_by_id(pid, pwid)
                moved = live_pw is not None and (
                    abs(live_pw["bounds"].x - cur_snap.bounds.x) > 1.5
                    or abs(live_pw["bounds"].y - cur_snap.bounds.y) > 1.5
                    or abs(live_pw["bounds"].width - cur_snap.bounds.width) > 1.5
                    or abs(live_pw["bounds"].height - cur_snap.bounds.height) > 1.5
                )
                if moved or pt is None:
                    ref_s = capture_live_fn()
                    if ref_s is not None:
                        cur_snap = ref_s
                        cur_layout = detect_per_chat_history_layout(cur_snap.image_1x)
                        pt = locate_per_chat_filter_tab(cur_snap, cur_layout, "date")
                        pre_list_sig = compute_region_signature(
                            cur_snap.image_1x,
                            cur_layout.list_area,
                            grid_size=(64, 64),
                            insets=(8, 6, 16, 6),
                        )

        if pt is None and capture_live_fn is not None:
            ref_s = capture_live_fn()
            if ref_s is not None:
                cur_snap = ref_s
                cur_layout = detect_per_chat_history_layout(cur_snap.image_1x)
                pt = locate_per_chat_filter_tab(cur_snap, cur_layout, "date")

        if pt is None:
            raise SearchChatHistoryError(
                "date_picker_unavailable",
                "Could not locate 'Date' filter tab in Search Chat History window",
            )

        # Single baseline `pre_ids` — never reset across retry so a late popup is never toggled closed!
        pre_ids = {int(x["window_id"]) for x in _list_all_pid_cgwindows(pid)}
        dpop_wid: int | None = None
        last_dsnap: WindowSnapshot | None = None
        last_dboxes: list[OCRTextBox] | None = None

        def _find_dpop() -> dict[str, Any] | None:
            cands = [
                x
                for x in _list_all_pid_cgwindows(pid, min_width=220.0, min_height=260.0)
                if int(x["window_id"]) not in pre_ids
                and int(x["window_id"]) != pwid
                and int(x["layer"]) >= 1
            ]
            return cands[0] if cands else None

        def _try_refresh_dpop() -> tuple[dict[str, Any], WindowSnapshot, list[OCRTextBox]] | None:
            nonlocal last_dsnap, last_dboxes
            assert dpop_wid is not None
            cap_d = _capture_live_ephemeral_window(
                pid, dpop_wid, min_width=220.0, min_height=260.0
            )
            if cap_d is None:
                return None
            live_d, ds = cap_d
            d_boxes = _wx_vis.ocr_region(ds)
            last_dsnap = ds
            last_dboxes = d_boxes
            return (live_d, ds, d_boxes)

        def _require_dpop(stage: str) -> tuple[dict[str, Any], WindowSnapshot, list[OCRTextBox]]:
            ref = _try_refresh_dpop()
            if ref is None:
                raise SearchChatHistoryError(
                    "date_picker_unavailable",
                    f"WeChat 'Select send date' dialog closed unexpectedly ({stage})",
                )
            return ref

        def _dismiss_dpop(
            ds: WindowSnapshot | None = None,
            dboxes: list[OCRTextBox] | None = None,
        ) -> None:
            if dpop_wid is None:
                return
            if (
                _find_live_ephemeral_window(
                    pid, dpop_wid, min_width=220.0, min_height=260.0
                )
                is None
            ):
                return
            cancel_b = (
                next(
                    (b for b in dboxes if b.text.strip().casefold() in _CANCEL_LABELS),
                    None,
                )
                if dboxes
                else None
            )
            clicked_cancel = False
            if ds is not None and cancel_b is not None:
                c_pt = ds.rect_to_screen_center(cancel_b.rect)
                if _is_ephemeral_point_targetable(
                    pid,
                    dpop_wid,
                    c_pt[0],
                    c_pt[1],
                    min_width=220.0,
                    min_height=260.0,
                ):
                    with target_window_context(pid, dpop_wid), passive_click_context():
                        _wx_ax.click_screen_point(*c_pt)
                    clicked_cancel = True
            if not clicked_cancel:
                with target_window_context(pid, dpop_wid):
                    _wx_ax.press_escape()
            closed_ok = _wx_ax.poll_until(
                lambda: (
                    True
                    if _find_live_ephemeral_window(
                        pid, dpop_wid, min_width=220.0, min_height=260.0
                    )
                    is None
                    else None
                ),
                timeout=0.35,
                interval=0.06,
                sleep_first=True,
            )
            if (
                not closed_ok
                and _find_live_ephemeral_window(
                    pid, dpop_wid, min_width=220.0, min_height=260.0
                )
                is not None
            ):
                with target_window_context(pid, dpop_wid):
                    _wx_ax.press_escape()
                time.sleep(0.12)

        try:
            # Key-focused click (no `passive_click_context`) so `pwid` holds Qt key-window focus.
            with target_window_context(pid, pwid):
                _wx_ax.click_screen_point(*cur_snap.to_screen_point(pt[0], pt[1]))
            dpop = _wx_ax.poll_until(
                _find_dpop, timeout=0.95, interval=0.08, sleep_first=True
            )
            if dpop is None:
                dpop = _find_dpop()
            if dpop is None:
                check_cancelled()
                if _wx_ax.is_live_wechat_pid(pid):
                    ensure_foreground_active(pid, window_id=pwid)
                focus_frontmost_window(pid, pwid)
                if _wx_ax.is_live_wechat_pid(pid):
                    ax_pw = _wx_ax.find_ax_window_by_id(pid, pwid, exclude_main=True)
                    if ax_pw is not None:
                        try:
                            AXUIElementSetAttributeValue(ax_pw, kAXMainAttribute, True)
                            AXUIElementPerformAction(ax_pw, kAXRaiseAction)
                        except Exception:  # noqa: BLE001
                            pass
                    time.sleep(0.08)
                dpop = _find_dpop()
                if dpop is None:
                    if capture_live_fn is not None:
                        retry_s = capture_live_fn()
                        if retry_s is not None:
                            cur_snap = retry_s
                            cur_layout = detect_per_chat_history_layout(cur_snap.image_1x)
                            pt = locate_per_chat_filter_tab(cur_snap, cur_layout, "date")
                    dpop = _find_dpop()
                    if dpop is None:
                        if pt is None:
                            raise SearchChatHistoryError(
                                "date_picker_unavailable",
                                "Could not locate 'Date' filter tab in Search Chat History window",
                            )
                        with target_window_context(pid, pwid):
                            _wx_ax.click_screen_point(
                                *cur_snap.to_screen_point(pt[0], pt[1])
                            )
                        dpop = _wx_ax.poll_until(
                            _find_dpop, timeout=1.20, interval=0.08, sleep_first=True
                        )
            if dpop is None:
                raise SearchChatHistoryError(
                    "date_picker_unavailable",
                    "Clicked 'Date' tab, but WeChat's 'Select send date' dialog did not appear",
                )
            dpop_wid = int(dpop["window_id"])

            dpop, dsnap, dboxes = _require_dpop("initial_open")
            cur_y, cur_m = _read_calendar_year_month(dsnap, dboxes)
            if cur_y is None or cur_m is None:
                _dismiss_dpop(dsnap, dboxes)
                raise SearchChatHistoryError(
                    "date_picker_unavailable",
                    "Could not parse Year/Month header in 'Select send date' dialog",
                )

            saw_multi_year_menu = False
            start_y, start_m = date_from.year, date_from.month
            if start_y < cur_y:
                chosen_y, opened_y = _select_calendar_dropdown_number(
                    pid,
                    dpop,
                    dsnap,
                    is_year=True,
                    target_val=start_y,
                    clamp_to_min_year=True,
                )
                dpop, dsnap, dboxes = _require_dpop("initial_year_select")
                if not opened_y:
                    # Single-year chats (only `cur_y` has messages) do not open a multi-year dropdown.
                    chosen_y = cur_y
                else:
                    saw_multi_year_menu = True
                    ry, rm = _read_calendar_year_month(dsnap, dboxes)
                    if ry is not None:
                        cur_y = ry
                    if rm is not None:
                        cur_m = rm
                if chosen_y is not None:
                    if cur_y != chosen_y:
                        _dismiss_dpop(dsnap, dboxes)
                        raise SearchChatHistoryError(
                            "date_picker_unavailable",
                            f"Year selector did not switch to {chosen_y} in 'Select send date' dialog",
                        )
                    if chosen_y > eff_to.year:
                        _dismiss_dpop(dsnap, dboxes)
                        return False
                    if chosen_y > start_y:
                        start_y, start_m = chosen_y, 1

            end_y, end_m = eff_to.year, eff_to.month
            if (start_y, start_m) > (end_y, end_m):
                _dismiss_dpop(dsnap, dboxes)
                return False

            total_months = (end_y - start_y) * 12 + (end_m - start_m) + 1
            if total_months > MAX_CALENDAR_MONTHS_SCAN:
                _dismiss_dpop(dsnap, dboxes)
                raise SearchChatHistoryError(
                    "date_range_too_wide",
                    (
                        f"Date range spans {total_months} months (max {MAX_CALENDAR_MONTHS_SCAN}); "
                        "narrow `date_from` / `date_to` or specify a `query` keyword."
                    ),
                )

            y_it, m_it = start_y, start_m
            scanned_m = 0
            while (y_it, m_it) <= (end_y, end_m) and not committed:
                check_cancelled()
                scanned_m += 1
                report_progress(
                    float(scanned_m),
                    float(total_months),
                    f"Scanning calendar {y_it:04d}-{m_it:02d} for active chat dates...",
                )
                if cur_y != y_it:
                    chosen_yi, opened_yi = _select_calendar_dropdown_number(
                        pid, dpop, dsnap, is_year=True, target_val=y_it
                    )
                    dpop, dsnap, dboxes = _require_dpop("year_select")
                    if not opened_yi:
                        if not saw_multi_year_menu and cur_y < y_it:
                            _dismiss_dpop(dsnap, dboxes)
                            return False
                        _dismiss_dpop(dsnap, dboxes)
                        raise SearchChatHistoryError(
                            "date_picker_unavailable",
                            "Could not open Year selector dropdown in 'Select send date' dialog",
                        )
                    saw_multi_year_menu = True
                    ry, rm = _read_calendar_year_month(dsnap, dboxes)
                    if ry is not None:
                        cur_y = ry
                    if rm is not None:
                        cur_m = rm
                    if chosen_yi is None:
                        y_it += 1
                        m_it = 1
                        continue
                    if cur_y != y_it:
                        _dismiss_dpop(dsnap, dboxes)
                        raise SearchChatHistoryError(
                            "date_picker_unavailable",
                            f"Year selector did not switch to {y_it} in 'Select send date' dialog",
                        )
                if cur_m != m_it:
                    chosen_mi, opened_mi = _select_calendar_dropdown_number(
                        pid,
                        dpop,
                        dsnap,
                        is_year=False,
                        target_val=m_it,
                        clamp_to_min=True,
                    )
                    dpop, dsnap, dboxes = _require_dpop("month_select")
                    if not opened_mi:
                        # Single-month chats in `cur_y` (only `cur_m` has messages) keep `cur_m` fixed.
                        if cur_y == y_it and cur_m > m_it:
                            if (y_it, cur_m) > (end_y, end_m):
                                _dismiss_dpop(dsnap, dboxes)
                                return False
                            m_it = cur_m
                        elif cur_y == y_it and cur_m < m_it:
                            y_it += 1
                            m_it = 1
                            continue
                        else:
                            _dismiss_dpop(dsnap, dboxes)
                            raise SearchChatHistoryError(
                                "date_picker_unavailable",
                                "Could not open Month selector dropdown in 'Select send date' dialog",
                            )
                    else:
                        ry, rm = _read_calendar_year_month(dsnap, dboxes)
                        if ry is not None:
                            cur_y = ry
                        if rm is not None:
                            cur_m = rm
                        if chosen_mi is None:
                            if m_it == 12:
                                y_it += 1
                                m_it = 1
                            else:
                                m_it += 1
                            continue
                        if chosen_mi > m_it:
                            if (y_it, chosen_mi) > (end_y, end_m):
                                _dismiss_dpop(dsnap, dboxes)
                                return False
                            m_it = chosen_mi
                        if cur_m != m_it or cur_y != y_it:
                            _dismiss_dpop(dsnap, dboxes)
                            raise SearchChatHistoryError(
                                "date_picker_unavailable",
                                f"Month selector did not switch to {y_it:04d}-{m_it:02d} in 'Select send date' dialog",
                            )

                fw, cols, rows = _calibrate_calendar_grid(dsnap, dboxes, y_it, m_it)
                weeks = calendar.Calendar(firstweekday=fw).monthdayscalendar(y_it, m_it)
                for r_idx, wk in enumerate(weeks):
                    if r_idx >= len(rows) or committed:
                        break
                    for c_idx, d_val in enumerate(wk):
                        if d_val <= 0:
                            continue
                        cand_dt = date(y_it, m_it, d_val)
                        if not (date_from <= cand_dt <= eff_to):
                            continue
                        cell_rect = Rect(
                            cols[c_idx] - 11.0,
                            rows[r_idx] - 9.0,
                            22.0,
                            18.0,
                        )
                        if is_primary_or_highlight_text_box(
                            dsnap.image_1x,
                            cell_rect,
                            dark_min_bright=155,
                            light_max_dark=135,
                        ):
                            day_pt = dsnap.to_screen_point(cols[c_idx], rows[r_idx])
                            if not _is_ephemeral_point_targetable(
                                pid,
                                dpop_wid,
                                day_pt[0],
                                day_pt[1],
                                min_width=220.0,
                                min_height=260.0,
                            ):
                                raise SearchChatHistoryError(
                                    "date_picker_unavailable",
                                    "WeChat 'Select send date' dialog disappeared or became occluded before day click",
                                )
                            with target_window_context(pid, dpop_wid), passive_click_context():
                                _wx_ax.click_screen_point(*day_pt)

                            # State A (WeChat 4.2.1): clicking an active day immediately commits and destroys `dpop_wid` (<50ms).
                            auto_closed = _wx_ax.poll_until(
                                lambda: (
                                    True
                                    if _find_live_ephemeral_window(
                                        pid,
                                        dpop_wid,
                                        min_width=220.0,
                                        min_height=260.0,
                                    )
                                    is None
                                    else None
                                ),
                                timeout=0.30,
                                interval=0.05,
                                sleep_first=True,
                            )
                            if auto_closed:
                                committed = True
                                break

                            # State B (persistent confirmation variant): popup stayed open waiting for `'OK'`.
                            ref2 = _try_refresh_dpop()
                            if ref2 is None:
                                committed = True
                                break
                            _, dsnap2, dboxes2 = ref2
                            ok_b = next(
                                (
                                    b
                                    for b in dboxes2
                                    if b.text.strip().casefold() in _OK_LABELS
                                    and b.rect.y >= dsnap2.image_1x.height * 0.72
                                ),
                                None,
                            )
                            w2, h2 = dsnap2.image_1x.size
                            ok_pt = (
                                dsnap2.rect_to_screen_center(ok_b.rect)
                                if ok_b is not None
                                else dsnap2.to_screen_point(
                                    204.0 * (w2 / 328.0), 339.0 * (h2 / 408.0)
                                )
                            )
                            if not _is_ephemeral_point_targetable(
                                pid,
                                dpop_wid,
                                ok_pt[0],
                                ok_pt[1],
                                min_width=220.0,
                                min_height=260.0,
                            ):
                                if (
                                    _find_live_ephemeral_window(
                                        pid,
                                        dpop_wid,
                                        min_width=220.0,
                                        min_height=260.0,
                                    )
                                    is None
                                ):
                                    committed = True
                                    break
                                raise SearchChatHistoryError(
                                    "date_picker_unavailable",
                                    "WeChat 'Select send date' OK button is occluded or out of bounds",
                                )
                            with target_window_context(pid, dpop_wid), passive_click_context():
                                _wx_ax.click_screen_point(*ok_pt)
                            closed_after_ok = _wx_ax.poll_until(
                                lambda: (
                                    True
                                    if _find_live_ephemeral_window(
                                        pid,
                                        dpop_wid,
                                        min_width=220.0,
                                        min_height=260.0,
                                    )
                                    is None
                                    else None
                                ),
                                timeout=1.2,
                                interval=0.08,
                                sleep_first=True,
                            )
                            if not closed_after_ok:
                                raise SearchChatHistoryError(
                                    "date_picker_unavailable",
                                    "Clicked 'OK' in 'Select send date', but the dialog did not close",
                                )
                            committed = True
                            break

                if not committed:
                    if m_it == 12:
                        y_it += 1
                        m_it = 1
                    else:
                        m_it += 1

            if not committed:
                _dismiss_dpop(dsnap, dboxes)
                return False
        finally:
            # Always clean up any remaining `mwid` / `dpop_wid` BEFORE `local_lease` exits!
            with uninterruptible_cleanup():
                try:
                    if not committed:
                        lingering = [
                            x
                            for x in _list_all_pid_cgwindows(
                                pid, min_width=28.0, min_height=24.0
                            )
                            if int(x["window_id"]) not in pre_ids
                            and int(x["window_id"]) != pwid
                            and int(x["layer"]) >= 1
                        ]
                        for lp in sorted(
                            lingering,
                            key=lambda item: int(item["layer"]),
                            reverse=True,
                        ):
                            lwid = int(lp["window_id"])
                            if dpop_wid is not None and lwid == dpop_wid:
                                _dismiss_dpop(last_dsnap, last_dboxes)
                            else:
                                with target_window_context(pid, lwid):
                                    _wx_ax.press_escape()
                                time.sleep(0.08)
                except Exception:  # noqa: BLE001
                    pass

    # Wait briefly outside `local_lease` for `pwid` to render the jumped date timeline.
    if capture_live_fn is not None:
        def _probe_date_applied() -> bool | None:
            check_cancelled()
            cs = capture_live_fn()
            if cs is None:
                return True
            cl = detect_per_chat_history_layout(cs.image_1x)
            if _detect_search_bar_chip_right(cs, cl, "date") is not None:
                return True
            new_sig = compute_region_signature(
                cs.image_1x, cl.list_area, grid_size=(64, 64), insets=(8, 6, 16, 6)
            )
            if not signatures_match(new_sig, pre_list_sig):
                return True
            return None

        _wx_ax.poll_until(
            _probe_date_applied, timeout=0.55, interval=0.08, sleep_first=True
        )
    else:
        time.sleep(0.25)
    return True


def _collect_date_timeline_oldest_first(
    *,
    pid: int,
    pwid: int,
    initial_snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    chat_label: str,
    date_from: date,
    eff_to: date,
    today: date,
    needed_count: int,
    capture_live_fn: Callable[[], WindowSnapshot | None] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Scan `Date` jump timeline (`oldest_first`), tracking left-aligned `YYYY-MM-DD` banners."""
    snap = initial_snap
    cur_layout = layout
    up_sign: int | None = _wx_ax._CACHED_UPWARD_SCROLL_SIGN

    collected_subs: list[ForwardedSubMessage] = []
    active_banner: date = date_from
    saw_dated_row = False
    last_sig: bytes | None = None
    last_sender = "UNKNOWN"
    moved_any = False
    unchanged = 0
    scrolls = 0
    hit_end = False
    eff_max_scrolls = _compute_history_max_scrolls(needed_count)

    while True:
        check_cancelled()
        list_area = cur_layout.list_area
        # Exclude top 38pt sticky `YYYY-MM-DD` banner from scroll-change signature.
        sig_area = Rect(
            list_area.x,
            min(list_area.bottom - 20.0, list_area.y + 38.0),
            list_area.width,
            max(20.0, list_area.height - 38.0),
        )
        cur_sig = compute_region_signature(
            snap.image_1x, sig_area, grid_size=(72, 72), insets=(6, 6, 18, 6)
        )
        same_frame = signatures_match(cur_sig, last_sig)
        if same_frame:
            unchanged += 1
        else:
            unchanged = 0
            if last_sig is not None:
                moved_any = True

        at_bottom = same_frame and (not moved_any or unchanged >= 2)
        at_top = scrolls == 0 and not moved_any

        if last_sig is None or not same_frame or at_bottom:
            raw_boxes = _wx_vis.ocr_region(snap, list_area)
            if _is_history_empty_boxes(raw_boxes) and not collected_subs:
                return ([], True)

            banners: list[tuple[float, date]] = []
            content_boxes: list[OCRTextBox] = []
            for b in raw_boxes:
                b_dt = (
                    parse_history_date_banner(b.text)
                    if b.rect.x <= list_area.x + 54.0
                    else None
                )
                if b_dt is not None:
                    banners.append((b.rect.center[1], b_dt))
                else:
                    content_boxes.append(b)
            banners.sort(key=lambda pair: pair[0])

            frame_start_banner = active_banner
            if banners and banners[0][0] <= list_area.y + 42.0:
                frame_start_banner = banners[0][1]

            parse_area = (
                Rect(
                    list_area.x,
                    list_area.y + 34.0,
                    list_area.width,
                    max(30.0, list_area.height - 34.0),
                )
                if (banners and banners[0][0] <= list_area.y + 42.0)
                else list_area
            )
            _, entries, _, _ = parse_search_detail_entries(
                snap.image_1x,
                parse_area,
                content_boxes,
                initial_sender=last_sender,
                at_top=at_top,
                at_bottom=at_bottom,
            )

            passed_upper = False
            frame_valid: list[ForwardedSubMessage] = []
            cur_banner = frame_start_banner
            for e in entries:
                for by, bdt in banners:
                    if by <= e.header_y + 4.0 and bdt >= cur_banner:
                        cur_banner = bdt
                resolved_dt, had_day_signal = resolve_date_timeline_entry_date(
                    e.time,
                    today=today,
                    banner_date=cur_banner,
                    saw_dated_row=saw_dated_row,
                )
                if had_day_signal:
                    saw_dated_row = True
                    if resolved_dt > cur_banner:
                        cur_banner = resolved_dt
                if resolved_dt > eff_to:
                    passed_upper = True
                    break
                if resolved_dt >= date_from:
                    frame_valid.append(
                        ForwardedSubMessage(
                            sender=e.sender,
                            time=e.time,
                            text=e.text,
                            forwarded_title=resolved_dt.isoformat(),
                        )
                    )
                last_sender = e.sender

            if any(bdt > eff_to for _, bdt in banners):
                passed_upper = True

            if frame_valid:
                collected_subs, _ = merge_newer_forwarded_messages(
                    collected_subs, frame_valid
                )

            if collected_subs and collected_subs[-1].forwarded_title:
                active_banner = date.fromisoformat(collected_subs[-1].forwarded_title)
            elif banners:
                active_banner = banners[0][1]

            if passed_upper:
                hit_end = True
                break

        if len(collected_subs) >= needed_count:
            break
        if same_frame and (not moved_any or unchanged >= 2):
            hit_end = True
            break
        if scrolls >= eff_max_scrolls:
            break

        last_sig = cur_sig
        if up_sign is None:
            up_sign = _get_calibrated_upward_sign(pid, pwid, snap, list_area)
        down_sign = -up_sign
        step_units = _wx_ax.compute_scroll_lines(
            max(120.0, list_area.height * 0.58), min_lines=3, max_lines=48
        )
        scroll_pt = snap.to_screen_point(
            list_area.x + list_area.width * 0.42, list_area.center[1]
        )
        with target_window_context(pid, pwid):
            _wx_ax.post_scroll(scroll_pt, down_sign * step_units)
        time.sleep(0.18)
        scrolls += 1
        report_progress(
            float(min(len(collected_subs), needed_count)),
            float(needed_count),
            f"Scanning {chat_label!r} history by date ({len(collected_subs)}/{needed_count} messages, {scrolls} screens)...",
        )
        if capture_live_fn is not None:
            next_s = capture_live_fn()
            if next_s is None:
                break
            snap = next_s
        else:
            live = next(
                (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == pwid),
                None,
            )
            if live is None:
                break
            snap = _wx_vis.capture_window(live)
        if snap.image_1x.size != cur_layout.window_size:
            cur_layout = detect_per_chat_history_layout(snap.image_1x)

    items = [
        {
            "chat_name": chat_label,
            "sender": sub.sender,
            "time": sub.time,
            "date": sub.forwarded_title or date_from.isoformat(),
            "text": sub.text,
        }
        for sub in collected_subs
    ]
    return (items, hit_end)


def _collect_all_messages_newest_first(
    *,
    pid: int,
    win_id: int,
    initial_snap: WindowSnapshot,
    detail_area_fn: Any,
    chat_label: str,
    date_from: date | None,
    date_to: date | None,
    today: date,
    needed_count: int,
    capture_live_fn: Callable[[], WindowSnapshot | None] | None = None,
    collect_full_range: bool = False,
    max_scrolls_override: int | None = None,
) -> tuple[list[dict[str, Any]], bool, bool, str | None]:
    """Scan an `all` / `SearchMsgDetailView` pane (`newest_first`) with optional date bounds."""
    snap = initial_snap
    up_sign: int | None = _wx_ax._CACHED_UPWARD_SCROLL_SIGN

    raw_subs: list[ForwardedSubMessage] = []
    last_sig: bytes | None = None
    last_sender = "UNKNOWN"
    moved_any = False
    unchanged = 0
    scrolls = 0
    hit_bottom = False
    reached_before_from = False
    explicit_year_ceil: int | None = None
    oldest_seen: date | None = None
    has_date_bounds = date_from is not None or date_to is not None

    def _filter_ready() -> tuple[list[dict[str, Any]], int, bool]:
        nonlocal explicit_year_ceil, oldest_seen
        kept: list[dict[str, Any]] = []
        consec_older = 0
        stop_early = False
        cur_ceil: int | None = None
        last_known_dt: date | None = None
        for sub in raw_subs:
            dt, had_y = resolve_wechat_date_with_year_flag(
                sub.time, today=today, explicit_year_ceiling=cur_ceil
            )
            if dt is not None:
                last_known_dt = dt
                if had_y:
                    cur_ceil = dt.year if cur_ceil is None else min(cur_ceil, dt.year)
                oldest_seen = dt if oldest_seen is None else min(oldest_seen, dt)
            eff_dt = dt if dt is not None else last_known_dt
            if has_date_bounds and eff_dt is None:
                continue
            if date_to is not None and eff_dt is not None and eff_dt > date_to:
                consec_older = 0
                continue
            if date_from is not None and eff_dt is not None and eff_dt < date_from:
                consec_older += 1
                if consec_older >= 2 or had_y:
                    stop_early = True
                    break
                continue
            consec_older = 0
            kept.append(
                {
                    "chat_name": chat_label,
                    "sender": sub.sender,
                    "time": sub.time,
                    "date": eff_dt.isoformat() if eff_dt is not None else None,
                    "text": sub.text,
                }
            )
        explicit_year_ceil = cur_ceil
        return (kept, consec_older, stop_early)

    kept_items: list[dict[str, Any]] = []
    eff_collect_cap = (
        int(max_scrolls_override)
        if max_scrolls_override is not None
        else _compute_history_max_scrolls(needed_count)
    )
    ff_scrolls = 0
    collect_scrolls = 0
    while True:
        check_cancelled()
        detail_area: Rect = detail_area_fn(snap)
        cur_sig = compute_region_signature(
            snap.image_1x, detail_area, grid_size=(80, 80), insets=(10, 6, 24, 6)
        )
        same_frame = signatures_match(cur_sig, last_sig)
        if same_frame:
            unchanged += 1
        else:
            unchanged = 0
            if last_sig is not None:
                moved_any = True

        at_bottom = same_frame and (not moved_any or unchanged >= 2)
        at_top = (ff_scrolls + collect_scrolls) == 0 and not moved_any

        if last_sig is None or not same_frame or at_bottom:
            boxes = _wx_vis.ocr_region(snap, detail_area)
            if _is_history_empty_boxes(boxes) and not raw_subs:
                return ([], True, False, None)
            _, entries, _, is_emp = parse_search_detail_entries(
                snap.image_1x,
                detail_area,
                boxes,
                initial_sender=last_sender,
                at_top=at_top,
                at_bottom=at_bottom,
            )
            if is_emp and not raw_subs:
                return ([], True, False, None)
            if entries:
                raw_subs, _ = merge_newer_forwarded_messages(
                    raw_subs,
                    [
                        ForwardedSubMessage(sender=e.sender, time=e.time, text=e.text)
                        for e in entries
                    ],
                )
                last_sender = entries[-1].sender
            kept_items, _, stop_early = _filter_ready()
            if stop_early:
                reached_before_from = True
                break

        if not collect_full_range and len(kept_items) >= needed_count:
            break
        if same_frame and (not moved_any or unchanged >= 2):
            hit_bottom = True
            break
        in_fastforward = date_to is not None and not kept_items
        if in_fastforward:
            if ff_scrolls >= max(0, int(MAX_FASTFORWARD_SCROLLS)):
                break
        elif collect_scrolls >= eff_collect_cap:
            break

        last_sig = cur_sig
        if up_sign is None:
            up_sign = _get_calibrated_upward_sign(pid, win_id, snap, detail_area)
        down_sign = -up_sign
        step_units = _wx_ax.compute_scroll_lines(
            max(120.0, detail_area.height * 0.60), min_lines=3, max_lines=52
        )
        scroll_pt = snap.to_screen_point(
            detail_area.x + min(max(48.0, detail_area.width * 0.42), detail_area.width - 64.0),
            detail_area.center[1],
        )
        with target_window_context(pid, win_id):
            _wx_ax.post_scroll(scroll_pt, down_sign * step_units)
        time.sleep(0.18)
        if in_fastforward:
            ff_scrolls += 1
        else:
            collect_scrolls += 1
        scrolls = ff_scrolls + collect_scrolls
        if collect_full_range:
            cap_total = float(max(1, eff_collect_cap))
            report_progress(
                float(min(scrolls, max(1, eff_collect_cap))),
                cap_total,
                f"Scanning {chat_label!r} full date range ({len(kept_items)} matched, {scrolls} screens)...",
            )
        else:
            report_progress(
                float(min(len(kept_items), needed_count)),
                float(needed_count),
                f"Scanning {chat_label!r} messages ({len(kept_items)}/{needed_count} matched, {scrolls} screens)...",
            )
        if capture_live_fn is not None:
            next_s = capture_live_fn()
            if next_s is None:
                break
            snap = next_s
        else:
            live = next(
                (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == win_id),
                None,
            )
            if live is None:
                break
            snap = _wx_vis.capture_window(live)

    exhausted = hit_bottom or reached_before_from
    truncated = not exhausted and len(kept_items) < needed_count
    return (
        kept_items,
        exhausted,
        truncated,
        oldest_seen.isoformat() if oldest_seen is not None else None,
    )


def parse_category_card_rows(
    image_1x: Image.Image,
    list_area: Rect,
    ocr_boxes: list[OCRTextBox],
    *,
    category: str,
    chat_label: str,
    at_top: bool = True,
    at_bottom: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """
    Parse 2-line structured rows for `files` and `links`/`music`/`mini_programs`/`channels`,
    anchoring each ~71pt card by its right-aligned timestamp while excluding left thumbnails.
    """
    if _is_history_empty_boxes(ocr_boxes):
        return ([], True)

    left_cut_x = list_area.x + 66.0
    right_col_x = list_area.x + max(320.0, list_area.width * 0.72)
    right_edge_min = list_area.right - 72.0

    in_boxes = [
        b
        for b in ocr_boxes
        if list_area.y + 1.0 <= b.rect.center[1] <= list_area.bottom - 1.0
        and b.rect.right > left_cut_x
        and b.text.strip()
    ]
    if not in_boxes:
        return ([], False)

    def _is_right_ts_box(b: OCRTextBox) -> bool:
        t = " ".join(b.text.strip().split())
        return (
            b.rect.x >= right_col_x
            and b.rect.right >= right_edge_min
            and bool(_DETAIL_TIMESTAMP_RE.match(t) or _wx_ax._TIME_LIKE_RE.match(t))
            and not is_primary_or_highlight_text_box(
                image_1x, b.rect, dark_min_bright=195, light_max_dark=95
            )
        )

    def _is_right_size_box(b: OCRTextBox) -> bool:
        if category != "files":
            return False
        t = " ".join(b.text.strip().split())
        return (
            b.rect.x >= right_col_x - 16.0
            and b.rect.right >= right_edge_min
            and parse_wechat_size_to_bytes(t)[0] is not None
            and not is_primary_or_highlight_text_box(
                image_1x, b.rect, dark_min_bright=195, light_max_dark=95
            )
        )

    def _is_right_meta(b: OCRTextBox) -> bool:
        return _is_right_ts_box(b) or _is_right_size_box(b)

    lines = _wx_ax._cluster_and_merge_lines(
        in_boxes,
        cy_tolerance=6.5,
        max_gap=16.0,
        can_merge=lambda l_b, r_b, _g: not (
            _is_right_meta(l_b) or _is_right_meta(r_b)
        ),
    )

    ts_anchors: list[tuple[float, str, OCRTextBox]] = []
    other_lines: list[OCRTextBox] = []
    for ln in lines:
        txt = " ".join(ln.text.strip().split())
        if _is_right_ts_box(ln):
            if not at_top and ln.rect.y <= list_area.y + 8.0:
                continue
            if not at_bottom and ln.rect.bottom >= list_area.bottom - 10.0:
                continue
            ts_anchors.append((ln.rect.center[1], _normalize_search_timestamp(txt), ln))
        elif ln.rect.x >= left_cut_x - 8.0:
            other_lines.append(ln)

    ts_anchors.sort(key=lambda item: item[0])
    if not ts_anchors:
        return ([], False)

    cards: list[dict[str, Any]] = []
    n_ts = len(ts_anchors)
    min_bottom_margin = 42.0 if category == "files" else 26.0
    for idx, (t_cy, ts_str, ts_box) in enumerate(ts_anchors):
        if category == "files":
            band_y0 = (
                max(list_area.y, t_cy - 18.0)
                if idx == 0
                else max((ts_anchors[idx - 1][0] + t_cy) * 0.5 + 8.0, t_cy - 18.0)
            )
            band_y1 = (
                min(list_area.bottom, t_cy + 42.0)
                if idx + 1 == n_ts
                else min((t_cy + ts_anchors[idx + 1][0]) * 0.5 + 8.0, t_cy + 42.0)
            )
        else:
            band_y0 = (
                max(list_area.y, t_cy - 30.0)
                if idx == 0
                else (ts_anchors[idx - 1][0] + t_cy) * 0.5
            )
            band_y1 = (
                min(list_area.bottom, t_cy + 34.0)
                if idx + 1 == n_ts
                else (t_cy + ts_anchors[idx + 1][0]) * 0.5
            )
        if (
            not at_bottom
            and idx + 1 == n_ts
            and (list_area.bottom - ts_box.rect.y) < min_bottom_margin
        ):
            continue

        band_boxes = [
            b for b in other_lines if band_y0 <= b.rect.center[1] < band_y1
        ]
        band_boxes.sort(key=lambda b: (b.rect.y, b.rect.x))

        if category == "files":
            file_size: str | None = None
            size_bytes: int | None = None
            left_texts: list[tuple[float, str, bool]] = []
            for b in band_boxes:
                btxt = " ".join(b.text.strip().split())
                if _is_right_size_box(b):
                    sz_lbl, sz_b = parse_wechat_size_to_bytes(btxt)
                    if sz_lbl is not None:
                        file_size, size_bytes = sz_lbl, sz_b
                        continue
                is_prim = is_primary_or_highlight_text_box(
                    image_1x, b.rect, dark_min_bright=160, light_max_dark=130
                )
                left_texts.append((b.rect.y, btxt, is_prim))
            if not left_texts:
                continue
            filename = left_texts[0][1]
            sender: str | None = left_texts[1][1] if len(left_texts) >= 2 else None
            summary = (
                f"[File] {filename} ({file_size})" if file_size else f"[File] {filename}"
            )
            cards.append(
                {
                    "chat_name": chat_label,
                    "category": "files",
                    "filename": filename,
                    "sender": sender,
                    "time": ts_str,
                    "file_size": file_size,
                    "size_bytes": size_bytes,
                    "text": summary,
                }
            )
        else:
            left_lines: list[tuple[str, bool]] = [
                (
                    " ".join(b.text.strip().split()),
                    is_primary_or_highlight_text_box(
                        image_1x, b.rect, dark_min_bright=165, light_max_dark=125
                    ),
                )
                for b in band_boxes
                if not _is_right_meta(b)
            ]
            if not left_lines:
                continue
            title: str | None = None
            source: str | None = None
            sender = None
            if len(left_lines) == 1:
                only_txt, is_p = left_lines[0]
                if not is_p and _PIPE_SPLIT_RE.search(only_txt):
                    parts = _PIPE_SPLIT_RE.split(only_txt)
                    source = " | ".join(parts[:-1]).strip() or None
                    sender = parts[-1].strip() or None
                    title = source
                else:
                    title = only_txt
            else:
                meta_txt = left_lines[-1][0]
                title = " ".join(t for t, _ in left_lines[:-1]).strip() or None
                if _PIPE_SPLIT_RE.search(meta_txt):
                    parts = _PIPE_SPLIT_RE.split(meta_txt)
                    source = " | ".join(parts[:-1]).strip() or None
                    sender = parts[-1].strip() or None
                else:
                    sender = meta_txt.strip() or None
            tag = category.replace("_", " ").title()
            disp = title or source or f"[{tag}]"
            src_suffix = f" ({source})" if source and source != disp else ""
            cards.append(
                {
                    "chat_name": chat_label,
                    "category": category,
                    "title": title,
                    "source": source,
                    "sender": sender,
                    "time": ts_str,
                    "text": f"[{tag}] {disp}{src_suffix}",
                }
            )

    return (cards, False)


def _collect_category_cards_newest_first(
    *,
    pid: int,
    pwid: int,
    initial_snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    category: str,
    chat_label: str,
    date_from: date | None,
    date_to: date | None,
    today: date,
    needed_count: int,
    capture_live_fn: Callable[[], WindowSnapshot | None] | None = None,
) -> tuple[list[dict[str, Any]], bool, bool, str | None]:
    snap = initial_snap
    cur_layout = layout
    up_sign: int | None = _wx_ax._CACHED_UPWARD_SCROLL_SIGN

    all_raw: list[dict[str, Any]] = []
    last_sig: bytes | None = None
    moved_any = False
    unchanged = 0
    scrolls = 0
    hit_bottom = False
    reached_before_from = False
    oldest_seen: date | None = None
    has_date_bounds = date_from is not None or date_to is not None

    def _card_key(c: dict[str, Any]) -> tuple[str, str, str]:
        main = str(c.get("filename") or c.get("title") or c.get("text") or "").strip().casefold()
        snd = str(c.get("sender") or "").strip().casefold()
        tm = str(c.get("time") or "").strip().casefold()
        return (main, snd, tm)

    def _merge_cards(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not existing:
            return list(incoming)
        if not incoming:
            return existing
        ex_keys = [_card_key(c) for c in existing]
        in_keys = [_card_key(c) for c in incoming]
        max_ov = min(len(existing), len(incoming))
        best_ov = 0
        for ov in range(max_ov, 0, -1):
            if ex_keys[-ov:] == in_keys[:ov]:
                best_ov = ov
                break
        if best_ov > 0:
            return existing + incoming[best_ov:]
        tail_set = set(ex_keys[-12:])
        out = list(existing)
        for c, k in zip(incoming, in_keys):
            if k not in tail_set:
                out.append(c)
        return out

    def _filter_cards() -> tuple[list[dict[str, Any]], bool]:
        nonlocal oldest_seen
        kept: list[dict[str, Any]] = []
        consec_older = 0
        cur_ceil: int | None = None
        last_known_dt: date | None = None
        for c in all_raw:
            dt, had_y = resolve_wechat_date_with_year_flag(
                c.get("time"), today=today, explicit_year_ceiling=cur_ceil
            )
            if dt is not None:
                last_known_dt = dt
                if had_y:
                    cur_ceil = dt.year if cur_ceil is None else min(cur_ceil, dt.year)
                oldest_seen = dt if oldest_seen is None else min(oldest_seen, dt)
            eff_dt = dt if dt is not None else last_known_dt
            if has_date_bounds and eff_dt is None:
                continue
            if date_to is not None and eff_dt is not None and eff_dt > date_to:
                consec_older = 0
                continue
            if date_from is not None and eff_dt is not None and eff_dt < date_from:
                consec_older += 1
                if consec_older >= 2 or had_y:
                    return (kept, True)
                continue
            consec_older = 0
            item = dict(c)
            item["date"] = eff_dt.isoformat() if eff_dt is not None else None
            kept.append(item)
        return (kept, False)

    kept_items: list[dict[str, Any]] = []
    eff_collect_cap = _compute_history_max_scrolls(needed_count)
    ff_scrolls = 0
    collect_scrolls = 0
    while True:
        check_cancelled()
        la = cur_layout.list_area
        cur_sig = compute_region_signature(
            snap.image_1x, la, grid_size=(72, 72), insets=(8, 6, 18, 6)
        )
        same_frame = signatures_match(cur_sig, last_sig)
        if same_frame:
            unchanged += 1
        else:
            unchanged = 0
            if last_sig is not None:
                moved_any = True

        at_bottom = same_frame and (not moved_any or unchanged >= 2)
        at_top = (ff_scrolls + collect_scrolls) == 0 and not moved_any

        if last_sig is None or not same_frame or at_bottom:
            boxes = _wx_vis.ocr_region(snap, la)
            frame_cards, is_emp = parse_category_card_rows(
                snap.image_1x,
                la,
                boxes,
                category=category,
                chat_label=chat_label,
                at_top=at_top,
                at_bottom=at_bottom,
            )
            if is_emp and not all_raw:
                return ([], True, False, None)
            all_raw = _merge_cards(all_raw, frame_cards)
            kept_items, stop_early = _filter_cards()
            if stop_early:
                reached_before_from = True
                break

        if len(kept_items) >= needed_count:
            break
        if same_frame and (not moved_any or unchanged >= 2):
            hit_bottom = True
            break
        in_fastforward = date_to is not None and not kept_items
        if in_fastforward:
            if ff_scrolls >= max(0, int(MAX_FASTFORWARD_SCROLLS)):
                break
        elif collect_scrolls >= eff_collect_cap:
            break

        last_sig = cur_sig
        if up_sign is None:
            up_sign = _get_calibrated_upward_sign(pid, pwid, snap, la)
        down_sign = -up_sign
        step_units = _wx_ax.compute_scroll_lines(
            max(120.0, la.height * 0.58), min_lines=3, max_lines=48
        )
        scroll_pt = snap.to_screen_point(la.x + la.width * 0.45, la.center[1])
        with target_window_context(pid, pwid):
            _wx_ax.post_scroll(scroll_pt, down_sign * step_units)
        time.sleep(0.18)
        if in_fastforward:
            ff_scrolls += 1
        else:
            collect_scrolls += 1
        scrolls = ff_scrolls + collect_scrolls
        report_progress(
            float(min(len(kept_items), needed_count)),
            float(needed_count),
            f"Scanning {chat_label!r} {category} ({len(kept_items)}/{needed_count} items, {scrolls} screens)...",
        )
        if capture_live_fn is not None:
            next_s = capture_live_fn()
            if next_s is None:
                break
            snap = next_s
        else:
            live = next(
                (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == pwid),
                None,
            )
            if live is None:
                break
            snap = _wx_vis.capture_window(live)
        if snap.image_1x.size != cur_layout.window_size:
            cur_layout = detect_per_chat_history_layout(snap.image_1x)

    exhausted = hit_bottom or reached_before_from
    truncated = not exhausted and len(kept_items) < needed_count
    return (
        kept_items,
        exhausted,
        truncated,
        oldest_seen.isoformat() if oldest_seen is not None else None,
    )


def _tile_is_occupied(
    rgb: Image.Image,
    tile_rect: Rect,
    bg_rgb: tuple[int, int, int],
) -> bool:
    """Detect an occupied `Media` thumbnail (including uniform white/black or dark table screenshots)."""
    w, h = rgb.size
    clamped = tile_rect.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x) + 4)
    y0 = max(0, int(clamped.y) + 4)
    x1 = min(w, int(clamped.right) - 4)
    y1 = min(h, int(clamped.bottom) - 4)
    if x1 - x0 < 16 or y1 - y0 < 16:
        return False
    crop = rgb.crop((x0, y0, x1, y1))
    stat = ImageStat.Stat(crop)
    if max(stat.stddev) >= 2.5:
        return True
    raw = crop.tobytes()
    bg_r, bg_g, bg_b = bg_rgb
    diff_px = 0
    total_px = 0
    for off in range(0, len(raw), 12):
        total_px += 1
        if (
            max(
                abs(raw[off] - bg_r),
                abs(raw[off + 1] - bg_g),
                abs(raw[off + 2] - bg_b),
            )
            >= 8
        ):
            diff_px += 1
    return total_px > 0 and (diff_px / total_px) >= 0.02


def parse_media_grid_frame(
    image_1x: Image.Image,
    list_area: Rect,
    ocr_boxes: list[OCRTextBox],
    *,
    today: date,
    active_bucket: tuple[str, tuple[date, date] | None],
    at_bottom: bool,
) -> tuple[
    list[tuple[bytes, list[dict[str, Any]], tuple[date, date] | None]],
    tuple[str, tuple[date, date] | None],
    bool,
]:
    """
    Parse one frame of the `Media` thumbnail grid into row-level tile lists
    `[(row_signature, tile_items, bucket_range), ...]` for overlap-safe scrolling.
    """
    if _is_history_empty_boxes(ocr_boxes):
        return ([], active_bucket, True)

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    if px is None or w < 160 or h < 120:
        return ([], active_bucket, False)

    # Sample outer left gutter (`x in [6..22]`) for clean window background RGB.
    grs: list[int] = []
    ggs: list[int] = []
    gbs: list[int] = []
    for sy in range(int(list_area.y) + 8, min(h - 4, int(list_area.bottom) - 8), 16):
        for sx in (8, 14, 20):
            if sx < w:
                r, g, b = px[sx, sy]
                grs.append(r)
                ggs.append(g)
                gbs.append(b)
    if not grs:
        return ([], active_bucket, False)
    mid = len(grs) // 2
    bg_rgb = (sorted(grs)[mid], sorted(ggs)[mid], sorted(gbs)[mid])

    headers: list[tuple[float, float, str, tuple[date, date] | None]] = []
    durations: list[tuple[float, float, str]] = []
    for b in ocr_boxes:
        if not (list_area.y <= b.rect.center[1] <= list_area.bottom):
            continue
        txt = " ".join(b.text.strip().split())
        if not txt:
            continue
        if _VIDEO_DURATION_RE.match(txt):
            durations.append((b.rect.center[0], b.rect.center[1], txt))
            continue
        if b.rect.x <= list_area.x + 64.0:
            br = resolve_media_bucket_range(txt, today=today)
            if br is not None:
                headers.append((b.rect.y, b.rect.bottom, txt, br))
    headers.sort(key=lambda item: item[0])

    grid_x0 = 33.5
    usable_w = max(240.0, float(w) - 67.0)
    n_cols = max(4, int(round((usable_w + 3.0) / 125.0)))
    gap = 3.0
    tile_s = (usable_w - gap * (n_cols - 1)) / float(n_cols)

    # Scan vertical scanlines across column 0 to locate horizontal tile bands (`height ~ tile_s`).
    col0_x0 = max(0, int(grid_x0 + 8))
    col0_x1 = min(w, int(grid_x0 + tile_s - 8))
    y_min = max(0, int(list_area.y) + 2)
    y_max = min(h, int(list_area.bottom) - 2)

    active_ys: list[bool] = []
    bg_r, bg_g, bg_b = bg_rgb
    for y in range(y_min, y_max):
        if any((hy0 - 4.0) <= y <= (hy1 + 6.0) for hy0, hy1, _, _ in headers):
            active_ys.append(False)
            continue
        hits = 0
        checked = 0
        for x in range(col0_x0, col0_x1, 4):
            checked += 1
            r, g, b = px[x, y]
            if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 8:
                hits += 1
        active_ys.append(checked > 0 and (hits / checked) >= 0.08)

    row_bands: list[tuple[float, float]] = []
    i = 0
    ny = len(active_ys)
    while i < ny:
        if not active_ys[i]:
            i += 1
            continue
        s_i = i
        e_i = i
        j = i + 1
        while j < ny:
            if active_ys[j]:
                e_i = j
                j += 1
            elif any(active_ys[k] for k in range(j + 1, min(ny, j + 3))):
                j += 1
            else:
                break
        band_h = float(e_i - s_i + 1)
        n_stacked = max(1, int(round((band_h + gap) / (tile_s + gap))))
        if band_h >= tile_s * 0.45:
            for st_i in range(n_stacked):
                ry0 = float(y_min + s_i) + st_i * (tile_s + gap)
                ry1 = min(float(y_min + e_i + 1), ry0 + tile_s)
                if ry1 - ry0 >= tile_s * 0.85 or (at_bottom and ry1 - ry0 >= tile_s * 0.45):
                    # Skip top-clipped partial row after scrolling.
                    if ry0 <= list_area.y + 4.0 and (ry1 - ry0) < tile_s * 0.88:
                        continue
                    row_bands.append((ry0, ry1))
        i = e_i + 1

    cur_b_lbl, cur_b_rng = active_bucket
    parsed_rows: list[tuple[bytes, list[dict[str, Any]], tuple[date, date] | None]] = []
    for ry0, ry1 in row_bands:
        for hy0, _, h_lbl, h_rng in headers:
            if hy0 <= ry0:
                cur_b_lbl, cur_b_rng = h_lbl, h_rng
        row_items: list[dict[str, Any]] = []
        for c_i in range(n_cols):
            tx0 = grid_x0 + c_i * (tile_s + gap)
            t_rect = Rect(tx0, ry0, tile_s, ry1 - ry0)
            if not _tile_is_occupied(rgb, t_rect, bg_rgb):
                break
            dur = next(
                (
                    d_txt
                    for dcx, dcy, d_txt in durations
                    if t_rect.x <= dcx <= t_rect.right and t_rect.y <= dcy <= t_rect.bottom + 4.0
                ),
                None,
            )
            mkind = "video" if dur is not None else "image"
            item: dict[str, Any] = {
                "category": "media",
                "time_bucket": cur_b_lbl,
                "bucket_date_range": (
                    [cur_b_rng[0].isoformat(), cur_b_rng[1].isoformat()]
                    if cur_b_rng is not None
                    else None
                ),
                "media_kind": mkind,
                "text": (
                    f"[Video {dur}] ({cur_b_lbl})"
                    if dur
                    else f"[Image] ({cur_b_lbl})"
                ),
            }
            if dur is not None:
                item["duration"] = dur
            row_items.append(item)
        if row_items:
            row_sig = compute_region_signature(
                rgb,
                Rect(grid_x0, ry0, usable_w, ry1 - ry0),
                grid_size=(32, 8),
            )
            parsed_rows.append((row_sig, row_items, cur_b_rng))

    # Carry forward the bucket of the last parsed row (never an uncommitted bottom header
    # whose rows have not scrolled into view yet).
    if not parsed_rows and headers:
        cur_b_lbl, cur_b_rng = headers[0][2], headers[0][3]
    return (parsed_rows, (cur_b_lbl, cur_b_rng), False)


def _collect_media_items_newest_first(
    *,
    pid: int,
    pwid: int,
    initial_snap: WindowSnapshot,
    layout: PerChatHistoryLayout,
    chat_label: str,
    date_from: date | None,
    date_to: date | None,
    today: date,
    needed_count: int,
    capture_live_fn: Callable[[], WindowSnapshot | None] | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    snap = initial_snap
    cur_layout = layout
    up_sign: int | None = _wx_ax._CACHED_UPWARD_SCROLL_SIGN

    acc_rows: list[tuple[bytes, list[dict[str, Any]], tuple[date, date] | None]] = []
    active_bucket: tuple[str, tuple[date, date] | None] = ("Recent", None)
    last_sig: bytes | None = None
    moved_any = False
    unchanged = 0
    scrolls = 0
    hit_end = False

    def _filtered_items() -> tuple[list[dict[str, Any]], bool]:
        out: list[dict[str, Any]] = []
        for _, r_items, b_rng in acc_rows:
            if date_to is not None and b_rng is not None and b_rng[0] > date_to:
                continue
            if date_from is not None and b_rng is not None and b_rng[1] < date_from:
                return (out, True)
            for it in r_items:
                enriched = {"chat_name": chat_label, **it}
                out.append(enriched)
        return (out, False)

    kept: list[dict[str, Any]] = []
    eff_collect_cap = _compute_history_max_scrolls(needed_count)
    ff_scrolls = 0
    collect_scrolls = 0
    while True:
        check_cancelled()
        la = cur_layout.list_area
        cur_sig = compute_region_signature(
            snap.image_1x, la, grid_size=(72, 72), insets=(8, 6, 18, 6)
        )
        same_frame = signatures_match(cur_sig, last_sig)
        if same_frame:
            unchanged += 1
        else:
            unchanged = 0
            if last_sig is not None:
                moved_any = True

        at_bottom = same_frame and (not moved_any or unchanged >= 2)
        if last_sig is None or not same_frame or at_bottom:
            boxes = _wx_vis.ocr_region(snap, la)
            f_rows, active_bucket, is_emp = parse_media_grid_frame(
                snap.image_1x,
                la,
                boxes,
                today=today,
                active_bucket=active_bucket,
                at_bottom=at_bottom,
            )
            if is_emp and not acc_rows:
                return ([], True)
            if f_rows:
                max_ov = min(len(acc_rows), len(f_rows))
                best_ov = 0
                for ov in range(max_ov, 0, -1):
                    if all(
                        signatures_match(acc_rows[-ov + k][0], f_rows[k][0])
                        for k in range(ov)
                    ):
                        best_ov = ov
                        break
                for k in range(best_ov):
                    if len(f_rows[k][1]) > len(acc_rows[-best_ov + k][1]):
                        acc_rows[-best_ov + k] = f_rows[k]
                acc_rows.extend(f_rows[best_ov:])
            kept, stop_early = _filtered_items()
            if stop_early:
                hit_end = True
                break

        if len(kept) >= needed_count:
            break
        if same_frame and (not moved_any or unchanged >= 2):
            hit_end = True
            break
        in_fastforward = date_to is not None and not kept
        if in_fastforward:
            if ff_scrolls >= max(0, int(MAX_FASTFORWARD_SCROLLS)):
                break
        elif collect_scrolls >= eff_collect_cap:
            break

        last_sig = cur_sig
        if up_sign is None:
            up_sign = _get_calibrated_upward_sign(pid, pwid, snap, la)
        down_sign = -up_sign
        step_units = _wx_ax.compute_scroll_lines(
            max(130.0, la.height * 0.56), min_lines=3, max_lines=48
        )
        scroll_pt = snap.to_screen_point(la.center[0], la.center[1])
        with target_window_context(pid, pwid):
            _wx_ax.post_scroll(scroll_pt, down_sign * step_units)
        time.sleep(0.18)
        if in_fastforward:
            ff_scrolls += 1
        else:
            collect_scrolls += 1
        scrolls = ff_scrolls + collect_scrolls
        report_progress(
            float(min(len(kept), needed_count)),
            float(needed_count),
            f"Scanning {chat_label!r} media thumbnails ({len(kept)}/{needed_count} items, {scrolls} screens)...",
        )
        if capture_live_fn is not None:
            next_s = capture_live_fn()
            if next_s is None:
                break
            snap = next_s
        else:
            live = next(
                (w for w in _wx_vis.list_wechat_windows(pid) if int(w["window_id"]) == pwid),
                None,
            )
            if live is None:
                break
            snap = _wx_vis.capture_window(live)
        if snap.image_1x.size != cur_layout.window_size:
            cur_layout = detect_per_chat_history_layout(snap.image_1x)

    return (kept, hit_end)


def _try_zero_switch_global_keyword_fast_path(
    *,
    pid: int,
    main_wid: int,
    main_bounds: Rect,
    main_title: str,
    target_chat: str,
    cleaned_query: str,
    date_from: date | None,
    date_to: date | None,
    today: date,
    limit: int,
    offset: int,
    fallback_error_sink: list[SearchChatHistoryError] | None = None,
) -> dict[str, Any] | None:
    """
    Zero-chat-switch, unread-safe fast path via standalone `SearchMsgWindow` when
    `category == "all"` and `query` is non-empty. Returns `None` only when a fallback
    to per-chat `UniqueChatSearchMsgWindow` is required (e.g. left-pane cap not exhausted).
    """
    pre_wins = _wx_vis.list_wechat_windows(pid)
    pre_wids = {int(w["window_id"]) for w in pre_wins}
    main_was_front = bool(pre_wins and int(pre_wins[0]["window_id"]) == main_wid)
    pre_main_z = next(
        (i for i, w in enumerate(pre_wins) if int(w["window_id"]) == main_wid),
        len(pre_wins),
    )
    pre_search_state: dict[int, tuple[int, bytes]] = {}
    for z_i, w in enumerate(pre_wins):
        wid = int(w["window_id"])
        wt = str(w.get("title") or "").strip()
        if (
            wid != main_wid
            and not is_per_chat_search_window_title(wt)
            and _wx_vis.is_search_msg_window_title(wt)
        ):
            try:
                ws = _wx_vis.capture_window(w)
                sig = compute_region_signature(
                    ws.image_1x,
                    Rect(0.0, 0.0, float(ws.image_1x.width), float(ws.image_1x.height)),
                    grid_size=(48, 48),
                )
            except Exception as exc:  # noqa: BLE001
                if find_wechat_operation_error(exc) is not None:
                    raise
                sig = b""
            pre_search_state[wid] = (z_i, sig)

    search_wid: int | None = None
    owned = False
    triggered = False
    need_verify_zero_hits = False

    try:
        swin: dict[str, Any] | None = None
        ssnap: WindowSnapshot | None = None
        with require_foreground_session(
            pid,
            reason="search_chat_history_fast_path",
            extra={
                "chat_name": target_chat,
                "query": cleaned_query,
                "window_id": main_wid,
            },
        ):
            ensure_main_window_frontmost(pid, main_wid, main_bounds, main_title)
            _wx_ax.focus_and_type_search(cleaned_query)
            live_m = _wx_vis.find_main_wechat_window(pid)
            triggered = _locate_and_click_chat_history_in_popup(
                pid, live_m["bounds"], preferred_chat_name=target_chat
            )
            if not triggered:
                _wx_ax.dismiss_search_popup_if_open()
                need_verify_zero_hits = True
            else:
                try:
                    swin, ssnap, owned = _wait_for_search_msg_window(
                        pid=pid,
                        main_wid=main_wid,
                        pre_wids=pre_wids,
                        pre_search_state=pre_search_state,
                        pre_main_z=pre_main_z,
                    )
                except SearchChatMessagesError:
                    return None

        if triggered and swin is not None and ssnap is not None:
            search_wid = int(swin["window_id"])
            slay = detect_search_msg_window_layout(ssnap.image_1x)
            clicker = _LeftPaneSingleClicker()
            max_left = (
                20
                if target_chat.casefold() in BUILTIN_NO_DRAWER_CHAT_NAMES
                else MAX_SEARCH_LEFT_SCROLLS
            )
            matched_row = None
            scrolled_left = False
            steps_taken = 0
            cur_page = 0
            hit_left_bottom = False
            seen_fuzzy: tuple[int, Any, tuple[Any, ...], float] | None = None

            with target_window_context(pid, search_wid):
                for page_i in range(max_left + 1):
                    check_cancelled()
                    cur_page = page_i
                    lboxes = _wx_vis.ocr_region(ssnap, slay.left_list)
                    lrows = parse_search_msg_left_rows(
                        ssnap.image_1x, slay.left_list, lboxes
                    )
                    matched_row = next(
                        (
                            r
                            for r in lrows
                            if is_matching_search_chat_name(
                                r.chat_name,
                                target_chat,
                                allow_elided_prefix=False,
                                row_edges=r.emoji_edges,
                            )
                        ),
                        None,
                    )
                    if matched_row is not None:
                        break
                    fuzzy = [
                        r
                        for r in lrows
                        if is_matching_search_chat_name(
                            r.chat_name,
                            target_chat,
                            allow_elided_prefix=True,
                            row_edges=r.emoji_edges,
                        )
                    ]
                    if len(fuzzy) >= 2:
                        raise SearchChatHistoryError(
                            "ambiguous_chat_match",
                            f"Multiple chats match {target_chat!r} in search list.",
                            {"chat_name": target_chat},
                        )
                    if len(fuzzy) == 1:
                        c = fuzzy[0]
                        csig = (
                            _wx_ax._normalize_chat_title(c.chat_name) or c.chat_name,
                            c.match_count,
                            c.time,
                            c.preview,
                        )
                        if seen_fuzzy is None:
                            seen_fuzzy = (page_i, c, csig, c.title_rect.y)
                        else:
                            p_pg, p_row, p_sig, p_y = seen_fuzzy
                            bottom_revealed_meta = (
                                p_y >= slay.left_list.bottom - 48.0
                                and (p_sig[1] is None or p_sig[1] == csig[1])
                                and (p_sig[2] is None or p_sig[2] == csig[2])
                                and (p_sig[3] is None or p_sig[3] == csig[3])
                            )
                            same_shift = (
                                page_i == p_pg + 1
                                and c.title_rect.y < p_y - 8.0
                                and (p_sig[1:] == csig[1:] or bottom_revealed_meta)
                                and (
                                    p_sig[0] == csig[0]
                                    or _wx_ax.is_same_chat_name(
                                        csig[0],
                                        p_sig[0],
                                        current_edges=c.emoji_edges,
                                    )
                                    or _wx_ax.is_same_chat_name(
                                        p_sig[0],
                                        csig[0],
                                        current_edges=p_row.emoji_edges,
                                    )
                                )
                            )
                            if not same_shift:
                                raise SearchChatHistoryError(
                                    "ambiguous_chat_match",
                                    f"Multiple chats match {target_chat!r} in search list.",
                                    {"chat_name": target_chat},
                                )
                            seen_fuzzy = (page_i, c, csig, c.title_rect.y)

                    if page_i >= max_left:
                        break
                    ssnap, slay, moved = _scroll_left_pane(
                        pid,
                        search_wid,
                        ssnap,
                        slay,
                        direction="down",
                        allow_polarity_probe=(not scrolled_left),
                    )
                    if not moved:
                        hit_left_bottom = True
                        break
                    scrolled_left = True
                    steps_taken += 1

                if matched_row is None and seen_fuzzy is not None:
                    f_pg, f_row, _, _ = seen_fuzzy
                    if not scrolled_left or f_pg == cur_page:
                        matched_row = f_row
                    else:
                        for _ in range(steps_taken + 3):
                            ssnap, slay, mv_up = _scroll_left_pane(
                                pid,
                                search_wid,
                                ssnap,
                                slay,
                                direction="up",
                                allow_polarity_probe=False,
                            )
                            lrows = parse_search_msg_left_rows(
                                ssnap.image_1x,
                                slay.left_list,
                                _wx_vis.ocr_region(ssnap, slay.left_list),
                            )
                            f_now = [
                                r
                                for r in lrows
                                if is_matching_search_chat_name(
                                    r.chat_name,
                                    target_chat,
                                    allow_elided_prefix=True,
                                    row_edges=r.emoji_edges,
                                )
                            ]
                            if len(f_now) == 1:
                                matched_row = f_now[0]
                                break
                            if not mv_up:
                                break

                if matched_row is None:
                    if not hit_left_bottom:
                        return None
                    need_verify_zero_hits = True
                else:
                    row_norm = (
                        _wx_ax._normalize_chat_title(matched_row.chat_name)
                        or matched_row.chat_name
                    )
                    resolved_name = (
                        target_chat
                        if (
                            _wx_ax.split_elided_chat_prefix(row_norm)[1]
                            and not _wx_ax.split_elided_chat_prefix(target_chat)[1]
                        )
                        else (
                            canonicalize_chat_title(
                                row_norm,
                                requested_name=target_chat,
                                edges=matched_row.emoji_edges,
                            )
                            or row_norm
                        )
                    )
                    ssnap, slay = _select_left_row_and_wait_detail(
                        pid,
                        search_wid,
                        ssnap,
                        slay,
                        matched_row,
                        clicker,
                        allow_skip_if_selected=(not scrolled_left),
                    )
                    needed = offset + limit + 1
                    items_all, exhausted, truncated, oldest_dt = (
                        _collect_all_messages_newest_first(
                            pid=pid,
                            win_id=search_wid,
                            initial_snap=ssnap,
                            detail_area_fn=lambda sn: detect_search_msg_window_layout(
                                sn.image_1x
                            ).right_list,
                            chat_label=resolved_name,
                            date_from=date_from,
                            date_to=date_to,
                            today=today,
                            needed_count=needed,
                        )
                    )
                    page = items_all[offset : offset + limit]
                    has_more = len(items_all) > offset + limit
                    payload: dict[str, Any] = {
                        "ok": True,
                        "chat_name": resolved_name,
                        "category": "all",
                        "query": cleaned_query,
                        "date_from": date_from.isoformat() if date_from else None,
                        "date_to": date_to.isoformat() if date_to else None,
                        "order": "newest_first",
                        "items": page,
                        "returned_count": len(page),
                        "offset": offset,
                        "limit": limit,
                        "has_more": has_more,
                        "next_offset": (offset + len(page)) if has_more else None,
                    }
                    if truncated:
                        payload["scan_truncated"] = True
                        if oldest_dt is not None:
                            payload["oldest_scanned_date"] = oldest_dt
                    return payload
    except WeChatOperationError as op_exc:
        if op_exc.error_code not in (
            "search_interrupted",
            "search_window_unavailable",
        ):
            raise
        need_verify_zero_hits = False
        if fallback_error_sink is not None:
            fallback_error_sink.append(
                SearchChatHistoryError(
                    op_exc.error_code, str(op_exc), op_exc.to_error_fields()
                )
            )
        logger.warning(
            "Global search fast path hit %s (%s); falling back to background per-chat Search Chat History window",
            op_exc.error_code,
            op_exc,
        )
        return None
    except SearchChatMessagesError as scm_exc:
        if scm_exc.error_code not in (
            "search_interrupted",
            "search_window_unavailable",
            "search_timeout",
        ):
            raise SearchChatHistoryError(
                scm_exc.error_code, scm_exc.message, scm_exc.extra
            ) from scm_exc
        need_verify_zero_hits = False
        if fallback_error_sink is not None:
            fallback_error_sink.append(
                SearchChatHistoryError(
                    scm_exc.error_code, scm_exc.message, scm_exc.extra
                )
            )
        logger.warning(
            "Global search fast path hit %s (%s); falling back to background per-chat Search Chat History window",
            scm_exc.error_code,
            scm_exc.message,
        )
        return None
    except RuntimeError as rt_exc:
        if find_wechat_operation_error(rt_exc) is not None:
            raise
        rt_struct = find_structured_runtime_error(rt_exc)
        if rt_struct is not None and fallback_error_sink is not None:
            fallback_error_sink.append(
                SearchChatHistoryError(
                    rt_struct.error_code,
                    rt_struct.message,
                    rt_struct.to_error_fields(),
                )
            )
        need_verify_zero_hits = False
        logger.warning(
            "Global search fast path hit popup capture RuntimeError (%s); falling back to background per-chat Search Chat History window",
            rt_exc,
        )
        return None
    finally:
        with uninterruptible_cleanup():
            try:
                _wx_ax.dismiss_search_popup_if_open()
            except Exception:  # noqa: BLE001
                pass
            if search_wid is not None and owned and search_wid != main_wid:
                try:
                    close_owned_search_msg_window(pid, search_wid, main_wid)
                except Exception:  # noqa: BLE001
                    pass
            if owned or main_was_front or need_verify_zero_hits:
                try:
                    ensure_main_window_frontmost(pid, main_wid, main_bounds, main_title)
                except Exception:  # noqa: BLE001
                    pass
            _wx_ax.invalidate_main_window_cache()

    if need_verify_zero_hits:
        try:
            resolved_c, cands = verify_chat_exists_zero_click(target_chat)
        except WeChatOperationError as v_op_exc:
            if v_op_exc.error_code not in (
                "search_interrupted",
                "search_window_unavailable",
            ):
                raise
            if fallback_error_sink is not None:
                fallback_error_sink.append(
                    SearchChatHistoryError(
                        v_op_exc.error_code,
                        str(v_op_exc),
                        v_op_exc.to_error_fields(),
                    )
                )
            logger.warning(
                "Zero-hit global verification hit %s (%s); falling back to background per-chat Search Chat History window",
                v_op_exc.error_code,
                v_op_exc,
            )
            return None
        except SearchChatMessagesError as s_exc:
            if s_exc.error_code in (
                "search_interrupted",
                "search_window_unavailable",
                "search_timeout",
            ):
                if fallback_error_sink is not None:
                    fallback_error_sink.append(
                        SearchChatHistoryError(
                            s_exc.error_code, s_exc.message, s_exc.extra
                        )
                    )
                logger.warning(
                    "Zero-hit global verification hit %s (%s); falling back to background per-chat Search Chat History window",
                    s_exc.error_code,
                    s_exc.message,
                )
                return None
            raise SearchChatHistoryError(
                s_exc.error_code, s_exc.message, s_exc.extra
            ) from s_exc
        except RuntimeError as v_rt_exc:
            if find_wechat_operation_error(v_rt_exc) is not None:
                raise
            vrt_struct = find_structured_runtime_error(v_rt_exc)
            if vrt_struct is not None and fallback_error_sink is not None:
                fallback_error_sink.append(
                    SearchChatHistoryError(
                        vrt_struct.error_code,
                        vrt_struct.message,
                        vrt_struct.to_error_fields(),
                    )
                )
            logger.warning(
                "Zero-hit global verification hit RuntimeError (%s); falling back to background per-chat Search Chat History window",
                v_rt_exc,
            )
            return None
        if resolved_c is None:
            raise SearchChatHistoryError(
                "chat_not_found",
                f"No exact chat match for {target_chat!r}. Select an exact display name from `candidates` and retry.",
                {"chat_name": target_chat, "candidates": cands},
            )
        return {
            "ok": True,
            "chat_name": resolved_c,
            "category": "all",
            "query": cleaned_query,
            "date_from": date_from.isoformat() if date_from else None,
            "date_to": date_to.isoformat() if date_to else None,
            "order": "newest_first",
            "items": [],
            "returned_count": 0,
            "offset": offset,
            "limit": limit,
            "has_more": False,
            "next_offset": None,
        }
    return None


def _probe_per_chat_history_window(
    pid: int,
    main_wid: int,
    pre_wids: set[int],
    hdr_title: str | None,
    resolved_chat: str,
    *,
    pre_ax_wids: set[int] | None = None,
) -> tuple[dict[str, Any], bool] | None:
    """Locate a newly opened or matching `UniqueChatSearchMsgWindow` for `resolved_chat`."""
    known_pre = pre_wids | (pre_ax_wids or set())
    eff_hdr = (
        None
        if (
            hdr_title
            and _wx_ax.split_elided_chat_title(hdr_title)[1]
            and not _wx_ax.split_elided_chat_title(resolved_chat)[1]
        )
        else hdr_title
    )
    match_targets = tuple(
        t for t in dict.fromkeys((eff_hdr, resolved_chat)) if t
    )
    for w in _wx_vis.list_wechat_windows(pid):
        wid = int(w["window_id"])
        if wid == main_wid:
            continue
        wt = str(w.get("title") or "")
        if wid not in known_pre and (
            is_per_chat_search_window_title(wt)
            or (w["bounds"].width >= 420.0 and w["bounds"].height >= 420.0)
        ):
            return (w, True)
        parsed = parse_per_chat_search_window_title(wt)
        if parsed is not None and any(
            _wx_ax.is_same_chat_name(
                parsed[0],
                tc,
                allow_cjk_drift=True,
                allow_current_elided=False,
            )
            for tc in match_targets
        ):
            return (w, wid not in known_pre)

    if _should_use_ax_window_fallback(pid):
        ax_hit = _probe_per_chat_window_via_ax(
            pid,
            main_wid,
            target_chats=match_targets,
            pre_ax_wids=pre_ax_wids,
        )
        if ax_hit is not None:
            win_d, _, _ = ax_hit
            owned = int(win_d["window_id"]) not in known_pre
            return (win_d, owned)
    return None


def _session_supports_per_chat_history_window(
    msnap: WindowSnapshot,
    chat_header: Rect | None,
    resolved_chat: str,
) -> bool:
    """Return True if the open chat header exposes `[💬...]` history or a `Chat Info` drawer."""
    if chat_header is None:
        return False
    if _wx_ax.detect_chat_header_history_button(msnap.image_1x, chat_header) is not None:
        return True
    if resolved_chat.casefold() in BUILTIN_NO_DRAWER_CHAT_NAMES:
        return False
    if _wx_ax.detect_chat_header_more_button(msnap.image_1x, chat_header) is not None:
        return True
    _, hdr_cnt = _wx_ax.extract_chat_title_and_count_from_header(msnap, chat_header)
    return hdr_cnt is not None


def _open_per_chat_history_window_from_open_chat(
    pid: int,
    main_wid: int,
    resolved_chat: str,
    *,
    main_bounds: Rect | None = None,
    session_stack: ExitStack | None = None,
    session_state: _PerChatSessionState | None = None,
) -> tuple[dict[str, Any], WindowSnapshot, bool, str]:
    """
    Open `<chat>`'s standalone `Search Chat History` (`UniqueChatSearchMsgWindow`) directly
    via WeChat 4.x's top-right `[💬...]` chat-header button (supporting built-in sessions
    such as `File Transfer` with zero drawer round-trip), falling back to `<chat>`'s
    `Chat Info` (`...`) drawer -> `'Search Chat History'` when the header icon is absent,
    and normalizing Stage Manager side-strip thumbnails or off-screen frames before capture.
    """
    state = session_state if session_state is not None else _PerChatSessionState()

    def _prepare_opened_window(
        win_dict: dict[str, Any],
        owned: bool,
        fallback_title: str,
    ) -> tuple[dict[str, Any], WindowSnapshot, bool, str]:
        cand_wid = int(win_dict["window_id"])
        state.pwid = cand_wid
        state.owned_by_us = owned
        try:
            norm = _wx_ax.ensure_window_capturable(
                pid,
                win_dict,
                anchor_bounds=main_bounds,
                session_stack=session_stack,
                recovery_state=state.recovery,
                reason="expand_per_chat_history_window",
            )
            live_w = norm.window
            snap_w = norm.snapshot
            parsed_t = parse_per_chat_search_window_title(
                str(live_w.get("title") or win_dict.get("title") or "")
            )
            canon_name = (
                parsed_t[0]
                if parsed_t is not None
                else canonicalize_chat_title(fallback_title, requested_name=resolved_chat)
            )
            if not owned:
                lay_w = detect_per_chat_history_layout(snap_w.image_1x)
                snap_w = _reset_reused_per_chat_window(
                    pid,
                    cand_wid,
                    snap_w,
                    lay_w,
                    capture_live_fn=lambda: (
                        res[1]
                        if (
                            res := _capture_live_per_chat_window(
                                pid,
                                cand_wid,
                                live_w,
                                main_bounds=main_bounds,
                                session_stack=session_stack,
                                recovery_state=state.recovery,
                            )
                        )
                        is not None
                        else None
                    ),
                    session_state=state,
                )
            return (live_w, snap_w, owned, canon_name or resolved_chat)
        except BaseException as exc:
            is_passthrough = isinstance(exc, SearchChatHistoryError) or (
                isinstance(exc, Exception)
                and find_wechat_operation_error(exc) is not None
            )
            if isinstance(exc, Exception) and not is_passthrough:
                _log_history_window_diagnostics(
                    pid,
                    main_wid,
                    main_bounds,
                    (fallback_title, resolved_chat),
                    f"expand_failed:{state.recovery.stage_reached}",
                )
            if owned:
                with uninterruptible_cleanup():
                    try:
                        _close_per_chat_history_window(pid, cand_wid, main_wid)
                        state.closed = True
                    except Exception:  # noqa: BLE001
                        pass
            if is_passthrough:
                raise
            if isinstance(exc, Exception):
                raise SearchChatHistoryError(
                    "history_window_unavailable",
                    (
                        "WeChat 'Search Chat History' window opened in a collapsed or "
                        f"off-screen state and could not be captured: {exc}"
                    ),
                    {"chat_name": resolved_chat},
                ) from exc
            raise

    existing = _find_existing_per_chat_window(pid, main_wid, resolved_chat)
    if existing is not None:
        ewin, etitle = existing
        return _prepare_opened_window(ewin, False, etitle)

    _wx_ax.invalidate_main_window_cache()
    _, msnap, mlay = _wx_ax.get_or_capture_main_window(post_activate_sleep=0.08)
    if main_bounds is None:
        main_bounds = msnap.bounds
    if mlay.chat_header is None:
        eff_hdr = _wx_ax._effective_chat_header_rect(mlay)
        eff_title = (
            _wx_ax.extract_chat_title_from_header(msnap, eff_hdr)
            if eff_hdr is not None
            else None
        )
        if eff_title:
            raise SearchChatHistoryError(
                "history_window_unsupported",
                f"Session {eff_title!r} has neither a header Search Chat History button nor a message canvas.",
                {"chat_name": resolved_chat or eff_title},
            )
        raise SearchChatHistoryError(
            "no_active_chat",
            "No chat pane is open in WeChat.",
        )

    hdr_title, hdr_cnt = _wx_ax.extract_chat_title_and_count_from_header(
        msnap, mlay.chat_header
    )
    found_p: tuple[dict[str, Any], bool] | None = None

    # Primary path: direct `[💬...]` chat-header button (works on contacts, groups, and File Transfer).
    hist_btn = _wx_ax.detect_chat_header_history_button(
        msnap.image_1x, mlay.chat_header
    )
    if hist_btn is not None:
        hist_pt = msnap.to_screen_point(hist_btn[0], hist_btn[1])
        pre_wids_direct = {int(w["window_id"]) for w in _wx_vis.list_wechat_windows(pid)}
        pre_ax_direct = _snapshot_live_ax_window_ids(pid)
        pre_all_direct = {int(x["window_id"]) for x in _list_all_pid_cgwindows(pid)}
        state.clicked_open_trigger = True
        with target_window_context(pid, main_wid), passive_click_context():
            _wx_ax.click_screen_point(hist_pt[0], hist_pt[1])
        found_p = _wx_ax.poll_until(
            lambda: _probe_per_chat_history_window(
                pid,
                main_wid,
                pre_wids_direct,
                hdr_title,
                resolved_chat,
                pre_ax_wids=pre_ax_direct,
            ),
            timeout=0.95,
            interval=0.08,
            sleep_first=True,
        )
        if found_p is None:
            found_p = _probe_per_chat_history_window(
                pid,
                main_wid,
                pre_wids_direct,
                hdr_title,
                resolved_chat,
                pre_ax_wids=pre_ax_direct,
            )
        if (
            found_p is None
            and _wx_ax.is_live_wechat_pid(pid)
            and not is_in_foreground_lease()
        ):
            new_overlays = [
                lp
                for lp in _list_all_pid_cgwindows(
                    pid, min_width=28.0, min_height=24.0
                )
                if int(lp["window_id"]) not in pre_all_direct
                and int(lp["layer"]) >= 1
            ]
            if not new_overlays:
                retry_pt: tuple[float, float] | None = hist_pt
                live_m_now = _wx_vis.find_wechat_window_by_id(pid, main_wid)
                if live_m_now is not None and (
                    abs(live_m_now["bounds"].x - msnap.bounds.x) > 1.5
                    or abs(live_m_now["bounds"].y - msnap.bounds.y) > 1.5
                    or abs(live_m_now["bounds"].width - msnap.bounds.width) > 1.5
                    or abs(live_m_now["bounds"].height - msnap.bounds.height) > 1.5
                ):
                    try:
                        _wx_ax.invalidate_main_window_cache()
                        _, msnap_r, mlay_r = _wx_ax.get_or_capture_main_window()
                        hb_r = (
                            _wx_ax.detect_chat_header_history_button(
                                msnap_r.image_1x, mlay_r.chat_header
                            )
                            if mlay_r.chat_header is not None
                            else None
                        )
                        retry_pt = (
                            msnap_r.to_screen_point(hb_r[0], hb_r[1])
                            if hb_r is not None
                            else None
                        )
                    except Exception:  # noqa: BLE001
                        retry_pt = None
                if retry_pt is not None and not _wx_ax._has_wechat_layer_overlay_at(
                    pid, retry_pt[0], retry_pt[1]
                ):
                    invalidate_slps_focus(pid, main_wid)
                    with target_window_context(pid, main_wid):
                        _wx_ax.click_screen_point(retry_pt[0], retry_pt[1])
                    found_p = _wx_ax.poll_until(
                        lambda: _probe_per_chat_history_window(
                            pid,
                            main_wid,
                            pre_wids_direct,
                            hdr_title,
                            resolved_chat,
                            pre_ax_wids=pre_ax_direct,
                        ),
                        timeout=1.10,
                        interval=0.08,
                        sleep_first=True,
                    )
        if found_p is None:
            # Dismiss any stray dropdown menu if the header click missed the bubble icon.
            with uninterruptible_cleanup():
                for lp in _list_all_pid_cgwindows(pid, min_width=28.0, min_height=24.0):
                    if int(lp["window_id"]) not in pre_all_direct and int(lp["layer"]) >= 1:
                        with target_window_context(pid, int(lp["window_id"])):
                            _wx_ax.press_escape()
                        time.sleep(0.08)

    if found_p is None:
        if resolved_chat.casefold() in BUILTIN_NO_DRAWER_CHAT_NAMES:
            raise SearchChatHistoryError(
                "history_window_unsupported",
                (
                    f"Built-in session {resolved_chat!r} has neither a header Search Chat History "
                    "button nor a Chat Info drawer; pass a `query` keyword with `category='all'` instead."
                ),
                {"chat_name": resolved_chat},
            )

        detected_more = _wx_ax.detect_chat_header_more_button(
            msnap.image_1x, mlay.chat_header
        )
        if detected_more is None and hdr_cnt is None:
            raise SearchChatHistoryError(
                "history_window_unsupported",
                f"Session {resolved_chat!r} does not expose a Search Chat History button or Chat Info ('...') drawer.",
                {"chat_name": resolved_chat},
            )

        more_lx, more_ly = (
            detected_more
            if detected_more is not None
            else _wx_ax.locate_chat_header_more_button(msnap.image_1x, mlay.chat_header)
        )
        more_pt = msnap.to_screen_point(more_lx, more_ly)
        pre_pane_x = float(mlay.chat_pane.x)
        pre_pane_right = float(mlay.chat_pane.right)
        base_ov = _snapshot_overlay_ids(pid, min_width=120.0, min_height=80.0)
        pre_wids = {int(w["window_id"]) for w in _wx_vis.list_wechat_windows(pid)}
        pre_ax_drawer = _snapshot_live_ax_window_ids(pid)

        opened_drawer: OpenedDrawer | None = None
        try:
            with target_window_context(pid, main_wid), passive_click_context():
                _wx_ax.click_screen_point(more_pt[0], more_pt[1])
            opened_drawer = _wx_ax.poll_until(
                lambda: _capture_open_drawer(
                    pid,
                    pre_overlay_ids=base_ov,
                    chat_pane_x=pre_pane_x,
                    chat_pane_right=pre_pane_right,
                ),
                timeout=1.8,
                interval=0.15,
                sleep_first=True,
            )
            if opened_drawer is None:
                raise SearchChatHistoryError(
                    "history_window_unavailable",
                    "Clicked Chat Info ('...') button, but the drawer did not appear.",
                    {"chat_name": resolved_chat},
                )

            sch_box: OCRTextBox | None = None
            cur_dr: OpenedDrawer | None = opened_drawer
            for step in range(5):
                if cur_dr is None:
                    break
                ds, dr_rect, dboxes, is_ov = cur_dr
                merged = _wx_ax._cluster_and_merge_lines(
                    dboxes, cy_tolerance=6.5, max_gap=14.0
                )
                for ln in merged:
                    cleaned_lbl = _clean_label_text(
                        re.sub(r"\s*[>＞›»]\s*$", "", ln.text.strip())
                    )
                    if cleaned_lbl in _DRAWER_FORBIDDEN_CLEAR_LABELS:
                        continue
                    if (
                        cleaned_lbl in _DRAWER_SEARCH_HISTORY_LABELS
                        and dr_rect.y + 42.0 <= ln.rect.center[1] <= dr_rect.bottom - 10.0
                    ):
                        sch_box = ln
                        opened_drawer = cur_dr
                        break
                if sch_box is not None or step >= 4:
                    break
                win_info = (
                    {"window_id": ds.window_id, "title": ds.title, "bounds": ds.bounds}
                    if is_ov
                    else _wx_vis.find_main_wechat_window(pid)
                )
                up_sign = _wx_ax.get_upward_scroll_sign(win_info, dr_rect)
                units = _wx_ax.compute_scroll_lines(
                    max(90.0, (dr_rect.height - 52.0) * 0.48), min_lines=2, max_lines=22
                )
                with target_window_context(pid, ds.window_id):
                    _wx_ax.post_scroll(
                        ds.to_screen_point(
                            dr_rect.center[0], dr_rect.y + dr_rect.height * 0.62
                        ),
                        -up_sign * units,
                    )
                time.sleep(0.22)
                cur_dr = _capture_open_drawer(
                    pid,
                    pre_overlay_ids=base_ov,
                    chat_pane_x=pre_pane_x,
                    chat_pane_right=pre_pane_right,
                )

            if sch_box is None or opened_drawer is None:
                raise SearchChatHistoryError(
                    "history_window_unsupported",
                    f"Could not locate 'Search Chat History' entry in Chat Info drawer for {resolved_chat!r}.",
                    {"chat_name": resolved_chat},
                )

            ds_click = opened_drawer[0]
            sx, sy = ds_click.rect_to_screen_center(sch_box.rect)
            state.clicked_open_trigger = True
            with target_window_context(pid, ds_click.window_id), passive_click_context():
                _wx_ax.click_screen_point(sx, sy)

            found_p = _wx_ax.poll_until(
                lambda: _probe_per_chat_history_window(
                    pid,
                    main_wid,
                    pre_wids,
                    hdr_title,
                    resolved_chat,
                    pre_ax_wids=pre_ax_drawer,
                ),
                timeout=2.2,
                interval=0.10,
                sleep_first=True,
            )
            if found_p is None:
                _log_history_window_diagnostics(
                    pid,
                    main_wid,
                    main_bounds,
                    tuple(t for t in (hdr_title, resolved_chat) if t),
                    "open_poll_timeout",
                )
                raise SearchChatHistoryError(
                    "history_window_unavailable",
                    "Timed out waiting for WeChat 'Search Chat History' window to open.",
                    {"chat_name": resolved_chat},
                )
        finally:
            with uninterruptible_cleanup():
                try:
                    excl_ov = (
                        base_ov | {int(found_p[0]["window_id"])}
                        if found_p is not None
                        else base_ov
                    )
                    close_kw: dict[str, Any] = {
                        "known_open_drawer": None,
                        "chat_pane_x": pre_pane_x,
                    }
                    if pre_pane_right < msnap.bounds.width - 1.0:
                        close_kw["chat_pane_right"] = pre_pane_right
                    _close_drawer_and_overlays(
                        pid,
                        excl_ov,
                        more_pt,
                        **close_kw,
                    )
                except Exception:  # noqa: BLE001
                    pass
                _wx_ax.invalidate_main_window_cache()

    pwin, owned_by_us = found_p
    state.pwid = int(pwin["window_id"])
    state.owned_by_us = owned_by_us
    time.sleep(0.10)
    refreshed = next(
        (
            w
            for w in _wx_vis.list_wechat_windows(pid)
            if int(w["window_id"]) == int(pwin["window_id"])
        ),
        pwin,
    )
    if not refreshed.get("title") and pwin.get("title"):
        refreshed = {**refreshed, "title": pwin["title"]}
    return _prepare_opened_window(
        refreshed, owned_by_us, hdr_title or resolved_chat
    )


_CLOCK_ONLY_TIME_RE = re.compile(
    r"^\s*(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)?\s*\d{1,2}[:：]\d{2}(?:\s?[AP]M)?\s*$",
    re.IGNORECASE,
)


def _try_frame0_date_range_shortcut(
    top_entries: Sequence[Any],
    *,
    chat_label: str,
    parsed_from: date,
    eff_to: date,
    today: date,
) -> list[dict[str, Any]] | None:
    """
    When Frame 0 of an unfiltered, top-aligned `UniqueChatSearchMsgWindow` already
    contains all messages in `[parsed_from, eff_to]` followed by an explicit older
    cutoff entry `< parsed_from` (with zero missing/unparsed timestamps above it),
    return those items in `oldest_first` order with zero popups and zero foreground lease.
    """
    if len(top_entries) < 2:
        return None
    cur_ceil: int | None = None
    prev_dt: date | None = None
    in_range_newest_first: list[dict[str, Any]] = []
    older_count = 0
    saw_explicit_older = False

    for e in top_entries:
        raw_t = str(getattr(e, "time", "") or "").strip()
        if not raw_t:
            return None
        dt, had_y = resolve_wechat_date_with_year_flag(
            raw_t, today=today, explicit_year_ceiling=cur_ceil
        )
        if dt is None:
            return None
        if prev_dt is not None and dt > prev_dt:
            return None
        prev_dt = dt
        if had_y:
            cur_ceil = dt.year if cur_ceil is None else min(cur_ceil, dt.year)
        if dt > eff_to:
            continue
        if dt >= parsed_from:
            in_range_newest_first.append(
                {
                    "chat_name": chat_label,
                    "sender": e.sender,
                    "time": raw_t,
                    "date": dt.isoformat(),
                    "text": e.text,
                }
            )
            continue
        older_count += 1
        is_recent_rel = (
            parsed_from >= (today - timedelta(days=6))
            and not bool(_CLOCK_ONLY_TIME_RE.match(raw_t))
        )
        has_month_day = bool(re.search(r"\d{1,2}[./月-]\d{1,2}", raw_t))
        if (
            had_y
            or older_count >= 2
            or is_recent_rel
            or (has_month_day and (today - parsed_from).days <= 180)
        ):
            saw_explicit_older = True

    if not saw_explicit_older:
        return None
    return list(reversed(in_range_newest_first))


def _search_open_main_pane_history_fallback(
    *,
    resolved_chat: str,
    cleaned_query: str | None,
    parsed_from: date | None,
    parsed_to: date | None,
    today: date,
    norm_limit: int,
    norm_offset: int,
    use_date_jump: bool,
    open_exc: SearchChatHistoryError,
) -> dict[str, Any]:
    """
    Read-only main-chat-pane history fallback for drawerless / history-button-less
    built-in notification sessions equipped with a message canvas (such as
    `Weixin Team` / `WeChat Team` / `微信团队`) when `category == "all"`.

    Pages backward through `fetch_messages_page(expand_forwarded=False,
    transcribe_voice=False)` (zero voice-dot or forwarded-popup side effects,
    automatically rewinding the main pane to bottom), forward-fills timestamp
    dividers across page boundaries, and filters by `[parsed_from, parsed_to]`
    and optional `cleaned_query`.
    """
    from . import fetch_messages_by_chat_utils as _fm_utils

    needed = norm_offset + norm_limit + 1
    page_size = 50
    max_pages = max(5, min(20, math.ceil(needed / page_size) + 1))
    chronological_msgs: list[dict[str, Any]] = []
    filled_times: list[str | None] = []
    resolved_dates: list[date | None] = []
    has_more_pages = False
    pages_fetched = 0
    page_offset = 0

    eff_to = min(parsed_to, today) if parsed_to is not None else today
    q_fold = (
        normalize_cjk_script(cleaned_query).casefold() if cleaned_query else None
    )
    is_builtin_session = any(
        _wx_ax._is_same_builtin_chat_alias(resolved_chat, b)
        for b in BUILTIN_NO_DRAWER_CHAT_NAMES
    )

    def _map_sender(msg_d: dict[str, Any]) -> str:
        raw_s = str(msg_d.get("sender") or "")
        if raw_s == "ME":
            return "Me"
        if raw_s == "OTHER":
            return str(msg_d.get("sender_name") or "").strip() or resolved_chat
        return (
            resolved_chat
            if is_builtin_session
            else str(msg_d.get("sender_name") or "").strip()
        )

    for _ in range(max_pages):
        check_cancelled()
        try:
            page = _fm_utils.fetch_messages_page(
                limit=page_size,
                offset=page_offset,
                expand_forwarded=False,
                transcribe_voice=False,
            )
        except Exception as fm_exc:  # noqa: BLE001
            if find_structured_runtime_error(fm_exc) is not None:
                raise
            if pages_fetched == 0:
                raise open_exc from None
            has_more_pages = False
            break

        pages_fetched += 1
        page_msgs = list(page.get("messages") or [])
        has_more_pages = bool(page.get("has_more")) and bool(page_msgs)
        nxt_off = page.get("next_offset")
        page_offset = (
            int(nxt_off)
            if (isinstance(nxt_off, int) and nxt_off > page_offset)
            else (page_offset + len(page_msgs))
        )
        if page_msgs:
            chronological_msgs = [dict(m) for m in page_msgs] + chronological_msgs

        # Forward-fill canvas timestamp dividers chronologically across page seams.
        filled_times = []
        active_t: str | None = None
        for m in chronological_msgs:
            raw_t = m.get("time")
            if isinstance(raw_t, str) and raw_t.strip():
                active_t = raw_t.strip()
            filled_times.append(active_t)

        # Resolve dates newest -> oldest with downward explicit-year ceiling.
        resolved_dates = [None] * len(chronological_msgs)
        year_ceiling: int | None = None
        for idx in range(len(chronological_msgs) - 1, -1, -1):
            dt_val, had_yr = resolve_wechat_date_with_year_flag(
                filled_times[idx],
                today=today,
                explicit_year_ceiling=year_ceiling,
            )
            if dt_val is not None and had_yr:
                year_ceiling = (
                    dt_val.year
                    if year_ceiling is None
                    else min(year_ceiling, dt_val.year)
                )
            resolved_dates[idx] = dt_val

        if not has_more_pages:
            break

        top_missing_time = bool(chronological_msgs) and (filled_times[0] is None)
        oldest_known_dt = next((d for d in resolved_dates if d is not None), None)
        if (
            parsed_from is not None
            and not top_missing_time
            and oldest_known_dt is not None
            and oldest_known_dt < parsed_from
        ):
            break

        if parsed_from is None and not (parsed_to is not None and top_missing_time):
            unbounded_hits = 0
            for m, dt_m in zip(chronological_msgs, resolved_dates):
                if parsed_to is not None and (dt_m is None or dt_m > eff_to):
                    continue
                if q_fold is not None:
                    txt_m = str(m.get("text") or "").strip()
                    snd_m = _map_sender(m)
                    if (
                        q_fold not in normalize_cjk_script(txt_m).casefold()
                        and q_fold not in normalize_cjk_script(snd_m).casefold()
                    ):
                        continue
                unbounded_hits += 1
            if unbounded_hits >= needed:
                break

    chronological_items: list[dict[str, Any]] = []
    for m, t_str, dt_val in zip(chronological_msgs, filled_times, resolved_dates):
        if parsed_from is not None or parsed_to is not None:
            if dt_val is None:
                continue
            if parsed_from is not None and dt_val < parsed_from:
                continue
            if dt_val > eff_to:
                continue

        mapped_sender = _map_sender(m)
        txt = str(m.get("text") or "").strip()
        if q_fold is not None:
            if (
                q_fold not in normalize_cjk_script(txt).casefold()
                and q_fold not in normalize_cjk_script(mapped_sender).casefold()
            ):
                continue
        chronological_items.append(
            {
                "chat_name": resolved_chat,
                "sender": mapped_sender,
                "time": t_str or "",
                "date": dt_val.isoformat() if dt_val is not None else None,
                "text": txt,
            }
        )

    order_out = "oldest_first" if use_date_jump else "newest_first"
    ordered_items = (
        chronological_items
        if use_date_jump
        else list(reversed(chronological_items))
    )
    oldest_known_dt = next((d for d in resolved_dates if d is not None), None)
    hit_page_cap = has_more_pages and pages_fetched >= max_pages
    scan_truncated = bool(
        hit_page_cap
        and (
            (
                parsed_from is not None
                and (oldest_known_dt is None or oldest_known_dt >= parsed_from)
            )
            or (parsed_from is None and len(ordered_items) < needed)
        )
    )
    sliced = ordered_items[norm_offset : norm_offset + norm_limit]
    has_buffered_more = len(ordered_items) > norm_offset + len(sliced)
    can_fetch_deeper = (
        parsed_from is None
        and has_more_pages
        and (norm_offset + len(sliced) < 20 * page_size)
        and (len(sliced) > 0 or scan_truncated)
    )
    has_more_out = has_buffered_more or scan_truncated or can_fetch_deeper
    next_offset_out = (
        (norm_offset + len(sliced))
        if (
            (has_buffered_more or (can_fetch_deeper and not hit_page_cap))
            and len(sliced) > 0
        )
        else None
    )

    payload: dict[str, Any] = {
        "ok": True,
        "chat_name": resolved_chat,
        "category": "all",
        "query": cleaned_query,
        "date_from": parsed_from.isoformat() if parsed_from is not None else None,
        "date_to": parsed_to.isoformat() if parsed_to is not None else None,
        "order": order_out,
        "items": sliced,
        "returned_count": len(sliced),
        "offset": norm_offset,
        "limit": norm_limit,
        "has_more": has_more_out,
        "next_offset": next_offset_out,
        "source": "main_chat_pane",
    }
    if scan_truncated:
        payload["scan_truncated"] = True
        if oldest_known_dt is not None:
            payload["oldest_scanned_date"] = oldest_known_dt.isoformat()
    return payload


def search_chat_history_workflow(
    chat_name: str | None = None,
    category: HistoryCategory = "all",
    query: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    """
    Drive WeChat 4.2's `Search Chat History` category tabs (`files`, `media`, `links`,
    `music`, `mini_programs`, `channels`), `Select send date` calendar picker, and
    keyword combinations in strictly read-only background mode.
    """
    (
        cleaned_chat,
        norm_cat,
        cleaned_query,
        parsed_from,
        parsed_to,
        norm_limit,
        norm_offset,
    ) = validate_search_chat_history_arguments(
        chat_name=chat_name,
        category=category,
        query=query,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )
    today = date.today()

    try:
        pid = _wx_ax.activate_wechat()
        main_win = _wx_vis.find_main_wechat_window(pid)
    except Exception as exc:
        raise SearchChatHistoryError(
            "history_window_unavailable",
            f"WeChat main window is unavailable: {exc}",
        ) from exc

    main_wid = int(main_win["window_id"])
    main_bounds: Rect = main_win["bounds"]
    main_title = str(main_win.get("title") or "Weixin")

    check_cancelled()
    report_progress(
        0.0,
        None,
        f"Opening WeChat chat history search (category={norm_cat!r}, chat={cleaned_chat!r})...",
        force=True,
    )

    # 1. Check if the target chat's per-chat history window is already open (0 chat switch!).
    active_chat_for_reuse = cleaned_chat or _wx_ax.get_current_chat_name()
    if cleaned_chat is None and is_sidebar_aggregator_name(active_chat_for_reuse):
        err_code, err_msg = format_non_chat_folder_error(active_chat_for_reuse or "")
        raise SearchChatHistoryError(
            err_code,
            err_msg,
            {"chat_name": active_chat_for_reuse},
        )
    pre_existing = (
        _find_existing_per_chat_window(pid, main_wid, active_chat_for_reuse)
        if active_chat_for_reuse
        else None
    )

    # 2. Zero-chat-switch global SearchMsgWindow fast path when `category == "all"` and `query` is set.
    fast_path_errors: list[SearchChatHistoryError] = []
    if pre_existing is None and norm_cat == "all" and cleaned_query is not None:
        fast_target = active_chat_for_reuse
        if fast_target is None:
            raise SearchChatHistoryError(
                "no_active_chat",
                "No chat is currently open in WeChat. Pass `chat_name` or call `list_recent_chats` first.",
            )
        if parsed_from is not None and parsed_from > today:
            try:
                res_c, cands = verify_chat_exists_zero_click(fast_target)
            except WeChatOperationError as f_op_exc:
                if f_op_exc.error_code not in (
                    "search_interrupted",
                    "search_window_unavailable",
                ):
                    raise
                fast_path_errors.append(
                    SearchChatHistoryError(
                        f_op_exc.error_code,
                        str(f_op_exc),
                        f_op_exc.to_error_fields(),
                    )
                )
                res_c, cands = None, {}
            except SearchChatMessagesError as s_exc:
                if s_exc.error_code in (
                    "search_interrupted",
                    "search_window_unavailable",
                    "search_timeout",
                ):
                    fast_path_errors.append(
                        SearchChatHistoryError(
                            s_exc.error_code, s_exc.message, s_exc.extra
                        )
                    )
                    res_c, cands = None, {}
                else:
                    raise SearchChatHistoryError(
                        s_exc.error_code, s_exc.message, s_exc.extra
                    ) from s_exc
            except RuntimeError as f_rt_exc:
                if find_wechat_operation_error(f_rt_exc) is not None:
                    raise
                frt_struct = find_structured_runtime_error(f_rt_exc)
                fast_path_errors.append(
                    SearchChatHistoryError(
                        frt_struct.error_code
                        if frt_struct is not None
                        else "search_window_unavailable",
                        frt_struct.message
                        if frt_struct is not None
                        else str(f_rt_exc),
                        frt_struct.to_error_fields()
                        if frt_struct is not None
                        else {},
                    )
                )
                res_c, cands = None, {}
            if not fast_path_errors:
                if res_c is None:
                    raise SearchChatHistoryError(
                        "chat_not_found",
                        f"No exact chat match for {fast_target!r}.",
                        {"chat_name": fast_target, "candidates": cands},
                    )
                return {
                    "ok": True,
                    "chat_name": res_c,
                    "category": "all",
                    "query": cleaned_query,
                    "date_from": parsed_from.isoformat(),
                    "date_to": parsed_to.isoformat() if parsed_to else None,
                    "order": "newest_first",
                    "items": [],
                    "returned_count": 0,
                    "offset": norm_offset,
                    "limit": norm_limit,
                    "has_more": False,
                    "next_offset": None,
                }
        if not fast_path_errors:
            fast_res = _try_zero_switch_global_keyword_fast_path(
                pid=pid,
                main_wid=main_wid,
                main_bounds=main_bounds,
                main_title=main_title,
                target_chat=fast_target,
                cleaned_query=cleaned_query,
                date_from=parsed_from,
                date_to=parsed_to,
                today=today,
                limit=norm_limit,
                offset=norm_offset,
                fallback_error_sink=fast_path_errors,
            )
            if fast_res is not None:
                return fast_res

    # 3. Resolve/open target chat in main window (unless pre_existing matched directly).
    if pre_existing is not None:
        resolved_chat = pre_existing[1]
    elif cleaned_chat is None:
        resolved_chat_opt = _wx_ax.get_current_chat_name()
        if resolved_chat_opt is None:
            raise SearchChatHistoryError(
                "no_active_chat",
                "No chat is currently open in WeChat. Pass `chat_name` or call `list_recent_chats` first.",
            )
        if is_sidebar_aggregator_name(resolved_chat_opt):
            err_code, err_msg = format_non_chat_folder_error(resolved_chat_opt)
            raise SearchChatHistoryError(
                err_code,
                err_msg,
                {"chat_name": resolved_chat_opt},
            )
        resolved_chat = resolved_chat_opt
    else:
        _, nav_snap, _ = _wx_ax.get_or_capture_main_window()
        nav_slots = _detect_nav_rail_icon_slots(nav_snap.image_1x)
        if len(nav_slots) >= 2 and not nav_slots[0][2]:
            with target_window_context(pid, main_wid), passive_click_context():
                _wx_ax.click_screen_point(
                    *nav_snap.to_screen_point(nav_slots[0][0], nav_slots[0][1])
                )
            time.sleep(0.32)
            _wx_ax.invalidate_main_window_cache()

        ok_reuse, reused = _wx_ax.can_reuse_open_chat(cleaned_chat)
        if ok_reuse and reused:
            resolved_chat = reused
        else:
            open_res = _wx_ax.open_chat_for_contact(cleaned_chat)
            if isinstance(open_res, dict) and open_res.get("error"):
                err_code = str(open_res.get("error_code") or "chat_not_found")
                err_msg = (
                    str(open_res.get("error"))
                    if err_code != "chat_not_found"
                    else (
                        f"No exact chat match for {cleaned_chat!r}. "
                        "Select an exact display name from `candidates` and retry."
                    )
                )
                raise SearchChatHistoryError(
                    err_code,
                    err_msg,
                    {
                        "chat_name": cleaned_chat,
                        "candidates": open_res.get(
                            "candidates", {"contacts": [], "group_chats": []}
                        ),
                    },
                )
            resolved_chat = (
                str(open_res["chat_name"])
                if isinstance(open_res, dict) and open_res.get("chat_name")
                else (_wx_ax.get_current_chat_name() or cleaned_chat)
            )

    use_date_jump = (
        norm_cat == "all" and cleaned_query is None and parsed_from is not None
    )
    order: str = "oldest_first" if use_date_jump else "newest_first"

    if parsed_from is not None and parsed_from > today:
        fallback_future_source: str | None = None
        if pre_existing is None:
            _, msnap_chk, mlay_chk = _wx_ax.get_or_capture_main_window(
                post_activate_sleep=0.05
            )
            if not _session_supports_per_chat_history_window(
                msnap_chk, mlay_chk.chat_header, resolved_chat
            ):
                if fast_path_errors:
                    raise fast_path_errors[0]
                if norm_cat != "all" or mlay_chk.message_area is None:
                    raise SearchChatHistoryError(
                        "history_window_unsupported",
                        f"Session {resolved_chat!r} has neither a header Search Chat History button nor a Chat Info drawer.",
                        {"chat_name": resolved_chat},
                    )
                fallback_future_source = "main_chat_pane"
        future_res: dict[str, Any] = {
            "ok": True,
            "chat_name": resolved_chat,
            "category": norm_cat,
            "query": cleaned_query,
            "date_from": parsed_from.isoformat(),
            "date_to": parsed_to.isoformat() if parsed_to else None,
            "order": order,
            "items": [],
            "returned_count": 0,
            "offset": norm_offset,
            "limit": norm_limit,
            "has_more": False,
            "next_offset": None,
        }
        if fallback_future_source is not None:
            future_res["source"] = fallback_future_source
        return future_res

    pwid: int | None = None
    owned_by_us = False
    session_stack = ExitStack()
    session_state = _PerChatSessionState()
    pre_turn_all_wids = {
        *(int(x["window_id"]) for x in _list_all_pid_cgwindows(pid)),
        *(int(w["window_id"]) for w in _wx_vis.list_wechat_windows(pid)),
        *(_snapshot_live_ax_window_ids(pid) or ()),
    }

    try:
        if _wx_ax.is_live_wechat_pid(pid):
            session_stack.enter_context(
                require_foreground_session(
                    pid,
                    reason="guard_per_chat_history_self_activation",
                    activate_on_enter=False,
                )
            )
        try:
            pwin, psnap, owned_by_us, resolved_chat = (
                _open_per_chat_history_window_from_open_chat(
                    pid,
                    main_wid,
                    resolved_chat,
                    main_bounds=main_bounds,
                    session_stack=session_stack,
                    session_state=session_state,
                )
            )
        except SearchChatHistoryError as open_exc:
            if open_exc.error_code == "history_window_unsupported":
                if fast_path_errors:
                    raise fast_path_errors[0] from open_exc
                if norm_cat == "all":
                    return _search_open_main_pane_history_fallback(
                        resolved_chat=resolved_chat,
                        cleaned_query=cleaned_query,
                        parsed_from=parsed_from,
                        parsed_to=parsed_to,
                        today=today,
                        norm_limit=norm_limit,
                        norm_offset=norm_offset,
                        use_date_jump=use_date_jump,
                        open_exc=open_exc,
                    )
            raise
        pwid = int(pwin["window_id"])
        latest_pwin_box = [pwin]

        def _refresh_pwin_snap(
            *, fallback_to_last: bool = False
        ) -> WindowSnapshot | None:
            cap = _capture_live_per_chat_window(
                pid,
                pwid,
                latest_pwin_box[0] if fallback_to_last else None,
                main_bounds=main_bounds,
                session_stack=session_stack,
                recovery_state=session_state.recovery,
            )
            if cap is None:
                return None
            latest_pwin_box[0] = cap[0]
            return cap[1]

        playout = detect_per_chat_history_layout(psnap.image_1x)
        needed = norm_offset + norm_limit + 1

        if use_date_jump:
            assert parsed_from is not None
            eff_to = min(parsed_to, today) if parsed_to is not None else today
            # Fast O(1) top-screen check ONLY when the window is unfiltered and at top:
            top_boxes = _wx_vis.ocr_region(psnap, playout.list_area)
            is_unfiltered = _is_per_chat_search_bar_unfiltered(psnap, playout)
            has_date_banner = any(
                b.rect.x <= playout.list_area.x + 54.0
                and parse_history_date_banner(b.text) is not None
                for b in top_boxes
            )
            can_trust_empty = is_unfiltered and not has_date_banner
            can_trust_top_newest = can_trust_empty and (
                owned_by_us or session_state.reused_window_at_top
            )
            if can_trust_empty and _is_history_empty_boxes(top_boxes):
                all_items: list[dict[str, Any]] = []
                exhausted = True
                truncated = False
                oldest_dt: str | None = None
            else:
                newest_dt: date | None = None
                top_entries: list[Any] = []
                if can_trust_top_newest:
                    _, top_entries, _, _ = parse_search_detail_entries(
                        psnap.image_1x,
                        playout.list_area,
                        top_boxes,
                        at_top=True,
                        at_bottom=False,
                    )
                    newest_dt = (
                        resolve_wechat_date_with_year_flag(
                            top_entries[0].time, today=today
                        )[0]
                        if top_entries
                        else None
                    )
                if newest_dt is not None and newest_dt < parsed_from:
                    all_items = []
                    exhausted = True
                    truncated = False
                    oldest_dt = None
                elif (
                    newest_dt is not None
                    and can_trust_top_newest
                    and (
                        frame0_items := _try_frame0_date_range_shortcut(
                            top_entries,
                            chat_label=resolved_chat,
                            parsed_from=parsed_from,
                            eff_to=eff_to,
                            today=today,
                        )
                    )
                    is not None
                ):
                    all_items = frame0_items
                    exhausted = True
                    truncated = False
                    oldest_dt = None
                else:
                    try:
                        picked = _select_earliest_active_date_in_range(
                            pid,
                            pwid,
                            psnap,
                            playout,
                            parsed_from,
                            eff_to,
                            session_stack=session_stack,
                            recovery_state=session_state.recovery,
                            capture_live_fn=_refresh_pwin_snap,
                        )
                    except (SearchChatHistoryError, WeChatOperationError) as picker_exc:
                        err_c = str(getattr(picker_exc, "error_code", "") or "")
                        if err_c not in (
                            "date_picker_unavailable",
                            "search_interrupted",
                        ):
                            raise
                        psnap_fb = (
                            _refresh_pwin_snap(fallback_to_last=True) or psnap
                        )
                        playout_fb = detect_per_chat_history_layout(
                            psnap_fb.image_1x
                        )
                        fb_boxes = _wx_vis.ocr_region(
                            psnap_fb, playout_fb.list_area
                        )
                        fb_has_banner = any(
                            b.rect.x <= playout_fb.list_area.x + 54.0
                            and parse_history_date_banner(b.text) is not None
                            for b in fb_boxes
                        )
                        can_fb = (
                            (owned_by_us or session_state.reused_window_at_top)
                            and _is_per_chat_search_bar_unfiltered(
                                psnap_fb, playout_fb
                            )
                            and not fb_has_banner
                        )
                        if not can_fb:
                            raise
                        logger.warning(
                            "Date picker unavailable (%s: %s); scanning %r in background newest-first mode for [%s, %s]",
                            err_c,
                            picker_exc,
                            resolved_chat,
                            parsed_from,
                            eff_to,
                        )
                        fb_scroll_budget = _compute_history_max_scrolls(
                            max(needed, 40)
                        )
                        fb_items, fb_exhausted, _fb_trunc, _fb_oldest = (
                            _collect_all_messages_newest_first(
                                pid=pid,
                                win_id=pwid,
                                initial_snap=psnap_fb,
                                detail_area_fn=lambda sn: detect_per_chat_history_layout(
                                    sn.image_1x
                                ).list_area,
                                chat_label=resolved_chat,
                                date_from=parsed_from,
                                date_to=eff_to,
                                today=today,
                                needed_count=needed,
                                capture_live_fn=_refresh_pwin_snap,
                                collect_full_range=True,
                                max_scrolls_override=fb_scroll_budget,
                            )
                        )
                        if not fb_exhausted:
                            raise
                        all_items = list(reversed(fb_items))
                        exhausted = True
                        truncated = False
                        oldest_dt = None
                    else:
                        if not picked:
                            all_items = []
                            exhausted = True
                            truncated = False
                            oldest_dt = None
                        else:
                            psnap_d = (
                                _refresh_pwin_snap(fallback_to_last=True) or psnap
                            )
                            playout_d = detect_per_chat_history_layout(
                                psnap_d.image_1x
                            )
                            all_items, exhausted = _collect_date_timeline_oldest_first(
                                pid=pid,
                                pwid=pwid,
                                initial_snap=psnap_d,
                                layout=playout_d,
                                chat_label=resolved_chat,
                                date_from=parsed_from,
                                eff_to=eff_to,
                                today=today,
                                needed_count=needed,
                                capture_live_fn=_refresh_pwin_snap,
                            )
                            truncated = (not exhausted) and (
                                len(all_items) < needed
                            )
                            oldest_dt = None

        elif norm_cat == "all":
            if cleaned_query is not None:
                with target_window_context(pid, pwid):
                    _wx_ax.click_screen_point(
                        *psnap.to_screen_point(120.0, playout.search_bar.center[1])
                    )
                    time.sleep(0.06)
                    _wx_ax.paste_text(cleaned_query, select_all=True)
                time.sleep(0.38)
                psnap = _refresh_pwin_snap(fallback_to_last=True) or psnap
            all_items, exhausted, truncated, oldest_dt = (
                _collect_all_messages_newest_first(
                    pid=pid,
                    win_id=pwid,
                    initial_snap=psnap,
                    detail_area_fn=lambda sn: detect_per_chat_history_layout(
                        sn.image_1x
                    ).list_area,
                    chat_label=resolved_chat,
                    date_from=parsed_from,
                    date_to=parsed_to,
                    today=today,
                    needed_count=needed,
                    capture_live_fn=_refresh_pwin_snap,
                )
            )

        elif norm_cat == "media":
            psnap, playout, chip_r = _activate_category_tab(
                pid,
                pwid,
                psnap,
                playout,
                "media",
                capture_live_fn=_refresh_pwin_snap,
            )
            if cleaned_query is not None:
                qx = min(
                    float(playout.window_size[0]) - 64.0,
                    max(215.0, chip_r + 22.0),
                )
                with target_window_context(pid, pwid):
                    _wx_ax.click_screen_point(
                        *psnap.to_screen_point(qx, playout.search_bar.center[1])
                    )
                time.sleep(0.08)
                _type_text_without_select_all(pid, pwid, cleaned_query)
                time.sleep(0.40)
                psnap = _refresh_pwin_snap(fallback_to_last=True) or psnap
                playout = detect_per_chat_history_layout(psnap.image_1x)
            all_items, exhausted = _collect_media_items_newest_first(
                pid=pid,
                pwid=pwid,
                initial_snap=psnap,
                layout=playout,
                chat_label=resolved_chat,
                date_from=parsed_from,
                date_to=parsed_to,
                today=today,
                needed_count=needed,
                capture_live_fn=_refresh_pwin_snap,
            )
            truncated = (not exhausted) and (len(all_items) < needed)
            oldest_dt = None

        else:
            psnap, playout, chip_r = _activate_category_tab(
                pid,
                pwid,
                psnap,
                playout,
                norm_cat,
                capture_live_fn=_refresh_pwin_snap,
            )
            if cleaned_query is not None:
                qx = min(
                    float(playout.window_size[0]) - 64.0,
                    max(215.0, chip_r + 22.0),
                )
                with target_window_context(pid, pwid):
                    _wx_ax.click_screen_point(
                        *psnap.to_screen_point(qx, playout.search_bar.center[1])
                    )
                time.sleep(0.08)
                _type_text_without_select_all(pid, pwid, cleaned_query)
                time.sleep(0.38)
                psnap = _refresh_pwin_snap(fallback_to_last=True) or psnap
                playout = detect_per_chat_history_layout(psnap.image_1x)
            all_items, exhausted, truncated, oldest_dt = (
                _collect_category_cards_newest_first(
                    pid=pid,
                    pwid=pwid,
                    initial_snap=psnap,
                    layout=playout,
                    category=norm_cat,
                    chat_label=resolved_chat,
                    date_from=parsed_from,
                    date_to=parsed_to,
                    today=today,
                    needed_count=needed,
                    capture_live_fn=_refresh_pwin_snap,
                )
            )

        page_items = all_items[norm_offset : norm_offset + norm_limit]
        has_more = len(all_items) > norm_offset + norm_limit
        result: dict[str, Any] = {
            "ok": True,
            "chat_name": resolved_chat,
            "category": norm_cat,
            "query": cleaned_query,
            "date_from": parsed_from.isoformat() if parsed_from else None,
            "date_to": parsed_to.isoformat() if parsed_to else None,
            "order": order,
            "items": page_items,
            "returned_count": len(page_items),
            "offset": norm_offset,
            "limit": norm_limit,
            "has_more": has_more,
            "next_offset": (norm_offset + len(page_items)) if has_more else None,
        }
        if norm_cat == "media" and (parsed_from is not None or parsed_to is not None):
            result["date_filter_granularity"] = "bucket"
        if truncated:
            result["scan_truncated"] = True
            if oldest_dt is not None:
                result["oldest_scanned_date"] = oldest_dt
            elif order == "oldest_first" and all_items:
                newest_dt_str = all_items[-1].get("date")
                if newest_dt_str is not None:
                    result["newest_scanned_date"] = newest_dt_str
        return result
    finally:
        with uninterruptible_cleanup():
            eff_pwid = pwid if pwid is not None else session_state.pwid
            eff_owned = owned_by_us or session_state.owned_by_us
            rec = session_state.recovery
            try:
                # 1. Dismiss any lingering layer>=1 date popup / combo-box menu while foreground lease is active.
                try:
                    lingering_popups = [
                        x
                        for x in _list_all_pid_cgwindows(pid)
                        if int(x["window_id"]) not in pre_turn_all_wids
                        and int(x["window_id"]) != (eff_pwid or -1)
                        and int(x["layer"]) >= 1
                    ]
                    for lp in sorted(
                        lingering_popups,
                        key=lambda item: int(item["layer"]),
                        reverse=True,
                    ):
                        with target_window_context(pid, int(lp["window_id"])):
                            _wx_ax.press_escape()
                        time.sleep(0.08)
                except Exception:  # noqa: BLE001
                    pass

                # 2. Close newly opened per-chat history window (`eff_owned=True`), or restore
                # valid on-screen original position when reusing a user-opened window (`eff_owned=False`).
                if eff_pwid is not None and eff_owned and eff_pwid != main_wid:
                    if not session_state.closed:
                        try:
                            _close_per_chat_history_window(pid, eff_pwid, main_wid)
                            session_state.closed = True
                        except Exception as exc:  # noqa: BLE001
                            logger.debug(
                                "Cleanup close_per_chat_history_window failed: %s", exc
                            )
                elif (
                    eff_pwid is None
                    and session_state.clicked_open_trigger
                ):
                    try:
                        for orphan in _wx_vis.list_wechat_windows(pid):
                            owid = int(orphan["window_id"])
                            if (
                                owid != main_wid
                                and owid not in pre_turn_all_wids
                                and is_per_chat_search_window_title(
                                    str(orphan.get("title") or "")
                                )
                            ):
                                _close_per_chat_history_window(pid, owid, main_wid)
                    except Exception:  # noqa: BLE001
                        pass
                elif (
                    eff_pwid is not None
                    and not eff_owned
                    and rec.moved_position
                    and rec.original_ax_position is not None
                ):
                    try:
                        check_disp = _wx_ax.is_live_wechat_pid(pid) or (
                            _wx_vis.get_active_display_bounds
                            is not _wx_vis._ORIG_GET_ACTIVE_DISPLAY_BOUNDS
                        )
                        cur_disps = (
                            _wx_vis.get_active_display_bounds() if check_disp else []
                        )
                        orig_x, orig_y = rec.original_ax_position
                        ref_w, ref_h = rec.original_ax_size or (560.0, 720.0)
                        if cur_disps and _wx_vis.is_window_geometry_usable(
                            Rect(orig_x, orig_y, max(ref_w, 420.0), max(ref_h, 420.0)),
                            cur_disps,
                        ):
                            ax_reused = _wx_ax.find_ax_window_by_id(
                                pid, eff_pwid, exclude_main=True
                            )
                            if ax_reused is not None:
                                _wx_ax.ax_set_window_position(
                                    ax_reused, orig_x, orig_y
                                )
                    except Exception:  # noqa: BLE001
                        pass

                # 3. Restore `main_wid` if Stage Manager (`AppWindowGroupingBehavior=0`) shelved it.
                if (
                    (rec.attempted_recovery or rec.used_foreground_lease)
                    and main_bounds.width >= 450.0
                    and main_bounds.height >= 320.0
                    and (
                        _wx_ax.is_live_wechat_pid(pid)
                        or _wx_vis.find_wechat_window_by_id
                        is not _ORIG_FIND_WECHAT_WINDOW_BY_ID
                    )
                ):
                    try:
                        target_mw = max(450.0, main_bounds.width - 6.0)
                        target_mh = max(320.0, main_bounds.height - 6.0)
                        live_main = _wx_vis.find_wechat_window_by_id(pid, main_wid)
                        if (
                            live_main is None
                            or live_main["bounds"].width < target_mw
                            or live_main["bounds"].height < target_mh
                        ):
                            ax_main = _wx_ax.find_ax_window_by_id(
                                pid,
                                main_wid,
                                expected_title=main_title,
                                exclude_main=False,
                            )
                            if ax_main is not None:
                                if is_in_foreground_lease():
                                    focus_frontmost_window(pid, main_wid)
                                    try:
                                        AXUIElementSetAttributeValue(
                                            ax_main, kAXMainAttribute, True
                                        )
                                    except Exception:  # noqa: BLE001
                                        pass
                                AXUIElementPerformAction(ax_main, kAXRaiseAction)
                                _wx_ax.poll_until(
                                    lambda: (
                                        True
                                        if (
                                            (
                                                lm := _wx_vis.find_wechat_window_by_id(
                                                    pid, main_wid
                                                )
                                            )
                                            is not None
                                            and lm["bounds"].width >= target_mw
                                            and lm["bounds"].height >= target_mh
                                        )
                                        else None
                                    ),
                                    timeout=0.55,
                                    interval=0.06,
                                    sleep_first=True,
                                )
                    except Exception:  # noqa: BLE001
                        pass
            finally:
                _wx_ax.invalidate_main_window_cache()
                session_stack.close()
