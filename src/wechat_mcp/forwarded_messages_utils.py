from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import math
import os
import re
import time
from typing import TYPE_CHECKING, Any, Callable, Literal, Sequence

from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    kAXCloseButtonAttribute,
    kAXMainAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXRaiseAction,
    kAXSizeAttribute,
    kAXTitleAttribute,
    kAXWindowsAttribute,
)
from PIL import Image
import Quartz

from . import wechat_accessibility as _wx_ax
from .logging_config import logger
from .operation_monitor import (
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from .wechat_errors import find_wechat_operation_error
from .wechat_input import (
    is_in_foreground_lease,
    is_live_wechat_pid,
    is_routed_backend_available,
    passive_click_context,
    require_foreground_session,
    target_window_context,
)
from .wechat_accessibility import (
    KEY_W,
    _cluster_and_merge_lines,
    _join_adjacent_text,
    ax_get,
    axvalue_to_point,
    axvalue_to_size,
    click_screen_point,
    compute_scroll_lines,
    count_wechat_green_in_rect,
    invalidate_main_window_cache,
    poll_until,
    post_scroll,
    press_escape,
    send_key_with_modifiers,
)
from .wechat_vision import (
    EXCLUDED_MAIN_WINDOW_TITLES,
    MAIN_WINDOW_TITLES,
    OCRTextBox,
    Rect,
    URL_CANDIDATE_RE,
    WindowSnapshot,
    _OCR_CONFUSION_PAIRS,
    _find_horizontal_divider,
    capture_window,
    cgimage_to_pil,
    compute_region_signature,
    compute_row_profile,
    estimate_vertical_shift,
    is_chat_history_window_title,
    is_primary_text_box,
    list_wechat_windows,
    max_region_brightness,
    max_vertical_shift_for_profile,
    min_region_channel,
    ocr_region,
    profile_vertical_pad,
    signatures_match,
)

if TYPE_CHECKING:
    from .fetch_messages_by_chat_utils import LocatedChatMessage

MAX_FORWARDED_MESSAGES = 100
MAX_FORWARDED_SCROLLS = 25
MAX_FORWARDED_DEPTH = 1
NON_TEXT_MEDIA_PLACEHOLDER = "[Image / non-text media]"

_CARD_FOOTER_LABELS = frozenset({"chat history", "聊天记录", "聊天記錄"})
_CARD_FOOTER_NARROW_PREFIXES = ("chat hist", "聊天记", "聊天記")

_CARD_TITLE_RE = re.compile(
    r"^(?:"
    r"(?:Group\s+)?Chat\s+History(?:\s+for\s+.+)?(?:…|\.{2,3})?"
    r"|(?:.+的)?聊天[记記][录錄](?:…|\.{2,3})?"
    r")$",
    re.IGNORECASE,
)
_CARD_TITLE_NARROW_ELIDED_RE = re.compile(
    r"^(?:"
    r"(?:Group\s+Chat(?:\s+H[A-Za-z]*)?|(?:Group\s+)?Chat\s+Hist(?:ory)?(?:\s+for(?:\s+.*)?)?)(?:…|\.{2,3})"
    r"|(?:.+的)(?:聊(?:天(?:[记記])?)?)?(?:…|\.{2,3})"
    r")$",
    re.IGNORECASE,
)

ForwardedItemKind = Literal["file", "link", "image", "forwarded"]

_POPUP_FILE_SIZE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])(?P<num>\d+(?:[.,]\d{1,2})?)\s*(?P<unit>TB|GB|MB|KB|B|[KMGT])(?=$|[\s·•|/)\]）-]|Not|Downloaded|Downloading|Paused|Expired|Cleared|未|已|下|文|电|手|WeChat|Weixin|微信)",
)
_POPUP_FILE_SIZE_ANYCASE_RE = re.compile(
    r"(?:^|[\s·•|(\[（:])(?<![A-Za-z0-9_.\-])(?P<num>\d+(?:[.,]\d{1,2})?)\s*(?P<unit>TB|GB|MB|KB|B)(?=$|[\s·•|/)\]）-])",
    re.IGNORECASE,
)
_POPUP_EXPIRED_STATUS_RE = re.compile(
    r"(?:file\s+expired|expired|file\s+cleared|cleared|文件已过期|已过期|文件已被清理|已被清理|已清理)",
    re.IGNORECASE,
)
_POPUP_NOT_DL_STATUS_RE = re.compile(
    r"(?:not\s+downloaded|未下载|未下載)",
    re.IGNORECASE,
)
_POPUP_DOWNLOADING_STATUS_RE = re.compile(
    r"(?:downloading|paused|下载中|下載中|已暂停|已暫停|\b\d{1,3}\s*%|\d+(?:[.,]\d{1,2})?\s*(?:TB|GB|MB|KB|B|[KMGT])?\s*/\s*\d+(?:[.,]\d{1,2})?\s*(?:TB|GB|MB|KB|B|[KMGT]))",
    re.IGNORECASE,
)
_POPUP_DOWNLOADED_STATUS_RE = re.compile(
    r"(?:(?<!not\s)downloaded|saved\s+as|已下载|已下載|已另存|电脑端已接收|手机端已接收)",
    re.IGNORECASE,
)
_POPUP_PROGRESS_TOTAL_SIZE_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-])\d+(?:[.,]\d{1,2})?\s*(?:TB|GB|MB|KB|B|[KMGT])?\s*/\s*(?P<num>\d+(?:[.,]\d{1,2})?)\s*(?P<unit>TB|GB|MB|KB|B|[KMGT])(?=$|[\s·•|/)\]）-])",
    re.IGNORECASE,
)
_POPUP_META_STRIP_RE = re.compile(
    r"(?:"
    r"\d+(?:[.,]\d{1,2})?\s*(?:TB|GB|MB|KB|B|[KMGT])?\s*/\s*\d+(?:[.,]\d{1,2})?\s*(?:TB|GB|MB|KB|B|[KMGT])"
    r"|\d+(?:[.,]\d{1,2})?\s*(?:TB|GB|MB|KB|B|[KMGT])"
    r"|\b\d{1,3}\s*%"
    r"|file\s+size|文件大小"
    r"|not\s+downloaded|downloaded|downloading|paused|saved\s+as|file\s+expired|expired|file\s+cleared|cleared"
    r"|未下载|未下載|已下载|已下載|下载中|下載中|已暂停|已暫停|已另存|文件已过期|已过期|文件已被清理|已被清理|已清理|电脑端已接收|手机端已接收"
    r"|微信电脑版|电脑版|wechat|weixin"
    r"|[\s·•|/:：()\[\]（）\-~]+"
    r"|(?:^[0OQo©®•·eE9]+)"
    r")",
    re.IGNORECASE,
)
_POPUP_NON_LINK_FOOTER_RE = re.compile(
    r"^(?:mini\s+program|official\s+account|contact\s+card|channels|moments|location"
    r"|小程序|公众号|个人名片|名片|视频号|朋友圈|位置)$",
    re.IGNORECASE,
)
_POPUP_RED_PACKET_RE = re.compile(
    r"(?:red\s+packet|\btransfer\b|微信红包|红包|微信转账|转账)",
    re.IGNORECASE,
)
_POPUP_FOOTER_ICON_NOISE_RE = re.compile(
    r"^(?:[0OQo©®•·eE◎◈◇◆□■]+\s+)+"
)
_POPUP_WECHAT_FILE_FOOTER_RE = re.compile(
    r"^(?:[0OQo©®•·eE9●]+\s*)?(?:微信电脑版|电脑版|WeChat|Weixin)$",
    re.IGNORECASE,
)
_POPUP_FILENAME_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")


def is_standalone_file_metadata_line(line: str | None) -> bool:
    """
    Return True ONLY when `line` consists purely of file-card size / progress / status /
    footer tokens (rejecting conversational prose like `'显存还剩 16G'` or `'支持 128K 上下文'`).
    """
    if not line or not line.strip():
        return False
    cleaned = line.strip()
    if _POPUP_WECHAT_FILE_FOOTER_RE.match(cleaned):
        return False
    sz_label, _ = parse_wechat_size_to_bytes(cleaned)
    st_label = parse_wechat_file_status(cleaned, has_size=False)
    if sz_label is None and st_label is None:
        return False
    residual = _POPUP_META_STRIP_RE.sub("", cleaned).strip()
    return len(residual) == 0


def parse_wechat_size_to_bytes(text: str | None) -> tuple[str | None, int | None]:
    """
    Extract a WeChat file-card size string (e.g. `'23.5K'`, `'583.8M'`, `'1.2 GB'`)
    and convert it to approximate binary bytes (`1K = 1024`, `1M = 1024**2`).
    """
    if not text:
        return (None, None)
    cleaned = text.strip()
    m = _POPUP_PROGRESS_TOTAL_SIZE_RE.search(cleaned)
    if m is None:
        m = _POPUP_FILE_SIZE_TOKEN_RE.search(cleaned)
    if m is None:
        m = _POPUP_FILE_SIZE_ANYCASE_RE.search(cleaned)
    if m is None:
        return (None, None)
    num_raw = m.group("num").replace(",", ".")
    unit_raw = m.group("unit").upper()
    try:
        val = float(num_raw)
    except ValueError:
        return (None, None)
    if not math.isfinite(val) or val < 0.0:
        return (None, None)
    mult_map = {
        "B": 1,
        "K": 1024,
        "KB": 1024,
        "M": 1024**2,
        "MB": 1024**2,
        "G": 1024**3,
        "GB": 1024**3,
        "T": 1024**4,
        "TB": 1024**4,
    }
    mult = mult_map.get(unit_raw)
    if mult is None:
        return (None, None)
    size_label = f"{m.group('num')}{m.group('unit')}"
    return (size_label, int(round(val * mult)))


def parse_wechat_file_status(text: str | None, *, has_size: bool = False) -> str | None:
    """Classify a file card metadata line into `'expired' | 'not_downloaded' | 'downloading' | 'downloaded'`."""
    if not text:
        return "downloaded" if has_size else None
    if _POPUP_EXPIRED_STATUS_RE.search(text):
        return "expired"
    if _POPUP_NOT_DL_STATUS_RE.search(text):
        return "not_downloaded"
    if _POPUP_DOWNLOADING_STATUS_RE.search(text):
        return "downloading"
    if _POPUP_DOWNLOADED_STATUS_RE.search(text) or has_size:
        return "downloaded"
    return None


def _clean_card_footer_source(raw: str) -> str | None:
    cleaned = " ".join(raw.strip().split())
    cleaned = _POPUP_FOOTER_ICON_NOISE_RE.sub("", cleaned).strip()
    return cleaned or None

_PREVIEW_COLON_LINE_RE = re.compile(r"^[^:：\n]{1,32}[:：]")

_POPUP_TIME_CORE_PATTERN = (
    r"(?:"
    r"(?:"
    r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}(?:[-/.]\d{2,4})?"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,\s*\d{4})?)"
    r"\s+"
    r"|(?:Yesterday|Today|Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday"
    r"|Mon|Tue|Wed|Thu|Fri|Sat|Sun"
    r"|(?:\d{2,4}年)?\d{1,2}月\d{1,2}日|今天|昨天|前天|(?:星期|周)[一二三四五六日天])\s*"
    r")"
    r"(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?"
    r"\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AP]M)?"
    r"|(?:(?:\d{4}[-/.])?\d{1,2}[-/.](?:3[01]|[12]\d|0?[1-9]))"
    r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:\s?[AP]M)?"
    r"|(?:(?:上午|下午|凌晨|早上|清晨|中午|傍晚|晚上)\s*)?"
    r"\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AP]M)?"
    r")"
)

_POPUP_TIME_RE = re.compile(rf"^{_POPUP_TIME_CORE_PATTERN}$", re.IGNORECASE)
_POPUP_FUSED_HEADER_RE = re.compile(
    rf"^(?P<sender>.+?)\s+(?P<time>{_POPUP_TIME_CORE_PATTERN})$",
    re.IGNORECASE,
)
_GLUED_NUMERIC_TS_RE = re.compile(
    r"^(?P<date>(?:\d{4}[-/.])?\d{1,2}[-/.](?:3[01]|[12]\d|0?[1-9]))"
    r"(?P<time>(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:\s?[AP]M)?)$",
    re.IGNORECASE,
)


def _normalize_popup_timestamp(raw_ts: str) -> str:
    cleaned = " ".join(raw_ts.strip().split())
    m = _GLUED_NUMERIC_TS_RE.match(cleaned)
    if m is not None:
        return f"{m.group('date')} {m.group('time')}"
    cleaned = re.sub(r"^([A-Za-z]+)(\d{1,2}:\d{2})", r"\1 \2", cleaned)
    return cleaned

_POPUP_DATE_BANNER_RE = re.compile(
    r"^[-─—~\s]*(?:"
    r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:\s*[~～\-—至]\s*(?:\d{4}[-/.])?\d{1,2}[-/.]\d{1,2})?"
    r"|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}(?:\s*[~～\-—]\s*\d{1,2}[-/.]\d{1,2}(?:[-/.]\d{2,4})?)?"
    r"|(?:\d{2,4}年)?\d{1,2}月\d{1,2}日(?:\s*[~～\-—至]\s*(?:\d{2,4}年)?\d{1,2}月\d{1,2}日)?"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,\s*\d{4})?"
    r"(?:\s*[~～\-—]\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:,\s*\d{4})?)?"
    r"|(?:Today|Yesterday|今天|昨天|前天)"
    r")[-─—~\s]*$",
    re.IGNORECASE,
)


@dataclass
class ForwardedSubMessage:
    """Single chronological entry parsed inside a forwarded `Chat History` viewer."""

    sender: str
    time: str | None
    text: str
    is_forwarded: bool = False
    kind: ForwardedItemKind | None = None
    index: int | None = None
    file_name: str | None = None
    file_size: str | None = None
    file_status: str | None = None
    link_title: str | None = None
    link_source: str | None = None
    forwarded_title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sender": self.sender,
            "time": self.time,
            "text": self.text,
        }
        eff_kind: ForwardedItemKind | None = self.kind or (
            "forwarded" if self.is_forwarded else None
        )
        if self.index is not None and eff_kind is not None:
            payload["index"] = self.index
        if eff_kind is not None:
            payload["kind"] = eff_kind
        if self.is_forwarded or eff_kind == "forwarded":
            payload["is_forwarded"] = True
            if self.forwarded_title:
                payload["forwarded_title"] = self.forwarded_title
        elif eff_kind == "file":
            if self.file_name:
                payload["file_name"] = self.file_name
            if self.file_size:
                payload["file_size"] = self.file_size
            if self.file_status:
                payload["file_status"] = self.file_status
        elif eff_kind == "link":
            if self.link_title:
                payload["link_title"] = self.link_title
            if self.link_source:
                payload["link_source"] = self.link_source
        return payload


@dataclass(frozen=True)
class DetectedForwardedCard:
    """Validated forwarded `Chat History` card inside the main chat `message_area`."""

    title: str
    title_line_count: int
    bubble_rect: Rect
    click_point: tuple[float, float]


@dataclass(frozen=True)
class ForwardedExpansionResult:
    """Outcome of opening and reading a single forwarded `Chat History` card."""

    title: str
    messages: list[ForwardedSubMessage]
    truncated: bool
    error: str | None = None


