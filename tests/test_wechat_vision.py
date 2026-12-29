from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

from conftest import make_dark_wechat_window
from wechat_mcp.wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    cgimage_to_pil,
    compute_region_signature,
    compute_row_profile,
    detect_main_window_layout,
    estimate_surrounding_luminance,
    estimate_vertical_shift,
    find_box_matching_phrases,
    find_main_wechat_window,
    find_search_popup_window,
    is_primary_text_box,
    list_wechat_overlay_windows,
    list_wechat_windows,
    max_region_brightness,
    min_region_channel,
    refine_ascii_boxes_with_english,
    signatures_match,
)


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
    img = make_dark_wechat_window(
        width=width,
        height=height,
        nav_x=nav_x,
        sidebar_x=sidebar_x,
        header_y=header_y,
        composer_y=composer_y,
        with_bubbles=True,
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
    img = make_dark_wechat_window(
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
    img = make_dark_wechat_window(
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


def test_refine_ascii_boxes_url_substrings_sibling_guards_and_continuations() -> None:
    # 1. Pure-ASCII wrapped URL continuation lines (0/o, dver/aver, and @1x trailing '|' noise)
    primary = [
        OCRTextBox(
            "【腾讯文档】 Task Description https://docs.qq.com/doc/",
            Rect(368.0, 620.0, 340.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "DVmN6VUFYb3pUZGhC?aver=",
            Rect(368.0, 642.0, 178.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "【腾讯文档】RelatedWorks https://docs.qq.com/doc/",
            Rect(368.0, 690.0, 315.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "DVnVWaoVjeFdoWGZk?aver=",
            Rect(368.0, 712.0, 182.0, 16.0),
            0.50,
        ),
    ]
    english = [
        OCRTextBox(
            "[14iff) Task Description https://docs.qq.com/doc/",
            Rect(368.0, 620.0, 340.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "DVmN6VUFYb3pUZGhC?dver=|",
            Rect(368.0, 642.0, 180.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "[f4iff) RelatedWorks https://docs.qq.com/doc/",
            Rect(368.0, 690.0, 315.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "DVnVWa0VjeFd0WGZk?dver=",
            Rect(368.0, 712.0, 182.0, 16.0),
            1.00,
        ),
    ]
    refined = refine_ascii_boxes_with_english(primary, english)
    assert [b.text for b in refined] == [
        "【腾讯文档】 Task Description https://docs.qq.com/doc/",
        "DVmN6VUFYb3pUZGhC?dver=",
        "【腾讯文档】RelatedWorks https://docs.qq.com/doc/",
        "DVnVWa0VjeFd0WGZk?dver=",
    ]

    # 2. Split sibling CJK + ASCII box where en-US merges both into one pure-ASCII box:
    # must NOT inject "** " prefix via whole-box replacement, while still refining the URL.
    split_primary = [
        OCRTextBox("参考", Rect(368.0, 100.0, 28.0, 16.0), 0.90),
        OCRTextBox(
            "（https://docs.qq.com/doc/DVnVWaoVjeFdoWGZk?aver=）",
            Rect(398.0, 100.0, 310.0, 16.0),
            0.50,
        ),
    ]
    merged_en = [
        OCRTextBox(
            "** (https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=)",
            Rect(368.0, 100.0, 340.0, 16.0),
            1.00,
        ),
    ]
    split_refined = refine_ascii_boxes_with_english(split_primary, merged_en)
    assert [b.text for b in split_refined] == [
        "参考",
        "（https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=）",
    ]

    # 3. Unspaced mixed CJK+URL+CJK, two URLs on one line, htps:// + fullwidth comma bridge,
    # illegal '|' inside URL ('pul|/22'), Cyrillic homoglyph defense, and wrapped mixed continuation.
    mixed_primary = [
        OCRTextBox(
            "请看https://docs.qq，.com/doc/DVnVWaoVjeFdoWGZk?aver=谢谢",
            Rect(368.0, 200.0, 380.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "两个链接：htps://a.co/Aob1与https://github.com/org/repo/pull/22快看",
            Rect(368.0, 230.0, 410.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "论文 https://arxiv.org/abs/2503.01928v2。",
            Rect(368.0, 260.0, 270.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "详见（https://docs.qq.com/doc/",
            Rect(368.0, 300.0, 210.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "DVnVWaoVjeFdoWGZk?aver=）请查收",
            Rect(368.0, 322.0, 235.0, 16.0),
            0.50,
        ),
    ]
    mixed_en = [
        OCRTextBox(
            "ì#https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=11185",
            Rect(368.0, 200.0, 380.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "** https://a.co/A0b15https://github.com/org/repo/pul|/22-T",
            Rect(368.0, 230.0, 410.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "iX https://arxiv.org/abs/2503.01928\u04432.",
            Rect(368.0, 260.0, 270.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "i#(https://docs.qq.com/doc/",
            Rect(368.0, 300.0, 210.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "DVnVWa0VjeFd0WGZk?dver=)118",
            Rect(368.0, 322.0, 235.0, 16.0),
            1.00,
        ),
    ]
    mixed_refined = refine_ascii_boxes_with_english(mixed_primary, mixed_en)
    assert [b.text for b in mixed_refined] == [
        "请看https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=谢谢",
        "两个链接：https://a.co/A0b1与https://github.com/org/repo/pull/22快看",
        "论文 https://arxiv.org/abs/2503.01928v2。",
        "详见（https://docs.qq.com/doc/",
        "DVnVWa0VjeFd0WGZk?dver=）请查收",
    ]


def test_ocr_region_disables_language_correction_on_auxiliary_english_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    import Quartz
    import wechat_mcp.wechat_vision as wv

    def make_obs(text: str, conf: float = 0.80, y: float = 0.2) -> object:
        cand = SimpleNamespace(string=lambda: text, confidence=lambda: conf)
        bb = SimpleNamespace(
            origin=SimpleNamespace(x=0.1, y=y),
            size=SimpleNamespace(width=0.6, height=0.2),
        )
        return SimpleNamespace(topCandidates_=lambda _n: [cand], boundingBox=lambda: bb)

    created_requests: list[FakeTextRequest] = []
    performed_batches: list[tuple[object, list[FakeTextRequest]]] = []
    scenario = {"primary": [make_obs("File Transter", 0.50)], "en": [make_obs("File Transfer", 1.00)]}

    class FakeTextRequest:
        def __init__(self) -> None:
            self.level = None
            self.languages: list[str] = []
            self.uses_language_correction: bool | None = None
            self._results: list[object] = []

        @classmethod
        def alloc(cls) -> FakeTextRequest:
            return cls()

        def init(self) -> FakeTextRequest:
            created_requests.append(self)
            return self

        def setRecognitionLevel_(self, level: object) -> None:
            self.level = level

        def setRecognitionLanguages_(self, langs: list[str]) -> None:
            self.languages = list(langs)

        def setUsesLanguageCorrection_(self, flag: bool) -> None:
            self.uses_language_correction = flag

        def results(self) -> list[object]:
            return self._results

    class FakeHandler:
        @classmethod
        def alloc(cls) -> FakeHandler:
            return cls()

        def initWithCGImage_options_(self, _cg: object, _opts: object) -> FakeHandler:
            return self

        def performRequests_error_(
            self, reqs: list[FakeTextRequest], _err: object
        ) -> tuple[bool, None]:
            performed_batches.append((self, list(reqs)))
            for req in reqs:
                req._results = (
                    list(scenario["en"])
                    if req.languages == ["en-US"]
                    else list(scenario["primary"])
                )
            return True, None

    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    raw = b"\x20\x20\x20\xff" * 64
    provider = Quartz.CGDataProviderCreateWithData(None, raw, len(raw), None)
    cg_img = Quartz.CGImageCreate(
        8, 8, 8, 32, 32, cs, Quartz.kCGImageAlphaLast, provider, None, False, 0
    )
    snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 100.0, 80.0),
        cg_image=cg_img,
        image_1x=Image.new("RGB", (100, 80), (32, 32, 32)),
    )

    monkeypatch.setattr(wv.Vision, "VNRecognizeTextRequest", FakeTextRequest)
    monkeypatch.setattr(wv.Vision, "VNImageRequestHandler", FakeHandler)

    # 1. ASCII box triggers stage-2 en_request (LC=False) on the SAME handler instance
    boxes_ascii = wv.ocr_region(snap, uses_language_correction=True)
    assert [b.text for b in boxes_ascii] == ["File Transfer"]
    assert len(created_requests) == 2
    assert len(performed_batches) == 2
    assert performed_batches[0][0] is performed_batches[1][0]
    assert len(performed_batches[0][1]) == 1 and len(performed_batches[1][1]) == 1
    primary_req, en_req = created_requests
    assert primary_req.languages == ["zh-Hans", "zh-Hant", "en-US"]
    assert primary_req.uses_language_correction is True
    assert en_req.languages == ["en-US"]
    assert en_req.uses_language_correction is False

    # 2. Pure-CJK observations skip stage-2 en_request completely
    created_requests.clear()
    performed_batches.clear()
    scenario["primary"] = [make_obs("聊天信息", 0.96), make_obs("备注", 0.95)]
    boxes_cjk = wv.ocr_region(snap, uses_language_correction=True)
    assert [b.text for b in boxes_cjk] == ["聊天信息", "备注"]
    assert len(created_requests) == 1
    assert len(performed_batches) == 1

    # 3. Empty OCR results also skip stage-2 en_request completely
    created_requests.clear()
    performed_batches.clear()
    scenario["primary"] = []
    assert wv.ocr_region(snap, uses_language_correction=True) == []
    assert len(created_requests) == 1
    assert len(performed_batches) == 1

    # 4. Standalone fullwidth punctuation box ("…") runs stage-2 en_request and refines to "..."
    created_requests.clear()
    performed_batches.clear()
    scenario["primary"] = [make_obs("你好", 0.96, y=0.6), make_obs("…", 0.60, y=0.2)]
    scenario["en"] = [make_obs("...", 0.99, y=0.2)]
    boxes_ellipsis = wv.ocr_region(snap, uses_language_correction=True)
    assert [b.text for b in boxes_ellipsis] == ["你好", "..."]
    assert len(created_requests) == 2
    assert len(performed_batches) == 2

    # 5. Pure-Chinese sentences with fullwidth punctuation ("你好？", "备注：无") skip en_request
    created_requests.clear()
    performed_batches.clear()
    scenario["primary"] = [make_obs("你好？", 0.96, y=0.6), make_obs("备注：无", 0.95, y=0.2)]
    boxes_punct_cjk = wv.ocr_region(snap, uses_language_correction=True)
    assert [b.text for b in boxes_punct_cjk] == ["你好？", "备注：无"]
    assert len(created_requests) == 1
    assert len(performed_batches) == 1


def test_refine_ascii_boxes_round1_review_regressions() -> None:
    # 1. Row-clustering across 0.2pt vertical jitter (straddling 7*(k+0.5)=108.5) + left/right
    # avatar glyphs ("AI" at x=324, "ME" at x=916) must not flip row order or clobber continuation.
    primary = [
        OCRTextBox("AI", Rect(324.0, 100.2, 18.0, 16.0), 0.90),
        OCRTextBox("详见", Rect(368.0, 100.6, 28.0, 16.0), 0.90),
        OCRTextBox(
            "（https://docs.qq.com/doc/",
            Rect(398.0, 100.4, 210.0, 16.0),
            0.50,
        ),
        OCRTextBox("ME", Rect(916.0, 100.5, 22.0, 16.0), 0.90),
        OCRTextBox(
            "DVnVWaoVjeFdoWGZk?aver=）请查收",
            Rect(368.0, 122.0, 235.0, 16.0),
            0.50,
        ),
        OCRTextBox("Note请看", Rect(368.0, 144.0, 70.0, 16.0), 0.90),
    ]
    english = [
        OCRTextBox("AI", Rect(324.0, 100.2, 18.0, 16.0), 1.00),
        OCRTextBox(
            "i#(https://docs.qq.com/doc/",
            Rect(368.0, 100.4, 240.0, 16.0),
            1.00,
        ),
        OCRTextBox("ME", Rect(916.0, 100.5, 22.0, 16.0), 1.00),
        OCRTextBox(
            "DVnVWa0VjeFd0WGZk?dver=)118",
            Rect(368.0, 122.0, 235.0, 16.0),
            1.00,
        ),
        OCRTextBox("N0te*#", Rect(368.0, 144.0, 70.0, 16.0), 1.00),
    ]
    refined = refine_ascii_boxes_with_english(primary, english)
    assert [b.text for b in refined] == [
        "AI",
        "详见",
        "（https://docs.qq.com/doc/",
        "ME",
        "DVnVWa0VjeFd0WGZk?dver=）请查收",
        "Note请看",
    ]

    # 2. Dropped leading 'h' in en-US ('i#ttps://...') must not eat '#', multi-URL lines with
    # one missed en_box must not cross-overwrite '?tab=1' -> '?tab=2', and 'https：／／' /
    # 'ttps://' / 'htps:/' / standalone '．' / wrap after '？' must all normalize cleanly.
    p2 = [
        OCRTextBox("请看https://example.com/aob1谢谢", Rect(368.0, 200.0, 260.0, 16.0), 0.5),
        OCRTextBox(
            "对比 https://docs.qq.com/sheet/DVnVWaoVjeFdoWGZk?tab=1 和 https://docs.qq.com/sheet/DVnVWaoVjeFdoWGZk?tab=2",
            Rect(368.0, 230.0, 620.0, 16.0),
            0.5,
        ),
        OCRTextBox(
            "链接 https：／／docs．qq.com/doc/Aob1 与 ttps://a.co/Cod2 及 htps:/b.co/Eof3",
            Rect(368.0, 260.0, 520.0, 16.0),
            0.5,
        ),
        OCRTextBox(
            "请看 https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC？",
            Rect(368.0, 300.0, 340.0, 16.0),
            0.5,
        ),
        OCRTextBox(
            "aver=）谢谢",
            Rect(368.0, 322.0, 95.0, 16.0),
            0.5,
        ),
    ]
    e2 = [
        OCRTextBox("i#ttps://example.com/a0b111", Rect(368.0, 200.0, 260.0, 16.0), 1.0),
        # First URL's en_box was missed; only right-half en_box for tab=2 exists
        OCRTextBox(
            "https://docs.qq.com/sheet/DVnVWa0VjeFd0WGZk?tab=2",
            Rect(695.0, 230.0, 290.0, 16.0),
            1.0,
        ),
        OCRTextBox(
            "** https://docs.qq.com/doc/A0b1 5 https://a.co/C0d2 x https://b.co/E0f3",
            Rect(368.0, 260.0, 520.0, 16.0),
            1.0,
        ),
        OCRTextBox(
            "i# https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC?",
            Rect(368.0, 300.0, 340.0, 16.0),
            1.0,
        ),
        OCRTextBox(
            "dver=)11",
            Rect(368.0, 322.0, 95.0, 16.0),
            1.0,
        ),
    ]
    r2 = refine_ascii_boxes_with_english(p2, e2)
    assert [b.text for b in r2] == [
        "请看https://example.com/a0b1谢谢",
        "对比 https://docs.qq.com/sheet/DVnVWaoVjeFdoWGZk?tab=1 和 https://docs.qq.com/sheet/DVnVWa0VjeFd0WGZk?tab=2",
        "链接 https://docs.qq.com/doc/A0b1 与 https://a.co/C0d2 及 https://b.co/E0f3",
        "请看 https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC？",
        "dver=）谢谢",
    ]

    # 3. Round-2 boundary guards: tall/mid-row avatar boxes, split URL on Line 1, 4.5pt space
    # before 'Note请看', identical duplicate URLs in separate en_boxes, shared single en_box
    # multi-URL tail reservation, standalone trailing '？', and zero-slash 'tps:1200' safety.
    p3 = [
        OCRTextBox("VIP", Rect(320.0, 106.0, 26.0, 22.0), 0.90),
        OCRTextBox("请看 https://docs.qq.com/", Rect(368.0, 100.0, 190.0, 16.0), 0.50),
        OCRTextBox("doc/", Rect(559.0, 100.0, 32.0, 16.0), 0.50),
        OCRTextBox("sub", Rect(322.0, 113.0, 22.0, 12.0), 0.85),
        OCRTextBox("DVnVWaoVjeFdoWGZk", Rect(368.0, 122.0, 145.0, 16.0), 0.50),
        OCRTextBox("Note请看", Rect(517.5, 122.0, 68.0, 16.0), 0.90),
        OCRTextBox("https://example.com？", Rect(368.0, 160.0, 155.0, 16.0), 0.50),
        OCRTextBox("指标 https://example.com/", Rect(368.0, 190.0, 180.0, 16.0), 0.50),
        OCRTextBox("tps:1200 吞吐量", Rect(368.0, 212.0, 120.0, 16.0), 0.90),
        OCRTextBox(
            "主站 https://docs.qq.com/doc/DVnVWaoVjeFdoWGZk 备用 https://docs.qq.com/doc/DVnVWaoVjeFdoWGZk",
            Rect(368.0, 250.0, 560.0, 16.0),
            0.50,
        ),
        OCRTextBox(
            "对比 https://docs.qq.com/sheet/DVnVWaoVjeFdoWGZk?tab=a 和 https://docs.qq.com/sheet/DVnVWaoVjeFdoWGZk?tab=a",
            Rect(368.0, 280.0, 620.0, 16.0),
            0.50,
        ),
    ]
    e3 = [
        OCRTextBox("VIP", Rect(320.0, 106.0, 26.0, 22.0), 1.00),
        OCRTextBox("i# https://docs.qq.com/", Rect(368.0, 100.0, 190.0, 16.0), 1.00),
        OCRTextBox("doc/", Rect(559.0, 100.0, 32.0, 16.0), 1.00),
        OCRTextBox("sub", Rect(322.0, 113.0, 22.0, 12.0), 1.00),
        OCRTextBox("DVnVWa0VjeFd0WGZk", Rect(368.0, 122.0, 145.0, 16.0), 1.00),
        OCRTextBox("N0te*#", Rect(517.5, 122.0, 68.0, 16.0), 1.00),
        OCRTextBox("https://example.com?", Rect(368.0, 160.0, 155.0, 16.0), 1.00),
        OCRTextBox("i# https://example.com/", Rect(368.0, 190.0, 180.0, 16.0), 1.00),
        OCRTextBox("tps:1200 #i*", Rect(368.0, 212.0, 120.0, 16.0), 1.00),
        OCRTextBox("https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk", Rect(398.0, 250.0, 240.0, 16.0), 1.00),
        OCRTextBox("https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk", Rect(680.0, 250.0, 240.0, 16.0), 1.00),
        OCRTextBox(
            "# https://docs.qq.com/sheet/DVnVWa0VjeFd0WGZk?tab=d # https://docs.qq.com/sheet/DVnVWa0VjeFd0WGZk?tab=a",
            Rect(368.0, 280.0, 620.0, 16.0),
            1.00,
        ),
    ]
    r3 = refine_ascii_boxes_with_english(p3, e3)
    assert [b.text for b in r3] == [
        "VIP",
        "请看 https://docs.qq.com/",
        "doc/",
        "sub",
        "DVnVWa0VjeFd0WGZk",
        "Note请看",
        "https://example.com？",
        "指标 https://example.com/",
        "tps:1200 吞吐量",
        "主站 https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk 备用 https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk",
        "对比 https://docs.qq.com/sheet/DVnVWa0VjeFd0WGZk?tab=d 和 https://docs.qq.com/sheet/DVnVWa0VjeFd0WGZk?tab=a",
    ]


def test_cgwindow_enumeration_helpers_share_visibility_filter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_vision as wv

    raw_cgwindows = [
        # Main window (layer 0)
        {
            "kCGWindowOwnerPID": 777,
            "kCGWindowNumber": 10,
            "kCGWindowName": "Weixin",
            "kCGWindowLayer": 0,
            "kCGWindowAlpha": 1.0,
            "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 1000, "Height": 720},
        },
        # Auxiliary layer-0 dialog (e.g. Profile Card / Edit Contact)
        {
            "kCGWindowOwnerPID": 777,
            "kCGWindowNumber": 11,
            "kCGWindowName": "",
            "kCGWindowLayer": 0,
            "kCGWindowAlpha": 1.0,
            "kCGWindowBounds": {"X": 260, "Y": 160, "Width": 320, "Height": 380},
        },
        # Floating context menu / search popup (layer 3)
        {
            "kCGWindowOwnerPID": 777,
            "kCGWindowNumber": 12,
            "kCGWindowName": "",
            "kCGWindowLayer": 3,
            "kCGWindowAlpha": 1.0,
            "kCGWindowBounds": {"X": 160, "Y": 90, "Width": 368, "Height": 640},
        },
        # Collapsed 54pt search input pill (layer 3)
        {
            "kCGWindowOwnerPID": 777,
            "kCGWindowNumber": 13,
            "kCGWindowName": "",
            "kCGWindowLayer": 3,
            "kCGWindowAlpha": 1.0,
            "kCGWindowBounds": {"X": 160, "Y": 52, "Width": 368, "Height": 54},
        },
        # Transparent / hidden window (alpha 0.0) and foreign PID window must be ignored
        {
            "kCGWindowOwnerPID": 777,
            "kCGWindowNumber": 14,
            "kCGWindowLayer": 0,
            "kCGWindowAlpha": 0.0,
            "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 800, "Height": 600},
        },
        {
            "kCGWindowOwnerPID": 999,
            "kCGWindowNumber": 15,
            "kCGWindowLayer": 0,
            "kCGWindowAlpha": 1.0,
            "kCGWindowBounds": {"X": 100, "Y": 50, "Width": 800, "Height": 600},
        },
    ]
    monkeypatch.setattr(
        wv.Quartz, "CGWindowListCopyWindowInfo", lambda _opts, _wid: raw_cgwindows
    )

    layer0 = list_wechat_windows(777)
    assert [w["window_id"] for w in layer0] == [10, 11]
    assert set(layer0[0].keys()) == {"window_id", "title", "bounds"}

    overlays = list_wechat_overlay_windows(777, exclude_window_ids={13})
    assert [w["window_id"] for w in overlays] == [11, 12]
    overlays_no_aux = list_wechat_overlay_windows(777, include_aux_layer0=False)
    assert [w["window_id"] for w in overlays_no_aux] == [12, 13]

    main_bounds = Rect(100.0, 50.0, 1000.0, 720.0)
    popup = find_search_popup_window(777, main_bounds)
    assert popup is not None and popup["window_id"] == 12
    # When only the 54pt collapsed bar is visible, default min_height=85 skips it while min_height=40 finds it
    monkeypatch.setattr(
        wv.Quartz,
        "CGWindowListCopyWindowInfo",
        lambda _opts, _wid: [w for w in raw_cgwindows if w["kCGWindowNumber"] != 12],
    )
    assert find_search_popup_window(777, main_bounds) is None
    collapsed = find_search_popup_window(777, main_bounds, min_height=40.0)
    assert collapsed is not None and collapsed["window_id"] == 13


def test_compute_region_signature_signatures_match_and_find_box_matching_phrases() -> None:
    rgba = Image.new("RGBA", (400, 220), (30, 30, 31, 255))
    ImageDraw.Draw(rgba).rectangle((50, 40, 260, 140), fill=(68, 207, 141, 255))
    region = Rect(20.0, 20.0, 320.0, 160.0)

    sig_a = compute_region_signature(rgba, region, grid_size=(64, 24), insets=(6, 4, 6, 6))
    assert len(sig_a) == 64 * 24 * 3
    assert signatures_match(sig_a, sig_a) is True
    assert signatures_match(sig_a, None) is False
    assert signatures_match(None, sig_a) is False
    assert signatures_match(sig_a, sig_a[:-3]) is False

    #Collapsed insets or out-of-bounds rects return b""
    assert compute_region_signature(rgba, Rect(10.0, 10.0, 10.0, 10.0), insets=(6, 4, 6, 6)) == b""
    assert compute_region_signature(rgba, Rect(500.0, 300.0, 50.0, 50.0)) == b""

    # Minor <=4 single-byte compositor jitter matches under default (0.018, 4), while larger diff rejects
    jittered = bytes([min(255, sig_a[0] + 3)]) + sig_a[1:]
    assert signatures_match(sig_a, jittered) is True
    spiked = bytes([min(255, sig_a[0] + 9)]) + sig_a[1:]
    assert signatures_match(sig_a, spiked) is False
    assert signatures_match(sig_a, spiked, max_mean_diff=1.5, max_channel_diff=16) is True

    # Non-multiple-of-3 byte buffer exercises direct byte fallback cleanly
    assert signatures_match(b"\x10\x20\x30\x40", b"\x12\x20\x30\x40", max_mean_diff=1.0, max_channel_diff=4) is True
    assert signatures_match(b"\x10\x20\x30\x40", b"\x19\x20\x30\x40", max_mean_diff=5.0, max_channel_diff=4) is False

    boxes = [
        OCRTextBox("  普通消息  ", Rect(10.0, 10.0, 80.0, 16.0), 0.9),
        OCRTextBox("  Unable to Quote retracted content  ", Rect(10.0, 40.0, 220.0, 16.0), 0.95),
    ]
    assert (
        find_box_matching_phrases(boxes, (p for p in ("不存在", "UNABLE TO QUOTE")))
        == "Unable to Quote retracted content"
    )
    assert find_box_matching_phrases(boxes, ("群聊名称", "设置备注")) is None


def test_estimate_vertical_shift_1d_to_2d_narrow_bubble_and_cross_side_card_alias() -> None:
    tall_area = Rect(300.0, 52.0, 780.0, 1627.0)

    # 1. Single narrow 1-band green bubble (45x36 out of 740px width) moved by odd (+173px) and even (-244px) shifts
    for expected_dy in (173, -244):
        f0 = Image.new("RGB", (1080, 1879), (30, 30, 31))
        ImageDraw.Draw(f0).rectangle((880, 600, 925, 636), fill=(68, 207, 141))
        f1 = Image.new("RGB", (1080, 1879), (30, 30, 31))
        ImageDraw.Draw(f1).rectangle(
            (880, 600 + expected_dy, 925, 636 + expected_dy), fill=(68, 207, 141)
        )
        assert (
            estimate_vertical_shift(
                compute_row_profile(f0, tall_area),
                compute_row_profile(f1, tall_area),
            )
            == expected_dy
        )

    # 2. Low-1D-variance balanced dark/bright split card (<0.4*n 1D variance) falls back cleanly to full 2D
    lm0 = Image.new("RGB", (1080, 1879), (80, 80, 80))
    dlm0 = ImageDraw.Draw(lm0)
    dlm0.rectangle((368, 420, 630, 720), fill=(30, 30, 30))
    dlm0.rectangle((631, 420, 893, 720), fill=(130, 130, 130))
    lm1 = Image.new("RGB", (1080, 1879), (80, 80, 80))
    dlm1 = ImageDraw.Draw(lm1)
    dlm1.rectangle((368, 539, 630, 839), fill=(30, 30, 30))
    dlm1.rectangle((631, 539, 893, 839), fill=(130, 130, 130))
    assert (
        estimate_vertical_shift(
            compute_row_profile(lm0, tall_area),
            compute_row_profile(lm1, tall_area),
        )
        == 119
    )

    # 3. Cross-side 300px tall card 1D alias (dy=-60 broad 1D plateau vs true 2D shift dy=+420)
    ca = Image.new("RGB", (1080, 1879), (30, 30, 31))
    dca = ImageDraw.Draw(ca)
    dca.rectangle((368, 200, 540, 500), fill=(90, 90, 95))
    dca.rectangle((368, 600, 480, 650), fill=(68, 207, 141))

    cb = Image.new("RGB", (1080, 1879), (30, 30, 31))
    dcb = ImageDraw.Draw(cb)
    dcb.rectangle((760, 140, 932, 440), fill=(120, 210, 140))
    dcb.rectangle((368, 620, 540, 920), fill=(90, 90, 95))
    dcb.rectangle((368, 1020, 480, 1070), fill=(68, 207, 141))
    assert (
        estimate_vertical_shift(
            compute_row_profile(ca, tall_area),
            compute_row_profile(cb, tall_area),
        )
        == 420
    )


def test_compute_region_signature_isolates_adjacent_panes_and_needs_english_refinement() -> None:
    from wechat_mcp.wechat_vision import _needs_english_ocr_refinement

    # 1. Tall composer_area (258pt high in 900x800): mutating message_area immediately above
    # (and up to the 4px top inset border) must yield exact byte-for-byte signature equality.
    tall_composer = Rect(300.0, 542.0, 600.0, 258.0)
    win_a = Image.new("RGB", (900, 800), (30, 30, 31))
    win_b = win_a.copy()
    draw_b = ImageDraw.Draw(win_b)
    draw_b.rectangle((300, 52, 899, 545), fill=(245, 250, 255))
    draw_b.rectangle((0, 0, 299, 799), fill=(255, 40, 40))
    sig_tall_a = compute_region_signature(win_a, tall_composer, grid_size=(64, 24), insets=(6, 4, 6, 6))
    sig_tall_b = compute_region_signature(win_b, tall_composer, grid_size=(64, 24), insets=(6, 4, 6, 6))
    assert len(sig_tall_a) == 64 * 24 * 3
    assert sig_tall_a == sig_tall_b

    # 2. Wide composer_area (1200pt wide in 1500x900 RGBA): mutating sidebar_list immediately to
    # the left (and up to the 6px left inset border) + message_area above yields exact byte equality.
    wide_composer = Rect(300.0, 722.0, 1200.0, 178.0)
    wide_a = Image.new("RGBA", (1500, 900), (245, 245, 247, 255))
    wide_b = wide_a.copy()
    draw_wb = ImageDraw.Draw(wide_b)
    draw_wb.rectangle((0, 0, 305, 899), fill=(12, 18, 240, 255))
    draw_wb.rectangle((300, 0, 1499, 725), fill=(20, 220, 90, 255))
    sig_wide_a = compute_region_signature(wide_a, wide_composer, grid_size=(64, 24), insets=(6, 4, 6, 6))
    sig_wide_b = compute_region_signature(wide_b, wide_composer, grid_size=(64, 24), insets=(6, 4, 6, 6))
    assert len(sig_wide_a) == 64 * 24 * 3
    assert sig_wide_a == sig_wide_b

    # 3. _needs_english_ocr_refinement matches Stage 1 + Stage 2 triggers exactly
    r = Rect(10.0, 10.0, 80.0, 16.0)
    for punct in ("…", "···", "——", "（）", "！", "＝"):
        assert _needs_english_ocr_refinement([OCRTextBox("你好", r, 0.9), OCRTextBox(punct, r, 0.8)]) is True
    assert _needs_english_ocr_refinement([OCRTextBox("请看 https：／／docs．qq.com/doc/Aob1", r, 0.8)]) is True
    assert _needs_english_ocr_refinement([OCRTextBox("   ", r, 0.8), OCRTextBox("你好？", r, 0.9)]) is False
    assert _needs_english_ocr_refinement([OCRTextBox("备注：无", r, 0.9), OCRTextBox("消息免打扰", r, 0.9)]) is False


@pytest.mark.parametrize("light_mode", [False, True])
@pytest.mark.parametrize(
    ("width", "height", "nav_x", "sidebar_x", "header_y", "composer_y", "banner_y", "drawer_x"),
    [
        # 500x444 hardware min: collapsed 76pt sidebar x ultra-short 52pt composer / ultra-tall 329pt composer / embedded drawer
        (500, 444, 60, 136, 51, 392, None, None),
        (500, 444, 60, 136, 51, 115, None, None),
        (500, 444, 60, 136, 51, 245, None, 220),
        # 720x560 half-screen: narrow 118pt sidebar, wide 422pt sidebar (>0.62W, narrow 240pt chat), and embedded drawer
        (720, 560, 60, 178, 51, 496, None, None),
        (720, 560, 60, 482, 51, 476, None, None),
        (720, 560, 60, 482, 51, 115, None, None),
        (720, 560, 60, 250, 51, 420, 94, 436),
        # 1024x768 standard desktop: pinned group announcement banner + tall composer (<0.34H) + ultra-wide sidebar
        (1024, 768, 60, 290, 52, 180, 96, None),
        (1024, 768, 60, 680, 52, 708, 108, None),
        (1024, 768, 60, 680, 52, 195, None, None),
        # 1050x460 wide letterbox: wide sidebar + ultra-short 60pt message_area
        (1050, 460, 60, 300, 51, 111, None, None),
        (1050, 460, 60, 810, 51, 404, None, None),
        # 1080x1879 tall portrait: tall composer (<0.34H = 638) + pinned banner + wide sidebar + ultra-short composer
        (1080, 1879, 60, 300, 52, 260, 98, None),
        (1080, 1879, 60, 840, 52, 1820, None, None),
        # 1920x1200 ultrawide: extreme 1350pt sidebar (>0.70W) x ultra-tall 1040pt composer
        (1920, 1200, 64, 1350, 54, 160, 104, None),
        (1920, 1200, 64, 1350, 54, 1142, None, None),
    ],
)
def test_detect_main_window_layout_internal_pane_resize_matrix(
    light_mode: bool,
    width: int,
    height: int,
    nav_x: int,
    sidebar_x: int,
    header_y: int,
    composer_y: int,
    banner_y: int | None,
    drawer_x: int | None,
) -> None:
    builder = _make_light_wechat_window if light_mode else make_dark_wechat_window
    img = builder(
        width=width,
        height=height,
        nav_x=nav_x,
        sidebar_x=sidebar_x,
        header_y=header_y,
        composer_y=composer_y,
        with_bubbles=True,
    )
    draw = ImageDraw.Draw(img)

    if banner_y is not None:
        # Full-width pinned group announcement / live voice banner below chat_header
        banner_fill = (242, 242, 244) if light_mode else (38, 38, 40)
        banner_line = (228, 228, 230) if light_mode else (52, 52, 54)
        draw.rectangle((sidebar_x + 1, header_y + 1, width - 1, banner_y - 1), fill=banner_fill)
        draw.line((sidebar_x + 1, banner_y, width - 1, banner_y), fill=banner_line)

    # Full-width QuoteChip inside narrow/tall composer_area must never hijack composer_y
    if height - composer_y >= 82 and width - sidebar_x >= 180:
        pill_fill = (236, 236, 238) if light_mode else (54, 54, 56)
        draw.rounded_rectangle(
            (sidebar_x + 16, composer_y + 16, width - 18, composer_y + 38),
            radius=4,
            fill=pill_fill,
        )

    if drawer_x is not None:
        # Right-side embedded Chat Info drawer vertical border inside chat_pane
        drawer_bg = (245, 245, 247) if light_mode else (38, 38, 40)
        drawer_edge = (222, 222, 224) if light_mode else (58, 58, 60)
        draw.rectangle((drawer_x + 1, header_y + 1, width - 1, composer_y - 1), fill=drawer_bg)
        draw.line((drawer_x, 0, drawer_x, height - 1), fill=drawer_edge)

    layout = detect_main_window_layout(img)
    assert layout.window_size == (width, height)
    assert abs(layout.nav_rail.width - nav_x) <= 2
    assert abs(layout.chat_pane.x - sidebar_x) <= 2
    assert layout.chat_header is not None
    assert layout.message_area is not None
    assert layout.composer_area is not None
    assert abs(layout.chat_header.height - header_y) <= 2
    assert abs(layout.composer_area.y - composer_y) <= 2

    # Also verify real WeChat 4.2.1's horizontally inset composer_y hairline
    # [sidebar_x + 10 .. width - 15] (erasing outer 1..9px and width-14..width-1 ends)
    bg_rgb = (250, 250, 250) if light_mode else (30, 30, 31)
    for cy_row in (composer_y, composer_y + 1):
        if 0 <= cy_row < height:
            draw.line((sidebar_x + 1, cy_row, sidebar_x + 9, cy_row), fill=bg_rgb)
            draw.line((width - 14, cy_row, width - 1, cy_row), fill=bg_rgb)
    inset_layout = detect_main_window_layout(img)
    assert inset_layout.composer_area is not None
    assert abs(inset_layout.composer_area.y - composer_y) <= 2


def test_estimate_vertical_shift_on_short_and_narrow_message_area() -> None:
    for area_w, area_h, true_dy in [(210, 62, 22), (240, 74, 28), (780, 66, -24)]:
        world = Image.new("RGB", (max(600, area_w + 40), 320), (30, 30, 31))
        dw = ImageDraw.Draw(world)
        dw.rectangle((48, 42, min(area_w - 30, 175), 68), fill=(47, 47, 48))
        dw.rectangle((max(52, area_w - 150), 86, area_w - 28, 114), fill=(68, 207, 141))
        dw.rectangle((48, 132, min(area_w - 24, 190), 166), fill=(58, 58, 62))

        base_y = 60
        frame_a = world.crop((0, base_y, area_w, base_y + area_h))
        frame_b = world.crop((0, base_y - true_dy, area_w, base_y - true_dy + area_h))
        rect = Rect(0.0, 0.0, float(area_w), float(area_h))
        prof_a = compute_row_profile(frame_a, rect)
        prof_b = compute_row_profile(frame_b, rect)
        est = estimate_vertical_shift(prof_a, prof_b, max_shift_ratio=0.72)
        assert abs(est - true_dy) <= 1


def test_capture_window_cgrect_null_and_window_sharing_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_vision as wv
    from wechat_mcp.wechat_errors import WeChatOperationError

    monkeypatch.setattr(wv.Quartz, "CGPreflightScreenCaptureAccess", lambda: True)

    recorded_rects: list[object] = []
    bounds = Rect(x=2999.0, y=1481.0, width=520.0, height=360.0)

    def fake_create_image(rect, _list_opt, _wid, _img_opt):
        recorded_rects.append(rect)
        return "FAKE_CG_IMAGE"

    monkeypatch.setattr(wv.Quartz, "CGWindowListCreateImage", fake_create_image)
    monkeypatch.setattr(
        wv,
        "cgimage_to_pil",
        lambda _cg: make_dark_wechat_window(width=1040, height=720),
    )

    snap = wv.capture_window(
        {"window_id": 42, "title": "Weixin", "bounds": bounds, "sharing_state": 1}
    )
    assert recorded_rects == [wv.Quartz.CGRectNull]
    assert snap.image_1x.size == (520, 360)
    assert snap.bounds == bounds

    # 1. Explicit sharing_state=0 in window_info fails immediately before CGWindowListCreateImage
    recorded_rects.clear()
    with pytest.raises(WeChatOperationError) as exc_info:
        wv.capture_window(
            {"window_id": 42, "title": "Weixin", "bounds": bounds, "sharing_state": 0}
        )
    assert exc_info.value.error_code == "window_sharing_disabled"
    assert exc_info.value.hint and "截图时隐藏当前窗口" in exc_info.value.hint
    assert recorded_rects == []

    # 2. Issue #28 path: list_wechat_windows omits sharing_state (3-key dict), CGWindowListCreateImage
    # returns an all-black frame, and live kCGWindowSharingState query confirms sharing=0.
    monkeypatch.setattr(
        wv,
        "cgimage_to_pil",
        lambda _cg: Image.new("RGB", (1040, 720), (0, 0, 0)),
    )
    monkeypatch.setattr(
        wv.Quartz,
        "CGWindowListCopyWindowInfo",
        lambda _opts, wid: [{"kCGWindowNumber": wid, "kCGWindowSharingState": 0}],
    )
    with pytest.raises(WeChatOperationError) as exc_black:
        wv.capture_window({"window_id": 99, "title": "Weixin", "bounds": bounds})
    assert exc_black.value.error_code == "window_sharing_disabled"
    assert exc_black.value.hint is not None

    # 3. When live kCGWindowSharingState is 1, a dark image is NOT misclassified as sharing=0.
    monkeypatch.setattr(
        wv.Quartz,
        "CGWindowListCopyWindowInfo",
        lambda _opts, wid: [{"kCGWindowNumber": wid, "kCGWindowSharingState": 1}],
    )
    dark_snap = wv.capture_window({"window_id": 99, "title": "Weixin", "bounds": bounds})
    assert dark_snap.image_1x.size == (520, 360)


def test_find_main_wechat_window_diagnoses_hidden_minimized_and_other_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_vision as wv
    from wechat_mcp.wechat_errors import WeChatOperationError

    # Even if a >=450x320 non-main auxiliary window is on screen, minimized main window
    # must raise window_minimized rather than mis-selecting the auxiliary window!
    aux_only = [
        {
            "window_id": 501,
            "title": "Some Detached Preview",
            "bounds": Rect(100.0, 100.0, 640.0, 480.0),
        }
    ]
    monkeypatch.setattr(wv, "list_wechat_windows", lambda _pid: aux_only)

    monkeypatch.setattr(
        wv, "_inspect_wechat_app_window_state", lambda _pid: (True, False, False)
    )
    with pytest.raises(WeChatOperationError) as e_hid:
        find_main_wechat_window(777)
    assert e_hid.value.error_code == "app_hidden"

    monkeypatch.setattr(
        wv, "_inspect_wechat_app_window_state", lambda _pid: (False, True, False)
    )
    with pytest.raises(WeChatOperationError) as e_min:
        find_main_wechat_window(777)
    assert e_min.value.error_code == "window_minimized"

    monkeypatch.setattr(
        wv, "_inspect_wechat_app_window_state", lambda _pid: (False, False, True)
    )
    with pytest.raises(WeChatOperationError) as e_sp:
        find_main_wechat_window(777)
    assert e_sp.value.error_code == "window_on_other_space"

    # When no hidden/minimized/other-space main window exists, fallback candidate selection still works.
    monkeypatch.setattr(
        wv, "_inspect_wechat_app_window_state", lambda _pid: (False, False, False)
    )
    chosen = find_main_wechat_window(777)
    assert chosen["window_id"] == 501


def test_capture_window_screencapture_fallback_on_nil_or_timeout_and_sharing_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    from pathlib import Path
    import subprocess
    import threading
    import wechat_mcp.wechat_vision as wv
    from wechat_mcp.wechat_errors import WeChatOperationError

    monkeypatch.setattr(wv.Quartz, "CGPreflightScreenCaptureAccess", lambda: True)
    monkeypatch.delenv("WECHAT_MCP_CAPTURE_BACKEND", raising=False)
    bounds = Rect(x=42.0, y=67.0, width=260.0, height=180.0)

    # 1. Verify _capture_cgimage_via_screencapture decodes PNG into in-memory CGImage and unlinks temp file
    created_tmp_paths: list[Path] = []

    def fake_screencapture_run(cmd, **_kwargs):
        out_png = Path(cmd[-1])
        created_tmp_paths.append(out_png)
        img = Image.new("RGB", (520, 360), (24, 92, 168))
        img.save(out_png, format="PNG")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wv.subprocess, "run", fake_screencapture_run)
    cg_from_png = wv._capture_cgimage_via_screencapture(239)
    assert cg_from_png is not None
    assert len(created_tmp_paths) == 1
    assert not created_tmp_paths[0].exists()
    decoded_pil = wv.cgimage_to_pil(cg_from_png)
    assert decoded_pil.size == (520, 360)
    r0, g0, b0 = decoded_pil.getpixel((10, 10))
    assert abs(r0 - 24) <= 2 and abs(g0 - 92) <= 2 and abs(b0 - 168) <= 2

    # 2. CGWindowListCreateImage returns None on sharable window -> sticky fallback to screencapture
    wv._reset_capture_backend_state()
    cg_calls = 0

    def nil_cgwindow(*_args):
        nonlocal cg_calls
        cg_calls += 1
        return None

    monkeypatch.setattr(wv.Quartz, "CGWindowListCreateImage", nil_cgwindow)
    monkeypatch.setattr(
        wv.Quartz,
        "CGWindowListCopyWindowInfo",
        lambda _opts, wid: [{"kCGWindowNumber": wid, "kCGWindowSharingState": 1}],
    )
    snap1 = wv.capture_window({"window_id": 239, "title": "Weixin", "bounds": bounds})
    snap2 = wv.capture_window({"window_id": 239, "title": "Weixin", "bounds": bounds})
    assert snap1.image_1x.size == (260, 180)
    assert snap2.image_1x.size == (260, 180)
    # Second call used sticky screencapture backend without calling CGWindowListCreateImage again
    assert cg_calls == 1
    assert len(created_tmp_paths) == 3

    # 3. CGWindowListCreateImage hangs past probe timeout -> fast failover without 30s block
    wv._reset_capture_backend_state()
    release_evt = threading.Event()
    monkeypatch.setattr(wv, "_CGWINDOW_PROBE_TIMEOUT_SEC", 0.05)

    def hanging_cgwindow(*_args):
        release_evt.wait(timeout=0.5)
        return None

    monkeypatch.setattr(wv.Quartz, "CGWindowListCreateImage", hanging_cgwindow)
    try:
        snap_timeout = wv.capture_window(
            {"window_id": 239, "title": "Weixin", "bounds": bounds}
        )
        assert snap_timeout.image_1x.size == (260, 180)
        assert wv._cgwindow_backend_state == "fallback_screencapture"
    finally:
        release_evt.set()

    # 4. kCGWindowSharingState == 0 still raises window_sharing_disabled without invoking screencapture
    wv._reset_capture_backend_state()
    sc_before = len(created_tmp_paths)
    monkeypatch.setattr(wv.Quartz, "CGWindowListCreateImage", lambda *_a: None)
    monkeypatch.setattr(
        wv.Quartz,
        "CGWindowListCopyWindowInfo",
        lambda _opts, wid: [{"kCGWindowNumber": wid, "kCGWindowSharingState": 0}],
    )
    with pytest.raises(WeChatOperationError) as exc_sh0:
        wv.capture_window({"window_id": 239, "title": "Weixin", "bounds": bounds})
    assert exc_sh0.value.error_code == "window_sharing_disabled"
    assert len(created_tmp_paths) == sc_before
    wv._reset_capture_backend_state()
    assert os.environ.get("WECHAT_MCP_CAPTURE_BACKEND") is None


def test_crop_cgimage_prevents_page_aligned_subimage_vision_sigbus_and_refine_english_toggle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import sys
    from types import SimpleNamespace
    import Quartz
    import wechat_mcp.wechat_vision as wv

    # 1. Subprocess test with real CoreGraphics + Vision on page-aligned PNG sizes
    #    (1600x1280x4 = 8,192,000 = 500 * 16,384 ARM64 VM pages) and a bottom-right sub-crop
    #    (x=482 > 0, y + sub_h == h) where raw CGImageCreateWithImageInRect previously overread
    #    into an unmapped page inside CIImage/VisionCore and crashed with SIGBUS (-10).
    probe_code = """
import io
from PIL import Image, ImageDraw
import Quartz, Vision
from wechat_mcp.wechat_vision import crop_cgimage, materialize_cgimage

for w, h in ((1024, 1024), (1600, 1280)):
    im = Image.new("RGBA", (w, h), (30, 30, 32, 255))
    d = ImageDraw.Draw(im)
    d.rectangle((520, 420, 760, 456), fill=(235, 235, 240, 255))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    raw_png = buf.getvalue()
    prov = Quartz.CGDataProviderCreateWithData(None, raw_png, len(raw_png), None)
    png_cg = Quartz.CGImageCreateWithPNGDataProvider(prov, None, False, Quartz.kCGRenderingIntentDefault)
    mat_cg = materialize_cgimage(png_cg)
    sub_w, sub_h = w - 482, h - 372
    sub_cg = crop_cgimage(mat_cg, 482, 372, sub_w, sub_h)
    assert sub_cg is not None
    assert int(Quartz.CGImageGetBytesPerRow(sub_cg)) == sub_w * 4
    req = Vision.VNRecognizeTextRequest.alloc().init()
    req.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    req.setRecognitionLanguages_(["zh-Hans", "zh-Hant", "en-US"])
    handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(sub_cg, None)
    ok, err = handler.performRequests_error_([req], None)
    assert ok, err
"""
    proc = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        timeout=25,
    )
    assert proc.returncode == 0, (
        f"Subprocess failed with rc={proc.returncode}: stderr={proc.stderr}"
    )

    # 2. Verify ocr_region(..., refine_english=False) skips auxiliary en-US pass even on ASCII text
    def make_obs(text: str, conf: float = 0.75) -> object:
        cand = SimpleNamespace(string=lambda: text, confidence=lambda: conf)
        bb = SimpleNamespace(
            origin=SimpleNamespace(x=0.1, y=0.2),
            size=SimpleNamespace(width=0.6, height=0.2),
        )
        return SimpleNamespace(topCandidates_=lambda _n: [cand], boundingBox=lambda: bb)

    performed_langs: list[list[str]] = []

    class SpyReq:
        def __init__(self) -> None:
            self.langs: list[str] = []
            self._res: list[object] = []

        @classmethod
        def alloc(cls) -> SpyReq:
            return cls()

        def init(self) -> SpyReq:
            return self

        def setRecognitionLevel_(self, _lvl: object) -> None:
            pass

        def setRecognitionLanguages_(self, langs: list[str]) -> None:
            self.langs = list(langs)

        def setUsesLanguageCorrection_(self, _flag: bool) -> None:
            pass

        def results(self) -> list[object]:
            return self._res

    class SpyHandler:
        @classmethod
        def alloc(cls) -> SpyHandler:
            return cls()

        def initWithCGImage_options_(self, _cg: object, _opts: object) -> SpyHandler:
            return self

        def performRequests_error_(
            self, reqs: list[SpyReq], _err: object
        ) -> tuple[bool, None]:
            for r in reqs:
                performed_langs.append(list(r.langs))
                r._res = [
                    make_obs(
                        "https://example.com/a"
                        if r.langs == ["en-US"]
                        else "https://example.com/o"
                    )
                ]
            return True, None

    cs = Quartz.CGColorSpaceCreateDeviceRGB()
    raw = b"\x20\x20\x20\xff" * 64
    provider = Quartz.CGDataProviderCreateWithData(None, raw, len(raw), None)
    cg_img = Quartz.CGImageCreate(
        8, 8, 8, 32, 32, cs, Quartz.kCGImageAlphaLast, provider, None, False, 0
    )
    snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 100.0, 80.0),
        cg_image=cg_img,
        image_1x=Image.new("RGB", (100, 80), (32, 32, 32)),
    )
    monkeypatch.setattr(wv.Vision, "VNRecognizeTextRequest", SpyReq)
    monkeypatch.setattr(wv.Vision, "VNImageRequestHandler", SpyHandler)

    boxes_no_en = wv.ocr_region(snap, refine_english=False)
    assert [b.text for b in boxes_no_en] == ["https://example.com/o"]
    assert performed_langs == [["zh-Hans", "zh-Hant", "en-US"]]

    performed_langs.clear()
    boxes_with_en = wv.ocr_region(snap, refine_english=True)
    assert [b.text for b in boxes_with_en] == ["https://example.com/a"]
    assert performed_langs == [["zh-Hans", "zh-Hant", "en-US"], ["en-US"]]

    # 3. ExtendedSRGB (3-component float HDR color space where 8-bit CGBitmapContextCreate
    #    returns None unless retried with DeviceRGB) still materializes to tight sub_w * 4 stride!
    ext_cs = Quartz.CGColorSpaceCreateWithName(Quartz.kCGColorSpaceExtendedSRGB)
    if ext_cs is not None:
        raw_64 = b"\x20\x40\x60\xff" * (64 * 64)
        ext_prov = Quartz.CGDataProviderCreateWithData(None, raw_64, len(raw_64), None)
        ext_cg = Quartz.CGImageCreate(
            64,
            64,
            8,
            32,
            64 * 4,
            ext_cs,
            Quartz.kCGBitmapByteOrder32Little | Quartz.kCGImageAlphaPremultipliedFirst,
            ext_prov,
            None,
            False,
            Quartz.kCGRenderingIntentDefault,
        )
        ext_crop = wv.crop_cgimage(ext_cg, 16, 16, 48, 48)
        assert ext_crop is not None
        assert int(Quartz.CGImageGetBytesPerRow(ext_crop)) == 48 * 4


def test_detect_main_window_layout_supports_wechat42_484pt_collapsed_60pt_sidebar() -> None:
    dark_img = make_dark_wechat_window(484, 680, nav_x=60, sidebar_x=120, header_y=52, composer_y=530)
    light_img = Image.new("RGB", (484, 680), (237, 237, 237))
    draw = ImageDraw.Draw(light_img)
    draw.rectangle((0, 0, 59, 679), fill=(224, 224, 226))
    draw.rectangle((60, 0, 119, 679), fill=(230, 230, 232))
    draw.line((120, 0, 120, 679), fill=(216, 216, 218), width=1)
    draw.line((120, 52, 483, 52), fill=(216, 216, 218), width=1)
    draw.line((120, 530, 483, 530), fill=(216, 216, 218), width=1)
    # 38px square avatar at x=71..109 inside the 60pt collapsed sidebar
    draw.rectangle((71, 70, 108, 107), fill=(80, 130, 210))

    for img in (dark_img, light_img):
        lay = detect_main_window_layout(img)
        assert lay.nav_rail == Rect(0.0, 0.0, 60.0, 680.0)
        assert lay.sidebar_search_bar.x == 60.0
        assert lay.sidebar_search_bar.width == 60.0
        assert abs(lay.sidebar_search_bar.height - 52.0) <= 2.0
        assert lay.sidebar_list.x == 60.0 and lay.sidebar_list.width == 60.0
        assert lay.chat_header is not None
        assert lay.chat_header.x == 120.0 and lay.chat_header.width == 364.0
        assert lay.docked_panel is None


def test_screencapture_parent_child_union_cropping_and_crop_window_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path
    import subprocess
    import Quartz
    import wechat_mcp.wechat_vision as wv

    monkeypatch.setattr(wv.Quartz, "CGPreflightScreenCaptureAccess", lambda: True)
    monkeypatch.setenv("WECHAT_MCP_CAPTURE_BACKEND", "screencapture")

    parent_bounds = Rect(840.0, 0.0, 1080.0, 1080.0)
    menu_bounds = Rect(978.0, 32.0, 315.0, 689.0)
    overhang_bounds = Rect(978.0, 500.0, 315.0, 689.0)

    def make_union_png(union_rect: Rect, child_rect: Rect, out_png: Path) -> None:
        w2 = int(round(union_rect.width * 2))
        h2 = int(round(union_rect.height * 2))
        canvas = Image.new("RGB", (w2, h2), (240, 20, 20))
        d = ImageDraw.Draw(canvas)
        cx0 = int(round((child_rect.x - union_rect.x) * 2))
        cy0 = int(round((child_rect.y - union_rect.y) * 2))
        cx1 = cx0 + int(round(child_rect.width * 2))
        cy1 = cy0 + int(round(child_rect.height * 2))
        d.rectangle((cx0, cy0, cx1 - 1, cy1 - 1), fill=(18, 210, 88))
        canvas.save(out_png, format="PNG")

    active_child = {"bounds": menu_bounds}
    ws_queries = {"count": 0}

    def fake_run(cmd, **_kwargs):
        out_png = Path(cmd[-1])
        u = wv.rect_union(parent_bounds, active_child["bounds"])
        make_union_png(u, active_child["bounds"], out_png)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def fake_window_info(_opts, wid):
        ws_queries["count"] += 1
        cb = active_child["bounds"]
        child_entry = {
            "kCGWindowNumber": 98065,
            "kCGWindowOwnerPID": 777,
            "kCGWindowLayer": 101,
            "kCGWindowAlpha": 1.0,
            "kCGWindowSharingState": 1,
            "kCGWindowName": "",
            "kCGWindowBounds": {
                "X": cb.x,
                "Y": cb.y,
                "Width": cb.width,
                "Height": cb.height,
            },
        }
        parent_entry = {
            "kCGWindowNumber": 98000,
            "kCGWindowOwnerPID": 777,
            "kCGWindowLayer": 0,
            "kCGWindowAlpha": 1.0,
            "kCGWindowSharingState": 1,
            "kCGWindowName": "WeChat (Window)",
            "kCGWindowBounds": {
                "X": parent_bounds.x,
                "Y": parent_bounds.y,
                "Width": parent_bounds.width,
                "Height": parent_bounds.height,
            },
        }
        if wid == 98065:
            return [child_entry]
        return [child_entry, parent_entry]

    monkeypatch.setattr(wv.subprocess, "run", fake_run)
    monkeypatch.setattr(wv.Quartz, "CGWindowListCopyWindowInfo", fake_window_info)

    # 1. Menu inside parent (2160x2160 union -> exact 630x1378 CGImage & 315x689 1x)
    snap_in = wv.capture_window(
        {"window_id": 98065, "title": "", "bounds": menu_bounds, "layer": 101}
    )
    assert int(Quartz.CGImageGetWidth(snap_in.cg_image)) == 630
    assert int(Quartz.CGImageGetHeight(snap_in.cg_image)) == 1378
    assert snap_in.image_1x.size == (315, 689)
    r_mid, g_mid, b_mid = snap_in.image_1x.getpixel((150, 300))
    assert r_mid < 40 and g_mid > 190 and b_mid < 110

    # 2. Menu overhanging below parent (2160x2378 union -> exact 630x1378 CGImage)
    active_child["bounds"] = overhang_bounds
    snap_over = wv.capture_window(
        {"window_id": 98065, "title": "", "bounds": overhang_bounds, "layer": 101}
    )
    assert int(Quartz.CGImageGetWidth(snap_over.cg_image)) == 630
    assert int(Quartz.CGImageGetHeight(snap_over.cg_image)) == 1378
    assert snap_over.image_1x.size == (315, 689)
    r_bot, g_bot, b_bot = snap_over.image_1x.getpixel((150, 650))
    assert r_bot < 40 and g_bot > 190

    # 3. Exact-size capture fast-paths without querying WindowServer
    def fake_exact_run(cmd, **_kwargs):
        out_png = Path(cmd[-1])
        Image.new("RGB", (630, 1378), (40, 80, 160)).save(out_png, format="PNG")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wv.subprocess, "run", fake_exact_run)
    q_before = ws_queries["count"]
    snap_exact = wv.capture_window(
        {"window_id": 98065, "title": "", "bounds": menu_bounds, "layer": 101}
    )
    assert ws_queries["count"] == q_before
    assert snap_exact.image_1x.size == (315, 689)

    # 4. crop_window_snapshot crops both @2x CGImage and @1x PIL image with global bounds offset
    sub_snap = wv.crop_window_snapshot(snap_in, Rect(10.0, 20.0, 120.0, 200.0))
    assert sub_snap.bounds == Rect(988.0, 52.0, 120.0, 200.0)
    assert sub_snap.image_1x.size == (120, 200)
    assert int(Quartz.CGImageGetWidth(sub_snap.cg_image)) == 240
    assert int(Quartz.CGImageGetHeight(sub_snap.cg_image)) == 400
    assert sub_snap.to_screen_point(5.0, 7.0) == (993.0, 59.0)


@pytest.mark.parametrize("light_mode", [False, True])
def test_detect_main_window_layout_supports_4pane_docked_split_view(
    light_mode: bool,
) -> None:
    builder = _make_light_wechat_window if light_mode else make_dark_wechat_window
    base_3pane = builder(
        width=884,
        height=687,
        nav_x=60,
        sidebar_x=300,
        header_y=52,
        composer_y=487,
        with_bubbles=True,
    )
    full = Image.new("RGB", (1332, 687), (255, 255, 255) if light_mode else (28, 28, 30))
    full.paste(base_3pane, (0, 0))
    draw = ImageDraw.Draw(full)
    sash_rgb = (212, 212, 215) if light_mode else (74, 74, 76)
    tab_bg = (236, 236, 238) if light_mode else (36, 36, 38)
    page_bg = (255, 255, 255) if light_mode else (24, 24, 26)
    draw.rectangle((884, 0, 887, 686), fill=sash_rgb)
    draw.rectangle((888, 0, 1331, 46), fill=tab_bg)
    draw.rectangle((888, 47, 1331, 686), fill=page_bg)

    # 1. Active chat + docked right split-view browser panel
    lay = detect_main_window_layout(full)
    assert lay.window_size == (1332, 687)
    assert abs(lay.nav_rail.width - 60.0) <= 2.0
    assert abs(lay.chat_pane.x - 300.0) <= 2.0
    assert abs(lay.chat_pane.right - 884.0) <= 2.0
    assert lay.docked_panel is not None
    assert abs(lay.docked_panel.x - 888.0) <= 2.0
    assert abs(lay.docked_panel.right - 1332.0) <= 2.0
    assert lay.chat_header is not None and abs(lay.chat_header.height - 52.0) <= 2.0
    assert abs(lay.chat_header.width - lay.chat_pane.width) <= 1.0
    assert lay.message_area is not None and abs(lay.message_area.width - lay.chat_pane.width) <= 1.0
    assert lay.composer_area is not None and abs(lay.composer_area.y - 487.0) <= 2.0

    # 2. Active chat + coexisting 284pt embedded Chat Info drawer (600..884) + docked panel (888..1332)
    with_drawer = full.copy()
    dd = ImageDraw.Draw(with_drawer)
    drawer_bg = (245, 245, 247) if light_mode else (38, 38, 40)
    drawer_edge = (220, 220, 222) if light_mode else (58, 58, 60)
    dd.rectangle((601, 0, 883, 686), fill=drawer_bg)
    dd.line((600, 0, 600, 686), fill=drawer_edge)
    lay_dr = detect_main_window_layout(with_drawer)
    assert lay_dr.docked_panel is not None
    assert abs(lay_dr.chat_pane.right - 884.0) <= 2.0
    assert abs(lay_dr.docked_panel.x - 888.0) <= 2.0

    # 3. Composer-less central pane (e.g. embedded Moments feed in 300..884) + docked panel (888..1332)
    moments_split = full.copy()
    md = ImageDraw.Draw(moments_split)
    feed_bg = (255, 255, 255) if light_mode else (25, 25, 25)
    md.rectangle((301, 0, 883, 686), fill=feed_bg)
    md.rectangle((301, 0, 883, 210), fill=(52, 62, 76))
    lay_mom = detect_main_window_layout(moments_split)
    assert abs(lay_mom.chat_pane.x - 300.0) <= 2.0
    assert abs(lay_mom.chat_pane.right - 884.0) <= 2.0
    assert lay_mom.docked_panel is not None
    assert abs(lay_mom.docked_panel.x - 888.0) <= 2.0
    assert lay_mom.chat_header is None and lay_mom.composer_area is None


def test_horizontal_ink_bounds_bevel_inset_and_banded_seam_wider_replacement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_vision as vis_mod
    from wechat_mcp.wechat_errors import (
        WindowCaptureError,
        find_structured_runtime_error,
        find_wechat_operation_error,
    )

    for is_light in (False, True):
        bg = (250, 250, 250) if is_light else (30, 30, 31)
        bevel = (224, 224, 226) if is_light else (74, 74, 77)
        fg = (25, 25, 25) if is_light else (228, 228, 232)
        im = Image.new("RGB", (1920, 1039), bg)
        dr = ImageDraw.Draw(im)
        # macOS top-edge window highlight bevel at y=0..3 across entire width
        dr.rectangle((0, 0, 1919, 3), fill=bevel)
        # Short header title ink at x=312..398
        dr.rectangle((312, 16, 398, 32), fill=fg)
        # Far-right action icon >96pt away at x=1740..1762
        dr.rectangle((1740, 18, 1762, 32), fill=fg)

        title_reg = Rect(306.0, 2.0, 1479.0, 48.0)
        cropped, raw_right = vis_mod.find_horizontal_ink_bounds(
            im, title_reg, max_width=620.0
        )
        assert cropped.x == 306.0 and cropped.y == 2.0 and cropped.height == 48.0
        assert 398.0 <= raw_right <= 402.0
        assert cropped.width == 160.0

    # Banded OCR custom min_height=620 + seam wider-box replacement
    tall_im = Image.new("RGB", (300, 960), (47, 47, 48))
    td = ImageDraw.Draw(tall_im)
    for ry in range(80, 920, 64):
        td.rectangle((116, ry, 230, ry + 14), fill=(225, 225, 228))
    tall_snap = WindowSnapshot(
        window_id=9,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 300.0, 960.0),
        cg_image=object(),
        image_1x=tall_im,
    )
    band_calls: list[Rect] = []

    def fake_band_ocr(_s: WindowSnapshot, reg: Rect | None = None) -> list[OCRTextBox]:
        assert reg is not None
        band_calls.append(reg)
        if len(band_calls) == 1:
            # Upper band ends at 52 + 360 = 412; seam with band 2 is [328..412] (mid=370)
            return [OCRTextBox("WeixinClawBot", Rect(116.0, 356.0, 96.0, 16.0), 0.92)]
        if len(band_calls) == 2:
            return [
                OCRTextBox("WeixinClawBot AI", Rect(116.0, 356.0, 122.0, 16.0), 0.98)
            ]
        return []

    banded_out = vis_mod.ocr_region_banded(
        tall_snap,
        Rect(114.0, 52.0, 182.0, 908.0),
        band_height=360.0,
        overlap=84.0,
        min_height=620.0,
        ocr_fn=fake_band_ocr,
    )
    assert len(band_calls) >= 3
    assert [b.text for b in banded_out] == ["WeixinClawBot AI"]

    # Structured WindowCaptureError diagnostics when window sits off-screen
    monkeypatch.setattr(vis_mod, "_configured_capture_backend", lambda: "screencapture")
    monkeypatch.setattr(
        vis_mod, "_capture_cgimage_via_screencapture", lambda _wid, _b: None
    )
    monkeypatch.setattr(
        vis_mod,
        "_query_window_info_entry",
        lambda _wid: {"kCGWindowNumber": 77, "kCGWindowSharingState": 1},
    )
    monkeypatch.setattr(
        vis_mod,
        "get_active_display_bounds",
        lambda: [Rect(0.0, 0.0, 1920.0, 1080.0)],
    )
    with pytest.raises(WindowCaptureError) as cap_exc:
        vis_mod._capture_window_cgimage(77, Rect(1967.0, 1083.0, 368.0, 296.0))
    assert cap_exc.value.error_code == "window_capture_failed"
    assert cap_exc.value.extra["capture_failure_reason"] == "window_offscreen"
    assert find_wechat_operation_error(cap_exc.value) is None
    assert find_structured_runtime_error(cap_exc.value) is cap_exc.value






