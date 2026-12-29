from __future__ import annotations

from PIL import Image, ImageDraw
import pytest

from conftest import (
    make_dark_wechat_window,
    make_snapshot,
    paint_text_box,
)
import wechat_mcp.list_recent_chats_utils as lrc_mod
import wechat_mcp.wechat_accessibility as wx_ax
from wechat_mcp.wechat_vision import MainWindowLayout, OCRTextBox, Rect, WindowSnapshot


def _make_light_sidebar_window(
    width: int = 960,
    height: int = 720,
    nav_x: int = 60,
    sidebar_x: int = 300,
) -> Image.Image:
    img = Image.new("RGB", (width, height), (245, 245, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, nav_x - 1, height - 1), fill=(230, 230, 232))
    draw.rectangle((nav_x, 0, sidebar_x - 1, height - 1), fill=(238, 238, 238))
    draw.line((sidebar_x, 0, sidebar_x, height - 1), fill=(218, 218, 220))
    return img


def _paint_rect(
    img: Image.Image,
    rect: Rect,
    color: tuple[int, int, int],
) -> None:
    draw = ImageDraw.Draw(img)
    draw.rectangle(
        (
            int(rect.x),
            int(rect.y),
            max(int(rect.x), int(rect.right) - 1),
            max(int(rect.y), int(rect.bottom) - 1),
        ),
        fill=color,
    )


def _paint_rounded_avatar(
    img: Image.Image,
    x: int,
    y: int,
    size: int = 38,
    color: tuple[int, int, int] = (72, 118, 178),
    radius: int = 4,
) -> None:
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((x, y, x + size - 1, y + size - 1), radius=radius, fill=color)


def _paint_red_badge(
    img: Image.Image,
    rect: Rect,
    *,
    with_white_glyph: bool = False,
) -> None:
    draw = ImageDraw.Draw(img)
    x0, y0 = int(rect.x), int(rect.y)
    x1, y1 = max(x0 + 1, int(rect.right) - 1), max(y0 + 1, int(rect.bottom) - 1)
    r = max(2, min(x1 - x0, y1 - y0) // 2)
    draw.rounded_rectangle((x0, y0, x1, y1), radius=r, fill=(242, 74, 74))
    if with_white_glyph:
        cx = (x0 + x1) // 2
        cy = (y0 + y1) // 2
        draw.rectangle((cx - 1, max(y0 + 2, cy - 3), cx + 1, min(y1 - 2, cy + 3)), fill=(250, 250, 252))


def _blend_rgb(
    bg: tuple[int, int, int],
    fg: tuple[int, int, int],
    alpha: float,
) -> tuple[int, int, int]:
    return (
        int(round(bg[0] * (1.0 - alpha) + fg[0] * alpha)),
        int(round(bg[1] * (1.0 - alpha) + fg[1] * alpha)),
        int(round(bg[2] * (1.0 - alpha) + fg[2] * alpha)),
    )


def test_dark_and_light_badges_mentions_drafts_and_muted_counts() -> None:
    # 1. Dark Mode + English UI
    dark_img = make_dark_wechat_window(960, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=560)
    sb = Rect(60.0, 52.0, 240.0, 668.0)

    # Row 0: Direct contact with red numeric badge "3"
    _paint_rounded_avatar(dark_img, 72, 64, 38, (68, 128, 192))
    r0_badge = Rect(101.0, 59.0, 15.0, 15.0)
    _paint_red_badge(dark_img, r0_badge, with_white_glyph=True)
    r0_title = Rect(122.0, 68.0, 56.0, 14.0)
    r0_time = Rect(254.0, 70.0, 34.0, 11.0)
    r0_prev = Rect(122.0, 90.0, 130.0, 12.0)
    paint_text_box(dark_img, r0_title, (228, 228, 232))
    paint_text_box(dark_img, r0_time, (120, 120, 124))
    paint_text_box(dark_img, r0_prev, (124, 124, 128))

    # Row 1: Muted group with small red dot + [Someone@me] [128 messages] + trailing mute bell noise
    _paint_rounded_avatar(dark_img, 72, 132, 38, (92, 140, 98))
    r1_dot = Rect(106.0, 129.0, 9.0, 9.0)
    _paint_red_badge(dark_img, r1_dot, with_white_glyph=False)
    r1_title = Rect(122.0, 136.0, 78.0, 14.0)
    r1_time = Rect(248.0, 138.0, 40.0, 11.0)
    r1_ment = Rect(122.0, 158.0, 74.0, 12.0)
    r1_body = Rect(200.0, 158.0, 68.0, 12.0)
    r1_bell = Rect(282.0, 159.0, 10.0, 10.0)
    paint_text_box(dark_img, r1_title, (228, 228, 232))
    paint_text_box(dark_img, r1_time, (120, 120, 124))
    # 1x anti-aliased faint red stroke (alpha=0.18 over (38,38,40))
    faint_dark_red = _blend_rgb((38, 38, 40), (250, 81, 81), 0.18)
    paint_text_box(dark_img, r1_ment, faint_dark_red)
    paint_text_box(dark_img, r1_body, (124, 124, 128))
    paint_text_box(dark_img, r1_bell, (96, 96, 100))

    # Row 2: Read chat with 1x anti-aliased red [Draft] prefix
    _paint_rounded_avatar(dark_img, 72, 200, 38, (54, 168, 108))
    r2_title = Rect(122.0, 204.0, 84.0, 14.0)
    r2_time = Rect(234.0, 206.0, 54.0, 11.0)
    r2_draft = Rect(122.0, 226.0, 140.0, 12.0)
    paint_text_box(dark_img, r2_title, (228, 228, 232))
    paint_text_box(dark_img, r2_time, (120, 120, 124))
    paint_text_box(dark_img, Rect(122.0, 226.0, 36.0, 12.0), faint_dark_red)
    paint_text_box(dark_img, Rect(162.0, 226.0, 100.0, 12.0), (124, 124, 128))

    # Row 3: Contact sending literal gray "[Draft] final" and "[5 messages] summary" -> NOT draft / NOT unread
    _paint_rounded_avatar(dark_img, 72, 268, 38, (118, 104, 168))
    r3_title = Rect(122.0, 272.0, 58.0, 14.0)
    r3_prev = Rect(122.0, 294.0, 140.0, 12.0)
    paint_text_box(dark_img, r3_title, (228, 228, 232))
    paint_text_box(dark_img, r3_prev, (124, 124, 128))

    dark_boxes = [
        OCRTextBox("3", r0_badge, 0.99),
        OCRTextBox("Alice (Lab)", r0_title, 0.99),
        OCRTextBox("14：20", r0_time, 0.96),
        OCRTextBox("[5 messages] test", r0_prev, 0.95),
        OCRTextBox("Systems Sync", r1_title, 0.99),
        OCRTextBox("Dec 12", r1_time, 0.96),
        OCRTextBox("[Someone@me]", r1_ment, 0.97),
        OCRTextBox("[128 messages] Bob: check PR", r1_body, 0.95),
        OCRTextBox("/", r1_bell, 0.40),
        OCRTextBox("File Transfer", r2_title, 0.99),
        OCRTextBox("Yesterday", r2_time, 0.97),
        OCRTextBox("[Draft] meeting notes", r2_draft, 0.97),
        OCRTextBox("Charlie", r3_title, 0.99),
        OCRTextBox("[Draft] final", r3_prev, 0.96),
    ]
    rows_dark = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(dark_img), sb, ocr_fn=lambda _s, _r: dark_boxes
    )
    assert [r.to_dict() for r in rows_dark] == [
        {
            "chat_name": "Alice (Lab)",
            "time": "14:20",
            "preview": "[5 messages] test",
            "unread": True,
            "unread_badge": "number",
            "unread_count": 3,
        },
        {
            "chat_name": "Systems Sync",
            "time": "Dec 12",
            "preview": "[Someone@me] [128 messages] Bob: check PR",
            "unread": True,
            "unread_badge": "dot",
            "unread_count": 128,
            "mentioned_me": True,
        },
        {
            "chat_name": "File Transfer",
            "time": "Yesterday",
            "preview": "[Draft] meeting notes",
            "unread": False,
            "has_draft": True,
        },
        {
            "chat_name": "Charlie",
            "time": None,
            "preview": "[Draft] final",
            "unread": False,
        },
    ]

    # 2. Light Mode + Chinese UI (99+ capsule, bare muted dot, [有人@我], [草稿], split multi-box time)
    light_img = _make_light_sidebar_window(960, 720, nav_x=60, sidebar_x=300)
    faint_light_red = _blend_rgb((238, 238, 238), (250, 81, 81), 0.17)

    # Row 0: 99+ numeric badge + multi-box split Chinese timestamp ("昨天" + "早上" + "8:15")
    _paint_rounded_avatar(light_img, 72, 64, 38, (88, 146, 206))
    l0_badge = Rect(96.0, 58.0, 22.0, 15.0)
    _paint_red_badge(light_img, l0_badge, with_white_glyph=True)
    l0_title = Rect(122.0, 68.0, 64.0, 14.0)
    l0_t1 = Rect(216.0, 70.0, 22.0, 11.0)
    l0_t2 = Rect(241.0, 70.0, 22.0, 11.0)
    l0_t3 = Rect(266.0, 70.0, 24.0, 11.0)
    l0_prev = Rect(122.0, 90.0, 110.0, 12.0)
    paint_text_box(light_img, l0_title, (28, 28, 30))
    for tr in (l0_t1, l0_t2, l0_t3, l0_prev):
        paint_text_box(light_img, tr, (150, 150, 154))

    # Row 1: Bare muted red dot (no [N条] prefix) -> unread=True, unread_badge="dot", no unread_count
    _paint_rounded_avatar(light_img, 72, 132, 38, (112, 168, 122))
    l1_dot = Rect(106.0, 129.0, 9.0, 9.0)
    _paint_red_badge(light_img, l1_dot, with_white_glyph=False)
    l1_title = Rect(122.0, 136.0, 72.0, 14.0)
    l1_prev = Rect(122.0, 158.0, 108.0, 12.0)
    paint_text_box(light_img, l1_title, (28, 28, 30))
    paint_text_box(light_img, l1_prev, (150, 150, 154))

    # Row 2: Muted red dot + [草稿] -> unread=True, unread_badge="dot", has_draft=True, NO unread_count
    _paint_rounded_avatar(light_img, 72, 200, 38, (148, 124, 186))
    l2_dot = Rect(106.0, 197.0, 9.0, 9.0)
    _paint_red_badge(light_img, l2_dot, with_white_glyph=False)
    l2_title = Rect(122.0, 204.0, 72.0, 14.0)
    l2_prev = Rect(122.0, 226.0, 126.0, 12.0)
    paint_text_box(light_img, l2_title, (28, 28, 30))
    paint_text_box(light_img, Rect(122.0, 226.0, 34.0, 12.0), faint_light_red)
    paint_text_box(light_img, Rect(160.0, 226.0, 88.0, 12.0), (150, 150, 154))

    light_boxes = [
        OCRTextBox("99+", l0_badge, 0.98),
        OCRTextBox("张老师（课题组）", l0_title, 0.99),
        OCRTextBox("昨天", l0_t1, 0.96),
        OCRTextBox("早上", l0_t2, 0.96),
        OCRTextBox("8:15", l0_t3, 0.96),
        OCRTextBox("收到终稿", l0_prev, 0.96),
        OCRTextBox("订阅号消息", l1_title, 0.99),
        OCRTextBox("今日精选推送", l1_prev, 0.95),
        OCRTextBox("科研讨论组", l2_title, 0.99),
        OCRTextBox("[草稿] [3条] 待确认", l2_prev, 0.96),
    ]
    rows_light = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(light_img), sb, ocr_fn=lambda _s, _r: light_boxes
    )
    assert [r.to_dict() for r in rows_light] == [
        {
            "chat_name": "张老师（课题组）",
            "time": "昨天 早上 8:15",
            "preview": "收到终稿",
            "unread": True,
            "unread_badge": "number",
            "unread_count": 99,
            "unread_count_capped": True,
        },
        {
            "chat_name": "订阅号消息",
            "time": None,
            "preview": "今日精选推送",
            "unread": True,
            "unread_badge": "dot",
        },
        {
            "chat_name": "科研讨论组",
            "time": None,
            "preview": "[草稿] [3条] 待确认",
            "unread": True,
            "unread_badge": "dot",
            "has_draft": True,
        },
    ]


def test_red_avatars_white_logo_digits_and_group_mosaics_resist_false_positives() -> None:
    img = make_dark_wechat_window(960, 760, nav_x=60, sidebar_x=300, header_y=52, composer_y=600)
    sb = Rect(60.0, 52.0, 240.0, 708.0)

    # Row 0: Pure solid-red rounded avatar (no badge) -> unread=False
    _paint_rounded_avatar(img, 72, 64, 38, (228, 62, 62))
    t0 = Rect(122.0, 68.0, 76.0, 14.0)
    paint_text_box(img, t0, (228, 228, 232))

    # Row 1: Red corporate logo avatar with white strokes carving out a top-right red sub-block
    # AND OCR reading "58" inside the avatar -> unread=False
    _paint_rounded_avatar(img, 72, 132, 38, (232, 66, 66))
    _paint_rect(img, Rect(90.0, 132.0, 3.0, 38.0), (248, 248, 250))
    _paint_rect(img, Rect(72.0, 148.0, 38.0, 3.0), (248, 248, 250))
    logo_digit_box = Rect(93.0, 135.0, 14.0, 11.0)
    t1 = Rect(122.0, 136.0, 80.0, 14.0)
    paint_text_box(img, t1, (228, 228, 232))

    # Row 2: 2x2 / 3x3 group mosaic avatar whose top-right mini-tile is red (inset inside 38x38 tile) -> unread=False
    _paint_rounded_avatar(img, 72, 200, 38, (76, 76, 80))
    _paint_rect(img, Rect(96.0, 202.0, 12.0, 12.0), (236, 70, 70))
    t2 = Rect(122.0, 204.0, 84.0, 14.0)
    paint_text_box(img, t2, (228, 228, 232))

    # Row 3: Solid-red avatar + genuine protruding muted red dot -> unread=True, unread_badge="dot"
    _paint_rounded_avatar(img, 72, 268, 38, (228, 62, 62))
    _paint_red_badge(img, Rect(105.0, 264.0, 9.0, 9.0), with_white_glyph=False)
    t3 = Rect(122.0, 272.0, 88.0, 14.0)
    paint_text_box(img, t3, (228, 228, 232))

    # Row 4: Solid-red avatar + genuine protruding numeric red badge ("7") -> unread=True, unread_badge="number", count=7
    _paint_rounded_avatar(img, 72, 336, 38, (228, 62, 62))
    r4_badge = Rect(101.0, 330.0, 16.0, 15.0)
    _paint_red_badge(img, r4_badge, with_white_glyph=True)
    t4 = Rect(122.0, 340.0, 88.0, 14.0)
    paint_text_box(img, t4, (228, 228, 232))

    boxes = [
        OCRTextBox("Red Avatar", t0, 0.99),
        OCRTextBox("58", logo_digit_box, 0.95),
        OCRTextBox("Brand Official", t1, 0.99),
        OCRTextBox("Mosaic Group", t2, 0.99),
        OCRTextBox("Red With Dot", t3, 0.99),
        OCRTextBox("7", r4_badge, 0.98),
        OCRTextBox("Red With Count", t4, 0.99),
    ]
    rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(img), sb, ocr_fn=lambda _s, _r: boxes
    )
    by_name = {r.chat_name: r.to_dict() for r in rows}
    assert by_name["Red Avatar"]["unread"] is False
    assert "unread_badge" not in by_name["Red Avatar"]
    assert by_name["Brand Official"]["unread"] is False
    assert "unread_count" not in by_name["Brand Official"]
    assert by_name["Mosaic Group"]["unread"] is False
    assert by_name["Red With Dot"]["unread"] is True
    assert by_name["Red With Dot"]["unread_badge"] == "dot"
    assert "unread_count" not in by_name["Red With Dot"]
    assert by_name["Red With Count"]["unread"] is True
    assert by_name["Red With Count"]["unread_badge"] == "number"
    assert by_name["Red With Count"]["unread_count"] == 7


