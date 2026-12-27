from __future__ import annotations

from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot, paint_text_box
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

    main_img = make_dark_wechat_window(
        1000, 700, nav_x=60, sidebar_x=280, header_y=51, composer_y=540
    )
    main_snap = make_snapshot(main_img)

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
    grp_state = {"remark": "", "alias": "", "focused": False}
    focused_main_img = main_snap.image_1x.copy()
    ImageDraw.Draw(focused_main_img).rectangle(
        (736, 343, 960, 367), outline=(7, 193, 96), width=2
    )
    focused_main_snap = WindowSnapshot(
        main_snap.window_id,
        main_snap.title,
        main_snap.bounds,
        None,
        focused_main_img,
    )

    def grp_boxes() -> list[OCRTextBox]:
        out = [
            OCRTextBox("备注", Rect(736.0, 320.0, 36.0, 16.0), 0.99),
            OCRTextBox(
                grp_state["remark"] or "群聊的备注仅自己可见",
                Rect(736.0, 346.0, 140.0, 16.0),
                0.98,
            ),
            OCRTextBox("我在本群的昵称", Rect(736.0, 386.0, 110.0, 16.0), 0.99),
        ]
        if grp_state["alias"]:
            out.append(
                OCRTextBox(grp_state["alias"], Rect(736.0, 410.0, 80.0, 16.0), 0.98)
            )
        return out

    monkeypatch.setattr(
        eci,
        "click_screen_point",
        lambda _x, _y: grp_state.__setitem__("focused", True),
    )
    monkeypatch.setattr(
        eci,
        "capture_window",
        lambda win: (
            form_snap
            if win["window_id"] == 2
            else (focused_main_snap if grp_state["focused"] else main_snap)
        ),
    )
    monkeypatch.setattr(
        eci,
        "paste_text",
        lambda txt, select_all=False: (
            pasted.append(txt)
            or (
                grp_state.__setitem__("alias", txt)
                if txt == "邦邦"
                else (
                    grp_state.__setitem__("remark", txt)
                    or header_state.__setitem__("title", txt)
                )
            )
        ),
    )
    monkeypatch.setattr(
        eci,
        "press_return",
        lambda: (returns.append(1) or grp_state.__setitem__("focused", False)),
    )
    monkeypatch.setattr(
        eci,
        "_ensure_matching_drawer_kind",
        lambda *_a, **_kw: (
            main_snap,
            Rect(716, 0, 284, 700),
            grp_boxes(),
            False,
            (974.0, 26.0),
        ),
    )
    monkeypatch.setattr(
        eci,
        "_scroll_container_to_field",
        lambda *_a, **_kw: (
            main_snap,
            Rect(716, 0, 284, 700),
            [],
            (800.0, 355.0),
            "",
        ),
    )
    monkeypatch.setattr(
        eci,
        "_capture_open_drawer",
        lambda *_a, **_kw: (
            main_snap,
            Rect(716, 0, 284, 700),
            grp_boxes(),
            False,
        ),
    )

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
        chat_img = make_dark_wechat_window(
            win_w, 600, nav_x=60, sidebar_x=sb_x, header_y=51, composer_y=460
        )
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
    w500 = make_dark_wechat_window(
        500, 444, nav_x=60, sidebar_x=136, header_y=None, composer_y=None
    )
    dw = ImageDraw.Draw(w500)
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


def _make_embedded_drawer_snapshot(
    *,
    drawer_open: bool,
    scroll_step: int = 0,
    window_id: int = 1,
) -> WindowSnapshot:
    img = make_dark_wechat_window(
        1045, 800, nav_x=60, sidebar_x=300, header_y=51, composer_y=640
    )
    paint_text_box(img, Rect(320.0, 18.0, 110.0, 16.0), (230, 230, 232))
    draw = ImageDraw.Draw(img)
    for dx in (1045 - 28, 1045 - 22, 1045 - 16):
        draw.rectangle((dx, 25, dx + 2, 27), fill=(195, 195, 198))
    if drawer_open:
        draw.rectangle((760, 0, 1044, 799), fill=(42, 42, 44))
        draw.line((760, 0, 760, 799), fill=(58, 58, 60))
        draw.line((761, 51, 1044, 51), fill=(52, 52, 54))
        # Paint step-dependent row stripe inside drawer so region signatures reflect scrolling.
        band_y = 140 + scroll_step * 90
        draw.rectangle((780, band_y, 980, band_y + 28), fill=(88, 118, 152))
    return make_snapshot(img, window_id=window_id)


def test_open_chat_info_drawer_captures_main_window_once_and_reuses_turn_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_accessibility as wx_ax
    from wechat_mcp.wechat_vision import detect_main_window_layout as real_detect_layout

    open_snap = _make_embedded_drawer_snapshot(drawer_open=True)
    drawer_boxes = [
        OCRTextBox("聊天信息 (16)", Rect(852.0, 16.0, 96.0, 18.0), 0.99),
        OCRTextBox("备注", Rect(780.0, 320.0, 36.0, 16.0), 0.99),
    ]
    baseline_aux = {
        "window_id": 900,
        "title": "Moments",
        "layer": 0,
        "bounds": Rect(120, 80, 560, 880),
    }
    counts = {"capture": 0, "layout": 0, "aux_capture": 0}

    def fake_find_main(_pid: int) -> dict:
        return {"window_id": 1, "title": "Weixin", "bounds": open_snap.bounds}

    def fake_capture(win: dict) -> WindowSnapshot:
        if win["window_id"] == 900:
            counts["aux_capture"] += 1
            raise AssertionError("Baseline auxiliary window should be excluded")
        counts["capture"] += 1
        return open_snap

    def fake_layout(img: Image.Image):
        counts["layout"] += 1
        return real_detect_layout(img)

    def fake_overlays(_pid: int, **kw):
        excl = kw.get("exclude_window_ids", set())
        return [] if 900 in excl else [baseline_aux]

    monkeypatch.setattr(eci, "find_main_wechat_window", fake_find_main)
    monkeypatch.setattr(eci, "capture_window", fake_capture)
    monkeypatch.setattr(eci, "detect_main_window_layout", fake_layout)
    monkeypatch.setattr(eci, "list_wechat_overlay_windows", fake_overlays)
    monkeypatch.setattr(eci, "ocr_region", lambda _snap, _reg=None: drawer_boxes)

    # (a.1) Cold call: _open_chat_info_drawer captures main_win ONCE (not twice), skips
    # EXCLUDED_MAIN_WINDOW_TITLES ('Moments'), and runs detect_main_window_layout ONCE.
    snap, d_rect, boxes, is_ov, more_pt = eci._open_chat_info_drawer(123)
    assert snap is open_snap
    assert abs(d_rect.x - 760.0) <= 3.0
    assert len(boxes) == 2
    assert is_ov is False
    assert abs(more_pt[0] - (1045 - 21)) <= 4.0
    assert counts == {"capture": 1, "layout": 1, "aux_capture": 0}

    # (a.2) Inside wechat_turn_cache(): when get_current_chat_name() already cached the closed
    # main-window frame, _open_chat_info_drawer reuses it for the initial check (0 extra capture
    # or layout before clicking '...'), then captures main_win once on poll 1 with 0 extra layouts.
    closed_snap = _make_embedded_drawer_snapshot(drawer_open=False)
    ui_state = {"drawer_open": False}

    def fake_capture_stateful(win: dict) -> WindowSnapshot:
        if win["window_id"] == 900:
            counts["aux_capture"] += 1
            raise AssertionError("Baseline auxiliary window should be excluded")
        counts["capture"] += 1
        return open_snap if ui_state["drawer_open"] else closed_snap

    for mod in (eci, wx_ax):
        monkeypatch.setattr(mod, "find_main_wechat_window", fake_find_main)
        monkeypatch.setattr(mod, "capture_window", fake_capture_stateful)
        monkeypatch.setattr(mod, "detect_main_window_layout", fake_layout)
    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 123)
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, _r=None: [OCRTextBox("598-FinalProj", Rect(320.0, 18.0, 110.0, 16.0), 0.99)],
    )
    monkeypatch.setattr(
        eci,
        "ocr_region",
        lambda snap, _reg=None: drawer_boxes if snap is open_snap else [],
    )
    monkeypatch.setattr(
        eci,
        "click_screen_point",
        lambda _x, _y: ui_state.__setitem__("drawer_open", True),
    )
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    counts["capture"] = 0
    counts["layout"] = 0
    with wx_ax.wechat_turn_cache():
        assert wx_ax.get_current_chat_name() == "598-FinalProj"
        assert counts["capture"] == 1
        assert counts["layout"] == 1

        opened_snap, _, _, _, _ = eci._open_chat_info_drawer(123)
        assert opened_snap is open_snap
        assert counts["capture"] == 2  # 0 pre-click re-captures + 1 post-click poll capture
        assert counts["layout"] == 1  # 0 extra layout passes across initial check + poll


