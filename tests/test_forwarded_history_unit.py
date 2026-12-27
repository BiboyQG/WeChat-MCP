from __future__ import annotations

from typing import Any

import anyio
from mcp import Client
from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot, paint_text_box
import wechat_mcp.edit_chat_info_utils as edit_mod
import wechat_mcp.fetch_messages_by_chat_utils as fetch_mod
from wechat_mcp.fetch_messages_by_chat_utils import (
    ChatMessage,
    LocatedChatMessage,
    detect_message_bubbles,
    fuse_bubbles_and_ocr_located,
    merge_older_messages_with_alignment,
)
import wechat_mcp.forwarded_messages_utils as fwd_mod
from wechat_mcp.forwarded_messages_utils import (
    DetectedForwardedCard,
    ForwardedExpansionResult,
    ForwardedSubMessage,
    compute_safe_card_click_point,
    detect_forwarded_card,
    detect_popup_content_area,
    expand_forwarded_card,
    has_card_footer_hairline,
    merge_newer_forwarded_messages,
    parse_popup_frame_entries,
)
import wechat_mcp.mcp_server as server_mod
import wechat_mcp.wechat_vision as vision_mod
from wechat_mcp.wechat_vision import (
    MainWindowLayout,
    OCRTextBox,
    Rect,
    WindowSnapshot,
    is_chat_history_window_title,
    is_excluded_main_window_title,
)


def _draw_forwarded_card_on_canvas(
    img: Image.Image,
    card_rect: Rect,
    *,
    light_mode: bool = False,
    green_bubble: bool = False,
    draw_hairline: bool = True,
    bright_thick_divider: bool = False,
    bright_preview: bool = False,
    bright_footer: bool = False,
    tight_footer: bool = False,
    title_lines: list[str] | None = None,
    preview_lines: list[str] | None = None,
    footer_label: str = "Chat History",
) -> list[OCRTextBox]:
    """
    Paint a realistic forwarded `Chat History` card (or negative-control bubble) onto `img`
    and return the synthetic `OCRTextBox` list inside `card_rect`.
    """
    t_lines = title_lines if title_lines is not None else ["Chat History for Saved Groups"]
    p_lines = (
        preview_lines
        if preview_lines is not None
        else ["Alice: Are you coming to class?", "Bob: See you after lecture"]
    )
    draw = ImageDraw.Draw(img)
    x0, y0 = int(card_rect.x), int(card_rect.y)
    x1, y1 = int(card_rect.right), int(card_rect.bottom)

    if green_bubble:
        surf = (149, 236, 105) if light_mode else (58, 181, 74)
    else:
        surf = (255, 255, 255) if light_mode else (44, 44, 46)
    draw.rounded_rectangle((x0, y0, x1 - 1, y1 - 1), radius=6, fill=surf)

    primary_rgb = (24, 24, 26) if light_mode else (232, 232, 235)
    secondary_rgb = (148, 148, 152) if light_mode else (118, 118, 122)

    boxes: list[OCRTextBox] = []
    cy = float(y0 + 10)
    max_text_w = max(24.0, card_rect.width - 24.0)

    for tl in t_lines:
        tw = min(max_text_w, max(36.0, len(tl) * 6.8))
        tr = Rect(float(x0 + 12), cy, tw, 15.0)
        paint_text_box(img, tr, primary_rgb)
        boxes.append(OCRTextBox(tl, tr, 0.99))
        cy += 18.0

    cy += 2.0
    for pl in p_lines:
        pw = min(max_text_w, max(28.0, len(pl) * 6.2))
        pr = Rect(float(x0 + 12), cy, pw, 13.0)
        paint_text_box(img, pr, primary_rgb if bright_preview else secondary_rgb)
        boxes.append(OCRTextBox(pl, pr, 0.98))
        cy += 16.0

    fy = (cy + 1.0) if tight_footer else max(cy + 10.0, float(y1 - 20))
    divider_y = int(fy - 6)
    if bright_thick_divider:
        draw.rectangle(
            (x0 + 10, divider_y - 2, x1 - 11, divider_y + 3),
            fill=primary_rgb,
        )
    elif draw_hairline:
        hair_rgb = (241, 241, 241) if light_mode else (56, 56, 58)
        draw.line((x0 + 10, divider_y, x1 - 11, divider_y), fill=hair_rgb)

    fw = min(max_text_w, max(34.0, len(footer_label) * 5.8))
    fr = Rect(float(x0 + 12), fy, fw, 12.0)
    paint_text_box(img, fr, primary_rgb if bright_footer else secondary_rgb)
    boxes.append(OCRTextBox(footer_label, fr, 0.98))
    return boxes


def _make_popup_window_image(
    width: int = 520,
    height: int = 620,
    *,
    light_mode: bool = False,
) -> tuple[Image.Image, Rect]:
    """Create a synthetic `Chat History` viewer popup window with a 50pt title bar."""
    bg = (245, 245, 245) if light_mode else (30, 30, 31)
    hdr_bg = (237, 237, 237) if light_mode else (38, 38, 40)
    div_rgb = (221, 221, 221) if light_mode else (52, 52, 54)
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width - 1, 49), fill=hdr_bg)
    draw.line((0, 50, width - 1, 50), fill=div_rgb)
    return img, detect_popup_content_area(img)


def test_window_title_exclusion_protects_main_window_and_chat_info_drawer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert is_chat_history_window_title("Chat History")
    assert is_chat_history_window_title("Chat History for Saved Groups")
    assert is_chat_history_window_title("Chat History for Alice and Bob")
    assert is_chat_history_window_title("聊天记录")
    assert is_chat_history_window_title("Scabbards 和朱尧的聊天记录")
    assert is_chat_history_window_title("群聊的聊天記錄")
    assert not is_chat_history_window_title("WeChat")
    assert not is_chat_history_window_title("Chat History Discussion Group")

    assert is_excluded_main_window_title("Moments")
    assert is_excluded_main_window_title("朋友圈")
    assert is_excluded_main_window_title("Chat History for Saved Groups")
    assert is_excluded_main_window_title("Scabbards 和朱尧的聊天记录")
    assert not is_excluded_main_window_title("Weixin")

    # Even if a user-maximized Chat History popup has larger pixel area than the main WeChat
    # window, find_main_wechat_window must skip it and return the real main window.
    monkeypatch.setattr(
        vision_mod,
        "list_wechat_windows",
        lambda _pid: [
            {
                "window_id": 9001,
                "title": "Scabbards 和朱尧的聊天记录",
                "bounds": Rect(40.0, 40.0, 1280.0, 920.0),
                "layer": 0,
            },
            {
                "window_id": 1001,
                "title": "Weixin",
                "bounds": Rect(120.0, 80.0, 960.0, 760.0),
                "layer": 0,
            },
        ],
    )
    chosen = vision_mod.find_main_wechat_window(4321)
    assert chosen["window_id"] == 1001

    # edit_chat_info_utils._capture_open_drawer must also ignore open Chat History windows
    # without capturing or OCR-ing the Chat History viewer window.
    main_img = make_dark_wechat_window(
        960, 760, nav_x=60, sidebar_x=300, header_y=51, composer_y=560
    )
    main_snap = make_snapshot(
        main_img, Rect(120.0, 80.0, 960.0, 760.0), window_id=1001, title="Weixin"
    )
    layout = vision_mod.detect_main_window_layout(main_img)
    overlay_captures: list[int] = []
    monkeypatch.setattr(
        edit_mod,
        "list_wechat_overlay_windows",
        lambda *_a, **_kw: [
            {
                "window_id": 9001,
                "title": "Chat History for Saved Groups",
                "bounds": Rect(760.0, 80.0, 320.0, 680.0),
                "layer": 0,
            }
        ],
    )
    monkeypatch.setattr(
        edit_mod,
        "capture_window",
        lambda w: overlay_captures.append(w["window_id"]) or main_snap,
    )
    monkeypatch.setattr(edit_mod, "ocr_region", lambda *_a, **_kw: [])
    assert (
        edit_mod._capture_open_drawer(
            4321,
            pre_overlay_ids=set(),
            main_snap=main_snap,
            chat_pane_x=layout.chat_pane.x,
        )
        is None
    )
    assert overlay_captures == []