def test_top_orphan_previews_night_shift_red_ink_and_micro_crop_badge_ocr() -> None:
    # Warm Night-Shift tinted dark sidebar background (R-G=+8, R-B=+14 on background itself)
    img = Image.new("RGB", (900, 680), (54, 46, 40))
    sb = Rect(60.0, 52.0, 240.0, 600.0)

    # Top-edge orphan bright-yellow emoji Line-2 preview at y=60 (38pt above real Row 1 at y=98)
    orphan_emoji = Rect(120.0, 60.0, 92.0, 14.0)
    paint_text_box(img, orphan_emoji, (245, 221, 86))

    # Real Row 1 at y=98 with single-digit red badge missed by full-sidebar OCR -> recovered via micro-crop
    _paint_rounded_avatar(img, 72, 94, 38, (76, 124, 178))
    b1_rect = Rect(102.0, 89.0, 15.0, 15.0)
    _paint_red_badge(img, b1_rect, with_white_glyph=True)
    r1_title = Rect(120.0, 98.0, 68.0, 14.0)
    r1_prev = Rect(120.0, 120.0, 130.0, 12.0)
    paint_text_box(img, r1_title, (232, 224, 218))
    # Warm gray preview text (same warm offset as background -> zero red_shift)
    paint_text_box(img, r1_prev, (134, 126, 120))

    # Real Row 2 at y=166 with warm-tinted faint red [@All] tag + numeric badge whose micro-crop still fails
    _paint_rounded_avatar(img, 72, 162, 38, (96, 144, 108))
    b2_rect = Rect(102.0, 157.0, 15.0, 15.0)
    _paint_red_badge(img, b2_rect, with_white_glyph=True)
    r2_title = Rect(120.0, 166.0, 76.0, 14.0)
    r2_prev = Rect(120.0, 188.0, 136.0, 12.0)
    paint_text_box(img, r2_title, (232, 224, 218))
    paint_text_box(img, Rect(120.0, 188.0, 32.0, 12.0), _blend_rgb((54, 46, 40), (250, 81, 81), 0.19))
    paint_text_box(img, Rect(156.0, 188.0, 100.0, 12.0), (134, 126, 120))

    snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 900.0, 680.0),
        cg_image=object(),
        image_1x=img,
    )
    ocr_calls: list[tuple[Rect | None, dict[str, object]]] = []

    def fake_ocr(
        _snap: WindowSnapshot,
        region: Rect | None = None,
        **kwargs: object,
    ) -> list[OCRTextBox]:
        ocr_calls.append((region, kwargs))
        if kwargs.get("languages") == ("en-US",):
            assert region is not None
            if region.y < 120.0:
                return [OCRTextBox("l", b1_rect, 0.42)]  # sans-serif '1' alias
            return []
        return [
            OCRTextBox("Haha nice!", orphan_emoji, 0.92),
            OCRTextBox("Alice", r1_title, 0.99),
            OCRTextBox("[Draft] warm gray literal", r1_prev, 0.96),
            OCRTextBox("Team Notice", r2_title, 0.99),
            OCRTextBox("[@All] release tonight", r2_prev, 0.96),
        ]

    rows = lrc_mod.extract_sidebar_chat_rows(snap, sb, ocr_fn=fake_ocr)
    assert [r.to_dict() for r in rows] == [
        {
            "chat_name": "Alice",
            "time": None,
            "preview": "[Draft] warm gray literal",
            "unread": True,
            "unread_badge": "number",
            "unread_count": 1,
        },
        {
            "chat_name": "Team Notice",
            "time": None,
            "preview": "[@All] release tonight",
            "unread": True,
            "unread_badge": "number",
            "mentioned_me": True,
        },
    ]
    assert len(ocr_calls) == 3  # 1 full sidebar + 2 micro-crops


def test_narrow_and_wide_sidebar_row_metadata_and_collapsed_zero_scroll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Collapsed <110pt sidebar: zero OCR, zero scroll
    collapsed_img = make_dark_wechat_window(520, 480, nav_x=60, sidebar_x=136, header_y=52, composer_y=360)
    hdr_rect = Rect(154.0, 18.0, 96.0, 16.0)
    paint_text_box(collapsed_img, hdr_rect, (228, 228, 232))
    collapsed_snap = make_snapshot(collapsed_img)
    collapsed_layout = MainWindowLayout(
        window_size=(520, 480),
        nav_rail=Rect(0.0, 0.0, 60.0, 480.0),
        sidebar_search_bar=Rect(60.0, 0.0, 76.0, 52.0),
        sidebar_list=Rect(60.0, 52.0, 76.0, 428.0),
        chat_pane=Rect(136.0, 0.0, 384.0, 480.0),
        chat_header=Rect(136.0, 0.0, 384.0, 52.0),
        message_area=Rect(136.0, 52.0, 384.0, 308.0),
        composer_area=Rect(136.0, 360.0, 384.0, 120.0),
    )
    ocr_regions: list[Rect] = []
    monkeypatch.setattr(
        wx_ax,
        "get_or_capture_main_window",
        lambda **_kw: (100, collapsed_snap, collapsed_layout),
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, reg=None: (
            ocr_regions.append(reg)  # type: ignore[arg-type]
            or [OCRTextBox("File Transfer", hdr_rect, 0.99)]
        ),
    )
    monkeypatch.setattr(
        wx_ax,
        "post_scroll",
        lambda *_a: (_ for _ in ()).throw(AssertionError("must not scroll collapsed sidebar")),
    )
    res_collapsed = wx_ax.inspect_recent_chats(limit=20, unread_only=True)
    assert res_collapsed == {
        "current_chat": "File Transfer",
        "sidebar_collapsed": True,
        "recent_chats": [],
        "returned_count": 0,
        "scanned_count": 0,
        "offset": 0,
        "next_offset": None,
        "has_more": False,
    }
    assert len(ocr_regions) == 1  # header only, zero sidebar OCR

    # 2. Narrow 118pt sidebar with elided time ("Yester...") + Ultra-wide 620pt sidebar with
    #    Line-2 standalone timestamp AND long preview spanning into right timestamp column
    narrow_img = make_dark_wechat_window(720, 560, nav_x=60, sidebar_x=178, header_y=51, composer_y=420)
    narrow_sb = Rect(60.0, 51.0, 118.0, 509.0)
    nt = Rect(118.0, 68.0, 28.0, 14.0)
    nelided = Rect(148.0, 70.0, 24.0, 11.0)
    paint_text_box(narrow_img, nt, (228, 228, 232))
    paint_text_box(narrow_img, nelided, (118, 118, 122))
    narrow_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(narrow_img),
        narrow_sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("Alice", nt, 0.99),
            OCRTextBox("Ye...", nelided, 0.90),
        ],
    )
    assert narrow_rows[0].to_dict() == {
        "chat_name": "Alice",
        "time": None,
        "preview": None,
        "unread": False,
    }

    wide_img = make_dark_wechat_window(1024, 768, nav_x=60, sidebar_x=680, header_y=52, composer_y=610)
    wide_sb = Rect(60.0, 52.0, 620.0, 716.0)
    wt1 = Rect(118.0, 72.0, 320.0, 15.0)
    wt2 = Rect(446.0, 72.0, 206.0, 15.0)
    w_line2_time = Rect(632.0, 94.0, 36.0, 12.0)
    r2_title = Rect(118.0, 142.0, 120.0, 15.0)
    r2_time = Rect(628.0, 144.0, 40.0, 12.0)
    r2_long_prev_a = Rect(118.0, 165.0, 460.0, 12.0)
    r2_long_prev_b = Rect(584.0, 165.0, 78.0, 12.0)  # inside right column, must NOT be dropped!
    for r in (wt1, wt2, r2_title):
        paint_text_box(wide_img, r, (228, 228, 232))
    for r in (w_line2_time, r2_time, r2_long_prev_a, r2_long_prev_b):
        paint_text_box(wide_img, r, (116, 116, 120))
    wide_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(wide_img),
        wide_sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("Distributed Systems Research", wt1, 0.99),
            OCRTextBox("Weekly Sync Group", wt2, 0.99),
            OCRTextBox("昨天", w_line2_time, 0.97),
            OCRTextBox("Paper Reading", r2_title, 0.99),
            OCRTextBox("14:05", r2_time, 0.97),
            OCRTextBox("Please check experiment table before", r2_long_prev_a, 0.96),
            OCRTextBox("18:00", r2_long_prev_b, 0.96),
        ],
    )
    assert [r.to_dict() for r in wide_rows] == [
        {
            "chat_name": "Distributed Systems Research Weekly Sync Group",
            "time": "昨天",
            "preview": None,
            "unread": False,
        },
        {
            "chat_name": "Paper Reading",
            "time": "14:05",
            "preview": "Please check experiment table before 18:00",
            "unread": False,
        },
    ]


def _build_sidebar_frame(
    specs: list[dict[str, object]],
    *,
    win_h: int = 330,
    draw_scrollbar_thumb_y: int | None = None,
) -> tuple[WindowSnapshot, MainWindowLayout, list[OCRTextBox]]:
    img = make_dark_wechat_window(860, win_h, nav_x=60, sidebar_x=300, header_y=52, composer_y=win_h - 100)
    sb = Rect(60.0, 52.0, 240.0, float(win_h - 52))
    hdr_box = Rect(320.0, 18.0, 96.0, 16.0)
    paint_text_box(img, hdr_box, (228, 228, 232))
    boxes: list[OCRTextBox] = [OCRTextBox("File Transfer", hdr_box, 0.99)]

    for spec in specs:
        y = float(spec["y"])
        name = str(spec["name"])
        av_color = spec.get("color", (74, 122, 180))
        _paint_rounded_avatar(img, 72, max(53, int(y) - 4), 36, av_color)  # type: ignore[arg-type]
        t_rect = Rect(120.0, y, 92.0, 14.0)
        paint_text_box(img, t_rect, (228, 228, 232))
        boxes.append(OCRTextBox(name, t_rect, 0.99))

        tm = spec.get("time")
        if isinstance(tm, str):
            tm_rect = Rect(246.0, y + 2.0, 42.0, 11.0)
            paint_text_box(img, tm_rect, (120, 120, 124))
            boxes.append(OCRTextBox(tm, tm_rect, 0.97))

        unread_num = spec.get("unread_num")
        if isinstance(unread_num, int):
            b_rect = Rect(100.0, max(53.0, y - 8.0), 15.0, 15.0)
            _paint_red_badge(img, b_rect, with_white_glyph=True)
            boxes.append(OCRTextBox(str(unread_num), b_rect, 0.99))

        prev = spec.get("preview")
        if isinstance(prev, str):
            p_rect = Rect(120.0, y + 21.0, 130.0, 12.0)
            paint_text_box(img, p_rect, (122, 122, 126))
            boxes.append(OCRTextBox(prev, p_rect, 0.96))

    if draw_scrollbar_thumb_y is not None:
        # 8pt transient scrollbar thumb in right margin [sb.right-10 .. sb.right-2]
        _paint_rect(img, Rect(290.0, float(draw_scrollbar_thumb_y), 8.0, 56.0), (145, 145, 150))

    layout = MainWindowLayout(
        window_size=(860, win_h),
        nav_rail=Rect(0.0, 0.0, 60.0, float(win_h)),
        sidebar_search_bar=Rect(60.0, 0.0, 240.0, 52.0),
        sidebar_list=sb,
        chat_pane=Rect(300.0, 0.0, 560.0, float(win_h)),
        chat_header=Rect(300.0, 0.0, 560.0, 52.0),
        message_area=Rect(300.0, 52.0, 560.0, float(win_h - 152)),
        composer_area=Rect(300.0, float(win_h - 100), 560.0, 100.0),
    )
    return make_snapshot(img), layout, boxes


