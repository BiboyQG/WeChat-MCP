from __future__ import annotations

from PIL import Image, ImageDraw

from wechat_mcp.fetch_messages_by_chat_utils import (
    ChatMessage,
    detect_message_bubbles,
    fuse_bubbles_and_ocr,
    merge_older_messages,
)
from wechat_mcp.wechat_vision import (
    OCRTextBox,
    Rect,
    compute_row_profile,
    estimate_vertical_shift,
)


def test_detect_bubbles_and_fuse_multiline_cards_excluding_timestamps_and_nicknames() -> None:
    # Dark mode chat canvas (30, 30, 31) inside a 1080x900 window, message_area x=[300..1080], y=[52..730]
    img = Image.new("RGB", (1080, 900), (30, 30, 31))
    draw = ImageDraw.Draw(img)
    ma = Rect(300.0, 52.0, 780.0, 678.0)

    # 1. Centered bare timestamp text strokes on (30, 30, 31) canvas at y=80..94
    for x in range(650, 730, 4):
        draw.rectangle((x, 82, x + 1, 93), fill=(125, 125, 128))
    ts_ocr = OCRTextBox("Yesterday 14:20", Rect(650.0, 80.0, 80.0, 14.0), 0.9)

    # 2. Left avatar + bare group sender nickname above a 2-line OTHER dark-gray bubble
    draw.rectangle((318, 120, 354, 156), fill=(90, 130, 180))  # OTHER avatar
    for x in range(368, 425, 5):
        draw.rectangle((x, 122, x + 2, 134), fill=(127, 127, 130))  # bare nickname strokes
    nick_ocr = OCRTextBox("Tommy", Rect(368.0, 120.0, 58.0, 15.0), 0.9)

    draw.rectangle((368, 142, 740, 206), fill=(47, 47, 48))  # 2-line OTHER bubble
    other_l1 = OCRTextBox("First line from friend", Rect(380.0, 152.0, 220.0, 16.0), 0.95)
    other_l2 = OCRTextBox("Second line here", Rect(380.0, 174.0, 160.0, 16.0), 0.95)

    # 3. Right-aligned green ME text bubble + ME avatar
    draw.rectangle((1024, 235, 1060, 271), fill=(180, 140, 90))  # ME avatar
    draw.rectangle((770, 235, 1008, 275), fill=(68, 207, 141))  # ME green bubble
    me_ocr = OCRTextBox("Sounds great!", Rect(784.0, 247.0, 120.0, 16.0), 1.0)

    # 4. Right-aligned dark-gray ME File Card (must classify as ME by alignment, NOT OTHER!)
    draw.rectangle((1024, 305, 1060, 341), fill=(180, 140, 90))
    draw.rectangle((757, 305, 1004, 392), fill=(47, 47, 48))
    file_l1 = OCRTextBox("report_final.pdf", Rect(768.0, 318.0, 160.0, 16.0), 0.95)
    file_l2 = OCRTextBox("2.4 MB", Rect(768.0, 358.0, 52.0, 14.0), 0.90)

    bubbles = detect_message_bubbles(img, ma)
    assert len(bubbles) == 3
    assert [b.sender for b in bubbles] == ["OTHER", "ME", "ME"]

    msgs = fuse_bubbles_and_ocr(
        bubbles,
        [ts_ocr, nick_ocr, other_l1, other_l2, me_ocr, file_l1, file_l2],
        ma,
    )
    assert msgs == [
        ChatMessage(sender="OTHER", text="First line from friend\nSecond line here"),
        ChatMessage(sender="ME", text="Sounds great!"),
        ChatMessage(sender="ME", text="report_final.pdf\n2.4 MB"),
    ]


def test_drop_top_clipped_bubble_until_history_top() -> None:
    img = Image.new("RGB", (800, 600), (30, 30, 31))
    draw = ImageDraw.Draw(img)
    ma = Rect(260.0, 52.0, 540.0, 420.0)

    # Bubble 0 clipped against top header y=52
    draw.rectangle((328, 52, 560, 86), fill=(47, 47, 48))
    # Bubble 1 fully visible
    draw.rectangle((560, 120, 730, 160), fill=(68, 207, 141))

    bubbles = detect_message_bubbles(img, ma)
    ocr = [
        OCRTextBox("partial clipped line", Rect(340.0, 60.0, 160.0, 15.0), 0.9),
        OCRTextBox("complete bottom reply", Rect(572.0, 132.0, 140.0, 15.0), 1.0),
    ]

    mid_scroll = fuse_bubbles_and_ocr(bubbles, ocr, ma, drop_top_clipped=True)
    assert mid_scroll == [ChatMessage(sender="ME", text="complete bottom reply")]

    at_top = fuse_bubbles_and_ocr(bubbles, ocr, ma, drop_top_clipped=False)
    assert len(at_top) == 2
    assert at_top[0] == ChatMessage(sender="OTHER", text="partial clipped line")


