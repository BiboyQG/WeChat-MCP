from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
import time
from typing import Any

from PIL import Image

from . import wechat_accessibility as _wx_ax
from .fetch_messages_by_chat_utils import (
    LocatedChatMessage,
    SenderLabel,
    _compute_upward_step_units,
    _extract_trailing_unclosed_url,
    _message_area_signature,
    _scroll_down_until_bottom,
    _signatures_match,
    _try_unwrap_url_line,
    detect_message_bubbles,
    fuse_bubbles_and_ocr_located,
    scroll_to_bottom,
)
from .logging_config import logger
from .wechat_accessibility import (
    KEY_DELETE,
    activate_wechat,
    click_screen_point,
    compute_scroll_lines,
    get_or_capture_main_window,
    paste_text,
    post_scroll,
    press_escape,
    press_return,
    right_click_screen_point,
    send_key_with_modifiers,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    URL_CANDIDATE_RE,
    WindowSnapshot,
    capture_window,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_main_wechat_window,
    list_wechat_overlay_windows,
    ocr_region,
)

_WS_RE = re.compile(r"\s+")
_NESTED_QUOTE_FOOTER_RE = re.compile(r"^[^:：\s][^:：]{0,24}[:：]\s*\S")

_MENU_ICON_PREFIX_RE = re.compile(r"^(?:[^\w\s]{1,3}|[A-Za-z0-9]{1,2})\s+")
_QUOTE_MENU_LABELS = frozenset({"quote", "引用"})
_SIBLING_MENU_LABELS = frozenset(
    {
        "copy",
        "enlarge",
        "forward",
        "favorites",
        "add to favorites",
        "delete",
        "multi-select",
        "reminder",
        "select",
        "translate",
        "search",
        "open",
        "save as",
        "复制",
        "放大",
        "转发",
        "收藏",
        "删除",
        "多选",
        "提醒",
        "翻译",
        "搜一搜",
        "打开",
        "另存为",
    }
)
_UNAVAILABLE_QUOTE_PHRASES = (
    "quoted content does not exist",
    "quoted content was recalled",
    "引用内容不存在",
    "引用内容已撤回",
    "引用内容已回收",
)


@dataclass(frozen=True)
class QuoteReplyError(RuntimeError):
    """Structured error raised when locating or attaching a quote target fails."""

    error_code: str
    message: str

    def __str__(self) -> str:
        return self.message


def compute_composer_input_point(composer_area: Rect) -> tuple[float, float]:
    """
    Compute a safe local click coordinate inside the composer text entry box.

    In WeChat 4.x, action icons sit along a strip while the text editor occupies
    the main upper-middle region right below the message divider.
    """
    local_x = composer_area.x + min(120.0, max(24.0, composer_area.width * 0.25))
    usable_text_height = max(20.0, composer_area.height - 48.0)
    local_y = composer_area.y + min(32.0, max(16.0, usable_text_height * 0.35))
    return (local_x, local_y)


_SEND_BUTTON_TEXT_RE = re.compile(
    r"^(?:send|发送)(?:\s*[（(][sS][)）])?$", re.IGNORECASE
)


def _is_composer_toolbar_box(box: OCRTextBox, composer_area: Rect) -> bool:
    cleaned = box.text.strip()
    if _SEND_BUTTON_TEXT_RE.match(cleaned):
        return True
    return box.rect.center[1] > composer_area.bottom - 38.0