def test_zero_scroll_fast_paths_scroll_stitching_and_finally_rewind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(lrc_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(lrc_mod, "ensure_main_window_frontmost", lambda *_a, **_kw: False)
    monkeypatch.setattr(
        wx_ax,
        "click_screen_point",
        lambda *_a: (_ for _ in ()).throw(AssertionError("zero-click invariant violated")),
    )
    monkeypatch.setattr(
        wx_ax,
        "right_click_screen_point",
        lambda *_a: (_ for _ in ()).throw(AssertionError("zero-click invariant violated")),
    )

    # 1. Short inbox with >=64pt blank bottom space: limit=20 incurs ZERO post_scroll calls and has_more=False
    short_snap, short_layout, short_boxes = _build_sidebar_frame(
        [
            {"name": "Pinned A", "y": 68.0, "time": "12:00", "preview": "ok"},
            {"name": "Pinned B", "y": 134.0, "time": "11:30", "preview": "thanks", "unread_num": 2},
        ],
        win_h=420,
    )
    scroll_events: list[int] = []
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (111, short_snap, short_layout))
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap, reg=None: (
            [b for b in short_boxes if reg is None or (b.rect.y >= reg.y - 2 and b.rect.x >= reg.x - 2)]
        ),
    )
    monkeypatch.setattr(wx_ax, "post_scroll", lambda _c, d: scroll_events.append(d))

    res_short = wx_ax.inspect_recent_chats(limit=20)
    assert scroll_events == []
    assert res_short["has_more"] is False
    assert res_short["returned_count"] == 2
    assert res_short["scanned_count"] == 2

    # 2. Multi-frame downward scroll + bottom_clipped completion + duplicate group name preservation +
    #    scrollbar-thumb-masked top rewind in 1 burst!
    f0_snap, f_layout, f0_boxes = _build_sidebar_frame(
        [
            {"name": "Course Group", "y": 68.0, "time": "14:10", "preview": "Spring semester", "color": (70, 120, 190)},
            {"name": "Pinned Read", "y": 134.0, "time": "13:50", "preview": "All set", "color": (90, 140, 100)},
            {"name": "Clipped Chat", "y": 202.0, "time": "13:20", "color": (150, 110, 170)},  # y > 230-38=192 -> bottom_clipped!
        ],
        win_h=230,
    )
    f1_snap, _, f1_boxes = _build_sidebar_frame(
        [
            {"name": "Pinned Read", "y": 66.0, "time": "13:50", "preview": "All set", "color": (90, 140, 100)},
            {"name": "Clipped Chat", "y": 132.0, "time": "13:20", "preview": "Recovered preview!", "unread_num": 4, "color": (150, 110, 170)},
        ],
        win_h=230,
        draw_scrollbar_thumb_y=90,
    )
    f2_snap, _, f2_boxes = _build_sidebar_frame(
        [
            {"name": "Clipped Chat", "y": 66.0, "time": "13:20", "preview": "Recovered preview!", "unread_num": 4, "color": (150, 110, 170)},
            {"name": "Course Group", "y": 132.0, "time": "Yesterday", "preview": "Fall archive", "unread_num": 1, "color": (180, 130, 70)},
        ],
        win_h=230,
        draw_scrollbar_thumb_y=130,
    )
    # Rewound top frame WITH transient scrollbar thumb still visible in right margin!
    f0_thumb_snap, _, _ = _build_sidebar_frame(
        [
            {"name": "Course Group", "y": 68.0, "time": "14:10", "preview": "Spring semester", "color": (70, 120, 190)},
            {"name": "Pinned Read", "y": 134.0, "time": "13:50", "preview": "All set", "color": (90, 140, 100)},
            {"name": "Clipped Chat", "y": 202.0, "time": "13:20", "color": (150, 110, 170)},
        ],
        win_h=230,
        draw_scrollbar_thumb_y=60,
    )

    state = {"pos": 0}
    frames = [
        (f0_snap, f0_boxes),
        (f1_snap, f1_boxes),
        (f2_snap, f2_boxes),
    ]

    def fake_find_win(_pid: int) -> dict[str, object]:
        return {"window_id": 1, "title": "Weixin", "bounds": f0_snap.bounds}

    def fake_capture(_win: dict[str, object]) -> WindowSnapshot:
        if state["pos"] == -1:
            return f0_thumb_snap
        return frames[state["pos"]][0]

    def fake_scroll(_center: tuple[float, float], delta: int) -> None:
        scroll_events.append(delta)
        if delta < 0:
            state["pos"] = min(len(frames) - 1, state["pos"] + 1)
        elif delta > 0:
            state["pos"] = -1  # top with scrollbar thumb

    def fake_ocr(snap: WindowSnapshot, reg: Rect | None = None) -> list[OCRTextBox]:
        for s_item, b_list in frames:
            if snap is s_item:
                return [
                    b
                    for b in b_list
                    if reg is None or (b.rect.y >= reg.y - 2 and b.rect.x >= reg.x - 2)
                ]
        return [b for b in f0_boxes if reg is None or (b.rect.y >= reg.y - 2 and b.rect.x >= reg.x - 2)]

    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (111, f0_snap, f_layout))
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", fake_find_win)
    monkeypatch.setattr(wx_ax, "capture_window", fake_capture)
    monkeypatch.setattr(wx_ax, "post_scroll", fake_scroll)
    monkeypatch.setattr(wx_ax, "ocr_region", fake_ocr)

    # Default call (limit=None, unread_only=False): strictly ZERO scrolls!
    scroll_events.clear()
    res_default = wx_ax.inspect_recent_chats()
    assert scroll_events == []
    assert [r["chat_name"] for r in res_default["recent_chats"]] == [
        "Course Group",
        "Pinned Read",
        "Clipped Chat",
    ]

    # limit=4: scrolls down 2 steps, completes Clipped Chat's preview+badge, keeps second "Course Group",
    # and rewinds to top in a single 3-wheel burst despite scrollbar thumb!
    scroll_events.clear()
    state["pos"] = 0
    res_paged = wx_ax.inspect_recent_chats(limit=4)
    down_scrolls = [d for d in scroll_events if d < 0]
    up_scrolls = [d for d in scroll_events if d > 0]
    assert len(down_scrolls) == 2
    assert len(up_scrolls) == 3  # 1 rewind round (3 wheel events) matched top_sig_0 despite thumb!
    assert [r["chat_name"] for r in res_paged["recent_chats"]] == [
        "Course Group",
        "Pinned Read",
        "Clipped Chat",
        "Course Group",
    ]
    assert res_paged["recent_chats"][2]["preview"] == "Recovered preview!"
    assert res_paged["recent_chats"][2]["unread_count"] == 4
    assert res_paged["recent_chats"][3]["preview"] == "Fall archive"

    # unread_only=True: scans past pinned read rows and filters to unread rows only
    scroll_events.clear()
    state["pos"] = 0
    res_unread = wx_ax.inspect_recent_chats(limit=2, unread_only=True)
    assert [r["chat_name"] for r in res_unread["recent_chats"]] == [
        "Clipped Chat",
        "Course Group",
    ]
    assert res_unread["returned_count"] == 2
    assert res_unread["scanned_count"] == 4
    assert any(d > 0 for d in scroll_events)


def test_finally_rewinds_after_initial_calibration_exception_and_skips_unscrollable_rewind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(lrc_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(lrc_mod, "ensure_main_window_frontmost", lambda *_a, **_kw: False)

    f0_snap, f_layout, f0_boxes = _build_sidebar_frame(
        [
            {"name": "Row 1", "y": 68.0, "preview": "hi"},
            {"name": "Row 2", "y": 134.0, "preview": "there"},
        ],
        win_h=210,
    )
    shifted_snap, _, _ = _build_sidebar_frame(
        [
            {"name": "Row 2", "y": 68.0, "preview": "there"},
        ],
        win_h=210,
    )

    # Case A: Uncalibrated _CACHED_UPWARD_SCROLL_SIGN -> get_upward_scroll_sign mutates viewport,
    # then capture raises before first loop scroll -> finally MUST still rewind and invalidate cache!
    scroll_events: list[int] = []
    invalidated = {"n": 0}
    cap_calls = {"n": 0}

    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", None)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (111, f0_snap, f_layout))
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "title": "Weixin", "bounds": f0_snap.bounds},
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, reg=None: [
            b for b in f0_boxes if reg is None or (b.rect.y >= reg.y - 2 and b.rect.x >= reg.x - 2)
        ],
    )

    def fake_calibrate(_win: dict[str, object], _sb: Rect) -> int:
        wx_ax._CACHED_UPWARD_SCROLL_SIGN = 1
        return 1

    def fake_capture_fail_once(_win: dict[str, object]) -> WindowSnapshot:
        cap_calls["n"] += 1
        if cap_calls["n"] == 1:
            raise RuntimeError("transient post-calibration capture failure")
        return f0_snap

    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", fake_calibrate)
    monkeypatch.setattr(wx_ax, "capture_window", fake_capture_fail_once)
    monkeypatch.setattr(wx_ax, "post_scroll", lambda _c, d: scroll_events.append(d))
    monkeypatch.setattr(
        wx_ax,
        "invalidate_main_window_cache",
        lambda: invalidated.__setitem__("n", invalidated["n"] + 1),
    )

    with pytest.raises(RuntimeError, match="transient post-calibration"):
        wx_ax.inspect_recent_chats(limit=10)
    assert any(d > 0 for d in scroll_events)
    assert invalidated["n"] >= 1

    # Case B: Unscrollable sidebar (stationary for 2 downward attempts, last_sig == top_sig_0)
    # skips redundant upward burst scrolls in finally!
    scroll_events.clear()
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wx_ax, "capture_window", lambda _w: f0_snap)
    res_unscrollable = wx_ax.inspect_recent_chats(limit=10)
    assert all(d < 0 for d in scroll_events)
    assert len(scroll_events) == 2
    assert res_unscrollable["has_more"] is False
    _ = shifted_snap


def test_pinned_chats_banner_english_bare_muted_counts_and_1x_ocr_jitter_overlap() -> None:
    img = make_dark_wechat_window(960, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=560)
    sb = Rect(60.0, 52.0, 240.0, 668.0)

    # Row 0: Pinned family group
    _paint_rounded_avatar(img, 72, 64, 38, (88, 128, 178))
    r0_t = Rect(122.0, 68.0, 108.0, 14.0)
    r0_tm = Rect(248.0, 70.0, 40.0, 11.0)
    r0_p = Rect(122.0, 90.0, 130.0, 12.0)
    paint_text_box(img, r0_t, (228, 228, 232))
    paint_text_box(img, r0_tm, (120, 120, 124))
    paint_text_box(img, r0_p, (124, 124, 128))

    # Sticky banner: "Hide pinned chats" (no time, no preview) -> must be dropped!
    banner_rect = Rect(118.0, 136.0, 116.0, 13.0)
    paint_text_box(img, banner_rect, (190, 190, 196))

    # Row 1: Muted group with English bare fullwidth "［297］" count -> unread_count=297
    _paint_rounded_avatar(img, 72, 184, 38, (96, 144, 102))
    _paint_red_badge(img, Rect(106.0, 181.0, 9.0, 9.0), with_white_glyph=False)
    r1_t = Rect(122.0, 188.0, 110.0, 14.0)
    r1_tm = Rect(250.0, 190.0, 38.0, 11.0)
    r1_p = Rect(122.0, 210.0, 140.0, 12.0)
    paint_text_box(img, r1_t, (228, 228, 232))
    paint_text_box(img, r1_tm, (120, 120, 124))
    paint_text_box(img, r1_p, (124, 124, 128))

    # Row 2: Muted group with 1 message starting with "[2026] CFP" -> must NOT claim 2026 unread!
    _paint_rounded_avatar(img, 72, 252, 38, (140, 112, 168))
    _paint_red_badge(img, Rect(106.0, 249.0, 9.0, 9.0), with_white_glyph=False)
    r2_t = Rect(122.0, 256.0, 96.0, 14.0)
    r2_p = Rect(122.0, 278.0, 130.0, 12.0)
    paint_text_box(img, r2_t, (228, 228, 232))
    paint_text_box(img, r2_p, (124, 124, 128))

    # Row 3: Read chat with "[42] answer" -> unread=False, no unread_count
    _paint_rounded_avatar(img, 72, 320, 38, (110, 136, 154))
    r3_t = Rect(122.0, 324.0, 84.0, 14.0)
    r3_p = Rect(122.0, 346.0, 120.0, 12.0)
    paint_text_box(img, r3_t, (228, 228, 232))
    paint_text_box(img, r3_p, (124, 124, 128))

    rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(img),
        sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("相亲相爱一家人⑤", r0_t, 0.99),
            OCRTextBox("09/30", r0_tm, 0.97),
            OCRTextBox("Sonia阿姨：@勇往直前", r0_p, 0.96),
            OCRTextBox("Hide pinned chats", banner_rect, 0.98),
            OCRTextBox("除了三星什么都买群", r1_t, 0.99),
            OCRTextBox("05:49", r1_tm, 0.97),
            OCRTextBox("［297］木啊木哇木：V", r1_p, 0.96),
            OCRTextBox("Sys Conf", r2_t, 0.99),
            OCRTextBox("[2026] CFP deadline", r2_p, 0.96),
            OCRTextBox("Book Club", r3_t, 0.99),
            OCRTextBox("[42] chapter notes", r3_p, 0.96),
        ],
    )
    assert [r.to_dict() for r in rows] == [
        {
            "chat_name": "相亲相爱一家人⑤",
            "time": "09/30",
            "preview": "Sonia阿姨：@勇往直前",
            "unread": False,
        },
        {
            "chat_name": "除了三星什么都买群",
            "time": "05:49",
            "preview": "［297］木啊木哇木：V",
            "unread": True,
            "unread_badge": "dot",
            "unread_count": 297,
        },
        {
            "chat_name": "Sys Conf",
            "time": None,
            "preview": "[2026] CFP deadline",
            "unread": True,
            "unread_badge": "dot",
        },
        {
            "chat_name": "Book Club",
            "time": None,
            "preview": "[42] chapter notes",
            "unread": False,
        },
    ]

    # Verify cross-frame overlap stitching tolerates 1x OCR glyph jitter ("相亲相爱一家人⑤" vs "相亲相愛一家人®")
    acc = [rows[0]]
    jittered_next = [
        lrc_mod.SidebarChatRow(
            chat_name="相亲相愛一家人®",
            title_rect=r0_t,
            screen_target=rows[0].screen_target,
            time="09/30",
            preview="Sonia阿姨：@勇往直前",
        ),
        rows[1],
    ]
    added, _ = lrc_mod._merge_sidebar_rows(acc, jittered_next)
    assert added == 1
    assert [r.chat_name for r in acc] == ["相亲相爱一家人⑤", "除了三星什么都买群"]


