from __future__ import annotations

from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
import re
import time
from typing import Any, Literal

from PIL import Image

from . import wechat_accessibility as _wx_ax
from .logging_config import logger
from .wechat_accessibility import (
    _cluster_and_merge_lines,
    activate_wechat,
    compute_scroll_lines,
    get_upward_scroll_sign,
    post_scroll,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_main_wechat_window,
    ocr_region,
)

SenderLabel = Literal["ME", "OTHER", "UNKNOWN"]


@dataclass
class ChatMessage:
    sender: SenderLabel
    text: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class DetectedBubble:
    """Bounding box and inferred sender of a single visual chat bubble/card."""

    rect: Rect
    sender: SenderLabel


_NONZERO_TO_ONE_LUT = [0] + [1] * 255


def estimate_canvas_background(
    image_1x: Image.Image, message_area: Rect
) -> tuple[int, int, int]:
    """
    Estimate the chat canvas background RGB (e.g. ~(30, 30, 31) in Dark Mode) by sampling
    the outer-left margin strip outside the avatar column so dense bubbles never skew the median.
    """
    clamped = message_area.clamp(float(image_1x.width), float(image_1x.height))
    x0 = max(0, int(clamped.x) + 3)
    if clamped.width >= 28:
        x1 = min(image_1x.width, int(clamped.x) + 14)
    else:
        x1 = min(image_1x.width, int(clamped.right) - 2)
    y0 = max(0, int(clamped.y) + 4)
    y1 = min(image_1x.height, int(clamped.bottom) - 4)
    if x1 <= x0 or y1 <= y0:
        return (30, 30, 31)

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return (30, 30, 31)

    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    step_x = max(1, (x1 - x0) // 5)
    step_y = max(3, (y1 - y0) // 48)
    for y in range(y0, y1, step_y):
        for x in range(x0, x1, step_x):
            r, g, b = px[x, y]
            rs.append(r)
            gs.append(g)
            bs.append(b)

    if not rs:
        return (30, 30, 31)
    rs.sort()
    gs.sort()
    bs.sort()
    mid = len(rs) // 2
    return (rs[mid], gs[mid], bs[mid])


def _avatar_slot_density(
    px: Any,
    bg_rgb: tuple[int, int, int],
    x0: int,
    x1: int,
    y0: int,
    y1: int,
) -> float:
    if x1 - x0 < 6 or y1 - y0 < 6:
        return 0.0
    bg_r, bg_g, bg_b = bg_rgb
    av_thresh = 8 if (bg_r + bg_g + bg_b) >= 540 else 14
    hits = 0
    total = 0
    for y in range(y0, y1, 2):
        for x in range(x0, x1, 2):
            r, g, b = px[x, y]
            total += 1
            if (
                abs(r - bg_r) >= av_thresh
                or abs(g - bg_g) >= av_thresh
                or abs(b - bg_b) >= av_thresh
            ):
                hits += 1
    return (hits / total) if total > 0 else 0.0


def _classify_bubble_sender(
    px: Any,
    img_width: int,
    bg_rgb: tuple[int, int, int],
    bx0: int,
    by0: int,
    bx1: int,
    by1: int,
    area_left: int,
    area_right: int,
    lane_left: int,
    lane_right: int,
    y_top: int,
    y_bot: int,
) -> SenderLabel:
    """
    Classify a detected bubble as ME / OTHER / UNKNOWN using green fill dominance,
    adjacent left/right avatar column occupancy, and horizontal margin fallback.
    """
    bw = bx1 - bx0
    bh = by1 - by0
    green_hits = 0
    total = 0
    step_y = max(2, bh // 10)
    step_x = max(2, bw // 12)

    for sy in range(by0 + 2, max(by0 + 3, by1 - 2), step_y):
        for sx in range(bx0 + 2, max(bx0 + 3, bx1 - 2), step_x):
            r, g, b = px[sx, sy]
            total += 1
            if g - r >= 35 and g - b >= 20:
                green_hits += 1

    if total > 0 and (green_hits / total) >= 0.25:
        return "ME"

    ay0 = max(y_top, by0 - 10)
    ay1 = min(y_bot, min(by1 + 4, by0 + 34))
    left_av = _avatar_slot_density(
        px,
        bg_rgb,
        max(0, area_left + 14),
        max(0, min(lane_left - 2, area_left + 50)),
        ay0,
        ay1,
    )
    right_av = _avatar_slot_density(
        px,
        bg_rgb,
        min(img_width, max(lane_right + 8, area_right - 50)),
        min(img_width, area_right - 16),
        ay0,
        ay1,
    )
    if left_av >= 0.08 and left_av > right_av * 2.0:
        return "OTHER"
    if right_av >= 0.08 and right_av > left_av * 2.0:
        return "ME"

    left_gap = bx0 - lane_left
    right_gap = lane_right - bx1
    # ME text bubbles are green and ME file/link cards have fixed ~245pt width;
    # a top-clipped or dark-avatar wide dark-gray bubble near lane_left is OTHER.
    if bw > 280 and left_gap <= 20:
        return "OTHER"
    if right_gap + 8 < left_gap and right_gap <= 55:
        return "ME"
    if left_gap + 8 < right_gap and left_gap <= 55:
        return "OTHER"
    return "UNKNOWN"


def detect_message_bubbles(
    image_1x: Image.Image, message_area: Rect
) -> list[DetectedBubble]:
    """
    Segment solid-filled message bubbles and cards inside message_area while
    excluding left/right 36pt avatar columns, bare centered timestamps, and
    group-chat sender nickname headers sitting directly on the canvas background.
    """
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    bg_r, bg_g, bg_b = estimate_canvas_background(rgb, message_area)

    clamped = message_area.clamp(float(rgb.width), float(rgb.height))
    avatar_gutter = min(58, max(44, int(clamped.width * 0.08)))
    if clamped.width >= 360:
        avatar_gutter = 58
    lane_left = max(0, int(clamped.x) + avatar_gutter)
    lane_right = min(rgb.width, int(clamped.right) - avatar_gutter)
    y_top = max(0, int(clamped.y) + 1)
    y_bot = min(rgb.height, int(clamped.bottom) - 1)
    if lane_right - lane_left < 40 or y_bot - y_top < 24:
        return []

    lane_w = lane_right - lane_left
    # In Light Mode, chat canvas is ~(250,250,250) while OTHER bubbles ~(238,238,240)
    # and white file/link cards (255,255,255) differ by 5..12 RGB levels.
    contrast_thresh = 4 if (bg_r + bg_g + bg_b) >= 540 else 11
    lut = [255 if abs(v - bg_r) >= contrast_thresh else 0 for v in range(256)]
    lut.extend(255 if abs(v - bg_g) >= contrast_thresh else 0 for v in range(256))
    lut.extend(255 if abs(v - bg_b) >= contrast_thresh else 0 for v in range(256))

    lane_crop = rgb.crop((lane_left, y_top, lane_right, y_bot))
    mask_bytes = (
        lane_crop.point(lut).convert("L").point(_NONZERO_TO_ONE_LUT).tobytes()
    )

    row_spans: list[tuple[int, int, int] | None] = []
    n_lane_rows = y_bot - y_top
    for r_idx in range(n_lane_rows):
        row = mask_bytes[r_idx * lane_w : (r_idx + 1) * lane_w]
        # A span with width >= 24 and fill_ratio >= 0.84 requires at least 21 active pixels.
        if row.count(1) < 21:
            row_spans.append(None)
            continue

        spans: list[tuple[int, int]] = []
        i = row.find(1)
        while i != -1:
            j = i
            while True:
                z = row.find(0, j)
                if z == -1:
                    j = lane_w
                    break
                nxt = row.find(1, z + 1, min(lane_w, z + 8))
                if nxt == -1:
                    j = z
                    break
                j = nxt
            span_w = j - i
            if span_w >= 24 and (row.count(1, i, j) / span_w) >= 0.84:
                spans.append((lane_left + i, lane_left + j))
            i = row.find(1, j)

        if spans:
            row_spans.append((y_top + r_idx, spans[0][0], spans[-1][1]))
        else:
            row_spans.append(None)

    px = rgb.load()
    if px is None:
        return []
    bubbles: list[DetectedBubble] = []
    idx = 0
    n_rows = len(row_spans)
    while idx < n_rows:
        first = row_spans[idx]
        if first is None:
            idx += 1
            continue
        band = [first]
        j = idx + 1
        while j < n_rows:
            cur = row_spans[j]
            if cur is not None:
                band.append(cur)
                j += 1
            else:
                # Bridge up to 2px internal horizontal separator lines inside cards.
                k = j
                while k < min(n_rows, j + 3) and row_spans[k] is None:
                    k += 1
                if k < min(n_rows, j + 3) and row_spans[k] is not None:
                    j = k
                else:
                    break
        idx = j

        by0 = band[0][0]
        by1 = band[-1][0] + 1
        bh = by1 - by0
        xs0 = sorted(b[1] for b in band)
        xs1 = sorted(b[2] for b in band)
        trim = len(band) // 6
        bx0 = xs0[trim]
        bx1 = xs1[len(xs1) - 1 - trim]
        bw = bx1 - bx0
        if bh < 22 or bw < 24:
            continue

        sender = _classify_bubble_sender(
            px,
            rgb.width,
            (bg_r, bg_g, bg_b),
            bx0,
            by0,
            bx1,
            by1,
            int(clamped.x),
            int(clamped.right),
            lane_left,
            lane_right,
            y_top,
            y_bot,
        )
        bubbles.append(
            DetectedBubble(
                rect=Rect(float(bx0), float(by0), float(bw), float(bh)),
                sender=sender,
            )
        )

    return bubbles


def fuse_bubbles_and_ocr(
    bubbles: list[DetectedBubble],
    ocr_boxes: list[OCRTextBox],
    message_area: Rect,
    drop_top_clipped: bool = False,
    drop_bottom_clipped: bool = False,
) -> list[ChatMessage]:
    """
    Assign OCR text lines into detected 2D message bubbles so multi-line messages
    and file cards stay grouped as single ChatMessage records while bare canvas
    timestamps and group sender headers are excluded.
    """
    if not bubbles or not ocr_boxes:
        return []

    candidate_bubbles = bubbles
    if (
        drop_top_clipped
        and len(candidate_bubbles) >= 2
        and candidate_bubbles[0].rect.y <= message_area.y + 4.0
    ):
        candidate_bubbles = candidate_bubbles[1:]

    if (
        drop_bottom_clipped
        and candidate_bubbles
        and candidate_bubbles[-1].rect.bottom >= message_area.bottom - 4.0
        and candidate_bubbles[-1].rect.height < message_area.height * 0.60
    ):
        candidate_bubbles = candidate_bubbles[:-1]

    messages: list[ChatMessage] = []
    for bubble in candidate_bubbles:
        padded = Rect(
            bubble.rect.x - 4.0,
            bubble.rect.y,
            bubble.rect.width + 8.0,
            bubble.rect.height + 2.0,
        )
        inside = [
            box for box in ocr_boxes if padded.contains_point(*box.rect.center)
        ]
        if not inside:
            continue

        merged_lines = _cluster_and_merge_lines(
            inside, cy_tolerance=7.0, max_gap=max(24.0, bubble.rect.width)
        )
        text = "\n".join(line.text.strip() for line in merged_lines if line.text.strip())
        if text:
            messages.append(ChatMessage(sender=bubble.sender, text=text))

    return messages


def _message_area_signature(image_1x: Image.Image, message_area: Rect) -> bytes:
    """Fast raw-pixel digest of message_area (excluding scrollbar edge) to detect scroll movement."""
    clamped = message_area.clamp(float(image_1x.width), float(image_1x.height))
    x0 = max(0, int(clamped.x) + 8)
    y0 = max(0, int(clamped.y) + 8)
    x1 = max(x0 + 1, min(image_1x.width, int(clamped.right) - 18))
    y1 = max(y0 + 1, min(image_1x.height, int(clamped.bottom) - 8))
    return image_1x.resize(
        (96, 96), Image.Resampling.NEAREST, box=(x0, y0, x1, y1)
    ).tobytes()


def scroll_to_bottom(pid: int) -> tuple[WindowSnapshot, Rect, int]:
    """
    Calibrate scroll polarity (adapting to Natural Scrolling and tools like Mos/LinearMouse)
    and scroll the active chat history to the bottom (newest messages) using fast 1x pixel
    stabilization instead of repeated OCR passes.
    """
    main_win = find_main_wechat_window(pid)
    snapshot = capture_window(main_win)
    layout = detect_main_window_layout(snapshot.image_1x)
    if layout.message_area is None:
        raise RuntimeError("Could not detect WeChat chat message area on screen")

    was_calibrated = _wx_ax._CACHED_UPWARD_SCROLL_SIGN is not None
    upward_sign = get_upward_scroll_sign(main_win, layout.message_area)
    downward_sign = -upward_sign

    if not was_calibrated:
        main_win = find_main_wechat_window(pid)
        snapshot = capture_window(main_win)
    center = snapshot.rect_to_screen_center(layout.message_area)
    last_sig = _message_area_signature(snapshot.image_1x, layout.message_area)
    stable = 0

    for _ in range(30):
        post_scroll(center, downward_sign * 400)
        time.sleep(0.22)
        main_win = find_main_wechat_window(pid)
        snapshot = capture_window(main_win)
        sig = _message_area_signature(snapshot.image_1x, layout.message_area)
        if sig == last_sig:
            stable += 1
            if stable >= 2:
                break
        else:
            last_sig = sig
            stable = 0

    if snapshot.image_1x.size != layout.window_size:
        layout = detect_main_window_layout(snapshot.image_1x)
        if layout.message_area is None:
            raise RuntimeError("Lost WeChat chat message area after scrolling to bottom")
    return snapshot, layout.message_area, upward_sign


_NORM_WS_RE = re.compile(r"\s+")


def _normalize_for_align(text: str) -> str:
    return _NORM_WS_RE.sub(" ", text).strip()


def merge_older_messages(
    older_visible: list[ChatMessage],
    accumulated: list[ChatMessage],
) -> tuple[list[ChatMessage], bool]:
    """
    Prepend newly revealed older messages onto accumulated history using
    semi-global suffix-to-prefix sequence alignment (older_visible[i0:] against
    accumulated[j0:j1]), tolerating isolated mid-screen OCR indels or top-edge
    jitter without deleting real interior messages on repeated short replies.
    """
    if not older_visible:
        return accumulated, False
    if not accumulated:
        return list(older_visible), True

    m = len(older_visible)
    p = min(len(accumulated), m + 6)
    gap_penalty = -3.2

    norm_old = [_normalize_for_align(msg.text) for msg in older_visible]
    norm_acc = [_normalize_for_align(accumulated[j].text) for j in range(p)]

    scores: list[list[float]] = [[-3.5] * p for _ in range(m)]
    matcher = SequenceMatcher(None, "", "")
    for j in range(p):
        b = accumulated[j]
        nb = norm_acc[j]
        lb = len(nb)
        seq2_ready = False
        for i in range(m):
            a = older_visible[i]
            if a.sender != b.sender:
                continue
            na = norm_old[i]
            la = len(na)
            if a.text == b.text or na == nb:
                scores[i][j] = 2.0 + min(4.0, la / 8.0)
                continue
            min_len = la if la <= lb else lb
            max_len = lb if la <= lb else la
            if min_len >= 10 and (min_len / max_len) >= 0.85:
                if not seq2_ready:
                    matcher.set_seq2(nb)
                    seq2_ready = True
                matcher.set_seq1(na)
                if matcher.quick_ratio() >= 0.88 and matcher.ratio() >= 0.88:
                    scores[i][j] = 2.0 + min(4.0, la / 8.0)

    # dp[i][j] = (score, start_i0, start_j0) for an active alignment reaching (i, j)
    dp: list[list[tuple[float, int, int] | None]] = [
        [None] * (p + 1) for _ in range(m + 1)
    ]

    max_j0 = min(2, p - 1)
    for i0 in range(m):
        for j0 in range(max_j0 + 1):
            init_score = gap_penalty * j0
            cur = dp[i0][j0]
            cand = (init_score, i0, -j0)
            if cur is None or cand > (cur[0], cur[1], -cur[2]):
                dp[i0][j0] = (init_score, i0, j0)

    def _better(
        cand: tuple[float, int, int], existing: tuple[float, int, int] | None
    ) -> bool:
        if existing is None:
            return True
        if abs(cand[0] - existing[0]) > 1e-6:
            return cand[0] > existing[0]
        # Tie-break: prefer smaller j0 (keep accumulated[0]), then larger i0 (shorter suffix)
        if cand[2] != existing[2]:
            return cand[2] < existing[2]
        return cand[1] > existing[1]

    for i in range(m + 1):
        for j in range(p + 1):
            state = dp[i][j]
            if state is None:
                continue
            score, i0, j0 = state
            started = i > i0 or j > j0

            if i < m and j < p:
                nxt = (score + scores[i][j], i0, j0)
                if _better(nxt, dp[i + 1][j + 1]):
                    dp[i + 1][j + 1] = nxt

            if started and i < m:
                nxt = (score + gap_penalty, i0, j0)
                if _better(nxt, dp[i + 1][j]):
                    dp[i + 1][j] = nxt

            if started and j < p:
                nxt = (score + gap_penalty, i0, j0)
                if _better(nxt, dp[i][j + 1]):
                    dp[i][j + 1] = nxt

    best_end: tuple[float, int, int] | None = None
    for j1 in range(1, p + 1):
        cand = dp[m][j1]
        if cand is not None and cand[0] >= 2.0 and _better(cand, best_end):
            best_end = cand

    if best_end is not None:
        _, i0, j0 = best_end
        if i0 < j0:
            return accumulated, False
        if i0 == j0:
            if j0 > 0 and any(
                len(older_visible[idx].text) > len(accumulated[idx].text)
                for idx in range(j0)
            ):
                return older_visible[:i0] + accumulated[j0:], True
            return accumulated, False
        merged = older_visible[:i0] + accumulated[j0:]
        return merged, len(merged) > len(accumulated)

    return older_visible + accumulated, True


def _collect_recent_messages_raw(
    stop_count: int,
    max_scrolls: int | None = None,
) -> tuple[list[ChatMessage], bool]:
    """
    Collect up to `stop_count` recent messages from the currently open chat,
    returning `(chronological_messages, history_exhausted)` where
    `history_exhausted` is True when scrolling reached the top of extractable history.
    """
    if stop_count <= 0:
        return [], False

    pid = activate_wechat()
    snapshot, message_area, upward_sign = scroll_to_bottom(pid)
    center = snapshot.rect_to_screen_center(message_area)
    last_window_size = snapshot.image_1x.size

    # Scale upward scroll step to ~34% of message_area height using the calibrated
    # pixels-per-line gain so both 193pt compact viewports and 1600pt tall viewports
    # preserve >60% inter-frame overlap.
    upward_lines = compute_scroll_lines(
        min(460.0, message_area.height * 0.34), min_lines=1, max_lines=32
    )

    messages: list[ChatMessage] = []
    last_sig: bytes | None = None
    prev_profile: list[Any] | None = None
    cached_bubbles: list[DetectedBubble] = []
    cached_ocr_boxes: list[OCRTextBox] = []
    cached_message_area: Rect = message_area
    cached_drop_bottom: bool = False
    unchanged_scrolls = 0
    no_new_counter = 0
    empty_moving_scrolls = 0
    scrolls = 0
    exhausted = False

    while True:
        cur_sig = _message_area_signature(snapshot.image_1x, message_area)
        same_frame = last_sig is not None and cur_sig == last_sig
        if same_frame:
            unchanged_scrolls += 1
            cur_profile = prev_profile
        else:
            unchanged_scrolls = 0
            cur_profile = compute_row_profile(snapshot.image_1x, message_area)

        moved_up = (
            prev_profile is not None
            and not same_frame
            and cur_profile is not None
            and estimate_vertical_shift(prev_profile, cur_profile) > 2
        )
        at_top = same_frame and unchanged_scrolls >= 2

        if last_sig is None or not same_frame:
            cached_bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
            cached_ocr_boxes = (
                ocr_region(snapshot, message_area) if cached_bubbles else []
            )
            cached_message_area = message_area
            cached_drop_bottom = scrolls > 0
            visible = fuse_bubbles_and_ocr(
                cached_bubbles,
                cached_ocr_boxes,
                message_area,
                drop_top_clipped=not (at_top or max_scrolls == 0),
                drop_bottom_clipped=cached_drop_bottom,
            )

            messages, added = merge_older_messages(visible, messages)
            if added:
                no_new_counter = 0
                empty_moving_scrolls = 0
            elif moved_up:
                empty_moving_scrolls += 1
            else:
                no_new_counter += 1
        elif at_top:
            if (
                len(cached_bubbles) >= 2
                and cached_bubbles[0].rect.y <= cached_message_area.y + 4.0
            ):
                visible = fuse_bubbles_and_ocr(
                    cached_bubbles,
                    cached_ocr_boxes,
                    cached_message_area,
                    drop_top_clipped=False,
                    drop_bottom_clipped=cached_drop_bottom,
                )
                messages, added = merge_older_messages(visible, messages)
            else:
                added = False
            if added:
                no_new_counter = 0
                empty_moving_scrolls = 0
            else:
                no_new_counter += 1

        if at_top or no_new_counter >= 4 or empty_moving_scrolls >= 20:
            exhausted = True
            break
        if len(messages) >= stop_count:
            break
        if max_scrolls is not None and scrolls >= max_scrolls:
            break

        last_sig = cur_sig
        prev_profile = cur_profile

        post_scroll(center, upward_sign * upward_lines)
        time.sleep(0.32)
        scrolls += 1

        main_win = find_main_wechat_window(pid)
        snapshot = capture_window(main_win)
        if snapshot.image_1x.size != last_window_size:
            layout = detect_main_window_layout(snapshot.image_1x)
            last_window_size = snapshot.image_1x.size
            if layout.message_area is not None:
                message_area = layout.message_area
        center = snapshot.rect_to_screen_center(message_area)

    if scrolls > 0:
        # Park the user's open chat viewport back at the bottom after history upward scan.
        for _ in range(min(scrolls + 1, 6)):
            post_scroll(center, -upward_sign * 600)
            time.sleep(0.04)

    return messages, exhausted


def slice_messages_page(
    raw_messages: list[ChatMessage],
    exhausted: bool,
    limit: int,
    offset: int = 0,
) -> dict[str, Any]:
    """
    Slice chronologically ordered `raw_messages` (oldest -> newest) into a non-overlapping
    page skipping the newest `offset` messages and returning up to `limit` older messages
    (still ordered oldest -> newest), together with `has_more` and `next_offset`.
    """
    if limit <= 0:
        raise ValueError("limit must be >= 1")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    target = offset + limit
    raw_total = len(raw_messages)
    kept = raw_messages[-target:] if raw_total > target else list(raw_messages)
    kept_len = len(kept)

    if offset == 0:
        page = kept
    elif kept_len <= offset:
        page = []
    else:
        page = kept[: kept_len - offset]

    has_more = bool(page) and ((raw_total > target) or (not exhausted))
    next_offset = (offset + len(page)) if has_more else None
    return {
        "messages": [msg.to_dict() for msg in page],
        "returned_count": len(page),
        "offset": offset,
        "limit": limit,
        "has_more": has_more,
        "next_offset": next_offset,
    }


def fetch_messages_page(
    limit: int = 50,
    offset: int = 0,
    max_scrolls: int | None = None,
) -> dict[str, Any]:
    """
    Fetch a paginated slice of chat messages from the currently open WeChat chat
    without duplicating messages across consecutive `offset` pages.
    """
    if limit <= 0:
        raise ValueError("limit must be >= 1")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    stop_count = offset + limit + 1
    raw_messages, exhausted = _collect_recent_messages_raw(
        stop_count=stop_count, max_scrolls=max_scrolls
    )
    page_info = slice_messages_page(
        raw_messages=raw_messages,
        exhausted=exhausted,
        limit=limit,
        offset=offset,
    )
    logger.info(
        "Fetched page of %d messages (limit=%d, offset=%d, has_more=%s)",
        page_info["returned_count"],
        limit,
        offset,
        page_info["has_more"],
    )
    return page_info
