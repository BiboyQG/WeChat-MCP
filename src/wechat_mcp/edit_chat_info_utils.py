from __future__ import annotations

import contextlib
from dataclasses import dataclass
import re
import time
from typing import Any, Literal, NoReturn

from PIL import Image

from .wechat_accessibility import (
    FILE_TRANSFER_NAMES,
    _cluster_and_merge_lines,
    activate_wechat,
    clear_focused_text,
    click_screen_point,
    compute_scroll_lines,
    extract_chat_title_from_header,
    find_bottom_action_box,
    get_current_chat_name,
    get_or_capture_main_window,
    get_upward_scroll_sign,
    is_same_chat_name,
    locate_chat_header_more_button,
    matches_menu_label,
    open_chat_for_contact,
    paste_text,
    poll_until,
    post_scroll,
    press_escape,
    press_return,
)
from .wechat_input import (
    passive_click_context,
    require_foreground_session,
    target_window_context,
)
from .wechat_vision import (
    EXCLUDED_MAIN_WINDOW_TITLES,
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    compute_region_signature,
    detect_main_window_layout,
    find_box_matching_phrases,
    find_main_wechat_window,
    is_excluded_main_window_title,
    list_wechat_overlay_windows,
    ocr_region,
)

ChatKind = Literal["contact", "group"]
OpenedDrawer = tuple[WindowSnapshot, Rect, list[OCRTextBox], bool]

_CHAT_INFO_HEADER_LABELS = frozenset({"chat info", "聊天信息"})
_CHAT_INFO_GROUP_HEADER_RE = re.compile(
    r"^(?:chat info|聊天信息)\s*[（(]\s*(\d+)\s*[)）]$", re.IGNORECASE
)
_DRAWER_EXACT_MARKER_LABELS = frozenset(
    {
        "chat info",
        "聊天信息",
        "mute notifications",
        "消息免打扰",
        "pin to top",
        "sticky on top",
        "置顶聊天",
        "find in chat",
        "search chat history",
        "查找聊天内容",
        "save to contacts",
        "保存到通讯录",
        "display member names",
        "display group member names",
        "display members' nicknames",
        "display members’ nicknames",
        "display members nicknames",
        "show group member nicknames",
        "show group member alias",
        "show member names",
        "on-screen names",
        "on screen names",
        "显示群成员昵称",
        "group name",
        "群聊名称",
        "group notice",
        "群公告",
        "my alias in group",
        "alias in group",
        "我在本群的昵称",
        "我在群里的昵称",
        "clear chat history",
        "清空聊天记录",
        "leave group",
        "退出群聊",
        "删除并退出",
        "查看更多群成员",
        "全部群成员",
        "view more members",
        "view all members",
        "show all members",
    }
)
_GROUP_ONLY_SECTION_LABELS = frozenset(
    {
        "group name",
        "群聊名称",
        "group notice",
        "群公告",
        "my alias in group",
        "alias in group",
        "我在本群的昵称",
        "我在群里的昵称",
        "display member names",
        "display group member names",
        "display members' nicknames",
        "display members’ nicknames",
        "display members nicknames",
        "show group member nicknames",
        "show group member alias",
        "show member names",
        "on-screen names",
        "on screen names",
        "显示群成员昵称",
        "save to contacts",
        "保存到通讯录",
        "leave group",
        "删除并退出",
        "退出群聊",
        "group qr code",
        "群二维码",
        "manage group",
        "群管理",
        "查看更多群成员",
        "全部群成员",
        "view more members",
        "view all members",
        "show all members",
    }
)
_CONTACT_PROFILE_KEYWORDS = (
    "weixin id",
    "wechat id",
    "微信号",
    "region:",
    "region",
    "地区：",
    "地区",
    "friend profile",
    "朋友资料",
    "permission settings",
    "设置朋友权限",
    "add remarks",
    "add alias",
    "添加备注",
    "添加备注名",
)
_EDIT_CONTACT_MENU_LABELS = frozenset(
    {
        "edit contact",
        "set remark and tags",
        "set alias and tags",
        "设置备注和标签",
        "设置备注",
    }
)

_GROUP_REMARK_LABELS = frozenset({"remark", "备注"})
_GROUP_REMARK_PLACEHOLDERS = (
    "your group remark is visible only to you",
    "群聊的备注仅自己可见",
)
_GROUP_ALIAS_LABELS = frozenset(
    {
        "my alias in group",
        "alias in group",
        "我在本群的昵称",
        "我在群里的昵称",
    }
)
_CONTACT_REMARK_LABELS = frozenset(
    {
        "remark",
        "remarks",
        "alias",
        "备注",
        "备注名",
    }
)
_CONTACT_REMARK_PLACEHOLDERS = (
    "add alias",
    "add remarks",
    "add remark",
    "set remark",
    "添加备注名",
    "添加备注",
    "设置备注",
)
_CONTACT_DESC_LABELS = frozenset({"description", "描述"})
_CONTACT_DESC_PLACEHOLDERS = (
    "enter more information",
    "添加更多备注信息",
    "添加描述",
)
_KNOWN_OTHER_SECTION_LABELS = frozenset(
    {
        "tag",
        "tags",
        "标签",
        "description",
        "描述",
        "add photo",
        "add image",
        "添加图片",
        "名片或相关图片",
        "permissions",
        "friend permissions",
        "permission settings",
        "朋友权限",
        "设置朋友权限",
        "privacy",
        "隐私",
        "phone",
        "mobile",
        "电话",
        "号码",
        "手机",
        "weixin id",
        "wechat id",
        "微信号",
        "nickname",
        "昵称",
        "region",
        "地区",
        "from",
        "source",
        "来源",
        "mutual groups",
        "groups in common",
        "共同群聊",
        "moments",
        "朋友圈",
        "more info",
        "更多信息",
        "messages",
        "send message",
        "发消息",
        "audio call",
        "语音聊天",
        "video call",
        "视频聊天",
        "display member names",
        "display group member names",
        "display members' nicknames",
        "display members’ nicknames",
        "display members nicknames",
        "show group member nicknames",
        "show group member alias",
        "show member names",
        "on-screen names",
        "on screen names",
        "显示群成员昵称",
        "mute notifications",
        "消息免打扰",
        "pin to top",
        "sticky on top",
        "置顶聊天",
        "save to contacts",
        "保存到通讯录",
        "find in chat",
        "search chat history",
        "查找聊天内容",
        "chat background",
        "设置当前聊天背景",
        "clear chat history",
        "清空聊天记录",
        "report",
        "投诉",
        "leave group",
        "退出群聊",
        "删除并退出",
        "group qr code",
        "群二维码",
        "manage group",
        "群管理",
    }
)

_FORBIDDEN_GROUP_FIELD_LABELS = frozenset(
    {"group name", "群聊名称", "group notice", "群公告"}
)
_FORBIDDEN_GROUP_DIALOG_PHRASES = (
    "edit group name",
    "修改群聊名称",
    "group notice",
    "edit group notice",
    "群公告",
    "编辑群公告",
)
_SAVE_ERROR_PHRASES = (
    "unable to save",
    "modification failed",
    "保存失败",
    "修改失败",
)
_CONFIRM_LABELS = frozenset(
    {"ok", "done", "save", "change", "确定", "完成", "保存", "更改"}
)
_CANCEL_LABELS = frozenset({"cancel", "取消"})


@dataclass
class ChatInfoEditError(RuntimeError):
    """Structured error raised during contact or group chat info editing."""

    error_code: str
    message: str
    extra: dict[str, Any] | None = None

    def __str__(self) -> str:
        return self.message