def test_scroll_container_to_field_reuses_initial_and_post_scroll_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d_rect = Rect(760.0, 0.0, 285.0, 800.0)
    frames = [
        _make_embedded_drawer_snapshot(drawer_open=True, scroll_step=0),
        _make_embedded_drawer_snapshot(drawer_open=True, scroll_step=1),
        _make_embedded_drawer_snapshot(drawer_open=True, scroll_step=2),
    ]
    boxes_by_step = {
        0: [
            OCRTextBox("聊天信息 (16)", Rect(852.0, 16.0, 96.0, 18.0), 0.99),
            OCRTextBox("群聊名称", Rect(780.0, 210.0, 64.0, 16.0), 0.99),
            OCRTextBox("备注", Rect(780.0, 330.0, 36.0, 16.0), 0.99),
            OCRTextBox("群聊的备注仅自己可见", Rect(780.0, 352.0, 150.0, 16.0), 0.96),
        ],
        1: [
            OCRTextBox("群公告", Rect(780.0, 180.0, 48.0, 16.0), 0.99),
            OCRTextBox("备注", Rect(780.0, 250.0, 36.0, 16.0), 0.99),
        ],
        2: [
            OCRTextBox("备注", Rect(780.0, 170.0, 36.0, 16.0), 0.99),
            OCRTextBox("我在本群的昵称", Rect(780.0, 260.0, 110.0, 16.0), 0.99),
            OCRTextBox("Bang", Rect(780.0, 284.0, 44.0, 16.0), 0.99),
        ],
    }
    state = {"step": 0, "captures": 0, "scrolls": 0}

    def fake_capture_open_drawer(_pid: int, pre_overlay_ids: set[int], **_kw):
        _ = pre_overlay_ids
        state["captures"] += 1
        idx = state["step"]
        return (frames[idx], d_rect, boxes_by_step[idx], False)

    def fake_post_scroll(_pt, _delta: int) -> None:
        state["scrolls"] += 1
        state["step"] = min(2, state["step"] + 1)

    monkeypatch.setattr(eci, "_capture_open_drawer", fake_capture_open_drawer)
    monkeypatch.setattr(
        eci,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "title": "Weixin", "bounds": frames[0].bounds},
    )
    monkeypatch.setattr(eci, "get_upward_scroll_sign", lambda _w, _r: 1)
    monkeypatch.setattr(eci, "post_scroll", fake_post_scroll)
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    initial_opened = (frames[0], d_rect, boxes_by_step[0], False)

    # (b.1) Already-visible '备注' with initial_opened performs 0 captures and 0 scrolls.
    got_snap, _, _, (_, ry), r_val = eci._scroll_container_to_field(
        123,
        set(),
        target_labels=eci._GROUP_REMARK_LABELS,
        placeholder_phrases=eci._GROUP_REMARK_PLACEHOLDERS,
        forbid_group_fields=True,
        initial_opened=initial_opened,
    )
    assert got_snap is frames[0]
    assert r_val == ""
    assert abs(ry - 360.0) <= 4.0
    assert state["captures"] == 0
    assert state["scrolls"] == 0

    # (b.2) Off-screen '我在本群的昵称' requiring 2 scroll steps performs exactly 2 captures (1/step, not 5).
    got_snap2, _, _, (_, ay), a_val = eci._scroll_container_to_field(
        123,
        set(),
        target_labels=eci._GROUP_ALIAS_LABELS,
        placeholder_phrases=(),
        forbid_group_fields=True,
        initial_opened=initial_opened,
    )
    assert got_snap2 is frames[2]
    assert a_val == "Bang"
    assert abs(ay - 292.0) <= 4.0
    assert state["scrolls"] == 2
    assert state["captures"] == 2


