from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re
import time
from typing import Any, Callable, Literal

from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    kAXCloseButtonAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXSizeAttribute,
    kAXWindowsAttribute,
)
from PIL import Image

from . import wechat_accessibility as _wx_ax
from .chat_title_utils import EmojiEdgeFlags, detect_title_edge_emoji_pixels
from .download_chat_media_utils import (
    MediaCandidate,
    _ADD_STICKER_LABELS,
    _DOWNLOAD_TO_MENU_LABELS,
    _DOWNLOAD_TRIGGER_LABELS,
    _EXTRACT_TEXT_LABELS,
    _FILE_OPEN_EXCLUSIVE_LABELS,
    _FILE_OPEN_WITH_ONLY_LABELS,
    _KNOWN_MENU_LABELS,
    _NON_FILE_CARD_FOOTER_RE,
    _PAUSE_DOWNLOAD_LABELS,
    _RED_PACKET_OR_TRANSFER_RE,
    _SAVE_AS_MENU_LABELS,
    _SHARED_SHOW_IN_FINDER_LABELS,
    _UPLOAD_IN_PROGRESS_LABELS,
    _VIDEO_DURATION_RE,
    _VIDEO_EXCLUSIVE_LABELS,
    _VOICE_DURATION_RE,
    _VOICE_EXCLUSIVE_LABELS,
    _classify_file_card_candidate,
    _has_center_video_play_badge,
    _has_distinct_lower_avatar,
    _is_transparent_irregular_sticker,
    _merge_split_screenshot_bubbles,
    _recover_uncovered_avatar_bubbles,
    _sample_bubble_surface_stats,
    candidate_matches_query,
    compute_media_right_click_point,
)
from .fetch_messages_by_chat_utils import (
    DetectedBubble,
    LocatedChatMessage,
    SenderLabel,
    _compute_upward_step_px,
    _compute_upward_step_units,
    _is_non_nickname_canvas_label,
    _match_other_bubble_sender_name,
    _message_area_signature,
    _scroll_down_until_bottom,
    detect_message_bubbles,
    estimate_canvas_background,
    scroll_to_bottom,
    unwrap_bubble_lines,
)
from .forwarded_messages_utils import (
    _raise_window_by_id,
    detect_forwarded_card,
    ensure_main_window_frontmost,
    has_card_footer_hairline,
)
from .logging_config import logger
from .wechat_errors import find_wechat_operation_error
from .wechat_input import target_window_context
from .reply_to_messages_by_chat_utils import (
    _NESTED_QUOTE_FOOTER_RE,
    compute_bubble_nudge_px,
    compute_safe_bubble_right_click_point,
    is_short_quote_query,
    normalize_quote_query,
    score_quote_candidate,
)
from .search_chat_messages_utils import is_primary_or_highlight_text_box
from .voice_transcription_utils import (
    find_voice_related_bubble_indices,
    format_voice_placeholder,
)
from .wechat_accessibility import (
    FILE_TRANSFER_NAMES,
    SEARCH_SUBTITLE_PREFIXES,
    _cluster_and_merge_lines,
    _join_adjacent_text,
    activate_wechat,
    ax_get,
    axvalue_to_point,
    axvalue_to_size,
    clear_focused_text,
    click_screen_point,
    compute_scroll_lines,
    count_wechat_green_in_rect,
    invalidate_main_window_cache,
    is_same_chat_name,
    is_view_all_text,
    matches_menu_label,
    paste_text,
    poll_until,
    post_scroll,
    preserve_general_pasteboard,
    press_escape,
    right_click_screen_point,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    _find_vertical_divider,
    capture_window,
    compute_region_signature,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_main_wechat_window,
    find_wechat_window_by_id,
    is_excluded_main_window_title,
    is_session_picker_window_title,
    list_all_wechat_cgwindows,
    list_wechat_overlay_windows,
    ocr_region,
    signatures_match,
)

ForwardMessageType = Literal["any", "text", "image", "file", "card", "video"]
ResolvedForwardMessageType = Literal["text", "image", "file", "card", "video"]
CandidateKind = Literal[
    "text", "image", "file", "card", "video", "voice", "red_packet"
]

MAX_RECIPIENTS_PER_FORWARD = 9
MAX_FORWARD_HISTORY_SCROLLS = 10
MAX_PICKER_LEFT_SCROLLS = 3

_FORWARD_MENU_LABELS = frozenset({"forward", "转发", "轉發"})
_STRICT_FILE_MENU_LABELS = (
    _DOWNLOAD_TO_MENU_LABELS
    | _DOWNLOAD_TRIGGER_LABELS
    | _PAUSE_DOWNLOAD_LABELS
    | frozenset(
        {
            "open with default app",
            "open with default application",
            "用默认应用打开",
            "以預設應用程式開啟",
        }
    )
)
_FILE_MENU_COMPANION_LABELS = (
    _SAVE_AS_MENU_LABELS
    | _FILE_OPEN_WITH_ONLY_LABELS
    | _SHARED_SHOW_IN_FINDER_LABELS
)
_OPEN_IN_NEW_WINDOW_LABELS = frozenset(
    {"open in new window", "用窗口打开", "用視窗開啟"}
)
_TRUE_STRICT_IMAGE_MENU_LABELS = (
    _ADD_STICKER_LABELS | _EXTRACT_TEXT_LABELS | _OPEN_IN_NEW_WINDOW_LABELS
)
_EDIT_MENU_LABELS = frozenset({"edit", "编辑", "編輯"})
_STRICT_IMAGE_MENU_LABELS = _TRUE_STRICT_IMAGE_MENU_LABELS | _EDIT_MENU_LABELS
_CANCEL_BUTTON_LABELS = frozenset({"cancel", "取消"})
_ALERT_DISMISS_LABELS = frozenset(
    {"ok", "got it", "close", "cancel", "确定", "確定", "我知道了", "好的", "关闭", "關閉", "取消"}
)
_SEARCH_PLACEHOLDER_LABELS = frozenset({"search", "搜索", "搜尋"})
_LEAVE_MESSAGE_PHRASES = (
    "attach a message",
    "leave a message",
    "给朋友留言",
    "給朋友留言",
)

_PICKER_HEADER_CUES = (
    "send to",
    "发送给",
    "傳送給",
    "分别发送给",
    "分別傳送給",
    "chat(s) selected",
    "chats selected",
    "已选择",
    "已選擇",
)

_PICKER_SECTION_MAP: dict[str, str] = {
    "recent": "Recent",
    "recent chats": "Recent",
    "recent forwards": "Recent",
    "latest chats": "Recent",
    "最近聊天": "Recent",
    "最近转发": "Recent",
    "最近轉發": "Recent",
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
    "wecom contacts": "Contacts",
    "企业微信联系人": "Contacts",
    "企業微信聯絡人": "Contacts",
    "features": "Features",
    "功能": "Features",
    "official accounts": "Official Accounts",
    "公众号": "Official Accounts",
    "公眾號": "Official Accounts",
}

_PICKER_ACTION_ROW_LABELS = frozenset(
    {
        "new chat",
        "create new chat",
        "create group chat",
        "start a new chat",
        "select a chat",
        "forward to wecom",
        "other apps",
        "weixin clawbot",
        "创建新的聊天",
        "创建新的群聊",
        "创建群聊",
        "新建聊天",
        "建立新聊天",
        "建立新的聊天",
        "建立群聊",
        "建立群組",
        "转发到企业微信",
        "轉發到企業微信",
        "其他应用",
        "其他應用",
    }
)

_PICKER_NO_RESULTS_RE = re.compile(
    r"^(?:no\s+results?(?:\s+found)?|无结果|無結果|(?:未|没有|沒有)找到相[关關](?:结果|結果|联系人|聯絡人|聊天))$",
    re.IGNORECASE,
)

_SELECTED_HEADER_COUNT_RE = re.compile(
    r"(?:(\d+)\s*chat(?:\(s\)|s)?\s*selected|已选[择擇]?\s*(\d+)\s*[个個]?(?:聊天|会话|會話)?)",
    re.IGNORECASE,
)
_SEND_BTN_SINGLE_RE = re.compile(
    r"^(?:send(?:\s+to)?|分别发送|分別傳送|分別發送|发送|傳送|發送)$",
    re.IGNORECASE,
)
_SEND_BTN_COUNT_RE = re.compile(
    r"^(?:send(?:\s+to)?|分别发送|分別傳送|分別發送|发送|傳送|發送)\s*[（(]\s*(\d+)\s*[)）]$",
    re.IGNORECASE,
)

_UNDOWNLOADED_ALERT_PHRASES = (
    "not been downloaded",
    "has not been downloaded",
    "download first",
    "expired or deleted",
    "file expired",
    "file has expired",
    "file cleared",
    "image expired",
    "no longer available",
    "内容未下载",
    "暂无法转发",
    "內容未下載",
    "暫時無法轉發",
    "请先下载",
    "请下载后再试",
    "已过期",
    "已被清理",
)
_RECALLED_ALERT_PHRASES = (
    "message recalled",
    "was recalled",
    "消息被撤回",
    "消息已撤回",
    "訊息被回收",
    "訊息已回收",
)
_CONTACT_CARD_GROUP_ALERT_PHRASES = (
    "contact cards cannot be forwarded to groups",
    "cannot be forwarded to groups",
    "个人名片不可转发到群",
    "名片不可转发到群",
    "個人名片不可轉發到群組",
)


@dataclass
class ForwardMessageError(RuntimeError):
    """Structured error raised during message lookup or `SessionPickerWindow` forwarding."""

    error_code: str
    message: str
    extra: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class ForwardRequest:
    """Validated, normalized request parameters for `forward_message_by_chat`."""

    to_chat_names: tuple[str, ...]
    from_chat_name: str | None
    query: str | None
    message_type: ForwardMessageType
    sender: SenderLabel | None
    occurrence: int
    leave_message: str | None
    confirm_forward: bool


@dataclass(frozen=True)
class ForwardCandidate:
    """Unified visual/OCR message candidate discovered inside `message_area`."""

    bubble_rect: Rect
    sender: SenderLabel
    kind: CandidateKind
    text: str
    filename_hint: str | None = None
    line_boxes: tuple[OCRTextBox, ...] = ()
    sender_name: str | None = None
    is_expired_card: bool = False


@dataclass(frozen=True)
class ForwardMenuVerdict:
    """Classified right-click context menu for a forward target bubble."""

    menu_detected: bool
    forward_point: tuple[float, float] | None = None
    resolved_type: ResolvedForwardMessageType | None = None
    reject_code: str | None = None
    reject_reason: str | None = None
    menu_items: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionPickerLayout:
    """Dynamically detected two-pane geometry of `mmui::SessionPickerWindow`."""

    window_size: tuple[int, int]
    split_x: float
    search_bottom: float
    left_search_bar: Rect
    left_list: Rect
    right_pane: Rect
    right_bottom_bar: Rect
    search_click_local: tuple[float, float]


@dataclass(frozen=True)
class PickerLeftRow:
    """Single candidate contact/group row parsed from `SessionPickerWindow`'s left pane."""

    title: str
    rect: Rect
    section: str | None
    checkbox_checked: bool
    emoji_edges: EmojiEdgeFlags = EmojiEdgeFlags()


@dataclass(frozen=True)
class PickerViewAllLink:
    """Expandable `'View All'` / `'查看全部'` link associated with its left-pane section."""

    text: str
    rect: Rect
    section: str | None


@dataclass
class _ForwardScrollState:
    """Mutable chat-pane scroll tracker updated in-place so `finally` always rewinds to bottom."""

    viewport_moved: bool = False
    at_top: bool = False
    at_bottom: bool = True


@dataclass(frozen=True)
class PickerRightState:
    """Parsed right-pane selection summary and bottom action controls."""

    header_selected_count: int | None
    selected_titles: tuple[str, ...]
    leave_message_box: OCRTextBox | None
    cancel_box: OCRTextBox | None
    send_box: OCRTextBox | None
    send_label: str | None
    send_button_count: int | None
    send_is_green: bool


def _recipient_dedup_key(name: str) -> str:
    folded = name.strip().casefold()
    if folded in FILE_TRANSFER_NAMES:
        return "__file_transfer__"
    return folded


