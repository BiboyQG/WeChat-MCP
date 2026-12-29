from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
import math
from operator import sub
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
from typing import Any, Literal, Never

import Quartz
import Vision
from PIL import Image, ImageChops

from .logging_config import logger
from .wechat_errors import WeChatOperationError, WindowCaptureError

MAIN_WINDOW_TITLES = frozenset({"Weixin", "微信", "WeChat"})
SEARCH_MSG_WINDOW_TITLES = frozenset(
    {
        "Search chat history",
        "搜索聊天记录",
        "搜尋聊天記錄",
    }
)
UNIQUE_CHAT_SEARCH_WINDOW_TITLES = frozenset(
    {
        "Search Chat History",
        "查找聊天内容",
        "尋找聊天內容",
    }
)
EXCLUDED_MAIN_WINDOW_TITLES = frozenset(
    {
        "Moments",
        "朋友圈",
        "Add Contacts",
        "添加朋友",
        "Send Friend Request",
        "申请添加朋友",
        "发送添加朋友申请",
        "Settings",
        "设置",
        "Select File",
        "选择文件",
        *SEARCH_MSG_WINDOW_TITLES,
        *UNIQUE_CHAT_SEARCH_WINDOW_TITLES,
    }
)

CHAT_HISTORY_WINDOW_TITLE_RE = re.compile(
    r"^(?:(?:Group\s+)?Chat\s+History(?:\s+for\s+.+)?|(?:.+的)?聊天[记記][录錄])$",
    re.IGNORECASE,
)
PER_CHAT_SEARCH_WINDOW_TITLE_RE = re.compile(
    r"^(?:"
    r"Chat\s+history\s+(?:of|with)\s+[\"“](?P<en_name>.+)[\"”]\s*(?:[（(]\s*(?P<en_cnt>\d+)\s*[)）])?"
    r"|(?:[与與]\s*)?[\"“「『](?P<zh_name>.+)[\"”」』](?:\s*[（(]\s*(?P<zh_cnt1>\d+)\s*[)）])?\s*的\s*聊天[记記][录錄]\s*(?:[（(]\s*(?P<zh_cnt2>\d+)\s*[)）])?"
    r")$",
    re.IGNORECASE,
)
AUX_PREVIEW_WINDOW_TITLE_RE = re.compile(
    r"^(?:WeChat|Weixin|微信)\s*\((?:Window|窗口|視窗)\)$",
    re.IGNORECASE,
)
SESSION_PICKER_WINDOW_TITLE_RE = re.compile(
    r"^(?:Weixin|WeChat|微信)\s*(?:Send\s+To|发送给|傳送給|分別傳送給|分别发送给)$",
    re.IGNORECASE,
)


def parse_per_chat_search_window_title(title: str) -> tuple[str, int | None] | None:
    """
    Parse a WeChat per-chat `Search Chat History` (`UniqueChatSearchMsgWindow`) title
    such as `'Chat history of "♿FinNLP@ACL♿"(5)'`, `'Chat history with "Leo"'`, or
    `'“相亲相爱一家人☺️”的聊天记录'`, returning `(true_unicode_chat_name, member_count)`.
    """
    cleaned = title.strip()
    if not cleaned:
        return None
    m = PER_CHAT_SEARCH_WINDOW_TITLE_RE.match(cleaned)
    if m is None:
        return None
    raw_name = (m.group("en_name") or m.group("zh_name") or "").strip()
    if not raw_name:
        return None
    cnt_raw = m.group("en_cnt") or m.group("zh_cnt1") or m.group("zh_cnt2")
    cnt = int(cnt_raw) if cnt_raw is not None else None
    return (raw_name, cnt)


def is_per_chat_search_window_title(title: str) -> bool:
    """Return True when `title` belongs to a per-chat `Search Chat History` window."""
    cleaned = " ".join(title.strip().split())
    if not cleaned:
        return False
    return (
        cleaned in UNIQUE_CHAT_SEARCH_WINDOW_TITLES
        or parse_per_chat_search_window_title(title) is not None
    )


def is_chat_history_window_title(title: str) -> bool:
    """Return True when `title` matches a WeChat forwarded `Chat History` / `Group Chat History` / `聊天记录` viewer window."""
    cleaned = title.strip()
    if not cleaned or is_per_chat_search_window_title(cleaned):
        return False
    return bool(CHAT_HISTORY_WINDOW_TITLE_RE.match(cleaned))


def is_aux_preview_window_title(title: str) -> bool:
    """Return True when `title` matches WeChat's built-in file/web viewer window (`'WeChat (Window)'`)."""
    cleaned = title.strip()
    return bool(cleaned) and bool(AUX_PREVIEW_WINDOW_TITLE_RE.match(cleaned))


def is_session_picker_window_title(title: str) -> bool:
    """Return True when `title` matches a suffixed `SessionPickerWindow` title (e.g. `'WeixinSend To'`)."""
    cleaned = title.strip()
    return bool(cleaned) and bool(SESSION_PICKER_WINDOW_TITLE_RE.match(cleaned))


def is_search_msg_window_title(title: str, *, case_insensitive: bool = False) -> bool:
    """Return True when `title` matches WeChat's standalone `Search chat history` (`SearchMsgWindow`) title."""
    cleaned = " ".join(title.strip().split())
    if not cleaned or is_per_chat_search_window_title(cleaned):
        return False
    if cleaned in SEARCH_MSG_WINDOW_TITLES:
        return True
    if case_insensitive:
        lowered = cleaned.casefold()
        return any(t.casefold() == lowered for t in SEARCH_MSG_WINDOW_TITLES)
    return False


def is_excluded_main_window_title(title: str) -> bool:
    """Return True when `title` belongs to a known auxiliary, search, picker, preview, or forwarded-history WeChat window."""
    cleaned = title.strip()
    return (
        cleaned in EXCLUDED_MAIN_WINDOW_TITLES
        or is_per_chat_search_window_title(cleaned)
        or is_chat_history_window_title(cleaned)
        or is_aux_preview_window_title(cleaned)
        or is_search_msg_window_title(cleaned)
        or is_session_picker_window_title(cleaned)
    )


@dataclass(frozen=True)
class Rect:
    """Axis-aligned rectangle in logical points (top-left origin)."""

    x: float
    y: float
    width: float
    height: float

    @property
    def right(self) -> float:
        return self.x + self.width

    @property
    def bottom(self) -> float:
        return self.y + self.height

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.width / 2.0, self.y + self.height / 2.0)

    def contains_point(self, px: float, py: float) -> bool:
        return self.x <= px <= self.right and self.y <= py <= self.bottom

    def intersection_area(self, other: Rect) -> float:
        ix0 = max(self.x, other.x)
        iy0 = max(self.y, other.y)
        ix1 = min(self.right, other.right)
        iy1 = min(self.bottom, other.bottom)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        return (ix1 - ix0) * (iy1 - iy0)

    def iou(self, other: Rect) -> float:
        ix0 = max(self.x, other.x)
        iy0 = max(self.y, other.y)
        ix1 = min(self.right, other.right)
        iy1 = min(self.bottom, other.bottom)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        inter = (ix1 - ix0) * (iy1 - iy0)
        union = self.width * self.height + other.width * other.height - inter
        return inter / union if union > 0.0 else 0.0

    def clamp(self, max_w: float, max_h: float) -> Rect:
        x0 = max(0.0, min(self.x, max_w))
        y0 = max(0.0, min(self.y, max_h))
        x1 = max(x0, min(self.right, max_w))
        y1 = max(y0, min(self.bottom, max_h))
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def union(self, other: Rect) -> Rect:
        return rect_union(self, other)


def rect_union(a: Rect, b: Rect) -> Rect:
    """Return the bounding rectangle enclosing both `a` and `b`."""
    x0 = min(a.x, b.x)
    y0 = min(a.y, b.y)
    x1 = max(a.right, b.right)
    y1 = max(a.bottom, b.bottom)
    return Rect(x0, y0, max(0.0, x1 - x0), max(0.0, y1 - y0))


@dataclass(frozen=True)
class OCRTextBox:
    """Single recognized text line in window-local logical points."""

    text: str
    rect: Rect
    confidence: float


@dataclass(frozen=True)
class WindowSnapshot:
    """Captured macOS window at both native Retina DPI and 1x logical point scale."""

    window_id: int
    title: str
    bounds: Rect
    cg_image: Any
    image_1x: Image.Image

    def to_screen_point(self, local_x: float, local_y: float) -> tuple[float, float]:
        """Convert window-local logical coordinates to global macOS screen points."""
        return (self.bounds.x + local_x, self.bounds.y + local_y)

    def rect_to_screen_center(self, local_rect: Rect) -> tuple[float, float]:
        cx, cy = local_rect.center
        return self.to_screen_point(cx, cy)


@dataclass(frozen=True)
class MainWindowLayout:
    """Dynamically detected structural regions of the WeChat main window."""

    window_size: tuple[int, int]
    nav_rail: Rect
    sidebar_search_bar: Rect
    sidebar_list: Rect
    chat_pane: Rect
    chat_header: Rect | None
    message_area: Rect | None
    composer_area: Rect | None
    docked_panel: Rect | None = None


WINDOW_SHARING_DISABLED_HINT = (
    "Disable 'Hide current window when taking screenshot' in WeChat "
    "(微信 -> 设置 -> 快捷键 -> 截图时隐藏当前窗口, or trigger and cancel one WeChat "
    "screenshot / restart WeChat to reset a stuck sharingType=0 state), and check "
    "whether enterprise DLP or anti-screen-capture software forces NSWindowSharingNone."
)


def ensure_screen_recording_permission() -> None:
    """Raise WeChatOperationError if macOS Screen Recording permission is missing."""
    if not Quartz.CGPreflightScreenCaptureAccess():
        raise WeChatOperationError(
            "screen_recording_denied",
            (
                "macOS Screen Recording permission is required for WeChat-MCP vision "
                "detection. Enable it in System Settings -> Privacy & Security -> "
                "Screen Recording for your terminal application, then restart the terminal."
            ),
        )


def _iter_visible_wechat_cgwindows(pid: int) -> Iterator[dict[str, Any]]:
    """Yield visible on-screen CGWindow metadata dicts owned by `pid` (`alpha > 0.01`)."""
    options = (
        Quartz.kCGWindowListOptionOnScreenOnly
        | Quartz.kCGWindowListExcludeDesktopElements
    )
    raw_windows = (
        Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    )
    for win in raw_windows:
        if win.get("kCGWindowOwnerPID") != pid:
            continue
        if float(win.get("kCGWindowAlpha", 1.0)) <= 0.01:
            continue
        raw_id = win.get("kCGWindowNumber")
        if raw_id is None:
            continue
        bounds = win.get("kCGWindowBounds") or {}
        raw_sharing = win.get("kCGWindowSharingState")
        yield {
            "window_id": int(raw_id),
            "title": str(win.get("kCGWindowName") or ""),
            "layer": int(win.get("kCGWindowLayer", 0)),
            "sharing_state": 1 if raw_sharing is None else int(raw_sharing),
            "bounds": Rect(
                x=float(bounds.get("X", 0.0)),
                y=float(bounds.get("Y", 0.0)),
                width=float(bounds.get("Width", 0.0)),
                height=float(bounds.get("Height", 0.0)),
            ),
        }


def list_all_wechat_cgwindows(
    pid: int,
    *,
    min_width: float = 40.0,
    min_height: float = 24.0,
    exclude_window_ids: set[int] | frozenset[int] = frozenset(),
) -> list[dict[str, Any]]:
    """
    Return visible WeChat CGWindows across all non-negative layers (`layer >= 0`),
    preserving Quartz top-to-bottom z-order without filtering by window title.
    """
    return [
        win
        for win in _iter_visible_wechat_cgwindows(pid)
        if win["layer"] >= 0
        and win["window_id"] not in exclude_window_ids
        and win["bounds"].width >= min_width
        and win["bounds"].height >= min_height
    ]


def find_wechat_window_by_id(pid: int, window_id: int) -> dict[str, Any] | None:
    """Locate a visible WeChat CGWindow by its exact `window_id` across all layers."""
    for win in _iter_visible_wechat_cgwindows(pid):
        if win["window_id"] == window_id and win["layer"] >= 0:
            return win
    return None


def list_wechat_windows(pid: int) -> list[dict[str, Any]]:
    """Return visible standard (layer-0) CGWindow dictionaries belonging to WeChat."""
    out: list[dict[str, Any]] = []
    for win in _iter_visible_wechat_cgwindows(pid):
        if win["layer"] != 0:
            continue
        b: Rect = win["bounds"]
        min_w, min_h = (
            (32.0, 32.0)
            if is_per_chat_search_window_title(win["title"])
            else (120.0, 80.0)
        )
        if b.width >= min_w and b.height >= min_h:
            out.append(
                {
                    "window_id": win["window_id"],
                    "title": win["title"],
                    "bounds": b,
                }
            )
    return out


def get_active_display_bounds() -> list[Rect]:
    """Return logical Quartz bounds (`Rect`, top-left origin) of all active displays."""
    try:
        err, disp_ids, cnt = Quartz.CGGetActiveDisplayList(32, None, None)
        if err != 0 or not disp_ids:
            return []
        rects: list[Rect] = []
        for disp_id in list(disp_ids)[: int(cnt)]:
            b = Quartz.CGDisplayBounds(disp_id)
            w = float(b.size.width)
            h = float(b.size.height)
            if w > 0.0 and h > 0.0:
                rects.append(Rect(float(b.origin.x), float(b.origin.y), w, h))
        return rects
    except Exception:  # noqa: BLE001
        return []


_ORIG_GET_ACTIVE_DISPLAY_BOUNDS = get_active_display_bounds


def select_target_display(
    anchor_bounds: Rect | None,
    displays: Sequence[Rect],
) -> Rect | None:
    """Pick the active display hosting `anchor_bounds` (falling back to primary display)."""
    if not displays:
        return None
    if anchor_bounds is not None:
        best_disp = max(displays, key=lambda d: anchor_bounds.intersection_area(d))
        if anchor_bounds.intersection_area(best_disp) > 0.0:
            return best_disp
        acx, acy = anchor_bounds.center
        for d in displays:
            if d.contains_point(acx, acy):
                return d
    for d in displays:
        if d.x <= 0.0 < d.right and d.y <= 0.0 < d.bottom:
            return d
    return displays[0]


