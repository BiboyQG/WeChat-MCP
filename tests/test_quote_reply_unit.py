from __future__ import annotations

from conftest import make_dark_wechat_window, make_snapshot
from PIL import Image, ImageDraw
import pytest

from wechat_mcp.fetch_messages_by_chat_utils import LocatedChatMessage
import wechat_mcp.reply_to_messages_by_chat_utils as rmu
from wechat_mcp.reply_to_messages_by_chat_utils import (
    QuoteReplyError,
    composer_has_unsent_content,
    compute_bubble_nudge_px,
    compute_composer_input_point_avoiding_quote,
    compute_quote_chip_close_point,
    compute_safe_bubble_right_click_point,
    detect_composer_quote_chip,
    find_quote_menu_item,
    find_unavailable_quote_notice,
    score_quote_candidate,
)
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def _loc_msg(
    sender: str,
    text: str,
    rect: Rect = Rect(368.0, 200.0, 260.0, 44.0),
    lines: list[OCRTextBox] | None = None,
) -> LocatedChatMessage:
    line_boxes = tuple(
        lines
        if lines is not None
        else [OCRTextBox(text, Rect(rect.x + 12.0, rect.y + 12.0, rect.width - 24.0, 16.0), 0.95)]
    )
    return LocatedChatMessage(
        sender=sender,  # type: ignore[arg-type]
        text=text,
        bubble_rect=rect,
        line_boxes=line_boxes,
    )


def test_score_quote_candidate_short_exact_sender_and_nested_demotion() -> None:
    # Short tokens ('ok', '好的') must NOT substring-match longer sentences
    longer_en = _loc_msg("OTHER", "ok, let's meet tomorrow at 3pm")
    exact_en_other = _loc_msg("OTHER", "OK")
    exact_en_me = _loc_msg("ME", "ok")
    longer_zh = _loc_msg("OTHER", "好的，明天下午见")
    exact_zh = _loc_msg("OTHER", "好的")

    assert score_quote_candidate(longer_en, "ok") == 0
    assert score_quote_candidate(exact_en_other, "ok") == 3
    assert score_quote_candidate(exact_en_other, "ok", quote_sender="ME") == 0
    assert score_quote_candidate(exact_en_me, "ok", quote_sender="ME") == 3
    assert score_quote_candidate(longer_zh, "好的") == 0
    assert score_quote_candidate(exact_zh, "好的") == 3

    # Nested quote footer demotion: original message scores 3, someone else's quoted footer scores 1
    orig = _loc_msg("OTHER", "量化公司那边出一份bench，我整个方法")
    nested = _loc_msg("ME", "赞成这个分工\n王含灵：量化公司那边出一份bench，我整个方法")
    assert score_quote_candidate(orig, "量化公司那边出一份bench") == 3
    assert score_quote_candidate(nested, "量化公司那边出一份bench") == 1


def test_safe_right_click_point_avoids_urls_and_clip_nudge_handles_500x444() -> None:
    ma = Rect(300.0, 52.0, 745.0, 600.0)

    # Bubble with URL on line 1 and plain text on line 2 -> clicks plain text line 2
    b_rect = Rect(368.0, 200.0, 360.0, 64.0)
    l_url = OCRTextBox("https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=", Rect(380.0, 210.0, 330.0, 16.0), 1.0)
    l_txt = OCRTextBox("这是相关工作整理", Rect(380.0, 234.0, 130.0, 16.0), 0.95)
    msg_mixed = _loc_msg("OTHER", f"{l_url.text}\n{l_txt.text}", rect=b_rect, lines=[l_url, l_txt])
    cx, cy = compute_safe_bubble_right_click_point(msg_mixed, ma)
    assert abs(cy - l_txt.rect.center[1]) <= 2.0
    assert b_rect.x < cx < b_rect.right

    # Pure-URL bubble -> clicks blank padding to the right of short line or inner top-left corner
    b_url_only = Rect(368.0, 300.0, 360.0, 42.0)
    short_url = OCRTextBox("https://a.co/x", Rect(380.0, 312.0, 96.0, 16.0), 1.0)
    msg_url = _loc_msg("OTHER", short_url.text, rect=b_url_only, lines=[short_url])
    ux, uy = compute_safe_bubble_right_click_point(msg_url, ma)
    assert ux > short_url.rect.right

    # Clipping nudge & 500x444 cross-viewport tall bubble clamp
    short_ma = Rect(136.0, 52.0, 364.0, 193.0)
    assert compute_bubble_nudge_px(Rect(180.0, 50.0, 220.0, 44.0), short_ma, at_top=False) > 0.0
    assert compute_bubble_nudge_px(Rect(180.0, 50.0, 220.0, 44.0), short_ma, at_top=True) == 0.0
    assert compute_bubble_nudge_px(Rect(180.0, 220.0, 220.0, 44.0), short_ma, at_top=False) < 0.0
    # Tall 185pt bubble on 193pt viewport must return 0.0 (no oscillation)
    assert compute_bubble_nudge_px(Rect(180.0, 54.0, 220.0, 185.0), short_ma, at_top=False) == 0.0

    # Quote menu item requires overlay window OR sibling menu action
    chat_word = [OCRTextBox("引用", Rect(400.0, 220.0, 32.0, 16.0), 0.95)]
    assert find_quote_menu_item(chat_word, from_overlay_window=False) == (None, False)
    assert find_quote_menu_item(chat_word, from_overlay_window=True)[0] is not None
    with_sibling = [
        OCRTextBox("Copy", Rect(400.0, 200.0, 40.0, 16.0), 0.98),
        OCRTextBox("Quote", Rect(400.0, 224.0, 44.0, 16.0), 0.98),
    ]
    q_item, detected = find_quote_menu_item(with_sibling, from_overlay_window=False)
    assert detected is True and q_item is not None and q_item.text == "Quote"

    # Real 1x 1080p display OCR boxes where left SVG icons merge as 'G Quote' / '→ Forward...'
    real_1x_menu = [
        OCRTextBox("COpy", Rect(14, 12, 54, 16), 0.92),
        OCRTextBox("→ Forward...", Rect(14, 120, 96, 16), 0.95),
        OCRTextBox("G Quote", Rect(14, 290, 74, 16), 0.96),
    ]
    q_1x, det_1x = find_quote_menu_item(real_1x_menu, from_overlay_window=True)
    assert det_1x is True and q_1x is not None and q_1x.text == "G Quote"
    assert find_quote_menu_item([], from_overlay_window=True) == (None, False)

    assert find_unavailable_quote_notice([OCRTextBox("Quoted content was recalled", Rect(420, 300, 180, 18), 0.9)]) is not None

    # Composer input point avoids attached lower quote chip
    comp = Rect(300.0, 652.0, 745.0, 140.0)
    q_chip = [OCRTextBox("王含灵：量化公司那边出一份bench", Rect(320.0, 725.0, 240.0, 20.0), 0.95)]
    ix, iy = compute_composer_input_point_avoiding_quote(comp, q_chip)
    assert comp.y + 10.0 <= iy < 725.0


def test_send_quoted_messages_scrolls_attaches_sends_and_restores_on_abort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Synthesize a scrollable 2-screen chat window (height=600, header_y=51, composer_y=450)
    win_w, win_h = 800, 600
    ma = Rect(250.0, 52.0, 550.0, 398.0)
    state = {"scroll_pos": 200, "quote_attached": False, "menu_open": False}
    pasted: list[str] = []
    returns: list[int] = []
    right_clicks: list[tuple[float, float]] = []

    def render_frame() -> WindowSnapshot:
        img = make_dark_wechat_window(
            win_w, win_h, nav_x=60, sidebar_x=250, header_y=51, composer_y=450
        )
        d = ImageDraw.Draw(img)

        # World bubbles at world_y = 90 (older target) and world_y = 420 (newest bottom)
        for wy, text in [(90, "Earlier research proposal"), (420, "Latest ping")]:
            sy = wy - state["scroll_pos"] + 52
            if 52 <= sy <= 410:
                d.rectangle((268, sy, 304, sy + 36), fill=(90, 130, 180))
                d.rectangle((316, sy, 620, sy + 44), fill=(47, 47, 48))

        if state["quote_attached"]:
            d.rectangle((270, 520, 560, 544), fill=(58, 58, 60))

        return WindowSnapshot(
            window_id=10,
            title="Weixin",
            bounds=Rect(0.0, 0.0, float(win_w), float(win_h)),
            cg_image=None,
            image_1x=img,
        )

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 99:
            return [
                OCRTextBox("Copy", Rect(10.0, 8.0, 48.0, 16.0), 0.99),
                OCRTextBox("Quote", Rect(10.0, 32.0, 52.0, 16.0), 0.99),
            ]
        boxes: list[OCRTextBox] = []
        for wy, text in [(90, "Earlier research proposal"), (420, "Latest ping")]:
            sy = wy - state["scroll_pos"] + 52
            if 52 <= sy <= 410:
                b = OCRTextBox(text, Rect(328.0, float(sy + 12), 220.0, 16.0), 0.98)
                if region is None or region.contains_point(*b.rect.center):
                    boxes.append(b)
        if state["quote_attached"]:
            qb = OCRTextBox("王含灵: Earlier research proposal", Rect(278.0, 524.0, 240.0, 16.0), 0.95)
            if region is None or region.contains_point(*qb.rect.center):
                boxes.append(qb)
        return boxes

    menu_win = {
        "window_id": 99,
        "title": "",
        "layer": 101,
        "bounds": Rect(340.0, 140.0, 110.0, 80.0),
    }

    def fake_capture(win_info):
        if win_info["window_id"] == 99:
            return WindowSnapshot(99, "", menu_win["bounds"], None, Image.new("RGB", (110, 80), (45, 45, 45)))
        return render_frame()

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 123)
    monkeypatch.setattr(rmu, "find_main_wechat_window", lambda _pid: {"window_id": 10, "bounds": Rect(0, 0, 800, 600)})
    monkeypatch.setattr(rmu, "capture_window", fake_capture)
    monkeypatch.setattr(rmu, "ocr_region", fake_ocr)
    monkeypatch.setattr(
        rmu,
        "scroll_to_bottom",
        lambda _pid: (state.__setitem__("scroll_pos", 200) or (render_frame(), ma, 1)),
    )
    monkeypatch.setattr(
        rmu,
        "post_scroll",
        lambda _c, d: state.__setitem__("scroll_pos", max(0, min(200, state["scroll_pos"] - d * 14))),
    )
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: ([menu_win] if state["menu_open"] and 99 not in kw.get("exclude_window_ids", set()) else []),
    )
    monkeypatch.setattr(
        rmu,
        "right_click_screen_point",
        lambda sx, sy: (right_clicks.append((sx, sy)) or state.__setitem__("menu_open", True)),
    )

    def fake_left_click(sx: float, sy: float) -> None:
        if state["menu_open"] and menu_win["bounds"].contains_point(sx, sy):
            state["menu_open"] = False
            state["quote_attached"] = True

    def fake_return() -> None:
        returns.append(1)
        state["quote_attached"] = False

    monkeypatch.setattr(rmu, "click_screen_point", fake_left_click)
    monkeypatch.setattr(rmu, "paste_text", lambda txt, select_all=False: pasted.append(txt))
    monkeypatch.setattr(rmu, "press_return", fake_return)
    monkeypatch.setattr(rmu, "press_escape", lambda: state.__setitem__("menu_open", False))
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    sent, quoted = rmu.send_quoted_messages(
        ["同意这个方案", "下午细聊"],
        quote_message="Earlier research proposal",
        quote_sender="OTHER",
    )
    assert sent == ["同意这个方案", "下午细聊"]
    assert quoted == {"sender": "OTHER", "text": "Earlier research proposal"}
    assert len(right_clicks) == 1
    assert pasted == ["同意这个方案", "下午细聊"]
    assert len(returns) == 2

    # Missing quote target after scrolling up must restore scroll_pos back to bottom (200)
    restore_called = {"ok": False}

    def fake_restore(_pid, _snap, _ma, _down_sign, max_rounds=18):
        state["scroll_pos"] = 200
        restore_called["ok"] = True
        return render_frame(), ma

    monkeypatch.setattr(rmu, "_scroll_down_until_bottom", fake_restore)
    with pytest.raises(QuoteReplyError) as exc_info:
        rmu.send_quoted_messages(["回复"], quote_message="Nonexistent message xyz")
    assert exc_info.value.error_code == "quote_target_not_found"
    assert restore_called["ok"] is True
    assert state["scroll_pos"] == 200


