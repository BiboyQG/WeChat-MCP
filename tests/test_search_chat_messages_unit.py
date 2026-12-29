from __future__ import annotations

from PIL import Image, ImageDraw
import pytest

from conftest import make_snapshot
import wechat_mcp.mcp_server as server_mod
import wechat_mcp.search_chat_messages_utils as search_mod
from wechat_mcp.search_chat_messages_utils import (
    SearchChatMessagesError,
    SearchLeftChatRow,
    _LeftPaneSingleClicker,
    _find_chat_history_trigger_in_entries,
    compute_global_chat_quotas,
    detect_search_msg_window_layout,
    has_wechat_green_pixels,
    is_matching_search_chat_name,
    parse_search_detail_entries,
    parse_search_detail_header_count,
    parse_search_msg_left_rows,
    search_chat_messages_workflow,
    validate_search_chat_messages_arguments,
)
import wechat_mcp.wechat_accessibility as wx_ax
from wechat_mcp.wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    is_excluded_main_window_title,
    is_search_msg_window_title,
)


def _make_search_msg_window_image(
    width: int = 904,
    height: int = 600,
    *,
    light: bool = False,
    top_y: int = 96,
    split_x: int = 380,
    detail_hdr_y: int = 144,
    selected_row_y: tuple[int, int] | None = None,
) -> Image.Image:
    if light:
        top_bg = (247, 247, 247)
        left_bg = (243, 243, 243)
        right_bg = (252, 252, 252)
        div_rgb = (226, 226, 226)
        sel_rgb = (220, 220, 220)
    else:
        top_bg = (36, 36, 38)
        left_bg = (30, 30, 32)
        right_bg = (25, 25, 27)
        div_rgb = (54, 54, 57)
        sel_rgb = (58, 58, 62)

    img = Image.new("RGB", (width, height), right_bg)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, width - 1, top_y - 1), fill=top_bg)
    draw.rectangle((0, top_y + 1, split_x - 1, height - 1), fill=left_bg)
    if selected_row_y is not None:
        draw.rectangle(
            (0, selected_row_y[0], split_x - 1, selected_row_y[1]),
            fill=sel_rgb,
        )
    draw.line((0, top_y, width - 1, top_y), fill=div_rgb)
    draw.line((split_x, top_y, split_x, height - 1), fill=div_rgb)
    draw.line((split_x + 1, detail_hdr_y, width - 1, detail_hdr_y), fill=div_rgb)
    return img


def _paint_box(
    img: Image.Image,
    rect: Rect,
    rgb: tuple[int, int, int],
) -> None:
    draw = ImageDraw.Draw(img)
    x0 = max(0, int(rect.x))
    y0 = max(0, int(rect.y))
    x1 = min(img.width - 1, max(x0, int(rect.right) - 1))
    y1 = min(img.height - 1, max(y0, int(rect.bottom) - 1))
    draw.rectangle((x0, y0, x1, y1), fill=rgb)


def test_argument_validation_zero_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    touched = {"gui": 0}
    monkeypatch.setattr(
        wx_ax,
        "activate_wechat",
        lambda: touched.__setitem__("gui", touched["gui"] + 1),
    )

    bad_cases = [
        {"query": ""},
        {"query": "   "},
        {"query": None},
        {"query": "ok", "chat_name": ""},
        {"query": "ok", "chat_name": "   "},
        {"query": "ok", "limit": 0},
        {"query": "ok", "limit": 101},
        {"query": "ok", "limit": True},
        {"query": "ok", "offset": -1},
        {"query": "ok", "offset": False},
        {"query": "ok", "offset": 5, "chat_name": None},
        {"query": "ok", "max_chats": -1},
        {"query": "ok", "max_chats": 21},
        {"query": "ok", "max_chats": True},
    ]
    for kwargs in bad_cases:
        with pytest.raises(SearchChatMessagesError) as exc_info:
            validate_search_chat_messages_arguments(**kwargs)
        assert exc_info.value.error_code == "invalid_argument"
        res = server_mod.search_chat_messages(**kwargs)  # type: ignore[arg-type]
        assert res["ok"] is False
        assert res["error_code"] == "invalid_argument"

    assert touched["gui"] == 0


def test_trilingual_window_titles_and_search_sections() -> None:
    for title in ("Search chat history", "搜索聊天记录", "搜尋聊天記錄"):
        assert is_search_msg_window_title(title)
        assert is_excluded_main_window_title(title)
    for unique_title in ("Search Chat History", "查找聊天内容", "尋找聊天內容"):
        assert is_excluded_main_window_title(unique_title)
    assert not is_search_msg_window_title("Weixin")
    assert not is_excluded_main_window_title("微信")

    assert wx_ax._canonical_search_section("聊天記錄") == "Chat History"
    assert wx_ax._canonical_search_section("聯絡人") == "Contacts"
    assert wx_ax._canonical_search_section("群組") == "Group Chats"
    assert wx_ax._canonical_search_section("搜尋網路結果") == "Internet search results"
    assert wx_ax._canonical_search_section("最近在搜") == "Recent Searches"
    assert wx_ax._canonical_search_section("最近在搜尋") == "Recent Searches"

    for view_all in ("View All(12)", "Show All", "查看全部", "展开全部", "顯示全部", "展開全部(8)"):
        assert wx_ax.is_view_all_text(view_all)

    assert is_matching_search_chat_name("工程研发群(18)", "工程研发群")
    assert is_matching_search_chat_name("文件传输助手", "File Transfer")


@pytest.mark.parametrize(
    ("width", "height", "light", "top_y", "split_x", "detail_hdr_y"),
    [
        (904, 600, False, 96, 386, 144),
        (958, 1037, False, 132, 240, 178),
        (700, 640, True, 104, 294, 152),
        (1100, 640, True, 112, 440, 162),
    ],
)
def test_detect_search_msg_window_layout_dark_and_light(
    width: int,
    height: int,
    light: bool,
    top_y: int,
    split_x: int,
    detail_hdr_y: int,
) -> None:
    img = _make_search_msg_window_image(
        width,
        height,
        light=light,
        top_y=top_y,
        split_x=split_x,
        detail_hdr_y=detail_hdr_y,
    )
    enter_box = OCRTextBox(
        "进入聊天",
        Rect(float(width - 96), float(top_y + 12), 68.0, 22.0),
        0.99,
    )
    layout = detect_search_msg_window_layout(img, header_boxes=[enter_box])
    assert abs(layout.top_divider_y - top_y) <= 2.0
    assert abs(layout.split_x - split_x) <= 2.0
    assert abs(layout.detail_header_bottom - detail_hdr_y) <= 2.0
    assert layout.left_list.right < layout.split_x
    assert layout.right_list.x > layout.split_x
    assert layout.right_list.y > layout.right_header.bottom - 1.0
    assert layout.forbidden_enter_rect.contains_point(width - 60.0, top_y + 20.0)