def test_light_mode_dots_white_dark_avatars_thin_banner_clipped_overlap_and_selected_bottom() -> None:
    # 1. Light Mode circular red dots (blue & red avatars, normal & selected rows) + white-bg red-logo avatar
    light = _make_light_sidebar_window(960, 720, nav_x=60, sidebar_x=300)
    sb = Rect(60.0, 52.0, 240.0, 668.0)
    draw = ImageDraw.Draw(light)

    # Selected row background at Row 1
    draw.rectangle((60, 122, 299, 188), fill=(220, 220, 222))

    # Row 0: Light Mode blue avatar + 10pt circular muted red dot + [14] -> MUST stay "dot" + count=14!
    _paint_rounded_avatar(light, 72, 64, 38, (76, 132, 196))
    draw.ellipse((105, 60, 114, 69), fill=(242, 74, 74))
    t0 = Rect(122.0, 68.0, 84.0, 14.0)
    p0 = Rect(122.0, 90.0, 130.0, 12.0)
    paint_text_box(light, t0, (26, 26, 28))
    paint_text_box(light, p0, (148, 148, 152))

    # Row 1 (selected row): Red avatar + 9pt circular muted red dot + [8条] -> MUST stay "dot" + count=8!
    _paint_rounded_avatar(light, 72, 132, 38, (228, 64, 64))
    draw.ellipse((106, 128, 114, 136), fill=(242, 74, 74))
    t1 = Rect(122.0, 136.0, 84.0, 14.0)
    p1 = Rect(122.0, 158.0, 130.0, 12.0)
    paint_text_box(light, t1, (26, 26, 28))
    paint_text_box(light, p1, (132, 132, 136))

    # Row 2: Pure white (#FFFFFF) avatar on Light Mode (diff < 12) with inner red "T" logo at [78..103]x[204..228] -> unread=False!
    _paint_rounded_avatar(light, 72, 200, 38, (255, 255, 255))
    draw.rectangle((78, 204, 103, 209), fill=(232, 62, 62))
    draw.rectangle((88, 204, 93, 228), fill=(232, 62, 62))
    t2 = Rect(122.0, 204.0, 96.0, 14.0)
    paint_text_box(light, t2, (26, 26, 28))

    # Thin 34pt "∨ 收起置顶聊天" banner at y=254, followed closely (dy=35pt < 38pt!) by Row 3 "Urgent Boss" at y=289!
    banner_r = Rect(118.0, 254.0, 108.0, 13.0)
    paint_text_box(light, banner_r, (90, 90, 95))

    # Row 3 (also selected last row before 350pt blank space!): Selected highlight + normal read chat
    draw.rectangle((60, 280, 299, 344), fill=(202, 202, 205))
    _paint_rounded_avatar(light, 72, 285, 38, (88, 148, 112))
    t3 = Rect(122.0, 289.0, 92.0, 14.0)
    tm3 = Rect(248.0, 291.0, 38.0, 11.0)
    p3 = Rect(122.0, 311.0, 120.0, 12.0)
    paint_text_box(light, t3, (24, 24, 26))
    paint_text_box(light, tm3, (128, 128, 132))
    paint_text_box(light, p3, (128, 128, 132))

    # Severely bottom-sliced title touching sb.bottom (y=712, bottom=720 >= 720-1.5) -> dropped!
    sliced_r = Rect(122.0, 711.0, 68.0, 9.0)
    paint_text_box(light, sliced_r, (24, 24, 26))

    ocr_calls = {"micro": 0}

    def fake_light_ocr(
        _s: WindowSnapshot,
        _reg: Rect | None = None,
        **kw: object,
    ) -> list[OCRTextBox]:
        if kw.get("languages") == ("en-US",):
            ocr_calls["micro"] += 1
            return []
        return [
            OCRTextBox("Muted Eng", t0, 0.99),
            OCRTextBox("[14] Alice: update", p0, 0.96),
            OCRTextBox("Muted RedAv", t1, 0.99),
            OCRTextBox("[8条] 小明: 收到", p1, 0.96),
            OCRTextBox("White Logo Corp", t2, 0.99),
            OCRTextBox("∨ 收起置顶聊天", banner_r, 0.98),
            OCRTextBox("Urgent Boss", t3, 0.99),
            OCRTextBox("14:20", tm3, 0.97),
            OCRTextBox("Call me at 3pm", p3, 0.96),
            OCRTextBox("千小明", sliced_r, 0.65),
        ]

    light_snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 960.0, 720.0),
        cg_image=object(),
        image_1x=light,
    )
    rows = lrc_mod.extract_sidebar_chat_rows(light_snap, sb, ocr_fn=fake_light_ocr)
    assert ocr_calls["micro"] == 0
    assert [r.to_dict() for r in rows] == [
        {
            "chat_name": "Muted Eng",
            "time": None,
            "preview": "[14] Alice: update",
            "unread": True,
            "unread_badge": "dot",
            "unread_count": 14,
        },
        {
            "chat_name": "Muted RedAv",
            "time": None,
            "preview": "[8条] 小明: 收到",
            "unread": True,
            "unread_badge": "dot",
            "unread_count": 8,
        },
        {
            "chat_name": "White Logo Corp",
            "time": None,
            "preview": None,
            "unread": False,
        },
        {
            "chat_name": "Urgent Boss",
            "time": "14:20",
            "preview": "Call me at 3pm",
            "unread": False,
        },
    ]
    # Selected last row above >=350pt blank Light Mode space STILL detects bottom visible!
    assert lrc_mod._is_sidebar_bottom_visible(light, sb, rows) is True

    # 2. Dark Mode dark-bg portrait + selected-row 2x2 mosaic with top-right red tile -> unread=False
    dark = make_dark_wechat_window(960, 500, nav_x=60, sidebar_x=300, header_y=52, composer_y=380)
    dark_sb = Rect(60.0, 52.0, 240.0, 448.0)
    ddraw = ImageDraw.Draw(dark)
    # Dark portrait avatar (43,43,45) on (47,47,48) with inner red seal [80..103]x[68..90]
    _paint_rounded_avatar(dark, 72, 64, 38, (43, 43, 45))
    ddraw.rectangle((80, 68, 103, 90), fill=(232, 64, 64))
    dt0 = Rect(122.0, 68.0, 88.0, 14.0)
    paint_text_box(dark, dt0, (228, 228, 232))
    # Selected Dark Mode row (62,62,65) with 2x2 mosaic matching selected bg and top-right red tile [96..107]x[134..145]
    ddraw.rectangle((60, 124, 299, 188), fill=(62, 62, 65))
    _paint_rounded_avatar(dark, 72, 132, 38, (62, 62, 65))
    ddraw.rectangle((96, 134, 107, 145), fill=(236, 70, 70))
    dt1 = Rect(122.0, 136.0, 88.0, 14.0)
    paint_text_box(dark, dt1, (228, 228, 232))

    dark_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(dark),
        dark_sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("Dark Seal", dt0, 0.99),
            OCRTextBox("Selected Mosaic", dt1, 0.99),
        ],
    )
    assert [r.unread for r in dark_rows] == [False, False]
    assert lrc_mod._is_sidebar_bottom_visible(dark, dark_sb, dark_rows) is True

    # 3. Cross-frame stitching: bottom_clipped truncated tail ("Da" -> "David Wang") AND
    #    top_clipped incoming [5条] backfilling target.unread = True!
    dummy_target = wx_ax.ScreenTarget(100.0, 100.0, Rect(120.0, 100.0, 60.0, 14.0), "x")
    acc_rows = [
        lrc_mod.SidebarChatRow("Alice", Rect(120, 68, 60, 14), dummy_target, time="12:00", preview="hi"),
        lrc_mod.SidebarChatRow("Bob", Rect(120, 134, 60, 14), dummy_target, time="11:50", bottom_clipped=True),
        lrc_mod.SidebarChatRow("Da", Rect(120, 200, 30, 12), dummy_target, bottom_clipped=True),
    ]
    next_rows = [
        lrc_mod.SidebarChatRow(
            "Bob",
            Rect(120, 56, 60, 14),
            dummy_target,
            time="11:50",
            preview="[5条] team ping",
            unread=True,
            unread_count=5,
            top_clipped=True,
        ),
        lrc_mod.SidebarChatRow(
            "David Wang",
            Rect(120, 124, 84, 14),
            dummy_target,
            time="11:10",
            preview="full row",
        ),
        lrc_mod.SidebarChatRow(
            "Eve",
            Rect(120, 190, 50, 14),
            dummy_target,
            time="10:40",
            preview="done",
        ),
    ]
    added_n, updated_n = lrc_mod._merge_sidebar_rows(acc_rows, next_rows)
    assert added_n == 2
    assert updated_n >= 2
    assert [r.chat_name for r in acc_rows] == ["Alice", "Bob", "David Wang", "Eve"]
    assert acc_rows[1].unread is True
    assert acc_rows[1].unread_count == 5

    # Glued single-box title + compound timestamp across middle blank gap
    glued_img = make_dark_wechat_window(960, 300, nav_x=60, sidebar_x=300, header_y=52, composer_y=220)
    paint_text_box(glued_img, Rect(118.0, 68.0, 88.0, 14.0), (228, 228, 232))
    paint_text_box(glued_img, Rect(216.0, 70.0, 74.0, 11.0), (120, 120, 124))
    glued_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(glued_img),
        Rect(60.0, 52.0, 240.0, 248.0),
        ocr_fn=lambda _s, _r: [
            OCRTextBox("File Transfer Yesterday 20:08", Rect(118.0, 68.0, 172.0, 14.0), 0.98)
        ],
    )
    assert glued_rows[0].chat_name == "File Transfer"
    assert glued_rows[0].time == "Yesterday 20:08"

    # Protect "Alice Sun" + "14:20" and "Team Monday" + "09:15" from false secondary peel,
    # while peeling multi-box ["File Transfer", "Yesterday", "20:08"] on a bright selected Dark Mode row!
    sel_dark = make_dark_wechat_window(960, 360, nav_x=60, sidebar_x=300, header_y=52, composer_y=260)
    sdraw = ImageDraw.Draw(sel_dark)
    sdraw.rectangle((60, 56, 299, 120), fill=(76, 76, 79))  # bright selected Dark Mode row
    ft_r = Rect(118.0, 68.0, 82.0, 14.0)
    yes_r = Rect(212.0, 70.0, 42.0, 11.0)
    hm_r = Rect(258.0, 70.0, 30.0, 11.0)
    paint_text_box(sel_dark, ft_r, (238, 238, 242))
    paint_text_box(sel_dark, yes_r, (178, 178, 182))  # >= 175 primary threshold on selected bg!
    paint_text_box(sel_dark, hm_r, (178, 178, 182))

    sun_r = Rect(118.0, 136.0, 64.0, 14.0)
    sun_tm = Rect(252.0, 138.0, 34.0, 11.0)
    paint_text_box(sel_dark, sun_r, (228, 228, 232))
    paint_text_box(sel_dark, sun_tm, (120, 120, 124))

    mon_r = Rect(118.0, 204.0, 86.0, 14.0)
    mon_tm = Rect(252.0, 206.0, 34.0, 11.0)
    paint_text_box(sel_dark, mon_r, (228, 228, 232))
    paint_text_box(sel_dark, mon_tm, (120, 120, 124))

    peel_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(sel_dark),
        Rect(60.0, 52.0, 240.0, 308.0),
        ocr_fn=lambda _s, _r: [
            OCRTextBox("File Transfer", ft_r, 0.99),
            OCRTextBox("Yesterday", yes_r, 0.97),
            OCRTextBox("20:08", hm_r, 0.97),
            OCRTextBox("Alice Sun", sun_r, 0.99),
            OCRTextBox("14:20", sun_tm, 0.97),
            OCRTextBox("Team Monday", mon_r, 0.99),
            OCRTextBox("09:15", mon_tm, 0.97),
        ],
    )
    assert [(r.chat_name, r.time) for r in peel_rows] == [
        ("File Transfer", "Yesterday 20:08"),
        ("Alice Sun", "14:20"),
        ("Team Monday", "09:15"),
    ]

    # Selected Light Mode row (highlight starting at ty - 9) with conventional 3pt top-protruding muted red dot
    sel_light = _make_light_sidebar_window(960, 240, nav_x=60, sidebar_x=300)
    ldraw = ImageDraw.Draw(sel_light)
    ldraw.rectangle((60, 126, 299, 190), fill=(212, 212, 215))
    _paint_rounded_avatar(sel_light, 72, 64, 38, (76, 132, 196))
    _paint_rounded_avatar(sel_light, 72, 132, 38, (86, 152, 112))
    ldraw.ellipse((103, 129, 110, 136), fill=(242, 74, 74))  # 3pt top-only protrusion at y=129..136, x<=110
    lt0 = Rect(122.0, 68.0, 64.0, 14.0)
    lt1 = Rect(122.0, 136.0, 72.0, 14.0)
    paint_text_box(sel_light, lt0, (26, 26, 28))
    paint_text_box(sel_light, lt1, (26, 26, 28))
    sel_light_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(sel_light),
        Rect(60.0, 52.0, 240.0, 188.0),
        ocr_fn=lambda _s, _r: [
            OCRTextBox("Ref Row", lt0, 0.99),
            OCRTextBox("Top Dot Row", lt1, 0.99),
        ],
    )
    assert sel_light_rows[1].unread is True
    assert sel_light_rows[1].unread_badge == "dot"
    assert lrc_mod._parse_badge_text_token("...") == (99, True)
    assert lrc_mod._parse_badge_text_token("N=...") == (99, True)

    # Narrow-sidebar single-box glued "Alice Sun 14:20" and "Team Monday 09:15"
    narrow_glued = make_dark_wechat_window(800, 320, nav_x=60, sidebar_x=258, header_y=52, composer_y=240)
    narrow_sb = Rect(60.0, 52.0, 198.0, 268.0)
    paint_text_box(narrow_glued, Rect(118.0, 68.0, 66.0, 14.0), (228, 228, 232))  # "Alice Sun"
    paint_text_box(narrow_glued, Rect(194.0, 70.0, 34.0, 11.0), (120, 120, 124))  # "14:20"
    paint_text_box(narrow_glued, Rect(118.0, 136.0, 86.0, 14.0), (228, 228, 232))  # "Team Monday"
    paint_text_box(narrow_glued, Rect(211.0, 138.0, 34.0, 11.0), (120, 120, 124))  # "09:15"
    ng_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(narrow_glued),
        narrow_sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("Alice Sun 14:20", Rect(118.0, 68.0, 110.0, 14.0), 0.98),
            OCRTextBox("Team Monday 09:15", Rect(118.0, 136.0, 127.0, 14.0), 0.98),
        ],
    )
    assert [(r.chat_name, r.time) for r in ng_rows] == [
        ("Alice Sun", "14:20"),
        ("Team Monday", "09:15"),
    ]

    # Multi-word Chinese timestamps ("张老师 昨天 早上 8:15", "Alice 昨天 20:08") AND
    # bright English weekday inside title ("Lab Yesterday 14:20") on 240pt standard sidebar!
    std_glued = make_dark_wechat_window(860, 380, nav_x=60, sidebar_x=300, header_y=52, composer_y=290)
    std_sb = Rect(60.0, 52.0, 240.0, 328.0)
    # Row 0: "张老师" (bright 118..158) + "昨天 早上 8:15" (dim 222..290)
    paint_text_box(std_glued, Rect(118.0, 68.0, 40.0, 14.0), (228, 228, 232))
    paint_text_box(std_glued, Rect(222.0, 70.0, 68.0, 11.0), (120, 120, 124))
    # Row 1: "Alice" (bright 118..154) + "昨天 20:08" (dim 234..290)
    paint_text_box(std_glued, Rect(118.0, 136.0, 36.0, 14.0), (228, 228, 232))
    paint_text_box(std_glued, Rect(234.0, 138.0, 56.0, 11.0), (120, 120, 124))
    # Row 2: "Lab Yesterday" (ALL BRIGHT 118..209) + "14:20" (dim 254..286)
    paint_text_box(std_glued, Rect(118.0, 204.0, 91.0, 14.0), (228, 228, 232))
    paint_text_box(std_glued, Rect(254.0, 206.0, 32.0, 11.0), (120, 120, 124))
    std_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(std_glued),
        std_sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("张老师 昨天 早上 8:15", Rect(118.0, 68.0, 172.0, 14.0), 0.98),
            OCRTextBox("Alice 昨天 20:08", Rect(118.0, 136.0, 172.0, 14.0), 0.98),
            OCRTextBox("Lab Yesterday 14:20", Rect(118.0, 204.0, 168.0, 14.0), 0.98),
        ],
    )
    assert [(r.chat_name, r.time) for r in std_rows] == [
        ("张老师", "昨天 早上 8:15"),
        ("Alice", "昨天 20:08"),
        ("Lab Yesterday", "14:20"),
    ]

    # Red avatar with isolated ® white mark at (102..105, 70..73) + 9pt muted red dot (106..114, 60..68)
    red_dot_img = make_dark_wechat_window(860, 220, nav_x=60, sidebar_x=300, header_y=52, composer_y=160)
    rd_draw = ImageDraw.Draw(red_dot_img)
    _paint_rounded_avatar(red_dot_img, 72, 64, 38, (228, 62, 62))
    rd_draw.rectangle((102, 70, 105, 73), fill=(248, 248, 250))  # inner ® white dot inside red avatar
    rd_draw.ellipse((106, 60, 114, 68), fill=(242, 74, 74))  # 9pt muted red dot
    rd_t = Rect(122.0, 68.0, 80.0, 14.0)
    rd_p = Rect(122.0, 90.0, 120.0, 12.0)
    paint_text_box(red_dot_img, rd_t, (228, 228, 232))
    paint_text_box(red_dot_img, rd_p, (124, 124, 128))
    rd_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(red_dot_img),
        Rect(60.0, 52.0, 240.0, 168.0),
        ocr_fn=lambda _s, _r: [
            OCRTextBox("Red Muted OA", rd_t, 0.99),
            OCRTextBox("[9] article", rd_p, 0.96),
        ],
    )
    assert rd_rows[0].to_dict() == {
        "chat_name": "Red Muted OA",
        "time": None,
        "preview": "[9] article",
        "unread": True,
        "unread_badge": "dot",
        "unread_count": 9,
    }

    # Red avatar with 3pt top-protruding muted red dot AND top-clipped red avatar + muted dot
    red_dots_2 = make_dark_wechat_window(860, 260, nav_x=60, sidebar_x=300, header_y=52, composer_y=200)
    rd2_draw = ImageDraw.Draw(red_dots_2)
    # Row 0: Top-clipped red avatar at sb.y=52 (`av_top=52, by0=52`) + right-protruding 8pt muted dot
    _paint_rounded_avatar(red_dots_2, 72, 52, 38, (228, 62, 62))
    rd2_draw.ellipse((106, 52, 113, 59), fill=(242, 74, 74))
    rd2_t0 = Rect(122.0, 56.0, 80.0, 14.0)
    paint_text_box(red_dots_2, rd2_t0, (228, 228, 232))
    # Row 1: Red avatar `(72..109, 132..169)` + 3pt top-protruding 9pt muted dot `(104..112, 129..137)`
    _paint_rounded_avatar(red_dots_2, 72, 132, 38, (228, 62, 62))
    rd2_draw.ellipse((104, 129, 112, 137), fill=(242, 74, 74))
    rd2_t1 = Rect(122.0, 136.0, 80.0, 14.0)
    rd2_p1 = Rect(122.0, 158.0, 110.0, 12.0)
    paint_text_box(red_dots_2, rd2_t1, (228, 228, 232))
    paint_text_box(red_dots_2, rd2_p1, (124, 124, 128))
    rd2_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(red_dots_2),
        Rect(60.0, 52.0, 240.0, 208.0),
        ocr_fn=lambda _s, _r: [
            OCRTextBox("Clipped Red Dot", rd2_t0, 0.99),
            OCRTextBox("3pt Red Dot", rd2_t1, 0.99),
            OCRTextBox("[12] updates", rd2_p1, 0.96),
        ],
    )
    assert rd2_rows[0].unread_badge == "dot"
    assert rd2_rows[1].unread_badge == "dot"
    assert rd2_rows[1].unread_count == 12


