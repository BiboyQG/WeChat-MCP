from __future__ import annotations

from contextlib import contextmanager
from datetime import date
import os
from typing import Any
from unittest.mock import patch

from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot, paint_text_box
from wechat_mcp import mcp_server
import wechat_mcp.chat_history_dates as ch_dates
import wechat_mcp.chat_title_utils as ct_utils
from wechat_mcp.chat_title_utils import EmojiEdgeFlags
import wechat_mcp.forward_message_by_chat_utils as fmbc_utils
import wechat_mcp.get_chat_info_utils as gci_utils
import wechat_mcp.list_recent_chats_utils as lrc_utils
import wechat_mcp.search_chat_history_utils as sch_utils
import wechat_mcp.wechat_accessibility as wx_ax
from wechat_mcp.wechat_errors import WeChatOperationError
import wechat_mcp.wechat_vision as wx_vis
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def _make_snap(
    w: int = 562,
    h: int = 640,
    bg: tuple[int, int, int] = (25, 25, 25),
    title: str = 'Chat history of "相亲相爱一家人☺️"(6)',
    wid: int = 501,
) -> WindowSnapshot:
    img = Image.new("RGB", (w, h), bg)
    return make_snapshot(img, window_id=wid, title=title, x=100.0, y=100.0)


def _box(text: str, rect: Rect, conf: float = 0.99) -> OCRTextBox:
    return OCRTextBox(text=text, rect=rect, confidence=conf)


# ---------------------------------------------------------------------------
# Issue #37: Emoji-bearing & Vision-hallucinated chat title matching
# ---------------------------------------------------------------------------


def test_matches_emoji_ocr_chat_title_leading_space_and_trailing_bridged() -> None:
    # Leading emoji OCR'd as `'3 '` (with 1 optical trailing space) and trailing `&`:
    assert ct_utils.matches_emoji_ocr_chat_title("3 FinNLP@ACL&", "♿FinNLP@ACL♿")
    assert ct_utils.matches_emoji_ocr_chat_title("③FinNLP@ACL&", "♿FinNLP@ACL♿")
    assert ct_utils.matches_emoji_ocr_chat_title("& FinNLP@ACL", "♿FinNLP@ACL♿")

    # Trailing emoji OCR'd as `'®'`, `'③'`, `'⑤'`, `' 。Y'`, `'.'`:
    assert ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人®", "相亲相爱一家人☺️")
    assert ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人③", "相亲相爱一家人☺️")
    assert ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人⑤", "相亲相爱一家人☺️")
    assert ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人 。Y", "相亲相爱一家人☺️")

    # Strictly reject bare space + digit/letter/CJK sibling suffixes (`' 2'`, `' A'`, `' 新'`):
    assert not ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人 2", "相亲相爱一家人☺️")
    assert not ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人 A", "相亲相爱一家人☺️")
    assert not ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人 新", "相亲相爱一家人☺️")
    assert not ct_utils.matches_emoji_ocr_chat_title("相亲相爱一家人(2)", "相亲相爱一家人☺️")


def test_detect_title_edge_emoji_pixels_in_box_vs_outside_and_wechat_green() -> None:
    img = Image.new("RGB", (320, 80), (30, 30, 30))
    draw = ImageDraw.Draw(img)
    title_rect = Rect(70.0, 24.0, 120.0, 20.0)

    # 1. WeChat `#07C160` search-keyword highlight green inside box must NOT count as emoji:
    draw.rectangle((72, 26, 92, 42), fill=(7, 193, 96))
    flags_green = ct_utils.detect_title_edge_emoji_pixels(
        img, title_rect, col_min_x=60.0, col_max_x=260.0
    )
    assert not flags_green.any_emoji

    # 2. Yellow-green emoji `(150, 210, 40)` immediately outside right edge -> `trail_outside=True, trail_in_box=False`:
    img2 = Image.new("RGB", (320, 80), (30, 30, 30))
    draw2 = ImageDraw.Draw(img2)
    draw2.rectangle((192, 26, 206, 42), fill=(150, 210, 40))
    flags_out = ct_utils.detect_title_edge_emoji_pixels(
        img2, title_rect, col_min_x=60.0, col_max_x=260.0
    )
    assert flags_out.trail_outside is True
    assert flags_out.trail_in_box is False

    # 3. Warm yellow emoji `(242, 188, 42)` inside right edge + blue wheelchair `(35, 130, 240)` inside left edge:
    img3 = Image.new("RGB", (320, 80), (30, 30, 30))
    draw3 = ImageDraw.Draw(img3)
    draw3.rectangle((72, 26, 86, 42), fill=(35, 130, 240))
    draw3.rectangle((174, 26, 188, 42), fill=(242, 188, 42))
    flags_in = ct_utils.detect_title_edge_emoji_pixels(
        img3, title_rect, col_min_x=60.0, col_max_x=260.0
    )
    assert flags_in.lead_in_box is True
    assert flags_in.trail_in_box is True


def test_tier1_and_pixel_stem_matching_protects_legitimate_siblings() -> None:
    # Unambiguous Tier-1 drift matching without pixel flags:
    assert ct_utils.matches_emoji_ocr_noise_stem("相亲相爱一家人®", "相亲相爱一家人")
    assert ct_utils.matches_emoji_ocr_noise_stem("相亲相爱一家人。", "相亲相爱一家人 。Y")
    assert ct_utils.matches_emoji_ocr_noise_stem("& FinNLP@ACL&", "FinNLP@ACL")

    # Pixel-backed `in_box` circled number & glyph matching:
    in_trail = EmojiEdgeFlags(trail_in_box=True)
    in_both = EmojiEdgeFlags(lead_in_box=True, trail_in_box=True)
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "相亲相爱一家人③", "相亲相爱一家人®", cand_edges=in_trail
    )
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "相亲相爱一家人⑤", "相亲相爱一家人", cand_edges=in_trail
    )
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "3 FinNLP@ACL&", "FinNLP@ACL", cand_edges=in_both
    )

    # When emoji is ONLY `trail_outside` (Vision dropped the emoji), in-box characters are real!
    out_only = EmojiEdgeFlags(trail_outside=True)
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "2026春招内推群2", "2026春招内推群1", cand_edges=out_only
    )

    # Legitimate titles & numbered/lettered/circled siblings WITHOUT emoji pixels must NEVER collapse:
    no_emoji = EmojiEdgeFlags()
    assert not ct_utils.matches_emoji_ocr_noise_stem("测试交流群1", "测试交流群2", cand_edges=no_emoji)
    assert not ct_utils.matches_emoji_ocr_noise_stem("项目研发组A", "项目研发组B", cand_edges=no_emoji)
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "2026春招内推群①", "2026春招内推群②", cand_edges=no_emoji
    )
    assert ct_utils.split_emoji_ocr_noise("McDonald's")[0] == "McDonald's"
    assert ct_utils.split_emoji_ocr_noise("UC San Diego™")[0] == "UC San Diego™"
    assert ct_utils.split_emoji_ocr_noise("Node.js")[0] == "Node.js"
    assert ct_utils.canonicalize_chat_title("Proj (2026)") == "Proj (2026)"
    assert (
        ct_utils.canonicalize_chat_title(
            "FinNLP@ACL 3", edges=EmojiEdgeFlags(trail_in_box=True)
        )
        == "FinNLP@ACL"
    )
    assert (
        ct_utils.canonicalize_chat_title("FinNLP@ACL 3", edges=EmojiEdgeFlags())
        == "FinNLP@ACL 3"
    )


def test_build_search_queries_and_two_stage_open_chat_fallback() -> None:
    q_stage1 = ct_utils.build_search_queries_for_chat_name("相亲相爱一家人®")
    assert q_stage1[0] == ("相亲相爱一家人®", False)
    assert ("相亲相爱一家人", False) in q_stage1

    q_stage2 = ct_utils.build_search_queries_for_chat_name(
        "相亲相爱一家人黑", zero_candidates_on_first=True
    )
    assert ("相亲相爱一家人", True) in q_stage2

    q_guarded = ct_utils.build_search_queries_for_chat_name(
        "项目讨论群2", zero_candidates_on_first=True
    )
    assert q_guarded == [("项目讨论群2", False)]

    typed_queries: list[str] = []
    clicked_targets: list[Any] = []
    hdr_entry = wx_ax.SearchEntry(
        element=wx_ax.ScreenTarget(90.0, 110.0, Rect(80.0, 102.0, 90.0, 16.0), "Group Chats"),
        text="Group Chats",
        y=102.0,
        is_header=True,
    )

    def fake_collect_entries(_search_list):
        if typed_queries and typed_queries[-1] == "相亲相爱一家人":
            r = Rect(90.0, 140.0, 150.0, 22.0)
            ed = EmojiEdgeFlags(trail_in_box=True)
            return [
                hdr_entry,
                wx_ax.SearchEntry(
                    element=wx_ax.ScreenTarget(165.0, 151.0, r, "相亲相爱一家人③", emoji_edges=ed),
                    text="相亲相爱一家人③",
                    y=140.0,
                    emoji_edges=ed,
                ),
            ]
        return []

    with (
        patch.object(wx_ax, "_get_running_wechat_pid", return_value=None),
        patch.object(wx_ax, "focus_and_type_search", side_effect=lambda q: typed_queries.append(q)),
        patch.object(
            wx_ax,
            "get_search_list",
            return_value={"window_id": 202, "bounds": Rect(64.0, 52.0, 300.0, 420.0)},
        ),
        patch.object(wx_ax, "_collect_search_entries", side_effect=fake_collect_entries),
        patch.object(wx_ax, "dismiss_search_popup_if_open"),
        patch.object(wx_ax, "click_element_center", side_effect=lambda t: clicked_targets.append(t)),
    ):
        res = wx_ax.open_chat_for_contact("相亲相爱一家人®", force_search=True)

    assert typed_queries == ["相亲相爱一家人®", "相亲相爱一家人"]
    assert len(clicked_targets) == 1
    assert isinstance(res, dict) and res["chat_name"] == "相亲相爱一家人"


def test_open_chat_ambiguous_sibling_emoji_collision_fails_closed() -> None:
    hdr_entry = wx_ax.SearchEntry(
        element=wx_ax.ScreenTarget(90.0, 110.0, Rect(80.0, 102.0, 90.0, 16.0), "Group Chats"),
        text="Group Chats",
        y=102.0,
        is_header=True,
    )
    ed = EmojiEdgeFlags(trail_in_box=True)
    r1 = Rect(90.0, 140.0, 150.0, 22.0)
    r2 = Rect(90.0, 200.0, 150.0, 22.0)
    entries = [
        hdr_entry,
        wx_ax.SearchEntry(
            element=wx_ax.ScreenTarget(165.0, 151.0, r1, "相亲相爱一家人③", emoji_edges=ed),
            text="相亲相爱一家人③",
            y=140.0,
            emoji_edges=ed,
        ),
        wx_ax.SearchEntry(
            element=wx_ax.ScreenTarget(165.0, 211.0, r2, "相亲相爱一家人®", emoji_edges=ed),
            text="相亲相爱一家人®",
            y=200.0,
            emoji_edges=ed,
        ),
    ]
    with (
        patch.object(wx_ax, "_get_running_wechat_pid", return_value=None),
        patch.object(wx_ax, "focus_and_type_search"),
        patch.object(
            wx_ax,
            "get_search_list",
            return_value={"window_id": 202, "bounds": Rect(64.0, 52.0, 300.0, 420.0)},
        ),
        patch.object(wx_ax, "_collect_search_entries", return_value=entries),
        patch.object(wx_ax, "scroll_popup_down"),
        patch.object(wx_ax, "dismiss_search_popup_if_open"),
    ):
        res = wx_ax.open_chat_for_contact("相亲相爱一家人", force_search=True)

    assert isinstance(res, dict)
    assert res["error_code"] == "ambiguous_chat_match"


def test_list_recent_chats_canonicalization_preserves_colliding_siblings() -> None:
    t_rect = Rect(64.0, 60.0, 140.0, 18.0)
    r1 = lrc_utils.SidebarChatRow(
        chat_name="相亲相爱一家人®",
        title_rect=t_rect,
        screen_target=wx_ax.ScreenTarget(
            134.0,
            69.0,
            t_rect,
            "相亲相爱一家人®",
            emoji_edges=EmojiEdgeFlags(trail_in_box=True),
        ),
        raw_ocr_title="相亲相爱一家人®",
        emoji_edges=EmojiEdgeFlags(trail_in_box=True),
        time="12:01",
        preview="hi",
    )
    stem_single = ct_utils.emoji_stem_collision_key(r1.raw_ocr_title, edges=r1.emoji_edges)
    assert stem_single == "相亲相爱一家人"
    assert (
        ct_utils.canonicalize_chat_title(r1.raw_ocr_title, edges=r1.emoji_edges)
        == "相亲相爱一家人"
    )
    r2_key = ct_utils.emoji_stem_collision_key(
        "相亲相爱一家人③", edges=EmojiEdgeFlags(trail_in_box=True)
    )
    assert r2_key == stem_single


def test_get_chat_info_group_name_canonicalizes_drawer_emoji_artifact() -> None:
    img = Image.new("RGB", (300, 560), (30, 30, 30))
    draw = ImageDraw.Draw(img)
    draw.rectangle((158, 222, 174, 238), fill=(242, 188, 42))
    snap = make_snapshot(img, window_id=301, title="")
    drawer_rect = Rect(0.0, 0.0, 300.0, 560.0)
    boxes = [
        _box("Chat Info (6)", Rect(90.0, 16.0, 110.0, 20.0)),
        _box("Group Name", Rect(20.0, 195.0, 95.0, 18.0)),
        _box("相亲相爱一家人⑤", Rect(20.0, 220.0, 156.0, 20.0)),
        _box("Group Notice", Rect(20.0, 255.0, 95.0, 18.0)),
        _box("Not set", Rect(20.0, 278.0, 60.0, 18.0)),
        _box("Remark", Rect(20.0, 310.0, 70.0, 18.0)),
        _box("My Alias in Group", Rect(20.0, 345.0, 125.0, 18.0)),
        _box("Mute Notifications", Rect(20.0, 385.0, 130.0, 18.0)),
        _box("Pin to Top", Rect(20.0, 420.0, 90.0, 18.0)),
        _box("Display Group Member Names", Rect(20.0, 455.0, 185.0, 18.0)),
        _box("Clear Chat History", Rect(80.0, 505.0, 140.0, 20.0)),
    ]
    opened = (snap, drawer_rect, boxes, True)
    with patch.object(gci_utils, "inspect_drawer_toggle_state", return_value=False):
        parsed, _ = gci_utils._collect_group_chat_info(
            pid=999,
            resolved_chat="相亲相爱一家人☺️",
            header_member_count=6,
            baseline_overlays=set(),
            initial_opened=opened,
            pre_pane_x=600.0,
        )
    assert parsed["chat_name"] == "相亲相爱一家人☺️"
    assert parsed["group_name"] == "相亲相爱一家人☺️"


# ---------------------------------------------------------------------------
# Issue #41: Per-chat Search Chat History window titles, dates, tabs & parsers
# ---------------------------------------------------------------------------


def test_per_chat_search_window_title_parsing_and_mutual_exclusion() -> None:
    en_group = 'Chat history of "相亲相爱一家人☺️"(6)'
    en_dm = 'Chat history with "Leo"'
    zh_chat = "“♿FinNLP@ACL♿”的聊天记录"
    zh_tw = "「產品討論群」的聊天記錄"

    assert wx_vis.parse_per_chat_search_window_title(en_group) == ("相亲相爱一家人☺️", 6)
    assert wx_vis.parse_per_chat_search_window_title(en_dm) == ("Leo", None)
    assert wx_vis.parse_per_chat_search_window_title(zh_chat) == ("♿FinNLP@ACL♿", None)
    assert wx_vis.parse_per_chat_search_window_title(zh_tw) == ("產品討論群", None)

    for title in (en_group, en_dm, zh_chat, zh_tw):
        assert wx_vis.is_per_chat_search_window_title(title)
        assert not wx_vis.is_chat_history_window_title(title)
        assert not wx_vis.is_search_msg_window_title(title)
        assert wx_vis.is_excluded_main_window_title(title)

    assert wx_vis.is_chat_history_window_title("Group Chat History")
    assert not wx_vis.is_per_chat_search_window_title("Group Chat History")
    assert wx_vis.is_search_msg_window_title("Search chat history")
    assert not wx_vis.is_per_chat_search_window_title("Search chat history")


def test_chat_history_dates_resolution_and_media_buckets() -> None:
    today = date(2026, 12, 25)  # Friday
    assert ch_dates.parse_iso_date_arg("2026-12-24", "date_from") == date(2026, 12, 24)
    with pytest.raises(ValueError):
        ch_dates.parse_iso_date_arg("2026/12/24", "date_from")
    with pytest.raises(ValueError):
        ch_dates.parse_iso_date_arg("2026-02-29", "date_from")

    assert ch_dates.resolve_wechat_date("14:32", today=today) == date(2026, 12, 25)
    assert ch_dates.resolve_wechat_date("Yesterday 21:31", today=today) == date(2026, 12, 24)
    assert ch_dates.resolve_wechat_date("前天 09:00", today=today) == date(2026, 12, 23)
    assert ch_dates.resolve_wechat_date("Monday 10:15", today=today) == date(2026, 12, 21)
    assert ch_dates.resolve_wechat_date("24/11/13", today=today) == date(2024, 11, 13)
    assert ch_dates.resolve_wechat_date("2025年10月5日", today=today) == date(2025, 10, 5)
    assert ch_dates.resolve_wechat_date("Nov 13, 2024", today=today) == date(2024, 11, 13)
    assert ch_dates.resolve_wechat_date("Sept 8, 2024", today=today) == date(2024, 9, 8)

    jan_today = date(2026, 1, 10)
    assert ch_dates.resolve_wechat_date("12/28", today=jan_today) == date(2025, 12, 28)
    assert ch_dates.resolve_wechat_date("2/29", today=today) == date(2024, 2, 29)

    assert ch_dates.resolve_wechat_date(
        "Yesterday 21:31", today=today, banner_date=date(2026, 12, 20)
    ) == date(2026, 12, 20)

    assert ch_dates.resolve_media_bucket_range("Today", today=today) == (today, today)
    assert ch_dates.resolve_media_bucket_range("This Week", today=today) == (
        date(2026, 12, 21),
        today,
    )
    assert ch_dates.resolve_media_bucket_range("2025-11", today=today) == (
        date(2025, 11, 1),
        date(2025, 11, 30),
    )