def test_green_highlight_preservation_in_left_and_right_panes() -> None:
    for light in (False, True):
        img = _make_search_msg_window_image(
            904,
            600,
            light=light,
            selected_row_y=(106, 166),
        )
        layout = detect_search_msg_window_layout(img)
        fg = (30, 30, 30) if light else (232, 232, 235)
        sec = (145, 145, 145) if light else (118, 118, 122)
        # Anti-aliased 55% blended WeChat green `#07C160` against background
        bg_sample = (243, 243, 243) if light else (30, 30, 32)
        aa_green = (
            int(7 * 0.55 + bg_sample[0] * 0.45),
            int(193 * 0.55 + bg_sample[1] * 0.45),
            int(96 * 0.55 + bg_sample[2] * 0.45),
        )

        # Left pane avatars
        _paint_box(img, Rect(18, 112, 36, 36), (90, 130, 210))
        _paint_box(img, Rect(18, 178, 36, 36), (200, 120, 80))

        # Row 1: chat title is 100% `#07C160` green ("发票群"), line 2 is multi-count
        r1_title = Rect(66, 114, 62, 18)
        r1_time = Rect(318, 115, 48, 14)
        r1_sub = Rect(66, 138, 150, 15)
        _paint_box(img, r1_title, aa_green)
        _paint_box(img, r1_time, sec)
        _paint_box(img, r1_sub, sec)
        assert has_wechat_green_pixels(img, r1_title)

        # Row 2: normal title ("File Transfer"), line 2 is single-match preview WITH green keyword!
        r2_title = Rect(66, 180, 110, 18)
        r2_sub_pre = Rect(66, 203, 46, 15)
        r2_sub_grn = Rect(114, 203, 36, 15)
        _paint_box(img, r2_title, fg)
        _paint_box(img, r2_sub_pre, sec)
        _paint_box(img, r2_sub_grn, aa_green)

        left_boxes = [
            OCRTextBox("发票群", r1_title, 0.98),
            OCRTextBox("03/18", r1_time, 0.95),
            OCRTextBox("共 6 条相关聊天记录", r1_sub, 0.97),
            OCRTextBox("File Transfer", r2_title, 0.99),
            OCRTextBox("3月差旅", r2_sub_pre, 0.95),
            OCRTextBox("发票", r2_sub_grn, 0.96),
        ]
        rows = parse_search_msg_left_rows(img, layout.left_list, left_boxes)
        assert len(rows) == 2
        assert rows[0].chat_name == "发票群"
        assert rows[0].match_count == 6
        assert rows[0].time == "03/18"
        assert rows[0].is_selected is True
        assert rows[1].chat_name == "File Transfer"
        assert rows[1].match_count == 1
        assert rows[1].preview == "3月差旅发票"

        # Right pane: 2 consecutive hits from the SAME sender ("Alice"), each with own avatar,
        # split `#07C160` green keyword boxes, centered date banner, and hover "Find in Chat" link!
        rl = layout.right_list
        _paint_box(img, Rect(rl.x + 18, rl.y + 18, 34, 34), (90, 130, 210))
        _paint_box(img, Rect(rl.x + 18, rl.y + 116, 34, 34), (90, 130, 210))

        s1_rect = Rect(rl.x + 64, rl.y + 18, 46, 15)
        t1_rect = Rect(rl.right - 72, rl.y + 18, 52, 14)
        b1_a = Rect(rl.x + 64, rl.y + 42, 56, 18)
        b1_g = Rect(rl.x + 121, rl.y + 42, 34, 18)
        b1_b = Rect(rl.x + 156, rl.y + 42, 52, 18)
        hover_rect = Rect(rl.right - 140, rl.y + 42, 86, 15)
        banner_rect = Rect(rl.x + rl.width * 0.5 - 45, rl.y + 84, 90, 14)

        s2_rect = Rect(rl.x + 64, rl.y + 116, 46, 15)
        t2_rect = Rect(rl.right - 72, rl.y + 116, 52, 14)
        b2_only_green = Rect(rl.x + 64, rl.y + 140, 36, 18)

        for r_sec in (s1_rect, t1_rect, hover_rect, banner_rect, s2_rect, t2_rect):
            _paint_box(img, r_sec, sec)
        _paint_box(img, b1_a, fg)
        _paint_box(img, b1_g, aa_green)
        _paint_box(img, b1_b, fg)
        _paint_box(img, b2_only_green, aa_green)

        right_boxes = [
            OCRTextBox("Alice", s1_rect, 0.99),
            OCRTextBox("14:20", t1_rect, 0.98),
            OCRTextBox("3月差旅", b1_a, 0.98),
            OCRTextBox("发票", b1_g, 0.98),
            OCRTextBox("已上传", b1_b, 0.98),
            OCRTextBox("定位到聊天位置", hover_rect, 0.95),
            OCRTextBox("2026-03-18", banner_rect, 0.95),
            OCRTextBox("Alice", s2_rect, 0.99),
            OCRTextBox("09:05", t2_rect, 0.98),
            OCRTextBox("发票", b2_only_green, 0.98),
        ]
        orphans, entries, _, is_empty = parse_search_detail_entries(
            img, rl, right_boxes, at_top=True, at_bottom=True
        )
        assert orphans == []
        assert is_empty is False
        assert len(entries) == 2
        assert entries[0].sender == "Alice"
        assert entries[0].time == "14:20"
        assert entries[0].text == "3月差旅发票已上传"
        assert entries[1].sender == "Alice"
        assert entries[1].time == "09:05"
        assert entries[1].text == "发票"

    # Also verify WeChat 4.2.1 narrow 240pt left pane with 3-line card + fused title/timestamp
    narrow_img = _make_search_msg_window_image(
        958, 1037, light=False, top_y=132, split_x=240, detail_hdr_y=178, selected_row_y=(140, 214)
    )
    narrow_layout = detect_search_msg_window_layout(narrow_img)
    assert abs(narrow_layout.split_x - 240.0) <= 2.0
    _paint_box(narrow_img, Rect(14, 148, 36, 36), (90, 130, 210))
    _paint_box(narrow_img, Rect(56, 152, 172, 16), (232, 232, 235))
    _paint_box(narrow_img, Rect(56, 173, 160, 14), (40, 165, 88))
    _paint_box(narrow_img, Rect(56, 195, 165, 14), (118, 118, 122))
    narrow_rows = parse_search_msg_left_rows(
        narrow_img,
        narrow_layout.left_list,
        [
            OCRTextBox("File Transfer Yesterday 19:26", Rect(56, 152, 172, 16), 0.98),
            OCRTextBox("Quote OK on 1080x1879 wid...", Rect(56, 173, 160, 14), 0.97),
            OCRTextBox("6 related message(s) in total", Rect(56, 195, 165, 14), 0.98),
        ],
    )
    assert len(narrow_rows) == 1
    assert narrow_rows[0].chat_name == "File Transfer"
    assert narrow_rows[0].time == "Yesterday 19:26"
    assert narrow_rows[0].preview == "Quote OK on 1080x1879 wid..."
    assert narrow_rows[0].match_count == 6
    assert narrow_rows[0].is_selected is True


@pytest.mark.parametrize(
    ("header_texts", "expected_count"),
    [
        (['6 chat record(s) matching "Quote OK" found', "Enter"], 6),
        (['128 chat records matching "very_long_quer..."', "Enter"], 128),
        (['共 18 条与"差旅发票报销单据明细..."的聊天记录', "进入聊天"], 18),
        (["共 3 則與「研究計畫」的聊天記錄", "進入聊天"], 3),
        (['No chat history related to "xyz"'], 0),
        (['暂无与"xyz"相关的聊天记录'], 0),
    ],
)
def test_parse_search_detail_header_count_trilingual(
    header_texts: list[str],
    expected_count: int,
) -> None:
    boxes = [
        OCRTextBox(txt, Rect(400.0 + idx * 240.0, 110.0, 200.0, 20.0), 0.99)
        for idx, txt in enumerate(header_texts)
    ]
    assert parse_search_detail_header_count(boxes) == expected_count


def test_anti_starvation_quotas_and_coordinate_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert compute_global_chat_quotas(5, 5) == [1, 1, 1, 1, 1]
    assert compute_global_chat_quotas(20, 5) == [4, 4, 4, 4, 4]
    assert compute_global_chat_quotas(3, 5) == [1, 1, 1]

    # Cmd+F safety: never click Contacts / Group Chats / Internet search results
    entries = [
        wx_ax.SearchEntry(
            wx_ax.ScreenTarget(80, 100, Rect(20, 90, 80, 18), "Contacts"),
            "Contacts",
            90.0,
            is_header=True,
        ),
        wx_ax.SearchEntry(
            wx_ax.ScreenTarget(120, 140, Rect(70, 130, 120, 20), "Unread Friend"),
            "Unread Friend",
            130.0,
        ),
        wx_ax.SearchEntry(
            wx_ax.ScreenTarget(80, 190, Rect(20, 180, 80, 18), "Group Chats"),
            "Group Chats",
            180.0,
            is_header=True,
        ),
        wx_ax.SearchEntry(
            wx_ax.ScreenTarget(120, 230, Rect(70, 220, 120, 20), "Unread Group"),
            "Unread Group",
            220.0,
        ),
        wx_ax.SearchEntry(
            wx_ax.ScreenTarget(80, 290, Rect(20, 280, 100, 18), "Internet search results"),
            "Internet search results",
            280.0,
            is_header=True,
        ),
    ]
    target, saw_hist, saw_post = _find_chat_history_trigger_in_entries(
        entries, default_section=None, preferred_chat_name="Unread Friend"
    )
    assert target is None
    assert saw_hist is False
    # WeChat 4.2 renders "Internet search results" ABOVE "Chat History", so it must NOT
    # prematurely set `saw_post=True` and abort scrolling before reaching "Chat History".
    assert saw_post is False

    entries_with_post = [
        *entries,
        wx_ax.SearchEntry(
            wx_ax.ScreenTarget(80, 350, Rect(20, 340, 100, 18), "Official Accounts"),
            "Official Accounts",
            340.0,
            is_header=True,
        ),
    ]
    target_post, saw_hist_post, saw_post_after = _find_chat_history_trigger_in_entries(
        entries_with_post, default_section=None, preferred_chat_name="Unread Friend"
    )
    assert target_post is None
    assert saw_hist_post is False
    assert saw_post_after is True

    # LeftPaneSingleClicker coordinate fencing + monotonic >=0.55s anti-double-click guard
    img = _make_search_msg_window_image(904, 600)
    snap = make_snapshot(img, window_id=77, title="Search chat history")
    layout = detect_search_msg_window_layout(img)

    clock = {"t": 100.0}
    slept: list[float] = []
    clicked_pts: list[tuple[float, float]] = []
    monkeypatch.setattr(search_mod.time, "monotonic", lambda: clock["t"])
    monkeypatch.setattr(
        search_mod.time,
        "sleep",
        lambda dt: (slept.append(dt), clock.__setitem__("t", clock["t"] + dt)),
    )

    clicker = _LeftPaneSingleClicker(click_fn=lambda sx, sy: clicked_pts.append((sx, sy)))
    with pytest.raises(SearchChatMessagesError):
        # Right-pane 'Enter' button coordinate MUST be rejected!
        clicker.click_left_row(snap, layout, (850.0, 120.0))
    with pytest.raises(SearchChatMessagesError):
        # Right-pane message row coordinate MUST be rejected!
        clicker.click_left_row(snap, layout, (520.0, 240.0))
    assert clicked_pts == []

    clicker.click_left_row(snap, layout, (140.0, 150.0))
    clock["t"] += 0.10
    clicker.click_left_row(snap, layout, (140.0, 210.0))
    assert len(clicked_pts) == 2
    assert slept and slept[0] >= 0.45


