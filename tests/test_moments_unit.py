from __future__ import annotations

from contextlib import ExitStack, contextmanager
from typing import Any

from PIL import Image, ImageDraw
import pytest

from conftest import make_snapshot
import wechat_mcp.moments_navigation as nav_mod
from wechat_mcp.moments_navigation import MomentsSession, close_moments_session
from wechat_mcp.moments_vision import (
    MomentsError,
    ParsedMomentComment,
    ParsedMomentPost,
    detect_album_column_span,
    detect_moments_column_span,
    has_delete_comment_prompt,
    locate_details_header_and_back,
    locate_inline_comment_composer,
    match_target_comment,
    merge_headless_tail_into_post,
    moment_matches_filter,
    parse_action_popover_pill,
    parse_album_frame,
    parse_timeline_or_details_frame,
    validate_interact_moment_arguments,
    validate_read_moments_arguments,
)
import wechat_mcp.moments_workflow as wf_mod
from wechat_mcp.moments_workflow import (
    interact_moment_workflow,
    read_moments_workflow,
)
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot, ocr_region_banded


def _box(text: str, x: float, y: float, w: float, h: float = 16.0) -> OCRTextBox:
    return OCRTextBox(text=text, rect=Rect(x, y, w, h), confidence=0.98)


def _paint_rect(
    img: Image.Image,
    rect: Rect,
    rgb: tuple[int, int, int],
) -> None:
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        [
            int(rect.x),
            int(rect.y),
            max(int(rect.x), int(rect.right) - 1),
            max(int(rect.y), int(rect.bottom) - 1),
        ],
        fill=rgb,
    )


def _paint_steel_blue_box(img: Image.Image, rect: Rect) -> None:
    _paint_rect(img, rect, (87, 107, 149))


def _paint_avatar(img: Image.Image, x: float, y: float, size: float = 38.0) -> Rect:
    r = Rect(x, y, size, size)
    _paint_rect(img, r, (165, 120, 88))
    return r


def _paint_dots_pill(img: Image.Image, x: float, y: float) -> Rect:
    pill = Rect(x, y, 32.0, 20.0)
    _paint_rect(img, pill, (46, 46, 48))
    draw = ImageDraw.Draw(img)
    cy = int(y + 10)
    draw.rectangle([int(x + 9), cy - 1, int(x + 12), cy + 1], fill=(155, 162, 180))
    draw.rectangle([int(x + 19), cy - 1, int(x + 22), cy + 1], fill=(155, 162, 180))
    return pill


def _paint_hairline(
    img: Image.Image, x0: float, x1: float, y: float, rgb: tuple[int, int, int] = (44, 44, 44)
) -> None:
    draw = ImageDraw.Draw(img)
    draw.line([(int(x0), int(y)), (int(x1), int(y))], fill=rgb, width=1)


def _paint_green_composer(
    img: Image.Image,
    comp_rect: Rect,
    send_rect: Rect,
    *,
    send_enabled: bool,
) -> None:
    draw = ImageDraw.Draw(img)
    green = (7, 193, 96)
    draw.rectangle(
        [
            int(comp_rect.x),
            int(comp_rect.y),
            int(comp_rect.right),
            int(comp_rect.bottom),
        ],
        outline=green,
        width=1,
    )
    btn_fill = green if send_enabled else (55, 55, 55)
    _paint_rect(img, send_rect, btn_fill)


# ---------------------------------------------------------------------------
# 1. Argument Validation Tests
# ---------------------------------------------------------------------------


def test_validate_read_and_interact_moment_arguments() -> None:
    r_tl = validate_read_moments_arguments()
    assert r_tl.scope == "timeline"
    assert r_tl.chat_name is None
    assert r_tl.limit == 10
    assert r_tl.offset == 0
    assert r_tl.include_interactions is True

    r_contact = validate_read_moments_arguments(
        chat_name="  AA929  ", limit=5, offset=10, include_interactions=False
    )
    assert r_contact.scope == "contact"
    assert r_contact.chat_name == "AA929"
    assert r_contact.limit == 5
    assert r_contact.offset == 10
    assert r_contact.include_interactions is False

    r_self = validate_read_moments_arguments(scope="self")
    assert r_self.scope == "self"
    assert r_self.chat_name is None

    for bad_read in (
        {"scope": "timeline", "chat_name": "Alice"},
        {"scope": "self", "chat_name": "Alice"},
        {"scope": "contact", "chat_name": None},
        {"chat_name": "   "},
        {"scope": "invalid"},
        {"limit": 0},
        {"limit": 31},
        {"limit": True},
        {"offset": -1},
        {"offset": False},
        {"include_interactions": "yes"},
    ):
        with pytest.raises(MomentsError) as exc_info:
            validate_read_moments_arguments(**bad_read)  # type: ignore[arg-type]
        assert exc_info.value.error_code == "invalid_argument"

    im_ok = validate_interact_moment_arguments(
        action="reply_comment",
        chat_name="Alice",
        query="mountain",
        comment_text="  So cool!  ",
        reply_to_author="Bob",
        confirm=False,
    )
    assert im_ok.scope == "contact"
    assert im_ok.chat_name == "Alice"
    assert im_ok.comment_text == "So cool!"
    assert im_ok.confirm is False

    for bad_im in (
        {"action": "share"},
        {"action": "like"},  # timeline requires author or query
        {"action": "like", "author": "🎃"},  # pure-emoji author on timeline requires query
        {"action": "like", "chat_name": "Alice", "author": "Alice"},  # author invalid on contact scope
        {"action": "like", "author": "Alice", "comment_text": "no text allowed"},
        {"action": "comment", "author": "Alice"},  # missing comment_text
        {"action": "comment", "author": "Alice", "comment_text": "hi", "reply_to_author": "Bob"},
        {"action": "reply_comment", "author": "Alice", "comment_text": "hi"},  # missing reply selector
        {"action": "like", "author": "Alice", "confirm": "true"},
        {"action": "like", "author": "Alice", "occurrence": 0},
    ):
        with pytest.raises(MomentsError) as exc_info:
            validate_interact_moment_arguments(**bad_im)  # type: ignore[arg-type]
        assert exc_info.value.error_code == "invalid_argument"


# ---------------------------------------------------------------------------
# 2. Banded OCR Tests (`ocr_region_banded` for tall portrait windows)
# ---------------------------------------------------------------------------