def test_locate_per_chat_filter_tab_handles_chevron_and_merged_boxes() -> None:
    img = Image.new("RGB", (562, 640), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    # Include a narrow-x merged box (`x0=12`, `seg_end > x0`) and a mid-x merged box:
    draw.rectangle((14, 104, 52, 118), fill=(210, 210, 210))
    draw.rectangle((72, 104, 118, 118), fill=(210, 210, 210))
    draw.rectangle((200, 104, 244, 118), fill=(210, 210, 210))
    draw.rectangle((268, 104, 366, 118), fill=(210, 210, 210))
    draw.rectangle((390, 104, 452, 118), fill=(210, 210, 210))
    snap = make_snapshot(img, window_id=501, title='Chat history with "Leo"')
    layout = sch_utils.detect_per_chat_history_layout(img)
    tab_boxes = [
        _box("Files Media", Rect(12.0, 102.0, 112.0, 18.0)),
        _box("Music Mini Programs Channels", Rect(198.0, 102.0, 258.0, 18.0)),
        _box("Date＞", Rect(474.0, 102.0, 62.0, 18.0)),
    ]

    pt_files = sch_utils.locate_per_chat_filter_tab(snap, layout, "files", tab_boxes=tab_boxes)
    pt_media = sch_utils.locate_per_chat_filter_tab(snap, layout, "media", tab_boxes=tab_boxes)
    pt_music = sch_utils.locate_per_chat_filter_tab(snap, layout, "music", tab_boxes=tab_boxes)
    pt_mp = sch_utils.locate_per_chat_filter_tab(snap, layout, "mini_programs", tab_boxes=tab_boxes)
    pt_ch = sch_utils.locate_per_chat_filter_tab(snap, layout, "channels", tab_boxes=tab_boxes)
    pt_date = sch_utils.locate_per_chat_filter_tab(snap, layout, "date", tab_boxes=tab_boxes)

    assert pt_files is not None and 14.0 <= pt_files[0] <= 53.0
    assert pt_media is not None and 72.0 <= pt_media[0] <= 119.0
    assert pt_music is not None and 200.0 <= pt_music[0] <= 245.0
    assert pt_mp is not None and 268.0 <= pt_mp[0] <= 366.0
    assert pt_ch is not None and 390.0 <= pt_ch[0] <= 453.0
    assert pt_date is not None and 478.0 <= pt_date[0] <= 502.0


def test_calibrate_calendar_grid_ignores_header_month_number() -> None:
    snap = _make_snap(w=328, h=408, title="", wid=777)
    cols_expected = [61.0 + c * 31.7 for c in range(7)]
    rows_expected = [155.0 + r * 31.7 for r in range(6)]
    boxes = [
        _box("2026", Rect(62.0, 78.0, 48.0, 20.0)),
        _box("12", Rect(195.0, 78.0, 28.0, 20.0)),
        _box("1", Rect(cols_expected[2] - 8.0, rows_expected[0] - 8.0, 16.0, 16.0)),
        _box("24", Rect(cols_expected[4] - 10.0, rows_expected[3] - 8.0, 20.0, 16.0)),
    ]
    fw, cols, rows = sch_utils._calibrate_calendar_grid(snap, boxes, 2026, 12)
    assert fw == 6
    assert abs(cols[4] - cols_expected[4]) <= 1.5
    assert abs(rows[3] - rows_expected[3]) <= 1.5


def test_parse_category_card_rows_files_links_and_cjk_pipe_channels() -> None:
    img = Image.new("RGB", (562, 640), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    draw.rectangle((96, 168, 320, 186), fill=(235, 235, 235))
    draw.rectangle((96, 192, 240, 208), fill=(120, 120, 120))
    list_area = Rect(0.0, 140.0, 562.0, 500.0)

    file_boxes = [
        _box("ACL_Camera_Ready.pdf", Rect(96.0, 168.0, 210.0, 18.0)),
        _box("24/11/13", Rect(470.0, 168.0, 58.0, 16.0)),
        _box("Leo", Rect(96.0, 192.0, 40.0, 16.0)),
        _box("2.5MB", Rect(478.0, 192.0, 48.0, 16.0)),
    ]
    files, is_emp = sch_utils.parse_category_card_rows(
        img, list_area, file_boxes, category="files", chat_label="Leo"
    )
    assert not is_emp
    assert len(files) == 1
    assert files[0]["filename"] == "ACL_Camera_Ready.pdf"
    assert files[0]["sender"] == "Leo"
    assert files[0]["file_size"] == "2.5MB"
    assert files[0]["size_bytes"] == int(2.5 * 1024 * 1024)

    img2 = Image.new("RGB", (562, 640), (25, 25, 25))
    draw2 = ImageDraw.Draw(img2)
    draw2.rectangle((96, 168, 300, 186), fill=(235, 235, 235))
    draw2.rectangle((96, 192, 260, 208), fill=(115, 115, 115))
    draw2.rectangle((96, 252, 250, 268), fill=(115, 115, 115))
    ch_boxes = [
        _box("秋招面试复盘指南", Rect(96.0, 168.0, 180.0, 18.0)),
        _box("11/29", Rect(486.0, 180.0, 42.0, 16.0)),
        _box("汉娜聊留学求职 丨 妈妈", Rect(96.0, 192.0, 165.0, 16.0)),
        _box("11/20", Rect(486.0, 250.0, 42.0, 16.0)),
        _box("新华社 | 爸爸", Rect(96.0, 252.0, 130.0, 16.0)),
    ]
    ch_cards, _ = sch_utils.parse_category_card_rows(
        img2, list_area, ch_boxes, category="channels", chat_label="相亲相爱一家人☺️"
    )
    assert len(ch_cards) == 2
    assert ch_cards[0]["title"] == "秋招面试复盘指南"
    assert ch_cards[0]["source"] == "汉娜聊留学求职"
    assert ch_cards[0]["sender"] == "妈妈"
    assert ch_cards[1]["source"] == "新华社"
    assert ch_cards[1]["sender"] == "爸爸"


def test_parse_media_grid_frame_dark_screenshot_and_video_duration() -> None:
    img = Image.new("RGB", (562, 640), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    list_area = Rect(0.0, 140.0, 562.0, 500.0)
    grid_x0 = 33.5
    usable_w = 562.0 - 67.0
    tile_s = (usable_w - 9.0) / 4.0
    for c_i, fill_rgb in enumerate([(90, 130, 180), (36, 36, 38), (70, 60, 55)]):
        tx0 = int(round(grid_x0 + c_i * (tile_s + 3.0)))
        draw.rectangle(
            (tx0, 186, int(round(tx0 + tile_s)), int(round(186 + tile_s))),
            fill=fill_rgb,
        )

    t2_x0 = grid_x0 + 2 * (tile_s + 3.0)
    ocr_boxes = [
        _box("2026-12", Rect(33.0, 154.0, 68.0, 18.0)),
        _box("0:15", Rect(t2_x0 + tile_s - 38.0, 186.0 + tile_s - 22.0, 32.0, 16.0)),
    ]
    rows, next_bucket, is_emp = sch_utils.parse_media_grid_frame(
        img,
        list_area,
        ocr_boxes,
        today=date(2026, 12, 25),
        active_bucket=("Recent", None),
        at_bottom=True,
    )
    assert not is_emp
    assert next_bucket[0] == "2026-12"
    assert len(rows) == 1
    items = rows[0][1]
    assert len(items) == 3
    assert [it["media_kind"] for it in items] == ["image", "image", "video"]
    assert items[2]["duration"] == "0:15"
    assert items[0]["bucket_date_range"] == ["2026-12-01", "2026-12-25"]


def test_collect_date_timeline_oldest_first_stops_after_eff_to() -> None:
    img = Image.new("RGB", (562, 640), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    for y in (198, 224, 308, 334):
        draw.rectangle((86, y, 280, y + 16), fill=(230, 230, 230))
    snap = make_snapshot(img, window_id=501, title='Chat history of "♿FinNLP@ACL♿"(5)')
    layout = sch_utils.detect_per_chat_history_layout(img)
    boxes = [
        _box("2026-12-23", Rect(23.0, 150.0, 88.0, 18.0)),
        _box("Alice", Rect(86.0, 198.0, 50.0, 16.0)),
        _box("10:15", Rect(486.0, 198.0, 42.0, 16.0)),
        _box("First day message", Rect(86.0, 224.0, 160.0, 16.0)),
        _box("2026-12-25", Rect(23.0, 272.0, 88.0, 18.0)),
        _box("Bob", Rect(86.0, 308.0, 42.0, 16.0)),
        _box("09:00", Rect(486.0, 308.0, 42.0, 16.0)),
        _box("Out of range message", Rect(86.0, 334.0, 175.0, 16.0)),
    ]
    with patch.object(wx_vis, "ocr_region", return_value=boxes):
        items, hit_end = sch_utils._collect_date_timeline_oldest_first(
            pid=999,
            pwid=501,
            initial_snap=snap,
            layout=layout,
            chat_label="♿FinNLP@ACL♿",
            date_from=date(2026, 12, 23),
            eff_to=date(2026, 12, 24),
            today=date(2026, 12, 25),
            needed_count=10,
        )

    assert hit_end is True
    assert len(items) == 1
    assert items[0]["date"] == "2026-12-23"
    assert items[0]["text"] == "First day message"


def test_search_chat_history_fast_path_and_builtin_unsupported_guard() -> None:
    main_img = make_dark_wechat_window(900, 640, header_y=51, composer_y=520)
    snap = make_snapshot(main_img, window_id=100, title="Weixin")
    layout = wx_vis.detect_main_window_layout(main_img)
    fake_fast = {
        "ok": True,
        "chat_name": "File Transfer",
        "category": "all",
        "query": "invoice",
        "date_from": None,
        "date_to": None,
        "order": "newest_first",
        "items": [
            {
                "chat_name": "File Transfer",
                "sender": "ME",
                "time": "12:00",
                "date": "2026-12-25",
                "text": "invoice #1",
            }
        ],
        "returned_count": 1,
        "offset": 0,
        "limit": 20,
        "has_more": False,
        "next_offset": None,
    }
    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(
            wx_vis,
            "find_main_wechat_window",
            return_value={"window_id": 100, "bounds": snap.bounds, "title": "Weixin"},
        ),
        patch.object(sch_utils, "_find_existing_per_chat_window", return_value=None),
        patch.object(
            sch_utils, "_try_zero_switch_global_keyword_fast_path", return_value=fake_fast
        ) as fast_mock,
    ):
        out = mcp_server.search_chat_history(chat_name="File Transfer", query="invoice")
    assert out["ok"] is True
    assert out["returned_count"] == 1
    fast_mock.assert_called_once()

    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(
            wx_vis,
            "find_main_wechat_window",
            return_value={"window_id": 100, "bounds": snap.bounds, "title": "Weixin"},
        ),
        patch.object(sch_utils, "_find_existing_per_chat_window", return_value=None),
        patch.object(
            wx_ax,
            "get_or_capture_main_window",
            return_value=({"window_id": 100, "bounds": snap.bounds, "title": "Weixin"}, snap, layout),
        ),
        patch.object(
            sch_utils,
            "_detect_nav_rail_icon_slots",
            return_value=[(30.0, 90.0, True), (30.0, 140.0, False)],
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "File Transfer")),
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[]),
    ):
        err_out = mcp_server.search_chat_history(chat_name="File Transfer", category="files")
    assert err_out["ok"] is False
    assert err_out["error_code"] == "history_window_unsupported"

    bad_out = mcp_server.search_chat_history(
        chat_name="Leo", date_from="2026-12-25", date_to="2026-12-20"
    )
    assert bad_out["ok"] is False
    assert bad_out["error_code"] == "invalid_argument"


# ---------------------------------------------------------------------------
# Round 1 Dual-Review Regressions
# ---------------------------------------------------------------------------


def test_round1_glued_tabs_and_strict_chip_alias_matching() -> None:
    img = Image.new("RGB", (560, 720), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    # Links [149..182], Music [208..246], Mini Programs [272..366]
    draw.rectangle((149, 104, 182, 118), fill=(215, 215, 215))
    draw.rectangle((208, 104, 246, 118), fill=(215, 215, 215))
    draw.rectangle((272, 104, 366, 118), fill=(215, 215, 215))
    snap = make_snapshot(img, window_id=501, title='Chat history with "Leo"')
    layout = sch_utils.detect_per_chat_history_layout(img)

    # Case A: `'LinksMusic'` glued without space
    tb_lm = [_box("LinksMusic", Rect(148.0, 102.0, 100.0, 18.0))]
    pt_links = sch_utils.locate_per_chat_filter_tab(snap, layout, "links", tab_boxes=tb_lm)
    pt_music = sch_utils.locate_per_chat_filter_tab(snap, layout, "music", tab_boxes=tb_lm)
    assert pt_links is not None and 149.0 <= pt_links[0] <= 183.0
    assert pt_music is not None and 207.0 <= pt_music[0] <= 247.0

    # Case B: `'MusicMini Programs'` glued without space
    tb_mm = [_box("MusicMini Programs", Rect(206.0, 102.0, 162.0, 18.0))]
    pt_m2 = sch_utils.locate_per_chat_filter_tab(snap, layout, "music", tab_boxes=tb_mm)
    pt_mp = sch_utils.locate_per_chat_filter_tab(snap, layout, "mini_programs", tab_boxes=tb_mm)
    assert pt_m2 is not None and 207.0 <= pt_m2[0] <= 247.0
    assert pt_mp is not None and 271.0 <= pt_mp[0] <= 367.0

    # `_detect_search_bar_chip_right` MUST reject `[Media ×]` when checking `'files'`/`'links'`/`'music'`:
    with patch.object(
        wx_vis, "ocr_region", return_value=[_box("品 Media ×", Rect(56.0, 62.0, 66.0, 18.0))]
    ):
        assert sch_utils._detect_search_bar_chip_right(snap, layout, "media") == 122.0
        for other_key in ("files", "links", "music", "mini_programs", "channels", "date"):
            assert sch_utils._detect_search_bar_chip_right(snap, layout, other_key) is None


def test_round1_green_highlight_past_right_col_and_bottom_file_clip() -> None:
    img = Image.new("RGB", (560, 720), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    # Long filename `Quarterly_Financial_Report_2026.` [96..446] + `#07C160` green `pdf` [451..478]:
    draw.rectangle((96, 168, 446, 186), fill=(235, 235, 235))
    draw.rectangle((451, 168, 478, 186), fill=(7, 193, 96))
    draw.rectangle((96, 192, 138, 208), fill=(120, 120, 120))
    list_area = Rect(0.0, 140.0, 560.0, 500.0)

    # Include a bottom-clipped 2nd file timestamp at `y=608` (`640 - 608 = 32 < 42pt`):
    boxes = [
        _box("Quarterly_Financial_Report_2026.", Rect(96.0, 168.0, 350.0, 18.0)),
        _box("pdf", Rect(451.0, 168.0, 27.0, 18.0)),
        _box("Yesterday", Rect(492.0, 168.0, 54.0, 16.0)),
        _box("Leo", Rect(96.0, 192.0, 42.0, 16.0)),
        _box("1.8MB", Rect(496.0, 192.0, 48.0, 16.0)),
        _box("Partial_Clipped.pdf", Rect(96.0, 608.0, 180.0, 18.0)),
        _box("24/11/10", Rect(492.0, 608.0, 54.0, 16.0)),
    ]
    cards, _ = sch_utils.parse_category_card_rows(
        img, list_area, boxes, category="files", chat_label="Leo", at_top=True, at_bottom=False
    )
    assert len(cards) == 1
    assert cards[0]["filename"] == "Quarterly_Financial_Report_2026. pdf" or (
        cards[0]["filename"].replace(" ", "") == "Quarterly_Financial_Report_2026.pdf"
    )
    assert cards[0]["sender"] == "Leo"
    assert cards[0]["file_size"] == "1.8MB"


def test_round1_no_double_stem_truncation_and_forward_picker_emoji_edges() -> None:
    in_trail = EmojiEdgeFlags(trail_in_box=True)
    in_both = EmojiEdgeFlags(lead_in_box=True, trail_in_box=True)

    # Numbered group + emoji artifact `'2026春招内推群1®'` must NEVER collapse to `'2026春招内推群'`:
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "2026春招内推群1®", "2026春招内推群1", cand_edges=in_trail
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "2026春招内推群1®", "2026春招内推群", cand_edges=in_trail
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "相亲相爱一家人®", "相亲相爱一家", cand_edges=in_trail
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "相亲相爱一家", "相亲相爱一家人®", cand_edges=in_trail
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "相亲相爱一家", "相亲相爱一家人☺️", cand_edges=EmojiEdgeFlags(trail_outside=True)
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "相亲相爱一家③", "相亲相爱一家人☺️", cand_edges=in_trail
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "& 相亲相爱一家人", "亲相爱一家人", cand_edges=EmojiEdgeFlags(lead_in_box=True)
    )
    assert (
        ct_utils.canonicalize_chat_title(
            "& A Team Project", edges=EmojiEdgeFlags(lead_in_box=True)
        )
        == "A Team Project"
    )
    assert ct_utils.emoji_stem_collision_key("3 FinNLP@ACL&", edges=in_both) == ct_utils.emoji_stem_collision_key(
        "& FinNLP@ACL&", edges=in_both
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "测试交流群 1", "测试交流群", cand_edges=in_trail
    )

    # `SessionPickerWindow` `PickerLeftRow` with `emoji_edges` matches canonicalized stems:
    row_finnlp = fmbc_utils.PickerLeftRow(
        title="3 FinNLP@ACL&",
        rect=Rect(80.0, 140.0, 150.0, 20.0),
        section="Group Chats",
        checkbox_checked=False,
        emoji_edges=in_both,
    )
    row_fam = fmbc_utils.PickerLeftRow(
        title="相亲相爱一家人③",
        rect=Rect(80.0, 196.0, 150.0, 20.0),
        section="Group Chats",
        checkbox_checked=False,
        emoji_edges=in_trail,
    )
    assert fmbc_utils._row_exact_match_tier(row_finnlp, "FinNLP@ACL") >= 1
    assert fmbc_utils._row_exact_match_tier(row_fam, "相亲相爱一家人") >= 1


def test_round1_date_timeline_empty_text_alignment_and_media_bottom_header() -> None:
    # 1. `parse_media_grid_frame` must NOT overwrite `next_bucket` with an uncommitted bottom header:
    img = Image.new("RGB", (562, 640), (25, 25, 25))
    draw = ImageDraw.Draw(img)
    list_area = Rect(0.0, 140.0, 562.0, 500.0)
    tile_s = (562.0 - 67.0 - 9.0) / 4.0
    draw.rectangle((34, 186, int(round(34 + tile_s)), int(round(186 + tile_s))), fill=(90, 130, 180))
    ocr_boxes = [
        _box("2026-12", Rect(33.0, 154.0, 68.0, 18.0)),
        _box("2025-11", Rect(33.0, 610.0, 68.0, 18.0)),
    ]
    rows, next_bucket, _ = sch_utils.parse_media_grid_frame(
        img,
        list_area,
        ocr_boxes,
        today=date(2026, 12, 25),
        active_bucket=("Recent", None),
        at_bottom=False,
    )
    assert len(rows) == 1
    assert next_bucket[0] == "2026-12"

    # 2. `_find_existing_per_chat_window` with `target_chat=None` must return `None` (no wildcard!):
    with patch.object(
        wx_vis,
        "list_wechat_windows",
        return_value=[
            {"window_id": 100, "title": "Weixin", "bounds": Rect(0, 0, 900, 640)},
            {"window_id": 502, "title": 'Chat history with "OtherPerson"', "bounds": Rect(50, 50, 560, 720)},
        ],
    ):
        assert sch_utils._find_existing_per_chat_window(999, 100, None) is None
        matched = sch_utils._find_existing_per_chat_window(999, 100, "OtherPerson")
        assert matched is not None and matched[1] == "OtherPerson"

    # 3. Date-timeline intrinsic `forwarded_title` date binding survives empty-text internal drops:
    from wechat_mcp.forwarded_messages_utils import ForwardedSubMessage, merge_newer_forwarded_messages

    f1 = [
        ForwardedSubMessage(sender="Alice", time="10:00", text="hello", forwarded_title="2026-12-23"),
        ForwardedSubMessage(sender="Bob", time="10:05", text="", forwarded_title="2026-12-23"),
        ForwardedSubMessage(sender="Carol", time="09:00", text="next day", forwarded_title="2026-12-24"),
    ]
    f2 = [
        ForwardedSubMessage(sender="Alice", time="10:00", text="hello", forwarded_title="2026-12-23"),
        ForwardedSubMessage(sender="Carol", time="09:00", text="next day", forwarded_title="2026-12-24"),
        ForwardedSubMessage(sender="Dave", time="11:00", text="day 25", forwarded_title="2026-12-25"),
    ]
    merged, _ = merge_newer_forwarded_messages(f1, f2)
    by_sender = {m.sender: m.forwarded_title for m in merged}
    assert by_sender["Alice"] == "2026-12-23"
    assert by_sender["Carol"] == "2026-12-24"
    assert by_sender["Dave"] == "2026-12-25"


def _paint_header_history_bubble_and_chevron(
    draw: ImageDraw.ImageDraw,
    bubble_x0: int,
    cy: int,
    color: tuple[int, int, int],
) -> None:
    """Paint a synthetic `18x16` speech bubble `[💬...]` + `7pt` gap + `6x4` `⌄` chevron."""
    bx1 = bubble_x0 + 17
    by0, by1 = cy - 8, cy + 7
    draw.rectangle((bubble_x0, by0, bx1, by1), outline=color, width=2)
    for dx in (bubble_x0 + 4, bubble_x0 + 8, bubble_x0 + 12):
        draw.rectangle((dx, cy - 1, dx + 1, cy), fill=color)
    cx0 = bx1 + 8
    draw.rectangle((cx0, cy - 1, cx0 + 5, cy + 2), fill=color)


def test_detect_chat_header_history_button_and_file_transfer_direct_open() -> None:
    for dark in (True, False):
        bg = (30, 30, 31) if dark else (245, 245, 245)
        fg = (190, 190, 194) if dark else (85, 85, 90)

        # 1. Drawerless built-in header (`File Transfer`): `[💬...] ⌄` alone at right edge
        ft_img = Image.new("RGB", (1080, 120), bg)
        d_ft = ImageDraw.Draw(ft_img)
        hdr = Rect(300.0, 0.0, 780.0, 52.0)
        _paint_header_history_bubble_and_chevron(d_ft, 1080 - 65, 26, fg)

        pt_ft = wx_ax.detect_chat_header_history_button(ft_img, hdr)
        assert pt_ft is not None
        assert abs(pt_ft[0] - (1080 - 56.5)) <= 1.5
        assert abs(pt_ft[1] - 25.5) <= 1.5
        # `detect_chat_header_more_button` must NOT mistake either `[💬...]`, `⌄`, or a
        # tighter-margin / `gap=5` merged `[💬...] ⌄` cluster for `...`:
        assert wx_ax.detect_chat_header_more_button(ft_img, hdr) is None
        ft_tight = Image.new("RGB", (1080, 120), bg)
        d_tight = ImageDraw.Draw(ft_tight)
        d_tight.rectangle((1080 - 58, 18, 1080 - 41, 33), outline=fg, width=2)
        d_tight.rectangle((1080 - 35, 25, 1080 - 30, 28), fill=fg)  # gap=5 -> merged in more_button
        assert wx_ax.detect_chat_header_history_button(ft_tight, hdr) is not None
        assert wx_ax.detect_chat_header_more_button(ft_tight, hdr) is None

        # Adjacent title glyph + hyphen far (`80pt`) to the left of `...` must NOT spoof `[💬...] ⌄`:
        txt_only = Image.new("RGB", (540, 120), bg)
        d_txt = ImageDraw.Draw(txt_only)
        hdr_narrow = Rect(300.0, 0.0, 240.0, 52.0)
        d_txt.rectangle((395, 19, 408, 33), fill=fg)  # preceding word glyph `3pt` before tail glyph
        _paint_header_history_bubble_and_chevron(d_txt, 412, 26, fg)
        for dx in (540 - 36, 540 - 30, 540 - 24):
            d_txt.rectangle((dx, 25, dx + 3, 28), fill=fg)
        assert wx_ax.detect_chat_header_history_button(txt_only, hdr_narrow) is None

        # 2. Normal 3-slot contact/group header: `[💬...] ⌄` + call icon + `...`
        grp_img = Image.new("RGB", (1080, 120), bg)
        d_grp = ImageDraw.Draw(grp_img)
        _paint_header_history_bubble_and_chevron(d_grp, 1080 - 129, 26, fg)
        d_grp.rectangle((1080 - 79, 18, 1080 - 62, 33), outline=fg, width=2)
        for dx in (1080 - 42, 1080 - 36, 1080 - 30):
            d_grp.rectangle((dx, 25, dx + 3, 28), fill=fg)

        pt_grp = wx_ax.detect_chat_header_history_button(grp_img, hdr)
        assert pt_grp is not None
        assert abs(pt_grp[0] - (1080 - 120.5)) <= 1.5
        more_grp = wx_ax.detect_chat_header_more_button(grp_img, hdr)
        assert more_grp is not None
        assert abs(more_grp[0] - (1080 - 34.5)) <= 3.0

    # 3. End-to-end `_open_per_chat_history_window_from_open_chat` on `"File Transfer"`
    # clicks `[💬...]` directly and opens `'Chat history with "File Transfer"'` without opening drawer:
    ft_win_img = make_dark_wechat_window(1080, 720, header_y=51, composer_y=560)
    _paint_header_history_bubble_and_chevron(ImageDraw.Draw(ft_win_img), 1080 - 65, 26, (190, 190, 194))
    ft_snap = make_snapshot(ft_win_img, window_id=100, title="Weixin")
    ft_layout = wx_vis.detect_main_window_layout(ft_win_img)
    p_img = Image.new("RGB", (560, 720), (25, 25, 25))
    p_snap = make_snapshot(p_img, window_id=915, title='Chat history with "File Transfer"')
    p_win_dict = {
        "window_id": 915,
        "title": 'Chat history with "File Transfer"',
        "bounds": Rect(200.0, 120.0, 560.0, 720.0),
    }
    clicked_pts: list[tuple[float, float]] = []
    win_seq = [
        [{"window_id": 100, "title": "Weixin", "bounds": ft_snap.bounds}],
        [{"window_id": 100, "title": "Weixin", "bounds": ft_snap.bounds}],
        [{"window_id": 100, "title": "Weixin", "bounds": ft_snap.bounds}, p_win_dict],
        [{"window_id": 100, "title": "Weixin", "bounds": ft_snap.bounds}, p_win_dict],
    ]
    with (
        patch.object(
            wx_ax,
            "get_or_capture_main_window",
            return_value=({"window_id": 100, "bounds": ft_snap.bounds, "title": "Weixin"}, ft_snap, ft_layout),
        ),
        patch.object(
            wx_ax, "extract_chat_title_and_count_from_header", return_value=("File Transfer", None)
        ),
        patch.object(wx_vis, "list_wechat_windows", side_effect=win_seq),
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[]),
        patch.object(wx_ax, "click_screen_point", side_effect=lambda x, y: clicked_pts.append((x, y))),
        patch.object(wx_vis, "capture_window", return_value=p_snap),
        patch.object(sch_utils, "_capture_open_drawer") as drawer_mock,
    ):
        pwin, _psnap, owned, cname = sch_utils._open_per_chat_history_window_from_open_chat(
            999, 100, "File Transfer"
        )

    assert pwin["window_id"] == 915
    assert owned is True
    assert cname == "File Transfer"
    assert len(clicked_pts) == 1
    assert abs(clicked_pts[0][0] - (1080 - 56.5)) <= 1.5
    drawer_mock.assert_not_called()


# ---------------------------------------------------------------------------
# Issue #45: Stage Manager tiny/off-screen per-chat history window recovery
# ---------------------------------------------------------------------------


