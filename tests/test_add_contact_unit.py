from __future__ import annotations

from PIL import Image, ImageDraw

from wechat_mcp.add_contact_by_wechat_id_utils import (
    _matches_search_id_entry,
    add_contact_by_wechat_id,
    compute_friend_request_field_points,
    inspect_row_control_state,
)
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def test_matches_search_id_entry_matches_weixin_id_card() -> None:
    assert _matches_search_id_entry("Search Weixin ID:wew123")
    assert _matches_search_id_entry("Search Weixin ID:zzznonexistent98...")
    assert _matches_search_id_entry("Search mobile/QQ ID:13800138000")
    assert _matches_search_id_entry("网络查找微信号：wew123")
    assert _matches_search_id_entry("网络查找微信号:wew123")
    assert _matches_search_id_entry("网络查找手机/QQ号：13800138000")
    assert _matches_search_id_entry("网络查找手机号：13800138000")
    assert _matches_search_id_entry("网络查找QQ号：12345678")
    assert _matches_search_id_entry("搜索手机号：13800138000")
    assert _matches_search_id_entry("网络查找WeChat ID：abc_123")
    assert not _matches_search_id_entry("Internet search results")
    assert not _matches_search_id_entry("网络查找")
    assert not _matches_search_id_entry("Weixin Official Account")


def test_inspect_row_control_state_detects_left_checkbox_and_right_toggle() -> None:
    # 1. Left checkbox: unchecked gray vs checked WeChat green
    img_left_off = Image.new("RGB", (360, 560), (38, 38, 40))
    d1 = ImageDraw.Draw(img_left_off)
    d1.rectangle((28, 362, 44, 378), outline=(120, 120, 125), width=2)
    label_left = Rect(54.0, 363.0, 102.0, 14.0)

    pt_off, checked_off = inspect_row_control_state(img_left_off, label_left)
    assert checked_off is False
    assert 26.0 <= pt_off[0] <= 46.0

    img_left_on = img_left_off.copy()
    d2 = ImageDraw.Draw(img_left_on)
    d2.rectangle((28, 362, 44, 378), fill=(7, 193, 96))
    pt_on, checked_on = inspect_row_control_state(img_left_on, label_left)
    assert checked_on is True
    assert 26.0 <= pt_on[0] <= 46.0

    # 2. Right toggle switch: OFF gray pill vs ON green pill
    img_right_off = Image.new("RGB", (360, 560), (38, 38, 40))
    d3 = ImageDraw.Draw(img_right_off)
    d3.rectangle((298, 400, 336, 420), fill=(75, 75, 78))
    label_right = Rect(28.0, 403.0, 110.0, 14.0)

    pt_r_off, checked_r_off = inspect_row_control_state(img_right_off, label_right)
    assert checked_r_off is False
    assert 298.0 <= pt_r_off[0] <= 336.0

    img_right_on = Image.new("RGB", (360, 560), (38, 38, 40))
    d4 = ImageDraw.Draw(img_right_on)
    d4.rectangle((298, 400, 336, 420), fill=(7, 193, 96))
    pt_r_on, checked_r_on = inspect_row_control_state(img_right_on, label_right)
    assert checked_r_on is True
    assert 298.0 <= pt_r_on[0] <= 336.0


def test_compute_friend_request_field_points_anchors_on_labels_and_defaults() -> None:
    bounds = Rect(100.0, 100.0, 360.0, 560.0)
    boxes = [
        OCRTextBox("Send Friend Request", Rect(112.0, 14.0, 136.0, 14.0), 0.99),
        OCRTextBox("Send Friend Request", Rect(28.0, 52.0, 132.0, 13.0), 0.98),
        OCRTextBox("I'm Alice", Rect(36.0, 80.0, 72.0, 15.0), 0.99),
        OCRTextBox("Alias", Rect(28.0, 148.0, 38.0, 13.0), 0.99),
        OCRTextBox("Bob Smith", Rect(36.0, 174.0, 82.0, 15.0), 0.98),
        OCRTextBox("Tags", Rect(28.0, 224.0, 34.0, 13.0), 0.98),
        OCRTextBox("Privacy", Rect(28.0, 296.0, 52.0, 13.0), 0.99),
    ]
    msg_pt, remark_pt = compute_friend_request_field_points(bounds, boxes)
    assert 72.0 <= msg_pt[1] <= 105.0
    assert remark_pt is not None
    assert 168.0 <= remark_pt[1] <= 198.0


