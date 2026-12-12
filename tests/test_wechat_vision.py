from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from wechat_mcp.wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    cgimage_to_pil,
    detect_main_window_layout,
    estimate_surrounding_luminance,
    find_main_wechat_window,
    is_primary_text_box,
    max_region_brightness,
    min_region_channel,
    refine_ascii_boxes_with_english,
)


def _make_dark_wechat_window(
    width: int,
    height: int,
    nav_x: int = 60,
    sidebar_x: int = 300,
    header_y: int | None = 51,
    composer_y: int | None = None,
    with_bubbles: bool = True,
) -> Image.Image:
    """Synthesize a Dark Mode WeChat 4.x window at arbitrary resolution and splitter layout."""
    img = Image.new("RGB", (width, height), (30, 30, 31))
    draw = ImageDraw.Draw(img)

    # Left navigation rail
    draw.rectangle((0, 0, nav_x - 1, height - 1), fill=(69, 69, 71))
    # Session list sidebar + 1px splitter
    draw.rectangle((nav_x, 0, sidebar_x - 1, height - 1), fill=(47, 47, 48))
    draw.line((sidebar_x, 0, sidebar_x, height - 1), fill=(32, 32, 33))

    # Search bar pill in top sidebar
    draw.rectangle((nav_x, 0, sidebar_x - 1, 51), fill=(59, 59, 61))
    draw.rectangle((nav_x + 12, 16, sidebar_x - 45, 39), fill=(69, 69, 71))

    if header_y is not None and composer_y is not None:
        # Header bottom 1px hairline
        draw.line((sidebar_x + 1, header_y, width - 1, header_y), fill=(37, 37, 38))
        # Composer top 2px hairline + bottom status hairline near H-14
        draw.line((sidebar_x + 1, composer_y, width - 1, composer_y), fill=(41, 41, 42))
        draw.line(
            (sidebar_x + 1, composer_y + 1, width - 1, composer_y + 1),
            fill=(43, 43, 44),
        )
        draw.line(
            (sidebar_x + 1, height - 14, width - 1, height - 14),
            fill=(41, 41, 42),
        )

        if with_bubbles and composer_y - header_y > 240:
            # Draw left-aligned OTHER avatars/bubbles to verify they don't fool sidebar_x
            y_cursor = header_y + 30
            while y_cursor + 50 < composer_y - 20:
                draw.rectangle(
                    (sidebar_x + 20, y_cursor, sidebar_x + 56, y_cursor + 36),
                    fill=(90, 120, 160),
                )
                draw.rectangle(
                    (sidebar_x + 68, y_cursor, min(width - 60, sidebar_x + 260), y_cursor + 42),
                    fill=(47, 47, 48),
                )
                y_cursor += 95

    return img


@pytest.mark.parametrize(
    ("width", "height", "nav_x", "sidebar_x", "header_y", "composer_y"),
    [
        # WeChat 4.2 hardware minimum window size with collapsed 76pt avatar-only sidebar
        (500, 444, 60, 136, 51, 245),
        # Narrow tall portrait strip
        (580, 1350, 60, 216, 51, 1151),
        # Wide ultra-short letterbox window
        (1050, 460, 60, 300, 51, 261),
        # User's AeroSpace portrait secondary display
        (1080, 1879, 60, 300, 51, 1678),
        # Compact laptop half-screen tile
        (720, 560, 58, 250, 51, 420),
        # Standard desktop window
        (1024, 768, 60, 290, 52, 610),
        # Ultrawide tile with widened sidebar and tall composer
        (1920, 1200, 64, 420, 54, 920),
    ],
)
def test_detect_main_window_layout_across_sizes(
    width: int,
    height: int,
    nav_x: int,
    sidebar_x: int,
    header_y: int,
    composer_y: int,
) -> None:
    img = _make_dark_wechat_window(
        width=width,
        height=height,
        nav_x=nav_x,
        sidebar_x=sidebar_x,
        header_y=header_y,
        composer_y=composer_y,
    )
    layout = detect_main_window_layout(img)

    assert layout.window_size == (width, height)
    assert abs(layout.nav_rail.width - nav_x) <= 2
    assert abs(layout.chat_pane.x - sidebar_x) <= 2
    assert layout.chat_header is not None
    assert layout.message_area is not None
    assert layout.composer_area is not None
    assert abs(layout.chat_header.height - header_y) <= 2
    assert abs(layout.composer_area.y - composer_y) <= 2
    assert layout.message_area.y == layout.chat_header.bottom
    assert layout.message_area.bottom == layout.composer_area.y


