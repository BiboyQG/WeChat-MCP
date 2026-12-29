from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any

from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    kAXChildrenAttribute,
    kAXEnabledAttribute,
    kAXHeaderAttribute,
    kAXIdentifierAttribute,
    kAXMainAttribute,
    kAXMenuBarAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXRaiseAction,
    kAXRowsAttribute,
    kAXSelectedRowsAttribute,
    kAXSizeAttribute,
    kAXTitleAttribute,
    kAXValueAttribute,
    kAXWindowsAttribute,
)
from PIL import Image
import Quartz

from .logging_config import logger
from .wechat_errors import (
    find_structured_runtime_error,
    find_wechat_operation_error,
)
from .wechat_input import (
    is_in_foreground_lease,
    is_live_wechat_pid,
    is_routed_backend_available,
    passive_click_context,
    require_foreground_session,
    target_window_context,
)
from .wechat_accessibility import (
    KEY_1,
    KEY_2,
    KEY_4,
    KEY_A,
    KEY_DELETE,
    KEY_G,
    KEY_RETURN,
    _get_running_wechat_pid,
    activate_wechat,
    ax_get,
    axvalue_to_point,
    axvalue_to_size,
    click_screen_point,
    count_wechat_green_in_rect,
    find_bottom_action_box,
    get_wechat_ax_app,
    long_press_screen_point,
    paste_text,
    poll_until,
    press_escape,
    send_key_with_modifiers,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    detect_main_window_layout,
    find_main_wechat_window,
    list_wechat_windows,
    ocr_region,
)

SUPPORTED_IMAGE_EXTENSIONS = frozenset(
    {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".bmp", ".tiff", ".tif"}
)
SUPPORTED_VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v"})
MAX_MOMENT_IMAGES = 9

MOMENTS_WINDOW_TITLES = frozenset({"Moments", "朋友圈"})
_WINDOW_MENU_TITLES = frozenset({"Window", "窗口"})
_CANCEL_LABELS = frozenset({"cancel", "取消"})
_POST_LABELS = frozenset({"post", "发表"})
_PLACEHOLDER_PREFIXES = ("say something", "这一刻的想法")
_COMPOSER_META_KEYWORDS = (
    "mention",
    "visible to",
    "location",
    "提醒谁看",
    "谁可以看",
    "所在位置",
)


def validate_moment_inputs(
    content: str,
    media_paths: list[str] | str | None = None,
) -> tuple[str, list[Path], dict[str, Any] | None]:
    """
    Validate Moments text `content` and optional `media_paths` upfront before any GUI action.

    WeChat Moments rules:
    - Text-only posts require non-empty `content`.
    - Media posts allow optional `content` (including empty string) plus either
      1..9 image files OR 1 video file (mixing images and videos is not supported).
    """
    if not isinstance(content, str):
        return "", [], {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "content must be a string",
            "content": content,
            "stage": "validate_input",
        }

    if media_paths is None:
        raw_list: list[str] = []
    elif isinstance(media_paths, str):
        raw_list = [media_paths] if media_paths.strip() else []
    elif isinstance(media_paths, list):
        if len(media_paths) == 0:
            raw_list = []
        elif all(isinstance(p, str) and p.strip() for p in media_paths):
            raw_list = [p.strip() for p in media_paths]
        else:
            return content, [], {
                "ok": False,
                "error_code": "invalid_argument",
                "error": "Each item in media_paths must be a non-empty file path string",
                "content": content,
                "stage": "validate_input",
            }
    else:
        return content, [], {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "media_paths must be a list of file path strings or None",
            "content": content,
            "stage": "validate_input",
        }

    if not raw_list and not content.strip():
        return content, [], {
            "ok": False,
            "error_code": "invalid_argument",
            "error": "Provide non-empty content, media_paths (up to 9 images or 1 video), or both.",
            "content": content,
            "stage": "validate_input",
        }

    resolved: list[Path] = []
    image_count = 0
    video_count = 0

    for raw_path in raw_list:
        p = Path(raw_path).expanduser().resolve()
        if not p.exists() or not p.is_file():
            return content, [], {
                "ok": False,
                "error_code": "file_not_found",
                "error": f"Media file does not exist: {raw_path}",
                "content": content,
                "stage": "validate_input",
            }
        if p.stat().st_size <= 0:
            return content, [], {
                "ok": False,
                "error_code": "invalid_media",
                "error": f"Media file is empty (0 bytes): {raw_path}",
                "content": content,
                "stage": "validate_input",
            }
        ext = p.suffix.lower()
        if ext in SUPPORTED_IMAGE_EXTENSIONS:
            image_count += 1
        elif ext in SUPPORTED_VIDEO_EXTENSIONS:
            video_count += 1
        else:
            supported = sorted(SUPPORTED_IMAGE_EXTENSIONS | SUPPORTED_VIDEO_EXTENSIONS)
            return content, [], {
                "ok": False,
                "error_code": "invalid_media",
                "error": (
                    f"Unsupported media file extension {ext!r} for {raw_path}. "
                    f"Supported: {', '.join(supported)}"
                ),
                "content": content,
                "stage": "validate_input",
            }
        resolved.append(p)

    if image_count > 0 and video_count > 0:
        return content, [], {
            "ok": False,
            "error_code": "invalid_media",
            "error": "WeChat Moments allows either up to 9 images or 1 video per post, not mixed images and video.",
            "content": content,
            "stage": "validate_input",
        }
    if image_count > MAX_MOMENT_IMAGES:
        return content, [], {
            "ok": False,
            "error_code": "invalid_media",
            "error": f"WeChat Moments allows at most {MAX_MOMENT_IMAGES} images per post (got {image_count}).",
            "content": content,
            "stage": "validate_input",
        }
    if video_count > 1:
        return content, [], {
            "ok": False,
            "error_code": "invalid_media",
            "error": f"WeChat Moments allows at most 1 video per post (got {video_count}).",
            "content": content,
            "stage": "validate_input",
        }

    return content, resolved, None


def _stage_media_files(
    media_files: list[Path],
    staging_root: Path | None = None,
) -> Path:
    """
    Stage `media_files` into a clean numbered directory (`01_media.ext`, `02_media.ext`, ...)
    so macOS NSOpenPanel ListView can select all files in exact caller order in one pass,
    while keeping staged files persistent on disk for async thumbnail/draft use.
    """
    root = staging_root or (
        Path.home() / "Library" / "Caches" / "wechat_mcp" / "moments_staging"
    )
    root.mkdir(parents=True, exist_ok=True)

    now = time.time()
    for child in root.iterdir():
        try:
            if child.is_dir() and child.name.startswith("batch_"):
                if now - child.stat().st_mtime > 3600.0:
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass

    batch_dir = root / f"batch_{time.time_ns()}"
    batch_dir.mkdir(parents=True, exist_ok=True)

    for idx, src in enumerate(media_files, start=1):
        dst = batch_dir / f"{idx:02d}_media{src.suffix.lower()}"
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    return batch_dir


def _find_ax_by_identifier(
    root: Any, target_id: str, max_depth: int = 9
) -> Any | None:
    if root is None or max_depth < 0:
        return None
    if ax_get(root, kAXIdentifierAttribute) == target_id:
        return root
    for child in ax_get(root, kAXChildrenAttribute) or []:
        hit = _find_ax_by_identifier(child, target_id, max_depth - 1)
        if hit is not None:
            return hit
    return None


