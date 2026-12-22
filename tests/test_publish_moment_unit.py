from __future__ import annotations

from PIL import Image, ImageDraw

from wechat_mcp.publish_moment_utils import (
    _is_discover_row_selected,
    _stage_media_files,
    compute_moments_text_input_point,
    is_moments_composer_boxes,
    locate_moments_camera_button,
    publish_moment,
    validate_moment_inputs,
)
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def test_is_moments_composer_distinguishes_dialog_from_standalone_timeline() -> None:
    composer_bounds = Rect(2280.0, 372.0, 360.0, 400.0)
    composer_boxes = [
        OCRTextBox("Say something...", Rect(29.6, 34.9, 116.7, 18.5), 0.99),
        OCRTextBox("Mention", Rect(62.9, 207.6, 55.3, 12.9), 0.99),
        OCRTextBox("Visible To", Rect(64.0, 259.7, 65.1, 12.5), 0.99),
        OCRTextBox("Cancel", Rect(97.0, 346.9, 47.1, 13.2), 0.99),
        OCRTextBox("Post", Rect(226.0, 347.0, 31.0, 13.0), 0.99),
    ]
    assert is_moments_composer_boxes(composer_bounds, composer_boxes) is True

    # 9-image media composer (~360x680) must ALSO be recognized as composer
    nine_img_bounds = Rect(2280.0, 180.0, 360.0, 680.0)
    nine_img_boxes = [
        OCRTextBox("Say something...", Rect(30.0, 35.0, 116.0, 18.0), 0.99),
        OCRTextBox("Cancel", Rect(97.0, 625.0, 47.0, 13.0), 0.99),
        OCRTextBox("Post", Rect(226.0, 625.0, 31.0, 13.0), 0.99),
    ]
    assert is_moments_composer_boxes(nine_img_bounds, nine_img_boxes) is True

    # Full standalone timeline window titled 'Moments' (e.g. 560x880) must NOT match composer
    timeline_bounds = Rect(1200.0, 100.0, 560.0, 880.0)
    timeline_boxes = [
        OCRTextBox("Moments", Rect(240.0, 14.0, 80.0, 14.0), 0.99),
        OCRTextBox("3 hour(s) ago", Rect(90.0, 420.0, 95.0, 14.0), 0.95),
    ]
    assert is_moments_composer_boxes(timeline_bounds, timeline_boxes) is False


def test_locate_moments_camera_button_across_window_widths_and_bright_covers() -> None:
    for width in (720, 1080, 1440):
        img = Image.new("RGB", (width, 900), (65, 52, 40))
        draw = ImageDraw.Draw(img)
        # Draw 4 right-anchored white outline icons: Refresh (W-168), Bell (W-124), Camera (W-80), Pop-out (W-31)
        for offset in (168, 124, 80, 31):
            cx = width - offset
            draw.rectangle((cx - 7, 21, cx + 7, 35), outline=(235, 235, 235), width=2)

        cam_x, cam_y = locate_moments_camera_button(img, is_standalone=False)
        assert abs(cam_x - (width - 80.0)) <= 3.0
        assert 22.0 <= cam_y <= 34.0

    # Solid bright white cover photo where white icons have low contrast falls back cleanly to (W - 80, 28)
    bright_cover = Image.new("RGB", (1024, 768), (245, 245, 245))
    fb_x, fb_y = locate_moments_camera_button(bright_cover, is_standalone=False)
    assert fb_x == 1024.0 - 80.0
    assert fb_y == 28.0

    # Partial cloud obscuring Camera (W-80) while Bell (W-124) & Pop-out (W-31) remain must NOT click Bell
    partial_cloud = Image.new("RGB", (1080, 900), (50, 45, 40))
    dpc = ImageDraw.Draw(partial_cloud)
    for offset in (168, 124, 31):
        cx = 1080 - offset
        dpc.rectangle((cx - 7, 21, cx + 7, 35), outline=(235, 235, 235), width=2)
    pc_x, pc_y = locate_moments_camera_button(partial_cloud, is_standalone=False)
    assert pc_x == 1080.0 - 80.0
    assert pc_y == 28.0

    # Bright scrolled topbar (>=185) with dark neutral icon strokes (<=95) and hover pill
    light_bar = Image.new("RGB", (560, 800), (236, 236, 238))
    dlb = ImageDraw.Draw(light_bar)
    dlb.rectangle((560 - 216, 18, 560 - 200, 36), fill=(90, 90, 92))
    dlb.rectangle((560 - 44, 16, 560 - 20, 40), fill=(180, 180, 182))  # hover pill
    for offset in (168, 124, 80, 31):
        cx = 560 - offset
        dlb.rectangle((cx - 7, 21, cx + 7, 35), outline=(55, 55, 58), width=2)
    lb_x, _ = locate_moments_camera_button(light_bar, is_standalone=True)
    assert abs(lb_x - (560.0 - 80.0)) <= 3.0

    # Narrow 380pt standalone Moments window with centered title + 3 right icons (Refresh W-120, Bell W-76, Camera W-32)
    standalone_3 = Image.new("RGB", (380, 720), (45, 45, 48))
    ds = ImageDraw.Draw(standalone_3)
    ds.rectangle((165, 16, 185, 28), fill=(230, 230, 230))  # centered title word
    for offset in (120, 76, 32):
        cx = 380 - offset
        ds.rectangle((cx - 7, 21, cx + 7, 35), outline=(235, 235, 235), width=2)
    sx, _ = locate_moments_camera_button(standalone_3, is_standalone=True)
    assert abs(sx - (380.0 - 32.0)) <= 3.0


