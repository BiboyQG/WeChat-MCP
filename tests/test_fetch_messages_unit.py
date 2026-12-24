from __future__ import annotations

from conftest import make_dark_wechat_window, make_snapshot
from PIL import Image, ImageDraw

from wechat_mcp.fetch_messages_by_chat_utils import (
    ChatMessage,
    detect_message_bubbles,
    fuse_bubbles_and_ocr,
    merge_older_messages,
    slice_messages_page,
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
        ChatMessage(
            sender="OTHER",
            text="First line from friend\nSecond line here",
            sender_name="Tommy",
        ),
        ChatMessage(sender="ME", text="Sounds great!"),
        ChatMessage(sender="ME", text="report_final.pdf\n2.4 MB"),
    ]
    assert msgs[0].to_dict() == {
        "sender": "OTHER",
        "sender_name": "Tommy",
        "text": "First line from friend\nSecond line here",
    }
    assert "sender_name" not in msgs[1].to_dict()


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


def _install_scroll_calibration_mock(
    monkeypatch,
    wa,
    *,
    window_id: int,
    win_bounds: Rect,
    initial_pos: int,
    min_pos: int | None,
    max_pos: int | None,
    px_per_delta_line: int,
    render_frame,
) -> tuple[dict[str, int], list[int], dict[str, object]]:
    from wechat_mcp.wechat_vision import WindowSnapshot

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", None)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 14.0)
    monkeypatch.setattr(wa.time, "sleep", lambda _s: None)

    state = {"pos": initial_pos}
    dispatched: list[int] = []
    win_info: dict[str, object] = {"window_id": window_id, "bounds": win_bounds}

    def fake_capture(_win):
        img = render_frame(state["pos"])
        return WindowSnapshot(window_id, "Weixin", win_bounds, None, img)

    def fake_scroll(_center, delta_lines: int):
        dispatched.append(delta_lines)
        nxt = state["pos"] + delta_lines * px_per_delta_line
        if min_pos is not None:
            nxt = max(min_pos, nxt)
        if max_pos is not None:
            nxt = min(max_pos, nxt)
        state["pos"] = nxt

    monkeypatch.setattr(wa, "capture_window", fake_capture)
    monkeypatch.setattr(wa, "post_scroll", fake_scroll)
    return state, dispatched, win_info


def _render_single_bar_frame(
    width: int, height: int, y_base: int, pos: int, bar_h: int = 48
) -> Image.Image:
    img = Image.new("RGB", (width, height), (30, 30, 31))
    ImageDraw.Draw(img).rectangle(
        (40, y_base - pos, 300, y_base - pos + bar_h), fill=(68, 207, 141)
    )
    return img


def test_get_upward_scroll_sign_restores_viewport_after_probe(monkeypatch) -> None:
    import wechat_mcp.wechat_accessibility as wa

    scroll_area = Rect(0.0, 0.0, 360.0, 320.0)
    # Simulate Mos-inverted scrolling: +delta moves viewport DOWN (increases pos)
    state, dispatched, win_info = _install_scroll_calibration_mock(
        monkeypatch,
        wa,
        window_id=99,
        win_bounds=scroll_area,
        initial_pos=100,
        min_pos=None,
        max_pos=None,
        px_per_delta_line=10,
        render_frame=lambda pos: _render_single_bar_frame(360, 320, 260, pos, bar_h=44),
    )

    sign = wa.get_upward_scroll_sign(win_info, scroll_area)
    assert sign == -1
    assert len(dispatched) == 3
    assert sum(dispatched) == 0
    assert state["pos"] == 100
    # Calibrated 10px/line gain yields small 6-7 line step on a 193pt short viewport (500x444)
    assert 5 <= wa.compute_scroll_lines(193.0 * 0.34, min_lines=2, max_lines=32) <= 8

    # Periodic green bubbles of varying width in a 500x444 (193pt tall) viewport must NOT alias to negative shift
    compact_ma = Rect(136.0, 52.0, 364.0, 193.0)
    f0 = Image.new("RGB", (500, 444), (30, 30, 31))
    df0 = ImageDraw.Draw(f0)
    df0.rectangle((360, 92, 430, 132), fill=(68, 207, 141))   # short right bubble
    df0.rectangle((210, 158, 430, 198), fill=(68, 207, 141))  # wide right bubble (period 66px)

    f1 = Image.new("RGB", (500, 444), (30, 30, 31))
    df1 = ImageDraw.Draw(f1)
    df1.rectangle((240, 64, 430, 104), fill=(68, 207, 141))   # newly revealed bubble entering top
    df1.rectangle((360, 130, 430, 170), fill=(68, 207, 141))  # short bubble shifted +38px
    df1.rectangle((210, 196, 430, 236), fill=(68, 207, 141))  # wide bubble shifted +38px

    assert estimate_vertical_shift(
        compute_row_profile(f0, compact_ma),
        compute_row_profile(f1, compact_ma),
    ) == 38


def test_scroll_calibration_short_headroom_partial_clamp_and_tall_small_shift(
    monkeypatch,
) -> None:
    import wechat_mcp.wechat_accessibility as wa

    # 1. Tall portrait 1080x1879 sparse viewport with a small 14px shift (high r0 > 0.94, low zero_mae < 4)
    # must NOT falsely collapse to 0 shift.
    tall_area = Rect(300.0, 52.0, 780.0, 1627.0)
    t0 = Image.new("RGB", (1080, 1879), (30, 30, 31))
    ImageDraw.Draw(t0).rectangle((380, 400, 920, 720), fill=(68, 207, 141))
    t1 = Image.new("RGB", (1080, 1879), (30, 30, 31))
    ImageDraw.Draw(t1).rectangle((380, 414, 920, 734), fill=(68, 207, 141))
    assert (
        estimate_vertical_shift(
            compute_row_profile(t0, tall_area),
            compute_row_profile(t1, tall_area),
        )
        == 14
    )

    # 2. Short-headroom chat under Mos-inverted scrolling: only 32px of upward headroom left,
    # so step 1 (-probe) moves +32px and hits top (0), step 2 moves 0px, and restore (+2*probe)
    # moves back down to original scroll_pos=32. Must calibrate sign == -1, never +1!
    scroll_area = Rect(0.0, 0.0, 360.0, 300.0)
    state_short, _, win_short = _install_scroll_calibration_mock(
        monkeypatch,
        wa,
        window_id=101,
        win_bounds=scroll_area,
        initial_pos=32,
        min_pos=0,
        max_pos=32,
        px_per_delta_line=20,
        render_frame=lambda pos: _render_single_bar_frame(360, 300, 140, pos),
    )
    assert wa.get_upward_scroll_sign(win_short, scroll_area) == -1
    assert state_short["pos"] == 32

    # 3. Partial boundary clamp on step 2 (probe=2, 25px/line -> dy1=+50px, dy2=+10px clamped at top):
    # _CACHED_PX_PER_LINE must reflect unclipped 25.0px/line rather than 15.0px/line.
    tall_scroll_area = Rect(0.0, 0.0, 360.0, 480.0)  # len(prof0)=464 -> probe=2
    _, _, win_partial = _install_scroll_calibration_mock(
        monkeypatch,
        wa,
        window_id=102,
        win_bounds=tall_scroll_area,
        initial_pos=60,
        min_pos=0,
        max_pos=60,
        px_per_delta_line=25,
        render_frame=lambda pos: _render_single_bar_frame(360, 480, 220, pos),
    )
    assert wa.get_upward_scroll_sign(win_partial, tall_scroll_area) == -1
    assert abs(wa._CACHED_PX_PER_LINE - 25.0) <= 1.5

    # 4. Huge 590x1000 image card on 1080x1879 tall screen shifted by +12px (r0 > 0.985, zero_mae >= 2.0)
    h0 = Image.new("RGB", (1080, 1879), (30, 30, 31))
    ImageDraw.Draw(h0).rectangle((370, 300, 960, 1300), fill=(68, 207, 141))
    h1 = Image.new("RGB", (1080, 1879), (30, 30, 31))
    ImageDraw.Draw(h1).rectangle((370, 312, 960, 1312), fill=(68, 207, 141))
    assert (
        estimate_vertical_shift(
            compute_row_profile(h0, tall_area),
            compute_row_profile(h1, tall_area),
        )
        == 12
    )

    # 5. High-gain 80px/line smooth scroll on 500x444 (len(prof0)=177, max_measurable=88)
    # where 2 steps (160px) exceed n//2 on a non-periodic canvas under Mos-inverted sign=-1.
    min_ma = Rect(136.0, 52.0, 364.0, 193.0)
    hi_bubbles = [
        (160, 120, 34, (47, 47, 48)),
        (310, 140, 38, (68, 207, 141)),
        (160, 230, 44, (47, 47, 48)),
        (260, 190, 32, (68, 207, 141)),
        (160, 175, 52, (47, 47, 48)),
        (340, 110, 36, (68, 207, 141)),
        (160, 260, 40, (47, 47, 48)),
        (290, 160, 36, (68, 207, 141)),
    ]

    def render_hi_gain(pos: int) -> Image.Image:
        img = Image.new("RGB", (500, 444), (30, 30, 31))
        d = ImageDraw.Draw(img)
        for idx, (bx, bw, bh, col) in enumerate(hi_bubbles):
            by = 60 + idx * 92 - pos
            d.rectangle((bx, by, bx + bw, by + bh), fill=col)
        return img

    state_hi, _, win_min = _install_scroll_calibration_mock(
        monkeypatch,
        wa,
        window_id=103,
        win_bounds=Rect(0.0, 0.0, 500.0, 444.0),
        initial_pos=400,
        min_pos=0,
        max_pos=600,
        px_per_delta_line=80,
        render_frame=render_hi_gain,
    )
    assert wa.get_upward_scroll_sign(win_min, min_ma) == -1
    assert abs(wa._CACHED_PX_PER_LINE - 80.0) <= 2.0
    assert state_hi["pos"] == 400

    # 6. Asymmetric short-headroom boundary fallback must NOT double-count -2*trial_delta gain.
    asym_area = Rect(0.0, 0.0, 360.0, 320.0)
    _, _, win_asym = _install_scroll_calibration_mock(
        monkeypatch,
        wa,
        window_id=104,
        win_bounds=asym_area,
        initial_pos=25,
        min_pos=0,
        max_pos=50,
        px_per_delta_line=-25,
        render_frame=lambda pos: _render_single_bar_frame(360, 320, 180, pos),
    )
    assert wa.get_upward_scroll_sign(win_asym, asym_area) == 1
    assert abs(wa._CACHED_PX_PER_LINE - 25.0) <= 1.5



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


def test_slice_messages_page_paginates_older_windows_without_duplication() -> None:
    full_history = [ChatMessage("OTHER" if i % 2 else "ME", f"m{i}") for i in range(1, 13)]

    # Page 1: newest 5 messages [m8..m12] when raw collector gathered 6+ messages [m7..m12]
    p1 = slice_messages_page(full_history[-6:], exhausted=False, limit=5, offset=0)
    assert [m["text"] for m in p1["messages"]] == ["m8", "m9", "m10", "m11", "m12"]
    assert p1["has_more"] is True
    assert p1["next_offset"] == 5

    # Page 2: preceding 5 older messages [m3..m7] (zero overlap with p1!)
    p2 = slice_messages_page(full_history[-11:], exhausted=False, limit=5, offset=5)
    assert [m["text"] for m in p2["messages"]] == ["m3", "m4", "m5", "m6", "m7"]
    assert p2["has_more"] is True
    assert p2["next_offset"] == 10

    # Page 3: hits top of history (exhausted=True) with remaining 2 oldest messages [m1, m2]
    p3 = slice_messages_page(full_history, exhausted=True, limit=5, offset=10)
    assert [m["text"] for m in p3["messages"]] == ["m1", "m2"]
    assert p3["returned_count"] == 2
    assert p3["has_more"] is False
    assert p3["next_offset"] is None

    # Page 4 beyond top returns empty with has_more=False
    p4 = slice_messages_page(full_history, exhausted=True, limit=5, offset=12)
    assert p4["messages"] == []
    assert p4["has_more"] is False
    assert p4["next_offset"] is None

    # Runtime type reflection on public pagination helpers must resolve cleanly
    import typing
    from wechat_mcp.fetch_messages_by_chat_utils import fetch_messages_page

    assert typing.get_type_hints(slice_messages_page)["return"] == dict[str, typing.Any]
    assert typing.get_type_hints(fetch_messages_page)["return"] == dict[str, typing.Any]