def _wait_for_open_panel(timeout: float = 3.2) -> Any | None:
    ax_app: Any | None = None

    def _probe() -> Any | None:
        nonlocal ax_app
        try:
            if ax_app is None:
                ax_app = get_wechat_ax_app()
            return _find_ax_by_identifier(ax_app, "open-panel")
        except Exception:  # noqa: BLE001
            ax_app = None
            return None

    return poll_until(_probe, timeout=timeout, interval=0.12)


def _close_open_panel_if_present() -> None:
    try:
        ax_app = get_wechat_ax_app()
        panel = _find_ax_by_identifier(ax_app, "open-panel")
        if panel is None:
            return
        goto_win = _find_ax_by_identifier(panel, "GoToWindow")
        if goto_win is not None:
            press_escape()
            time.sleep(0.2)
        cancel_btn = _find_ax_by_identifier(panel, "CancelButton")
        if cancel_btn is not None:
            AXUIElementPerformAction(cancel_btn, kAXPressAction)
        else:
            press_escape()
        time.sleep(0.3)
    except Exception:  # noqa: BLE001
        pass


_STAGED_MEDIA_ROW_RE = re.compile(r"^(\d{2})_media(?:\.|$)")


def _list_view_media_rows(list_view: Any) -> list[tuple[Any, int]]:
    """
    Return `(row_element, staged_1_based_index)` for staged media rows in `ListView`,
    matching both visible extensions (`01_media.png`) and hidden extensions (`01_media`)
    while skipping non-file group header rows.
    """
    matched: list[tuple[Any, int]] = []
    for row in ax_get(list_view, kAXRowsAttribute) or []:
        found_idx: int | None = None
        for cell in ax_get(row, kAXChildrenAttribute) or []:
            for gc in ax_get(cell, kAXChildrenAttribute) or []:
                val = ax_get(gc, kAXValueAttribute)
                if isinstance(val, str):
                    m = _STAGED_MEDIA_ROW_RE.match(val.strip())
                    if m is not None:
                        found_idx = int(m.group(1))
                        break
            if found_idx is not None:
                break
        if found_idx is not None:
            matched.append((row, found_idx))
    return matched


def _select_staged_files_in_open_panel(
    open_panel: Any, staged_dir: Path, expected_count: int
) -> None:
    """
    Drive macOS's native AppKit `NSOpenPanel` (`id='open-panel'`) to `staged_dir`,
    ensure strict ascending filename sort (`01..expected_count`) in ListView, select
    all staged media files, confirm `OKButton`, and verify the panel closes.
    """
    completed = False
    try:
        # Switch NSOpenPanel to ListView (Cmd+2) so deep directory trees
        # never push file columns horizontally off-screen.
        send_key_with_modifiers(KEY_2, Quartz.kCGEventFlagMaskCommand)
        time.sleep(0.25)

        goto_win = _find_ax_by_identifier(open_panel, "GoToWindow")
        if goto_win is None:
            send_key_with_modifiers(
                KEY_G, Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskShift
            )
            goto_win = poll_until(
                lambda: _find_ax_by_identifier(open_panel, "GoToWindow"),
                timeout=1.8,
                interval=0.1,
            )

        if goto_win is None:
            raise RuntimeError("Could not open 'Go to Folder' sheet in Select File panel")

        path_tf = _find_ax_by_identifier(goto_win, "PathTextField")
        if path_tf is None:
            raise RuntimeError("Could not locate PathTextField in Go to Folder sheet")

        tf_pos = axvalue_to_point(ax_get(path_tf, kAXPositionAttribute))
        tf_sz = axvalue_to_size(ax_get(path_tf, kAXSizeAttribute))
        if tf_pos is not None and tf_sz is not None:
            click_screen_point(tf_pos[0] + tf_sz[0] * 0.5, tf_pos[1] + tf_sz[1] * 0.5)
            time.sleep(0.12)

        paste_text(str(staged_dir), select_all=True)
        time.sleep(0.42)
        send_key_with_modifiers(KEY_RETURN, 0)  # Return navigates into staged_dir

        nav_done = poll_until(
            lambda: True
            if _find_ax_by_identifier(open_panel, "GoToWindow") is None
            else None,
            timeout=2.2,
            interval=0.12,
        )
        if not nav_done:
            raise RuntimeError(
                f"NSOpenPanel Go to Folder sheet did not navigate to {staged_dir}"
            )
        time.sleep(0.25)

        list_view = _find_ax_by_identifier(open_panel, "ListView")
        if list_view is None:
            send_key_with_modifiers(KEY_2, Quartz.kCGEventFlagMaskCommand)
            time.sleep(0.25)
            list_view = _find_ax_by_identifier(open_panel, "ListView")

        media_rows: list[tuple[Any, int]] = []
        if list_view is not None:
            lv = list_view

            def _probe_rows() -> list[tuple[Any, int]] | None:
                nonlocal media_rows
                media_rows = _list_view_media_rows(lv)
                return media_rows if len(media_rows) >= expected_count else None

            poll_until(_probe_rows, timeout=1.8, interval=0.12)

        if expected_count > 1 and list_view is not None:
            expected_indices = list(range(1, expected_count + 1))
            hdr = ax_get(list_view, kAXHeaderAttribute)
            name_btn = _find_ax_by_identifier(hdr, "name")
            if name_btn is None:
                hdr_children = ax_get(hdr, kAXChildrenAttribute) or []
                name_btn = hdr_children[0] if hdr_children else None
            for attempt in range(3):
                media_rows = _list_view_media_rows(list_view)
                if [idx for _, idx in media_rows] == expected_indices:
                    break
                if attempt < 2 and name_btn is not None:
                    AXUIElementPerformAction(name_btn, kAXPressAction)
                    time.sleep(0.22)
            else:
                raise RuntimeError(
                    f"Could not sort staged media files into exact order 1..{expected_count} "
                    f"(observed {[idx for _, idx in media_rows]})"
                )

        first_row_clicked = False
        if media_rows:
            target_row = media_rows[0][0]
            r_pos = axvalue_to_point(ax_get(target_row, kAXPositionAttribute))
            r_sz = axvalue_to_size(ax_get(target_row, kAXSizeAttribute))
            if r_pos is not None and r_sz is not None:
                click_screen_point(
                    r_pos[0] + min(80.0, r_sz[0] * 0.25),
                    r_pos[1] + r_sz[1] * 0.5,
                )
                first_row_clicked = True

        if not first_row_clicked:
            p_pos = axvalue_to_point(ax_get(open_panel, kAXPositionAttribute))
            p_sz = axvalue_to_size(ax_get(open_panel, kAXSizeAttribute))
            if p_pos is None or p_sz is None:
                raise RuntimeError("Could not determine Select File panel screen bounds")
            click_screen_point(p_pos[0] + p_sz[0] * 0.42, p_pos[1] + 108.0)

        time.sleep(0.16)
        if expected_count > 1:
            send_key_with_modifiers(KEY_A, Quartz.kCGEventFlagMaskCommand)  # Cmd+A
            time.sleep(0.24)
            if list_view is not None:
                selected_rows = ax_get(list_view, kAXSelectedRowsAttribute)
                if isinstance(selected_rows, (list, tuple)) and len(selected_rows) not in (
                    0,
                    expected_count,
                ):
                    raise RuntimeError(
                        f"Expected {expected_count} selected media files in Select File panel, "
                        f"got {len(selected_rows)}"
                    )

        ok_btn = _find_ax_by_identifier(open_panel, "OKButton")
        if ok_btn is None:
            raise RuntimeError("Could not locate Open (OKButton) in Select File panel")
        if ax_get(ok_btn, kAXEnabledAttribute) is False:
            raise RuntimeError(
                "Select File panel 'Open' button is disabled (file unsupported by WeChat Moments or unselected)"
            )
        err = AXUIElementPerformAction(ok_btn, kAXPressAction)
        if err != 0:
            send_key_with_modifiers(KEY_RETURN, 0)

        ax_app = get_wechat_ax_app()
        panel_closed = poll_until(
            lambda: True
            if _find_ax_by_identifier(ax_app, "open-panel") is None
            else None,
            timeout=2.2,
            interval=0.12,
        )
        if not panel_closed:
            raise RuntimeError("Select File panel remained open after confirming OKButton")

        completed = True
    finally:
        if not completed:
            _close_open_panel_if_present()