def validate_forward_arguments(
    *,
    to_chat_name: Any,
    from_chat_name: Any = None,
    query: Any = None,
    message_type: Any = "any",
    sender: Any = None,
    occurrence: Any = 1,
    leave_message: Any = None,
    confirm_forward: Any = False,
) -> ForwardRequest:
    """Validate and normalize all `forward_message_by_chat` arguments before GUI interaction."""
    if isinstance(to_chat_name, str):
        raw_targets = [to_chat_name]
    elif isinstance(to_chat_name, list):
        raw_targets = to_chat_name
    else:
        raise ForwardMessageError(
            "invalid_argument",
            "to_chat_name must be a non-empty string or a list of 1..9 non-empty strings",
        )

    if not raw_targets or not all(
        isinstance(item, str) and item.strip() for item in raw_targets
    ):
        raise ForwardMessageError(
            "invalid_argument",
            "to_chat_name must contain 1..9 non-empty display name strings",
        )

    from .chat_title_utils import format_non_chat_folder_error, is_sidebar_aggregator_name

    deduped: list[str] = []
    seen_keys: set[str] = set()
    for item in raw_targets:
        cleaned = item.strip()
        if is_sidebar_aggregator_name(cleaned):
            err_code, err_msg = format_non_chat_folder_error(cleaned)
            raise ForwardMessageError(
                err_code,
                err_msg,
                {"to_chat_name": cleaned, "which": "to_chat_name"},
            )
        key = _recipient_dedup_key(cleaned)
        if key not in seen_keys:
            seen_keys.add(key)
            deduped.append(cleaned)

    if len(deduped) > MAX_RECIPIENTS_PER_FORWARD:
        raise ForwardMessageError(
            "invalid_argument",
            f"WeChat supports forwarding to at most {MAX_RECIPIENTS_PER_FORWARD} recipients per call "
            f"(got {len(deduped)} unique recipients)",
        )

    norm_from: str | None = None
    if from_chat_name is not None:
        if not isinstance(from_chat_name, str) or not from_chat_name.strip():
            raise ForwardMessageError(
                "invalid_argument",
                "from_chat_name must be a non-empty string or None",
            )
        norm_from = from_chat_name.strip()
        if is_sidebar_aggregator_name(norm_from):
            err_code, err_msg = format_non_chat_folder_error(norm_from)
            raise ForwardMessageError(
                err_code,
                err_msg,
                {"from_chat_name": norm_from, "which": "from_chat_name"},
            )

    norm_query: str | None = None
    if query is not None:
        if not isinstance(query, str) or not query.strip():
            raise ForwardMessageError(
                "invalid_argument",
                "query must be a non-empty string or None",
            )
        norm_query = query.strip()

    if message_type == "voice":
        raise ForwardMessageError(
            "voice_not_forwardable",
            "WeChat does not support forwarding voice messages. Call "
            "`fetch_messages_by_chat(transcribe_voice=True)` and send the transcript via "
            "`reply_to_messages_by_chat` instead.",
        )
    if message_type not in ("any", "text", "image", "file", "card", "video"):
        raise ForwardMessageError(
            "invalid_argument",
            "message_type must be 'any', 'text', 'image', 'file', 'card', or 'video'",
        )

    if sender is not None and sender not in ("ME", "OTHER", "UNKNOWN"):
        raise ForwardMessageError(
            "invalid_argument",
            "sender must be 'ME', 'OTHER', 'UNKNOWN', or None",
        )

    if (
        not isinstance(occurrence, int)
        or isinstance(occurrence, bool)
        or occurrence < 1
    ):
        raise ForwardMessageError(
            "invalid_argument",
            "occurrence must be an integer >= 1",
        )

    norm_leave: str | None = None
    if leave_message is not None:
        if not isinstance(leave_message, str) or not leave_message.strip():
            raise ForwardMessageError(
                "invalid_argument",
                "leave_message must be a non-empty string or None",
            )
        norm_leave = leave_message.strip()

    if not isinstance(confirm_forward, bool):
        raise ForwardMessageError(
            "invalid_argument",
            "confirm_forward must be a boolean",
        )

    return ForwardRequest(
        to_chat_names=tuple(deduped),
        from_chat_name=norm_from,
        query=norm_query,
        message_type=message_type,
        sender=sender,
        occurrence=occurrence,
        leave_message=norm_leave,
        confirm_forward=confirm_forward,
    )


def _is_forward_other_text_bubble(
    rect: Rect,
    line_boxes: tuple[OCRTextBox, ...],
    bg_rgb: tuple[int, int, int],
    stats: dict[str, float],
) -> bool:
    """
    Identify a native Qt `OTHER` plain-text bubble (allowing inline blue URL links or
    small inline emojis up to `colorful_ratio < 0.14` when bubble fill and padding match).
    """
    if not line_boxes:
        return False
    is_light_canvas = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) >= 540
    if is_light_canvas:
        if stats["light_neutral_ratio"] < 0.80 or stats["border_light_neutral"] < 0.82:
            return False
    else:
        if stats["dark_neutral_ratio"] < 0.80 or stats["border_dark_neutral"] < 0.82:
            return False
    if stats["colorful_ratio"] >= 0.14:
        return False

    min_lx = min(ln.rect.x for ln in line_boxes)
    max_rx = max(ln.rect.right for ln in line_boxes)
    min_ty = min(ln.rect.y for ln in line_boxes)
    max_by = max(ln.rect.bottom for ln in line_boxes)
    pad_left = min_lx - rect.x
    pad_right = rect.right - max_rx
    pad_top = min_ty - rect.y
    pad_bottom = rect.bottom - max_by
    max_pad_right = 36.0 if len(line_boxes) == 1 else 42.0
    if not (
        3.0 <= pad_left <= 26.0
        and -2.0 <= pad_right <= max_pad_right
        and 2.0 <= pad_top <= 22.0
        and 2.0 <= pad_bottom <= 24.0
    ):
        return False

    heights = [ln.rect.height for ln in line_boxes]
    min_h, max_h = min(heights), max(heights)
    return 10.0 <= min_h and max_h <= 26.5 and (max_h / max(1.0, min_h)) <= 1.65


def _group_voice_candidates(
    raw_bubbles: list[DetectedBubble],
    raw_inside: list[list[OCRTextBox]],
    voice_indices: set[int],
    message_area: Rect,
) -> list[ForwardCandidate]:
    """Group adjacent voice bar + expanded transcript sub-bubbles into logical `"voice"` items."""
    if not voice_indices:
        return []
    ordered = sorted(voice_indices)
    groups: list[list[int]] = [[ordered[0]]]
    for idx in ordered[1:]:
        prev_idx = groups[-1][-1]
        prev_b = raw_bubbles[prev_idx]
        cur_b = raw_bubbles[idx]
        same_side = (
            prev_b.sender == cur_b.sender
            or prev_b.sender == "UNKNOWN"
            or cur_b.sender == "UNKNOWN"
        )
        if idx == prev_idx + 1 and same_side and 0.0 <= (cur_b.rect.y - prev_b.rect.bottom) <= 24.0:
            groups[-1].append(idx)
        else:
            groups.append([idx])

    out: list[ForwardCandidate] = []
    for grp in groups:
        first_b = raw_bubbles[grp[0]]
        x0 = min(raw_bubbles[i].rect.x for i in grp)
        y0 = min(raw_bubbles[i].rect.y for i in grp)
        x1 = max(raw_bubbles[i].rect.right for i in grp)
        y1 = max(raw_bubbles[i].rect.bottom for i in grp)
        union_rect = Rect(x0, y0, x1 - x0, y1 - y0)
        boxes = [b for i in grp for b in raw_inside[i]]
        merged = (
            tuple(_cluster_and_merge_lines(boxes, cy_tolerance=7.0, max_gap=max(24.0, union_rect.width)))
            if boxes
            else ()
        )
        txt = unwrap_bubble_lines(merged, union_rect, message_area)[0] if merged else format_voice_placeholder(None)
        sender = next((raw_bubbles[i].sender for i in grp if raw_bubbles[i].sender != "UNKNOWN"), first_b.sender)
        out.append(
            ForwardCandidate(
                bubble_rect=first_b.rect,
                sender=sender,
                kind="voice",
                text=txt or format_voice_placeholder(None),
                line_boxes=merged,
            )
        )
    return out


