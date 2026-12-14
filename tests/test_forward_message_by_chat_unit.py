from __future__ import annotations

from contextlib import contextmanager
from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot, paint_text_box
import wechat_mcp.forward_message_by_chat_utils as fwd_mod
from wechat_mcp.forward_message_by_chat_utils import (
    ForwardCandidate,
    ForwardMessageError,
    ForwardMenuVerdict,
    classify_forward_context_menu,
    compute_forward_right_click_point,
    detect_session_picker_layout,
    extract_picker_left_rows,
    forward_message_from_open_chat,
    inspect_picker_right_pane,
    locate_visible_forward_candidates,
    score_forward_candidate,
    validate_forward_arguments,
)
import wechat_mcp.wechat_vision as wx_vis
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


@contextmanager
def _noop_pasteboard():
    yield object()


def assert_win_dict(target_win: object) -> None:
    assert isinstance(target_win, dict)
    assert "bounds" in target_win and "window_id" in target_win


def _make_picker_snapshot(
    width: int = 744,
    height: int = 560,
    split_x: int = 344,
    *,
    light: bool = False,
    checked_ys: tuple[int, ...] = (),
    green_avatar_ys: tuple[int, ...] = (),
    send_green: bool = False,
    send_rect: tuple[int, int, int, int] | None = None,
    window_id: int = 202,
    bounds_xy: tuple[float, float] = (200.0, 140.0),
) -> WindowSnapshot:
    bg_left = (247, 247, 247) if light else (30, 30, 31)
    bg_right = (255, 255, 255) if light else (35, 35, 37)
    div_rgb = (224, 224, 224) if light else (56, 56, 58)

    img = Image.new("RGB", (width, height), bg_left)
    draw = ImageDraw.Draw(img)
    draw.rectangle((split_x + 1, 0, width - 1, height - 1), fill=bg_right)
    draw.line((split_x, 0, split_x, height - 1), fill=div_rgb)

    for cy in checked_ys:
        draw.ellipse((12, cy - 8, 28, cy + 8), fill=(7, 193, 96))

    # Simulate File Transfer's green folder avatar at x in [42..72], strictly right of checkbox
    for cy in green_avatar_ys:
        draw.rectangle((42, cy - 15, 72, cy + 15), fill=(7, 193, 96))

    eff_send = send_rect or (width - 108, height - 46, width - 24, height - 16)
    btn_fill = (7, 193, 96) if send_green else ((230, 230, 230) if light else (58, 58, 60))
    draw.rectangle(eff_send, fill=btn_fill)
    cancel_rect = (eff_send[0] - 96, eff_send[1], eff_send[0] - 14, eff_send[3])
    draw.rectangle(cancel_rect, fill=(235, 235, 235) if light else (52, 52, 54))

    snap = make_snapshot(img, window_id=window_id, title="Weixin")
    return WindowSnapshot(
        window_id=window_id,
        title="Weixin",
        bounds=Rect(bounds_xy[0], bounds_xy[1], float(width), float(height)),
        cg_image=snap.cg_image,
        image_1x=img,
    )


def test_validate_forward_arguments_dedup_and_guards() -> None:
    req = validate_forward_arguments(
        to_chat_name=["File Transfer", "文件传输助手", "檔案傳輸助手", "Alice", "alice"],
        from_chat_name="  Lab Group  ",
        query="  quarterly.pdf ",
        message_type="file",
        sender="OTHER",
        occurrence=2,
        leave_message="  Please check  ",
        confirm_forward=False,
    )
    assert req.to_chat_names == ("File Transfer", "Alice")
    assert req.from_chat_name == "Lab Group"
    assert req.query == "quarterly.pdf"
    assert req.message_type == "file"
    assert req.sender == "OTHER"
    assert req.occurrence == 2
    assert req.leave_message == "Please check"
    assert req.confirm_forward is False

    with pytest.raises(ForwardMessageError) as v_err:
        validate_forward_arguments(to_chat_name="Alice", message_type="voice")
    assert v_err.value.error_code == "voice_not_forwardable"

    for bad_kwargs in (
        {"to_chat_name": ""},
        {"to_chat_name": []},
        {"to_chat_name": ["Alice", "  "]},
        {"to_chat_name": [f"User{i}" for i in range(10)]},
        {"to_chat_name": "Alice", "from_chat_name": "   "},
        {"to_chat_name": "Alice", "query": "   "},
        {"to_chat_name": "Alice", "message_type": "sticker"},
        {"to_chat_name": "Alice", "sender": "ALICE"},
        {"to_chat_name": "Alice", "occurrence": True},
        {"to_chat_name": "Alice", "occurrence": 0},
        {"to_chat_name": "Alice", "leave_message": "   "},
        {"to_chat_name": "Alice", "confirm_forward": "yes"},
    ):
        with pytest.raises(ForwardMessageError) as exc_info:
            validate_forward_arguments(**bad_kwargs)
        assert exc_info.value.error_code == "invalid_argument"


def test_list_all_wechat_cgwindows_discovers_layer0_same_title_picker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_raw = [
        {
            "kCGWindowOwnerPID": 999,
            "kCGWindowAlpha": 1.0,
            "kCGWindowNumber": 100,
            "kCGWindowName": "Weixin",
            "kCGWindowLayer": 0,
            "kCGWindowBounds": {"X": 40, "Y": 40, "Width": 1020, "Height": 700},
        },
        {
            "kCGWindowOwnerPID": 999,
            "kCGWindowAlpha": 1.0,
            "kCGWindowNumber": 202,
            "kCGWindowName": "Weixin",
            "kCGWindowLayer": 0,
            "kCGWindowBounds": {"X": 180, "Y": 120, "Width": 744, "Height": 560},
        },
        {
            "kCGWindowOwnerPID": 999,
            "kCGWindowAlpha": 1.0,
            "kCGWindowNumber": 203,
            "kCGWindowName": "微信",
            "kCGWindowLayer": 101,
            "kCGWindowBounds": {"X": 180, "Y": 120, "Width": 744, "Height": 560},
        },
    ]
    monkeypatch.setattr(
        wx_vis.Quartz, "CGWindowListCopyWindowInfo", lambda *_a: fake_raw
    )
    wins = wx_vis.list_all_wechat_cgwindows(
        999, min_width=480.0, min_height=360.0, exclude_window_ids={100}
    )
    assert [w["window_id"] for w in wins] == [202, 203]
    assert wx_vis.find_wechat_window_by_id(999, 202)["title"] == "Weixin"
    assert wx_vis.find_wechat_window_by_id(999, 9999) is None


