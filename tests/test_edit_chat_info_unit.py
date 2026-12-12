from __future__ import annotations

from PIL import Image, ImageDraw
import pytest

import wechat_mcp.edit_chat_info_utils as eci
from wechat_mcp.edit_chat_info_utils import (
    ChatInfoEditError,
    classify_drawer_chat_type,
    contains_forbidden_group_name_prompt,
    detect_embedded_drawer_rect,
    locate_drawer_field_value_target,
    locate_drawer_first_member_avatar,
    normalize_optional_edit_value,
)
from wechat_mcp.wechat_accessibility import (
    SearchEntry,
    ScreenTarget,
    _find_exact_match_in_entries,
    locate_chat_header_more_button,
)
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def test_locate_chat_header_more_button_dark_light_and_narrow() -> None:
    for dark in (True, False):
        for w in (500, 1045):
            bg = (30, 30, 31) if dark else (247, 247, 247)
            fg = (195, 195, 198) if dark else (65, 65, 68)
            img = Image.new("RGB", (w, 444), bg)
            d = ImageDraw.Draw(img)
            hdr = Rect(136.0 if w == 500 else 300.0, 0.0, float(w - (136 if w == 500 else 300)), 52.0)
            # Draw three '...' dots near right edge (w - 28 .. w - 16, y = 25..27)
            for dx in (w - 28, w - 22, w - 16):
                d.rectangle((dx, 25, dx + 2, 27), fill=fg)
            cx, cy = locate_chat_header_more_button(img, hdr)
            assert abs(cx - (w - 21)) <= 4.0
            assert abs(cy - 26.0) <= 3.0