def locate_visible_forward_candidates(
    snapshot: WindowSnapshot,
    message_area: Rect,
    *,
    drop_top_clipped: bool = False,
    drop_bottom_clipped: bool = False,
    ocr_fn: Callable[[WindowSnapshot, Rect], list[OCRTextBox]] | None = None,
) -> list[ForwardCandidate]:
    """
    Detect all visible message candidates in `message_area` (`oldest -> newest`) in a
    single OCR pass, classifying each into `text`, `image`, `file`, `card`, `video`,
    `voice`, or `red_packet`.
    """
    eff_ocr = ocr_fn or ocr_region
    image_1x = snapshot.image_1x
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    bg_rgb = estimate_canvas_background(rgb, message_area)

    raw_bubbles = detect_message_bubbles(rgb, message_area)
    raw_bubbles = _recover_uncovered_avatar_bubbles(rgb, message_area, bg_rgb, raw_bubbles)
    if not raw_bubbles:
        return []

    ocr_boxes = eff_ocr(snapshot, message_area)
    raw_padded = [
        Rect(b.rect.x - 4.0, b.rect.y, b.rect.width + 8.0, b.rect.height + 2.0)
        for b in raw_bubbles
    ]
    raw_owned_ids: set[int] = set()
    raw_inside: list[list[OCRTextBox]] = [[] for _ in raw_bubbles]
    for box in ocr_boxes:
        cx, cy = box.rect.center
        for idx_r, padded in enumerate(raw_padded):
            if padded.contains_point(cx, cy):
                raw_inside[idx_r].append(box)
                raw_owned_ids.add(id(box))
                break

    avatar_gutter = min(58, max(40, (int(message_area.width) - 44) // 2))
    lane_left = message_area.x + float(avatar_gutter)
    lane_right = message_area.right - float(avatar_gutter)
    lane_w = max(40.0, lane_right - lane_left)
    raw_bare = [
        box
        for box in ocr_boxes
        if id(box) not in raw_owned_ids
        and box.text
        and box.text.strip()
        and box.rect.center[0] >= lane_left
        and box.rect.x >= lane_left - 4.0
        and box.rect.right <= message_area.right - 12.0
    ]
    raw_bare_lines = (
        _cluster_and_merge_lines(raw_bare, cy_tolerance=5.0, max_gap=48.0)
        if raw_bare
        else []
    )
    voice_indices = find_voice_related_bubble_indices(
        rgb,
        bg_rgb,
        raw_bubbles,
        raw_inside,
        ocr_boxes,
        raw_bare_lines,
        message_area,
        unwrap_bubble_lines,
        cg_image=snapshot.cg_image,
    )
    voice_candidates = _group_voice_candidates(
        raw_bubbles, raw_inside, voice_indices, message_area
    )
    voice_owned_ids = {
        id(box) for idx_r in voice_indices for box in raw_inside[idx_r]
    }
    non_voice_raw = [
        b for idx_r, b in enumerate(raw_bubbles) if idx_r not in voice_indices
    ]
    bubbles = (
        _merge_split_screenshot_bubbles(rgb, non_voice_raw, ocr_boxes, message_area, bg_rgb)
        if non_voice_raw
        else []
    )

    candidates = _classify_non_voice_bubbles(
        snapshot,
        rgb,
        bg_rgb,
        bubbles,
        ocr_boxes,
        voice_owned_ids,
        message_area,
        lane_left=lane_left,
        lane_right=lane_right,
        lane_w=lane_w,
        drop_top_clipped=drop_top_clipped,
        drop_bottom_clipped=drop_bottom_clipped,
    )
    combined = candidates + [
        vc
        for vc in voice_candidates
        if not (drop_top_clipped and vc.bubble_rect.y <= message_area.y + 4.0)
        and not (drop_bottom_clipped and vc.bubble_rect.bottom >= message_area.bottom - 4.0)
    ]
    combined.sort(key=lambda item: (item.bubble_rect.y, item.bubble_rect.x))
    return combined


def _classify_non_voice_bubbles(
    snapshot: WindowSnapshot,
    rgb: Image.Image,
    bg_rgb: tuple[int, int, int],
    bubbles: list[DetectedBubble],
    ocr_boxes: list[OCRTextBox],
    voice_owned_ids: set[int],
    message_area: Rect,
    *,
    lane_left: float,
    lane_right: float,
    lane_w: float,
    drop_top_clipped: bool,
    drop_bottom_clipped: bool,
) -> list[ForwardCandidate]:
    if not bubbles:
        return []

    full_padded = [
        Rect(b.rect.x - 4.0, b.rect.y, b.rect.width + 8.0, b.rect.height + 2.0)
        for b in bubbles
    ]
    owned_ids = set(voice_owned_ids)
    inside_by_idx: list[list[OCRTextBox]] = [[] for _ in bubbles]
    for box in ocr_boxes:
        if id(box) in voice_owned_ids:
            continue
        cx, cy = box.rect.center
        for idx_b, padded in enumerate(full_padded):
            if padded.contains_point(cx, cy):
                inside_by_idx[idx_b].append(box)
                owned_ids.add(id(box))
                break

    start_idx, end_idx = 0, len(bubbles)
    if (
        drop_top_clipped
        and start_idx < end_idx
        and bubbles[start_idx].rect.y <= message_area.y + 4.0
        and (
            (end_idx - start_idx) >= 2
            or bubbles[start_idx].rect.height < message_area.height * 0.75
        )
    ):
        start_idx += 1
    if (
        drop_bottom_clipped
        and start_idx < end_idx
        and bubbles[end_idx - 1].rect.bottom >= message_area.bottom - 4.0
        and bubbles[end_idx - 1].rect.height < message_area.height * 0.48
    ):
        end_idx -= 1

    bare_cands = [
        box
        for box in ocr_boxes
        if id(box) not in owned_ids
        and box.text
        and box.text.strip()
        and box.rect.center[0] >= lane_left
        and box.rect.x >= lane_left - 4.0
        and box.rect.right <= message_area.right - 12.0
    ]
    bare_lines = (
        _cluster_and_merge_lines(bare_cands, cy_tolerance=5.0, max_gap=48.0)
        if bare_cands
        else []
    )
    other_flags = [
        b.has_header_avatar
        for b in bubbles
        if b.sender == "OTHER" and b.has_header_avatar is not None
    ]
    any_hdr_true = any(f is True for f in other_flags)
    all_hdr_false = bool(other_flags) and all(f is False for f in other_flags)

    px = rgb.load()
    clamped_ma = message_area.clamp(float(rgb.width), float(rgb.height))
    y_top = max(0, int(clamped_ma.y) + 1)
    y_bot = min(rgb.height, int(clamped_ma.bottom) - 1)
    min_card_w = max(110.0, min(185.0, lane_w * 0.45))

    out: list[ForwardCandidate] = []
    for b_idx in range(start_idx, end_idx):
        bubble = bubbles[b_idx]
        rect = bubble.rect
        inside = inside_by_idx[b_idx]
        merged_lines = (
            tuple(
                _cluster_and_merge_lines(
                    inside, cy_tolerance=7.0, max_gap=max(24.0, rect.width)
                )
            )
            if inside
            else ()
        )
        text = (
            unwrap_bubble_lines(merged_lines, rect, message_area)[0]
            if merged_lines
            else ""
        )
        prev_rect = bubbles[b_idx - 1].rect if b_idx > 0 else None

        if (
            prev_rect is not None
            and 0.0 <= (rect.y - prev_rect.bottom) <= 14.0
            and rect.height <= 46.0
        ):
            has_own_av = (
                _has_distinct_lower_avatar(
                    px, bg_rgb, bubbles[b_idx - 1], rect, clamped_ma,
                    int(lane_left), int(lane_right), rgb.width, y_top, y_bot,
                )
                if px is not None
                else False
            )
            first_ln = text.splitlines()[0].strip() if text else ""
            if not has_own_av and (
                _NESTED_QUOTE_FOOTER_RE.match(first_ln)
                or rect.width < prev_rect.width - 6.0
            ):
                continue

        if (
            bubble.sender == "UNKNOWN"
            and text
            and rect.height <= 92.0
            and abs(rect.center[0] - message_area.center[0]) <= 28.0
            and (
                _is_non_nickname_canvas_label(text)
                or all(
                    _is_non_nickname_canvas_label(ln)
                    for ln in text.splitlines()
                    if ln.strip()
                )
            )
        ):
            continue

        sender_name = _match_other_bubble_sender_name(
            bubble,
            prev_rect,
            bare_lines,
            message_area,
            drop_top_clipped=drop_top_clipped,
            any_header_avatar_true=any_hdr_true,
            all_known_header_avatar_false=all_hdr_false,
        )
        cand = _classify_single_bubble(
            snapshot, rgb, bg_rgb, bubble, rect, inside, merged_lines, text,
            sender_name, message_area, lane_w, min_card_w,
        )
        if cand is not None:
            out.append(cand)
    return out


def _classify_single_bubble(
    snapshot: WindowSnapshot,
    rgb: Image.Image,
    bg_rgb: tuple[int, int, int],
    bubble: DetectedBubble,
    rect: Rect,
    inside: list[OCRTextBox],
    merged_lines: tuple[OCRTextBox, ...],
    text: str,
    sender_name: str | None,
    message_area: Rect,
    lane_w: float,
    min_card_w: float,
) -> ForwardCandidate | None:
    if text:
        loc_msg = LocatedChatMessage(
            sender=bubble.sender,
            text=text,
            bubble_rect=rect,
            line_boxes=merged_lines,
            sender_name=sender_name,
        )
        fwd_card = detect_forwarded_card(
            loc_msg, rgb, message_area, cg_image=snapshot.cg_image
        )
        if fwd_card is not None:
            return ForwardCandidate(
                bubble_rect=rect,
                sender=bubble.sender,
                kind="card",
                text=text,
                line_boxes=merged_lines,
                sender_name=sender_name,
            )

    stats = _sample_bubble_surface_stats(rgb, rect, merged_lines)
    if (
        stats["orange_ratio"] >= 0.30
        and text
        and min_card_w <= rect.width <= 338.0
        and 50.0 <= rect.height <= 138.0
        and (
            _RED_PACKET_OR_TRANSFER_RE.search(text) is not None
            or (
                len(merged_lines) >= 2
                and has_card_footer_hairline(
                    rgb, rect, merged_lines[-2].rect.bottom, merged_lines[-1].rect.y,
                    cg_image=snapshot.cg_image,
                )
            )
        )
    ):
        return ForwardCandidate(
            bubble_rect=rect,
            sender=bubble.sender,
            kind="red_packet",
            text=text,
            line_boxes=merged_lines,
            sender_name=sender_name,
        )

    if 22.0 <= rect.height <= 50.0 and rect.width <= 280.0:
        if text and _VOICE_DURATION_RE.match(text.strip()):
            return ForwardCandidate(
                bubble_rect=rect,
                sender=bubble.sender,
                kind="voice",
                text=text,
                line_boxes=merged_lines,
                sender_name=sender_name,
            )
        if (
            not text
            and rect.height <= 46.0
            and stats["flat_ratio"] >= 0.82
            and (
                stats["border_green_ratio"] >= 0.72
                or stats["border_light_neutral"] >= 0.82
                or stats["border_dark_neutral"] >= 0.82
            )
        ):
            return ForwardCandidate(
                bubble_rect=rect,
                sender=bubble.sender,
                kind="voice",
                text=format_voice_placeholder(None),
                line_boxes=merged_lines,
                sender_name=sender_name,
            )

    is_video_overlay = (
        len(merged_lines) == 1
        and bool(_VIDEO_DURATION_RE.match(merged_lines[0].text.strip()))
        and merged_lines[0].rect.center[0] >= rect.center[0] - 8.0
        and merged_lines[0].rect.center[1] >= rect.bottom - 32.0
    )
    if (not text or is_video_overlay) and _has_center_video_play_badge(rgb, rect):
        return ForwardCandidate(
            bubble_rect=rect,
            sender=bubble.sender,
            kind="video",
            text=text or "[Video]",
            line_boxes=merged_lines,
            sender_name=sender_name,
        )

    is_file, filename_hint, is_expired = _classify_file_card_candidate(
        rgb, rect, merged_lines, inside, lane_w, stats, cg_image=snapshot.cg_image
    )
    if is_file:
        return ForwardCandidate(
            bubble_rect=rect,
            sender=bubble.sender,
            kind="file",
            text=text or (filename_hint or "[File]"),
            filename_hint=filename_hint,
            line_boxes=merged_lines,
            sender_name=sender_name,
            is_expired_card=is_expired,
        )

    if (
        len(merged_lines) >= 2
        and stats["border_green_ratio"] < 0.30
        and (
            _NON_FILE_CARD_FOOTER_RE.match(merged_lines[-1].text.strip())
            or (
                stats["flat_ratio"] >= 0.62
                and has_card_footer_hairline(
                    rgb, rect, merged_lines[-2].rect.bottom, merged_lines[-1].rect.y,
                    cg_image=snapshot.cg_image,
                )
            )
        )
    ):
        return ForwardCandidate(
            bubble_rect=rect,
            sender=bubble.sender,
            kind="card",
            text=text,
            line_boxes=merged_lines,
            sender_name=sender_name,
        )

    if not text:
        if _is_transparent_irregular_sticker(rgb, rect, bg_rgb):
            return None
        return ForwardCandidate(
            bubble_rect=rect,
            sender=bubble.sender,
            kind="image",
            text="[Image]",
            line_boxes=merged_lines,
            sender_name=sender_name,
        )

    if (
        stats["border_green_ratio"] >= 0.68
        and stats["green_ratio"] >= 0.50
        and stats["green_uniformity"] >= 0.80
    ) or (
        bubble.sender == "OTHER"
        and _is_forward_other_text_bubble(rect, merged_lines, bg_rgb, stats)
    ):
        return ForwardCandidate(
            bubble_rect=rect,
            sender=bubble.sender,
            kind="text",
            text=text,
            line_boxes=merged_lines,
            sender_name=sender_name,
        )

    return ForwardCandidate(
        bubble_rect=rect,
        sender=bubble.sender,
        kind="image",
        text=text,
        line_boxes=merged_lines,
        sender_name=sender_name,
    )


def score_forward_candidate(
    cand: ForwardCandidate,
    *,
    message_type: ForwardMessageType,
    sender: SenderLabel | None,
    query: str | None,
) -> int:
    """Score `cand` (`3` = primary match, `1` = nested quote footer match, `0` = no match)."""
    if sender is not None and cand.sender != sender:
        return 0
    if message_type != "any" and cand.kind != message_type:
        return 0
    if query is None:
        return 3

    if cand.kind == "file":
        mc = MediaCandidate(
            bubble_rect=cand.bubble_rect,
            sender=cand.sender,
            inferred_type="file",
            matched_text=cand.text,
            filename_hint=cand.filename_hint,
            line_boxes=cand.line_boxes,
            sender_name=cand.sender_name,
            is_expired_card=cand.is_expired_card,
        )
        return 3 if candidate_matches_query(mc, query) else 0

    loc = LocatedChatMessage(
        sender=cand.sender,
        text=cand.text,
        bubble_rect=cand.bubble_rect,
        line_boxes=cand.line_boxes,
        sender_name=cand.sender_name,
        is_voice=(cand.kind == "voice"),
    )
    tier = score_quote_candidate(loc, query, quote_sender=sender)
    if tier > 0:
        return tier

    nq = normalize_quote_query(query).casefold()
    if cand.kind in ("image", "card", "video") and not is_short_quote_query(nq):
        mc_other = MediaCandidate(
            bubble_rect=cand.bubble_rect,
            sender=cand.sender,
            inferred_type="image",
            matched_text=cand.text,
            filename_hint=cand.filename_hint,
            line_boxes=cand.line_boxes,
        )
        if candidate_matches_query(mc_other, query):
            return 3
    return 0


def compute_forward_right_click_point(
    cand: ForwardCandidate,
    message_area: Rect,
    *,
    secondary: bool = False,
) -> tuple[float, float]:
    """Compute a safe window-local `(lx, ly)` inside `cand.bubble_rect` for right-clicking."""
    if cand.kind == "text":
        loc = LocatedChatMessage(
            sender=cand.sender,
            text=cand.text,
            bubble_rect=cand.bubble_rect,
            line_boxes=cand.line_boxes,
            sender_name=cand.sender_name,
        )
        return compute_safe_bubble_right_click_point(loc, message_area)

    if cand.kind == "file":
        mc = MediaCandidate(
            bubble_rect=cand.bubble_rect,
            sender=cand.sender,
            inferred_type="file",
            matched_text=cand.text,
            filename_hint=cand.filename_hint,
            line_boxes=cand.line_boxes,
        )
        return compute_media_right_click_point(mc, message_area, secondary=secondary)

    vx0 = max(message_area.x + 6.0, cand.bubble_rect.x)
    vy0 = max(message_area.y + 6.0, cand.bubble_rect.y)
    vx1 = min(message_area.right - 12.0, cand.bubble_rect.right)
    vy1 = min(message_area.bottom - 6.0, cand.bubble_rect.bottom)
    vw, vh = vx1 - vx0, vy1 - vy0
    if vw <= 8.0 or vh <= 8.0:
        return cand.bubble_rect.center

    if cand.kind == "card":
        fx = 0.36 if secondary else 0.28
        fy = 0.45 if secondary else 0.30
        return (
            vx0 + max(12.0, min(vw - 12.0, vw * fx)),
            vy0 + max(10.0, min(vh - 10.0, vh * fy)),
        )

    # For `image` and `video`, prefer the upper-left quadrant so the center circular
    # play/download overlay button and bottom-right video duration badge are avoided.
    fx = 0.46 if secondary else 0.28
    fy = 0.62 if secondary else 0.28
    return (
        vx0 + max(10.0, min(vw - 10.0, vw * fx)),
        vy0 + max(10.0, min(vh - 10.0, vh * fy)),
    )


def classify_forward_context_menu(
    boxes: list[OCRTextBox],
    *,
    from_overlay_window: bool,
    stage1_kind: CandidateKind,
    point_resolver: Callable[[Rect], tuple[float, float]] | None = None,
) -> ForwardMenuVerdict:
    """Classify a right-click context menu and locate `'Forward...'` / `'转发...'`."""
    resolve_pt = point_resolver or (lambda r: r.center)
    menu_texts = tuple(b.text.strip() for b in boxes if b.text and b.text.strip())
    known_hits = sum(1 for b in boxes if matches_menu_label(b.text, _KNOWN_MENU_LABELS))
    fwd_box = next(
        (b for b in boxes if matches_menu_label(b.text, _FORWARD_MENU_LABELS)),
        None,
    )
    menu_detected = (
        (from_overlay_window and (known_hits >= 1 or fwd_box is not None))
        or known_hits >= 2
    )
    if not menu_detected:
        return ForwardMenuVerdict(menu_detected=False)

    if any(matches_menu_label(b.text, _VOICE_EXCLUSIVE_LABELS) for b in boxes):
        return ForwardMenuVerdict(
            menu_detected=True,
            reject_code="voice_not_forwardable",
            reject_reason="voice_message",
            menu_items=menu_texts,
        )
    if any(matches_menu_label(b.text, _UPLOAD_IN_PROGRESS_LABELS) for b in boxes):
        return ForwardMenuVerdict(
            menu_detected=True,
            reject_code="message_not_forwardable",
            reject_reason="uploading",
            menu_items=menu_texts,
        )

    if fwd_box is None:
        if any(
            matches_menu_label(b.text, _DOWNLOAD_TRIGGER_LABELS | _PAUSE_DOWNLOAD_LABELS)
            for b in boxes
        ):
            return ForwardMenuVerdict(
                menu_detected=True,
                reject_code="message_not_downloaded",
                reject_reason="not_downloaded",
                menu_items=menu_texts,
            )
        return ForwardMenuVerdict(
            menu_detected=True,
            reject_code="message_not_forwardable",
            reject_reason="unsupported_type",
            menu_items=menu_texts,
        )

    if any(matches_menu_label(b.text, _VIDEO_EXCLUSIVE_LABELS) for b in boxes):
        resolved: ResolvedForwardMessageType = "video"
    elif any(matches_menu_label(b.text, _STRICT_FILE_MENU_LABELS) for b in boxes):
        resolved = "file"
    elif any(matches_menu_label(b.text, _FILE_OPEN_EXCLUSIVE_LABELS) for b in boxes) and (
        stage1_kind != "card"
        or any(matches_menu_label(b.text, _FILE_MENU_COMPANION_LABELS) for b in boxes)
    ):
        resolved = "file"
    elif any(matches_menu_label(b.text, _TRUE_STRICT_IMAGE_MENU_LABELS) for b in boxes):
        resolved = "image"
    elif any(matches_menu_label(b.text, _FILE_OPEN_WITH_ONLY_LABELS) for b in boxes):
        resolved = "file"
    elif any(matches_menu_label(b.text, _EDIT_MENU_LABELS) for b in boxes):
        resolved = "image"
    elif any(matches_menu_label(b.text, _SAVE_AS_MENU_LABELS) for b in boxes):
        resolved = stage1_kind if stage1_kind in ("file", "video") else "image"
    elif stage1_kind in ("text", "image", "file", "card", "video"):
        resolved = stage1_kind
    else:
        resolved = "text"

    return ForwardMenuVerdict(
        menu_detected=True,
        forward_point=resolve_pt(fwd_box.rect),
        resolved_type=resolved,
        menu_items=menu_texts,
    )


def _capture_forward_context_menu(
    pid: int,
    main_wid: int,
    pre_overlay_ids: set[int],
    click_sx: float,
    click_sy: float,
    stage1_kind: CandidateKind,
    *,
    timeout: float = 1.1,
) -> ForwardMenuVerdict:
    deadline = time.monotonic() + timeout
    max_polls = max(2, int(timeout / 0.10) + 2)
    last_neg_sig: bytes | None = None
    pending_reject: ForwardMenuVerdict | None = None

    for _ in range(max_polls):
        overlays = list_wechat_overlay_windows(
            pid,
            min_width=60.0,
            min_height=28.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_overlay_ids,
        )
        near: list[tuple[float, dict[str, Any]]] = []
        for ov in overlays:
            b: Rect = ov["bounds"]
            dx = max(0.0, b.x - click_sx, click_sx - b.right)
            dy = max(0.0, b.y - click_sy, click_sy - b.bottom)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= 140.0 and b.width <= 360.0 and b.height <= 620.0:
                near.append((dist, ov))
        near.sort(key=lambda pair: pair[0])

        for _, ov in near:
            ov_snap = capture_window(ov)
            ov_boxes = ocr_region(ov_snap)
            verdict = classify_forward_context_menu(
                ov_boxes,
                from_overlay_window=True,
                stage1_kind=stage1_kind,
                point_resolver=ov_snap.rect_to_screen_center,
            )
            if verdict.menu_detected:
                if verdict.forward_point is not None:
                    return verdict
                if pending_reject is not None or time.monotonic() >= deadline:
                    return verdict
                pending_reject = verdict
                break

        if pending_reject is not None:
            time.sleep(0.08)
            continue

        main_win = find_wechat_window_by_id(pid, main_wid)
        if main_win is not None:
            main_snap = capture_window(main_win)
            lx = click_sx - main_snap.bounds.x
            ly = click_sy - main_snap.bounds.y
            crop = Rect(lx - 170.0, ly - 240.0, 340.0, 480.0).clamp(
                main_snap.bounds.width, main_snap.bounds.height
            )
            if crop.width >= 60.0 and crop.height >= 40.0:
                sig = compute_region_signature(main_snap.image_1x, crop)
                if not signatures_match(sig, last_neg_sig):
                    c_boxes = ocr_region(main_snap, crop)
                    verdict = classify_forward_context_menu(
                        c_boxes,
                        from_overlay_window=False,
                        stage1_kind=stage1_kind,
                        point_resolver=main_snap.rect_to_screen_center,
                    )
                    if verdict.menu_detected:
                        return verdict
                    last_neg_sig = sig

        if time.monotonic() >= deadline:
            break
        time.sleep(0.10)

    return pending_reject or ForwardMenuVerdict(menu_detected=False)


def _find_target_candidate_in_history(
    pid: int,
    main_wid: int,
    req: ForwardRequest,
    initial_snap: WindowSnapshot,
    initial_ma: Rect,
    upward_sign: int,
    scroll_state: _ForwardScrollState,
) -> tuple[ForwardCandidate, WindowSnapshot, Rect]:
    """
    Scan upward from the bottom of chat history to locate the `req.occurrence`-th newest
    candidate matching `req`, updating `scroll_state` in-place before any exception.
    """
    snapshot = initial_snap
    message_area = initial_ma
    scrolls = 0
    moved_steps = 0
    seen_physical: list[tuple[SenderLabel, str, str, float, float]] = []
    matched_count = 0
    first_tier1: tuple[ForwardCandidate, int] | None = None
    target_hit: ForwardCandidate | None = None

    while True:
        visible = locate_visible_forward_candidates(
            snapshot,
            message_area,
            drop_top_clipped=False,
            drop_bottom_clipped=scroll_state.viewport_moved,
        )
        can_scroll_more = (not scroll_state.at_top) and (scrolls < MAX_FORWARD_HISTORY_SCROLLS)
        skipped_top = False

        for cand in reversed(visible):
            if (
                can_scroll_more
                and cand.bubble_rect.y <= message_area.y + 4.0
                and cand.bubble_rect.bottom < message_area.bottom - 4.0
            ):
                skipped_top = True
                continue

            norm_key = normalize_quote_query(cand.filename_hint or cand.text).casefold()
            y0, y1 = cand.bubble_rect.y, cand.bubble_rect.bottom
            already = any(
                s_sender == cand.sender
                and s_kind == cand.kind
                and (min(y1, sy1) - max(y0, sy0) >= -16.0)
                and (abs(y1 - sy1) <= 24.0 or abs(y0 - sy0) <= 24.0)
                and (
                    s_key == norm_key
                    or (
                        min(len(s_key), len(norm_key)) >= 6
                        and (s_key in norm_key or norm_key in s_key)
                    )
                    or (
                        min(len(s_key), len(norm_key)) >= 8
                        and SequenceMatcher(None, s_key, norm_key).ratio() >= 0.88
                    )
                )
                for s_sender, s_kind, s_key, sy0, sy1 in seen_physical
            )
            if already:
                continue
            seen_physical.append((cand.sender, cand.kind, norm_key, y0, y1))

            tier = score_forward_candidate(
                cand,
                message_type=req.message_type,
                sender=req.sender,
                query=req.query,
            )
            if tier >= 3:
                matched_count += 1
                if matched_count == req.occurrence:
                    target_hit = cand
                    break
            elif tier == 1 and req.occurrence == 1 and first_tier1 is None:
                first_tier1 = (cand, moved_steps)

        if target_hit is not None or scroll_state.at_top or scrolls >= MAX_FORWARD_HISTORY_SCROLLS:
            break

        prev_prof = compute_row_profile(snapshot.image_1x, message_area)
        prev_sig = _message_area_signature(snapshot.image_1x, message_area)
        post_scroll(
            snapshot.rect_to_screen_center(message_area),
            upward_sign * _compute_upward_step_units(message_area),
        )
        scrolls += 1
        time.sleep(0.24)

        main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
        next_snap = capture_window(main_win)
        if next_snap.image_1x.size != snapshot.image_1x.size:
            new_layout = detect_main_window_layout(next_snap.image_1x)
            if new_layout.message_area is not None:
                message_area = new_layout.message_area
        next_prof = compute_row_profile(next_snap.image_1x, message_area)
        shift_dy = estimate_vertical_shift(prev_prof, next_prof, max_shift_ratio=0.72)
        next_sig = _message_area_signature(next_snap.image_1x, message_area)
        if shift_dy <= 0 and signatures_match(next_sig, prev_sig):
            scroll_state.at_top = True
            snapshot = next_snap
            if not skipped_top:
                break
        else:
            scroll_state.viewport_moved = True
            scroll_state.at_bottom = False
            moved_steps += 1
            eff_dy = float(max(0, shift_dy))
            seen_physical = [
                (ss, sk, st, sy0 + eff_dy, sy1 + eff_dy)
                for ss, sk, st, sy0, sy1 in seen_physical
            ]
            snapshot = next_snap

    if target_hit is None and first_tier1 is not None and req.occurrence == 1:
        t1_cand, t1_step = first_tier1
        if moved_steps == t1_step:
            target_hit = t1_cand
        else:
            snapshot, message_area = _scroll_down_until_bottom(
                pid, snapshot, message_area, -upward_sign, max_rounds=18
            )
            scroll_state.viewport_moved = False
            scroll_state.at_bottom = True
            scroll_state.at_top = False
            for _ in range(t1_step):
                post_scroll(
                    snapshot.rect_to_screen_center(message_area),
                    upward_sign * _compute_upward_step_units(message_area),
                )
                scroll_state.viewport_moved = True
                scroll_state.at_bottom = False
                time.sleep(0.24)
                main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
                snapshot = capture_window(main_win)
            for cand in reversed(locate_visible_forward_candidates(snapshot, message_area)):
                if (
                    score_forward_candidate(
                        cand,
                        message_type=req.message_type,
                        sender=req.sender,
                        query=req.query,
                    )
                    >= 1
                ):
                    target_hit = cand
                    break

    if target_hit is None:
        q_desc = f" matching {req.query!r}" if req.query else ""
        s_desc = f" from {req.sender}" if req.sender else ""
        raise ForwardMessageError(
            "message_not_found",
            f"Could not find {req.message_type} message{q_desc}{s_desc} "
            f"(occurrence={req.occurrence}) in recent chat history.",
        )

    return target_hit, snapshot, message_area


def _nudge_candidate_into_view(
    pid: int,
    main_wid: int,
    cand: ForwardCandidate,
    req: ForwardRequest,
    snapshot: WindowSnapshot,
    message_area: Rect,
    upward_sign: int,
    scroll_state: _ForwardScrollState,
) -> tuple[ForwardCandidate, WindowSnapshot, Rect]:
    """Nudge chat viewport if `cand` is clipped near top/bottom of `message_area`."""
    downward_sign = -upward_sign
    for _ in range(2):
        nudge_px = compute_bubble_nudge_px(
            cand.bubble_rect,
            message_area,
            at_top=scroll_state.at_top,
            at_bottom=scroll_state.at_bottom,
        )
        if abs(nudge_px) < 4.0:
            break
        prev_prof = compute_row_profile(snapshot.image_1x, message_area)
        prev_sig = _message_area_signature(snapshot.image_1x, message_area)
        nudge_units = compute_scroll_lines(abs(nudge_px), min_lines=1, max_lines=24)
        nudge_sign = upward_sign if nudge_px > 0 else downward_sign
        post_scroll(
            snapshot.rect_to_screen_center(message_area), nudge_sign * nudge_units
        )
        time.sleep(0.22)
        main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
        next_snap = capture_window(main_win)
        next_sig = _message_area_signature(next_snap.image_1x, message_area)
        if signatures_match(next_sig, prev_sig):
            snapshot = next_snap
            break

        scroll_state.viewport_moved = True
        scroll_state.at_top = False
        scroll_state.at_bottom = False
        next_prof = compute_row_profile(next_snap.image_1x, message_area)
        measured_dy = float(
            estimate_vertical_shift(prev_prof, next_prof, max_shift_ratio=0.72)
        )
        actual_dy = measured_dy if abs(measured_dy) >= 2.0 else nudge_px
        snapshot = next_snap
        expected_cy = cand.bubble_rect.center[1] + actual_dy
        max_dist = max(48.0, cand.bubble_rect.height * 0.85 + abs(nudge_px) * 0.6)
        best: ForwardCandidate | None = None
        best_dist = float("inf")
        for item in locate_visible_forward_candidates(snapshot, message_area):
            if (
                score_forward_candidate(
                    item,
                    message_type=req.message_type,
                    sender=req.sender,
                    query=req.query,
                )
                <= 0
            ):
                continue
            dist = abs(item.bubble_rect.center[1] - expected_cy)
            if dist <= max_dist and dist < best_dist:
                best_dist = dist
                best = item
        if best is not None:
            cand = best
    return cand, snapshot, message_area


def _looks_like_session_picker(boxes: list[OCRTextBox], bounds: Rect) -> bool:
    """Return True when `boxes` and `bounds` match `mmui::SessionPickerWindow`."""
    if bounds.width < 480.0 or bounds.height < 360.0:
        return False
    for box in boxes:
        raw_txt = box.text.strip()
        txt = raw_txt.casefold()
        if not txt:
            continue
        if matches_menu_label(raw_txt, _SEARCH_PLACEHOLDER_LABELS) and box.rect.y < 110.0:
            return True
        if any(cue in txt for cue in _PICKER_HEADER_CUES):
            return True
        if txt in _CANCEL_BUTTON_LABELS and box.rect.y >= bounds.height - 96.0:
            return True
    return False


def _classify_alert_boxes(boxes: list[OCRTextBox]) -> tuple[str, str, dict[str, Any]] | None:
    """Detect WeChat modal alerts spawned on `Forward...`, recipient click, or `Send`."""
    joined = " ".join(b.text.strip() for b in boxes if b.text and b.text.strip())
    if not joined:
        return None
    lowered = joined.casefold()
    if any(p in lowered for p in _UNDOWNLOADED_ALERT_PHRASES):
        return (
            "message_not_downloaded",
            f"WeChat cannot forward this item because its content is not downloaded or has expired ({joined}). "
            "Call `download_chat_media` (or open the item in WeChat) first, then retry.",
            {"wechat_notice": joined},
        )
    if any(p in lowered for p in _RECALLED_ALERT_PHRASES):
        return (
            "message_recalled",
            f"WeChat reported that the target message was recalled and cannot be forwarded ({joined}).",
            {"wechat_notice": joined},
        )
    if any(p in lowered for p in _CONTACT_CARD_GROUP_ALERT_PHRASES):
        return (
            "forward_rejected_by_wechat",
            f"WeChat blocked forwarding a personal contact card to a group chat ({joined}).",
            {"reason": "contact_card_group_forbidden", "wechat_notice": joined},
        )
    return None


def _dismiss_alert_window(
    win_info: dict[str, Any],
    boxes: list[OCRTextBox] | None = None,
    *,
    pid: int | None = None,
) -> None:
    """Dismiss a small WeChat alert/notice dialog via its OK/Got-it/Cancel button or Escape."""
    eff_pid = (
        int(pid)
        if pid is not None
        else int(_wx_ax._get_running_wechat_pid(required=False) or 0)
    )
    alert_wid = int(win_info.get("window_id", 0))
    with target_window_context(eff_pid, alert_wid):
        try:
            snap = capture_window(win_info)
            eff_boxes = boxes if boxes is not None else ocr_region(snap)
            btn = next(
                (
                    b
                    for b in sorted(
                        eff_boxes, key=lambda item: item.rect.y, reverse=True
                    )
                    if b.text.strip().casefold() in _ALERT_DISMISS_LABELS
                ),
                None,
            )
            if btn is not None:
                sx, sy = snap.rect_to_screen_center(btn.rect)
                click_screen_point(sx, sy)
                time.sleep(0.12)
                return
        except Exception as exc:  # noqa: BLE001
            logger.debug("Alert button click fallback to Escape: %s", exc)
        press_escape()
        time.sleep(0.10)


def _has_same_bounds_sibling(
    pid: int, target_wid: int, bounds: Rect, *, tol: float = 12.0
) -> bool:
    """Return True when another visible WeChat window shares `(x, y, width, height)` within `tol`."""
    for win in list_all_wechat_cgwindows(pid, min_width=160.0, min_height=72.0):
        if int(win["window_id"]) == target_wid:
            continue
        wb: Rect = win["bounds"]
        if (
            abs(wb.x - bounds.x) <= tol
            and abs(wb.y - bounds.y) <= tol
            and abs(wb.width - bounds.width) <= tol
            and abs(wb.height - bounds.height) <= tol
        ):
            return True
    return False


def _raise_picker_if_needed(
    pid: int, picker_wid: int, target_win: dict[str, Any]
) -> None:
    """Raise `target_win` only when `picker_wid` is not already top-most and has distinct bounds."""
    wins = list_all_wechat_cgwindows(pid, min_width=160.0, min_height=72.0)
    if wins and int(wins[0]["window_id"]) == picker_wid:
        return
    if _has_same_bounds_sibling(pid, picker_wid, target_win["bounds"]):
        return
    _raise_window_by_id(pid, target_win)


def _wait_for_session_picker_or_alert(
    pid: int,
    main_wid: int,
    pre_wids: set[int],
    *,
    timeout: float = 2.8,
) -> tuple[int, WindowSnapshot, list[OCRTextBox]]:
    """
    Poll all `layer >= 0` WeChat windows after clicking `Forward...` to discover either
    `mmui::SessionPickerWindow` (which shares `MAIN_WINDOW_TITLES` at `layer == 0` or `101`)
    or a blocking WeChat alert modal.
    """
    excluded = set(pre_wids) | {main_wid}
    deadline = time.monotonic() + timeout
    max_polls = max(3, int(timeout / 0.10) + 2)

    for _ in range(max_polls):
        new_wins = list_all_wechat_cgwindows(
            pid,
            min_width=160.0,
            min_height=72.0,
            exclude_window_ids=excluded,
        )
        for win in new_wins:
            try:
                snap = capture_window(win)
            except RuntimeError as exc:
                if find_wechat_operation_error(exc) is not None:
                    raise
                continue
            boxes = ocr_region(snap)
            alert = _classify_alert_boxes(boxes)
            if alert is not None:
                _dismiss_alert_window(win, boxes)
                raise ForwardMessageError(alert[0], alert[1], alert[2])

            if _looks_like_session_picker(boxes, win["bounds"]):
                wid = int(win["window_id"])
                time.sleep(0.10)
                refreshed = find_wechat_window_by_id(pid, wid)
                active_win = refreshed if refreshed is not None else win
                if refreshed is not None and refreshed["bounds"] != win["bounds"]:
                    snap = capture_window(refreshed)
                    boxes = ocr_region(snap)
                _raise_picker_if_needed(pid, wid, active_win)
                logger.info(
                    "Opened SessionPickerWindow wid=%s title=%r layer=%s bounds=%s",
                    wid,
                    active_win.get("title"),
                    active_win.get("layer"),
                    active_win.get("bounds"),
                )
                logger.debug(
                    "SessionPickerWindow initial OCR boxes: %s",
                    [
                        (b.text, round(b.rect.x, 1), round(b.rect.y, 1), round(b.rect.width, 1), round(b.rect.height, 1))
                        for b in boxes
                    ],
                )
                return wid, snap, boxes

            # Small modal notice lacking picker controls
            if win["bounds"].width < 480.0 and win["bounds"].height < 320.0:
                has_dismiss = any(
                    b.text.strip().casefold() in _ALERT_DISMISS_LABELS for b in boxes
                )
                if has_dismiss:
                    notice = " ".join(b.text.strip() for b in boxes if b.text.strip())
                    _dismiss_alert_window(win, boxes)
                    raise ForwardMessageError(
                        "forward_rejected_by_wechat",
                        f"WeChat displayed an alert instead of opening the forward dialog: {notice}",
                        {"reason": "wechat_alert", "wechat_notice": notice},
                    )

        if time.monotonic() >= deadline:
            break
        time.sleep(0.10)

    raise ForwardMessageError(
        "forward_dialog_not_found",
        "WeChat recipient picker dialog (`SessionPickerWindow`) did not appear after clicking 'Forward...'.",
    )


def detect_session_picker_layout(
    image_1x: Image.Image,
    boxes: list[OCRTextBox] | None = None,
) -> SessionPickerLayout:
    """
    Detect the left search/list pane (`SPMasterView`) and right selection/action pane
    (`SPDetailView`) of `mmui::SessionPickerWindow` across default `744x560` and
    window-manager-resized frames.
    """
    w, h = image_1x.size
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    raw = rgb.tobytes()

    y0 = min(max(16, h - 16), 64)
    y1 = max(y0 + 16, h - 64)
    y_samples = range(y0, y1, max(2, (y1 - y0) // 120))
    vx_min = min(180, max(80, w // 4))
    vx_max = max(vx_min + 24, w - 200)

    split_col = _find_vertical_divider(
        raw,
        w,
        x_min=vx_min,
        x_max=vx_max,
        y_samples=y_samples,
        min_edge_ratio=0.72,
        require_bg_step=0.0,
        min_edge_diff=2,
    )
    split_x = float(
        split_col
        if split_col is not None
        else (float(w - 400) if w >= 744 else round(w * 0.4624))
    )
    split_x = max(160.0, min(float(w - 160), split_x))
    search_bottom = min(float(h) * 0.25, 68.0)

    search_click_local = (max(48.0, min(150.0, split_x * 0.42)), 44.0)
    if boxes:
        s_box = next(
            (
                b
                for b in boxes
                if b.rect.x < split_x - 20.0
                and b.rect.y < 110.0
                and (
                    matches_menu_label(b.text, _SEARCH_PLACEHOLDER_LABELS)
                    or any(
                        b.text.strip().casefold().endswith(lbl)
                        and len(b.text.strip()) <= len(lbl) + 4
                        for lbl in _SEARCH_PLACEHOLDER_LABELS
                    )
                )
            ),
            None,
        )
        if s_box is not None:
            search_click_local = (
                max(44.0, min(split_x - 42.0, s_box.rect.x + 22.0)),
                max(18.0, min(96.0, s_box.rect.center[1])),
            )
            search_bottom = max(search_bottom, min(104.0, s_box.rect.bottom + 12.0))

    left_search_bar = Rect(0.0, 0.0, split_x, search_bottom)
    left_list = Rect(0.0, search_bottom, split_x, max(1.0, float(h) - search_bottom))
    right_w = max(1.0, float(w) - split_x - 1.0)
    right_pane = Rect(split_x + 1.0, 0.0, right_w, float(h))
    bar_h = min(72.0, float(h))
    right_bottom_bar = Rect(split_x + 1.0, max(0.0, float(h) - bar_h), right_w, bar_h)

    return SessionPickerLayout(
        window_size=(w, h),
        split_x=split_x,
        search_bottom=search_bottom,
        left_search_bar=left_search_bar,
        left_list=left_list,
        right_pane=right_pane,
        right_bottom_bar=right_bottom_bar,
        search_click_local=search_click_local,
    )


def _is_row_checkbox_green(image_1x: Image.Image, row_cy: float) -> bool:
    """
    Check whether the `16x16` selection checkbox strictly left of the avatar column
    (`x in [6, 34]`) exhibits WeChat's active `#07C160` green checkmark fill.
    """
    roi = Rect(6.0, max(0.0, row_cy - 11.0), 28.0, 22.0)
    green_hits, total = count_wechat_green_in_rect(image_1x, roi, step_x=1, step_y=1)
    return total > 0 and (green_hits / total) >= 0.08


def extract_picker_left_rows(
    picker_snap: WindowSnapshot,
    layout: SessionPickerLayout,
    boxes: list[OCRTextBox],
) -> tuple[list[PickerLeftRow], list[PickerViewAllLink]]:
    """
    Parse left-pane OCR boxes into primary selectable contact/group rows and `'View All'`
    expansion links, filtering section headers, action items, avatar glyphs, and subtitles.
    """
    left_raw = [
        b
        for b in boxes
        if b.rect.center[0] < layout.split_x - 4.0
        and b.rect.center[1] >= layout.search_bottom - 2.0
        and b.text
        and b.text.strip()
    ]
    if not left_raw:
        return [], []

    def _can_merge(prev: OCRTextBox, cur: OCRTextBox, gap: float) -> bool:
        if prev.rect.x >= 66.0 and cur.rect.x >= 66.0:
            return True
        if prev.rect.x < 66.0 and cur.rect.x < 66.0:
            return True
        combined = _join_adjacent_text(prev.text, cur.text, gap).strip()
        return is_view_all_text(combined) or combined.casefold() in _PICKER_SECTION_MAP

    merged = _cluster_and_merge_lines(
        left_raw, cy_tolerance=6.5, max_gap=16.0, can_merge=_can_merge
    )
    merged.sort(key=lambda b: (b.rect.y, b.rect.x))

    rows: list[PickerLeftRow] = []
    view_all_links: list[PickerViewAllLink] = []
    current_section: str | None = None
    last_card_y: float | None = None

    for box in merged:
        txt = " ".join(box.text.strip().split())
        if not txt:
            continue
        folded = txt.casefold()

        if is_view_all_text(txt):
            view_all_links.append(
                PickerViewAllLink(text=txt, rect=box.rect, section=current_section)
            )
            last_card_y = None
            continue

        canonical_sec = _PICKER_SECTION_MAP.get(folded)
        if canonical_sec is not None and (
            box.rect.x < 66.0
            or not is_primary_or_highlight_text_box(
                picker_snap.image_1x,
                box.rect,
                dark_min_bright=175,
                light_max_dark=120,
            )
        ):
            current_section = canonical_sec
            last_card_y = None
            continue

        # Selectable contact/group titles sit to the right of `[checkbox] + [avatar]`
        # (`x >= 70pt`), whereas horizontal Recent Forwards labels and search prompt
        # banners (`'Select friends related to ...'`) start at `x < 70pt`.
        if box.rect.x < 70.0:
            continue

        if folded in _PICKER_ACTION_ROW_LABELS or _PICKER_NO_RESULTS_RE.match(txt):
            last_card_y = None
            continue

        if any(folded.startswith(pref.casefold()) for pref in SEARCH_SUBTITLE_PREFIXES):
            continue

        # In `SessionPickerWindow`, distinct rows have a 50..60pt vertical stride, whereas
        # secondary subtitles (`Include:...` / nickname) sit 11..31pt below line 1.
        if last_card_y is not None and 10.0 <= (box.rect.y - last_card_y) <= 31.0:
            continue

        rows.append(
            PickerLeftRow(
                title=txt,
                rect=box.rect,
                section=current_section,
                checkbox_checked=_is_row_checkbox_green(
                    picker_snap.image_1x, box.rect.center[1]
                ),
                emoji_edges=detect_title_edge_emoji_pixels(
                    picker_snap.image_1x,
                    box.rect,
                    col_min_x=70.0,
                    col_max_x=max(90.0, layout.split_x - 12.0),
                ),
            )
        )
        last_card_y = box.rect.y

    return rows, view_all_links


def inspect_picker_right_pane(
    picker_snap: WindowSnapshot,
    layout: SessionPickerLayout,
    boxes: list[OCRTextBox],
) -> PickerRightState:
    """Parse right-pane header count, selected recipient list, leave-message box, and buttons."""
    right_raw = [
        b
        for b in boxes
        if b.rect.center[0] > layout.split_x + 4.0 and b.text and b.text.strip()
    ]
    merged = (
        _cluster_and_merge_lines(right_raw, cy_tolerance=6.5, max_gap=18.0)
        if right_raw
        else []
    )
    merged.sort(key=lambda b: (b.rect.y, b.rect.x))

    w, h = picker_snap.image_1x.size
    header_count: int | None = None
    selected_titles: list[str] = []
    leave_box: OCRTextBox | None = None
    cancel_box: OCRTextBox | None = None
    send_box: OCRTextBox | None = None
    send_label: str | None = None
    send_btn_count: int | None = None

    leave_y: float | None = None
    for box in merged:
        folded_pre = " ".join(box.text.strip().split()).casefold()
        if box.rect.center[1] >= float(h) * 0.55 and any(
            p in folded_pre for p in _LEAVE_MESSAGE_PHRASES
        ):
            leave_y = box.rect.y
            break
    selected_list_max_y = (
        min(float(h) - 108.0, leave_y - 54.0)
        if leave_y is not None
        else float(h) - 156.0
    )

    for box in merged:
        txt = " ".join(box.text.strip().split())
        if not txt:
            continue
        folded = txt.casefold()
        cy = box.rect.center[1]

        m_hdr = _SELECTED_HEADER_COUNT_RE.search(txt)
        if m_hdr is not None and cy <= 96.0:
            raw_n = m_hdr.group(1) or m_hdr.group(2)
            if raw_n is not None:
                header_count = int(raw_n)
            continue

        if cy >= float(h) - 76.0:
            if folded in _CANCEL_BUTTON_LABELS:
                cancel_box = box
                continue
            m_cnt = _SEND_BTN_COUNT_RE.match(txt)
            if m_cnt is not None:
                send_box = box
                send_label = txt
                send_btn_count = int(m_cnt.group(1))
                continue
            if _SEND_BTN_SINGLE_RE.match(txt):
                send_box = box
                send_label = txt
                send_btn_count = None
                continue

        if cy >= float(h) * 0.55 and any(p in folded for p in _LEAVE_MESSAGE_PHRASES):
            leave_box = box
            continue

        if (
            52.0 <= cy <= selected_list_max_y
            and box.rect.x >= layout.split_x + 42.0
        ):
            is_right_edge_close_icon = txt in ("×", "✕", "✖") or (
                txt in ("x", "X") and box.rect.x >= float(w) - 64.0
            )
            if any(cue in folded for cue in _PICKER_HEADER_CUES) or is_right_edge_close_icon:
                continue
            if box.rect.right >= float(w) - 48.0:
                cleaned_sel = re.sub(r"(?:\s+[xX]|\s*[×✕✖])\s*$", "", txt).strip()
            else:
                cleaned_sel = re.sub(r"\s*[×✕✖]\s*$", "", txt).strip()
            if cleaned_sel:
                selected_titles.append(cleaned_sel)

    send_is_green = False
    if send_box is not None:
        probe = Rect(
            max(layout.split_x + 4.0, send_box.rect.x - 14.0),
            max(0.0, send_box.rect.y - 7.0),
            send_box.rect.width + 28.0,
            send_box.rect.height + 14.0,
        ).clamp(float(w), float(h))
        g_hits, g_tot = count_wechat_green_in_rect(picker_snap.image_1x, probe)
        send_is_green = g_tot > 0 and (g_hits / g_tot) >= 0.08

    return PickerRightState(
        header_selected_count=header_count,
        selected_titles=tuple(selected_titles),
        leave_message_box=leave_box,
        cancel_box=cancel_box,
        send_box=send_box,
        send_label=send_label,
        send_button_count=send_btn_count,
        send_is_green=send_is_green,
    )


def _row_exact_match_tier(row: PickerLeftRow, target_name: str) -> int:
    """
    Score exact equivalence between `row.title` and `target_name`:
    - `3`: exact case-sensitive match
    - `2`: exact case-insensitive match or `FILE_TRANSFER_NAMES` alias
    - `1`: exact match after stripping trailing group member count `(N)`
    - `0`: non-match (substrings and fuzzy matches are strictly rejected)
    """
    if row.section in ("Official Accounts",):
        return 0
    r_clean = row.title.strip()
    t_clean = target_name.strip()
    if not r_clean or not t_clean:
        return 0
    if r_clean == t_clean:
        return 3
    if is_same_chat_name(
        r_clean,
        t_clean,
        allow_file_transfer_alias=True,
        current_edges=row.emoji_edges,
    ):
        return 2
    norm_r = _wx_ax._normalize_chat_title(r_clean)
    norm_t = _wx_ax._normalize_chat_title(t_clean)
    if norm_r and norm_t and is_same_chat_name(
        norm_r,
        norm_t,
        allow_file_transfer_alias=False,
        current_edges=row.emoji_edges,
    ):
        return 1
    return 0


def _summarize_picker_candidates(rows: list[PickerLeftRow]) -> dict[str, list[str]]:
    contacts: list[str] = []
    groups: list[str] = []
    for row in rows:
        if row.section == "Group Chats":
            if row.title not in groups:
                groups.append(row.title)
        elif row.section != "Official Accounts":
            if row.title not in contacts:
                contacts.append(row.title)
    return {"contacts": contacts[:15], "group_chats": groups[:15]}


def _effective_right_selected_count(right_state: PickerRightState) -> int | None:
    if right_state.send_button_count is not None:
        return right_state.send_button_count
    if right_state.header_selected_count is not None:
        return right_state.header_selected_count
    if right_state.send_is_green:
        return max(1, len(right_state.selected_titles))
    if right_state.send_box is not None and not right_state.send_is_green:
        return 0
    return None


def _recipient_in_right_pane(right_state: PickerRightState, target_name: str, row_title: str) -> bool:
    for sel in right_state.selected_titles:
        if is_same_chat_name(sel, target_name) or is_same_chat_name(sel, row_title):
            return True
        norm_s = _wx_ax._normalize_chat_title(sel)
        norm_t = _wx_ax._normalize_chat_title(target_name)
        if norm_s and norm_t and is_same_chat_name(norm_s, norm_t):
            return True
    return False


def _search_queries_for_recipient(target_name: str) -> tuple[str, ...]:
    """Return ordered search queries to try for `target_name` (including File Transfer aliases and emoji-OCR stripped stems)."""
    cleaned = target_name.strip()
    if cleaned.casefold() in FILE_TRANSFER_NAMES:
        queries: list[str] = [cleaned]
        for alt in ("filehelper", "File", "文件传输助手"):
            if alt.casefold() != cleaned.casefold() and alt not in queries:
                queries.append(alt)
        return tuple(queries)
    from .chat_title_utils import build_search_queries_for_chat_name

    built = [
        q for q, _ in build_search_queries_for_chat_name(cleaned, zero_candidates_on_first=False)
    ]
    return tuple(built) if built else (cleaned,)


def _search_and_select_single_recipient(
    pid: int,
    main_wid: int,
    picker_wid: int,
    pre_wids: set[int],
    target_name: str,
    expected_before: int,
    verified_so_far: list[str],
    picker_snap: WindowSnapshot,
    layout: SessionPickerLayout,
) -> tuple[str, int, WindowSnapshot, SessionPickerLayout, list[OCRTextBox]]:
    """
    Search for `target_name` in `SessionPickerWindow`, enforce the 4-layer anti-misfire
    guard (structural filtering, exact-only match, ambiguity/toggle-uncheck guard, and
    right-pane increment verification), and return updated state.
    """
    latest_snap = picker_snap
    latest_layout = layout
    latest_boxes: list[OCRTextBox] = []
    latest_rows: list[PickerLeftRow] = []
    latest_view_all: list[PickerViewAllLink] = []
    collected_rows: list[PickerLeftRow] = []

    for query_term in _search_queries_for_recipient(target_name):
        sx, sy = latest_snap.to_screen_point(*latest_layout.search_click_local)
        click_screen_point(sx, sy)
        time.sleep(0.08)
        clear_focused_text()
        paste_text(query_term, select_all=True)

        def _probe_search_rows() -> bool | None:
            nonlocal latest_snap, latest_layout, latest_boxes, latest_rows, latest_view_all
            p_win = find_wechat_window_by_id(pid, picker_wid)
            if p_win is None:
                raise ForwardMessageError(
                    "forward_dialog_not_found",
                    "Forward recipient picker window closed unexpectedly during search.",
                )
            latest_snap = capture_window(p_win)
            latest_boxes = ocr_region(latest_snap)
            if latest_snap.image_1x.size != latest_layout.window_size:
                latest_layout = detect_session_picker_layout(latest_snap.image_1x, latest_boxes)
            latest_rows, latest_view_all = extract_picker_left_rows(
                latest_snap, latest_layout, latest_boxes
            )
            if any(_row_exact_match_tier(r, target_name) > 0 for r in latest_rows):
                return True
            if any(_PICKER_NO_RESULTS_RE.match(b.text.strip()) for b in latest_boxes):
                return True
            return None

        poll_until(_probe_search_rows, timeout=0.75, interval=0.14, sleep_first=True)
        logger.debug(
            "SessionPickerWindow query=%r target=%r search_click=%s split_x=%.1f rows=%s",
            query_term,
            target_name,
            latest_layout.search_click_local,
            latest_layout.split_x,
            [(r.title, r.section, r.checkbox_checked, round(r.rect.x, 1), round(r.rect.y, 1)) for r in latest_rows],
        )
        collected_rows.extend(latest_rows)
        if any(_row_exact_match_tier(r, target_name) > 0 for r in latest_rows) or latest_view_all:
            break

    expanded_sections: set[str] = set()
    expanded_unknown_va: list[tuple[str, float]] = []
    scroll_idx = 0
    while True:
        scored = [
            (_row_exact_match_tier(row, target_name), row)
            for row in latest_rows
        ]
        best_tier = max((t for t, _ in scored), default=0)
        if best_tier > 0:
            winners = [row for t, row in scored if t == best_tier]
            # Deduplicate identical visual coordinates within 12pt
            unique_winners: list[PickerLeftRow] = []
            for w_row in winners:
                if not any(abs(w_row.rect.center[1] - u.rect.center[1]) <= 12.0 for u in unique_winners):
                    unique_winners.append(w_row)

            if len(unique_winners) >= 2:
                raise ForwardMessageError(
                    "ambiguous_recipient",
                    f"Multiple exact matches found for recipient {target_name!r} in the forward picker; "
                    "disambiguate the contact/group remark before forwarding.",
                    {
                        "failed_recipient": target_name,
                        "verified_recipients": list(verified_so_far),
                        "matches": [
                            {"title": r.title, "section": r.section} for r in unique_winners
                        ],
                    },
                )

            chosen = unique_winners[0]
            right_before = inspect_picker_right_pane(latest_snap, latest_layout, latest_boxes)
            already_selected = expected_before > 0 and (
                chosen.checkbox_checked
                or any(
                    is_same_chat_name(chosen.title, prev, allow_file_transfer_alias=True)
                    for prev in verified_so_far
                )
                or any(
                    is_same_chat_name(sel, chosen.title, allow_file_transfer_alias=True)
                    for sel in right_before.selected_titles
                )
            )
            if already_selected:
                logger.info(
                    "Recipient %r (%r) already selected in SessionPickerWindow; skipping toggle click",
                    target_name,
                    chosen.title,
                )
                return (
                    chosen.title,
                    expected_before,
                    latest_snap,
                    latest_layout,
                    latest_boxes,
                )

            click_lx = max(
                76.0,
                min(
                    latest_layout.split_x - 20.0,
                    chosen.rect.x + min(64.0, chosen.rect.width * 0.45),
                ),
            )
            click_sx, click_sy = latest_snap.to_screen_point(click_lx, chosen.rect.center[1])
            click_screen_point(click_sx, click_sy)

            expected_after = expected_before + 1
            verified_snap = latest_snap
            verified_boxes = latest_boxes

            def _probe_selected() -> bool | None:
                nonlocal verified_snap, verified_boxes, latest_layout
                _check_post_action_alerts(pid, main_wid, picker_wid, pre_wids)
                p_win = find_wechat_window_by_id(pid, picker_wid)
                if p_win is None:
                    raise ForwardMessageError(
                        "forward_dialog_not_found",
                        "Forward recipient picker window closed unexpectedly after clicking recipient.",
                    )
                verified_snap = capture_window(p_win)
                verified_boxes = ocr_region(verified_snap)
                if verified_snap.image_1x.size != latest_layout.window_size:
                    latest_layout = detect_session_picker_layout(
                        verified_snap.image_1x, verified_boxes
                    )
                r_state = inspect_picker_right_pane(
                    verified_snap, latest_layout, verified_boxes
                )
                cnt = _effective_right_selected_count(r_state)
                row_green = _is_row_checkbox_green(
                    verified_snap.image_1x, chosen.rect.center[1]
                )
                in_right = _recipient_in_right_pane(r_state, target_name, chosen.title)
                if r_state.send_is_green and (
                    cnt == expected_after or (expected_after == 1 and (row_green or in_right))
                ):
                    return True
                return None

            ok_sel = poll_until(_probe_selected, timeout=1.2, interval=0.10, sleep_first=True)
            if not ok_sel:
                raise ForwardMessageError(
                    "recipient_selection_failed",
                    f"Clicked {chosen.title!r} in the forward dialog, but right-pane selection count "
                    f"did not advance to {expected_after}.",
                    {
                        "failed_recipient": target_name,
                        "verified_recipients": list(verified_so_far),
                    },
                )
            return (
                chosen.title,
                expected_after,
                verified_snap,
                latest_layout,
                verified_boxes,
            )

        next_va: PickerViewAllLink | None = None
        for va in latest_view_all:
            if va.section is not None:
                if va.section not in expanded_sections:
                    next_va = va
                    break
            else:
                norm_va = " ".join(va.text.strip().split()).casefold()
                cy_va = va.rect.center[1]
                if not any(
                    t == norm_va and abs(cy_va - py) <= 18.0
                    for t, py in expanded_unknown_va
                ):
                    next_va = va
                    break

        if next_va is not None and (len(expanded_sections) + len(expanded_unknown_va)) < 3:
            va_sx, va_sy = latest_snap.rect_to_screen_center(next_va.rect)
            click_screen_point(va_sx, va_sy)
            if next_va.section is not None:
                expanded_sections.add(next_va.section)
            else:
                expanded_unknown_va.append(
                    (" ".join(next_va.text.strip().split()).casefold(), next_va.rect.center[1])
                )
            time.sleep(0.26)
        elif scroll_idx < MAX_PICKER_LEFT_SCROLLS and latest_rows:
            scroll_idx += 1
            prev_sig = compute_region_signature(latest_snap.image_1x, latest_layout.left_list)
            list_center = latest_snap.rect_to_screen_center(latest_layout.left_list)
            down_lines = compute_scroll_lines(
                latest_layout.left_list.height * 0.48, min_lines=3, max_lines=14
            )
            up_sign = _wx_ax.get_upward_scroll_sign(
                window_info={"window_id": picker_wid, "bounds": latest_snap.bounds},
                scroll_area=latest_layout.left_list,
            )
            post_scroll(list_center, (-up_sign) * down_lines)
            time.sleep(0.22)
            p_win = find_wechat_window_by_id(pid, picker_wid)
            if p_win is None:
                break
            next_snap = capture_window(p_win)
            if signatures_match(
                compute_region_signature(next_snap.image_1x, latest_layout.left_list),
                prev_sig,
            ):
                break
            latest_snap = next_snap
            latest_boxes = ocr_region(latest_snap)
            latest_rows, latest_view_all = extract_picker_left_rows(
                latest_snap, latest_layout, latest_boxes
            )
            collected_rows.extend(latest_rows)
            continue
        else:
            break

        p_win = find_wechat_window_by_id(pid, picker_wid)
        if p_win is None:
            break
        latest_snap = capture_window(p_win)
        latest_boxes = ocr_region(latest_snap)
        latest_rows, latest_view_all = extract_picker_left_rows(
            latest_snap, latest_layout, latest_boxes
        )
        collected_rows.extend(latest_rows)

    raise ForwardMessageError(
        "recipient_not_found",
        f"No exact recipient match for {target_name!r} in WeChat's forward picker. "
        "Select an exact display name from `candidates` (or ask the user to clarify) and retry.",
        {
            "failed_recipient": target_name,
            "verified_recipients": list(verified_so_far),
            "candidates": _summarize_picker_candidates(collected_rows),
        },
    )


def _check_post_action_alerts(
    pid: int,
    main_wid: int,
    picker_wid: int | None,
    pre_wids: set[int],
) -> None:
    """Check for newly spawned WeChat alert windows (`contact_card_group_forbidden`, etc.)."""
    excluded = set(pre_wids) | {main_wid}
    if picker_wid is not None:
        excluded.add(picker_wid)
    for win in list_all_wechat_cgwindows(
        pid, min_width=160.0, min_height=72.0, exclude_window_ids=excluded
    ):
        snap = capture_window(win)
        boxes = ocr_region(snap)
        alert = _classify_alert_boxes(boxes)
        if alert is not None:
            _dismiss_alert_window(win, boxes, pid=pid)
            raise ForwardMessageError(alert[0], alert[1], alert[2])
        if win["bounds"].width < 480.0 and win["bounds"].height < 300.0:
            if any(b.text.strip().casefold() in _ALERT_DISMISS_LABELS for b in boxes):
                notice = " ".join(b.text.strip() for b in boxes if b.text.strip())
                _dismiss_alert_window(win, boxes, pid=pid)
                raise ForwardMessageError(
                    "forward_rejected_by_wechat",
                    f"WeChat rejected forwarding with notice: {notice}",
                    {"reason": "wechat_alert", "wechat_notice": notice},
                )


def _close_session_picker_window(
    pid: int,
    picker_wid: int,
    latest_snap: WindowSnapshot | None = None,
    latest_layout: SessionPickerLayout | None = None,
    latest_boxes: list[OCRTextBox] | None = None,
) -> bool:
    """
    Close `SessionPickerWindow` WITHOUT sending:
    1. Click non-green `'Cancel'` / `'取消'` button in bottom-right bar.
    2. Press `Escape` (up to twice).
    3. Press `AXCloseButton` on matching AXWindow.
    """
    if find_wechat_window_by_id(pid, picker_wid) is None:
        return True

    with target_window_context(pid, picker_wid):
        try:
            p_win = find_wechat_window_by_id(pid, picker_wid)
            if p_win is not None:
                _raise_picker_if_needed(pid, picker_wid, p_win)
                reuse_cached = (
                    latest_snap is not None
                    and latest_snap.window_id == picker_wid
                    and latest_snap.bounds == p_win["bounds"]
                )
                snap = latest_snap if reuse_cached else capture_window(p_win)
                boxes = (
                    latest_boxes
                    if reuse_cached and latest_boxes is not None
                    else ocr_region(snap)
                )
                lay = (
                    latest_layout
                    if reuse_cached and latest_layout is not None
                    else detect_session_picker_layout(snap.image_1x, boxes)
                )
                r_state = inspect_picker_right_pane(snap, lay, boxes)
                if r_state.cancel_box is not None:
                    c_probe = Rect(
                        r_state.cancel_box.rect.x - 8.0,
                        r_state.cancel_box.rect.y - 4.0,
                        r_state.cancel_box.rect.width + 16.0,
                        r_state.cancel_box.rect.height + 8.0,
                    )
                    g_hits, g_tot = count_wechat_green_in_rect(snap.image_1x, c_probe)
                    if g_tot == 0 or (g_hits / g_tot) < 0.05:
                        cx, cy = snap.rect_to_screen_center(r_state.cancel_box.rect)
                        click_screen_point(cx, cy)
                        if poll_until(
                            lambda: True
                            if find_wechat_window_by_id(pid, picker_wid) is None
                            else None,
                            timeout=0.75,
                            interval=0.08,
                            sleep_first=True,
                        ):
                            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("Cancel button click on SessionPickerWindow fell back: %s", exc)

        for _ in range(2):
            p_cur = find_wechat_window_by_id(pid, picker_wid)
            if p_cur is None:
                return True
            _raise_picker_if_needed(pid, picker_wid, p_cur)
            press_escape()
            if poll_until(
                lambda: True
                if find_wechat_window_by_id(pid, picker_wid) is None
                else None,
                timeout=0.55,
                interval=0.08,
                sleep_first=True,
            ):
                return True

        p_win = find_wechat_window_by_id(pid, picker_wid)
        if p_win is not None and not _has_same_bounds_sibling(
            pid, picker_wid, p_win["bounds"]
        ):
            try:
                app_ref = AXUIElementCreateApplication(pid)
                b: Rect = p_win["bounds"]
                for ax_win in ax_get(app_ref, kAXWindowsAttribute) or []:
                    pos = axvalue_to_point(ax_get(ax_win, kAXPositionAttribute))
                    sz = axvalue_to_size(ax_get(ax_win, kAXSizeAttribute))
                    if (
                        pos is not None
                        and sz is not None
                        and abs(pos[0] - b.x) <= 8.0
                        and abs(pos[1] - b.y) <= 8.0
                        and abs(sz[0] - b.width) <= 12.0
                        and abs(sz[1] - b.height) <= 12.0
                    ):
                        close_btn = ax_get(ax_win, kAXCloseButtonAttribute)
                        if close_btn is not None:
                            AXUIElementPerformAction(close_btn, kAXPressAction)
                            break
            except Exception as exc:  # noqa: BLE001
                logger.debug(
                    "AXCloseButton fallback on SessionPickerWindow skipped: %s", exc
                )

        return bool(
            poll_until(
                lambda: True
                if find_wechat_window_by_id(pid, picker_wid) is None
                else None,
                timeout=0.60,
                interval=0.08,
                sleep_first=True,
            )
        )


def _paste_leave_message_and_click_send(
    pid: int,
    main_wid: int,
    picker_wid: int,
    pre_wids: set[int],
    leave_message: str | None,
    expected_selected: int,
    picker_snap: WindowSnapshot,
    layout: SessionPickerLayout,
    boxes: list[OCRTextBox],
) -> str:
    """Optionally paste `leave_message` (without `Return`), verify green Send count, click Send, and confirm closure."""
    r_state = inspect_picker_right_pane(picker_snap, layout, boxes)

    if leave_message:
        if r_state.leave_message_box is not None:
            lm_sx, lm_sy = picker_snap.rect_to_screen_center(r_state.leave_message_box.rect)
        elif r_state.send_box is not None:
            lm_lx = layout.split_x + (picker_snap.bounds.width - layout.split_x) * 0.36
            lm_ly = max(layout.search_bottom + 40.0, r_state.send_box.rect.y - 36.0)
            lm_sx, lm_sy = picker_snap.to_screen_point(lm_lx, lm_ly)
        else:
            lm_lx = layout.split_x + (picker_snap.bounds.width - layout.split_x) * 0.36
            lm_ly = max(layout.search_bottom + 40.0, picker_snap.bounds.height - 88.0)
            lm_sx, lm_sy = picker_snap.to_screen_point(lm_lx, lm_ly)

        click_screen_point(lm_sx, lm_sy)
        time.sleep(0.06)
        clear_focused_text()
        paste_text(leave_message, select_all=False)
        time.sleep(0.10)

        p_win = find_wechat_window_by_id(pid, picker_wid)
        if p_win is None:
            raise ForwardMessageError(
                "forward_dialog_not_found",
                "Forward picker window closed unexpectedly while entering leave_message.",
            )
        picker_snap = capture_window(p_win)
        boxes = ocr_region(picker_snap)
        if picker_snap.image_1x.size != layout.window_size:
            layout = detect_session_picker_layout(picker_snap.image_1x, boxes)
        r_state = inspect_picker_right_pane(picker_snap, layout, boxes)

    if r_state.send_box is None or not r_state.send_is_green:
        raise ForwardMessageError(
            "forward_send_button_unavailable",
            "Forward dialog confirm/Send button was not active (WeChat green) after recipient selection; aborted without sending.",
        )

    if expected_selected >= 2 and r_state.send_button_count != expected_selected:
        raise ForwardMessageError(
            "forward_recipient_count_mismatch",
            f"Forward Send button count ({r_state.send_button_count!r} on {r_state.send_label!r}) "
            f"did not match expected recipient count ({expected_selected}); aborted without sending.",
        )
    if (
        expected_selected == 1
        and r_state.send_button_count is not None
        and r_state.send_button_count != 1
    ):
        raise ForwardMessageError(
            "forward_recipient_count_mismatch",
            f"Forward Send button count ({r_state.send_button_count}) exceeded 1 for single-recipient forward; aborted without sending.",
        )

    send_sx, send_sy = picker_snap.rect_to_screen_center(r_state.send_box.rect)
    send_label = r_state.send_label or "Send"
    click_screen_point(send_sx, send_sy)

    def _probe_closed() -> bool | None:
        _check_post_action_alerts(pid, main_wid, picker_wid, pre_wids)
        if find_wechat_window_by_id(pid, picker_wid) is None:
            return True
        return None

    closed = poll_until(_probe_closed, timeout=3.0, interval=0.10, sleep_first=True)
    if not closed:
        _check_post_action_alerts(pid, main_wid, picker_wid, pre_wids)
        raise ForwardMessageError(
            "forward_send_unconfirmed",
            "Clicked Send in the forward dialog, but the dialog did not close within 3.0s. "
            "Aborting without retrying to prevent duplicate forwarding.",
        )

    time.sleep(0.10)
    _check_post_action_alerts(pid, main_wid, None, pre_wids)
    return send_label


def _format_matched_message_payload(
    cand: ForwardCandidate,
    resolved_type: ResolvedForwardMessageType | None,
) -> dict[str, Any]:
    msg_type: str = resolved_type or (
        cand.kind if cand.kind in ("text", "image", "file", "card", "video") else "text"
    )
    payload: dict[str, Any] = {
        "sender": cand.sender,
        "message_type": msg_type,
        "text": cand.text,
    }
    if cand.sender_name:
        payload["sender_name"] = cand.sender_name
    if cand.filename_hint:
        payload["filename"] = cand.filename_hint
    return payload


def _is_genuine_three_pane_main_layout(image_1x: Image.Image, main_lay: Any) -> bool:
    """
    Verify that `main_lay` comes from a genuine 3-pane WeChat main window rather than
    a 2-pane `SessionPickerWindow` whose left avatar column (`x ~ 44..68`) was mistaken
    for `nav_rail`.
    """
    if main_lay.chat_header is not None or main_lay.composer_area is not None:
        return True
    w, h = image_1x.size
    nav_x = int(round(main_lay.nav_rail.width))
    sb_x = int(round(main_lay.chat_pane.x))
    if nav_x < 48 or sb_x <= nav_x + 12 or w < 240 or h < 160:
        return False
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return False
    y0 = max(56, int(h * 0.08))
    y1 = min(h - 40, int(h * 0.92))
    ys = list(range(y0, max(y0 + 1, y1), 2))
    if len(ys) < 16:
        return False

    xl = max(1, min(w - 2, nav_x - 3))
    xsb = (sb_x - 10) if (sb_x - nav_x) >= 96 else (nav_x + 4)
    xsb = max(1, min(w - 2, xsb))
    nav_col = [px[xl, y] for y in ys]
    sb_col = [px[xsb, y] for y in ys]

    mid = len(ys) // 2
    med_l = (
        sorted(c[0] for c in nav_col)[mid],
        sorted(c[1] for c in nav_col)[mid],
        sorted(c[2] for c in nav_col)[mid],
    )
    med_sb = (
        sorted(c[0] for c in sb_col)[mid],
        sorted(c[1] for c in sb_col)[mid],
        sorted(c[2] for c in sb_col)[mid],
    )
    uniform_ratio = sum(
        1
        for r, g, b in nav_col
        if max(abs(r - med_l[0]), abs(g - med_l[1]), abs(b - med_l[2])) <= 6
    ) / len(nav_col)
    if uniform_ratio < 0.90:
        return False
    return (
        max(
            abs(med_l[0] - med_sb[0]),
            abs(med_l[1] - med_sb[1]),
            abs(med_l[2] - med_sb[2]),
        )
        >= 2
    )


def dismiss_stale_session_pickers(pid: int | None = None) -> int:
    """Close any pre-existing orphan `SessionPickerWindow` left open before a new tool call."""
    eff_pid = pid if pid is not None else _wx_ax._get_running_wechat_pid(required=False)
    if eff_pid is None:
        return 0
    all_wins = list_all_wechat_cgwindows(eff_pid, min_width=480.0, min_height=360.0)
    if len(all_wins) < 2:
        return 0
    activated = pid is not None
    closed_count = 0
    for win in all_wins:
        w_title = str(win.get("title") or "").strip()
        is_picker_titled = is_session_picker_window_title(w_title)
        if not is_picker_titled and is_excluded_main_window_title(w_title):
            continue
        try:
            snap = capture_window(win)
            main_lay = None
            if not is_picker_titled:
                try:
                    cand_lay = detect_main_window_layout(snap.image_1x)
                    if _is_genuine_three_pane_main_layout(snap.image_1x, cand_lay):
                        main_lay = cand_lay
                except (RuntimeError, ValueError):
                    main_lay = None
                if main_lay is not None:
                    continue
            boxes = ocr_region(snap)
            lay = detect_session_picker_layout(snap.image_1x, boxes)
            r_state = inspect_picker_right_pane(snap, lay, boxes)
            top_right_raw = [
                b
                for b in boxes
                if b.rect.center[0] > lay.split_x
                and b.rect.center[1] <= 96.0
                and b.text
                and b.text.strip()
            ]
            top_right_merged = (
                _cluster_and_merge_lines(top_right_raw, cy_tolerance=6.5, max_gap=18.0)
                if top_right_raw
                else []
            )
            has_right_top_header = any(
                any(cue in b.text.strip().casefold() for cue in _PICKER_HEADER_CUES)
                for b in top_right_merged
            )
            has_left_search = any(
                b.rect.x < lay.split_x - 20.0
                and b.rect.y < 110.0
                and (
                    matches_menu_label(b.text, _SEARCH_PLACEHOLDER_LABELS)
                    or any(
                        b.text.strip().casefold().endswith(lbl)
                        and len(b.text.strip()) <= len(lbl) + 4
                        for lbl in _SEARCH_PLACEHOLDER_LABELS
                    )
                )
                for b in boxes
            )
            if is_picker_titled or (
                main_lay is None
                and r_state.cancel_box is not None
                and r_state.send_box is not None
                and (
                    has_right_top_header
                    or r_state.header_selected_count is not None
                    or r_state.leave_message_box is not None
                    or has_left_search
                )
            ):
                if not activated:
                    eff_pid = activate_wechat()
                    activated = True
                logger.info(
                    "Closing pre-existing SessionPickerWindow wid=%s bounds=%s",
                    win["window_id"],
                    win["bounds"],
                )
                if _close_session_picker_window(
                    eff_pid, int(win["window_id"]), snap, lay, boxes
                ):
                    closed_count += 1
        except Exception as exc:  # noqa: BLE001
            logger.debug("Pre-flight SessionPickerWindow check skipped: %s", exc)
    if closed_count > 0:
        invalidate_main_window_cache()
    return closed_count


def forward_message_from_open_chat(
    *,
    resolved_from_chat: str,
    req: ForwardRequest,
    pre_cleaned: bool = False,
) -> dict[str, Any]:
    """
    Execute the end-to-end `forward_message_by_chat` workflow on the currently open
    `resolved_from_chat` window, enforcing `confirm_forward=False` dry-run cancellation
    by default and lossless 5-step `finally` cleanup.
    """
    pid = activate_wechat()
    if not pre_cleaned:
        dismiss_stale_session_pickers(pid)
    main_win = find_main_wechat_window(pid)
    main_wid = int(main_win["window_id"])

    scroll_state = _ForwardScrollState()
    upward_sign = 1
    message_area: Rect | None = None
    menu_may_be_open = False
    picker_wid: int | None = None
    latest_picker_snap: WindowSnapshot | None = None
    latest_picker_layout: SessionPickerLayout | None = None
    latest_picker_boxes: list[OCRTextBox] | None = None
    pre_wids: set[int] = set()

    with preserve_general_pasteboard():
        try:
            with target_window_context(pid, main_wid):
                snapshot, message_area, upward_sign = scroll_to_bottom(pid)
                target_cand, snapshot, message_area = _find_target_candidate_in_history(
                    pid, main_wid, req, snapshot, message_area, upward_sign, scroll_state
                )

                if target_cand.kind == "voice":
                    raise ForwardMessageError(
                        "voice_not_forwardable",
                        "WeChat does not support forwarding voice messages (or voice transcript sub-bubbles). "
                        "Call `fetch_messages_by_chat(transcribe_voice=True)` and send the transcript via "
                        "`reply_to_messages_by_chat` instead.",
                    )
                if target_cand.kind == "red_packet":
                    raise ForwardMessageError(
                        "message_not_forwardable",
                        "WeChat Red Packets and Transfers cannot be forwarded.",
                        {"reason": "red_packet_or_transfer"},
                    )
                if target_cand.is_expired_card:
                    raise ForwardMessageError(
                        "message_not_downloaded",
                        "Target file card has expired or been cleared in WeChat and cannot be forwarded.",
                    )

                target_cand, snapshot, message_area = _nudge_candidate_into_view(
                    pid,
                    main_wid,
                    target_cand,
                    req,
                    snapshot,
                    message_area,
                    upward_sign,
                    scroll_state,
                )

                pre_wids = {
                    int(w["window_id"])
                    for w in list_all_wechat_cgwindows(
                        pid, min_width=32.0, min_height=20.0
                    )
                }
                verdict = ForwardMenuVerdict(menu_detected=False)
                for secondary in (False, True):
                    rc_lx, rc_ly = compute_forward_right_click_point(
                        target_cand, message_area, secondary=secondary
                    )
                    rc_sx, rc_sy = snapshot.to_screen_point(rc_lx, rc_ly)
                    right_click_screen_point(rc_sx, rc_sy)
                    menu_may_be_open = True
                    time.sleep(0.16)
                    verdict = _capture_forward_context_menu(
                        pid,
                        main_wid,
                        pre_wids,
                        rc_sx,
                        rc_sy,
                        target_cand.kind,
                        timeout=1.05,
                    )
                    if verdict.menu_detected:
                        break

                if not verdict.menu_detected:
                    press_escape()
                    time.sleep(0.08)
                    menu_may_be_open = False
                    raise ForwardMessageError(
                        "forward_menu_not_found",
                        "Context menu did not appear after right-clicking target message.",
                    )

                if verdict.forward_point is None:
                    press_escape()
                    time.sleep(0.08)
                    menu_may_be_open = False
                    err_code = verdict.reject_code or "message_not_forwardable"
                    if err_code == "voice_not_forwardable":
                        raise ForwardMessageError(
                            "voice_not_forwardable",
                            "Target bubble is a WeChat voice message without a 'Forward...' action. "
                            "Use `fetch_messages_by_chat(transcribe_voice=True)` + `reply_to_messages_by_chat`.",
                        )
                    if err_code == "message_not_downloaded":
                        raise ForwardMessageError(
                            "message_not_downloaded",
                            "Target media/file has not been downloaded yet in WeChat. "
                            "Call `download_chat_media` first, then retry forwarding.",
                            {"menu_items": list(verdict.menu_items)},
                        )
                    raise ForwardMessageError(
                        err_code,
                        "Target message context menu does not offer a 'Forward...' / '转发...' action.",
                        {
                            "reason": verdict.reject_reason or "unsupported_type",
                            "menu_items": list(verdict.menu_items),
                        },
                    )

                if (
                    req.message_type != "any"
                    and verdict.resolved_type is not None
                    and verdict.resolved_type != req.message_type
                ):
                    press_escape()
                    time.sleep(0.08)
                    menu_may_be_open = False
                    raise ForwardMessageError(
                        "message_type_mismatch",
                        f"Matched bubble opened a {verdict.resolved_type!r} context menu, "
                        f"which does not match requested message_type={req.message_type!r}.",
                        {
                            "expected_message_type": req.message_type,
                            "actual_message_type": verdict.resolved_type,
                            "menu_items": list(verdict.menu_items),
                        },
                    )

                click_screen_point(verdict.forward_point[0], verdict.forward_point[1])
                menu_may_be_open = False
                time.sleep(0.20)

            picker_wid, latest_picker_snap, latest_picker_boxes = (
                _wait_for_session_picker_or_alert(pid, main_wid, pre_wids, timeout=2.8)
            )
            latest_picker_layout = detect_session_picker_layout(
                latest_picker_snap.image_1x, latest_picker_boxes
            )

            verified_recipients: list[str] = []
            expected_selected = 0
            with target_window_context(pid, picker_wid):
                for target_recipient in req.to_chat_names:
                    prev_expected = expected_selected
                    (
                        resolved_rec,
                        expected_selected,
                        latest_picker_snap,
                        latest_picker_layout,
                        latest_picker_boxes,
                    ) = _search_and_select_single_recipient(
                        pid,
                        main_wid,
                        picker_wid,
                        pre_wids,
                        target_recipient,
                        expected_selected,
                        verified_recipients,
                        latest_picker_snap,
                        latest_picker_layout,
                    )
                    if expected_selected > prev_expected and not any(
                        is_same_chat_name(
                            v, resolved_rec, allow_file_transfer_alias=True
                        )
                        for v in verified_recipients
                    ):
                        verified_recipients.append(resolved_rec)

            matched_payload = _format_matched_message_payload(
                target_cand, verdict.resolved_type
            )

            if not req.confirm_forward:
                closed_ok = _close_session_picker_window(
                    pid,
                    picker_wid,
                    latest_picker_snap,
                    latest_picker_layout,
                    latest_picker_boxes,
                )
                if not closed_ok:
                    raise ForwardMessageError(
                        "forward_dialog_close_failed",
                        "Verified target recipients in dry-run mode, but could not confirm closure of the forward dialog.",
                    )
                picker_wid = None
                return {
                    "ok": True,
                    "status": "dry_run",
                    "forwarded": False,
                    "dry_run": True,
                    "requires_confirmation": True,
                    "from_chat_name": resolved_from_chat,
                    "to_chat_names": verified_recipients,
                    "recipient_count": len(verified_recipients),
                    "matched_message": matched_payload,
                    "leave_message": req.leave_message,
                    "next_action": (
                        "Ask the user to confirm forwarding `matched_message` to "
                        "`to_chat_names`, then re-call `forward_message_by_chat` with "
                        "`confirm_forward=True`."
                    ),
                }

            with target_window_context(pid, picker_wid):
                _paste_leave_message_and_click_send(
                    pid,
                    main_wid,
                    picker_wid,
                    pre_wids,
                    req.leave_message,
                    expected_selected,
                    latest_picker_snap,
                    latest_picker_layout,
                    latest_picker_boxes,
                )
            picker_wid = None

            return {
                "ok": True,
                "status": "forwarded",
                "forwarded": True,
                "dry_run": False,
                "requires_confirmation": False,
                "from_chat_name": resolved_from_chat,
                "to_chat_names": verified_recipients,
                "recipient_count": len(verified_recipients),
                "matched_message": matched_payload,
                "leave_message": req.leave_message,
            }
        finally:
            if menu_may_be_open:
                try:
                    press_escape()
                    time.sleep(0.08)
                except Exception:  # noqa: BLE001
                    pass

            if pre_wids:
                try:
                    excluded_cleanup = set(pre_wids) | {main_wid}
                    if picker_wid is not None:
                        excluded_cleanup.add(picker_wid)
                    for lingering in list_all_wechat_cgwindows(
                        pid,
                        min_width=140.0,
                        min_height=64.0,
                        exclude_window_ids=excluded_cleanup,
                    ):
                        if (
                            lingering["bounds"].width < 480.0
                            and lingering["bounds"].height < 320.0
                        ):
                            _dismiss_alert_window(lingering, pid=pid)
                        else:
                            _close_session_picker_window(pid, int(lingering["window_id"]))
                except Exception:  # noqa: BLE001
                    pass

            if picker_wid is not None:
                try:
                    _close_session_picker_window(
                        pid,
                        picker_wid,
                        latest_picker_snap,
                        latest_picker_layout,
                        latest_picker_boxes,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Cleanup close of SessionPickerWindow skipped: %s", exc)

            try:
                ensure_main_window_frontmost(
                    pid,
                    main_wid,
                    main_bounds=main_win.get("bounds"),
                    main_title=str(main_win.get("title") or "Weixin"),
                )
            except Exception as exc:  # noqa: BLE001
                logger.debug("Restoring main WeChat window frontmost skipped: %s", exc)

            if scroll_state.viewport_moved:
                try:
                    m_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
                    cur_snap = capture_window(m_win)
                    eff_ma = message_area
                    if eff_ma is None or cur_snap.image_1x.size != (
                        int(main_win["bounds"].width),
                        int(main_win["bounds"].height),
                    ):
                        cur_layout = detect_main_window_layout(cur_snap.image_1x)
                        if cur_layout.message_area is not None:
                            eff_ma = cur_layout.message_area
                    if eff_ma is not None:
                        with target_window_context(pid, main_wid):
                            _scroll_down_until_bottom(
                                pid,
                                cur_snap,
                                eff_ma,
                                -upward_sign,
                                max_rounds=18,
                            )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Viewport bottom restore after forward skipped: %s", exc)