def test_round1_review_regressions_quote_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ma = Rect(300.0, 52.0, 745.0, 600.0)

    # 1. Soft-wrapped 2-line URL continuation line must ALSO be avoided on right-click
    b_wrap = Rect(368.0, 200.0, 310.0, 88.0)
    u_ln1 = OCRTextBox(
        "https://docs.qq.com/doc/DVnVWa0VjeFd0",
        Rect(380.0, 210.0, 286.0, 16.0),
        1.0,
    )
    u_ln2 = OCRTextBox(
        "WGZk?dver=2.1.27849301",
        Rect(380.0, 232.0, 182.0, 16.0),
        1.0,
    )
    txt_ln3 = OCRTextBox("请看上面的实验文档", Rect(380.0, 254.0, 140.0, 16.0), 0.98)
    msg_wrapped = _loc_msg(
        "OTHER",
        "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=2.1.27849301\n请看上面的实验文档",
        rect=b_wrap,
        lines=[u_ln1, u_ln2, txt_ln3],
    )
    wx, wy = compute_safe_bubble_right_click_point(msg_wrapped, ma)
    assert abs(wy - txt_ln3.rect.center[1]) <= 4.0

    # 2. Trailing URL line is NOT demoted to tier=1 by _NESTED_QUOTE_FOOTER_RE
    msg_trailing_url = _loc_msg(
        "OTHER",
        "相关工作整理如下\nhttps://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver=",
    )
    assert (
        score_quote_candidate(
            msg_trailing_url, "https://docs.qq.com/doc/DVnVWa0VjeFd0WGZk?dver="
        )
        == 3
    )

    # 3. Bottom-near bubble at_bottom=True returns 0.0 nudge so duplicate 'ok' never drifts
    assert (
        compute_bubble_nudge_px(
            Rect(368.0, 616.0, 120.0, 34.0), ma, at_top=False, at_bottom=True
        )
        == 0.0
    )

    # 4. Compact 95pt & 86pt composers avoid BOTH quote chip [q_top, q_bot] and bottom toolbar
    compact_comp = Rect(250.0, 465.0, 470.0, 95.0)  # bottom = 560, toolbar >= 516
    comp_boxes = [
        OCRTextBox("王含灵：相关工作整理", Rect(266.0, 472.0, 180.0, 16.0), 0.96),
        OCRTextBox("发送(S)", Rect(648.0, 528.0, 56.0, 20.0), 0.98),
    ]
    _, c_iy = compute_composer_input_point_avoiding_quote(compact_comp, comp_boxes)
    assert c_iy <= compact_comp.bottom - 48.0

    tight_comp = Rect(250.0, 500.0, 470.0, 86.0)
    tight_chip = [OCRTextBox("引用预览", Rect(266.0, 512.0, 140.0, 18.0), 0.96)]
    _, t_iy = compute_composer_input_point_avoiding_quote(tight_comp, tight_chip)
    assert not (512.0 <= t_iy <= 530.0)
    assert t_iy <= tight_comp.bottom - 48.0

    # 5. Unchanged composer pixels MUST fail quote_attach_failed even when '发送(S)' OCR box exists,
    #    and 1-screen 'Key: Value' tier-1 message succeeds when composer pixels DO change
    win_w, win_h = 800, 600
    attach_ok = {"enabled": False}

    def render_one_screen(with_chip: bool) -> WindowSnapshot:
        img = make_dark_wechat_window(
            win_w, win_h, nav_x=60, sidebar_x=250, header_y=51, composer_y=450
        )
        d = ImageDraw.Draw(img)
        d.rectangle((268, 220, 304, 256), fill=(90, 130, 180))
        d.rectangle((316, 220, 620, 276), fill=(47, 47, 48))
        if with_chip:
            d.rectangle((270, 520, 560, 544), fill=(58, 58, 60))
        return make_snapshot(img, window_id=10)

    menu_win = {"window_id": 99, "title": "", "layer": 101, "bounds": Rect(340, 240, 110, 80)}
    st = {"menu": False, "chip": False}

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 123)
    monkeypatch.setattr(rmu, "find_main_wechat_window", lambda _p: {"window_id": 10, "title": "Weixin", "bounds": Rect(0, 0, 800, 600)})
    monkeypatch.setattr(
        rmu,
        "capture_window",
        lambda w: WindowSnapshot(99, "", menu_win["bounds"], None, Image.new("RGB", (110, 80), (45, 45, 45)))
        if w["window_id"] == 99
        else render_one_screen(st["chip"]),
    )
    monkeypatch.setattr(
        rmu,
        "ocr_region",
        lambda snap, reg=None: (
            [OCRTextBox("Quote", Rect(10, 32, 52, 16), 0.99)]
            if snap.window_id == 99
            else [
                b
                for b in [
                    OCRTextBox("实验跑完了", Rect(328, 228, 120, 16), 0.98),
                    OCRTextBox("结论：新方法提升 4.2%", Rect(328, 250, 190, 16), 0.98),
                    OCRTextBox("发送(S)", Rect(710, 552, 60, 18), 0.98),
                ]
                if reg is None or reg.contains_point(*b.rect.center)
            ]
        ),
    )
    monkeypatch.setattr(
        rmu,
        "scroll_to_bottom",
        lambda _p: (render_one_screen(False), Rect(250, 52, 550, 398), 1),
    )
    monkeypatch.setattr(rmu, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: ([menu_win] if st["menu"] and 99 not in kw.get("exclude_window_ids", set()) else []),
    )
    monkeypatch.setattr(rmu, "right_click_screen_point", lambda *_a: st.__setitem__("menu", True))
    monkeypatch.setattr(
        rmu,
        "click_screen_point",
        lambda sx, sy: (
            st.__setitem__("menu", False) or st.__setitem__("chip", attach_ok["enabled"])
            if st["menu"] and menu_win["bounds"].contains_point(sx, sy)
            else None
        ),
    )
    monkeypatch.setattr(rmu, "paste_text", lambda *_a, **_kw: None)
    monkeypatch.setattr(rmu, "press_return", lambda: st.__setitem__("chip", False))
    monkeypatch.setattr(rmu, "press_escape", lambda: st.__setitem__("menu", False))
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    # First: attach_ok=False -> composer doesn't change, '发送(S)' present -> must raise quote_attach_failed
    with pytest.raises(QuoteReplyError) as attach_err:
        rmu.send_quoted_messages(["收到"], quote_message="新方法提升 4.2%")
    assert attach_err.value.error_code == "quote_attach_failed"

    # Second: attach_ok=True -> '结论：新方法提升 4.2%' (tier 1) on 1-screen chat succeeds cleanly!
    attach_ok["enabled"] = True
    st["chip"] = False
    sent, quoted = rmu.send_quoted_messages(["收到"], quote_message="新方法提升 4.2%")
    assert sent == ["收到"]
    assert "新方法提升 4.2%" in quoted["text"]