def test_light_mode_detects_gray_other_bubbles_pastel_green_me_and_white_cards() -> None:
    # Empirically measured WeChat 4.2 Light Mode canvas: (250, 250, 250)
    img = Image.new("RGB", (964, 741), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    ma = Rect(300.0, 51.0, 664.0, 489.0)

    # 1. Centered bare Chinese timestamp strokes on (250, 250, 250) canvas
    for x in range(590, 670, 4):
        draw.rectangle((x, 78, x + 1, 89), fill=(175, 175, 178))
    ts_ocr = OCRTextBox("昨天 14:20", Rect(590.0, 76.0, 80.0, 14.0), 0.95)

    # 2. Left avatar + bare group sender nickname + Light Mode OTHER gray bubble (238, 238, 240)
    draw.rectangle((318, 112, 354, 148), fill=(235, 240, 248))  # light pastel avatar
    for x in range(368, 416, 5):
        draw.rectangle((x, 114, x + 2, 126), fill=(160, 160, 163))
    nick_ocr = OCRTextBox("张老师", Rect(368.0, 112.0, 48.0, 15.0), 0.95)

    draw.rectangle((368, 134, 680, 196), fill=(238, 238, 240))
    other_l1 = OCRTextBox("明天下午三点开组会", Rect(380.0, 144.0, 180.0, 16.0), 0.98)
    other_l2 = OCRTextBox("记得带上实验结果", Rect(380.0, 166.0, 160.0, 16.0), 0.98)

    # 3. Right-aligned Light Mode ME pastel green bubble (159, 240, 161)
    draw.rectangle((908, 224, 944, 260), fill=(195, 165, 130))
    draw.rectangle((720, 224, 892, 263), fill=(159, 240, 161))
    me_ocr = OCRTextBox("收到，准时参加！", Rect(734.0, 236.0, 140.0, 16.0), 0.99)

    # 4. Right-aligned pure-white (255, 255, 255) ME file card on (250, 250, 250) canvas (diff = 5)
    draw.rectangle((908, 292, 944, 328), fill=(195, 165, 130))
    draw.rectangle((650, 292, 892, 374), fill=(255, 255, 255))
    file_l1 = OCRTextBox("组会汇报_终稿.pdf", Rect(664.0, 306.0, 165.0, 16.0), 0.98)
    file_l2 = OCRTextBox("3.8 MB", Rect(664.0, 344.0, 54.0, 14.0), 0.95)

    bubbles = detect_message_bubbles(img, ma)
    assert len(bubbles) == 3
    assert [b.sender for b in bubbles] == ["OTHER", "ME", "ME"]

    msgs = fuse_bubbles_and_ocr(
        bubbles,
        [ts_ocr, nick_ocr, other_l1, other_l2, me_ocr, file_l1, file_l2],
        ma,
    )
    assert msgs == [
        ChatMessage(
            sender="OTHER",
            text="明天下午三点开组会\n记得带上实验结果",
            sender_name="张老师",
        ),
        ChatMessage(sender="ME", text="收到，准时参加！"),
        ChatMessage(sender="ME", text="组会汇报_终稿.pdf\n3.8 MB"),
    ]
    assert list(msgs[0].to_dict().keys()) == ["sender", "sender_name", "text"]


def test_fetch_messages_page_recovers_top_clipped_bubble_without_duplicate_ocr(
    monkeypatch,
) -> None:
    import wechat_mcp.fetch_messages_by_chat_utils as fmu
    import wechat_mcp.wechat_accessibility as wa
    from wechat_mcp.wechat_vision import WindowSnapshot

    w, h = 964, 741
    win_bounds = Rect(0.0, 0.0, float(w), float(h))
    world_bubbles = [
        (52, 368, 660, (47, 47, 48), "Top oldest bubble msg 1"),
        (160, 690, 892, (68, 207, 141), "Reply msg 2"),
        (270, 368, 680, (47, 47, 48), "Discussion msg 3"),
        (380, 700, 892, (68, 207, 141), "Reply msg 4"),
        (490, 368, 650, (47, 47, 48), "Newest bottom msg 5"),
    ]

    def build_frame(pos: int) -> tuple[WindowSnapshot, list[OCRTextBox]]:
        img = make_dark_wechat_window(w, h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540)
        draw = ImageDraw.Draw(img)

        boxes: list[OCRTextBox] = []
        for wy, bx0, bx1, col, txt in world_bubbles:
            sy0 = 52 + (wy - 52) - pos
            sy1 = sy0 + 44
            if sy1 <= 53 or sy0 >= 539:
                continue
            cy0 = max(52, sy0)
            cy1 = min(539, sy1)
            if cy1 - cy0 >= 24:
                if col == (47, 47, 48):
                    draw.rectangle(
                        (318, cy0, 354, min(539, cy0 + 36)), fill=(90, 130, 180)
                    )
                draw.rectangle((bx0, cy0, bx1, cy1), fill=col)
                ty = cy0 + 10
                if ty + 14 <= cy1:
                    boxes.append(
                        OCRTextBox(
                            txt, Rect(float(bx0 + 14), float(ty), 160.0, 14.0), 0.98
                        )
                    )
        return WindowSnapshot(1, "Weixin", win_bounds, None, img), boxes

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 14.0)

    scroll_pos = {"p": 140}
    counts = {"capture": 0, "layout": 0, "ocr": 0}
    orig_layout = fmu.detect_main_window_layout

    monkeypatch.setattr(fmu, "activate_wechat", lambda: 1234)
    monkeypatch.setattr(
        fmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": win_bounds},
    )

    def fake_capture(_win):
        counts["capture"] += 1
        return build_frame(scroll_pos["p"])[0]

    def spy_layout(im):
        counts["layout"] += 1
        return orig_layout(im)

    def fake_ocr(_snap, _area):
        counts["ocr"] += 1
        return build_frame(scroll_pos["p"])[1]

    def fake_scroll(_center, delta: int):
        scroll_pos["p"] = max(0, min(140, scroll_pos["p"] - delta * 14))

    monkeypatch.setattr(fmu, "capture_window", fake_capture)
    monkeypatch.setattr(fmu, "detect_main_window_layout", spy_layout)
    monkeypatch.setattr(fmu, "ocr_region", fake_ocr)
    monkeypatch.setattr(fmu, "post_scroll", fake_scroll)
    monkeypatch.setattr(fmu.time, "sleep", lambda _s: None)

    page = fmu.fetch_messages_page(limit=50, offset=0)
    assert [m["text"] for m in page["messages"]] == [
        "Top oldest bubble msg 1",
        "Reply msg 2",
        "Discussion msg 3",
        "Reply msg 4",
        "Newest bottom msg 5",
    ]
    assert page["has_more"] is False
    # OCR runs once at bottom and once upon first reaching top — NOT repeated on stationary at_top
    assert counts["ocr"] == 2
    assert counts["layout"] == 1
    assert counts["capture"] == 8
    assert scroll_pos["p"] == 140


def test_pixel_scroll_overlay_noise_tolerance_and_deep_history_bottom_restore(
    monkeypatch,
) -> None:
    import wechat_mcp.fetch_messages_by_chat_utils as fmu
    import wechat_mcp.wechat_accessibility as wa
    from wechat_mcp.wechat_vision import WindowSnapshot

    # 1. Verify post_scroll dispatches kCGScrollEventUnitPixel scaled by _PIXEL_SCROLL_UNIT_PX
    recorded_events: list[tuple[int, int, tuple[float, float]]] = []

    def fake_create_wheel(_src, unit: int, wheel_count: int, delta: int):
        assert wheel_count == 1
        return {"unit": unit, "delta": delta, "loc": (0.0, 0.0)}

    def fake_set_loc(ev, pt):
        ev["loc"] = (float(pt.x), float(pt.y))

    def fake_post(_tap, ev):
        recorded_events.append((ev["unit"], ev["delta"], ev["loc"]))

    monkeypatch.setattr(wa, "CGEventCreateScrollWheelEvent", fake_create_wheel)
    monkeypatch.setattr(wa, "CGEventSetLocation", fake_set_loc)
    monkeypatch.setattr(wa, "CGEventPost", fake_post)

    wa.post_scroll((420.5, 310.0), 25)
    assert recorded_events == [
        (wa.kCGScrollEventUnitPixel, 25 * wa._PIXEL_SCROLL_UNIT_PX, (420.5, 310.0))
    ]

    # 2. Stationary bottom viewport with right-edge scrollbar fade & subtle compositor noise
    # must exit scroll_to_bottom in 1 burst (2 captures total), not spin for 18-30 rounds.
    w, h = 964, 741
    win_bounds = Rect(0.0, 0.0, float(w), float(h))
    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 20.0)
    monkeypatch.setattr(fmu, "activate_wechat", lambda: 1)
    monkeypatch.setattr(fmu, "ensure_main_window_frontmost", lambda *_a, **_kw: None)
    monkeypatch.setattr(fmu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        fmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": win_bounds},
    )

    frame_idx = {"n": 0}

    def noisy_stationary_capture(_win):
        idx = frame_idx["n"]
        frame_idx["n"] += 1
        img = make_dark_wechat_window(w, h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540)
        draw = ImageDraw.Draw(img)
        draw.rectangle((690, 460, 892, 504), fill=(68, 207, 141))
        # Fading overlay scrollbar on the right edge (x = w - 14..w - 6) + subtle +-3 interior jitter
        sb_shade = 40 + (idx * 55) % 140
        draw.rectangle((w - 14, 180, w - 6, 360), fill=(sb_shade, sb_shade, sb_shade))
        jitter = (idx % 3) * 2
        draw.rectangle((500, 70, 520, 82), fill=(30 + jitter, 30 + jitter, 31 + jitter))
        return WindowSnapshot(1, "Weixin", win_bounds, None, img)

    monkeypatch.setattr(fmu, "capture_window", noisy_stationary_capture)
    monkeypatch.setattr(fmu, "post_scroll", lambda _c, _d: None)
    _, detected_ma, sign = fmu.scroll_to_bottom(1234)
    assert sign == 1
    assert frame_idx["n"] == 2

    # Yet a single small shifted bubble on a sparse tall frame MUST not be treated as stationary
    tall_ma = Rect(300.0, 52.0, 780.0, 1627.0)
    sparse_a = Image.new("RGB", (1080, 1879), (30, 30, 31))
    ImageDraw.Draw(sparse_a).rectangle((880, 700, 940, 736), fill=(68, 207, 141))
    sparse_b = Image.new("RGB", (1080, 1879), (30, 30, 31))
    ImageDraw.Draw(sparse_b).rectangle((880, 716, 940, 752), fill=(68, 207, 141))
    assert not fmu._signatures_match(
        fmu._message_area_signature(sparse_a, tall_ma),
        fmu._message_area_signature(sparse_b, tall_ma),
    )

    # 3. Deep 12-step upward history scan with per-event scroll clamping must still park
    # all the way back at bottom_pos=2400 via finally:_scroll_down_until_bottom.
    bottom_pos = 2400
    deep_pos = {"p": bottom_pos}
    distinct_phrases = [
        "Morning check-in on benchmark labels",
        "Uploaded the schema draft to repo",
        "Domain shift baseline finished running",
        "Format adaptation module looks promising",
        "Let us sync after the seminar today",
        "Table three needs error bar numbers",
        "Fixed the tokenization edge case",
        "Pushed clean ablation configs tonight",
        "Reviewer two asked about latency overhead",
        "Measured wall-clock throughput on Mac mini",
        "Dataset split script is deterministic now",
        "Added cross-format evaluation harness",
        "Check section four motivation paragraph",
        "Updated related work citations list",
        "Figure two layout fits single column",
        "Verified zero overlap across folds",
        "Running final sanity pass before freeze",
        "Shared slides link in the group thread",
        "Confirmed cluster job finished cleanly",
        "Will send camera-ready checklist soon",
        "Merged parser cleanup into main branch",
        "Double checked macro F1 calculation",
        "Ready to wrap up the experiment log",
        "Newest note at bottom of chat thread",
    ]
    world_msgs = [(80 + i * 115, txt) for i, txt in enumerate(distinct_phrases)]

    def build_deep_frame(pos: int) -> tuple[WindowSnapshot, list[OCRTextBox]]:
        img = make_dark_wechat_window(w, h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540)
        draw = ImageDraw.Draw(img)
        boxes: list[OCRTextBox] = []
        for idx, (wy, txt) in enumerate(world_msgs):
            sy0 = 52 + wy - pos
            sy1 = sy0 + 42
            if sy1 <= 53 or sy0 >= 539:
                continue
            cy0, cy1 = max(52, sy0), min(539, sy1)
            if cy1 - cy0 >= 24:
                is_me = idx % 2 == 1
                bx0, bx1 = (680, 892) if is_me else (368, 620)
                col = (68, 207, 141) if is_me else (47, 47, 48)
                if not is_me:
                    draw.rectangle((318, cy0, 354, min(539, cy0 + 36)), fill=(90, 130, 180))
                draw.rectangle((bx0, cy0, bx1, cy1), fill=col)
                if cy0 + 24 <= cy1:
                    boxes.append(OCRTextBox(txt, Rect(float(bx0 + 12), float(cy0 + 10), 150.0, 14.0), 0.98))
        return WindowSnapshot(1, "Weixin", win_bounds, None, img), boxes

    def clamped_scroll(_center, delta_units: int):
        # Simulate bounded per-event pixel displacement (max 220pt per single wheel event)
        step = max(-220, min(220, int(delta_units * 20)))
        deep_pos["p"] = max(0, min(bottom_pos, deep_pos["p"] - step))

    ocr_heights: list[float] = []

    def cropped_fake_ocr(_snap, region: Rect):
        ocr_heights.append(region.height)
        all_boxes = build_deep_frame(deep_pos["p"])[1]
        return [
            b
            for b in all_boxes
            if region.y <= b.rect.center[1] <= region.bottom
        ]

    monkeypatch.setattr(fmu, "activate_wechat", lambda: 1234)
    monkeypatch.setattr(fmu, "capture_window", lambda _w: build_deep_frame(deep_pos["p"])[0])
    monkeypatch.setattr(fmu, "ocr_region", cropped_fake_ocr)
    monkeypatch.setattr(fmu, "post_scroll", clamped_scroll)

    res = fmu.fetch_messages_page(limit=24, offset=0)
    assert res["returned_count"] == 24
    assert [m["text"] for m in res["messages"]] == distinct_phrases
    assert any(rh < detected_ma.height - 64.0 for rh in ocr_heights)
    assert deep_pos["p"] == bottom_pos