def is_window_geometry_usable(
    bounds: Rect,
    displays: Sequence[Rect],
    *,
    min_width: float = 420.0,
    min_height: float = 420.0,
    min_visible_ratio: float = 0.60,
    top_chrome_height: float = 160.0,
) -> bool:
    """
    Return True when `bounds` is expanded (`>= min_width x min_height`) and its center
    plus top search/tab chrome sit visibly on an active display (rejecting Stage Manager
    side-strip thumbnails and off-screen frames left behind by disconnected monitors).
    """
    if bounds.width < min_width or bounds.height < min_height:
        return False
    if not displays:
        return True
    area = bounds.width * bounds.height
    if area <= 0.0:
        return False
    vis_area = min(area, sum(bounds.intersection_area(d) for d in displays))
    if (vis_area / area) < min_visible_ratio:
        return False
    cx, cy = bounds.center
    center_disp = next((d for d in displays if d.contains_point(cx, cy)), None)
    if center_disp is None or bounds.y < center_disp.y - 4.0:
        return False
    top_h = min(top_chrome_height, bounds.height)
    top_r = Rect(bounds.x, bounds.y, bounds.width, top_h)
    top_area = top_r.width * top_r.height
    if top_area > 0.0:
        top_vis = min(top_area, sum(top_r.intersection_area(d) for d in displays))
        if (top_vis / top_area) < 0.85:
            return False
    return True


def compute_target_window_origin(
    target_size: tuple[float, float],
    anchor_bounds: Rect | None,
    displays: Sequence[Rect],
) -> tuple[float, float] | None:
    """Compute a notch- and margin-safe `(x, y)` origin for `target_size` on `anchor_bounds`'s display."""
    disp = select_target_display(anchor_bounds, displays)
    if disp is None:
        return None
    tw, th = float(target_size[0]), float(target_size[1])
    top_margin = 44.0
    side_margin = 16.0
    bottom_margin = 16.0
    if anchor_bounds is not None and anchor_bounds.intersection_area(disp) > 0.0:
        raw_x = anchor_bounds.center[0] - tw * 0.5
        raw_y = anchor_bounds.center[1] - th * 0.5
    else:
        raw_x = disp.center[0] - tw * 0.5
        raw_y = disp.center[1] - th * 0.5
    min_x = disp.x + side_margin
    max_x = max(min_x, disp.right - side_margin - tw)
    min_y = disp.y + top_margin
    max_y = max(min_y, disp.bottom - bottom_margin - th)
    dest_x = float(round(max(min_x, min(max_x, raw_x))))
    dest_y = float(round(max(min_y, min(max_y, raw_y))))
    return (dest_x, dest_y)


def find_wechat_window_by_title(pid: int, title: str) -> dict[str, Any] | None:
    """Locate a visible WeChat window whose title matches exactly."""
    for win in list_wechat_windows(pid):
        if win["title"] == title:
            return win
    return None


def list_wechat_overlay_windows(
    pid: int,
    min_width: float = 60.0,
    min_height: float = 32.0,
    include_aux_layer0: bool = True,
    exclude_window_ids: set[int] | frozenset[int] = frozenset(),
) -> list[dict[str, Any]]:
    """
    Return visible WeChat popup, context-menu, profile-card, or dialog CGWindows
    (`layer > 0`, plus optional non-main `layer == 0` auxiliary windows).
    """
    result: list[dict[str, Any]] = []
    for win in _iter_visible_wechat_cgwindows(pid):
        if win["window_id"] in exclude_window_ids:
            continue
        layer = win["layer"]
        if layer < 0:
            continue
        if layer == 0 and (
            not include_aux_layer0 or win["title"] in MAIN_WINDOW_TITLES
        ):
            continue
        bounds = win["bounds"]
        if bounds.width < min_width or bounds.height < min_height:
            continue
        result.append(win)
    return result


def find_search_popup_window(
    pid: int, main_bounds: Rect, min_height: float = 85.0
) -> dict[str, Any] | None:
    """
    Locate WeChat 4.x's floating global-search popover window (typically layer > 0).
    """
    # Default min_height=85 excludes collapsed-mode empty search input bars (~54pt);
    # callers dismissing any open search overlay pass min_height=40.
    candidates = [
        win
        for win in _iter_visible_wechat_cgwindows(pid)
        if win["layer"] > 0
        and win["bounds"].width >= 180.0
        and win["bounds"].height >= min_height
        and (
            main_bounds.x - 50.0
            <= win["bounds"].x
            <= main_bounds.x + main_bounds.width * 0.65
        )
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda w: w["bounds"].width * w["bounds"].height)


def _region_rgb_extrema(
    image_1x: Image.Image, rect: Rect
) -> tuple[tuple[int, int], ...] | None:
    clamped = rect.clamp(float(image_1x.width), float(image_1x.height))
    x0 = int(clamped.x)
    y0 = int(clamped.y)
    x1 = min(image_1x.width, int(clamped.right) + 1)
    y1 = min(image_1x.height, int(clamped.bottom) + 1)
    if x1 <= x0 or y1 <= y0:
        return None
    crop = image_1x.crop((x0, y0, x1, y1))
    if crop.mode != "RGB":
        crop = crop.convert("RGB")
    return crop.getextrema()


def max_region_brightness(image_1x: Image.Image, rect: Rect) -> int:
    """Return the peak channel intensity [0..255] inside rect on a 1x RGB image."""
    extrema = _region_rgb_extrema(image_1x, rect)
    return 0 if extrema is None else max(hi for _, hi in extrema)


def min_region_channel(image_1x: Image.Image, rect: Rect) -> int:
    """Return the minimum channel intensity [0..255] inside rect on a 1x RGB image."""
    extrema = _region_rgb_extrema(image_1x, rect)
    return 255 if extrema is None else min(lo for lo, _ in extrema)


def compute_region_signature(
    image_1x: Image.Image,
    rect: Rect,
    *,
    grid_size: tuple[int, int] = (64, 24),
    insets: tuple[int, int, int, int] = (6, 4, 6, 6),
) -> bytes:
    """
    Compute a downsampled 1x RGB pixel signature for `rect` after clamping to
    `image_1x` and applying `(left, top, right, bottom)` insets.
    """
    w, h = image_1x.size
    if w <= 0 or h <= 0 or grid_size[0] <= 0 or grid_size[1] <= 0:
        return b""
    clamped = rect.clamp(float(w), float(h))
    pad_l, pad_t, pad_r, pad_b = insets
    x0 = max(0, int(clamped.x) + pad_l)
    y0 = max(0, int(clamped.y) + pad_t)
    x1 = min(w, int(clamped.right) - pad_r)
    y1 = min(h, int(clamped.bottom) - pad_b)
    if x1 <= x0 or y1 <= y0:
        return b""
    crop = image_1x.crop((x0, y0, x1, y1))
    rgb = crop if crop.mode == "RGB" else crop.convert("RGB")
    return rgb.resize(grid_size, Image.Resampling.BILINEAR).tobytes()


def signatures_match(
    sig_a: bytes | None,
    sig_b: bytes | None,
    max_mean_diff: float = 0.018,
    max_channel_diff: int = 4,
    *,
    max_mae: float | None = None,
) -> bool:
    """
    Compare two downsampled RGB signature buffers while tolerating minor stationary
    compositor jitter (`<= 4` per-cell channel diff and `<= 0.018` mean diff by default)
    without misclassifying low-contrast Light Mode white-card or small-bubble scrolls.
    """
    if sig_a is None or sig_b is None:
        return False
    if sig_a == sig_b:
        return True
    n_bytes = len(sig_a)
    if n_bytes == 0 or n_bytes != len(sig_b):
        return False
    eff_max_mean = max_mean_diff if max_mae is None else max_mae
    if n_bytes % 3 == 0:
        n_px = n_bytes // 3
        img_a = Image.frombuffer("RGB", (n_px, 1), sig_a, "raw", "RGB", 0, 1)
        img_b = Image.frombuffer("RGB", (n_px, 1), sig_b, "raw", "RGB", 0, 1)
        diff = ImageChops.difference(img_a, img_b)
        max_d = max(hi for _, hi in diff.getextrema())
        if max_d > max_channel_diff:
            return False
        hist = diff.histogram()
        total_d = sum(
            i * (hist[i] + hist[256 + i] + hist[512 + i])
            for i in range(1, max_d + 1)
        )
        return (total_d / n_bytes) <= eff_max_mean
    diffs = list(map(abs, map(sub, sig_a, sig_b)))
    if max(diffs) > max_channel_diff:
        return False
    return (sum(diffs) / n_bytes) <= eff_max_mean


def find_box_matching_phrases(
    boxes: Iterable[OCRTextBox], phrases: Iterable[str]
) -> str | None:
    """
    Return `box.text.strip()` for the first OCR box containing any phrase in `phrases`
    (case-insensitive substring match), or `None` if no box matches.
    """
    folded_phrases = tuple(p.casefold() for p in phrases if p)
    if not folded_phrases:
        return None
    for box in boxes:
        stripped = box.text.strip()
        if not stripped:
            continue
        low = stripped.casefold()
        if any(phrase in low for phrase in folded_phrases):
            return stripped
    return None


