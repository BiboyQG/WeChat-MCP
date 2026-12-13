from __future__ import annotations

from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot, paint_text_box
import wechat_mcp.get_chat_info_utils as gci
from wechat_mcp.edit_chat_info_utils import ChatInfoEditError
from wechat_mcp.get_chat_info_utils import (
    extract_group_drawer_members,
    get_chat_info_for_open_chat,
    inspect_drawer_toggle_state,
    parse_contact_profile_card,
)
import wechat_mcp.wechat_accessibility as wx_ax
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def _draw_switch(
    draw: ImageDraw.ImageDraw,
    x: int,
    cy: int,
    *,
    on: bool,
    dark: bool,
) -> None:
    if on:
        draw.rounded_rectangle((x, cy - 9, x + 36, cy + 9), radius=9, fill=(7, 193, 96))
        draw.ellipse((x + 19, cy - 7, x + 33, cy + 7), fill=(255, 255, 255))
    else:
        track = (74, 74, 76) if dark else (226, 226, 228)
        knob = (210, 210, 214) if dark else (255, 255, 255)
        draw.rounded_rectangle((x, cy - 9, x + 36, cy + 9), radius=9, fill=track)
        draw.ellipse((x + 3, cy - 7, x + 17, cy + 7), fill=knob)


def test_header_title_count_and_more_button_detection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img = make_dark_wechat_window(
        1045, 760, nav_x=60, sidebar_x=300, header_y=51, composer_y=560
    )
    d = ImageDraw.Draw(img)
    hdr = Rect(300.0, 0.0, 745.0, 51.0)
    t_box = Rect(316.0, 17.0, 128.0, 17.0)
    c_box = Rect(448.0, 17.0, 38.0, 17.0)
    paint_text_box(img, t_box, (228, 228, 232))
    # Secondary gray count box next to title
    paint_text_box(img, c_box, (145, 145, 150))

    # Before drawing '...' dots -> detect_chat_header_more_button returns None
    assert wx_ax.detect_chat_header_more_button(img, hdr) is None

    # Narrow 500pt window where long bright title invades x = w - 85..w - 60: must NOT
    # be mistaken for '...' when no real right-edge 3-dot icon exists!
    narrow = make_dark_wechat_window(
        500, 444, nav_x=60, sidebar_x=136, header_y=51, composer_y=360
    )
    dn = ImageDraw.Draw(narrow)
    for gx in (422, 428, 434):
        dn.rectangle((gx, 24, gx + 2, 27), fill=(195, 195, 198))
    assert wx_ax.detect_chat_header_more_button(narrow, Rect(136.0, 0.0, 364.0, 51.0)) is None

    # Draw real '...' at right edge -> detected cleanly
    for dx in (1045 - 28, 1045 - 22, 1045 - 16):
        d.rectangle((dx, 25, dx + 2, 27), fill=(195, 195, 198))
    pt = wx_ax.detect_chat_header_more_button(img, hdr)
    assert pt is not None and abs(pt[0] - (1045 - 21)) <= 4.0

    snap = make_snapshot(img)
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, _r=None: [
            OCRTextBox("Proj (2026)", t_box, 0.99),
            OCRTextBox("(48)", c_box, 0.97),
        ],
    )
    title, count = wx_ax.extract_chat_title_and_count_from_header(snap, hdr)
    assert title == "Proj (2026)"
    assert count == 48


def test_inspect_drawer_toggle_state_dark_light_clipping_and_green_bubble_isolation() -> None:
    for dark in (True, False):
        canvas_bg = (30, 30, 31) if dark else (250, 250, 250)
        drawer_bg = (42, 42, 44) if dark else (246, 246, 246)
        img = Image.new("RGB", (1000, 600), canvas_bg)
        d = ImageDraw.Draw(img)
        d_rect = Rect(716.0, 0.0, 284.0, 600.0)
        d.rectangle((716, 0, 999, 599), fill=drawer_bg)

        # Big green "ME" chat bubble right next to the drawer on the left at y=180..260!
        me_green = (68, 207, 141) if dark else (149, 236, 105)
        d.rectangle((480, 180, 712, 260), fill=me_green)

        # Row 1 (cy=150): ON switch
        _draw_switch(d, 944, 150, on=True, dark=dark)
        assert (
            inspect_drawer_toggle_state(img, d_rect, Rect(736.0, 142.0, 110.0, 16.0))
            is True
        )

        # Row 2 (cy=210, horizontally aligned with the green ME bubble on the left!): OFF switch
        _draw_switch(d, 944, 210, on=False, dark=dark)
        assert (
            inspect_drawer_toggle_state(img, d_rect, Rect(736.0, 202.0, 110.0, 16.0))
            is False
        )

        # Row 3 (cy=280): No switch (e.g. text row with a thin '>' chevron) -> None
        chev_fg = (120, 120, 124) if dark else (170, 170, 174)
        d.line((974, 276, 978, 280), fill=chev_fg, width=1)
        d.line((978, 280, 974, 284), fill=chev_fg, width=1)
        assert (
            inspect_drawer_toggle_state(img, d_rect, Rect(736.0, 272.0, 110.0, 16.0))
            is None
        )

        # Row 4 (cy=592, clipped at bottom edge) and Row 0 (cy=32, inside sticky header) -> None
        _draw_switch(d, 944, 592, on=True, dark=dark)
        _draw_switch(d, 944, 32, on=True, dark=dark)
        assert (
            inspect_drawer_toggle_state(img, d_rect, Rect(736.0, 584.0, 110.0, 16.0))
            is None
        )
        assert (
            inspect_drawer_toggle_state(img, d_rect, Rect(736.0, 24.0, 110.0, 16.0))
            is None
        )


