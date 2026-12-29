from __future__ import annotations

from dataclasses import dataclass
import math
import re
import time
from typing import Any, Callable

import AppKit
from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    kAXCloseButtonAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXSizeAttribute,
    kAXTitleAttribute,
    kAXWindowsAttribute,
)
from PIL import Image
import Quartz

from . import wechat_accessibility as _wx_ax
from . import wechat_vision as _wx_vis
from .chat_title_utils import (
    EmojiEdgeFlags,
    _script_compact_fold,
    build_search_queries_for_chat_name,
    canonicalize_chat_title,
    detect_title_edge_emoji_pixels,
    format_non_chat_folder_error,
    is_sidebar_aggregator_name,
    matches_cjk_ocr_drift,
    matches_emoji_ocr_noise_stem,
    split_elided_chat_title,
)
from .fetch_messages_by_chat_utils import unwrap_bubble_lines
from .forwarded_messages_utils import (
    ForwardedSubMessage,
    NON_TEXT_MEDIA_PLACEHOLDER,
    _POPUP_DATE_BANNER_RE,
    _POPUP_TIME_CORE_PATTERN,
    _POPUP_TIME_RE,
    _compute_popup_step_px,
    _detect_popup_avatars,
    _estimate_popup_background,
    _has_visual_media_block,
    _is_point_unoccluded_for_window,
    _join_continuation_text,
    _normalize_popup_timestamp,
    _raise_window_by_id,
    _sub_messages_match,
    ensure_main_window_frontmost,
    merge_newer_forwarded_messages,
)
from .logging_config import logger
from .operation_monitor import (
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from .wechat_errors import (
    find_structured_runtime_error,
    find_wechat_operation_error,
)
from .wechat_input import require_foreground_session, target_window_context
from .wechat_vision import (
    MAIN_WINDOW_TITLES,
    OCRTextBox,
    Rect,
    UNIQUE_CHAT_SEARCH_WINDOW_TITLES,
    WindowSnapshot,
    _find_horizontal_divider,
    _find_vertical_divider,
    compute_region_signature,
    compute_row_profile,
    estimate_vertical_shift,
    is_per_chat_search_window_title,
    is_primary_text_box,
    is_search_msg_window_title,
    signatures_match,
)

_DEFAULT_MAX_SEARCH_DETAIL_SCROLLS = 25
MAX_SEARCH_DETAIL_SCROLLS = _DEFAULT_MAX_SEARCH_DETAIL_SCROLLS
MAX_SEARCH_DETAIL_SCROLLS_CAP = 250
MAX_SEARCH_LEFT_SCROLLS = 8
MAX_GLOBAL_LEFT_CHATS_SCAN = 20


def _compute_search_detail_max_scrolls(needed_count: int) -> int:
    """Scale `SearchMsgWindow` detail scroll budget with `needed_count` (`offset + limit + 1`)."""
    base = max(0, int(MAX_SEARCH_DETAIL_SCROLLS))
    if base < _DEFAULT_MAX_SEARCH_DETAIL_SCROLLS:
        return base
    cap = max(MAX_SEARCH_DETAIL_SCROLLS_CAP, base)
    return min(cap, max(base, math.ceil(max(1, needed_count) * 0.85) + 12))

_ENTER_CHAT_LABELS = frozenset({"enter", "进入聊天", "進入聊天"})
_FIND_IN_CHAT_RE = re.compile(
    r"^(?:(?:Find|View|Show)\s+in\s+Chat|定位到聊天位置|在聊天(?:室)?中定位|查看上下文|檢視上下文)$",
    re.IGNORECASE,
)
_NO_RESULTS_RE = _wx_ax._SEARCH_NO_RESULTS_RE
_RELATED_MSG_COUNT_RE = re.compile(
    r"^(?:"
    r"(\d+)\s+related\s+mess[a-z()]*(?:\s+i[a-z]*)?(?:\s+t[a-z]*)?\s*(?:[.•·]{2,4}|…)?"
    r"|(?:共\s*)?(\d+)\s*[条條则則]\s*相[关關](?:聊天[记記]?[录錄]?)?\s*(?:[.•·]{2,4}|…)?"
    r")$",
    re.IGNORECASE,
)
_DETAIL_HEADER_COUNT_RE = re.compile(
    r"(?:"
    r"(\d+)\s+chat\s+record(?:\(s\)|s)?\s+matching"
    r"|(?:共\s*)?(\d+)\s*[条條则則]\s*[与與]"
    r")",
    re.IGNORECASE,
)
_CLIPPED_EDGE_TS_RE = re.compile(r"^[\d\s./:：\-APMapm年月日]{4,24}$")
_SEARCH_TOD_PATTERN = (
    r"(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?"
    r"\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s?[AP]M)?"
)
_SEARCH_DATE_PREFIX_PATTERN = (
    r"(?:"
    r"\d{2,4}[./-]\d{1,2}[./-]\d{1,2}"
    r"|\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,?\s*\d{4})?"
    r"|(?:\d{2,4}年)?\d{1,2}月\d{1,2}日"
    r"|Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
    r"|Mon|Tue|Wed|Thu|Fri|Sat|Sun"
    r"|今天|昨天|前天|(?:星期|周|週)[一二三四五六日天]"
    r")"
)
_SEARCH_DATE_OR_TIME_CORE_PATTERN = (
    rf"(?:"
    rf"{_SEARCH_DATE_PREFIX_PATTERN}(?:\s+{_SEARCH_TOD_PATTERN}|(?<=[\u4e00-\u9fff])\s*{_SEARCH_TOD_PATTERN})?"
    rf"|{_POPUP_TIME_CORE_PATTERN}"
    rf"|{_SEARCH_TOD_PATTERN}"
    r"|Just\s+now|刚刚|剛剛"
    r")"
)
_DETAIL_TIMESTAMP_RE = re.compile(rf"^{_SEARCH_DATE_OR_TIME_CORE_PATTERN}$", re.IGNORECASE)
_DETAIL_FUSED_HEADER_RE = re.compile(
    rf"^(?P<sender>.+?)\s+(?P<time>{_SEARCH_DATE_OR_TIME_CORE_PATTERN})$",
    re.IGNORECASE,
)
_LEFT_TIME_TAIL_RE = re.compile(
    rf"^(?P<title>.+?)\s+(?P<time>{_SEARCH_DATE_OR_TIME_CORE_PATTERN})$",
    re.IGNORECASE,
)
_LEFT_ELLIPSIS_TIME_TAIL_RE = re.compile(
    rf"^(?P<title_stem>.+?)(?P<ell>[…⋯]+|(?:[.…•·⋯]\s*){{2,}})\s*(?P<time>{_SEARCH_DATE_OR_TIME_CORE_PATTERN})$",
    re.IGNORECASE,
)
_LEADING_ELLIPSIS_NOISE_RE = re.compile(r"^(?:[…⋯]+|(?:[.…•·⋯]\s*){2,})\s*")
_LEFT_SCROLLBAR_CLOCK_NOISE_RE = re.compile(
    r"((?:^|\s|[^\d])(?:[01]?\d|2[0-3]))[.,·]?\s*[:：]\s*([0-5]\d)[1Il|]?$"
)
_RIGHT_EDGE_OCR_CLOCK_RE = re.compile(
    r"^(?P<prefix>.*?(?:[\s\u4e00-\u9fff…⋯.·•]|^))"
    r"(?<![A-Za-z0-9])"
    r"(?P<hh>[0-2OoIl|]?[0-9OoIl|])[.,·]?\s*[:：]\s*(?P<mm>[0-5Oo][0-9OoIl|])"
    r"(?P<sb>[1Il|])?$"
)
_CLOCK_CHAR_TRANSLATION = str.maketrans(
    {"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"}
)


def _normalize_right_edge_clock_ocr(text: str) -> str:
    """
    Normalize a right-edge `HH:MM` timestamp token where Vision OCR confused `'0'`/`'O'`
    or `'1'`/`'I'`/`'l'`/`'|'` (e.g. `'O3:14'` -> `'03:14'`) or appended a 1-char
    scrollbar border artifact (`'14:321'` -> `'14:32'`), leaving non-clock titles intact.
    """
    m = _RIGHT_EDGE_OCR_CLOCK_RE.match(text)
    if m is None:
        return _LEFT_SCROLLBAR_CLOCK_NOISE_RE.sub(r"\1:\2", text)
    raw_hh = m.group("hh")
    raw_mm = m.group("mm")
    if not any(ch.isdigit() for ch in (raw_hh + raw_mm)):
        return text
    norm_hh = raw_hh.translate(_CLOCK_CHAR_TRANSLATION)
    norm_mm = raw_mm.translate(_CLOCK_CHAR_TRANSLATION)
    if not (norm_hh.isdigit() and norm_mm.isdigit()):
        return text
    hh_val = int(norm_hh)
    mm_val = int(norm_mm)
    if not (0 <= hh_val <= 23 and 0 <= mm_val <= 59):
        return text
    return f"{m.group('prefix')}{norm_hh}:{norm_mm}"


def _normalize_search_timestamp(raw_ts: str) -> str:
    return _normalize_popup_timestamp(raw_ts.replace("：", ":"))


class SearchChatMessagesError(Exception):
    """Structured domain error raised during read-only chat-history search."""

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
class SearchMsgWindowLayout:
    """Dynamically detected 4-zone geometry of WeChat's standalone `SearchMsgWindow`."""

    window_size: tuple[int, int]
    top_divider_y: float
    split_x: float
    detail_header_bottom: float
    top_bar: Rect
    left_list: Rect
    right_pane: Rect
    right_header: Rect
    right_list: Rect
    forbidden_enter_rect: Rect


@dataclass
class SearchLeftChatRow:
    """Single matched session row parsed from `SearchMsgWindow`'s left `search_list` pane."""

    chat_name: str
    title_rect: Rect
    click_point: tuple[float, float]
    match_count: int | None = None
    time: str | None = None
    preview: str | None = None
    is_selected: bool = False
    emoji_edges: EmojiEdgeFlags = EmojiEdgeFlags()

    def to_summary_dict(self, returned_count: int | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_name": self.chat_name}
        if self.match_count is not None:
            payload["match_count"] = self.match_count
        if self.time:
            payload["time"] = self.time
        if self.preview:
            payload["preview"] = self.preview
        if returned_count is not None:
            payload["returned_count"] = returned_count
        return payload


@dataclass
class _DetailRawEntry:
    sender: str
    time: str | None
    header_y: float
    body_lines: list[OCRTextBox]
    is_closed: bool
    text: str


def validate_search_chat_messages_arguments(
    query: Any,
    chat_name: Any = None,
    limit: Any = 20,
    offset: Any = 0,
    max_chats: Any = 5,
) -> tuple[str, str | None, int, int, int]:
    """Validate and normalize `search_chat_messages` parameters before any GUI access."""
    if not isinstance(query, str) or not query.strip():
        raise SearchChatMessagesError(
            "invalid_argument",
            "query must be a non-empty string",
        )
    cleaned_query = query.strip()

    cleaned_chat: str | None = None
    if chat_name is not None:
        if not isinstance(chat_name, str) or not chat_name.strip():
            raise SearchChatMessagesError(
                "invalid_argument",
                "chat_name must be a non-empty string or None",
                {"chat_name": chat_name},
            )
        cleaned_chat = chat_name.strip()
        if is_sidebar_aggregator_name(cleaned_chat):
            err_code, err_msg = format_non_chat_folder_error(cleaned_chat)
            raise SearchChatMessagesError(
                err_code,
                err_msg,
                {"chat_name": cleaned_chat},
            )

    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= 100):
        raise SearchChatMessagesError(
            "invalid_argument",
            "limit must be an integer between 1 and 100",
        )
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise SearchChatMessagesError(
            "invalid_argument",
            "offset must be a non-negative integer",
        )
    if cleaned_chat is None and offset > 0:
        raise SearchChatMessagesError(
            "invalid_argument",
            (
                "offset > 0 requires specifying `chat_name`; select a `chat_name` from "
                "`matched_chats` for deterministic single-chat pagination"
            ),
        )
    if (
        not isinstance(max_chats, int)
        or isinstance(max_chats, bool)
        or not (0 <= max_chats <= 20)
    ):
        raise SearchChatMessagesError(
            "invalid_argument",
            "max_chats must be an integer between 0 and 20",
        )

    return cleaned_query, cleaned_chat, limit, offset, max_chats


def is_matching_search_chat_name(
    row_title: str | None,
    target_name: str,
    *,
    allow_elided_prefix: bool = False,
    row_edges: EmojiEdgeFlags | None = None,
) -> bool:
    """
    Compare a left-pane or `Cmd+F` chat title against `target_name` case-insensitively,
    stripping optional trailing group member counts (`(12)`) and aliasing `File Transfer`
    (plus optional narrow-pane elided-prefix / emoji-OCR stem matching when `allow_elided_prefix=True`).
    """
    if not row_title:
        return False
    norm_row = _wx_ax._normalize_chat_title(row_title) or row_title.strip()
    norm_tgt = _wx_ax._normalize_chat_title(target_name) or target_name.strip()
    if not norm_row or not norm_tgt:
        return False
    _, row_elided, _ = split_elided_chat_title(norm_row)
    _, tgt_elided, _ = split_elided_chat_title(norm_tgt)
    if not row_elided and not tgt_elided:
        row_sc = _script_compact_fold(norm_row)
        tgt_sc = _script_compact_fold(norm_tgt)
        if (
            norm_row.casefold() == norm_tgt.casefold()
            or (len(tgt_sc) >= 3 and row_sc == tgt_sc)
            or _wx_ax.matches_emoji_ocr_chat_title(norm_row, norm_tgt)
            or _wx_ax.matches_emoji_ocr_chat_title(norm_tgt, norm_row)
            or _wx_ax._is_same_builtin_chat_alias(norm_row, norm_tgt)
        ):
            return True
        if allow_elided_prefix and (
            matches_emoji_ocr_noise_stem(
                norm_row, norm_tgt, cand_edges=row_edges
            )
            or _wx_ax.matches_latin_il_ocr_drift(
                norm_row, norm_tgt, is_prefix=False
            )
        ):
            return True
        return False
    if not allow_elided_prefix:
        return False
    if row_elided and tgt_elided and _wx_ax._same_elided_literal(norm_row, norm_tgt):
        return True
    return _wx_ax._row_matches_elided_request(
        norm_row, norm_tgt, row_edges=row_edges
    )


def has_wechat_green_pixels(image_1x: Image.Image, rect: Rect) -> bool:
    """
    Return True when `rect` contains WeChat `#07C160` keyword-highlight pixels,
    including 1x anti-aliased thin strokes blended against Dark or Light backgrounds.
    """
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return False
    clamped = rect.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x))
    y0 = max(0, int(clamped.y))
    x1 = min(w, int(clamped.right) + 1)
    y1 = min(h, int(clamped.bottom) + 1)
    if x1 <= x0 or y1 <= y0:
        return False
    crop = image_1x.crop((x0, y0, x1, y1))
    rgb = crop if crop.mode == "RGB" else crop.convert("RGB")
    raw = rgb.tobytes()
    for off in range(0, len(raw), 3):
        r, g, b = raw[off], raw[off + 1], raw[off + 2]
        if (g - r) >= 26 and (g - b) >= 16 and g >= 85:
            return True
    return False


def is_primary_or_highlight_text_box(
    image_1x: Image.Image,
    rect: Rect,
    *,
    dark_min_bright: int = 165,
    light_max_dark: int = 125,
) -> bool:
    """Return True when `rect` contains primary foreground text or `#07C160` highlighted glyphs."""
    return is_primary_text_box(
        image_1x,
        rect,
        dark_min_bright=dark_min_bright,
        light_max_dark=light_max_dark,
    ) or has_wechat_green_pixels(image_1x, rect)