def test_classify_forward_context_menu_trilingual_and_rejections() -> None:
    # 1x icon noise on Forward... + image sibling -> resolved_type="image", excludes Forward to WeCom
    boxes_img = [
        OCRTextBox("Copy", Rect(12, 10, 60, 18), 0.99),
        OCRTextBox("→ Forward...", Rect(12, 36, 92, 18), 0.98),
        OCRTextBox("Forward to WeCom", Rect(12, 62, 128, 18), 0.98),
        OCRTextBox("Save as...", Rect(12, 88, 80, 18), 0.99),
        OCRTextBox("Extract Text", Rect(12, 114, 96, 18), 0.99),
    ]
    v_img = classify_forward_context_menu(
        boxes_img, from_overlay_window=True, stage1_kind="text"
    )
    assert v_img.menu_detected is True
    assert v_img.forward_point == Rect(12, 36, 92, 18).center
    assert v_img.resolved_type == "image"

    # Video context menu in Simplified Chinese
    boxes_vid = [
        OCRTextBox("静音播放", Rect(12, 10, 72, 18), 0.99),
        OCRTextBox("转发...", Rect(12, 36, 64, 18), 0.99),
        OCRTextBox("收藏", Rect(12, 62, 48, 18), 0.99),
    ]
    v_vid = classify_forward_context_menu(
        boxes_vid, from_overlay_window=True, stage1_kind="image"
    )
    assert v_vid.forward_point is not None
    assert v_vid.resolved_type == "video"

    # Voice context menu -> voice_not_forwardable
    boxes_voice = [
        OCRTextBox("図 Audio to Text", Rect(12, 10, 110, 18), 0.97),
        OCRTextBox("Quote", Rect(12, 36, 60, 18), 0.99),
        OCRTextBox("Delete", Rect(12, 62, 60, 18), 0.99),
    ]
    v_voice = classify_forward_context_menu(
        boxes_voice, from_overlay_window=True, stage1_kind="text"
    )
    assert v_voice.menu_detected is True
    assert v_voice.forward_point is None
    assert v_voice.reject_code == "voice_not_forwardable"

    # Undownloaded file menu -> message_not_downloaded
    boxes_undl = [
        OCRTextBox("Download", Rect(12, 10, 78, 18), 0.99),
        OCRTextBox("Quote", Rect(12, 36, 60, 18), 0.99),
    ]
    v_undl = classify_forward_context_menu(
        boxes_undl, from_overlay_window=True, stage1_kind="file"
    )
    assert v_undl.reject_code == "message_not_downloaded"

    # Downloaded file card menu with Open in New Window + Open With + Save as... + Show in "Finder" preserves "file"
    boxes_file = [
        OCRTextBox("Open with Default App", Rect(12, 10, 148, 18), 0.99),
        OCRTextBox("Open in New Window", Rect(12, 36, 136, 18), 0.99),
        OCRTextBox("Open With", Rect(12, 62, 84, 18), 0.99),
        OCRTextBox("Copy", Rect(12, 88, 60, 18), 0.99),
        OCRTextBox("Forward...", Rect(12, 114, 84, 18), 0.99),
        OCRTextBox("Save as...", Rect(12, 140, 80, 18), 0.99),
        OCRTextBox('Show in "Finder"', Rect(12, 166, 120, 18), 0.99),
    ]
    v_file = classify_forward_context_menu(
        boxes_file, from_overlay_window=True, stage1_kind="file"
    )
    assert v_file.forward_point is not None
    assert v_file.resolved_type == "file"

    # Standard image menu containing both Edit and Open With... MUST stay "image"
    boxes_img_open_with = [
        OCRTextBox("Copy", Rect(12, 10, 60, 18), 0.99),
        OCRTextBox("Edit", Rect(12, 36, 54, 18), 0.99),
        OCRTextBox("Forward...", Rect(12, 62, 84, 18), 0.99),
        OCRTextBox("Save as…", Rect(12, 88, 80, 18), 0.99),
        OCRTextBox("Open in new window", Rect(12, 114, 136, 18), 0.99),
        OCRTextBox("Open With…", Rect(12, 140, 96, 18), 0.99),
    ]
    v_img_ow = classify_forward_context_menu(
        boxes_img_open_with, from_overlay_window=True, stage1_kind="image"
    )
    assert v_img_ow.resolved_type == "image"

    # Link/Mini-Program card menu with bare "Open" and no file-save companion stays "card"
    boxes_card_open = [
        OCRTextBox("Open", Rect(12, 10, 56, 18), 0.99),
        OCRTextBox("Forward...", Rect(12, 36, 84, 18), 0.99),
        OCRTextBox("Favorites", Rect(12, 62, 76, 18), 0.99),
    ]
    v_card_open = classify_forward_context_menu(
        boxes_card_open, from_overlay_window=True, stage1_kind="card"
    )
    assert v_card_open.resolved_type == "card"


def test_locate_visible_forward_candidates_multitype_and_right_click_points() -> None:
    img = make_dark_wechat_window(1020, 760)
    draw = ImageDraw.Draw(img)
    ma = Rect(310.0, 56.0, 710.0, 564.0)

    # 1. OTHER plain text bubble with inline URL
    draw.rectangle((370, 80, 620, 116), fill=(44, 44, 46))
    paint_text_box(img, Rect(382, 90, 224, 16), color=(220, 220, 222))

    # 2. ME green text bubble
    draw.rectangle((740, 140, 956, 176), fill=(53, 184, 96))
    paint_text_box(img, Rect(752, 150, 190, 16), color=(20, 40, 20))

    # 3. File card (left title + size + right 44x44 icon)
    draw.rectangle((710, 200, 956, 274), fill=(44, 44, 46))
    draw.rectangle((908, 212, 946, 258), fill=(210, 70, 60))

    # 4. Video thumbnail bubble with centered bright play badge + bottom-right duration
    draw.rectangle((370, 300, 530, 420), fill=(48, 62, 82))
    draw.ellipse((436, 346, 464, 374), fill=(242, 242, 242))

    # 5. Orange Red Packet card
    draw.rectangle((370, 445, 600, 520), fill=(234, 145, 68))

    snap = make_snapshot(img)
    fake_boxes = [
        OCRTextBox("See https://example.com/spec", Rect(382, 90, 224, 16), 0.99),
        OCRTextBox("Ship the release notes", Rect(752, 150, 190, 16), 0.99),
        OCRTextBox("architecture_review.pdf", Rect(722, 212, 170, 16), 0.99),
        OCRTextBox("2.4 MB", Rect(722, 242, 64, 14), 0.99),
        OCRTextBox("0:24", Rect(486, 398, 34, 14), 0.99),
        OCRTextBox("Best wishes", Rect(386, 460, 120, 16), 0.99),
        OCRTextBox("WeChat Red Packet", Rect(386, 494, 140, 14), 0.99),
    ]

    cands = locate_visible_forward_candidates(
        snap, ma, ocr_fn=lambda _s, _r: fake_boxes
    )
    kinds = [(c.kind, c.sender, c.filename_hint) for c in cands]
    assert kinds == [
        ("text", "OTHER", None),
        ("text", "ME", None),
        ("file", "ME", "architecture_review.pdf"),
        ("video", "OTHER", None),
        ("red_packet", "OTHER", None),
    ]

    file_cand = cands[2]
    assert score_forward_candidate(
        file_cand, message_type="file", sender="ME", query="architecture_review"
    ) == 3
    fx, _ = compute_forward_right_click_point(file_cand, ma)
    assert fx < file_cand.bubble_rect.right - 56.0

    vid_cand = cands[3]
    vx, vy = compute_forward_right_click_point(vid_cand, ma)
    vcx, vcy = vid_cand.bubble_rect.center
    assert (vx, vy) != (vcx, vcy) and vx < vcx and vy < vcy