def test_merge_older_messages_handles_duplicate_short_replies() -> None:
    # Accumulated history starts with ("ME", "OK"), ("OTHER", "Thanks")
    accumulated = [
        ChatMessage("ME", "OK"),
        ChatMessage("OTHER", "Thanks"),
        ChatMessage("ME", "OK"),
        ChatMessage("ME", "Bye"),
    ]
    # Upward frame contains an EVEN OLDER ("ME", "OK") before the overlapping pair!
    older_visible = [
        ChatMessage("OTHER", "Are we meeting at 3?"),
        ChatMessage("ME", "OK"),
        ChatMessage("ME", "OK"),
        ChatMessage("OTHER", "Thanks"),
    ]

    merged, added = merge_older_messages(older_visible, accumulated)
    assert added is True
    assert merged == [
        ChatMessage("OTHER", "Are we meeting at 3?"),
        ChatMessage("ME", "OK"),
        ChatMessage("ME", "OK"),
        ChatMessage("OTHER", "Thanks"),
        ChatMessage("ME", "OK"),
        ChatMessage("ME", "Bye"),
    ]


def test_estimate_vertical_shift_detects_upward_and_downward_motion() -> None:
    area = Rect(0.0, 0.0, 400.0, 400.0)
    img_before = Image.new("RGB", (400, 400), (30, 30, 31))
    d0 = ImageDraw.Draw(img_before)
    d0.rectangle((60, 120, 340, 170), fill=(68, 207, 141))
    d0.rectangle((60, 210, 280, 255), fill=(47, 47, 48))

    # Content moved DOWN by +64px (viewport scrolled UP towards older history)
    img_up = Image.new("RGB", (400, 400), (30, 30, 31))
    d1 = ImageDraw.Draw(img_up)
    d1.rectangle((60, 184, 340, 234), fill=(68, 207, 141))
    d1.rectangle((60, 274, 280, 319), fill=(47, 47, 48))

    # Content moved UP by -64px (viewport scrolled DOWN towards newer history)
    img_down = Image.new("RGB", (400, 400), (30, 30, 31))
    d2 = ImageDraw.Draw(img_down)
    d2.rectangle((60, 56, 340, 106), fill=(68, 207, 141))
    d2.rectangle((60, 146, 280, 191), fill=(47, 47, 48))

    p_before = compute_row_profile(img_before, area)
    p_up = compute_row_profile(img_up, area)
    p_down = compute_row_profile(img_down, area)

    assert abs(estimate_vertical_shift(p_before, p_up) - 64) <= 2
    assert abs(estimate_vertical_shift(p_before, p_down) - (-64)) <= 2
    assert estimate_vertical_shift(p_before, p_before) == 0


def test_merge_older_messages_tolerates_top_bubble_ocr_jitter() -> None:
    # Frame 0 top bubble had minor OCR jitter / partial edge artifact
    accumulated = [
        ChatMessage("OTHER", "Long paragraph at top edge with 1 typo!"),
        ChatMessage("ME", "Got it"),
        ChatMessage("OTHER", "See you at 5pm"),
    ]
    older_visible = [
        ChatMessage("ME", "Earlier message 1"),
        ChatMessage("OTHER", "Earlier message 2"),
        ChatMessage("OTHER", "Long paragraph at top edge with 0 typo."),
        ChatMessage("ME", "Got it"),
    ]

    merged, added = merge_older_messages(older_visible, accumulated)
    assert added is True
    assert len(merged) == 5
    assert merged[0].text == "Earlier message 1"
    assert merged[1].text == "Earlier message 2"
    assert merged[-1].text == "See you at 5pm"