def test_post_quote_ocr_targets_composer_when_attached_and_toast_only_when_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    win_w, win_h = 800, 600
    ma = Rect(250.0, 52.0, 550.0, 400.0)
    expected_composer = Rect(250.0, 452.0, 550.0, 148.0)
    menu_win = {
        "window_id": 99,
        "title": "",
        "layer": 101,
        "bounds": Rect(340.0, 150.0, 110.0, 80.0),
    }
    state = {
        "menu_open": False,
        "quote_clicked": False,
        "sent": False,
        "mode": "attached",  # "attached" | "toast_unavailable" | "silent_fail"
        "include_history_false_positive": True,
    }
    post_quote_ocr_regions: list[Rect | None] = []
    layout_calls = {"n": 0}
    orig_layout = rmu.detect_main_window_layout

    def render_window() -> WindowSnapshot:
        img = make_dark_wechat_window(
            win_w, win_h, nav_x=60, sidebar_x=250, header_y=51, composer_y=450
        )
        d = ImageDraw.Draw(img)
        # Target bubble + visible history bubble mentioning "引用内容不存在"
        d.rectangle((268, 130, 304, 166), fill=(90, 130, 180))
        d.rectangle((316, 130, 610, 174), fill=(47, 47, 48))
        if state["include_history_false_positive"]:
            d.rectangle((268, 230, 304, 266), fill=(90, 130, 180))
            d.rectangle((316, 230, 640, 274), fill=(47, 47, 48))
        if state["quote_clicked"] and state["mode"] == "attached" and not state["sent"]:
            d.rectangle((270, 520, 560, 544), fill=(58, 58, 60))
        return make_snapshot(img, window_id=10)

    def spy_layout(im: Image.Image):
        layout_calls["n"] += 1
        return orig_layout(im)

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 99:
            return [
                OCRTextBox("Copy", Rect(10.0, 8.0, 48.0, 16.0), 0.99),
                OCRTextBox("Quote", Rect(10.0, 32.0, 52.0, 16.0), 0.99),
            ]
        if state["quote_clicked"]:
            post_quote_ocr_regions.append(region)
        candidates = [
            OCRTextBox("Please check the draft", Rect(328.0, 144.0, 190.0, 16.0), 0.99),
            OCRTextBox("发送(S)", Rect(710.0, 552.0, 60.0, 18.0), 0.98),
        ]
        if state["include_history_false_positive"]:
            candidates.append(
                OCRTextBox(
                    "上次遇到的报错是引用内容不存在",
                    Rect(328.0, 244.0, 240.0, 16.0),
                    0.99,
                )
            )
        if state["quote_clicked"] and state["mode"] == "attached":
            candidates.append(
                OCRTextBox(
                    "Alice: Please check the draft",
                    Rect(278.0, 524.0, 230.0, 16.0),
                    0.96,
                )
            )
        if state["quote_clicked"] and state["mode"] == "toast_unavailable":
            candidates.append(
                OCRTextBox("引用内容已撤回", Rect(430.0, 310.0, 120.0, 18.0), 0.97)
            )
        return [
            b
            for b in candidates
            if region is None or region.contains_point(*b.rect.center)
        ]

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 123)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 10, "bounds": Rect(0.0, 0.0, 800.0, 600.0)},
    )
    monkeypatch.setattr(
        rmu,
        "capture_window",
        lambda w: make_snapshot(
            Image.new("RGB", (110, 80), (45, 45, 45)),
            bounds=menu_win["bounds"],
            window_id=99,
            title="",
        )
        if w["window_id"] == 99
        else render_window(),
    )
    monkeypatch.setattr(rmu, "detect_main_window_layout", spy_layout)
    monkeypatch.setattr(rmu, "ocr_region", fake_ocr)
    monkeypatch.setattr(rmu, "scroll_to_bottom", lambda _pid: (render_window(), ma, 1))
    monkeypatch.setattr(rmu, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: (
            [menu_win]
            if state["menu_open"] and 99 not in kw.get("exclude_window_ids", set())
            else []
        ),
    )
    monkeypatch.setattr(
        rmu, "right_click_screen_point", lambda *_a: state.__setitem__("menu_open", True)
    )

    def fake_click(sx: float, sy: float) -> None:
        if state["menu_open"] and menu_win["bounds"].contains_point(sx, sy):
            state["menu_open"] = False
            state["quote_clicked"] = True

    monkeypatch.setattr(rmu, "click_screen_point", fake_click)
    monkeypatch.setattr(rmu, "paste_text", lambda *_a, **_kw: None)
    monkeypatch.setattr(rmu, "press_return", lambda: state.__setitem__("sent", True))
    monkeypatch.setattr(rmu, "press_escape", lambda: state.__setitem__("menu_open", False))
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    # 1. Attached quote chip: 2D pill detector confirms attachment with ZERO post-Quote OCR
    #    (ignoring "引用内容不存在" in chat history) and runs detect_main_window_layout once.
    sent, quoted = rmu.send_quoted_messages(
        ["收到"], quote_message="Please check the draft"
    )
    assert sent == ["收到"]
    assert quoted == {"sender": "OTHER", "text": "Please check the draft"}
    assert expected_composer == Rect(250.0, 452.0, 550.0, 148.0)
    assert post_quote_ocr_regions == []
    assert layout_calls["n"] == 1

    # 2. Unchanged composer with toast -> scans toast_scan_region and reports quoted_content_unavailable
    state.update(
        {
            "menu_open": False,
            "quote_clicked": False,
            "sent": False,
            "mode": "toast_unavailable",
            "include_history_false_positive": False,
        }
    )
    post_quote_ocr_regions.clear()
    with pytest.raises(QuoteReplyError) as unavail_err:
        rmu.send_quoted_messages(["收到"], quote_message="Please check the draft")
    assert unavail_err.value.error_code == "quoted_content_unavailable"
    assert len(post_quote_ocr_regions) == 1
    assert post_quote_ocr_regions[0] == Rect(250.0, 0.0, 550.0, 600.0)

    # 3. Unchanged composer without toast -> reports quote_attach_failed
    state.update({"menu_open": False, "quote_clicked": False, "sent": False, "mode": "silent_fail"})
    post_quote_ocr_regions.clear()
    with pytest.raises(QuoteReplyError) as attach_err:
        rmu.send_quoted_messages(["收到"], quote_message="Please check the draft")
    assert attach_err.value.error_code == "quote_attach_failed"
    assert post_quote_ocr_regions == [Rect(250.0, 0.0, 550.0, 600.0)]


def test_capture_quote_menu_target_fast_exits_non_quotable_overlay_and_skips_unchanged_crop_ocr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # (a) Non-quotable overlay menu (detected=True, q_box=None): skips main_win fallback,
    #     confirms once after 0.08s, and returns (None, True) immediately.
    ov_win = {
        "window_id": 77,
        "title": "",
        "layer": 101,
        "bounds": Rect(350.0, 220.0, 110.0, 72.0),
    }
    counts = {"ov_ocr": 0, "main_capture": 0, "main_ocr": 0}
    sleeps: list[float] = []

    monkeypatch.setattr(rmu, "list_wechat_overlay_windows", lambda *_a, **_kw: [ov_win])
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 10, "bounds": Rect(0.0, 0.0, 800.0, 600.0)},
    )

    def fake_capture_overlay_case(win_info):
        if win_info["window_id"] == 77:
            return make_snapshot(
                Image.new("RGB", (110, 72), (45, 45, 45)),
                bounds=ov_win["bounds"],
                window_id=77,
                title="",
            )
        counts["main_capture"] += 1
        return make_snapshot(
            make_dark_wechat_window(800, 600, sidebar_x=250, composer_y=450),
            window_id=10,
        )

    def fake_ocr_overlay_case(snap: WindowSnapshot, _region: Rect | None = None):
        if snap.window_id == 77:
            counts["ov_ocr"] += 1
            return [
                OCRTextBox("Copy", Rect(12.0, 10.0, 44.0, 16.0), 0.99),
                OCRTextBox("Delete", Rect(12.0, 34.0, 52.0, 16.0), 0.99),
            ]
        counts["main_ocr"] += 1
        return []

    monkeypatch.setattr(rmu, "capture_window", fake_capture_overlay_case)
    monkeypatch.setattr(rmu, "ocr_region", fake_ocr_overlay_case)
    monkeypatch.setattr(rmu.time, "sleep", lambda s: sleeps.append(round(float(s), 3)))

    pt, saw_menu = rmu._capture_quote_menu_target(
        123, set(), 360.0, 230.0, timeout=1.1
    )
    assert (pt, saw_menu) == (None, True)
    assert counts["ov_ocr"] == 2
    assert counts["main_capture"] == 0
    assert counts["main_ocr"] == 0
    assert sleeps == [0.08]

    # (b) Empty near_overlays: skips duplicate main_win crop OCR while crop_sig is unchanged,
    #     and re-OCRs immediately once an in-window menu alters crop_region pixels.
    base_main_img = make_dark_wechat_window(800, 600, sidebar_x=250, composer_y=450)
    menu_main_img = base_main_img.copy()
    ImageDraw.Draw(menu_main_img).rectangle((370, 220, 480, 310), fill=(242, 242, 245))

    poll_state = {"poll": 0, "show_menu_at": 999, "main_captures": 0, "main_ocrs": 0}
    clock = {"t": 100.0}

    monkeypatch.setattr(rmu, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(rmu.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        rmu.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + float(s))
    )

    def fake_capture_main_only(_win_info):
        poll_state["main_captures"] += 1
        idx = poll_state["poll"]
        poll_state["poll"] += 1
        img = menu_main_img if idx >= poll_state["show_menu_at"] else base_main_img
        return make_snapshot(img, window_id=10)

    def fake_ocr_main_only(_snap: WindowSnapshot, _region: Rect | None = None):
        poll_state["main_ocrs"] += 1
        if poll_state["poll"] - 1 >= poll_state["show_menu_at"]:
            return [
                OCRTextBox("Copy", Rect(382.0, 232.0, 46.0, 16.0), 0.99),
                OCRTextBox("Quote", Rect(382.0, 260.0, 50.0, 16.0), 0.99),
            ]
        return []

    monkeypatch.setattr(rmu, "capture_window", fake_capture_main_only)
    monkeypatch.setattr(rmu, "ocr_region", fake_ocr_main_only)

    pt_none, saw_none = rmu._capture_quote_menu_target(
        123, set(), 390.0, 250.0, timeout=0.45
    )
    assert (pt_none, saw_none) == (None, False)
    assert poll_state["main_captures"] >= 4
    assert poll_state["main_ocrs"] == 1

    # Now let an in-window context menu appear on poll index 2 (after 2 unchanged negative polls 0 & 1)
    poll_state.update({"poll": 0, "show_menu_at": 2, "main_captures": 0, "main_ocrs": 0})
    pt_hit, saw_hit = rmu._capture_quote_menu_target(
        123, set(), 390.0, 250.0, timeout=0.60
    )
    assert saw_hit is True and pt_hit == (407.0, 268.0)
    assert poll_state["main_captures"] == 3
    assert poll_state["main_ocrs"] == 2

    # Empty chat canvas without bubbles skips ocr_region during history scan
    empty_ocr_calls = {"n": 0}
    monkeypatch.setattr(
        rmu,
        "ocr_region",
        lambda *_a, **_kw: empty_ocr_calls.__setitem__("n", empty_ocr_calls["n"] + 1) or [],
    )
    assert (
        rmu._locate_visible_messages(
            make_snapshot(base_main_img, window_id=10),
            Rect(250.0, 52.0, 550.0, 400.0),
        )
        == []
    )
    assert empty_ocr_calls["n"] == 0


def test_detect_composer_quote_chip_and_tall_1080x1879_upper_line_avoidance() -> None:
    # Exact reproduction of 1080x1879 portrait composer (composer_y=1680, height=199)
    # where the attached CJK quote pill sits right below empty QTextEdit at y=1716..1740.
    tall_comp = Rect(300.0, 1680.0, 780.0, 199.0)
    dark_img = make_dark_wechat_window(
        1080, 1879, nav_x=60, sidebar_x=300, header_y=52, composer_y=1680
    )
    d_dark = ImageDraw.Draw(dark_img)

    # Focused 2px blinking caret alone: neither a quote chip nor unsent content
    d_dark.rectangle((316, 1690, 317, 1706), fill=(228, 228, 230))
    assert detect_composer_quote_chip(dark_img, tall_comp) is None
    assert composer_has_unsent_content(dark_img, tall_comp) is False

    # Draw Dark Mode rounded gray quote pill with bright text strokes and a bg-matching emoji pupil
    d_dark.rounded_rectangle((316, 1716, 584, 1740), radius=4, fill=(49, 49, 51))
    d_dark.rectangle((326, 1723, 540, 1733), fill=(168, 168, 172))
    d_dark.rectangle((410, 1725, 413, 1730), fill=(30, 30, 31))  # 4px dark pupil inside pill
    d_dark.line((569, 1724, 577, 1732), fill=(150, 150, 154), width=1)
    d_dark.line((569, 1732, 577, 1724), fill=(150, 150, 154), width=1)

    chip_dark = detect_composer_quote_chip(dark_img, tall_comp)
    assert chip_dark is not None
    assert abs(chip_dark.x - 316.0) <= 3.0
    assert abs(chip_dark.y - 1716.0) <= 2.0
    assert abs(chip_dark.right - 585.0) <= 3.0
    assert abs(chip_dark.bottom - 1741.0) <= 2.0
    assert composer_has_unsent_content(dark_img, tall_comp) is True
    padded_dark = Rect(chip_dark.x - 3, chip_dark.y - 3, chip_dark.width + 6, chip_dark.height + 6)
    assert composer_has_unsent_content(dark_img, tall_comp, exclude_rect=padded_dark) is False

    # Input point MUST land strictly above the y=1716..1740 quote pill (never at q_bot + 4 = 1737!)
    _, iy_rect = compute_composer_input_point_avoiding_quote(
        tall_comp, [], quote_rect=chip_dark
    )
    assert tall_comp.y + 8.0 <= iy_rect <= 1712.0

    cjk_ocr = [
        OCRTextBox(
            "王含灵：总之就是量化公司那边出一份 bench",
            Rect(324.0, 1720.0, 236.0, 13.0),
            0.97,
        )
    ]
    _, iy_ocr = compute_composer_input_point_avoiding_quote(tall_comp, cjk_ocr)
    assert tall_comp.y + 8.0 <= iy_ocr <= 1712.0

    # Light Mode quote pill detection + rejection of plain unquoted draft glyphs
    light_img = Image.new("RGB", (1080, 1879), (250, 250, 250))
    d_light = ImageDraw.Draw(light_img)
    # Sparse typed glyphs directly on white background -> unsent content=True, quote_chip=None
    for gx in range(318, 460, 16):
        d_light.rectangle((gx, 1692, gx + 9, 1704), fill=(35, 35, 38))
    assert detect_composer_quote_chip(light_img, tall_comp) is None
    assert composer_has_unsent_content(light_img, tall_comp) is True

    # Attach Light Mode darker-gray rounded pill beneath the typed draft
    d_light.rounded_rectangle((316, 1718, 560, 1742), radius=4, fill=(232, 232, 234))
    d_light.rectangle((326, 1725, 518, 1735), fill=(96, 96, 100))
    chip_light = detect_composer_quote_chip(light_img, tall_comp)
    assert chip_light is not None
    assert abs(chip_light.y - 1718.0) <= 2.0
    close_x, close_y = compute_quote_chip_close_point(chip_light)
    assert chip_light.right - 16.0 <= close_x <= chip_light.right - 7.0
    assert abs(close_y - chip_light.center[1]) <= 1.0