def _raise_wechat_window(pid: int, win_info: dict[str, Any]) -> bool:
    """
    Raise a specific top-level WeChat window above other WeChat windows via AXWindow
    matching on title/bounds so clicks and pastes never hit an occluding main window.
    """
    if (
        is_routed_backend_available()
        and not is_in_foreground_lease()
        and is_live_wechat_pid(pid)
    ):
        return True
    try:
        ax_app = AXUIElementCreateApplication(pid)
        ax_windows = ax_get(ax_app, kAXWindowsAttribute) or []
        target_bounds: Rect = win_info["bounds"]
        target_title = str(win_info.get("title", "") or "")

        best_ax_win = None
        best_dist = 1e9
        for ax_win in ax_windows:
            pos = axvalue_to_point(ax_get(ax_win, kAXPositionAttribute))
            size = axvalue_to_size(ax_get(ax_win, kAXSizeAttribute))
            if pos is not None and size is not None:
                dist = (
                    abs(pos[0] - target_bounds.x)
                    + abs(pos[1] - target_bounds.y)
                    + abs(size[0] - target_bounds.width)
                    + abs(size[1] - target_bounds.height)
                )
                if dist < best_dist and dist <= 40.0:
                    best_dist = dist
                    best_ax_win = ax_win
            elif target_title and ax_get(ax_win, kAXTitleAttribute) == target_title:
                if best_ax_win is None:
                    best_ax_win = ax_win

        if best_ax_win is not None:
            raise_err = AXUIElementPerformAction(best_ax_win, kAXRaiseAction)
            main_err = AXUIElementSetAttributeValue(
                best_ax_win, kAXMainAttribute, True
            )
            if raise_err == 0 or main_err == 0:
                time.sleep(0.12)
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def is_moments_composer_boxes(bounds: Rect, boxes: list[OCRTextBox]) -> bool:
    """
    Identify the Moments composer dialog (~360x400..720, titled 'Moments' / '朋友圈')
    by its dimensions and bottom 'Cancel'/'取消' + 'Post'/'发表' action row, distinguishing
    it from a full standalone Moments timeline window.
    """
    if not (240.0 <= bounds.width <= 560.0 and 240.0 <= bounds.height <= 820.0):
        return False
    bottom_cutoff = bounds.height * 0.62
    bottom_labels = {
        b.text.strip().lower() for b in boxes if b.rect.y >= bottom_cutoff
    }
    return bool(bottom_labels & _CANCEL_LABELS) and bool(bottom_labels & _POST_LABELS)


def _has_say_something_placeholder(boxes: list[OCRTextBox]) -> bool:
    return any(
        b.rect.y <= 120.0
        and b.text.strip().lower().startswith(_PLACEHOLDER_PREFIXES)
        for b in boxes
    )


def _is_post_button_enabled(
    image_1x: Image.Image, boxes: list[OCRTextBox], bounds: Rect
) -> bool:
    """
    Check whether the bottom 'Post' / '发表' button has turned active WeChat green
    (indicating non-empty text or attached media is present in the composer).
    """
    post_box = find_bottom_action_box(boxes, _POST_LABELS, bounds.height * 0.62)
    if post_box is None:
        return not _has_say_something_placeholder(boxes)

    post_rect = post_box.rect
    w, h = image_1x.size
    x0 = max(0, int(post_rect.x) - 18)
    x1 = min(w, int(post_rect.right) + 18)
    y0 = max(0, int(post_rect.y) - 8)
    y1 = min(h, int(post_rect.bottom) + 8)
    green_hits, _ = count_wechat_green_in_rect(
        image_1x,
        Rect(float(x0), float(y0), float(x1 - x0), float(y1 - y0)),
        step_x=2,
        step_y=2,
    )
    return green_hits >= 8


def compute_moments_text_input_point(
    bounds: Rect, boxes: list[OCRTextBox]
) -> tuple[float, float]:
    """
    Compute a safe window-local click point inside the Moments composer text area,
    staying above the emoji button (~y=108), media grid, and metadata rows.
    """
    for box in boxes:
        if box.rect.y <= 110.0 and box.text.strip().lower().startswith(
            _PLACEHOLDER_PREFIXES
        ):
            return (
                max(bounds.width * 0.35, min(bounds.width * 0.75, box.rect.center[0])),
                min(90.0, box.rect.center[1] + 6.0),
            )

    meta_ys: list[float] = []
    for b in boxes:
        if b.rect.y < 120.0:
            continue
        low = b.text.strip().lower()
        if (
            low in _CANCEL_LABELS
            or low in _POST_LABELS
            or any(kw in low for kw in _COMPOSER_META_KEYWORDS)
        ):
            meta_ys.append(b.rect.y)
    upper_limit = min(meta_ys) if meta_ys else bounds.height * 0.50
    return (bounds.width * 0.42, max(36.0, min(68.0, upper_limit * 0.28)))