def test_compute_moments_text_input_point_stays_above_emoji_and_mention() -> None:
    bounds = Rect(0.0, 0.0, 360.0, 400.0)
    boxes_empty = [
        OCRTextBox("Say something...", Rect(29.6, 34.9, 116.7, 18.5), 0.99),
        OCRTextBox("Mention", Rect(62.9, 207.6, 55.3, 12.9), 0.99),
        OCRTextBox("Cancel", Rect(97.0, 346.9, 47.1, 13.2), 0.99),
        OCRTextBox("Post", Rect(226.0, 347.0, 31.0, 13.0), 0.99),
    ]
    tx, ty = compute_moments_text_input_point(bounds, boxes_empty)
    assert 80.0 <= tx <= 280.0
    assert 35.0 <= ty <= 90.0

    boxes_prefilled = [
        OCRTextBox("Existing draft line", Rect(30.0, 36.0, 150.0, 18.0), 0.99),
        OCRTextBox("Mention", Rect(62.9, 207.6, 55.3, 12.9), 0.99),
        OCRTextBox("Cancel", Rect(97.0, 346.9, 47.1, 13.2), 0.99),
        OCRTextBox("Post", Rect(226.0, 347.0, 31.0, 13.0), 0.99),
    ]
    tx2, ty2 = compute_moments_text_input_point(bounds, boxes_prefilled)
    assert 80.0 <= tx2 <= 280.0
    assert 35.0 <= ty2 <= 75.0