@pytest.mark.parametrize(
    ("w", "h", "split_x", "light", "send_text"),
    [
        (744, 560, 344, False, "Send To (2)"),
        (744, 560, 344, True, "分别发送(2)"),
        (958, 1037, 558, False, "分別傳送 (2)"),
    ],
)
def test_picker_layout_4layer_filtering_and_green_avatar_safety(
    w: int,
    h: int,
    split_x: int,
    light: bool,
    send_text: str,
) -> None:
    # Row 1 (cy=110): File Transfer with GREEN folder avatar at x=42..72, UNCHECKED checkbox!
    # Row 2 (cy=170): Group chat with secondary subtitle "Include: Alice" (subtitle must NEVER become a row!)
    # Row 3 (cy=230): Checked contact "Bob" (green checkbox at x=12..28)
    snap = _make_picker_snapshot(
        width=w,
        height=h,
        split_x=split_x,
        light=light,
        checked_ys=(230,),
        green_avatar_ys=(110,),
        send_green=True,
    )
    boxes = [
        OCRTextBox("Search", Rect(42, 18, 56, 18), 0.99),
        OCRTextBox("Contacts", Rect(18, 68, 64, 14), 0.99),
        OCRTextBox("Create New Chat", Rect(84, 84, 120, 16), 0.99),
        OCRTextBox("File Transfer", Rect(84, 102, 110, 16), 0.99),
        OCRTextBox("Group Chats", Rect(18, 138, 86, 14), 0.99),
        OCRTextBox("Core Research (8)", Rect(84, 156, 140, 16), 0.99),
        OCRTextBox("Include: Alice", Rect(84, 176, 110, 13), 0.99),
        OCRTextBox("Bob", Rect(84, 222, 48, 16), 0.99),
        OCRTextBox("View All(12)", Rect(24, 268, 92, 15), 0.99),
        OCRTextBox("2 chat(s) selected", Rect(split_x + 24, 22, 140, 16), 0.99),
        OCRTextBox("Bob ×", Rect(split_x + 48, 88, 72, 16), 0.99),
        OCRTextBox("给朋友留言", Rect(split_x + 24, h - 92, 92, 16), 0.99),
        OCRTextBox("Cancel", Rect(w - 190, h - 38, 56, 16), 0.99),
        OCRTextBox(send_text, Rect(w - 100, h - 38, 72, 16), 0.99),
    ]
    layout = detect_session_picker_layout(snap.image_1x, boxes)
    assert abs(layout.split_x - split_x) <= 2.0

    rows, view_all = extract_picker_left_rows(snap, layout, boxes)
    assert [(r.title, r.section, r.checkbox_checked) for r in rows] == [
        ("File Transfer", "Contacts", False),
        ("Core Research (8)", "Group Chats", False),
        ("Bob", "Group Chats", True),
    ]
    assert len(view_all) == 1

    right = inspect_picker_right_pane(snap, layout, boxes)
    assert right.header_selected_count == 2
    assert right.selected_titles == ("Bob",)
    assert right.leave_message_box is not None
    assert right.cancel_box is not None
    assert right.send_button_count == 2
    assert right.send_is_green is True