def test_drawer_classification_avatar_and_group_name_safety_guardrails() -> None:
    # 1. Input normalization: None vs "" vs whitespace-only
    assert normalize_optional_edit_value(None, "remark") is None
    assert normalize_optional_edit_value("", "remark") == ""
    assert normalize_optional_edit_value("  Lab Friend  ", "remark") == "Lab Friend"
    with pytest.raises(ChatInfoEditError) as ws_err:
        normalize_optional_edit_value("   ", "remark")
    assert ws_err.value.error_code == "invalid_argument"

    # 2. Embedded drawer detection & type classification
    img = Image.new("RGB", (1045, 800), (30, 30, 31))
    d = ImageDraw.Draw(img)
    d.rectangle((760, 0, 1044, 799), fill=(42, 42, 44))
    d.line((760, 0, 760, 799), fill=(58, 58, 60))

    group_boxes = [
        OCRTextBox("聊天信息", Rect(860.0, 16.0, 64.0, 18.0), 0.99),
        OCRTextBox("群聊名称", Rect(780.0, 210.0, 64.0, 16.0), 0.99),
        OCRTextBox("598-FinalProj", Rect(780.0, 232.0, 110.0, 16.0), 0.98),
        OCRTextBox("群公告", Rect(780.0, 270.0, 48.0, 16.0), 0.99),
        OCRTextBox("备注", Rect(780.0, 330.0, 36.0, 16.0), 0.99),
        OCRTextBox("群聊的备注仅自己可见", Rect(780.0, 352.0, 150.0, 16.0), 0.95),
        OCRTextBox("我在本群的昵称", Rect(780.0, 396.0, 110.0, 16.0), 0.99),
        OCRTextBox("Bang", Rect(780.0, 418.0, 44.0, 16.0), 0.98),
    ]
    d_rect = detect_embedded_drawer_rect(img, Rect(0.0, 0.0, 1045.0, 800.0), group_boxes)
    assert d_rect is not None and abs(d_rect.x - 760.0) <= 3.0
    assert classify_drawer_chat_type(group_boxes) == "group"

    # Group Remark target must maintain >= 22pt distance from Group Name & Group Notice
    r_target = locate_drawer_field_value_target(
        group_boxes,
        d_rect,
        eci._GROUP_REMARK_LABELS,
        eci._GROUP_REMARK_PLACEHOLDERS,
        forbid_group_fields=True,
    )
    assert r_target is not None
    (rx, ry), _, r_cur = r_target
    assert r_cur == ""
    assert abs(ry - 360.0) <= 4.0
    assert abs(ry - 218.0) >= 22.0

    a_target = locate_drawer_field_value_target(
        group_boxes,
        d_rect,
        eci._GROUP_ALIAS_LABELS,
        forbid_group_fields=True,
    )
    assert a_target is not None
    assert a_target[2] == "Bang"

    # Forbidden dialog detection
    assert contains_forbidden_group_name_prompt(
        [OCRTextBox("Edit group name?", Rect(40.0, 20.0, 140.0, 18.0), 0.98)]
    )
    assert contains_forbidden_group_name_prompt(
        [OCRTextBox("修改群聊名称？", Rect(40.0, 20.0, 120.0, 18.0), 0.98)]
    )

    # 3. Contact drawer classification & slot-0 avatar click (avoiding '+' at x >= 850)
    contact_boxes = [
        OCRTextBox("Chat Info", Rect(860.0, 16.0, 72.0, 18.0), 0.99),
        OCRTextBox("王含灵", Rect(782.0, 108.0, 48.0, 15.0), 0.98),
        OCRTextBox("+", Rect(855.0, 72.0, 18.0, 18.0), 0.90),
        OCRTextBox("Mute Notifications", Rect(780.0, 180.0, 130.0, 16.0), 0.98),
    ]
    assert classify_drawer_chat_type(contact_boxes) == "contact"
    avx, avy = locate_drawer_first_member_avatar(img, d_rect, contact_boxes)
    assert 775.0 <= avx <= 835.0
    assert 60.0 <= avy <= 96.0

    # 4. Global search expected_kind disambiguation when contact and group share a name
    c_el = ScreenTarget(100.0, 120.0, Rect(20, 110, 80, 18), "LabTeam")
    g_el = ScreenTarget(100.0, 220.0, Rect(20, 210, 80, 18), "LabTeam")
    entries = [
        SearchEntry(None, "Contacts", 80.0, is_header=True),
        SearchEntry(c_el, "LabTeam", 110.0),
        SearchEntry(None, "Group Chats", 180.0, is_header=True),
        SearchEntry(g_el, "LabTeam", 210.0),
    ]
    assert _find_exact_match_in_entries(entries, "LabTeam", expected_kind="contact") is c_el
    assert _find_exact_match_in_entries(entries, "LabTeam", expected_kind="group") is g_el