def estimate_surrounding_luminance(image_1x: Image.Image, rect: Rect) -> float:
    """
    Estimate local background luminance [0..255] from the 2-4px ring immediately
    outside rect so both Dark Mode (bright text on dark bg) and Light Mode
    (dark text on light bg) resolve theme polarity accurately.
    """
    w, h = image_1x.size
    if w <= 0 or h <= 0:
        return 30.0
    clamped = rect.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x))
    y0 = max(0, int(clamped.y))
    x1 = min(w, int(clamped.right) + 1)
    y1 = min(h, int(clamped.bottom) + 1)

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return 30.0
    lums: list[float] = []

    step_x = max(1, (x1 - x0) // 10)
    sample_xs = range(x0, x1, step_x) if x1 > x0 else range(0)
    for dy in (-4, -2, 2, 4):
        sy = (y0 + dy) if dy < 0 else (y1 - 1 + dy)
        if 0 <= sy < h:
            for sx in sample_xs:
                r, g, b = px[sx, sy]
                lums.append((r + g + b) / 3.0)

    cy = min(h - 1, max(0, int(round(clamped.center[1]))))
    right_limit = max(1, w - 24)
    for dx in (4, 10, 16):
        sx = x1 - 1 + dx
        if 0 <= sx < right_limit:
            r, g, b = px[sx, cy]
            lums.append((r + g + b) / 3.0)

    if not lums:
        r, g, b = px[w // 2, h // 2]
        return (r + g + b) / 3.0

    lums.sort()
    return lums[len(lums) // 2]


def is_primary_text_box(
    image_1x: Image.Image,
    rect: Rect,
    dark_min_bright: int = 175,
    light_max_dark: int = 120,
) -> bool:
    """
    Determine whether an OCR text box represents high-contrast primary foreground text
    (e.g. chat header title, sidebar session title, or search result title) rather than
    dim secondary metadata (e.g. section headers, timestamps, or message previews),
    adapting automatically to Dark Mode and Light Mode backgrounds.
    """
    bg_lum = estimate_surrounding_luminance(image_1x, rect)
    if bg_lum >= 140.0:
        return min_region_channel(image_1x, rect) <= light_max_dark
    return max_region_brightness(image_1x, rect) >= dark_min_bright


def profile_vertical_pad(height: float) -> int:
    """Return vertical top/bottom inset (px) for `compute_row_profile` given viewport height."""
    return 4 if height < 96.0 else 8


def max_vertical_shift_for_profile(n: int, max_shift_ratio: float = 0.5) -> int:
    """
    Compute the maximum measurable vertical shift (px) for a row profile of length `n`,
    scaling minimum required overlap down proportionally on compact `<115px` viewports.
    """
    if n < 32:
        return 0
    clamped_ratio = max(0.25, min(0.75, max_shift_ratio))
    min_overlap = min(40, max(18, int(n * 0.35)))
    return min(1100, max(1, min(n - min_overlap, int(n * clamped_ratio))))


def compute_row_profile(
    image_1x: Image.Image, area: Rect, num_bands: int = 16
) -> list[tuple[float, ...]]:
    """
    Compute a 2D multi-band horizontal luminance profile (one `num_bands`-tuple per row)
    so narrow vs wide bubbles cannot alias during vertical scroll-shift estimation.
    """
    clamped = area.clamp(float(image_1x.width), float(image_1x.height))
    pad_x_l = 8 if clamped.width < 220.0 else 16
    pad_x_r = 12 if clamped.width < 220.0 else 24
    pad_y = profile_vertical_pad(clamped.height)
    x0 = max(0, int(clamped.x) + pad_x_l)
    y0 = max(0, int(clamped.y) + pad_y)
    x1 = min(image_1x.width, int(clamped.right) - pad_x_r)
    y1 = min(image_1x.height, int(clamped.bottom) - pad_y)
    if x1 - x0 < 8 or y1 - y0 < 8:
        return []

    crop = image_1x.crop((x0, y0, x1, y1))
    if crop.mode != "RGB":
        crop = crop.convert("RGB")
    raw = crop.tobytes()

    span_w = x1 - x0
    stride = span_w * 3
    bands = max(1, min(num_bands, span_w // 8 or 1))
    band_specs: list[tuple[int, int, int]] = []
    for b in range(bands):
        bx0 = (b * span_w) // bands
        bx1 = max(bx0 + 1, ((b + 1) * span_w) // bands)
        last_x = bx0 + ((bx1 - 1 - bx0) // 3) * 3
        cnt = (last_x - bx0) // 3 + 1
        band_specs.append((bx0 * 3, last_x * 3 + 3, cnt))

    _sum = sum
    return [
        tuple(
            [
                (
                    _sum(raw[roff + s0 : roff + s1 : 9])
                    + (_sum(raw[roff + s0 + 1 : roff + s1 : 9]) << 1)
                    + _sum(raw[roff + s0 + 2 : roff + s1 : 9])
                )
                / cnt
                for s0, s1, cnt in band_specs
            ]
        )
        for roff in range(0, (y1 - y0) * stride, stride)
    ]


def estimate_vertical_shift(
    profile_before: list[Any],
    profile_after: list[Any],
    *,
    max_shift_ratio: float = 0.5,
) -> int:
    """
    Estimate vertical pixel displacement dy such that profile_after[y + dy] ~= profile_before[y]
    using 2D multi-band mean-centered normalized cross-correlation (Pearson r).

    - dy > 0: content shifted DOWN on screen (viewport scrolled UP towards older items).
    - dy < 0: content shifted UP on screen (viewport scrolled DOWN towards newer items).
    - dy == 0: viewport did not move (at scroll boundary, blank region, or unrecoverable jump).
    """
    n = min(len(profile_before), len(profile_after))
    if n < 32:
        return 0

    first_elem = profile_before[0]
    k = len(first_elem) if isinstance(first_elem, tuple) else 1
    if k == 1:
        flat_a = [float(v[0] if isinstance(v, tuple) else v) for v in profile_before[:n]]
        flat_b = [float(v[0] if isinstance(v, tuple) else v) for v in profile_after[:n]]
    else:
        flat_a = [float(c) for row in profile_before[:n] for c in row[:k]]
        flat_b = [float(c) for row in profile_after[:n] for c in row[:k]]

    total_cells = n * k
    zero_mae = sum(map(abs, map(sub, flat_b, flat_a))) / total_cells
    if zero_mae < 0.75:
        return 0

    pref_a = [0.0] * (total_cells + 1)
    pref_sq_a = [0.0] * (total_cells + 1)
    pref_b = [0.0] * (total_cells + 1)
    pref_sq_b = [0.0] * (total_cells + 1)
    sum_a = sum_sq_a = sum_b = sum_sq_b = 0.0
    for i in range(total_cells):
        va = flat_a[i]
        vb = flat_b[i]
        sum_a += va
        sum_sq_a += va * va
        sum_b += vb
        sum_sq_b += vb * vb
        pref_a[i + 1] = sum_a
        pref_sq_a[i + 1] = sum_sq_a
        pref_b[i + 1] = sum_b
        pref_sq_b[i + 1] = sum_sq_b

    sumprod = math.sumprod
    sqrt = math.sqrt

    def _corr_at(dy: int) -> float:
        if dy >= 0:
            a0, b0, count = 0, dy * k, (n - dy) * k
        else:
            a0, b0, count = (-dy) * k, 0, (n + dy) * k
        mean_a = (pref_a[a0 + count] - pref_a[a0]) / count
        mean_b = (pref_b[b0 + count] - pref_b[b0]) / count
        var_a = (pref_sq_a[a0 + count] - pref_sq_a[a0]) - count * mean_a * mean_a
        var_b = (pref_sq_b[b0 + count] - pref_sq_b[b0]) - count * mean_b * mean_b
        # Require non-trivial structure in both slices so blank background cannot match noise.
        if var_a < count * 1.5 or var_b < count * 1.5:
            return -1.0
        dot = sumprod(flat_a[a0 : a0 + count], flat_b[b0 : b0 + count])
        cov = dot - count * mean_a * mean_b
        return cov / sqrt(var_a * var_b)

    r0 = _corr_at(0)
    if r0 >= 0.985 and zero_mae < 2.0:
        return 0

    max_shift = max_vertical_shift_for_profile(n, max_shift_ratio)
    if max_shift <= 0:
        return 0
    min_corr = 0.78 if n < 60 else 0.72
    threshold = max(min_corr, min(r0 + 0.03, 0.5 * (r0 + 1.0)))
    step = 1 if n <= 520 else 2

    scored: list[tuple[float, int]] = []
    if k > 1 and n > 280:
        inv_k = 1.0 / k
        row_a = [(pref_a[(r + 1) * k] - pref_a[r * k]) * inv_k for r in range(n)]
        row_b = [(pref_b[(r + 1) * k] - pref_b[r * k]) * inv_k for r in range(n)]
        p1_a = [0.0] * (n + 1)
        p1_sq_a = [0.0] * (n + 1)
        p1_b = [0.0] * (n + 1)
        p1_sq_b = [0.0] * (n + 1)
        s1a = s1qa = s1b = s1qb = 0.0
        for r in range(n):
            ra = row_a[r]
            rb = row_b[r]
            s1a += ra
            s1qa += ra * ra
            s1b += rb
            s1qb += rb * rb
            p1_a[r + 1] = s1a
            p1_sq_a[r + 1] = s1qa
            p1_b[r + 1] = s1b
            p1_sq_b[r + 1] = s1qb

        full_var_1a = s1qa - (s1a * s1a) / n
        full_var_1b = s1qb - (s1b * s1b) / n
        if full_var_1a >= 0.4 * n and full_var_1b >= 0.4 * n:
            peaks_1d: list[tuple[float, int]] = []
            r1_by_dy: dict[int, float] = {}
            for mag in range(1, max_shift + 1, step):
                for dy in (mag, -mag):
                    if dy >= 0:
                        a0, b0, m = 0, dy, n - dy
                    else:
                        a0, b0, m = -dy, 0, n + dy
                    ma = (p1_a[a0 + m] - p1_a[a0]) / m
                    mb = (p1_b[b0 + m] - p1_b[b0]) / m
                    va1 = (p1_sq_a[a0 + m] - p1_sq_a[a0]) - m * ma * ma
                    vb1 = (p1_sq_b[b0 + m] - p1_sq_b[b0]) - m * mb * mb
                    if va1 < 0.05 * m or vb1 < 0.05 * m:
                        continue
                    cov1 = sumprod(row_a[a0 : a0 + m], row_b[b0 : b0 + m]) - m * ma * mb
                    r1 = cov1 / sqrt(va1 * vb1)
                    r1_by_dy[dy] = r1
                    if r1 >= 0.45:
                        peaks_1d.append((r1, dy))

            if peaks_1d:
                peaks_1d.sort(key=lambda item: item[0], reverse=True)
                local_peaks = [
                    dy
                    for r1, dy in peaks_1d
                    if r1 >= r1_by_dy.get(dy - step, -2.0)
                    and r1 >= r1_by_dy.get(dy + step, -2.0)
                ]
                chosen_1d = local_peaks[:32]
                chosen_set = set(chosen_1d)
                for _, dy in peaks_1d:
                    if len(chosen_1d) >= 40:
                        break
                    if dy not in chosen_set:
                        chosen_set.add(dy)
                        chosen_1d.append(dy)

                tested_2d: set[int] = set()
                for cand_dy in chosen_1d:
                    for dy in (cand_dy, cand_dy - 1, cand_dy + 1):
                        if 1 <= abs(dy) <= max_shift and dy not in tested_2d:
                            tested_2d.add(dy)
                            r = _corr_at(dy)
                            if r >= threshold:
                                scored.append((r, dy))

    if not scored:
        for mag in range(1, max_shift + 1, step):
            for dy in (mag, -mag):
                r = _corr_at(dy)
                if r >= threshold:
                    scored.append((r, dy))

        if step == 2 and scored:
            scored.sort(key=lambda item: item[0], reverse=True)
            tested = {dy for _, dy in scored}
            for _, peak_dy in scored[:8]:
                for neighbor in (peak_dy - 1, peak_dy + 1):
                    if 1 <= abs(neighbor) <= max_shift and neighbor not in tested:
                        tested.add(neighbor)
                        r = _corr_at(neighbor)
                        if r >= threshold:
                            scored.append((r, neighbor))

    best_dy = 0
    best_r = threshold
    # Prefer highest correlation; break near-ties (<=1e-4) in favor of smaller |dy|
    scored.sort(key=lambda item: abs(item[1]))
    for r, dy in scored:
        if r > best_r + 1e-4:
            best_r = r
            best_dy = dy

    return best_dy


def _query_window_info_entry(window_id: int) -> dict[str, Any] | None:
    """Query live WindowServer metadata dictionary for `window_id`, or `None` if absent."""
    raw_windows = (
        Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionIncludingWindow, window_id
        )
        or []
    )
    for win in raw_windows:
        if win.get("kCGWindowNumber") == window_id:
            return dict(win)
    return None


def _query_window_sharing_state(window_id: int) -> int | None:
    """Query live `kCGWindowSharingState` for `window_id` from WindowServer (`0` = `kCGWindowSharingNone`)."""
    entry = _query_window_info_entry(window_id)
    if entry is None:
        return None
    raw_state = entry.get("kCGWindowSharingState")
    return None if raw_state is None else int(raw_state)


def _inspect_wechat_app_window_state(pid: int) -> tuple[bool, bool, bool]:
    """
    Inspect live WeChat application/window state for `pid` when no on-screen main
    window is visible, returning `(is_hidden, has_minimized_main, has_offspace_main)`.

    Verified against `bundleIdentifier() == "com.tencent.xinWeChat"` so synthetic
    unit-test PIDs never inspect unrelated host processes.
    """
    try:
        import AppKit
        from ApplicationServices import (
            AXUIElementCopyAttributeValue,
            AXUIElementCreateApplication,
            AXValueGetType,
            AXValueGetValue,
            kAXValueCGSizeType,
        )
    except Exception:  # noqa: BLE001
        return (False, False, False)

    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None or str(app.bundleIdentifier() or "") != "com.tencent.xinWeChat":
        return (False, False, False)

    ensure_screen_recording_permission()
    if bool(app.isHidden()):
        return (True, False, False)

    has_minimized_main = False
    ax_app = AXUIElementCreateApplication(pid)
    err, ax_windows = AXUIElementCopyAttributeValue(ax_app, "AXWindows", None)
    if err == 0 and ax_windows:
        for ax_win in ax_windows:
            e_min, is_min = AXUIElementCopyAttributeValue(ax_win, "AXMinimized", None)
            if e_min != 0 or not bool(is_min):
                continue
            _, raw_title = AXUIElementCopyAttributeValue(ax_win, "AXTitle", None)
            title = str(raw_title or "").strip()
            if title in MAIN_WINDOW_TITLES:
                has_minimized_main = True
                break
            if is_excluded_main_window_title(title):
                continue
            _, raw_size = AXUIElementCopyAttributeValue(ax_win, "AXSize", None)
            if raw_size is not None and AXValueGetType(raw_size) == kAXValueCGSizeType:
                ok_sz, cg_size = AXValueGetValue(raw_size, kAXValueCGSizeType, None)
                if ok_sz and float(cg_size.width) >= 450.0 and float(cg_size.height) >= 320.0:
                    has_minimized_main = True
                    break

    if has_minimized_main:
        return (False, True, False)

    all_opts = (
        Quartz.kCGWindowListOptionAll | Quartz.kCGWindowListExcludeDesktopElements
    )
    all_windows = (
        Quartz.CGWindowListCopyWindowInfo(all_opts, Quartz.kCGNullWindowID) or []
    )
    has_offspace_main = False
    for win in all_windows:
        if win.get("kCGWindowOwnerPID") != pid:
            continue
        if int(win.get("kCGWindowLayer", 0)) != 0:
            continue
        if float(win.get("kCGWindowAlpha", 1.0)) <= 0.01:
            continue
        if bool(win.get("kCGWindowIsOnscreen")):
            continue
        title = str(win.get("kCGWindowName") or "").strip()
        bounds = win.get("kCGWindowBounds") or {}
        if (
            title in MAIN_WINDOW_TITLES
            and float(bounds.get("Width", 0.0)) >= 450.0
            and float(bounds.get("Height", 0.0)) >= 320.0
        ):
            has_offspace_main = True
            break

    return (False, False, has_offspace_main)


def diagnose_missing_main_window(pid: int) -> WeChatOperationError | None:
    """
    Return a structured `WeChatOperationError` when WeChat's main window is absent
    from the current on-screen window list due to `Cmd+H` hide, `Cmd+M` minimize,
    or living on another macOS Desktop Space.
    """
    is_hidden, has_minimized_main, has_offspace_main = _inspect_wechat_app_window_state(
        pid
    )
    if is_hidden:
        return WeChatOperationError(
            "app_hidden",
            "WeChat is currently hidden (Cmd+H), so its main window surface cannot be captured.",
            hint="Unhide WeChat so its main window is mapped on screen, then retry.",
        )
    if has_minimized_main:
        return WeChatOperationError(
            "window_minimized",
            "WeChat's main window is minimized to the Dock, so its window surface cannot be captured.",
            hint="Unminimize the main WeChat window from the Dock (keeping it in the background is fine), then retry.",
        )
    if has_offspace_main:
        return WeChatOperationError(
            "window_on_other_space",
            "WeChat's main window is on another macOS Desktop Space or closed/unmapped from the active Space.",
            hint="Place the main WeChat window on an active Desktop Space (or assign WeChat to 'All Desktops' in Dock Options).",
        )
    return None


def find_main_wechat_window(
    pid: int,
    *,
    exclude_window_ids: set[int] | frozenset[int] = frozenset(),
) -> dict[str, Any]:
    """
    Locate the main WeChat window across arbitrary displays and window managers.

    Prefers an explicit main window title ('Weixin' / '微信') and diagnoses hidden,
    minimized, or other-Space main windows before falling back to the largest
    non-dialog layer-0 WeChat window (>= 450x320 pt).
    """
    windows = [
        w
        for w in list_wechat_windows(pid)
        if w["window_id"] not in exclude_window_ids
    ]
    titled = [
        w
        for w in windows
        if w["title"] in MAIN_WINDOW_TITLES
        and w["bounds"].width >= 450.0
        and w["bounds"].height >= 320.0
    ]
    if titled:
        return max(titled, key=lambda w: w["bounds"].width * w["bounds"].height)

    diag_err = diagnose_missing_main_window(pid)
    if diag_err is not None:
        raise diag_err

    if not windows:
        raise RuntimeError("No visible WeChat windows found on screen")

    candidates = [
        w
        for w in windows
        if not is_excluded_main_window_title(w["title"])
        and w["bounds"].width >= 450.0
        and w["bounds"].height >= 320.0
    ]
    if not candidates:
        raise RuntimeError(
            f"Could not find main WeChat window (>=450x320); visible windows: "
            f"{[(w['title'], w['bounds']) for w in windows]}"
        )
    return max(candidates, key=lambda w: w["bounds"].width * w["bounds"].height)


def cgimage_to_pil(cg_image: Any) -> Image.Image:
    """Convert a Quartz CGImage into an RGB PIL Image accounting for byte order and row stride."""
    width = Quartz.CGImageGetWidth(cg_image)
    height = Quartz.CGImageGetHeight(cg_image)
    if width <= 0 or height <= 0:
        raise RuntimeError(f"Captured empty CGImage ({width}x{height})")

    bytes_per_row = Quartz.CGImageGetBytesPerRow(cg_image)
    provider = Quartz.CGImageGetDataProvider(cg_image)
    cf_data = Quartz.CGDataProviderCopyData(provider)

    bitmap_info = Quartz.CGImageGetBitmapInfo(cg_image)
    byte_order = bitmap_info & Quartz.kCGBitmapByteOrderMask
    alpha_info = bitmap_info & Quartz.kCGBitmapAlphaInfoMask
    alpha_first = alpha_info in (
        Quartz.kCGImageAlphaPremultipliedFirst,
        Quartz.kCGImageAlphaFirst,
        Quartz.kCGImageAlphaNoneSkipFirst,
    )

    if byte_order == Quartz.kCGBitmapByteOrder32Little:
        raw_rgb_mode = "BGRX" if alpha_first else "XBGR"
        raw_rgba_mode = "BGRA" if alpha_first else "ABGR"
    else:
        raw_rgb_mode = "XRGB" if alpha_first else "RGBX"
        raw_rgba_mode = "ARGB" if alpha_first else "RGBA"

    bits_per_component = Quartz.CGImageGetBitsPerComponent(cg_image)
    bits_per_pixel = Quartz.CGImageGetBitsPerPixel(cg_image)
    is_standard_32bit = (
        bits_per_component == 8
        and bits_per_pixel == 32
        and (bitmap_info & Quartz.kCGBitmapFloatComponents) == 0
        and byte_order
        in (
            Quartz.kCGBitmapByteOrderDefault,
            Quartz.kCGBitmapByteOrder32Little,
            Quartz.kCGBitmapByteOrder32Big,
        )
    )
    if is_standard_32bit:
        return Image.frombytes(
            "RGB", (width, height), cf_data, "raw", raw_rgb_mode, bytes_per_row, 1
        )

    if (
        bits_per_component != 8
        or bits_per_pixel != 32
        or (bitmap_info & Quartz.kCGBitmapFloatComponents) != 0
    ):
        row_bytes = width * 4
        buf = bytearray(row_bytes * height)
        cs = Quartz.CGColorSpaceCreateDeviceRGB()
        ctx = Quartz.CGBitmapContextCreate(
            buf,
            width,
            height,
            8,
            row_bytes,
            cs,
            Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaNoneSkipFirst,
        )
        if ctx is not None:
            Quartz.CGContextDrawImage(
                ctx, Quartz.CGRectMake(0.0, 0.0, float(width), float(height)), cg_image
            )
            return Image.frombytes(
                "RGB", (width, height), buf, "raw", "BGRX", row_bytes, 1
            )

    raw_data = bytes(cf_data)
    return Image.frombuffer(
        "RGBA", (width, height), raw_data, "raw", raw_rgba_mode, bytes_per_row, 1
    ).convert("RGB")


def _raise_window_sharing_disabled(window_id: int, bounds: Rect) -> Never:
    raise WeChatOperationError(
        "window_sharing_disabled",
        (
            f"WeChat window (window_id={window_id}, {int(round(bounds.width))}x"
            f"{int(round(bounds.height))}) has kCGWindowSharingState=0 "
            "(kCGWindowSharingNone), blocking macOS WindowServer screen capture."
        ),
        hint=WINDOW_SHARING_DISABLED_HINT,
    )


_SCREENCAPTURE_BIN = "/usr/sbin/screencapture"
_CGWINDOW_PROBE_TIMEOUT_SEC = 1.5
_SCREENCAPTURE_TIMEOUT_SEC = 5.0
_capture_backend_lock = threading.Lock()
_cgwindow_backend_state: Literal["untested", "ok", "fallback_screencapture"] = "untested"
_cgwindow_tested_fn: Any = None


def _reset_capture_backend_state() -> None:
    """Reset sticky capture-backend auto-detection state (used by unit tests)."""
    global _cgwindow_backend_state, _cgwindow_tested_fn
    with _capture_backend_lock:
        _cgwindow_backend_state = "untested"
        _cgwindow_tested_fn = None


def _configured_capture_backend() -> Literal["auto", "cgwindow", "screencapture"]:
    raw = os.environ.get("WECHAT_MCP_CAPTURE_BACKEND", "auto").strip().lower()
    if raw in ("cgwindow", "screencapture"):
        return raw  # type: ignore[return-value]
    return "auto"


def materialize_cgimage(cg_image: Any) -> Any:
    """
    Copy `cg_image` into a standalone tightly-packed (`width * 4` stride) CoreGraphics
    raster `CGImage` so lazy PNG providers or strided sub-images never expose parent
    row-stride tail bytes across VM page boundaries inside `CoreImage` / `Vision`.
    """
    if cg_image is None:
        return None
    try:
        w_px = int(Quartz.CGImageGetWidth(cg_image))
        h_px = int(Quartz.CGImageGetHeight(cg_image))
    except Exception:  # noqa: BLE001
        return cg_image
    if w_px <= 0 or h_px <= 0:
        return cg_image
    cs = Quartz.CGImageGetColorSpace(cg_image)
    if cs is None or Quartz.CGColorSpaceGetNumberOfComponents(cs) != 3:
        cs = Quartz.CGColorSpaceCreateDeviceRGB()
    row_bytes = w_px * 4
    ctx = Quartz.CGBitmapContextCreate(
        None,
        w_px,
        h_px,
        8,
        row_bytes,
        cs,
        Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaPremultipliedFirst,
    )
    if ctx is None:
        ctx = Quartz.CGBitmapContextCreate(
            None,
            w_px,
            h_px,
            8,
            row_bytes,
            Quartz.CGColorSpaceCreateDeviceRGB(),
            Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaPremultipliedFirst,
        )
    if ctx is None:
        return cg_image
    Quartz.CGContextDrawImage(
        ctx, Quartz.CGRectMake(0.0, 0.0, float(w_px), float(h_px)), cg_image
    )
    materialized = Quartz.CGBitmapContextCreateImage(ctx)
    return materialized if materialized is not None else cg_image


def crop_cgimage(
    cg_image: Any,
    x: float,
    y: float,
    width: float,
    height: float,
) -> Any:
    """
    Crop `cg_image` to `(x, y, width, height)` in pixel coordinates and materialize
    strided sub-images (`x > 0` or `bytesPerRow > sub_w * 4`) into a contiguous
    `sub_w * 4` buffer so `-[CIImage initWithCGImage:options:]` cannot SIGBUS-overread
    past the final scanline on page-aligned buffers.
    """
    if cg_image is None:
        return None
    try:
        full_w = int(Quartz.CGImageGetWidth(cg_image))
        full_h = int(Quartz.CGImageGetHeight(cg_image))
    except Exception:  # noqa: BLE001
        return Quartz.CGImageCreateWithImageInRect(
            cg_image, Quartz.CGRectMake(x, y, width, height)
        )
    if full_w <= 0 or full_h <= 0:
        return None

    x0 = max(0, min(full_w, int(math.floor(x))))
    y0 = max(0, min(full_h, int(math.floor(y))))
    x1 = max(x0, min(full_w, int(math.ceil(x + width))))
    y1 = max(y0, min(full_h, int(math.ceil(y + height))))
    sub_w = x1 - x0
    sub_h = y1 - y0
    if sub_w <= 0 or sub_h <= 0:
        return None

    sub_cg = Quartz.CGImageCreateWithImageInRect(
        cg_image,
        Quartz.CGRectMake(float(x0), float(y0), float(sub_w), float(sub_h)),
    )
    if sub_cg is None:
        return None
    try:
        bpr = int(Quartz.CGImageGetBytesPerRow(sub_cg))
    except Exception:  # noqa: BLE001
        return sub_cg
    if x0 > 0 or bpr > sub_w * 4:
        return materialize_cgimage(sub_cg)
    return sub_cg


def crop_window_snapshot(snapshot: WindowSnapshot, local_rect: Rect) -> WindowSnapshot:
    """
    Crop `snapshot` to window-local `local_rect` (in 1x logical points), returning a
    sub-`WindowSnapshot` whose `bounds` are offset into global screen coordinates and
    whose `cg_image` and `image_1x` match `local_rect` 1:1.
    """
    clamped = local_rect.clamp(snapshot.bounds.width, snapshot.bounds.height)
    if clamped.width <= 0.0 or clamped.height <= 0.0:
        return snapshot

    sub_cg = snapshot.cg_image
    if sub_cg is not None and snapshot.bounds.width > 0.0 and snapshot.bounds.height > 0.0:
        try:
            cg_w = int(Quartz.CGImageGetWidth(sub_cg))
            cg_h = int(Quartz.CGImageGetHeight(sub_cg))
        except Exception:  # noqa: BLE001
            cg_w, cg_h = 0, 0
        if cg_w > 0 and cg_h > 0:
            sx = cg_w / snapshot.bounds.width
            sy = cg_h / snapshot.bounds.height
            cropped_cg = crop_cgimage(
                sub_cg,
                clamped.x * sx,
                clamped.y * sy,
                clamped.width * sx,
                clamped.height * sy,
            )
            if cropped_cg is not None:
                sub_cg = cropped_cg

    img_w, img_h = snapshot.image_1x.size
    x0 = max(0, min(img_w - 1, int(round(clamped.x))))
    y0 = max(0, min(img_h - 1, int(round(clamped.y))))
    x1 = max(x0 + 1, min(img_w, int(round(clamped.right))))
    y1 = max(y0 + 1, min(img_h, int(round(clamped.bottom))))
    sub_1x = snapshot.image_1x.crop((x0, y0, x1, y1))
    target_w = max(1, int(round(clamped.width)))
    target_h = max(1, int(round(clamped.height)))
    if sub_1x.size != (target_w, target_h):
        sub_1x = sub_1x.resize((target_w, target_h), Image.Resampling.BILINEAR)

    return WindowSnapshot(
        window_id=snapshot.window_id,
        title=snapshot.title,
        bounds=Rect(
            snapshot.bounds.x + clamped.x,
            snapshot.bounds.y + clamped.y,
            clamped.width,
            clamped.height,
        ),
        cg_image=sub_cg,
        image_1x=sub_1x,
    )


def _rects_touch_or_overlap(a: Rect, b: Rect, *, tol: float = 24.0) -> bool:
    return (
        a.x - tol <= b.right
        and b.x - tol <= a.right
        and a.y - tol <= b.bottom
        and b.y - tol <= a.bottom
    )


def _crop_screencapture_union_if_needed(
    cg_image: Any,
    window_id: int,
    bounds: Rect | None,
) -> Any:
    """
    When `/usr/sbin/screencapture -x -o -l <child_wid>` captures an attached/child
    menu or popover on macOS 27+, WindowServer composites the parent+child union frame
    rather than `bounds` alone. Detect this union against visible same-PID windows and
    crop `cg_image` back to `bounds` before `WindowSnapshot` construction so both
    Vision OCR (`cg_image`) and 1x geometry (`image_1x`) match `bounds`.
    """
    if (
        cg_image is None
        or bounds is None
        or bounds.width <= 1.0
        or bounds.height <= 1.0
    ):
        return cg_image
    try:
        w_px = int(Quartz.CGImageGetWidth(cg_image))
        h_px = int(Quartz.CGImageGetHeight(cg_image))
    except Exception:  # noqa: BLE001
        return cg_image
    if w_px <= 0 or h_px <= 0:
        return cg_image

    rx = w_px / bounds.width
    ry = h_px / bounds.height
    if (
        abs(rx - ry) <= 0.04
        and min(abs(rx - s) for s in (1.0, 2.0)) <= 0.05
        and min(
            abs(w_px - round(bounds.width * s)) + abs(h_px - round(bounds.height * s))
            for s in (1.0, 2.0)
        )
        <= 6
    ):
        return cg_image

    win_entry = _query_window_info_entry(window_id)
    if win_entry is None:
        return cg_image
    raw_pid = win_entry.get("kCGWindowOwnerPID")
    if raw_pid is None:
        return cg_image
    owner_pid = int(raw_pid)
    win_layer = int(win_entry.get("kCGWindowLayer", 0) or 0)

    peers = [
        w
        for w in _iter_visible_wechat_cgwindows(owner_pid)
        if w["window_id"] != window_id
        and w["bounds"].width > 1.0
        and w["bounds"].height > 1.0
    ]
    if not peers:
        return cg_image

    candidates: list[tuple[int, Rect]] = []
    for p in peers:
        pb: Rect = p["bounds"]
        p_layer = int(p.get("layer", 0))
        if (p_layer <= win_layer or p_layer == 0) and _rects_touch_or_overlap(
            pb, bounds
        ):
            u = rect_union(pb, bounds)
            if max(u.width - bounds.width, u.height - bounds.height) > 4.0:
                candidates.append((0 if p_layer == 0 else 1, u))

    for host in peers:
        if int(host.get("layer", 0)) != 0:
            continue
        hb: Rect = host["bounds"]
        if not _rects_touch_or_overlap(hb, bounds):
            continue
        u_fam = rect_union(hb, bounds)
        for sib in peers:
            if sib["window_id"] == host["window_id"]:
                continue
            if int(sib.get("layer", 0)) <= max(win_layer, 101) and (
                _rects_touch_or_overlap(sib["bounds"], hb, tol=4.0)
                or _rects_touch_or_overlap(sib["bounds"], bounds, tol=4.0)
            ):
                u_fam = rect_union(u_fam, sib["bounds"])
        if max(u_fam.width - bounds.width, u_fam.height - bounds.height) > 4.0:
            candidates.append((2, u_fam))

    max_tol_px = max(8, int(round(0.02 * max(w_px, h_px))))
    best_match: tuple[tuple[int, float, int], Rect, float, float] | None = None
    for prio, u in candidates:
        if u.width <= 1.0 or u.height <= 1.0:
            continue
        sx = w_px / u.width
        sy = h_px / u.height
        if abs(sx - sy) > 0.04:
            continue
        if min(abs(sx - s) for s in (1.0, 2.0)) > 0.06:
            continue
        px_err = min(
            abs(w_px - round(u.width * s)) + abs(h_px - round(u.height * s))
            for s in (1.0, 2.0)
        )
        if px_err > max_tol_px:
            continue
        rank = (int(px_err), abs(sx - sy), prio)
        if best_match is None or rank < best_match[0]:
            best_match = (rank, u, sx, sy)

    if best_match is None:
        return cg_image

    _, u_best, sx_best, sy_best = best_match
    cropped = crop_cgimage(
        cg_image,
        (bounds.x - u_best.x) * sx_best,
        (bounds.y - u_best.y) * sy_best,
        bounds.width * sx_best,
        bounds.height * sy_best,
    )
    if cropped is None:
        return cg_image
    logger.debug(
        "Cropped screencapture parent+child union (%dx%d -> %dx%d) for window_id=%d bounds=%s union=%s",
        w_px,
        h_px,
        int(Quartz.CGImageGetWidth(cropped)),
        int(Quartz.CGImageGetHeight(cropped)),
        window_id,
        bounds,
        u_best,
    )
    return cropped


def _capture_cgimage_via_screencapture(
    window_id: int,
    bounds: Rect | None = None,
) -> Any | None:
    """
    Capture `window_id`'s unclipped backing buffer via `/usr/sbin/screencapture -x -o -l`
    and decode it into an in-memory `CGImageRef` before unlinking the temporary PNG.

    Used on macOS 15+ / 27+ environments where CoreGraphics's obsoleted
    `CGWindowListCreateImage` ScreenCaptureKit XPC bridge hangs for ~30s and returns
    `None` inside unbundled CLI / daemon MCP host processes.
    """
    fd, tmp_name = tempfile.mkstemp(prefix=f"wechat_mcp_win_{window_id}_", suffix=".png")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        cp = subprocess.run(
            [
                _SCREENCAPTURE_BIN,
                "-x",
                "-o",
                "-l",
                str(window_id),
                "-t",
                "png",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            timeout=_SCREENCAPTURE_TIMEOUT_SEC,
            check=False,
        )
        if cp.returncode != 0 or not tmp_path.is_file():
            return None
        png_bytes = tmp_path.read_bytes()
        if not png_bytes:
            return None
        cf_data = Quartz.CFDataCreate(None, png_bytes, len(png_bytes))
        if cf_data is None:
            return None
        provider = Quartz.CGDataProviderCreateWithCFData(cf_data)
        if provider is None:
            return None
        png_cg = Quartz.CGImageCreateWithPNGDataProvider(
            provider, None, False, Quartz.kCGRenderingIntentDefault
        )
        if png_cg is None:
            return None
        mat_cg = materialize_cgimage(png_cg)
        return _crop_screencapture_union_if_needed(mat_cg, window_id, bounds)
    except Exception as exc:  # noqa: BLE001
        logger.debug("screencapture -l fallback failed for window_id=%s: %s", window_id, exc)
        return None
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _call_cgwindow_create_image_with_timeout(
    create_fn: Callable[..., Any],
    window_id: int,
    timeout_sec: float,
) -> tuple[Any | None, bool]:
    """
    Run `CGWindowListCreateImage` in a daemon thread on first probe so a 30s macOS 27+
    ScreenCaptureKit bridge hang fails over to `screencapture -l` within `timeout_sec`.
    Returns `(cg_image, timed_out)`.
    """
    box: list[Any] = [None]
    err_box: list[BaseException] = []

    def _worker() -> None:
        try:
            box[0] = create_fn(
                Quartz.CGRectNull,
                Quartz.kCGWindowListOptionIncludingWindow,
                window_id,
                Quartz.kCGWindowImageBoundsIgnoreFraming,
            )
        except BaseException as exc:  # noqa: BLE001
            err_box.append(exc)

    t = threading.Thread(
        target=_worker,
        name=f"cgwindow-probe-{window_id}",
        daemon=True,
    )
    t.start()
    t.join(timeout=timeout_sec)
    if t.is_alive():
        return (None, True)
    if err_box:
        raise err_box[0]
    return (box[0], False)


def _raise_window_capture_failed(
    window_id: int,
    bounds: Rect,
    *,
    backend: str,
    detail: str,
    win_entry: dict[str, Any] | None = None,
    queried_entry: bool = False,
) -> Never:
    entry = win_entry if queried_entry else _query_window_info_entry(window_id)
    if entry is not None:
        raw_sh = entry.get("kCGWindowSharingState")
        if raw_sh is not None and int(raw_sh) == 0:
            _raise_window_sharing_disabled(window_id, bounds)
    if entry is None:
        reason = "transient_window_closed"
    else:
        displays = get_active_display_bounds()
        if displays and all(bounds.intersection_area(d) <= 0.0 for d in displays):
            reason = "window_offscreen"
        else:
            reason = "capture_returned_nil"
    raise WindowCaptureError(
        detail,
        hint="Ensure the target WeChat window is on-screen and unlocked, then retry.",
        extra={
            "window_id": window_id,
            "window_bounds": {
                "x": bounds.x,
                "y": bounds.y,
                "width": bounds.width,
                "height": bounds.height,
            },
            "capture_backend": backend,
            "capture_failure_reason": reason,
        },
    )


def _capture_window_cgimage(window_id: int, bounds: Rect) -> Any:
    """
    Capture `window_id` as a `CGImage`, probing `CGWindowListCreateImage` with a fast
    watchdog on first use and stickily switching to `screencapture -x -o -l` when the
    obsoleted CoreGraphics bridge times out or returns `None` on a live sharable window.
    """
    global _cgwindow_backend_state, _cgwindow_tested_fn
    mode = _configured_capture_backend()
    if mode == "screencapture":
        cg_sc = _capture_cgimage_via_screencapture(window_id, bounds)
        if cg_sc is not None:
            return cg_sc
        _raise_window_capture_failed(
            window_id,
            bounds,
            backend="screencapture",
            detail=f"screencapture -l failed for window_id={window_id} ({bounds})",
        )

    create_fn = Quartz.CGWindowListCreateImage
    if mode == "cgwindow":
        cg_only = create_fn(
            Quartz.CGRectNull,
            Quartz.kCGWindowListOptionIncludingWindow,
            window_id,
            Quartz.kCGWindowImageBoundsIgnoreFraming,
        )
        if cg_only is None:
            _raise_window_capture_failed(
                window_id,
                bounds,
                backend="cgwindow",
                detail=f"CGWindowListCreateImage failed for window_id={window_id} ({bounds})",
            )
        return cg_only

    with _capture_backend_lock:
        if _cgwindow_tested_fn is not create_fn:
            _cgwindow_backend_state = "untested"
            _cgwindow_tested_fn = create_fn
        state = _cgwindow_backend_state

    if state == "fallback_screencapture":
        cg_fb = _capture_cgimage_via_screencapture(window_id, bounds)
        if cg_fb is not None:
            return cg_fb
        _raise_window_capture_failed(
            window_id,
            bounds,
            backend="fallback_screencapture",
            detail=f"screencapture -l fallback failed for window_id={window_id} ({bounds})",
        )

    timed_out = False
    if state == "untested":
        cg_image, timed_out = _call_cgwindow_create_image_with_timeout(
            create_fn, window_id, _CGWINDOW_PROBE_TIMEOUT_SEC
        )
        if cg_image is not None:
            with _capture_backend_lock:
                if _cgwindow_tested_fn is create_fn:
                    _cgwindow_backend_state = "ok"
            return cg_image
    else:
        cg_image = create_fn(
            Quartz.CGRectNull,
            Quartz.kCGWindowListOptionIncludingWindow,
            window_id,
            Quartz.kCGWindowImageBoundsIgnoreFraming,
        )
        if cg_image is not None:
            return cg_image

    win_entry = _query_window_info_entry(window_id)
    if win_entry is not None:
        raw_sh = win_entry.get("kCGWindowSharingState")
        if raw_sh is not None and int(raw_sh) == 0:
            _raise_window_sharing_disabled(window_id, bounds)

    if timed_out or win_entry is not None:
        cg_sc = _capture_cgimage_via_screencapture(window_id, bounds)
        if cg_sc is not None:
            with _capture_backend_lock:
                if _cgwindow_tested_fn is create_fn:
                    _cgwindow_backend_state = "fallback_screencapture"
            logger.info(
                "Switched window capture backend to screencapture -l (reason=%s, window_id=%d)",
                "cgwindow_timeout" if timed_out else "cgwindow_nil",
                window_id,
            )
            return cg_sc

    _raise_window_capture_failed(
        window_id,
        bounds,
        backend="auto",
        detail=f"CGWindowListCreateImage failed for window_id={window_id} ({bounds})",
        win_entry=win_entry,
        queried_entry=True,
    )


def capture_window(window_info: dict[str, Any]) -> WindowSnapshot:
    """
    Capture a single WeChat window's full unclipped backing buffer by CGWindowID via
    `Quartz.CGRectNull` (automatically falling back to `screencapture -x -o -l` when
    `CGWindowListCreateImage` hangs or returns `None` on macOS 15+/27+) so multi-monitor
    negative coordinates, overlapping windows, and off-edge positions never clip the frame.
    """
    ensure_screen_recording_permission()
    bounds: Rect = window_info["bounds"]
    window_id: int = window_info["window_id"]
    if window_info.get("sharing_state") == 0:
        _raise_window_sharing_disabled(window_id, bounds)

    cg_image = _capture_window_cgimage(window_id, bounds)

    pil_native = cgimage_to_pil(cg_image)
    target_w = max(1, int(round(bounds.width)))
    target_h = max(1, int(round(bounds.height)))
    if pil_native.size == (target_w, target_h):
        pil_1x = pil_native
    else:
        pil_1x = pil_native.resize((target_w, target_h), Image.Resampling.BILINEAR)

    extrema = pil_1x.getextrema()
    if extrema and max(hi for _, hi in extrema) <= 2:
        if _query_window_sharing_state(window_id) == 0:
            _raise_window_sharing_disabled(window_id, bounds)

    from .wechat_input import note_captured_window

    note_captured_window(
        window_id=window_id,
        bounds=bounds,
        layer=int(window_info.get("layer", 0)),
    )

    return WindowSnapshot(
        window_id=window_id,
        title=str(window_info.get("title", "")),
        bounds=bounds,
        cg_image=cg_image,
        image_1x=pil_1x,
    )


def _observations_to_boxes(
    observations: Any,
    target_rect: Rect,
    min_confidence: float,
) -> list[OCRTextBox]:
    boxes: list[OCRTextBox] = []
    for obs in observations or []:
        candidates = obs.topCandidates_(1)
        if not candidates:
            continue
        top = candidates[0]
        conf = float(top.confidence())
        if conf < min_confidence:
            continue
        text = str(top.string()).strip()
        if not text:
            continue
        bb = obs.boundingBox()
        local_x = target_rect.x + float(bb.origin.x) * target_rect.width
        local_y = (
            target_rect.y
            + (1.0 - float(bb.origin.y) - float(bb.size.height)) * target_rect.height
        )
        local_w = float(bb.size.width) * target_rect.width
        local_h = float(bb.size.height) * target_rect.height
        boxes.append(
            OCRTextBox(
                text=text,
                rect=Rect(local_x, local_y, local_w, local_h),
                confidence=conf,
            )
        )
    return boxes


_CJK_FULLWIDTH_PUNCT = frozenset("［］（）｛｝：；，。！？、～—…‘’“”《》【】／＝＆＃＿．·")

_VALID_ASCII_URL_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    "-._~:/?#[]@!$&'()*+,;=%"
)

_FULLWIDTH_URL_MAP = str.maketrans(
    {
        "：": ":",
        "／": "/",
        "？": "?",
        "＝": "=",
        "＆": "&",
        "＃": "#",
        "～": "~",
        "＿": "_",
        "．": ".",
    }
)

_OCR_CONFUSION_GROUPS = (
    frozenset("0OoQ"),
    frozenset("1Il|i"),
    frozenset("da"),
    frozenset("qg9"),
    frozenset("?7"),
    frozenset("-_="),
    frozenset("vwVW"),
    frozenset("po"),
    frozenset("5Ss"),
    frozenset("2Zz"),
    frozenset("8B"),
    frozenset("ft"),
    frozenset("ij"),
    frozenset("ce"),
    frozenset("uv"),
    frozenset("rn"),
)

_OCR_CONFUSION_PAIRS: frozenset[tuple[str, str]] = frozenset(
    (a, b) for grp in _OCR_CONFUSION_GROUPS for a in grp for b in grp if a != b
)

URL_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9@_/])"
    r"(?:"
    r"(?:h?t+ps?|ftp)[:：][/／][/／]?"
    r"|www\.[A-Za-z0-9]"
    r"|(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"(?:com|cn|org|net|io|edu|gov|ai|dev|app|me|co|cc|hk|tw|jp|uk)(?::\d{2,5})?/"
    r")"
    r"(?:"
    r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%：／？＝＆＃～＿．]"
    r"|[，。、；](?=[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%])"
    r")*",
    re.IGNORECASE,
)

URL_CONTINUATION_PREFIX_RE = re.compile(
    r"^(?:"
    r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%：／？＝＆＃～＿．]"
    r"|[，。、；](?=[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%])"
    r")+"
)


def _is_ascii_or_fullwidth_punct(text: str) -> bool:
    """Return True if text contains only ASCII characters or CJK fullwidth punctuation."""
    return all(ch.isascii() or ch in _CJK_FULLWIDTH_PUNCT for ch in text)


def trim_url_span(
    text: str,
    start: int,
    end: int,
    *,
    preserve_wrap_delims: bool = False,
) -> tuple[int, int]:
    """Strip sentence-trailing punctuation and unmatched closing brackets from a URL span."""
    trailing_punct = (
        ",;!'\"，。、；！"
        if preserve_wrap_delims
        else ".,;:!?'\"．，。、；：！？"
    )
    while end > start:
        ch = text[end - 1]
        if ch in trailing_punct:
            end -= 1
            continue
        if ch == ")" and text[start:end].count(")") > text[start:end].count("("):
            end -= 1
            continue
        if ch == "]" and text[start:end].count("]") > text[start:end].count("["):
            end -= 1
            continue
        if ch == "}" and text[start:end].count("}") > text[start:end].count("{"):
            end -= 1
            continue
        break
    return start, end


def _fix_url_scheme(match: re.Match[str]) -> str:
    head = match.group(1)
    is_upper = head[0].isupper()
    lower = head.lower()
    if lower.startswith("f"):
        proto = "FTP" if is_upper else "ftp"
    elif lower.endswith("s"):
        proto = "HTTPS" if is_upper else "https"
    else:
        proto = "HTTP" if is_upper else "http"
    return f"{proto}://"


def _normalize_cjk_url(raw_url: str) -> str:
    """Normalize CJK OCR fullwidth symbol glitches and dropped-char scheme typos inside URLs."""
    dedup_dots = re.sub(r"\.[．，。、；]+|[．，。、；]+\.", ".", raw_url)
    mapped = dedup_dots.translate(_FULLWIDTH_URL_MAP)
    cleaned = "".join(ch for ch in mapped if ch not in "，。、；")
    return re.sub(r"^(h?t+ps?|ftp):/+", _fix_url_scheme, cleaned, flags=re.IGNORECASE)


def _align_url_with_english(
    cjk_url: str, en_text: str, min_avg_score: float = 1.20
) -> tuple[str, int]:
    """
    Semi-global character alignment of `cjk_url` against `en_text` (free start and
    free end in `en_text`), taking English glyph calls (`0`/`o`, `d`/`a`, etc.) while
    slicing off garbled adjacent CJK characters and rejecting cross-URL mismatches.
    """
    norm = _normalize_cjk_url(cjk_url)
    m = len(norm)
    n = len(en_text)
    if m < 4 or n < 4:
        return norm, 0

    dp = [[0.0] * (n + 1) for _ in range(m + 1)]
    bt = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        dp[i][0] = i * -1.6
        bt[i][0] = 2

    for i in range(1, m + 1):
        ca = norm[i - 1]
        row_prev = dp[i - 1]
        row_cur = dp[i]
        bt_cur = bt[i]
        for j in range(1, n + 1):
            cb = en_text[j - 1]
            if cb.isspace():
                sub_s = -4.0
                ins_pen = -0.5
            else:
                ins_pen = -1.3
                if ca == cb:
                    sub_s = 2.0
                elif ca.lower() == cb.lower() and ca.isascii() and cb.isascii():
                    sub_s = 1.2
                elif (ca, cb) in _OCR_CONFUSION_PAIRS:
                    sub_s = 1.1
                else:
                    sub_s = -1.9

            v_diag = row_prev[j - 1] + sub_s
            v_up = row_prev[j] - 1.6
            v_left = row_cur[j - 1] + ins_pen
            if v_diag >= v_up and v_diag >= v_left:
                row_cur[j] = v_diag
                bt_cur[j] = 1
            elif v_left >= v_up:
                row_cur[j] = v_left
                bt_cur[j] = 3
            else:
                row_cur[j] = v_up
                bt_cur[j] = 2

    best_j = max(range(1, n + 1), key=lambda j: dp[m][j])
    if dp[m][best_j] / m < min_avg_score:
        return norm, 0

    out_chars: list[str] = []
    consec_bad = 0
    max_consec_bad = 0
    i, j = m, best_j
    while i > 0 and j > 0:
        op = bt[i][j]
        if op == 1:
            ca = norm[i - 1]
            cb = en_text[j - 1]
            is_compatible = (
                ca == cb
                or (ca.isascii() and cb.isascii() and ca.lower() == cb.lower())
                or (ca, cb) in _OCR_CONFUSION_PAIRS
            )
            if is_compatible:
                consec_bad = 0
                out_chars.append(cb if cb in _VALID_ASCII_URL_CHARS else ca)
            else:
                consec_bad += 1
                max_consec_bad = max(max_consec_bad, consec_bad)
                out_chars.append(ca)
            i -= 1
            j -= 1
        elif op == 3:
            cb = en_text[j - 1]
            if not cb.isspace():
                consec_bad += 1
                max_consec_bad = max(max_consec_bad, consec_bad)
            if cb in _VALID_ASCII_URL_CHARS:
                out_chars.append(cb)
            j -= 1
        else:
            consec_bad += 1
            max_consec_bad = max(max_consec_bad, consec_bad)
            out_chars.append(norm[i - 1])
            i -= 1
    while i > 0:
        consec_bad += 1
        max_consec_bad = max(max_consec_bad, consec_bad)
        out_chars.append(norm[i - 1])
        i -= 1

    if max_consec_bad >= 3:
        return norm, 0

    return _normalize_cjk_url("".join(reversed(out_chars))), best_j


def _same_visual_row(a: Rect, b: Rect) -> bool:
    v_inter = min(a.bottom, b.bottom) - max(a.y, b.y)
    min_h = max(1.0, min(a.height, b.height))
    return (
        v_inter >= 0.35 * min_h
        or abs(a.center[1] - b.center[1]) <= max(8.0, 0.6 * min_h)
    )


def _overlaps_sibling_box(
    en_rect: Rect, target_box: OCRTextBox, primary_boxes: list[OCRTextBox]
) -> bool:
    for other in primary_boxes:
        if other is target_box or not _same_visual_row(target_box.rect, other.rect):
            continue
        h_inter = min(en_rect.right, other.rect.right) - max(en_rect.x, other.rect.x)
        if h_inter > max(4.0, 0.25 * min(other.rect.width, other.rect.height)):
            return True
    return False


_TRAILING_FULLWIDTH_SENTENCE_MAP = {
    "？": "?",
    "。": ".",
    "！": "!",
    "：": ":",
    "；": ";",
    "，": ",",
    "、": ",",
}


def _sanitize_whole_english_text(primary_text: str, en_text: str) -> str:
    """Clean rare 1-char anti-aliasing artifacts (`|`, `_`) introduced on pure-ASCII URL lines."""
    if (
        primary_text
        and en_text
        and _TRAILING_FULLWIDTH_SENTENCE_MAP.get(primary_text[-1]) == en_text[-1]
    ):
        en_text = en_text[:-1] + primary_text[-1]
    looks_url = bool(URL_CANDIDATE_RE.search(primary_text)) or (
        " " not in primary_text and any(ch in primary_text for ch in "/?=&")
    )
    if not looks_url:
        return en_text
    if (
        len(en_text) == len(primary_text) + 1
        and en_text[-1] in "|_"
        and primary_text[-1] in "/=&"
    ):
        en_text = en_text[:-1]
    if "|" in en_text and "|" not in primary_text:
        aligned, _ = _align_url_with_english(primary_text, en_text)
        return aligned
    return en_text


def _visual_text_units(text: str) -> float:
    return sum(1.0 if ch.isascii() else 1.85 for ch in text)


def _collect_span_english_text(
    box: OCRTextBox,
    english_boxes: list[OCRTextBox],
    span_start: int,
    span_end: int,
    multi_span: bool,
) -> tuple[str, tuple[int, ...]]:
    total_u = max(1.0, _visual_text_units(box.text))
    u0 = _visual_text_units(box.text[:span_start])
    u1 = u0 + _visual_text_units(box.text[span_start:span_end])
    est_x0 = box.rect.x + box.rect.width * (u0 / total_u)
    est_x1 = box.rect.x + box.rect.width * (u1 / total_u)
    span_w = max(8.0, est_x1 - est_x0)
    pad = 12.0 if multi_span else max(24.0, box.rect.width * 0.20)
    win_x0 = max(box.rect.x - 12.0, est_x0 - pad)
    win_x1 = min(box.rect.right + 12.0, est_x1 + pad)

    row_en: list[OCRTextBox] = []
    for en_box in english_boxes:
        if not _same_visual_row(box.rect, en_box.rect):
            continue
        h_inter = min(win_x1, en_box.rect.right) - max(win_x0, en_box.rect.x)
        min_ref = min(max(1.0, en_box.rect.width), span_w)
        if h_inter >= (0.35 * min_ref if multi_span else 1.0) and en_box.text:
            row_en.append(en_box)
    if not row_en:
        return "", ()
    row_en.sort(key=lambda b: b.rect.x)
    return " ".join(b.text for b in row_en), tuple(id(b) for b in row_en)


def _ends_with_unclosed_url(text: str, prev_was_cont: bool = False) -> bool:
    stripped = text.rstrip()
    if not stripped:
        return False
    matches = list(URL_CANDIDATE_RE.finditer(stripped))
    if matches:
        last_m = matches[-1]
        _, end = trim_url_span(
            stripped,
            last_m.start(),
            last_m.end(),
            preserve_wrap_delims=(last_m.end() == len(stripped)),
        )
        return end == len(stripped) and (end - last_m.start()) >= 6
    if prev_was_cont:
        m_cont = URL_CONTINUATION_PREFIX_RE.match(stripped)
        if m_cont is not None:
            _, end = trim_url_span(
                stripped,
                0,
                m_cont.end(),
                preserve_wrap_delims=(m_cont.end() == len(stripped)),
            )
            return end == len(stripped)
    return False


def _cluster_visual_rows(boxes: list[OCRTextBox]) -> list[list[int]]:
    """Cluster box indices into top-to-bottom visual rows, each sorted left-to-right."""
    by_cy = sorted(range(len(boxes)), key=lambda idx: boxes[idx].rect.center[1])
    rows: list[list[int]] = []
    row_cys: list[float] = []

    for idx in by_cy:
        rect = boxes[idx].rect
        cy = rect.center[1]
        best_r: int | None = None
        best_dist = float("inf")
        for r_idx, r_members in enumerate(rows):
            dist = abs(cy - row_cys[r_idx])
            if dist < best_dist and all(
                _same_visual_row(rect, boxes[m].rect) for m in r_members
            ):
                best_dist = dist
                best_r = r_idx
        if best_r is None:
            rows.append([idx])
            row_cys.append(cy)
        else:
            rows[best_r].append(idx)
            row_cys[best_r] = sum(
                boxes[m].rect.center[1] for m in rows[best_r]
            ) / len(rows[best_r])

    ordered_rows = [
        row for _, row in sorted(zip(row_cys, rows), key=lambda pair: pair[0])
    ]
    for row in ordered_rows:
        row.sort(key=lambda idx: boxes[idx].rect.x)
    return ordered_rows


def refine_ascii_boxes_with_english(
    primary_boxes: list[OCRTextBox],
    english_boxes: list[OCRTextBox],
) -> list[OCRTextBox]:
    """
    Replace pure-Latin boxes and embedded URL spans decoded by Apple's CJK
    recognizer with the dedicated literal `en-US` recognizer output (`LC=False`),
    guarding against merged-box CJK garble while preserving surrounding CJK text.
    """
    if not english_boxes or not primary_boxes:
        return primary_boxes

    stage1: list[OCRTextBox] = []
    replaced_whole: list[bool] = []

    for box in primary_boxes:
        if _is_ascii_or_fullwidth_punct(box.text):
            best_en: OCRTextBox | None = None
            best_overlap = 0.0
            edge_tol = max(12.0, box.rect.height * 0.9)
            for en_box in english_boxes:
                if not en_box.text.isascii():
                    continue
                if (
                    abs(en_box.rect.x - box.rect.x) > edge_tol
                    or abs(en_box.rect.right - box.rect.right) > edge_tol
                ):
                    continue
                if _overlaps_sibling_box(en_box.rect, box, primary_boxes):
                    continue
                overlap = box.rect.iou(en_box.rect)
                en_cx, en_cy = en_box.rect.center
                centers_aligned = box.rect.contains_point(en_cx, en_cy) and (
                    abs(en_box.rect.width - box.rect.width)
                    <= max(12.0, box.rect.width * 0.35)
                )
                if (overlap >= 0.40 or centers_aligned) and overlap >= best_overlap:
                    best_overlap = max(overlap, 0.40)
                    best_en = en_box

            if best_en is not None and best_en.confidence >= box.confidence:
                cleaned = _sanitize_whole_english_text(box.text, best_en.text)
                stage1.append(
                    OCRTextBox(
                        text=cleaned,
                        rect=box.rect,
                        confidence=best_en.confidence,
                    )
                )
                replaced_whole.append(True)
                continue

        stage1.append(box)
        replaced_whole.append(False)

    # Path B: Refine URL substrings inside mixed CJK+URL boxes (and wrapped URL
    # continuation prefixes followed by CJK/brackets) per horizontal row segment
    # so side avatar glyphs never pollute bubble continuation state.
    refined = list(stage1)
    active_segments: list[tuple[tuple[float, ...], Rect, bool]] = []

    for row in _cluster_visual_rows(refined):
        row_top = min(refined[i].rect.y for i in row)
        segments: list[list[int]] = [[row[0]]]
        for idx in row[1:]:
            prev_rect = refined[segments[-1][-1]].rect
            cur_rect = refined[idx].rect
            max_seg_gap = max(12.0, min(prev_rect.height, cur_rect.height) * 0.85)
            if cur_rect.x - prev_rect.right <= max_seg_gap:
                segments[-1].append(idx)
            else:
                segments.append([idx])

        cur_segments: list[tuple[tuple[float, ...], Rect, bool]] = []
        for seg in segments:
            seg_first = refined[seg[0]].rect
            seg_xs = tuple(refined[i].rect.x for i in seg)
            seg_top = min(refined[i].rect.y for i in seg)
            seg_bottom = max(refined[i].rect.bottom for i in seg)
            seg_rect = Rect(
                seg_first.x,
                seg_top,
                refined[seg[-1]].rect.right - seg_first.x,
                seg_bottom - seg_top,
            )
            seg_continues_prev = any(
                p_unclosed
                and any(abs(seg_first.x - px) <= 20.0 for px in p_xs)
                and -2.0
                <= (seg_top - p_rect.bottom)
                <= max(16.0, p_rect.height * 1.1)
                for p_xs, p_rect, p_unclosed in active_segments
            )

            carry_cont = seg_continues_prev
            last_box_was_cont = False
            for pos, idx in enumerate(seg):
                box = refined[idx]
                if pos > 0:
                    prev_in_seg = refined[seg[pos - 1]].rect
                    if box.rect.x - prev_in_seg.right >= 3.0:
                        carry_cont = False
                is_wrapped_next_line = carry_cont

                if not replaced_whole[idx]:
                    spans: list[tuple[int, int]] = []
                    for m in URL_CANDIDATE_RE.finditer(box.text):
                        s, e = trim_url_span(box.text, m.start(), m.end())
                        if e - s >= 6:
                            spans.append((s, e))

                    if is_wrapped_next_line and (not spans or spans[0][0] > 0):
                        m_cont = URL_CONTINUATION_PREFIX_RE.match(box.text)
                        if m_cont is not None:
                            _, e_cont = trim_url_span(box.text, 0, m_cont.end())
                            rest = box.text[e_cont:]
                            is_prose = (
                                box.text[:e_cont].isalpha()
                                and rest.startswith(" ")
                                and len(rest) > 1
                                and rest[1].isascii()
                                and rest[1].isalpha()
                            )
                            if e_cont >= 3 and not is_prose:
                                spans = [
                                    (0, e_cont),
                                    *[(s, e) for s, e in spans if s >= e_cont],
                                ]

                    if spans:
                        multi_span = len(spans) > 1
                        span_en = [
                            _collect_span_english_text(
                                box, english_boxes, s, e, multi_span=multi_span
                            )
                            for s, e in spans
                        ]
                        parts: list[str] = []
                        text_cursor = 0
                        en_cursor = 0
                        prev_en_key: tuple[int, ...] = ()
                        for sp_i, (s, e) in enumerate(spans):
                            parts.append(box.text[text_cursor:s])
                            en_line, en_key = span_en[sp_i]
                            if en_key != prev_en_key:
                                en_cursor = 0
                                prev_en_key = en_key
                            if en_line:
                                avail = en_line[en_cursor:]
                                tail_min = sum(
                                    max(4, int((e2 - s2) * 0.75))
                                    for (s2, e2), (_, k2) in zip(
                                        spans[sp_i + 1 :], span_en[sp_i + 1 :]
                                    )
                                    if k2 == en_key
                                )
                                if tail_min > 0 and len(avail) >= (e - s) + tail_min:
                                    avail = avail[: len(avail) - tail_min]
                                aligned_url, end_j = _align_url_with_english(
                                    box.text[s:e], avail
                                )
                                parts.append(aligned_url)
                                if end_j > 0:
                                    en_cursor += end_j
                            else:
                                parts.append(_normalize_cjk_url(box.text[s:e]))
                            text_cursor = e
                        parts.append(box.text[text_cursor:])
                        new_text = "".join(parts)
                        if new_text != box.text:
                            box = OCRTextBox(
                                text=new_text,
                                rect=box.rect,
                                confidence=box.confidence,
                            )
                            refined[idx] = box

                box_unclosed = _ends_with_unclosed_url(
                    box.text, prev_was_cont=is_wrapped_next_line
                )
                last_box_was_cont = is_wrapped_next_line
                carry_cont = box_unclosed

            seg_unclosed = _ends_with_unclosed_url(
                refined[seg[-1]].text, prev_was_cont=last_box_was_cont
            )
            cur_segments.append((seg_xs, seg_rect, seg_unclosed))

        kept_prev = [
            (p_xs, p_rect, p_unclosed)
            for p_xs, p_rect, p_unclosed in active_segments
            if (row_top - p_rect.bottom) <= max(16.0, p_rect.height * 1.1)
            and not any(
                min(c_rect.right, p_rect.right) - max(c_rect.x, p_rect.x) > 4.0
                for _, c_rect, _ in cur_segments
            )
        ]
        active_segments = kept_prev + cur_segments

    return refined


def _needs_english_ocr_refinement(boxes: list[OCRTextBox]) -> bool:
    """
    Return True when `boxes` contains at least one pure-ASCII/fullwidth-punctuation
    box or URL candidate that `refine_ascii_boxes_with_english` could refine.
    """
    return any(
        (bool(b.text.strip()) and _is_ascii_or_fullwidth_punct(b.text))
        or URL_CANDIDATE_RE.search(b.text) is not None
        for b in boxes
    )


def _upscale_small_cgimage_for_ocr(cg_image: Any) -> Any:
    """
    Upscale small `< 260x260 px` `1x` popup/crop `CGImage`s by `2x` so Apple Vision
    `VNRecognizeTextRequest` Accurate reliably detects short numeric menu rows (such as
    `154x159` Year/Month dropdowns on non-Retina `1x` displays). Normalized `[0..1]`
    Vision bounding boxes map back to `target_rect` unchanged.
    """
    try:
        w = int(Quartz.CGImageGetWidth(cg_image))
        h = int(Quartz.CGImageGetHeight(cg_image))
        if not (0 < w < 260 and 0 < h < 600):
            return cg_image
        w2, h2 = w * 2, h * 2
        cs = Quartz.CGColorSpaceCreateDeviceRGB()
        ctx = Quartz.CGBitmapContextCreate(
            None,
            w2,
            h2,
            8,
            w2 * 4,
            cs,
            Quartz.kCGImageAlphaPremultipliedLast,
        )
        if ctx is None:
            return cg_image
        Quartz.CGContextSetInterpolationQuality(ctx, Quartz.kCGInterpolationHigh)
        Quartz.CGContextDrawImage(ctx, Quartz.CGRectMake(0.0, 0.0, float(w2), float(h2)), cg_image)
        upscaled = Quartz.CGBitmapContextCreateImage(ctx)
        return upscaled if upscaled is not None else cg_image
    except Exception:  # noqa: BLE001
        return cg_image


def ocr_region(
    snapshot: WindowSnapshot,
    region: Rect | None = None,
    languages: tuple[str, ...] = ("zh-Hans", "zh-Hant", "en-US"),
    min_confidence: float = 0.20,
    uses_language_correction: bool = True,
    *,
    refine_english: bool = True,
) -> list[OCRTextBox]:
    """
    Run Apple Vision Accurate OCR on a window sub-region (or the entire window)
    and return text boxes in window-local logical point coordinates.
    """
    win_w = snapshot.bounds.width
    win_h = snapshot.bounds.height
    target_rect = (
        region.clamp(win_w, win_h)
        if region is not None
        else Rect(0.0, 0.0, win_w, win_h)
    )
    if target_rect.width < 4.0 or target_rect.height < 4.0:
        return []

    cg_w = float(Quartz.CGImageGetWidth(snapshot.cg_image))
    cg_h = float(Quartz.CGImageGetHeight(snapshot.cg_image))
    scale_x = cg_w / win_w
    scale_y = cg_h / win_h

    if region is None:
        sub_cg = snapshot.cg_image
    else:
        sub_cg = crop_cgimage(
            snapshot.cg_image,
            target_rect.x * scale_x,
            target_rect.y * scale_y,
            target_rect.width * scale_x,
            target_rect.height * scale_y,
        )
        if sub_cg is None:
            return []

    sub_cg = _upscale_small_cgimage_for_ocr(sub_cg)

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(list(languages))
    request.setUsesLanguageCorrection_(uses_language_correction)

    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
        sub_cg, None
    )
    ok, err = handler.performRequests_error_([request], None)
    if not ok:
        raise RuntimeError(f"Apple Vision OCR request failed: {err}")

    boxes = _observations_to_boxes(request.results(), target_rect, min_confidence)
    has_cjk = any(lang.startswith(("zh", "yue", "ja", "ko")) for lang in languages)
    if (
        refine_english
        and has_cjk
        and "en-US" in languages
        and _needs_english_ocr_refinement(boxes)
    ):
        en_request = Vision.VNRecognizeTextRequest.alloc().init()
        en_request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        en_request.setRecognitionLanguages_(["en-US"])
        # Keep language correction disabled on the auxiliary English pass so non-dictionary
        # URLs, slugs, IDs, and query strings are not confidence-penalized or respelled.
        en_request.setUsesLanguageCorrection_(False)
        en_ok, en_err = handler.performRequests_error_([en_request], None)
        if not en_ok:
            raise RuntimeError(f"Apple Vision OCR request failed: {en_err}")
        en_boxes = _observations_to_boxes(
            en_request.results(), target_rect, min_confidence
        )
        boxes = refine_ascii_boxes_with_english(boxes, en_boxes)

    boxes.sort(key=lambda b: (b.rect.y, b.rect.x))
    return boxes