def test_stale_quote_cleanup_blinking_caret_focus_retry_and_send_failed_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    win_w, win_h = 1080, 1879
    ma = Rect(300.0, 52.0, 780.0, 1628.0)
    comp = Rect(300.0, 1680.0, 780.0, 199.0)
    stale_rect = Rect(316.0, 1716.0, 250.0, 24.0)
    fresh_rect = Rect(316.0, 1716.0, 268.0, 24.0)
    menu_win = {
        "window_id": 99,
        "title": "",
        "layer": 101,
        "bounds": Rect(420.0, 960.0, 140.0, 96.0),
    }

    st = {
        "stale_chip": True,
        "fresh_chip": False,
        "menu_open": False,
        "focused": True,
        "pasted_text": "",
        "show_caret": True,
        "block_return": False,
        "pre_draft": False,
    }
    clicks: list[tuple[float, float]] = []
    paste_calls: list[str] = []
    cleared_calls: list[int] = []

    def render_main() -> WindowSnapshot:
        img = make_dark_wechat_window(
            win_w, win_h, nav_x=60, sidebar_x=300, header_y=52, composer_y=1680
        )
        d = ImageDraw.Draw(img)
        # Target message bubble in history
        d.rectangle((318, 980, 354, 1016), fill=(90, 130, 180))
        d.rectangle((366, 980, 740, 1026), fill=(47, 47, 48))

        if st["show_caret"] and st["focused"]:
            d.rectangle((316, 1690, 317, 1706), fill=(228, 228, 230))
        if st["pre_draft"]:
            d.rectangle((320, 1691, 430, 1705), fill=(215, 215, 218))
        if st["pasted_text"]:
            x_txt = 438 if st["pre_draft"] else 320
            d.rectangle((x_txt, 1691, x_txt + 120, 1705), fill=(215, 215, 218))
        if st["stale_chip"]:
            d.rounded_rectangle(
                (
                    int(stale_rect.x),
                    int(stale_rect.y),
                    int(stale_rect.right - 1),
                    int(stale_rect.bottom - 1),
                ),
                radius=4,
                fill=(54, 54, 56),
            )
        if st["fresh_chip"]:
            d.rounded_rectangle(
                (
                    int(fresh_rect.x),
                    int(fresh_rect.y),
                    int(fresh_rect.right - 1),
                    int(fresh_rect.bottom - 1),
                ),
                radius=4,
                fill=(54, 54, 56),
            )
        return make_snapshot(img, window_id=10)

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 99:
            return [
                OCRTextBox("Copy", Rect(12.0, 10.0, 48.0, 16.0), 0.99),
                OCRTextBox("Quote", Rect(12.0, 38.0, 54.0, 16.0), 0.99),
            ]
        msg_box = OCRTextBox(
            "总之就是量化公司那边出一份 bench，我整个方法这样",
            Rect(378.0, 994.0, 340.0, 16.0),
            0.99,
        )
        if region is None or region.contains_point(*msg_box.rect.center):
            return [msg_box]
        return []

    def fake_click(sx: float, sy: float) -> None:
        clicks.append((sx, sy))
        if st["menu_open"] and menu_win["bounds"].contains_point(sx, sy):
            st["menu_open"] = False
            st["fresh_chip"] = True
            return
        if st["stale_chip"] and Rect(
            stale_rect.right - 22.0, stale_rect.y, 22.0, stale_rect.height
        ).contains_point(sx, sy):
            st["stale_chip"] = False
            return
        if st["fresh_chip"] and Rect(
            fresh_rect.right - 22.0, fresh_rect.y, 22.0, fresh_rect.height
        ).contains_point(sx, sy):
            st["fresh_chip"] = False
            return
        # Clicking inside the quote pill body steals focus from QTextEdit!
        if st["fresh_chip"] and fresh_rect.contains_point(sx, sy):
            st["focused"] = False
            return
        # Clicking QTextEdit line-1 region above the pill focuses QTextEdit!
        if Rect(comp.x, comp.y + 6.0, comp.width, 30.0).contains_point(sx, sy):
            st["focused"] = True

    def fake_paste(txt: str, select_all: bool = False) -> None:
        paste_calls.append(txt)
        if st["focused"]:
            st["pasted_text"] = txt if select_all else (st["pasted_text"] + txt)

    def fake_return() -> None:
        if st["focused"] and not st["block_return"] and (st["pasted_text"] or st["pre_draft"]):
            st["fresh_chip"] = False
            st["pasted_text"] = ""
            st["pre_draft"] = False

    def fake_clear() -> None:
        cleared_calls.append(1)
        if st["focused"]:
            st["pasted_text"] = ""

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 123)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(win_w), float(win_h))},
    )
    monkeypatch.setattr(
        rmu,
        "capture_window",
        lambda w: make_snapshot(
            Image.new("RGB", (140, 96), (45, 45, 45)),
            bounds=menu_win["bounds"],
            window_id=99,
            title="",
        )
        if w["window_id"] == 99
        else render_main(),
    )
    monkeypatch.setattr(rmu, "ocr_region", fake_ocr)
    monkeypatch.setattr(rmu, "scroll_to_bottom", lambda _pid: (render_main(), ma, 1))
    monkeypatch.setattr(rmu, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: (
            [menu_win]
            if st["menu_open"] and 99 not in kw.get("exclude_window_ids", set())
            else []
        ),
    )
    monkeypatch.setattr(
        rmu, "right_click_screen_point", lambda *_a: st.__setitem__("menu_open", True)
    )
    monkeypatch.setattr(rmu, "click_screen_point", fake_click)
    monkeypatch.setattr(rmu, "paste_text", fake_paste)
    monkeypatch.setattr(rmu, "press_return", fake_return)
    monkeypatch.setattr(rmu, "press_escape", lambda: st.__setitem__("menu_open", False))
    monkeypatch.setattr(rmu, "clear_focused_text", fake_clear)
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    # (a) Startup stale-quote pill is dismissed via '×', primary path skips composer click,
    #     and post-Return 2px blinking caret passes send verification on first probe.
    sent1, quoted1 = rmu.send_quoted_messages(
        ["kkk 收到！我今天先把这两个文档看下"],
        quote_message="总之就是量化公司那边出一份 bench",
        quote_sender="OTHER",
    )
    assert sent1 == ["kkk 收到！我今天先把这两个文档看下"]
    assert quoted1["sender"] == "OTHER"
    assert st["stale_chip"] is False and st["fresh_chip"] is False
    assert paste_calls == ["kkk 收到！我今天先把这两个文档看下"]
    # Only 2 left-clicks occurred: (1) stale chip '×' close, (2) context menu 'Quote'
    assert len(clicks) == 2

    # (b) Unfocused after clicking 'Quote': primary paste is a no-op -> single safe upper-line
    #     click (< 1716) focuses QTextEdit and retries once without double-pasting!
    clicks.clear()
    paste_calls.clear()
    st.update({"focused": False, "fresh_chip": False, "pasted_text": ""})
    sent2, _ = rmu.send_quoted_messages(
        ["kkk 收到！我今天先把这两个文档看下"],
        quote_message="总之就是量化公司那边出一份 bench",
    )
    assert sent2 == ["kkk 收到！我今天先把这两个文档看下"]
    assert st["focused"] is True and st["fresh_chip"] is False
    # Click 1 = 'Quote' menu item, Click 2 = safe upper-line focus click strictly above fresh_rect.y
    assert len(clicks) == 2
    assert comp.y + 8.0 <= clicks[1][1] < fresh_rect.y
    assert len(paste_calls) == 2  # 1st while unfocused (no-op), 2nd after focus click

    # (c) Focused paste reaches QTextEdit, but press_return fails to send -> NO second paste,
    #     raises quote_send_failed, and finally dismisses quote pill via '×' + clears pasted text!
    clicks.clear()
    paste_calls.clear()
    cleared_calls.clear()
    st.update(
        {
            "focused": True,
            "fresh_chip": False,
            "pasted_text": "",
            "block_return": True,
        }
    )
    with pytest.raises(QuoteReplyError) as send_err:
        rmu.send_quoted_messages(
            ["kkk 收到！我今天先把这两个文档看下"],
            quote_message="总之就是量化公司那边出一份 bench",
        )
    assert send_err.value.error_code == "quote_send_failed"
    assert paste_calls == ["kkk 收到！我今天先把这两个文档看下"]  # Never double-pasted!
    assert st["fresh_chip"] is False
    assert st["pasted_text"] == ""
    assert cleared_calls == [1]

    # (d) Pre-existing user draft is preserved (clear_focused_text NOT called) and NEVER
    #     double-pasted when press_return fails after paste_text already modified QTextEdit
    paste_calls.clear()
    cleared_calls.clear()
    st.update(
        {
            "focused": True,
            "fresh_chip": False,
            "pasted_text": "",
            "pre_draft": True,
            "block_return": True,
        }
    )
    with pytest.raises(QuoteReplyError) as draft_err:
        rmu.send_quoted_messages(
            ["补充一句"],
            quote_message="总之就是量化公司那边出一份 bench",
        )
    assert draft_err.value.error_code == "quote_send_failed"
    assert paste_calls == ["补充一句"]
    assert st["fresh_chip"] is False
    assert st["pre_draft"] is True
    assert cleared_calls == []


