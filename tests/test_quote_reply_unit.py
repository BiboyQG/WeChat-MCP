from __future__ import annotations

from conftest import make_dark_wechat_window, make_snapshot
from PIL import Image, ImageDraw
import pytest

from wechat_mcp.fetch_messages_by_chat_utils import LocatedChatMessage
import wechat_mcp.reply_to_messages_by_chat_utils as rmu
from wechat_mcp.reply_to_messages_by_chat_utils import (
    QuoteReplyError,
    compute_bubble_nudge_px,
    compute_composer_input_point_avoiding_quote,
    compute_safe_bubble_right_click_point,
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

    monkeypatch.setattr(rmu, "click_screen_point", fake_left_click)
    monkeypatch.setattr(rmu, "paste_text", lambda txt, select_all=False: pasted.append(txt))
    monkeypatch.setattr(rmu, "press_return", lambda: returns.append(1))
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
    monkeypatch.setattr(rmu, "press_return", lambda: None)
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
        if state["quote_clicked"] and state["mode"] == "attached":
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
    monkeypatch.setattr(rmu, "press_return", lambda: None)
    monkeypatch.setattr(rmu, "press_escape", lambda: state.__setitem__("menu_open", False))
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    # 1. Attached quote chip: OCRs composer_area ONLY (ignoring "引用内容不存在" in chat history)
    #    and runs detect_main_window_layout only once (on after_snap, not at startup).
    sent, quoted = rmu.send_quoted_messages(
        ["收到"], quote_message="Please check the draft"
    )
    assert sent == ["收到"]
    assert quoted == {"sender": "OTHER", "text": "Please check the draft"}
    assert post_quote_ocr_regions == [expected_composer]
    assert layout_calls["n"] == 1

    # 2. Unchanged composer with toast -> scans toast_scan_region and reports quoted_content_unavailable
    state.update(
        {
            "menu_open": False,
            "quote_clicked": False,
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
    state.update({"menu_open": False, "quote_clicked": False, "mode": "silent_fail"})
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