def find_horizontal_ink_bounds(
    image_1x: Image.Image,
    region: Rect,
    *,
    contrast_threshold: int = 18,
    min_active_rows: int = 2,
    max_gap: float = 96.0,
    margin_x: float = 24.0,
    min_width: float = 160.0,
    max_width: float = 620.0,
) -> tuple[Rect, float]:
    """
    Locate the first contiguous left-aligned horizontal foreground ink cluster inside
    `region` (inset vertically away from macOS top-window highlight bevels and bottom
    dividers), returning `(cropped_rect_capped_to_max_width, raw_ink_right_x)`.
    """
    w, h = image_1x.size
    if w <= 8 or h <= 8 or region.width <= 4.0 or region.height <= 4.0:
        fallback_w = min(region.width, max_width)
        return (Rect(region.x, region.y, fallback_w, region.height), region.x)

    clamped = region.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x))
    x1 = min(w, int(math.ceil(clamped.right)))
    y0 = max(0, int(clamped.y))
    y1 = min(h, int(math.ceil(clamped.bottom)))
    span_h = y1 - y0
    if x1 - x0 < 8 or span_h < 6:
        fallback_w = min(region.width, max_width)
        return (Rect(region.x, region.y, fallback_w, region.height), region.x)

    pad_top = min(7, max(0, (span_h - 6) // 4)) if span_h >= 16 else 0
    pad_bot = min(5, max(0, (span_h - 6) // 5)) if span_h >= 16 else 0
    sy0 = y0 + pad_top
    sy1 = max(sy0 + 4, y1 - pad_bot)

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        fallback_w = min(region.width, max_width)
        return (Rect(region.x, region.y, fallback_w, region.height), region.x)

    sample_ys = sorted({sy0, min(sy1 - 1, sy0 + 1), max(sy0, sy1 - 2), sy1 - 1})
    step_x = max(1, (x1 - x0) // 32)
    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    for sx in range(x0, x1, step_x):
        for sy in sample_ys:
            r, g, b = px[sx, sy]
            rs.append(r)
            gs.append(g)
            bs.append(b)
    if not rs:
        fallback_w = min(region.width, max_width)
        return (Rect(region.x, region.y, fallback_w, region.height), region.x)
    rs.sort()
    gs.sort()
    bs.sort()
    mid = len(rs) // 2
    bg_r, bg_g, bg_b = rs[mid], gs[mid], bs[mid]

    eff_min_rows = min(min_active_rows, max(1, (sy1 - sy0) // 3))
    ink_right_x: int | None = None
    for x in range(x0, x1):
        if ink_right_x is not None and float(x - ink_right_x) >= max_gap:
            break
        active = 0
        for y in range(sy0, sy1):
            r, g, b = px[x, y]
            if (
                max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b))
                >= contrast_threshold
            ):
                active += 1
                if active >= eff_min_rows:
                    ink_right_x = x + 1
                    break

    if ink_right_x is None:
        fallback_w = min(region.width, max_width)
        return (Rect(region.x, region.y, fallback_w, region.height), region.x)

    raw_right = float(ink_right_x)
    desired_w = (raw_right - region.x) + margin_x
    cropped_w = min(region.width, max(min_width, min(max_width, desired_w)))
    return (Rect(region.x, region.y, cropped_w, region.height), raw_right)


def ocr_region_banded(
    snapshot: WindowSnapshot,
    region: Rect | None = None,
    *,
    band_height: float = 600.0,
    overlap: float = 72.0,
    min_height: float = 700.0,
    ocr_fn: Callable[[WindowSnapshot, Rect | None], list[OCRTextBox]] | None = None,
) -> list[OCRTextBox]:
    """
    Run Apple Vision OCR across tall regions (`height > min_height`, default `700pt`)
    by slicing into overlapping horizontal bands, skipping uniform solid-background
    bands, and deduplicating seam overlaps.
    """
    eff_ocr = ocr_fn or ocr_region
    win_w = snapshot.bounds.width
    win_h = snapshot.bounds.height
    target = (
        region.clamp(win_w, win_h)
        if region is not None
        else Rect(0.0, 0.0, win_w, win_h)
    )
    if target.width < 4.0 or target.height < 4.0:
        return []
    if target.height <= min_height:
        return eff_ocr(snapshot, region)

    bh = max(280.0, float(band_height))
    ov = max(32.0, min(bh * 0.35, float(overlap)))
    stride = bh - ov

    bands: list[Rect] = []
    cur_y = target.y
    while cur_y < target.bottom:
        if target.bottom - cur_y <= bh:
            y0 = min(cur_y, max(target.y, target.bottom - bh))
            bands.append(Rect(target.x, y0, target.width, target.bottom - y0))
            break
        bands.append(Rect(target.x, cur_y, target.width, bh))
        cur_y += stride

    merged: list[OCRTextBox] = []
    prev_band: Rect | None = None
    for b_idx, b_rect in enumerate(bands):
        ext = _region_rgb_extrema(snapshot.image_1x, b_rect)
        if ext is not None and max(hi - lo for lo, hi in ext) <= 10:
            prev_band = b_rect
            continue

        cur_boxes = eff_ocr(snapshot, b_rect)
        if b_idx == 0 or prev_band is None:
            merged.extend(cur_boxes)
            prev_band = b_rect
            continue

        seam_top = b_rect.y
        seam_bot = prev_band.bottom
        seam_mid = (seam_top + seam_bot) * 0.5

        if seam_bot > seam_top:
            kept_prev: list[OCRTextBox] = []
            for pb in merged:
                if not (seam_top - 4.0 <= pb.rect.center[1] <= seam_bot + 4.0):
                    kept_prev.append(pb)
                    continue
                # Drop previous-band fragments whose center falls below seam_mid (or
                # truncated prefixes strictly subsumed by a wider box in the current band).
                suppressed = False
                for cb in cur_boxes:
                    h_inter = min(pb.rect.right, cb.rect.right) - max(pb.rect.x, cb.rect.x)
                    v_inter = min(pb.rect.bottom, cb.rect.bottom) - max(pb.rect.y, cb.rect.y)
                    min_w = max(1.0, min(pb.rect.width, cb.rect.width))
                    min_h = max(1.0, min(pb.rect.height, cb.rect.height))
                    same_seam_row = h_inter / min_w >= 0.50 and (
                        v_inter / min_h >= 0.35
                        or abs(pb.rect.center[1] - cb.rect.center[1]) <= 0.60 * min_h
                    )
                    if not same_seam_row:
                        continue
                    if (
                        pb.rect.center[1] > seam_mid
                        or (seam_bot - pb.rect.bottom) < 5.0
                        or (
                            cb.rect.width > pb.rect.width * 1.15
                            and cb.rect.x <= pb.rect.x + 6.0
                        )
                    ):
                        suppressed = True
                        break
                if not suppressed:
                    kept_prev.append(pb)
            merged = kept_prev

        for cb in cur_boxes:
            if seam_bot > seam_top and (seam_top - 4.0 <= cb.rect.center[1] <= seam_bot + 4.0):
                duplicate = False
                for pb in merged:
                    if not (seam_top - 12.0 <= pb.rect.center[1] <= seam_bot + 12.0):
                        continue
                    h_inter = min(pb.rect.right, cb.rect.right) - max(pb.rect.x, cb.rect.x)
                    v_inter = min(pb.rect.bottom, cb.rect.bottom) - max(pb.rect.y, cb.rect.y)
                    min_w = max(1.0, min(pb.rect.width, cb.rect.width))
                    min_h = max(1.0, min(pb.rect.height, cb.rect.height))
                    if h_inter / min_w >= 0.50 and (
                        v_inter / min_h >= 0.35
                        or abs(pb.rect.center[1] - cb.rect.center[1]) <= 0.60 * min_h
                    ):
                        duplicate = True
                        break
                if duplicate:
                    continue
            merged.append(cb)
        prev_band = b_rect

    merged.sort(key=lambda b: (b.rect.y, b.rect.x))
    return merged


def _min_required_hits(n_samples: int, min_ratio: float) -> int:
    """Return smallest integer h in [0..n_samples+1] such that (h / n_samples) >= min_ratio."""
    if min_ratio <= 0.0:
        return 0
    hits = int(min_ratio * n_samples)
    while hits <= n_samples and (hits / n_samples) < min_ratio:
        hits += 1
    return hits


def _find_vertical_divider(
    raw: bytes,
    width: int,
    x_min: int,
    x_max: int,
    y_samples: range,
    min_edge_ratio: float,
    require_bg_step: float = 0.0,
    min_edge_diff: int = 4,
    pick_first: bool = False,
) -> int | None:
    """
    Find a persistent vertical pane boundary x in [x_min, x_max] where pixels
    transition consistently across y_samples.

    When `pick_first=True`, locks onto the first divider cluster `[first_x, first_x + 12]`
    so right-side embedded drawers (`Chat Info`) never hijack `sidebar_x`.
    """
    if x_max < x_min or not y_samples:
        return None

    stride = width * 3
    n_samples = len(y_samples)
    row_offsets = [y * stride for y in y_samples]
    max_misses = n_samples - _min_required_hits(n_samples, min_edge_ratio)
    if max_misses < 0:
        return None

    best_x: int | None = None
    best_score = -1.0
    first_x: int | None = None

    for x in range(max(1, x_min), min(width - 2, x_max) + 1):
        if pick_first and first_x is not None and x > first_x + 12:
            break
        edge_hits = 0
        misses = 0
        off_prev = (x - 1) * 3
        off_curr = x * 3
        for row in row_offsets:
            ia = row + off_prev
            ib = row + off_curr
            if (
                abs(raw[ia] - raw[ib]) >= min_edge_diff
                or abs(raw[ia + 1] - raw[ib + 1]) >= min_edge_diff
                or abs(raw[ia + 2] - raw[ib + 2]) >= min_edge_diff
            ):
                edge_hits += 1
            else:
                misses += 1
                if misses > max_misses:
                    break
        else:
            edge_ratio = edge_hits / n_samples
            bg_diff_sum = 0
            off_left = max(0, x - 6) * 3
            off_right = min(width - 1, x + 6) * 3
            for row in row_offsets:
                la = row + off_left
                ra = row + off_right
                dr = abs(raw[la] - raw[ra])
                dg = abs(raw[la + 1] - raw[ra + 1])
                db = abs(raw[la + 2] - raw[ra + 2])
                bg_diff_sum += (
                    dr if (dr >= dg and dr >= db) else (dg if dg >= db else db)
                )

            mean_bg_diff = bg_diff_sum / n_samples
            if mean_bg_diff < require_bg_step:
                continue

            if first_x is None:
                first_x = x
            score = edge_ratio + min(mean_bg_diff, 30.0) * 0.005
            # Prefer the right edge of a 1-2px divider border on ties.
            if score >= best_score - 1e-6:
                best_score = score
                best_x = x

    return best_x


def _find_horizontal_divider(
    raw: bytes,
    width: int,
    y_min: int,
    y_max: int,
    x_samples: range,
    min_edge_ratio: float,
    pick_first: bool = True,
    pick_last: bool = False,
    left_margin_xs: range | None = None,
    right_margin_xs: range | None = None,
    min_margin_ratio: float = 0.65,
) -> int | None:
    """
    Find a full-width horizontal hairline/divider y in [y_min, y_max] across x_samples.

    When left_margin_xs / right_margin_xs are provided, requires the divider to extend
    through both outer pure gutters so message bubbles, avatars, or composer quote pills
    never trigger a false match. When `pick_last=True`, scans upward from `y_max` and
    returns the bottom transition edge of the lowest full-width divider.
    """
    if y_max < y_min or not x_samples:
        return None

    stride = width * 3
    n_samples = len(x_samples)
    max_misses = n_samples - _min_required_hits(n_samples, min_edge_ratio)
    if max_misses < 0:
        return None

    x_offsets = [x * 3 for x in x_samples]
    left_offsets = [x * 3 for x in left_margin_xs] if left_margin_xs else None
    right_offsets = [x * 3 for x in right_margin_xs] if right_margin_xs else None
    max_left_misses = (
        len(left_offsets) - _min_required_hits(len(left_offsets), min_margin_ratio)
        if left_offsets
        else 0
    )
    max_right_misses = (
        len(right_offsets) - _min_required_hits(len(right_offsets), min_margin_ratio)
        if right_offsets
        else 0
    )
    if (left_offsets and max_left_misses < 0) or (
        right_offsets and max_right_misses < 0
    ):
        return None

    matches: list[tuple[int, float]] = []
    chosen_y: int | None = None
    y_iter = (
        range(y_max, max(1, y_min) - 1, -1)
        if pick_last
        else range(max(1, y_min), y_max + 1)
    )

    for y in y_iter:
        # Group contiguous 1-3px border transitions and stop once past the first border.
        if pick_first and not pick_last and chosen_y is not None and y > chosen_y + 2:
            break

        prev_row = (y - 1) * stride
        curr_row = y * stride

        if left_offsets:
            left_misses = 0
            for off in left_offsets:
                ia = prev_row + off
                ib = curr_row + off
                if not (
                    abs(raw[ia] - raw[ib]) >= 3
                    or abs(raw[ia + 1] - raw[ib + 1]) >= 3
                    or abs(raw[ia + 2] - raw[ib + 2]) >= 3
                ):
                    left_misses += 1
                    if left_misses > max_left_misses:
                        break
            if left_misses > max_left_misses:
                continue

        if right_offsets:
            right_misses = 0
            for off in right_offsets:
                ia = prev_row + off
                ib = curr_row + off
                if not (
                    abs(raw[ia] - raw[ib]) >= 3
                    or abs(raw[ia + 1] - raw[ib + 1]) >= 3
                    or abs(raw[ia + 2] - raw[ib + 2]) >= 3
                ):
                    right_misses += 1
                    if right_misses > max_right_misses:
                        break
            if right_misses > max_right_misses:
                continue

        edge_hits = 0
        misses = 0
        for off in x_offsets:
            ia = prev_row + off
            ib = curr_row + off
            if (
                abs(raw[ia] - raw[ib]) >= 3
                or abs(raw[ia + 1] - raw[ib + 1]) >= 3
                or abs(raw[ia + 2] - raw[ib + 2]) >= 3
            ):
                edge_hits += 1
            else:
                misses += 1
                if misses > max_misses:
                    break
        else:
            if pick_last:
                return y
            ratio = edge_hits / n_samples
            matches.append((y, ratio))
            if pick_first:
                chosen_y = y

    if not matches:
        return None

    if pick_first:
        assert chosen_y is not None
        return chosen_y

    return max(matches, key=lambda item: item[1])[0]


def _detect_chat_horizontal_dividers(
    raw: bytes,
    width: int,
    height: int,
    sidebar_x: int,
    chat_right_x: int,
) -> tuple[int | None, int | None]:
    """Locate `(header_y, composer_y)` horizontal dividers inside `[sidebar_x .. chat_right_x]`."""
    chat_x_start = sidebar_x + 14
    chat_x_end = min(width - 1, max(chat_x_start + 20, chat_right_x - 18))
    if chat_x_end <= chat_x_start:
        return (None, None)
    x_step = max(2, (chat_x_end - chat_x_start) // 180)
    x_samples = range(chat_x_start, chat_x_end, x_step)
    # Real WeChat 4.x's horizontal `composer_y` hairline is inset to ~[sidebar_x + 10 .. chat_right_x - 15],
    # whereas avatars begin at `sidebar_x + 18`, bubbles at `sidebar_x + 58`, and QuoteChips
    # (rounded radius=4 at `sidebar_x + 16`) leave `[sidebar_x + 10 .. sidebar_x + 16]` untouched.
    left_margin_xs = range(sidebar_x + 10, min(chat_right_x - 20, sidebar_x + 18), 2)
    right_margin_xs = range(
        max(sidebar_x + 18, chat_right_x - 52),
        max(sidebar_x + 20, chat_right_x - 18),
        2,
    )

    header_y = _find_horizontal_divider(
        raw,
        width,
        y_min=38,
        y_max=min(96, height // 4),
        x_samples=x_samples,
        min_edge_ratio=0.88,
        pick_first=True,
        left_margin_xs=left_margin_xs,
        right_margin_xs=right_margin_xs,
    )

    composer_min_y = (header_y or 52) + 48
    composer_max_y = height - 48
    composer_y = (
        _find_horizontal_divider(
            raw,
            width,
            y_min=composer_min_y,
            y_max=composer_max_y,
            x_samples=x_samples,
            min_edge_ratio=0.88,
            pick_first=False,
            pick_last=True,
            left_margin_xs=left_margin_xs,
            right_margin_xs=right_margin_xs,
        )
        if header_y is not None and composer_max_y >= composer_min_y
        else None
    )
    return (header_y, composer_y)


def _detect_docked_right_panel(
    raw: bytes,
    width: int,
    height: int,
    sidebar_x: int,
) -> tuple[int, int, int | None, int | None] | None:
    """
    Detect WeChat 4.2+'s 4th right-side docked split-view browser/album panel inside
    the main `Weixin` window, returning `(split_left, split_right, header_y, composer_y)`.

    Enforces `width - split_right >= 355` so `~280..290pt` embedded `Chat Info`
    drawers are never misclassified as a docked split-view panel.
    """
    min_chat_w = 220
    min_docked_w = 355
    x_min = max(1, sidebar_x + min_chat_w)
    x_max = min(width - 2, width - (min_docked_w - 10))
    if x_max < x_min:
        return None

    top_ys = range(10, min(46, height - 1), 2)
    body_y0 = max(56, int(height * 0.08))
    body_y1 = max(body_y0 + 40, min(height - 24, int(height * 0.94)))
    body_ys = range(body_y0, body_y1, max(2, (body_y1 - body_y0) // 200))
    if not top_ys or not body_ys:
        return None

    stride = width * 3
    top_rows = [y * stride for y in top_ys]
    body_rows = [y * stride for y in body_ys]
    n_top = len(top_rows)
    n_body = len(body_rows)

    hit_cols: list[tuple[int, float, float]] = []
    for x in range(x_min, x_max + 1):
        off_prev = (x - 1) * 3
        off_curr = x * 3
        top_hits = 0
        for row in top_rows:
            ia = row + off_prev
            ib = row + off_curr
            if (
                abs(raw[ia] - raw[ib]) >= 3
                or abs(raw[ia + 1] - raw[ib + 1]) >= 3
                or abs(raw[ia + 2] - raw[ib + 2]) >= 3
            ):
                top_hits += 1
        top_ratio = top_hits / n_top
        if top_ratio < 0.68:
            continue

        body_hits = 0
        max_body_misses = n_body - _min_required_hits(n_body, 0.78)
        body_misses = 0
        for row in body_rows:
            ia = row + off_prev
            ib = row + off_curr
            if (
                abs(raw[ia] - raw[ib]) >= 3
                or abs(raw[ia + 1] - raw[ib + 1]) >= 3
                or abs(raw[ia + 2] - raw[ib + 2]) >= 3
            ):
                body_hits += 1
            else:
                body_misses += 1
                if body_misses > max_body_misses:
                    break
        else:
            hit_cols.append((x, top_ratio, body_hits / n_body))

    if not hit_cols:
        return None

    groups: list[list[tuple[int, float, float]]] = []
    for col in hit_cols:
        if (
            groups
            and col[0] - groups[-1][-1][0] <= 8
            and col[0] - groups[-1][0][0] <= 12
        ):
            groups[-1].append(col)
        else:
            groups.append([col])

    # Evaluate rightmost splitter candidates first so a coexisting embedded Chat Info
    # drawer inside chat_pane never shadows the outer docked-panel splitter sash.
    for grp in reversed(groups):
        split_left = grp[0][0]
        split_right = grp[-1][0]
        if split_left - sidebar_x < min_chat_w or (width - split_right) < min_docked_w:
            continue
        hdr_y, comp_y = _detect_chat_horizontal_dividers(
            raw, width, height, sidebar_x, split_left
        )
        if hdr_y is not None and comp_y is not None:
            return (split_left, split_right, hdr_y, comp_y)

        best_top = max(c[1] for c in grp)
        best_body = max(c[2] for c in grp)
        if best_top >= 0.75 and best_body >= 0.85:
            off_l = max(0, split_left - 5) * 3
            off_r = min(width - 1, split_right + 5) * 3
            bg_diff = 0
            for row in body_rows:
                la = row + off_l
                ra = row + off_r
                bg_diff += max(
                    abs(raw[la] - raw[ra]),
                    abs(raw[la + 1] - raw[ra + 1]),
                    abs(raw[la + 2] - raw[ra + 2]),
                )
            mean_bg_diff = bg_diff / n_body
            if (split_right - split_left) >= 2 or mean_bg_diff >= 3.0:
                return (split_left, split_right, hdr_y, comp_y)

    return None


def detect_main_window_layout(image_1x: Image.Image) -> MainWindowLayout:
    """
    Detect WeChat's dynamic multi-pane geometry directly from a 1x logical-point
    RGB window image, adapting to arbitrary window sizes and splitter positions.
    """
    width, height = image_1x.size
    if width < 450 or height < 320:
        raise ValueError(
            f"WeChat main window image too small for 3-pane layout: {width}x{height}"
        )

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    raw = rgb.tobytes()
    y_start = max(56, int(height * 0.08))
    y_end = max(y_start + 40, min(height - 40, int(height * 0.92)))
    y_step = max(2, (y_end - y_start) // 240)
    y_samples = range(y_start, y_end, y_step)

    # WeChat's left navigation rail is fixed at ~58..64pt wide across all window sizes,
    # whereas session-list avatars begin at x >= 70. Bounding x_max <= 68 and requiring
    # full-height continuity (min_edge_ratio >= 0.80) prevents dense sidebar avatars in
    # Light Mode from hijacking nav_x before the subtle 2-3 RGB-level Light Mode pass runs.
    nav_max_x = min(68, width // 4)
    nav_x = _find_vertical_divider(
        raw,
        width,
        x_min=44,
        x_max=nav_max_x,
        y_samples=y_samples,
        min_edge_ratio=0.80,
        require_bg_step=6.0,
        min_edge_diff=4,
    )
    if nav_x is None:
        # In WeChat 4.x Light Mode, nav_rail ~(233,233,233) and sidebar ~(230,230,232)
        # transition cleanly by 2-3 RGB levels without a dark 1px hairline.
        nav_x = _find_vertical_divider(
            raw,
            width,
            x_min=48,
            x_max=nav_max_x,
            y_samples=y_samples,
            min_edge_ratio=0.75,
            require_bg_step=2.0,
            min_edge_diff=2,
        )
    if nav_x is None:
        nav_x = _find_vertical_divider(
            raw,
            width,
            x_min=44,
            x_max=nav_max_x,
            y_samples=y_samples,
            min_edge_ratio=0.60,
            require_bg_step=6.0,
            min_edge_diff=4,
        )
    if nav_x is None:
        raise RuntimeError(
            f"Could not detect WeChat left navigation rail divider in {width}x{height} window"
        )

    # At minimum window width (484-500pt in WeChat 4.2+), WeChat collapses the session
    # sidebar to a 60-76pt avatar-only strip (avatars at nav_x+10..nav_x+50, divider at
    # nav_x+60..76 = 120..136); users can also drag `sidebar_x` arbitrarily wide while
    # leaving >=160pt for `chat_pane`.
    sidebar_max_x = max(nav_x + 80, width - 160)
    sidebar_x = _find_vertical_divider(
        raw,
        width,
        x_min=nav_x + 54,
        x_max=sidebar_max_x,
        y_samples=y_samples,
        min_edge_ratio=0.72,
        require_bg_step=8.0,
        pick_first=True,
    )
    if sidebar_x is None:
        # Light Mode with no active chat open renders an #EDEDED ~(237,237,237) empty
        # right pane next to the ~(230,230,232) session sidebar (~7 RGB-level step).
        sidebar_x = _find_vertical_divider(
            raw,
            width,
            x_min=nav_x + 54,
            x_max=sidebar_max_x,
            y_samples=y_samples,
            min_edge_ratio=0.88,
            require_bg_step=2.0,
            min_edge_diff=2,
            pick_first=True,
        )
    if sidebar_x is None:
        raise RuntimeError(
            f"Could not detect WeChat sidebar/chat vertical divider in {width}x{height} window"
        )

    header_y, composer_y = _detect_chat_horizontal_dividers(
        raw, width, height, sidebar_x, width
    )
    chat_right_x = width
    docked_panel: Rect | None = None
    if (header_y is None or composer_y is None) and (width - sidebar_x) >= 580:
        docked = _detect_docked_right_panel(raw, width, height, sidebar_x)
        if docked is not None:
            split_left, split_right, header_y, composer_y = docked
            chat_right_x = split_left
            docked_panel = Rect(
                float(split_right),
                0.0,
                float(width - split_right),
                float(height),
            )

    sidebar_top_h = float(header_y) if header_y is not None else 52.0
    nav_rail = Rect(0.0, 0.0, float(nav_x), float(height))
    sidebar_w = float(sidebar_x - nav_x)
    sidebar_search_bar = Rect(float(nav_x), 0.0, sidebar_w, sidebar_top_h)
    sidebar_list = Rect(
        float(nav_x), sidebar_top_h, sidebar_w, float(height) - sidebar_top_h
    )
    chat_w = float(chat_right_x - sidebar_x)
    chat_pane = Rect(float(sidebar_x), 0.0, chat_w, float(height))

    if header_y is not None and composer_y is not None:
        chat_header: Rect | None = Rect(float(sidebar_x), 0.0, chat_w, float(header_y))
        message_area: Rect | None = Rect(
            float(sidebar_x),
            float(header_y),
            chat_w,
            float(composer_y - header_y),
        )
        composer_area: Rect | None = Rect(
            float(sidebar_x),
            float(composer_y),
            chat_w,
            float(height - composer_y),
        )
    else:
        chat_header = None
        message_area = None
        composer_area = None

    logger.debug(
        "Detected WeChat layout (%dx%d): nav_x=%d, sidebar_x=%d, chat_right_x=%d, header_y=%s, composer_y=%s, docked=%s",
        width,
        height,
        nav_x,
        sidebar_x,
        chat_right_x,
        header_y,
        composer_y,
        docked_panel,
    )
    return MainWindowLayout(
        window_size=(width, height),
        nav_rail=nav_rail,
        sidebar_search_bar=sidebar_search_bar,
        sidebar_list=sidebar_list,
        chat_pane=chat_pane,
        chat_header=chat_header,
        message_area=message_area,
        composer_area=composer_area,
        docked_panel=docked_panel,
    )
