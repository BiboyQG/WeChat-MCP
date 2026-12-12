from __future__ import annotations

from dataclasses import dataclass
import math
from operator import sub
from typing import Any

import Quartz
import Vision
from PIL import Image

from .logging_config import logger

MAIN_WINDOW_TITLES = frozenset({"Weixin", "微信", "WeChat"})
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
    }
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

    def offset(self, dx: float, dy: float) -> Rect:
        return Rect(self.x + dx, self.y + dy, self.width, self.height)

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


def ensure_screen_recording_permission() -> None:
    """Raise RuntimeError if macOS Screen Recording permission is missing."""
    if not Quartz.CGPreflightScreenCaptureAccess():
        raise RuntimeError(
            "macOS Screen Recording permission is required for WeChat-MCP vision "
            "detection. Enable it in System Settings -> Privacy & Security -> "
            "Screen Recording for your terminal application, then restart the terminal."
        )


def list_wechat_windows(pid: int) -> list[dict[str, Any]]:
    """Return visible standard (layer-0) CGWindow dictionaries belonging to WeChat."""
    options = (
        Quartz.kCGWindowListOptionOnScreenOnly
        | Quartz.kCGWindowListExcludeDesktopElements
    )
    raw_windows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    result: list[dict[str, Any]] = []
    for win in raw_windows:
        if win.get("kCGWindowOwnerPID") != pid:
            continue
        if win.get("kCGWindowLayer", 0) != 0:
            continue
        if float(win.get("kCGWindowAlpha", 1.0)) <= 0.01:
            continue
        bounds = win.get("kCGWindowBounds") or {}
        width = float(bounds.get("Width", 0.0))
        height = float(bounds.get("Height", 0.0))
        if width < 120.0 or height < 80.0:
            continue
        result.append(
            {
                "window_id": int(win["kCGWindowNumber"]),
                "title": str(win.get("kCGWindowName") or ""),
                "bounds": Rect(
                    x=float(bounds.get("X", 0.0)),
                    y=float(bounds.get("Y", 0.0)),
                    width=width,
                    height=height,
                ),
            }
        )
    return result


def find_wechat_window_by_title(pid: int, title: str) -> dict[str, Any] | None:
    """Locate a visible WeChat window whose title matches exactly."""
    for win in list_wechat_windows(pid):
        if win["title"] == title:
            return win
    return None


def find_search_popup_window(
    pid: int, main_bounds: Rect, min_height: float = 85.0
) -> dict[str, Any] | None:
    """
    Locate WeChat 4.x's floating global-search popover window (typically layer > 0).
    """
    options = (
        Quartz.kCGWindowListOptionOnScreenOnly
        | Quartz.kCGWindowListExcludeDesktopElements
    )
    raw_windows = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID) or []
    candidates: list[dict[str, Any]] = []
    for win in raw_windows:
        if win.get("kCGWindowOwnerPID") != pid:
            continue
        layer = int(win.get("kCGWindowLayer", 0))
        if layer <= 0:
            continue
        if float(win.get("kCGWindowAlpha", 1.0)) <= 0.01:
            continue
        bounds = win.get("kCGWindowBounds") or {}
        width = float(bounds.get("Width", 0.0))
        height = float(bounds.get("Height", 0.0))
        x = float(bounds.get("X", 0.0))
        y = float(bounds.get("Y", 0.0))
        # Default min_height=85 excludes collapsed-mode empty search input bars (~54pt);
        # callers dismissing any open search overlay pass min_height=40.
        if width < 180.0 or height < min_height:
            continue
        if not (main_bounds.x - 50.0 <= x <= main_bounds.x + main_bounds.width * 0.65):
            continue
        candidates.append(
            {
                "window_id": int(win["kCGWindowNumber"]),
                "title": str(win.get("kCGWindowName") or ""),
                "layer": layer,
                "bounds": Rect(x=x, y=y, width=width, height=height),
            }
        )
    if not candidates:
        return None
    return max(candidates, key=lambda w: w["bounds"].width * w["bounds"].height)