def test_real_apple_vision_cgimage_cropped_sidebar_and_batched_badge_digits() -> None:
    import os
    from PIL import ImageFont

    font_candidates = [
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Helvetica.ttc",
    ]
    font_path = next((p for p in font_candidates if os.path.exists(p)), None)
    if font_path is None:
        pytest.skip("macOS system fonts unavailable for synthetic Vision test")
    try:
        f_title_2x = ImageFont.truetype(font_path, 28)
        f_sub_2x = ImageFont.truetype(font_path, 22)
        f_badge_2x = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 21)
    except OSError:
        pytest.skip("macOS system fonts unavailable for synthetic Vision test")

    for light_theme in (False, True):
        master_2x = None
        for scale in (2, 1):
            win_w, win_h = 640, 620
            nat_w, nat_h = win_w * scale, win_h * scale
            bg_main = (245, 245, 245) if light_theme else (38, 38, 40)
            bg_nav = (228, 228, 230) if light_theme else (58, 58, 60)
            bg_sb = (238, 238, 238) if light_theme else (47, 47, 48)
            fg_title = (26, 26, 28) if light_theme else (230, 230, 234)
            fg_sub = (146, 146, 150) if light_theme else (128, 128, 132)

            nat_img = Image.new("RGB", (nat_w, nat_h), bg_main)
            draw = ImageDraw.Draw(nat_img)
            draw.rectangle((0, 0, 60 * scale - 1, nat_h - 1), fill=bg_nav)
            draw.rectangle((60 * scale, 0, 300 * scale - 1, nat_h - 1), fill=bg_sb)

            specs = [
                ("招商银行", "14:20", "账单提醒", "1", 68, (226, 62, 62), True),
                ("订阅号消息", "13:05", "今日技术周刊", "99+", 140, (226, 62, 62), True),
                ("Red Brand", "Yesterday", "Check benchmark", "25", 212, (226, 62, 62), True),
                ("Lab Group", "Monday", "Meeting slides", "88", 284, (226, 62, 62), True),
                ("Design Sync", "09:15", "Final layout", "42", 356, (226, 62, 62), True),
                ("Infra Ops", "08:00", "Cluster green", "68", 428, (226, 62, 62), True),
            ]
            for title, tm, prev, badge_txt, y_pt, av_rgb, draw_white_logo in specs:
                ax0, ay0 = 72 * scale, (y_pt - 4) * scale
                asz = 38 * scale
                draw.rounded_rectangle(
                    (ax0, ay0, ax0 + asz - 1, ay0 + asz - 1),
                    radius=4 * scale,
                    fill=av_rgb,
                )
                if draw_white_logo:
                    draw.rectangle(
                        (80 * scale, (y_pt + 6) * scale, 100 * scale, (y_pt + 9) * scale),
                        fill=(248, 248, 250),
                    )
                    draw.rectangle(
                        (88 * scale, (y_pt + 6) * scale, 92 * scale, (y_pt + 24) * scale),
                        fill=(248, 248, 250),
                    )
                bw_pt = 23 if len(badge_txt) >= 3 else (19 if len(badge_txt) == 2 else 15)
                # Use tight bx1 = 114..115 (`protrude_x <= 5`) across Dark & Light Mode!
                bx1_pt = 115 if len(badge_txt) >= 3 else 114
                bx0 = (bx1_pt - bw_pt + 1) * scale
                by0 = (y_pt - 9) * scale
                bw = bw_pt * scale
                bh = 15 * scale
                draw.rounded_rectangle(
                    (bx0, by0, bx0 + bw - 1, by0 + bh - 1),
                    radius=bh // 2,
                    fill=(242, 74, 74),
                )
                if scale == 2:
                    tb = draw.textbbox((0, 0), badge_txt, font=f_badge_2x)
                    tx = bx0 + (bw - (tb[2] - tb[0])) // 2 - tb[0]
                    ty = by0 + (bh - (tb[3] - tb[1])) // 2 - tb[1]
                    draw.text((tx, ty), badge_txt, fill=(252, 252, 254), font=f_badge_2x)
                    draw.text((118 * scale, y_pt * scale), title, fill=fg_title, font=f_title_2x)
                    draw.text((232 * scale, (y_pt + 2) * scale), tm, fill=fg_sub, font=f_sub_2x)
                    draw.text((118 * scale, (y_pt + 22) * scale), prev, fill=fg_sub, font=f_sub_2x)

            if scale == 1:
                assert master_2x is not None
                nat_img = master_2x.resize((win_w, win_h), Image.Resampling.BILINEAR)
            else:
                master_2x = nat_img

            img_1x = (
                nat_img
                if scale == 1
                else nat_img.resize((win_w, win_h), Image.Resampling.BILINEAR)
            )
            cg_img = lrc_mod._pil_rgb_to_cgimage(nat_img)
            assert cg_img is not None
            snap = WindowSnapshot(
                window_id=1,
                title="Weixin",
                bounds=Rect(0.0, 0.0, float(win_w), float(win_h)),
                cg_image=cg_img,
                image_1x=img_1x,
            )
            sb_rect = Rect(60.0, 52.0, 240.0, 540.0)
            rows = lrc_mod.extract_sidebar_chat_rows(snap, sb_rect)
            assert [r.chat_name for r in rows] == [
                "招商银行",
                "订阅号消息",
                "Red Brand",
                "Lab Group",
                "Design Sync",
                "Infra Ops",
            ]
            assert [r.time for r in rows] == [
                "14:20",
                "13:05",
                "Yesterday",
                "Monday",
                "09:15",
                "08:00",
            ]
            assert [(r.unread_badge, r.unread_count, r.unread_count_capped) for r in rows] == [
                ("number", 1, False),
                ("number", 99, True),
                ("number", 25, False),
                ("number", 88, False),
                ("number", 42, False),
                ("number", 68, False),
            ]
            targets = wx_ax.extract_sidebar_chat_targets(snap, sb_rect)
            assert list(targets.keys()) == [
                "招商银行",
                "订阅号消息",
                "Red Brand",
                "Lab Group",
                "Design Sync",
                "Infra Ops",
            ]

    # Real macOS font 2x -> 1x BILINEAR anti-aliased glued single-box timestamp splitting
    f_helv_title_2x = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 28)
    aa_2x = Image.new("RGB", (600 * 2, 880 * 2), (47, 47, 48))
    aa_draw = ImageDraw.Draw(aa_2x)
    aa_cases = [
        ("Lab Yesterday", "14:20", 60, "Lab Yesterday 14:20", f_title_2x),
        ("Work Group", "14:20", 110, "Work Group 14:20", f_title_2x),
        ("Team-1", "14:20", 160, "Team-1 14:20", f_title_2x),
        ("Team 1", "14:20", 210, "Team 1 14:20", f_title_2x),
        ("Alice Li", "14:20", 260, "Alice Li 14:20", f_title_2x),
        ("Alice (1)", "14:20", 310, "Alice (1) 14:20", f_helv_title_2x),
        ("Alice...", "14:20", 360, "Alice... 14:20", f_helv_title_2x),
        ("Mr. J.", "Yesterday 20:08", 410, "Mr. J. Yesterday 20:08", f_title_2x),
        ("测试…", "昨天 20:08", 460, "测试… 昨天 20:08", f_title_2x),
        ("川", "昨天 20:08", 510, "川 昨天 20:08", f_title_2x),
        ("Dr. Li", "Yesterday 20:08", 560, "Dr. Li Yesterday 20:08", f_title_2x),
        ("张老师", "昨天 早上 8:15", 610, "张老师 昨天 早上 8:15", f_title_2x),
        ("王", "昨天 20:08", 660, "王 昨天 20:08", f_title_2x),
    ]
    glued_boxes: list[OCRTextBox] = []
    for title_s, tm_s, y_pt, full_s, f_use in aa_cases:
        aa_draw.text((118 * 2, y_pt * 2), title_s, fill=(230, 230, 234), font=f_use)
        tb_tm = aa_draw.textbbox((0, 0), tm_s, font=f_sub_2x)
        tm_w_2x = tb_tm[2] - tb_tm[0]
        tm_x_2x = 288 * 2 - tm_w_2x
        aa_draw.text((tm_x_2x, (y_pt + 2) * 2), tm_s, fill=(126, 126, 130), font=f_sub_2x)
        glued_boxes.append(OCRTextBox(full_s, Rect(116.0, float(y_pt - 1), 174.0, 17.0), 0.98))

    # All-bright titles ending in thin "11:11" / "21:11" without timestamp MUST NOT be split!
    for bright_only, y_pt in (
        ("Team Notice Board 11:11", 720),
        ("Notice Board 21:11", 780),
    ):
        aa_draw.text((118 * 2, y_pt * 2), bright_only, fill=(230, 230, 234), font=f_title_2x)
        glued_boxes.append(OCRTextBox(bright_only, Rect(116.0, float(y_pt - 1), 174.0, 17.0), 0.98))

    aa_1x = aa_2x.resize((600, 880), Image.Resampling.BILINEAR)
    aa_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(aa_1x),
        Rect(60.0, 20.0, 240.0, 840.0),
        ocr_fn=lambda _s, _r: glued_boxes,
    )
    assert [(r.chat_name, r.time) for r in aa_rows] == [
        *[(c[0], c[1]) for c in aa_cases],
        ("Team Notice Board 11:11", None),
        ("Notice Board 21:11", None),
    ]