def test_caret_vs_narrow_glyphs_recalled_light_500x444_and_1920x1200_draft_append(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comp = Rect(300.0, 920.0, 1500.0, 280.0)

    # 1. 2x->1x BILINEAR 3.0pt half-pixel-shifted vertical caret (5..6 cols) is ignored
    hi_caret = Image.new("RGB", (3840, 2400), (30, 30, 31))
    ImageDraw.Draw(hi_caret).rectangle((631, 1860, 636, 1894), fill=(228, 228, 230))
    caret_1x = hi_caret.resize((1920, 1200), Image.Resampling.BILINEAR)
    assert composer_has_unsent_content(caret_1x, comp) is False

    # Narrow single-char glyphs ('1' beak+stem, '!' bar+gap+dot, '.' short dot, 'I' 11px cap)
    # must ALL be detected as unsent content (True).
    for kind in ("1", "!", ".", "I"):
        g_im = Image.new("RGB", (1920, 1200), (30, 30, 31))
        gd = ImageDraw.Draw(g_im)
        if kind == "1":
            gd.rectangle((316, 932, 316, 934), fill=(210, 210, 212))
            gd.rectangle((317, 931, 318, 941), fill=(220, 220, 222))
        elif kind == "!":
            gd.rectangle((317, 931, 318, 938), fill=(220, 220, 222))
            gd.rectangle((317, 939, 318, 939), fill=(62, 62, 64))  # BILINEAR gap valley
            gd.rectangle((317, 940, 318, 941), fill=(220, 220, 222))
        elif kind == ".":
            gd.rectangle((317, 940, 318, 941), fill=(220, 220, 222))
        else:  # 'I' (11px cap-height < 13px caret height)
            gd.rectangle((317, 931, 318, 941), fill=(220, 220, 222))
        assert composer_has_unsent_content(g_im, comp) is True, f"missed glyph {kind!r}"

    # 2. 500x444 Light Mode recalled message: 2pt dark caret lighting up in empty QTextEdit
    #    must NOT bypass toast check or send an unquoted message!
    min_w, min_h = 500, 444
    min_ma = Rect(136.0, 51.0, 364.0, 194.0)
    menu_win = {
        "window_id": 99,
        "title": "",
        "layer": 101,
        "bounds": Rect(200.0, 120.0, 110.0, 80.0),
    }
    light_st = {"menu": False, "quote_clicked": False}
    light_pastes: list[str] = []

    def render_light_500x444() -> WindowSnapshot:
        im = Image.new("RGB", (min_w, min_h), (250, 250, 250))
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, 59, min_h - 1), fill=(233, 233, 233))
        d.rectangle((60, 0, 135, min_h - 1), fill=(230, 230, 232))
        d.line((136, 0, 136, min_h - 1), fill=(220, 220, 222))
        d.rectangle((137, 0, min_w - 1, 50), fill=(247, 247, 247))
        d.line((137, 51, min_w - 1, 51), fill=(235, 235, 235))
        d.line((137, 245, min_w - 1, 245), fill=(235, 235, 235))
        # Target bubble in Light Mode
        d.rectangle((152, 110, 188, 146), fill=(120, 155, 205))
        d.rectangle((198, 110, 380, 150), fill=(238, 238, 240))
        if light_st["quote_clicked"]:
            # No quote chip attached (recalled!), ONLY 2pt dark caret at x=150..151
            d.rectangle((150, 256, 151, 273), fill=(20, 20, 22))
        return make_snapshot(im, window_id=10)

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 123)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(min_w), float(min_h))},
    )
    monkeypatch.setattr(
        rmu,
        "capture_window",
        lambda w: make_snapshot(
            Image.new("RGB", (110, 80), (245, 245, 245)),
            bounds=menu_win["bounds"],
            window_id=99,
            title="",
        )
        if w["window_id"] == 99
        else render_light_500x444(),
    )
    monkeypatch.setattr(
        rmu,
        "ocr_region",
        lambda snap, reg=None: (
            [OCRTextBox("引用", Rect(12.0, 32.0, 44.0, 16.0), 0.99)]
            if snap.window_id == 99
            else [
                b
                for b in (
                    [OCRTextBox("测试撤回消息", Rect(210.0, 122.0, 120.0, 16.0), 0.99)]
                    + (
                        [OCRTextBox("引用内容已撤回", Rect(240.0, 180.0, 110.0, 18.0), 0.98)]
                        if light_st["quote_clicked"]
                        else []
                    )
                )
                if reg is None or reg.contains_point(*b.rect.center)
            ]
        ),
    )
    monkeypatch.setattr(
        rmu, "scroll_to_bottom", lambda _p: (render_light_500x444(), min_ma, 1)
    )
    monkeypatch.setattr(rmu, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: (
            [menu_win]
            if light_st["menu"] and 99 not in kw.get("exclude_window_ids", set())
            else []
        ),
    )
    monkeypatch.setattr(
        rmu, "right_click_screen_point", lambda *_a: light_st.__setitem__("menu", True)
    )
    monkeypatch.setattr(
        rmu,
        "click_screen_point",
        lambda sx, sy: (
            light_st.__setitem__("menu", False)
            or light_st.__setitem__("quote_clicked", True)
            if light_st["menu"] and menu_win["bounds"].contains_point(sx, sy)
            else None
        ),
    )
    monkeypatch.setattr(
        rmu, "paste_text", lambda txt, select_all=False: light_pastes.append(txt)
    )
    monkeypatch.setattr(rmu, "press_return", lambda: None)
    monkeypatch.setattr(rmu, "press_escape", lambda: light_st.__setitem__("menu", False))
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    with pytest.raises(QuoteReplyError) as recalled_err:
        rmu.send_quoted_messages(["收到"], quote_message="测试撤回消息")
    assert recalled_err.value.error_code == "quoted_content_unavailable"
    assert light_pastes == []

    # 3. 1920x1200 with pre-existing draft:
    #    - focused append of single char '1' with blocked Return does NOT double-paste;
    #    - unfocused primary attempt where caret blinks ON->OFF STILL retries focus click and sends!
    uw_w, uw_h = 1920, 1200
    uw_ma = Rect(420.0, 54.0, 1500.0, 866.0)
    uw_comp = Rect(420.0, 920.0, 1500.0, 280.0)
    uw_chip = Rect(438.0, 958.0, 320.0, 24.0)
    uw_menu = {
        "window_id": 99,
        "title": "",
        "layer": 101,
        "bounds": Rect(540.0, 420.0, 120.0, 84.0),
    }
    uw_st = {
        "menu": False,
        "chip": False,
        "focused": True,
        "draft": True,
        "appended_one": False,
        "caret_on": True,
        "blink_on_poll": False,
        "block_return": True,
    }
    uw_pastes: list[str] = []

    def render_uw() -> WindowSnapshot:
        im = make_dark_wechat_window(
            uw_w, uw_h, nav_x=64, sidebar_x=420, header_y=54, composer_y=920
        )
        d = ImageDraw.Draw(im)
        d.rectangle((442, 400, 478, 436), fill=(90, 130, 180))
        d.rectangle((490, 400, 840, 444), fill=(47, 47, 48))
        if uw_st["draft"]:
            d.rectangle((438, 932, 540, 943), fill=(215, 215, 218))
        if uw_st["appended_one"]:
            # Tiny single-digit '1' appended right after draft on a huge 1500x280 composer!
            d.rectangle((546, 933, 546, 935), fill=(210, 210, 212))
            d.rectangle((547, 932, 548, 942), fill=(220, 220, 222))
        if uw_st["caret_on"]:
            cx = 551 if uw_st["appended_one"] else 543
            d.rectangle((cx, 929, cx + 1, 946), fill=(228, 228, 230))
        if uw_st["chip"]:
            d.rounded_rectangle(
                (
                    int(uw_chip.x),
                    int(uw_chip.y),
                    int(uw_chip.right - 1),
                    int(uw_chip.bottom - 1),
                ),
                radius=4,
                fill=(54, 54, 56),
            )
        if uw_st["blink_on_poll"] and uw_st["chip"]:
            uw_st["caret_on"] = not uw_st["caret_on"]
        return make_snapshot(im, window_id=10)

    def uw_click(sx: float, sy: float) -> None:
        if uw_st["menu"] and uw_menu["bounds"].contains_point(sx, sy):
            uw_st["menu"] = False
            uw_st["chip"] = True
            return
        if uw_st["chip"] and Rect(
            uw_chip.right - 22.0, uw_chip.y, 22.0, uw_chip.height
        ).contains_point(sx, sy):
            uw_st["chip"] = False
            return
        if Rect(uw_comp.x, uw_comp.y + 6.0, uw_comp.width, 32.0).contains_point(sx, sy):
            uw_st["focused"] = True

    def uw_paste(txt: str, select_all: bool = False) -> None:
        uw_pastes.append(txt)
        if uw_st["focused"]:
            uw_st["appended_one"] = True

    def uw_return() -> None:
        if uw_st["focused"] and not uw_st["block_return"] and uw_st["appended_one"]:
            uw_st["chip"] = False
            uw_st["draft"] = False
            uw_st["appended_one"] = False

    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(uw_w), float(uw_h))},
    )
    monkeypatch.setattr(
        rmu,
        "capture_window",
        lambda w: make_snapshot(
            Image.new("RGB", (120, 84), (45, 45, 45)),
            bounds=uw_menu["bounds"],
            window_id=99,
            title="",
        )
        if w["window_id"] == 99
        else render_uw(),
    )
    monkeypatch.setattr(
        rmu,
        "ocr_region",
        lambda snap, reg=None: (
            [OCRTextBox("Quote", Rect(12.0, 32.0, 50.0, 16.0), 0.99)]
            if snap.window_id == 99
            else [
                b
                for b in [OCRTextBox("Ultrawide quote anchor", Rect(504.0, 412.0, 210.0, 16.0), 0.99)]
                if reg is None or reg.contains_point(*b.rect.center)
            ]
        ),
    )
    monkeypatch.setattr(rmu, "scroll_to_bottom", lambda _p: (render_uw(), uw_ma, 1))
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: (
            [uw_menu]
            if uw_st["menu"] and 99 not in kw.get("exclude_window_ids", set())
            else []
        ),
    )
    monkeypatch.setattr(
        rmu, "right_click_screen_point", lambda *_a: uw_st.__setitem__("menu", True)
    )
    monkeypatch.setattr(rmu, "click_screen_point", uw_click)
    monkeypatch.setattr(rmu, "paste_text", uw_paste)
    monkeypatch.setattr(rmu, "press_return", uw_return)
    monkeypatch.setattr(rmu, "clear_focused_text", lambda: None)

    with pytest.raises(QuoteReplyError) as uw_err:
        rmu.send_quoted_messages(["1"], quote_message="Ultrawide quote anchor")
    assert uw_err.value.error_code == "quote_send_failed"
    assert uw_pastes == ["1"]  # Tiny '1' on 1920x1200 draft detected at 1x -> zero double-paste!

    # Unfocused + blinking caret with pre-existing draft -> caret blink ignored, retries focus & sends!
    uw_pastes.clear()
    uw_st.update(
        {
            "menu": False,
            "chip": False,
            "focused": False,
            "draft": True,
            "appended_one": False,
            "caret_on": True,
            "blink_on_poll": True,
            "block_return": False,
        }
    )
    sent_uw, _ = rmu.send_quoted_messages(["1"], quote_message="Ultrawide quote anchor")
    assert sent_uw == ["1"]
    assert len(uw_pastes) == 2