def test_workflow_zero_hit_distinguishes_existing_chat_vs_chat_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main_img = Image.new("RGB", (900, 620), (30, 30, 30))
    main_win = {"window_id": 10, "title": "Weixin", "bounds": Rect(0, 0, 900, 620)}
    no_res_img = Image.new("RGB", (320, 120), (38, 38, 40))
    no_res_popup = {"window_id": 11, "title": "", "bounds": Rect(10, 60, 320, 120)}
    clicked: list[tuple[float, float]] = []

    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 999)
    monkeypatch.setattr(search_mod._wx_vis, "find_main_wechat_window", lambda _pid: main_win)
    monkeypatch.setattr(search_mod._wx_vis, "list_wechat_windows", lambda _pid: [main_win])
    monkeypatch.setattr(wx_ax, "focus_and_type_search", lambda _q: None)
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda x, y: clicked.append((x, y)))
    monkeypatch.setattr(
        search_mod._wx_vis,
        "find_search_popup_window",
        lambda _pid, _mb, min_height=85.0: no_res_popup,
    )
    monkeypatch.setattr(
        search_mod._wx_vis,
        "capture_window",
        lambda w: make_snapshot(
            no_res_img if w["window_id"] == 11 else main_img,
            window_id=w["window_id"],
            title=w.get("title", ""),
        ),
    )
    monkeypatch.setattr(
        search_mod._wx_vis,
        "ocr_region",
        lambda _snap, _reg=None: [
            OCRTextBox("No results found", Rect(40, 40, 160, 20), 0.99)
        ],
    )

    # Case 1: existing unread chat in sidebar -> ok=True, total_matches=0, zero clicks!
    monkeypatch.setattr(wx_ax, "get_current_chat_name", lambda: "File Transfer")
    monkeypatch.setattr(
        wx_ax,
        "inspect_recent_chats",
        lambda limit=None, unread_only=False: {
            "recent_chats": [{"chat_name": "王含灵", "unread": True}]
        },
    )
    res_ok = search_chat_messages_workflow(query="nonexistent_kw", chat_name="王含灵")
    assert res_ok["ok"] is True
    assert res_ok["scope"] == "chat"
    assert res_ok["chat_name"] == "王含灵"
    assert res_ok["total_matches"] == 0
    assert res_ok["matches"] == []
    assert clicked == []

    # Case 2: unknown chat -> chat_not_found with dict candidates, still zero clicks!
    monkeypatch.setattr(
        wx_ax,
        "inspect_recent_chats",
        lambda limit=None, unread_only=False: {"recent_chats": []},
    )
    monkeypatch.setattr(wx_ax, "get_search_list", lambda timeout=2.0: no_res_popup)
    monkeypatch.setattr(wx_ax, "scroll_popup_down", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        wx_ax,
        "_collect_search_entries",
        lambda _sl: [
            wx_ax.SearchEntry(
                wx_ax.ScreenTarget(50, 90, Rect(20, 80, 80, 18), "Contacts"),
                "Contacts",
                80.0,
                is_header=True,
            ),
            wx_ax.SearchEntry(
                wx_ax.ScreenTarget(120, 130, Rect(70, 120, 100, 20), "Alice Wang"),
                "Alice Wang",
                120.0,
            ),
        ],
    )
    with pytest.raises(SearchChatMessagesError) as exc_info:
        search_chat_messages_workflow(query="nonexistent_kw", chat_name="Alice")
    assert exc_info.value.error_code == "chat_not_found"
    assert exc_info.value.extra["candidates"] == {
        "contacts": ["Alice Wang"],
        "group_chats": [],
    }
    assert clicked == []