def test_glued_nonspace_dot_ellipsis_cjk_and_green_selected_timestamps() -> None:
    from PIL import ImageFont

    font_path = "/System/Library/Fonts/STHeiti Medium.ttc"
    f_title_2x = ImageFont.truetype(font_path, 26)
    f_sub_2x = ImageFont.truetype(font_path, 21)

    img_2x = Image.new("RGB", (1200, 680), (38, 38, 40))
    draw = ImageDraw.Draw(img_2x)
    cases = [
        ("UIUC 二手.", "Yesterday 08:56", 56, "UIUC 二手.Yesterday 08:56", False),
        ("cuda自制大模型推..", "12/20", 124, "cuda自制大模型推..12/20", False),
        ("项目交流群", "14:20", 192, "项目交流群14:20", True),
    ]
    boxes: list[OCRTextBox] = []
    for title_s, tm_s, y_pt, full_s, green_sel in cases:
        if green_sel:
            draw.rectangle(
                (60 * 2, (y_pt - 14) * 2, 300 * 2, (y_pt + 42) * 2),
                fill=(22, 172, 113),
            )
            t_fill, m_fill = (255, 255, 255), (185, 230, 212)
        else:
            t_fill, m_fill = (232, 232, 236), (124, 124, 128)
        draw.text((118 * 2, y_pt * 2), title_s, fill=t_fill, font=f_title_2x)
        tb_tm = draw.textbbox((0, 0), tm_s, font=f_sub_2x)
        draw.text(
            (288 * 2 - (tb_tm[2] - tb_tm[0]), (y_pt + 2) * 2),
            tm_s,
            fill=m_fill,
            font=f_sub_2x,
        )
        boxes.append(OCRTextBox(full_s, Rect(116.0, float(y_pt - 1), 174.0, 17.0), 0.98))

    # All-bright version title `v1.12/20` must NOT be split into `v1.` + `12/20`.
    draw.text((118 * 2, 260 * 2), "Release v1.12/20", fill=(232, 232, 236), font=f_title_2x)
    boxes.append(OCRTextBox("Release v1.12/20", Rect(116.0, 259.0, 174.0, 17.0), 0.98))

    img_1x = img_2x.resize((600, 340), Image.Resampling.BILINEAR)
    rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(img_1x),
        Rect(60.0, 20.0, 240.0, 310.0),
        ocr_fn=lambda _s, _r: boxes,
    )
    assert [(r.chat_name, r.time) for r in rows] == [
        ("UIUC 二手.", "Yesterday 08:56"),
        ("cuda自制大模型推..", "12/20"),
        ("项目交流群", "14:20"),
        ("Release v1.12/20", None),
    ]


def test_sidebar_subview_auto_recovery_and_folder_aggregator_filtering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Pixel gate returns False on normal search-pill window (Dark & Light) and blank canvas:
    dark_root = make_dark_wechat_window(900, 620)
    sb_bar = Rect(60.0, 0.0, 240.0, 52.0)
    assert not wx_ax._sidebar_search_bar_needs_subview_ocr(dark_root, sb_bar)

    light_root = _make_light_sidebar_window(900, 620)
    _paint_rect(light_root, Rect(74.0, 14.0, 174.0, 26.0), (252, 252, 252))
    assert not wx_ax._sidebar_search_bar_needs_subview_ocr(light_root, sb_bar)

    # 2. Sub-view header (`< Minimized Groups`) in Dark & Light Mode triggers detection & passive `<` exit:
    dark_sub = Image.new("RGB", (900, 620), (38, 38, 40))
    paint_text_box(dark_sub, Rect(74.0, 17.0, 132.0, 18.0), (230, 230, 234))
    assert wx_ax._sidebar_search_bar_needs_subview_ocr(dark_sub, sb_bar) is True

    sub_snap = make_snapshot(dark_sub, window_id=88, x=100.0, y=100.0)
    root_img = make_dark_wechat_window(900, 620)
    for ry in (76.0, 142.0, 208.0, 274.0, 340.0):
        paint_text_box(root_img, Rect(116.0, ry, 110.0, 16.0), (232, 232, 236))
    root_snap = make_snapshot(root_img, window_id=88, x=100.0, y=100.0)
    lay = wx_ax.detect_main_window_layout(root_img)

    state = {"in_subview": True, "clicks": []}

    def fake_get_main(*_a, **_kw):
        return (555, sub_snap if state["in_subview"] else root_snap, lay)

    def fake_click(sx: float, sy: float) -> None:
        state["clicks"].append((sx, sy))
        if 160.0 <= sx <= 210.0 and 110.0 <= sy <= 145.0:
            state["in_subview"] = False

    def fake_ocr(snap_arg: WindowSnapshot, region: Rect | None = None, **_kw):
        if snap_arg is sub_snap and region == sb_bar:
            return [
                OCRTextBox("<", Rect(72.0, 17.0, 12.0, 18.0), 0.99),
                OCRTextBox("Minimized Groups", Rect(92.0, 17.0, 124.0, 18.0), 0.99),
            ]
        return [
            OCRTextBox("Alice", Rect(116.0, 76.0, 60.0, 16.0), 0.99),
            OCRTextBox("Minimized Groups", Rect(116.0, 142.0, 124.0, 16.0), 0.99),
            OCRTextBox("Official Ac...", Rect(116.0, 208.0, 124.0, 16.0), 0.99),
            OCRTextBox("Service Ac...", Rect(116.0, 274.0, 124.0, 16.0), 0.99),
            OCRTextBox("订阅号消息", Rect(116.0, 340.0, 90.0, 16.0), 0.99),
        ]

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(lrc_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", fake_get_main)
    monkeypatch.setattr(wx_ax, "click_screen_point", fake_click)
    monkeypatch.setattr(wx_ax, "ocr_region", fake_ocr)
    monkeypatch.setattr(wx_ax, "extract_chat_title_from_header", lambda *_a: "Alice")

    res = lrc_mod.inspect_recent_chats()
    assert state["in_subview"] is False
    assert len(state["clicks"]) == 1
    assert [r["chat_name"] for r in res["recent_chats"]] == ["Alice", "订阅号消息"]
    assert res["returned_count"] == 2
    assert res["scanned_count"] == 2

    # 3. Cross-frame CJK / shinjitai drift (`饭团福…@饭団外卖` vs `饭团福…@饭团外卖`) stitches without duplicating:
    r_old = lrc_mod.SidebarChatRow(
        chat_name="饭团福…@饭団外卖",
        title_rect=Rect(116.0, 320.0, 140.0, 16.0),
        screen_target=wx_ax.ScreenTarget(186.0, 328.0, Rect(116.0, 320.0, 140.0, 16.0), "饭团福…@饭団外卖"),
        time="12:30",
        preview="优惠券",
    )
    r_new = lrc_mod.SidebarChatRow(
        chat_name="饭团福…@饭团外卖",
        title_rect=Rect(116.0, 120.0, 140.0, 16.0),
        screen_target=wx_ax.ScreenTarget(186.0, 128.0, Rect(116.0, 120.0, 140.0, 16.0), "饭团福…@饭团外卖"),
        time="12:30",
        preview="优惠券",
    )
    assert lrc_mod._pair_overlap_score(r_old, r_new) >= 4.5

    # 4. Vision OCR sub-view chevron/title variants (`く`, flipped `>`, `@1x` `折群聊`, elided header)
    #    and guarded SLPS focus retry on the 2nd `ensure_sidebar_root_view` attempt:
    for sub_boxes, exp_sub_title in (
        (
            [OCRTextBox("く Minimized Groups", Rect(72.0, 17.0, 138.0, 18.0), 0.96)],
            "Minimized Groups",
        ),
        (
            [
                OCRTextBox(">", Rect(71.0, 17.0, 11.0, 18.0), 0.92),
                OCRTextBox("Minimized Groups", Rect(86.0, 17.0, 124.0, 18.0), 0.98),
            ],
            "Minimized Groups",
        ),
        (
            [OCRTextBox("〈折群聊", Rect(72.0, 17.0, 74.0, 18.0), 0.93)],
            "折群聊",
        ),
        (
            [OCRTextBox("＜ Minimized Gro...", Rect(72.0, 17.0, 112.0, 18.0), 0.95)],
            "Minimized Gro...",
        ),
        (
            [OCRTextBox("＜折叠的群⋯", Rect(72.0, 17.0, 88.0, 18.0), 0.95)],
            "折叠的群⋯",
        ),
    ):
        det_sub = wx_ax.detect_sidebar_subview(
            sub_snap, sb_bar, ocr_fn=lambda _s, _r, b=sub_boxes: b
        )
        assert det_sub is not None and det_sub[0] == exp_sub_title

    import wechat_mcp.wechat_input as wx_in

    slps_retry_state = {"clicks": 0, "intents": []}

    def fake_get_main_retry(*_a, **_kw):
        in_sub = slps_retry_state["clicks"] < 2
        return (777, sub_snap if in_sub else root_snap, lay)

    def fake_click_retry(_sx: float, _sy: float) -> None:
        slps_retry_state["clicks"] += 1
        slps_retry_state["intents"].append(
            getattr(wx_in._INPUT_STATE, "click_intent", "focus")
        )

    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", fake_get_main_retry)
    monkeypatch.setattr(wx_ax, "click_screen_point", fake_click_retry)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _p: True)
    monkeypatch.setattr(wx_ax, "_has_wechat_layer_overlay_at", lambda *_a, **_kw: False)
    out_snap, _ = wx_ax.ensure_sidebar_root_view(777, sub_snap, lay)
    assert out_snap is root_snap
    assert slps_retry_state["intents"] == ["plain", "focus"]

    # 5. Cold-start calibration restoring to top with 1 fewer bottom row (`[0..8]` vs `[0..9]`)
    #    must deduplicate in-place via contiguous sub-block alignment without swallowing real new rows:
    dummy_t = wx_ax.ScreenTarget(180.0, 120.0, Rect(116.0, 80.0, 80.0, 16.0), "x")
    top10 = [
        lrc_mod.SidebarChatRow(
            f"Pinned_{idx}",
            Rect(116.0, 68.0 + idx * 56.0, 90.0, 16.0),
            dummy_t,
            time=f"00:0{idx}",
            preview=f"msg-{idx}",
        )
        for idx in range(10)
    ]
    cal9 = [
        lrc_mod.SidebarChatRow(
            f"Pinned_{idx}",
            Rect(116.0, 68.0 + idx * 56.0, 90.0, 16.0),
            dummy_t,
            time=f"00:0{idx}",
            preview=f"msg-{idx}",
        )
        for idx in range(9)
    ]
    added_cal, _ = lrc_mod._merge_sidebar_rows(top10, cal9)
    assert added_cal == 0
    assert [r.chat_name for r in top10] == [f"Pinned_{idx}" for idx in range(10)]

    # Unclipped top new row (`title_rect.y=68`, `top_clipped=False`) followed by an identical-named
    # distinct group row MUST NOT be swallowed via false `f_start=1` containment:
    acc_dup = [
        lrc_mod.SidebarChatRow(
            "Course Group",
            Rect(116.0, 68.0, 90.0, 16.0),
            dummy_t,
            time="Yesterday",
            preview="[Photo]",
        ),
        lrc_mod.SidebarChatRow(
            "Lab Sync",
            Rect(116.0, 134.0, 90.0, 16.0),
            dummy_t,
            time="12:10",
            preview="slides",
        ),
    ]
    next_unclipped_pair = [
        lrc_mod.SidebarChatRow(
            "Brand New Row",
            Rect(116.0, 68.0, 90.0, 16.0),
            dummy_t,
            time="11:40",
            preview="hello",
            top_clipped=False,
        ),
        lrc_mod.SidebarChatRow(
            "Course Group",
            Rect(116.0, 134.0, 90.0, 16.0),
            dummy_t,
            time="Yesterday",
            preview="[Photo]",
        ),
    ]
    added_new, _ = lrc_mod._merge_sidebar_rows(acc_dup, next_unclipped_pair)
    assert added_new == 2
    assert [r.chat_name for r in acc_dup] == [
        "Course Group",
        "Lab Sync",
        "Brand New Row",
        "Course Group",
    ]