def test_close_drawer_returns_closed_snapshot_for_header_readback_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_accessibility as wx_ax

    open_snap = _make_embedded_drawer_snapshot(drawer_open=True)
    closed_snap = _make_embedded_drawer_snapshot(drawer_open=False)
    d_rect = Rect(760.0, 0.0, 285.0, 800.0)
    open_boxes = [
        OCRTextBox("聊天信息 (16)", Rect(852.0, 16.0, 96.0, 18.0), 0.99),
        OCRTextBox("备注", Rect(780.0, 330.0, 36.0, 16.0), 0.99),
        OCRTextBox("群聊的备注仅自己可见", Rect(780.0, 352.0, 150.0, 16.0), 0.96),
    ]
    focused_open_img = open_snap.image_1x.copy()
    ImageDraw.Draw(focused_open_img).rectangle(
        (776, 346, 980, 370), outline=(7, 193, 96), width=2
    )
    focused_open_snap = WindowSnapshot(
        open_snap.window_id,
        open_snap.title,
        open_snap.bounds,
        None,
        focused_open_img,
    )
    ui = {
        "drawer_open": False,
        "focused": False,
        "remark": "",
        "title": "598-FinalProj",
        "captures": 0,
        "post_close_captures": 0,
    }

    def fake_find_main(_pid: int) -> dict:
        return {"window_id": 1, "title": "Weixin", "bounds": open_snap.bounds}

    def fake_capture(_win: dict) -> WindowSnapshot:
        ui["captures"] += 1
        if ui.get("closed_verified"):
            ui["post_close_captures"] += 1
        if not ui["drawer_open"]:
            return closed_snap
        return focused_open_snap if ui["focused"] else open_snap

    def fake_ocr(snap: WindowSnapshot, _reg: Rect | None = None):
        if snap is closed_snap:
            return []
        if ui["remark"]:
            return [
                OCRTextBox("聊天信息 (16)", Rect(852.0, 16.0, 96.0, 18.0), 0.99),
                OCRTextBox("备注", Rect(780.0, 330.0, 36.0, 16.0), 0.99),
                OCRTextBox(ui["remark"], Rect(780.0, 352.0, 150.0, 16.0), 0.99),
            ]
        return open_boxes

    def fake_click(sx: float, sy: float) -> None:
        if not ui["drawer_open"] and sx >= 1000.0:
            ui["drawer_open"] = True
        elif ui["drawer_open"] and sx >= 760.0 and sy >= 300.0:
            ui["focused"] = True
        elif ui["drawer_open"] and sx < 760.0:
            ui["drawer_open"] = False
            ui["focused"] = False

    monkeypatch.setattr(eci, "activate_wechat", lambda: 123)
    monkeypatch.setattr(eci, "get_current_chat_name", lambda: ui["title"])
    monkeypatch.setattr(eci, "find_main_wechat_window", fake_find_main)
    monkeypatch.setattr(eci, "capture_window", fake_capture)
    monkeypatch.setattr(eci, "ocr_region", fake_ocr)
    monkeypatch.setattr(eci, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(eci, "click_screen_point", fake_click)
    monkeypatch.setattr(
        eci,
        "paste_text",
        lambda txt, select_all=False: (
            ui.__setitem__("title", txt) or ui.__setitem__("remark", txt)
        ),
    )
    monkeypatch.setattr(
        eci, "press_return", lambda: ui.__setitem__("focused", False)
    )
    monkeypatch.setattr(eci, "press_escape", lambda: None)
    monkeypatch.setattr(
        eci,
        "extract_chat_title_from_header",
        lambda snap, _hdr: (
            ui.__setitem__("closed_verified", snap is closed_snap) or ui["title"]
        ),
    )
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    # (c.1) Direct _close_drawer_and_overlays with known_open_drawer reuses attempt-0 frame
    # and returns the verified drawer-closed main_snap after 1 capture.
    ui["drawer_open"] = True
    returned_closed = eci._close_drawer_and_overlays(
        123,
        set(),
        (1024.0, 26.0),
        known_open_drawer=(open_snap, d_rect, open_boxes, False),
    )
    assert ui["drawer_open"] is False
    assert returned_closed is closed_snap
    assert ui["captures"] == 1

    # (c.2) End-to-end edit_group_chat_info reuses returned closed_snap for header readback
    # (0 captures after drawer closure) and reuses verified post-edit drawer as opened_after.
    ui.update(
        {
            "drawer_open": False,
            "focused": False,
            "remark": "",
            "title": "598-FinalProj",
            "captures": 0,
            "post_close_captures": 0,
        }
    )
    with wx_ax.wechat_turn_cache():
        res = eci.edit_group_chat_info("598-FinalProj", group_remark="CS598 系统项目群")
    assert res["ok"] is True
    assert res["chat_name"] == "CS598 系统项目群"
    assert ui["closed_verified"] is True
    assert ui["post_close_captures"] == 0
    # 1 initial closed check + 1 opened poll + 1 inline focus check + 1 post-edit readback + 1 close verification = 5
    assert ui["captures"] == 5


def test_edit_group_chat_info_reuses_preexisting_overlay_drawer_without_toggling_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_accessibility as wx_ax

    closed_main = _make_embedded_drawer_snapshot(drawer_open=False)
    overlay_win = {
        "window_id": 500,
        "title": "",
        "layer": 3,
        "bounds": Rect(760.0, 50.0, 285.0, 700.0),
    }
    overlay_snap = WindowSnapshot(
        500,
        "",
        overlay_win["bounds"],
        None,
        Image.new("RGB", (285, 700), (42, 42, 44)),
    )
    moments_aux = {
        "window_id": 900,
        "title": "Moments",
        "layer": 0,
        "bounds": Rect(120.0, 80.0, 560.0, 880.0),
    }
    overlay_boxes = [
        OCRTextBox("聊天信息 (16)", Rect(92.0, 16.0, 96.0, 18.0), 0.99),
        OCRTextBox("群聊名称", Rect(20.0, 210.0, 64.0, 16.0), 0.99),
        OCRTextBox("ProjectGroup", Rect(20.0, 232.0, 110.0, 16.0), 0.98),
        OCRTextBox("备注", Rect(20.0, 330.0, 36.0, 16.0), 0.99),
        OCRTextBox("群聊的备注仅自己可见", Rect(20.0, 352.0, 150.0, 16.0), 0.96),
    ]
    focused_overlay_img = overlay_snap.image_1x.copy()
    ImageDraw.Draw(focused_overlay_img).rectangle(
        (16, 346, 240, 370), outline=(7, 193, 96), width=2
    )
    focused_overlay_snap = WindowSnapshot(
        500,
        "",
        overlay_win["bounds"],
        None,
        focused_overlay_img,
    )
    ui = {
        "overlay_open": True,
        "focused": False,
        "remark": "",
        "title": "ProjectGroup",
        "more_clicks": 0,
        "aux_captures": 0,
        "field_clicks": 0,
    }

    def fake_find_main(_pid: int) -> dict:
        return {"window_id": 1, "title": "Weixin", "bounds": closed_main.bounds}

    def fake_overlays(_pid: int, **kw):
        excl = kw.get("exclude_window_ids", set())
        out = []
        if 900 not in excl:
            out.append(moments_aux)
        if ui["overlay_open"] and 500 not in excl:
            out.append(overlay_win)
        return out

    def fake_capture(win: dict) -> WindowSnapshot:
        wid = win["window_id"]
        if wid == 900:
            ui["aux_captures"] += 1
            raise AssertionError("Moments auxiliary window must not be captured")
        if wid == 500:
            return focused_overlay_snap if ui["focused"] else overlay_snap
        return closed_main

    def fake_click(sx: float, sy: float) -> None:
        # Clicking top-right '...' on main window toggles the overlay drawer closed!
        if sx >= 1000.0 and sy <= 52.0:
            ui["more_clicks"] += 1
            ui["overlay_open"] = not ui["overlay_open"]
        elif overlay_win["bounds"].contains_point(sx, sy):
            ui["field_clicks"] += 1
            ui["focused"] = True

    for mod in (eci, wx_ax):
        monkeypatch.setattr(mod, "find_main_wechat_window", fake_find_main)
        monkeypatch.setattr(mod, "capture_window", fake_capture)
    monkeypatch.setattr(eci, "activate_wechat", lambda: 123)
    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 123)
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, _r=None: [OCRTextBox(ui["title"], Rect(320.0, 18.0, 110.0, 16.0), 0.99)],
    )
    monkeypatch.setattr(
        eci,
        "ocr_region",
        lambda snap, _reg=None: (
            [
                OCRTextBox("聊天信息 (16)", Rect(92.0, 16.0, 96.0, 18.0), 0.99),
                OCRTextBox("群聊名称", Rect(20.0, 210.0, 64.0, 16.0), 0.99),
                OCRTextBox("ProjectGroup", Rect(20.0, 232.0, 110.0, 16.0), 0.98),
                OCRTextBox("备注", Rect(20.0, 330.0, 36.0, 16.0), 0.99),
                OCRTextBox(
                    ui["remark"] or "群聊的备注仅自己可见",
                    Rect(20.0, 352.0, 150.0, 16.0),
                    0.96,
                ),
            ]
            if snap.window_id == 500
            else []
        ),
    )
    monkeypatch.setattr(eci, "list_wechat_overlay_windows", fake_overlays)
    monkeypatch.setattr(eci, "click_screen_point", fake_click)
    monkeypatch.setattr(
        eci,
        "paste_text",
        lambda txt, select_all=False: (
            ui.__setitem__("title", txt) or ui.__setitem__("remark", txt)
        ),
    )
    monkeypatch.setattr(
        eci, "press_return", lambda: ui.__setitem__("focused", False)
    )
    monkeypatch.setattr(
        eci,
        "press_escape",
        lambda: ui.__setitem__("overlay_open", False),
    )
    monkeypatch.setattr(
        eci,
        "extract_chat_title_from_header",
        lambda _snap, _hdr: ui["title"],
    )
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    with wx_ax.wechat_turn_cache():
        res = eci.edit_group_chat_info("ProjectGroup", group_remark="NewRemark")

    assert res == {
        "ok": True,
        "chat_type": "group",
        "previous_chat_name": "ProjectGroup",
        "chat_name": "NewRemark",
        "display_name_changed": True,
        "updated_fields": ["group_remark"],
        "group_remark": "NewRemark",
        "my_alias_in_group": None,
    }
    assert ui["more_clicks"] == 0
    assert ui["aux_captures"] == 0
    assert ui["field_clicks"] == 1
    assert ui["overlay_open"] is False


