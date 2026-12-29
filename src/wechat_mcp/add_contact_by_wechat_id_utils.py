from __future__ import annotations

import time
from typing import Any

from PIL import Image
import Quartz

from .logging_config import logger
from .wechat_errors import (
    find_structured_runtime_error,
    find_wechat_operation_error,
)
from .wechat_input import require_foreground_session, target_window_context
from .wechat_accessibility import (
    KEY_W,
    _collect_search_entries,
    activate_wechat,
    click_element_center,
    click_screen_point,
    dismiss_search_popup_if_open,
    find_bottom_action_box,
    focus_and_type_search,
    get_search_list,
    is_wechat_green_rgb,
    paste_text,
    poll_until,
    press_escape,
    scroll_popup_down,
    send_key_with_modifiers,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    find_box_matching_phrases,
    find_wechat_window_by_title,
    list_wechat_windows,
    ocr_region,
)

_default_find_wechat_window_by_title = find_wechat_window_by_title

_ADD_CONTACTS_TITLES = ("Add Contacts", "添加朋友")
_FRIEND_REQUEST_TITLES = ("Send Friend Request", "申请添加朋友", "发送添加朋友申请")

_SEARCH_ID_PREFIXES = (
    "search weixin id",
    "search wechat id",
    "search mobile",
    "网络查找微信号",
    "网络查找wechat id",
    "网络查找手机号",
    "网络查找手机",
    "网络查找qq号",
    "网络查找qq",
    "搜索微信号",
    "搜索手机号",
    "搜索qq号",
    "查找微信号",
    "查找手机号",
    "查找手机",
    "查找qq号",
    "查找qq",
)
_NOT_FOUND_PHRASES = (
    "user not found",
    "unable to find",
    "does not exist",
    "account exception",
    "无法找到该用户",
    "该用户不存在",
    "用户不存在",
    "被搜账号状态异常",
    "帐号状态异常",
    "账号状态异常",
    "操作过于频繁",
)
_ADD_TO_CONTACTS_LABELS = ("add to contacts", "添加到通讯录")
_ALREADY_CONTACT_MSG_LABELS = ("messages", "send message", "发消息")
_MSG_HEADER_LABELS = (
    "send friend request",
    "attach a message",
    "发送添加朋友申请",
    "申请添加朋友",
)
_ALIAS_HEADER_LABELS = (
    "alias",
    "set alias",
    "set alias and tags",
    "add alias",
    "设置备注和标签",
    "设置备注",
    "备注名",
    "备注",
    "添加备注名",
)
_PRIVACY_ALL_LABELS = (
    "chats, moments, werun, etc.",
    "chats, moments",
    "聊天、朋友圈、微信运动等",
    "聊天、朋友圈、wechat运动等",
    "聊天、朋友圈",
)
_PRIVACY_CHATS_ONLY_LABELS = ("chats only", "仅聊天")
_HIDE_MY_POSTS_LABELS = (
    "hide my posts",
    "不让他（她）看",
    "不让他(她)看",
    "不让他看",
    "不让她看",
)
_HIDE_THEIR_POSTS_LABELS = (
    "hide their posts",
    "hide their moments",
    "不看他（她）",
    "不看他(她)",
    "不看他",
    "不看她",
)
_CONFIRM_BUTTON_LABELS = frozenset({"ok", "确定", "发送"})


def _find_window_by_titles(
    pid: int, titles: tuple[str, ...]
) -> dict[str, Any] | None:
    if find_wechat_window_by_title is _default_find_wechat_window_by_title:
        windows = list_wechat_windows(pid)
        for title in titles:
            for win in windows:
                if win["title"] == title:
                    return win
        return None
    for title in titles:
        win = find_wechat_window_by_title(pid, title)
        if win is not None:
            return win
    return None


