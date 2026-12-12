from __future__ import annotations

from PIL import Image, ImageDraw

from wechat_mcp.publish_moment_utils import (
    _is_discover_row_selected,
    compute_moments_text_input_point,
    is_moments_composer_boxes,
    locate_moments_camera_button,
    publish_moment_without_media,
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


def test_publish_moment_without_media_draft_and_post_flows(monkeypatch) -> None:
    import wechat_mcp.publish_moment_utils as mod

    assert publish_moment_without_media("   ")["stage"] == "validate_input"

    composer_open = False
    composer_focused = False
    raised_wids: list[int] = []
    draft_text = ""
    long_presses: list[tuple[float, float]] = []
    keys_sent: list[int] = []

    main_bounds = Rect(1920.0, -367.0, 1080.0, 1879.0)
    comp_bounds = Rect(2280.0, 372.0, 360.0, 400.0)

    monkeypatch.setattr(mod, "activate_wechat", lambda: 2399)
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        mod,
        "_raise_wechat_window",
        lambda _pid, w: (raised_wids.append(w["window_id"]) or True),
    )

    def fake_list_wins(_pid: int):
        wins = [{"window_id": 1, "title": "Weixin", "bounds": main_bounds, "layer": 0}]
        if composer_open:
            wins.append(
                {"window_id": 2, "title": "Moments", "bounds": comp_bounds, "layer": 0}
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
        elif win["window_id"] == 2 and draft_text:
            # Green enabled Post button whenever draft_text is non-empty
            draw.rectangle((190, 336, 292, 368), fill=(7, 193, 96))
        return WindowSnapshot(
            window_id=win["window_id"],
            title=win["title"],
            bounds=win["bounds"],
            cg_image=None,
            image_1x=img,
        )

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None):
        if snap.window_id == 1:
            if region is not None and region.height <= 60.0:
                return []  # Started in Chats, not Discover
            return [
                OCRTextBox("Discover", Rect(76.0, 21.5, 61.0, 14.0), 0.99),
                OCRTextBox("Moments", Rect(104.0, 69.7, 63.0, 14.4), 0.99),
            ]
        boxes = [
            OCRTextBox("Mention", Rect(62.9, 207.6, 55.3, 12.9), 0.99),
            OCRTextBox("Visible To", Rect(64.0, 259.7, 65.1, 12.5), 0.99),
            OCRTextBox("Cancel", Rect(97.0, 346.9, 47.1, 13.2), 0.99),
            OCRTextBox("Post", Rect(226.0, 347.0, 31.0, 13.0), 0.99),
        ]
        if not draft_text:
            boxes.insert(
                0, OCRTextBox("Say something...", Rect(29.6, 34.9, 116.7, 18.5), 0.99)
            )
        else:
            boxes.insert(0, OCRTextBox(draft_text, Rect(30.0, 35.0, 180.0, 18.0), 0.99))
        return boxes

    def fake_long_press(sx: float, sy: float, hold_seconds: float = 1.4):
        nonlocal composer_open, composer_focused
        _ = hold_seconds
        long_presses.append((sx, sy))
        composer_open = True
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
        if (
            composer_open
            and abs(sx - (comp_bounds.x + 241.5)) <= 16.0
            and abs(sy - (comp_bounds.y + 353.5)) <= 16.0
        ):
            composer_open = False
            return
        # Simulate unfocused reused window requiring 1st click to activate window and 2nd click to focus input
        if composer_open and comp_bounds.contains_point(sx, sy):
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

    # 1. Draft mode (publish=False) leaves composer open with text populated
    res_draft = publish_moment_without_media("今天吃了好吃的午餐！🍜", publish=False)
    assert res_draft == {
        "ok": True,
        "content": "今天吃了好吃的午餐！🍜",
        "posted": False,
    }
    assert composer_open is True
    assert draft_text == "今天吃了好吃的午餐！🍜"
    assert len(long_presses) == 1

    # Simulate user clicking Weixin main window so Moments draft loses input focus before next call
    composer_focused = False

    # 2. Subsequent publish=True raises composer, clears old draft (verifying gray Post), pastes new text, and posts
    res_post = publish_moment_without_media("Final moment text", publish=True)
    assert res_post == {
        "ok": True,
        "content": "Final moment text",
        "posted": True,
    }
    assert 2 in raised_wids
    assert composer_open is False
    assert draft_text == "Final moment text"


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