def test_publish_moment_draft_post_and_media_flows(monkeypatch, tmp_path) -> None:
    import wechat_mcp.publish_moment_utils as mod

    assert publish_moment("   ")["stage"] == "validate_input"
    assert publish_moment("", media_paths=[])["error_code"] == "invalid_argument"

    # Validate media constraints upfront
    img1 = tmp_path / "b_first.png"
    img2 = tmp_path / "a_second.jpg"
    vid1 = tmp_path / "clip.mp4"
    vid2 = tmp_path / "clip2.mov"
    empty_f = tmp_path / "zero.png"
    bad_ext = tmp_path / "doc.pdf"
    for p in (img1, img2, vid1, vid2, bad_ext):
        p.write_bytes(b"nonempty_media_payload")
    empty_f.write_bytes(b"")

    assert validate_moment_inputs("", [str(tmp_path / "missing.png")])[2]["error_code"] == "file_not_found"  # type: ignore[index]
    assert validate_moment_inputs("", [str(empty_f)])[2]["error_code"] == "invalid_media"  # type: ignore[index]
    assert validate_moment_inputs("", [str(bad_ext)])[2]["error_code"] == "invalid_media"  # type: ignore[index]
    assert validate_moment_inputs("", [str(img1), str(vid1)])[2]["error_code"] == "invalid_media"  # type: ignore[index]
    assert validate_moment_inputs("", [str(vid1), str(vid2)])[2]["error_code"] == "invalid_media"  # type: ignore[index]
    assert validate_moment_inputs("", [str(img1)] * 10)[2]["error_code"] == "invalid_media"  # type: ignore[index]
    # Blank element inside media_paths list must NOT be silently dropped into a text-only post!
    assert validate_moment_inputs("Caption meant for photo", [""])[2]["error_code"] == "invalid_argument"  # type: ignore[index]
    assert validate_moment_inputs("Caption", [str(img1), "   "])[2]["error_code"] == "invalid_argument"  # type: ignore[index]

    # Staging numbers files in exact caller order 01_media.png, 02_media.jpg
    staged = _stage_media_files([img1, img2], staging_root=tmp_path / "staging")
    assert sorted(p.name for p in staged.iterdir()) == ["01_media.png", "02_media.jpg"]

    composer_open = False
    composer_has_media = False
    composer_focused = False
    raised_wids: list[int] = []
    draft_text = ""
    long_presses: list[tuple[float, float]] = []
    keys_sent: list[int] = []
    composer_ocr_calls = 0

    main_bounds = Rect(1920.0, -367.0, 964.0, 741.0)
    comp_bounds = Rect(2280.0, 372.0, 360.0, 400.0)
    media_comp_bounds = Rect(2280.0, 220.0, 360.0, 480.0)

    monkeypatch.setattr(mod, "activate_wechat", lambda: 2399)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "_close_open_panel_if_present", lambda: None)
    monkeypatch.setattr(
        mod,
        "_raise_wechat_window",
        lambda _pid, w: (raised_wids.append(w["window_id"]) or True),
    )

    def active_comp_bounds() -> Rect:
        return media_comp_bounds if composer_has_media else comp_bounds

    def fake_list_wins(_pid: int):
        wins = [{"window_id": 1, "title": "Weixin", "bounds": main_bounds, "layer": 0}]
        if composer_open:
            wins.append(
                {"window_id": 2, "title": "Moments", "bounds": active_comp_bounds(), "layer": 0}
            )
        return wins

    def fake_find_main(_pid: int):
        return {"window_id": 1, "title": "Weixin", "bounds": main_bounds, "layer": 0}

    def fake_capture(win):
        w = int(win["bounds"].width)
        h = int(win["bounds"].height)
        img = Image.new("RGB", (w, h), (30, 30, 31))
        draw = ImageDraw.Draw(img)
        if win["window_id"] == 1:
            draw.rectangle((0, 0, 59, h), fill=(69, 69, 71))
            draw.rectangle((60, 0, 299, h), fill=(47, 47, 48))
            for off in (168, 124, 80, 31):
                cx = w - off
                draw.rectangle((cx - 7, 21, cx + 7, 35), outline=(235, 235, 235), width=2)
        elif win["window_id"] == 2 and (draft_text or composer_has_media):
            post_y = h - 55
            draw.rectangle((190, post_y - 8, 292, post_y + 22), fill=(7, 193, 96))
        return WindowSnapshot(
            window_id=win["window_id"],
            title=win["title"],
            bounds=win["bounds"],
            cg_image=None,
            image_1x=img,
        )

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None):
        nonlocal composer_ocr_calls
        if snap.window_id == 1:
            if region is not None and region.height <= 60.0:
                return []
            return [
                OCRTextBox("Discover", Rect(76.0, 21.5, 61.0, 14.0), 0.99),
                OCRTextBox("Moments", Rect(104.0, 69.7, 63.0, 14.4), 0.99),
            ]
        composer_ocr_calls += 1
        btn_y = snap.bounds.height - 53.0
        boxes = [
            OCRTextBox("Mention", Rect(62.9, btn_y - 140.0, 55.3, 12.9), 0.99),
            OCRTextBox("Visible To", Rect(64.0, btn_y - 88.0, 65.1, 12.5), 0.99),
            OCRTextBox("Cancel", Rect(97.0, btn_y, 47.1, 13.2), 0.99),
            OCRTextBox("Post", Rect(226.0, btn_y, 31.0, 13.0), 0.99),
        ]
        if not draft_text:
            boxes.insert(
                0, OCRTextBox("Say something...", Rect(29.6, 34.9, 116.7, 18.5), 0.99)
            )
        else:
            boxes.insert(0, OCRTextBox(draft_text, Rect(30.0, 35.0, 180.0, 18.0), 0.99))
        return boxes

    def fake_long_press(sx: float, sy: float, hold_seconds: float = 1.4):
        nonlocal composer_open, composer_has_media, composer_focused
        _ = hold_seconds
        long_presses.append((sx, sy))
        composer_open = True
        composer_has_media = False
        composer_focused = True

    def fake_paste(txt: str, select_all: bool = False):
        nonlocal draft_text
        _ = select_all
        if composer_focused:
            draft_text = txt

    def fake_send_key(keycode: int, flags: int):
        nonlocal draft_text
        keys_sent.append(keycode)
        if keycode == 51 and flags == 0 and composer_focused:
            draft_text = ""

    def fake_click(sx: float, sy: float):
        nonlocal composer_open, composer_focused
        cb = active_comp_bounds()
        btn_cy = cb.y + cb.height - 46.5
        if composer_open and abs(sx - (cb.x + 241.5)) <= 16.0 and abs(sy - btn_cy) <= 16.0:
            composer_open = False
            return
        if composer_open and abs(sx - (cb.x + 120.5)) <= 20.0 and abs(sy - btn_cy) <= 16.0:
            composer_open = False
            return
        if composer_open and cb.contains_point(sx, sy):
            if not composer_focused:
                composer_focused = "activating"  # type: ignore[assignment]
            elif composer_focused == "activating":
                composer_focused = True

    monkeypatch.setattr(mod, "list_wechat_windows", fake_list_wins)
    monkeypatch.setattr(mod, "find_main_wechat_window", fake_find_main)
    monkeypatch.setattr(mod, "capture_window", fake_capture)
    monkeypatch.setattr(mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(mod, "long_press_screen_point", fake_long_press)
    monkeypatch.setattr(mod, "paste_text", fake_paste)
    monkeypatch.setattr(mod, "click_screen_point", fake_click)
    monkeypatch.setattr(mod, "send_key_with_modifiers", fake_send_key)

    # 1. Text-only draft mode (publish=False) leaves composer open with text populated
    res_draft = publish_moment("今天吃了好吃的午餐！🍜", publish=False)
    assert res_draft == {
        "ok": True,
        "content": "今天吃了好吃的午餐！🍜",
        "media_paths": [],
        "media_count": 0,
        "posted": False,
    }
    assert composer_open is True
    assert draft_text == "今天吃了好吃的午餐！🍜"
    assert len(long_presses) == 1

    # Simulate user clicking Weixin main window so Moments draft loses input focus before next call
    composer_focused = False

    # 2. Subsequent publish=True raises text composer, clears old draft, pastes new text, and posts
    res_post = publish_moment("Final moment text", publish=True)
    assert res_post == {
        "ok": True,
        "content": "Final moment text",
        "media_paths": [],
        "media_count": 0,
        "posted": True,
    }
    assert 2 in raised_wids
    assert composer_open is False
    assert draft_text == "Final moment text"

    # 3. Media-only and Media+Caption posts via _open_media_composer
    def fake_open_media(_pid: int, files: list):
        nonlocal composer_open, composer_has_media, composer_focused, draft_text
        composer_open = True
        composer_has_media = True
        composer_focused = True
        draft_text = ""
        win = {"window_id": 2, "title": "Moments", "bounds": media_comp_bounds}
        snap = fake_capture(win)
        return snap, fake_ocr(snap), True

    monkeypatch.setattr(mod, "_open_media_composer", fake_open_media)
    ocr_before_media_only = composer_ocr_calls
    res_media_only = publish_moment(
        content="", media_paths=[str(img1), str(img2)], publish=False
    )
    assert res_media_only["ok"] is True
    assert res_media_only["media_count"] == 2
    assert res_media_only["posted"] is False
    # Media-only post reuses the snapshot + OCR boxes returned by _open_media_composer without re-OCRing
    assert composer_ocr_calls == ocr_before_media_only + 1

    # 4. Calling text-only publish_moment while a stale media composer (>430pt tall) is open
    # must discard the stale media composer first instead of reusing old images!
    res_after_media = publish_moment("Fresh text without old photos", publish=True)
    assert res_after_media["ok"] is True
    assert res_after_media["media_count"] == 0
    assert composer_has_media is False


def test_is_discover_row_selected_avoids_deselecting_green_active_row() -> None:
    row_rect = Rect(104.0, 69.0, 63.0, 14.0)
    unselected = Image.new("RGB", (300, 200), (47, 47, 48))
    assert _is_discover_row_selected(unselected, row_rect) is False

    selected = unselected.copy()
    draw = ImageDraw.Draw(selected)
    draw.rectangle((60, 54, 300, 96), fill=(7, 193, 96))
    assert _is_discover_row_selected(selected, row_rect) is True

    # In collapsed 500x444 mode (sidebar_span=(60, 136)), green pixels right across
    # the divider in the content pane [137..190] must NOT false-positive an unselected row!
    collapsed_row = Rect(64.0, 56.0, 68.0, 36.0)
    bleed_img = Image.new("RGB", (500, 200), (47, 47, 48))
    d_bleed = ImageDraw.Draw(bleed_img)
    d_bleed.rectangle((137, 50, 220, 100), fill=(7, 193, 96))
    assert (
        _is_discover_row_selected(
            bleed_img, collapsed_row, sidebar_span=(60.0, 136.0)
        )
        is False
    )
    d_bleed.rectangle((60, 54, 136, 96), fill=(7, 193, 96))
    assert (
        _is_discover_row_selected(
            bleed_img, collapsed_row, sidebar_span=(60.0, 136.0)
        )
        is True
    )

    # Content literally starting with 'Say something...' still passes _is_post_button_enabled via green Post button
    from wechat_mcp.publish_moment_utils import (
        _is_discover_header_text,
        _is_post_button_enabled,
    )

    assert _is_discover_header_text("Discover") is True
    assert _is_discover_header_text("Disc...") is True
    assert _is_discover_header_text("Chats") is False

    comp_img = Image.new("RGB", (360, 400), (30, 30, 31))
    d_comp = ImageDraw.Draw(comp_img)
    d_comp.rectangle((190, 336, 292, 368), fill=(7, 193, 96))
    comp_boxes = [
        OCRTextBox("Say something nice!", Rect(30.0, 35.0, 145.0, 18.0), 0.99),
        OCRTextBox("Cancel", Rect(97.0, 347.0, 47.0, 13.0), 0.99),
        OCRTextBox("Post", Rect(226.0, 347.0, 31.0, 13.0), 0.99),
    ]
    assert _is_post_button_enabled(comp_img, comp_boxes, Rect(0, 0, 360, 400)) is True


def test_open_panel_hidden_extension_full_order_sort_and_disabled_ok_cleanup(
    monkeypatch, tmp_path
) -> None:
    from ApplicationServices import (
        kAXChildrenAttribute,
        kAXEnabledAttribute,
        kAXHeaderAttribute,
        kAXIdentifierAttribute,
        kAXPositionAttribute,
        kAXRowsAttribute,
        kAXSizeAttribute,
        kAXValueAttribute,
    )
    import wechat_mcp.publish_moment_utils as mod

    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "paste_text", lambda _t, select_all=False: None)

    # Fake AX tree supporting hidden extensions ("01_media", "03_media", "02_media"),
    # a leading group header row, 'name' column sort press, and OKButton close/disable states.
    state = {
        "goto_open": True,
        "panel_open": True,
        "ok_enabled": True,
        "row_names": ["Today", "01_media", "03_media", "02_media"],
        "name_presses": 0,
        "cleanup_called": 0,
        "ax_app_calls": 0,
        "clicked_points": [],
    }

    def make_row(label: str, y: float) -> dict:
        leaf = {kAXValueAttribute: label}
        cell = {kAXChildrenAttribute: [leaf]}
        return {
            kAXChildrenAttribute: [cell],
            kAXPositionAttribute: ("pt", (2200.0, y)),
            kAXSizeAttribute: ("sz", (300.0, 22.0)),
        }

    name_btn = {kAXIdentifierAttribute: "name", "_kind": "name_btn"}
    header = {kAXChildrenAttribute: [name_btn]}
    list_view = {kAXIdentifierAttribute: "ListView", kAXHeaderAttribute: header}
    path_tf = {
        kAXIdentifierAttribute: "PathTextField",
        kAXPositionAttribute: ("pt", (2280.0, 350.0)),
        kAXSizeAttribute: ("sz", (340.0, 22.0)),
    }
    goto_win = {kAXIdentifierAttribute: "GoToWindow", kAXChildrenAttribute: [path_tf]}
    ok_btn = {kAXIdentifierAttribute: "OKButton", "_kind": "ok_btn"}
    open_panel = {kAXIdentifierAttribute: "open-panel", "_kind": "panel"}
    ax_app = {"_kind": "app"}

    def fake_ax_get(el, attr):
        if not isinstance(el, dict):
            return None
        if el.get("_kind") == "app" and attr == kAXChildrenAttribute:
            return [open_panel] if state["panel_open"] else []
        if el.get("_kind") == "panel" and attr == kAXChildrenAttribute:
            chs = [list_view, ok_btn]
            if state["goto_open"]:
                chs.append(goto_win)
            return chs
        if el is list_view and attr == kAXRowsAttribute:
            return [
                make_row(lbl, 210.0 + idx * 24.0)
                for idx, lbl in enumerate(state["row_names"])
            ]
        if el is ok_btn and attr == kAXEnabledAttribute:
            return state["ok_enabled"]
        return el.get(attr)

    def fake_perform_action(el, _action):
        if isinstance(el, dict) and el.get("_kind") == "name_btn":
            state["name_presses"] += 1
            if state["name_presses"] == 1:
                state["row_names"] = ["Today", "01_media", "02_media", "03_media"]
            else:
                state["row_names"] = ["Today", "03_media", "02_media", "01_media"]
            return 0
        if isinstance(el, dict) and el.get("_kind") == "ok_btn":
            if state["ok_enabled"]:
                state["panel_open"] = False
            return 0
        return 0

    def fake_send_key(keycode: int, flags: int):
        if keycode == 36 and flags == 0 and state["goto_open"]:
            state["goto_open"] = False

    monkeypatch.setattr(mod, "ax_get", fake_ax_get)
    monkeypatch.setattr(mod, "axvalue_to_point", lambda v: v[1] if isinstance(v, tuple) and v[0] == "pt" else None)
    monkeypatch.setattr(mod, "axvalue_to_size", lambda v: v[1] if isinstance(v, tuple) and v[0] == "sz" else None)
    monkeypatch.setattr(mod, "AXUIElementPerformAction", fake_perform_action)
    monkeypatch.setattr(mod, "send_key_with_modifiers", fake_send_key)
    monkeypatch.setattr(
        mod,
        "get_wechat_ax_app",
        lambda: (
            state.__setitem__("ax_app_calls", state["ax_app_calls"] + 1) or ax_app
        ),
    )
    monkeypatch.setattr(
        mod,
        "click_screen_point",
        lambda x, y: state["clicked_points"].append((x, y)),
    )
    monkeypatch.setattr(
        mod,
        "_close_open_panel_if_present",
        lambda: state.__setitem__("cleanup_called", state["cleanup_called"] + 1),
    )

    # 1. Partial-order hidden-extension list ['Today', '01_media', '03_media', '02_media']
    # must press 'name' header ONCE (not 0 times and not 2 times!) and click '01_media' (row 1, y=234..256), NOT 'Today' (y=210..232)
    mod._select_staged_files_in_open_panel(open_panel, tmp_path, expected_count=3)
    assert state["name_presses"] == 1
    assert state["panel_open"] is False
    assert state["cleanup_called"] == 0
    assert state["ax_app_calls"] == 1
    # Second click (after PathTextField click) targeted '01_media' row center y = 234 + 11 = 245.0
    assert state["clicked_points"][-1][1] == 245.0

    # 2. Disabled OKButton raises RuntimeError AND triggers finally cleanup
    state["goto_open"] = True
    state["panel_open"] = True
    state["ok_enabled"] = False
    try:
        mod._select_staged_files_in_open_panel(open_panel, tmp_path, expected_count=1)
        raise AssertionError("Expected RuntimeError when OKButton is disabled")
    except RuntimeError:
        pass
    assert state["cleanup_called"] == 1