def test_incremental_ocr_edge_cases_and_signature_bounds(monkeypatch) -> None:
    import pytest
    import wechat_mcp.fetch_messages_by_chat_utils as fmu
    import wechat_mcp.wechat_accessibility as wa
    from wechat_mcp.wechat_vision import WindowSnapshot

    # 1. Narrow/edge message_area must never crash Pillow resize(..., box=...)
    narrow_img = Image.new("RGB", (705, 500), (30, 30, 31))
    sig_narrow = fmu._message_area_signature(
        narrow_img, Rect(700.0, 52.0, 5.0, 448.0)
    )
    assert isinstance(sig_narrow, bytes) and len(sig_narrow) > 0
    assert fmu._message_area_signature(narrow_img, Rect(704.0, 495.0, 1.0, 5.0)) == b""

    # 2. Light Mode (250,250,250) white card (255,255,255) 99px scroll on 1080x1879
    # must NOT be misclassified as stationary by _signatures_match.
    tall_ma = Rect(300.0, 52.0, 780.0, 1627.0)
    lm_a = Image.new("RGB", (1080, 1879), (250, 250, 250))
    ImageDraw.Draw(lm_a).rectangle((370, 400, 680, 510), fill=(255, 255, 255))
    lm_b = Image.new("RGB", (1080, 1879), (250, 250, 250))
    ImageDraw.Draw(lm_b).rectangle((370, 499, 680, 609), fill=(255, 255, 255))
    assert not fmu._signatures_match(
        fmu._message_area_signature(lm_a, tall_ma),
        fmu._message_area_signature(lm_b, tall_ma),
    )

    # 3. <22pt top-clipped 3-line bubble + 230px/350px tall bubbles must never drop lines or vanish
    w, h = 964, 741
    win_bounds = Rect(0.0, 0.0, float(w), float(h))
    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 20.0)
    monkeypatch.setattr(fmu, "activate_wechat", lambda: 1)
    monkeypatch.setattr(fmu, "ensure_main_window_frontmost", lambda *_a, **_kw: None)
    monkeypatch.setattr(fmu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fmu, "activate_wechat", lambda: 1234)
    monkeypatch.setattr(
        fmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": win_bounds},
    )

    # World items: (wy, bh, lines)
    # At initial bottom pos=580:
    # - item 1 (wy=528, bh=72): sy0=52+528-580=0 -> cy0=52..72 (20pt < 22pt, omitted from prev_bubbles!)
    # - item 0 (wy=150, bh=340): tall 340px card above it
    tall_items = [
        (150, 340, ["Tall card title", "Tall card body paragraph", "Tall card footer"]),
        (528, 72, ["Victim line one", "Victim line two", "Victim final line three"]),
        (640, 46, ["Mid reply alpha"]),
        (740, 230, ["Medium block header", "Medium block detail"]),
        (1000, 44, ["Bottom anchor newest"]),
    ]
    pos_state = {"p": 580}

    def render_tall_chat(pos: int) -> tuple[WindowSnapshot, list[OCRTextBox]]:
        img = make_dark_wechat_window(w, h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540)
        draw = ImageDraw.Draw(img)
        boxes: list[OCRTextBox] = []
        for idx, (wy, bh, lines) in enumerate(tall_items):
            sy0 = 52 + wy - pos
            sy1 = sy0 + bh
            if sy1 <= 53 or sy0 >= 539:
                continue
            cy0, cy1 = max(52, sy0), min(539, sy1)
            is_me = idx % 2 == 1
            bx0, bx1 = (650, 892) if is_me else (368, 630)
            col = (68, 207, 141) if is_me else (47, 47, 48)
            if not is_me and cy1 - cy0 >= 16:
                draw.rectangle((318, cy0, 354, min(539, cy0 + 36)), fill=(90, 130, 180))
            draw.rectangle((bx0, cy0, bx1, cy1), fill=col)
            for l_idx, line_txt in enumerate(lines):
                ly = sy0 + 10 + l_idx * 20
                if 52 <= ly and ly + 14 <= 539:
                    # Paint visible glyph bar so 1x overlap strip reflects real text pixels
                    draw.rectangle(
                        (bx0 + 12, ly + 3, bx0 + 12 + len(line_txt) * 6, ly + 11),
                        fill=(220, 220, 225) if not is_me else (20, 45, 30),
                    )
                    boxes.append(
                        OCRTextBox(
                            line_txt,
                            Rect(float(bx0 + 12), float(ly), 180.0, 14.0),
                            0.99,
                        )
                    )
        return WindowSnapshot(1, "Weixin", win_bounds, None, img), boxes

    def strict_region_ocr(_snap, region: Rect):
        _, boxes = render_tall_chat(pos_state["p"])
        return [
            b
            for b in boxes
            if region.y <= b.rect.y and b.rect.bottom <= region.bottom
        ]

    monkeypatch.setattr(fmu, "capture_window", lambda _w: render_tall_chat(pos_state["p"])[0])
    monkeypatch.setattr(fmu, "ocr_region", strict_region_ocr)
    monkeypatch.setattr(
        fmu,
        "post_scroll",
        lambda _c, d: pos_state.__setitem__("p", max(0, min(580, pos_state["p"] - d * 20))),
    )

    out = fmu.fetch_messages_page(limit=20, offset=0)
    assert [m["text"] for m in out["messages"]] == [
        "\n".join(lines) for _, _, lines in tall_items
    ]
    assert pos_state["p"] == 580

    # 4. If ocr_region raises mid-scan and WeChat window later vanishes in finally:,
    # the original RuntimeError must propagate without being masked by cleanup.
    pos_state["p"] = 580
    fail_state = {"scrolled": False}

    def boom_ocr(_snap, _region):
        if fail_state["scrolled"]:
            raise RuntimeError("synthetic vision failure")
        return strict_region_ocr(_snap, _region)

    def scroll_and_arm(_c, d):
        if d > 0:
            fail_state["scrolled"] = True
        pos_state["p"] = max(0, min(580, pos_state["p"] - d * 20))

    def vanishing_find_win(_pid):
        if fail_state["scrolled"] and pos_state["p"] < 580:
            raise RuntimeError("No visible WeChat windows found")
        return {"window_id": 1, "bounds": win_bounds}

    # Allow first upward capture before boom_ocr, then fail find_main_wechat_window in finally:
    calls_after_scroll = {"n": 0}

    def find_win_once_then_vanish(_pid):
        if fail_state["scrolled"]:
            calls_after_scroll["n"] += 1
            if calls_after_scroll["n"] >= 2:
                return vanishing_find_win(_pid)
        return {"window_id": 1, "bounds": win_bounds}

    monkeypatch.setattr(fmu, "ocr_region", boom_ocr)
    monkeypatch.setattr(fmu, "post_scroll", scroll_and_arm)
    monkeypatch.setattr(fmu, "find_main_wechat_window", find_win_once_then_vanish)

    with pytest.raises(RuntimeError, match="synthetic vision failure"):
        fmu.fetch_messages_page(limit=20, offset=0)

    # 5. _compute_upward_step_units never overshoots max_shift on 80pt viewports or 80px/unit Mos
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 14.0)
    assert fmu._compute_upward_step_units(Rect(136.0, 52.0, 364.0, 80.0)) == 1
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 80.0)
    assert fmu._compute_upward_step_units(Rect(136.0, 52.0, 364.0, 193.0)) == 1

    # 6. _overlap_strip_matches rejects aliased periodic cards differing by a single glyph block
    card_prev = Image.new("RGB", (964, 741), (30, 30, 31))
    card_cur = Image.new("RGB", (964, 741), (30, 30, 31))
    ma_rect = Rect(300.0, 52.0, 664.0, 488.0)
    d_prev, d_cur = ImageDraw.Draw(card_prev), ImageDraw.Draw(card_cur)
    d_prev.rectangle((368, 220, 613, 298), fill=(255, 255, 255))
    d_cur.rectangle((368, 320, 613, 398), fill=(255, 255, 255))
    # Identical card shell shifted by +100, except a 6x10 single-digit glyph block differs
    d_prev.rectangle((386, 240, 480, 250), fill=(30, 30, 30))
    d_cur.rectangle((386, 340, 480, 350), fill=(30, 30, 30))
    d_cur.rectangle((484, 340, 490, 350), fill=(30, 30, 30))
    assert not fmu._overlap_strip_matches(card_prev, card_cur, ma_rect, 300.0, 100)
    d_prev.rectangle((484, 240, 490, 250), fill=(30, 30, 30))
    assert fmu._overlap_strip_matches(card_prev, card_cur, ma_rect, 300.0, 100)


