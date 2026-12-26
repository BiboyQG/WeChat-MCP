from __future__ import annotations

from datetime import date
from typing import Any
from unittest.mock import patch

from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot
from wechat_mcp import mcp_server
import wechat_mcp.chat_history_dates as ch_dates
import wechat_mcp.chat_title_utils as ct_utils
from wechat_mcp.chat_title_utils import EmojiEdgeFlags
import wechat_mcp.forward_message_by_chat_utils as fmbc_utils
import wechat_mcp.get_chat_info_utils as gci_utils
import wechat_mcp.list_recent_chats_utils as lrc_utils
import wechat_mcp.search_chat_history_utils as sch_utils
import wechat_mcp.wechat_accessibility as wx_ax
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