def test_issue45_list_wechat_windows_and_geometry_usability() -> None:
    raw_wins = [
        {
            "window_id": 100,
            "title": "Weixin",
            "layer": 0,
            "sharing_state": 1,
            "bounds": Rect(0.0, 0.0, 1080.0, 720.0),
        },
        {
            "window_id": 901,
            "title": 'Chat history of "598-FinalProj"(3)',
            "layer": 0,
            "sharing_state": 1,
            "bounds": Rect(-266.0, 856.0, 69.0, 119.0),
        },
        {
            "window_id": 902,
            "title": '“相亲相爱一家人☺️”的聊天记录',
            "layer": 0,
            "sharing_state": 1,
            "bounds": Rect(18.0, 640.0, 62.0, 99.0),
        },
        {
            "window_id": 903,
            "title": "WeChat (Window)",
            "layer": 0,
            "sharing_state": 1,
            "bounds": Rect(-266.0, 700.0, 69.0, 119.0),
        },
        {
            "window_id": 904,
            "title": "",
            "layer": 0,
            "sharing_state": 1,
            "bounds": Rect(10.0, 10.0, 69.0, 119.0),
        },
        {
            "window_id": 905,
            "title": 'Chat history with "TinyNoise"',
            "layer": 0,
            "sharing_state": 1,
            "bounds": Rect(10.0, 10.0, 20.0, 20.0),
        },
    ]
    with patch.object(wx_vis, "_iter_visible_wechat_cgwindows", return_value=iter(raw_wins)):
        listed = wx_vis.list_wechat_windows(999)

    assert [w["window_id"] for w in listed] == [100, 901, 902]
    assert set(listed[1].keys()) == {"window_id", "title", "bounds"}

    d_main = Rect(0.0, 0.0, 1920.0, 1080.0)
    d_left = Rect(-1440.0, 0.0, 1440.0, 900.0)
    d_720p = Rect(0.0, 0.0, 1280.0, 720.0)

    # Reject Stage Manager thumbnail, unplugged-monitor off-screen, and top-clipped chrome:
    assert not wx_vis.is_window_geometry_usable(Rect(-266.0, 856.0, 69.0, 119.0), [d_main])
    assert not wx_vis.is_window_geometry_usable(Rect(-520.0, 200.0, 560.0, 720.0), [d_main])
    assert not wx_vis.is_window_geometry_usable(Rect(200.0, -130.0, 560.0, 720.0), [d_main])

    # Accept valid secondary negative-X display and 720p compact display with slight bottom overhang:
    assert wx_vis.is_window_geometry_usable(Rect(-1000.0, 80.0, 560.0, 720.0), [d_left, d_main])
    assert wx_vis.is_window_geometry_usable(Rect(100.0, 60.0, 560.0, 720.0), [d_720p])

    dest = wx_vis.compute_target_window_origin(
        (560.0, 720.0), Rect(-1200.0, 40.0, 960.0, 700.0), [d_left, d_main]
    )
    assert dest is not None
    assert d_left.x + 16.0 <= dest[0] <= d_left.right - 16.0 - 560.0
    assert dest[1] >= d_left.y + 44.0


def test_issue45_ax_window_binding_and_fake_safety() -> None:
    from unittest.mock import MagicMock

    class _FakeAX:
        def __init__(self, title: str, pos: tuple[float, float], sz: tuple[float, float]) -> None:
            self.title = title
            self.pos = pos
            self.sz = sz

    for fake_val in (None, {}, MagicMock(), _FakeAX("Weixin", (0, 0), (800, 600)), 42, "win"):
        assert wx_ax.get_ax_window_id(fake_val) is None

    w_main = _FakeAX("Weixin", (0.0, 0.0), (1080.0, 720.0))
    w_hist = _FakeAX('Chat history of "GroupA"(5)', (679.0, 179.0), (560.0, 720.0))
    w_other = _FakeAX('Chat history of "GroupB"(8)', (200.0, 120.0), (560.0, 720.0))

    def _fake_ax_get(el: Any, attr: str) -> Any:
        if attr == "AXWindows":
            return [w_main, w_other, w_hist]
        if isinstance(el, _FakeAX):
            if attr == "AXTitle":
                return el.title
            if attr == "AXPosition":
                return el.pos
            if attr == "AXSize":
                return el.sz
        return None

    with (
        patch.object(wx_ax, "AXUIElementCreateApplication", return_value="app"),
        patch.object(wx_ax, "ax_get", side_effect=_fake_ax_get),
        patch.object(wx_ax, "axvalue_to_point", side_effect=lambda v: v),
        patch.object(wx_ax, "axvalue_to_size", side_effect=lambda v: v),
    ):
        # Tier 2 unique title fallback succeeds even when CG thumbnail is 69x119 @ (-266, 856):
        found_t2 = wx_ax.find_ax_window_by_id(
            999,
            915,
            expected_title='Chat history of "GroupA"(5)',
            expected_bounds=Rect(-266.0, 856.0, 69.0, 119.0),
        )
        assert found_t2 is w_hist

        # exclude_main=False finds main Weixin window:
        found_main = wx_ax.find_ax_window_by_id(
            999, 100, expected_title="Weixin", exclude_main=False
        )
        assert found_main is w_main

        # Tier 1 exact `_AXUIElementGetWindow` binding overrides title ambiguity:
        with patch.object(
            wx_ax,
            "get_ax_window_id",
            side_effect=lambda el: 915 if el is w_other else (100 if el is w_main else 916),
        ):
            assert wx_ax.find_ax_window_by_id(999, 915) is w_other


def test_issue45_stage1_and_stage2_recovery_and_no_drawer_fallback() -> None:
    from contextlib import ExitStack, contextmanager
    from wechat_mcp.wechat_errors import WeChatOperationError

    d_left = Rect(-1440.0, 0.0, 1440.0, 900.0)
    d_main = Rect(0.0, 0.0, 1920.0, 1080.0)

    # 1. `window_sharing_disabled` on healthy geometry must propagate immediately (no Stage 1/2):
    healthy_win = {
        "window_id": 910,
        "title": 'Chat history of "Proj"(3)',
        "bounds": Rect(200.0, 120.0, 560.0, 720.0),
    }
    with (
        patch.object(wx_vis, "get_active_display_bounds", return_value=[d_main]),
        patch.object(
            wx_vis,
            "capture_window",
            side_effect=WeChatOperationError("window_sharing_disabled", "sharing=0"),
        ),
        patch.object(wx_ax, "find_ax_window_by_id") as ax_find_mock,
    ):
        with pytest.raises(WeChatOperationError) as exc_info:
            wx_ax.ensure_window_capturable(999, healthy_win, anchor_bounds=Rect(100, 100, 900, 700))
        assert exc_info.value.error_code == "window_sharing_disabled"
        ax_find_mock.assert_not_called()

    # 2. Direct `[💬...]` click opens `69x119 @ (-266, 856)` window -> caught on 1st poll
    # (0 drawer fallback!) and recovered in Stage 1 without foreground lease:
    main_img = make_dark_wechat_window(1080, 720, header_y=51, composer_y=560)
    _paint_header_history_bubble_and_chevron(
        ImageDraw.Draw(main_img), 1080 - 65, 26, (190, 190, 194)
    )
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin", x=400.0, y=100.0)
    main_lay = wx_vis.detect_main_window_layout(main_img)

    tiny_win = {
        "window_id": 920,
        "title": 'Chat history of "598-FinalProj"(3)',
        "bounds": Rect(-266.0, 856.0, 69.0, 119.0),
    }
    mid_anim_win = {
        "window_id": 920,
        "title": 'Chat history of "598-FinalProj"(3)',
        "bounds": Rect(660.0, 140.0, 445.0, 520.0),
    }
    expanded_win = {
        "window_id": 920,
        "title": 'Chat history of "598-FinalProj"(3)',
        "bounds": Rect(660.0, 140.0, 560.0, 720.0),
    }
    expanded_snap = make_snapshot(
        Image.new("RGB", (560, 720), (25, 25, 25)),
        window_id=920,
        title=expanded_win["title"],
        x=660.0,
        y=140.0,
    )
    anim_polls = [0]
    state_expanded = [False]
    moved_coords: list[tuple[float, float]] = []

    def _dynamic_list_wins(_pid: int) -> list[dict[str, Any]]:
        main_d = {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds}
        if not clicked_header:
            return [main_d]
        if not state_expanded[0]:
            return [main_d, tiny_win]
        anim_polls[0] += 1
        # Simulate Stage Manager zoom-in passing through 445x520 before reaching 560x720:
        return [main_d, mid_anim_win if anim_polls[0] == 1 else expanded_win]

    clicked_header: list[tuple[float, float]] = []
    fake_ax_win = object()

    with (
        patch.object(
            wx_ax,
            "get_or_capture_main_window",
            return_value=({"window_id": 100, "bounds": main_snap.bounds, "title": "Weixin"}, main_snap, main_lay),
        ),
        patch.object(
            wx_ax,
            "extract_chat_title_and_count_from_header",
            return_value=("598-FinalProj", 3),
        ),
        patch.object(wx_vis, "list_wechat_windows", side_effect=_dynamic_list_wins),
        patch.object(wx_vis, "get_active_display_bounds", return_value=[d_left, d_main]),
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[]),
        patch.object(wx_ax, "click_screen_point", side_effect=lambda x, y: clicked_header.append((x, y))),
        patch.object(wx_ax, "find_ax_window_by_id", return_value=fake_ax_win),
        patch.object(
            wx_ax,
            "ax_get",
            side_effect=lambda _el, attr: (-900.0, 200.0) if attr == "AXPosition" else ((560.0, 720.0) if attr == "AXSize" else False),
        ),
        patch.object(wx_ax, "axvalue_to_point", side_effect=lambda v: v),
        patch.object(wx_ax, "axvalue_to_size", side_effect=lambda v: v),
        patch.object(
            wx_ax,
            "ax_set_window_position",
            side_effect=lambda _el, x, y: (moved_coords.append((x, y)) or True),
        ),
        patch.object(
            wx_ax,
            "AXUIElementPerformAction",
            side_effect=lambda _el, act: (state_expanded.__setitem__(0, True) if act == "AXRaise" else 0),
        ),
        patch.object(wx_vis, "capture_window", return_value=expanded_snap),
        patch.object(sch_utils, "_capture_open_drawer") as drawer_mock,
        patch.object(wx_ax, "require_foreground_session") as fg_mock,
    ):
        s_state = sch_utils._PerChatSessionState()
        pwin, psnap, owned, cname = sch_utils._open_per_chat_history_window_from_open_chat(
            999,
            100,
            "598-FinalProj",
            main_bounds=main_snap.bounds,
            session_state=s_state,
        )

    assert pwin["bounds"] == expanded_win["bounds"]
    assert psnap.image_1x.size == (560, 720)
    assert owned is True
    assert cname == "598-FinalProj"
    assert s_state.recovery.stage_reached == "stage1"
    assert s_state.recovery.used_foreground_lease is False
    assert s_state.recovery.moved_position is True
    assert moved_coords and moved_coords[0][0] >= d_main.x + 16.0
    drawer_mock.assert_not_called()
    fg_mock.assert_not_called()

    # 3. Stage 1 stays shelved (`62x99`) -> Stage 2 enters `session_stack` foreground lease,
    # promotes `pwid`, and holds the lease until `session_stack.close()`:
    events: list[str] = []
    stage2_expanded = [False]

    @contextmanager
    def _fake_fg_lease(*_args: Any, **_kwargs: Any) -> Any:
        events.append("enter_fg_lease")
        try:
            yield
        finally:
            events.append("exit_fg_lease")

    with (
        patch.object(wx_vis, "get_active_display_bounds", return_value=[d_main]),
        patch.object(
            wx_vis,
            "list_wechat_windows",
            side_effect=lambda _pid: [expanded_win if stage2_expanded[0] else tiny_win],
        ),
        patch.object(wx_ax, "find_ax_window_by_id", return_value=fake_ax_win),
        patch.object(
            wx_ax,
            "ax_get",
            side_effect=lambda _el, attr: (660.0, 140.0) if attr == "AXPosition" else ((560.0, 720.0) if attr == "AXSize" else False),
        ),
        patch.object(wx_ax, "axvalue_to_point", side_effect=lambda v: v),
        patch.object(wx_ax, "axvalue_to_size", side_effect=lambda v: v),
        patch.object(wx_ax, "AXUIElementPerformAction", return_value=0),
        patch.object(wx_ax, "AXUIElementSetAttributeValue", return_value=0),
        patch.object(wx_ax, "require_foreground_session", side_effect=_fake_fg_lease),
        patch.object(wx_ax, "is_in_foreground_lease", return_value=False),
        patch.object(
            wx_ax,
            "focus_frontmost_window",
            side_effect=lambda _pid, _wid: (events.append("focus_pwid"), stage2_expanded.__setitem__(0, True), True)[-1],
        ),
        patch.object(wx_vis, "capture_window", return_value=expanded_snap),
    ):
        stack = ExitStack()
        norm2 = wx_ax.ensure_window_capturable(
            999,
            tiny_win,
            anchor_bounds=main_snap.bounds,
            session_stack=stack,
        )
        assert norm2.state.stage_reached == "stage2"
        assert norm2.state.used_foreground_lease is True
        assert events == ["enter_fg_lease", "focus_pwid"]
        events.append("close_pwid_before_lease_exit")
        stack.close()
        assert events == [
            "enter_fg_lease",
            "focus_pwid",
            "close_pwid_before_lease_exit",
            "exit_fg_lease",
        ]


def test_issue45_failure_cleanup_no_leak_and_reused_restore() -> None:
    d_left = Rect(-1440.0, 0.0, 1440.0, 900.0)
    d_main = Rect(0.0, 0.0, 1920.0, 1080.0)
    main_img = make_dark_wechat_window(1080, 720, header_y=51, composer_y=560)
    _paint_header_history_bubble_and_chevron(
        ImageDraw.Draw(main_img), 1080 - 65, 26, (190, 190, 194)
    )
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin", x=300.0, y=100.0)
    main_lay = wx_vis.detect_main_window_layout(main_img)

    # 1. When a newly opened `69x119` window stays collapsed through Stage 1 & 2:
    #    - `AXCloseButton` closes it (no traffic-light click on `69x119` thumbnail!)
    #    - Redacted warning logs `tag=per_chat_target` and `tag=per_chat_other` without leaking `"PrivateChatXYZ"`!
    stuck_tiny = {
        "window_id": 930,
        "title": 'Chat history of "TargetGrp"(4)',
        "bounds": Rect(-266.0, 856.0, 69.0, 119.0),
    }
    other_hist = {
        "window_id": 931,
        "title": 'Chat history of "PrivateChatXYZ"(9)',
        "bounds": Rect(100.0, 100.0, 560.0, 720.0),
    }
    opened_flag = [False]
    closed_via_ax: list[str] = []
    traffic_clicks: list[tuple[float, float]] = []
    warn_msgs: list[str] = []

    def _list_stuck(_pid: int) -> list[dict[str, Any]]:
        base = [{"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds}, other_hist]
        if opened_flag[0] and not closed_via_ax:
            base.append(stuck_tiny)
        return base

    fake_close_btn = "ax_close_btn"
    fake_ax_stuck = "ax_stuck_win"

    with (
        patch.object(
            wx_ax,
            "get_or_capture_main_window",
            return_value=({"window_id": 100, "bounds": main_snap.bounds, "title": "Weixin"}, main_snap, main_lay),
        ),
        patch.object(wx_ax, "extract_chat_title_and_count_from_header", return_value=("TargetGrp", 4)),
        patch.object(wx_vis, "list_wechat_windows", side_effect=_list_stuck),
        patch.object(wx_vis, "get_active_display_bounds", return_value=[d_main]),
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[]),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda x, y: (
                opened_flag.__setitem__(0, True) if not opened_flag[0] else traffic_clicks.append((x, y))
            ),
        ),
        patch.object(wx_ax, "find_ax_window_by_id", return_value=fake_ax_stuck),
        patch.object(
            wx_ax,
            "ax_get",
            side_effect=lambda _el, attr: fake_close_btn if attr == "AXCloseButton" else None,
        ),
        patch.object(
            sch_utils,
            "AXUIElementPerformAction",
            side_effect=lambda el, act: (closed_via_ax.append(f"{el}:{act}") or 0),
        ),
        patch.object(wx_ax, "AXUIElementPerformAction", return_value=0),
        patch.object(wx_ax, "AXUIElementSetAttributeValue", return_value=0),
        patch.object(wx_ax, "poll_until", side_effect=lambda fn, **_kw: fn()),
        patch.object(
            sch_utils.logger,
            "warning",
            side_effect=lambda msg, *args: warn_msgs.append(msg % args if args else str(msg)),
        ),
    ):
        with pytest.raises(sch_utils.SearchChatHistoryError) as err_info:
            sch_utils._open_per_chat_history_window_from_open_chat(
                999, 100, "TargetGrp", main_bounds=main_snap.bounds
            )

    assert err_info.value.error_code == "history_window_unavailable"
    assert closed_via_ax == ["ax_close_btn:AXPress"]
    assert traffic_clicks == []
    assert len(warn_msgs) == 1
    assert "tag=per_chat_target" in warn_msgs[0]
    assert "tag=per_chat_other" in warn_msgs[0]
    assert "PrivateChatXYZ" not in warn_msgs[0]

    # 2. Full `search_chat_history_workflow` reusing a pre-existing `69x119` window from `d_left`
    # while `main_wid` gets shelved to `115x147` (`AppWindowGroupingBehavior=0`):
    #    - Does NOT close the user's pre-existing `pwid`
    #    - Restores `orig_pos=(-1000, 80)` on `d_left`
    #    - Restores `main_wid` via `AXRaise`
    reused_tiny = {
        "window_id": 940,
        "title": 'Chat history of "ReusedGrp"(6)',
        "bounds": Rect(-266.0, 856.0, 69.0, 119.0),
    }
    reused_exp = {
        "window_id": 940,
        "title": 'Chat history of "ReusedGrp"(6)',
        "bounds": Rect(500.0, 140.0, 560.0, 720.0),
    }
    reused_snap = make_snapshot(
        Image.new("RGB", (560, 720), (25, 25, 25)),
        window_id=940,
        title=reused_exp["title"],
        x=500.0,
        y=140.0,
    )
    reused_is_exp = [False]
    main_is_exp = [False]
    restored_positions: list[tuple[Any, float, float]] = []
    raised_els: list[Any] = []
    fake_ax_reused = "ax_reused_940"
    fake_ax_main = "ax_main_100"

    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(
            wx_vis,
            "find_main_wechat_window",
            return_value={"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds},
        ),
        patch.object(
            wx_vis,
            "list_wechat_windows",
            side_effect=lambda _pid: [
                {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds},
                reused_exp if reused_is_exp[0] else reused_tiny,
            ],
        ),
        patch.object(wx_vis, "get_active_display_bounds", return_value=[d_left, d_main]),
        patch.object(
            wx_vis,
            "find_wechat_window_by_id",
            side_effect=lambda _pid, wid: (
                {
                    "window_id": 100,
                    "title": "Weixin",
                    "bounds": main_snap.bounds if main_is_exp[0] else Rect(2000.0, 600.0, 115.0, 147.0),
                }
                if wid == 100
                else None
            ),
        ),
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[]),
        patch.object(
            wx_ax,
            "find_ax_window_by_id",
            side_effect=lambda _pid, wid, **_kw: fake_ax_main if wid == 100 else fake_ax_reused,
        ),
        patch.object(
            wx_ax,
            "ax_get",
            side_effect=lambda _el, attr: (-1000.0, 80.0) if attr == "AXPosition" else ((560.0, 720.0) if attr == "AXSize" else False),
        ),
        patch.object(wx_ax, "axvalue_to_point", side_effect=lambda v: v),
        patch.object(wx_ax, "axvalue_to_size", side_effect=lambda v: v),
        patch.object(
            wx_ax,
            "ax_set_window_position",
            side_effect=lambda el, x, y: (restored_positions.append((el, x, y)) or True),
        ),
        patch.object(
            wx_ax,
            "AXUIElementPerformAction",
            side_effect=lambda el, act: (reused_is_exp.__setitem__(0, True) if (el == fake_ax_reused and act == "AXRaise") else 0),
        ),
        patch.object(
            sch_utils,
            "AXUIElementPerformAction",
            side_effect=lambda el, act: (
                raised_els.append((el, act)),
                main_is_exp.__setitem__(0, True) if el == fake_ax_main else None,
                0,
            )[-1],
        ),
        patch.object(wx_vis, "capture_window", return_value=reused_snap),
        patch.object(wx_vis, "ocr_region", return_value=[_box("No chat history", Rect(180, 260, 200, 24))]),
        patch.object(wx_ax, "post_scroll"),
        patch.object(sch_utils, "_close_per_chat_history_window") as close_mock,
    ):
        res = sch_utils.search_chat_history_workflow(
            chat_name="ReusedGrp",
            category="all",
            query=None,
            date_from="2026-12-24",
            date_to="2026-12-24",
        )

    assert res["ok"] is True
    assert res["chat_name"] == "ReusedGrp"
    assert res["items"] == []
    close_mock.assert_not_called()
    assert restored_positions[-1] == (fake_ax_reused, -1000.0, 80.0)
    assert (fake_ax_main, "AXRaise") in raised_els


