from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import errno
import math
import os
from pathlib import Path
import re
import stat
import time
from typing import Any, Literal

from PIL import Image, ImageChops, ImageDraw
import Quartz

from .fetch_messages_by_chat_utils import (
    LocatedChatMessage,
    SenderLabel,
    _compute_upward_step_px,
    _compute_upward_step_units,
    _message_area_signature,
    _scroll_down_until_bottom,
    detect_message_bubbles,
    estimate_canvas_background,
    fuse_bubbles_and_ocr_located,
    scroll_to_bottom,
    unwrap_bubble_lines,
)
from .logging_config import logger
from .wechat_errors import find_wechat_operation_error
from .voice_transcription_utils import (
    compute_safe_voice_bar_point,
    format_voice_placeholder,
    is_top_clipped_orphan_located_message,
)
from .wechat_accessibility import (
    KEY_RETURN,
    KEY_V,
    KEY_Z,
    activate_wechat,
    clear_focused_text,
    click_screen_point,
    compute_scroll_lines,
    count_wechat_green_in_rect,
    get_or_capture_main_window,
    matches_menu_label,
    paste_text,
    poll_until,
    post_scroll,
    preserve_general_pasteboard,
    press_escape,
    press_return,
    right_click_screen_point,
    send_key_with_modifiers,
    write_file_urls_to_pasteboard,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    URL_CANDIDATE_RE,
    WindowSnapshot,
    capture_window,
    compute_region_signature,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_box_matching_phrases,
    find_main_wechat_window,
    list_wechat_overlay_windows,
    list_wechat_windows,
    ocr_region,
    signatures_match,
)

_NESTED_QUOTE_FOOTER_RE = re.compile(r"^[^:：\s][^:：]{0,24}[:：]\s*\S")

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
        "find in chat",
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
        "定位到聊天位置",
    }
)
_UNAVAILABLE_QUOTE_PHRASES = (
    "quoted content does not exist",
    "quoted content was recalled",
    "引用内容不存在",
    "引用内容已撤回",
    "引用内容已回收",
)


@dataclass
class QuoteReplyError(RuntimeError):
    """Structured error raised when locating or attaching a quote target fails."""

    error_code: str
    message: str

    def __str__(self) -> str:
        return self.message