def test_embedded_drawer_detection_and_close_with_wide_sidebar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Wide sidebar_x=520 on 1000x700 (>0.42W):
    #    - no drawer open -> sidebar_x=520 is NOT mistaken for an embedded drawer border
    #    - drawer open at x=716 -> detected at x=716, and _close_drawer_and_overlays clicks
    #      inside uncovered chat_pane [520..716], never inside sidebar_list (<520).
    base_wide = make_dark_wechat_window(1000, 700, nav_x=60, sidebar_x=520, header_y=52, composer_y=540)
    bounds_1000 = Rect(0.0, 0.0, 1000.0, 700.0)
    false_msg_boxes = [
        OCRTextBox("消息免打扰", Rect(740.0, 210.0, 80.0, 16.0), 0.97),
        OCRTextBox("置顶聊天", Rect(740.0, 250.0, 72.0, 16.0), 0.97),
    ]
    assert detect_embedded_drawer_rect(base_wide, bounds_1000, false_msg_boxes) is None

    open_wide = base_wide.copy()
    dw = ImageDraw.Draw(open_wide)
    dw.rectangle((717, 0, 999, 699), fill=(38, 38, 40))
    dw.line((716, 0, 716, 699), fill=(58, 58, 60))
    drawer_boxes = [
        OCRTextBox("聊天信息 (12)", Rect(810.0, 18.0, 96.0, 18.0), 0.99),
        OCRTextBox("消息免打扰", Rect(740.0, 260.0, 80.0, 16.0), 0.99),
    ]
    d_rect = detect_embedded_drawer_rect(open_wide, bounds_1000, drawer_boxes)
    assert d_rect is not None and abs(d_rect.x - 716.0) <= 2.0

    real_capture_open_drawer = eci._capture_open_drawer
    clicks: list[tuple[float, float]] = []
    escapes: list[int] = []
    snap_open = WindowSnapshot(1, "Weixin", bounds_1000, None, open_wide)
    snap_closed = WindowSnapshot(1, "Weixin", bounds_1000, None, base_wide)
    closed_state = {"open": True}

    monkeypatch.setattr(eci, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        eci,
        "_capture_open_drawer",
        lambda *_a, **kw: (
            (snap_open, d_rect, drawer_boxes, False)
            if closed_state["open"]
            else (kw["captured_main_out"].append(snap_closed) or None)
        ),
    )
    monkeypatch.setattr(
        eci,
        "click_screen_point",
        lambda sx, sy: (clicks.append((sx, sy)) or closed_state.__setitem__("open", False)),
    )
    monkeypatch.setattr(
        eci,
        "press_escape",
        lambda: (escapes.append(1) or closed_state.__setitem__("open", False)),
    )
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    eci._close_drawer_and_overlays(
        123,
        set(),
        (974.0, 26.0),
        known_open_drawer=(snap_open, d_rect, drawer_boxes, False),
    )
    assert len(clicks) == 1
    assert 540.0 <= clicks[0][0] < 716.0  # strictly inside uncovered chat_pane, never <520 sidebar!

    # 2. Extreme wide sidebar_x=480 on 720x560 where 284pt drawer at x=436 overlaps sidebar_x:
    #    drawer is still detected via top header fallback, and close uses Escape (never clicks <480 sidebar).
    overlap_img = make_dark_wechat_window(720, 560, nav_x=60, sidebar_x=480, header_y=51, composer_y=430)
    do = ImageDraw.Draw(overlap_img)
    do.rectangle((437, 0, 719, 559), fill=(38, 38, 40))
    do.line((436, 0, 436, 559), fill=(58, 58, 60))
    ov_boxes = [
        OCRTextBox("Chat Info", Rect(540.0, 18.0, 76.0, 18.0), 0.99),
        OCRTextBox("Mute Notifications", Rect(460.0, 220.0, 130.0, 16.0), 0.98),
    ]
    bounds_720 = Rect(0.0, 0.0, 720.0, 560.0)
    ov_rect = detect_embedded_drawer_rect(
        overlap_img, bounds_720, ov_boxes, chat_pane_x=480.0
    )
    assert ov_rect is not None and abs(ov_rect.x - 436.0) <= 2.0

    clicks.clear()
    escapes.clear()
    closed_state["open"] = True
    snap_ov = WindowSnapshot(1, "Weixin", bounds_720, None, overlap_img)
    eci._close_drawer_and_overlays(
        123,
        set(),
        (694.0, 26.0),
        known_open_drawer=(snap_ov, ov_rect, ov_boxes, False),
        chat_pane_x=480.0,
    )
    assert clicks == []  # zero clicks into sidebar_list!
    assert len(escapes) == 1

    # 3. Scrolled wide-sidebar embedded drawer (top 'Chat Info' title scrolled off-screen,
    #    has_top_header=False) + end-to-end chat_pane_x propagation in edit_group_chat_info +
    #    layout-failure Escape fallback in _close_drawer_and_overlays.
    scrolled_overlap = make_dark_wechat_window(
        720, 560, nav_x=60, sidebar_x=480, header_y=51, composer_y=430
    )
    ds = ImageDraw.Draw(scrolled_overlap)
    ds.rectangle((437, 0, 719, 559), fill=(38, 38, 40))
    ds.line((436, 0, 436, 559), fill=(58, 58, 60))
    scrolled_boxes = [
        OCRTextBox("群公告", Rect(456.0, 92.0, 48.0, 16.0), 0.99),
        OCRTextBox("备注", Rect(456.0, 186.0, 36.0, 16.0), 0.99),
        OCRTextBox("旧群备注", Rect(456.0, 210.0, 68.0, 16.0), 0.98),
        OCRTextBox("我在本群的昵称", Rect(456.0, 272.0, 110.0, 16.0), 0.99),
        OCRTextBox("消息免打扰", Rect(456.0, 356.0, 80.0, 16.0), 0.99),
    ]
    # Detected both when chat_pane_x=480 is passed AND when chat_pane_x is omitted (composer occluded)
    d_scrolled_known = detect_embedded_drawer_rect(
        scrolled_overlap, bounds_720, scrolled_boxes, chat_pane_x=480.0
    )
    assert d_scrolled_known is not None and abs(d_scrolled_known.x - 436.0) <= 2.0
    d_scrolled_auto = detect_embedded_drawer_rect(
        scrolled_overlap, bounds_720, scrolled_boxes
    )
    assert d_scrolled_auto is not None and abs(d_scrolled_auto.x - 436.0) <= 2.0

    # End-to-end edit_group_chat_info propagates pre-drawer chat_pane_x=480 across scroll + close
    closed_720 = make_dark_wechat_window(
        720, 560, nav_x=60, sidebar_x=480, header_y=51, composer_y=430
    )
    dc720 = ImageDraw.Draw(closed_720)
    for dx in (720 - 28, 720 - 22, 720 - 16):
        dc720.rectangle((dx, 25, dx + 2, 27), fill=(195, 195, 198))
    open_top_boxes = [
        OCRTextBox("聊天信息 (18)", Rect(532.0, 18.0, 96.0, 18.0), 0.99),
        OCRTextBox("群聊名称", Rect(456.0, 210.0, 64.0, 16.0), 0.99),
        OCRTextBox("宽侧栏项目群", Rect(456.0, 234.0, 96.0, 16.0), 0.98),
    ]
    snap_closed_720 = WindowSnapshot(1, "Weixin", bounds_720, None, closed_720)
    snap_open_720 = WindowSnapshot(1, "Weixin", bounds_720, None, scrolled_overlap)
    focused_720_img = scrolled_overlap.copy()
    ImageDraw.Draw(focused_720_img).rectangle(
        (450, 204, 680, 228), outline=(7, 193, 96), width=2
    )
    snap_focused_720 = WindowSnapshot(
        1, "Weixin", bounds_720, None, focused_720_img
    )
    flow_st = {
        "open": False,
        "scrolled": False,
        "focused": False,
        "remark": "旧群备注",
        "title": "宽侧栏项目群",
    }
    flow_clicks: list[tuple[float, float]] = []
    flow_escapes: list[int] = []

    monkeypatch.setattr(eci, "_capture_open_drawer", real_capture_open_drawer)
    monkeypatch.setattr(eci, "activate_wechat", lambda: 123)
    monkeypatch.setattr(eci, "get_current_chat_name", lambda: flow_st["title"])
    monkeypatch.setattr(
        eci,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "title": "Weixin", "bounds": bounds_720},
    )
    monkeypatch.setattr(
        eci,
        "capture_window",
        lambda _win: (
            (snap_focused_720 if flow_st["focused"] else snap_open_720)
            if flow_st["open"]
            else snap_closed_720
        ),
    )
    monkeypatch.setattr(
        eci,
        "ocr_region",
        lambda snap, _reg=None: (
            (
                [
                    OCRTextBox("群公告", Rect(456.0, 92.0, 48.0, 16.0), 0.99),
                    OCRTextBox("备注", Rect(456.0, 186.0, 36.0, 16.0), 0.99),
                    OCRTextBox(flow_st["remark"], Rect(456.0, 210.0, 88.0, 16.0), 0.98),
                    OCRTextBox("我在本群的昵称", Rect(456.0, 272.0, 110.0, 16.0), 0.99),
                    OCRTextBox("消息免打扰", Rect(456.0, 356.0, 80.0, 16.0), 0.99),
                ]
                if flow_st["scrolled"]
                else open_top_boxes
            )
            if snap in (snap_open_720, snap_focused_720)
            else []
        ),
    )
    monkeypatch.setattr(eci, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(eci, "get_upward_scroll_sign", lambda _w, _r: 1)
    monkeypatch.setattr(
        eci, "post_scroll", lambda _pt, _d: flow_st.__setitem__("scrolled", True)
    )
    monkeypatch.setattr(
        eci,
        "click_screen_point",
        lambda sx, sy: (
            flow_clicks.append((sx, sy))
            or (
                flow_st.__setitem__("open", True)
                if (not flow_st["open"] and sx >= 680.0 and sy <= 52.0)
                else (
                    flow_st.__setitem__("focused", True)
                    if (flow_st["open"] and sx >= 450.0 and sy >= 180.0)
                    else None
                )
            )
        ),
    )
    monkeypatch.setattr(
        eci,
        "paste_text",
        lambda txt, select_all=False: (
            flow_st.__setitem__("title", txt) or flow_st.__setitem__("remark", txt)
        ),
    )
    monkeypatch.setattr(
        eci, "press_return", lambda: flow_st.__setitem__("focused", False)
    )
    monkeypatch.setattr(
        eci,
        "press_escape",
        lambda: (flow_escapes.append(1) or flow_st.__setitem__("open", False)),
    )
    monkeypatch.setattr(
        eci, "extract_chat_title_from_header", lambda _s, _h: flow_st["title"]
    )
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    res_wide_grp = eci.edit_group_chat_info("宽侧栏项目群", group_remark="新宽侧栏备注")
    assert res_wide_grp["ok"] is True
    assert res_wide_grp["chat_name"] == "新宽侧栏备注"
    assert flow_st["open"] is False
    # Click 1 = '...' at x>=680, Click 2 = field value inside drawer at x>=450; zero clicks <436 in sidebar!
    assert all(cx >= 450.0 for cx, _ in flow_clicks)
    assert len(flow_escapes) >= 1

    # Layout failure fallback when chat_pane_x=None: _close_drawer_and_overlays presses Escape (zero <480 clicks)
    flow_clicks.clear()
    flow_escapes.clear()
    flow_st["open"] = True

    def raise_layout(_im: Image.Image):
        raise RuntimeError("synthetic layout failure")

    monkeypatch.setattr(eci, "detect_main_window_layout", raise_layout)
    eci._close_drawer_and_overlays(
        123,
        set(),
        (694.0, 26.0),
        known_open_drawer=(snap_open_720, d_scrolled_known, scrolled_boxes, False),
        chat_pane_x=None,
    )
    assert flow_clicks == []
    assert len(flow_escapes) == 1


def test_open_chat_for_contact_scrolls_sidebar_when_expected_kind_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_accessibility as wx_ax
    from conftest import make_dark_wechat_window, make_snapshot

    scrolled_calls: list[str] = []
    img = make_dark_wechat_window(900, 700, nav_x=60, sidebar_x=290, header_y=52, composer_y=550)
    snap = make_snapshot(img, window_id=1)
    monkeypatch.setattr(wx_ax, "find_chat_element_by_name", wx_ax._ORIG_FIND_CHAT_ELEMENT_BY_NAME)
    monkeypatch.setattr(wx_ax, "collect_chat_elements", wx_ax._ORIG_COLLECT_CHAT_ELEMENTS)
    monkeypatch.setattr(wx_ax, "is_routed_backend_available", lambda: True)
    monkeypatch.setattr(wx_ax, "_resolve_routed_wechat_pid", lambda: 777)
    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 777)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _p: {"window_id": 1, "bounds": snap.bounds})
    monkeypatch.setattr(wx_ax, "capture_window", lambda _w: snap)
    monkeypatch.setattr(wx_ax, "ocr_region", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        wx_ax,
        "_open_chat_via_background_sidebar_scroll",
        lambda name: scrolled_calls.append(name) or {"chat_name": name},
    )
    monkeypatch.setattr(
        wx_ax,
        "focus_and_type_search",
        lambda _n: (_ for _ in ()).throw(AssertionError("global search must not run")),
    )

    res = wx_ax.open_chat_for_contact("iclr2027 开会", expected_kind="group")
    assert res == {"chat_name": "iclr2027 开会"}
    assert scrolled_calls == ["iclr2027 开会"]