def normalize_optional_edit_value(
    value: str | None, field_name: str
) -> str | None:
    """
    Validate an optional edit string:
    - `None`: do not modify this field.
    - `""`: explicitly clear this field.
    - Non-empty string with whitespace-only characters: rejected as `invalid_argument`
      so callers pass `""` explicitly when intending to clear.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ChatInfoEditError(
            "invalid_argument", f"{field_name} must be a string or None"
        )
    if value == "":
        return ""
    stripped = value.strip()
    if not stripped:
        raise ChatInfoEditError(
            "invalid_argument",
            f"{field_name} cannot be whitespace-only; pass '' to clear or None to leave unchanged",
        )
    return stripped


def contains_forbidden_group_name_prompt(boxes: list[OCRTextBox]) -> bool:
    """Return True if any OCR box indicates the public 'Edit group name?' modal."""
    return find_box_matching_phrases(boxes, _FORBIDDEN_GROUP_DIALOG_PHRASES) is not None


def find_save_error_notice(boxes: list[OCRTextBox]) -> str | None:
    return find_box_matching_phrases(boxes, _SAVE_ERROR_PHRASES)


def _clean_label_text(text: str) -> str:
    return re.sub(r"[\s:：>＞›]+$", "", text.strip()).strip().casefold()


def _split_inline_label_value(
    text: str, labels: frozenset[str], allow_space: bool = False
) -> tuple[str, str] | None:
    """
    If `text` starts with a label in `labels` followed by `:`/`：` (or whitespace
    when `allow_space=True`), return `(matched_label, remaining_value_text)`.
    """
    raw = text.strip()
    if not raw:
        return None
    sep = r"(?:[\s:：]+)" if allow_space else r"(?:\s*[:：]\s*)"
    for lbl in sorted(labels, key=len, reverse=True):
        if len(lbl) < 2:
            continue
        m = re.match(rf"^{re.escape(lbl)}{sep}(.+)$", raw, flags=re.IGNORECASE)
        if m is not None:
            val = m.group(1).strip().rstrip(">＞›").strip()
            if val:
                return (lbl, val)
    return None


def _matches_section_label(
    text: str, labels: frozenset[str], allow_space: bool = False
) -> bool:
    cleaned = _clean_label_text(text)
    return (
        cleaned in labels
        or _split_inline_label_value(text, labels, allow_space=allow_space) is not None
    )


def classify_drawer_chat_type(
    boxes: list[OCRTextBox],
) -> Literal["contact", "group", "unknown"]:
    """Classify an open `Chat Info` drawer as `'group'`, `'contact'`, or `'unknown'`."""
    merged = _cluster_and_merge_lines(boxes, cy_tolerance=6.5, max_gap=14.0)
    has_drawer_marker = False
    for box in merged:
        raw = box.text.strip()
        cleaned = _clean_label_text(raw)
        if _CHAT_INFO_GROUP_HEADER_RE.match(raw) or _matches_section_label(
            raw, _GROUP_ONLY_SECTION_LABELS
        ):
            return "group"
        if cleaned in _CHAT_INFO_HEADER_LABELS or _matches_section_label(
            raw, _DRAWER_EXACT_MARKER_LABELS
        ):
            has_drawer_marker = True
    return "contact" if has_drawer_marker else "unknown"


def detect_embedded_drawer_rect(
    image_1x: Image.Image,
    main_bounds: Rect,
    right_boxes: list[OCRTextBox],
    *,
    chat_pane_x: float | None = None,
) -> Rect | None:
    """
    Detect an open right-side `Chat Info` drawer rendered inside WeChat's main
    window by verifying exact drawer section labels/title and locating its
    vertical left border inside the chat pane (excluding the left sidebar border).
    """
    merged = _cluster_and_merge_lines(right_boxes, cy_tolerance=6.5, max_gap=14.0)
    has_top_header = False
    marker_boxes: list[OCRTextBox] = []
    for b in merged:
        raw = b.text.strip()
        cleaned = _clean_label_text(raw)
        is_hdr = cleaned in _CHAT_INFO_HEADER_LABELS or bool(
            _CHAT_INFO_GROUP_HEADER_RE.match(raw)
        )
        if is_hdr and b.rect.y < 56.0:
            has_top_header = True
            marker_boxes.append(b)
        elif is_hdr or _matches_section_label(raw, _DRAWER_EXACT_MARKER_LABELS):
            marker_boxes.append(b)

    if not has_top_header and len(marker_boxes) < 2:
        return None

    w, h = image_1x.size
    pane_x: float | None = None
    detected_layout = None
    if chat_pane_x is not None:
        pane_x = float(chat_pane_x)
        min_after_sidebar = int(pane_x) + 12
    else:
        try:
            detected_layout = detect_main_window_layout(image_1x)
            pane_x = float(detected_layout.chat_pane.x)
            min_after_sidebar = int(pane_x) + 12
        except (RuntimeError, ValueError):
            min_after_sidebar = max(120, int(w * 0.25))
    min_drawer_w = min(210, max(150, int(w * 0.22)))
    max_drawer_w = min(350, max(240, int(w * 0.62)))
    x_hi = max(40, w - min_drawer_w)
    y0 = min(h - 10, 56)
    y1 = min(h, max(y0 + 20, h - 24))

    def _scan_drawer_border(x_lo_cand: int) -> int | None:
        x_stop_cand = min(w - 2, max(x_lo_cand, x_hi))
        if not (y1 > y0 + 20 and x_stop_cand > x_lo_cand + 2):
            return None
        strip_x0 = x_lo_cand - 1
        strip_x1 = x_stop_cand + 1
        raw = image_1x.crop((strip_x0, y0, strip_x1, y1)).convert("RGB").tobytes()
        stride = (strip_x1 - strip_x0) * 3
        sample_rows = range(0, y1 - y0, max(3, (y1 - y0) // 48))
        n_rows = max(1, len(sample_rows))
        cand_x: int | None = None
        cand_score = 0.0
        for x in range(x_lo_cand, x_stop_cand):
            col_off = (x - x_lo_cand) * 3
            hits = 0
            for ry in sample_rows:
                off = ry * stride + col_off
                r0, g0, b0 = raw[off], raw[off + 1], raw[off + 2]
                r1, g1, b1 = raw[off + 3], raw[off + 4], raw[off + 5]
                r2, g2, b2 = raw[off + 6], raw[off + 7], raw[off + 8]
                step = max(
                    abs(r1 - r0) + abs(g1 - g0) + abs(b1 - b0),
                    abs(r2 - r1) + abs(g2 - g1) + abs(b2 - b1),
                )
                if step >= 8:
                    hits += 1
            ratio = hits / n_rows
            if ratio >= 0.68 and ratio >= cand_score:
                cand_score = ratio
                cand_x = x
        return cand_x

    best_x = _scan_drawer_border(max(40, min_after_sidebar, w - max_drawer_w))
    if best_x is None and pane_x is not None and (w - pane_x) <= 310.0:
        # Wide sidebar leaving <= 310pt for chat_pane: the ~284pt drawer slides in
        # flush with or slightly overlapping `sidebar_x` (including scrolled frames
        # where top 'Chat Info' title scrolled out or occluded composer_area).
        cand_x = _scan_drawer_border(max(40, w - max_drawer_w))
        if cand_x is not None:
            if not has_top_header and not (
                chat_pane_x is not None and abs(float(cand_x) - float(chat_pane_x)) > 4.0
            ):
                if detected_layout is None:
                    try:
                        detected_layout = detect_main_window_layout(image_1x)
                    except (RuntimeError, ValueError):
                        detected_layout = None
                composer_occluded = (
                    detected_layout is None or detected_layout.composer_area is None
                )
            else:
                composer_occluded = True
            if composer_occluded:
                best_x = cand_x

    if best_x is not None and any(
        b.rect.center[0] >= float(best_x) - 4.0 for b in marker_boxes
    ):
        return Rect(float(best_x), 0.0, float(w - best_x), float(h))

    if has_top_header and len(marker_boxes) >= 2:
        est_w = min(float(w) * 0.56, 280.0) if w < 620 else 284.0
        floor_x = (
            40.0
            if (pane_x is not None and (w - pane_x) <= 310.0)
            else float(min_after_sidebar)
        )
        est_x = max(floor_x, main_bounds.width - est_w)
        if est_x < main_bounds.width - 120.0 and all(
            b.rect.center[0] >= est_x - 8.0 for b in marker_boxes
        ):
            return Rect(est_x, 0.0, main_bounds.width - est_x, main_bounds.height)

    return None


_DRAWER_ACTION_SLOT_LABELS = frozenset(
    {"+", "add", "添加", "-", "remove", "移出"}
)
_NON_PROFILE_MODAL_PHRASES = (
    "start group chat",
    "发起群聊",
    "select contacts",
    "选择联系人",
)


def locate_drawer_first_member_avatar(
    image_1x: Image.Image, drawer_rect: Rect, drawer_boxes: list[OCRTextBox]
) -> tuple[float, float]:
    """
    Locate the top-left slot-0 contact avatar inside a 1-on-1 `Chat Info` drawer
    (works even when chat history has 0 messages), avoiding the adjacent `+` / `Add` button.
    """
    slot_x_max = drawer_rect.x + min(76.0, drawer_rect.width * 0.30)
    header_bottom = drawer_rect.y + 44.0
    ordered_boxes = sorted(
        drawer_boxes,
        key=lambda b: (int(round(b.rect.y / 14.0)), b.rect.x),
    )
    for box in ordered_boxes:
        low = box.text.strip().casefold()
        if low in _CHAT_INFO_HEADER_LABELS or low in _DRAWER_ACTION_SLOT_LABELS:
            continue
        if (
            drawer_rect.x + 6.0 <= box.rect.center[0] <= slot_x_max
            and header_bottom + 28.0 <= box.rect.y <= drawer_rect.y + 168.0
        ):
            # Member caption sits directly beneath the ~40x40 avatar square.
            av_x = max(drawer_rect.x + 24.0, min(slot_x_max - 8.0, box.rect.center[0]))
            av_y = max(header_bottom + 18.0, box.rect.y - 24.0)
            return (av_x, av_y)

    # Pixel-variance fallback when contact nickname is emoji-only (no OCR box).
    w, h = image_1x.size
    x0 = max(0, int(drawer_rect.x + 14.0))
    x1 = min(w, int(min(drawer_rect.x + 76.0, slot_x_max)))
    y0 = max(0, int(drawer_rect.y + 52.0))
    y1 = min(h, int(drawer_rect.y + 118.0))
    if x1 - x0 >= 12 and y1 - y0 >= 12:
        rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
        px = rgb.load()
        if px is not None:
            bg_r, bg_g, bg_b = px[max(0, int(drawer_rect.x + 6.0)), y0]
            sum_x = 0.0
            sum_y = 0.0
            hits = 0
            for y in range(y0, y1, 2):
                for x in range(x0, x1, 2):
                    r, g, b = px[x, y]
                    if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 14:
                        sum_x += x
                        sum_y += y
                        hits += 1
            if hits >= 16:
                return (sum_x / hits, sum_y / hits)

    return (
        drawer_rect.x + min(44.0, drawer_rect.width * 0.18),
        drawer_rect.y + 78.0,
    )


_ALL_KNOWN_SECTION_LABELS = (
    _FORBIDDEN_GROUP_FIELD_LABELS
    | _GROUP_REMARK_LABELS
    | _GROUP_ALIAS_LABELS
    | _CONTACT_REMARK_LABELS
    | _CONTACT_DESC_LABELS
    | _KNOWN_OTHER_SECTION_LABELS
    | _CONFIRM_LABELS
    | _CANCEL_LABELS
)


def _clamp_container_x(container_rect: Rect, x: float, right_pad: float = 34.0) -> float:
    lo = container_rect.x + 14.0
    hi = max(lo, container_rect.right - right_pad)
    return min(max(lo, x), max(lo, container_rect.right - 14.0), hi)


def _same_row_right_value_boxes(
    boxes: list[OCRTextBox], anchor: OCRTextBox
) -> list[OCRTextBox]:
    tol_y = max(8.0, anchor.rect.height * 0.7)
    min_x = anchor.rect.right + 4.0
    anchor_cy = anchor.rect.center[1]
    return [
        ob
        for ob in boxes
        if ob is not anchor
        and bool(ob.text.strip().rstrip(">＞›").strip())
        and abs(ob.rect.center[1] - anchor_cy) <= tol_y
        and ob.rect.x >= min_x
    ]


def locate_drawer_field_value_target(
    boxes: list[OCRTextBox],
    container_rect: Rect,
    target_labels: frozenset[str],
    placeholder_phrases: tuple[str, ...] = (),
    forbid_group_fields: bool = False,
) -> tuple[tuple[float, float], OCRTextBox, str | None] | None:
    """
    Given OCR boxes inside a drawer, profile card, or form, locate a field matching
    `target_labels` (or `placeholder_phrases`) and compute a safe click coordinate
    `(lx, ly)` inside its editable value area (left-biased to avoid clear `×` icons).

    Returns `((lx, ly), anchor_box, current_value_or_none)` or `None` if off-screen.
    Enforces full-section vertical exclusion across forbidden `Group Name` / `Group Notice`
    regions so neither a group named `'备注 ...'` nor a notice body can ever be targeted.
    """
    merged = sorted(
        _cluster_and_merge_lines(boxes, cy_tolerance=6.5, max_gap=14.0),
        key=lambda b: (b.rect.y, b.rect.x),
    )

    forbidden_zones: list[tuple[float, float]] = []
    if forbid_group_fields:
        section_only_labels = (
            _ALL_KNOWN_SECTION_LABELS - _CONFIRM_LABELS - _CANCEL_LABELS
        )
        for b in merged:
            if not _matches_section_label(
                b.text, _FORBIDDEN_GROUP_FIELD_LABELS, allow_space=True
            ):
                continue
            is_notice = _matches_section_label(
                b.text, frozenset({"group notice", "群公告"}), allow_space=True
            )
            has_same_row_val = _split_inline_label_value(
                b.text, _FORBIDDEN_GROUP_FIELD_LABELS, allow_space=True
            ) is not None or bool(_same_row_right_value_boxes(boxes, b))
            min_next_y = b.rect.bottom + (
                2.0 if has_same_row_val else (10.0 if is_notice else 26.0)
            )
            next_hdr = next(
                (
                    nb
                    for nb in merged
                    if nb.rect.y >= min_next_y
                    and nb.rect.center[1] > b.rect.center[1] + 10.0
                    and _clean_label_text(nb.text) in section_only_labels
                ),
                None,
            )
            zone_top = b.rect.y - 10.0
            if next_hdr is not None:
                min_span = 8.0 if (has_same_row_val or is_notice) else 26.0
                zone_bot = max(b.rect.bottom + min_span, next_hdr.rect.y - 4.0)
            elif has_same_row_val:
                zone_bot = b.rect.bottom + 14.0
            else:
                zone_bot = max(b.rect.bottom + 52.0, container_rect.bottom)
            forbidden_zones.append((zone_top, zone_bot))

    def _safe_from_forbidden(cy: float) -> bool:
        if not forbid_group_fields:
            return True
        return all(not (z0 <= cy <= z1) for z0, z1 in forbidden_zones)

    label_box: OCRTextBox | None = None
    for b in merged:
        if not _safe_from_forbidden(b.rect.center[1]):
            continue
        cleaned = _clean_label_text(b.text)
        if cleaned in target_labels or (
            _split_inline_label_value(b.text, target_labels) is not None
        ):
            label_box = b
            break

    if label_box is None and placeholder_phrases:
        for b in merged:
            low = b.text.strip().casefold()
            if any(ph in low for ph in placeholder_phrases) and _safe_from_forbidden(
                b.rect.center[1]
            ):
                click_x = _clamp_container_x(
                    container_rect,
                    max(
                        container_rect.x + 20.0,
                        b.rect.x + min(48.0, b.rect.width * 0.35),
                    ),
                    right_pad=36.0,
                )
                return ((click_x, b.rect.center[1]), b, "")

    if label_box is None:
        return None

    # Check if there is a same-row right-aligned value box vs a stacked value row below.
    same_row_right = _same_row_right_value_boxes(boxes, label_box)
    below_boxes = sorted(
        [
            b
            for b in merged
            if b.rect.y >= label_box.rect.bottom - 2.0
            and b.rect.center[1] > label_box.rect.center[1] + 8.0
        ],
        key=lambda b: b.rect.y,
    )

    next_below = below_boxes[0] if below_boxes else None
    next_is_known_header = (
        _matches_section_label(next_below.text, _ALL_KNOWN_SECTION_LABELS)
        if next_below is not None
        else False
    )

    if same_row_right:
        same_row_right.sort(key=lambda b: b.rect.x)
        val_text = " ".join(
            b.text.strip().rstrip(">＞›").strip() for b in same_row_right
        ).strip()
        click_y = label_box.rect.center[1]
        val_left = same_row_right[0].rect.x
        click_x = _clamp_container_x(
            container_rect,
            max(label_box.rect.right + 14.0, val_left + 20.0),
            right_pad=34.0,
        )
        if not _safe_from_forbidden(click_y):
            return None
        is_ph = any(ph in val_text.casefold() for ph in placeholder_phrases)
        return ((click_x, click_y), label_box, "" if is_ph else val_text)

    inline_pair = _split_inline_label_value(label_box.text, target_labels)
    if inline_pair is not None:
        _, inline_val = inline_pair
        click_y = label_box.rect.center[1]
        click_x = _clamp_container_x(
            container_rect,
            max(
                container_rect.x + container_rect.width * 0.48,
                label_box.rect.x + label_box.rect.width * 0.62,
            ),
            right_pad=34.0,
        )
        if not _safe_from_forbidden(click_y):
            return None
        is_ph = any(ph in inline_val.casefold() for ph in placeholder_phrases)
        return ((click_x, click_y), label_box, "" if is_ph else inline_val)

    if (
        next_below is not None
        and not next_is_known_header
        and (next_below.rect.y - label_box.rect.bottom) <= 34.0
    ):
        click_y = next_below.rect.center[1]
        click_x = _clamp_container_x(
            container_rect,
            max(
                container_rect.x + 20.0,
                next_below.rect.x + min(48.0, next_below.rect.width * 0.35),
            ),
            right_pad=36.0,
        )
        if not _safe_from_forbidden(click_y):
            return None
        val_str = next_below.text.strip().rstrip(">＞›").strip()
        is_ph = any(ph in val_str.casefold() for ph in placeholder_phrases)
        return ((click_x, click_y), label_box, "" if is_ph else val_str)

    # Empty field row: if the next header sits >= 36pt below (stacked empty input box),
    # click below the label; if the next header sits tightly ~18-32pt below (two-column
    # table row with blank right-hand value cell), click to the right of the label.
    gap_to_next = (
        (next_below.rect.y - label_box.rect.bottom) if next_below is not None else 56.0
    )
    if gap_to_next >= 36.0:
        click_y = min(container_rect.bottom - 20.0, label_box.rect.bottom + 18.0)
        click_x = _clamp_container_x(
            container_rect,
            max(container_rect.x + 24.0, container_rect.x + container_rect.width * 0.34),
            right_pad=36.0,
        )
    else:
        click_y = label_box.rect.center[1]
        click_x = _clamp_container_x(
            container_rect,
            max(label_box.rect.right + 20.0, container_rect.x + container_rect.width * 0.58),
            right_pad=34.0,
        )

    if not _safe_from_forbidden(click_y):
        return None
    return ((click_x, click_y), label_box, "")


def _snapshot_overlay_ids(
    pid: int, min_width: float = 80.0, min_height: float = 48.0
) -> set[int]:
    wins = list_wechat_overlay_windows(pid, min_width=min_width, min_height=min_height)
    return {w["window_id"] for w in wins}


def _capture_open_drawer(
    pid: int,
    pre_overlay_ids: set[int],
    *,
    main_snap: WindowSnapshot | None = None,
    chat_pane_x: float | None = None,
    captured_main_out: list[WindowSnapshot] | None = None,
) -> OpenedDrawer | None:
    """
    Capture an open `Chat Info` drawer, returning `(snapshot, drawer_local_rect,
    drawer_boxes, is_overlay_window)` or `None` if not open.
    """
    overlays = list_wechat_overlay_windows(
        pid,
        min_width=180.0,
        min_height=160.0,
        include_aux_layer0=True,
        exclude_window_ids=pre_overlay_ids,
    )
    for ov in sorted(
        overlays, key=lambda w: w["bounds"].width * w["bounds"].height, reverse=True
    ):
        if is_excluded_main_window_title(str(ov.get("title") or "")):
            continue
        ov_snap = capture_window(ov)
        ov_boxes = ocr_region(ov_snap)
        if classify_drawer_chat_type(ov_boxes) != "unknown":
            full_rect = Rect(0.0, 0.0, ov_snap.bounds.width, ov_snap.bounds.height)
            return (ov_snap, full_rect, ov_boxes, True)

    if main_snap is None:
        main_win = find_main_wechat_window(pid)
        main_snap = capture_window(main_win)
    if captured_main_out is not None:
        captured_main_out.append(main_snap)
    probe_w = min(350.0, max(210.0, main_snap.bounds.width * 0.58))
    probe_rect = Rect(
        max(0.0, main_snap.bounds.width - probe_w),
        0.0,
        probe_w,
        main_snap.bounds.height,
    )
    right_boxes = ocr_region(main_snap, probe_rect)
    drawer_rect = detect_embedded_drawer_rect(
        main_snap.image_1x,
        main_snap.bounds,
        right_boxes,
        chat_pane_x=chat_pane_x,
    )
    if drawer_rect is None:
        return None
    filtered = [
        b for b in right_boxes if b.rect.center[0] >= drawer_rect.x - 4.0
    ]
    return (main_snap, drawer_rect, filtered, False)


def _open_chat_info_drawer(
    pid: int,
    *,
    chat_pane_x_out: list[float] | None = None,
) -> tuple[WindowSnapshot, Rect, list[OCRTextBox], bool, tuple[float, float]]:
    """Ensure WeChat's right-side `Chat Info` (`...`) drawer is open and return its state."""
    _, main_snap, layout = get_or_capture_main_window(
        activate_fn=lambda: pid,
        find_window_fn=find_main_wechat_window,
        capture_fn=capture_window,
        layout_fn=detect_main_window_layout,
    )
    if chat_pane_x_out is not None:
        chat_pane_x_out.append(layout.chat_pane.x)
    existing = _capture_open_drawer(
        pid,
        pre_overlay_ids=set(),
        main_snap=main_snap,
        chat_pane_x=layout.chat_pane.x,
    )
    if existing is not None:
        if layout.chat_header is not None:
            more_lx, more_ly = locate_chat_header_more_button(
                main_snap.image_1x, layout.chat_header
            )
            more_screen = main_snap.to_screen_point(more_lx, more_ly)
        else:
            more_screen = main_snap.to_screen_point(
                max(24.0, main_snap.bounds.width - 24.0), 26.0
            )
        return (*existing, more_screen)

    if layout.chat_header is None:
        raise ChatInfoEditError(
            "no_active_chat", "Could not detect an open WeChat chat header on screen"
        )

    more_lx, more_ly = locate_chat_header_more_button(
        main_snap.image_1x, layout.chat_header
    )
    more_screen = main_snap.to_screen_point(more_lx, more_ly)

    pre_overlays = _snapshot_overlay_ids(pid, min_width=120.0, min_height=80.0)
    with passive_click_context():
        click_screen_point(more_screen[0], more_screen[1])
    opened = poll_until(
        lambda: _capture_open_drawer(
            pid,
            pre_overlay_ids=pre_overlays,
            chat_pane_x=layout.chat_pane.x,
        ),
        timeout=1.8,
        interval=0.16,
        sleep_first=True,
    )
    if opened is not None:
        return (*opened, more_screen)

    raise ChatInfoEditError(
        "drawer_open_failed",
        "Clicked top-right '...' button, but WeChat's Chat Info drawer did not appear.",
    )