def test_ocr_region_banded_skips_solid_bands_and_deduplicates_seam() -> None:
    # Tall 1080x1879 portrait snapshot with content at top (y=120), seam (y=565), and bottom (y=1720);
    # middle band [1056..1656] is uniform dark background and should be skipped without calling OCR.
    img = Image.new("RGB", (1080, 1879), (25, 25, 25))
    _paint_rect(img, Rect(300, 118, 220, 20), (220, 220, 220))
    _paint_rect(img, Rect(300, 560, 240, 22), (220, 220, 220))
    _paint_rect(img, Rect(300, 1715, 200, 20), (220, 220, 220))
    snap = make_snapshot(img, window_id=901, title="WeChat (Window)")

    called_bands: list[tuple[float, float]] = []

    def fake_ocr(_snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        assert region is not None
        called_bands.append((region.y, region.bottom))
        out: list[OCRTextBox] = []
        if region.y <= 125 <= region.bottom:
            out.append(_box("Details", 510, 62, 60, 18))
            out.append(_box("Top caption", 300, 120, 180, 18))
        if region.y <= 568 <= region.bottom:
            # First band clips bottom of seam line slightly; second band sees full line
            h = 12.0 if region.y == 0.0 else 18.0
            txt = "Seam frag" if region.y == 0.0 else "Seam full text"
            out.append(_box(txt, 300, 562, 200, h))
        if region.y <= 1722 <= region.bottom:
            out.append(_box("Bottom comment", 300, 1716, 190, 18))
        return out

    boxes = ocr_region_banded(snap, band_height=600.0, overlap=72.0, ocr_fn=fake_ocr)
    texts = [b.text for b in boxes]
    assert "Details" in texts
    assert "Top caption" in texts
    assert "Seam full text" in texts
    assert "Seam frag" not in texts
    assert "Bottom comment" in texts
    # Uniform middle band (~1056..1656) was skipped!
    assert len(called_bands) == 3

    # Fast path <= 700pt calls ocr_fn once directly
    short_snap = make_snapshot(Image.new("RGB", (936, 680), (25, 25, 25)))
    fast_calls = 0

    def fast_ocr(_s: WindowSnapshot, _r: Rect | None = None) -> list[OCRTextBox]:
        nonlocal fast_calls
        fast_calls += 1
        return [_box("Fast", 100, 100, 50, 16)]

    assert [b.text for b in ocr_region_banded(short_snap, ocr_fn=fast_ocr)] == ["Fast"]
    assert fast_calls == 1


# ---------------------------------------------------------------------------
# 3. Timeline / Details Parsing & Cross-Frame Tall-Post Stitching
# ---------------------------------------------------------------------------


def test_parse_timeline_filters_ads_isolates_screenshots_and_parses_threads() -> None:
    # 1080x1350 wide standalone/embedded Moments view (centered ~512pt column around x=540)
    img = Image.new("RGB", (1080, 1350), (25, 25, 25))
    col_left, col_right = detect_moments_column_span(img, 0.0, 1080.0, [])
    assert 240.0 <= col_left <= 290.0
    assert 790.0 <= col_right <= 840.0

    # Post 1 (y=110..440): Pure-emoji author (no OCR author box), caption + screenshot with internal OCR noise,
    # location, timestamp, dots pill, comma-separated likes (with '、' inside one remark), and reply chain + URL wrap.
    av1 = _paint_avatar(img, col_left + 8, 115)
    shot_rect = Rect(av1.right + 14, 175, 210, 130)
    _paint_rect(img, shot_rect, (235, 238, 245))  # bright screenshot block
    dots1 = _paint_dots_pill(img, col_right - 40, 336)
    _paint_hairline(img, col_left + 12, col_right - 12, 462)

    like_box = _box("♡ 张三、北院, Alice，Bob", av1.right + 18, 368, 260, 16)
    _paint_steel_blue_box(img, like_box.rect)

    cmt1_author = _box("Bob", av1.right + 18, 394, 34, 16)
    _paint_steel_blue_box(img, cmt1_author.rect)
    cmt1_rest = _box(": Check https://example.com", av1.right + 54, 394, 210, 16)
    cmt1_wrap = _box("https://example.com:8080/docs", av1.right + 18, 414, 235, 16)  # wrapped URL with ':'!
    cmt2_emoji = _box("Reply Bob: Thanks!", av1.right + 38, 436, 160, 16)  # emoji-indented author!

    # Post 2 (y=480..620): Sponsored ad card -> must be filtered out!
    av_ad = _paint_avatar(img, col_left + 8, 482)
    ad_author = _box(" gameBrand ", av_ad.right + 12, 484, 95, 16)
    _paint_steel_blue_box(img, ad_author.rect)
    ad_badge = _box("Sponsored", col_right - 95, 484, 82, 16)
    _paint_hairline(img, col_left + 12, col_right - 12, 625)

    # Post 3 (y=645..820): Normal author with 'Full Text' + horizontal link share card + self comment
    av3 = _paint_avatar(img, col_left + 8, 648)
    p3_author = _box("Alice", av3.right + 12, 650, 52, 16)
    _paint_steel_blue_box(img, p3_author.rect)
    link_bar = Rect(av3.right + 12, 718, (col_right - av3.right - 24), 48)
    _paint_rect(img, link_bar, (42, 42, 44))
    dots3 = _paint_dots_pill(img, col_right - 40, 776)
    self_cmt_author = _box("MyNick", av3.right + 18, 804, 58, 16)
    _paint_steel_blue_box(img, self_cmt_author.rect)
    self_cmt_body = _box(": My own note", av3.right + 78, 804, 110, 16)
    _paint_hairline(img, col_left + 12, col_right - 12, 840)

    boxes = [
        _box("Real post caption", av1.right + 14, 146, 160, 16),
        _box("SCREENSHOT INTERNAL NOISE", shot_rect.x + 18, shot_rect.y + 48, 170, 16),
        _box("Beijing · Haidian", av1.right + 14, 314, 130, 14),
        _box("2 hours ago", av1.right + 14, 338, 92, 15),
        like_box,
        cmt1_author,
        cmt1_rest,
        cmt1_wrap,
        cmt2_emoji,
        ad_author,
        ad_badge,
        _box("Buy our product now", av_ad.right + 12, 520, 180, 16),
        p3_author,
        _box("Long essay intro", av3.right + 12, 674, 150, 16),
        _box("Full Text", av3.right + 12, 694, 72, 15),
        _box("ACL 2027 Call for Papers", link_bar.x + 54, link_bar.y + 15, 220, 16),
        _box("Yesterday ·公众号", av3.right + 12, 778, 135, 15),
        self_cmt_author,
        self_cmt_body,
    ]
    assert dots1.width == 32.0 and dots3.width == 32.0

    parsed = parse_timeline_or_details_frame(
        img, boxes, pane_x=0.0, is_details=False, at_bottom=True, self_nickname="MyNick"
    )
    assert len(parsed.posts) == 2  # Sponsored ad excluded!

    p1, p3 = parsed.posts
    assert p1.author == ""
    assert p1.author_is_emoji is True
    assert p1.text == "Real post caption"  # Screenshot internal OCR noise excluded!
    assert p1.media_type == "image"
    assert p1.location == "Beijing · Haidian"
    assert p1.time == "2 hours ago"
    assert p1.likes == ["张三、北院", "Alice", "Bob"]  # '、' preserved inside single contact remark!
    assert len(p1.comments) == 2
    assert p1.comments[0].author == "Bob"
    assert p1.comments[0].reply_to is None
    assert "https://example.com:8080/docs" in p1.comments[0].text
    assert p1.comments[1].author == ""
    assert p1.comments[1].author_is_emoji is True
    assert p1.comments[1].reply_to == "Bob"
    assert p1.comments[1].text == "Thanks!"

    assert p3.author == "Alice"
    assert p3.text_truncated is True
    assert p3.full_text_rect is not None
    assert p3.media_type == "link"
    assert p3.shared_title == "ACL 2027 Call for Papers"
    assert p3.time == "Yesterday"
    assert p3.source == "公众号"
    assert len(p3.comments) == 1
    assert p3.comments[0].is_self is True


def test_parse_details_two_line_timestamped_comments_and_self_reply() -> None:
    img = Image.new("RGB", (1080, 900), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(img, 0.0, 1080.0, [])
    av = _paint_avatar(img, col_l + 8, 120)
    auth = _box("邦邦", av.right + 12, 122, 48, 16)
    _paint_steel_blue_box(img, auth.rect)
    _paint_dots_pill(img, col_r - 40, 210)
    c1_hdr_a = _box("李文骢", av.right + 28, 252, 54, 15)
    _paint_steel_blue_box(img, c1_hdr_a.rect)
    c2_hdr_a = _box("邦邦", av.right + 28, 298, 42, 15)
    _paint_steel_blue_box(img, c2_hdr_a.rect)

    boxes = [
        _box("Details", 514, 63, 52, 16),
        auth,
        _box("1000天快乐！", av.right + 12, 152, 120, 16),
        _box("2024-11-7 11:13", av.right + 12, 212, 124, 15),
        c1_hdr_a,
        _box("2024-11-7 11:19", col_r - 130, 252, 118, 14),
        _box("结芬！", av.right + 28, 272, 56, 16),
        c2_hdr_a,
        _box("2024-11-7 13:08", col_r - 130, 298, 118, 14),
        _box("Reply 李文骢: 台台你是见证官", av.right + 28, 318, 210, 16),
    ]
    parsed = parse_timeline_or_details_frame(
        img, boxes, pane_x=0.0, is_details=True, at_bottom=True, self_nickname="邦邦"
    )
    assert len(parsed.posts) == 1
    cmts = parsed.posts[0].comments
    assert len(cmts) == 2
    assert cmts[0].author == "李文骢"
    assert cmts[0].reply_to is None
    assert cmts[0].text == "结芬！"
    assert cmts[0].is_self is False

    assert cmts[1].author == "邦邦"
    assert cmts[1].reply_to == "李文骢"
    assert cmts[1].text == "台台你是见证官"
    assert cmts[1].is_self is True


def test_cross_frame_headless_tail_merging() -> None:
    # Frame 1: bottom-clipped tall post (has avatar + author + first paragraph, no footer/dots yet)
    img1 = Image.new("RGB", (936, 700), (25, 25, 25))
    col_l, _ = detect_moments_column_span(img1, 300.0, 636.0, [])
    av = _paint_avatar(img1, col_l + 8, 120)
    auth = _box("ProfWang", av.right + 12, 122, 85, 16)
    _paint_steel_blue_box(img1, auth.rect)
    b1 = [auth, _box("Paragraph 1 of tall post", av.right + 12, 155, 220, 16)]
    f1 = parse_timeline_or_details_frame(img1, b1, pane_x=300.0, at_bottom=False)
    assert len(f1.posts) == 1
    assert f1.posts[0].bottom_complete is False

    # Frame 2: headless continuation at top (`y < hairline`) followed by next post's avatar
    img2 = Image.new("RGB", (936, 700), (25, 25, 25))
    col_l2, col_r2 = detect_moments_column_span(img2, 300.0, 636.0, [])
    dots = _paint_dots_pill(img2, col_r2 - 42, 160)
    _paint_hairline(img2, col_l2 + 12, col_r2 - 12, 235)
    av_next = _paint_avatar(img2, col_l2 + 8, 260)
    auth_next = _box("NextPerson", av_next.right + 12, 262, 92, 16)
    _paint_steel_blue_box(img2, auth_next.rect)
    like_b = _box("♡ Carol", col_l2 + 56, 192, 80, 16)
    _paint_steel_blue_box(img2, like_b.rect)
    b2 = [
        _box("Paragraph 2 conclusion", col_l2 + 56, 95, 210, 16),
        _box("15 mins ago", col_l2 + 56, 162, 90, 15),
        like_b,
        auth_next,
        _box("Short post", av_next.right + 12, 292, 100, 16),
    ]
    f2 = parse_timeline_or_details_frame(img2, b2, pane_x=300.0, at_bottom=True)
    assert f2.headless_tail is not None
    merged = merge_headless_tail_into_post(f1.posts[0], f2.headless_tail)
    assert merged.bottom_complete is True
    assert merged.interactions_loaded is True
    assert merged.text == "Paragraph 1 of tall post\nParagraph 2 conclusion"
    assert merged.time == "15 mins ago"
    assert merged.likes == ["Carol"]
    assert merged.dots_rect is not None
    assert abs(merged.dots_rect.center[0] - dots.center[0]) <= 1.5
    assert abs(merged.dots_rect.center[1] - dots.center[1]) <= 1.5


# ---------------------------------------------------------------------------
# 4. Personal Moments Album (`Level 1`) Parsing Tests
# ---------------------------------------------------------------------------


def test_parse_album_frame_pin_tiles_dates_city_link_and_privacy_notice() -> None:
    img = Image.new("RGB", (1080, 1200), (25, 25, 25))
    album_left, split_x, album_right = detect_album_column_span(1080.0)

    # 2 horizontal `Pin` tiles (136x136 each) at y=110..246
    pin_tile_1 = Rect(split_x + 12, 110, 136, 136)
    pin_tile_2 = Rect(split_x + 160, 110, 136, 136)
    _paint_rect(img, pin_tile_1, (120, 85, 65))
    _paint_rect(
        img,
        Rect(pin_tile_1.x + 20, pin_tile_1.y + 20, pin_tile_1.width - 40, pin_tile_1.height - 40),
        (45, 140, 195),
    )  # photo color variance
    _paint_rect(img, pin_tile_2, (48, 48, 50))  # text-only pinned tile

    # Row 1 under `19 Dec.` + `Shenzhen City`: photo thumb + caption (y=290..430)
    thumb_1 = Rect(split_x + 12, 290, 138, 138)
    _paint_rect(img, thumb_1, (90, 125, 160))

    # Row 2 stacked on same day `19 Dec.`: wide text-only bar (y=452..506)
    text_bar = Rect(split_x + 12, 452, album_right - split_x - 24, 54)
    _paint_rect(img, text_bar, (42, 42, 44))

    # Row 3 under `12 Nov.`: wide link share bar (y=545..598) -> detail_click_pt must be None!
    link_bar = Rect(split_x + 12, 545, album_right - split_x - 24, 52)
    _paint_rect(img, link_bar, (42, 42, 44))

    boxes = [
        _box("Sticky Owner Title", 490, 52, 130, 18),  # y < 82 sticky bar -> must be ignored!
        _box("Pin", album_left, 118, 34, 18),
        _box("Pinned note", pin_tile_2.x + 14, pin_tile_2.y + 44, 98, 16),
        _box("2026", album_left - 58, 292, 42, 18),
        _box("19", album_left, 290, 26, 22),
        _box("Dec.", album_left + 30, 295, 34, 14),  # baseline offset!
        _box("Shenzhe", album_left, 322, 58, 13),
        _box("n City", album_left, 338, 44, 13),
        _box("Harbor sunset walk", split_x + 165, 305, 175, 16),
        _box("Pure text thought on same day", text_bar.x + 16, text_bar.y + 18, 240, 16),
        _box("12 Nov.", album_left, 550, 58, 16),
        _box("Shared Tech Article Title", split_x + 140, link_bar.y + 18, 210, 16),
        _box("—— 朋友仅展示最近半年的朋友圈 ——", 410, 680, 260, 15),
    ]

    parsed = parse_album_frame(img, boxes, owner_name="AA929")
    assert parsed.visibility_notice == "—— 朋友仅展示最近半年的朋友圈 ——"
    assert len(parsed.posts) == 5

    p_pin1, p_pin2, p_photo, p_txt, p_link = parsed.posts
    assert p_pin1.pinned is True and p_pin1.media_type == "image"
    assert p_pin2.pinned is True and p_pin2.text == "Pinned note"
    assert p_photo.time == "2026 19 Dec."
    assert p_photo.location == "Shenzhen City"
    assert p_photo.media_type == "image"
    assert p_photo.text == "Harbor sunset walk"
    assert p_photo.detail_click_pt is not None

    assert p_txt.time == "2026 19 Dec."
    assert p_txt.media_type == "none"
    assert p_txt.text == "Pure text thought on same day"
    assert p_txt.detail_click_pt is not None

    assert p_link.time == "2026 12 Nov."
    assert p_link.media_type == "link"
    assert p_link.shared_title == "Shared Tech Article Title"
    assert p_link.detail_click_pt is None


# ---------------------------------------------------------------------------
# 5. Popover Pill, Inline Composer, Delete Guard & Matcher Tests
# ---------------------------------------------------------------------------


def test_popover_pill_composer_delete_guard_and_matchers() -> None:
    pill_like = parse_action_popover_pill(
        [_box("Like", 42, 10, 44, 16), _box("Comment", 156, 10, 72, 16)], 253.0
    )
    assert pill_like is not None
    assert pill_like[0] is False
    assert pill_like[2] is not None

    pill_cancel = parse_action_popover_pill(
        [_box("取消", 45, 10, 40, 16), _box("评论", 165, 10, 42, 16)], 253.0
    )
    assert pill_cancel is not None
    assert pill_cancel[0] is True

    det = locate_details_header_and_back([_box("详情", 522, 62, 36, 18)], 1080.0)
    assert det is not None and det[1] == (26.0, 71.0)

    comp_img = Image.new("RGB", (1080, 600), (25, 25, 25))
    comp_rect = Rect(328, 340, 460, 118)
    send_rect = Rect(724, 422, 54, 26)
    _paint_green_composer(comp_img, comp_rect, send_rect, send_enabled=False)
    comp_boxes = [
        _box("Reply Bob:", 342, 354, 86, 16),
        _box("Send", 734, 427, 36, 16),
    ]
    found_disabled = locate_inline_comment_composer(
        comp_img, comp_boxes, min_y=300.0, col_left=284.0, col_right=796.0
    )
    assert found_disabled is not None
    assert found_disabled[2] is False
    assert found_disabled[3] == "Reply Bob:"

    _paint_green_composer(comp_img, comp_rect, send_rect, send_enabled=True)
    found_enabled = locate_inline_comment_composer(
        comp_img, comp_boxes, min_y=300.0, col_left=284.0, col_right=796.0
    )
    assert found_enabled is not None and found_enabled[2] is True

    assert has_delete_comment_prompt([_box("Delete", 20, 10, 50, 16)]) is True
    assert has_delete_comment_prompt([_box("删除", 20, 10, 40, 16)]) is True
    assert has_delete_comment_prompt([_box("Reply", 20, 10, 45, 16)]) is False

    emoji_post = ParsedMomentPost(
        author="",
        author_is_emoji=True,
        text="Pumpkin festival",
        time="1 hr ago",
        media_type="image",
        media_count=1,
        interactions_loaded=True,
    )
    assert moment_matches_filter(emoji_post, query="pumpkin", author="🎃") is True
    assert moment_matches_filter(emoji_post, query="pumpkin", author="Alice") is False

    cmts = [
        ParsedMomentComment(1, "Alice", None, "First!", Rect(330, 400, 120, 16), 372.0),
        ParsedMomentComment(2, "Bob", "Alice", "Agreed", Rect(330, 420, 140, 16), 410.0),
        ParsedMomentComment(3, "Bob", None, "Second note", Rect(330, 440, 160, 16), 368.0),
    ]
    assert match_target_comment(cmts, comment_index=2) == cmts[1]
    assert match_target_comment(cmts, reply_to_author="Bob", comment_occurrence=2) == cmts[2]
    assert match_target_comment(cmts, comment_index=2, reply_to_author="Alice") is None


# ---------------------------------------------------------------------------
# 6. Navigation, Session Cleanup & End-to-End Workflow Unit Tests
# ---------------------------------------------------------------------------


@contextmanager
def _noop_ctx(*_args: Any, **_kwargs: Any):
    yield


def test_close_moments_session_new_window_vs_reused_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clicks: list[tuple[float, float]] = []
    keys: list[int] = []
    alive = {701: {"window_id": 701, "title": "WeChat (Window)", "bounds": Rect(100, 50, 1080, 1879)}}

    monkeypatch.setattr(nav_mod, "require_foreground_session", _noop_ctx)
    monkeypatch.setattr(nav_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(nav_mod, "passive_click_context", _noop_ctx)
    monkeypatch.setattr(nav_mod, "invalidate_main_window_cache", lambda: None)
    monkeypatch.setattr(
        nav_mod,
        "find_wechat_window_by_id",
        lambda _pid, wid: (
            {"window_id": 100, "title": "Weixin", "bounds": Rect(0, 0, 936, 850)}
            if wid == 100
            else alive.get(wid)
        ),
    )
    monkeypatch.setattr(nav_mod, "ax_get", lambda *_a, **_k: [])
    monkeypatch.setattr(
        nav_mod,
        "click_screen_point",
        lambda x, y: (
            clicks.append((round(x, 1), round(y, 1))),
            alive.pop(701, None) if (round(x, 1), round(y, 1)) == (126.5, 73.0) else None,
        )[0],
    )
    monkeypatch.setattr(
        nav_mod, "send_key_with_modifiers", lambda k, _f: keys.append(k)
    )
    monkeypatch.setattr(nav_mod.time, "sleep", lambda _s: None)

    # 1. `new_window` clicks `(26.5, 23.0)` traffic-light close button on `'WeChat (Window)'`
    # and restores `orig_nav_slot` `(30.0, 118.0)` on `main_wid=100`
    guard = ExitStack()
    closed_flag = False
    guard.callback(lambda: nonlocal_set())

    def nonlocal_set() -> None:
        nonlocal closed_flag
        closed_flag = True

    sess_new = MomentsSession(
        pid=22875,
        main_wid=100,
        scope="contact",
        resolved_chat_name="AA929",
        host_wid=701,
        pane_x=0.0,
        is_standalone=True,
        album_mode="new_window",
        orig_nav_slot=(30.0, 118.0),
        switched_nav=True,
        focus_guard=guard,
    )
    close_moments_session(sess_new)
    assert (126.5, 73.0) in clicks  # (100 + 26.5, 50 + 23.0)
    assert (30.0, 118.0) in clicks  # nav_rail restored to Chats!
    assert keys == []
    assert closed_flag is True

    # 2. `reused_tab` closes ONLY the active tab via `Cmd+W` without clicking traffic-light close
    alive[701] = {"window_id": 701, "title": "WeChat (Window)", "bounds": Rect(100, 50, 1080, 1879)}
    clicks.clear()
    sess_tab = MomentsSession(
        pid=22875,
        main_wid=100,
        scope="contact",
        resolved_chat_name="AA929",
        host_wid=701,
        pane_x=0.0,
        is_standalone=True,
        album_mode="reused_tab",
        orig_nav_slot=None,
        switched_nav=False,
    )
    close_moments_session(sess_tab)
    assert keys == [nav_mod.KEY_W]
    assert (126.5, 73.0) not in clicks


def test_open_moments_session_rejects_builtin_and_group_chats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(nav_mod, "activate_wechat", lambda: 22875)
    monkeypatch.setattr(
        nav_mod,
        "find_main_wechat_window",
        lambda _pid, **_kw: {"window_id": 100, "title": "Weixin", "bounds": Rect(0, 0, 936, 850)},
    )
    monkeypatch.setattr(nav_mod, "require_foreground_session", _noop_ctx)

    # Builtin File Transfer -> chat_type_mismatch immediately without clicking
    with pytest.raises(MomentsError) as exc_ft:
        nav_mod.open_moments_session("contact", "File Transfer")
    assert exc_ft.value.error_code == "chat_type_mismatch"
    assert exc_ft.value.extra["actual_chat_type"] == "builtin"

    # Group chat open in main pane (`member_count >= 2`) -> chat_type_mismatch
    main_snap = make_snapshot(Image.new("RGB", (936, 850), (25, 25, 25)), window_id=100, title="Weixin")
    monkeypatch.setattr(nav_mod, "capture_window", lambda _w: main_snap)
    monkeypatch.setattr(
        nav_mod,
        "detect_main_window_layout",
        lambda _img: type(
            "L",
            (),
            {
                "chat_header": Rect(300, 0, 636, 56),
                "chat_pane": Rect(300, 0, 636, 850),
                "sidebar_list": Rect(60, 88, 240, 762),
                "nav_rail": Rect(0, 0, 60, 850),
            },
        )(),
    )
    monkeypatch.setattr(
        nav_mod,
        "extract_chat_title_and_count_from_header",
        lambda _s, _h: ("Lab Group", 18),
    )
    monkeypatch.setattr(nav_mod, "detect_chat_header_more_button", lambda _i, _h: (905.0, 28.0))
    monkeypatch.setattr(nav_mod, "find_wechat_window_by_id", lambda _p, _w: {"window_id": 100, "title": "Weixin", "bounds": Rect(0, 0, 936, 850)})

    with pytest.raises(MomentsError) as exc_grp:
        nav_mod.open_moments_session("contact", "Lab Group")
    assert exc_grp.value.error_code == "chat_type_mismatch"
    assert exc_grp.value.extra["actual_chat_type"] == "group"

    # Fallback `open_chat_for_contact` dict return shapes (group candidate vs chat_not_found)
    monkeypatch.setattr(
        nav_mod,
        "extract_chat_title_and_count_from_header",
        lambda _s, _h: ("File Transfer", None),
    )
    monkeypatch.setattr(
        nav_mod,
        "_try_open_contact_album_via_contacts_tab",
        lambda *_a, **_k: (None, None, False),
    )
    monkeypatch.setattr(
        nav_mod,
        "open_chat_for_contact",
        lambda _n, **_kw: {
            "error": "not found in contacts",
            "candidates": {"contacts": ["Alice"], "group_chats": ["598-FinalProj"]},
        },
    )
    with pytest.raises(MomentsError) as exc_grp_cand:
        nav_mod.open_moments_session("contact", "598-FinalProj")
    assert exc_grp_cand.value.error_code == "chat_type_mismatch"

    with pytest.raises(MomentsError) as exc_miss:
        nav_mod.open_moments_session("contact", "NonexistentUser")
    assert exc_miss.value.error_code == "chat_not_found"
    assert exc_miss.value.extra["candidates"]["contacts"] == ["Alice"]


def test_read_moments_album_workflow_deduplicates_pin_and_enriches_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Build synthetic Album frame with 1 Pinned post + its chronological duplicate + 1 fresh post + visibility notice
    alb_img = Image.new("RGB", (1080, 1000), (25, 25, 25))
    album_left, split_x, album_right = detect_album_column_span(1080.0)
    pin_tile = Rect(split_x + 12, 110, 136, 136)
    _paint_rect(alb_img, pin_tile, (48, 48, 50))
    dup_bar = Rect(split_x + 12, 290, album_right - split_x - 24, 54)
    _paint_rect(alb_img, dup_bar, (42, 42, 44))
    new_bar = Rect(split_x + 12, 375, album_right - split_x - 24, 54)
    _paint_rect(alb_img, new_bar, (42, 42, 44))
    alb_snap = make_snapshot(alb_img, window_id=777, title="WeChat (Window)")

    alb_boxes = [
        _box("Pin", album_left, 118, 34, 18),
        _box("Pinned launch announcement", pin_tile.x + 10, pin_tile.y + 42, 120, 16),
        _box("20 Dec.", album_left, 296, 56, 16),
        _box("Pinned launch announcement", dup_bar.x + 16, dup_bar.y + 18, 220, 16),
        _box("18 Dec.", album_left, 380, 56, 16),
        _box("Weekend coffee", new_bar.x + 16, new_bar.y + 18, 150, 16),
        _box("Only 3 days of Moments are visible", 430, 500, 230, 15),
    ]

    # Build synthetic Details frame returned when drilling into items
    det_img = Image.new("RGB", (1080, 900), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(det_img, 0.0, 1080.0, [])
    av = _paint_avatar(det_img, col_l + 8, 120)
    auth = _box("AA929", av.right + 12, 122, 60, 16)
    _paint_steel_blue_box(det_img, auth.rect)
    _paint_dots_pill(det_img, col_r - 40, 220)
    lk = _box("♡ Bob", av.right + 16, 254, 70, 16)
    _paint_steel_blue_box(det_img, lk.rect)
    cm_a = _box("Carol", av.right + 16, 278, 48, 16)
    _paint_steel_blue_box(det_img, cm_a.rect)
    cm_b = _box(": Congrats!", av.right + 66, 278, 90, 16)
    det_snap = make_snapshot(det_img, window_id=777, title="WeChat (Window)")

    sess = MomentsSession(
        pid=22875,
        main_wid=100,
        scope="contact",
        resolved_chat_name="AA929",
        host_wid=777,
        pane_x=0.0,
        is_standalone=True,
        album_mode="new_window",
        orig_nav_slot=None,
        switched_nav=False,
    )
    sess.capture_host = lambda: alb_snap  # type: ignore[method-assign]

    detail_clicks = 0
    closed_sessions: list[MomentsSession] = []

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (alb_snap, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda s: closed_sessions.append(s))

    current_detail_text = ""

    def fake_enter(_s: MomentsSession, _as: WindowSnapshot, item: ParsedMomentPost):
        nonlocal detail_clicks, current_detail_text
        detail_clicks += 1
        current_detail_text = item.text
        return (det_snap, (26.0, 70.0))

    monkeypatch.setattr(wf_mod, "enter_album_item_details", fake_enter)
    monkeypatch.setattr(wf_mod, "return_from_details_to_album", lambda _s, _pt: alb_snap)
    monkeypatch.setattr(
        wf_mod,
        "ocr_region_banded",
        lambda s, *_a, **_k: (
            alb_boxes
            if s is alb_snap
            else [
                _box("Details", 512, 62, 56, 18),
                auth,
                _box(current_detail_text, av.right + 12, 155, 220, 16),
                _box("2026-12-20 14:30", av.right + 12, 222, 130, 15),
                lk,
                cm_a,
                cm_b,
            ]
        ),
    )

    req = validate_read_moments_arguments(chat_name="AA929", limit=5, offset=0, include_interactions=True)
    res = read_moments_workflow(req)
    assert res["ok"] is True
    assert res["returned_count"] == 2  # Chronological duplicate of Pin was deduplicated!
    assert res["visibility_notice"] == "Only 3 days of Moments are visible"
    assert res["has_more"] is False
    assert detail_clicks == 2
    assert res["moments"][0]["pinned"] is True
    assert res["moments"][0]["likes"] == ["Bob"]
    assert res["moments"][0]["comments"][0]["author"] == "Carol"
    assert res["moments"][1]["text"] == "Weekend coffee"
    assert len(closed_sessions) == 1


def test_interact_moment_dry_run_idempotent_like_self_comment_block_and_delete_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Build Timeline frame with 1 post containing 1 friend comment (Bob) + 1 self comment (MySelf)
    tl_img = Image.new("RGB", (936, 760), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(tl_img, 300.0, 636.0, [])
    av = _paint_avatar(tl_img, col_l + 8, 130)
    auth = _box("Alice", av.right + 12, 132, 55, 16)
    _paint_steel_blue_box(tl_img, auth.rect)
    _paint_dots_pill(tl_img, col_r - 40, 230)
    c1_a = _box("Bob", av.right + 16, 266, 36, 16)
    _paint_steel_blue_box(tl_img, c1_a.rect)
    c1_t = _box(": Great hike!", av.right + 54, 266, 105, 16)
    c2_a = _box("MySelf", av.right + 16, 290, 56, 16)
    _paint_steel_blue_box(tl_img, c2_a.rect)
    c2_t = _box(": Count me in", av.right + 74, 290, 110, 16)
    _paint_hairline(tl_img, col_l + 12, col_r - 12, 330)
    tl_snap = make_snapshot(tl_img, window_id=100, title="Weixin")

    tl_boxes = [
        auth,
        _box("Mountain trail photos", av.right + 12, 164, 190, 16),
        _box("1 hour ago", av.right + 12, 232, 86, 15),
        c1_a,
        c1_t,
        c2_a,
        c2_t,
    ]

    sess = MomentsSession(
        pid=22875,
        main_wid=100,
        scope="timeline",
        resolved_chat_name=None,
        host_wid=100,
        pane_x=300.0,
        is_standalone=False,
        album_mode="none",
        orig_nav_slot=None,
        switched_nav=False,
        self_nickname="MySelf",
    )
    sess.capture_host = lambda: tl_snap  # type: ignore[method-assign]

    pill_snap = make_snapshot(Image.new("RGB", (253, 37), (35, 35, 35)), window_id=950, title="")
    pill_label = "Cancel"  # currently already liked!
    clicks: list[tuple[float, float]] = []
    escapes: list[int] = []
    delete_popup_active = False

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (tl_snap, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda _s: None)
    monkeypatch.setattr(wf_mod, "require_foreground_session", _noop_ctx)
    monkeypatch.setattr(wf_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "passive_click_context", _noop_ctx)
    monkeypatch.setattr(wf_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wf_mod, "ocr_region_banded", lambda *_a, **_k: tl_boxes)
    monkeypatch.setattr(
        wf_mod, "click_screen_point", lambda x, y: clicks.append((round(x, 1), round(y, 1)))
    )
    monkeypatch.setattr(wf_mod, "press_escape", lambda: escapes.append(1))
    monkeypatch.setattr(
        wf_mod,
        "list_wechat_overlay_windows",
        lambda _pid, **kw: (
            []
            if not kw.get("exclude_window_ids") and not clicks
            else [{"window_id": 950, "title": "", "layer": 3, "bounds": Rect(500, 220, 253, 37)}]
        ),
    )
    monkeypatch.setattr(
        wf_mod,
        "capture_window",
        lambda w: (
            pill_snap
            if int(w["window_id"]) == 950
            else make_snapshot(Image.new("RGB", (120, 44), (40, 40, 40)), window_id=960)
        ),
    )
    monkeypatch.setattr(
        wf_mod,
        "ocr_region",
        lambda s, *_a, **_k: (
            [_box(pill_label, 42, 10, 56, 16), _box("Comment", 156, 10, 72, 16)]
            if s.window_id == 950
            else ([_box("Delete", 24, 12, 56, 16)] if delete_popup_active else [])
        ),
    )

    # 1. `like` dry-run (`confirm=False`) inspects live `Cancel` -> reports `already_liked=True, would_act=False` and presses Escape
    res_dry = interact_moment_workflow(
        validate_interact_moment_arguments(
            action="like", author="Alice", query="Mountain", confirm=False
        )
    )
    assert res_dry["ok"] is True
    assert res_dry["status"] == "dry_run"
    assert res_dry["acted"] is False
    assert res_dry["already_liked"] is True
    assert res_dry["would_act"] is False
    assert len(escapes) >= 1

    # 2. `like` with `confirm=True` when already liked (`Cancel` on pill) -> idempotent `already_liked`, `acted=False`!
    res_idem = interact_moment_workflow(
        validate_interact_moment_arguments(
            action="like", author="Alice", query="Mountain", confirm=True
        )
    )
    assert res_idem["status"] == "already_liked"
    assert res_idem["acted"] is False

    # 3. `like` with `confirm=True` when unliked (`Like` on pill) -> clicks `Like` and returns `status="liked", acted=True`
    pill_label = "Like"
    res_liked = interact_moment_workflow(
        validate_interact_moment_arguments(
            action="like", author="Alice", query="Mountain", confirm=True
        )
    )
    assert res_liked["status"] == "liked"
    assert res_liked["acted"] is True

    # 4. `reply_comment` targeting own comment (`MySelf`) -> statically blocked BEFORE any click!
    clicks.clear()
    with pytest.raises(MomentsError) as exc_self:
        interact_moment_workflow(
            validate_interact_moment_arguments(
                action="reply_comment",
                author="Alice",
                query="Mountain",
                reply_to_author="MySelf",
                comment_text="Trying to reply to myself",
                confirm=True,
            )
        )
    assert exc_self.value.error_code == "cannot_reply_to_self_comment"
    assert clicks == []  # Zero clicks dispatched!

    # 5. `reply_comment` runtime Layer-3 `Delete` circuit breaker if a comment unexpectedly opens a `Delete` popup
    delete_popup_active = True
    escapes.clear()
    call_idx = 0

    def fake_all_cgwindows(_pid: int, **kw: Any) -> list[dict[str, Any]]:
        nonlocal call_idx
        call_idx += 1
        if kw.get("exclude_window_ids"):
            return [{"window_id": 960, "title": "", "layer": 21, "bounds": Rect(450, 260, 120, 44)}]
        return []

    monkeypatch.setattr(wf_mod, "list_all_wechat_cgwindows", fake_all_cgwindows)
    with pytest.raises(MomentsError) as exc_del:
        interact_moment_workflow(
            validate_interact_moment_arguments(
                action="reply_comment",
                author="Alice",
                query="Mountain",
                reply_to_author="Bob",
                comment_text="Nice!",
                confirm=True,
            )
        )
    assert exc_del.value.error_code == "delete_guard_triggered"
    assert len(escapes) >= 1


def test_read_moments_timeline_pagination_and_full_text_expansion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tl_img = Image.new("RGB", (936, 860), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(tl_img, 300.0, 636.0, [])
    av1 = _paint_avatar(tl_img, col_l + 8, 100)
    a1 = _box("Alice", av1.right + 12, 102, 55, 16)
    _paint_steel_blue_box(tl_img, a1.rect)
    _paint_dots_pill(tl_img, col_r - 40, 200)
    _paint_hairline(tl_img, col_l + 12, col_r - 12, 240)

    av2 = _paint_avatar(tl_img, col_l + 8, 265)
    a2 = _box("Bob", av2.right + 12, 267, 42, 16)
    _paint_steel_blue_box(tl_img, a2.rect)
    _paint_dots_pill(tl_img, col_r - 40, 385)
    _paint_hairline(tl_img, col_l + 12, col_r - 12, 425)

    av3 = _paint_avatar(tl_img, col_l + 8, 450)
    a3 = _box("Carol", av3.right + 12, 452, 52, 16)
    _paint_steel_blue_box(tl_img, a3.rect)
    _paint_dots_pill(tl_img, col_r - 40, 545)
    _paint_hairline(tl_img, col_l + 12, col_r - 12, 585)
    tl_snap = make_snapshot(tl_img, window_id=100, title="Weixin")

    expanded = False
    ft_clicks: list[tuple[float, float]] = []

    def fake_ocr(_s: WindowSnapshot, *_a: Any, **_k: Any) -> list[OCRTextBox]:
        body2 = (
            [_box("Bob full expanded essay text", av2.right + 12, 300, 230, 16)]
            if expanded
            else [
                _box("Bob truncated...", av2.right + 12, 300, 140, 16),
                _box("Full Text", av2.right + 12, 324, 72, 15),
            ]
        )
        return [
            a1,
            _box("Newest post 1", av1.right + 12, 134, 140, 16),
            _box("5 mins ago", av1.right + 12, 202, 82, 15),
            a2,
            *body2,
            _box("1 hour ago", av2.right + 12, 387, 82, 15),
            a3,
            _box("Older post 3", av3.right + 12, 484, 140, 16),
            _box("3 hours ago", av3.right + 12, 547, 88, 15),
        ]

    def fake_click(x: float, y: float) -> None:
        nonlocal expanded
        ft_clicks.append((round(x, 1), round(y, 1)))
        expanded = True

    sess = MomentsSession(
        pid=22875,
        main_wid=100,
        scope="timeline",
        resolved_chat_name=None,
        host_wid=100,
        pane_x=300.0,
        is_standalone=False,
        album_mode="none",
        orig_nav_slot=None,
        switched_nav=False,
    )
    sess.capture_host = lambda: tl_snap  # type: ignore[method-assign]

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (tl_snap, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda _s: None)
    monkeypatch.setattr(wf_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "passive_click_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "ocr_region_banded", fake_ocr)
    monkeypatch.setattr(wf_mod, "click_screen_point", fake_click)
    monkeypatch.setattr(wf_mod, "post_scroll", lambda *_a, **_k: None)
    monkeypatch.setattr(wf_mod.time, "sleep", lambda _s: None)

    res = read_moments_workflow(
        validate_read_moments_arguments(limit=1, offset=1, include_interactions=True)
    )
    assert res["ok"] is True
    assert res["returned_count"] == 1
    assert res["has_more"] is True
    assert res["next_offset"] == 2
    assert res["moments"][0]["index"] == 2
    assert res["moments"][0]["author"] == "Bob"
    assert res["moments"][0]["text"] == "Bob full expanded essay text"
    assert len(ft_clicks) == 1


def test_interact_moment_comment_composer_submission_and_album_link_rejection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. `action="comment"` dry-run (`confirm=False`) + full submission (`confirm=True`)
    base_img = Image.new("RGB", (936, 760), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(base_img, 300.0, 636.0, [])
    av = _paint_avatar(base_img, col_l + 8, 130)
    auth = _box("Alice", av.right + 12, 132, 55, 16)
    _paint_steel_blue_box(base_img, auth.rect)
    _paint_dots_pill(base_img, col_r - 40, 220)
    _paint_hairline(base_img, col_l + 12, col_r - 12, 280)
    base_snap = make_snapshot(base_img, window_id=100, title="Weixin")

    comp_rect = Rect(col_l + 48, 250, 420, 118)
    send_rect = Rect(col_l + 404, 332, 54, 26)
    open_img = base_img.copy()
    _paint_green_composer(open_img, comp_rect, send_rect, send_enabled=False)
    open_snap = make_snapshot(open_img, window_id=100, title="Weixin")

    ready_img = base_img.copy()
    _paint_green_composer(ready_img, comp_rect, send_rect, send_enabled=True)
    ready_snap = make_snapshot(ready_img, window_id=100, title="Weixin")

    base_boxes = [
        auth,
        _box("Sunset photo", av.right + 12, 164, 140, 16),
        _box("10 mins ago", av.right + 12, 222, 86, 15),
    ]
    comp_boxes = [*base_boxes, _box("Comment", comp_rect.x + 14, comp_rect.y + 14, 72, 16), _box("Send", send_rect.x + 10, send_rect.y + 5, 36, 16)]

    stage = "base"
    typed_texts: list[str] = []

    sess = MomentsSession(
        pid=22875,
        main_wid=100,
        scope="timeline",
        resolved_chat_name=None,
        host_wid=100,
        pane_x=300.0,
        is_standalone=False,
        album_mode="none",
        orig_nav_slot=None,
        switched_nav=False,
    )
    sess.capture_host = lambda: (  # type: ignore[method-assign]
        base_snap if stage == "base" else (open_snap if stage == "open" else ready_snap)
    )
    pill_snap = make_snapshot(Image.new("RGB", (253, 37), (35, 35, 35)), window_id=950, title="")

    def fake_click(x: float, y: float) -> None:
        nonlocal stage
        if stage == "open" and abs(x - send_rect.center[0]) <= 30:
            stage = "base"
        elif stage == "ready" and abs(x - send_rect.center[0]) <= 30:
            stage = "base"
        elif stage == "pill":
            stage = "open"
        elif stage == "base":
            stage = "pill"

    def fake_type(_pid: int, text: str, *, select_all: bool = False) -> bool:
        del select_all
        nonlocal stage
        typed_texts.append(text)
        stage = "ready"
        return True

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (base_snap, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda _s: None)
    monkeypatch.setattr(wf_mod, "require_foreground_session", _noop_ctx)
    monkeypatch.setattr(wf_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "passive_click_context", _noop_ctx)
    monkeypatch.setattr(wf_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        wf_mod,
        "ocr_region_banded",
        lambda s, *_a, **_k: base_boxes if s is base_snap else comp_boxes,
    )
    monkeypatch.setattr(wf_mod, "click_screen_point", fake_click)
    monkeypatch.setattr(wf_mod, "type_routed_unicode_text", fake_type)
    monkeypatch.setattr(
        wf_mod,
        "list_wechat_overlay_windows",
        lambda _pid, **kw: (
            [{"window_id": 950, "title": "", "layer": 3, "bounds": Rect(500, 210, 253, 37)}]
            if kw.get("exclude_window_ids") is not None and stage == "pill"
            else []
        ),
    )
    monkeypatch.setattr(wf_mod, "capture_window", lambda _w: pill_snap)
    monkeypatch.setattr(
        wf_mod,
        "ocr_region",
        lambda _s, *_a, **_k: [_box("Like", 42, 10, 44, 16), _box("Comment", 156, 10, 72, 16)],
    )

    dry = interact_moment_workflow(
        validate_interact_moment_arguments(
            action="comment",
            author="Alice",
            query="Sunset",
            comment_text="Beautiful colors!",
            confirm=False,
        )
    )
    assert dry["status"] == "dry_run" and dry["acted"] is False
    assert typed_texts == []

    sent = interact_moment_workflow(
        validate_interact_moment_arguments(
            action="comment",
            author="Alice",
            query="Sunset",
            comment_text="Beautiful colors!\nSecond line",
            confirm=True,
        )
    )
    assert sent["status"] == "commented" and sent["acted"] is True
    assert typed_texts == ["Beautiful colors! Second line"]

    # 2. Personal Album link row rejects interaction cleanly with `detail_open_failed`
    alb_img = Image.new("RGB", (1080, 700), (25, 25, 25))
    album_left, split_x, album_right = detect_album_column_span(1080.0)
    link_bar = Rect(split_x + 12, 140, album_right - split_x - 24, 52)
    _paint_rect(alb_img, link_bar, (42, 42, 44))
    alb_snap = make_snapshot(alb_img, window_id=777, title="WeChat (Window)")
    alb_sess = MomentsSession(
        pid=22875,
        main_wid=100,
        scope="contact",
        resolved_chat_name="AA929",
        host_wid=777,
        pane_x=0.0,
        is_standalone=True,
        album_mode="new_window",
        orig_nav_slot=None,
        switched_nav=False,
    )
    alb_sess.capture_host = lambda: alb_snap  # type: ignore[method-assign]
    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: alb_sess)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (alb_snap, 1))
    monkeypatch.setattr(
        wf_mod,
        "ocr_region_banded",
        lambda *_a, **_k: [
            _box("12 Nov.", album_left, 146, 58, 16),
            _box("Shared Link Post", split_x + 140, 158, 180, 16),
            _box("Only 3 days of Moments are visible", 430, 320, 230, 15),
        ],
    )
    with pytest.raises(MomentsError) as exc_link:
        interact_moment_workflow(
            validate_interact_moment_arguments(
                action="like", chat_name="AA929", query="Shared Link", confirm=False
            )
        )
    assert exc_link.value.error_code == "detail_open_failed"


def test_banded_ocr_full_coverage_across_boundary_heights() -> None:
    for win_h in (701, 725, 740, 1201, 1260, 1790):
        img = Image.new("RGB", (600, win_h), (25, 25, 25))
        # Ensure every band has non-uniform pixels so none are skipped
        for yy in range(20, win_h - 10, 80):
            _paint_rect(img, Rect(40, yy, 60, 12), (210, 210, 210))
        snap = make_snapshot(img, window_id=800)
        spans: list[tuple[float, float]] = []

        def record_ocr(_s: WindowSnapshot, reg: Rect | None = None) -> list[OCRTextBox]:
            assert reg is not None
            spans.append((reg.y, reg.bottom))
            return []

        ocr_region_banded(snap, band_height=600.0, overlap=72.0, ocr_fn=record_ocr)
        assert spans[0][0] == 0.0, f"top gap for height={win_h}: {spans}"
        assert spans[-1][1] == float(win_h), f"bottom gap for height={win_h}: {spans}"
        for i in range(1, len(spans)):
            # Adjacent bands must overlap by >= 72pt with zero uncovered blind spots
            assert spans[i][0] <= spans[i - 1][1] - 72.0 + 1e-6, f"gap at {win_h}: {spans}"


def test_full_width_wrapped_caption_and_composer_top_green_border() -> None:
    # 1. 3-line wrapped pure-text Moment reaching near `col_right` must NOT be wiped as a photo
    img = Image.new("RGB", (936, 620), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(img, 300.0, 636.0, [])
    av = _paint_avatar(img, col_l + 8, 110)
    auth = _box("Writer", av.right + 12, 112, 68, 16)
    _paint_steel_blue_box(img, auth.rect)
    _paint_dots_pill(img, col_r - 40, 238)
    _paint_hairline(img, col_l + 12, col_r - 12, 268)

    # Paint sparse glyph-like strokes across full column width for 3 wrapped lines
    draw = ImageDraw.Draw(img)
    body_x0 = int(av.right + 12)
    body_x1 = int(col_r - 5)
    for ly in (146, 170, 194):
        for gx in range(body_x0, body_x1, 12):
            draw.line([(gx, ly), (gx + 5, ly + 10)], fill=(215, 215, 215), width=1)

    boxes = [
        auth,
        _box("First wrapped line reaching right margin", av.right + 12, 144, col_r - av.right - 17, 16),
        _box("Second wrapped line reaching right margin", av.right + 12, 168, col_r - av.right - 16, 16),
        _box("Short third line.", av.right + 12, 192, 140, 16),
        _box("10 mins ago", av.right + 12, 240, 88, 15),
    ]
    parsed = parse_timeline_or_details_frame(img, boxes, pane_x=300.0, at_bottom=True)
    assert len(parsed.posts) == 1
    assert parsed.posts[0].media_type == "none"
    assert "First wrapped line" in parsed.posts[0].text
    assert "Short third line." in parsed.posts[0].text

    # 2. Inline composer below an existing comment must anchor on top green border and ignore comment above
    c_img = Image.new("RGB", (936, 620), (25, 25, 25))
    comp_r = Rect(col_l + 48, 296, 420, 74)
    send_r = Rect(col_l + 404, 338, 54, 26)
    _paint_green_composer(c_img, comp_r, send_r, send_enabled=False)
    c_boxes = [
        _box("Bob: Great hike!", col_l + 52, 266, 140, 16),
        _box("Reply Bob:", comp_r.x + 12, 308, 86, 16),
        _box("Send", send_r.x + 10, send_r.y + 5, 36, 16),
    ]
    comp_found = locate_inline_comment_composer(
        c_img, c_boxes, min_y=230.0, col_left=col_l, col_right=col_r
    )
    assert comp_found is not None
    assert abs(comp_found[0].y - 296.0) <= 2.0
    assert comp_found[3] == "Reply Bob:"


def test_details_commenter_avatars_timeline_time_wrap_and_multiline_tail_merge() -> None:
    # 1. `Details` view with 32x32 indented commenter avatars + separator hairlines must stay 1 post
    det_img = Image.new("RGB", (1080, 900), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(det_img, 0.0, 1080.0, [])
    av_main = _paint_avatar(det_img, col_l + 8, 120, size=40.0)
    auth = _box("Alice", av_main.right + 12, 122, 56, 16)
    _paint_steel_blue_box(det_img, auth.rect)
    _paint_dots_pill(det_img, col_r - 40, 210)
    # Indented 32x32 commenter avatars + hairlines in comment zone
    _paint_avatar(det_img, col_l + 44, 255, size=32.0)
    _paint_hairline(det_img, col_l + 40, col_r - 12, 300)
    _paint_avatar(det_img, col_l + 44, 312, size=32.0)

    c1_a = _box("Bob", col_l + 84, 256, 38, 15)
    _paint_steel_blue_box(det_img, c1_a.rect)
    c2_a = _box("Carol", col_l + 84, 314, 48, 15)
    _paint_steel_blue_box(det_img, c2_a.rect)
    det_boxes = [
        _box("Details", 514, 63, 52, 16),
        auth,
        _box("Details body", av_main.right + 12, 154, 120, 16),
        _box("2026-12-20 10:00", av_main.right + 12, 212, 130, 15),
        c1_a,
        _box("2026-12-20 10:05", col_r - 135, 256, 122, 14),
        _box("First detail comment", col_l + 84, 276, 160, 16),
        c2_a,
        _box("2026-12-20 10:09", col_r - 135, 314, 122, 14),
        _box("Reply : Emoji target reply", col_l + 84, 334, 195, 16),
    ]
    det_parsed = parse_timeline_or_details_frame(
        det_img, det_boxes, pane_x=0.0, is_details=True, at_bottom=True
    )
    assert len(det_parsed.posts) == 1
    assert len(det_parsed.posts[0].comments) == 2
    assert det_parsed.posts[0].comments[1].reply_to == ""
    assert det_parsed.posts[0].comments[1].reply_to_is_emoji is True

    # 2. Timeline (`is_details=False`) wrapped comment ending in `12:30` must NOT hijack next self-comment,
    # and a single pure-emoji comment `: Nice!` must set `author_is_emoji=True`
    tl_img = Image.new("RGB", (936, 620), (25, 25, 25))
    tl_l, tl_r = detect_moments_column_span(tl_img, 300.0, 636.0, [])
    tl_av = _paint_avatar(tl_img, tl_l + 8, 110)
    tl_auth = _box("Alice", tl_av.right + 12, 112, 54, 16)
    _paint_steel_blue_box(tl_img, tl_auth.rect)
    _paint_dots_pill(tl_img, tl_r - 40, 190)
    _paint_hairline(tl_img, tl_l + 12, tl_r - 12, 310)
    b_bob = _box("Bob", tl_av.right + 16, 224, 36, 16)
    _paint_steel_blue_box(tl_img, b_bob.rect)
    b_me = _box("MySelf", tl_av.right + 16, 268, 56, 16)
    _paint_steel_blue_box(tl_img, b_me.rect)
    tl_parsed = parse_timeline_or_details_frame(
        tl_img,
        [
            tl_auth,
            _box("Lunch meetup", tl_av.right + 12, 144, 120, 16),
            _box("1 hr ago", tl_av.right + 12, 192, 76, 15),
            b_bob,
            _box(": See you at", tl_av.right + 54, 224, 96, 16),
            _box("tomorrow 12:30", tl_av.right + 16, 244, 118, 16),
            b_me,
            _box(": On my way", tl_av.right + 74, 268, 96, 16),
            _box(": Pure emoji author", tl_av.right + 34, 288, 145, 16),
        ],
        pane_x=300.0,
        is_details=False,
        at_bottom=True,
        self_nickname="MySelf",
    )
    cmts_tl = tl_parsed.posts[0].comments
    assert len(cmts_tl) == 3
    assert cmts_tl[0].author == "Bob" and "12:30" in cmts_tl[0].text
    assert cmts_tl[1].author == "MySelf" and cmts_tl[1].is_self is True
    assert cmts_tl[2].author == "" and cmts_tl[2].author_is_emoji is True

    # 3. `merge_headless_tail_into_post` deduplicates >= 4 overlapping lines and refreshes comment coords
    p_head = ParsedMomentPost(
        author="Alice",
        text="L1\nL2\nL3\nL4\nL5",
        time="",
        media_type="none",
        media_count=0,
        interactions_loaded=False,
        comments=[ParsedMomentComment(1, "Bob", None, "Hi", Rect(350, 620, 80, 16), 382.0)],
    )
    p_tail = ParsedMomentPost(
        author="",
        text="L2\nL3\nL4\nL5\nL6",
        time="5 mins ago",
        media_type="none",
        media_count=0,
        interactions_loaded=True,
        comments=[ParsedMomentComment(1, "Bob", None, "Hi", Rect(350, 320, 80, 16), 384.0)],
    )
    stitched = merge_headless_tail_into_post(p_head, p_tail)
    assert stitched.text == "L1\nL2\nL3\nL4\nL5\nL6"
    assert stitched.comments[0].row_rect.y == 320.0
    assert stitched.comments[0].colon_x == 384.0


def test_album_multi_year_assignment_and_self_post_permanent_delete_no_false_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Multi-year Album: `15 Jan.` above `2025` stays unprefixed; `20 Dec.` below `2025` gets `2025 20 Dec.`
    alb_img = Image.new("RGB", (1080, 900), (25, 25, 25))
    album_left, split_x, album_right = detect_album_column_span(1080.0)
    bar_curr = Rect(split_x + 12, 120, album_right - split_x - 24, 52)
    bar_prev = Rect(split_x + 12, 260, album_right - split_x - 24, 52)
    _paint_rect(alb_img, bar_curr, (42, 42, 44))
    _paint_rect(alb_img, bar_prev, (42, 42, 44))
    parsed_alb = parse_album_frame(
        alb_img,
        [
            _box("15 Jan.", album_left, 126, 56, 16),
            _box("Current year post", bar_curr.x + 16, bar_curr.y + 18, 160, 16),
            _box("2025", album_left, 210, 44, 18),
            _box("20 Dec.", album_left, 266, 56, 16),
            _box("Last year post", bar_prev.x + 16, bar_prev.y + 18, 150, 16),
        ],
        owner_name="Alice",
    )
    assert len(parsed_alb.posts) == 2
    assert parsed_alb.posts[0].time == "15 Jan."
    assert parsed_alb.posts[0].location is None  # '2025' never glued into location!
    assert parsed_alb.posts[1].time == "2025 20 Dec."
    assert parsed_alb.last_year == "2025"

    # 2. Standalone `'Moments'` window excluded from `_snapshot_existing_aux_windows`
    monkeypatch.setattr(
        nav_mod,
        "list_wechat_windows",
        lambda _pid: [
            {"window_id": 100, "title": "Weixin", "bounds": Rect(0, 0, 936, 850)},
            {"window_id": 200, "title": "Moments", "bounds": Rect(50, 50, 600, 900)},
            {"window_id": 300, "title": "WeChat (Window)", "bounds": Rect(80, 80, 1080, 1879)},
        ],
    )
    monkeypatch.setattr(
        nav_mod,
        "capture_window",
        lambda w: make_snapshot(Image.new("RGB", (400, 400), (25, 25, 25)), window_id=int(w["window_id"])),
    )
    _, aux_sigs = nav_mod._snapshot_existing_aux_windows(22875, 100)
    assert 200 not in aux_sigs
    assert 300 in aux_sigs

    # 3. Replying to a friend's comment on user's OWN post (with permanent pre-existing `Delete` link next to timestamp)
    # must NOT false-trigger `delete_guard_triggered`!
    own_img = Image.new("RGB", (936, 680), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(own_img, 300.0, 636.0, [])
    av = _paint_avatar(own_img, col_l + 8, 120)
    auth = _box("MySelf", av.right + 12, 122, 58, 16)
    _paint_steel_blue_box(own_img, auth.rect)
    _paint_dots_pill(own_img, col_r - 40, 200)
    c_bob = _box("Bob", av.right + 16, 234, 36, 16)
    _paint_steel_blue_box(own_img, c_bob.rect)
    _paint_hairline(own_img, col_l + 12, col_r - 12, 280)

    comp_r = Rect(col_l + 48, 260, 420, 74)
    send_r = Rect(col_l + 404, 302, 54, 26)
    ready_img = own_img.copy()
    _paint_green_composer(ready_img, comp_r, send_r, send_enabled=True)

    own_snap = make_snapshot(own_img, window_id=100, title="Weixin")
    ready_snap = make_snapshot(ready_img, window_id=100, title="Weixin")
    perm_del = _box("Delete", av.right + 110, 202, 48, 15)  # Pre-existing permanent post Delete button!
    base_b = [
        auth,
        _box("My milestone post", av.right + 12, 154, 150, 16),
        _box("10 mins ago", av.right + 12, 202, 86, 15),
        perm_del,
        c_bob,
        _box(": Congrats!", av.right + 54, 234, 92, 16),
    ]
    comp_b = [*base_b, _box("Reply Bob:", comp_r.x + 12, 274, 86, 16), _box("Send", send_r.x + 10, send_r.y + 5, 36, 16)]

    st = "base"
    sess = MomentsSession(22875, 100, "timeline", None, 100, 300.0, False, "none", None, False, self_nickname="MySelf")
    sess.capture_host = lambda: own_snap if st == "base" else ready_snap  # type: ignore[method-assign]

    def click_own(x: float, _y: float) -> None:
        nonlocal st
        if st == "base":
            st = "comp"
        elif st == "comp" and abs(x - send_r.center[0]) <= 30:
            st = "base"

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (own_snap, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda _s: None)
    monkeypatch.setattr(wf_mod, "require_foreground_session", _noop_ctx)
    monkeypatch.setattr(wf_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "passive_click_context", _noop_ctx)
    monkeypatch.setattr(wf_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wf_mod, "list_all_wechat_cgwindows", lambda *_a, **_k: [])
    monkeypatch.setattr(wf_mod, "ocr_region_banded", lambda s, *_a, **_k: base_b if s is own_snap else comp_b)
    monkeypatch.setattr(wf_mod, "ocr_region", lambda *_a, **_k: [perm_del])
    monkeypatch.setattr(wf_mod, "click_screen_point", click_own)
    monkeypatch.setattr(wf_mod, "type_routed_unicode_text", lambda _p, _t, *, select_all=False: True)

    rep_res = interact_moment_workflow(
        validate_interact_moment_arguments(
            action="reply_comment",
            author="MySelf",
            query="milestone",
            reply_to_author="Bob",
            comment_text="Thank you!",
            confirm=True,
        )
    )
    assert rep_res["ok"] is True and rep_res["status"] == "replied"


def test_album_multiframe_scroll_pin_visual_dedup_and_details_comment_index_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Multi-frame Album scroll (`include_interactions=False`) deduplicates textless `Pin` photo tile
    # against its captioned chronological row via tight thumbnail `visual_sig` AND carries `active_year`
    # across frames without any `NameError`!
    album_left, split_x, album_right = detect_album_column_span(1080.0)
    f1_img = Image.new("RGB", (1080, 900), (25, 25, 25))
    pin_photo = Rect(split_x + 12, 110, 136, 136)
    _paint_rect(f1_img, pin_photo, (65, 110, 175))
    _paint_rect(f1_img, Rect(pin_photo.x + 18, pin_photo.y + 24, 96, 84), (210, 145, 70))
    row1_bar = Rect(split_x + 12, 310, album_right - split_x - 24, 52)
    _paint_rect(f1_img, row1_bar, (42, 42, 44))
    f1_snap = make_snapshot(f1_img, window_id=777, title="WeChat (Window)")

    f2_img = Image.new("RGB", (1080, 900), (25, 25, 25))
    # Identical 136x136 thumbnail re-appearing chronologically with a right-side caption!
    dup_photo = Rect(split_x + 12, 130, 136, 136)
    _paint_rect(f2_img, dup_photo, (65, 110, 175))
    _paint_rect(f2_img, Rect(dup_photo.x + 18, dup_photo.y + 24, 96, 84), (210, 145, 70))
    row2_bar = Rect(split_x + 12, 320, album_right - split_x - 24, 52)
    _paint_rect(f2_img, row2_bar, (42, 42, 44))
    f2_snap = make_snapshot(f2_img, window_id=777, title="WeChat (Window)")

    f1_boxes = [
        _box("Pin", album_left, 118, 34, 18),
        _box("2025", album_left, 260, 44, 18),
        _box("10 Dec.", album_left, 316, 56, 16),
        _box("December text post", row1_bar.x + 16, row1_bar.y + 18, 175, 16),
    ]
    f2_boxes = [
        _box("07 Nov.", album_left, 138, 56, 16),
        _box("Captioned chronological copy of pinned photo", split_x + 165, 148, 280, 16),
        _box("02 Oct.", album_left, 326, 56, 16),
        _box("October text post", row2_bar.x + 16, row2_bar.y + 18, 165, 16),
        _box("Only 3 days of Moments are visible", 430, 480, 230, 15),
    ]

    cur_frame = 0
    sess = MomentsSession(22875, 100, "contact", "Alice", 777, 0.0, True, "new_window", None, False)
    sess.capture_host = lambda: f1_snap if cur_frame == 0 else f2_snap  # type: ignore[method-assign]

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (f1_snap, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda _s: None)
    monkeypatch.setattr(wf_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "passive_click_context", _noop_ctx)
    monkeypatch.setattr(wf_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        wf_mod,
        "post_scroll",
        lambda *_a, **_k: setattr(sess, "_sc", 1) or None,
    )

    def advance_scroll(*_a: Any, **_k: Any) -> None:
        nonlocal cur_frame
        cur_frame = 1

    monkeypatch.setattr(wf_mod, "post_scroll", advance_scroll)
    monkeypatch.setattr(
        wf_mod,
        "ocr_region_banded",
        lambda s, *_a, **_k: f1_boxes if s is f1_snap else f2_boxes,
    )

    res_alb = read_moments_workflow(
        validate_read_moments_arguments(chat_name="Alice", limit=5, offset=0, include_interactions=False)
    )
    assert res_alb["ok"] is True
    assert res_alb["returned_count"] == 3  # Pin + 10 Dec + 02 Oct (07 Nov duplicate skipped!)
    assert res_alb["moments"][1]["time"] == "2025 10 Dec."
    assert res_alb["moments"][2]["time"] == "2025 02 Oct."  # `2025` carried across scroll frame!

    # 2. `Details` `reply_comment` with ONLY `comment_index=2` and slight OCR float jitter hits comment #2 (Bob), NEVER #1!
    det_img = Image.new("RGB", (1080, 760), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(det_img, 0.0, 1080.0, [])
    av = _paint_avatar(det_img, col_l + 8, 120)
    auth = _box("Alice", av.right + 12, 122, 54, 16)
    _paint_steel_blue_box(det_img, auth.rect)
    _paint_dots_pill(det_img, col_r - 40, 200)
    c1_a = _box("Carol", col_l + 84, 246, 48, 15)
    _paint_steel_blue_box(det_img, c1_a.rect)
    c2_a = _box("Bob", col_l + 84, 296, 38, 15)
    _paint_steel_blue_box(det_img, c2_a.rect)

    comp_r = Rect(col_l + 48, 344, 420, 74)
    send_r = Rect(col_l + 404, 386, 54, 26)
    det_ready_img = det_img.copy()
    _paint_green_composer(det_ready_img, comp_r, send_r, send_enabled=True)
    det_snap = make_snapshot(det_img, window_id=777, title="WeChat (Window)")
    det_ready_snap = make_snapshot(det_ready_img, window_id=777, title="WeChat (Window)")

    ocr_pass = 0

    def det_boxes_fn(s: WindowSnapshot, *_a: Any, **_k: Any) -> list[OCRTextBox]:
        nonlocal ocr_pass
        if s is f1_snap:
            return [_box("10 Dec.", album_left, 316, 56, 16), _box("December text post", row1_bar.x + 16, row1_bar.y + 18, 175, 16)]
        ocr_pass += 1
        jitter = 0.4 if ocr_pass >= 2 else 0.0
        base = [
            _box("Details", 514, 63, 52, 16),
            auth,
            _box("December text post", av.right + 12, 154, 165, 16),
            _box("2025-12-10 10:00", av.right + 12, 202, 128, 15),
            c1_a,
            _box("2025-12-10 10:02", col_r - 135, 246, 122, 14),
            _box("Comment one", col_l + 84, 266 + jitter, 110, 16),
            c2_a,
            _box("2025-12-10 10:05", col_r - 135, 296, 122, 14),
            _box("Reply", col_l + 84, 316 + jitter, 42, 16),
            _box(": Comment two long reply body", col_l + 176, 316 + jitter, 220, 16),
        ]
        if s is det_ready_snap:
            return [*base, _box("Reply Bob:", comp_r.x + 12, 358, 86, 16), _box("Send", send_r.x + 10, send_r.y + 5, 36, 16)]
        return base

    clicked_pts: list[tuple[float, float]] = []
    det_stage = "det"
    sess_det = MomentsSession(22875, 100, "contact", "Alice", 777, 0.0, True, "new_window", None, False, self_nickname="MySelf")
    sess_det.capture_host = lambda: det_snap if det_stage == "det" else det_ready_snap  # type: ignore[method-assign]

    def record_det_click(x: float, y: float) -> None:
        nonlocal det_stage
        clicked_pts.append((round(x, 1), round(y, 1)))
        if det_stage == "det":
            det_stage = "comp"
        elif det_stage == "comp" and abs(x - send_r.center[0]) <= 30:
            det_stage = "det"

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess_det)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (f1_snap, 1))
    monkeypatch.setattr(wf_mod, "enter_album_item_details", lambda *_a, **_k: (det_snap, (26.0, 70.0)))
    monkeypatch.setattr(wf_mod, "require_foreground_session", _noop_ctx)
    monkeypatch.setattr(wf_mod, "list_all_wechat_cgwindows", lambda *_a, **_k: [])
    monkeypatch.setattr(wf_mod, "ocr_region_banded", det_boxes_fn)
    monkeypatch.setattr(wf_mod, "ocr_region", lambda *_a, **_k: [])
    monkeypatch.setattr(wf_mod, "click_screen_point", record_det_click)
    monkeypatch.setattr(wf_mod, "type_routed_unicode_text", lambda _p, _t, *, select_all=False: True)

    rep_idx2 = interact_moment_workflow(
        validate_interact_moment_arguments(
            action="reply_comment",
            chat_name="Alice",
            query="December",
            comment_index=2,
            comment_text="Replying specifically to comment 2",
            confirm=True,
        )
    )
    assert rep_idx2["ok"] is True and rep_idx2["matched_comment"]["author"] == "Bob"
    # First click must land on comment #2 (`y ~ 324`, `x > col_l + 176` past `Reply 🎃🎃:`), NEVER comment #1 (`y ~ 274`)!
    assert abs(clicked_pts[0][1] - 324.4) <= 6.0
    assert clicked_pts[0][0] >= col_l + 180.0


def test_single_post_album_no_duplicate_on_scrollbar_fade_no_false_emoji_and_three_pin_tiles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.moments_navigation as nav_mod
    import wechat_mcp.moments_workflow as wf_mod

    # 1. Three adjacent `~138pt` `Pin` tiles separated by narrow `4pt` / `2pt` gutters must segment into 3 tiles
    pin3_img = Image.new("RGB", (1080, 920), (25, 25, 25))
    _paint_rect(pin3_img, Rect(0, 48, 1080, 240), (88, 118, 148))
    album_left, split_x, _ = detect_album_column_span(1080.0)
    t1_x = int(split_x + 12)
    t2_x = t1_x + 138 + 4  # 4px gutter (previously merged by `> 6` step-2 scan)
    t3_x = t2_x + 138 + 2  # 2px touching-border gutter (split by valley subdivision)
    for tx, col in ((t1_x, (165, 80, 60)), (t2_x, (65, 130, 175)), (t3_x, (90, 155, 85))):
        ImageDraw.Draw(pin3_img).rectangle((tx, 336, tx + 137, 473), fill=col)
    parsed_3pins = parse_album_frame(
        pin3_img,
        [_box("置顶", album_left, 344, 42, 18)],
        owner_name="Alice",
    )
    pinned_only = [p for p in parsed_3pins.posts if p.pinned]
    assert len(pinned_only) == 3
    assert [p.pin_index for p in pinned_only] == [0, 1, 2]

    # Workflow must emit all 3 horizontal `Pin` tiles (not deduplicate pin_index=1,2 against pin_index=0 at same y_top)
    pin3_snap = make_snapshot(pin3_img, window_id=889, title="WeChat (Window)")
    sess_3p = MomentsSession(22875, 100, "contact", "Alice", 889, 0.0, True, "new_window", None, False)
    sess_3p.capture_host = lambda: pin3_snap  # type: ignore[method-assign]
    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess_3p)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (pin3_snap, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda _s: None)
    monkeypatch.setattr(wf_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "post_scroll", lambda *_a, **_k: None)
    monkeypatch.setattr(wf_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        wf_mod,
        "ocr_region_banded",
        lambda *_a, **_k: [_box("置顶", album_left, 344, 42, 18), _box("Only 3 days of Moments are visible", 420, 560, 240, 16)],
    )
    res_3p = read_moments_workflow(
        validate_read_moments_arguments(chat_name="Alice", limit=5, offset=0, include_interactions=False)
    )
    assert res_3p["ok"] is True and res_3p["returned_count"] == 3

    # 2. Single-post contact album (`limit=5`, `include_interactions=True`) where:
    #    - `Details` misses the header text box (so `det_post.author` starts empty with `author_is_emoji=True`),
    #    - Boundary scroll attempts trigger a transient right-edge overlay scrollbar (`shift_dy == 0` with channel diff > 4).
    #    Must return `returned_count == 1` (never 3 duplicates!), drill `Details` once, and keep `author_is_emoji` unset.
    alb_base = Image.new("RGB", (1080, 860), (25, 25, 25))
    _paint_rect(alb_base, Rect(0, 48, 1080, 232), (88, 118, 148))
    thumb_r = Rect(split_x + 14, 336, 138, 138)
    ImageDraw.Draw(alb_base).rectangle(
        (int(thumb_r.x), int(thumb_r.y), int(thumb_r.right), int(thumb_r.bottom)),
        fill=(140, 96, 128),
    )
    alb_with_scrollbar = alb_base.copy()
    # Paint bright overlay scrollbar near right edge + mild 1-level hover jitter inside feed
    ImageDraw.Draw(alb_with_scrollbar).rectangle((1066, 160, 1073, 520), fill=(150, 150, 150))
    ImageDraw.Draw(alb_with_scrollbar).rectangle((int(split_x + 40), 540, int(split_x + 56), 556), fill=(35, 35, 35))

    s_alb_0 = make_snapshot(alb_base, window_id=888, title="WeChat (Window)")
    s_alb_1 = make_snapshot(alb_with_scrollbar, window_id=888, title="WeChat (Window)")

    det_single = Image.new("RGB", (1080, 860), (25, 25, 25))
    col_l, col_r = detect_moments_column_span(det_single, 0.0, 1080.0, [])
    av = _paint_avatar(det_single, col_l + 8, 118)
    _paint_dots_pill(det_single, col_r - 40, 232)
    ImageDraw.Draw(det_single).rectangle(
        (int(av.right + 12), 182, int(av.right + 180), 218),
        fill=(140, 96, 128),
    )
    s_det = make_snapshot(det_single, window_id=888, title="WeChat (Window)")

    alb_boxes = [
        _box("12月14日", album_left, 344, 62, 18),
        _box("没有咪比上海咪更懂魅影", thumb_r.right + 14, 346, 220, 16),
        _box("Meow for me, My angel of Meowsic！", thumb_r.right + 14, 368, 260, 16),
    ]
    # Deliberately omit author header box in Details to reproduce fallback to `base_item.author` ("抖啊抖")
    det_boxes = [
        _box("详情", 518, 62, 44, 16),
        _box("没有咪比上海咪更懂魅影", av.right + 12, 146, 220, 16),
        _box("Meow for me, My angel of Meowsic！", av.right + 12, 164, 260, 16),
        _box("2026-12-14 13:54", av.right + 12, 234, 132, 15),
    ]

    host_frames = [s_alb_0, s_alb_1, s_alb_0, s_alb_1]
    frame_cursor = 0
    details_entries = 0

    def next_host_frame() -> WindowSnapshot:
        nonlocal frame_cursor
        idx = min(frame_cursor, len(host_frames) - 1)
        frame_cursor += 1
        return host_frames[idx]

    def count_enter_details(*_a: Any, **_k: Any) -> tuple[WindowSnapshot, tuple[float, float]]:
        nonlocal details_entries
        details_entries += 1
        return (s_det, (26.0, 70.0))

    sess_1post = MomentsSession(
        22875, 100, "contact", "抖啊抖", 888, 0.0, True, "new_window", None, False
    )
    sess_1post.capture_host = next_host_frame  # type: ignore[method-assign]

    monkeypatch.setattr(wf_mod, "open_moments_session", lambda _sc, _cn: sess_1post)
    monkeypatch.setattr(wf_mod, "rewind_moments_to_top", lambda _s: (s_alb_0, 1))
    monkeypatch.setattr(wf_mod, "close_moments_session", lambda _s: None)
    monkeypatch.setattr(wf_mod, "enter_album_item_details", count_enter_details)
    monkeypatch.setattr(wf_mod, "return_from_details_to_album", lambda *_a, **_k: s_alb_0)
    monkeypatch.setattr(wf_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(wf_mod, "post_scroll", lambda *_a, **_k: None)
    monkeypatch.setattr(wf_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        wf_mod,
        "ocr_region_banded",
        lambda s, *_a, **_k: det_boxes if s is s_det else alb_boxes,
    )

    res = read_moments_workflow(
        validate_read_moments_arguments(
            chat_name="抖啊抖",
            scope="contact",
            limit=5,
            offset=0,
            include_interactions=True,
        )
    )
    assert res["ok"] is True
    assert res["returned_count"] == 1
    assert res["has_more"] is False
    assert details_entries == 1
    m0 = res["moments"][0]
    assert m0["author"] == "抖啊抖"
    assert "author_is_emoji" not in m0
    assert m0["time"] == "2026-12-14 13:54"

    # 3. Contacts-tab `moments_open_failed` falls through gracefully instead of aborting,
    #    whereas `moments_unavailable` (`Chats Only`) still propagates immediately.
    restored_slots: list[bool] = []
    main_img = Image.new("RGB", (920, 680), (25, 25, 25))
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin")
    fake_layout = type(
        "_L",
        (),
        {
            "nav_rail": Rect(0, 0, 60, 680),
            "sidebar_list": Rect(60, 0, 220, 680),
        },
    )()

    monkeypatch.setattr(nav_mod, "find_wechat_window_by_id", lambda _p, _w: {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds})
    monkeypatch.setattr(nav_mod, "capture_window", lambda _w: main_snap)
    monkeypatch.setattr(nav_mod, "detect_main_window_layout", lambda _im: fake_layout)
    monkeypatch.setattr(nav_mod, "_detect_nav_rail_icon_slots", lambda _im: [(30.0, 110.0, True), (30.0, 160.0, False)])
    monkeypatch.setattr(nav_mod, "get_upward_scroll_sign", lambda *_a: 1)
    monkeypatch.setattr(nav_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(nav_mod, "passive_click_context", lambda: _noop_ctx())
    monkeypatch.setattr(nav_mod, "click_screen_point", lambda *_a: None)
    monkeypatch.setattr(nav_mod, "post_scroll", lambda *_a: None)
    monkeypatch.setattr(nav_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(nav_mod, "ocr_region", lambda *_a: [_box("抖啊抖", 96, 140, 64, 18)])
    monkeypatch.setattr(nav_mod, "ocr_region_banded", lambda *_a: [_box("朋友圈", 340, 260, 52, 18)])
    monkeypatch.setattr(nav_mod, "_restore_nav_slot", lambda _p, _m, _o, sw: restored_slots.append(sw))
    orig_click_moments_row = nav_mod._click_moments_row_and_wait_album
    monkeypatch.setattr(
        nav_mod,
        "_click_moments_row_and_wait_album",
        lambda *_a, **_k: (_ for _ in ()).throw(MomentsError("moments_open_failed", "did not open")),
    )

    fallback_res = nav_mod._try_open_contact_album_via_contacts_tab(22875, 100, "抖啊抖")
    assert fallback_res == (None, None, False)
    assert restored_slots == [True]

    # 4. Details short emoji-author post with steel-blue location ("上海 · 静安寺") or likes ("♡ Alice")
    #    must NOT swallow caption or misclassify location/likes as `author`!
    det_emoji_img = Image.new("RGB", (1080, 720), (25, 25, 25))
    cl_e, cr_e = detect_moments_column_span(det_emoji_img, 0.0, 1080.0, [])
    av_e = _paint_avatar(det_emoji_img, cl_e + 8, 110)
    loc_box = _box("上海 · 静安寺", av_e.right + 12, 160, 96, 14)
    like_box = _box("♡ Alice, Bob", cl_e + 16, 208, 110, 15)
    _paint_steel_blue_box(det_emoji_img, loc_box.rect)
    _paint_steel_blue_box(det_emoji_img, like_box.rect)
    _paint_dots_pill(det_emoji_img, cr_e - 40, 182)
    parsed_det_emoji = parse_timeline_or_details_frame(
        det_emoji_img,
        [
            _box("详情", 518, 62, 44, 16),
            _box("好天气出去走走", av_e.right + 12, 138, 128, 16),
            loc_box,
            _box("2026-12-23 15:20", av_e.right + 12, 184, 128, 15),
            like_box,
        ],
        is_details=True,
    )
    assert len(parsed_det_emoji.posts) == 1
    p_em = parsed_det_emoji.posts[0]
    assert p_em.author == ""
    assert p_em.author_is_emoji is True
    assert p_em.text == "好天气出去走走"
    assert p_em.location == "上海 · 静安寺"
    assert p_em.likes == ["Alice", "Bob"]

    # 5. `close_moments_session` restores SLPS key focus to `main_wid`, and `_click_moments_row_and_wait_album`
    #    with `host_is_popover=True` pins `host_wid` (not `main_wid`) passively so layer==0 profile cards work.
    slps_restored: list[tuple[int, int]] = []
    monkeypatch.setattr(nav_mod, "require_foreground_session", _noop_ctx)
    monkeypatch.setattr(nav_mod, "_close_moments_aux_window", lambda *_a: None)
    monkeypatch.setattr(nav_mod, "is_routed_backend_available", lambda: True)
    monkeypatch.setattr(nav_mod, "is_live_wechat_pid", lambda _pid: True)
    monkeypatch.setattr(nav_mod, "ensure_slps_key_window", lambda p, w: slps_restored.append((p, w)) or True)
    close_moments_session(
        MomentsSession(22875, 100, "contact", "抖啊抖", 888, 0.0, True, "new_window", None, False)
    )
    assert slps_restored == [(22875, 100)]

    pinned_targets: list[tuple[int, int]] = []

    @contextmanager
    def record_target_ctx(p: int, w: int):
        pinned_targets.append((p, w))
        yield

    monkeypatch.setattr(nav_mod, "target_window_context", record_target_ctx)
    monkeypatch.setattr(nav_mod, "_snapshot_existing_aux_windows", lambda *_a, **_k: ({100, 250}, {}))
    monkeypatch.setattr(
        nav_mod,
        "_poll_opened_album_window",
        lambda *_a, **_k: ({"window_id": 888, "title": "WeChat (Window)", "bounds": Rect(0, 0, 800, 900)}, "new_window"),
    )
    card_snap = make_snapshot(Image.new("RGB", (300, 420), (30, 30, 30)), window_id=250, title="")
    orig_click_moments_row(
        22875, 100, 250, card_snap, _box("朋友圈", 24, 230, 48, 16), host_is_popover=True
    )
    assert pinned_targets == [(22875, 250)]