def test_add_contact_full_mocked_flow_configures_fields_toggles_and_clicks_ok(
    monkeypatch,
) -> None:
    import wechat_mcp.add_contact_by_wechat_id_utils as mod

    clicks: list[tuple[float, float]] = []
    pastes: list[tuple[str, bool]] = []
    hide_my_checked = False
    add_open = True  # Stale Add Contacts open before call must be cleaned up first!
    req_open = False
    stale_cleaned_before_search = False

    add_bounds = Rect(500.0, 200.0, 360.0, 560.0)
    req_bounds = Rect(520.0, 210.0, 360.0, 560.0)

    monkeypatch.setattr(mod, "activate_wechat", lambda: 2399)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    def fake_search(_q):
        nonlocal stale_cleaned_before_search
        stale_cleaned_before_search = not add_open and not req_open

    def fake_click_more():
        nonlocal add_open
        add_open = True
        return True

    def fake_find_win(_pid: int, title: str):
        if title == "Add Contacts" and add_open:
            return {"window_id": 10, "title": "Add Contacts", "bounds": add_bounds}
        if title == "Send Friend Request" and req_open:
            return {
                "window_id": 11,
                "title": "Send Friend Request",
                "bounds": req_bounds,
            }
        return None

    def fake_send_key(keycode: int, _flags: int):
        nonlocal add_open, req_open
        if keycode == 13:  # Cmd+W closes focused dialog
            if req_open:
                req_open = False
            elif add_open:
                add_open = False

    def fake_capture(win):
        img = Image.new("RGB", (360, 560), (25, 25, 25))
        if win["title"] == "Send Friend Request":
            draw = ImageDraw.Draw(img)
            # Rounded inset card container (44, 44, 46) inside (25, 25, 25) outer dialog
            draw.rectangle((20, 310, 340, 460), fill=(44, 44, 46))
            color = (7, 193, 96) if hide_my_checked else (75, 75, 78)
            draw.rectangle((298, 388, 332, 408), fill=color)
            draw.rectangle((298, 428, 332, 448), fill=(75, 75, 78))
        return WindowSnapshot(
            window_id=win["window_id"],
            title=win["title"],
            bounds=win["bounds"],
            cg_image=None,
            image_1x=img,
        )

    def fake_ocr(snap: WindowSnapshot):
        if snap.title == "Add Contacts":
            return [
                OCRTextBox("Add Contacts", Rect(134.0, 14.0, 93.0, 13.0), 0.99),
                OCRTextBox("Add to Contacts", Rect(125.0, 270.0, 109.0, 13.0), 0.99),
            ]
        return [
            OCRTextBox("Send Friend Request", Rect(112.0, 14.0, 136.0, 14.0), 0.99),
            OCRTextBox("Send Friend Request", Rect(28.0, 52.0, 132.0, 13.0), 0.98),
            OCRTextBox("I'm TestUser", Rect(36.0, 80.0, 90.0, 15.0), 0.99),
            OCRTextBox("Alias", Rect(28.0, 148.0, 38.0, 13.0), 0.99),
            OCRTextBox("DefaultNick", Rect(36.0, 174.0, 84.0, 15.0), 0.98),
            OCRTextBox("Privacy", Rect(28.0, 286.0, 52.0, 13.0), 0.99),
            OCRTextBox(
                "Chats, Moments, WeRun, etc.", Rect(36.0, 322.0, 210.0, 14.0), 0.99
            ),
            OCRTextBox("Chats Only", Rect(36.0, 354.0, 82.0, 14.0), 0.99),
            OCRTextBox("Hide My Posts", Rect(36.0, 391.0, 102.0, 14.0), 0.99),
            OCRTextBox("Hide Their Posts", Rect(36.0, 431.0, 114.0, 14.0), 0.99),
            OCRTextBox("Cancel", Rect(92.0, 508.0, 54.0, 15.0), 0.99),
            OCRTextBox("OK", Rect(226.0, 508.0, 28.0, 15.0), 0.99),
        ]

    def fake_click(sx: float, sy: float):
        nonlocal hide_my_checked, req_open
        clicks.append((sx, sy))
        # Clicking 'Add to Contacts' opens Send Friend Request
        if add_open and not req_open and abs(sy - (add_bounds.y + 276.5)) <= 12.0:
            req_open = True
            return
        # Clicking Hide My Posts switch toggles state
        if req_open and abs(sy - (req_bounds.y + 398.0)) <= 12.0:
            hide_my_checked = not hide_my_checked
            return
        # Clicking OK dismisses Send Friend Request
        if req_open and abs(sx - (req_bounds.x + 240.0)) <= 12.0 and abs(sy - (req_bounds.y + 515.5)) <= 12.0:
            req_open = False

    monkeypatch.setattr(mod, "focus_and_type_search", fake_search)
    monkeypatch.setattr(mod, "_click_search_weixin_id_card", fake_click_more)
    monkeypatch.setattr(mod, "find_wechat_window_by_title", fake_find_win)
    monkeypatch.setattr(mod, "send_key_with_modifiers", fake_send_key)
    monkeypatch.setattr(mod, "capture_window", fake_capture)
    monkeypatch.setattr(mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(mod, "click_screen_point", fake_click)
    monkeypatch.setattr(
        mod, "paste_text", lambda txt, select_all=False: pastes.append((txt, select_all))
    )

    res = add_contact_by_wechat_id(
        "wew123",
        friending_msg="Hello from MCP",
        remark="Friend Wew",
        privacy="all",
        hide_my_posts=True,
        hide_their_posts=False,
    )
    assert "error" not in res
    assert stale_cleaned_before_search is True
    assert add_open is False
    assert req_open is False
    assert res == {
        "ok": True,
        "status": "request_sent",
        "wechat_id": "wew123",
        "friending_msg": "Hello from MCP",
        "remark": "Friend Wew",
        "privacy": "all",
        "hide_my_posts": True,
        "hide_their_posts": False,
    }
    assert pastes == [("Hello from MCP", True), ("Friend Wew", True)]
    assert hide_my_checked is True

    bad_privacy = add_contact_by_wechat_id("wew123", privacy="public")
    assert bad_privacy["ok"] is False
    assert bad_privacy["error_code"] == "invalid_argument"


def test_inset_rounded_card_controls_and_empty_alias_above_add_tags() -> None:
    # Dark mode inset card (#2C2C2E inside #191919) with left checkbox must target left box, not right blank card
    img = Image.new("RGB", (360, 560), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    draw.rectangle((20, 310, 340, 450), fill=(44, 44, 46))
    draw.rectangle((28, 353, 44, 369), outline=(130, 130, 135), width=2)
    pt_left, checked_left = inspect_row_control_state(
        img, Rect(52.0, 354.0, 82.0, 14.0)
    )
    assert checked_left is False
    assert 28.0 <= pt_left[0] <= 44.0

    # Unselected checkmark-style privacy row with no icon on either side falls back to label center
    pt_plain, checked_plain = inspect_row_control_state(
        img, Rect(36.0, 322.0, 180.0, 14.0)
    )
    assert checked_plain is False
    assert pt_plain == Rect(36.0, 322.0, 180.0, 14.0).center

    # Thin right green checkmark (1-2px stroke) detected as checked right control
    draw.line((316, 329, 321, 334), fill=(7, 193, 96), width=2)
    draw.line((321, 334, 330, 323), fill=(7, 193, 96), width=2)
    pt_chk, checked_chk = inspect_row_control_state(
        img, Rect(36.0, 322.0, 180.0, 14.0)
    )
    assert checked_chk is True
    assert 314.0 <= pt_chk[0] <= 332.0

    # Empty Alias input above 'Add Tags' (y=220) and 'Privacy' (y=292) must stay inside Alias box
    bounds = Rect(0.0, 0.0, 360.0, 560.0)
    boxes = [
        OCRTextBox("Send Friend Request", Rect(28.0, 52.0, 132.0, 13.0), 0.99),
        OCRTextBox("Alias", Rect(28.0, 147.0, 38.0, 13.0), 0.99),
        OCRTextBox("Add Tags", Rect(28.0, 220.0, 62.0, 13.0), 0.98),
        OCRTextBox("Tag placeholder", Rect(36.0, 246.0, 110.0, 14.0), 0.95),
        OCRTextBox("Privacy", Rect(28.0, 292.0, 52.0, 13.0), 0.99),
    ]
    _, remark_pt = compute_friend_request_field_points(bounds, boxes)
    assert remark_pt is not None
    assert 168.0 <= remark_pt[1] <= 200.0

    # Tall 24pt green toggle switch with compact 11pt OCR glyph box near card top must still detect ON & switch x
    img_tall_sw = Image.new("RGB", (360, 560), (25, 25, 25))
    d_sw = ImageDraw.Draw(img_tall_sw)
    d_sw.rectangle((20, 319, 340, 460), fill=(44, 44, 46))
    d_sw.rectangle((292, 316 + 2, 328, 316 + 26), fill=(7, 193, 96))
    pt_sw, chk_sw = inspect_row_control_state(
        img_tall_sw, Rect(36.0, 324.0, 120.0, 11.0)
    )
    assert chk_sw is True
    assert 292.0 <= pt_sw[0] <= 328.0

    # Prefilled nickname starting with 'Tag...' ('Taguchi') must not be confused with 'Tags' section
    boxes_taguchi = [
        OCRTextBox("Send Friend Request", Rect(28.0, 52.0, 132.0, 13.0), 0.99),
        OCRTextBox("Alias", Rect(28.0, 148.0, 38.0, 13.0), 0.99),
        OCRTextBox("Taguchi", Rect(36.0, 174.0, 62.0, 15.0), 0.99),
        OCRTextBox("Tags", Rect(28.0, 224.0, 34.0, 13.0), 0.98),
    ]
    _, remark_taguchi = compute_friend_request_field_points(bounds, boxes_taguchi)
    assert remark_taguchi == Rect(36.0, 174.0, 62.0, 15.0).center


def test_add_contact_chinese_ui_and_light_mode_flow(monkeypatch) -> None:
    import wechat_mcp.add_contact_by_wechat_id_utils as mod

    pastes: list[tuple[str, bool]] = []
    hide_their_checked = False
    add_open = False
    req_open = False

    add_bounds = Rect(500.0, 200.0, 360.0, 560.0)
    req_bounds = Rect(520.0, 210.0, 360.0, 560.0)

    monkeypatch.setattr(mod, "activate_wechat", lambda: 2399)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "focus_and_type_search", lambda _q: None)
    monkeypatch.setattr(mod, "send_key_with_modifiers", lambda _k, _f: None)

    def fake_click_id_card():
        nonlocal add_open
        add_open = True
        return True

    def fake_find_win(_pid: int, title: str):
        if title == "添加朋友" and add_open:
            return {"window_id": 20, "title": "添加朋友", "bounds": add_bounds}
        if title == "申请添加朋友" and req_open:
            return {"window_id": 21, "title": "申请添加朋友", "bounds": req_bounds}
        return None

    def fake_capture(win):
        # Light Mode dialog (#EDEDED outer background, #FFFFFF rounded card)
        img = Image.new("RGB", (360, 560), (237, 237, 237))
        if win["title"] == "申请添加朋友":
            draw = ImageDraw.Draw(img)
            draw.rectangle((20, 310, 340, 460), fill=(255, 255, 255))
            # Green checkmark on '聊天、朋友圈、微信运动等'
            draw.line((316, 329, 321, 334), fill=(7, 193, 96), width=2)
            draw.line((321, 334, 330, 323), fill=(7, 193, 96), width=2)
            # Light Mode OFF gray switch track (229, 229, 229) vs ON green switch
            draw.rectangle((298, 388, 332, 408), fill=(229, 229, 229))
            sw_col = (7, 193, 96) if hide_their_checked else (229, 229, 229)
            draw.rectangle((298, 428, 332, 448), fill=sw_col)
        return WindowSnapshot(
            window_id=win["window_id"],
            title=win["title"],
            bounds=win["bounds"],
            cg_image=None,
            image_1x=img,
        )

    def fake_ocr(snap: WindowSnapshot):
        if snap.title == "添加朋友":
            return [
                OCRTextBox("添加朋友", Rect(148.0, 14.0, 64.0, 14.0), 0.99),
                OCRTextBox("添加到通讯录", Rect(132.0, 270.0, 96.0, 14.0), 0.99),
            ]
        return [
            OCRTextBox("申请添加朋友", Rect(132.0, 14.0, 96.0, 14.0), 0.99),
            OCRTextBox("发送添加朋友申请", Rect(28.0, 52.0, 112.0, 13.0), 0.99),
            OCRTextBox("我是王小明", Rect(36.0, 80.0, 82.0, 15.0), 0.99),
            OCRTextBox("设置备注和标签", Rect(28.0, 148.0, 98.0, 13.0), 0.99),
            OCRTextBox("李雷", Rect(36.0, 174.0, 42.0, 15.0), 0.99),
            OCRTextBox("设置朋友权限", Rect(28.0, 286.0, 86.0, 13.0), 0.99),
            OCRTextBox("聊天、朋友圈、微信运动等", Rect(36.0, 322.0, 176.0, 14.0), 0.99),
            OCRTextBox("仅聊天", Rect(36.0, 354.0, 48.0, 14.0), 0.99),
            OCRTextBox("不让他（她）看", Rect(36.0, 391.0, 98.0, 14.0), 0.99),
            OCRTextBox("不看他（她）", Rect(36.0, 431.0, 86.0, 14.0), 0.99),
            OCRTextBox("取消", Rect(96.0, 508.0, 34.0, 15.0), 0.99),
            OCRTextBox("确定", Rect(226.0, 508.0, 34.0, 15.0), 0.99),
        ]

    def fake_click(sx: float, sy: float):
        nonlocal req_open, hide_their_checked, add_open
        if add_open and not req_open and abs(sy - (add_bounds.y + 277.0)) <= 12.0:
            req_open = True
            return
        if req_open and abs(sy - (req_bounds.y + 438.0)) <= 12.0:
            hide_their_checked = not hide_their_checked
            return
        if req_open and abs(sx - (req_bounds.x + 243.0)) <= 14.0 and abs(sy - (req_bounds.y + 515.5)) <= 12.0:
            req_open = False
            add_open = False

    monkeypatch.setattr(mod, "_click_search_weixin_id_card", fake_click_id_card)
    monkeypatch.setattr(mod, "find_wechat_window_by_title", fake_find_win)
    monkeypatch.setattr(mod, "capture_window", fake_capture)
    monkeypatch.setattr(mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(mod, "click_screen_point", fake_click)
    monkeypatch.setattr(
        mod, "paste_text", lambda txt, select_all=False: pastes.append((txt, select_all))
    )

    res = add_contact_by_wechat_id(
        "wxid_zh_test",
        friending_msg="你好，我是王小明",
        remark="李雷（同事）",
        privacy="all",
        hide_my_posts=False,
        hide_their_posts=True,
    )
    assert res == {
        "ok": True,
        "status": "request_sent",
        "wechat_id": "wxid_zh_test",
        "friending_msg": "你好，我是王小明",
        "remark": "李雷（同事）",
        "privacy": "all",
        "hide_my_posts": False,
        "hide_their_posts": True,
    }
    assert pastes == [("你好，我是王小明", True), ("李雷（同事）", True)]
    assert hide_their_checked is True


def test_add_contact_default_options_capture_and_ocr_friend_request_once(
    monkeypatch,
) -> None:
    import wechat_mcp.add_contact_by_wechat_id_utils as mod

    add_open = False
    req_open = False
    req_captures = 0
    req_ocrs = 0
    add_bounds = Rect(500.0, 200.0, 360.0, 560.0)
    req_bounds = Rect(520.0, 210.0, 360.0, 560.0)

    monkeypatch.setattr(mod, "activate_wechat", lambda: 2399)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "focus_and_type_search", lambda _q: None)
    monkeypatch.setattr(mod, "send_key_with_modifiers", lambda _k, _f: None)
    monkeypatch.setattr(mod, "paste_text", lambda _txt, select_all=False: None)

    def fake_click_id_card() -> bool:
        nonlocal add_open
        add_open = True
        return True

    def fake_find_win(_pid: int, title: str):
        if title == "Add Contacts" and add_open:
            return {"window_id": 30, "title": "Add Contacts", "bounds": add_bounds}
        if title == "Send Friend Request" and req_open:
            return {
                "window_id": 31,
                "title": "Send Friend Request",
                "bounds": req_bounds,
            }
        return None

    def fake_capture(win):
        nonlocal req_captures
        img = Image.new("RGB", (360, 560), (25, 25, 25))
        if win["title"] == "Send Friend Request":
            req_captures += 1
            draw = ImageDraw.Draw(img)
            draw.rectangle((20, 310, 340, 460), fill=(44, 44, 46))
            # Default WeChat state: 'Chats, Moments, WeRun, etc.' already checked, both switches OFF
            draw.line((316, 329, 321, 334), fill=(7, 193, 96), width=2)
            draw.line((321, 334, 330, 323), fill=(7, 193, 96), width=2)
            draw.rectangle((298, 388, 332, 408), fill=(75, 75, 78))
            draw.rectangle((298, 428, 332, 448), fill=(75, 75, 78))
        return WindowSnapshot(
            window_id=win["window_id"],
            title=win["title"],
            bounds=win["bounds"],
            cg_image=None,
            image_1x=img,
        )

    def fake_ocr(snap: WindowSnapshot):
        nonlocal req_ocrs
        if snap.title == "Add Contacts":
            return [
                OCRTextBox("Add Contacts", Rect(134.0, 14.0, 93.0, 13.0), 0.99),
                OCRTextBox("Add to Contacts", Rect(125.0, 270.0, 109.0, 13.0), 0.99),
            ]
        req_ocrs += 1
        return [
            OCRTextBox("Send Friend Request", Rect(112.0, 14.0, 136.0, 14.0), 0.99),
            OCRTextBox("Send Friend Request", Rect(28.0, 52.0, 132.0, 13.0), 0.98),
            OCRTextBox("I'm TestUser", Rect(36.0, 80.0, 90.0, 15.0), 0.99),
            OCRTextBox("Alias", Rect(28.0, 148.0, 38.0, 13.0), 0.99),
            OCRTextBox("DefaultNick", Rect(36.0, 174.0, 84.0, 15.0), 0.98),
            OCRTextBox("Privacy", Rect(28.0, 286.0, 52.0, 13.0), 0.99),
            OCRTextBox(
                "Chats, Moments, WeRun, etc.", Rect(36.0, 322.0, 210.0, 14.0), 0.99
            ),
            OCRTextBox("Chats Only", Rect(36.0, 354.0, 82.0, 14.0), 0.99),
            OCRTextBox("Hide My Posts", Rect(36.0, 391.0, 102.0, 14.0), 0.99),
            OCRTextBox("Hide Their Posts", Rect(36.0, 431.0, 114.0, 14.0), 0.99),
            OCRTextBox("Cancel", Rect(92.0, 508.0, 54.0, 15.0), 0.99),
            OCRTextBox("OK", Rect(226.0, 508.0, 28.0, 15.0), 0.99),
        ]

    def fake_click(sx: float, sy: float):
        nonlocal req_open, add_open
        if add_open and not req_open and abs(sy - (add_bounds.y + 276.5)) <= 12.0:
            req_open = True
            return
        if (
            req_open
            and abs(sx - (req_bounds.x + 240.0)) <= 12.0
            and abs(sy - (req_bounds.y + 515.5)) <= 12.0
        ):
            req_open = False
            add_open = False

    monkeypatch.setattr(mod, "_click_search_weixin_id_card", fake_click_id_card)
    monkeypatch.setattr(mod, "find_wechat_window_by_title", fake_find_win)
    monkeypatch.setattr(mod, "capture_window", fake_capture)
    monkeypatch.setattr(mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(mod, "click_screen_point", fake_click)

    res = add_contact_by_wechat_id(
        "wxid_defaults",
        friending_msg="Hi there",
        remark="Colleague",
    )
    assert res["ok"] is True
    assert res["status"] == "request_sent"
    assert req_captures == 1
    assert req_ocrs == 1


def test_add_contact_preserves_search_entry_not_found_on_short_no_results_and_missing_popup(
    monkeypatch,
) -> None:
    import pytest
    import wechat_mcp.add_contact_by_wechat_id_utils as mod
    import wechat_mcp.wechat_accessibility as wx_ax
    from wechat_mcp.wechat_errors import WeChatOperationError

    monkeypatch.setattr(mod, "activate_wechat", lambda: 2399)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "focus_and_type_search", lambda _q: None)
    monkeypatch.setattr(mod, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(mod, "find_wechat_window_by_title", lambda *_a: None)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_: 2399)
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": Rect(0.0, 0.0, 900.0, 700.0)},
    )

    # 1. <85pt "No results found" short popup -> search_entry_not_found
    short_popup = {"window_id": 71, "bounds": Rect(60.0, 52.0, 340.0, 64.0)}
    short_img = Image.new("RGB", (340, 64), (42, 42, 44))
    monkeypatch.setattr(
        wx_ax._wx_vis,
        "find_search_popup_window",
        lambda _p, _b, min_height=85.0: short_popup if min_height <= 70.0 else None,
    )
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda w: WindowSnapshot(w["window_id"], "", w["bounds"], None, short_img),
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_a, **_kw: [OCRTextBox("No results found", Rect(80.0, 20.0, 140.0, 16.0), 0.99)],
    )
    res_short = add_contact_by_wechat_id("wxid_no_such_id")
    assert res_short["ok"] is False
    assert res_short["error_code"] == "search_entry_not_found"

    # 2. Missing >=40pt popup while still focused (plain RuntimeError) -> search_entry_not_found
    monkeypatch.setattr(wx_ax._wx_vis, "find_search_popup_window", lambda *_a, **_kw: None)
    res_missing = add_contact_by_wechat_id("wxid_no_popup")
    assert res_missing["ok"] is False
    assert res_missing["error_code"] == "search_entry_not_found"

    # 3. Focus loss (WeChatOperationError("search_interrupted")) surfaces search_interrupted, not search_entry_not_found
    monkeypatch.setattr(
        mod,
        "get_search_list",
        lambda: (_ for _ in ()).throw(
            WeChatOperationError("search_interrupted", "lost focus")
        ),
    )
    res_focus = add_contact_by_wechat_id("wxid_interrupted")
    assert res_focus["ok"] is False
    assert res_focus["error_code"] == "search_interrupted"