def test_issue45_coderev_round1_ax_ownership_origin_and_title_lag() -> None:
    d_left = Rect(-1440.0, 0.0, 1440.0, 900.0)
    d_top = Rect(0.0, -1080.0, 1920.0, 1080.0)
    d_main = Rect(0.0, 0.0, 1920.0, 1080.0)

    # 1. `select_target_display` half-open (0, 0) primary fallback never picks left (`right==0`)
    #    or top (`bottom==0`) neighbor monitors:
    assert wx_vis.select_target_display(None, [d_left, d_top, d_main]) == d_main
    assert (
        wx_vis.select_target_display(Rect(-5000.0, -5000.0, 500.0, 500.0), [d_left, d_main])
        == d_main
    )

    # 2. `find_ax_window_by_id` must NOT misbind to a sibling window whose `_AXUIElementGetWindow`
    #    already proved `awid=921 != 920` even when `AXTitle` or `bounds` match:
    ax_921 = "ax_sibling_921"
    with (
        patch.object(wx_ax, "AXUIElementCreateApplication", return_value="app"),
        patch.object(
            wx_ax,
            "ax_get",
            side_effect=lambda el, attr: (
                [ax_921]
                if attr == "AXWindows"
                else ("Search Chat History" if (el == ax_921 and attr == "AXTitle") else None)
            ),
        ),
        patch.object(wx_ax, "get_ax_window_id", return_value=921),
    ):
        assert (
            wx_ax.find_ax_window_by_id(
                999,
                920,
                expected_title="Search Chat History",
                expected_bounds=Rect(100.0, 100.0, 560.0, 720.0),
            )
            is None
        )

    # 3. Pre-existing minimized/off-Space window (`in pre_ax_wids`, `not in pre_wids`) must be
    #    recognized as `owned=False` (not closed as ours), AND `pre_ax_wids=set()` / `None` must
    #    NEVER hijack an unrelated chat's history window:
    ax_other = "ax_other_951"
    ax_target = "ax_target_950"

    def _ax_probe_get(el: Any, attr: str) -> Any:
        if attr == "AXWindows":
            return [ax_other, ax_target]
        if el == ax_other:
            if attr == "AXTitle":
                return 'Chat history of "PrivateOtherChat"(8)'
            if attr == "AXPosition":
                return (100.0, 100.0)
        if el == ax_target:
            if attr == "AXTitle":
                return '“相亲相爱一家人☺️”的聊天记录'
            if attr == "AXPosition":
                return (200.0, 120.0)
            if attr == "AXMinimized":
                return True
        return None

    with (
        patch.object(sch_utils, "AXUIElementCreateApplication", return_value="app"),
        patch.object(wx_ax, "ax_get", side_effect=_ax_probe_get),
        patch.object(
            wx_ax,
            "get_ax_window_id",
            side_effect=lambda el: 951 if el == ax_other else (950 if el == ax_target else None),
        ),
        patch.object(wx_ax, "axvalue_to_point", side_effect=lambda v: v),
        patch.object(wx_vis, "list_wechat_windows", return_value=[]),
        patch.object(sch_utils, "_should_use_ax_window_fallback", return_value=True),
    ):
        # Empty `pre_ax_wids` or unrelated target must NOT hijack `PrivateOtherChat`:
        assert (
            sch_utils._probe_per_chat_window_via_ax(
                999, 100, target_chats=("UnrelatedTarget",), pre_ax_wids=set()
            )
            is None
        )
        # Pre-existing minimized window (`950 in pre_ax_wids`, `950 not in pre_wids`) -> `owned=False`:
        hit = sch_utils._probe_per_chat_history_window(
            999,
            100,
            pre_wids={100},
            hdr_title="相亲相爱一家人®",
            resolved_chat="相亲相爱一家人®",
            pre_ax_wids={100, 950, 951},
        )
        assert hit is not None
        assert hit[0]["window_id"] == 950
        assert hit[0]["title"] == '“相亲相爱一家人☺️”的聊天记录'
        assert hit[1] is False

    # 4. `ensure_window_capturable` preserves non-empty `AXTitle` when `kCGWindowName` lags (`""`):
    lag_snap = make_snapshot(Image.new("RGB", (560, 720), (25, 25, 25)), window_id=950, title="")
    with (
        patch.object(wx_vis, "get_active_display_bounds", return_value=[d_main]),
        patch.object(
            wx_vis,
            "list_wechat_windows",
            return_value=[{"window_id": 950, "title": "", "bounds": Rect(200.0, 120.0, 560.0, 720.0)}],
        ),
        patch.object(wx_ax, "find_ax_window_by_id", return_value=None),
        patch.object(wx_vis, "capture_window", return_value=lag_snap),
    ):
        norm_lag = wx_ax.ensure_window_capturable(
            999,
            {
                "window_id": 950,
                "title": '“相亲相爱一家人☺️”的聊天记录',
                "bounds": Rect(200.0, 120.0, 0.0, 0.0),
            },
            anchor_bounds=Rect(100.0, 80.0, 900.0, 700.0),
        )
        assert norm_lag.window["title"] == '“相亲相爱一家人☺️”的聊天记录'


# ---------------------------------------------------------------------------
# Issue #47: Calendar auto-close, foreground lease modes & search-bar chips
# ---------------------------------------------------------------------------


def _make_synthetic_calendar_snapshot(
    *,
    window_id: int = 701,
    year: int = 2026,
    month: int = 12,
    active_days: tuple[int, ...] = (24,),
) -> tuple[dict[str, Any], Any, list[OCRTextBox]]:
    """Build a synthetic `328x408` dark-mode `Select send date` popup snapshot + OCR boxes."""
    img = Image.new("RGB", (328, 408), (38, 38, 40))
    draw = ImageDraw.Draw(img)
    default_cols = [61.0 + c * 31.7 for c in range(7)]
    default_rows = [155.0 + r * 31.7 for r in range(6)]
    weeks = sch_utils.calendar.Calendar(firstweekday=0).monthdayscalendar(year, month)

    boxes: list[OCRTextBox] = [
        _box(str(year), Rect(74.0, 78.0, 44.0, 18.0)),
        _box(str(month), Rect(198.0, 78.0, 26.0, 18.0)),
        _box("Cancel", Rect(96.0, 330.0, 56.0, 20.0)),
        _box("OK", Rect(186.0, 330.0, 36.0, 20.0)),
    ]
    for r_i, wk in enumerate(weeks):
        if r_i >= 6:
            break
        for c_i, d_val in enumerate(wk):
            if d_val <= 0:
                continue
            cx = default_cols[c_i]
            cy = default_rows[r_i]
            fg = (238, 238, 240) if d_val in active_days else (92, 92, 95)
            draw.rectangle(
                (int(cx - 7), int(cy - 6), int(cx + 7), int(cy + 6)),
                fill=fg,
            )
            boxes.append(_box(str(d_val), Rect(cx - 8.0, cy - 8.0, 16.0, 16.0)))

    bounds = Rect(620.0, 220.0, 328.0, 408.0)
    win_info = {
        "window_id": window_id,
        "title": "Select send date",
        "bounds": bounds,
        "layer": 3,
    }
    snap = make_snapshot(
        img,
        window_id=window_id,
        title="Select send date",
        x=bounds.x,
        y=bounds.y,
    )
    return (win_info, snap, boxes)


def test_issue47_is_stage_manager_enabled_parsing_and_pytest_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    # 1. Default pytest environment (`PYTEST_CURRENT_TEST` present) always returns False:
    assert "PYTEST_CURRENT_TEST" in os.environ
    assert wx_ax.is_stage_manager_enabled() is False

    # 2. Without `PYTEST_CURRENT_TEST`, synchronizes & parses CFPreferences types cleanly:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    sync_domains: list[str] = []
    pref_val: list[Any] = [None]
    raise_err = [False]

    fake_cf = types.ModuleType("CoreFoundation")

    def _fake_sync(domain: str) -> bool:
        sync_domains.append(domain)
        if raise_err[0]:
            raise RuntimeError("cfprefsd unavailable")
        return True

    def _fake_copy(key: str, domain: str) -> Any:
        assert key == "GloballyEnabled"
        assert domain == "com.apple.WindowManager"
        return pref_val[0]

    fake_cf.CFPreferencesAppSynchronize = _fake_sync  # type: ignore[attr-defined]
    fake_cf.CFPreferencesCopyAppValue = _fake_copy  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "CoreFoundation", fake_cf)

    for raw, expected in (
        (None, False),
        (False, False),
        (True, True),
        (0, False),
        (1, True),
        (0.0, False),
        ("0", False),
        ("false", False),
        ("no", False),
        ("1", True),
        ("true", True),
        ("YES", True),
        (" on ", True),
    ):
        pref_val[0] = raw
        assert wx_ax.is_stage_manager_enabled() is expected

    assert len(sync_domains) == 13
    assert all(d == "com.apple.WindowManager" for d in sync_domains)

    raise_err[0] = True
    assert wx_ax.is_stage_manager_enabled() is False


def test_issue47_date_click_dual_mode_no_stale_capture_and_dropdown_safety() -> None:
    # 1. `_capture_live_ephemeral_window` TOCTOU & error propagation:
    pop_win, pop_snap, _ = _make_synthetic_calendar_snapshot(window_id=777)

    # Absent before capture -> None (0 capture calls):
    with (
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[]),
        patch.object(wx_vis, "capture_window") as cap_mock,
    ):
        assert sch_utils._capture_live_ephemeral_window(999, 777) is None
        cap_mock.assert_not_called()

    # Present on 1st check, vanishes concurrently while `capture_window` throws RuntimeError -> None:
    list_seq = iter([[pop_win], []])
    with (
        patch.object(sch_utils, "_list_all_pid_cgwindows", side_effect=lambda *_a, **_kw: next(list_seq)),
        patch.object(wx_vis, "capture_window", side_effect=RuntimeError("CGWindow 777 vanished")),
    ):
        assert sch_utils._capture_live_ephemeral_window(999, 777) is None

    # `window_sharing_disabled` MUST still propagate immediately:
    with (
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[pop_win]),
        patch.object(
            wx_vis,
            "capture_window",
            side_effect=WeChatOperationError("window_sharing_disabled", "sharing=0"),
        ),
    ):
        with pytest.raises(WeChatOperationError) as w_exc:
            sch_utils._capture_live_ephemeral_window(999, 777)
        assert w_exc.value.error_code == "window_sharing_disabled"

    # Persistent capture failure while popup is STILL mapped -> `date_picker_unavailable`:
    with (
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[pop_win]),
        patch.object(wx_vis, "capture_window", side_effect=RuntimeError("corrupt backing store")),
    ):
        with pytest.raises(sch_utils.SearchChatHistoryError) as s_exc:
            sch_utils._capture_live_ephemeral_window(999, 777)
        assert s_exc.value.error_code == "date_picker_unavailable"

    # 2. `_select_calendar_dropdown_number`: `menu_win` disappearing mid-scroll breaks cleanly
    #    without falling back to a stale `menu_win` capture:
    menu_win = {
        "window_id": 780,
        "title": "",
        "bounds": Rect(680.0, 310.0, 76.0, 140.0),
        "layer": 4,
    }
    menu_snap = make_snapshot(
        Image.new("RGB", (76, 140), (40, 40, 40)),
        window_id=780,
        title="",
        x=680.0,
        y=310.0,
    )
    menu_alive = [False]
    menu_caps = [0]

    def _list_for_menu(_pid: int, **_kw: Any) -> list[dict[str, Any]]:
        out = [pop_win]
        if menu_alive[0]:
            out.append(menu_win)
        return out

    with (
        patch.object(sch_utils, "_list_all_pid_cgwindows", side_effect=_list_for_menu),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda *_pt: menu_alive.__setitem__(0, True),
        ),
        patch.object(
            wx_vis,
            "capture_window",
            side_effect=lambda w: (
                menu_caps.__setitem__(0, menu_caps[0] + 1),
                menu_snap if int(w["window_id"]) == 780 else pop_snap,
            )[-1],
        ),
        patch.object(
            wx_vis,
            "ocr_region",
            return_value=[
                _box("2025", Rect(10.0, 12.0, 44.0, 18.0)),
                _box("2026", Rect(10.0, 42.0, 44.0, 18.0)),
            ],
        ),
        patch.object(
            wx_ax,
            "post_scroll",
            side_effect=lambda *_a, **_kw: menu_alive.__setitem__(0, False),
        ),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
    ):
        sel_val, opened = sch_utils._select_calendar_dropdown_number(
            999, pop_win, pop_snap, is_year=True, target_val=2023
        )
    assert (sel_val, opened) == (None, True)
    assert menu_caps[0] == 1  # ZERO stale re-captures after `post_scroll` closed `780`!

    # 3. `_select_earliest_active_date_in_range` State A (<50ms auto-close on day click):
    p_img = Image.new("RGB", (560, 720), (25, 25, 25))
    p_snap = make_snapshot(p_img, window_id=501, title='Chat history with "Leo"', x=500.0, y=140.0)
    p_lay = sch_utils.detect_per_chat_history_layout(p_img)
    dpop_a, dsnap_a, dboxes_a = _make_synthetic_calendar_snapshot(
        window_id=701, year=2026, month=12, active_days=(24,)
    )
    dpop_a_open = [False]
    dpop_a_captures = [0]
    clicks_a: list[tuple[float, float]] = []

    def _click_state_a(sx: float, sy: float) -> None:
        clicks_a.append((sx, sy))
        if len(clicks_a) == 1:
            dpop_a_open[0] = True  # 'Date' tab click opens `701`
        elif len(clicks_a) == 2:
            dpop_a_open[0] = False  # WeChat 4.2.1 auto-destroys `701` immediately on day click!

    with (
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop_a] if dpop_a_open[0] else [],
        ),
        patch.object(wx_ax, "click_screen_point", side_effect=_click_state_a),
        patch.object(sch_utils, "is_in_foreground_lease", return_value=True),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(
            wx_vis,
            "capture_window",
            side_effect=lambda w: (
                dpop_a_captures.__setitem__(0, dpop_a_captures[0] + 1),
                dsnap_a,
            )[-1]
            if int(w["window_id"]) == 701
            else p_snap,
        ),
        patch.object(wx_vis, "ocr_region", return_value=dboxes_a),
    ):
        picked_a = sch_utils._select_earliest_active_date_in_range(
            999,
            501,
            p_snap,
            p_lay,
            date(2026, 12, 24),
            date(2026, 12, 24),
            capture_live_fn=lambda: p_snap,
        )
    assert picked_a is True
    assert dpop_a_captures[0] == 1  # ZERO post-day-click captures on `701`!
    assert len(clicks_a) == 2  # Only 'Date' tab + day cell (NO `'OK'` click!)

    # 4. State B (persistent confirmation dialog): stays open after day click -> clicks `'OK'` -> closes:
    dpop_b, dsnap_b, dboxes_b = _make_synthetic_calendar_snapshot(
        window_id=702, year=2026, month=12, active_days=(24,)
    )
    dpop_b_open = [False]
    clicks_b: list[tuple[float, float]] = []

    def _click_state_b(sx: float, sy: float) -> None:
        clicks_b.append((sx, sy))
        if len(clicks_b) == 1:
            dpop_b_open[0] = True
        elif len(clicks_b) == 3:
            dpop_b_open[0] = False  # 3rd click is `'OK'` -> closes `702`

    with (
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop_b] if dpop_b_open[0] else [],
        ),
        patch.object(wx_ax, "click_screen_point", side_effect=_click_state_b),
        patch.object(sch_utils, "is_in_foreground_lease", return_value=True),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(wx_vis, "capture_window", return_value=dsnap_b),
        patch.object(wx_vis, "ocr_region", return_value=dboxes_b),
    ):
        picked_b = sch_utils._select_earliest_active_date_in_range(
            999, 501, p_snap, p_lay, date(2026, 12, 24), date(2026, 12, 24)
        )
    assert picked_b is True
    assert len(clicks_b) == 3
    ok_expected = dsnap_b.rect_to_screen_center(Rect(186.0, 330.0, 36.0, 20.0))
    assert clicks_b[2] == ok_expected

    # 5. State B occlusion guard: higher-layer popup covering `ok_pt` aborts without click-through:
    covering_popup = {
        "window_id": 799,
        "title": "Menu",
        "bounds": Rect(ok_expected[0] - 20.0, ok_expected[1] - 20.0, 60.0, 60.0),
        "layer": 5,
    }
    dpop_c_open = [False]
    clicks_c: list[tuple[float, float]] = []
    occlude_ok = [False]

    def _click_state_c(sx: float, sy: float) -> None:
        clicks_c.append((sx, sy))
        if len(clicks_c) == 1:
            dpop_c_open[0] = True
        elif len(clicks_c) == 2:
            occlude_ok[0] = True

    with (
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: (
                ([dpop_b, covering_popup] if occlude_ok[0] else [dpop_b])
                if dpop_c_open[0]
                else []
            ),
        ),
        patch.object(wx_ax, "click_screen_point", side_effect=_click_state_c),
        patch.object(
            wx_ax,
            "press_escape",
            side_effect=lambda: (dpop_c_open.__setitem__(0, False), occlude_ok.__setitem__(0, False))[-1],
        ),
        patch.object(sch_utils, "is_in_foreground_lease", return_value=True),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(wx_vis, "capture_window", return_value=dsnap_b),
        patch.object(wx_vis, "ocr_region", return_value=dboxes_b),
    ):
        with pytest.raises(sch_utils.SearchChatHistoryError) as occ_exc:
            sch_utils._select_earliest_active_date_in_range(
                999, 501, p_snap, p_lay, date(2026, 12, 24), date(2026, 12, 24)
            )
    assert occ_exc.value.error_code == "date_picker_unavailable"
    assert ok_expected not in clicks_c


def test_issue47_date_picker_foreground_lease_modes_and_single_pre_ids_retry() -> None:
    p_img = Image.new("RGB", (560, 720), (25, 25, 25))
    p_snap = make_snapshot(p_img, window_id=501, title='Chat history with "Leo"', x=500.0, y=140.0)
    p_win = {"window_id": 501, "title": 'Chat history with "Leo"', "bounds": p_snap.bounds}
    main_img = make_dark_wechat_window(900, 700, header_y=51, composer_y=560)
    main_snap = make_snapshot(main_img, window_id=100, title="Weixin", x=100.0, y=80.0)
    main_lay = wx_vis.detect_main_window_layout(main_img)
    main_win = {"window_id": 100, "title": "Weixin", "bounds": main_snap.bounds}
    dpop, dsnap, dboxes = _make_synthetic_calendar_snapshot(
        window_id=710, year=2026, month=12, active_days=(24,)
    )

    # 1. Stage Manager OFF + no recovery -> local foreground lease exits BEFORE timeline scrolling,
    #    AND inner `finally` dismisses popups BEFORE `local_lease` exits on failure:
    events_off: list[str] = []
    in_fg = [False]
    dpop_open = [False]

    @contextmanager
    def _fake_fg_off(*_a: Any, **_kw: Any) -> Any:
        events_off.append("enter_fg_lease")
        in_fg[0] = True
        try:
            yield
        finally:
            in_fg[0] = False
            events_off.append("exit_fg_lease")

    def _click_off(_sx: float, _sy: float) -> None:
        if not dpop_open[0]:
            events_off.append("open_dpop")
            dpop_open[0] = True
        else:
            events_off.append("auto_close_dpop")
            dpop_open[0] = False

    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(wx_ax, "get_or_capture_main_window", return_value=(main_win, main_snap, main_lay)),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_snap, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(wx_ax, "is_stage_manager_enabled", return_value=False),
        patch.object(
            sch_utils, "is_in_foreground_lease", side_effect=lambda: in_fg[0]
        ),
        patch.object(sch_utils, "require_foreground_session", side_effect=_fake_fg_off),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop] if dpop_open[0] else [],
        ),
        patch.object(wx_ax, "click_screen_point", side_effect=_click_off),
        patch.object(
            wx_vis,
            "capture_window",
            side_effect=lambda w: dsnap if int(w["window_id"]) == 710 else p_snap,
        ),
        patch.object(
            wx_vis,
            "ocr_region",
            side_effect=lambda sn, *_a, **_kw: (
                dboxes
                if sn.window_id == 710
                else [_box("Leo", Rect(96.0, 170.0, 40.0, 18.0)), _box("14:20", Rect(490.0, 170.0, 48.0, 16.0))]
            ),
        ),
        patch.object(
            sch_utils,
            "_collect_date_timeline_oldest_first",
            side_effect=lambda **_kw: (
                events_off.append(f"collect_timeline(in_fg={in_fg[0]})"),
                ([{"sender": "Leo", "date": "2026-12-24", "text": "hi"}], True),
            )[-1],
        ),
    ):
        res_off = sch_utils.search_chat_history_workflow(
            chat_name="Leo",
            category="all",
            date_from="2026-12-24",
            date_to="2026-12-24",
        )
    assert res_off["ok"] is True
    assert events_off == [
        "enter_fg_lease",
        "open_dpop",
        "auto_close_dpop",
        "exit_fg_lease",
        "collect_timeline(in_fg=False)",
    ]

    # Verify popup dismissal happens BEFORE `exit_fg_lease` on error:
    err_events: list[str] = []
    dpop_err_open = [False]

    @contextmanager
    def _fake_fg_err(*_a: Any, **_kw: Any) -> Any:
        err_events.append("enter_fg_lease")
        try:
            yield
        finally:
            err_events.append("exit_fg_lease")

    with (
        patch.object(wx_ax, "is_stage_manager_enabled", return_value=False),
        patch.object(sch_utils, "is_in_foreground_lease", return_value=False),
        patch.object(sch_utils, "require_foreground_session", side_effect=_fake_fg_err),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop] if dpop_err_open[0] else [],
        ),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda *_pt: dpop_err_open.__setitem__(0, True),
        ),
        patch.object(
            wx_ax,
            "press_escape",
            side_effect=lambda: (
                err_events.append("dismiss_dpop_escape"),
                dpop_err_open.__setitem__(0, False),
            )[-1],
        ),
        patch.object(wx_vis, "capture_window", return_value=dsnap),
        patch.object(wx_vis, "ocr_region", return_value=[]),  # triggers header parse failure
    ):
        with pytest.raises(sch_utils.SearchChatHistoryError):
            sch_utils._select_earliest_active_date_in_range(
                999,
                501,
                p_snap,
                sch_utils.detect_per_chat_history_layout(p_img),
                date(2026, 12, 24),
                date(2026, 12, 24),
            )
    assert err_events[0] == "enter_fg_lease"
    assert "dismiss_dpop_escape" in err_events
    assert err_events[-1] == "exit_fg_lease"

    # 2. Stage Manager ON (`is_stage_manager_enabled=True`) -> lease stays on `session_stack`
    #    throughout timeline scrolling and triggers `main_wid` restoration before lease exit:
    events_on: list[str] = []
    in_fg_on = [False]
    dpop_on_open = [False]
    main_shelved = [True]

    @contextmanager
    def _fake_fg_on(*_a: Any, **_kw: Any) -> Any:
        events_on.append("enter_fg_lease")
        in_fg_on[0] = True
        try:
            yield
        finally:
            in_fg_on[0] = False
            events_on.append("exit_fg_lease")

    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(wx_ax, "get_or_capture_main_window", return_value=(main_win, main_snap, main_lay)),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            wx_vis,
            "find_wechat_window_by_id",
            side_effect=lambda _pid, wid: (
                {
                    "window_id": 100,
                    "title": "Weixin",
                    "bounds": Rect(1900.0, 500.0, 115.0, 147.0)
                    if main_shelved[0]
                    else main_win["bounds"],
                }
                if wid == 100
                else p_win
            ),
        ),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_snap, True, "Leo"),
        ),
        patch.object(
            sch_utils,
            "_close_per_chat_history_window",
            side_effect=lambda *_a: events_on.append("close_pwid"),
        ),
        patch.object(wx_ax, "is_stage_manager_enabled", return_value=True),
        patch.object(
            sch_utils, "is_in_foreground_lease", side_effect=lambda: in_fg_on[0]
        ),
        patch.object(sch_utils, "require_foreground_session", side_effect=_fake_fg_on),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(wx_ax, "find_ax_window_by_id", return_value="ax_main_100"),
        patch.object(
            sch_utils,
            "AXUIElementPerformAction",
            side_effect=lambda _el, _act: (
                events_on.append("restore_main_wid"),
                main_shelved.__setitem__(0, False),
                0,
            )[-1],
        ),
        patch.object(sch_utils, "AXUIElementSetAttributeValue", return_value=0),
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop] if dpop_on_open[0] else [],
        ),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda *_pt: dpop_on_open.__setitem__(0, not dpop_on_open[0]),
        ),
        patch.object(
            wx_vis,
            "capture_window",
            side_effect=lambda w: dsnap if int(w["window_id"]) == 710 else p_snap,
        ),
        patch.object(
            wx_vis,
            "ocr_region",
            side_effect=lambda sn, *_a, **_kw: (
                dboxes
                if sn.window_id == 710
                else [_box("Leo", Rect(96.0, 170.0, 40.0, 18.0)), _box("14:20", Rect(490.0, 170.0, 48.0, 16.0))]
            ),
        ),
        patch.object(
            sch_utils,
            "_collect_date_timeline_oldest_first",
            side_effect=lambda **_kw: (
                events_on.append(f"collect_timeline(in_fg={in_fg_on[0]})"),
                ([], True),
            )[-1],
        ),
    ):
        res_on = sch_utils.search_chat_history_workflow(
            chat_name="Leo",
            category="all",
            date_from="2026-12-24",
            date_to="2026-12-24",
        )
    assert res_on["ok"] is True
    assert events_on == [
        "enter_fg_lease",
        "collect_timeline(in_fg=True)",
        "close_pwid",
        "restore_main_wid",
        "exit_fg_lease",
    ]

    # 3. 1-retry `'Date'` click with single `pre_ids`:
    #    (a) 1st click misses -> 2nd click opens `dpop` and commits;
    #    (b) late `dpop` appearing right after 1st `poll_until` timeout is caught WITHOUT a 2nd `'Date'` click:
    p_lay = sch_utils.detect_per_chat_history_layout(p_img)
    retry_clicks: list[tuple[float, float]] = []
    retry_dpop_open = [False]

    def _click_retry(sx: float, sy: float) -> None:
        retry_clicks.append((sx, sy))
        if len(retry_clicks) == 2:
            retry_dpop_open[0] = True  # 2nd `'Date'` click opens `dpop`
        elif len(retry_clicks) == 3:
            retry_dpop_open[0] = False  # day click auto-closes `dpop`

    with (
        patch.object(sch_utils, "is_in_foreground_lease", return_value=True),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop] if retry_dpop_open[0] else [],
        ),
        patch.object(wx_ax, "click_screen_point", side_effect=_click_retry),
        patch.object(
            wx_ax,
            "poll_until",
            side_effect=lambda fn, **_kw: fn(),
        ),
        patch.object(wx_vis, "capture_window", return_value=dsnap),
        patch.object(wx_vis, "ocr_region", return_value=dboxes),
    ):
        assert (
            sch_utils._select_earliest_active_date_in_range(
                999,
                501,
                p_snap,
                p_lay,
                date(2026, 12, 24),
                date(2026, 12, 24),
                capture_live_fn=lambda: p_snap,
            )
            is True
        )
    assert len(retry_clicks) == 3  # 1st Date miss + 2nd Date hit + Day click

    late_clicks: list[tuple[float, float]] = []
    late_polls = [0]
    late_open = [False]

    def _poll_late(fn: Any, **_kw: Any) -> Any:
        late_polls[0] += 1
        if late_polls[0] == 1:
            res = fn()  # returns None inside 1st poll
            late_open[0] = True  # popup maps right as 1st poll times out!
            return res
        return fn()

    with (
        patch.object(sch_utils, "is_in_foreground_lease", return_value=True),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop] if late_open[0] else [],
        ),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda sx, sy: (
                late_clicks.append((sx, sy)),
                late_open.__setitem__(0, False) if len(late_clicks) == 2 else None,
            )[-1],
        ),
        patch.object(wx_ax, "poll_until", side_effect=_poll_late),
        patch.object(wx_vis, "capture_window", return_value=dsnap),
        patch.object(wx_vis, "ocr_region", return_value=dboxes),
    ):
        assert (
            sch_utils._select_earliest_active_date_in_range(
                999, 501, p_snap, p_lay, date(2026, 12, 24), date(2026, 12, 24)
            )
            is True
        )
    assert len(late_clicks) == 2  # Only ONE `'Date'` click + ONE day click (never toggled closed!)