def test_detect_forwarded_card_themes_locales_wrapped_titles_and_false_positives() -> None:
    msg_area = Rect(300.0, 51.0, 660.0, 500.0)

    # 1. Dark Mode cross-locale card: Chinese title + English footer + colon-less preview line
    dark_img = Image.new("RGB", (960, 760), (30, 30, 31))
    dark_rect = Rect(368.0, 110.0, 244.0, 118.0)
    dark_boxes = _draw_forwarded_card_on_canvas(
        dark_img,
        dark_rect,
        light_mode=False,
        title_lines=["Scabbards 和朱尧的聊天记录"],
        preview_lines=[
            "Scabbards：【腾讯文档】",
            "OurMethod https://docs.qq.com/doc/DVmNX",
        ],
        footer_label="Chat History",
    )
    dark_loc = LocatedChatMessage(
        sender="OTHER",
        text="\n".join(b.text for b in dark_boxes),
        bubble_rect=dark_rect,
        line_boxes=tuple(dark_boxes),
    )
    det_dark = detect_forwarded_card(dark_loc, dark_img, msg_area)
    assert det_dark is not None
    assert det_dark.title == "Scabbards 和朱尧的聊天记录"
    assert det_dark.title_line_count == 1
    assert msg_area.contains_point(*det_dark.click_point)

    # 2. Light Mode 2x->1x BILINEAR downsampled 0.5pt hairline (`RGB(232)` over `RGB(255)`)
    #    with a 2-line wrapped English title and Chinese footer (`聊天记录`)
    hi_w, hi_h = 960 * 2, 760 * 2
    light_2x = Image.new("RGB", (hi_w, hi_h), (245, 245, 245))
    d2 = ImageDraw.Draw(light_2x)
    l_rect = Rect(640.0, 140.0, 248.0, 134.0)
    d2.rounded_rectangle(
        (
            int(l_rect.x * 2),
            int(l_rect.y * 2),
            int(l_rect.right * 2) - 1,
            int(l_rect.bottom * 2) - 1,
        ),
        radius=12,
        fill=(255, 255, 255),
    )
    # Single 1px physical hairline in 2x Retina space -> 0.5pt blended hairline after BILINEAR 1x!
    div_y_1x = 246
    d2.line(
        (int((l_rect.x + 10) * 2), div_y_1x * 2, int((l_rect.right - 11) * 2), div_y_1x * 2),
        fill=(228, 228, 228),
    )
    light_1x = light_2x.resize((960, 760), Image.Resampling.BILINEAR)

    t1 = Rect(652.0, 152.0, 210.0, 15.0)
    t2 = Rect(652.0, 170.0, 168.0, 15.0)
    p1 = Rect(652.0, 194.0, 190.0, 13.0)
    p2 = Rect(652.0, 212.0, 140.0, 13.0)
    ft = Rect(652.0, 253.0, 56.0, 12.0)
    for r_p in (t1, t2):
        paint_text_box(light_1x, r_p, (22, 22, 24))
    for r_s in (p1, p2, ft):
        paint_text_box(light_1x, r_s, (150, 150, 154))

    assert has_card_footer_hairline(light_1x, l_rect, p2.bottom, ft.y)
    light_boxes = [
        OCRTextBox("Chat History for Architecture", t1, 0.99),
        OCRTextBox("and Systems Group", t2, 0.99),
        OCRTextBox("Alice: [Emoji]", p1, 0.98),
        OCRTextBox("[Photo]", p2, 0.98),
        OCRTextBox("聊天记录", ft, 0.98),
    ]
    light_loc = LocatedChatMessage(
        sender="ME",
        text="\n".join(b.text for b in light_boxes),
        bubble_rect=l_rect,
        line_boxes=tuple(light_boxes),
    )
    det_light = detect_forwarded_card(light_loc, light_1x, msg_area)
    assert det_light is not None
    assert det_light.title == "Chat History for Architecture and Systems Group"
    assert det_light.title_line_count == 2

    # 3. Narrow internal pane (`message_area.width = 184pt`, `lane_w = 104pt`) with elided title/footer
    narrow_area = Rect(316.0, 51.0, 184.0, 420.0)
    narrow_img = Image.new("RGB", (500, 560), (30, 30, 31))
    narrow_rect = Rect(356.0, 90.0, 96.0, 106.0)
    narrow_boxes = _draw_forwarded_card_on_canvas(
        narrow_img,
        narrow_rect,
        title_lines=["Chat History for…"],
        preview_lines=["Alice: hi"],
        footer_label="Chat Hist…",
    )
    narrow_loc = LocatedChatMessage(
        sender="OTHER",
        text="\n".join(b.text for b in narrow_boxes),
        bubble_rect=narrow_rect,
        line_boxes=tuple(narrow_boxes),
    )
    det_narrow = detect_forwarded_card(narrow_loc, narrow_img, narrow_area)
    assert det_narrow is not None
    assert narrow_area.contains_point(*det_narrow.click_point)

    # 1b. WeChat 4.2.1 Dark Mode on 1x external monitor (0.0 hairline alpha quantization,
    #     two-tier primary title + muted secondary preview & footer + ~10pt footer margin)
    dark_1x_img = Image.new("RGB", (960, 760), (30, 30, 31))
    dark_1x_boxes = _draw_forwarded_card_on_canvas(
        dark_1x_img,
        dark_rect,
        light_mode=False,
        draw_hairline=False,
        title_lines=["Chat History for Saved Groups"],
        preview_lines=["相见欢：你们今天来上课不", "xwww: sorry我没来"],
        footer_label="Chat History",
    )
    det_dark_1x = detect_forwarded_card(
        LocatedChatMessage(
            sender="ME",
            text="\n".join(b.text for b in dark_1x_boxes),
            bubble_rect=dark_rect,
            line_boxes=tuple(dark_1x_boxes),
        ),
        dark_1x_img,
        msg_area,
    )
    assert det_dark_1x is not None
    assert det_dark_1x.title == "Chat History for Saved Groups"

    # 4. Negative controls: ZERO false positives on green ME bubbles, user-typed OTHER plain text
    #    (uniform primary contrast across title/body/footer), tight non-card line spacing without
    #    a hairline, bright primary-contrast footer, or non-Chat-History titles.
    for neg_kwargs in (
        {"green_bubble": True},
        {"draw_hairline": False, "bright_preview": True, "bright_footer": True},
        {"draw_hairline": False, "tight_footer": True},
        {"bright_footer": True},
        {"title_lines": ["Today's meeting notes"]},
    ):
        neg_img = Image.new("RGB", (960, 760), (30, 30, 31))
        neg_boxes = _draw_forwarded_card_on_canvas(neg_img, dark_rect, **neg_kwargs)
        neg_loc = LocatedChatMessage(
            sender="ME" if neg_kwargs.get("green_bubble") else "OTHER",
            text="\n".join(b.text for b in neg_boxes),
            bubble_rect=dark_rect,
            line_boxes=tuple(neg_boxes),
        )
        assert detect_forwarded_card(neg_loc, neg_img, msg_area) is None

    # Severely clipped bubble (<36pt visible height) refuses unsafe click point
    clipped_rect = Rect(368.0, 51.0, 240.0, 24.0)
    assert compute_safe_card_click_point(clipped_rect, msg_area) is None


def test_parse_popup_frame_entries_handles_headers_banners_media_nested_and_urls() -> None:
    img, content_area = _make_popup_window_image(520, 680, light_mode=False)
    assert 50.0 <= content_area.y <= 53.0 and content_area.width == 520.0
    draw = ImageDraw.Draw(img)

    sec_gray = (120, 120, 124)
    pri_white = (232, 232, 235)

    # Avatar 1 (y=66..100): normal multi-word sender + soft-wrapped Tencent Docs URL
    draw.rectangle((20, 66, 52, 98), fill=(85, 130, 190))
    # Centered date banner at y=162 (should be stripped)
    # Avatar 2 (y=192..224): emoji-only nickname (no left sender OCR box -> "UNKNOWN") + visual image block
    draw.rectangle((20, 192, 52, 224), fill=(180, 110, 90))
    draw.rectangle((66, 214, 176, 286), fill=(72, 118, 162))  # visual photo block, 0 OCR boxes
    # Entry 3 (y=304): consecutive message from same sender (no avatar, only right timestamp)
    # Entry 4 (y=366): fused full-width long-nickname + CJK space-less timestamp (`昨天14:25`)
    draw.rectangle((20, 366, 52, 398), fill=(110, 170, 120))
    # Entry 5 (y=440): nested level-2 forwarded card (`is_forwarded=True`)
    draw.rectangle((20, 440, 52, 472), fill=(140, 120, 180))

    boxes_spec: list[tuple[str, Rect, tuple[int, int, int]]] = [
        # Entry 1 header + wrapped URL body
        ("Alice", Rect(66.0, 68.0, 38.0, 14.0), sec_gray),
        ("Lab", Rect(110.0, 68.0, 28.0, 14.0), sec_gray),
        ("12-12 09:15", Rect(416.0, 68.0, 78.0, 13.0), sec_gray),
        (
            "Please check https://docs.qq.com/doc/",
            Rect(66.0, 90.0, 418.0, 15.0),
            pri_white,
        ),
        (
            "DVmN6VUFYb3pUZGhC?dver=",
            Rect(66.0, 110.0, 210.0, 15.0),
            pri_white,
        ),
        # Centered date divider banner (must be filtered out)
        ("─── 2026-12-13 ───", Rect(188.0, 156.0, 144.0, 13.0), sec_gray),
        # Entry 2: emoji-only nickname (avatar present, only timestamp text) + visual media
        ("10:02", Rect(452.0, 194.0, 42.0, 13.0), sec_gray),
        # Entry 3: consecutive message without avatar (inherits "UNKNOWN")
        ("10:03", Rect(452.0, 306.0, 42.0, 13.0), sec_gray),
        ("Follow-up caption below photo", Rect(66.0, 326.0, 220.0, 15.0), pri_white),
        # Entry 4: OCR-fused long sender + CJK timestamp without space (`昨天14:25`)
        (
            "VeryLongResearchCollaboratorName 昨天14:25",
            Rect(66.0, 368.0, 428.0, 14.0),
            sec_gray,
        ),
        ("Sounds good to me!", Rect(66.0, 390.0, 160.0, 15.0), pri_white),
        # Entry 5: nested level-2 forwarded card
        ("王含灵", Rect(66.0, 442.0, 48.0, 14.0), sec_gray),
        ("昨天 18:40", Rect(424.0, 442.0, 70.0, 13.0), sec_gray),
        ("群聊的聊天记录", Rect(74.0, 468.0, 112.0, 15.0), pri_white),
        ("张伟: 明天下午三点开组会", Rect(74.0, 490.0, 176.0, 13.0), sec_gray),
        ("聊天记录", Rect(74.0, 520.0, 52.0, 12.0), sec_gray),
    ]
    ocr_boxes: list[OCRTextBox] = []
    for txt, rect, color in boxes_spec:
        paint_text_box(img, rect, color)
        ocr_boxes.append(OCRTextBox(txt, rect, 0.99))

    orphans, entries, _ = parse_popup_frame_entries(
        img, content_area, ocr_boxes, at_top=True, at_bottom=True
    )
    assert orphans == []
    assert len(entries) == 5

    assert entries[0].sender == "Alice Lab"
    assert entries[0].time == "12-12 09:15"
    assert (
        entries[0].text
        == "Please check https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC?dver="
    )
    assert entries[0].is_forwarded is False

    assert entries[1].sender == "UNKNOWN"
    assert entries[1].time == "10:02"
    assert entries[1].text == "[Image / non-text media]"

    assert entries[2].sender == "UNKNOWN"
    assert entries[2].time == "10:03"
    assert entries[2].text == "Follow-up caption below photo"

    assert entries[3].sender == "VeryLongResearchCollaboratorName"
    assert entries[3].time == "昨天14:25"
    assert entries[3].text == "Sounds good to me!"

    assert entries[4].sender == "王含灵"
    assert entries[4].time == "昨天 18:40"
    assert entries[4].is_forwarded is True
    assert entries[4].text.startswith("群聊的聊天记录\n")
    assert ForwardedSubMessage(
        sender=entries[4].sender,
        time=entries[4].time,
        text=entries[4].text,
        is_forwarded=entries[4].is_forwarded,
    ).to_dict()["is_forwarded"] is True