def test_wrapped_chip_push_occluded_dot_fade_caret_and_resize_dismiss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    comp = Rect(300.0, 450.0, 500.0, 150.0)

    # 1. 2x->1x BILINEAR 1.0pt x 14.0pt fade-frame caret (alpha=0.75) is ignored as caret
    hi_blank = Image.new("RGB", (1600, 1200), (30, 30, 31))
    hi_fade = hi_blank.copy()
    fg_fade = tuple(int(30 + 0.75 * (228 - 30)) for _ in range(3))
    ImageDraw.Draw(hi_fade).rectangle((632, 924, 633, 951), fill=fg_fade)
    blank_1x = hi_blank.resize((800, 600), Image.Resampling.BILINEAR)
    fade_1x = hi_fade.resize((800, 600), Image.Resampling.BILINEAR)
    assert composer_has_unsent_content(fade_1x, comp) is False
    assert rmu._composer_changed_beyond_caret(blank_1x, fade_1x, comp) is False

    # 2. 1x '.' painted directly over the bottom 2px of an extinguished 17px caret + shifted caret
    #    must be detected as changed beyond caret (True -> prevents double-pasting '.')!
    before_dot = Image.new("RGB", (800, 600), (30, 30, 31))
    ImageDraw.Draw(before_dot).rectangle((316, 462, 317, 478), fill=(228, 228, 230))
    after_dot = Image.new("RGB", (800, 600), (30, 30, 31))
    ImageDraw.Draw(after_dot).rectangle((316, 476, 317, 477), fill=(220, 220, 222))
    ImageDraw.Draw(after_dot).rectangle((321, 462, 322, 478), fill=(228, 228, 230))
    assert rmu._composer_changed_beyond_caret(before_dot, after_dot, comp) is True

    # 3. Wrapped paste pushing quote_chip downward by 24pt must NOT double-mask the new line
    wrap_before = make_dark_wechat_window(800, 600, sidebar_x=250, composer_y=450)
    db = ImageDraw.Draw(wrap_before)
    db.rectangle((268, 462, 520, 474), fill=(215, 215, 218))
    old_chip = Rect(268.0, 484.0, 240.0, 22.0)
    db.rounded_rectangle((268, 484, 507, 505), radius=4, fill=(56, 56, 58))

    wrap_after = make_dark_wechat_window(800, 600, sidebar_x=250, composer_y=450)
    da = ImageDraw.Draw(wrap_after)
    da.rectangle((268, 462, 520, 474), fill=(215, 215, 218))
    # Newly wrapped reply text occupies the old chip's y=486..498 while chip moved down to y=508..529!
    da.rectangle((268, 486, 330, 498), fill=(215, 215, 218))
    new_chip = Rect(268.0, 508.0, 240.0, 22.0)
    da.rounded_rectangle((268, 508, 507, 529), radius=4, fill=(56, 56, 58))

    comp_250 = Rect(250.0, 450.0, 550.0, 150.0)
    padded_new = Rect(new_chip.x - 3, new_chip.y - 3, new_chip.width + 6, new_chip.height + 6)
    exclusions = (
        (padded_new, Rect(old_chip.x - 3, old_chip.y - 3, old_chip.width + 6, old_chip.height + 6))
        if abs(new_chip.y - old_chip.y) <= 6.0
        else (padded_new,)
    )
    assert (
        rmu._composer_changed_beyond_caret(
            wrap_before, wrap_after, comp_250, exclude_rects=exclusions
        )
        is True
    )

    # 4. _dismiss_quote_chip_on_snapshot re-detects layout when window size changes mid-dismiss
    tall_img = make_dark_wechat_window(1080, 1879, sidebar_x=300, composer_y=1680)
    ImageDraw.Draw(tall_img).rounded_rectangle((316, 1716, 560, 1739), radius=4, fill=(56, 56, 58))
    tall_snap = make_snapshot(tall_img, window_id=10)

    resized_still_has_chip = make_dark_wechat_window(800, 600, sidebar_x=250, composer_y=450)
    ImageDraw.Draw(resized_still_has_chip).rounded_rectangle(
        (270, 510, 520, 533), radius=4, fill=(56, 56, 58)
    )
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, 800.0, 600.0)},
    )
    monkeypatch.setattr(
        rmu, "capture_window", lambda _w: make_snapshot(resized_still_has_chip, window_id=10)
    )
    monkeypatch.setattr(rmu, "click_screen_point", lambda *_a: None)
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    assert (
        rmu._dismiss_quote_chip_on_snapshot(
            123,
            tall_snap,
            Rect(300.0, 1680.0, 780.0, 199.0),
            Rect(316.0, 1716.0, 245.0, 24.0),
        )
        is None
    )

    # 5. Transient macOS inline IME cursor-accessory capsule (~24x18pt blue '[中]' or
    #    40x18pt Graphite '[ABC]' pill under the empty home caret) is ignored as empty,
    #    whereas multiline unsent paste pushing quote_chip past bottom-40, IME capsule
    #    overlapping an unsent short quote pill, or >54pt tall quote block with pre-draft
    #    MUST ALL fail send verification!
    tall_comp_rect = Rect(300.0, 1680.0, 780.0, 199.0)
    ime_after_send = make_dark_wechat_window(1080, 1879, sidebar_x=300, composer_y=1680)
    d_ime = ImageDraw.Draw(ime_after_send)
    d_ime.rectangle((316, 1690, 317, 1706), fill=(228, 228, 230))  # 2px caret
    d_ime.rounded_rectangle((312, 1710, 336, 1727), radius=5, fill=(38, 118, 235))
    assert composer_has_unsent_content(ime_after_send, tall_comp_rect) is False

    graphite_ime = make_dark_wechat_window(1080, 1879, sidebar_x=300, composer_y=1680)
    dg = ImageDraw.Draw(graphite_ime)
    dg.rounded_rectangle((312, 1710, 351, 1727), radius=5, fill=(132, 132, 136))
    assert composer_has_unsent_content(graphite_ime, tall_comp_rect) is False

    # 2x->1x BILINEAR full-radius (radius=h/2=9pt) 20x18pt '[中]' / Caps-Lock capsule
    # and horizontally offset caret (gap between caret x=308 and capsule x=314) also pass
    hi_pill = Image.new("RGB", (2160, 3758), (30, 30, 31))
    d_hp = ImageDraw.Draw(hi_pill)
    d_hp.rectangle((616, 3380, 619, 3412), fill=(228, 228, 230))
    d_hp.rounded_rectangle((628, 3420, 667, 3455), radius=18, fill=(38, 118, 235))
    assert (
        composer_has_unsent_content(
            hi_pill.resize((1080, 1879), Image.Resampling.BILINEAR), tall_comp_rect
        )
        is False
    )

    # Short 2-line gapped glyphs ('|\n1 2') and clipped 40pt gray quote pill on 88pt composer
    # must BOTH return True without raising IndexError
    gapped_two_line = make_dark_wechat_window(1080, 1879, sidebar_x=300, composer_y=1680)
    d_gt = ImageDraw.Draw(gapped_two_line)
    d_gt.rectangle((316, 1691, 318, 1703), fill=(215, 215, 218))
    d_gt.rectangle((316, 1713, 320, 1725), fill=(215, 215, 218))
    d_gt.rectangle((326, 1713, 330, 1725), fill=(215, 215, 218))
    assert composer_has_unsent_content(gapped_two_line, tall_comp_rect) is True

    short_88_comp = Rect(300.0, 512.0, 500.0, 88.0)
    clipped_gray_quote = make_dark_wechat_window(800, 600, sidebar_x=300, composer_y=512)
    ImageDraw.Draw(clipped_gray_quote).rounded_rectangle(
        (316, 544, 355, 565), radius=4, fill=(54, 54, 56)
    )
    assert composer_has_unsent_content(clipped_gray_quote, short_88_comp) is True

    # Narrow 40pt neutral-gray quote pill (54,54,56) is NOT ignored as an IME capsule
    narrow_quote = make_dark_wechat_window(1080, 1879, sidebar_x=300, composer_y=1680)
    ImageDraw.Draw(narrow_quote).rounded_rectangle(
        (316, 1712, 355, 1733), radius=4, fill=(54, 54, 56)
    )
    assert composer_has_unsent_content(narrow_quote, tall_comp_rect) is True

    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, 1080.0, 1879.0)},
    )
    monkeypatch.setattr(
        rmu, "capture_window", lambda _w: make_snapshot(ime_after_send, window_id=10)
    )
    sent_ok, _, _, last_chip = rmu._wait_for_quoted_send_completion(
        123, (1080, 1879), tall_comp_rect, False, tall_img, b""
    )
    assert sent_ok is True and last_chip is None

    # Counterexample A: 4-line unsent paste pushes quote pill down to y=548..571 (past bottom-40=560)
    multiline_unsent = make_dark_wechat_window(800, 600, sidebar_x=250, composer_y=450)
    dm = ImageDraw.Draw(multiline_unsent)
    for row_y in (460, 480, 500, 520):
        dm.rectangle((268, row_y, 460, row_y + 12), fill=(215, 215, 218))
    dm.rounded_rectangle((268, 548, 520, 571), radius=4, fill=(56, 56, 58))
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, 800.0, 600.0)},
    )
    monkeypatch.setattr(
        rmu, "capture_window", lambda _w: make_snapshot(multiline_unsent, window_id=10)
    )
    sent_multi, _, _, _ = rmu._wait_for_quoted_send_completion(
        123, (800, 600), Rect(250.0, 450.0, 550.0, 150.0), False, multiline_unsent, b""
    )
    assert sent_multi is False

    # Counterexample B: unsent line-1 text + IME capsule overlapping short quote pill
    ime_overlap_unsent = make_dark_wechat_window(1080, 1879, sidebar_x=300, composer_y=1680)
    do = ImageDraw.Draw(ime_overlap_unsent)
    do.rectangle((316, 1691, 392, 1704), fill=(215, 215, 218))  # unsent line-1 text!
    do.rounded_rectangle((316, 1716, 398, 1739), radius=4, fill=(54, 54, 56))
    do.rounded_rectangle((388, 1710, 414, 1727), radius=5, fill=(38, 118, 235))
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, 1080.0, 1879.0)},
    )
    monkeypatch.setattr(
        rmu, "capture_window", lambda _w: make_snapshot(ime_overlap_unsent, window_id=10)
    )
    sent_overlap, _, _, _ = rmu._wait_for_quoted_send_completion(
        123, (1080, 1879), tall_comp_rect, False, tall_img, b""
    )
    assert sent_overlap is False


