from __future__ import annotations

from difflib import SequenceMatcher
import re
import time
from typing import Any

from PIL import Image

from .chat_title_utils import (
    EmojiEdgeFlags,
    canonicalize_chat_title,
    detect_title_edge_emoji_pixels,
)
from .edit_chat_info_utils import (
    ChatInfoEditError,
    OpenedDrawer,
    _ALL_KNOWN_SECTION_LABELS,
    _CHAT_INFO_GROUP_HEADER_RE,
    _CHAT_INFO_HEADER_LABELS,
    _CONTACT_DESC_LABELS,
    _CONTACT_DESC_PLACEHOLDERS,
    _CONTACT_PROFILE_KEYWORDS,
    _CONTACT_REMARK_LABELS,
    _CONTACT_REMARK_PLACEHOLDERS,
    _GROUP_ALIAS_LABELS,
    _GROUP_REMARK_LABELS,
    _GROUP_REMARK_PLACEHOLDERS,
    _NON_PROFILE_MODAL_PHRASES,
    _capture_open_drawer,
    _clean_label_text,
    _close_drawer_and_overlays,
    _same_row_right_value_boxes,
    _snapshot_overlay_ids,
    _split_inline_label_value,
    classify_drawer_chat_type,
    locate_drawer_first_member_avatar,
)
from .logging_config import logger
from .wechat_input import require_foreground_session, target_window_context
from .wechat_accessibility import (
    FILE_TRANSFER_NAMES,
    _cluster_and_merge_lines,
    _join_adjacent_text,
    activate_wechat,
    click_screen_point,
    compute_scroll_lines,
    detect_chat_header_more_button,
    extract_chat_title_and_count_from_header,
    get_or_capture_main_window,
    get_upward_scroll_sign,
    invalidate_main_window_cache,
    is_wechat_green_rgb,
    locate_chat_header_more_button,
    poll_until,
    post_scroll,
    press_escape,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    compute_region_signature,
    detect_main_window_layout,
    find_box_matching_phrases,
    find_main_wechat_window,
    is_primary_text_box,
    list_wechat_overlay_windows,
    ocr_region,
    signatures_match,
)

BUILTIN_NO_DRAWER_CHAT_NAMES = FILE_TRANSFER_NAMES | frozenset(
    {
        "wechat team",
        "weixin team",
        "微信团队",
        "wechat pay",
        "weixin pay",
        "微信支付",
        "service notifications",
        "服务通知",
        "subscriptions",
        "subscription accounts",
        "订阅号",
        "订阅号消息",
        "wechat sports",
        "werun",
        "微信运动",
        "tencent news",
        "腾讯新闻",
    }
)

_GROUP_NAME_LABELS = frozenset({"group name", "群聊名称"})
_GROUP_NAME_PLACEHOLDERS = ("unnamed", "not set", "none", "未命名", "未设置")

_GROUP_NOTICE_LABELS = frozenset({"group notice", "群公告"})
_GROUP_NOTICE_PLACEHOLDERS = (
    "no group notice",
    "no notice",
    "not set",
    "click to edit group notice",
    "set group notice",
    "未设置",
    "暂无群公告",
    "暂无公告",
    "群主未设置",
    "点击编辑群公告",
)

_GROUP_ALIAS_PLACEHOLDERS = ("not set", "set alias", "未设置")
_MUTE_LABELS = frozenset({"mute notifications", "消息免打扰"})
_PIN_LABELS = frozenset({"pin to top", "sticky on top", "置顶聊天"})
_DISPLAY_NAMES_LABELS = frozenset(
    {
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
    }
)
_BOTTOM_SENTINEL_LABELS = frozenset(
    {
        "clear chat history",
        "清空聊天记录",
        "leave group",
        "leave",
        "退出群聊",
        "删除并退出",
    }
)

_VIEW_MORE_MEMBERS_RE = re.compile(
    r"^(?:查看更多群成员|全部群成员|view\s+(?:more|all)\s+members|show\s+all\s+members)"
    r"(?:\s*[（(]\s*(\d+)\s*[)）])?$",
    re.IGNORECASE,
)
_MEMBER_SEARCH_PLACEHOLDER_RE = re.compile(
    r"^(?:[QqOo0🔍🔎]\s*)?(?:search(?:\s+(?:group\s+)?members)?|搜索(?:群成员)?)$",
    re.IGNORECASE,
)


def _is_member_search_placeholder(text: str) -> bool:
    cleaned = _clean_label_text(text)
    return bool(cleaned and _MEMBER_SEARCH_PLACEHOLDER_RE.match(cleaned))
_MEMBER_GRID_ACTION_SYMBOLS = frozenset(
    {"+", "＋", "-", "－", "−", "—", "×", "✕", "...", "…"}
)
_MEMBER_GRID_TRAILING_ACTIONS = frozenset(
    {"add", "invite", "remove", "delete", "添加", "邀请", "移出", "删除"}
)

_WECHAT_ID_LABELS = frozenset({"weixin id", "wechat id", "微信号"})
_NICKNAME_LABELS = frozenset({"nickname", "昵称"})
_REGION_LABELS = frozenset({"region", "地区"})
_TAG_LABELS = frozenset({"tag", "tags", "标签"})
_TAG_PLACEHOLDERS = (
    "add tags",
    "add tag",
    "set tags",
    "set remark and tags",
    "添加标签",
    "设置标签",
    "设置备注和标签",
    "未设置",
)
_SOURCE_LABELS = frozenset({"source", "from", "来源"})
_CONTACT_REMARK_EXTRA_PLACEHOLDERS = _CONTACT_REMARK_PLACEHOLDERS + (
    "set remark and tags",
    "set alias and tags",
    "设置备注和标签",
    "未设置",
)
_GROUP_OTHER_DRAWER_SECTION_LABELS = frozenset(
    {
        "chat history",
        "search chat history",
        "find in chat",
        "聊天记录",
        "查找聊天内容",
        "save to contacts",
        "保存到通讯录",
        "fold group chat",
        "折叠该群聊",
        "chat background",
        "set chat background",
        "设置当前聊天背景",
        "group qr code",
        "群二维码",
        "manage group",
        "群管理",
        "report",
        "投诉",
    }
)
_GROUP_ALL_DRAWER_HEADERS = (
    _GROUP_NAME_LABELS
    | _GROUP_NOTICE_LABELS
    | _GROUP_REMARK_LABELS
    | _GROUP_ALIAS_LABELS
    | _MUTE_LABELS
    | _PIN_LABELS
    | _DISPLAY_NAMES_LABELS
    | _BOTTOM_SENTINEL_LABELS
    | _GROUP_OTHER_DRAWER_SECTION_LABELS
)

_CONTACT_CARD_FOOTER_ACTIONS = frozenset(
    {
        "messages",
        "send message",
        "发消息",
        "audio call",
        "语音聊天",
        "video call",
        "视频聊天",
    }
)
_CONTACT_BODY_SECTION_LABELS = (
    _CONTACT_REMARK_LABELS
    | _CONTACT_DESC_LABELS
    | _TAG_LABELS
    | _REGION_LABELS
    | _SOURCE_LABELS
    | _WECHAT_ID_LABELS
    | _NICKNAME_LABELS
    | frozenset(
        {
            "phone",
            "mobile",
            "电话",
            "号码",
            "手机",
            "permissions",
            "friend permissions",
            "permission settings",
            "朋友权限",
            "设置朋友权限",
            "privacy",
            "隐私",
            "mutual groups",
            "groups in common",
            "共同群聊",
            "moments",
            "朋友圈",
            "more info",
            "更多信息",
        }
    )
    | _CONTACT_CARD_FOOTER_ACTIONS
)

_CHEVRON_ONLY_SET = frozenset({">", "＞", "›", "»"})


def _builtin_payload(
    chat_name: str,
    *,
    drawer_available: bool = False,
    mute_notifications: bool | None = None,
    pin_to_top: bool | None = None,
) -> dict[str, Any]:
    return {
        "ok": True,
        "chat_name": chat_name,
        "chat_type": "builtin",
        "drawer_available": drawer_available,
        "mute_notifications": mute_notifications,
        "pin_to_top": pin_to_top,
    }


def _strip_right_edge_chevron_boxes(
    boxes: list[OCRTextBox], container_rect: Rect
) -> list[OCRTextBox]:
    right_edge_x = container_rect.right - 36.0
    out: list[OCRTextBox] = []
    for box in boxes:
        txt = box.text.strip()
        if not txt:
            continue
        if box.rect.x >= right_edge_x and txt in _CHEVRON_ONLY_SET:
            continue
        out.append(box)
    return out


def _clean_single_line_value(
    value: str | None, placeholders: tuple[str, ...] = ()
) -> str | None:
    if value is None:
        return None
    cleaned = re.sub(r"\s*[>＞›»]\s*$", "", value.strip()).strip()
    if not cleaned:
        return None
    low = cleaned.casefold()
    if any(low == ph or ph in low for ph in placeholders):
        return None
    return cleaned