def _close_drawer_and_overlays(
    pid: int,
    baseline_overlay_ids: set[int],
    more_screen: tuple[float, float],
    *,
    known_open_drawer: OpenedDrawer | None = None,
    chat_pane_x: float | None = None,
) -> WindowSnapshot | None:
    """
    Dismiss any open modal/profile popover and close the `Chat Info` drawer,
    returning the verified drawer-closed main-window snapshot when available.
    """
    dismissed_extra = False
    for _ in range(3):
        extra = list_wechat_overlay_windows(
            pid,
            min_width=80.0,
            min_height=48.0,
            include_aux_layer0=True,
            exclude_window_ids=baseline_overlay_ids,
        )
        if not extra:
            break
        top_win = min(
            enumerate(extra),
            key=lambda pair: (-int(pair[1].get("layer", 0)), pair[0]),
        )[1]
        top_wid = int(top_win.get("window_id", 0))
        if top_wid > 0 and int(top_win.get("layer", 0)) < 20:
            with target_window_context(pid, top_wid):
                press_escape()
        else:
            press_escape()
        dismissed_extra = True
        time.sleep(0.15)

    for attempt in range(2):
        probed_main: list[WindowSnapshot] = []
        if (
            attempt == 0
            and known_open_drawer is not None
            and not (dismissed_extra and known_open_drawer[3])
        ):
            opened: OpenedDrawer | None = known_open_drawer
        else:
            opened = _capture_open_drawer(
                pid,
                pre_overlay_ids=baseline_overlay_ids,
                chat_pane_x=chat_pane_x,
                captured_main_out=probed_main,
            )
        if opened is None:
            return probed_main[-1] if probed_main else None
        snap, drawer_rect, _, is_ov = opened
        with (
            target_window_context(pid, snap.window_id)
            if snap.window_id > 0
            else contextlib.nullcontext()
        ):
            if is_ov:
                press_escape()
            elif attempt == 0:
                pane_left: float | None
                if chat_pane_x is not None:
                    pane_left = float(chat_pane_x)
                else:
                    try:
                        pane_left = float(
                            detect_main_window_layout(snap.image_1x).chat_pane.x
                        )
                    except (RuntimeError, ValueError):
                        pane_left = None
                if pane_left is None:
                    press_escape()
                else:
                    uncovered_w = drawer_rect.x - pane_left
                    safe_ly = min(max(64.0, snap.bounds.height * 0.25), 110.0)
                    if uncovered_w >= 56.0:
                        safe_lx = max(pane_left + 20.0, drawer_rect.x - 32.0)
                        sx, sy = snap.to_screen_point(safe_lx, safe_ly)
                        with passive_click_context():
                            click_screen_point(sx, sy)
                    elif uncovered_w >= 24.0:
                        safe_lx = (pane_left + drawer_rect.x) * 0.5
                        sx, sy = snap.to_screen_point(safe_lx, safe_ly)
                        with passive_click_context():
                            click_screen_point(sx, sy)
                    else:
                        press_escape()
            elif more_screen[0] < snap.bounds.x + drawer_rect.x:
                with passive_click_context():
                    click_screen_point(more_screen[0], more_screen[1])
            else:
                press_escape()
        time.sleep(0.20)
    return None


