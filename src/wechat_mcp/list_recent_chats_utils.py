from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
import math
import re
import time
from typing import Any, Callable, Literal

from PIL import Image, ImageDraw
import Quartz
import Vision

from .chat_history_dates import (
    clean_time_ocr_noise,
    parse_iso_date_arg,
    resolve_wechat_sidebar_timestamp,
)
from .chat_title_utils import (
    EmojiEdgeFlags,
    _HARD_SIBLING_DISCRIMINATOR_CHARS,
    _PAIRED_DISCRIMINATOR_GROUPS,
    _cjk_glyph_similarity,
    _is_cjk_ideograph,
    _script_compact_fold,
    canonicalize_chat_title,
    detect_title_edge_emoji_pixels,
    is_sidebar_aggregator_name,
    matches_cjk_ocr_drift,
    split_elided_chat_title,
    split_wecom_org_suffix,
)
from .forwarded_messages_utils import ensure_main_window_frontmost
from .logging_config import logger
from .operation_monitor import (
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from . import wechat_accessibility as _wx_ax
from . import wechat_vision as _wx_vis
from .wechat_input import target_window_context
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    _observations_to_boxes,
    _visual_text_units,
    cgimage_to_pil,
    compute_region_signature,
    is_primary_text_box,
    ocr_region as _orig_ocr_region,
    signatures_match,
)

BadgeKind = Literal["number", "dot"]
TimeStatus = Literal["parsed", "unparsed", "empty_in_ui"]
_TIME_STATUS_RANK: dict[str, int] = {
    "empty_in_ui": 0,
    "unparsed": 1,
    "parsed": 2,
}

_OPEN_BR = (
    r"(?:[\[［【(「]"
    r"|[I|](?=\s*(?:草稿|Draft|有人\s*@\s*我|Someone\s*@\s*me|@\s*所有人|@\s*All|群公告|Group\s+Notice|\d{1,4}\s*\+?\s*(?:条|messages?|msgs?|[\]］】」]))))"
)
_CLOSE_BR = r"[\]］】)」]"

_DRAFT_PREFIX_RE = re.compile(
    rf"^\s*({_OPEN_BR}\s*(?:草稿|Draft)\s*{_CLOSE_BR})",
    re.IGNORECASE,
)
_MENTION_PREFIX_RE = re.compile(
    rf"^\s*({_OPEN_BR}\s*(?:有人\s*@\s*我|Someone\s*@\s*me|@\s*所有人|@\s*All)\s*{_CLOSE_BR})",
    re.IGNORECASE,
)
_GROUP_NOTICE_PREFIX_RE = re.compile(
    rf"^\s*({_OPEN_BR}\s*(?:群公告|Group\s+Notice)\s*{_CLOSE_BR})",
    re.IGNORECASE,
)
_UNREAD_COUNT_WITH_UNIT_RE = re.compile(
    rf"^\s*(?:{_OPEN_BR}\s*(?:有人\s*@\s*我|Someone\s*@\s*me|@\s*所有人|@\s*All|群公告|Group\s+Notice)\s*{_CLOSE_BR}\s*)?"
    rf"{_OPEN_BR}\s*(\d{{1,4}})\s*(\+?)\s*(?:条(?:消息)?|messages?|msgs?)\s*{_CLOSE_BR}",
    re.IGNORECASE,
)
_UNREAD_COUNT_BARE_BRACKET_RE = re.compile(
    rf"^\s*(?:{_OPEN_BR}\s*(?:有人\s*@\s*我|Someone\s*@\s*me|@\s*所有人|@\s*All|群公告|Group\s+Notice)\s*{_CLOSE_BR}\s*)?"
    r"[\[［【「I|]\s*(\d{1,3})\s*(\+?)\s*[\]］】」]",
    re.IGNORECASE,
)
_PINNED_CHATS_BANNER_RE = re.compile(
    r"^[∧∨^v<>⌃⌄▴▾▲▼↑↓\s]*(?:"
    r"(?:hide|collapse|show|expand)\s+pinned\s+chats?"
    r"|\d+\s+pinned\s+chats?"
    r"|(?:收起|折叠|展開|展开)(?:置顶|置頂)(?:的)?聊天"
    r"|\d+\s*[个個]?(?:置顶|置頂)(?:的)?聊天"
    r")[∧∨^v<>⌃⌄▴▾▲▼↑↓\s]*$",
    re.IGNORECASE,
)
_BADGE_DIGIT_RE = re.compile(r"^(\d{1,3})(\+?)$")
_BADGE_CAP_DOTS_RE = re.compile(r"^(?:99\+|···|…|\.{3}|\+\d*)$")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_WORD_RE = re.compile(r"^[A-Za-z]+$")

_DEFAULT_UNREAD_SCAN_WINDOW = 40
_DEFAULT_UNREAD_MAX_SCROLLS = 10


@dataclass
class SidebarChatRow:
    """Structured representation of a visible session row in WeChat's left sidebar."""

    chat_name: str
    title_rect: Rect
    screen_target: _wx_ax.ScreenTarget
    time: str | None = None
    preview: str | None = None
    unread: bool = False
    unread_badge: BadgeKind | None = None
    unread_count: int | None = None
    unread_count_capped: bool = False
    mentioned_me: bool = False
    has_draft: bool = False
    top_clipped: bool = False
    bottom_clipped: bool = False
    raw_ocr_title: str = ""
    emoji_edges: EmojiEdgeFlags = EmojiEdgeFlags()
    is_non_chat_folder: bool = False
    last_message_date: str | None = None
    last_message_at: str | None = None
    time_status: TimeStatus = "empty_in_ui"
    _had_time_ink: bool = False
    _row_bg_rgb: tuple[int, int, int] | None = None
    _saw_pinned_banner_before: bool = False
    _frame_idx: int = 0

    def to_dict(self, *, include_time_metadata: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_name": self.chat_name,
            "time": self.time,
            "preview": self.preview,
            "unread": self.unread,
        }
        if include_time_metadata:
            payload["last_message_date"] = self.last_message_date
            payload["last_message_at"] = self.last_message_at
            payload["time_status"] = self.time_status
        if self.unread_badge is not None:
            payload["unread_badge"] = self.unread_badge
        if self.unread_count is not None:
            payload["unread_count"] = self.unread_count
        if self.unread_count_capped:
            payload["unread_count_capped"] = True
        if self.mentioned_me:
            payload["mentioned_me"] = True
        if self.has_draft:
            payload["has_draft"] = True
        return payload


def _is_real_cg_image(cg_image: Any) -> bool:
    if cg_image is None:
        return False
    try:
        return (
            Quartz.CFGetTypeID(cg_image) == Quartz.CGImageGetTypeID()
            and int(Quartz.CGImageGetWidth(cg_image)) > 0
        )
    except Exception:  # noqa: BLE001
        return False


def _pil_rgb_to_cgimage(img: Image.Image) -> Any:
    """Create an in-memory Quartz CGImage from a PIL RGB image without temporary files."""
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    w, h = rgb.size
    rgba = rgb.convert("RGBA")
    raw = bytearray(rgba.tobytes())
    row_bytes = w * 4
    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    ctx = Quartz.CGBitmapContextCreate(
        raw,
        w,
        h,
        8,
        row_bytes,
        cs,
        Quartz.kCGBitmapByteOrder32Big | Quartz.kCGImageAlphaPremultipliedLast,
    )
    if ctx is None:
        return None
    return Quartz.CGBitmapContextCreateImage(ctx)


def _cluster_horizontal_rows(
    boxes: list[OCRTextBox], cy_tolerance: float = 8.0
) -> list[list[OCRTextBox]]:
    """Cluster OCR boxes into horizontal visual lines sorted top-to-bottom, left-to-right."""
    if not boxes:
        return []

    by_cy = sorted(boxes, key=lambda b: b.rect.center[1])
    clusters: list[list[OCRTextBox]] = []
    cluster_cys: list[float] = []

    for box in by_cy:
        cy = box.rect.center[1]
        best_idx: int | None = None
        best_dist = cy_tolerance + 1.0
        for idx, mean_cy in enumerate(cluster_cys):
            dist = abs(cy - mean_cy)
            if dist <= cy_tolerance and dist < best_dist:
                best_dist = dist
                best_idx = idx
        if best_idx is None:
            clusters.append([box])
            cluster_cys.append(cy)
        else:
            row = clusters[best_idx]
            row.append(box)
            cluster_cys[best_idx] = sum(b.rect.center[1] for b in row) / len(row)

    ordered: list[list[OCRTextBox]] = []
    for _, row in sorted(zip(cluster_cys, clusters), key=lambda pair: pair[0]):
        row.sort(key=lambda b: b.rect.x)
        ordered.append(row)
    return ordered


def _normalize_time_text(raw: str) -> str:
    return clean_time_ocr_noise(raw)


def _norm_time_for_compare(raw: str | None) -> str:
    if not raw:
        return ""
    return clean_time_ocr_noise(raw).replace(".", ":").casefold()


def _join_time_boxes(boxes: list[OCRTextBox]) -> str:
    if not boxes:
        return ""
    acc = boxes[0].text.strip()
    prev_right = boxes[0].rect.right
    for box in boxes[1:]:
        piece = box.text.strip()
        if not piece:
            continue
        gap = box.rect.x - prev_right
        if not acc:
            acc = piece
        elif gap >= 2.0:
            acc = f"{acc} {piece}"
        else:
            acc = _wx_ax._join_adjacent_text(acc, piece, gap)
        prev_right = max(prev_right, box.rect.right)
    return _normalize_time_text(acc)


def _join_boxes_text(boxes: list[OCRTextBox], *, allow_wide_gap: bool = False) -> str:
    if not boxes:
        return ""
    acc = boxes[0].text.strip()
    prev_right = boxes[0].rect.right
    for box in boxes[1:]:
        piece = box.text.strip()
        if not piece:
            continue
        gap = box.rect.x - prev_right
        if not acc:
            acc = piece
        elif allow_wide_gap and (gap >= 4.0 or acc[-1] in "]}］】)」"):
            acc = f"{acc} {piece}"
        else:
            acc = _wx_ax._join_adjacent_text(acc, piece, gap)
        prev_right = max(prev_right, box.rect.right)
    return " ".join(acc.split())


def _merge_boxes_with_gap(
    boxes: list[OCRTextBox], max_gap: float = 18.0
) -> list[OCRTextBox]:
    if not boxes:
        return []
    acc: list[OCRTextBox] = [boxes[0]]
    for box in boxes[1:]:
        prev = acc[-1]
        gap = box.rect.x - prev.rect.right
        if -4.0 <= gap <= max_gap:
            y0 = min(prev.rect.y, box.rect.y)
            y1 = max(prev.rect.bottom, box.rect.bottom)
            rect = Rect(
                x=prev.rect.x,
                y=y0,
                width=max(prev.rect.right, box.rect.right) - prev.rect.x,
                height=y1 - y0,
            )
            acc[-1] = OCRTextBox(
                text=_wx_ax._join_adjacent_text(prev.text, box.text, gap),
                rect=rect,
                confidence=min(prev.confidence, box.confidence),
            )
        else:
            acc.append(box)
    return acc


def _is_elided_narrow_time(sb: Rect, box: OCRTextBox, raw_txt: str) -> bool:
    return (
        sb.width < 165.0
        and box.rect.right >= sb.right - 36.0
        and box.rect.x >= sb.x + 80.0
        and bool(_wx_ax._ELIDED_NARROW_TIME_RE.match(raw_txt))
    )