def test_forward_workflow_dry_run_and_confirmed_multi_recipient(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_img = make_dark_wechat_window(1020, 700)
    draw = ImageDraw.Draw(main_img)
    draw.rectangle((720, 480, 956, 518), fill=(53, 184, 96))
    paint_text_box(main_img, Rect(734, 490, 200, 16), color=(20, 40, 20))
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin")
    ma = Rect(310.0, 56.0, 710.0, 500.0)

    menu_snap = make_snapshot(
        Image.new("RGB", (140, 120), (42, 42, 44)), window_id=301, title=""
    )
    menu_snap = WindowSnapshot(
        window_id=301,
        title="",
        bounds=Rect(760.0, 460.0, 140.0, 120.0),
        cg_image=menu_snap.cg_image,
        image_1x=menu_snap.image_1x,
    )

    state = {"picker_open": False, "selected": [], "pasted": [], "clears": 0, "escapes": 0, "clicks": []}

    def _current_picker_snap_and_boxes():
        sel = list(state["selected"])
        n = len(sel)
        last_paste = state["pasted"][-1] if state["pasted"] else ""
        checked = ()
        row_title = last_paste or "File Transfer"
        if row_title in sel:
            checked = (110,)
        psnap = _make_picker_snapshot(
            checked_ys=checked,
            send_green=(n > 0),
        )
        send_lbl = "Send" if n <= 1 else f"Send To ({n})"
        pboxes = [
            OCRTextBox("Search", Rect(42, 18, 56, 18), 0.99),
            OCRTextBox("Contacts", Rect(18, 68, 64, 14), 0.99),
            OCRTextBox(row_title, Rect(84, 102, 130, 16), 0.99),
            OCRTextBox("Attach a message", Rect(372, 468, 124, 16), 0.99),
            OCRTextBox("Cancel", Rect(552, 522, 56, 16), 0.99),
            OCRTextBox(send_lbl, Rect(644, 522, 80, 16), 0.99),
        ]
        if n > 0:
            pboxes.append(
                OCRTextBox(f"{n} chat(s) selected", Rect(372, 22, 136, 16), 0.99)
            )
            for idx_s, s_name in enumerate(sel):
                pboxes.append(
                    OCRTextBox(s_name, Rect(392, 74 + idx_s * 36, 120, 16), 0.99)
                )
        return psnap, pboxes

    monkeypatch.setattr(fwd_mod, "activate_wechat", lambda: 888)
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod, "preserve_general_pasteboard", _noop_pasteboard)
    monkeypatch.setattr(
        fwd_mod,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds},
    )
    monkeypatch.setattr(
        fwd_mod, "scroll_to_bottom", lambda _pid: (main_snap, ma, 1)
    )
    monkeypatch.setattr(
        fwd_mod,
        "_raise_window_by_id",
        lambda _pid, target_win: assert_win_dict(target_win),
    )
    monkeypatch.setattr(fwd_mod, "ensure_main_window_frontmost", lambda *_a, **_k: False)

    def _fake_all_wins(_pid: int, *, min_width: float = 40.0, min_height: float = 24.0, exclude_window_ids=frozenset()):
        wins = [{"window_id": 100, "title": "Weixin", "layer": 0, "bounds": main_snap.bounds}]
        if state["picker_open"]:
            psnap, _ = _current_picker_snap_and_boxes()
            wins.append({"window_id": 202, "title": "Weixin", "layer": 0, "bounds": psnap.bounds})
        return [
            w for w in wins
            if w["window_id"] not in exclude_window_ids
            and w["bounds"].width >= min_width
            and w["bounds"].height >= min_height
        ]

    monkeypatch.setattr(fwd_mod, "list_all_wechat_cgwindows", _fake_all_wins)
    monkeypatch.setattr(
        fwd_mod,
        "find_wechat_window_by_id",
        lambda pid, wid: next(
            (w for w in _fake_all_wins(pid, min_width=1, min_height=1) if w["window_id"] == wid),
            None,
        ),
    )
    monkeypatch.setattr(
        fwd_mod,
        "list_wechat_overlay_windows",
        lambda *_a, **_k: [{"window_id": 301, "title": "", "layer": 101, "bounds": menu_snap.bounds}],
    )

    def _fake_capture(win):
        if win["window_id"] == 100:
            return main_snap
        if win["window_id"] == 301:
            return menu_snap
        psnap, _ = _current_picker_snap_and_boxes()
        return psnap

    def _fake_ocr(snap, region=None):
        if snap.window_id == 100:
            return [OCRTextBox("Testing local image and file send", Rect(734, 490, 200, 16), 0.99)]
        if snap.window_id == 301:
            return [
                OCRTextBox("Copy", Rect(14, 14, 52, 16), 0.99),
                OCRTextBox("Forward...", Rect(14, 42, 84, 16), 0.99),
            ]
        _, pboxes = _current_picker_snap_and_boxes()
        return pboxes

    monkeypatch.setattr(fwd_mod, "capture_window", _fake_capture)
    monkeypatch.setattr(fwd_mod, "ocr_region", _fake_ocr)
    monkeypatch.setattr(fwd_mod, "right_click_screen_point", lambda sx, sy: None)
    monkeypatch.setattr(fwd_mod, "clear_focused_text", lambda: state.__setitem__("clears", state["clears"] + 1))
    monkeypatch.setattr(fwd_mod, "paste_text", lambda txt, select_all=False: state["pasted"].append(txt))
    monkeypatch.setattr(fwd_mod, "press_escape", lambda: state.__setitem__("escapes", state["escapes"] + 1))

    def _fake_click(sx: float, sy: float) -> None:
        state["clicks"].append((sx, sy))
        # Forward... menu item click
        if 760.0 <= sx <= 900.0 and 490.0 <= sy <= 525.0 and not state["picker_open"]:
            state["picker_open"] = True
            return
        if state["picker_open"]:
            lx, ly = sx - 200.0, sy - 140.0
            # Left row click
            if 70.0 <= lx <= 330.0 and 92.0 <= ly <= 126.0:
                cur = state["pasted"][-1]
                if cur not in state["selected"]:
                    state["selected"].append(cur)
                return
            # Cancel button click
            if 540.0 <= lx <= 620.0 and 510.0 <= ly <= 548.0:
                state["picker_open"] = False
                return
            # Send button click
            if 634.0 <= lx <= 734.0 and 510.0 <= ly <= 548.0:
                state["picker_open"] = False
                return

    monkeypatch.setattr(fwd_mod, "click_screen_point", _fake_click)

    # 1. Dry-run with 2 recipients: never presses Escape during search, clicks Cancel, does NOT click Send
    req_dry = validate_forward_arguments(
        to_chat_name=["File Transfer", "Alice"],
        from_chat_name="File Transfer",
        query="Testing local image",
        confirm_forward=False,
    )
    res_dry = forward_message_from_open_chat(
        resolved_from_chat="File Transfer", req=req_dry
    )
    assert res_dry["ok"] is True
    assert res_dry["status"] == "dry_run"
    assert res_dry["forwarded"] is False
    assert res_dry["dry_run"] is True
    assert res_dry["to_chat_names"] == ["File Transfer", "Alice"]
    assert state["escapes"] == 0
    assert state["clears"] == 2
    assert state["picker_open"] is False

    # 2. Confirmed run with leave_message: pastes leave_message without Return and clicks green Send To (2)
    state["selected"].clear()
    state["pasted"].clear()
    state["clears"] = 0
    req_real = validate_forward_arguments(
        to_chat_name=["File Transfer", "Alice"],
        from_chat_name="File Transfer",
        query="Testing local image",
        leave_message="Here is the test result",
        confirm_forward=True,
    )
    res_real = forward_message_from_open_chat(
        resolved_from_chat="File Transfer", req=req_real
    )
    assert res_real["ok"] is True
    assert res_real["status"] == "forwarded"
    assert res_real["forwarded"] is True
    assert res_real["dry_run"] is False
    assert res_real["leave_message"] == "Here is the test result"
    assert state["pasted"] == ["File Transfer", "Alice", "Here is the test result"]
    assert state["picker_open"] is False