def detect_search_msg_window_layout(
    image_1x: Image.Image,
    header_boxes: list[OCRTextBox] | None = None,
) -> SearchMsgWindowLayout:
    """
    Detect the top search/filter bar, left `search_list` pane, right `detail_header`,
    `"Enter"` button exclusion zone, and scrollable right `SearchMsgDetailView` list
    across Dark and Light modes and font-scaled window sizes (`700..1100 x 600..640pt`).
    """
    w, h = image_1x.size
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    raw = rgb.tobytes()

    x_start = min(max(8, w - 12), 18)
    x_end = max(x_start + 12, w - 18)
    full_x_samples = range(x_start, x_end, max(2, (x_end - x_start) // 160))

    top_y_min = min(56, max(36, h - 40))
    top_y_max = min(196, max(top_y_min + 16, h - 48))
    left_m = range(6, min(22, max(8, w - 4)))
    right_m = range(max(8, w - 22), max(10, w - 6))

    top_div = _find_horizontal_divider(
        raw,
        w,
        y_min=top_y_min,
        y_max=top_y_max,
        x_samples=full_x_samples,
        min_edge_ratio=0.78,
        pick_first=True,
        left_margin_xs=left_m,
        right_margin_xs=right_m,
    )
    if top_div is None:
        top_div = _find_horizontal_divider(
            raw,
            w,
            y_min=top_y_min,
            y_max=top_y_max,
            x_samples=full_x_samples,
            min_edge_ratio=0.72,
            pick_first=True,
        )
    top_divider_y = float(top_div if top_div is not None else min(132, max(72, int(h * 0.16))))

    vy0 = min(h - 12, int(top_divider_y) + 16)
    vy1 = max(vy0 + 12, h - 20)
    y_samples = range(vy0, vy1, max(2, (vy1 - vy0) // 140))
    # WeChat 4.2.1's `SearchMsgWindow` left pane uses a fixed pixel width (~240pt) even on
    # ultrawide / tiled windows (e.g. 1600..2560pt), so keep `vx_min` fixed at 145pt.
    vx_min = 145
    vx_max = min(max(vx_min + 24, w - 220), max(460, int(w * 0.54)))

    split_col = _find_vertical_divider(
        raw,
        w,
        x_min=vx_min,
        x_max=vx_max,
        y_samples=y_samples,
        min_edge_ratio=0.76,
        require_bg_step=3.0,
        min_edge_diff=3,
        pick_first=True,
    )
    if split_col is None:
        split_col = _find_vertical_divider(
            raw,
            w,
            x_min=vx_min,
            x_max=vx_max,
            y_samples=y_samples,
            min_edge_ratio=0.70,
            require_bg_step=0.0,
            min_edge_diff=2,
            pick_first=True,
        )
    split_x = float(
        split_col
        if split_col is not None
        else min(380.0, max(210.0, round(w * 0.26)))
    )

    rx0 = min(w - 12, int(split_x) + 14)
    rx1 = max(rx0 + 12, w - 18)
    right_x_samples = range(rx0, rx1, max(2, (rx1 - rx0) // 120))
    dh_min = min(h - 24, int(top_divider_y) + 30)
    dh_max = min(h - 16, int(top_divider_y) + 86)

    dh_div = _find_horizontal_divider(
        raw,
        w,
        y_min=dh_min,
        y_max=dh_max,
        x_samples=right_x_samples,
        min_edge_ratio=0.72,
        pick_first=True,
    )
    detail_header_bottom = float(
        dh_div if dh_div is not None else min(float(h - 40), top_divider_y + 48.0)
    )

    top_bar = Rect(0.0, 0.0, float(w), top_divider_y)
    body_h = max(1.0, float(h) - (top_divider_y + 1.0))
    left_list = Rect(0.0, top_divider_y + 1.0, max(1.0, split_x - 1.0), body_h)
    right_w = max(1.0, float(w) - (split_x + 1.0))
    right_pane = Rect(split_x + 1.0, top_divider_y + 1.0, right_w, body_h)
    right_header = Rect(
        split_x + 1.0,
        top_divider_y + 1.0,
        right_w,
        max(1.0, detail_header_bottom - (top_divider_y + 1.0)),
    )
    right_list = Rect(
        split_x + 1.0,
        detail_header_bottom + 1.0,
        right_w,
        max(1.0, float(h) - (detail_header_bottom + 1.0)),
    )

    enter_x0 = max(split_x, float(w) - 150.0)
    enter_y0 = top_divider_y
    enter_x1 = float(w)
    enter_y1 = detail_header_bottom + 8.0
    if header_boxes:
        for hb in header_boxes:
            if hb.text.strip().casefold() in _ENTER_CHAT_LABELS:
                enter_x0 = min(enter_x0, max(split_x, hb.rect.x - 12.0))
                enter_y0 = min(enter_y0, max(0.0, hb.rect.y - 12.0))
                enter_x1 = max(enter_x1, min(float(w), hb.rect.right + 12.0))
                enter_y1 = max(enter_y1, min(float(h), hb.rect.bottom + 12.0))
    forbidden_enter_rect = Rect(
        enter_x0,
        enter_y0,
        max(1.0, enter_x1 - enter_x0),
        max(1.0, enter_y1 - enter_y0),
    )

    return SearchMsgWindowLayout(
        window_size=(w, h),
        top_divider_y=top_divider_y,
        split_x=split_x,
        detail_header_bottom=detail_header_bottom,
        top_bar=top_bar,
        left_list=left_list,
        right_pane=right_pane,
        right_header=right_header,
        right_list=right_list,
        forbidden_enter_rect=forbidden_enter_rect,
    )


def compute_global_chat_quotas(total_limit: int, chat_count: int) -> list[int]:
    """
    Compute baseline fair-share quotas across `chat_count` chats so a single noisy
    group never starves subsequent matching chats (`sum(quotas) == min(total_limit, ...)`
    when each chat fills its quota; unused quota rolls forward dynamically at runtime).
    """
    if total_limit <= 0 or chat_count <= 0:
        return []
    k = min(chat_count, total_limit)
    quotas: list[int] = []
    rem = total_limit
    for idx in range(k):
        left = k - idx
        cap = max(1, math.ceil(rem / left))
        quotas.append(cap)
        rem = max(0, rem - cap)
    return quotas


def _estimate_row_selection_delta(
    image_1x: Image.Image,
    left_list: Rect,
    row_y0: float,
    row_y1: float,
    base_luma: float,
) -> float:
    """
    Measure consistent background luminance delta across BOTH left and inner-right
    gutters of a left-pane row (inset 20pt from `left_list.right` to avoid the
    macOS/Qt overlay scrollbar), returning `0.0` if the two sides disagree in sign.
    """
    w, h = image_1x.size
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return 0.0
    y0 = max(int(left_list.y), int(row_y0))
    y1 = min(h - 1, max(y0, int(row_y1)))
    lx = min(w - 1, max(0, int(left_list.x + 6)))
    rx = min(w - 1, max(lx, int(left_list.right - 20)))
    left_vals: list[float] = []
    right_vals: list[float] = []
    step_y = max(1, (y1 - y0 + 1) // 6)
    for sy in range(y0, y1 + 1, step_y):
        rl, gl, bl = px[lx, sy]
        rr, gr, br = px[rx, sy]
        left_vals.append((rl + gl + bl) / 3.0)
        right_vals.append((rr + gr + br) / 3.0)
    if not left_vals or not right_vals:
        return 0.0
    left_vals.sort()
    right_vals.sort()
    dl = left_vals[len(left_vals) // 2] - base_luma
    dr = right_vals[len(right_vals) // 2] - base_luma
    if dl * dr <= 0.0 or min(abs(dl), abs(dr)) < 10.0:
        return 0.0
    return (abs(dl) + abs(dr)) * 0.5


def _detect_left_pane_avatars(
    image_1x: Image.Image,
    left_list: Rect,
    ocr_boxes: list[OCRTextBox] | None = None,
) -> tuple[list[Rect], float | None]:
    """
    Detect intact left-column avatars (including `2x2`/`3x3` group mosaic avatars)
    and any top-edge clipped half-avatar inside `SearchMsgWindow`'s `left_list` by
    comparing each scanline against that scanline's own left-gutter background
    (`x in [left_list.x + 2 .. left_list.x + 7]`) and stopping before text columns.
    """
    w, h = image_1x.size
    clamped = left_list.clamp(float(w), float(h))
    gx0 = max(0, int(clamped.x) + 2)
    default_ax1 = int(clamped.x) + (54 if clamped.width <= 270.0 else 58)
    if ocr_boxes:
        cand_text_xs = sorted(
            int(b.rect.x)
            for b in ocr_boxes
            if b.text.strip() and (clamped.x + 48.0) <= b.rect.x <= (clamped.x + 92.0)
        )
        if cand_text_xs:
            q_x = cand_text_xs[len(cand_text_xs) // 4] - 2
            default_ax1 = max(int(clamped.x) + 51, min(int(clamped.x) + 60, q_x))
    ax1_bound = min(w, default_ax1)
    y0 = max(0, int(clamped.y))
    y1 = min(h, int(clamped.bottom) - 1)
    cw = ax1_bound - gx0
    ch = y1 - y0
    if cw < 24 or ch < 12:
        return ([], None)

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    crop = rgb.crop((gx0, y0, ax1_bound, y1))
    raw = crop.tobytes()
    stride = cw * 3
    gutter_w = min(6, cw // 4)
    av_start_rx = max(gutter_w + 2, 8)

    row_bounds: list[tuple[int, int, int] | None] = []
    for ry in range(ch):
        roff = ry * stride
        grs: list[int] = []
        ggs: list[int] = []
        gbs: list[int] = []
        for gx in range(gutter_w):
            goff = roff + gx * 3
            grs.append(raw[goff])
            ggs.append(raw[goff + 1])
            gbs.append(raw[goff + 2])
        grs.sort()
        ggs.sort()
        gbs.sort()
        mid = gutter_w // 2
        mr, mg, mb = grs[mid], ggs[mid], gbs[mid]
        thresh = 8 if (mr + mg + mb) >= 540 else 13

        lx = -1
        rx_last = -1
        hits = 0
        bg_gap = 0
        for rx in range(av_start_rx, cw):
            off = roff + rx * 3
            if (
                abs(raw[off] - mr) >= thresh
                or abs(raw[off + 1] - mg) >= thresh
                or abs(raw[off + 2] - mb) >= thresh
            ):
                if lx < 0:
                    lx = rx
                rx_last = rx
                hits += 1
                bg_gap = 0
            elif lx >= 0:
                bg_gap += 1
                if bg_gap >= 4 and hits >= 10 and (rx_last - lx + 1) >= 16:
                    break
        span = (rx_last - lx + 1) if lx >= 0 else 0
        if hits >= 10 and 16 <= span <= 48:
            row_bounds.append((y0 + ry, gx0 + lx, gx0 + rx_last + 1))
        else:
            row_bounds.append(None)

    avatars: list[Rect] = []
    top_clipped_bottom: float | None = None
    i = 0
    while i < ch:
        if row_bounds[i] is None:
            i += 1
            continue
        band = [row_bounds[i]]
        j = i + 1
        while j < ch:
            if row_bounds[j] is not None:
                band.append(row_bounds[j])
                j += 1
            elif any(
                row_bounds[k] is not None for k in range(j + 1, min(ch, j + 4))
            ):
                j += 1
            else:
                break
        i = j
        valid = [b for b in band if b is not None]
        if not valid:
            continue
        ay0 = valid[0][0]
        ay1 = valid[-1][0] + 1
        ah = ay1 - ay0
        ax0 = sorted(b[1] for b in valid)[len(valid) // 5]
        ax1 = sorted(b[2] for b in valid)[len(valid) - 1 - (len(valid) // 5)]
        aw = ax1 - ax0
        if not (16 <= aw <= 50):
            continue
        is_top_clipped = (ay0 <= y0 + 2 and ah <= aw - 2) or (
            ay0 <= y0 + 5 and ah < max(28, int(round(aw * 0.85)))
        )
        if is_top_clipped:
            top_clipped_bottom = (
                max(top_clipped_bottom, float(ay1))
                if top_clipped_bottom is not None
                else float(ay1)
            )
            continue
        if 18 <= ah <= 50 and 0.55 <= (aw / max(1, ah)) <= 1.65:
            avatars.append(Rect(float(ax0), float(ay0), float(aw), float(ah)))

    return (avatars, top_clipped_bottom)


def parse_search_msg_left_rows(
    image_1x: Image.Image,
    left_list: Rect,
    ocr_boxes: list[OCRTextBox],
) -> list[SearchLeftChatRow]:
    """
    Parse session rows in `SearchMsgWindow`'s left `search_list` pane into
    `SearchLeftChatRow` items (preserving `#07C160` green-highlighted chat titles
    while keeping single-match green-highlighted preview subtitles attached to line 2
    and filtering top-clipped orphan preview lines after scrolling).
    """
    bg_rgb = _estimate_popup_background(image_1x, left_list)
    base_luma = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) / 3.0
    avatars, top_clipped_av_bottom = _detect_left_pane_avatars(
        image_1x, left_list, ocr_boxes
    )
    if avatars:
        av_rights = sorted(av.right for av in avatars)
        text_x0 = left_list.x + max(
            48.0, min(88.0, (av_rights[len(av_rights) // 2] - left_list.x) + 4.0)
        )
    else:
        text_x0 = left_list.x + 52.0

    in_pane = [
        b
        for b in ocr_boxes
        if left_list.y + 1.0 <= b.rect.center[1] <= left_list.bottom - 1.0
        and b.rect.right > text_x0
        and b.rect.x >= text_x0 - 12.0
        and b.text.strip()
        and not _NO_RESULTS_RE.match(" ".join(b.text.strip().split()))
    ]
    if not in_pane:
        return []

    ts_min_x = left_list.x + max(95.0, left_list.width * 0.46)
    ts_min_right = left_list.right - 56.0

    by_cy = sorted(in_pane, key=lambda b: b.rect.center[1])
    visual_lines: list[list[OCRTextBox]] = []
    line_cys: list[float] = []
    for box in by_cy:
        cy = box.rect.center[1]
        best_i = next(
            (i for i, mcy in enumerate(line_cys) if abs(cy - mcy) <= 6.5),
            None,
        )
        if best_i is None:
            visual_lines.append([box])
            line_cys.append(cy)
        else:
            visual_lines[best_i].append(box)
            line_cys[best_i] = sum(x.rect.center[1] for x in visual_lines[best_i]) / len(
                visual_lines[best_i]
            )

    ordered_lines = [
        sorted(line, key=lambda b: b.rect.x)
        for _, line in sorted(zip(line_cys, visual_lines), key=lambda p: p[0])
    ]

    def _join_row_fragments(boxes: list[OCRTextBox]) -> tuple[str, Rect]:
        acc = boxes[0].text.strip()
        prev_r = boxes[0].rect.right
        x0 = boxes[0].rect.x
        y0 = boxes[0].rect.y
        x1 = boxes[0].rect.right
        y1 = boxes[0].rect.bottom
        for b in boxes[1:]:
            txt = b.text.strip()
            if not txt:
                continue
            gap = b.rect.x - prev_r
            acc = _wx_ax._join_adjacent_text(acc, txt, gap)
            prev_r = max(prev_r, b.rect.right)
            x0 = min(x0, b.rect.x)
            y0 = min(y0, b.rect.y)
            x1 = max(x1, b.rect.right)
            y1 = max(y1, b.rect.bottom)
        return " ".join(acc.split()), Rect(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0))

    rows: list[SearchLeftChatRow] = []
    row_deltas: list[float] = []
    claimed_avatars: set[int] = set()
    skipped_top_title_y: float | None = None

    for line_boxes in ordered_lines:
        full_text, full_rect = _join_row_fragments(line_boxes)
        if not full_text:
            continue

        m_rel_full = _RELATED_MSG_COUNT_RE.match(full_text)
        rel_count_full = (
            int(m_rel_full.group(1) or m_rel_full.group(2))
            if m_rel_full is not None
            else None
        )

        near_av_idx = next(
            (
                idx
                for idx, av in enumerate(avatars)
                if idx not in claimed_avatars and abs(av.y - full_rect.y) <= 13.0
            ),
            None,
        )

        prev_row = rows[-1] if rows else None
        dy_from_prev = (
            (full_rect.y - prev_row.title_rect.y) if prev_row is not None else 999.0
        )

        if rel_count_full is not None:
            if prev_row is not None and 8.0 <= dy_from_prev <= 62.0:
                prev_row.match_count = rel_count_full
            continue

        # Check line-2 preview attachment BEFORE timestamp stripping so previews ending
        # with time/date tokens (e.g. `'明天会议改到 14:00'`, `'报销截止 03/18'`) stay attached.
        if (
            prev_row is not None
            and prev_row.preview is None
            and near_av_idx is None
            and 11.0 <= dy_from_prev <= 35.0
        ):
            prev_row.preview = full_text
            if prev_row.match_count is None:
                prev_row.match_count = 1
            continue

        # Filter top-clipped orphan preview lines belonging to a card whose title scrolled off top.
        if prev_row is None and near_av_idx is None:
            in_top_clipped_band = (
                (
                    skipped_top_title_y is not None
                    and (full_rect.y - skipped_top_title_y) <= 36.0
                )
                or (
                    top_clipped_av_bottom is not None
                    and full_rect.y <= top_clipped_av_bottom + 16.0
                )
                or (full_rect.y <= left_list.y + 2.5)
                or (
                    bool(avatars)
                    and full_rect.y <= left_list.y + 26.0
                    and 10.0 < (avatars[0].y - full_rect.y) <= 59.5
                )
            )
            if in_top_clipped_band:
                if skipped_top_title_y is None:
                    skipped_top_title_y = full_rect.y
                continue

        ts_text: str | None = None
        tail_had_ellipsis = False
        content_boxes = list(line_boxes)
        if len(content_boxes) >= 2:
            tail = content_boxes[-1]
            tail_txt = " ".join(tail.text.strip().split())
            if tail.rect.right >= ts_min_right:
                tail_txt = _normalize_right_edge_clock_ocr(tail_txt)
            tail_core = _LEADING_ELLIPSIS_NOISE_RE.sub("", tail_txt).strip()
            had_lead_ell = tail_core != tail_txt and bool(tail_core)
            cand_ts = tail_core if had_lead_ell else tail_txt
            if (
                tail.rect.x >= ts_min_x
                and tail.rect.right >= ts_min_right
                and (
                    _wx_ax._TIME_LIKE_RE.match(cand_ts)
                    or _DETAIL_TIMESTAMP_RE.match(cand_ts)
                    or _wx_ax._ELIDED_NARROW_TIME_RE.match(cand_ts)
                )
                and not is_primary_or_highlight_text_box(
                    image_1x, tail.rect, dark_min_bright=190, light_max_dark=95
                )
            ):
                ts_text = _normalize_search_timestamp(cand_ts)
                tail_had_ellipsis = had_lead_ell
                content_boxes = content_boxes[:-1]

        if not content_boxes:
            continue

        line_text, line_rect = _join_row_fragments(content_boxes)
        if not line_text:
            continue
        if tail_had_ellipsis and not _wx_ax.split_elided_chat_prefix(line_text)[1]:
            line_text = f"{line_text.rstrip()}…"

        m_rel = _RELATED_MSG_COUNT_RE.match(line_text)
        if m_rel is not None:
            if prev_row is not None and 8.0 <= dy_from_prev <= 62.0:
                prev_row.match_count = int(m_rel.group(1) or m_rel.group(2))
            continue

        if ts_text is None and line_rect.right >= ts_min_right:
            norm_line_for_ts = _normalize_right_edge_clock_ocr(line_text)
            m_ell_ft = _LEFT_ELLIPSIS_TIME_TAIL_RE.match(norm_line_for_ts)
            if m_ell_ft is not None and m_ell_ft.group("title_stem").strip():
                line_text = f"{m_ell_ft.group('title_stem').rstrip()}…"
                ts_text = _normalize_search_timestamp(m_ell_ft.group("time"))
            else:
                m_ft = _LEFT_TIME_TAIL_RE.match(norm_line_for_ts)
                if m_ft is not None and m_ft.group("title").strip():
                    raw_t = m_ft.group("title").strip()
                    t_pref, t_el, t_org = split_elided_chat_title(raw_t)
                    line_text = (
                        (f"{t_pref}…@{t_org}" if t_org else f"{t_pref}…")
                        if t_el
                        else raw_t
                    )
                    ts_text = _normalize_search_timestamp(m_ft.group("time"))
        else:
            t_pref, t_el, t_org = split_elided_chat_title(line_text)
            if t_el and t_pref:
                line_text = f"{t_pref}…@{t_org}" if t_org else f"{t_pref}…"

        has_primary_or_green = any(
            is_primary_or_highlight_text_box(
                image_1x, b.rect, dark_min_bright=160, light_max_dark=130
            )
            for b in content_boxes
        )
        if not has_primary_or_green and near_av_idx is None:
            continue

        if line_rect.y < left_list.y + 2.0:
            skipped_top_title_y = line_rect.y
            if near_av_idx is not None:
                claimed_avatars.add(near_av_idx)
            continue
        if line_rect.bottom > left_list.bottom - 2.0:
            continue

        if near_av_idx is not None:
            claimed_avatars.add(near_av_idx)
            card_y0 = min(avatars[near_av_idx].y - 6.0, line_rect.y - 6.0)
            card_y1 = max(avatars[near_av_idx].bottom + 8.0, line_rect.bottom + 24.0)
        else:
            card_y0 = line_rect.y - 6.0
            card_y1 = line_rect.bottom + 24.0

        sel_delta = _estimate_row_selection_delta(
            image_1x, left_list, card_y0, card_y1, base_luma
        )

        safe_x = min(
            left_list.right - 20.0,
            max(left_list.x + 18.0, min(line_rect.center[0], left_list.x + left_list.width * 0.45)),
        )
        safe_y = min(
            left_list.bottom - 12.0,
            max(left_list.y + 12.0, min(card_y0 + 26.0, line_rect.center[1] + 8.0)),
        )
        row_edges = detect_title_edge_emoji_pixels(
            image_1x,
            line_rect,
            col_min_x=text_x0,
            col_max_x=max(text_x0 + 16.0, ts_min_x if ts_text else (left_list.right - 14.0)),
        )
        rows.append(
            SearchLeftChatRow(
                chat_name=line_text,
                title_rect=line_rect,
                click_point=(safe_x, safe_y),
                time=ts_text,
                is_selected=False,
                emoji_edges=row_edges,
            )
        )
        row_deltas.append(sel_delta)

    # Mark at most ONE unambiguous selected row (avoiding mouse-hover / scrollbar ties).
    if row_deltas:
        ranked = sorted(enumerate(row_deltas), key=lambda pair: pair[1], reverse=True)
        best_idx, best_d = ranked[0]
        second_d = ranked[1][1] if len(ranked) > 1 else 0.0
        if best_d >= 12.0 and (best_d - second_d) >= 5.0:
            rows[best_idx].is_selected = True

    return rows


def parse_search_detail_header_count(header_boxes: list[OCRTextBox]) -> int | None:
    """
    Parse the total match count from `SearchMsgDetailView`'s header bar across
    English, Simplified Chinese, and Traditional Chinese (immune to 14-char query truncation).
    """
    if not header_boxes:
        return None
    non_enter = [
        b
        for b in sorted(header_boxes, key=lambda box: (box.rect.y, box.rect.x))
        if b.text.strip() and b.text.strip().casefold() not in _ENTER_CHAT_LABELS
    ]
    if not non_enter:
        return None
    combined = " ".join(" ".join(b.text.strip().split()) for b in non_enter)
    m = _DETAIL_HEADER_COUNT_RE.search(combined)
    if m is not None:
        return int(m.group(1) or m.group(2))
    if _NO_RESULTS_RE.match(combined):
        return 0
    return None


def parse_search_detail_entries(
    image_1x: Image.Image,
    detail_list: Rect,
    ocr_boxes: list[OCRTextBox],
    *,
    initial_sender: str = "UNKNOWN",
    at_top: bool = True,
    at_bottom: bool = False,
) -> tuple[list[OCRTextBox], list[_DetailRawEntry], float, bool]:
    """
    Parse one frame of `SearchMsgWindow`'s right `SearchMsgDetailView` list into
    `(leading_orphan_lines, entries, body_right_x, is_empty_state)`.

    `SearchMsgDetailView` sets `SetIsSearchResultItem(1)` on every item, guaranteeing
    each hit renders its own left avatar + `[sender ... time]` top row + multi-line body
    (including `#07C160` green-highlighted matched tokens) in `newest_first` order.
    """
    for b in ocr_boxes:
        cleaned = " ".join(b.text.strip().split())
        if cleaned and _NO_RESULTS_RE.match(cleaned):
            return ([], [], detail_list.right - 20.0, True)

    bg_rgb = _estimate_popup_background(image_1x, detail_list)
    avatars = _detect_popup_avatars(image_1x, detail_list, bg_rgb)
    if avatars:
        rel_rights = sorted((av.right - detail_list.x) for av in avatars)
        rel_x0 = max(50.0, min(98.0, rel_rights[len(rel_rights) // 2] + 6.0))
    else:
        rel_lefts = sorted(
            (b.rect.x - detail_list.x)
            for b in ocr_boxes
            if 36.0 <= (b.rect.x - detail_list.x) <= 112.0
        )
        rel_x0 = (
            max(50.0, min(96.0, rel_lefts[len(rel_lefts) // 2]))
            if rel_lefts
            else 64.0
        )
    content_x0 = detail_list.x + rel_x0

    hover_min_x = content_x0 + max(70.0, (detail_list.right - content_x0) * 0.32)
    in_area = [
        b
        for b in ocr_boxes
        if detail_list.y - 2.0 <= b.rect.center[1] <= detail_list.bottom + 2.0
        and b.rect.right > content_x0 - 4.0
        and b.text.strip()
        and not (
            (b.rect.x >= hover_min_x or b.rect.right >= detail_list.right - 165.0)
            and _FIND_IN_CHAT_RE.match(" ".join(b.text.strip().split()))
        )
    ]

    ts_min_x = content_x0 + max(80.0, (detail_list.right - content_x0) * 0.36)
    ts_min_right = detail_list.right - 92.0

    # Pre-merge split right-margin secondary-gray timestamp tokens ('12-12' + '09:15', '2:25' + 'PM').
    right_sec: list[OCRTextBox] = []
    non_right_sec: list[OCRTextBox] = []
    for b in in_area:
        if b.rect.x >= ts_min_x and not is_primary_or_highlight_text_box(
            image_1x, b.rect, dark_min_bright=195, light_max_dark=95
        ):
            right_sec.append(b)
        else:
            non_right_sec.append(b)

    if len(right_sec) >= 2:
        right_sec.sort(key=lambda b: b.rect.center[1])
        rs_rows: list[list[OCRTextBox]] = []
        rs_cys: list[float] = []
        for rb in right_sec:
            cy = rb.rect.center[1]
            r_idx = next(
                (i for i, mcy in enumerate(rs_cys) if abs(cy - mcy) <= 6.5),
                None,
            )
            if r_idx is None:
                rs_rows.append([rb])
                rs_cys.append(cy)
            else:
                rs_rows[r_idx].append(rb)
                rs_cys[r_idx] = sum(x.rect.center[1] for x in rs_rows[r_idx]) / len(
                    rs_rows[r_idx]
                )
        merged_rs: list[OCRTextBox] = []
        for row in rs_rows:
            row.sort(key=lambda b: b.rect.x)
            if len(row) >= 2 and row[-1].rect.right >= ts_min_right:
                merged_from: int | None = None
                for s_idx in range(len(row) - 1):
                    if all(
                        -4.0 <= (row[k + 1].rect.x - row[k].rect.right) <= 18.0
                        for k in range(s_idx, len(row) - 1)
                    ):
                        cand_ts = " ".join(
                            " ".join(x.text.strip().split()) for x in row[s_idx:]
                        )
                        if _DETAIL_TIMESTAMP_RE.match(cand_ts) or _wx_ax._TIME_LIKE_RE.match(
                            cand_ts
                        ):
                            merged_from = s_idx
                            break
                if merged_from is not None:
                    merged_rs.extend(row[:merged_from])
                    tail_grp = row[merged_from:]
                    mx0 = min(x.rect.x for x in tail_grp)
                    my0 = min(x.rect.y for x in tail_grp)
                    mx1 = max(x.rect.right for x in tail_grp)
                    my1 = max(x.rect.bottom for x in tail_grp)
                    merged_rs.append(
                        OCRTextBox(
                            text=" ".join(
                                " ".join(x.text.strip().split()) for x in tail_grp
                            ),
                            rect=Rect(mx0, my0, mx1 - mx0, my1 - my0),
                            confidence=min(x.confidence for x in tail_grp),
                        )
                    )
                    continue
            merged_rs.extend(row)
        in_area = non_right_sec + merged_rs

    skipped_top_hdr_cys: list[float] = []
    bottom_clip_cut_y = detail_list.bottom + 4.0
    kept_boxes: list[OCRTextBox] = []
    for b in in_area:
        txt_b = " ".join(b.text.strip().split())
        if (
            b.rect.x >= ts_min_x
            and b.rect.right >= ts_min_right
            and (
                _CLIPPED_EDGE_TS_RE.match(txt_b)
                or _DETAIL_TIMESTAMP_RE.match(txt_b)
                or _wx_ax._TIME_LIKE_RE.match(txt_b)
            )
            and not is_primary_or_highlight_text_box(
                image_1x, b.rect, dark_min_bright=195, light_max_dark=95
            )
        ):
            is_valid_ts = bool(
                _DETAIL_TIMESTAMP_RE.match(txt_b) or _wx_ax._TIME_LIKE_RE.match(txt_b)
            )
            top_sliced = not at_top and (
                b.rect.y <= detail_list.y + 2.5
                or (not is_valid_ts and b.rect.y <= detail_list.y + 12.0)
            )
            bot_sliced = not at_bottom and (
                b.rect.bottom >= detail_list.bottom - 2.5
                or (not is_valid_ts and b.rect.bottom >= detail_list.bottom - 14.0)
            )
            if top_sliced:
                skipped_top_hdr_cys.append(b.rect.center[1])
                continue
            if bot_sliced:
                bottom_clip_cut_y = min(bottom_clip_cut_y, b.rect.y - 2.0)
                continue
        kept_boxes.append(b)
    in_area = kept_boxes

    def _is_right_ts(box: OCRTextBox) -> bool:
        txt = " ".join(box.text.strip().split())
        if not (
            box.rect.x >= ts_min_x
            and box.rect.right >= ts_min_right
            and (_DETAIL_TIMESTAMP_RE.match(txt) or _wx_ax._TIME_LIKE_RE.match(txt))
        ):
            return False
        return not is_primary_or_highlight_text_box(
            image_1x, box.rect, dark_min_bright=195, light_max_dark=95
        )

    def _can_merge_detail(left: OCRTextBox, right: OCRTextBox, _gap: float) -> bool:
        return not (_is_right_ts(left) or _is_right_ts(right))

    # Merge split same-row fragments (especially green-highlighted `#07C160` keyword boxes).
    lines = _wx_ax._cluster_and_merge_lines(
        in_area, cy_tolerance=6.5, max_gap=22.0, can_merge=_can_merge_detail
    )
    lines.sort(key=lambda b: (b.rect.y, b.rect.x))

    banner_ys: list[float] = []
    filtered_lines: list[OCRTextBox] = []
    mid_x = detail_list.x + detail_list.width * 0.5
    for ln in lines:
        txt = " ".join(ln.text.strip().split())
        if (
            ln.rect.x >= hover_min_x or ln.rect.right >= detail_list.right - 165.0
        ) and _FIND_IN_CHAT_RE.match(txt):
            continue
        if (
            ln.rect.x > content_x0 + 20.0
            and ln.rect.right < detail_list.right - 56.0
            and abs(ln.rect.center[0] - mid_x) <= max(45.0, detail_list.width * 0.16)
            and _POPUP_DATE_BANNER_RE.match(txt)
            and not is_primary_or_highlight_text_box(
                image_1x, ln.rect, dark_min_bright=185, light_max_dark=105
            )
        ):
            banner_ys.append(ln.rect.center[1])
            continue
        filtered_lines.append(ln)

    ts_boxes = [ln for ln in filtered_lines if _is_right_ts(ln)]
    claimed_avatars: set[int] = set()
    header_specs: list[tuple[float, str | None, str | None, set[int]]] = []

    for ln in filtered_lines:
        if ln in ts_boxes:
            continue
        if (
            ln.rect.x <= content_x0 + 48.0
            and ln.rect.right >= ts_min_right
            and not is_primary_or_highlight_text_box(
                image_1x, ln.rect, dark_min_bright=195, light_max_dark=95
            )
        ):
            m_fused = _DETAIL_FUSED_HEADER_RE.match(" ".join(ln.text.strip().split()))
            if m_fused is not None:
                near_av = next(
                    (
                        av_i
                        for av_i, av in enumerate(avatars)
                        if av_i not in claimed_avatars and abs(av.y - ln.rect.y) <= 16.0
                    ),
                    None,
                )
                if near_av is not None:
                    claimed_avatars.add(near_av)
                hy = min(ln.rect.y, avatars[near_av].y) if near_av is not None else ln.rect.y
                header_specs.append(
                    (
                        hy,
                        m_fused.group("sender").strip() or "UNKNOWN",
                        _normalize_search_timestamp(m_fused.group("time")),
                        {id(ln)},
                    )
                )

    for ts_box in ts_boxes:
        ts_cy = ts_box.rect.center[1]
        row_left = [
            ln
            for ln in filtered_lines
            if ln is not ts_box
            and abs(ln.rect.center[1] - ts_cy) <= 8.5
            and ln.rect.right <= ts_box.rect.x + 2.0
        ]
        same_row_left = (
            row_left
            if row_left and min(b.rect.x for b in row_left) <= content_x0 + 48.0
            else []
        )
        near_av_idx: int | None = None
        best_av_d = 999.0
        for av_i, av in enumerate(avatars):
            if av_i in claimed_avatars:
                continue
            d = abs(av.y - ts_box.rect.y)
            if d <= 16.0 and d < best_av_d:
                best_av_d = d
                near_av_idx = av_i
        if near_av_idx is not None:
            claimed_avatars.add(near_av_idx)

        hdr_ids = {id(ts_box)}
        if same_row_left:
            same_row_left.sort(key=lambda b: b.rect.x)
            joined_sender = same_row_left[0].text.strip()
            prev_r = same_row_left[0].rect.right
            hdr_ids.add(id(same_row_left[0]))
            for extra in same_row_left[1:]:
                joined_sender = _wx_ax._join_adjacent_text(
                    joined_sender, extra.text.strip(), extra.rect.x - prev_r
                )
                prev_r = max(prev_r, extra.rect.right)
                hdr_ids.add(id(extra))
            sender_val: str | None = joined_sender or "UNKNOWN"
            hy = min(ts_box.rect.y, same_row_left[0].rect.y)
        else:
            sender_val = "UNKNOWN" if near_av_idx is not None else None
            hy = (
                min(ts_box.rect.y, avatars[near_av_idx].y)
                if near_av_idx is not None
                else ts_box.rect.y
            )
        header_specs.append(
            (hy, sender_val, _normalize_search_timestamp(ts_box.text), hdr_ids)
        )

    skipped_top_avatar_ys: list[float] = []
    skipped_bottom_avatar_ys: list[float] = []
    for av_i, av in enumerate(avatars):
        if av_i in claimed_avatars:
            continue
        if (
            not at_top
            and (ts_boxes or skipped_top_hdr_cys or filtered_lines)
            and av.y <= detail_list.y + 6.0
        ):
            skipped_top_avatar_ys.append(av.y)
            continue
        if (
            not at_bottom
            and (ts_boxes or not at_top or bottom_clip_cut_y <= detail_list.bottom)
            and (detail_list.bottom - av.y) <= 42.0
        ):
            skipped_bottom_avatar_ys.append(av.y)
            continue
        if any(abs(av.y - hs[0]) <= 18.0 for hs in header_specs):
            continue
        top_senders = [
            ln
            for ln in filtered_lines
            if abs(ln.rect.y - av.y) <= 10.0
            and ln.rect.x <= content_x0 + 36.0
            and not is_primary_or_highlight_text_box(
                image_1x, ln.rect, dark_min_bright=180, light_max_dark=110
            )
        ]
        hdr_ids = set()
        if top_senders:
            sb = min(top_senders, key=lambda b: b.rect.x)
            hdr_ids.add(id(sb))
            header_specs.append(
                (min(av.y, sb.rect.y), sb.text.strip() or "UNKNOWN", None, hdr_ids)
            )
        else:
            header_specs.append((av.y, "UNKNOWN", None, hdr_ids))

    if skipped_top_avatar_ys or skipped_top_hdr_cys:
        filtered_lines = [
            ln
            for ln in filtered_lines
            if not (
                not is_primary_or_highlight_text_box(
                    image_1x, ln.rect, dark_min_bright=180, light_max_dark=110
                )
                and (
                    any(abs(ln.rect.y - ay) <= 10.0 for ay in skipped_top_avatar_ys)
                    or any(
                        abs(ln.rect.center[1] - tcy) <= 8.5
                        for tcy in skipped_top_hdr_cys
                    )
                )
            )
        ]

    if skipped_bottom_avatar_ys:
        bottom_clip_cut_y = min(bottom_clip_cut_y, min(skipped_bottom_avatar_ys) - 2.0)

    if (
        not at_bottom
        and bottom_clip_cut_y <= detail_list.bottom
        and (
            any(hs[0] < bottom_clip_cut_y for hs in header_specs)
            or (
                not at_top
                and any(ln.rect.center[1] < bottom_clip_cut_y for ln in filtered_lines)
            )
        )
    ):
        header_specs = [hs for hs in header_specs if hs[0] < bottom_clip_cut_y]
        filtered_lines = [
            ln for ln in filtered_lines if ln.rect.center[1] < bottom_clip_cut_y
        ]

    header_specs.sort(key=lambda item: item[0])

    ts_rights = sorted(b.rect.right for b in ts_boxes)
    body_max_r = max((ln.rect.right for ln in filtered_lines), default=0.0)
    if ts_rights:
        body_right = min(
            detail_list.right - 16.0,
            max(ts_rights[len(ts_rights) // 2], body_max_r),
        )
    else:
        body_right = min(
            detail_list.right - 20.0,
            max(detail_list.right - 32.0, body_max_r),
        )
    body_right = max(content_x0 + 60.0, body_right)

    all_hdr_ids: set[int] = set()
    for _, _, _, h_ids in header_specs:
        all_hdr_ids.update(h_ids)

    if not header_specs:
        orphans = [ln for ln in filtered_lines if id(ln) not in all_hdr_ids]
        return (orphans if not at_top else [], [], body_right, False)

    first_hy = header_specs[0][0]
    leading_orphans = (
        [
            ln
            for ln in filtered_lines
            if id(ln) not in all_hdr_ids and ln.rect.center[1] < first_hy - 2.0
        ]
        if not at_top
        else []
    )

    cur_sender = initial_sender or "UNKNOWN"
    entries: list[_DetailRawEntry] = []

    for idx, (hy, raw_sender, raw_time, h_ids) in enumerate(header_specs):
        resolved_sender = (raw_sender if raw_sender is not None else cur_sender) or "UNKNOWN"
        cur_sender = resolved_sender
        is_last = idx + 1 == len(header_specs)
        next_hy = header_specs[idx + 1][0] if not is_last else detail_list.bottom
        line_y_hi = (next_hy - 2.0) if not is_last else (detail_list.bottom + 4.0)
        intervening_banners = [by for by in banner_ys if hy + 10.0 < by < next_hy]
        eff_y1 = min([next_hy, *(by - 8.0 for by in intervening_banners)])
        hdr_bottom = max(
            (ln.rect.bottom for ln in filtered_lines if id(ln) in h_ids),
            default=hy + 14.0,
        )
        body_y0 = max(hy + 10.0, hdr_bottom)
        body_lines = [
            ln
            for ln in filtered_lines
            if id(ln) not in all_hdr_ids
            and hy - 2.0 <= ln.rect.center[1] < line_y_hi
        ]
        if is_last and not at_bottom and not body_lines and (detail_list.bottom - hy) < 26.0:
            continue

        is_closed = (not is_last) or at_bottom or bool(intervening_banners)
        synth_rect = Rect(
            content_x0,
            body_y0,
            max(40.0, body_right - content_x0),
            max(20.0, eff_y1 - body_y0),
        )
        text, _ = unwrap_bubble_lines(body_lines, synth_rect, detail_list)
        if not text and is_closed and (eff_y1 - body_y0) >= 22.0:
            if _has_visual_media_block(image_1x, synth_rect, bg_rgb):
                text = NON_TEXT_MEDIA_PLACEHOLDER
        if not text and raw_time is None and not body_lines:
            continue

        entries.append(
            _DetailRawEntry(
                sender=resolved_sender,
                time=raw_time,
                header_y=hy,
                body_lines=body_lines,
                is_closed=is_closed,
                text=text,
            )
        )

    return (leading_orphans, entries, body_right, False)


def _double_click_guard_interval_s() -> float:
    try:
        sys_dci = float(AppKit.NSEvent.doubleClickInterval())
    except Exception:
        sys_dci = 0.50
    return min(0.85, max(0.55, sys_dci + 0.08))


class _LeftPaneSingleClicker:
    """
    Enforce left-pane coordinate fencing (`x < split_x - 12`, zero overlap with
    `right_pane` or `forbidden_enter_rect`) and monotonic anti-double-click spacing.
    """

    def __init__(self, click_fn: Callable[[float, float], None] | None = None) -> None:
        self._click_fn = click_fn
        self._last_click_t: float | None = None

    def click_left_row(
        self,
        snap: WindowSnapshot,
        layout: SearchMsgWindowLayout,
        local_pt: tuple[float, float],
    ) -> None:
        lx, ly = local_pt
        if (
            lx < 10.0
            or lx >= layout.split_x - 10.0
            or ly < layout.left_list.y + 4.0
            or ly > layout.left_list.bottom - 4.0
            or layout.right_pane.contains_point(lx, ly)
            or layout.forbidden_enter_rect.contains_point(lx, ly)
        ):
            raise SearchChatMessagesError(
                "search_window_unavailable",
                f"Refused unsafe SearchMsgWindow click outside left session list: ({lx:.1f}, {ly:.1f})",
            )

        min_gap = _double_click_guard_interval_s()
        now = time.monotonic()
        if self._last_click_t is not None:
            elapsed = now - self._last_click_t
            if elapsed < min_gap:
                time.sleep(min_gap - elapsed)

        sx, sy = snap.to_screen_point(lx, ly)
        fn = self._click_fn or _wx_ax.click_screen_point
        fn(sx, sy)
        self._last_click_t = time.monotonic()


def _find_matching_search_ax_window(
    pid: int,
    target_bounds: Rect,
    target_title: str,
) -> Any | None:
    """Locate the AXWindow for `SearchMsgWindow` while strictly excluding the main WeChat window."""
    try:
        app_ref = AXUIElementCreateApplication(pid)
        ax_wins = _wx_ax.ax_get(app_ref, kAXWindowsAttribute) or []
        best_ax: Any | None = None
        best_key: tuple[int, float] = (9, 9999.0)
        title_matches: list[Any] = []
        want_title = target_title.strip()
        for ax_win in ax_wins:
            ax_title = str(_wx_ax.ax_get(ax_win, kAXTitleAttribute) or "").strip()
            if (
                ax_title in MAIN_WINDOW_TITLES
                or is_per_chat_search_window_title(ax_title)
                or (
                    ax_title
                    and not is_search_msg_window_title(ax_title, case_insensitive=True)
                    and (not want_title or ax_title != want_title)
                )
            ):
                continue
            pos = _wx_ax.axvalue_to_point(_wx_ax.ax_get(ax_win, kAXPositionAttribute))
            size = _wx_ax.axvalue_to_size(_wx_ax.ax_get(ax_win, kAXSizeAttribute))
            if pos is not None and size is not None:
                dist = (
                    abs(pos[0] - target_bounds.x)
                    + abs(pos[1] - target_bounds.y)
                    + abs(size[0] - target_bounds.width)
                    + abs(size[1] - target_bounds.height)
                )
                if dist <= 48.0:
                    mismatch = 0 if (want_title and ax_title == want_title) else 1
                    cand_key = (mismatch, dist)
                    if cand_key < best_key:
                        best_key = cand_key
                        best_ax = ax_win
            elif want_title and ax_title == want_title:
                title_matches.append(ax_win)
        if best_ax is not None:
            return best_ax
        if len(title_matches) == 1:
            return title_matches[0]
    except Exception:
        return None
    return None


def close_owned_search_msg_window(pid: int, search_wid: int, main_wid: int) -> None:
    """
    Close an owned `SearchMsgWindow` (`search_wid != main_wid`) via 3-stage escalation:
    (1) focus-independent `AXCloseButton` `AXPress`,
    (2) unoccluded title-bar focus + `Escape`, then unoccluded traffic-light close button,
    (3) verified-frontmost `Cmd+W` (never sent if `search_wid` is not frontmost).
    """
    if search_wid == main_wid:
        return

    def _get_live() -> dict[str, Any] | None:
        for w in _wx_vis.list_wechat_windows(pid):
            if w["window_id"] == search_wid:
                return w
        return None

    def _gone() -> bool | None:
        return True if _get_live() is None else None

    live = _get_live()
    if live is None:
        return

    # Stage 1: focus-independent AXCloseButton AXPress (immune to XSearchField IME focus)
    ax_win = _find_matching_search_ax_window(
        pid,
        live["bounds"],
        str(live.get("title") or ""),
    )
    if ax_win is not None:
        try:
            close_btn = _wx_ax.ax_get(ax_win, kAXCloseButtonAttribute)
            if close_btn is not None:
                AXUIElementPerformAction(close_btn, kAXPressAction)
                if _wx_ax.poll_until(_gone, timeout=0.45, interval=0.06, sleep_first=True):
                    return
        except Exception:
            pass

    # Stage 2: click unoccluded title bar + Escape when frontmost, then traffic-light red button
    wins2 = _wx_vis.list_wechat_windows(pid)
    live = next((w for w in wins2 if w["window_id"] == search_wid), None)
    if live is None:
        return
    b2: Rect = live["bounds"]
    if _is_point_unoccluded_for_window(wins2, search_wid, b2.center[0], b2.y + 14.0):
        _wx_ax.click_screen_point(b2.center[0], b2.y + 14.0)
        time.sleep(0.06)
    cur_wins = _wx_vis.list_wechat_windows(pid)
    if cur_wins and cur_wins[0]["window_id"] == search_wid:
        _wx_ax.press_escape()
        if _wx_ax.poll_until(_gone, timeout=0.45, interval=0.06, sleep_first=True):
            return

    wins3 = _wx_vis.list_wechat_windows(pid)
    live = next((w for w in wins3 if w["window_id"] == search_wid), None)
    if live is None:
        return
    b3: Rect = live["bounds"]
    if wins3 and wins3[0]["window_id"] == search_wid and _is_point_unoccluded_for_window(
        wins3, search_wid, b3.x + 14.0, b3.y + 14.0
    ):
        _wx_ax.click_screen_point(b3.x + 14.0, b3.y + 14.0)
        if _wx_ax.poll_until(_gone, timeout=0.40, interval=0.06, sleep_first=True):
            return

    # Stage 3: verified-frontmost Cmd+W fallback
    wins4 = _wx_vis.list_wechat_windows(pid)
    live = next((w for w in wins4 if w["window_id"] == search_wid), None)
    if live is not None:
        b4: Rect = live["bounds"]
        if _is_point_unoccluded_for_window(wins4, search_wid, b4.center[0], b4.y + 14.0):
            _wx_ax.click_screen_point(b4.center[0], b4.y + 14.0)
            time.sleep(0.08)
        cur_wins = _wx_vis.list_wechat_windows(pid)
        if (
            cur_wins
            and cur_wins[0]["window_id"] == search_wid
            and cur_wins[0]["window_id"] != main_wid
        ):
            _wx_ax.send_key_with_modifiers(_wx_ax.KEY_W, Quartz.kCGEventFlagMaskCommand)
            _wx_ax.poll_until(_gone, timeout=0.40, interval=0.06, sleep_first=True)


def _find_chat_history_trigger_in_entries(
    entries: list[_wx_ax.SearchEntry],
    default_section: str | None,
    preferred_chat_name: str | None,
) -> tuple[_wx_ax.ScreenTarget | None, bool, bool]:
    """
    Inspect parsed `Cmd+F` popover entries and return
    `(safe_chat_history_click_target, saw_chat_history_section, saw_post_history_section)`.

    Strictly restricts `safe_chat_history_click_target` to entries classified under
    canonical `"Chat History"` (either a result row or `"View All"` / `"Show All"`),
    guaranteeing zero clicks on `"Contacts"`, `"Group Chats"`, or `"Internet search results"`.
    """
    headers = _wx_ax._build_section_headers(entries)
    saw_chat_history = (
        "Chat History" in headers
        or _wx_ax._canonical_search_section(default_section) == "Chat History"
    )
    post_sections = frozenset(
        {
            "Chat Files",
            "Files",
            "Favorites",
            "Official Accounts",
            "Subscriptions",
            "Service Accounts",
            "Channels",
            "Moments",
            "Articles",
            "Mini Programs",
            "More",
        }
    )
    saw_post = any(sec in headers for sec in post_sections)

    preferred_multi_hit_target: _wx_ax.ScreenTarget | None = None
    first_multi_hit_target: _wx_ax.ScreenTarget | None = None
    preferred_target: _wx_ax.ScreenTarget | None = None
    first_row_target: _wx_ax.ScreenTarget | None = None
    view_all_target: _wx_ax.ScreenTarget | None = None

    hist_entries: list[_wx_ax.SearchEntry] = []
    count_rows: list[tuple[float, int]] = []
    for entry in entries:
        if entry.is_header:
            continue
        sec = _wx_ax._classify_section(entry, headers, default_section=default_section)
        if sec != "Chat History":
            continue
        saw_chat_history = True
        hist_entries.append(entry)
        m_cnt = _RELATED_MSG_COUNT_RE.match(entry.text.strip())
        if m_cnt is not None:
            count_rows.append((entry.y, int(m_cnt.group(1) or m_cnt.group(2))))

    for entry in hist_entries:
        txt = entry.text.strip()
        if entry.is_view_all or _wx_ax.is_view_all_text(txt):
            if view_all_target is None:
                view_all_target = entry.element
            continue
        if (
            _RELATED_MSG_COUNT_RE.match(txt)
            or _NO_RESULTS_RE.match(txt)
            or _DETAIL_TIMESTAMP_RE.match(txt)
        ):
            continue
        is_multi_hit = entry.is_multi_hit or any(
            cnt_val >= 2 and 12.0 <= (cy - entry.y) <= 68.0
            for cy, cnt_val in count_rows
        )
        if is_multi_hit and first_multi_hit_target is None:
            first_multi_hit_target = entry.element
        if first_row_target is None:
            first_row_target = entry.element
        if (
            preferred_chat_name is not None
            and is_matching_search_chat_name(
                txt, preferred_chat_name, allow_elided_prefix=True
            )
        ):
            if is_multi_hit and preferred_multi_hit_target is None:
                preferred_multi_hit_target = entry.element
            if preferred_target is None:
                preferred_target = entry.element

    # Prefer `View All(...)` (and `>=2`-hit rows with an `N related messages` subtitle)
    # over 1-hit snippet rows, because clicking a 1-hit row in WeChat 4.2's Cmd+F popover
    # jumps the main chat window directly instead of opening `SearchMsgWindow`.
    chosen = (
        view_all_target
        or preferred_multi_hit_target
        or first_multi_hit_target
        or preferred_target
        or first_row_target
    )
    return (chosen, saw_chat_history, saw_post)


def _locate_and_click_chat_history_in_popup(
    pid: int,
    main_bounds: Rect,
    preferred_chat_name: str | None,
) -> bool:
    """
    Scan the open `Cmd+F` search popover for `"Chat History"` without ever clicking
    non-`"Chat History"` rows. Returns `True` if a safe `"Chat History"` trigger was
    clicked, or `False` when `query` has zero chat-history hits.
    """
    popup = _wx_ax.poll_until(
        lambda: _wx_ax._find_search_results_popup(pid, main_bounds),
        timeout=2.2,
        interval=0.10,
    )
    if popup is None:
        _wx_ax._check_search_focus(pid)
        # Check whether a short "No results found" popover (<85pt) is open.
        short_popup = _wx_ax._find_search_results_popup(
            pid, main_bounds, include_short_dropdown=True
        )
        if short_popup is not None:
            try:
                short_snap = _wx_vis.capture_window(short_popup)
            except RuntimeError as exc:
                if find_wechat_operation_error(exc) is not None:
                    raise
                _wx_ax._check_search_focus(pid)
            else:
                short_boxes = _wx_vis.ocr_region(short_snap)
                if any(
                    _NO_RESULTS_RE.match(" ".join(b.text.strip().split()))
                    for b in short_boxes
                    if b.text.strip()
                ):
                    return False
        raise SearchChatMessagesError(
            "search_window_unavailable",
            "Could not open WeChat global search popover (Cmd+F)",
        )

    seen_sections: list[str] = []
    prev_bottom_sec: str | None = None
    last_sig: tuple[tuple[str, float], ...] | None = None
    stable = 0
    fts_rechecked = False
    deferred_bottom_target = False

    for step in range(12):
        popup, psnap = _wx_ax._read_search_popup(
            pid, main_bounds, _wx_vis.capture_window
        )
        center = _wx_ax.get_list_center(popup)
        raw_boxes = _wx_vis.ocr_region(psnap)
        if any(
            _NO_RESULTS_RE.match(" ".join(b.text.strip().split()))
            for b in raw_boxes
            if b.text.strip()
        ):
            return False

        entries = _wx_ax.extract_search_entries_from_popup(
            psnap, ocr_boxes=raw_boxes
        )
        top_sec, bottom_sec = _wx_ax._resolve_frame_sections(
            entries, seen_sections, prev_bottom_sec
        )
        logger.debug(
            "Search Cmd+F step=%d popup=%s entries=%s",
            step,
            popup["bounds"],
            [(e.text, e.is_header, e.is_view_all, round(e.y, 1)) for e in entries],
        )
        target, saw_hist, saw_post = _find_chat_history_trigger_in_entries(
            entries,
            default_section=top_sec,
            preferred_chat_name=preferred_chat_name,
        )
        if target is not None:
            is_guaranteed_window_opener = (
                _wx_ax.is_view_all_text(target.text)
                or any(
                    e.element is target and e.is_multi_hit
                    for e in entries
                )
                or any(
                    not e.is_header
                    and (m_c := _RELATED_MSG_COUNT_RE.match(e.text.strip())) is not None
                    and int(m_c.group(1) or m_c.group(2)) >= 2
                    and 12.0 <= (e.y - target.local_rect.y) <= 68.0
                    for e in entries
                )
            )
            bottom_may_be_clipped = bool(entries) and (
                entries[-1].y >= (popup["bounds"].height - 95.0)
            )
            if (
                is_guaranteed_window_opener
                or saw_post
                or not bottom_may_be_clipped
                or stable >= 1
                or deferred_bottom_target
            ):
                logger.info(
                    "Clicking Cmd+F Chat History trigger %r at (%.1f, %.1f)",
                    target.text,
                    target.screen_x,
                    target.screen_y,
                )
                _wx_ax.click_element_center(target)
                return True
            deferred_bottom_target = True

        if deferred_bottom_target and target is None:
            _wx_ax.scroll_popup_up(popup, center=center)
            popup, psnap_up = _wx_ax._read_search_popup(
                pid, main_bounds, _wx_vis.capture_window
            )
            up_boxes = _wx_vis.ocr_region(psnap_up)
            up_entries = _wx_ax.extract_search_entries_from_popup(
                psnap_up, ocr_boxes=up_boxes
            )
            up_target, _, _ = _find_chat_history_trigger_in_entries(
                up_entries,
                default_section="Chat History"
                if "Chat History" not in _wx_ax._build_section_headers(up_entries)
                else None,
                preferred_chat_name=preferred_chat_name,
            )
            if up_target is not None:
                logger.info(
                    "Clicking Cmd+F Chat History trigger %r after upward recovery at (%.1f, %.1f)",
                    up_target.text,
                    up_target.screen_x,
                    up_target.screen_y,
                )
                _wx_ax.click_element_center(up_target)
                return True

        # Give async SQLite FTS5 (`message_fts.db`) one extra settle beat before concluding 0 hits.
        if (not entries or (saw_post and not saw_hist)) and not fts_rechecked:
            fts_rechecked = True
            time.sleep(0.25)
            continue

        if saw_post and not saw_hist:
            return False

        if not entries:
            return False

        sig = tuple((e.text, round(e.y, 0)) for e in entries[-4:])
        if sig == last_sig:
            stable += 1
            if stable >= 2:
                if not fts_rechecked:
                    fts_rechecked = True
                    time.sleep(0.22)
                    continue
                return False
        else:
            last_sig = sig
            stable = 0

        prev_bottom_sec = bottom_sec
        _wx_ax.scroll_popup_down(popup, center=center)

    return False


def verify_chat_exists_zero_click(
    chat_name: str,
) -> tuple[str | None, dict[str, list[str]]]:
    """
    Verify whether `chat_name` exists in WeChat WITHOUT clicking any chat row or
    clearing any unread badge, returning `(resolved_chat_name_or_none, candidates)`.
    """
    cleaned = chat_name.strip()
    empty_candidates: dict[str, list[str]] = {"contacts": [], "group_chats": []}
    if not cleaned:
        return None, empty_candidates
    if is_sidebar_aggregator_name(cleaned):
        err_code, err_msg = format_non_chat_folder_error(cleaned)
        raise SearchChatMessagesError(err_code, err_msg, {"chat_name": cleaned})

    ok_reuse, reused_chat = _wx_ax.can_reuse_open_chat(cleaned)
    if ok_reuse and reused_chat is not None:
        return reused_chat, empty_candidates

    try:
        recent = _wx_ax.inspect_recent_chats(limit=None, unread_only=False)
        recent_names = [
            str(row.get("chat_name") or "").strip()
            for row in recent.get("recent_chats", [])
            if str(row.get("chat_name") or "").strip()
        ]
        for r_name in recent_names:
            if is_matching_search_chat_name(r_name, cleaned, allow_elided_prefix=False):
                return canonicalize_chat_title(r_name, requested_name=cleaned) or r_name, empty_candidates
        fuzzy_recent = [
            r_name
            for r_name in recent_names
            if is_matching_search_chat_name(
                r_name, cleaned, allow_elided_prefix=True
            )
        ]
        if len(fuzzy_recent) == 1:
            return canonicalize_chat_title(fuzzy_recent[0], requested_name=cleaned) or fuzzy_recent[0], empty_candidates
    except Exception as exc:
        if find_wechat_operation_error(exc) is not None:
            raise
        logger.debug("Zero-click sidebar check skipped during chat verification: %s", exc)

    if cleaned.casefold() in _wx_ax.FILE_TRANSFER_NAMES:
        return cleaned, empty_candidates

    aggregated_contacts: list[str] = []
    aggregated_groups: list[str] = []
    seen_c_stems: set[str] = set()
    seen_g_stems: set[str] = set()
    saw_ambiguous = False

    def _merge_candidates(
        entries: list[_wx_ax.SearchEntry], default_sec: str | None
    ) -> None:
        _wx_ax._merge_search_candidates_dedup(
            entries,
            default_sec,
            aggregated_contacts,
            aggregated_groups,
            seen_c_stems,
            seen_g_stems,
        )

    def _scan_once(query_txt: str, req_ev: bool) -> str | None:
        nonlocal saw_ambiguous
        _wx_ax.focus_and_type_search(query_txt)
        search_list = _wx_ax.get_search_list(timeout=2.0)
        seen_sections: list[str] = []
        prev_bottom_sec: str | None = None
        expanded_sections: set[str] = set()
        last_sig: tuple[tuple[str, float], ...] | None = None
        stable = 0
        center = _wx_ax.get_list_center(search_list)

        for _ in range(16):
            check_cancelled()
            entries = _wx_ax._collect_search_entries(search_list)
            if not entries:
                break
            top_sec, bottom_sec = _wx_ax._resolve_frame_sections(
                entries, seen_sections, prev_bottom_sec
            )
            _merge_candidates(entries, top_sec)

            p12_el, p12_amb = _wx_ax._find_exact_match_in_entries_with_status(
                entries,
                cleaned,
                default_section=top_sec,
                expected_kind=None,
                allow_most_used_fallback=True,
                allow_fuzzy_stems=False,
                require_emoji_evidence=req_ev,
            )
            if p12_el is not None:
                return _wx_ax._resolved_element_title(p12_el, cleaned)

            expanded_now = False
            for sec in ("Contacts", "Group Chats"):
                if sec not in expanded_sections and _wx_ax._expand_section_in_entries(
                    entries, sec, default_section=top_sec
                ):
                    expanded_sections.add(sec)
                    expanded_now = True
                    search_list = _wx_ax.get_search_list(timeout=1.5)
                    center = _wx_ax.get_list_center(search_list)
                    break
            if expanded_now:
                last_sig = None
                stable = 0
                continue
            if p12_amb:
                saw_ambiguous = True
                return None

            matched_el, amb_now = _wx_ax._find_exact_match_in_entries_with_status(
                entries,
                cleaned,
                default_section=top_sec,
                expected_kind=None,
                allow_most_used_fallback=True,
                allow_fuzzy_stems=True,
                require_emoji_evidence=req_ev,
            )
            if amb_now:
                saw_ambiguous = True
                return None
            if matched_el is not None:
                return _wx_ax._resolved_element_title(matched_el, cleaned)

            headers = _wx_ax._build_section_headers(entries)
            if "Chat History" in headers or "Internet search results" in headers:
                break

            sig = tuple((e.text, round(e.y, 0)) for e in entries[-4:])
            if sig == last_sig:
                stable += 1
                if stable >= 2:
                    break
            else:
                last_sig = sig
                stable = 0

            prev_bottom_sec = bottom_sec
            _wx_ax.scroll_popup_down(search_list, center=center)
        return None

    search_pid = _wx_ax._get_running_wechat_pid(required=False)
    with require_foreground_session(
        search_pid,
        reason="verify_chat_global_search",
        extra={"chat_name": cleaned},
    ):
        try:
            if search_pid is not None:
                try:
                    main_w = _wx_vis.find_main_wechat_window(search_pid)
                    ensure_main_window_frontmost(
                        search_pid,
                        int(main_w["window_id"]),
                        main_w["bounds"],
                        str(main_w.get("title") or "Weixin"),
                    )
                except Exception as exc:
                    if find_wechat_operation_error(exc) is not None:
                        raise
            init_qs = build_search_queries_for_chat_name(
                cleaned, zero_candidates_on_first=False
            )
            q0 = init_qs[0][0] if init_qs else _wx_ax.search_query_for_chat_name(cleaned)
            found = _scan_once(q0, False)
            if found is not None:
                return found, {
                    "contacts": aggregated_contacts[:15],
                    "group_chats": aggregated_groups[:15],
                }
            if not saw_ambiguous:
                zero_first = not (aggregated_contacts or aggregated_groups)
                for fb_q, req_ev in build_search_queries_for_chat_name(
                    cleaned, zero_candidates_on_first=zero_first
                )[1:]:
                    _wx_ax.dismiss_search_popup_if_open()
                    time.sleep(0.10)
                    found = _scan_once(fb_q, req_ev)
                    if found is not None:
                        return found, {
                            "contacts": aggregated_contacts[:15],
                            "group_chats": aggregated_groups[:15],
                        }
                    if saw_ambiguous:
                        break
        except Exception as exc:
            if find_structured_runtime_error(exc) is not None:
                raise
            logger.debug("Zero-click Cmd+F verification encountered error: %s", exc)
        finally:
            _wx_ax.dismiss_search_popup_if_open()

    if saw_ambiguous:
        raise SearchChatMessagesError(
            "ambiguous_chat_match",
            (
                f"Multiple chats match {cleaned!r} after stripping emoji/OCR noise; "
                "pass a more distinctive remark or full Unicode emoji name."
            ),
            {
                "chat_name": cleaned,
                "candidates": {
                    "contacts": aggregated_contacts[:15],
                    "group_chats": aggregated_groups[:15],
                },
            },
        )

    return None, {
        "contacts": aggregated_contacts[:15],
        "group_chats": aggregated_groups[:15],
    }


def _wait_for_search_msg_window(
    pid: int,
    main_wid: int,
    pre_wids: set[int],
    pre_search_state: dict[int, tuple[int, bytes]],
    pre_main_z: int,
    timeout: float = 3.0,
) -> tuple[dict[str, Any], WindowSnapshot, bool]:
    """
    Poll for WeChat's standalone `SearchMsgWindow` (`layer == 0`), returning
    `(window_info, snapshot, owned_by_us)`.
    """
    start_t = time.monotonic()
    ticks = {"n": 0}

    def _probe() -> tuple[dict[str, Any], WindowSnapshot, bool] | None:
        ticks["n"] += 1
        wins = _wx_vis.list_wechat_windows(pid)

        # Priority 1: newly created layer-0 `SearchMsgWindow` (`owned_by_us = True`).
        for w in wins:
            wid = w["window_id"]
            if wid in pre_wids or wid == main_wid:
                continue
            if w["bounds"].width < 460.0 or w["bounds"].height < 320.0:
                continue
            w_title = str(w.get("title") or "").strip()
            if is_per_chat_search_window_title(w_title):
                continue
            try:
                snap = _wx_vis.capture_window(w)
            except RuntimeError as exc:
                if find_wechat_operation_error(exc) is not None:
                    raise
                continue
            if is_search_msg_window_title(w_title):
                return (w, snap, True)
            top_boxes = _wx_vis.ocr_region(
                snap, Rect(0.0, 0.0, float(snap.image_1x.width), 56.0)
            )
            if any(
                is_search_msg_window_title(b.text, case_insensitive=True)
                for b in top_boxes
                if b.text.strip()
            ):
                return (w, snap, True)

        # Priority 2: pre-existing singleton `GlobalSearchMsgWindow` refreshed & ordered above main window (`owned_by_us = False`).
        elapsed = time.monotonic() - start_t
        if pre_search_state and (elapsed >= 0.24 or ticks["n"] >= 3):
            cur_main_z = next(
                (i for i, w in enumerate(wins) if w["window_id"] == main_wid),
                len(wins),
            )
            for z_idx, w in enumerate(wins):
                wid = w["window_id"]
                if wid not in pre_search_state:
                    continue
                _old_z, old_sig = pre_search_state[wid]
                try:
                    snap = _wx_vis.capture_window(w)
                except RuntimeError as exc:
                    if find_wechat_operation_error(exc) is not None:
                        raise
                    continue
                full_r = Rect(
                    0.0, 0.0, float(snap.image_1x.width), float(snap.image_1x.height)
                )
                new_sig = compute_region_signature(snap.image_1x, full_r, grid_size=(48, 48))
                sig_changed = bool(old_sig) and not signatures_match(
                    new_sig, old_sig, max_mean_diff=0.05, max_channel_diff=12
                )
                if z_idx < cur_main_z:
                    return (w, snap, False)
                if sig_changed:
                    _raise_window_by_id(pid, w)
                    wins_after = _wx_vis.list_wechat_windows(pid)
                    new_main_z = next(
                        (i for i, x in enumerate(wins_after) if x["window_id"] == main_wid),
                        len(wins_after),
                    )
                    new_z = next(
                        (i for i, x in enumerate(wins_after) if x["window_id"] == wid),
                        len(wins_after),
                    )
                    if new_z < new_main_z:
                        return (w, snap, False)

        return None

    found = _wx_ax.poll_until(_probe, timeout=timeout, interval=0.08, sleep_first=True)
    if found is None:
        raise SearchChatMessagesError(
            "search_window_unavailable",
            "Timed out waiting for WeChat 'Search chat history' window to open",
        )
    win_info, snap, owned = found
    if owned:
        # Allow tiling window managers (such as AeroSpace) one settle beat to finalize window geometry.
        time.sleep(0.12)
        refreshed = next(
            (
                w
                for w in _wx_vis.list_wechat_windows(pid)
                if int(w["window_id"]) == int(win_info["window_id"])
            ),
            None,
        )
        if refreshed is not None:
            win_info = refreshed
            snap = _wx_vis.capture_window(refreshed)
    return (win_info, snap, owned)


def _collect_right_pane_messages(
    pid: int,
    search_wid: int,
    initial_snap: WindowSnapshot,
    layout: SearchMsgWindowLayout,
    chat_label: str,
    needed_count: int,
    upward_sign: int,
    *,
    allow_scroll: bool,
    max_scrolls: int = MAX_SEARCH_DETAIL_SCROLLS,
    truncated_out: list[bool] | None = None,
) -> tuple[WindowSnapshot, SearchMsgWindowLayout, int | None, list[dict[str, Any]], bool]:
    """
    Extract up to `needed_count` newest-first matched messages from `SearchMsgWindow`'s
    right `SearchMsgDetailView` pane without clicking anywhere in the right pane.

    Returns `(latest_snap, latest_layout, header_total_matches, message_dicts, has_more_in_chat)`.
    """
    if truncated_out is not None:
        truncated_out.clear()
        truncated_out.append(False)
    snap = initial_snap
    cur_layout = layout
    hdr_boxes = _wx_vis.ocr_region(snap, cur_layout.right_header)
    cur_layout = detect_search_msg_window_layout(snap.image_1x, header_boxes=hdr_boxes)
    total_matches = parse_search_detail_header_count(hdr_boxes)
    if total_matches == 0:
        return (snap, cur_layout, 0, [], False)

    live_up = _wx_ax._CACHED_UPWARD_SCROLL_SIGN
    eff_up_sign = (
        live_up
        if live_up in (1, -1)
        else (upward_sign if upward_sign in (1, -1) else 1)
    )
    downward_sign = -eff_up_sign
    polarity_probed = live_up in (1, -1)

    collected: list[ForwardedSubMessage] = []
    last_size = snap.image_1x.size
    last_sig: bytes | None = None
    prev_profile: list[Any] | None = None
    cached_image_1x: Image.Image | None = None
    cached_boxes: list[OCRTextBox] = []
    cached_area = cur_layout.right_list
    cached_initial_sender = "UNKNOWN"
    cached_at_top = True
    last_entry_open = False
    last_open_raw: _DetailRawEntry | None = None
    last_sender = "UNKNOWN"
    moved_any = False
    unchanged = 0
    scrolls = 0
    hit_bottom = False

    while True:
        check_cancelled()
        detail_area = cur_layout.right_list
        cur_sig = compute_region_signature(
            snap.image_1x,
            detail_area,
            grid_size=(80, 80),
            insets=(10, 6, 24, 6),
        )
        same_frame = signatures_match(cur_sig, last_sig)
        if same_frame:
            unchanged += 1
            cur_profile = prev_profile
        else:
            unchanged = 0
            cur_profile = compute_row_profile(snap.image_1x, detail_area)
            if last_sig is not None:
                moved_any = True

        at_bottom = same_frame and (not moved_any or unchanged >= 2)
        if not allow_scroll:
            at_bottom = True
        at_top_frame = scrolls == 0 and not moved_any

        if last_sig is None or not same_frame:
            cached_boxes = _wx_vis.ocr_region(snap, detail_area)
            cached_image_1x = snap.image_1x
            cached_area = detail_area
            cached_initial_sender = last_sender
            cached_at_top = at_top_frame

            orphans, raw_entries, body_right, is_empty = parse_search_detail_entries(
                snap.image_1x,
                detail_area,
                cached_boxes,
                initial_sender=last_sender,
                at_top=at_top_frame,
                at_bottom=at_bottom,
            )
            if (
                scrolls == 0
                and not moved_any
                and not collected
                and not raw_entries
                and not orphans
                and not is_empty
            ):
                def _probe_initial_detail_paint() -> (
                    tuple[
                        WindowSnapshot,
                        SearchMsgWindowLayout,
                        list[OCRTextBox],
                        list[OCRTextBox],
                        list[_DetailRawEntry],
                        float,
                        bool,
                    ]
                    | None
                ):
                    live_init = next(
                        (
                            w
                            for w in _wx_vis.list_wechat_windows(pid)
                            if int(w["window_id"]) == int(search_wid)
                        ),
                        None,
                    )
                    if live_init is None:
                        return None
                    cand_s = _wx_vis.capture_window(live_init)
                    cand_lay = (
                        cur_layout
                        if cand_s.image_1x.size == last_size
                        else detect_search_msg_window_layout(cand_s.image_1x)
                    )
                    cand_b = _wx_vis.ocr_region(cand_s, cand_lay.right_list)
                    c_orph, c_ent, c_br, c_emp = parse_search_detail_entries(
                        cand_s.image_1x,
                        cand_lay.right_list,
                        cand_b,
                        initial_sender=last_sender,
                        at_top=True,
                        at_bottom=at_bottom,
                    )
                    if c_emp or c_ent or c_orph:
                        return (cand_s, cand_lay, cand_b, c_orph, c_ent, c_br, c_emp)
                    return None

                painted_init = _wx_ax.poll_until(
                    _probe_initial_detail_paint,
                    timeout=1.0,
                    interval=0.08,
                    sleep_first=True,
                )
                if painted_init is not None:
                    (
                        snap,
                        cur_layout,
                        cached_boxes,
                        orphans,
                        raw_entries,
                        body_right,
                        is_empty,
                    ) = painted_init
                    detail_area = cur_layout.right_list
                    last_size = snap.image_1x.size
                    cur_sig = compute_region_signature(
                        snap.image_1x,
                        detail_area,
                        grid_size=(80, 80),
                        insets=(10, 6, 24, 6),
                    )
                    cur_profile = compute_row_profile(snap.image_1x, detail_area)
                    cached_image_1x = snap.image_1x
                    cached_area = detail_area
                    if total_matches is None:
                        hdr_boxes = _wx_vis.ocr_region(snap, cur_layout.right_header)
                        total_matches = parse_search_detail_header_count(hdr_boxes)

            if is_empty and not collected:
                return (snap, cur_layout, 0, [], False)
            if (
                scrolls == 0
                and not moved_any
                and not collected
                and not raw_entries
                and not orphans
            ):
                return (snap, cur_layout, total_matches, [], False)

            frame_subs = [
                ForwardedSubMessage(sender=e.sender, time=e.time, text=e.text)
                for e in raw_entries
            ]

            if (
                orphans
                and collected
                and last_entry_open
                and last_open_raw is not None
            ):
                header_still_visible = any(
                    _sub_messages_match(collected[-1], sub) for sub in frame_subs
                )
                if not header_still_visible:
                    prev_tail = (
                        last_open_raw.body_lines[-1]
                        if last_open_raw.body_lines
                        else None
                    )
                    cand_joined = _join_continuation_text(
                        "", orphans, detail_area, body_right
                    )
                    cand_compact = re.sub(r"\s+", "", cand_joined)
                    from_earlier = bool(cand_compact) and any(
                        cand_compact in re.sub(r"\s+", "", prev_m.text)
                        for prev_m in collected[:-1]
                    )
                    if not from_earlier:
                        collected[-1].text = _join_continuation_text(
                            collected[-1].text,
                            orphans,
                            detail_area,
                            body_right,
                            prev_tail_box=prev_tail,
                        )
                        if not frame_subs:
                            last_open_raw.body_lines = list(orphans)

            if frame_subs:
                collected, _ = merge_newer_forwarded_messages(collected, frame_subs)
                last_raw = raw_entries[-1]
                last_entry_open = not last_raw.is_closed
                last_open_raw = last_raw if last_entry_open else None
                last_sender = last_raw.sender
        elif at_bottom and cached_image_1x is not None:
            _, bottom_entries, _, _ = parse_search_detail_entries(
                cached_image_1x,
                cached_area,
                cached_boxes,
                initial_sender=cached_initial_sender,
                at_top=cached_at_top,
                at_bottom=True,
            )
            if bottom_entries:
                bottom_subs = [
                    ForwardedSubMessage(sender=e.sender, time=e.time, text=e.text)
                    for e in bottom_entries
                ]
                collected, _ = merge_newer_forwarded_messages(collected, bottom_subs)
            last_entry_open = False

        if (
            total_matches is not None
            and len(collected) >= total_matches
            and not (last_entry_open and allow_scroll)
        ):
            hit_bottom = True
            break
        if len(collected) >= needed_count and not (
            last_entry_open and len(collected) == needed_count and allow_scroll
        ):
            break
        if not allow_scroll:
            break
        if same_frame and (not moved_any or unchanged >= 2):
            hit_bottom = True
            break
        if scrolls >= max_scrolls:
            break

        check_cancelled()
        last_sig = cur_sig
        prev_profile = cur_profile

        step_px = _compute_popup_step_px(detail_area)
        step_units = _wx_ax.compute_scroll_lines(step_px, min_lines=1, max_lines=64)
        # Safe hover point inside the left-middle of `right_list` (never over `Enter`).
        scroll_local_x = detail_area.x + min(
            max(48.0, detail_area.width * 0.45),
            max(48.0, detail_area.width - 64.0),
        )
        scroll_local_y = detail_area.center[1]
        scroll_pt = snap.to_screen_point(scroll_local_x, scroll_local_y)
        _wx_ax.post_scroll(scroll_pt, downward_sign * step_units)
        time.sleep(0.18)
        scrolls += 1
        report_progress(
            float(min(len(collected), needed_count)),
            float(needed_count),
            f"Scanning search results for {chat_label!r} ({len(collected)}/{needed_count} matches, {scrolls} screens)...",
        )

        live = next(
            (w for w in _wx_vis.list_wechat_windows(pid) if w["window_id"] == search_wid),
            None,
        )
        if live is None:
            break
        snap = _wx_vis.capture_window(live)

        if (
            not polarity_probed
            and scrolls == 1
            and not moved_any
            and cached_boxes
            and max(b.rect.bottom for b in cached_boxes) >= detail_area.bottom - 56.0
        ):
            polarity_probed = True
            probe_sig = compute_region_signature(
                snap.image_1x,
                detail_area,
                grid_size=(80, 80),
                insets=(10, 6, 24, 6),
            )
            if signatures_match(probe_sig, last_sig):
                _wx_ax.post_scroll(scroll_pt, -downward_sign * step_units)
                time.sleep(0.18)
                live2 = next(
                    (
                        w
                        for w in _wx_vis.list_wechat_windows(pid)
                        if w["window_id"] == search_wid
                    ),
                    None,
                )
                if live2 is not None:
                    snap2 = _wx_vis.capture_window(live2)
                    prof2 = compute_row_profile(snap2.image_1x, detail_area)
                    dy_alt = (
                        estimate_vertical_shift(
                            cur_profile, prof2, max_shift_ratio=0.72
                        )
                        if cur_profile is not None
                        else 0
                    )
                    if dy_alt < -2:
                        downward_sign = -downward_sign
                        _wx_ax._CACHED_UPWARD_SCROLL_SIGN = -downward_sign
                        snap = snap2

        if snap.image_1x.size != last_size:
            last_size = snap.image_1x.size
            cur_layout = detect_search_msg_window_layout(snap.image_1x)
            cached_boxes = []

    cap_limit = (
        min(needed_count, total_matches)
        if total_matches is not None
        else needed_count
    )
    was_truncated = bool(
        allow_scroll and not hit_bottom and len(collected) < cap_limit
    )
    if truncated_out is not None:
        truncated_out.clear()
        truncated_out.append(was_truncated)
    sliced = collected[:cap_limit]
    if len(collected) > cap_limit:
        has_more_in_chat = True
    elif hit_bottom:
        has_more_in_chat = False
    elif total_matches is not None:
        has_more_in_chat = total_matches > len(sliced)
    else:
        has_more_in_chat = (len(collected) >= cap_limit) or was_truncated
    msg_dicts = [
        {
            "chat_name": chat_label,
            "sender": item.sender,
            "time": item.time,
            "text": item.text,
        }
        for item in sliced
    ]
    return (snap, cur_layout, total_matches, msg_dicts, has_more_in_chat)


def _select_left_row_and_wait_detail(
    pid: int,
    search_wid: int,
    snap: WindowSnapshot,
    layout: SearchMsgWindowLayout,
    row: SearchLeftChatRow,
    clicker: _LeftPaneSingleClicker,
    *,
    allow_skip_if_selected: bool = False,
) -> tuple[WindowSnapshot, SearchMsgWindowLayout]:
    """
    Single-click `row` in `SearchMsgWindow`'s left pane (only skipping on the initial
    unscrolled selection when `allow_skip_if_selected=True` and the right-pane match
    count agrees with `row.match_count`) and wait for `SearchMsgDetailView` to refresh.
    """
    if allow_skip_if_selected and row.is_selected:
        hdr_boxes = _wx_vis.ocr_region(snap, layout.right_header)
        hdr_cnt = parse_search_detail_header_count(hdr_boxes)
        if hdr_cnt is not None and (
            row.match_count is None or row.match_count == hdr_cnt
        ):
            return (
                snap,
                detect_search_msg_window_layout(snap.image_1x, header_boxes=hdr_boxes),
            )

    prev_right_sig = compute_region_signature(
        snap.image_1x,
        layout.right_pane,
        grid_size=(64, 64),
        insets=(6, 4, 12, 6),
    )
    clicker.click_left_row(snap, layout, row.click_point)

    latest_snap = {"val": snap}

    def _detail_updated() -> WindowSnapshot | None:
        live = next(
            (w for w in _wx_vis.list_wechat_windows(pid) if w["window_id"] == search_wid),
            None,
        )
        if live is None:
            return latest_snap["val"]
        cur_s = _wx_vis.capture_window(live)
        latest_snap["val"] = cur_s
        new_sig = compute_region_signature(
            cur_s.image_1x,
            layout.right_pane,
            grid_size=(64, 64),
            insets=(6, 4, 12, 6),
        )
        if not signatures_match(new_sig, prev_right_sig):
            return cur_s
        return None

    updated = _wx_ax.poll_until(
        _detail_updated, timeout=1.1, interval=0.07, sleep_first=True
    )
    final_snap = updated if updated is not None else latest_snap["val"]
    if updated is not None:
        time.sleep(0.06)
        live2 = next(
            (w for w in _wx_vis.list_wechat_windows(pid) if w["window_id"] == search_wid),
            None,
        )
        if live2 is not None:
            final_snap = _wx_vis.capture_window(live2)
    return (final_snap, detect_search_msg_window_layout(final_snap.image_1x))


def _scroll_left_pane(
    pid: int,
    search_wid: int,
    snap: WindowSnapshot,
    layout: SearchMsgWindowLayout,
    *,
    direction: str = "down",
    allow_polarity_probe: bool = False,
) -> tuple[WindowSnapshot, SearchMsgWindowLayout, bool]:
    """
    Scroll `SearchMsgWindow`'s left `search_list` pane `"down"` or `"up"` by ~55% of
    its height, caching confirmed scroll polarity and only probing reverse polarity
    from an unscrolled top state without ever leaving the live window desynced from `snap`.
    """
    live_up = _wx_ax._CACHED_UPWARD_SCROLL_SIGN
    up_sign = live_up if live_up in (1, -1) else 1
    scroll_sign = -up_sign if direction == "down" else up_sign

    prev_sig = compute_region_signature(
        snap.image_1x, layout.left_list, grid_size=(48, 64), insets=(8, 6, 14, 6)
    )
    need_prof = live_up is None and direction == "down"
    prev_prof = (
        compute_row_profile(snap.image_1x, layout.left_list) if need_prof else None
    )
    step_units = _wx_ax.compute_scroll_lines(
        layout.left_list.height * 0.55, min_lines=3, max_lines=36
    )
    pt = snap.to_screen_point(
        layout.left_list.x + min(120.0, layout.left_list.width * 0.45),
        layout.left_list.center[1],
    )
    _wx_ax.post_scroll(pt, scroll_sign * step_units)
    time.sleep(0.18)
    live = next(
        (w for w in _wx_vis.list_wechat_windows(pid) if w["window_id"] == search_wid),
        None,
    )
    if live is None:
        return (snap, layout, False)
    new_snap = _wx_vis.capture_window(live)
    new_layout = detect_search_msg_window_layout(new_snap.image_1x)
    new_sig = compute_region_signature(
        new_snap.image_1x, new_layout.left_list, grid_size=(48, 64), insets=(8, 6, 14, 6)
    )
    moved = not signatures_match(new_sig, prev_sig)
    if moved and prev_prof is not None and _wx_ax._CACHED_UPWARD_SCROLL_SIGN is None:
        prof_moved = compute_row_profile(new_snap.image_1x, new_layout.left_list)
        dy_moved = estimate_vertical_shift(prev_prof, prof_moved, max_shift_ratio=0.72)
        if dy_moved < -2:
            _wx_ax._CACHED_UPWARD_SCROLL_SIGN = up_sign
    elif (
        not moved
        and allow_polarity_probe
        and prev_prof is not None
        and _wx_ax._CACHED_UPWARD_SCROLL_SIGN is None
    ):
        _wx_ax.post_scroll(pt, -scroll_sign * step_units)
        time.sleep(0.18)
        live2 = next(
            (w for w in _wx_vis.list_wechat_windows(pid) if w["window_id"] == search_wid),
            None,
        )
        if live2 is not None:
            snap2 = _wx_vis.capture_window(live2)
            layout2 = detect_search_msg_window_layout(snap2.image_1x)
            prof2 = compute_row_profile(snap2.image_1x, layout2.left_list)
            dy_alt = estimate_vertical_shift(prev_prof, prof2, max_shift_ratio=0.72)
            if dy_alt < -2:
                _wx_ax._CACHED_UPWARD_SCROLL_SIGN = scroll_sign
                return (snap2, layout2, True)
            sig2 = compute_region_signature(
                snap2.image_1x,
                layout2.left_list,
                grid_size=(48, 64),
                insets=(8, 6, 14, 6),
            )
            if not signatures_match(sig2, prev_sig):
                # `-scroll_sign` moved the list upward; cache normal polarity and restore bottom!
                if dy_alt > 2:
                    _wx_ax._CACHED_UPWARD_SCROLL_SIGN = up_sign
                _wx_ax.post_scroll(pt, scroll_sign * step_units)
                time.sleep(0.18)
                live3 = next(
                    (
                        w
                        for w in _wx_vis.list_wechat_windows(pid)
                        if w["window_id"] == search_wid
                    ),
                    None,
                )
                if live3 is not None:
                    snap3 = _wx_vis.capture_window(live3)
                    return (
                        snap3,
                        detect_search_msg_window_layout(snap3.image_1x),
                        False,
                    )
                return (snap2, layout2, False)
    return (new_snap, new_layout, moved)


def search_chat_messages_workflow(
    query: str,
    chat_name: str | None = None,
    limit: int = 20,
    offset: int = 0,
    max_chats: int = 5,
) -> dict[str, Any]:
    """
    Execute a 100% read-only search across WeChat's local full-text chat history
    via `Cmd+F` (`Chat History`) -> standalone `SearchMsgWindow`, preserving the active
    chat and every unread red badge while cleaning up owned search UI in `finally`.
    """
    cleaned_query, cleaned_chat, norm_limit, norm_offset, norm_max_chats = (
        validate_search_chat_messages_arguments(
            query=query,
            chat_name=chat_name,
            limit=limit,
            offset=offset,
            max_chats=max_chats,
        )
    )

    try:
        pid = _wx_ax.activate_wechat()
        main_win = _wx_vis.find_main_wechat_window(pid)
    except Exception as exc:
        raise SearchChatMessagesError(
            "search_window_unavailable",
            f"WeChat main window is unavailable: {exc}",
        ) from exc

    main_wid = int(main_win["window_id"])
    main_bounds: Rect = main_win["bounds"]
    main_title = str(main_win.get("title") or "Weixin")

    pre_wins = _wx_vis.list_wechat_windows(pid)
    pre_wids = {int(w["window_id"]) for w in pre_wins}
    main_was_frontmost = bool(pre_wins and int(pre_wins[0]["window_id"]) == main_wid)
    pre_main_z = next(
        (i for i, w in enumerate(pre_wins) if int(w["window_id"]) == main_wid),
        len(pre_wins),
    )

    pre_search_state: dict[int, tuple[int, bytes]] = {}
    for z_idx, w in enumerate(pre_wins):
        wid = int(w["window_id"])
        w_title = str(w.get("title") or "").strip()
        if (
            wid == main_wid
            or is_per_chat_search_window_title(w_title)
            or not is_search_msg_window_title(w_title)
        ):
            continue
        try:
            ws = _wx_vis.capture_window(w)
            full_r = Rect(0.0, 0.0, float(ws.image_1x.width), float(ws.image_1x.height))
            sig = compute_region_signature(ws.image_1x, full_r, grid_size=(48, 48))
        except Exception as exc:
            if find_wechat_operation_error(exc) is not None:
                raise
            sig = b""
        pre_search_state[wid] = (z_idx, sig)

    search_wid: int | None = None
    owned_by_us = False
    triggered_chat_history = False
    need_zero_click_chat_verify = False

    check_cancelled()
    report_progress(
        0.0,
        None,
        f"Searching WeChat chat history for {cleaned_query!r}...",
        force=True,
    )

    try:
        search_win: dict[str, Any] | None = None
        s_snap: WindowSnapshot | None = None
        with require_foreground_session(
            pid,
            reason="open_search_msg_window",
            extra={"query": cleaned_query},
        ):
            ensure_main_window_frontmost(pid, main_wid, main_bounds, main_title)
            _wx_ax.focus_and_type_search(cleaned_query)

            main_win_live = _wx_vis.find_main_wechat_window(pid)
            main_bounds = main_win_live["bounds"]
            triggered = _locate_and_click_chat_history_in_popup(
                pid, main_bounds, preferred_chat_name=cleaned_chat
            )
            triggered_chat_history = bool(triggered)
            if not triggered:
                _wx_ax.dismiss_search_popup_if_open()
                if cleaned_chat is None:
                    return {
                        "ok": True,
                        "query": cleaned_query,
                        "scope": "global",
                        "order": "newest_first",
                        "matches": [],
                        "matched_chats": [],
                        "returned_count": 0,
                        "offset": 0,
                        "limit": norm_limit,
                        "has_more": False,
                        "next_offset": None,
                    }
                need_zero_click_chat_verify = True
            else:
                try:
                    search_win, s_snap, owned_by_us = _wait_for_search_msg_window(
                        pid=pid,
                        main_wid=main_wid,
                        pre_wids=pre_wids,
                        pre_search_state=pre_search_state,
                        pre_main_z=pre_main_z,
                    )
                except SearchChatMessagesError:
                    if (
                        _wx_vis.find_search_popup_window(
                            pid, main_bounds, min_height=60.0
                        )
                        is None
                        or not _locate_and_click_chat_history_in_popup(
                            pid, main_bounds, preferred_chat_name=cleaned_chat
                        )
                    ):
                        raise
                    search_win, s_snap, owned_by_us = _wait_for_search_msg_window(
                        pid=pid,
                        main_wid=main_wid,
                        pre_wids=pre_wids,
                        pre_search_state=pre_search_state,
                        pre_main_z=pre_main_z,
                        timeout=2.5,
                    )

        if triggered and search_win is not None and s_snap is not None:
            search_wid = int(search_win["window_id"])
            layout = detect_search_msg_window_layout(s_snap.image_1x)
            logger.info(
                "Opened SearchMsgWindow wid=%d title=%r size=%s owned=%s top_y=%.1f split_x=%.1f dh_y=%.1f",
                search_wid,
                search_win.get("title"),
                layout.window_size,
                owned_by_us,
                layout.top_divider_y,
                layout.split_x,
                layout.detail_header_bottom,
            )
            clicker = _LeftPaneSingleClicker()

            with target_window_context(pid, search_wid):
                if cleaned_chat is not None:
                    single_res = _execute_single_chat_search(
                        pid=pid,
                        search_wid=search_wid,
                        initial_snap=s_snap,
                        initial_layout=layout,
                        cleaned_query=cleaned_query,
                        cleaned_chat=cleaned_chat,
                        limit=norm_limit,
                        offset=norm_offset,
                        clicker=clicker,
                    )
                    if single_res is not None:
                        return single_res
                    need_zero_click_chat_verify = True
                else:
                    return _execute_global_search(
                        pid=pid,
                        search_wid=search_wid,
                        initial_snap=s_snap,
                        initial_layout=layout,
                        cleaned_query=cleaned_query,
                        limit=norm_limit,
                        max_chats=norm_max_chats,
                        clicker=clicker,
                    )
    finally:
        with uninterruptible_cleanup():
            try:
                _wx_ax.dismiss_search_popup_if_open()
            except Exception as exc:
                logger.debug("Cleanup step dismiss_search_popup_if_open failed: %s", exc)

            close_target_wid = search_wid
            close_owned = owned_by_us
            if close_target_wid is None and triggered_chat_history:
                try:
                    for w in _wx_vis.list_wechat_windows(pid):
                        wid = int(w["window_id"])
                        w_title = str(w.get("title") or "").strip()
                        if (
                            wid not in pre_wids
                            and wid != main_wid
                            and not is_per_chat_search_window_title(w_title)
                            and is_search_msg_window_title(w_title)
                        ):
                            close_target_wid = wid
                            close_owned = True
                            break
                except Exception:  # noqa: BLE001
                    pass

            if close_target_wid is not None and close_owned and close_target_wid != main_wid:
                try:
                    close_owned_search_msg_window(pid, close_target_wid, main_wid)
                except Exception as exc:
                    logger.debug("Cleanup step close_owned_search_msg_window failed: %s", exc)

            try:
                if close_owned or main_was_frontmost or need_zero_click_chat_verify:
                    ensure_main_window_frontmost(pid, main_wid, main_bounds, main_title)
            except Exception as exc:
                logger.debug("Cleanup step ensure_main_window_frontmost failed: %s", exc)
            finally:
                _wx_ax.invalidate_main_window_cache()

    # Zero-click verification runs after `Cmd+F` / owned `SearchMsgWindow` are closed
    # and `main_wid` is guaranteed frontmost (even when `owned_by_us=False`).
    if need_zero_click_chat_verify and cleaned_chat is not None:
        ensure_main_window_frontmost(pid, main_wid, main_bounds, main_title)
        resolved_chat, candidates = verify_chat_exists_zero_click(cleaned_chat)
        if resolved_chat is None:
            raise SearchChatMessagesError(
                "chat_not_found",
                (
                    f"No exact chat match for {cleaned_chat!r}. "
                    "Select an exact display name from `candidates` (or ask the user to clarify) and retry."
                ),
                {"chat_name": cleaned_chat, "candidates": candidates},
            )
        if not main_was_frontmost and not owned_by_us and search_wid is not None:
            live_search = next(
                (
                    w
                    for w in _wx_vis.list_wechat_windows(pid)
                    if int(w["window_id"]) == search_wid
                ),
                None,
            )
            if live_search is not None:
                _raise_window_by_id(pid, live_search)
        return {
            "ok": True,
            "query": cleaned_query,
            "scope": "chat",
            "order": "newest_first",
            "chat_name": resolved_chat,
            "total_matches": 0,
            "matches": [],
            "matched_chats": [],
            "returned_count": 0,
            "offset": norm_offset,
            "limit": norm_limit,
            "has_more": False,
            "next_offset": None,
        }

    raise SearchChatMessagesError(
        "unexpected_error",
        "Search workflow exited without producing a result",
    )


def _execute_single_chat_search(
    *,
    pid: int,
    search_wid: int,
    initial_snap: WindowSnapshot,
    initial_layout: SearchMsgWindowLayout,
    cleaned_query: str,
    cleaned_chat: str,
    limit: int,
    offset: int,
    clicker: _LeftPaneSingleClicker,
) -> dict[str, Any] | None:
    snap = initial_snap
    layout = initial_layout
    matched_row: SearchLeftChatRow | None = None
    scrolled_left = False
    scroll_steps_taken = 0
    current_page_idx = 0
    seen_elided_cand: tuple[
        int, SearchLeftChatRow, tuple[str, int | None, str | None, str | None], float
    ] | None = None

    for page_idx in range(MAX_SEARCH_LEFT_SCROLLS + 1):
        check_cancelled()
        current_page_idx = page_idx
        report_progress(
            float(page_idx),
            float(MAX_SEARCH_LEFT_SCROLLS + 1),
            f"Scanning matched chats for {cleaned_chat!r} (page {page_idx + 1})...",
        )
        left_boxes = _wx_vis.ocr_region(snap, layout.left_list)
        left_rows = parse_search_msg_left_rows(snap.image_1x, layout.left_list, left_boxes)
        logger.debug(
            "SearchMsgWindow left_rows=%s (raw_boxes=%s)",
            [(r.chat_name, r.match_count, r.is_selected) for r in left_rows],
            [(b.text, round(b.rect.x, 1), round(b.rect.y, 1)) for b in left_boxes[:12]],
        )
        matched_row = next(
            (
                r
                for r in left_rows
                if is_matching_search_chat_name(
                    r.chat_name,
                    cleaned_chat,
                    allow_elided_prefix=False,
                    row_edges=r.emoji_edges,
                )
            ),
            None,
        )
        if matched_row is not None:
            break

        elided_cands = [
            r
            for r in left_rows
            if is_matching_search_chat_name(
                r.chat_name,
                cleaned_chat,
                allow_elided_prefix=True,
                row_edges=r.emoji_edges,
            )
        ]
        if len(elided_cands) >= 2:
            raise SearchChatMessagesError(
                "ambiguous_chat_match",
                (
                    f"Multiple chats match truncated search list rows for {cleaned_chat!r}; "
                    "pass a more distinctive remark or inspect global `matched_chats`."
                ),
                {"chat_name": cleaned_chat},
            )
        if len(elided_cands) == 1:
            cand = elided_cands[0]
            cand_norm = _wx_ax._normalize_chat_title(cand.chat_name) or cand.chat_name
            cand_sig = (
                _script_compact_fold(cand_norm) or cand_norm.casefold(),
                cand.match_count,
                cand.time,
                cand.preview,
            )
            if seen_elided_cand is None:
                seen_elided_cand = (page_idx, cand, cand_sig, cand.title_rect.y)
            else:
                prev_page, _prev_cand, prev_sig, prev_y = seen_elided_cand
                bottom_revealed_meta = (
                    prev_y >= layout.left_list.bottom - 48.0
                    and prev_sig[0] == cand_sig[0]
                    and (prev_sig[1] is None or prev_sig[1] == cand_sig[1])
                    and (prev_sig[2] is None or prev_sig[2] == cand_sig[2])
                    and (prev_sig[3] is None or prev_sig[3] == cand_sig[3])
                )
                is_same_shifted_row = (
                    (cand_sig == prev_sig or bottom_revealed_meta)
                    and page_idx == prev_page + 1
                    and cand.title_rect.y < prev_y - 8.0
                )
                if not is_same_shifted_row:
                    raise SearchChatMessagesError(
                        "ambiguous_chat_match",
                        (
                            f"Multiple chats match truncated search list rows for {cleaned_chat!r}; "
                            "pass a more distinctive remark or inspect global `matched_chats`."
                        ),
                        {"chat_name": cleaned_chat},
                    )
                seen_elided_cand = (page_idx, cand, cand_sig, cand.title_rect.y)

        if page_idx >= MAX_SEARCH_LEFT_SCROLLS:
            break
        snap, layout, moved = _scroll_left_pane(
            pid,
            search_wid,
            snap,
            layout,
            direction="down",
            allow_polarity_probe=(not scrolled_left),
        )
        if not moved:
            break
        scrolled_left = True
        scroll_steps_taken += 1

    if matched_row is None and seen_elided_cand is not None:
        cand_page, cand_row, _cand_sig, _cand_y = seen_elided_cand
        if not scrolled_left or cand_page == current_page_idx:
            matched_row = cand_row
        else:
            for _ in range(scroll_steps_taken + 3):
                snap, layout, moved_up = _scroll_left_pane(
                    pid,
                    search_wid,
                    snap,
                    layout,
                    direction="up",
                    allow_polarity_probe=False,
                )
                left_boxes = _wx_vis.ocr_region(snap, layout.left_list)
                left_rows = parse_search_msg_left_rows(
                    snap.image_1x, layout.left_list, left_boxes
                )
                elided_now = [
                    r
                    for r in left_rows
                    if is_matching_search_chat_name(
                        r.chat_name,
                        cleaned_chat,
                        allow_elided_prefix=True,
                        row_edges=r.emoji_edges,
                    )
                ]
                if len(elided_now) == 1:
                    matched_row = elided_now[0]
                    break
                if not moved_up:
                    break

    if matched_row is None:
        return None

    row_norm = _wx_ax._normalize_chat_title(matched_row.chat_name) or matched_row.chat_name
    req_norm = _wx_ax._normalize_chat_title(cleaned_chat) or cleaned_chat
    resolved_name = (
        req_norm
        if (
            _wx_ax.split_elided_chat_prefix(row_norm)[1]
            and not _wx_ax.split_elided_chat_prefix(req_norm)[1]
        )
        else (
            canonicalize_chat_title(
                row_norm, requested_name=req_norm, edges=matched_row.emoji_edges
            )
            or row_norm
        )
    )
    snap, layout = _select_left_row_and_wait_detail(
        pid,
        search_wid,
        snap,
        layout,
        matched_row,
        clicker,
        allow_skip_if_selected=(not scrolled_left),
    )
    needed = offset + limit + 1
    trunc_box: list[bool] = []
    _, _, hdr_total, all_msgs, has_more_raw = _collect_right_pane_messages(
        pid=pid,
        search_wid=search_wid,
        initial_snap=snap,
        layout=layout,
        chat_label=resolved_name,
        needed_count=needed,
        upward_sign=_wx_ax._CACHED_UPWARD_SCROLL_SIGN or 1,
        allow_scroll=True,
        max_scrolls=_compute_search_detail_max_scrolls(needed),
        truncated_out=trunc_box,
    )
    total_matches = hdr_total if hdr_total is not None else matched_row.match_count
    page_msgs = all_msgs[offset : offset + limit]
    has_more = bool(page_msgs) and (len(all_msgs) > offset + limit)
    scan_truncated = bool(trunc_box and trunc_box[0]) and not has_more

    matched_row.chat_name = resolved_name
    if total_matches is not None:
        matched_row.match_count = total_matches

    out_res: dict[str, Any] = {
        "ok": True,
        "query": cleaned_query,
        "scope": "chat",
        "order": "newest_first",
        "chat_name": resolved_name,
        "total_matches": total_matches,
        "matches": page_msgs,
        "matched_chats": [
            matched_row.to_summary_dict(returned_count=len(page_msgs))
        ],
        "returned_count": len(page_msgs),
        "offset": offset,
        "limit": limit,
        "has_more": has_more,
        "next_offset": (offset + len(page_msgs)) if has_more else None,
    }
    if scan_truncated:
        out_res["scan_truncated"] = True
    return out_res


def _execute_global_search(
    *,
    pid: int,
    search_wid: int,
    initial_snap: WindowSnapshot,
    initial_layout: SearchMsgWindowLayout,
    cleaned_query: str,
    limit: int,
    max_chats: int,
    clicker: _LeftPaneSingleClicker,
) -> dict[str, Any]:
    snap = initial_snap
    layout = initial_layout

    first_boxes = _wx_vis.ocr_region(snap, layout.left_list)
    first_rows = parse_search_msg_left_rows(snap.image_1x, layout.left_list, first_boxes)

    seen_keys: set[str] = set()
    discovered_rows: list[SearchLeftChatRow] = []

    def _add_rows(rows: list[SearchLeftChatRow]) -> int:
        added = 0
        for r in rows:
            norm = (_wx_ax._normalize_chat_title(r.chat_name) or r.chat_name).strip()
            r.chat_name = norm
            key = _script_compact_fold(norm) or norm.casefold()
            if key and key not in seen_keys:
                seen_keys.add(key)
                discovered_rows.append(r)
                added += 1
        return added

    _add_rows(first_rows)
    target_scan = max(max_chats, MAX_GLOBAL_LEFT_CHATS_SCAN)
    left_scrolls = 0
    left_has_more = False

    if len(first_rows) >= 4 and len(discovered_rows) < target_scan:
        hit_left_bottom = False
        for scroll_idx in range(MAX_SEARCH_LEFT_SCROLLS):
            check_cancelled()
            snap, layout, moved = _scroll_left_pane(
                pid,
                search_wid,
                snap,
                layout,
                direction="down",
                allow_polarity_probe=(scroll_idx == 0),
            )
            if not moved:
                hit_left_bottom = True
                break
            left_scrolls += 1
            more_boxes = _wx_vis.ocr_region(snap, layout.left_list)
            more_rows = parse_search_msg_left_rows(
                snap.image_1x, layout.left_list, more_boxes
            )
            _add_rows(more_rows)
            if len(discovered_rows) >= target_scan:
                break
        if left_scrolls > 0 and not hit_left_bottom:
            left_has_more = True

        # Rewind left pane back to the top so top-K sessions are visible for expansion.
        if left_scrolls > 0 and max_chats > 0:
            for _ in range(left_scrolls + 2):
                snap, layout, moved = _scroll_left_pane(
                    pid, search_wid, snap, layout, direction="up"
                )
                if not moved:
                    break

    if not discovered_rows:
        return {
            "ok": True,
            "query": cleaned_query,
            "scope": "global",
            "order": "newest_first",
            "matches": [],
            "matched_chats": [],
            "returned_count": 0,
            "offset": 0,
            "limit": limit,
            "has_more": False,
            "next_offset": None,
        }

    expand_k = min(max_chats, len(discovered_rows), limit) if max_chats > 0 else 0
    matches: list[dict[str, Any]] = []
    returned_per_chat: dict[str, int] = {}
    any_chat_truncated = len(discovered_rows) > expand_k or left_has_more
    left_at_top = True

    if expand_k > 0:
        for idx in range(expand_k):
            check_cancelled()
            rem_budget = limit - len(matches)
            if rem_budget <= 0:
                any_chat_truncated = True
                break
            rem_chats = expand_k - idx
            chat_cap = max(1, math.ceil(rem_budget / rem_chats))
            target_summary = discovered_rows[idx]
            report_progress(
                float(idx),
                float(expand_k),
                f"Reading search matches in {target_summary.chat_name!r} ({idx + 1}/{expand_k} chats)...",
            )

            # Locate `target_summary` in the live left pane (scrolling downward if below fold).
            live_row: SearchLeftChatRow | None = None
            row_scrolls = 0
            for _ in range(MAX_SEARCH_LEFT_SCROLLS + 1):
                cur_boxes = _wx_vis.ocr_region(snap, layout.left_list)
                cur_rows = parse_search_msg_left_rows(
                    snap.image_1x, layout.left_list, cur_boxes
                )
                cur_cands = [
                    r
                    for r in cur_rows
                    if is_matching_search_chat_name(
                        r.chat_name,
                        target_summary.chat_name,
                        allow_elided_prefix=True,
                        row_edges=r.emoji_edges,
                    )
                    or _wx_ax._same_elided_literal(
                        r.chat_name, target_summary.chat_name
                    )
                ]
                if cur_cands:
                    cur_cands.sort(
                        key=lambda r: (
                            is_matching_search_chat_name(
                                r.chat_name,
                                target_summary.chat_name,
                                allow_elided_prefix=False,
                                row_edges=r.emoji_edges,
                            ),
                            r.match_count == target_summary.match_count,
                            r.time == target_summary.time,
                        ),
                        reverse=True,
                    )
                    live_row = cur_cands[0]
                if live_row is not None:
                    break
                snap, layout, moved = _scroll_left_pane(
                    pid,
                    search_wid,
                    snap,
                    layout,
                    direction="down",
                    allow_polarity_probe=(left_at_top and row_scrolls == 0),
                )
                if not moved:
                    break
                row_scrolls += 1
                left_at_top = False

            if live_row is None:
                returned_per_chat[target_summary.chat_name.casefold()] = 0
                if row_scrolls > 0:
                    for _ in range(row_scrolls + 2):
                        snap, layout, moved = _scroll_left_pane(
                            pid, search_wid, snap, layout, direction="up"
                        )
                        if not moved:
                            break
                    left_at_top = True
                continue

            snap, layout = _select_left_row_and_wait_detail(
                pid,
                search_wid,
                snap,
                layout,
                live_row,
                clicker,
                allow_skip_if_selected=(idx == 0 and left_at_top),
            )
            detail_max_scrolls = (
                _compute_search_detail_max_scrolls(chat_cap + 1)
                if expand_k == 1
                else min(MAX_SEARCH_DETAIL_SCROLLS, max(3, chat_cap + 1))
            )
            snap, layout, hdr_total, chat_msgs, chat_has_more = (
                _collect_right_pane_messages(
                    pid=pid,
                    search_wid=search_wid,
                    initial_snap=snap,
                    layout=layout,
                    chat_label=target_summary.chat_name,
                    needed_count=chat_cap,
                    upward_sign=_wx_ax._CACHED_UPWARD_SCROLL_SIGN or 1,
                    allow_scroll=True,
                    max_scrolls=detail_max_scrolls,
                )
            )
            if hdr_total is not None:
                target_summary.match_count = hdr_total
            matches.extend(chat_msgs)
            returned_per_chat[target_summary.chat_name.casefold()] = len(chat_msgs)
            if chat_has_more or (
                target_summary.match_count is not None
                and target_summary.match_count > len(chat_msgs)
            ):
                any_chat_truncated = True

    matched_chats_out = [
        row.to_summary_dict(
            returned_count=returned_per_chat.get(row.chat_name.casefold())
        )
        for row in discovered_rows
    ]

    return {
        "ok": True,
        "query": cleaned_query,
        "scope": "global",
        "order": "newest_first",
        "matches": matches,
        "matched_chats": matched_chats_out,
        "returned_count": len(matches),
        "offset": 0,
        "limit": limit,
        "has_more": any_chat_truncated,
        "next_offset": None,
    }