def test_issue61_chroma_wecom_glued_time_gap_outlier_stitch_and_frame_dedup() -> None:
    # 1. Chroma-aware colored WeCom `@Org` glued timestamp peeling:
    #    Primary white title + vivid orange `@华住会` (`#FA9D3B`) + neutral gray `2025/12/10`
    wecom_img = make_dark_wechat_window(
        960, 260, nav_x=60, sidebar_x=300, header_y=52, composer_y=200
    )
    wecom_sb = Rect(60.0, 52.0, 240.0, 208.0)
    # Primary title "汉庭杭…." (5.5 visual units -> ~62px)
    paint_text_box(wecom_img, Rect(118.0, 68.0, 58.0, 14.0), (228, 228, 232))
    # Colored orange WeCom badge "＠华住会" (4 visual units -> ~44px, medium gray lum but high chroma!)
    paint_text_box(wecom_img, Rect(180.0, 69.0, 44.0, 13.0), (250, 157, 59))
    # Neutral dim gray right-aligned timestamp "2025/12/10" (~54px)
    paint_text_box(wecom_img, Rect(236.0, 70.0, 54.0, 11.0), (118, 118, 122))

    wecom_rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(wecom_img),
        wecom_sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox(
                "汉庭杭….＠华住会 2025/12/10",
                Rect(118.0, 68.0, 172.0, 14.0),
                0.97,
            )
        ],
    )
    assert len(wecom_rows) == 1
    assert wecom_rows[0].chat_name == "汉庭杭….＠华住会"
    assert wecom_rows[0].time == "2025/12/10"

    # Multi-box split variant (`["汉庭杭….", "＠华住会 2025/12/10"]` where `len(rem) == 2`):
    wecom_rows_split = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(wecom_img),
        wecom_sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("汉庭杭….", Rect(118.0, 68.0, 58.0, 14.0), 0.98),
            OCRTextBox("＠华住会 2025/12/10", Rect(180.0, 69.0, 110.0, 13.0), 0.96),
        ],
    )
    assert len(wecom_rows_split) == 1
    assert wecom_rows_split[0].chat_name == "汉庭杭….＠华住会"
    assert wecom_rows_split[0].time == "2025/12/10"

    # 2. `_stitch_title_fold` unifies middle-dot, ellipsis, and single-dot WeCom variants:
    assert (
        lrc_mod._stitch_title_fold("张三・李四")
        == lrc_mod._stitch_title_fold("张三•李四")
        == lrc_mod._stitch_title_fold("张三·李四")
    )
    assert (
        lrc_mod._stitch_title_fold("汉庭杭….＠华住会")
        == lrc_mod._stitch_title_fold("汉庭杭…@华住会")
        == lrc_mod._stitch_title_fold("汉庭杭.@华住会")
    )
    assert (
        lrc_mod._stitch_title_fold("Math|CS, Mus...")
        == lrc_mod._stitch_title_fold("Math|CS, Mus…")
        == lrc_mod._stitch_title_fold("Math|CS, Mus.••")
    )

    dummy_t = wx_ax.ScreenTarget(180.0, 120.0, Rect(116.0, 80.0, 80.0, 16.0), "x")

    # 3. 2-char CJK 1-diff ("王利" vs "王莉") + Tier-2a 1-outlier overlap:
    acc_t2a = [
        lrc_mod.SidebarChatRow("Pinned A", Rect(116, 68, 80, 16), dummy_t, time="12:00"),
        lrc_mod.SidebarChatRow("王利", Rect(116, 130, 60, 16), dummy_t, time="11:30", preview="ok"),
        lrc_mod.SidebarChatRow("Math|CS, Mus...", Rect(116, 192, 110, 16), dummy_t, time="11:10", preview="hw"),
        lrc_mod.SidebarChatRow("有点意思", Rect(116, 254, 80, 16), dummy_t, time="10:50", preview="link"),
    ]
    cur_t2a = [
        # Corrupted boundary OCR outlier at index 0, followed by 2 solid matching rows + 1 new row:
        lrc_mod.SidebarChatRow("乱码噪声X", Rect(116, 68, 80, 16), dummy_t, time="11:30"),
        lrc_mod.SidebarChatRow("Math|CS, Mus…", Rect(116, 130, 110, 16), dummy_t, time="11:10", preview="hw"),
        lrc_mod.SidebarChatRow("有点意思", Rect(116, 192, 80, 16), dummy_t, time="10:50", preview="link"),
        lrc_mod.SidebarChatRow("New Tail", Rect(116, 254, 80, 16), dummy_t, time="09:40", preview="hi"),
    ]
    assert lrc_mod._pair_overlap_score(
        acc_t2a[1],
        lrc_mod.SidebarChatRow("王莉", Rect(116, 68, 60, 16), dummy_t, time="11:30", preview="ok"),
    ) >= 2.0
    added_2a, _ = lrc_mod._merge_sidebar_rows(acc_t2a, cur_t2a)
    assert added_2a == 1
    assert [r.chat_name for r in acc_t2a] == [
        "Pinned A",
        "王利",
        "Math|CS, Mus...",
        "有点意思",
        "New Tail",
    ]

    # 4. Tier-2b dropped-row vertical gap anchor (`dy = 196.4pt` between "sgds" and "Rick"):
    acc_t2b = [
        lrc_mod.SidebarChatRow("sgds", Rect(116, 154, 70, 16), dummy_t, time="2025/11/01", preview="a"),
        lrc_mod.SidebarChatRow("Dropped Middle", Rect(116, 216, 90, 16), dummy_t, time="2025/10/29", preview="b"),
        lrc_mod.SidebarChatRow("Rick", Rect(116, 278, 70, 16), dummy_t, time="2025/10/20", preview="c"),
        lrc_mod.SidebarChatRow("Salad", Rect(116, 340, 70, 16), dummy_t, time="2025/10/18", preview="d"),
    ]
    cur_t2b = [
        lrc_mod.SidebarChatRow("sgds", Rect(116, 81.6, 70, 16), dummy_t, time="2025/11/01", preview="a"),
        # Vision dropped "Dropped Middle" -> 196.4pt vertical gap to "Rick"!
        lrc_mod.SidebarChatRow("Rick", Rect(116, 278.0, 70, 16), dummy_t, time="2025/10/20", preview="c"),
        lrc_mod.SidebarChatRow("Salad", Rect(116, 340.0, 70, 16), dummy_t, time="2025/10/18", preview="d"),
        lrc_mod.SidebarChatRow("After Salad", Rect(116, 402.0, 90, 16), dummy_t, time="2025/10/12", preview="e"),
    ]
    added_2b, _ = lrc_mod._merge_sidebar_rows(acc_t2b, cur_t2b)
    assert added_2b == 1
    assert [r.chat_name for r in acc_t2b] == [
        "sgds",
        "Dropped Middle",
        "Rick",
        "Salad",
        "After Salad",
    ]

    # 5. Frame-tagged bounded local dedup collapses adjacent-frame boundary duplicates
    #    while strictly preserving same-frame duplicates and distant distinct "babe" contacts:
    rows_for_dedup = [
        lrc_mod.SidebarChatRow("babe", Rect(116, 68, 60, 16), dummy_t, time="00:00", preview="gn", _frame_idx=0),
        lrc_mod.SidebarChatRow("SameFrameDup", Rect(116, 130, 80, 16), dummy_t, time="12:00", preview="hi", _frame_idx=0),
        lrc_mod.SidebarChatRow("SameFrameDup", Rect(116, 192, 80, 16), dummy_t, time="12:00", preview="hi", _frame_idx=0),
        lrc_mod.SidebarChatRow("汉庭杭….＠华住会 2025/12/10", Rect(116, 254, 150, 16), dummy_t, time=None, preview="退房", _frame_idx=1),
        lrc_mod.SidebarChatRow("Other Row", Rect(116, 316, 80, 16), dummy_t, time="2025/12/09", preview="x", _frame_idx=2),
        lrc_mod.SidebarChatRow("汉庭杭…＠华住会", Rect(116, 120, 120, 16), dummy_t, time="2025/12/10", preview="退房", _frame_idx=2),
    ]
    for k in range(12):
        rows_for_dedup.append(
            lrc_mod.SidebarChatRow(f"Filler_{k}", Rect(116, 180, 80, 16), dummy_t, time="2025/06/01", _frame_idx=3 + k // 3)
        )
    rows_for_dedup.append(
        lrc_mod.SidebarChatRow("babe", Rect(116, 240, 60, 16), dummy_t, time="2025/03/09", preview="hello", _frame_idx=8)
    )
    deduped = lrc_mod._dedup_cross_frame_sidebar_rows(rows_for_dedup)
    names_times = [(r.chat_name, r.time) for r in deduped]
    # Glued-time frame-1 WeCom row merged & upgraded from clean frame-2 row:
    assert ("汉庭杭…＠华住会", "2025/12/10") in names_times
    assert not any("2025/12/10" in n for n, _ in names_times)
    # Same-frame duplicate preserved (count == 2):
    assert sum(1 for n, _ in names_times if n == "SameFrameDup") == 2
    # Both distant distinct "babe" contacts preserved (count == 2):
    assert [t for n, t in names_times if n == "babe"] == ["00:00", "2025/03/09"]


def test_issue61_live_bottom_scrolled_sidebar_rewinds_to_top_before_paged_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(lrc_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(lrc_mod, "ensure_main_window_frontmost", lambda *_a, **_kw: False)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _p: True)
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)

    top_snap, f_layout, top_boxes = _build_sidebar_frame(
        [
            {"name": "Top_0", "y": 68.0, "time": "14:00", "preview": "a", "color": (70, 120, 190)},
            {"name": "Top_1", "y": 134.0, "time": "13:00", "preview": "b", "color": (90, 140, 100)},
            {"name": "Top_2", "y": 200.0, "time": "12:00", "preview": "c", "color": (150, 110, 170)},
            {"name": "Top_3", "y": 266.0, "time": "11:00", "preview": "d", "color": (110, 150, 130)},
        ],
        win_h=340,
    )
    bot_short, _, bot_short_boxes = _build_sidebar_frame(
        [
            {"name": "Top_3", "y": 68.0, "time": "11:00", "preview": "d", "color": (110, 150, 130)},
            {"name": "Old_Bottom", "y": 134.0, "time": "2024/01/01", "preview": "z", "color": (180, 90, 80)},
        ],
        win_h=340,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda sn, reg=None: [
            b
            for b in (top_boxes if sn is top_snap else bot_short_boxes)
            if reg is None or (b.rect.y >= reg.y - 2 and b.rect.x >= reg.x - 2)
        ],
    )
    bot_extracted = lrc_mod.extract_sidebar_chat_rows(
        bot_short, f_layout.sidebar_list, detect_badges=False
    )
    assert (
        lrc_mod._is_sidebar_bottom_visible(
            bot_short.image_1x, f_layout.sidebar_list, bot_extracted
        )
        is True
    )

    st = {"at_top": False}  # starts scrolled at bottom!

    monkeypatch.setattr(
        wx_ax,
        "get_or_capture_main_window",
        lambda **_kw: (888, top_snap if st["at_top"] else bot_short, f_layout),
    )
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _p: {"window_id": 1, "title": "Weixin", "bounds": top_snap.bounds},
    )
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda _w: top_snap if st["at_top"] else bot_short,
    )
    monkeypatch.setattr(
        wx_ax,
        "post_scroll",
        lambda _c, d: st.__setitem__("at_top", d > 0),
    )

    out = wx_ax.inspect_recent_chats(limit=5)
    assert [r["chat_name"] for r in out["recent_chats"]] == [
        "Top_0",
        "Top_1",
        "Top_2",
        "Top_3",
        "Old_Bottom",
    ]
    assert st["at_top"] is True

    # Tall-window 14-row cold-start calibration (`rows0` 14 rows vs `cal_rows` 13 rows with 1 OCR glitch)
    # AND plain-`@`-clipped / space-after-`@` 14-row cross-frame dedup (`j - i == 14 > 8`, `df == 1`):
    dummy_t = wx_ax.ScreenTarget(180.0, 120.0, Rect(116.0, 80.0, 80.0, 16.0), "x")
    assert (
        lrc_mod._stitch_title_fold("某某群..@")
        == lrc_mod._stitch_title_fold("某某群…＠")
        == lrc_mod._stitch_title_fold("某某群.•• @")
        == "某某群…@"
    )
    assert (
        lrc_mod._stitch_title_fold("福利群…@  饭团外卖")
        == lrc_mod._stitch_title_fold("福利群..＠饭团外卖")
    )
    assert lrc_mod._is_clipped_wecom_at_stitch_variant(
        lrc_mod._stitch_title_fold("某企微外部群…"),
        lrc_mod._stitch_title_fold("某企微外部群…＠"),
    )

    tall_rows0 = [
        lrc_mod.SidebarChatRow(
            f"TallRow_{idx:02d}",
            Rect(116.0, 68.0 + idx * 58.0, 100.0, 16.0),
            dummy_t,
            time="12:00",
            preview=f"p-{idx}",
            _frame_idx=0,
        )
        for idx in range(14)
    ]
    tall_cal13 = [
        lrc_mod.SidebarChatRow(
            "OCR_GLITCH_OUTLIER" if idx == 6 else f"TallRow_{idx:02d}",
            Rect(116.0, 68.0 + idx * 58.0, 100.0, 16.0),
            dummy_t,
            time="12:00",
            preview="corrupted" if idx == 6 else f"p-{idx}",
            _frame_idx=1,
        )
        for idx in range(13)
    ]
    added_tall_cal, _ = lrc_mod._merge_sidebar_rows(tall_rows0, tall_cal13)
    assert added_tall_cal == 0
    assert len(tall_rows0) == 14

    # Cross-frame dedup across a 14-row window (`j - i == 14`, `df == 1`) merges plain-`@` / space-`@` pairs:
    tall_cross = [
        lrc_mod.SidebarChatRow("客户对接..@", Rect(116, 68, 90, 16), dummy_t, _frame_idx=0),
        lrc_mod.SidebarChatRow("企业福利…@ 华住会", Rect(116, 126, 120, 16), dummy_t, _frame_idx=0),
        *[
            lrc_mod.SidebarChatRow(f"Mid_{m}", Rect(116, 184, 80, 16), dummy_t, _frame_idx=0)
            for m in range(12)
        ],
        lrc_mod.SidebarChatRow("客户对接…＠", Rect(116, 68, 90, 16), dummy_t, _frame_idx=1),
        lrc_mod.SidebarChatRow("企业福利…＠华住会", Rect(116, 126, 120, 16), dummy_t, _frame_idx=1),
    ]
    dedup_tall = lrc_mod._dedup_cross_frame_sidebar_rows(tall_cross)
    assert len(dedup_tall) == 14

    # CJK numeral/ordinal, paired-antonym, circled-numeral, and elided-prefix sibling
    # groups MUST NEVER false-merge, even when sharing identical time and preview:
    for sib_a, sib_b in (
        ("房产租群", "房产售群"),
        ("左区群", "右区群"),
        ("十组", "千组"),
        ("甲班", "申班"),
        ("测试二群", "测试三群"),
        ("项目三群", "项目五群"),
        ("人工智能课程一群", "人工智能课程二群"),
        ("人工智能课程①群", "人工智能课程②群"),
        ("项目二讨论…", "项目三讨论群"),
        ("项目1讨论…", "项目2讨论群"),
    ):
        ra = lrc_mod.SidebarChatRow(
            sib_a, Rect(116, 68, 90, 16), dummy_t, time="12:00", preview="ok", _frame_idx=0
        )
        rb = lrc_mod.SidebarChatRow(
            sib_b, Rect(116, 126, 90, 16), dummy_t, time="12:00", preview="ok", _frame_idx=1
        )
        assert lrc_mod._pair_overlap_score(ra, rb) < 0.0, (sib_a, sib_b)
        assert len(lrc_mod._dedup_cross_frame_sidebar_rows([ra, rb])) == 2, (sib_a, sib_b)

    # Conversely, genuine single-circled OCR flip (`⑤` vs `®`) and non-conflicting elided prefix still align:
    r_circ = lrc_mod.SidebarChatRow(
        "相亲相爱一家人⑤", Rect(116, 68, 120, 16), dummy_t, time="12:00", preview="hi", _frame_idx=0
    )
    r_reg = lrc_mod.SidebarChatRow(
        "相亲相愛一家人®", Rect(116, 68, 120, 16), dummy_t, time="12:00", preview="hi", _frame_idx=1
    )
    assert lrc_mod._pair_overlap_score(r_circ, r_reg) >= 2.0
    r_el_ok = lrc_mod.SidebarChatRow(
        "人工智能课程…", Rect(116, 68, 110, 16), dummy_t, time="12:00", preview="hi", _frame_idx=0
    )
    r_full_ok = lrc_mod.SidebarChatRow(
        "人工智能课程二群", Rect(116, 68, 120, 16), dummy_t, time="12:00", preview="hi", _frame_idx=1
    )
    assert lrc_mod._pair_overlap_score(r_el_ok, r_full_ok) >= 2.0


