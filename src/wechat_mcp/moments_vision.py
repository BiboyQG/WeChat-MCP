from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher
import re
from typing import Any, Literal

from PIL import Image

from .download_chat_media_utils import _has_center_video_play_badge
from .wechat_accessibility import (
    _EMOJI_CLUSTER_RE,
    _EMOJI_GROUP_RE,
    count_wechat_green_in_rect,
    is_same_chat_name,
    matches_emoji_ocr_chat_title,
)
from .wechat_vision import OCRTextBox, Rect, compute_region_signature

MomentsScope = Literal["timeline", "contact", "self"]
MomentsAction = Literal["like", "unlike", "comment", "reply_comment"]
MomentMediaType = Literal["none", "image", "video", "link"]

_VALID_SCOPES: frozenset[str] = frozenset({"timeline", "contact", "self"})
_VALID_ACTIONS: frozenset[str] = frozenset({"like", "unlike", "comment", "reply_comment"})

_SPONSORED_RE = re.compile(r"^(?:sponsored(?:\s*[v∨⌄▾])?|广告(?:\s*[v∨⌄▾])?)$", re.IGNORECASE)
_FULL_TEXT_LABELS = frozenset({"full text", "show more", "全文", "展开", "展開"})
_COLLAPSE_LABELS = frozenset({"collapse", "show less", "hide", "收起"})
_DETAILS_HEADER_LABELS = frozenset({"details", "详情", "詳情"})
_PINNED_LIST_HEADER_LABELS = frozenset(
    {
        "my pinned posts",
        "pinned posts",
        "pinned moments",
        "我的置顶",
        "我的置頂",
        "置顶的朋友圈",
        "置頂的朋友圈",
    }
)
_LIKE_PILL_LABELS = frozenset({"like", "赞", "讚"})
_CANCEL_LIKE_PILL_LABELS = frozenset({"cancel", "取消"})
_COMMENT_PILL_LABELS = frozenset({"comment", "评论", "評論"})
_SEND_BTN_LABELS = frozenset({"send", "发送", "發送"})
_DELETE_GUARD_LABELS = frozenset({"delete", "删除", "刪除"})
_PIN_LABELS = frozenset({"pin", "pinned", "置顶", "置頂"})

_TIMELINE_TIME_RE = re.compile(
    r"^(?:"
    r"just\s*now|刚刚|剛剛"
    r"|\d+\s*(?:min|minute|hr|hour|day)(?:s|\(s\)|（s）)?\s*ago(?:\b|\s|·|•|・|。|$)"
    r"|\d+\s*(?:分钟|分鐘|小时|小時|天)前"
    r"|yesterday(?:\b|\s|·|•|・|。|$)|昨天(?:\b|\s|·|•|・|。|$)"
    r"|\d{4}-\d{1,2}-\d{1,2}(?:\s+\d{1,2}:\d{2})?"
    r"|\d{1,2}\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z.]*(?:\s+\d{1,2}:\d{2})?"
    r"|\d{1,2}月\d{1,2}日(?:\s+\d{1,2}:\d{2})?"
    r")",
    re.IGNORECASE,
)

_ALBUM_DATE_RE = re.compile(
    r"^(?:"
    r"today|yesterday|今天|昨天"
    r"|\d{1,2}\s*(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z.]*"
    r"|\d{1,2}\s*月(?:\s*\d{1,2}\s*日?)?"
    r")$",
    re.IGNORECASE,
)
_ALBUM_YEAR_RE = re.compile(r"^20\d{2}\s*年?$")

_VISIBILITY_NOTICE_RE = re.compile(
    r"(?:"
    r"only\s+(?:3\s+days|last\s+3\s+days|1\s+month|6\s+months|half\s+a\s+year).*moments"
    r"|moments\s+from\s+the\s+last\s+.*visible"
    r"|朋友仅展示最近.*朋友圈"
    r"|朋友僅展示最近.*朋友圈"
    r"|仅展示最近(?:三天|一个月|半年)的朋友圈"
    r"|非对方的朋友只显示最多十条朋友圈"
    r")",
    re.IGNORECASE,
)

_REPLY_PREFIX_RE = re.compile(r"^(?:reply|回复|回覆)(?:\s*(.*))?$", re.IGNORECASE)
_REPLY_INFIX_RE = re.compile(r"^(.+?)\s+(?:reply|回复|回覆)(?:\s+(.*))?$", re.IGNORECASE)
_REPLY_CJK_INFIX_RE = re.compile(r"^(.+?)(?:回复|回覆)\s*(.*)$")
_DETAIL_COMMENT_HDR_TIME_RE = re.compile(
    r"^(.*?)\s*"
    r"("
    r"(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?\s+\d{1,2}[:：]\d{2})"
    r"|(?:(?:yesterday|today|昨天|今天|\d{1,2}\s*[A-Za-z]{3,9}\.?|\d{1,2}月\d{1,2}日)\s+\d{1,2}[:：]\d{2})"
    r"|(?:(?<=\s)\d{1,2}[:：]\d{2})"
    r"|(?:^\d{1,2}[:：]\d{2})"
    r"|(?:just\s*now|刚刚|剛剛|\d+\s*(?:min|minute|hr|hour|day)(?:s|\(s\)|（s）)?\s*ago|\d+\s*(?:分钟|分鐘|小时|小時|天)前)"
    r")$",
    re.IGNORECASE,
)