def test_workflow_global_quota_rollover_single_chat_offset_and_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_mod.time, "sleep", lambda _dt: None)
    main_win = {"window_id": 10, "title": "Weixin", "bounds": Rect(0, 0, 900, 620)}
    popup_win = {"window_id": 11, "title": "", "bounds": Rect(10, 60, 320, 320)}
    search_win = {
        "window_id": 22,
        "title": "Search chat history",
        "bounds": Rect(100, 80, 904, 600),
    }

    s_img = _make_search_msg_window_image(904, 600, selected_row_y=(104, 166))
    layout = detect_search_msg_window_layout(s_img)
    fg = (232, 232, 235)
    sec = (118, 118, 122)
    for ry in (112, 178):
        _paint_box(s_img, Rect(18, ry, 36, 36), (90, 130, 210))
    _paint_box(s_img, Rect(66, 114, 90, 18), fg)
    _paint_box(s_img, Rect(66, 138, 120, 14), sec)
    _paint_box(s_img, Rect(66, 180, 90, 18), fg)
    _paint_box(s_img, Rect(66, 204, 150, 14), sec)

    rl = layout.right_list
    for idx in range(3):
        ay = int(rl.y + 18 + idx * 84)
        _paint_box(s_img, Rect(rl.x + 18, ay, 34, 34), (90, 130, 210))
        _paint_box(s_img, Rect(rl.x + 64, ay, 50, 15), sec)
        _paint_box(s_img, Rect(rl.right - 74, ay, 54, 14), sec)
        _paint_box(s_img, Rect(rl.x + 64, ay + 24, 150, 18), fg)

    state = {"search_open": False, "active_left": "ChatA", "closed_wids": [], "dismissed": 0}
    all_clicks: list[tuple[float, float]] = []

    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 999)
    monkeypatch.setattr(search_mod._wx_vis, "find_main_wechat_window", lambda _pid: main_win)
    monkeypatch.setattr(
        search_mod._wx_vis,
        "list_wechat_windows",
        lambda _pid: ([search_win, main_win] if state["search_open"] else [main_win]),
    )
    monkeypatch.setattr(wx_ax, "focus_and_type_search", lambda _q: None)
    monkeypatch.setattr(
        wx_ax,
        "dismiss_search_popup_if_open",
        lambda: state.__setitem__("dismissed", state["dismissed"] + 1),
    )
    monkeypatch.setattr(
        search_mod,
        "close_owned_search_msg_window",
        lambda _pid, wid, _mwid: (
            state["closed_wids"].append(wid),
            state.__setitem__("search_open", False),
        ),
    )
    monkeypatch.setattr(
        search_mod,
        "ensure_main_window_frontmost",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        search_mod._wx_vis,
        "find_search_popup_window",
        lambda _pid, _mb, min_height=85.0: popup_win,
    )

    def _fake_click(sx: float, sy: float) -> None:
        all_clicks.append((sx, sy))
        if not state["search_open"]:
            state["search_open"] = True
            state["active_left"] = "ChatA"
        else:
            ly = sy - search_win["bounds"].y
            state["active_left"] = "ChatA" if ly < 168 else "ChatB"

    monkeypatch.setattr(wx_ax, "click_screen_point", _fake_click)
    monkeypatch.setattr(wx_ax, "post_scroll", lambda *_a, **_kw: None)

    popup_img = Image.new("RGB", (320, 320), (38, 38, 40))
    _paint_box(popup_img, Rect(20, 40, 90, 16), sec)
    _paint_box(popup_img, Rect(70, 74, 90, 18), fg)

    def _fake_capture(win_info: dict) -> WindowSnapshot:
        if win_info["window_id"] == 11:
            return make_snapshot(popup_img, window_id=11, bounds=popup_win["bounds"])
        return make_snapshot(
            s_img,
            window_id=win_info["window_id"],
            title=win_info.get("title", ""),
            bounds=win_info["bounds"],
        )

    monkeypatch.setattr(search_mod._wx_vis, "capture_window", _fake_capture)

    def _fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 11:
            return [
                OCRTextBox("Chat History", Rect(20, 40, 90, 16), 0.99),
                OCRTextBox("ChatA", Rect(70, 74, 90, 18), 0.99),
            ]
        if region == layout.left_list:
            return [
                OCRTextBox("ChatA", Rect(66, 114, 90, 18), 0.99),
                OCRTextBox("single hit", Rect(66, 138, 120, 14), 0.96),
                OCRTextBox("ChatB(8)", Rect(66, 180, 90, 18), 0.99),
                OCRTextBox("3 related messages in total", Rect(66, 204, 150, 14), 0.96),
            ]
        if region is not None and abs(region.y - layout.right_header.y) <= 4.0:
            cnt = 1 if state["active_left"] == "ChatA" else 3
            return [
                OCRTextBox(
                    f'{cnt} chat record(s) matching "roadmap" found',
                    Rect(layout.split_x + 20, layout.top_divider_y + 14, 260, 18),
                    0.99,
                ),
                OCRTextBox(
                    "Enter",
                    Rect(820, layout.top_divider_y + 14, 56, 18),
                    0.99,
                ),
            ]
        if state["active_left"] == "ChatA":
            ay = int(rl.y + 18)
            return [
                OCRTextBox("Bob", Rect(rl.x + 64, ay, 50, 15), 0.99),
                OCRTextBox("16:40", Rect(rl.right - 74, ay, 54, 14), 0.98),
                OCRTextBox("roadmap v1", Rect(rl.x + 64, ay + 24, 150, 18), 0.99),
            ]
        out: list[OCRTextBox] = []
        for idx, (ts, msg) in enumerate(
            [("15:30", "roadmap newest"), ("12:10", "roadmap mid"), ("09:00", "roadmap oldest")]
        ):
            ay = int(rl.y + 18 + idx * 84)
            out.extend(
                [
                    OCRTextBox("Alice", Rect(rl.x + 64, ay, 50, 15), 0.99),
                    OCRTextBox(ts, Rect(rl.right - 74, ay, 54, 14), 0.98),
                    OCRTextBox(msg, Rect(rl.x + 64, ay + 24, 150, 18), 0.99),
                ]
            )
        return out

    monkeypatch.setattr(search_mod._wx_vis, "ocr_region", _fake_ocr)
    monkeypatch.setattr(wx_ax, "ocr_region", _fake_ocr)

    # 1. Global search (`limit=3, max_chats=2`): ChatA uses 1 of its 2 quota, rolling unused 1 to ChatB (gets 2)!
    res_g = search_chat_messages_workflow(query="roadmap", limit=3, max_chats=2)
    assert res_g["ok"] is True
    assert res_g["scope"] == "global"
    assert res_g["order"] == "newest_first"
    assert res_g["returned_count"] == 3
    assert res_g["has_more"] is True
    assert [m["text"] for m in res_g["matches"]] == [
        "roadmap v1",
        "roadmap newest",
        "roadmap mid",
    ]
    assert res_g["matched_chats"] == [
        {"chat_name": "ChatA", "match_count": 1, "preview": "single hit", "returned_count": 1},
        {"chat_name": "ChatB", "match_count": 3, "returned_count": 2},
    ]
    assert state["closed_wids"] == [22]
    # Verify NO click inside SearchMsgWindow ever fell in the right pane (`x >= split_x`)
    for sx, sy in all_clicks[1:]:
        lx = sx - search_win["bounds"].x
        assert lx < layout.split_x - 10.0

    # 2. Single-chat search with `offset=1, limit=1` on `ChatB` -> non-overlapping middle hit + next_offset=2!
    state["closed_wids"].clear()
    res_c = search_chat_messages_workflow(
        query="roadmap", chat_name="ChatB", limit=1, offset=1
    )
    assert res_c["ok"] is True
    assert res_c["scope"] == "chat"
    assert res_c["chat_name"] == "ChatB"
    assert res_c["total_matches"] == 3
    assert [m["text"] for m in res_c["matches"]] == ["roadmap mid"]
    assert res_c["has_more"] is True
    assert res_c["next_offset"] == 2
    assert state["closed_wids"] == [22]

    # 3. Pre-existing `owned_by_us=False` singleton SearchMsgWindow MUST NOT be closed even on mid-run exception!
    state["closed_wids"].clear()
    state["search_open"] = True  # Already open before tool starts -> owned_by_us=False!
    monkeypatch.setattr(
        search_mod,
        "_execute_global_search",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    with pytest.raises(RuntimeError, match="boom"):
        search_chat_messages_workflow(query="roadmap")
    assert state["closed_wids"] == []
    assert state["dismissed"] >= 3


def test_widescreen_layout_date_timestamps_clipped_previews_and_scrollbar_safety() -> None:
    # 1. Single-chat Search Chat History title must NEVER match SearchMsgWindow even case-insensitively
    assert not is_search_msg_window_title("Search Chat History", case_insensitive=True)
    assert not is_search_msg_window_title("查找聊天内容", case_insensitive=True)

    # 2. Ultrawide 1920x1037 tiled window with fixed 240pt left pane
    wide_img = _make_search_msg_window_image(
        1920, 1037, light=False, top_y=132, split_x=240, detail_hdr_y=178
    )
    wide_layout = detect_search_msg_window_layout(wide_img)
    assert abs(wide_layout.split_x - 240.0) <= 2.0

    # 3. Left pane: top-clipped half-avatar + green preview, preview ending with time/date,
    #    relaxed count regex without '共', and right-edge overlay scrollbar NOT triggering is_selected!
    left_img = _make_search_msg_window_image(
        958, 600, light=False, top_y=96, split_x=240, detail_hdr_y=144
    )
    ll = detect_search_msg_window_layout(left_img).left_list
    # Paint a bright overlay scrollbar along the right 10pt edge (`x=229..238`)
    _paint_box(left_img, Rect(229, ll.y + 4, 9, 260), (95, 95, 100))
    # Top-clipped 22pt half-avatar (`av.y == ll.y + 2`, `ah=22 < 28`) + its green preview line
    _paint_box(left_img, Rect(14, ll.y + 2, 36, 22), (90, 130, 210))
    _paint_box(left_img, Rect(56, ll.y + 12, 145, 15), (40, 170, 90))
    # Intact card below with preview ending in a timestamp ("明天会议改到 14:00") + "6条相关聊天记录"
    _paint_box(left_img, Rect(14, ll.y + 62, 36, 36), (200, 120, 80))
    _paint_box(left_img, Rect(56, ll.y + 64, 92, 17), (232, 232, 235))
    _paint_box(left_img, Rect(176, ll.y + 65, 44, 14), (118, 118, 122))
    _paint_box(left_img, Rect(56, ll.y + 85, 155, 15), (40, 170, 90))
    _paint_box(left_img, Rect(56, ll.y + 106, 130, 14), (118, 118, 122))

    rows = parse_search_msg_left_rows(
        left_img,
        ll,
        [
            OCRTextBox("orphan green preview", Rect(56, ll.y + 12, 145, 15), 0.96),
            OCRTextBox("项目讨论组", Rect(56, ll.y + 64, 92, 17), 0.99),
            OCRTextBox("03/18", Rect(176, ll.y + 65, 44, 14), 0.96),
            OCRTextBox("明天会议改到 14:00", Rect(56, ll.y + 85, 155, 15), 0.97),
            OCRTextBox("6条相关聊天记录", Rect(56, ll.y + 106, 130, 14), 0.98),
        ],
    )
    assert len(rows) == 1
    assert rows[0].chat_name == "项目讨论组"
    assert rows[0].time == "03/18"
    assert rows[0].preview == "明天会议改到 14:00"
    assert rows[0].match_count == 6
    assert rows[0].is_selected is False

    # 4. Split header boxes & relaxed Chinese header count
    assert (
        parse_search_detail_header_count(
            [
                OCRTextBox("共 18 条", Rect(260, 110, 60, 18), 0.99),
                OCRTextBox('与"发票"的聊天记录', Rect(324, 110, 150, 18), 0.99),
            ]
        )
        == 18
    )

    # 5. Right pane: date-only timestamps ('2026/03/01', 'Yesterday') + left-aligned user text '查看上下文'
    #    preserved while right-side hover link '查看上下文' is filtered out!
    rl = detect_search_msg_window_layout(left_img).right_list
    _paint_box(left_img, Rect(rl.x + 18, rl.y + 18, 34, 34), (90, 130, 210))
    _paint_box(left_img, Rect(rl.x + 18, rl.y + 102, 34, 34), (90, 130, 210))
    for r_sec in (
        Rect(rl.x + 64, rl.y + 18, 48, 15),
        Rect(rl.right - 84, rl.y + 18, 66, 14),
        Rect(rl.right - 120, rl.y + 42, 74, 14),
        Rect(rl.x + 64, rl.y + 102, 48, 15),
        Rect(rl.right - 84, rl.y + 102, 66, 14),
    ):
        _paint_box(left_img, r_sec, (118, 118, 122))
    _paint_box(left_img, Rect(rl.x + 64, rl.y + 42, 92, 18), (232, 232, 235))
    _paint_box(left_img, Rect(rl.x + 64, rl.y + 126, 76, 18), (232, 232, 235))

    _, entries, _, _ = parse_search_detail_entries(
        left_img,
        rl,
        [
            OCRTextBox("Alice", Rect(rl.x + 64, rl.y + 18, 48, 15), 0.99),
            OCRTextBox("2026/03/01", Rect(rl.right - 84, rl.y + 18, 66, 14), 0.98),
            OCRTextBox("发票已归档", Rect(rl.x + 64, rl.y + 42, 92, 18), 0.99),
            OCRTextBox("查看上下文", Rect(rl.right - 120, rl.y + 42, 74, 14), 0.96),
            OCRTextBox("Bob", Rect(rl.x + 64, rl.y + 102, 48, 15), 0.99),
            OCRTextBox("Yesterday", Rect(rl.right - 84, rl.y + 102, 66, 14), 0.98),
            OCRTextBox("查看上下文", Rect(rl.x + 64, rl.y + 126, 76, 18), 0.99),
        ],
        at_top=True,
        at_bottom=True,
    )
    assert [(e.sender, e.time, e.text) for e in entries] == [
        ("Alice", "2026/03/01", "发票已归档"),
        ("Bob", "Yesterday", "查看上下文"),
    ]


def test_occluded_preexisting_window_and_empty_offset_pagination_termination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_mod.time, "sleep", lambda _dt: None)
    main_win = {"window_id": 10, "title": "Weixin", "bounds": Rect(0, 0, 900, 620)}
    stale_behind = {
        "window_id": 22,
        "title": "Search chat history",
        "bounds": Rect(40, 40, 904, 600),
    }
    s_img = _make_search_msg_window_image(904, 600)
    snap = make_snapshot(s_img, window_id=22, title="Search chat history", bounds=stale_behind["bounds"])
    full_r = Rect(0.0, 0.0, 904.0, 600.0)
    old_sig = search_mod.compute_region_signature(s_img, full_r, grid_size=(48, 48))

    # Stale window stays behind main_win (`z_idx=1 >= cur_main_z=0`) with unchanged signature -> MUST time out!
    monkeypatch.setattr(search_mod._wx_vis, "list_wechat_windows", lambda _pid: [main_win, stale_behind])
    monkeypatch.setattr(search_mod._wx_vis, "capture_window", lambda _w: snap)
    with pytest.raises(SearchChatMessagesError) as exc_info:
        search_mod._wait_for_search_msg_window(
            pid=999,
            main_wid=10,
            pre_wids={10, 22},
            pre_search_state={22: (1, old_sig)},
            pre_main_z=0,
            timeout=0.35,
        )
    assert exc_info.value.error_code == "search_window_unavailable"

    # Out-of-range offset (`offset=10` when physical bottom only has 2 messages despite header saying 15)
    # MUST return `has_more=False, next_offset=None` so callers never loop infinitely!
    layout = detect_search_msg_window_layout(s_img)
    rl = layout.right_list
    _paint_box(s_img, Rect(18, 112, 36, 36), (90, 130, 210))
    _paint_box(s_img, Rect(66, 114, 90, 18), (232, 232, 235))
    _paint_box(s_img, Rect(rl.x + 18, int(rl.y + 18), 34, 34), (90, 130, 210))
    _paint_box(s_img, Rect(rl.x + 64, int(rl.y + 18), 50, 15), (118, 118, 122))
    _paint_box(s_img, Rect(rl.right - 74, int(rl.y + 18), 54, 14), (118, 118, 122))
    _paint_box(s_img, Rect(rl.x + 64, int(rl.y + 42), 120, 18), (232, 232, 235))

    monkeypatch.setattr(
        search_mod._wx_vis,
        "list_wechat_windows",
        lambda _pid: [stale_behind, main_win],
    )
    monkeypatch.setattr(wx_ax, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda *_a, **_kw: None)

    def _ocr_bottom(_snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if region == layout.left_list:
            return [OCRTextBox("ChatA", Rect(66, 114, 90, 18), 0.99)]
        if region is not None and abs(region.y - layout.right_header.y) <= 4.0:
            return [
                OCRTextBox(
                    '15 chat record(s) matching "kw" found',
                    Rect(layout.split_x + 20, layout.top_divider_y + 14, 240, 18),
                    0.99,
                )
            ]
        return [
            OCRTextBox("Alice", Rect(rl.x + 64, int(rl.y + 18), 50, 15), 0.99),
            OCRTextBox("14:00", Rect(rl.right - 74, int(rl.y + 18), 54, 14), 0.98),
            OCRTextBox("only hit", Rect(rl.x + 64, int(rl.y + 42), 120, 18), 0.99),
        ]

    monkeypatch.setattr(search_mod._wx_vis, "ocr_region", _ocr_bottom)
    res_empty_page = search_mod._execute_single_chat_search(
        pid=999,
        search_wid=22,
        initial_snap=make_snapshot(s_img, window_id=22, title="Search chat history", bounds=stale_behind["bounds"]),
        initial_layout=layout,
        cleaned_query="kw",
        cleaned_chat="ChatA",
        limit=5,
        offset=10,
        clicker=_LeftPaneSingleClicker(click_fn=lambda *_a: None),
    )
    assert res_empty_page is not None
    assert res_empty_page["returned_count"] == 0
    assert res_empty_page["has_more"] is False
    assert res_empty_page["next_offset"] is None


def test_selected_top_clip_full_offset_sweep_and_cold_scroll_no_desync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Sweep `shift = 1..55pt` on a SELECTED 3-line card (both Dark and Light modes):
    #    must NEVER emit a ghost chat from the green-highlighted preview line!
    for light in (False, True):
        fg = (30, 30, 30) if light else (232, 232, 235)
        sec = (145, 145, 145) if light else (118, 118, 122)
        grn = (35, 165, 85)
        for selected in (False, True):
            for av_x in (12.0, 14.0):
                for shift in range(0, 56):
                    top_y = 132
                    base_y = top_y + 1 + 10 - shift
                    sel_band = (
                        (max(top_y + 1, base_y - 6), max(top_y + 1, base_y + 68))
                        if selected and (base_y + 68) > (top_y + 1)
                        else None
                    )
                    img = _make_search_msg_window_image(
                        958,
                        600,
                        light=light,
                        top_y=top_y,
                        split_x=240,
                        detail_hdr_y=178,
                        selected_row_y=sel_band,
                    )
                    ll = detect_search_msg_window_layout(img).left_list

                    # Card 0 (unclipped for shift=0..3, top-clipped as shift increases)
                    av0_y0 = max(int(ll.y), base_y)
                    av0_y1 = base_y + 36
                    if av0_y1 > av0_y0:
                        _paint_box(
                            img,
                            Rect(av_x, float(av0_y0), 36.0, float(av0_y1 - av0_y0)),
                            (90, 130, 210),
                        )
                    boxes: list[OCRTextBox] = []
                    for txt, dy, h_box, col in (
                        ("ClippedTopChat 19:26", 2, 16, fg),
                        ("Quote OK green preview...", 23, 15, grn),
                        ("6 related message(s) in to...", 45, 14, sec),
                    ):
                        by0 = base_y + dy
                        by1 = by0 + h_box
                        cy = (by0 + by1) * 0.5
                        if cy > ll.y + 1.5 and by0 < ll.bottom:
                            vis_y0 = max(ll.y, float(by0))
                            r = Rect(56.0, vis_y0, 168.0, max(2.0, float(by1) - vis_y0))
                            _paint_box(img, r, col)
                            boxes.append(OCRTextBox(txt, r, 0.98))

                    # Card 1 (intact below Card 0)
                    c1_y = base_y + 78
                    _paint_box(img, Rect(av_x, float(c1_y), 36.0, 36.0), (200, 120, 80))
                    r1_t = Rect(56.0, float(c1_y + 2), 166.0, 16.0)
                    r1_s = Rect(56.0, float(c1_y + 24), 160.0, 14.0)
                    _paint_box(img, r1_t, fg)
                    _paint_box(img, r1_s, sec)
                    boxes.append(OCRTextBox("檔案傳輸 週三 19：26", r1_t, 0.99))
                    boxes.append(OCRTextBox("128 related message(s) in to...", r1_s, 0.97))

                    parsed = parse_search_msg_left_rows(img, ll, boxes)
                    names = [r.chat_name for r in parsed]
                    assert "Quote OK green preview..." not in names, (
                        f"Ghost chat emitted at light={light} selected={selected} av_x={av_x} shift={shift}: {parsed}"
                    )
                    if base_y >= ll.y + 3.0:
                        assert names[0] == "ClippedTopChat", (
                            f"Unclipped first row dropped at light={light} selected={selected} av_x={av_x} shift={shift}: {parsed}"
                        )
                    assert "檔案傳輸" in names
                    second = next(r for r in parsed if r.chat_name == "檔案傳輸")
                    assert second.time == "週三 19:26"
                    assert second.match_count == 128

        # Also verify selected 2x2 group mosaic avatar (with 2px sel_rgb internal seam)
        # AND low-contrast invisible-avatar unclipped first row are NEVER dropped!
        sel_rgb = (220, 220, 220) if light else (58, 58, 62)
        bg_rgb = (243, 243, 243) if light else (30, 30, 32)
        for mosaic in (True, False):
            g_img = _make_search_msg_window_image(
                958, 600, light=light, top_y=132, split_x=240, detail_hdr_y=178,
                selected_row_y=(135, 203) if mosaic else None,
            )
            g_ll = detect_search_msg_window_layout(g_img).left_list
            if mosaic:
                # 2x2 group mosaic with 2px horizontal & vertical seams matching sel_rgb
                _paint_box(g_img, Rect(14, 140, 17, 17), (80, 140, 210))
                _paint_box(g_img, Rect(33, 140, 17, 17), (210, 120, 90))
                _paint_box(g_img, Rect(14, 159, 17, 17), (100, 180, 110))
                _paint_box(g_img, Rect(33, 159, 17, 17), (180, 130, 210))
                _paint_box(g_img, Rect(14, 157, 36, 2), sel_rgb)
            else:
                # Invisible low-contrast avatar matching background RGB
                _paint_box(g_img, Rect(14, 140, 36, 36), bg_rgb)
            # Second row with visible avatar 66pt below
            _paint_box(g_img, Rect(14, 206, 36, 36), (200, 120, 80))
            gt1 = Rect(56, 142, 110, 16)
            gs1 = Rect(56, 164, 140, 14)
            gt2 = Rect(56, 208, 110, 16)
            gs2 = Rect(56, 230, 140, 14)
            _paint_box(g_img, gt1, fg)
            _paint_box(g_img, gs1, sec)
            _paint_box(g_img, gt2, fg)
            _paint_box(g_img, gs2, sec)
            g_rows = parse_search_msg_left_rows(
                g_img,
                g_ll,
                [
                    OCRTextBox("GroupFirst", gt1, 0.99),
                    OCRTextBox("3 related messages in total", gs1, 0.97),
                    OCRTextBox("File Transfer", gt2, 0.99),
                    OCRTextBox("1 related message in total", gs2, 0.97),
                ],
            )
            assert [r.chat_name for r in g_rows] == ["GroupFirst", "File Transfer"]

        # 2-line 66pt-stride top-clipped Card 0 + low-contrast avatar Card 1 (with green preview)
        for shift_2l in range(12, 46, 4):
            c0_y = 133 + 10 - shift_2l
            c2_img = _make_search_msg_window_image(
                958, 600, light=light, top_y=132, split_x=240, detail_hdr_y=178
            )
            c2_ll = detect_search_msg_window_layout(c2_img).left_list
            av0_top = max(int(c2_ll.y), c0_y)
            if c0_y + 36 > av0_top:
                _paint_box(
                    c2_img,
                    Rect(14, float(av0_top), 36, float(c0_y + 36 - av0_top)),
                    (90, 130, 210),
                )
            c2_boxes: list[OCRTextBox] = []
            p0_y = c0_y + 23
            if p0_y + 7.5 > c2_ll.y + 1.5:
                r_p0 = Rect(56.0, max(c2_ll.y, float(p0_y)), 150.0, 15.0)
                _paint_box(c2_img, r_p0, grn)
                c2_boxes.append(OCRTextBox("Card0 green preview", r_p0, 0.97))
            c1_base = c0_y + 66
            _paint_box(c2_img, Rect(14, float(c1_base), 36, 36), bg_rgb)
            r_c1_t = Rect(56.0, float(c1_base + 2), 130.0, 16.0)
            r_c1_p = Rect(56.0, float(c1_base + 23), 150.0, 15.0)
            _paint_box(c2_img, r_c1_t, fg)
            _paint_box(c2_img, r_c1_p, grn)
            c2_boxes.extend(
                [
                    OCRTextBox("IntactSecondChat", r_c1_t, 0.99),
                    OCRTextBox("Card1 green preview", r_c1_p, 0.97),
                ]
            )
            c2_rows = parse_search_msg_left_rows(c2_img, c2_ll, c2_boxes)
            assert [r.chat_name for r in c2_rows] == ["IntactSecondChat"]
            assert c2_rows[0].preview == "Card1 green preview"

    # 2. Traditional Chinese `週` + period + fullwidth colon in right-pane fused header
    m_hdr = search_mod._DETAIL_FUSED_HEADER_RE.match("研究群組 週日 下午 2：30")
    assert m_hdr is not None
    assert m_hdr.group("sender") == "研究群組"
    assert search_mod._normalize_search_timestamp(m_hdr.group("time")) == "週日 下午 2:30"

    # 3. Normal scroll wheel (`upward_sign = +1`) cold start (`_CACHED_UPWARD_SCROLL_SIGN = None`):
    #    1st downward scroll moves to page 1 and caches `+1`; 2nd downward scroll at bottom MUST NOT
    #    probe upward or desync live window from returned snapshot!
    monkeypatch.setattr(search_mod.time, "sleep", lambda _dt: None)
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", None)
    page0 = _make_search_msg_window_image(904, 600, split_x=240)
    page1 = _make_search_msg_window_image(904, 600, split_x=240)
    for k, yy in enumerate((120, 200, 280, 360)):
        _paint_box(page0, Rect(16, yy + k * 4, 36, 36), (80 + k * 30, 140, 210))
        _paint_box(page1, Rect(16, yy + k * 4 - 44, 36, 36), (80 + k * 30, 140, 210))

    win_meta = {"window_id": 22, "title": "Search chat history", "bounds": Rect(0, 0, 904, 600)}
    live_state = {"page": 0, "deltas": []}

    def _on_scroll(_pt: tuple[float, float], delta: int) -> None:
        live_state["deltas"].append(delta)
        if delta < 0 and live_state["page"] == 0:
            live_state["page"] = 1
        elif delta > 0 and live_state["page"] == 1:
            live_state["page"] = 0

    monkeypatch.setattr(wx_ax, "post_scroll", _on_scroll)
    monkeypatch.setattr(search_mod._wx_vis, "list_wechat_windows", lambda _pid: [win_meta])
    monkeypatch.setattr(
        search_mod._wx_vis,
        "capture_window",
        lambda _w: make_snapshot(
            page1 if live_state["page"] == 1 else page0,
            window_id=22,
            title="Search chat history",
            bounds=win_meta["bounds"],
        ),
    )

    s0 = make_snapshot(page0, window_id=22, title="Search chat history", bounds=win_meta["bounds"])
    l0 = detect_search_msg_window_layout(s0.image_1x)
    s1, l1, moved1 = search_mod._scroll_left_pane(
        999, 22, s0, l0, direction="down", allow_polarity_probe=True
    )
    assert moved1 is True
    assert live_state["page"] == 1
    assert wx_ax._CACHED_UPWARD_SCROLL_SIGN == 1

    s2, _l2, moved2 = search_mod._scroll_left_pane(
        999, 22, s1, l1, direction="down", allow_polarity_probe=False
    )
    assert moved2 is False
    assert live_state["page"] == 1
    assert all(d < 0 for d in live_state["deltas"])
    assert s2.image_1x.tobytes() == page1.tobytes()


def test_cmd_f_scrolls_past_internet_search_results_and_matches_elided_fused_left_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_mod.time, "sleep", lambda _dt: None)

    # 1. Single-char / high-frequency query where WeChat 4.2 renders Contacts + Group Chats +
    #    Internet search results on page 0 and Chat History below the fold on page 1:
    #    _locate_and_click_chat_history_in_popup must scroll down and click Chat History!
    popup_bounds = Rect(120.0, 88.0, 368.0, 480.0)
    popup_meta = {"window_id": 55, "title": "", "bounds": popup_bounds}
    p0_img = Image.new("RGB", (368, 480), (42, 42, 44))
    p1_img = Image.new("RGB", (368, 480), (42, 42, 44))
    for r_h in (Rect(24, 20, 70, 14), Rect(24, 150, 90, 14), Rect(24, 300, 160, 14)):
        _paint_box(p0_img, r_h, (118, 118, 122))
    for r_t in (Rect(72, 56, 110, 16), Rect(72, 186, 120, 16), Rect(72, 338, 150, 16)):
        _paint_box(p0_img, r_t, (228, 228, 232))

    _paint_box(p1_img, Rect(24, 36, 96, 14), (118, 118, 122))
    _paint_box(p1_img, Rect(72, 76, 130, 16), (228, 228, 232))

    p_state = {"step": 0}
    clicked_popup: list[str] = []
    monkeypatch.setattr(
        search_mod._wx_vis, "find_search_popup_window", lambda *_a, **_kw: popup_meta
    )
    monkeypatch.setattr(
        search_mod._wx_vis,
        "capture_window",
        lambda _w: make_snapshot(
            p0_img if p_state["step"] == 0 else p1_img,
            window_id=55,
            bounds=popup_bounds,
        ),
    )

    def _popup_ocr(_snap: WindowSnapshot, _reg: Rect | None = None) -> list[OCRTextBox]:
        if p_state["step"] == 0:
            return [
                OCRTextBox("Contacts", Rect(24, 20, 70, 14), 0.99),
                OCRTextBox("Alice在路上", Rect(72, 56, 110, 16), 0.98),
                OCRTextBox("Group Chats", Rect(24, 150, 90, 14), 0.99),
                OCRTextBox("今天讨论组", Rect(72, 186, 120, 16), 0.98),
                OCRTextBox("Internet search results", Rect(24, 300, 160, 14), 0.99),
                OCRTextBox("Search 在", Rect(72, 338, 150, 16), 0.97),
            ]
        return [
            OCRTextBox("Chat History", Rect(24, 36, 96, 14), 0.99),
            OCRTextBox("2026春季大模型…", Rect(72, 76, 130, 16), 0.99),
        ]

    monkeypatch.setattr(search_mod._wx_vis, "ocr_region", _popup_ocr)
    monkeypatch.setattr(wx_ax, "ocr_region", _popup_ocr)
    monkeypatch.setattr(
        wx_ax,
        "scroll_popup_down",
        lambda *_a, **_kw: p_state.__setitem__("step", 1),
    )
    monkeypatch.setattr(
        wx_ax,
        "click_element_center",
        lambda target: clicked_popup.append(target.text),
    )

    assert (
        search_mod._locate_and_click_chat_history_in_popup(
            pid=999,
            main_bounds=Rect(0, 0, 960, 680),
            preferred_chat_name="2026春季大模型系统研讨群-正式群",
        )
        is True
    )
    assert p_state["step"] == 1
    assert clicked_popup == ["2026春季大模型…"]

    # 2. Left pane of SearchMsgWindow: narrow 240pt column fuses elided title + timestamp
    #    ('2026春季大模型...13:24', '分布式推理研讨.•• 昨天 09:15') -> clean elided title & time!
    s_img = _make_search_msg_window_image(904, 600, split_x=240)
    layout = detect_search_msg_window_layout(s_img)
    ll = layout.left_list
    rl = layout.right_list
    for ay in (140, 212):
        _paint_box(s_img, Rect(14, ay, 36, 36), (90, 135, 210))
        _paint_box(s_img, Rect(56, ay + 2, 174, 16), (232, 232, 235))
        _paint_box(s_img, Rect(56, ay + 24, 150, 14), (118, 118, 122))

    left_rows = parse_search_msg_left_rows(
        s_img,
        ll,
        [
            OCRTextBox("2026春季大模型...13:24", Rect(56, 142, 174, 16), 0.98),
            OCRTextBox("8188 related message(s) in ...", Rect(56, 164, 166, 14), 0.97),
            OCRTextBox("分布式推理研讨.•• Yesterday 22.：371", Rect(56, 214, 176, 16), 0.98),
            OCRTextBox("7条相关聊天...", Rect(56, 236, 150, 14), 0.97),
        ],
    )
    assert [(r.chat_name, r.time, r.match_count) for r in left_rows] == [
        ("2026春季大模型…", "13:24", 8188),
        ("分布式推理研讨…", "Yesterday 22:37", 7),
    ]

    # 3. Single-chat search with full group name matches unique elided left-pane row and
    #    reports the caller's full clean group name in returned matches & matched_chats.
    _paint_box(s_img, Rect(rl.x + 18, int(rl.y + 18), 34, 34), (90, 130, 210))
    _paint_box(s_img, Rect(rl.x + 64, int(rl.y + 18), 56, 15), (118, 118, 122))
    _paint_box(s_img, Rect(rl.right - 74, int(rl.y + 18), 54, 14), (118, 118, 122))
    _paint_box(s_img, Rect(rl.x + 64, int(rl.y + 42), 160, 18), (232, 232, 235))

    win_meta = {
        "window_id": 22,
        "title": "Search chat history",
        "bounds": Rect(0, 0, 904, 600),
    }
    monkeypatch.setattr(search_mod._wx_vis, "list_wechat_windows", lambda _pid: [win_meta])
    monkeypatch.setattr(
        search_mod._wx_vis,
        "capture_window",
        lambda _w: make_snapshot(s_img, window_id=22, bounds=win_meta["bounds"]),
    )
    monkeypatch.setattr(wx_ax, "post_scroll", lambda *_a, **_kw: None)

    def _single_chat_ocr(_snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if region == ll:
            return [
                OCRTextBox("2026春季大模型...13:24", Rect(56, 142, 174, 16), 0.98),
                OCRTextBox("1条相关聊天记录", Rect(56, 164, 150, 14), 0.97),
            ]
        if region is not None and abs(region.y - layout.right_header.y) <= 4.0:
            return [
                OCRTextBox(
                    '1条与"今天"相关的聊天记录',
                    Rect(layout.split_x + 20, layout.top_divider_y + 14, 240, 18),
                    0.99,
                )
            ]
        return [
            OCRTextBox("张老师", Rect(rl.x + 64, int(rl.y + 18), 56, 15), 0.99),
            OCRTextBox("13:24", Rect(rl.right - 74, int(rl.y + 18), 54, 14), 0.98),
            OCRTextBox("今天下午讨论系统方案", Rect(rl.x + 64, int(rl.y + 42), 160, 18), 0.99),
        ]

    monkeypatch.setattr(search_mod._wx_vis, "ocr_region", _single_chat_ocr)
    full_target = "2026春季大模型系统研讨群-正式群"
    res = search_mod._execute_single_chat_search(
        pid=999,
        search_wid=22,
        initial_snap=make_snapshot(s_img, window_id=22, bounds=win_meta["bounds"]),
        initial_layout=layout,
        cleaned_query="今天",
        cleaned_chat=full_target,
        limit=5,
        offset=0,
        clicker=_LeftPaneSingleClicker(click_fn=lambda *_a: None),
    )
    assert res is not None
    assert res["chat_name"] == full_target
    assert res["matched_chats"][0]["chat_name"] == full_target
    assert res["matches"] == [
        {
            "chat_name": full_target,
            "sender": "张老师",
            "time": "13:24",
            "text": "今天下午讨论系统方案",
        }
    ]

    # 4. Cmd+F popup subtitle "15 related message(s)" at +22pt marks card `is_multi_hit=True`
    #    so multi-hit row is preferred over an unread 1-hit row when View All is absent!
    sub_popup_img = Image.new("RGB", (368, 320), (42, 42, 44))
    _paint_box(sub_popup_img, Rect(24, 20, 96, 14), (118, 118, 122))
    for rt in (Rect(72, 58, 120, 16), Rect(72, 124, 140, 16)):
        _paint_box(sub_popup_img, rt, (228, 228, 232))
    for rs in (Rect(72, 80, 150, 13), Rect(72, 146, 170, 13)):
        _paint_box(sub_popup_img, rs, (118, 118, 122))
    sub_snap = make_snapshot(sub_popup_img, window_id=56, bounds=Rect(0, 0, 368, 320))
    parsed_popup = wx_ax.extract_search_entries_from_popup(
        sub_snap,
        ocr_boxes=[
            OCRTextBox("Chat History", Rect(24, 20, 96, 14), 0.99),
            OCRTextBox("Unread OneHit Boss", Rect(72, 58, 120, 16), 0.99),
            OCRTextBox("今天开会讨论", Rect(72, 80, 150, 13), 0.97),
            OCRTextBox("MultiHit Project Group", Rect(72, 124, 140, 16), 0.99),
            OCRTextBox("15 related message(s) in ...", Rect(72, 146, 170, 13), 0.98),
        ],
    )
    trig, _, _ = _find_chat_history_trigger_in_entries(
        parsed_popup, default_section=None, preferred_chat_name=None
    )
    assert trig is not None and trig.text == "MultiHit Project Group"

    # 5. Two elided sibling groups in SearchMsgWindow left pane MUST raise ambiguous_chat_match
    #    rather than returning another group's messages relabeled as full_target!
    def _ambig_left_ocr(_snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if region == ll:
            return [
                OCRTextBox("2026春季大模型...13:24", Rect(56, 142, 174, 16), 0.98),
                OCRTextBox("3条相关聊天记录", Rect(56, 164, 150, 14), 0.97),
                OCRTextBox("2026春季大模型...09:10", Rect(56, 214, 174, 16), 0.98),
                OCRTextBox("9条相关聊天记录", Rect(56, 236, 150, 14), 0.97),
            ]
        return []

    monkeypatch.setattr(search_mod._wx_vis, "ocr_region", _ambig_left_ocr)
    with pytest.raises(SearchChatMessagesError) as exc_ambig:
        search_mod._execute_single_chat_search(
            pid=999,
            search_wid=22,
            initial_snap=make_snapshot(s_img, window_id=22, bounds=win_meta["bounds"]),
            initial_layout=layout,
            cleaned_query="今天",
            cleaned_chat=full_target,
            limit=5,
            offset=0,
            clicker=_LeftPaneSingleClicker(click_fn=lambda *_a: None),
        )
    assert exc_ambig.value.error_code == "ambiguous_chat_match"

    # 6. Global search MUST expand elided left-pane rows ("2026春季大模型…") instead of returning 0!
    monkeypatch.setattr(search_mod._wx_vis, "ocr_region", _single_chat_ocr)
    res_global_elided = search_mod._execute_global_search(
        pid=999,
        search_wid=22,
        initial_snap=make_snapshot(s_img, window_id=22, bounds=win_meta["bounds"]),
        initial_layout=layout,
        cleaned_query="今天",
        limit=5,
        max_chats=2,
        clicker=_LeftPaneSingleClicker(click_fn=lambda *_a: None),
    )
    assert res_global_elided["returned_count"] == 1
    assert res_global_elided["matches"][0]["chat_name"] == "2026春季大模型…"





def test_message_search_never_captures_a_dismissed_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    popup = {"window_id": 55, "bounds": Rect(60, 52, 368, 504)}
    windows = iter([popup, None])
    monkeypatch.setattr(search_mod.time, "sleep", lambda _: None)
    monkeypatch.setattr(
        search_mod._wx_vis, "find_search_popup_window", lambda *a, **kw: next(windows, None)
    )
    monkeypatch.setattr(
        search_mod._wx_vis, "capture_window", lambda _: pytest.fail("expired window")
    )
    with pytest.raises(wx_ax.WeChatOperationError) as exc:
        search_mod._locate_and_click_chat_history_in_popup(123, Rect(0, 0, 900, 700), None)
    assert exc.value.error_code == "search_interrupted"


def test_ci_headless_lease_isolation_and_short_no_results_contracts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    import wechat_mcp.wechat_input as wx_in

    monkeypatch.setattr(search_mod.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)

    # 1. Simulate headless macos-latest CI (WeChat not running: runningApplications -> [])
    #    inside require_foreground_session(999) WITHOUT mocking _get_running_wechat_pid:
    #    click_element_center, _collect_search_entries, and scroll_popup_down must not raise wechat_not_running.
    fake_ns_running = SimpleNamespace(
        runningApplicationsWithBundleIdentifier_=lambda _bid: [],
        runningApplicationWithProcessIdentifier_=lambda _pid: None,
    )
    monkeypatch.setattr(
        wx_ax, "AppKit", SimpleNamespace(NSRunningApplication=fake_ns_running)
    )
    popup_bounds = Rect(60.0, 52.0, 340.0, 320.0)
    popup_dict = {"window_id": 55, "bounds": popup_bounds}
    popup_img = Image.new("RGB", (340, 320), (42, 42, 44))
    clicked: list[tuple[float, float]] = []
    scrolled: list[int] = []
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda x, y: clicked.append((x, y)))
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda w: make_snapshot(popup_img, window_id=w["window_id"], bounds=w["bounds"]),
    )
    monkeypatch.setattr(wx_ax, "ocr_region", lambda *_a, **_kw: [])
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda **_kw: 1)
    monkeypatch.setattr(wx_ax, "post_scroll", lambda _pt, delta: scrolled.append(delta))

    with wx_in.require_foreground_session(999, reason="ci_test"):
        assert wx_in.is_in_foreground_lease() is True
        target = wx_ax.ScreenTarget(
            160.0, 120.0, Rect(100.0, 68.0, 40.0, 16.0), text="Row", search_popup_id=55
        )
        wx_ax.click_element_center(target)
        assert wx_ax._collect_search_entries(popup_dict) == []
        wx_ax.scroll_popup_down(popup_dict)
    assert len(clicked) == 1
    assert len(scrolled) == 1

    # 2. verify_chat_exists_zero_click runs emoji fallback queries under <85pt "No results found" short popup
    short_popup = {"window_id": 61, "bounds": Rect(60.0, 52.0, 340.0, 66.0)}
    short_img = Image.new("RGB", (340, 66), (42, 42, 44))
    queries: list[str] = []
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_: 321)
    monkeypatch.setattr(
        wx_ax, "find_main_wechat_window", lambda _: {"window_id": 10, "bounds": Rect(0, 0, 900, 700)}
    )
    monkeypatch.setattr(wx_ax, "can_reuse_open_chat", lambda _c: (False, None))
    monkeypatch.setattr(
        wx_ax, "inspect_recent_chats", lambda **_kw: {"recent_chats": []}
    )
    monkeypatch.setattr(wx_ax, "focus_and_type_search", lambda q: queries.append(q))
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(
        wx_ax._wx_vis,
        "find_search_popup_window",
        lambda _p, _b, min_height=85.0: short_popup if min_height <= 70.0 else None,
    )
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda w: make_snapshot(short_img, window_id=w["window_id"], bounds=w["bounds"]),
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_a, **_kw: [OCRTextBox("No results found", Rect(80.0, 22.0, 140.0, 16.0), 0.99)],
    )
    resolved, cands = search_mod.verify_chat_exists_zero_click("相亲相爱一家人®")
    assert resolved is None
    assert queries == ["相亲相爱一家人®", "相亲相爱一家人", "相亲相爱一家"]
    assert cands == {"contacts": [], "group_chats": []}

    # 3. _locate_and_click_chat_history_in_popup guards transient RuntimeError when short_popup closes mid-capture
    monkeypatch.setattr(
        search_mod._wx_vis,
        "find_search_popup_window",
        lambda _p, _b, min_height=85.0: short_popup if min_height <= 70.0 else None,
    )
    monkeypatch.setattr(
        search_mod._wx_vis,
        "capture_window",
        lambda _w: (_ for _ in ()).throw(RuntimeError("CGWindowListCreateImage failed")),
    )
    with pytest.raises(SearchChatMessagesError) as exc_short:
        search_mod._locate_and_click_chat_history_in_popup(321, Rect(0, 0, 900, 700), None)
    assert exc_short.value.error_code == "search_window_unavailable"

    # 4. >=85pt popup shrinking asynchronously to 64pt "No results found" dropdown before _read_search_popup
    #    returns False (0 hits) instead of raising search_interrupted!
    tall_initial = {"window_id": 62, "layer": 3, "bounds": Rect(60.0, 52.0, 340.0, 260.0)}
    shrunk_no_res = {"window_id": 63, "layer": 3, "bounds": Rect(60.0, 52.0, 340.0, 64.0)}
    seq = iter([tall_initial, shrunk_no_res, shrunk_no_res])
    monkeypatch.setattr(
        search_mod._wx_vis,
        "find_search_popup_window",
        lambda *_a, **_kw: next(seq, shrunk_no_res),
    )
    monkeypatch.setattr(
        search_mod._wx_vis,
        "capture_window",
        lambda w: make_snapshot(short_img, window_id=w["window_id"], bounds=w["bounds"]),
    )
    monkeypatch.setattr(
        search_mod._wx_vis,
        "ocr_region",
        lambda *_a, **_kw: [OCRTextBox("No results found", Rect(80.0, 22.0, 140.0, 16.0), 0.99)],
    )
    assert (
        search_mod._locate_and_click_chat_history_in_popup(321, Rect(0, 0, 900, 700), None)
        is False
    )