def compute_composer_input_point_avoiding_quote(
    composer_area: Rect, composer_boxes: list[OCRTextBox]
) -> tuple[float, float]:
    """
    Compute a composer text-entry click coordinate that avoids any attached
    quote preview chip (and its trailing `×` close button) as well as the
    bottom `44..48pt` action/Send toolbar strip.
    """
    base_x, base_y = compute_composer_input_point(composer_area)
    quote_boxes = [
        b
        for b in composer_boxes
        if composer_area.y + 4.0 <= b.rect.center[1] <= composer_area.bottom - 38.0
        and not _is_composer_toolbar_box(b, composer_area)
    ]
    if not quote_boxes:
        return (base_x, base_y)

    q_top = min(b.rect.y for b in quote_boxes)
    q_bot = max(b.rect.bottom for b in quote_boxes)
    q_cy = (q_top + q_bot) * 0.5
    usable_h = max(24.0, composer_area.height - 46.0)
    max_safe_y = max(composer_area.y + 14.0, composer_area.bottom - 48.0)
    above_room = q_top - (composer_area.y + 8.0)
    below_room = max_safe_y - q_bot
    if above_room >= 8.0 and (
        below_room < 8.0 or q_cy >= composer_area.y + usable_h * 0.45
    ):
        safe_y = max(composer_area.y + 8.0, min(base_y, q_top - 6.0))
    elif below_room >= 4.0:
        safe_y = min(max_safe_y, max(base_y, q_bot + 4.0))
    else:
        safe_y = max(composer_area.y + 8.0, q_top - 4.0)
    return (base_x, safe_y)


def find_input_field() -> tuple[float, float]:
    """
    Locate the global screen coordinates of the chat composer input field
    across arbitrary window sizes and display positions.
    """
    _, snapshot, layout = get_or_capture_main_window(
        activate_fn=activate_wechat,
        find_window_fn=find_main_wechat_window,
        capture_fn=capture_window,
        layout_fn=detect_main_window_layout,
    )
    if layout.composer_area is None:
        raise RuntimeError(
            "Could not detect an open WeChat chat composer area on screen"
        )

    local_x, local_y = compute_composer_input_point(layout.composer_area)
    return snapshot.to_screen_point(local_x, local_y)


def send_messages(messages: list[str]) -> list[str]:
    """
    Send one or more sequential chat bubbles in the currently open chat,
    focusing the composer input region once and pasting each non-empty string.
    """
    cleaned = [m for m in messages if isinstance(m, str) and m.strip()]
    if not cleaned:
        return []

    screen_x, screen_y = find_input_field()
    click_screen_point(screen_x, screen_y)
    time.sleep(0.1)

    for idx, text in enumerate(cleaned):
        logger.info(
            "Sending message %d/%d (%d chars)", idx + 1, len(cleaned), len(text)
        )
        paste_text(text, select_all=False)
        time.sleep(0.08)
        press_return()
        if idx + 1 < len(cleaned):
            time.sleep(0.22)

    logger.info("Sent %d message(s)", len(cleaned))
    return cleaned


def send_message(text: str) -> None:
    """
    Send a message in the currently open chat by clicking the dynamically
    detected composer text region, pasting via NSPasteboard, and pressing Return.
    """
    send_messages([text])