def test_detect_main_window_layout_when_no_chat_open() -> None:
    img = _make_dark_wechat_window(
        width=960,
        height=720,
        nav_x=60,
        sidebar_x=280,
        header_y=None,
        composer_y=None,
        with_bubbles=False,
    )
    layout = detect_main_window_layout(img)

    assert abs(layout.nav_rail.width - 60) <= 2
    assert abs(layout.chat_pane.x - 280) <= 2
    assert layout.chat_header is None
    assert layout.message_area is None
    assert layout.composer_area is None


def test_detect_main_window_layout_rejects_tiny_image() -> None:
    tiny = Image.new("RGB", (300, 200), (30, 30, 31))
    with pytest.raises(ValueError, match="too small"):
        detect_main_window_layout(tiny)


def test_window_snapshot_negative_secondary_display_coords() -> None:
    dummy_img = Image.new("RGB", (1080, 1879), (30, 30, 31))
    snap = WindowSnapshot(
        window_id=482,
        title="Weixin",
        bounds=Rect(x=1920.0, y=-367.0, width=1080.0, height=1879.0),
        cg_image=None,
        image_1x=dummy_img,
    )
    sx, sy = snap.rect_to_screen_center(Rect(x=100.0, y=60.0, width=80.0, height=40.0))
    assert sx == 1920.0 + 140.0
    assert sy == -367.0 + 80.0


def test_refine_ascii_boxes_with_english_preserves_cjk_and_fixes_latin() -> None:
    primary = [
        OCRTextBox("File Transter", Rect(316.0, 20.0, 74.0, 14.0), 0.50),
        OCRTextBox("家庭群", Rect(116.0, 134.0, 48.0, 14.0), 0.50),
    ]
    english = [
        OCRTextBox("File Transfer", Rect(315.5, 19.5, 75.0, 14.5), 1.00),
        OCRTextBox("garbled", Rect(116.0, 134.0, 48.0, 14.0), 1.00),
    ]
    refined = refine_ascii_boxes_with_english(primary, english)
    assert [b.text for b in refined] == ["File Transfer", "家庭群"]
    assert refined[0].confidence == 1.00


@pytest.mark.parametrize(
    ("width", "height", "sidebar_x", "composer_y", "bubble_y", "bubble_left", "bubble_right"),
    [
        # Wide multiline OTHER bubble covering >80% of chat width in 720x560
        (720, 560, 250, 430, 280, 250 + 66, 720 - 52),
        # Wide multiline ME bubble / image card in 1080x900
        (1080, 900, 300, 730, 450, 300 + 66, 1080 - 52),
        # Large image card in 1080x1879 portrait window
        (1080, 1879, 300, 1678, 900, 300 + 70, 1080 - 60),
    ],
)
def test_detect_main_window_layout_ignores_wide_message_bubbles(
    width: int,
    height: int,
    sidebar_x: int,
    composer_y: int,
    bubble_y: int,
    bubble_left: int,
    bubble_right: int,
) -> None:
    img = _make_dark_wechat_window(
        width=width,
        height=height,
        nav_x=60,
        sidebar_x=sidebar_x,
        header_y=51,
        composer_y=composer_y,
        with_bubbles=False,
    )
    draw = ImageDraw.Draw(img)
    # Draw avatar + wide multiline bubble spanning >80% of chat pane width
    draw.rectangle((sidebar_x + 20, bubble_y, sidebar_x + 56, bubble_y + 36), fill=(90, 120, 160))
    draw.rectangle((bubble_left, bubble_y, bubble_right, bubble_y + 72), fill=(47, 47, 48))

    layout = detect_main_window_layout(img)
    assert layout.composer_area is not None
    assert abs(layout.composer_area.y - composer_y) <= 2