def test_extract_group_drawer_members_4col_grid_denoising() -> None:
    d_rect = Rect(716.0, 0.0, 284.0, 720.0)
    # 4 columns across x=[728..988], col_w = 65pt -> centers ~ 760, 825, 890, 955
    boxes = [
        OCRTextBox("聊天信息(18)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("搜索群成员", Rect(740.0, 54.0, 84.0, 16.0), 0.96),
        # Avatar interior monogram letters sitting 26..30pt above captions (including col 2 emoji-only member!)
        OCRTextBox("A", Rect(752.0, 96.0, 14.0, 14.0), 0.88),
        OCRTextBox("EMO", Rect(880.0, 96.0, 24.0, 13.0), 0.85),
        # Row 1 captions (tight 6pt inter-column gap between col 0 and col 1 must NOT glue across columns,
        # while intra-slot "John" + " Li" with 3pt gap inside col 1 MUST merge!)
        OCRTextBox("AliceLong", Rect(731.0, 128.0, 58.0, 14.0), 0.98),
        OCRTextBox("John", Rect(796.0, 128.0, 27.0, 14.0), 0.98),
        OCRTextBox("Li", Rect(826.0, 128.0, 14.0, 14.0), 0.98),
        OCRTextBox("王含灵", Rect(934.0, 128.0, 42.0, 14.0), 0.99),
        # Row 2 captions + '+' and '-' tiles + trailing '移出'
        OCRTextBox("Mingyuan", Rect(732.0, 202.0, 56.0, 14.0), 0.98),
        OCRTextBox("+", Rect(818.0, 174.0, 16.0, 16.0), 0.95),
        OCRTextBox("添加", Rect(812.0, 202.0, 28.0, 14.0), 0.92),
        OCRTextBox("-", Rect(884.0, 174.0, 16.0, 16.0), 0.95),
        OCRTextBox("移出", Rect(878.0, 202.0, 28.0, 14.0), 0.92),
        OCRTextBox("查看更多群成员 >", Rect(804.0, 244.0, 108.0, 16.0), 0.98),
        OCRTextBox("群聊名称", Rect(736.0, 286.0, 64.0, 16.0), 0.99),
    ]
    members, has_more, vm_count = extract_group_drawer_members(d_rect, boxes)
    assert members == ["AliceLong", "John Li", "王含灵", "Mingyuan"]
    assert has_more is True
    assert vm_count is None


def test_parse_contact_profile_card_three_branches_tags_and_multiline_description() -> None:
    card_img = Image.new("RGB", (320, 420), (42, 42, 44))
    paint_text_box(card_img, Rect(84.0, 28.0, 120.0, 20.0), (232, 232, 235))
    snap = WindowSnapshot(5, "", Rect(400.0, 140.0, 320.0, 420.0), None, card_img)

    # Branch 1: Remarked contact with explicit `Nickname:` sub-line, 2 tag pills (gap=10pt),
    # and multi-line Description starting with "From UIUC CS lab >" (must NOT leak into `source`!)
    boxes_remarked = [
        OCRTextBox("Alice (UIUC) ♀", Rect(84.0, 28.0, 120.0, 20.0), 0.99),
        OCRTextBox("...", Rect(288.0, 20.0, 18.0, 14.0), 0.90),
        OCRTextBox("Nickname: Alice Wang", Rect(84.0, 56.0, 140.0, 14.0), 0.98),
        OCRTextBox("Weixin ID: alice_wx99", Rect(84.0, 74.0, 145.0, 14.0), 0.99),
        OCRTextBox("Region: United States", Rect(84.0, 92.0, 142.0, 14.0), 0.98),
        OCRTextBox("Remark", Rect(22.0, 142.0, 52.0, 15.0), 0.99),
        OCRTextBox("Alice (UIUC)", Rect(104.0, 142.0, 92.0, 15.0), 0.99),
        OCRTextBox("Tags", Rect(22.0, 174.0, 40.0, 15.0), 0.99),
        OCRTextBox("CS 598", Rect(104.0, 174.0, 48.0, 15.0), 0.98),
        OCRTextBox("LabMate", Rect(162.0, 174.0, 56.0, 15.0), 0.98),  # gap=10pt -> 2nd pill
        OCRTextBox(">", Rect(296.0, 174.0, 10.0, 15.0), 0.90),
        OCRTextBox("Description", Rect(22.0, 208.0, 74.0, 15.0), 0.99),
        OCRTextBox("From UIUC CS lab >", Rect(104.0, 208.0, 132.0, 15.0), 0.98),
        OCRTextBox(" benchmark lead", Rect(104.0, 228.0, 112.0, 15.0), 0.98),
        OCRTextBox("Source", Rect(22.0, 264.0, 50.0, 15.0), 0.99),
        OCRTextBox("Added via group chat", Rect(104.0, 264.0, 140.0, 15.0), 0.98),
        OCRTextBox("Send Message", Rect(110.0, 360.0, 100.0, 18.0), 0.99),
    ]
    p1 = parse_contact_profile_card(snap, boxes_remarked, "Alice (UIUC)")
    assert p1 == {
        "nickname": "Alice Wang",
        "wechat_id": "alice_wx99",
        "remark": "Alice (UIUC)",
        "description": "From UIUC CS lab >\nbenchmark lead",
        "tags": ["CS 598", "LabMate"],
        "region": "United States",
        "source": "Added via group chat",
    }

    # Branch 2: Same-name remark (`remark == nickname`, WeChat hides `Nickname:` line)
    boxes_same_remark = [
        OCRTextBox("Leo", Rect(84.0, 28.0, 48.0, 20.0), 0.99),
        OCRTextBox("微信号：leo_id", Rect(84.0, 60.0, 110.0, 14.0), 0.99),
        OCRTextBox("备注", Rect(22.0, 130.0, 36.0, 15.0), 0.99),
        OCRTextBox("Leo", Rect(104.0, 130.0, 36.0, 15.0), 0.99),
    ]
    p2 = parse_contact_profile_card(snap, boxes_same_remark, "Leo")
    assert p2["nickname"] == "Leo"
    assert p2["remark"] == "Leo"
    assert p2["tags"] == []
    assert p2["description"] is None

    # Branch 3: Unremarked contact (placeholder in Remark row -> remark=None, nickname=title)
    boxes_unremarked = [
        OCRTextBox("王含灵", Rect(84.0, 28.0, 64.0, 20.0), 0.99),
        OCRTextBox("微信号：whl_research", Rect(84.0, 60.0, 140.0, 14.0), 0.99),
        OCRTextBox("备注", Rect(22.0, 130.0, 36.0, 15.0), 0.99),
        OCRTextBox("添加备注名", Rect(104.0, 130.0, 74.0, 15.0), 0.96),
    ]
    p3 = parse_contact_profile_card(snap, boxes_unremarked, "王含灵")
    assert p3["nickname"] == "王含灵"
    assert p3["remark"] is None
    assert p3["wechat_id"] == "whl_research"


def test_get_chat_info_builtin_short_window_multiframe_group_and_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clicks: list[tuple[float, float]] = []
    closed_calls: list[tuple[object, float | None]] = []

    # 1. Built-in File Transfer returns 0-click builtin payload immediately.
    ft_img = make_dark_wechat_window(
        960, 640, nav_x=60, sidebar_x=280, header_y=51, composer_y=500
    )
    ft_snap = make_snapshot(ft_img)
    monkeypatch.setattr(gci, "activate_wechat", lambda: 321)
    monkeypatch.setattr(
        gci,
        "get_or_capture_main_window",
        lambda **_kw: (321, ft_snap, wx_ax.detect_main_window_layout(ft_img)),
    )
    monkeypatch.setattr(
        gci,
        "extract_chat_title_and_count_from_header",
        lambda _s, _h: ("File Transfer", None),
    )
    monkeypatch.setattr(
        gci, "click_screen_point", lambda x, y: clicks.append((x, y))
    )

    res_ft = get_chat_info_for_open_chat("File Transfer")
    assert res_ft == {
        "ok": True,
        "chat_name": "File Transfer",
        "chat_type": "builtin",
        "drawer_available": False,
        "mute_notifications": None,
        "pin_to_top": None,
    }
    assert clicks == []

    # 2. Short 444pt group window requiring 3 scroll frames to stitch multi-line Group Notice
    #    (containing "备注：周三前提交" inside notice body!), Group Name "备注 讨论群", Remark placeholder,
    #    My Alias, and 3 toggles — with ZERO clicks on Group Name / Group Notice!
    short_w, short_h = 620, 444
    d_rect = Rect(336.0, 0.0, 284.0, 444.0)

    def _make_group_frame(frame_idx: int) -> tuple[WindowSnapshot, Rect, list[OCRTextBox], bool]:
        im = make_dark_wechat_window(
            short_w, short_h, nav_x=60, sidebar_x=180, header_y=51, composer_y=360
        )
        dr = ImageDraw.Draw(im)
        dr.rectangle((336, 0, 619, 443), fill=(42, 42, 44))
        dr.line((336, 0, 336, 443), fill=(58, 58, 60))
        for dx in (short_w - 28, short_w - 22, short_w - 16):
            dr.rectangle((dx, 25, dx + 2, 27), fill=(195, 195, 198))

        if frame_idx == 0:
            bxs = [
                OCRTextBox("聊天信息(26)", Rect(432.0, 16.0, 92.0, 18.0), 0.99),
                OCRTextBox("Alice", Rect(354.0, 118.0, 42.0, 14.0), 0.98),
                OCRTextBox("Bob", Rect(422.0, 118.0, 34.0, 14.0), 0.98),
                OCRTextBox("查看更多群成员", Rect(428.0, 162.0, 96.0, 15.0), 0.98),
                OCRTextBox("群聊名称", Rect(354.0, 206.0, 64.0, 16.0), 0.99),
                OCRTextBox("备注 讨论群", Rect(354.0, 228.0, 86.0, 16.0), 0.98),
                OCRTextBox("群公告", Rect(354.0, 272.0, 48.0, 16.0), 0.99),
                OCRTextBox("第一行公告说明", Rect(354.0, 296.0, 110.0, 16.0), 0.98),
                OCRTextBox("备注：周三前提交代码", Rect(354.0, 320.0, 146.0, 16.0), 0.98),
            ]
        elif frame_idx == 1:
            bxs = [
                OCRTextBox("聊天信息(26)", Rect(432.0, 16.0, 92.0, 18.0), 0.99),
                OCRTextBox("备注：周三前提交代码", Rect(354.0, 82.0, 146.0, 16.0), 0.98),
                OCRTextBox("第三行补充细节...", Rect(354.0, 106.0, 128.0, 16.0), 0.98),
                OCRTextBox("备注", Rect(354.0, 154.0, 36.0, 16.0), 0.99),
                OCRTextBox("群聊的备注仅自己可见", Rect(354.0, 178.0, 150.0, 16.0), 0.96),
                OCRTextBox("我在本群的昵称", Rect(354.0, 224.0, 110.0, 16.0), 0.99),
                OCRTextBox("Banghao", Rect(354.0, 248.0, 68.0, 16.0), 0.98),
                OCRTextBox("显示群成员昵称", Rect(354.0, 304.0, 110.0, 16.0), 0.99),
            ]
            _draw_switch(dr, 566, 312, on=True, dark=True)
        else:
            bxs = [
                OCRTextBox("聊天信息(26)", Rect(432.0, 16.0, 92.0, 18.0), 0.99),
                OCRTextBox("消息免打扰", Rect(354.0, 120.0, 82.0, 16.0), 0.99),
                OCRTextBox("置顶聊天", Rect(354.0, 168.0, 68.0, 16.0), 0.99),
                OCRTextBox("退出群聊", Rect(444.0, 240.0, 68.0, 18.0), 0.99),
            ]
            _draw_switch(dr, 566, 128, on=True, dark=True)
            _draw_switch(dr, 566, 176, on=False, dark=True)
        return (make_snapshot(im), d_rect, bxs, False)

    scroll_step = {"k": 0}
    pre_short = make_dark_wechat_window(
        short_w, short_h, nav_x=60, sidebar_x=180, header_y=51, composer_y=360
    )
    for dx in (short_w - 28, short_w - 22, short_w - 16):
        ImageDraw.Draw(pre_short).rectangle((dx, 25, dx + 2, 27), fill=(195, 195, 198))
    pre_short_snap = make_snapshot(pre_short)

    monkeypatch.setattr(
        gci,
        "get_or_capture_main_window",
        lambda **_kw: (321, pre_short_snap, wx_ax.detect_main_window_layout(pre_short)),
    )
    monkeypatch.setattr(
        gci,
        "extract_chat_title_and_count_from_header",
        lambda _s, _h: ("备注 讨论群", 26),
    )
    drawer_open = {"open": False}
    monkeypatch.setattr(
        gci,
        "click_screen_point",
        lambda x, y: (clicks.append((x, y)) or drawer_open.__setitem__("open", True)),
    )
    monkeypatch.setattr(
        gci,
        "_capture_open_drawer",
        lambda *_a, **_kw: (
            _make_group_frame(min(2, scroll_step["k"])) if drawer_open["open"] else None
        ),
    )
    monkeypatch.setattr(gci, "find_main_wechat_window", lambda _pid: {"window_id": 1, "bounds": pre_short_snap.bounds})
    monkeypatch.setattr(gci, "get_upward_scroll_sign", lambda *_a, **_kw: 1)
    monkeypatch.setattr(
        gci,
        "post_scroll",
        lambda *_a, **_kw: scroll_step.__setitem__("k", scroll_step["k"] + 1),
    )
    monkeypatch.setattr(
        gci,
        "_close_drawer_and_overlays",
        lambda _pid, _base, _more, *, known_open_drawer=None, chat_pane_x=None: (
            closed_calls.append((known_open_drawer, chat_pane_x)) or None
        ),
    )
    monkeypatch.setattr(gci.time, "sleep", lambda _s: None)

    clicks.clear()
    res_grp = get_chat_info_for_open_chat("备注 讨论群")
    assert res_grp == {
        "ok": True,
        "chat_name": "备注 讨论群",
        "chat_type": "group",
        "member_count": 26,
        "group_name": "备注 讨论群",
        "group_notice": "第一行公告说明\n备注：周三前提交代码\n第三行补充细节...",
        "group_notice_truncated": True,
        "group_remark": None,
        "my_alias_in_group": "Banghao",
        "members": ["Alice", "Bob"],
        "members_truncated": True,
        "mute_notifications": True,
        "pin_to_top": False,
        "display_member_names": True,
    }
    # Exactly 1 click total (opening top-right '...'), ZERO clicks on Group Name or Group Notice!
    assert len(clicks) == 1
    assert len(closed_calls) == 1 and closed_calls[0][1] == 180.0

    # 3. Contact exception cleanup: if Profile Card fails to open, finally passes known_open_drawer=None!
    closed_calls.clear()
    contact_drawer_boxes = [
        OCRTextBox("Chat Info", Rect(436.0, 16.0, 72.0, 18.0), 0.99),
        OCRTextBox("Alice", Rect(356.0, 110.0, 44.0, 14.0), 0.98),
        OCRTextBox("+", Rect(422.0, 76.0, 16.0, 16.0), 0.95),
        OCRTextBox("Mute Notifications", Rect(354.0, 180.0, 130.0, 16.0), 0.99),
    ]
    monkeypatch.setattr(
        gci,
        "extract_chat_title_and_count_from_header",
        lambda _s, _h: ("Alice", None),
    )
    monkeypatch.setattr(
        gci,
        "_capture_open_drawer",
        lambda *_a, **_kw: (
            (pre_short_snap, d_rect, contact_drawer_boxes, False)
            if drawer_open["open"]
            else None
        ),
    )
    monkeypatch.setattr(gci, "list_wechat_overlay_windows", lambda *_a, **_kw: [])

    with pytest.raises(ChatInfoEditError) as prof_err:
        get_chat_info_for_open_chat("Alice")
    assert prof_err.value.error_code == "profile_card_not_found"
    assert len(closed_calls) == 1
    assert closed_calls[0][0] is None  # forces fresh re-probe in _close_drawer_and_overlays!


def test_review_regressions_grid_row2_avatars_two_col_drawer_profile_card_and_preopened_drawer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. 4-column member grid:
    #    - Row 2 avatar interior monograms ("M", "VIP") at y=170..184 must NOT delete Row 1 real
    #      members ("AliceLong", "Bob") at y=128..142;
    #    - Wide multi-column glued Vision box ("Carol Dave", "Mingy...Bang...") splits across columns!
    d_rect = Rect(716.0, 0.0, 284.0, 720.0)
    grid_boxes = [
        OCRTextBox("Chat Info (6)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("Q Search", Rect(740.0, 54.0, 78.0, 16.0), 0.96),
        OCRTextBox("AliceLong", Rect(731.0, 128.0, 58.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 128.0, 32.0, 14.0), 0.98),
        # Glued 2-column OCR box spanning cols 2 & 3
        OCRTextBox("Carol Dave", Rect(868.0, 128.0, 108.0, 14.0), 0.97),
        # Row 2 avatar monograms at y=158..184 (including col 2 above emoji-only member with no caption!)
        OCRTextBox("M", Rect(752.0, 170.0, 14.0, 14.0), 0.88),
        OCRTextBox("VIP", Rect(880.0, 158.0, 22.0, 12.0), 0.88),
        # Row 2 captions at y=202..216 (glued elided 2-column box in cols 0 & 1; col 2 is emoji-only!)
        OCRTextBox("Mingy...Bang...", Rect(732.0, 202.0, 118.0, 14.0), 0.97),
        OCRTextBox("Group Name", Rect(736.0, 260.0, 80.0, 16.0), 0.99),
        OCRTextBox("CS598 Systems", Rect(820.0, 260.0, 110.0, 16.0), 0.98),
    ]
    members, has_more, _ = extract_group_drawer_members(d_rect, grid_boxes)
    assert members == ["AliceLong", "Bob", "Carol", "Dave", "Mingy...", "Bang..."]
    assert has_more is False

    # Sandwiched 3-monogram Row 2 ("CS", "AI", "ML" at cy=174) above 2 text captions + 1 emoji
    # member, plus trailing all-emoji Row 2 single monogram ("VIP" at dy=30.5), plus no-search
    # 3-avatar small group (`grid_top=48`): none may cascade-delete real captions!
    sandwiched_boxes = [
        OCRTextBox("Chat Info (7)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("Search", Rect(740.0, 54.0, 64.0, 16.0), 0.96),
        OCRTextBox("Alice", Rect(734.0, 128.0, 42.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 128.0, 32.0, 14.0), 0.98),
        OCRTextBox("Carol", Rect(874.0, 128.0, 40.0, 14.0), 0.98),
        OCRTextBox("Dave", Rect(940.0, 128.0, 38.0, 14.0), 0.98),
        OCRTextBox("CS", Rect(746.0, 167.0, 20.0, 14.0), 0.88),
        OCRTextBox("AI", Rect(812.0, 167.0, 18.0, 14.0), 0.88),
        OCRTextBox("ML", Rect(878.0, 167.0, 22.0, 14.0), 0.88),
        OCRTextBox("Eve", Rect(736.0, 201.0, 32.0, 14.0), 0.98),
        OCRTextBox("Frank", Rect(804.0, 201.0, 42.0, 14.0), 0.98),
        OCRTextBox("Group Name CS598 Systems", Rect(734.0, 258.0, 188.0, 16.0), 0.98),
    ]
    assert extract_group_drawer_members(d_rect, sandwiched_boxes)[0] == [
        "Alice",
        "Bob",
        "Carol",
        "Dave",
        "Eve",
        "Frank",
    ]

    trailing_emoji_boxes = [
        OCRTextBox("Chat Info (5)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("Search", Rect(740.0, 54.0, 64.0, 16.0), 0.96),
        OCRTextBox("Alice", Rect(734.0, 128.0, 42.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 128.0, 32.0, 14.0), 0.98),
        OCRTextBox("Carol", Rect(874.0, 128.0, 40.0, 14.0), 0.98),
        OCRTextBox("Dave", Rect(940.0, 128.0, 38.0, 14.0), 0.98),
        OCRTextBox("VIP", Rect(744.0, 158.0, 22.0, 13.0), 0.88),
        OCRTextBox("Group Name", Rect(734.0, 240.0, 80.0, 16.0), 0.99),
    ]
    assert extract_group_drawer_members(d_rect, trailing_emoji_boxes)[0] == [
        "Alice",
        "Bob",
        "Carol",
        "Dave",
    ]

    no_search_small_boxes = [
        OCRTextBox("Chat Info (2)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("A", Rect(746.0, 71.0, 14.0, 14.0), 0.88),
        OCRTextBox("B", Rect(812.0, 71.0, 14.0, 14.0), 0.88),
        OCRTextBox("+", Rect(878.0, 71.0, 16.0, 16.0), 0.92),
        OCRTextBox("Alice", Rect(734.0, 104.0, 42.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 104.0, 32.0, 14.0), 0.98),
        OCRTextBox("Group Name", Rect(734.0, 164.0, 80.0, 16.0), 0.99),
    ]
    assert extract_group_drawer_members(d_rect, no_search_small_boxes)[0] == [
        "Alice",
        "Bob",
    ]

    # 9-person 3-row group (Row 1: 4 captions, Row 2: 1 avatar 'LAB' + 4 captions, Row 3: 1 emoji
    # member avatar 'VIP') + lower-1/3 avatar badges ('CS','AI','ML' at gap=49pt above Row 2 captions)
    nine_person_boxes = [
        OCRTextBox("Chat Info (9)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("Search", Rect(740.0, 54.0, 64.0, 16.0), 0.96),
        OCRTextBox("Alice", Rect(734.0, 129.0, 42.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 129.0, 32.0, 14.0), 0.98),
        OCRTextBox("Carol", Rect(874.0, 129.0, 40.0, 14.0), 0.98),
        OCRTextBox("Dave", Rect(940.0, 129.0, 38.0, 14.0), 0.98),
        OCRTextBox("LAB", Rect(744.0, 168.5, 24.0, 14.0), 0.88),
        OCRTextBox("Eve", Rect(734.0, 203.0, 32.0, 14.0), 0.98),
        OCRTextBox("Frank", Rect(804.0, 203.0, 42.0, 14.0), 0.98),
        OCRTextBox("Grace", Rect(874.0, 203.0, 44.0, 14.0), 0.98),
        OCRTextBox("Heidi", Rect(940.0, 203.0, 40.0, 14.0), 0.98),
        OCRTextBox("VIP", Rect(744.0, 242.0, 24.0, 14.0), 0.88),
        OCRTextBox("Group Name", Rect(734.0, 306.0, 80.0, 16.0), 0.99),
    ]
    assert extract_group_drawer_members(d_rect, nine_person_boxes)[0] == [
        "Alice",
        "Bob",
        "Carol",
        "Dave",
        "Eve",
        "Frank",
        "Grace",
        "Heidi",
    ]

    # Glued 'Q搜索群成员' / missed search bar (`grid_top=48`), wider 78pt row pitch with
    # lower-1/3 avatar badge (`gap=57pt`), and 3-row group where Row 1 is all-emoji!
    missed_search_6p = [
        OCRTextBox("聊天信息(6)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("Q搜索群成员", Rect(740.0, 54.0, 92.0, 16.0), 0.96),
        OCRTextBox("AB", Rect(744.0, 96.5, 20.0, 14.0), 0.88),
        OCRTextBox("Alice", Rect(734.0, 129.0, 42.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 129.0, 32.0, 14.0), 0.98),
        OCRTextBox("Carol", Rect(874.0, 129.0, 40.0, 14.0), 0.98),
        OCRTextBox("Dave", Rect(940.0, 129.0, 38.0, 14.0), 0.98),
        OCRTextBox("VIP", Rect(744.0, 170.5, 24.0, 14.0), 0.88),
        OCRTextBox("Eve", Rect(734.0, 203.0, 32.0, 14.0), 0.98),
        OCRTextBox("Frank", Rect(804.0, 203.0, 42.0, 14.0), 0.98),
        OCRTextBox("群聊名称", Rect(734.0, 268.0, 64.0, 16.0), 0.99),
    ]
    assert extract_group_drawer_members(d_rect, missed_search_6p)[0] == [
        "Alice",
        "Bob",
        "Carol",
        "Dave",
        "Eve",
        "Frank",
    ]
    # Even if the search bar produced zero OCR boxes (`grid_top=48`), 1D DP still selects captions
    assert extract_group_drawer_members(
        d_rect, [b for b in missed_search_6p if "搜索" not in b.text]
    )[0] == ["Alice", "Bob", "Carol", "Dave", "Eve", "Frank"]

    wide_pitch_badge = [
        OCRTextBox("Chat Info (7)", Rect(812.0, 16.0, 92.0, 18.0), 0.99),
        OCRTextBox("Search", Rect(740.0, 54.0, 64.0, 16.0), 0.96),
        OCRTextBox("Alice", Rect(734.0, 129.0, 42.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 129.0, 32.0, 14.0), 0.98),
        OCRTextBox("Carol", Rect(874.0, 129.0, 40.0, 14.0), 0.98),
        OCRTextBox("Dave", Rect(940.0, 129.0, 38.0, 14.0), 0.98),
        OCRTextBox("ML", Rect(744.0, 186.0, 22.0, 14.0), 0.88),
        OCRTextBox("Eve", Rect(734.0, 207.0, 32.0, 14.0), 0.98),
        OCRTextBox("Frank", Rect(804.0, 207.0, 42.0, 14.0), 0.98),
    ]
    assert extract_group_drawer_members(d_rect, wide_pitch_badge)[0] == [
        "Alice",
        "Bob",
        "Carol",
        "Dave",
        "Eve",
        "Frank",
    ]

    first_row_all_emoji_10p = [
        OCRTextBox("Chat Info (10)", Rect(812.0, 16.0, 96.0, 18.0), 0.99),
        OCRTextBox("Search", Rect(740.0, 54.0, 64.0, 16.0), 0.96),
        OCRTextBox("Eve", Rect(734.0, 201.0, 32.0, 14.0), 0.98),
        OCRTextBox("Frank", Rect(804.0, 201.0, 42.0, 14.0), 0.98),
        OCRTextBox("Grace", Rect(874.0, 201.0, 44.0, 14.0), 0.98),
        OCRTextBox("Heidi", Rect(940.0, 201.0, 40.0, 14.0), 0.98),
        OCRTextBox("VIP", Rect(744.0, 240.5, 24.0, 14.0), 0.88),
        OCRTextBox("Ivan", Rect(734.0, 273.5, 36.0, 14.0), 0.98),
        OCRTextBox("Judy", Rect(804.0, 273.5, 38.0, 14.0), 0.98),
    ]
    assert extract_group_drawer_members(d_rect, first_row_all_emoji_10p)[0] == [
        "Eve",
        "Frank",
        "Grace",
        "Heidi",
        "Ivan",
        "Judy",
    ]

    # 4-row group where Row 2 (middle row) is all-emoji (`148pt` jump followed by `74pt` pitch)
    middle_row_all_emoji_15p = [
        OCRTextBox("Chat Info (15)", Rect(812.0, 16.0, 96.0, 18.0), 0.99),
        OCRTextBox("Search", Rect(740.0, 54.0, 64.0, 16.0), 0.96),
        OCRTextBox("Alice", Rect(734.0, 129.0, 42.0, 14.0), 0.98),
        OCRTextBox("Bob", Rect(808.0, 129.0, 32.0, 14.0), 0.98),
        OCRTextBox("VIP", Rect(744.0, 170.0, 24.0, 14.0), 0.88),
        OCRTextBox("Ivan", Rect(734.0, 277.0, 36.0, 14.0), 0.98),
        OCRTextBox("Judy", Rect(804.0, 277.0, 38.0, 14.0), 0.98),
        OCRTextBox("Karl", Rect(734.0, 351.0, 36.0, 14.0), 0.98),
    ]
    assert extract_group_drawer_members(d_rect, middle_row_all_emoji_15p)[0] == [
        "Alice",
        "Bob",
        "Ivan",
        "Judy",
        "Karl",
    ]

    # 2. Contact Profile Card:
    #    - Centered footer buttons ("Send Message", "Audio Call") must NOT enter `tags` or `description`;
    #    - Right-column tag pills named "朋友圈" / "备注" or multi-line Description lines starting with
    #      "电话：..." / "来源：..." / split "From" + "UIUC" at x=104 must NOT trigger left-column sections!
    card_img = Image.new("RGB", (320, 440), (246, 246, 246))
    paint_text_box(card_img, Rect(84.0, 28.0, 100.0, 20.0), (20, 20, 22))
    c_snap = WindowSnapshot(6, "", Rect(400.0, 140.0, 320.0, 440.0), None, card_img)
    tricky_card = [
        OCRTextBox("Bob Chen", Rect(84.0, 28.0, 100.0, 20.0), 0.99),
        OCRTextBox("微信号：bob_c", Rect(84.0, 62.0, 110.0, 14.0), 0.99),
        OCRTextBox("备注", Rect(22.0, 126.0, 36.0, 15.0), 0.99),
        OCRTextBox("Bob (Mentor)", Rect(104.0, 126.0, 92.0, 15.0), 0.99),
        OCRTextBox("标签", Rect(22.0, 158.0, 36.0, 15.0), 0.99),
        OCRTextBox("朋友圈", Rect(104.0, 158.0, 44.0, 15.0), 0.98),
        OCRTextBox("备注", Rect(158.0, 158.0, 34.0, 15.0), 0.98),
        OCRTextBox("描述", Rect(22.0, 192.0, 36.0, 15.0), 0.99),
        OCRTextBox("From", Rect(104.0, 192.0, 34.0, 15.0), 0.98),
        OCRTextBox("UIUC lab", Rect(144.0, 192.0, 60.0, 15.0), 0.98),
        OCRTextBox("来源：ICML 认识", Rect(104.0, 212.0, 110.0, 15.0), 0.98),
        OCRTextBox("发消息", Rect(128.0, 246.0, 56.0, 18.0), 0.99),
        OCRTextBox("语音聊天", Rect(120.0, 278.0, 68.0, 18.0), 0.99),
    ]
    parsed_tricky = parse_contact_profile_card(c_snap, tricky_card, "Bob (Mentor)")
    assert parsed_tricky["remark"] == "Bob (Mentor)"
    assert parsed_tricky["tags"] == ["朋友圈", "备注"]
    assert parsed_tricky["description"] == "From UIUC lab\n来源：ICML 认识"
    assert parsed_tricky["source"] is None

    # Empty tags followed directly by centered Send Message button -> tags == []
    empty_tag_card = [
        OCRTextBox("Bob Chen", Rect(84.0, 28.0, 100.0, 20.0), 0.99),
        OCRTextBox("Weixin ID: bob_c", Rect(84.0, 62.0, 120.0, 14.0), 0.99),
        OCRTextBox("Tags", Rect(22.0, 158.0, 40.0, 15.0), 0.99),
        OCRTextBox("Send Message", Rect(110.0, 220.0, 100.0, 18.0), 0.99),
        OCRTextBox("Audio Call", Rect(118.0, 252.0, 84.0, 18.0), 0.99),
    ]
    assert parse_contact_profile_card(c_snap, empty_tag_card, "Bob Chen")["tags"] == []

    # 3. Pre-opened embedded group drawer (causing layout.chat_header=None) + two-column
    #    `Group Notice  Not Set >` + tight two-column `Group Name` (`gap=10pt`) + 3-frame notice
    #    where middle frame has no section headers + non-sticky scrolled-off top header!
    win_w, win_h = 1000, 520
    open_img = Image.new("RGB", (win_w, win_h), (30, 30, 31))
    do = ImageDraw.Draw(open_img)
    do.rectangle((0, 0, 60, win_h - 1), fill=(46, 46, 48))
    do.line((60, 0, 60, win_h - 1), fill=(22, 22, 24))
    do.rectangle((61, 0, 280, win_h - 1), fill=(37, 37, 39))
    do.line((280, 0, 280, win_h - 1), fill=(22, 22, 24))
    # Embedded drawer at x=716..1000 occluding right end of header divider -> chat_header is None!
    do.rectangle((716, 0, 999, win_h - 1), fill=(42, 42, 44))
    do.line((716, 0, 716, win_h - 1), fill=(58, 58, 60))
    hdr_title_box = Rect(296.0, 17.0, 120.0, 17.0)
    paint_text_box(open_img, hdr_title_box, (228, 228, 232))
    open_snap = make_snapshot(open_img)

    open_layout = wx_ax.detect_main_window_layout(open_img)
    assert open_layout.chat_header is None

    two_col_boxes = [
        OCRTextBox("Chat Info (12)", Rect(812.0, 16.0, 96.0, 18.0), 0.99),
        OCRTextBox("Alice", Rect(734.0, 110.0, 42.0, 14.0), 0.98),
        # Tight 10pt gap two-column Group Name + right-column Group Notice "Not Set >"
        OCRTextBox("Group Name", Rect(732.0, 180.0, 74.0, 16.0), 0.99),
        OCRTextBox("CS598 Systems", Rect(816.0, 180.0, 110.0, 16.0), 0.98),
        OCRTextBox("Group Notice", Rect(732.0, 220.0, 82.0, 16.0), 0.99),
        OCRTextBox("Not Set", Rect(912.0, 220.0, 52.0, 16.0), 0.97),
        OCRTextBox(">", Rect(972.0, 220.0, 10.0, 16.0), 0.90),
        OCRTextBox("Remark", Rect(732.0, 260.0, 52.0, 16.0), 0.99),
        # Simulate 2x Vision 0.8pt upward y-jitter on right-column value (y=259.2 < 260.0)
        OCRTextBox("Local Alias", Rect(840.0, 259.2, 86.0, 16.0), 0.98),
        OCRTextBox("My Alias in Group", Rect(732.0, 320.0, 112.0, 16.0), 0.99),
        OCRTextBox("Banghao UIUC", Rect(854.0, 320.0, 96.0, 16.0), 0.98),
        OCRTextBox("Mute Notifications", Rect(732.0, 366.0, 122.0, 16.0), 0.99),
        OCRTextBox("Pin to Top", Rect(732.0, 406.0, 76.0, 16.0), 0.99),
        OCRTextBox("Display Members' Nicknames", Rect(732.0, 446.0, 178.0, 16.0), 0.99),
    ]
    _draw_switch(do, 944, 374, on=False, dark=True)
    _draw_switch(do, 944, 414, on=True, dark=True)
    _draw_switch(do, 944, 454, on=True, dark=True)

    monkeypatch.setattr(gci, "activate_wechat", lambda: 555)
    monkeypatch.setattr(
        gci,
        "get_or_capture_main_window",
        lambda **_kw: (555, open_snap, open_layout),
    )
    monkeypatch.setattr(
        gci,
        "extract_chat_title_and_count_from_header",
        lambda _s, _h: ("CS598 Systems", 12),
    )
    monkeypatch.setattr(
        gci,
        "_capture_open_drawer",
        lambda *_a, **_kw: (open_snap, Rect(716.0, 0.0, 284.0, 520.0), two_col_boxes, False),
    )
    monkeypatch.setattr(gci, "_close_drawer_and_overlays", lambda *_a, **_kw: None)
    monkeypatch.setattr(gci.time, "sleep", lambda _s: None)

    res_preopened = get_chat_info_for_open_chat(None)
    assert res_preopened["ok"] is True
    assert res_preopened["chat_name"] == "CS598 Systems"
    assert res_preopened["members"] == ["Alice"]
    assert res_preopened["group_name"] == "CS598 Systems"
    assert res_preopened["group_notice"] is None  # NOT 'Not Set\nLocal Alias'!
    assert res_preopened["group_remark"] == "Local Alias"
    assert res_preopened["my_alias_in_group"] == "Banghao UIUC"
    assert res_preopened["display_member_names"] is True

    # 4. Simplified light-mode official/service drawer with Mute Notifications at y=70 (no avatar),
    #    a 3rd unknown row at y=144, and standalone '>' chevrons must STILL return False!
    svc_img = Image.new("RGB", (1000, 600), (242, 242, 244))
    dsvc = ImageDraw.Draw(svc_img)
    dsvc.rounded_rectangle((730, 56, 986, 176), radius=8, fill=(255, 255, 255))
    svc_boxes = [
        OCRTextBox("Chat Info", Rect(824.0, 16.0, 72.0, 18.0), 0.99),
        OCRTextBox("Mute Notifications", Rect(744.0, 72.0, 126.0, 16.0), 0.99),
        OCRTextBox("Pin to Top", Rect(744.0, 108.0, 78.0, 16.0), 0.99),
        OCRTextBox("接收文章推送", Rect(744.0, 144.0, 96.0, 16.0), 0.98),
        OCRTextBox(">", Rect(968.0, 144.0, 10.0, 16.0), 0.90),
    ]
    assert (
        gci._drawer_has_contact_member_slot(
            svc_img, Rect(716.0, 0.0, 284.0, 600.0), svc_boxes
        )
        is False
    )