def test_unpainted_detail_pane_wait_and_right_edge_clock_ocr_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from wechat_mcp.search_chat_messages_utils import (
        _DetailRawEntry,
        _collect_right_pane_messages,
        _normalize_right_edge_clock_ocr,
    )

    # 1. Right-edge 'O'/'0' and 'I'/'l'/'1' clock OCR normalization + left-boundary protection
    assert _normalize_right_edge_clock_ocr("O3:14") == "03:14"
    assert _normalize_right_edge_clock_ocr("File Transfer O3:14") == "File Transfer 03:14"
    assert _normalize_right_edge_clock_ocr("File Transfer 12:O5") == "File Transfer 12:05"
    assert _normalize_right_edge_clock_ocr("文件传输助手…O3:141") == "文件传输助手…03:14"
    assert _normalize_right_edge_clock_ocr("Project v2:00") == "Project v2:00"
    assert _normalize_right_edge_clock_ocr("Year 2016:01") == "Year 2016:01"
    assert _normalize_right_edge_clock_ocr("Group O3") == "Group O3"

    base_img = _make_search_msg_window_image(selected_row_y=(98, 154))
    layout = detect_search_msg_window_layout(base_img)
    title_rect = Rect(64.0, 108.0, 304.0, 18.0)
    _paint_box(base_img, Rect(16.0, 104.0, 38.0, 38.0), (88, 128, 188))
    _paint_box(base_img, Rect(64.0, 108.0, 120.0, 18.0), (235, 235, 238))
    rows = parse_search_msg_left_rows(
        base_img,
        layout.left_list,
        [
            OCRTextBox("File Transfer O3:14", title_rect, 0.98),
            OCRTextBox("4 related messages", Rect(64.0, 130.0, 136.0, 15.0), 0.98),
        ],
    )
    assert len(rows) == 1
    assert rows[0].chat_name == "File Transfer"
    assert rows[0].time == "03:14"
    assert rows[0].match_count == 4

    # 2. Unpainted initial SearchMsgDetailView (header shows 4 matches, frame 0 blank -> frame 1 painted):
    #    waits for paint WITHOUT scrolling Match #1 off the top!
    blank_snap = make_snapshot(
        _make_search_msg_window_image(selected_row_y=(98, 154)),
        window_id=777,
        bounds=Rect(100.0, 80.0, 904.0, 600.0),
    )
    painted_img = _make_search_msg_window_image(selected_row_y=(98, 154))
    _paint_box(painted_img, Rect(430.0, 170.0, 260.0, 180.0), (210, 210, 215))
    painted_snap = make_snapshot(
        painted_img,
        window_id=777,
        bounds=Rect(100.0, 80.0, 904.0, 600.0),
    )
    captures = {"n": 0}
    scroll_calls: list[int] = []

    monkeypatch.setattr(
        search_mod._wx_vis,
        "list_wechat_windows",
        lambda _p: [{"window_id": 777, "title": "", "bounds": blank_snap.bounds}],
    )

    def fake_cap(_w: dict) -> WindowSnapshot:
        captures["n"] += 1
        return blank_snap if captures["n"] < 2 else painted_snap

    monkeypatch.setattr(search_mod._wx_vis, "capture_window", fake_cap)
    monkeypatch.setattr(
        search_mod._wx_vis,
        "ocr_region",
        lambda s, reg=None: (
            [OCRTextBox('4 chat records matching "MARKER"', Rect(410.0, 108.0, 240.0, 18.0), 0.99)]
            if (reg is not None and abs(reg.y - layout.right_header.y) <= 4.0)
            else (
                []
                if s is blank_snap
                else [OCRTextBox("painted", Rect(430.0, 180.0, 120.0, 18.0), 0.99)]
            )
        ),
    )
    raw_four = [
        _DetailRawEntry(
            sender="SelfUser",
            time="03:14",
            header_y=165.0 + idx * 60.0,
            body_lines=[],
            is_closed=True,
            text=f"MARKER #{4 - idx}",
        )
        for idx in range(4)
    ]
    monkeypatch.setattr(
        search_mod,
        "parse_search_detail_entries",
        lambda im, *_a, **_kw: (
            ([], [], 880.0, False)
            if im is blank_snap.image_1x
            else ([], raw_four, 880.0, False)
        ),
    )
    monkeypatch.setattr(
        search_mod._wx_ax,
        "post_scroll",
        lambda _pt, units: scroll_calls.append(units),
    )
    monkeypatch.setattr(search_mod.time, "sleep", lambda _s: None)

    _, _, total_cnt, msgs, has_more = _collect_right_pane_messages(
        321,
        777,
        blank_snap,
        layout,
        "File Transfer",
        10,
        1,
        allow_scroll=True,
    )
    assert total_cnt == 4
    assert [m["text"] for m in msgs] == [
        "MARKER #4",
        "MARKER #3",
        "MARKER #2",
        "MARKER #1",
    ]
    assert has_more is False
    assert scroll_calls == []