def _make_light_wechat_window(
    width: int,
    height: int,
    nav_x: int = 60,
    sidebar_x: int = 300,
    header_y: int | None = 51,
    composer_y: int | None = None,
    with_bubbles: bool = True,
) -> Image.Image:
    """Synthesize a Light Mode WeChat 4.x window using empirically measured RGBs."""
    img = Image.new("RGB", (width, height), (250, 250, 250))
    draw = ImageDraw.Draw(img)

    # Light Mode nav rail ~(233, 233, 233) and session sidebar ~(230, 230, 232)
    # have only a subtle 2-3 level step with no dark 1px border at nav_x.
    draw.rectangle((0, 0, nav_x - 1, height - 1), fill=(233, 233, 233))
    draw.rectangle((nav_x, 0, sidebar_x - 1, height - 1), fill=(230, 230, 232))
    draw.line((sidebar_x, 0, sidebar_x, height - 1), fill=(232, 232, 234))

    # Top search bar region in sidebar
    draw.rectangle((nav_x, 0, sidebar_x - 1, 51), fill=(238, 238, 240))
    draw.rectangle((nav_x + 12, 16, max(nav_x + 24, sidebar_x - 45), 39), fill=(226, 226, 228))

    # Realistic 40x40 session avatars down the sidebar (62pt row stride, centered in 76pt collapsed mode)
    sidebar_w = sidebar_x - nav_x
    av_off = max(10, (sidebar_w - 40) // 2) if sidebar_w <= 96 else 12
    av_y = 62
    while av_y + 40 < height - 16:
        draw.rounded_rectangle(
            (nav_x + av_off, av_y, nav_x + av_off + 40, av_y + 40),
            radius=4,
            fill=(70, 125, 195),
        )
        av_y += 62

    if header_y is not None and composer_y is not None:
        draw.rectangle((sidebar_x + 1, 0, width - 1, header_y - 1), fill=(247, 247, 247))
        draw.line((sidebar_x + 1, header_y, width - 1, header_y), fill=(244, 244, 244))
        draw.line((sidebar_x + 1, composer_y, width - 1, composer_y), fill=(236, 236, 236))

        if with_bubbles and composer_y - header_y > 240:
            y_cursor = header_y + 30
            while y_cursor + 50 < composer_y - 20:
                draw.rectangle(
                    (sidebar_x + 20, y_cursor, sidebar_x + 56, y_cursor + 36),
                    fill=(120, 155, 205),
                )
                draw.rectangle(
                    (sidebar_x + 68, y_cursor, min(width - 60, sidebar_x + 260), y_cursor + 42),
                    fill=(238, 238, 240),
                )
                y_cursor += 95

    return img


@pytest.mark.parametrize(
    ("width", "height", "nav_x", "sidebar_x", "header_y", "composer_y"),
    [
        (500, 444, 60, 136, 51, 245),
        (580, 1350, 60, 216, 51, 1151),
        (720, 560, 58, 250, 51, 420),
        (964, 741, 60, 300, 51, 540),
        (1080, 1879, 60, 300, 51, 1678),
        (1920, 1200, 64, 420, 54, 920),
    ],
)
def test_detect_main_window_layout_light_mode_across_sizes(
    width: int,
    height: int,
    nav_x: int,
    sidebar_x: int,
    header_y: int,
    composer_y: int,
) -> None:
    img = _make_light_wechat_window(
        width=width,
        height=height,
        nav_x=nav_x,
        sidebar_x=sidebar_x,
        header_y=header_y,
        composer_y=composer_y,
    )
    layout = detect_main_window_layout(img)

    assert layout.window_size == (width, height)
    assert abs(layout.nav_rail.width - nav_x) <= 2
    assert abs(layout.chat_pane.x - sidebar_x) <= 2
    assert layout.chat_header is not None
    assert layout.message_area is not None
    assert layout.composer_area is not None
    assert abs(layout.chat_header.height - header_y) <= 2
    assert abs(layout.composer_area.y - composer_y) <= 2


def test_detect_main_window_layout_light_mode_when_no_chat_open() -> None:
    # Light Mode with no active chat renders an #EDEDED (237, 237, 237) empty right pane
    img = _make_light_wechat_window(
        width=964,
        height=741,
        nav_x=60,
        sidebar_x=300,
        header_y=None,
        composer_y=None,
        with_bubbles=False,
    )
    draw = ImageDraw.Draw(img)
    draw.rectangle((301, 0, 963, 740), fill=(237, 237, 237))

    layout = detect_main_window_layout(img)
    assert abs(layout.nav_rail.width - 60) <= 2
    assert abs(layout.chat_pane.x - 300) <= 2
    assert layout.chat_header is None
    assert layout.message_area is None
    assert layout.composer_area is None


def test_is_primary_text_box_and_chinese_window_title_discovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_vision as wv

    # Light Mode primary dark text vs secondary gray metadata
    light_img = Image.new("RGB", (360, 200), (230, 230, 232))
    d_light = ImageDraw.Draw(light_img)
    r_primary = Rect(80.0, 40.0, 100.0, 15.0)
    r_secondary = Rect(80.0, 80.0, 100.0, 14.0)
    d_light.rectangle((85, 43, 120, 52), fill=(35, 35, 37))
    d_light.rectangle((85, 83, 120, 91), fill=(165, 165, 168))
    assert is_primary_text_box(light_img, r_primary) is True
    assert is_primary_text_box(light_img, r_secondary) is False

    # Chinese UI main window ('微信') must win over auxiliary dialogs ('朋友圈', '设置', '发送添加朋友申请')
    monkeypatch.setattr(
        wv,
        "list_wechat_windows",
        lambda _pid: [
            {"window_id": 10, "title": "朋友圈", "bounds": Rect(0, 0, 560, 820)},
            {"window_id": 11, "title": "设置", "bounds": Rect(0, 0, 620, 540)},
            {"window_id": 12, "title": "微信", "bounds": Rect(0, 0, 964, 741)},
        ],
    )
    assert find_main_wechat_window(1234)["window_id"] == 12


def test_estimate_surrounding_luminance_and_extrema_handle_rgba_and_out_of_bounds_rects() -> None:
    rgba_img = Image.new("RGBA", (360, 200), (220, 225, 230, 255))
    draw = ImageDraw.Draw(rgba_img)
    box = Rect(80.0, 40.0, 60.0, 16.0)
    draw.rectangle((85, 44, 120, 52), fill=(18, 42, 240, 255))

    assert max_region_brightness(rgba_img, box) == 240
    assert min_region_channel(rgba_img, box) == 18
    assert max_region_brightness(rgba_img, Rect(400.0, 40.0, 20.0, 14.0)) == 0
    assert min_region_channel(rgba_img, Rect(400.0, 40.0, 20.0, 14.0)) == 255

    # Out-of-bounds rects (rect.x >= width or rect.y >= height) must fall back cleanly without OOB wrap
    expected_center_lum = (220 + 225 + 230) / 3.0
    assert estimate_surrounding_luminance(
        rgba_img, Rect(400.0, 40.0, 25.0, 14.0)
    ) == pytest.approx(expected_center_lum)
    assert estimate_surrounding_luminance(
        rgba_img, Rect(360.0, 199.0, 12.0, 12.0)
    ) == pytest.approx(expected_center_lum)


def test_cgimage_to_pil_decodes_all_32bit_byte_orders_and_row_stride_padding() -> None:
    import Quartz

    # Two distinct RGB pixels (R1,G1,B1)=(210, 95, 35) and (R2,G2,B2)=(40, 180, 245)
    p1 = (210, 95, 35)
    p2 = (40, 180, 245)
    stride = 24  # 2 pixels * 4 bytes = 8 bytes + 16 bytes row padding

    specs = [
        (
            Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaNoneSkipFirst,
            bytes([p1[2], p1[1], p1[0], 255, p2[2], p2[1], p2[0], 255]),
        ),
        (
            Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaNoneSkipLast,
            bytes([255, p1[2], p1[1], p1[0], 255, p2[2], p2[1], p2[0]]),
        ),
        (
            Quartz.kCGBitmapByteOrder32Big | Quartz.kCGImageAlphaNoneSkipFirst,
            bytes([255, p1[0], p1[1], p1[2], 255, p2[0], p2[1], p2[2]]),
        ),
        (
            Quartz.kCGBitmapByteOrder32Big | Quartz.kCGImageAlphaNoneSkipLast,
            bytes([p1[0], p1[1], p1[2], 255, p2[0], p2[1], p2[2], 255]),
        ),
    ]

    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    for bitmap_info, row_pixels in specs:
        padded_buf = (row_pixels + b"\x7f" * (stride - 8)) * 2
        provider = Quartz.CGDataProviderCreateWithData(
            None, padded_buf, len(padded_buf), None
        )
        cg_img = Quartz.CGImageCreate(
            2,
            2,
            8,
            32,
            stride,
            cs,
            bitmap_info,
            provider,
            None,
            False,
            Quartz.kCGRenderingIntentDefault,
        )
        pil_img = cgimage_to_pil(cg_img)
        assert pil_img.mode == "RGB"
        assert pil_img.size == (2, 2)
        assert list(pil_img.getdata()) == [p1, p2, p1, p2]

    # Non-standard 16-bpc (64-bpp) CGImage exercises the safe fallback path
    u16_row = b"".join(
        int(c * 257).to_bytes(2, "big")
        for c in (p1[0], p1[1], p1[2], 255, p2[0], p2[1], p2[2], 255)
    )
    u16_buf = u16_row * 2
    u16_provider = Quartz.CGDataProviderCreateWithData(
        None, u16_buf, len(u16_buf), None
    )
    cg_16bpc = Quartz.CGImageCreate(
        2,
        2,
        16,
        64,
        16,
        cs,
        Quartz.kCGBitmapByteOrder16Big | Quartz.kCGImageAlphaNoneSkipLast,
        u16_provider,
        None,
        False,
        Quartz.kCGRenderingIntentDefault,
    )
    pil_16 = cgimage_to_pil(cg_16bpc)
    assert pil_16.mode == "RGB"
    assert pil_16.size == (2, 2)
    assert list(pil_16.getdata()) == [p1, p2, p1, p2]