def test_issue47_search_bar_chip_variants_reused_reset_and_shortcut_guards() -> None:
    img = Image.new("RGB", (560, 720), (25, 25, 25))
    snap = make_snapshot(img, window_id=501, title='Chat history with "Leo"')
    layout = sch_utils.detect_per_chat_history_layout(img)

    # 1. Positive chip detection across all 7 categories, EN/ZH, fused, split, standalone '×', omitted '×':
    positive_cases: list[tuple[list[OCRTextBox], str]] = [
        ([_box("品 Files ×", Rect(56.0, 62.0, 74.0, 18.0)), _box("Search", Rect(142.0, 62.0, 52.0, 18.0))], "files"),
        ([_box("田 文件 ×", Rect(56.0, 62.0, 66.0, 18.0))], "files"),
        ([_box("品 Files × |Search", Rect(56.0, 62.0, 140.0, 18.0))], "files"),
        ([_box("品 Photos & Videos ×", Rect(56.0, 62.0, 134.0, 18.0))], "media"),
        ([_box("Photos &", Rect(56.0, 62.0, 58.0, 18.0)), _box("Videos", Rect(118.0, 62.0, 44.0, 18.0)), _box("×", Rect(166.0, 62.0, 12.0, 18.0))], "media"),
        ([_box("⊞ Links ×", Rect(56.0, 62.0, 72.0, 18.0))], "links"),
        ([_box("品 Music & Audio ×", Rect(56.0, 62.0, 126.0, 18.0))], "music"),
        ([_box("品 Mini", Rect(56.0, 62.0, 48.0, 18.0)), _box("Programs ×", Rect(108.0, 62.0, 76.0, 18.0))], "mini_programs"),
        ([_box("口 视频号 ×", Rect(56.0, 62.0, 78.0, 18.0))], "channels"),
        ([_box("品 Date ×", Rect(56.0, 62.0, 72.0, 18.0)), _box("Search", Rect(140.0, 62.0, 52.0, 18.0))], "date"),
        ([_box("品 Date", Rect(56.0, 62.0, 56.0, 18.0)), _box("×", Rect(116.0, 62.0, 12.0, 18.0))], "date"),
        ([_box("品 Date", Rect(56.0, 62.0, 56.0, 18.0)), _box("Search", Rect(138.0, 62.0, 52.0, 18.0))], "date"),
        ([_box("日期 × 搜索", Rect(56.0, 62.0, 96.0, 18.0))], "date"),
        ([_box("日期", Rect(56.0, 62.0, 38.0, 18.0)), _box("搜索", Rect(116.0, 62.0, 38.0, 18.0))], "date"),
    ]
    for boxes, expected_key in positive_cases:
        hit = sch_utils._detect_any_search_bar_chip(snap, layout, sb_boxes=boxes)
        assert hit is not None, f"Expected chip match for {[b.text for b in boxes]}"
        assert hit.tab_key == expected_key
        assert not sch_utils._is_per_chat_search_bar_unfiltered(snap, layout, sb_boxes=boxes)

    # 2. Negative false-positive rejection on plain queries and unfiltered placeholders:
    negative_query_cases: list[list[OCRTextBox]] = [
        [_box("update", Rect(62.0, 62.0, 56.0, 18.0))],
        [_box("files_v2.pdf", Rect(62.0, 62.0, 92.0, 18.0))],
        [_box("release date", Rect(62.0, 62.0, 92.0, 18.0))],
        [_box("项目文件", Rect(62.0, 62.0, 68.0, 18.0))],
        [_box("看文件", Rect(62.0, 62.0, 52.0, 18.0))],
        [_box("a file", Rect(62.0, 62.0, 48.0, 18.0))],
    ]
    for q_boxes in negative_query_cases:
        assert sch_utils._detect_any_search_bar_chip(snap, layout, sb_boxes=q_boxes) is None
        assert not sch_utils._is_per_chat_search_bar_unfiltered(snap, layout, sb_boxes=q_boxes)

    for ph_boxes in (
        [_box("Q Search", Rect(54.0, 62.0, 74.0, 18.0))],
        [_box("Q |Search", Rect(54.0, 62.0, 78.0, 18.0))],
        [_box("Q", Rect(54.0, 62.0, 14.0, 18.0)), _box("|", Rect(68.0, 62.0, 4.0, 18.0)), _box("Search", Rect(74.0, 62.0, 52.0, 18.0))],
        [_box("Q", Rect(54.0, 62.0, 14.0, 18.0)), _box("Search", Rect(74.0, 62.0, 52.0, 18.0))],
        [_box("|搜索", Rect(72.0, 62.0, 40.0, 18.0))],
        [_box("搜索", Rect(74.0, 62.0, 36.0, 18.0))],
    ):
        assert sch_utils._detect_any_search_bar_chip(snap, layout, sb_boxes=ph_boxes) is None
        assert sch_utils._is_per_chat_search_bar_unfiltered(snap, layout, sb_boxes=ph_boxes)

    # 3. `_reset_reused_per_chat_window`:
    #    - Phase A passively clicks `[品 Date ×]` close target (`chip_rect.right - 6`)
    #    - Phase B skips `clear_focused_text` once bar becomes `['Q Search']`
    #    - Phase C sets `reused_window_at_top = False` when 3 scroll bursts keep changing frames
    chip_cleared = [False]
    frame_idx = [0]
    frames: list[Any] = []
    for k in range(5):
        f_img = Image.new("RGB", (560, 720), (25, 25, 25))
        ImageDraw.Draw(f_img).rectangle((80, 180 + k * 55, 420, 210 + k * 55), fill=(220, 220, 220))
        frames.append(make_snapshot(f_img, window_id=501, title='Chat history with "Leo"'))

    chip_clicks: list[tuple[float, float]] = []

    def _cap_changing() -> Any:
        if not chip_cleared[0]:
            return frames[0]
        frame_idx[0] = min(len(frames) - 1, frame_idx[0] + 1)
        return frames[frame_idx[0]]

    with (
        patch.object(
            sch_utils,
            "_search_bar_boxes_from_chrome",
            side_effect=lambda *_a, **_kw: (
                [_box("Q Search", Rect(54.0, 62.0, 74.0, 18.0))]
                if chip_cleared[0]
                else [
                    _box("品 Date ×", Rect(56.0, 62.0, 72.0, 18.0)),
                    _box("Search", Rect(140.0, 62.0, 52.0, 18.0)),
                ]
            ),
        ),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda sx, sy: (
                chip_clicks.append((sx, sy)),
                chip_cleared.__setitem__(0, True),
            )[-1],
        ),
        patch.object(wx_ax, "clear_focused_text") as clear_txt_mock,
        patch.object(wx_ax, "post_scroll"),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
    ):
        s_state = sch_utils._PerChatSessionState()
        sch_utils._reset_reused_per_chat_window(
            999,
            501,
            frames[0],
            layout,
            capture_live_fn=_cap_changing,
            session_state=s_state,
        )

    assert len(chip_clicks) == 1
    assert chip_clicks[0] == frames[0].to_screen_point(56.0 + 72.0 - 6.0, 62.0 + 9.0)
    clear_txt_mock.assert_not_called()
    assert s_state.reused_window_at_top is False

    # 4. O(1) top-screen shortcut guard in `search_chat_history_workflow`:
    #    When `reused_window_at_top=False` (or a `2026-12-12` date banner is visible), an older
    #    visible timestamp (`24/12/12 < 2026-12-24`) MUST NOT short-circuit `[]` without opening Date picker!
    p_win = {"window_id": 501, "title": 'Chat history with "Leo"', "bounds": frames[0].bounds}
    main_win = {"window_id": 100, "title": "Weixin", "bounds": Rect(100.0, 80.0, 900.0, 700.0)}

    def _fake_open_reused_mid_scroll(
        _pid: int,
        _mwid: int,
        _chat: str | None,
        *,
        session_state: sch_utils._PerChatSessionState | None = None,
        **_kw: Any,
    ) -> tuple[dict[str, Any], Any, bool, str]:
        assert session_state is not None
        session_state.reused_window_at_top = False
        return (p_win, frames[0], False, "Leo")

    picker_called = [0]
    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win, p_win]),
        patch.object(sch_utils, "_list_all_pid_cgwindows", return_value=[]),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            side_effect=_fake_open_reused_mid_scroll,
        ),
        patch.object(
            sch_utils,
            "_is_per_chat_search_bar_unfiltered",
            return_value=True,
        ),
        patch.object(
            wx_vis,
            "ocr_region",
            return_value=[
                _box("Leo", Rect(96.0, 170.0, 42.0, 18.0)),
                _box("24/12/12", Rect(486.0, 170.0, 56.0, 16.0)),
                _box("older message mid-scroll", Rect(96.0, 196.0, 190.0, 18.0)),
            ],
        ),
        patch.object(
            sch_utils,
            "_select_earliest_active_date_in_range",
            side_effect=lambda *_a, **_kw: (picker_called.__setitem__(0, picker_called[0] + 1), False)[-1],
        ),
    ):
        out_mid = sch_utils.search_chat_history_workflow(
            chat_name="Leo",
            category="all",
            date_from="2026-12-24",
            date_to="2026-12-24",
        )
    assert out_mid["ok"] is True
    assert picker_called[0] == 1  # Did NOT false-short-circuit on mid-scroll `24/12/12`!


def test_issue47_sticky_banner_multiday_viewport_bullet_placeholder_and_small_menu_ocr() -> None:
    import io
    import Cocoa
    import Quartz

    # 1. `• Search` bullet lens placeholder is recognized as unfiltered:
    img = Image.new("RGB", (560, 720), (25, 25, 25))
    snap = make_snapshot(img, window_id=501, title='Chat history with "File Transfer"')
    layout = sch_utils.detect_per_chat_history_layout(img)
    bullet_sb = [_box("• Search", Rect(54.0, 62.0, 74.0, 18.0))]
    assert sch_utils._detect_any_search_bar_chip(snap, layout, sb_boxes=bullet_sb) is None
    assert sch_utils._is_per_chat_search_bar_unfiltered(snap, layout, sb_boxes=bullet_sb)

    # 2. WeChat 4.2.1 bottom-clamped `Date` timeline viewport:
    #    Top sticky banner says `2026-12-22` (`Tuesday 06:34`), while bottom half of the SAME
    #    viewport has `2026-12-24` (`Thursday 15:12`) WITH NO inline `2026-12-24` banner!
    #    - Querying `2026-12-24..2026-12-24` returns ONLY the two `Thursday 15:12` messages;
    #    - Querying `2026-12-22..2026-12-22` stops at `Thursday 15:12` without leaking `2026-12-24`!
    clamped_img = Image.new("RGB", (560, 720), (25, 25, 25))
    d_cl = ImageDraw.Draw(clamped_img)
    for y in (220, 244, 592, 614):
        d_cl.rectangle((66, y, 300, y + 16), fill=(230, 230, 230))
    clamped_snap = make_snapshot(clamped_img, window_id=501, title='Chat history with "File Transfer"')
    clamped_lay = sch_utils.detect_per_chat_history_layout(clamped_img)
    clamped_boxes = [
        _box("2026-12-22", Rect(22.0, 154.0, 88.0, 18.0)),
        _box("邦邦", Rect(68.0, 220.0, 40.0, 16.0)),
        _box("Tuesday 06:34", Rect(448.0, 220.0, 92.0, 16.0)),
        _box("Dec 22 tail message", Rect(68.0, 244.0, 160.0, 16.0)),
        _box("邦邦", Rect(66.0, 592.0, 40.0, 16.0)),
        _box("Thursday 15:12", Rect(446.0, 592.0, 96.0, 16.0)),
        _box("接 WEEE", Rect(66.0, 614.0, 80.0, 16.0)),
    ]
    with (
        patch.object(wx_vis, "ocr_region", return_value=clamped_boxes),
        patch.object(wx_ax, "post_scroll"),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
    ):
        items_24, exh_24 = sch_utils._collect_date_timeline_oldest_first(
            pid=999,
            pwid=501,
            initial_snap=clamped_snap,
            layout=clamped_lay,
            chat_label="File Transfer",
            date_from=date(2026, 12, 24),
            eff_to=date(2026, 12, 24),
            today=date(2026, 12, 26),  # Saturday
            needed_count=10,
            capture_live_fn=lambda: clamped_snap,
        )
        items_22, exh_22 = sch_utils._collect_date_timeline_oldest_first(
            pid=999,
            pwid=501,
            initial_snap=clamped_snap,
            layout=clamped_lay,
            chat_label="File Transfer",
            date_from=date(2026, 12, 22),
            eff_to=date(2026, 12, 22),
            today=date(2026, 12, 26),
            needed_count=10,
            capture_live_fn=lambda: clamped_snap,
        )
    assert exh_24 is True
    assert [(it["date"], it["text"]) for it in items_24] == [("2026-12-24", "接 WEEE")]
    assert exh_22 is True
    assert [(it["date"], it["text"]) for it in items_22] == [("2026-12-22", "Dec 22 tail message")]

    # 3. `_upscale_small_cgimage_for_ocr` upscales `<260x260` `1x` dropdown `CGImage` by 2x
    #    while leaving `>=260` images untouched:
    small_pil = Image.new("RGB", (154, 159), (35, 35, 35))
    buf = io.BytesIO()
    small_pil.save(buf, format="PNG")
    ns_data = Cocoa.NSData.dataWithBytes_length_(buf.getvalue(), len(buf.getvalue()))
    src = Quartz.CGImageSourceCreateWithData(ns_data, None)
    cg_1x = Quartz.CGImageSourceCreateImageAtIndex(src, 0, None)
    cg_up = wx_vis._upscale_small_cgimage_for_ocr(cg_1x)
    assert Quartz.CGImageGetWidth(cg_up) == 308
    assert Quartz.CGImageGetHeight(cg_up) == 318
    assert wx_vis._upscale_small_cgimage_for_ocr(cg_up) == cg_up

    # 4. `_ocr_single_digit_dropdown_fallback` reads isolated single-digit Month rows (`5..8`)
    #    at `154x220` `1x` resolution that bare Apple Vision drops:
    from PIL import ImageFont

    sd_img = Image.new("RGB", (154, 220), (40, 40, 40))
    sd_draw = ImageDraw.Draw(sd_img)
    sd_font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 16)
    for idx, digit_s in enumerate(("5", "6", "7", "8")):
        sd_draw.text((38, 36 + idx * 34), digit_s, fill=(238, 238, 240), font=sd_font)
    sd_buf = io.BytesIO()
    sd_img.save(sd_buf, format="PNG")
    sd_ns = Cocoa.NSData.dataWithBytes_length_(sd_buf.getvalue(), len(sd_buf.getvalue()))
    sd_src = Quartz.CGImageSourceCreateWithData(sd_ns, None)
    sd_cg = Quartz.CGImageSourceCreateImageAtIndex(sd_src, 0, None)
    sd_snap = WindowSnapshot(
        window_id=781,
        title="",
        bounds=Rect(600.0, 300.0, 154.0, 220.0),
        cg_image=sd_cg,
        image_1x=sd_img,
    )
    sd_boxes = sch_utils._ocr_single_digit_dropdown_fallback(sd_snap)
    assert [b.text for b in sd_boxes] == ["5", "6", "7", "8"]

    # 5. `_read_calendar_year_month` recovers single-digit Month header (`[2027] [1]`)
    #    even when primary full-window `dboxes` missed the isolated `'1'` glyph:
    jan_img = Image.new("RGB", (328, 408), (38, 38, 40))
    jan_draw = ImageDraw.Draw(jan_img)
    jan_draw.rectangle((166, 74, 250, 104), fill=(32, 32, 33))
    jan_draw.text((180, 80), "1", fill=(238, 238, 240), font=sd_font)
    jan_buf = io.BytesIO()
    jan_img.save(jan_buf, format="PNG")
    jan_ns = Cocoa.NSData.dataWithBytes_length_(jan_buf.getvalue(), len(jan_buf.getvalue()))
    jan_cg = Quartz.CGImageSourceCreateImageAtIndex(
        Quartz.CGImageSourceCreateWithData(jan_ns, None), 0, None
    )
    jan_snap = WindowSnapshot(
        window_id=782,
        title="",
        bounds=Rect(600.0, 220.0, 328.0, 408.0),
        cg_image=jan_cg,
        image_1x=jan_img,
    )
    assert sch_utils._read_calendar_year_month(
        jan_snap, [_box("2027", Rect(56.0, 84.0, 34.0, 12.0))]
    ) == (2027, 1)