def _close_window_if_open(pid: int, title_or_titles: str | tuple[str, ...]) -> None:
    """Focus and close a specific titled WeChat auxiliary window if open."""
    titles = (
        (title_or_titles,) if isinstance(title_or_titles, str) else title_or_titles
    )
    win = _find_window_by_titles(pid, titles)
    if win is None:
        return

    with target_window_context(pid, int(win["window_id"])):
        bounds: Rect = win["bounds"]
        click_screen_point(bounds.center[0], bounds.y + 14.0)
        time.sleep(0.08)
        send_key_with_modifiers(KEY_W, Quartz.kCGEventFlagMaskCommand)
        time.sleep(0.25)

    win = _find_window_by_titles(pid, titles)
    if win is not None:
        with target_window_context(pid, int(win["window_id"])):
            press_escape()
        time.sleep(0.2)

    win = _find_window_by_titles(pid, titles)
    if win is not None:
        b2: Rect = win["bounds"]
        with target_window_context(pid, int(win["window_id"])):
            click_screen_point(b2.x + 14.0, b2.y + 14.0)
        time.sleep(0.25)


def _cleanup_friend_dialogs(pid: int) -> None:
    """Ensure no stale Send Friend Request or Add Contacts dialog remains open."""
    _close_window_if_open(pid, _FRIEND_REQUEST_TITLES)
    _close_window_if_open(pid, _ADD_CONTACTS_TITLES)