def test_publish_moment_chinese_ui_and_light_mode_composer(monkeypatch) -> None:
    import wechat_mcp.publish_moment_utils as mod

    comp_bounds = Rect(2280.0, 221.0, 360.0, 400.0)
    zh_boxes = [
        OCRTextBox("这一刻的想法...", Rect(29.0, 35.0, 112.0, 17.0), 0.99),
        OCRTextBox("@ 提醒谁看", Rect(31.0, 201.0, 88.0, 24.0), 0.99),
        OCRTextBox("O 谁可以看", Rect(33.0, 256.0, 92.0, 22.0), 0.99),
        OCRTextBox("取消", Rect(98.0, 346.0, 36.0, 15.0), 0.99),
        OCRTextBox("发表", Rect(224.0, 346.0, 36.0, 15.0), 0.99),
    ]
    assert is_moments_composer_boxes(comp_bounds, zh_boxes) is True
    tx, ty = compute_moments_text_input_point(comp_bounds, zh_boxes)
    assert 80.0 <= tx <= 280.0
    assert 35.0 <= ty <= 90.0

    # Full mocked Chinese UI + Light Mode text publish flow ('微信' + '朋友圈' + '发现' + '发表')
    composer_open = False
    draft_text = ""
    main_bounds = Rect(1978.0, 51.0, 964.0, 741.0)

    monkeypatch.setattr(mod, "activate_wechat", lambda: 60859)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(mod, "_close_open_panel_if_present", lambda: None)
    monkeypatch.setattr(mod, "_raise_wechat_window", lambda _pid, _w: True)
    monkeypatch.setattr(mod, "send_key_with_modifiers", lambda _k, _f: None)

    def fake_list_wins(_pid: int):
        wins = [{"window_id": 1, "title": "微信", "bounds": main_bounds, "layer": 0}]
        if composer_open:
            wins.append(
                {"window_id": 2, "title": "朋友圈", "bounds": comp_bounds, "layer": 0}
            )
        return wins

    def fake_capture(win):
        w, h = int(win["bounds"].width), int(win["bounds"].height)
        img = Image.new("RGB", (w, h), (250, 250, 250))
        draw = ImageDraw.Draw(img)
        if win["window_id"] == 1:
            draw.rectangle((0, 0, 59, h - 1), fill=(233, 233, 233))
            draw.rectangle((60, 0, 299, h - 1), fill=(230, 230, 232))
            draw.rectangle((60, 54, 299, 96), fill=(41, 170, 114))
        elif win["window_id"] == 2 and draft_text:
            draw.rectangle((196, 336, 286, 368), fill=(7, 193, 96))
        return WindowSnapshot(win["window_id"], win["title"], win["bounds"], None, img)

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None):
        if snap.window_id == 1:
            if region is not None and region.height <= 60.0:
                return []
            return [
                OCRTextBox("发现", Rect(76.0, 22.0, 32.0, 14.0), 0.99),
                OCRTextBox("朋友圈", Rect(104.0, 70.0, 48.0, 14.0), 0.99),
            ]
        first = (
            OCRTextBox(draft_text, Rect(30.0, 35.0, 160.0, 18.0), 0.99)
            if draft_text
            else OCRTextBox("这一刻的想法...", Rect(29.0, 35.0, 112.0, 17.0), 0.99)
        )
        return [first, *zh_boxes[1:]]

    def fake_long_press(_sx: float, _sy: float, hold_seconds: float = 1.4):
        nonlocal composer_open
        _ = hold_seconds
        composer_open = True

    def fake_paste(txt: str, select_all: bool = False):
        nonlocal draft_text
        _ = select_all
        draft_text = txt

    def fake_click(sx: float, sy: float):
        nonlocal composer_open
        if (
            composer_open
            and abs(sx - (comp_bounds.x + 242.0)) <= 18.0
            and abs(sy - (comp_bounds.y + 353.5)) <= 16.0
        ):
            composer_open = False

    monkeypatch.setattr(mod, "list_wechat_windows", fake_list_wins)
    monkeypatch.setattr(mod, "find_main_wechat_window", lambda _pid: fake_list_wins(0)[0])
    monkeypatch.setattr(mod, "capture_window", fake_capture)
    monkeypatch.setattr(mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(mod, "long_press_screen_point", fake_long_press)
    monkeypatch.setattr(mod, "paste_text", fake_paste)
    monkeypatch.setattr(mod, "click_screen_point", fake_click)

    res = publish_moment("中文界面浅色模式朋友圈发布测试", publish=True)
    assert res == {
        "ok": True,
        "content": "中文界面浅色模式朋友圈发布测试",
        "media_paths": [],
        "media_count": 0,
        "posted": True,
    }
    assert composer_open is False


def test_moments_collapsed_discover_sidebar_and_narrow_embedded_camera_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.publish_moment_utils as mod
    from conftest import make_dark_wechat_window, make_snapshot

    # 1. Collapsed 76pt Discover sidebar (500x444, sidebar_x=136): icon-only Discover sidebar
    #    has no 'Discover'/'Moments' OCR text, yet _open_moments_timeline clicks the top icon slot.
    collapsed_img = make_dark_wechat_window(500, 444, nav_x=60, sidebar_x=136, header_y=None, composer_y=None)
    collapsed_snap = make_snapshot(collapsed_img, window_id=1)
    clicks: list[tuple[float, float]] = []

    monkeypatch.setattr(mod, "_find_standalone_moments_window", lambda _p: None)
    monkeypatch.setattr(mod, "find_main_wechat_window", lambda _p: {"window_id": 1, "bounds": collapsed_snap.bounds})
    monkeypatch.setattr(mod, "capture_window", lambda _w: collapsed_snap)
    monkeypatch.setattr(mod, "ocr_region", lambda *_a, **_kw: [])
    monkeypatch.setattr(mod, "send_key_with_modifiers", lambda *_a: None)
    monkeypatch.setattr(mod, "_trigger_window_moments_menu", lambda: False)
    monkeypatch.setattr(mod, "click_screen_point", lambda x, y: clicks.append((x, y)))
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    _, _, is_standalone, _ = mod._open_moments_timeline(123)
    assert is_standalone is False
    assert len(clicks) == 1
    assert 60.0 <= clicks[0][0] <= 136.0 and 56.0 <= clicks[0][1] <= 96.0

    # 2. Ultra-wide sidebar (sidebar_x=520 on 720x560, right pane only 200pt wide):
    #    locate_moments_camera_button with min_x=524 ignores bright sidebar icons left of sidebar_x.
    wide_img = make_dark_wechat_window(720, 560, nav_x=60, sidebar_x=520, header_y=None, composer_y=None)
    dw = ImageDraw.Draw(wide_img)
    dw.rectangle((500, 20, 514, 34), fill=(215, 215, 218))  # bright '+' inside sidebar near x=507
    dw.rectangle((634, 20, 648, 34), fill=(215, 215, 218))  # embedded camera icon at W-79 = 641
    cam_x, cam_y = mod.locate_moments_camera_button(wide_img, is_standalone=False, min_x=524)
    assert abs(cam_x - 641.0) <= 4.0 and abs(cam_y - 27.0) <= 4.0


def test_moments_nav_rail_background_switch_restore_and_transient_unbacked_window(
    monkeypatch,
) -> None:
    import pytest
    import wechat_mcp.publish_moment_utils as mod
    from wechat_mcp.wechat_errors import WeChatOperationError
    from conftest import make_dark_wechat_window, make_snapshot

    # 1. Paint 4 realistic left nav_rail icons (Chats=green@118, Contacts@168+red badge, Favorites@216, Moments@264)
    img = make_dark_wechat_window(880, 720, nav_x=60, sidebar_x=290, header_y=52, composer_y=560)
    dw = ImageDraw.Draw(img)
    dw.rectangle((20, 110, 40, 126), fill=(7, 193, 96))  # green active Chats icon
    dw.rectangle((38, 104, 46, 112), fill=(250, 81, 81))  # red unread badge dot
    dw.rectangle((20, 160, 40, 176), fill=(165, 165, 170))  # Contacts
    dw.rectangle((20, 208, 40, 224), fill=(165, 165, 170))  # Favorites
    dw.rectangle((20, 256, 40, 272), fill=(165, 165, 170))  # Moments

    slots = mod._detect_nav_rail_icon_slots(img)
    assert len(slots) == 4
    assert slots[0][2] is True and all(not s[2] for s in slots[1:])
    assert abs(slots[3][1] - 264.0) <= 3.0

    # Clicking Moments slot switches state to Discover without sending Cmd+4 or menu bar action
    state = {"discover": False}
    clicks: list[tuple[float, float]] = []
    keys: list[int] = []
    snap = make_snapshot(img, window_id=11)

    def fake_click(sx: float, sy: float) -> None:
        clicks.append((sx, sy))
        if sx < 60.0 and abs(sy - 264.0) <= 10.0:
            state["discover"] = True

    monkeypatch.setattr(mod, "_find_standalone_moments_window", lambda _p: None)
    monkeypatch.setattr(mod, "find_main_wechat_window", lambda _p: {"window_id": 11, "bounds": snap.bounds})
    monkeypatch.setattr(mod, "capture_window", lambda _w: snap)
    monkeypatch.setattr(
        mod,
        "ocr_region",
        lambda _s, _r=None: (
            [
                OCRTextBox("Discover", Rect(76.0, 21.0, 61.0, 14.0), 0.99),
                OCRTextBox("Moments", Rect(104.0, 69.0, 63.0, 14.0), 0.99),
            ]
            if state["discover"]
            else []
        ),
    )
    monkeypatch.setattr(mod, "click_screen_point", fake_click)
    monkeypatch.setattr(mod, "send_key_with_modifiers", lambda kc, _fl: keys.append(kc))
    monkeypatch.setattr(
        mod,
        "_trigger_window_moments_menu",
        lambda: (_ for _ in ()).throw(AssertionError("menu bar must not be triggered")),
    )
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)

    _, _, is_st, switched = mod._open_moments_timeline(777)
    assert is_st is False and switched is True
    assert keys == []
    assert any(cx < 60.0 and abs(cy - 264.0) <= 6.0 for cx, cy in clicks)

    clicks.clear()
    mod._restore_chats_tab_if_switched(True, pid=777)
    assert keys == []
    assert len(clicks) == 1 and clicks[0][0] < 60.0 and abs(clicks[0][1] - 118.0) <= 6.0

    # 2. Transient unbacked CGWindow (`RuntimeError`) is skipped in both composer & standalone checks,
    #    while `WeChatOperationError` propagates!
    ghost_win = {"window_id": 701, "title": "Moments", "bounds": Rect(100, 100, 360, 480)}
    monkeypatch.setattr(mod, "list_wechat_windows", lambda _p: [ghost_win])
    monkeypatch.setattr(
        mod,
        "capture_window",
        lambda _w: (_ for _ in ()).throw(RuntimeError("CGWindowListCreateImage failed")),
    )
    assert mod._find_open_composer_and_timeline(777) == (None, None)
    assert mod._find_standalone_moments_window(777) is None

    # 3. _restore_chats_tab_if_switched when main window disappears does not leak Cmd+1 or raise
    keys.clear()
    monkeypatch.setattr(
        mod,
        "find_main_wechat_window",
        lambda _p: (_ for _ in ()).throw(RuntimeError("window closed")),
    )
    mod._restore_chats_tab_if_switched(True, pid=777)
    assert keys == []

    monkeypatch.setattr(
        mod,
        "capture_window",
        lambda _w: (_ for _ in ()).throw(
            WeChatOperationError("window_sharing_disabled", "sharing=0")
        ),
    )
    with pytest.raises(WeChatOperationError) as exc_info:
        mod._find_open_composer_and_timeline(777)
    assert exc_info.value.error_code == "window_sharing_disabled"