def test_modal_and_overlay_escape_pins_target_window_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import make_snapshot
    import wechat_mcp.wechat_input as wx_in

    escape_targets: list[tuple[int, int] | None] = []
    monkeypatch.setattr(
        eci,
        "press_escape",
        lambda: escape_targets.append(getattr(wx_in._INPUT_STATE, "pinned_target", None)),
    )
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    modal_img = Image.new("RGB", (320, 200), (42, 42, 44))
    modal_win = {
        "window_id": 77,
        "title": "",
        "layer": 3,
        "bounds": Rect(300, 200, 320, 200),
    }
    modal_snap = WindowSnapshot(77, "", modal_win["bounds"], None, modal_img)
    monkeypatch.setattr(eci, "capture_window", lambda _w: modal_snap)
    monkeypatch.setattr(
        eci,
        "ocr_region",
        lambda _s, _r=None: [
            OCRTextBox("修改群聊名称？", Rect(30.0, 24.0, 140.0, 18.0), 0.99)
        ],
    )

    with pytest.raises(ChatInfoEditError) as exc_info:
        eci._handle_new_modal_dialog(
            555,
            modal_win,
            value="Nope",
            forbid_group_name=True,
        )
    assert exc_info.value.error_code == "safety_abort_group_name"
    assert escape_targets == [(555, 77)]

    # _close_drawer_and_overlays: layer=21 menu keeps existing keyboard host (None override),
    # layer=3 modal pins wid=88, and overlay drawer close pins wid=99.
    escape_targets.clear()
    overlay_rounds = [
        [{"window_id": 66, "title": "", "layer": 21, "bounds": Rect(400, 200, 140, 120)}],
        [{"window_id": 88, "title": "", "layer": 3, "bounds": Rect(320, 180, 300, 220)}],
        [],
    ]
    monkeypatch.setattr(
        eci,
        "list_wechat_overlay_windows",
        lambda *_a, **_kw: overlay_rounds.pop(0) if overlay_rounds else [],
    )
    ov_drawer_img = Image.new("RGB", (300, 600), (42, 42, 44))
    ov_drawer_snap = make_snapshot(ov_drawer_img, window_id=99)
    open_calls = {"n": 0}

    def fake_capture_open_drawer(*_a, **_kw):
        open_calls["n"] += 1
        if open_calls["n"] == 1:
            return (
                ov_drawer_snap,
                Rect(0.0, 0.0, 300.0, 600.0),
                [OCRTextBox("聊天信息 (8)", Rect(90.0, 16.0, 96.0, 18.0), 0.99)],
                True,
            )
        return None

    monkeypatch.setattr(eci, "_capture_open_drawer", fake_capture_open_drawer)
    eci._close_drawer_and_overlays(555, set(), (800.0, 26.0))
    assert escape_targets == [None, (555, 88), (555, 99)]

    # WeChat 4.2.1 254pt contact drawer: 'Add' caption at y=110 (2pt higher than 'Leo' at y=112)
    # must NEVER be selected over slot-0 contact 'Leo' at x=850..874.
    d_254 = Rect(826.0, 0.0, 254.0, 1080.0)
    av_lx, av_ly = eci.locate_drawer_first_member_avatar(
        Image.new("RGB", (1080, 1080), (30, 30, 31)),
        d_254,
        [
            OCRTextBox("Add", Rect(898.0, 110.0, 26.0, 10.0), 0.99),
            OCRTextBox("Leo", Rect(850.0, 112.0, 24.0, 10.0), 0.99),
            OCRTextBox("Search Chat History", Rect(838.0, 160.0, 118.0, 14.0), 0.99),
        ],
    )
    assert 850.0 <= av_lx <= 875.0
    assert 80.0 <= av_ly <= 94.0

    # Layer-3 overlay Chat Info drawer in _scroll_and_edit_group_field must pin target_window_context
    # to f_snap.window_id (88) so typing/Return never leaks back to main_wid (1).
    field_targets: list[tuple[int, int] | None] = []
    ov_field_snap = WindowSnapshot(
        88,
        "",
        Rect(700.0, 100.0, 280.0, 600.0),
        None,
        Image.new("RGB", (280, 600), (42, 42, 44)),
    )
    monkeypatch.setattr(
        eci,
        "_scroll_container_to_field",
        lambda *_a, **_kw: (
            ov_field_snap,
            Rect(0.0, 0.0, 280.0, 600.0),
            [],
            (120.0, 240.0),
            "OldRemark",
        ),
    )
    monkeypatch.setattr(
        eci,
        "_edit_field_at_point",
        lambda *_a, **_kw: field_targets.append(
            getattr(wx_in._INPUT_STATE, "pinned_target", None)
        )
        or True,
    )
    monkeypatch.setattr(
        eci,
        "_capture_open_drawer",
        lambda *_a, **_kw: (
            ov_field_snap,
            Rect(0.0, 0.0, 280.0, 600.0),
            [
                OCRTextBox("备注", Rect(20.0, 210.0, 40.0, 16.0), 0.99),
                OCRTextBox("NewRemark", Rect(20.0, 234.0, 100.0, 16.0), 0.99),
            ],
            True,
        ),
    )
    eci._scroll_and_edit_group_field(
        555,
        set(),
        "NewRemark",
        target_labels=eci._GROUP_REMARK_LABELS,
        placeholder_phrases=eci._GROUP_REMARK_PLACEHOLDERS,
    )
    assert field_targets == [(555, 88)]