def normalize_quote_query(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def is_short_quote_query(norm_query: str) -> bool:
    """
    Short queries (`<= 4` ASCII chars such as 'ok' or `<= 2` CJK chars such as '好的')
    require exact bubble-text matching so they never falsely hit longer sentences.
    """
    if not norm_query:
        return True
    if norm_query.isascii():
        return len(norm_query) <= 4
    return len(norm_query) <= 2


def score_quote_candidate(
    msg: LocatedChatMessage,
    query: str,
    quote_sender: SenderLabel | None = None,
) -> int:
    """
    Score `msg` against `query`:
    - `3`: exact match (or primary-body substring/fuzzy match for non-short queries)
    - `1`: substring match occurring only inside a nested quoted-reply footer line
    - `0`: non-match
    """
    if quote_sender is not None and msg.sender != quote_sender:
        return 0
    nq = normalize_quote_query(query).casefold()
    if not nq:
        return 0

    norm_full = normalize_quote_query(msg.text).casefold()
    if not norm_full:
        return 0

    lines = [ln.strip() for ln in msg.text.splitlines() if ln.strip()]
    last_line = lines[-1] if lines else ""
    if (
        len(lines) >= 2
        and _NESTED_QUOTE_FOOTER_RE.match(last_line)
        and "://" not in last_line
        and not URL_CANDIDATE_RE.search(last_line)
    ):
        primary_body = normalize_quote_query("\n".join(lines[:-1])).casefold()
    else:
        primary_body = norm_full

    if norm_full == nq or primary_body == nq:
        return 3

    if is_short_quote_query(nq):
        return 0

    if nq in primary_body:
        return 3

    if len(nq) >= 8 and primary_body:
        min_l = min(len(nq), len(primary_body))
        max_l = max(len(nq), len(primary_body))
        if (min_l / max_l) >= 0.80 and SequenceMatcher(
            None, nq, primary_body
        ).ratio() >= 0.88:
            return 3

    if nq in norm_full:
        return 1
    return 0


def compute_bubble_nudge_px(
    bubble_rect: Rect,
    message_area: Rect,
    at_top: bool = False,
    at_bottom: bool = False,
) -> float:
    """
    Return a vertical scroll adjustment in pixels (`> 0` = scroll upward, `< 0` = scroll
    downward, `0.0` = already safely clickable) when `bubble_rect` is clipped near
    `message_area` edges. Cross-viewport tall bubbles return `0.0` to avoid oscillation.
    """
    margin = min(14.0, max(6.0, message_area.height * 0.06))
    if bubble_rect.height >= max(36.0, message_area.height - 2.0 * margin - 8.0):
        return 0.0
    if bubble_rect.y < message_area.y + margin and not at_top:
        return min(
            message_area.height * 0.35,
            (message_area.y + margin + 22.0) - bubble_rect.y,
        )
    if bubble_rect.bottom > message_area.bottom - margin and not at_bottom:
        return -min(
            message_area.height * 0.35,
            bubble_rect.bottom - (message_area.bottom - margin - 22.0),
        )
    return 0.0


def _identify_url_tainted_line_ids(
    msg: LocatedChatMessage, message_area: Rect
) -> set[int]:
    """
    Return `id(box)` for every visual line inside `msg.line_boxes` that either
    starts/contains a URL or is a soft-wrapped continuation of a multi-line URL.
    """
    tainted: set[int] = set()
    non_empty = [(ln, ln.text.strip()) for ln in msg.line_boxes if ln.text.strip()]
    if not non_empty:
        return tainted

    prev_box, prev_chunk = non_empty[0]
    if URL_CANDIDATE_RE.search(prev_chunk):
        tainted.add(id(prev_box))
    active_url_tail = _extract_trailing_unclosed_url(prev_chunk)

    for cur_box, cur_text in non_empty[1:]:
        if active_url_tail is not None:
            unwrapped = _try_unwrap_url_line(
                active_url_tail,
                prev_chunk,
                prev_box,
                cur_box,
                cur_text,
                msg.bubble_rect,
                message_area,
            )
            if unwrapped is not None:
                tainted.add(id(cur_box))
                joined_cur, active_url_tail = unwrapped
                prev_chunk = prev_chunk + joined_cur
                prev_box = cur_box
                continue

        if URL_CANDIDATE_RE.search(cur_text):
            tainted.add(id(cur_box))
        prev_chunk = cur_text
        prev_box = cur_box
        active_url_tail = _extract_trailing_unclosed_url(cur_text)

    return tainted


def compute_safe_bubble_right_click_point(
    msg: LocatedChatMessage, message_area: Rect
) -> tuple[float, float]:
    """
    Select a safe window-local `(x, y)` inside `msg.bubble_rect` for right-clicking:
    clamped within `message_area`, avoiding URL text spans (including soft-wrapped
    URL continuation lines) and avoiding bottom nested-quote preview blocks.
    """
    vx0 = max(message_area.x + 6.0, msg.bubble_rect.x)
    vy0 = max(message_area.y + 6.0, msg.bubble_rect.y)
    vx1 = min(message_area.right - 6.0, msg.bubble_rect.right)
    vy1 = min(message_area.bottom - 6.0, msg.bubble_rect.bottom)
    if vx1 <= vx0 or vy1 <= vy0:
        return msg.bubble_rect.center

    safe_y1 = vy1 - min(20.0, (vy1 - vy0) * 0.25) if (vy1 - vy0) > 56.0 else vy1
    vis = Rect(vx0, vy0, vx1 - vx0, max(8.0, safe_y1 - vy0))

    url_line_ids = _identify_url_tainted_line_ids(msg, message_area)
    visible_lines = [
        ln
        for ln in msg.line_boxes
        if vis.y <= ln.rect.center[1] <= vis.bottom
    ]
    for ln in visible_lines:
        if id(ln) not in url_line_ids:
            lx = max(
                vis.x + 8.0,
                min(vis.right - 8.0, ln.rect.x + min(28.0, ln.rect.width * 0.35)),
            )
            ly = max(vis.y + 4.0, min(vis.bottom - 4.0, ln.rect.center[1]))
            return (lx, ly)

    # All visible lines contain URLs: prefer blank right padding or top-left inner corner.
    for ln in visible_lines:
        if vis.right - ln.rect.right >= 14.0:
            return (
                min(vis.right - 5.0, ln.rect.right + 8.0),
                max(vis.y + 4.0, min(vis.bottom - 4.0, ln.rect.center[1])),
            )

    return (
        min(vis.center[0], vis.x + 7.0),
        min(vis.center[1], vis.y + 7.0),
    )


def _matches_menu_label(text: str, labels: frozenset[str]) -> bool:
    cleaned = text.strip().strip("….").strip()
    if not cleaned:
        return False
    if cleaned.casefold() in labels:
        return True
    stripped_icon = _MENU_ICON_PREFIX_RE.sub("", cleaned).strip("….").strip()
    return bool(stripped_icon) and stripped_icon.casefold() in labels


def find_quote_menu_item(
    boxes: list[OCRTextBox], from_overlay_window: bool
) -> tuple[OCRTextBox | None, bool]:
    """
    Locate the `'Quote'` / `'引用'` item in context-menu OCR boxes (handling 1x
    display leading SVG icon glyphs such as `'G Quote'` or `'→ Forward...'`).

    Returns `(quote_box_or_none, menu_detected)` requiring `from_overlay_window` or
    at least one sibling context-menu action when matching inside a main-window crop
    so chat message text containing the word 'Quote'/'引用' is never clicked.
    """
    has_sibling = any(
        _matches_menu_label(b.text, _SIBLING_MENU_LABELS) for b in boxes
    )
    q_hit = next(
        (b for b in boxes if _matches_menu_label(b.text, _QUOTE_MENU_LABELS)),
        None,
    )
    menu_detected = (from_overlay_window and (has_sibling or q_hit is not None)) or has_sibling
    if not menu_detected:
        return (None, False)
    return (q_hit, True)


def find_unavailable_quote_notice(boxes: list[OCRTextBox]) -> str | None:
    for box in boxes:
        low = box.text.strip().casefold()
        for phrase in _UNAVAILABLE_QUOTE_PHRASES:
            if phrase in low:
                return box.text.strip()
    return None


def _composer_signature(image_1x: Image.Image, composer_area: Rect) -> bytes:
    clamped = composer_area.clamp(float(image_1x.width), float(image_1x.height))
    x0 = max(0, int(clamped.x) + 6)
    y0 = max(0, int(clamped.y) + 4)
    x1 = min(image_1x.width, int(clamped.right) - 6)
    y1 = min(image_1x.height, int(clamped.bottom) - 6)
    if x1 <= x0 or y1 <= y0:
        return b""
    return (
        image_1x.crop((x0, y0, x1, y1))
        .convert("RGB")
        .resize((64, 24), Image.Resampling.BILINEAR)
        .tobytes()
    )


def _capture_quote_menu_target(
    pid: int,
    pre_overlay_ids: set[int],
    click_sx: float,
    click_sy: float,
    timeout: float = 1.1,
) -> tuple[tuple[float, float] | None, bool]:
    """
    Poll for WeChat's right-click context menu (either as a new overlay CGWindow
    or rendered within the main window near `(click_sx, click_sy)`) and return
    `((quote_screen_x, quote_screen_y), menu_detected)`.
    """
    deadline = time.monotonic() + timeout
    max_polls = max(2, int(timeout / 0.10) + 2)
    saw_menu = False

    for _ in range(max_polls):
        overlays = list_wechat_overlay_windows(
            pid,
            min_width=64.0,
            min_height=32.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_overlay_ids,
        )
        near_overlays = []
        for ov in overlays:
            b: Rect = ov["bounds"]
            dx = max(0.0, b.x - click_sx, click_sx - b.right)
            dy = max(0.0, b.y - click_sy, click_sy - b.bottom)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= 120.0 and b.width <= 340.0 and b.height <= 560.0:
                near_overlays.append((dist, ov))
        near_overlays.sort(key=lambda pair: pair[0])

        for _, ov in near_overlays:
            ov_snap = capture_window(ov)
            ov_boxes = ocr_region(ov_snap)
            logger.debug(
                "Overlay wid=%s (%s) OCR boxes: %s",
                ov["window_id"],
                ov["bounds"],
                [b.text for b in ov_boxes],
            )
            q_box, detected = find_quote_menu_item(ov_boxes, from_overlay_window=True)
            if detected:
                saw_menu = True
            if q_box is not None:
                return (ov_snap.rect_to_screen_center(q_box.rect), True)

        main_win = find_main_wechat_window(pid)
        main_snap = capture_window(main_win)
        local_x = click_sx - main_snap.bounds.x
        local_y = click_sy - main_snap.bounds.y
        crop_region = Rect(
            local_x - 160.0, local_y - 220.0, 320.0, 440.0
        ).clamp(main_snap.bounds.width, main_snap.bounds.height)
        if crop_region.width >= 60.0 and crop_region.height >= 40.0:
            crop_boxes = ocr_region(main_snap, crop_region)
            q_box, detected = find_quote_menu_item(
                crop_boxes, from_overlay_window=False
            )
            if detected:
                saw_menu = True
            if q_box is not None:
                return (main_snap.rect_to_screen_center(q_box.rect), True)

        if time.monotonic() >= deadline:
            break
        time.sleep(0.10)

    return (None, saw_menu)


def _clear_dangling_quote_chip(pid: int, pre_composer_sig: bytes) -> None:
    """Best-effort removal of an unsent quote chip if sending aborted after attachment."""
    try:
        main_win = find_main_wechat_window(pid)
        snap = capture_window(main_win)
        layout = detect_main_window_layout(snap.image_1x)
        if layout.composer_area is None:
            return
        cur_sig = _composer_signature(snap.image_1x, layout.composer_area)
        if _signatures_match(cur_sig, pre_composer_sig):
            return
        c_boxes = ocr_region(snap, layout.composer_area)
        lx, ly = compute_composer_input_point_avoiding_quote(
            layout.composer_area, c_boxes
        )
        sx, sy = snap.to_screen_point(lx, ly)
        click_screen_point(sx, sy)
        time.sleep(0.06)
        send_key_with_modifiers(KEY_DELETE, 0)
        time.sleep(0.06)
        send_key_with_modifiers(KEY_DELETE, 0)
        time.sleep(0.08)
    except Exception as exc:
        logger.debug("Cleanup of dangling quote chip skipped: %s", exc)


def send_quoted_messages(
    messages: list[str],
    quote_message: str,
    quote_sender: SenderLabel | None = None,
    quote_occurrence: int = 1,
) -> tuple[list[str], dict[str, str]]:
    """
    Locate the `quote_occurrence`-th newest message matching `quote_message` (and
    optional `quote_sender`), attach it via right-click -> `Quote`/`引用`, send
    `messages[0]` with the quote, and send `messages[1:]` as follow-up bubbles.
    """
    cleaned = [m for m in messages if isinstance(m, str) and m.strip()]
    if not cleaned:
        raise QuoteReplyError(
            "invalid_argument",
            "reply_message must contain at least one non-empty string when quote_message is set",
        )
    norm_q = normalize_quote_query(quote_message)
    if not norm_q:
        raise QuoteReplyError(
            "invalid_argument", "quote_message must be a non-empty string"
        )
    if quote_occurrence < 1:
        raise QuoteReplyError(
            "invalid_argument", "quote_occurrence must be an integer >= 1"
        )

    pid = activate_wechat()
    snapshot, message_area, upward_sign = scroll_to_bottom(pid)
    downward_sign = -upward_sign
    layout = detect_main_window_layout(snapshot.image_1x)
    if layout.composer_area is None:
        raise RuntimeError("Could not detect WeChat chat composer area on screen")

    pre_composer_sig = _composer_signature(snapshot.image_1x, layout.composer_area)
    max_scrolls = max(8, min(20, int(round(3600.0 / max(120.0, message_area.height)))))
    scrolls = 0
    viewport_moved = False
    at_bottom = True
    at_top = False
    menu_may_be_open = False
    quote_attached = False
    sent_first = False

    # Track physical bubbles (sender, norm_txt, y_top, y_bot) across upward scroll frames.
    seen_physical: list[tuple[SenderLabel, str, float, float]] = []
    matched_count = 0
    moved_steps = 0
    first_tier1_msg: LocatedChatMessage | None = None
    first_tier1_step: int | None = None
    target_hit: LocatedChatMessage | None = None

    try:
        while True:
            ocr_boxes = ocr_region(snapshot, message_area)
            bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
            located = fuse_bubbles_and_ocr_located(
                bubbles,
                ocr_boxes,
                message_area,
                drop_top_clipped=False,
                drop_bottom_clipped=viewport_moved,
            )

            can_scroll_more = (not at_top) and (scrolls < max_scrolls)
            skipped_top_clipped = False

            for msg in reversed(located):
                if can_scroll_more and msg.bubble_rect.y <= message_area.y + 4.0:
                    skipped_top_clipped = True
                    continue

                norm_txt = normalize_quote_query(msg.text).casefold()
                y_top = msg.bubble_rect.y
                y_bot = msg.bubble_rect.bottom
                already_seen = any(
                    s_sender == msg.sender
                    and (min(y_bot, s_bot) - max(y_top, s_top) >= -16.0)
                    and (abs(y_bot - s_bot) <= 22.0 or abs(y_top - s_top) <= 22.0)
                    and (
                        s_txt == norm_txt
                        or (
                            min(len(s_txt), len(norm_txt)) >= 6
                            and (s_txt in norm_txt or norm_txt in s_txt)
                        )
                        or (
                            min(len(s_txt), len(norm_txt)) >= 8
                            and SequenceMatcher(None, s_txt, norm_txt).ratio() >= 0.88
                        )
                    )
                    for s_sender, s_txt, s_top, s_bot in seen_physical
                )
                if already_seen:
                    continue
                seen_physical.append((msg.sender, norm_txt, y_top, y_bot))

                tier = score_quote_candidate(msg, norm_q, quote_sender=quote_sender)
                if tier >= 3:
                    matched_count += 1
                    if matched_count == quote_occurrence:
                        target_hit = msg
                        break
                elif tier == 1 and quote_occurrence == 1 and first_tier1_msg is None:
                    first_tier1_msg = msg
                    first_tier1_step = moved_steps

            if target_hit is not None or at_top or scrolls >= max_scrolls:
                break

            prev_prof = compute_row_profile(snapshot.image_1x, message_area)
            prev_sig = _message_area_signature(snapshot.image_1x, message_area)
            step_units = _compute_upward_step_units(message_area)
            center = snapshot.rect_to_screen_center(message_area)
            post_scroll(center, upward_sign * step_units)
            scrolls += 1
            time.sleep(0.24)

            next_snap = capture_window(find_main_wechat_window(pid))
            if next_snap.image_1x.size != (
                int(snapshot.bounds.width),
                int(snapshot.bounds.height),
            ):
                new_layout = detect_main_window_layout(next_snap.image_1x)
                if new_layout.message_area is not None:
                    message_area = new_layout.message_area

            next_prof = compute_row_profile(next_snap.image_1x, message_area)
            shift_dy = estimate_vertical_shift(
                prev_prof, next_prof, max_shift_ratio=0.72
            )
            next_sig = _message_area_signature(next_snap.image_1x, message_area)
            if shift_dy <= 0 and _signatures_match(next_sig, prev_sig):
                at_top = True
                snapshot = next_snap
                if not skipped_top_clipped:
                    break
            else:
                viewport_moved = True
                moved_steps += 1
                at_bottom = False
                eff_dy = float(max(0, shift_dy))
                seen_physical = [
                    (s_sender, s_txt, s_top + eff_dy, s_bot + eff_dy)
                    for s_sender, s_txt, s_top, s_bot in seen_physical
                ]
                snapshot = next_snap

        if (
            target_hit is None
            and quote_occurrence == 1
            and first_tier1_msg is not None
            and first_tier1_step is not None
        ):
            if moved_steps == first_tier1_step:
                target_hit = first_tier1_msg
            else:
                snapshot, message_area = _scroll_down_until_bottom(
                    pid, snapshot, message_area, downward_sign, max_rounds=18
                )
                viewport_moved = False
                at_bottom = True
                at_top = False
                for _ in range(first_tier1_step):
                    post_scroll(
                        snapshot.rect_to_screen_center(message_area),
                        upward_sign * _compute_upward_step_units(message_area),
                    )
                    time.sleep(0.24)
                    snapshot = capture_window(find_main_wechat_window(pid))
                    viewport_moved = True
                    at_bottom = False
                b_boxes = ocr_region(snapshot, message_area)
                b_bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
                b_located = fuse_bubbles_and_ocr_located(
                    b_bubbles, b_boxes, message_area
                )
                for b_msg in reversed(b_located):
                    if (
                        score_quote_candidate(
                            b_msg, norm_q, quote_sender=quote_sender
                        )
                        >= 1
                    ):
                        target_hit = b_msg
                        break

        if target_hit is None:
            sender_hint = f" from {quote_sender}" if quote_sender else ""
            raise QuoteReplyError(
                "quote_target_not_found",
                f"Could not find message matching {quote_message!r}{sender_hint} "
                f"(occurrence={quote_occurrence}) in recent chat history.",
            )

        # Nudge viewport up to 2 times if the matched bubble is partially clipped at top/bottom.
        for _ in range(2):
            nudge_px = compute_bubble_nudge_px(
                target_hit.bubble_rect,
                message_area,
                at_top=at_top,
                at_bottom=at_bottom,
            )
            if abs(nudge_px) < 4.0:
                break
            prev_nudge_prof = compute_row_profile(snapshot.image_1x, message_area)
            prev_nudge_sig = _message_area_signature(snapshot.image_1x, message_area)
            nudge_units = compute_scroll_lines(abs(nudge_px), min_lines=1, max_lines=24)
            nudge_sign = upward_sign if nudge_px > 0 else downward_sign
            post_scroll(
                snapshot.rect_to_screen_center(message_area), nudge_sign * nudge_units
            )
            time.sleep(0.22)
            next_snap = capture_window(find_main_wechat_window(pid))
            next_nudge_sig = _message_area_signature(next_snap.image_1x, message_area)
            if _signatures_match(next_nudge_sig, prev_nudge_sig):
                snapshot = next_snap
                if nudge_px > 0:
                    at_top = True
                else:
                    at_bottom = True
                break

            viewport_moved = True
            at_top = False
            at_bottom = False
            next_nudge_prof = compute_row_profile(next_snap.image_1x, message_area)
            measured_dy = float(
                estimate_vertical_shift(
                    prev_nudge_prof, next_nudge_prof, max_shift_ratio=0.72
                )
            )
            actual_dy = measured_dy if abs(measured_dy) >= 2.0 else nudge_px
            snapshot = next_snap
            n_boxes = ocr_region(snapshot, message_area)
            n_bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
            n_located = fuse_bubbles_and_ocr_located(n_bubbles, n_boxes, message_area)
            best_reloc: LocatedChatMessage | None = None
            best_dist = float("inf")
            expected_cy = target_hit.bubble_rect.center[1] + actual_dy
            max_reloc_dist = max(
                44.0, target_hit.bubble_rect.height * 0.85 + abs(nudge_px) * 0.6
            )
            for cand in n_located:
                if score_quote_candidate(cand, norm_q, quote_sender=quote_sender) <= 0:
                    continue
                if (
                    quote_sender is None
                    and target_hit.sender != "UNKNOWN"
                    and cand.sender not in (target_hit.sender, "UNKNOWN")
                ):
                    continue
                dist = abs(cand.bubble_rect.center[1] - expected_cy)
                if dist <= max_reloc_dist and dist < best_dist:
                    best_dist = dist
                    best_reloc = cand
            if best_reloc is None:
                raise QuoteReplyError(
                    "quote_target_not_found",
                    "Target bubble moved out of expected range after viewport adjustment.",
                )
            target_hit = best_reloc

        pre_overlays = {
            w["window_id"]
            for w in list_wechat_overlay_windows(pid, min_width=40.0, min_height=24.0)
        }
        rc_lx, rc_ly = compute_safe_bubble_right_click_point(target_hit, message_area)
        rc_sx, rc_sy = snapshot.to_screen_point(rc_lx, rc_ly)
        logger.info(
            "Right-clicking target bubble (%s, %r) at screen=(%.1f, %.1f)",
            target_hit.sender,
            target_hit.text[:40],
            rc_sx,
            rc_sy,
        )
        right_click_screen_point(rc_sx, rc_sy)
        menu_may_be_open = True
        time.sleep(0.18)

        quote_pt, saw_menu = _capture_quote_menu_target(
            pid, pre_overlays, rc_sx, rc_sy, timeout=1.1
        )
        if quote_pt is None:
            press_escape()
            time.sleep(0.10)
            menu_may_be_open = False
            if saw_menu:
                raise QuoteReplyError(
                    "message_not_quotable",
                    "Target bubble opened a context menu without a 'Quote'/'引用' action.",
                )
            raise QuoteReplyError(
                "quote_menu_not_found",
                "Context menu with 'Quote'/'引用' did not appear after right-clicking target bubble.",
            )

        click_screen_point(quote_pt[0], quote_pt[1])
        menu_may_be_open = False
        time.sleep(0.22)

        after_snap = capture_window(find_main_wechat_window(pid))
        after_layout = detect_main_window_layout(after_snap.image_1x)
        if after_layout.composer_area is None:
            raise RuntimeError("Lost WeChat composer area after clicking Quote")

        toast_scan_region = Rect(
            after_layout.chat_pane.x,
            max(0.0, after_layout.chat_pane.y),
            after_layout.chat_pane.width,
            after_snap.bounds.height,
        )
        pane_boxes = ocr_region(after_snap, toast_scan_region)
        unavailable_msg = find_unavailable_quote_notice(pane_boxes)
        if unavailable_msg is not None:
            raise QuoteReplyError(
                "quoted_content_unavailable",
                f"WeChat reported quoted message unavailable: {unavailable_msg}",
            )

        after_comp_sig = _composer_signature(
            after_snap.image_1x, after_layout.composer_area
        )
        comp_boxes = [
            b
            for b in pane_boxes
            if after_layout.composer_area.contains_point(*b.rect.center)
        ]
        if _signatures_match(after_comp_sig, pre_composer_sig):
            raise QuoteReplyError(
                "quote_attach_failed",
                "Composer did not attach quote preview after clicking 'Quote'/'引用'; aborted without sending.",
            )
        quote_attached = True

        in_lx, in_ly = compute_composer_input_point_avoiding_quote(
            after_layout.composer_area, comp_boxes
        )
        in_sx, in_sy = after_snap.to_screen_point(in_lx, in_ly)
        click_screen_point(in_sx, in_sy)
        time.sleep(0.08)

        for idx, text in enumerate(cleaned):
            logger.info(
                "Sending quoted/follow-up message %d/%d (%d chars)",
                idx + 1,
                len(cleaned),
                len(text),
            )
            paste_text(text, select_all=False)
            time.sleep(0.08)
            press_return()
            if idx == 0:
                sent_first = True
                quote_attached = False
            if idx + 1 < len(cleaned):
                time.sleep(0.24)

        return cleaned, {"sender": target_hit.sender, "text": target_hit.text}
    finally:
        if menu_may_be_open:
            try:
                press_escape()
                time.sleep(0.10)
            except Exception:
                pass
        if quote_attached and not sent_first:
            _clear_dangling_quote_chip(pid, pre_composer_sig)
        if viewport_moved and not sent_first:
            try:
                cur_snap = capture_window(find_main_wechat_window(pid))
                cur_layout = detect_main_window_layout(cur_snap.image_1x)
                if cur_layout.message_area is not None:
                    _scroll_down_until_bottom(
                        pid,
                        cur_snap,
                        cur_layout.message_area,
                        downward_sign,
                        max_rounds=18,
                    )
            except Exception as cleanup_exc:
                logger.warning(
                    "Failed to restore chat scroll position after aborted quote reply: %s",
                    cleanup_exc,
                )