def test_fuse_bubbles_unwraps_soft_wrapped_urls_without_merging_manual_newlines() -> None:
    from wechat_mcp.fetch_messages_by_chat_utils import DetectedBubble

    ma = Rect(300.0, 52.0, 745.0, 957.0)

    # 1. Early delimiter wrap ('/doc/') in wide multi-line bubble + 3-line wrap + trailing '）谢谢'
    b1 = DetectedBubble(Rect(368.0, 100.0, 430.0, 62.0), "OTHER")
    b2 = DetectedBubble(Rect(368.0, 180.0, 310.0, 84.0), "OTHER")
    b3 = DetectedBubble(Rect(368.0, 280.0, 360.0, 62.0), "OTHER")

    # 2. Must NOT unwrap: two distinct URLs on consecutive lines, narrow shrink-wrapped manual
    # newline ('https://a.co/x\nThanks'), and wide bubble followed by prose or standalone 'OK'.
    b_two_urls = DetectedBubble(Rect(368.0, 360.0, 360.0, 62.0), "OTHER")
    b_narrow = DetectedBubble(Rect(368.0, 440.0, 120.0, 58.0), "ME")
    b_prose = DetectedBubble(Rect(368.0, 520.0, 420.0, 84.0), "OTHER")

    ocr_boxes = [
        # b1: Line 1 wraps 103pt before bubble.right because 178pt slug cannot fit
        OCRTextBox(
            "【腾讯文档】RelatedWorks https://docs.qq.com/doc/",
            Rect(380.0, 110.0, 315.0, 16.0),
            0.95,
        ),
        OCRTextBox(
            "DVnVWa0VjeFd0WGZk?dver=",
            Rect(380.0, 132.0, 182.0, 16.0),
            1.00,
        ),
        # b2: 3-line wrapped URL ('https://' -> 'docs.qq.com/doc/' -> 'DVmN6VUFYb3pUZGhC?dver=')
        OCRTextBox(
            "【腾讯文档】 Task Description https://",
            Rect(380.0, 190.0, 285.0, 16.0),
            0.95,
        ),
        OCRTextBox(
            "docs.qq.com/doc/",
            Rect(380.0, 212.0, 132.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "DVmN6VUFYb3pUZGhC?dver=",
            Rect(380.0, 234.0, 180.0, 16.0),
            1.00,
        ),
        # b3: Wrapped parenthesized URL ending with closing fullwidth bracket + Chinese
        OCRTextBox(
            "请看（https://docs.qq.com/doc/",
            Rect(380.0, 290.0, 235.0, 16.0),
            0.95,
        ),
        OCRTextBox(
            "DVnVWa0VjeFd0WGZk?dver=）谢谢",
            Rect(380.0, 312.0, 226.0, 16.0),
            0.95,
        ),
        # b_two_urls: Two separate URLs on two lines
        OCRTextBox(
            "https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC?dver=",
            Rect(380.0, 370.0, 336.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=",
            Rect(380.0, 392.0, 336.0, 16.0),
            1.00,
        ),
        # b_narrow: Short link + manual newline 'Thanks' in shrink-wrapped narrow bubble
        OCRTextBox("https://a.co/x", Rect(380.0, 450.0, 96.0, 16.0), 1.00),
        OCRTextBox("Thanks", Rect(380.0, 472.0, 48.0, 16.0), 1.00),
        # b_prose: Wide URL line followed by manual-newline English sentence and standalone 'OK'
        OCRTextBox(
            "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=",
            Rect(380.0, 530.0, 385.0, 16.0),
            1.00,
        ),
        OCRTextBox(
            "Please review section two before noon",
            Rect(380.0, 552.0, 260.0, 16.0),
            1.00,
        ),
        OCRTextBox("OK", Rect(380.0, 574.0, 24.0, 16.0), 1.00),
    ]

    msgs = fuse_bubbles_and_ocr(
        [b1, b2, b3, b_two_urls, b_narrow, b_prose], ocr_boxes, ma
    )
    assert [m.text for m in msgs] == [
        "【腾讯文档】RelatedWorks https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=",
        "【腾讯文档】 Task Description https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC?dver=",
        "请看（https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=）谢谢",
        "https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC?dver=\nhttps://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=",
        "https://a.co/x\nThanks",
        "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=\nPlease review section two before noon\nOK",
    ]


def test_fuse_bubbles_url_unwrap_query_breaks_filenames_and_cjk_lists() -> None:
    from wechat_mcp.fetch_messages_by_chat_utils import DetectedBubble

    ma = Rect(300.0, 52.0, 745.0, 957.0)

    bubbles = [
        # 1. 3-line wrap breaking right after '?' on Line 2 ('DVmN6VUFYb3pUZGhC?' -> 'dver=1&tab=BB08J2')
        DetectedBubble(Rect(368.0, 80.0, 300.0, 84.0), "OTHER"),
        # 2. Short prefix before '?' ('watch?v=...') after '/' delimiter wrap
        DetectedBubble(Rect(368.0, 180.0, 360.0, 62.0), "OTHER"),
        # 3. Path filename ending in '.cc' ('attention.cc') and hyphenated host wrap ('wandb-internal-')
        DetectedBubble(Rect(368.0, 260.0, 420.0, 62.0), "OTHER"),
        DetectedBubble(Rect(368.0, 340.0, 340.0, 62.0), "OTHER"),
        # 4. Must NOT unwrap: Chinese numbered list ('1、...', '2.请...') and bare 'www.' host + 'Details'
        DetectedBubble(Rect(368.0, 420.0, 420.0, 84.0), "OTHER"),
        DetectedBubble(Rect(368.0, 520.0, 380.0, 62.0), "OTHER"),
    ]

    boxes = [
        # Bubble 1: 3-line wrap with '?' at end of Line 2 (and fullwidth '？' variant)
        OCRTextBox("【腾讯文档】 Task https://docs.qq.com/doc/", Rect(380.0, 90.0, 265.0, 16.0), 0.95),
        OCRTextBox("DVmN6VUFYb3pUZGhC？", Rect(380.0, 112.0, 172.0, 16.0), 1.0),
        OCRTextBox("dver=1&tab=BB08J2", Rect(380.0, 134.0, 145.0, 16.0), 1.0),
        # Bubble 2: 'watch?v=...' after 'youtube.com/'
        OCRTextBox("视频链接 https://www.youtube.com/", Rect(380.0, 190.0, 255.0, 16.0), 0.95),
        OCRTextBox("watch?v=dQw4w9WgXcQ", Rect(380.0, 212.0, 165.0, 16.0), 1.0),
        # Bubble 3a: '.../csrc/' + 'attention.cc'
        OCRTextBox("请看源码 https://github.com/vllm-project/vllm/blob/main/csrc/", Rect(380.0, 270.0, 385.0, 16.0), 0.95),
        OCRTextBox("attention.cc", Rect(380.0, 292.0, 84.0, 16.0), 1.0),
        # Bubble 3b: 'https://wandb-internal-' + 'prod.company.com/project/run123'
        OCRTextBox("面板 https://wandb-internal-", Rect(380.0, 350.0, 210.0, 16.0), 0.95),
        OCRTextBox("prod.company.com/project/run123", Rect(380.0, 372.0, 240.0, 16.0), 1.0),
        # Bubble 4a: Full-width URL followed by Chinese numbered items '1、...' and '2.请...'
        OCRTextBox("https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=", Rect(380.0, 430.0, 390.0, 16.0), 1.0),
        OCRTextBox("1、请先看第三章", Rect(380.0, 452.0, 120.0, 16.0), 0.95),
        OCRTextBox("2.请大家下班前填完", Rect(380.0, 474.0, 140.0, 16.0), 0.95),
        # Bubble 4b: Bare 'www.example.com' host-only followed by manual newline 'Details'
        OCRTextBox("这是一个非常长的官网入口说明 www.example.com", Rect(380.0, 530.0, 348.0, 16.0), 0.95),
        OCRTextBox("Details", Rect(380.0, 552.0, 52.0, 16.0), 1.0),
    ]

    msgs = fuse_bubbles_and_ocr(bubbles, boxes, ma)
    assert [m.text for m in msgs] == [
        "【腾讯文档】 Task https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC?dver=1&tab=BB08J2",
        "视频链接 https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "请看源码 https://github.com/vllm-project/vllm/blob/main/csrc/attention.cc",
        "面板 https://wandb-internal-prod.company.com/project/run123",
        "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=\n1、请先看第三章\n2.请大家下班前填完",
        "这是一个非常长的官网入口说明 www.example.com\nDetails",
    ]

    # Round-2 boundary guards: 2-line question keeping trailing '？', pure punctuation lines
    # ('???', '---'), '1）...' / '2．...' / '(1)...' lists vs wrapped '（https://.../pull/12\n3）谢谢',
    # and 'https://example.com：\nDetails' non-port rejection.
    extra_bubbles = [
        DetectedBubble(Rect(368.0, 600.0, 380.0, 62.0), "OTHER"),
        DetectedBubble(Rect(368.0, 680.0, 420.0, 84.0), "OTHER"),
        DetectedBubble(Rect(368.0, 780.0, 420.0, 106.0), "OTHER"),
        DetectedBubble(Rect(368.0, 900.0, 360.0, 62.0), "OTHER"),
        DetectedBubble(Rect(368.0, 980.0, 380.0, 62.0), "OTHER"),
    ]
    extra_boxes = [
        OCRTextBox("你看过这个文档 https://docs.qq.com/doc/", Rect(380.0, 610.0, 310.0, 16.0), 0.95),
        OCRTextBox("DVmN6VUFYb3pUZGhC？", Rect(380.0, 632.0, 175.0, 16.0), 1.0),
        OCRTextBox("https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=", Rect(380.0, 690.0, 390.0, 16.0), 1.0),
        OCRTextBox("???", Rect(380.0, 712.0, 24.0, 16.0), 1.0),
        OCRTextBox("---", Rect(380.0, 734.0, 24.0, 16.0), 1.0),
        OCRTextBox("https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=", Rect(380.0, 790.0, 390.0, 16.0), 1.0),
        OCRTextBox("1）请先看第三章", Rect(380.0, 812.0, 120.0, 16.0), 0.95),
        OCRTextBox("2．请大家下班前填完", Rect(380.0, 834.0, 140.0, 16.0), 0.95),
        OCRTextBox("(1) 补充说明", Rect(380.0, 856.0, 95.0, 16.0), 0.95),
        OCRTextBox("请看（https://github.com/org/repo/pull/12", Rect(380.0, 910.0, 325.0, 16.0), 0.95),
        OCRTextBox("3）谢谢", Rect(380.0, 932.0, 56.0, 16.0), 0.95),
        OCRTextBox("请访问我们的官网地址 https://example.com：", Rect(380.0, 990.0, 345.0, 16.0), 0.95),
        OCRTextBox("Details", Rect(380.0, 1012.0, 52.0, 16.0), 1.0),
    ]
    extra_msgs = fuse_bubbles_and_ocr(extra_bubbles, extra_boxes, Rect(300.0, 52.0, 745.0, 1020.0))
    assert [m.text for m in extra_msgs] == [
        "你看过这个文档 https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC？",
        "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=\n???\n---",
        "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=\n1）请先看第三章\n2．请大家下班前填完\n(1) 补充说明",
        "请看（https://github.com/org/repo/pull/123）谢谢",
        "请访问我们的官网地址 https://example.com：\nDetails",
    ]


def test_unwrap_bubble_lines_tainted_ids_and_scroll_to_bottom_turn_cache(
    monkeypatch,
) -> None:
    import wechat_mcp.fetch_messages_by_chat_utils as fmu
    import wechat_mcp.wechat_accessibility as wa

    ma = Rect(300.0, 52.0, 745.0, 600.0)
    b_rect = Rect(368.0, 200.0, 310.0, 88.0)
    assert fmu.unwrap_bubble_lines([], b_rect, ma) == ("", set())

    plain_only = OCRTextBox("Plain note", Rect(380.0, 210.0, 120.0, 16.0), 0.99)
    assert fmu.unwrap_bubble_lines([plain_only], b_rect, ma) == ("Plain note", set())

    single_url = OCRTextBox("https://a.co/x", Rect(380.0, 210.0, 96.0, 16.0), 0.99)
    assert fmu.unwrap_bubble_lines([single_url], b_rect, ma) == (
        "https://a.co/x",
        {id(single_url)},
    )

    u1 = OCRTextBox(
        "https://docs.qq.com/doc/DVnVWa0VjeFd0",
        Rect(380.0, 210.0, 286.0, 16.0),
        1.0,
    )
    u2 = OCRTextBox(
        "WGZk?dver=2.1.27849301",
        Rect(380.0, 232.0, 182.0, 16.0),
        1.0,
    )
    p3 = OCRTextBox("请看上面的实验文档", Rect(380.0, 254.0, 140.0, 16.0), 0.98)
    merged_text, tainted = fmu.unwrap_bubble_lines([u1, u2, p3], b_rect, ma)
    assert (
        merged_text
        == "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=2.1.27849301\n请看上面的实验文档"
    )
    assert tainted == {id(u1), id(u2)}
    assert id(p3) not in tainted

    # Verify scroll_to_bottom reuses pre-warmed wechat_turn_cache() initial frame & layout
    w, h = 964, 741
    img = make_dark_wechat_window(w, h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540)
    ImageDraw.Draw(img).rectangle((690, 460, 892, 504), fill=(68, 207, 141))
    snap = make_snapshot(img)

    counts = {"capture": 0, "layout": 0}
    orig_layout = fmu.detect_main_window_layout

    def fake_find(_pid: int):
        return {"window_id": 1, "title": "Weixin", "bounds": snap.bounds}

    def fake_capture(_win):
        counts["capture"] += 1
        return snap

    def spy_layout(im):
        counts["layout"] += 1
        return orig_layout(im)

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 14.0)
    monkeypatch.setattr(fmu, "find_main_wechat_window", fake_find)
    monkeypatch.setattr(fmu, "capture_window", fake_capture)
    monkeypatch.setattr(fmu, "detect_main_window_layout", spy_layout)
    monkeypatch.setattr(fmu, "post_scroll", lambda _c, _d: None)
    monkeypatch.setattr(fmu.time, "sleep", lambda _s: None)

    with wa.wechat_turn_cache():
        wa.get_or_capture_main_window(
            activate_fn=lambda: 1234,
            find_window_fn=fake_find,
            capture_fn=fake_capture,
            layout_fn=spy_layout,
        )
        assert counts == {"capture": 1, "layout": 1}
        _, _, sign = fmu.scroll_to_bottom(1234)
        assert sign == 1
        # Reused initial cached capture+layout; only _scroll_down_until_bottom captured 1 verification frame!
        assert counts["layout"] == 1
        assert counts["capture"] == 2


def test_narrow_and_short_message_area_bubbles_url_unwrap_and_scroll_calibration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.fetch_messages_by_chat_utils as fmu
    import wechat_mcp.wechat_accessibility as wa

    # 1. Narrow 220pt message_area (720x560 with wide sidebar_x=500):
    #    - 58pt avatar gutter prevents 36pt left/right avatars from merging with bubbles
    #    - top-clipped wide gray OTHER bubble (bw=92 in 104pt lane) classifies as OTHER
    #    - soft-wrapped Tencent Doc URL inside narrow 88pt text width unwraps cleanly
    narrow_win = make_dark_wechat_window(720, 560, nav_x=60, sidebar_x=500, header_y=51, composer_y=440)
    dn = ImageDraw.Draw(narrow_win)
    ma_narrow = Rect(500.0, 52.0, 220.0, 388.0)
    # Top-clipped wide gray OTHER bubble (no visible avatar)
    dn.rectangle((564, 52, 658, 118), fill=(47, 47, 48))
    # Normal OTHER bubble with left avatar and wrapped URL
    dn.rectangle((518, 140, 554, 176), fill=(95, 135, 185))
    dn.rectangle((564, 140, 658, 212), fill=(47, 47, 48))
    # Green ME bubble with right avatar
    dn.rectangle((668, 240, 704, 276), fill=(120, 150, 95))
    dn.rectangle((584, 240, 658, 278), fill=(68, 207, 141))

    bubbles = detect_message_bubbles(narrow_win, ma_narrow)
    assert [b.sender for b in bubbles] == ["OTHER", "OTHER", "ME"]
    assert all(b.rect.x >= 558.0 and b.rect.right <= 662.0 for b in bubbles)

    ocr_narrow = [
        OCRTextBox("Top clipped wide reply", Rect(568.0, 68.0, 82.0, 14.0), 0.98),
        OCRTextBox("https://docs.qq.com/doc/", Rect(568.0, 150.0, 82.0, 14.0), 0.99),
        OCRTextBox("DVmN6VUFYb3pUZGhC", Rect(568.0, 170.0, 80.0, 14.0), 0.99),
        OCRTextBox("Got it", Rect(594.0, 250.0, 48.0, 14.0), 0.99),
    ]
    fused_narrow = fuse_bubbles_and_ocr(bubbles, ocr_narrow, ma_narrow)
    assert fused_narrow == [
        ChatMessage("OTHER", "Top clipped wide reply"),
        ChatMessage("OTHER", "https://docs.qq.com/doc/DVmN6VUFYb3pUZGhC"),
        ChatMessage("ME", "Got it"),
    ]

    # 2. Ultra-short 68pt message_area (1050x460 with tall composer_y=120):
    #    reversed natural-scroll calibration (-1, 22px/unit) succeeds and restores viewport.
    world = Image.new("RGB", (750, 340), (30, 30, 31))
    dw = ImageDraw.Draw(world)
    for idx, wy in enumerate((30, 86, 142, 198, 254)):
        if idx % 2 == 0:
            dw.rectangle((66, wy, 360 + idx * 25, wy + 34), fill=(47, 47, 48))
        else:
            dw.rectangle((420 - idx * 20, wy, 688, wy + 34), fill=(68, 207, 141))

    short_ma = Rect(300.0, 52.0, 750.0, 68.0)
    scroll_y = {"y": 150}

    def snap_short(_win):
        im = make_dark_wechat_window(1050, 460, nav_x=60, sidebar_x=300, header_y=51, composer_y=120)
        im.paste(world.crop((0, scroll_y["y"], 750, scroll_y["y"] + 68)), (300, 52))
        return make_snapshot(im)

    def natural_scroll(_pt, delta: int) -> None:
        # Reversed polarity: delta < 0 scrolls UP (decreases world y -> shifts content DOWN)
        scroll_y["y"] = max(0, min(260, scroll_y["y"] + delta * 22))

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", None)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 10.0)
    monkeypatch.setattr(wa, "capture_window", snap_short)
    monkeypatch.setattr(wa, "post_scroll", natural_scroll)
    monkeypatch.setattr(wa.time, "sleep", lambda _s: None)

    sign = wa.get_upward_scroll_sign(
        {"window_id": 1, "bounds": Rect(0.0, 0.0, 1050.0, 460.0)}, short_ma
    )
    assert sign == -1
    assert abs(wa._CACHED_PX_PER_LINE - 22.0) <= 2.0
    assert scroll_y["y"] == 150

    # 3. Single top-clipped bubble tail on a 97pt-tall message_area (500x444, composer_y=149)
    #    must be deferred while drop_top_clipped=True so partial tails ('tall composer') never leak,
    #    yet tall cross-viewport bubbles (>=72% height) are preserved.
    ma_97 = Rect(137.0, 52.0, 363.0, 97.0)
    tail_img = make_dark_wechat_window(500, 444, nav_x=60, sidebar_x=137, header_y=51, composer_y=149)
    ImageDraw.Draw(tail_img).rectangle((220, 52, 438, 82), fill=(68, 207, 141))
    tail_bubbles = detect_message_bubbles(tail_img, ma_97)
    tail_ocr = [OCRTextBox("tall composer", Rect(230.0, 60.0, 96.0, 14.0), 0.99)]
    assert fuse_bubbles_and_ocr(tail_bubbles, tail_ocr, ma_97, drop_top_clipped=True) == []
    assert [
        m.text for m in fuse_bubbles_and_ocr(tail_bubbles, tail_ocr, ma_97, drop_top_clipped=False)
    ] == ["tall composer"]

    # 4. Top-clipped right-aligned non-green ME file/link card in compact (500x444, 364pt ma)
    #    and narrow (240pt ma) panes classifies as ME, while full-width gray OTHER bubbles stay OTHER.
    compact_card_img = make_dark_wechat_window(
        500, 444, nav_x=60, sidebar_x=136, header_y=51, composer_y=353
    )
    dc = ImageDraw.Draw(compact_card_img)
    ma_364 = Rect(136.0, 52.0, 364.0, 301.0)  # lane=[194..442], lane_w=248
    # Top-clipped right-aligned ME file card (no visible avatar, left_gap=12, right_gap=1, bw=235)
    dc.rectangle((206, 52, 441, 118), fill=(52, 52, 54))
    # Full-width top-clipped OTHER gray bubble (left_gap=6, right_gap=2, bw=240)
    dc.rectangle((200, 146, 440, 206), fill=(47, 47, 48))
    compact_bubbles = detect_message_bubbles(compact_card_img, ma_364)
    assert [b.sender for b in compact_bubbles] == ["ME", "OTHER"]

    narrow_card_img = make_dark_wechat_window(
        720, 560, nav_x=60, sidebar_x=480, header_y=51, composer_y=440
    )
    dnc = ImageDraw.Draw(narrow_card_img)
    ma_240 = Rect(480.0, 52.0, 240.0, 388.0)  # lane=[538..662], lane_w=124
    # Right-aligned ME card (left_gap=12, right_gap=1, bw=111) vs left-aligned wide OTHER bubble (left_gap=4, right_gap=3, bw=117)
    dnc.rectangle((550, 52, 661, 112), fill=(52, 52, 54))
    dnc.rectangle((542, 140, 659, 198), fill=(47, 47, 48))
    narrow_card_bubbles = detect_message_bubbles(narrow_card_img, ma_240)
    assert [b.sender for b in narrow_card_bubbles] == ["ME", "OTHER"]


def test_group_sender_name_vs_direct_chat_and_hidden_group_nicknames() -> None:
    # 1. Direct 1:1 / hidden-nickname group chat: left 36x36 avatar top aligns with bubble top
    #    (not 18pt above), so canvas text above OTHER bubbles must never become sender_name.
    direct_img = Image.new("RGB", (1080, 900), (30, 30, 31))
    dd = ImageDraw.Draw(direct_img)
    ma = Rect(300.0, 52.0, 780.0, 678.0)

    # 1:1 OTHER bubble 1 with avatar aligned to bubble top y=130
    dd.rectangle((318, 130, 354, 166), fill=(90, 130, 180))
    dd.rectangle((368, 130, 660, 170), fill=(47, 47, 48))
    # 1:1 OTHER bubble 2 with avatar aligned to bubble top y=220 and a bare text line right above it
    dd.rectangle((318, 220, 354, 256), fill=(90, 130, 180))
    dd.rectangle((368, 220, 660, 260), fill=(47, 47, 48))

    direct_bubbles = detect_message_bubbles(direct_img, ma)
    assert [b.has_header_avatar for b in direct_bubbles] == [False, False]
    direct_ocr = [
        OCRTextBox("Yesterday 19:39", Rect(368.0, 110.0, 96.0, 14.0), 0.95),
        OCRTextBox("Hello from 1:1 chat", Rect(380.0, 142.0, 170.0, 16.0), 0.99),
        OCRTextBox("Unfiltered Left Banner", Rect(368.0, 200.0, 140.0, 14.0), 0.95),
        OCRTextBox("Second 1:1 bubble", Rect(380.0, 232.0, 160.0, 16.0), 0.99),
    ]
    direct_msgs = fuse_bubbles_and_ocr(direct_bubbles, direct_ocr, ma)
    assert [m.sender_name for m in direct_msgs] == [None, None]
    assert all("sender_name" not in m.to_dict() for m in direct_msgs)

    # 2. Group chat with bright/dark inline emoji nicknames, pure-emoji nickname, avatar monogram
    #    OCR noise, <22pt preceding-bubble footer attachment, and long nickname over short "OK" bubble.
    grp_img = Image.new("RGB", (1080, 900), (250, 250, 250))
    dg = ImageDraw.Draw(grp_img)

    # Bubble A: emoji nickname "Alice 🌸" with bright yellow/pink pixels + avatar monogram "A"
    dg.rectangle((318, 90, 354, 126), fill=(70, 120, 200))
    dg.rectangle((370, 93, 384, 105), fill=(255, 240, 80))  # bright emoji pixels
    dg.rectangle((368, 112, 430, 150), fill=(238, 238, 240))  # short "OK" bubble

    # External <22pt single-line quote/status attachment hugging Bubble A bottom (y=154..168)
    # right above Bubble B (which has leading un-OCRed emoji gap dx_left=20pt and pure-emoji name "🐱")
    dg.rectangle((318, 182, 354, 218), fill=(180, 95, 110))
    dg.rectangle((368, 202, 620, 242), fill=(238, 238, 240))

    # Bubble C: preceded closely by a <22pt attachment of Bubble B without its own nickname
    dg.rectangle((318, 276, 354, 312), fill=(120, 175, 130))
    dg.rectangle((368, 276, 610, 316), fill=(238, 238, 240))

    grp_bubbles = detect_message_bubbles(grp_img, ma)
    assert [b.has_header_avatar for b in grp_bubbles] == [True, True, False]

    grp_ocr = [
        OCRTextBox("A", Rect(326.0, 98.0, 16.0, 16.0), 0.90),  # avatar monogram (must ignore)
        OCRTextBox("Alice", Rect(368.0, 92.0, 42.0, 14.0), 0.98),
        OCRTextBox("Lab 🌸", Rect(416.0, 92.0, 56.0, 14.0), 0.96),
        OCRTextBox("OK", Rect(380.0, 123.0, 26.0, 16.0), 0.99),
        OCRTextBox("Bob: previous quote chip", Rect(368.0, 154.0, 150.0, 13.0), 0.92),
        OCRTextBox("🐱", Rect(388.0, 183.0, 18.0, 14.0), 0.95),  # dx_left = +20pt after graphic icon
        OCRTextBox("Got it!", Rect(380.0, 214.0, 72.0, 16.0), 0.99),
        OCRTextBox("External tail chip", Rect(368.0, 246.0, 120.0, 13.0), 0.92),
        OCRTextBox("Hidden alias bubble", Rect(380.0, 288.0, 150.0, 16.0), 0.99),
    ]
    grp_msgs = fuse_bubbles_and_ocr(grp_bubbles, grp_ocr, ma)
    assert [(m.sender, m.sender_name, m.text) for m in grp_msgs] == [
        ("OTHER", "Alice Lab 🌸", "OK"),
        ("OTHER", "🐱", "Got it!"),
        ("OTHER", None, "Hidden alias bubble"),
    ]


def test_narrow_pane_sender_name_disambiguates_centered_timestamps_and_notices() -> None:
    # Narrow 220pt message_area (x=300..520, mid_x=410, lane=[358..462], lane_w=104pt)
    ma_220 = Rect(300.0, 52.0, 220.0, 620.0)

    # Case A: Dark-on-dark avatar (has_header_avatar=None) with centered 1x glued timestamps,
    # system notices, and 2-line wrapped centered group notice directly above OTHER bubbles.
    dark_img = Image.new("RGB", (520, 720), (30, 30, 31))
    dd = ImageDraw.Draw(dark_img)
    for idx, by0 in enumerate((110, 210, 310, 420)):
        dd.rectangle((314, by0, 350, by0 + 36), fill=(32, 32, 33))  # dark avatar -> None
        dd.rectangle((358, by0, 458, by0 + 38), fill=(47, 47, 48))

    bubbles_none = detect_message_bubbles(dark_img, ma_220)
    assert len(bubbles_none) == 4
    assert all(b.sender == "OTHER" and b.has_header_avatar is None for b in bubbles_none)

    noisy_ocr = [
        # 1. 1x glued numeric timestamp centered in 220pt pane
        OCRTextBox("2026-10-1214:55", Rect(364.0, 90.0, 92.0, 13.0), 0.95),
        OCRTextBox("Msg after glued ts", Rect(366.0, 121.0, 84.0, 15.0), 0.99),
        # 2. New-messages divider
        OCRTextBox("以下是新消息", Rect(372.0, 190.0, 76.0, 13.0), 0.95),
        OCRTextBox("Msg after divider", Rect(366.0, 221.0, 84.0, 15.0), 0.99),
        # 3. 2-line wrapped centered system notice whose 2nd line isn't matched by a single keyword
        OCRTextBox('"Alice" invited', Rect(365.0, 272.0, 90.0, 13.0), 0.95),
        OCRTextBox('"Charlie" here', Rect(368.0, 290.0, 84.0, 13.0), 0.95),
        OCRTextBox("Msg after wrapped notice", Rect(366.0, 321.0, 84.0, 15.0), 0.99),
        # 4. Short centered arbitrary banner in narrow pane when has_header_avatar is None
        OCRTextBox("System Tip", Rect(374.0, 400.0, 72.0, 13.0), 0.95),
        OCRTextBox("Msg after centered tip", Rect(366.0, 431.0, 84.0, 15.0), 0.99),
    ]
    msgs_none = fuse_bubbles_and_ocr(bubbles_none, noisy_ocr, ma_220)
    assert [m.sender_name for m in msgs_none] == [None, None, None, None]

    # Case B: Real group header avatar (has_header_avatar=True) in the SAME 220pt narrow pane
    # with an elided nickname "Alexander..." spanning x=358..460 (center=409 ~ mid_x=410!).
    grp_220 = Image.new("RGB", (520, 300), (30, 30, 31))
    dg2 = ImageDraw.Draw(grp_220)
    dg2.rectangle((314, 98, 350, 134), fill=(95, 145, 205))  # group header-aligned avatar
    dg2.rectangle((358, 118, 456, 156), fill=(47, 47, 48))
    b_grp_220 = detect_message_bubbles(grp_220, Rect(300.0, 52.0, 220.0, 220.0))
    assert len(b_grp_220) == 1 and b_grp_220[0].has_header_avatar is True

    m_grp_220 = fuse_bubbles_and_ocr(
        b_grp_220,
        [
            OCRTextBox("Alexander...", Rect(358.0, 99.0, 102.0, 13.0), 0.97),
            OCRTextBox("Narrow group reply", Rect(366.0, 129.0, 82.0, 15.0), 0.99),
        ],
        Rect(300.0, 52.0, 220.0, 220.0),
    )
    assert len(m_grp_220) == 1
    assert m_grp_220[0].sender_name == "Alexander..."


def test_incremental_scroll_seam_recovers_top_clipped_sender_name_without_duplicate_ocr(
    monkeypatch,
) -> None:
    import wechat_mcp.fetch_messages_by_chat_utils as fmu
    import wechat_mcp.wechat_accessibility as wa
    from wechat_mcp.wechat_vision import WindowSnapshot

    w, h = 964, 741
    win_bounds = Rect(0.0, 0.0, float(w), float(h))
    # World coordinates (message_area height = 488, y=[52..540]):
    # - Msg 0 (oldest, wy=22..62): group OTHER bubble whose nickname sits at wy=2..16 (near top at scroll=0 -> ma.y+22=74)
    # - Msg 1 (wy=114..414, 300pt tall card!): at initial scroll_y=96, bubble starts at ma.y + (114-96) = 70
    #   (bubble body is NOT clipped, but its nickname at wy=94 -> ma.y-2=50 IS clipped above ma.y=52!)
    # - Msg 2 (wy=456..496): group OTHER bubble with nickname "Alice" at wy=436..450
    world_items = [
        (22, 62, "陈博士", "Oldest top group msg"),
        (114, 414, "王含灵", "Tall research proposal card line 1\nTall card bottom line"),
        (456, 496, "Alice", "Latest short reply"),
    ]
    state = {"scroll_y": 96}
    ocr_regions: list[Rect] = []

    def render_frame() -> WindowSnapshot:
        sy = state["scroll_y"]
        img = make_dark_wechat_window(w, h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540)
        draw = ImageDraw.Draw(img)
        for wy0, wy1, _nick, _txt in world_items:
            by0 = 52 + (wy0 - sy)
            by1 = 52 + (wy1 - sy)
            av_y0 = by0 - 20
            av_y1 = av_y0 + 36
            if av_y1 > 52 and av_y0 < 540:
                draw.rectangle((318, max(52, av_y0), 354, min(539, av_y1)), fill=(90, 135, 190))
            if by1 > 52 and by0 < 540:
                draw.rectangle((368, max(52, by0), 720, min(539, by1)), fill=(47, 47, 48))
        return WindowSnapshot(1, "Weixin", win_bounds, None, img)

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        reg = region or Rect(0.0, 0.0, float(w), float(h))
        ocr_regions.append(reg)
        sy = state["scroll_y"]
        boxes: list[OCRTextBox] = []
        for wy0, wy1, nick, txt in world_items:
            ny0 = 52.0 + float(wy0 - 20 - sy)
            if ny0 + 14.0 > reg.y and ny0 < reg.bottom:
                vis_ny0 = max(reg.y, ny0)
                vis_nh = min(reg.bottom, ny0 + 14.0) - vis_ny0
                if vis_nh >= 4.0:
                    boxes.append(OCRTextBox(nick, Rect(368.0, vis_ny0, 64.0, vis_nh), 0.97))
            lines = txt.splitlines()
            for l_i, line in enumerate(lines):
                ly = 52.0 + float(wy0 + 12 + l_i * 220 - sy)
                if reg.y <= ly + 8.0 <= reg.bottom:
                    boxes.append(OCRTextBox(line, Rect(380.0, ly, 260.0, 16.0), 0.99))
        return boxes

    def fake_scroll(_center, delta: int) -> None:
        if delta > 0:
            state["scroll_y"] = max(0, state["scroll_y"] - 96)
        else:
            state["scroll_y"] = min(96, state["scroll_y"] + 96)

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 20.0)
    monkeypatch.setattr(fmu, "activate_wechat", lambda: 1)
    monkeypatch.setattr(fmu, "ensure_main_window_frontmost", lambda *_a, **_kw: None)
    monkeypatch.setattr(fmu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        fmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": win_bounds},
    )
    monkeypatch.setattr(fmu, "capture_window", lambda _win: render_frame())
    monkeypatch.setattr(fmu, "post_scroll", fake_scroll)
    monkeypatch.setattr(fmu, "ocr_region", fake_ocr)

    page = fmu.fetch_messages_page(limit=10, offset=0, expand_forwarded=False)
    assert page["messages"] == [
        {"sender": "OTHER", "sender_name": "陈博士", "text": "Oldest top group msg"},
        {
            "sender": "OTHER",
            "sender_name": "王含灵",
            "text": "Tall research proposal card line 1\nTall card bottom line",
        },
        {"sender": "OTHER", "sender_name": "Alice", "text": "Latest short reply"},
    ]
    # Frame 1 incremental OCR must NOT re-OCR the 300pt card body or bottom of message_area!
    assert len(ocr_regions) == 2
    assert ocr_regions[1].height < 220.0
    assert state["scroll_y"] == 96