def test_detect_embedded_drawer_rect_inside_4pane_docked_split_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.edit_chat_info_utils as eci
    from wechat_mcp.wechat_vision import detect_main_window_layout

    img = Image.new("RGB", (1332, 687), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, 59, 686), fill=(46, 46, 46))
    draw.rectangle((60, 0, 299, 686), fill=(35, 35, 36))
    draw.line((300, 0, 300, 686), fill=(54, 54, 56))
    draw.line((301, 52, 599, 52), fill=(54, 54, 56))
    draw.line((301, 487, 599, 487), fill=(54, 54, 56))
    # Embedded Chat Info drawer inside chat_pane [600..884]
    draw.rectangle((601, 0, 883, 686), fill=(38, 38, 40))
    draw.line((600, 0, 600, 686), fill=(58, 58, 60))
    # Splitter sash [884..887] + docked split-view panel [888..1332]
    draw.rectangle((884, 0, 887, 686), fill=(74, 74, 76))
    draw.rectangle((888, 0, 1331, 46), fill=(36, 36, 38))
    draw.rectangle((888, 47, 1331, 686), fill=(240, 240, 242))

    lay = detect_main_window_layout(img)
    assert lay.docked_panel is not None
    assert abs(lay.chat_pane.right - 884.0) <= 2.0

    bounds = Rect(0.0, 0.0, 1332.0, 687.0)
    snap = WindowSnapshot(1, "Weixin", bounds, None, img)
    boxes = [
        OCRTextBox("Chat Info (8)", Rect(690.0, 18.0, 96.0, 18.0), 0.99),
        OCRTextBox("Remark", Rect(620.0, 260.0, 56.0, 16.0), 0.99),
        OCRTextBox("Docked Article Title", Rect(920.0, 90.0, 180.0, 20.0), 0.99),
    ]
    d_rect = detect_embedded_drawer_rect(
        img,
        bounds,
        boxes,
        chat_pane_x=lay.chat_pane.x,
        chat_pane_right=lay.chat_pane.right,
    )
    assert d_rect is not None
    assert abs(d_rect.x - 600.0) <= 2.0
    assert abs(d_rect.right - 884.0) <= 2.0

    probed_rects: list[Rect | None] = []
    monkeypatch.setattr(eci, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        eci,
        "ocr_region",
        lambda _s, reg=None: (probed_rects.append(reg) or boxes),
    )
    opened = eci._capture_open_drawer(
        111,
        set(),
        main_snap=snap,
        chat_pane_x=lay.chat_pane.x,
        chat_pane_right=lay.chat_pane.right,
    )
    assert opened is not None
    _, o_rect, o_boxes, is_ov = opened
    assert is_ov is False
    assert abs(o_rect.x - 600.0) <= 2.0
    assert abs(o_rect.right - 884.0) <= 2.0
    assert probed_rects[0] is not None and probed_rects[0].right <= 886.0
    assert all(b.text != "Docked Article Title" for b in o_boxes)


