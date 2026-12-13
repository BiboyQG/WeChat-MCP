from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
import re
import time
from typing import TYPE_CHECKING, Any, Literal

import AppKit
from PIL import Image

from .logging_config import logger
from .wechat_accessibility import (
    _cluster_and_merge_lines,
    click_screen_point,
    compute_scroll_lines,
    is_wechat_green_rgb,
    matches_menu_label,
    post_scroll,
    preserve_general_pasteboard,
    press_escape,
    right_click_screen_point,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    compute_region_signature,
    compute_row_profile,
    estimate_vertical_shift,
    find_main_wechat_window,
    list_wechat_overlay_windows,
    ocr_region,
    signatures_match,
)

if TYPE_CHECKING:
    from .fetch_messages_by_chat_utils import DetectedBubble, SenderLabel

VoiceState = Literal["collapsed", "loading", "transcribed", "error"]

_AUDIO_TO_TEXT_MENU_LABELS = frozenset(
    {
        "audio to text",
        "convert to text",
        "transcribe",
        "语音转文字",
        "转文字",
        "转换为文字",
        "語音轉文字",
        "轉成文字",
        "轉文字",
    }
)
_HIDE_TEXT_MENU_LABELS = frozenset(
    {
        "hide text",
        "collapse",
        "收起文字",
        "收起",
        "折疊文字",
        "折疊",
    }
)
_COPY_MENU_LABELS = frozenset({"copy", "复制", "複製"})
_VOICE_BAR_SIBLING_LABELS = frozenset(
    {
        "quote",
        "forward",
        "favorites",
        "add to favorites",
        "delete",
        "select",
        "multi-select",
        "引用",
        "转发",
        "收藏",
        "删除",
        "多选",
        "轉發",
        "刪除",
        "多選",
    }
)
_TRANSCRIBE_MENU_SIBLING_LABELS = frozenset(
    {
        "enlarge",
        "hide text",
        "collapse",
        "translate",
        "favorites",
        "add to favorites",
        "放大",
        "放大阅读",
        "收起文字",
        "收起",
        "翻译",
        "收藏",
        "折疊",
        "折疊文字",
        "翻譯",
    }
)
_INLINE_CONVERT_PILL_LABELS = frozenset(
    {
        "convert to text",
        "audio to text",
        "hide text",
        "collapse",
        "转文字",
        "语音转文字",
        "收起文字",
        "收起",
        "轉成文字",
        "轉文字",
        "語音轉文字",
        "折疊",
        "折疊文字",
    }
)

_VOICE_BAR_OCR_RE = re.compile(
    r"^\s*"
    r"(?P<prefix>[()（）|〉>⟩»‹<⟨«/\\·•]{0,4})\s*"
    r"(?P<sec>[1-9]|[1-5]\d|60)\s*"
    r"(?P<quote>[\"“”″'‘’′]{1,2})?\s*"
    r"(?P<suffix>[()（）|〉>⟩»‹<⟨«/\\·•]{0,4})"
    r"\s*$"
)
# Directional speaker-arc glued OCR patterns (Vision often decodes 3-arc speaker SVG next to
# duration digits as `'+) 1"'`, `'勺）1"'`, `'3）） 18"'` on OTHER or `'1" (C'`, `'60"（0>'` on ME,
# always preserving at least one arc/bracket character `[)）〉>⟩»|]` / `[(（‹<⟨«|]`).
_VOICE_BAR_OTHER_GLUED_RE = re.compile(
    r"^\s*"
    r"(?P<p>[^\s:：\[\]]{0,3}[)）〉>⟩»|]+)\s*"
    r"(?P<sec>[1-9]|[1-5]\d|60)\s*"
    r"(?P<q>[\"“”″'‘’′]{1,2})?"
    r"\s*$"
)
_VOICE_BAR_ME_GLUED_RE = re.compile(
    r"^\s*"
    r"(?P<sec>[1-9]|[1-5]\d|60)\s*"
    r"(?P<q>[\"“”″'‘’′]{1,2})?\s*"
    r"(?P<u>[(（‹<⟨«|][^\s:：\[\]]{0,3})"
    r"\s*$"
)
_SPEAKER_NOISE_CHARS = frozenset("()（）|〉>⟩»‹<⟨«/\\·•+-*^$~")


def _is_plausible_speaker_noise_box(box: OCRTextBox) -> bool:
    txt = box.text.strip()
    if not txt or len(txt) > 5:
        return False
    return box.confidence < 0.78 or any(ch in _SPEAKER_NOISE_CHARS for ch in txt)


def _parse_voice_duration_ocr(
    text: str,
    sender: str,
    *,
    allow_speaker_glued: bool,
) -> tuple[int, bool, bool] | None:
    """
    Parse `(sec, has_quote, has_arc_noise)` from a 1-line voice bar OCR string, allowing
    directional speaker-arc glued noise only when the OCR box physically starts inside the
    speaker icon zone (`allow_speaker_glued=True`).
    """
    m = _VOICE_BAR_OCR_RE.match(text)
    if m is not None:
        return (
            int(m.group("sec")),
            bool(m.group("quote")),
            bool(m.group("prefix") or m.group("suffix")),
        )
    if not allow_speaker_glued:
        return None
    if sender == "OTHER":
        mg = _VOICE_BAR_OTHER_GLUED_RE.match(text)
        if mg is not None:
            return (int(mg.group("sec")), bool(mg.group("q")), True)
    elif sender == "ME":
        mg = _VOICE_BAR_ME_GLUED_RE.match(text)
        if mg is not None:
            return (int(mg.group("sec")), bool(mg.group("q")), True)
    return None