def test_forward_alert_modals_and_ambiguous_recipient_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_img = make_dark_wechat_window(1020, 700)
    draw = ImageDraw.Draw(main_img)
    draw.rectangle((720, 480, 956, 518), fill=(53, 184, 96))
    paint_text_box(main_img, Rect(734, 490, 200, 16), color=(20, 40, 20))
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin")
    ma = Rect(310.0, 56.0, 710.0, 500.0)

    alert_img = Image.new("RGB", (360, 160), (42, 42, 44))
    alert_snap = WindowSnapshot(
        window_id=404,
        title="",
        bounds=Rect(360.0, 260.0, 360.0, 160.0),
        cg_image=make_snapshot(alert_img).cg_image,
        image_1x=alert_img,
    )
    alert_state = {"open": False}

    monkeypatch.setattr(fwd_mod, "activate_wechat", lambda: 888)
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod, "preserve_general_pasteboard", _noop_pasteboard)
    monkeypatch.setattr(
        fwd_mod,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds},
    )
    monkeypatch.setattr(fwd_mod, "scroll_to_bottom", lambda _pid: (main_snap, ma, 1))
    monkeypatch.setattr(fwd_mod, "ensure_main_window_frontmost", lambda *_a, **_k: False)
    monkeypatch.setattr(
        fwd_mod,
        "_capture_forward_context_menu",
        lambda *_a, **_k: ForwardMenuVerdict(
            menu_detected=True, forward_point=(800.0, 500.0), resolved_type="file"
        ),
    )
    monkeypatch.setattr(fwd_mod, "right_click_screen_point", lambda *_a: None)

    def _click_open_or_close(sx: float, sy: float) -> None:
        if (sx, sy) == (800.0, 500.0):
            alert_state["open"] = True
        else:
            alert_state["open"] = False

    monkeypatch.setattr(fwd_mod, "click_screen_point", _click_open_or_close)
    monkeypatch.setattr(
        fwd_mod,
        "list_all_wechat_cgwindows",
        lambda _pid, *, min_width=40.0, min_height=24.0, exclude_window_ids=frozenset(): [
            w
            for w in (
                [{"window_id": 100, "title": "Weixin", "layer": 0, "bounds": main_snap.bounds}]
                + (
                    [{"window_id": 404, "title": "", "layer": 101, "bounds": alert_snap.bounds}]
                    if alert_state["open"]
                    else []
                )
            )
            if w["window_id"] not in exclude_window_ids
        ],
    )
    monkeypatch.setattr(
        fwd_mod,
        "capture_window",
        lambda win: main_snap if win["window_id"] == 100 else alert_snap,
    )
    monkeypatch.setattr(
        fwd_mod,
        "ocr_region",
        lambda snap, region=None: (
            [OCRTextBox("quarterly.pdf", Rect(734, 490, 200, 16), 0.99)]
            if snap.window_id == 100
            else [
                OCRTextBox(
                    "Unable to forward because content has not been downloaded. Try again later.",
                    Rect(24, 36, 310, 36),
                    0.99,
                ),
                OCRTextBox("OK", Rect(160, 118, 40, 20), 0.99),
            ]
        ),
    )

    req = validate_forward_arguments(
        to_chat_name="File Transfer",
        from_chat_name="File Transfer",
        query="quarterly.pdf",
    )
    with pytest.raises(ForwardMessageError) as exc_info:
        forward_message_from_open_chat(resolved_from_chat="File Transfer", req=req)
    assert exc_info.value.error_code == "message_not_downloaded"
    assert alert_state["open"] is False