def test_issue47_coderev_round1_regressions() -> None:
    import io
    import Cocoa
    import Quartz
    from PIL import ImageFont

    # 1. Tall `1x` narrow dropdown (`154x308`, `h < 600`) upscales 2x, Chinese `'5月'..'7月'`
    #    works without forced `en-US`, and partial primary OCR miss (`['1','2','4','5']`) merges
    #    `'3'` from `_ocr_single_digit_dropdown_fallback` instead of mis-clamping `3 -> 4`:
    tall_pil = Image.new("RGB", (154, 308), (38, 38, 40))
    t_draw = ImageDraw.Draw(tall_pil)
    zh_font = None
    for cand_fp in (
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    ):
        if os.path.exists(cand_fp):
            zh_font = ImageFont.truetype(cand_fp, 15)
            break
    assert zh_font is not None
    for idx, label in enumerate(("5月", "6月", "7月")):
        t_draw.text((34, 36 + idx * 36), label, fill=(238, 238, 240), font=zh_font)
    t_buf = io.BytesIO()
    tall_pil.save(t_buf, format="PNG")
    t_ns = Cocoa.NSData.dataWithBytes_length_(t_buf.getvalue(), len(t_buf.getvalue()))
    t_cg = Quartz.CGImageSourceCreateImageAtIndex(
        Quartz.CGImageSourceCreateWithData(t_ns, None), 0, None
    )
    t_up = wx_vis._upscale_small_cgimage_for_ocr(t_cg)
    assert (Quartz.CGImageGetWidth(t_up), Quartz.CGImageGetHeight(t_up)) == (308, 616)
    zh_snap = WindowSnapshot(
        window_id=790,
        title="",
        bounds=Rect(600.0, 300.0, 154.0, 308.0),
        cg_image=t_cg,
        image_1x=tall_pil,
    )
    zh_fb = sch_utils._ocr_single_digit_dropdown_fallback(zh_snap)
    assert [b.text for b in zh_fb] == ["5", "6", "7"]

    pop_win, pop_snap, _ = _make_synthetic_calendar_snapshot(window_id=791)
    menu_win = {
        "window_id": 792,
        "title": "",
        "bounds": Rect(680.0, 310.0, 154.0, 220.0),
        "layer": 21,
    }
    menu_snap = make_snapshot(
        Image.new("RGB", (154, 220), (40, 40, 40)),
        window_id=792,
        title="",
        x=680.0,
        y=310.0,
    )
    menu_open = [False]
    clicked_pts: list[tuple[float, float]] = []

    with (
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [pop_win, menu_win] if menu_open[0] else [pop_win],
        ),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda sx, sy: (
                clicked_pts.append((sx, sy)),
                menu_open.__setitem__(0, not menu_open[0]),
            )[-1],
        ),
        patch.object(wx_vis, "capture_window", return_value=menu_snap),
        patch.object(
            wx_vis,
            "ocr_region",
            return_value=[
                _box("1", Rect(36.0, 24.0, 16.0, 16.0)),
                _box("2", Rect(36.0, 56.0, 16.0, 16.0)),
                _box("4", Rect(36.0, 120.0, 16.0, 16.0)),
                _box("5", Rect(36.0, 152.0, 16.0, 16.0)),
            ],
        ),
        patch.object(
            sch_utils,
            "_ocr_single_digit_dropdown_fallback",
            return_value=[
                _box("1", Rect(36.0, 24.0, 16.0, 16.0)),
                _box("2", Rect(36.0, 56.0, 16.0, 16.0)),
                _box("3", Rect(36.0, 88.0, 16.0, 16.0)),
                _box("4", Rect(36.0, 120.0, 16.0, 16.0)),
                _box("5", Rect(36.0, 152.0, 16.0, 16.0)),
            ],
        ),
    ):
        chosen_m, opened_m = sch_utils._select_calendar_dropdown_number(
            999, pop_win, pop_snap, is_year=False, target_val=3, clamp_to_min=True
        )
    assert (chosen_m, opened_m) == (3, True)
    assert clicked_pts[-1] == menu_snap.rect_to_screen_center(Rect(36.0, 88.0, 16.0, 16.0))

    # 2. Cross-frame `saw_dated_row` persistence across scroll frames:
    #    Frame 1 has sticky `2026-12-25` + `Yesterday 22:00`; Frame 2 still has sticky `2026-12-25`
    #    at top, while its visible row is today's bare `09:10` -> MUST stop (`today > 2026-12-25`)!
    f1_img = Image.new("RGB", (560, 720), (25, 25, 25))
    ImageDraw.Draw(f1_img).rectangle((68, 220, 300, 260), fill=(230, 230, 230))
    f2_img = Image.new("RGB", (560, 720), (25, 25, 25))
    ImageDraw.Draw(f2_img).rectangle((68, 340, 320, 380), fill=(230, 230, 230))
    f1_snap = make_snapshot(f1_img, window_id=501, title='Chat history with "Leo"')
    f2_snap = make_snapshot(f2_img, window_id=501, title='Chat history with "Leo"')
    f_lay = sch_utils.detect_per_chat_history_layout(f1_img)
    ocr_seq = iter(
        [
            [
                _box("2026-12-25", Rect(22.0, 154.0, 88.0, 18.0)),
                _box("Leo", Rect(68.0, 220.0, 40.0, 16.0)),
                _box("Yesterday 22:00", Rect(436.0, 220.0, 106.0, 16.0)),
                _box("Dec 25 night msg", Rect(68.0, 244.0, 160.0, 16.0)),
            ],
            [
                _box("2026-12-25", Rect(22.0, 154.0, 88.0, 18.0)),
                _box("Leo", Rect(68.0, 340.0, 40.0, 16.0)),
                _box("09:10", Rect(492.0, 340.0, 48.0, 16.0)),
                _box("Today morning msg", Rect(68.0, 364.0, 160.0, 16.0)),
            ],
        ]
    )
    with (
        patch.object(wx_vis, "ocr_region", side_effect=lambda *_a, **_kw: next(ocr_seq)),
        patch.object(wx_ax, "post_scroll"),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
    ):
        items_xf, exh_xf = sch_utils._collect_date_timeline_oldest_first(
            pid=999,
            pwid=501,
            initial_snap=f1_snap,
            layout=f_lay,
            chat_label="Leo",
            date_from=date(2026, 12, 25),
            eff_to=date(2026, 12, 25),
            today=date(2026, 12, 26),
            needed_count=10,
            capture_live_fn=lambda: f2_snap,
        )
    assert exh_xf is True
    assert [(it["date"], it["text"]) for it in items_xf] == [("2026-12-25", "Dec 25 night msg")]

    # 3. `resolve_date_timeline_entry_date` keeps current-year (`today.year`) for yearless `M/D`
    #    and `Mon D` rows even when top sticky `banner_date` is from an earlier year:
    assert ch_dates.resolve_date_timeline_entry_date(
        "5/15 14:00",
        today=date(2026, 12, 26),
        banner_date=date(2025, 3, 10),
    ) == (date(2026, 5, 15), True)
    assert ch_dates.resolve_date_timeline_entry_date(
        "May 15 14:00",
        today=date(2026, 12, 26),
        banner_date=date(2024, 11, 5),
    ) == (date(2026, 5, 15), True)

    # 4. Single-active-month (`cur_m=5 < m_it=6`, `opened_mi=False`) and single-active-year
    #    (`cur_y=2025 < y_it=2026`, `opened_yi=False`) return `False` cleanly without error:
    dpop_single, dsnap_single, dboxes_single = _make_synthetic_calendar_snapshot(
        window_id=795, year=2025, month=5, active_days=(10,)
    )
    dpop_s_open = [False]
    with (
        patch.object(sch_utils, "is_in_foreground_lease", return_value=True),
        patch.object(sch_utils, "focus_frontmost_window", return_value=True),
        patch.object(sch_utils, "locate_per_chat_filter_tab", return_value=(430.0, 110.0)),
        patch.object(
            sch_utils,
            "_list_all_pid_cgwindows",
            side_effect=lambda *_a, **_kw: [dpop_single] if dpop_s_open[0] else [],
        ),
        patch.object(
            wx_ax,
            "click_screen_point",
            side_effect=lambda *_pt: dpop_s_open.__setitem__(0, True),
        ),
        patch.object(
            wx_ax,
            "press_escape",
            side_effect=lambda: dpop_s_open.__setitem__(0, False),
        ),
        patch.object(
            sch_utils,
            "_select_calendar_dropdown_number",
            return_value=(None, False),
        ),
        patch.object(wx_vis, "capture_window", return_value=dsnap_single),
        patch.object(wx_vis, "ocr_region", return_value=dboxes_single),
    ):
        assert (
            sch_utils._select_earliest_active_date_in_range(
                999,
                501,
                f1_snap,
                f_lay,
                date(2025, 6, 1),
                date(2026, 2, 1),
            )
            is False
        )

    # 5. `_detect_any_search_bar_chip` Vision glyph coverage (`• 品 Date ×`, glued `口 Filesx`,
    #    katakana `コ Links` / `メ` close) + rejection of plain `datex` / `filesx`:
    for sb_case, exp_tk in (
        ([_box("• 品 Date ×", Rect(54.0, 62.0, 84.0, 18.0))], "date"),
        ([_box("口 Filesx", Rect(56.0, 62.0, 68.0, 18.0)), _box("Search", Rect(136.0, 62.0, 52.0, 18.0))], "files"),
        ([_box("■ Datex", Rect(56.0, 62.0, 64.0, 18.0)), _box("Search", Rect(132.0, 62.0, 52.0, 18.0))], "date"),
        ([_box("コ Links", Rect(56.0, 62.0, 62.0, 18.0)), _box("Search", Rect(130.0, 62.0, 52.0, 18.0))], "links"),
        ([_box("コ Photos & Videos", Rect(56.0, 62.0, 126.0, 18.0)), _box("Search", Rect(192.0, 62.0, 52.0, 18.0))], "media"),
        ([_box("品 Date メ", Rect(56.0, 62.0, 72.0, 18.0))], "date"),
        ([_box("■日期X 搜索", Rect(56.0, 62.0, 108.0, 18.0))], "date"),
        ([_box("口文件x | 搜索", Rect(56.0, 62.0, 118.0, 18.0))], "files"),
    ):
        hit_r1 = sch_utils._detect_any_search_bar_chip(f1_snap, f_lay, sb_boxes=sb_case)
        assert hit_r1 is not None and hit_r1.tab_key == exp_tk

    for plain_q in (
        [_box("datex", Rect(60.0, 62.0, 48.0, 18.0))],
        [_box("filesx", Rect(60.0, 62.0, 52.0, 18.0))],
        [_box("datex Search", Rect(60.0, 62.0, 104.0, 18.0))],
    ):
        assert sch_utils._detect_any_search_bar_chip(f1_snap, f_lay, sb_boxes=plain_q) is None


def test_cjk_script_folding_and_one_char_drift_sibling_guards() -> None:
    # 1:1 BMP length invariance — circled numbers, ellipses, trademarks, and katakana stay intact:
    for sample in ("2026春招内推群①", "2026春招内推群②", "UC San Diego™", "饭团福…@饭団外卖", "グループ"):
        norm = ct_utils.normalize_cjk_script(sample)
        assert len(norm) == len(sample)
    assert ct_utils.normalize_cjk_script("2026春招内推群①") != ct_utils.normalize_cjk_script(
        "2026春招内推群1"
    )
    assert ct_utils.normalize_cjk_script("華夏香檳店客…") == "华夏香槟店客…"
    assert ct_utils.normalize_cjk_script("饭团福…@饭団外卖") == "饭团福…@饭团外卖"
    assert ct_utils.normalize_cjk_script("摺疊的群聊") == "折叠的群聊"
    assert ct_utils.normalize_cjk_script("收納的群組") == "收纳的群组"

    # Real cross-surface OCR drift (`華夏香檳店客…` vs `●華夏香横店客服四群＠` and `•華豆香檳店窖服四群®`):
    assert ct_utils.matches_elided_chat_prefix("●華夏香横店客服四群＠", "華夏香檳店客")
    assert wx_ax._row_matches_elided_request("●華夏香横店客服四群＠", "華夏香檳店客…")
    assert wx_ax._matches_opened_chat_header(
        "●華夏香横店客服四群＠", "华夏香横店客服四群", EmojiEdgeFlags(), "華夏香檳店客…"
    )
    assert wx_ax._matches_opened_chat_header(
        "•華豆香檳店窖服四群®",
        "華豆香檳店窖服四群",
        EmojiEdgeFlags(lead_in_box=True, trail_in_box=True, trail_outside=True),
        "華夏香檳店客…",
    )
    assert wx_ax._matches_opened_chat_header(
        "DIY ILLINIX二",
        "DIY ILLINIX二",
        EmojiEdgeFlags(trail_in_box=True),
        "DIY ILLINIA",
    )
    assert wx_ax._matches_opened_chat_header(
        "灰猫钱庄6美金$RMB",
        "灰猫钱庄6美金$RMB",
        EmojiEdgeFlags(interior_emoji=True),
        "灰猫钱庄百美金$.",
    )

    # Strict sibling protections — head/surname, tail, numerals, directions, seasons never cross-match:
    assert not ct_utils.matches_cjk_ocr_drift("王老师科研交流群", "张老师科研交流群")
    assert not ct_utils.matches_cjk_ocr_drift("计算机学院科研甲", "计算机学院科研乙")
    assert not ct_utils.matches_cjk_ocr_drift("计算机学院交流一群", "计算机学院交流二群")
    assert not ct_utils.matches_cjk_ocr_drift("计算机学院春季活动群", "计算机学院秋季活动群")
    assert not ct_utils.matches_cjk_ocr_drift("Alice", "Alex")


def test_wecom_elided_org_glued_ascii_inline_emoji_and_symbol_dot_matching() -> None:
    # 1. WeCom `…@Org` splitting, query generation, and distinct-company separation:
    assert ct_utils.split_elided_chat_title("饭团福…@饭団外卖") == ("饭团福", True, "饭団外卖")
    assert ct_utils.split_elided_chat_title("FinNLP@ACL") == ("FinNLP@ACL", False, None)
    assert ct_utils.is_meaningful_elided_title("饭团福…@饭団外卖")
    assert wx_ax.search_query_for_chat_name("饭团福…@饭団外卖") == "饭团福"
    assert wx_ax._elided_stem_key("饭团福…@饭団外卖") != wx_ax._elided_stem_key("饭团福…@美团外卖")
    assert not wx_ax._same_elided_literal("饭团福…@饭団外卖", "饭团福…@美团外卖")
    assert wx_ax._same_elided_literal("饭团福…@饭団外卖", "饭团福…@饭团外卖")
    assert wx_ax._row_matches_elided_request("饭团福利五群@饭团外卖", "饭团福…@饭団外卖")
    assert not wx_ax._row_matches_elided_request("饭团福利五群@美团外卖", "饭团福…@饭団外卖")
    assert ("饭团福利官", False) in ct_utils.build_search_queries_for_chat_name(
        "饭团福利官@饭团外卖"
    )

    # 2. Symmetric emoji-elided prefix (`♿FinNLP…` vs `BFinNLP@ACL` & `FinNLP@ACL`):
    lead_edges = EmojiEdgeFlags(lead_in_box=True)
    assert wx_ax._row_matches_elided_request("BFinNLP@ACL", "♿FinNLP…", row_edges=lead_edges)
    assert wx_ax._row_matches_elided_request("FinNLP@ACL", "♿FinNLP…")

    # 3. Glued ASCII lookalikes (`BFInNLP@ACL`, `DIY ILLINIA`) + mutual-strip & digit-stem guards:
    trail_edges = EmojiEdgeFlags(trail_in_box=True)
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "BFinNLP@ACL", "BFInNLP@ACL", cand_edges=lead_edges
    )
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "DIY ILLINI", "DIY ILLINIA", cand_edges=trail_edges
    )
    assert not ct_utils.matches_emoji_ocr_noise_stem(
        "TEAM-USA", "TEAM-USB", cand_edges=trail_edges
    )
    assert not ct_utils._is_safe_glued_ascii_emoji_tail("项目讨论群1", "A")
    assert not ct_utils._is_safe_glued_ascii_emoji_tail("Group", "A")
    assert not ct_utils._is_safe_glued_ascii_emoji_lead("P", "roject Alpha")
    assert not ct_utils._is_safe_glued_ascii_emoji_lead("2", "026春招群")

    q_lead = ct_utils.build_search_queries_for_chat_name(
        "BFInNLP@ACL", zero_candidates_on_first=True
    )
    assert ("FInNLP@ACL", True) in q_lead
    q_tail = ct_utils.build_search_queries_for_chat_name(
        "DIY ILLINIA", zero_candidates_on_first=True
    )
    assert ("DIY ILLINI", True) in q_tail

    # 4. Symbol-dot cluster (`灰猫钱庄百美金$.`) and inline emoji bridge (`25回UIUCmaster...`):
    q_sym = ct_utils.build_search_queries_for_chat_name("灰猫钱庄百美金$.")
    assert ("灰猫钱庄百美金", True) in q_sym
    assert ct_utils.matches_emoji_ocr_noise_stem(
        "灰猫钱庄百美金", "灰猫钱庄百美金$.", cand_edges=EmojiEdgeFlags(trail_outside=True)
    )

    q_inline = ct_utils.build_search_queries_for_chat_name(
        "25回UIUCmaster...", zero_candidates_on_first=True
    )
    assert q_inline[0] == ("25回UIUCmaster", False)
    assert ("UIUCmaster", True) in q_inline
    assert wx_ax._row_matches_elided_request(
        "25 UIUCmaster新生群",
        "25回UIUCmaster...",
        row_edges=EmojiEdgeFlags(interior_emoji=True),
    )

    # 5. Dark-Mode `#07C160` anti-aliased search highlight pixels must NOT trigger `interior_emoji`:
    dark_hl = Image.new("RGB", (260, 48), (38, 38, 40))
    d_draw = ImageDraw.Draw(dark_hl)
    d_draw.rectangle((100, 14, 130, 30), fill=(31, 74, 53))
    hl_flags = ct_utils.detect_title_edge_emoji_pixels(
        dark_hl, Rect(70.0, 12.0, 160.0, 20.0), col_min_x=60.0, col_max_x=245.0
    )
    assert not hl_flags.any_box_emoji

    # Inline color emoji in the middle (`x + 31..37`, straddling `in_w=34`) sets `any_box_emoji=True`:
    inline_im = Image.new("RGB", (260, 48), (38, 38, 40))
    i_draw = ImageDraw.Draw(inline_im)
    i_draw.rectangle((101, 14, 107, 30), fill=(238, 186, 38))
    in_flags = ct_utils.detect_title_edge_emoji_pixels(
        inline_im, Rect(70.0, 12.0, 160.0, 20.0), col_min_x=60.0, col_max_x=245.0
    )
    assert in_flags.any_box_emoji is True


def test_search_selection_emoji_evidence_beats_plain_contact_and_flags_elided_ambiguity() -> None:
    hdr_c = wx_ax.SearchEntry(
        element=wx_ax.ScreenTarget(90.0, 90.0, Rect(80.0, 82.0, 90.0, 16.0), "Contacts"),
        text="Contacts",
        y=82.0,
        is_header=True,
    )
    hdr_g = wx_ax.SearchEntry(
        element=wx_ax.ScreenTarget(90.0, 170.0, Rect(80.0, 162.0, 90.0, 16.0), "Group Chats"),
        text="Group Chats",
        y=162.0,
        is_header=True,
    )
    plain_contact_el = wx_ax.ScreenTarget(
        150.0, 120.0, Rect(90.0, 110.0, 120.0, 20.0), "机器学习读书会"
    )
    emoji_group_edges = EmojiEdgeFlags(trail_outside=True)
    emoji_group_el = wx_ax.ScreenTarget(
        150.0,
        200.0,
        Rect(90.0, 190.0, 140.0, 20.0),
        "机器学习读书会",
        emoji_edges=emoji_group_edges,
    )
    entries = [
        hdr_c,
        wx_ax.SearchEntry(element=plain_contact_el, text="机器学习读书会", y=110.0),
        hdr_g,
        wx_ax.SearchEntry(
            element=emoji_group_el,
            text="机器学习读书会",
            y=190.0,
            emoji_edges=emoji_group_edges,
        ),
    ]

    # Emoji-evidenced Group strictly wins over plain-text Contact (never picking Contact with 0 items!):
    hit, amb = wx_ax._find_exact_match_in_entries_with_status(
        entries, "机器学习读书会🎉🎊", allow_fuzzy_stems=True
    )
    assert hit is emoji_group_el and amb is False

    # And when `allow_fuzzy_stems=False` (before expanding `Group Chats -> View All`), plain Contact is deferred:
    only_plain_before_expand = [
        hdr_c,
        wx_ax.SearchEntry(element=plain_contact_el, text="机器学习读书会", y=110.0),
        hdr_g,
    ]
    pre_hit, pre_amb = wx_ax._find_exact_match_in_entries_with_status(
        only_plain_before_expand, "机器学习读书会🎉🎊", allow_fuzzy_stems=False
    )
    assert pre_hit is None and pre_amb is False

    # Cross-section elided collision (`1 contact + 1 group` matching `机器学习读…`) returns `amb=True`:
    elided_entries = [
        hdr_c,
        wx_ax.SearchEntry(
            element=plain_contact_el, text="机器学习读书会张三", y=110.0
        ),
        hdr_g,
        wx_ax.SearchEntry(
            element=emoji_group_el, text="机器学习读书会2026群", y=190.0
        ),
    ]
    el_hit, el_amb = wx_ax._find_exact_match_in_entries_with_status(
        elided_entries, "机器学习读书…", allow_fuzzy_stems=True
    )
    assert el_hit is None and el_amb is True


def test_background_sidebar_scroll_clicks_scrolled_elided_row_and_can_reuse_open_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bounds = Rect(100.0, 100.0, 900.0, 620.0)
    img0 = make_dark_wechat_window(900, 620, composer_y=500)
    img1 = make_dark_wechat_window(900, 620, composer_y=500)
    paint_text_box(img0, Rect(116.0, 84.0, 90.0, 16.0), (232, 232, 236))
    paint_text_box(img1, Rect(116.0, 220.0, 140.0, 16.0), (232, 232, 236))
    snap0 = make_snapshot(img0, window_id=77, x=100.0, y=100.0)
    snap1 = make_snapshot(img1, window_id=77, x=100.0, y=100.0)
    lay = wx_ax.detect_main_window_layout(img0)

    state = {"step": 0, "clicked": []}

    def fake_capture(_w):
        return snap0 if state["step"] == 0 else snap1

    def fake_extract(snap_arg, _sb, **_kw):
        if snap_arg is snap0:
            r = Rect(116.0, 84.0, 90.0, 16.0)
            return [
                lrc_utils.SidebarChatRow(
                    chat_name="File Transfer",
                    title_rect=r,
                    screen_target=wx_ax.ScreenTarget(261.0, 192.0, r, "File Transfer"),
                    raw_ocr_title="File Transfer",
                )
            ]
        r2 = Rect(116.0, 220.0, 150.0, 16.0)
        return [
            lrc_utils.SidebarChatRow(
                chat_name="25回UIUCmaster...",
                title_rect=r2,
                screen_target=wx_ax.ScreenTarget(
                    291.0,
                    328.0,
                    r2,
                    "25回UIUCmaster...",
                    emoji_edges=EmojiEdgeFlags(interior_emoji=True),
                ),
                raw_ocr_title="25回UIUCmaster...",
                emoji_edges=EmojiEdgeFlags(interior_emoji=True),
            )
        ]

    def fake_scroll(_pt, delta: int) -> None:
        state["step"] = 1 if delta < 0 else 0

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (321, fake_capture(None), lay))
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _pid: {"window_id": 77, "title": "Weixin", "bounds": bounds})
    monkeypatch.setattr(wx_ax, "capture_window", fake_capture)
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda *_a: 1)
    monkeypatch.setattr(wx_ax, "post_scroll", fake_scroll)
    monkeypatch.setattr(lrc_utils, "extract_sidebar_chat_rows", fake_extract)
    monkeypatch.setattr(lrc_utils, "_is_sidebar_bottom_visible", lambda _im, _sb, rows: rows[0].chat_name.startswith("25"))
    monkeypatch.setattr(
        wx_ax,
        "_click_and_verify_sidebar_target",
        lambda el, *_a, **_kw: (state["clicked"].append(el.text) or {"chat_name": "25 UIUCmaster新生群"}),
    )

    opened = wx_ax._open_chat_via_background_sidebar_scroll("25回UIUCmaster...")
    assert opened == {"chat_name": "25 UIUCmaster新生群"}
    assert state["clicked"] == ["25回UIUCmaster..."]
    assert state["step"] == 0  # rewound back to top in finally

    # Call-2 `offset=100` reuse: `can_reuse_open_chat` reuses open header despite CJK/emoji drift vs elided title:
    monkeypatch.setattr(
        wx_ax,
        "extract_chat_title_count_and_edges_from_header",
        lambda *_a: ("华夏香横店客服四群", 128, "●華夏香横店客服四群＠", EmojiEdgeFlags()),
    )
    ok_reuse, reused_title = wx_ax.can_reuse_open_chat("華夏香檳店客…")
    assert ok_reuse is True and reused_title == "華夏香横店客服四群"


def test_non_chat_sidebar_folder_rejected_zero_click_across_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.edit_chat_info_utils as eci_utils
    import wechat_mcp.moments_vision as mv_utils
    import wechat_mcp.search_chat_messages_utils as scm_utils

    monkeypatch.setattr(
        wx_ax, "click_screen_point", lambda *_a: pytest.fail("must not click folder row")
    )
    monkeypatch.setattr(
        wx_ax, "focus_and_type_search", lambda *_a: pytest.fail("must not run Cmd+F on folder row")
    )

    for folder_name in (
        "Minimized Groups",
        "Minimized G...",
        "折叠的群聊",
        "折叠的群…",
        "摺疊的群聊",
        "收納的群組",
        "Official Accounts",
        "Official Ac...",
        "公众号",
        "Service Accounts",
        "Service Ac...",
        "服务号",
    ):
        open_res = wx_ax.open_chat_for_contact(folder_name)
        assert isinstance(open_res, dict) and open_res["error_code"] == "not_a_chat_session"

        sch_res = mcp_server.search_chat_history(chat_name=folder_name, limit=5)
        assert sch_res["ok"] is False and sch_res["error_code"] == "not_a_chat_session"

        scm_res = mcp_server.search_chat_messages(query="hello", chat_name=folder_name)
        assert scm_res["ok"] is False and scm_res["error_code"] == "not_a_chat_session"

        fetch_res = mcp_server.fetch_messages_by_chat(chat_name=folder_name, limit=5)
        assert fetch_res["ok"] is False and fetch_res["error_code"] == "not_a_chat_session"

        with pytest.raises(eci_utils.ChatInfoEditError) as e_edit:
            eci_utils._open_target_chat_with_kind(folder_name, "group")
        assert e_edit.value.error_code == "not_a_chat_session"

        with pytest.raises(fmbc_utils.ForwardMessageError) as e_fwd:
            fmbc_utils.validate_forward_arguments(to_chat_name=folder_name, query="hi")
        assert e_fwd.value.error_code == "not_a_chat_session"

        with pytest.raises(mv_utils.MomentsError) as e_mom:
            mv_utils.validate_read_moments_arguments(chat_name=folder_name)
        assert e_mom.value.error_code == "not_a_chat_session"

    # Active-pane `chat_name=None` guard when user has `Official Accounts` open:
    monkeypatch.setattr(mcp_server, "get_current_chat_name", lambda: "Official Accounts")
    active_fetch = mcp_server.fetch_messages_by_chat(chat_name=None, limit=5)
    assert active_fetch["ok"] is False and active_fetch["error_code"] == "not_a_chat_session"
    with pytest.raises(scm_utils.SearchChatMessagesError) as e_zero:
        scm_utils.verify_chat_exists_zero_click("Minimized Groups")
    assert e_zero.value.error_code == "not_a_chat_session"