def test_dp_alignment_disambiguates_distinct_group_senders_and_backfills_sender_name() -> None:
    from wechat_mcp.fetch_messages_by_chat_utils import merge_older_messages_with_alignment

    # 1. Identical short replies ("收到") from DIFFERENT group members must NOT collapse!
    accum = [
        ChatMessage("OTHER", "收到", sender_name="Bob"),
        ChatMessage("ME", "好的"),
    ]
    older = [
        ChatMessage("OTHER", "收到", sender_name="Alice"),
        ChatMessage("OTHER", "收到", sender_name="Bob"),
        ChatMessage("ME", "好的"),
    ]
    merged, added, _ = merge_older_messages_with_alignment(older, accum)
    assert added is True
    assert [(m.sender, m.sender_name, m.text) for m in merged] == [
        ("OTHER", "Alice", "收到"),
        ("OTHER", "Bob", "收到"),
        ("ME", "None" if False else None, "好的"),
    ]

    # 2. Missing sender_name on top bubble in earlier frame is backfilled in-place when revealed,
    #    keeping added=False on equal-length frames so stationary checks never loop.
    acc_clipped = [
        ChatMessage("OTHER", "Top bubble whose header was clipped", sender_name=None),
        ChatMessage("ME", "Follow-up"),
    ]
    older_revealed = [
        ChatMessage(
            "OTHER",
            "Top bubble whose header was clipped",
            sender_name="Alexander...",
        ),
        ChatMessage("ME", "Follow-up"),
    ]
    merged_eq, added_eq, _ = merge_older_messages_with_alignment(
        older_revealed, acc_clipped
    )
    assert added_eq is False
    assert merged_eq[0].sender_name == "Alexander..."

    # 3. Narrow-pane elided nickname ("Alexander..." vs "Alexander Wang") and 1-char CJK OCR jitter
    #    on a >=20-char distinctive paragraph ("王含灵" vs "王含靈") align without duplication.
    long_para = "这是一段超过二十个字符的完整实验方案说明，用于验证长文本对齐稳定性"
    acc_long = [
        ChatMessage("OTHER", "Short check", sender_name="Alexander Wang"),
        ChatMessage("OTHER", long_para, sender_name="王含靈"),
    ]
    old_long = [
        ChatMessage("ME", "Earlier question"),
        ChatMessage("OTHER", "Short check", sender_name="Alexander..."),
        ChatMessage("OTHER", long_para, sender_name="王含灵"),
    ]
    merged_long, added_long, _ = merge_older_messages_with_alignment(old_long, acc_long)
    assert added_long is True
    assert len(merged_long) == 3
    assert [m.sender_name for m in merged_long] == [None, "Alexander Wang", "王含靈"]


