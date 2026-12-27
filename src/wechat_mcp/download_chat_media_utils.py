from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import errno
import io
import math
import mimetypes
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any, Callable, Literal

import AppKit
from ApplicationServices import (
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    kAXChildrenAttribute,
    kAXEnabledAttribute,
    kAXFocusedAttribute,
    kAXIdentifierAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXRoleAttribute,
    kAXSizeAttribute,
    kAXValueAttribute,
)
from PIL import Image
import Quartz

from . import wechat_accessibility as _wx_ax
from .fetch_messages_by_chat_utils import (
    DetectedBubble,
    LocatedChatMessage,
    SenderLabel,
    _avatar_slot_density,
    _compute_upward_step_px,
    _compute_upward_step_units,
    _detect_other_header_avatar,
    _is_non_nickname_canvas_label,
    _match_other_bubble_sender_name,
    _message_area_signature,
    _scroll_down_until_bottom,
    detect_message_bubbles,
    estimate_canvas_background,
    scroll_to_bottom,
    unwrap_bubble_lines,
)
from .forwarded_messages_utils import (
    detect_forwarded_card,
    has_card_footer_hairline,
    is_standalone_file_metadata_line,
    parse_wechat_file_status,
    parse_wechat_size_to_bytes,
)
from .logging_config import logger
from .operation_monitor import (
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from .wechat_input import require_foreground_session, target_window_context
from .reply_to_messages_by_chat_utils import (
    _NESTED_QUOTE_FOOTER_RE,
    compute_bubble_nudge_px,
    normalize_quote_query,
)
from .voice_transcription_utils import find_voice_related_bubble_indices
from .wechat_accessibility import (
    KEY_G,
    KEY_RETURN,
    _cluster_and_merge_lines,
    activate_wechat,
    ax_get,
    axvalue_to_point,
    axvalue_to_size,
    click_screen_point,
    compute_scroll_lines,
    get_wechat_ax_app,
    is_wechat_green_rgb,
    matches_menu_label,
    paste_text,
    poll_until,
    post_scroll,
    preserve_general_pasteboard,
    press_escape,
    right_click_screen_point,
    send_key_with_modifiers,
)
from .wechat_vision import (
    OCRTextBox,
    Rect,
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

MediaTypeFilter = Literal["any", "image", "file"]
ResolvedMediaType = Literal["image", "file"]

DEFAULT_DOWNLOAD_SUBDIR = Path("Library") / "Caches" / "wechat_mcp" / "downloads"
DEFAULT_STAGING_SUBDIR = Path("Library") / "Caches" / "wechat_mcp" / "save_staging"
MAX_FILENAME_UTF8_BYTES = 180

_VIDEO_EXCLUSIVE_LABELS = frozenset({"silent play", "mute play", "静音播放", "靜音播放"})
_VOICE_EXCLUSIVE_LABELS = frozenset(
    {
        "audio to text",
        "hide text",
        "convert to text",
        "transcribe",
        "语音转文字",
        "語音轉文字",
        "收起文字",
        "转文字",
        "转换为文字",
    }
)
_UPLOAD_IN_PROGRESS_LABELS = frozenset(
    {"pause upload", "cancel upload", "暂停上传", "取消上传", "暫停上傳"}
)
_COPY_MENU_LABELS = frozenset({"copy", "复制", "複製"})
_SAVE_AS_MENU_LABELS = frozenset({"save as", "另存为", "另存為"})
_DOWNLOAD_TRIGGER_LABELS = frozenset(
    {
        "download",
        "resume download",
        "下载",
        "下載",
        "继续下载",
        "繼續下載",
    }
)
_CONTINUE_AMBIGUOUS_LABELS = frozenset({"continue", "继续", "繼續"})
_DOWNLOAD_TO_MENU_LABELS = frozenset({"download to", "下载到", "下載到"})
_PAUSE_DOWNLOAD_LABELS = frozenset({"pause download", "暂停下载", "暫停下載"})
_ADD_STICKER_LABELS = frozenset(
    {"add sticker", "add to stickers", "添加到表情", "新增為貼圖"}
)
_EXTRACT_TEXT_LABELS = frozenset({"extract text", "提取文字"})
_FILE_OPEN_EXCLUSIVE_LABELS = frozenset({"open", "打开", "開啟"})
_FILE_OPEN_WITH_ONLY_LABELS = frozenset(
    {"open with", "0pen with", "打开方式", "開啟方式"}
)
_SHARED_SHOW_IN_FINDER_LABELS = frozenset(
    {
        'show in "finder"',
        "show in finder",
        "在「访达」中显示",
        "在访达中显示",
    }
)
_TRUE_IMAGE_EXCLUSIVE_LABELS = (
    _ADD_STICKER_LABELS
    | _EXTRACT_TEXT_LABELS
    | frozenset(
        {
            "open in new window",
            "用窗口打开",
            "用視窗開啟",
        }
    )
)
_EDIT_MENU_LABELS = frozenset({"edit", "编辑", "編輯"})
_IMAGE_EXCLUSIVE_LABELS = _TRUE_IMAGE_EXCLUSIVE_LABELS | _EDIT_MENU_LABELS

_KNOWN_MENU_LABELS = (
    _VIDEO_EXCLUSIVE_LABELS
    | _VOICE_EXCLUSIVE_LABELS
    | _UPLOAD_IN_PROGRESS_LABELS
    | _COPY_MENU_LABELS
    | _SAVE_AS_MENU_LABELS
    | _DOWNLOAD_TRIGGER_LABELS
    | _CONTINUE_AMBIGUOUS_LABELS
    | _DOWNLOAD_TO_MENU_LABELS
    | _PAUSE_DOWNLOAD_LABELS
    | _IMAGE_EXCLUSIVE_LABELS
    | _FILE_OPEN_EXCLUSIVE_LABELS
    | _FILE_OPEN_WITH_ONLY_LABELS
    | _SHARED_SHOW_IN_FINDER_LABELS
    | frozenset(
        {
            "quote",
            "forward",
            "favorites",
            "add to favorites",
            "delete",
            "multi-select",
            "select",
            "reminder",
            "translate",
            "search",
            "enlarge",
            "find in chat",
            "open with default browser",
            "open with weixin",
            "ask ai",
            "引用",
            "转发",
            "轉發",
            "收藏",
            "删除",
            "刪除",
            "多选",
            "多選",
            "提醒",
            "翻译",
            "搜一搜",
            "问一问",
            "放大",
            "放大阅读",
            "定位到聊天位置",
            "用默认浏览器打开",
        }
    )
)

_EXPIRED_MODAL_PHRASES = (
    "expired or deleted",
    "file expired",
    "file has expired",
    "file cleared",
    "image expired",
    "no longer available",
    "已过期或被清理",
    "文件已过期",
    "文件已被清理",
    "图片已过期",
    "已被清理",
)
_DOWNLOAD_FIRST_MODAL_PHRASES = (
    "download first and try again",
    "please download first",
    "请下载后再试",
    "请先下载",
)
_ALREADY_SAVED_MODAL_PHRASES = (
    "already saved this file",
    "download it again",
    "download again",
    "你已保存过该文件",
    "已保存过该文件",
    "是否再次下载",
    "再次下载",
)
_SECURITY_RISK_MODAL_PHRASES = (
    "may compromise",
    "security risk",
    "harm your computer",
    "可能存在安全风险",
    "安全风险",
)
_DOWNLOAD_FAILED_MODAL_PHRASES = (
    "unable to download",
    "download failed",
    "failed to download",
    "下载失败",
    "无法下载",
)

_MODAL_DISMISS_LABELS = frozenset({"ok", "got it", "close", "cancel", "确定", "我知道了", "好的", "关闭", "取消"})
_MODAL_CANCEL_LABELS = frozenset({"cancel", "close", "取消", "关闭"})
_MODAL_RESUME_DOWNLOAD_LABELS = frozenset(
    {
        "resume download",
        "download again",
        "download",
        "continue",
        "ok",
        "继续下载",
        "再次下载",
        "下载",
        "继续",
        "确定",
        "好",
        "好的",
    }
)
_RED_PACKET_OR_TRANSFER_RE = re.compile(
    r"(?:red\s+packet|transfer|claimed|received|微信红包|红包|微信转账|转账|已被领完|已领取|已收款)",
    re.IGNORECASE,
)

_VOICE_DURATION_RE = re.compile(
    r"^[(((·•|I1l\s]{0,6}\d{1,3}\s*[\"”'’″sS秒]{1,2}[)))·•|I1l\s]{0,6}$"
)
_VIDEO_DURATION_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
_FILE_CARD_SIZE_RE = re.compile(
    r"(?:^|[\s·•|(\[（])\d+(?:[.,]\d{1,2})?\s*(?:B|KB|MB|GB|TB)(?:$|[\s·•|)\]）])",
    re.IGNORECASE,
)
# WeChat 4.2 renders compact uppercase sizes without trailing 'B' (e.g. '2.3K', '1.5M');
# restrict to standalone metadata lines (case-sensitive uppercase unit) so conversational
# text bubbles like '10k' or '4K video' are never misclassified as file cards.
_FILE_CARD_COMPACT_SIZE_LINE_RE = re.compile(
    r"^\s*\d+(?:[.,]\d{1,2})?\s*[KMGT]"
    r"(?:$|[\s·•|/(\[（-]+(?:微信电脑版|电脑版|WeChat|Weixin"
    r"|downloaded|not\s+downloaded|downloading|paused|saved\s+as|file\s+expired|expired|file\s+cleared|cleared"
    r"|已下载|未下载|下载中|已暂停|已另存|文件已过期|已过期|文件已被清理|已被清理|已清理|电脑端已接收|手机端已接收)?\s*$)"
)
_FILE_CARD_STATUS_RE = re.compile(
    r"(?:downloaded|not\s+downloaded|downloading|paused|saved\s+as|file\s+expired|expired|file\s+cleared|cleared"
    r"|已下载|未下载|下载中|已暂停|已另存|文件已过期|已过期|文件已被清理|已被清理|已清理|电脑端已接收|手机端已接收)",
    re.IGNORECASE,
)
_EXPIRED_CARD_STATUS_RE = re.compile(
    r"(?:^(?:expired|file\s+expired|file\s+cleared|cleared|已过期|文件已过期|已被清理|文件已被清理|已清理)$"
    r"|(?:[\s·•|])(?:expired|file\s+expired|file\s+cleared|已过期|文件已过期|已被清理|已清理)$)",
    re.IGNORECASE,
)
_FILENAME_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,8}$")
_NON_FILE_CARD_FOOTER_RE = re.compile(
    r"^(?:mini\s+program|official\s+account|contact\s+card|channels|moments|location"
    r"|小程序|公众号|个人名片|名片|视频号|朋友圈|位置)$",
    re.IGNORECASE,
)
_THUMB_STEM_RE = re.compile(r"(?:_thumb|_gn_thumb|_sm_thumb)$", re.IGNORECASE)
_WECHAT_RAW_IMAGE_EXTS = frozenset({"", ".pic", ".pic_hd", ".pic_thum", ".dat"})
_VIDEO_FILE_EXTS = frozenset({".mp4", ".mov", ".m4v", ".avi", ".mkv"})
_TEMP_DOWNLOAD_EXTS = frozenset({".tmp", ".part", ".download", ".crdownload"})
_ILLEGAL_FILENAME_CHARS_RE = re.compile(r"[/\\:\x00-\x1f\x7f]+")


@dataclass
class MediaDownloadError(RuntimeError):
    """Structured error raised during chat media discovery or local extraction."""

    error_code: str
    message: str
    extra: dict[str, Any] = field(default_factory=dict)

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class MediaCandidate:
    """Visual/OCR media bubble candidate discovered inside `message_area`."""

    bubble_rect: Rect
    sender: SenderLabel
    inferred_type: ResolvedMediaType
    matched_text: str | None
    filename_hint: str | None = None
    line_boxes: tuple[OCRTextBox, ...] = ()
    sender_name: str | None = None
    is_expired_card: bool = False


@dataclass(frozen=True)
class ContextMenuVerdict:
    """Classified WeChat right-click context-menu state for a candidate bubble."""

    menu_detected: bool
    accepted: bool
    resolved_type: ResolvedMediaType | None = None
    reject_reason: str | None = None
    copy_point: tuple[float, float] | None = None
    save_as_point: tuple[float, float] | None = None
    download_to_point: tuple[float, float] | None = None
    download_point: tuple[float, float] | None = None
    pause_download_point: tuple[float, float] | None = None


@dataclass(frozen=True)
class _ExtractedRawFile:
    temp_path: Path
    source_filename: str | None
    from_raw_clipboard_bitmap: bool
    extraction_method: str


def normalize_sub_index_path(
    sub_index: int | list[int] | None,
    *,
    error_cls: type[Exception] = MediaDownloadError,
) -> list[int] | None:
    """Validate and normalize `sub_index` (`int` or `1..2`-element `list[int]`, 1-based)."""
    if sub_index is None:
        return None
    if isinstance(sub_index, int) and not isinstance(sub_index, bool):
        if sub_index < 1:
            raise error_cls(
                "invalid_argument",
                "sub_index must be a positive integer >= 1 (or a 1..2-element list of positive integers)",
            )
        return [sub_index]
    if isinstance(sub_index, list):
        if not (1 <= len(sub_index) <= 2):
            raise error_cls(
                "invalid_argument",
                "sub_index list must contain 1 or 2 positive integers (max nested forwarded depth is 2)",
            )
        normalized: list[int] = []
        for elem in sub_index:
            if not isinstance(elem, int) or isinstance(elem, bool) or elem < 1:
                raise error_cls(
                    "invalid_argument",
                    "Every element in sub_index must be a positive integer >= 1",
                )
            normalized.append(elem)
        return normalized
    raise error_cls(
        "invalid_argument",
        "sub_index must be an integer >= 1, a 1..2-element list of integers, or None",
    )


def validate_forwarded_addressing_arguments(
    *,
    forwarded_query: str | None,
    forwarded_occurrence: int | None,
    sub_index: int | list[int] | None,
    error_cls: type[Exception] = MediaDownloadError,
) -> tuple[bool, str | None, int, list[int] | None]:
    """
    Validate optional forwarded-history addressing parameters and return
    `(forwarded_mode, cleaned_forwarded_query, effective_forwarded_occurrence, sub_index_path)`.
    """
    if forwarded_query is not None and (
        not isinstance(forwarded_query, str) or not forwarded_query.strip()
    ):
        raise error_cls(
            "invalid_argument",
            "forwarded_query must be a non-empty string or None",
        )
    if forwarded_occurrence is not None and (
        not isinstance(forwarded_occurrence, int)
        or isinstance(forwarded_occurrence, bool)
        or forwarded_occurrence < 1
    ):
        raise error_cls(
            "invalid_argument",
            "forwarded_occurrence must be an integer >= 1 or None",
        )
    sub_path = normalize_sub_index_path(sub_index, error_cls=error_cls)
    fwd_mode = (
        forwarded_query is not None
        or forwarded_occurrence is not None
        or sub_path is not None
    )
    cleaned_fq = forwarded_query.strip() if isinstance(forwarded_query, str) else None
    eff_focc = int(forwarded_occurrence) if forwarded_occurrence is not None else 1
    return (fwd_mode, cleaned_fq, eff_focc, sub_path)


def check_file_card_size_limit(
    matched_text: str | None,
    filename_hint: str | None,
    max_size_mb: float,
    *,
    explicit_size: str | None = None,
    explicit_status: str | None = None,
) -> None:
    """
    Zero-click guard: raise `MediaDownloadError('file_too_large', ...)` if an
    undownloaded / downloading file card's visible size exceeds `max_size_mb`.
    """
    size_label: str | None = explicit_size
    est_bytes: int | None = None
    status_candidates: list[str] = [explicit_status] if explicit_status else []

    if size_label is not None:
        _, est_bytes = parse_wechat_size_to_bytes(size_label)

    if matched_text:
        lines = [ln.strip() for ln in matched_text.splitlines() if ln.strip()]
        norm_hint = (filename_hint or "").strip().casefold()
        for idx_l, ln in enumerate(lines):
            if len(lines) >= 2 and (
                idx_l == 0 or (norm_hint and ln.casefold() == norm_hint)
            ):
                continue
            if not is_standalone_file_metadata_line(ln):
                continue
            sz_l, sz_b = parse_wechat_size_to_bytes(ln)
            st_l = parse_wechat_file_status(ln, has_size=(sz_b is not None))
            if est_bytes is None and sz_b is not None:
                size_label = sz_l
                est_bytes = sz_b
            if st_l is not None and explicit_status is None:
                status_candidates.append(st_l)

    status_prio = {"expired": 4, "not_downloaded": 3, "downloading": 2, "downloaded": 1}
    status_val: str | None = (
        max(status_candidates, key=lambda s: status_prio.get(s, 0))
        if status_candidates
        else None
    )

    if est_bytes is None or status_val not in ("not_downloaded", "downloading"):
        return

    limit_bytes = int(round(float(max_size_mb) * (1024 * 1024)))
    if est_bytes > limit_bytes:
        est_mb = round(est_bytes / (1024 * 1024), 2)
        extra: dict[str, Any] = {
            "file_size": size_label,
            "estimated_size_mb": est_mb,
            "max_size_mb": float(max_size_mb),
        }
        if filename_hint:
            extra["file_name"] = filename_hint
        raise MediaDownloadError(
            "file_too_large",
            (
                f"Undownloaded file {filename_hint or ''!r} ({size_label}, ~{est_mb} MB) "
                f"exceeds max_size_mb={float(max_size_mb):.1f} MB. Pass a larger `max_size_mb` "
                "if you explicitly intend to download this large file."
            ),
            extra=extra,
        )


def validate_media_download_arguments(
    *,
    query: str | None,
    media_type: str,
    sender: str | None,
    occurrence: int,
    output_dir: str | None,
    forwarded_query: str | None = None,
    forwarded_occurrence: int | None = None,
    sub_index: int | list[int] | None = None,
    max_size_mb: float = 100.0,
) -> Path:
    """Validate all `download_chat_media` parameters and probe `output_dir` writability before GUI use."""
    if query is not None and (not isinstance(query, str) or not query.strip()):
        raise MediaDownloadError(
            "invalid_argument",
            "query must be a non-empty string or None",
        )
    if media_type not in ("any", "image", "file"):
        raise MediaDownloadError(
            "invalid_argument",
            "media_type must be 'any', 'image', or 'file'",
        )
    if sender is not None and sender not in ("ME", "OTHER", "UNKNOWN"):
        raise MediaDownloadError(
            "invalid_argument",
            "sender must be 'ME', 'OTHER', 'UNKNOWN', or None",
        )
    if (
        not isinstance(occurrence, int)
        or isinstance(occurrence, bool)
        or occurrence < 1
    ):
        raise MediaDownloadError(
            "invalid_argument",
            "occurrence must be an integer >= 1",
        )
    if output_dir is not None and (
        not isinstance(output_dir, str) or not output_dir.strip()
    ):
        raise MediaDownloadError(
            "invalid_argument",
            "output_dir must be a non-empty directory path string or None",
        )
    if (
        not isinstance(max_size_mb, (int, float))
        or isinstance(max_size_mb, bool)
        or not math.isfinite(float(max_size_mb))
        or not (0.1 <= float(max_size_mb) <= 2048.0)
    ):
        raise MediaDownloadError(
            "invalid_argument",
            "max_size_mb must be a finite number between 0.1 and 2048.0",
        )
    validate_forwarded_addressing_arguments(
        forwarded_query=forwarded_query,
        forwarded_occurrence=forwarded_occurrence,
        sub_index=sub_index,
        error_cls=MediaDownloadError,
    )
    return resolve_and_validate_output_dir(output_dir)


def resolve_and_validate_output_dir(output_dir: str | None = None) -> Path:
    """Resolve `output_dir` (or default cache directory), creating it and verifying write access."""
    if output_dir is not None:
        raw_target = Path(output_dir.strip()).expanduser()
    else:
        env_dir = os.environ.get("WECHAT_MCP_DOWNLOAD_DIR", "").strip()
        raw_target = (
            Path(env_dir).expanduser()
            if env_dir
            else (Path.home() / DEFAULT_DOWNLOAD_SUBDIR)
        )

    try:
        exists = raw_target.exists()
        is_dir = raw_target.is_dir()
    except OSError as exc:
        raise MediaDownloadError(
            "output_dir_not_writable",
            f"Cannot access output_dir {str(raw_target)!r}: {exc}",
        ) from exc

    if exists and not is_dir:
        raise MediaDownloadError(
            "invalid_argument",
            f"output_dir points to an existing file, not a directory: {raw_target}",
        )

    try:
        raw_target.mkdir(parents=True, exist_ok=True)
        resolved = raw_target.resolve()
        probe = resolved / f".wechat_mcp_probe_{os.getpid()}_{time.time_ns()}"
        fd = os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise MediaDownloadError(
            "output_dir_not_writable",
            f"output_dir {str(raw_target)!r} is not writable: {exc}",
        ) from exc

    return resolved


def _sniff_magic_ext_and_mime(header: bytes) -> tuple[str | None, str | None]:
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return (".png", "image/png")
    if header.startswith(b"\xff\xd8\xff"):
        return (".jpg", "image/jpeg")
    if header.startswith((b"GIF87a", b"GIF89a")):
        return (".gif", "image/gif")
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return (".webp", "image/webp")
    if len(header) >= 12 and header[4:8] == b"ftyp":
        brand = header[8:12].lower()
        if brand in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"):
            return (".heic", "image/heic")
        if brand in (b"avif", b"avis"):
            return (".avif", "image/avif")
        if brand in (b"mp41", b"mp42", b"isom", b"iso2", b"avc1", b"mmp4"):
            return (".mp4", "video/mp4")
        if brand == b"qt  ":
            return (".mov", "video/quicktime")
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return (".tiff", "image/tiff")
    if header.startswith(b"BM") and len(header) >= 14:
        return (".bmp", "image/bmp")
    if header.startswith(b"%PDF-"):
        return (".pdf", "application/pdf")
    if header.startswith(b"PK\x03\x04"):
        return (None, "application/zip")
    return (None, None)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def sanitize_download_filename(
    raw_name: str | None,
    *,
    fallback_stem: str,
    default_ext: str = "",
) -> str:
    """
    Sanitize an untrusted filename into a safe single-segment basename (`<= 180` UTF-8 bytes)
    without path separators, leading dots, or control characters.
    """
    cleaned = ""
    if raw_name is not None:
        cleaned = _ILLEGAL_FILENAME_CHARS_RE.sub("_", raw_name.strip())
        cleaned = cleaned.lstrip(". ").rstrip(" ")
        if cleaned in ("", ".", ".."):
            cleaned = ""

    if not cleaned:
        ext_norm = default_ext if default_ext.startswith(".") or not default_ext else f".{default_ext}"
        cleaned = f"{fallback_stem}{ext_norm}"

    p = Path(cleaned)
    ext = p.suffix
    if len(ext.encode("utf-8")) > 24:
        ext = ""
    stem = cleaned[: len(cleaned) - len(ext)] if ext else cleaned
    stem = stem.lstrip(". ").rstrip(". ") or fallback_stem
    if not ext and default_ext:
        ext = default_ext if default_ext.startswith(".") else f".{default_ext}"

    max_stem_bytes = max(16, MAX_FILENAME_UTF8_BYTES - len(ext.encode("utf-8")) - 12)
    stem = _truncate_utf8(stem, max_stem_bytes).rstrip(". ") or fallback_stem
    return f"{stem}{ext}"


def place_file_atomically(
    temp_file: Path,
    output_dir: Path,
    desired_filename: str,
) -> Path:
    """
    Atomically place `temp_file` inside `output_dir` under `desired_filename`,
    allocating `<stem>_1<ext>`, `<stem>_2<ext>`, ... if `desired_filename` already exists.
    """
    os.chmod(temp_file, 0o644)
    p = Path(desired_filename)
    ext = p.suffix if len(p.suffix.encode("utf-8")) <= 24 else ""
    stem = desired_filename[: len(desired_filename) - len(ext)] if ext else desired_filename
    stem = stem or "wechat_media"

    for attempt in range(10_000):
        cand_name = f"{stem}{ext}" if attempt == 0 else f"{stem}_{attempt}{ext}"
        cand_path = output_dir / cand_name
        try:
            os.link(temp_file, cand_path)
            temp_file.unlink(missing_ok=True)
            return cand_path
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno not in (
                errno.EXDEV,
                errno.ENOTSUP,
                errno.EOPNOTSUPP,
                errno.EPERM,
                errno.EACCES,
            ):
                raise
            try:
                fd = os.open(
                    cand_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o644,
                )
                os.close(fd)
            except FileExistsError:
                continue
            try:
                os.replace(temp_file, cand_path)
                return cand_path
            except BaseException:
                cand_path.unlink(missing_ok=True)
                raise

    raise MediaDownloadError(
        "media_extract_failed",
        f"Could not allocate a collision-free filename for {desired_filename!r} in {output_dir}",
    )


def finalize_downloaded_media_file(
    extracted: _ExtractedRawFile,
    *,
    output_dir: Path,
    resolved_type: ResolvedMediaType,
    now_fn: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """
    Inspect magic bytes / image dimensions of `extracted.temp_path`, normalize image
    cache extensions (`.pic` / `.dat` / raw `TIFF`), atomically place the file into
    `output_dir`, and return the file metadata fields.
    """
    eff_now = now_fn or time.time
    temp_path = extracted.temp_path
    try:
        with temp_path.open("rb") as fh:
            header = fh.read(64)
        magic_ext, magic_mime = _sniff_magic_ext_and_mime(header)

        width: int | None = None
        height: int | None = None
        pil_format: str | None = None
        if resolved_type == "image" or (
            magic_mime is not None and magic_mime.startswith("image/")
        ):
            try:
                with Image.open(temp_path) as im:
                    width, height = im.size
                    pil_format = (im.format or "").upper() or None
                    if (
                        extracted.from_raw_clipboard_bitmap
                        and pil_format == "TIFF"
                    ):
                        png_tmp = output_dir / f".wechat_mcp_png_{os.getpid()}_{time.time_ns()}.tmp"
                        rgba_or_rgb = (
                            im
                            if im.mode in ("RGB", "RGBA", "L", "LA", "P")
                            else im.convert("RGBA")
                        )
                        rgba_or_rgb.save(png_tmp, format="PNG")
                        temp_path.unlink(missing_ok=True)
                        temp_path = png_tmp
                        magic_ext = ".png"
                        magic_mime = "image/png"
                        pil_format = "PNG"
            except Exception:  # noqa: BLE001
                pass

        ts_str = time.strftime("%Y%m%d_%H%M%S", time.localtime(eff_now()))
        fallback_stem = (
            f"wechat_image_{ts_str}"
            if resolved_type == "image"
            else f"wechat_file_{ts_str}"
        )

        raw_src_name = extracted.source_filename
        src_ext = Path(raw_src_name).suffix.lower() if raw_src_name else ""
        default_ext = ""
        effective_raw_name = raw_src_name

        if resolved_type == "image":
            inferred_img_ext = magic_ext or (
                f".{pil_format.lower()}"
                if pil_format in ("PNG", "GIF", "WEBP", "BMP", "HEIC")
                else (".jpg" if pil_format == "JPEG" else ".png")
            )
            if (
                not raw_src_name
                or src_ext in _WECHAT_RAW_IMAGE_EXTS
                or (
                    (
                        extracted.from_raw_clipboard_bitmap
                        or extracted.extraction_method.startswith("clipboard_bitmap:")
                    )
                    and src_ext != inferred_img_ext
                )
            ):
                if raw_src_name and src_ext:
                    stem_only = raw_src_name[: len(raw_src_name) - len(src_ext)]
                    effective_raw_name = f"{stem_only}{inferred_img_ext}"
                elif raw_src_name:
                    effective_raw_name = f"{raw_src_name}{inferred_img_ext}"
                else:
                    default_ext = inferred_img_ext

        desired_name = sanitize_download_filename(
            effective_raw_name,
            fallback_stem=fallback_stem,
            default_ext=default_ext,
        )
        final_path = place_file_atomically(temp_path, output_dir, desired_name)
        size_bytes = final_path.stat().st_size

        guessed_mime, _ = mimetypes.guess_type(final_path.name)
        if magic_mime and (
            magic_mime != "application/zip"
            or guessed_mime in (None, "application/octet-stream")
        ):
            mime_type = magic_mime
        else:
            mime_type = guessed_mime or (
                "image/png"
                if resolved_type == "image"
                else "application/octet-stream"
            )

        meta: dict[str, Any] = {
            "saved_path": str(final_path),
            "filename": final_path.name,
            "media_type": resolved_type,
            "mime_type": mime_type,
            "size_bytes": int(size_bytes),
        }
        if width is not None and height is not None and resolved_type == "image":
            meta["width"] = int(width)
            meta["height"] = int(height)
        if raw_src_name and raw_src_name != final_path.name:
            meta["original_filename"] = raw_src_name
        return meta
    finally:
        temp_path.unlink(missing_ok=True)


def _recover_uncovered_avatar_bubbles(
    rgb: Image.Image,
    message_area: Rect,
    bg_rgb: tuple[int, int, int],
    existing: list[DetectedBubble],
) -> list[DetectedBubble]:
    """
    Recover low-contrast screenshots (e.g. near-white document screenshots in Light Mode
    or near-dark terminal screenshots in Dark Mode) whose 36pt chat avatar is visible in
    the left/right avatar gutter without an overlapping `DetectedBubble`.
    """
    clamped = message_area.clamp(float(rgb.width), float(rgb.height))
    avatar_gutter = min(58, max(40, (int(clamped.width) - 44) // 2))
    lane_left = max(0, int(clamped.x) + avatar_gutter)
    lane_right = min(rgb.width, int(clamped.right) - avatar_gutter)
    y_top = max(0, int(clamped.y) + 2)
    y_bot = min(rgb.height, int(clamped.bottom) - 2)
    if lane_right - lane_left < 48 or y_bot - y_top < 48:
        return existing

    px = rgb.load()
    if px is None:
        return existing

    bg_r, bg_g, bg_b = bg_rgb
    av_thresh = 8 if (bg_r + bg_g + bg_b) >= 540 else 14
    lane_thresh = 3 if (bg_r + bg_g + bg_b) >= 540 else 7

    slots: tuple[tuple[SenderLabel, int, int], ...] = (
        ("OTHER", max(0, int(clamped.x) + 14), max(0, min(lane_left - 2, int(clamped.x) + 50))),
        (
            "ME",
            min(rgb.width, max(lane_right + 8, int(clamped.right) - 50)),
            min(rgb.width, int(clamped.right) - 16),
        ),
    )

    recovered: list[DetectedBubble] = []
    all_known = list(existing)

    for side_sender, ax0, ax1 in slots:
        if ax1 - ax0 < 12:
            continue
        active_rows: list[bool] = []
        slot_w = max(1, (ax1 - ax0 + 1) // 2)
        for y in range(y_top, y_bot):
            hits = 0
            for x in range(ax0, ax1, 2):
                r, g, b = px[x, y]
                if (
                    abs(r - bg_r) >= av_thresh
                    or abs(g - bg_g) >= av_thresh
                    or abs(b - bg_b) >= av_thresh
                ):
                    hits += 1
            active_rows.append((hits / slot_w) >= 0.22)

        ry = 0
        n_rows = len(active_rows)
        avatar_bands: list[tuple[int, int]] = []
        while ry < n_rows:
            if not active_rows[ry]:
                ry += 1
                continue
            start_r = ry
            while ry < n_rows:
                if active_rows[ry]:
                    ry += 1
                elif ry + 1 < n_rows and active_rows[ry + 1]:
                    ry += 2
                else:
                    break
            band_h = ry - start_r
            if 24 <= band_h <= 46:
                avatar_bands.append((y_top + start_r, y_top + ry))

        for b_idx, (av_y0, av_y1) in enumerate(avatar_bands):
            covered = any(
                b.rect.bottom >= av_y0 - 6.0 and b.rect.y <= av_y1 + 22.0
                for b in all_known
            )
            if covered:
                continue

            search_y0 = max(y_top, av_y0 - 4)
            next_limit = y_bot
            if b_idx + 1 < len(avatar_bands):
                next_limit = min(next_limit, avatar_bands[b_idx + 1][0] - 4)
            for b in all_known:
                if b.rect.y > av_y0 + 8:
                    next_limit = min(next_limit, int(b.rect.y) - 4)
            search_y1 = min(next_limit, av_y0 + 380)
            if search_y1 - search_y0 < 48:
                continue

            row_records: list[tuple[int, int, int, int]] = []
            for sy in range(search_y0, search_y1):
                r_min_x = lane_right
                r_max_x = lane_left
                r_hits = 0
                for sx in range(lane_left, lane_right, 2):
                    r, g, b = px[sx, sy]
                    if (
                        abs(r - bg_r) >= lane_thresh
                        or abs(g - bg_g) >= lane_thresh
                        or abs(b - bg_b) >= lane_thresh
                    ):
                        r_hits += 1
                        if sx < r_min_x:
                            r_min_x = sx
                        if sx + 2 > r_max_x:
                            r_max_x = min(lane_right, sx + 2)
                if r_hits < 3 or (r_max_x - r_min_x) < 16:
                    continue
                if side_sender == "OTHER" and (r_min_x - lane_left) > 55:
                    continue
                if side_sender == "ME" and (lane_right - r_max_x) > 55:
                    continue
                row_records.append((sy, r_min_x, r_max_x, r_hits))

            if not row_records:
                continue

            blocks: list[list[tuple[int, int, int, int]]] = [[row_records[0]]]
            for rec in row_records[1:]:
                prev_rec = blocks[-1][-1]
                gap_y = rec[0] - prev_rec[0]
                cur_block_h = prev_rec[0] - blocks[-1][0][0] + 1
                same_span = (
                    abs(rec[1] - prev_rec[1]) <= 6 and abs(rec[2] - prev_rec[2]) <= 6
                )
                if gap_y <= 2 or (gap_y <= 8 and same_span):
                    blocks[-1].append(rec)
                elif cur_block_h >= 48 and gap_y >= 10:
                    break
                else:
                    blocks.append([rec])

            # Skip a thin leading group-sender nickname row (`<=20pt` tall near `av_y0`)
            # when a >=48pt screenshot block sits immediately beneath it.
            chosen_block: list[tuple[int, int, int, int]] | None = None
            for blk_idx, blk in enumerate(blocks):
                blk_y0 = blk[0][0]
                blk_y1 = blk[-1][0] + 1
                blk_h = blk_y1 - blk_y0
                if (
                    side_sender == "OTHER"
                    and blk_idx == 0
                    and len(blocks) >= 2
                    and blk_h <= 20
                    and blk_y0 <= av_y0 + 14
                ):
                    continue
                if blk_h >= 48:
                    chosen_block = blk
                    break

            if chosen_block is None:
                continue

            min_x = min(r[1] for r in chosen_block)
            max_x = max(r[2] for r in chosen_block)
            min_y = chosen_block[0][0]
            max_y = chosen_block[-1][0] + 1
            fg_hits = sum(r[3] for r in chosen_block)
            bw = max_x - min_x
            bh = max_y - min_y
            if fg_hits < 36 or bw < 48 or bh < 48:
                continue

            has_hdr = (
                _detect_other_header_avatar(
                    px, bg_rgb, min_y, int(clamped.x), lane_left, y_top, y_bot
                )
                if side_sender == "OTHER"
                else None
            )
            cand_b = DetectedBubble(
                rect=Rect(float(min_x), float(min_y), float(bw), float(bh)),
                sender=side_sender,
                has_header_avatar=has_hdr,
            )
            recovered.append(cand_b)
            all_known.append(cand_b)

    if not recovered:
        return existing
    all_known.sort(key=lambda item: (item.rect.y, item.rect.x))
    return all_known


def _has_distinct_lower_avatar(
    px: Any,
    bg_rgb: tuple[int, int, int],
    prev_bubble: DetectedBubble,
    lower_rect: Rect,
    clamped_area: Rect,
    lane_left: int,
    lane_right: int,
    img_width: int,
    y_top: int,
    y_bot: int,
) -> bool:
    """
    Check whether `lower_rect` has its own chat avatar in the left/right gutter,
    starting strictly below `prev_bubble`'s 36pt avatar so a short `22..36pt` top
    band never collides with its own avatar.
    """
    prev_av_bottom = int(prev_bubble.rect.y) + (
        22 if prev_bubble.has_header_avatar is True else 38
    )
    ay0 = max(y_top, prev_av_bottom, int(lower_rect.y) - 4)
    ay1 = min(y_bot, max(ay0 + 18, int(lower_rect.y) + 34))
    if ay1 - ay0 < 6:
        return False
    left_av = _avatar_slot_density(
        px,
        bg_rgb,
        max(0, int(clamped_area.x) + 14),
        max(0, min(lane_left - 2, int(clamped_area.x) + 50)),
        ay0,
        ay1,
    )
    right_av = _avatar_slot_density(
        px,
        bg_rgb,
        min(img_width, max(lane_right + 8, int(clamped_area.right) - 50)),
        min(img_width, int(clamped_area.right) - 16),
        ay0,
        ay1,
    )
    return left_av >= 0.08 or right_av >= 0.08


def _merge_split_screenshot_bubbles(
    rgb: Image.Image,
    bubbles: list[DetectedBubble],
    ocr_boxes: list[OCRTextBox],
    message_area: Rect,
    bg_rgb: tuple[int, int, int],
) -> list[DetectedBubble]:
    """
    Merge vertically adjacent fragments of a single screenshot split by a background-colored
    horizontal band (`3..28pt` tall), requiring tight left+right edge alignment, no new
    chat avatar at the lower fragment's top, and no bare canvas timestamp/nickname in the gap.
    """
    if len(bubbles) < 2:
        return bubbles
    px = rgb.load()
    if px is None:
        return bubbles

    clamped = message_area.clamp(float(rgb.width), float(rgb.height))
    avatar_gutter = min(58, max(40, (int(clamped.width) - 44) // 2))
    lane_left = max(0, int(clamped.x) + avatar_gutter)
    lane_right = min(rgb.width, int(clamped.right) - avatar_gutter)
    y_top = max(0, int(clamped.y) + 1)
    y_bot = min(rgb.height, int(clamped.bottom) - 1)
    max_merged_h = max(380.0, min(560.0, message_area.height * 0.92))

    merged: list[DetectedBubble] = [bubbles[0]]
    for nxt in bubbles[1:]:
        cur = merged[-1]
        v_gap = nxt.rect.y - cur.rect.bottom
        same_side = (
            cur.sender == nxt.sender
            or cur.sender == "UNKNOWN"
            or nxt.sender == "UNKNOWN"
        )
        edges_aligned = (
            cur.rect.width >= 60.0
            and nxt.rect.width >= 60.0
            and abs(cur.rect.x - nxt.rect.x) <= 4.0
            and abs(cur.rect.right - nxt.rect.right) <= 4.0
        )
        total_h = nxt.rect.bottom - cur.rect.y
        if not (
            same_side
            and edges_aligned
            and 0.0 <= v_gap <= 28.0
            and total_h <= max_merged_h
        ):
            merged.append(nxt)
            continue

        if _has_distinct_lower_avatar(
            px,
            bg_rgb,
            cur,
            nxt.rect,
            clamped,
            lane_left,
            lane_right,
            rgb.width,
            y_top,
            y_bot,
        ):
            merged.append(nxt)
            continue

        gap_has_text = any(
            (cur.rect.bottom - 1.0) <= box.rect.center[1] <= (nxt.rect.y + 1.0)
            and box.text.strip()
            for box in ocr_boxes
        )
        if gap_has_text:
            merged.append(nxt)
            continue

        if nxt.rect.height <= 46.0:
            nxt_boxes = [
                box
                for box in ocr_boxes
                if nxt.rect.contains_point(*box.rect.center) and box.text.strip()
            ]
            if nxt_boxes:
                first_txt = sorted(nxt_boxes, key=lambda b: (b.rect.y, b.rect.x))[0].text.strip()
                if _NESTED_QUOTE_FOOTER_RE.match(first_txt):
                    cur_stats = _sample_bubble_surface_stats(rgb, cur.rect, ())
                    nxt_stats = _sample_bubble_surface_stats(rgb, nxt.rect, tuple(nxt_boxes))
                    surf_diff = max(
                        abs(cur_stats["median_r"] - nxt_stats["median_r"]),
                        abs(cur_stats["median_g"] - nxt_stats["median_g"]),
                        abs(cur_stats["median_b"] - nxt_stats["median_b"]),
                    )
                    if surf_diff > 10.0:
                        merged.append(nxt)
                        continue

        eff_sender = cur.sender if cur.sender != "UNKNOWN" else nxt.sender
        x0 = min(cur.rect.x, nxt.rect.x)
        x1 = max(cur.rect.right, nxt.rect.right)
        merged[-1] = DetectedBubble(
            rect=Rect(x0, cur.rect.y, x1 - x0, nxt.rect.bottom - cur.rect.y),
            sender=eff_sender,
            has_header_avatar=cur.has_header_avatar,
        )

    return merged


def _sample_bubble_surface_stats(
    rgb: Image.Image,
    rect: Rect,
    text_boxes: tuple[OCRTextBox, ...],
) -> dict[str, float]:
    """Compute green ratios, border ring color consistency, orange ratio, and surface flatness."""
    w, h = rgb.size
    clamped = rect.clamp(float(w), float(h))
    bx0 = max(0, int(clamped.x))
    by0 = max(0, int(clamped.y))
    bx1 = min(w, int(clamped.right))
    by1 = min(h, int(clamped.bottom))
    bw = bx1 - bx0
    bh = by1 - by0
    if bw < 8 or bh < 8:
        return {
            "green_ratio": 0.0,
            "border_green_ratio": 0.0,
            "green_uniformity": 0.0,
            "orange_ratio": 0.0,
            "flat_ratio": 0.0,
            "light_neutral_ratio": 0.0,
            "dark_neutral_ratio": 0.0,
            "border_light_neutral": 0.0,
            "border_dark_neutral": 0.0,
            "colorful_ratio": 0.0,
            "median_r": 0.0,
            "median_g": 0.0,
            "median_b": 0.0,
        }

    px = rgb.load()
    if px is None:
        return {
            "green_ratio": 0.0,
            "border_green_ratio": 0.0,
            "green_uniformity": 0.0,
            "orange_ratio": 0.0,
            "flat_ratio": 0.0,
            "light_neutral_ratio": 0.0,
            "dark_neutral_ratio": 0.0,
            "border_light_neutral": 0.0,
            "border_dark_neutral": 0.0,
            "colorful_ratio": 0.0,
            "median_r": 0.0,
            "median_g": 0.0,
            "median_b": 0.0,
        }

    padded_text = [
        (
            int(b.rect.x) - 3,
            int(b.rect.y) - 3,
            int(b.rect.right) + 3,
            int(b.rect.bottom) + 3,
        )
        for b in text_boxes
    ]

    def _in_text(x: int, y: int) -> bool:
        return any(tx0 <= x <= tx1 and ty0 <= y <= ty1 for tx0, ty0, tx1, ty1 in padded_text)

    step_x = max(2, bw // 18)
    step_y = max(2, bh // 16)
    non_text_samples: list[tuple[int, int, int]] = []
    all_samples: list[tuple[int, int, int]] = []
    for sy in range(by0 + 3, max(by0 + 4, by1 - 3), step_y):
        for sx in range(bx0 + 3, max(bx0 + 4, bx1 - 3), step_x):
            rgb_pt = px[sx, sy]
            all_samples.append(rgb_pt)
            if not _in_text(sx, sy):
                non_text_samples.append(rgb_pt)

    surf = non_text_samples if len(non_text_samples) >= 8 else all_samples
    if not surf:
        surf = [(0, 0, 0)]

    rs = sorted(c[0] for c in surf)
    gs = sorted(c[1] for c in surf)
    bs = sorted(c[2] for c in surf)
    mid = len(surf) // 2
    med_r, med_g, med_b = rs[mid], gs[mid], bs[mid]

    green_pixels = [c for c in surf if is_wechat_green_rgb(*c)]
    green_ratio = len(green_pixels) / len(surf)
    if green_pixels:
        gr = sorted(c[0] for c in green_pixels)[len(green_pixels) // 2]
        gg = sorted(c[1] for c in green_pixels)[len(green_pixels) // 2]
        gb = sorted(c[2] for c in green_pixels)[len(green_pixels) // 2]
        green_uni = sum(
            1
            for r, g, b in green_pixels
            if max(abs(r - gr), abs(g - gg), abs(b - gb)) <= 14
        ) / len(green_pixels)
    else:
        green_uni = 0.0

    orange_hits = sum(
        1
        for r, g, b in all_samples
        if r >= 195 and (r - b) >= 85 and 85 <= g <= 185
    )
    orange_ratio = (orange_hits / len(all_samples)) if all_samples else 0.0

    flat_hits = sum(
        1
        for r, g, b in surf
        if max(abs(r - med_r), abs(g - med_g), abs(b - med_b)) <= 9
    )
    light_neutral = sum(
        1
        for r, g, b in surf
        if ((r + g + b) / 3.0) >= 222.0 and (max(r, g, b) - min(r, g, b)) <= 14
    )
    dark_neutral = sum(
        1
        for r, g, b in surf
        if 28.0 <= ((r + g + b) / 3.0) <= 72.0 and (max(r, g, b) - min(r, g, b)) <= 14
    )
    colorful_hits = sum(1 for r, g, b in surf if (max(r, g, b) - min(r, g, b)) >= 28)

    inset_x = min(4, max(2, bw // 10))
    inset_y = min(4, max(2, bh // 10))
    ring_pts: list[tuple[int, int, int]] = []
    for sx in range(bx0 + 6, max(bx0 + 7, bx1 - 6), max(2, bw // 14)):
        ring_pts.append(px[sx, min(h - 1, by0 + inset_y)])
        ring_pts.append(px[sx, max(0, by1 - 1 - inset_y)])
    for sy in range(by0 + 6, max(by0 + 7, by1 - 6), max(2, bh // 14)):
        ring_pts.append(px[min(w - 1, bx0 + inset_x), sy])
        ring_pts.append(px[max(0, bx1 - 1 - inset_x), sy])

    if ring_pts:
        border_green = sum(1 for c in ring_pts if is_wechat_green_rgb(*c)) / len(ring_pts)
        border_light = sum(
            1
            for r, g, b in ring_pts
            if ((r + g + b) / 3.0) >= 222.0 and (max(r, g, b) - min(r, g, b)) <= 14
        ) / len(ring_pts)
        border_dark = sum(
            1
            for r, g, b in ring_pts
            if 28.0 <= ((r + g + b) / 3.0) <= 72.0
            and (max(r, g, b) - min(r, g, b)) <= 14
        ) / len(ring_pts)
    else:
        border_green = green_ratio
        border_light = light_neutral / len(surf)
        border_dark = dark_neutral / len(surf)

    return {
        "green_ratio": green_ratio,
        "border_green_ratio": border_green,
        "green_uniformity": green_uni,
        "orange_ratio": orange_ratio,
        "flat_ratio": flat_hits / len(surf),
        "light_neutral_ratio": light_neutral / len(surf),
        "dark_neutral_ratio": dark_neutral / len(surf),
        "border_light_neutral": border_light,
        "border_dark_neutral": border_dark,
        "colorful_ratio": colorful_hits / len(surf),
        "median_r": float(med_r),
        "median_g": float(med_g),
        "median_b": float(med_b),
    }


def _is_transparent_irregular_sticker(
    rgb: Image.Image,
    rect: Rect,
    bg_rgb: tuple[int, int, int],
) -> bool:
    """
    Detect obvious transparent-background irregular stickers (`inside == []`) so they
    can be skipped without right-clicking, while preserving solid/rounded photos.
    """
    w, h = rgb.size
    clamped = rect.clamp(float(w), float(h))
    bx0, by0 = int(clamped.x), int(clamped.y)
    bx1, by1 = int(clamped.right), int(clamped.bottom)
    bw, bh = bx1 - bx0, by1 - by0
    if bw < 36 or bh < 36 or bw > 220 or bh > 220:
        return False

    px = rgb.load()
    if px is None:
        return False
    bg_r, bg_g, bg_b = bg_rgb
    thresh = 5 if (bg_r + bg_g + bg_b) >= 540 else 12

    inset = 6
    corners = (
        (bx0 + inset, by0 + inset),
        (bx1 - 1 - inset, by0 + inset),
        (bx0 + inset, by1 - 1 - inset),
        (bx1 - 1 - inset, by1 - 1 - inset),
    )
    bg_corners = sum(
        1
        for cx, cy in corners
        if max(
            abs(px[cx, cy][0] - bg_r),
            abs(px[cx, cy][1] - bg_g),
            abs(px[cx, cy][2] - bg_b),
        )
        < thresh
    )
    if bg_corners < 3:
        return False

    mid_y0 = by0 + int(bh * 0.20)
    mid_y1 = max(mid_y0 + 4, by1 - int(bh * 0.20))
    spans: list[int] = []
    for sy in range(mid_y0, mid_y1, max(1, (mid_y1 - mid_y0) // 12)):
        first_fg = -1
        last_fg = -1
        for sx in range(bx0, bx1):
            r, g, b = px[sx, sy]
            if (
                abs(r - bg_r) >= thresh
                or abs(g - bg_g) >= thresh
                or abs(b - bg_b) >= thresh
            ):
                if first_fg < 0:
                    first_fg = sx
                last_fg = sx
        spans.append((last_fg - first_fg + 1) if first_fg >= 0 else 0)

    if len(spans) < 3:
        return False
    return (max(spans) - min(spans)) > max(14, int(bw * 0.22))


def _has_center_video_play_badge(rgb: Image.Image, rect: Rect) -> bool:
    """Return True if `rect` exhibits a high-brightness centered play triangle/ring."""
    w, h = rgb.size
    clamped = rect.clamp(float(w), float(h))
    if clamped.width < 56.0 or clamped.height < 56.0:
        return False
    cx, cy = clamped.center
    r = min(18.0, min(clamped.width, clamped.height) * 0.20)
    x0 = max(0, int(cx - r))
    x1 = min(w, int(cx + r))
    y0 = max(0, int(cy - r))
    y1 = min(h, int(cy + r))
    if x1 - x0 < 8 or y1 - y0 < 8:
        return False
    px = rgb.load()
    if px is None:
        return False
    white_hits = 0
    dark_hits = 0
    total = 0
    for sy in range(y0, y1, 2):
        for sx in range(x0, x1, 2):
            pr, pg, pb = px[sx, sy]
            total += 1
            if pr >= 220 and pg >= 220 and pb >= 220 and (max(pr, pg, pb) - min(pr, pg, pb)) <= 20:
                white_hits += 1
            elif ((pr + pg + pb) / 3.0) <= 105.0:
                dark_hits += 1
    if total == 0:
        return False
    return 0.05 <= (white_hits / total) <= 0.55 and (dark_hits / total) >= 0.20


def _classify_file_card_candidate(
    rgb: Image.Image,
    rect: Rect,
    line_boxes: tuple[OCRTextBox, ...],
    raw_inside: list[OCRTextBox],
    lane_w: float,
    stats: dict[str, float],
    *,
    cg_image: Any = None,
) -> tuple[bool, str | None, bool]:
    """
    Determine whether `rect` is a WeChat file card (`(is_file_card, filename_hint, is_expired)`).
    """
    if (
        not line_boxes
        or stats["border_green_ratio"] >= 0.30
        or stats["orange_ratio"] >= 0.25
    ):
        return (False, None, False)

    min_card_w = max(110.0, min(185.0, lane_w * 0.45))
    if not (min_card_w <= rect.width <= 338.0 and 50.0 <= rect.height <= 138.0):
        return (False, None, False)

    icon_split_x = rect.right - 52.0
    left_raw = [b for b in raw_inside if b.rect.x < icon_split_x and b.text.strip()]
    left_lines = (
        _cluster_and_merge_lines(left_raw, cy_tolerance=6.5, max_gap=24.0)
        if left_raw
        else list(line_boxes)
    )
    if not left_lines:
        return (False, None, False)

    last_txt = left_lines[-1].text.strip()
    if len(left_lines) >= 2 and _NON_FILE_CARD_FOOTER_RE.match(last_txt):
        return (False, None, False)

    has_size_or_status = False
    meta_start_idx = len(left_lines)
    is_expired = False
    for idx, ln in enumerate(left_lines):
        t = ln.text.strip()
        is_compact_size = idx > 0 and bool(_FILE_CARD_COMPACT_SIZE_LINE_RE.match(t))
        is_meta = bool(
            _FILE_CARD_SIZE_RE.search(t)
            or _FILE_CARD_STATUS_RE.search(t)
            or is_compact_size
        )
        if is_meta and (idx > 0 or len(left_lines) == 1):
            has_size_or_status = True
            meta_start_idx = min(meta_start_idx, idx)
            if idx > 0 and _EXPIRED_CARD_STATUS_RE.search(t):
                is_expired = True

    if (
        not has_size_or_status
        and len(left_lines) >= 2
        and has_card_footer_hairline(
            rgb,
            rect,
            left_lines[-2].rect.bottom,
            left_lines[-1].rect.y,
            cg_image=cg_image,
        )
    ):
        return (False, None, False)

    # Check right-hand 44x44 file-type icon foreground density against card median surface RGB.
    w, h = rgb.size
    ix0 = max(0, int(rect.right) - 54)
    ix1 = min(w, int(rect.right) - 6)
    iy0 = max(0, int(rect.y) + 8)
    iy1 = min(h, min(int(rect.bottom) - 8, int(rect.y) + 64))
    icon_density = 0.0
    px = rgb.load()
    if px is not None and ix1 - ix0 >= 12 and iy1 - iy0 >= 12:
        med_r = stats["median_r"]
        med_g = stats["median_g"]
        med_b = stats["median_b"]
        hits = 0
        tot = 0
        for sy in range(iy0, iy1, 2):
            for sx in range(ix0, ix1, 2):
                r, g, b = px[sx, sy]
                tot += 1
                if (
                    abs(r - med_r) >= 14
                    or abs(g - med_g) >= 14
                    or abs(b - med_b) >= 14
                ):
                    hits += 1
        icon_density = (hits / tot) if tot > 0 else 0.0

    title_lines = (
        left_lines[:meta_start_idx] if meta_start_idx > 0 else left_lines[:1]
    )
    filename_hint = "".join(ln.text.strip() for ln in title_lines).strip() or None

    has_ext_title = bool(filename_hint and _FILENAME_EXT_RE.search(filename_hint))
    min_meta_icon_density = 0.018 if has_ext_title else 0.06
    if (
        has_size_or_status
        and stats["flat_ratio"] >= 0.62
        and icon_density >= min_meta_icon_density
    ):
        return (True, filename_hint, is_expired)

    if (
        filename_hint
        and _FILENAME_EXT_RE.search(filename_hint)
        and stats["flat_ratio"] >= 0.72
        and icon_density >= 0.12
    ):
        return (True, filename_hint, is_expired)

    return (False, None, False)


def _is_other_plain_text_bubble(
    rect: Rect,
    line_boxes: tuple[OCRTextBox, ...],
    bg_rgb: tuple[int, int, int],
    stats: dict[str, float],
) -> bool:
    """
    Return True ONLY when `rect` satisfies all physical invariants of a native Qt
    `OTHER` plain-text chat bubble (theme-matched flat neutral fill, tight 4-side text
    padding, uniform standard chat font height, and <2.5% chromatic content).
    """
    if not line_boxes:
        return False

    is_light_canvas = (bg_rgb[0] + bg_rgb[1] + bg_rgb[2]) >= 540
    if is_light_canvas:
        if (
            stats["light_neutral_ratio"] < 0.88
            or stats["border_light_neutral"] < 0.85
        ):
            return False
    else:
        if (
            stats["dark_neutral_ratio"] < 0.88
            or stats["border_dark_neutral"] < 0.85
        ):
            return False

    if stats["colorful_ratio"] >= 0.025:
        return False

    min_lx = min(ln.rect.x for ln in line_boxes)
    max_rx = max(ln.rect.right for ln in line_boxes)
    min_ty = min(ln.rect.y for ln in line_boxes)
    max_by = max(ln.rect.bottom for ln in line_boxes)

    pad_left = min_lx - rect.x
    pad_right = rect.right - max_rx
    pad_top = min_ty - rect.y
    pad_bottom = rect.bottom - max_by
    max_pad_right = 32.0 if len(line_boxes) == 1 else 36.0
    if not (
        3.0 <= pad_left <= 24.0
        and -2.0 <= pad_right <= max_pad_right
        and 2.0 <= pad_top <= 20.0
        and 2.0 <= pad_bottom <= 22.0
    ):
        return False

    heights = [ln.rect.height for ln in line_boxes]
    min_h = min(heights)
    max_h = max(heights)
    if min_h < 10.5 or max_h > 25.5 or (max_h / max(1.0, min_h)) > 1.55:
        return False

    ordered_y = sorted(line_boxes, key=lambda ln: ln.rect.y)
    for idx in range(1, len(ordered_y)):
        if (ordered_y[idx].rect.y - ordered_y[idx - 1].rect.bottom) > 26.0:
            return False

    return True


def candidate_matches_query(cand: MediaCandidate, query: str | None) -> bool:
    """Return True when `cand` matches optional `query` (handling wrapped/elided filenames)."""
    if query is None:
        return True
    nq = normalize_quote_query(query).casefold()
    if not nq:
        return True
    if not cand.matched_text and not cand.filename_hint:
        return False

    nq_nospace = nq.replace(" ", "")
    targets: list[str] = []
    if cand.filename_hint:
        targets.append(normalize_quote_query(cand.filename_hint).casefold())
    if cand.matched_text:
        targets.append(normalize_quote_query(cand.matched_text).casefold())
        no_nl = normalize_quote_query(
            "".join(
                ln.strip() for ln in cand.matched_text.splitlines() if ln.strip()
            )
        ).casefold()
        if no_nl not in targets:
            targets.append(no_nl)

    for tgt in targets:
        if not tgt:
            continue
        if nq == tgt or nq in tgt:
            return True
        tgt_ns = tgt.replace(" ", "")
        if len(nq_nospace) >= 2 and nq_nospace in tgt_ns:
            return True
        if "..." in tgt_ns or "…" in tgt_ns:
            norm_elided = tgt_ns.replace("...", "…")
            parts = [p for p in norm_elided.split("…") if p]
            if len(parts) == 2 and len(parts[0]) >= 3:
                pref, suff = parts
                if nq_nospace.startswith(pref) and nq_nospace.endswith(suff):
                    return True
            elif len(parts) == 1 and len(parts[0]) >= 4 and nq_nospace.startswith(parts[0]):
                return True
        if min(len(nq), len(tgt)) >= 6:
            min_l = min(len(nq), len(tgt))
            max_l = max(len(nq), len(tgt))
            if (min_l / max_l) >= 0.78 and SequenceMatcher(
                None, nq, tgt
            ).ratio() >= 0.85:
                return True

    return False


def locate_visible_media_candidates(
    snapshot: WindowSnapshot,
    message_area: Rect,
    *,
    query: str | None = None,
    drop_top_clipped: bool = False,
    drop_bottom_clipped: bool = False,
    ocr_fn: Callable[[WindowSnapshot, Rect], list[OCRTextBox]] | None = None,
) -> list[MediaCandidate]:
    """
    Detect visible image bubbles and file cards in `message_area` (oldest -> newest),
    retaining textless photo bubbles, merging split screenshot bands, recovering
    low-contrast avatar-anchored screenshots, and attaching sparse group `sender_name`.
    """
    eff_ocr = ocr_fn or ocr_region
    image_1x = snapshot.image_1x
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    bg_rgb = estimate_canvas_background(rgb, message_area)

    raw_bubbles = detect_message_bubbles(rgb, message_area)
    raw_bubbles = _recover_uncovered_avatar_bubbles(rgb, message_area, bg_rgb, raw_bubbles)
    if not raw_bubbles:
        return []

    ocr_boxes = eff_ocr(snapshot, message_area)

    # Strip all voice bars, neutral transcript/translation sub-bubbles, and top-clipped
    # orphan voice sub-bubbles BEFORE `_merge_split_screenshot_bubbles` so a same-width
    # voice bar + transcript sub-bubble pair can never merge into a tall fake screenshot.
    raw_padded = [
        Rect(b.rect.x - 4.0, b.rect.y, b.rect.width + 8.0, b.rect.height + 2.0)
        for b in raw_bubbles
    ]
    raw_owned_ids: set[int] = set()
    raw_inside: list[list[OCRTextBox]] = [[] for _ in raw_bubbles]
    for box in ocr_boxes:
        cx, cy = box.rect.center
        for idx_r, padded in enumerate(raw_padded):
            if padded.contains_point(cx, cy):
                raw_inside[idx_r].append(box)
                raw_owned_ids.add(id(box))
                break
    avatar_gutter = min(58, max(40, (int(message_area.width) - 44) // 2))
    lane_left = message_area.x + float(avatar_gutter)
    lane_right = message_area.right - float(avatar_gutter)
    lane_w = max(40.0, lane_right - lane_left)
    raw_bare_cands = [
        box
        for box in ocr_boxes
        if id(box) not in raw_owned_ids
        and box.text
        and box.text.strip()
        and box.rect.center[0] >= lane_left
        and box.rect.x >= lane_left - 4.0
        and box.rect.right <= message_area.right - 12.0
    ]
    raw_bare_lines = (
        _cluster_and_merge_lines(raw_bare_cands, cy_tolerance=5.0, max_gap=48.0)
        if raw_bare_cands
        else []
    )
    raw_other_avatar_flags = [
        b.has_header_avatar
        for b in raw_bubbles
        if b.sender == "OTHER" and b.has_header_avatar is not None
    ]
    raw_voice_indices = find_voice_related_bubble_indices(
        rgb,
        bg_rgb,
        raw_bubbles,
        raw_inside,
        ocr_boxes,
        raw_bare_lines,
        message_area,
        unwrap_bubble_lines,
        cg_image=snapshot.cg_image,
    )
    voice_owned_ids: set[int] = set()
    if raw_voice_indices:
        voice_owned_ids = {
            id(box)
            for idx_r in raw_voice_indices
            for box in raw_inside[idx_r]
        }
        raw_bubbles = [
            b for idx_r, b in enumerate(raw_bubbles) if idx_r not in raw_voice_indices
        ]
        if not raw_bubbles:
            return []

    bubbles = _merge_split_screenshot_bubbles(
        rgb, raw_bubbles, ocr_boxes, message_area, bg_rgb
    )
    if not bubbles:
        return []

    full_padded = [
        Rect(b.rect.x - 4.0, b.rect.y, b.rect.width + 8.0, b.rect.height + 2.0)
        for b in bubbles
    ]
    bubble_owned_ids: set[int] = set(voice_owned_ids)
    inside_by_idx: list[list[OCRTextBox]] = [[] for _ in bubbles]
    for box in ocr_boxes:
        if id(box) in voice_owned_ids:
            continue
        cx, cy = box.rect.center
        for idx_b, padded in enumerate(full_padded):
            if padded.contains_point(cx, cy):
                inside_by_idx[idx_b].append(box)
                bubble_owned_ids.add(id(box))
                break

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
                and bubbles[start_idx].rect.height < message_area.height * 0.75
            )
        )
    ):
        start_idx += 1

    if (
        drop_bottom_clipped
        and start_idx < end_idx
        and bubbles[end_idx - 1].rect.bottom >= message_area.bottom - 4.0
        and bubbles[end_idx - 1].rect.height < message_area.height * 0.48
    ):
        end_idx -= 1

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
    other_avatar_flags = list(raw_other_avatar_flags) or [
        b.has_header_avatar
        for b in bubbles
        if b.sender == "OTHER" and b.has_header_avatar is not None
    ]
    any_header_avatar_true = any(flag is True for flag in other_avatar_flags)
    all_known_header_avatar_false = bool(other_avatar_flags) and all(
        flag is False for flag in other_avatar_flags
    )

    px = rgb.load()
    clamped_ma = message_area.clamp(float(rgb.width), float(rgb.height))
    y_top = max(0, int(clamped_ma.y) + 1)
    y_bot = min(rgb.height, int(clamped_ma.bottom) - 1)

    candidates: list[MediaCandidate] = []
    for b_idx in range(start_idx, end_idx):
        bubble = bubbles[b_idx]
        rect = bubble.rect
        inside = inside_by_idx[b_idx]
        merged_lines = (
            tuple(
                _cluster_and_merge_lines(
                    inside, cy_tolerance=7.0, max_gap=max(24.0, rect.width)
                )
            )
            if inside
            else ()
        )
        text = (
            unwrap_bubble_lines(merged_lines, rect, message_area)[0]
            if merged_lines
            else ""
        )
        matched_text = text if text else None
        prev_rect = bubbles[b_idx - 1].rect if b_idx > 0 else None

        # 1. Exclude quote attachment sub-pills sitting immediately under a parent bubble.
        if (
            prev_rect is not None
            and 0.0 <= (rect.y - prev_rect.bottom) <= 14.0
            and rect.height <= 46.0
        ):
            has_own_avatar = (
                _has_distinct_lower_avatar(
                    px,
                    bg_rgb,
                    bubbles[b_idx - 1],
                    rect,
                    clamped_ma,
                    int(lane_left),
                    int(lane_right),
                    rgb.width,
                    y_top,
                    y_bot,
                )
                if px is not None
                else False
            )
            first_ln = text.splitlines()[0].strip() if text else ""
            if not has_own_avatar and (
                _NESTED_QUOTE_FOOTER_RE.match(first_ln)
                or rect.width < prev_rect.width - 6.0
            ):
                continue

        # 2. Exclude centered system notices and bare timestamp pills (including multi-line notices).
        if (
            bubble.sender == "UNKNOWN"
            and text
            and rect.height <= 92.0
            and abs(rect.center[0] - message_area.center[0]) <= 28.0
            and (
                _is_non_nickname_canvas_label(text)
                or all(
                    _is_non_nickname_canvas_label(ln)
                    for ln in text.splitlines()
                    if ln.strip()
                )
            )
        ):
            continue

        sender_name = _match_other_bubble_sender_name(
            bubble,
            prev_rect,
            bare_lines,
            message_area,
            drop_top_clipped=drop_top_clipped,
            any_header_avatar_true=any_header_avatar_true,
            all_known_header_avatar_false=all_known_header_avatar_false,
        )

        # 3. Exclude forwarded multi-message Chat History cards.
        if text:
            loc_msg = LocatedChatMessage(
                sender=bubble.sender,
                text=text,
                bubble_rect=rect,
                line_boxes=merged_lines,
                sender_name=sender_name,
            )
            if (
                detect_forwarded_card(
                    loc_msg,
                    rgb,
                    message_area,
                    cg_image=snapshot.cg_image,
                )
                is not None
            ):
                continue

        stats = _sample_bubble_surface_stats(rgb, rect, merged_lines)

        # 4. Exclude Red Packet / Transfer orange cards (preserving warm sunset/food photos).
        min_card_w = max(110.0, min(185.0, lane_w * 0.45))
        if (
            stats["orange_ratio"] >= 0.30
            and text
            and min_card_w <= rect.width <= 338.0
            and 50.0 <= rect.height <= 138.0
            and (
                _RED_PACKET_OR_TRANSFER_RE.search(text) is not None
                or (
                    len(merged_lines) >= 2
                    and has_card_footer_hairline(
                        rgb,
                        rect,
                        merged_lines[-2].rect.bottom,
                        merged_lines[-1].rect.y,
                        cg_image=snapshot.cg_image,
                    )
                )
            )
        ):
            continue

        # 5. Exclude voice message bars (18" + flat uniform bubble fill).
        if 22.0 <= rect.height <= 50.0 and rect.width <= 280.0:
            if text and _VOICE_DURATION_RE.match(text.strip()):
                continue
            is_flat_voice_bar = (
                not text
                and rect.height <= 46.0
                and stats["flat_ratio"] >= 0.82
                and (
                    stats["border_green_ratio"] >= 0.72
                    or stats["border_light_neutral"] >= 0.82
                    or stats["border_dark_neutral"] >= 0.82
                )
            )
            if is_flat_voice_bar:
                continue

        # 6. Exclude video bubbles with a single bottom-right duration overlay + center play badge.
        if (
            len(merged_lines) == 1
            and _VIDEO_DURATION_RE.match(merged_lines[0].text.strip())
            and merged_lines[0].rect.center[0] >= rect.center[0] - 8.0
            and merged_lines[0].rect.center[1] >= rect.bottom - 30.0
            and _has_center_video_play_badge(rgb, rect)
        ):
            continue

        # 7. Check file card structure.
        is_file_card, filename_hint, is_expired_card = _classify_file_card_candidate(
            rgb,
            rect,
            merged_lines,
            inside,
            lane_w,
            stats,
            cg_image=snapshot.cg_image,
        )
        if is_file_card:
            candidates.append(
                MediaCandidate(
                    bubble_rect=rect,
                    sender=bubble.sender,
                    inferred_type="file",
                    matched_text=matched_text,
                    filename_hint=filename_hint,
                    line_boxes=merged_lines,
                    sender_name=sender_name,
                    is_expired_card=is_expired_card,
                )
            )
            continue

        # Exclude non-file cards with a bottom footer hairline (links / Mini Programs / contact cards).
        if (
            len(merged_lines) >= 2
            and stats["border_green_ratio"] < 0.30
            and stats["flat_ratio"] >= 0.65
            and has_card_footer_hairline(
                rgb,
                rect,
                merged_lines[-2].rect.bottom,
                merged_lines[-1].rect.y,
                cg_image=snapshot.cg_image,
            )
        ):
            continue

        # 8. Exclude ME uniform green text bubbles (preserving textured green lawn/forest photos).
        if (
            text
            and stats["border_green_ratio"] >= 0.68
            and stats["green_ratio"] >= 0.50
            and stats["green_uniformity"] >= 0.80
        ):
            continue

        # 9. Exclude obvious transparent irregular stickers when textless.
        if not text and _is_transparent_irregular_sticker(rgb, rect, bg_rgb):
            continue

        cand_img = MediaCandidate(
            bubble_rect=rect,
            sender=bubble.sender,
            inferred_type="image",
            matched_text=matched_text,
            line_boxes=merged_lines,
            sender_name=sender_name,
        )

        # 10. Exclude native Qt OTHER plain-text bubbles when `query is None` (ME text
        # bubbles are always green and handled in step 8; preserve ME neutral screenshots).
        if (
            bubble.sender == "OTHER"
            and text
            and (query is None or not candidate_matches_query(cand_img, query))
        ):
            if _is_other_plain_text_bubble(rect, merged_lines, bg_rgb, stats):
                continue

        candidates.append(cand_img)

    return candidates


def compute_media_right_click_point(
    cand: MediaCandidate,
    message_area: Rect,
    *,
    secondary: bool = False,
) -> tuple[float, float]:
    """
    Compute a safe window-local `(lx, ly)` inside `cand.bubble_rect` for right-clicking:
    - File cards: left text column (avoiding the right-hand 56pt icon / progress / cancel button).
    - Image bubbles: visual center (or upper-left quadrant on secondary retry).
    """
    vx0 = max(message_area.x + 6.0, cand.bubble_rect.x)
    vy0 = max(message_area.y + 6.0, cand.bubble_rect.y)
    vx1 = min(message_area.right - 16.0, cand.bubble_rect.right)
    vy1 = min(message_area.bottom - 6.0, cand.bubble_rect.bottom)
    vw = vx1 - vx0
    vh = vy1 - vy0
    if vw <= 8.0 or vh <= 8.0:
        return cand.bubble_rect.center

    if cand.inferred_type == "file" and vw >= 84.0:
        safe_text_w = max(24.0, vw - 56.0)
        frac_x = 0.30 if secondary else 0.44
        frac_y = 0.36 if secondary else 0.50
        return (
            vx0 + min(72.0, max(14.0, safe_text_w * frac_x)),
            vy0 + max(10.0, min(vh - 10.0, vh * frac_y)),
        )

    if secondary:
        return (
            vx0 + max(10.0, min(vw - 10.0, vw * 0.36)),
            vy0 + max(10.0, min(vh - 10.0, vh * 0.38)),
        )
    return (vx0 + vw * 0.5, vy0 + vh * 0.5)


def classify_media_context_menu(
    boxes: list[OCRTextBox],
    *,
    from_overlay_window: bool,
    stage1_type: ResolvedMediaType,
    point_resolver: Callable[[Rect], tuple[float, float]] | None = None,
) -> ContextMenuVerdict:
    """
    Classify a WeChat 4.x right-click context menu against the verified `wechat.dylib`
    truth table:
    1. Reject videos (`Silent Play` / `静音播放`), voice bars (`Audio to Text` / `Hide Text`),
       and active uploads (`Pause Upload` / `暂停上传`).
    2. Require at least one downloadable action (`Save as…`, `Download to...`, `Download`,
       `Pause Download`, or `Continue` download) — rejecting stickers, plain text, links,
       Mini Programs, contact cards, and forwarded history cards.
    3. Resolve concrete `"file"` vs `"image"` type (never rejecting an image merely because
       `Add Sticker` appears alongside `Save as…`).
    """
    resolve_pt = point_resolver or (lambda r: r.center)
    merged_lines = _wx_ax._cluster_and_merge_lines(
        list(boxes), cy_tolerance=6.0, max_gap=24.0
    )
    raw_hits = sum(
        1 for b in boxes if matches_menu_label(b.text, _KNOWN_MENU_LABELS)
    )
    merged_hits = sum(
        1 for b in merged_lines if matches_menu_label(b.text, _KNOWN_MENU_LABELS)
    )
    known_hits = max(raw_hits, merged_hits)
    min_known = 1 if from_overlay_window else 2
    if known_hits < min_known:
        return ContextMenuVerdict(menu_detected=False, accepted=False)

    all_candidates = list(boxes) + [
        ln for ln in merged_lines if all(ln is not b for b in boxes)
    ]

    def _has_label(labels: frozenset[str]) -> bool:
        return any(matches_menu_label(b.text, labels) for b in all_candidates)

    if _has_label(_VIDEO_EXCLUSIVE_LABELS):
        return ContextMenuVerdict(
            menu_detected=True, accepted=False, reject_reason="video"
        )
    if _has_label(_VOICE_EXCLUSIVE_LABELS):
        return ContextMenuVerdict(
            menu_detected=True, accepted=False, reject_reason="voice"
        )
    if _has_label(_UPLOAD_IN_PROGRESS_LABELS):
        return ContextMenuVerdict(
            menu_detected=True, accepted=False, reject_reason="uploading"
        )

    def _find_pt(labels: frozenset[str]) -> tuple[float, float] | None:
        hit = next(
            (b for b in all_candidates if matches_menu_label(b.text, labels)),
            None,
        )
        return resolve_pt(hit.rect) if hit is not None else None

    copy_pt = _find_pt(_COPY_MENU_LABELS)
    save_as_pt = _find_pt(_SAVE_AS_MENU_LABELS)
    download_to_pt = _find_pt(_DOWNLOAD_TO_MENU_LABELS)
    download_pt = _find_pt(_DOWNLOAD_TRIGGER_LABELS)
    pause_dl_pt = _find_pt(_PAUSE_DOWNLOAD_LABELS)

    if download_pt is None:
        cont_pt = _find_pt(_CONTINUE_AMBIGUOUS_LABELS)
        if cont_pt is not None and (download_to_pt is not None or stage1_type == "file"):
            download_pt = cont_pt

    has_downloadable = any(
        pt is not None
        for pt in (save_as_pt, download_to_pt, download_pt, pause_dl_pt)
    )
    if not has_downloadable:
        return ContextMenuVerdict(
            menu_detected=True,
            accepted=False,
            reject_reason="not_downloadable",
        )

    has_file_dl = any(
        pt is not None for pt in (download_to_pt, download_pt, pause_dl_pt)
    )
    has_file_open = _has_label(_FILE_OPEN_EXCLUSIVE_LABELS)
    has_true_image_exclusive = _has_label(_TRUE_IMAGE_EXCLUSIVE_LABELS)
    has_edit_label = _has_label(_EDIT_MENU_LABELS)
    has_open_with = _has_label(_FILE_OPEN_WITH_ONLY_LABELS)

    if has_file_dl or has_file_open:
        resolved_type: ResolvedMediaType = "file"
    elif has_true_image_exclusive:
        resolved_type = "image"
    elif has_open_with:
        resolved_type = "file"
    elif has_edit_label:
        resolved_type = "image"
    else:
        resolved_type = stage1_type

    return ContextMenuVerdict(
        menu_detected=True,
        accepted=True,
        resolved_type=resolved_type,
        copy_point=copy_pt,
        save_as_point=save_as_pt,
        download_to_point=download_to_pt,
        download_point=download_pt,
        pause_download_point=pause_dl_pt,
    )


def _resolve_media_host_window(
    pid: int, host_window_id: int | None = None
) -> dict[str, Any]:
    if host_window_id is None:
        return find_main_wechat_window(pid)
    for w in list_wechat_windows(pid):
        if w["window_id"] == host_window_id:
            return w
    raise MediaDownloadError(
        "media_extract_failed",
        "Target WeChat Chat History window closed unexpectedly during media extraction.",
        extra={"stage": "popup_closed"},
    )


def _capture_media_context_menu(
    pid: int,
    pre_overlay_ids: set[int],
    click_sx: float,
    click_sy: float,
    stage1_type: ResolvedMediaType,
    *,
    timeout: float = 1.1,
    host_window_id: int | None = None,
) -> ContextMenuVerdict:
    """Poll for WeChat's right-click context menu and classify its media actions."""
    deadline = time.monotonic() + timeout
    max_polls = max(2, int(timeout / 0.10) + 2)
    last_negative_crop_sig: bytes | None = None
    pending_reject: ContextMenuVerdict | None = None

    for _ in range(max_polls):
        overlays = list_wechat_overlay_windows(
            pid,
            min_width=60.0,
            min_height=28.0,
            include_aux_layer0=True,
            exclude_window_ids=pre_overlay_ids,
        )
        near_overlays: list[tuple[float, dict[str, Any]]] = []
        for ov in overlays:
            b: Rect = ov["bounds"]
            dx = max(0.0, b.x - click_sx, click_sx - b.right)
            dy = max(0.0, b.y - click_sy, click_sy - b.bottom)
            dist = (dx * dx + dy * dy) ** 0.5
            if dist <= 130.0 and b.width <= 360.0 and b.height <= 600.0:
                near_overlays.append((dist, ov))
        near_overlays.sort(key=lambda pair: pair[0])

        for _, ov in near_overlays:
            ov_snap = capture_window(ov)
            ov_boxes = ocr_region(ov_snap)
            verdict = classify_media_context_menu(
                ov_boxes,
                from_overlay_window=True,
                stage1_type=stage1_type,
                point_resolver=ov_snap.rect_to_screen_center,
            )
            if verdict.menu_detected:
                if verdict.accepted:
                    return verdict
                if pending_reject is not None or time.monotonic() >= deadline:
                    return verdict
                pending_reject = verdict
                break

        if pending_reject is not None:
            time.sleep(0.08)
            continue

        host_win = _resolve_media_host_window(pid, host_window_id)
        main_snap = capture_window(host_win)
        local_x = click_sx - main_snap.bounds.x
        local_y = click_sy - main_snap.bounds.y
        crop_region = Rect(
            local_x - 170.0, local_y - 240.0, 340.0, 480.0
        ).clamp(main_snap.bounds.width, main_snap.bounds.height)
        if crop_region.width >= 60.0 and crop_region.height >= 40.0:
            crop_sig = compute_region_signature(main_snap.image_1x, crop_region)
            if not signatures_match(crop_sig, last_negative_crop_sig):
                crop_boxes = ocr_region(main_snap, crop_region)
                verdict = classify_media_context_menu(
                    crop_boxes,
                    from_overlay_window=False,
                    stage1_type=stage1_type,
                    point_resolver=main_snap.rect_to_screen_center,
                )
                if verdict.menu_detected:
                    return verdict
                last_negative_crop_sig = crop_sig

        if time.monotonic() >= deadline:
            break
        time.sleep(0.10)

    return pending_reject or ContextMenuVerdict(menu_detected=False, accepted=False)


def _open_candidate_context_menu(
    pid: int,
    snapshot: WindowSnapshot,
    message_area: Rect,
    cand: MediaCandidate,
    pre_overlay_ids: set[int],
    *,
    host_window_id: int | None = None,
) -> ContextMenuVerdict:
    """Right-click `cand` (with 1 secondary-point retry if no menu appears) and classify it."""
    for secondary in (False, True):
        lx, ly = compute_media_right_click_point(
            cand, message_area, secondary=secondary
        )
        sx, sy = snapshot.to_screen_point(lx, ly)
        right_click_screen_point(sx, sy)
        time.sleep(0.16)
        verdict = _capture_media_context_menu(
            pid,
            pre_overlay_ids,
            sx,
            sy,
            cand.inferred_type,
            timeout=1.05,
            host_window_id=host_window_id,
        )
        if verdict.menu_detected:
            return verdict
    return ContextMenuVerdict(menu_detected=False, accepted=False)


def _extract_pasteboard_file_urls(pb: Any) -> list[Any]:
    """Read file `NSURL` objects (or path strings from test doubles) off `pb`."""
    read_fn = getattr(pb, "readObjectsForClasses_options_", None)
    if callable(read_fn):
        opts = {AppKit.NSPasteboardURLReadingFileURLsOnlyKey: True}
        urls = read_fn([AppKit.NSURL], opts)
        if urls:
            return list(urls)
    plist_fn = getattr(pb, "propertyListForType_", None)
    if callable(plist_fn):
        names = plist_fn("NSFilenamesPboardType")
        if isinstance(names, (list, tuple)):
            return [
                AppKit.NSURL.fileURLWithPath_isDirectory_(str(p), False)
                for p in names
                if p
            ]
    return []


def _try_extract_via_copy(
    copy_pt: tuple[float, float],
    *,
    resolved_type: ResolvedMediaType,
    bubble_rect: Rect,
    output_dir: Path,
    pasteboard: Any | None = None,
) -> _ExtractedRawFile | None:
    """
    Attempt fast zero-dialog extraction via context-menu `Copy` inside a transient
    `preserve_general_pasteboard()` block:
    1. Security-scoped `NSURL` file copy (preserving original bytes, filename, and GIF frames).
    2. Seamless `PermissionError` / `EPERM` fallback to clipboard `PNG`/`JPEG`/`HEIC`/`TIFF`
       bitmap bytes for non-GIF images, or returning `None` to trigger `Save as…` for files/GIFs.
    """
    with preserve_general_pasteboard(pb=pasteboard) as pb:
        pb.clearContents()
        cc0 = pb.changeCount()
        click_screen_point(copy_pt[0], copy_pt[1])
        changed = poll_until(
            lambda: True if pb.changeCount() != cc0 else None,
            timeout=0.90,
            interval=0.05,
            sleep_first=True,
        )
        if not changed:
            return None

        url_ext = ""
        fallback_url_name: str | None = None
        for url in _extract_pasteboard_file_urls(pb):
            path_fn = getattr(url, "path", None)
            raw_path = str(path_fn() if callable(path_fn) else url)
            if not raw_path:
                continue
            src_path = Path(raw_path)
            url_ext = src_path.suffix.lower()
            if resolved_type == "image":
                if _THUMB_STEM_RE.search(src_path.stem) or url_ext in (
                    ".pic_thum",
                    ".thumb",
                ):
                    logger.debug(
                        "Skipping thumbnail NSURL %s on Copy; falling back to Save as",
                        src_path.name,
                    )
                    return None
                if url_ext in _VIDEO_FILE_EXTS:
                    logger.debug("Skipping video NSURL %s for image request", src_path.name)
                    return None
            if fallback_url_name is None and src_path.name:
                fallback_url_name = src_path.name

            start_fn = getattr(url, "startAccessingSecurityScopedResource", None)
            stop_fn = getattr(url, "stopAccessingSecurityScopedResource", None)
            scoped = bool(start_fn()) if callable(start_fn) else False
            tmp_dest = output_dir / f".wechat_mcp_copy_{os.getpid()}_{time.time_ns()}.tmp"
            try:
                st = src_path.stat()
                if st.st_size <= 0:
                    continue
                shutil.copyfile(src_path, tmp_dest)
                return _ExtractedRawFile(
                    temp_path=tmp_dest,
                    source_filename=src_path.name,
                    from_raw_clipboard_bitmap=False,
                    extraction_method="clipboard_file_url",
                )
            except (PermissionError, OSError) as exc:
                tmp_dest.unlink(missing_ok=True)
                logger.debug(
                    "Direct NSURL read failed for %s (%s); checking pasteboard fallback",
                    src_path,
                    exc,
                )
            finally:
                if scoped and callable(stop_fn):
                    try:
                        stop_fn()
                    except Exception:  # noqa: BLE001
                        pass

        if resolved_type != "image" or url_ext == ".gif":
            return None

        bitmap_types = (
            "public.png",
            "com.compuserve.gif",
            "public.jpeg",
            "public.heic",
            "public.tiff",
            str(AppKit.NSPasteboardTypePNG),
            str(AppKit.NSPasteboardTypeTIFF),
        )
        seen_types: set[str] = set()
        for btype in bitmap_types:
            if btype in seen_types:
                continue
            seen_types.add(btype)
            ns_data = pb.dataForType_(btype)
            if ns_data is None:
                continue
            raw_bytes = bytes(ns_data)
            if not raw_bytes:
                continue
            try:
                with Image.open(io.BytesIO(raw_bytes)) as im:
                    w, h = im.size
                    fmt = (im.format or "").upper()
            except Exception:  # noqa: BLE001
                continue

            if min(w, h) < 32:
                continue
            if max(w, h) < 200 and max(bubble_rect.width, bubble_rect.height) >= 180.0:
                logger.debug(
                    "Pasteboard bitmap (%dx%d) looks like an unloaded thumbnail; falling back to Save as",
                    w,
                    h,
                )
                return None

            tmp_dest = output_dir / f".wechat_mcp_bmp_{os.getpid()}_{time.time_ns()}.tmp"
            tmp_dest.write_bytes(raw_bytes)
            return _ExtractedRawFile(
                temp_path=tmp_dest,
                source_filename=fallback_url_name,
                from_raw_clipboard_bitmap=(fmt == "TIFF" or "tiff" in btype.lower()),
                extraction_method=f"clipboard_bitmap:{btype}",
            )

    return None


def _inspect_and_handle_media_modals(
    pid: int,
    pre_window_ids: set[int],
) -> str | None:
    """
    Check newly opened auxiliary/overlay WeChat dialogs for expired-file alerts,
    'Download first' alerts, 'Already saved -> Resume download' prompts, security-risk
    blocks, or download-failed alerts.

    Returns one of `"expired"`, `"download_first"`, `"resumed_again"`, `"security_blocked"`,
    `"download_failed"`, or `None`.
    """
    dialogs: list[dict[str, Any]] = []
    for win in list_wechat_windows(pid):
        if win["window_id"] in pre_window_ids:
            continue
        b: Rect = win["bounds"]
        if 160.0 <= b.width <= 480.0 and 90.0 <= b.height <= 320.0:
            dialogs.append(win)
    for ov in list_wechat_overlay_windows(
        pid,
        min_width=160.0,
        min_height=90.0,
        include_aux_layer0=False,
        exclude_window_ids=pre_window_ids,
    ):
        b = ov["bounds"]
        if b.width <= 480.0 and b.height <= 320.0:
            dialogs.append(ov)

    for dlg in dialogs:
        snap = capture_window(dlg)
        boxes = ocr_region(snap)
        if not boxes:
            continue

        def _click_button(labels: frozenset[str], fallback_esc: bool = True) -> None:
            btns = [b for b in boxes if matches_menu_label(b.text, labels)]
            with target_window_context(pid, int(dlg["window_id"])):
                if btns:
                    target = max(btns, key=lambda b: b.rect.y)
                    click_screen_point(*snap.rect_to_screen_center(target.rect))
                    time.sleep(0.22)
                elif fallback_esc:
                    press_escape()
                    time.sleep(0.18)

        if find_box_matching_phrases(boxes, _SECURITY_RISK_MODAL_PHRASES) is not None:
            _click_button(_MODAL_CANCEL_LABELS)
            return "security_blocked"

        if find_box_matching_phrases(boxes, _EXPIRED_MODAL_PHRASES) is not None:
            _click_button(_MODAL_DISMISS_LABELS)
            return "expired"

        if find_box_matching_phrases(boxes, _ALREADY_SAVED_MODAL_PHRASES) is not None:
            _click_button(_MODAL_RESUME_DOWNLOAD_LABELS, fallback_esc=False)
            return "resumed_again"

        if find_box_matching_phrases(boxes, _DOWNLOAD_FIRST_MODAL_PHRASES) is not None:
            _click_button(_MODAL_DISMISS_LABELS)
            return "download_first"

        if find_box_matching_phrases(boxes, _DOWNLOAD_FAILED_MODAL_PHRASES) is not None:
            _click_button(_MODAL_DISMISS_LABELS)
            return "download_failed"

    return None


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


def _find_save_panel_ax(ax_app: Any) -> Any | None:
    """Locate macOS AppKit `NSSavePanel` (`id='save-panel'`, or non-open dialog with OK+Cancel)."""
    direct = _find_ax_by_identifier(ax_app, "save-panel", max_depth=7)
    if direct is not None:
        return direct

    def _walk_fallback(node: Any, depth: int) -> Any | None:
        if node is None or depth < 0:
            return None
        ident = ax_get(node, kAXIdentifierAttribute)
        if ident == "open-panel":
            return None
        role = ax_get(node, kAXRoleAttribute)
        if role in ("AXSheet", "AXWindow", "AXDialog"):
            has_save_field = (
                _find_ax_by_identifier(node, "saveAsNameTextField", max_depth=5)
                is not None
            )
            if has_save_field and _find_ax_by_identifier(node, "OKButton", max_depth=5) is not None:
                return node
        for ch in ax_get(node, kAXChildrenAttribute) or []:
            found = _walk_fallback(ch, depth - 1)
            if found is not None:
                return found
        return None

    return _walk_fallback(ax_app, 5)


def _close_save_panel_if_present() -> None:
    try:
        ax_app = get_wechat_ax_app()
        panel = _find_save_panel_ax(ax_app)
        if panel is None:
            return
        goto_win = _find_ax_by_identifier(panel, "GoToWindow") or _find_ax_by_identifier(
            ax_app, "GoToWindow"
        )
        if goto_win is not None:
            press_escape()
            time.sleep(0.18)
        cancel_btn = _find_ax_by_identifier(panel, "CancelButton")
        if cancel_btn is not None:
            AXUIElementPerformAction(cancel_btn, kAXPressAction)
        else:
            press_escape()
        time.sleep(0.24)
    except Exception:  # noqa: BLE001
        pass


def _create_save_staging_dir(staging_root: Path | None = None) -> Path:
    root = staging_root or (Path.home() / DEFAULT_STAGING_SUBDIR)
    root.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for child in root.iterdir():
        try:
            if child.is_dir() and child.name.startswith("dl_"):
                if now - child.stat().st_mtime > 3600.0:
                    shutil.rmtree(child, ignore_errors=True)
        except OSError:
            pass
    stage_dir = root / f"dl_{time.time_ns()}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    return stage_dir


def _drive_save_panel_to_staging_dir(
    pid: int,
    trigger_pt: tuple[float, float],
    stage_dir: Path,
    pre_window_ids: set[int],
    *,
    is_cloud_download: bool,
    output_dir: Path,
) -> _ExtractedRawFile:
    """
    Click `Save as…` / `Download to...`, handle pre-panel modals, navigate macOS
    `NSSavePanel` into empty `stage_dir` via `Cmd+Shift+G` without modifying
    `saveAsNameTextField`, wait for file write stability, and move to a temp file
    in `output_dir`.
    """
    with require_foreground_session(
        pid,
        reason="macos_save_panel",
        allow_hid_input=False,
    ):
        click_screen_point(trigger_pt[0], trigger_pt[1])
        ax_app: Any | None = None

        def _probe_save_panel() -> Any | str | None:
            nonlocal ax_app
            modal_state = _inspect_and_handle_media_modals(pid, pre_window_ids)
            if modal_state in ("expired", "security_blocked", "download_failed"):
                return modal_state
            try:
                if ax_app is None:
                    ax_app = get_wechat_ax_app()
                return _find_save_panel_ax(ax_app)
            except Exception:  # noqa: BLE001
                ax_app = None
                return None

        panel_or_err = poll_until(
            _probe_save_panel, timeout=3.8, interval=0.12, sleep_first=True
        )
        if panel_or_err == "expired":
            raise MediaDownloadError(
                "media_expired",
                "Target media has expired or been cleared in WeChat and cannot be downloaded.",
            )
        if panel_or_err == "security_blocked":
            raise MediaDownloadError(
                "media_extract_failed",
                "WeChat blocked saving this file due to a file-type security warning.",
                extra={"stage": "save_panel"},
            )
        if panel_or_err == "download_failed":
            raise MediaDownloadError(
                "media_extract_failed",
                "WeChat reported that downloading this media failed.",
                extra={"stage": "download"},
            )
        if panel_or_err is None:
            raise MediaDownloadError(
                "media_extract_failed",
                "Timed out waiting for macOS Save panel after clicking Save as / Download to.",
                extra={"stage": "save_panel"},
            )

        save_panel = panel_or_err
        panel_completed = False
        with require_foreground_session(
            pid,
            reason="macos_save_panel",
            allow_hid_input=True,
        ):
            try:
                if ax_app is None:
                    ax_app = get_wechat_ax_app()

                goto_win = _find_ax_by_identifier(
                    save_panel, "GoToWindow"
                ) or _find_ax_by_identifier(ax_app, "GoToWindow")
                if goto_win is None:
                    send_key_with_modifiers(
                        KEY_G,
                        Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskShift,
                    )
                    goto_win = poll_until(
                        lambda: _find_ax_by_identifier(save_panel, "GoToWindow")
                        or _find_ax_by_identifier(ax_app, "GoToWindow"),
                        timeout=1.8,
                        interval=0.10,
                        sleep_first=True,
                    )
                if goto_win is None:
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "Could not open 'Go to Folder' sheet inside macOS Save panel.",
                        extra={"stage": "save_panel"},
                    )

                path_tf = _find_ax_by_identifier(goto_win, "PathTextField")
                if path_tf is None:
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "Could not locate PathTextField inside Save panel 'Go to Folder' sheet.",
                        extra={"stage": "save_panel"},
                    )

                tf_pos = axvalue_to_point(ax_get(path_tf, kAXPositionAttribute))
                tf_sz = axvalue_to_size(ax_get(path_tf, kAXSizeAttribute))
                target_stage_str = str(stage_dir)
                ax_set_ok = False
                try:
                    focus_err = AXUIElementSetAttributeValue(
                        path_tf, kAXFocusedAttribute, True
                    )
                    set_err = AXUIElementSetAttributeValue(
                        path_tf, kAXValueAttribute, target_stage_str
                    )
                    if set_err == 0 and (
                        focus_err == 0 or bool(ax_get(path_tf, kAXFocusedAttribute))
                    ):
                        ax_set_ok = (
                            ax_get(path_tf, kAXFocusedAttribute) is not False
                            and str(ax_get(path_tf, kAXValueAttribute) or "").strip()
                            == target_stage_str
                        )
                except Exception:  # noqa: BLE001
                    ax_set_ok = False

                def _is_goto_closed() -> bool | None:
                    return (
                        True
                        if (
                            _find_ax_by_identifier(save_panel, "GoToWindow") is None
                            and _find_ax_by_identifier(ax_app, "GoToWindow") is None
                        )
                        else None
                    )

                goto_closed: bool | None = None
                if ax_set_ok:
                    time.sleep(0.08)
                    send_key_with_modifiers(KEY_RETURN, 0)
                    goto_closed = poll_until(
                        _is_goto_closed,
                        timeout=0.85,
                        interval=0.10,
                        sleep_first=True,
                    )

                if not goto_closed:
                    if tf_pos is not None and tf_sz is not None:
                        click_screen_point(
                            tf_pos[0] + tf_sz[0] * 0.5, tf_pos[1] + tf_sz[1] * 0.5
                        )
                        time.sleep(0.10)
                    paste_text(target_stage_str, select_all=True)
                    time.sleep(0.35)
                    send_key_with_modifiers(KEY_RETURN, 0)
                    goto_closed = poll_until(
                        _is_goto_closed,
                        timeout=0.85,
                        interval=0.10,
                        sleep_first=True,
                    )
                    if not goto_closed:
                        # Dismiss macOS path autocomplete suggestion dropdown and confirm directory navigation.
                        send_key_with_modifiers(KEY_RETURN, 0)
                        goto_closed = poll_until(
                            _is_goto_closed,
                            timeout=1.6,
                            interval=0.10,
                            sleep_first=True,
                        )
                if not goto_closed:
                    raise MediaDownloadError(
                        "media_extract_failed",
                        f"Save panel 'Go to Folder' sheet did not navigate to {stage_dir}",
                        extra={"stage": "save_panel"},
                    )
                time.sleep(0.20)

                ok_btn = _find_ax_by_identifier(save_panel, "OKButton")
                if ok_btn is None or ax_get(ok_btn, kAXEnabledAttribute) is False:
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "Save panel 'Save' (OKButton) is missing or disabled.",
                        extra={"stage": "save_panel"},
                    )
                err = AXUIElementPerformAction(ok_btn, kAXPressAction)
                if err != 0:
                    send_key_with_modifiers(KEY_RETURN, 0)

                closed = poll_until(
                    lambda: True if _find_save_panel_ax(ax_app) is None else None,
                    timeout=2.4,
                    interval=0.12,
                    sleep_first=True,
                )
                if not closed:
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "Save panel remained open after pressing Save.",
                        extra={"stage": "save_panel"},
                    )
                panel_completed = True
            finally:
                if not panel_completed:
                    _close_save_panel_if_present()

    wait_timeout = 30.0 if is_cloud_download else 6.0
    required_stable_checks = 3 if is_cloud_download else 2
    deadline = time.monotonic() + wait_timeout
    last_stat: tuple[Path, int, int] | None = None
    stable_checks = 0
    saw_partial = False

    while True:
        modal_state = _inspect_and_handle_media_modals(pid, pre_window_ids)
        if modal_state == "expired":
            raise MediaDownloadError(
                "media_expired",
                "Target media has expired or been cleared in WeChat.",
            )
        if modal_state == "download_failed":
            raise MediaDownloadError(
                "media_extract_failed",
                "WeChat failed to download the media file.",
                extra={"stage": "download"},
            )
        if modal_state == "security_blocked":
            raise MediaDownloadError(
                "media_extract_failed",
                "WeChat blocked saving this file due to a security warning.",
                extra={"stage": "save_panel"},
            )

        ready_files: list[tuple[Path, int, int]] = []
        has_active_temp = False
        for entry in stage_dir.iterdir():
            if entry.name == ".DS_Store" or entry.name.startswith("._") or not entry.is_file():
                continue
            if entry.suffix.lower() in _TEMP_DOWNLOAD_EXTS:
                saw_partial = True
                has_active_temp = True
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            if st.st_size > 0:
                ready_files.append((entry, int(st.st_size), int(st.st_mtime_ns)))
            else:
                saw_partial = True
                has_active_temp = True

        if ready_files and not has_active_temp:
            ready_files.sort(key=lambda item: item[2], reverse=True)
            cur = ready_files[0]
            if (
                last_stat is not None
                and cur[0] == last_stat[0]
                and cur[1] == last_stat[1]
                and cur[2] == last_stat[2]
            ):
                stable_checks += 1
            else:
                last_stat = cur
                stable_checks = 1

            if stable_checks >= required_stable_checks:
                staged_path = cur[0]
                tmp_dest = (
                    output_dir
                    / f".wechat_mcp_save_{os.getpid()}_{time.time_ns()}.tmp"
                )
                try:
                    os.replace(staged_path, tmp_dest)
                except OSError:
                    shutil.copyfile(staged_path, tmp_dest)
                return _ExtractedRawFile(
                    temp_path=tmp_dest,
                    source_filename=staged_path.name,
                    from_raw_clipboard_bitmap=False,
                    extraction_method=(
                        "download_to_save_panel"
                        if is_cloud_download
                        else "save_as_panel"
                    ),
                )
        else:
            last_stat = None
            stable_checks = 0

        if time.monotonic() >= deadline:
            break
        time.sleep(0.25)

    if is_cloud_download or saw_partial:
        raise MediaDownloadError(
            "media_download_timeout",
            f"Timed out after {wait_timeout:.0f}s waiting for WeChat to finish downloading media.",
        )
    raise MediaDownloadError(
        "media_extract_failed",
        "WeChat Save panel closed without writing a non-empty file.",
        extra={"stage": "save_panel"},
    )


def _wait_for_in_chat_file_download(
    pid: int,
    cand_rect: Rect,
    pre_window_ids: set[int],
    *,
    timeout: float = 30.0,
    host_window_id: int | None = None,
) -> None:
    """
    Wait up to `timeout` seconds after clicking in-menu `Download` / `Continue` for
    a file card to finish downloading (monitoring card region pixel stabilization and
    error/expired dialogs).
    """
    deadline = time.monotonic() + timeout
    stable_ticks = 0
    last_card_sig: bytes | None = None

    while time.monotonic() < deadline:
        time.sleep(0.60)
        modal_state = _inspect_and_handle_media_modals(pid, pre_window_ids)
        if modal_state == "expired":
            raise MediaDownloadError(
                "media_expired",
                "Target file has expired or been cleared in WeChat.",
            )
        if modal_state == "download_failed":
            raise MediaDownloadError(
                "media_extract_failed",
                "WeChat reported that downloading this file failed.",
                extra={"stage": "download"},
            )

        snap = capture_window(_resolve_media_host_window(pid, host_window_id))
        cur_sig = compute_region_signature(
            snap.image_1x, cand_rect, grid_size=(32, 16), insets=(2, 2, 2, 2)
        )
        if signatures_match(cur_sig, last_card_sig, max_mean_diff=0.5, max_channel_diff=8):
            stable_ticks += 1
            if stable_ticks >= 3:
                return
        else:
            stable_ticks = 0
            last_card_sig = cur_sig


def _extract_accepted_candidate(
    pid: int,
    snapshot: WindowSnapshot,
    message_area: Rect,
    cand: MediaCandidate,
    verdict: ContextMenuVerdict,
    *,
    output_dir: Path,
    pre_overlay_ids: set[int],
    pre_window_ids: set[int],
    staging_root: Path | None = None,
    pasteboard: Any | None = None,
    host_window_id: int | None = None,
) -> tuple[_ExtractedRawFile, Path | None]:
    """
    Extract bytes from an accepted candidate whose context menu is currently open,
    returning `(extracted_raw_file, created_stage_dir_or_none)`.
    """
    assert verdict.resolved_type is not None
    resolved_type = verdict.resolved_type
    cur_verdict = verdict
    stage_dir: Path | None = None

    # Channel A: fast zero-dialog clipboard Copy when available.
    if cur_verdict.copy_point is not None:
        copied = _try_extract_via_copy(
            cur_verdict.copy_point,
            resolved_type=resolved_type,
            bubble_rect=cand.bubble_rect,
            output_dir=output_dir,
            pasteboard=pasteboard,
        )
        if copied is not None:
            return (copied, None)

        modal_state = _inspect_and_handle_media_modals(pid, pre_window_ids)
        if modal_state == "expired":
            raise MediaDownloadError(
                "media_expired",
                "Target media has expired or been cleared in WeChat.",
            )
        if modal_state == "download_failed":
            raise MediaDownloadError(
                "media_extract_failed",
                "WeChat failed to download the media file.",
                extra={"stage": "download"},
            )

        # Re-open context menu for Channel B Save as / Download to fallback.
        snap_now = capture_window(_resolve_media_host_window(pid, host_window_id))
        cur_verdict = _open_candidate_context_menu(
            pid,
            snap_now,
            message_area,
            cand,
            pre_overlay_ids,
            host_window_id=host_window_id,
        )
        if not cur_verdict.menu_detected:
            raise MediaDownloadError(
                "media_extract_failed",
                "Could not re-open context menu for Save as fallback.",
                extra={"stage": "context_menu"},
            )

    # Channel B2 (preferred over NSSavePanel for undownloaded/in-progress cloud files):
    # trigger in-chat Download in the background, poll completion, and extract via Copy -> public.file-url.
    save_or_dl_pt = cur_verdict.save_as_point or cur_verdict.download_to_point
    is_cloud_dl = (
        cur_verdict.save_as_point is None
        and cur_verdict.download_to_point is not None
    )

    if cur_verdict.save_as_point is None and (
        cur_verdict.download_point is not None
        or cur_verdict.pause_download_point is not None
    ):
        if cur_verdict.download_point is not None:
            click_screen_point(*cur_verdict.download_point)
        else:
            press_escape()
        # The context menu is now dismissed; clear stale menu points until re-opened.
        save_or_dl_pt = None
        is_cloud_dl = False

        dl_deadline = time.monotonic() + 30.0
        while True:
            remaining = dl_deadline - time.monotonic()
            if remaining <= 0.0:
                break
            _wait_for_in_chat_file_download(
                pid,
                cand.bubble_rect,
                pre_window_ids,
                timeout=min(3.2, max(0.65, remaining)),
                host_window_id=host_window_id,
            )
            snap_after = capture_window(_resolve_media_host_window(pid, host_window_id))
            cur_verdict = _open_candidate_context_menu(
                pid,
                snap_after,
                message_area,
                cand,
                pre_overlay_ids,
                host_window_id=host_window_id,
            )
            if not cur_verdict.menu_detected:
                raise MediaDownloadError(
                    "media_extract_failed",
                    "Could not open context menu while waiting for file download.",
                    extra={"stage": "context_menu"},
                )
            if cur_verdict.copy_point is not None:
                copied_after = _try_extract_via_copy(
                    cur_verdict.copy_point,
                    resolved_type=resolved_type,
                    bubble_rect=cand.bubble_rect,
                    output_dir=output_dir,
                    pasteboard=pasteboard,
                )
                if copied_after is not None:
                    return (copied_after, None)

                modal_after = _inspect_and_handle_media_modals(pid, pre_window_ids)
                if modal_after == "expired":
                    raise MediaDownloadError(
                        "media_expired",
                        "Target media has expired or been cleared in WeChat.",
                    )
                if modal_after == "download_failed":
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "WeChat failed to download the media file.",
                        extra={"stage": "download"},
                    )

                snap_after = capture_window(_resolve_media_host_window(pid, host_window_id))
                cur_verdict = _open_candidate_context_menu(
                    pid,
                    snap_after,
                    message_area,
                    cand,
                    pre_overlay_ids,
                    host_window_id=host_window_id,
                )
                if not cur_verdict.menu_detected:
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "Could not re-open context menu after Copy fallback during file download.",
                        extra={"stage": "context_menu"},
                    )

            if cur_verdict.save_as_point is not None:
                save_or_dl_pt = cur_verdict.save_as_point
                is_cloud_dl = False
                break

            save_or_dl_pt = cur_verdict.save_as_point or cur_verdict.download_to_point
            is_cloud_dl = (
                cur_verdict.save_as_point is None
                and cur_verdict.download_to_point is not None
            )

            if time.monotonic() >= dl_deadline:
                if save_or_dl_pt is None:
                    press_escape()
                break
            if cur_verdict.download_point is not None:
                click_screen_point(*cur_verdict.download_point)
                save_or_dl_pt = None
                is_cloud_dl = False
            elif cur_verdict.pause_download_point is not None:
                press_escape()
                save_or_dl_pt = None
                is_cloud_dl = False
            else:
                if save_or_dl_pt is not None:
                    break
                press_escape()
                save_or_dl_pt = None
                is_cloud_dl = False

        if save_or_dl_pt is None:
            raise MediaDownloadError(
                "media_download_timeout",
                "File download did not reach a saveable state within 30 seconds.",
            )
    elif save_or_dl_pt is None:
        press_escape()
        raise MediaDownloadError(
            "media_extract_failed",
            "Context menu did not expose Save as or Download actions.",
            extra={"stage": "context_menu"},
        )

    stage_dir = _create_save_staging_dir(staging_root)
    try:
        extracted = _drive_save_panel_to_staging_dir(
            pid,
            save_or_dl_pt,
            stage_dir,
            pre_window_ids,
            is_cloud_download=is_cloud_dl,
            output_dir=output_dir,
        )
        return (extracted, None)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


@dataclass
class _SeenMediaEntry:
    sender: SenderLabel
    norm_txt: str
    y_top: float
    y_bot: float
    width: float
    full_sig: bytes
    top_clipped: bool
    bot_clipped: bool
    crop_rgb: Image.Image


def _bubble_visual_sig(image_1x: Image.Image, rect: Rect) -> bytes:
    return compute_region_signature(
        image_1x,
        rect,
        grid_size=(16, 16),
        insets=(4, 4, 4, 4),
    )


def _make_seen_media_entry(
    image_1x: Image.Image, message_area: Rect, cand: MediaCandidate
) -> _SeenMediaEntry:
    w, h = image_1x.size
    clamped = cand.bubble_rect.clamp(float(w), float(h))
    x0 = max(0, int(clamped.x))
    y0 = max(0, int(clamped.y))
    x1 = min(w, max(x0 + 1, int(clamped.right)))
    y1 = min(h, max(y0 + 1, int(clamped.bottom)))
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    crop = rgb.crop((x0, y0, x1, y1))
    return _SeenMediaEntry(
        sender=cand.sender,
        norm_txt=" ".join((cand.matched_text or "").split()).casefold(),
        y_top=cand.bubble_rect.y,
        y_bot=cand.bubble_rect.bottom,
        width=cand.bubble_rect.width,
        full_sig=_bubble_visual_sig(rgb, cand.bubble_rect),
        top_clipped=(cand.bubble_rect.y <= message_area.y + 6.0),
        bot_clipped=(cand.bubble_rect.bottom >= message_area.bottom - 6.0),
        crop_rgb=crop,
    )


def _overlap_crops_visually_match(
    cand_entry: _SeenMediaEntry,
    seen_entry: _SeenMediaEntry,
) -> bool:
    """
    Compare the shared unclipped vertical overlap strip between `cand_entry` and
    `seen_entry` at 1:1 scale: anchoring directly on their shared physical unclipped
    top or bottom edge when available (zero `shift_dy` estimation sensitivity), and
    falling back to symmetric bidirectional jitter when clipped on opposite edges.
    """
    cand_w, cand_h = cand_entry.crop_rgb.size
    seen_w, seen_h = seen_entry.crop_rgb.size
    common_w = min(cand_w, seen_w)
    common_h = min(cand_h, seen_h)
    if common_w < 20 or common_h < 28:
        return False

    if not cand_entry.top_clipped and not seen_entry.top_clipped:
        rect_top = Rect(0.0, 0.0, float(common_w), float(common_h))
        sig_a = compute_region_signature(
            cand_entry.crop_rgb, rect_top, grid_size=(16, 16), insets=(4, 3, 4, 3)
        )
        sig_b = compute_region_signature(
            seen_entry.crop_rgb, rect_top, grid_size=(16, 16), insets=(4, 3, 4, 3)
        )
        if signatures_match(sig_a, sig_b, max_mean_diff=8.0, max_channel_diff=64):
            return True

    if not cand_entry.bot_clipped and not seen_entry.bot_clipped:
        rect_a_bot = Rect(
            0.0, float(cand_h - common_h), float(common_w), float(common_h)
        )
        rect_b_bot = Rect(
            0.0, float(seen_h - common_h), float(common_w), float(common_h)
        )
        sig_a = compute_region_signature(
            cand_entry.crop_rgb, rect_a_bot, grid_size=(16, 16), insets=(4, 3, 4, 3)
        )
        sig_b = compute_region_signature(
            seen_entry.crop_rgb, rect_b_bot, grid_size=(16, 16), insets=(4, 3, 4, 3)
        )
        if signatures_match(sig_a, sig_b, max_mean_diff=8.0, max_channel_diff=64):
            return True

    ov_y0 = max(cand_entry.y_top, seen_entry.y_top)
    ov_y1 = min(cand_entry.y_bot, seen_entry.y_bot)
    ov_h = ov_y1 - ov_y0
    if ov_h < 28.0:
        return False

    base_ca_y0 = ov_y0 - cand_entry.y_top
    base_sb_y0 = ov_y0 - seen_entry.y_top
    for jitter in (0.0, -3.0, 3.0, -6.0, 6.0, -10.0, 10.0, -14.0, 14.0):
        ca_y0 = base_ca_y0
        sb_y0 = base_sb_y0 + jitter
        if sb_y0 < 0.0:
            ca_y0 -= sb_y0
            sb_y0 = 0.0
        if ca_y0 < 0.0:
            sb_y0 -= ca_y0
            ca_y0 = 0.0
        span_h = min(ov_h, float(cand_h) - ca_y0, float(seen_h) - sb_y0)
        if span_h < 28.0:
            continue
        rect_a = Rect(0.0, ca_y0, float(common_w), span_h)
        rect_b = Rect(0.0, sb_y0, float(common_w), span_h)
        sig_a = compute_region_signature(
            cand_entry.crop_rgb, rect_a, grid_size=(16, 16), insets=(4, 3, 4, 3)
        )
        sig_b = compute_region_signature(
            seen_entry.crop_rgb, rect_b, grid_size=(16, 16), insets=(4, 3, 4, 3)
        )
        if signatures_match(sig_a, sig_b, max_mean_diff=8.0, max_channel_diff=64):
            return True
    return False


def _same_physical_media_bubble(
    cand_entry: _SeenMediaEntry,
    seen_entry: _SeenMediaEntry,
    message_area: Rect,
    *,
    stationary_frame: bool = False,
) -> bool:
    if (
        seen_entry.sender != cand_entry.sender
        and seen_entry.sender != "UNKNOWN"
        and cand_entry.sender != "UNKNOWN"
    ):
        return False
    if abs(seen_entry.width - cand_entry.width) > 10.0:
        return False

    y_top = cand_entry.y_top
    y_bot = cand_entry.y_bot
    s_top = seen_entry.y_top
    s_bot = seen_entry.y_bot
    if (
        stationary_frame
        and abs(y_top - s_top) <= 4.0
        and abs(y_bot - s_bot) <= 4.0
        and abs(seen_entry.width - cand_entry.width) <= 4.0
    ):
        return True

    seen_top_clipped = seen_entry.top_clipped or (s_top <= message_area.y + 6.0)
    seen_bot_clipped = seen_entry.bot_clipped or (s_bot >= message_area.bottom - 6.0)

    overlap_h = min(y_bot, s_bot) - max(y_top, s_top)
    if overlap_h < -18.0:
        return False
    top_aligned = abs(y_top - s_top) <= 26.0
    bot_aligned = abs(y_bot - s_bot) <= 26.0
    both_oppositely_clipped = (
        (seen_top_clipped and cand_entry.bot_clipped)
        or (cand_entry.top_clipped and seen_bot_clipped)
    ) and overlap_h >= 48.0
    if not (top_aligned or bot_aligned or both_oppositely_clipped):
        return False

    norm_txt = cand_entry.norm_txt
    s_txt = seen_entry.norm_txt
    any_clipped = (
        cand_entry.bot_clipped
        or seen_bot_clipped
        or cand_entry.top_clipped
        or seen_top_clipped
    )

    if norm_txt and s_txt:
        if norm_txt == s_txt:
            return True
        if min(len(norm_txt), len(s_txt)) >= 5 and (
            norm_txt in s_txt or s_txt in norm_txt
        ):
            return True
        if (
            min(len(norm_txt), len(s_txt)) >= 8
            and SequenceMatcher(None, norm_txt, s_txt).ratio() >= 0.86
        ):
            return True
        if not any_clipped:
            return False

    if any_clipped and _overlap_crops_visually_match(cand_entry, seen_entry):
        return True

    if not norm_txt and not s_txt:
        return signatures_match(
            cand_entry.full_sig,
            seen_entry.full_sig,
            max_mean_diff=7.5,
            max_channel_diff=60,
        )

    return False


def _nudge_and_relocate_media_candidate(
    pid: int,
    snapshot: WindowSnapshot,
    message_area: Rect,
    cand: MediaCandidate,
    upward_sign: int,
    *,
    query: str | None,
    at_top: bool,
    at_bottom: bool,
) -> tuple[WindowSnapshot, Rect, MediaCandidate, bool, float]:
    """
    Nudge the chat viewport if `cand.bubble_rect` is near the top/bottom edge of
    `message_area`, returning `(new_snapshot, new_message_area, relocated_cand, moved, total_dy)`.
    """
    cur_snap = snapshot
    cur_area = message_area
    cur_cand = cand
    moved = False
    total_dy = 0.0
    downward_sign = -upward_sign

    for _ in range(2):
        nudge_px = compute_bubble_nudge_px(
            cur_cand.bubble_rect,
            cur_area,
            at_top=at_top and not moved,
            at_bottom=at_bottom and not moved,
        )
        if abs(nudge_px) < 4.0:
            break

        prev_prof = compute_row_profile(cur_snap.image_1x, cur_area)
        prev_sig = _message_area_signature(cur_snap.image_1x, cur_area)
        prev_cand_sig = _bubble_visual_sig(cur_snap.image_1x, cur_cand.bubble_rect)
        nudge_units = compute_scroll_lines(abs(nudge_px), min_lines=1, max_lines=24)
        nudge_sign = upward_sign if nudge_px > 0 else downward_sign
        post_scroll(cur_snap.rect_to_screen_center(cur_area), nudge_sign * nudge_units)
        time.sleep(0.22)

        prev_area = cur_area
        next_snap = capture_window(find_main_wechat_window(pid))
        if next_snap.image_1x.size != cur_snap.image_1x.size:
            new_layout = detect_main_window_layout(next_snap.image_1x)
            if new_layout.message_area is not None:
                cur_area = new_layout.message_area

        next_sig = _message_area_signature(next_snap.image_1x, cur_area)
        if signatures_match(next_sig, prev_sig):
            cur_snap = next_snap
            break

        moved = True
        next_prof = compute_row_profile(next_snap.image_1x, cur_area)
        measured_dy = float(
            estimate_vertical_shift(prev_prof, next_prof, max_shift_ratio=0.72)
        )
        est_dy = measured_dy if abs(measured_dy) >= 2.0 else nudge_px
        expected_cy = cur_cand.bubble_rect.center[1] + est_dy
        max_dist = max(48.0, cur_cand.bubble_rect.height * 0.85 + abs(nudge_px) * 0.65)

        reloc_list = locate_visible_media_candidates(
            next_snap, cur_area, query=query
        )
        best: MediaCandidate | None = None
        best_score = float("inf")
        for rc in reloc_list:
            if not candidate_matches_query(rc, query):
                continue
            if (
                cur_cand.sender != "UNKNOWN"
                and rc.sender not in (cur_cand.sender, "UNKNOWN")
            ):
                continue
            dist = abs(rc.bubble_rect.center[1] - expected_cy)
            if dist > max_dist:
                continue
            if not cur_cand.matched_text and not rc.matched_text:
                rc_sig = _bubble_visual_sig(next_snap.image_1x, rc.bubble_rect)
                if not signatures_match(
                    rc_sig, prev_cand_sig, max_mean_diff=10.0, max_channel_diff=72
                ):
                    dist += 40.0
            if dist < best_score:
                best_score = dist
                best = rc

        actual_dy = est_dy
        if abs(measured_dy) < 2.0 and best is not None:
            if (
                cur_cand.bubble_rect.y > prev_area.y + 6.0
                and best.bubble_rect.y > cur_area.y + 6.0
            ):
                actual_dy = best.bubble_rect.y - cur_cand.bubble_rect.y
            elif (
                cur_cand.bubble_rect.bottom < prev_area.bottom - 6.0
                and best.bubble_rect.bottom < cur_area.bottom - 6.0
            ):
                actual_dy = best.bubble_rect.bottom - cur_cand.bubble_rect.bottom
        total_dy += actual_dy

        cur_snap = next_snap
        if best is not None:
            cur_cand = best
        else:
            shifted_y = max(
                cur_area.y + 4.0,
                min(
                    cur_area.bottom - cur_cand.bubble_rect.height - 4.0,
                    cur_cand.bubble_rect.y + actual_dy,
                ),
            )
            cur_cand = MediaCandidate(
                bubble_rect=Rect(
                    cur_cand.bubble_rect.x,
                    shifted_y,
                    cur_cand.bubble_rect.width,
                    cur_cand.bubble_rect.height,
                ),
                sender=cur_cand.sender,
                inferred_type=cur_cand.inferred_type,
                matched_text=cur_cand.matched_text,
                filename_hint=cur_cand.filename_hint,
                line_boxes=cur_cand.line_boxes,
                sender_name=cur_cand.sender_name,
                is_expired_card=cur_cand.is_expired_card,
            )

    return (cur_snap, cur_area, cur_cand, moved, total_dy)


def download_chat_media_from_open_chat(
    resolved_chat: str,
    *,
    output_dir: Path,
    query: str | None = None,
    media_type: MediaTypeFilter = "any",
    sender: SenderLabel | None = None,
    occurrence: int = 1,
    forwarded_query: str | None = None,
    forwarded_occurrence: int | None = None,
    sub_index: int | list[int] | None = None,
    max_size_mb: float = 100.0,
    staging_root: Path | None = None,
    pasteboard: Any | None = None,
) -> dict[str, Any]:
    """
    Scan upward from the bottom of the currently open WeChat chat (or inside a matched
    forwarded `Chat History` card when `forwarded_query` / `forwarded_occurrence` / `sub_index`
    is provided) to locate the `occurrence`-th matching image bubble or file card, verify its
    type via WeChat's right-click context menu, extract it to `output_dir`, and unconditionally
    clean up dialogs/menus/popups/staging and restore the chat viewport to the bottom.
    """
    fwd_mode, cleaned_fq, eff_focc, sub_path = validate_forwarded_addressing_arguments(
        forwarded_query=forwarded_query,
        forwarded_occurrence=forwarded_occurrence,
        sub_index=sub_index,
        error_cls=MediaDownloadError,
    )
    if fwd_mode:
        from .forwarded_media_utils import download_forwarded_media_from_open_chat

        return download_forwarded_media_from_open_chat(
            resolved_chat=resolved_chat,
            output_dir=output_dir,
            query=query,
            media_type=media_type,
            sender=sender,
            occurrence=occurrence,
            forwarded_query=cleaned_fq,
            forwarded_occurrence=eff_focc,
            sub_index_path=sub_path,
            max_size_mb=float(max_size_mb),
            staging_root=staging_root,
            pasteboard=pasteboard,
        )

    pid = activate_wechat()
    pre_overlay_ids = {
        w["window_id"]
        for w in list_wechat_overlay_windows(pid, min_width=40.0, min_height=24.0)
    }
    pre_window_ids = {
        w["window_id"] for w in list_wechat_windows(pid)
    } | pre_overlay_ids

    snapshot, message_area, upward_sign = scroll_to_bottom(pid)
    initial_bottom_sig = _message_area_signature(snapshot.image_1x, message_area)
    step_px = max(18.0, _compute_upward_step_px(message_area))
    max_scrolls = max(8, min(48, int(round(2400.0 / step_px))))

    scrolls = 0
    zero_shift_scrolls = 0
    last_scroll_stationary = False
    viewport_moved = False
    at_top = False
    at_bottom = True
    matched_count = 0
    saw_context_menu_miss = False
    stage_dir: Path | None = None

    seen_physical: list[_SeenMediaEntry] = []

    media_main_ctx = target_window_context(pid, snapshot.window_id)
    media_main_ctx.__enter__()
    try:
        while True:
            check_cancelled()
            can_scroll_more = (not at_top) and (scrolls < max_scrolls)
            report_progress(
                float(scrolls),
                float(max_scrolls),
                f"Scanning chat history for media ({scrolls} screens scrolled)...",
            )
            candidates = locate_visible_media_candidates(
                snapshot,
                message_area,
                query=query,
                drop_top_clipped=False,
                drop_bottom_clipped=viewport_moved,
            )

            skipped_top_clipped = False
            idx_c = len(candidates) - 1
            while idx_c >= 0:
                cand = candidates[idx_c]
                idx_c -= 1

                if (
                    can_scroll_more
                    and cand.bubble_rect.y <= message_area.y + 4.0
                    and cand.bubble_rect.bottom < message_area.bottom - 12.0
                    and cand.bubble_rect.height < message_area.height * 0.78
                ):
                    skipped_top_clipped = True
                    continue

                cand_entry = _make_seen_media_entry(
                    snapshot.image_1x, message_area, cand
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

                if sender is not None and cand.sender != sender:
                    continue
                if not candidate_matches_query(cand, query):
                    continue

                # Avoid unnecessary right-clicks when Stage-1 unambiguously detected a
                # file card while the caller explicitly requested `media_type == "image"`.
                if media_type == "image" and cand.inferred_type == "file":
                    continue

                if (
                    cand.inferred_type == "file"
                    and not cand.is_expired_card
                    and matched_count + 1 == occurrence
                ):
                    check_file_card_size_limit(
                        cand.matched_text,
                        cand.filename_hint,
                        float(max_size_mb),
                    )

                snapshot, message_area, nudged_cand, nudged, nudge_dy = (
                    _nudge_and_relocate_media_candidate(
                        pid,
                        snapshot,
                        message_area,
                        cand,
                        upward_sign,
                        query=query,
                        at_top=at_top,
                        at_bottom=at_bottom,
                    )
                )
                if nudged:
                    last_scroll_stationary = False
                    viewport_moved = True
                    at_bottom = False
                    for prev_entry in seen_physical[:-1]:
                        prev_entry.y_top += nudge_dy
                        prev_entry.y_bot += nudge_dy
                    seen_physical[-1] = _make_seen_media_entry(
                        snapshot.image_1x, message_area, nudged_cand
                    )

                verdict = _open_candidate_context_menu(
                    pid, snapshot, message_area, nudged_cand, pre_overlay_ids
                )
                if not verdict.menu_detected:
                    saw_context_menu_miss = True
                    if nudged:
                        snapshot = capture_window(find_main_wechat_window(pid))
                        candidates = locate_visible_media_candidates(
                            snapshot,
                            message_area,
                            query=query,
                            drop_top_clipped=False,
                            drop_bottom_clipped=viewport_moved,
                        )
                        idx_c = len(candidates) - 1
                    continue

                if not verdict.accepted:
                    press_escape()
                    time.sleep(0.10)
                    if (
                        nudged_cand.is_expired_card
                        and verdict.reject_reason == "not_downloadable"
                        and media_type in ("any", "file")
                    ):
                        matched_count += 1
                        if matched_count == occurrence:
                            raise MediaDownloadError(
                                "media_expired",
                                "Target file card has expired or been cleared in WeChat.",
                            )
                    if nudged:
                        snapshot = capture_window(find_main_wechat_window(pid))
                        candidates = locate_visible_media_candidates(
                            snapshot,
                            message_area,
                            query=query,
                            drop_top_clipped=False,
                            drop_bottom_clipped=viewport_moved,
                        )
                        idx_c = len(candidates) - 1
                    continue

                assert verdict.resolved_type is not None
                if media_type != "any" and verdict.resolved_type != media_type:
                    press_escape()
                    time.sleep(0.10)
                    if nudged:
                        snapshot = capture_window(find_main_wechat_window(pid))
                        candidates = locate_visible_media_candidates(
                            snapshot,
                            message_area,
                            query=query,
                            drop_top_clipped=False,
                            drop_bottom_clipped=viewport_moved,
                        )
                        idx_c = len(candidates) - 1
                    continue

                matched_count += 1
                if matched_count < occurrence:
                    press_escape()
                    time.sleep(0.10)
                    if nudged:
                        snapshot = capture_window(find_main_wechat_window(pid))
                        candidates = locate_visible_media_candidates(
                            snapshot,
                            message_area,
                            query=query,
                            drop_top_clipped=False,
                            drop_bottom_clipped=viewport_moved,
                        )
                        idx_c = len(candidates) - 1
                    continue

                if verdict.resolved_type == "file":
                    menu_proves_undownloaded = verdict.save_as_point is None and (
                        verdict.download_to_point is not None
                        or verdict.download_point is not None
                        or verdict.pause_download_point is not None
                    )
                    try:
                        check_file_card_size_limit(
                            nudged_cand.matched_text,
                            nudged_cand.filename_hint,
                            float(max_size_mb),
                            explicit_status=(
                                "not_downloaded" if menu_proves_undownloaded else None
                            ),
                        )
                    except MediaDownloadError:
                        press_escape()
                        time.sleep(0.08)
                        raise

                extracted, stage_dir = _extract_accepted_candidate(
                    pid,
                    snapshot,
                    message_area,
                    nudged_cand,
                    verdict,
                    output_dir=output_dir,
                    pre_overlay_ids=pre_overlay_ids,
                    pre_window_ids=pre_window_ids,
                    staging_root=staging_root,
                    pasteboard=pasteboard,
                )
                file_meta = finalize_downloaded_media_file(
                    extracted,
                    output_dir=output_dir,
                    resolved_type=verdict.resolved_type,
                )
                logger.info(
                    "Downloaded %s from chat=%r via %s -> %s (%d bytes)",
                    verdict.resolved_type,
                    resolved_chat,
                    extracted.extraction_method,
                    file_meta["saved_path"],
                    file_meta["size_bytes"],
                )

                payload: dict[str, Any] = {
                    "ok": True,
                    "chat_name": resolved_chat,
                    "saved_path": file_meta["saved_path"],
                    "filename": file_meta["filename"],
                    "media_type": file_meta["media_type"],
                    "mime_type": file_meta["mime_type"],
                    "size_bytes": file_meta["size_bytes"],
                    "sender": nudged_cand.sender,
                    "matched_text": nudged_cand.matched_text,
                }
                if nudged_cand.sender == "OTHER" and nudged_cand.sender_name:
                    payload["sender_name"] = nudged_cand.sender_name
                if "width" in file_meta and "height" in file_meta:
                    payload["width"] = file_meta["width"]
                    payload["height"] = file_meta["height"]
                if "original_filename" in file_meta:
                    payload["original_filename"] = file_meta["original_filename"]
                return payload

            if at_top or scrolls >= max_scrolls:
                break

            prev_prof = compute_row_profile(snapshot.image_1x, message_area)
            prev_sig = _message_area_signature(snapshot.image_1x, message_area)
            step_units = _compute_upward_step_units(message_area)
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

            next_prof = compute_row_profile(next_snap.image_1x, message_area)
            shift_dy = estimate_vertical_shift(
                prev_prof, next_prof, max_shift_ratio=0.72
            )
            next_sig = _message_area_signature(next_snap.image_1x, message_area)
            if shift_dy <= 0:
                last_scroll_stationary = True
                snapshot = next_snap
                if signatures_match(next_sig, prev_sig):
                    at_top = True
                    if not skipped_top_clipped:
                        break
                else:
                    viewport_moved = True
                    at_bottom = False
                    zero_shift_scrolls += 1
                    if zero_shift_scrolls >= 2:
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

        if saw_context_menu_miss:
            raise MediaDownloadError(
                "media_extract_failed",
                "Failed to open WeChat right-click context menu on candidate media bubble.",
                extra={"stage": "context_menu"},
            )

        query_desc = f" matching {query!r}" if query is not None else ""
        sender_desc = f" from {sender}" if sender is not None else ""
        raise MediaDownloadError(
            "media_not_found",
            (
                f"Could not find {media_type} media{query_desc}{sender_desc} "
                f"(occurrence={occurrence}) in recent chat history."
            ),
        )
    finally:
        with uninterruptible_cleanup():
            _close_save_panel_if_present()
            try:
                rem_overlays = list_wechat_overlay_windows(
                    pid,
                    min_width=40.0,
                    min_height=24.0,
                    exclude_window_ids=pre_overlay_ids,
                )
                if rem_overlays:
                    press_escape()
                    time.sleep(0.10)
            except Exception:  # noqa: BLE001
                pass

            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)

            if viewport_moved or scrolls > 0:
                try:
                    cur_win = find_main_wechat_window(pid)
                    cur_snap = capture_window(cur_win)
                    cur_ma = message_area
                    if cur_snap.image_1x.size != snapshot.image_1x.size:
                        refreshed = detect_main_window_layout(cur_snap.image_1x)
                        if refreshed.message_area is not None:
                            cur_ma = refreshed.message_area
                    _scroll_down_until_bottom(
                        pid,
                        cur_snap,
                        cur_ma,
                        -upward_sign,
                        max_rounds=max(18, scrolls + 4),
                        min_confirm_rounds=2,
                        target_bottom_sig=initial_bottom_sig,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Best-effort bottom viewport restore failed after media scan: %s",
                        exc,
                    )
            media_main_ctx.__exit__(None, None, None)
            _wx_ax.invalidate_main_window_cache()