def test_ambiguous_recipient_and_toggle_uncheck_guard_and_finally_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_img = make_dark_wechat_window(1020, 700)
    draw = ImageDraw.Draw(main_img)
    draw.rectangle((720, 480, 956, 518), fill=(53, 184, 96))
    paint_text_box(main_img, Rect(734, 490, 200, 16), color=(20, 40, 20))
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin")
    ma = Rect(310.0, 56.0, 710.0, 500.0)

    state = {"picker_open": True, "row_clicks": 0, "mode": "ambiguous"}

    monkeypatch.setattr(fwd_mod, "activate_wechat", lambda: 888)
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod, "preserve_general_pasteboard", _noop_pasteboard)
    monkeypatch.setattr(
        fwd_mod,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds},
    )
    monkeypatch.setattr(fwd_mod, "scroll_to_bottom", lambda _pid: (main_snap, ma, 1))
    monkeypatch.setattr(
        fwd_mod,
        "_raise_window_by_id",
        lambda _pid, target_win: assert_win_dict(target_win),
    )
    monkeypatch.setattr(fwd_mod, "ensure_main_window_frontmost", lambda *_a, **_k: False)
    monkeypatch.setattr(fwd_mod, "right_click_screen_point", lambda *_a: None)
    monkeypatch.setattr(fwd_mod, "clear_focused_text", lambda: None)
    monkeypatch.setattr(fwd_mod, "paste_text", lambda *_a, **_k: None)
    monkeypatch.setattr(fwd_mod, "press_escape", lambda: state.__setitem__("picker_open", False))
    monkeypatch.setattr(
        fwd_mod,
        "_capture_forward_context_menu",
        lambda *_a, **_k: ForwardMenuVerdict(
            menu_detected=True, forward_point=(800.0, 500.0), resolved_type="text"
        ),
    )

    def _picker_snap():
        return _make_picker_snapshot(
            checked_ys=(110,) if state["mode"] == "already_checked" else (),
            send_green=(state["mode"] == "already_checked"),
        )

    def _fake_wins(_pid: int, *, min_width=40.0, min_height=24.0, exclude_window_ids=frozenset()):
        wins = [{"window_id": 100, "title": "Weixin", "layer": 0, "bounds": main_snap.bounds}]
        if state["picker_open"]:
            ps = _picker_snap()
            wins.append({"window_id": 202, "title": "Weixin", "layer": 0, "bounds": ps.bounds})
        return [w for w in wins if w["window_id"] not in exclude_window_ids]

    monkeypatch.setattr(fwd_mod, "list_all_wechat_cgwindows", _fake_wins)
    monkeypatch.setattr(
        fwd_mod,
        "find_wechat_window_by_id",
        lambda pid, wid: next((w for w in _fake_wins(pid) if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(
        fwd_mod,
        "capture_window",
        lambda win: main_snap if win["window_id"] == 100 else _picker_snap(),
    )

    def _fake_ocr(snap, region=None):
        if snap.window_id == 100:
            return [OCRTextBox("Hello world", Rect(734, 490, 200, 16), 0.99)]
        if state["mode"] == "ambiguous":
            return [
                OCRTextBox("Search", Rect(42, 18, 56, 18), 0.99),
                OCRTextBox("Contacts", Rect(18, 68, 64, 14), 0.99),
                OCRTextBox("Alpha", Rect(84, 102, 80, 16), 0.99),
                OCRTextBox("Group Chats", Rect(18, 148, 86, 14), 0.99),
                OCRTextBox("Alpha", Rect(84, 178, 80, 16), 0.99),
                OCRTextBox("Cancel", Rect(552, 522, 56, 16), 0.99),
                OCRTextBox("Send", Rect(644, 522, 80, 16), 0.99),
            ]
        return [
            OCRTextBox("Search", Rect(42, 18, 56, 18), 0.99),
            OCRTextBox("Contacts", Rect(18, 68, 64, 14), 0.99),
            OCRTextBox("Bob", Rect(84, 102, 80, 16), 0.99),
            OCRTextBox("1 chat(s) selected", Rect(372, 22, 136, 16), 0.99),
            OCRTextBox("Bob", Rect(392, 74, 80, 16), 0.99),
            OCRTextBox("Cancel", Rect(552, 522, 56, 16), 0.99),
            OCRTextBox("Send", Rect(644, 522, 80, 16), 0.99),
        ]

    def _fake_click(sx: float, sy: float) -> None:
        if (sx, sy) == (800.0, 500.0):
            state["picker_open"] = True
            return
        lx, ly = sx - 200.0, sy - 140.0
        if 70.0 <= lx <= 330.0 and 90.0 <= ly <= 200.0:
            state["row_clicks"] += 1
        elif 540.0 <= lx <= 620.0 and 510.0 <= ly <= 548.0:
            state["picker_open"] = False

    monkeypatch.setattr(fwd_mod, "ocr_region", _fake_ocr)
    monkeypatch.setattr(fwd_mod, "click_screen_point", _fake_click)

    # 1. Ambiguous recipient raises `ambiguous_recipient` and closes picker in `finally`
    state["picker_open"] = False
    req_amb = validate_forward_arguments(to_chat_name="Alpha", query="Hello world")
    with pytest.raises(ForwardMessageError) as amb_err:
        forward_message_from_open_chat(resolved_from_chat="File Transfer", req=req_amb)
    assert amb_err.value.error_code == "ambiguous_recipient"
    assert len(amb_err.value.extra["matches"]) == 2
    assert state["row_clicks"] == 0
    assert state["picker_open"] is False

    # 2. Already-checked row when expected_before == 1 skips toggle click (never unchecks!)
    state["mode"] = "already_checked"
    state["picker_open"] = True
    ps = _picker_snap()
    pboxes = _fake_ocr(ps)
    lay = detect_session_picker_layout(ps.image_1x, pboxes)
    resolved_title, new_cnt, _, _, _ = fwd_mod._search_and_select_single_recipient(
        888, 100, 202, {100}, "Bob", 1, ["Bob"], ps, lay
    )
    assert resolved_title == "Bob"
    assert new_cnt == 1
    assert state["row_clicks"] == 0


def test_history_scroll_miss_restores_viewport_in_finally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img_a = make_dark_wechat_window(1020, 700, composer_y=556)
    draw_a = ImageDraw.Draw(img_a)
    draw_a.rectangle((720, 460, 956, 500), fill=(53, 184, 96))
    paint_text_box(img_a, Rect(734, 470, 200, 16), color=(20, 40, 20))
    snap_a = make_snapshot(img_a, window_id=100, title="Weixin")

    img_b = make_dark_wechat_window(1020, 700, composer_y=556)
    draw_b = ImageDraw.Draw(img_b)
    draw_b.rectangle((370, 180, 610, 220), fill=(44, 44, 46))
    paint_text_box(img_b, Rect(384, 190, 200, 16), color=(220, 220, 222))
    snap_b = make_snapshot(img_b, window_id=100, title="Weixin")

    ma = Rect(310.0, 56.0, 710.0, 500.0)
    state = {"scrolls": 0, "rewound": 0}

    monkeypatch.setattr(fwd_mod, "activate_wechat", lambda: 888)
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod, "preserve_general_pasteboard", _noop_pasteboard)
    monkeypatch.setattr(
        fwd_mod,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 100, "title": "Weixin", "bounds": snap_a.bounds},
    )
    monkeypatch.setattr(
        fwd_mod,
        "find_wechat_window_by_id",
        lambda _pid, _wid: {"window_id": 100, "title": "Weixin", "bounds": snap_a.bounds},
    )
    monkeypatch.setattr(fwd_mod, "scroll_to_bottom", lambda _pid: (snap_a, ma, 1))
    monkeypatch.setattr(fwd_mod, "ensure_main_window_frontmost", lambda *_a, **_k: False)
    monkeypatch.setattr(
        fwd_mod,
        "post_scroll",
        lambda *_a: state.__setitem__("scrolls", state["scrolls"] + 1),
    )
    monkeypatch.setattr(
        fwd_mod,
        "capture_window",
        lambda _w: snap_a if state["scrolls"] == 0 else snap_b,
    )
    monkeypatch.setattr(fwd_mod, "estimate_vertical_shift", lambda *_a, **_k: 120 if state["scrolls"] == 1 else 0)
    monkeypatch.setattr(fwd_mod, "signatures_match", lambda *_a, **_k: state["scrolls"] >= 2)
    monkeypatch.setattr(
        fwd_mod,
        "ocr_region",
        lambda _s, _r=None: [OCRTextBox("Unrelated text", Rect(734, 470, 200, 16), 0.99)],
    )
    monkeypatch.setattr(
        fwd_mod,
        "_scroll_down_until_bottom",
        lambda *_a, **_k: (state.__setitem__("rewound", state["rewound"] + 1) or (snap_a, ma)),
    )

    req = validate_forward_arguments(to_chat_name="File Transfer", query="missing token")
    with pytest.raises(ForwardMessageError) as exc_info:
        forward_message_from_open_chat(
            resolved_from_chat="File Transfer", req=req, pre_cleaned=True
        )
    assert exc_info.value.error_code == "message_not_found"
    assert state["scrolls"] >= 1
    assert state["rewound"] == 1


def test_right_pane_trailing_x_and_contact_vs_group_and_multi_view_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snap = _make_picker_snapshot(width=744, height=560, split_x=344, send_green=True)
    boxes = [
        OCRTextBox("2 chat(s) selected", Rect(372, 22, 140, 16), 0.99),
        OCRTextBox("Alex", Rect(398, 76, 56, 16), 0.99),
        OCRTextBox("Project X", Rect(398, 112, 92, 16), 0.99),
        OCRTextBox("Bob ×", Rect(398, 148, 72, 16), 0.99),
        OCRTextBox("Attach a message", Rect(372, 462, 120, 16), 0.99),
        OCRTextBox("Cancel", Rect(552, 522, 56, 16), 0.99),
        OCRTextBox("Send To (3)", Rect(644, 522, 82, 16), 0.99),
    ]
    lay = detect_session_picker_layout(snap.image_1x, boxes)
    r_state = inspect_picker_right_pane(snap, lay, boxes)
    assert r_state.selected_titles == ("Alex", "Project X", "Bob")

    # Multi-section View All: Contacts View All expands first, then Group Chats View All expands to reveal target group
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod, "clear_focused_text", lambda: None)
    monkeypatch.setattr(fwd_mod, "paste_text", lambda *_a, **_k: None)
    monkeypatch.setattr(fwd_mod, "_check_post_action_alerts", lambda *_a, **_k: None)

    va_state = {"contacts_expanded": False, "groups_expanded": False, "selected": False}
    monkeypatch.setattr(
        fwd_mod,
        "find_wechat_window_by_id",
        lambda _pid, _wid: {"window_id": 202, "title": "WeixinSend To", "bounds": snap.bounds},
    )
    monkeypatch.setattr(
        fwd_mod,
        "capture_window",
        lambda _w: _make_picker_snapshot(
            checked_ys=(240,) if va_state["selected"] else (),
            send_green=True,
        ),
    )

    def _va_ocr(_s, _r=None):
        items = [
            OCRTextBox("Search", Rect(42, 18, 56, 18), 0.99),
            OCRTextBox("Contacts", Rect(18, 68, 64, 14), 0.99),
            OCRTextBox("Core Research", Rect(84, 98, 120, 16), 0.99),
        ]
        if not va_state["contacts_expanded"]:
            items.append(OCRTextBox("View All(5)", Rect(24, 134, 88, 15), 0.99))
        items.append(OCRTextBox("Group Chats", Rect(18, 170, 86, 14), 0.99))
        if va_state["groups_expanded"]:
            items.append(OCRTextBox("AI Lab", Rect(84, 232, 84, 16), 0.99))
        else:
            items.append(OCRTextBox("View All(4)", Rect(24, 204, 88, 15), 0.99))
        items.extend(
            [
                OCRTextBox("Core Research (8)", Rect(398, 76, 136, 16), 0.99),
                OCRTextBox(
                    "Send To (2)" if va_state["selected"] else "Send",
                    Rect(644, 522, 82, 16),
                    0.99,
                ),
                OCRTextBox("Cancel", Rect(552, 522, 56, 16), 0.99),
            ]
        )
        return items

    def _va_click(sx: float, sy: float) -> None:
        lx, ly = sx - 200.0, sy - 140.0
        if 128.0 <= ly <= 156.0:
            va_state["contacts_expanded"] = True
        elif 196.0 <= ly <= 224.0:
            va_state["groups_expanded"] = True
        elif lx >= 72.0 and 224.0 <= ly <= 254.0:
            va_state["selected"] = True
        elif lx >= 72.0 and 90.0 <= ly <= 120.0:
            va_state["selected"] = True

    monkeypatch.setattr(fwd_mod, "ocr_region", _va_ocr)
    monkeypatch.setattr(fwd_mod, "click_screen_point", _va_click)

    # Even though "Core Research (8)" is already in right pane, 1:1 contact "Core Research" MUST still be clicked!
    rec1, cnt1, _, _, _ = fwd_mod._search_and_select_single_recipient(
        888, 100, 202, {100}, "Core Research", 1, ["Core Research (8)"], snap, lay
    )
    assert rec1 == "Core Research"
    assert cnt1 == 2
    assert va_state["selected"] is True

    # Reset selection and search for "AI Lab" hidden behind the 2nd section's View All
    va_state["selected"] = False
    rec2, cnt2, _, _, _ = fwd_mod._search_and_select_single_recipient(
        888, 100, 202, {100}, "AI Lab", 1, ["Core Research (8)"], snap, lay
    )
    assert va_state["contacts_expanded"] is True
    assert va_state["groups_expanded"] is True
    assert rec2 == "AI Lab"
    assert cnt2 == 2