@dataclass
class _PopupRawEntry:
    sender: str
    time: str | None
    header_y: float
    body_y0: float
    body_y1: float
    body_lines: list[OCRTextBox]
    is_closed: bool
    has_media_pixels: bool = False
    is_forwarded: bool = False
    text: str = ""
    kind: ForwardedItemKind | None = None
    item_rect: Rect | None = None
    file_name: str | None = None
    file_size: str | None = None
    file_status: str | None = None
    link_title: str | None = None
    link_source: str | None = None
    forwarded_title: str | None = None

    def to_sub_message(self) -> ForwardedSubMessage:
        return ForwardedSubMessage(
            sender=self.sender,
            time=self.time,
            text=self.text,
            is_forwarded=self.is_forwarded,
            kind=self.kind or ("forwarded" if self.is_forwarded else None),
            file_name=self.file_name,
            file_size=self.file_size,
            file_status=self.file_status,
            link_title=self.link_title,
            link_source=self.link_source,
            forwarded_title=self.forwarded_title,
        )


def _text_contrast_against_bg(
    image_1x: Image.Image, rect: Rect, bg_rgb: tuple[int, int, int]
) -> float:
    bg_lum = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) / 3.0
    if bg_lum >= 140.0:
        return max(0.0, bg_lum - float(min_region_channel(image_1x, rect)))
    return max(0.0, float(max_region_brightness(image_1x, rect)) - bg_lum)