def _scroll_container_to_field(
    pid: int,
    baseline_overlay_ids: set[int],
    target_labels: frozenset[str],
    placeholder_phrases: tuple[str, ...],
    forbid_group_fields: bool,
    *,
    initial_opened: OpenedDrawer | None = None,
    chat_pane_x: float | None = None,
) -> tuple[WindowSnapshot, Rect, list[OCRTextBox], tuple[float, float], str | None]:
    """Scroll an open `Chat Info` drawer downward if needed until the target field is visible."""
    opened = (
        initial_opened
        if initial_opened is not None
        else _capture_open_drawer(
            pid, pre_overlay_ids=baseline_overlay_ids, chat_pane_x=chat_pane_x
        )
    )
    for step in range(8):
        if opened is None:
            raise ChatInfoEditError(
                "drawer_closed_unexpectedly",
                "Chat Info drawer closed while searching for field.",
            )
        snap, d_rect, d_boxes, is_ov = opened
        found = locate_drawer_field_value_target(
            d_boxes,
            d_rect,
            target_labels=target_labels,
            placeholder_phrases=placeholder_phrases,
            forbid_group_fields=forbid_group_fields,
        )
        if found is not None:
            (lx, ly), _, cur_val = found
            if ly <= d_rect.bottom - 34.0 or step >= 6:
                return (snap, d_rect, d_boxes, (lx, ly), cur_val)

        win_info = (
            {
                "window_id": snap.window_id,
                "title": snap.title,
                "bounds": snap.bounds,
            }
            if is_ov
            else find_main_wechat_window(pid)
        )
        up_sign = get_upward_scroll_sign(win_info, d_rect)
        down_sign = -up_sign
        prev_sig = compute_region_signature(
            snap.image_1x, d_rect, grid_size=(48, 64), insets=(6, 6, 18, 6)
        )
        nudge_px = 72.0 if found is not None else d_rect.height * 0.42
        units = compute_scroll_lines(nudge_px, min_lines=2, max_lines=24)
        scroll_pt = snap.to_screen_point(
            d_rect.center[0], d_rect.y + d_rect.height * 0.62
        )
        post_scroll(scroll_pt, down_sign * units)
        time.sleep(0.24)

        after_opened = _capture_open_drawer(
            pid, pre_overlay_ids=baseline_overlay_ids, chat_pane_x=chat_pane_x
        )
        if after_opened is not None:
            after_sig = compute_region_signature(
                after_opened[0].image_1x,
                after_opened[1],
                grid_size=(48, 64),
                insets=(6, 6, 18, 6),
            )
            if after_sig == prev_sig and found is not None:
                (lx, ly), _, cur_val = found
                return (after_opened[0], after_opened[1], after_opened[2], (lx, ly), cur_val)
            if after_sig == prev_sig and step >= 1:
                break
        opened = after_opened

    raise ChatInfoEditError(
        "field_not_found",
        f"Could not locate field {sorted(target_labels)!r} inside WeChat Chat Info drawer.",
    )