def test_stage2_type_mismatch_and_stale_picker_and_ax_close_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_img = make_dark_wechat_window(1020, 700, composer_y=556)
    draw = ImageDraw.Draw(main_img)
    draw.rectangle((370, 300, 530, 420), fill=(240, 240, 240))
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin", x=100.0, y=100.0)
    ma = Rect(310.0, 56.0, 710.0, 500.0)

    events: list[str] = []
    monkeypatch.setattr(fwd_mod, "activate_wechat", lambda: (events.append("activate") or 888))
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod, "preserve_general_pasteboard", _noop_pasteboard)
    monkeypatch.setattr(
        fwd_mod,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds},
    )
    monkeypatch.setattr(fwd_mod, "scroll_to_bottom", lambda _pid: (main_snap, ma, 1))
    monkeypatch.setattr(fwd_mod, "ensure_main_window_frontmost", lambda *_a, **_k: False)
    monkeypatch.setattr(fwd_mod, "right_click_screen_point", lambda *_a: events.append("rclick"))
    monkeypatch.setattr(fwd_mod, "press_escape", lambda: events.append("escape"))
    monkeypatch.setattr(fwd_mod, "click_screen_point", lambda *_a: events.append("click"))
    monkeypatch.setattr(
        fwd_mod,
        "_capture_forward_context_menu",
        lambda *_a, **_k: ForwardMenuVerdict(
            menu_detected=True, forward_point=(800.0, 500.0), resolved_type="video"
        ),
    )
    monkeypatch.setattr(
        fwd_mod,
        "list_all_wechat_cgwindows",
        lambda *_a, **_k: [{"window_id": 100, "title": "Weixin", "layer": 0, "bounds": main_snap.bounds}],
    )
    monkeypatch.setattr(fwd_mod, "ocr_region", lambda *_a, **_k: [])

    # 1. Stage 1 classified bright thumbnail as "image", Stage 2 menu saw Silent Play ("video") -> message_type_mismatch
    req_img = validate_forward_arguments(to_chat_name="File Transfer", message_type="image")
    with pytest.raises(ForwardMessageError) as mm_err:
        forward_message_from_open_chat(
            resolved_from_chat="File Transfer", req=req_img, pre_cleaned=True
        )
    assert mm_err.value.error_code == "message_type_mismatch"
    assert "click" not in events
    assert "escape" in events

    # 2. dismiss_stale_session_pickers skips 3-pane main window without OCR, activates WeChat BEFORE closing picker,
    #    and AXCloseButton fallback rejects mismatched window size (1020x700 main vs 744x560 picker at same (100,100))
    events.clear()
    picker_snap = _make_picker_snapshot(bounds_xy=(100.0, 100.0))
    picker_alive = {"open": True}

    def _stale_wins(_pid, *, min_width=40.0, min_height=24.0, exclude_window_ids=frozenset()):
        wins = [{"window_id": 100, "title": "Weixin", "layer": 0, "bounds": main_snap.bounds}]
        if picker_alive["open"]:
            wins.append(
                {"window_id": 202, "title": "WeixinSend To", "layer": 0, "bounds": picker_snap.bounds}
            )
        return [w for w in wins if w["window_id"] not in exclude_window_ids]

    monkeypatch.setattr(fwd_mod._wx_ax, "_get_running_wechat_pid", lambda required=False: 888)
    monkeypatch.setattr(fwd_mod, "list_all_wechat_cgwindows", _stale_wins)
    monkeypatch.setattr(
        fwd_mod,
        "find_wechat_window_by_id",
        lambda pid, wid: next((w for w in _stale_wins(pid) if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(
        fwd_mod,
        "capture_window",
        lambda w: main_snap if w["window_id"] == 100 else picker_snap,
    )
    # Force Cancel & Escape to keep picker open so Step 3 AXCloseButton size guard is exercised!
    monkeypatch.setattr(fwd_mod, "ocr_region", lambda _s, _r=None: [])
    monkeypatch.setattr(fwd_mod, "_raise_window_by_id", lambda *_a: None)
    monkeypatch.setattr(fwd_mod, "AXUIElementCreateApplication", lambda _pid: "APP")
    monkeypatch.setattr(
        fwd_mod,
        "ax_get",
        lambda elem, attr: (
            ["MAIN_AX_WIN"]
            if elem == "APP"
            else (
                (100.0, 100.0)
                if attr == fwd_mod.kAXPositionAttribute
                else (
                    (1020.0, 700.0)
                    if attr == fwd_mod.kAXSizeAttribute
                    else "MAIN_CLOSE_BTN"
                )
            )
        ),
    )
    monkeypatch.setattr(fwd_mod, "axvalue_to_point", lambda v: v)
    monkeypatch.setattr(fwd_mod, "axvalue_to_size", lambda v: v)
    ax_pressed: list[str] = []
    monkeypatch.setattr(
        fwd_mod, "AXUIElementPerformAction", lambda btn, _act: ax_pressed.append(str(btn))
    )

    fwd_mod.dismiss_stale_session_pickers(pid=None)
    assert events[0] == "activate"
    assert ax_pressed == []  # Main window (1020x700) close button was NOT pressed!


def test_dismiss_same_title_weixin_picker_and_sectionless_view_all_dedup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 3-pane main window with NO open chat (header_y=None, composer_y=None) + stale picker titled "Weixin"
    # WITH 8 rows of 36x36 contact avatars at x=44..80 (which previously caused detect_main_window_layout
    # to mistake the avatar column for nav_rail) and singular "1 chat selected" header!
    empty_main_img = make_dark_wechat_window(1020, 700, header_y=None, composer_y=None)
    empty_main_snap = make_snapshot(empty_main_img, window_id=100, title="Weixin")
    picker_snap = _make_picker_snapshot(window_id=205, bounds_xy=(220.0, 150.0), send_green=True)
    p_draw = ImageDraw.Draw(picker_snap.image_1x)
    for row_i in range(8):
        ay = 82 + row_i * 50
        p_draw.rectangle((44, ay, 80, ay + 36), fill=(110, 140, 180))

    state = {"picker_open": True, "activated": False, "ocr_wids": []}
    monkeypatch.setattr(fwd_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fwd_mod._wx_ax, "_get_running_wechat_pid", lambda required=False: 888)
    monkeypatch.setattr(
        fwd_mod,
        "activate_wechat",
        lambda: (state.__setitem__("activated", True) or 888),
    )

    def _wins(_pid, *, min_width=40.0, min_height=24.0, exclude_window_ids=frozenset()):
        out = [{"window_id": 100, "title": "Weixin", "layer": 0, "bounds": empty_main_snap.bounds}]
        if state["picker_open"]:
            out.append({"window_id": 205, "title": "Weixin", "layer": 0, "bounds": picker_snap.bounds})
        return [w for w in out if w["window_id"] not in exclude_window_ids]

    monkeypatch.setattr(fwd_mod, "list_all_wechat_cgwindows", _wins)
    monkeypatch.setattr(
        fwd_mod,
        "find_wechat_window_by_id",
        lambda pid, wid: next((w for w in _wins(pid) if w["window_id"] == wid), None),
    )
    monkeypatch.setattr(
        fwd_mod,
        "capture_window",
        lambda w: empty_main_snap if w["window_id"] == 100 else picker_snap,
    )
    monkeypatch.setattr(fwd_mod, "_raise_window_by_id", lambda *_a: None)

    def _ocr(snap, _r=None):
        state["ocr_wids"].append(snap.window_id)
        return [
            OCRTextBox("typed query", Rect(42, 18, 86, 18), 0.99),
            OCRTextBox("1 chat selected", Rect(372, 22, 120, 16), 0.99),
            OCRTextBox("typed note", Rect(380, 462, 92, 16), 0.99),
            OCRTextBox("Cancel", Rect(552, 522, 56, 16), 0.99),
            OCRTextBox("Send", Rect(644, 522, 80, 16), 0.99),
        ]

    monkeypatch.setattr(fwd_mod, "ocr_region", _ocr)
    monkeypatch.setattr(
        fwd_mod,
        "click_screen_point",
        lambda sx, sy: state.__setitem__("picker_open", False),
    )

    closed = fwd_mod.dismiss_stale_session_pickers(pid=None)
    assert closed == 1
    assert state["activated"] is True
    assert state["picker_open"] is False
    # Empty 3-pane main window (wid=100) was skipped via 2D pixel layout without OCR!
    assert 100 not in state["ocr_wids"]

    # Two sequential sectionless View All links: when the 1st disappears after click so the 2nd
    # shifts to index 0, the 2nd MUST still be clicked (and never clicked a second time if stuck).
    va_clicks: list[tuple[float, float]] = []
    phase = {"step": 0}
    monkeypatch.setattr(fwd_mod, "clear_focused_text", lambda: None)
    monkeypatch.setattr(fwd_mod, "paste_text", lambda *_a, **_k: None)
    monkeypatch.setattr(fwd_mod, "post_scroll", lambda *_a: None)
    state["picker_open"] = True

    def _ocr_va(_snap, _r=None):
        if phase["step"] == 0:
            return [
                OCRTextBox("Search", Rect(42, 18, 56, 18), 0.99),
                OCRTextBox("View All(4)", Rect(24, 140, 88, 15), 0.99),
                OCRTextBox("View All(6)", Rect(24, 260, 88, 15), 0.99),
            ]
        # 1st sectionless View All disappeared; 2nd View All(6) is now at idx 0!
        return [
            OCRTextBox("Search", Rect(42, 18, 56, 18), 0.99),
            OCRTextBox("View All(6)", Rect(24, 260, 88, 15), 0.99),
        ]

    def _click_va(sx: float, sy: float) -> None:
        if sy > 200.0:
            va_clicks.append((round(sx, 1), round(sy, 1)))
            phase["step"] += 1

    monkeypatch.setattr(fwd_mod, "ocr_region", _ocr_va)
    monkeypatch.setattr(fwd_mod, "click_screen_point", _click_va)
    lay = detect_session_picker_layout(picker_snap.image_1x, [])
    with pytest.raises(ForwardMessageError) as nf_err:
        fwd_mod._search_and_select_single_recipient(
            888, 100, 205, {100}, "Nonexistent", 0, [], picker_snap, lay
        )
    assert nf_err.value.error_code == "recipient_not_found"
    assert len(va_clicks) == 2
    assert va_clicks[0] != va_clicks[1]