def _composer_has_top_toolbar(
    image_1x: Image.Image,
    composer_area: Rect,
) -> bool:
    """
    Detect WeChat 4.1.x layouts where composer action icons sit along the top
    ~44pt strip instead of the bottom ~44pt strip (as in WeChat 4.2.x).
    """
    if composer_area.height < 96.0 or composer_area.width < 80.0:
        return False

    w, h = image_1x.size
    x0 = max(0, int(composer_area.x) + 8)
    x1 = min(w, int(composer_area.right) - 8)
    y0 = max(0, int(composer_area.y))
    y1 = min(h, int(composer_area.bottom))
    if x1 - x0 < 32 or y1 - y0 < 96:
        return False

    rgb = image_1x.convert("RGB") if image_1x.mode != "RGB" else image_1x
    px = rgb.load()

    # Estimate composer background luminance from the interior middle band.
    mid_y0 = y0 + 52
    mid_y1 = y1 - 44
    if mid_y1 <= mid_y0:
        return False
    samples: list[float] = []
    for yy in range(mid_y0, mid_y1, 4):
        for xx in range(x0, x1, 8):
            r, g, b = px[xx, yy]
            samples.append((r + g + b) / 3.0)
    if not samples:
        return False
    samples.sort()
    bg_lum = samples[len(samples) // 2]

    def _contrast_ratio(sy0: int, sy1: int) -> float:
        total = 0
        hits = 0
        for yy in range(sy0, sy1):
            for xx in range(x0, x1):
                total += 1
                r, g, b = px[xx, yy]
                if abs(((r + g + b) / 3.0) - bg_lum) >= 28.0:
                    hits += 1
        return hits / total if total else 0.0

    top_ratio = _contrast_ratio(y0 + 4, min(y1, y0 + 40))
    bottom_ratio = _contrast_ratio(max(y0, y1 - 40), y1 - 4)
    return top_ratio >= 0.015 and top_ratio > bottom_ratio * 2.5


def compute_composer_input_point(
    composer_area: Rect,
    image_1x: Image.Image | None = None,
) -> tuple[float, float]:
    """
    Compute a safe local click coordinate inside the composer text entry box.

    When `image_1x` is supplied, automatically detects whether the ~44pt action
    icon strip sits along the top edge (WeChat 4.1.x, where clicking `y + 20`
    hits the Send File icon) or the bottom edge (WeChat 4.2.x).
    """
    local_x = composer_area.x + min(120.0, max(24.0, composer_area.width * 0.25))
    if image_1x is not None and _composer_has_top_toolbar(image_1x, composer_area):
        top_safe_y = composer_area.y + 46.0
        bottom_safe_y = max(top_safe_y, composer_area.bottom - 18.0)
        usable_text_height = max(12.0, bottom_safe_y - top_safe_y)
        local_y = min(
            bottom_safe_y,
            top_safe_y + min(24.0, max(10.0, usable_text_height * 0.25)),
        )
        return (local_x, local_y)

    max_safe_y = max(composer_area.y + 6.0, composer_area.bottom - 46.0)
    usable_text_height = max(12.0, composer_area.height - 46.0)
    local_y = min(
        max_safe_y,
        composer_area.y + min(20.0, max(10.0, usable_text_height * 0.25)),
    )
    return (local_x, local_y)


_SEND_BUTTON_TEXT_RE = re.compile(
    r"^(?:send|发送)(?:\s*[（(][^）)]{1,8}[)）])?$", re.IGNORECASE
)


def _is_composer_toolbar_box(box: OCRTextBox, composer_area: Rect) -> bool:
    cleaned = box.text.strip()
    if _SEND_BUTTON_TEXT_RE.match(cleaned):
        return True
    return box.rect.center[1] > composer_area.bottom - 38.0


def _estimate_composer_background(
    rgb: Image.Image, clamped: Rect
) -> tuple[int, int, int]:
    """Estimate composer background RGB from top and right inner margins outside pills/icons."""
    w, h = rgb.size
    px = rgb.load()
    if px is None:
        return (30, 30, 31)

    cx0 = max(0, int(clamped.x))
    cy0 = max(0, int(clamped.y))
    cx1 = min(w, int(clamped.right))
    cy1 = min(h, int(clamped.bottom))

    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []

    rx0 = max(cx0 + 4, cx1 - 14)
    rx1 = max(rx0 + 1, cx1 - 4)
    ry0 = min(cy1 - 1, cy0 + 6)
    ry1 = max(ry0 + 1, min(cy1 - 4, cy1 - 46))
    ry_step = max(2, (ry1 - ry0) // 16)
    for sy in range(ry0, ry1, ry_step):
        for sx in range(rx0, min(w, rx1), max(1, (rx1 - rx0) // 4)):
            r, g, b = px[sx, sy]
            rs.append(r)
            gs.append(g)
            bs.append(b)

    tx0 = min(w - 1, cx0 + 8)
    tx1 = max(tx0 + 1, cx1 - 8)
    tx_step = max(4, (tx1 - tx0) // 20)
    for sy in (min(h - 1, cy0 + 5), min(h - 1, cy0 + 7)):
        if sy < cy1 - 4:
            for sx in range(tx0, min(w, tx1), tx_step):
                r, g, b = px[sx, sy]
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


def _diff_foreground_bbox(
    img_a: Image.Image,
    img_b: Image.Image,
    thresh: int,
    ex_boxes: list[tuple[int, int, int, int]] | None = None,
) -> tuple[int, int, int, int] | None:
    """
    Return `(bx0, by0, bx1, by1)` bounding box of pixels where any RGB channel differs
    by `>= thresh` outside `ex_boxes`, executed in Pillow C without Python pixel loops.
    """
    diff_im = ImageChops.difference(img_a, img_b)
    if ex_boxes:
        cw, ch = diff_im.size
        draw = ImageDraw.Draw(diff_im)
        for ex0, ey0, ex1, ey1 in ex_boxes:
            if ex1 > 0 and ey1 > 0 and ex0 < cw and ey0 < ch:
                draw.rectangle(
                    (
                        max(0, ex0),
                        max(0, ey0),
                        min(cw - 1, ex1 - 1),
                        min(ch - 1, ey1 - 1),
                    ),
                    fill=(0, 0, 0),
                )
    lut = ([0] * thresh + [255] * (256 - thresh)) * 3
    return diff_im.point(lut).getbbox()


def detect_composer_quote_chip(
    image_1x: Image.Image, composer_area: Rect
) -> Rect | None:
    """
    Detect an attached WeChat 4.x quote preview pill inside `composer_area` in `<1ms`
    without OCR across both Dark Mode and Light Mode.

    The quote preview is rendered as a left-aligned neutral-gray rounded pill
    (`width >= 36pt`, `height 14..68pt`) sitting beneath `QTextEdit` and above the
    bottom ~40..44pt toolbar strip, with uniform neutral-gray top/bottom inner padding.
    """
    w, h = image_1x.size
    if w <= 16 or h <= 16:
        return None
    clamped = composer_area.clamp(float(w), float(h))
    x_min = max(0, int(clamped.x) + 4)
    x_max = min(w, int(clamped.right) - 4)
    y_min = max(0, int(clamped.y) + 5)
    y_max = min(h - 4, int(clamped.bottom) - 40)
    cw = x_max - x_min
    ch = y_max - y_min
    min_band_h = 14 if ch < 24 else 16
    if cw < 40 or ch < min_band_h:
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    bg_r, bg_g, bg_b = _estimate_composer_background(rgb, clamped)
    bg_sum = bg_r + bg_g + bg_b
    is_light = bg_sum >= 420
    non_bg_thresh = 7 if is_light else 8
    surf_min = 18 if is_light else 21
    surf_max = 204 if is_light else 216

    crop = rgb.crop((x_min, y_min, x_max, y_max))
    fg_bbox = _diff_foreground_bbox(
        crop, Image.new("RGB", (cw, ch), (bg_r, bg_g, bg_b)), non_bg_thresh
    )
    if fg_bbox is None:
        return None
    scan_x_end = min(cw, fg_bbox[2] + 8)
    raw = crop.tobytes()
    stride = cw * 3

    # Per-row candidate: (ry, lx, rx, run_w, non_bg_hits, surf_hits)
    row_hits: list[tuple[int, int, int, int, int, int] | None] = [None] * ch
    for ry in range(fg_bbox[1], fg_bbox[3]):
        roff = ry * stride
        best_run: tuple[int, int, int, int, int, int] | None = None
        run_start = -1
        last_hit = -1
        non_bg_hits = 0
        surf_hits = 0

        for rx_i in range(scan_x_end):
            off = roff + rx_i * 3
            r = raw[off]
            g = raw[off + 1]
            b = raw[off + 2]
            is_nb = (
                abs(r - bg_r) >= non_bg_thresh
                or abs(g - bg_g) >= non_bg_thresh
                or abs(b - bg_b) >= non_bg_thresh
            )
            if is_nb:
                if run_start < 0:
                    run_start = rx_i
                    non_bg_hits = 0
                    surf_hits = 0
                last_hit = rx_i
                non_bg_hits += 1
                px_sum = r + g + b
                delta = (bg_sum - px_sum) if is_light else (px_sum - bg_sum)
                if surf_min <= delta <= surf_max and (
                    max(r, g, b) - min(r, g, b)
                ) <= 22:
                    surf_hits += 1
            elif run_start >= 0 and (rx_i - last_hit) > 6:
                rw = last_hit - run_start + 1
                if (
                    run_start <= 56
                    and rw >= 36
                    and (non_bg_hits / rw) >= 0.85
                    and surf_hits >= 6
                ):
                    if best_run is None or rw > best_run[3]:
                        best_run = (
                            ry,
                            run_start,
                            last_hit,
                            rw,
                            non_bg_hits,
                            surf_hits,
                        )
                run_start = -1

        if run_start >= 0:
            rw = last_hit - run_start + 1
            if (
                run_start <= 56
                and rw >= 36
                and (non_bg_hits / rw) >= 0.85
                and surf_hits >= 6
            ):
                if best_run is None or rw > best_run[3]:
                    best_run = (ry, run_start, last_hit, rw, non_bg_hits, surf_hits)
        row_hits[ry] = best_run

    matched_pill: Rect | None = None
    ry = 0
    while ry < ch:
        if row_hits[ry] is None:
            ry += 1
            continue
        band: list[tuple[int, int, int, int, int, int]] = []
        while ry < ch and row_hits[ry] is not None:
            band.append(row_hits[ry])  # type: ignore[arg-type]
            ry += 1

        band_h = len(band)
        if not (min_band_h <= band_h <= 68):
            continue
        mid = band[2:-2] if band_h > 6 else band
        min_mid_lx = min(item[1] for item in mid)
        max_mid_lx = max(item[1] for item in mid)
        min_mid_rx = min(item[2] for item in mid)
        max_mid_rx = max(item[2] for item in mid)
        if (max_mid_lx - min_mid_lx) > 8 or (max_mid_rx - min_mid_rx) > 14:
            continue

        tot_w = sum(item[3] for item in band)
        tot_surf = sum(item[5] for item in band)
        padding_rows = sum(1 for item in band if (item[5] / item[3]) >= 0.70)
        if tot_w > 0 and (tot_surf / tot_w) >= 0.28 and padding_rows >= 2:
            pill_lx = min(item[1] for item in band)
            pill_rx = max(item[2] for item in band)
            matched_pill = Rect(
                float(x_min + pill_lx),
                float(y_min + band[0][0]),
                float(pill_rx - pill_lx + 1),
                float(band[-1][0] - band[0][0] + 1),
            )
    return matched_pill


def _is_single_vertical_caret_cluster(
    cols: list[tuple[int, int, int, int, list[int], int, int]],
    *,
    crop_height: int | None = None,
) -> bool:
    """
    Return True when contiguous active columns `cols`
    (`(cx, y0, y1, peak, diffs, side, peak_y)`) form a single unbroken vertical
    text caret `|` (`1..3pt` logical width, including `1.5x/2x/3x` Retina
    `BILINEAR` fringes and macOS blink-fade intermediate states) rather than
    narrow glyphs such as `'1'`, `'!'`, `'.'`, `'i'`, `'l'`, or `'I'`.
    """
    if not cols or len(cols) > 6:
        return False
    if cols[-1][0] - cols[0][0] + 1 != len(cols):
        return False

    max_peak = max(c[3] for c in cols)
    core_thresh = max(18, int(max_peak * 0.45))
    core = [c for c in cols if c[3] >= core_thresh]
    if not (1 <= len(core) <= 4) or (core[-1][0] - core[0][0] + 1 != len(core)):
        return False

    core_hys: list[tuple[int, int]] = []
    has_strong_shaft = False
    for _, _, _, peak, diffs, _, _ in core:
        half_t = max(9, int(peak * 0.5))
        hy = [y for y, d in enumerate(diffs) if d >= half_t]
        if not hy:
            return False
        span = hy[-1] - hy[0] + 1
        min_core_span = (
            min(13, max(5, crop_height - 7))
            if (
                crop_height is not None
                and crop_height < 22
                and hy[-1] >= crop_height - 1
            )
            else 13
        )
        if not (min_core_span <= span <= 28):
            return False
        iy0, iy1 = hy[0] + 1, hy[-1] - 1
        if iy1 >= iy0:
            min_in = min(diffs[iy0 : iy1 + 1])
            if min_in < int(peak * 0.45):
                return False
            if min_in >= int(peak * 0.72):
                has_strong_shaft = True
        else:
            has_strong_shaft = True
        core_hys.append((hy[0], hy[-1]))

    if not has_strong_shaft:
        return False

    cy0_min = min(a for a, _ in core_hys)
    cy0_max = max(a for a, _ in core_hys)
    cy1_min = min(b for _, b in core_hys)
    cy1_max = max(b for _, b in core_hys)
    if (cy0_max - cy0_min) > 1 or (cy1_max - cy1_min) > 1:
        return False

    core_xs = {c[0] for c in core}
    for cx, _, _, peak, diffs, _, _ in cols:
        if cx in core_xs:
            continue
        if cx < core[0][0] - 1 or cx > core[-1][0] + 1:
            return False
        half_t = max(9, int(peak * 0.5))
        hy = [y for y, d in enumerate(diffs) if d >= half_t]
        if not hy:
            return False
        f_span = hy[-1] - hy[0] + 1
        min_fringe_span = (
            min(12, max(4, crop_height - 8))
            if (
                crop_height is not None
                and crop_height < 22
                and hy[-1] >= crop_height - 1
            )
            else 12
        )
        if not (min_fringe_span <= f_span <= 29):
            return False
        if abs(hy[0] - cy0_min) > 2 or abs(hy[-1] - cy1_max) > 2:
            return False
        iy0, iy1 = hy[0] + 1, hy[-1] - 1
        if iy1 >= iy0 and min(diffs[iy0 : iy1 + 1]) < int(peak * 0.45):
            return False
    return True


def _composer_editor_crop_bounds(
    w: int, h: int, clamped: Rect
) -> tuple[int, int, int, int]:
    x0 = max(0, int(clamped.x) + 4)
    x1 = min(w, int(clamped.right) - 16)
    if clamped.height < 58.0:
        y0 = max(0, int(clamped.y) + 2)
        y1 = min(h - 4, int(clamped.bottom) - 38)
    elif clamped.height < 76.0:
        y0 = max(0, int(clamped.y) + 3)
        y1 = min(h - 4, int(clamped.bottom) - 42)
    else:
        y0 = max(0, int(clamped.y) + 6)
        y1 = min(h - 4, int(clamped.bottom) - 48)
    return (x0, y0, x1, y1)


def _local_exclusion_boxes(
    exclude_rects: tuple[Rect, ...], x0: int, y0: int
) -> list[tuple[int, int, int, int]]:
    return [
        (
            int(r.x) - x0,
            int(r.y) - y0,
            int(math.ceil(r.right)) - x0,
            int(math.ceil(r.bottom)) - y0,
        )
        for r in exclude_rects
    ]


def _is_caret_with_transient_ime_capsule(
    image_1x: Image.Image,
    composer_area: Rect,
    cols: list[tuple[int, int, int, int, list[int], int, int]],
    ch: int,
) -> bool:
    """
    Return True when active foreground columns `cols` in the top-left home-caret
    corner (`cx <= 64`) consist solely of an optional `1..3pt` vertical caret on
    line 1 plus macOS's transient inline input-source/Caps-Lock capsule (`[中]` /
    `[ABC]`, `14..48pt` wide, sitting at `cy >= 14` directly beneath the caret).
    """
    if not cols or cols[-1][0] > 64:
        return False

    # Locate the lower capsule rows: contiguous rows at cy >= 14 spanning >= 14px wide.
    max_cy = max(c[2] for c in cols)
    if max_cy < 24 or max_cy > min(ch - 1, 54):
        return False

    col_map = {c[0]: c[4] for c in cols}
    cap_rows: list[tuple[int, int, int, int]] = []
    for ry in range(14, max_cy + 1):
        active_xs = [c[0] for c in cols if c[4][ry] >= 18]
        if not active_xs:
            continue
        rw = active_xs[-1] - active_xs[0] + 1
        if rw >= 8 and (len(active_xs) / rw) >= 0.65:
            cap_rows.append((ry, active_xs[0], active_xs[-1], len(active_xs)))

    if not cap_rows:
        return False
    # Capsule rows must form a single contiguous vertical block
    if cap_rows[-1][0] - cap_rows[0][0] + 1 != len(cap_rows):
        return False

    cap_y0 = cap_rows[0][0]
    cap_y1 = cap_rows[-1][0]
    cap_h = cap_y1 - cap_y0 + 1
    min_cap_h = 8 if cap_y1 >= ch - 1 else 12
    if cap_y0 < 15 or not (min_cap_h <= cap_h <= 25):
        return False

    cap_x0 = min(r[1] for r in cap_rows)
    cap_x1 = max(r[2] for r in cap_rows)
    cap_w = cap_x1 - cap_x0 + 1
    if not (14 <= cap_w <= 48):
        return False

    # Every column across [cap_x0..cap_x1] must participate, with solid pill fill.
    if any(x not in col_map for x in range(cap_x0, cap_x1 + 1)):
        return False
    area = cap_w * cap_h
    filled = sum(
        1
        for ry in range(cap_y0, cap_y1 + 1)
        for x in range(cap_x0, cap_x1 + 1)
        if col_map[x][ry] >= 18
    )
    hi_filled = sum(
        1
        for ry in range(cap_y0, cap_y1 + 1)
        for x in range(cap_x0, cap_x1 + 1)
        if col_map[x][ry] >= 60
    )
    solid_rows = sum(
        1
        for ry in range(cap_y0, cap_y1 + 1)
        if sum(1 for x in range(cap_x0, cap_x1 + 1) if col_map[x][ry] >= 18)
        >= math.ceil(cap_w * 0.75)
    )
    if (filled / area) < 0.72 or (hi_filled / area) < 0.50 or solid_rows < 2:
        return False

    # Nothing may appear below the capsule (allowing 1px rounded bottom arc inside
    # [cap_x0..cap_x1]), and rows above cap_y0 must be empty or a single vertical caret.
    upper_end = max(0, cap_y0 - 1)
    upper_cols: list[tuple[int, int, int, int, list[int], int, int]] = []
    for cx_i, _, col_y1, _, diffs, side, _ in cols:
        in_cap_x = cap_x0 <= cx_i <= cap_x1
        if col_y1 > (cap_y1 + 1 if in_cap_x else cap_y0 - 1):
            return False
        u_diffs = diffs[: upper_end if in_cap_x else cap_y0]
        uy0 = -1
        uy1 = -1
        u_peak = 0
        u_py = 0
        for uy, d in enumerate(u_diffs):
            if d >= 18:
                if uy0 < 0:
                    uy0 = uy
                uy1 = uy
                if d > u_peak:
                    u_peak = d
                    u_py = uy
        if uy0 >= 0:
            upper_cols.append((cx_i, uy0, uy1, u_peak, u_diffs, side, u_py))

    if upper_cols and not _is_single_vertical_caret_cluster(upper_cols):
        return False

    # Never mistake a narrow >=36pt neutral-gray WeChat quote pill for an IME capsule.
    if cap_w >= 36 and detect_composer_quote_chip(image_1x, composer_area) is not None:
        return False
    return True


def _is_empty_hover_placeholder(
    rgb: Image.Image,
    clamped: Rect,
    crop: Image.Image,
    bg_rgb: tuple[int, int, int],
    fg_bbox: tuple[int, int, int, int],
    ex_boxes: list[tuple[int, int, int, int]],
    has_exclusion: bool,
) -> bool:
    """
    Return True when `fg_bbox` on line 1 (`by1 <= 28`) consists solely of WeChat 4.2+'s
    dim empty-composer hover placeholder (`'Hold mouse to input by voice'` / `'按住鼠标说话'`,
    RGB `~(74,74,75)` on `(30,30,31)` Dark or `~(178,178,178)` on `(250,250,250)` Light)
    plus an optional blinking green/white/dark home caret at `x <= 24`.
    """
    if (
        fg_bbox[0] > 28
        or (fg_bbox[2] - fg_bbox[0]) < 36
        or fg_bbox[1] > 16
        or fg_bbox[3] > 28
        or (fg_bbox[3] - fg_bbox[1]) > 20
    ):
        return False
    bg_r, bg_g, bg_b = bg_rgb
    is_light = (bg_r + bg_g + bg_b) >= 420
    hi_thresh = 82 if is_light else 60
    cw, ch = crop.size
    bg_im = Image.new("RGB", (cw, ch), bg_rgb)
    hi_bbox = _diff_foreground_bbox(crop, bg_im, hi_thresh, ex_boxes)
    raw = crop.tobytes()
    stride = cw * 3
    body_ex = list(ex_boxes)
    if hi_bbox is not None:
        hbx0, _, hbx1, hby1 = hi_bbox
        if (
            hbx0 > 24
            or (hbx1 - hbx0) > 6
            or hby1 > 28
            or fg_bbox[0] < hbx0 - 2
            or (fg_bbox[2] - hbx1) < 24
        ):
            return False
        caret_cols: list[tuple[int, int, int, int, list[int], int, int]] = []
        for cx_i in range(hbx0, hbx1):
            col_off = cx_i * 3
            active_ex = [
                (ey0, ey1) for ex0, ey0, ex1, ey1 in ex_boxes if ex0 <= cx_i < ex1
            ]
            diffs = [0] * ch
            cy_min = -1
            cy_max = -1
            peak = 0
            peak_y = 0
            for cy_i in range(fg_bbox[3]):
                if active_ex and any(ey0 <= cy_i < ey1 for ey0, ey1 in active_ex):
                    continue
                off = cy_i * stride + col_off
                d = max(
                    abs(raw[off] - bg_r),
                    abs(raw[off + 1] - bg_g),
                    abs(raw[off + 2] - bg_b),
                )
                diffs[cy_i] = d
                if d >= 18:
                    if cy_min < 0:
                        cy_min = cy_i
                    cy_max = cy_i
                    if d > peak:
                        peak = d
                        peak_y = cy_i
            if cy_min >= 0:
                caret_cols.append((cx_i, cy_min, cy_max, peak, diffs, 1, peak_y))
        if caret_cols and not _is_single_vertical_caret_cluster(
            caret_cols, crop_height=ch
        ):
            return False
        body_ex.append((max(0, hbx0 - 1), 0, min(cw, hbx1 + 1), ch))
        body_bbox = _diff_foreground_bbox(crop, bg_im, 18, body_ex)
        if body_bbox is None or (body_bbox[2] - body_bbox[0]) < 24:
            return False
    else:
        body_bbox = fg_bbox

    bx0, by0, bx1, by1 = body_bbox
    min_bh = max(4, ch - 3) if (ch < 11 and by1 >= ch - 1) else 7
    if (by1 - by0) < min_bh:
        return False
    for cy_i in range(by0 + 1, by1 - 1):
        roff = cy_i * stride
        if not any(
            not any(
                ex0 <= cx_i < ex1 and ey0 <= cy_i < ey1
                for ex0, ey0, ex1, ey1 in body_ex
            )
            and max(
                abs(raw[roff + cx_i * 3] - bg_r),
                abs(raw[roff + cx_i * 3 + 1] - bg_g),
                abs(raw[roff + cx_i * 3 + 2] - bg_b),
            )
            >= 18
            for cx_i in range(bx0, bx1)
        ):
            return False

    if not has_exclusion and detect_composer_quote_chip(rgb, clamped) is not None:
        return False
    return True


def composer_has_unsent_content(
    image_1x: Image.Image,
    composer_area: Rect,
    *,
    exclude_rect: Rect | None = None,
) -> bool:
    """
    Return True when the composer text/quote zone above the bottom 48pt toolbar
    contains unsent foreground text (including narrow single-char replies like
    `'1'`, `'!'`, `'.'`) or an attached quote pill, while ignoring a focused
    `1..3pt` blinking vertical cursor `|` (and macOS's transient inline input-source
    capsule or WeChat's dim empty-composer voice-input hover placeholder).
    """
    w, h = image_1x.size
    if w <= 16 or h <= 16:
        return False
    clamped = composer_area.clamp(float(w), float(h))
    x0, y0, x1, y1 = _composer_editor_crop_bounds(w, h, clamped)
    cw = x1 - x0
    ch = y1 - y0
    if cw < 12 or ch < 8:
        return False

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    bg_r, bg_g, bg_b = _estimate_composer_background(rgb, clamped)
    crop = rgb.crop((x0, y0, x1, y1))
    ex_boxes = (
        _local_exclusion_boxes((exclude_rect,), x0, y0)
        if exclude_rect is not None
        else []
    )
    fg_bbox = _diff_foreground_bbox(
        crop, Image.new("RGB", (cw, ch), (bg_r, bg_g, bg_b)), 18, ex_boxes
    )
    if fg_bbox is None:
        return False
    bx0, _, bx1, by1 = fg_bbox
    if (bx1 - bx0) > 48:
        if _is_empty_hover_placeholder(
            rgb,
            clamped,
            crop,
            (bg_r, bg_g, bg_b),
            fg_bbox,
            ex_boxes,
            exclude_rect is not None,
        ):
            return False
        return True

    raw = crop.tobytes()
    stride = cw * 3

    cols: list[tuple[int, int, int, int, list[int], int, int]] = []
    for cx_i in range(bx0, bx1):
        col_off = cx_i * 3
        active_ex = [
            (ey0, ey1) for ex0, ey0, ex1, ey1 in ex_boxes if ex0 <= cx_i < ex1
        ]
        diffs = [0] * ch
        cy_min = -1
        cy_max = -1
        peak = 0
        peak_y = 0
        for cy_i in range(by1):
            if active_ex and any(ey0 <= cy_i < ey1 for ey0, ey1 in active_ex):
                continue
            off = cy_i * stride + col_off
            d = max(
                abs(raw[off] - bg_r),
                abs(raw[off + 1] - bg_g),
                abs(raw[off + 2] - bg_b),
            )
            diffs[cy_i] = d
            if d >= 18:
                if cy_min < 0:
                    cy_min = cy_i
                cy_max = cy_i
                if d > peak:
                    peak = d
                    peak_y = cy_i
        if cy_min >= 0:
            cols.append((cx_i, cy_min, cy_max, peak, diffs, 1, peak_y))
            if len(cols) > 48 or (cols[-1][0] - cols[0][0] + 1) > 48:
                return True

    if not cols:
        return False
    if _is_single_vertical_caret_cluster(cols, crop_height=ch):
        return False
    if exclude_rect is None and _is_caret_with_transient_ime_capsule(
        rgb, clamped, cols, ch
    ):
        return False
    if _is_empty_hover_placeholder(
        rgb,
        clamped,
        crop,
        (bg_r, bg_g, bg_b),
        fg_bbox,
        ex_boxes,
        exclude_rect is not None,
    ):
        return False
    return True


def _composer_changed_beyond_caret(
    before_1x: Image.Image,
    after_1x: Image.Image,
    composer_area: Rect,
    *,
    exclude_rects: tuple[Rect, ...] = (),
) -> bool:
    """
    Compare `before_1x` and `after_1x` at native 1x logical resolution inside the
    composer editor zone (excluding `exclude_rects`) and return True iff pixels
    changed by anything other than a blinking/repositioned vertical caret `|`.
    """
    if before_1x.size != after_1x.size:
        return True
    w, h = after_1x.size
    if w <= 16 or h <= 16:
        return False
    clamped = composer_area.clamp(float(w), float(h))
    x0, y0, x1, y1 = _composer_editor_crop_bounds(w, h, clamped)
    cw = x1 - x0
    ch = y1 - y0
    if cw < 12 or ch < 8:
        return False

    rgb_a = before_1x if before_1x.mode == "RGB" else before_1x.convert("RGB")
    rgb_b = after_1x if after_1x.mode == "RGB" else after_1x.convert("RGB")
    crop_a = rgb_a.crop((x0, y0, x1, y1))
    crop_b = rgb_b.crop((x0, y0, x1, y1))
    ex_boxes = _local_exclusion_boxes(exclude_rects, x0, y0)
    fg_bbox = _diff_foreground_bbox(crop_a, crop_b, 18, ex_boxes)
    if fg_bbox is None:
        return False
    bx0, _, bx1, by1 = fg_bbox

    bg_r, bg_g, bg_b = _estimate_composer_background(rgb_b, clamped)
    raw_a = crop_a.tobytes()
    raw_b = crop_b.tobytes()
    stride = cw * 3

    cols: list[tuple[int, int, int, int, list[int], int, int]] = []
    for cx_i in range(bx0, bx1):
        col_off = cx_i * 3
        active_ex = [
            (ey0, ey1) for ex0, ey0, ex1, ey1 in ex_boxes if ex0 <= cx_i < ex1
        ]
        diffs = [0] * ch
        cy_min = -1
        cy_max = -1
        peak = 0
        peak_y = 0
        for cy_i in range(by1):
            if active_ex and any(ey0 <= cy_i < ey1 for ey0, ey1 in active_ex):
                continue
            off = cy_i * stride + col_off
            d = max(
                abs(raw_b[off] - raw_a[off]),
                abs(raw_b[off + 1] - raw_a[off + 1]),
                abs(raw_b[off + 2] - raw_a[off + 2]),
            )
            diffs[cy_i] = d
            if d >= 18:
                if cy_min < 0:
                    cy_min = cy_i
                cy_max = cy_i
                if d > peak:
                    peak = d
                    peak_y = cy_i
        if cy_min >= 0:
            poff = peak_y * stride + col_off
            da_bg = max(
                abs(raw_a[poff] - bg_r),
                abs(raw_a[poff + 1] - bg_g),
                abs(raw_a[poff + 2] - bg_b),
            )
            db_bg = max(
                abs(raw_b[poff] - bg_r),
                abs(raw_b[poff + 1] - bg_g),
                abs(raw_b[poff + 2] - bg_b),
            )
            side = 1 if db_bg > da_bg + 12 else (-1 if da_bg > db_bg + 12 else 0)
            cols.append((cx_i, cy_min, cy_max, peak, diffs, side, peak_y))
            if len(cols) > 12:
                return True

    if not cols:
        return False

    def _is_unoccluded_caret(
        cl: list[tuple[int, int, int, int, list[int], int, int]],
    ) -> bool:
        if not _is_single_vertical_caret_cluster(cl, crop_height=ch):
            return False
        max_p = max(c[3] for c in cl)
        core_t = max(18, int(max_p * 0.45))
        core_xs = {c[0] for c in cl if c[3] >= core_t}
        for cx_i, _, _, _, _, side, peak_y in cl:
            if side == 0 or cx_i not in core_xs:
                continue
            col_off = cx_i * 3
            active_ex = [
                (ey0, ey1) for ex0, ey0, ex1, ey1 in ex_boxes if ex0 <= cx_i < ex1
            ]
            poff = peak_y * stride + col_off
            src_raw = raw_a if side == -1 else raw_b
            opp_raw = raw_b if side == -1 else raw_a
            opp_peak_bg = max(
                abs(opp_raw[poff] - bg_r),
                abs(opp_raw[poff + 1] - bg_g),
                abs(opp_raw[poff + 2] - bg_b),
            )
            top = bot = peak_y
            while top > 0:
                if active_ex and any(ey0 <= top - 1 < ey1 for ey0, ey1 in active_ex):
                    break
                off = (top - 1) * stride + col_off
                if (
                    max(
                        abs(src_raw[off] - bg_r),
                        abs(src_raw[off + 1] - bg_g),
                        abs(src_raw[off + 2] - bg_b),
                    )
                    < 18
                ):
                    break
                top -= 1
            while bot + 1 < ch:
                if active_ex and any(ey0 <= bot + 1 < ey1 for ey0, ey1 in active_ex):
                    break
                off = (bot + 1) * stride + col_off
                if (
                    max(
                        abs(src_raw[off] - bg_r),
                        abs(src_raw[off + 1] - bg_g),
                        abs(src_raw[off + 2] - bg_b),
                    )
                    < 18
                ):
                    break
                bot += 1
            for y_i in range(top, bot + 1):
                off = y_i * stride + col_off
                if (
                    max(
                        abs(opp_raw[off] - bg_r),
                        abs(opp_raw[off + 1] - bg_g),
                        abs(opp_raw[off + 2] - bg_b),
                    )
                    > opp_peak_bg + 22
                ):
                    return False
        return True

    clusters: list[list[tuple[int, int, int, int, list[int], int, int]]] = [[cols[0]]]
    for col in cols[1:]:
        if col[0] - clusters[-1][-1][0] == 1:
            clusters[-1].append(col)
        else:
            clusters.append([col])

    if len(clusters) == 1:
        return not _is_unoccluded_caret(clusters[0])
    if len(clusters) == 2 and all(_is_unoccluded_caret(cl) for cl in clusters):
        def _core_sides(
            cl: list[tuple[int, int, int, int, list[int], int, int]],
        ) -> set[int]:
            mp = max(c[3] for c in cl)
            ct = max(18, int(mp * 0.45))
            return {c[5] for c in cl if c[3] >= ct}

        sides_0 = _core_sides(clusters[0])
        sides_1 = _core_sides(clusters[1])
        if (sides_0 == {-1} and sides_1 == {1}) or (
            sides_0 == {1} and sides_1 == {-1}
        ):
            return False
    return True


def compute_quote_chip_close_point(
    chip_rect: Rect, *, secondary_inset: bool = False
) -> tuple[float, float]:
    """Return window-local `(x, y)` of the trailing `×` close icon inside `chip_rect`."""
    inset = (
        min(18.0, max(12.0, chip_rect.height * 0.65))
        if secondary_inset
        else min(13.0, max(8.0, chip_rect.height * 0.45))
    )
    close_x = max(chip_rect.x + 6.0, chip_rect.right - inset)
    return (close_x, chip_rect.center[1])


def compute_composer_input_point_avoiding_quote(
    composer_area: Rect,
    composer_boxes: list[OCRTextBox],
    quote_rect: Rect | None = None,
) -> tuple[float, float]:
    """
    Compute a composer text-entry click coordinate that avoids any attached
    quote preview chip (and its trailing `×` close button) as well as the
    bottom `44..48pt` action/Send toolbar strip.

    In WeChat 4.x's top-aligned composer `QVBoxLayout`, `QTextEdit` always sits
    above `QuoteChip`, so whenever `pill_top - composer_area.y >= 14pt` we click
    strictly above the pill inside `QTextEdit` line 1.
    """
    base_x, base_y = compute_composer_input_point(composer_area)
    if quote_rect is not None:
        pill_top = quote_rect.y
        pill_bot = quote_rect.bottom
    else:
        quote_boxes = sorted(
            (
                b
                for b in composer_boxes
                if composer_area.y + 4.0
                <= b.rect.center[1]
                <= composer_area.bottom - 38.0
                and not _is_composer_toolbar_box(b, composer_area)
            ),
            key=lambda b: b.rect.center[1],
        )
        if not quote_boxes:
            return (base_x, base_y)
        clusters: list[list[OCRTextBox]] = [[quote_boxes[0]]]
        for box in quote_boxes[1:]:
            prev_bot = max(item.rect.bottom for item in clusters[-1])
            if box.rect.y - prev_bot <= 10.0:
                clusters[-1].append(box)
            else:
                clusters.append([box])
        lowest = clusters[-1]
        pill_top = min(b.rect.y for b in lowest) - 4.0
        pill_bot = max(b.rect.bottom for b in lowest) + 4.0

    max_safe_y = min(
        composer_area.bottom - 44.0,
        max(composer_area.y + 6.0, composer_area.bottom - 48.0),
    )
    if pill_top - composer_area.y >= 14.0:
        safe_y = max(composer_area.y + 8.0, min(base_y, pill_top - 4.0))
    elif max_safe_y - pill_bot >= 4.0:
        safe_y = min(max_safe_y, max(base_y, pill_bot + 4.0))
    else:
        safe_y = max(
            composer_area.y + 4.0,
            min(max_safe_y, (composer_area.y + pill_top) * 0.5),
        )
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

    local_x, local_y = compute_composer_input_point(
        layout.composer_area, image_1x=snapshot.image_1x
    )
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


_QUOTE_FULLWIDTH_TRANS = str.maketrans(
    {
        "［": "[",
        "］": "]",
        "（": "(",
        "）": ")",
        "｛": "{",
        "｝": "}",
        "：": ":",
        "，": ",",
        "！": "!",
        "？": "?",
    }
)
_BRACKET_ADJ_SPACE_RE = re.compile(
    r"([\[\(\{\]\)\}])\s+(?=[\u3400-\u9fff])|(?<=[\u3400-\u9fff])\s+([\[\(\{\]\)\}])"
)


def normalize_quote_query(text: str) -> str:
    folded = " ".join(text.translate(_QUOTE_FULLWIDTH_TRANS).split())
    return _BRACKET_ADJ_SPACE_RE.sub(lambda m: m.group(1) or m.group(2), folded)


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

    if msg.is_voice:
        placeholder_cf = normalize_quote_query(
            format_voice_placeholder(msg.voice_duration_sec)
        ).casefold()
        if nq == placeholder_cf:
            return 3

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
    pad = min(
        22.0,
        max(0.0, (message_area.height - 2.0 * margin - bubble_rect.height) * 0.5),
    )
    if bubble_rect.y < message_area.y + margin and not at_top:
        return min(
            message_area.height * 0.35,
            (message_area.y + margin + pad) - bubble_rect.y,
        )
    if bubble_rect.bottom > message_area.bottom - margin and not at_bottom:
        return -min(
            message_area.height * 0.35,
            bubble_rect.bottom - (message_area.bottom - margin - pad),
        )
    return 0.0


def compute_safe_bubble_right_click_point(
    msg: LocatedChatMessage, message_area: Rect
) -> tuple[float, float]:
    """
    Select a safe window-local `(x, y)` inside `msg.bubble_rect` for right-clicking:
    anchoring composite voice messages strictly on `msg.voice_bar_rect` (where `'Quote'` /
    `'引用'` lives), avoiding URL text spans, and avoiding bottom nested-quote blocks.
    """
    if msg.voice_bar_rect is not None:
        return compute_safe_voice_bar_point(
            msg.voice_bar_rect, msg.sender, message_area
        )

    vx0 = max(message_area.x + 6.0, msg.bubble_rect.x)
    vy0 = max(message_area.y + 6.0, msg.bubble_rect.y)
    vx1 = min(message_area.right - 6.0, msg.bubble_rect.right)
    vy1 = min(message_area.bottom - 6.0, msg.bubble_rect.bottom)
    if vx1 <= vx0 or vy1 <= vy0:
        return msg.bubble_rect.center

    safe_y1 = vy1 - min(20.0, (vy1 - vy0) * 0.25) if (vy1 - vy0) > 56.0 else vy1
    vis = Rect(vx0, vy0, vx1 - vx0, max(8.0, safe_y1 - vy0))

    url_line_ids = unwrap_bubble_lines(msg.line_boxes, msg.bubble_rect, message_area)[1]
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
        matches_menu_label(b.text, _SIBLING_MENU_LABELS) for b in boxes
    )
    q_hit = next(
        (b for b in boxes if matches_menu_label(b.text, _QUOTE_MENU_LABELS)),
        None,
    )
    menu_detected = (from_overlay_window and (has_sibling or q_hit is not None)) or has_sibling
    if not menu_detected:
        return (None, False)
    return (q_hit, True)


def find_unavailable_quote_notice(boxes: list[OCRTextBox]) -> str | None:
    return find_box_matching_phrases(boxes, _UNAVAILABLE_QUOTE_PHRASES)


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
    confirmed_overlay_no_quote = False
    last_negative_crop_sig: bytes | None = None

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

        saw_overlay_menu = False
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
                saw_overlay_menu = True
            if q_box is not None:
                return (ov_snap.rect_to_screen_center(q_box.rect), True)

        if saw_overlay_menu:
            if confirmed_overlay_no_quote or time.monotonic() >= deadline:
                return (None, True)
            confirmed_overlay_no_quote = True
            time.sleep(0.08)
            continue

        main_win = find_main_wechat_window(pid)
        main_snap = capture_window(main_win)
        local_x = click_sx - main_snap.bounds.x
        local_y = click_sy - main_snap.bounds.y
        crop_region = Rect(
            local_x - 160.0, local_y - 220.0, 320.0, 440.0
        ).clamp(main_snap.bounds.width, main_snap.bounds.height)
        if crop_region.width >= 60.0 and crop_region.height >= 40.0:
            crop_sig = compute_region_signature(main_snap.image_1x, crop_region)
            if not signatures_match(crop_sig, last_negative_crop_sig):
                crop_boxes = ocr_region(main_snap, crop_region)
                q_box, detected = find_quote_menu_item(
                    crop_boxes, from_overlay_window=False
                )
                if detected:
                    saw_menu = True
                if q_box is not None:
                    return (main_snap.rect_to_screen_center(q_box.rect), True)
                last_negative_crop_sig = crop_sig

        if time.monotonic() >= deadline:
            break
        time.sleep(0.10)

    return (None, saw_menu)


def _composer_signature(image_1x: Image.Image, composer_area: Rect) -> bytes:
    return compute_region_signature(
        image_1x,
        composer_area,
        grid_size=(64, 24),
        insets=(6, 4, 6, 6),
    )


def _dismiss_quote_chip_on_snapshot(
    pid: int,
    snapshot: WindowSnapshot,
    composer_area: Rect,
    chip_rect: Rect,
) -> WindowSnapshot | None:
    """
    Click the trailing `×` close button of `chip_rect` and poll until the quote
    pill disappears from `composer_area`, returning the clean `WindowSnapshot`
    (or `None` if the pill remained present).
    """
    cur_snap = snapshot
    cur_comp = composer_area
    cur_chip: Rect | None = chip_rect

    for secondary in (False, True):
        if cur_chip is None:
            return cur_snap
        close_lx, close_ly = compute_quote_chip_close_point(
            cur_chip, secondary_inset=secondary
        )
        close_sx, close_sy = cur_snap.to_screen_point(close_lx, close_ly)
        click_screen_point(close_sx, close_sy)

        latest: dict[str, object] = {}

        def _probe_gone() -> WindowSnapshot | None:
            snap = capture_window(find_main_wechat_window(pid))
            comp = cur_comp
            if snap.image_1x.size == cur_snap.image_1x.size:
                chip = detect_composer_quote_chip(snap.image_1x, comp)
                if chip is not None:
                    layout = detect_main_window_layout(snap.image_1x)
                    if layout.composer_area is not None and layout.composer_area != comp:
                        comp = layout.composer_area
                        chip = detect_composer_quote_chip(snap.image_1x, comp)
            else:
                layout = detect_main_window_layout(snap.image_1x)
                if layout.composer_area is not None:
                    comp = layout.composer_area
                chip = detect_composer_quote_chip(snap.image_1x, comp)
            latest["snap"] = snap
            latest["comp"] = comp
            latest["chip"] = chip
            return snap if chip is None else None

        cleared_snap = poll_until(
            _probe_gone,
            timeout=0.32 if not secondary else 0.24,
            interval=0.08,
            sleep_first=True,
        )
        if cleared_snap is not None:
            return cleared_snap
        if "snap" in latest:
            cur_snap = latest["snap"]  # type: ignore[assignment]
            cur_comp = latest["comp"]  # type: ignore[assignment]
            cur_chip = latest["chip"]  # type: ignore[assignment]

    return None


def _cleanup_unsent_quote_composer(
    pid: int,
    *,
    pre_overlays: set[int],
    clear_pasted_text: bool,
) -> None:
    """
    Best-effort cleanup when `send_quoted_messages` aborts before confirming the
    quoted send: dismisses new overlays, removes any attached quote pill via its
    `×` button, and clears newly pasted text without touching pre-existing drafts.
    """
    try:
        new_overlays = list_wechat_overlay_windows(
            pid,
            min_width=40.0,
            min_height=24.0,
            exclude_window_ids=pre_overlays,
        )
        if new_overlays:
            press_escape()
            time.sleep(0.08)

        snap = capture_window(find_main_wechat_window(pid))
        layout = detect_main_window_layout(snap.image_1x)
        if layout.composer_area is None:
            return
        comp = layout.composer_area
        chip = detect_composer_quote_chip(snap.image_1x, comp)
        if chip is not None:
            cleared = _dismiss_quote_chip_on_snapshot(pid, snap, comp, chip)
            if cleared is not None:
                snap = cleared
                refreshed = detect_main_window_layout(snap.image_1x)
                if refreshed.composer_area is not None:
                    comp = refreshed.composer_area

        if clear_pasted_text and composer_has_unsent_content(snap.image_1x, comp):
            lx, ly = compute_composer_input_point(comp)
            sx, sy = snap.to_screen_point(lx, ly)
            click_screen_point(sx, sy)
            time.sleep(0.06)
            clear_focused_text()
    except Exception as exc:
        logger.debug("Cleanup of unsent quote composer skipped: %s", exc)


@dataclass
class _QuoteSessionState:
    """Mutable session and cleanup state shared across `send_quoted_messages` stages."""

    snapshot: object
    message_area: Rect
    pre_composer_sig: bytes
    had_initial_draft: bool = False
    pre_overlays: set[int] = field(default_factory=set)
    viewport_moved: bool = False
    at_bottom: bool = True
    at_top: bool = False
    menu_may_be_open: bool = False
    quote_attached: bool = False
    pasted_first: bool = False
    sent_first: bool = False


@dataclass(frozen=True)
class _AttachedQuoteContext:
    """Post-attachment snapshot and composer geometry returned by `_nudge_and_attach_quote`."""

    target_hit: LocatedChatMessage
    snapshot: WindowSnapshot
    composer_area: Rect
    composer_sig: bytes
    quote_chip: Rect | None


def _infer_composer_area(image_1x: object, message_area: Rect) -> Rect:
    """
    Derive `composer_area` directly from `message_area` (`composer_y = message_area.bottom`)
    without running a duplicate `detect_main_window_layout` pass on the same 1x frame.
    """
    height = float(getattr(image_1x, "height", 0))
    composer_h = height - message_area.bottom
    if message_area.width <= 0.0 or composer_h < 24.0:
        raise RuntimeError("Could not detect WeChat chat composer area on screen")
    return Rect(message_area.x, message_area.bottom, message_area.width, composer_h)


def _locate_visible_messages(
    snapshot: object,
    message_area: Rect,
    *,
    drop_bottom_clipped: bool = False,
) -> list[LocatedChatMessage]:
    bubbles = detect_message_bubbles(snapshot.image_1x, message_area)  # type: ignore[attr-defined]
    if not bubbles:
        return []
    ocr_boxes = ocr_region(snapshot, message_area)  # type: ignore[arg-type]
    return fuse_bubbles_and_ocr_located(
        bubbles,
        ocr_boxes,
        message_area,
        drop_top_clipped=False,
        drop_bottom_clipped=drop_bottom_clipped,
        image_1x=snapshot.image_1x,  # type: ignore[attr-defined]
        cg_image=getattr(snapshot, "cg_image", None),
    )


def _find_quote_target_in_history(
    pid: int,
    upward_sign: int,
    quote_message: str,
    norm_q: str,
    quote_sender: SenderLabel | None,
    quote_occurrence: int,
    state: _QuoteSessionState,
) -> LocatedChatMessage:
    """
    Scan upward from the bottom of chat history to locate the `quote_occurrence`-th
    newest bubble matching `norm_q` (and optional `quote_sender`), falling back to
    the newest tier-1 nested-footer match when `quote_occurrence == 1`.
    """
    downward_sign = -upward_sign
    step_px = max(18.0, _compute_upward_step_px(state.message_area))
    max_scrolls = max(8, min(48, int(round(2400.0 / step_px))))
    scrolls = 0
    seen_physical: list[tuple[SenderLabel, str, float, float]] = []
    matched_count = 0
    moved_steps = 0
    first_tier1_msg: LocatedChatMessage | None = None
    first_tier1_step: int | None = None
    target_hit: LocatedChatMessage | None = None

    while True:
        snapshot = state.snapshot
        message_area = state.message_area
        located = _locate_visible_messages(
            snapshot,
            message_area,
            drop_bottom_clipped=state.viewport_moved,
        )

        can_scroll_more = (not state.at_top) and (scrolls < max_scrolls)
        skipped_top_clipped = False
        frame_bg_rgb: tuple[int, int, int] | None = None
        all_loc_rects_senders = [
            (m.bubble_rect, m.sender) for m in located
        ]

        for idx_loc in range(len(located) - 1, -1, -1):
            msg = located[idx_loc]
            anchor_rect = msg.voice_bar_rect or msg.bubble_rect
            if (
                can_scroll_more
                and anchor_rect.y <= message_area.y + 4.0
                and anchor_rect.bottom < message_area.bottom - 4.0
            ):
                skipped_top_clipped = True
                continue
            if (
                can_scroll_more
                and not msg.is_voice
                and message_area.y + 4.0 < msg.bubble_rect.y <= message_area.y + 54.0
                and hasattr(snapshot, "image_1x")
            ):
                if frame_bg_rgb is None:
                    frame_bg_rgb = estimate_canvas_background(
                        snapshot.image_1x, message_area  # type: ignore[attr-defined]
                    )
                if is_top_clipped_orphan_located_message(
                    snapshot.image_1x,  # type: ignore[attr-defined]
                    frame_bg_rgb,
                    msg.bubble_rect,
                    msg.line_boxes,
                    all_loc_rects_senders,
                    message_area,
                ):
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
            if tier >= 3 and norm_txt != norm_q.casefold() and idx_loc > 0:
                parent_b = located[idx_loc - 1].bubble_rect
                first_ln = msg.text.splitlines()[0].strip() if msg.text else ""
                if (
                    0.0 <= (msg.bubble_rect.y - parent_b.bottom) <= 14.0
                    and msg.bubble_rect.height <= 46.0
                    and _NESTED_QUOTE_FOOTER_RE.match(first_ln)
                    and not first_ln.casefold().startswith(("http://", "https://"))
                ):
                    tier = 1
            if tier >= 3:
                matched_count += 1
                if matched_count == quote_occurrence:
                    target_hit = msg
                    break
            elif tier == 1 and quote_occurrence == 1 and first_tier1_msg is None:
                first_tier1_msg = msg
                first_tier1_step = moved_steps

        if target_hit is not None or state.at_top or scrolls >= max_scrolls:
            break

        prev_prof = compute_row_profile(snapshot.image_1x, message_area)  # type: ignore[attr-defined]
        prev_sig = _message_area_signature(snapshot.image_1x, message_area)  # type: ignore[attr-defined]
        step_units = _compute_upward_step_units(message_area)
        center = snapshot.rect_to_screen_center(message_area)  # type: ignore[attr-defined]
        post_scroll(center, upward_sign * step_units)
        scrolls += 1
        time.sleep(0.24)

        next_snap = capture_window(find_main_wechat_window(pid))
        if next_snap.image_1x.size != (
            int(snapshot.bounds.width),  # type: ignore[attr-defined]
            int(snapshot.bounds.height),  # type: ignore[attr-defined]
        ):
            new_layout = detect_main_window_layout(next_snap.image_1x)
            if new_layout.message_area is not None:
                message_area = new_layout.message_area
                state.message_area = message_area

        next_prof = compute_row_profile(next_snap.image_1x, message_area)
        shift_dy = estimate_vertical_shift(
            prev_prof, next_prof, max_shift_ratio=0.72
        )
        next_sig = _message_area_signature(next_snap.image_1x, message_area)
        if shift_dy <= 0 and signatures_match(next_sig, prev_sig):
            state.at_top = True
            state.snapshot = next_snap
            if not skipped_top_clipped:
                break
        else:
            state.viewport_moved = True
            moved_steps += 1
            state.at_bottom = False
            eff_dy = float(max(0, shift_dy))
            seen_physical = [
                (s_sender, s_txt, s_top + eff_dy, s_bot + eff_dy)
                for s_sender, s_txt, s_top, s_bot in seen_physical
            ]
            state.snapshot = next_snap

    if (
        target_hit is None
        and quote_occurrence == 1
        and first_tier1_msg is not None
        and first_tier1_step is not None
    ):
        if moved_steps == first_tier1_step:
            target_hit = first_tier1_msg
        else:
            snap_bot, ma_bot = _scroll_down_until_bottom(
                pid,
                state.snapshot,  # type: ignore[arg-type]
                state.message_area,
                downward_sign,
                max_rounds=18,
            )
            state.snapshot = snap_bot
            state.message_area = ma_bot
            state.viewport_moved = False
            state.at_bottom = True
            state.at_top = False
            for _ in range(first_tier1_step):
                post_scroll(
                    state.snapshot.rect_to_screen_center(state.message_area),  # type: ignore[attr-defined]
                    upward_sign * _compute_upward_step_units(state.message_area),
                )
                time.sleep(0.24)
                state.snapshot = capture_window(find_main_wechat_window(pid))
                state.viewport_moved = True
                state.at_bottom = False
            b_located = _locate_visible_messages(state.snapshot, state.message_area)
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

    return target_hit


def _nudge_and_attach_quote(
    pid: int,
    upward_sign: int,
    initial_image_1x: Image.Image,
    initial_composer_area: Rect,
    target_hit: LocatedChatMessage,
    norm_q: str,
    quote_sender: SenderLabel | None,
    state: _QuoteSessionState,
) -> _AttachedQuoteContext:
    """
    Nudge the viewport if `target_hit` is edge-clipped, open its context menu to
    click `'Quote'` / `'引用'`, verify quote chip attachment on `composer_area`
    without redundant happy-path OCR, and return `_AttachedQuoteContext`.
    """
    downward_sign = -upward_sign
    for _ in range(2):
        snapshot = state.snapshot
        message_area = state.message_area
        target_anchor = target_hit.voice_bar_rect or target_hit.bubble_rect
        nudge_px = compute_bubble_nudge_px(
            target_anchor,
            message_area,
            at_top=state.at_top,
            at_bottom=state.at_bottom,
        )
        if abs(nudge_px) < 4.0:
            break
        prev_nudge_prof = compute_row_profile(snapshot.image_1x, message_area)  # type: ignore[attr-defined]
        prev_nudge_sig = _message_area_signature(snapshot.image_1x, message_area)  # type: ignore[attr-defined]
        nudge_units = compute_scroll_lines(abs(nudge_px), min_lines=1, max_lines=24)
        nudge_sign = upward_sign if nudge_px > 0 else downward_sign
        post_scroll(
            snapshot.rect_to_screen_center(message_area), nudge_sign * nudge_units  # type: ignore[attr-defined]
        )
        time.sleep(0.22)
        next_snap = capture_window(find_main_wechat_window(pid))
        next_nudge_sig = _message_area_signature(next_snap.image_1x, message_area)
        if signatures_match(next_nudge_sig, prev_nudge_sig):
            state.snapshot = next_snap
            if nudge_px > 0:
                state.at_top = True
            else:
                state.at_bottom = True
            break

        state.viewport_moved = True
        state.at_top = False
        state.at_bottom = False
        next_nudge_prof = compute_row_profile(next_snap.image_1x, message_area)
        measured_dy = float(
            estimate_vertical_shift(
                prev_nudge_prof, next_nudge_prof, max_shift_ratio=0.72
            )
        )
        actual_dy = measured_dy if abs(measured_dy) >= 2.0 else nudge_px
        state.snapshot = next_snap
        n_located = _locate_visible_messages(next_snap, message_area)
        best_reloc: LocatedChatMessage | None = None
        best_dist = float("inf")
        expected_cy = target_anchor.center[1] + actual_dy
        max_reloc_dist = max(
            44.0, target_anchor.height * 0.85 + abs(nudge_px) * 0.6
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
            cand_anchor = cand.voice_bar_rect or cand.bubble_rect
            dist = abs(cand_anchor.center[1] - expected_cy)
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
    state.pre_overlays = pre_overlays
    rc_lx, rc_ly = compute_safe_bubble_right_click_point(
        target_hit, state.message_area
    )
    rc_sx, rc_sy = state.snapshot.to_screen_point(rc_lx, rc_ly)  # type: ignore[attr-defined]
    logger.info(
        "Right-clicking target bubble (%s, %r) at screen=(%.1f, %.1f)",
        target_hit.sender,
        target_hit.text[:40],
        rc_sx,
        rc_sy,
    )
    right_click_screen_point(rc_sx, rc_sy)
    state.menu_may_be_open = True
    time.sleep(0.18)

    quote_pt, saw_menu = _capture_quote_menu_target(
        pid, pre_overlays, rc_sx, rc_sy, timeout=1.1
    )
    if quote_pt is None:
        press_escape()
        time.sleep(0.10)
        state.menu_may_be_open = False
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
    state.menu_may_be_open = False
    time.sleep(0.22)

    after_snap = capture_window(find_main_wechat_window(pid))
    after_layout = detect_main_window_layout(after_snap.image_1x)
    if after_layout.composer_area is None:
        raise RuntimeError("Lost WeChat composer area after clicking Quote")

    attached_chip = detect_composer_quote_chip(
        after_snap.image_1x, after_layout.composer_area
    )
    if (
        attached_chip is None
        and after_layout.composer_area != initial_composer_area
    ):
        time.sleep(0.10)
        after_snap = capture_window(find_main_wechat_window(pid))
        refreshed_after = detect_main_window_layout(after_snap.image_1x)
        if refreshed_after.composer_area is not None:
            after_layout = refreshed_after
        attached_chip = detect_composer_quote_chip(
            after_snap.image_1x, after_layout.composer_area
        )

    if (
        after_layout.composer_area != initial_composer_area
        and initial_image_1x.size == after_snap.image_1x.size
    ):
        state.pre_composer_sig = _composer_signature(
            initial_image_1x, after_layout.composer_area
        )

    after_comp_sig = _composer_signature(
        after_snap.image_1x, after_layout.composer_area
    )
    if attached_chip is None:
        if (
            initial_image_1x.size == after_snap.image_1x.size
            and after_layout.composer_area == initial_composer_area
        ):
            composer_changed = (
                state.had_initial_draft
                or composer_has_unsent_content(
                    after_snap.image_1x, after_layout.composer_area
                )
            ) and _composer_changed_beyond_caret(
                initial_image_1x,
                after_snap.image_1x,
                after_layout.composer_area,
            )
        elif after_layout.composer_area != initial_composer_area:
            composer_changed = state.had_initial_draft or composer_has_unsent_content(
                after_snap.image_1x, after_layout.composer_area
            )
        else:
            composer_changed = (
                state.had_initial_draft
                or composer_has_unsent_content(
                    after_snap.image_1x, after_layout.composer_area
                )
            ) and not signatures_match(
                after_comp_sig,
                state.pre_composer_sig,
                max_mean_diff=0.45,
                max_channel_diff=96,
            )
        if not composer_changed:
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
            raise QuoteReplyError(
                "quote_attach_failed",
                "Composer did not attach quote preview after clicking 'Quote'/'引用'; aborted without sending.",
            )

    state.quote_attached = True
    return _AttachedQuoteContext(
        target_hit=target_hit,
        snapshot=after_snap,
        composer_area=after_layout.composer_area,
        composer_sig=after_comp_sig,
        quote_chip=attached_chip,
    )


def _wait_for_quoted_send_completion(
    pid: int,
    expected_window_size: tuple[int, int],
    expected_composer_area: Rect,
    require_sig_reset: bool,
    initial_image_1x: Image.Image,
    pre_composer_sig: bytes,
    initial_composer_area: Rect | None = None,
) -> tuple[bool, WindowSnapshot | None, Rect, Rect | None]:
    """
    Poll briefly after `press_return()` to confirm the attached quote pill and
    unsent text were consumed by WeChat (ignoring a focused `1..3pt` blinking caret).
    """
    last_snap: WindowSnapshot | None = None
    last_comp = expected_composer_area
    last_chip: Rect | None = None

    def _probe_sent() -> bool | None:
        nonlocal last_snap, last_comp, last_chip
        snap = capture_window(find_main_wechat_window(pid))
        comp = expected_composer_area
        if snap.image_1x.size == expected_window_size:
            chip = detect_composer_quote_chip(snap.image_1x, comp)
            has_content = composer_has_unsent_content(snap.image_1x, comp)
            if chip is not None or has_content:
                layout = detect_main_window_layout(snap.image_1x)
                if layout.composer_area is not None and layout.composer_area != comp:
                    comp = layout.composer_area
                    chip = detect_composer_quote_chip(snap.image_1x, comp)
                    has_content = composer_has_unsent_content(snap.image_1x, comp)
        else:
            layout = detect_main_window_layout(snap.image_1x)
            if layout.composer_area is None:
                last_snap = snap
                last_chip = None
                return None
            comp = layout.composer_area
            chip = detect_composer_quote_chip(snap.image_1x, comp)
            has_content = composer_has_unsent_content(snap.image_1x, comp)

        last_snap = snap
        last_comp = comp
        last_chip = chip
        if chip is not None or has_content:
            return None
        if require_sig_reset and (
            initial_composer_area is None or comp == initial_composer_area
        ):
            if snap.image_1x.size == initial_image_1x.size:
                line1_hover_strip = (Rect(comp.x, comp.y, comp.width, 36.0),)
                if _composer_changed_beyond_caret(
                    initial_image_1x,
                    snap.image_1x,
                    comp,
                    exclude_rects=line1_hover_strip,
                ):
                    return None
            elif not signatures_match(
                _composer_signature(snap.image_1x, comp),
                pre_composer_sig,
                max_mean_diff=0.45,
                max_channel_diff=96,
            ):
                return None
        return True

    ok = poll_until(_probe_sent, timeout=0.55, interval=0.09, sleep_first=True)
    return (bool(ok), last_snap, last_comp, last_chip)


def send_quoted_messages(
    messages: list[str],
    quote_message: str,
    quote_sender: SenderLabel | None = None,
    quote_occurrence: int = 1,
) -> tuple[list[str], dict[str, str]]:
    """
    Locate the `quote_occurrence`-th newest message matching `quote_message` (and
    optional `quote_sender`), attach it via right-click -> `Quote`/`引用`, verify
    `messages[0]` is sent with the quote, and send `messages[1:]` as follow-ups.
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
    initial_image_1x = snapshot.image_1x
    initial_composer_area = _infer_composer_area(initial_image_1x, message_area)

    stale_chip = detect_composer_quote_chip(initial_image_1x, initial_composer_area)
    if stale_chip is not None:
        logger.info(
            "Dismissing pre-existing stale quote chip (%s) before attaching new quote",
            stale_chip,
        )
        cleared_snap = _dismiss_quote_chip_on_snapshot(
            pid, snapshot, initial_composer_area, stale_chip
        )
        if cleared_snap is None:
            raise QuoteReplyError(
                "quote_attach_failed",
                "Could not dismiss pre-existing quote preview in composer before attaching new quote.",
            )
        snapshot = cleared_snap
        refreshed_layout = detect_main_window_layout(snapshot.image_1x)
        if refreshed_layout.message_area is not None:
            message_area = refreshed_layout.message_area
        initial_image_1x = snapshot.image_1x
        initial_composer_area = (
            refreshed_layout.composer_area
            if refreshed_layout.composer_area is not None
            else _infer_composer_area(initial_image_1x, message_area)
        )

    had_initial_draft = composer_has_unsent_content(
        initial_image_1x, initial_composer_area
    )
    pre_composer_sig = _composer_signature(initial_image_1x, initial_composer_area)
    state = _QuoteSessionState(
        snapshot=snapshot,
        message_area=message_area,
        pre_composer_sig=pre_composer_sig,
        had_initial_draft=had_initial_draft,
    )

    try:
        target_hit = _find_quote_target_in_history(
            pid,
            upward_sign,
            quote_message,
            norm_q,
            quote_sender,
            quote_occurrence,
            state,
        )
        initial_sender_name = target_hit.sender_name
        attached = _nudge_and_attach_quote(
            pid,
            upward_sign,
            initial_image_1x,
            initial_composer_area,
            target_hit,
            norm_q,
            quote_sender,
            state,
        )
        target_hit = attached.target_hit
        effective_sender_name = target_hit.sender_name or initial_sender_name
        require_sig_reset = attached.quote_chip is None and not had_initial_draft

        # Clicking 'Quote'/'引用' in WeChat 4.x's context menu auto-focuses QTextEdit;
        # paste and press Return directly on the primary path to avoid misclicking the pill.
        logger.info(
            "Sending quoted/follow-up message 1/%d (%d chars)",
            len(cleaned),
            len(cleaned[0]),
        )
        paste_text(cleaned[0], select_all=False)
        state.pasted_first = True
        time.sleep(0.08)
        press_return()

        sent_ok, last_snap, last_comp, last_chip = _wait_for_quoted_send_completion(
            pid,
            attached.snapshot.image_1x.size,
            attached.composer_area,
            require_sig_reset,
            initial_image_1x,
            state.pre_composer_sig,
            initial_composer_area=initial_composer_area,
        )

        if not sent_ok and last_snap is not None and last_chip is not None:
            padded_last_chip = Rect(
                max(0.0, last_chip.x - 3.0),
                max(0.0, last_chip.y - 3.0),
                last_chip.width + 6.0,
                last_chip.height + 6.0,
            )
            chip_exclusions: tuple[Rect, ...] = (padded_last_chip,)
            if (
                attached.quote_chip is not None
                and abs(last_chip.y - attached.quote_chip.y) <= 6.0
            ):
                chip_exclusions = (
                    padded_last_chip,
                    Rect(
                        max(0.0, attached.quote_chip.x - 3.0),
                        max(0.0, attached.quote_chip.y - 3.0),
                        attached.quote_chip.width + 6.0,
                        attached.quote_chip.height + 6.0,
                    ),
                )
            if (
                last_snap.image_1x.size == attached.snapshot.image_1x.size
                and last_comp == attached.composer_area
            ):
                paste_was_noop = not _composer_changed_beyond_caret(
                    attached.snapshot.image_1x,
                    last_snap.image_1x,
                    last_comp,
                    exclude_rects=chip_exclusions,
                )
            elif not had_initial_draft:
                paste_was_noop = not composer_has_unsent_content(
                    last_snap.image_1x,
                    last_comp,
                    exclude_rect=padded_last_chip,
                )
            else:
                paste_was_noop = False

            if paste_was_noop:
                logger.info(
                    "Primary post-Quote paste did not reach QTextEdit; clicking safe upper input line and retrying once"
                )
                state.pasted_first = False
                new_overlays = list_wechat_overlay_windows(
                    pid,
                    min_width=40.0,
                    min_height=24.0,
                    exclude_window_ids=state.pre_overlays,
                )
                if new_overlays:
                    press_escape()
                    time.sleep(0.08)

                in_lx, in_ly = compute_composer_input_point_avoiding_quote(
                    last_comp, [], quote_rect=last_chip
                )
                in_sx, in_sy = last_snap.to_screen_point(in_lx, in_ly)
                click_screen_point(in_sx, in_sy)
                time.sleep(0.08)

                focus_snap = capture_window(find_main_wechat_window(pid))
                if (
                    detect_composer_quote_chip(focus_snap.image_1x, last_comp)
                    is None
                ):
                    state.quote_attached = False
                    raise QuoteReplyError(
                        "quote_send_failed",
                        "Quote preview disappeared while focusing composer input; aborted without sending unquoted text.",
                    )

                paste_text(cleaned[0], select_all=False)
                state.pasted_first = True
                time.sleep(0.08)
                press_return()
                sent_ok, _, _, _ = _wait_for_quoted_send_completion(
                    pid,
                    focus_snap.image_1x.size,
                    last_comp,
                    require_sig_reset,
                    initial_image_1x,
                    state.pre_composer_sig,
                    initial_composer_area=initial_composer_area,
                )

        if not sent_ok:
            raise QuoteReplyError(
                "quote_send_failed",
                "Quoted reply remained unsent in WeChat composer after pressing Return; aborted and cleaned up draft.",
            )

        state.sent_first = True
        state.quote_attached = False
        state.pasted_first = False

        for idx, text in enumerate(cleaned[1:], start=1):
            time.sleep(0.24)
            logger.info(
                "Sending quoted/follow-up message %d/%d (%d chars)",
                idx + 1,
                len(cleaned),
                len(text),
            )
            paste_text(text, select_all=False)
            time.sleep(0.08)
            press_return()

        quoted_info: dict[str, str] = {"sender": target_hit.sender}
        if target_hit.sender == "OTHER" and effective_sender_name:
            quoted_info["sender_name"] = effective_sender_name
        quoted_info["text"] = target_hit.text
        return cleaned, quoted_info
    finally:
        if state.menu_may_be_open:
            try:
                press_escape()
                time.sleep(0.10)
            except Exception:
                pass
        if (state.quote_attached or state.pasted_first) and not state.sent_first:
            _cleanup_unsent_quote_composer(
                pid,
                pre_overlays=state.pre_overlays,
                clear_pasted_text=(state.pasted_first and not state.had_initial_draft),
            )
        if state.viewport_moved and not state.sent_first:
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


MAX_REPLY_FILES = 9

_MODAL_SEND_RE = re.compile(
    r"^(?:send|发送)(?:\s*[（(]\s*(?:\d+|[sS]|⌘↩)\s*[)）])?$", re.IGNORECASE
)
_MODAL_CANCEL_LABELS = frozenset({"cancel", "取消"})
_MODAL_DISMISS_LABELS = frozenset(
    {
        "ok",
        "got it",
        "confirm",
        "close",
        "确定",
        "我知道了",
        "知道了",
        "好的",
        "关闭",
    }
)
_MODAL_CONFIRM_HEADER_PHRASES = (
    "send to:",
    "send to：",
    "发送给:",
    "发送给：",
    "分别发送给",
)
_FILE_REJECT_PHRASES = (
    "cannot send",
    "unable to share",
    "error while sending",
    "size of 0 kb",
    "not in each other's contacts",
    "exceeds the limit",
    "files larger than",
    "videos longer than",
    "不能发送",
    "无法发送",
    "暂无法添加",
    "暂不支持",
    "超出限制",
    "大小达到上限",
    "未能添加",
    "不能再发送消息",
    "无法在已退出的群聊",
    "无法添加文件夹",
)


@dataclass
class FileSendError(RuntimeError):
    """Structured error raised when validating, pasting, or sending chat files fails."""

    error_code: str
    message: str
    sent_files: list[str] = field(default_factory=list)
    failed_file: str | None = None

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class _PasteModalHit:
    """Classified file-paste confirmation or rejection dialog with button screen coordinates."""

    kind: Literal["confirm", "error"]
    window_id: int | None
    action_point: tuple[float, float] | None
    cancel_point: tuple[float, float] | None
    error_message: str | None = None


def validate_reply_file_paths(
    file_paths: Any,
) -> tuple[list[Path], bool]:
    """
    Validate and canonicalize optional `file_paths` upfront before any GUI action.

    Returns `(resolved_paths, has_file_request)`:
    - `None`, `""`, or `[]` -> `([], False)`
    - Non-empty string or `1..9` regular non-empty readable files -> `([Path, ...], True)`
    - Invalid types, empty list items, `> 9` files, missing/broken paths, directories,
      macOS bundles, special files, 0-byte files, or unreadable files raise `FileSendError`.
    """
    if file_paths is None:
        return ([], False)
    if isinstance(file_paths, str):
        if not file_paths.strip():
            return ([], False)
        raw_list = [file_paths.strip()]
    elif isinstance(file_paths, list):
        if len(file_paths) == 0:
            return ([], False)
        if not all(isinstance(p, str) and p.strip() for p in file_paths):
            raise FileSendError(
                "invalid_argument",
                "Each item in file_paths must be a non-empty file path string",
            )
        raw_list = [p.strip() for p in file_paths]
    else:
        raise FileSendError(
            "invalid_argument",
            "file_paths must be a file path string, list of file path strings, or None",
        )

    if len(raw_list) > MAX_REPLY_FILES:
        raise FileSendError(
            "invalid_argument",
            f"reply_to_messages_by_chat allows at most {MAX_REPLY_FILES} files per call "
            f"(got {len(raw_list)}).",
        )

    resolved: list[Path] = []
    for raw_path in raw_list:
        expanded = Path(raw_path).expanduser()
        try:
            real_path = expanded.resolve(strict=True)
        except FileNotFoundError as exc:
            if expanded.is_symlink():
                raise FileSendError(
                    "file_not_found",
                    f"Broken symbolic link (target does not exist): {raw_path}",
                    failed_file=raw_path,
                ) from exc
            raise FileSendError(
                "file_not_found",
                f"File does not exist: {raw_path}",
                failed_file=raw_path,
            ) from exc
        except (RuntimeError, OSError) as exc:
            if isinstance(exc, OSError) and exc.errno == errno.ENOENT:
                raise FileSendError(
                    "file_not_found",
                    f"File does not exist: {raw_path}",
                    failed_file=raw_path,
                ) from exc
            raise FileSendError(
                "invalid_file",
                f"Could not resolve file path {raw_path}: {exc}",
                failed_file=raw_path,
            ) from exc

        try:
            st = real_path.stat()
        except OSError as exc:
            raise FileSendError(
                "invalid_file",
                f"Could not stat file {raw_path}: {exc}",
                failed_file=raw_path,
            ) from exc

        if stat.S_ISDIR(st.st_mode):
            raise FileSendError(
                "invalid_file",
                f"Cannot send a directory or macOS package bundle directly ({raw_path}); "
                "compress it into a .zip archive first.",
                failed_file=raw_path,
            )
        if not stat.S_ISREG(st.st_mode):
            raise FileSendError(
                "invalid_file",
                f"Path is not a regular file: {raw_path}",
                failed_file=raw_path,
            )
        if st.st_size <= 0:
            raise FileSendError(
                "invalid_file",
                f"Cannot send an empty (0-byte) file: {raw_path}",
                failed_file=raw_path,
            )
        if not os.access(real_path, os.R_OK):
            raise FileSendError(
                "invalid_file",
                f"File is not readable: {raw_path}",
                failed_file=raw_path,
            )
        resolved.append(real_path)

    return (resolved, True)


def _padded_quote_exclusion(chip: Rect | None) -> Rect | None:
    if chip is None:
        return None
    return Rect(
        max(0.0, chip.x - 3.0),
        max(0.0, chip.y - 3.0),
        chip.width + 6.0,
        chip.height + 6.0,
    )


def _try_detect_layout(image_1x: Image.Image) -> Any | None:
    try:
        return detect_main_window_layout(image_1x)
    except (RuntimeError, ValueError):
        return None


def _sample_header_strip_bg_sum(image_1x: Image.Image, ref_comp: Rect) -> int:
    """
    Sample median `R+G+B` across the upper chat-header strip (`y=6..38`, outside
    `composer_area`), which dims under window-wide modal scrims while staying
    invariant when wide thumbnails or file cards are pasted inside `composer_area`.
    """
    w, h = image_1x.size
    if w <= 32 or h <= 44:
        return 0
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return 0
    x0 = max(4, min(w - 8, int(ref_comp.x) + 14))
    x1 = max(x0 + 4, min(w - 4, int(ref_comp.right) - 42))
    y0 = 6
    y1 = min(h - 4, 38)
    sums: list[int] = []
    x_step = max(2, (x1 - x0) // 16)
    for sy in (y0, (y0 + y1) // 2, y1):
        for sx in range(x0, x1, x_step):
            r, g, b = px[sx, sy]
            sums.append(r + g + b)
    if not sums:
        return 0
    sums.sort()
    return sums[len(sums) // 2]


def _in_window_sheet_zone(bounds_w: float, bounds_h: float, ref_comp: Rect) -> Rect:
    top_y = bounds_h * 0.10
    bot_y = max(top_y + 80.0, min(bounds_h * 0.86, ref_comp.bottom - 46.0))
    return Rect(bounds_w * 0.14, top_y, bounds_w * 0.72, bot_y - top_y).clamp(
        bounds_w, bounds_h
    )


def ensure_composer_ready_for_files(
    *, preserve_quote_chip_for_quote_reply: bool = False
) -> None:
    """
    Verify the target chat's composer has no unsent user draft before pasting files
    (dismissing any orphan stale quote chip only after confirming no text draft exists)
    so pressing Return never accidentally sends an unfinished user draft or destroys
    a user's in-progress quoted draft.
    """
    pid, snap, layout = get_or_capture_main_window(
        activate_fn=activate_wechat,
        find_window_fn=find_main_wechat_window,
        capture_fn=capture_window,
        layout_fn=detect_main_window_layout,
    )
    if layout.composer_area is None:
        raise FileSendError(
            "composer_not_found",
            "Could not detect an open WeChat chat composer area on screen",
        )
    comp = layout.composer_area
    stale_chip = detect_composer_quote_chip(snap.image_1x, comp)
    chip_ex = _padded_quote_exclusion(stale_chip)

    if composer_has_unsent_content(snap.image_1x, comp, exclude_rect=chip_ex):
        time.sleep(0.15)
        snap2 = capture_window(find_main_wechat_window(pid))
        lay2 = _try_detect_layout(snap2.image_1x)
        comp2 = (
            lay2.composer_area
            if lay2 is not None and lay2.composer_area is not None
            else comp
        )
        chip2 = detect_composer_quote_chip(snap2.image_1x, comp2)
        if composer_has_unsent_content(
            snap2.image_1x, comp2, exclude_rect=_padded_quote_exclusion(chip2)
        ):
            raise FileSendError(
                "composer_has_draft",
                "Target chat composer already contains an unsent draft; send or clear it "
                "before sending files so the draft is not accidentally sent.",
            )
        snap = snap2
        comp = comp2
        stale_chip = chip2

    if stale_chip is not None and not preserve_quote_chip_for_quote_reply:
        cleared = _dismiss_quote_chip_on_snapshot(pid, snap, comp, stale_chip)
        if cleared is None:
            raise FileSendError(
                "composer_has_draft",
                "Target chat composer has an attached quote preview that could not be "
                "dismissed; clear the composer before sending files.",
            )


def _snapshot_wechat_window_ids(pid: int) -> set[int]:
    ids = {w["window_id"] for w in list_wechat_windows(pid)}
    ids.update(
        w["window_id"]
        for w in list_wechat_overlay_windows(
            pid, min_width=100.0, min_height=50.0, include_aux_layer0=True
        )
    )
    return ids


def _list_new_modal_windows(
    pid: int, main_bounds: Rect, exclude_ids: set[int]
) -> list[dict[str, Any]]:
    by_id: dict[int, dict[str, Any]] = {}
    for w in list_wechat_windows(pid):
        if w["window_id"] not in exclude_ids:
            by_id[w["window_id"]] = w
    for w in list_wechat_overlay_windows(
        pid,
        min_width=120.0,
        min_height=60.0,
        include_aux_layer0=True,
        exclude_window_ids=exclude_ids,
    ):
        by_id[w["window_id"]] = w

    candidates: list[tuple[float, dict[str, Any]]] = []
    for win in by_id.values():
        b: Rect = win["bounds"]
        if not (120.0 <= b.width <= 900.0 and 60.0 <= b.height <= 800.0):
            continue
        dx = max(0.0, b.x - main_bounds.right, main_bounds.x - b.right)
        dy = max(0.0, b.y - main_bounds.bottom, main_bounds.y - b.bottom)
        dist = (dx * dx + dy * dy) ** 0.5
        if dist <= 240.0:
            candidates.append((dist, win))
    candidates.sort(key=lambda pair: pair[0])
    return [w for _, w in candidates]


def _classify_paste_modal_boxes(
    snap: WindowSnapshot,
    boxes: list[OCRTextBox],
    region_bounds: Rect,
    *,
    in_main_window: bool,
    scrim: bool = True,
    ref_comp: Rect | None = None,
) -> _PasteModalHit | None:
    if not boxes:
        return None
    bottom_min_y = (
        region_bounds.y + region_bounds.height * 0.25
        if in_main_window
        else region_bounds.y + region_bounds.height * 0.45
    )
    send_boxes = [
        b
        for b in boxes
        if b.rect.center[1] >= bottom_min_y
        and _MODAL_SEND_RE.match(b.text.strip()) is not None
    ]
    cancel_boxes = [
        b
        for b in boxes
        if b.rect.center[1] >= bottom_min_y
        and b.text.strip().casefold() in _MODAL_CANCEL_LABELS
    ]
    dismiss_boxes = [
        b
        for b in boxes
        if b.rect.center[1] >= bottom_min_y
        and b.text.strip().casefold() in _MODAL_DISMISS_LABELS
    ]
    win_id = None if in_main_window else snap.window_id

    if in_main_window:
        header_boxes = [
            b
            for b in boxes
            if any(p in b.text.casefold() for p in _MODAL_CONFIRM_HEADER_PHRASES)
        ]
        paired_buttons: list[tuple[float, OCRTextBox, OCRTextBox]] = []
        for c_box in cancel_boxes:
            for s_box in send_boxes:
                if (
                    abs(s_box.rect.center[1] - c_box.rect.center[1]) <= 18.0
                    and 12.0 <= abs(s_box.rect.center[0] - c_box.rect.center[0]) <= 280.0
                ):
                    row_cy = (s_box.rect.center[1] + c_box.rect.center[1]) * 0.5
                    if header_boxes:
                        valid_dy = [
                            row_cy - hb.rect.center[1]
                            for hb in header_boxes
                            if 16.0 <= (row_cy - hb.rect.center[1]) <= 340.0
                        ]
                        if valid_dy:
                            paired_buttons.append((min(valid_dy), s_box, c_box))
                    elif scrim:
                        paired_buttons.append(
                            (abs(row_cy - region_bounds.center[1]), s_box, c_box)
                        )
        if paired_buttons:
            _, best_s, best_c = min(paired_buttons, key=lambda item: item[0])
            return _PasteModalHit(
                "confirm",
                win_id,
                snap.rect_to_screen_center(best_s.rect),
                snap.rect_to_screen_center(best_c.rect),
            )

        if header_boxes and send_boxes:
            hdr_sends: list[tuple[float, OCRTextBox]] = []
            for hb in header_boxes:
                for sb in send_boxes:
                    dy = sb.rect.center[1] - hb.rect.center[1]
                    if (
                        16.0 <= dy <= 340.0
                        and abs(sb.rect.center[0] - hb.rect.center[0]) <= 240.0
                    ):
                        hdr_sends.append((dy, sb))
            if hdr_sends:
                _, best_s = min(hdr_sends, key=lambda item: item[0])
                return _PasteModalHit(
                    "confirm",
                    win_id,
                    snap.rect_to_screen_center(best_s.rect),
                    None,
                )

        reject_boxes = [
            b
            for b in boxes
            if any(p in b.text.casefold() for p in _FILE_REJECT_PHRASES)
        ]
        if reject_boxes:
            w = snap.bounds.width
            comp_cx = ref_comp.center[0] if ref_comp is not None else w * 0.5
            min_cx = min(w * 0.5, comp_cx) - 64.0
            max_cx = max(w * 0.5, comp_cx) + 64.0
            if not scrim and ref_comp is not None and ref_comp.width >= 300.0:
                min_cx = max(min_cx, ref_comp.x + 96.0)
                max_cx = min(max_cx, ref_comp.right - 96.0)

            close_cands = dismiss_boxes + cancel_boxes
            matched_err: list[tuple[float, OCRTextBox, str]] = []
            for rb in reject_boxes:
                for cb in close_cands:
                    dy = cb.rect.center[1] - rb.rect.center[1]
                    if not (16.0 <= dy <= 220.0):
                        continue
                    if abs(cb.rect.center[0] - rb.rect.center[0]) > 160.0:
                        continue
                    if not scrim and not (min_cx <= cb.rect.center[0] <= max_cx):
                        continue
                    matched_err.append((dy, cb, rb.text.strip()))
            if matched_err:
                _, best_close, err_txt = min(matched_err, key=lambda item: item[0])
                close_pt = snap.rect_to_screen_center(best_close.rect)
                return _PasteModalHit("error", win_id, close_pt, close_pt, err_txt)
        return None

    send_box = max(send_boxes, key=lambda b: b.rect.y) if send_boxes else None
    cancel_box = max(cancel_boxes, key=lambda b: b.rect.y) if cancel_boxes else None
    dismiss_box = max(dismiss_boxes, key=lambda b: b.rect.y) if dismiss_boxes else None
    has_confirm_header = (
        find_box_matching_phrases(boxes, _MODAL_CONFIRM_HEADER_PHRASES) is not None
    )
    reject_phrase = find_box_matching_phrases(boxes, _FILE_REJECT_PHRASES)

    if reject_phrase is not None:
        close_box = dismiss_box or cancel_box
        close_pt = (
            snap.rect_to_screen_center(close_box.rect)
            if close_box is not None
            else None
        )
        return _PasteModalHit("error", win_id, close_pt, close_pt, reject_phrase)

    if send_box is not None and (
        cancel_box is not None or has_confirm_header or dismiss_box is None
    ):
        return _PasteModalHit(
            "confirm",
            win_id,
            snap.rect_to_screen_center(send_box.rect),
            (
                snap.rect_to_screen_center(cancel_box.rect)
                if cancel_box is not None
                else None
            ),
        )

    if dismiss_box is not None and send_box is None and cancel_box is None:
        body_parts = [
            b.text.strip()
            for b in boxes
            if b is not dismiss_box and b.text.strip()
        ]
        summary = " ".join(body_parts).strip()[:200] or "WeChat rejected the pasted file."
        dismiss_pt = snap.rect_to_screen_center(dismiss_box.rect)
        return _PasteModalHit("error", win_id, dismiss_pt, dismiss_pt, summary)

    return None


def _composer_send_button_roi(composer_area: Rect) -> Rect:
    x0 = max(
        composer_area.x + composer_area.width * 0.58,
        composer_area.right - 120.0,
    )
    y0 = max(composer_area.y + 10.0, composer_area.bottom - 42.0)
    w = max(16.0, composer_area.right - 4.0 - x0)
    h = max(12.0, composer_area.bottom - 4.0 - y0)
    return Rect(x0, y0, w, h)


def _count_send_button_green(image_1x: Image.Image, composer_area: Rect) -> int:
    roi = _composer_send_button_roi(composer_area)
    hits, _ = count_wechat_green_in_rect(image_1x, roi, step_x=2, step_y=2)
    return hits


def _has_low_contrast_inline_thumbnail_or_shifted_caret(
    image_1x: Image.Image, composer_area: Rect
) -> bool:
    """
    Detect subtle inline thumbnails whose RGB fill nearly matches composer background
    (e.g. pure-white `#FFFFFF` on Light Mode `(250,250,250)` or dark thumbnails on
    `(30,30,31)`, including compact `<58pt` composers) or a vertical caret shifted
    right past an inline object (`cx >= 26`), while ignoring empty home carets,
    transient `[ABC]`/`[中]` IME capsules, and dim hover placeholders.
    """
    w, h = image_1x.size
    if w <= 16 or h <= 16:
        return False
    clamped = composer_area.clamp(float(w), float(h))
    x0, y0, x1, y1 = _composer_editor_crop_bounds(w, h, clamped)
    cw = x1 - x0
    ch = y1 - y0
    if cw < 32 or ch < 6:
        return False

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    bg_rgb = _estimate_composer_background(rgb, clamped)
    crop = rgb.crop((x0, y0, x1, y1))
    bg_im = Image.new("RGB", (cw, ch), bg_rgb)

    # First rule out standard hover placeholder or left home caret + IME capsule.
    hi_bbox = _diff_foreground_bbox(crop, bg_im, 18)
    if hi_bbox is not None:
        if _is_empty_hover_placeholder(rgb, clamped, crop, bg_rgb, hi_bbox, [], False):
            return False
        raw = crop.tobytes()
        stride = cw * 3
        bg_r, bg_g, bg_b = bg_rgb
        hi_cols: list[tuple[int, int, int, int, list[int], int, int]] = []
        for cx_i in range(hi_bbox[0], hi_bbox[2]):
            col_off = cx_i * 3
            diffs = [0] * ch
            cy_min = -1
            cy_max = -1
            peak = 0
            peak_y = 0
            for cy_i in range(hi_bbox[3]):
                off = cy_i * stride + col_off
                d = max(
                    abs(raw[off] - bg_r),
                    abs(raw[off + 1] - bg_g),
                    abs(raw[off + 2] - bg_b),
                )
                diffs[cy_i] = d
                if d >= 18:
                    if cy_min < 0:
                        cy_min = cy_i
                    cy_max = cy_i
                    if d > peak:
                        peak = d
                        peak_y = cy_i
            if cy_min >= 0:
                hi_cols.append((cx_i, cy_min, cy_max, peak, diffs, 1, peak_y))
        if hi_cols:
            if _is_caret_with_transient_ime_capsule(rgb, clamped, hi_cols, ch):
                return False
            if (
                hi_cols[0][0] >= 26
                and _is_single_vertical_caret_cluster(hi_cols, crop_height=ch)
            ):
                return True

    # Check low-contrast (`thresh=4`) solid thumbnail rectangle outside home-caret strip x < 14.
    home_ex = [(0, 0, min(cw, 14), ch)]
    low_bbox = _diff_foreground_bbox(crop, bg_im, 4, home_ex)
    if low_bbox is None:
        return False
    lbx0, lby0, lbx1, lby1 = low_bbox
    min_h = min(12, max(5, ch - 2))
    if (lbx1 - lbx0) < 14 or (lby1 - lby0) < min_h:
        return False

    diff_im = ImageChops.difference(crop.crop(low_bbox), bg_im.crop(low_bbox))
    lut = ([0] * 4 + [255] * 252) * 3
    r_ch, g_ch, b_ch = diff_im.point(lut).split()
    mask = ImageChops.lighter(ImageChops.lighter(r_ch, g_ch), b_ch)
    active_px = mask.histogram()[255]
    return active_px >= max(36, int((lbx1 - lbx0) * (lby1 - lby0) * 0.30))


def _detect_inline_signals(
    before_comp: Rect,
    before_green: int,
    cur_snap: WindowSnapshot,
    cur_comp: Rect,
) -> set[str]:
    signals: set[str] = set()
    if (
        cur_comp.height >= before_comp.height + 4.0
        or cur_comp.y <= before_comp.y - 4.0
    ):
        signals.add("height")
    if composer_has_unsent_content(cur_snap.image_1x, cur_comp):
        signals.add("content")
    cur_green = _count_send_button_green(cur_snap.image_1x, cur_comp)
    if cur_green >= 20 and (cur_green - before_green) >= 14:
        signals.add("send_green")
    if "content" not in signals and _has_low_contrast_inline_thumbnail_or_shifted_caret(
        cur_snap.image_1x, cur_comp
    ):
        signals.add("low_contrast")
    return signals


def _has_substantive_inline_signals(
    cur_sigs: set[str], arrival_signals: set[str] | None = None
) -> bool:
    if "content" in cur_sigs:
        return True
    if arrival_signals is None:
        return bool(cur_sigs)
    if "send_green" in arrival_signals and "send_green" in cur_sigs:
        return True
    if "low_contrast" in arrival_signals and "low_contrast" in cur_sigs:
        return True
    if arrival_signals == {"height"} and "height" in cur_sigs:
        return True
    return False


def _detect_paste_modal_or_scrim(
    pid: int,
    pre_win_ids: set[int],
    before_header_sum: int,
    before_comp: Rect,
    *,
    before_green: int = 0,
    before_sheet_sig: bytes | None = None,
    sheet_ocr_cache: dict[tuple[bytes, bool], _PasteModalHit | None] | None = None,
    skip_sheet_probe_on_inline: bool = True,
    cur_snap: WindowSnapshot | None = None,
    cur_layout: Any | None = None,
) -> tuple[_PasteModalHit | None, bool, WindowSnapshot | None, Any]:
    """
    Inspect external WeChat dialogs first (tolerating transient TOCTOU window closure),
    then capture the main window and check whether an in-window modal sheet/scrim is
    dimming, occluding, or appearing inside the central chat pane.
    """
    main_win = find_main_wechat_window(pid)
    for modal_win in _list_new_modal_windows(pid, main_win["bounds"], pre_win_ids):
        try:
            m_snap = capture_window(modal_win)
        except RuntimeError as exc:
            if (
                find_wechat_operation_error(exc) is not None
                or "screen recording" in str(exc).lower()
            ):
                raise
            continue
        m_boxes = ocr_region(m_snap)
        hit = _classify_paste_modal_boxes(
            m_snap,
            m_boxes,
            Rect(0.0, 0.0, m_snap.bounds.width, m_snap.bounds.height),
            in_main_window=False,
        )
        if hit is not None:
            return (hit, True, cur_snap, cur_layout)

    snap = cur_snap if cur_snap is not None else capture_window(main_win)
    layout = (
        cur_layout
        if cur_layout is not None
        else _try_detect_layout(snap.image_1x)
    )
    cur_header_sum = _sample_header_strip_bg_sum(snap.image_1x, before_comp)
    header_darkened = (
        before_header_sum > 0 and (before_header_sum - cur_header_sum) >= 12
    )
    scrim = (
        layout is None
        or layout.chat_header is None
        or layout.composer_area is None
        or header_darkened
    )
    w = snap.bounds.width
    h = snap.bounds.height
    sheet_zone = _in_window_sheet_zone(w, h, before_comp)

    def _eval_sheet_ocr(is_scrim: bool) -> _PasteModalHit | None:
        sig = compute_region_signature(snap.image_1x, sheet_zone)
        cache_key = (sig, is_scrim)
        if sheet_ocr_cache is not None and cache_key in sheet_ocr_cache:
            return sheet_ocr_cache[cache_key]
        sheet_boxes = ocr_region(snap, sheet_zone)
        res = _classify_paste_modal_boxes(
            snap,
            sheet_boxes,
            sheet_zone,
            in_main_window=True,
            scrim=is_scrim,
            ref_comp=before_comp,
        )
        if sheet_ocr_cache is not None and sig:
            sheet_ocr_cache[cache_key] = res
        return res

    if scrim:
        return (_eval_sheet_ocr(True), True, snap, layout)

    if before_sheet_sig:
        cur_comp = layout.composer_area if layout.composer_area is not None else before_comp
        should_probe = (not skip_sheet_probe_on_inline) or (
            not _detect_inline_signals(before_comp, before_green, snap, cur_comp)
        )
        if should_probe:
            cur_sheet_sig = compute_region_signature(snap.image_1x, sheet_zone)
            if not signatures_match(
                cur_sheet_sig,
                before_sheet_sig,
                max_mean_diff=0.12,
                max_channel_diff=16,
            ):
                sheet_hit = _eval_sheet_ocr(False)
                if sheet_hit is not None:
                    return (sheet_hit, True, snap, layout)

    return (None, False, snap, layout)


def _dismiss_modal_hit(hit: _PasteModalHit) -> None:
    if hit.cancel_point is not None:
        click_screen_point(*hit.cancel_point)
    elif hit.action_point is not None and hit.kind == "error":
        click_screen_point(*hit.action_point)
    else:
        press_escape()
    time.sleep(0.16)


def _locate_active_composer_send_button(
    snap: WindowSnapshot, composer_area: Rect
) -> tuple[float, float] | None:
    """
    Locate the bottom-right composer `Send` / `发送` button center in global screen
    coordinates via ROI OCR or active WeChat-green button centroid fallback.
    """
    roi = _composer_send_button_roi(composer_area)
    boxes = ocr_region(snap, roi)
    send_hits = [
        b
        for b in boxes
        if roi.contains_point(*b.rect.center)
        and _SEND_BUTTON_TEXT_RE.match(b.text.strip())
    ]
    if send_hits:
        best = max(send_hits, key=lambda b: b.rect.y)
        return snap.rect_to_screen_center(best.rect)

    w, h = snap.image_1x.size
    clamped = roi.clamp(float(w), float(h))
    x0, y0 = max(0, int(clamped.x)), max(0, int(clamped.y))
    x1, y1 = min(w, int(clamped.right)), min(h, int(clamped.bottom))
    if x1 <= x0 or y1 <= y0:
        return None
    crop = snap.image_1x.crop((x0, y0, x1, y1))
    rgb = crop if crop.mode == "RGB" else crop.convert("RGB")
    raw = rgb.tobytes()
    cw, ch = rgb.size
    stride = cw * 3
    gx_sum = 0.0
    gy_sum = 0.0
    g_cnt = 0
    for yy in range(ch):
        roff = yy * stride
        for xx in range(cw):
            off = roff + xx * 3
            if (raw[off + 1] - raw[off]) >= 35 and (raw[off + 1] - raw[off + 2]) >= 20:
                gx_sum += x0 + xx
                gy_sum += y0 + yy
                g_cnt += 1
    if g_cnt >= 20:
        return snap.to_screen_point(gx_sum / g_cnt, gy_sum / g_cnt)
    return None


def _cleanup_unsent_inline_file(
    pid: int,
    pre_win_ids: set[int],
    before_comp: Rect | None = None,
    before_green: int = 0,
    arrival_signals: set[str] | None = None,
) -> None:
    """
    Clean up an unsent pasted attachment when `send_files` aborts mid-file.
    Safe to clear the composer because `ensure_composer_ready_for_files` guarantees
    no pre-existing user draft was present before file sending began.
    """
    try:
        main_win = find_main_wechat_window(pid)
        for _ in range(2):
            if not _list_new_modal_windows(pid, main_win["bounds"], pre_win_ids):
                break
            press_escape()
            time.sleep(0.12)

        snap = capture_window(find_main_wechat_window(pid))
        layout = _try_detect_layout(snap.image_1x)
        comp = (
            layout.composer_area
            if layout is not None and layout.composer_area is not None
            else before_comp
        )
        if comp is None:
            return
        ref_before = before_comp if before_comp is not None else comp
        if not _has_substantive_inline_signals(
            _detect_inline_signals(ref_before, before_green, snap, comp),
            arrival_signals,
        ):
            return

        lx, ly = compute_composer_input_point(comp)
        click_screen_point(*snap.to_screen_point(lx, ly))
        time.sleep(0.06)
        send_key_with_modifiers(KEY_Z, Quartz.kCGEventFlagMaskCommand)
        time.sleep(0.10)

        snap2 = capture_window(find_main_wechat_window(pid))
        lay2 = _try_detect_layout(snap2.image_1x)
        comp2 = (
            lay2.composer_area
            if lay2 is not None and lay2.composer_area is not None
            else comp
        )
        if _has_substantive_inline_signals(
            _detect_inline_signals(ref_before, before_green, snap2, comp2),
            arrival_signals,
        ):
            clear_focused_text()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Cleanup of unsent file attachment skipped: %s", exc)


def _confirm_and_wait_modal_send(
    pid: int,
    modal_hit: _PasteModalHit,
    pre_win_ids: set[int],
    before_header_sum: int,
    before_comp: Rect,
    file_str: str,
    sent_files: list[str],
    *,
    before_green: int = 0,
    before_sheet_sig: bytes | None = None,
    sheet_ocr_cache: dict[tuple[bytes, bool], _PasteModalHit | None] | None = None,
) -> None:
    if modal_hit.action_point is not None:
        click_screen_point(*modal_hit.action_point)
    else:
        press_return()

    rejected: list[_PasteModalHit] = []
    latest_confirm: list[_PasteModalHit] = [modal_hit]

    def _probe_closed() -> bool | None:
        hit, scrim, _, _ = _detect_paste_modal_or_scrim(
            pid,
            pre_win_ids,
            before_header_sum,
            before_comp,
            before_green=before_green,
            before_sheet_sig=before_sheet_sig,
            sheet_ocr_cache=sheet_ocr_cache,
            skip_sheet_probe_on_inline=False,
        )
        if hit is not None:
            if hit.kind == "error":
                rejected.append(hit)
                return True
            latest_confirm[0] = hit
            return None
        if modal_hit.window_id is not None:
            still_open = any(
                w["window_id"] == modal_hit.window_id
                for w in _list_new_modal_windows(
                    pid, find_main_wechat_window(pid)["bounds"], pre_win_ids
                )
            )
            return None if still_open else True
        return None if scrim else True

    closed = poll_until(_probe_closed, timeout=3.0, interval=0.10, sleep_first=True)
    if rejected:
        err_hit = rejected[0]
        _dismiss_modal_hit(err_hit)
        raise FileSendError(
            "file_rejected_by_wechat",
            f"WeChat rejected file {file_str}: {err_hit.error_message}",
            sent_files=list(sent_files),
            failed_file=file_str,
        )
    if not closed:
        _dismiss_modal_hit(latest_confirm[0])
        raise FileSendError(
            "file_send_failed",
            f"WeChat file confirmation dialog remained open after clicking Send for {file_str}.",
            sent_files=list(sent_files),
            failed_file=file_str,
        )

    time.sleep(0.12)
    post_hit, _, _, _ = _detect_paste_modal_or_scrim(
        pid,
        pre_win_ids,
        before_header_sum,
        before_comp,
        before_green=before_green,
        before_sheet_sig=before_sheet_sig,
        sheet_ocr_cache=sheet_ocr_cache,
        skip_sheet_probe_on_inline=False,
    )
    if post_hit is not None and post_hit.kind == "error":
        _dismiss_modal_hit(post_hit)
        raise FileSendError(
            "file_rejected_by_wechat",
            f"WeChat rejected file {file_str}: {post_hit.error_message}",
            sent_files=list(sent_files),
            failed_file=file_str,
        )


def send_files(
    file_paths: list[Path],
    *,
    after_text_send: bool = False,
) -> list[str]:
    """
    Send `1..9` validated local files/images sequentially into the currently open
    WeChat chat via lossless `NSPasteboard` `NSURL` paste, handling both inline
    composer insertion and confirmation/rejection dialogs across Dark/Light Mode,
    English/Chinese UI, and arbitrary window sizes.
    """
    if not file_paths:
        return []

    pid = activate_wechat()
    sent_files: list[str] = []
    prefer_send_button = False

    if after_text_send:
        def _probe_text_drained() -> bool | None:
            s = capture_window(find_main_wechat_window(pid))
            lay = _try_detect_layout(s.image_1x)
            if lay is None or lay.composer_area is None:
                return None
            return (
                True
                if not composer_has_unsent_content(s.image_1x, lay.composer_area)
                else None
            )

        drained = poll_until(_probe_text_drained, timeout=0.80, interval=0.08)
        if not drained:
            drain_snap = capture_window(find_main_wechat_window(pid))
            drain_lay = _try_detect_layout(drain_snap.image_1x)
            if drain_lay is not None and drain_lay.composer_area is not None:
                if composer_has_unsent_content(
                    drain_snap.image_1x, drain_lay.composer_area
                ):
                    send_pt = _locate_active_composer_send_button(
                        drain_snap, drain_lay.composer_area
                    )
                    if send_pt is not None:
                        click_screen_point(*send_pt)
                        prefer_send_button = True
                    else:
                        send_key_with_modifiers(
                            KEY_RETURN, Quartz.kCGEventFlagMaskCommand
                        )
                    drained = poll_until(
                        _probe_text_drained,
                        timeout=1.00,
                        interval=0.08,
                        sleep_first=True,
                    )
                else:
                    drained = True
            if not drained:
                raise FileSendError(
                    "composer_has_draft",
                    "Preceding text message remained unsent in WeChat composer before "
                    "pasting files; aborted to avoid dropping file attachments.",
                    sent_files=[],
                    failed_file=str(file_paths[0]),
                )

    for idx, path in enumerate(file_paths):
        file_str = str(path)
        pre_win_ids = _snapshot_wechat_window_ids(pid)
        needs_inline_cleanup = False
        before_comp: Rect | None = None
        before_green = 0
        arrival_signals: set[str] = set()
        try:
            init_snap = capture_window(find_main_wechat_window(pid))
            init_layout = _try_detect_layout(init_snap.image_1x)
            if init_layout is None or init_layout.composer_area is None:
                raise FileSendError(
                    "composer_not_found",
                    "Could not detect an open WeChat chat composer area on screen",
                    sent_files=list(sent_files),
                    failed_file=file_str,
                )

            in_lx, in_ly = compute_composer_input_point(init_layout.composer_area)
            click_screen_point(*init_snap.to_screen_point(in_lx, in_ly))
            time.sleep(0.08)

            before_snap = capture_window(find_main_wechat_window(pid))
            before_layout = _try_detect_layout(before_snap.image_1x)
            before_comp = (
                before_layout.composer_area
                if before_layout is not None and before_layout.composer_area is not None
                else init_layout.composer_area
            )
            before_header_sum = _sample_header_strip_bg_sum(
                before_snap.image_1x, before_comp
            )
            before_green = _count_send_button_green(before_snap.image_1x, before_comp)
            before_sheet_sig = compute_region_signature(
                before_snap.image_1x,
                _in_window_sheet_zone(
                    before_snap.bounds.width, before_snap.bounds.height, before_comp
                ),
            )
            sheet_ocr_cache: dict[tuple[bytes, bool], _PasteModalHit | None] = {}

            logger.info(
                "Pasting file %d/%d (%s) into WeChat composer",
                idx + 1,
                len(file_paths),
                path.name,
            )

            arrival_modal: _PasteModalHit | None = None

            with preserve_general_pasteboard() as pb:
                if not write_file_urls_to_pasteboard(pb, [path]):
                    raise FileSendError(
                        "file_paste_failed",
                        f"Could not write file URL onto macOS pasteboard: {file_str}",
                        sent_files=list(sent_files),
                        failed_file=file_str,
                    )
                time.sleep(0.06)

                for attempt in range(2):
                    if attempt > 0:
                        ref_snap = capture_window(find_main_wechat_window(pid))
                        ref_lay = _try_detect_layout(ref_snap.image_1x)
                        ref_comp = (
                            ref_lay.composer_area
                            if ref_lay is not None and ref_lay.composer_area is not None
                            else before_comp
                        )
                        hit_pre, scrim_pre, _, _ = _detect_paste_modal_or_scrim(
                            pid,
                            pre_win_ids,
                            before_header_sum,
                            before_comp,
                            before_green=before_green,
                            before_sheet_sig=before_sheet_sig,
                            sheet_ocr_cache=sheet_ocr_cache,
                            cur_snap=ref_snap,
                            cur_layout=ref_lay,
                        )
                        if hit_pre is not None:
                            arrival_modal = hit_pre
                            break
                        if scrim_pre:
                            break
                        sigs_pre = _detect_inline_signals(
                            before_comp, before_green, ref_snap, ref_comp
                        )
                        if sigs_pre:
                            arrival_signals = sigs_pre
                            break
                        rlx, rly = compute_composer_input_point(ref_comp)
                        click_screen_point(*ref_snap.to_screen_point(rlx, rly))
                        time.sleep(0.08)

                    send_key_with_modifiers(KEY_V, Quartz.kCGEventFlagMaskCommand)

                    def _probe_arrival() -> bool | None:
                        nonlocal arrival_modal, arrival_signals
                        hit, scrim, cur_s, cur_l = _detect_paste_modal_or_scrim(
                            pid,
                            pre_win_ids,
                            before_header_sum,
                            before_comp,
                            before_green=before_green,
                            before_sheet_sig=before_sheet_sig,
                            sheet_ocr_cache=sheet_ocr_cache,
                        )
                        if hit is not None:
                            arrival_modal = hit
                            return True
                        if scrim or cur_s is None:
                            return None
                        cur_c = (
                            cur_l.composer_area
                            if cur_l is not None and cur_l.composer_area is not None
                            else before_comp
                        )
                        sigs = _detect_inline_signals(
                            before_comp, before_green, cur_s, cur_c
                        )
                        if sigs:
                            arrival_signals = sigs
                            return True
                        return None

                    arrived = poll_until(
                        _probe_arrival,
                        timeout=1.20 if attempt == 0 else 1.40,
                        interval=0.09,
                        sleep_first=True,
                    )
                    if arrived:
                        break

            if arrival_modal is not None:
                if arrival_modal.kind == "error":
                    _dismiss_modal_hit(arrival_modal)
                    raise FileSendError(
                        "file_rejected_by_wechat",
                        f"WeChat rejected file {file_str}: {arrival_modal.error_message}",
                        sent_files=list(sent_files),
                        failed_file=file_str,
                    )
                _confirm_and_wait_modal_send(
                    pid,
                    arrival_modal,
                    pre_win_ids,
                    before_header_sum,
                    before_comp,
                    file_str,
                    sent_files,
                    before_green=before_green,
                    before_sheet_sig=before_sheet_sig,
                    sheet_ocr_cache=sheet_ocr_cache,
                )
            elif arrival_signals:
                needs_inline_cleanup = True
                delayed_modal: list[_PasteModalHit] = []

                def _inline_cleared(cur_sigs: set[str]) -> bool:
                    return not _has_substantive_inline_signals(
                        cur_sigs, arrival_signals
                    )

                def _probe_inline_sent() -> bool | None:
                    hit, scrim, cur_s, cur_l = _detect_paste_modal_or_scrim(
                        pid,
                        pre_win_ids,
                        before_header_sum,
                        before_comp,
                        before_green=before_green,
                        before_sheet_sig=before_sheet_sig,
                        sheet_ocr_cache=sheet_ocr_cache,
                        skip_sheet_probe_on_inline=False,
                    )
                    if hit is not None:
                        delayed_modal.append(hit)
                        return True
                    if scrim or cur_s is None:
                        return None
                    cur_c = (
                        cur_l.composer_area
                        if cur_l is not None and cur_l.composer_area is not None
                        else before_comp
                    )
                    cur_sigs = _detect_inline_signals(
                        before_comp, before_green, cur_s, cur_c
                    )
                    return True if _inline_cleared(cur_sigs) else None

                sent_inline = False
                if not prefer_send_button:
                    press_return()
                    res1 = poll_until(
                        _probe_inline_sent,
                        timeout=1.20,
                        interval=0.09,
                        sleep_first=True,
                    )
                    if delayed_modal:
                        m_hit = delayed_modal[0]
                        if m_hit.kind == "error":
                            _dismiss_modal_hit(m_hit)
                            raise FileSendError(
                                "file_rejected_by_wechat",
                                f"WeChat rejected file {file_str}: {m_hit.error_message}",
                                sent_files=list(sent_files),
                                failed_file=file_str,
                            )
                        _confirm_and_wait_modal_send(
                            pid,
                            m_hit,
                            pre_win_ids,
                            before_header_sum,
                            before_comp,
                            file_str,
                            sent_files,
                            before_green=before_green,
                            before_sheet_sig=before_sheet_sig,
                            sheet_ocr_cache=sheet_ocr_cache,
                        )
                        sent_inline = True
                    elif res1:
                        sent_inline = True

                if not sent_inline:
                    # Verify attachment is still present before triggering fallback once.
                    chk_hit, chk_scrim, chk_snap, chk_lay = _detect_paste_modal_or_scrim(
                        pid,
                        pre_win_ids,
                        before_header_sum,
                        before_comp,
                        before_green=before_green,
                        before_sheet_sig=before_sheet_sig,
                        sheet_ocr_cache=sheet_ocr_cache,
                        skip_sheet_probe_on_inline=False,
                    )
                    if chk_hit is not None:
                        if chk_hit.kind == "error":
                            _dismiss_modal_hit(chk_hit)
                            raise FileSendError(
                                "file_rejected_by_wechat",
                                f"WeChat rejected file {file_str}: {chk_hit.error_message}",
                                sent_files=list(sent_files),
                                failed_file=file_str,
                            )
                        _confirm_and_wait_modal_send(
                            pid,
                            chk_hit,
                            pre_win_ids,
                            before_header_sum,
                            before_comp,
                            file_str,
                            sent_files,
                            before_green=before_green,
                            before_sheet_sig=before_sheet_sig,
                            sheet_ocr_cache=sheet_ocr_cache,
                        )
                        sent_inline = True
                    elif not chk_scrim and chk_snap is not None:
                        chk_comp = (
                            chk_lay.composer_area
                            if chk_lay is not None and chk_lay.composer_area is not None
                            else before_comp
                        )
                        rem_sigs = _detect_inline_signals(
                            before_comp, before_green, chk_snap, chk_comp
                        )
                        if _inline_cleared(rem_sigs):
                            sent_inline = True
                        else:
                            send_pt = _locate_active_composer_send_button(
                                chk_snap, chk_comp
                            )
                            if send_pt is not None:
                                click_screen_point(*send_pt)
                                prefer_send_button = True
                            else:
                                send_key_with_modifiers(
                                    KEY_RETURN, Quartz.kCGEventFlagMaskCommand
                                )
                            delayed_modal.clear()
                            res2 = poll_until(
                                _probe_inline_sent,
                                timeout=1.60,
                                interval=0.10,
                                sleep_first=True,
                            )
                            if delayed_modal:
                                m_hit2 = delayed_modal[0]
                                if m_hit2.kind == "error":
                                    _dismiss_modal_hit(m_hit2)
                                    raise FileSendError(
                                        "file_rejected_by_wechat",
                                        f"WeChat rejected file {file_str}: {m_hit2.error_message}",
                                        sent_files=list(sent_files),
                                        failed_file=file_str,
                                    )
                                _confirm_and_wait_modal_send(
                                    pid,
                                    m_hit2,
                                    pre_win_ids,
                                    before_header_sum,
                                    before_comp,
                                    file_str,
                                    sent_files,
                                    before_green=before_green,
                                    before_sheet_sig=before_sheet_sig,
                                    sheet_ocr_cache=sheet_ocr_cache,
                                )
                                sent_inline = True
                            elif res2:
                                sent_inline = True

                if not sent_inline:
                    raise FileSendError(
                        "file_send_failed",
                        f"File attachment remained unsent in WeChat composer for {file_str}; "
                        "aborted and cleaned up composer.",
                        sent_files=list(sent_files),
                        failed_file=file_str,
                    )
                needs_inline_cleanup = False
            else:
                raise FileSendError(
                    "file_paste_failed",
                    f"WeChat composer did not accept pasted file {file_str}.",
                    sent_files=list(sent_files),
                    failed_file=file_str,
                )

            sent_files.append(file_str)
            logger.info(
                "Sent file %d/%d: %s", idx + 1, len(file_paths), file_str
            )
            if idx + 1 < len(file_paths):
                time.sleep(0.24)
        except FileSendError:
            if needs_inline_cleanup:
                _cleanup_unsent_inline_file(
                    pid,
                    pre_win_ids,
                    before_comp,
                    before_green,
                    arrival_signals,
                )
            raise
        except Exception as exc:
            if needs_inline_cleanup:
                _cleanup_unsent_inline_file(
                    pid,
                    pre_win_ids,
                    before_comp,
                    before_green,
                    arrival_signals,
                )
            raise FileSendError(
                "unexpected_error",
                str(exc),
                sent_files=list(sent_files),
                failed_file=file_str,
            ) from exc

    return sent_files