def max_region_brightness(image_1x: Image.Image, rect: Rect) -> int:
    """Return the peak channel intensity [0..255] inside rect on a 1x RGB image."""
    clamped = rect.clamp(float(image_1x.width), float(image_1x.height))
    x0 = int(clamped.x)
    y0 = int(clamped.y)
    x1 = min(image_1x.width, int(clamped.right) + 1)
    y1 = min(image_1x.height, int(clamped.bottom) + 1)
    if x1 <= x0 or y1 <= y0:
        return 0
    crop = image_1x.crop((x0, y0, x1, y1))
    if crop.mode != "RGB":
        crop = crop.convert("RGB")
    return max(hi for _, hi in crop.getextrema())


def min_region_channel(image_1x: Image.Image, rect: Rect) -> int:
    """Return the minimum channel intensity [0..255] inside rect on a 1x RGB image."""
    clamped = rect.clamp(float(image_1x.width), float(image_1x.height))
    x0 = int(clamped.x)
    y0 = int(clamped.y)
    x1 = min(image_1x.width, int(clamped.right) + 1)
    y1 = min(image_1x.height, int(clamped.bottom) + 1)
    if x1 <= x0 or y1 <= y0:
        return 255
    crop = image_1x.crop((x0, y0, x1, y1))
    if crop.mode != "RGB":
        crop = crop.convert("RGB")
    return min(lo for lo, _ in crop.getextrema())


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