def test_group_forwarded_card_preserves_top_level_sender_name() -> None:
    from wechat_mcp.forwarded_messages_utils import (
        ForwardedSubMessage,
        detect_forwarded_card,
    )

    ma = Rect(300.0, 52.0, 780.0, 678.0)
    img = Image.new("RGB", (1080, 900), (30, 30, 31))
    d = ImageDraw.Draw(img)
    # Group header avatar + forwarded Chat History card with internal footer divider
    d.rectangle((318, 110, 354, 146), fill=(90, 140, 200))
    d.rectangle((368, 130, 614, 244), fill=(47, 47, 48))
    for x in range(382, 540, 6):
        d.rectangle((x, 143, x + 3, 153), fill=(228, 228, 232))  # bright card title strokes
    for py in (167, 187):
        for x in range(382, 510, 6):
            d.rectangle((x, py, x + 2, py + 8), fill=(138, 138, 142))  # secondary preview strokes
    d.line((380, 214, 602, 214), fill=(68, 68, 70), width=1)
    for x in range(382, 456, 6):
        d.rectangle((x, 224, x + 2, 231), fill=(125, 125, 130))  # secondary footer strokes

    bubbles = detect_message_bubbles(img, ma)
    assert len(bubbles) == 1 and bubbles[0].has_header_avatar is True
    ocr = [
        OCRTextBox("王含灵", Rect(368.0, 111.0, 48.0, 14.0), 0.98),
        OCRTextBox("Chat History for Lab", Rect(380.0, 140.0, 168.0, 16.0), 0.99),
        OCRTextBox("Alice: benchmark v1", Rect(380.0, 164.0, 152.0, 14.0), 0.97),
        OCRTextBox("Bob: looks solid", Rect(380.0, 184.0, 132.0, 14.0), 0.97),
        OCRTextBox("Chat History", Rect(380.0, 222.0, 84.0, 12.0), 0.98),
    ]
    located = fmu_located = None
    from wechat_mcp.fetch_messages_by_chat_utils import fuse_bubbles_and_ocr_located

    fmu_located = fuse_bubbles_and_ocr_located(bubbles, ocr, ma)
    assert len(fmu_located) == 1
    assert fmu_located[0].sender_name == "王含灵"
    card = detect_forwarded_card(fmu_located[0], img, ma)
    assert card is not None

    msg = ChatMessage(
        sender="OTHER",
        text=fmu_located[0].text,
        sender_name=fmu_located[0].sender_name,
        forwarded_title="Chat History for Lab",
        forwarded_messages=[ForwardedSubMessage("Alice", "14:20", "benchmark v1")],
    )
    d_out = msg.to_dict()
    assert list(d_out.keys()) == [
        "sender",
        "sender_name",
        "text",
        "forwarded_title",
        "forwarded_messages",
        "forwarded_truncated",
    ]
    assert d_out["sender_name"] == "王含灵"