def test_edit_contact_and_group_flows_modal_inline_and_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pasted: list[str] = []
    cleared: list[int] = []
    returns: list[int] = []
    escapes: list[int] = []
    header_state = {"title": "Alice"}

    main_img = Image.new("RGB", (1000, 700), (30, 30, 31))
    d = ImageDraw.Draw(main_img)
    d.rectangle((0, 0, 59, 699), fill=(69, 69, 71))
    d.rectangle((60, 0, 279, 699), fill=(47, 47, 48))
    d.line((280, 0, 280, 699), fill=(32, 32, 33))
    d.rectangle((72, 16, 235, 39), fill=(69, 69, 71))
    d.line((281, 51, 999, 51), fill=(37, 37, 38))
    d.line((281, 540, 999, 540), fill=(41, 41, 42))
    d.line((281, 686, 999, 686), fill=(41, 41, 42))
    main_snap = WindowSnapshot(1, "Weixin", Rect(0, 0, 1000, 700), None, main_img)

    # 1. Contact modal Edit Contact form: set remark="Alice (UIUC)" and clear description=""
    form_snap = WindowSnapshot(
        2,
        "",
        Rect(360, 160, 320, 340),
        None,
        Image.new("RGB", (320, 340), (42, 42, 44)),
    )
    form_boxes = [
        OCRTextBox("设置备注和标签", Rect(96.0, 16.0, 120.0, 18.0), 0.99),
        OCRTextBox("备注名", Rect(24.0, 60.0, 48.0, 16.0), 0.99),
        OCRTextBox("Alice", Rect(24.0, 84.0, 80.0, 18.0), 0.98),
        OCRTextBox("标签", Rect(24.0, 128.0, 36.0, 16.0), 0.99),
        OCRTextBox("描述", Rect(24.0, 190.0, 36.0, 16.0), 0.99),
        OCRTextBox("Old note", Rect(24.0, 214.0, 90.0, 18.0), 0.98),
        OCRTextBox("取消", Rect(90.0, 296.0, 48.0, 22.0), 0.99),
        OCRTextBox("确定", Rect(182.0, 296.0, 48.0, 22.0), 0.99),
    ]

    monkeypatch.setattr(eci, "activate_wechat", lambda: 123)
    monkeypatch.setattr(eci, "get_current_chat_name", lambda: header_state["title"])
    monkeypatch.setattr(
        eci,
        "open_chat_for_contact",
        lambda name, **_kw: {"ok": True, "chat_name": name},
    )
    monkeypatch.setattr(eci, "find_main_wechat_window", lambda _pid: {"window_id": 1, "bounds": main_snap.bounds})
    monkeypatch.setattr(eci, "capture_window", lambda win: form_snap if win["window_id"] == 2 else main_snap)
    monkeypatch.setattr(eci, "ocr_region", lambda snap, _reg=None: form_boxes if snap.window_id == 2 else [])
    monkeypatch.setattr(eci, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        eci,
        "_ensure_matching_drawer_kind",
        lambda *_a, **_kw: (main_snap, Rect(716, 0, 284, 700), [], False, (974.0, 26.0)),
    )
    monkeypatch.setattr(
        eci,
        "_open_contact_profile_or_edit_form",
        lambda *_a, **_kw: (form_snap, Rect(0, 0, 320, 340), form_boxes, True),
    )
    monkeypatch.setattr(eci, "_close_drawer_and_overlays", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        eci,
        "paste_text",
        lambda txt, select_all=False: (pasted.append(txt) or header_state.__setitem__("title", txt)),
    )
    monkeypatch.setattr(eci, "clear_focused_text", lambda: cleared.append(1))
    monkeypatch.setattr(eci, "click_screen_point", lambda _x, _y: None)
    monkeypatch.setattr(eci, "press_return", lambda: returns.append(1))
    monkeypatch.setattr(eci, "press_escape", lambda: escapes.append(1))
    monkeypatch.setattr(eci, "extract_chat_title_from_header", lambda _s, _h: header_state["title"])
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    res_contact = eci.edit_contact_info("Alice", remark="Alice (UIUC)", description="")
    assert res_contact == {
        "ok": True,
        "chat_type": "contact",
        "previous_chat_name": "Alice",
        "chat_name": "Alice (UIUC)",
        "display_name_changed": True,
        "updated_fields": ["remark", "description"],
        "remark": "Alice (UIUC)",
        "description": "",
    }
    assert pasted == ["Alice (UIUC)"]
    assert cleared == [1]  # description="" used Cmd+A + Delete, NOT paste_text("")!

    # 2. Group chat inline edit + safety abort if forbidden 'Edit group name?' modal ever pops up
    pasted.clear()
    cleared.clear()
    header_state["title"] = "598-FinalProj"
    monkeypatch.setattr(
        eci,
        "paste_text",
        lambda txt, select_all=False: (
            pasted.append(txt)
            or (header_state.__setitem__("title", txt) if txt != "邦邦" else None)
        ),
    )
    monkeypatch.setattr(
        eci,
        "_ensure_matching_drawer_kind",
        lambda *_a, **_kw: (main_snap, Rect(716, 0, 284, 700), [], False, (974.0, 26.0)),
    )
    monkeypatch.setattr(
        eci,
        "_scroll_container_to_field",
        lambda *_a, **_kw: (main_snap, Rect(716, 0, 284, 700), [], (800.0, 355.0), ""),
    )
    monkeypatch.setattr(eci, "_capture_open_drawer", lambda *_a, **_kw: None)

    res_group = eci.edit_group_chat_info(
        "598-FinalProj",
        group_remark="CS598 系统项目群",
        my_alias_in_group="邦邦",
    )
    assert res_group["ok"] is True
    assert res_group["previous_chat_name"] == "598-FinalProj"
    assert res_group["chat_name"] == "CS598 系统项目群"
    assert res_group["display_name_changed"] is True
    assert res_group["updated_fields"] == ["group_remark", "my_alias_in_group"]
    assert pasted == ["CS598 系统项目群", "邦邦"]
    assert len(returns) == 2

    # Forbidden 'Edit group name?' dialog triggers immediate safety_abort_group_name
    header_state["title"] = "598-FinalProj"
    modal_state = {"open": False}
    bad_modal = {"window_id": 77, "title": "", "layer": 3, "bounds": Rect(400, 240, 280, 160)}
    bad_snap = WindowSnapshot(77, "", bad_modal["bounds"], None, Image.new("RGB", (280, 160), (45, 45, 45)))
    monkeypatch.setattr(eci, "click_screen_point", lambda _x, _y: modal_state.__setitem__("open", True))
    monkeypatch.setattr(eci, "press_escape", lambda: (escapes.append(1) or modal_state.__setitem__("open", False)))
    monkeypatch.setattr(
        eci,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: ([bad_modal] if modal_state["open"] and 77 not in kw.get("exclude_window_ids", set()) else []),
    )
    monkeypatch.setattr(eci, "capture_window", lambda win: bad_snap if win["window_id"] == 77 else main_snap)
    monkeypatch.setattr(
        eci,
        "ocr_region",
        lambda snap, _reg=None: [OCRTextBox("修改群聊名称？", Rect(30, 24, 140, 18), 0.99)] if snap.window_id == 77 else [],
    )

    with pytest.raises(ChatInfoEditError) as abort_exc:
        eci.edit_group_chat_info("598-FinalProj", group_remark="Should Abort")
    assert abort_exc.value.error_code == "safety_abort_group_name"
    assert len(escapes) >= 1