def _clean_multiline_value(
    lines: list[str], placeholders: tuple[str, ...] = ()
) -> str | None:
    kept = [ln.strip() for ln in lines if ln and ln.strip()]
    if not kept:
        return None
    if len(kept) == 1:
        single = re.sub(r"\s*[>＞›»]\s*$", "", kept[0]).strip()
        if not single:
            return None
        low = single.casefold()
        if any(low == ph or ph in low for ph in placeholders):
            return None
        return single
    joined = "\n".join(kept)
    low = joined.casefold()
    if any(low == ph for ph in placeholders):
        return None
    return joined


def inspect_drawer_toggle_state(
    image_1x: Image.Image,
    container_rect: Rect,
    label_rect: Rect,
    *,
    min_visible_y: float | None = None,
) -> bool | None:
    """
    Inspect the ON (`True`) / OFF (`False`) visual state of a right-aligned switch
    row inside `container_rect` without bleeding across into green `ME` chat bubbles
    on the left of an embedded `Chat Info` drawer. Returns `None` if clipped or absent.
    """
    w, h = image_1x.size
    if w <= 16 or h <= 16:
        return None
    clamped = container_rect.clamp(float(w), float(h))
    if clamped.width < 80.0 or clamped.height < 28.0:
        return None

    cy = label_rect.center[1]
    top_guard = (
        min_visible_y
        if min_visible_y is not None
        else (clamped.y + (48.0 if clamped.height >= 160.0 else 14.0))
    )
    bot_guard = clamped.bottom - 14.0
    if not (top_guard <= cy <= bot_guard):
        return None

    rx0 = max(
        int(clamped.x) + 4,
        int(
            max(
                clamped.x + clamped.width * 0.52,
                label_rect.right + 6.0,
                clamped.right - 72.0,
            )
        ),
    )
    rx1 = min(w, int(clamped.right - 8.0))
    ry0 = max(int(clamped.y), int(round(cy)) - 11)
    ry1 = min(int(clamped.bottom), int(round(cy)) + 12)
    if rx1 - rx0 < 16 or ry1 - ry0 < 16:
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return None

    bg_samples: list[tuple[int, int, int]] = []
    sample_x0 = max(int(clamped.x) + 6, int(label_rect.x))
    sample_x1 = min(rx0, max(sample_x0 + 1, int(label_rect.right)))
    for sy in (int(label_rect.y) - 3, int(label_rect.bottom) + 3):
        if int(clamped.y) <= sy < int(clamped.bottom):
            for sx in range(sample_x0, sample_x1, max(1, (sample_x1 - sample_x0) // 6)):
                bg_samples.append(px[sx, sy])
    if not bg_samples:
        for sx in (rx0, rx1 - 1):
            for sy in (ry0, ry1 - 1):
                bg_samples.append(px[sx, sy])

    rs = sorted(c[0] for c in bg_samples)
    gs = sorted(c[1] for c in bg_samples)
    bs = sorted(c[2] for c in bg_samples)
    mid = len(bg_samples) // 2
    bg_r, bg_g, bg_b = rs[mid], gs[mid], bs[mid]

    green_hits = 0
    fg_hits = 0
    for y in range(ry0, ry1):
        for x in range(rx0, rx1):
            r, g, b = px[x, y]
            if is_wechat_green_rgb(r, g, b) or (
                (g - r) >= 28 and (g - b) >= 18 and g >= 95
            ):
                green_hits += 1
            if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 12:
                fg_hits += 1

    if green_hits >= 12:
        return True
    if green_hits <= 2 and fg_hits >= 22:
        return False
    return None


def extract_group_drawer_members(
    drawer_rect: Rect, drawer_boxes: list[OCRTextBox]
) -> tuple[list[str], bool, int | None]:
    """
    Extract visible member captions from the 4-column avatar grid at the top of a
    group `Chat Info` drawer, returning `(members, has_view_more, view_more_count)`.
    """
    section_stop_labels = (
        _ALL_KNOWN_SECTION_LABELS
        | _GROUP_NAME_LABELS
        | _GROUP_NOTICE_LABELS
        | _MUTE_LABELS
        | _PIN_LABELS
        | _DISPLAY_NAMES_LABELS
        | _BOTTOM_SENTINEL_LABELS
        | _GROUP_OTHER_DRAWER_SECTION_LABELS
    )
    left_hdr_max_x = drawer_rect.x + min(88.0, max(52.0, drawer_rect.width * 0.32))
    clean_boxes = _strip_right_edge_chevron_boxes(drawer_boxes, drawer_rect)
    merged = _cluster_and_merge_lines(
        clean_boxes,
        cy_tolerance=6.5,
        max_gap=14.0,
        can_merge=lambda prev, _cur, gap: not (
            gap >= 3.0
            and prev.rect.x <= left_hdr_max_x
            and not prev.text.rstrip().endswith((":", "："))
            and _clean_label_text(prev.text) in section_stop_labels
        ),
    )

    grid_top = drawer_rect.y + 48.0
    grid_bottom = drawer_rect.bottom
    has_view_more = False
    view_more_count: int | None = None

    for ln in merged:
        raw = ln.text.strip()
        cleaned = _clean_label_text(raw)
        if ln.rect.y < drawer_rect.y + 56.0 and (
            cleaned in _CHAT_INFO_HEADER_LABELS
            or _CHAT_INFO_GROUP_HEADER_RE.match(raw) is not None
        ):
            grid_top = max(grid_top, ln.rect.bottom + 4.0)
            continue
        if ln.rect.y < drawer_rect.y + 115.0 and _is_member_search_placeholder(cleaned):
            grid_top = max(grid_top, ln.rect.bottom + 6.0)
            continue

        m_vm = _VIEW_MORE_MEMBERS_RE.match(raw.rstrip(">＞› ").strip())
        if m_vm is not None and ln.rect.y >= grid_top + 10.0:
            has_view_more = True
            if m_vm.group(1):
                view_more_count = int(m_vm.group(1))
            grid_bottom = min(grid_bottom, ln.rect.y - 2.0)
            break

        if ln.rect.y >= drawer_rect.y + 72.0 and ln.rect.x <= left_hdr_max_x and (
            cleaned in section_stop_labels
            or _split_inline_label_value(
                raw, _GROUP_NAME_LABELS | _GROUP_ALIAS_LABELS, allow_space=True
            )
            is not None
        ):
            grid_bottom = min(grid_bottom, ln.rect.y - 2.0)
            break

    if grid_bottom <= grid_top + 12.0:
        return ([], has_view_more, view_more_count)

    grid_x0 = drawer_rect.x + 12.0
    col_w = max(40.0, (drawer_rect.width - 24.0) / 4.0)
    col_centers = [grid_x0 + (idx_c + 0.5) * col_w for idx_c in range(4)]

    def _col_idx(rect: Rect) -> int:
        return min(3, max(0, int((rect.center[0] - grid_x0) / col_w)))

    max_single_w = max(col_w * 1.18, drawer_rect.width * 0.31)
    raw_cands: list[OCRTextBox] = []
    for box in clean_boxes:
        txt = box.text.strip()
        if not txt or txt in _MEMBER_GRID_ACTION_SYMBOLS:
            continue
        cleaned_txt = _clean_label_text(txt)
        if (
            (box.rect.y < drawer_rect.y + 115.0 and _is_member_search_placeholder(cleaned_txt))
            or cleaned_txt in section_stop_labels
            or _split_inline_label_value(
                txt, _GROUP_NAME_LABELS | _GROUP_ALIAS_LABELS, allow_space=True
            )
            is not None
            or _VIEW_MORE_MEMBERS_RE.match(txt.rstrip(">＞› ").strip()) is not None
        ):
            continue
        cx, cy = box.rect.center
        if not (grid_top <= cy < grid_bottom):
            continue
        if not (drawer_rect.x + 4.0 <= cx <= drawer_rect.right - 6.0):
            continue
        if box.rect.height > 22.0:
            continue
        if box.rect.width > max_single_w:
            covered_cols = [
                c_i
                for c_i, c_x in enumerate(col_centers)
                if (box.rect.x - 6.0) <= c_x <= (box.rect.right + 6.0)
            ]
            if len(covered_cols) >= 2:
                parts = [p for p in txt.split() if p]
                if len(parts) != len(covered_cols):
                    parts = [
                        m.group(0).strip()
                        for m in re.finditer(r"[^\s.…]+(?:\.{2,3}|…)", txt)
                        if m.group(0).strip()
                    ]
                if len(parts) == len(covered_cols):
                    seg_w = min(col_w * 0.88, box.rect.width / len(parts))
                    for c_i, part in zip(covered_cols, parts):
                        c_center = col_centers[c_i]
                        raw_cands.append(
                            OCRTextBox(
                                text=part,
                                rect=Rect(
                                    c_center - seg_w * 0.5,
                                    box.rect.y,
                                    seg_w,
                                    box.rect.height,
                                ),
                                confidence=box.confidence,
                            )
                        )
            continue
        raw_cands.append(box)

    if not raw_cands:
        return ([], has_view_more, view_more_count)

    max_slot_w = min(col_w * 0.96, drawer_rect.width * 0.25)
    slot_boxes = _cluster_and_merge_lines(
        raw_cands,
        cy_tolerance=7.0,
        max_gap=5.5,
        can_merge=lambda prev, cur, _gap: (
            _col_idx(prev.rect) == _col_idx(cur.rect)
            and (max(prev.rect.right, cur.rect.right) - prev.rect.x) <= max_slot_w
        ),
    )

    has_caption_below_top_avatars = any(
        b.rect.center[1] >= grid_top + 34.0 for b in slot_boxes
    )
    top_filtered = [
        b
        for b in slot_boxes
        if not (has_caption_below_top_avatars and b.rect.center[1] < grid_top + 28.0)
    ]
    if not top_filtered:
        return ([], has_view_more, view_more_count)

    # Step 1: cluster into horizontal row bands and select the optimal chain of caption
    # rows spaced >=61pt apart via 1D dynamic programming (maximizing total member slots,
    # row count, and lower vertical position so captions always beat avatar monograms).
    top_filtered.sort(key=lambda b: b.rect.center[1])
    rows: list[list[OCRTextBox]] = []
    row_cys: list[float] = []
    for box in top_filtered:
        cy = box.rect.center[1]
        if rows and abs(cy - row_cys[-1]) <= 8.0:
            rows[-1].append(box)
            row_cys[-1] = sum(b.rect.center[1] for b in rows[-1]) / len(rows[-1])
        else:
            rows.append([box])
            row_cys.append(cy)

    n_rows = len(rows)
    if n_rows <= 1:
        keep_row = [True] * n_rows
    else:
        eligible = [True] * n_rows
        for idx, cy in enumerate(row_cys):
            has_close_below = any(
                12.0 <= (row_cys[j] - cy) <= 46.0 for j in range(idx + 1, n_rows)
            )
            if (
                (cy < grid_top + 42.0 and has_close_below)
                or (
                    cy < grid_top + 50.0
                    and idx + 1 < n_rows
                    and (row_cys[idx + 1] - cy) < 24.0
                )
                or any(
                    12.0 <= (row_cys[j] - cy) < 22.0 for j in range(idx + 1, n_rows)
                )
            ):
                eligible[idx] = False

        best_score: list[tuple[int, int, float] | None] = [None] * n_rows
        parent: list[int | None] = [None] * n_rows
        for idx in range(n_rows):
            if not eligible[idx]:
                continue
            cnt_i = len(rows[idx])
            cand = (cnt_i, 1, row_cys[idx])
            best_p: int | None = None
            for prev_i in range(idx):
                ps = best_score[prev_i]
                if ps is None or (row_cys[idx] - row_cys[prev_i]) < 61.0:
                    continue
                score = (ps[0] + cnt_i, ps[1] + 1, ps[2] + row_cys[idx])
                if score > cand:
                    cand = score
                    best_p = prev_i
            best_score[idx] = cand
            parent[idx] = best_p

        best_end = max(
            (
                i
                for i in range(n_rows)
                if best_score[i] is not None
            ),
            key=lambda i: best_score[i],  # type: ignore[arg-type,return-value]
            default=None,
        )
        if best_end is None:
            keep_row = [True] * n_rows
        else:
            keep_row = [False] * n_rows
            cur: int | None = best_end
            while cur is not None:
                keep_row[cur] = True
                cur = parent[cur]

    surviving = [
        box
        for idx, row in enumerate(rows)
        if keep_row[idx]
        for box in sorted(row, key=lambda b: b.rect.x)
    ]
    # Step 2: per-column bottom-up deduplication for any intra-slot monogram left over.
    kept_rev: list[OCRTextBox] = []
    for u in reversed(surviving):
        u_col = _col_idx(u.rect)
        u_cy = u.rect.center[1]
        if any(
            _col_idx(v.rect) == u_col and 12.0 <= (v.rect.center[1] - u_cy) <= 46.0
            for v in kept_rev
        ):
            continue
        kept_rev.append(u)

    final_slots = list(reversed(kept_rev))
    members: list[str] = []
    for box in final_slots:
        name = " ".join(box.text.strip().split())
        if name and name not in _MEMBER_GRID_ACTION_SYMBOLS:
            members.append(name)

    for _ in range(2):
        if members and members[-1].casefold() in _MEMBER_GRID_TRAILING_ACTIONS:
            members.pop()

    return (members, has_view_more, view_more_count)


def _norm_line_for_overlap(line: str) -> str:
    return "".join(line.strip().split()).casefold()


def _lines_match_for_overlap(a: str, b: str) -> bool:
    na = _norm_line_for_overlap(a)
    nb = _norm_line_for_overlap(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    if min(len(na), len(nb)) >= 8:
        return SequenceMatcher(None, na, nb).ratio() >= 0.88
    return False


def _append_non_overlapping_lines(acc: list[str], chunk: list[str]) -> None:
    cleaned_chunk = [ln.strip() for ln in chunk if ln and ln.strip()]
    if not cleaned_chunk:
        return
    if not acc:
        acc.extend(cleaned_chunk)
        return

    # Skip if `cleaned_chunk` is already an interior contiguous slice of `acc`.
    k_len = len(cleaned_chunk)
    if k_len <= len(acc):
        for start in range(len(acc) - k_len + 1):
            if all(
                _lines_match_for_overlap(acc[start + off], cleaned_chunk[off])
                for off in range(k_len)
            ):
                for off in range(k_len):
                    if len(cleaned_chunk[off]) > len(acc[start + off]):
                        acc[start + off] = cleaned_chunk[off]
                return

    max_ov = min(len(acc), k_len)
    best_ov = 0
    for ov in range(max_ov, 0, -1):
        if all(
            _lines_match_for_overlap(acc[-ov + idx], cleaned_chunk[idx])
            for idx in range(ov)
        ):
            best_ov = ov
            break

    for idx in range(best_ov):
        if len(cleaned_chunk[idx]) > len(acc[-best_ov + idx]):
            acc[-best_ov + idx] = cleaned_chunk[idx]
    acc.extend(cleaned_chunk[best_ov:])


def _classify_group_section_header(cleaned_label: str) -> str | None:
    if cleaned_label in _GROUP_NAME_LABELS:
        return "group_name"
    if cleaned_label in _GROUP_NOTICE_LABELS:
        return "group_notice"
    if cleaned_label in _GROUP_REMARK_LABELS:
        return "group_remark"
    if cleaned_label in _GROUP_ALIAS_LABELS:
        return "my_alias_in_group"
    if cleaned_label in _MUTE_LABELS:
        return "toggle:mute"
    if cleaned_label in _PIN_LABELS:
        return "toggle:pin"
    if cleaned_label in _DISPLAY_NAMES_LABELS:
        return "toggle:display_names"
    if cleaned_label in _BOTTOM_SENTINEL_LABELS:
        return "sentinel:bottom"
    if cleaned_label in _GROUP_OTHER_DRAWER_SECTION_LABELS:
        return "other"
    return None


def _collect_group_chat_info(
    pid: int,
    resolved_chat: str,
    header_member_count: int | None,
    baseline_overlays: set[int],
    initial_opened: OpenedDrawer,
    pre_pane_x: float | None,
    *,
    pre_pane_right: float | None = None,
) -> tuple[dict[str, Any], OpenedDrawer | None]:
    """
    Inspect a group `Chat Info` drawer in strictly read-only mode (zero clicks on
    `Group Name` or `Group Notice`), scrolling downward across short viewports if
    needed to assemble multi-line `Group Notice`, fields, and switch states.
    """
    snap0, d_rect0, d_boxes0, _ = initial_opened
    drawer_hdr_count: int | None = None
    for b in _cluster_and_merge_lines(d_boxes0, cy_tolerance=6.5, max_gap=14.0):
        m_hdr = _CHAT_INFO_GROUP_HEADER_RE.match(b.text.strip())
        if m_hdr is not None:
            drawer_hdr_count = int(m_hdr.group(1))
            break

    members, has_view_more, view_more_count = extract_group_drawer_members(
        d_rect0, d_boxes0
    )

    sec_lines: dict[str, list[str]] = {
        "group_name": [],
        "group_notice": [],
        "group_remark": [],
        "my_alias_in_group": [],
    }
    group_name_edges = EmojiEdgeFlags()
    sec_seen: set[str] = set()
    sec_closed: set[str] = set()
    seen_order: list[str] = []
    prev_open_sec: str | None = None

    toggles: dict[str, bool | None] = {
        "mute": None,
        "pin": None,
        "display_names": None,
    }
    saw_bottom_sentinel = False
    opened: OpenedDrawer | None = initial_opened
    latest_opened: OpenedDrawer | None = initial_opened

    for step in range(8):
        if opened is None:
            break
        latest_opened = opened
        snap, d_rect, d_boxes, is_ov = opened
        clean_boxes = _strip_right_edge_chevron_boxes(d_boxes, d_rect)
        has_top_hdr = any(
            b.rect.y < d_rect.y + 54.0
            and (
                _clean_label_text(b.text) in _CHAT_INFO_HEADER_LABELS
                or _CHAT_INFO_GROUP_HEADER_RE.match(b.text.strip()) is not None
            )
            for b in clean_boxes
        )
        body_top = (d_rect.y + 46.0) if has_top_hdr else (d_rect.y + 4.0)
        toggle_min_y = (d_rect.y + 48.0) if has_top_hdr else (d_rect.y + 14.0)
        left_col_max_x = d_rect.x + min(88.0, max(52.0, d_rect.width * 0.32))

        def _group_can_merge(prev: OCRTextBox, _cur: OCRTextBox, gap: float) -> bool:
            return not (
                gap >= 3.0
                and prev.rect.x <= left_col_max_x
                and not prev.text.rstrip().endswith((":", "："))
                and _clean_label_text(prev.text) in _GROUP_ALL_DRAWER_HEADERS
            )

        body_raw = [b for b in clean_boxes if b.rect.bottom > body_top + 4.0]
        merged = _cluster_and_merge_lines(
            body_raw,
            cy_tolerance=6.5,
            max_gap=14.0,
            can_merge=_group_can_merge,
        )
        logger.debug(
            "Group drawer frame %d lines: %s",
            step,
            [ln.text.strip() for ln in merged],
        )

        frame_chunks: list[tuple[str, list[tuple[str, OCRTextBox]], bool]] = []
        frame_seen_headers: list[str] = []
        active_sec: str | None = None
        active_hdr_box: OCRTextBox | None = None
        active_buf: list[tuple[str, OCRTextBox]] = []
        orphan_buf: list[tuple[str, OCRTextBox]] = []
        first_hdr_sec: str | None = None
        member_footer_y = body_top

        for ln in merged:
            raw = ln.text.strip()
            if not raw:
                continue
            cleaned = _clean_label_text(raw)
            m_vm = _VIEW_MORE_MEMBERS_RE.match(raw.rstrip(">＞› ").strip())
            if m_vm is not None:
                has_view_more = True
                if m_vm.group(1) and view_more_count is None:
                    view_more_count = int(m_vm.group(1))
                member_footer_y = max(member_footer_y, ln.rect.bottom + 2.0)
                orphan_buf.clear()
                continue
            if _CHAT_INFO_GROUP_HEADER_RE.match(raw) or (
                ln.rect.y < d_rect.y + 54.0 and cleaned in _CHAT_INFO_HEADER_LABELS
            ):
                continue
            if ln.rect.y < d_rect.y + 115.0 and _is_member_search_placeholder(cleaned):
                member_footer_y = max(member_footer_y, ln.rect.bottom + 2.0)
                orphan_buf.clear()
                continue

            cand_sec: str | None = None
            inline_val: str | None = None
            in_notice_flow = active_sec == "group_notice" or (
                active_sec is None and step > 0 and prev_open_sec == "group_notice"
            )
            if ln.rect.x <= left_col_max_x:
                cand_sec = _classify_group_section_header(cleaned)
                if cand_sec is None and not in_notice_flow:
                    for sec_key, lbls in (
                        ("group_name", _GROUP_NAME_LABELS),
                        ("group_notice", _GROUP_NOTICE_LABELS),
                        ("group_remark", _GROUP_REMARK_LABELS),
                        ("my_alias_in_group", _GROUP_ALIAS_LABELS),
                    ):
                        sp = _split_inline_label_value(
                            raw,
                            lbls,
                            allow_space=(
                                sec_key in ("group_name", "my_alias_in_group")
                                and sec_key not in frame_seen_headers
                            ),
                        )
                        if sp is not None:
                            cand_sec = sec_key
                            inline_val = sp[1]
                            break
            elif not in_notice_flow and cleaned in _BOTTOM_SENTINEL_LABELS:
                cand_sec = "sentinel:bottom"

            # Protect against a group literally named "备注" before Group Notice appears:
            if (
                active_sec == "group_name"
                and not active_buf
                and not sec_lines["group_name"]
                and "group_notice" not in sec_seen
                and active_hdr_box is not None
                and (ln.rect.y - active_hdr_box.rect.bottom) <= 34.0
                and cand_sec in ("group_remark", "my_alias_in_group", "other")
            ):
                cand_sec = None

            if cand_sec is not None:
                if first_hdr_sec is None:
                    first_hdr_sec = cand_sec
                frame_seen_headers.append(cand_sec)
                if active_sec in sec_lines:
                    frame_chunks.append((active_sec, active_buf, True))

                active_buf = []
                active_hdr_box = ln
                if cand_sec.startswith("toggle:"):
                    t_name = cand_sec.split(":", 1)[1]
                    if toggles[t_name] is None:
                        toggles[t_name] = inspect_drawer_toggle_state(
                            snap.image_1x,
                            d_rect,
                            ln.rect,
                            min_visible_y=toggle_min_y,
                        )
                    active_sec = cand_sec
                elif cand_sec == "sentinel:bottom":
                    if ln.rect.bottom <= d_rect.bottom - 8.0:
                        saw_bottom_sentinel = True
                    active_sec = cand_sec
                elif cand_sec in sec_lines:
                    active_sec = cand_sec
                    sec_seen.add(cand_sec)
                    if cand_sec not in seen_order:
                        seen_order.append(cand_sec)
                    same_right = _same_row_right_value_boxes(body_raw, ln)
                    if same_right:
                        same_right.sort(key=lambda b: b.rect.x)
                        r_txt = " ".join(
                            b.text.strip().rstrip(">＞›").strip() for b in same_right
                        ).strip()
                        if r_txt:
                            active_buf.append((r_txt, same_right[0]))
                    elif inline_val:
                        active_buf.append((inline_val, ln))
                else:
                    active_sec = cand_sec
                continue

            if active_sec is None:
                if (
                    step > 0
                    and prev_open_sec in sec_lines
                    and ln.rect.y >= member_footer_y
                ):
                    orphan_buf.append((raw, ln))
            elif active_sec in sec_lines:
                if active_hdr_box is not None and (
                    abs(ln.rect.center[1] - active_hdr_box.rect.center[1])
                    <= max(8.0, active_hdr_box.rect.height * 0.7)
                    and ln.rect.x >= active_hdr_box.rect.right + 4.0
                ):
                    # Already consumed via `_same_row_right_value_boxes` on the header row.
                    continue
                if active_sec != "group_notice" and active_hdr_box is not None:
                    if active_buf or (ln.rect.y - active_hdr_box.rect.bottom) > 36.0:
                        continue
                active_buf.append((raw, ln))

        if (
            step > 0
            and orphan_buf
            and prev_open_sec in sec_lines
            and prev_open_sec not in frame_seen_headers
        ):
            first_precedes_prev = (
                first_hdr_sec in seen_order
                and prev_open_sec in seen_order
                and seen_order.index(first_hdr_sec) <= seen_order.index(prev_open_sec)
            )
            if not first_precedes_prev:
                carry_closed = (
                    first_hdr_sec is not None and first_hdr_sec != prev_open_sec
                )
                frame_chunks.insert(0, (prev_open_sec, orphan_buf, carry_closed))

        if active_sec in sec_lines:
            frame_chunks.append((active_sec, active_buf, False))

        # Check whether we already have everything without scrolling further.
        top_clip_guard_y = (d_rect.y + 54.0) if has_top_hdr else (d_rect.y + 10.0)

        def _commit_chunks(is_bottom_frame: bool) -> None:
            nonlocal group_name_edges
            for sec_key, items, closed_by_next in frame_chunks:
                if sec_key in sec_closed:
                    continue
                filtered_texts: list[str] = []
                for txt_item, box_item in items:
                    if (
                        step > 0
                        and sec_lines[sec_key]
                        and box_item.rect.y < top_clip_guard_y
                    ):
                        continue
                    if (
                        not is_bottom_frame
                        and not closed_by_next
                        and box_item.rect.bottom > d_rect.bottom - 12.0
                    ):
                        continue
                    filtered_texts.append(txt_item)
                    if sec_key == "group_name" and not group_name_edges.any_emoji:
                        group_name_edges = detect_title_edge_emoji_pixels(
                            snap.image_1x,
                            box_item.rect,
                            col_min_x=d_rect.x + 12.0,
                            col_max_x=d_rect.right - 16.0,
                        )
                _append_non_overlapping_lines(sec_lines[sec_key], filtered_texts)
                if closed_by_next or is_bottom_frame:
                    sec_closed.add(sec_key)

        all_fields_closed_now = all(
            (k in sec_seen and (k in sec_closed or any(s == k and cl for s, _, cl in frame_chunks)))
            for k in ("group_name", "group_notice", "group_remark", "my_alias_in_group")
        )
        all_toggles_ready = all(v is not None for v in toggles.values())
        if (all_fields_closed_now and all_toggles_ready) or (
            saw_bottom_sentinel and all_toggles_ready
        ):
            _commit_chunks(is_bottom_frame=True)
            break

        if step >= 7:
            _commit_chunks(is_bottom_frame=True)
            break

        # Scroll drawer downward by ~50% of scrollable body height.
        body_rect = Rect(
            d_rect.x,
            d_rect.y + 52.0,
            d_rect.width,
            max(60.0, d_rect.height - 52.0),
        )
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
            snap.image_1x, body_rect, grid_size=(48, 64), insets=(6, 4, 18, 6)
        )
        prev_text_sig = tuple(ln.text.strip() for ln in merged)
        nudge_px = max(96.0, (d_rect.height - 52.0) * 0.48)
        units = compute_scroll_lines(nudge_px, min_lines=2, max_lines=24)
        scroll_pt = snap.to_screen_point(
            d_rect.center[0], d_rect.y + d_rect.height * 0.62
        )
        post_scroll(scroll_pt, down_sign * units)
        time.sleep(0.22)

        next_opened = _capture_open_drawer(
            pid,
            pre_overlay_ids=baseline_overlays,
            chat_pane_x=pre_pane_x,
            chat_pane_right=pre_pane_right,
        )
        if next_opened is None:
            _commit_chunks(is_bottom_frame=True)
            latest_opened = None
            break

        next_snap, next_rect, next_boxes, _ = next_opened
        next_body_rect = Rect(
            next_rect.x,
            next_rect.y + 52.0,
            next_rect.width,
            max(60.0, next_rect.height - 52.0),
        )
        next_sig = compute_region_signature(
            next_snap.image_1x, next_body_rect, grid_size=(48, 64), insets=(6, 4, 18, 6)
        )
        next_clean = _strip_right_edge_chevron_boxes(next_boxes, next_rect)
        next_has_top = any(
            b.rect.y < next_rect.y + 54.0
            and (
                _clean_label_text(b.text) in _CHAT_INFO_HEADER_LABELS
                or _CHAT_INFO_GROUP_HEADER_RE.match(b.text.strip()) is not None
            )
            for b in next_clean
        )
        next_body_min_y = (next_rect.y + 50.0) if next_has_top else (next_rect.y + 8.0)
        next_left_max_x = next_rect.x + min(88.0, max(52.0, next_rect.width * 0.32))
        next_merged = _cluster_and_merge_lines(
            [b for b in next_clean if b.rect.bottom > next_body_min_y],
            cy_tolerance=6.5,
            max_gap=14.0,
            can_merge=lambda prev, _cur, gap: not (
                gap >= 3.0
                and prev.rect.x <= next_left_max_x
                and not prev.text.rstrip().endswith((":", "："))
                and _clean_label_text(prev.text) in _GROUP_ALL_DRAWER_HEADERS
            ),
        )
        next_text_sig = tuple(ln.text.strip() for ln in next_merged)
        hit_bottom = signatures_match(prev_sig, next_sig) and (
            next_text_sig == prev_text_sig
        )
        _commit_chunks(is_bottom_frame=hit_bottom)
        if hit_bottom:
            latest_opened = next_opened
            break

        if active_sec in sec_lines and active_sec not in sec_closed:
            prev_open_sec = active_sec
        elif (
            active_sec is None
            and first_hdr_sec is None
            and prev_open_sec in sec_lines
            and prev_open_sec not in sec_closed
        ):
            prev_open_sec = prev_open_sec
        else:
            prev_open_sec = None
        opened = next_opened

    raw_gname = (
        _join_adjacent_text(sec_lines["group_name"][0], sec_lines["group_name"][1], 4.0)
        if len(sec_lines["group_name"]) >= 2
        else (sec_lines["group_name"][0] if sec_lines["group_name"] else None)
    )
    group_name = _clean_single_line_value(raw_gname, _GROUP_NAME_PLACEHOLDERS)
    if group_name:
        group_name = canonicalize_chat_title(
            group_name,
            requested_name=resolved_chat,
            edges=group_name_edges,
        ) or group_name
    group_notice = _clean_multiline_value(
        sec_lines["group_notice"], _GROUP_NOTICE_PLACEHOLDERS
    )
    group_notice_truncated = bool(
        group_notice and group_notice.rstrip().endswith(("...", "…"))
    )
    group_remark = _clean_single_line_value(
        sec_lines["group_remark"][0] if sec_lines["group_remark"] else None,
        _GROUP_REMARK_PLACEHOLDERS,
    )
    my_alias = _clean_single_line_value(
        sec_lines["my_alias_in_group"][0] if sec_lines["my_alias_in_group"] else None,
        _GROUP_ALIAS_PLACEHOLDERS,
    )

    prelim_truncated = has_view_more
    member_count = (
        drawer_hdr_count
        if drawer_hdr_count is not None
        else (
            view_more_count
            if view_more_count is not None
            else (
                header_member_count
                if header_member_count is not None
                else (len(members) if (members and not prelim_truncated) else None)
            )
        )
    )
    members_truncated = bool(
        has_view_more
        or (member_count is not None and len(members) < member_count)
    )

    payload: dict[str, Any] = {
        "ok": True,
        "chat_name": resolved_chat,
        "chat_type": "group",
        "member_count": member_count,
        "group_name": group_name,
        "group_notice": group_notice,
        "group_notice_truncated": group_notice_truncated,
        "group_remark": group_remark,
        "my_alias_in_group": my_alias,
        "members": members,
        "members_truncated": members_truncated,
        "mute_notifications": toggles["mute"],
        "pin_to_top": toggles["pin"],
        "display_member_names": toggles["display_names"],
    }
    return (payload, latest_opened)


def _extract_tags_from_raw_boxes(
    raw_boxes: list[OCRTextBox],
    tag_label_box: OCRTextBox,
    next_section_y: float,
    card_rect: Rect,
) -> list[str]:
    """Split multi-pill tag boxes (`gap >= 6pt` or `[,，、]`) without gluing adjacent pills."""
    min_x = max(card_rect.x + 56.0, tag_label_box.rect.right + 4.0)
    min_y = tag_label_box.rect.y - 6.0
    cands = [
        b
        for b in _strip_right_edge_chevron_boxes(raw_boxes, card_rect)
        if b is not tag_label_box
        and b.rect.x >= min_x
        and b.rect.center[1] >= min_y
        and b.rect.center[1] < next_section_y - 2.0
    ]
    if not cands:
        inline = _split_inline_label_value(
            tag_label_box.text, _TAG_LABELS, allow_space=False
        )
        if inline is None:
            return []
        raw_tokens = re.split(r"[,，、]+", inline[1])
    else:
        pills = _cluster_and_merge_lines(cands, cy_tolerance=6.5, max_gap=5.5)
        raw_tokens = []
        for pill in pills:
            raw_tokens.extend(re.split(r"[,，、]+", pill.text))

    tags: list[str] = []
    seen_ci: set[str] = set()
    for tok in raw_tokens:
        cleaned = _clean_single_line_value(tok, _TAG_PLACEHOLDERS)
        if (
            cleaned
            and _clean_label_text(cleaned) not in _CONTACT_CARD_FOOTER_ACTIONS
            and cleaned.casefold() not in seen_ci
        ):
            seen_ci.add(cleaned.casefold())
            tags.append(cleaned)
    return tags


def parse_contact_profile_card(
    card_snap: WindowSnapshot,
    card_boxes: list[OCRTextBox],
    resolved_chat: str,
) -> dict[str, Any]:
    """
    Parse a 1-on-1 Contact Profile Card in a single zero-click, zero-scroll pass,
    handling both remarked (`Remark` title + `Nickname:` sub-line) and unremarked
    (`Nickname` title only) WeChat 4.x card layouts.
    """
    card_rect = Rect(0.0, 0.0, card_snap.bounds.width, card_snap.bounds.height)
    clean_boxes = _strip_right_edge_chevron_boxes(card_boxes, card_rect)
    left_label_max_x = card_rect.x + min(78.0, max(58.0, card_rect.width * 0.24))
    merged = _cluster_and_merge_lines(
        clean_boxes,
        cy_tolerance=6.5,
        max_gap=14.0,
        can_merge=lambda prev, _cur, gap: not (
            gap >= 3.0
            and prev.rect.x <= left_label_max_x
            and not prev.text.rstrip().endswith((":", "："))
            and _clean_label_text(prev.text) in _CONTACT_BODY_SECTION_LABELS
        ),
    )

    wechat_id: str | None = None
    explicit_nickname: str | None = None
    body_remark: str | None = None
    region: str | None = None
    source: str | None = None
    desc_lines: list[str] = []
    tags: list[str] = []

    first_meta_y = card_rect.height

    def _skip_same_row_right(cur_idx: int, anchor: OCRTextBox) -> int:
        tol = max(8.0, anchor.rect.height * 0.7)
        nxt_i = cur_idx + 1
        while nxt_i < n_lines:
            cand_b = merged[nxt_i]
            if (
                abs(cand_b.rect.center[1] - anchor.rect.center[1]) <= tol
                and cand_b.rect.x >= anchor.rect.right + 4.0
            ):
                nxt_i += 1
            else:
                break
        return nxt_i

    # Pass 1: locate header metadata (`Nickname:`, `Weixin ID:`, `Region:`) and body rows.
    idx = 0
    n_lines = len(merged)
    while idx < n_lines:
        ln = merged[idx]
        raw = ln.text.strip()
        cleaned = _clean_label_text(raw)

        if cleaned in _CONTACT_CARD_FOOTER_ACTIONS:
            first_meta_y = min(first_meta_y, ln.rect.y)
            idx += 1
            continue

        # Header or body WeChat ID
        sp_wx = _split_inline_label_value(raw, _WECHAT_ID_LABELS, allow_space=False)
        if sp_wx is not None or (
            ln.rect.x <= left_label_max_x and cleaned in _WECHAT_ID_LABELS
        ):
            first_meta_y = min(first_meta_y, ln.rect.y)
            if sp_wx is not None:
                wechat_id = wechat_id or _clean_single_line_value(sp_wx[1])
                idx += 1
            else:
                sr = _same_row_right_value_boxes(clean_boxes, ln)
                if sr:
                    sr.sort(key=lambda b: b.rect.x)
                    wechat_id = wechat_id or _clean_single_line_value(
                        " ".join(b.text.strip() for b in sr)
                    )
                idx = _skip_same_row_right(idx, ln)
            continue

        # Header explicit Nickname (`Nickname: Alice` / `昵称：Alice`)
        sp_nick = _split_inline_label_value(raw, _NICKNAME_LABELS, allow_space=False)
        if sp_nick is not None or (
            ln.rect.x <= left_label_max_x and cleaned in _NICKNAME_LABELS
        ):
            first_meta_y = min(first_meta_y, ln.rect.y)
            if sp_nick is not None:
                explicit_nickname = explicit_nickname or _clean_single_line_value(
                    sp_nick[1]
                )
                idx += 1
            else:
                sr = _same_row_right_value_boxes(clean_boxes, ln)
                if sr:
                    sr.sort(key=lambda b: b.rect.x)
                    explicit_nickname = explicit_nickname or _clean_single_line_value(
                        " ".join(b.text.strip() for b in sr)
                    )
                idx = _skip_same_row_right(idx, ln)
            continue

        # Header or body Region (`Region: ...` / `地区：...` or two-column row)
        sp_reg = _split_inline_label_value(raw, _REGION_LABELS, allow_space=False)
        if sp_reg is not None or (
            ln.rect.x <= left_label_max_x and cleaned in _REGION_LABELS
        ):
            if ln.rect.x > card_rect.x + 60.0:
                first_meta_y = min(first_meta_y, ln.rect.y)
            if sp_reg is not None:
                region = region or _clean_single_line_value(sp_reg[1])
                idx += 1
            else:
                sr = _same_row_right_value_boxes(clean_boxes, ln)
                if sr:
                    sr.sort(key=lambda b: b.rect.x)
                    region = region or _clean_single_line_value(
                        " ".join(b.text.strip() for b in sr)
                    )
                idx = _skip_same_row_right(idx, ln)
            continue

        if ln.rect.x <= left_label_max_x:
            # Body Remark row
            sp_rem = _split_inline_label_value(
                raw, _CONTACT_REMARK_LABELS, allow_space=False
            )
            if sp_rem is not None or cleaned in _CONTACT_REMARK_LABELS:
                first_meta_y = min(first_meta_y, ln.rect.y)
                if sp_rem is not None:
                    body_remark = body_remark or _clean_single_line_value(
                        sp_rem[1], _CONTACT_REMARK_EXTRA_PLACEHOLDERS
                    )
                    idx += 1
                else:
                    sr = _same_row_right_value_boxes(clean_boxes, ln)
                    if sr:
                        sr.sort(key=lambda b: b.rect.x)
                        body_remark = body_remark or _clean_single_line_value(
                            " ".join(b.text.strip() for b in sr),
                            _CONTACT_REMARK_EXTRA_PLACEHOLDERS,
                        )
                        idx = _skip_same_row_right(idx, ln)
                    elif idx + 1 < n_lines:
                        nxt = merged[idx + 1]
                        if (
                            (nxt.rect.y - ln.rect.bottom) <= 28.0
                            and _clean_label_text(nxt.text)
                            not in _CONTACT_BODY_SECTION_LABELS
                        ):
                            body_remark = body_remark or _clean_single_line_value(
                                nxt.text, _CONTACT_REMARK_EXTRA_PLACEHOLDERS
                            )
                            idx += 2
                        else:
                            idx += 1
                    else:
                        idx += 1
                continue

            # Body Tags row
            sp_tag = _split_inline_label_value(raw, _TAG_LABELS, allow_space=False)
            if sp_tag is not None or cleaned in _TAG_LABELS:
                first_meta_y = min(first_meta_y, ln.rect.y)
                next_sec_y = card_rect.bottom
                stop_idx = n_lines
                for j in range(idx + 1, n_lines):
                    cand_j = merged[j]
                    if cand_j.rect.center[1] <= ln.rect.center[1] + 8.0:
                        continue
                    cand_clean = _clean_label_text(cand_j.text)
                    if cand_clean in _CONTACT_CARD_FOOTER_ACTIONS or (
                        cand_j.rect.x <= left_label_max_x
                        and (
                            cand_clean in _CONTACT_BODY_SECTION_LABELS
                            or _split_inline_label_value(
                                cand_j.text,
                                _CONTACT_BODY_SECTION_LABELS,
                                allow_space=False,
                            )
                            is not None
                        )
                    ):
                        next_sec_y = cand_j.rect.y
                        stop_idx = j
                        break
                if not tags:
                    tags = _extract_tags_from_raw_boxes(
                        card_boxes, ln, next_sec_y, card_rect
                    )
                idx = stop_idx
                continue

            # Body Description row (multi-line safe: does NOT break on "From UIUC..."!)
            sp_desc = _split_inline_label_value(
                raw, _CONTACT_DESC_LABELS, allow_space=False
            )
            if sp_desc is not None or cleaned in _CONTACT_DESC_LABELS:
                first_meta_y = min(first_meta_y, ln.rect.y)
                if sp_desc is not None:
                    desc_lines.append(sp_desc[1])
                else:
                    sr = _same_row_right_value_boxes(clean_boxes, ln)
                    if sr:
                        sr.sort(key=lambda b: b.rect.x)
                        desc_lines.append(" ".join(b.text.strip() for b in sr))
                same_row_tol_y = max(8.0, ln.rect.height * 0.7)
                prev_desc_bottom = ln.rect.bottom
                j = idx + 1
                while j < n_lines:
                    nxt = merged[j]
                    if (
                        abs(nxt.rect.center[1] - ln.rect.center[1]) <= same_row_tol_y
                        and nxt.rect.x >= ln.rect.right + 4.0
                    ):
                        prev_desc_bottom = max(prev_desc_bottom, nxt.rect.bottom)
                        j += 1
                        continue
                    nxt_raw = nxt.text.strip()
                    nxt_clean = _clean_label_text(nxt_raw)
                    if nxt_clean in _CONTACT_CARD_FOOTER_ACTIONS or (
                        nxt.rect.x <= left_label_max_x
                        and (
                            nxt_clean in _CONTACT_BODY_SECTION_LABELS
                            or _split_inline_label_value(
                                nxt_raw, _CONTACT_BODY_SECTION_LABELS, allow_space=False
                            )
                            is not None
                        )
                    ):
                        break
                    if (nxt.rect.y - prev_desc_bottom) > 42.0:
                        break
                    desc_lines.append(nxt_raw)
                    prev_desc_bottom = nxt.rect.bottom
                    j += 1
                idx = j
                continue

            # Body Source row (strict standalone label or explicit colon `From:` / `来源：`)
            sp_src = _split_inline_label_value(raw, _SOURCE_LABELS, allow_space=False)
            if sp_src is not None or cleaned in _SOURCE_LABELS:
                first_meta_y = min(first_meta_y, ln.rect.y)
                if sp_src is not None:
                    source = source or _clean_single_line_value(sp_src[1])
                    idx += 1
                else:
                    sr = _same_row_right_value_boxes(clean_boxes, ln)
                    if sr:
                        sr.sort(key=lambda b: b.rect.x)
                        source = source or _clean_single_line_value(
                            " ".join(b.text.strip() for b in sr)
                        )
                        idx = _skip_same_row_right(idx, ln)
                    elif idx + 1 < n_lines:
                        nxt = merged[idx + 1]
                        if (
                            (nxt.rect.y - ln.rect.bottom) <= 28.0
                            and _clean_label_text(nxt.text)
                            not in _CONTACT_BODY_SECTION_LABELS
                        ):
                            source = source or _clean_single_line_value(nxt.text)
                            idx += 2
                        else:
                            idx += 1
                    else:
                        idx += 1
                continue

            if cleaned in _CONTACT_BODY_SECTION_LABELS:
                first_meta_y = min(first_meta_y, ln.rect.y)

        idx += 1

    # Pass 2: primary title in top-right of avatar (`x >= 56`, above `first_meta_y`).
    header_cutoff_y = min(first_meta_y - 1.0, card_rect.height * 0.42)
    title_cands = [
        b
        for b in merged
        if b.rect.center[1] < header_cutoff_y
        and b.rect.x >= 56.0
        and b.rect.x < card_rect.width - 42.0
        and b.text.strip() not in {"...", "…", "⋯"}
        and _clean_label_text(b.text) not in _CONTACT_BODY_SECTION_LABELS
    ]
    header_title: str | None = None
    if title_cands:
        bright_titles = [
            b
            for b in title_cands
            if is_primary_text_box(
                card_snap.image_1x, b.rect, dark_min_bright=165, light_max_dark=125
            )
        ]
        chosen = (bright_titles or title_cands)[0]
        cleaned_hdr = re.sub(r"\s*[♂♀]\s*$", "", chosen.text.strip()).strip()
        if cleaned_hdr:
            header_title = cleaned_hdr

    # 3-branch nickname vs remark resolution:
    if explicit_nickname:
        nickname: str | None = explicit_nickname
        remark: str | None = body_remark or header_title or resolved_chat
    elif body_remark:
        remark = body_remark
        if header_title and header_title.casefold() != body_remark.casefold():
            nickname = header_title
        elif wechat_id is not None:
            # When remark equals original nickname, WeChat omits the redundant `Nickname:` line.
            nickname = header_title or body_remark
        else:
            nickname = None
    else:
        remark = None
        nickname = header_title or resolved_chat

    description = _clean_multiline_value(desc_lines, _CONTACT_DESC_PLACEHOLDERS)
    return {
        "nickname": nickname,
        "wechat_id": wechat_id,
        "remark": remark,
        "description": description,
        "tags": tags,
        "region": region,
        "source": source,
    }


def _drawer_has_contact_member_slot(
    image_1x: Image.Image, drawer_rect: Rect, drawer_boxes: list[OCRTextBox]
) -> bool:
    """
    Distinguish a real 1-on-1 contact drawer (which renders the slot-0 member tile
    and `+` add-member tile near the top) from simplified official/service drawers.
    """
    top_limit = drawer_rect.y + 172.0
    clean_boxes = _strip_right_edge_chevron_boxes(drawer_boxes, drawer_rect)
    for box in clean_boxes:
        if box.rect.y <= top_limit and box.text.strip() in {"+", "＋"}:
            return True

    known_sections = _ALL_KNOWN_SECTION_LABELS | _GROUP_ALL_DRAWER_HEADERS
    for box in _cluster_and_merge_lines(clean_boxes, cy_tolerance=6.5, max_gap=14.0):
        txt = box.text.strip()
        if not txt:
            continue
        cleaned = _clean_label_text(txt)
        if not cleaned or cleaned in _CHAT_INFO_HEADER_LABELS:
            continue
        if cleaned in known_sections:
            if box.rect.y < drawer_rect.y + 124.0:
                return False
            break
        if drawer_rect.y + 56.0 <= box.rect.y <= top_limit:
            return True

    # Emoji-only contact caption fallback: check avatar square pixel variance in slot-0.
    w, h = image_1x.size
    x0 = max(0, int(drawer_rect.x + 14.0))
    x1 = min(w, int(drawer_rect.x + min(76.0, drawer_rect.width * 0.36)))
    y0 = max(0, int(drawer_rect.y + 52.0))
    y1 = min(h, int(drawer_rect.y + 118.0))
    if x1 - x0 >= 12 and y1 - y0 >= 12:
        rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
        px = rgb.load()
        if px is not None:
            bg_r, bg_g, bg_b = px[max(0, int(drawer_rect.x + 6.0)), y0]
            hits = 0
            for y in range(y0, y1, 2):
                for x in range(x0, x1, 2):
                    r, g, b = px[x, y]
                    if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 14:
                        hits += 1
            if hits >= 20:
                return True
    return False


def _extract_contact_drawer_toggles(
    snap: WindowSnapshot, drawer_rect: Rect, drawer_boxes: list[OCRTextBox]
) -> tuple[bool | None, bool | None]:
    mute: bool | None = None
    pin: bool | None = None
    clean_boxes = _strip_right_edge_chevron_boxes(drawer_boxes, drawer_rect)
    for ln in _cluster_and_merge_lines(clean_boxes, cy_tolerance=6.5, max_gap=14.0):
        cleaned = _clean_label_text(ln.text)
        if cleaned in _MUTE_LABELS and mute is None:
            mute = inspect_drawer_toggle_state(
                snap.image_1x, drawer_rect, ln.rect, min_visible_y=drawer_rect.y + 48.0
            )
        elif cleaned in _PIN_LABELS and pin is None:
            pin = inspect_drawer_toggle_state(
                snap.image_1x, drawer_rect, ln.rect, min_visible_y=drawer_rect.y + 48.0
            )
    return (mute, pin)


def _open_contact_profile_card_readonly(
    pid: int,
    drawer_snap: WindowSnapshot,
    drawer_rect: Rect,
    drawer_boxes: list[OCRTextBox],
    pre_profile_ids: set[int],
) -> tuple[WindowSnapshot, list[OCRTextBox]]:
    """Click the slot-0 contact avatar in `Chat Info` to open the Contact Profile Card."""
    av_lx, av_ly = locate_drawer_first_member_avatar(
        drawer_snap.image_1x, drawer_rect, drawer_boxes
    )
    av_sx, av_sy = drawer_snap.to_screen_point(av_lx, av_ly)

    def _probe_card() -> tuple[WindowSnapshot, list[OCRTextBox]] | None:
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

    for attempt in range(2):
        click_screen_point(av_sx, av_sy)
        found = poll_until(
            _probe_card,
            timeout=1.4 if attempt == 0 else 1.0,
            interval=0.14,
            sleep_first=True,
        )
        if found is not None:
            return found

    raise ChatInfoEditError(
        "profile_card_not_found",
        "Clicked contact avatar in Chat Info drawer, but Contact Profile card did not appear.",
    )


def get_chat_info_for_open_chat(
    resolved_chat: str | None = None,
) -> dict[str, Any]:
    """
    Inspect metadata for the currently open WeChat chat in strictly read-only mode,
    returning structured `"group"`, `"contact"`, or `"builtin"` metadata and closing
    any opened `Chat Info` drawer or Contact Profile popover in `finally`.
    """
    pid, main_snap, layout = get_or_capture_main_window(
        activate_fn=activate_wechat,
        find_window_fn=find_main_wechat_window,
        capture_fn=capture_window,
        layout_fn=detect_main_window_layout,
        post_activate_sleep=0.1,
    )
    pre_pane_x = float(layout.chat_pane.x)
    pre_pane_right = float(layout.chat_pane.right)
    baseline_overlays = _snapshot_overlay_ids(pid)
    existing = _capture_open_drawer(
        pid,
        pre_overlay_ids=set(),
        main_snap=main_snap,
        chat_pane_x=pre_pane_x,
        chat_pane_right=pre_pane_right,
    )
    if existing is None and layout.chat_header is None:
        raise ChatInfoEditError(
            "no_active_chat",
            "No chat is currently open in WeChat. Pass `chat_name` or call `list_recent_chats` first.",
        )

    hdr_title: str | None = None
    hdr_member_count: int | None = None
    if layout.chat_header is not None:
        eff_hdr = layout.chat_header
        if existing is not None and not existing[3]:
            uncovered_hdr_w = existing[1].x - eff_hdr.x
            eff_hdr = (
                Rect(eff_hdr.x, eff_hdr.y, uncovered_hdr_w, eff_hdr.height)
                if uncovered_hdr_w >= 48.0
                else None
            )
        if eff_hdr is not None:
            hdr_title, hdr_member_count = extract_chat_title_and_count_from_header(
                main_snap, eff_hdr
            )
    elif existing is not None and not existing[3]:
        uncovered_w = existing[1].x - pre_pane_x
        if uncovered_w >= 48.0:
            synth_hdr = Rect(pre_pane_x, 0.0, uncovered_w, 52.0)
            hdr_title, hdr_member_count = extract_chat_title_and_count_from_header(
                main_snap, synth_hdr
            )

    chat_title = hdr_title or (resolved_chat.strip() if resolved_chat else None)
    if chat_title and resolved_chat:
        chat_title = canonicalize_chat_title(
            chat_title, requested_name=resolved_chat
        ) or chat_title
    if not chat_title and existing is None:
        raise ChatInfoEditError(
            "no_active_chat",
            "Could not detect an open chat title in WeChat's chat header.",
        )
    effective_title = chat_title or ""
    from .chat_title_utils import format_non_chat_folder_error, is_sidebar_aggregator_name

    if is_sidebar_aggregator_name(effective_title) or is_sidebar_aggregator_name(
        resolved_chat
    ):
        bad_name = (resolved_chat or effective_title).strip()
        err_code, err_msg = format_non_chat_folder_error(bad_name)
        raise ChatInfoEditError(err_code, err_msg, {"chat_name": bad_name})

    if effective_title and (
        effective_title.casefold() in BUILTIN_NO_DRAWER_CHAT_NAMES
        or (
            resolved_chat is not None
            and resolved_chat.strip().casefold() in BUILTIN_NO_DRAWER_CHAT_NAMES
        )
    ):
        return _builtin_payload(effective_title, drawer_available=False)

    if existing is None:
        assert layout.chat_header is not None
        detected_more = detect_chat_header_more_button(
            main_snap.image_1x, layout.chat_header
        )
        if detected_more is None and hdr_member_count is None:
            return _builtin_payload(effective_title, drawer_available=False)
        more_lx, more_ly = (
            detected_more
            if detected_more is not None
            else locate_chat_header_more_button(main_snap.image_1x, layout.chat_header)
        )
    elif layout.chat_header is not None:
        more_lx, more_ly = locate_chat_header_more_button(
            main_snap.image_1x, layout.chat_header
        )
    else:
        more_lx = max(24.0, pre_pane_right - 24.0)
        more_ly = 26.0
    more_pt = main_snap.to_screen_point(more_lx, more_ly)

    latest_verified_drawer: OpenedDrawer | None = None
    opened_any_ui = existing is not None
    result_payload: dict[str, Any] | None = None
    closed_snap: WindowSnapshot | None = None

    try:
        if existing is not None:
            opened = existing
        else:
            pre_click_overlays = _snapshot_overlay_ids(
                pid, min_width=120.0, min_height=80.0
            )
            opened_any_ui = True
            click_screen_point(more_pt[0], more_pt[1])
            opened_opt = poll_until(
                lambda: _capture_open_drawer(
                    pid,
                    pre_overlay_ids=pre_click_overlays,
                    chat_pane_x=pre_pane_x,
                    chat_pane_right=pre_pane_right,
                ),
                timeout=1.8,
                interval=0.16,
                sleep_first=True,
            )
            if opened_opt is None:
                extra_cards = list_wechat_overlay_windows(
                    pid,
                    min_width=160.0,
                    min_height=120.0,
                    include_aux_layer0=True,
                    exclude_window_ids=pre_click_overlays,
                )
                if extra_cards:
                    result_payload = _builtin_payload(
                        effective_title, drawer_available=False
                    )
                    return result_payload
                raise ChatInfoEditError(
                    "drawer_open_failed",
                    "Clicked top-right '...' button, but WeChat's Chat Info drawer did not appear.",
                )
            opened = opened_opt

        d_snap, d_rect, d_boxes, is_ov = opened
        if is_ov:
            baseline_overlays.discard(d_snap.window_id)
        latest_verified_drawer = opened

        chat_kind = classify_drawer_chat_type(d_boxes)
        if chat_kind == "group":
            result_payload, latest_verified_drawer = _collect_group_chat_info(
                pid,
                effective_title,
                hdr_member_count,
                baseline_overlays,
                opened,
                pre_pane_x,
                pre_pane_right=pre_pane_right,
            )
            return result_payload

        mute, pin = _extract_contact_drawer_toggles(d_snap, d_rect, d_boxes)
        if chat_kind == "unknown" or not _drawer_has_contact_member_slot(
            d_snap.image_1x, d_rect, d_boxes
        ):
            result_payload = _builtin_payload(
                effective_title,
                drawer_available=(chat_kind != "unknown"),
                mute_notifications=mute,
                pin_to_top=pin,
            )
            return result_payload

        pre_profile_ids = set(baseline_overlays)
        if is_ov:
            pre_profile_ids.add(d_snap.window_id)

        # Clear `latest_verified_drawer` before opening Profile Card so `finally`
        # always re-probes whether `Escape` also closed the drawer.
        latest_verified_drawer = None
        with require_foreground_session(
            pid,
            reason="contact_profile_popover",
            extra={"chat_name": effective_title},
        ):
            card_snap, card_boxes = _open_contact_profile_card_readonly(
                pid, d_snap, d_rect, d_boxes, pre_profile_ids
            )
            profile_fields = parse_contact_profile_card(
                card_snap, card_boxes, effective_title
            )

        if mute is None or pin is None:
            still_cards = list_wechat_overlay_windows(
                pid,
                min_width=80.0,
                min_height=48.0,
                include_aux_layer0=True,
                exclude_window_ids=pre_profile_ids,
            )
            if still_cards:
                card_wid = int(still_cards[0].get("window_id", 0))
                if card_wid > 0:
                    with target_window_context(pid, card_wid):
                        press_escape()
                else:
                    press_escape()
                time.sleep(0.16)
            cur_opened = _capture_open_drawer(
                pid,
                pre_overlay_ids=baseline_overlays,
                chat_pane_x=pre_pane_x,
                chat_pane_right=pre_pane_right,
            )
            for _ in range(4):
                if cur_opened is None:
                    latest_verified_drawer = None
                    break
                latest_verified_drawer = cur_opened
                cs, cr, cb, c_ov = cur_opened
                m_cur, p_cur = _extract_contact_drawer_toggles(cs, cr, cb)
                if mute is None and m_cur is not None:
                    mute = m_cur
                if pin is None and p_cur is not None:
                    pin = p_cur
                if mute is not None and pin is not None:
                    break
                win_info = (
                    {"window_id": cs.window_id, "title": cs.title, "bounds": cs.bounds}
                    if c_ov
                    else find_main_wechat_window(pid)
                )
                up_sign = get_upward_scroll_sign(win_info, cr)
                prev_sig = compute_region_signature(
                    cs.image_1x, cr, grid_size=(48, 64), insets=(6, 6, 18, 6)
                )
                units = compute_scroll_lines(
                    max(80.0, (cr.height - 48.0) * 0.48), min_lines=2, max_lines=20
                )
                post_scroll(
                    cs.to_screen_point(cr.center[0], cr.y + cr.height * 0.62),
                    -up_sign * units,
                )
                time.sleep(0.20)
                nxt_opened = _capture_open_drawer(
                    pid,
                    pre_overlay_ids=baseline_overlays,
                    chat_pane_x=pre_pane_x,
                    chat_pane_right=pre_pane_right,
                )
                if nxt_opened is None:
                    latest_verified_drawer = None
                    break
                if signatures_match(
                    prev_sig,
                    compute_region_signature(
                        nxt_opened[0].image_1x,
                        nxt_opened[1],
                        grid_size=(48, 64),
                        insets=(6, 6, 18, 6),
                    ),
                ):
                    latest_verified_drawer = nxt_opened
                    break
                cur_opened = nxt_opened

        result_payload = {
            "ok": True,
            "chat_name": effective_title,
            "chat_type": "contact",
            **profile_fields,
            "mute_notifications": mute,
            "pin_to_top": pin,
        }
        return result_payload
    except BaseException:
        latest_verified_drawer = None
        raise
    finally:
        if opened_any_ui:
            try:
                close_kw: dict[str, Any] = {
                    "known_open_drawer": latest_verified_drawer,
                    "chat_pane_x": pre_pane_x,
                }
                if pre_pane_right < main_snap.bounds.width - 1.0:
                    close_kw["chat_pane_right"] = pre_pane_right
                closed_snap = _close_drawer_and_overlays(
                    pid,
                    baseline_overlays,
                    more_pt,
                    **close_kw,
                )
            finally:
                invalidate_main_window_cache()
        need_post_close_title = result_payload is not None and (
            not result_payload.get("chat_name")
            or (resolved_chat is None and existing is not None and not existing[3])
        )
        if need_post_close_title and result_payload is not None:
            recovered_title: str | None = None
            if closed_snap is not None:
                try:
                    c_layout = detect_main_window_layout(closed_snap.image_1x)
                    if c_layout.chat_header is not None:
                        recovered_title, _ = extract_chat_title_and_count_from_header(
                            closed_snap, c_layout.chat_header
                        )
                except Exception:
                    recovered_title = None
            result_payload["chat_name"] = (
                recovered_title
                or result_payload.get("chat_name")
                or result_payload.get("group_name")
                or result_payload.get("remark")
                or result_payload.get("nickname")
                or ""
            )