def test_direct_quote_sub_pill_split_emoji_nicknames_padded_quote_chips_and_long_chain_dp() -> None:
    from wechat_mcp.fetch_messages_by_chat_utils import merge_older_messages_with_alignment

    # 1. 1:1 / hidden-nickname quote-reply >=22pt sub-pill 5pt below a 1-line OTHER bubble
    #    must NOT get has_header_avatar=True or disable narrow-pane banner protection;
    #    meanwhile a top-border group bubble at by0=ma.y+13 in a 220pt pane keeps has_header_avatar=True.
    ma_220 = Rect(300.0, 52.0, 220.0, 420.0)
    dm_quote_img = Image.new("RGB", (520, 520), (30, 30, 31))
    dq = ImageDraw.Draw(dm_quote_img)
    # 1-line 1:1 OTHER bubble (y=100..136) with 1:1 avatar aligned at y=100..136
    dq.rectangle((314, 100, 350, 136), fill=(95, 140, 200))
    dq.rectangle((358, 100, 456, 136), fill=(47, 47, 48))
    # >=22pt 2-line quoted sub-pill 5pt below (y=141..169) with NO avatar of its own
    dq.rectangle((358, 141, 452, 169), fill=(44, 44, 46))
    # Later dark-avatar 1:1 OTHER bubble (y=240..278) preceded by a centered banner "Admin Approval"
    dq.rectangle((314, 240, 350, 276), fill=(32, 32, 33))
    dq.rectangle((358, 240, 456, 278), fill=(47, 47, 48))

    dm_q_bubbles = detect_message_bubbles(dm_quote_img, ma_220)
    assert [b.has_header_avatar for b in dm_q_bubbles] == [False, False, None]
    dm_q_msgs = fuse_bubbles_and_ocr(
        dm_q_bubbles,
        [
            OCRTextBox("Main reply", Rect(366.0, 110.0, 72.0, 15.0), 0.99),
            OCRTextBox("Alice: quoted two\nlines here", Rect(366.0, 145.0, 78.0, 20.0), 0.96),
            OCRTextBox("Admin Approval", Rect(368.0, 220.0, 84.0, 13.0), 0.95),
            OCRTextBox("Follow-up 1:1 msg", Rect(366.0, 251.0, 82.0, 15.0), 0.99),
        ],
        ma_220,
    )
    assert [m.sender_name for m in dm_q_msgs] == [None, None, None]

    # Group chat with low-contrast white-bg avatar (has_header_avatar=None) + >=22pt quote sub-pill
    # 5pt below must NOT cast a fake False vote that wipes the parent or later group sender_name!
    grp_lc_quote = Image.new("RGB", (960, 420), (250, 250, 250))
    dglq = ImageDraw.Draw(grp_lc_quote)
    dglq.rectangle((318, 92, 354, 128), fill=(254, 254, 254))  # low-contrast avatar -> None
    dglq.rectangle((368, 112, 588, 148), fill=(238, 238, 240))  # Alice main bubble
    dglq.rectangle((368, 153, 560, 181), fill=(234, 234, 236))  # >=22pt quote sub-pill 5pt below
    dglq.rectangle((318, 222, 354, 258), fill=(254, 254, 254))  # Bob low-contrast avatar -> None
    dglq.rectangle((368, 242, 588, 278), fill=(238, 238, 240))  # Bob bubble
    ma_glq = Rect(300.0, 52.0, 660.0, 340.0)
    glq_bubbles = detect_message_bubbles(grp_lc_quote, ma_glq)
    assert [b.has_header_avatar for b in glq_bubbles] == [None, None, None]
    glq_msgs = fuse_bubbles_and_ocr(
        glq_bubbles,
        [
            OCRTextBox("Alice", Rect(368.0, 93.0, 44.0, 14.0), 0.98),
            OCRTextBox("Replying with quote", Rect(380.0, 122.0, 150.0, 16.0), 0.99),
            OCRTextBox("Earlier: multi-line\nquoted context", Rect(378.0, 157.0, 140.0, 20.0), 0.95),
            OCRTextBox("Bob", Rect(368.0, 223.0, 36.0, 14.0), 0.98),
            OCRTextBox("Next low-contrast member", Rect(380.0, 252.0, 175.0, 16.0), 0.99),
        ],
        ma_glq,
    )
    assert [(m.sender_name, m.text) for m in glq_msgs] == [
        ("Alice", "Replying with quote"),
        (None, "Earlier: multi-line\nquoted context"),
        ("Bob", "Next low-contrast member"),
    ]

    # Top-border group bubble at by0 = ma.y + 13 = 65 in 220pt pane (avatar y=53..82, elided nickname)
    top_grp_220 = Image.new("RGB", (520, 220), (30, 30, 31))
    dtg = ImageDraw.Draw(top_grp_220)
    dtg.rectangle((314, 53, 350, 82), fill=(95, 145, 205))
    dtg.rectangle((358, 65, 456, 103), fill=(47, 47, 48))
    top_b = detect_message_bubbles(top_grp_220, Rect(300.0, 52.0, 220.0, 150.0))
    assert len(top_b) == 1 and top_b[0].has_header_avatar is True
    top_m = fuse_bubbles_and_ocr(
        top_b,
        [
            OCRTextBox("Alexander...", Rect(358.0, 53.0, 102.0, 10.0), 0.96),
            OCRTextBox("Top narrow msg", Rect(366.0, 76.0, 82.0, 15.0), 0.99),
        ],
        Rect(300.0, 52.0, 220.0, 150.0),
        drop_top_clipped=False,
    )
    assert top_m[0].sender_name == "Alexander..."

    # 2. Double-bitmap-emoji / WeCom org split nickname (gap=38pt > 26pt, right box 1pt lower from 'p')
    #    plus padded <22pt single-line quote chip (gap_from_prev=8pt, v_gap=13pt) on low-contrast 1:1 chat.
    ma_wide = Rect(300.0, 52.0, 660.0, 500.0)
    split_img = Image.new("RGB", (960, 600), (250, 250, 250))
    dsp = ImageDraw.Draw(split_img)
    dsp.rectangle((318, 96, 354, 132), fill=(80, 130, 210))
    dsp.rectangle((368, 116, 588, 154), fill=(238, 238, 240))
    split_b = detect_message_bubbles(split_img, ma_wide)
    split_m = fuse_bubbles_and_ocr(
        split_b,
        [
            OCRTextBox("Alice", Rect(367.0, 97.7, 29.2, 11.6), 0.98),
            OCRTextBox("Group", Rect(433.7, 97.7, 36.7, 12.6), 0.98),  # gap=37.5pt, bottom +1.0pt
            OCRTextBox("Split emoji alias ok", Rect(380.0, 127.0, 160.0, 16.0), 0.99),
        ],
        ma_wide,
    )
    assert split_m[0].sender_name == "Alice Group"

    low_contrast_dm = Image.new("RGB", (960, 600), (250, 250, 250))
    dlc = ImageDraw.Draw(low_contrast_dm)
    dlc.rectangle((318, 90, 354, 126), fill=(254, 254, 254))  # white-bg avatar -> None
    dlc.rectangle((368, 90, 588, 128), fill=(238, 238, 240))
    dlc.rectangle((318, 163, 354, 199), fill=(254, 254, 254))
    dlc.rectangle((368, 163, 588, 201), fill=(238, 238, 240))
    lc_b = detect_message_bubbles(low_contrast_dm, ma_wide)
    lc_m = fuse_bubbles_and_ocr(
        lc_b,
        [
            OCRTextBox("First 1:1 msg", Rect(380.0, 101.0, 120.0, 16.0), 0.99),
            # Padded <22pt quote chip at y=132..153 -> text at y=136..150 (gap_from_prev=8, v_gap=13)
            OCRTextBox("Bob: see you at 3", Rect(375.0, 136.0, 94.0, 14.0), 0.95),
            OCRTextBox("Second 1:1 msg", Rect(380.0, 174.0, 130.0, 16.0), 0.99),
        ],
        ma_wide,
    )
    assert [m.sender_name for m in lc_m] == [None, None]

    # 3. 5-person >=20-char identical group chain-reply ("打卡接龙") must preserve ALL 5 distinct senders!
    chain_txt = "我已认真阅读群公告并确认按时参加周五下午组会讨论！"
    assert len(chain_txt) >= 20
    frames = [
        [
            ChatMessage("OTHER", chain_txt, sender_name="Charlie"),
            ChatMessage("OTHER", chain_txt, sender_name="David"),
            ChatMessage("OTHER", chain_txt, sender_name="Eve"),
        ],
        [
            ChatMessage("OTHER", chain_txt, sender_name="Alice"),
            ChatMessage("OTHER", chain_txt, sender_name="Bob"),
            ChatMessage("OTHER", chain_txt, sender_name="Charlie"),
        ],
        [
            ChatMessage("ME", "请大家接龙确认："),
            ChatMessage("OTHER", chain_txt, sender_name="Alice"),
            ChatMessage("OTHER", chain_txt, sender_name="Bob"),
        ],
    ]
    acc_chain: list[ChatMessage] = []
    for fr in frames:
        acc_chain, _, _ = merge_older_messages_with_alignment(fr, acc_chain)
    assert [(m.sender, m.sender_name) for m in acc_chain] == [
        ("ME", None),
        ("OTHER", "Alice"),
        ("OTHER", "Bob"),
        ("OTHER", "Charlie"),
        ("OTHER", "David"),
        ("OTHER", "Eve"),
    ]