def compute_row_profile(
    image_1x: Image.Image, area: Rect, num_bands: int = 16
) -> list[tuple[float, ...]]:
    """
    Compute a 2D multi-band horizontal luminance profile (one `num_bands`-tuple per row)
    so narrow vs wide bubbles cannot alias during vertical scroll-shift estimation.
    """
    clamped = area.clamp(float(image_1x.width), float(image_1x.height))
    x0 = max(0, int(clamped.x) + 16)
    y0 = max(0, int(clamped.y) + 8)
    x1 = max(x0 + 8, min(image_1x.width, int(clamped.right) - 24))
    y1 = max(y0 + 8, min(image_1x.height, int(clamped.bottom) - 8))
    if x1 <= x0 or y1 <= y0:
        return []

    crop = image_1x.crop((x0, y0, x1, y1))
    if crop.mode != "RGB":
        crop = crop.convert("RGB")
    raw = crop.tobytes()

    span_w = x1 - x0
    stride = span_w * 3
    bands = max(1, min(num_bands, span_w // 8 or 1))
    band_specs: list[tuple[int, int, int, int, int, int, int]] = []
    for b in range(bands):
        bx0 = (b * span_w) // bands
        bx1 = max(bx0 + 1, ((b + 1) * span_w) // bands)
        last_x = bx0 + ((bx1 - 1 - bx0) // 3) * 3
        r0 = bx0 * 3
        r1 = last_x * 3 + 1
        cnt = (last_x - bx0) // 3 + 1
        band_specs.append((r0, r1, r0 + 1, r1 + 1, r0 + 2, r1 + 2, cnt))

    n_rows = y1 - y0
    profile: list[tuple[float, ...]] = []
    for r_idx in range(n_rows):
        roff = r_idx * stride
        profile.append(
            tuple(
                (
                    sum(raw[roff + r0 : roff + r1 : 9])
                    + 2 * sum(raw[roff + g0 : roff + g1 : 9])
                    + sum(raw[roff + b0 : roff + b1 : 9])
                )
                / cnt
                for r0, r1, g0, g1, b0, b1, cnt in band_specs
            )
        )
    return profile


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
    if n < 60:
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

    clamped_ratio = max(0.25, min(0.75, max_shift_ratio))
    max_shift = min(1100, max(1, min(n - 40, int(n * clamped_ratio))))
    threshold = max(0.72, min(r0 + 0.03, 0.5 * (r0 + 1.0)))
    step = 1 if n <= 520 else 2

    scored: list[tuple[float, int]] = []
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


def find_main_wechat_window(pid: int) -> dict[str, Any]:
    """
    Locate the main WeChat window across arbitrary displays and window managers.

    Prefers an explicit main window title ('Weixin' / '微信') and falls
    back to the largest non-dialog layer-0 WeChat window (>= 450x320 pt).
    """
    windows = list_wechat_windows(pid)
    if not windows:
        raise RuntimeError("No visible WeChat windows found on screen")

    titled = [
        w
        for w in windows
        if w["title"] in MAIN_WINDOW_TITLES
        and w["bounds"].width >= 450.0
        and w["bounds"].height >= 320.0
    ]
    if titled:
        return max(titled, key=lambda w: w["bounds"].width * w["bounds"].height)

    candidates = [
        w
        for w in windows
        if w["title"] not in EXCLUDED_MAIN_WINDOW_TITLES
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


def capture_window(window_info: dict[str, Any]) -> WindowSnapshot:
    """
    Capture a single WeChat window by CGWindowID so multi-monitor negative coordinates
    and overlapping windows do not corrupt the frame.
    """
    ensure_screen_recording_permission()
    bounds: Rect = window_info["bounds"]
    window_id: int = window_info["window_id"]
    cg_rect = Quartz.CGRectMake(bounds.x, bounds.y, bounds.width, bounds.height)
    cg_image = Quartz.CGWindowListCreateImage(
        cg_rect,
        Quartz.kCGWindowListOptionIncludingWindow,
        window_id,
        Quartz.kCGWindowImageBoundsIgnoreFraming,
    )
    if cg_image is None:
        raise RuntimeError(
            f"CGWindowListCreateImage failed for window_id={window_id} ({bounds})"
        )

    pil_native = cgimage_to_pil(cg_image)
    target_w = max(1, int(round(bounds.width)))
    target_h = max(1, int(round(bounds.height)))
    if pil_native.size == (target_w, target_h):
        pil_1x = pil_native
    else:
        pil_1x = pil_native.resize((target_w, target_h), Image.Resampling.BILINEAR)

    return WindowSnapshot(
        window_id=window_id,
        title=window_info["title"],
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


_CJK_FULLWIDTH_PUNCT = frozenset("［］（）｛｝：；，。！？、～—…‘’“”《》【】")


def _is_ascii_or_fullwidth_punct(text: str) -> bool:
    """Return True if text contains only ASCII characters or CJK fullwidth punctuation."""
    return all(ch.isascii() or ch in _CJK_FULLWIDTH_PUNCT for ch in text)


def refine_ascii_boxes_with_english(
    primary_boxes: list[OCRTextBox],
    english_boxes: list[OCRTextBox],
) -> list[OCRTextBox]:
    """
    Replace Latin text decoded by Apple's CJK recognizer (which occasionally
    confuses Latin glyphs like 'f'/'t' or substitutes fullwidth brackets '［］')
    with the dedicated en-US recognizer output when bounding boxes align, while
    leaving all CJK/mixed boxes untouched.
    """
    if not english_boxes:
        return primary_boxes

    refined: list[OCRTextBox] = []
    for box in primary_boxes:
        if not _is_ascii_or_fullwidth_punct(box.text):
            refined.append(box)
            continue

        best_en: OCRTextBox | None = None
        best_overlap = 0.0
        for en_box in english_boxes:
            if not en_box.text.isascii():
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
            refined.append(
                OCRTextBox(
                    text=best_en.text,
                    rect=box.rect,
                    confidence=best_en.confidence,
                )
            )
        else:
            refined.append(box)
    return refined


def ocr_region(
    snapshot: WindowSnapshot,
    region: Rect | None = None,
    languages: tuple[str, ...] = ("zh-Hans", "zh-Hant", "en-US"),
    min_confidence: float = 0.20,
    uses_language_correction: bool = True,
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
        crop_rect = Quartz.CGRectMake(
            target_rect.x * scale_x,
            target_rect.y * scale_y,
            target_rect.width * scale_x,
            target_rect.height * scale_y,
        )
        sub_cg = Quartz.CGImageCreateWithImageInRect(snapshot.cg_image, crop_rect)
        if sub_cg is None:
            return []

    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setRecognitionLanguages_(list(languages))
    request.setUsesLanguageCorrection_(uses_language_correction)
    requests = [request]

    has_cjk = any(lang.startswith(("zh", "yue", "ja", "ko")) for lang in languages)
    en_request = None
    if has_cjk and "en-US" in languages:
        en_request = Vision.VNRecognizeTextRequest.alloc().init()
        en_request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        en_request.setRecognitionLanguages_(["en-US"])
        en_request.setUsesLanguageCorrection_(uses_language_correction)
        requests.append(en_request)

    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
        sub_cg, None
    )
    ok, err = handler.performRequests_error_(requests, None)
    if not ok:
        raise RuntimeError(f"Apple Vision OCR request failed: {err}")

    boxes = _observations_to_boxes(request.results(), target_rect, min_confidence)
    if en_request is not None:
        en_boxes = _observations_to_boxes(
            en_request.results(), target_rect, min_confidence
        )
        boxes = refine_ascii_boxes_with_english(boxes, en_boxes)

    boxes.sort(key=lambda b: (b.rect.y, b.rect.x))
    return boxes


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
) -> int | None:
    """
    Find a persistent vertical pane boundary x in [x_min, x_max] where pixels
    transition consistently across y_samples.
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

    for x in range(max(1, x_min), min(width - 2, x_max) + 1):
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
    left_margin_xs: range | None = None,
    right_margin_xs: range | None = None,
    min_margin_ratio: float = 0.65,
) -> int | None:
    """
    Find a full-width horizontal hairline/divider y in [y_min, y_max] across x_samples.

    When left_margin_xs / right_margin_xs are provided, requires the divider to extend
    through both outer avatar margins so wide message bubbles or image cards inside the
    chat history never trigger a false match.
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

    for y in range(max(1, y_min), y_max + 1):
        # Group contiguous 1-3px border transitions and stop once past the first border.
        if pick_first and chosen_y is not None and y > chosen_y + 2:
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

    # At minimum window width (500pt), WeChat collapses the session sidebar to a 76pt
    # avatar-only strip (avatars at nav_x+10..nav_x+50, divider at nav_x+76 = 136).
    sidebar_max_x = min(width - 200, max(nav_x + 160, int(width * 0.62)))
    sidebar_x = _find_vertical_divider(
        raw,
        width,
        x_min=nav_x + 64,
        x_max=sidebar_max_x,
        y_samples=y_samples,
        min_edge_ratio=0.72,
        require_bg_step=8.0,
    )
    if sidebar_x is None:
        # Light Mode with no active chat open renders an #EDEDED ~(237,237,237) empty
        # right pane next to the ~(230,230,232) session sidebar (~7 RGB-level step).
        sidebar_x = _find_vertical_divider(
            raw,
            width,
            x_min=nav_x + 64,
            x_max=sidebar_max_x,
            y_samples=y_samples,
            min_edge_ratio=0.88,
            require_bg_step=2.0,
            min_edge_diff=2,
        )
    if sidebar_x is None:
        raise RuntimeError(
            f"Could not detect WeChat sidebar/chat vertical divider in {width}x{height} window"
        )

    chat_x_start = sidebar_x + 18
    chat_x_end = max(chat_x_start + 20, width - 22)
    x_step = max(2, (chat_x_end - chat_x_start) // 180)
    x_samples = range(chat_x_start, chat_x_end, x_step)
    left_margin_xs = range(sidebar_x + 18, min(width - 22, sidebar_x + 54), 2)
    right_margin_xs = range(max(sidebar_x + 18, width - 56), max(sidebar_x + 20, width - 22), 2)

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

    composer_min_y = max((header_y or 52) + 80, int(height * 0.34))
    composer_max_y = height - 72
    composer_y = (
        _find_horizontal_divider(
            raw,
            width,
            y_min=composer_min_y,
            y_max=composer_max_y,
            x_samples=x_samples,
            min_edge_ratio=0.88,
            pick_first=True,
            left_margin_xs=left_margin_xs,
            right_margin_xs=right_margin_xs,
        )
        if header_y is not None and composer_max_y >= composer_min_y
        else None
    )

    sidebar_top_h = float(header_y) if header_y is not None else 52.0
    nav_rail = Rect(0.0, 0.0, float(nav_x), float(height))
    sidebar_w = float(sidebar_x - nav_x)
    sidebar_search_bar = Rect(float(nav_x), 0.0, sidebar_w, sidebar_top_h)
    sidebar_list = Rect(
        float(nav_x), sidebar_top_h, sidebar_w, float(height) - sidebar_top_h
    )
    chat_w = float(width - sidebar_x)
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
        "Detected WeChat layout (%dx%d): nav_x=%d, sidebar_x=%d, header_y=%s, composer_y=%s",
        width,
        height,
        nav_x,
        sidebar_x,
        header_y,
        composer_y,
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
    )
