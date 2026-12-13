from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
import re
import time
from typing import Any, Literal

from PIL import Image

from . import wechat_accessibility as _wx_ax
from .forwarded_messages_utils import (
    ForwardedSubMessage,
    detect_forwarded_card,
    ensure_main_window_frontmost,
    expand_forwarded_card,
)
from .logging_config import logger
from .wechat_accessibility import (
    _cluster_and_merge_lines,
    activate_wechat,
    get_or_capture_main_window,
    get_upward_scroll_sign,
    is_wechat_green_rgb,
    poll_until,
    post_scroll,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    URL_CANDIDATE_RE,
    URL_CONTINUATION_PREFIX_RE,
    WindowSnapshot,
    _FULLWIDTH_URL_MAP,
    _normalize_cjk_url,
    capture_window,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_main_wechat_window,
    max_vertical_shift_for_profile,
    ocr_region,
    profile_vertical_pad,
    signatures_match,
    trim_url_span,
)

SenderLabel = Literal["ME", "OTHER", "UNKNOWN"]


@dataclass
class ChatMessage:
    sender: SenderLabel
    text: str
    forwarded_title: str | None = None
    forwarded_messages: list[ForwardedSubMessage] | None = None
    forwarded_truncated: bool = False
    forwarded_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sender": self.sender,
            "text": self.text,
        }
        if self.forwarded_messages is not None:
            payload["forwarded_title"] = self.forwarded_title or ""
            payload["forwarded_messages"] = [
                item.to_dict() for item in self.forwarded_messages
            ]
            payload["forwarded_truncated"] = self.forwarded_truncated
            if self.forwarded_error is not None:
                payload["forwarded_error"] = self.forwarded_error
        return payload


@dataclass(frozen=True)
class DetectedBubble:
    """Bounding box and inferred sender of a single visual chat bubble/card."""

    rect: Rect
    sender: SenderLabel