def test_composer_quote_caret_and_nudge_across_extreme_composer_and_message_sizes() -> None:
    import time as _time

    # 1. Minimum 58pt-tall composer_area (500x444, composer_y=386) with simulated bottom toolbar icons:
    #    - click points stay strictly above bottom-44 toolbar
    #    - toolbar icons at [bottom-36..bottom-12] are never misread as unsent content or quote chip
    #    - bottom-clipped 17px blinking caret is ignored as empty, while narrow '1' returns True
    min_comp = Rect(136.0, 386.0, 364.0, 58.0)
    base_min = make_dark_wechat_window(500, 444, nav_x=60, sidebar_x=136, header_y=51, composer_y=386)
    d_min = ImageDraw.Draw(base_min)
    # Toolbar action icons + Send button inside bottom 38pt strip
    for icon_x in (152, 180, 208, 236):
        d_min.rectangle((icon_x, 410, icon_x + 16, 426), fill=(165, 165, 170))
    d_min.rounded_rectangle((432, 408, 486, 430), radius=4, fill=(52, 52, 54))

    ix, iy = rmu.compute_composer_input_point(min_comp)
    assert min_comp.y + 6.0 <= iy <= min_comp.bottom - 44.0
    assert detect_composer_quote_chip(base_min, min_comp) is None
    assert composer_has_unsent_content(base_min, min_comp) is False

    caret_min = base_min.copy()
    ImageDraw.Draw(caret_min).rectangle((150, 392, 151, 408), fill=(228, 228, 230))
    assert composer_has_unsent_content(caret_min, min_comp) is False
    assert rmu._composer_changed_beyond_caret(base_min, caret_min, min_comp) is False

    digit_min = base_min.copy()
    ImageDraw.Draw(digit_min).rectangle((150, 391, 154, 392), fill=(220, 220, 224))
    ImageDraw.Draw(digit_min).rectangle((152, 391, 153, 401), fill=(220, 220, 224))
    assert composer_has_unsent_content(digit_min, min_comp) is True

    # 2. Narrow 210pt composer_area with 3-line wrapped 60pt-tall QuoteChip reaching right-16
    narrow_comp = Rect(510.0, 360.0, 210.0, 200.0)
    narrow_img = make_dark_wechat_window(720, 560, nav_x=60, sidebar_x=510, header_y=51, composer_y=360)
    dn = ImageDraw.Draw(narrow_img)
    dn.rounded_rectangle((526, 396, 704, 455), radius=4, fill=(54, 54, 56))
    for ty in (404, 421, 438):
        dn.rectangle((534, ty, 682, ty + 9), fill=(170, 170, 175))
    chip_narrow = detect_composer_quote_chip(narrow_img, narrow_comp)
    assert chip_narrow is not None
    assert 56.0 <= chip_narrow.height <= 64.0
    _, safe_iy = compute_composer_input_point_avoiding_quote(
        narrow_comp, [], quote_rect=chip_narrow
    )
    assert narrow_comp.y + 8.0 <= safe_iy < chip_narrow.y

    # 3. Ultra-tall x ultra-wide 1480x1040 composer_area (1920x1200, composer_y=160) stays sub-100ms
    #    locally (allowing virtualized CI runner headroom while catching O(W*H) Python-loop regressions).
    huge_comp = Rect(440.0, 160.0, 1480.0, 1040.0)
    huge_empty = make_dark_wechat_window(1920, 1200, nav_x=64, sidebar_x=440, header_y=54, composer_y=160)
    huge_caret = huge_empty.copy()
    ImageDraw.Draw(huge_caret).rectangle((458, 174, 459, 190), fill=(228, 228, 230))
    t0 = _time.perf_counter()
    assert detect_composer_quote_chip(huge_empty, huge_comp) is None
    assert composer_has_unsent_content(huge_empty, huge_comp) is False
    assert composer_has_unsent_content(huge_caret, huge_comp) is False
    assert rmu._composer_changed_beyond_caret(huge_empty, huge_caret, huge_comp) is False
    elapsed_ms = (_time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 350.0

    # 4. Ultra-short 74pt message_area: nudging a 44pt clipped bubble centers in 1 step with 0 oscillation
    tiny_ma = Rect(300.0, 52.0, 420.0, 74.0)
    clipped_top_b = Rect(366.0, 50.0, 220.0, 44.0)
    dy_up = compute_bubble_nudge_px(clipped_top_b, tiny_ma, at_top=False, at_bottom=False)
    assert dy_up > 0.0
    shifted_b = Rect(clipped_top_b.x, clipped_top_b.y + dy_up, clipped_top_b.width, clipped_top_b.height)
    assert compute_bubble_nudge_px(shifted_b, tiny_ma, at_top=False, at_bottom=False) == 0.0

    # 5. Dynamic composer_y upward shift on Quote attachment (e.g. 473 -> 416 on 1024x768, where
    #    a green ME bubble sat at y=425..465 above old composer_y=473 in pre_shift) must not
    #    false-fail _wait_for_quoted_send_completion against initial_image_1x's old message area.
    pre_shift = make_dark_wechat_window(1024, 768, nav_x=60, sidebar_x=473, header_y=52, composer_y=473)
    ImageDraw.Draw(pre_shift).rectangle((720, 425, 950, 465), fill=(68, 207, 141))
    post_send_shifted = make_dark_wechat_window(1024, 768, nav_x=60, sidebar_x=473, header_y=52, composer_y=416)
    ImageDraw.Draw(post_send_shifted).rectangle((489, 428, 490, 444), fill=(228, 228, 230))
    init_comp_473 = Rect(473.0, 473.0, 551.0, 295.0)
    shifted_comp_416 = Rect(473.0, 416.0, 551.0, 352.0)
    assert init_comp_473 != shifted_comp_416
    assert rmu._composer_changed_beyond_caret(pre_shift, post_send_shifted, shifted_comp_416) is True
    assert composer_has_unsent_content(post_send_shifted, shifted_comp_416) is False

    # 6. WeChat 4.2.1 dim empty-composer voice-input hover placeholder ('Hold mouse to input by voice',
    #    RGB ~(74,74,75) on (30,30,31) with optional WeChat-green home caret (29,144,91)) is ignored
    #    as empty, whereas bright unsent typed text on line 1 returns True.
    voice_ph = make_dark_wechat_window(1024, 768, nav_x=60, sidebar_x=473, header_y=52, composer_y=416)
    d_vp = ImageDraw.Draw(voice_ph)
    d_vp.rectangle((492, 428, 494, 444), fill=(29, 144, 91))  # 3px green home caret
    d_vp.rectangle((496, 431, 684, 443), fill=(74, 74, 75))  # dim voice placeholder text
    assert composer_has_unsent_content(voice_ph, shifted_comp_416) is False

    real_line1 = voice_ph.copy()
    ImageDraw.Draw(real_line1).rectangle((496, 431, 560, 443), fill=(215, 215, 218))
    assert composer_has_unsent_content(real_line1, shifted_comp_416) is True

    # 7. Detached quoted-reference sub-pill ('Find in Chat' / '定位到聊天位置') is recognized as a
    #    non-quotable sibling menu action without misclicking chat body text.
    q_sub, det_sub = find_quote_menu_item(
        [OCRTextBox("Find in Chat", Rect(14.0, 12.0, 96.0, 16.0), 0.99)],
        from_overlay_window=True,
    )
    assert q_sub is None and det_sub is True


def test_hover_placeholder_recalled_safety_weak_punctuation_and_ultra_short_composer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Narrow weak-contrast single punctuation (':', subpixel '.' in Dark & Light Mode,
    #    serifed '1', and '.' + blinking caret) must NEVER be swallowed by _is_empty_hover_placeholder.
    dark_comp = Rect(300.0, 420.0, 560.0, 220.0)
    for label, draw_fn in [
        (
            "dim_colon",
            lambda d: (
                d.rectangle((318, 434, 319, 435), fill=(76, 76, 78)),
                d.rectangle((318, 440, 319, 441), fill=(76, 76, 78)),
            ),
        ),
        (
            "subpixel_dot",
            lambda d: d.rectangle((318, 441, 319, 442), fill=(72, 72, 74)),
        ),
        (
            "serif_one",
            lambda d: (
                d.rectangle((317, 433, 317, 434), fill=(95, 95, 98)),
                d.rectangle((318, 432, 319, 442), fill=(115, 115, 118)),
                d.rectangle((316, 442, 321, 442), fill=(95, 95, 98)),
            ),
        ),
        (
            "dot_plus_green_caret",
            lambda d: (
                d.rectangle((318, 441, 319, 442), fill=(80, 80, 82)),
                d.rectangle((322, 430, 323, 445), fill=(29, 144, 91)),
            ),
        ),
    ]:
        im = make_dark_wechat_window(860, 640, nav_x=60, sidebar_x=300, header_y=52, composer_y=420)
        draw_fn(ImageDraw.Draw(im))
        assert composer_has_unsent_content(im, dark_comp) is True, f"swallowed {label}"

    light_im = Image.new("RGB", (860, 640), (250, 250, 250))
    ImageDraw.Draw(light_im).rectangle((318, 441, 319, 442), fill=(182, 182, 184))
    assert composer_has_unsent_content(light_im, dark_comp) is True

    # Light Mode dim hover placeholder ('按住鼠标说话', >=36pt wide at ~(178,178,178)) returns False
    light_ph = Image.new("RGB", (860, 640), (250, 250, 250))
    dl_ph = ImageDraw.Draw(light_ph)
    dl_ph.rectangle((316, 430, 317, 445), fill=(29, 144, 91))
    dl_ph.rectangle((322, 432, 408, 443), fill=(178, 178, 178))
    assert composer_has_unsent_content(light_ph, dark_comp) is False

    # 2. Ultra-short 50pt composer_area (500x444, composer_y=394):
    #    - editor crop retains >=8px height above the bottom 38pt toolbar
    #    - bottom-clipped vertical caret is ignored as empty (False)
    #    - unsent typed text on line 1 is detected (True)
    ultra_comp = Rect(136.0, 394.0, 364.0, 50.0)
    ultra_base = make_dark_wechat_window(500, 444, nav_x=60, sidebar_x=136, header_y=51, composer_y=394)
    du = ImageDraw.Draw(ultra_base)
    for icon_x in (152, 180, 208):
        du.rectangle((icon_x, 412, icon_x + 14, 426), fill=(165, 165, 170))
    assert composer_has_unsent_content(ultra_base, ultra_comp) is False

    ultra_caret = ultra_base.copy()
    ImageDraw.Draw(ultra_caret).rectangle((150, 397, 151, 405), fill=(228, 228, 230))
    assert composer_has_unsent_content(ultra_caret, ultra_comp) is False

    ultra_text = ultra_base.copy()
    ImageDraw.Draw(ultra_text).rectangle((150, 398, 204, 404), fill=(218, 218, 222))
    assert composer_has_unsent_content(ultra_text, ultra_comp) is True

    # 3. Recalled target message when 'Hold mouse to input by voice' (74,74,75) + green caret
    #    (29,144,91) appear on after_snap MUST scan toast and raise quoted_content_unavailable
    #    with ZERO paste calls (never mistaking the hover placeholder for an attached quote!).
    rec_w, rec_h = 1024, 768
    rec_ma = Rect(473.0, 52.0, 551.0, 364.0)
    menu_win = {
        "window_id": 99,
        "title": "",
        "layer": 101,
        "bounds": Rect(540.0, 360.0, 120.0, 84.0),
    }
    rec_st = {"menu": False, "quote_clicked": False}
    rec_pastes: list[str] = []

    def render_recalled_with_hover() -> WindowSnapshot:
        im = make_dark_wechat_window(
            rec_w, rec_h, nav_x=60, sidebar_x=473, header_y=52, composer_y=416
        )
        d = ImageDraw.Draw(im)
        d.rectangle((492, 220, 528, 256), fill=(90, 130, 180))
        d.rectangle((538, 220, 760, 262), fill=(47, 47, 48))
        if rec_st["quote_clicked"]:
            # No QuoteChip attached (recalled!), but cursor over empty composer lights up
            # green caret + 'Hold mouse to input by voice' placeholder on line 1!
            d.rectangle((492, 428, 494, 444), fill=(29, 144, 91))
            d.rectangle((496, 431, 684, 443), fill=(74, 74, 75))
        return make_snapshot(im, window_id=10)

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 123)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(rec_w), float(rec_h))},
    )
    monkeypatch.setattr(
        rmu,
        "capture_window",
        lambda w: make_snapshot(
            Image.new("RGB", (120, 84), (45, 45, 45)),
            bounds=menu_win["bounds"],
            window_id=99,
            title="",
        )
        if w["window_id"] == 99
        else render_recalled_with_hover(),
    )
    monkeypatch.setattr(
        rmu,
        "ocr_region",
        lambda snap, reg=None: (
            [OCRTextBox("Quote", Rect(12.0, 32.0, 50.0, 16.0), 0.99)]
            if snap.window_id == 99
            else [
                b
                for b in (
                    [OCRTextBox("Recalled draft target", Rect(550.0, 233.0, 160.0, 16.0), 0.99)]
                    + (
                        [OCRTextBox("引用内容已撤回", Rect(660.0, 340.0, 120.0, 18.0), 0.98)]
                        if rec_st["quote_clicked"]
                        else []
                    )
                )
                if reg is None or reg.contains_point(*b.rect.center)
            ]
        ),
    )
    monkeypatch.setattr(
        rmu, "scroll_to_bottom", lambda _p: (render_recalled_with_hover(), rec_ma, 1)
    )
    monkeypatch.setattr(rmu, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: (
            [menu_win]
            if rec_st["menu"] and 99 not in kw.get("exclude_window_ids", set())
            else []
        ),
    )
    monkeypatch.setattr(
        rmu, "right_click_screen_point", lambda *_a: rec_st.__setitem__("menu", True)
    )
    monkeypatch.setattr(
        rmu,
        "click_screen_point",
        lambda sx, sy: (
            rec_st.__setitem__("menu", False)
            or rec_st.__setitem__("quote_clicked", True)
            if rec_st["menu"] and menu_win["bounds"].contains_point(sx, sy)
            else None
        ),
    )
    monkeypatch.setattr(
        rmu, "paste_text", lambda txt, select_all=False: rec_pastes.append(txt)
    )
    monkeypatch.setattr(rmu, "press_return", lambda: None)
    monkeypatch.setattr(rmu, "press_escape", lambda: rec_st.__setitem__("menu", False))
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    with pytest.raises(QuoteReplyError) as rec_exc:
        rmu.send_quoted_messages(["收到"], quote_message="Recalled draft target")
    assert rec_exc.value.error_code == "quoted_content_unavailable"
    assert rec_pastes == []

    # 4. 66pt composer_area (ch=21) with 13px caret touching ch-1, 3x->1x BILINEAR green caret +
    #    hover placeholder, and >=36pt 2x->1x BILINEAR punctuation strings ('............', '::::::::::::').
    comp_66 = Rect(136.0, 378.0, 364.0, 66.0)
    base_66 = make_dark_wechat_window(500, 444, nav_x=60, sidebar_x=136, header_y=51, composer_y=378)
    caret_66 = base_66.copy()
    ImageDraw.Draw(caret_66).rectangle((150, 389, 151, 401), fill=(228, 228, 230))
    assert composer_has_unsent_content(caret_66, comp_66) is False
    assert rmu._composer_changed_beyond_caret(base_66, caret_66, comp_66) is False

    # 3x->1x BILINEAR 13pt green caret (bottom row anti-aliased into [50..71]) + dim hover placeholder
    hi_3x = Image.new("RGB", (3072, 2304), (30, 30, 31))
    d3 = ImageDraw.Draw(hi_3x)
    d3.rectangle((1476, 1278, 1480, 1315), fill=(29, 144, 91))
    d3.rectangle((1491, 1287, 2040, 1317), fill=(74, 74, 75))
    lo_3x = hi_3x.resize((1024, 768), Image.Resampling.BILINEAR)
    assert composer_has_unsent_content(lo_3x, Rect(473.0, 416.0, 551.0, 352.0)) is False

    # 2x->1x BILINEAR wide punctuation strings ('............' + green caret in Dark, '::::::::::::' in Light)
    comp_800 = Rect(300.0, 420.0, 500.0, 180.0)
    hi_dots = Image.new("RGB", (1600, 1200), (30, 30, 31))
    dd = ImageDraw.Draw(hi_dots)
    dd.rectangle((632, 860, 633, 891), fill=(29, 144, 91))
    for dx in range(0, 96, 8):
        dd.rectangle((641 + dx, 879, 642 + dx, 880), fill=(218, 218, 222))
    assert (
        composer_has_unsent_content(
            hi_dots.resize((800, 600), Image.Resampling.BILINEAR), comp_800
        )
        is True
    )

    hi_colons = Image.new("RGB", (1600, 1200), (250, 250, 250))
    dcol = ImageDraw.Draw(hi_colons)
    for dx in range(0, 96, 10):
        dcol.rectangle((636 + dx, 869, 637 + dx, 870), fill=(25, 25, 25))
        dcol.rectangle((636 + dx, 881, 637 + dx, 882), fill=(25, 25, 25))
    assert (
        composer_has_unsent_content(
            hi_colons.resize((800, 600), Image.Resampling.BILINEAR), comp_800
        )
        is True
    )