def _write_or_clear_input(value: str) -> None:
    if value == "":
        clear_focused_text()
    else:
        paste_text(value, select_all=True)


def _handle_new_modal_dialog(
    pid: int,
    dialog_win: dict[str, Any],
    value: str,
    forbid_group_name: bool,
    apply_input: bool = True,
    target_labels: frozenset[str] = frozenset(),
    placeholder_phrases: tuple[str, ...] = (),
) -> None:
    """Validate, optionally populate, and confirm a modal edit/confirmation dialog."""
    d_snap = capture_window(dialog_win)
    d_boxes = ocr_region(d_snap)
    if forbid_group_name and contains_forbidden_group_name_prompt(d_boxes):
        with target_window_context(pid, int(dialog_win["window_id"])):
            press_escape()
        time.sleep(0.12)
        raise ChatInfoEditError(
            "safety_abort_group_name",
            "Aborted immediately: WeChat opened a forbidden group name/notice dialog.",
        )

    if apply_input:
        d_rect = Rect(0.0, 0.0, d_snap.bounds.width, d_snap.bounds.height)
        body_min_y = min(38.0, d_snap.bounds.height * 0.20)
        targeted = (
            locate_drawer_field_value_target(
                [b for b in d_boxes if b.rect.y >= body_min_y],
                d_rect,
                target_labels=target_labels,
                placeholder_phrases=placeholder_phrases,
                forbid_group_fields=forbid_group_name,
            )
            if target_labels
            else None
        )
        if targeted is not None:
            (in_lx, in_ly), _, _ = targeted
        else:
            confirm_box = find_bottom_action_box(
                d_boxes, _CONFIRM_LABELS, min_y=d_snap.bounds.height * 0.45
            )
            bottom_limit = (
                confirm_box.rect.y - 12.0
                if confirm_box is not None
                else d_snap.bounds.height - 46.0
            )
            prompt_limit_y = min(56.0, d_snap.bounds.height * 0.30)
            top_prompt_bottom = 24.0
            mid_value_boxes: list[OCRTextBox] = []
            for b in d_boxes:
                low = _clean_label_text(b.text)
                if low in _CONFIRM_LABELS or low in _CANCEL_LABELS:
                    continue
                if b.rect.y < prompt_limit_y:
                    top_prompt_bottom = max(top_prompt_bottom, b.rect.bottom)
                elif top_prompt_bottom + 2.0 <= b.rect.y < bottom_limit - 4.0:
                    mid_value_boxes.append(b)

            if mid_value_boxes:
                vb = min(mid_value_boxes, key=lambda b: b.rect.y)
                in_lx = max(
                    24.0, min(d_snap.bounds.width * 0.45, vb.rect.x + 20.0)
                )
                in_ly = vb.rect.center[1]
            else:
                in_ly = max(
                    28.0, min(bottom_limit, (top_prompt_bottom + bottom_limit) * 0.5)
                )
                in_lx = max(24.0, d_snap.bounds.width * 0.34)
        in_sx, in_sy = d_snap.to_screen_point(in_lx, in_ly)
        with target_window_context(pid, int(dialog_win["window_id"])):
            click_screen_point(in_sx, in_sy)
            time.sleep(0.08)
            _write_or_clear_input(value)
            time.sleep(0.08)
        d_snap = capture_window(dialog_win)
        d_boxes = ocr_region(d_snap)

    with target_window_context(pid, int(dialog_win["window_id"])):
        err_txt = find_save_error_notice(d_boxes)
        if err_txt is not None:
            press_escape()
            raise ChatInfoEditError(
                "save_failed", f"WeChat reported save error: {err_txt}"
            )

        confirm_box = find_bottom_action_box(
            d_boxes, _CONFIRM_LABELS, min_y=d_snap.bounds.height * 0.35
        )
        if confirm_box is not None:
            csx, csy = d_snap.rect_to_screen_center(confirm_box.rect)
            with passive_click_context():
                click_screen_point(csx, csy)
        else:
            press_return()
    time.sleep(0.24)