def test_dense_wide_other_bubbles_in_compact_window_preserve_bg_and_sender() -> None:
    # Compact 720x560 window (message_area = 470x370) with >60% area covered by OTHER bubbles
    img = Image.new("RGB", (720, 560), (30, 30, 31))
    draw = ImageDraw.Draw(img)
    ma = Rect(250.0, 52.0, 470.0, 370.0)

    # Wide OTHER bubble 1 with left avatar and near-zero right margin (x=316..668)
    draw.rectangle((268, 66, 304, 102), fill=(95, 135, 185))
    draw.rectangle((316, 66, 668, 226), fill=(47, 47, 48))

    # Wide OTHER bubble 2 covering lower half
    draw.rectangle((268, 246, 304, 282), fill=(95, 135, 185))
    draw.rectangle((316, 246, 656, 404), fill=(47, 47, 48))

    bubbles = detect_message_bubbles(img, ma)
    assert len(bubbles) == 2
    assert [b.sender for b in bubbles] == ["OTHER", "OTHER"]

    # Top-clipped wide OTHER bubble (x=316..668, no left avatar visible) must still classify as OTHER, never ME
    img_clipped = Image.new("RGB", (720, 560), (30, 30, 31))
    draw_clipped = ImageDraw.Draw(img_clipped)
    draw_clipped.rectangle((316, 52, 668, 210), fill=(47, 47, 48))
    clipped_bubbles = detect_message_bubbles(img_clipped, ma)
    assert len(clipped_bubbles) == 1
    assert clipped_bubbles[0].sender == "OTHER"


def test_drop_bottom_clipped_and_inline_emoji_gap_word_order() -> None:
    img = Image.new("RGB", (800, 600), (30, 30, 31))
    draw = ImageDraw.Draw(img)
    ma = Rect(260.0, 52.0, 540.0, 420.0)

    # Complete bubble with an inline graphical emoji creating a 30pt horizontal gap
    # where right phrase y is 0.8pt higher than left phrase y
    draw.rectangle((278, 120, 314, 156), fill=(95, 135, 185))
    draw.rectangle((324, 120, 620, 162), fill=(47, 47, 48))
    # Bottom-clipped bubble touching message_area.bottom (472)
    draw.rectangle((540, 434, 730, 471), fill=(68, 207, 141))

    bubbles = detect_message_bubbles(img, ma)
    ocr = [
        OCRTextBox("Sounds good", Rect(336.0, 134.0, 86.0, 15.0), 0.98),
        OCRTextBox("see you at 5", Rect(452.0, 133.2, 88.0, 15.0), 0.98),
        OCRTextBox("already fetched truncated top half", Rect(550.0, 444.0, 165.0, 15.0), 0.95),
    ]

    msgs = fuse_bubbles_and_ocr(
        bubbles, ocr, ma, drop_top_clipped=True, drop_bottom_clipped=True
    )
    assert msgs == [ChatMessage(sender="OTHER", text="Sounds good see you at 5")]


def test_estimate_vertical_shift_odd_max_shift_and_overshoot_blank_rejection() -> None:
    # Compact message_area height=370 -> profile length 354 -> odd max_shift=177
    area = Rect(250.0, 52.0, 470.0, 370.0)
    img0 = Image.new("RGB", (720, 560), (30, 30, 31))
    d0 = ImageDraw.Draw(img0)
    d0.rectangle((320, 120, 620, 122), fill=(210, 210, 215))
    d0.rectangle((320, 140, 580, 182), fill=(68, 207, 141))

    # Even displacement dy=+64 must be detected accurately even when max_shift is odd
    img_even = Image.new("RGB", (720, 560), (30, 30, 31))
    d1 = ImageDraw.Draw(img_even)
    d1.rectangle((320, 184, 620, 186), fill=(210, 210, 215))
    d1.rectangle((320, 204, 580, 246), fill=(68, 207, 141))

    # Overshoot displacement (+240 > max_shift=177) leaving pure blank overlap must return 0, never negative
    img_overshoot = Image.new("RGB", (720, 560), (30, 30, 31))
    d2 = ImageDraw.Draw(img_overshoot)
    d2.rectangle((320, 360, 620, 362), fill=(210, 210, 215))
    d2.rectangle((320, 380, 580, 420), fill=(68, 207, 141))

    p0 = compute_row_profile(img0, area)
    p_even = compute_row_profile(img_even, area)
    p_over = compute_row_profile(img_overshoot, area)

    assert estimate_vertical_shift(p0, p_even) == 64
    assert estimate_vertical_shift(p0, p_over) == 0

    # Tall portrait window (1080x1879) 35% upward scroll (~560px) must be detected (>450px)
    tall_area = Rect(300.0, 52.0, 780.0, 1627.0)
    tall0 = Image.new("RGB", (1080, 1879), (30, 30, 31))
    dt0 = ImageDraw.Draw(tall0)
    dt0.rectangle((370, 260, 880, 320), fill=(68, 207, 141))
    tall1 = Image.new("RGB", (1080, 1879), (30, 30, 31))
    dt1 = ImageDraw.Draw(tall1)
    dt1.rectangle((370, 820, 880, 880), fill=(68, 207, 141))
    assert estimate_vertical_shift(
        compute_row_profile(tall0, tall_area),
        compute_row_profile(tall1, tall_area),
    ) == 560