def _region_fg_contrast(image_1x: Image.Image, rect: Rect) -> float:
    """Measure peak foreground-vs-surrounding-background luminance contrast inside `rect`."""
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return 0.0
    clamped = rect.clamp(float(w), float(h))
    x0, y0 = max(0, int(clamped.x)), max(0, int(clamped.y))
    x1, y1 = min(w, int(clamped.right) + 1), min(h, int(clamped.bottom) + 1)
    if x1 <= x0 or y1 <= y0:
        return 0.0
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    crop = rgb.crop((x0, y0, x1, y1))
    ext = crop.getextrema()
    if ext is None:
        return 0.0
    # Sample top/bottom border rows just outside `rect` for local row background
    px = rgb.load()
    if px is None:
        return 0.0
    bgs: list[float] = []
    for sy in (max(0, y0 - 2), min(h - 1, y1 + 1)):
        for sx in range(x0, x1, max(1, (x1 - x0) // 8)):
            r, g, b = px[sx, sy]
            bgs.append((r + g + b) / 3.0)
    bg_lum = sorted(bgs)[len(bgs) // 2] if bgs else 48.0
    if bg_lum >= 140.0:
        min_ch = min(lo for lo, _ in ext)
        return max(0.0, bg_lum - float(min_ch))
    max_ch = max(hi for _, hi in ext)
    return max(0.0, float(max_ch) - bg_lum)


def _measure_box_bright_and_dim_spans(
    image_1x: Image.Image,
    rect: Rect,
) -> tuple[float, float, float] | None:
    """
    Scan the 1D horizontal foreground-contrast profile across `rect` to locate:
    - `bright_span_w`: pixel width of the primary-bright title ink on the left,
    - `dim_span_w`: pixel width of the secondary-dim timestamp ink to the right of
      the rightmost primary-bright column (`x > last_bright_x + 2`),
    - `head_c`: peak foreground contrast of the primary title.

    Returns `None` when no distinct secondary-dim trailing span exists to the right
    of the primary title columns.
    """
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return None
    clamped = rect.clamp(float(w), float(h))
    x0, y0 = max(0, int(clamped.x)), max(0, int(clamped.y))
    x1, y1 = min(w, int(clamped.right) + 1), min(h, int(clamped.bottom) + 1)
    if x1 - x0 < 16 or y1 <= y0:
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return None

    bgs: list[float] = []
    bg_rs: list[int] = []
    bg_gs: list[int] = []
    for sy in (max(0, y0 - 2), min(h - 1, y1 + 1)):
        for sx in range(x0, x1, max(1, (x1 - x0) // 12)):
            r, g, b = px[sx, sy]
            bgs.append((r + g + b) / 3.0)
            bg_rs.append(r)
            bg_gs.append(g)
    bg_lum = sorted(bgs)[len(bgs) // 2] if bgs else 48.0
    med_r = sorted(bg_rs)[len(bg_rs) // 2] if bg_rs else 48
    med_g = sorted(bg_gs)[len(bg_gs) // 2] if bg_gs else 48
    is_light = bg_lum >= 140.0
    is_green_selected = (not is_light) and (med_g - med_r >= 40)

    col_c: list[float] = []
    for x in range(x0, x1):
        best = 0.0
        for y in range(y0, y1):
            r, g, b = px[x, y]
            if is_light:
                c = bg_lum - float(min(r, g, b))
            elif is_green_selected:
                c = ((r + g + b) / 3.0) - bg_lum
            else:
                c = float(max(r, g, b)) - bg_lum
            if c > best:
                best = c
        col_c.append(max(0.0, best))

    runs: list[tuple[int, int, float, float]] = []
    idx = 0
    n_cols = len(col_c)
    while idx < n_cols:
        if col_c[idx] < 10.0:
            idx += 1
            continue
        start = idx
        peak = col_c[idx]
        idx += 1
        while idx < n_cols and col_c[idx] >= 10.0:
            if col_c[idx] > peak:
                peak = col_c[idx]
            idx += 1
        end = idx - 1
        fg_thr = max(12.0, peak * 0.45)
        peak_chroma = 0.0
        for rx in range(x0 + start, x0 + end + 1):
            for ry in range(y0, y1):
                r, g, b = px[rx, ry]
                if is_light:
                    c = bg_lum - float(min(r, g, b))
                elif is_green_selected:
                    c = ((r + g + b) / 3.0) - bg_lum
                else:
                    c = float(max(r, g, b)) - bg_lum
                if c >= fg_thr:
                    ch = float(max(r, g, b) - min(r, g, b))
                    if ch > peak_chroma:
                        peak_chroma = ch
        runs.append((start, end, peak, peak_chroma))

    if len(runs) < 2:
        return None

    left_peaks = [r[2] for r in runs[:-1] if r[0] <= max(12, int(n_cols * 0.45))]
    head_c = max(left_peaks) if left_peaks else runs[0][2]
    tail_c = runs[-1][2]
    if head_c <= 20.0 or tail_c > head_c * 0.78:
        return None

    tail_chroma = runs[-1][3]
    min_color_chroma = max(34.0, tail_chroma + 22.0)
    split_thr = min(head_c * 0.78, max(tail_c * 1.15, 0.5 * (head_c + tail_c)))
    last_title_run = -1
    for r_idx in range(len(runs) - 1):
        is_vivid_org_badge = (
            not is_green_selected
            and runs[r_idx][2] >= 22.0
            and runs[r_idx][3] >= min_color_chroma
        )
        if runs[r_idx][2] > split_thr or is_vivid_org_badge:
            last_title_run = r_idx
    if last_title_run < 0:
        return None

    # Attach trailing title punctuation clusters (e.g. '.' in "Mr. J.", '…' in
    # "测试…", or multi-dot ASCII '...' split into 3 narrow runs in "Alice... 14:20")
    # when each run is narrow (<=5px) with <=4px internal gaps before a wider separator gap.
    probe_end = last_title_run
    max_cluster_gap = 0
    while probe_end + 1 < len(runs) - 1:
        cand_run = runs[probe_end + 1]
        cand_w = cand_run[1] - cand_run[0] + 1
        cand_gap = cand_run[0] - runs[probe_end][1] - 1
        if cand_gap > 4 or cand_w > 5:
            break
        probe_end += 1
        max_cluster_gap = max(max_cluster_gap, cand_gap)
        gap_after = runs[probe_end + 1][0] - runs[probe_end][1] - 1
        min_gap_after = (
            max(4, max_cluster_gap + 2)
            if cand_w <= 3
            else max(6, max_cluster_gap + 4)
        )
        if gap_after >= min_gap_after:
            last_title_run = probe_end

    dim_runs = runs[last_title_run + 1 :]
    if not dim_runs:
        return None
    dim_peak = max(r[2] for r in dim_runs)
    sep_gap = dim_runs[0][0] - runs[last_title_run][1] - 1
    if dim_peak > head_c * 0.78 or sep_gap < 3:
        return None
    if dim_peak > head_c * 0.72 and sep_gap < 6:
        return None

    first_dim_col = dim_runs[0][0]
    last_dim_col = dim_runs[-1][1]
    if last_dim_col - first_dim_col + 1 < 4:
        return None

    bright_span_w = float(max(4, runs[last_title_run][1] - runs[0][0] + 1))
    dim_span_w = float(max(6, last_dim_col - first_dim_col + 1))
    return bright_span_w, dim_span_w, head_c


_ALLOWED_ASCII_TIME_WORDS = frozenset(
    {
        "yesterday",
        "today",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    }
)
_SHORT_ASCII_WEEKDAYS = frozenset(
    {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
)
_GLUED_DOT_CHARS = frozenset(".…⋯•·・∙‧･")


def _iter_glued_time_candidates(
    txt: str,
    *,
    already_peeled_suffix: str | None = None,
) -> list[tuple[str, str, str]]:
    """
    Yield `(cand_title, norm_raw_tail, full_time_str)` candidates for splitting a
    glued right-aligned timestamp off `txt`, covering both whitespace boundaries
    and punctuation/ellipsis/CJK boundaries (`'UIUC 二手.Yesterday 08:56'`,
    `'cuda自制大模型推..12/20'`).
    """
    out: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    parts = txt.split()

    def _try_add(cand_title: str, raw_tail_str: str, first_tok: str | None = None) -> None:
        ct = cand_title.strip()
        if not ct:
            return
        norm_tail = _normalize_time_text(raw_tail_str)
        if not norm_tail:
            return
        full_cand = (
            _normalize_time_text(f"{norm_tail} {already_peeled_suffix}")
            if already_peeled_suffix is not None
            else norm_tail
        )
        if not _wx_ax._TIME_LIKE_RE.match(full_cand):
            return
        if (
            _ASCII_WORD_RE.match(norm_tail)
            and norm_tail.lower() not in _ALLOWED_ASCII_TIME_WORDS
        ):
            return
        if (
            already_peeled_suffix is None
            and first_tok is not None
            and _ASCII_WORD_RE.match(first_tok)
            and first_tok.lower() in _SHORT_ASCII_WEEKDAYS
        ):
            return
        key = (ct, full_cand)
        if key not in seen:
            seen.add(key)
            out.append((ct, norm_tail, full_cand))

    ks = (2, 1) if already_peeled_suffix is not None else (3, 2, 1)
    for k in ks:
        if len(parts) > k:
            _try_add(
                " ".join(parts[:-k]),
                " ".join(parts[-k:]),
                first_tok=parts[-k] if k >= 2 else None,
            )

    min_scan = max(1, len(txt) - 28)
    for cut in range(min_scan, len(txt)):
        prev_ch = txt[cut - 1]
        cur_ch = txt[cut]
        if prev_ch.isspace() or cur_ch.isspace() or cur_ch in _GLUED_DOT_CHARS:
            continue
        is_dot_boundary = prev_ch in _GLUED_DOT_CHARS and not (
            prev_ch == "." and cut >= 2 and txt[cut - 2].isdigit()
        )
        is_cjk_boundary = ord(prev_ch) > 127 and not prev_ch.isdigit()
        if not (is_dot_boundary or is_cjk_boundary):
            continue
        tail_sub = txt[cut:]
        tail_parts = tail_sub.split()
        _try_add(
            txt[:cut],
            tail_sub,
            first_tok=tail_parts[0] if len(tail_parts) >= 2 else None,
        )

    return out


def _split_glued_trailing_time(
    image_1x: Image.Image,
    sb: Rect,
    box: OCRTextBox,
    *,
    already_peeled_suffix: str | None = None,
) -> tuple[OCRTextBox, str | None]:
    """
    Split a single OCR box when Vision glued a left-aligned title and a right-aligned
    timestamp across the middle blank gap (e.g. `'File Transfer Yesterday 20:08'`,
    `'UIUC 二手.Yesterday 08:56'`, `'cuda自制大模型推..12/20'`, or partial peel
    `'File Transfer Yesterday'` when `'20:08'` was peeled).
    """
    if already_peeled_suffix is None and box.rect.right < sb.right - 46.0:
        return box, None
    txt = box.text.strip()
    if len(txt) < 4:
        return box, None
    candidates = _iter_glued_time_candidates(
        txt, already_peeled_suffix=already_peeled_suffix
    )
    if not candidates:
        return box, None

    if already_peeled_suffix is not None:
        # `box` is the left portion right next to an already-peeled trailing time box;
        # verify the trailing token of `box` itself is secondary-dim relative to its head.
        total_units = max(1.0, _visual_text_units(txt))
        head_probe = Rect(
            box.rect.x,
            box.rect.y,
            min(48.0, max(14.0, box.rect.width * 0.35)),
            box.rect.height,
        )
        head_c = _region_fg_contrast(image_1x, head_probe)
        if head_c <= 20.0:
            return box, None
        for cand_title, norm_raw_tail, full_cand in candidates:
            tail_u = max(1.0, _visual_text_units(norm_raw_tail))
            probe_w = min(
                32.0,
                max(12.0, tail_u * 5.8),
                box.rect.width * min(0.45, tail_u / total_units),
            )
            if box.rect.right - probe_w <= sb.x + 64.0:
                continue
            tail_probe = Rect(
                box.rect.right - probe_w, box.rect.y, probe_w, box.rect.height
            )
            if _region_fg_contrast(image_1x, tail_probe) > head_c * 0.86:
                continue
            new_w = max(12.0, box.rect.width - probe_w - 4.0)
            return (
                OCRTextBox(
                    text=cand_title,
                    rect=Rect(box.rect.x, box.rect.y, new_w, box.rect.height),
                    confidence=box.confidence,
                ),
                full_cand,
            )
        return box, None

    spans = _measure_box_bright_and_dim_spans(image_1x, box.rect)
    if spans is None:
        return box, None
    bright_span_w, dim_span_w, _ = spans
    if box.rect.x + bright_span_w <= sb.x + 56.0:
        return box, None

    best_choice: tuple[float, OCRTextBox, str] | None = None
    for cand_title, norm_raw_tail, full_cand in candidates:
        title_u = max(0.8, _visual_text_units(cand_title))
        tail_u = max(0.8, _visual_text_units(norm_raw_tail))
        title_pt_per_u = bright_span_w / title_u
        tail_pt_per_u = dim_span_w / tail_u

        # Primary 13-14pt title glyphs render at ~7..15 pt/unit and secondary
        # 10-12pt timestamps render at ~5..14 pt/unit ( slightly smaller than title).
        if not (3.8 <= tail_pt_per_u <= 16.5 and 4.2 <= title_pt_per_u <= 20.0):
            continue
        # Reject splits where one side is over-packed (>1.85x) relative to the other,
        # which happens when a bright word ("Lab Yesterday 14:20") or dim prefix
        # ("张老师 昨天 早上 8:15") is assigned to the wrong side.
        ratio_err = abs(
            (title_pt_per_u / max(1.0, tail_pt_per_u)) - 1.18
        )
        if title_pt_per_u > tail_pt_per_u * 2.15 or tail_pt_per_u > title_pt_per_u * 1.65:
            continue

        new_box = OCRTextBox(
            text=cand_title,
            rect=Rect(
                box.rect.x,
                box.rect.y,
                max(12.0, min(box.rect.width - 12.0, bright_span_w + 4.0)),
                box.rect.height,
            ),
            confidence=box.confidence,
        )
        if best_choice is None or ratio_err < best_choice[0]:
            best_choice = (ratio_err, new_box, full_cand)

    if best_choice is not None:
        return best_choice[1], best_choice[2]
    return box, None


def _parse_title_line_candidate(
    snapshot: WindowSnapshot,
    sb: Rect,
    cluster: list[OCRTextBox],
) -> tuple[OCRTextBox, str | None, bool] | None:
    """
    Evaluate a horizontal cluster as a potential Line-1 row title, peeling any
    trailing right-aligned timestamp boxes before merging title tokens.
    """
    if not cluster:
        return None

    title_max_start_x = min(sb.x + 98.0, sb.right - 12.0)
    time_min_start_x = max(sb.x + 68.0, sb.right - 108.0)

    rem = list(cluster)
    peeled_rev: list[OCRTextBox] = []
    elided_time = False
    head_c = _region_fg_contrast(snapshot.image_1x, rem[0].rect)

    while len(rem) >= 2:
        tail = rem[-1]
        if tail.rect.x <= sb.x + 64.0:
            break
        raw = _normalize_time_text(tail.text)
        in_right_edge = tail.rect.right >= sb.right - 36.0
        is_elided = _is_elided_narrow_time(sb, tail, raw)
        is_time = bool(_wx_ax._TIME_LIKE_RE.match(raw))
        is_prim = is_primary_text_box(
            snapshot.image_1x, tail.rect, dark_min_bright=175, light_max_dark=120
        )
        is_secondary_dim = (not is_prim) or (
            head_c > 20.0
            and _region_fg_contrast(snapshot.image_1x, tail.rect) <= head_c * 0.86
        )

        # Protect primary-brightness ASCII name suffixes like "Sun" in "Alice Sun"
        # (gap <= 18pt) while peeling right-aligned white weekday labels on selected
        # green rows ("File Transfer" ... "Sunday", gap > 18pt).
        gap_from_prev = tail.rect.x - rem[-2].rect.right
        time_safe = is_time and (
            is_secondary_dim or not _ASCII_WORD_RE.match(raw) or gap_from_prev > 18.0
        )

        can_peel = False
        if not peeled_rev:
            if (in_right_edge or tail.rect.x >= time_min_start_x) and (
                time_safe or is_elided
            ):
                can_peel = True
            elif (
                tail.rect.x >= time_min_start_x
                and in_right_edge
                and is_secondary_dim
                and not raw.startswith(("@", "＠"))
            ):
                can_peel = True
        else:
            prev_peeled = peeled_rev[-1]
            gap = prev_peeled.rect.x - tail.rect.right
            if -4.0 <= gap <= 14.0 and is_secondary_dim:
                candidate_boxes = [tail, *reversed(peeled_rev)]
                joined = _join_time_boxes(candidate_boxes)
                if _wx_ax._TIME_LIKE_RE.match(joined):
                    can_peel = True

        if not can_peel:
            break
        peeled_rev.append(rem.pop())
        if is_elided:
            elided_time = True

    glued_time: str | None = None
    if (
        rem
        and peeled_rev
        and not elided_time
        and rem[-1].rect.right >= time_min_start_x
        and -4.0 <= (peeled_rev[-1].rect.x - rem[-1].rect.right) <= 20.0
    ):
        # Handle partial box split like ["File Transfer Yesterday", "20:08"] where
        # "20:08" was peeled and adjacent dim "Yesterday" stayed glued to the title box.
        peeled_so_far = _join_time_boxes(list(reversed(peeled_rev)))
        if _wx_ax._TIME_LIKE_RE.match(peeled_so_far):
            new_last, combined_time = _split_glued_trailing_time(
                snapshot.image_1x,
                sb,
                rem[-1],
                already_peeled_suffix=peeled_so_far,
            )
            if combined_time is not None:
                rem[-1] = new_last
                peeled_rev.clear()
                glued_time = combined_time

    merged_segments = _merge_boxes_with_gap(rem, max_gap=18.0)
    if not merged_segments:
        return None
    title_box = merged_segments[0]
    if not peeled_rev and glued_time is None:
        title_box, glued_time = _split_glued_trailing_time(
            snapshot.image_1x, sb, title_box
        )
    if title_box.rect.x > title_max_start_x:
        return None
    if not is_primary_text_box(
        snapshot.image_1x, title_box.rect, dark_min_bright=175, light_max_dark=120
    ):
        return None
    if not title_box.text.strip():
        return None

    parsed_time: str | None = glued_time
    had_unparsed_time_box = bool(elided_time)
    if peeled_rev and not elided_time:
        peeled_boxes = list(reversed(peeled_rev))
        joined_time = _join_time_boxes(peeled_boxes)
        if _wx_ax._TIME_LIKE_RE.match(joined_time):
            parsed_time = joined_time
        elif any(ch.isalnum() for ch in joined_time) and not joined_time.startswith(
            ("@", "＠")
        ):
            parsed_time = joined_time
            had_unparsed_time_box = True

    return title_box, parsed_time, had_unparsed_time_box


def _median_rgb(samples: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    if not samples:
        return (47, 47, 48)
    rs = sorted(p[0] for p in samples)
    gs = sorted(p[1] for p in samples)
    bs = sorted(p[2] for p in samples)
    mid = len(samples) // 2
    return (rs[mid], gs[mid], bs[mid])


def _estimate_row_bg_rgb(
    px: Any,
    img_w: int,
    img_h: int,
    sb: Rect,
    anchor_y: float,
    anchor_h: float = 16.0,
) -> tuple[int, int, int]:
    """Sample left-gutter background pixels for a sidebar vertical slice."""
    samples: list[tuple[int, int, int]] = []
    gx0 = max(0, int(sb.x) + 2)
    gx1 = min(img_w, int(sb.x) + 9)
    gy0 = max(0, int(max(sb.y + 1.0, anchor_y - 4.0)))
    gy1 = min(img_h, int(min(sb.bottom - 1.0, anchor_y + anchor_h + 18.0)))
    for y in range(gy0, gy1, 2):
        for x in range(gx0, gx1, 2):
            samples.append(px[x, y])
    if not samples:
        cx = min(img_w - 1, max(0, int(sb.x) + 4))
        cy = min(img_h - 1, max(0, int(anchor_y)))
        return px[cx, cy]
    return _median_rgb(samples)


def _has_red_ink_in_prefix_rect(
    image_1x: Image.Image,
    sb: Rect,
    prefix_rect: Rect,
) -> bool:
    """
    Verify WeChat's red system tag ink (`[草稿]` / `[Draft]` / `[有人@我]` / `[Someone@me]`)
    using background-relative channel differential `red_shift = (r - bg_r) - max(g - bg_g, b - bg_b)`.
    """
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return False
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return False

    clamped = prefix_rect.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x) - 1)
    y0 = max(0, int(clamped.y) - 1)
    x1 = min(w, int(clamped.right) + 2)
    y1 = min(h, int(clamped.bottom) + 2)
    if x1 <= x0 or y1 <= y0:
        return False

    bg_samples: list[tuple[int, int, int]] = []
    for dy in (-3, -2, 2, 3):
        sy = (y0 + dy) if dy < 0 else (y1 - 1 + dy)
        if max(0, int(sb.y)) <= sy < min(h, int(sb.bottom)):
            for sx in range(x0, x1, max(1, (x1 - x0) // 10)):
                bg_samples.append(px[sx, sy])
    if bg_samples:
        bg_r, bg_g, bg_b = _median_rgb(bg_samples)
    else:
        bg_r, bg_g, bg_b = _estimate_row_bg_rgb(
            px, w, h, sb, prefix_rect.y, prefix_rect.height
        )

    hits = 0
    max_shift = 0
    for y in range(y0, y1):
        for x in range(x0, x1):
            r, g, b = px[x, y]
            dr = r - bg_r
            dg = g - bg_g
            db = b - bg_b
            red_shift = dr - max(dg, db)
            if red_shift >= 14 and abs(dg - db) <= 24 and (r - max(g, b)) >= 10:
                hits += 1
                if red_shift > max_shift:
                    max_shift = red_shift
    return hits >= 2 and max_shift >= 18


def _estimate_prefix_subrect(
    preview_boxes: list[OCRTextBox], prefix_str: str
) -> Rect | None:
    """Compute the tight bounding rect of a leading `[Tag]` prefix within `preview_boxes`."""
    if not preview_boxes or not prefix_str:
        return None
    first = preview_boxes[0]
    first_txt = first.text.strip()
    target_units = max(1.0, _visual_text_units(prefix_str.strip()))
    first_units = max(1.0, _visual_text_units(first_txt))
    if first_units <= target_units * 1.25:
        x0 = first.rect.x
        y0 = first.rect.y
        x1 = first.rect.right
        y1 = first.rect.bottom
        acc_units = first_units
        for extra in preview_boxes[1:]:
            if acc_units >= target_units * 0.9:
                break
            x1 = max(x1, extra.rect.right)
            y0 = min(y0, extra.rect.y)
            y1 = max(y1, extra.rect.bottom)
            acc_units += _visual_text_units(extra.text.strip())
        return Rect(x0, y0, max(10.0, x1 - x0 + 2.0), max(8.0, y1 - y0))

    frac = min(1.0, (target_units / first_units) * 1.12)
    slice_w = max(14.0, min(first.rect.width, first.rect.width * frac + 4.0))
    return Rect(first.rect.x, first.rect.y, slice_w, first.rect.height)


def _is_pinned_banner_cluster(
    sb: Rect,
    clusters: list[list[OCRTextBox]],
    idx: int,
    parsed_candidates: list[tuple[OCRTextBox, str | None, bool] | None],
) -> bool:
    """
    Return True when `clusters[idx]` is WeChat 4.x's thin (`~32-38pt`) sticky
    pinned-chats collapse/expand control bar (`"Hide pinned chats"` / `"收起置顶聊天"` /
    `"12 pinned chats"`), so it is excluded before row assembly and never swallows
    the first non-pinned chat title below it as a fake `preview`.
    """
    cand = parsed_candidates[idx]
    if cand is None:
        return False
    title_box, parsed_time, _ = cand
    if parsed_time is not None:
        return False
    if not _PINNED_CHATS_BANNER_RE.match(title_box.text.strip()):
        return False

    title_max_start_x = min(sb.x + 98.0, sb.right - 12.0)
    for j in range(idx + 1, len(clusters)):
        dy = clusters[j][0].rect.y - title_box.rect.y
        if dy >= 27.0:
            break
        if (
            10.0 <= dy < 27.0
            and parsed_candidates[j] is None
            and clusters[j][0].rect.x <= title_max_start_x
        ):
            # A genuine Line-2 preview sits directly under this row -> real chat named like banner.
            return False
    return True


def _is_top_orphan_preview_cluster(
    snapshot: WindowSnapshot,
    sb: Rect,
    clusters: list[list[OCRTextBox]],
    cand_idx: int,
    cand_box: OCRTextBox,
    parsed_candidates: list[tuple[OCRTextBox, str | None, bool] | None],
    banner_indices: set[int],
) -> bool:
    """
    Detect a top-clipped row's Line-2 preview at `y < sb.y + 26pt` that passed
    `is_primary_text_box` (e.g. bright yellow emoji or red system prefix), preventing
    it from becoming a fake chat title or swallowing the next genuine title row.
    """
    if cand_box.rect.y >= sb.y + 26.0:
        return False

    cluster = clusters[cand_idx]
    joined = _join_boxes_text(cluster, allow_wide_gap=True)
    for prefix_re in (_DRAFT_PREFIX_RE, _MENTION_PREFIX_RE, _GROUP_NOTICE_PREFIX_RE):
        m_pref = prefix_re.match(joined)
        if m_pref:
            sub = _estimate_prefix_subrect(cluster, m_pref.group(1))
            if sub is not None and _has_red_ink_in_prefix_rect(
                snapshot.image_1x, sb, sub
            ):
                return True
    if _UNREAD_COUNT_WITH_UNIT_RE.match(joined) or _UNREAD_COUNT_BARE_BRACKET_RE.match(
        joined
    ):
        for j in range(cand_idx + 1, len(clusters)):
            if j in banner_indices:
                continue
            nxt = parsed_candidates[j]
            if nxt is not None and (nxt[0].rect.y - cand_box.rect.y) < 54.0:
                return True

    title_max_start_x = min(sb.x + 98.0, sb.right - 12.0)
    for j in range(cand_idx + 1, len(clusters)):
        if j in banner_indices:
            continue
        nxt = parsed_candidates[j]
        nxt_cluster = clusters[j]
        nxt_y = nxt_cluster[0].rect.y
        dy = nxt_y - cand_box.rect.y
        if dy >= 53.0:
            break
        if nxt is not None:
            if 28.0 <= (nxt[0].rect.y - cand_box.rect.y) < 53.0:
                return True
            break
        if 10.0 <= dy < 28.0 and nxt_cluster[0].rect.x <= title_max_start_x:
            return False
    return False


def _strip_trailing_mute_noise(sb: Rect, cluster: list[OCRTextBox]) -> list[OCRTextBox]:
    """Strip tiny right-edge OCR noise caused by WeChat's grey crossed-bell mute icon."""
    cleaned = list(cluster)
    while cleaned:
        last = cleaned[-1]
        if last.rect.x < sb.right - 28.0 or last.rect.width > 18.0:
            break
        tok = last.text.strip()
        if len(tok) > 2 or _CJK_RE.search(tok):
            break
        if len(tok) == 2 and any(ch.isalnum() for ch in tok):
            break
        gap = (last.rect.x - cleaned[-2].rect.right) if len(cleaned) >= 2 else 999.0
        min_gap = 10.0 if any(ch.isalnum() for ch in tok) else 5.0
        if gap < min_gap:
            break
        cleaned.pop()
    return cleaned


def _is_core_red(r: int, g: int, b: int) -> bool:
    return r >= 190 and (r - g) >= 90 and (r - b) >= 90 and abs(g - b) <= 42


def _is_halo_red(r: int, g: int, b: int) -> bool:
    return r >= 160 and (r - g) >= 60 and (r - b) >= 60 and abs(g - b) <= 45


def _is_enclosed_badge_white(r: int, g: int, b: int) -> bool:
    """
    Match white digit pixels strictly enclosed inside a red badge ring, including
    1x bilinear-downsampled thin strokes blended with red `(250, 170..255, 170..255)`.
    """
    return r >= 195 and g >= 162 and b >= 162 and abs(g - b) <= 34


@dataclass
class _RowAvatarGeometry:
    present: bool
    av_top: int
    av_right: int
    is_red_body: bool


def _measure_frame_avatars(
    px: Any,
    img_w: int,
    img_h: int,
    sb: Rect,
    rows: list[SidebarChatRow],
    *,
    force_avatar_column: bool = False,
) -> list[_RowAvatarGeometry]:
    """
    Measure per-row avatar geometry and clamp to the sidebar's shared avatar column
    alignment so white-background (Light Mode), dark-background (Dark Mode), or
    selected-row mosaic avatars never shrink inward onto internal red logo graphics.
    """
    raw_tops: list[int | None] = []
    raw_rights: list[int | None] = []
    top_offsets: list[float] = []
    valid_rights: list[int] = []
    has_any_slot_ink: list[bool] = []
    body_red: list[bool] = []

    lx0 = max(0, int(sb.x) + 15)
    lx1 = min(img_w, int(sb.x) + 29)
    min_plausible_right = int(round(sb.x + 46.0))

    for row in rows:
        ty = row.title_rect.y
        bg_r, bg_g, bg_b = _estimate_row_bg_rgb(
            px, img_w, img_h, sb, ty, row.title_rect.height
        )

        # Inspect full avatar slot [sb.x+12..min(title_x-2, sb.x+50)] x [ty-3..ty+34]
        sx0 = max(0, int(sb.x) + 12)
        sx1 = min(img_w, int(min(row.title_rect.x - 2.0, sb.x + 51.0)))
        sy0_full = max(0, int(max(sb.y, ty - 3.0)))
        sy1_full = min(img_h, int(min(sb.bottom, ty + 35.0)))
        slot_non_bg = 0
        for y in range(sy0_full, sy1_full, 2):
            for x in range(sx0, sx1, 2):
                r, g, b = px[x, y]
                if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 12:
                    slot_non_bg += 1

        bx0 = max(0, int(sb.x) + 14)
        bx1 = min(img_w, int(sb.x) + 39)
        by0 = max(0, int(max(sb.y, ty + 4.0)))
        by1 = min(img_h, int(min(sb.bottom, ty + 31.0)))
        red_px = 0
        total_px = 0
        for y in range(by0, by1, 2):
            for x in range(bx0, bx1, 2):
                total_px += 1
                r, g, b = px[x, y]
                if _is_halo_red(r, g, b):
                    red_px += 1

        any_ink = slot_non_bg >= 2
        is_red = total_px > 0 and (red_px / total_px) >= 0.14
        has_any_slot_ink.append(any_ink)
        body_red.append(is_red)

        if not any_ink:
            raw_tops.append(None)
            raw_rights.append(None)
            continue

        gutter_x = min(img_w - 1, max(0, int(sb.x) + 4))
        found_top: int | None = None
        ty0 = max(0, int(max(sb.y, ty - 10.0)))
        ty1 = min(img_h, int(min(sb.bottom, ty + 14.0)))
        for y in range(ty0, ty1):
            gr, gg, gb = px[gutter_x, y]
            hits = 0
            for x in range(lx0, lx1):
                r, g, b = px[x, y]
                if max(abs(r - gr), abs(g - gg), abs(b - gb)) >= 12:
                    hits += 1
            if hits >= max(2, (lx1 - lx0) // 4):
                found_top = y
                break

        found_right: int | None = None
        ry0 = max(0, int(max(sb.y, ty + 14.0)))
        ry1 = min(img_h, int(min(sb.bottom, ty + 33.0)))
        rx_max = min(img_w - 1, int(min(row.title_rect.x - 3.0, sb.x + 56.0)))
        rx_min = max(0, int(sb.x) + 28)
        if ry1 - ry0 >= 4 and rx_max >= rx_min:
            for x in range(rx_max, rx_min - 1, -1):
                hits = 0
                for y in range(ry0, ry1):
                    gr, gg, gb = px[gutter_x, y]
                    r, g, b = px[x, y]
                    if max(abs(r - gr), abs(g - gg), abs(b - gb)) >= 12:
                        hits += 1
                if hits >= max(2, (ry1 - ry0) // 4):
                    found_right = x
                    break

        raw_tops.append(found_top)
        raw_rights.append(found_right)
        if (
            found_top is not None
            and found_top > int(sb.y) + 1
            and -7.5 <= (found_top - ty) <= -2.0
        ):
            top_offsets.append(found_top - ty)
        if found_right is not None and found_right >= min_plausible_right:
            valid_rights.append(found_right)

    med_top_off = (
        sorted(top_offsets)[len(top_offsets) // 2] if top_offsets else -4.0
    )
    if valid_rights:
        sorted_rights = sorted(valid_rights)
        ref_right = sorted_rights[(len(sorted_rights) * 3) // 4]
    else:
        ref_right = int(round(sb.x + 49.0))

    frame_has_avatars = force_avatar_column or bool(valid_rights) or any(has_any_slot_ink)

    geoms: list[_RowAvatarGeometry] = []
    for idx, row in enumerate(rows):
        expected_top = max(int(sb.y), int(round(row.title_rect.y + med_top_off)))
        if not frame_has_avatars and not has_any_slot_ink[idx]:
            geoms.append(
                _RowAvatarGeometry(
                    present=False,
                    av_top=expected_top,
                    av_right=ref_right,
                    is_red_body=False,
                )
            )
            continue

        rt = raw_tops[idx]
        rr = raw_rights[idx]
        if rt is not None and (expected_top - 2) <= rt <= (expected_top + 1):
            eff_top = rt
        else:
            eff_top = expected_top
        eff_right = max(
            rr if rr is not None else 0,
            ref_right - 1,
            min_plausible_right,
        )
        geoms.append(
            _RowAvatarGeometry(
                present=True,
                av_top=eff_top,
                av_right=eff_right,
                is_red_body=body_red[idx],
            )
        )
    return geoms


_BADGE_LOOKALIKE_MAP = str.maketrans(
    {
        "I": "1",
        "l": "1",
        "|": "1",
        "i": "1",
        "O": "0",
        "o": "0",
        "З": "3",
        "з": "3",
    }
)


def _parse_badge_text_token(
    raw_text: str, *, allow_single_one_alias: bool = False
) -> tuple[int | None, bool]:
    """Parse OCR text from a red numeric badge into `(unread_count, unread_count_capped)`."""
    tok = raw_text.strip().replace(" ", "")
    if not tok:
        return None, False
    tok = re.sub(r"^[Nn][=Ee:\-_]*", "", tok).strip("=_- ")
    if not tok:
        return None, False
    if _BADGE_CAP_DOTS_RE.match(tok) or tok == "+66":
        return 99, True
    tok = tok.strip(".")
    if not tok:
        return None, False
    if _BADGE_CAP_DOTS_RE.match(tok) or tok == "+66":
        return 99, True
    if len(tok) >= 2 or allow_single_one_alias:
        tok = tok.translate(_BADGE_LOOKALIKE_MAP)
    m = _BADGE_DIGIT_RE.match(tok)
    if m:
        val = int(m.group(1))
        if val <= 0:
            return None, False
        if m.group(2) == "+" or val > 99:
            return 99, True
        return val, False
    return None, False


def _detect_row_unread_badge(
    snapshot: WindowSnapshot,
    px: Any,
    img_w: int,
    img_h: int,
    sb: Rect,
    row: SidebarChatRow,
    av: _RowAvatarGeometry,
    badge_zone_boxes: list[OCRTextBox],
    ocr_fn: Callable[..., list[OCRTextBox]],
    *,
    use_native_batch_ocr: bool = False,
) -> tuple[Rect, _RowAvatarGeometry, bool] | None:
    """
    Inspect the avatar top-right badge ROI for a genuine WeChat red unread badge
    (`"number"` vs `"dot"`), returning `cap_rect` when `unread_badge == "number"`
    still needs native badge-digit OCR.
    """
    ty = row.title_rect.y
    x0 = max(0, int(sb.x) + 24)
    x1 = min(img_w, int(min(sb.right - 4.0, max(row.title_rect.x + 6.0, sb.x + 66.0))))
    y0 = max(0, int(max(sb.y, ty - 14.0)))
    y1 = min(img_h, int(min(sb.bottom, ty + 21.0)))
    if x1 - x0 < 5 or y1 - y0 < 5:
        return None

    visited: set[tuple[int, int]] = set()
    best_comp: tuple[int, int, int, int, int, list[tuple[int, int, bool]]] | None = None

    for sy in range(y0, y1):
        for sx in range(x0, x1):
            if (sx, sy) in visited:
                continue
            r, g, b = px[sx, sy]
            if not _is_halo_red(r, g, b):
                continue
            q: deque[tuple[int, int]] = deque([(sx, sy)])
            visited.add((sx, sy))
            pts: list[tuple[int, int, bool]] = []
            core_cnt = 0
            bx0 = bx1 = sx
            by0 = by1 = sy
            while q:
                cx, cy = q.popleft()
                cr, cg, cb = px[cx, cy]
                is_c = _is_core_red(cr, cg, cb)
                if is_c:
                    core_cnt += 1
                pts.append((cx, cy, is_c))
                if cx < bx0:
                    bx0 = cx
                if cx > bx1:
                    bx1 = cx
                if cy < by0:
                    by0 = cy
                if cy > by1:
                    by1 = cy
                for ny in (cy - 1, cy, cy + 1):
                    if ny < y0 or ny >= y1:
                        continue
                    for nx in (cx - 1, cx, cx + 1):
                        if nx < x0 or nx >= x1 or (nx, ny) in visited:
                            continue
                        nr, ng, nb = px[nx, ny]
                        if _is_halo_red(nr, ng, nb):
                            visited.add((nx, ny))
                            q.append((nx, ny))

            if core_cnt < 5:
                continue

            bw = bx1 - bx0 + 1
            bh = by1 - by0 + 1

            if av.present:
                ext_core = 0
                ext_halo = 0
                for px_x, px_y, is_c in pts:
                    outside_right = px_x >= av.av_right + 1 and px_y <= av.av_top + 13
                    outside_top = px_y <= av.av_top - 1 and px_x >= av.av_right - 22
                    if outside_right or outside_top:
                        ext_halo += 1
                        if is_c:
                            ext_core += 1

                clipped_at_sb_top = by0 <= int(sb.y) + 1
                protrudes_right = bx1 >= av.av_right + 2
                protrudes_top = (not clipped_at_sb_top) and (by0 <= av.av_top - 2)
                if not (protrudes_right or protrudes_top):
                    continue
                min_ext_core = 4 if av.is_red_body else 3
                if ext_core < min_ext_core or ext_halo < 4:
                    continue
            else:
                if not (5 <= bw <= 32 and 5 <= bh <= 22):
                    continue
                cent_x = 0.5 * (bx0 + bx1)
                cent_y = 0.5 * (by0 + by1)
                if not (
                    sb.x + 34.0 <= cent_x <= sb.x + 60.0
                    and ty - 12.0 <= cent_y <= ty + 10.0
                ):
                    continue
                ext_core = core_cnt

            cand = (ext_core * 10 + core_cnt, bx0, by0, bx1, by1, pts)
            if best_comp is None or cand[0] > best_comp[0]:
                best_comp = cand

    if best_comp is None:
        return None

    _, bx0, by0, bx1, by1, comp_pts = best_comp
    clipped_at_sb_top = by0 <= int(sb.y) + 1
    fused_with_red_avatar = av.present and (
        av.is_red_body or (bx1 - bx0 + 1) > 30 or (by1 - by0 + 1) > 22
    )
    if fused_with_red_avatar:
        # Preserve full width of up to a 25pt `99+` capsule extending leftward from
        # `bx1` (never squeezing rightward when `bx1` stops left of `title_x`).
        cap_x0 = max(bx0, bx1 - 25)
        cap_y0 = by0
        cap_x1 = bx1
        max_cap_bot = (av.av_top + 10) if clipped_at_sb_top else (by0 + 16)
        cap_y1 = min(by1, max_cap_bot)
    else:
        cap_x0, cap_y0, cap_x1, cap_y1 = bx0, by0, bx1, by1

    cap_w = max(1, cap_x1 - cap_x0 + 1)
    cap_h = max(1, cap_y1 - cap_y0 + 1)
    cap_rect = Rect(float(cap_x0), float(cap_y0), float(cap_w), float(cap_h))

    # Count white glyph pixels strictly enclosed inside the red component's ring
    # so Light Mode exterior background corners never trigger false white-pixel counts.
    row_spans: dict[int, tuple[int, int]] = {}
    col_spans: dict[int, tuple[int, int]] = {}
    for px_x, px_y, _ in comp_pts:
        if not (cap_x0 <= px_x <= cap_x1 and cap_y0 <= px_y <= cap_y1):
            continue
        cr, cg, cb = px[px_x, px_y]
        if not (cr >= 175 and (cr - cg) >= 75 and (cr - cb) >= 75):
            continue
        if px_y in row_spans:
            lo_x, hi_x = row_spans[px_y]
            row_spans[px_y] = (min(lo_x, px_x), max(hi_x, px_x))
        else:
            row_spans[px_y] = (px_x, px_x)
        if px_x in col_spans:
            lo_y, hi_y = col_spans[px_x]
            col_spans[px_x] = (min(lo_y, px_y), max(hi_y, px_y))
        else:
            col_spans[px_x] = (px_y, px_y)

    # For `fused_with_red_avatar` small-dot candidates (`protrude_x <= 5 and protrude_y <= 5`),
    # count white pixels only inside the tight 10x10 top-right corner dot zone so an
    # isolated white logo mark (`®` / dot) deeper inside the red avatar never promotes
    # a muted red dot into `"number"`.
    dot_x0 = max(cap_x0, av.av_right - 4, bx1 - 8)
    dot_y1 = min(cap_y1, (av.av_top + 5) if clipped_at_sb_top else (by0 + 8))
    white_px = 0
    dot_white_px = 0
    for wy, (min_rx, max_rx) in row_spans.items():
        if max_rx - min_rx < 2:
            continue
        for wx in range(min_rx + 1, max_rx):
            c_span = col_spans.get(wx)
            if c_span is None:
                continue
            min_ry, max_ry = c_span
            if clipped_at_sb_top:
                if not (wy < max_ry):
                    continue
            elif not (min_ry < wy < max_ry):
                continue
            r, g, b = px[wx, wy]
            if _is_enclosed_badge_white(r, g, b):
                white_px += 1
                if wx >= dot_x0 and wy <= dot_y1:
                    dot_white_px += 1

    expanded_cap = Rect(
        cap_rect.x - 3.0,
        cap_rect.y - 3.0,
        cap_rect.width + 6.0,
        cap_rect.height + 6.0,
    )
    parsed_count: int | None = None
    parsed_capped = False
    for bbox in badge_zone_boxes:
        bcx, bcy = bbox.rect.center
        if not (
            bbox.rect.right >= expanded_cap.x
            and bbox.rect.x <= expanded_cap.right
            and bbox.rect.bottom >= expanded_cap.y
            and bbox.rect.y <= expanded_cap.bottom
        ):
            continue
        if av.present and bcx <= av.av_right - 6 and bcy >= av.av_top + 6:
            continue
        cnt, capped = _parse_badge_text_token(
            bbox.text, allow_single_one_alias=(cap_w <= 20)
        )
        if cnt is not None:
            parsed_count = cnt
            parsed_capped = capped
            break

    if fused_with_red_avatar:
        protrude_x = bx1 - av.av_right
        protrude_y = av.av_top - by0
        right_prot_ys = [
            py
            for px_x, py, _ in comp_pts
            if px_x >= av.av_right + 1 and py <= by0 + 18
        ]
        right_prot_h = (
            (max(right_prot_ys) - min(right_prot_ys) + 1) if right_prot_ys else 0
        )
        top_band_xs = [
            px_x
            for px_x, py, _ in comp_pts
            if py <= min(by0 + 3, av.av_top - 1) and px_x >= bx1 - 26
        ]
        top_band_w = (
            (max(top_band_xs) - min(top_band_xs) + 1) if top_band_xs else 0
        )
        is_dot = (
            parsed_count is None
            and protrude_x <= 5
            and protrude_y <= 5
            and right_prot_h <= 10
            and top_band_w <= 12
            and dot_white_px < 2
        )
    else:
        is_dot = (
            parsed_count is None
            and cap_w <= 12
            and cap_h <= 12
            and white_px < 2
        )

    row.unread = True
    if is_dot:
        row.unread_badge = "dot"
        return None

    row.unread_badge = "number"
    if parsed_count is not None:
        row.unread_count = parsed_count
        row.unread_count_capped = parsed_capped
        return None

    if use_native_batch_ocr:
        return (cap_rect, av, fused_with_red_avatar)

    if snapshot.cg_image is not None:
        right_bound = max(cap_rect.right, min(row.title_rect.x, cap_rect.right + 6.0))
        micro_x = max(0.0, cap_rect.x - 6.0)
        micro_y = max(sb.y, cap_rect.y - 5.0)
        micro_rect = Rect(
            micro_x,
            micro_y,
            max(4.0, right_bound - micro_x),
            max(4.0, min(sb.bottom, cap_rect.bottom + 4.0) - micro_y),
        ).clamp(float(img_w), float(img_h))
        try:
            micro_boxes = ocr_fn(
                snapshot,
                micro_rect,
                languages=("en-US",),
                min_confidence=0.15,
                uses_language_correction=False,
            )
        except TypeError:
            micro_boxes = []
        for mbox in micro_boxes:
            mcx, mcy = mbox.rect.center
            if av.present and mcx <= av.av_right - 6 and mcy >= av.av_top + 6:
                continue
            cnt, capped = _parse_badge_text_token(
                mbox.text, allow_single_one_alias=(cap_w <= 20)
            )
            if cnt is not None:
                row.unread_count = cnt
                row.unread_count_capped = capped
                break

    return None


def _draw_anchor_n_equals(draw: ImageDraw.ImageDraw, x0: int, y_mid: int) -> None:
    """Draw a crisp 20px-tall vector `'N='` prefix so Apple Vision anchors single-digit badges."""
    ink = (18, 18, 20)
    top = y_mid - 9
    bot = y_mid + 9
    # 'N' at [x0 .. x0+13]
    draw.line((x0, bot, x0, top), fill=ink, width=3)
    draw.line((x0, top, x0 + 13, bot), fill=ink, width=3)
    draw.line((x0 + 13, bot, x0 + 13, top), fill=ink, width=3)
    # '=' at [x0+20 .. x0+31]
    draw.line((x0 + 20, y_mid - 4, x0 + 31, y_mid - 4), fill=ink, width=3)
    draw.line((x0 + 20, y_mid + 4, x0 + 31, y_mid + 4), fill=ink, width=3)


def _extract_badge_glyph_tile(
    cg_image: Any,
    win_w: float,
    win_h: float,
    sb: Rect,
    cap_rect: Rect,
    av: _RowAvatarGeometry,
    fused_with_red_avatar: bool,
) -> Image.Image | None:
    """
    Extract the enclosed white digit glyph inside `cap_rect` from `cg_image` at
    native pixel resolution, masking out red-avatar interior logos and tightly
    cropping around the ink bbox so single digits sit flush against `'N='`.
    """
    cg_w = float(Quartz.CGImageGetWidth(cg_image))
    cg_h = float(Quartz.CGImageGetHeight(cg_image))
    if cg_w <= 0 or cg_h <= 0 or win_w <= 0 or win_h <= 0:
        return None
    scale_x = cg_w / win_w
    scale_y = cg_h / win_h

    pad_x0 = max(sb.x + 22.0, cap_rect.x - 2.0)
    pad_x1 = min(sb.right, cap_rect.right + 2.0)
    pad_y0 = max(sb.y, cap_rect.y - 2.0)
    pad_y1 = min(sb.bottom, cap_rect.bottom + 2.0)
    if pad_x1 - pad_x0 < 4.0 or pad_y1 - pad_y0 < 4.0:
        return None

    from .wechat_vision import crop_cgimage

    crop_cg = crop_cgimage(
        cg_image,
        pad_x0 * scale_x,
        pad_y0 * scale_y,
        (pad_x1 - pad_x0) * scale_x,
        (pad_y1 - pad_y0) * scale_y,
    )
    if crop_cg is None:
        return None

    pil_crop = cgimage_to_pil(crop_cg)
    cw, ch = pil_crop.size
    if cw < 4 or ch < 4:
        return None
    cpx = pil_crop.load()
    if cpx is None:
        return None

    row_spans: dict[int, tuple[int, int]] = {}
    col_spans: dict[int, tuple[int, int]] = {}
    for y in range(ch):
        for x in range(cw):
            r, g, b = cpx[x, y]
            if r >= 170 and (r - g) >= 70 and (r - b) >= 70:
                if y in row_spans:
                    lx, hx = row_spans[y]
                    row_spans[y] = (min(lx, x), max(hx, x))
                else:
                    row_spans[y] = (x, x)
                if x in col_spans:
                    ly, hy = col_spans[x]
                    col_spans[x] = (min(ly, y), max(hy, y))
                else:
                    col_spans[x] = (y, y)

    tile = Image.new("L", (cw, ch), 255)
    tpx = tile.load()
    if tpx is None:
        return None
    clipped_top = cap_rect.y <= sb.y + 1.0
    for y, (min_rx, max_rx) in row_spans.items():
        if max_rx - min_rx < 2:
            continue
        for x in range(min_rx + 1, max_rx):
            c_span = col_spans.get(x)
            if c_span is None:
                continue
            min_ry, max_ry = c_span
            if clipped_top:
                if not (y < max_ry):
                    continue
            elif not (min_ry < y < max_ry):
                continue
            r, g, b = cpx[x, y]
            whiteness = min(g, b)
            if r >= 185 and whiteness >= 105:
                alpha = min(1.0, max(0.0, (whiteness - 80.0) / 155.0))
                val = int(round(255.0 * (1.0 - alpha)))
                tpx[x, y] = val

    # Filter out any sliced avatar-body white logo component touching the left or
    # bottom crop edge when `fused_with_red_avatar` is True, while preserving 100%
    # of enclosed badge digits (including the tens digit of "25"/"42"/"88"/"99+").
    ink_visited: set[tuple[int, int]] = set()
    kept_pixels = 0
    ix0, iy0, ix1, iy1 = cw, ch, -1, -1
    edge_pad = max(1, int(round(scale_x * 1.2)))
    for sy in range(ch):
        for sx in range(cw):
            if (sx, sy) in ink_visited or tpx[sx, sy] >= 225:
                continue
            comp: list[tuple[int, int]] = []
            q_ink: deque[tuple[int, int]] = deque([(sx, sy)])
            ink_visited.add((sx, sy))
            c_x0 = c_x1 = sx
            c_y0 = c_y1 = sy
            while q_ink:
                cx, cy = q_ink.popleft()
                comp.append((cx, cy))
                c_x0 = min(c_x0, cx)
                c_x1 = max(c_x1, cx)
                c_y0 = min(c_y0, cy)
                c_y1 = max(c_y1, cy)
                for ny in (cy - 1, cy, cy + 1):
                    if ny < 0 or ny >= ch:
                        continue
                    for nx in (cx - 1, cx, cx + 1):
                        if (
                            0 <= nx < cw
                            and (nx, ny) not in ink_visited
                            and tpx[nx, ny] < 225
                        ):
                            ink_visited.add((nx, ny))
                            q_ink.append((nx, ny))

            if fused_with_red_avatar:
                # Discard avatar-body white logo strokes cut by the bottom crop edge
                # or sitting below the ~15pt badge capsule band (or cut at the left edge
                # far from `bx1`), while never touching the tens digit of `25`..`99+`.
                mean_pt_x = pad_x0 + (sum(p[0] for p in comp) / len(comp) + 0.5) / scale_x
                mean_pt_y = pad_y0 + (sum(p[1] for p in comp) / len(comp) + 0.5) / scale_y
                touches_bottom_cut = c_y1 >= ch - 1 - edge_pad
                touches_far_left_cut = (c_x0 <= edge_pad) and (
                    mean_pt_x < cap_rect.right - 22.0 or mean_pt_y > cap_rect.y + 10.5
                )
                too_low = mean_pt_y > cap_rect.y + 12.5
                if touches_bottom_cut or touches_far_left_cut or too_low:
                    for rx, ry in comp:
                        tpx[rx, ry] = 255
                    continue

            for rx, ry in comp:
                if tpx[rx, ry] < 220:
                    kept_pixels += 1
                    ix0 = min(ix0, rx)
                    ix1 = max(ix1, rx)
                    iy0 = min(iy0, ry)
                    iy1 = max(iy1, ry)

    if kept_pixels == 0 or ix1 < ix0 or iy1 < iy0:
        return None

    tight = tile.crop((ix0, iy0, ix1 + 1, iy1 + 1))
    glyph_h = 20
    g_scale = glyph_h / float(max(1, tight.height))
    glyph_w = max(7, int(round(tight.width * g_scale)))
    scaled_glyph = tight.resize((glyph_w, glyph_h), Image.Resampling.BICUBIC)
    padded = Image.new("L", (glyph_w + 6, glyph_h + 8), 255)
    padded.paste(scaled_glyph, (3, 4))
    return padded.convert("RGB")


def _batch_ocr_badge_digits(
    snapshot: WindowSnapshot,
    sb: Rect,
    pending: list[tuple[SidebarChatRow, Rect, _RowAvatarGeometry, bool]],
) -> None:
    """
    Recognize all pending numeric red badges in a single batched `VNRecognizeTextRequest`
    by normalizing enclosed white badge digits onto a clean white strip anchored with `'N='`.
    """
    if not pending or not _is_real_cg_image(snapshot.cg_image):
        return

    slot_h = 68
    canvas_w = 220
    prepared: list[tuple[SidebarChatRow, Image.Image]] = []
    for row, cap_rect, av, fused in pending:
        tile = _extract_badge_glyph_tile(
            snapshot.cg_image,
            snapshot.bounds.width,
            snapshot.bounds.height,
            sb,
            cap_rect,
            av,
            fused,
        )
        if tile is not None:
            prepared.append((row, tile))

    if not prepared:
        return

    canvas_h = slot_h * len(prepared)
    canvas = Image.new("RGB", (canvas_w, canvas_h), (252, 252, 252))
    draw = ImageDraw.Draw(canvas)

    for idx, (_, tile) in enumerate(prepared):
        y_mid = idx * slot_h + slot_h // 2
        _draw_anchor_n_equals(draw, 16, y_mid)
        paste_x = 53
        paste_y = y_mid - tile.height // 2
        canvas.paste(tile, (paste_x, paste_y))

    cg_canvas = _pil_rgb_to_cgimage(canvas)
    if cg_canvas is None:
        return

    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(["en-US"])
    req.setUsesLanguageCorrection_(False)
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
        cg_canvas, None
    )
    ok, _ = handler.performRequests_error_([req], None)
    if not ok:
        return

    obs_boxes = _observations_to_boxes(
        req.results(),
        Rect(0.0, 0.0, float(canvas_w), float(canvas_h)),
        min_confidence=0.15,
    )
    by_slot: dict[int, list[OCRTextBox]] = {}
    for box in obs_boxes:
        slot = int(box.rect.center[1] // slot_h)
        if 0 <= slot < len(prepared):
            by_slot.setdefault(slot, []).append(box)

    for slot, slot_boxes in by_slot.items():
        slot_boxes.sort(key=lambda b: b.rect.x)
        joined = "".join(b.text.strip() for b in slot_boxes)
        row, tile = prepared[slot]
        cnt, capped = _parse_badge_text_token(
            joined, allow_single_one_alias=(tile.width <= 26)
        )
        if cnt is not None:
            row.unread_count = cnt
            row.unread_count_capped = capped


def _populate_preview_metadata(
    image_1x: Image.Image,
    sb: Rect,
    row: SidebarChatRow,
    preview_boxes: list[OCRTextBox],
) -> None:
    """Populate `has_draft`, `mentioned_me`, and muted `[N条]` / `[N]` / `[N messages]` count."""
    if not row.preview or not preview_boxes:
        return

    m_draft = _DRAFT_PREFIX_RE.match(row.preview)
    if m_draft:
        sub = _estimate_prefix_subrect(preview_boxes, m_draft.group(1))
        if sub is not None and _has_red_ink_in_prefix_rect(image_1x, sb, sub):
            row.has_draft = True

    m_ment = _MENTION_PREFIX_RE.match(row.preview)
    if m_ment:
        sub = _estimate_prefix_subrect(preview_boxes, m_ment.group(1))
        if sub is not None and _has_red_ink_in_prefix_rect(image_1x, sb, sub):
            row.mentioned_me = True
            row.unread = True

    m_notice = _GROUP_NOTICE_PREFIX_RE.match(row.preview)
    if m_notice:
        sub = _estimate_prefix_subrect(preview_boxes, m_notice.group(1))
        if sub is not None and _has_red_ink_in_prefix_rect(image_1x, sb, sub):
            row.unread = True

    if row.unread_badge != "number" and row.unread_count is None and not row.has_draft:
        if row.unread or row.mentioned_me or row.top_clipped:
            m_cnt = _UNREAD_COUNT_WITH_UNIT_RE.match(row.preview)
            if m_cnt:
                val = int(m_cnt.group(1))
                if val > 0:
                    row.unread = True
                    row.unread_count = val
                    if m_cnt.group(2) == "+":
                        row.unread_count_capped = True
        if row.unread_count is None and (
            row.unread_badge == "dot" or row.mentioned_me
        ):
            m_bare = _UNREAD_COUNT_BARE_BRACKET_RE.match(row.preview)
            if m_bare:
                val = int(m_bare.group(1))
                if 1 <= val <= 999:
                    row.unread = True
                    row.unread_count = val
                    if m_bare.group(2) == "+":
                        row.unread_count_capped = True


def _has_sidebar_timestamp_slot_ink(
    px: Any,
    img_w: int,
    img_h: int,
    sb: Rect,
    row: SidebarChatRow,
) -> bool:
    """
    Detect whether WeChat rendered any right-aligned timestamp glyph pixels in
    `row`'s top-right timestamp slot while excluding the transient right-edge
    scrollbar thumb (`sb.right - 10 .. sb.right - 2`), trailing title emojis,
    and Line-2 preview / mute-bell glyphs.
    """
    if sb.width < 150.0:
        return False
    pad_left = 20.0 if row.title_rect.right <= sb.right - 96.0 else 8.0
    fx0 = max(row.title_rect.right + pad_left, sb.right - 56.0)
    fx1 = sb.right - 12.0
    fy0 = max(sb.y, row.title_rect.y - 2.0)
    fy1 = min(sb.bottom, row.title_rect.y + 17.0)
    x0 = max(0, int(fx0))
    x1 = min(img_w, int(math.ceil(fx1)))
    y0 = max(0, int(fy0))
    y1 = min(img_h, int(math.ceil(fy1)))
    if x1 - x0 < 8 or y1 - y0 < 6:
        return False

    bg_r, bg_g, bg_b = row._row_bg_rgb or _estimate_row_bg_rgb(
        px, img_w, img_h, sb, row.title_rect.y, row.title_rect.height
    )
    is_neutral_bg = (max(bg_r, bg_g, bg_b) - min(bg_r, bg_g, bg_b)) <= 18

    active_cols = 0
    active_px = 0
    for x in range(x0, x1):
        col_hits = 0
        for y in range(y0, y1):
            r, g, b = px[x, y]
            if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) < 18:
                continue
            if is_neutral_bg and (max(r, g, b) - min(r, g, b)) > 38:
                continue
            col_hits += 1
        if col_hits >= 1:
            active_cols += 1
            active_px += col_hits
            if active_cols >= 3 and active_px >= 6:
                return True
    return False


def _rescue_row_timestamp_via_micro_crop(
    snapshot: WindowSnapshot,
    sb: Rect,
    row: SidebarChatRow,
    eff_today: date,
) -> None:
    """
    Run a targeted `2x`-upscaled Vision OCR pass on `row`'s top-right timestamp
    slot when pixel contrast confirmed timestamp ink that main-pass OCR missed.
    """
    fx0 = max(row.title_rect.right + 6.0, sb.right - 84.0)
    fx1 = sb.right - 8.0
    fy0 = max(sb.y, row.title_rect.y - 4.0)
    fy1 = min(sb.bottom, row.title_rect.y + 20.0)
    if fx1 - fx0 < 16.0 or fy1 - fy0 < 8.0:
        return
    crop_rect = Rect(fx0, fy0, fx1 - fx0, fy1 - fy0)
    try:
        t_boxes = _orig_ocr_region(snapshot, crop_rect)
    except Exception:  # noqa: BLE001
        return
    if not t_boxes:
        return
    t_boxes.sort(key=lambda b: b.rect.x)
    # Scan suffix combinations right-to-left so any left-edge title tail
    # (e.g. ['课科技', '12/19']) is discarded cleanly.
    max_k = min(3, len(t_boxes))
    for k in range(max_k, 0, -1):
        cand_txt = _join_time_boxes(t_boxes[-k:])
        if not cand_txt:
            continue
        iso_d, iso_at = resolve_wechat_sidebar_timestamp(cand_txt, today=eff_today)
        if iso_d is not None:
            row.time = cand_txt
            row.last_message_date = iso_d
            row.last_message_at = iso_at
            row.time_status = "parsed"
            return
    if row.time is None:
        raw_last = clean_time_ocr_noise(t_boxes[-1].text)
        if (
            raw_last
            and any(ch.isalnum() for ch in raw_last)
            and not raw_last.startswith(("@", "＠"))
        ):
            row.time = raw_last


def _populate_row_time_metadata(
    snapshot: WindowSnapshot,
    px: Any,
    img_w: int,
    img_h: int,
    sb: Rect,
    row: SidebarChatRow,
    *,
    eff_today: date,
    allow_rescue_ocr: bool,
) -> None:
    if row.time is not None:
        iso_d, iso_at = resolve_wechat_sidebar_timestamp(row.time, today=eff_today)
        if iso_d is not None:
            row.last_message_date = iso_d
            row.last_message_at = iso_at
            row.time_status = "parsed"
            return
        row.time_status = "unparsed"

    if (
        not row.top_clipped
        and not row.bottom_clipped
        and px is not None
        and img_w > 0
        and img_h > 0
        and _has_sidebar_timestamp_slot_ink(px, img_w, img_h, sb, row)
    ):
        row._had_time_ink = True
        row.time_status = "unparsed"
        if allow_rescue_ocr:
            _rescue_row_timestamp_via_micro_crop(snapshot, sb, row, eff_today)
        return

    row.time_status = (
        "unparsed" if (row._had_time_ink or row.time is not None) else "empty_in_ui"
    )


def extract_sidebar_chat_rows(
    snapshot: WindowSnapshot,
    sidebar_list: Rect,
    *,
    ocr_fn: Callable[..., list[OCRTextBox]] | None = None,
    detect_badges: bool = True,
    today: date | None = None,
) -> list[SidebarChatRow]:
    """
    Extract visible chat session rows from WeChat's left sidebar in top-to-bottom order.

    When running against a real `CGImage` via `ocr_region`, crops out the left `[0..54pt]`
    avatar+badge column during main text OCR so Apple Vision never merges a `99+` badge or
    avatar monogram onto an adjacent row title, slices tall sidebars (`> 620pt`) into
    overlapping `360pt` bands (`2x`-upscaled automatically on `@1x` displays), and
    batch-recognizes numeric red badges in a single normalized `en-US` pass.
    """
    if sidebar_list.width < 110.0:
        logger.info(
            "Sidebar collapsed to %.0fpt (<110pt avatar-only mode); skipping sidebar OCR",
            sidebar_list.width,
        )
        return []

    eff_ocr = ocr_fn if ocr_fn is not None else _wx_ax.ocr_region
    is_real_cg = _is_real_cg_image(snapshot.cg_image)
    use_cropped_text_ocr = eff_ocr is _orig_ocr_region and is_real_cg
    eff_today = today if today is not None else date.today()

    if use_cropped_text_ocr:
        right_trim = 4.0 if sidebar_list.width >= 160.0 else 0.0
        text_scan_rect = Rect(
            sidebar_list.x + 54.0,
            sidebar_list.y,
            max(20.0, sidebar_list.width - 54.0 - right_trim),
            sidebar_list.height,
        )
        if text_scan_rect.height > 620.0:
            boxes = _wx_vis.ocr_region_banded(
                snapshot,
                text_scan_rect,
                band_height=540.0,
                overlap=84.0,
                min_height=620.0,
                ocr_fn=eff_ocr,
            )
        else:
            boxes = eff_ocr(snapshot, text_scan_rect)
    else:
        boxes = eff_ocr(snapshot, sidebar_list)

    if not boxes:
        return []

    badge_zone_boxes: list[OCRTextBox] = []
    text_zone_boxes: list[OCRTextBox] = []
    for box in boxes:
        if box.rect.x < sidebar_list.x + 48.0 or box.rect.right <= sidebar_list.x + 54.0:
            badge_zone_boxes.append(box)
        else:
            text_zone_boxes.append(box)

    clusters = _cluster_horizontal_rows(text_zone_boxes, cy_tolerance=8.0)
    if not clusters:
        return []

    parsed_candidates = [
        _parse_title_line_candidate(snapshot, sidebar_list, c) for c in clusters
    ]
    banner_indices: set[int] = set()
    for idx in range(len(clusters)):
        if _is_pinned_banner_cluster(sidebar_list, clusters, idx, parsed_candidates):
            banner_indices.add(idx)
            parsed_candidates[idx] = None

    title_max_start_x = min(sidebar_list.x + 98.0, sidebar_list.right - 12.0)
    time_min_start_x = max(sidebar_list.x + 68.0, sidebar_list.right - 108.0)

    rows: list[SidebarChatRow] = []
    row_preview_boxes: list[list[OCRTextBox]] = []

    for idx, cluster in enumerate(clusters):
        if idx in banner_indices:
            continue
        cluster_y = cluster[0].rect.y
        if rows and 10.0 <= (cluster_y - rows[-1].title_rect.y) < 38.0:
            cur_row = rows[-1]
            joined_raw = _join_time_boxes(cluster)
            if (
                cur_row.time is None
                and cluster[0].rect.x > title_max_start_x
                and (
                    cluster[-1].rect.right >= sidebar_list.right - 36.0
                    or cluster[0].rect.x >= time_min_start_x
                )
                and _wx_ax._TIME_LIKE_RE.match(joined_raw)
            ):
                cur_row.time = joined_raw
                continue

            if cur_row.preview is None:
                cleaned = _strip_trailing_mute_noise(sidebar_list, cluster)
                if cleaned:
                    preview_txt = _join_boxes_text(cleaned, allow_wide_gap=True)
                    if preview_txt:
                        cur_row.preview = preview_txt
                        row_preview_boxes[-1] = cleaned
            continue

        cand = parsed_candidates[idx]
        if cand is None:
            continue
        title_box, parsed_time, had_unparsed_time_box = cand
        if not rows and _is_top_orphan_preview_cluster(
            snapshot,
            sidebar_list,
            clusters,
            idx,
            title_box,
            parsed_candidates,
            banner_indices,
        ):
            continue

        # Drop severely bottom-sliced title glyphs touching the bottom clip edge
        # (which Apple Vision can misread as phantom names like "王小明" -> "千小明").
        if (
            title_box.rect.bottom >= sidebar_list.bottom - 1.5
            or title_box.rect.y > sidebar_list.bottom - 10.0
        ):
            continue

        chat_name = title_box.text.strip()
        if not chat_name:
            continue

        title_col_min = max(sidebar_list.x + 62.0, title_box.rect.x - 16.0)
        title_col_max = min(sidebar_list.right - 10.0, title_box.rect.right + 24.0)
        edges = detect_title_edge_emoji_pixels(
            snapshot.image_1x,
            title_box.rect,
            col_min_x=title_col_min,
            col_max_x=title_col_max,
        )
        sx, sy = snapshot.rect_to_screen_center(title_box.rect)
        target = _wx_ax.ScreenTarget(
            screen_x=sx,
            screen_y=sy,
            local_rect=title_box.rect,
            text=chat_name,
            emoji_edges=edges,
        )
        top_clipped = title_box.rect.y < sidebar_list.y + 12.0
        saw_banner_above = any(b_i < idx for b_i in banner_indices)
        rows.append(
            SidebarChatRow(
                chat_name=chat_name,
                title_rect=title_box.rect,
                screen_target=target,
                time=parsed_time,
                top_clipped=top_clipped,
                raw_ocr_title=chat_name,
                emoji_edges=edges,
                is_non_chat_folder=is_sidebar_aggregator_name(chat_name),
                _had_time_ink=had_unparsed_time_box,
                _saw_pinned_banner_before=saw_banner_above,
            )
        )
        row_preview_boxes.append([])

    for row in rows:
        row.bottom_clipped = (
            row.title_rect.y > sidebar_list.bottom - 38.0 and row.preview is None
        )

    if not rows:
        return rows

    rgb = (
        snapshot.image_1x
        if snapshot.image_1x.mode == "RGB"
        else snapshot.image_1x.convert("RGB")
    )
    px = rgb.load()
    img_w, img_h = rgb.size

    for row in rows:
        if px is not None and img_w > 0 and img_h > 0:
            row._row_bg_rgb = _estimate_row_bg_rgb(
                px,
                img_w,
                img_h,
                sidebar_list,
                row.title_rect.y,
                row.title_rect.height,
            )
        _populate_row_time_metadata(
            snapshot,
            px,
            img_w,
            img_h,
            sidebar_list,
            row,
            eff_today=eff_today,
            allow_rescue_ocr=(use_cropped_text_ocr and detect_badges),
        )

    if not detect_badges:
        return rows

    if px is not None and img_w > 0 and img_h > 0:
        av_geoms = _measure_frame_avatars(
            px,
            img_w,
            img_h,
            sidebar_list,
            rows,
            force_avatar_column=is_real_cg,
        )
        pending_native_badges: list[
            tuple[SidebarChatRow, Rect, _RowAvatarGeometry, bool]
        ] = []
        for idx, row in enumerate(rows):
            pending_item = _detect_row_unread_badge(
                snapshot,
                px,
                img_w,
                img_h,
                sidebar_list,
                row,
                av_geoms[idx],
                badge_zone_boxes,
                eff_ocr,
                use_native_batch_ocr=(use_cropped_text_ocr or is_real_cg),
            )
            if pending_item is not None:
                cap_rect, av_g, fused_g = pending_item
                pending_native_badges.append((row, cap_rect, av_g, fused_g))
        if pending_native_badges:
            _batch_ocr_badge_digits(snapshot, sidebar_list, pending_native_badges)

    for idx, row in enumerate(rows):
        _populate_preview_metadata(
            rgb, sidebar_list, row, row_preview_boxes[idx]
        )

    return rows


def _is_sidebar_bottom_visible(
    image_1x: Image.Image,
    sb: Rect,
    rows: list[SidebarChatRow],
) -> bool:
    """
    Return True when uniform empty sidebar background (`>= 64pt` tall) is visible
    below the last session row, proving the entire chat list fits without scrolling.
    """
    w, h = image_1x.size
    if w <= 0 or h <= 0 or sb.width < 110.0 or sb.height < 120.0:
        return False

    if not rows:
        row_end = sb.y + 8.0
    else:
        last = rows[-1]
        # Every WeChat sidebar row highlight container spans ~64pt (~52pt below title_y),
        # even when the second-line preview is blank.
        row_end = max(last.title_rect.bottom + 14.0, last.title_rect.y + 52.0)
        if sb.bottom - row_end < 64.0:
            return False

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return False

    x0 = max(0, int(sb.x) + 12)
    x1 = min(w, int(sb.right) - 16)
    y0 = max(0, int(row_end) + 12)
    y1 = min(h, int(sb.bottom) - 6)
    if x1 - x0 < 24 or y1 - y0 < 40:
        return False

    # Sample reference background from the empty strip BELOW row_end so a selected
    # or pinned last row's highlight fill never causes a false negative.
    bg_r, bg_g, bg_b = _estimate_row_bg_rgb(
        px, w, h, sb, float(y0 + 4), float(max(12, y1 - y0 - 8))
    )

    uniform = 0
    total = 0
    step_x = max(2, (x1 - x0) // 24)
    for y in range(y0, y1, 3):
        for x in range(x0, x1, step_x):
            total += 1
            r, g, b = px[x, y]
            if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) <= 10:
                uniform += 1
    return total >= 16 and (uniform / total) >= 0.97


def _sidebar_signature(image_1x: Image.Image, sb: Rect) -> bytes:
    """Compute a downsampled sidebar signature with right inset masking scrollbar thumbs."""
    right_inset = 16 if sb.width >= 160.0 else 12
    return compute_region_signature(
        image_1x,
        sb,
        grid_size=(48, 64),
        insets=(6, 4, right_inset, 4),
    )


_STITCH_ELLIPSIS_RUN_RE = re.compile(
    r"(?:[…⋯]+[.…•·・∙‧･⋯]*|(?:[.…•·・∙‧･⋯]\s*){2,})"
)
_STITCH_SINGLE_DOT_AT_RE = re.compile(
    r"(?<=[^\x00-\x7f\s.…•·・∙‧･⋯])[.·•・∙‧･](?=\s*[@＠])"
)


def _stitch_title_fold(name: str) -> str:
    """Fold OCR ellipsis, WeCom `.@Org` / `…@Org` / clipped `..@`, middle-dot, and CJK variants."""
    cleaned = name.strip()
    if not cleaned:
        return ""
    pref, is_el, org = split_elided_chat_title(cleaned)
    if is_el and org is not None:
        return f"{_script_compact_fold(pref)}…@{_script_compact_fold(org)}"
    if is_el:
        return f"{_script_compact_fold(pref)}…"
    base, ne_org, _ = split_wecom_org_suffix(cleaned)
    if ne_org is not None:
        return f"{_script_compact_fold(base)}@{_script_compact_fold(ne_org)}"
    unified = _STITCH_ELLIPSIS_RUN_RE.sub("…", cleaned)
    unified = _STITCH_SINGLE_DOT_AT_RE.sub("…", unified)
    return _script_compact_fold(unified)


def _is_clipped_wecom_at_stitch_variant(lhs_key: str, rhs_key: str) -> bool:
    """Match `'某某群…'` against right-edge-clipped `'某某群…@'` across adjacent frames."""
    if not lhs_key or not rhs_key or lhs_key == rhs_key:
        return False
    l_base = lhs_key[:-1] if lhs_key.endswith("…@") else lhs_key
    r_base = rhs_key[:-1] if rhs_key.endswith("…@") else rhs_key
    return (
        l_base == r_base
        and l_base.endswith("…")
        and len(l_base) >= 5
    )


def _peel_matching_glued_time(raw_title: str, other_time: str | None) -> str | None:
    """If `raw_title` still has an unsplit trailing timestamp matching `other_time`, return peeled title."""
    if not raw_title or not other_time:
        return None
    norm_other = _norm_time_for_compare(other_time)
    if not norm_other:
        return None
    for cand_title, _norm_tail, full_cand in _iter_glued_time_candidates(raw_title):
        if _norm_time_for_compare(full_cand) == norm_other:
            return cand_title
    return None


def _has_cjk_discriminator_conflict(lhs: str, rhs: str) -> bool:
    """Return True when `lhs` and `rhs` differ on numeral/ordinal or paired-antonym discriminators."""
    if not lhs or not rhs or lhs == rhs:
        return False
    l_elided = "…" in lhs
    r_elided = "…" in rhs
    if l_elided or r_elided:
        l_pre = lhs.split("…", 1)[0]
        r_pre = rhs.split("…", 1)[0]
        n_pre = min(len(l_pre), len(r_pre))
        if n_pre > 0 and _has_cjk_discriminator_conflict(
            l_pre[:n_pre], r_pre[:n_pre]
        ):
            return True
        l_org = lhs.split("@", 1)[1] if "@" in lhs else ""
        r_org = rhs.split("@", 1)[1] if "@" in rhs else ""
        if (
            l_org
            and r_org
            and "…" not in l_org
            and "…" not in r_org
            and _has_cjk_discriminator_conflict(l_org, r_org)
        ):
            return True
        return False

    lhs_digits = [c for c in lhs if c.isascii() and c.isdigit()]
    rhs_digits = [c for c in rhs if c.isascii() and c.isdigit()]
    if lhs_digits != rhs_digits:
        return True

    lhs_circ = [
        c
        for c in lhs
        if ("\u2460" <= c <= "\u24ff") or ("\u3251" <= c <= "\u32bf")
    ]
    rhs_circ = [
        c
        for c in rhs
        if ("\u2460" <= c <= "\u24ff") or ("\u3251" <= c <= "\u32bf")
    ]
    if lhs_circ and rhs_circ and lhs_circ != rhs_circ:
        return True
    if len(lhs) == len(rhs):
        for a, b in zip(lhs, rhs):
            if a == b:
                continue
            if (
                a in _HARD_SIBLING_DISCRIMINATOR_CHARS
                or b in _HARD_SIBLING_DISCRIMINATOR_CHARS
            ):
                return True
            if any(a in grp and b in grp for grp in _PAIRED_DISCRIMINATOR_GROUPS):
                return True
        return False
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, lhs, rhs).get_opcodes():
        if tag == "equal":
            continue
        seg_a = lhs[i1:i2]
        seg_b = rhs[j1:j2]
        if any(c in _HARD_SIBLING_DISCRIMINATOR_CHARS for c in seg_a + seg_b):
            return True
        if tag == "replace" and any(
            any(a in grp for a in seg_a) and any(b in grp for b in seg_b)
            for grp in _PAIRED_DISCRIMINATOR_GROUPS
        ):
            return True
    return False


def _short_cjk_1diff_similarity(lhs: str, rhs: str) -> float:
    if (
        len(lhs) != len(rhs)
        or not (2 <= len(lhs) <= 4)
        or not all(_is_cjk_ideograph(c) for c in lhs)
        or not all(_is_cjk_ideograph(c) for c in rhs)
    ):
        return 0.0
    if _has_cjk_discriminator_conflict(lhs, rhs):
        return 0.0
    diffs = [(a, b) for a, b in zip(lhs, rhs) if a != b]
    if len(diffs) != 1:
        return 0.0
    return _cjk_glyph_similarity(diffs[0][0], diffs[0][1])


def _pair_overlap_score(old: SidebarChatRow, new: SidebarChatRow) -> float:
    old_t_norm = _norm_time_for_compare(old.time) or None
    new_t_norm = _norm_time_for_compare(new.time) or None
    same_time = bool(old_t_norm and new_t_norm and old_t_norm == new_t_norm)
    same_preview = False
    if old.preview and new.preview:
        same_preview = (
            old.preview == new.preview
            or old.preview.startswith(new.preview)
            or new.preview.startswith(old.preview)
            or SequenceMatcher(None, old.preview, new.preview).ratio() >= 0.85
        )

    eff_old_name = old.chat_name
    eff_new_name = new.chat_name
    if old.time is None and new.time is not None:
        peeled_old = _peel_matching_glued_time(old.chat_name, new.time)
        if peeled_old:
            eff_old_name = peeled_old
            same_time = True
    elif new.time is None and old.time is not None:
        peeled_new = _peel_matching_glued_time(new.chat_name, old.time)
        if peeled_new:
            eff_new_name = peeled_new
            same_time = True

    old_fold = _stitch_title_fold(eff_old_name)
    new_fold = _stitch_title_fold(eff_new_name)
    old_base, old_org, _ = split_wecom_org_suffix(eff_old_name)
    new_base, new_org, _ = split_wecom_org_suffix(eff_new_name)
    same_wecom_fold = (
        old_org is not None
        and new_org is not None
        and _script_compact_fold(old_base) == _script_compact_fold(new_base)
        and _script_compact_fold(old_org) == _script_compact_fold(new_org)
    )
    if (
        eff_old_name == eff_new_name
        or (old_fold and old_fold == new_fold)
        or same_wecom_fold
    ):
        score = 3.0
    elif _is_clipped_wecom_at_stitch_variant(old_fold, new_fold):
        score = 2.6
    else:
        lhs = old_fold or eff_old_name.casefold()
        rhs = new_fold or eff_new_name.casefold()
        lhs_digits = [c for c in lhs if c.isascii() and c.isdigit()]
        rhs_digits = [c for c in rhs if c.isascii() and c.isdigit()]
        sibling_conflict = (
            (
                lhs_digits != rhs_digits
                and not lhs.endswith("…")
                and not rhs.endswith("…")
            )
            or _has_cjk_discriminator_conflict(lhs, rhs)
        )
        cjk_sim = _short_cjk_1diff_similarity(lhs, rhs)
        ratio = SequenceMatcher(None, lhs, rhs).ratio()
        if not sibling_conflict and min(len(lhs), len(rhs)) >= 5 and ratio >= 0.86:
            score = 2.0
        elif not sibling_conflict and ratio >= 0.65 and (same_time or same_preview):
            score = 1.6
        elif cjk_sim >= 0.68:
            score = (
                2.0
                if (same_time and same_preview)
                else (1.6 if (same_time or same_preview) else 1.2)
            )
        else:
            return -5.0

    if old.time and new.time:
        score += 1.5 if same_time else -1.5
    if old.preview and new.preview:
        if old.preview == new.preview:
            score += 1.5
        elif same_preview:
            score += 0.9
        else:
            score -= 2.0
    return score


def _merge_overlapping_row_in_place(
    target: SidebarChatRow, incoming: SidebarChatRow
) -> bool:
    """Fill in clipped fields on `target` from `incoming` without losing unclipped badges."""
    changed = False
    inc_rank = _TIME_STATUS_RANK.get(incoming.time_status, 0)
    tgt_rank = _TIME_STATUS_RANK.get(target.time_status, 0)
    if (target.time is None and incoming.time is not None) or inc_rank > tgt_rank:
        if incoming.time is not None:
            peeled_t = _peel_matching_glued_time(target.chat_name, incoming.time)
            if peeled_t and _stitch_title_fold(peeled_t) == _stitch_title_fold(
                incoming.chat_name
            ):
                target.chat_name = incoming.chat_name
                target.raw_ocr_title = incoming.raw_ocr_title or incoming.chat_name
            target.time = incoming.time
        target.last_message_date = incoming.last_message_date
        target.last_message_at = incoming.last_message_at
        target.time_status = incoming.time_status
        target._had_time_ink = target._had_time_ink or incoming._had_time_ink
        changed = True
    if target._row_bg_rgb is None and incoming._row_bg_rgb is not None:
        target._row_bg_rgb = incoming._row_bg_rgb
    if incoming._saw_pinned_banner_before and not target._saw_pinned_banner_before:
        target._saw_pinned_banner_before = True
    if (target.preview is None or target.bottom_clipped) and incoming.preview is not None:
        if target.preview != incoming.preview:
            target.preview = incoming.preview
            changed = True
    if target.bottom_clipped and not incoming.bottom_clipped:
        target.bottom_clipped = False
        changed = True
    if incoming.mentioned_me and not target.mentioned_me:
        target.mentioned_me = True
        target.unread = True
        changed = True
    if incoming.has_draft and not target.has_draft:
        target.has_draft = True
        changed = True

    if not incoming.top_clipped:
        if incoming.unread and not target.unread:
            target.unread = True
            changed = True
        if target.unread_badge is None and incoming.unread_badge is not None:
            target.unread_badge = incoming.unread_badge
            changed = True
        if target.unread_count is None and incoming.unread_count is not None:
            target.unread_count = incoming.unread_count
            changed = True
        if incoming.unread_count_capped and not target.unread_count_capped:
            target.unread_count_capped = True
            changed = True
    else:
        if incoming.unread and not target.unread:
            target.unread = True
            changed = True
        if target.unread_count is None and incoming.unread_count is not None:
            target.unread_count = incoming.unread_count
            if incoming.unread_count_capped:
                target.unread_count_capped = True
            changed = True

    return changed


def _merge_sidebar_rows(
    accumulated: list[SidebarChatRow],
    cur_rows: list[SidebarChatRow],
) -> tuple[int, int]:
    """
    Stitch `cur_rows` onto `accumulated` via highest-scoring suffix-prefix overlap,
    tolerating both a top-clipped head row on `cur_rows` (`f_start in (0, 1)`) and a
    bottom-clipped truncated tail row on `accumulated` (`acc_trim in (0, 1)`).
    """
    if not cur_rows:
        return 0, 0
    if not accumulated:
        accumulated.extend(cur_rows)
        return len(cur_rows), 0

    best_score = -1.0
    best_match: tuple[int, int, int] | None = None  # (acc_trim, f_start, overlap_k)
    n_acc = len(accumulated)
    n_cur = len(cur_rows)
    acc_trims = (0, 1) if (n_acc >= 2 and accumulated[-1].bottom_clipped) else (0,)

    for acc_trim in acc_trims:
        eff_n_acc = n_acc - acc_trim
        for f_start in (0, 1):
            if f_start >= n_cur:
                continue
            if (
                f_start == 1
                and not cur_rows[0].top_clipped
                and cur_rows[0].title_rect.y >= 78.0
            ):
                continue
            max_k = min(eff_n_acc, n_cur - f_start)
            for k in range(1, max_k + 1):
                total = 0.0
                valid = True
                for i in range(k):
                    sc = _pair_overlap_score(
                        accumulated[eff_n_acc - k + i], cur_rows[f_start + i]
                    )
                    if sc < 0.0:
                        valid = False
                        break
                    total += sc
                if not valid:
                    continue
                mean_sc = total / k
                if mean_sc >= 2.0 and total > best_score:
                    best_score = total
                    best_match = (acc_trim, f_start, k)

    updated = 0
    if best_match is not None:
        acc_trim, f_start, k = best_match
        if acc_trim == 1:
            accumulated.pop()
            n_acc -= 1
            updated += 1
        for i in range(k):
            if _merge_overlapping_row_in_place(
                accumulated[n_acc - k + i], cur_rows[f_start + i]
            ):
                updated += 1
        tail_start = f_start + k
    else:
        # Contiguous internal sub-block containment alignment (e.g. after cold-start
        # scroll calibration restores to the top with 1 fewer bottom row visible).
        best_sub_score = -1.0
        best_sub: tuple[int, int, int] | None = None  # (start_idx, f_start, m)
        min_start = max(0, n_acc - max(20, 2 * n_cur))
        cur_trims = (0, 1) if (n_cur >= 2 and cur_rows[-1].bottom_clipped) else (0,)
        for f_start in (0, 1):
            if f_start >= n_cur:
                continue
            if f_start == 1 and not cur_rows[0].top_clipped:
                continue
            for cur_trim in cur_trims:
                m = n_cur - cur_trim - f_start
                if m <= 0 or m > n_acc:
                    continue
                if n_cur >= 3 and m < 2:
                    continue
                eff_min_start = max(min_start, 1 if f_start == 1 else 0)
                max_start_incl = (
                    (n_acc - m - 1) if cur_trim == 1 else (n_acc - m)
                )
                for start_idx in range(eff_min_start, max_start_incl + 1):
                    total = 0.0
                    valid = True
                    for i in range(m):
                        sc = _pair_overlap_score(
                            accumulated[start_idx + i], cur_rows[f_start + i]
                        )
                        if sc < 0.0:
                            valid = False
                            break
                        total += sc
                    if not valid:
                        continue
                    mean_sc = total / m
                    req_mean = 2.0 if m >= 2 else 3.5
                    if mean_sc >= req_mean and total > best_sub_score:
                        best_sub_score = total
                        best_sub = (start_idx, f_start, m)

        if best_sub is not None:
            start_idx, f_start, m = best_sub
            for i in range(m):
                if _merge_overlapping_row_in_place(
                    accumulated[start_idx + i], cur_rows[f_start + i]
                ):
                    updated += 1
            return 0, updated

        # 1-outlier internal sub-block containment (`m >= 4`) for tall-window
        # cold-start calibration (`rows0` vs `cal_rows`) when 1 row suffered an OCR flip.
        if n_cur >= 4:
            best_sub_1bad_score = -1.0
            best_sub_1bad: tuple[int, int, int, int] | None = None
            for f_start in (0, 1):
                if f_start >= n_cur:
                    continue
                if f_start == 1 and not cur_rows[0].top_clipped:
                    continue
                for cur_trim in cur_trims:
                    m = n_cur - cur_trim - f_start
                    if m < 4 or m > n_acc:
                        continue
                    eff_min_start = max(min_start, 1 if f_start == 1 else 0)
                    max_start_incl = (
                        (n_acc - m - 1) if cur_trim == 1 else (n_acc - m)
                    )
                    for start_idx in range(eff_min_start, max_start_incl + 1):
                        p_scores = [
                            _pair_overlap_score(
                                accumulated[start_idx + i],
                                cur_rows[f_start + i],
                            )
                            for i in range(m)
                        ]
                        bad_idxs = [
                            i for i, sc in enumerate(p_scores) if sc < 0.0
                        ]
                        if len(bad_idxs) != 1:
                            continue
                        good_scores = [sc for sc in p_scores if sc >= 0.0]
                        if len(good_scores) < 3 or any(
                            sc < 2.0 for sc in good_scores
                        ):
                            continue
                        good_sum = sum(good_scores)
                        if (
                            good_sum / len(good_scores)
                        ) >= 2.5 and good_sum > best_sub_1bad_score:
                            best_sub_1bad_score = good_sum
                            best_sub_1bad = (
                                start_idx,
                                f_start,
                                m,
                                bad_idxs[0],
                            )
            if best_sub_1bad is not None:
                start_idx, f_start, m, bad_i = best_sub_1bad
                for i in range(m):
                    if (
                        i == bad_i
                        and not accumulated[start_idx + i].bottom_clipped
                    ):
                        continue
                    if _merge_overlapping_row_in_place(
                        accumulated[start_idx + i], cur_rows[f_start + i]
                    ):
                        updated += 1
                return 0, updated

        # Tier 2a: 1-outlier contiguous suffix-prefix overlap (`k >= 3`), tolerating
        # a single corrupted boundary/middle OCR row when >=2 remaining rows align cleanly.
        best_t2a_score = -1.0
        best_t2a: tuple[int, int, int, int] | None = None  # (acc_trim, f_start, k, bad_i)
        for acc_trim in acc_trims:
            eff_n_acc = n_acc - acc_trim
            for f_start in (0, 1):
                if f_start >= n_cur:
                    continue
                if (
                    f_start == 1
                    and not cur_rows[0].top_clipped
                    and cur_rows[0].title_rect.y >= 78.0
                ):
                    continue
                max_k = min(eff_n_acc, n_cur - f_start)
                for k in range(3, max_k + 1):
                    p_scores = [
                        _pair_overlap_score(
                            accumulated[eff_n_acc - k + i], cur_rows[f_start + i]
                        )
                        for i in range(k)
                    ]
                    bad_idxs = [i for i, sc in enumerate(p_scores) if sc < 0.0]
                    if len(bad_idxs) != 1 or bad_idxs[0] >= k - 1:
                        continue
                    good_scores = [sc for sc in p_scores if sc >= 0.0]
                    if len(good_scores) < 2 or any(sc < 2.0 for sc in good_scores):
                        continue
                    good_sum = sum(good_scores)
                    if (good_sum / len(good_scores)) >= 2.5 and good_sum > best_t2a_score:
                        best_t2a_score = good_sum
                        best_t2a = (acc_trim, f_start, k, bad_idxs[0])

        if best_t2a is not None:
            acc_trim, f_start, k, bad_i = best_t2a
            if acc_trim == 1:
                accumulated.pop()
                n_acc -= 1
                updated += 1
            for i in range(k):
                if i == bad_i and not accumulated[n_acc - k + i].bottom_clipped:
                    continue
                if _merge_overlapping_row_in_place(
                    accumulated[n_acc - k + i], cur_rows[f_start + i]
                ):
                    updated += 1
            tail_start = f_start + k
        else:
            # Tier 2b: Dropped-row / upper-noise gap anchor (`f_start in 1..4`, `k >= 2`),
            # handling frames where Vision dropped 1-2 upper rows (`dy >= 1.55 * pitch`)
            # while the remaining suffix aligns with >=2 rows of `accumulated`.
            adj_dys = sorted(
                cur_rows[idx + 1].title_rect.y - cur_rows[idx].title_rect.y
                for idx in range(n_cur - 1)
                if 44.0
                <= (cur_rows[idx + 1].title_rect.y - cur_rows[idx].title_rect.y)
                <= 88.0
            )
            row_pitch = adj_dys[len(adj_dys) // 2] if adj_dys else 62.0
            min_gap_dy = 1.55 * row_pitch

            best_t2b_score = -1.0
            best_t2b: tuple[int, int, int] | None = None
            for acc_trim in acc_trims:
                eff_n_acc = n_acc - acc_trim
                for f_start in range(1, min(n_cur - 1, 5)):
                    max_k = min(eff_n_acc, n_cur - f_start)
                    if max_k < 2:
                        continue
                    has_vertical_gap = (
                        cur_rows[0].title_rect.y - 58.0 >= min_gap_dy
                        or any(
                            (cur_rows[j + 1].title_rect.y - cur_rows[j].title_rect.y)
                            >= min_gap_dy
                            for j in range(f_start)
                        )
                    )
                    for k in range(2, max_k + 1):
                        if eff_n_acc - k < 1:
                            continue
                        p_scores = [
                            _pair_overlap_score(
                                accumulated[eff_n_acc - k + i], cur_rows[f_start + i]
                            )
                            for i in range(k)
                        ]
                        if any(sc < 2.0 for sc in p_scores):
                            continue
                        tot_sc = sum(p_scores)
                        if (tot_sc / k) < 2.5:
                            continue
                        up_lo = max(0, eff_n_acc - k - f_start - 3)
                        up_hi = eff_n_acc - k
                        upstream_slot_hit = any(
                            _pair_overlap_score(accumulated[u_idx], cur_rows[s_idx])
                            >= 2.0
                            for s_idx in range(f_start)
                            for u_idx in range(up_lo, up_hi)
                        )
                        if (
                            has_vertical_gap
                            or cur_rows[0].top_clipped
                            or upstream_slot_hit
                        ) and tot_sc > best_t2b_score:
                            best_t2b_score = tot_sc
                            best_t2b = (acc_trim, f_start, k)

            if best_t2b is not None:
                acc_trim, f_start, k = best_t2b
                if acc_trim == 1:
                    accumulated.pop()
                    n_acc -= 1
                    updated += 1
                for i in range(k):
                    if _merge_overlapping_row_in_place(
                        accumulated[n_acc - k + i], cur_rows[f_start + i]
                    ):
                        updated += 1
                tail_start = f_start + k
            else:
                tail_start = 1 if (n_cur > 1 and cur_rows[0].top_clipped) else 0

    new_rows = cur_rows[tail_start:]
    accumulated.extend(new_rows)
    return len(new_rows), updated


def _dedup_cross_frame_sidebar_rows(
    rows: list[SidebarChatRow],
) -> list[SidebarChatRow]:
    """
    Collapse bounded cross-frame stitch-boundary duplicate rows (`1 <= j - i <= 24`,
    `1 <= abs(df) <= 2`) while preserving genuinely distinct same-nickname contacts
    visible on the same frame (`df == 0`) or far apart in the conversation list.
    """
    if len(rows) < 2:
        return rows
    out: list[SidebarChatRow] = []
    for cand in rows:
        if cand.is_non_chat_folder:
            out.append(cand)
            continue
        cand_canon = (
            canonicalize_chat_title(cand.chat_name, edges=cand.emoji_edges)
            or cand.chat_name
        )
        merged_into_prev = False
        win_lo = max(0, len(out) - 24)
        for prev in reversed(out[win_lo:]):
            if prev.is_non_chat_folder:
                continue
            df = abs(int(cand._frame_idx) - int(prev._frame_idx))
            if not (1 <= df <= 2):
                continue
            prev_t = _norm_time_for_compare(prev.time)
            cand_t = _norm_time_for_compare(cand.time)
            if prev_t and cand_t and prev_t != cand_t:
                continue
            same_prev = False
            if prev.preview and cand.preview:
                p1 = " ".join(prev.preview.split()).casefold()
                p2 = " ".join(cand.preview.split()).casefold()
                same_prev = (
                    p1 == p2
                    or p1.startswith(p2)
                    or p2.startswith(p1)
                    or SequenceMatcher(None, p1, p2).ratio() >= 0.72
                )
                if not same_prev:
                    continue
            prev_canon = (
                canonicalize_chat_title(prev.chat_name, edges=prev.emoji_edges)
                or prev.chat_name
            )
            eff_prev = _peel_matching_glued_time(prev_canon, cand.time) or prev_canon
            eff_cand = _peel_matching_glued_time(cand_canon, prev.time) or cand_canon
            prev_key = _stitch_title_fold(eff_prev)
            cand_key = _stitch_title_fold(eff_cand)
            same_meta = bool((prev_t and cand_t and prev_t == cand_t) or same_prev)
            title_ok = (
                bool(prev_key and prev_key == cand_key)
                or _is_clipped_wecom_at_stitch_variant(prev_key, cand_key)
                or (
                    same_meta
                    and (
                        _short_cjk_1diff_similarity(prev_key, cand_key) >= 0.72
                        or matches_cjk_ocr_drift(eff_prev, eff_cand, is_prefix=False)
                    )
                )
            )
            if not title_ok:
                continue
            _merge_overlapping_row_in_place(prev, cand)
            merged_into_prev = True
            break
        if not merged_into_prev:
            out.append(cand)
    return out


_DATE_HORIZON_OLDER_STREAK_STOP = 6


def _has_passed_sidebar_date_horizon(
    rows: list[SidebarChatRow],
    target_iso: str,
    today_iso: str,
) -> bool:
    """
    Two-phase pinned-zone-safe horizon check for `last_active_on`:
    1. Confirm we have exited WeChat's top pinned-chats block (via pinned-banner
       detection, `>= 2` consecutive unselected neutral rows stepping in WeChat's
       pinned->unpinned background luminance direction, or uniform-background
       monotonic descent for accounts without pinned chats).
    2. Once outside the pinned block, return True only after `>= 6` consecutive
       `"parsed"` rows strictly older than `target_iso` (tolerating 3-row synced/draft
       out-of-order clusters without early cutoff).
    """
    top_neutral_lum: float | None = None
    unpinned_bg_streak = 0
    saw_bg_step = False
    confirmed_left_pinned = False
    older_streak = 0
    parsed_dates: list[str] = []
    non_folder_seen = 0

    for row in rows:
        if row.is_non_chat_folder or row.bottom_clipped:
            continue
        non_folder_seen += 1
        if row._saw_pinned_banner_before:
            confirmed_left_pinned = True

        bg = row._row_bg_rgb
        if bg is not None and (max(bg) - min(bg)) <= 16:
            lum = (bg[0] + bg[1] + bg[2]) / 3.0
            # Exclude unfocused gray selected / hover highlights (Dark ~72..82, Light ~200..223)
            # while keeping unselected Dark (~37..65) and unselected Light (~228..250) rows.
            if not (68.0 <= lum < 225.0):
                if top_neutral_lum is None:
                    top_neutral_lum = lum
                elif not confirmed_left_pinned:
                    is_unpinned_bg = (
                        (lum <= top_neutral_lum - 5.5)
                        if top_neutral_lum < 128.0
                        else (lum >= top_neutral_lum + 4.5)
                    )
                    if is_unpinned_bg:
                        unpinned_bg_streak += 1
                        if unpinned_bg_streak >= 2:
                            confirmed_left_pinned = True
                            saw_bg_step = True
                    else:
                        unpinned_bg_streak = 0

        if row.time_status == "parsed" and row.last_message_date is not None:
            parsed_dates.append(row.last_message_date)

        heuristic_unpinned = (
            not confirmed_left_pinned
            and not saw_bg_step
            and non_folder_seen >= 12
            and len(parsed_dates) >= 6
            and all(
                parsed_dates[i] >= parsed_dates[i + 1]
                for i in range(len(parsed_dates) - 1)
            )
        )
        eff_left_pinned = confirmed_left_pinned or heuristic_unpinned

        if not eff_left_pinned:
            older_streak = 0
        elif row.time_status == "parsed" and row.last_message_date:
            if row.last_message_date < target_iso:
                older_streak += 1
            else:
                older_streak = 0

    return older_streak >= _DATE_HORIZON_OLDER_STREAK_STOP


def inspect_recent_chats(
    limit: int | None = None,
    unread_only: bool = False,
    *,
    offset: int = 0,
    last_active_on: str | None = None,
    max_scrolls: int | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """
    Inspect WeChat's currently open chat and left-sidebar sessions with unread badges,
    `[Someone@me]` / `[Draft]` flags, timestamps, normalized ISO dates, and previews.

    Zero-click invariant: never synthesizes mouse clicks so unread badges remain intact.
    When `limit`, `offset`, `unread_only`, or `last_active_on` requires inspecting below
    the first visible screen, scrolls the sidebar downward and reliably rewinds it back
    to the top in `finally`.
    """
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be a non-negative integer")
    target_date = parse_iso_date_arg(last_active_on, "last_active_on")
    eff_today = today if today is not None else date.today()
    target_iso = target_date.isoformat() if target_date is not None else None
    today_iso = eff_today.isoformat()

    def _collapsed_payload(curr_chat: str | None) -> dict[str, Any]:
        base: dict[str, Any] = {
            "current_chat": curr_chat,
            "sidebar_collapsed": True,
            "recent_chats": [],
            "returned_count": 0,
            "scanned_count": 0,
            "offset": offset,
            "next_offset": None,
            "has_more": False,
        }
        if target_iso is not None:
            base["last_active_on"] = target_iso
            base["empty_time_count"] = 0
            base["unparsed_time_count"] = 0
            base["unknown_time_count"] = 0
        return base

    pid, snapshot, layout = _wx_ax.get_or_capture_main_window(post_activate_sleep=0.08)
    sb = layout.sidebar_list
    if sb.width >= 110.0 and hasattr(_wx_ax, "ensure_sidebar_root_view"):
        prev_snap = snapshot
        snapshot, layout = _wx_ax.ensure_sidebar_root_view(pid, snapshot, layout)
        sb = layout.sidebar_list
        if snapshot is not prev_snap and sb.width < 110.0:
            current_chat = (
                _wx_ax.extract_chat_title_from_header(snapshot, layout.chat_header)
                if layout.chat_header is not None
                else None
            )
            return _collapsed_payload(current_chat)
    current_chat = (
        _wx_ax.extract_chat_title_from_header(snapshot, layout.chat_header)
        if layout.chat_header is not None
        else None
    )
    if sb.width < 110.0:
        return _collapsed_payload(current_chat)

    rows0 = extract_sidebar_chat_rows(
        snapshot, sb, detect_badges=True, today=eff_today
    )
    exhausted = _is_sidebar_bottom_visible(snapshot.image_1x, sb, rows0)
    if exhausted and rows0:
        rows0[-1].bottom_clipped = False

    complete0 = [
        r for r in rows0 if not r.bottom_clipped and not r.is_non_chat_folder
    ]
    if target_date is not None and target_date > eff_today:
        empty0 = sum(1 for r in complete0 if r.time_status == "empty_in_ui")
        unparsed0 = sum(1 for r in complete0 if r.time_status == "unparsed")
        return {
            "current_chat": current_chat,
            "sidebar_collapsed": False,
            "recent_chats": [],
            "returned_count": 0,
            "scanned_count": len(complete0),
            "offset": offset,
            "next_offset": None,
            "has_more": False,
            "last_active_on": target_iso,
            "empty_time_count": empty0,
            "unparsed_time_count": unparsed0,
            "unknown_time_count": empty0 + unparsed0,
        }

    default_single_frame = (
        limit is None and not unread_only and offset == 0 and target_iso is None
    )
    complete_unread0 = [r for r in complete0 if r.unread]
    date_horizon_passed = (
        _has_passed_sidebar_date_horizon(rows0, target_iso, today_iso)
        if target_iso is not None
        else False
    )
    matching0 = [
        r
        for r in complete0
        if (not unread_only or r.unread)
        and (
            target_iso is None
            or (r.time_status == "parsed" and r.last_message_date == target_iso)
        )
    ]
    is_live_pid = hasattr(_wx_ax, "is_live_wechat_pid") and bool(
        _wx_ax.is_live_wechat_pid(pid)
    )
    needed_rows: int | None = (offset + limit) if limit is not None else None
    if target_iso is not None:
        wanted_more_than_frame0 = not date_horizon_passed and (
            needed_rows is None or len(matching0) < needed_rows + 1
        )
    elif not unread_only:
        eff_needed = (offset + limit) if limit is not None else (offset + len(complete0) + 1)
        wanted_more_than_frame0 = (limit is not None or offset > 0) and (
            len(complete0) < eff_needed
        )
    elif limit is not None:
        wanted_more_than_frame0 = len(complete_unread0) < (offset + limit)
    else:
        wanted_more_than_frame0 = (
            len(complete0) < _DEFAULT_UNREAD_SCAN_WINDOW
            or (offset > 0 and len(complete_unread0) <= offset)
        )

    need_scroll = True
    if default_single_frame or max_scrolls == 0:
        need_scroll = False
    elif exhausted and not (is_live_pid and wanted_more_than_frame0):
        need_scroll = False
    elif not wanted_more_than_frame0:
        need_scroll = False

    accumulated = list(rows0)
    frame_seq = 0
    scrolled_steps = 0
    if need_scroll:
        if target_iso is not None:
            target_complete: int | None = None
            target_unread: int | None = None
            target_date_matches: int | None = (
                (offset + limit + 1) if limit is not None else None
            )
            max_scan_complete: int | None = None
            eff_max_scrolls = (
                max_scrolls
                if max_scrolls is not None
                else min(60, max(35, (offset + (limit or 25)) // 2 + 15))
            )
        elif not unread_only and (limit is not None or offset > 0):
            target_complete = offset + (limit if limit is not None else 20)
            target_unread = None
            target_date_matches = None
            max_scan_complete = None
            eff_max_scrolls = (
                max_scrolls
                if max_scrolls is not None
                else min(60, max(15, target_complete // 2 + 4))
            )
        elif limit is None:
            target_complete = None
            target_unread = None
            target_date_matches = None
            max_scan_complete = max(_DEFAULT_UNREAD_SCAN_WINDOW, offset * 3 + 20)
            eff_max_scrolls = (
                max_scrolls
                if max_scrolls is not None
                else max(_DEFAULT_UNREAD_MAX_SCROLLS, min(60, offset + 10))
            )
        else:
            target_complete = None
            target_unread = offset + limit
            target_date_matches = None
            max_scan_complete = min(220, max(50, target_unread * 4))
            eff_max_scrolls = (
                max_scrolls
                if max_scrolls is not None
                else min(60, max(15, target_unread))
            )

        _wx_ax.dismiss_search_popup_if_open()
        ensure_main_window_frontmost(
            pid, snapshot.window_id, snapshot.bounds, snapshot.title
        )

        top_sig_0: bytes | None = _sidebar_signature(snapshot.image_1x, sb)
        last_sig: bytes | None = top_sig_0
        main_win: dict[str, Any] = {
            "window_id": snapshot.window_id,
            "title": snapshot.title,
            "bounds": snapshot.bounds,
        }
        needs_rewind = False
        upward_sign: int | None = _wx_ax._CACHED_UPWARD_SCROLL_SIGN
        scrolled_steps = 0
        stationary_count = 0
        no_progress_count = 0

        sidebar_ctx = target_window_context(pid, snapshot.window_id)
        sidebar_ctx.__enter__()
        try:
            if upward_sign is None:
                needs_rewind = True
                upward_sign = _wx_ax.get_upward_scroll_sign(main_win, sb)
                main_win = _wx_ax.find_main_wechat_window(pid)
                prev_bounds = snapshot.bounds
                snapshot = _wx_ax.capture_window(main_win)
                if (snapshot.bounds.width, snapshot.bounds.height) != (
                    prev_bounds.width,
                    prev_bounds.height,
                ):
                    layout = _wx_ax.detect_main_window_layout(snapshot.image_1x)
                    sb = layout.sidebar_list
                    top_sig_0 = None
                if sb.width >= 110.0:
                    last_sig = _sidebar_signature(snapshot.image_1x, sb)
                    if top_sig_0 is None or not signatures_match(last_sig, top_sig_0):
                        cal_rows = extract_sidebar_chat_rows(
                            snapshot, sb, detect_badges=True, today=eff_today
                        )
                        frame_seq += 1
                        for cr in cal_rows:
                            cr._frame_idx = frame_seq
                        _merge_sidebar_rows(accumulated, cal_rows)
                        accumulated[:] = _dedup_cross_frame_sidebar_rows(accumulated)

            if is_live_pid and sb.width >= 110.0 and upward_sign is not None:
                check_cancelled()
                center = snapshot.rect_to_screen_center(sb)
                for b_i in range(3):
                    _wx_ax.post_scroll(center, upward_sign * 90)
                    if b_i < 2:
                        time.sleep(0.015)
                time.sleep(0.10)
                main_win = _wx_ax.find_main_wechat_window(pid)
                probe_snap = _wx_ax.capture_window(main_win)
                if (probe_snap.bounds.width, probe_snap.bounds.height) != (
                    snapshot.bounds.width,
                    snapshot.bounds.height,
                ):
                    layout = _wx_ax.detect_main_window_layout(probe_snap.image_1x)
                    sb = layout.sidebar_list
                snapshot = probe_snap
                if sb.width >= 110.0:
                    probe_sig = _sidebar_signature(snapshot.image_1x, sb)
                    if last_sig is None or not signatures_match(probe_sig, last_sig):
                        needs_rewind = True
                        prev_p = probe_sig
                        p_stat = 0
                        for _ in range(max(12, eff_max_scrolls)):
                            check_cancelled()
                            center = snapshot.rect_to_screen_center(sb)
                            for b_i in range(3):
                                _wx_ax.post_scroll(center, upward_sign * 90)
                                if b_i < 2:
                                    time.sleep(0.015)
                            time.sleep(0.10)
                            main_win = _wx_ax.find_main_wechat_window(pid)
                            snapshot = _wx_ax.capture_window(main_win)
                            p_sig = _sidebar_signature(snapshot.image_1x, sb)
                            if signatures_match(p_sig, prev_p):
                                p_stat += 1
                                if p_stat >= 2:
                                    probe_sig = p_sig
                                    break
                            else:
                                p_stat = 0
                            prev_p = p_sig
                            probe_sig = p_sig
                        top_sig_0 = probe_sig
                        last_sig = probe_sig
                        rows0 = extract_sidebar_chat_rows(
                            snapshot, sb, detect_badges=True, today=eff_today
                        )
                        exhausted = _is_sidebar_bottom_visible(
                            snapshot.image_1x, sb, rows0
                        )
                        if exhausted and rows0:
                            rows0[-1].bottom_clipped = False
                        accumulated = list(rows0)
                        frame_seq = 0

            while scrolled_steps < eff_max_scrolls and sb.width >= 110.0:
                check_cancelled()
                comp = [
                    r
                    for r in accumulated
                    if not r.bottom_clipped and not r.is_non_chat_folder
                ]
                report_progress(
                    float(scrolled_steps),
                    float(eff_max_scrolls),
                    f"Scanning recent chats sidebar ({len(comp)} chats inspected, {scrolled_steps} scrolls)...",
                )
                if target_complete is not None and len(comp) >= target_complete:
                    break
                if (
                    target_unread is not None
                    and sum(1 for r in comp if r.unread) >= target_unread
                ):
                    break
                if target_iso is not None:
                    if _has_passed_sidebar_date_horizon(
                        accumulated, target_iso, today_iso
                    ):
                        date_horizon_passed = True
                        break
                    if target_date_matches is not None:
                        cur_matches = sum(
                            1
                            for r in comp
                            if (not unread_only or r.unread)
                            and r.time_status == "parsed"
                            and r.last_message_date == target_iso
                        )
                        if cur_matches >= target_date_matches:
                            break
                if max_scan_complete is not None and len(comp) >= max_scan_complete:
                    break
                if exhausted:
                    break

                step_px = (
                    max(60.0, sb.height * 0.45)
                    if sb.height < 260.0
                    else max(115.0, min(sb.height * 0.50, sb.height - 140.0))
                )
                step_lines = _wx_ax.compute_scroll_lines(
                    step_px, min_lines=3, max_lines=36
                )
                center = snapshot.rect_to_screen_center(sb)
                needs_rewind = True
                _wx_ax.post_scroll(center, -upward_sign * step_lines)
                scrolled_steps += 1
                time.sleep(0.16)

                main_win = _wx_ax.find_main_wechat_window(pid)
                prev_bounds = snapshot.bounds
                snapshot = _wx_ax.capture_window(main_win)
                if (snapshot.bounds.width, snapshot.bounds.height) != (
                    prev_bounds.width,
                    prev_bounds.height,
                ):
                    layout = _wx_ax.detect_main_window_layout(snapshot.image_1x)
                    sb = layout.sidebar_list
                    top_sig_0 = None
                    if sb.width < 110.0:
                        break

                cur_sig = _sidebar_signature(snapshot.image_1x, sb)
                if signatures_match(cur_sig, last_sig):
                    stationary_count += 1
                    if stationary_count >= 2:
                        if accumulated:
                            accumulated[-1].bottom_clipped = False
                        exhausted = True
                        break
                    continue

                stationary_count = 0
                last_sig = cur_sig
                cur_rows = extract_sidebar_chat_rows(
                    snapshot, sb, detect_badges=True, today=eff_today
                )
                frame_seq += 1
                for cr in cur_rows:
                    cr._frame_idx = frame_seq
                added, updated = _merge_sidebar_rows(accumulated, cur_rows)
                if frame_seq > 0:
                    accumulated[:] = _dedup_cross_frame_sidebar_rows(accumulated)
                if target_iso is not None and _has_passed_sidebar_date_horizon(
                    accumulated, target_iso, today_iso
                ):
                    date_horizon_passed = True
                    break
                if _is_sidebar_bottom_visible(snapshot.image_1x, sb, cur_rows):
                    if accumulated:
                        accumulated[-1].bottom_clipped = False
                    exhausted = True
                    break
                if added == 0 and updated == 0:
                    no_progress_count += 1
                    if no_progress_count >= 2:
                        if accumulated:
                            accumulated[-1].bottom_clipped = False
                        exhausted = True
                        break
                else:
                    no_progress_count = 0
        finally:
            with uninterruptible_cleanup():
                if needs_rewind:
                    try:
                        eff_sign = (
                            upward_sign
                            if upward_sign is not None
                            else (_wx_ax._CACHED_UPWARD_SCROLL_SIGN or 1)
                        )
                        already_at_top = (
                            scrolled_steps > 0
                            and top_sig_0 is not None
                            and last_sig is not None
                            and signatures_match(last_sig, top_sig_0)
                        )
                        if not already_at_top and sb.width >= 110.0:
                            max_rewind_rounds = max(12, scrolled_steps + 5)
                            prev_rew_sig: bytes | None = last_sig
                            rew_stationary = 0
                            for _ in range(max_rewind_rounds):
                                center = snapshot.rect_to_screen_center(sb)
                                for burst_idx in range(3):
                                    _wx_ax.post_scroll(center, eff_sign * 90)
                                    if burst_idx < 2:
                                        time.sleep(0.015)
                                time.sleep(0.10)
                                main_win = _wx_ax.find_main_wechat_window(pid)
                                rew_snap = _wx_ax.capture_window(main_win)
                                snapshot = rew_snap
                                rew_sig = _sidebar_signature(rew_snap.image_1x, sb)
                                if top_sig_0 is not None and signatures_match(
                                    rew_sig, top_sig_0
                                ):
                                    break
                                if prev_rew_sig is not None and signatures_match(
                                    rew_sig, prev_rew_sig
                                ):
                                    rew_stationary += 1
                                    if rew_stationary >= 2:
                                        break
                                else:
                                    rew_stationary = 0
                                prev_rew_sig = rew_sig
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "Failed to rewind sidebar scroll position cleanly: %s", exc
                        )
                    finally:
                        _wx_ax.invalidate_main_window_cache()
                sidebar_ctx.__exit__(None, None, None)

    if frame_seq > 0:
        accumulated[:] = _dedup_cross_frame_sidebar_rows(accumulated)
    chat_accumulated = [r for r in accumulated if not r.is_non_chat_folder]
    if default_single_frame or exhausted:
        usable = chat_accumulated
    else:
        usable = (
            [r for r in chat_accumulated if not r.bottom_clipped] or chat_accumulated
        )

    # Normalize unambiguous emoji-OCR noise on display titles after cross-frame stitching,
    # keeping raw titles untouched if >=2 distinct rows in `usable` would collide.
    cand_norm_titles = [
        canonicalize_chat_title(r.chat_name, edges=r.emoji_edges) or r.chat_name
        for r in usable
    ]
    norm_counts: dict[str, int] = {}
    for nt in cand_norm_titles:
        k = _stitch_title_fold(nt)
        if k:
            norm_counts[k] = norm_counts.get(k, 0) + 1
    for r, nt in zip(usable, cand_norm_titles):
        k = _stitch_title_fold(nt)
        if nt != r.chat_name and norm_counts.get(k, 0) == 1:
            r.chat_name = nt

    scanned_count = len(usable)
    filtered = [
        r
        for r in usable
        if (not unread_only or r.unread)
        and (
            target_iso is None
            or (r.time_status == "parsed" and r.last_message_date == target_iso)
        )
    ]
    returned = (
        filtered[offset : offset + limit]
        if limit is not None
        else filtered[offset:]
    )
    has_more = (len(filtered) > offset + len(returned)) or (
        not exhausted and not date_horizon_passed
    )
    next_offset = (
        (offset + len(returned)) if (has_more and len(returned) > 0) else None
    )

    result: dict[str, Any] = {
        "current_chat": current_chat,
        "sidebar_collapsed": False,
        "recent_chats": [r.to_dict(include_time_metadata=True) for r in returned],
        "returned_count": len(returned),
        "scanned_count": scanned_count,
        "offset": offset,
        "next_offset": next_offset,
        "has_more": has_more,
    }
    if target_iso is not None:
        empty_cnt = sum(1 for r in usable if r.time_status == "empty_in_ui")
        unparsed_cnt = sum(1 for r in usable if r.time_status == "unparsed")
        result["last_active_on"] = target_iso
        result["empty_time_count"] = empty_cnt
        result["unparsed_time_count"] = unparsed_cnt
        result["unknown_time_count"] = empty_cnt + unparsed_cnt
        if (
            not exhausted
            and not date_horizon_passed
            and len(filtered) <= offset + len(returned)
        ):
            result["scan_truncated"] = True
    return result