def _edit_field_at_point(
    pid: int,
    click_sx: float,
    click_sy: float,
    value: str,
    *,
    is_multiline: bool = False,
    forbid_group_name: bool = False,
    neutral_blur_screen_pt: tuple[float, float] | None = None,
    target_labels: frozenset[str] = frozenset(),
    placeholder_phrases: tuple[str, ...] = (),
) -> None:
    """
    Click a field value target and edit it seamlessly across both WeChat 4.x Qt widget
    modes: modal dialog (`OK`/`确定`) and inline `QLineEdit`/`QTextEdit` (`Return`/blur).
    """
    pre_ids = _snapshot_overlay_ids(pid)
    click_screen_point(click_sx, click_sy)

    def _probe_modal() -> dict[str, Any] | None:
        new_wins = list_wechat_overlay_windows(
            pid,
            min_width=140.0,
            min_height=70.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_ids,
        )
        if not new_wins:
            return None
        return max(new_wins, key=lambda w: w["bounds"].width * w["bounds"].height)

    modal_win = poll_until(_probe_modal, timeout=0.55, interval=0.11, sleep_first=True)
    if modal_win is not None:
        _handle_new_modal_dialog(
            pid,
            modal_win,
            value,
            forbid_group_name=forbid_group_name,
            apply_input=True,
            target_labels=target_labels,
            placeholder_phrases=placeholder_phrases,
        )
        return

    # Inline QLineEdit / QTextEdit mode
    _write_or_clear_input(value)
    time.sleep(0.08)
    if is_multiline:
        if neutral_blur_screen_pt is not None:
            click_screen_point(neutral_blur_screen_pt[0], neutral_blur_screen_pt[1])
            time.sleep(0.16)
    else:
        post_edit_ids = _snapshot_overlay_ids(pid)
        press_return()
        time.sleep(0.22)
        # Check for secondary confirmation modal (e.g., "Members will be notified of the change.")
        confirm_wins = list_wechat_overlay_windows(
            pid,
            min_width=140.0,
            min_height=70.0,
            include_aux_layer0=True,
            exclude_window_ids=post_edit_ids,
        )
        if confirm_wins:
            c_win = max(
                confirm_wins, key=lambda w: w["bounds"].width * w["bounds"].height
            )
            _handle_new_modal_dialog(
                pid,
                c_win,
                value,
                forbid_group_name=forbid_group_name,
                apply_input=False,
            )


def _open_target_chat_with_kind(
    chat_name: str, expected_kind: ChatKind
) -> tuple[int, str]:
    """Open `chat_name` (rejecting File Transfer upfront) and return `(pid, initial_title)`."""
    cleaned = chat_name.strip()
    if not cleaned:
        raise ChatInfoEditError("invalid_argument", "chat_name must be a non-empty string")
    if cleaned.casefold() in FILE_TRANSFER_NAMES:
        raise ChatInfoEditError(
            "unsupported_chat",
            f"Built-in chat {cleaned!r} does not support contact or group remark editing.",
        )

    pid = activate_wechat()
    from .wechat_accessibility import can_reuse_open_chat

    ok_reuse, reused_title = can_reuse_open_chat(
        cleaned, get_current_fn=get_current_chat_name
    )
    if ok_reuse and reused_title:
        return (pid, reused_title)

    res = open_chat_for_contact(cleaned, expected_kind=expected_kind)
    if isinstance(res, dict) and res.get("error"):
        err_code = str(res.get("error_code") or "chat_not_found")
        err_msg = (
            str(res.get("error"))
            if err_code == "ambiguous_chat_match"
            else (
                f"No exact {expected_kind} match for {cleaned!r}. "
                "Select an exact display name from `candidates` and retry."
            )
        )
        raise ChatInfoEditError(
            err_code,
            err_msg,
            extra={
                "chat_name": cleaned,
                "candidates": res.get("candidates", {"contacts": [], "group_chats": []}),
            },
        )
    resolved = (
        str(res["chat_name"])
        if isinstance(res, dict) and res.get("chat_name")
        else (get_current_chat_name() or cleaned)
    )
    return (pid, resolved)


def _raise_chat_type_mismatch(
    requested_name: str, detected: str, expected_kind: ChatKind
) -> NoReturn:
    actual = "group" if detected == "group" else "contact"
    wrong_tool = (
        "edit_group_chat_info" if actual == "group" else "edit_contact_info"
    )
    raise ChatInfoEditError(
        "chat_type_mismatch",
        f"Chat {requested_name!r} is a {actual}, not a {expected_kind}. Use `{wrong_tool}` instead.",
        extra={"actual_chat_type": actual, "expected_chat_type": expected_kind},
    )


def _ensure_matching_drawer_kind(
    pid: int,
    requested_name: str,
    expected_kind: ChatKind,
    baseline_overlay_ids: set[int],
    *,
    chat_pane_x_out: list[float] | None = None,
) -> tuple[WindowSnapshot, Rect, list[OCRTextBox], bool, tuple[float, float]]:
    """
    Open `Chat Info` and verify its type matches `expected_kind`. If a same-named
    sidebar row opened the wrong kind, retry once via global search with `expected_kind`.
    """
    pane_xs: list[float] = []
    snap, d_rect, d_boxes, is_ov, more_pt = _open_chat_info_drawer(
        pid, chat_pane_x_out=pane_xs
    )
    first_pane_x = pane_xs[-1] if pane_xs else None
    if chat_pane_x_out is not None and first_pane_x is not None:
        chat_pane_x_out.append(first_pane_x)
    if is_ov:
        baseline_overlay_ids.discard(snap.window_id)
    detected = classify_drawer_chat_type(d_boxes)
    if detected == expected_kind:
        return (snap, d_rect, d_boxes, is_ov, more_pt)

    _close_drawer_and_overlays(
        pid,
        baseline_overlay_ids,
        more_pt,
        known_open_drawer=(snap, d_rect, d_boxes, is_ov),
        chat_pane_x=first_pane_x,
    )
    retry = open_chat_for_contact(
        requested_name.strip(), expected_kind=expected_kind, force_search=True
    )
    if isinstance(retry, dict) and retry.get("error"):
        _raise_chat_type_mismatch(requested_name, detected, expected_kind)

    pane_xs.clear()
    snap, d_rect, d_boxes, is_ov, more_pt = _open_chat_info_drawer(
        pid, chat_pane_x_out=pane_xs
    )
    second_pane_x = pane_xs[-1] if pane_xs else first_pane_x
    if chat_pane_x_out is not None and second_pane_x is not None:
        chat_pane_x_out.append(second_pane_x)
    if is_ov:
        baseline_overlay_ids.discard(snap.window_id)
    detected2 = classify_drawer_chat_type(d_boxes)
    if detected2 != expected_kind:
        _close_drawer_and_overlays(
            pid,
            baseline_overlay_ids,
            more_pt,
            known_open_drawer=(snap, d_rect, d_boxes, is_ov),
            chat_pane_x=second_pane_x,
        )
        _raise_chat_type_mismatch(requested_name, detected2, expected_kind)
    return (snap, d_rect, d_boxes, is_ov, more_pt)


def _inspect_contact_form_state(
    snap: WindowSnapshot, boxes: list[OCRTextBox]
) -> tuple[Rect, bool, bool, bool]:
    rect = Rect(0.0, 0.0, snap.bounds.width, snap.bounds.height)
    has_remark = (
        locate_drawer_field_value_target(
            boxes, rect, _CONTACT_REMARK_LABELS, _CONTACT_REMARK_PLACEHOLDERS
        )
        is not None
    )
    has_desc = (
        locate_drawer_field_value_target(
            boxes, rect, _CONTACT_DESC_LABELS, _CONTACT_DESC_PLACEHOLDERS
        )
        is not None
    )
    is_modal_form = (
        find_bottom_action_box(boxes, _CONFIRM_LABELS, min_y=rect.height * 0.55)
        is not None
    )
    return (rect, has_remark, has_desc, is_modal_form)