def test_send_quoted_messages_returns_sparse_sender_name_for_group_other_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    win_w, win_h = 960, 720
    ma = Rect(300.0, 52.0, 660.0, 488.0)
    comp = Rect(300.0, 540.0, 660.0, 180.0)
    chip_rect = Rect(316.0, 576.0, 220.0, 24.0)
    menu_win = {
        "window_id": 88,
        "title": "",
        "layer": 101,
        "bounds": Rect(420.0, 260.0, 132.0, 88.0),
    }
    st = {"group_avatar": True, "menu": False, "chip": False, "pasted": ""}

    def render_main() -> WindowSnapshot:
        img = make_dark_wechat_window(win_w, win_h, nav_x=60, sidebar_x=300, header_y=51, composer_y=540)
        d = ImageDraw.Draw(img)
        av_y0 = 200 if st["group_avatar"] else 220
        d.rectangle((318, av_y0, 354, av_y0 + 36), fill=(90, 140, 200))
        d.rectangle((368, 220, 650, 262), fill=(47, 47, 48))
        if st["pasted"]:
            d.rectangle((320, 551, 440, 565), fill=(215, 215, 218))
        if st["chip"]:
            d.rounded_rectangle(
                (int(chip_rect.x), int(chip_rect.y), int(chip_rect.right), int(chip_rect.bottom)),
                radius=4,
                fill=(54, 54, 56),
            )
        return make_snapshot(img, window_id=10)

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 88:
            return [OCRTextBox("Quote", Rect(14.0, 34.0, 52.0, 16.0), 0.99)]
        boxes = [OCRTextBox("Group proposal ready", Rect(380.0, 233.0, 180.0, 16.0), 0.99)]
        if st["group_avatar"]:
            boxes.insert(0, OCRTextBox("Alice", Rect(368.0, 201.0, 44.0, 14.0), 0.98))
        return [b for b in boxes if region is None or region.contains_point(*b.rect.center)]

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 123)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(win_w), float(win_h))},
    )
    monkeypatch.setattr(
        rmu,
        "capture_window",
        lambda w: make_snapshot(
            Image.new("RGB", (132, 88), (45, 45, 45)),
            bounds=menu_win["bounds"],
            window_id=88,
            title="",
        )
        if w["window_id"] == 88
        else render_main(),
    )
    monkeypatch.setattr(rmu, "ocr_region", fake_ocr)
    monkeypatch.setattr(rmu, "scroll_to_bottom", lambda _pid: (render_main(), ma, 1))
    monkeypatch.setattr(rmu, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        rmu,
        "list_wechat_overlay_windows",
        lambda *_a, **kw: (
            [menu_win]
            if st["menu"] and 88 not in kw.get("exclude_window_ids", set())
            else []
        ),
    )
    monkeypatch.setattr(rmu, "right_click_screen_point", lambda *_a: st.__setitem__("menu", True))
    monkeypatch.setattr(
        rmu,
        "click_screen_point",
        lambda sx, sy: (
            st.__setitem__("menu", False),
            st.__setitem__("chip", True),
        )
        if st["menu"] and menu_win["bounds"].contains_point(sx, sy)
        else None,
    )
    monkeypatch.setattr(rmu, "paste_text", lambda txt, select_all=False: st.__setitem__("pasted", txt))
    monkeypatch.setattr(
        rmu,
        "press_return",
        lambda: (st.__setitem__("chip", False), st.__setitem__("pasted", "")),
    )
    monkeypatch.setattr(rmu, "press_escape", lambda: st.__setitem__("menu", False))
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    sent_grp, quoted_grp = rmu.send_quoted_messages(
        ["收到！"], quote_message="Group proposal ready", quote_sender="OTHER"
    )
    assert sent_grp == ["收到！"]
    assert quoted_grp == {
        "sender": "OTHER",
        "sender_name": "Alice",
        "text": "Group proposal ready",
    }

    st["group_avatar"] = False
    sent_dm, quoted_dm = rmu.send_quoted_messages(
        ["收到！"], quote_message="Group proposal ready", quote_sender="OTHER"
    )
    assert sent_dm == ["收到！"]
    assert quoted_dm == {"sender": "OTHER", "text": "Group proposal ready"}


def test_normalize_quote_query_folds_fullwidth_cjk_brackets_without_nfkc_corruption() -> None:
    import wechat_mcp.reply_to_messages_by_chat_utils as rmu
    from wechat_mcp.fetch_messages_by_chat_utils import LocatedChatMessage

    msg = LocatedChatMessage(
        sender="ME",
        text="［V2026.12.22］端到端测试（第一轮）：引用锚点",
        bubble_rect=Rect(360.0, 200.0, 260.0, 44.0),
        line_boxes=(
            OCRTextBox(
                "［V2026.12.22］端到端测试（第一轮）：引用锚点",
                Rect(368.0, 212.0, 240.0, 18.0),
                0.99,
            ),
        ),
    )
    assert (
        rmu.score_quote_candidate(
            msg, "[v2026.12.22]端到端测试(第一轮): 引用锚点", quote_sender="ME"
        )
        == 3
    )
    # Must NOT apply destructive NFKC folding to circled numbers, superscripts, or ellipsis
    assert "①" in rmu.normalize_quote_query("步骤 ①：测试 x²…")
    assert "²" in rmu.normalize_quote_query("步骤 ①：测试 x²…")
    assert "…" in rmu.normalize_quote_query("步骤 ①：测试 x²…")