def test_get_upward_scroll_sign_restores_viewport_after_probe(monkeypatch) -> None:
    import wechat_mcp.wechat_accessibility as wa
    from wechat_mcp.wechat_vision import WindowSnapshot

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", None)
    monkeypatch.setattr(wa.time, "sleep", lambda _s: None)

    scroll_area = Rect(0.0, 0.0, 360.0, 320.0)
    win_info = {"window_id": 99, "bounds": scroll_area}
    scroll_pos = 100
    dispatched: list[int] = []

    def fake_capture(_win):
        img = Image.new("RGB", (360, 320), (30, 30, 31))
        draw = ImageDraw.Draw(img)
        # Simulate Mos-inverted scrolling: +delta moves viewport DOWN (content UP)
        y = 160 - (scroll_pos - 100)
        draw.rectangle((40, y, 300, y + 44), fill=(68, 207, 141))
        return WindowSnapshot(
            window_id=99,
            title="Weixin",
            bounds=scroll_area,
            cg_image=None,
            image_1x=img,
        )

    def fake_scroll(_center, delta_lines: int):
        nonlocal scroll_pos
        dispatched.append(delta_lines)
        # Mos-inverted: +delta increases scroll_pos (scrolls down)
        scroll_pos += delta_lines * 10

    monkeypatch.setattr(wa, "capture_window", fake_capture)
    monkeypatch.setattr(wa, "post_scroll", fake_scroll)

    sign = wa.get_upward_scroll_sign(win_info, scroll_area)
    assert sign == -1
    assert len(dispatched) == 2
    assert dispatched[0] == -dispatched[1]
    assert scroll_pos == 100


def test_merge_older_messages_never_deletes_interior_messages_on_repeated_ok() -> None:
    old1 = [
        ChatMessage("OTHER", "Are you free?"),
        ChatMessage("ME", "OK"),
        ChatMessage("OTHER", "See you at 5"),
        ChatMessage("OTHER", "Wait actually 6"),
    ]
    acc1 = [
        ChatMessage("ME", "OK"),
        ChatMessage("OTHER", "Great, booked the room"),
    ]
    merged1, added1 = merge_older_messages(old1, acc1)
    assert added1 is True
    assert len(merged1) == 6

    old2 = [
        ChatMessage("OTHER", "Hi"),
        ChatMessage("ME", "OK"),
        ChatMessage("OTHER", "Thanks"),
        ChatMessage("ME", "OK"),
    ]
    acc2 = [
        ChatMessage("ME", "OK"),
        ChatMessage("OTHER", "Thanks"),
        ChatMessage("ME", "Bye"),
    ]
    merged2, added2 = merge_older_messages(old2, acc2)
    assert added2 is True
    assert [m.text for m in merged2] == ["Hi", "OK", "Thanks", "OK", "Thanks", "Bye"]

    # Upgrade truncated top prefix when j == start_i == 1
    old3 = [
        ChatMessage("OTHER", "Full two-line message\nwith second line"),
        ChatMessage("ME", "Got it"),
        ChatMessage("OTHER", "See you soon"),
    ]
    acc3 = [
        ChatMessage("OTHER", "with second line"),
        ChatMessage("ME", "Got it"),
        ChatMessage("OTHER", "See you soon"),
    ]
    merged3, added3 = merge_older_messages(old3, acc3)
    assert added3 is True
    assert merged3[0].text == "Full two-line message\nwith second line"


def test_merge_older_messages_tolerates_mid_overlap_ocr_indel_on_tall_screens() -> None:
    # Real-world portrait display case: 16 overlapping bubbles across two frames,
    # where 1 tiny 4-char thumbnail text box appeared in Frame 0 but not Frame 1.
    acc = [
        ChatMessage("ME", "Long technical paragraph number one with plenty of words"),
        ChatMessage("ME", "Second multiline message in history"),
        ChatMessage("ME", "1234"),  # transient 4-char OCR box on an image thumbnail
        ChatMessage("ME", "Short tail A"),
        ChatMessage("ME", "Short tail B"),
        ChatMessage("ME", "Newest bottom message"),
    ]
    old = [
        ChatMessage("ME", "Genuinely older message revealed at top"),
        ChatMessage("ME", "Long technical paragraph number one with plenty of words"),
        ChatMessage("ME", "Second multiline message in history"),
        ChatMessage("ME", "Short tail A"),
        ChatMessage("ME", "Short tail B"),
    ]
    merged, added = merge_older_messages(old, acc)
    assert added is True
    assert len(merged) == 7
    assert merged[0].text == "Genuinely older message revealed at top"
    assert merged[-1].text == "Newest bottom message"