def _open_contact_profile_or_edit_form(
    pid: int,
    drawer_snap: WindowSnapshot,
    drawer_rect: Rect,
    drawer_boxes: list[OCRTextBox],
    pre_profile_ids: set[int],
    need_remark: bool,
    need_description: bool,
) -> tuple[WindowSnapshot, Rect, list[OCRTextBox], bool]:
    """
    Click slot-0 contact avatar in the 1-on-1 `Chat Info` drawer to open the
    Contact Profile Card, and escalate to `... -> Edit Contact / 设置备注和标签`
    if requested fields (`remark` / `description`) are not yet visible on the card.
    """
    av_lx, av_ly = locate_drawer_first_member_avatar(
        drawer_snap.image_1x, drawer_rect, drawer_boxes
    )
    av_sx, av_sy = drawer_snap.to_screen_point(av_lx, av_ly)
    click_screen_point(av_sx, av_sy)

    def _probe_profile_card() -> tuple[WindowSnapshot, list[OCRTextBox]] | None:
        wins = list_wechat_overlay_windows(
            pid,
            min_width=180.0,
            min_height=160.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_profile_ids,
        )
        if not wins:
            return None
        best = max(wins, key=lambda w: w["bounds"].width * w["bounds"].height)
        s = capture_window(best)
        b = ocr_region(s)
        if find_box_matching_phrases(b, _NON_PROFILE_MODAL_PHRASES) is not None:
            return None
        if (
            find_box_matching_phrases(b, _CONTACT_PROFILE_KEYWORDS) is not None
            or len(b) >= 2
        ):
            return (s, b)
        return None

    card_found = poll_until(
        _probe_profile_card, timeout=1.6, interval=0.15, sleep_first=True
    )
    if card_found is None:
        raise ChatInfoEditError(
            "profile_card_not_found",
            "Clicked contact avatar in Chat Info drawer, but Contact Profile card did not appear.",
        )
    card_snap, card_boxes = card_found
    card_rect, has_remark, has_desc, is_modal_form = _inspect_contact_form_state(
        card_snap, card_boxes
    )
    if (not need_remark or has_remark) and (not need_description or has_desc):
        return (card_snap, card_rect, card_boxes, is_modal_form)

    # Open top-right '...' menu on the Profile Card -> 'Edit Contact' / '设置备注和标签'
    pre_menu_ids = _snapshot_overlay_ids(pid, min_width=40.0, min_height=24.0)
    top_strip = Rect(0.0, 0.0, card_rect.width, min(56.0, card_rect.height * 0.25))
    more_lx, more_ly = locate_chat_header_more_button(card_snap.image_1x, top_strip)
    more_sx, more_sy = card_snap.to_screen_point(more_lx, more_ly)
    with (
        target_window_context(pid, card_snap.window_id)
        if card_snap.window_id > 0
        else contextlib.nullcontext()
    ):
        click_screen_point(more_sx, more_sy)

    def _probe_edit_menu() -> tuple[float, float] | None:
        menus = list_wechat_overlay_windows(
            pid,
            min_width=64.0,
            min_height=32.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_menu_ids,
        )
        for m_win in menus:
            m_snap = capture_window(m_win)
            for box in ocr_region(m_snap):
                if matches_menu_label(box.text, _EDIT_CONTACT_MENU_LABELS):
                    return m_snap.rect_to_screen_center(box.rect)
        return None

    edit_menu_pt = poll_until(
        _probe_edit_menu, timeout=1.2, interval=0.12, sleep_first=True
    )
    if edit_menu_pt is None:
        raise ChatInfoEditError(
            "edit_contact_entry_not_found",
            "Could not find 'Edit Contact' / '设置备注和标签' entry from Contact Profile card.",
        )

    click_screen_point(edit_menu_pt[0], edit_menu_pt[1])

    def _probe_edit_form() -> tuple[WindowSnapshot, Rect, list[OCRTextBox], bool] | None:
        forms = list_wechat_overlay_windows(
            pid,
            min_width=180.0,
            min_height=160.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_profile_ids,
        )
        for f_win in sorted(
            forms,
            key=lambda w: (w["window_id"] != card_snap.window_id, w["bounds"].height),
            reverse=True,
        ):
            f_snap = capture_window(f_win)
            f_boxes = ocr_region(f_snap)
            f_rect, has_r, has_d, has_confirm = _inspect_contact_form_state(
                f_snap, f_boxes
            )
            if (not need_remark or has_r) and (not need_description or has_d):
                return (f_snap, f_rect, f_boxes, has_confirm)
        return None

    form_found = poll_until(
        _probe_edit_form, timeout=1.5, interval=0.15, sleep_first=True
    )
    if form_found is not None:
        return form_found

    raise ChatInfoEditError(
        "edit_contact_form_not_found",
        "Clicked 'Edit Contact' / '设置备注和标签', but the edit form did not appear.",
    )


def _edit_contact_card_field(
    pid: int,
    card_snap: WindowSnapshot,
    card_rect: Rect,
    card_boxes: list[OCRTextBox],
    value: str,
    *,
    is_modal_form: bool,
    is_multiline: bool,
    neutral_pt: tuple[float, float],
    target_labels: frozenset[str],
    placeholder_phrases: tuple[str, ...],
    field_display_name: str,
) -> None:
    target = locate_drawer_field_value_target(
        card_boxes, card_rect, target_labels, placeholder_phrases
    )
    if target is None:
        raise ChatInfoEditError(
            "field_not_found",
            f"Could not locate {field_display_name} field on Contact Profile / Edit Contact view.",
        )
    (lx, ly), _, _ = target
    sx, sy = card_snap.to_screen_point(lx, ly)
    if is_modal_form:
        click_screen_point(sx, sy)
        time.sleep(0.08)
        _write_or_clear_input(value)
        time.sleep(0.08)
    else:
        _edit_field_at_point(
            pid,
            sx,
            sy,
            value,
            is_multiline=is_multiline,
            neutral_blur_screen_pt=neutral_pt,
            target_labels=target_labels,
            placeholder_phrases=placeholder_phrases,
        )


def _scroll_and_edit_group_field(
    pid: int,
    baseline_overlays: set[int],
    value: str,
    *,
    target_labels: frozenset[str],
    placeholder_phrases: tuple[str, ...],
    initial_opened: OpenedDrawer | None = None,
    chat_pane_x: float | None = None,
) -> None:
    f_snap, _, _, (flx, fly), _ = _scroll_container_to_field(
        pid,
        baseline_overlays,
        target_labels=target_labels,
        placeholder_phrases=placeholder_phrases,
        forbid_group_fields=True,
        initial_opened=initial_opened,
        chat_pane_x=chat_pane_x,
    )
    fsx, fsy = f_snap.to_screen_point(flx, fly)
    with (
        target_window_context(pid, f_snap.window_id)
        if f_snap.window_id > 0
        else contextlib.nullcontext()
    ):
        _edit_field_at_point(
            pid,
            fsx,
            fsy,
            value,
            is_multiline=False,
            forbid_group_name=True,
            target_labels=target_labels,
            placeholder_phrases=placeholder_phrases,
        )
    time.sleep(0.18)


def _read_updated_chat_title(
    pid: int,
    prev_title: str,
    norm_remark: str | None,
    closed_snap: WindowSnapshot | None = None,
) -> str:
    main_snap = closed_snap or capture_window(find_main_wechat_window(pid))
    main_layout = detect_main_window_layout(main_snap.image_1x)
    return (
        extract_chat_title_from_header(main_snap, main_layout.chat_header)
        if main_layout.chat_header is not None
        else None
    ) or (norm_remark if norm_remark else prev_title)