class MomentsError(Exception):
    """Structured error raised by `read_moments` and `interact_moment` workflows."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.extra: dict[str, Any] = dict(extra) if extra else {}


@dataclass(frozen=True)
class ReadMomentsRequest:
    chat_name: str | None
    scope: MomentsScope
    limit: int
    offset: int
    include_interactions: bool


@dataclass(frozen=True)
class InteractMomentRequest:
    action: MomentsAction
    chat_name: str | None
    scope: MomentsScope
    query: str | None
    author: str | None
    occurrence: int
    comment_text: str | None
    reply_to_author: str | None
    reply_to_query: str | None
    comment_index: int | None
    comment_occurrence: int
    confirm: bool


@dataclass
class ParsedMomentComment:
    comment_index: int
    author: str
    reply_to: str | None
    text: str
    row_rect: Rect
    colon_x: float
    author_is_emoji: bool = False
    reply_to_is_emoji: bool = False
    is_self: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "comment_index": self.comment_index,
            "author": self.author,
            "reply_to": self.reply_to,
            "text": self.text,
        }
        if self.author_is_emoji:
            d["author_is_emoji"] = True
        if self.reply_to_is_emoji:
            d["reply_to_is_emoji"] = True
        if self.is_self:
            d["is_self"] = True
        return d


@dataclass
class ParsedMomentPost:
    author: str
    text: str
    time: str
    media_type: MomentMediaType
    media_count: int
    interactions_loaded: bool
    likes: list[str] = field(default_factory=list)
    comments: list[ParsedMomentComment] = field(default_factory=list)
    author_is_emoji: bool = False
    pinned: bool = False
    text_truncated: bool = False
    location: str | None = None
    source: str | None = None
    shared_title: str | None = None
    card_top: float = 0.0
    card_bottom: float = 0.0
    avatar_rect: Rect | None = None
    dots_rect: Rect | None = None
    full_text_rect: Rect | None = None
    detail_click_pt: tuple[float, float] | None = None
    pin_index: int = 0
    bottom_complete: bool = True
    visual_sig: bytes = b""

    def to_dict(self, index: int) -> dict[str, Any]:
        d: dict[str, Any] = {
            "index": index,
            "author": self.author,
            "text": self.text,
            "time": self.time,
            "media_type": self.media_type,
            "media_count": self.media_count,
            "interactions_loaded": self.interactions_loaded,
        }
        if self.author_is_emoji:
            d["author_is_emoji"] = True
        if self.pinned:
            d["pinned"] = True
        if self.text_truncated:
            d["text_truncated"] = True
        if self.location:
            d["location"] = self.location
        if self.source:
            d["source"] = self.source
        if self.shared_title:
            d["shared_title"] = self.shared_title
        if self.interactions_loaded:
            d["likes"] = list(self.likes)
            d["comments"] = [c.to_dict() for c in self.comments]
        return d

    def summary_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "author": self.author,
            "time": self.time,
            "text": self.text,
            "media_type": self.media_type,
        }
        if self.author_is_emoji:
            d["author_is_emoji"] = True
        if self.shared_title:
            d["shared_title"] = self.shared_title
        return d


@dataclass
class TimelineFrameParse:
    posts: list[ParsedMomentPost]
    headless_tail: ParsedMomentPost | None
    cover_bottom: float | None
    self_nickname: str | None
    self_avatar_rect: Rect | None


@dataclass
class AlbumFrameParse:
    posts: list[ParsedMomentPost]
    visibility_notice: str | None
    cover_bottom: float | None
    last_year: str = ""


def _resolve_scope_and_chat_name(
    chat_name: str | None, scope: str | None
) -> tuple[MomentsScope, str | None]:
    from .chat_title_utils import format_non_chat_folder_error, is_sidebar_aggregator_name

    clean_chat: str | None = None
    if chat_name is not None:
        if not isinstance(chat_name, str) or not chat_name.strip():
            raise MomentsError(
                "invalid_argument", "chat_name must be a non-empty string or None"
            )
        clean_chat = chat_name.strip()

    if scope is None:
        if clean_chat is not None and is_sidebar_aggregator_name(clean_chat):
            err_code, err_msg = format_non_chat_folder_error(clean_chat)
            raise MomentsError(err_code, err_msg, extra={"chat_name": clean_chat})
        return ("contact", clean_chat) if clean_chat is not None else ("timeline", None)
    if not isinstance(scope, str) or scope not in _VALID_SCOPES:
        raise MomentsError(
            "invalid_argument",
            "scope must be one of 'timeline', 'contact', 'self', or None",
        )
    if scope in ("timeline", "self") and clean_chat is not None:
        raise MomentsError(
            "invalid_argument",
            f"chat_name must be None when scope={scope!r}",
        )
    if scope == "contact" and clean_chat is None:
        raise MomentsError(
            "invalid_argument",
            "chat_name is required when scope='contact'",
        )
    if clean_chat is not None and is_sidebar_aggregator_name(clean_chat):
        err_code, err_msg = format_non_chat_folder_error(clean_chat)
        raise MomentsError(err_code, err_msg, extra={"chat_name": clean_chat})
    return scope, clean_chat  # type: ignore[return-value]


def validate_read_moments_arguments(
    *,
    chat_name: str | None = None,
    scope: str | None = None,
    limit: int = 10,
    offset: int = 0,
    include_interactions: bool = True,
) -> ReadMomentsRequest:
    eff_scope, clean_chat = _resolve_scope_and_chat_name(chat_name, scope)
    if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 30):
        raise MomentsError(
            "invalid_argument", "limit must be an integer between 1 and 30"
        )
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise MomentsError(
            "invalid_argument", "offset must be a non-negative integer"
        )
    if not isinstance(include_interactions, bool):
        raise MomentsError(
            "invalid_argument", "include_interactions must be a boolean"
        )
    return ReadMomentsRequest(
        chat_name=clean_chat,
        scope=eff_scope,
        limit=limit,
        offset=offset,
        include_interactions=include_interactions,
    )


def validate_interact_moment_arguments(
    *,
    action: str,
    chat_name: str | None = None,
    scope: str | None = None,
    query: str | None = None,
    author: str | None = None,
    occurrence: int = 1,
    comment_text: str | None = None,
    reply_to_author: str | None = None,
    reply_to_query: str | None = None,
    comment_index: int | None = None,
    comment_occurrence: int = 1,
    confirm: bool = False,
) -> InteractMomentRequest:
    if not isinstance(action, str) or action not in _VALID_ACTIONS:
        raise MomentsError(
            "invalid_argument",
            "action must be one of 'like', 'unlike', 'comment', or 'reply_comment'",
        )
    eff_scope, clean_chat = _resolve_scope_and_chat_name(chat_name, scope)
    if not isinstance(confirm, bool):
        raise MomentsError("invalid_argument", "confirm must be a boolean")
    if isinstance(occurrence, bool) or not isinstance(occurrence, int) or occurrence < 1:
        raise MomentsError("invalid_argument", "occurrence must be an integer >= 1")
    if (
        isinstance(comment_occurrence, bool)
        or not isinstance(comment_occurrence, int)
        or comment_occurrence < 1
    ):
        raise MomentsError(
            "invalid_argument", "comment_occurrence must be an integer >= 1"
        )

    def _opt_str(val: Any, field_name: str) -> str | None:
        if val is None:
            return None
        if not isinstance(val, str) or not val.strip():
            raise MomentsError(
                "invalid_argument", f"{field_name} must be a non-empty string or None"
            )
        return val.strip()

    clean_query = _opt_str(query, "query")
    clean_author = _opt_str(author, "author")
    clean_reply_author = _opt_str(reply_to_author, "reply_to_author")
    clean_reply_query = _opt_str(reply_to_query, "reply_to_query")

    if eff_scope in ("contact", "self") and clean_author is not None:
        raise MomentsError(
            "invalid_argument",
            f"author filter is only valid for scope='timeline' (got scope={eff_scope!r})",
        )
    if eff_scope == "timeline":
        if clean_author is None and clean_query is None:
            raise MomentsError(
                "invalid_argument",
                "Provide at least one of `author` or `query` when interacting on the global Moments timeline.",
            )
        if (
            clean_author is not None
            and _EMOJI_GROUP_RE.fullmatch(clean_author) is not None
            and clean_query is None
        ):
            raise MomentsError(
                "invalid_argument",
                "A pure-emoji `author` on the global timeline also requires a non-empty `query` to avoid ambiguity.",
            )

    if comment_index is not None:
        if isinstance(comment_index, bool) or not isinstance(comment_index, int) or comment_index < 1:
            raise MomentsError(
                "invalid_argument", "comment_index must be an integer >= 1 or None"
            )

    clean_comment: str | None = None
    if action in ("comment", "reply_comment"):
        if not isinstance(comment_text, str) or not comment_text.strip():
            raise MomentsError(
                "invalid_argument",
                f"comment_text must be a non-empty string when action={action!r}",
            )
        clean_comment = comment_text.strip()
    elif comment_text is not None:
        raise MomentsError(
            "invalid_argument",
            f"comment_text must be None when action={action!r}",
        )

    if action == "reply_comment":
        if (
            clean_reply_author is None
            and clean_reply_query is None
            and comment_index is None
        ):
            raise MomentsError(
                "invalid_argument",
                "action='reply_comment' requires at least one of reply_to_author, reply_to_query, or comment_index",
            )
    else:
        if (
            clean_reply_author is not None
            or clean_reply_query is not None
            or comment_index is not None
            or comment_occurrence != 1
        ):
            raise MomentsError(
                "invalid_argument",
                "reply_to_author, reply_to_query, comment_index, and comment_occurrence!=1 are only valid for action='reply_comment'",
            )

    return InteractMomentRequest(
        action=action,  # type: ignore[arg-type]
        chat_name=clean_chat,
        scope=eff_scope,
        query=clean_query,
        author=clean_author,
        occurrence=occurrence,
        comment_text=clean_comment,
        reply_to_author=clean_reply_author,
        reply_to_query=clean_reply_query,
        comment_index=comment_index,
        comment_occurrence=comment_occurrence,
        confirm=confirm,
    )


def _sample_bg_rgb(image_1x: Image.Image, x: int, y: int) -> tuple[int, int, int]:
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    pts = [
        (max(0, min(w - 1, x)), max(0, min(h - 1, y))),
        (max(0, min(w - 1, x - 4)), max(0, min(h - 1, max(60, y - 6)))),
        (max(0, min(w - 1, x)), max(0, min(h - 1, h - 24))),
    ]
    px = rgb.load()
    assert px is not None
    rs = sorted(px[px_x, px_y][0] for px_x, px_y in pts)
    gs = sorted(px[px_x, px_y][1] for px_x, px_y in pts)
    bs = sorted(px[px_x, px_y][2] for px_x, px_y in pts)
    return (rs[1], gs[1], bs[1])


def _estimate_feed_bg_rgb(
    image_1x: Image.Image,
    col_left: float,
    col_right: float,
    y_ref: float,
) -> tuple[int, int, int]:
    """Sample pure feed margin pixels outside `[col_left .. col_right]` (never inside avatars)."""
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    lx = max(2, min(w - 2, int(col_left - 14.0)))
    rx = max(2, min(w - 2, int(min(w - 14.0, col_right + 10.0))))
    y1 = max(58, min(h - 8, int(y_ref)))
    y2 = max(58, min(h - 8, int(y_ref + 48.0)))
    yb = max(58, min(h - 8, h - 20))
    pts = [(lx, y1), (lx, y2), (rx, y1), (rx, y2), (lx, yb)]
    px = rgb.load()
    assert px is not None
    rs = sorted(px[x, y][0] for x, y in pts)
    gs = sorted(px[x, y][1] for x, y in pts)
    bs = sorted(px[x, y][2] for x, y in pts)
    mid = len(pts) // 2
    return (rs[mid], gs[mid], bs[mid])


def _is_steel_blue_box(image_1x: Image.Image, rect: Rect) -> bool:
    """Return True when `rect` contains WeChat Moments steel-blue link/nickname pixels."""
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    c = rect.clamp(float(w), float(h))
    x0, y0 = int(c.x), int(c.y)
    x1, y1 = min(w, int(c.right) + 1), min(h, int(c.bottom) + 1)
    if x1 <= x0 or y1 <= y0:
        return False
    px = rgb.load()
    assert px is not None
    blue_hits = 0
    fg_hits = 0
    bg_r, bg_g, bg_b = _sample_bg_rgb(rgb, max(0, x0 - 6), y0)
    for yy in range(y0, y1):
        for xx in range(x0, x1):
            r, g, b = px[xx, yy]
            if max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 22:
                fg_hits += 1
                if (b - r) >= 13 and b >= g - 6:
                    blue_hits += 1
    return blue_hits >= 4 and (fg_hits == 0 or (blue_hits / max(1, fg_hits)) >= 0.18)


def detect_moments_column_span(
    image_1x: Image.Image,
    pane_x: float,
    pane_w: float,
    boxes: list[OCRTextBox],
) -> tuple[float, float]:
    """
    Compute `[col_left, col_right]` for the centered Moments post column across
    both embedded panes (`~636pt`) and wide/portrait standalone or `Details` windows
    (`960..1440pt`, where WeChat centers a `~512..560pt` post column).
    """
    pane_right = pane_x + pane_w
    if pane_w <= 680.0:
        col_left = pane_x + 36.0
        col_right = pane_right - 36.0
    else:
        center_x = pane_x + pane_w * 0.5
        col_left = max(pane_x + 28.0, center_x - 282.0)
        col_right = min(pane_right - 28.0, center_x + 282.0)

    # Refine from observed timestamp boxes (`2026-...` / `Yesterday` / `X ago`) if present
    time_xs = [
        b.rect.x
        for b in boxes
        if b.rect.y >= 85.0
        and pane_x + 30.0 <= b.rect.x <= pane_x + pane_w * 0.58
        and _TIMELINE_TIME_RE.match(b.text.strip()) is not None
    ]
    if time_xs:
        med_tx = sorted(time_xs)[len(time_xs) // 2]
        est_left = max(pane_x + 24.0, med_tx - 54.0)
        est_right = min(pane_right - 24.0, est_left + 530.0)
        if est_right - est_left >= 320.0:
            col_left = min(col_left, est_left) if pane_w <= 680.0 else est_left
            col_right = max(col_right, est_right) if pane_w <= 680.0 else est_right

    return (col_left, col_right)


def detect_album_column_span(win_w: float) -> tuple[float, float, float]:
    """Return `(album_left, split_x, album_right)` for a User Personal Moments Album."""
    center = win_w * 0.5
    album_left = max(24.0, center - 275.0)
    split_x = album_left + 80.0
    album_right = min(win_w - 24.0, center + 290.0)
    return (album_left, split_x, album_right)


def find_moments_dots_pills(
    image_1x: Image.Image,
    col_left: float,
    col_right: float,
    min_y: float,
    max_y: float,
    boxes: list[OCRTextBox] | None = None,
) -> list[Rect]:
    """
    Detect `~32x20pt` rounded `••` action pills on the right edge of Moments posts.
    Combines pixel pill+two-dot morphology with OCR `'••'` fallback.
    """
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    assert px is not None
    bg_r, bg_g, bg_b = _estimate_feed_bg_rgb(rgb, col_left, col_right, min_y + 4.0)
    is_dark = (bg_r + bg_g + bg_b) < 360

    x0 = max(int(col_left + 160.0), int(col_right - 120.0))
    x1 = min(w - 8, int(col_right + 28.0))
    y0 = max(48, int(min_y))
    y1 = min(h - 6, int(max_y))
    found: list[Rect] = []

    if x1 - x0 >= 24 and y1 - y0 >= 14:
        row_candidates: list[tuple[int, int, int]] = []
        for yy in range(y0, y1):
            pill_xs: list[int] = []
            dot_xs: list[int] = []
            for xx in range(x0, x1):
                r, g, b = px[xx, yy]
                diff = max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b))
                if is_dark:
                    if 10 <= diff <= 42 and abs(r - g) <= 12 and abs(g - b) <= 14:
                        pill_xs.append(xx)
                    elif r >= 110 and g >= 110 and b >= 118 and abs(r - g) <= 22:
                        dot_xs.append(xx)
                else:
                    if (
                        5 <= diff <= 38
                        and abs(r - g) <= 12
                        and abs(g - b) <= 14
                        and (r + g + b) <= (bg_r + bg_g + bg_b) - 10
                    ):
                        pill_xs.append(xx)
                    elif (r <= 135 and g <= 145 and b <= 165 and diff >= 45) or (
                        (b - r) >= 12
                        and b >= g + 4
                        and r <= 198
                        and g <= 206
                        and b <= 224
                        and diff >= 28
                    ):
                        dot_xs.append(xx)
            has_two_dots = len(dot_xs) >= 2 and any(
                (dot_xs[i + 1] - dot_xs[i]) >= 2 for i in range(len(dot_xs) - 1)
            )
            if (
                len(pill_xs) >= 10
                and (len(pill_xs) + len(dot_xs)) >= 16
                and has_two_dots
                and (dot_xs[-1] - dot_xs[0]) in range(4, 19)
            ):
                p_min, p_max = min(pill_xs[0], dot_xs[0] - 8), max(pill_xs[-1], dot_xs[-1] + 8)
                if 20 <= (p_max - p_min) <= 48:
                    row_candidates.append((yy, p_min, p_max))

        clusters: list[list[tuple[int, int, int]]] = []
        for item in row_candidates:
            if not clusters or item[0] - clusters[-1][-1][0] > 6:
                clusters.append([item])
            else:
                clusters[-1].append(item)
        for cl in clusters:
            cy = sum(it[0] for it in cl) / len(cl)
            cx0 = sorted(it[1] for it in cl)[len(cl) // 2]
            cx1 = sorted(it[2] for it in cl)[len(cl) // 2]
            pw = max(28.0, min(38.0, float(cx1 - cx0)))
            cx = (cx0 + cx1) * 0.5
            found.append(Rect(cx - pw * 0.5, cy - 10.0, pw, 20.0))

    if boxes:
        for b in boxes:
            t = b.text.strip()
            if (
                min_y <= b.rect.center[1] <= max_y
                and b.rect.x >= x0 - 12.0
                and b.rect.width <= 42.0
                and t in {"••", "・・", "··", "•●", "●•", ".."}
            ):
                if not any(abs(r.center[1] - b.rect.center[1]) <= 14.0 for r in found):
                    found.append(Rect(b.rect.center[0] - 16.0, b.rect.center[1] - 10.0, 32.0, 20.0))

    found.sort(key=lambda r: r.y)
    return found


def find_moments_avatars(
    image_1x: Image.Image,
    col_left: float,
    min_y: float,
    max_y: float,
) -> list[Rect]:
    """Detect `~34..46pt` square left-column author avatars in Timeline or `Details`."""
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    assert px is not None
    bg_r, bg_g, bg_b = _estimate_feed_bg_rgb(rgb, col_left, float(w - 20), min_y + 4.0)

    x0 = max(4, int(col_left - 12.0))
    x1 = min(w - 8, int(col_left + 72.0))
    y0 = max(52, int(min_y))
    y1 = min(h - 8, int(max_y))
    if x1 - x0 < 28 or y1 - y0 < 28:
        return []

    active_rows: list[tuple[int, int, int]] = []
    for yy in range(y0, y1):
        xs = [
            xx
            for xx in range(x0, x1)
            if max(
                abs(px[xx, yy][0] - bg_r),
                abs(px[xx, yy][1] - bg_g),
                abs(px[xx, yy][2] - bg_b),
            )
            >= 18
        ]
        if len(xs) < 18:
            continue
        # Split horizontal runs across the >= 6px background gutter between avatar and nickname
        seg_s = xs[0]
        seg_e = xs[0]
        chosen: tuple[int, int] | None = None
        for xx in xs[1:]:
            if xx - seg_e <= 6:
                seg_e = xx
            else:
                if 26 <= (seg_e - seg_s + 1) <= 54:
                    chosen = (seg_s, seg_e)
                    break
                seg_s = xx
                seg_e = xx
        if chosen is None and 26 <= (seg_e - seg_s + 1) <= 54:
            chosen = (seg_s, seg_e)
        if chosen is not None:
            active_rows.append((yy, chosen[0], chosen[1]))

    bands: list[list[tuple[int, int, int]]] = []
    for r_item in active_rows:
        if not bands or r_item[0] - bands[-1][-1][0] > 4:
            bands.append([r_item])
        else:
            bands[-1].append(r_item)

    avatars: list[Rect] = []
    for band in bands:
        by0, by1 = band[0][0], band[-1][0]
        bh = by1 - by0 + 1
        if not (28 <= bh <= 52):
            continue
        bx0 = sorted(it[1] for it in band)[len(band) // 4]
        bx1 = sorted(it[2] for it in band)[(len(band) * 3) // 4]
        bw = bx1 - bx0 + 1
        if 28 <= bw <= 52 and abs(bw - bh) <= 12:
            avatars.append(Rect(float(bx0), float(by0), float(bw), float(bh)))
    return avatars


def find_horizontal_hairlines(
    image_1x: Image.Image,
    col_left: float,
    col_right: float,
    min_y: float,
    max_y: float,
) -> list[float]:
    """Locate subtle 1px full-width post separator hairlines across `[col_left..col_right]`."""
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    assert px is not None
    x0 = max(4, int(col_left + 12.0))
    x1 = min(w - 4, int(col_right - 12.0))
    y0 = max(56, int(min_y))
    y1 = min(h - 4, int(max_y))
    if x1 - x0 < 160 or y1 - y0 < 12:
        return []

    sample_xs = list(range(x0, x1, max(4, (x1 - x0) // 36)))
    n_s = len(sample_xs)
    ys: list[float] = []
    for yy in range(y0 + 2, y1 - 2):
        hits = 0
        flat = 0
        c0 = px[sample_xs[0], yy]
        for sx in sample_xs:
            cur = px[sx, yy]
            above = px[sx, yy - 2]
            below = px[sx, yy + 2]
            d_up = max(abs(cur[0] - above[0]), abs(cur[1] - above[1]), abs(cur[2] - above[2]))
            d_dn = max(abs(cur[0] - below[0]), abs(cur[1] - below[1]), abs(cur[2] - below[2]))
            if 4 <= d_up <= 32 and 4 <= d_dn <= 32 and max(abs(above[i] - below[i]) for i in range(3)) <= 8:
                hits += 1
            if max(abs(cur[i] - c0[i]) for i in range(3)) <= 10:
                flat += 1
        if hits >= int(n_s * 0.72) and flat >= int(n_s * 0.78):
            if not ys or (yy - ys[-1]) >= 28.0:
                ys.append(float(yy))
    return ys


def _merge_row_boxes(boxes: list[OCRTextBox], cy_tol: float = 7.0, max_gap: float = 16.0) -> list[OCRTextBox]:
    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: (b.rect.center[1], b.rect.x))
    rows: list[list[OCRTextBox]] = []
    for b in ordered:
        placed = False
        for row in rows:
            avg_cy = sum(x.rect.center[1] for x in row) / len(row)
            if abs(b.rect.center[1] - avg_cy) <= max(cy_tol, min(b.rect.height, row[0].rect.height) * 0.55):
                row.append(b)
                placed = True
                break
        if not placed:
            rows.append([b])
    out: list[OCRTextBox] = []
    for row in rows:
        row.sort(key=lambda b: b.rect.x)
        cur = row[0]
        for nxt in row[1:]:
            gap = nxt.rect.x - cur.rect.right
            if gap <= max_gap:
                sep = " " if (gap >= 3.0 and cur.text[-1:].isascii() and nxt.text[:1].isascii()) else ""
                x0 = min(cur.rect.x, nxt.rect.x)
                y0 = min(cur.rect.y, nxt.rect.y)
                x1 = max(cur.rect.right, nxt.rect.right)
                y1 = max(cur.rect.bottom, nxt.rect.bottom)
                cur = OCRTextBox(
                    text=f"{cur.text}{sep}{nxt.text}",
                    rect=Rect(x0, y0, x1 - x0, y1 - y0),
                    confidence=min(cur.confidence, nxt.confidence),
                )
            else:
                out.append(cur)
                cur = nxt
        out.append(cur)
    out.sort(key=lambda b: (b.rect.y, b.rect.x))
    return out


def _detect_cover_banner(
    image_1x: Image.Image,
    boxes: list[OCRTextBox],
    pane_x: float,
    col_right: float,
    *,
    pane_right: float | None = None,
) -> tuple[float | None, str | None, Rect | None]:
    """
    Detect the top Moments cover banner when visible at the top of a Timeline or
    Album viewport, returning `(cover_bottom, self_nickname, self_avatar_rect)`.

    Requires edge-to-edge pane-margin coverage starting at the top (`y <= 76`) — or
    the unset-cover full-width bottom vignette + far-right profile avatar — so
    mid-feed post photo grids inside `[col_left .. col_right]` never false-trigger.
    """
    del col_right
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    eff_right = (
        min(float(w), float(pane_right)) if pane_right is not None else float(w)
    )
    eff_right_i = max(0, min(w, int(round(eff_right))))
    if h < 260 or (eff_right - pane_x) < 240:
        return (None, None, None)
    px = rgb.load()
    assert px is not None
    feed_bg = _sample_bg_rgb(
        rgb, min(eff_right_i - 4, int(pane_x + 12)), min(h - 10, h - 40)
    )

    lx1 = min(eff_right_i - 4, int(pane_x + 10.0))
    lx2 = min(eff_right_i - 4, int(pane_x + 22.0))
    rx1 = max(lx2 + 20, eff_right_i - 22)
    rx2 = max(lx2 + 10, eff_right_i - 12)
    mid_x = min(eff_right_i - 4, int((pane_x + eff_right) * 0.5))
    scan_max_y = min(h - 40, 1020)

    def _margin_diff(x: int, y: int) -> int:
        c = px[x, y]
        return max(abs(c[0] - feed_bg[0]), abs(c[1] - feed_bg[1]), abs(c[2] - feed_bg[2]))

    transition_y: float | None = None

    # Case A: Custom photo/colored cover banner spanning outer pane margins from top (y <= 76)
    top_edge_hits = sum(
        1
        for ty in (60, 68, 76)
        if ty < scan_max_y
        and max(_margin_diff(lx1, ty), _margin_diff(lx2, ty)) >= 14
        and max(_margin_diff(rx1, ty), _margin_diff(rx2, ty)) >= 14
    )
    if top_edge_hits >= 2:
        banner_rows = 0
        bg_run = 0
        last_active_y = 60
        for yy in range(60, scan_max_y, 4):
            left_active = max(_margin_diff(lx1, yy), _margin_diff(lx2, yy)) >= 12
            right_or_mid_active = (
                max(_margin_diff(rx1, yy), _margin_diff(rx2, yy)) >= 12
                or _margin_diff(mid_x, yy) >= 12
            )
            if left_active or (banner_rows >= 8 and _margin_diff(mid_x, yy) >= 18):
                if left_active and right_or_mid_active:
                    banner_rows += 1
                    last_active_y = yy
                bg_run = 0
            elif banner_rows >= 24:
                bg_run += 1
                if bg_run >= 9:
                    transition_y = float(last_active_y + 4)
                    break

    # Case B: Unset dark cover banner (uniform dark top + full-width bottom vignette + far-right square avatar)
    if transition_y is None:
        top_ref_l = px[lx1, min(scan_max_y - 1, 64)]
        top_ref_r = px[rx1, min(scan_max_y - 1, 64)]
        for yy in range(180, scan_max_y - 36, 4):
            # Look for full-width subtle vignette shadow band across left & center margins
            # immediately followed by pure feed_bg below `yy + 16`
            d_l = _margin_diff(lx1, yy)
            d_m = _margin_diff(mid_x, yy)
            below_l = _margin_diff(lx1, yy + 20)
            below_m = _margin_diff(mid_x, yy + 20)
            if 5 <= d_l <= 24 and 5 <= d_m <= 24 and below_l <= 3 and below_m <= 3:
                # Verify outer pane margins above `yy - 28` are uniform unset-cover fill
                # and no scrolled feed avatar sits above `yy - 44`.
                upper_ys = list(range(64, max(68, yy - 28), 16))
                uniform_hits = sum(
                    1
                    for uy in upper_ys
                    if max(
                        abs(px[lx1, uy][0] - top_ref_l[0]),
                        abs(px[lx1, uy][1] - top_ref_l[1]),
                        abs(px[lx1, uy][2] - top_ref_l[2]),
                    )
                    <= 16
                    and max(
                        abs(px[rx1, uy][0] - top_ref_r[0]),
                        abs(px[rx1, uy][1] - top_ref_r[1]),
                        abs(px[rx1, uy][2] - top_ref_r[2]),
                    )
                    <= 16
                )
                if upper_ys and (uniform_hits / len(upper_ys)) < 0.75:
                    continue
                if find_moments_avatars(rgb, pane_x + 36.0, 58.0, float(yy - 44)):
                    continue
                # Confirm far-right cover avatar (`[eff_right_i - 92 .. eff_right_i - 16]`) straddling `yy`
                av_x0 = max(int(pane_x + 100), eff_right_i - 92)
                av_x1 = max(av_x0 + 20, eff_right_i - 16)
                av_rows = 0
                for ay in range(max(60, yy - 36), min(h - 8, yy + 24), 2):
                    if sum(1 for ax in range(av_x0, min(w, av_x1), 3) if _margin_diff(ax, ay) >= 22) >= 8:
                        av_rows += 1
                if av_rows >= 14:
                    transition_y = float(yy + 8)
                    break

    if transition_y is None:
        return (None, None, None)

    av_rect = Rect(
        max(pane_x + 80.0, eff_right - 82.0), transition_y - 44.0, 58.0, 58.0
    )
    nick_cands = [
        b
        for b in _merge_row_boxes(boxes)
        if transition_y - 48.0 <= b.rect.center[1] <= transition_y + 2.0
        and pane_x + 80.0 <= b.rect.right <= av_rect.x + 14.0
        and b.rect.width <= 220.0
    ]
    nick: str | None = None
    if nick_cands:
        best = max(nick_cands, key=lambda b: b.rect.right)
        nick = best.text.strip() or None
    return (transition_y + 14.0, nick, av_rect)


def _detect_media_blocks_in_band(
    image_1x: Image.Image,
    body_left: float,
    col_right: float,
    y_top: float,
    y_bot: float,
    body_boxes: list[OCRTextBox],
) -> tuple[MomentMediaType, int, list[Rect], str | None]:
    """
    Segment non-background media blocks (horizontal link share bar, video thumbnail,
    or 1..9 photo grid) inside `[y_top .. y_bot]` so screenshot-interior OCR never
    pollutes the post caption.
    """
    if y_bot - y_top < 36.0:
        return ("none", 0, [], None)
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    assert px is not None
    bg_r, bg_g, bg_b = _estimate_feed_bg_rgb(rgb, max(20.0, body_left - 48.0), col_right, y_top)

    x0 = max(4, int(body_left))
    x1 = min(w - 4, int(col_right))
    iy0 = max(52, int(y_top))
    iy1 = min(h - 4, int(y_bot))
    if x1 - x0 < 60 or iy1 - iy0 < 36:
        return ("none", 0, [], None)

    # Mask out primary caption lines at top that sit directly on `feed_bg` (including full-width wrapped lines)
    caption_end_y = iy0
    for ln in _merge_row_boxes(body_boxes):
        if ln.rect.y < y_top - 4.0 or ln.rect.bottom > y_bot + 4.0:
            continue
        if ln.rect.height < 10.5:
            continue
        if ln.rect.x > body_left + 32.0 or (ln.rect.y - caption_end_y) > 44.0:
            break
        left_px = px[max(0, min(w - 1, int(body_left - 4))), max(0, min(h - 1, int(ln.rect.center[1])))]
        above_y = max(0, min(h - 1, int(ln.rect.y - 3)))
        below_y = max(0, min(h - 1, int(ln.rect.bottom + 3)))
        mid_lx = max(0, min(w - 1, int(min(x1 - 4, ln.rect.x + 12))))
        on_feed_bg = (
            max(abs(left_px[0] - bg_r), abs(left_px[1] - bg_g), abs(left_px[2] - bg_b)) <= 14
            and (
                max(abs(px[mid_lx, above_y][0] - bg_r), abs(px[mid_lx, above_y][1] - bg_g), abs(px[mid_lx, above_y][2] - bg_b)) <= 14
                or max(abs(px[mid_lx, below_y][0] - bg_r), abs(px[mid_lx, below_y][1] - bg_g), abs(px[mid_lx, below_y][2] - bg_b)) <= 14
            )
        )
        if on_feed_bg:
            caption_end_y = max(caption_end_y, int(ln.rect.bottom) + 4)
        else:
            break

    scan_y0 = max(iy0, caption_end_y)
    if iy1 - scan_y0 < 34:
        return ("none", 0, [], None)

    active_ys: list[tuple[int, int, int]] = []
    for yy in range(scan_y0, iy1, 2):
        xs = [
            xx
            for xx in range(x0, x1, 3)
            if max(
                abs(px[xx, yy][0] - bg_r),
                abs(px[xx, yy][1] - bg_g),
                abs(px[xx, yy][2] - bg_b),
            )
            >= 7
        ]
        if len(xs) >= 10:
            active_ys.append((yy, xs[0], xs[-1]))

    if not active_ys:
        return ("none", 0, [], None)

    m_y0 = active_ys[0][0]
    m_y1 = active_ys[-1][0]
    m_x0 = min(it[1] for it in active_ys)
    m_x1 = max(it[2] for it in active_ys)
    m_rect = Rect(float(m_x0), float(m_y0), float(m_x1 - m_x0 + 2), float(m_y1 - m_y0 + 2))
    if m_rect.width < 48.0 or m_rect.height < 36.0:
        return ("none", 0, [], None)

    # 1. Check horizontal shaded Link / Official Account card (`height` 40..88pt, wide bar)
    col_span_w = max(200.0, float(x1 - x0))
    if 38.0 <= m_rect.height <= 90.0 and m_rect.width >= col_span_w * 0.72:
        right_sample_x = min(w - 2, int(m_rect.right - 14))
        mid_y = min(h - 2, int(m_rect.center[1]))
        rc = px[right_sample_x, mid_y]
        if (
            max(abs(rc[0] - bg_r), abs(rc[1] - bg_g), abs(rc[2] - bg_b)) in range(7, 52)
            and abs(rc[0] - rc[1]) <= 12
            and abs(rc[1] - rc[2]) <= 14
        ):
            in_card = [
                b
                for b in _merge_row_boxes(body_boxes)
                if m_rect.y - 4.0 <= b.rect.center[1] <= m_rect.bottom + 4.0
                and b.rect.x >= m_rect.x + 36.0
            ]
            title = " ".join(b.text.strip() for b in in_card if b.text.strip()).strip() or None
            return ("link", 1, [m_rect], title)

    # Verify solid 2D media fill density so sparse text glyphs never masquerade as a photo/video
    total_samples = 0
    filled_samples = 0
    for sy in range(int(m_rect.y) + 4, max(int(m_rect.y) + 5, int(m_rect.bottom) - 3), 5):
        for sx in range(int(m_rect.x) + 4, max(int(m_rect.x) + 5, int(m_rect.right) - 3), 5):
            if 0 <= sx < w and 0 <= sy < h:
                total_samples += 1
                c = px[sx, sy]
                if max(abs(c[0] - bg_r), abs(c[1] - bg_g), abs(c[2] - bg_b)) >= 14:
                    filled_samples += 1
    if total_samples > 0 and (filled_samples / total_samples) < 0.28:
        return ("none", 0, [], None)

    # 2. Check Video thumbnail (center circular white play triangle)
    if _has_center_video_play_badge(rgb, m_rect):
        return ("video", 1, [m_rect], None)

    # 3. Photo or multi-photo grid (`1..9` tiles separated by background gutters)
    row_splits = 1
    for yy in range(int(m_rect.y) + 28, int(m_rect.bottom) - 28):
        bg_cnt = sum(
            1
            for xx in range(int(m_rect.x), int(m_rect.right), 4)
            if max(abs(px[xx, yy][i] - bg_r) for i in range(3)) <= 10
        )
        if bg_cnt >= max(8, int(m_rect.width / 4) * 0.85):
            row_splits += 1
            break
    # Estimate tile count cleanly bounded to 1..9
    tile_rows = min(3, max(1, int(round(m_rect.height / 115.0)))) if row_splits > 1 else 1
    tile_cols = min(3, max(1, int(round(m_rect.width / 115.0)))) if tile_rows > 1 or m_rect.width >= 230.0 else 1
    est_count = min(9, max(1, tile_rows * tile_cols))
    return ("image", est_count, [m_rect], None)


def _parse_interactions_block(
    image_1x: Image.Image,
    boxes: list[OCRTextBox],
    col_left: float,
    col_right: float,
    y_top: float,
    y_bot: float,
    self_nickname: str | None = None,
    *,
    is_details: bool = False,
) -> tuple[list[str], list[ParsedMomentComment]]:
    """
    Parse `♡` likes (comma-only split so `'、'` in contact remarks stays intact) and
    comment/reply threads (using steel-blue author chromaticity or emoji indent to
    distinguish new comments from wrapped URL/time continuation lines).
    """
    in_boxes = [
        b
        for b in boxes
        if y_top <= b.rect.center[1] <= y_bot
        and col_left + 32.0 <= b.rect.center[0] <= col_right + 16.0
    ]
    if not in_boxes:
        return ([], [])

    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    base_x = min(b.rect.x for b in in_boxes)
    # Group raw boxes into visual lines first without gluing across large emoji gaps
    raw_sorted = sorted(in_boxes, key=lambda b: (b.rect.center[1], b.rect.x))
    visual_rows: list[list[OCRTextBox]] = []
    for b in raw_sorted:
        placed = False
        for r in visual_rows:
            avg_cy = sum(x.rect.center[1] for x in r) / len(r)
            if abs(b.rect.center[1] - avg_cy) <= max(6.5, min(b.rect.height, r[0].rect.height) * 0.55):
                r.append(b)
                placed = True
                break
        if not placed:
            visual_rows.append([b])
    for r in visual_rows:
        r.sort(key=lambda b: b.rect.x)

    likes: list[str] = []
    comments: list[ParsedMomentComment] = []
    in_comments = False
    pending_detail_hdr: tuple[str, bool, Rect] | None = None  # (author, author_is_emoji, hdr_rect)

    def _flush_pending_detail_hdr() -> None:
        nonlocal pending_detail_hdr
        if pending_detail_hdr is None:
            return
        p_auth, p_em, p_rect = pending_detail_hdr
        pending_detail_hdr = None
        is_self_p = bool(
            self_nickname
            and p_auth
            and is_same_chat_name(p_auth, self_nickname, allow_file_transfer_alias=False)
        )
        comments.append(
            ParsedMomentComment(
                comment_index=len(comments) + 1,
                author=p_auth,
                reply_to=None,
                text="",
                row_rect=p_rect,
                colon_x=p_rect.x + min(48.0, p_rect.width * 0.5),
                author_is_emoji=p_em,
                is_self=is_self_p,
            )
        )

    for row in visual_rows:
        joined = sorted(_merge_row_boxes(row, max_gap=10.0), key=lambda b: b.rect.x)
        full_txt = " ".join(b.text.strip() for b in joined if b.text.strip()).strip()
        if not full_txt:
            continue
        row_x0 = row[0].rect.x
        row_y0 = min(b.rect.y for b in row)
        row_x1 = max(b.rect.right for b in row)
        row_y1 = max(b.rect.bottom for b in row)
        row_rect = Rect(row_x0, row_y0, row_x1 - row_x0, row_y1 - row_y0)

        # Detect `Details`-view comment header row (`[Author]   2024-11-7 13:08`) where the only `:` is inside `HH:MM`
        hdr_m = _DETAIL_COMMENT_HDR_TIME_RE.match(full_txt) if is_details else None
        if hdr_m is not None:
            hdr_author_part = hdr_m.group(1).strip()
            if ":" not in hdr_author_part and "：" not in hdr_author_part and (
                len(joined) >= 2
                or row_x1 >= (col_left + (col_right - col_left) * 0.62)
                or re.search(r"20\d{2}[-/.年]", hdr_m.group(2)) is not None
            ):
                in_comments = True
                _flush_pending_detail_hdr()
                p_emoji = not bool(hdr_author_part)
                pending_detail_hdr = (hdr_author_part, p_emoji, row_rect)
                continue

        if pending_detail_hdr is not None:
            p_auth, p_em, p_hdr_rect = pending_detail_hdr
            pending_detail_hdr = None
            reply_to_d: str | None = None
            reply_em_d = False
            body_d = full_txt
            est_cx = row_x0 + 14.0
            cm_d = re.search(r"[:：]", full_txt)
            if cm_d is not None:
                pre_d = full_txt[: cm_d.start()].strip()
                m_rp_d = _REPLY_PREFIX_RE.match(pre_d)
                if m_rp_d is not None:
                    tgt_d = (m_rp_d.group(1) or "").strip()
                    if tgt_d.endswith(")") and "(" not in tgt_d:
                        tgt_d = tgt_d[:-1].strip()
                    if tgt_d:
                        reply_to_d = tgt_d
                    else:
                        reply_to_d = ""
                        reply_em_d = True
                    body_d = full_txt[cm_d.end() :].strip()
                    est_cx = row_x0 + max(18.0, row_rect.width * (cm_d.end() / max(1, len(full_txt))))
                    for sb in joined:
                        c_idx_d = sb.text.find(":") if ":" in sb.text else sb.text.find("：")
                        if c_idx_d >= 0:
                            est_cx = sb.rect.x + sb.rect.width * ((c_idx_d + 1) / max(1, len(sb.text)))
                            break
            is_self_d = bool(
                self_nickname
                and p_auth
                and is_same_chat_name(p_auth, self_nickname, allow_file_transfer_alias=False)
            )
            comments.append(
                ParsedMomentComment(
                    comment_index=len(comments) + 1,
                    author=p_auth,
                    reply_to=reply_to_d,
                    text=body_d,
                    row_rect=row_rect,
                    colon_x=est_cx,
                    author_is_emoji=p_em,
                    reply_to_is_emoji=reply_em_d,
                    is_self=is_self_d,
                )
            )
            continue

        has_colon = ":" in full_txt or "：" in full_txt
        first_box = row[0]
        starts_with_heart = full_txt.startswith(("♡", "♥", "❤️", "❤"))
        is_emoji_indented = (row_x0 - base_x) >= 14.0

        if not in_comments and not has_colon and (
            starts_with_heart
            or _is_steel_blue_box(rgb, first_box.rect)
            or (likes and not is_emoji_indented)
        ):
            cleaned_like = re.sub(r"^[♡♥❤\ufe0f\s]+", "", full_txt).strip()
            for part in re.split(r"[,，]+", cleaned_like):
                name = part.strip()
                if name and name not in likes:
                    likes.append(name)
            continue

        in_comments = True
        # Determine whether this visual row starts a NEW comment or wraps the previous comment
        colon_match = re.search(r"[:：]", full_txt)
        is_new_comment = False
        if colon_match is not None:
            prefix_str = full_txt[: colon_match.start()].strip()
            # Wrapped URL/time guard: require either emoji left-indent, steel-blue author box,
            # or no previous comment (first comment row in synthetic/low-contrast frames).
            looks_like_url_or_time = bool(
                re.match(r"^(?:https?|ftp|\d{1,2})$", prefix_str, re.IGNORECASE)
            )
            if not looks_like_url_or_time and (
                not comments
                or not prefix_str
                or is_emoji_indented
                or _is_steel_blue_box(rgb, first_box.rect)
                or _REPLY_PREFIX_RE.match(prefix_str) is not None
            ):
                is_new_comment = True

        if not is_new_comment:
            if comments:
                prev = comments[-1]
                sep = "" if (not prev.text or prev.text[-1] > "\u007f") else " "
                prev.text = f"{prev.text}{sep}{full_txt}".strip()
            continue

        assert colon_match is not None
        header_raw = full_txt[: colon_match.start()].strip()
        body_raw = full_txt[colon_match.end() :].strip()
        # Clean stray closing paren OCR glitch after emoji (e.g. `): wtf` in `LCZ Reply 🎃: wtf`)
        if len(joined) >= 2 and header_raw.endswith(")") and "(" not in header_raw:
            header_raw = header_raw[:-1].strip()

        est_colon_x = row_x0 + max(
            18.0,
            row_rect.width * (colon_match.end() / max(1, len(full_txt))),
        )
        # Refine colon_x from individual sub-box containing `:`/`：`
        for sb in joined:
            c_idx = sb.text.find(":") if ":" in sb.text else sb.text.find("：")
            if c_idx >= 0:
                est_colon_x = sb.rect.x + sb.rect.width * ((c_idx + 1) / max(1, len(sb.text)))
                break

        author = ""
        reply_to: str | None = None
        author_emoji = False
        reply_emoji = False

        if not header_raw:
            author = ""
            author_emoji = True
        elif _REPLY_PREFIX_RE.match(header_raw) is not None:
            m_rp = _REPLY_PREFIX_RE.match(header_raw)
            assert m_rp is not None
            author = ""
            author_emoji = True
            tgt = (m_rp.group(1) or "").strip()
            if tgt.endswith(")") and "(" not in tgt:
                tgt = tgt[:-1].strip()
            if tgt:
                reply_to = tgt
            else:
                reply_to = ""
                reply_emoji = True
        else:
            m_in = _REPLY_INFIX_RE.match(header_raw) or _REPLY_CJK_INFIX_RE.match(header_raw)
            if m_in is not None:
                author = m_in.group(1).strip()
                tgt = (m_in.group(2) or "").strip()
                if tgt:
                    reply_to = tgt
                else:
                    reply_to = ""
                    reply_emoji = True
            else:
                author = header_raw

        is_self_cmt = bool(
            self_nickname
            and author
            and is_same_chat_name(author, self_nickname, allow_file_transfer_alias=False)
        )
        comments.append(
            ParsedMomentComment(
                comment_index=len(comments) + 1,
                author=author,
                reply_to=reply_to,
                text=body_raw,
                row_rect=row_rect,
                colon_x=est_colon_x,
                author_is_emoji=author_emoji,
                reply_to_is_emoji=reply_emoji,
                is_self=is_self_cmt,
            )
        )

    _flush_pending_detail_hdr()
    return (likes, comments)


def _split_time_and_source(raw_footer: str) -> tuple[str, str | None]:
    txt = " ".join(raw_footer.split()).strip()
    m = _TIMELINE_TIME_RE.match(txt)
    if m is None:
        return (txt, None)
    time_part = m.group(0).strip(" ·•・。")
    rest = txt[m.end() :].strip(" ·•・。")
    return (time_part, rest or None)


def _parse_post_slice(
    image_1x: Image.Image,
    boxes: list[OCRTextBox],
    *,
    col_left: float,
    col_right: float,
    y_top: float,
    y_bot: float,
    avatar_rect: Rect | None,
    dots_list: list[Rect],
    bottom_complete: bool,
    self_nickname: str | None,
    is_details: bool = False,
) -> ParsedMomentPost | None:
    """Parse one `[y_top .. y_bot]` post card (or headless top continuation slice)."""
    slice_boxes = [
        b
        for b in boxes
        if y_top - 4.0 <= b.rect.center[1] <= y_bot + 4.0
        and col_left - 8.0 <= b.rect.center[0] <= col_right + 28.0
    ]
    body_left = (avatar_rect.right + 8.0) if avatar_rect is not None else (col_left + 48.0)

    # Filter Sponsored / 广告 posts when header is present
    if avatar_rect is not None:
        for b in slice_boxes:
            if (
                avatar_rect.y - 12.0 <= b.rect.center[1] <= avatar_rect.bottom + 8.0
                and b.rect.x >= col_right - 215.0
            ):
                cleaned_ad = b.text.strip()
                low_ad = cleaned_ad.lower()
                if (
                    _SPONSORED_RE.match(cleaned_ad)
                    or "sponsored" in low_ad
                    or low_ad.startswith("广告")
                    or (len(cleaned_ad) <= 6 and "广告" in cleaned_ad)
                ):
                    return None

    post_dots = next(
        (d for d in dots_list if y_top + 12.0 <= d.center[1] <= y_bot + 4.0),
        None,
    )
    author = ""
    author_is_emoji = False
    content_y0 = y_top
    if avatar_rect is not None:
        hdr_boxes = [
            b
            for b in _merge_row_boxes(slice_boxes)
            if avatar_rect.y - 8.0 <= b.rect.center[1] <= avatar_rect.y + 24.0
            and body_left - 6.0 <= b.rect.x <= col_right - 120.0
        ]
        if hdr_boxes and _is_steel_blue_box(image_1x, hdr_boxes[0].rect):
            author = hdr_boxes[0].text.strip()
            content_y0 = hdr_boxes[0].rect.bottom + 2.0
        elif (
            hdr_boxes
            and len(hdr_boxes) == 1
            and hdr_boxes[0].rect.y <= avatar_rect.y + 16.0
            and _TIMELINE_TIME_RE.match(hdr_boxes[0].text.strip()) is None
        ):
            author = hdr_boxes[0].text.strip()
            content_y0 = hdr_boxes[0].rect.bottom + 2.0
        elif is_details:
            body_rows = [
                b
                for b in _merge_row_boxes(slice_boxes)
                if b.rect.y >= 74.0 and b.rect.x >= body_left - 8.0
            ]
            hdr_y_cap = min(
                avatar_rect.bottom + 6.0,
                (post_dots.y - 18.0) if post_dots is not None else (y_bot - 24.0),
            )
            top_b = body_rows[0] if body_rows else None
            top_txt = top_b.text.strip() if top_b is not None else ""
            if (
                top_b is not None
                and top_b.rect.y <= hdr_y_cap
                and top_b.rect.x <= col_right - 100.0
                and top_txt
                and not top_txt.startswith(("♡", "❤", "♥", "http://", "https://"))
                and not any(sep in top_txt for sep in ("·", "•", "・"))
                and top_txt.lower() not in (_FULL_TEXT_LABELS | _COLLAPSE_LABELS)
                and _TIMELINE_TIME_RE.match(top_txt) is None
                and _is_steel_blue_box(image_1x, top_b.rect)
            ):
                author = top_txt
                content_y0 = top_b.rect.bottom + 2.0
            else:
                author = ""
                author_is_emoji = True
                content_y0 = avatar_rect.y + 20.0
        else:
            author = ""
            author_is_emoji = True
            content_y0 = avatar_rect.y + 20.0
    merged_lines = _merge_row_boxes(
        [b for b in slice_boxes if b.rect.x >= body_left - 10.0], max_gap=14.0
    )

    time_box: OCRTextBox | None = None
    if post_dots is not None:
        time_cands = [
            b
            for b in merged_lines
            if abs(b.rect.center[1] - post_dots.center[1]) <= 16.0
            and b.rect.x < post_dots.x - 16.0
        ]
        if time_cands:
            time_box = min(time_cands, key=lambda b: b.rect.x)
    else:
        for b in reversed(merged_lines):
            if _TIMELINE_TIME_RE.match(b.text.strip()) is not None:
                time_box = b
                break

    footer_y = (
        post_dots.y
        if post_dots is not None
        else (time_box.rect.y if time_box is not None else y_bot)
    )
    time_str, source_str = _split_time_and_source(time_box.text) if time_box is not None else ("", None)

    # Optional location line sits immediately above `footer_y` in muted steel-blue `10..15pt`
    location_str: str | None = None
    body_end_y = footer_y - 2.0
    if footer_y > content_y0 + 18.0:
        above_footer = [
            b
            for b in merged_lines
            if content_y0 <= b.rect.y
            and 4.0 <= (footer_y - b.rect.bottom) <= 28.0
            and b.rect.height <= 16.5
        ]
        if above_footer:
            cand_loc = above_footer[-1]
            if "·" in cand_loc.text or "•" in cand_loc.text or "・" in cand_loc.text or _is_steel_blue_box(image_1x, cand_loc.rect):
                if cand_loc.text.strip().lower() not in (_FULL_TEXT_LABELS | _COLLAPSE_LABELS):
                    location_str = cand_loc.text.strip()
                    body_end_y = cand_loc.rect.y - 2.0

    body_candidates = [
        b
        for b in slice_boxes
        if content_y0 - 2.0 <= b.rect.center[1] <= body_end_y
        and b.rect.x >= body_left - 8.0
    ]
    media_type, media_count, media_rects, shared_title = _detect_media_blocks_in_band(
        image_1x, body_left, col_right, content_y0, body_end_y, body_candidates
    )

    full_text_rect: Rect | None = None
    text_truncated = False
    caption_lines: list[str] = []
    for ln in _merge_row_boxes(body_candidates, max_gap=14.0):
        # Exclude OCR boxes inside photo/video/link-card rectangles (prevents screenshot bleed!)
        if any(
            mr.x - 4.0 <= ln.rect.center[0] <= mr.right + 4.0
            and mr.y - 4.0 <= ln.rect.center[1] <= mr.bottom + 4.0
            for mr in media_rects
        ):
            continue
        if ln.rect.height < 10.0:
            continue
        t_clean = ln.text.strip()
        if not t_clean:
            continue
        low = t_clean.lower()
        if low in _FULL_TEXT_LABELS:
            full_text_rect = ln.rect
            text_truncated = True
            continue
        if low in _COLLAPSE_LABELS:
            continue
        caption_lines.append(t_clean)

    likes: list[str] = []
    comments: list[ParsedMomentComment] = []
    if post_dots is not None or time_box is not None:
        inter_y0 = (post_dots.bottom if post_dots is not None else time_box.rect.bottom) + 4.0  # type: ignore[union-attr]
        if y_bot > inter_y0 + 10.0:
            likes, comments = _parse_interactions_block(
                image_1x,
                slice_boxes,
                col_left,
                col_right,
                inter_y0,
                y_bot,
                self_nickname=self_nickname,
                is_details=is_details,
            )

    sig_rect = (
        media_rects[0]
        if media_rects
        else (avatar_rect if avatar_rect is not None else Rect(col_left, y_top, 120.0, min(60.0, max(12.0, y_bot - y_top))))
    )
    vis_sig = compute_region_signature(image_1x, sig_rect, grid_size=(16, 16))

    return ParsedMomentPost(
        author=author,
        text="\n".join(caption_lines).strip(),
        time=time_str,
        media_type=media_type,
        media_count=media_count,
        interactions_loaded=bottom_complete and (post_dots is not None or time_box is not None),
        likes=likes,
        comments=comments,
        author_is_emoji=author_is_emoji,
        text_truncated=text_truncated,
        location=location_str,
        source=source_str,
        shared_title=shared_title,
        card_top=y_top,
        card_bottom=y_bot,
        avatar_rect=avatar_rect,
        dots_rect=post_dots,
        full_text_rect=full_text_rect,
        bottom_complete=bottom_complete,
        visual_sig=vis_sig,
    )


def parse_timeline_or_details_frame(
    image_1x: Image.Image,
    boxes: list[OCRTextBox],
    *,
    pane_x: float = 0.0,
    pane_right: float | None = None,
    is_details: bool = False,
    at_bottom: bool = False,
    self_nickname: str | None = None,
) -> TimelineFrameParse:
    """
    Parse one Moments Global Timeline viewport or single-post `Details` view into
    structured posts plus an optional `headless_tail` above the first avatar/hairline.
    """
    win_w, win_h = float(image_1x.width), float(image_1x.height)
    eff_right = min(win_w, float(pane_right)) if pane_right is not None else win_w
    pane_w = max(200.0, eff_right - pane_x)
    filtered_boxes = (
        [b for b in boxes if b.rect.x < eff_right - 4.0]
        if eff_right < win_w - 2.0
        else boxes
    )
    col_left, col_right = detect_moments_column_span(
        image_1x, pane_x, pane_w, filtered_boxes
    )

    cover_bottom: float | None = None
    detected_self: str | None = None
    self_av_rect: Rect | None = None
    if not is_details:
        cover_bottom, detected_self, self_av_rect = _detect_cover_banner(
            image_1x,
            filtered_boxes,
            pane_x,
            col_right,
            pane_right=eff_right,
        )
    eff_self = self_nickname or detected_self
    min_y = max(
        76.0 if is_details else 54.0,
        (cover_bottom + 2.0) if cover_bottom is not None else 54.0,
    )
    max_y = win_h - 6.0

    avatars = find_moments_avatars(image_1x, col_left, min_y, max_y)
    dots_list = find_moments_dots_pills(
        image_1x, col_left, col_right, min_y, max_y, boxes=filtered_boxes
    )
    hairlines = (
        []
        if is_details
        else find_horizontal_hairlines(image_1x, col_left, col_right, min_y, max_y)
    )

    if is_details:
        # `Details` (`详情`) displays a single Moment; exclude indented commenter avatars below `dots_rect`
        max_av_y = (dots_list[0].y + 8.0) if dots_list else max_y
        main_avs = [a for a in avatars if a.x <= col_left + 28.0 and a.y <= max_av_y]
        if main_avs:
            avatars = [main_avs[0]]
        elif dots_list:
            det_hdr = locate_details_header_and_back(filtered_boxes, eff_right)
            top_y = (det_hdr[0].rect.bottom + 24.0) if det_hdr is not None else 96.0
            avatars = [Rect(col_left, top_y, 40.0, 40.0)]
        else:
            avatars = []

    headless_tail: ParsedMomentPost | None = None
    first_boundary = min(
        [a.y - 12.0 for a in avatars] + [hy for hy in hairlines],
        default=max_y,
    )
    if (
        not is_details
        and (cover_bottom is None or cover_bottom < 240.0)
        and first_boundary > min_y + 24.0
    ):
        tail_cand = _parse_post_slice(
            image_1x,
            filtered_boxes,
            col_left=col_left,
            col_right=col_right,
            y_top=min_y,
            y_bot=first_boundary,
            avatar_rect=None,
            dots_list=dots_list,
            bottom_complete=(bool(avatars) or bool(hairlines) or at_bottom),
            self_nickname=eff_self,
        )
        has_footer_anchor = tail_cand is not None and (
            tail_cand.dots_rect is not None
            or bool(tail_cand.time)
            or bool(tail_cand.likes)
            or bool(tail_cand.comments)
        )
        if tail_cand is not None and (
            has_footer_anchor
            or (
                (cover_bottom is None or cover_bottom < 140.0)
                and (bool(tail_cand.text) or bool(tail_cand.location))
            )
        ):
            headless_tail = tail_cand

    posts: list[ParsedMomentPost] = []
    for idx, av in enumerate(avatars):
        y0 = max(min_y, av.y - 8.0)
        next_av_y = (avatars[idx + 1].y - 14.0) if (idx + 1 < len(avatars)) else None
        next_hl_y = next((hy for hy in hairlines if hy > av.bottom + 10.0 and (next_av_y is None or hy <= next_av_y + 16.0)), None)
        if next_hl_y is not None:
            y1 = next_hl_y
            complete = True
        elif next_av_y is not None:
            y1 = next_av_y
            complete = True
        else:
            y1 = max_y
            complete = is_details or at_bottom

        parsed = _parse_post_slice(
            image_1x,
            filtered_boxes,
            col_left=col_left,
            col_right=col_right,
            y_top=y0,
            y_bot=max_y if is_details else y1,
            avatar_rect=av,
            dots_list=dots_list,
            bottom_complete=True if is_details else complete,
            self_nickname=eff_self,
            is_details=is_details,
        )
        if parsed is not None:
            posts.append(parsed)
        if is_details:
            break

    return TimelineFrameParse(
        posts=posts,
        headless_tail=headless_tail,
        cover_bottom=cover_bottom,
        self_nickname=detected_self,
        self_avatar_rect=self_av_rect,
    )


def parse_details_overflow_comments(
    image_1x: Image.Image,
    boxes: list[OCRTextBox],
    *,
    pane_x: float = 0.0,
    pane_right: float | None = None,
    self_nickname: str | None = None,
) -> list[ParsedMomentComment]:
    """Parse comments from a scrolled `Details` viewport after `dots_rect` has scrolled above the header."""
    win_w, win_h = float(image_1x.width), float(image_1x.height)
    eff_right = min(win_w, float(pane_right)) if pane_right is not None else win_w
    pane_w = max(200.0, eff_right - pane_x)
    filtered_boxes = (
        [b for b in boxes if b.rect.x < eff_right - 4.0]
        if eff_right < win_w - 2.0
        else boxes
    )
    col_left, col_right = detect_moments_column_span(
        image_1x, pane_x, pane_w, filtered_boxes
    )
    dots_list = find_moments_dots_pills(
        image_1x, col_left, col_right, 76.0, win_h - 6.0, boxes=filtered_boxes
    )
    y0 = (dots_list[0].bottom + 4.0) if dots_list else 84.0
    _, cmts = _parse_interactions_block(
        image_1x,
        filtered_boxes,
        col_left,
        col_right,
        y0,
        win_h - 6.0,
        self_nickname=self_nickname,
        is_details=True,
    )
    return cmts


def _lines_fuzzy_same(a: str, b: str) -> bool:
    if a == b:
        return True
    ca = re.sub(r"[^\w\u4e00-\u9fff]+", "", a).casefold()
    cb = re.sub(r"[^\w\u4e00-\u9fff]+", "", b).casefold()
    if not ca or not cb:
        return a.strip() == b.strip()
    if ca == cb:
        return True
    return min(len(ca), len(cb)) >= 4 and SequenceMatcher(None, ca, cb).ratio() >= 0.80


def merge_headless_tail_into_post(
    pending: ParsedMomentPost, tail: ParsedMomentPost
) -> ParsedMomentPost:
    """Stitch a headless top-of-next-frame fragment onto a tall bottom-clipped `pending` post."""
    if tail.text:
        if not pending.text:
            pending.text = tail.text
        else:
            existing_lines = pending.text.splitlines()
            tail_lines = tail.text.splitlines()
            overlap_k = 0
            for k in range(min(len(existing_lines), len(tail_lines)), 0, -1):
                if all(
                    _lines_fuzzy_same(existing_lines[len(existing_lines) - k + j], tail_lines[j])
                    for j in range(k)
                ):
                    overlap_k = k
                    break
            for ln in tail_lines[overlap_k:]:
                if not any(_lines_fuzzy_same(ln, prev_ln) for prev_ln in existing_lines[-4:]):
                    existing_lines.append(ln)
            pending.text = "\n".join(existing_lines)
    if pending.media_type == "none" and tail.media_type != "none":
        pending.media_type = tail.media_type
        pending.media_count = tail.media_count
        pending.shared_title = pending.shared_title or tail.shared_title
    if not pending.location and tail.location:
        pending.location = tail.location
    if not pending.time and tail.time:
        pending.time = tail.time
        pending.source = pending.source or tail.source
    if tail.dots_rect is not None:
        pending.dots_rect = tail.dots_rect
    for lk in tail.likes:
        if lk not in pending.likes:
            pending.likes.append(lk)
    existing_cmts = {(c.author, c.reply_to, c.text): c for c in pending.comments}
    for c in tail.comments:
        key = (c.author, c.reply_to, c.text)
        if key not in existing_cmts:
            c.comment_index = len(pending.comments) + 1
            pending.comments.append(c)
            existing_cmts[key] = c
        else:
            # Refresh viewport coordinates to the newer frame
            existing_cmts[key].row_rect = c.row_rect
            existing_cmts[key].colon_x = c.colon_x
    if tail.bottom_complete:
        pending.bottom_complete = True
        pending.interactions_loaded = True
    return pending


def parse_album_frame(
    image_1x: Image.Image,
    boxes: list[OCRTextBox],
    *,
    owner_name: str = "",
    initial_year: str = "",
) -> AlbumFrameParse:
    """
    Parse a Specific User's Personal Moments Album (`Level 1` inside `'WeChat (Window)'`),
    handling `y >= 82pt` sticky-header exclusion, horizontal multi-tile `Pin` rows,
    baseline-merged date + city labels, stacked same-day items, and privacy notices.
    """
    win_w, win_h = float(image_1x.width), float(image_1x.height)
    album_left, split_x, album_right = detect_album_column_span(win_w)
    cover_bottom, cover_nick, _ = _detect_cover_banner(image_1x, boxes, 0.0, album_right)
    eff_owner = owner_name or cover_nick or ""
    min_y = max(82.0, (cover_bottom + 4.0) if cover_bottom is not None else 82.0)

    visibility_notice: str | None = None
    content_boxes: list[OCRTextBox] = []
    for b in boxes:
        if b.rect.center[1] < min_y:
            continue
        txt = b.text.strip()
        if not txt:
            continue
        if _VISIBILITY_NOTICE_RE.search(txt):
            visibility_notice = txt
            continue
        content_boxes.append(b)

    # 1. Left column: collect all `(y, year)` headers and exclude them from date/city boxes
    year_anchors: list[tuple[float, str]] = []
    for b in content_boxes:
        if b.rect.right <= split_x + 28.0 and _ALBUM_YEAR_RE.match(b.text.strip()):
            year_anchors.append((b.rect.y, re.sub(r"\D", "", b.text.strip())))
    year_anchors.sort(key=lambda it: it[0])
    last_year = year_anchors[-1][1] if year_anchors else initial_year

    def _year_for_y(y_pos: float) -> str:
        yr = initial_year
        for y_yr, yr_str in year_anchors:
            if y_yr <= y_pos + 24.0:
                yr = yr_str
            else:
                break
        return yr

    left_boxes = [
        b
        for b in content_boxes
        if album_left - 24.0 <= b.rect.x <= split_x + 6.0
        and b.rect.right <= split_x + 28.0
        and not _ALBUM_YEAR_RE.match(b.text.strip())
    ]
    # Merge baseline-offset date tokens (`19` 24pt + `Dec.` 13pt) within cy tolerance 12pt
    left_lines = _merge_row_boxes(left_boxes, cy_tol=12.0, max_gap=12.0)

    anchors: list[tuple[float, str, bool, str | None]] = []  # (y_top, label, is_pin, city)
    for lb in left_lines:
        raw_l = " ".join(lb.text.split()).strip()
        low_l = raw_l.lower().rstrip(".")
        if low_l in _PIN_LABELS:
            anchors.append((lb.rect.y, "Pinned", True, None))
        elif _ALBUM_DATE_RE.match(raw_l):
            eff_yr = _year_for_y(lb.rect.y)
            lbl = f"{eff_yr} {raw_l}".strip() if eff_yr and not raw_l.lower().startswith(("today", "yesterday", "今天", "昨天")) else raw_l
            anchors.append((lb.rect.y, lbl, False, None))
        elif anchors and not anchors[-1][2] and (lb.rect.y - anchors[-1][0]) <= 86.0:
            # City continuation below date (`Shenzhe` / `n City`)
            y_a, lbl_a, pin_a, city_a = anchors[-1]
            glued = f"{city_a}{raw_l}" if (city_a and city_a[-1:].isascii() and raw_l[:1].isascii() and raw_l[:1].islower()) else (f"{city_a} {raw_l}".strip() if city_a else raw_l)
            anchors[-1] = (y_a, lbl_a, pin_a, glued)

    # At the top of an Album (`cover_bottom is not None`), every valid post has a `Pin` or date anchor
    if cover_bottom is not None and not anchors:
        return AlbumFrameParse(
            posts=[],
            visibility_notice=visibility_notice,
            cover_bottom=cover_bottom,
            last_year=last_year,
        )

    # 2. Detect right-column visual blocks (`x in [split_x + 4 .. album_right]`)
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    px = rgb.load()
    assert px is not None
    bg_r, bg_g, bg_b = _sample_bg_rgb(rgb, max(0, int(album_left - 18)), max(84, int(min_y + 4)))

    rx0 = max(4, int(split_x + 4.0))
    rx1 = min(int(win_w) - 4, int(album_right))
    ry0 = max(82, int(min_y))
    ry1 = min(int(win_h) - 8, int(win_h - 6))

    posts: list[ParsedMomentPost] = []
    right_lines = _merge_row_boxes(
        [
            b
            for b in content_boxes
            if b.rect.x >= split_x + 2.0
            and b.rect.right <= album_right + 16.0
            and b.text.strip() not in {">", "›", "＞"}
        ],
        max_gap=14.0,
    )

    # Handle `Pin` horizontal multi-tile band first if present
    pin_anchor = next((a for a in anchors if a[2]), None)
    non_pin_y0 = ry0
    if pin_anchor is not None:
        pin_y0 = max(ry0, int(pin_anchor[0] - 28.0))
        next_non_pin = next((a[0] for a in anchors if not a[2] and a[0] > pin_anchor[0] + 30.0), float( pin_y0 + 170 ))
        pin_y1 = min(ry1, int(min(pin_y0 + 175.0, next_non_pin - 18.0)))
        non_pin_y0 = max(ry0, pin_y1 + 8)
        # Segment horizontal square tiles (`~136..145pt`, separated by `4..8pt` gutters) across `[rx0 .. rx1 - 32]`
        bg_rgb = (bg_r, bg_g, bg_b)
        col_hit_counts: dict[int, int] = {}
        active_cols: list[int] = []
        for xx in range(rx0, max(rx0 + 1, rx1 - 32)):
            col_hits = sum(
                1
                for yy in range(pin_y0, pin_y1, 3)
                if max(abs(px[xx, yy][i] - bg_rgb[i]) for i in range(3)) >= 7
            )
            col_hit_counts[xx] = col_hits
            if col_hits >= 12:
                active_cols.append(xx)
        raw_x_spans: list[tuple[int, int]] = []
        for xx in active_cols:
            if not raw_x_spans or xx - raw_x_spans[-1][1] > 2:
                raw_x_spans.append((xx, xx))
            else:
                raw_x_spans[-1] = (raw_x_spans[-1][0], xx)
        x_spans: list[tuple[int, int]] = []
        for sx0, sx1 in raw_x_spans:
            span_w = sx1 - sx0 + 1
            if span_w >= 196:
                n_tiles = max(2, min(4, int(round((span_w + 4) / 142.0))))
                cuts = [sx0]
                for k in range(1, n_tiles):
                    ideal = int(round(sx0 + (span_w * k) / n_tiles))
                    lo_c = max(cuts[-1] + 72, ideal - 16)
                    hi_c = min(sx1 - 72, ideal + 16)
                    cut_x = (
                        min(range(lo_c, hi_c + 1), key=lambda cx: col_hit_counts.get(cx, 0))
                        if lo_c <= hi_c
                        else ideal
                    )
                    cuts.append(cut_x)
                cuts.append(sx1 + 2)
                for k in range(len(cuts) - 1):
                    c0 = cuts[k] + (2 if k > 0 else 0)
                    c1 = cuts[k + 1] - 2
                    if c1 - c0 >= 70:
                        x_spans.append((c0, c1))
            else:
                x_spans.append((sx0, sx1))
        pin_ord = 0
        for sx0, sx1 in x_spans:
            if (sx1 - sx0) < 70:
                continue
            active_tys = [
                yy
                for yy in range(pin_y0, pin_y1, 2)
                if any(
                    max(abs(px[xx, yy][0] - bg_r), abs(px[xx, yy][1] - bg_g), abs(px[xx, yy][2] - bg_b)) >= 7
                    for xx in range(sx0, min(int(win_w) - 2, sx1 + 1), 4)
                )
            ]
            ty0 = active_tys[0] if active_tys else pin_y0
            ty1 = (active_tys[-1] + 2) if active_tys else pin_y1
            tile_r = Rect(float(sx0), float(ty0), float(sx1 - sx0 + 2), float(max(60, ty1 - ty0)))
            tile_txt_boxes = [
                b for b in right_lines if tile_r.x - 6.0 <= b.rect.center[0] <= tile_r.right + 6.0 and tile_r.y - 6.0 <= b.rect.center[1] <= tile_r.bottom + 6.0
            ]
            t_str = "\n".join(b.text.strip() for b in tile_txt_boxes if b.text.strip()).strip()
            m_type: MomentMediaType = "video" if _has_center_video_play_badge(rgb, tile_r) else ("none" if t_str and (sx1 - sx0) <= 155 and not _tile_has_photo_variance(rgb, tile_r, bg_r, bg_g, bg_b) else "image")
            posts.append(
                ParsedMomentPost(
                    author=eff_owner,
                    text=t_str if m_type == "none" else "",
                    time="Pinned",
                    media_type=m_type,
                    media_count=0 if m_type == "none" else 1,
                    interactions_loaded=False,
                    pinned=True,
                    card_top=tile_r.y,
                    card_bottom=tile_r.bottom,
                    detail_click_pt=(tile_r.x + 18.0, tile_r.y + 18.0),
                    pin_index=pin_ord,
                    visual_sig=compute_region_signature(rgb, tile_r, grid_size=(16, 16)),
                )
            )
            pin_ord += 1

    # Segment vertical post rows below `non_pin_y0`
    bg_rgb_rows = (bg_r, bg_g, bg_b)
    row_bands: list[tuple[int, int, int, int]] = []
    cur_band: list[tuple[int, int, int]] = []
    for yy in range(non_pin_y0, ry1, 2):
        xs = [
            xx
            for xx in range(rx0, rx1, 3)
            if max(abs(px[xx, yy][i] - bg_rgb_rows[i]) for i in range(3)) >= 7
        ]
        if len(xs) >= 8:
            if cur_band and (yy - cur_band[-1][0]) > 10:
                row_bands.append((cur_band[0][0], cur_band[-1][0], min(i[1] for i in cur_band), max(i[2] for i in cur_band)))
                cur_band = []
            cur_band.append((yy, xs[0], xs[-1]))
    if cur_band:
        row_bands.append((cur_band[0][0], cur_band[-1][0], min(i[1] for i in cur_band), max(i[2] for i in cur_band)))

    date_anchors = [a for a in anchors if not a[2]]
    for by0, by1, bx0, bx1 in row_bands:
        bh = float(by1 - by0 + 2)
        bw = float(bx1 - bx0 + 2)
        if bh < 34.0 or bw < 80.0:
            continue
        band_r = Rect(float(bx0), float(by0), bw, bh)
        matched_anchor = None
        for a in date_anchors:
            if a[0] <= by0 + 36.0:
                matched_anchor = a
            else:
                break
        date_lbl = matched_anchor[1] if matched_anchor is not None else ""
        city_lbl = matched_anchor[3] if matched_anchor is not None else None
        if cover_bottom is not None and not date_lbl:
            continue

        in_row = [
            b
            for b in right_lines
            if by0 - 8.0 <= b.rect.center[1] <= by1 + 8.0
        ]
        caption_boxes = [b for b in in_row if b.rect.x >= split_x + 125.0]
        pure_bar_boxes = [b for b in in_row if b.rect.x < split_x + 46.0]
        link_bar_boxes = [b for b in in_row if split_x + 46.0 <= b.rect.x < split_x + 125.0]

        # Distinguish wide shaded text/link card (`34..92pt` tall, unclipped at bottom) vs `[140x140 thumb] + caption`
        not_bottom_clipped = by1 < (win_h - 14.0)
        is_wide_bar = not_bottom_clipped and 34.0 <= bh <= 92.0 and bw >= (rx1 - rx0) * 0.66
        if is_wide_bar and pure_bar_boxes and not caption_boxes:
            full_bar_txt = "\n".join(b.text.strip() for b in in_row if b.text.strip()).strip()
            posts.append(
                ParsedMomentPost(
                    author=eff_owner,
                    text=full_bar_txt,
                    time=date_lbl,
                    media_type="none",
                    media_count=0,
                    interactions_loaded=False,
                    location=city_lbl,
                    card_top=band_r.y,
                    card_bottom=band_r.bottom,
                    detail_click_pt=(band_r.x + 28.0, band_r.center[1]),
                    visual_sig=compute_region_signature(rgb, band_r, grid_size=(16, 16)),
                )
            )
            continue

        if is_wide_bar and not pure_bar_boxes and (link_bar_boxes or caption_boxes):
            # Link share bar (`[44x44 left thumb] [Link title at x >= split_x + 46]`)
            link_src = link_bar_boxes if link_bar_boxes else caption_boxes
            link_title = " ".join(b.text.strip() for b in link_src if b.text.strip()).strip()
            posts.append(
                ParsedMomentPost(
                    author=eff_owner,
                    text="",
                    time=date_lbl,
                    media_type="link",
                    media_count=1,
                    interactions_loaded=False,
                    location=city_lbl,
                    shared_title=link_title or None,
                    card_top=band_r.y,
                    card_bottom=band_r.bottom,
                    detail_click_pt=None,  # Pure link bar opens web tab rather than Details
                    visual_sig=compute_region_signature(rgb, band_r, grid_size=(16, 16)),
                )
            )
            continue

        thumb_side = min(148.0, bw, bh)
        thumb_r = Rect(float(bx0), float(by0), thumb_side, thumb_side)
        is_vid = _has_center_video_play_badge(rgb, thumb_r)
        cap_txt = "\n".join(b.text.strip() for b in caption_boxes if b.text.strip()).strip()
        click_pt = (
            caption_boxes[0].rect.center
            if caption_boxes
            else (thumb_r.x + 16.0, thumb_r.y + 16.0)
        )
        posts.append(
            ParsedMomentPost(
                author=eff_owner,
                text=cap_txt,
                time=date_lbl,
                media_type="video" if is_vid else "image",
                media_count=1,
                interactions_loaded=False,
                location=city_lbl,
                card_top=band_r.y,
                card_bottom=band_r.bottom,
                detail_click_pt=click_pt,
                visual_sig=compute_region_signature(rgb, thumb_r, grid_size=(16, 16)),
            )
        )

    return AlbumFrameParse(
        posts=posts,
        visibility_notice=visibility_notice,
        cover_bottom=cover_bottom,
        last_year=last_year,
    )


def _tile_has_photo_variance(
    rgb: Image.Image, rect: Rect, bg_r: int, bg_g: int, bg_b: int
) -> bool:
    c = rect.clamp(float(rgb.width), float(rgb.height))
    px = rgb.load()
    assert px is not None
    colorful = 0
    for yy in range(int(c.y) + 8, int(c.bottom) - 8, 6):
        for xx in range(int(c.x) + 8, int(c.right) - 8, 6):
            r, g, b = px[xx, yy]
            if max(abs(r - g), abs(g - b), abs(r - b)) >= 22 and max(abs(r - bg_r), abs(g - bg_g), abs(b - bg_b)) >= 28:
                colorful += 1
    return colorful >= 5


def locate_details_header_and_back(
    boxes: list[OCRTextBox], win_w: float
) -> tuple[OCRTextBox, tuple[float, float]] | None:
    """Locate centered `'Details'` / `'详情'` header and return `(header_box, back_click_pt)`."""
    for b in _merge_row_boxes(boxes, max_gap=10.0):
        t = b.text.strip().lower()
        if (
            t in _DETAILS_HEADER_LABELS
            and 36.0 <= b.rect.center[1] <= 98.0
            and abs(b.rect.center[0] - win_w * 0.5) <= win_w * 0.24
        ):
            return (b, (26.0, b.rect.center[1]))
    return None


def locate_pinned_list_header_and_back(
    boxes: list[OCRTextBox], win_w: float
) -> tuple[OCRTextBox, tuple[float, float]] | None:
    """Locate centered `'My Pinned Posts'` / `"<Name>'s Pinned Posts"` / `'...的置顶'` header and `<` Back point."""
    for b in _merge_row_boxes(boxes, max_gap=10.0):
        t = b.text.strip().lower()
        is_pin_hdr = (
            t in _PINNED_LIST_HEADER_LABELS
            or "pinned post" in t
            or "pinned moment" in t
            or t.endswith(("的置顶", "的置頂", "置顶的朋友圈", "置頂的朋友圈"))
        )
        if (
            is_pin_hdr
            and 36.0 <= b.rect.center[1] <= 98.0
            and abs(b.rect.center[0] - win_w * 0.5) <= win_w * 0.34
        ):
            return (b, (26.0, b.rect.center[1]))
    return None


def parse_action_popover_pill(
    boxes: list[OCRTextBox], pill_width: float
) -> tuple[bool, Rect, Rect | None] | None:
    """
    Parse the `layer=3` `~253x37pt` `••` action popover into
    `(already_liked, like_or_cancel_rect, comment_rect_or_none)`.
    """
    already_liked: bool | None = None
    like_rect: Rect | None = None
    cmt_rect: Rect | None = None
    mid_x = pill_width * 0.5
    for b in _merge_row_boxes(boxes, max_gap=10.0):
        low = b.text.strip().lower()
        if b.rect.center[0] <= mid_x + 12.0:
            if any(k == low or k in low.split() for k in _LIKE_PILL_LABELS) or "赞" in low or "讚" in low:
                already_liked = False
                like_rect = b.rect
            elif any(k == low or k in low.split() for k in _CANCEL_LIKE_PILL_LABELS) or "取消" in low:
                already_liked = True
                like_rect = b.rect
        if b.rect.center[0] >= mid_x - 12.0:
            if any(k in low for k in _COMMENT_PILL_LABELS):
                cmt_rect = b.rect
    if already_liked is None or like_rect is None:
        return None
    return (already_liked, like_rect, cmt_rect)


def locate_inline_comment_composer(
    image_1x: Image.Image,
    boxes: list[OCRTextBox],
    *,
    min_y: float,
    col_left: float,
    col_right: float,
) -> tuple[Rect, Rect, bool, str | None] | None:
    """
    Locate the inline `1px` green-bordered Moments Comment composer box below `min_y`,
    returning `(composer_rect, send_btn_rect, send_is_green, placeholder_text)`.
    """
    rgb = image_1x if image_1x.mode == "RGB" else image_1x.convert("RGB")
    w, h = rgb.size
    send_box = next(
        (
            b
            for b in _merge_row_boxes(boxes, max_gap=8.0)
            if b.rect.center[1] >= max(50.0, min_y)
            and col_left + 140.0 <= b.rect.center[0] <= col_right + 28.0
            and b.text.strip().lower() in _SEND_BTN_LABELS
        ),
        None,
    )
    if send_box is None:
        return None

    # Scan with step=1 around `send_box` for the `1px` WeChat-green border rails
    sx0 = max(4, int(col_left))
    sx1 = min(w - 4, int(col_right + 24.0))
    sy0 = max(48, int(max(min_y - 12.0, send_box.rect.y - 180.0)))
    sy1 = min(h - 4, int(send_box.rect.bottom + 24.0))
    green_hits, _ = count_wechat_green_in_rect(
        rgb, Rect(float(sx0), float(sy0), float(sx1 - sx0), float(sy1 - sy0)), step_x=1, step_y=1
    )
    if green_hits < 24:
        return None

    # Locate the actual top horizontal 1px WeChat-green border rail of the inline composer
    top_scan_y0 = max(48, int(max(min_y - 4.0, send_box.rect.y - 130.0)))
    top_scan_y1 = max(top_scan_y0 + 1, int(send_box.rect.y - 10.0))
    top_green_y: float | None = None
    for gy in range(top_scan_y0, top_scan_y1):
        row_g, _ = count_wechat_green_in_rect(
            rgb,
            Rect(float(max(sx0, int(col_left + 36.0))), float(gy), float(max(40, sx1 - max(sx0, int(col_left + 36.0)))), 2.0),
            step_x=2,
            step_y=1,
        )
        if row_g >= 18:
            top_green_y = float(gy)
            break

    comp_y0 = top_green_y if top_green_y is not None else max(min_y, send_box.rect.y - 52.0)
    comp_rect = Rect(
        col_left + 44.0,
        comp_y0,
        max(180.0, send_box.rect.right + 12.0 - (col_left + 44.0)),
        max(42.0, send_box.rect.bottom + 10.0 - comp_y0),
    )
    btn_pad_rect = Rect(
        max(0.0, send_box.rect.x - 10.0),
        max(0.0, send_box.rect.y - 6.0),
        send_box.rect.width + 20.0,
        send_box.rect.height + 12.0,
    )
    btn_green, _ = count_wechat_green_in_rect(rgb, btn_pad_rect, step_x=1, step_y=1)
    placeholder_boxes = [
        b
        for b in _merge_row_boxes(boxes, max_gap=10.0)
        if comp_rect.y - 2.0 <= b.rect.center[1] <= send_box.rect.y - 2.0
        and comp_rect.x - 8.0 <= b.rect.x <= send_box.rect.x - 20.0
    ]
    ph_txt = " ".join(b.text.strip() for b in placeholder_boxes if b.text.strip()).strip() or None
    return (comp_rect, btn_pad_rect, btn_green >= 8, ph_txt)


def find_delete_comment_boxes(boxes: list[OCRTextBox]) -> list[Rect]:
    """Return bounding rects of any `'Delete'` / `'删除'` action boxes."""
    found: list[Rect] = []
    for b in _merge_row_boxes(boxes, max_gap=8.0):
        t = b.text.strip().lower()
        if t in _DELETE_GUARD_LABELS or any(lbl in t for lbl in ("delete comment", "删除评论", "刪除評論")):
            found.append(b.rect)
    return found


def has_delete_comment_prompt(boxes: list[OCRTextBox]) -> bool:
    """Return True if any OCR box displays a `'Delete'` / `'删除'` comment action."""
    return bool(find_delete_comment_boxes(boxes))


def _norm_match_text(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().casefold()


def moment_author_matches(post: ParsedMomentPost, requested_author: str | None) -> bool:
    if requested_author is None:
        return True
    req = requested_author.strip()
    if not req:
        return True
    if _EMOJI_GROUP_RE.fullmatch(req) is not None:
        return post.author_is_emoji or req in post.author
    if not post.author:
        return False
    if is_same_chat_name(post.author, req, allow_file_transfer_alias=False):
        return True
    if _EMOJI_CLUSTER_RE.search(req):
        if matches_emoji_ocr_chat_title(post.author, req):
            return True
        lit_core = re.sub(r"\s+", "", _EMOJI_GROUP_RE.sub("", req)).casefold()
        cand_core = re.sub(r"\s+", "", post.author).casefold()
        if 1 <= len(lit_core) < 3 and lit_core in cand_core and len(cand_core) <= len(lit_core) + 2:
            return True
    return False


def moment_matches_filter(
    post: ParsedMomentPost,
    *,
    query: str | None = None,
    author: str | None = None,
) -> bool:
    if not moment_author_matches(post, author):
        return False
    if query is None:
        return True
    nq = _norm_match_text(query)
    nq_ns = nq.replace(" ", "")
    for hay in (post.text, post.shared_title or "", post.location or "", post.time):
        nh = _norm_match_text(hay)
        if not nh:
            continue
        if nq in nh or (len(nq_ns) >= 2 and nq_ns in nh.replace(" ", "")):
            return True
    return False


def match_target_comment(
    comments: list[ParsedMomentComment],
    *,
    reply_to_author: str | None = None,
    reply_to_query: str | None = None,
    comment_index: int | None = None,
    comment_occurrence: int = 1,
) -> ParsedMomentComment | None:
    def _cmt_author_ok(c: ParsedMomentComment) -> bool:
        if reply_to_author is None:
            return True
        req = reply_to_author.strip()
        if _EMOJI_GROUP_RE.fullmatch(req) is not None:
            return c.author_is_emoji or req in c.author
        return bool(c.author) and is_same_chat_name(c.author, req, allow_file_transfer_alias=False)

    def _cmt_query_ok(c: ParsedMomentComment) -> bool:
        if reply_to_query is None:
            return True
        nq = _norm_match_text(reply_to_query)
        nh = _norm_match_text(c.text)
        return bool(nh) and (nq in nh or nq.replace(" ", "") in nh.replace(" ", ""))

    if comment_index is not None:
        if comment_index < 1 or comment_index > len(comments):
            return None
        cand = comments[comment_index - 1]
        if not _cmt_author_ok(cand) or not _cmt_query_ok(cand):
            return None
        return cand

    hits = [c for c in comments if _cmt_author_ok(c) and _cmt_query_ok(c)]
    if comment_occurrence > len(hits):
        return None
    return hits[comment_occurrence - 1]