@dataclass(frozen=True)
class LocatedChatMessage:
    """Fused chat message paired with its 2D bubble bounds and merged line boxes."""

    sender: SenderLabel
    text: str
    bubble_rect: Rect
    line_boxes: tuple[OCRTextBox, ...]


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
            if is_wechat_green_rgb(r, g, b):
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
    lane_w = max(1, lane_right - lane_left)
    wide_other_w = min(280, max(36, int(lane_w * 0.78)))
    max_left_gap = 20 if lane_w >= 300 else 14
    # ME text bubbles are green and ME file/link cards have fixed ~245pt width;
    # a top-clipped or dark-avatar wide gray bubble near lane_left is OTHER unless
    # it is clearly right-aligned against lane_right (narrow-pane ME file/link card).
    if (
        bw > wide_other_w
        and left_gap <= max_left_gap
        and (bw > 280 or not (right_gap + 8 < left_gap))
    ):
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
    avatar_gutter = min(58, max(40, (int(clamped.width) - 44) // 2))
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


_NEW_SCHEME_OR_MARKER_RE = re.compile(
    r"^(?:"
    r"(?:h?t+ps?|ftp|mailto)[:：]"
    r"|[-*•]\s"
    r"|\d+[.．)]\s"
    r"|\d+、"
    r"|\d+[.．](?=[^\x00-\x7f])"
    r"|(?:\(\d+\)|（\d+）|\[\d+\])(?:\s|(?=[^\x00-\x7f]))"
    r"|[A-Za-z][A-Za-z0-9_-]{0,15}(?::\s|：)"
    r")",
    re.IGNORECASE,
)

_PAREN_LIST_MARKER_RE = re.compile(r"^\d+([)）])(?:\s|[^\x00-\x7f])")

_BARE_DOMAIN_START_RE = re.compile(
    r"^(?:"
    r"www\.[A-Za-z0-9]"
    r"|(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:com|cn|org|net|io|edu|gov|ai|dev|app|me|co|cc|hk|tw|jp|uk)(?::\d{2,5})?/"
    r")",
    re.IGNORECASE,
)

_STANDALONE_SHORT_WORDS = frozenset(
    {
        "ack",
        "btw",
        "cool",
        "done",
        "good",
        "great",
        "hello",
        "hey",
        "hi",
        "k",
        "kk",
        "kkk",
        "lgtm",
        "nice",
        "no",
        "nope",
        "note",
        "ok",
        "okay",
        "okkk",
        "ping",
        "please",
        "pls",
        "ps",
        "sure",
        "tbd",
        "thank",
        "thanks",
        "thx",
        "todo",
        "ty",
        "wip",
        "yep",
        "yes",
    }
)


def _extract_trailing_unclosed_url(text: str) -> str | None:
    """Return the normalized URL suffix if `text` ends directly inside an unclosed URL."""
    stripped = text.rstrip()
    if not stripped:
        return None
    matches = list(URL_CANDIDATE_RE.finditer(stripped))
    if not matches:
        return None
    last_m = matches[-1]
    start, end = trim_url_span(
        stripped,
        last_m.start(),
        last_m.end(),
        preserve_wrap_delims=(last_m.end() == len(stripped)),
    )
    if end == len(stripped) and (end - start) >= 6:
        return _normalize_cjk_url(stripped[start:end])
    return None


def _is_url_host_only(url_tail: str) -> bool:
    if "://" in url_tail:
        after_scheme = url_tail.split("://", 1)[1]
        return bool(after_scheme) and not any(ch in after_scheme for ch in "/?#")
    if url_tail.lower().startswith("www."):
        return not any(ch in url_tail for ch in "/?#")
    return False


def _looks_url_like_token(token: str) -> bool:
    if any(ch in "/?&=#%_~+:" for ch in token) or any(ch.isdigit() for ch in token):
        return True
    return any(ch.isupper() for ch in token[1:]) and any(ch.islower() for ch in token)


def _try_unwrap_url_line(
    active_url_tail: str,
    prev_chunk: str,
    prev_box: OCRTextBox,
    cur_box: OCRTextBox,
    cur_text: str,
    bubble_rect: Rect,
    message_area: Rect,
) -> tuple[str, str | None] | None:
    """
    If `cur_box` is a soft-wrapped continuation of `active_url_tail` inside `bubble_rect`,
    return `(joined_cur_text, next_active_url_tail)`; otherwise return `None`.
    """
    v_gap = cur_box.rect.y - prev_box.rect.bottom
    if not (-3.0 <= v_gap <= max(16.0, prev_box.rect.height * 1.15)):
        return None
    if abs(cur_box.rect.x - prev_box.rect.x) > 22.0:
        return None
    if _NEW_SCHEME_OR_MARKER_RE.match(cur_text):
        return None
    m_plist = _PAREN_LIST_MARKER_RE.match(cur_text)
    if m_plist is not None:
        open_ch = "(" if m_plist.group(1) == ")" else "（"
        close_ch = m_plist.group(1)
        if prev_chunk.count(open_ch) <= prev_chunk.count(close_ch):
            return None

    host_only = _is_url_host_only(active_url_tail)
    if _BARE_DOMAIN_START_RE.match(cur_text):
        allow_domain_cont = active_url_tail.endswith("://") or (
            host_only
            and active_url_tail.endswith((".", "-"))
            and not cur_text.lower().startswith("www.")
        )
        if not allow_domain_cont:
            return None

    m_cont = URL_CONTINUATION_PREFIX_RE.match(cur_text)
    if m_cont is None:
        return None

    # Use 1:1 length-preserving fullwidth translation first so `raw_slice_end` maps
    # directly onto `cur_text` even when `cur_text` contains bridged CJK commas.
    mapped_prefix = cur_text[: m_cont.end()].translate(_FULLWIDTH_URL_MAP)
    combined = active_url_tail + mapped_prefix
    _, trimmed_end = trim_url_span(
        combined,
        0,
        len(combined),
        preserve_wrap_delims=(m_cont.end() == len(cur_text.rstrip())),
    )
    raw_slice_end = trimmed_end - len(active_url_tail)
    if raw_slice_end <= 0:
        return None

    raw_slice = cur_text[:raw_slice_end]
    trailing_fw = ""
    while raw_slice and raw_slice[-1] in "？．：":
        trailing_fw = raw_slice[-1] + trailing_fw
        raw_slice = raw_slice[:-1]
    prefix_core = _normalize_cjk_url(raw_slice)
    prefix = prefix_core + trailing_fw.translate(_FULLWIDTH_URL_MAP)
    if not prefix or not any(ch.isalnum() for ch in prefix):
        return None
    rest = cur_text[raw_slice_end:]

    url_like = _looks_url_like_token(prefix)
    if rest:
        if rest[0] == " ":
            after_space = rest.lstrip(" ")
            if (
                after_space
                and after_space[0].isascii()
                and after_space[0].isalnum()
                and not (url_like and len(prefix) >= 6)
            ):
                return None
        elif rest[0].isascii() and rest[0] not in ")]}>.,;:!?'\"":
            return None

    if not url_like:
        if prefix.lower() in _STANDALONE_SHORT_WORDS:
            return None
        if active_url_tail.endswith(("?", ":")):
            return None
        if (
            active_url_tail.endswith("=")
            and prefix.isalpha()
            and (prefix.isupper() or prefix[0].isupper())
        ):
            return None

    if host_only:
        if active_url_tail.endswith(":") and not prefix[0].isdigit():
            return None
        if active_url_tail[-1] not in ".-:" and prefix[0] not in "/?.#:":
            return None

    unit1_len = len(prefix)
    for idx in range(1, len(prefix)):
        if prefix[idx] in "/-":
            unit1_len = idx + 1
            break

    visual_units = sum(1.0 if ch.isascii() else 1.85 for ch in cur_text)
    char_w = max(5.5, min(11.0, cur_box.rect.width / max(1.0, visual_units)))
    w_unit1 = unit1_len * char_w

    min_wrap_w = min(
        230.0,
        message_area.width * 0.42,
        max(44.0, (message_area.width - 136.0) * 0.72),
    )
    if (prev_box.rect.width + w_unit1) < min_wrap_w:
        return None

    right_slack = max(28.0, prev_box.rect.height * 1.8)
    near_right_edge = (bubble_rect.right - prev_box.rect.right) <= right_slack
    delimiter_wrap = (
        active_url_tail[-1] in "/?&=#-_%.:" or prefix[0] in "/?&=#%"
    ) and (prev_box.rect.right + w_unit1) >= (bubble_rect.right - right_slack)
    if not (near_right_edge or delimiter_wrap):
        return None

    joined_cur = prefix_core + trailing_fw + rest
    next_tail = (
        (active_url_tail + prefix)
        if not rest.strip()
        else _extract_trailing_unclosed_url(rest)
    )
    return joined_cur, next_tail


def unwrap_bubble_lines(
    merged_lines: Sequence[OCRTextBox],
    bubble_rect: Rect,
    message_area: Rect,
) -> tuple[str, set[int]]:
    """
    Join intra-bubble visual lines (omitting `\\n` across soft-wrapped URL breaks)
    and return `(merged_text, url_tainted_box_ids)` containing `id(box)` for every
    non-empty line with a URL candidate or unwrapped URL continuation.
    """
    tainted: set[int] = set()
    non_empty = [
        (line, line.text.strip()) for line in merged_lines if line.text.strip()
    ]
    if not non_empty:
        return "", tainted

    first_box, first_text = non_empty[0]
    if URL_CANDIDATE_RE.search(first_text):
        tainted.add(id(first_box))
    if len(non_empty) == 1:
        return first_text, tainted

    chunks: list[str] = [first_text]
    prev_box = first_box
    active_url_tail = _extract_trailing_unclosed_url(first_text)

    for cur_box, cur_text in non_empty[1:]:
        if active_url_tail is not None:
            unwrapped = _try_unwrap_url_line(
                active_url_tail,
                chunks[-1],
                prev_box,
                cur_box,
                cur_text,
                bubble_rect,
                message_area,
            )
            if unwrapped is not None:
                tainted.add(id(cur_box))
                joined_cur, active_url_tail = unwrapped
                if chunks[-1] and chunks[-1][-1] in "？．：":
                    chunks[-1] = chunks[-1][:-1] + chunks[-1][-1].translate(
                        _FULLWIDTH_URL_MAP
                    )
                chunks[-1] += joined_cur
                prev_box = cur_box
                continue

        if URL_CANDIDATE_RE.search(cur_text):
            tainted.add(id(cur_box))
        chunks.append(cur_text)
        prev_box = cur_box
        active_url_tail = _extract_trailing_unclosed_url(cur_text)

    return "\n".join(chunks), tainted


def fuse_bubbles_and_ocr_located(
    bubbles: list[DetectedBubble],
    ocr_boxes: list[OCRTextBox],
    message_area: Rect,
    drop_top_clipped: bool = False,
    drop_bottom_clipped: bool = False,
    bottom_clip_max_height: float | None = None,
) -> list[LocatedChatMessage]:
    """
    Assign OCR text lines into detected 2D message bubbles, returning each fused
    message alongside its visual `bubble_rect` and `line_boxes`.
    """
    if not bubbles or not ocr_boxes:
        return []

    candidate_bubbles = bubbles
    if (
        drop_top_clipped
        and candidate_bubbles
        and candidate_bubbles[0].rect.y <= message_area.y + 4.0
        and (
            len(candidate_bubbles) >= 2
            or (
                candidate_bubbles[0].rect.bottom < message_area.bottom - 12.0
                and candidate_bubbles[0].rect.height < message_area.height * 0.72
            )
        )
    ):
        candidate_bubbles = candidate_bubbles[1:]

    max_bottom_drop_h = (
        bottom_clip_max_height
        if bottom_clip_max_height is not None
        else message_area.height * 0.48
    )
    if (
        drop_bottom_clipped
        and candidate_bubbles
        and candidate_bubbles[-1].rect.bottom >= message_area.bottom - 4.0
        and candidate_bubbles[-1].rect.height < max_bottom_drop_h
    ):
        candidate_bubbles = candidate_bubbles[:-1]

    located: list[LocatedChatMessage] = []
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
        text, _ = unwrap_bubble_lines(merged_lines, bubble.rect, message_area)
        if text:
            located.append(
                LocatedChatMessage(
                    sender=bubble.sender,
                    text=text,
                    bubble_rect=bubble.rect,
                    line_boxes=tuple(merged_lines),
                )
            )

    return located


def fuse_bubbles_and_ocr(
    bubbles: list[DetectedBubble],
    ocr_boxes: list[OCRTextBox],
    message_area: Rect,
    drop_top_clipped: bool = False,
    drop_bottom_clipped: bool = False,
    bottom_clip_max_height: float | None = None,
) -> list[ChatMessage]:
    """
    Assign OCR text lines into detected 2D message bubbles so multi-line messages
    and file cards stay grouped as single ChatMessage records while bare canvas
    timestamps and group sender headers are excluded.
    """
    return [
        ChatMessage(sender=item.sender, text=item.text)
        for item in fuse_bubbles_and_ocr_located(
            bubbles=bubbles,
            ocr_boxes=ocr_boxes,
            message_area=message_area,
            drop_top_clipped=drop_top_clipped,
            drop_bottom_clipped=drop_bottom_clipped,
            bottom_clip_max_height=bottom_clip_max_height,
        )
    ]


def _safe_inner_box(
    width: int, height: int, area: Rect
) -> tuple[int, int, int, int] | None:
    """Clamp `area` safely within `(width, height)`, excluding scrollbar margins when wide enough."""
    if width <= 1 or height <= 1:
        return None
    clamped = area.clamp(float(width), float(height))
    if clamped.width <= 1.0 or clamped.height <= 1.0:
        return None
    pad_l = 10 if clamped.width >= 40.0 else 0
    pad_r = 24 if clamped.width >= 40.0 else 0
    pad_y = (
        min(10, max(2, int(clamped.height * 0.12))) if clamped.height >= 20.0 else 0
    )
    x0 = min(width - 1, max(0, int(clamped.x) + pad_l))
    y0 = min(height - 1, max(0, int(clamped.y) + pad_y))
    x1 = min(width, max(x0 + 1, int(clamped.right) - pad_r))
    y1 = min(height, max(y0 + 1, int(clamped.bottom) - pad_y))
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _message_area_signature(image_1x: Image.Image, message_area: Rect) -> bytes:
    """
    Downsampled 1x RGB signature of `message_area` (excluding the right-hand overlay
    scrollbar strip) used to detect when scrolling has reached a boundary and settled.
    """
    box = _safe_inner_box(image_1x.width, image_1x.height, message_area)
    if box is None:
        return b""
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    return rgb.resize((96, 96), Image.Resampling.BILINEAR, box=box).tobytes()


_signatures_match = signatures_match


def _overlap_strip_matches(
    prev_image_1x: Image.Image,
    cur_image_1x: Image.Image,
    message_area: Rect,
    fresh_bottom_y: float,
    shift_dy: int,
) -> bool:
    """
    Verify that `[fresh_bottom_y, message_area.bottom)` in `cur_image_1x` genuinely matches
    the `+shift_dy`-translated strip from `prev_image_1x` before reusing shifted OCR boxes,
    guarding against periodic bubble aliasing or non-linear scroll overshoot.
    """
    if prev_image_1x.size != cur_image_1x.size or shift_dy <= 0:
        return False
    w, h = cur_image_1x.size
    box = _safe_inner_box(w, h, message_area)
    if box is None:
        return False
    x0, _, x1, y_bot = box
    cur_y0 = max(0, int(round(fresh_bottom_y)))
    cur_y1 = min(h, y_bot)
    prev_y0 = cur_y0 - shift_dy
    prev_y1 = cur_y1 - shift_dy
    if cur_y1 - cur_y0 < 40 or prev_y0 < 0 or prev_y1 > h or x1 - x0 < 16:
        return False
    grid_w = max(16, (x1 - x0) // 3)
    grid_h = max(16, (cur_y1 - cur_y0) // 3)
    cur_rgb = (
        cur_image_1x if cur_image_1x.mode == "RGB" else cur_image_1x.convert("RGB")
    )
    prev_rgb = (
        prev_image_1x if prev_image_1x.mode == "RGB" else prev_image_1x.convert("RGB")
    )
    cur_sig = cur_rgb.resize(
        (grid_w, grid_h),
        Image.Resampling.BILINEAR,
        box=(float(x0), float(cur_y0), float(x1), float(cur_y1)),
    ).tobytes()
    for dy_off in (0.0, -0.5, 0.5, -1.0, 1.0):
        p_y0 = float(cur_y0 - shift_dy) + dy_off
        p_y1 = float(cur_y1 - shift_dy) + dy_off
        if p_y0 < 0.0 or p_y1 > float(h):
            continue
        prev_sig = prev_rgb.resize(
            (grid_w, grid_h),
            Image.Resampling.BILINEAR,
            box=(float(x0), p_y0, float(x1), p_y1),
        ).tobytes()
        if signatures_match(
            cur_sig, prev_sig, max_mean_diff=1.2, max_channel_diff=18
        ):
            return True
    return False


def _compute_upward_step_units(message_area: Rect) -> int:
    """
    Convert `_compute_upward_step_px(message_area)` into integer `post_scroll` units via
    floor division (`min_lines=1`) so short 80..110pt viewports and high-gain smooth
    scrolling on 500x444 compact windows never round up past `max_shift`.
    """
    target_px = _compute_upward_step_px(message_area)
    px_per_unit = max(6.0, _wx_ax._CACHED_PX_PER_LINE)
    return max(1, min(72, int(target_px / px_per_unit)))


def _compute_upward_step_px(message_area: Rect) -> float:
    """
    Compute a safe upward target displacement (<= 45% of `message_area.height` and <= 78%
    of `estimate_vertical_shift`'s `max_shift` window) so medium/tall bubbles are never
    double-clipped across consecutive frames and short viewports never overshoot `max_shift`.
    """
    pad_y = profile_vertical_pad(message_area.height)
    n_prof = max(1, int(message_area.height) - 2 * pad_y)
    max_est_shift = float(max(16, max_vertical_shift_for_profile(n_prof, 0.72)))
    desired = min(
        message_area.height * 0.45, max(18.0, message_area.height * 0.44 - 12.0)
    )
    return min(680.0, max_est_shift * 0.78, desired)


def _scroll_down_until_bottom(
    pid: int,
    snapshot: WindowSnapshot,
    message_area: Rect,
    downward_sign: int,
    max_rounds: int = 18,
) -> tuple[WindowSnapshot, Rect]:
    """
    Drive the active chat viewport all the way to the newest messages at the bottom using
    multi-event downward pixel-wheel bursts and verify visual stationary convergence.
    """
    cur_size = snapshot.image_1x.size
    last_sig = _message_area_signature(snapshot.image_1x, message_area)
    moved_any = False
    stable = 0

    for _ in range(max_rounds):
        center = snapshot.rect_to_screen_center(message_area)
        for burst_idx in range(3):
            post_scroll(center, downward_sign * 90)
            if burst_idx < 2:
                time.sleep(0.015)
        time.sleep(0.11)
        main_win = find_main_wechat_window(pid)
        snapshot = capture_window(main_win)
        if snapshot.image_1x.size != cur_size:
            cur_size = snapshot.image_1x.size
            refreshed_layout = detect_main_window_layout(snapshot.image_1x)
            if refreshed_layout.message_area is not None:
                message_area = refreshed_layout.message_area
            last_sig = _message_area_signature(snapshot.image_1x, message_area)
            moved_any = True
            stable = 0
            continue
        sig = _message_area_signature(snapshot.image_1x, message_area)
        if _signatures_match(sig, last_sig):
            stable += 1
            if not moved_any or stable >= 2:
                break
        else:
            moved_any = True
            last_sig = sig
            stable = 0

    return snapshot, message_area


def scroll_to_bottom(pid: int) -> tuple[WindowSnapshot, Rect, int]:
    """
    Calibrate scroll polarity (adapting to Natural Scrolling and tools like Mos/LinearMouse)
    and scroll the active chat history to the bottom (newest messages) using fast 1x pixel
    stabilization instead of repeated OCR passes.
    """
    _, snapshot, layout = get_or_capture_main_window(
        activate_fn=lambda: pid,
        find_window_fn=find_main_wechat_window,
        capture_fn=capture_window,
        layout_fn=detect_main_window_layout,
    )
    if layout.message_area is None:
        raise RuntimeError("Could not detect WeChat chat message area on screen")

    ensure_main_window_frontmost(
        pid, snapshot.window_id, snapshot.bounds, snapshot.title
    )
    was_calibrated = _wx_ax._CACHED_UPWARD_SCROLL_SIGN is not None
    win_info = {
        "window_id": snapshot.window_id,
        "title": snapshot.title,
        "bounds": snapshot.bounds,
    }
    upward_sign = get_upward_scroll_sign(win_info, layout.message_area)
    downward_sign = -upward_sign

    if not was_calibrated:
        main_win = find_main_wechat_window(pid)
        snapshot = capture_window(main_win)

    message_area = layout.message_area
    if snapshot.image_1x.size != layout.window_size:
        layout = detect_main_window_layout(snapshot.image_1x)
        if layout.message_area is None:
            raise RuntimeError("Lost WeChat chat message area after scroll calibration")
        message_area = layout.message_area

    _wx_ax.invalidate_main_window_cache()
    snapshot, message_area = _scroll_down_until_bottom(
        pid, snapshot, message_area, downward_sign, max_rounds=18
    )
    return snapshot, message_area, upward_sign


def _normalize_for_align(text: str) -> str:
    return " ".join(text.split())


def _copy_forwarded_metadata(dst: ChatMessage, src: ChatMessage) -> None:
    if dst.forwarded_messages is None and src.forwarded_messages is not None:
        dst.forwarded_title = src.forwarded_title
        dst.forwarded_messages = src.forwarded_messages
        dst.forwarded_truncated = src.forwarded_truncated
        dst.forwarded_error = src.forwarded_error


def merge_older_messages_with_alignment(
    older_visible: list[ChatMessage],
    accumulated: list[ChatMessage],
) -> tuple[list[ChatMessage], bool, dict[int, int]]:
    """
    Prepend newly revealed older messages onto accumulated history using
    semi-global suffix-to-prefix sequence alignment (`older_visible[i0:]` against
    `accumulated[j0:j1]`), returning `(merged_messages, added, vis_to_merged_idx)`.
    """
    if not older_visible:
        return accumulated, False, {}
    if not accumulated:
        return (
            list(older_visible),
            True,
            {idx: idx for idx in range(len(older_visible))},
        )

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
    parent: list[list[tuple[int, int, bool] | None]] = [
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
                parent[i0][j0] = None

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
                    parent[i + 1][j + 1] = (i, j, True)

            if started and i < m:
                nxt = (score + gap_penalty, i0, j0)
                if _better(nxt, dp[i + 1][j]):
                    dp[i + 1][j] = nxt
                    parent[i + 1][j] = (i, j, False)

            if started and j < p:
                nxt = (score + gap_penalty, i0, j0)
                if _better(nxt, dp[i][j + 1]):
                    dp[i][j + 1] = nxt
                    parent[i][j + 1] = (i, j, False)

    best_end: tuple[float, int, int] | None = None
    best_j1 = 0
    for j1 in range(1, p + 1):
        cand = dp[m][j1]
        if cand is not None and cand[0] >= 2.0 and _better(cand, best_end):
            best_end = cand
            best_j1 = j1

    if best_end is not None:
        _, i0, j0 = best_end
        aligned_pairs: dict[int, int] = {}
        ci, cj = m, best_j1
        while (ci, cj) != (i0, j0):
            step_info = parent[ci][cj]
            if step_info is None:
                break
            pi, pj, is_diag = step_info
            if is_diag and scores[pi][pj] > 0.0:
                aligned_pairs[pi] = pj
            ci, cj = pi, pj

        if j0 > 0:
            head_k = min(i0, j0)
            for r in range(head_k):
                vis_r = i0 - head_k + r
                acc_r = j0 - head_k + r
                if older_visible[vis_r].sender == accumulated[acc_r].sender:
                    _copy_forwarded_metadata(older_visible[vis_r], accumulated[acc_r])

        for vis_i, acc_j in aligned_pairs.items():
            if (
                accumulated[acc_j].forwarded_messages is None
                and len(older_visible[vis_i].text) > len(accumulated[acc_j].text)
            ):
                accumulated[acc_j].text = older_visible[vis_i].text

        if i0 < j0:
            vis_map = dict(aligned_pairs)
            for r in range(i0):
                acc_r = j0 - i0 + r
                if older_visible[r].sender == accumulated[acc_r].sender:
                    vis_map[r] = acc_r
            return accumulated, False, vis_map

        if i0 == j0:
            if j0 > 0 and any(
                len(older_visible[idx].text) > len(accumulated[idx].text)
                or older_visible[idx].sender != accumulated[idx].sender
                for idx in range(j0)
            ):
                merged_eq = older_visible[:i0] + accumulated[j0:]
                vis_map = {idx: idx for idx in range(i0)}
                for vis_i, acc_j in aligned_pairs.items():
                    if acc_j >= j0:
                        vis_map[vis_i] = acc_j
                return merged_eq, True, vis_map
            vis_map = {
                idx: idx
                for idx in range(i0)
                if older_visible[idx].sender == accumulated[idx].sender
            }
            vis_map.update(aligned_pairs)
            return accumulated, False, vis_map

        shift = i0 - j0
        merged = older_visible[:i0] + accumulated[j0:]
        vis_map = {idx: idx for idx in range(i0)}
        for vis_i, acc_j in aligned_pairs.items():
            if acc_j >= j0:
                vis_map[vis_i] = acc_j + shift
        return merged, len(merged) > len(accumulated), vis_map

    return (
        older_visible + accumulated,
        True,
        {idx: idx for idx in range(m)},
    )


def merge_older_messages(
    older_visible: list[ChatMessage],
    accumulated: list[ChatMessage],
) -> tuple[list[ChatMessage], bool]:
    """
    Prepend newly revealed older messages onto accumulated history using
    semi-global suffix-to-prefix sequence alignment (`older_visible[i0:]` against
    `accumulated[j0:j1]`), tolerating isolated mid-screen OCR indels or top-edge
    jitter without deleting real interior messages on repeated short replies.
    """
    merged, added, _ = merge_older_messages_with_alignment(older_visible, accumulated)
    return merged, added


def _stabilize_main_window_after_popup(
    pid: int, pre_bounds: Rect
) -> tuple[dict[str, Any], WindowSnapshot]:
    """
    Re-capture the main WeChat window after closing a `Chat History` popup, waiting
    briefly if a tiling window manager (e.g. AeroSpace) is restoring `pre_bounds`.
    """
    main_win = find_main_wechat_window(pid)
    if main_win["bounds"] != pre_bounds:
        prev_b = main_win["bounds"]

        def _settled() -> dict[str, Any] | None:
            nonlocal prev_b
            cur_w = find_main_wechat_window(pid)
            if cur_w["bounds"] == pre_bounds or cur_w["bounds"] == prev_b:
                return cur_w
            prev_b = cur_w["bounds"]
            return None

        settled_w = poll_until(_settled, timeout=0.36, interval=0.06, sleep_first=True)
        if settled_w is not None:
            main_win = settled_w
    return main_win, capture_window(main_win)


def _collect_recent_messages_raw(
    stop_count: int,
    max_scrolls: int | None = None,
    *,
    expand_forwarded: bool = False,
    page_offset: int = 0,
    page_limit: int | None = None,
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

    upward_lines = _compute_upward_step_units(message_area)
    page_lo = max(0, page_offset)
    page_hi = (page_lo + page_limit) if page_limit is not None else stop_count

    messages: list[ChatMessage] = []
    last_sig: bytes | None = None
    prev_profile: list[Any] | None = None
    cached_image_1x: Image.Image | None = None
    cached_bubbles: list[DetectedBubble] = []
    cached_ocr_boxes: list[OCRTextBox] = []
    cached_message_area: Rect = message_area
    cached_drop_bottom: bool = False
    cached_bottom_clip_max_h: float | None = None
    unchanged_scrolls = 0
    no_new_counter = 0
    empty_moving_scrolls = 0
    scrolls = 0
    snapshot_stale = False
    exhausted = False

    try:
        while True:
            cur_sig = _message_area_signature(snapshot.image_1x, message_area)
            same_frame = _signatures_match(cur_sig, last_sig)
            if same_frame:
                unchanged_scrolls += 1
                cur_profile = prev_profile
            else:
                unchanged_scrolls = 0
                cur_profile = compute_row_profile(snapshot.image_1x, message_area)

            shift_dy = (
                estimate_vertical_shift(
                    prev_profile, cur_profile, max_shift_ratio=0.72
                )
                if (
                    prev_profile is not None
                    and not same_frame
                    and cur_profile is not None
                )
                else 0
            )
            moved_up = shift_dy > 2
            at_top = same_frame and unchanged_scrolls >= 2
            visible_located: list[LocatedChatMessage] = []
            vis_to_msg: dict[int, int] = {}

            if last_sig is None or not same_frame:
                prev_image_1x = cached_image_1x
                prev_bubbles = cached_bubbles
                prev_ocr_boxes = cached_ocr_boxes
                prev_area = cached_message_area
                cached_bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
                if not cached_bubbles:
                    cached_ocr_boxes = []
                elif (
                    shift_dy >= 24
                    and prev_image_1x is not None
                    and prev_ocr_boxes
                    and prev_area == message_area
                ):
                    # Re-OCR newly revealed top content (including <22pt fragments omitted
                    # from prev_bubbles), never slicing through any current or previous
                    # bubble, and verify 1x overlap pixel match before reusing boxes.
                    re_ocr_prev_y = message_area.y + 26.0
                    for pb in prev_bubbles:
                        if pb.rect.y <= message_area.y + 8.0:
                            re_ocr_prev_y = max(re_ocr_prev_y, pb.rect.bottom + 8.0)
                    for pb in prev_bubbles:
                        if pb.rect.y < re_ocr_prev_y < pb.rect.bottom + 4.0:
                            re_ocr_prev_y = pb.rect.bottom + 6.0
                    fresh_bottom_y = min(
                        message_area.bottom, re_ocr_prev_y + float(shift_dy)
                    )
                    for cb in cached_bubbles:
                        if (
                            cb.rect.y <= fresh_bottom_y + 4.0
                            and cb.rect.bottom + 6.0 > fresh_bottom_y
                        ):
                            fresh_bottom_y = min(
                                message_area.bottom, cb.rect.bottom + 6.0
                            )
                    if (
                        message_area.bottom - fresh_bottom_y >= 64.0
                        and _overlap_strip_matches(
                            prev_image_1x,
                            snapshot.image_1x,
                            message_area,
                            fresh_bottom_y,
                            shift_dy,
                        )
                    ):
                        fresh_ocr_bottom = min(
                            message_area.bottom, fresh_bottom_y + 12.0
                        )
                        fresh_region = Rect(
                            message_area.x,
                            message_area.y,
                            message_area.width,
                            fresh_ocr_bottom - message_area.y,
                        )
                        fresh_boxes = [
                            b
                            for b in ocr_region(snapshot, fresh_region)
                            if b.rect.center[1] <= fresh_bottom_y
                        ]
                        reused_boxes = [
                            OCRTextBox(
                                text=b.text,
                                rect=Rect(
                                    b.rect.x,
                                    b.rect.y + float(shift_dy),
                                    b.rect.width,
                                    b.rect.height,
                                ),
                                confidence=b.confidence,
                            )
                            for b in prev_ocr_boxes
                            if fresh_bottom_y
                            < (b.rect.center[1] + float(shift_dy))
                            <= message_area.bottom
                        ]
                        cached_ocr_boxes = fresh_boxes + reused_boxes
                        cached_ocr_boxes.sort(key=lambda b: (b.rect.y, b.rect.x))
                    else:
                        cached_ocr_boxes = ocr_region(snapshot, message_area)
                else:
                    cached_ocr_boxes = ocr_region(snapshot, message_area)

                cached_image_1x = snapshot.image_1x
                cached_message_area = message_area
                cached_drop_bottom = scrolls > 0
                cached_bottom_clip_max_h = (
                    min(
                        message_area.height * 0.48,
                        max(24.0, message_area.height - float(shift_dy) - 14.0),
                    )
                    if shift_dy > 0
                    else message_area.height * 0.48
                )
                visible_located = fuse_bubbles_and_ocr_located(
                    cached_bubbles,
                    cached_ocr_boxes,
                    message_area,
                    drop_top_clipped=not (at_top or max_scrolls == 0),
                    drop_bottom_clipped=cached_drop_bottom,
                    bottom_clip_max_height=cached_bottom_clip_max_h,
                )
                visible = [
                    ChatMessage(sender=item.sender, text=item.text)
                    for item in visible_located
                ]

                messages, added, vis_to_msg = merge_older_messages_with_alignment(
                    visible, messages
                )
                if added:
                    no_new_counter = 0
                    empty_moving_scrolls = 0
                elif moved_up:
                    empty_moving_scrolls += 1
                else:
                    no_new_counter += 1
            elif at_top:
                if cached_image_1x is None or (cached_bubbles and not cached_ocr_boxes):
                    cached_bubbles = detect_message_bubbles(
                        snapshot.image_1x, message_area
                    )
                    cached_ocr_boxes = (
                        ocr_region(snapshot, message_area) if cached_bubbles else []
                    )
                    cached_image_1x = snapshot.image_1x
                    cached_message_area = message_area
                if (
                    cached_bubbles
                    and cached_bubbles[0].rect.y <= cached_message_area.y + 4.0
                ):
                    visible_located = fuse_bubbles_and_ocr_located(
                        cached_bubbles,
                        cached_ocr_boxes,
                        cached_message_area,
                        drop_top_clipped=False,
                        drop_bottom_clipped=cached_drop_bottom,
                        bottom_clip_max_height=cached_bottom_clip_max_h,
                    )
                    visible = [
                        ChatMessage(sender=item.sender, text=item.text)
                        for item in visible_located
                    ]
                    messages, added, vis_to_msg = merge_older_messages_with_alignment(
                        visible, messages
                    )
                else:
                    added = False
                if added:
                    no_new_counter = 0
                    empty_moving_scrolls = 0
                else:
                    no_new_counter += 1

            max_empty_scrolls = max(
                20, int(600.0 / max(12.0, _compute_upward_step_px(message_area)))
            )
            will_exhaust = (
                at_top
                or no_new_counter >= 4
                or empty_moving_scrolls >= max_empty_scrolls
            )
            will_stop = (
                will_exhaust
                or len(messages) >= stop_count
                or (max_scrolls is not None and scrolls >= max_scrolls)
            )

            if expand_forwarded and visible_located and vis_to_msg:
                frame_drifted = False
                drifted_ref_located: list[LocatedChatMessage] | None = None
                pre_popup_img = snapshot.image_1x
                pre_popup_cg = snapshot.cg_image
                pre_popup_area = message_area
                # Record bottom-up duplicate occurrence rank among identical (sender, text)
                # cards on this frame so reflow recovery never confuses duplicate bundles.
                dup_counts: dict[tuple[str, str], int] = {}
                vis_occ_rank: dict[int, int] = {}
                for v_i in range(len(visible_located) - 1, -1, -1):
                    key = (
                        visible_located[v_i].sender,
                        _normalize_for_align(visible_located[v_i].text),
                    )
                    occ = dup_counts.get(key, 0) + 1
                    dup_counts[key] = occ
                    vis_occ_rank[v_i] = occ

                for v_i in range(len(visible_located) - 1, -1, -1):
                    m_i = vis_to_msg.get(v_i)
                    if m_i is None or not (0 <= m_i < len(messages)):
                        continue
                    rev_idx = len(messages) - 1 - m_i
                    if not (page_lo <= rev_idx < page_hi):
                        continue
                    target_msg = messages[m_i]
                    if target_msg.forwarded_messages is not None:
                        continue

                    orig_loc = visible_located[v_i]
                    # Fast pre-check on the pre-popup frame avoids re-OCRing the drifted
                    # window for ordinary text/media messages above an expanded card.
                    if (
                        detect_forwarded_card(
                            orig_loc,
                            pre_popup_img,
                            pre_popup_area,
                            cg_image=pre_popup_cg,
                        )
                        is None
                    ):
                        continue

                    loc_item = orig_loc
                    if frame_drifted:
                        if drifted_ref_located is None:
                            ref_bubbles = detect_message_bubbles(
                                snapshot.image_1x, message_area
                            )
                            ref_boxes = (
                                ocr_region(snapshot, message_area)
                                if ref_bubbles
                                else []
                            )
                            cached_bubbles = ref_bubbles
                            cached_ocr_boxes = ref_boxes
                            cached_image_1x = snapshot.image_1x
                            cached_message_area = message_area
                            drifted_ref_located = fuse_bubbles_and_ocr_located(
                                ref_bubbles,
                                ref_boxes,
                                message_area,
                                drop_bottom_clipped=cached_drop_bottom,
                                bottom_clip_max_height=cached_bottom_clip_max_h,
                            )
                        want_key = (
                            orig_loc.sender,
                            _normalize_for_align(orig_loc.text),
                        )
                        want_occ = vis_occ_rank.get(v_i, 1)
                        seen_occ = 0
                        relocated = None
                        for cand_loc in reversed(drifted_ref_located):
                            if (
                                cand_loc.sender,
                                _normalize_for_align(cand_loc.text),
                            ) == want_key:
                                seen_occ += 1
                                if seen_occ == want_occ:
                                    relocated = cand_loc
                                    break
                        if relocated is None:
                            continue
                        loc_item = relocated

                    card = detect_forwarded_card(
                        loc_item,
                        snapshot.image_1x,
                        message_area,
                        cg_image=snapshot.cg_image,
                    )
                    if card is None:
                        continue

                    pre_bounds = snapshot.bounds
                    exp = expand_forwarded_card(
                        pid, snapshot, message_area, card, upward_sign
                    )
                    target_msg.forwarded_title = exp.title
                    target_msg.forwarded_messages = exp.messages
                    target_msg.forwarded_truncated = exp.truncated
                    target_msg.forwarded_error = exp.error

                    _, snapshot = _stabilize_main_window_after_popup(pid, pre_bounds)
                    if snapshot.image_1x.size != last_window_size:
                        layout = detect_main_window_layout(snapshot.image_1x)
                        last_window_size = snapshot.image_1x.size
                        if layout.message_area is not None:
                            message_area = layout.message_area
                            upward_lines = _compute_upward_step_units(message_area)
                    center = snapshot.rect_to_screen_center(message_area)
                    post_sig = _message_area_signature(snapshot.image_1x, message_area)
                    if not _signatures_match(post_sig, cur_sig):
                        frame_drifted = True
                        drifted_ref_located = None
                        cur_sig = post_sig
                        cur_profile = compute_row_profile(
                            snapshot.image_1x, message_area
                        )
                        cached_image_1x = None
                        cached_ocr_boxes = []

            if will_exhaust:
                exhausted = True
                break
            if len(messages) >= stop_count:
                break
            if max_scrolls is not None and scrolls >= max_scrolls:
                break

            last_sig = cur_sig
            prev_profile = cur_profile

            snapshot_stale = True
            post_scroll(center, upward_sign * upward_lines)
            time.sleep(0.18)
            scrolls += 1

            main_win = find_main_wechat_window(pid)
            snapshot = capture_window(main_win)
            snapshot_stale = False
            if snapshot.image_1x.size != last_window_size:
                layout = detect_main_window_layout(snapshot.image_1x)
                last_window_size = snapshot.image_1x.size
                if layout.message_area is not None:
                    message_area = layout.message_area
                    upward_lines = _compute_upward_step_units(message_area)
            center = snapshot.rect_to_screen_center(message_area)
    finally:
        if scrolls > 0:
            try:
                if snapshot_stale:
                    main_win = find_main_wechat_window(pid)
                    snapshot = capture_window(main_win)
                    if snapshot.image_1x.size != last_window_size:
                        layout = detect_main_window_layout(snapshot.image_1x)
                        if layout.message_area is not None:
                            message_area = layout.message_area
                _scroll_down_until_bottom(
                    pid,
                    snapshot,
                    message_area,
                    -upward_sign,
                    max_rounds=max(18, scrolls + 4),
                )
            except Exception as exc:
                logger.warning(
                    "Best-effort bottom viewport restore failed after upward scan: %s",
                    exc,
                )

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
    expand_forwarded: bool = True,
) -> dict[str, Any]:
    """
    Fetch a paginated slice of chat messages from the currently open WeChat chat
    without duplicating messages across consecutive `offset` pages, optionally
    expanding forwarded multi-message (`Chat History` / `聊天记录`) cards in the
    returned `[offset, offset + limit)` page.
    """
    if limit <= 0:
        raise ValueError("limit must be >= 1")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    stop_count = offset + limit + 1
    raw_messages, exhausted = _collect_recent_messages_raw(
        stop_count=stop_count,
        max_scrolls=max_scrolls,
        expand_forwarded=expand_forwarded,
        page_offset=offset,
        page_limit=limit,
    )
    page_info = slice_messages_page(
        raw_messages=raw_messages,
        exhausted=exhausted,
        limit=limit,
        offset=offset,
    )
    logger.info(
        "Fetched page of %d messages (limit=%d, offset=%d, expand_forwarded=%s, has_more=%s)",
        page_info["returned_count"],
        limit,
        offset,
        expand_forwarded,
        page_info["has_more"],
    )
    return page_info