def test_contact_and_group_inline_focus_gate_two_column_targeting_and_readback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextlib
    import wechat_mcp.edit_chat_info_utils as eci

    # 1. WeChat 4.2.2 328x566 Contact Profile Card with 'Remark' (y=176..188),
    #    missed dim 'Add Alias', and 'Moments' (y=224..240, gap=36.0) must target
    #    the right-hand value cell (x >= 145, y = 182), NEVER dead space (111.5, 206).
    card_rect = Rect(0.0, 0.0, 328.0, 566.0)
    card_boxes = [
        OCRTextBox("TestContact", Rect(96.0, 54.0, 110.0, 20.0), 0.99),
        OCRTextBox("Weixin ID: wxid_abc", Rect(96.0, 82.0, 130.0, 14.0), 0.98),
        OCRTextBox("Remark", Rect(22.0, 176.0, 52.0, 12.0), 0.99),
        OCRTextBox("Moments", Rect(22.0, 224.0, 60.0, 16.0), 0.99),
        OCRTextBox("Messages", Rect(118.0, 492.0, 74.0, 18.0), 0.99),
    ]
    for style in ("two_column", "auto"):
        loc = locate_drawer_field_value_target(
            card_boxes,
            card_rect,
            eci._CONTACT_REMARK_LABELS,
            eci._CONTACT_REMARK_PLACEHOLDERS,
            layout_style=style,
        )
        assert loc is not None
        (lx, ly), _, cur_val = loc
        assert lx >= 145.0
        assert abs(ly - 182.0) <= 1.0
        assert cur_val == ""

    # 2. Safety gate on edit_contact_info: when clicking Remark fails to activate an
    #    inline editor (no #07C160 focus ring / no pixel change) and no Edit Contact
    #    menu exists, ZERO paste_text / clear_focused_text / press_return calls occur!
    card_win = {
        "window_id": 321,
        "title": "",
        "layer": 0,
        "bounds": Rect(420.0, 180.0, 328.0, 566.0),
    }
    static_card_snap = WindowSnapshot(
        321, "", card_win["bounds"], None, Image.new("RGB", (328, 566), (34, 34, 36))
    )
    main_img = make_dark_wechat_window(888, 687, nav_x=60, sidebar_x=300, header_y=52, composer_y=487)
    main_snap = WindowSnapshot(1, "Weixin", Rect(0.0, 0.0, 888.0, 687.0), None, main_img)
    pasted: list[str] = []
    cleared: list[int] = []
    returns: list[int] = []
    clicks: list[tuple[float, float]] = []

    cur_title = {"name": "TestContact"}
    monkeypatch.setattr(eci, "activate_wechat", lambda: 123)
    monkeypatch.setattr(eci, "get_current_chat_name", lambda: cur_title["name"])
    monkeypatch.setattr(
        eci,
        "open_chat_for_contact",
        lambda name, **_kw: {"ok": True, "chat_name": name},
    )
    monkeypatch.setattr(
        eci,
        "require_foreground_session",
        lambda *_a, **_kw: contextlib.nullcontext(),
    )
    monkeypatch.setattr(
        eci,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "title": "Weixin", "bounds": main_snap.bounds},
    )
    monkeypatch.setattr(
        eci,
        "_ensure_matching_drawer_kind",
        lambda *_a, **_kw: (
            main_snap,
            Rect(604.0, 0.0, 284.0, 687.0),
            [],
            False,
            (864.0, 26.0),
        ),
    )
    monkeypatch.setattr(
        eci,
        "_open_contact_profile_or_edit_form",
        lambda *_a, **_kw: (static_card_snap, card_rect, card_boxes, False),
    )
    monkeypatch.setattr(
        eci,
        "list_wechat_overlay_windows",
        lambda _pid, **kw: (
            [] if 321 in kw.get("exclude_window_ids", set()) else [card_win]
        ),
    )
    monkeypatch.setattr(
        eci,
        "capture_window",
        lambda win: static_card_snap if win["window_id"] == 321 else main_snap,
    )
    monkeypatch.setattr(
        eci,
        "ocr_region",
        lambda snap, _reg=None: card_boxes if snap.window_id == 321 else [],
    )
    monkeypatch.setattr(eci, "_close_drawer_and_overlays", lambda *_a, **_kw: main_snap)
    monkeypatch.setattr(eci, "click_screen_point", lambda x, y: clicks.append((x, y)))
    monkeypatch.setattr(eci, "paste_text", lambda txt, select_all=False: pasted.append(txt))
    monkeypatch.setattr(eci, "clear_focused_text", lambda: cleared.append(1))
    monkeypatch.setattr(eci, "press_return", lambda: returns.append(1))
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)

    with pytest.raises(ChatInfoEditError) as unfoc_contact:
        eci.edit_contact_info("TestContact", remark="DO_NOT_SEND_TO_CHAT")
    assert unfoc_contact.value.error_code == "inline_editor_not_focused"
    assert pasted == []
    assert cleared == []
    assert returns == []

    # 3. Safety gate on edit_group_chat_info: dead click with static drawer also aborts
    #    with ZERO paste_text / press_return calls!
    cur_title["name"] = "TestGroup"
    grp_boxes = [
        OCRTextBox("Chat Info (12)", Rect(690.0, 18.0, 96.0, 18.0), 0.99),
        OCRTextBox("Remark", Rect(624.0, 310.0, 54.0, 16.0), 0.99),
    ]
    monkeypatch.setattr(
        eci,
        "_ensure_matching_drawer_kind",
        lambda *_a, **_kw: (
            main_snap,
            Rect(604.0, 0.0, 284.0, 687.0),
            grp_boxes,
            False,
            (864.0, 26.0),
        ),
    )
    monkeypatch.setattr(
        eci,
        "_scroll_container_to_field",
        lambda *_a, **_kw: (
            main_snap,
            Rect(604.0, 0.0, 284.0, 687.0),
            grp_boxes,
            (720.0, 318.0),
            "",
        ),
    )
    with pytest.raises(ChatInfoEditError) as unfoc_grp:
        eci.edit_group_chat_info("TestGroup", group_remark="DO_NOT_SEND_TO_GROUP")
    assert unfoc_grp.value.error_code == "inline_editor_not_focused"
    assert pasted == []
    assert returns == []

    # 4. Read-back persistence failure on edit_contact_info: focus ring activates,
    #    paste + Return run, but post-commit OCR still shows empty Remark -> raises edit_verification_failed!
    cur_title["name"] = "TestContact"
    focused_card_img = static_card_snap.image_1x.copy()
    ImageDraw.Draw(focused_card_img).rectangle(
        (120, 168, 304, 196), outline=(7, 193, 96), width=2
    )
    focused_card_snap = WindowSnapshot(
        321, "", card_win["bounds"], None, focused_card_img
    )
    focus_state = {"active": False}
    monkeypatch.setattr(
        eci,
        "click_screen_point",
        lambda x, y: (clicks.append((x, y)) or focus_state.__setitem__("active", True)),
    )
    monkeypatch.setattr(
        eci,
        "press_return",
        lambda: (returns.append(1) or focus_state.__setitem__("active", False)),
    )
    monkeypatch.setattr(
        eci,
        "capture_window",
        lambda win: (
            (focused_card_snap if focus_state["active"] else static_card_snap)
            if win["window_id"] == 321
            else main_snap
        ),
    )
    with pytest.raises(ChatInfoEditError) as unpersisted_exc:
        eci.edit_contact_info("TestContact", remark="UnpersistedAlias")
    assert unpersisted_exc.value.error_code == "edit_verification_failed"

    # 5. Honest _read_updated_chat_title: when chat_header is None or header OCR returns None,
    #    never fabricates norm_remark!
    blank_snap = WindowSnapshot(
        1, "Weixin", Rect(0.0, 0.0, 888.0, 687.0), None, Image.new("RGB", (888, 687), (25, 25, 25))
    )
    assert (
        eci._read_updated_chat_title(
            123, "OriginalName", "NewAlias", closed_snap=blank_snap
        )
        == "OriginalName"
    )
    monkeypatch.setattr(eci, "extract_chat_title_from_header", lambda *_a: None)
    assert (
        eci._read_updated_chat_title(
            123, "OriginalName", "NewAlias", closed_snap=main_snap
        )
        == "OriginalName"
    )