def locate_moments_camera_button(
    image_1x: Image.Image, is_standalone: bool = False, min_x: int = 0
) -> tuple[float, float]:
    """
    Locate the Moments 'Post' (camera) icon in the top-right toolbar of either:
    - Embedded Moments view inside the main 'Weixin' window (4 right-aligned icons:
      Refresh ~W-168, Bell ~W-124, Camera ~W-80, Pop-out ~W-31), or
    - Standalone 'Moments' timeline window (Camera ~W-32 when 3 icons, or ~W-80 when 4).
    """
    w, h = image_1x.size
    x_start = max(0 if is_standalone else max(0, min_x), w - 230)
    x_end = max(x_start, w - 8)
    y_start = 16
    y_end = min(40, h)
    if y_end <= y_start or x_end <= x_start:
        return (float(w) - (32.0 if is_standalone else 80.0), 28.0)

    toolbar_crop = image_1x.crop((x_start, y_start, w, y_end))
    if toolbar_crop.mode != "RGB":
        toolbar_crop = toolbar_crop.convert("RGB")
    raw = toolbar_crop.tobytes()
    stride = toolbar_crop.width * 3

    def _extract_clusters(dark_icons: bool) -> list[tuple[int, int, float, float]]:
        def _is_icon_px(r: int, g: int, b: int) -> bool:
            if max(r, g, b) - min(r, g, b) > 32:
                return False
            if dark_icons:
                return r <= 95 and g <= 95 and b <= 95
            return r >= 185 and g >= 185 and b >= 185

        active_cols: list[int] = []
        for x in range(x_start, x_end):
            lx = x - x_start
            hits = 0
            for y in range(y_start, y_end):
                off = (y - y_start) * stride + lx * 3
                if _is_icon_px(raw[off], raw[off + 1], raw[off + 2]):
                    hits += 1
            if hits >= 2:
                active_cols.append(x)

        grouped: list[list[int]] = []
        for x in active_cols:
            if not grouped or x - grouped[-1][1] > 6:
                grouped.append([x, x])
            else:
                grouped[-1][1] = x

        found_clusters: list[tuple[int, int, float, float]] = []
        for x0, x1 in grouped:
            span = x1 - x0 + 1
            if not (7 <= span <= 28):
                continue
            ys: list[int] = []
            for y in range(y_start, y_end):
                roff = (y - y_start) * stride
                for x in range(x0, x1 + 1):
                    off = roff + (x - x_start) * 3
                    if _is_icon_px(raw[off], raw[off + 1], raw[off + 2]):
                        ys.append(y)
            cy = (sum(ys) / len(ys)) if ys else 28.0
            found_clusters.append((x0, x1, (x0 + x1) / 2.0, cy))
        return found_clusters

    neutral_bright_bg = 0
    bg_samples = 0
    lum_samples: list[int] = []
    if 28 < y_end:
        roff_28 = (28 - y_start) * stride
        for x in range(x_start, max(x_start + 1, w - 8), 6):
            lx = x - x_start
            r = raw[roff_28 + lx * 3]
            g = raw[roff_28 + lx * 3 + 1]
            b = raw[roff_28 + lx * 3 + 2]
            bg_samples += 1
            lum_samples.append((r + g + b) // 3)
            if r >= 185 and g >= 185 and b >= 185 and max(r, g, b) - min(r, g, b) <= 32:
                neutral_bright_bg += 1

    if bg_samples > 0 and neutral_bright_bg * 2 >= bg_samples:
        clusters = _extract_clusters(dark_icons=True)
    else:
        clusters = _extract_clusters(dark_icons=False)
        if not clusters and lum_samples:
            lum_samples.sort()
            if lum_samples[len(lum_samples) // 2] >= 185:
                clusters = _extract_clusters(dark_icons=True)

    if not is_standalone:
        in_camera_slot = [
            (cx, cy)
            for _, _, cx, cy in clusters
            if 58.0 <= (w - cx) <= 102.0
        ]
        if in_camera_slot:
            return min(
                in_camera_slot,
                key=lambda pt: abs((w - pt[0]) - 80.0) + abs(pt[1] - 28.0),
            )
        return (float(w) - 80.0, 28.0)

    if len(clusters) >= 4:
        c4, c3, c2, c1 = clusters[-4], clusters[-3], clusters[-2], clusters[-1]
        d1, d2, d3, d4 = w - c1[2], w - c2[2], w - c3[2], w - c4[2]
        cys = (c1[3], c2[3], c3[3], c4[3])
        if (
            20.0 <= d1 <= 44.0
            and 66.0 <= d2 <= 94.0
            and 110.0 <= d3 <= 138.0
            and 152.0 <= d4 <= 182.0
            and (max(cys) - min(cys)) <= 4.5
        ):
            return (c2[2], c2[3])
    if clusters and (w - clusters[-1][2]) <= 55.0:
        return (clusters[-1][2], clusters[-1][3])
    return (float(w) - 32.0, 28.0)


def _trigger_window_moments_menu() -> bool:
    """Invoke macOS native Menu Bar 'Window -> Moments' / '窗口 -> 朋友圈' if present."""
    with require_foreground_session(
        _get_running_wechat_pid(required=False),
        reason="moments_menu_bar",
    ):
        try:
            ax_app = get_wechat_ax_app()
            menubar = ax_get(ax_app, kAXMenuBarAttribute)
            if menubar is None:
                return False
            for menu_bar_item in ax_get(menubar, kAXChildrenAttribute) or []:
                if ax_get(menu_bar_item, kAXTitleAttribute) not in _WINDOW_MENU_TITLES:
                    continue
                for submenu in ax_get(menu_bar_item, kAXChildrenAttribute) or []:
                    for item in ax_get(submenu, kAXChildrenAttribute) or []:
                        if ax_get(item, kAXTitleAttribute) in MOMENTS_WINDOW_TITLES:
                            err = AXUIElementPerformAction(item, kAXPressAction)
                            return err == 0
        except Exception:  # noqa: BLE001
            return False
    return False


_MOMENTS_NAV_STATE = threading.local()


def _try_capture_window(win: dict[str, Any]) -> WindowSnapshot | None:
    """Capture `win`, returning `None` on transient unbacked `CGWindow`s while preserving `WeChatOperationError`."""
    try:
        return capture_window(win)
    except RuntimeError as exc:
        if find_wechat_operation_error(exc) is not None:
            raise
        return None


def _find_open_composer_and_timeline(
    pid: int,
) -> tuple[tuple[WindowSnapshot, list[OCRTextBox]] | None, dict[str, Any] | None]:
    """
    Inspect visible 'Moments' / '朋友圈' windows and classify them into an active
    composer dialog (if any) and/or a standalone Moments timeline window (if any).
    """
    composer: tuple[WindowSnapshot, list[OCRTextBox]] | None = None
    standalone_timeline: dict[str, Any] | None = None

    for win in list_wechat_windows(pid):
        if win["title"] not in MOMENTS_WINDOW_TITLES:
            continue
        b: Rect = win["bounds"]
        if 240.0 <= b.width <= 560.0 and 240.0 <= b.height <= 820.0:
            snap = _try_capture_window(win)
            if snap is None:
                continue
            boxes = ocr_region(snap)
            if is_moments_composer_boxes(b, boxes):
                composer = (snap, boxes)
                continue
        if b.width >= 360.0 and b.height >= 420.0:
            if _try_capture_window(win) is None:
                continue
            standalone_timeline = win

    return composer, standalone_timeline


def _dismiss_save_draft_dialog_if_present(pid: int) -> bool:
    """If WeChat's 'Save this draft?' modal is open, click 'Discard' and return True."""
    for win in list_wechat_windows(pid):
        if win["title"] != "":
            continue
        b: Rect = win["bounds"]
        if not (180.0 <= b.width <= 380.0 and 100.0 <= b.height <= 240.0):
            continue
        snap = _try_capture_window(win)
        if snap is None:
            continue
        for box in ocr_region(snap):
            if box.text.strip().lower() in ("discard", "don't save", "不保留"):
                with target_window_context(pid, int(win["window_id"])):
                    click_screen_point(*snap.rect_to_screen_center(box.rect))
                time.sleep(0.35)
                return True
    return False


def _discard_existing_composer(
    pid: int, composer: tuple[WindowSnapshot, list[OCRTextBox]]
) -> None:
    """Close an already-open Moments composer without saving a stale draft, verifying closure."""
    snap, boxes = composer
    wid = snap.window_id

    for attempt in range(2):
        comp_win = _find_window_by_id(pid, wid)
        if comp_win is None:
            _dismiss_save_draft_dialog_if_present(pid)
            return

        _raise_wechat_window(pid, comp_win)
        if attempt > 0:
            snap = capture_window(comp_win)
            boxes = ocr_region(snap)

        cancel_box = find_bottom_action_box(
            boxes, _CANCEL_LABELS, snap.bounds.height * 0.62
        )
        with target_window_context(pid, wid):
            if cancel_box is not None:
                click_screen_point(*snap.rect_to_screen_center(cancel_box.rect))
            else:
                press_escape()

        def _probe_discarded() -> bool | None:
            _dismiss_save_draft_dialog_if_present(pid)
            return True if _find_window_by_id(pid, wid) is None else None

        if poll_until(_probe_discarded, timeout=1.4, interval=0.18, sleep_first=True):
            return

    raise RuntimeError(
        f"Could not close existing Moments composer draft window (wid={wid})"
    )


def _is_discover_row_selected(
    image_1x: Image.Image,
    row_rect: Rect,
    sidebar_span: tuple[float, float] | None = None,
) -> bool:
    """
    Check whether a row in WeChat 4.2's 'Discover' sidebar is already highlighted
    with WeChat's green selection background.
    """
    w, h = image_1x.size
    x0 = max(0, int(row_rect.x) - 18)
    x1 = min(w, int(row_rect.right) + 32)
    if sidebar_span is not None:
        x0 = max(x0, max(0, int(sidebar_span[0])))
        x1 = min(x1, min(w, int(sidebar_span[1])))
    y0 = max(0, int(row_rect.y) - 6)
    y1 = min(h, int(row_rect.bottom) + 6)
    if x1 <= x0 or y1 <= y0:
        return False

    green_hits, total = count_wechat_green_in_rect(
        image_1x,
        Rect(float(x0), float(y0), float(x1 - x0), float(y1 - y0)),
        step_x=3,
        step_y=2,
    )
    return total > 0 and (green_hits / total) >= 0.15


def _is_discover_header_text(text: str) -> bool:
    norm = text.strip().lower()
    return (
        norm in ("discover", "发现")
        or (norm.startswith("disc") and norm.endswith("..."))
    )


def _is_moments_row_text(text: str) -> bool:
    norm = text.strip().lower()
    if norm in ("moments", "朋友圈"):
        return True
    return len(norm) <= 12 and norm.endswith(("moments", "朋友圈"))


def _discover_sidebar_span(image_1x: Image.Image) -> tuple[float, float]:
    try:
        layout = detect_main_window_layout(image_1x)
        return layout.nav_rail.right, max(68.0, layout.sidebar_list.width)
    except Exception:  # noqa: BLE001
        return 48.0, min(280.0, max(76.0, float(image_1x.width) * 0.28))


def _find_standalone_moments_window(pid: int) -> dict[str, Any] | None:
    """
    Locate a standalone 'Moments' / '朋友圈' timeline window (>=360x420) geometrically
    once any active composer dialog has already been closed.
    """
    for win in list_wechat_windows(pid):
        if win["title"] not in MOMENTS_WINDOW_TITLES:
            continue
        b: Rect = win["bounds"]
        if b.width >= 360.0 and b.height >= 420.0:
            if _try_capture_window(win) is None:
                continue
            return win
    return None


def _detect_nav_rail_icon_slots(
    image_1x: Image.Image,
) -> list[tuple[float, float, bool]]:
    """
    Scan WeChat 4.2's left `nav_rail` below the top user avatar (`y >= 96`) to locate
    vertical navigation icon slots `(local_cx, local_cy, is_green_selected)`.

    Ignores bright red unread badge pixels (`#FA5151`) so unread badges never merge
    or shift adjacent icon centers; returns `[]` on synthetic blank test canvases.
    """
    w, h = image_1x.size
    if w < 120 or h < 220:
        return []
    try:
        nav_w = float(detect_main_window_layout(image_1x).nav_rail.width)
    except Exception:  # noqa: BLE001
        nav_w = 60.0
    nav_w = max(44.0, min(80.0, nav_w))

    x0 = max(8, int(round(nav_w * 0.22)))
    x1 = min(w, max(x0 + 6, int(round(nav_w * 0.78))))
    y_start = 96
    y_end = min(h - 64, 420)
    if y_end <= y_start or x1 <= x0:
        return []

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    if px is None:
        return []
    bg_r, bg_g, bg_b = px[min(w - 1, 6), min(h - 1, max(y_start, min(380, h - 24)))]

    active_ys: list[int] = []
    for y in range(y_start, y_end):
        row_hits = 0
        for x in range(x0, x1, 2):
            r, g, b = px[x, y]
            # Skip bright red unread badge dots so they don't bridge adjacent slots.
            if r >= 165 and (r - g) >= 50 and (r - b) >= 50:
                continue
            if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 18:
                row_hits += 1
        if row_hits >= 2:
            active_ys.append(y)

    bands: list[tuple[int, int]] = []
    for y in active_ys:
        if not bands or (y - bands[-1][1]) > 10:
            bands.append((y, y))
        else:
            bands[-1] = (bands[-1][0], y)

    cx = nav_w * 0.5
    slots: list[tuple[float, float, bool]] = []
    for y0, y1 in bands:
        band_h = y1 - y0 + 1
        if not (8 <= band_h <= 38):
            continue
        cy = (y0 + y1) * 0.5
        if slots and (cy - slots[-1][1]) < 28.0:
            continue
        green_hits, _ = count_wechat_green_in_rect(
            rgb,
            Rect(8.0, float(max(0, y0 - 2)), max(16.0, nav_w - 16.0), float(band_h + 4)),
            step_x=2,
            step_y=2,
        )
        slots.append((cx, cy, green_hits >= 3))
    return slots


def _open_moments_timeline(
    pid: int, standalone: dict[str, Any] | None = None
) -> tuple[dict[str, Any], WindowSnapshot | None, bool, bool]:
    """
    Ensure WeChat's Moments timeline is visible (either in an existing standalone
    'Moments' window or embedded in the main 'Weixin' window via background `nav_rail`
    icon click, `Cmd+4`, or `Window -> Moments`), returning
    `(window_info, cached_snapshot_or_none, is_standalone, switched_from_non_discover)`.
    """
    if standalone is None:
        standalone = _find_standalone_moments_window(pid)
    if standalone is not None:
        if not _raise_wechat_window(pid, standalone):
            _trigger_window_moments_menu()
            time.sleep(0.2)
        b: Rect = standalone["bounds"]
        with target_window_context(pid, int(standalone["window_id"])), passive_click_context():
            click_screen_point(b.center[0], b.y + 12.0)
        time.sleep(0.2)
        return standalone, None, True, False

    main_win = find_main_wechat_window(pid)
    main_snap = capture_window(main_win)
    sb_x, sb_w = _discover_sidebar_span(main_snap.image_1x)
    top_sidebar = ocr_region(main_snap, Rect(sb_x, 0.0, sb_w, 56.0))
    was_discover = any(_is_discover_header_text(b.text) for b in top_sidebar)

    nav_slots = _detect_nav_rail_icon_slots(main_snap.image_1x)
    _MOMENTS_NAV_STATE.restore_slot = next(
        ((sx, sy) for sx, sy, is_g in nav_slots if is_g),
        (nav_slots[0][0], nav_slots[0][1]) if nav_slots else None,
    )

    def _inspect_embedded_discover(
        snap: WindowSnapshot,
    ) -> tuple[float, float, bool, OCRTextBox | None]:
        cur_x, cur_w = _discover_sidebar_span(snap.image_1x)
        s_boxes = ocr_region(
            snap,
            Rect(cur_x, 0.0, cur_w, min(380.0, snap.bounds.height)),
        )
        h_disc = any(_is_discover_header_text(b.text) for b in s_boxes)
        m_row = next(
            (
                b
                for b in s_boxes
                if b.rect.y >= 42.0 and _is_moments_row_text(b.text)
            ),
            None,
        )
        return cur_x, cur_w, h_disc, m_row

    nav_opened = False
    attempted_switch = False
    has_discover = was_discover
    moments_row: OCRTextBox | None = None
    try:
        if not was_discover and len(nav_slots) >= 3:
            # Standard WeChat 4.2 left rail slots below avatar: [Chats(0), Contacts(1), Favorites(2), Moments(3), ...]
            candidate_indices = [
                idx
                for idx in (3, 2, 4)
                if idx < len(nav_slots) and not nav_slots[idx][2]
            ]
            for idx in candidate_indices:
                slot_x, slot_y, _ = nav_slots[idx]
                attempted_switch = True
                with target_window_context(pid, int(main_win["window_id"])), passive_click_context():
                    click_screen_point(*main_snap.to_screen_point(slot_x, slot_y))
                time.sleep(0.45)

                standalone = _find_standalone_moments_window(pid)
                if standalone is not None:
                    return standalone, None, True, True

                main_win = find_main_wechat_window(pid)
                main_snap = capture_window(main_win)
                sb_x, sb_w, has_discover, moments_row = _inspect_embedded_discover(
                    main_snap
                )
                if has_discover or moments_row is not None:
                    nav_opened = True
                    break
                if sb_w < 110.0:
                    new_slots = _detect_nav_rail_icon_slots(main_snap.image_1x)
                    if idx < len(new_slots) and new_slots[idx][2]:
                        nav_opened = True
                        break

        if not nav_opened:
            attempted_switch = True
            with target_window_context(pid, int(main_win["window_id"])):
                send_key_with_modifiers(KEY_4, Quartz.kCGEventFlagMaskCommand)
            time.sleep(0.45)

            standalone = _find_standalone_moments_window(pid)
            if standalone is not None:
                return standalone, None, True, not was_discover

            main_win = find_main_wechat_window(pid)
            main_snap = capture_window(main_win)
            sb_x, sb_w, has_discover, moments_row = _inspect_embedded_discover(main_snap)

        if not has_discover and moments_row is None and sb_w >= 110.0:
            if _trigger_window_moments_menu():
                attempted_switch = True
                time.sleep(0.45)
                standalone = _find_standalone_moments_window(pid)
                if standalone is not None:
                    return standalone, None, True, not was_discover
                main_win = find_main_wechat_window(pid)
                main_snap = capture_window(main_win)
                sb_x, sb_w, has_discover, moments_row = _inspect_embedded_discover(
                    main_snap
                )

        if moments_row is None and not has_discover and sb_w >= 110.0:
            raise RuntimeError(
                "Could not open WeChat Moments view (neither standalone window nor Discover sidebar appeared)"
            )
    except BaseException:
        if not was_discover and attempted_switch:
            _restore_chats_tab_if_switched(True, pid=pid)
        else:
            _MOMENTS_NAV_STATE.restore_slot = None
        raise

    target_row_rect = (
        moments_row.rect
        if moments_row is not None
        else Rect(sb_x + 4.0, 56.0, max(20.0, sb_w - 8.0), 36.0)
    )
    if not _is_discover_row_selected(
        main_snap.image_1x, target_row_rect, sidebar_span=(sb_x, sb_x + sb_w)
    ):
        with target_window_context(pid, int(main_win["window_id"])), passive_click_context():
            click_screen_point(*main_snap.rect_to_screen_center(target_row_rect))
        time.sleep(0.4)
        standalone = _find_standalone_moments_window(pid)
        if standalone is not None:
            return standalone, None, True, not was_discover
        return find_main_wechat_window(pid), None, False, not was_discover

    return main_win, main_snap, False, not was_discover


def _restore_chats_tab_if_switched(
    switched_tab: bool, pid: int | None = None
) -> None:
    restore_slot: tuple[float, float] | None = getattr(
        _MOMENTS_NAV_STATE, "restore_slot", None
    )
    _MOMENTS_NAV_STATE.restore_slot = None
    if not switched_tab:
        return
    try:
        main_win: dict[str, Any] | None = None
        main_wid = 0
        if pid is not None:
            try:
                main_win = find_main_wechat_window(pid)
                main_wid = int(main_win.get("window_id", 0))
            except Exception:  # noqa: BLE001
                main_win = None
                main_wid = 0
        if restore_slot is None and main_win is not None:
            try:
                snap = capture_window(main_win)
            except Exception:  # noqa: BLE001
                snap = None
            if snap is not None:
                slots = _detect_nav_rail_icon_slots(snap.image_1x)
                if slots:
                    restore_slot = (slots[0][0], slots[0][1])

        if pid is not None and main_wid > 0:
            with target_window_context(pid, main_wid):
                if restore_slot is not None and main_win is not None:
                    b: Rect = main_win["bounds"]
                    with passive_click_context():
                        click_screen_point(b.x + restore_slot[0], b.y + restore_slot[1])
                else:
                    send_key_with_modifiers(KEY_1, Quartz.kCGEventFlagMaskCommand)
        elif pid is None:
            send_key_with_modifiers(KEY_1, Quartz.kCGEventFlagMaskCommand)
        else:
            return
        time.sleep(0.2)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Best-effort Chats tab restore failed: %s", exc)


def _capture_composer_ready_state(
    win: dict[str, Any], expects_placeholder_gone: bool
) -> tuple[WindowSnapshot, list[OCRTextBox], bool]:
    snap = capture_window(win)
    boxes = ocr_region(snap)
    ready = _is_post_button_enabled(snap.image_1x, boxes, snap.bounds) and (
        not expects_placeholder_gone or not _has_say_something_placeholder(boxes)
    )
    return snap, boxes, ready


def _wait_for_composer_window(
    pid: int, before_wids: set[int], timeout: float = 4.5
) -> tuple[WindowSnapshot, list[OCRTextBox]] | None:
    def _probe() -> tuple[WindowSnapshot, list[OCRTextBox]] | None:
        for win in list_wechat_windows(pid):
            if win["window_id"] not in before_wids:
                b: Rect = win["bounds"]
                if not (240.0 <= b.width <= 560.0 and 240.0 <= b.height <= 820.0):
                    continue
                snap = _try_capture_window(win)
                if snap is None:
                    continue
                boxes = ocr_region(snap)
                if is_moments_composer_boxes(b, boxes):
                    return snap, boxes
        return None

    return poll_until(_probe, timeout=timeout, interval=0.2)


def _fallback_camera_local_x(
    pid: int,
    timeline_win: dict[str, Any],
    tl_snap: WindowSnapshot,
    cam_x: float,
    is_standalone: bool,
) -> tuple[WindowSnapshot, float]:
    retry_snap = tl_snap
    if is_standalone:
        still_standalone = _find_window_by_id(pid, timeline_win["window_id"])
        if still_standalone is None:
            retry_snap = capture_window(find_main_wechat_window(pid))
            return retry_snap, retry_snap.bounds.width - 80.0
        tried_rightmost = abs((tl_snap.bounds.width - cam_x) - 32.0) <= 18.0
        return retry_snap, tl_snap.bounds.width - (80.0 if tried_rightmost else 32.0)
    return retry_snap, tl_snap.bounds.width - 80.0


def _open_or_reuse_text_composer(
    pid: int, timeout: float = 4.5
) -> tuple[WindowSnapshot, list[OCRTextBox], bool]:
    _close_open_panel_if_present()
    _dismiss_save_draft_dialog_if_present(pid)

    existing, standalone = _find_open_composer_and_timeline(pid)
    if existing is not None:
        # Only reuse an existing composer when it is a compact text-only composer (<=430pt tall);
        # discard any media composer so stale photos/videos never leak into a text-only post.
        if existing[0].bounds.height <= 430.0:
            comp_win = _find_window_by_id(pid, existing[0].window_id)
            if comp_win is not None:
                _raise_wechat_window(pid, comp_win)
            logger.info(
                "Reusing already-open Moments composer window (wid=%d)",
                existing[0].window_id,
            )
            return existing[0], existing[1], False
        _discard_existing_composer(pid, existing)
        standalone = None

    timeline_win, tl_snap_opt, is_standalone, switched_tab = _open_moments_timeline(
        pid, standalone=standalone
    )
    try:
        before_wids = {w["window_id"] for w in list_wechat_windows(pid)}

        tl_snap = tl_snap_opt if tl_snap_opt is not None else capture_window(timeline_win)
        min_cam_x = (
            0
            if is_standalone
            else int(sum(_discover_sidebar_span(tl_snap.image_1x))) + 4
        )
        cam_x, cam_y = locate_moments_camera_button(
            tl_snap.image_1x, is_standalone=is_standalone, min_x=min_cam_x
        )
        sx, sy = tl_snap.to_screen_point(cam_x, cam_y)
        logger.info(
            "Long-pressing Moments camera button at local=(%.1f, %.1f) screen=(%.1f, %.1f)",
            cam_x,
            cam_y,
            sx,
            sy,
        )
        with target_window_context(pid, tl_snap.window_id), passive_click_context():
            long_press_screen_point(sx, sy, hold_seconds=1.4)
        time.sleep(0.35)

        found = _wait_for_composer_window(pid, before_wids, timeout=timeout)
        if found is not None:
            return found[0], found[1], switched_tab

        retry_snap, fallback_x = _fallback_camera_local_x(
            pid, timeline_win, tl_snap, cam_x, is_standalone
        )
        if (
            retry_snap.window_id != tl_snap.window_id
            or abs(fallback_x - cam_x) > 6.0
            or abs(28.0 - cam_y) > 5.0
        ):
            fsx, fsy = retry_snap.to_screen_point(fallback_x, 28.0)
            logger.info(
                "Retrying Moments camera long-press at fallback local=(%.1f, 28.0)",
                fallback_x,
            )
            with target_window_context(pid, retry_snap.window_id), passive_click_context():
                long_press_screen_point(fsx, fsy, hold_seconds=1.4)
            time.sleep(0.35)
            found = _wait_for_composer_window(pid, before_wids, timeout=2.5)
            if found is not None:
                return found[0], found[1], switched_tab

        raise RuntimeError(
            "Timed out waiting for Moments text composer dialog after long-pressing camera button"
        )
    except BaseException:
        _restore_chats_tab_if_switched(switched_tab, pid=pid)
        raise


def _open_media_composer(
    pid: int, media_files: list[Path], timeout: float = 6.0
) -> tuple[WindowSnapshot, list[OCRTextBox], bool]:
    """
    Open a fresh Moments media composer by short-clicking the Moments camera button
    and selecting all staged `media_files` in exact list order via native NSOpenPanel.
    """
    _close_open_panel_if_present()
    _dismiss_save_draft_dialog_if_present(pid)

    existing, standalone = _find_open_composer_and_timeline(pid)
    if existing is not None:
        _discard_existing_composer(pid, existing)
        standalone = None

    staged_dir = _stage_media_files(media_files)
    timeline_win, tl_snap_opt, is_standalone, switched_tab = _open_moments_timeline(
        pid, standalone=standalone
    )
    try:
        before_wids = {w["window_id"] for w in list_wechat_windows(pid)}

        tl_snap = tl_snap_opt if tl_snap_opt is not None else capture_window(timeline_win)
        min_cam_x = (
            0
            if is_standalone
            else int(sum(_discover_sidebar_span(tl_snap.image_1x))) + 4
        )
        cam_x, cam_y = locate_moments_camera_button(
            tl_snap.image_1x, is_standalone=is_standalone, min_x=min_cam_x
        )
        sx, sy = tl_snap.to_screen_point(cam_x, cam_y)
        logger.info(
            "Clicking Moments camera button for %d media file(s) at local=(%.1f, %.1f)",
            len(media_files),
            cam_x,
            cam_y,
        )
        with require_foreground_session(
            pid,
            reason="macos_open_panel",
            allow_hid_input=False,
        ):
            if is_standalone:
                _raise_wechat_window(pid, timeline_win)
            with target_window_context(pid, tl_snap.window_id):
                click_screen_point(sx, sy)
            open_panel = _wait_for_open_panel(timeout=3.0)

            if open_panel is None:
                # If WeChat had a previously saved media draft, short-clicking the camera button
                # restores that saved draft composer instead of opening Select File; discard it and re-click.
                restored_draft, _ = _find_open_composer_and_timeline(pid)
                if restored_draft is not None:
                    logger.info(
                        "Discarding previously saved Moments draft (wid=%d) before opening Select File",
                        restored_draft[0].window_id,
                    )
                    _discard_existing_composer(pid, restored_draft)
                    before_wids = {w["window_id"] for w in list_wechat_windows(pid)}
                    with target_window_context(pid, tl_snap.window_id):
                        click_screen_point(sx, sy)
                    open_panel = _wait_for_open_panel(timeout=3.0)

            if open_panel is None:
                retry_snap, fallback_x = _fallback_camera_local_x(
                    pid, timeline_win, tl_snap, cam_x, is_standalone
                )
                if (
                    retry_snap.window_id != tl_snap.window_id
                    or abs(fallback_x - cam_x) > 6.0
                    or abs(28.0 - cam_y) > 5.0
                ):
                    fsx, fsy = retry_snap.to_screen_point(fallback_x, 28.0)
                    with target_window_context(pid, retry_snap.window_id):
                        click_screen_point(fsx, fsy)
                    open_panel = _wait_for_open_panel(timeout=2.5)

            if open_panel is None:
                _close_open_panel_if_present()
                raise RuntimeError(
                    "Timed out waiting for macOS Select File panel after clicking Moments camera button"
                )

            with require_foreground_session(
                pid,
                reason="macos_open_panel",
                allow_hid_input=True,
            ):
                try:
                    _select_staged_files_in_open_panel(
                        open_panel=open_panel,
                        staged_dir=staged_dir,
                        expected_count=len(media_files),
                    )
                except BaseException:
                    _close_open_panel_if_present()
                    raise

        time.sleep(0.15)
        found = _wait_for_composer_window(pid, before_wids, timeout=timeout)
        if found is not None:
            return found[0], found[1], switched_tab

        _close_open_panel_if_present()
        raise RuntimeError(
            "Timed out waiting for Moments composer dialog after confirming media files"
        )
    except BaseException:
        _restore_chats_tab_if_switched(switched_tab, pid=pid)
        raise


def _find_window_by_id(pid: int, window_id: int) -> dict[str, Any] | None:
    for win in list_wechat_windows(pid):
        if win["window_id"] == window_id:
            return win
    return None


def publish_moment(
    content: str = "",
    media_paths: list[str] | str | None = None,
    publish: bool = True,
) -> dict[str, Any]:
    """
    Publish (or stage as draft when `publish=False`) a WeChat Moments post with
    text only, media only (1..9 images or 1 video), or both text and media.
    """
    clean_content, resolved_media, validation_error = validate_moment_inputs(
        content=content, media_paths=media_paths
    )
    if validation_error is not None:
        return validation_error

    has_media = bool(resolved_media)
    has_text = bool(clean_content.strip())
    media_str_list = [str(p) for p in resolved_media]

    logger.info(
        "Starting publish_moment (content_length=%d, media_count=%d, publish=%s)",
        len(clean_content),
        len(resolved_media),
        publish,
    )

    pid: int | None = None
    should_restore_tab = False
    try:
        pid = activate_wechat()
        if has_media:
            composer_snap, composer_boxes, switched_tab = _open_media_composer(
                pid, resolved_media
            )
        else:
            composer_snap, composer_boxes, switched_tab = _open_or_reuse_text_composer(
                pid
            )
        should_restore_tab = switched_tab
        composer_wid = composer_snap.window_id
        with target_window_context(pid, composer_wid):
            if has_text:
                had_existing_draft = (not has_media) and _is_post_button_enabled(
                    composer_snap.image_1x, composer_boxes, composer_snap.bounds
                )
                text_pt = compute_moments_text_input_point(
                    composer_snap.bounds, composer_boxes
                )
                click_screen_point(*composer_snap.to_screen_point(*text_pt))
                time.sleep(0.15)

                if had_existing_draft:
                    for _ in range(2):
                        send_key_with_modifiers(KEY_A, Quartz.kCGEventFlagMaskCommand)
                        time.sleep(0.06)
                        send_key_with_modifiers(KEY_DELETE, 0)
                        time.sleep(0.16)
                        chk_win = _find_window_by_id(pid, composer_wid)
                        if chk_win is None:
                            return {
                                "ok": False,
                                "error_code": "ui_step_failed",
                                "error": "Moments composer window closed unexpectedly while clearing existing draft",
                                "content": clean_content,
                                "media_paths": media_str_list,
                                "stage": "set_text",
                            }
                        chk_snap = capture_window(chk_win)
                        chk_boxes = ocr_region(chk_snap)
                        if not _is_post_button_enabled(
                            chk_snap.image_1x, chk_boxes, chk_snap.bounds
                        ):
                            break
                        retry_clear_pt = compute_moments_text_input_point(
                            chk_snap.bounds, chk_boxes
                        )
                        click_screen_point(*chk_snap.to_screen_point(*retry_clear_pt))
                        time.sleep(0.15)
                    else:
                        return {
                            "ok": False,
                            "error_code": "ui_step_failed",
                            "error": "Could not clear existing draft in Moments composer before updating text",
                            "content": clean_content,
                            "media_paths": media_str_list,
                            "stage": "set_text",
                        }

                paste_text(clean_content, select_all=not had_existing_draft)
                time.sleep(0.25)

            refreshed_win = _find_window_by_id(pid, composer_wid)
            if refreshed_win is None:
                return {
                    "ok": False,
                    "error_code": "ui_step_failed",
                    "error": "Moments composer window closed unexpectedly before finalizing post",
                    "content": clean_content,
                    "media_paths": media_str_list,
                    "stage": "set_text",
                }

            expects_placeholder_gone = (
                has_text
                and not clean_content.strip().lower().startswith(_PLACEHOLDER_PREFIXES)
            )
            if not has_text and _is_post_button_enabled(
                composer_snap.image_1x, composer_boxes, composer_snap.bounds
            ):
                refreshed_snap = composer_snap
                refreshed_boxes = composer_boxes
                post_ready = True
            else:
                refreshed_snap, refreshed_boxes, post_ready = (
                    _capture_composer_ready_state(
                        refreshed_win, expects_placeholder_gone
                    )
                )

            if has_text and not post_ready:
                retry_pt = compute_moments_text_input_point(
                    refreshed_snap.bounds, refreshed_boxes
                )
                click_screen_point(*refreshed_snap.to_screen_point(*retry_pt))
                time.sleep(0.15)
                paste_text(clean_content, select_all=True)
                time.sleep(0.25)
                refreshed_win = _find_window_by_id(pid, composer_wid) or refreshed_win
                refreshed_snap, refreshed_boxes, post_ready = (
                    _capture_composer_ready_state(
                        refreshed_win, expects_placeholder_gone
                    )
                )

            if not post_ready:
                return {
                    "ok": False,
                    "error_code": "ui_step_failed",
                    "error": "Moments composer is not ready to post (text or media failed to populate)",
                    "content": clean_content,
                    "media_paths": media_str_list,
                    "stage": "set_text",
                }

            if not publish:
                logger.info(
                    "Moments composer ready (media_count=%d); publish=False so leaving draft open",
                    len(resolved_media),
                )
                should_restore_tab = False
                return {
                    "ok": True,
                    "content": clean_content,
                    "media_paths": media_str_list,
                    "media_count": len(resolved_media),
                    "posted": False,
                }

            post_box = find_bottom_action_box(
                refreshed_boxes, _POST_LABELS, refreshed_snap.bounds.height * 0.62
            )
            if post_box is None:
                error_msg = "Could not find 'Post' button in Moments composer"
                logger.warning(error_msg)
                return {
                    "ok": False,
                    "error_code": "ui_step_failed",
                    "error": error_msg,
                    "content": clean_content,
                    "media_paths": media_str_list,
                    "stage": "post_button",
                }

            logger.info(
                "Clicking 'Post' button in Moments composer at %s", post_box.rect
            )
            with passive_click_context():
                click_screen_point(*refreshed_snap.rect_to_screen_center(post_box.rect))

            closed = poll_until(
                lambda: True
                if _find_window_by_id(pid, composer_wid) is None
                else None,
                timeout=8.0 if has_media else 3.5,
                interval=0.18,
            )
            if not closed:
                return {
                    "ok": False,
                    "error_code": "ui_step_failed",
                    "error": "Moments composer window remained open after clicking 'Post'",
                    "content": clean_content,
                    "media_paths": media_str_list,
                    "stage": "post_button",
                }

        _restore_chats_tab_if_switched(should_restore_tab, pid=pid)
        should_restore_tab = False

        logger.info("Moments post submitted successfully")
        return {
            "ok": True,
            "content": clean_content,
            "media_paths": media_str_list,
            "media_count": len(resolved_media),
            "posted": True,
        }
    except Exception as exc:  # noqa: BLE001
        op_err = find_structured_runtime_error(exc)
        if op_err is not None:
            return {
                "ok": False,
                "error_code": op_err.error_code,
                "error": op_err.message,
                "content": clean_content,
                "media_paths": media_str_list,
                **op_err.to_error_fields(),
            }
        logger.exception("Error while publishing moment: %s", exc)
        detail = str(exc).strip()
        return {
            "ok": False,
            "error_code": "unexpected_error",
            "error": detail if detail else type(exc).__name__,
            "content": clean_content,
            "media_paths": media_str_list,
            "stage": "unexpected_error",
        }
    finally:
        if should_restore_tab:
            _restore_chats_tab_if_switched(True, pid=pid)