_LEADING_ERROR_GLYPH_RE = re.compile(r"^[!！iI1①⊗⊘×xX·•()\s]+")
_VOICE_ERROR_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"^unable\s+to\s+convert\s+to\s+text\.?\s*try\s+again\.?$", re.I),
        "Unable to convert to text. Try again.",
    ),
    (
        re.compile(r"^audio\s+conversion\s+failed\.?$", re.I),
        "Audio conversion failed",
    ),
    (
        re.compile(r"^audio\s+not\s+found\.?$", re.I),
        "Audio not found.",
    ),
    (
        re.compile(r"^转文字失败[，,\s]*请重试[。.!！]?$"),
        "转文字失败，请重试",
    ),
    (
        re.compile(r"^语音未能转换[。.!！]?$"),
        "语音未能转换",
    ),
    (
        re.compile(r"^语音文件不存在[。.!！]?$"),
        "语音文件不存在",
    ),
    (
        re.compile(r"^转换失败[，,\s]*(?:请重试)?[。.!！]?$"),
        "转文字失败，请重试",
    ),
    (
        re.compile(r"^轉成文字失敗[，,\s]*請重試[。.!！]?$"),
        "轉成文字失敗，請重試。",
    ),
    (
        re.compile(r"^語音未能轉換[。.!！]?$"),
        "語音未能轉換",
    ),
    (
        re.compile(r"^語音檔案不存在[。.!！]?$"),
        "語音檔案不存在。",
    ),
)
_VOICE_LOADING_TEXT_RE = re.compile(
    r"^(?:converting|transcribing|正在转换|转换中|正在轉換|轉換中)(?:\.{1,3}|…)?$",
    re.IGNORECASE,
)
_WECHAT_TRANSLATE_FOOTER_RE = re.compile(
    r"(?:translated\s+by\s+(?:wechat|weixin)"
    r"|由\s*(?:微信|wechat)\s*(?:提供翻译支持|翻译提供|翻译)"
    r"|由\s*(?:wechat|微信)\s*提供翻譯支援)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class VoiceBarDetection:
    """Confirmed voice bar geometry and parsed duration (`1..60` seconds when legible)."""

    rect: Rect
    duration_sec: int | None


@dataclass(frozen=True)
class BubbleCompositeGroup:
    """Either a single ordinary chat bubble or a composite voice unit (`bar + sub-bubbles`)."""

    primary_index: int
    consumed_indices: tuple[int, ...]
    sender: SenderLabel
    union_rect: Rect
    inside_boxes: tuple[OCRTextBox, ...]
    is_voice: bool = False
    voice_duration_sec: int | None = None
    voice_state: VoiceState | None = None
    voice_transcribed: bool = False
    voice_text: str | None = None
    voice_error: str | None = None
    voice_bar_rect: Rect | None = None
    transcript_rect: Rect | None = None


@dataclass(frozen=True)
class VoiceTranscriptionResult:
    """Outcome of triggering or reading native WeChat voice transcription on a bubble."""

    transcribed: bool
    text: str
    error: str | None
    authoritative: bool
    viewport_mutated: bool
    snapshot: WindowSnapshot
    message_area: Rect
    voice_bar_rect: Rect | None = None
    transcript_rect: Rect | None = None


def format_voice_placeholder(duration_sec: int | None) -> str:
    """Format an untranscribed voice message placeholder (`'[Voice 18\"]'` or `'[Voice]'`)."""
    if duration_sec is not None and duration_sec >= 1:
        return f'[Voice {duration_sec}"]'
    return "[Voice]"


def expected_voice_bubble_width(duration_sec: int) -> float:
    """
    Nominal 1.0x WeChat 4.x voice bar width in points (`CalcVoiceBubbleWidth`):
    `84pt` (`<=1"`), `66 + 9*s` (`2"..9"`), `146 + s` (`10"..59"`), `206pt` (`60"`).
    """
    sec = max(1, min(60, int(duration_sec)))
    if sec <= 1:
        return 84.0
    if sec <= 9:
        return float(66 + 9 * sec)
    if sec <= 59:
        return float(146 + sec)
    return 206.0


def compute_safe_voice_bar_point(
    voice_bar_rect: Rect,
    sender: str,
    message_area: Rect,
) -> tuple[float, float]:
    """
    Return a window-local `(x, y)` strictly inside the solid body of `voice_bar_rect`,
    avoiding the `6pt` outer beak/rounded-corner dead zone on `OTHER` (left) and `ME` (right).
    """
    vx0 = max(message_area.x + 6.0, voice_bar_rect.x)
    vy0 = max(message_area.y + 6.0, voice_bar_rect.y)
    vx1 = min(message_area.right - 6.0, voice_bar_rect.right)
    vy1 = min(message_area.bottom - 6.0, voice_bar_rect.bottom)
    if vx1 <= vx0 or vy1 <= vy0:
        return voice_bar_rect.center

    inset_beak = min(38.0, max(15.0, voice_bar_rect.width * 0.36))
    if sender == "OTHER":
        raw_x = voice_bar_rect.x + inset_beak
        x = max(vx0 + 8.0, min(vx1 - 8.0, raw_x))
    elif sender == "ME":
        raw_x = voice_bar_rect.right - inset_beak
        x = max(vx0 + 8.0, min(vx1 - 8.0, raw_x))
    else:
        x = (vx0 + vx1) * 0.5

    if vx1 - vx0 < 18.0:
        x = (vx0 + vx1) * 0.5
    y = max(vy0 + 5.0, min(vy1 - 5.0, voice_bar_rect.center[1]))
    if vy1 - vy0 < 12.0:
        y = (vy0 + vy1) * 0.5
    return (x, y)


def match_voice_error_text(raw_text: str) -> str | None:
    """Return canonical human-readable error text if `raw_text` is a WeChat voice error bubble."""
    cleaned = " ".join(raw_text.strip().split())
    if not cleaned:
        return None
    stripped = _LEADING_ERROR_GLYPH_RE.sub("", cleaned).strip()
    for candidate in (cleaned, stripped):
        if not candidate:
            continue
        for pat, canonical in _VOICE_ERROR_PATTERNS:
            if pat.match(candidate):
                return canonical
    return None


def is_inline_convert_pill_text(raw_text: str) -> bool:
    """Return True when `raw_text` is WeChat's inline `'Convert to text'` / `'转文字'` pill."""
    cleaned = " ".join(raw_text.strip().split())
    if not cleaned:
        return False
    if matches_menu_label(cleaned, _INLINE_CONVERT_PILL_LABELS):
        return True
    stripped = _LEADING_ERROR_GLYPH_RE.sub("", cleaned).strip().casefold()
    return stripped in _INLINE_CONVERT_PILL_LABELS


def _avatar_density(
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
    thresh = 8 if (bg_r + bg_g + bg_b) >= 540 else 14
    hits = 0
    total = 0
    for y in range(y0, y1, 2):
        for x in range(x0, x1, 2):
            r, g, b = px[x, y]
            total += 1
            if (
                abs(r - bg_r) >= thresh
                or abs(g - bg_g) >= thresh
                or abs(b - bg_b) >= thresh
            ):
                hits += 1
    return (hits / total) if total > 0 else 0.0


def _has_own_chat_avatar(
    px: Any,
    bg_rgb: tuple[int, int, int],
    rect: Rect,
    sender: str,
    clamped_ma: Rect,
    lane_left: int,
    lane_right: int,
    img_width: int,
    y_top: int,
    y_bot: int,
) -> bool:
    ay0 = max(y_top, int(rect.y) - 18)
    ay1 = min(y_bot, min(int(rect.bottom) + 4, int(rect.y) + 35))
    if ay1 - ay0 < 6:
        return False
    if sender == "OTHER":
        return (
            _avatar_density(
                px,
                bg_rgb,
                max(0, int(clamped_ma.x) + 14),
                max(0, min(lane_left - 2, int(clamped_ma.x) + 50)),
                ay0,
                ay1,
            )
            >= 0.08
        )
    if sender == "ME":
        return (
            _avatar_density(
                px,
                bg_rgb,
                min(img_width, max(lane_right + 8, int(clamped_ma.right) - 50)),
                min(img_width, int(clamped_ma.right) - 16),
                ay0,
                ay1,
            )
            >= 0.08
        )
    return False


def _has_distinct_lower_avatar(
    px: Any,
    bg_rgb: tuple[int, int, int],
    prev_bubble: DetectedBubble,
    lower_rect: Rect,
    clamped_ma: Rect,
    lane_left: int,
    lane_right: int,
    img_width: int,
    y_top: int,
    y_bot: int,
) -> bool:
    """Return True if `lower_rect` has its own chat avatar strictly below `prev_bubble`'s avatar."""
    prev_av_bottom = int(prev_bubble.rect.y) + (
        22 if prev_bubble.has_header_avatar is True else 38
    )
    ay0 = max(y_top, prev_av_bottom, int(lower_rect.y) - 4)
    ay1 = min(y_bot, max(ay0 + 18, int(lower_rect.y) + 34))
    if ay1 - ay0 < 6:
        return False
    left_av = _avatar_density(
        px,
        bg_rgb,
        max(0, int(clamped_ma.x) + 14),
        max(0, min(lane_left - 2, int(clamped_ma.x) + 50)),
        ay0,
        ay1,
    )
    right_av = _avatar_density(
        px,
        bg_rgb,
        min(img_width, max(lane_right + 8, int(clamped_ma.right) - 50)),
        min(img_width, int(clamped_ma.right) - 16),
        ay0,
        ay1,
    )
    return left_av >= 0.08 or right_av >= 0.08


def _trim_inline_convert_pill_from_bubble(
    px: Any,
    img_w: int,
    img_h: int,
    bg_rgb: tuple[int, int, int],
    rect: Rect,
    sender: str,
    inside_boxes: Sequence[OCRTextBox],
) -> tuple[Rect, list[OCRTextBox]]:
    """
    Filter out any inline `'Convert to text'` / `'转文字'` pill OCR box merged into `rect`
    and trim `rect` at the first `>= 3px` full-height canvas-background vertical seam if
    `detect_message_bubbles` horizontally bridged the voice bar with an unread red dot
    (`'●'`) and/or adjacent inline convert pill (even when full-frame OCR missed the pill text).
    """
    kept = [box for box in inside_boxes if not is_inline_convert_pill_text(box.text)]
    if rect.width <= 64.0:
        return rect, kept

    bg_r, bg_g, bg_b = bg_rgb
    thresh = 5 if (bg_r + bg_g + bg_b) >= 540 else 11
    y0 = max(0, int(rect.y) + 3)
    y1 = min(img_h, int(rect.bottom) - 3)
    if y1 - y0 < 10:
        return rect, kept
    tot_rows = max(1, (y1 - y0 + 1) // 2)

    def _is_canvas_col(x: int) -> bool:
        bg_rows = sum(
            1
            for y in range(y0, y1, 2)
            if max(
                abs(px[x, y][0] - bg_r),
                abs(px[x, y][1] - bg_g),
                abs(px[x, y][2] - bg_b),
            )
            < thresh
        )
        return (bg_rows / tot_rows) >= 0.85

    if sender == "OTHER":
        search_lo = max(0, int(rect.x) + 52)
        search_hi = min(img_w, int(rect.right) - 4)
        run = 0
        seam_start = -1
        for x in range(search_lo, search_hi):
            if _is_canvas_col(x):
                if run == 0:
                    seam_start = x
                run += 1
                if run >= 3:
                    break
            else:
                run = 0
                seam_start = -1
        if run >= 3 and seam_start > int(rect.x) + 50:
            trimmed = Rect(rect.x, rect.y, float(seam_start) - rect.x, rect.height)
            return (
                trimmed,
                [b for b in kept if trimmed.x - 2.0 <= b.rect.center[0] < float(seam_start)],
            )
    elif sender == "ME":
        search_lo = max(0, int(rect.x) + 4)
        search_hi = min(img_w - 1, int(rect.right) - 52)
        run = 0
        seam_end = -1
        for x in range(search_hi, search_lo - 1, -1):
            if _is_canvas_col(x):
                if run == 0:
                    seam_end = x + 1
                run += 1
                if run >= 3:
                    break
            else:
                run = 0
                seam_end = -1
        if run >= 3 and seam_end > 0 and (rect.right - float(seam_end)) > 50.0:
            trimmed = Rect(
                float(seam_end),
                rect.y,
                rect.right - float(seam_end),
                rect.height,
            )
            return (
                trimmed,
                [b for b in kept if float(seam_end) <= b.rect.center[0] <= trimmed.right + 2.0],
            )
    return rect, kept


def _sample_voice_surface(
    px: Any,
    img_w: int,
    img_h: int,
    rect: Rect,
    sender: str,
    exclude_boxes: Sequence[OCRTextBox],
) -> dict[str, float] | None:
    clamped = rect.clamp(float(img_w), float(img_h))
    bx0, by0 = max(0, int(clamped.x)), max(0, int(clamped.y))
    bx1, by1 = min(img_w, int(clamped.right)), min(img_h, int(clamped.bottom))
    bw, bh = bx1 - bx0, by1 - by0
    if bw < 20 or bh < 18:
        return None

    excl: list[tuple[int, int, int, int]] = [
        (
            int(b.rect.x) - 3,
            int(b.rect.y) - 2,
            int(b.rect.right) + 3,
            int(b.rect.bottom) + 2,
        )
        for b in exclude_boxes
    ]
    if sender == "OTHER":
        excl.append((bx0 + 6, by0 + 4, min(bx1, bx0 + 38), by1 - 4))
    elif sender == "ME":
        excl.append((max(bx0, bx1 - 38), by0 + 4, bx1 - 6, by1 - 4))

    def _excluded(x: int, y: int) -> bool:
        return any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in excl)

    surf: list[tuple[int, int, int]] = []
    all_pts: list[tuple[int, int, int]] = []
    step_x = max(2, bw // 22)
    step_y = max(2, bh // 14)
    for sy in range(by0 + 3, max(by0 + 4, by1 - 3), step_y):
        for sx in range(bx0 + 5, max(bx0 + 6, bx1 - 5), step_x):
            c = px[sx, sy]
            all_pts.append(c)
            if not _excluded(sx, sy):
                surf.append(c)
    if len(surf) < 6:
        surf = all_pts
    if not surf:
        return None

    rs = sorted(c[0] for c in surf)
    gs = sorted(c[1] for c in surf)
    bs = sorted(c[2] for c in surf)
    mid = len(surf) // 2
    med_r, med_g, med_b = rs[mid], gs[mid], bs[mid]

    greens = [c for c in surf if is_wechat_green_rgb(*c)]
    green_ratio = len(greens) / len(surf)
    if greens:
        gm = len(greens) // 2
        gr = sorted(c[0] for c in greens)[gm]
        gg = sorted(c[1] for c in greens)[gm]
        gb = sorted(c[2] for c in greens)[gm]
        green_uni = sum(
            1
            for r, g, b in greens
            if max(abs(r - gr), abs(g - gg), abs(b - gb)) <= 14
        ) / len(greens)
    else:
        green_uni = 0.0

    flat_ratio = sum(
        1
        for r, g, b in surf
        if max(abs(r - med_r), abs(g - med_g), abs(b - med_b)) <= 10
    ) / len(surf)
    light_neutral = sum(
        1
        for r, g, b in surf
        if ((r + g + b) / 3.0) >= 220.0 and (max(r, g, b) - min(r, g, b)) <= 14
    ) / len(surf)
    dark_neutral = sum(
        1
        for r, g, b in surf
        if 28.0 <= ((r + g + b) / 3.0) <= 74.0 and (max(r, g, b) - min(r, g, b)) <= 14
    ) / len(surf)
    colorful_ratio = sum(
        1 for r, g, b in surf if (max(r, g, b) - min(r, g, b)) >= 28
    ) / len(surf)

    pad_pts: list[tuple[int, int, int]] = []
    for py in (by0 + 3, by0 + 4, by1 - 5, by1 - 4):
        if by0 + 1 <= py < by1 - 1:
            for px_x in range(bx0 + 10, max(bx0 + 11, bx1 - 10), max(2, bw // 16)):
                pad_pts.append(px[px_x, py])
    pad_flat = (
        sum(
            1
            for r, g, b in pad_pts
            if max(abs(r - med_r), abs(g - med_g), abs(b - med_b)) <= 12
        )
        / len(pad_pts)
        if pad_pts
        else flat_ratio
    )

    ring_pts: list[tuple[int, int, int]] = []
    ix_in = min(4, max(2, bw // 12))
    iy_in = min(4, max(2, bh // 12))
    for sx in range(bx0 + 6, max(bx0 + 7, bx1 - 6), max(2, bw // 16)):
        ring_pts.append(px[sx, min(img_h - 1, by0 + iy_in)])
        ring_pts.append(px[sx, max(0, by1 - 1 - iy_in)])
    for sy in range(by0 + 6, max(by0 + 7, by1 - 6), max(2, bh // 16)):
        ring_pts.append(px[min(img_w - 1, bx0 + ix_in), sy])
        ring_pts.append(px[max(0, bx1 - 1 - ix_in), sy])

    if ring_pts:
        border_light_neutral = sum(
            1
            for r, g, b in ring_pts
            if ((r + g + b) / 3.0) >= 220.0 and (max(r, g, b) - min(r, g, b)) <= 14
        ) / len(ring_pts)
        border_dark_neutral = sum(
            1
            for r, g, b in ring_pts
            if 28.0 <= ((r + g + b) / 3.0) <= 74.0
            and (max(r, g, b) - min(r, g, b)) <= 14
        ) / len(ring_pts)
        border_green = sum(1 for c in ring_pts if is_wechat_green_rgb(*c)) / len(ring_pts)
        border_colorful = sum(
            1 for r, g, b in ring_pts if (max(r, g, b) - min(r, g, b)) >= 28
        ) / len(ring_pts)
    else:
        border_light_neutral = light_neutral
        border_dark_neutral = dark_neutral
        border_green = green_ratio
        border_colorful = colorful_ratio

    return {
        "green_ratio": green_ratio,
        "border_green_ratio": border_green,
        "green_uniformity": green_uni,
        "flat_ratio": flat_ratio,
        "pad_flat_ratio": pad_flat,
        "light_neutral_ratio": light_neutral,
        "dark_neutral_ratio": dark_neutral,
        "border_light_neutral": border_light_neutral,
        "border_dark_neutral": border_dark_neutral,
        "colorful_ratio": colorful_ratio,
        "border_colorful_ratio": border_colorful,
        "med_r": float(med_r),
        "med_g": float(med_g),
        "med_b": float(med_b),
    }


def _probe_ink_band(
    px: Any,
    img_w: int,
    img_h: int,
    x0: float,
    x1: float,
    y0: float,
    y1: float,
    med_rgb: tuple[float, float, float],
    fg_thresh: float,
) -> tuple[float, float, float, float]:
    """
    Measure `(fg_ratio, vertical_span_px, mean_y, high_chroma_fg_share)` inside `[x0..x1] x [y0..y1]`.
    """
    ix0 = max(0, int(round(x0)))
    ix1 = min(img_w, int(round(x1)))
    iy0 = max(0, int(round(y0)))
    iy1 = min(img_h, int(round(y1)))
    if ix1 - ix0 < 4 or iy1 - iy0 < 6:
        return (0.0, 0.0, (y0 + y1) * 0.5, 0.0)

    mr, mg, mb = med_rgb
    fg_hits = 0
    chroma_hits = 0
    total = 0
    min_fy = iy1
    max_fy = iy0 - 1
    sum_fy = 0.0
    for y in range(iy0, iy1):
        for x in range(ix0, ix1):
            r, g, b = px[x, y]
            total += 1
            if max(abs(r - mr), abs(g - mg), abs(b - mb)) >= fg_thresh:
                fg_hits += 1
                sum_fy += float(y)
                if y < min_fy:
                    min_fy = y
                if y > max_fy:
                    max_fy = y
                if (max(r, g, b) - min(r, g, b)) >= 32:
                    chroma_hits += 1
    if total == 0 or fg_hits == 0:
        return (0.0, 0.0, (y0 + y1) * 0.5, 0.0)
    span = float(max_fy - min_fy + 1)
    mean_y = sum_fy / fg_hits
    return (fg_hits / total, span, mean_y, chroma_hits / fg_hits)


def classify_voice_bar(
    rgb: Image.Image,
    px: Any,
    bg_rgb: tuple[int, int, int],
    bubble: DetectedBubble,
    prev_bubble: DetectedBubble | None,
    inside_boxes: Sequence[OCRTextBox],
    message_area: Rect,
    clamped_ma: Rect,
    lane_left: int,
    lane_right: int,
    y_top: int,
    y_bot: int,
    *,
    cg_image: Any = None,
) -> VoiceBarDetection | None:
    """
    Detect a native WeChat 4.x voice message bar (`ME` or `OTHER`), supporting EN / zh-Hans /
    zh-Hant, Light & Dark mode, `1.0x..1.5x` font scales, `500pt` narrow panes, and OCR-empty
    voice bars while rejecting short typed numbers, space-padded fake bars, stickers, and photos.
    """
    sender = bubble.sender
    if sender not in ("ME", "OTHER"):
        return None

    rect, voice_boxes = _trim_inline_convert_pill_from_bubble(
        px, rgb.width, rgb.height, bg_rgb, bubble.rect, sender, inside_boxes
    )
    if not (26.0 <= rect.height <= 54.0):
        return None

    lane_w = float(max(40, lane_right - lane_left))
    min_w = max(56.0, min(68.0, lane_w - 4.0))
    max_w = min(320.0, lane_w + 6.0)
    if not (min_w <= rect.width <= max_w):
        return None

    if (
        prev_bubble is not None
        and -2.0 <= (rect.y - prev_bubble.rect.bottom) <= 14.0
        and not _has_distinct_lower_avatar(
            px,
            bg_rgb,
            prev_bubble,
            rect,
            clamped_ma,
            lane_left,
            lane_right,
            rgb.width,
            y_top,
            y_bot,
        )
    ):
        return None

    stats = _sample_voice_surface(px, rgb.width, rgb.height, rect, sender, voice_boxes)
    if stats is None:
        return None

    is_light_canvas = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) >= 540
    if sender == "ME":
        if stats["green_ratio"] < 0.56 or stats["green_uniformity"] < 0.78:
            return None
    else:
        neutral_key = "light_neutral_ratio" if is_light_canvas else "dark_neutral_ratio"
        if (
            stats[neutral_key] < 0.74
            or stats["colorful_ratio"] >= 0.03
            or stats["flat_ratio"] < 0.74
        ):
            return None
    if stats["pad_flat_ratio"] < 0.84:
        return None

    med_rgb = (stats["med_r"], stats["med_g"], stats["med_b"])
    fg_thresh = 17.0 if is_light_canvas else 15.0

    non_empty_boxes = [b for b in voice_boxes if b.text and b.text.strip()]
    if non_empty_boxes:
        if len(non_empty_boxes) >= 2:
            outside_icon = [
                b
                for b in non_empty_boxes
                if (
                    b.rect.x >= rect.x + 21.0
                    if sender == "OTHER"
                    else b.rect.right <= rect.right - 21.0
                )
            ]
            if outside_icon and all(
                (
                    b.rect.right <= rect.x + 33.0
                    if sender == "OTHER"
                    else b.rect.x >= rect.right - 33.0
                )
                and _is_plausible_speaker_noise_box(b)
                for b in non_empty_boxes
                if b not in outside_icon
            ):
                non_empty_boxes = outside_icon

        merged_lines = _cluster_and_merge_lines(
            non_empty_boxes, cy_tolerance=7.0, max_gap=max(24.0, rect.width)
        )
        if len(merged_lines) != 1:
            return None
        ocr_line = merged_lines[0]
        near_icon_edge = (
            (ocr_line.rect.x - rect.x) <= 24.0
            if sender == "OTHER"
            else (rect.right - ocr_line.rect.right) <= 24.0
        )
        parsed = _parse_voice_duration_ocr(
            ocr_line.text, sender, allow_speaker_glued=near_icon_edge
        )
        if parsed is None:
            return None

        sec, has_quote, has_arc_noise = parsed

        base_w = expected_voice_bubble_width(sec)
        eff_expected = min(base_w, max(min_w, lane_w - 6.0))
        lo_factor = 0.72 if has_quote else 0.78
        w_lo = min(eff_expected * lo_factor, max(min_w, lane_w - 10.0))
        w_hi = min(max_w, max(base_w * 1.52 + 14.0, 102.0))
        if not (w_lo <= rect.width <= w_hi):
            return None

        leading_pad = (
            (ocr_line.rect.x - rect.x)
            if sender == "OTHER"
            else (rect.right - ocr_line.rect.right)
        )
        trailing_pad = (
            (rect.right - ocr_line.rect.right)
            if sender == "OTHER"
            else (ocr_line.rect.x - rect.x)
        )
        a2_width_ok = (
            (has_arc_noise and ocr_line.rect.width >= 23.0)
            or (has_quote and ocr_line.rect.width >= 27.0)
        ) and trailing_pad >= max(18.0, leading_pad + 10.0)

        # Verify speaker icon ink strictly outside the duration digits (Path A1) or
        # merged speaker+duration wide box (Path A2), blocking space-padded "18        ".
        icon_ok = False
        if sender == "OTHER":
            if (ocr_line.rect.x - rect.x) >= 22.0:
                fg_i, span_i, cy_i, chr_i = _probe_ink_band(
                    px,
                    rgb.width,
                    rgb.height,
                    rect.x + 8.0,
                    ocr_line.rect.x - 1.5,
                    rect.y + 5.0,
                    rect.bottom - 5.0,
                    med_rgb,
                    fg_thresh,
                )
                icon_ok = (
                    0.022 <= fg_i <= 0.50
                    and span_i >= 5.0
                    and abs(cy_i - rect.center[1]) <= 7.0
                    and chr_i <= 0.10
                )
            elif a2_width_ok:
                fg_i, span_i, cy_i, chr_i = _probe_ink_band(
                    px,
                    rgb.width,
                    rgb.height,
                    rect.x + 8.0,
                    rect.x + 32.0,
                    rect.y + 5.0,
                    rect.bottom - 5.0,
                    med_rgb,
                    fg_thresh,
                )
                icon_ok = (
                    0.022 <= fg_i <= 0.50
                    and span_i >= 5.0
                    and abs(cy_i - rect.center[1]) <= 7.0
                    and chr_i <= 0.10
                )
        else:
            if (rect.right - ocr_line.rect.right) >= 22.0:
                fg_i, span_i, cy_i, _ = _probe_ink_band(
                    px,
                    rgb.width,
                    rgb.height,
                    ocr_line.rect.right + 1.5,
                    rect.right - 8.0,
                    rect.y + 5.0,
                    rect.bottom - 5.0,
                    med_rgb,
                    fg_thresh,
                )
                icon_ok = (
                    0.022 <= fg_i <= 0.50
                    and span_i >= 5.0
                    and abs(cy_i - rect.center[1]) <= 7.0
                )
            elif a2_width_ok:
                fg_i, span_i, cy_i, _ = _probe_ink_band(
                    px,
                    rgb.width,
                    rgb.height,
                    rect.right - 32.0,
                    rect.right - 8.0,
                    rect.y + 5.0,
                    rect.bottom - 5.0,
                    med_rgb,
                    fg_thresh,
                )
                icon_ok = (
                    0.022 <= fg_i <= 0.50
                    and span_i >= 5.0
                    and abs(cy_i - rect.center[1]) <= 7.0
                )
        if not icon_ok:
            return None

        if rect.width >= 68.0:
            if sender == "OTHER":
                tx0 = max(
                    rect.x + 60.0,
                    ocr_line.rect.right + 4.0,
                    rect.right - min(rect.width * 0.42, rect.width - 56.0),
                )
                tx1 = rect.right - 7.0
            else:
                tx0 = rect.x + 7.0
                tx1 = min(
                    rect.right - 60.0,
                    ocr_line.rect.x - 4.0,
                    rect.x + min(rect.width * 0.42, rect.width - 56.0),
                )
            if tx1 - tx0 >= 10.0:
                fg_t, _, _, _ = _probe_ink_band(
                    px,
                    rgb.width,
                    rgb.height,
                    tx0,
                    tx1,
                    rect.y + 5.0,
                    rect.bottom - 5.0,
                    med_rgb,
                    fg_thresh,
                )
                if fg_t > 0.025:
                    return None

        return VoiceBarDetection(rect=rect, duration_sec=sec)

    # Path B: OCR missed the short duration string (`voice_boxes` empty).
    if not (
        26.0 <= rect.height <= 54.0
        and rect.width >= max(68.0, min_w)
        and (rect.width / max(1.0, rect.height)) >= 1.72
    ):
        return None

    has_avatar = (
        bubble.has_header_avatar is not None
        if sender == "OTHER" and bubble.has_header_avatar is not None
        else False
    ) or _has_own_chat_avatar(
        px,
        bg_rgb,
        rect,
        sender,
        clamped_ma,
        lane_left,
        lane_right,
        rgb.width,
        y_top,
        y_bot,
    )
    if not has_avatar:
        return None

    if sender == "OTHER":
        ix0, ix1 = rect.x + 8.0, rect.x + 34.0
        tail_w = max(16.0, min(rect.width * 0.36, rect.width - 56.0))
        tx0, tx1 = rect.right - 7.0 - tail_w, rect.right - 7.0
    else:
        ix0, ix1 = rect.right - 34.0, rect.right - 8.0
        tail_w = max(16.0, min(rect.width * 0.36, rect.width - 56.0))
        tx0, tx1 = rect.x + 7.0, rect.x + 7.0 + tail_w

    fg_i, span_i, cy_i, chr_i = _probe_ink_band(
        px,
        rgb.width,
        rgb.height,
        ix0,
        ix1,
        rect.y + 5.0,
        rect.bottom - 5.0,
        med_rgb,
        fg_thresh,
    )
    if not (
        0.028 <= fg_i <= 0.45
        and span_i >= 6.0
        and abs(cy_i - rect.center[1]) <= 6.5
        and (sender == "ME" or chr_i <= 0.06)
    ):
        return None

    fg_t, _, _, _ = _probe_ink_band(
        px,
        rgb.width,
        rgb.height,
        tx0,
        tx1,
        rect.y + 5.0,
        rect.bottom - 5.0,
        med_rgb,
        fg_thresh,
    )
    if fg_t > 0.015 or (fg_i - fg_t) < 0.024:
        return None

    recovered_sec: int | None = None
    if cg_image is not None:
        try:
            tmp_snap = WindowSnapshot(
                window_id=0,
                title="WeChat",
                bounds=Rect(0.0, 0.0, float(rgb.width), float(rgb.height)),
                cg_image=cg_image,
                image_1x=rgb,
            )
            sub_boxes = [b for b in ocr_region(tmp_snap, rect) if b.text and b.text.strip()]
            if sub_boxes:
                if len(sub_boxes) >= 2:
                    outside_sub = [
                        b
                        for b in sub_boxes
                        if (
                            b.rect.x >= rect.x + 21.0
                            if sender == "OTHER"
                            else b.rect.right <= rect.right - 21.0
                        )
                    ]
                    if outside_sub and all(
                        _is_plausible_speaker_noise_box(b)
                        for b in sub_boxes
                        if b not in outside_sub
                    ):
                        sub_boxes = outside_sub
                sub_lines = _cluster_and_merge_lines(
                    sub_boxes, cy_tolerance=7.0, max_gap=max(24.0, rect.width)
                )
                if len(sub_lines) == 1:
                    parsed_sub = _parse_voice_duration_ocr(
                        sub_lines[0].text, sender, allow_speaker_glued=True
                    )
                    if parsed_sub is not None:
                        recovered_sec = parsed_sub[0]
        except Exception:  # noqa: BLE001
            recovered_sec = None

    return VoiceBarDetection(rect=rect, duration_sec=recovered_sec)


def _is_neutral_non_green_subbubble(
    px: Any,
    img_w: int,
    img_h: int,
    bg_rgb: tuple[int, int, int],
    parent_bubble: DetectedBubble,
    parent_anchor_rect: Rect,
    parent_sender: str,
    cand_bubble: DetectedBubble,
    cand_boxes: Sequence[OCRTextBox],
    all_ocr_boxes: Sequence[OCRTextBox],
    owned_pair_ids: set[int],
    clamped_ma: Rect,
    lane_left: int,
    lane_right: int,
    y_top: int,
    y_bot: int,
    *,
    max_gap: float = 15.0,
) -> bool:
    """
    Verify whether `cand_bubble` is WeChat's avatarless neutral non-green sub-bubble
    (expanded voice transcript or WeChat translation) attached directly under `parent_anchor_rect`.
    """
    v_gap = cand_bubble.rect.y - parent_anchor_rect.bottom
    if not (-2.0 <= v_gap <= max_gap):
        return False

    lane_w = float(max(40, lane_right - lane_left))
    if cand_bubble.rect.width > min(lane_w + 10.0, 420.0):
        return False

    # Same-side edge alignment accounting for WeChat's ~6pt beak indent on the voice bar
    # (never checking `cand_bubble.sender == parent_sender` because wide ME neutral sub-bubbles
    # on narrow panes are classified as OTHER by single-bubble heuristics).
    if parent_sender == "OTHER":
        if not (-5.0 <= (cand_bubble.rect.x - parent_anchor_rect.x) <= 16.0):
            return False
    elif parent_sender == "ME":
        if not (-5.0 <= (parent_anchor_rect.right - cand_bubble.rect.right) <= 16.0):
            return False
    else:
        return False

    if _has_distinct_lower_avatar(
        px,
        bg_rgb,
        parent_bubble,
        cand_bubble.rect,
        clamped_ma,
        lane_left,
        lane_right,
        img_w,
        y_top,
        y_bot,
    ):
        return False

    gap_has_bare_text = any(
        id(box) not in owned_pair_ids
        and box.text
        and box.text.strip()
        and (parent_anchor_rect.bottom - 1.0)
        <= box.rect.center[1]
        <= (cand_bubble.rect.y + 1.0)
        for box in all_ocr_boxes
    )
    if gap_has_bare_text:
        return False

    stats = _sample_voice_surface(
        px, img_w, img_h, cand_bubble.rect, "OTHER", cand_boxes
    )
    if stats is None or stats["green_ratio"] >= 0.10:
        return False

    is_light_canvas = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) >= 540
    neutral_key = "light_neutral_ratio" if is_light_canvas else "dark_neutral_ratio"
    if not cand_boxes:
        # Zero-OCR 1x polling path: immune to multi-line text-row stride aliasing by
        # also checking the 4-side inner padding border ring where glyph strokes never reach.
        border_key = "border_light_neutral" if is_light_canvas else "border_dark_neutral"
        return (
            stats["border_green_ratio"] < 0.10
            and stats["border_colorful_ratio"] < 0.05
            and (stats[neutral_key] >= 0.65 or stats[border_key] >= 0.78)
        )
    return stats[neutral_key] >= 0.65 and stats["colorful_ratio"] < 0.05


def is_top_clipped_orphan_subbubble(
    rgb: Image.Image,
    px: Any,
    bg_rgb: tuple[int, int, int],
    group: BubbleCompositeGroup,
    all_bubbles: Sequence[DetectedBubble],
    bare_lines: Sequence[OCRTextBox],
    message_area: Rect,
    clamped_ma: Rect,
    lane_left: int,
    lane_right: int,
    y_top: int,
    y_bot: int,
) -> bool:
    """
    Detect an orphaned neutral voice transcript/translation sub-bubble at the very top of
    `message_area` whose parent `<22pt`-clipped voice bar was omitted by `detect_message_bubbles`,
    without dropping genuine top messages that happen to use low-contrast avatars.
    """
    if group.is_voice:
        return False
    rect = group.union_rect
    if not (
        message_area.y + 4.0 < rect.y <= message_area.y + 54.0
        and rect.height < message_area.height * 0.72
    ):
        return False

    # Never drop if a visible group sender nickname sits right above `rect`.
    if any(
        6.0 <= ln.rect.height <= 22.0
        and -2.0 <= (rect.y - ln.rect.bottom) <= 14.0
        and abs(ln.rect.x - rect.x) <= 24.0
        for ln in bare_lines
    ):
        return False

    stats = _sample_voice_surface(
        px, rgb.width, rgb.height, rect, "OTHER", group.inside_boxes
    )
    if stats is None or stats["green_ratio"] >= 0.10:
        return False
    is_light_canvas = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) >= 540
    neutral_key = "light_neutral_ratio" if is_light_canvas else "dark_neutral_ratio"
    if stats[neutral_key] < 0.70:
        return False

    # Start avatar scan strictly at `rect.y` so a `<22pt` clipped parent voice bar's
    # clipped avatar in `[message_area.y, rect.y - 4]` never masquerades as `rect`'s avatar.
    ay0 = max(y_top, int(rect.y))
    ay1 = min(y_bot, int(rect.y) + 34)
    left_av = _avatar_density(
        px,
        bg_rgb,
        max(0, int(clamped_ma.x) + 14),
        max(0, min(lane_left - 2, int(clamped_ma.x) + 50)),
        ay0,
        ay1,
    )
    right_av = _avatar_density(
        px,
        bg_rgb,
        min(rgb.width, max(lane_right + 8, int(clamped_ma.right) - 50)),
        min(rgb.width, int(clamped_ma.right) - 16),
        ay0,
        ay1,
    )
    if left_av >= 0.06 or right_av >= 0.06:
        return False

    # Criterion 1: `<22pt` clipped parent bubble remnant physically present in `[y_top, rect.y - 2]`
    # separated by `>= 2` canvas-colored gap rows and side-aligned with `rect.x` or `rect.right`.
    bg_r, bg_g, bg_b = bg_rgb
    thresh = 4 if is_light_canvas else 11
    scan_y0 = max(0, int(message_area.y) + 1)
    scan_y1 = min(rgb.height, int(rect.y))
    if scan_y1 - scan_y0 >= 4 and lane_right - lane_left >= 40:
        remnant_spans: list[tuple[int, int]] = []
        gap_rows_below = 0
        saw_remnant = False
        remnant_top_y = scan_y1
        for ry in range(scan_y1 - 1, scan_y0 - 1, -1):
            first_fg = -1
            last_fg = -1
            fg_cnt = 0
            for rx in range(lane_left, lane_right):
                r, g, b = px[rx, ry]
                if (
                    abs(r - bg_r) >= thresh
                    or abs(g - bg_g) >= thresh
                    or abs(b - bg_b) >= thresh
                ):
                    fg_cnt += 1
                    if first_fg < 0:
                        first_fg = rx
                    last_fg = rx
            span_w = (last_fg - first_fg + 1) if first_fg >= 0 else 0
            is_fill = span_w >= 52 and (fg_cnt / max(1, span_w)) >= 0.80
            if not is_fill:
                if not saw_remnant:
                    gap_rows_below += 1
            else:
                saw_remnant = True
                remnant_top_y = ry
                remnant_spans.append((first_fg, last_fg + 1))

        if (
            len(remnant_spans) >= 2
            and 2 <= gap_rows_below <= 14
            and remnant_top_y <= scan_y0 + 4
        ):
            rem_x0 = sorted(s[0] for s in remnant_spans)[len(remnant_spans) // 2]
            rem_x1 = sorted(s[1] for s in remnant_spans)[len(remnant_spans) // 2]
            if (
                abs(float(rem_x0) - rect.x) <= 16.0
                or abs(float(rem_x1) - rect.right) <= 16.0
            ):
                return True

    # Criterion 2: parent bar scrolled completely above `message_area.y` (`0pt` visible),
    # leaving `B_bot` at `ma.y + 4 < rect.y <= ma.y + 12.5` with zero avatar while other
    # bubbles on the same frame prove avatars are normally visible in this session.
    if rect.y <= message_area.y + 12.5 and any(
        _has_own_chat_avatar(
            px,
            bg_rgb,
            other_b.rect,
            other_b.sender,
            clamped_ma,
            lane_left,
            lane_right,
            rgb.width,
            y_top,
            y_bot,
        )
        for other_b in all_bubbles[1:]
        if other_b.sender in ("ME", "OTHER")
    ):
        return True

    return False


def group_bubbles_with_voice_transcripts(
    image_1x: Image.Image,
    bg_rgb: tuple[int, int, int],
    bubbles: Sequence[DetectedBubble],
    inside_by_idx: Sequence[Sequence[OCRTextBox]],
    ocr_boxes: Sequence[OCRTextBox],
    message_area: Rect,
    unwrap_lines_fn: Callable[[Sequence[OCRTextBox], Rect, Rect], tuple[str, set[int]]],
    *,
    cg_image: Any = None,
) -> list[BubbleCompositeGroup]:
    """
    Group detected bubbles into `BubbleCompositeGroup` records before top/bottom viewport
    clipping, fusing each voice bar `B_top` with its optional neutral transcript sub-bubble
    `B_bot` (`Page 0` loading / `Page 1` transcribed / `Page 2` error) and optional 3rd
    WeChat translation sub-bubble `B_trans`.
    """
    if not bubbles:
        return []
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return [
            BubbleCompositeGroup(
                primary_index=idx,
                consumed_indices=(idx,),
                sender=b.sender,
                union_rect=b.rect,
                inside_boxes=tuple(inside_by_idx[idx]),
            )
            for idx, b in enumerate(bubbles)
        ]

    clamped_ma = message_area.clamp(float(rgb.width), float(rgb.height))
    avatar_gutter = min(58, max(40, (int(clamped_ma.width) - 44) // 2))
    lane_left = max(0, int(clamped_ma.x) + avatar_gutter)
    lane_right = min(rgb.width, int(clamped_ma.right) - avatar_gutter)
    y_top = max(0, int(clamped_ma.y) + 1)
    y_bot = min(rgb.height, int(clamped_ma.bottom) - 1)

    def _is_standalone_convert_pill(idx: int) -> bool:
        b = bubbles[idx]
        if b.rect.height > 38.0 or b.rect.width > 140.0:
            return False
        boxes = [x for x in inside_by_idx[idx] if x.text and x.text.strip()]
        if not boxes:
            return False
        lines = _cluster_and_merge_lines(
            boxes, cy_tolerance=7.0, max_gap=max(24.0, b.rect.width)
        )
        if len(lines) != 1 or not is_inline_convert_pill_text(lines[0].text):
            return False
        return not _has_own_chat_avatar(
            px,
            bg_rgb,
            b.rect,
            b.sender,
            clamped_ma,
            lane_left,
            lane_right,
            rgb.width,
            y_top,
            y_bot,
        )

    groups: list[BubbleCompositeGroup] = []
    n = len(bubbles)
    i = 0
    while i < n:
        if _is_standalone_convert_pill(i):
            i += 1
            continue

        cur_b = bubbles[i]
        prev_b = bubbles[i - 1] if i > 0 else None
        v_det = classify_voice_bar(
            rgb,
            px,
            bg_rgb,
            cur_b,
            prev_b,
            inside_by_idx[i],
            message_area,
            clamped_ma,
            lane_left,
            lane_right,
            y_top,
            y_bot,
            cg_image=cg_image,
        )
        if v_det is None:
            groups.append(
                BubbleCompositeGroup(
                    primary_index=i,
                    consumed_indices=(i,),
                    sender=cur_b.sender,
                    union_rect=cur_b.rect,
                    inside_boxes=tuple(inside_by_idx[i]),
                )
            )
            i += 1
            continue

        bar_rect = v_det.rect
        dur = v_det.duration_sec
        placeholder = format_voice_placeholder(dur)
        consumed = [i]
        j = i + 1
        while j < n and _is_standalone_convert_pill(j):
            consumed.append(j)
            j += 1

        voice_state: VoiceState = "collapsed"
        voice_transcribed = False
        voice_text = placeholder
        voice_error: str | None = None
        transcript_rect: Rect | None = None
        transcript_boxes: tuple[OCRTextBox, ...] = tuple(inside_by_idx[i])
        union_x0 = bar_rect.x
        union_y0 = bar_rect.y
        union_x1 = bar_rect.right
        union_y1 = bar_rect.bottom

        if j < n:
            bot_b = bubbles[j]
            bot_inside = inside_by_idx[j]
            owned_ids = {id(x) for x in inside_by_idx[i]} | {id(x) for x in bot_inside}
            bot_is_voice = (
                classify_voice_bar(
                    rgb,
                    px,
                    bg_rgb,
                    bot_b,
                    cur_b,
                    bot_inside,
                    message_area,
                    clamped_ma,
                    lane_left,
                    lane_right,
                    y_top,
                    y_bot,
                )
                is not None
            )
            if not bot_is_voice and _is_neutral_non_green_subbubble(
                px,
                rgb.width,
                rgb.height,
                bg_rgb,
                cur_b,
                bar_rect,
                cur_b.sender,
                bot_b,
                bot_inside,
                ocr_boxes,
                owned_ids,
                clamped_ma,
                lane_left,
                lane_right,
                y_top,
                y_bot,
            ):
                consumed.append(j)
                transcript_rect = bot_b.rect
                union_x0 = min(union_x0, bot_b.rect.x)
                union_y0 = min(union_y0, bot_b.rect.y)
                union_x1 = max(union_x1, bot_b.rect.right)
                union_y1 = max(union_y1, bot_b.rect.bottom)

                non_empty_bot = [x for x in bot_inside if x.text and x.text.strip()]
                bot_lines = (
                    _cluster_and_merge_lines(
                        non_empty_bot,
                        cy_tolerance=7.0,
                        max_gap=max(24.0, bot_b.rect.width),
                    )
                    if non_empty_bot
                    else []
                )
                bot_text = (
                    unwrap_lines_fn(bot_lines, bot_b.rect, message_area)[0].strip()
                    if bot_lines
                    else ""
                )
                err_txt = match_voice_error_text(bot_text) if bot_text else None
                if err_txt is not None:
                    voice_state = "error"
                    voice_transcribed = False
                    voice_error = err_txt
                    voice_text = placeholder
                    transcript_boxes = tuple(bot_lines)
                elif not bot_text or _VOICE_LOADING_TEXT_RE.match(bot_text):
                    voice_state = "loading"
                    voice_transcribed = False
                    voice_text = placeholder
                    transcript_boxes = tuple(inside_by_idx[i])
                else:
                    voice_state = "transcribed"
                    voice_transcribed = True
                    voice_text = bot_text
                    transcript_boxes = tuple(bot_lines)

                # Optionally absorb a 3rd WeChat translation sub-bubble directly under `B_bot`.
                k = j + 1
                if k < n:
                    tr_b = bubbles[k]
                    tr_inside = inside_by_idx[k]
                    tr_owned = owned_ids | {id(x) for x in tr_inside}
                    if _is_neutral_non_green_subbubble(
                        px,
                        rgb.width,
                        rgb.height,
                        bg_rgb,
                        bot_b,
                        bot_b.rect,
                        cur_b.sender,
                        tr_b,
                        tr_inside,
                        ocr_boxes,
                        tr_owned,
                        clamped_ma,
                        lane_left,
                        lane_right,
                        y_top,
                        y_bot,
                        max_gap=14.0,
                    ):
                        tr_non_empty = [
                            x for x in tr_inside if x.text and x.text.strip()
                        ]
                        tr_lines = (
                            _cluster_and_merge_lines(
                                tr_non_empty,
                                cy_tolerance=7.0,
                                max_gap=max(24.0, tr_b.rect.width),
                            )
                            if tr_non_empty
                            else []
                        )
                        tr_text = (
                            unwrap_lines_fn(tr_lines, tr_b.rect, message_area)[0].strip()
                            if tr_lines
                            else ""
                        )
                        is_tr_spinner = (
                            not tr_text
                            and tr_b.rect.width <= 76.0
                            and tr_b.rect.height <= 56.0
                        )
                        if is_tr_spinner or _WECHAT_TRANSLATE_FOOTER_RE.search(tr_text):
                            consumed.append(k)
                            union_x0 = min(union_x0, tr_b.rect.x)
                            union_y0 = min(union_y0, tr_b.rect.y)
                            union_x1 = max(union_x1, tr_b.rect.right)
                            union_y1 = max(union_y1, tr_b.rect.bottom)

        groups.append(
            BubbleCompositeGroup(
                primary_index=i,
                consumed_indices=tuple(consumed),
                sender=cur_b.sender,
                union_rect=Rect(
                    union_x0,
                    union_y0,
                    union_x1 - union_x0,
                    union_y1 - union_y0,
                ),
                inside_boxes=transcript_boxes,
                is_voice=True,
                voice_duration_sec=dur,
                voice_state=voice_state,
                voice_transcribed=voice_transcribed,
                voice_text=voice_text,
                voice_error=voice_error,
                voice_bar_rect=bar_rect,
                transcript_rect=transcript_rect,
            )
        )
        i = consumed[-1] + 1

    return groups


def find_voice_related_bubble_indices(
    image_1x: Image.Image,
    bg_rgb: tuple[int, int, int],
    bubbles: Sequence[DetectedBubble],
    inside_by_idx: Sequence[Sequence[OCRTextBox]],
    ocr_boxes: Sequence[OCRTextBox],
    bare_lines: Sequence[OCRTextBox],
    message_area: Rect,
    unwrap_lines_fn: Callable[[Sequence[OCRTextBox], Rect, Rect], tuple[str, set[int]]],
    *,
    cg_image: Any = None,
) -> set[int]:
    """
    Return all indices in `bubbles` belonging to voice bars, their expanded neutral
    transcript/translation sub-bubbles, standalone convert pills, or top-clipped orphan
    transcript sub-bubbles (used by `download_chat_media` to skip non-media voice widgets).
    """
    groups = group_bubbles_with_voice_transcripts(
        image_1x,
        bg_rgb,
        bubbles,
        inside_by_idx,
        ocr_boxes,
        message_area,
        unwrap_lines_fn,
        cg_image=cg_image,
    )
    grouped_all: set[int] = set()
    voice_idxs: set[int] = set()
    for g in groups:
        grouped_all.update(g.consumed_indices)
        if g.is_voice:
            voice_idxs.update(g.consumed_indices)
    for idx in range(len(bubbles)):
        if idx not in grouped_all:
            voice_idxs.add(idx)

    if groups:
        rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
        px = rgb.load()
        if px is not None:
            clamped_ma = message_area.clamp(float(rgb.width), float(rgb.height))
            avatar_gutter = min(58, max(40, (int(clamped_ma.width) - 44) // 2))
            lane_left = max(0, int(clamped_ma.x) + avatar_gutter)
            lane_right = min(rgb.width, int(clamped_ma.right) - avatar_gutter)
            y_top = max(0, int(clamped_ma.y) + 1)
            y_bot = min(rgb.height, int(clamped_ma.bottom) - 1)
            check_g_idx = 0
            if (
                not groups[0].is_voice
                and groups[0].union_rect.y <= message_area.y + 4.0
                and groups[0].union_rect.height < 38.0
                and len(groups) >= 2
                and not groups[1].is_voice
            ):
                check_g_idx = 1
            if not groups[check_g_idx].is_voice and is_top_clipped_orphan_subbubble(
                rgb,
                px,
                bg_rgb,
                groups[check_g_idx],
                bubbles,
                bare_lines,
                message_area,
                clamped_ma,
                lane_left,
                lane_right,
                y_top,
                y_bot,
            ):
                if check_g_idx == 1:
                    voice_idxs.update(groups[0].consumed_indices)
                voice_idxs.update(groups[check_g_idx].consumed_indices)

    return voice_idxs


def is_top_clipped_orphan_located_message(
    image_1x: Image.Image,
    bg_rgb: tuple[int, int, int],
    rect: Rect,
    line_boxes: Sequence[OCRTextBox],
    all_located_rects_and_senders: Sequence[tuple[Rect, str]],
    message_area: Rect,
) -> bool:
    """
    Lightweight top-clipped orphan voice sub-bubble check for `reply_to_messages_by_chat`
    when `drop_top_clipped=False`: returns True when `rect` near `message_area.y` is an
    avatarless neutral sub-bubble under a `<22pt` clipped parent voice bar (so quoting
    must scroll up one frame to reveal the quotable parent `voice_bar_rect`).
    """
    if not (
        message_area.y + 4.0 < rect.y <= message_area.y + 54.0
        and rect.height < message_area.height * 0.72
    ):
        return False
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return False
    clamped_ma = message_area.clamp(float(rgb.width), float(rgb.height))
    avatar_gutter = min(58, max(40, (int(clamped_ma.width) - 44) // 2))
    lane_left = max(0, int(clamped_ma.x) + avatar_gutter)
    lane_right = min(rgb.width, int(clamped_ma.right) - avatar_gutter)
    y_top = max(0, int(clamped_ma.y) + 1)
    y_bot = min(rgb.height, int(clamped_ma.bottom) - 1)

    @dataclass(frozen=True)
    class _StubBubble:
        rect: Rect
        sender: Any
        has_header_avatar: bool | None = None

    stub_group = BubbleCompositeGroup(
        primary_index=0,
        consumed_indices=(0,),
        sender="OTHER",
        union_rect=rect,
        inside_boxes=tuple(line_boxes),
    )
    stub_all = [_StubBubble(r, s) for r, s in all_located_rects_and_senders]
    return is_top_clipped_orphan_subbubble(
        rgb,
        px,
        bg_rgb,
        stub_group,
        stub_all,  # type: ignore[arg-type]
        (),
        message_area,
        clamped_ma,
        lane_left,
        lane_right,
        y_top,
        y_bot,
    )


_VOICE_MENU_ICON_PREFIX_RE = re.compile(
    r"^(?:[\(\[（［]?[^\s\(\)\[\]（）［］]{1,3}[\)\]）］]?)\s+"
)


def _matches_voice_menu_label(text: str, labels: frozenset[str]) -> bool:
    """
    Match a context-menu OCR string against `labels`, handling 1x/2x leading menu SVG
    glyphs that Vision OCR renders as CJK or bracketed tokens (e.g. `'文 Audio to Text'`,
    `'[文] Convert to text'`, `'® 语音转文字'`).
    """
    if matches_menu_label(text, labels):
        return True
    cleaned = " ".join(text.strip().strip("….").split())
    if not cleaned:
        return False
    if cleaned.casefold() in labels:
        return True
    stripped = _VOICE_MENU_ICON_PREFIX_RE.sub("", cleaned).strip("….").strip()
    return bool(stripped) and stripped.casefold() in labels


def _merge_menu_row_boxes(boxes: Sequence[OCRTextBox]) -> list[OCRTextBox]:
    """Return raw `boxes` plus row-merged multi-token menu lines so split words still match."""
    non_empty = [b for b in boxes if b.text and b.text.strip()]
    if len(non_empty) <= 1:
        return non_empty
    merged = _cluster_and_merge_lines(non_empty, cy_tolerance=6.0, max_gap=26.0)
    out = list(merged)
    seen = {(b.text, b.rect) for b in out}
    for b in non_empty:
        key = (b.text, b.rect)
        if key not in seen:
            out.append(b)
    return out


def _poll_context_menu_boxes(
    pid: int,
    pre_overlay_ids: set[int],
    click_sx: float,
    click_sy: float,
    sibling_labels: frozenset[str],
    target_labels_list: Sequence[frozenset[str]],
    *,
    timeout: float = 1.1,
    pre_main_snapshot: WindowSnapshot | None = None,
    find_window_fn: Callable[[int], dict[str, Any]] | None = None,
    capture_fn: Callable[[dict[str, Any]], WindowSnapshot] | None = None,
    ocr_fn: Callable[..., list[OCRTextBox]] | None = None,
) -> tuple[WindowSnapshot | None, list[OCRTextBox], bool]:
    """
    Poll for a newly opened WeChat right-click context menu (overlay `CGWindow` first,
    main-window crop fallback requiring a sibling action label) and return
    `(menu_snapshot, menu_boxes, menu_detected)`.
    """
    eff_find = find_window_fn or find_main_wechat_window
    eff_cap = capture_fn or capture_window
    eff_ocr = ocr_fn or ocr_region
    deadline = time.monotonic() + timeout
    max_polls = max(2, int(timeout / 0.10) + 2)
    last_neg_sig: bytes | None = None
    all_targets = frozenset().union(*target_labels_list)

    for _ in range(max_polls):
        overlays = list_wechat_overlay_windows(
            pid,
            min_width=56.0,
            min_height=28.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_overlay_ids,
        )
        near_overlays = []
        for ov in overlays:
            b: Rect = ov["bounds"]
            dx = max(0.0, b.x - click_sx, click_sx - b.right)
            dy = max(0.0, b.y - click_sy, click_sy - b.bottom)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= 130.0 and b.width <= 360.0 and b.height <= 580.0:
                near_overlays.append((dist, ov))
        near_overlays.sort(key=lambda item: item[0])

        for _, ov in near_overlays:
            ov_snap = eff_cap(ov)
            ov_boxes = _merge_menu_row_boxes(eff_ocr(ov_snap))
            logger.debug(
                "Voice context menu overlay wid=%s OCR: %s",
                ov.get("window_id"),
                [x.text for x in ov_boxes],
            )
            has_sib = any(
                _matches_voice_menu_label(x.text, sibling_labels) for x in ov_boxes
            )
            has_tgt = any(
                _matches_voice_menu_label(x.text, all_targets) for x in ov_boxes
            )
            if has_sib or has_tgt:
                return (ov_snap, ov_boxes, True)

        main_win = eff_find(pid)
        main_snap = eff_cap(main_win)
        lx = click_sx - main_snap.bounds.x
        ly = click_sy - main_snap.bounds.y
        crop_reg = Rect(lx - 165.0, ly - 230.0, 330.0, 460.0).clamp(
            main_snap.bounds.width, main_snap.bounds.height
        )
        if crop_reg.width >= 60.0 and crop_reg.height >= 40.0:
            crop_sig = compute_region_signature(main_snap.image_1x, crop_reg)
            pre_crop_sig = (
                compute_region_signature(pre_main_snapshot.image_1x, crop_reg)
                if pre_main_snapshot is not None
                and pre_main_snapshot.image_1x.size == main_snap.image_1x.size
                else None
            )
            if not signatures_match(crop_sig, pre_crop_sig) and not signatures_match(
                crop_sig, last_neg_sig
            ):
                crop_boxes = _merge_menu_row_boxes(eff_ocr(main_snap, crop_reg))
                sib_boxes = [
                    x
                    for x in crop_boxes
                    if _matches_voice_menu_label(x.text, sibling_labels)
                ]
                tgt_boxes = [
                    x
                    for x in crop_boxes
                    if _matches_voice_menu_label(x.text, all_targets)
                ]
                aligned_sibs = [
                    sb
                    for sb in sib_boxes
                    if any(abs(sb.rect.x - tb.rect.x) <= 36.0 for tb in tgt_boxes)
                ]
                if aligned_sibs:
                    aligned_boxes = [
                        x
                        for x in crop_boxes
                        if any(abs(x.rect.x - sb.rect.x) <= 36.0 for sb in aligned_sibs)
                    ]
                    logger.debug(
                        "Voice context menu main-crop OCR: %s",
                        [x.text for x in aligned_boxes],
                    )
                    return (main_snap, aligned_boxes, True)
                last_neg_sig = crop_sig

        if time.monotonic() >= deadline:
            break
        time.sleep(0.10)

    return (None, [], False)


def copy_transcript_subbubble_text(
    pid: int,
    snapshot: WindowSnapshot,
    transcript_rect: Rect,
    message_area: Rect,
    *,
    pasteboard_factory: Callable[[], Any] | None = None,
    find_window_fn: Callable[[int], dict[str, Any]] | None = None,
    capture_fn: Callable[[dict[str, Any]], WindowSnapshot] | None = None,
    ocr_fn: Callable[..., list[OCRTextBox]] | None = None,
) -> str | None:
    """
    Right-click `transcript_rect` inside `preserve_general_pasteboard()` and click
    `Copy` / `复制` / `複製` on WeChat's `'transcribe'` menu to retrieve 100% lossless
    UTF-8 transcript text (even when `transcript_rect` is partially viewport-clipped).
    """
    vx0 = max(message_area.x + 8.0, transcript_rect.x + 6.0)
    vx1 = min(message_area.right - 8.0, transcript_rect.right - 6.0)
    vy0 = max(message_area.y + 8.0, transcript_rect.y + 6.0)
    vy1 = min(message_area.bottom - 8.0, transcript_rect.bottom - 6.0)
    if vx1 <= vx0 or vy1 <= vy0:
        return None

    rc_lx = (vx0 + vx1) * 0.5
    rc_ly = (vy0 + vy1) * 0.5
    rc_sx, rc_sy = snapshot.to_screen_point(rc_lx, rc_ly)

    pb = (
        pasteboard_factory()
        if pasteboard_factory is not None
        else AppKit.NSPasteboard.generalPasteboard()
    )
    with preserve_general_pasteboard(pb):
        pre_overlays = {
            w["window_id"]
            for w in list_wechat_overlay_windows(pid, min_width=40.0, min_height=24.0)
        }
        pb.clearContents()
        cc0 = pb.changeCount()

        right_click_screen_point(rc_sx, rc_sy)
        time.sleep(0.14)
        menu_snap, menu_boxes, detected = _poll_context_menu_boxes(
            pid,
            pre_overlays,
            rc_sx,
            rc_sy,
            _TRANSCRIBE_MENU_SIBLING_LABELS,
            (_COPY_MENU_LABELS,),
            timeout=1.0,
            pre_main_snapshot=snapshot,
            find_window_fn=find_window_fn,
            capture_fn=capture_fn,
            ocr_fn=ocr_fn,
        )
        copy_box = (
            next(
                (
                    b
                    for b in menu_boxes
                    if _matches_voice_menu_label(b.text, _COPY_MENU_LABELS)
                ),
                None,
            )
            if detected and menu_snap is not None
            else None
        )
        if copy_box is None or menu_snap is None:
            press_escape()
            time.sleep(0.08)
            return None

        cp_sx, cp_sy = menu_snap.rect_to_screen_center(copy_box.rect)
        click_screen_point(cp_sx, cp_sy)

        deadline = time.monotonic() + 0.65
        for _ in range(16):
            changed = pb.changeCount() != cc0
            copied = pb.stringForType_(AppKit.NSPasteboardTypeString)
            if copied is not None:
                cleaned = str(copied).strip()
                if cleaned:
                    return cleaned
            if changed:
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.04)

    return None


def _relocate_voice_bar_and_subbubble(
    rgb: Image.Image,
    bg_rgb: tuple[int, int, int],
    bubbles: Sequence[DetectedBubble],
    expected_bar: Rect,
    sender: SenderLabel,
    message_area: Rect,
) -> tuple[DetectedBubble | None, DetectedBubble | None]:
    """
    Relocate `B_top` (matching `sender`, width `±14pt`, height `24..56pt`, nearest `y`)
    and its optional neutral non-green avatarless `B_bot` using pure 1x PIL (`0` OCR).
    """
    px = rgb.load()
    if px is None or not bubbles:
        return (None, None)

    clamped_ma = message_area.clamp(float(rgb.width), float(rgb.height))
    avatar_gutter = min(58, max(40, (int(clamped_ma.width) - 44) // 2))
    lane_left = max(0, int(clamped_ma.x) + avatar_gutter)
    lane_right = min(rgb.width, int(clamped_ma.right) - avatar_gutter)
    y_top = max(0, int(clamped_ma.y) + 1)
    y_bot = min(rgb.height, int(clamped_ma.bottom) - 1)

    best_idx: int | None = None
    best_rect: Rect | None = None
    best_dist = float("inf")
    for idx, b in enumerate(bubbles):
        if b.sender != sender:
            continue
        if not (24.0 <= b.rect.height <= 56.0):
            continue
        cand_rect, _ = _trim_inline_convert_pill_from_bubble(
            px, rgb.width, rgb.height, bg_rgb, b.rect, b.sender, ()
        )
        if abs(cand_rect.width - expected_bar.width) > 14.0:
            continue
        if abs(cand_rect.x - expected_bar.x) > 18.0:
            continue
        dist = abs(cand_rect.y - expected_bar.y)
        if dist <= max(160.0, message_area.height * 0.65) and dist < best_dist:
            best_dist = dist
            best_idx = idx
            best_rect = cand_rect

    if best_idx is None or best_rect is None:
        return (None, None)

    raw_top_b = bubbles[best_idx]
    top_b = (
        replace(raw_top_b, rect=best_rect)
        if best_rect != raw_top_b.rect
        else raw_top_b
    )
    if best_idx + 1 >= len(bubbles):
        return (top_b, None)

    cand_bot = bubbles[best_idx + 1]
    if _is_neutral_non_green_subbubble(
        px,
        rgb.width,
        rgb.height,
        bg_rgb,
        raw_top_b,
        best_rect,
        sender,
        cand_bot,
        (),
        (),
        set(),
        clamped_ma,
        lane_left,
        lane_right,
        y_top,
        y_bot,
    ):
        return (top_b, cand_bot)
    return (top_b, None)


def transcribe_voice_bubble(
    pid: int,
    snapshot: WindowSnapshot,
    message_area: Rect,
    voice_bar_rect: Rect,
    sender: SenderLabel,
    duration_sec: int | None,
    upward_sign: int,
    *,
    initial_state: VoiceState = "collapsed",
    initial_transcript_rect: Rect | None = None,
    detect_bubbles_fn: Callable[[Image.Image, Rect], list[DetectedBubble]],
    estimate_bg_fn: Callable[[Image.Image, Rect], tuple[int, int, int]],
    detect_layout_fn: Callable[[Image.Image], Any],
    unwrap_lines_fn: Callable[[Sequence[OCRTextBox], Rect, Rect], tuple[str, set[int]]],
    pasteboard_factory: Callable[[], Any] | None = None,
    find_window_fn: Callable[[int], dict[str, Any]] | None = None,
    capture_fn: Callable[[dict[str, Any]], WindowSnapshot] | None = None,
    ocr_fn: Callable[..., list[OCRTextBox]] | None = None,
    post_scroll_fn: Callable[[tuple[float, float], int], None] | None = None,
) -> VoiceTranscriptionResult:
    """
    Trigger or finish WeChat's native `Audio to Text` / `语音转文字` on `voice_bar_rect`
    (strictly via right-click — never left-click, so audio never plays out loud), poll
    with zero-OCR 1x bubble tracking until streaming growth stabilizes, and extract
    text via direct Retina 2x OCR (for short unclipped 1-line results) or lossless
    `'transcribe'` context-menu `Copy` (for multi-line, clipped, or low-confidence blocks).
    """
    placeholder = format_voice_placeholder(duration_sec)
    eff_find = find_window_fn or find_main_wechat_window
    eff_cap = capture_fn or capture_window
    eff_ocr = ocr_fn or ocr_region
    eff_scroll = post_scroll_fn or post_scroll
    cur_snap = snapshot
    cur_area = message_area
    cur_bar = voice_bar_rect
    viewport_mutated = False
    downward_sign = -upward_sign

    def _refresh_snap() -> WindowSnapshot:
        nonlocal cur_snap, cur_area
        win = eff_find(pid)
        nxt = eff_cap(win)
        if nxt.image_1x.size != cur_snap.image_1x.size:
            lay = detect_layout_fn(nxt.image_1x)
            if getattr(lay, "message_area", None) is not None:
                cur_area = lay.message_area
        cur_snap = nxt
        return nxt

    # Fast upgrade path: already expanded on screen, only viewport-clipped -> lossless Copy.
    if initial_state == "transcribed" and initial_transcript_rect is not None:
        copied = copy_transcript_subbubble_text(
            pid,
            cur_snap,
            initial_transcript_rect,
            cur_area,
            pasteboard_factory=pasteboard_factory,
            find_window_fn=eff_find,
            capture_fn=eff_cap,
            ocr_fn=eff_ocr,
        )
        _refresh_snap()
        if copied:
            return VoiceTranscriptionResult(
                transcribed=True,
                text=copied,
                error=None,
                authoritative=True,
                viewport_mutated=viewport_mutated,
                snapshot=cur_snap,
                message_area=cur_area,
                voice_bar_rect=cur_bar,
                transcript_rect=initial_transcript_rect,
            )
        local_b = [
            b
            for b in eff_ocr(cur_snap, initial_transcript_rect)
            if b.text and b.text.strip()
        ]
        if local_b:
            lines = _cluster_and_merge_lines(
                local_b,
                cy_tolerance=7.0,
                max_gap=max(24.0, initial_transcript_rect.width),
            )
            txt = unwrap_lines_fn(lines, initial_transcript_rect, cur_area)[0].strip()
            if txt:
                return VoiceTranscriptionResult(
                    transcribed=True,
                    text=txt,
                    error=None,
                    authoritative=False,
                    viewport_mutated=viewport_mutated,
                    snapshot=cur_snap,
                    message_area=cur_area,
                    voice_bar_rect=cur_bar,
                    transcript_rect=initial_transcript_rect,
                )

    # Reserve comfortable vertical headroom when `voice_bar_rect` sits near top/bottom edge.
    min_bottom_headroom = min(130.0, cur_area.height * 0.35)
    if cur_bar.y < cur_area.y + 12.0 or (cur_area.bottom - cur_bar.bottom) < min_bottom_headroom:
        if cur_bar.y < cur_area.y + 12.0:
            delta_px = (cur_area.y + 36.0) - cur_bar.y
            scroll_dir = upward_sign
        else:
            delta_px = min_bottom_headroom - (cur_area.bottom - cur_bar.bottom)
            scroll_dir = downward_sign
        pre_img_headroom = cur_snap.image_1x
        pre_area_headroom = cur_area
        pre_sig = compute_region_signature(pre_img_headroom, pre_area_headroom)
        pre_prof = compute_row_profile(pre_img_headroom, pre_area_headroom)
        units = compute_scroll_lines(abs(delta_px), min_lines=1, max_lines=18)
        eff_scroll(cur_snap.rect_to_screen_center(cur_area), scroll_dir * units)
        time.sleep(0.18)
        _refresh_snap()
        post_sig = compute_region_signature(cur_snap.image_1x, cur_area)
        if not signatures_match(post_sig, pre_sig):
            viewport_mutated = True
            same_geom = (
                pre_img_headroom.size == cur_snap.image_1x.size
                and pre_area_headroom == cur_area
            )
            measured_dy = (
                estimate_vertical_shift(
                    pre_prof,
                    compute_row_profile(cur_snap.image_1x, cur_area),
                    max_shift_ratio=0.75,
                )
                if same_geom
                else 0
            )
            bar_stationary = same_geom and signatures_match(
                compute_region_signature(cur_snap.image_1x, cur_bar),
                compute_region_signature(pre_img_headroom, cur_bar),
            )
            if abs(measured_dy) >= 2 or bar_stationary:
                actual_dy = float(measured_dy)
            else:
                actual_dy = delta_px if scroll_dir == upward_sign else -delta_px
            expected_shifted = Rect(
                cur_bar.x,
                cur_bar.y + actual_dy,
                cur_bar.width,
                cur_bar.height,
            )
            rgb0 = (
                cur_snap.image_1x
                if cur_snap.image_1x.mode == "RGB"
                else cur_snap.image_1x.convert("RGB")
            )
            bg0 = estimate_bg_fn(rgb0, cur_area)
            b0 = detect_bubbles_fn(rgb0, cur_area)
            reloc_top, _ = _relocate_voice_bar_and_subbubble(
                rgb0, bg0, b0, expected_shifted, sender, cur_area
            )
            if reloc_top is None:
                reloc_top, _ = _relocate_voice_bar_and_subbubble(
                    rgb0, bg0, b0, cur_bar, sender, cur_area
                )
            if reloc_top is not None:
                cur_bar = reloc_top.rect

    # Trigger `Audio to Text` via right-click context menu when collapsed.
    if initial_state == "collapsed":
        triggered = False
        for attempt in range(2):
            pre_overlays = {
                w["window_id"]
                for w in list_wechat_overlay_windows(
                    pid, min_width=40.0, min_height=24.0
                )
            }
            rc_lx, rc_ly = compute_safe_voice_bar_point(cur_bar, sender, cur_area)
            rc_sx, rc_sy = cur_snap.to_screen_point(rc_lx, rc_ly)
            right_click_screen_point(rc_sx, rc_sy)
            time.sleep(0.15)
            menu_snap, menu_boxes, detected = _poll_context_menu_boxes(
                pid,
                pre_overlays,
                rc_sx,
                rc_sy,
                _VOICE_BAR_SIBLING_LABELS,
                (_AUDIO_TO_TEXT_MENU_LABELS, _HIDE_TEXT_MENU_LABELS),
                timeout=1.1,
                pre_main_snapshot=cur_snap,
                find_window_fn=eff_find,
                capture_fn=eff_cap,
                ocr_fn=eff_ocr,
            )
            audio_box = (
                next(
                    (
                        b
                        for b in menu_boxes
                        if _matches_voice_menu_label(b.text, _AUDIO_TO_TEXT_MENU_LABELS)
                    ),
                    None,
                )
                if detected and menu_snap is not None
                else None
            )
            hide_box = (
                next(
                    (
                        b
                        for b in menu_boxes
                        if _matches_voice_menu_label(b.text, _HIDE_TEXT_MENU_LABELS)
                    ),
                    None,
                )
                if detected and menu_snap is not None
                else None
            )
            if audio_box is not None and menu_snap is not None:
                ax_sx, ax_sy = menu_snap.rect_to_screen_center(audio_box.rect)
                click_screen_point(ax_sx, ax_sy)
                viewport_mutated = True
                triggered = True
                break
            press_escape()
            time.sleep(0.10)
            _refresh_snap()
            if hide_box is not None:
                # Already expanded (e.g. B_bot was hidden just below message_area.bottom).
                triggered = True
                break
            if attempt == 0:
                rgb_r = (
                    cur_snap.image_1x
                    if cur_snap.image_1x.mode == "RGB"
                    else cur_snap.image_1x.convert("RGB")
                )
                bg_r = estimate_bg_fn(rgb_r, cur_area)
                rel_t, _ = _relocate_voice_bar_and_subbubble(
                    rgb_r,
                    bg_r,
                    detect_bubbles_fn(rgb_r, cur_area),
                    cur_bar,
                    sender,
                    cur_area,
                )
                if rel_t is not None:
                    cur_bar = rel_t.rect

        if not triggered:
            return VoiceTranscriptionResult(
                transcribed=False,
                text=placeholder,
                error="Audio to Text context menu item unavailable",
                authoritative=False,
                viewport_mutated=viewport_mutated,
                snapshot=cur_snap,
                message_area=cur_area,
                voice_bar_rect=cur_bar,
            )

    # Two-stage bounded zero-OCR stabilization polling (waits for Page 0 spinner exit AND
    # Page 1 streaming text stabilization before running local Retina OCR / lossless Copy).
    base_timeout = (
        10.0
        if (duration_sec is None or duration_sec <= 15)
        else min(22.0, 8.0 + 0.25 * float(duration_sec))
    )
    start_t = time.monotonic()
    deadline = start_t + base_timeout
    hard_deadline = start_t + 25.0

    prev_bot_rect: Rect | None = None
    prev_bot_sig: bytes | None = None
    prev_top_y: float = cur_bar.y
    stable_ticks = 0
    did_reveal_scroll = False
    bot_seen_any = False

    for poll_idx in range(110):
        time.sleep(0.22)
        _refresh_snap()
        rgb = (
            cur_snap.image_1x
            if cur_snap.image_1x.mode == "RGB"
            else cur_snap.image_1x.convert("RGB")
        )
        bg_rgb = estimate_bg_fn(rgb, cur_area)
        bubbles = detect_bubbles_fn(rgb, cur_area)
        top_b, bot_b = _relocate_voice_bar_and_subbubble(
            rgb, bg_rgb, bubbles, cur_bar, sender, cur_area
        )
        if top_b is not None:
            cur_bar = top_b.rect

        now = time.monotonic()
        if bot_b is None:
            if (
                not did_reveal_scroll
                and (poll_idx >= 3 or (now - start_t) >= 0.80)
                and cur_bar.bottom >= cur_area.bottom - 48.0
            ):
                did_reveal_scroll = True
                pre_rev_img = cur_snap.image_1x
                pre_rev_area = cur_area
                pre_s = compute_region_signature(pre_rev_img, pre_rev_area)
                pre_rev_prof = compute_row_profile(pre_rev_img, pre_rev_area)
                units = compute_scroll_lines(130.0, min_lines=2, max_lines=18)
                eff_scroll(
                    cur_snap.rect_to_screen_center(cur_area), downward_sign * units
                )
                time.sleep(0.16)
                _refresh_snap()
                if not signatures_match(
                    compute_region_signature(cur_snap.image_1x, cur_area), pre_s
                ):
                    viewport_mutated = True
                    same_rev_geom = (
                        pre_rev_img.size == cur_snap.image_1x.size
                        and pre_rev_area == cur_area
                    )
                    rev_dy = (
                        estimate_vertical_shift(
                            pre_rev_prof,
                            compute_row_profile(cur_snap.image_1x, cur_area),
                            max_shift_ratio=0.75,
                        )
                        if same_rev_geom
                        else 0
                    )
                    rev_bar_stationary = same_rev_geom and signatures_match(
                        compute_region_signature(cur_snap.image_1x, cur_bar),
                        compute_region_signature(pre_rev_img, cur_bar),
                    )
                    shift_y = (
                        float(rev_dy)
                        if (abs(rev_dy) >= 2 or rev_bar_stationary)
                        else -90.0
                    )
                    cur_bar = Rect(
                        cur_bar.x,
                        max(cur_area.y + 6.0, cur_bar.y + shift_y),
                        cur_bar.width,
                        cur_bar.height,
                    )
                continue
            if not bot_seen_any and (now - start_t) >= 4.5 and poll_idx >= 12:
                break
            if now >= deadline:
                break
            continue

        bot_seen_any = True
        viewport_mutated = True
        bot_rect = bot_b.rect
        bot_sig = compute_region_signature(cur_snap.image_1x, bot_rect)

        changed = (
            prev_bot_rect is None
            or abs(bot_rect.width - prev_bot_rect.width) > 1.5
            or abs(bot_rect.height - prev_bot_rect.height) > 1.5
            or abs(cur_bar.y - prev_top_y) > 1.5
            or not signatures_match(bot_sig, prev_bot_sig)
        )
        prev_bot_rect = bot_rect
        prev_bot_sig = bot_sig
        prev_top_y = cur_bar.y

        if changed:
            stable_ticks = 0
            deadline = min(hard_deadline, max(deadline, now + 2.4))
            if now >= hard_deadline:
                break
            continue

        stable_ticks += 1
        bot_clipped = (
            bot_rect.y <= cur_area.y + 6.0 or bot_rect.bottom >= cur_area.bottom - 6.0
        )
        needed_ticks = 3 if bot_clipped else 2
        if stable_ticks < needed_ticks and now < deadline:
            continue

        # Stationary across >= 2 ticks: run 1 targeted local OCR pass on `bot_rect`.
        local_boxes = [
            b for b in eff_ocr(cur_snap, bot_rect) if b.text and b.text.strip()
        ]
        if not local_boxes:
            if now >= deadline:
                break
            continue

        merged_lines = _cluster_and_merge_lines(
            local_boxes, cy_tolerance=7.0, max_gap=max(24.0, bot_rect.width)
        )
        ocr_text = unwrap_lines_fn(merged_lines, bot_rect, cur_area)[0].strip()
        if not ocr_text or _VOICE_LOADING_TEXT_RE.match(ocr_text):
            if now >= deadline:
                break
            continue

        err_msg = match_voice_error_text(ocr_text)
        if err_msg is not None:
            return VoiceTranscriptionResult(
                transcribed=False,
                text=placeholder,
                error=err_msg,
                authoritative=False,
                viewport_mutated=viewport_mutated,
                snapshot=cur_snap,
                message_area=cur_area,
                voice_bar_rect=cur_bar,
                transcript_rect=bot_rect,
            )

        cg_w = (
            float(cur_snap.cg_image.width)
            if cur_snap.cg_image is not None
            and hasattr(cur_snap.cg_image, "width")
            else 0.0
        )
        if cg_w == 0.0 and cur_snap.cg_image is not None:
            try:
                import Quartz

                cg_w = float(Quartz.CGImageGetWidth(cur_snap.cg_image))
            except Exception:  # noqa: BLE001
                cg_w = 0.0
        is_retina = cg_w >= float(cur_snap.image_1x.width) * 1.5
        min_conf = min(b.confidence for b in local_boxes)

        if (
            not bot_clipped
            and len(merged_lines) == 1
            and bot_rect.height <= 54.0
            and is_retina
            and min_conf >= 0.80
        ):
            return VoiceTranscriptionResult(
                transcribed=True,
                text=ocr_text,
                error=None,
                authoritative=False,
                viewport_mutated=viewport_mutated,
                snapshot=cur_snap,
                message_area=cur_area,
                voice_bar_rect=cur_bar,
                transcript_rect=bot_rect,
            )

        copied = copy_transcript_subbubble_text(
            pid,
            cur_snap,
            bot_rect,
            cur_area,
            pasteboard_factory=pasteboard_factory,
            find_window_fn=eff_find,
            capture_fn=eff_cap,
            ocr_fn=eff_ocr,
        )
        _refresh_snap()
        if copied:
            return VoiceTranscriptionResult(
                transcribed=True,
                text=copied,
                error=None,
                authoritative=True,
                viewport_mutated=viewport_mutated,
                snapshot=cur_snap,
                message_area=cur_area,
                voice_bar_rect=cur_bar,
                transcript_rect=bot_rect,
            )
        return VoiceTranscriptionResult(
            transcribed=True,
            text=ocr_text,
            error=None,
            authoritative=False,
            viewport_mutated=viewport_mutated,
            snapshot=cur_snap,
            message_area=cur_area,
            voice_bar_rect=cur_bar,
            transcript_rect=bot_rect,
        )

    logger.warning(
        "Voice transcription timed out for %s voice bar (%s)",
        sender,
        placeholder,
    )
    return VoiceTranscriptionResult(
        transcribed=False,
        text=placeholder,
        error="Timed out waiting for WeChat voice transcription",
        authoritative=False,
        viewport_mutated=viewport_mutated,
        snapshot=cur_snap,
        message_area=cur_area,
        voice_bar_rect=cur_bar,
        transcript_rect=prev_bot_rect,
    )