def test_round1_review_regressions_edit_chat_info(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d_rect = Rect(760.0, 0.0, 285.0, 800.0)

    # 1. Group named '备注 讨论群' under '群聊名称' + un-scrolled '群公告' body mentioning '设置备注'
    tricky_group_boxes = [
        OCRTextBox("聊天信息 (48)", Rect(845.0, 16.0, 96.0, 18.0), 0.99),
        OCRTextBox("群聊名称", Rect(780.0, 210.0, 64.0, 16.0), 0.99),
        OCRTextBox("备注 讨论群", Rect(780.0, 232.0, 90.0, 16.0), 0.98),
        OCRTextBox("群公告", Rect(780.0, 270.0, 48.0, 16.0), 0.99),
        OCRTextBox("请各位成员先设置备注再发言", Rect(780.0, 298.0, 180.0, 16.0), 0.96),
    ]
    assert classify_drawer_chat_type(tricky_group_boxes) == "group"
    assert (
        locate_drawer_field_value_target(
            tricky_group_boxes,
            d_rect,
            eci._GROUP_REMARK_LABELS,
            eci._GROUP_REMARK_PLACEHOLDERS,
            forbid_group_fields=True,
        )
        is None
    )
    assert classify_drawer_chat_type(
        [OCRTextBox("聊天信息 (48)", Rect(380.0, 16.0, 90.0, 18.0), 0.99)]
    ) == "group"
    assert classify_drawer_chat_type(
        [OCRTextBox("查看更多群成员", Rect(380.0, 320.0, 96.0, 16.0), 0.99)]
    ) == "group"
    assert contains_forbidden_group_name_prompt(
        [OCRTextBox("编辑群公告", Rect(30.0, 20.0, 90.0, 18.0), 0.99)]
    )

    # 2. Normal chat messages mentioning drawer words must NOT trigger embedded drawer detection
    for win_w, sb_x, msg_txt in [
        (1045, 300, "大家看下群公告"),
        (600, 250, "我开了消息免打扰"),
    ]:
        chat_img = Image.new("RGB", (win_w, 600), (30, 30, 31))
        cd = ImageDraw.Draw(chat_img)
        cd.rectangle((0, 0, 59, 599), fill=(69, 69, 71))
        cd.rectangle((60, 0, sb_x - 1, 599), fill=(47, 47, 48))
        cd.line((sb_x, 0, sb_x, 599), fill=(32, 32, 33))
        cd.line((sb_x + 1, 51, win_w - 1, 51), fill=(37, 37, 38))
        cd.line((sb_x + 1, 460, win_w - 1, 460), fill=(41, 41, 42))
        fake_msg_box = [OCRTextBox(msg_txt, Rect(float(win_w - 180), 220.0, 140.0, 18.0), 0.98)]
        assert (
            detect_embedded_drawer_rect(
                chat_img, Rect(0.0, 0.0, float(win_w), 600.0), fake_msg_box
            )
            is None
        )

    # 3. Empty '我在本群的昵称' right above '显示群成员昵称' must NOT click the toggle row
    empty_alias_boxes = [
        OCRTextBox("我在本群的昵称", Rect(780.0, 396.0, 110.0, 16.0), 0.99),
        OCRTextBox("显示群成员昵称", Rect(780.0, 426.0, 110.0, 16.0), 0.99),
    ]
    alias_t = locate_drawer_field_value_target(
        empty_alias_boxes,
        d_rect,
        eci._GROUP_ALIAS_LABELS,
        forbid_group_fields=True,
    )
    assert alias_t is not None
    (_, a_cy), _, a_val = alias_t
    assert a_val == ""
    assert abs(a_cy - 404.0) <= 3.0  # clicks blank value cell on alias row, NOT y=434 toggle!

    # Colon-merged single-line '备注：Alice'
    colon_t = locate_drawer_field_value_target(
        [OCRTextBox("备注：Alice", Rect(20.0, 80.0, 120.0, 18.0), 0.99)],
        Rect(0.0, 0.0, 300.0, 240.0),
        eci._CONTACT_REMARK_LABELS,
    )
    assert colon_t is not None and colon_t[2] == "Alice"

    # 4. 'Most used' / '最常使用' supports frequent groups when unambiguous
    most_entries = [
        SearchEntry(None, "最常使用", 20.0, is_header=True),
        SearchEntry(ScreenTarget(100.0, 60.0, Rect(20, 52, 80, 16), "高频项目群"), "高频项目群", 52.0),
    ]
    assert (
        _find_exact_match_in_entries(most_entries, "高频项目群", expected_kind="group")
        is not None
    )

    # 5. Delayed Edit Contact modal escalation + strict 'title' key requirement in capture_window
    card_win = {"window_id": 50, "title": "", "layer": 0, "bounds": Rect(400, 160, 300, 280)}
    menu_win = {"window_id": 55, "title": "", "layer": 101, "bounds": Rect(620, 180, 120, 60)}
    form_win = {"window_id": 60, "title": "", "layer": 3, "bounds": Rect(380, 150, 320, 340)}
    card_img = Image.new("RGB", (300, 280), (42, 42, 44))
    cd2 = ImageDraw.Draw(card_img)
    for dx in (272, 278, 284):
        cd2.rectangle((dx, 20, dx + 2, 22), fill=(200, 200, 202))
    card_snap = WindowSnapshot(50, "", card_win["bounds"], None, card_img)
    menu_snap = WindowSnapshot(55, "", menu_win["bounds"], None, Image.new("RGB", (120, 60), (45, 45, 45)))
    form_snap = WindowSnapshot(60, "", form_win["bounds"], None, Image.new("RGB", (320, 340), (42, 42, 44)))

    st = {"stage": "drawer", "form_polls": 0}

    def strict_capture(win):
        assert "title" in win  # catches KeyError('title') regression
        wid = win["window_id"]
        if wid == 50:
            return card_snap
        if wid == 55:
            return menu_snap
        if wid == 60:
            return form_snap
        raise AssertionError(f"unexpected wid {wid}")

    def fake_overlays(*_a, **kw):
        excl = kw.get("exclude_window_ids", set())
        out = []
        if st["stage"] in ("card", "menu", "form_wait") and 50 not in excl:
            out.append(card_win)
        if st["stage"] == "menu" and 55 not in excl:
            out.append(menu_win)
        if st["stage"] == "form_wait" and 60 not in excl:
            st["form_polls"] += 1
            if st["form_polls"] >= 2:
                out.append(form_win)
        return out

    def fake_click(sx: float, sy: float) -> None:
        if st["stage"] == "drawer":
            st["stage"] = "card"
        elif st["stage"] == "card":
            st["stage"] = "menu"
        elif st["stage"] == "menu":
            st["stage"] = "form_wait"

    def fake_ocr_card(snap, _reg=None):
        if snap.window_id == 50:
            return [
                OCRTextBox("微信号: alice_wx", Rect(24, 52, 120, 16), 0.99),
                OCRTextBox("备注", Rect(24, 110, 36, 16), 0.99),
                OCRTextBox("Alice", Rect(80, 110, 60, 16), 0.99),
            ]
        if snap.window_id == 55:
            return [OCRTextBox("Edit Contact...", Rect(12, 16, 96, 16), 0.99)]
        return [
            OCRTextBox("Remark", Rect(24, 60, 56, 16), 0.99),
            OCRTextBox("Alice", Rect(24, 84, 80, 18), 0.98),
            OCRTextBox("Description", Rect(24, 180, 80, 16), 0.99),
            OCRTextBox("Enter more information", Rect(24, 204, 150, 18), 0.96),
            OCRTextBox("OK", Rect(190, 296, 44, 22), 0.99),
        ]

    monkeypatch.setattr(eci, "capture_window", strict_capture)
    monkeypatch.setattr(eci, "list_wechat_overlay_windows", fake_overlays)
    monkeypatch.setattr(eci, "click_screen_point", fake_click)
    monkeypatch.setattr(eci, "ocr_region", fake_ocr_card)
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    drawer_img = Image.new("RGB", (1000, 700), (30, 30, 31))
    drawer_snap = WindowSnapshot(1, "Weixin", Rect(0, 0, 1000, 700), None, drawer_img)
    got_snap, _, _, got_modal = eci._open_contact_profile_or_edit_form(
        123,
        drawer_snap,
        Rect(716, 0, 284, 700),
        [OCRTextBox("Alice", Rect(736, 108, 48, 15), 0.98)],
        set(),
        need_remark=False,
        need_description=True,
    )
    assert got_snap.window_id == 60
    assert got_modal is True

    # 6. Round-2 regressions:
    # (a) Multi-line 群公告 body containing '备注：...' + trailing '>' chevron on 群聊名称
    r2_group_boxes = [
        OCRTextBox("群聊名称", Rect(780.0, 210.0, 64.0, 16.0), 0.99),
        OCRTextBox(">", Rect(1016.0, 210.0, 10.0, 16.0), 0.95),
        OCRTextBox("备注 讨论群", Rect(780.0, 232.0, 90.0, 16.0), 0.98),
        OCRTextBox("群公告", Rect(780.0, 270.0, 48.0, 16.0), 0.99),
        OCRTextBox("备注：请周三前按姓名-学校改群昵称", Rect(780.0, 316.0, 200.0, 16.0), 0.97),
        OCRTextBox("备注", Rect(780.0, 380.0, 36.0, 16.0), 0.99),
        OCRTextBox(">", Rect(1016.0, 380.0, 10.0, 16.0), 0.95),
        OCRTextBox("真群聊备注", Rect(780.0, 402.0, 80.0, 16.0), 0.98),
    ]
    r2_hit = locate_drawer_field_value_target(
        r2_group_boxes,
        d_rect,
        eci._GROUP_REMARK_LABELS,
        eci._GROUP_REMARK_PLACEHOLDERS,
        forbid_group_fields=True,
    )
    assert r2_hit is not None
    assert r2_hit[2] == "真群聊备注"
    assert abs(r2_hit[0][1] - 410.0) <= 3.0

    # (b) Empty 群公告 14pt above real 备注 + Description value starting with 'From UIUC'
    tight_notice_boxes = [
        OCRTextBox("群公告", Rect(780.0, 270.0, 48.0, 16.0), 0.99),
        OCRTextBox("备注", Rect(780.0, 300.0, 36.0, 16.0), 0.99),
        OCRTextBox("紧邻群备注", Rect(780.0, 322.0, 80.0, 16.0), 0.98),
    ]
    tight_hit = locate_drawer_field_value_target(
        tight_notice_boxes, d_rect, eci._GROUP_REMARK_LABELS, forbid_group_fields=True
    )
    assert tight_hit is not None and tight_hit[2] == "紧邻群备注"

    desc_from_boxes = [
        OCRTextBox("Description", Rect(24.0, 190.0, 80.0, 16.0), 0.99),
        OCRTextBox("From UIUC CS lab", Rect(24.0, 214.0, 130.0, 16.0), 0.98),
    ]
    desc_hit = locate_drawer_field_value_target(
        desc_from_boxes, Rect(0, 0, 320, 340), eci._CONTACT_DESC_LABELS
    )
    assert desc_hit is not None and desc_hit[2] == "From UIUC CS lab"

    # (c) 500x444 compact window embedded drawer detection (sidebar_x=136, drawer_x=220)
    w500 = Image.new("RGB", (500, 444), (30, 30, 31))
    dw = ImageDraw.Draw(w500)
    dw.rectangle((0, 0, 59, 443), fill=(69, 69, 71))
    dw.rectangle((60, 0, 135, 443), fill=(47, 47, 48))
    dw.line((136, 0, 136, 443), fill=(32, 32, 33))
    dw.rectangle((220, 0, 499, 443), fill=(48, 48, 50))
    dw.line((220, 0, 220, 443), fill=(64, 64, 66))
    d500 = detect_embedded_drawer_rect(
        w500,
        Rect(0, 0, 500, 444),
        [
            OCRTextBox("聊天信息 (12)", Rect(310.0, 16.0, 90.0, 18.0), 0.99),
            OCRTextBox("查看更多群成员", Rect(300.0, 210.0, 96.0, 16.0), 0.99),
        ],
    )
    assert d500 is not None and abs(d500.x - 220.0) <= 3.0

    # (d) _select_contact_from_search_results expected_kind='group' Most used fallback
    import wechat_mcp.wechat_accessibility as wx_ax

    clicked_els: list[str] = []
    freq_grp_el = ScreenTarget(100.0, 60.0, Rect(20, 52, 80, 16), "高频项目群")
    monkeypatch.setattr(wx_ax, "get_search_list", lambda: {"window_id": 88, "title": "", "bounds": Rect(0, 0, 300, 400)})
    monkeypatch.setattr(
        wx_ax,
        "_collect_search_entries",
        lambda _sl: [
            SearchEntry(None, "最常使用", 20.0, is_header=True),
            SearchEntry(freq_grp_el, "高频项目群", 52.0),
        ],
    )
    monkeypatch.setattr(wx_ax, "get_list_center", lambda _sl: (150.0, 200.0))
    monkeypatch.setattr(wx_ax, "scroll_popup_down", lambda *_a, **_kw: None)
    monkeypatch.setattr(wx_ax, "scroll_popup_up", lambda *_a, **_kw: None)
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(wx_ax, "click_element_center", lambda el: clicked_els.append(el.text))
    matched_grp, _ = wx_ax._select_contact_from_search_results("高频项目群", expected_kind="group")
    assert matched_grp == "高频项目群"
    assert clicked_els == ["高频项目群"]