def test_cjk_glyph_similarity_sibling_isolation_and_wecom_peel_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.list_recent_chats_utils as lrc_utils
    import wechat_mcp.search_chat_messages_utils as scm_utils

    # 1. Visual glyph similarity gate: real stroke-dense confusions pass, 3-diff & semantic siblings fail:
    assert ct_utils.matches_cjk_ocr_drift(
        "•華豆香檳店窖服四群®", "華夏香檳店客", is_prefix=True, max_diffs=2
    )
    assert ct_utils.matches_cjk_ocr_drift(
        "●華夏香横店客服四群＠", "華夏香檳店客", is_prefix=True, max_diffs=1
    )
    assert not ct_utils.matches_cjk_ocr_drift(
        "華豆香横店窖服四群", "華夏香檳店客", is_prefix=True, max_diffs=2
    )
    assert ct_utils.matches_cjk_ocr_drift(
        "华夏香横店客服四群", "华夏香槟店客服四群", is_prefix=False, max_diffs=2
    )
    for sib_a, sib_b in (
        ("北京大学深圳校友交流群", "北京大学广州校友交流群"),
        ("项目组客户端开发讨论群", "项目组服务端开发讨论群"),
        ("清华大学医学院校友群", "清华大学法学院校友群"),
        ("公司杭州区业务交流群", "公司苏州区业务交流群"),
        ("字节跳动张伟技术交流", "字节跳动张强技术交流"),
        ("清华大学王刚教授", "清华大学李明教授"),
        ("杭州租房交流群", "杭州买房交流群"),
        ("公司财务审批群", "公司法务审批群"),
    ):
        assert not ct_utils.matches_cjk_ocr_drift(sib_a, sib_b, max_diffs=2)
        assert not ct_utils.matches_cjk_ocr_drift(sib_a, sib_b[:6], is_prefix=True, max_diffs=2)
        assert not scm_utils.is_matching_search_chat_name(
            sib_a, sib_b, allow_elided_prefix=True
        )

    # Non-elided open-chat & per-chat window reuse reject CJK drift AND narrow elided headers:
    win_img = make_dark_wechat_window(520, 620, sidebar_x=136)
    win_snap = make_snapshot(win_img, window_id=77, x=100.0, y=100.0)
    win_lay = wx_vis.detect_main_window_layout(win_img)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (321, win_snap, win_lay))
    monkeypatch.setattr(
        wx_ax,
        "extract_chat_title_count_and_edges_from_header",
        lambda *_a: ("清华大学李明教授", None, "清华大学李明教授", EmojiEdgeFlags()),
    )
    assert wx_ax.can_reuse_open_chat("清华大学王刚教授")[0] is False
    monkeypatch.setattr(
        wx_ax,
        "extract_chat_title_count_and_edges_from_header",
        lambda *_a: ("2026春招内推…", 99, "2026春招内推…", EmojiEdgeFlags()),
    )
    assert wx_ax.can_reuse_open_chat("2026春招内推群②")[0] is False

    with patch.object(
        wx_vis,
        "list_wechat_windows",
        return_value=[
            {"window_id": 77, "title": "Weixin", "bounds": Rect(0, 0, 900, 620)},
            {
                "window_id": 510,
                "title": 'Chat history with "清华大学李明教授"',
                "bounds": Rect(80, 80, 560, 720),
            },
            {
                "window_id": 511,
                "title": 'Chat history of "2026春招内推…"(99)',
                "bounds": Rect(100, 100, 560, 720),
            },
            {
                "window_id": 512,
                "title": 'Chat history of "2026春招内推群①"(99)',
                "bounds": Rect(120, 120, 560, 720),
            },
        ],
    ):
        assert sch_utils._find_existing_per_chat_window(321, 77, "清华大学王刚教授") is None
        assert sch_utils._find_existing_per_chat_window(321, 77, "2026春招内推群②") is None
        assert (
            sch_utils._probe_per_chat_history_window(
                321,
                77,
                {77, 510, 511, 512},
                "2026春招内推…",
                "2026春招内推群②",
            )
            is None
        )

    # 2. `Most used` 2-sibling collision flags `amb=True` even when `Group Chats` shows 1 row:
    r_box = Rect(80.0, 120.0, 140.0, 18.0)
    mu_entries = [
        wx_ax.SearchEntry(wx_ax.ScreenTarget(40, 80, Rect(20, 80, 80, 14), "Most used"), "Most used", 80.0, is_header=True),
        wx_ax.SearchEntry(wx_ax.ScreenTarget(120, 115, r_box, "2026春招内推群①"), "2026春招内推群①", 115.0),
        wx_ax.SearchEntry(wx_ax.ScreenTarget(120, 165, r_box, "2026春招内推群②"), "2026春招内推群②", 165.0),
        wx_ax.SearchEntry(wx_ax.ScreenTarget(40, 220, Rect(20, 220, 90, 14), "Group Chats"), "Group Chats", 220.0, is_header=True),
        wx_ax.SearchEntry(wx_ax.ScreenTarget(120, 255, r_box, "2026春招内推群①"), "2026春招内推群①", 255.0),
    ]
    hit_mu, amb_mu = wx_ax._find_exact_match_in_entries_with_status(
        mu_entries, "2026春招内推…"
    )
    assert hit_mu is None and amb_mu is True

    # 3. Symmetric `(lead_tag, trail_tag)` peel & interior-emoji digit/discriminator guards:
    in_lead = EmojiEdgeFlags(lead_in_box=True)
    in_trail = EmojiEdgeFlags(trail_in_box=True)
    in_mid = EmojiEdgeFlags(interior_emoji=True)
    for ca, cb, ed in (
        ("1班交流群", "2班交流群", in_lead),
        ("1期训练营群", "2期训练营群", in_lead),
        ("A组项目讨论", "B组项目讨论", in_lead),
        ("1-Project", "2-Project", in_lead),
        ("CS225-Study", "DS225-Study", in_lead),
        ("TEAM-USA黑", "TEAM-USB", in_trail),
        ("TEAM-USA一", "TEAM-USB", in_trail),
        ("北美地区华人买房黑", "北美地区华人买车", in_trail),
        ("北美华人买房", "北美华人买车", in_trail),
        ("计算机学院活动东", "计算机学院活动西", in_trail),
    ):
        assert not ct_utils.matches_emoji_ocr_noise_stem(ca, cb, cand_edges=ed)
    assert wx_ax._matches_opened_chat_header(
        "DIY ILLINIX二", "DIY ILLINIX二", in_trail, "DIY ILLINIA"
    )
    assert not ct_utils.matches_elided_chat_prefix(
        "计算机学院2025秋招群", "计算机学院2026秋招", full_edges=in_mid
    )
    assert not ct_utils.matches_elided_chat_prefix(
        "学院春季活动群", "学院秋季活动", full_edges=in_mid
    )
    assert not ct_utils.matches_elided_chat_prefix(
        "研发1项目讨论群", "研发2项目讨论", full_edges=in_mid
    )
    assert ct_utils.matches_elided_chat_prefix(
        "灰猫钱庄6美金$RMB", "灰猫钱庄百美金$", full_edges=in_mid
    )
    assert wx_ax.is_same_chat_name(
        "灰猫钱庄 s美金→RMB", "灰猫钱庄百美金$.", current_edges=in_mid
    )
    assert wx_ax._row_matches_elided_request(
        "灰猫钱庄s美金→RMB", "灰猫钱庄百美金$.", row_edges=in_mid
    )
    assert ("灰猫钱庄", True) in ct_utils.build_search_queries_for_chat_name(
        "灰猫钱庄百美金$.", zero_candidates_on_first=True
    )

    # 4. Vision `••` / `⋯` / WeCom `⋯@Org` elisions never pass `matches_emoji_ocr_chat_title_detail`:
    for el_ocr, em_req in (
        ("FinNLP••", "FinNLP🎉"),
        ("FinNLP⋯", "FinNLP🎉"),
        ("ABC••", "ABC🎉"),
        ("饭团福⋯@饭团外卖", "饭团福🎉@饭团外卖"),
    ):
        assert ct_utils.matches_emoji_ocr_chat_title_detail(el_ocr, em_req) == (False, False)

    # 5. WeCom `@Org` cross-company rejection across trailing `®`, split spaces, and mixed/ASCII org suffixes:
    for wrong_full, elided_wecom in (
        ("●饭团福利五群@美团外卖®", "饭团福利…@饭団外卖"),
        ("饭团福利五群@ 美团外卖", "饭团福利…@饭团外卖"),
        ("饭团福利五群@美团 外卖", "饭团福利…@饭团外卖"),
        ("饭团福利五群@JD外卖", "饭团福利…@饭团外卖"),
        ("饭团福利五群@UberEats", "饭团福利…@饭团外卖"),
        ("饭团福利五群@Uber Eats", "饭团福利…@饭团外卖"),
        ("项目讨论群@AWS中国", "项目讨论…@阿里云"),
        ("项目讨论群@AWS 中国", "项目讨论…@阿里云"),
        ("项目讨论群@Google", "项目讨论…@Meta"),
    ):
        assert not wx_ax._row_matches_elided_request(wrong_full, elided_wecom)
        assert not wx_ax.is_same_chat_name(wrong_full, elided_wecom)
    assert wx_ax._row_matches_elided_request("●饭团福利五群@饭团外卖®", "饭团福利…@饭団外卖")
    assert wx_ax._row_matches_elided_request("饭团福利五群@ 饭团外卖", "饭团福…@饭团外卖")
    assert wx_ax._row_matches_elided_request("客户对接二群@360安全", "客户对…@360安全")

    # 6. `is_same_chat_name` CJK/`@` split-box space folding without collapsing `(8)` or `'1 2'`:
    assert wx_ax.is_same_chat_name("华夏 香槟店客服四群", "华夏香槟店客服四群")
    assert wx_ax.is_same_chat_name("饭团福利官 @饭団外卖", "饭团福利官@饭团外卖")
    assert wx_ax.is_same_chat_name("UIUC @饭团外卖", "UIUC@饭团外卖")
    assert wx_ax.is_same_chat_name("饭团福利五群@ JD外卖", "饭团福利五群@JD外卖")
    assert wx_ax.is_same_chat_name("FinNLP @ACL", "FinNLP@ACL")
    assert wx_ax.is_same_chat_name("FinNLP ＠ACL", "FinNLP@ACL")
    assert not wx_ax.is_same_chat_name("Core Research (8)", "Core Research")
    assert not wx_ax.is_same_chat_name("1 2", "12")
    assert not scm_utils.is_matching_search_chat_name("1 2", "12")

    # 7. `_open_chat_via_background_sidebar_scroll` clicks a failed cross-frame fuzzy row at most once:
    img_a = make_dark_wechat_window(900, 620)
    img_b = make_dark_wechat_window(900, 620)
    paint_text_box(img_a, Rect(116.0, 220.0, 140.0, 16.0), (232, 232, 236))
    paint_text_box(img_b, Rect(116.0, 96.0, 140.0, 16.0), (232, 232, 236))
    snap_a = make_snapshot(img_a, window_id=77, x=100.0, y=100.0)
    snap_b = make_snapshot(img_b, window_id=77, x=100.0, y=100.0)
    lay_a = wx_vis.detect_main_window_layout(img_a)
    sc_state = {"pos": 0, "clicks": 0}

    def fake_cap_scroll(_w):
        return snap_a if sc_state["pos"] == 0 else snap_b

    def fake_ext_scroll(s_arg, _sb, **_kw):
        ry = 220.0 if s_arg is snap_a else 96.0
        rr = Rect(116.0, ry, 140.0, 16.0)
        return [
            lrc_utils.SidebarChatRow(
                chat_name="華夏香檳店客…",
                title_rect=rr,
                screen_target=wx_ax.ScreenTarget(286.0, 100.0 + ry + 8.0, rr, "華夏香檳店客…"),
                raw_ocr_title="華夏香檳店客…",
            )
        ]

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (321, fake_cap_scroll(None), lay_a))
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _p: {"window_id": 77, "title": "Weixin", "bounds": snap_a.bounds})
    monkeypatch.setattr(wx_ax, "capture_window", fake_cap_scroll)
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda *_a: 1)
    monkeypatch.setattr(wx_ax, "post_scroll", lambda _pt, d: sc_state.__setitem__("pos", 1 if d < 0 else 0))
    monkeypatch.setattr(lrc_utils, "extract_sidebar_chat_rows", fake_ext_scroll)
    monkeypatch.setattr(lrc_utils, "_is_sidebar_bottom_visible", lambda _im, _sb, rows: rows[0].title_rect.y < 150.0)
    monkeypatch.setattr(
        wx_ax,
        "_click_and_verify_sidebar_target",
        lambda *_a, **_kw: (sc_state.__setitem__("clicks", sc_state["clicks"] + 1) or None),
    )
    assert wx_ax._open_chat_via_background_sidebar_scroll("華夏香檳店客…") is None
    assert sc_state["clicks"] == 1


def test_offset_scaled_history_scroll_budget_and_honest_scan_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.search_chat_messages_utils as scm_utils

    # 1. Dynamic scroll budget scales with `needed_count` (`offset=100, limit=100 -> >=180` screens)
    #    while respecting monkeypatched smaller caps (`MAX_HISTORY_SCROLLS = 2`):
    assert sch_utils._compute_history_max_scrolls(21) == 35
    assert sch_utils._compute_history_max_scrolls(101) >= 100
    assert sch_utils._compute_history_max_scrolls(201) >= 180
    assert scm_utils._compute_search_detail_max_scrolls(21) >= 25
    assert scm_utils._compute_search_detail_max_scrolls(201) >= 180

    # 2. High-volume single-day timeline (`>40` screens, `210` items total) returns a full
    #    100-item page at `offset=100, limit=100` (`has_more=True, next_offset=200`), NOT 15 or 0!
    base_lay = sch_utils.detect_per_chat_history_layout(Image.new("RGB", (562, 640), (25, 25, 25)))
    frame_idx = {"i": 0}

    def _make_distinct_frame(idx: int) -> WindowSnapshot:
        im = Image.new("RGB", (562, 640), (25, 25, 25))
        dr = ImageDraw.Draw(im)
        # Unique pixel block inside `sig_area` so every scroll frame has a distinct signature:
        bx = 40 + (idx * 37) % 420
        by = 200 + (idx * 29) % 360
        dr.rectangle((bx, by, bx + 44, by + 24), fill=(180 + (idx % 60), 190, 210))
        for ry in (196, 268, 340, 412):
            dr.rectangle((86, ry, 280, ry + 16), fill=(230, 230, 230))
        return make_snapshot(im, window_id=501, title='Chat history of "BusyGroup"(99)')

    def _ocr_four_per_frame(_sn: WindowSnapshot, _la: Rect, **_kw: Any) -> list[OCRTextBox]:
        k = frame_idx["i"] * 4
        if k >= 210:
            return [_box("2026-12-28", Rect(23.0, 150.0, 88.0, 18.0))]
        out = [_box("2026-12-27", Rect(23.0, 150.0, 88.0, 18.0))]
        for j, ry in enumerate((196.0, 268.0, 340.0, 412.0)):
            if k + j >= 210:
                break
            hh = 8 + ((k + j) // 60)
            mm = (k + j) % 60
            out.extend(
                [
                    _box(f"User{k + j}", Rect(86.0, ry, 64.0, 16.0)),
                    _box(f"{hh:02d}:{mm:02d}", Rect(486.0, ry, 42.0, 16.0)),
                    _box(f"msg-payload-{k + j}", Rect(86.0, ry + 24.0, 180.0, 16.0)),
                ]
            )
        return out

    monkeypatch.setattr(sch_utils.time, "sleep", lambda _s: None)
    with (
        patch.object(wx_vis, "ocr_region", side_effect=_ocr_four_per_frame),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
        patch.object(
            wx_ax,
            "post_scroll",
            side_effect=lambda *_a: frame_idx.__setitem__("i", frame_idx["i"] + 1),
        ),
    ):
        items_201, hit_end_201 = sch_utils._collect_date_timeline_oldest_first(
            pid=999,
            pwid=501,
            initial_snap=_make_distinct_frame(0),
            layout=base_lay,
            chat_label="BusyGroup",
            date_from=date(2026, 12, 27),
            eff_to=date(2026, 12, 27),
            today=date(2026, 12, 28),
            needed_count=201,
            capture_live_fn=lambda: _make_distinct_frame(frame_idx["i"]),
        )
    assert len(items_201) >= 201
    assert hit_end_201 is False
    assert len(items_201[100:200]) == 100

    # 3. When scroll cap IS hit (`MAX_HISTORY_SCROLLS = 2`, collecting 12 items for `limit=20, offset=0`),
    #    workflow marks `scan_truncated=True, has_more=False, next_offset=None` (never promising an empty next page):
    frame_idx["i"] = 0
    monkeypatch.setattr(sch_utils, "MAX_HISTORY_SCROLLS", 2)
    main_im = make_dark_wechat_window(960, 680)
    _paint_header_history_bubble_and_chevron(ImageDraw.Draw(main_im), 960 - 65, 26, (190, 190, 194))
    main_sn = make_snapshot(main_im, window_id=100, title="Weixin")
    main_ly = wx_vis.detect_main_window_layout(main_im)
    p_win_d = {"window_id": 501, "title": 'Chat history of "BusyGroup"(99)', "bounds": Rect(100, 100, 562, 640)}

    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value={"window_id": 100, "title": "Weixin", "bounds": main_sn.bounds}),
        patch.object(sch_utils, "_find_existing_per_chat_window", return_value=(p_win_d, "BusyGroup")),
        patch.object(sch_utils, "_reset_reused_per_chat_window", side_effect=lambda _p, _w, sn, *_a, **_kw: sn),
        patch.object(sch_utils, "_select_earliest_active_date_in_range", return_value=True),
        patch.object(sch_utils, "_is_per_chat_search_bar_unfiltered", return_value=False),
        patch.object(
            sch_utils,
            "_capture_live_per_chat_window",
            side_effect=lambda *_a, **_kw: (p_win_d, _make_distinct_frame(frame_idx["i"])),
        ),
        patch.object(wx_vis, "capture_window", side_effect=lambda *_a: _make_distinct_frame(frame_idx["i"])),
        patch.object(wx_vis, "ocr_region", side_effect=_ocr_four_per_frame),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
        patch.object(
            wx_ax,
            "post_scroll",
            side_effect=lambda *_a: frame_idx.__setitem__("i", frame_idx["i"] + 1),
        ),
    ):
        trunc_res = sch_utils.search_chat_history_workflow(
            chat_name="BusyGroup",
            category="all",
            query=None,
            date_from="2026-12-27",
            date_to="2026-12-27",
            limit=20,
            offset=0,
        )
    assert trunc_res["ok"] is True
    assert trunc_res["returned_count"] == 12
    assert trunc_res["has_more"] is False
    assert trunc_res["next_offset"] is None
    assert trunc_res["scan_truncated"] is True
    assert trunc_res["newest_scanned_date"] == "2026-12-27"
    _ = main_ly