def test_merge_newer_forwarded_messages_deduplicates_and_upgrades_clipped_tail() -> None:
    assert fwd_mod._normalize_popup_timestamp("2026-10-1214:55") == "2026-10-12 14:55"
    assert fwd_mod._normalize_popup_timestamp("2026-12-619:00") == "2026-12-6 19:00"
    assert fwd_mod._normalize_popup_timestamp("2026-12-109:05") == "2026-12-1 09:05"
    assert fwd_mod._normalize_popup_timestamp("2026-12-1009:05") == "2026-12-10 09:05"

    f1 = [
        ForwardedSubMessage("Alice", "09:00", "First message"),
        ForwardedSubMessage("Bob", "09:01", "Clipped tail line 1"),
    ]
    f2 = [
        ForwardedSubMessage("Bob", "09:01", "Clipped tail line 1\nRevealed line 2"),
        ForwardedSubMessage("Carol", "09:02", "Third message"),
    ]
    merged, added = merge_newer_forwarded_messages(f1, f2)
    assert added is True
    assert [(m.sender, m.text) for m in merged] == [
        ("Alice", "First message"),
        ("Bob", "Clipped tail line 1\nRevealed line 2"),
        ("Carol", "Third message"),
    ]

    # Real 1x external-monitor regression: whitespace jitter ("+1 我也没来" vs "+1我也没来"),
    # unclosed bottom media stub (`""` -> `"[Image / non-text media]"`), case jitter
    # ("xWWW" vs "XWWW" vs "xWWw"), OCR 2-char typo at identical timestamp, and top-clipped
    # `"UNKNOWN"` header must align cleanly with ZERO duplicates!
    acc_1x = [
        ForwardedSubMessage("相见欢", "2026-10-12 15:16", "嗷 好嘞"),
        ForwardedSubMessage("邦邦", "2026-10-12 15:16", "+1 我也没来"),
        ForwardedSubMessage("邦邦", "2026-10-12 15:16", "太忙了"),
        ForwardedSubMessage("邦邦", "2026-10-12 15:17", ""),
    ]
    vis_1x_mid = [
        ForwardedSubMessage("相见欢", "2026-10-12 15:16", "嗷 好嘞"),
        ForwardedSubMessage("邦邦", "2026-10-12 15:16", "+1我也没来"),
        ForwardedSubMessage("邦邦", "2026-10-12 15:16", "太忙了"),
        ForwardedSubMessage("邦邦", "2026-10-12 15:17", "[Image / non-text media]"),
        ForwardedSubMessage("xWWW", "2026-12-6 19:00", "话说是不是final proj只要交recording就好"),
        ForwardedSubMessage("邦邦", "2026-12-12 02:05", "对的"),
        ForwardedSubMessage("xWWW", "2026-12-12 12:14", "话说明天就due了，我们更不讨诊一下咋搞？"),
    ]
    merged_mid, added_mid = merge_newer_forwarded_messages(acc_1x, vis_1x_mid)
    assert added_mid is True
    assert len(merged_mid) == 7
    assert merged_mid[3].text == "[Image / non-text media]"

    vis_1x_bot = [
        ForwardedSubMessage("UNKNOWN", None, "话说是不是final proj只要交recording就好"),
        ForwardedSubMessage("邦邦", "2026-12-12 02:05", "对的"),
        ForwardedSubMessage("XWWW", "2026-12-12 12:14", "话说明天就due了，我们要不讨论一下咋搞？"),
        ForwardedSubMessage("邦邦", "2026-12-12 15:42", "我晚上录好了发群里"),
    ]
    merged_bot, added_bot = merge_newer_forwarded_messages(merged_mid, vis_1x_bot)
    assert added_bot is True
    assert len(merged_bot) == 8
    assert merged_bot[4].sender == "xWWW" and merged_bot[4].time == "2026-12-6 19:00"
    assert merged_bot[7].text == "我晚上录好了发群里"

    # 2-char Chinese sender 1x OCR confusion ("朱尧" vs "朱莞" / "禾売") at identical timestamp
    cjk_acc = [
        ForwardedSubMessage("朱尧", "2026-12-12 19:42", "搞Benchmark吧"),
        ForwardedSubMessage(
            "朱尧",
            "2026-12-12 19:46",
            "这样的话、就是对平台演讲会好写一些，然后内外两轮框架演讲哟故事件可",
        ),
    ]
    cjk_vis = [
        ForwardedSubMessage("朱莞", "2026-12-12 19:42", "搞Benchmark吧"),
        ForwardedSubMessage(
            "禾売",
            "2026-12-12 19:46",
            "这样的话，就是对平台演进会好写一些。然后内外两轮框架演进的故事性可以，但是本身创新度是中等的。",
        ),
    ]
    cjk_merged, cjk_added = merge_newer_forwarded_messages(cjk_acc, cjk_vis)
    assert cjk_added is True
    assert len(cjk_merged) == 2
    assert cjk_merged[0].sender == "朱尧"
    assert cjk_merged[1].sender == "朱尧"
    assert "本身创新度是中等的" in cjk_merged[1].text