def edit_contact_info(
    chat_name: str,
    remark: str | None = None,
    description: str | None = None,
) -> dict[str, Any]:
    """
    Edit a 1-on-1 contact's remark (`remark`) and/or description (`description`).
    Pass `None` to leave a field unchanged, or `""` to clear it.
    """
    norm_remark = normalize_optional_edit_value(remark, "remark")
    norm_desc = normalize_optional_edit_value(description, "description")
    if norm_remark is None and norm_desc is None:
        raise ChatInfoEditError(
            "invalid_argument",
            "Provide at least one of `remark` or `description` (pass '' to clear a field).",
        )

    pid, prev_title = _open_target_chat_with_kind(chat_name, expected_kind="contact")
    baseline_overlays = _snapshot_overlay_ids(pid)
    more_pt: tuple[float, float] | None = None
    closed_snap: WindowSnapshot | None = None
    updated_fields: list[str] = []
    pane_xs: list[float] = []

    try:
        d_snap, d_rect, d_boxes, is_ov, more_pt = _ensure_matching_drawer_kind(
            pid, chat_name, "contact", baseline_overlays, chat_pane_x_out=pane_xs
        )
        pre_profile_ids = set(baseline_overlays)
        if is_ov:
            pre_profile_ids.add(d_snap.window_id)

        with require_foreground_session(
            pid,
            reason="contact_profile_popover",
            extra={"chat_name": chat_name},
        ):
            card_snap, card_rect, card_boxes, is_modal_form = (
                _open_contact_profile_or_edit_form(
                    pid,
                    d_snap,
                    d_rect,
                    d_boxes,
                    pre_profile_ids,
                    need_remark=(norm_remark is not None),
                    need_description=(norm_desc is not None),
                )
            )
            card_win_info = {
                "window_id": card_snap.window_id,
                "title": card_snap.title,
                "bounds": card_snap.bounds,
            }
            neutral_pt = card_snap.to_screen_point(24.0, 18.0)

            with (
                target_window_context(pid, card_snap.window_id)
                if card_snap.window_id > 0
                else contextlib.nullcontext()
            ):
                if norm_remark is not None:
                    _edit_contact_card_field(
                        pid,
                        card_snap,
                        card_rect,
                        card_boxes,
                        norm_remark,
                        is_modal_form=is_modal_form,
                        is_multiline=False,
                        neutral_pt=neutral_pt,
                        target_labels=_CONTACT_REMARK_LABELS,
                        placeholder_phrases=_CONTACT_REMARK_PLACEHOLDERS,
                        field_display_name="Remark/备注",
                    )
                    updated_fields.append("remark")
                    if norm_desc is not None:
                        card_snap = capture_window(card_win_info)
                        card_boxes = ocr_region(card_snap)
                        card_rect = Rect(
                            0.0, 0.0, card_snap.bounds.width, card_snap.bounds.height
                        )

                if norm_desc is not None:
                    _edit_contact_card_field(
                        pid,
                        card_snap,
                        card_rect,
                        card_boxes,
                        norm_desc,
                        is_modal_form=is_modal_form,
                        is_multiline=True,
                        neutral_pt=neutral_pt,
                        target_labels=_CONTACT_DESC_LABELS,
                        placeholder_phrases=_CONTACT_DESC_PLACEHOLDERS,
                        field_display_name="Description/描述",
                    )
                    updated_fields.append("description")

                if is_modal_form:
                    card_snap = capture_window(card_win_info)
                    card_boxes = ocr_region(card_snap)
                    err_notice = find_save_error_notice(card_boxes)
                    if err_notice is not None:
                        raise ChatInfoEditError(
                            "save_failed", f"WeChat reported save error: {err_notice}"
                        )
                    confirm_box = find_bottom_action_box(
                        card_boxes, _CONFIRM_LABELS, min_y=card_snap.bounds.height * 0.50
                    )
                    if confirm_box is None:
                        raise ChatInfoEditError(
                            "confirm_button_not_found",
                            "Could not locate OK/确定 confirm button on Edit Contact form.",
                        )
                    csx, csy = card_snap.rect_to_screen_center(confirm_box.rect)
                    click_screen_point(csx, csy)
                    time.sleep(0.26)
                else:
                    # Verify no save error toast appeared on inline commit.
                    try:
                        chk_boxes = ocr_region(capture_window(card_win_info))
                        err_notice = find_save_error_notice(chk_boxes)
                        if err_notice is not None:
                            raise ChatInfoEditError(
                                "save_failed", f"WeChat reported save error: {err_notice}"
                            )
                    except ChatInfoEditError:
                        raise
                    except Exception:
                        pass
    finally:
        if more_pt is not None:
            closed_snap = _close_drawer_and_overlays(
                pid,
                baseline_overlays,
                more_pt,
                chat_pane_x=(pane_xs[-1] if pane_xs else None),
            )

    new_title = _read_updated_chat_title(
        pid, prev_title, norm_remark, closed_snap=closed_snap
    )
    return {
        "ok": True,
        "chat_type": "contact",
        "previous_chat_name": prev_title,
        "chat_name": new_title,
        "display_name_changed": new_title != prev_title,
        "updated_fields": updated_fields,
        "remark": norm_remark,
        "description": norm_desc,
    }


def edit_group_chat_info(
    chat_name: str,
    group_remark: str | None = None,
    my_alias_in_group: str | None = None,
) -> dict[str, Any]:
    """
    Edit a group chat's local remark (`group_remark`, visible only to you — never
    touches the public `Group Name`) and/or your own nickname in the group
    (`my_alias_in_group`). Pass `None` to leave a field unchanged, or `""` to clear it.
    """
    norm_remark = normalize_optional_edit_value(group_remark, "group_remark")
    norm_alias = normalize_optional_edit_value(
        my_alias_in_group, "my_alias_in_group"
    )
    if norm_remark is None and norm_alias is None:
        raise ChatInfoEditError(
            "invalid_argument",
            "Provide at least one of `group_remark` or `my_alias_in_group` (pass '' to clear a field).",
        )

    pid, prev_title = _open_target_chat_with_kind(chat_name, expected_kind="group")
    baseline_overlays = _snapshot_overlay_ids(pid)
    more_pt: tuple[float, float] | None = None
    opened_after: OpenedDrawer | None = None
    closed_snap: WindowSnapshot | None = None
    updated_fields: list[str] = []
    pane_xs: list[float] = []

    try:
        d_snap, d_rect, d_boxes, is_ov, more_pt = _ensure_matching_drawer_kind(
            pid, chat_name, "group", baseline_overlays, chat_pane_x_out=pane_xs
        )
        pre_pane_x = pane_xs[-1] if pane_xs else None
        pending_opened: OpenedDrawer | None = (d_snap, d_rect, d_boxes, is_ov)

        if norm_remark is not None:
            _scroll_and_edit_group_field(
                pid,
                baseline_overlays,
                norm_remark,
                target_labels=_GROUP_REMARK_LABELS,
                placeholder_phrases=_GROUP_REMARK_PLACEHOLDERS,
                initial_opened=pending_opened,
                chat_pane_x=pre_pane_x,
            )
            pending_opened = None
            updated_fields.append("group_remark")

        if norm_alias is not None:
            _scroll_and_edit_group_field(
                pid,
                baseline_overlays,
                norm_alias,
                target_labels=_GROUP_ALIAS_LABELS,
                placeholder_phrases=(),
                initial_opened=pending_opened,
                chat_pane_x=pre_pane_x,
            )
            pending_opened = None
            updated_fields.append("my_alias_in_group")

        opened_after = _capture_open_drawer(
            pid, pre_overlay_ids=baseline_overlays, chat_pane_x=pre_pane_x
        )
        if opened_after is not None:
            err_notice = find_save_error_notice(opened_after[2])
            if err_notice is not None:
                raise ChatInfoEditError(
                    "save_failed", f"WeChat reported save error: {err_notice}"
                )
    finally:
        if more_pt is not None:
            closed_snap = _close_drawer_and_overlays(
                pid,
                baseline_overlays,
                more_pt,
                known_open_drawer=opened_after,
                chat_pane_x=(pane_xs[-1] if pane_xs else None),
            )

    new_title = _read_updated_chat_title(
        pid, prev_title, norm_remark, closed_snap=closed_snap
    )
    return {
        "ok": True,
        "chat_type": "group",
        "previous_chat_name": prev_title,
        "chat_name": new_title,
        "display_name_changed": new_title != prev_title,
        "updated_fields": updated_fields,
        "group_remark": norm_remark,
        "my_alias_in_group": norm_alias,
    }