def test_issue62_63_fast_path_bg_fallback_frame0_shortcut_and_date_bg_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import timedelta

    monkeypatch.setattr(sch_utils.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    main_im = make_dark_wechat_window(960, 680)
    main_sn = make_snapshot(main_im, window_id=100, title="Weixin")
    main_ly = wx_vis.detect_main_window_layout(main_im)
    main_win = {"window_id": 100, "title": "Weixin", "bounds": main_sn.bounds}

    p_im_0 = Image.new("RGB", (562, 640), (25, 25, 25))
    ImageDraw.Draw(p_im_0).rectangle((80, 196, 300, 220), fill=(220, 220, 220))
    p_im_1 = Image.new("RGB", (562, 640), (25, 25, 25))
    ImageDraw.Draw(p_im_1).rectangle((120, 310, 360, 340), fill=(195, 210, 225))
    p_sn_0 = make_snapshot(p_im_0, window_id=501, title='Chat history with "Leo"')
    p_sn_1 = make_snapshot(p_im_1, window_id=501, title='Chat history with "Leo"')
    p_win = {"window_id": 501, "title": 'Chat history with "Leo"', "bounds": p_sn_0.bounds}

    # 1. Issue #62-B: `_try_zero_switch_global_keyword_fast_path` hitting `search_interrupted`
    #    cleans up popups and falls back to Step 3 (`UniqueChatSearchMsgWindow` in background):
    dismissed_popups: list[bool] = []
    typed_queries: list[str] = []

    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(sch_utils, "_find_existing_per_chat_window", return_value=None),
        patch.object(
            wx_ax,
            "focus_and_type_search",
            side_effect=WeChatOperationError(
                "search_interrupted", "WeChat lost focus during global search"
            ),
        ),
        patch.object(
            wx_ax,
            "dismiss_search_popup_if_open",
            side_effect=lambda: dismissed_popups.append(True),
        ),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_sn_0, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(wx_ax, "click_screen_point"),
        patch.object(
            wx_ax,
            "paste_text",
            side_effect=lambda q, **_kw: typed_queries.append(q),
        ),
        patch.object(
            sch_utils,
            "_capture_live_per_chat_window",
            return_value=(p_win, p_sn_0),
        ),
        patch.object(
            wx_vis,
            "ocr_region",
            return_value=[
                _box("Leo", Rect(86.0, 196.0, 56.0, 16.0)),
                _box("14:20", Rect(486.0, 196.0, 42.0, 16.0)),
                _box("quarterly budget approved", Rect(86.0, 220.0, 210.0, 16.0)),
            ],
        ),
    ):
        kw_res = sch_utils.search_chat_history_workflow(
            chat_name="Leo",
            category="all",
            query="budget",
            limit=10,
            offset=0,
        )
    assert kw_res["ok"] is True
    assert kw_res["returned_count"] == 1
    assert kw_res["items"][0]["text"] == "quarterly budget approved"
    assert dismissed_popups == [True]
    assert typed_queries == ["budget"]

    # If Step 3 hits `history_window_unsupported` (e.g. Official Account without history window),
    # re-raise the original `search_interrupted` rather than masking it:
    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(sch_utils, "_find_existing_per_chat_window", return_value=None),
        patch.object(
            wx_ax,
            "focus_and_type_search",
            side_effect=WeChatOperationError(
                "search_interrupted", "WeChat lost focus during global search"
            ),
        ),
        patch.object(wx_ax, "dismiss_search_popup_if_open"),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "SomeFeed")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            side_effect=sch_utils.SearchChatHistoryError(
                "history_window_unsupported", "no per-chat history window"
            ),
        ),
    ):
        with pytest.raises(sch_utils.SearchChatHistoryError) as re_exc:
            sch_utils.search_chat_history_workflow(
                chat_name="SomeFeed", category="all", query="budget"
            )
    assert re_exc.value.error_code == "search_interrupted"

    # 2. Issue #63-B (Part 1): Frame-0 zero-popup date shortcut returns `oldest_first`
    #    without touching `_select_earliest_active_date_in_range` when Frame 0 proves `< parsed_from`:
    today_iso = date.today().isoformat()
    frame0_boxes = [
        _box("Leo", Rect(86.0, 180.0, 56.0, 16.0)),
        _box("14:20", Rect(486.0, 180.0, 42.0, 16.0)),
        _box("second message today", Rect(86.0, 204.0, 190.0, 16.0)),
        _box("Leo", Rect(86.0, 260.0, 56.0, 16.0)),
        _box("09:05", Rect(486.0, 260.0, 42.0, 16.0)),
        _box("first message today", Rect(86.0, 284.0, 190.0, 16.0)),
        _box("Leo", Rect(86.0, 340.0, 56.0, 16.0)),
        _box("Yesterday 22:10", Rect(446.0, 340.0, 82.0, 16.0)),
        _box("older message yesterday", Rect(86.0, 364.0, 190.0, 16.0)),
    ]
    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_sn_0, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(sch_utils, "_is_per_chat_search_bar_unfiltered", return_value=True),
        patch.object(wx_vis, "ocr_region", return_value=frame0_boxes),
        patch.object(
            sch_utils,
            "_select_earliest_active_date_in_range",
            side_effect=AssertionError("must not open date picker on Frame-0 proven range"),
        ),
    ):
        f0_res = sch_utils.search_chat_history_workflow(
            chat_name="Leo",
            category="all",
            date_from=today_iso,
            date_to=today_iso,
        )
    assert f0_res["ok"] is True
    assert f0_res["order"] == "oldest_first"
    assert [it["text"] for it in f0_res["items"]] == [
        "first message today",
        "second message today",
    ]

    # 3. Issue #63-B (Part 2): Multi-screen `date_picker_unavailable` falls back to background
    #    newest-first scan and reverses to `oldest_first` iff `fb_exhausted` is True:
    fb_step = {"i": 0}
    yest = date.today() - timedelta(days=1)
    two_days_ago = date.today() - timedelta(days=2)
    yest_slash = f"{yest.year}/{yest.month:02d}/{yest.day:02d}"
    older_slash = f"{two_days_ago.year}/{two_days_ago.month:02d}/{two_days_ago.day:02d}"

    def _fb_ocr(sn: WindowSnapshot, *_a: Any, **_kw: Any) -> list[OCRTextBox]:
        if sn is p_sn_0:
            return [
                _box("Leo", Rect(86.0, 188.0, 56.0, 16.0)),
                _box(yest_slash, Rect(462.0, 188.0, 68.0, 16.0)),
                _box("afternoon note", Rect(86.0, 212.0, 180.0, 16.0)),
            ]
        return [
            _box("Leo", Rect(86.0, 188.0, 56.0, 16.0)),
            _box(yest_slash, Rect(462.0, 188.0, 68.0, 16.0)),
            _box("morning note", Rect(86.0, 212.0, 180.0, 16.0)),
            _box("Leo", Rect(86.0, 280.0, 56.0, 16.0)),
            _box(older_slash, Rect(462.0, 280.0, 68.0, 16.0)),
            _box("two days ago cutoff", Rect(86.0, 304.0, 180.0, 16.0)),
        ]

    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_sn_0, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(sch_utils, "_is_per_chat_search_bar_unfiltered", return_value=True),
        patch.object(
            sch_utils,
            "_select_earliest_active_date_in_range",
            side_effect=sch_utils.SearchChatHistoryError(
                "date_picker_unavailable",
                "Clicked 'Date' tab, but WeChat's 'Select send date' dialog did not appear",
            ),
        ),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
        patch.object(
            wx_ax,
            "post_scroll",
            side_effect=lambda *_a: fb_step.__setitem__("i", 1),
        ),
        patch.object(
            sch_utils,
            "_capture_live_per_chat_window",
            side_effect=lambda *_a, **_kw: (
                p_win,
                p_sn_0 if fb_step["i"] == 0 else p_sn_1,
            ),
        ),
        patch.object(wx_vis, "ocr_region", side_effect=_fb_ocr),
    ):
        fb_res = sch_utils.search_chat_history_workflow(
            chat_name="Leo",
            category="all",
            date_from=yest.isoformat(),
            date_to=yest.isoformat(),
        )
    assert fb_res["ok"] is True
    assert fb_res["order"] == "oldest_first"
    assert [it["text"] for it in fb_res["items"]] == [
        "morning note",
        "afternoon note",
    ]

    # When scroll budget is exhausted before reaching `< parsed_from` (`fb_exhausted=False`),
    # workflow re-raises `date_picker_unavailable` instead of reversing an incomplete prefix:
    fb_step["i"] = 0
    with (
        patch.object(sch_utils, "MAX_HISTORY_SCROLLS", 0),
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_sn_0, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(sch_utils, "_is_per_chat_search_bar_unfiltered", return_value=True),
        patch.object(
            sch_utils,
            "_select_earliest_active_date_in_range",
            side_effect=sch_utils.SearchChatHistoryError(
                "date_picker_unavailable", "dialog did not appear"
            ),
        ),
        patch.object(
            sch_utils,
            "_capture_live_per_chat_window",
            return_value=(p_win, p_sn_0),
        ),
        patch.object(wx_vis, "ocr_region", side_effect=_fb_ocr),
    ):
        with pytest.raises(sch_utils.SearchChatHistoryError) as unexh_exc:
            sch_utils.search_chat_history_workflow(
                chat_name="Leo",
                category="all",
                date_from=yest.isoformat(),
                date_to=yest.isoformat(),
            )
    assert unexh_exc.value.error_code == "date_picker_unavailable"

    # 4. Live WeChat self-activation guard (`activate_on_enter=False`) wraps
    #    `_open_per_chat_history_window_from_open_chat` so `UniqueChatSearchMsgWindow`
    #    self-activation restores the user's prior frontmost app on exit:
    guard_calls: list[tuple[str, bool]] = []

    @contextmanager
    def _spy_fg_guard(_pid: Any, *, reason: str, activate_on_enter: bool = True, **_kw: Any) -> Any:
        guard_calls.append((reason, activate_on_enter))
        yield

    with (
        patch.object(wx_ax, "activate_wechat", return_value=888),
        patch.object(wx_ax, "is_live_wechat_pid", return_value=True),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(sch_utils, "require_foreground_session", side_effect=_spy_fg_guard),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_sn_0, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(sch_utils, "_is_per_chat_search_bar_unfiltered", return_value=True),
        patch.object(wx_vis, "ocr_region", return_value=frame0_boxes),
    ):
        g_res = sch_utils.search_chat_history_workflow(
            chat_name="Leo",
            category="all",
            date_from=today_iso,
            date_to=today_iso,
        )
    assert g_res["ok"] is True
    assert ("guard_per_chat_history_self_activation", False) in guard_calls

    # 5. Locked macOS screen (`is_macos_screen_locked=True`) skips 2.15s `'Date'` popup waits:
    #    - Completes in background when `fb_exhausted=True`
    #    - Surfaces `screen_locked=True` + unlock hint via MCP payload when `MAX_HISTORY_SCROLLS=0` (`fb_exhausted=False`)
    fb_step["i"] = 0
    with (
        patch.object(sch_utils, "is_macos_screen_locked", return_value=True),
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_sn_0, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(sch_utils, "_is_per_chat_search_bar_unfiltered", return_value=True),
        patch.object(sch_utils, "_get_calibrated_upward_sign", return_value=1),
        patch.object(
            wx_ax,
            "post_scroll",
            side_effect=lambda *_a: fb_step.__setitem__("i", 1),
        ),
        patch.object(
            sch_utils,
            "_capture_live_per_chat_window",
            side_effect=lambda *_a, **_kw: (
                p_win,
                p_sn_0 if fb_step["i"] == 0 else p_sn_1,
            ),
        ),
        patch.object(wx_vis, "ocr_region", side_effect=_fb_ocr),
    ):
        locked_ok = mcp_server.search_chat_history(
            chat_name="Leo",
            category="all",
            date_from=yest.isoformat(),
            date_to=yest.isoformat(),
        )
    assert locked_ok["ok"] is True
    assert [it["text"] for it in locked_ok["items"]] == [
        "morning note",
        "afternoon note",
    ]

    with (
        patch.object(sch_utils, "is_macos_screen_locked", return_value=True),
        patch.object(sch_utils, "MAX_HISTORY_SCROLLS", 0),
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            return_value=(p_win, p_sn_0, True, "Leo"),
        ),
        patch.object(sch_utils, "_close_per_chat_history_window"),
        patch.object(sch_utils, "_is_per_chat_search_bar_unfiltered", return_value=True),
        patch.object(
            sch_utils,
            "_capture_live_per_chat_window",
            return_value=(p_win, p_sn_0),
        ),
        patch.object(wx_vis, "ocr_region", side_effect=_fb_ocr),
    ):
        locked_err = mcp_server.search_chat_history(
            chat_name="Leo",
            category="all",
            date_from=yest.isoformat(),
            date_to=yest.isoformat(),
        )
    assert locked_err["ok"] is False
    assert locked_err["error_code"] == "date_picker_unavailable"
    assert locked_err.get("screen_locked") is True
    assert "locked" in locked_err["error"].lower()

    # 6. `fast_path_errors` re-raised when `history_window_unsupported` preserves
    #    both `screen_locked=True` and `hint` from `WeChatOperationError.to_error_fields()`:
    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Leo")),
        patch.object(
            wx_ax,
            "focus_and_type_search",
            side_effect=wx_ax.WeChatOperationError(
                "search_interrupted",
                "WeChat global search cannot open while the macOS screen is locked.",
                hint="Unlock the macOS screen (or disable screen auto-lock) and retry.",
                extra={"screen_locked": True},
            ),
        ),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            side_effect=sch_utils.SearchChatHistoryError(
                "history_window_unsupported",
                "Session has no per-chat history window.",
            ),
        ),
    ):
        fp_locked = mcp_server.search_chat_history(chat_name="Leo", query="invoice")
    assert fp_locked["ok"] is False
    assert fp_locked["error_code"] == "search_interrupted"
    assert fp_locked.get("screen_locked") is True
    assert "unlock" in str(fp_locked.get("hint") or "").lower()

    # Future `date_from > today` on an unsupported session (`"File Transfer"`) also
    # re-raises `fast_path_errors[0]` instead of swallowing `screen_locked` + `hint`:
    with (
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(main_win, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "File Transfer")),
        patch.object(
            sch_utils,
            "verify_chat_exists_zero_click",
            side_effect=wx_ax.WeChatOperationError(
                "search_interrupted",
                "WeChat global search cannot open while the macOS screen is locked.",
                hint="Unlock the macOS screen (or disable screen auto-lock) and retry.",
                extra={"screen_locked": True},
            ),
        ),
        patch.object(
            sch_utils,
            "_session_supports_per_chat_history_window",
            return_value=False,
        ),
    ):
        fp_future_locked = mcp_server.search_chat_history(
            chat_name="File Transfer",
            query="invoice",
            date_from="2099-01-01",
        )
    assert fp_future_locked["ok"] is False
    assert fp_future_locked["error_code"] == "search_interrupted"
    assert fp_future_locked.get("screen_locked") is True
    assert "unlock" in str(fp_future_locked.get("hint") or "").lower()


def test_ultra_wide_header_cropping_and_builtin_notification_main_pane_fallback() -> None:
    from datetime import date
    import wechat_mcp.fetch_messages_by_chat_utils as fm_utils

    # 1. Ultra-wide 1920x1039 header crops to <=620pt for normal titles and tiles for >600pt titles
    wide_im = Image.new("RGB", (1920, 1039), (30, 30, 31))
    wd = ImageDraw.Draw(wide_im)
    wd.rectangle((0, 0, 1919, 3), fill=(74, 74, 77))  # top bevel
    wd.rectangle((312, 16, 404, 34), fill=(230, 230, 234))
    wide_sn = WindowSnapshot(
        window_id=12,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 1920.0, 1039.0),
        cg_image=object(),
        image_1x=wide_im,
    )
    wide_hdr = Rect(300.0, 0.0, 1620.0, 52.0)
    seen_hdr_rects: list[Rect] = []

    def fake_hdr_ocr(_s: WindowSnapshot, reg: Rect | None = None) -> list[OCRTextBox]:
        assert reg is not None
        seen_hdr_rects.append(reg)
        return [OCRTextBox("Weixin Team", Rect(312.0, 16.0, 92.0, 18.0), 0.99)]

    with patch.object(wx_ax, "ocr_region", side_effect=fake_hdr_ocr):
        canon_t, cnt_t, _raw_t, _ed = wx_ax.extract_chat_title_count_and_edges_from_header(
            wide_sn, wide_hdr
        )
    assert canon_t == "Weixin Team" and cnt_t is None
    assert len(seen_hdr_rects) == 1
    assert seen_hdr_rects[0].width <= 620.0

    # 2. Built-in notification session ("Weixin Team") without history window falls back to
    #    read-only main-pane paging when category=="all", forward-filling timestamps across page seams!
    main_win = {"window_id": 100, "title": "Weixin", "bounds": Rect(0.0, 0.0, 1280.0, 820.0)}
    main_im = Image.new("RGB", (1280, 820), (30, 30, 31))
    main_sn = WindowSnapshot(100, "Weixin", main_win["bounds"], object(), main_im)
    main_ly = wx_vis.MainWindowLayout(
        window_size=(1280, 820),
        nav_rail=Rect(0.0, 0.0, 60.0, 820.0),
        sidebar_search_bar=Rect(60.0, 0.0, 240.0, 52.0),
        sidebar_list=Rect(60.0, 52.0, 240.0, 768.0),
        chat_pane=Rect(300.0, 0.0, 980.0, 820.0),
        chat_header=Rect(300.0, 0.0, 980.0, 52.0),
        message_area=Rect(300.0, 52.0, 980.0, 648.0),
        composer_area=Rect(300.0, 700.0, 980.0, 120.0),
    )

    page_calls: list[tuple[int, int, bool, bool]] = []

    def fake_fetch_page(
        limit: int = 50,
        offset: int = 0,
        max_scrolls: int | None = None,
        expand_forwarded: bool = True,
        transcribe_voice: bool = True,
    ) -> dict[str, Any]:
        page_calls.append((limit, offset, expand_forwarded, transcribe_voice))
        if offset == 0:
            # Page 0: newest 2 messages, first one missing divider (divider sits on Page 1!)
            return {
                "messages": [
                    {"sender": "UNKNOWN", "text": "Login security alert B"},
                    {"sender": "UNKNOWN", "time": "12:15", "text": "Today login notice"},
                ],
                "returned_count": 2,
                "offset": 0,
                "limit": limit,
                "has_more": True,
                "next_offset": 2,
            }
        return {
            "messages": [
                {"sender": "UNKNOWN", "time": "10/10 09:00", "text": "Older October card"},
                {"sender": "UNKNOWN", "time": "11/29 10:39", "text": "Login security alert A"},
            ],
            "returned_count": 2,
            "offset": offset,
            "limit": limit,
            "has_more": False,
            "next_offset": None,
        }

    class _FixedDate(date):
        @classmethod
        def today(cls) -> _FixedDate:
            return cls(2026, 12, 29)

    with (
        patch.object(sch_utils, "date", _FixedDate),
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(999, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Weixin Team")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            side_effect=sch_utils.SearchChatHistoryError(
                "history_window_unsupported",
                "Session 'Weixin Team' has no per-chat history window.",
                {"chat_name": "Weixin Team"},
            ),
        ),
        patch.object(fm_utils, "fetch_messages_page", side_effect=fake_fetch_page),
    ):
        fb_res = mcp_server.search_chat_history(
            chat_name="Weixin Team",
            category="all",
            query=None,
            date_from="2026-11-29",
            date_to="2026-11-29",
            limit=20,
        )
        cat_files_err = mcp_server.search_chat_history(
            chat_name="Weixin Team",
            category="files",
        )

    assert fb_res["ok"] is True
    assert fb_res["source"] == "main_chat_pane"
    assert fb_res["order"] == "oldest_first"
    # Both "Login security alert A" (on Page 1) AND "Login security alert B" (on Page 0 via seam forward-fill!)
    assert [it["text"] for it in fb_res["items"]] == [
        "Login security alert A",
        "Login security alert B",
    ]
    assert all(it["sender"] == "Weixin Team" and it["date"] == "2026-11-29" for it in fb_res["items"])
    assert all(ef is False and tv is False for _l, _o, ef, tv in page_calls)
    assert cat_files_err["ok"] is False
    assert cat_files_err["error_code"] == "history_window_unsupported"

    # 3. >600pt ultra-long header tiling (both clean blank-column split and overlap dedup + member count)
    long_im = Image.new("RGB", (1920, 1039), (30, 30, 31))
    ld = ImageDraw.Draw(long_im)
    ld.rectangle((0, 0, 1919, 3), fill=(74, 74, 77))
    ld.rectangle((312, 16, 760, 34), fill=(232, 232, 235))
    ld.rectangle((774, 16, 932, 34), fill=(232, 232, 235))
    long_sn = WindowSnapshot(13, "Weixin", Rect(0.0, 0.0, 1920.0, 1039.0), object(), long_im)

    def fake_long_hdr_ocr(_s: WindowSnapshot, reg: Rect | None = None) -> list[OCRTextBox]:
        assert reg is not None
        if reg.x < 400.0:
            return [
                OCRTextBox(
                    "International Distributed Systems Research",
                    Rect(312.0, 16.0, 448.0, 18.0),
                    0.99,
                )
            ]
        return [
            OCRTextBox(
                "Research Collaboration (42)",
                Rect(690.0, 16.0, 242.0, 18.0),
                0.99,
            )
        ]

    with patch.object(wx_ax, "ocr_region", side_effect=fake_long_hdr_ocr):
        c_long, cnt_long, _raw_l, _ = wx_ax.extract_chat_title_count_and_edges_from_header(
            long_sn, wide_hdr
        )
    assert c_long == "International Distributed Systems Research Collaboration"
    assert cnt_long == 42

    # 4. Cmd+F popup right-edge title tail & WeCom `@Org` merge vs real timestamp filtering
    pop_im = Image.new("RGB", (368, 296), (36, 36, 38))
    for rx0, ry0, rw0 in ((68, 48, 204), (278, 48, 44), (68, 112, 202), (276, 112, 70)):
        ImageDraw.Draw(pop_im).rectangle((rx0, ry0, rx0 + rw0, ry0 + 15), fill=(232, 232, 235))
    ImageDraw.Draw(pop_im).rectangle((296, 176, 352, 189), fill=(122, 122, 126))
    ImageDraw.Draw(pop_im).rectangle((68, 176, 168, 191), fill=(232, 232, 235))
    pop_sn = WindowSnapshot(55, "", Rect(100.0, 80.0, 368.0, 296.0), object(), pop_im)
    pop_entries = wx_ax.extract_search_entries_from_popup(
        pop_sn,
        ocr_boxes=[
            OCRTextBox("25fall Duke Engineering", Rect(68.0, 48.0, 204.0, 15.0), 0.99),
            OCRTextBox("Group", Rect(278.0, 48.0, 44.0, 15.0), 0.99),
            OCRTextBox("Lightcourse课程顾…", Rect(68.0, 112.0, 202.0, 15.0), 0.99),
            OCRTextBox("@联课科技", Rect(276.0, 112.0, 70.0, 15.0), 0.98),
            OCRTextBox("Project Archive", Rect(68.0, 176.0, 100.0, 15.0), 0.99),
            OCRTextBox("Yesterday", Rect(296.0, 176.0, 56.0, 13.0), 0.97),
        ],
    )
    assert [e.text for e in pop_entries] == [
        "25fall Duke Engineering Group",
        "Lightcourse课程顾…@联课科技",
        "Project Archive",
    ]

    # 5. Deep offset>250 & date_to-only truncation in main-pane fallback + composer-less Weixin Pay
    def fake_deep_pages(
        limit: int = 50,
        offset: int = 0,
        max_scrolls: int | None = None,
        expand_forwarded: bool = True,
        transcribe_voice: bool = True,
    ) -> dict[str, Any]:
        total = 300
        rem = max(0, min(limit, total - offset))
        # Chronological within slice: oldest -> newest; offset=0 is newest 50 (idx 250..299)
        start_idx = total - offset - rem
        msgs = [
            {
                "sender": "UNKNOWN",
                "time": "12/20 10:00" if start_idx >= 50 else "11/15 09:00",
                "text": f"card-{i}",
            }
            for i in range(start_idx, start_idx + rem)
        ]
        more = (offset + rem) < total
        return {
            "messages": msgs,
            "returned_count": len(msgs),
            "offset": offset,
            "limit": limit,
            "has_more": more,
            "next_offset": (offset + rem) if more else None,
        }

    no_comp_ly = wx_vis.MainWindowLayout(
        window_size=(1280, 820),
        nav_rail=Rect(0.0, 0.0, 60.0, 820.0),
        sidebar_search_bar=Rect(60.0, 0.0, 240.0, 52.0),
        sidebar_list=Rect(60.0, 52.0, 240.0, 768.0),
        chat_pane=Rect(300.0, 0.0, 980.0, 820.0),
        chat_header=None,
        message_area=None,
        composer_area=None,
    )

    with (
        patch.object(sch_utils, "date", _FixedDate),
        patch.object(wx_ax, "activate_wechat", return_value=999),
        patch.object(wx_vis, "find_main_wechat_window", return_value=main_win),
        patch.object(wx_vis, "list_wechat_windows", return_value=[main_win]),
        patch.object(
            wx_ax, "get_or_capture_main_window", return_value=(999, main_sn, main_ly)
        ),
        patch.object(wx_ax, "can_reuse_open_chat", return_value=(True, "Weixin Team")),
        patch.object(
            sch_utils,
            "_open_per_chat_history_window_from_open_chat",
            side_effect=sch_utils.SearchChatHistoryError(
                "history_window_unsupported",
                "No history window.",
                {"chat_name": "Weixin Team"},
            ),
        ),
        patch.object(fm_utils, "fetch_messages_page", side_effect=fake_deep_pages),
    ):
        deep_p = mcp_server.search_chat_history(
            chat_name="Weixin Team", category="all", limit=20, offset=250
        )
        dto_only = mcp_server.search_chat_history(
            chat_name="Weixin Team", category="all", date_to="2026-11-30", limit=20
        )
    assert deep_p["ok"] is True and deep_p["returned_count"] == 20
    assert dto_only["ok"] is True and dto_only.get("scan_truncated") is True

    with (
        patch.object(wx_ax, "get_or_capture_main_window", return_value=(999, main_sn, no_comp_ly)),
        patch.object(wx_ax, "extract_chat_title_from_header", return_value="Weixin Pay"),
        patch.object(sch_utils, "_find_existing_per_chat_window", return_value=None),
    ):
        with pytest.raises(sch_utils.SearchChatHistoryError) as wxpay_exc:
            sch_utils._open_per_chat_history_window_from_open_chat(
                999, 100, "Weixin Pay", main_bounds=main_win["bounds"]
            )
    assert wxpay_exc.value.error_code == "history_window_unsupported"














