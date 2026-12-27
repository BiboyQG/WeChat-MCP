from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import math
import re
import time
from typing import Any

import AppKit
from PIL import Image

from . import wechat_accessibility as _wx_ax
from .download_chat_media_utils import (
    MediaCandidate,
    _RED_PACKET_OR_TRANSFER_RE,
    _SeenMediaEntry,
    _VIDEO_DURATION_RE,
    _bubble_visual_sig,
    _has_center_video_play_badge,
    _is_other_plain_text_bubble,
    _make_seen_media_entry,
    _same_physical_media_bubble,
    _sample_bubble_surface_stats,
    candidate_matches_query,
    validate_forwarded_addressing_arguments,
)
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
)
from .forwarded_media_utils import (
    OpenedForwardedCardSession,
    cleanup_forwarded_session,
    locate_and_open_outer_forwarded_card,
    locate_target_item_in_popup,
)
from .forwarded_messages_utils import (
    ForwardedItemKind,
    ForwardedSubMessage,
    _POPUP_NON_LINK_FOOTER_RE,
    _POPUP_WECHAT_FILE_FOOTER_RE,
    _clean_card_footer_source,
    _close_owned_popup_window,
    _estimate_card_surface_rgb,
    _raise_window_by_id,
    _text_contrast_against_bg,
    compute_safe_card_click_point,
    detect_forwarded_card,
    has_card_footer_hairline,
    is_standalone_file_metadata_line,
)
from .logging_config import logger
from .operation_monitor import (
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from .reply_to_messages_by_chat_utils import compute_bubble_nudge_px
from .wechat_accessibility import (
    _cluster_and_merge_lines,
    activate_wechat,
    click_screen_point,
    compute_scroll_lines,
    matches_menu_label,
    poll_until,
    post_scroll,
    preserve_general_pasteboard,
    press_escape,
)
from .wechat_input import require_foreground_session, target_window_context
from .wechat_vision import (
    MAIN_WINDOW_TITLES,
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    compute_region_signature,
    compute_row_profile,
    crop_window_snapshot,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_main_wechat_window,
    is_aux_preview_window_title,
    is_chat_history_window_title,
    is_primary_text_box,
    list_all_wechat_cgwindows,
    list_wechat_overlay_windows,
    list_wechat_windows,
    ocr_region,
    signatures_match,
)

MAX_LINK_CONTENT_CHARS = 8000

_COPY_LINK_MENU_LABELS = frozenset(
    {
        "copy link",
        "copy url",
        "copy address",
        "复制链接",
        "複製連結",
        "複製鏈接",
        "复制网址",
        "複製網址",
    }
)
_ASK_AI_ANCHOR_RE = re.compile(
    r"(?:ask\s*a[il1]|问一问|問一問|ai\s*(?:总结|摘要|summary))",
    re.IGNORECASE,
)
_LOADING_PLACEHOLDER_RE = re.compile(
    r"^(?:loading\.{0,3}|正在加载\.{0,3}|加载中\.{0,3}|載入中\.{0,3})$",
    re.IGNORECASE,
)
_EXTRACTED_HTTP_URL_RE = re.compile(r"(https?://[^\s<>\"']+)", re.IGNORECASE)
_BARE_FILE_TITLE_EXT_RE = re.compile(
    r"^[^\s/\\]{1,120}\.(?:pdf|docx?|xlsx?|pptx?|csv|tsv|zip|rar|7z|tar|gz|tgz|md|txt|json|jsonl|ya?ml|xml|py|js|ts|java|cpp|c|h|go|rs|sh|sql|log|apk|dmg|pkg|mp3|wav|m4a|mp4|mov|png|jpe?g|gif|webp|svg|tex|bib|ipynb)$",
    re.IGNORECASE,
)


@dataclass
class ChatLinkError(RuntimeError):
    """Structured error raised while locating or reading a WeChat rich link card."""

    error_code: str
    message: str
    extra: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class ValidatedLinkRequest:
    """Validated parameters for `read_chat_link`."""

    query: str | None
    sender: SenderLabel | None
    occurrence: int
    forwarded_mode: bool
    forwarded_query: str | None
    forwarded_occurrence: int
    sub_index_path: list[int] | None
    include_content: bool
    max_scrolls: int


@dataclass(frozen=True)
class DetectedLinkCard:
    """Validated rich `[Link]` AppMsg card inside the main chat `message_area`."""

    bubble_rect: Rect
    click_point: tuple[float, float]
    sender: SenderLabel
    sender_name: str | None
    link_title: str | None
    link_source: str | None
    matched_text: str


def validate_read_chat_link_arguments(
    *,
    query: str | None = None,
    sender: SenderLabel | None = None,
    occurrence: int = 1,
    forwarded_query: str | None = None,
    forwarded_occurrence: int | None = None,
    sub_index: int | list[int] | None = None,
    include_content: bool = True,
    max_scrolls: int = 2,
) -> ValidatedLinkRequest:
    """Validate and normalize all `read_chat_link` input parameters at the boundary."""
    if query is not None and (not isinstance(query, str) or not query.strip()):
        raise ChatLinkError(
            "invalid_argument",
            "query must be a non-empty string or None",
        )
    if sender is not None and sender not in ("ME", "OTHER", "UNKNOWN"):
        raise ChatLinkError(
            "invalid_argument",
            "sender must be 'ME', 'OTHER', 'UNKNOWN', or None",
        )
    if not isinstance(occurrence, int) or isinstance(occurrence, bool) or occurrence < 1:
        raise ChatLinkError(
            "invalid_argument",
            "occurrence must be a positive integer >= 1",
        )
    if not isinstance(include_content, bool):
        raise ChatLinkError(
            "invalid_argument",
            "include_content must be a boolean",
        )
    if (
        not isinstance(max_scrolls, int)
        or isinstance(max_scrolls, bool)
        or not (0 <= max_scrolls <= 10)
    ):
        raise ChatLinkError(
            "invalid_argument",
            "max_scrolls must be an integer between 0 and 10",
        )
    fwd_mode, cleaned_fq, eff_focc, sub_path = validate_forwarded_addressing_arguments(
        forwarded_query=forwarded_query,
        forwarded_occurrence=forwarded_occurrence,
        sub_index=sub_index,
        error_cls=ChatLinkError,
    )
    return ValidatedLinkRequest(
        query=query.strip() if isinstance(query, str) else None,
        sender=sender,
        occurrence=occurrence,
        forwarded_mode=fwd_mode,
        forwarded_query=cleaned_fq,
        forwarded_occurrence=eff_focc,
        sub_index_path=sub_path,
        include_content=include_content,
        max_scrolls=max_scrolls,
    )


def link_card_matches_query(
    link_title: str | None,
    link_source: str | None,
    matched_text: str | None,
    query: str | None,
) -> bool:
    """Match optional `query` against a rich link card's title, source, and body preview."""
    if query is None:
        return True
    combined = "\n".join(
        part for part in (matched_text or "", link_title or "", link_source or "") if part
    )
    cand = MediaCandidate(
        bubble_rect=Rect(0.0, 0.0, 220.0, 80.0),
        sender="OTHER",
        inferred_type="file",
        matched_text=combined or None,
        filename_hint=link_title,
    )
    return candidate_matches_query(cand, query)


def _non_text_right_thumbnail_density(
    rgb: Image.Image,
    card_rect: Rect,
    raw_inside: list[OCRTextBox],
    surf_rgb: tuple[int, int, int],
) -> tuple[float, int]:
    """
    Measure `(foreground_density, vertical_span_px)` in the right-hand `48x48` AppMsg
    thumbnail slot after clustering and masking out prose lines originating on the left
    (`b.rect.x < card_rect.right - 64`), so wrapped plain-text glyphs or single-line
    trailing inline emojis never masquerade as a `44x44` link thumbnail.
    """
    w, h = rgb.size
    ix0 = max(0, int(card_rect.right) - 58)
    ix1 = min(w, int(card_rect.right) - 8)
    iy0 = max(0, int(card_rect.y) + 10)
    iy1 = min(h, min(int(card_rect.bottom) - 10, int(card_rect.y) + 132))
    if ix1 - ix0 < 12 or iy1 - iy0 < 12:
        return (0.0, 0)

    clustered_inside = (
        _cluster_and_merge_lines(raw_inside, cy_tolerance=6.0, max_gap=14.0)
        if raw_inside
        else []
    )
    prose_masks = [
        (
            int(b.rect.x) - 4,
            int(b.rect.y) - 4,
            int(b.rect.right) + 4,
            int(b.rect.bottom) + 4,
        )
        for b in list(raw_inside) + list(clustered_inside)
        if b.text.strip() and b.rect.x < card_rect.right - 64.0
    ]

    def _masked(sx: int, sy: int) -> bool:
        return any(mx0 <= sx <= mx1 and my0 <= sy <= my1 for mx0, my0, mx1, my1 in prose_masks)

    px = rgb.load()
    if px is None:
        return (0.0, 0)
    sr, sg, sb = surf_rgb
    hits = 0
    tot = 0
    min_hit_y = iy1
    max_hit_y = iy0 - 1
    for sy in range(iy0, iy1, 2):
        for sx in range(ix0, ix1, 2):
            if _masked(sx, sy):
                continue
            r, g, b = px[sx, sy]
            tot += 1
            if abs(r - sr) >= 14 or abs(g - sg) >= 14 or abs(b - sb) >= 14:
                hits += 1
                if sy < min_hit_y:
                    min_hit_y = sy
                if sy > max_hit_y:
                    max_hit_y = sy
    if tot < 12 or hits == 0:
        return (0.0, 0)
    return (hits / tot, max(0, max_hit_y - min_hit_y + 2))


def detect_main_chat_link_card(
    loc: LocatedChatMessage,
    image_1x: Image.Image,
    message_area: Rect,
    raw_boxes: list[OCRTextBox],
    *,
    cg_image: Any = None,
) -> DetectedLinkCard | None:
    """
    Inspect a 2D-segmented `LocatedChatMessage` and return `DetectedLinkCard` iff it
    is a rich `[Link]` AppMsg share card (rejecting plain text, voice transcripts,
    green bubbles, forwarded cards, file cards, red packets, videos, Mini Programs,
    Contact Cards, and Channels).
    """
    rect = loc.bubble_rect
    lines = loc.line_boxes
    if loc.is_voice or not lines or not loc.text.strip():
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    avatar_gutter = min(58, max(40, (int(message_area.width) - 44) // 2))
    lane_w = max(40.0, message_area.width - 2.0 * float(avatar_gutter))
    min_card_w = max(135.0, min(180.0, lane_w * 0.45))
    if not (min_card_w <= rect.width <= 345.0 and 54.0 <= rect.height <= 230.0):
        return None

    raw_inside = [
        b for b in raw_boxes if rect.contains_point(*b.rect.center) and b.text.strip()
    ]
    stats = _sample_bubble_surface_stats(rgb, rect, lines)
    surf_rgb = _estimate_card_surface_rgb(rgb, rect)
    is_warm_card = (
        surf_rgb[0] >= 150 and (surf_rgb[0] - surf_rgb[2]) >= 35 and surf_rgb[1] >= 75
    )
    if (
        stats["border_green_ratio"] >= 0.30
        or stats["green_ratio"] >= 0.25
        or stats["orange_ratio"] >= 0.25
        or (is_warm_card and _RED_PACKET_OR_TRANSFER_RE.search(loc.text))
    ):
        return None

    bg_rgb = estimate_canvas_background(rgb, message_area)
    is_light_canvas = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) >= 540
    same_theme_neutral = (
        stats["light_neutral_ratio"] >= 0.32 and stats["border_light_neutral"] >= 0.22
        if is_light_canvas
        else stats["dark_neutral_ratio"] >= 0.32 and stats["border_dark_neutral"] >= 0.22
    )
    if stats["flat_ratio"] < 0.35 or not same_theme_neutral:
        return None

    if _is_other_plain_text_bubble(rect, lines, bg_rgb, stats):
        return None
    if (
        len(lines) == 1
        and _VIDEO_DURATION_RE.match(lines[0].text.strip())
        and _has_center_video_play_badge(rgb, rect)
    ):
        return None
    if detect_forwarded_card(loc, rgb, message_area, cg_image=cg_image) is not None:
        return None

    icon_split_x = rect.right - 58.0
    left_lines = [
        b
        for b in lines
        if (b.rect.x < icon_split_x or len(b.text.strip()) >= 4) and b.text.strip()
    ] or list(lines)
    if any(
        is_standalone_file_metadata_line(ln.text.strip())
        or _POPUP_WECHAT_FILE_FOOTER_RE.match(ln.text.strip())
        for ln in left_lines[1:]
    ):
        return None

    last_clean = _clean_card_footer_source(left_lines[-1].text) or ""
    if _POPUP_NON_LINK_FOOTER_RE.match(last_clean):
        return None

    has_hairline = len(left_lines) >= 2 and has_card_footer_hairline(
        rgb,
        rect,
        left_lines[-2].rect.bottom,
        left_lines[-1].rect.y,
        cg_image=cg_image,
    )
    if not has_hairline and len(left_lines) == 1:
        single_title = left_lines[0].text.strip()
        if _BARE_FILE_TITLE_EXT_RE.match(single_title):
            return None

    thumb_dens, thumb_span_y = _non_text_right_thumbnail_density(
        rgb, rect, raw_inside or list(lines), surf_rgb
    )
    if not has_hairline and (thumb_dens < 0.05 or thumb_span_y < 24):
        return None

    click_pt = compute_safe_card_click_point(rect, message_area, left_lines[0])
    if click_pt is None:
        return None

    has_footer = has_hairline or (
        len(left_lines) >= 2
        and left_lines[-1].rect.y >= rect.bottom - 34.0
        and len(last_clean) <= 28
        and not is_primary_text_box(
            rgb, left_lines[-1].rect, dark_min_bright=192, light_max_dark=98
        )
    )
    body_boxes = left_lines[:-1] if has_footer else left_lines
    title_boxes = [body_boxes[0]]
    if len(body_boxes) >= 2:
        c0 = _text_contrast_against_bg(rgb, body_boxes[0].rect, surf_rgb)
        c1 = _text_contrast_against_bg(rgb, body_boxes[1].rect, surf_rgb)
        v_gap = body_boxes[1].rect.y - body_boxes[0].rect.bottom
        if v_gap <= max(10.0, body_boxes[0].rect.height * 0.78) and c1 >= max(
            62.0, c0 * 0.78
        ):
            title_boxes.append(body_boxes[1])

    l_title = " ".join(b.text.strip() for b in title_boxes if b.text.strip()).strip() or None
    l_source = last_clean if (has_footer and last_clean) else None
    return DetectedLinkCard(
        bubble_rect=rect,
        click_point=click_pt,
        sender=loc.sender,
        sender_name=loc.sender_name,
        link_title=l_title,
        link_source=l_source,
        matched_text=loc.text,
    )


def _find_more_circle_candidates(
    image_1x: Image.Image,
    *,
    is_docked: bool = False,
) -> list[tuple[float, float]]:
    """
    Detect the `16x16` monochrome circle-with-3-dots `(...)` More button inside the
    active tab capsule of `'WeChat (Window)'` or `Weixin`'s right-side `docked_panel`,
    strictly fencing out right-hand toolbar controls (`Q` Find, Dock/Undock, Pin).
    """
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    min_x = 32 if is_docked else 124
    right_fence = 84 if is_docked else 142
    max_x = min(w - right_fence, w - 16)
    max_y = min(56, h - 12)
    if max_x <= min_x or max_y <= 16:
        return []

    px = rgb.load()
    if px is None:
        return []

    scored: list[tuple[int, int, int]] = []
    for cy in range(16, max_y):
        for cx in range(min_x, max_x):
            bg_l = px[max(0, cx - 11), cy]
            bg_r = px[min(w - 1, cx + 11), cy]
            if max(abs(bg_l[0] - bg_r[0]), abs(bg_l[1] - bg_r[1]), abs(bg_l[2] - bg_r[2])) > 16:
                continue
            br = (bg_l[0] + bg_r[0]) // 2
            bg_g = (bg_l[1] + bg_r[1]) // 2
            bb = (bg_l[2] + bg_r[2]) // 2

            ring_fg = 0
            ring_tot = 0
            chromatic = 0
            for deg in range(0, 360, 15):
                rad = math.radians(deg)
                rx = int(round(cx + 7.4 * math.cos(rad)))
                ry = int(round(cy + 7.4 * math.sin(rad)))
                r, g, b_v = px[rx, ry]
                ring_tot += 1
                if max(abs(r - br), abs(g - bg_g), abs(b_v - bb)) >= 20:
                    ring_fg += 1
                if max(r, g, b_v) - min(r, g, b_v) > 22:
                    chromatic += 1
            if ring_fg < int(ring_tot * 0.68) or chromatic > 2:
                continue

            empty_ok = 0
            empty_tot = 0
            for dy in (-4, -3, 3, 4):
                for dx in (-3, -1, 1, 3):
                    r, g, b_v = px[cx + dx, cy + dy]
                    empty_tot += 1
                    if max(abs(r - br), abs(g - bg_g), abs(b_v - bb)) <= 16:
                        empty_ok += 1
            if empty_ok < int(empty_tot * 0.82):
                continue

            dot_fg = sum(
                1
                for dx in range(-4, 5)
                for dy in (-1, 0, 1)
                if max(
                    abs(px[cx + dx, cy + dy][0] - br),
                    abs(px[cx + dx, cy + dy][1] - bg_g),
                    abs(px[cx + dx, cy + dy][2] - bb),
                )
                >= 20
            )
            if 3 <= dot_fg <= 18:
                scored.append((ring_fg, cx, cy))

    # Prefer right-aligned (...) circles so a monochrome circular favicon on the left
    # of a tab title never precedes the tab-end (...) More button.
    scored.sort(key=lambda item: (item[1] >= int(w * 0.45), item[0], item[1]), reverse=True)
    deduped: list[tuple[float, float]] = []
    for _score, cx, cy in scored:
        pt = (float(cx), float(cy))
        if all(abs(pt[0] - ex[0]) > 8.0 or abs(pt[1] - ex[1]) > 8.0 for ex in deduped):
            deduped.append(pt)
    return deduped[:3]


def _locate_webview_more_candidates(
    web_snap: WindowSnapshot,
    *,
    is_docked: bool = False,
) -> tuple[list[tuple[float, float]], float]:
    """
    Return ordered window-local `(lx, ly)` candidates for the `(...)` More menu button
    in `'WeChat (Window)'` or `Weixin`'s docked split-view panel, plus `toolbar_bottom`.

    Strictly fences all candidates to `lx <= width - 142` (standalone) or
    `lx <= width - 84` (docked, where `Q` Find begins at `width - 71` and `[↗]` Undock
    at `width - 37`) so right-hand window/panel controls are never clicked.
    """
    w = float(web_snap.image_1x.width)
    h = float(web_snap.image_1x.height)
    safe_max_x = max(60.0, w - (84.0 if is_docked else 142.0))
    top_h = min(56.0, max(44.0, h * 0.12))
    top_rect = (
        Rect(0.0, 0.0, w, top_h)
        if is_docked
        else Rect(max(0.0, w * 0.35), 0.0, min(w, w * 0.65), top_h)
    )
    top_boxes = [b for b in ocr_region(web_snap, top_rect) if b.text.strip()]

    candidates: list[tuple[float, float]] = []
    toolbar_bottom = 52.0
    circle_pts = [
        pt
        for pt in _find_more_circle_candidates(web_snap.image_1x, is_docked=is_docked)
        if pt[0] <= safe_max_x
    ]

    ai_min_x = w * 0.25 if is_docked else w * 0.38
    ai_boxes = [
        b
        for b in top_boxes
        if b.rect.x >= ai_min_x
        and b.rect.center[1] <= 64.0
        and _ASK_AI_ANCHOR_RE.search(b.text)
    ]
    ai_box = min(ai_boxes, key=lambda b: b.rect.y) if ai_boxes else None

    if ai_box is not None:
        # Prioritize any detected 16x16 (...) circle immediately left of 'Ask AI'.
        near_ai_circles = [
            pt for pt in circle_pts if (ai_box.rect.x - 96.0) <= pt[0] <= ai_box.rect.x
        ]
        for pt in near_ai_circles:
            candidates.append(pt)
            toolbar_bottom = max(toolbar_bottom, min(88.0, pt[1] + 28.0))
        cy = ai_box.rect.center[1]
        toolbar_bottom = max(toolbar_bottom, min(92.0, ai_box.rect.bottom + 14.0))
        for offset in (36.0, 50.0):
            lx = ai_box.rect.x - offset
            if (28.0 if is_docked else 40.0) <= lx <= safe_max_x:
                candidates.append((lx, cy))

    for circle_pt in circle_pts:
        candidates.append(circle_pt)
        toolbar_bottom = max(toolbar_bottom, min(88.0, circle_pt[1] + 28.0))

    if is_docked:
        for fallback_lx in (w - 106.5, w - 190.0):
            if 32.0 <= fallback_lx <= safe_max_x and 28.0 < h:
                candidates.append((fallback_lx, 27.5))
    else:
        # Safe active-tab right-edge fallbacks (with 'Ask AI' = W - 256; without 'Ask AI' = W - 172)
        for fallback_lx in (w - 256.0, w - 172.0):
            if 80.0 <= fallback_lx <= safe_max_x and 24.0 < h:
                candidates.append((fallback_lx, 24.0))

    deduped: list[tuple[float, float]] = []
    for pt in candidates:
        if pt[0] > safe_max_x:
            continue
        if all(abs(pt[0] - ex[0]) > 8.0 or abs(pt[1] - ex[1]) > 8.0 for ex in deduped):
            deduped.append(pt)
    return (deduped[:4], toolbar_bottom)


def _copy_url_from_webview_toolbar(
    pid: int,
    web_win: dict[str, Any],
    web_snap: WindowSnapshot,
    *,
    is_docked: bool = False,
    pasteboard: Any | None = None,
) -> tuple[str, float]:
    """
    Open the top-bar `(...)` Carbon menu in `'WeChat (Window)'` or docked split-view,
    OCR-verify `'Copy Link'`, copy the full `https?://` URL while preserving the user's
    clipboard, and return `(url, toolbar_bottom)`.
    """
    web_wid = int(web_win["window_id"])
    candidates, toolbar_bottom = _locate_webview_more_candidates(
        web_snap, is_docked=is_docked
    )
    if not candidates:
        raise ChatLinkError(
            "link_url_extract_failed",
            "Could not locate top-bar (...) menu button in WeChat browser window.",
        )

    extracted_url: str | None = None
    with (
        preserve_general_pasteboard(),
        target_window_context(pid, web_wid),
        require_foreground_session(
            pid, reason="webview_copy_link_menu", allow_hid_input=False
        ),
    ):
        _raise_window_by_id(pid, web_win)
        copy_screen_pt: tuple[float, float] | None = None
        for lx, ly in candidates:
            pre_menu_wids = {
                int(w["window_id"])
                for w in list_all_wechat_cgwindows(pid, min_width=40.0, min_height=24.0)
            }
            sx, sy = web_snap.to_screen_point(lx, ly)

            def _find_menu() -> dict[str, Any] | None:
                menus = [
                    w
                    for w in list_all_wechat_cgwindows(
                        pid,
                        min_width=85.0,
                        min_height=56.0,
                        exclude_window_ids=pre_menu_wids,
                    )
                    if int(w.get("layer", 0)) >= 20
                ]
                return menus[0] if menus else None

            click_screen_point(sx, sy)
            menu_win = poll_until(
                _find_menu, timeout=0.55, interval=0.07, sleep_first=True
            )
            if menu_win is None:
                with require_foreground_session(
                    pid, reason="open_webview_more_menu_hid", allow_hid_input=True
                ):
                    click_screen_point(sx, sy)
                menu_win = poll_until(
                    _find_menu, timeout=0.55, interval=0.07, sleep_first=True
                )
            if menu_win is None:
                continue

            menu_snap = capture_window(menu_win)
            raw_boxes = [b for b in ocr_region(menu_snap) if b.text.strip()]
            menu_lines = (
                _cluster_and_merge_lines(raw_boxes, cy_tolerance=6.5, max_gap=24.0)
                if raw_boxes
                else []
            )
            hit_box = next(
                (
                    b
                    for b in (menu_lines + raw_boxes)
                    if matches_menu_label(b.text, _COPY_LINK_MENU_LABELS)
                ),
                None,
            )
            if hit_box is not None:
                copy_screen_pt = menu_snap.rect_to_screen_center(hit_box.rect)
                break
            with require_foreground_session(
                pid, reason="dismiss_non_copy_menu", allow_hid_input=True
            ):
                press_escape()
            time.sleep(0.10)

        if copy_screen_pt is None:
            raise ChatLinkError(
                "link_url_extract_failed",
                "Opened WeChat browser window, but could not find 'Copy Link' in the (...) menu.",
            )

        pb = (
            pasteboard
            if pasteboard is not None
            else AppKit.NSPasteboard.generalPasteboard()
        )
        clear_fn = getattr(pb, "clearContents", None)
        if callable(clear_fn):
            clear_fn()
        before_cc = int(pb.changeCount())
        with require_foreground_session(
            pid, reason="webview_copy_link_click", allow_hid_input=True
        ):
            click_screen_point(*copy_screen_pt)
            copied = poll_until(
                lambda: True if int(pb.changeCount()) != before_cc else None,
                timeout=1.1,
                interval=0.05,
                sleep_first=True,
            )

        if copied:
            for pb_type in (
                "public.utf8-plain-text",
                "public.url",
                "NSStringPboardType",
            ):
                try:
                    val = pb.stringForType_(pb_type)
                except Exception:  # noqa: BLE001
                    val = None
                if isinstance(val, str) and val.strip():
                    m = _EXTRACTED_HTTP_URL_RE.search(val.strip())
                    if m is not None:
                        extracted_url = m.group(1).strip()
                        break

    if not extracted_url:
        raise ChatLinkError(
            "link_url_extract_failed",
            "Clicked 'Copy Link' in WeChat browser menu, but no valid http(s) URL was copied.",
        )
    return (extracted_url, toolbar_bottom)


def _article_lines_match(norm_a: str, norm_b: str) -> bool:
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    min_l = min(len(norm_a), len(norm_b))
    max_l = max(len(norm_a), len(norm_b))
    if min_l >= 8 and (min_l / max_l) >= 0.80:
        return SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.86
    return False


def _merge_scrolled_article_lines(
    accumulated: list[str], frame_lines: list[str]
) -> list[str]:
    """
    Append newly scrolled article lines while deduplicating overlapping viewport rows,
    tolerating minor OCR icon jitter or single-line split differences inside the overlap.
    """
    cleaned = [" ".join(ln.split()) for ln in frame_lines if ln and ln.strip()]
    if not cleaned:
        return accumulated
    if not accumulated:
        return list(cleaned)

    def _norm(s: str) -> str:
        return "".join(s.split()).casefold()

    tail_window = accumulated[-32:]
    head_window = cleaned[:32]
    tail_norms = [_norm(s) for s in tail_window]
    head_norms = [_norm(s) for s in head_window]
    p = len(tail_norms)
    m = len(head_norms)

    # Monotonic contiguous overlap alignment between `tail_norms` suffix and `head_norms`
    # prefix: consecutive matched line pairs may skip at most 2 unmatched lines (`di <= 3`,
    # `dj <= 3`), so a sticky footer or repeated section header at the bottom of `frame_lines`
    # can never jump across new body paragraphs in the middle of the frame.
    neg_inf = -10**9
    match_scores = [[neg_inf] * m for _ in range(p)]
    for i in range(p):
        for j in range(m):
            if not _article_lines_match(tail_norms[i], head_norms[j]):
                continue
            w = 3 if len(tail_norms[i]) >= 10 else 2
            best_prev = 0 if j == 0 else (-2 * j if j <= 2 else neg_inf)
            for pi in range(max(0, i - 3), i):
                for pj in range(max(0, j - 3), j):
                    if match_scores[pi][pj] <= 0:
                        continue
                    if (
                        i - pi == 1
                        and j - pj > 1
                        and any(len(head_norms[k]) >= 6 for k in range(pj + 1, j))
                    ):
                        continue
                    gap_penalty = 3 * max(0, (j - pj - 1)) + max(0, (i - pi - 1))
                    cand_prev = match_scores[pi][pj] - gap_penalty
                    if cand_prev > best_prev:
                        best_prev = cand_prev
            if best_prev > -w:
                match_scores[i][j] = best_prev + w

    best_end_score = 0
    best_cut_h = -1
    for i in range(max(0, p - 5), p):
        for j in range(m):
            sc = match_scores[i][j]
            if sc > best_end_score or (sc == best_end_score and sc > 0 and j > best_cut_h):
                best_end_score = sc
                best_cut_h = j

    if best_end_score >= 3 and best_cut_h >= 0:
        return accumulated + cleaned[best_cut_h + 1 :]

    recent_norms = [n for n in tail_norms[-18:] if len(n) >= 6]
    first_new = 0
    while first_new < m and any(
        _article_lines_match(head_norms[first_new], rn) for rn in recent_norms
    ):
        first_new += 1
    return accumulated + cleaned[first_new:]


def _capture_webview_panel(
    live_win: dict[str, Any],
    *,
    is_docked: bool = False,
    fallback_docked_rect: Rect | None = None,
) -> tuple[WindowSnapshot, Rect | None]:
    """Capture standalone `'WeChat (Window)'` or crop `main_wid` to its `docked_panel`."""
    raw_snap = capture_window(live_win)
    if not is_docked:
        return (raw_snap, None)
    detected_dp: Rect | None = None
    try:
        detected_dp = detect_main_window_layout(raw_snap.image_1x).docked_panel
    except (RuntimeError, ValueError):
        detected_dp = None
    eff_dp = detected_dp or fallback_docked_rect
    if eff_dp is None:
        raise RuntimeError("WeChat docked split-view browser panel is no longer visible.")
    return (crop_window_snapshot(raw_snap, eff_dp), eff_dp)


def _read_webview_article_content(
    pid: int,
    web_wid: int,
    toolbar_bottom: float,
    max_scrolls: int,
    *,
    is_docked: bool = False,
    initial_docked_rect: Rect | None = None,
) -> tuple[str | None, bool, str | None]:
    """
    OCR up to `max_scrolls + 1` screens of rendered article body inside `'WeChat (Window)'`
    or `Weixin`'s docked split-view panel using background routed scrolling; returns
    `(content, truncated, content_error)`.
    """
    try:
        latest_docked_rect: list[Rect | None] = [initial_docked_rect]

        def _get_live_web() -> dict[str, Any] | None:
            return next(
                (w for w in list_wechat_windows(pid) if int(w["window_id"]) == web_wid),
                None,
            )

        def _capture_live(live: dict[str, Any]) -> WindowSnapshot:
            panel_snap, dp_rect = _capture_webview_panel(
                live,
                is_docked=is_docked,
                fallback_docked_rect=latest_docked_rect[0],
            )
            if dp_rect is not None:
                latest_docked_rect[0] = dp_rect
            return panel_snap

        def _extract_body_lines(snap: WindowSnapshot) -> tuple[list[str], Rect, float]:
            w = float(snap.image_1x.width)
            h = float(snap.image_1x.height)
            y0 = min(max(48.0, toolbar_bottom), max(48.0, h - 80.0))
            bottom_bar_inset = 62.0 if h >= 420.0 else 8.0
            body_r = Rect(0.0, y0, w, max(36.0, h - y0 - bottom_bar_inset))
            boxes = [
                b
                for b in ocr_region(snap, body_r)
                if b.text.strip()
                and not (b.rect.x >= w - 18.0 and len(b.text.strip()) <= 2)
            ]
            clustered = (
                _cluster_and_merge_lines(boxes, cy_tolerance=6.5, max_gap=20.0)
                if boxes
                else []
            )
            clustered.sort(key=lambda b: (round(b.rect.y / 6.0), b.rect.x))
            max_bot = max((b.rect.bottom for b in clustered), default=y0)
            lines = [
                b.text.strip()
                for b in clustered
                if b.text.strip() and not _LOADING_PLACEHOLDER_RE.match(b.text.strip())
            ]
            return (lines, body_r, max_bot)

        cached_up = _wx_ax._CACHED_UPWARD_SCROLL_SIGN
        upward_sign = cached_up if cached_up in (1, -1) else 1
        downward_sign = -upward_sign
        polarity_checked = cached_up in (1, -1)

        # Wait briefly for WebView DOM/paint if the article is still loading.
        ready_frame: tuple[WindowSnapshot, list[str], Rect, float] | None = None
        deadline = time.monotonic() + 2.4
        while True:
            live = _get_live_web()
            if live is None:
                return (None, False, "WeChat browser window closed before content could be read.")
            snap = _capture_live(live)
            lines, body_r, max_bot = _extract_body_lines(snap)
            if sum(len(x) for x in lines) >= 24 or len(lines) >= 2 or time.monotonic() >= deadline:
                ready_frame = (snap, lines, body_r, max_bot)
                break
            time.sleep(0.25)

        def _rewind_to_top(cur_snap: WindowSnapshot) -> tuple[WindowSnapshot, bool]:
            nonlocal upward_sign, downward_sign, polarity_checked
            moved_up = False
            for _ in range(6):
                prev_rw_prof = (
                    compute_row_profile(cur_snap.image_1x, body_rect)
                    if not polarity_checked
                    else None
                )
                prev_rw_sig = compute_region_signature(
                    cur_snap.image_1x,
                    body_rect,
                    grid_size=(64, 64),
                    insets=(8, 8, 24, 8),
                )
                rw_units = (
                    compute_scroll_lines(
                        min(180.0, body_rect.height * 0.32), min_lines=3, max_lines=10
                    )
                    if not polarity_checked
                    else 26
                )
                with target_window_context(pid, web_wid):
                    post_scroll(
                        cur_snap.rect_to_screen_center(body_rect),
                        upward_sign * rw_units,
                    )
                time.sleep(0.16)
                live_rw = _get_live_web()
                if live_rw is None:
                    break
                rw_snap = _capture_live(live_rw)
                rw_sig = compute_region_signature(
                    rw_snap.image_1x,
                    body_rect,
                    grid_size=(64, 64),
                    insets=(8, 8, 24, 8),
                )
                if prev_rw_prof is not None:
                    rw_prof = compute_row_profile(rw_snap.image_1x, body_rect)
                    rw_dy = estimate_vertical_shift(
                        prev_rw_prof, rw_prof, max_shift_ratio=0.78
                    )
                    if rw_dy < -4:
                        upward_sign = -upward_sign
                        downward_sign = -upward_sign
                        _wx_ax._CACHED_UPWARD_SCROLL_SIGN = upward_sign
                        polarity_checked = True
                        cur_snap = rw_snap
                        moved_up = True
                        continue
                    if rw_dy > 4:
                        _wx_ax._CACHED_UPWARD_SCROLL_SIGN = upward_sign
                        polarity_checked = True
                cur_snap = rw_snap
                if signatures_match(
                    rw_sig, prev_rw_sig, max_mean_diff=0.5, max_channel_diff=24
                ):
                    break
                moved_up = True
            return (cur_snap, moved_up)

        snap, frame_lines, body_rect, max_bot = ready_frame
        snap, rewound = _rewind_to_top(snap)
        if rewound:
            frame_lines, body_rect, max_bot = _extract_body_lines(snap)

        acc_lines = _merge_scrolled_article_lines([], frame_lines)
        at_page_bottom = max_bot < body_rect.bottom - 64.0 and len(acc_lines) > 0

        for step in range(max_scrolls):
            check_cancelled()
            cur_chars = sum(len(ln) + 1 for ln in acc_lines)
            if cur_chars >= MAX_LINK_CONTENT_CHARS:
                break
            report_progress(
                float(step),
                float(max_scrolls),
                f"Reading rendered link article ({cur_chars} chars, page {step + 1})...",
            )
            prev_prof = compute_row_profile(snap.image_1x, body_rect)
            prev_sig = compute_region_signature(
                snap.image_1x,
                body_rect,
                grid_size=(64, 64),
                insets=(8, 8, 24, 8),
            )
            step_px = max(180.0, body_rect.height * 0.68)
            step_units = compute_scroll_lines(step_px, min_lines=4, max_lines=72)
            with target_window_context(pid, web_wid):
                post_scroll(
                    snap.rect_to_screen_center(body_rect),
                    downward_sign * step_units,
                )
            time.sleep(0.24)
            live = _get_live_web()
            if live is None:
                break
            next_snap = _capture_live(live)
            next_prof = compute_row_profile(next_snap.image_1x, body_rect)
            shift_dy = estimate_vertical_shift(
                prev_prof, next_prof, max_shift_ratio=0.78
            )
            next_sig = compute_region_signature(
                next_snap.image_1x,
                body_rect,
                grid_size=(64, 64),
                insets=(8, 8, 24, 8),
            )
            stationary = signatures_match(next_sig, prev_sig) or (
                abs(shift_dy) <= 3
                and signatures_match(
                    next_sig, prev_sig, max_mean_diff=0.8, max_channel_diff=28
                )
            )
            if not polarity_checked and shift_dy < -4:
                _wx_ax._CACHED_UPWARD_SCROLL_SIGN = upward_sign
                polarity_checked = True
            elif not polarity_checked and shift_dy > 4:
                upward_sign = -upward_sign
                downward_sign = -upward_sign
                _wx_ax._CACHED_UPWARD_SCROLL_SIGN = upward_sign
                polarity_checked = True
                snap, _ = _rewind_to_top(next_snap)
                top_lines, body_rect, max_bot = _extract_body_lines(snap)
                acc_lines = _merge_scrolled_article_lines([], top_lines)
                prev_prof = compute_row_profile(snap.image_1x, body_rect)
                prev_sig = compute_region_signature(
                    snap.image_1x,
                    body_rect,
                    grid_size=(64, 64),
                    insets=(8, 8, 24, 8),
                )
                with target_window_context(pid, web_wid):
                    post_scroll(
                        snap.rect_to_screen_center(body_rect),
                        downward_sign * step_units,
                    )
                time.sleep(0.24)
                live_retry = _get_live_web()
                if live_retry is None:
                    break
                next_snap = _capture_live(live_retry)
                next_prof = compute_row_profile(next_snap.image_1x, body_rect)
                shift_dy = estimate_vertical_shift(
                    prev_prof, next_prof, max_shift_ratio=0.78
                )
                next_sig = compute_region_signature(
                    next_snap.image_1x,
                    body_rect,
                    grid_size=(64, 64),
                    insets=(8, 8, 24, 8),
                )
                stationary = signatures_match(next_sig, prev_sig) or (
                    abs(shift_dy) <= 3
                    and signatures_match(
                        next_sig, prev_sig, max_mean_diff=0.8, max_channel_diff=28
                    )
                )
            elif (
                not polarity_checked
                and step == 0
                and stationary
                and max_bot >= body_rect.bottom - 64.0
            ):
                polarity_checked = True
                with target_window_context(pid, web_wid):
                    post_scroll(
                        next_snap.rect_to_screen_center(body_rect),
                        -downward_sign * step_units,
                    )
                time.sleep(0.24)
                live2 = _get_live_web()
                if live2 is not None:
                    alt_snap = _capture_live(live2)
                    alt_prof = compute_row_profile(alt_snap.image_1x, body_rect)
                    alt_dy = estimate_vertical_shift(
                        prev_prof, alt_prof, max_shift_ratio=0.78
                    )
                    alt_sig = compute_region_signature(
                        alt_snap.image_1x,
                        body_rect,
                        grid_size=(64, 64),
                        insets=(8, 8, 24, 8),
                    )
                    if alt_dy < -4 or (
                        alt_dy <= 0 and not signatures_match(alt_sig, prev_sig)
                    ):
                        downward_sign = -downward_sign
                        upward_sign = -downward_sign
                        _wx_ax._CACHED_UPWARD_SCROLL_SIGN = upward_sign
                        next_snap = alt_snap
                        stationary = False
                    elif alt_dy > 4:
                        _wx_ax._CACHED_UPWARD_SCROLL_SIGN = upward_sign
                        with target_window_context(pid, web_wid):
                            post_scroll(
                                alt_snap.rect_to_screen_center(body_rect),
                                downward_sign * step_units,
                            )
                        time.sleep(0.18)

            if stationary:
                at_page_bottom = True
                break

            at_page_bottom = False
            snap = next_snap
            frame_lines, body_rect, max_bot = _extract_body_lines(snap)
            acc_lines = _merge_scrolled_article_lines(acc_lines, frame_lines)

        joined = "\n".join(acc_lines).strip()
        if not joined:
            return (None, False, "No readable text found in rendered WeChat browser page.")
        if len(joined) > MAX_LINK_CONTENT_CHARS:
            return (joined[:MAX_LINK_CONTENT_CHARS].rstrip(), True, None)
        return (joined, not at_page_bottom, None)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Non-fatal error reading WeChat link content: %s", exc)
        return (None, False, str(exc))


def extract_link_from_webview(
    pid: int,
    main_wid: int,
    host_wid: int,
    host_snap: WindowSnapshot,
    click_local_pt: tuple[float, float],
    excluded_wids: set[int],
    *,
    include_content: bool,
    max_scrolls: int,
    pasteboard: Any | None = None,
) -> tuple[str, str | None, bool, str | None]:
    """
    Click a rich `[Link]` card in `host_snap` to open `'WeChat (Window)'`, extract its
    full `https?://` URL, optionally read rendered body text, and close any owned browser
    window while keeping the user's frontmost application restored.
    """
    before_wins = list_wechat_windows(pid)
    before_wids = {int(w["window_id"]) for w in before_wins}
    pre_overlay_ids = {
        int(w["window_id"])
        for w in list_all_wechat_cgwindows(pid, min_width=40.0, min_height=24.0)
    }
    pre_preview_sigs: dict[int, tuple[bytes, bytes, int]] = {}
    for z_idx, bw in enumerate(before_wins):
        bwid = int(bw["window_id"])
        if bwid not in excluded_wids and is_aux_preview_window_title(bw["title"]):
            try:
                bs = capture_window(bw)
                full_s = compute_region_signature(
                    bs.image_1x,
                    Rect(0.0, 0.0, float(bs.image_1x.width), float(bs.image_1x.height)),
                    grid_size=(32, 32),
                )
                top_s = compute_region_signature(
                    bs.image_1x,
                    Rect(
                        0.0,
                        0.0,
                        float(bs.image_1x.width),
                        min(56.0, float(bs.image_1x.height)),
                    ),
                    grid_size=(48, 12),
                    insets=(4, 2, 4, 2),
                )
                pre_preview_sigs[bwid] = (full_s, top_s, z_idx)
            except Exception:  # noqa: BLE001
                pre_preview_sigs[bwid] = (b"", b"", z_idx)

    pre_docked_rect: Rect | None = None
    pre_docked_full_sig = b""
    pre_docked_top_sig = b""
    pre_main_win = next(
        (w for w in before_wins if int(w["window_id"]) == main_wid),
        None,
    )
    if pre_main_win is not None:
        try:
            pre_ms = (
                host_snap
                if int(host_wid) == int(main_wid)
                else capture_window(pre_main_win)
            )
            pre_lay = detect_main_window_layout(pre_ms.image_1x)
            pre_docked_rect = pre_lay.docked_panel
            if pre_docked_rect is not None:
                pre_docked_full_sig = compute_region_signature(
                    pre_ms.image_1x,
                    pre_docked_rect,
                    grid_size=(32, 32),
                )
                pre_docked_top_sig = compute_region_signature(
                    pre_ms.image_1x,
                    Rect(
                        pre_docked_rect.x,
                        pre_docked_rect.y,
                        pre_docked_rect.width,
                        min(56.0, pre_docked_rect.height),
                    ),
                    grid_size=(48, 12),
                    insets=(4, 2, 4, 2),
                )
        except Exception:  # noqa: BLE001
            pre_docked_rect = None

    web_win: dict[str, Any] | None = None
    web_owned = False
    is_docked = False
    docked_rect: Rect | None = None
    click_sx, click_sy = host_snap.to_screen_point(*click_local_pt)
    click_t0 = time.monotonic()

    try:
        with require_foreground_session(
            pid,
            reason="open_link_webview",
            allow_hid_input=False,
            activate_on_enter=False,
        ):
            with target_window_context(pid, host_wid):
                click_screen_point(click_sx, click_sy)

            def _probe_webview() -> tuple[dict[str, Any], bool, bool, Rect | None] | None:
                cur_wins = list_wechat_windows(pid)
                for idx_w, w in enumerate(cur_wins):
                    wid = int(w["window_id"])
                    if wid in excluded_wids:
                        continue
                    if wid not in before_wids:
                        if is_aux_preview_window_title(w["title"]) or (
                            not is_chat_history_window_title(w["title"])
                            and w["title"] not in MAIN_WINDOW_TITLES
                            and w["bounds"].width >= 340.0
                            and w["bounds"].height >= 280.0
                        ):
                            return (w, True, False, None)
                    elif wid in pre_preview_sigs:
                        old_s, old_top_s, old_z = pre_preview_sigs[wid]
                        ws = capture_window(w)
                        new_s = compute_region_signature(
                            ws.image_1x,
                            Rect(
                                0.0,
                                0.0,
                                float(ws.image_1x.width),
                                float(ws.image_1x.height),
                            ),
                            grid_size=(32, 32),
                        )
                        new_top_s = compute_region_signature(
                            ws.image_1x,
                            Rect(
                                0.0,
                                0.0,
                                float(ws.image_1x.width),
                                min(56.0, float(ws.image_1x.height)),
                            ),
                            grid_size=(48, 12),
                            insets=(4, 2, 4, 2),
                        )
                        sig_changed = (
                            not old_s
                            or not signatures_match(
                                new_s, old_s, max_mean_diff=0.5, max_channel_diff=24
                            )
                            or not signatures_match(
                                new_top_s,
                                old_top_s,
                                max_mean_diff=0.35,
                                max_channel_diff=14,
                            )
                        )
                        raised_front = (
                            old_z > 0
                            and idx_w == 0
                            and (time.monotonic() - click_t0) >= 0.45
                        )
                        if sig_changed or raised_front:
                            return (w, False, False, None)

                cur_main = next(
                    (w for w in cur_wins if int(w["window_id"]) == main_wid),
                    None,
                )
                if cur_main is not None and (
                    pre_docked_rect is not None or cur_main["bounds"].width >= 800.0
                ):
                    try:
                        ms = capture_window(cur_main)
                        mlay = detect_main_window_layout(ms.image_1x)
                    except Exception:  # noqa: BLE001
                        mlay = None
                    if mlay is not None and mlay.docked_panel is not None:
                        dp = mlay.docked_panel
                        if pre_docked_rect is None:
                            return (cur_main, False, True, dp)
                        new_dp_sig = compute_region_signature(
                            ms.image_1x,
                            dp,
                            grid_size=(32, 32),
                        )
                        new_dp_top_sig = compute_region_signature(
                            ms.image_1x,
                            Rect(
                                dp.x,
                                dp.y,
                                dp.width,
                                min(56.0, dp.height),
                            ),
                            grid_size=(48, 12),
                            insets=(4, 2, 4, 2),
                        )
                        dp_changed = (
                            not pre_docked_full_sig
                            or not signatures_match(
                                new_dp_sig,
                                pre_docked_full_sig,
                                max_mean_diff=0.5,
                                max_channel_diff=24,
                            )
                            or not signatures_match(
                                new_dp_top_sig,
                                pre_docked_top_sig,
                                max_mean_diff=0.35,
                                max_channel_diff=14,
                            )
                        )
                        if dp_changed:
                            return (cur_main, False, True, dp)
                return None

            opened = poll_until(
                _probe_webview, timeout=1.3, interval=0.10, sleep_first=True
            )
            if opened is None:
                with (
                    require_foreground_session(
                        pid,
                        reason="open_link_webview_retry",
                        allow_hid_input=False,
                        activate_on_enter=True,
                    ),
                    target_window_context(pid, host_wid),
                ):
                    click_screen_point(click_sx, click_sy)
                opened = poll_until(
                    _probe_webview, timeout=2.2, interval=0.10, sleep_first=True
                )
            if opened is None:
                raise ChatLinkError(
                    "link_open_failed",
                    "Timed out waiting for WeChat built-in browser window ('WeChat (Window)') to open.",
                )
            web_win, web_owned, is_docked, docked_rect = opened

            # Wait up to ~1.5s for the active tab capsule & (...) button to render cleanly.
            web_snap, cur_dp = _capture_webview_panel(
                web_win,
                is_docked=is_docked,
                fallback_docked_rect=docked_rect,
            )
            if cur_dp is not None:
                docked_rect = cur_dp
            for _ in range(9):
                if _find_more_circle_candidates(
                    web_snap.image_1x, is_docked=is_docked
                ):
                    time.sleep(0.10)
                    live_ready = next(
                        (
                            w
                            for w in list_wechat_windows(pid)
                            if int(w["window_id"]) == int(web_win["window_id"])
                        ),
                        None,
                    )
                    if live_ready is not None:
                        web_win = live_ready
                        web_snap, cur_dp = _capture_webview_panel(
                            web_win,
                            is_docked=is_docked,
                            fallback_docked_rect=docked_rect,
                        )
                        if cur_dp is not None:
                            docked_rect = cur_dp
                    break
                time.sleep(0.15)
                live_w = next(
                    (
                        w
                        for w in list_wechat_windows(pid)
                        if int(w["window_id"]) == int(web_win["window_id"])
                    ),
                    None,
                )
                if live_w is None:
                    break
                web_win = live_w
                web_snap, cur_dp = _capture_webview_panel(
                    web_win,
                    is_docked=is_docked,
                    fallback_docked_rect=docked_rect,
                )
                if cur_dp is not None:
                    docked_rect = cur_dp

            url, toolbar_bottom = _copy_url_from_webview_toolbar(
                pid,
                web_win,
                web_snap,
                is_docked=is_docked,
                pasteboard=pasteboard,
            )

        # Outer passive lease exited -> user's frontmost app is restored during multi-scroll OCR!
        content: str | None = None
        content_truncated = False
        content_error: str | None = None
        if include_content:
            content, content_truncated, content_error = _read_webview_article_content(
                pid,
                int(web_win["window_id"]),
                toolbar_bottom,
                max_scrolls,
                is_docked=is_docked,
                initial_docked_rect=docked_rect,
            )
        return (url, content, content_truncated, content_error)
    finally:
        with uninterruptible_cleanup():
            try:
                cur_excl = pre_overlay_ids | (
                    {int(web_win["window_id"])} if web_win is not None else set()
                )
                lingering_menus = [
                    w
                    for w in list_wechat_overlay_windows(
                        pid,
                        min_width=40.0,
                        min_height=24.0,
                        include_aux_layer0=False,
                        exclude_window_ids=cur_excl,
                    )
                    if int(w.get("layer", 0)) >= 20
                ]
                if lingering_menus:
                    win_ctx = (
                        target_window_context(pid, int(web_win["window_id"]))
                        if web_win is not None
                        else nullcontext()
                    )
                    with (
                        win_ctx,
                        require_foreground_session(
                            pid,
                            reason="dismiss_lingering_webview_menu",
                            allow_hid_input=True,
                        ),
                    ):
                        press_escape()
                    time.sleep(0.10)
            except Exception:  # noqa: BLE001
                pass
            if (
                web_win is not None
                and web_owned
                and not is_docked
                and int(web_win["window_id"]) != int(main_wid)
            ):
                try:
                    with require_foreground_session(
                        pid,
                        reason="close_link_webview",
                        allow_hid_input=False,
                        activate_on_enter=False,
                    ):
                        _close_owned_popup_window(
                            pid,
                            int(web_win["window_id"]),
                            main_wid,
                            web_win,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Best-effort close of WeChat browser window failed: %s", exc)


def _read_forwarded_chat_link(
    resolved_chat: str,
    req: ValidatedLinkRequest,
    *,
    pasteboard: Any | None = None,
) -> dict[str, Any]:
    """Locate a rich `[Link]` card inside a forwarded `Chat History` popup (`depth <= 2`) and read it."""
    session: OpenedForwardedCardSession | None = None

    def _on_wrong_kind(idx_1: int, sub: ForwardedSubMessage) -> None:
        eff_k: ForwardedItemKind | str = sub.kind or (
            "forwarded" if sub.is_forwarded else "text"
        )
        hint = (
            " Call `download_chat_media` to save forwarded images or files."
            if eff_k in ("file", "image")
            else ""
        )
        raise ChatLinkError(
            "not_a_link",
            f"Forwarded sub-item #{idx_1} has kind={eff_k!r} and is not a rich link card.{hint}",
            extra={"sub_index": idx_1, "kind": eff_k},
        )

    try:
        session, initial_psnap = locate_and_open_outer_forwarded_card(
            sender=req.sender,
            forwarded_query=req.forwarded_query,
            forwarded_occurrence=req.forwarded_occurrence,
            error_cls=ChatLinkError,
        )
        located = locate_target_item_in_popup(
            session,
            initial_psnap,
            sub_index_path=req.sub_index_path,
            accept_predicate=lambda sub: sub.kind == "link",
            query=req.query,
            occurrence=req.occurrence,
            not_found_code="link_not_found",
            wrong_kind_handler=_on_wrong_kind,
            error_cls=ChatLinkError,
        )

        sub_m = located.sub_message
        popup_wid = int(located.popup_win["window_id"])
        psnap = located.popup_snap
        content_area = located.content_area
        card_rect = located.raw_entry.item_rect or Rect(
            content_area.x + 70.0,
            located.raw_entry.body_y0,
            242.0,
            max(54.0, located.raw_entry.body_y1 - located.raw_entry.body_y0),
        )
        click_pt = (
            card_rect.x + min(76.0, max(18.0, (card_rect.width - 56.0) * 0.42)),
            card_rect.y + max(14.0, min(card_rect.height - 14.0, card_rect.height * 0.42)),
        )
        excluded_wids = {session.main_wid} | {
            int(pw["window_id"]) for pw, _, _ in session.popup_stack
        }
        url, content, truncated, content_err = extract_link_from_webview(
            session.pid,
            session.main_wid,
            popup_wid,
            psnap,
            click_pt,
            excluded_wids,
            include_content=req.include_content,
            max_scrolls=req.max_scrolls,
            pasteboard=pasteboard,
        )

        out_sub_idx: int | list[int] = (
            located.index_path[0]
            if len(located.index_path) == 1
            else list(located.index_path)
        )
        payload: dict[str, Any] = {
            "ok": True,
            "chat_name": resolved_chat,
            "url": url,
            "link_title": sub_m.link_title,
            "link_source": sub_m.link_source,
            "sender": session.outer_sender,
            "matched_text": sub_m.text or None,
            "content": content,
            "content_truncated": truncated,
            "forwarded_title": located.leaf_title,
            "sub_index": out_sub_idx,
            "sub_sender": sub_m.sender,
            "sub_time": sub_m.time,
        }
        if session.outer_sender == "OTHER" and session.outer_sender_name:
            payload["sender_name"] = session.outer_sender_name
        if content_err is not None:
            payload["content_error"] = content_err
        return payload
    finally:
        cleanup_forwarded_session(session)


def _read_main_chat_link(
    resolved_chat: str,
    req: ValidatedLinkRequest,
    *,
    pasteboard: Any | None = None,
) -> dict[str, Any]:
    """Scan main chat newest-to-oldest for the `occurrence`-th matching rich `[Link]` card and read it."""
    pid = activate_wechat()
    snapshot, message_area, upward_sign = scroll_to_bottom(pid)
    initial_wid = snapshot.window_id
    initial_bounds = snapshot.bounds
    initial_bottom_sig = _message_area_signature(snapshot.image_1x, message_area)
    step_px = max(18.0, _compute_upward_step_px(message_area))
    max_history_scrolls = max(28, min(56, int(round(9600.0 / step_px))))

    scrolls = 0
    zero_shift_scrolls = 0
    last_scroll_stationary = False
    viewport_moved = False
    at_top = False
    at_bottom = True
    matched_cards = 0
    seen_physical: list[_SeenMediaEntry] = []

    try:
        while True:
            check_cancelled()
            can_scroll_more = (not at_top) and (scrolls < max_history_scrolls)
            report_progress(
                float(scrolls),
                float(max_history_scrolls),
                f"Scanning chat history for link card ({scrolls} screens scrolled)...",
            )
            bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
            boxes = ocr_region(snapshot, message_area) if bubbles else []
            located = fuse_bubbles_and_ocr_located(
                bubbles,
                boxes,
                message_area,
                drop_top_clipped=False,
                drop_bottom_clipped=viewport_moved,
                image_1x=snapshot.image_1x,
                cg_image=snapshot.cg_image,
            )

            frame_links: list[DetectedLinkCard] = []
            for loc in located:
                det = detect_main_chat_link_card(
                    loc,
                    snapshot.image_1x,
                    message_area,
                    boxes,
                    cg_image=snapshot.cg_image,
                )
                if det is not None:
                    frame_links.append(det)

            skipped_top_clipped = False
            for det in reversed(frame_links):
                if (
                    can_scroll_more
                    and det.bubble_rect.y <= message_area.y + 4.0
                    and det.bubble_rect.bottom < message_area.bottom - 12.0
                    and det.bubble_rect.height < message_area.height * 0.78
                ):
                    skipped_top_clipped = True
                    continue

                synth_cand = MediaCandidate(
                    bubble_rect=det.bubble_rect,
                    sender=det.sender,
                    inferred_type="file",
                    matched_text=det.matched_text,
                    filename_hint=det.link_title,
                    sender_name=det.sender_name,
                )
                cand_entry = _make_seen_media_entry(
                    snapshot.image_1x, message_area, synth_cand
                )
                if any(
                    _same_physical_media_bubble(
                        cand_entry,
                        entry,
                        message_area,
                        stationary_frame=last_scroll_stationary,
                    )
                    for entry in seen_physical
                ):
                    continue
                seen_physical.append(cand_entry)

                if req.sender is not None and det.sender != req.sender:
                    continue
                if not link_card_matches_query(
                    det.link_title, det.link_source, det.matched_text, req.query
                ):
                    continue

                matched_cards += 1
                if matched_cards < req.occurrence:
                    continue

                nudge_px = compute_bubble_nudge_px(
                    det.bubble_rect,
                    message_area,
                    at_top=at_top,
                    at_bottom=at_bottom,
                )
                target_det = det
                if abs(nudge_px) >= 4.0:
                    prev_prof = compute_row_profile(snapshot.image_1x, message_area)
                    prev_nudge_sig = _message_area_signature(
                        snapshot.image_1x, message_area
                    )
                    nudge_units = compute_scroll_lines(
                        abs(nudge_px), min_lines=1, max_lines=24
                    )
                    nudge_sign = upward_sign if nudge_px > 0 else -upward_sign
                    with target_window_context(pid, snapshot.window_id):
                        post_scroll(
                            snapshot.rect_to_screen_center(message_area),
                            nudge_sign * nudge_units,
                        )
                    time.sleep(0.22)
                    next_snap = capture_window(find_main_wechat_window(pid))
                    next_nudge_sig = _message_area_signature(
                        next_snap.image_1x, message_area
                    )
                    if not signatures_match(next_nudge_sig, prev_nudge_sig):
                        viewport_moved = True
                        at_bottom = False
                        next_prof = compute_row_profile(next_snap.image_1x, message_area)
                        measured_dy = float(
                            estimate_vertical_shift(
                                prev_prof, next_prof, max_shift_ratio=0.72
                            )
                        )
                        est_dy = measured_dy if abs(measured_dy) >= 2.0 else nudge_px
                        expected_cy = det.bubble_rect.center[1] + est_dy
                        max_dist = max(
                            48.0, det.bubble_rect.height * 0.85 + abs(nudge_px) * 0.65
                        )
                        snapshot = next_snap
                        nbubbles = detect_message_bubbles(snapshot.image_1x, message_area)
                        nboxes = ocr_region(snapshot, message_area) if nbubbles else []
                        nloc = fuse_bubbles_and_ocr_located(
                            nbubbles,
                            nboxes,
                            message_area,
                            image_1x=snapshot.image_1x,
                            cg_image=snapshot.cg_image,
                        )
                        best_det: DetectedLinkCard | None = None
                        best_d = max_dist
                        for nl in nloc:
                            nd = detect_main_chat_link_card(
                                nl,
                                snapshot.image_1x,
                                message_area,
                                nboxes,
                                cg_image=snapshot.cg_image,
                            )
                            if (
                                nd is not None
                                and (req.sender is None or nd.sender == req.sender)
                                and (
                                    det.sender == "UNKNOWN"
                                    or nd.sender in (det.sender, "UNKNOWN")
                                )
                                and link_card_matches_query(
                                    nd.link_title,
                                    nd.link_source,
                                    nd.matched_text,
                                    req.query,
                                )
                            ):
                                d = abs(nd.bubble_rect.center[1] - expected_cy)
                                if d <= best_d:
                                    best_d = d
                                    best_det = nd
                        if best_det is not None:
                            target_det = best_det
                        elif abs(measured_dy) >= 2.0:
                            shifted_rect = Rect(
                                det.bubble_rect.x,
                                det.bubble_rect.y + measured_dy,
                                det.bubble_rect.width,
                                det.bubble_rect.height,
                            )
                            shifted_pt = (
                                det.click_point[0],
                                min(
                                    message_area.bottom - 10.0,
                                    max(
                                        message_area.y + 10.0,
                                        det.click_point[1] + measured_dy,
                                    ),
                                ),
                            )
                            target_det = DetectedLinkCard(
                                bubble_rect=shifted_rect,
                                click_point=shifted_pt,
                                sender=det.sender,
                                sender_name=det.sender_name,
                                link_title=det.link_title,
                                link_source=det.link_source,
                                matched_text=det.matched_text,
                            )

                url, content, truncated, content_err = extract_link_from_webview(
                    pid,
                    snapshot.window_id,
                    snapshot.window_id,
                    snapshot,
                    target_det.click_point,
                    {snapshot.window_id},
                    include_content=req.include_content,
                    max_scrolls=req.max_scrolls,
                    pasteboard=pasteboard,
                )
                payload: dict[str, Any] = {
                    "ok": True,
                    "chat_name": resolved_chat,
                    "url": url,
                    "link_title": target_det.link_title,
                    "link_source": target_det.link_source,
                    "sender": target_det.sender,
                    "matched_text": target_det.matched_text,
                    "content": content,
                    "content_truncated": truncated,
                }
                if target_det.sender == "OTHER" and target_det.sender_name:
                    payload["sender_name"] = target_det.sender_name
                if content_err is not None:
                    payload["content_error"] = content_err
                return payload

            if at_top or scrolls >= max_history_scrolls:
                break

            prev_prof = compute_row_profile(snapshot.image_1x, message_area)
            prev_sig = _message_area_signature(snapshot.image_1x, message_area)
            step_units = _compute_upward_step_units(message_area)
            with target_window_context(pid, snapshot.window_id):
                post_scroll(
                    snapshot.rect_to_screen_center(message_area),
                    upward_sign * step_units,
                )
            scrolls += 1
            time.sleep(0.22)

            next_snap = capture_window(find_main_wechat_window(pid))
            if next_snap.image_1x.size != snapshot.image_1x.size:
                new_layout = detect_main_window_layout(next_snap.image_1x)
                if new_layout.message_area is not None:
                    message_area = new_layout.message_area
                    step_px = max(18.0, _compute_upward_step_px(message_area))

            next_prof = compute_row_profile(next_snap.image_1x, message_area)
            shift_dy = estimate_vertical_shift(
                prev_prof, next_prof, max_shift_ratio=0.72
            )
            next_sig = _message_area_signature(next_snap.image_1x, message_area)
            if shift_dy <= 0:
                if signatures_match(next_sig, prev_sig):
                    last_scroll_stationary = True
                    snapshot = next_snap
                    at_top = True
                    if not skipped_top_clipped:
                        break
                else:
                    micro_dy: int | None = None
                    if frame_links:
                        probe_r = min(
                            (fl.bubble_rect for fl in frame_links),
                            key=lambda r: (r.y <= message_area.y + 4.0, r.bottom),
                        )
                        old_lsig = _bubble_visual_sig(snapshot.image_1x, probe_r)
                        for m_dy in range(0, 17):
                            sh_r = Rect(
                                probe_r.x,
                                probe_r.y + float(m_dy),
                                probe_r.width,
                                probe_r.height,
                            )
                            if sh_r.bottom <= message_area.bottom + 4.0 and signatures_match(
                                _bubble_visual_sig(next_snap.image_1x, sh_r),
                                old_lsig,
                                max_mean_diff=1.2,
                                max_channel_diff=18,
                            ):
                                micro_dy = m_dy
                                break
                    snapshot = next_snap
                    if micro_dy is not None:
                        last_scroll_stationary = micro_dy == 0
                        if micro_dy > 0:
                            viewport_moved = True
                            at_bottom = False
                            for entry in seen_physical:
                                entry.y_top += float(micro_dy)
                                entry.y_bot += float(micro_dy)
                        zero_shift_scrolls += 1
                        if zero_shift_scrolls >= 3:
                            at_top = True
                            if not skipped_top_clipped:
                                break
                    else:
                        last_scroll_stationary = False
                        viewport_moved = True
                        at_bottom = False
                        for entry in seen_physical:
                            entry.y_top += step_px
                            entry.y_bot += step_px
                        zero_shift_scrolls += 1
                        if zero_shift_scrolls >= 8:
                            at_top = True
                            if not skipped_top_clipped:
                                break
            else:
                last_scroll_stationary = False
                zero_shift_scrolls = 0
                viewport_moved = True
                at_bottom = False
                eff_dy = float(shift_dy)
                for entry in seen_physical:
                    entry.y_top += eff_dy
                    entry.y_bot += eff_dy
                snapshot = next_snap

        q_desc = f" matching {req.query!r}" if req.query else ""
        s_desc = f" from {req.sender}" if req.sender else ""
        raise ChatLinkError(
            "link_not_found",
            f"Could not find rich link card{q_desc}{s_desc} (occurrence={req.occurrence}) in recent chat history.",
        )
    finally:
        with uninterruptible_cleanup():
            if viewport_moved or scrolls > 0:
                try:
                    cur_win = find_main_wechat_window(pid)
                    cur_snap = capture_window(cur_win)
                    cur_ma = message_area
                    try:
                        refreshed = detect_main_window_layout(cur_snap.image_1x)
                        if refreshed.message_area is not None:
                            cur_ma = refreshed.message_area
                    except (RuntimeError, ValueError):
                        pass
                    target_sig = (
                        initial_bottom_sig
                        if abs(cur_ma.width - message_area.width) <= 4.0
                        else None
                    )
                    with target_window_context(pid, int(cur_win["window_id"])):
                        _scroll_down_until_bottom(
                            pid,
                            cur_snap,
                            cur_ma,
                            -upward_sign,
                            max_rounds=max(18, scrolls + 4),
                            min_confirm_rounds=2,
                            target_bottom_sig=target_sig,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Best-effort bottom viewport restore failed after read_chat_link (wid=%s): %s",
                        initial_wid,
                        exc,
                    )
            _wx_ax.invalidate_main_window_cache()


def read_chat_link_from_open_chat(
    resolved_chat: str,
    req: ValidatedLinkRequest,
    *,
    pasteboard: Any | None = None,
) -> dict[str, Any]:
    """Dispatch `read_chat_link` to main-chat or forwarded-bundle (`depth <= 2`) link extraction."""
    if req.forwarded_mode:
        return _read_forwarded_chat_link(resolved_chat, req, pasteboard=pasteboard)
    return _read_main_chat_link(resolved_chat, req, pasteboard=pasteboard)
