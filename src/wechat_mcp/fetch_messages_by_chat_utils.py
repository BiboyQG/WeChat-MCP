from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
import inspect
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
from .operation_monitor import (
    OperationCancelledError,
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from .wechat_input import target_window_context
from .voice_transcription_utils import (
    VoiceState,
    format_voice_placeholder,
    group_bubbles_with_voice_transcripts,
    is_top_clipped_orphan_subbubble,
    transcribe_voice_bubble,
)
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
    sender_name: str | None = None
    is_voice: bool = False
    voice_duration_sec: int | None = None
    voice_transcribed: bool = False
    voice_error: str | None = None
    time: str | None = field(default=None, compare=False)
    _time_gap_px: float | None = field(default=None, compare=False, repr=False)
    _english_refined: bool = field(default=True, compare=False, repr=False)
    _voice_text_authoritative: bool = field(default=False, compare=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sender": self.sender,
        }
        if self.sender == "OTHER" and self.sender_name:
            payload["sender_name"] = self.sender_name
        if self.time is not None:
            payload["time"] = self.time
        payload["text"] = self.text
        if self.is_voice:
            payload["is_voice"] = True
            if self.voice_duration_sec is not None:
                payload["voice_duration_sec"] = self.voice_duration_sec
            payload["voice_transcribed"] = self.voice_transcribed
            if self.voice_error is not None and not self.voice_transcribed:
                payload["voice_error"] = self.voice_error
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
    """Bounding box, inferred sender, and group header-avatar state of a visual bubble."""

    rect: Rect
    sender: SenderLabel
    has_header_avatar: bool | None = None


@dataclass(frozen=True)
class LocatedChatMessage:
    """Fused chat message paired with its 2D bubble bounds and merged line boxes."""

    sender: SenderLabel
    text: str
    bubble_rect: Rect
    line_boxes: tuple[OCRTextBox, ...]
    sender_name: str | None = None
    is_voice: bool = False
    voice_duration_sec: int | None = None
    voice_transcribed: bool = False
    voice_error: str | None = None
    voice_state: VoiceState | None = None
    voice_bar_rect: Rect | None = None
    transcript_rect: Rect | None = None
    time: str | None = None
    time_gap_px: float | None = None

    def to_chat_message(self) -> ChatMessage:
        return ChatMessage(
            sender=self.sender,
            text=self.text,
            sender_name=self.sender_name,
            is_voice=self.is_voice,
            voice_duration_sec=self.voice_duration_sec,
            voice_transcribed=self.voice_transcribed,
            voice_error=self.voice_error,
            time=self.time,
            _time_gap_px=self.time_gap_px,
        )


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


def _detect_other_header_avatar(
    px: Any,
    bg_rgb: tuple[int, int, int],
    by0: int,
    area_left: int,
    lane_left: int,
    y_top: int,
    y_bot: int,
) -> bool | None:
    """
    Distinguish group bubbles with a visible sender nickname header (where the 36pt
    left avatar aligns with the nickname row `~14..22pt` above `by0`, covers
    `[by0 + 2, by0 + 12]`, and ends before `by0 + 23`) from 1:1 or hidden-nickname
    group bubbles (where the 36pt left avatar starts at `by0` and fills `[by0 + 23, by0 + 35]`).
    """
    av_x0 = max(0, area_left + 14)
    av_x1 = max(0, min(lane_left - 2, area_left + 50))
    if av_x1 - av_x0 < 6:
        return None

    u_y0 = max(y_top, by0 - 19)
    u_y1 = by0 - 9
    d_upper = (
        _avatar_slot_density(px, bg_rgb, av_x0, av_x1, u_y0, u_y1)
        if (u_y1 - u_y0) >= 6
        else None
    )

    ja_y0 = max(y_top, by0 - 9)
    ja_y1 = by0 - 2
    d_just_above = (
        _avatar_slot_density(px, bg_rgb, av_x0, av_x1, ja_y0, ja_y1)
        if (ja_y1 - ja_y0) >= 6
        else None
    )

    mid_y0 = max(y_top, by0 + 2)
    mid_y1 = min(y_bot, by0 + 12)
    d_mid = (
        _avatar_slot_density(px, bg_rgb, av_x0, av_x1, mid_y0, mid_y1)
        if (mid_y1 - mid_y0) >= 6
        else None
    )

    lo_y0 = by0 + 23
    lo_y1 = min(y_bot, by0 + 35)
    d_lower = (
        _avatar_slot_density(px, bg_rgb, av_x0, av_x1, lo_y0, lo_y1)
        if (lo_y1 - lo_y0) >= 6
        else None
    )

    upper_ok = (d_upper is not None and d_upper >= 0.10) or (
        u_y0 == y_top and d_upper is None and d_lower is not None
    )
    if (
        upper_ok
        and d_just_above is not None
        and d_just_above >= 0.10
        and d_mid is not None
        and d_mid >= 0.10
        and (d_lower is None or d_lower < 0.10)
    ):
        return True
    if (
        d_just_above is not None
        and d_just_above < 0.06
        and d_lower is not None
        and d_lower >= 0.10
    ):
        return False
    return None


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
        if sender != "OTHER":
            has_header_avatar = None
        elif bubbles and (by0 - int(bubbles[-1].rect.bottom)) <= 14:
            # A sub-pill (e.g. >=22pt quote attachment) within 14pt below the previous
            # bubble has no room for a sender header row above it; inherit False only
            # when the parent OTHER bubble already proved non-header avatar alignment.
            has_header_avatar = (
                False
                if (
                    bubbles[-1].sender == "OTHER"
                    and bubbles[-1].has_header_avatar is False
                )
                else None
            )
        else:
            has_header_avatar = _detect_other_header_avatar(
                px,
                (bg_r, bg_g, bg_b),
                by0,
                int(clamped.x),
                lane_left,
                y_top,
                y_bot,
            )
        bubbles.append(
            DetectedBubble(
                rect=Rect(float(bx0), float(by0), float(bw), float(bh)),
                sender=sender,
                has_header_avatar=has_header_avatar,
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


_PURE_PUNCT_DIVIDER_RE = re.compile(
    r"^[-─—_=~·•.…,，。:：;；/\\|+*#()（）\[\]【】<>《》\"'`\s]+$"
)

_CHAT_CLOCK_PATTERN = (
    r"(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?"
    r"\d{1,2}[:：]\d{2}(?:[:：]\d{2})?(?:\s*[AP]\.?M\.?)?"
)

_CHAT_TIMESTAMP_RE = re.compile(
    r"^[-─—~\s]*(?:"
    rf"(?:\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}(?:[-/.]\d{{2,4}})?)\s+{_CHAT_CLOCK_PATTERN}"
    rf"|(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{{1,2}}(?:,?\s*\d{{4}})?,?\s+){_CHAT_CLOCK_PATTERN}"
    rf"|(?:Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s*{_CHAT_CLOCK_PATTERN}"
    rf"|(?:(?:\d{{2,4}}年)?\d{{1,2}}月\d{{1,2}}日|今天|昨天|前天|(?:星期|周|週)[一二三四五六日天])\s*{_CHAT_CLOCK_PATTERN}"
    r"|(?:(?:\d{4}[-/.])?(?:1[0-2]|0?[1-9])[-/.](?:3[01]|[12]\d|0?[1-9]))(?:[01]\d|2[0-3])[:：][0-5]\d(?:[:：][0-5]\d)?(?:\s*[AP]\.?M\.?)?"
    rf"|{_CHAT_CLOCK_PATTERN}"
    r"|\d{4}[-/.]\d{1,2}[-/.]\d{1,2}"
    r"|\d{4}年\d{1,2}月\d{1,2}日"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},\s*\d{4}"
    r"|(?:Today|Yesterday|今天|昨天|前天)"
    r")[-─—~\s]*$",
    re.IGNORECASE,
)

_SYSTEM_NOTICE_RE = re.compile(
    r"(?:"
    r"^[-─—~\s]*(?:below\s+are\s+new\s+messages|以下[是为]新消息|以上[是为]历史消息|以上是打招呼的内容)[-─—~\s]*$"
    r"|(?:recalled\s+a\s+message|撤回了?一条消息)"
    r"|(?:invited\s+.+\s+to\s+(?:the\s+)?group\s+chat|joined\s+(?:the\s+)?group\s+chat"
    r"|shared\s+(?:the\s+)?group\s+qr\s+code|removed\s+.+\s+from\s+(?:the\s+)?group\s+chat"
    r"|changed\s+(?:the\s+)?group\s+name\s+to|is\s+now\s+(?:the\s+)?group\s+owner"
    r"|enabled\s+group\s+(?:chat\s+)?invitation\s+confirmation)"
    r"|(?:邀请.+加入(?:了)?群聊|通过扫描.+二维码加入(?:了)?群聊|通过.+分享的二维码加入(?:了)?群聊"
    r"|将.+移出了群聊|被.+移出了群聊|退出(?:了)?群聊|修改群名为|已成为新群主|开启了群聊邀请确认)"
    r"|(?:拍了拍|tickled\s+\S)"
    r"|(?:领取了.+的?红包|claimed\s+.+red\s+packet)"
    r"|(?:你已添加了.+现在可以开始聊天|you\s+have\s+added\s+.+as\s+your\s+(?:wechat|weixin)\s+contact|开启了朋友验证)"
    r"|^(?:re-edit|重新编辑|convert\s+to\s+text|audio\s+to\s+text|hide\s+text|collapse"
    r"|转文字|轉文字|轉成文字|语音转文字|語音轉文字|转换失败|收起|收起文字|折疊|折疊文字"
    r"|translated\s+by\s+(?:wechat|weixin)|由\s*(?:微信|wechat)\s*(?:提供翻译支持|翻译提供|翻译|提供翻譯支援))$"
    r")",
    re.IGNORECASE,
)


_GLUED_DATE_CLOCK_RE = re.compile(
    r"^((?:\d{4}[-/.])?(?:1[0-2]|0?[1-9])[-/.](?:3[01]|[12]\d|0?[1-9]))"
    r"((?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:\s*[AP]\.?M\.?)?)$",
    re.IGNORECASE,
)

_GLUED_WORD_CLOCK_RE = re.compile(
    r"^((?:Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
    r"|Mon|Tue|Wed|Thu|Fri|Sat|Sun"
    r"|(?:\d{2,4}年)?\d{1,2}月\d{1,2}日|今天|昨天|前天|(?:星期|周|週)[一二三四五六日天]))"
    r"((?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?\d{1,2}:\d{2}.*)$",
    re.IGNORECASE,
)


def _normalize_canvas_timestamp(raw: str) -> str | None:
    """Normalize a centered WeChat canvas timestamp divider, or return None if not a timestamp."""
    cleaned = " ".join(raw.strip().strip("-─—~").split())
    if not cleaned or len(cleaned) > 48:
        return None
    if not _CHAT_TIMESTAMP_RE.match(cleaned):
        return None
    cleaned = re.sub(r"(?<=\d)：(?=\d)", ":", cleaned)
    m_glued = _GLUED_DATE_CLOCK_RE.match(cleaned)
    if m_glued is not None:
        cleaned = f"{m_glued.group(1)} {m_glued.group(2)}"
    else:
        m_word = _GLUED_WORD_CLOCK_RE.match(cleaned)
        if m_word is not None:
            cleaned = f"{m_word.group(1)} {m_word.group(2)}"
    return cleaned


def _extract_canvas_timestamps(
    ocr_boxes: Sequence[OCRTextBox],
    bubble_owned_ids: set[int],
    message_area: Rect,
    *,
    drop_top_clipped: bool,
) -> list[tuple[Rect, str]]:
    """
    Extract horizontally centered bare timestamp dividers from `message_area`,
    ordered top-to-bottom for O(log N) / linear nearest-preceding divider lookup.
    """
    if not ocr_boxes:
        return []
    candidates = [
        box
        for box in ocr_boxes
        if id(box) not in bubble_owned_ids
        and box.text
        and box.text.strip()
        and box.rect.x >= message_area.x + 6.0
        and box.rect.right <= message_area.right - 6.0
        and box.rect.y >= message_area.y - 1.0
        and box.rect.bottom <= message_area.bottom + 1.0
    ]
    if not candidates:
        return []
    merged = _cluster_and_merge_lines(candidates, cy_tolerance=5.0, max_gap=32.0)
    mid_x = message_area.center[0]
    max_center_dx = min(90.0, max(30.0, message_area.width * 0.16))
    out: list[tuple[Rect, str]] = []
    for ln in merged:
        if not (5.0 <= ln.rect.height <= 26.0):
            continue
        if drop_top_clipped and ln.rect.y <= message_area.y + 1.5 and ln.rect.height < 8.0:
            continue
        if abs(ln.rect.center[0] - mid_x) > max_center_dx:
            continue
        norm_ts = _normalize_canvas_timestamp(ln.text)
        if norm_ts is not None:
            out.append((ln.rect, norm_ts))
    out.sort(key=lambda item: (item[0].center[1], item[0].x))
    return out


def _match_bubble_canvas_timestamp(
    bubble_rect: Rect,
    canvas_timestamps: Sequence[tuple[Rect, str]],
) -> tuple[str | None, float | None]:
    """Return `(timestamp_text, vertical_gap_px)` for the nearest canvas divider above `bubble_rect`."""
    matched_time: str | None = None
    matched_gap: float | None = None
    for ts_rect, ts_text in canvas_timestamps:
        if ts_rect.center[1] <= bubble_rect.y + 4.0 and ts_rect.y < bubble_rect.y + 1.0:
            matched_time = ts_text
            matched_gap = max(0.0, bubble_rect.y - ts_rect.bottom)
        else:
            break
    return matched_time, matched_gap


def _is_non_nickname_canvas_label(text: str) -> bool:
    """Return True if `text` is a canvas timestamp, divider, system notice, or bubble footer."""
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > 64:
        return True
    if _PURE_PUNCT_DIVIDER_RE.match(cleaned):
        return True
    if _CHAT_TIMESTAMP_RE.match(cleaned):
        return True
    if _SYSTEM_NOTICE_RE.search(cleaned):
        return True
    return False


def _match_other_bubble_sender_name(
    bubble: DetectedBubble,
    prev_bubble_rect: Rect | None,
    bare_lines: Sequence[OCRTextBox],
    message_area: Rect,
    *,
    drop_top_clipped: bool,
    any_header_avatar_true: bool,
    all_known_header_avatar_false: bool,
) -> str | None:
    """
    Associate the secondary-gray group sender nickname directly above an `OTHER`
    bubble without extra OCR, rejecting 1:1 chats, hidden group nicknames, centered
    timestamps/notices, and `<22pt` bottom attachments of the preceding bubble.
    """
    if bubble.sender != "OTHER" or bubble.has_header_avatar is False:
        return None
    if prev_bubble_rect is not None and (bubble.rect.y - prev_bubble_rect.bottom) <= 14.0:
        return None
    if bubble.has_header_avatar is None and all_known_header_avatar_false:
        return None
    if not bare_lines:
        return None

    band_candidates: list[OCRTextBox] = []
    for ln in bare_lines:
        if not (6.0 <= ln.rect.height <= 22.0):
            continue
        if ln.rect.y < message_area.y - 1.0:
            continue
        v_gap = bubble.rect.y - ln.rect.bottom
        top_span = bubble.rect.y - ln.rect.y
        if not (-2.0 <= v_gap <= 14.0 and 4.0 <= top_span <= 32.0):
            continue
        if prev_bubble_rect is not None:
            gap_from_prev = ln.rect.y - prev_bubble_rect.bottom
            if gap_from_prev < 4.0 or v_gap >= gap_from_prev + 2.0:
                continue
        band_candidates.append(ln)

    if not band_candidates:
        return None

    lowest = max(band_candidates, key=lambda item: item.rect.bottom)
    row_candidates = sorted(
        (
            item
            for item in band_candidates
            if abs(item.rect.center[1] - lowest.rect.center[1]) <= 5.0
        ),
        key=lambda item: item.rect.x,
    )
    row_ids = {id(item) for item in row_candidates}
    cand = row_candidates[0]
    if drop_top_clipped and cand.rect.y <= message_area.y + 2.0:
        return None
    if (
        not drop_top_clipped
        and cand.rect.y <= message_area.y + 1.0
        and cand.rect.height < 8.0
    ):
        return None

    dx_left = cand.rect.x - bubble.rect.x
    mid_x = message_area.center[0]
    if bubble.has_header_avatar is True:
        if not (-10.0 <= dx_left <= 24.0):
            return None
    else:
        max_dx = (
            24.0
            if (
                any_header_avatar_true
                and abs(cand.rect.center[0] - mid_x) > max(14.0, dx_left * 0.9)
            )
            else 14.0
        )
        if not (-10.0 <= dx_left <= max_dx):
            return None
        if (
            not any_header_avatar_true
            and abs(cand.rect.center[0] - mid_x) <= 12.0
            and (dx_left > 4.0 or message_area.width <= 320.0)
        ):
            return None
        if abs(cand.rect.center[0] - mid_x) <= 14.0 and any(
            id(other) not in row_ids
            and -1.0 <= (cand.rect.y - other.rect.bottom) <= 10.0
            and abs(other.rect.center[0] - mid_x) <= 14.0
            for other in bare_lines
        ):
            return None

    cleaned = " ".join(cand.text.strip().split())
    if _is_non_nickname_canvas_label(cleaned):
        return None
    return cleaned


def fuse_bubbles_and_ocr_located(
    bubbles: list[DetectedBubble],
    ocr_boxes: list[OCRTextBox],
    message_area: Rect,
    drop_top_clipped: bool = False,
    drop_bottom_clipped: bool = False,
    bottom_clip_max_height: float | None = None,
    *,
    image_1x: Image.Image | None = None,
    cg_image: Any = None,
    include_timestamps: bool = False,
) -> list[LocatedChatMessage]:
    """
    Assign OCR text lines into detected 2D message bubbles, returning each fused
    message alongside its visual `bubble_rect`, `line_boxes`, group `sender_name`,
    and (when `image_1x` is provided) composite voice bar + transcript sub-bubble state.
    """
    if not bubbles or (not ocr_boxes and image_1x is None):
        return []

    full_padded = [
        Rect(b.rect.x - 4.0, b.rect.y, b.rect.width + 8.0, b.rect.height + 2.0)
        for b in bubbles
    ]
    bubble_owned_ids: set[int] = set()
    inside_by_idx: list[list[OCRTextBox]] = [[] for _ in bubbles]
    for box in ocr_boxes:
        cx, cy = box.rect.center
        for b_idx, padded in enumerate(full_padded):
            if padded.contains_point(cx, cy):
                inside_by_idx[b_idx].append(box)
                bubble_owned_ids.add(id(box))
                break

    avatar_gutter = min(58, max(40, (int(message_area.width) - 44) // 2))
    lane_left = message_area.x + float(avatar_gutter)
    bare_candidates = [
        box
        for box in ocr_boxes
        if id(box) not in bubble_owned_ids
        and box.text
        and box.text.strip()
        and box.rect.center[0] >= lane_left
        and box.rect.x >= lane_left - 4.0
        and box.rect.right <= message_area.right - 12.0
    ]
    bare_lines = (
        _cluster_and_merge_lines(bare_candidates, cy_tolerance=5.0, max_gap=48.0)
        if bare_candidates
        else []
    )
    canvas_timestamps = (
        _extract_canvas_timestamps(
            ocr_boxes,
            bubble_owned_ids,
            message_area,
            drop_top_clipped=drop_top_clipped,
        )
        if include_timestamps
        else []
    )
    other_avatar_flags = [
        b.has_header_avatar
        for b in bubbles
        if b.sender == "OTHER" and b.has_header_avatar is not None
    ]
    any_header_avatar_true = any(flag is True for flag in other_avatar_flags)
    all_known_header_avatar_false = bool(other_avatar_flags) and all(
        flag is False for flag in other_avatar_flags
    )
    max_bottom_drop_h = (
        bottom_clip_max_height
        if bottom_clip_max_height is not None
        else message_area.height * 0.48
    )

    if image_1x is None:
        start_idx = 0
        end_idx = len(bubbles)
        if (
            drop_top_clipped
            and start_idx < end_idx
            and bubbles[start_idx].rect.y <= message_area.y + 4.0
            and (
                (end_idx - start_idx) >= 2
                or (
                    bubbles[start_idx].rect.bottom < message_area.bottom - 12.0
                    and bubbles[start_idx].rect.height < message_area.height * 0.72
                )
            )
        ):
            start_idx += 1

        if (
            drop_bottom_clipped
            and start_idx < end_idx
            and bubbles[end_idx - 1].rect.bottom >= message_area.bottom - 4.0
            and bubbles[end_idx - 1].rect.height < max_bottom_drop_h
        ):
            end_idx -= 1

        located_fast: list[LocatedChatMessage] = []
        for b_idx in range(start_idx, end_idx):
            bubble = bubbles[b_idx]
            inside = inside_by_idx[b_idx]
            if not inside:
                continue

            merged_lines = _cluster_and_merge_lines(
                inside, cy_tolerance=7.0, max_gap=max(24.0, bubble.rect.width)
            )
            text, _ = unwrap_bubble_lines(merged_lines, bubble.rect, message_area)
            if text:
                prev_rect = bubbles[b_idx - 1].rect if b_idx > 0 else None
                sender_name = _match_other_bubble_sender_name(
                    bubble,
                    prev_rect,
                    bare_lines,
                    message_area,
                    drop_top_clipped=drop_top_clipped,
                    any_header_avatar_true=any_header_avatar_true,
                    all_known_header_avatar_false=all_known_header_avatar_false,
                )
                msg_time, msg_time_gap = (
                    _match_bubble_canvas_timestamp(bubble.rect, canvas_timestamps)
                    if canvas_timestamps
                    else (None, None)
                )
                located_fast.append(
                    LocatedChatMessage(
                        sender=bubble.sender,
                        text=text,
                        bubble_rect=bubble.rect,
                        line_boxes=tuple(merged_lines),
                        sender_name=sender_name,
                        time=msg_time,
                        time_gap_px=msg_time_gap,
                    )
                )
        return located_fast

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    bg_rgb = estimate_canvas_background(rgb, message_area)
    groups = group_bubbles_with_voice_transcripts(
        rgb,
        bg_rgb,
        bubbles,
        inside_by_idx,
        ocr_boxes,
        message_area,
        unwrap_bubble_lines,
        cg_image=cg_image,
    )
    if not groups:
        return []

    g_start = 0
    g_end = len(groups)
    if drop_top_clipped and g_start < g_end:
        if groups[g_start].union_rect.y <= message_area.y + 4.0 and (
            (g_end - g_start) >= 2
            or (
                groups[g_start].union_rect.bottom < message_area.bottom - 12.0
                and groups[g_start].union_rect.height < message_area.height * 0.72
            )
        ):
            g_start += 1

        px = rgb.load()
        if px is not None and g_start < g_end and (g_end - g_start) >= 2:
            clamped_ma = message_area.clamp(float(rgb.width), float(rgb.height))
            av_gut = min(58, max(40, (int(clamped_ma.width) - 44) // 2))
            lane_l = max(0, int(clamped_ma.x) + av_gut)
            lane_r = min(rgb.width, int(clamped_ma.right) - av_gut)
            y_t = max(0, int(clamped_ma.y) + 1)
            y_b = min(rgb.height, int(clamped_ma.bottom) - 1)
            while (
                g_start < g_end
                and (g_end - g_start) >= 2
                and is_top_clipped_orphan_subbubble(
                    rgb,
                    px,
                    bg_rgb,
                    groups[g_start],
                    bubbles,
                    bare_lines,
                    message_area,
                    clamped_ma,
                    lane_l,
                    lane_r,
                    y_t,
                    y_b,
                )
            ):
                g_start += 1

    if drop_bottom_clipped and g_start < g_end:
        last_g = groups[g_end - 1]
        if (
            last_g.union_rect.bottom >= message_area.bottom - 4.0
            and last_g.union_rect.height < max_bottom_drop_h
        ):
            g_end -= 1
        elif (
            last_g.is_voice
            and last_g.transcript_rect is None
            and (g_end - g_start) >= 2
            and last_g.voice_bar_rect is not None
            and last_g.voice_bar_rect.bottom >= message_area.bottom - 30.0
        ):
            g_end -= 1

    located: list[LocatedChatMessage] = []
    for g_idx in range(g_start, g_end):
        grp = groups[g_idx]
        primary_bubble = bubbles[grp.primary_index]
        prev_rect = groups[g_idx - 1].union_rect if g_idx > 0 else None
        sender_name = _match_other_bubble_sender_name(
            primary_bubble,
            prev_rect,
            bare_lines,
            message_area,
            drop_top_clipped=drop_top_clipped,
            any_header_avatar_true=any_header_avatar_true,
            all_known_header_avatar_false=all_known_header_avatar_false,
        )
        msg_time, msg_time_gap = (
            _match_bubble_canvas_timestamp(primary_bubble.rect, canvas_timestamps)
            if canvas_timestamps
            else (None, None)
        )

        if grp.is_voice:
            located.append(
                LocatedChatMessage(
                    sender=grp.sender,
                    text=grp.voice_text or format_voice_placeholder(grp.voice_duration_sec),
                    bubble_rect=grp.union_rect,
                    line_boxes=grp.inside_boxes,
                    sender_name=sender_name,
                    is_voice=True,
                    voice_duration_sec=grp.voice_duration_sec,
                    voice_transcribed=grp.voice_transcribed,
                    voice_error=grp.voice_error,
                    voice_state=grp.voice_state,
                    voice_bar_rect=grp.voice_bar_rect,
                    transcript_rect=grp.transcript_rect,
                    time=msg_time,
                    time_gap_px=msg_time_gap,
                )
            )
            continue

        if not grp.inside_boxes:
            continue
        merged_lines = _cluster_and_merge_lines(
            list(grp.inside_boxes),
            cy_tolerance=7.0,
            max_gap=max(24.0, primary_bubble.rect.width),
        )
        text, _ = unwrap_bubble_lines(merged_lines, primary_bubble.rect, message_area)
        if text:
            located.append(
                LocatedChatMessage(
                    sender=primary_bubble.sender,
                    text=text,
                    bubble_rect=primary_bubble.rect,
                    line_boxes=tuple(merged_lines),
                    sender_name=sender_name,
                    time=msg_time,
                    time_gap_px=msg_time_gap,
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
    *,
    image_1x: Image.Image | None = None,
    cg_image: Any = None,
    include_timestamps: bool = False,
) -> list[ChatMessage]:
    """
    Assign OCR text lines into detected 2D message bubbles so multi-line messages,
    file cards, and voice messages stay grouped as single ChatMessage records while
    bare canvas timestamps are excluded (or attributed to `time` when
    `include_timestamps=True`) and group sender headers attach to `sender_name`.
    """
    return [
        item.to_chat_message()
        for item in fuse_bubbles_and_ocr_located(
            bubbles=bubbles,
            ocr_boxes=ocr_boxes,
            message_area=message_area,
            drop_top_clipped=drop_top_clipped,
            drop_bottom_clipped=drop_bottom_clipped,
            bottom_clip_max_height=bottom_clip_max_height,
            image_1x=image_1x,
            cg_image=cg_image,
            include_timestamps=include_timestamps,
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
    *,
    min_confirm_rounds: int = 1,
    target_bottom_sig: bytes | None = None,
) -> tuple[WindowSnapshot, Rect]:
    """
    Drive the active chat viewport all the way to the newest messages at the bottom using
    multi-event downward pixel-wheel bursts and verify visual stationary convergence.
    """
    cur_size = snapshot.image_1x.size
    last_sig = _message_area_signature(snapshot.image_1x, message_area)
    if target_bottom_sig is not None and _signatures_match(last_sig, target_bottom_sig):
        return snapshot, message_area
    moved_any = False
    stable = 0
    initial_confirm = max(1, int(min_confirm_rounds))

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
        if target_bottom_sig is not None and _signatures_match(sig, target_bottom_sig):
            break
        if _signatures_match(sig, last_sig):
            stable += 1
            if stable >= (2 if moved_any else initial_confirm):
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
        def _poll_ready_layout() -> tuple[WindowSnapshot, Any] | None:
            main_win = find_main_wechat_window(pid)
            snap = capture_window(main_win)
            lay = detect_main_window_layout(snap.image_1x)
            if lay.message_area is not None:
                return snap, lay
            return None

        recovered = poll_until(
            _poll_ready_layout, timeout=0.6, interval=0.12, sleep_first=True
        )
        if recovered is not None:
            snapshot, layout = recovered
            _wx_ax.invalidate_main_window_cache()
    if layout.message_area is None:
        raise RuntimeError("Could not detect WeChat chat message area on screen")

    ensure_main_window_frontmost(
        pid, snapshot.window_id, snapshot.bounds, snapshot.title
    )
    with target_window_context(pid, snapshot.window_id):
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
                raise RuntimeError(
                    "Lost WeChat chat message area after scroll calibration"
                )
            message_area = layout.message_area

        _wx_ax.invalidate_main_window_cache()
        snapshot, message_area = _scroll_down_until_bottom(
            pid, snapshot, message_area, downward_sign, max_rounds=18
        )
    return snapshot, message_area, upward_sign


_ALIGN_PUNCT_RE = re.compile(r"[\s,，.。!！?？;；:：、\"”'’()（）\[\]【】—\-…]+")


def _normalize_for_align(text: str) -> str:
    return " ".join(text.split())


def _strip_align_punct(text: str) -> str:
    return _ALIGN_PUNCT_RE.sub("", text).casefold()


def _voice_durations_compatible(dur_a: int | None, dur_b: int | None) -> bool:
    return dur_a is None or dur_b is None or dur_a == dur_b


def _copy_forwarded_metadata(dst: ChatMessage, src: ChatMessage) -> None:
    if dst.forwarded_messages is None and src.forwarded_messages is not None:
        dst.forwarded_title = src.forwarded_title
        dst.forwarded_messages = src.forwarded_messages
        dst.forwarded_truncated = src.forwarded_truncated
        dst.forwarded_error = src.forwarded_error


def _merge_voice_metadata(
    dst: ChatMessage,
    src: ChatMessage,
    *,
    allow_orphan_upgrade: bool = False,
) -> None:
    """
    Monotonically merge voice transcription state from `src` onto `dst`:
    never overwrite a transcribed body (even 1-char `'好'`) with an untranscribed
    placeholder (`'[Voice 18\"]'`), and prefer lossless `Copy` (`_voice_text_authoritative`)
    over viewport-clipped OCR.
    """
    if dst.is_voice and src.is_voice:
        if not _voice_durations_compatible(dst.voice_duration_sec, src.voice_duration_sec):
            return
        if dst.voice_duration_sec is None and src.voice_duration_sec is not None:
            dst.voice_duration_sec = src.voice_duration_sec
        if src.voice_transcribed and not dst.voice_transcribed:
            dst.voice_transcribed = True
            dst.text = src.text
            dst._voice_text_authoritative = src._voice_text_authoritative
            dst.voice_error = None
        elif src.voice_transcribed and dst.voice_transcribed:
            if src._voice_text_authoritative and not dst._voice_text_authoritative:
                dst.text = src.text
                dst._voice_text_authoritative = True
            elif (
                src._voice_text_authoritative == dst._voice_text_authoritative
                and len(src.text) > len(dst.text)
            ):
                dst.text = src.text
        elif not dst.voice_transcribed and not src.voice_transcribed:
            if dst.voice_duration_sec is not None:
                dst.text = format_voice_placeholder(dst.voice_duration_sec)
            if dst.voice_error is None and src.voice_error is not None:
                dst.voice_error = src.voice_error
    elif allow_orphan_upgrade and src.is_voice and not dst.is_voice:
        dst.sender = src.sender
        if src.sender == "OTHER" and src.sender_name and not dst.sender_name:
            dst.sender_name = src.sender_name
        dst.is_voice = True
        dst.voice_duration_sec = src.voice_duration_sec
        dst.voice_transcribed = src.voice_transcribed
        dst.voice_error = src.voice_error
        dst._voice_text_authoritative = src._voice_text_authoritative
        if src.voice_transcribed or len(src.text) >= len(dst.text):
            dst.text = src.text


def _copy_message_metadata(
    dst: ChatMessage,
    src: ChatMessage,
    *,
    allow_orphan_upgrade: bool = False,
) -> None:
    if dst.sender == src.sender and not dst.sender_name and src.sender_name:
        dst.sender_name = src.sender_name
    if src.time is not None and (
        dst.time is None
        or (
            src._time_gap_px is not None
            and (dst._time_gap_px is None or src._time_gap_px < dst._time_gap_px - 8.0)
        )
    ):
        dst.time = src.time
        dst._time_gap_px = src._time_gap_px
    if (
        src._english_refined
        and not dst._english_refined
        and dst.forwarded_messages is None
        and not dst.is_voice
        and not src.is_voice
        and len("".join(src.text.split()))
        >= max(1, len("".join(dst.text.split())) - 2)
    ):
        dst.text = src.text
        dst._english_refined = True
    _copy_forwarded_metadata(dst, src)
    _merge_voice_metadata(dst, src, allow_orphan_upgrade=allow_orphan_upgrade)


def _sender_names_jitter_plausible(name_a: str, name_b: str) -> bool:
    """Return True only when two short/medium sender names are close enough to be single-char OCR jitter."""
    na_ns = "".join(name_a.strip().split()).casefold()
    nb_ns = "".join(name_b.strip().split()).casefold()
    if min(len(na_ns), len(nb_ns)) < 2:
        return False
    return SequenceMatcher(None, na_ns, nb_ns).ratio() >= 0.60


def _sender_names_compatible(name_a: str, name_b: str) -> bool:
    """
    Return True when two OCRed group sender nicknames refer to the same member,
    tolerating whitespace/case jitter, narrow-pane `...`/`…` right-elision, and
    single-character OCR jitter on longer names while keeping short names distinct.
    """
    na = " ".join(name_a.strip().split()).casefold()
    nb = " ".join(name_b.strip().split()).casefold()
    if not na or not nb or na == nb:
        return True
    na_ns = na.replace(" ", "")
    nb_ns = nb.replace(" ", "")
    if na_ns == nb_ns:
        return True
    if na.endswith(("...", "…")):
        stem_a = na.rstrip(".… ").replace(" ", "")
        if len(stem_a) >= 3 and nb_ns.startswith(stem_a):
            return True
    if nb.endswith(("...", "…")):
        stem_b = nb.rstrip(".… ").replace(" ", "")
        if len(stem_b) >= 3 and na_ns.startswith(stem_b):
            return True
    if min(len(na_ns), len(nb_ns)) >= 4:
        return SequenceMatcher(None, na_ns, nb_ns).ratio() >= 0.78
    return False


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
            na = norm_old[i]
            la = len(na)

            # V3: Tall expanded voice transcript whose voice bar was top-clipped on the
            # earlier frame (`j == 0` non-voice orphan fragment, even if narrow-pane neutral
            # width caused `b.sender` to differ from `a.sender`).
            if (
                j == 0
                and a.is_voice
                and a.voice_transcribed
                and not b.is_voice
                and lb >= 4
            ):
                sa = _strip_align_punct(na)
                sb = _strip_align_punct(nb)
                min_sb = 3 if a.sender == b.sender else 6
                if len(sb) >= min_sb and (
                    sa.endswith(sb)
                    or (
                        len(sb) >= 10
                        and SequenceMatcher(
                            None, sa[-min(len(sa), len(sb) + 12) :], sb
                        ).ratio()
                        >= 0.84
                    )
                ):
                    scores[i][j] = 2.6
                    continue

            if a.sender != b.sender:
                continue

            base_score: float | None = None
            if a.is_voice or b.is_voice:
                if a.is_voice and b.is_voice and _voice_durations_compatible(
                    a.voice_duration_sec, b.voice_duration_sec
                ):
                    if a.voice_transcribed and b.voice_transcribed:
                        # V1: Both frames carry transcribed speech text.
                        sa = _strip_align_punct(na)
                        sb = _strip_align_punct(nb)
                        if a.text == b.text or na == nb or (sa and sa == sb):
                            base_score = 2.0 + min(4.0, max(la, lb) / 8.0)
                        elif sa and sb:
                            min_s = min(len(sa), len(sb))
                            if min_s >= 4 and (
                                sa.startswith(sb)
                                or sb.startswith(sa)
                                or sa.endswith(sb)
                                or sb.endswith(sa)
                            ):
                                base_score = 2.0 + min(4.0, max(la, lb) / 8.0)
                            elif (
                                min_s >= 6
                                and SequenceMatcher(None, sa, sb).ratio() >= 0.82
                            ):
                                base_score = 2.0 + min(4.0, max(la, lb) / 8.0)
                    elif not a.voice_transcribed and not b.voice_transcribed:
                        if (
                            a.voice_duration_sec is not None
                            and a.voice_duration_sec == b.voice_duration_sec
                        ):
                            base_score = 2.0 + min(4.0, la / 8.0)
                        else:
                            base_score = 2.4
                    else:
                        # V2: One frame transcribed, the other still collapsed/clipped.
                        base_score = 2.4
            else:
                if a.text == b.text or na == nb:
                    base_score = 2.0 + min(4.0, la / 8.0)
                else:
                    min_len = la if la <= lb else lb
                    max_len = lb if la <= lb else la
                    if min_len >= 10 and (min_len / max_len) >= 0.85:
                        if not seq2_ready:
                            matcher.set_seq2(nb)
                            seq2_ready = True
                        matcher.set_seq1(na)
                        if matcher.quick_ratio() >= 0.88 and matcher.ratio() >= 0.88:
                            base_score = 2.0 + min(4.0, la / 8.0)
            if base_score is not None:
                if (
                    a.sender == "OTHER"
                    and a.sender_name
                    and b.sender_name
                ):
                    if _sender_names_compatible(a.sender_name, b.sender_name):
                        scores[i][j] = base_score + 0.45
                    elif min(la, lb) >= 20 and _sender_names_jitter_plausible(
                        a.sender_name, b.sender_name
                    ):
                        scores[i][j] = max(2.2, base_score - 2.0)
                    else:
                        scores[i][j] = -3.5
                else:
                    scores[i][j] = base_score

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
                    _copy_message_metadata(older_visible[vis_r], accumulated[acc_r])
                    _copy_message_metadata(accumulated[acc_r], older_visible[vis_r])

        for vis_i, acc_j in aligned_pairs.items():
            _copy_message_metadata(
                accumulated[acc_j],
                older_visible[vis_i],
                allow_orphan_upgrade=(acc_j == 0),
            )
            _copy_message_metadata(older_visible[vis_i], accumulated[acc_j])
            if (
                accumulated[acc_j].forwarded_messages is None
                and not accumulated[acc_j].is_voice
                and not older_visible[vis_i].is_voice
                and len(older_visible[vis_i].text) > len(accumulated[acc_j].text)
                and (
                    older_visible[vis_i]._english_refined
                    or not accumulated[acc_j]._english_refined
                    or acc_j == 0
                )
            ):
                accumulated[acc_j].text = older_visible[vis_i].text
                accumulated[acc_j]._english_refined = older_visible[
                    vis_i
                ]._english_refined

        if i0 < j0:
            vis_map = dict(aligned_pairs)
            for r in range(i0):
                acc_r = j0 - i0 + r
                if older_visible[r].sender == accumulated[acc_r].sender:
                    _copy_message_metadata(accumulated[acc_r], older_visible[r])
                    vis_map[r] = acc_r
            return accumulated, False, vis_map

        if i0 == j0:
            should_replace_prefix = j0 > 0 and any(
                (
                    not accumulated[idx].is_voice
                    and not older_visible[idx].is_voice
                    and len(older_visible[idx].text) > len(accumulated[idx].text)
                )
                or (
                    not accumulated[idx].is_voice
                    and older_visible[idx].is_voice
                    and older_visible[idx].voice_transcribed
                    and len(older_visible[idx].text) >= len(accumulated[idx].text)
                )
                or older_visible[idx].sender != accumulated[idx].sender
                for idx in range(j0)
            )
            for idx in range(i0):
                if older_visible[idx].sender == accumulated[idx].sender:
                    _copy_message_metadata(
                        accumulated[idx],
                        older_visible[idx],
                        allow_orphan_upgrade=(
                            idx == 0
                            and not accumulated[idx].is_voice
                            and older_visible[idx].is_voice
                            and older_visible[idx].voice_transcribed
                            and len(older_visible[idx].text)
                            >= len(accumulated[idx].text)
                        ),
                    )
                    _copy_message_metadata(older_visible[idx], accumulated[idx])
            if should_replace_prefix:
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


def _relocate_voice_target_on_drifted_frame(
    orig_loc: LocatedChatMessage,
    expected_y: float,
    last_handled_bar_y: float | None,
    drifted_ref_located: Sequence[LocatedChatMessage],
    upper_neighbor_text: str | None,
    lower_neighbor_text: str | None,
    message_area: Rect,
    *,
    want_clipped_transcribed: bool,
) -> LocatedChatMessage | None:
    """
    Relocate `orig_loc` on a drifted frame using `expected_y` (`tracked_y[v_i]`),
    `last_handled_bar_y` upper-bound ordering, duration compatibility, and neighbor
    message text anchors — preventing duplicate `5\"`/`18\"` voice bars from colliding.
    """
    max_dist = max(84.0, message_area.height * 0.40)
    best_cand: LocatedChatMessage | None = None
    best_cost = float("inf")

    for idx, cand in enumerate(drifted_ref_located):
        if not cand.is_voice or cand.sender != orig_loc.sender:
            continue
        if not _voice_durations_compatible(
            orig_loc.voice_duration_sec, cand.voice_duration_sec
        ):
            continue
        cand_bar = cand.voice_bar_rect or cand.bubble_rect
        if last_handled_bar_y is not None and cand_bar.y >= last_handled_bar_y - 10.0:
            continue

        if want_clipped_transcribed:
            if cand.voice_state != "transcribed" or cand.transcript_rect is None:
                continue
        else:
            if cand.voice_state not in ("collapsed", "loading", "transcribed", "error"):
                continue

        dist = abs(cand_bar.y - expected_y)
        neighbor_bonus = 0.0
        if (
            upper_neighbor_text
            and idx > 0
            and _normalize_for_align(drifted_ref_located[idx - 1].text)
            == upper_neighbor_text
        ):
            neighbor_bonus += 48.0
        if (
            lower_neighbor_text
            and idx + 1 < len(drifted_ref_located)
            and _normalize_for_align(drifted_ref_located[idx + 1].text)
            == lower_neighbor_text
        ):
            neighbor_bonus += 48.0

        if dist > max_dist and neighbor_bonus < 40.0:
            continue

        state_penalty = (
            0.0
            if (
                want_clipped_transcribed
                or cand.voice_state in ("collapsed", "loading")
            )
            else 28.0
        )
        cost = dist + state_penalty - neighbor_bonus
        if cost < best_cost:
            best_cost = cost
            best_cand = cand

    return best_cand


_DEFAULT_OCR_REGION = ocr_region
_PAGINATION_CACHE_TTL_SEC = 120.0


@dataclass(frozen=True)
class _PaginationCheckpoint:
    created_monotonic: float
    env_key: tuple[int, int, tuple[int, int], int, int, int, int]
    header_sig: bytes
    bottom_sig: bytes
    resume_sig: bytes
    resume_image_1x: Image.Image
    resume_profile: list[Any]
    resume_scrolls: int
    messages: tuple[ChatMessage, ...]
    exhausted: bool
    english_refined_rev: frozenset[int]
    forwarded_done_rev: frozenset[int]
    voice_done_rev: frozenset[int]
    resume_visible_rev: frozenset[int]


_PAGINATION_CACHE: _PaginationCheckpoint | None = None


def invalidate_pagination_cache() -> None:
    """Clear the single-slot sequential pagination checkpoint."""
    global _PAGINATION_CACHE
    _PAGINATION_CACHE = None


def _chat_header_signature(image_1x: Image.Image, message_area: Rect) -> bytes:
    """Downsampled 1x RGB signature of the chat header title strip above `message_area`."""
    w, h = image_1x.size
    if w <= 8 or h <= 8 or message_area.y < 16.0 or message_area.width < 40.0:
        return b""
    x0 = min(w - 1, max(0, int(message_area.x) + 12))
    y0 = min(h - 1, max(0, int(message_area.y) - min(46, int(message_area.y) - 2)))
    x1 = min(w, max(x0 + 1, int(message_area.x + min(320.0, message_area.width * 0.65))))
    y1 = min(h, max(y0 + 1, int(message_area.y) - 4))
    if x1 <= x0 or y1 <= y0:
        return b""
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    return rgb.resize((64, 16), Image.Resampling.BILINEAR, box=(x0, y0, x1, y1)).tobytes()


def _call_ocr_region(
    snapshot: WindowSnapshot,
    region: Rect,
    *,
    refine_english: bool = True,
) -> list[OCRTextBox]:
    if not refine_english and (
        ocr_region is _DEFAULT_OCR_REGION
        or "refine_english" in inspect.signature(ocr_region).parameters
    ):
        return ocr_region(snapshot, region, refine_english=False)
    return ocr_region(snapshot, region)


def _forward_fill_message_times(messages: Sequence[ChatMessage]) -> list[ChatMessage]:
    """Propagate visible WeChat canvas timestamp dividers chronologically to following bubbles."""
    out: list[ChatMessage] = []
    active_time: str | None = None
    for msg in messages:
        cloned = replace(msg)
        if cloned.time is not None:
            active_time = cloned.time
        elif active_time is not None:
            cloned.time = active_time
        out.append(cloned)
    return out


def _collect_recent_messages_raw(
    stop_count: int,
    max_scrolls: int | None = None,
    *,
    expand_forwarded: bool = False,
    transcribe_voice: bool = True,
    page_offset: int = 0,
    page_limit: int | None = None,
) -> tuple[list[ChatMessage], bool]:
    """
    Collect up to `stop_count` recent messages from the currently open chat,
    returning `(chronological_messages, history_exhausted)` where
    `history_exhausted` is True when scrolling reached the top of extractable history.
    """
    global _PAGINATION_CACHE
    if stop_count <= 0:
        return [], False

    pid = activate_wechat()
    snapshot, message_area, upward_sign = scroll_to_bottom(pid)
    center = snapshot.rect_to_screen_center(message_area)
    last_window_size = snapshot.image_1x.size
    initial_bottom_sig = _message_area_signature(snapshot.image_1x, message_area)
    initial_header_sig = _chat_header_signature(snapshot.image_1x, message_area)
    env_key = (
        pid,
        snapshot.window_id,
        last_window_size,
        id(capture_window),
        id(ocr_region),
        id(post_scroll),
        id(scroll_to_bottom),
    )

    upward_lines = _compute_upward_step_units(message_area)
    page_lo = max(0, page_offset)
    page_hi = (page_lo + page_limit) if page_limit is not None else stop_count

    cached = _PAGINATION_CACHE
    cached_matches_current_chat = (
        max_scrolls is None
        and cached is not None
        and (time.monotonic() - cached.created_monotonic) <= _PAGINATION_CACHE_TTL_SEC
        and cached.env_key == env_key
        and _signatures_match(initial_bottom_sig, cached.bottom_sig)
        and (
            (not initial_header_sig and not cached.header_sig)
            or _signatures_match(initial_header_sig, cached.header_sig)
        )
    )
    can_consult_cache = page_offset > 0 and cached_matches_current_chat
    if can_consult_cache and cached is not None:
        overlap_revs = range(page_lo, min(page_hi, len(cached.messages)))
        if (len(cached.messages) >= stop_count or cached.exhausted) and (
            all(r in cached.english_refined_rev for r in overlap_revs)
            and (
                not expand_forwarded
                or all(r in cached.forwarded_done_rev for r in overlap_revs)
            )
            and (
                not transcribe_voice
                or all(r in cached.voice_done_rev for r in overlap_revs)
            )
        ):
            return _forward_fill_message_times(cached.messages), cached.exhausted

    messages: list[ChatMessage] = []
    prior_forwarded_done_rev: set[int] = set()
    prior_voice_done_rev: set[int] = set()
    visited_revs: set[int] = set()
    required_seam_revs: frozenset[int] = frozenset()
    seeded_from_checkpoint = False
    attempted_voice_ids: set[int] = set()
    last_sig: bytes | None = None
    prev_profile: list[Any] | None = None
    cached_image_1x: Image.Image | None = None
    cached_bubbles: list[DetectedBubble] = []
    cached_ocr_boxes: list[OCRTextBox] = []
    cached_ocr_refined: bool = True
    cached_message_area: Rect = message_area
    cached_drop_bottom: bool = False
    cached_bottom_clip_max_h: float | None = None
    unchanged_scrolls = 0
    no_new_counter = 0
    empty_moving_scrolls = 0
    scrolls = 0
    extra_recovery_scrolls = 0
    extra_timestamp_scrolls = 0
    viewport_mutated = False
    snapshot_stale = False
    exhausted = False
    scan_completed_cleanly = False
    scan_cancelled = False
    committed_visited_revs: set[int] = set()
    committed_ckpt: (
        tuple[
            tuple[ChatMessage, ...],
            bytes,
            Image.Image,
            list[Any],
            int,
            frozenset[int],
            frozenset[int],
        ]
        | None
    ) = None
    last_resume_sig: bytes = b""
    last_resume_image_1x: Image.Image | None = None
    last_resume_profile: list[Any] | None = None
    last_resume_scrolls: int = 0
    last_vis_to_msg: dict[int, int] = {}
    restored_bottom_sig: bytes | None = initial_bottom_sig

    report_progress(
        0.0,
        float(stop_count),
        f"Scanning chat history (0/{stop_count} messages)...",
        force=True,
    )

    msg_ctx = target_window_context(pid, snapshot.window_id)
    msg_ctx.__enter__()
    try:
        if (
            can_consult_cache
            and cached is not None
            and not cached.exhausted
            and len(cached.messages) > 0
            and cached.resume_scrolls >= 0
        ):
            overlap_revs = range(page_lo, min(page_hi, len(cached.messages)))
            eng_resume_ok = all(
                (r in cached.english_refined_rev or r in cached.resume_visible_rev)
                for r in overlap_revs
            )
            fwd_resume_ok = not expand_forwarded or all(
                (r in cached.forwarded_done_rev or r in cached.resume_visible_rev)
                for r in overlap_revs
            )
            voice_resume_ok = not transcribe_voice or all(
                (r in cached.voice_done_rev or r in cached.resume_visible_rev)
                for r in overlap_revs
            )
            if eng_resume_ok and fwd_resume_ok and voice_resume_ok:
                required_seam_revs = frozenset(
                    r
                    for r in overlap_revs
                    if (r not in cached.english_refined_rev)
                    or (expand_forwarded and r not in cached.forwarded_done_rev)
                    or (transcribe_voice and r not in cached.voice_done_rev)
                )
                needs_seam_revisit = bool(required_seam_revs)
                seek_hit = False
                if cached.resume_scrolls == 0:
                    seek_hit = _signatures_match(initial_bottom_sig, cached.resume_sig)
                else:
                    max_seek = cached.resume_scrolls + 6
                    max_overshoot = (
                        0
                        if needs_seam_revisit
                        else max(24, int(message_area.height * 0.34))
                    )
                    for seek_idx in range(1, max_seek + 1):
                        check_cancelled()
                        snapshot_stale = True
                        post_scroll(center, upward_sign * upward_lines)
                        scrolls += 1
                        if seek_idx % 4 == 0:
                            report_progress(
                                float(min(len(cached.messages), stop_count - 1)),
                                float(stop_count),
                                f"Fast-seeking cached chat checkpoint (screen {seek_idx}/{cached.resume_scrolls})...",
                            )
                        if seek_idx < max(1, cached.resume_scrolls - 2):
                            time.sleep(0.09)
                            continue
                        time.sleep(0.15)
                        main_win = find_main_wechat_window(pid)
                        snapshot = capture_window(main_win)
                        snapshot_stale = False
                        if snapshot.image_1x.size != last_window_size:
                            last_window_size = snapshot.image_1x.size
                            layout = detect_main_window_layout(snapshot.image_1x)
                            if layout.message_area is not None:
                                message_area = layout.message_area
                                upward_lines = _compute_upward_step_units(message_area)
                            center = snapshot.rect_to_screen_center(message_area)
                            seek_hit = False
                            break
                        seek_sig = _message_area_signature(
                            snapshot.image_1x, message_area
                        )
                        if _signatures_match(seek_sig, cached.resume_sig):
                            seek_hit = True
                            break
                        seek_prof = compute_row_profile(
                            snapshot.image_1x, message_area
                        )
                        if seek_prof is not None and cached.resume_profile:
                            dy_vs_resume = estimate_vertical_shift(
                                cached.resume_profile,
                                seek_prof,
                                max_shift_ratio=0.65,
                            )
                            if (
                                0 < dy_vs_resume <= max_overshoot
                                and _overlap_strip_matches(
                                    cached.resume_image_1x,
                                    snapshot.image_1x,
                                    message_area,
                                    message_area.y + float(dy_vs_resume) + 20.0,
                                    dy_vs_resume,
                                )
                            ):
                                seek_hit = True
                                break
                            if (
                                seek_idx >= cached.resume_scrolls
                                and -48 <= dy_vs_resume < 0
                                and _overlap_strip_matches(
                                    snapshot.image_1x,
                                    cached.resume_image_1x,
                                    message_area,
                                    message_area.y + float(-dy_vs_resume) + 20.0,
                                    -dy_vs_resume,
                                )
                            ):
                                seek_hit = True
                                break
                if seek_hit:
                    messages = [replace(m) for m in cached.messages]
                    prior_forwarded_done_rev = set(cached.forwarded_done_rev)
                    prior_voice_done_rev = set(cached.voice_done_rev)
                    seeded_from_checkpoint = True
                elif scrolls > 0:
                    if snapshot_stale:
                        main_win = find_main_wechat_window(pid)
                        snapshot = capture_window(main_win)
                        snapshot_stale = False
                    snapshot, message_area = _scroll_down_until_bottom(
                        pid,
                        snapshot,
                        message_area,
                        -upward_sign,
                        max_rounds=max(18, scrolls + 4),
                        target_bottom_sig=initial_bottom_sig,
                    )
                    scrolls = 0
                    center = snapshot.rect_to_screen_center(message_area)

        while True:
            check_cancelled()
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
                prev_ocr_refined = cached_ocr_refined
                prev_area = cached_message_area
                cached_bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
                need_english_pass = (len(messages) + len(cached_bubbles)) >= max(
                    0, page_lo - 2
                )
                if not cached_bubbles:
                    cached_ocr_boxes = []
                    cached_ocr_refined = True
                elif (
                    shift_dy >= 24
                    and prev_image_1x is not None
                    and prev_ocr_boxes
                    and prev_area == message_area
                    and (not need_english_pass or prev_ocr_refined)
                ):
                    # Re-OCR newly revealed top content (including <22pt fragments omitted
                    # from prev_bubbles), never slicing through any current or previous
                    # bubble, and verify 1x overlap pixel match before reusing boxes.
                    re_ocr_prev_y = message_area.y + 26.0
                    if prev_bubbles and prev_bubbles[0].rect.y > message_area.y + 8.0:
                        re_ocr_prev_y = min(
                            re_ocr_prev_y, prev_bubbles[0].rect.y - 1.0
                        )
                    for pb in prev_bubbles:
                        if pb.rect.y <= message_area.y + 8.0:
                            re_ocr_prev_y = max(re_ocr_prev_y, pb.rect.bottom + 8.0)
                        elif (
                            pb.sender == "OTHER"
                            and pb.rect.y <= message_area.y + 36.0
                        ):
                            re_ocr_prev_y = max(re_ocr_prev_y, pb.rect.y - 1.0)
                    for pb in prev_bubbles:
                        if (
                            pb.sender == "OTHER"
                            and (pb.rect.y - 34.0) <= re_ocr_prev_y < (pb.rect.y - 1.0)
                        ):
                            re_ocr_prev_y = pb.rect.y - 1.0
                        elif (
                            (pb.rect.y + 2.5 if pb.sender == "OTHER" else pb.rect.y)
                            < re_ocr_prev_y
                            < pb.rect.bottom + 4.0
                        ):
                            re_ocr_prev_y = pb.rect.bottom + 6.0
                    fresh_bottom_y = min(
                        message_area.bottom, re_ocr_prev_y + float(shift_dy)
                    )
                    for cb in cached_bubbles:
                        if cb.sender == "OTHER":
                            if (
                                cb.rect.y - 34.0
                            ) <= fresh_bottom_y < (cb.rect.y - 1.0):
                                fresh_bottom_y = min(
                                    message_area.bottom, cb.rect.y
                                )
                            elif (
                                cb.rect.y + 2.5
                            ) < fresh_bottom_y < (cb.rect.bottom + 6.0):
                                fresh_bottom_y = min(
                                    message_area.bottom, cb.rect.bottom + 6.0
                                )
                        elif (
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
                            for b in _call_ocr_region(
                                snapshot,
                                fresh_region,
                                refine_english=need_english_pass,
                            )
                            if b.rect.center[1] <= fresh_bottom_y
                        ]
                        reused_boxes: list[OCRTextBox] = []
                        for b in prev_ocr_boxes:
                            shifted_cy = b.rect.center[1] + float(shift_dy)
                            if not (fresh_bottom_y < shifted_cy <= message_area.bottom):
                                continue
                            shifted_rect = Rect(
                                b.rect.x,
                                b.rect.y + float(shift_dy),
                                b.rect.width,
                                b.rect.height,
                            )
                            if shifted_cy <= fresh_bottom_y + 8.0 and any(
                                abs(fb.rect.center[1] - shifted_cy) <= 6.0
                                and (
                                    min(fb.rect.right, shifted_rect.right)
                                    - max(fb.rect.x, shifted_rect.x)
                                )
                                >= 0.5 * min(fb.rect.width, shifted_rect.width)
                                for fb in fresh_boxes
                            ):
                                continue
                            reused_boxes.append(
                                OCRTextBox(
                                    text=b.text,
                                    rect=shifted_rect,
                                    confidence=b.confidence,
                                )
                            )
                        cached_ocr_boxes = fresh_boxes + reused_boxes
                        cached_ocr_boxes.sort(key=lambda b: (b.rect.y, b.rect.x))
                    else:
                        cached_ocr_boxes = _call_ocr_region(
                            snapshot,
                            message_area,
                            refine_english=need_english_pass,
                        )
                else:
                    cached_ocr_boxes = _call_ocr_region(
                        snapshot,
                        message_area,
                        refine_english=need_english_pass,
                    )

                cached_ocr_refined = need_english_pass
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
                    image_1x=snapshot.image_1x,
                    cg_image=snapshot.cg_image,
                    include_timestamps=True,
                )
                visible = []
                for item in visible_located:
                    cm = item.to_chat_message()
                    cm._english_refined = need_english_pass
                    visible.append(cm)

                messages, added, vis_to_msg = merge_older_messages_with_alignment(
                    visible, messages
                )
                present_revs = {
                    len(messages) - 1 - m_idx
                    for m_idx in vis_to_msg.values()
                    if 0 <= m_idx < len(messages)
                }
                if seeded_from_checkpoint and required_seam_revs and not (
                    required_seam_revs <= present_revs
                ):
                    # Fast-seek landed past a bottom-edge seam item that still needed
                    # expansion or English refinement -> rewind and cold-scan cleanly.
                    snapshot, message_area = _scroll_down_until_bottom(
                        pid,
                        snapshot,
                        message_area,
                        -upward_sign,
                        max_rounds=max(18, scrolls + 4),
                        target_bottom_sig=initial_bottom_sig,
                    )
                    center = snapshot.rect_to_screen_center(message_area)
                    messages = []
                    prior_forwarded_done_rev.clear()
                    prior_voice_done_rev.clear()
                    visited_revs.clear()
                    required_seam_revs = frozenset()
                    seeded_from_checkpoint = False
                    last_sig = None
                    prev_profile = None
                    cached_image_1x = None
                    cached_bubbles = []
                    cached_ocr_boxes = []
                    cached_ocr_refined = True
                    scrolls = 0
                    no_new_counter = 0
                    empty_moving_scrolls = 0
                    continue
                visited_revs.update(present_revs)
                last_resume_sig = cur_sig
                last_resume_image_1x = snapshot.image_1x
                last_resume_profile = cur_profile
                last_resume_scrolls = scrolls
                last_vis_to_msg = dict(vis_to_msg)
                if added:
                    seeded_from_checkpoint = False
                    no_new_counter = 0
                    empty_moving_scrolls = 0
                elif seeded_from_checkpoint:
                    seeded_from_checkpoint = False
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
                        _call_ocr_region(snapshot, message_area, refine_english=True)
                        if cached_bubbles
                        else []
                    )
                    cached_ocr_refined = True
                    cached_image_1x = snapshot.image_1x
                    cached_message_area = message_area
                if cached_bubbles and (
                    cached_bubbles[0].rect.y <= cached_message_area.y + 54.0
                    or (
                        cached_bubbles[0].sender == "OTHER"
                        and cached_bubbles[0].rect.y <= cached_message_area.y + 54.0
                    )
                ):
                    visible_located = fuse_bubbles_and_ocr_located(
                        cached_bubbles,
                        cached_ocr_boxes,
                        cached_message_area,
                        drop_top_clipped=False,
                        drop_bottom_clipped=cached_drop_bottom,
                        bottom_clip_max_height=cached_bottom_clip_max_h,
                        image_1x=snapshot.image_1x,
                        cg_image=snapshot.cg_image,
                        include_timestamps=True,
                    )
                    visible = []
                    for item in visible_located:
                        cm = item.to_chat_message()
                        cm._english_refined = cached_ocr_refined
                        visible.append(cm)
                    messages, added, vis_to_msg = merge_older_messages_with_alignment(
                        visible, messages
                    )
                    visited_revs.update(
                        len(messages) - 1 - m_idx
                        for m_idx in vis_to_msg.values()
                        if 0 <= m_idx < len(messages)
                    )
                    last_vis_to_msg = dict(vis_to_msg)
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

            pushed_target_above_top = False
            if (expand_forwarded or transcribe_voice) and visible_located and vis_to_msg:
                frame_drifted = False
                drifted_ref_located: list[LocatedChatMessage] | None = None
                pre_popup_img = snapshot.image_1x
                pre_popup_cg = snapshot.cg_image
                pre_popup_area = message_area
                tracked_y: list[float] = [
                    (loc.voice_bar_rect or loc.bubble_rect).y for loc in visible_located
                ]
                last_handled_bar_y: float | None = None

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

                def _ensure_drifted_ref() -> list[LocatedChatMessage]:
                    nonlocal drifted_ref_located, cached_bubbles, cached_ocr_boxes
                    nonlocal cached_image_1x, cached_message_area
                    if drifted_ref_located is None:
                        ref_bubbles = detect_message_bubbles(
                            snapshot.image_1x, message_area
                        )
                        ref_boxes = (
                            ocr_region(snapshot, message_area) if ref_bubbles else []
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
                            image_1x=snapshot.image_1x,
                            cg_image=snapshot.cg_image,
                            include_timestamps=True,
                        )
                    return drifted_ref_located

                def _record_post_action_drift(
                    v_idx: int,
                    pre_img: Image.Image,
                    anchor_top_y: float,
                    action_mutated_viewport: bool,
                    known_dy: float | None = None,
                ) -> None:
                    nonlocal frame_drifted, drifted_ref_located, cur_sig, cur_profile
                    nonlocal cached_image_1x, cached_ocr_boxes, viewport_mutated
                    if action_mutated_viewport:
                        viewport_mutated = True
                        invalidate_pagination_cache()
                    post_sig = _message_area_signature(snapshot.image_1x, message_area)
                    if not _signatures_match(post_sig, cur_sig):
                        viewport_mutated = True
                        invalidate_pagination_cache()
                        dy_up = 0.0
                        if (
                            pre_img.size == snapshot.image_1x.size
                            and (anchor_top_y - message_area.y) >= 48.0
                        ):
                            upper_band = Rect(
                                message_area.x,
                                message_area.y,
                                message_area.width,
                                anchor_top_y - message_area.y,
                            )
                            dy_up = float(
                                estimate_vertical_shift(
                                    compute_row_profile(pre_img, upper_band),
                                    compute_row_profile(snapshot.image_1x, upper_band),
                                    max_shift_ratio=0.80,
                                )
                            )
                        if (
                            abs(dy_up) < 2.0
                            and known_dy is not None
                            and abs(known_dy) >= 2.0
                        ):
                            dy_up = known_dy
                        if abs(dy_up) >= 1.0:
                            for u_i in range(v_idx):
                                tracked_y[u_i] += dy_up
                        frame_drifted = True
                        drifted_ref_located = None
                        cur_sig = post_sig
                        cur_profile = compute_row_profile(
                            snapshot.image_1x, message_area
                        )
                        cached_image_1x = None
                        cached_ocr_boxes = []

                for v_i in range(len(visible_located) - 1, -1, -1):
                    check_cancelled()
                    m_i = vis_to_msg.get(v_i)
                    if m_i is None or not (0 <= m_i < len(messages)):
                        continue
                    rev_idx = len(messages) - 1 - m_i
                    if not (page_lo <= rev_idx < page_hi):
                        continue
                    target_msg = messages[m_i]
                    orig_loc = visible_located[v_i]

                    # Branch 1: Voice message native transcription (or clipped-transcript Copy).
                    if orig_loc.is_voice:
                        if (
                            not transcribe_voice
                            or id(target_msg) in attempted_voice_ids
                        ):
                            continue
                        tr_rect = orig_loc.transcript_rect
                        is_clipped_transcript = (
                            orig_loc.voice_state == "transcribed"
                            and tr_rect is not None
                            and not target_msg._voice_text_authoritative
                            and (
                                tr_rect.y <= pre_popup_area.y + 6.0
                                or tr_rect.bottom >= pre_popup_area.bottom - 6.0
                            )
                        )
                        needs_trigger = (
                            orig_loc.voice_state in ("collapsed", "loading")
                            and not target_msg.voice_transcribed
                            and target_msg.voice_error is None
                        )
                        if not (needs_trigger or is_clipped_transcript):
                            continue

                        loc_item = orig_loc
                        if frame_drifted:
                            ref_list = _ensure_drifted_ref()
                            up_txt = (
                                _normalize_for_align(messages[m_i - 1].text)
                                if m_i > 0 and not messages[m_i - 1].is_voice
                                else None
                            )
                            lo_txt = (
                                _normalize_for_align(messages[m_i + 1].text)
                                if (m_i + 1) < len(messages)
                                else None
                            )
                            reloc_v = _relocate_voice_target_on_drifted_frame(
                                orig_loc,
                                tracked_y[v_i],
                                last_handled_bar_y,
                                ref_list,
                                up_txt,
                                lo_txt,
                                message_area,
                                want_clipped_transcribed=is_clipped_transcript,
                            )
                            if reloc_v is None:
                                if (needs_trigger or is_clipped_transcript) and (
                                    tracked_y[v_i] < message_area.y + 24.0
                                    or (
                                        last_handled_bar_y is not None
                                        and last_handled_bar_y < message_area.y + 96.0
                                    )
                                ):
                                    pushed_target_above_top = True
                                continue
                            loc_item = reloc_v
                            if (
                                loc_item.voice_state == "transcribed"
                                and loc_item.transcript_rect is not None
                                and loc_item.transcript_rect.y > message_area.y + 6.0
                                and loc_item.transcript_rect.bottom
                                < message_area.bottom - 6.0
                            ):
                                target_msg.is_voice = True
                                target_msg.voice_transcribed = True
                                target_msg.text = loc_item.text
                                target_msg.voice_error = None
                                if loc_item.voice_duration_sec is not None:
                                    target_msg.voice_duration_sec = (
                                        loc_item.voice_duration_sec
                                    )
                                attempted_voice_ids.add(id(target_msg))
                                last_handled_bar_y = (
                                    loc_item.voice_bar_rect or loc_item.bubble_rect
                                ).y
                                continue

                        bar_rect = loc_item.voice_bar_rect or loc_item.bubble_rect
                        pre_v_img = snapshot.image_1x
                        anchor_y = bar_rect.y
                        attempted_voice_ids.add(id(target_msg))
                        vres = transcribe_voice_bubble(
                            pid,
                            snapshot,
                            message_area,
                            bar_rect,
                            loc_item.sender,
                            target_msg.voice_duration_sec or loc_item.voice_duration_sec,
                            upward_sign,
                            initial_state=loc_item.voice_state or "collapsed",
                            initial_transcript_rect=loc_item.transcript_rect,
                            detect_bubbles_fn=detect_message_bubbles,
                            estimate_bg_fn=estimate_canvas_background,
                            detect_layout_fn=detect_main_window_layout,
                            unwrap_lines_fn=unwrap_bubble_lines,
                            find_window_fn=find_main_wechat_window,
                            capture_fn=capture_window,
                            ocr_fn=ocr_region,
                            post_scroll_fn=post_scroll,
                        )
                        snapshot = vres.snapshot
                        if snapshot.image_1x.size != last_window_size:
                            last_window_size = snapshot.image_1x.size
                            message_area = vres.message_area
                            upward_lines = _compute_upward_step_units(message_area)
                        else:
                            message_area = vres.message_area
                        center = snapshot.rect_to_screen_center(message_area)

                        target_msg.is_voice = True
                        if vres.transcribed:
                            target_msg.voice_transcribed = True
                            target_msg.text = vres.text
                            target_msg.voice_error = None
                            if vres.authoritative:
                                target_msg._voice_text_authoritative = True
                        elif not target_msg.voice_transcribed:
                            target_msg.voice_error = vres.error
                            target_msg.text = format_voice_placeholder(
                                target_msg.voice_duration_sec
                            )

                        known_bar_dy = (
                            (vres.voice_bar_rect.y - anchor_y)
                            if vres.voice_bar_rect is not None
                            else None
                        )
                        last_handled_bar_y = (
                            vres.voice_bar_rect.y
                            if vres.voice_bar_rect is not None
                            else anchor_y
                        )
                        _record_post_action_drift(
                            v_i,
                            pre_v_img,
                            anchor_y,
                            vres.viewport_mutated,
                            known_dy=known_bar_dy,
                        )
                        continue

                    # Branch 2: Forwarded `Chat History` / `聊天记录` multi-message card.
                    if not expand_forwarded or target_msg.forwarded_messages is not None:
                        continue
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
                        ref_list = _ensure_drifted_ref()
                        want_key = (
                            orig_loc.sender,
                            _normalize_for_align(orig_loc.text),
                        )
                        want_occ = vis_occ_rank.get(v_i, 1)
                        seen_occ = 0
                        relocated = None
                        for cand_loc in reversed(ref_list):
                            if (
                                cand_loc.sender,
                                _normalize_for_align(cand_loc.text),
                            ) == want_key:
                                seen_occ += 1
                                if seen_occ == want_occ:
                                    relocated = cand_loc
                                    break
                        if relocated is None:
                            if tracked_y[v_i] < message_area.y + 24.0:
                                pushed_target_above_top = True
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

                    pre_f_img = snapshot.image_1x
                    anchor_f_y = loc_item.bubble_rect.y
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
                    last_handled_bar_y = anchor_f_y
                    _record_post_action_drift(v_i, pre_f_img, anchor_f_y, False)

            if vis_to_msg:
                committed_visited_revs.update(
                    len(messages) - 1 - m_idx
                    for m_idx in vis_to_msg.values()
                    if 0 <= m_idx < len(messages)
                )
            if (
                not viewport_mutated
                and not seeded_from_checkpoint
                and last_resume_image_1x is not None
                and messages
            ):
                committed_ckpt = (
                    tuple(replace(m) for m in messages),
                    last_resume_sig,
                    last_resume_image_1x,
                    list(last_resume_profile or ()),
                    last_resume_scrolls,
                    frozenset(
                        len(messages) - 1 - m_idx
                        for m_idx in last_vis_to_msg.values()
                        if 0 <= m_idx < len(messages)
                    ),
                    frozenset(committed_visited_revs),
                )

            report_progress(
                float(min(len(messages), stop_count)),
                float(stop_count),
                (
                    f"Scanned {len(messages)}/{stop_count} messages "
                    f"({scrolls} screen{'s' if scrolls != 1 else ''} scrolled)..."
                ),
            )

            if (
                pushed_target_above_top
                and extra_recovery_scrolls < 4
                and (max_scrolls is None or scrolls < max_scrolls)
            ):
                extra_recovery_scrolls += 1
            elif will_exhaust:
                exhausted = True
                scan_completed_cleanly = True
                break
            elif len(messages) >= stop_count:
                oldest_page_idx = max(0, len(messages) - min(page_hi, len(messages)))
                missing_leading_timestamp = (
                    max_scrolls is None
                    and messages
                    and all(m.time is None for m in messages[: oldest_page_idx + 1])
                )
                if missing_leading_timestamp and extra_timestamp_scrolls < 2:
                    extra_timestamp_scrolls += 1
                else:
                    scan_completed_cleanly = True
                    break
            elif max_scrolls is not None and scrolls >= max_scrolls:
                break

            check_cancelled()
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
    except OperationCancelledError:
        scan_cancelled = True
        raise
    finally:
        with uninterruptible_cleanup():
            if viewport_mutated:
                invalidate_pagination_cache()
            if scrolls > 0 or viewport_mutated:
                try:
                    if snapshot_stale:
                        main_win = find_main_wechat_window(pid)
                        snapshot = capture_window(main_win)
                        if snapshot.image_1x.size != last_window_size:
                            layout = detect_main_window_layout(snapshot.image_1x)
                            if layout.message_area is not None:
                                message_area = layout.message_area
                    restored_snap, restored_ma = _scroll_down_until_bottom(
                        pid,
                        snapshot,
                        message_area,
                        -upward_sign,
                        max_rounds=max(18, scrolls + 4),
                    )
                    restored_bottom_sig = _message_area_signature(
                        restored_snap.image_1x, restored_ma
                    )
                except Exception as exc:
                    restored_bottom_sig = None
                    logger.warning(
                        "Best-effort bottom viewport restore failed after upward scan: %s",
                        exc,
                    )
            if scan_cancelled:
                if restored_bottom_sig is None or not _signatures_match(
                    restored_bottom_sig, initial_bottom_sig
                ):
                    invalidate_pagination_cache()
                elif (
                    not viewport_mutated
                    and max_scrolls is None
                    and committed_ckpt is not None
                ):
                    (
                        ckpt_msgs,
                        ckpt_res_sig,
                        ckpt_res_img,
                        ckpt_res_prof,
                        ckpt_res_scrolls,
                        ckpt_vis_rev,
                        ckpt_committed_revs,
                    ) = committed_ckpt
                    if (
                        not cached_matches_current_chat
                        or cached is None
                        or len(ckpt_msgs) > len(cached.messages)
                    ):
                        done_upper_c = min(page_hi, len(ckpt_msgs))
                        eng_done_c = frozenset(
                            len(ckpt_msgs) - 1 - idx
                            for idx, m in enumerate(ckpt_msgs)
                            if m._english_refined
                        )
                        fwd_done_c = set(prior_forwarded_done_rev)
                        if expand_forwarded and done_upper_c > page_lo:
                            fwd_done_c.update(
                                r
                                for r in range(page_lo, done_upper_c)
                                if r in ckpt_committed_revs
                            )
                        v_done_c = set(prior_voice_done_rev)
                        if transcribe_voice and done_upper_c > page_lo:
                            v_done_c.update(
                                r
                                for r in range(page_lo, done_upper_c)
                                if r in ckpt_committed_revs
                            )
                        _PAGINATION_CACHE = _PaginationCheckpoint(
                            created_monotonic=time.monotonic(),
                            env_key=env_key,
                            header_sig=initial_header_sig,
                            bottom_sig=restored_bottom_sig,
                            resume_sig=ckpt_res_sig,
                            resume_image_1x=ckpt_res_img,
                            resume_profile=ckpt_res_prof,
                            resume_scrolls=ckpt_res_scrolls,
                            messages=ckpt_msgs,
                            exhausted=False,
                            english_refined_rev=eng_done_c,
                            forwarded_done_rev=frozenset(fwd_done_c),
                            voice_done_rev=frozenset(v_done_c),
                            resume_visible_rev=ckpt_vis_rev,
                        )
            msg_ctx.__exit__(None, None, None)

    if (
        scan_completed_cleanly
        and max_scrolls is None
        and last_resume_image_1x is not None
        and restored_bottom_sig is not None
    ):
        if not viewport_mutated and _signatures_match(
            restored_bottom_sig, initial_bottom_sig
        ):
            done_upper = min(page_hi, len(messages))
            eng_done = frozenset(
                len(messages) - 1 - idx
                for idx, m in enumerate(messages)
                if m._english_refined
            )
            fwd_done = set(prior_forwarded_done_rev)
            if expand_forwarded and done_upper > page_lo:
                fwd_done.update(
                    r for r in range(page_lo, done_upper) if r in visited_revs
                )
            v_done = set(prior_voice_done_rev)
            if transcribe_voice and done_upper > page_lo:
                v_done.update(
                    r for r in range(page_lo, done_upper) if r in visited_revs
                )
            resume_vis_rev = frozenset(
                len(messages) - 1 - m_idx
                for m_idx in last_vis_to_msg.values()
                if 0 <= m_idx < len(messages)
            )
            _PAGINATION_CACHE = _PaginationCheckpoint(
                created_monotonic=time.monotonic(),
                env_key=env_key,
                header_sig=initial_header_sig,
                bottom_sig=restored_bottom_sig,
                resume_sig=last_resume_sig,
                resume_image_1x=last_resume_image_1x,
                resume_profile=list(last_resume_profile or ()),
                resume_scrolls=last_resume_scrolls,
                messages=tuple(replace(m) for m in messages),
                exhausted=exhausted,
                english_refined_rev=eng_done,
                forwarded_done_rev=frozenset(fwd_done),
                voice_done_rev=frozenset(v_done),
                resume_visible_rev=resume_vis_rev,
            )
        elif viewport_mutated and exhausted:
            done_upper = min(page_hi, len(messages))
            eng_done = frozenset(
                len(messages) - 1 - idx
                for idx, m in enumerate(messages)
                if m._english_refined
            )
            fwd_done = set(prior_forwarded_done_rev)
            if expand_forwarded and done_upper > page_lo:
                fwd_done.update(
                    r for r in range(page_lo, done_upper) if r in visited_revs
                )
            v_done = set(prior_voice_done_rev)
            if transcribe_voice and done_upper > page_lo:
                v_done.update(
                    r for r in range(page_lo, done_upper) if r in visited_revs
                )
            _PAGINATION_CACHE = _PaginationCheckpoint(
                created_monotonic=time.monotonic(),
                env_key=env_key,
                header_sig=initial_header_sig,
                bottom_sig=restored_bottom_sig,
                resume_sig=restored_bottom_sig,
                resume_image_1x=last_resume_image_1x,
                resume_profile=[],
                resume_scrolls=0,
                messages=tuple(replace(m) for m in messages),
                exhausted=True,
                english_refined_rev=eng_done,
                forwarded_done_rev=frozenset(fwd_done),
                voice_done_rev=frozenset(v_done),
                resume_visible_rev=frozenset(),
            )
        elif viewport_mutated:
            invalidate_pagination_cache()

    return _forward_fill_message_times(messages), exhausted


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
    transcribe_voice: bool = True,
) -> dict[str, Any]:
    """
    Fetch a paginated slice of chat messages from the currently open WeChat chat
    without duplicating messages across consecutive `offset` pages, optionally
    expanding forwarded multi-message (`Chat History` / `聊天记录`) cards and
    natively transcribing voice messages (`Audio to Text` / `语音转文字`) in the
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
        transcribe_voice=transcribe_voice,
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
        "Fetched page of %d messages (limit=%d, offset=%d, expand_forwarded=%s, transcribe_voice=%s, has_more=%s)",
        page_info["returned_count"],
        limit,
        offset,
        expand_forwarded,
        transcribe_voice,
        page_info["has_more"],
    )
    return page_info