def test_fetch_messages_page_canvas_timestamps_forward_fill_and_pagination_checkpoint(
    monkeypatch,
) -> None:
    import wechat_mcp.fetch_messages_by_chat_utils as fmu
    import wechat_mcp.wechat_accessibility as wa
    from wechat_mcp.wechat_vision import WindowSnapshot

    fmu.invalidate_pagination_cache()

    w, h = 964, 741
    win_bounds = Rect(0.0, 0.0, float(w), float(h))
    # 12 messages across ~1,100pt vertical world history with centered canvas timestamp banners
    # AND a group member literally nicknamed "今天" (left-aligned, must NOT become a canvas time!).
    world_timestamps = [
        (165, "昨天 23:54"),
        (615, "2026-10-1214:55"),
        (975, "10：05"),
    ]
    world_messages = [
        (60, "OTHER", "Alice", "Pre-timestamp oldest note"),
        (195, "OTHER", "今天的值班同学", "Nickname starts with today"),
        (285, "ME", None, "Late night reply two"),
        (375, "OTHER", "Bob", "Late night reply three"),
        (465, "ME", None, "Late night reply four"),
        (645, "OTHER", "Alice", "Afternoon update five"),
        (735, "ME", None, "Afternoon update six"),
        (825, "OTHER", "Charlie", "Afternoon update seven"),
        (1005, "OTHER", "Alice", "Morning sync eight"),
        (1095, "ME", None, "Morning sync nine"),
        (1185, "OTHER", "Bob", "Morning sync ten"),
        (1275, "ME", None, "Newest bottom message eleven"),
    ]
    bottom_pos = 880
    state = {"pos": bottom_pos, "extra_bottom": False}
    ocr_calls: list[tuple[int, bool]] = []

    def render_world(pos: int) -> tuple[WindowSnapshot, list[OCRTextBox]]:
        img = make_dark_wechat_window(
            w, h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540
        )
        draw = ImageDraw.Draw(img)
        # Paint static chat header title pixels so _chat_header_signature is non-empty & realistic
        draw.rectangle((324, 18, 468, 34), fill=(228, 228, 232))
        boxes: list[OCRTextBox] = []

        for wy, ts_txt in world_timestamps:
            sy = 52 + wy - pos
            if 54 <= sy and sy + 14 <= 538:
                boxes.append(OCRTextBox(ts_txt, Rect(586.0, float(sy), 92.0, 14.0), 0.98))
        # Stray left-aligned clock-like OCR token near avatar column must NEVER act as a canvas timestamp!
        stray_sy = 52 + 255 - pos
        if 54 <= stray_sy and stray_sy + 14 <= 538:
            boxes.append(OCRTextBox("11:11", Rect(368.0, float(stray_sy), 42.0, 14.0), 0.92))

        items = list(world_messages)
        if state["extra_bottom"]:
            items.append((1365, "OTHER", "Bob", "Brand new incoming message"))

        for wy, sender, nick, txt in items:
            by0 = 52 + wy - pos
            by1 = by0 + 42
            if by1 <= 53 or by0 >= 539:
                continue
            cy0, cy1 = max(52, by0), min(539, by1)
            if sender == "OTHER":
                av_y0 = by0 - 18
                av_y1 = av_y0 + 36
                if av_y1 > 52 and av_y0 < 539:
                    draw.rectangle(
                        (318, max(52, av_y0), 354, min(539, av_y1)),
                        fill=(90, 135, 190),
                    )
                if nick and 53 <= by0 - 17 and by0 - 3 <= 538:
                    boxes.append(
                        OCRTextBox(nick, Rect(368.0, float(by0 - 17), 54.0, 14.0), 0.97)
                    )
                if cy1 - cy0 >= 24:
                    draw.rectangle((368, cy0, 680, cy1), fill=(47, 47, 48))
                    if by0 >= 52 and by1 <= 539:
                        boxes.append(
                            OCRTextBox(txt, Rect(380.0, float(by0 + 12), 240.0, 15.0), 0.99)
                        )
            else:
                if cy1 - cy0 >= 24:
                    draw.rectangle((908, cy0, 944, min(539, cy0 + 36)), fill=(180, 145, 95))
                    draw.rectangle((660, cy0, 892, cy1), fill=(68, 207, 141))
                    if by0 >= 52 and by1 <= 539:
                        boxes.append(
                            OCRTextBox(txt, Rect(674.0, float(by0 + 12), 196.0, 15.0), 0.99)
                        )
        return WindowSnapshot(1, "Weixin", win_bounds, None, img), boxes

    def fake_ocr(_snap: WindowSnapshot, region: Rect, *, refine_english: bool = True) -> list[OCRTextBox]:
        ocr_calls.append((state["pos"], refine_english))
        _, all_boxes = render_world(state["pos"])
        return [
            b for b in all_boxes if region.y <= b.rect.center[1] <= region.bottom
        ]

    def fake_scroll(_center: tuple[float, float], delta: int) -> None:
        max_p = bottom_pos + (90 if state["extra_bottom"] else 0)
        step = max(-180, min(180, int(delta * 16)))
        state["pos"] = max(0, min(max_p, state["pos"] - step))

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 16.0)
    monkeypatch.setattr(fmu, "activate_wechat", lambda: 4242)
    monkeypatch.setattr(fmu, "ensure_main_window_frontmost", lambda *_a, **_kw: None)
    monkeypatch.setattr(fmu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        fmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": win_bounds},
    )
    monkeypatch.setattr(fmu, "capture_window", lambda _w: render_world(state["pos"])[0])
    monkeypatch.setattr(fmu, "ocr_region", fake_ocr)
    monkeypatch.setattr(fmu, "post_scroll", fake_scroll)

    # Page 1: newest 4 messages (all sit below "10：05" -> normalized "10:05" forward-filled!)
    p1 = fmu.fetch_messages_page(
        limit=4, offset=0, expand_forwarded=False, transcribe_voice=False
    )
    assert [m["text"] for m in p1["messages"]] == [
        "Morning sync eight",
        "Morning sync nine",
        "Morning sync ten",
        "Newest bottom message eleven",
    ]
    assert [m.get("time") for m in p1["messages"]] == ["10:05"] * 4
    assert p1["has_more"] is True
    assert p1["next_offset"] == 4
    p1_ocr_count = len(ocr_calls)
    assert p1_ocr_count >= 1

    # Page 2: sequential offset=4 fast-seeks to Page 1's checkpoint without re-OCRing bottom!
    ocr_calls.clear()
    p2 = fmu.fetch_messages_page(
        limit=4, offset=4, expand_forwarded=False, transcribe_voice=False
    )
    assert [m["text"] for m in p2["messages"]] == [
        "Late night reply four",
        "Afternoon update five",
        "Afternoon update six",
        "Afternoon update seven",
    ]
    assert [m.get("time") for m in p2["messages"]] == [
        "昨天 23:54",
        "2026-10-12 14:55",
        "2026-10-12 14:55",
        "2026-10-12 14:55",
    ]
    # Fast-seek skipped re-OCRing bottom_pos!
    assert all(pos < bottom_pos for pos, _ref in ocr_calls)

    # Page 3: sequential offset=8 reaches top of history; left-aligned nickname "今天" stays
    # sender_name="今天" under "昨天 23:54", while the message above all dividers omits "time"!
    ocr_calls.clear()
    p3 = fmu.fetch_messages_page(
        limit=4, offset=8, expand_forwarded=False, transcribe_voice=False
    )
    assert [m["text"] for m in p3["messages"]] == [
        "Pre-timestamp oldest note",
        "Nickname starts with today",
        "Late night reply two",
        "Late night reply three",
    ]
    assert "time" not in p3["messages"][0]
    assert p3["messages"][1]["sender_name"] == "今天的值班同学"
    assert [m.get("time") for m in p3["messages"][1:]] == ["昨天 23:54"] * 3
    assert p3["has_more"] is False

    # Repeating offset=4 when history is already cached & unchanged returns in ZERO OCR calls!
    ocr_calls.clear()
    p2_cached = fmu.fetch_messages_page(
        limit=4, offset=4, expand_forwarded=False, transcribe_voice=False
    )
    assert p2_cached["messages"] == p2["messages"]
    assert ocr_calls == []

    # Cold deep-offset scan after bottom_sig changes (new message arrives) invalidates cache
    # immediately and uses refine_english=False on skipped newest frames, True on target page!
    state["extra_bottom"] = True
    state["pos"] = bottom_pos + 90
    ocr_calls.clear()
    p_after_new = fmu.fetch_messages_page(
        limit=3, offset=8, expand_forwarded=False, transcribe_voice=False
    )
    assert p_after_new["returned_count"] == 3
    assert any(ref is False for _pos, ref in ocr_calls)
    assert any(ref is True for _pos, ref in ocr_calls)

    # Glued evening 20:00-23:59 & single-digit day canvas timestamps normalize cleanly
    assert fmu._normalize_canvas_timestamp("2026-10-1222:15") == "2026-10-12 22:15"
    assert fmu._normalize_canvas_timestamp("2026-10-520:05") == "2026-10-5 20:05"

    # After a deep cold offset=8 scan (where newest frames ran with refine_english=False),
    # a subsequent shallow offset=1 call MUST NOT serve unrefined text from _PAGINATION_CACHE!
    def url_sensitive_ocr(
        _snap: WindowSnapshot, region: Rect, *, refine_english: bool = True
    ) -> list[OCRTextBox]:
        ocr_calls.append((state["pos"], refine_english))
        _, all_boxes = render_world(state["pos"])
        out_boxes: list[OCRTextBox] = []
        for b in all_boxes:
            if not (region.y <= b.rect.center[1] <= region.bottom):
                continue
            suffix = "/a" if refine_english else " / o"
            txt = (
                f"{b.text} https://example.com{suffix}"
                if "Morning sync" in b.text
                else b.text
            )
            out_boxes.append(OCRTextBox(txt, b.rect, b.confidence))
        return out_boxes

    fmu.invalidate_pagination_cache()
    monkeypatch.setattr(fmu, "ocr_region", url_sensitive_ocr)
    _ = fmu.fetch_messages_page(
        limit=3, offset=8, expand_forwarded=False, transcribe_voice=False
    )
    ocr_calls.clear()
    shallow_after_deep = fmu.fetch_messages_page(
        limit=3, offset=1, expand_forwarded=False, transcribe_voice=False
    )
    assert all(
        m["text"].endswith("https://example.com/a")
        for m in shallow_after_deep["messages"]
        if "Morning sync" in m["text"]
    )
    assert any(ref is True for _pos, ref in ocr_calls)
    fmu.invalidate_pagination_cache()