def _estimate_card_surface_rgb(
    image_1x: Image.Image, card_rect: Rect
) -> tuple[int, int, int]:
    w, h = image_1x.size
    clamped = card_rect.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x) + 4)
    x1 = min(w - 1, max(x0, int(clamped.right) - 5))
    y0 = max(0, int(clamped.y) + 6)
    y1 = min(h, max(y0 + 1, int(clamped.bottom) - 6))
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return (44, 44, 46)

    sample_xs = sorted({x0, min(x1, x0 + 2), max(x0, x1 - 2), x1})
    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    step_y = max(2, (y1 - y0) // 24)
    for sy in range(y0, y1, step_y):
        for sx in sample_xs:
            r, g, b = px[sx, sy]
            rs.append(r)
            gs.append(g)
            bs.append(b)
    if not rs:
        r, g, b = px[min(w - 1, x0), min(h - 1, y0)]
        return (r, g, b)
    rs.sort()
    gs.sort()
    bs.sort()
    mid = len(rs) // 2
    return (rs[mid], gs[mid], bs[mid])


def _scan_hairline_crop(crop_rgb: Image.Image, max_band_rows: int = 3) -> tuple[bool, list[tuple[int, int, int, float]]]:
    span_w, n_rows = crop_rgb.size
    if span_w < 20 or n_rows < 3:
        return False, []
    raw = crop_rgb.tobytes()
    stride = span_w * 3

    row_medians_r: list[int] = []
    row_medians_g: list[int] = []
    row_medians_b: list[int] = []
    sample_step = max(1, span_w // 32)
    for ry in range(n_rows):
        roff = ry * stride
        rr: list[int] = []
        gg: list[int] = []
        bb: list[int] = []
        for rx in range(0, span_w, sample_step):
            off = roff + rx * 3
            rr.append(raw[off])
            gg.append(raw[off + 1])
            bb.append(raw[off + 2])
        rr.sort()
        gg.sort()
        bb.sort()
        m = len(rr) // 2
        row_medians_r.append(rr[m])
        row_medians_g.append(gg[m])
        row_medians_b.append(bb[m])

    sr = sorted(row_medians_r)[n_rows // 2]
    sg = sorted(row_medians_g)[n_rows // 2]
    sb = sorted(row_medians_b)[n_rows // 2]

    line_rows: list[int] = []
    clean_bg_rows = 0
    diag: list[tuple[int, int, int, float]] = []
    for ry in range(n_rows):
        roff = ry * stride
        pos_active = 0
        neg_active = 0
        signed_sum_d = 0.0
        abs_sum_d = 0.0
        for rx in range(span_w):
            off = roff + rx * 3
            r, g, b = raw[off], raw[off + 1], raw[off + 2]
            chroma = max(r, g, b) - min(r, g, b)
            sd = ((r - sr) + (g - sg) + (b - sb)) / 3.0
            signed_sum_d += sd
            abs_sum_d += abs(sd)
            if chroma <= 20:
                if sd >= 0.9:
                    pos_active += 1
                elif sd <= -0.9:
                    neg_active += 1
        abs_mean_d = abs_sum_d / span_w
        signed_mean = signed_sum_d / span_w
        net_mean_d = abs(signed_mean)
        dom_active = pos_active if signed_mean >= 0.0 else neg_active
        opp_active = neg_active if signed_mean >= 0.0 else pos_active
        diag.append((row_medians_r[ry], row_medians_g[ry], row_medians_b[ry], round(signed_mean, 2)))
        if abs_mean_d < 0.85:
            clean_bg_rows += 1
        if (
            (dom_active / span_w) >= 0.65
            and (opp_active / span_w) <= 0.10
            and 0.85 <= net_mean_d <= 52.0
        ):
            line_rows.append(ry)

    if not line_rows or clean_bg_rows == 0:
        return False, diag

    run_len = 1
    for idx in range(1, len(line_rows)):
        if line_rows[idx] == line_rows[idx - 1] + 1:
            run_len += 1
        else:
            if 1 <= run_len <= max_band_rows:
                return True, diag
            run_len = 1
    return (1 <= run_len <= max_band_rows), diag


def has_card_footer_hairline(
    image_1x: Image.Image,
    card_rect: Rect,
    preview_bottom: float,
    footer_top: float,
    *,
    cg_image: Any = None,
) -> bool:
    """
    Verify the subtle 0.5..1pt neutral-gray horizontal divider between the preview
    lines and the bottom-left `'Chat History'` / `'聊天记录'` footer badge across
    both Dark Mode and Light Mode (checking 1x first and native 2x `cg_image` strip if needed).
    """
    w, h = image_1x.size
    clamped = card_rect.clamp(float(w), float(h))
    inset = min(12, max(6, int(clamped.width * 0.08)))
    x0 = max(0, int(clamped.x) + inset)
    x1 = min(w, int(clamped.right) - inset)
    y0 = max(0, int(math.floor(preview_bottom)) - 1)
    y1 = min(h, int(math.ceil(footer_top)) + 2)
    span_w = x1 - x0
    if span_w < 20 or y1 - y0 < 3:
        return False

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    ok_1x, diag_1x = _scan_hairline_crop(rgb.crop((x0, y0, x1, y1)), max_band_rows=3)
    if ok_1x:
        return True

    if cg_image is not None and w > 0 and h > 0:
        try:
            cg_w = int(Quartz.CGImageGetWidth(cg_image))
            cg_h = int(Quartz.CGImageGetHeight(cg_image))
            sx = cg_w / float(w)
            sy = cg_h / float(h)
            if sx > 1.2 and sy > 1.2:
                from .wechat_vision import crop_cgimage

                sub_cg = crop_cgimage(
                    cg_image,
                    round(x0 * sx),
                    round(y0 * sy),
                    max(1, round((x1 - x0) * sx)),
                    max(1, round((y1 - y0) * sy)),
                )
                if sub_cg is not None:
                    pil_2x = cgimage_to_pil(sub_cg)
                    rgb_2x = pil_2x if pil_2x.mode == "RGB" else pil_2x.convert("RGB")
                    ok_2x, diag_2x = _scan_hairline_crop(
                        rgb_2x, max_band_rows=max(4, int(round(3 * sy)))
                    )
                    if ok_2x:
                        return True
                    logger.debug("2x hairline scan rows: %s", diag_2x)
        except Exception as exc:
            logger.debug("2x hairline crop fallback error: %s", exc)

    logger.debug("1x hairline scan rows: %s", diag_1x)
    return False


def compute_safe_card_click_point(
    bubble_rect: Rect,
    message_area: Rect,
    title_box: OCRTextBox | None = None,
) -> tuple[float, float] | None:
    """
    Compute a window-local `(lx, ly)` inside the upper non-URL region of `bubble_rect`
    clamped strictly inside `message_area` (requiring >=36pt visible height).
    """
    vx0 = max(bubble_rect.x, message_area.x + 6.0)
    vy0 = max(bubble_rect.y, message_area.y + 6.0)
    vx1 = min(bubble_rect.right, message_area.right - 16.0)
    vy1 = min(bubble_rect.bottom, message_area.bottom - 6.0)
    vw = vx1 - vx0
    vh = vy1 - vy0
    if vw < 28.0 or vh < 36.0:
        return None

    if title_box is not None and vy0 <= title_box.rect.center[1] <= vy1 - 16.0:
        tx = title_box.rect.x + min(36.0, title_box.rect.width * 0.45)
        lx = min(max(vx0 + 10.0, tx), max(vx0 + 10.0, vx1 - 10.0))
        ly = min(
            max(vy0 + 8.0, title_box.rect.center[1]),
            max(vy0 + 8.0, min(vy1 - 16.0, vy0 + min(38.0, vh * 0.45))),
        )
        return (lx, ly)

    lx = vx0 + min(max(14.0, vw * 0.38), max(14.0, vw - 12.0))
    ly = vy0 + min(22.0, max(10.0, vh * 0.30))
    return (lx, ly)


def _join_wrapped_card_title_lines(left: str, right: str) -> str:
    left_s = left.strip()
    right_s = right.strip()
    if not left_s or not right_s:
        return left_s or right_s
    if (
        left_s[-1].isascii()
        and left_s[-1].isalnum()
        and (
            right_s[0].isascii()
            or left_s.casefold().endswith(" for")
            or not right_s.startswith(("的", "聊天"))
        )
    ):
        return f"{left_s} {right_s}"
    return _join_adjacent_text(
        left_s,
        right_s,
        4.0 if left_s[-1].isascii() and right_s[0].isascii() else 0.0,
    )


def _match_card_title_prefix(
    content_lines: tuple[OCRTextBox, ...],
    image_1x: Image.Image,
    surf_rgb: tuple[int, int, int],
    allow_narrow_elision: bool,
) -> tuple[str, int, float] | None:
    """
    Try joining the top `1..3` lines (leaving `>=1` preview line) into a valid
    `'Chat History...'` / `'...的聊天记录'` card title; return `(title, k, title_contrast)`.
    """
    if len(content_lines) < 2:
        return None
    first = content_lines[0]
    c0 = _text_contrast_against_bg(image_1x, first.rect, surf_rgb)
    if c0 < 70.0 and not is_primary_text_box(
        image_1x, first.rect, dark_min_bright=160, light_max_dark=135
    ):
        return None

    max_k = min(3, len(content_lines) - 1)
    acc_text = first.text.strip()
    prev_box = first
    best_hit: tuple[str, int, float] | None = None

    for k in range(1, max_k + 1):
        if k > 1:
            cur = content_lines[k - 1]
            v_gap = cur.rect.y - prev_box.rect.bottom
            if v_gap > max(11.0, prev_box.rect.height * 0.85):
                break
            ck = _text_contrast_against_bg(image_1x, cur.rect, surf_rgb)
            if ck < max(65.0, c0 * 0.76, c0 - 32.0):
                break
            cur_txt = cur.text.strip()
            if (
                _PREVIEW_COLON_LINE_RE.match(cur_txt)
                and not URL_CANDIDATE_RE.match(cur_txt)
                and not cur_txt.endswith(("聊天记录", "聊天記錄"))
            ):
                break
            acc_text = _join_wrapped_card_title_lines(acc_text, cur_txt)
            prev_box = cur

        candidate = " ".join(acc_text.split())
        if _CARD_TITLE_RE.match(candidate) or (
            allow_narrow_elision and _CARD_TITLE_NARROW_ELIDED_RE.match(candidate)
        ):
            best_hit = (candidate, k, c0)

    return best_hit


def detect_forwarded_card(
    msg: LocatedChatMessage,
    image_1x: Image.Image,
    message_area: Rect,
    *,
    cg_image: Any = None,
) -> DetectedForwardedCard | None:
    """
    Inspect a 2D-segmented `LocatedChatMessage` and return `DetectedForwardedCard`
    iff it passes all visual + OCR structural checks for a WeChat forwarded
    `Chat History` / `聊天记录` card (zero false positives on user-typed text).
    """
    rect = msg.bubble_rect
    lines = msg.line_boxes
    has_footer_hint = bool(
        lines
        and any(
            tok in lines[-1].text.casefold()
            for tok in ("chat hist", "聊天记", "聊天記")
        )
    )
    if len(lines) < 3 or rect.height < 62.0:
        if has_footer_hint:
            logger.debug(
                "Forwarded card candidate rejected: lines=%d rect=%s",
                len(lines),
                rect,
            )
        return None

    avatar_gutter = min(58, max(40, (int(message_area.width) - 44) // 2))
    lane_w = max(40.0, message_area.width - 2.0 * float(avatar_gutter))
    min_card_w = max(36.0, min(175.0, lane_w * 0.68))
    if not (min_card_w <= rect.width <= 345.0):
        if has_footer_hint:
            logger.debug(
                "Forwarded card candidate rejected by width: rect=%s min_card_w=%.1f lane_w=%.1f",
                rect,
                min_card_w,
                lane_w,
            )
        return None

    green_hits, green_total = count_wechat_green_in_rect(image_1x, rect)
    if green_total > 0 and (green_hits / green_total) >= 0.08:
        if has_footer_hint:
            logger.debug(
                "Forwarded card candidate rejected by green ratio: %d/%d",
                green_hits,
                green_total,
            )
        return None

    footer = lines[-1]
    footer_raw = " ".join(footer.text.strip().split())
    footer_fold = footer_raw.casefold()
    footer_stripped_elision = footer_fold.rstrip(".…").strip()
    is_valid_footer = footer_fold in _CARD_FOOTER_LABELS or (
        lane_w < 130.0
        and any(
            footer_stripped_elision.startswith(pfx)
            for pfx in _CARD_FOOTER_NARROW_PREFIXES
        )
    )
    if not is_valid_footer:
        return None

    if not (
        rect.x - 48.0 <= footer.rect.x <= rect.x + 36.0
        and footer.rect.width <= 132.0
        and footer.rect.height <= 24.0
        and (rect.bottom - footer.rect.bottom) <= 26.0
    ):
        logger.debug(
            "Forwarded card candidate rejected by footer geometry: footer_rect=%s bubble_rect=%s",
            footer.rect,
            rect,
        )
        return None

    preview_last = lines[-2]
    if (footer.rect.y - preview_last.rect.bottom) < 3.0:
        logger.debug(
            "Forwarded card candidate rejected by preview-footer gap: preview_bot=%.1f footer_y=%.1f",
            preview_last.rect.bottom,
            footer.rect.y,
        )
        return None

    surf_rgb = _estimate_card_surface_rgb(image_1x, rect)
    allow_elision = lane_w < 155.0
    title_hit = _match_card_title_prefix(
        lines[:-1], image_1x, surf_rgb, allow_narrow_elision=allow_elision
    )
    if title_hit is None:
        logger.debug(
            "Forwarded card candidate rejected by title match: first_line=%r surf_rgb=%s",
            lines[0].text,
            surf_rgb,
        )
        return None
    title_str, title_k, title_contrast = title_hit

    # At least one non-empty preview line must exist between title and footer.
    preview_lines = lines[title_k:-1]
    if not preview_lines or not any(b.text.strip() for b in preview_lines):
        logger.debug("Forwarded card candidate rejected: empty preview lines")
        return None

    preview_contrasts = [
        _text_contrast_against_bg(image_1x, b.rect, surf_rgb)
        for b in preview_lines
        if b.text.strip()
    ]
    preview_contrasts.sort()
    med_preview_contrast = preview_contrasts[len(preview_contrasts) // 2]
    footer_contrast = _text_contrast_against_bg(image_1x, footer.rect, surf_rgb)
    if footer_contrast > title_contrast * 0.82 and is_primary_text_box(
        image_1x, footer.rect, dark_min_bright=175, light_max_dark=115
    ):
        logger.debug(
            "Forwarded card candidate rejected by primary footer contrast: fc=%.1f tc=%.1f",
            footer_contrast,
            title_contrast,
        )
        return None

    has_hairline = has_card_footer_hairline(
        image_1x,
        rect,
        preview_last.rect.bottom,
        footer.rect.y,
        cg_image=cg_image,
    )
    footer_gap = footer.rect.y - preview_last.rect.bottom
    has_two_tier_card_hierarchy = (
        footer_gap >= 6.0
        and footer_contrast <= title_contrast * 0.80
        and med_preview_contrast <= title_contrast * 0.85
    )
    if not (has_hairline or has_two_tier_card_hierarchy):
        logger.debug(
            "Forwarded card candidate rejected by footer separator/hierarchy: hairline=%s gap=%.1f tc=%.1f pc=%.1f fc=%.1f surf=%s",
            has_hairline,
            footer_gap,
            title_contrast,
            med_preview_contrast,
            footer_contrast,
            surf_rgb,
        )
        return None

    click_pt = compute_safe_card_click_point(rect, message_area, title_box=lines[0])
    if click_pt is None:
        logger.debug("Forwarded card candidate rejected by unsafe click_pt: rect=%s", rect)
        return None

    logger.info(
        "Detected forwarded Chat History card: title=%r rect=%s hairline=%s gap=%.1f tc=%.1f pc=%.1f fc=%.1f",
        title_str,
        rect,
        has_hairline,
        footer_gap,
        title_contrast,
        med_preview_contrast,
        footer_contrast,
    )

    return DetectedForwardedCard(
        title=title_str,
        title_line_count=title_k,
        bubble_rect=rect,
        click_point=click_pt,
    )


def detect_popup_content_area(image_1x: Image.Image) -> Rect:
    """Locate the scrollable single-column content area below the popup title bar."""
    w, h = image_1x.size
    if w < 120 or h < 100:
        return Rect(0.0, 0.0, float(w), float(h))
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    raw = rgb.tobytes()
    x_start = min(w - 10, 16)
    x_end = max(x_start + 10, w - 16)
    x_samples = range(x_start, x_end, max(2, (x_end - x_start) // 140))
    header_y = _find_horizontal_divider(
        raw,
        w,
        y_min=34,
        y_max=min(92, max(40, h // 4)),
        x_samples=x_samples,
        min_edge_ratio=0.82,
        pick_first=True,
    )
    top_y = float((header_y + 1) if header_y is not None else min(54, h // 3))
    return Rect(0.0, top_y, float(w), max(1.0, float(h) - top_y))


def _estimate_popup_background(
    image_1x: Image.Image, content_area: Rect
) -> tuple[int, int, int]:
    w, h = image_1x.size
    clamped = content_area.clamp(float(w), float(h))
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return (30, 30, 31)
    y0 = max(0, int(clamped.y) + 6)
    y1 = min(h, max(y0 + 1, int(clamped.bottom) - 6))
    xs = [min(w - 1, max(0, int(clamped.x) + dx)) for dx in (4, 8, 11)]
    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    step_y = max(3, (y1 - y0) // 48)
    for sy in range(y0, y1, step_y):
        for sx in xs:
            r, g, b = px[sx, sy]
            rs.append(r)
            gs.append(g)
            bs.append(b)
    if not rs:
        return (30, 30, 31)
    rs.sort()
    gs.sort()
    bs.sort()
    m = len(rs) // 2
    return (rs[m], gs[m], bs[m])


def _detect_popup_avatars(
    image_1x: Image.Image,
    content_area: Rect,
    bg_rgb: tuple[int, int, int],
) -> list[Rect]:
    """Detect left-column (`x in [12..62]`) avatar squares inside the `Chat History` popup."""
    w, h = image_1x.size
    clamped = content_area.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x) + 12)
    x1 = min(w, int(clamped.x) + 62)
    y0 = max(0, int(clamped.y) + 2)
    y1 = min(h, int(clamped.bottom) - 2)
    if x1 - x0 < 16 or y1 - y0 < 20:
        return []

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    crop = rgb.crop((x0, y0, x1, y1))
    cw, ch = crop.size
    raw = crop.tobytes()
    stride = cw * 3
    bg_r, bg_g, bg_b = bg_rgb
    thresh = 8 if (bg_r + bg_g + bg_b) >= 540 else 13

    row_bounds: list[tuple[int, int, int] | None] = []
    for ry in range(ch):
        roff = ry * stride
        lx = -1
        rx_last = -1
        hits = 0
        for rx in range(cw):
            off = roff + rx * 3
            if (
                abs(raw[off] - bg_r) >= thresh
                or abs(raw[off + 1] - bg_g) >= thresh
                or abs(raw[off + 2] - bg_b) >= thresh
            ):
                if lx < 0:
                    lx = rx
                rx_last = rx
                hits += 1
        if hits >= 10 and (rx_last - lx + 1) >= 16:
            row_bounds.append((y0 + ry, x0 + lx, x0 + rx_last + 1))
        else:
            row_bounds.append(None)

    avatars: list[Rect] = []
    i = 0
    while i < ch:
        if row_bounds[i] is None:
            i += 1
            continue
        band = [row_bounds[i]]
        j = i + 1
        while j < ch:
            if row_bounds[j] is not None:
                band.append(row_bounds[j])
                j += 1
            elif j + 1 < ch and row_bounds[j + 1] is not None:
                j += 1
            else:
                break
        i = j
        valid = [b for b in band if b is not None]
        if not valid:
            continue
        ay0 = valid[0][0]
        ay1 = valid[-1][0] + 1
        ah = ay1 - ay0
        ax0 = sorted(b[1] for b in valid)[len(valid) // 5]
        ax1 = sorted(b[2] for b in valid)[len(valid) - 1 - (len(valid) // 5)]
        aw = ax1 - ax0
        if 18 <= ah <= 50 and 18 <= aw <= 50 and 0.55 <= (aw / max(1, ah)) <= 1.65:
            avatars.append(Rect(float(ax0), float(ay0), float(aw), float(ah)))

    return avatars


def _detect_popup_media_block_rect(
    image_1x: Image.Image,
    region: Rect,
    bg_rgb: tuple[int, int, int],
    *,
    text_boxes: Sequence[OCRTextBox] = (),
) -> Rect | None:
    """
    Detect a visual photo/screenshot block inside a popup entry body and return its
    window-local `Rect` (`None` for plain text).

    When `text_boxes` is non-empty, masks out padded OCR line boxes and requires a
    `>= 56x56pt` image frame with `>= 35%` non-background fill outside text boxes so
    text-bearing screenshots are classified as images without matching plain text.
    """
    w, h = image_1x.size
    clamped = region.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x))
    y0 = max(0, int(clamped.y) + 2)
    x1 = min(w, int(clamped.right) - 16)
    y1 = min(h, int(clamped.bottom) - 2)
    cw = x1 - x0
    ch = y1 - y0
    min_dim = 56 if text_boxes else 20
    if cw < min_dim or ch < min_dim:
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    crop = rgb.crop((x0, y0, x1, y1))
    raw = crop.tobytes()
    stride = cw * 3
    bg_r, bg_g, bg_b = bg_rgb
    thresh = 8 if (bg_r + bg_g + bg_b) >= 540 else 13

    if not text_boxes:
        active_rows = 0
        total_hits = 0
        min_x = cw
        max_x = -1
        min_y = ch
        max_y = -1
        for ry in range(0, ch, 2):
            roff = ry * stride
            row_hits = 0
            for rx in range(0, cw, 2):
                off = roff + rx * 3
                if (
                    abs(raw[off] - bg_r) >= thresh
                    or abs(raw[off + 1] - bg_g) >= thresh
                    or abs(raw[off + 2] - bg_b) >= thresh
                ):
                    row_hits += 1
                    if rx < min_x:
                        min_x = rx
                    if rx > max_x:
                        max_x = rx
            if row_hits >= 5:
                active_rows += 2
                total_hits += row_hits
                if ry < min_y:
                    min_y = ry
                if ry > max_y:
                    max_y = ry

        span_w = (max_x - min_x + 2) if max_x >= min_x else 0
        if active_rows < 20 or span_w < 20 or max_y < min_y:
            return None
        sampled_area = max(1, (cw // 2) * (ch // 2))
        if (total_hits / sampled_area) < 0.04:
            return None
        return Rect(
            float(x0 + min_x),
            float(y0 + min_y),
            float(span_w),
            float(max(20, max_y - min_y + 2)),
        )

    masks = [
        (
            b.rect.x - x0 - 4.0,
            b.rect.y - y0 - 4.0,
            b.rect.right - x0 + 4.0,
            b.rect.bottom - y0 + 4.0,
        )
        for b in text_boxes
    ]

    def _in_mask(rx: int, ry: int) -> bool:
        fx, fy = float(rx), float(ry)
        return any(mx0 <= fx <= mx1 and my0 <= fy <= my1 for mx0, my0, mx1, my1 in masks)

    min_x = cw
    max_x = -1
    min_y = ch
    max_y = -1
    fg_pts: list[tuple[int, int]] = []
    for ry in range(0, ch, 2):
        roff = ry * stride
        for rx in range(0, cw, 2):
            if _in_mask(rx, ry):
                continue
            off = roff + rx * 3
            if (
                abs(raw[off] - bg_r) >= thresh
                or abs(raw[off + 1] - bg_g) >= thresh
                or abs(raw[off + 2] - bg_b) >= thresh
            ):
                fg_pts.append((rx, ry))
                if rx < min_x:
                    min_x = rx
                if rx > max_x:
                    max_x = rx
                if ry < min_y:
                    min_y = ry
                if ry > max_y:
                    max_y = ry

    bw = (max_x - min_x + 2) if max_x >= min_x else 0
    bh = (max_y - min_y + 2) if max_y >= min_y else 0
    if bw < 56 or bh < 56:
        return None

    unmasked_total = 0
    unmasked_hits = 0
    fg_set = set(fg_pts)
    for ry in range(min_y, min(ch, max_y + 1), 2):
        for rx in range(min_x, min(cw, max_x + 1), 2):
            if _in_mask(rx, ry):
                continue
            unmasked_total += 1
            if (rx, ry) in fg_set:
                unmasked_hits += 1
    if unmasked_total < 24 or (unmasked_hits / unmasked_total) < 0.35:
        return None
    return Rect(float(x0 + min_x), float(y0 + min_y), float(bw), float(bh))


def _has_visual_media_block(
    image_1x: Image.Image,
    region: Rect,
    bg_rgb: tuple[int, int, int],
) -> bool:
    """Return True when an OCR-empty entry body contains a `>=20x20pt` visual image/sticker block."""
    return _detect_popup_media_block_rect(image_1x, region, bg_rgb) is not None


def _detect_popup_embedded_card_rect(
    image_1x: Image.Image,
    region: Rect,
    content_x0: float,
    bg_rgb: tuple[int, int, int],
) -> Rect | None:
    """
    Detect a left-aligned embedded rounded card (`width ~ 170..340pt`, `height ~ 54..175pt`)
    for file, rich-link, or nested-forwarded cards inside `ChatHistoryWindow`.
    """
    w, h = image_1x.size
    x0 = max(0, int(content_x0) - 4)
    x1 = min(w, int(content_x0) + 346)
    y0 = max(0, int(region.y) + 1)
    y1 = min(h, int(region.bottom) - 1)
    cw = x1 - x0
    ch = y1 - y0
    if cw < 170 or ch < 52:
        return None

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    crop = rgb.crop((x0, y0, x1, y1))
    raw = crop.tobytes()
    stride = cw * 3
    bg_r, bg_g, bg_b = bg_rgb
    is_light = (bg_r + bg_g + bg_b) >= 540
    thresh = 5 if is_light else 10

    row_spans: list[tuple[int, int, int] | None] = []
    for ry in range(ch):
        roff = ry * stride
        lx = -1
        rx_last = -1
        for rx in range(0, cw, 2):
            off = roff + rx * 3
            if (
                abs(raw[off] - bg_r) >= thresh
                or abs(raw[off + 1] - bg_g) >= thresh
                or abs(raw[off + 2] - bg_b) >= thresh
            ):
                if lx < 0:
                    lx = rx
                rx_last = rx
        span_w = (rx_last - lx + 2) if (lx >= 0 and rx_last >= lx) else 0
        if 0 <= lx <= 26 and 168 <= span_w <= 342:
            in_l = min(cw - 1, lx + 8)
            in_r = max(in_l + 2, rx_last - 6)
            samples = 0
            hits = 0
            for sx in range(in_l, in_r, 4):
                off = roff + sx * 3
                samples += 1
                if (
                    abs(raw[off] - bg_r) >= thresh
                    or abs(raw[off + 1] - bg_g) >= thresh
                    or abs(raw[off + 2] - bg_b) >= thresh
                ):
                    hits += 1
            if samples > 0 and (hits / samples) >= 0.56:
                row_spans.append((ry, lx, rx_last + 2))
                continue
        row_spans.append(None)

    best_rect: Rect | None = None
    best_h = 0
    i = 0
    while i < ch:
        if row_spans[i] is None:
            i += 1
            continue
        band = [row_spans[i]]
        j = i + 1
        while j < ch:
            if row_spans[j] is not None:
                band.append(row_spans[j])
                j += 1
            elif j + 1 < ch and row_spans[j + 1] is not None:
                j += 1
            elif j + 2 < ch and row_spans[j + 2] is not None:
                j += 2
            else:
                break
        i = j
        valid = [b for b in band if b is not None]
        if not valid:
            continue
        by0 = valid[0][0]
        by1 = valid[-1][0] + 1
        bh = by1 - by0
        if not (54 <= bh <= 180):
            continue
        lxs = sorted(b[1] for b in valid)
        rxs = sorted(b[2] for b in valid)
        med_lx = lxs[len(lxs) // 4]
        med_rx = rxs[len(rxs) - 1 - (len(rxs) // 4)]
        bw = med_rx - med_lx
        if 168 <= bw <= 340 and bh > best_h:
            best_h = bh
            best_rect = Rect(float(x0 + med_lx), float(y0 + by0), float(bw), float(bh))
    if best_rect is None:
        return None
    # Verify flat neutral card surface (or orange red-packet card) so colorful/textured
    # 168..340pt chart/UI screenshots are never mistaken for embedded WeChat cards.
    surf_r, surf_g, surf_b = _estimate_card_surface_rgb(image_1x, best_rect)
    chroma = max(surf_r, surf_g, surf_b) - min(surf_r, surf_g, surf_b)
    is_orange_card = (surf_r >= 150 and (surf_r - surf_b) >= 35 and surf_g >= 80)
    if chroma > 22 and not is_orange_card:
        return None

    px = rgb.load()
    if px is not None:
        cx0 = max(0, int(best_rect.x) + 8)
        cx1 = min(w, max(cx0 + 4, int(best_rect.right) - 62))
        cy0 = max(0, int(best_rect.y) + 8)
        cy1 = min(h, max(cy0 + 4, int(best_rect.bottom) - 8))
        flat_hits = 0
        flat_tot = 0
        for sy in range(cy0, cy1, 3):
            for sx in range(cx0, cx1, 4):
                pr, pg, pb_v = px[sx, sy]
                flat_tot += 1
                if (
                    abs(pr - surf_r) <= 18
                    and abs(pg - surf_g) <= 18
                    and abs(pb_v - surf_b) <= 18
                ):
                    flat_hits += 1
        if flat_tot >= 12 and (flat_hits / flat_tot) < 0.45:
            return None
    return best_rect


def _union_boxes_rect(boxes: Sequence[OCRTextBox]) -> Rect | None:
    if not boxes:
        return None
    x0 = min(b.rect.x for b in boxes)
    y0 = min(b.rect.y for b in boxes)
    x1 = max(b.rect.right for b in boxes)
    y1 = max(b.rect.bottom for b in boxes)
    return Rect(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0))


def _card_right_icon_density(image_1x: Image.Image, card_rect: Rect) -> float:
    w, h = image_1x.size
    surf_r, surf_g, surf_b = _estimate_card_surface_rgb(image_1x, card_rect)
    ix0 = max(0, int(card_rect.right) - 60)
    ix1 = min(w, int(card_rect.right) - 6)
    iy0 = max(0, int(card_rect.y) + 10)
    iy1 = min(h, min(int(card_rect.bottom) - 10, int(card_rect.y) + 86))
    if ix1 - ix0 < 12 or iy1 - iy0 < 12:
        return 0.0
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return 0.0
    hits = 0
    tot = 0
    for sy in range(iy0, iy1, 2):
        for sx in range(ix0, ix1, 2):
            r, g, b = px[sx, sy]
            tot += 1
            if (
                abs(r - surf_r) >= 14
                or abs(g - surf_g) >= 14
                or abs(b - surf_b) >= 14
            ):
                hits += 1
    return (hits / tot) if tot > 0 else 0.0


def _classify_popup_entry(
    image_1x: Image.Image,
    content_x0: float,
    bg_rgb: tuple[int, int, int],
    synth_rect: Rect,
    body_lines: list[OCRTextBox],
    text: str,
    *,
    is_closed: bool,
    is_forwarded: bool,
) -> dict[str, Any]:
    """
    Zero-click structural classifier for a single `ChatHistoryWindow` entry, distinguishing
    `forwarded`, `file`, `link`, `image`, and plain text (`kind=None`).
    """
    card_rect = _detect_popup_embedded_card_rect(
        image_1x, synth_rect, content_x0, bg_rgb
    )
    if is_forwarded:
        t0 = " ".join(body_lines[0].text.strip().split()) if body_lines else ""
        fwd_title = t0
        if body_lines and not _CARD_TITLE_RE.match(t0) and len(body_lines) >= 2:
            cand_t01 = " ".join(
                _join_wrapped_card_title_lines(t0, body_lines[1].text.strip()).split()
            )
            if _CARD_TITLE_RE.match(cand_t01):
                fwd_title = cand_t01
        return {
            "kind": "forwarded",
            "item_rect": card_rect or _union_boxes_rect(body_lines) or synth_rect,
            "has_media": False,
            "text": text,
            "forwarded_title": fwd_title or None,
        }

    is_orange_card = False
    if card_rect is not None:
        sr, sg, sb = _estimate_card_surface_rgb(image_1x, card_rect)
        is_orange_card = sr >= 150 and (sr - sb) >= 35 and sg >= 80
    is_red_packet = bool(is_orange_card and _POPUP_RED_PACKET_RE.search(text))
    has_non_link_footer = False

    # File card classification
    if body_lines and (
        card_rect is not None
        or max(b.rect.right for b in body_lines) <= content_x0 + 285.0
    ):
        icon_split_x = (
            card_rect.right - 56.0 if card_rect is not None else content_x0 + 190.0
        )
        left_lines = [
            b for b in body_lines if b.rect.x < icon_split_x and b.text.strip()
        ] or list(body_lines)
        last_clean = _clean_card_footer_source(left_lines[-1].text) or ""
        has_non_link_footer = bool(
            len(left_lines) >= 2 and _POPUP_NON_LINK_FOOTER_RE.match(last_clean)
        )
        has_wechat_footer = any(
            _POPUP_WECHAT_FILE_FOOTER_RE.match(ln.text.strip())
            for ln in left_lines[1:]
        )
        if not has_non_link_footer and not is_red_packet:
            meta_idx: int | None = None
            found_size: str | None = None
            status_candidates: list[str] = []
            for idx_l, ln in enumerate(left_lines):
                if idx_l == 0:
                    continue
                lt = ln.text.strip()
                if _POPUP_WECHAT_FILE_FOOTER_RE.match(lt):
                    continue
                if not is_standalone_file_metadata_line(lt):
                    continue
                sz_str, _ = parse_wechat_size_to_bytes(lt)
                st_str = parse_wechat_file_status(lt, has_size=(sz_str is not None))
                if meta_idx is None:
                    meta_idx = idx_l
                if found_size is None and sz_str is not None:
                    found_size = sz_str
                if st_str is not None:
                    status_candidates.append(st_str)

            status_prio = {"expired": 4, "not_downloaded": 3, "downloading": 2, "downloaded": 1}
            found_status: str | None = (
                max(status_candidates, key=lambda s: status_prio.get(s, 0))
                if status_candidates
                else None
            )

            title_src = (
                left_lines[:meta_idx]
                if (meta_idx is not None and meta_idx > 0)
                else left_lines[:1]
            )
            title_src = [
                ln
                for ln in title_src
                if not _POPUP_WECHAT_FILE_FOOTER_RE.match(ln.text.strip())
            ]
            fname = "".join(ln.text.strip() for ln in title_src).strip() or None
            icon_dens = (
                _card_right_icon_density(image_1x, card_rect)
                if card_rect is not None
                else 0.0
            )
            is_file = False
            if meta_idx is not None and (
                card_rect is not None
                or (
                    has_wechat_footer
                    and fname is not None
                    and bool(_POPUP_FILENAME_EXT_RE.search(fname))
                )
            ):
                is_file = True
                found_status = found_status or ("downloaded" if found_size else None)
            elif (
                card_rect is not None
                and fname is not None
                and _POPUP_FILENAME_EXT_RE.search(fname)
                and icon_dens >= 0.08
            ):
                is_file = True
                found_status = found_status or "downloaded"
            if is_file:
                return {
                    "kind": "file",
                    "item_rect": card_rect or _union_boxes_rect(body_lines) or synth_rect,
                    "has_media": False,
                    "text": text,
                    "file_name": fname,
                    "file_size": found_size,
                    "file_status": found_status,
                }

    # Rich [Link] card classification
    if card_rect is not None and body_lines and not is_red_packet:
        icon_split_x = card_rect.right - 58.0
        left_lines = [
            b
            for b in body_lines
            if (b.rect.x < icon_split_x or len(b.text.strip()) >= 4) and b.text.strip()
        ] or list(body_lines)
        last_clean = _clean_card_footer_source(left_lines[-1].text) or ""
        if _POPUP_NON_LINK_FOOTER_RE.match(last_clean):
            has_non_link_footer = True
        elif not _POPUP_WECHAT_FILE_FOOTER_RE.match(left_lines[-1].text.strip()):
            icon_dens = _card_right_icon_density(image_1x, card_rect)
            has_hairline = len(left_lines) >= 2 and has_card_footer_hairline(
                image_1x,
                card_rect,
                left_lines[-2].rect.bottom,
                left_lines[-1].rect.y,
            )
            if icon_dens >= 0.03 or has_hairline:
                has_footer = (
                    len(left_lines) >= 2
                    and left_lines[-1].rect.y >= card_rect.bottom - 36.0
                    and not is_primary_text_box(
                        image_1x,
                        left_lines[-1].rect,
                        dark_min_bright=192,
                        light_max_dark=98,
                    )
                )
                title_boxes = left_lines[:-1] if has_footer else left_lines
                l_title = (
                    " ".join(b.text.strip() for b in title_boxes if b.text.strip()).strip()
                    or None
                )
                l_source = (
                    _clean_card_footer_source(left_lines[-1].text)
                    if has_footer
                    else None
                )
                return {
                    "kind": "link",
                    "item_rect": card_rect,
                    "has_media": False,
                    "text": text,
                    "link_title": l_title,
                    "link_source": l_source,
                }

    # Image (textless visual media block OR text-bearing screenshot)
    if not text and is_closed and synth_rect.height >= 22.0:
        m_rect = _detect_popup_media_block_rect(image_1x, synth_rect, bg_rgb)
        if m_rect is not None:
            return {
                "kind": "image",
                "item_rect": m_rect,
                "has_media": True,
                "text": NON_TEXT_MEDIA_PLACEHOLDER,
            }
    elif text and not has_non_link_footer and not is_red_packet and is_closed and synth_rect.height >= 56.0:
        m_rect = _detect_popup_media_block_rect(
            image_1x, synth_rect, bg_rgb, text_boxes=body_lines
        )
        if m_rect is not None:
            return {
                "kind": "image",
                "item_rect": m_rect,
                "has_media": True,
                "text": text,
            }

    return {
        "kind": None,
        "item_rect": _union_boxes_rect(body_lines),
        "has_media": False,
        "text": text,
    }


def _looks_like_nested_forwarded_body(body_lines: list[OCRTextBox]) -> bool:
    if len(body_lines) < 3:
        return False
    footer = " ".join(body_lines[-1].text.strip().split()).casefold()
    if footer not in _CARD_FOOTER_LABELS:
        return False
    t0 = " ".join(body_lines[0].text.strip().split())
    if _CARD_TITLE_RE.match(t0):
        return True
    if len(body_lines) >= 4:
        t01 = " ".join(
            _join_wrapped_card_title_lines(t0, body_lines[1].text.strip()).split()
        )
        if _CARD_TITLE_RE.match(t01):
            return True
    return False


def _detect_full_width_entry_dividers(
    image_1x: Image.Image,
    content_area: Rect,
    content_x0: float,
    bg_rgb: tuple[int, int, int],
) -> list[float]:
    """
    Detect full-width horizontal row separators inside `content_area` that span BOTH
    the left text column and the far-right timestamp column (`[W - 130 .. W - 28]`),
    so narrow embedded file/link/forwarded cards (`<= 320pt`) are never split internally.
    """
    w, h = image_1x.size
    clamped = content_area.clamp(float(w), float(h))
    lx0 = max(0, int(content_x0) + 4)
    lx1 = min(w, lx0 + 110)
    rx0 = max(lx1 + 10, int(clamped.right) - 130)
    rx1 = min(w, int(clamped.right) - 26)
    y0 = max(0, int(clamped.y) + 18)
    y1 = min(h, int(clamped.bottom) - 12)
    if lx1 - lx0 < 30 or rx1 - rx0 < 30 or y1 - y0 < 20:
        return []

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    raw = rgb.tobytes()
    stride = w * 3
    bg_r, bg_g, bg_b = bg_rgb
    is_light = (bg_r + bg_g + bg_b) >= 540

    def _band_hit(ry: int, sx0: int, sx1: int) -> bool:
        roff = ry * stride
        hits = 0
        span = sx1 - sx0
        for sx in range(sx0, sx1, 2):
            off = roff + sx * 3
            r, g, b = raw[off], raw[off + 1], raw[off + 2]
            if max(r, g, b) - min(r, g, b) > 18:
                continue
            d = (
                ((bg_r - r) + (bg_g - g) + (bg_b - b)) / 3.0
                if is_light
                else ((r - bg_r) + (g - bg_g) + (b - bg_b)) / 3.0
            )
            if 1.8 <= d <= 42.0:
                hits += 1
        return (hits / max(1, (span + 1) // 2)) >= 0.80

    ys: list[float] = []
    ry = y0
    while ry < y1:
        if _band_hit(ry, lx0, lx1) and _band_hit(ry, rx0, rx1):
            start = ry
            while (
                ry + 1 < y1
                and (ry + 1 - start) <= 3
                and _band_hit(ry + 1, lx0, lx1)
                and _band_hit(ry + 1, rx0, rx1)
            ):
                ry += 1
            if ry - start + 1 <= 3:
                ys.append((start + ry) * 0.5)
            ry += 8
        else:
            ry += 1
    return ys


def parse_popup_frame_entries(
    image_1x: Image.Image,
    content_area: Rect,
    ocr_boxes: list[OCRTextBox],
    *,
    initial_sender: str = "UNKNOWN",
    at_top: bool = True,
    at_bottom: bool = False,
) -> tuple[list[OCRTextBox], list[_PopupRawEntry], float]:
    """
    Parse a single `Chat History` popup frame into `(leading_orphan_lines, entries, body_right_x)`.
    """
    from .fetch_messages_by_chat_utils import unwrap_bubble_lines

    bg_rgb = _estimate_popup_background(image_1x, content_area)
    avatars = _detect_popup_avatars(image_1x, content_area, bg_rgb)
    if avatars:
        av_rights = sorted(av.right for av in avatars)
        content_x0 = max(52.0, min(98.0, av_rights[len(av_rights) // 2] + 6.0))
    else:
        left_xs = sorted(
            b.rect.x
            for b in ocr_boxes
            if content_area.x + 36.0 <= b.rect.x <= content_area.x + 110.0
        )
        content_x0 = (
            max(52.0, min(96.0, left_xs[len(left_xs) // 2])) if left_xs else 64.0
        )

    _CLIPPED_EDGE_TS_RE = re.compile(r"^[\d\s./:：\-APMapm]{4,24}$")
    in_area = [
        b
        for b in ocr_boxes
        if content_area.y - 2.0 <= b.rect.center[1] <= content_area.bottom + 2.0
        and b.rect.right > content_x0 - 4.0
        and b.text.strip()
    ]

    ts_min_x = content_x0 + max(80.0, (content_area.right - content_x0) * 0.36)
    ts_min_right = content_area.right - 88.0

    # Pre-merge split right-margin secondary-gray timestamp tokens (e.g. '12-12' + '09:15',
    # '周一' + '14:25', 'Dec 12' + '14:55' at <3pt gap, '2:25' + 'PM') with an explicit space
    # before line clustering so long left nicknames never swallow date/weekday prefixes.
    right_sec_boxes: list[OCRTextBox] = []
    non_right_sec_boxes: list[OCRTextBox] = []
    for b in in_area:
        if b.rect.x >= ts_min_x and not is_primary_text_box(
            image_1x, b.rect, dark_min_bright=195, light_max_dark=95
        ):
            right_sec_boxes.append(b)
        else:
            non_right_sec_boxes.append(b)

    if len(right_sec_boxes) >= 2:
        right_sec_boxes.sort(key=lambda b: b.rect.center[1])
        rs_rows: list[list[OCRTextBox]] = []
        rs_cys: list[float] = []
        for rb in right_sec_boxes:
            cy = rb.rect.center[1]
            r_idx = next(
                (i for i, mcy in enumerate(rs_cys) if abs(cy - mcy) <= 6.5),
                None,
            )
            if r_idx is None:
                rs_rows.append([rb])
                rs_cys.append(cy)
            else:
                rs_rows[r_idx].append(rb)
                rs_cys[r_idx] = sum(x.rect.center[1] for x in rs_rows[r_idx]) / len(
                    rs_rows[r_idx]
                )
        merged_rs: list[OCRTextBox] = []
        for row in rs_rows:
            row.sort(key=lambda b: b.rect.x)
            if len(row) >= 2 and row[-1].rect.right >= ts_min_right:
                merged_from: int | None = None
                for s_idx in range(len(row) - 1):
                    if all(
                        -4.0 <= (row[k + 1].rect.x - row[k].rect.right) <= 18.0
                        for k in range(s_idx, len(row) - 1)
                    ):
                        cand_ts = " ".join(
                            " ".join(x.text.strip().split()) for x in row[s_idx:]
                        )
                        if _POPUP_TIME_RE.match(cand_ts):
                            merged_from = s_idx
                            break
                if merged_from is not None:
                    merged_rs.extend(row[:merged_from])
                    tail_grp = row[merged_from:]
                    mx0 = min(x.rect.x for x in tail_grp)
                    my0 = min(x.rect.y for x in tail_grp)
                    mx1 = max(x.rect.right for x in tail_grp)
                    my1 = max(x.rect.bottom for x in tail_grp)
                    merged_rs.append(
                        OCRTextBox(
                            text=" ".join(
                                " ".join(x.text.strip().split()) for x in tail_grp
                            ),
                            rect=Rect(mx0, my0, mx1 - mx0, my1 - my0),
                            confidence=min(x.confidence for x in tail_grp),
                        )
                    )
                    continue
            merged_rs.extend(row)
        in_area = non_right_sec_boxes + merged_rs

    # Drop half-sliced right-margin secondary-gray timestamp fragments at the top/bottom clip
    # boundary without removing valid unclipped timestamps (`_POPUP_TIME_RE`) inset >=3pt.
    skipped_top_hdr_cys: list[float] = []
    bottom_clip_cut_y = content_area.bottom + 4.0
    kept_in_area: list[OCRTextBox] = []
    for b in in_area:
        txt_b = " ".join(b.text.strip().split())
        if (
            b.rect.x >= ts_min_x
            and b.rect.right >= ts_min_right
            and _CLIPPED_EDGE_TS_RE.match(txt_b)
            and not is_primary_text_box(
                image_1x, b.rect, dark_min_bright=195, light_max_dark=95
            )
        ):
            is_valid_ts = bool(_POPUP_TIME_RE.match(txt_b))
            top_sliced = not at_top and (
                b.rect.y <= content_area.y + 2.5
                or (not is_valid_ts and b.rect.y <= content_area.y + 12.0)
            )
            bot_sliced = not at_bottom and (
                b.rect.bottom >= content_area.bottom - 2.5
                or (not is_valid_ts and b.rect.bottom >= content_area.bottom - 14.0)
            )
            if top_sliced:
                skipped_top_hdr_cys.append(b.rect.center[1])
                continue
            if bot_sliced:
                bottom_clip_cut_y = min(bottom_clip_cut_y, b.rect.y - 2.0)
                continue
        kept_in_area.append(b)
    in_area = kept_in_area

    def _is_right_timestamp_box(box: OCRTextBox) -> bool:
        txt = " ".join(box.text.strip().split())
        if not (
            box.rect.x >= ts_min_x
            and box.rect.right >= ts_min_right
            and _POPUP_TIME_RE.match(txt)
        ):
            return False
        return not is_primary_text_box(
            image_1x, box.rect, dark_min_bright=195, light_max_dark=95
        )

    def _can_merge_popup(left: OCRTextBox, right: OCRTextBox, _gap: float) -> bool:
        return not (_is_right_timestamp_box(right) or _is_right_timestamp_box(left))

    lines = _cluster_and_merge_lines(
        in_area, cy_tolerance=6.5, max_gap=22.0, can_merge=_can_merge_popup
    )
    lines.sort(key=lambda b: (b.rect.y, b.rect.x))

    # Filter centered secondary-gray date banners (e.g. '2026-12-12', '─── Yesterday ───').
    banner_ys: list[float] = []
    filtered_lines: list[OCRTextBox] = []
    mid_x = content_area.x + content_area.width * 0.5
    for ln in lines:
        txt = " ".join(ln.text.strip().split())
        if (
            ln.rect.x > content_x0 + 20.0
            and ln.rect.right < content_area.right - 56.0
            and abs(ln.rect.center[0] - mid_x) <= max(45.0, content_area.width * 0.14)
            and _POPUP_DATE_BANNER_RE.match(txt)
            and not is_primary_text_box(
                image_1x, ln.rect, dark_min_bright=185, light_max_dark=105
            )
        ):
            banner_ys.append(ln.rect.center[1])
            continue
        filtered_lines.append(ln)

    # Identify message header anchors: (header_y, sender_or_none, time_or_none, header_box_ids, has_avatar)
    ts_boxes = [ln for ln in filtered_lines if _is_right_timestamp_box(ln)]
    claimed_avatars: set[int] = set()
    header_specs: list[tuple[float, str | None, str | None, set[int], bool]] = []

    # Also detect full-width secondary-gray header lines where OCR fused a very long nickname + timestamp.
    for ln in filtered_lines:
        if ln in ts_boxes:
            continue
        if (
            ln.rect.x <= content_x0 + 48.0
            and ln.rect.right >= ts_min_right
            and not is_primary_text_box(
                image_1x, ln.rect, dark_min_bright=195, light_max_dark=95
            )
        ):
            m_fused = _POPUP_FUSED_HEADER_RE.match(" ".join(ln.text.strip().split()))
            if m_fused is not None:
                near_av = next(
                    (
                        av_i
                        for av_i, av in enumerate(avatars)
                        if av_i not in claimed_avatars and abs(av.y - ln.rect.y) <= 16.0
                    ),
                    None,
                )
                if near_av is not None:
                    claimed_avatars.add(near_av)
                header_specs.append(
                    (
                        min(ln.rect.y, avatars[near_av].y)
                        if near_av is not None
                        else ln.rect.y,
                        m_fused.group("sender").strip() or "UNKNOWN",
                        _normalize_popup_timestamp(m_fused.group("time")),
                        {id(ln)},
                        near_av is not None,
                    )
                )

    for ts_box in ts_boxes:
        ts_cy = ts_box.rect.center[1]
        row_left = [
            ln
            for ln in filtered_lines
            if ln is not ts_box
            and abs(ln.rect.center[1] - ts_cy) <= 8.5
            and ln.rect.right <= ts_box.rect.x + 2.0
        ]
        same_row_left = (
            row_left
            if row_left and min(b.rect.x for b in row_left) <= content_x0 + 48.0
            else []
        )
        near_av_idx: int | None = None
        best_av_d = 999.0
        for av_i, av in enumerate(avatars):
            if av_i in claimed_avatars:
                continue
            d = abs(av.y - ts_box.rect.y)
            if d <= 16.0 and d < best_av_d:
                best_av_d = d
                near_av_idx = av_i
        if near_av_idx is not None:
            claimed_avatars.add(near_av_idx)

        hdr_ids = {id(ts_box)}
        sender_val: str | None
        if same_row_left:
            same_row_left.sort(key=lambda b: b.rect.x)
            joined_sender = same_row_left[0].text.strip()
            prev_r = same_row_left[0].rect.right
            hdr_ids.add(id(same_row_left[0]))
            for extra in same_row_left[1:]:
                joined_sender = _join_adjacent_text(
                    joined_sender, extra.text.strip(), extra.rect.x - prev_r
                )
                prev_r = max(prev_r, extra.rect.right)
                hdr_ids.add(id(extra))
            sender_val = joined_sender or "UNKNOWN"
            hy = min(ts_box.rect.y, same_row_left[0].rect.y)
        else:
            # Either emoji-only nickname (has avatar) or consecutive message from same sender.
            sender_val = "UNKNOWN" if near_av_idx is not None else None
            hy = (
                min(ts_box.rect.y, avatars[near_av_idx].y)
                if near_av_idx is not None
                else ts_box.rect.y
            )

        header_specs.append(
            (
                hy,
                sender_val,
                _normalize_popup_timestamp(ts_box.text),
                hdr_ids,
                near_av_idx is not None,
            )
        )

    # Fallback: unclaimed avatars >18pt away from any timestamp header.
    # When scrolling down (`not at_top`), skip top-clipped avatars (`av.y <= content_area.y + 14`)
    # whenever normal timestamped headers exist below, so an already-collected entry scrolling
    # off the top edge with a half-sliced timestamp never spawns a spurious `time=None` duplicate.
    skipped_top_avatar_ys: list[float] = []
    skipped_bottom_avatar_ys: list[float] = []
    for av_i, av in enumerate(avatars):
        if av_i in claimed_avatars:
            continue
        if (
            not at_top
            and (ts_boxes or skipped_top_hdr_cys or filtered_lines)
            and av.y <= content_area.y + 6.0
        ):
            skipped_top_avatar_ys.append(av.y)
            continue
        if (
            not at_bottom
            and (ts_boxes or not at_top or bottom_clip_cut_y <= content_area.bottom)
            and (content_area.bottom - av.y) <= 42.0
        ):
            skipped_bottom_avatar_ys.append(av.y)
            continue
        if any(abs(av.y - h_spec[0]) <= 18.0 for h_spec in header_specs):
            continue
        top_sender_candidates = [
            ln
            for ln in filtered_lines
            if abs(ln.rect.y - av.y) <= 10.0
            and ln.rect.x <= content_x0 + 36.0
            and not is_primary_text_box(
                image_1x, ln.rect, dark_min_bright=180, light_max_dark=110
            )
        ]
        hdr_ids = set()
        if top_sender_candidates:
            sb = min(top_sender_candidates, key=lambda b: b.rect.x)
            hdr_ids.add(id(sb))
            header_specs.append((min(av.y, sb.rect.y), sb.text.strip() or "UNKNOWN", None, hdr_ids, True))
        else:
            header_specs.append((av.y, "UNKNOWN", None, hdr_ids, True))

    if skipped_top_avatar_ys or skipped_top_hdr_cys:
        filtered_lines = [
            ln
            for ln in filtered_lines
            if not (
                not is_primary_text_box(
                    image_1x, ln.rect, dark_min_bright=180, light_max_dark=110
                )
                and (
                    any(abs(ln.rect.y - ay) <= 10.0 for ay in skipped_top_avatar_ys)
                    or any(
                        abs(ln.rect.center[1] - tcy) <= 8.5
                        for tcy in skipped_top_hdr_cys
                    )
                )
            )
        ]

    if skipped_bottom_avatar_ys:
        bottom_clip_cut_y = min(bottom_clip_cut_y, min(skipped_bottom_avatar_ys) - 2.0)

    if (
        not at_bottom
        and bottom_clip_cut_y <= content_area.bottom
        and (
            any(hs[0] < bottom_clip_cut_y for hs in header_specs)
            or (
                not at_top
                and any(ln.rect.center[1] < bottom_clip_cut_y for ln in filtered_lines)
            )
        )
    ):
        header_specs = [hs for hs in header_specs if hs[0] < bottom_clip_cut_y]
        filtered_lines = [
            ln for ln in filtered_lines if ln.rect.center[1] < bottom_clip_cut_y
        ]

    header_specs.sort(key=lambda item: item[0])

    # Optional full-width divider splits between headers for same-sender timestamp-less sub-rows.
    full_dividers = _detect_full_width_entry_dividers(
        image_1x, content_area, content_x0, bg_rgb
    )
    for div_y in full_dividers:
        if not at_bottom and (content_area.bottom - div_y) < 38.0:
            has_primary_below = any(
                ln.rect.y >= div_y + 14.0
                and is_primary_text_box(
                    image_1x, ln.rect, dark_min_bright=180, light_max_dark=110
                )
                for ln in filtered_lines
            )
            if not has_primary_below:
                header_specs = [hs for hs in header_specs if hs[0] < div_y - 1.0]
                filtered_lines = [
                    ln for ln in filtered_lines if ln.rect.center[1] < div_y - 1.0
                ]
                continue
        if all(abs(div_y - hs[0]) > 20.0 for hs in header_specs) and all(
            abs(div_y - by) > 14.0 for by in banner_ys
        ):
            # Only insert a divider split if body content or media exists below it before next header.
            next_hy = next(
                (hs[0] for hs in header_specs if hs[0] > div_y + 16.0),
                content_area.bottom,
            )
            has_below = any(
                div_y + 2.0 <= ln.rect.center[1] < next_hy - 2.0
                for ln in filtered_lines
            )
            if has_below:
                header_specs.append((div_y + 1.0, None, None, set(), False))
    header_specs.sort(key=lambda item: item[0])

    ts_rights = sorted(b.rect.right for b in ts_boxes)
    body_max_r = max((ln.rect.right for ln in filtered_lines), default=0.0)
    if ts_rights:
        body_right = min(
            content_area.right - 16.0,
            max(ts_rights[len(ts_rights) // 2], body_max_r),
        )
    else:
        body_right = min(
            content_area.right - 20.0,
            max(content_area.right - 32.0, body_max_r),
        )
    body_right = max(content_x0 + 60.0, body_right)

    all_hdr_ids: set[int] = set()
    for _, _, _, h_ids, _ in header_specs:
        all_hdr_ids.update(h_ids)

    if not header_specs:
        orphans = [ln for ln in filtered_lines if id(ln) not in all_hdr_ids]
        return (orphans if not at_top else [], [], body_right)

    first_hy = header_specs[0][0]
    leading_orphans = (
        [
            ln
            for ln in filtered_lines
            if id(ln) not in all_hdr_ids and ln.rect.center[1] < first_hy - 2.0
        ]
        if not at_top
        else []
    )

    cur_sender = initial_sender or "UNKNOWN"
    entries: list[_PopupRawEntry] = []

    for idx, (hy, raw_sender, raw_time, h_ids, _has_av) in enumerate(header_specs):
        resolved_sender = (raw_sender if raw_sender is not None else cur_sender) or "UNKNOWN"
        cur_sender = resolved_sender
        is_last = idx + 1 == len(header_specs)
        next_hy = (
            header_specs[idx + 1][0]
            if not is_last
            else content_area.bottom
        )
        line_y_hi = (next_hy - 2.0) if not is_last else (content_area.bottom + 4.0)
        # Exclude trailing banner space from visual media scan height.
        intervening_banners = [by for by in banner_ys if hy + 10.0 < by < next_hy]
        eff_y1 = min([next_hy, *(by - 8.0 for by in intervening_banners)])
        hdr_bottom = max(
            (ln.rect.bottom for ln in filtered_lines if id(ln) in h_ids),
            default=hy + 14.0,
        )
        body_y0 = max(hy + 10.0, hdr_bottom)
        # Drop an ultra-thin bottom-clipped stub header (`<26pt` from bottom with 0 body lines)
        # when more scrolling remains, so the next frame captures its full header + body cleanly.
        body_lines = [
            ln
            for ln in filtered_lines
            if id(ln) not in all_hdr_ids
            and hy - 2.0 <= ln.rect.center[1] < line_y_hi
        ]
        if is_last and not at_bottom and not body_lines and (content_area.bottom - hy) < 26.0:
            continue

        is_closed = (not is_last) or at_bottom or bool(intervening_banners)
        synth_rect = Rect(
            content_x0,
            body_y0,
            max(40.0, body_right - content_x0),
            max(20.0, eff_y1 - body_y0),
        )
        is_fwd = _looks_like_nested_forwarded_body(body_lines)
        text, _ = unwrap_bubble_lines(body_lines, synth_rect, content_area)
        classified = _classify_popup_entry(
            image_1x,
            content_x0,
            bg_rgb,
            synth_rect,
            body_lines,
            text,
            is_closed=is_closed,
            is_forwarded=is_fwd,
        )

        entries.append(
            _PopupRawEntry(
                sender=resolved_sender,
                time=raw_time,
                header_y=hy,
                body_y0=body_y0,
                body_y1=eff_y1,
                body_lines=body_lines,
                is_closed=is_closed,
                has_media_pixels=bool(classified["has_media"]),
                is_forwarded=is_fwd,
                text=str(classified["text"]),
                kind=classified["kind"],
                item_rect=classified.get("item_rect"),
                file_name=classified.get("file_name"),
                file_size=classified.get("file_size"),
                file_status=classified.get("file_status"),
                link_title=classified.get("link_title"),
                link_source=classified.get("link_source"),
                forwarded_title=classified.get("forwarded_title"),
            )
        )

    return (leading_orphans, entries, body_right)


def _join_continuation_text(
    existing_text: str,
    orphan_lines: list[OCRTextBox],
    content_area: Rect,
    body_right: float,
    *,
    prev_tail_box: OCRTextBox | None = None,
) -> str:
    """
    Append top-of-frame `orphan_lines` onto an open cross-viewport `existing_text`,
    deduplicating overlapping lines and unwrapping soft-wrapped URL breaks across frames.
    """
    from .fetch_messages_by_chat_utils import (
        _extract_trailing_unclosed_url,
        _try_unwrap_url_line,
        unwrap_bubble_lines,
    )
    from .wechat_vision import _FULLWIDTH_URL_MAP, _normalize_cjk_url

    if not orphan_lines:
        return existing_text
    left_x = min(b.rect.x for b in orphan_lines)
    top_y = orphan_lines[0].rect.y
    bot_y = max(b.rect.bottom for b in orphan_lines)
    synth_rect = Rect(
        left_x,
        top_y,
        max(40.0, body_right - left_x),
        max(20.0, bot_y - top_y),
    )
    orphan_text, _ = unwrap_bubble_lines(orphan_lines, synth_rect, content_area)
    if not orphan_text:
        return existing_text
    if not existing_text or existing_text == NON_TEXT_MEDIA_PLACEHOLDER:
        return orphan_text

    old_lines = [ln.strip() for ln in existing_text.splitlines() if ln.strip()]
    new_lines = [ln.strip() for ln in orphan_text.splitlines() if ln.strip()]
    if not new_lines:
        return existing_text

    # Deduplicate suffix of old_lines against prefix of new_lines (allowing prefix reveal
    # on either the first or last overlapping line, e.g. a newly unwrapped multi-line URL).
    def _line_matches_or_extends(old_ln: str, new_ln: str, allow_extend: bool) -> bool:
        if old_ln == new_ln:
            return True
        if not allow_extend or len(old_ln) < 6:
            return False
        return new_ln.startswith(old_ln) or _normalize_cjk_url(new_ln).startswith(
            _normalize_cjk_url(old_ln)
        )

    overlap = 0
    max_ov = min(len(old_lines), len(new_lines))
    for k in range(max_ov, 0, -1):
        if all(
            _line_matches_or_extends(
                old_lines[-k + idx], new_lines[idx], idx == 0 or idx == k - 1
            )
            for idx in range(k)
        ):
            for idx in (0, k - 1):
                if idx < k and len(new_lines[idx]) > len(old_lines[-k + idx]):
                    old_lines[-k + idx] = new_lines[idx]
            overlap = k
            break

    rem = new_lines[overlap:]
    if not rem:
        return "\n".join(old_lines)

    # Guard against re-appending the tail line of a URL that was already unwrapped in old_lines[-1].
    stripped_unwrapped_tail = False
    norm_rem0 = _normalize_cjk_url(rem[0])
    if len(norm_rem0) >= 6 and (
        old_lines[-1].endswith(rem[0]) or old_lines[-1].endswith(norm_rem0)
    ):
        rem = rem[1:]
        stripped_unwrapped_tail = True
        if not rem:
            return "\n".join(old_lines)

    # Only attempt cross-frame URL unwrapping across a genuine zero-overlap frame boundary
    # (`overlap == 0` and `not stripped_unwrapped_tail`); when `overlap >= 1` or the URL tail
    # was already in `orphan_lines[0]`, `unwrap_bubble_lines(orphan_lines, ...)` already decided
    # intra-frame URL wrapping using the real OCRTextBox geometry.
    url_tail = _extract_trailing_unclosed_url(old_lines[-1])
    if (
        overlap == 0
        and not stripped_unwrapped_tail
        and url_tail is not None
        and not (
            url_tail[-1] not in "/?&=#-_%:"
            and re.match(r"^[A-Z][a-z]+\s+[A-Za-z]", rem[0])
        )
    ):
        cur_orphan_box = orphan_lines[0]
        if prev_tail_box is not None:
            ph = max(12.0, prev_tail_box.rect.height)
            eff_prev = OCRTextBox(
                old_lines[-1],
                Rect(
                    prev_tail_box.rect.x,
                    max(0.0, cur_orphan_box.rect.y - ph - 4.0),
                    prev_tail_box.rect.width,
                    ph,
                ),
                prev_tail_box.confidence,
            )
        else:
            eff_prev = OCRTextBox(
                old_lines[-1],
                Rect(
                    left_x,
                    max(0.0, cur_orphan_box.rect.y - 19.0),
                    min(max(40.0, body_right - left_x), len(old_lines[-1]) * 7.2),
                    15.0,
                ),
                0.99,
            )
        unwrapped = _try_unwrap_url_line(
            url_tail,
            old_lines[-1],
            eff_prev,
            cur_orphan_box,
            rem[0],
            synth_rect,
            content_area,
        )
        if unwrapped is not None:
            joined_cur, _ = unwrapped
            if old_lines[-1] and old_lines[-1][-1] in "？．：":
                old_lines[-1] = old_lines[-1][:-1] + old_lines[-1][-1].translate(
                    _FULLWIDTH_URL_MAP
                )
            old_lines[-1] += joined_cur
            rem = rem[1:]

    return "\n".join(old_lines + rem)


_CJK_NUMERAL_CHARS = frozenset("零〇一二两三四五六七八九十百千万壹贰叁肆伍陆柒捌玖拾")


def _has_distinct_enumerator_conflict(ca: str, cb: str) -> bool:
    """
    Return True when two compact message bodies differ in non-confusable ASCII digits,
    CJK numerals, or short ASCII index tokens (e.g. `#4` vs `#3`, `record 1` vs
    `record 2`, `第一版` vs `第二版`), preventing distinct templated messages from
    collapsing during multi-frame semi-global DP alignment.
    """
    if not ca or not cb or ca == cb:
        return False
    for tag, i1, i2, j1, j2 in SequenceMatcher(None, ca, cb).get_opcodes():
        if tag == "equal":
            continue
        sa_sub = ca[i1:i2]
        sb_sub = cb[j1:j2]
        if tag == "replace":
            da = [ch for ch in sa_sub if ch.isdigit()]
            db = [ch for ch in sb_sub if ch.isdigit()]
            if (da or db) and da != db:
                same_len_confusable = len(sa_sub) == len(sb_sub) and all(
                    x == y or (x, y) in _OCR_CONFUSION_PAIRS
                    for x, y in zip(sa_sub, sb_sub)
                )
                if not same_len_confusable:
                    return True

            na_cjk = [ch for ch in sa_sub if ch in _CJK_NUMERAL_CHARS]
            nb_cjk = [ch for ch in sb_sub if ch in _CJK_NUMERAL_CHARS]
            if na_cjk and nb_cjk and na_cjk != nb_cjk:
                return True

            if (
                1 <= len(sa_sub) <= 2
                and len(sa_sub) == len(sb_sub)
                and sa_sub.isascii()
                and sb_sub.isascii()
                and sa_sub.isalnum()
                and sb_sub.isalnum()
                and sa_sub.casefold() != sb_sub.casefold()
            ):
                in_lowercase_word = (
                    i1 > 0
                    and i2 < len(ca)
                    and ca[i1 - 1].islower()
                    and ca[i2].islower()
                    and sa_sub.islower()
                    and sb_sub.islower()
                )
                confusable_ascii = all(
                    x.casefold() == y.casefold() or (x, y) in _OCR_CONFUSION_PAIRS
                    for x, y in zip(sa_sub, sb_sub)
                )
                if not in_lowercase_word and not confusable_ascii:
                    return True
        elif (sa_sub.isdigit() or sb_sub.isdigit()) and i2 < len(ca) and j2 < len(cb):
            return True
    return False


def _sub_message_pair_score(
    a: ForwardedSubMessage, b: ForwardedSubMessage
) -> float:
    sa = a.sender.strip() or "UNKNOWN"
    sb = b.sender.strip() or "UNKNOWN"
    sa_known = sa != "UNKNOWN"
    sb_known = sb != "UNKNOWN"

    same_explicit_time = False
    if a.time and b.time:
        ta = re.sub(r"\s+", "", _normalize_popup_timestamp(a.time)).casefold()
        tb = re.sub(r"\s+", "", _normalize_popup_timestamp(b.time)).casefold()
        if ta == tb:
            same_explicit_time = True
        elif SequenceMatcher(None, ta, tb).ratio() < 0.86:
            return -4.0

    na = " ".join(a.text.split())
    nb = " ".join(b.text.split())
    ca = re.sub(r"\s+", "", na)
    cb = re.sub(r"\s+", "", nb)

    fuzzy_prefix_reveal = (
        len(ca) >= 8
        and len(cb) > len(ca)
        and not _has_distinct_enumerator_conflict(ca, cb[: len(ca)])
        and SequenceMatcher(None, ca, cb[: len(ca) + 2]).ratio() >= 0.76
    )

    sender_matches = True
    if sa_known and sb_known:
        sa_cf, sb_cf = sa.casefold(), sb.casefold()
        if sa_cf != sb_cf and SequenceMatcher(None, sa_cf, sb_cf).ratio() < 0.78:
            sender_matches = False
            # On 1x displays, 2-char CJK nicknames can suffer 1-2 char OCR confusion
            # (e.g. '朱尧' vs '朱莞' / '禾売'). Allow alignment ONLY when the explicit
            # timestamp is identical AND the message body itself strongly matches.
            strong_same_time_body = same_explicit_time and bool(ca and cb) and (
                ca == cb
                or (cb.startswith(ca) and len(ca) >= 6)
                or (ca.startswith(cb) and len(cb) >= 8)
                or fuzzy_prefix_reveal
                or (
                    min(len(ca), len(cb)) >= 6
                    and not _has_distinct_enumerator_conflict(ca, cb)
                    and SequenceMatcher(None, ca, cb).ratio() >= 0.72
                )
            )
            if not strong_same_time_body:
                return -4.0

    # Bottom-clipped unclosed header stub (`a.text == ""`) matching its revealed entry on next frame.
    if (
        not ca
        and cb
        and sender_matches
        and ((sa_known and sb_known) or same_explicit_time)
        and (same_explicit_time or (not a.time and not b.time))
    ):
        return 2.6

    if not ca or not cb:
        return 2.2 if (not ca and not cb and same_explicit_time and sender_matches) else -3.5

    time_bonus = 0.6 if same_explicit_time else (0.0 if sender_matches else -0.8)
    if na == nb or ca == cb:
        return 4.2 + min(4.2, len(ca) / 7.0) + time_bonus

    short_first_line_reveal = (
        same_explicit_time
        and sender_matches
        and bool(a.text.strip())
        and b.text.lstrip().startswith(a.text.strip() + "\n")
    )
    if (
        (cb.startswith(ca) and len(ca) >= 3)
        or (ca.startswith(cb) and len(cb) >= 6)
        or fuzzy_prefix_reveal
        or short_first_line_reveal
    ):
        return 3.0 + min(3.5, min(len(ca), len(cb)) / 8.0) + time_bonus

    if _has_distinct_enumerator_conflict(ca, cb):
        return -3.5

    min_l = min(len(ca), len(cb))
    max_l = max(len(ca), len(cb))
    if same_explicit_time and sa_known and sb_known:
        if min_l >= 4 and (min_l / max_l) >= 0.65:
            ratio = SequenceMatcher(None, ca, cb).ratio()
            if ratio >= 0.72:
                return 1.6 + 1.0 * ratio
    elif min_l >= 8 and (min_l / max_l) >= 0.82:
        ratio = SequenceMatcher(None, ca, cb).ratio()
        if ratio >= 0.84:
            return 1.5 + 1.0 * ratio
    return -3.5


def _sub_messages_match(a: ForwardedSubMessage, b: ForwardedSubMessage) -> bool:
    return _sub_message_pair_score(a, b) > 0.0


def _fuse_aligned_sub_message(
    old_item: ForwardedSubMessage,
    new_item: ForwardedSubMessage,
) -> tuple[ForwardedSubMessage, bool]:
    sender = (
        old_item.sender
        if old_item.sender and old_item.sender != "UNKNOWN"
        else new_item.sender
    )
    ts = old_item.time or new_item.time
    prefer_new = not old_item.text.strip() or len(new_item.text.strip()) > len(
        old_item.text.strip()
    )
    text = new_item.text if prefer_new else old_item.text
    is_fwd = old_item.is_forwarded or new_item.is_forwarded

    def _pick(old_v: Any, new_v: Any) -> Any:
        if prefer_new and new_v is not None:
            return new_v
        return old_v if old_v is not None else new_v

    kind = _pick(old_item.kind, new_item.kind) or ("forwarded" if is_fwd else None)
    file_name = _pick(old_item.file_name, new_item.file_name)
    file_size = _pick(old_item.file_size, new_item.file_size)
    file_status = _pick(old_item.file_status, new_item.file_status)
    link_title = _pick(old_item.link_title, new_item.link_title)
    link_source = _pick(old_item.link_source, new_item.link_source)
    forwarded_title = _pick(old_item.forwarded_title, new_item.forwarded_title)

    fused = ForwardedSubMessage(
        sender=sender,
        time=ts,
        text=text,
        is_forwarded=is_fwd,
        kind=kind,
        file_name=file_name,
        file_size=file_size,
        file_status=file_status,
        link_title=link_title,
        link_source=link_source,
        forwarded_title=forwarded_title,
    )
    upgraded = (
        sender != old_item.sender
        or ts != old_item.time
        or text != old_item.text
        or is_fwd != old_item.is_forwarded
        or kind != old_item.kind
        or file_name != old_item.file_name
        or file_size != old_item.file_size
        or file_status != old_item.file_status
        or link_title != old_item.link_title
        or link_source != old_item.link_source
        or forwarded_title != old_item.forwarded_title
    )
    return (fused, upgraded)


def merge_newer_forwarded_messages_with_map(
    accumulated: list[ForwardedSubMessage],
    newer_visible: list[ForwardedSubMessage],
) -> tuple[list[ForwardedSubMessage], bool, dict[int, int]]:
    """
    Append newly revealed downward-scrolled `newer_visible` entries onto `accumulated`
    via semi-global suffix-to-prefix DP alignment (`accumulated[N-p:]` against
    `newer_visible[:j1]`), returning `(merged_list, changed, visible_to_merged_idx)`.
    """
    if not newer_visible:
        return accumulated, False, {}
    if not accumulated:
        return list(newer_visible), True, {j: j for j in range(len(newer_visible))}

    m = len(newer_visible)
    p = min(len(accumulated), m + 6, 18)
    tail = accumulated[-p:]
    base_offset = len(accumulated) - p
    gap_penalty = -3.0

    scores = [
        [_sub_message_pair_score(tail[i], newer_visible[j]) for j in range(m)]
        for i in range(p)
    ]
    tail_compact = [re.sub(r"\s+", "", t.text) for t in tail]
    vis_compact = [re.sub(r"\s+", "", v.text) for v in newer_visible]
    for i in range(p):
        tc = tail_compact[i]
        if len(tc) >= 2 and any(
            tc == vis_compact[j_ex] and scores[i][j_ex] > 0.0 for j_ex in range(m)
        ):
            for j in range(m):
                if tc != vis_compact[j] and not vis_compact[j].startswith(tc):
                    scores[i][j] = min(scores[i][j], -3.5)
    for j in range(m):
        vc = vis_compact[j]
        if len(vc) >= 2 and any(
            vc == tail_compact[i_ex] and scores[i_ex][j] > 0.0 for i_ex in range(p)
        ):
            for i in range(p):
                if vc != tail_compact[i] and not vc.startswith(tail_compact[i]):
                    scores[i][j] = min(scores[i][j], -3.5)

    dp: list[list[tuple[float, int, int] | None]] = [
        [None] * (m + 1) for _ in range(p + 1)
    ]
    parent: list[list[tuple[int, int, bool] | None]] = [
        [None] * (m + 1) for _ in range(p + 1)
    ]

    max_j0 = min(2, m - 1)
    for i0 in range(p):
        for j0 in range(max_j0 + 1):
            init_score = gap_penalty * j0
            dp[i0][j0] = (init_score, i0, j0)

    def _better(
        cand: tuple[float, int, int], existing: tuple[float, int, int] | None
    ) -> bool:
        if existing is None:
            return True
        if abs(cand[0] - existing[0]) > 1e-6:
            return cand[0] > existing[0]
        if cand[2] != existing[2]:
            return cand[2] < existing[2]
        return cand[1] < existing[1]

    for i in range(p + 1):
        for j in range(m + 1):
            state = dp[i][j]
            if state is None:
                continue
            sc, i0, j0 = state
            started = i > i0 or j > j0

            if i < p and j < m:
                nxt = (sc + scores[i][j], i0, j0)
                if _better(nxt, dp[i + 1][j + 1]):
                    dp[i + 1][j + 1] = nxt
                    parent[i + 1][j + 1] = (i, j, True)

            if started and i < p:
                nxt = (sc + gap_penalty, i0, j0)
                if _better(nxt, dp[i + 1][j]):
                    dp[i + 1][j] = nxt
                    parent[i + 1][j] = (i, j, False)

            if started and j < m:
                nxt = (sc + gap_penalty, i0, j0)
                if _better(nxt, dp[i][j + 1]):
                    dp[i][j + 1] = nxt
                    parent[i][j + 1] = (i, j, False)

    best_end: tuple[float, int, int] | None = None
    best_j1 = 0
    for j1 in range(1, m + 1):
        cand = dp[p][j1]
        if cand is not None and cand[0] >= 2.0 and _better(cand, best_end):
            best_end = cand
            best_j1 = j1

    if best_end is not None:
        _, i0, j0 = best_end
        aligned_tail_to_new: dict[int, int] = {}
        ci, cj = p, best_j1
        while (ci, cj) != (i0, j0):
            step_info = parent[ci][cj]
            if step_info is None:
                break
            pi, pj, is_diag = step_info
            if is_diag and scores[pi][pj] > 0.0:
                aligned_tail_to_new[pi] = pj
            ci, cj = pi, pj

        merged = list(accumulated[: base_offset + i0])
        vis_to_merged: dict[int, int] = {}
        any_upgraded = False
        for ti in range(i0, p):
            old_item = tail[ti]
            nj = aligned_tail_to_new.get(ti)
            if nj is not None:
                fused, up = _fuse_aligned_sub_message(old_item, newer_visible[nj])
                vis_to_merged[nj] = len(merged)
                merged.append(fused)
                any_upgraded = any_upgraded or up
            elif old_item.text.strip():
                # Never drop a non-empty interior message if OCR skipped 1 row on the new frame.
                merged.append(old_item)

        appended = newer_visible[best_j1:]
        for off_j, app_item in enumerate(appended, start=best_j1):
            vis_to_merged[off_j] = len(merged)
            merged.append(app_item)
        return merged, bool(appended) or any_upgraded, vis_to_merged

    base_n = len(accumulated)
    return (
        accumulated + list(newer_visible),
        True,
        {j: base_n + j for j in range(m)},
    )


def merge_newer_forwarded_messages(
    accumulated: list[ForwardedSubMessage],
    newer_visible: list[ForwardedSubMessage],
) -> tuple[list[ForwardedSubMessage], bool]:
    """Append newly revealed downward-scrolled `newer_visible` entries onto `accumulated`."""
    merged, changed, _ = merge_newer_forwarded_messages_with_map(
        accumulated, newer_visible
    )
    return merged, changed


def _compute_popup_step_px(content_area: Rect) -> float:
    pad_y = profile_vertical_pad(content_area.height)
    n_prof = max(1, int(content_area.height) - 2 * pad_y)
    max_est_shift = float(max(16, max_vertical_shift_for_profile(n_prof, 0.72)))
    desired = min(
        content_area.height * 0.45, max(24.0, content_area.height * 0.44 - 12.0)
    )
    return min(620.0, max_est_shift * 0.78, desired)


def _find_matching_ax_window(
    pid: int,
    target_bounds: Rect,
    target_title: str,
    *,
    exclude_main: bool = False,
) -> Any | None:
    try:
        app_ref = AXUIElementCreateApplication(pid)
        ax_wins = ax_get(app_ref, kAXWindowsAttribute) or []
        best_ax: Any | None = None
        best_key: tuple[int, float] = (9, 9999.0)
        title_matches: list[Any] = []
        want_title = target_title.strip()
        for ax_win in ax_wins:
            ax_title = str(ax_get(ax_win, kAXTitleAttribute) or "").strip()
            if exclude_main and (
                ax_title in MAIN_WINDOW_TITLES
                or ax_title in EXCLUDED_MAIN_WINDOW_TITLES
                or (want_title and ax_title and ax_title != want_title)
            ):
                continue
            pos = axvalue_to_point(ax_get(ax_win, kAXPositionAttribute))
            size = axvalue_to_size(ax_get(ax_win, kAXSizeAttribute))
            if pos is not None and size is not None:
                dist = (
                    abs(pos[0] - target_bounds.x)
                    + abs(pos[1] - target_bounds.y)
                    + abs(size[0] - target_bounds.width)
                    + abs(size[1] - target_bounds.height)
                )
                if dist <= 44.0:
                    mismatch = 0 if (want_title and ax_title == want_title) else 1
                    cand_key = (mismatch, dist)
                    if cand_key < best_key:
                        best_key = cand_key
                        best_ax = ax_win
            elif want_title and ax_title == want_title:
                title_matches.append(ax_win)
        if best_ax is not None:
            return best_ax
        if len(title_matches) == 1:
            return title_matches[0]
    except Exception:
        return None
    return None


def _raise_window_by_id(pid: int, target_win: dict[str, Any]) -> None:
    if (
        is_routed_backend_available()
        and not is_in_foreground_lease()
        and is_live_wechat_pid(pid)
    ):
        return
    ax_win = _find_matching_ax_window(
        pid, target_win["bounds"], str(target_win.get("title") or "")
    )
    if ax_win is not None:
        try:
            AXUIElementPerformAction(ax_win, kAXRaiseAction)
            AXUIElementSetAttributeValue(ax_win, kAXMainAttribute, True)
            time.sleep(0.08)
        except Exception:
            pass


def ensure_main_window_frontmost(
    pid: int,
    main_wid: int,
    main_bounds: Rect | None = None,
    main_title: str = "Weixin",
) -> bool:
    """
    Raise the main WeChat window when an auxiliary window (such as a pre-existing
    user `Chat History` viewer) is ordered ahead of it, preventing wheel/click occlusion.
    """
    try:
        wins = list_wechat_windows(pid)
    except Exception:
        return False
    if not wins or wins[0]["window_id"] == main_wid:
        return False
    main_w = next((w for w in wins if w["window_id"] == main_wid), None)
    if main_w is None and main_bounds is not None:
        main_w = {"window_id": main_wid, "title": main_title, "bounds": main_bounds}
    if main_w is None:
        return False
    _raise_window_by_id(pid, main_w)
    invalidate_main_window_cache()
    return True


def _is_point_unoccluded_for_window(
    wins: list[dict[str, Any]], target_wid: int, sx: float, sy: float
) -> bool:
    for w in wins:
        if w["window_id"] == target_wid:
            return bool(w["bounds"].contains_point(sx, sy))
        if w.get("layer", 0) == 0 and w["bounds"].contains_point(sx, sy):
            return False
    return False


def _close_owned_popup_window(
    pid: int, popup_wid: int, main_wid: int, last_popup_info: dict[str, Any]
) -> None:
    """
    Guarantee closure of a newly opened `Chat History` popup (`popup_wid != main_wid`)
    via 3-stage escalation: (1) title-bar focus + Escape, (2) AXCloseButton AXPress,
    (3) traffic-light close button / verified-frontmost Cmd+W.
    """
    _ = last_popup_info
    if popup_wid == main_wid:
        return

    def _get_live_popup() -> dict[str, Any] | None:
        for w in list_wechat_windows(pid):
            if w["window_id"] == popup_wid:
                return w
        return None

    def _gone() -> bool | None:
        return True if _get_live_popup() is None else None

    wins1 = list_wechat_windows(pid)
    live = next((w for w in wins1 if w["window_id"] == popup_wid), None)
    if live is None:
        return

    def _try_ax_close_button() -> bool:
        cur_live = _get_live_popup()
        if cur_live is None:
            return True
        ax_win = _find_matching_ax_window(
            pid,
            cur_live["bounds"],
            str(cur_live.get("title") or ""),
            exclude_main=True,
        )
        if ax_win is not None:
            try:
                close_btn = ax_get(ax_win, kAXCloseButtonAttribute)
                if close_btn is not None:
                    AXUIElementPerformAction(close_btn, kAXPressAction)
                    if poll_until(_gone, timeout=0.48, interval=0.06, sleep_first=True):
                        return True
            except Exception:
                pass
        return _get_live_popup() is None

    prefer_bg_close = (
        is_routed_backend_available()
        and not is_in_foreground_lease()
        and is_live_wechat_pid(pid)
    )
    if prefer_bg_close and _try_ax_close_button():
        return

    with target_window_context(pid, popup_wid):
        # Stage 1: click popup title bar safely (only if unoccluded) + press Escape when frontmost
        b1: Rect = live["bounds"]
        if _is_point_unoccluded_for_window(wins1, popup_wid, b1.center[0], b1.y + 14.0):
            with passive_click_context():
                click_screen_point(b1.center[0], b1.y + 14.0)
            time.sleep(0.06)
        cur_wins = list_wechat_windows(pid)
        if prefer_bg_close or (cur_wins and cur_wins[0]["window_id"] == popup_wid):
            press_escape()
            if poll_until(_gone, timeout=0.48, interval=0.06, sleep_first=True):
                return

        # Stage 2: AXCloseButton press (focus-independent; strictly excludes main window)
        if _try_ax_close_button():
            return

        # Stage 3: traffic-light red close button + verified-frontmost Cmd+W (never touches main window)
        wins3 = list_wechat_windows(pid)
        live = next((w for w in wins3 if w["window_id"] == popup_wid), None)
        if live is None:
            return
        b3: Rect = live["bounds"]
        if (
            prefer_bg_close or (wins3 and wins3[0]["window_id"] == popup_wid)
        ) and _is_point_unoccluded_for_window(
            wins3, popup_wid, b3.x + 14.0, b3.y + 14.0
        ):
            click_screen_point(b3.x + 14.0, b3.y + 14.0)
            if poll_until(_gone, timeout=0.40, interval=0.06, sleep_first=True):
                return

        wins4 = list_wechat_windows(pid)
        live = next((w for w in wins4 if w["window_id"] == popup_wid), None)
        if live is not None:
            b4: Rect = live["bounds"]
            if _is_point_unoccluded_for_window(
                wins4, popup_wid, b4.center[0], b4.y + 14.0
            ):
                click_screen_point(b4.center[0], b4.y + 14.0)
                time.sleep(0.08)
            cur_wins = list_wechat_windows(pid)
            if prefer_bg_close or (cur_wins and cur_wins[0]["window_id"] == popup_wid):
                send_key_with_modifiers(KEY_W, Quartz.kCGEventFlagMaskCommand)
                poll_until(_gone, timeout=0.40, interval=0.06, sleep_first=True)


def _scroll_popup_to_top(
    pid: int,
    popup_wid: int,
    initial_snap: WindowSnapshot,
    content_area: Rect,
    upward_sign: int,
) -> WindowSnapshot:
    snap = initial_snap
    last_sig = compute_region_signature(
        snap.image_1x, content_area, grid_size=(64, 64), insets=(8, 6, 22, 6)
    )
    for _ in range(12):
        center = snap.rect_to_screen_center(content_area)
        for burst in range(3):
            post_scroll(center, upward_sign * 80)
            if burst < 2:
                time.sleep(0.015)
        time.sleep(0.10)
        live = next(
            (w for w in list_wechat_windows(pid) if w["window_id"] == popup_wid),
            None,
        )
        if live is None:
            break
        snap = capture_window(live)
        sig = compute_region_signature(
            snap.image_1x, content_area, grid_size=(64, 64), insets=(8, 6, 22, 6)
        )
        if signatures_match(sig, last_sig):
            break
        last_sig = sig
    return snap


def open_forwarded_card_popup(
    pid: int,
    main_wid: int,
    host_snapshot: WindowSnapshot,
    click_point: tuple[float, float],
    expected_title: str,
    *,
    ensure_host_front: bool = True,
) -> tuple[dict[str, Any], WindowSnapshot, bool] | None:
    """
    Click a forwarded `Chat History` card at window-local `click_point` inside `host_snapshot`
    and poll for the opened/refreshed `ChatHistoryWindow`, returning `(popup_win, snap, owned_by_us)`.
    """
    host_wid = host_snapshot.window_id
    if ensure_host_front and host_wid == main_wid:
        ensure_main_window_frontmost(
            pid, main_wid, host_snapshot.bounds, host_snapshot.title
        )
    pre_wins = list_wechat_windows(pid)
    pre_wids = {w["window_id"] for w in pre_wins}
    pre_host_z = next(
        (idx for idx, w in enumerate(pre_wins) if w["window_id"] == host_wid),
        len(pre_wins),
    )

    pre_hist_state: dict[int, tuple[str, int, bytes]] = {}
    for z_idx, w in enumerate(pre_wins):
        wid = w["window_id"]
        if wid == main_wid or not is_chat_history_window_title(w["title"]):
            continue
        try:
            ws = capture_window(w)
            full_r = Rect(0.0, 0.0, float(ws.image_1x.width), float(ws.image_1x.height))
            sig = compute_region_signature(ws.image_1x, full_r, grid_size=(48, 48))
        except Exception as exc:
            if find_wechat_operation_error(exc) is not None:
                raise
            sig = b""
        pre_hist_state[wid] = (w["title"], z_idx, sig)

    sx, sy = host_snapshot.to_screen_point(*click_point)
    with target_window_context(pid, host_wid):
        click_screen_point(sx, sy)

    start_t = time.monotonic()
    poll_ticks = {"n": 0}

    def _probe_popup() -> tuple[dict[str, Any], WindowSnapshot, bool] | None:
        poll_ticks["n"] += 1
        wins = list_wechat_windows(pid)
        # Priority 1: brand-new layer-0 Chat History window (`owned_by_us = True`)
        for w in wins:
            wid = w["window_id"]
            if wid in pre_wids or wid == main_wid:
                continue
            if w["bounds"].width < 260.0 or w["bounds"].height < 220.0:
                continue
            snap = capture_window(w)
            w_title = w["title"].strip()
            if is_chat_history_window_title(w_title):
                return (w, snap, True)
            hdr_boxes = ocr_region(
                snap, Rect(0.0, 0.0, float(snap.image_1x.width), 58.0)
            )
            hdr_txt = " ".join(b.text.strip() for b in hdr_boxes if b.text.strip())
            if is_chat_history_window_title(hdr_txt) or (
                hdr_txt
                and expected_title
                and SequenceMatcher(
                    None, hdr_txt.casefold(), expected_title.casefold()
                ).ratio()
                >= 0.58
            ):
                return (w, snap, True)

        # Priority 2: pre-existing Chat History window raised/refreshed (`owned_by_us = False`)
        elapsed = time.monotonic() - start_t
        if pre_hist_state and (elapsed >= 0.24 or poll_ticks["n"] >= 3):
            cur_host_z = next(
                (i for i, w in enumerate(wins) if w["window_id"] == host_wid),
                len(wins),
            )
            for z_idx, w in enumerate(wins):
                wid = w["window_id"]
                if wid not in pre_hist_state:
                    continue
                if wid != host_wid and z_idx >= cur_host_z:
                    continue
                old_title, old_z, old_sig = pre_hist_state[wid]
                snap = capture_window(w)
                full_r = Rect(0.0, 0.0, float(snap.image_1x.width), float(snap.image_1x.height))
                new_sig = compute_region_signature(snap.image_1x, full_r, grid_size=(48, 48))
                title_changed = w["title"].strip() != old_title.strip()
                sig_changed = bool(old_sig) and not signatures_match(
                    new_sig, old_sig, max_mean_diff=0.25, max_channel_diff=24
                )
                was_behind_host = old_z > pre_host_z
                did_not_occlude_click = not w["bounds"].contains_point(sx, sy)
                title_matches_card = bool(expected_title) and (
                    SequenceMatcher(
                        None, w["title"].strip().casefold(), expected_title.casefold()
                    ).ratio()
                    >= 0.65
                )
                if (
                    title_changed
                    or sig_changed
                    or (
                        wid != host_wid
                        and title_matches_card
                        and (was_behind_host or did_not_occlude_click)
                    )
                ):
                    return (w, snap, False)
        return None

    found = poll_until(_probe_popup, timeout=1.8, interval=0.08, sleep_first=True)
    if (
        found is not None
        and found[2]
        and "PYTEST_CURRENT_TEST" not in os.environ
        and is_live_wechat_pid(pid)
    ):
        # Allow macOS / Qt new-window open animation (~160ms) to finish painting before OCR.
        p_win, p_snap, p_owned = found
        full_r0 = Rect(0.0, 0.0, float(p_snap.image_1x.width), float(p_snap.image_1x.height))
        sig0 = compute_region_signature(p_snap.image_1x, full_r0, grid_size=(48, 48))
        for _ in range(3):
            time.sleep(0.12)
            live_w = next(
                (w for w in list_wechat_windows(pid) if w["window_id"] == p_win["window_id"]),
                None,
            )
            if live_w is None:
                break
            p_win = live_w
            p_snap = capture_window(live_w)
            full_r1 = Rect(0.0, 0.0, float(p_snap.image_1x.width), float(p_snap.image_1x.height))
            sig1 = compute_region_signature(p_snap.image_1x, full_r1, grid_size=(48, 48))
            if signatures_match(sig0, sig1, max_mean_diff=1.0, max_channel_diff=16):
                break
            sig0 = sig1
        found = (p_win, p_snap, p_owned)
    return found


def expand_forwarded_card(
    pid: int,
    main_snapshot: WindowSnapshot,
    message_area: Rect,
    card: DetectedForwardedCard,
    upward_sign: int,
    *,
    max_messages: int = MAX_FORWARDED_MESSAGES,
    max_scrolls: int = MAX_FORWARDED_SCROLLS,
) -> ForwardedExpansionResult:
    """
    Click a detected forwarded `Chat History` card in `main_snapshot`, extract up to
    `max_messages` chronological entries from the popup viewer, and guarantee cleanup
    in `finally` without closing any pre-existing user window.
    """
    _ = message_area
    main_wid = main_snapshot.window_id
    focus_guard = require_foreground_session(
        pid,
        reason="expand_forwarded_popup",
        allow_hid_input=False,
        activate_on_enter=False,
    )
    focus_guard.__enter__()
    try:
        found = open_forwarded_card_popup(
            pid,
            main_wid,
            main_snapshot,
            card.click_point,
            card.title,
            ensure_host_front=True,
        )
    except BaseException:
        focus_guard.__exit__(None, None, None)
        raise
    if found is None:
        focus_guard.__exit__(None, None, None)
        invalidate_main_window_cache()
        return ForwardedExpansionResult(
            title=card.title,
            messages=[],
            truncated=True,
            error="Timed out waiting for WeChat forwarded Chat History window to open",
        )

    popup_win, psnap, owned_by_us = found
    popup_wid = popup_win["window_id"]
    resolved_title = (
        popup_win["title"].strip()
        if is_chat_history_window_title(popup_win["title"])
        else card.title
    )

    collected: list[ForwardedSubMessage] = []
    truncated = False
    error_msg: str | None = None

    popup_ctx = target_window_context(pid, popup_wid)
    popup_ctx.__enter__()
    try:
        content_area = detect_popup_content_area(psnap.image_1x)
        eff_up_sign = upward_sign if upward_sign in (1, -1) else 1
        if not owned_by_us:
            psnap = _scroll_popup_to_top(
                pid, popup_wid, psnap, content_area, eff_up_sign
            )
            content_area = detect_popup_content_area(psnap.image_1x)

        downward_sign = -eff_up_sign
        polarity_probed = _wx_ax._CACHED_UPWARD_SCROLL_SIGN is not None
        last_size = psnap.image_1x.size
        last_sig: bytes | None = None
        prev_profile: list[Any] | None = None
        cached_image_1x: Image.Image | None = None
        cached_boxes: list[OCRTextBox] = []
        cached_area = content_area
        cached_initial_sender = "UNKNOWN"
        cached_at_top = True
        last_entry_open = False
        last_open_raw: _PopupRawEntry | None = None
        last_sender = "UNKNOWN"
        moved_any = False
        unchanged = 0
        scrolls = 0

        while True:
            check_cancelled()
            cur_sig = compute_region_signature(
                psnap.image_1x,
                content_area,
                grid_size=(96, 96),
                insets=(10, 6, 24, 6),
            )
            same_frame = signatures_match(cur_sig, last_sig)
            if same_frame:
                unchanged += 1
                cur_profile = prev_profile
            else:
                unchanged = 0
                cur_profile = compute_row_profile(psnap.image_1x, content_area)
                if last_sig is not None:
                    moved_any = True

            at_bottom = same_frame and (not moved_any or unchanged >= 2)
            at_top_frame = scrolls == 0 and not moved_any

            if last_sig is None or not same_frame:
                # Always OCR the full moved popup `content_area` directly (~100ms on ANE):
                # unlike the main chat's 2D alternating green/gray bubbles, the single-column
                # `Chat History` list has uniform background and constant 18pt line pitch,
                # where 1D row-profile shift estimation can alias across paragraphs.
                cached_boxes = ocr_region(psnap, content_area)
                cached_image_1x = psnap.image_1x
                cached_area = content_area
                cached_initial_sender = last_sender
                cached_at_top = at_top_frame

                orphans, raw_entries, body_right = parse_popup_frame_entries(
                    psnap.image_1x,
                    content_area,
                    cached_boxes,
                    initial_sender=last_sender,
                    at_top=at_top_frame,
                    at_bottom=at_bottom,
                )

                frame_subs = [e.to_sub_message() for e in raw_entries]

                if (
                    orphans
                    and collected
                    and last_entry_open
                    and last_open_raw is not None
                ):
                    # Stitch leading orphans onto `collected[-1]` ONLY when `collected[-1]`'s
                    # header scrolled off the top (so NO entry in `frame_subs` matches
                    # `collected[-1]`) AND the orphan text is not the tail of an earlier
                    # already-collected message scrolling off the top edge.
                    header_still_visible = any(
                        _sub_messages_match(collected[-1], sub)
                        for sub in frame_subs
                    )
                    if not header_still_visible:
                        prev_tail = (
                            last_open_raw.body_lines[-1]
                            if last_open_raw.body_lines
                            else None
                        )
                        cand_joined = _join_continuation_text(
                            "", orphans, content_area, body_right
                        )
                        cand_compact = re.sub(r"\s+", "", cand_joined)
                        from_earlier_entry = bool(cand_compact) and any(
                            cand_compact in re.sub(r"\s+", "", prev_m.text)
                            for prev_m in collected[:-1]
                        )
                        if not from_earlier_entry:
                            collected[-1].text = _join_continuation_text(
                                collected[-1].text,
                                orphans,
                                content_area,
                                body_right,
                                prev_tail_box=prev_tail,
                            )
                            if not frame_subs:
                                last_open_raw.body_lines = list(orphans)

                if frame_subs:
                    collected, _ = merge_newer_forwarded_messages(
                        collected, frame_subs
                    )
                    last_raw = raw_entries[-1]
                    last_entry_open = not last_raw.is_closed
                    last_open_raw = last_raw if last_entry_open else None
                    last_sender = last_raw.sender
            elif at_bottom and cached_image_1x is not None:
                # Re-parse the final stationary bottom frame with `at_bottom=True` (zero extra OCR)
                # so any short bottom-edge entries deferred by `not at_bottom` and any tail
                # `[Image / non-text media]` visual block are finalized cleanly.
                _, bottom_entries, _ = parse_popup_frame_entries(
                    cached_image_1x,
                    cached_area,
                    cached_boxes,
                    initial_sender=cached_initial_sender,
                    at_top=cached_at_top,
                    at_bottom=True,
                )
                if bottom_entries:
                    bottom_subs = [e.to_sub_message() for e in bottom_entries]
                    collected, _ = merge_newer_forwarded_messages(
                        collected, bottom_subs
                    )
                last_entry_open = False

            if len(collected) > max_messages:
                collected = collected[:max_messages]
                truncated = True
                break
            if at_bottom:
                break
            if scrolls >= max_scrolls:
                truncated = True
                break

            last_sig = cur_sig
            prev_profile = cur_profile

            check_cancelled()
            step_px = _compute_popup_step_px(content_area)
            step_units = compute_scroll_lines(step_px, min_lines=1, max_lines=64)
            p_center = psnap.rect_to_screen_center(content_area)
            post_scroll(p_center, downward_sign * step_units)
            time.sleep(0.18)
            scrolls += 1
            report_progress(
                float(len(collected)),
                float(max_messages),
                f"Reading forwarded Chat History ({len(collected)} entries, {scrolls} screens)...",
            )

            live = next(
                (w for w in list_wechat_windows(pid) if w["window_id"] == popup_wid),
                None,
            )
            if live is None:
                if not collected:
                    error_msg = "Forwarded Chat History window closed unexpectedly"
                    truncated = True
                break
            psnap = capture_window(live)

            # Uncalibrated short-chat polarity safeguard: if first scroll did not move
            # at all and content reaches near the bottom edge, probe opposite wheel sign once.
            if (
                not polarity_probed
                and scrolls == 1
                and not moved_any
                and cached_boxes
                and max(b.rect.bottom for b in cached_boxes) >= content_area.bottom - 56.0
            ):
                polarity_probed = True
                probe_sig = compute_region_signature(
                    psnap.image_1x,
                    content_area,
                    grid_size=(96, 96),
                    insets=(10, 6, 24, 6),
                )
                if signatures_match(probe_sig, last_sig):
                    post_scroll(p_center, -downward_sign * step_units)
                    time.sleep(0.18)
                    live2 = next(
                        (
                            w
                            for w in list_wechat_windows(pid)
                            if w["window_id"] == popup_wid
                        ),
                        None,
                    )
                    if live2 is not None:
                        snap2 = capture_window(live2)
                        prof2 = compute_row_profile(snap2.image_1x, content_area)
                        dy_alt = (
                            estimate_vertical_shift(
                                cur_profile, prof2, max_shift_ratio=0.72
                            )
                            if cur_profile is not None
                            else 0
                        )
                        if dy_alt < -2:
                            downward_sign = -downward_sign
                            _wx_ax._CACHED_UPWARD_SCROLL_SIGN = -downward_sign
                            psnap = snap2

            if psnap.image_1x.size != last_size:
                last_size = psnap.image_1x.size
                content_area = detect_popup_content_area(psnap.image_1x)
                cached_boxes = []
    except Exception as exc:
        if find_wechat_operation_error(exc) is not None:
            raise
        logger.warning(
            "Error while reading forwarded Chat History popup (%r): %s",
            resolved_title,
            exc,
        )
        error_msg = str(exc)
        truncated = True
    finally:
        with uninterruptible_cleanup():
            popup_ctx.__exit__(None, None, None)
            try:
                if owned_by_us:
                    _close_owned_popup_window(pid, popup_wid, main_wid, popup_win)
                else:
                    main_live = next(
                        (w for w in list_wechat_windows(pid) if w["window_id"] == main_wid),
                        None,
                    )
                    if main_live is not None:
                        _raise_window_by_id(pid, main_live)
            finally:
                focus_guard.__exit__(None, None, None)
            invalidate_main_window_cache()

    # Drop any empty-text non-media stub entry if truncated mid-way, and assign 1-based `index`
    # on actionable items (`file`, `link`, `image`, `forwarded`) while leaving plain text untouched.
    cleaned = [m for m in collected if m.text.strip()]
    for idx_m, m in enumerate(cleaned, start=1):
        if m.kind is not None or m.is_forwarded:
            m.index = idx_m
    logger.info(
        "Expanded forwarded Chat History popup %r (owned_by_us=%s): %d sub-messages, truncated=%s, error=%r",
        resolved_title,
        owned_by_us,
        len(cleaned),
        truncated,
        error_msg,
    )
    return ForwardedExpansionResult(
        title=resolved_title,
        messages=cleaned,
        truncated=truncated,
        error=error_msg,
    )