def test_expand_forwarded_card_single_screen_multiscroll_truncation_and_close_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod._wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)

    main_bounds = Rect(100.0, 60.0, 960.0, 760.0)
    main_img = make_dark_wechat_window(
        960, 760, nav_x=60, sidebar_x=300, header_y=51, composer_y=560
    )
    main_snap = make_snapshot(main_img, main_bounds, window_id=101, title="Weixin")
    msg_area = Rect(300.0, 51.0, 660.0, 509.0)
    card = DetectedForwardedCard(
        title="Chat History for Saved Groups",
        title_line_count=1,
        bubble_rect=Rect(368.0, 140.0, 244.0, 112.0),
        click_point=(410.0, 158.0),
    )

    # --- Case A: Multi-screen downward scroll + cross-frame orphan continuation + Stage-1 Escape close ---
    p_bounds = Rect(260.0, 110.0, 500.0, 420.0)
    f0_img, c_area = _make_popup_window_image(500, 420, light_mode=False)
    f1_img, _ = _make_popup_window_image(500, 420, light_mode=False)
    sec = (120, 120, 124)
    pri = (232, 232, 235)

    # Frame 0: Entry 1 + open Entry 2 with trailing URL split across viewport boundary
    f0_specs = [
        ("相见欢", Rect(66.0, 68.0, 48.0, 14.0), sec),
        ("14:01", Rect(436.0, 68.0, 42.0, 13.0), sec),
        ("你们今天来上课不", Rect(66.0, 90.0, 136.0, 15.0), pri),
        ("Scabbards", Rect(66.0, 210.0, 76.0, 14.0), sec),
        ("14:05", Rect(436.0, 210.0, 42.0, 13.0), sec),
        (
            "Doc link: https://docs.qq.com/doc/",
            Rect(66.0, 236.0, 404.0, 15.0),
            pri,
        ),
    ]
    f0_boxes: list[OCRTextBox] = []
    for t, r, col in f0_specs:
        paint_text_box(f0_img, r, col)
        f0_boxes.append(OCRTextBox(t, r, 0.99))

    # Frame 1 (scrolled down): top orphan URL continuation of Entry 2 + Entry 3 + bottom reached
    f1_specs = [
        ("DVnVWa0VjeFd0WGZk?dver=", Rect(66.0, 66.0, 214.0, 15.0), pri),
        ("Second paragraph of Entry 2", Rect(66.0, 88.0, 200.0, 15.0), pri),
        ("xwww", Rect(66.0, 160.0, 46.0, 14.0), sec),
        ("14:09", Rect(436.0, 160.0, 42.0, 13.0), sec),
        ("明天赶完ddl之后有空", Rect(66.0, 184.0, 164.0, 15.0), pri),
    ]
    f1_boxes: list[OCRTextBox] = []
    for t, r, col in f1_specs:
        paint_text_box(f1_img, r, col)
        f1_boxes.append(OCRTextBox(t, r, 0.99))

    state: dict[str, Any] = {
        "popup_open": False,
        "scroll_idx": 0,
        "clicks": [],
        "escapes": 0,
        "cmd_w": 0,
    }

    def fake_click(sx: float, sy: float) -> None:
        state["clicks"].append((sx, sy))
        if not state["popup_open"]:
            state["popup_open"] = True

    def fake_escape() -> None:
        state["escapes"] += 1
        state["popup_open"] = False

    def fake_list_wins(_pid: int) -> list[dict[str, Any]]:
        wins = [{"window_id": 101, "title": "Weixin", "bounds": main_bounds, "layer": 0}]
        if state["popup_open"]:
            wins.insert(
                0,
                {
                    "window_id": 505,
                    "title": "Chat History for Saved Groups",
                    "bounds": p_bounds,
                    "layer": 0,
                },
            )
        return wins

    def fake_capture(win: dict[str, Any]) -> WindowSnapshot:
        assert win["window_id"] == 505
        cur_img = f0_img if state["scroll_idx"] == 0 else f1_img
        return make_snapshot(cur_img, p_bounds, window_id=505, title=win["title"])

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        src = f0_boxes if snap.image_1x is f0_img else f1_boxes
        if region is None:
            return list(src)
        return [b for b in src if region.contains_point(*b.rect.center)]

    scroll_deltas: list[int] = []

    def fake_scroll(_pt: tuple[float, float], delta: int) -> None:
        scroll_deltas.append(delta)
        if delta < 0:
            state["scroll_idx"] += 1

    monkeypatch.setattr(fwd_mod, "click_screen_point", fake_click)
    monkeypatch.setattr(fwd_mod, "press_escape", fake_escape)
    monkeypatch.setattr(fwd_mod, "list_wechat_windows", fake_list_wins)
    monkeypatch.setattr(fwd_mod, "capture_window", fake_capture)
    monkeypatch.setattr(fwd_mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(fwd_mod, "post_scroll", fake_scroll)
    monkeypatch.setattr(
        fwd_mod,
        "send_key_with_modifiers",
        lambda *_a, **_kw: state.__setitem__("cmd_w", state["cmd_w"] + 1),
    )

    res = expand_forwarded_card(4321, main_snap, msg_area, card, upward_sign=1)
    assert res.error is None
    assert res.truncated is False
    assert res.title == "Chat History for Saved Groups"
    assert [(m.sender, m.time, m.text) for m in res.messages] == [
        ("相见欢", "14:01", "你们今天来上课不"),
        (
            "Scabbards",
            "14:05",
            "Doc link: https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=\nSecond paragraph of Entry 2",
        ),
        ("xwww", "14:09", "明天赶完ddl之后有空"),
    ]
    assert state["popup_open"] is False
    assert state["escapes"] == 1
    assert state["cmd_w"] == 0

    # --- Case B: max_messages truncation cap stops early with truncated=True ---
    state["popup_open"] = False
    state["scroll_idx"] = 0
    res_trunc = expand_forwarded_card(
        4321, main_snap, msg_area, card, upward_sign=1, max_messages=2
    )
    assert res_trunc.truncated is True
    assert len(res_trunc.messages) == 2
    assert state["popup_open"] is False

    # --- Case C: Pre-existing user Chat History window reused (`owned_by_us=False`)
    #             must NOT close the user's window, and must raise main window back! ---
    raised_wids: list[int] = []
    pre_img, _ = _make_popup_window_image(500, 420, light_mode=False)
    state["escapes"] = 0
    user_win = {
        "window_id": 777,
        "title": "Chat History for Earlier Session",
        "bounds": p_bounds,
        "layer": 0,
    }
    refreshed_user_win = {
        "window_id": 777,
        "title": "Chat History for Saved Groups",
        "bounds": p_bounds,
        "layer": 0,
    }
    clicked_reuse = {"done": False}

    def fake_list_reuse(_pid: int) -> list[dict[str, Any]]:
        main_w = {"window_id": 101, "title": "Weixin", "bounds": main_bounds, "layer": 0}
        if not clicked_reuse["done"]:
            return [main_w, user_win]
        return [refreshed_user_win, main_w]

    def fake_capture_reuse(win: dict[str, Any]) -> WindowSnapshot:
        img_use = f1_img if clicked_reuse["done"] else pre_img
        return make_snapshot(img_use, p_bounds, window_id=777, title=win["title"])

    monkeypatch.setattr(
        fwd_mod,
        "click_screen_point",
        lambda _x, _y: clicked_reuse.__setitem__("done", True),
    )
    monkeypatch.setattr(fwd_mod, "list_wechat_windows", fake_list_reuse)
    monkeypatch.setattr(fwd_mod, "capture_window", fake_capture_reuse)
    monkeypatch.setattr(
        fwd_mod,
        "_raise_window_by_id",
        lambda _pid, w: raised_wids.append(w["window_id"]),
    )

    scroll_deltas.clear()
    res_reused = expand_forwarded_card(4321, main_snap, msg_area, card, upward_sign=1)
    assert res_reused.error is None
    assert len(res_reused.messages) == 1
    assert any(d > 0 for d in scroll_deltas)  # Reused window scrolled to top first!
    assert state["escapes"] == 0  # Pre-existing user window was NOT closed!
    assert raised_wids == [101]   # Main window was cleanly raised back!

    # --- Case D: Stage-3 close guard NEVER sends Cmd+W if main window is frontmost ---
    stubborn_open = {"alive": True}
    monkeypatch.setattr(fwd_mod, "_find_matching_ax_window", lambda *_a, **_kw: None)
    monkeypatch.setattr(fwd_mod, "press_escape", lambda: None)
    monkeypatch.setattr(fwd_mod, "click_screen_point", lambda *_a: None)
    monkeypatch.setattr(
        fwd_mod,
        "list_wechat_windows",
        lambda _pid: (
            [
                # Main window is frontmost (index 0) even though popup 888 still exists!
                {"window_id": 101, "title": "Weixin", "bounds": main_bounds, "layer": 0},
                {"window_id": 888, "title": "Chat History", "bounds": p_bounds, "layer": 0},
            ]
            if stubborn_open["alive"]
            else [{"window_id": 101, "title": "Weixin", "bounds": main_bounds, "layer": 0}]
        ),
    )
    fwd_mod._close_owned_popup_window(
        4321,
        888,
        101,
        {"window_id": 888, "title": "Chat History", "bounds": p_bounds},
    )
    assert state["cmd_w"] == 0  # Must NEVER send Cmd+W when main_wid is frontmost!

    # --- Case E: Popup open timeout degrades gracefully with forwarded_error ---
    monkeypatch.setattr(
        fwd_mod,
        "list_wechat_windows",
        lambda _pid: [{"window_id": 101, "title": "Weixin", "bounds": main_bounds, "layer": 0}],
    )
    monkeypatch.setattr(fwd_mod, "poll_until", lambda fn, **_kw: fn())
    res_timeout = expand_forwarded_card(4321, main_snap, msg_area, card, upward_sign=1)
    assert res_timeout.messages == []
    assert res_timeout.truncated is True
    assert res_timeout.error is not None and "Timed out" in res_timeout.error


def test_pagination_gating_alignment_metadata_preservation_and_duplicate_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Verify BOTH `j0 > 0` head-replacement cases in merge_older_messages_with_alignment:
    #    (a) `i0 > j0 > 0`: already-expanded card at `acc[0]` experiences OCR diff while an older
    #        message appears above it (`j0=1, i0=2`) -> `_copy_forwarded_metadata` preserves expansion!
    #    (b) `i0 == j0 == 1`: noisy transient top fragment (`OTHER`) replaced by real message (`ME`).
    already_expanded = ChatMessage(
        sender="OTHER",
        text="Scabbards 和朱尧的聊天记录\nScabbards: short\nChat History",
        forwarded_title="Scabbards 和朱尧的聊天记录",
        forwarded_messages=[ForwardedSubMessage("Scabbards", "14:00", "doc")],
        forwarded_truncated=False,
    )
    newer_msg = ChatMessage(sender="ME", text="Sounds great, will read today!")
    acc_head_card = [already_expanded, newer_msg]
    older_with_new_top = [
        ChatMessage(sender="ME", text="Earlier context above card"),
        ChatMessage(
            sender="OTHER",
            text="Scabbards 和朱尧的聊天记录\nScabbards: completely different OCR line\nChat History",
        ),
        ChatMessage(sender="ME", text="Sounds great, will read today!"),
    ]
    merged_a, added_a, vis_map_a = merge_older_messages_with_alignment(
        older_with_new_top, acc_head_card
    )
    assert added_a is True
    assert len(merged_a) == 3
    assert merged_a[1].forwarded_messages is not None
    assert merged_a[1].forwarded_title == "Scabbards 和朱尧的聊天记录"
    assert vis_map_a[0] == 0 and vis_map_a[1] == 1 and vis_map_a[2] == 2

    noisy_head = ChatMessage(sender="OTHER", text="garbled transient top fragment")
    acc_with_noisy_head = [noisy_head, already_expanded, newer_msg]
    older_frame = [
        ChatMessage(sender="ME", text="Earlier context above card"),
        ChatMessage(
            sender="OTHER",
            text="Scabbards 和朱尧的聊天记录\nScabbards: short\nChat History",
        ),
        ChatMessage(sender="ME", text="Sounds great, will read today!"),
    ]
    merged, added, vis_map = merge_older_messages_with_alignment(
        older_frame, acc_with_noisy_head
    )
    assert added is True
    assert len(merged) == 3
    assert merged[0].sender == "ME" and merged[0].text == "Earlier context above card"
    assert merged[1].forwarded_messages is not None
    assert merged[1].forwarded_title == "Scabbards 和朱尧的聊天记录"
    assert vis_map[0] == 0 and vis_map[1] == 1 and vis_map[2] == 2

    # 2. Full `fetch_messages_page` mid-scroll `rev_idx` gating + duplicate identical-preview cards:
    #    Build two viewport frames:
    #    - Bottom frame (scroll 0):
    #      rev_idx=1: Forwarded Card B (outside `offset=2, limit=2` -> MUST NOT BE CLICKED!)
    #      rev_idx=0: Plain bottom message "Newest msg"
    #    - Upper frame (scroll 1):
    #      rev_idx=4: Forwarded Card Sentinel (`+1` has_more sentinel -> MUST NOT BE CLICKED!)
    #      rev_idx=3: Forwarded Card Dup-1 (identical preview to Dup-2, inside `[2, 4)` -> EXPAND!)
    #      rev_idx=2: Forwarded Card Dup-2 (identical preview to Dup-1, inside `[2, 4)` -> EXPAND!)
    #      rev_idx=1: Forwarded Card B (overlap anchor)
    monkeypatch.setattr(fetch_mod.time, "sleep", lambda _s: None)
    bounds = Rect(100.0, 50.0, 960.0, 760.0)
    msg_area = Rect(300.0, 51.0, 660.0, 560.0)
    layout = MainWindowLayout(
        window_size=(960, 760),
        nav_rail=Rect(0.0, 0.0, 60.0, 760.0),
        sidebar_search_bar=Rect(60.0, 0.0, 240.0, 51.0),
        sidebar_list=Rect(60.0, 51.0, 240.0, 709.0),
        chat_pane=Rect(300.0, 0.0, 660.0, 760.0),
        chat_header=Rect(300.0, 0.0, 660.0, 51.0),
        message_area=msg_area,
        composer_area=Rect(300.0, 611.0, 660.0, 149.0),
    )

    frame_bottom = make_dark_wechat_window(
        960, 760, nav_x=60, sidebar_x=300, header_y=51, composer_y=611
    )
    card_b_boxes = _draw_forwarded_card_on_canvas(
        frame_bottom,
        Rect(368.0, 220.0, 244.0, 102.0),
        title_lines=["Chat History for Card B"],
        preview_lines=["Bob: skip me at offset=2"],
    )
    plain_rect = Rect(710.0, 410.0, 170.0, 38.0)
    ImageDraw.Draw(frame_bottom).rounded_rectangle(
        (710, 410, 879, 447), radius=6, fill=(58, 181, 74)
    )
    plain_box = OCRTextBox("Newest plain message", Rect(722.0, 421.0, 146.0, 15.0), 0.99)
    paint_text_box(frame_bottom, plain_box.rect, (232, 232, 235))
    boxes_bottom = card_b_boxes + [plain_box]

    frame_upper = make_dark_wechat_window(
        960, 760, nav_x=60, sidebar_x=300, header_y=51, composer_y=611
    )
    sentinel_boxes = _draw_forwarded_card_on_canvas(
        frame_upper,
        Rect(368.0, 68.0, 244.0, 96.0),
        title_lines=["Chat History for Sentinel"],
        preview_lines=["Eve: outside page_hi"],
    )
    dup1_rect = Rect(368.0, 184.0, 244.0, 96.0)
    dup1_boxes = _draw_forwarded_card_on_canvas(
        frame_upper,
        dup1_rect,
        title_lines=["Chat History for Saved Groups"],
        preview_lines=["Alice: identical preview"],
    )
    dup2_rect = Rect(368.0, 300.0, 244.0, 96.0)
    dup2_boxes = _draw_forwarded_card_on_canvas(
        frame_upper,
        dup2_rect,
        title_lines=["Chat History for Saved Groups"],
        preview_lines=["Alice: identical preview"],
    )
    card_b_upper_boxes = _draw_forwarded_card_on_canvas(
        frame_upper,
        Rect(368.0, 416.0, 244.0, 102.0),
        title_lines=["Chat History for Card B"],
        preview_lines=["Bob: skip me at offset=2"],
    )
    boxes_upper = sentinel_boxes + dup1_boxes + dup2_boxes + card_b_upper_boxes

    # Sanity-check that real 2D bubble detector segments all 4 cards on frame_upper
    seg_upper = fuse_bubbles_and_ocr_located(
        detect_message_bubbles(frame_upper, msg_area), boxes_upper, msg_area
    )
    assert len(seg_upper) == 4

    scroll_state = {"idx": 0}
    expanded_clicks: list[tuple[str, float]] = []

    def fake_activate() -> int:
        return 4321

    def fake_find_main(_pid: int) -> dict[str, Any]:
        return {"window_id": 101, "title": "Weixin", "bounds": bounds}

    def fake_capture(_win: dict[str, Any]) -> WindowSnapshot:
        img = frame_bottom if scroll_state["idx"] == 0 else frame_upper
        return make_snapshot(img, bounds, window_id=101, title="Weixin")

    def fake_scroll_to_bottom(_pid: int) -> tuple[WindowSnapshot, Rect, int]:
        scroll_state["idx"] = 0
        return make_snapshot(frame_bottom, bounds, window_id=101, title="Weixin"), msg_area, 1

    def fake_post_scroll(_pt: tuple[float, float], delta: int) -> None:
        if delta > 0:
            scroll_state["idx"] = min(1, scroll_state["idx"] + 1)

    def fake_ocr(snap: WindowSnapshot, _region: Rect | None = None) -> list[OCRTextBox]:
        return list(boxes_bottom if snap.image_1x is frame_bottom else boxes_upper)

    def fake_expand(
        _pid: int,
        _snap: WindowSnapshot,
        _area: Rect,
        card: DetectedForwardedCard,
        _up_sign: int,
    ) -> ForwardedExpansionResult:
        expanded_clicks.append((card.title, card.bubble_rect.y))
        tag = "older-dup1" if card.bubble_rect.y < 250.0 else "newer-dup2"
        return ForwardedExpansionResult(
            title=card.title,
            messages=[ForwardedSubMessage("Alice", "12:00", f"Payload from {tag}")],
            truncated=False,
        )

    monkeypatch.setattr(fetch_mod, "activate_wechat", fake_activate)
    monkeypatch.setattr(fetch_mod, "find_main_wechat_window", fake_find_main)
    monkeypatch.setattr(fetch_mod, "capture_window", fake_capture)
    monkeypatch.setattr(fetch_mod, "detect_main_window_layout", lambda _img: layout)
    monkeypatch.setattr(fetch_mod, "scroll_to_bottom", fake_scroll_to_bottom)
    monkeypatch.setattr(fetch_mod, "_scroll_down_until_bottom", lambda _p, s, a, *_r, **_k: (s, a))
    monkeypatch.setattr(fetch_mod, "post_scroll", fake_post_scroll)
    monkeypatch.setattr(fetch_mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(fetch_mod, "expand_forwarded_card", fake_expand)

    # First run with expand_forwarded=False: ZERO popup clicks and strict 2-key message dicts!
    page_off = fetch_mod.fetch_messages_page(
        limit=2, offset=2, expand_forwarded=False
    )
    assert expanded_clicks == []
    assert page_off["returned_count"] == 2
    assert all(set(m.keys()) == {"sender", "text"} for m in page_off["messages"])

    # Now run with expand_forwarded=True (default) at offset=2, limit=2:
    # ONLY Dup-2 (y=300) and Dup-1 (y=184) inside `[2, 4)` are clicked; Card B (rev_idx=1)
    # and Sentinel (rev_idx=4) receive ZERO clicks!
    page_on = fetch_mod.fetch_messages_page(limit=2, offset=2)
    assert page_on["returned_count"] == 2
    assert page_on["has_more"] is True
    assert page_on["next_offset"] == 4
    assert expanded_clicks == [
        ("Chat History for Saved Groups", dup2_rect.y),
        ("Chat History for Saved Groups", dup1_rect.y),
    ]
    assert (
        page_on["messages"][0]["forwarded_messages"][0]["text"]
        == "Payload from older-dup1"
    )
    assert (
        page_on["messages"][1]["forwarded_messages"][0]["text"]
        == "Payload from newer-dup2"
    )
    assert "forwarded_error" not in page_on["messages"][0]


def test_mcp_fetch_messages_by_chat_rejects_non_bool_expand_forwarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server_mod, "get_current_chat_name", lambda: "File Transfer")
    # Direct Python call rejects non-bool values via strict `isinstance(expand_forwarded, bool)`
    direct_res = server_mod.fetch_messages_by_chat(
        chat_name="File Transfer",
        expand_forwarded="yes",  # type: ignore[arg-type]
    )
    assert direct_res["ok"] is False
    assert direct_res["error_code"] == "invalid_argument"

    # MCP protocol call rejects non-boolean strings at schema validation without hitting WeChat
    async def _run() -> None:
        async with Client(server_mod.mcp) as client:
            res = await client.call_tool(
                "fetch_messages_by_chat",
                {"chat_name": "File Transfer", "expand_forwarded": "not_a_boolean"},  # type: ignore[dict-item]
            )
            assert getattr(res, "is_error", False) or (
                dict(res.structured_content).get("error_code") == "invalid_argument"
            )

    anyio.run(_run)


def test_bilingual_bracket_wrapped_titles_split_timestamps_and_continuation_guards() -> None:
    msg_area = Rect(300.0, 51.0, 660.0, 500.0)
    card_rect = Rect(368.0, 110.0, 244.0, 134.0)

    # 1. Wrapped English 'Chat History for' + Chinese / bracketed group title on line 2
    for second_line, expected_title in (
        ("计算机科学讨论群", "Chat History for 计算机科学讨论群"),
        ("【2026科研交流群】", "Chat History for 【2026科研交流群】"),
        ("(CS 2026) Study Group", "Chat History for (CS 2026) Study Group"),
    ):
        canvas = Image.new("RGB", (960, 760), (30, 30, 31))
        boxes = _draw_forwarded_card_on_canvas(
            canvas,
            card_rect,
            title_lines=["Chat History for", second_line],
            preview_lines=["Alice: hello"],
            footer_label="Chat History",
        )
        loc = LocatedChatMessage(
            sender="OTHER",
            text="\n".join(b.text for b in boxes),
            bubble_rect=card_rect,
            line_boxes=tuple(boxes),
        )
        det = detect_forwarded_card(loc, canvas, msg_area)
        assert det is not None
        assert det.title == expected_title
        assert det.title_line_count == 2

    # Nested level-2 forwarded card with wrapped bracketed title
    assert fwd_mod._looks_like_nested_forwarded_body(
        [
            OCRTextBox("Chat History for", Rect(70, 100, 140, 14), 0.99),
            OCRTextBox("【2026科研交流群】", Rect(70, 118, 130, 14), 0.99),
            OCRTextBox("Alice: hi", Rect(70, 140, 80, 13), 0.98),
            OCRTextBox("Chat History", Rect(70, 165, 72, 12), 0.98),
        ]
    )

    # 2. Split multi-box popup timestamps ("2026-12-12" + "14:55", "昨天" + "14:25", "2:25" + "PM")
    #    and tight <10pt long-nickname-to-timestamp gap (`right = ts_box.x - 3pt`)
    p_img, c_area = _make_popup_window_image(520, 520, light_mode=False)
    sec = (120, 120, 124)
    pri = (232, 232, 235)
    split_specs = [
        ("LongGroupMemberNickname_ABCDEFG", Rect(66.0, 68.0, 327.0, 14.0), sec),
        ("2026-12-12", Rect(396.0, 68.0, 62.0, 13.0), sec),
        ("14:55", Rect(463.0, 68.0, 35.0, 13.0), sec),
        ("Body one", Rect(66.0, 90.0, 90.0, 15.0), pri),
        ("Bob", Rect(66.0, 140.0, 30.0, 14.0), sec),
        ("昨天", Rect(432.0, 140.0, 26.0, 13.0), sec),
        ("14:25", Rect(462.0, 140.0, 36.0, 13.0), sec),
        ("Body two", Rect(66.0, 162.0, 90.0, 15.0), pri),
        ("Carol", Rect(66.0, 212.0, 42.0, 14.0), sec),
        ("2:25", Rect(444.0, 212.0, 28.0, 13.0), sec),
        ("PM", Rect(476.0, 212.0, 22.0, 13.0), sec),
        ("Body three", Rect(66.0, 234.0, 96.0, 15.0), pri),
    ]
    split_boxes: list[OCRTextBox] = []
    for txt, r, col in split_specs:
        paint_text_box(p_img, r, col)
        split_boxes.append(OCRTextBox(txt, r, 0.99))

    _, parsed_entries, _ = parse_popup_frame_entries(
        p_img, c_area, split_boxes, at_top=True, at_bottom=True
    )
    assert [(e.sender, e.time, e.text) for e in parsed_entries] == [
        ("LongGroupMemberNickname_ABCDEFG", "2026-12-12 14:55", "Body one"),
        ("Bob", "昨天 14:25", "Body two"),
        ("Carol", "2:25 PM", "Body three"),
    ]

    # 3. Short 1-2 char first-line reveal ("好的" -> "好的\n明天下午三点会议室见") must not duplicate
    short_f0 = [
        ForwardedSubMessage("Alice", "10:00", "First"),
        ForwardedSubMessage("Bob", "10:01", "好的"),
    ]
    short_f1 = [
        ForwardedSubMessage("Alice", "10:00", "First"),
        ForwardedSubMessage("Bob", "10:01", "好的\n明天下午三点会议室见"),
        ForwardedSubMessage("Carol", "10:02", "收到"),
    ]
    short_merged, short_added = merge_newer_forwarded_messages(short_f0, short_f1)
    assert short_added is True
    assert [(m.sender, m.text) for m in short_merged] == [
        ("Alice", "First"),
        ("Bob", "好的\n明天下午三点会议室见"),
        ("Carol", "收到"),
    ]

    # 4. `_join_continuation_text` must NOT glue English prose, second URLs, or already-unwrapped URL tails
    short_url_box = OCRTextBox(
        "Repo: https://github.com/BiboyQG/WeChat-MCP",
        Rect(66.0, 320.0, 265.0, 15.0),
        0.99,
    )
    assert (
        fwd_mod._join_continuation_text(
            "Repo: https://github.com/BiboyQG/WeChat-MCP",
            [
                OCRTextBox(
                    "Please review the PR before tomorrow.",
                    Rect(66.0, 66.0, 248.0, 15.0),
                    0.99,
                )
            ],
            c_area,
            490.0,
            prev_tail_box=short_url_box,
        )
        == "Repo: https://github.com/BiboyQG/WeChat-MCP\nPlease review the PR before tomorrow."
    )
    assert (
        fwd_mod._join_continuation_text(
            "https://docs.qq.com/doc/doc1",
            [
                OCRTextBox(
                    "https://arxiv.org/abs/2501.00001",
                    Rect(66.0, 66.0, 232.0, 15.0),
                    0.99,
                )
            ],
            c_area,
            490.0,
            prev_tail_box=OCRTextBox(
                "https://docs.qq.com/doc/doc1", Rect(66.0, 320.0, 412.0, 15.0), 0.99
            ),
        )
        == "https://docs.qq.com/doc/doc1\nhttps://arxiv.org/abs/2501.00001"
    )
    assert (
        fwd_mod._join_continuation_text(
            "https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC",
            [OCRTextBox("DVmN6VUFYb3pUZGhC", Rect(66.0, 66.0, 160.0, 15.0), 0.99)],
            c_area,
            490.0,
        )
        == "https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC"
    )


def test_popup_edge_clipping_bottom_reparse_and_window_close_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod._wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    sec = (120, 120, 124)
    pri = (232, 232, 235)

    # 1. Top-edge clipping (`not at_top`):
    #    - Valid unclipped timestamp at y = content_area.y + 6 (`"14:05"`) MUST be preserved!
    #    - Broken top-sliced timestamp (`"2026 12.12 10.2"` at y = content_area.y + 1) + avatar at y = content_area.y + 1
    #      MUST also strip same-row secondary sender `"Scabbards"` so `leading_orphans` stays clean!
    top_img, c_area = _make_popup_window_image(500, 420, light_mode=False)
    draw_top = ImageDraw.Draw(top_img)
    draw_top.rectangle((20, int(c_area.y) + 1, 52, int(c_area.y) + 18), fill=(90, 130, 175))
    draw_top.rectangle((20, int(c_area.y) + 120, 52, int(c_area.y) + 152), fill=(90, 160, 120))
    top_specs = [
        ("Scabbards", Rect(66.0, c_area.y + 1.0, 72.0, 13.0), sec),
        ("2026 12.12 10.2", Rect(412.0, c_area.y + 1.0, 74.0, 12.0), sec),
        ("Continuation paragraph line", Rect(66.0, c_area.y + 24.0, 210.0, 15.0), pri),
        ("Alice", Rect(66.0, c_area.y + 122.0, 44.0, 14.0), sec),
        ("14:06", Rect(442.0, c_area.y + 122.0, 42.0, 13.0), sec),
        ("Next entry body", Rect(66.0, c_area.y + 144.0, 140.0, 15.0), pri),
    ]
    top_boxes: list[OCRTextBox] = []
    for txt, r, col in top_specs:
        paint_text_box(top_img, r, col)
        top_boxes.append(OCRTextBox(txt, r, 0.99))

    orphans, top_entries, _ = parse_popup_frame_entries(
        top_img, c_area, top_boxes, at_top=False, at_bottom=False
    )
    assert [b.text for b in orphans] == ["Continuation paragraph line"]
    assert [(e.sender, e.time, e.text) for e in top_entries] == [
        ("Alice", "14:06", "Next entry body")
    ]

    # Valid unclipped header at y = c_area.y + 6 is NOT stripped when `not at_top`
    valid_near_top_img, _ = _make_popup_window_image(500, 420, light_mode=False)
    ImageDraw.Draw(valid_near_top_img).rectangle(
        (20, int(c_area.y) + 6, 52, int(c_area.y) + 38), fill=(90, 130, 175)
    )
    near_top_boxes: list[OCRTextBox] = []
    for txt, r, col in (
        ("Bob", Rect(66.0, c_area.y + 6.0, 34.0, 14.0), sec),
        ("14:05", Rect(442.0, c_area.y + 6.0, 42.0, 13.0), sec),
        ("Unclipped body near top", Rect(66.0, c_area.y + 28.0, 190.0, 15.0), pri),
    ):
        paint_text_box(valid_near_top_img, r, col)
        near_top_boxes.append(OCRTextBox(txt, r, 0.99))
    orphans2, near_entries, _ = parse_popup_frame_entries(
        valid_near_top_img, c_area, near_top_boxes, at_top=False, at_bottom=False
    )
    assert orphans2 == []
    assert [(e.sender, e.time, e.text) for e in near_entries] == [
        ("Bob", "14:05", "Unclipped body near top")
    ]

    # 2. Bottom-edge entry (`y = 388` in `500x420` popup): deferred without polluting Alice when
    #    `at_bottom=False`, AND recovered intact via stationary `at_bottom=True` re-parse in
    #    `expand_forwarded_card`!
    bot_img, bot_area = _make_popup_window_image(500, 420, light_mode=False)
    draw_bot = ImageDraw.Draw(bot_img)
    draw_bot.rectangle((20, 80, 52, 112), fill=(90, 130, 175))
    draw_bot.rectangle((20, 386, 52, 416), fill=(160, 110, 90))
    bot_boxes: list[OCRTextBox] = []
    for txt, r, col in (
        ("Alice", Rect(66.0, 82.0, 44.0, 14.0), sec),
        ("14:01", Rect(442.0, 82.0, 42.0, 13.0), sec),
        ("Earlier message", Rect(66.0, 104.0, 130.0, 15.0), pri),
        ("Bob", Rect(66.0, 386.0, 34.0, 13.0), sec),
        ("Final short reply at bottom", Rect(66.0, 401.0, 196.0, 14.0), pri),
    ):
        paint_text_box(bot_img, r, col)
        bot_boxes.append(OCRTextBox(txt, r, 0.99))

    _, mid_parsed, _ = parse_popup_frame_entries(
        bot_img, bot_area, bot_boxes, at_top=True, at_bottom=False
    )
    assert [(e.sender, e.text) for e in mid_parsed] == [("Alice", "Earlier message")]

    main_bounds = Rect(100.0, 60.0, 960.0, 760.0)
    p_bounds = Rect(260.0, 110.0, 500.0, 420.0)
    main_img = make_dark_wechat_window(
        960, 760, nav_x=60, sidebar_x=300, header_y=51, composer_y=560
    )
    main_snap = make_snapshot(main_img, main_bounds, window_id=101, title="Weixin")
    card = DetectedForwardedCard(
        title="Chat History for Saved Groups",
        title_line_count=1,
        bubble_rect=Rect(368.0, 140.0, 244.0, 112.0),
        click_point=(410.0, 158.0),
    )

    # Also verify pre-existing side-by-side frontmost same-card popup (`old_z < pre_main_z`)
    # raises main window first, reuses popup without timing out, and recovers Bob via `at_bottom=True`!
    raised: list[int] = []
    side_popup = {
        "window_id": 778,
        "title": "Chat History for Saved Groups",
        "bounds": Rect(1100.0, 60.0, 500.0, 420.0),  # side-by-side: does not occlude click
        "layer": 0,
    }
    main_w = {"window_id": 101, "title": "Weixin", "bounds": main_bounds, "layer": 0}
    monkeypatch.setattr(
        fwd_mod,
        "_raise_window_by_id",
        lambda _pid, w: raised.append(w["window_id"]),
    )
    monkeypatch.setattr(fwd_mod, "list_wechat_windows", lambda _pid: [side_popup, main_w])
    monkeypatch.setattr(
        fwd_mod,
        "capture_window",
        lambda w: make_snapshot(bot_img, w["bounds"], window_id=w["window_id"], title=w["title"]),
    )
    monkeypatch.setattr(fwd_mod, "ocr_region", lambda _s, _r=None: list(bot_boxes))
    monkeypatch.setattr(fwd_mod, "click_screen_point", lambda *_a: None)
    monkeypatch.setattr(fwd_mod, "post_scroll", lambda *_a: None)

    res_bot = expand_forwarded_card(
        4321, main_snap, Rect(300.0, 51.0, 660.0, 509.0), card, upward_sign=1
    )
    assert res_bot.error is None
    assert raised[0] == 101  # Raised main window before clicking!
    assert [(m.sender, m.text) for m in res_bot.messages] == [
        ("Alice", "Earlier message"),
        ("Bob", "Final short reply at bottom"),
    ]

    # 3. AeroSpace identical-bounds close safety:
    #    - Stage 2 `_find_matching_ax_window(..., exclude_main=True)` NEVER returns main `"Weixin"` AXWindow!
    #    - Stage 3 NEVER clicks red traffic-light close dot when main window is in front of popup!
    fake_main_ax = {"role": "window", "title": "Weixin", "close": "MAIN_CLOSE"}
    fake_attrs = {
        id(fake_main_ax): {
            fwd_mod.kAXTitleAttribute: "Weixin",
            fwd_mod.kAXCloseButtonAttribute: "MAIN_CLOSE",
        }
    }
    pressed_ax: list[Any] = []
    clicked_pts: list[tuple[float, float]] = []
    monkeypatch.setattr(fwd_mod, "AXUIElementCreateApplication", lambda _pid: "APP")
    monkeypatch.setattr(
        fwd_mod,
        "ax_get",
        lambda el, attr: (
            [fake_main_ax]
            if el == "APP" and attr == fwd_mod.kAXWindowsAttribute
            else fake_attrs.get(id(el), {}).get(attr)
        ),
    )
    monkeypatch.setattr(fwd_mod, "axvalue_to_point", lambda _v: (main_bounds.x, main_bounds.y))
    monkeypatch.setattr(
        fwd_mod, "axvalue_to_size", lambda _v: (main_bounds.width, main_bounds.height)
    )
    monkeypatch.setattr(
        fwd_mod, "AXUIElementPerformAction", lambda el, act: pressed_ax.append((el, act))
    )
    monkeypatch.setattr(
        fwd_mod, "click_screen_point", lambda sx, sy: clicked_pts.append((sx, sy))
    )
    monkeypatch.setattr(fwd_mod, "press_escape", lambda: None)
    monkeypatch.setattr(
        fwd_mod,
        "list_wechat_windows",
        lambda _pid: [
            {"window_id": 101, "title": "Weixin", "bounds": main_bounds, "layer": 0},
            {
                "window_id": 909,
                "title": "Chat History for Saved Groups",
                "bounds": main_bounds,  # identical bounds in AeroSpace accordion container!
                "layer": 0,
            },
        ],
    )
    fwd_mod._close_owned_popup_window(
        4321,
        909,
        101,
        {"window_id": 909, "title": "Chat History for Saved Groups", "bounds": main_bounds},
    )
    assert pressed_ax == []   # Never pressed MAIN_CLOSE!
    assert clicked_pts == []  # Never clicked main window's title bar or red close button!


def test_frame_drift_preserves_top_clipped_message_without_redundant_ocr_storm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(fetch_mod.time, "sleep", lambda _s: None)
    bounds = Rect(100.0, 50.0, 960.0, 760.0)
    msg_area = Rect(300.0, 51.0, 660.0, 560.0)
    layout = MainWindowLayout(
        window_size=(960, 760),
        nav_rail=Rect(0.0, 0.0, 60.0, 760.0),
        sidebar_search_bar=Rect(60.0, 0.0, 240.0, 51.0),
        sidebar_list=Rect(60.0, 51.0, 240.0, 709.0),
        chat_pane=Rect(300.0, 0.0, 660.0, 760.0),
        chat_header=Rect(300.0, 0.0, 660.0, 51.0),
        message_area=msg_area,
        composer_area=Rect(300.0, 611.0, 660.0, 149.0),
    )

    def _build_single_screen(card_hover_delta: int = 0) -> tuple[Image.Image, list[OCRTextBox]]:
        canvas = make_dark_wechat_window(
            960, 760, nav_x=60, sidebar_x=300, header_y=51, composer_y=611
        )
        draw = ImageDraw.Draw(canvas)
        boxes: list[OCRTextBox] = []
        # Topmost bubble touching message_area.y + 2 (temporarily dropped until `at_top`)
        draw.rounded_rectangle((710, 53, 879, 86), radius=6, fill=(58, 181, 74))
        tb = OCRTextBox("Topmost message must survive", Rect(720.0, 60.0, 150.0, 14.0), 0.99)
        paint_text_box(canvas, tb.rect, (232, 232, 235))
        boxes.append(tb)

        # 4 plain messages in the middle
        for idx in range(4):
            by = 110 + idx * 62
            draw.rounded_rectangle((710, by, 879, by + 38), radius=6, fill=(58, 181, 74))
            mb = OCRTextBox(f"Plain message {idx}", Rect(720.0, float(by + 11), 130.0, 14.0), 0.99)
            paint_text_box(canvas, mb.rect, (232, 232, 235))
            boxes.append(mb)

        # Forwarded card at the bottom (changes surface brightness slightly after click -> frame_drifted)
        c_rect = Rect(368.0, 385.0, 244.0, 108.0)
        c_boxes = _draw_forwarded_card_on_canvas(
            canvas,
            c_rect,
            title_lines=["Chat History for Saved Groups"],
            preview_lines=["Alice: bottom card"],
        )
        if card_hover_delta:
            draw.rounded_rectangle(
                (int(c_rect.right) - 36, int(c_rect.y) + 8, int(c_rect.right) - 8, int(c_rect.y) + 32),
                radius=4,
                fill=(44 + card_hover_delta, 44 + card_hover_delta, 46 + card_hover_delta),
            )
        boxes.extend(c_boxes)
        return canvas, boxes

    pre_img, all_boxes = _build_single_screen(card_hover_delta=0)
    drifted_img, _ = _build_single_screen(card_hover_delta=24)
    state = {"drifted": False, "ocr_calls": 0}

    monkeypatch.setattr(fetch_mod, "activate_wechat", lambda: 4321)
    monkeypatch.setattr(
        fetch_mod,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 101, "title": "Weixin", "bounds": bounds},
    )
    monkeypatch.setattr(
        fetch_mod,
        "capture_window",
        lambda _w: make_snapshot(
            drifted_img if state["drifted"] else pre_img,
            bounds,
            window_id=101,
            title="Weixin",
        ),
    )
    monkeypatch.setattr(fetch_mod, "detect_main_window_layout", lambda _img: layout)
    monkeypatch.setattr(
        fetch_mod,
        "scroll_to_bottom",
        lambda _pid: (make_snapshot(pre_img, bounds, window_id=101, title="Weixin"), msg_area, 1),
    )
    monkeypatch.setattr(fetch_mod, "_scroll_down_until_bottom", lambda _p, s, a, *_r, **_k: (s, a))
    monkeypatch.setattr(fetch_mod, "post_scroll", lambda *_a: None)

    def fake_ocr(_snap: WindowSnapshot, _reg: Rect | None = None) -> list[OCRTextBox]:
        state["ocr_calls"] += 1
        return list(all_boxes)

    def fake_expand(*_a, **_kw) -> ForwardedExpansionResult:
        state["drifted"] = True
        return ForwardedExpansionResult(
            title="Chat History for Saved Groups",
            messages=[ForwardedSubMessage("Alice", "12:00", "Expanded body")],
            truncated=False,
        )

    monkeypatch.setattr(fetch_mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(fetch_mod, "expand_forwarded_card", fake_expand)

    page = fetch_mod.fetch_messages_page(limit=10, offset=0)
    assert page["returned_count"] == 6
    assert page["messages"][0]["text"] == "Topmost message must survive"
    assert page["messages"][-1]["forwarded_messages"][0]["text"] == "Expanded body"
    # At most 2 full-frame OCR calls total (initial frame + 1 `at_top` refresh after drift;
    # ZERO redundant OCR calls across the 4 plain messages above the expanded card!).
    assert state["ocr_calls"] <= 2


def test_midscreen_tall_entry_split_mmdd_timestamps_and_overlap_url_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. "Chat History for" + "聊天群" wrapped title join
    assert (
        fwd_mod._join_wrapped_card_title_lines("Chat History for", "聊天群")
        == "Chat History for 聊天群"
    )

    # 2. Split MM-DD / weekday / Chinese AM-PM / <3pt-gap English month timestamps next to long nicknames
    p_img, c_area = _make_popup_window_image(520, 520, light_mode=False)
    sec = (120, 120, 124)
    pri = (232, 232, 235)
    specs = [
        ("LongGroupMemberNickname_ABCDEFG", Rect(66.0, 68.0, 326.0, 14.0), sec),
        ("12-12", Rect(398.0, 68.0, 42.0, 13.0), sec),
        ("09:15", Rect(446.0, 68.0, 42.0, 13.0), sec),
        ("Msg 1", Rect(66.0, 90.0, 60.0, 15.0), pri),
        ("LongGroupMemberNickname_ABCDEFG", Rect(66.0, 140.0, 326.0, 14.0), sec),
        ("周一", Rect(404.0, 140.0, 32.0, 13.0), sec),
        ("14:25", Rect(442.0, 140.0, 46.0, 13.0), sec),
        ("Msg 2", Rect(66.0, 162.0, 60.0, 15.0), pri),
        ("Carol", Rect(66.0, 212.0, 44.0, 14.0), sec),
        ("Dec 12", Rect(404.0, 212.0, 42.0, 13.0), sec),
        ("14:55", Rect(448.0, 212.0, 42.0, 13.0), sec),  # gap = 2.0pt (<3pt)!
        ("Msg 3", Rect(66.0, 234.0, 60.0, 15.0), pri),
    ]
    boxes: list[OCRTextBox] = []
    for txt, r, col in specs:
        paint_text_box(p_img, r, col)
        boxes.append(OCRTextBox(txt, r, 0.99))
    _, entries, _ = parse_popup_frame_entries(
        p_img, c_area, boxes, at_top=True, at_bottom=True
    )
    assert [(e.sender, e.time, e.text) for e in entries] == [
        ("LongGroupMemberNickname_ABCDEFG", "12-12 09:15", "Msg 1"),
        ("LongGroupMemberNickname_ABCDEFG", "周一 14:25", "Msg 2"),
        ("Carol", "Dec 12 14:55", "Msg 3"),
    ]

    # 3. Mid-screen tall continuation frame (`at_top=False, at_bottom=False, ts_boxes=[]`)
    mid_img, mid_area = _make_popup_window_image(500, 420, light_mode=False)
    d_mid = ImageDraw.Draw(mid_img)
    d_mid.rectangle((20, int(mid_area.y) + 1, 52, int(mid_area.y) + 20), fill=(90, 130, 175))
    d_mid.rectangle((20, 404, 52, 419), fill=(170, 115, 95))
    mid_boxes: list[OCRTextBox] = []
    for txt, r, col in (
        ("Scabbards", Rect(66.0, mid_area.y + 1.0, 70.0, 13.0), sec),
        ("14:02", Rect(442.0, mid_area.y + 1.0, 42.0, 12.0), sec),
        ("Tall middle continuation line A", Rect(66.0, 120.0, 240.0, 15.0), pri),
        ("Tall middle continuation line B", Rect(66.0, 160.0, 240.0, 15.0), pri),
        ("Dave", Rect(66.0, 405.0, 40.0, 13.0), sec),
        ("14:09", Rect(442.0, 408.0, 42.0, 12.0), sec),
    ):
        paint_text_box(mid_img, r, col)
        mid_boxes.append(OCRTextBox(txt, r, 0.99))

    mid_orphans, mid_entries, _ = parse_popup_frame_entries(
        mid_img, mid_area, mid_boxes, at_top=False, at_bottom=False
    )
    assert mid_entries == []
    assert [b.text for b in mid_orphans] == [
        "Tall middle continuation line A",
        "Tall middle continuation line B",
    ]

    # 4. Multi-line overlap (`k = 2`) URL completion on last overlapping line (`idx == k - 1`)
    #    and `overlap >= 1` never falsely concatenating a short URL with a following token
    ov_res = fwd_mod._join_continuation_text(
        "Intro paragraph line\nSee https://docs.qq.com/doc/",
        [
            OCRTextBox("Intro paragraph line", Rect(66.0, 66.0, 180.0, 15.0), 0.99),
            OCRTextBox("See https://docs.qq.com/doc/", Rect(66.0, 86.0, 412.0, 15.0), 0.99),
            OCRTextBox("DVmN6VUFYb3pUZGhC", Rect(66.0, 106.0, 168.0, 15.0), 0.99),
            OCRTextBox("benchmark_notes", Rect(66.0, 128.0, 132.0, 15.0), 0.99),
        ],
        c_area,
        490.0,
    )
    assert (
        ov_res
        == "Intro paragraph line\nSee https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC\nbenchmark_notes"
    )

    # 5. `_find_matching_ax_window(..., exclude_main=True)` rejects mismatched-title Chat History
    #    windows at `dist == 0` AND same-title windows far away on another monitor (`dist > 44`)
    ax_other_hist = {"id": "other_hist"}
    ax_far_same = {"id": "far_same"}
    ax_map = {
        id(ax_other_hist): {
            fwd_mod.kAXTitleAttribute: "Chat History for Different Chat",
            fwd_mod.kAXPositionAttribute: (100.0, 100.0),
            fwd_mod.kAXSizeAttribute: (500.0, 420.0),
        },
        id(ax_far_same): {
            fwd_mod.kAXTitleAttribute: "Chat History for Target",
            fwd_mod.kAXPositionAttribute: (1900.0, 100.0),
            fwd_mod.kAXSizeAttribute: (500.0, 420.0),
        },
    }
    monkeypatch.setattr(fwd_mod, "AXUIElementCreateApplication", lambda _pid: "APP")
    monkeypatch.setattr(
        fwd_mod,
        "ax_get",
        lambda el, attr: (
            [ax_other_hist, ax_far_same]
            if el == "APP" and attr == fwd_mod.kAXWindowsAttribute
            else ax_map.get(id(el), {}).get(attr)
        ),
    )
    monkeypatch.setattr(fwd_mod, "axvalue_to_point", lambda v: v)
    monkeypatch.setattr(fwd_mod, "axvalue_to_size", lambda v: v)
    assert (
        fwd_mod._find_matching_ax_window(
            4321,
            Rect(100.0, 100.0, 500.0, 420.0),
            "Chat History for Target",
            exclude_main=True,
        )
        is None
    )


def test_merge_newer_forwarded_messages_preserves_distinct_templated_enumerated_rows() -> None:
    marker = "WX_E2E_SEARCH_20261227_X"
    # 1. 1-item downward scroll across 4 same-sender same-minute templated messages (#4..#1)
    f0 = [
        ForwardedSubMessage("SelfUser", "03:14", f"{marker} #4"),
        ForwardedSubMessage("SelfUser", "03:14", f"{marker} #3"),
        ForwardedSubMessage("SelfUser", "03:14", f"{marker} #2"),
    ]
    f1 = [
        ForwardedSubMessage("SelfUser", "03:14", f"{marker} #3"),
        ForwardedSubMessage("SelfUser", "03:14", f"{marker} #2"),
        ForwardedSubMessage("SelfUser", "03:14", f"{marker} #1"),
    ]
    merged, changed = merge_newer_forwarded_messages(f0, f1)
    assert changed is True
    assert [m.text for m in merged] == [
        f"{marker} #4",
        f"{marker} #3",
        f"{marker} #2",
        f"{marker} #1",
    ]

    # 2. Bottom-clipped 3-line Record #1 must NOT fuzzy-prefix-collapse into full 4-line Record #2
    clipped_r1 = [
        ForwardedSubMessage(
            "SelfUser",
            "03:14",
            f"{marker} record number 1 with enough words to wrap lines",
        )
    ]
    next_r2 = [
        ForwardedSubMessage(
            "SelfUser",
            "03:14",
            f"{marker} record number 2 with enough words to wrap lines and tail line",
        )
    ]
    merged_clip, _ = merge_newer_forwarded_messages(clipped_r1, next_r2)
    assert len(merged_clip) == 2

    # 3. CJK numeral templates ("第一版" .. "第四版") also stay distinct across 1-item scroll
    cjk_f0 = [
        ForwardedSubMessage("邦邦", "15:20", "每周系统实验汇总报告 第四版 完整结果已归档"),
        ForwardedSubMessage("邦邦", "15:20", "每周系统实验汇总报告 第三版 完整结果已归档"),
        ForwardedSubMessage("邦邦", "15:20", "每周系统实验汇总报告 第二版 完整结果已归档"),
    ]
    cjk_f1 = [
        ForwardedSubMessage("邦邦", "15:20", "每周系统实验汇总报告 第三版 完整结果已归档"),
        ForwardedSubMessage("邦邦", "15:20", "每周系统实验汇总报告 第二版 完整结果已归档"),
        ForwardedSubMessage("邦邦", "15:20", "每周系统实验汇总报告 第一版 完整结果已归档"),
    ]
    merged_cjk, _ = merge_newer_forwarded_messages(cjk_f0, cjk_f1)
    assert len(merged_cjk) == 4

    # 4. Confusable OCR digit/letter ('O3' vs '03') still aligns as same message
    ocr_a = [ForwardedSubMessage("SelfUser", "03:14", "Meeting at O3:14 in Room 210")]
    ocr_b = [ForwardedSubMessage("SelfUser", "03:14", "Meeting at 03:14 in Room 210")]
    merged_ocr, _ = merge_newer_forwarded_messages(ocr_a, ocr_b)
    assert len(merged_ocr) == 1