def test_scrollbar_fade_exclusion_and_profile_card_modal_escalation_on_unfocused_inline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import contextlib

    def _mk_box(text: str, x: float, y: float, w: float, h: float) -> OCRTextBox:
        return OCRTextBox(text=text, rect=Rect(x, y, w, h), confidence=0.99)

    # 1. Rightmost 18pt overlay scrollbar fade must NOT trick `_detect_inline_editor_active`!
    c_rect = Rect(0.0, 0.0, 290.0, 460.0)
    lbl = _mk_box("Group Name", 24.0, 140.0, 90.0, 16.0)
    before_im = Image.new("RGB", (290, 460), (36, 36, 38))
    # Paint bright overlay scrollbar inside `[274..286]` (`right - 16 .. right - 4`)
    ImageDraw.Draw(before_im).rectangle((276, 120, 285, 200), fill=(150, 150, 155))
    after_im = Image.new("RGB", (290, 460), (36, 36, 38))  # scrollbar faded out, zero focus ring
    s_before = WindowSnapshot(50, "", c_rect, None, before_im)
    s_after = WindowSnapshot(50, "", c_rect, None, after_im)
    assert (
        eci._detect_inline_editor_active(
            s_before,
            s_after,
            c_rect,
            135.0,
            165.0,
            label_box=lbl,
            is_multiline=False,
        )
        is False
    )

    # 2. Contact Profile Card inline focus failure -> `'...' -> Edit Contact` modal escalation:
    #    - pins `target_window_context` to `menu_wid` (`wid=710`) when clicking `'Edit Contact'`;
    #    - ignores the still-open non-modal `card_snap` (`wid=700`) on poll #1 and waits for
    #      `has_confirm=True` modal (`wid=720`) on poll #2;
    #    - propagates `is_modal_form=True` back to `edit_contact_info` so `OK` is clicked!
    main_im = make_dark_wechat_window(888, 687)
    drawer_rect = Rect(600.0, 52.0, 288.0, 635.0)
    ImageDraw.Draw(main_im).rectangle((600, 52, 887, 686), fill=(36, 36, 38))
    ImageDraw.Draw(main_im).rectangle((624, 82, 668, 126), fill=(120, 150, 190))
    main_win = {"window_id": 1, "title": "Weixin", "bounds": Rect(0.0, 0.0, 888.0, 687.0)}
    card_win = {"window_id": 700, "title": "", "layer": 3, "bounds": Rect(300.0, 150.0, 340.0, 460.0)}
    menu_win = {"window_id": 710, "title": "", "layer": 3, "bounds": Rect(500.0, 180.0, 130.0, 60.0)}
    modal_win = {"window_id": 720, "title": "", "layer": 3, "bounds": Rect(280.0, 140.0, 380.0, 440.0)}

    card_im = Image.new("RGB", (340, 460), (38, 38, 40))
    ImageDraw.Draw(card_im).ellipse((302, 16, 326, 36), outline=(210, 210, 215))
    menu_im = Image.new("RGB", (130, 60), (48, 48, 52))
    modal_im = Image.new("RGB", (380, 440), (40, 40, 42))

    state = {
        "card_open": False,
        "menu_open": False,
        "modal_polls": 0,
        "modal_ready": False,
        "pinned_clicks": [],
        "typed": [],
        "ok_clicked": False,
    }
    active_pinned: list[int] = []
    passive_depth = {"n": 0}

    @contextlib.contextmanager
    def spy_target_ctx(_pid: int, wid: int):
        active_pinned.append(int(wid))
        try:
            yield
        finally:
            active_pinned.pop()

    @contextlib.contextmanager
    def spy_passive_ctx():
        passive_depth["n"] += 1
        try:
            yield
        finally:
            passive_depth["n"] -= 1

    monkeypatch.setattr(eci, "activate_wechat", lambda: 80432)
    monkeypatch.setattr(eci, "get_current_chat_name", lambda: "Leo")
    monkeypatch.setattr(eci, "require_foreground_session", lambda *_a, **_k: contextlib.nullcontext())
    monkeypatch.setattr(eci, "target_window_context", spy_target_ctx)
    monkeypatch.setattr(eci, "passive_click_context", spy_passive_ctx)
    monkeypatch.setattr(eci, "_is_main_chat_composer_focused", lambda *_a, **_k: False)
    monkeypatch.setattr(eci.time, "sleep", lambda _s: None)
    monkeypatch.setattr(eci, "press_escape", lambda: None)
    monkeypatch.setattr(eci, "press_return", lambda: None)
    monkeypatch.setattr(eci, "_write_or_clear_input", lambda v: state["typed"].append(v))
    monkeypatch.setattr(eci, "find_main_wechat_window", lambda _p: main_win)
    monkeypatch.setattr(
        eci,
        "find_wechat_window_by_id",
        lambda _p, wid: {1: main_win, 700: card_win, 710: menu_win, 720: modal_win}.get(int(wid)),
    )

    def fake_list_overlays(_p: int, **kw):
        excl = kw.get("exclude_window_ids", set())
        out = []
        if state["card_open"] and 700 not in excl and kw.get("min_height", 0) <= 460:
            out.append(card_win)
        if state["menu_open"] and 710 not in excl and kw.get("min_height", 0) <= 60:
            out.append(menu_win)
        if state["modal_ready"]:
            state["modal_polls"] += 1
            # Poll #1: only original card (700) is visible; Poll #2+: modal (720) renders!
            if state["modal_polls"] >= 2 and 720 not in excl:
                out.append(modal_win)
        return out

    monkeypatch.setattr(eci, "list_wechat_overlay_windows", fake_list_overlays)
    monkeypatch.setattr(
        eci,
        "capture_window",
        lambda w: WindowSnapshot(
            int(w["window_id"]),
            w.get("title", ""),
            w["bounds"],
            None,
            {1: main_im, 700: card_im, 710: menu_im, 720: modal_im}[int(w["window_id"])],
        ),
    )
    monkeypatch.setattr(
        eci,
        "_open_chat_info_drawer",
        lambda *_a, **_k: (
            WindowSnapshot(1, "Weixin", main_win["bounds"], None, main_im),
            drawer_rect,
            [
                _mk_box("Chat Info", 624.0, 62.0, 80.0, 16.0),
                _mk_box("Leo", 620.0, 132.0, 36.0, 14.0),
                _mk_box("Clear Chat History", 624.0, 420.0, 140.0, 16.0),
            ],
            False,
            (866.0, 26.0),
        ),
    )
    monkeypatch.setattr(eci, "_close_drawer_and_overlays", lambda *_a, **_k: None)
    monkeypatch.setattr(
        eci,
        "_read_updated_chat_title",
        lambda *_a, **_k: "LeoAlias",
    )

    def fake_ocr(snap: WindowSnapshot, *_a, **_k):
        if snap.window_id == 700:
            return [
                _mk_box("Leo", 92.0, 48.0, 50.0, 18.0),
                _mk_box("Weixin ID: leo_wx", 92.0, 74.0, 120.0, 14.0),
                _mk_box("Remark", 24.0, 174.0, 58.0, 16.0),
                _mk_box(
                    "LeoAlias" if state["ok_clicked"] else "Add Alias",
                    136.0,
                    174.0,
                    80.0,
                    16.0,
                ),
                _mk_box("Messages", 58.0, 396.0, 72.0, 16.0),
            ]
        if snap.window_id == 710:
            return [_mk_box("Edit Contact", 18.0, 20.0, 92.0, 16.0)]
        if snap.window_id == 720:
            return [
                _mk_box("Edit Contact", 130.0, 20.0, 110.0, 18.0),
                _mk_box("Remark", 28.0, 88.0, 60.0, 16.0),
                _mk_box("Add remark", 32.0, 118.0, 90.0, 16.0),
                _mk_box("Cancel", 190.0, 392.0, 64.0, 22.0),
                _mk_box("OK", 280.0, 392.0, 64.0, 22.0),
            ]
        return [_mk_box("LeoAlias", 340.0, 18.0, 80.0, 18.0)]

    monkeypatch.setattr(eci, "ocr_region", fake_ocr)

    def fake_click(sx: float, sy: float) -> None:
        cur_pin = active_pinned[-1] if active_pinned else 0
        state["pinned_clicks"].append((cur_pin, round(sx, 1), round(sy, 1)))
        if not state["card_open"] and sx >= 600.0:
            state["card_open"] = True
        elif state["card_open"] and not state["menu_open"] and sy < 200.0 and sx >= 580.0:
            state["menu_open"] = True
        elif state["menu_open"] and menu_win["bounds"].contains_point(sx, sy):
            assert cur_pin == 710, f"Expected menu click pinned to wid=710, got {cur_pin}"
            assert passive_depth["n"] >= 1, "Menu item click must use passive_click_context()"
            state["menu_open"] = False
            state["modal_ready"] = True
        elif state["modal_ready"] and cur_pin == 720 and sy >= 140.0 + 360.0:
            state["ok_clicked"] = True

    monkeypatch.setattr(eci, "click_screen_point", fake_click)

    res = eci.edit_contact_info("Leo", remark="LeoAlias")
    assert res["ok"] is True
    assert state["modal_polls"] >= 2
    assert state["typed"] == ["LeoAlias"]
    assert state["ok_clicked"] is True