def _wait_for_titled_window(
    pid: int,
    title_or_titles: str | tuple[str, ...],
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    titles = (
        (title_or_titles,) if isinstance(title_or_titles, str) else title_or_titles
    )
    return poll_until(
        lambda: _find_window_by_titles(pid, titles),
        timeout=timeout,
        interval=0.2,
    )


def _matches_search_id_entry(text: str) -> bool:
    norm = text.strip().lower()
    if not norm:
        return False
    return any(
        norm == prefix
        or norm.startswith((f"{prefix}:", f"{prefix}：", f"{prefix} ", f"{prefix}/"))
        for prefix in _SEARCH_ID_PREFIXES
    )


def _click_search_weixin_id_card() -> bool:
    """
    Click the 'Search Weixin ID:<id>' card in WeChat 4.x's global search popup,
    scrolling downwards if prefix-matching contacts push it below the fold.
    """
    last_sig: tuple[tuple[str, float], ...] | None = None
    stable = 0

    try:
        search_list = get_search_list()
    except RuntimeError as exc:
        dismiss_search_popup_if_open()
        if find_wechat_operation_error(exc) is not None:
            raise
        logger.warning("Search results popup did not appear while looking for 'Search Weixin ID'")
        return False

    max_attempts = 22
    for attempt in range(max_attempts):
        entries = _collect_search_entries(search_list)

        for entry in entries:
            if _matches_search_id_entry(entry.text):
                logger.info("Clicking %r entry in search results", entry.text)
                click_element_center(entry.element)
                time.sleep(0.45)
                return True

        if not entries or attempt == max_attempts - 1:
            break

        sig = tuple((e.text, round(e.y, 0)) for e in entries[-4:])
        if sig == last_sig:
            stable += 1
            if stable >= 2:
                break
        else:
            last_sig = sig
            stable = 0

        scroll_popup_down(search_list)

    dismiss_search_popup_if_open()
    logger.warning("Did not find 'Search Weixin ID' entry in search results")
    return False


def _find_label_box(
    boxes: list[OCRTextBox],
    candidates: tuple[str, ...],
    min_y: float = 0.0,
    max_y: float | None = None,
    allow_prefix: bool = False,
) -> OCRTextBox | None:
    lowered = tuple(c.lower() for c in candidates)
    in_band = [
        b
        for b in boxes
        if b.rect.y >= min_y and (max_y is None or b.rect.y <= max_y)
    ]
    for box in in_band:
        norm = box.text.strip().lower()
        if norm in lowered:
            return box
    if allow_prefix:
        for box in in_band:
            norm = box.text.strip().lower()
            if any(norm.startswith(c) for c in lowered):
                return box
    return None


class _AddContactStepError(RuntimeError):
    def __init__(self, message: str, error_code: str = "ui_step_failed") -> None:
        super().__init__(message)
        self.error_code = error_code


def _click_add_to_contacts_button(pid: int, timeout: float = 5.0) -> None:
    """
    Wait for network lookup inside the 'Add Contacts' window and click
    the 'Add to Contacts' button once rendered, failing fast if WeChat
    reports that the user does not exist or is already a contact.
    """
    start = time.time()
    end = start + timeout
    while time.time() < end:
        win = _find_window_by_titles(pid, _ADD_CONTACTS_TITLES)
        if win is None:
            time.sleep(0.2)
            continue

        snap = capture_window(win)
        boxes = ocr_region(snap)

        add_btn = _find_label_box(
            boxes, _ADD_TO_CONTACTS_LABELS, min_y=100.0, allow_prefix=True
        )
        if add_btn is not None:
            logger.info("Clicking 'Add to Contacts' button at %s", add_btn.rect)
            with target_window_context(pid, int(win["window_id"])):
                click_screen_point(*snap.rect_to_screen_center(add_btn.rect))
            time.sleep(0.45)
            return

        not_found_text = find_box_matching_phrases(boxes, _NOT_FOUND_PHRASES)
        if not_found_text is not None:
            _close_window_if_open(pid, _ADD_CONTACTS_TITLES)
            raise _AddContactStepError(
                f"WeChat could not find user ID ({not_found_text})",
                error_code="user_not_found",
            )

        if time.time() - start >= 1.2:
            msg_btn = _find_label_box(
                boxes, _ALREADY_CONTACT_MSG_LABELS, min_y=180.0
            )
            if msg_btn is not None:
                _close_window_if_open(pid, _ADD_CONTACTS_TITLES)
                raise _AddContactStepError(
                    "Contact is already in WeChat contacts ('Messages' shown instead of 'Add to Contacts')",
                    error_code="already_contact",
                )

        time.sleep(0.35)

    _close_window_if_open(pid, _ADD_CONTACTS_TITLES)
    raise _AddContactStepError(
        "Could not find 'Add to Contacts' button in Add Contacts window",
        error_code="ui_step_failed",
    )


def inspect_row_control_state(
    image_1x: Image.Image, label_rect: Rect
) -> tuple[tuple[float, float], bool]:
    """
    Locate the interactive control (left checkbox/radio OR right toggle switch/checkmark)
    on the same horizontal row as `label_rect`, and determine whether it is currently
    checked/active via WeChat green fill dominance (`G - R >= 35` and `G - B >= 20`).

    Returns `(window_local_click_point, is_checked)`.
    """
    w, h = image_1x.size
    cy = label_rect.center[1]
    y0 = max(0, int(round(cy)) - 11)
    y1 = min(h, int(round(cy)) + 12)
    if w <= 0 or y1 <= y0:
        return (label_rect.center, False)

    # Estimate the row's own container/card background immediately above and below
    # label_rect so inset rounded cards (e.g. #2C2C2E on #191919 or #FFFFFF on #EDEDED)
    # are not mistaken for foreground controls.
    sample_ys = [
        y
        for y in (
            int(label_rect.y) - 4,
            int(label_rect.y) - 2,
            int(label_rect.bottom) + 2,
            int(label_rect.bottom) + 4,
        )
        if 0 <= y < h
    ]
    probe_ys = list(
        dict.fromkeys(
            py
            for py in (
                int(round(cy)) - 2,
                int(round(cy)),
                int(round(cy)) + 2,
                *sample_ys,
            )
            if 0 <= py < h
        )
    )

    band_y0 = max(0, min([y0, *sample_ys, *probe_ys]))
    band_y1 = min(
        h,
        max(
            [
                y1,
                *(y + 1 for y in sample_ys),
                *(py + 1 for py in probe_ys),
            ]
        ),
    )
    band = image_1x.crop((0, band_y0, w, band_y1))
    if band.mode != "RGB":
        band = band.convert("RGB")
    raw = band.tobytes()
    stride = w * 3

    bg_rs: list[int] = []
    bg_gs: list[int] = []
    bg_bs: list[int] = []
    sx0 = max(0, min(w - 1, int(label_rect.x) + 2))
    sx1 = max(sx0 + 1, min(w, int(label_rect.right) - 2))
    for y in sample_ys:
        roff = (y - band_y0) * stride
        for x in range(sx0, sx1, max(1, (sx1 - sx0) // 12)):
            off = roff + x * 3
            bg_rs.append(raw[off])
            bg_gs.append(raw[off + 1])
            bg_bs.append(raw[off + 2])

    if not bg_rs:
        for y in range(y0, y1, 2):
            roff = (y - band_y0) * stride
            for x in range(min(4, w - 1), min(12, w), 2):
                off = roff + x * 3
                bg_rs.append(raw[off])
                bg_gs.append(raw[off + 1])
                bg_bs.append(raw[off + 2])

    if bg_rs:
        bg_rs.sort()
        bg_gs.sort()
        bg_bs.sort()
        mid = len(bg_rs) // 2
        bg_r, bg_g, bg_b = bg_rs[mid], bg_gs[mid], bg_bs[mid]
    else:
        bg_r, bg_g, bg_b = (38, 38, 40)

    # Bound left/right scan zones inside the horizontal extent of this row's card container
    # by scanning inward from the window edges so tall switches/checkboxes are never clipped.
    def _is_card_bg(px: int, py: int) -> bool:
        off = (py - band_y0) * stride + px * 3
        return (
            max(
                abs(raw[off] - bg_r),
                abs(raw[off + 1] - bg_g),
                abs(raw[off + 2] - bg_b),
            )
            < 12
        )

    left_edges: list[int] = []
    right_edges: list[int] = []
    for py in probe_ys:
        for lx in range(4, max(5, sx0)):
            if all(_is_card_bg(min(w - 1, lx + d), py) for d in range(3)):
                left_edges.append(lx)
                break
        for rx in range(w - 4, min(w - 5, sx1), -1):
            if all(_is_card_bg(max(0, rx - 1 - d), py) for d in range(3)):
                right_edges.append(rx)
                break

    card_x0 = min(left_edges) if left_edges else 4
    card_x1 = max(right_edges) if right_edges else (w - 4)

    def _scan_zone(zx0: int, zx1: int) -> tuple[int, int, float, float, float]:
        zx0 = max(0, min(w, zx0))
        zx1 = max(zx0, min(w, zx1))
        if zx1 - zx0 < 6:
            mid_x = float((zx0 + zx1) / 2.0)
            return (0, 0, 0.0, mid_x, mid_x)
        fg_hits = 0
        green_hits = 0
        total = 0
        sum_x = 0.0
        green_sum_x = 0.0
        for y in range(y0, y1):
            roff = (y - band_y0) * stride
            for x in range(zx0, zx1):
                off = roff + x * 3
                r, g, b = raw[off], raw[off + 1], raw[off + 2]
                total += 1
                if is_wechat_green_rgb(r, g, b):
                    green_hits += 1
                    green_sum_x += x
                if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 12:
                    fg_hits += 1
                    sum_x += x
        density = (fg_hits / total) if total > 0 else 0.0
        mid_x = float((zx0 + zx1) / 2.0)
        cx_mean = (sum_x / fg_hits) if fg_hits > 0 else mid_x
        green_cx = (green_sum_x / green_hits) if green_hits > 0 else cx_mean
        return (fg_hits, green_hits, density, cx_mean, green_cx)

    left_fg, left_green, left_den, left_cx, left_gcx = _scan_zone(
        max(12, card_x0 + 4), max(12, int(label_rect.x) - 4)
    )
    right_fg, right_green, right_den, right_cx, right_gcx = _scan_zone(
        max(int(label_rect.right) + 6, card_x1 - 76), max(int(label_rect.right) + 6, card_x1 - 4)
    )

    is_checked = (left_green + right_green) >= 8
    if right_green >= 8 and right_green > left_green:
        return ((right_gcx, cy), is_checked)
    if left_green >= 8 and left_green >= right_green:
        return ((left_gcx, cy), is_checked)
    if right_den >= 0.06 and right_fg > left_fg * 1.3:
        return ((right_cx, cy), is_checked)
    if left_den >= 0.04 and left_fg >= 6:
        return ((left_cx, cy), is_checked)
    return (label_rect.center, is_checked)


def _refresh_friend_request_snapshot(
    pid: int, fallback_win: dict[str, Any]
) -> tuple[WindowSnapshot, list[OCRTextBox]]:
    win = _find_window_by_titles(pid, _FRIEND_REQUEST_TITLES) or fallback_win
    snap = capture_window(win)
    return snap, ocr_region(snap)


def _set_checkbox_by_title(
    pid: int,
    snap: WindowSnapshot,
    boxes: list[OCRTextBox],
    fallback_win: dict[str, Any],
    title_candidates: tuple[str, ...],
    desired: bool,
) -> tuple[WindowSnapshot, list[OCRTextBox]]:
    label_box = _find_label_box(
        boxes, title_candidates, min_y=80.0, allow_prefix=True
    )
    if label_box is None:
        logger.warning("Could not find checkbox label matching %r", title_candidates)
        return snap, boxes

    click_pt, current_checked = inspect_row_control_state(snap.image_1x, label_box.rect)
    if current_checked == desired:
        logger.info(
            "Option %r already in desired state (%s)",
            label_box.text,
            desired,
        )
        return snap, boxes

    logger.info(
        "Toggling option %r from %s -> %s at %s",
        label_box.text,
        current_checked,
        desired,
        click_pt,
    )
    click_screen_point(*snap.to_screen_point(*click_pt))
    time.sleep(0.22)
    return _refresh_friend_request_snapshot(pid, fallback_win)


def _click_privacy_option(
    pid: int,
    snap: WindowSnapshot,
    boxes: list[OCRTextBox],
    fallback_win: dict[str, Any],
    label_candidates: tuple[str, ...],
) -> tuple[WindowSnapshot, list[OCRTextBox]]:
    label_box = _find_label_box(
        boxes, label_candidates, min_y=80.0, allow_prefix=True
    )
    if label_box is None:
        logger.warning("Could not find privacy option matching %r", label_candidates)
        return snap, boxes

    click_pt, is_selected = inspect_row_control_state(snap.image_1x, label_box.rect)
    if is_selected:
        logger.info("Privacy option %r already selected", label_box.text)
        return snap, boxes

    logger.info("Selecting privacy option %r at %s", label_box.text, click_pt)
    click_screen_point(*snap.to_screen_point(*click_pt))
    time.sleep(0.25)
    return _refresh_friend_request_snapshot(pid, fallback_win)


def compute_friend_request_field_points(
    bounds: Rect, boxes: list[OCRTextBox]
) -> tuple[tuple[float, float], tuple[float, float] | None]:
    """
    Compute window-local click targets `(msg_point, remark_point)` for the friending
    message input and Alias/Remark input inside the 'Send Friend Request' window.
    """
    win_w = bounds.width
    win_h = bounds.height

    alias_label = _find_label_box(
        boxes, _ALIAS_HEADER_LABELS, min_y=36.0
    )
    lower_sec_min_y = (
        (alias_label.rect.bottom + 36.0) if alias_label is not None else 90.0
    )
    lower_sec_prefixes = (
        "tags",
        "add tags",
        "tag",
        "标签",
        "添加标签",
        "privacy",
        "set privacy",
        "朋友权限",
        "设置朋友权限",
        "chats, moments",
        "chats only",
        "聊天、朋友圈",
        "仅聊天",
    )
    lower_sec_candidates = [
        b
        for b in boxes
        if b.rect.y >= lower_sec_min_y
        and any(
            b.text.strip().lower() == p
            or b.text.strip().lower().startswith((f"{p} ", f"{p}:", f"{p}：", f"{p}(", f"{p}（"))
            for p in lower_sec_prefixes
        )
    ]
    tags_or_privacy = (
        min(lower_sec_candidates, key=lambda b: b.rect.y)
        if lower_sec_candidates
        else None
    )

    msg_section_bottom = (
        alias_label.rect.y
        if alias_label is not None
        else (
            tags_or_privacy.rect.y
            if tags_or_privacy is not None
            else win_h * 0.42
        )
    )

    msg_header = _find_label_box(
        boxes,
        _MSG_HEADER_LABELS,
        min_y=34.0,
        max_y=msg_section_bottom - 18.0,
    )
    prefilled_greeting = next(
        (
            b
            for b in boxes
            if 38.0 <= b.rect.y < msg_section_bottom - 6.0
            and (msg_header is None or b.rect.y > msg_header.rect.bottom + 2.0)
            and b.text.strip().lower() not in _MSG_HEADER_LABELS
        ),
        None,
    )
    if prefilled_greeting is not None:
        msg_pt = prefilled_greeting.rect.center
    elif msg_header is not None:
        msg_pt = (
            win_w * 0.42,
            min(msg_section_bottom - 14.0, msg_header.rect.bottom + 22.0),
        )
    else:
        msg_pt = (win_w * 0.42, min(msg_section_bottom - 16.0, 82.0))

    remark_pt: tuple[float, float] | None = None
    if alias_label is not None:
        remark_bottom = (
            tags_or_privacy.rect.y
            if tags_or_privacy is not None
            else min(win_h - 60.0, alias_label.rect.bottom + 56.0)
        )
        alias_text_max_y = min(remark_bottom - 6.0, alias_label.rect.bottom + 42.0)
        prefilled_alias = next(
            (
                b
                for b in boxes
                if alias_label.rect.bottom + 2.0 <= b.rect.y < alias_text_max_y
            ),
            None,
        )
        if prefilled_alias is not None:
            remark_pt = prefilled_alias.rect.center
        else:
            remark_pt = (
                win_w * 0.42,
                min(remark_bottom - 14.0, alias_label.rect.bottom + 22.0),
            )

    return msg_pt, remark_pt


def _normalize_privacy_mode(privacy: str | None) -> str | None:
    raw = (privacy if privacy is not None else "all").strip().lower()
    if raw in ("all", ""):
        return "all"
    if raw in ("chats_only", "chats-only", "chats only"):
        return "chats_only"
    return None


def _configure_friend_request_window(
    pid: int,
    request_window: dict[str, Any],
    snap: WindowSnapshot,
    friending_msg: str | None,
    remark: str | None,
    privacy_mode: str,
    hide_my_posts: bool,
    hide_their_posts: bool,
) -> tuple[str, WindowSnapshot, list[OCRTextBox]]:
    """
    Configure the 'Send Friend Request' window via Vision OCR + clipboard paste,
    re-capturing and re-OCRing only when an interactive control click alters state.

    Returns `(applied_privacy_mode, latest_snapshot, latest_boxes)`.
    """
    boxes = ocr_region(snap)
    msg_pt, remark_pt = compute_friend_request_field_points(snap.bounds, boxes)

    with target_window_context(pid, int(request_window["window_id"])):
        if friending_msg is not None:
            click_screen_point(*snap.to_screen_point(*msg_pt))
            time.sleep(0.15)
            paste_text(friending_msg, select_all=True)
            time.sleep(0.2)
            logger.info("Updated friending message text")

        if remark is not None:
            if remark_pt is None:
                logger.warning(
                    "Could not locate Alias/Remark section in Send Friend Request window"
                )
            else:
                click_screen_point(*snap.to_screen_point(*remark_pt))
                time.sleep(0.15)
                paste_text(remark, select_all=True)
                time.sleep(0.2)
                logger.info("Updated remark/alias text")

        if privacy_mode == "chats_only":
            snap, boxes = _click_privacy_option(
                pid, snap, boxes, request_window, _PRIVACY_CHATS_ONLY_LABELS
            )
            logger.info("Privacy set to Chats Only")
        else:
            snap, boxes = _click_privacy_option(
                pid, snap, boxes, request_window, _PRIVACY_ALL_LABELS
            )
            logger.info("Privacy set to Chats, Moments, WeRun, etc.")

            snap, boxes = _set_checkbox_by_title(
                pid, snap, boxes, request_window, _HIDE_MY_POSTS_LABELS, hide_my_posts
            )
            snap, boxes = _set_checkbox_by_title(
                pid,
                snap,
                boxes,
                request_window,
                _HIDE_THEIR_POSTS_LABELS,
                hide_their_posts,
            )

    return privacy_mode, snap, boxes


def add_contact_by_wechat_id(
    wechat_id: str,
    friending_msg: str | None = None,
    remark: str | None = None,
    privacy: str | None = "all",
    hide_my_posts: bool = False,
    hide_their_posts: bool = False,
) -> dict[str, Any]:
    """
    Add a contact by WeChat ID using WeChat's global search and the
    'Add Contacts' / 'Send Friend Request' windows via Vision OCR.
    """
    clean_id = wechat_id.strip() if isinstance(wechat_id, str) else ""
    if not clean_id:
        return {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "wechat_id must be a non-empty string",
            "wechat_id": wechat_id,
            "stage": "validate_input",
        }

    normalized_privacy = (
        _normalize_privacy_mode(privacy)
        if privacy is None or isinstance(privacy, str)
        else None
    )
    if normalized_privacy is None:
        return {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "privacy must be 'all' or 'chats_only'",
            "wechat_id": clean_id,
            "stage": "validate_input",
        }

    logger.info("Starting add_contact_by_wechat_id for ID=%s", clean_id)
    pid: int | None = None
    try:
        pid = activate_wechat()
        _cleanup_friend_dialogs(pid)

        logger.info("Typing WeChat ID into global search")
        with require_foreground_session(
            pid,
            reason="add_contact_global_search",
            extra={"wechat_id": clean_id},
        ):
            focus_and_type_search(clean_id)

            if not _click_search_weixin_id_card():
                error_msg = (
                    "Could not find a 'Search Weixin ID' entry in WeChat's global search results "
                    "(verify the ID is a valid 6-20 character WeChat ID or phone number)."
                )
                logger.warning(
                    "add_contact_by_wechat_id(%s) failed at Search Weixin ID step",
                    clean_id,
                )
                return {
                    "ok": False,
                    "error_code": "search_entry_not_found",
                    "error": error_msg,
                    "wechat_id": clean_id,
                    "stage": "search_wechat_id",
                }

            add_window = _wait_for_titled_window(pid, _ADD_CONTACTS_TITLES, timeout=5.0)
        if add_window is None:
            error_msg = (
                "The 'Add Contacts' window did not appear after selecting "
                "Search Weixin ID."
            )
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": error_msg,
                "wechat_id": clean_id,
                "stage": "add_contacts_window",
            }

        try:
            _click_add_to_contacts_button(pid, timeout=5.0)
        except _AddContactStepError as exc:
            _cleanup_friend_dialogs(pid)
            return {
                "ok": False,
                "error_code": exc.error_code,
                "error": str(exc),
                "wechat_id": clean_id,
                "stage": "click_add_to_contacts_button",
            }
        except RuntimeError as exc:
            _cleanup_friend_dialogs(pid)
            op_err = find_wechat_operation_error(exc)
            if op_err is not None:
                return {
                    "ok": False,
                    "error_code": op_err.error_code,
                    "error": op_err.message,
                    "wechat_id": clean_id,
                    "stage": "click_add_to_contacts_button",
                    **op_err.to_error_fields(),
                }
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": str(exc),
                "wechat_id": clean_id,
                "stage": "click_add_to_contacts_button",
            }

        request_window = _wait_for_titled_window(
            pid, _FRIEND_REQUEST_TITLES, timeout=5.0
        )
        if request_window is None:
            # Check whether the target account auto-accepted without verification
            add_win_after = _find_window_by_titles(pid, _ADD_CONTACTS_TITLES)
            if add_win_after is not None:
                after_boxes = ocr_region(capture_window(add_win_after))
                if _find_label_box(
                    after_boxes, _ALREADY_CONTACT_MSG_LABELS, min_y=180.0
                ) is not None:
                    _close_window_if_open(pid, _ADD_CONTACTS_TITLES)
                    result: dict[str, Any] = {
                        "ok": True,
                        "status": "added",
                        "wechat_id": clean_id,
                        "friending_msg": friending_msg,
                        "remark": remark,
                        "privacy": normalized_privacy,
                    }
                    if normalized_privacy == "all":
                        result["hide_my_posts"] = hide_my_posts
                        result["hide_their_posts"] = hide_their_posts
                    return result
                _close_window_if_open(pid, _ADD_CONTACTS_TITLES)

            error_msg = (
                "The 'Send Friend Request' window did not appear after "
                "clicking 'Add to Contacts'."
            )
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": error_msg,
                "wechat_id": clean_id,
                "stage": "send_friend_request_window",
            }

        req_snap = capture_window(request_window)
        applied_privacy, final_snap, final_boxes = _configure_friend_request_window(
            pid,
            request_window,
            req_snap,
            friending_msg=friending_msg,
            remark=remark,
            privacy_mode=normalized_privacy,
            hide_my_posts=hide_my_posts,
            hide_their_posts=hide_their_posts,
        )

        ok_box = find_bottom_action_box(
            final_boxes, _CONFIRM_BUTTON_LABELS, final_snap.bounds.height * 0.55
        )
        if ok_box is None:
            _cleanup_friend_dialogs(pid)
            error_msg = "Could not find 'OK' button in Send Friend Request window."
            logger.warning(error_msg)
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": error_msg,
                "wechat_id": clean_id,
                "stage": "confirm_request",
            }

        logger.info("Clicking 'OK' to send friend request at %s", ok_box.rect)
        with target_window_context(pid, int(request_window["window_id"])):
            click_screen_point(*final_snap.rect_to_screen_center(ok_box.rect))

        dismissed = poll_until(
            lambda: True
            if _find_window_by_titles(pid, _FRIEND_REQUEST_TITLES) is None
            else None,
            timeout=3.0,
            interval=0.15,
        )
        if not dismissed:
            _cleanup_friend_dialogs(pid)
            return {
                "ok": False,
                "error_code": "ui_step_failed",
                "error": "'Send Friend Request' window remained open after clicking 'OK'.",
                "wechat_id": clean_id,
                "stage": "confirm_request",
            }

        _close_window_if_open(pid, _ADD_CONTACTS_TITLES)

        result = {
            "ok": True,
            "status": "request_sent",
            "wechat_id": clean_id,
            "friending_msg": friending_msg,
            "remark": remark,
            "privacy": applied_privacy,
        }
        if applied_privacy == "all":
            result["hide_my_posts"] = hide_my_posts
            result["hide_their_posts"] = hide_their_posts

        logger.info("Friend request flow completed for ID=%s", clean_id)
        return result
    except Exception as exc:  # noqa: BLE001
        if pid is not None:
            try:
                _cleanup_friend_dialogs(pid)
            except Exception:  # noqa: BLE001
                pass
        op_err = find_structured_runtime_error(exc)
        if op_err is not None:
            return {
                "ok": False,
                "error_code": op_err.error_code,
                "error": op_err.message,
                "wechat_id": clean_id or wechat_id,
                **op_err.to_error_fields(),
            }
        logger.exception(
            "Error while adding contact by WeChat ID %s: %s", wechat_id, exc
        )
        detail = str(exc).strip()
        return {
            "ok": False,
            "error_code": "unexpected_error",
            "error": detail if detail else type(exc).__name__,
            "wechat_id": clean_id or wechat_id,
        }