def test_timestamp_noise_selected_weekday_time_status_and_casefold_dedup() -> None:
    from datetime import date
    from wechat_mcp.chat_history_dates import (
        clean_time_ocr_noise,
        resolve_wechat_sidebar_timestamp,
    )

    ref_today = date(2026, 12, 29)  # Tuesday
    assert clean_time_ocr_noise("Yesterday 21:18/") == "Yesterday 21:18"
    assert clean_time_ocr_noise("Yesterday 21:1O|") == "Yesterday 21:10"
    assert clean_time_ocr_noise("2O25 / 11 / 3O") == "2025/11/30"
    assert clean_time_ocr_noise("Ye...") == "Ye..."
    assert clean_time_ocr_noise("Jul. 10") == "Jul. 10"
    assert resolve_wechat_sidebar_timestamp("Jul. 10", today=ref_today) == (
        "2026-07-10",
        "2026-07-10",
    )
    assert resolve_wechat_sidebar_timestamp("April. 5 2025", today=ref_today) == (
        "2025-04-05",
        "2025-04-05",
    )

    assert resolve_wechat_sidebar_timestamp("Yesterday 21:18/", today=ref_today) == (
        "2026-12-28",
        "2026-12-28T21:18",
    )
    assert resolve_wechat_sidebar_timestamp("28 Dec", today=ref_today) == (
        "2026-12-28",
        "2026-12-28",
    )
    assert resolve_wechat_sidebar_timestamp("28 Dec 2025", today=ref_today) == (
        "2025-12-28",
        "2025-12-28",
    )
    assert resolve_wechat_sidebar_timestamp("下午 2:05", today=ref_today) == (
        "2026-12-29",
        "2026-12-29T14:05",
    )
    # Sidebar yearless MM/DD must resolve to current year (2026) independently
    assert resolve_wechat_sidebar_timestamp("12/11", today=ref_today) == (
        "2026-12-11",
        "2026-12-11",
    )

    # Selected green row keeps "Sunday" (wide gap) while "Alice Sun" (narrow gap) stays a name,
    # glued "25 duke 交. Yesterday 21:18/" peels cleanly, and summaryless row next to scrollbar
    # thumb stays time_status == "empty_in_ui":
    img = make_dark_wechat_window(860, 420, nav_x=60, sidebar_x=300, header_y=52, composer_y=320)
    sb = Rect(60.0, 52.0, 240.0, 368.0)
    # Row 0: selected green highlight
    _paint_rect(img, Rect(61.0, 56.0, 238.0, 62.0), (13, 167, 105))
    r0_t = Rect(116.0, 68.0, 86.0, 15.0)
    r0_tm = Rect(250.0, 70.0, 40.0, 12.0)
    paint_text_box(img, r0_t, (245, 250, 248))
    paint_text_box(img, r0_tm, (238, 248, 244))

    # Row 1: "Alice" + "Sun" separated by 6pt -> must NOT peel "Sun"
    r1_a = Rect(116.0, 134.0, 42.0, 15.0)
    r1_b = Rect(164.0, 134.0, 28.0, 15.0)
    paint_text_box(img, r1_a, (228, 228, 232))
    paint_text_box(img, r1_b, (228, 228, 232))

    # Row 2: glued "25 duke 交. Yesterday 21:18/" (bright left span + dim right span)
    r2_glued = Rect(116.0, 200.0, 174.0, 15.0)
    paint_text_box(img, Rect(116.0, 200.0, 78.0, 15.0), (228, 228, 232))
    paint_text_box(img, Rect(212.0, 202.0, 76.0, 12.0), (118, 118, 122))

    # Row 3: summaryless single-line card "WeixinClawBot AI" with scrollbar thumb at x=290..297
    r3_empty = Rect(116.0, 266.0, 112.0, 15.0)
    paint_text_box(img, r3_empty, (228, 228, 232))
    _paint_rect(img, Rect(290.0, 250.0, 8.0, 52.0), (110, 110, 112))

    rows = lrc_mod.extract_sidebar_chat_rows(
        make_snapshot(img),
        sb,
        ocr_fn=lambda _s, _r: [
            OCRTextBox("File Transfer", r0_t, 0.99),
            OCRTextBox("Sunday", r0_tm, 0.98),
            OCRTextBox("Alice", r1_a, 0.99),
            OCRTextBox("Sun", r1_b, 0.99),
            OCRTextBox("25 duke 交. Yesterday 21:18/", r2_glued, 0.95),
            OCRTextBox("WeixinClawBot AI", r3_empty, 0.99),
        ],
        detect_badges=False,
        today=ref_today,
    )
    by_name = {r.chat_name: r for r in rows}
    assert by_name["File Transfer"].time == "Sunday"
    assert by_name["File Transfer"].last_message_date == "2026-12-27"
    assert by_name["File Transfer"].time_status == "parsed"
    assert by_name["Alice Sun"].time is None
    assert by_name["25 duke 交."].time == "Yesterday 21:18"
    assert by_name["25 duke 交."].last_message_at == "2026-12-28T21:18"
    assert by_name["WeixinClawBot AI"].time is None
    assert by_name["WeixinClawBot AI"].time_status == "empty_in_ui"

    # Case-insensitive timestamp cross-frame dedup ("saturday" vs "Saturday")
    dummy_t = wx_ax.ScreenTarget(150.0, 100.0, Rect(116, 68, 80, 16), "蓝苹果")
    dup_a = lrc_mod.SidebarChatRow(
        "蓝苹果", Rect(116, 68, 80, 16), dummy_t, time="saturday", preview="hello", _frame_idx=0
    )
    dup_b = lrc_mod.SidebarChatRow(
        "蓝苹果", Rect(116, 68, 80, 16), dummy_t, time="Saturday", preview="hello", _frame_idx=1
    )
    deduped = lrc_mod._dedup_cross_frame_sidebar_rows([dup_a, dup_b])
    assert len(deduped) == 1


def test_last_active_on_pinned_zone_horizon_and_offset_pagination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import date

    ref_today = date(2026, 12, 29)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(lrc_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(lrc_mod, "ensure_main_window_frontmost", lambda *_a, **_kw: False)
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)

    def _build_pinned_unpinned_frame(
        specs: list[tuple[str, str | None, bool]],
    ) -> tuple[WindowSnapshot, MainWindowLayout, list[OCRTextBox]]:
        win_h = 340
        im = make_dark_wechat_window(860, win_h, nav_x=60, sidebar_x=300, header_y=52, composer_y=240)
        sb_r = Rect(60.0, 52.0, 240.0, float(win_h - 52))
        hdr = Rect(320.0, 18.0, 96.0, 16.0)
        paint_text_box(im, hdr, (228, 228, 232))
        bxs: list[OCRTextBox] = [OCRTextBox("File Transfer", hdr, 0.99)]
        for idx_s, (nm, tm, is_pinned) in enumerate(specs):
            y = 66.0 + idx_s * 64.0
            row_bg = (59, 59, 61) if is_pinned else (47, 47, 48)
            _paint_rect(im, Rect(61.0, y - 8.0, 238.0, 58.0), row_bg)
            h_val = sum((i + 1) * ord(c) for i, c in enumerate(nm))
            av_c = (60 + (h_val % 150), 70 + ((h_val * 3) % 140), 80 + ((h_val * 7) % 130))
            _paint_rounded_avatar(im, 72, max(53, int(y) - 4), 36, av_c)
            tr = Rect(118.0, y, 92.0, 14.0)
            paint_text_box(im, tr, (228, 228, 232))
            bxs.append(OCRTextBox(nm, tr, 0.99))
            if tm is not None:
                tmr = Rect(244.0, y + 2.0, 44.0, 11.0)
                paint_text_box(im, tmr, (120, 120, 124))
                bxs.append(OCRTextBox(tm, tmr, 0.97))
            pr = Rect(118.0, y + 20.0, 90.0, 11.0)
            paint_text_box(im, pr, (120, 120, 124))
            bxs.append(OCRTextBox("msg", pr, 0.95))
        lay = MainWindowLayout(
            window_size=(860, win_h),
            nav_rail=Rect(0.0, 0.0, 60.0, float(win_h)),
            sidebar_search_bar=Rect(60.0, 0.0, 240.0, 52.0),
            sidebar_list=sb_r,
            chat_pane=Rect(300.0, 0.0, 560.0, float(win_h)),
            chat_header=Rect(300.0, 0.0, 560.0, 52.0),
            message_area=Rect(300.0, 52.0, 560.0, float(win_h - 152)),
            composer_area=Rect(300.0, float(win_h - 100), 560.0, 100.0),
        )
        return make_snapshot(im), lay, bxs

    # Frame 0: 4 pinned rows with non-monotonic forward jump ("12/13" -> "12/21") + old dates
    f0 = _build_pinned_unpinned_frame(
        [
            ("Pin1", "12/10", True),
            ("Pin2", "12/13", True),
            ("Pin3", "12/21", True),
            ("Pin4", "04/24", True),
        ]
    )
    # Frame 1: overlap Pin4 + unpinned today + 2 target-day (Yesterday = 2026-12-28)
    f1 = _build_pinned_unpinned_frame(
        [
            ("Pin4", "04/24", True),
            ("TodayChat", "09:30", False),
            ("TargetA", "Yesterday 16:40", False),
            ("TargetB", "Yesterday 08:15", False),
        ]
    )
    # Frame 2: overlap TargetB + summaryless empty row + 2 older rows
    f2 = _build_pinned_unpinned_frame(
        [
            ("TargetB", "Yesterday 08:15", False),
            ("StubChat", None, False),
            ("Old1", "12/25", False),
            ("Old2", "12/24", False),
        ]
    )
    # Frame 3: overlap Old2 + 4 more older rows -> older_streak hits 6 -> must stop BEFORE Frame 4!
    f3 = _build_pinned_unpinned_frame(
        [
            ("Old2", "12/24", False),
            ("Old3", "12/23", False),
            ("Old4", "12/22", False),
            ("Old5", "12/21", False),
        ]
    )
    f3b = _build_pinned_unpinned_frame(
        [
            ("Old5", "12/21", False),
            ("Old6", "12/20", False),
            ("Old7", "12/19", False),
            ("Tail", "12/18", False),
        ]
    )
    f4_unreachable = _build_pinned_unpinned_frame(
        [
            ("Tail", "12/18", False),
            ("NeverReached", "Yesterday 11:00", False),
        ]
    )

    frames = [f0, f1, f2, f3, f3b, f4_unreachable]
    pos = {"idx": 0}
    scrolls: list[int] = []

    monkeypatch.setattr(
        wx_ax, "get_or_capture_main_window", lambda **_kw: (111, frames[0][0], frames[0][1])
    )
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "title": "Weixin", "bounds": frames[0][0].bounds},
    )
    monkeypatch.setattr(wx_ax, "capture_window", lambda _w: frames[pos["idx"]][0])

    def on_scroll(_c: tuple[float, float], delta: int) -> None:
        scrolls.append(delta)
        if delta < 0:
            pos["idx"] = min(len(frames) - 1, pos["idx"] + 1)
        else:
            pos["idx"] = 0

    def on_ocr(snap: WindowSnapshot, reg: Rect | None = None) -> list[OCRTextBox]:
        for s_i, _l_i, b_i in frames:
            if snap is s_i:
                return [
                    b
                    for b in b_i
                    if reg is None or (b.rect.y >= reg.y - 2 and b.rect.x >= reg.x - 2)
                ]
        return []

    monkeypatch.setattr(wx_ax, "post_scroll", on_scroll)
    monkeypatch.setattr(wx_ax, "ocr_region", on_ocr)

    # Page 1: limit=1, offset=0 -> stops as soon as >=2 matches found (offset+limit+1=2), returns TargetA + next_offset=1
    p1 = wx_ax.inspect_recent_chats(
        limit=1, offset=0, last_active_on="2026-12-28", today=ref_today
    )
    assert [r["chat_name"] for r in p1["recent_chats"]] == ["TargetA"]
    assert p1["has_more"] is True
    assert p1["next_offset"] == 1
    assert pos["idx"] == 0  # rewound to top!

    # Full day scan (limit=None): scans past pinned zone, hits older_streak>=6 on f3b, stops before f4_unreachable
    scrolls.clear()
    pos["idx"] = 0
    all_day = wx_ax.inspect_recent_chats(
        last_active_on="2026-12-28", today=ref_today
    )
    assert [r["chat_name"] for r in all_day["recent_chats"]] == ["TargetA", "TargetB"]
    assert all_day["has_more"] is False
    assert all_day["next_offset"] is None
    assert all_day["empty_time_count"] >= 1
    assert sum(1 for d in scrolls if d < 0) == 4  # never scrolled to frame index 5!

    # 10 uniform-background pinned rows on Frame 0 starting at today must NOT false-trigger early stop
    dummy_t = wx_ax.ScreenTarget(150.0, 100.0, Rect(116, 68, 80, 16), "Pin")
    ten_pinned = [
        lrc_mod.SidebarChatRow(
            f"Pin{i}",
            Rect(116, 68 + i * 50, 80, 16),
            dummy_t,
            time="09:00" if i == 0 else f"12/{25 - i:02d}",
            last_message_date="2026-12-29" if i == 0 else f"2026-12-{25 - i:02d}",
            time_status="parsed",
            _row_bg_rgb=(59, 59, 61),
        )
        for i in range(10)
    ]
    assert not lrc_mod._has_passed_sidebar_date_horizon(
        ten_pinned, "2026-12-28", "2026-12-29"
    )

    # Light-mode gray selected Row 0 (212,212,215) + 8 unselected Light pinned rows (230,230,232)
    # must NOT mistake Row 1..2 for the pinned->unpinned luminance transition!
    light_sel_pinned = [
        lrc_mod.SidebarChatRow(
            f"LPin{i}",
            Rect(116, 68 + i * 50, 80, 16),
            dummy_t,
            time="09:00" if i == 0 else "04/10",
            last_message_date="2026-12-29" if i == 0 else "2026-04-10",
            time_status="parsed",
            _row_bg_rgb=(212, 212, 215) if i == 0 else (230, 230, 232),
        )
        for i in range(9)
    ]
    assert not lrc_mod._has_passed_sidebar_date_horizon(
        light_sel_pinned, "2026-12-28", "2026-12-29"
    )









