from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

import wechat_mcp.wechat_accessibility as wx_ax
from conftest import make_snapshot, paint_text_box
from wechat_mcp.reply_to_messages_by_chat_utils import compute_composer_input_point
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def test_normalize_chat_title() -> None:
    assert wx_ax._normalize_chat_title("Research Group (23)") == "Research Group"
    assert wx_ax._normalize_chat_title("家庭群（8）") == "家庭群"
    assert wx_ax._normalize_chat_title("  Alice  ") == "Alice"


def test_extract_chat_title_from_header_ignores_right_icons(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img = Image.new("RGB", (1080, 720), (30, 30, 31))
    header = Rect(300.0, 0.0, 780.0, 52.0)

    title_part1 = Rect(316.0, 19.0, 70.0, 16.0)
    title_count = Rect(392.0, 19.0, 36.0, 16.0)
    right_dots = Rect(1030.0, 20.0, 22.0, 12.0)
    paint_text_box(img, title_part1, (228, 228, 230))
    paint_text_box(img, title_count, (228, 228, 230))
    paint_text_box(img, right_dots, (180, 180, 180))

    snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(1920.0, -367.0, 1080.0, 720.0),
        cg_image=None,
        image_1x=img,
    )

    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap, _region: [
            OCRTextBox("AI Lab", title_part1, 0.95),
            OCRTextBox("(42)", title_count, 0.95),
            OCRTextBox("...", right_dots, 0.50),
        ],
    )
    assert wx_ax.extract_chat_title_from_header(snap, header) == "AI Lab"


def test_extract_sidebar_chat_targets_skips_previews_and_timestamps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img = Image.new("RGB", (1080, 900), (47, 47, 48))
    sidebar = Rect(60.0, 52.0, 240.0, 848.0)

    r_alice_title = Rect(116.0, 68.0, 50.0, 14.0)
    r_alice_time = Rect(258.0, 70.0, 32.0, 11.0)
    # Even if preview contains bright yellow emoji, dy = 22pt < 38pt skips it!
    r_alice_preview = Rect(116.0, 90.0, 150.0, 14.0)

    r_bob_title = Rect(116.0, 134.0, 60.0, 14.0)
    r_bob_preview = Rect(116.0, 155.0, 140.0, 14.0)

    paint_text_box(img, r_alice_title, (228, 228, 230))
    paint_text_box(img, r_alice_time, (124, 124, 127))
    paint_text_box(img, r_alice_preview, (245, 221, 86))
    paint_text_box(img, r_bob_title, (228, 228, 230))
    paint_text_box(img, r_bob_preview, (124, 124, 127))

    snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(1920.0, -367.0, 1080.0, 900.0),
        cg_image=None,
        image_1x=img,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap, _region: [
            OCRTextBox("Alice", r_alice_title, 0.9),
            OCRTextBox("14:20", r_alice_time, 0.8),
            OCRTextBox("Bob", r_alice_preview, 0.9),
            OCRTextBox("Project Team", r_bob_title, 0.95),
            OCRTextBox("See you tomorrow", r_bob_preview, 0.8),
        ],
    )

    targets = wx_ax.extract_sidebar_chat_targets(snap, sidebar)
    assert list(targets.keys()) == ["Alice", "Project Team"]
    assert targets["Alice"].screen_x == pytest.approx(1920.0 + 116.0 + 25.0)
    assert targets["Alice"].screen_y == pytest.approx(-367.0 + 68.0 + 7.0)

    # Collapsed 76pt avatar-only sidebar (500x444 minimum window) returns {} without OCR
    collapsed_sidebar = Rect(60.0, 52.0, 76.0, 392.0)
    assert wx_ax.extract_sidebar_chat_targets(snap, collapsed_sidebar) == {}


def test_search_popup_parsing_and_exact_matching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    popup_img = Image.new("RGB", (368, 900), (42, 42, 44))

    hdr_contacts = Rect(36.0, 20.0, 52.0, 11.0)
    row_c1 = Rect(79.0, 66.0, 82.0, 14.0)
    view_all_c = Rect(34.0, 120.0, 72.0, 12.0)

    hdr_groups = Rect(35.0, 160.0, 74.0, 14.0)
    row_g1 = Rect(79.0, 205.0, 90.0, 15.0)
    row_g1_sub = Rect(79.0, 228.0, 210.0, 12.0)

    hdr_features = Rect(34.0, 280.0, 54.0, 14.0)
    row_ft = Rect(78.0, 325.0, 86.0, 14.0)
    # Feature item named 'Official Accounts' at x=79 bright white must NOT overwrite header!
    row_oa_item = Rect(79.0, 390.0, 113.0, 14.0)

    for r in (hdr_contacts, hdr_groups, hdr_features):
        paint_text_box(popup_img, r, (118, 118, 122))
    paint_text_box(popup_img, view_all_c, (122, 135, 159))
    for r in (row_c1, row_g1, row_ft, row_oa_item):
        paint_text_box(popup_img, r, (224, 224, 228))
    paint_text_box(popup_img, row_g1_sub, (28, 141, 88))

    popup_snap = WindowSnapshot(
        window_id=99,
        title="",
        bounds=Rect(1968.0, -332.0, 368.0, 900.0),
        cg_image=None,
        image_1x=popup_img,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap: [
            OCRTextBox("Contacts", hdr_contacts, 1.0),
            OCRTextBox("Alice Wang", row_c1, 0.9),
            OCRTextBox("View AII（18）", view_all_c, 0.9),
            OCRTextBox("Group Chats", hdr_groups, 1.0),
            OCRTextBox("Lab Sync", row_g1, 0.9),
            OCRTextBox("Include:Alice", row_g1_sub, 0.9),
            OCRTextBox("Features", hdr_features, 1.0),
            OCRTextBox("File Transfer", row_ft, 1.0),
            OCRTextBox("Official Accounts", row_oa_item, 1.0),
        ],
    )

    entries = wx_ax.extract_search_entries_from_popup(popup_snap)
    candidates = wx_ax._summarize_search_candidates(entries)
    assert candidates == {
        "contacts": ["Alice Wang"],
        "group_chats": ["Lab Sync"],
    }
    assert wx_ax.is_view_all_text("View AII（18）")
    assert wx_ax.is_view_all_text("View AlI(204)")

    assert wx_ax._find_exact_match_in_entries(entries, "Alice Wang") is not None
    assert wx_ax._find_exact_match_in_entries(entries, "Lab Sync") is not None
    assert wx_ax._find_exact_match_in_entries(entries, "File Transfer") is not None
    assert wx_ax._find_exact_match_in_entries(entries, "Official Accounts") is None


@pytest.mark.parametrize(
    "composer_rect",
    [
        Rect(300.0, 1680.0, 780.0, 199.0),  # Tall portrait composer
        Rect(250.0, 465.0, 470.0, 95.0),    # Compact laptop composer
        Rect(420.0, 900.0, 1500.0, 300.0),  # Ultrawide expanded composer
    ],
)
def test_compute_composer_input_point_avoids_bottom_toolbar(
    composer_rect: Rect,
) -> None:
    lx, ly = compute_composer_input_point(composer_rect)
    assert composer_rect.x + 20.0 <= lx <= composer_rect.right - 20.0
    # Must stay strictly above the bottom 44pt icon toolbar strip!
    assert composer_rect.y + 12.0 <= ly <= composer_rect.bottom - 48.0


def test_sidebar_filters_unread_badges_avatars_and_merges_jittered_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img = Image.new("RGB", (1080, 900), (47, 47, 48))
    sidebar = Rect(60.0, 52.0, 240.0, 848.0)

    # Unread red-dot numeric badge at x=98 (inside avatar column < 60+48=108) + avatar text at x=76
    badge_rect = Rect(98.0, 61.0, 14.0, 12.0)
    avatar_txt = Rect(76.0, 64.0, 18.0, 12.0)
    alice_rect = Rect(116.0, 68.0, 44.0, 14.0)
    compound_time = Rect(200.0, 70.0, 88.0, 11.0)

    # Multi-word title where 2nd word 'Group' has slightly smaller y (134 vs 136)
    word_my = Rect(116.0, 136.0, 24.0, 13.0)
    word_group = Rect(145.0, 134.0, 46.0, 15.0)
    weekday_time = Rect(248.0, 136.0, 42.0, 11.0)

    for r in (badge_rect, avatar_txt, alice_rect, word_my, word_group):
        paint_text_box(img, r, (235, 235, 235))
    for r in (compound_time, weekday_time):
        paint_text_box(img, r, (124, 124, 127))

    snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 1080.0, 900.0),
        cg_image=None,
        image_1x=img,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap, _region: [
            OCRTextBox("12", badge_rect, 1.0),
            OCRTextBox("AI", avatar_txt, 1.0),
            OCRTextBox("Alice", alice_rect, 1.0),
            OCRTextBox("Yesterday 19:39", compound_time, 0.9),
            OCRTextBox("Group", word_group, 1.0),
            OCRTextBox("my", word_my, 1.0),
            OCRTextBox("Sunday", weekday_time, 0.9),
        ],
    )

    targets = wx_ax.extract_sidebar_chat_targets(snap, sidebar)
    assert list(targets.keys()) == ["Alice", "my Group"]


def test_sidebar_preserves_sun_and_monday_names_in_title_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    img = Image.new("RGB", (1080, 900), (47, 47, 48))
    sidebar = Rect(60.0, 52.0, 240.0, 848.0)

    r_sun = Rect(116.0, 68.0, 28.0, 14.0)
    r_wei = Rect(149.0, 68.0, 28.0, 14.0)
    r_time = Rect(248.0, 70.0, 42.0, 11.0)
    r_alice = Rect(116.0, 134.0, 36.0, 14.0)
    r_alice_sun = Rect(156.0, 134.0, 26.0, 14.0)

    for r in (r_sun, r_wei, r_alice, r_alice_sun):
        paint_text_box(img, r, (235, 235, 235))
    paint_text_box(img, r_time, (124, 124, 127))

    snap = WindowSnapshot(
        window_id=1,
        title="Weixin",
        bounds=Rect(0.0, 0.0, 1080.0, 900.0),
        cg_image=None,
        image_1x=img,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap, _region: [
            OCRTextBox("Sun", r_sun, 1.0),
            OCRTextBox("Wei", r_wei, 1.0),
            OCRTextBox("Sunday", r_time, 0.9),
            OCRTextBox("Alice", r_alice, 1.0),
            OCRTextBox("Sun", r_alice_sun, 1.0),
        ],
    )

    targets = wx_ax.extract_sidebar_chat_targets(snap, sidebar)
    assert list(targets.keys()) == ["Sun Wei", "Alice Sun"]


def test_search_popup_cross_x65_split_header_and_jittered_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    popup_img = Image.new("RGB", (368, 400), (42, 42, 44))
    # Split 'Group' (x=35) and 'Chats' (x=76) across x=65
    hdr_part1 = Rect(35.0, 20.0, 36.0, 13.0)
    hdr_part2 = Rect(75.0, 19.5, 36.0, 13.0)
    # Split 'alice' (y=68) and 'Wang' (y=66)
    name_part1 = Rect(79.0, 68.0, 32.0, 13.0)
    name_part2 = Rect(116.0, 66.0, 40.0, 15.0)
    # Split 'View' (x=34) and 'All(18)' (x=66)
    va_part1 = Rect(34.0, 120.0, 28.0, 12.0)
    va_part2 = Rect(66.0, 120.0, 44.0, 12.0)

    for r in (hdr_part1, hdr_part2):
        paint_text_box(popup_img, r, (118, 118, 122))
    for r in (name_part1, name_part2):
        paint_text_box(popup_img, r, (224, 224, 228))
    for r in (va_part1, va_part2):
        paint_text_box(popup_img, r, (122, 135, 159))

    popup_snap = WindowSnapshot(
        window_id=99,
        title="",
        bounds=Rect(100.0, 100.0, 368.0, 400.0),
        cg_image=None,
        image_1x=popup_img,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap: [
            OCRTextBox("Group", hdr_part1, 1.0),
            OCRTextBox("Chats", hdr_part2, 1.0),
            OCRTextBox("Wang", name_part2, 1.0),
            OCRTextBox("alice", name_part1, 1.0),
            OCRTextBox("View", va_part1, 1.0),
            OCRTextBox("All(18)", va_part2, 1.0),
        ],
    )

    entries = wx_ax.extract_search_entries_from_popup(popup_snap)
    assert entries[0].is_header and entries[0].text == "Group Chats"
    assert entries[1].text == "alice Wang"
    assert entries[2].is_view_all


def test_search_scrolling_retains_scrolled_off_sections_and_expands_delayed_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def entry(text: str, y: float, header: bool = False, view_all: bool = False) -> wx_ax.SearchEntry:
        target = wx_ax.ScreenTarget(100.0, y, Rect(79.0, y, 80.0, 14.0), text)
        return wx_ax.SearchEntry(target, text, y, is_header=header, is_view_all=view_all)

    # Frame sequence (1-to-1 with real UI changes, zero redundant stagnant re-captures):
    # 0 (initial compact): Contacts header + C1 + View All (clicks Contacts View All)
    # 1 (after clicking Contacts View All): Contacts expanded at top; Group Chats not visible yet
    # 2 (after 1st downward scroll): Contacts header scrolled off top; C10, C11 above Group Chats + View All
    # 3 (after clicking Group Chats View All): C11 + Group Chats header + G1, G2
    # 4 (after 2nd downward scroll): Group Chats header scrolled off top; 'More' row + 'Target Group'
    frames = [
        [entry("Contacts", 20.0, header=True), entry("C1", 65.0), entry("View All(15)", 115.0, view_all=True)],
        [entry("Contacts", 20.0, header=True), entry("C1", 65.0), entry("C2", 130.0)],
        [
            entry("C10", 40.0),
            entry("C11", 95.0),
            entry("Group Chats", 150.0, header=True),
            entry("G1", 195.0),
            entry("View All(20)", 245.0, view_all=True),
        ],
        [
            entry("C11", 40.0),
            entry("Group Chats", 95.0, header=True),
            entry("G1", 145.0),
            entry("G2", 205.0),
        ],
        [
            entry("G2", 35.0),
            entry("More", 85.0, header=False),  # Group literally named 'More', NOT a header!
            entry("Target Group", 135.0),
            entry("Chat History", 195.0, header=True),
            entry("Target Group", 240.0),
        ],
    ]
    frame_idx = {"i": 0}
    clicked: list[str] = []

    monkeypatch.setattr(
        wx_ax,
        "get_search_list",
        lambda timeout=2.5: {"window_id": 99, "bounds": Rect(0, 0, 368, 300)},
    )

    def fake_collect(_sl: object) -> list[wx_ax.SearchEntry]:
        idx = min(frame_idx["i"], len(frames) - 1)
        frame_idx["i"] += 1
        return frames[idx]

    monkeypatch.setattr(wx_ax, "_collect_search_entries", fake_collect)
    monkeypatch.setattr(wx_ax, "click_element_center", lambda el: clicked.append(el.text))
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda **_kw: 1)
    monkeypatch.setattr(wx_ax, "post_scroll", lambda _c, _d: None)
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    matched_title, candidates = wx_ax._select_contact_from_search_results("Target Group")
    assert matched_title == "Target Group"
    assert frame_idx["i"] == len(frames)
    assert clicked == ["View All(15)", "View All(20)", "Target Group"]
    assert "C10" in candidates["contacts"]
    assert "C11" in candidates["contacts"]
    assert "More" in candidates["group_chats"]
    assert "Target Group" in candidates["group_chats"]


def test_search_miss_collects_initial_popup_once_before_first_scroll(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def entry(text: str, y: float, header: bool = False) -> wx_ax.SearchEntry:
        target = wx_ax.ScreenTarget(100.0, y, Rect(79.0, y, 80.0, 14.0), text)
        return wx_ax.SearchEntry(target, text, y, is_header=header)

    static_entries = [entry("Contacts", 20.0, header=True), entry("Alice", 65.0)]
    events: list[str] = []

    monkeypatch.setattr(
        wx_ax,
        "get_search_list",
        lambda timeout=2.5: {"window_id": 99, "bounds": Rect(0, 0, 368, 300)},
    )
    monkeypatch.setattr(
        wx_ax,
        "_collect_search_entries",
        lambda _sl: (events.append("collect") or static_entries),
    )
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda **_kw: 1)
    monkeypatch.setattr(wx_ax, "post_scroll", lambda _c, _d: events.append("scroll"))
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    matched_title, candidates = wx_ax._select_contact_from_search_results("Nonexistent")
    assert matched_title is None
    assert candidates == {"contacts": ["Alice"], "group_chats": []}
    # Initial popup must be captured/OCR'd once before the first scroll, not 4 times.
    assert events[:2] == ["collect", "scroll"]


def test_pasteboard_snapshot_and_restore_preserves_empty_and_binary() -> None:
    import AppKit

    pb = AppKit.NSPasteboard.pasteboardWithUniqueName()
    try:
        # 1. Empty pasteboard must remain empty after restore
        pb.clearContents()
        saved_empty = wx_ax._snapshot_pasteboard(pb)
        pb.setString_forType_("temporary secret", AppKit.NSPasteboardTypeString)
        wx_ax._restore_pasteboard(pb, saved_empty)
        assert pb.stringForType_(AppKit.NSPasteboardTypeString) is None
        assert len(pb.pasteboardItems() or []) == 0

        # 2. Binary PNG item must survive intact without leaking pasted text
        pb.clearContents()
        png_bytes = b"\x89PNG\r\n\x1a\nfake_image_payload"
        ns_data = AppKit.NSData.dataWithBytes_length_(png_bytes, len(png_bytes))
        pb.setData_forType_(ns_data, AppKit.NSPasteboardTypePNG)
        saved_png = wx_ax._snapshot_pasteboard(pb)

        pb.clearContents()
        pb.setString_forType_("temporary reply", AppKit.NSPasteboardTypeString)
        wx_ax._restore_pasteboard(pb, saved_png)

        assert pb.stringForType_(AppKit.NSPasteboardTypeString) is None
        restored_data = pb.dataForType_(AppKit.NSPasteboardTypePNG)
        assert restored_data is not None
        assert bytes(restored_data) == png_bytes
    finally:
        pb.releaseGlobally()


def test_dismiss_search_popup_if_open_closes_collapsed_54pt_search_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    class FakeApp:
        def processIdentifier(self) -> int:
            return 44162

    fake_appkit = SimpleNamespace(
        NSRunningApplication=SimpleNamespace(
            runningApplicationsWithBundleIdentifier_=lambda _bid: [FakeApp()]
        )
    )
    monkeypatch.setattr(wx_ax, "AppKit", fake_appkit)
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": Rect(1952.0, 122.0, 500.0, 444.0)},
    )
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    open_state = {"height": 54.0}
    seen_min_heights: list[float] = []
    escapes: list[int] = []

    def fake_find_popup(_pid: int, _bounds: Rect, min_height: float = 85.0):
        seen_min_heights.append(min_height)
        if open_state["height"] >= min_height:
            return {
                "window_id": 77,
                "bounds": Rect(2012.0, 122.0, 368.0, open_state["height"]),
            }
        return None

    def fake_escape() -> None:
        escapes.append(1)
        open_state["height"] = 0.0

    monkeypatch.setattr(wx_ax, "find_search_popup_window", fake_find_popup)
    monkeypatch.setattr(wx_ax, "press_escape", fake_escape)

    wx_ax.dismiss_search_popup_if_open()
    assert escapes == [1]
    assert seen_min_heights == [40.0, 40.0]


def test_light_mode_and_chinese_ui_header_sidebar_and_search_popup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Light Mode + Chinese chat header ('科研讨论组（18）')
    main_img = Image.new("RGB", (964, 741), (250, 250, 250))
    draw = ImageDraw.Draw(main_img)
    draw.rectangle((60, 52, 299, 740), fill=(230, 230, 232))
    draw.rectangle((300, 0, 963, 51), fill=(247, 247, 247))

    header = Rect(300.0, 0.0, 664.0, 51.0)
    hdr_title = Rect(316.0, 18.0, 88.0, 16.0)
    hdr_count = Rect(408.0, 18.0, 38.0, 16.0)
    paint_text_box(main_img, hdr_title, (33, 33, 35))
    paint_text_box(main_img, hdr_count, (33, 33, 35))

    # 2. Light Mode + Chinese sidebar rows with Chinese timestamps & dim gray previews
    sidebar = Rect(60.0, 52.0, 240.0, 689.0)
    ft_title = Rect(116.0, 68.0, 84.0, 15.0)
    ft_time = Rect(236.0, 70.0, 54.0, 12.0)
    ft_preview = Rect(116.0, 90.0, 140.0, 13.0)

    grp_title = Rect(116.0, 134.0, 72.0, 15.0)
    grp_time = Rect(244.0, 136.0, 46.0, 12.0)
    grp_preview = Rect(116.0, 156.0, 130.0, 13.0)

    date_title = Rect(116.0, 200.0, 64.0, 15.0)
    date_time = Rect(238.0, 202.0, 52.0, 12.0)

    for r in (ft_title, grp_title, date_title):
        paint_text_box(main_img, r, (35, 35, 37))
    for r in (ft_time, ft_preview, grp_time, grp_preview, date_time):
        paint_text_box(main_img, r, (165, 165, 168))

    main_snap = WindowSnapshot(
        window_id=1,
        title="微信",
        bounds=Rect(100.0, 50.0, 964.0, 741.0),
        cg_image=None,
        image_1x=main_img,
    )

    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap, region=None: (
            [
                OCRTextBox("科研讨论组", hdr_title, 0.98),
                OCRTextBox("（18）", hdr_count, 0.98),
            ]
            if region is not None and region.y < 10.0
            else [
                OCRTextBox("文件传输助手", ft_title, 0.99),
                OCRTextBox("昨天 19:39", ft_time, 0.95),
                OCRTextBox("[图片]", ft_preview, 0.92),
                OCRTextBox("科研讨论组", grp_title, 0.99),
                OCRTextBox("星期日", grp_time, 0.95),
                OCRTextBox("小明：收到", grp_preview, 0.92),
                OCRTextBox("张老师", date_title, 0.99),
                OCRTextBox("12月11日", date_time, 0.95),
            ]
        ),
    )

    assert wx_ax.extract_chat_title_from_header(main_snap, header) == "科研讨论组"
    targets = wx_ax.extract_sidebar_chat_targets(main_snap, sidebar)
    assert list(targets.keys()) == ["文件传输助手", "科研讨论组", "张老师"]

    # Cross-language File Transfer sidebar lookup: 'File Transfer' resolves to '文件传输助手'
    monkeypatch.setattr(wx_ax, "collect_chat_elements", lambda: targets)
    ft_target = wx_ax.find_chat_element_by_name("File Transfer")
    assert ft_target is not None and ft_target.text == "文件传输助手"

    # 3. Light Mode + Chinese search popup with dark shadow border on layer-3 window
    popup_img = Image.new("RGB", (368, 720), (249, 249, 249))
    pdraw = ImageDraw.Draw(popup_img)
    pdraw.rectangle((0, 0, 367, 14), fill=(0, 0, 0))  # outer window shadow strip

    hdr_contacts = Rect(35.0, 26.0, 42.0, 13.0)
    row_c1 = Rect(79.0, 68.0, 56.0, 15.0)
    view_all_c = Rect(35.0, 118.0, 78.0, 13.0)

    hdr_groups = Rect(35.0, 162.0, 30.0, 13.0)
    row_g1 = Rect(79.0, 204.0, 74.0, 15.0)
    row_g1_sub = Rect(79.0, 226.0, 120.0, 12.0)

    hdr_features = Rect(35.0, 276.0, 30.0, 13.0)
    row_ft = Rect(79.0, 318.0, 88.0, 15.0)

    hdr_oa = Rect(35.0, 372.0, 44.0, 13.0)
    row_oa = Rect(79.0, 414.0, 88.0, 15.0)

    for r in (hdr_contacts, hdr_groups, hdr_features, hdr_oa):
        paint_text_box(popup_img, r, (166, 166, 168))
    paint_text_box(popup_img, view_all_c, (87, 107, 149))
    for r in (row_c1, row_g1, row_ft, row_oa):
        paint_text_box(popup_img, r, (32, 32, 34))
    paint_text_box(popup_img, row_g1_sub, (150, 150, 152))

    popup_snap = WindowSnapshot(
        window_id=88,
        title="",
        bounds=Rect(160.0, 95.0, 368.0, 720.0),
        cg_image=None,
        image_1x=popup_img,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _snap: [
            OCRTextBox("联系人", hdr_contacts, 0.99),
            OCRTextBox("王小明", row_c1, 0.99),
            OCRTextBox("查看全部（18）", view_all_c, 0.98),
            OCRTextBox("群聊", hdr_groups, 0.99),
            OCRTextBox("项目讨论组", row_g1, 0.99),
            OCRTextBox("包含：王小明", row_g1_sub, 0.96),
            OCRTextBox("功能", hdr_features, 0.99),
            OCRTextBox("文件传输助手", row_ft, 0.99),
            OCRTextBox("公众号", hdr_oa, 0.99),
            OCRTextBox("王小明", row_oa, 0.99),
        ],
    )

    entries = wx_ax.extract_search_entries_from_popup(popup_snap)
    assert wx_ax.is_view_all_text("查看全部（18）")
    assert wx_ax.is_view_all_text("展开全部(12)")
    assert wx_ax._summarize_search_candidates(entries) == {
        "contacts": ["王小明"],
        "group_chats": ["项目讨论组"],
    }
    # Contacts wins over Official Accounts with the same name
    matched_c = wx_ax._find_exact_match_in_entries(entries, "王小明")
    assert matched_c is not None and matched_c.local_rect == row_c1
    assert wx_ax._find_exact_match_in_entries(entries, "项目讨论组") is not None
    # Both '文件传输助手' and 'File Transfer' match under '功能' ('Features')
    assert wx_ax._find_exact_match_in_entries(entries, "文件传输助手") is not None
    assert wx_ax._find_exact_match_in_entries(entries, "File Transfer") is not None

    # 4. 'Most used' / '最常使用' promotes frequent contacts/groups while 'Chat Files' / '聊天文件' stays excluded
    hdr_most = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(35.0, 20.0, Rect(35.0, 20.0, 50.0, 11.0), "最常使用"),
        "最常使用",
        20.0,
        is_header=True,
    )
    row_freq = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(80.0, 62.0, Rect(80.0, 62.0, 60.0, 14.0), "高频联系人"),
        "高频联系人",
        62.0,
    )
    hdr_files = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(35.0, 120.0, Rect(35.0, 120.0, 50.0, 11.0), "聊天文件"),
        "聊天文件",
        120.0,
        is_header=True,
    )
    row_pdf = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(80.0, 162.0, Rect(80.0, 162.0, 90.0, 14.0), "高频联系人"),
        "高频联系人",
        162.0,
    )
    mixed_entries = [hdr_most, row_freq, hdr_files, row_pdf]
    hit_most = wx_ax._find_exact_match_in_entries(mixed_entries, "高频联系人")
    assert hit_most is not None and hit_most.local_rect.y == 62.0
    assert wx_ax._find_exact_match_in_entries([hdr_files, row_pdf], "高频联系人") is None

    # 5. Case-varied headers ('Most Used') and non-chat sections ('收藏' / 'Favorites') prevent leaking
    # favorites items into Contacts, and cross-language File Transfer works under '联系人' ('Contacts')
    hdr_contacts_zh = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(35.0, 20.0, Rect(35.0, 20.0, 44.0, 11.0), "联系人"),
        "联系人",
        20.0,
        is_header=True,
    )
    row_ft_under_contacts = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(80.0, 62.0, Rect(80.0, 62.0, 88.0, 14.0), "文件传输助手"),
        "文件传输助手",
        62.0,
    )
    row_partial_contact = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(80.0, 108.0, Rect(80.0, 108.0, 110.0, 14.0), "王小明（实验室）"),
        "王小明（实验室）",
        108.0,
    )
    hdr_fav = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(35.0, 156.0, Rect(35.0, 156.0, 36.0, 11.0), "收藏"),
        "收藏",
        156.0,
        is_header=True,
    )
    row_fav_same_name = wx_ax.SearchEntry(
        wx_ax.ScreenTarget(80.0, 198.0, Rect(80.0, 198.0, 56.0, 14.0), "王小明"),
        "王小明",
        198.0,
    )
    fav_entries = [
        hdr_contacts_zh,
        row_ft_under_contacts,
        row_partial_contact,
        hdr_fav,
        row_fav_same_name,
    ]
    assert wx_ax._find_exact_match_in_entries(fav_entries, "王小明") is None
    ft_under_c = wx_ax._find_exact_match_in_entries(fav_entries, "File Transfer")
    assert ft_under_c is not None and ft_under_c.local_rect.y == 62.0
    assert wx_ax._is_known_search_section("Most Used")
    assert wx_ax._is_known_search_section("Internet Search Results")
    assert {
        "Contacts",
        "Group Chats",
        "Chat History",
        "Official Accounts",
        "Service Accounts",
        "Features",
        "Mini Programs",
        "Internet search results",
        "More",
        "联系人",
        "群聊",
    }.issubset(wx_ax.KNOWN_SEARCH_SECTIONS)
    assert wx_ax._TIME_LIKE_RE.match("昨天 早上 8:15") is not None


def test_matches_menu_label_and_is_same_chat_name() -> None:
    quote_labels = frozenset({"quote", "引用"})
    edit_labels = frozenset({"edit contact", "设置备注和标签"})

    assert wx_ax.matches_menu_label("Quote", quote_labels) is True
    assert wx_ax.matches_menu_label("  G Quote… ", quote_labels) is True
    assert wx_ax.matches_menu_label("→ 引用...", quote_labels) is True
    assert wx_ax.matches_menu_label("✎ 设置备注和标签...", edit_labels) is True
    assert wx_ax.matches_menu_label("12 Edit Contact", edit_labels) is True
    assert wx_ax.matches_menu_label("Open With..>", frozenset({"open with"})) is True
    assert wx_ax.matches_menu_label("• 打开方式 ›", frozenset({"打开方式"})) is True
    assert wx_ax.matches_menu_label("   ...  ", quote_labels) is False
    assert wx_ax.matches_menu_label(" ... > ", quote_labels) is False
    assert wx_ax.matches_menu_label("Quote reply message", quote_labels) is False

    assert wx_ax.is_same_chat_name("Alice Wang", "  alice wang ") is True
    assert wx_ax.is_same_chat_name(None, "Alice") is False
    assert wx_ax.is_same_chat_name("Alice", "   ") is False
    assert wx_ax.is_same_chat_name("文件传输助手", "File Transfer") is True
    assert (
        wx_ax.is_same_chat_name(
            "文件传输助手", "File Transfer", allow_file_transfer_alias=False
        )
        is False
    )


def test_poll_until_bounds_monkeypatched_sleep_and_preserves_caller_seams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(wx_ax.time, "sleep", lambda s: sleeps.append(s))

    # 1. Immediate hit incurs zero sleeps when sleep_first=False
    assert wx_ax.poll_until(lambda: "ready", timeout=1.0, interval=0.1) == "ready"
    assert sleeps == []

    # 2. Delayed hit with sleep_first=True sleeps before every probe
    calls = {"n": 0}

    def delayed_probe() -> str | None:
        calls["n"] += 1
        return "found" if calls["n"] == 3 else None

    assert (
        wx_ax.poll_until(delayed_probe, timeout=1.0, interval=0.15, sleep_first=True)
        == "found"
    )
    assert calls["n"] == 3
    assert sleeps == [0.15, 0.15, 0.15]

    # 3. Always-None probe under no-op time.sleep terminates strictly at max_polls without busy-spinning
    sleeps.clear()
    miss_calls = {"n": 0}

    def miss_probe() -> None:
        miss_calls["n"] += 1
        return None

    assert wx_ax.poll_until(miss_probe, timeout=0.5, interval=0.1) is None
    assert miss_calls["n"] == 7  # int(0.5 / 0.1) + 2 == 7
    assert len(sleeps) == 6

    # 4. get_search_list uses bounded poll_until and honors wx_ax monkeypatches
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: 4321)
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": Rect(0.0, 0.0, 900.0, 700.0)},
    )
    popup_polls = {"n": 0}
    monkeypatch.setattr(
        wx_ax,
        "find_search_popup_window",
        lambda _pid, _bounds: (popup_polls.__setitem__("n", popup_polls["n"] + 1) or None),
    )
    with pytest.raises(RuntimeError, match="search results popup"):
        wx_ax.get_search_list(timeout=0.35)
    assert popup_polls["n"] == 5


def test_search_popup_snapshot_cache_reuses_fresh_frame_and_invalidates_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bounds = Rect(180.0, 90.0, 368.0, 420.0)
    popup_info = {"window_id": 77, "bounds": bounds}
    popup_img = Image.new("RGB", (368, 420), (42, 42, 44))
    hdr_rect = Rect(35.0, 20.0, 52.0, 12.0)
    row_rect = Rect(79.0, 66.0, 84.0, 14.0)
    paint_text_box(popup_img, hdr_rect, (118, 118, 122))
    paint_text_box(popup_img, row_rect, (224, 224, 228))
    snap = make_snapshot(popup_img, bounds=bounds, window_id=77, title="")

    captures = {"n": 0}
    ocr_mode = {"empty": False}

    def fake_capture(_win: dict[str, object]) -> WindowSnapshot:
        captures["n"] += 1
        return snap

    def fake_ocr(_snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if ocr_mode["empty"]:
            return [OCRTextBox("最近搜索", hdr_rect, 0.99)]
        if region is not None:
            return [OCRTextBox("Contacts", hdr_rect, 0.99)]
        return [
            OCRTextBox("Contacts", hdr_rect, 0.99),
            OCRTextBox("Alice Wang", row_rect, 0.98),
        ]

    monkeypatch.setattr(wx_ax, "capture_window", fake_capture)
    monkeypatch.setattr(wx_ax, "ocr_region", fake_ocr)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda required=False: None)

    with wx_ax.wechat_turn_cache():
        # Non-empty _is_empty_search_popup caches psnap; _collect_search_entries reuses it once
        assert wx_ax._is_empty_search_popup(popup_info) is False
        assert captures["n"] == 1
        entries = wx_ax._collect_search_entries(popup_info)
        assert captures["n"] == 1
        assert [e.text for e in entries if not e.is_header] == ["Alice Wang"]

        # One-shot consumption: a subsequent _collect_search_entries captures fresh
        wx_ax._collect_search_entries(popup_info)
        assert captures["n"] == 2

        # invalidate_main_window_cache() clears cached search_popup immediately
        assert wx_ax._is_empty_search_popup(popup_info) is False
        assert captures["n"] == 3
        wx_ax.invalidate_main_window_cache()
        wx_ax._collect_search_entries(popup_info)
        assert captures["n"] == 4

        # Resized popup bounds or replaced capture_window bypasses cached psnap
        assert wx_ax._is_empty_search_popup(popup_info) is False
        assert captures["n"] == 5
        wx_ax._collect_search_entries(
            {"window_id": 77, "bounds": Rect(180.0, 90.0, 368.0, 560.0)}
        )
        assert captures["n"] == 6

        assert wx_ax._is_empty_search_popup(popup_info) is False
        assert captures["n"] == 7
        monkeypatch.setattr(
            wx_ax, "capture_window", lambda w: fake_capture(w)
        )
        wx_ax._collect_search_entries(popup_info)
        assert captures["n"] == 8

        # Empty '最近搜索' popup returns True and must NOT cache psnap
        ocr_mode["empty"] = True
        assert wx_ax._is_empty_search_popup(popup_info) is True
        assert getattr(wx_ax._TURN_CACHE, "search_popup", None) is None
        ocr_mode["empty"] = False
        assert wx_ax._is_empty_search_popup(popup_info) is False

    # Exiting wechat_turn_cache() clears _TURN_CACHE.search_popup
    assert getattr(wx_ax._TURN_CACHE, "search_popup", None) is None


def test_sidebar_targets_header_title_and_search_across_sidebar_widths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import make_dark_wechat_window

    # 1. Narrow 118pt text sidebar (nav_x=60, sidebar_x=178): multi-word title starting at x+58
    #    must not drop or lose its trailing title token, while right-edge timestamp/preview drop.
    narrow_img = make_dark_wechat_window(720, 560, nav_x=60, sidebar_x=178, header_y=51, composer_y=420)
    t1_a = Rect(118.0, 68.0, 26.0, 14.0)
    t1_b = Rect(148.0, 68.0, 24.0, 14.0)
    preview_r = Rect(118.0, 88.0, 50.0, 12.0)
    t2_title = Rect(118.0, 130.0, 32.0, 14.0)
    t2_time = Rect(152.0, 130.0, 22.0, 12.0)
    for r in (t1_a, t1_b, t2_title):
        paint_text_box(narrow_img, r, (226, 226, 230))
    paint_text_box(narrow_img, preview_r, (112, 112, 116))
    paint_text_box(narrow_img, t2_time, (118, 118, 122))
    narrow_snap = make_snapshot(narrow_img)
    narrow_sb = Rect(60.0, 51.0, 118.0, 509.0)
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, _r=None: [
            OCRTextBox("21 ics", t1_a, 0.98),
            OCRTextBox("王含灵", t1_b, 0.98),
            OCRTextBox("收到文档", preview_r, 0.96),
            OCRTextBox("Alice", t2_title, 0.99),
            OCRTextBox("18:42", t2_time, 0.97),
        ],
    )
    narrow_targets = wx_ax.extract_sidebar_chat_targets(narrow_snap, narrow_sb)
    assert list(narrow_targets.keys()) == ["21 ics 王含灵", "Alice"]
    assert wx_ax.is_same_chat_name(next(iter(narrow_targets)), "21 ics 王含灵")

    # 2. Ultra-wide 620pt sidebar (nav_x=60, sidebar_x=680): long group name extending near right edge
    #    keeps its trailing primary-brightness token while right-edge timestamp is stripped.
    wide_img = make_dark_wechat_window(1024, 768, nav_x=60, sidebar_x=680, header_y=52, composer_y=610)
    w_part1 = Rect(118.0, 72.0, 320.0, 15.0)
    w_part2 = Rect(446.0, 72.0, 206.0, 15.0)
    w_time = Rect(632.0, 94.0, 36.0, 12.0)
    paint_text_box(wide_img, w_part1, (226, 226, 230))
    paint_text_box(wide_img, w_part2, (226, 226, 230))
    paint_text_box(wide_img, w_time, (112, 112, 116))
    wide_snap = make_snapshot(wide_img)
    wide_sb = Rect(60.0, 52.0, 620.0, 716.0)
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, _r=None: [
            OCRTextBox("Distributed Systems Research", w_part1, 0.99),
            OCRTextBox("Weekly Sync Group", w_part2, 0.99),
            OCRTextBox("昨天", w_time, 0.97),
        ],
    )
    wide_targets = wx_ax.extract_sidebar_chat_targets(wide_snap, wide_sb)
    assert list(wide_targets.keys()) == ["Distributed Systems Research Weekly Sync Group"]

    # 3. Narrow 200pt chat_header (sidebar dragged to x=520 on 720x560): full title preserved
    hdr_img = make_dark_wechat_window(720, 560, nav_x=60, sidebar_x=520, header_y=51, composer_y=420)
    hdr_box = Rect(534.0, 18.0, 112.0, 16.0)
    paint_text_box(hdr_img, hdr_box, (228, 228, 232))
    captured_regions: list[Rect] = []
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda _s, reg=None: (
            captured_regions.append(reg)  # type: ignore[arg-type]
            or [OCRTextBox("File Transfer", hdr_box, 0.99)]
        ),
    )
    title = wx_ax.extract_chat_title_from_header(
        make_snapshot(hdr_img), Rect(520.0, 0.0, 200.0, 51.0)
    )
    assert title == "File Transfer"
    assert captured_regions[-1].right >= 668.0  # leaves >=148pt for title while excluding '...' at x~694

    # 4. focus_and_type_search fallback click stays inside search pill across narrow and ultra-wide sidebars
    clicks: list[tuple[float, float]] = []
    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 999)
    monkeypatch.setattr(wx_ax, "send_key_with_modifiers", lambda *_a: None)
    monkeypatch.setattr(wx_ax, "paste_text", lambda *_a, **_kw: None)
    monkeypatch.setattr(wx_ax, "find_search_popup_window", lambda *_a, **_kw: None)
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda x, y: clicks.append((x, y)))
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)

    for win_w, sb_x in [(720, 178), (1920, 1350)]:
        im = make_dark_wechat_window(win_w, 600, nav_x=60, sidebar_x=sb_x, header_y=51, composer_y=440)
        sn = make_snapshot(im)
        monkeypatch.setattr(
            wx_ax, "find_main_wechat_window", lambda _p, b=sn.bounds: {"window_id": 1, "bounds": b}
        )
        monkeypatch.setattr(wx_ax, "capture_window", lambda _w, s=sn: s)
        clicks.clear()
        wx_ax.focus_and_type_search("File Transfer")
        assert len(clicks) == 1
        cx, _ = clicks[0]
        assert 72.0 <= cx <= min(float(sb_x - 45), 180.0)


def test_emoji_bearing_chat_name_matches_vision_ocr_lookalikes() -> None:
    assert wx_ax.matches_emoji_ocr_chat_title("③FinNLP@ACL&", "♿FinNLP@ACL♿") is True
    assert wx_ax.matches_emoji_ocr_chat_title("& FinNLP@ACL &", "♿FinNLP@ACL♿") is True
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI", "DIY ILLINI🍃💻") is True
    assert wx_ax.matches_emoji_ocr_chat_title("①产品需求群", "1️⃣产品需求群") is True
    assert wx_ax.matches_emoji_ocr_chat_title("③FinNLP@ACL 2026&", "♿FinNLP@ACL♿") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI 2026", "DIY ILLINI🍃💻") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI ２０２６", "DIY ILLINI🍃💻") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI ＡＢ", "DIY ILLINI🍃💻") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI(2)", "DIY ILLINI🍃💻") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI（2）", "DIY ILLINI🍃💻") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI-2", "DIY ILLINI🍃") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI 新生群", "DIY ILLINI🍃💻") is False
    assert wx_ax.matches_emoji_ocr_chat_title("DIY ILLINI...", "DIY ILLINI🍃💻") is False
    assert wx_ax.matches_emoji_ocr_chat_title("🔥FinNLP@ACL🔥", "♿FinNLP@ACL♿") is False
    assert wx_ax.matches_emoji_ocr_chat_title("FinNLP@ACL v2", "♿FinNLP@ACL♿") is False
    assert wx_ax.matches_emoji_ocr_chat_title("相亲相爱一家人", "👨‍👩‍👧‍👦一家人") is False
    assert wx_ax.matches_emoji_ocr_chat_title("unrelated", "🔥 " * 12 + "GroupChat") is False
    assert wx_ax.matches_emoji_ocr_chat_title("a" * 36 + "!", "🔥a" * 18 + "GroupChat") is False
    assert wx_ax.matches_emoji_ocr_chat_title("Alice", "Alice") is False
    assert wx_ax.is_same_chat_name("③FinNLP@ACL&", "♿FinNLP@ACL♿") is True

    el = wx_ax.ScreenTarget(120.0, 140.0, Rect(60.0, 125.0, 180.0, 20.0), text="③FinNLP@ACL&")
    entries = [
        wx_ax.SearchEntry(el, "Group Chats", 80.0, is_header=True),
        wx_ax.SearchEntry(el, "③FinNLP@ACL&", 125.0),
    ]
    matched = wx_ax._find_exact_match_in_entries(entries, "♿FinNLP@ACL♿")
    assert matched is el
    assert wx_ax._resolved_element_title(el, "♿FinNLP@ACL♿") == "♿FinNLP@ACL♿"


def test_select_contact_rejects_most_used_emoji_group_when_contact_expected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    el = wx_ax.ScreenTarget(120.0, 60.0, Rect(60.0, 52.0, 180.0, 20.0), text="③FinNLP@ACL&")
    frame_idx = {"step": 0}
    frames = [
        [
            wx_ax.SearchEntry(None, "Most Used", 20.0, is_header=True),
            wx_ax.SearchEntry(el, "③FinNLP@ACL&", 52.0),
        ],
        [
            wx_ax.SearchEntry(None, "Group Chats", 20.0, is_header=True),
            wx_ax.SearchEntry(el, "③FinNLP@ACL&", 52.0),
        ],
    ]
    monkeypatch.setattr(
        wx_ax,
        "get_search_list",
        lambda: {"window_id": 88, "title": "", "bounds": Rect(0, 0, 300, 400)},
    )
    monkeypatch.setattr(
        wx_ax,
        "_collect_search_entries",
        lambda _sl: frames[min(frame_idx["step"], len(frames) - 1)],
    )
    monkeypatch.setattr(wx_ax, "get_list_center", lambda _sl: (150.0, 200.0))
    monkeypatch.setattr(
        wx_ax,
        "scroll_popup_down",
        lambda *_a, **_kw: frame_idx.__setitem__("step", frame_idx["step"] + 1),
    )
    monkeypatch.setattr(wx_ax, "scroll_popup_up", lambda *_a, **_kw: None)
    clicked: list[str] = []
    monkeypatch.setattr(wx_ax, "click_element_center", lambda item: clicked.append(item.text))

    matched_title, _ = wx_ax._select_contact_from_search_results(
        "♿FinNLP@ACL♿", expected_kind="contact"
    )
    assert matched_title is None
    assert clicked == []


def test_elided_group_name_resolution_active_header_reuse_and_sibling_disambiguation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full_group = "2026春季大模型系统研讨群-正式群"
    sibling_group = "2026春季大模型系统研讨群-志愿者组"
    elided_sidebar = "2026春季大模型系统研讨群…"
    stripped_prefix = "2026春季大模型系统研讨群"

    # 1. Active wide chat_header has the full untruncated title while caller passes the
    #    elided title from list_recent_chats -> must reuse active chat without re-clicking!
    assert wx_ax.is_same_chat_name(full_group, elided_sidebar) is True
    assert wx_ax.is_same_chat_name(f"{full_group} (128)", elided_sidebar) is True
    assert wx_ax.is_same_chat_name(full_group, sibling_group) is False
    # Overly short prefixes (<4 CJK / <6 ASCII alnum) must never wildcard-match
    assert wx_ax.is_same_chat_name("AI研讨群", "AI…") is False
    assert wx_ax.is_same_chat_name("群聊测试组", "群聊…") is False

    # 2. Unique elided sidebar row matches full name, elided name, and ellipsis-stripped prefix
    el_unique = wx_ax.ScreenTarget(
        140.0, 96.0, Rect(96.0, 84.0, 170.0, 22.0), text=elided_sidebar
    )
    el_other = wx_ax.ScreenTarget(
        140.0, 160.0, Rect(96.0, 148.0, 120.0, 22.0), text="Alice"
    )
    monkeypatch.setattr(
        wx_ax,
        "collect_chat_elements",
        lambda: {elided_sidebar: el_unique, "Alice": el_other},
    )
    assert wx_ax.find_chat_element_by_name(full_group) is el_unique
    assert wx_ax.find_chat_element_by_name(elided_sidebar) is el_unique
    assert wx_ax.find_chat_element_by_name(stripped_prefix) is el_unique
    assert wx_ax._resolved_element_title(el_unique, full_group) == full_group

    # 3. Two elided sibling groups sharing the same prefix are ambiguous -> must return None
    el_sib = wx_ax.ScreenTarget(
        140.0, 220.0, Rect(96.0, 208.0, 170.0, 22.0), text="2026春季大模型系统研讨群..."
    )
    monkeypatch.setattr(
        wx_ax,
        "collect_chat_elements",
        lambda: {
            elided_sidebar: el_unique,
            "2026春季大模型系统研讨群...": el_sib,
        },
    )
    assert wx_ax.find_chat_element_by_name(full_group) is None

    # 4. Cmd+F Group Chats unique elided row matches full name, while duplicate elided rows reject
    entries_unique = [
        wx_ax.SearchEntry(None, "Group Chats", 40.0, is_header=True),
        wx_ax.SearchEntry(el_unique, elided_sidebar, 78.0),
    ]
    assert wx_ax._find_exact_match_in_entries(entries_unique, full_group) is el_unique

    entries_ambig = [
        wx_ax.SearchEntry(None, "Group Chats", 40.0, is_header=True),
        wx_ax.SearchEntry(el_unique, elided_sidebar, 78.0),
        wx_ax.SearchEntry(el_sib, "2026春季大模型系统研讨群...", 136.0),
    ]
    assert wx_ax._find_exact_match_in_entries(entries_ambig, full_group) is None

    # 5. Most used elided sibling must NOT preempt exact Group Chats match, bypass ambiguous
    #    Group Chats siblings, or cross expected_kind="contact" when Group Chats also matches!
    el_exact_short = wx_ax.ScreenTarget(
        140.0, 260.0, Rect(96.0, 248.0, 165.0, 22.0), text=stripped_prefix
    )
    entries_exact_vs_most_elided = [
        wx_ax.SearchEntry(None, "Most used", 20.0, is_header=True),
        wx_ax.SearchEntry(el_unique, elided_sidebar, 56.0),
        wx_ax.SearchEntry(None, "Group Chats", 120.0, is_header=True),
        wx_ax.SearchEntry(el_exact_short, stripped_prefix, 156.0),
    ]
    assert (
        wx_ax._find_exact_match_in_entries(entries_exact_vs_most_elided, stripped_prefix)
        is el_exact_short
    )
    assert (
        wx_ax._find_exact_match_in_entries(
            [
                wx_ax.SearchEntry(None, "Most used", 20.0, is_header=True),
                wx_ax.SearchEntry(el_unique, elided_sidebar, 56.0),
                *entries_ambig,
            ],
            full_group,
        )
        is None
    )
    assert (
        wx_ax._find_exact_match_in_entries(
            [
                wx_ax.SearchEntry(None, "Most used", 20.0, is_header=True),
                wx_ax.SearchEntry(el_unique, elided_sidebar, 56.0),
                wx_ax.SearchEntry(None, "Group Chats", 120.0, is_header=True),
                wx_ax.SearchEntry(el_sib, elided_sidebar, 156.0),
            ],
            full_group,
            expected_kind="contact",
        )
        is None
    )

    # 6. Two identical elided strings on the SAME sidebar frame must NOT collapse to 1 dict entry,
    #    and Cmd+F query helper strips trailing ellipsis cleanly.
    from types import SimpleNamespace

    dup_rows = [
        SimpleNamespace(chat_name=elided_sidebar, screen_target=el_unique),
        SimpleNamespace(chat_name=elided_sidebar, screen_target=el_sib),
        SimpleNamespace(chat_name="Alice", screen_target=el_other),
    ]
    dedup_targets = wx_ax._targets_from_sidebar_rows(dup_rows)
    assert list(dedup_targets.keys()) == ["Alice"]
    assert wx_ax.search_query_for_chat_name(elided_sidebar) == stripped_prefix
    # Passing an elided target when allow_elided=False or when Group Chats has 2 elided siblings rejects
    monkeypatch.setattr(
        wx_ax, "collect_chat_elements", lambda: {elided_sidebar: el_unique}
    )
    assert wx_ax.find_chat_element_by_name(elided_sidebar, allow_elided=False) is None
    assert wx_ax._find_exact_match_in_entries(entries_ambig, elided_sidebar) is None


def test_search_waits_for_input_and_stops_on_focus_loss(monkeypatch: pytest.MonkeyPatch) -> None:
    from conftest import make_dark_wechat_window

    snap = make_snapshot(make_dark_wechat_window(900, 700))
    main = {"window_id": 1, "bounds": snap.bounds}
    popup = {"window_id": 2, "bounds": Rect(60, 52, 368, 504)}
    clicks = []
    typed = []
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_ax, "activate_wechat", lambda: 123)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _: main)
    monkeypatch.setattr(wx_ax, "capture_window", lambda _: snap)
    monkeypatch.setattr(wx_ax, "send_key_with_modifiers", lambda *_: None)
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda x, y: clicks.append((x, y)))
    monkeypatch.setattr(wx_ax, "paste_text", lambda text, **_: typed.append(text))
    monkeypatch.setattr(
        wx_ax, "find_search_popup_window", lambda *a, **kw: popup if clicks else None
    )
    wx_ax.focus_and_type_search("gemini")
    assert len(clicks) == 1
    assert typed == ["gemini"]  # No blind replacement in the composer before the click.

    monkeypatch.setattr(wx_ax, "is_in_foreground_lease", lambda: True)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _: True)
    monkeypatch.setattr(wx_ax, "_get_live_frontmost_pid", lambda: 456)
    with pytest.raises(wx_ax.WeChatOperationError, match="lost focus"):
        wx_ax._type_in_search_field(123, main, "gemini")
    assert len(clicks) == 1
    assert typed == ["gemini"]


def test_search_revalidates_popup_before_capture_scroll_and_click(monkeypatch: pytest.MonkeyPatch) -> None:
    main = {"window_id": 1, "bounds": Rect(0, 0, 900, 700)}
    old = {"window_id": 2, "bounds": Rect(60, 52, 368, 504)}
    new = {"window_id": 3, "bounds": Rect(60, 52, 368, 300)}
    live = new
    captured = []
    scrolled = []
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_ax, "is_in_foreground_lease", lambda: True)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_: 123)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _: main)
    monkeypatch.setattr(wx_ax._wx_vis, "find_search_popup_window", lambda *a, **kw: live)
    monkeypatch.setattr(wx_ax, "capture_window", lambda w: captured.append(w["window_id"]))
    monkeypatch.setattr(wx_ax, "extract_search_entries_from_popup", lambda _: [])
    monkeypatch.setattr(
        wx_ax, "get_upward_scroll_sign",
        lambda window_info, **_: captured.append(window_info["window_id"]) or 1,
    )
    monkeypatch.setattr(wx_ax, "post_scroll", lambda center, _: scrolled.append(center))
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda *_: pytest.fail("stale click"))
    wx_ax._collect_search_entries(old)
    wx_ax.scroll_popup_down(old, center=old["bounds"].center)
    assert captured == [3, 3]
    assert scrolled == [new["bounds"].center]
    stale = wx_ax.ScreenTarget(160, 122, Rect(80, 60, 40, 20), search_popup_id=2)
    with pytest.raises(wx_ax.WeChatOperationError, match="changed"):
        wx_ax.click_element_center(stale)

    live = None
    for action in (wx_ax._collect_search_entries, wx_ax.scroll_popup_down):
        with pytest.raises(wx_ax.WeChatOperationError) as exc:
            action(old)
        assert exc.value.error_code == "search_interrupted"
    assert captured == [3, 3]
    assert scrolled == [new["bounds"].center]


def test_popup_capture_retries_only_a_replaced_window(monkeypatch: pytest.MonkeyPatch) -> None:
    bounds = Rect(60, 52, 368, 504)
    first = {"window_id": 10, "bounds": bounds}
    second = {"window_id": 11, "bounds": bounds}
    windows = iter([first, second])
    monkeypatch.setattr(wx_ax, "_live_search_popup", lambda *_: next(windows, second))

    def capture(window):
        if window is first:
            raise RuntimeError("window closed during capture")
        return window["window_id"]

    assert wx_ax._read_search_popup(123, bounds, capture) == (second, 11)

    def fail(_):
        raise RuntimeError("capture failed on live window")

    with pytest.raises(RuntimeError, match="capture failed on live window"):
        wx_ax._read_search_popup(123, bounds, fail)


def test_chat_lookup_ignores_history_and_web_suggestions_before_alias_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def entry(text: str, y: float, header: bool = False) -> wx_ax.SearchEntry:
        target = wx_ax.ScreenTarget(100, y, Rect(80, y, 40, 14), text)
        return wx_ax.SearchEntry(target, text, y, is_header=header)

    frames = iter([
        [
            entry("Chat History", 20, True),
            entry("Other", 56),
            entry("Internet search results", 121, True),
            entry("File Transfer", 152),
        ],
        [entry("Features", 20, True), entry("文件传输助手", 56)],
    ])
    clicks = []
    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_: None)
    monkeypatch.setattr(wx_ax, "focus_and_type_search", lambda _: None)
    monkeypatch.setattr(wx_ax, "get_search_list", lambda: {"bounds": Rect(60, 52, 368, 504)})
    monkeypatch.setattr(wx_ax, "_collect_search_entries", lambda _: next(frames))
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    monkeypatch.setattr(wx_ax, "scroll_popup_down", lambda *a, **kw: pytest.fail("unneeded scroll"))
    monkeypatch.setattr(wx_ax, "click_element_center", lambda t: clicks.append(t.text))
    result = wx_ax.open_chat_for_contact("File Transfer", force_search=True)
    assert result and result.get("chat_name")
    assert clicks == ["文件传输助手"]


def test_search_focus_zero_green_wide_vs_collapsed_and_stage1_no_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import make_dark_wechat_window

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_ax, "is_in_foreground_lease", lambda: True)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _: True)
    monkeypatch.setattr(wx_ax, "_resolve_routed_wechat_pid", lambda: 123)
    monkeypatch.setattr(wx_ax, "_raise_main_for_search", lambda *_: None)
    monkeypatch.setattr(wx_ax, "send_key_with_modifiers", lambda *_: None)

    # Transient -1 from _get_live_frontmost_pid must NOT falsely raise search_interrupted
    monkeypatch.setattr(wx_ax, "_get_live_frontmost_pid", lambda: -1)
    wx_ax._check_search_focus(123)
    monkeypatch.setattr(wx_ax, "_get_live_frontmost_pid", lambda: 123)

    # 1. Wide window (sb.width >= 110) with cleared Recent Searches (overlay=None) and 0 green pixels:
    #    Stage 1 does not blind-paste; Stage 2 clicks search pill once and types without search_interrupted.
    wide_snap = make_snapshot(make_dark_wechat_window(960, 720, nav_x=60, sidebar_x=300))
    wide_main = {"window_id": 10, "bounds": wide_snap.bounds}
    clicks: list[tuple[float, float]] = []
    typed: list[str] = []
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _: wide_main)
    monkeypatch.setattr(wx_ax, "capture_window", lambda _: wide_snap)
    monkeypatch.setattr(wx_ax, "find_search_popup_window", lambda *_a, **_kw: None)
    monkeypatch.setattr(wx_ax._wx_vis, "find_search_popup_window", lambda *_a, **_kw: None)
    monkeypatch.setattr(wx_ax, "click_screen_point", lambda x, y: clicks.append((x, y)))
    monkeypatch.setattr(wx_ax, "paste_text", lambda txt, **_: typed.append(txt))

    wx_ax.focus_and_type_search("File Transfer")
    assert len(clicks) == 1
    assert typed == ["File Transfer"]

    # 2. Stage 1 producing a <85pt "No results found" short popup returns immediately without Stage 2 re-click
    clicks.clear()
    typed.clear()
    short_popup = {"window_id": 44, "bounds": Rect(60.0, 52.0, 320.0, 68.0)}
    monkeypatch.setattr(
        wx_ax, "find_search_popup_window", wx_ax._ORIG_FIND_SEARCH_POPUP_WINDOW
    )
    monkeypatch.setattr(
        wx_ax._wx_vis,
        "find_search_popup_window",
        lambda _pid, _b, min_height=85.0: short_popup if min_height <= 70.0 else None,
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_a, **_kw: [OCRTextBox("No results found", Rect(24.0, 20.0, 140.0, 16.0), 0.99)],
    )
    wx_ax.focus_and_type_search("zzznomatch")
    assert clicks == []
    assert typed == ["zzznomatch"]

    # 3. <550pt collapsed narrow window (sb.width == 76 < 110) where floating search bar never opens:
    #    MUST fail-closed without ever pasting into main_wid composer!
    narrow_snap = make_snapshot(
        make_dark_wechat_window(500, 640, nav_x=60, sidebar_x=136, header_y=52, composer_y=500)
    )
    narrow_main = {"window_id": 11, "bounds": narrow_snap.bounds}
    clicks.clear()
    typed.clear()
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _: narrow_main)
    monkeypatch.setattr(wx_ax, "capture_window", lambda _: narrow_snap)
    monkeypatch.setattr(wx_ax._wx_vis, "find_search_popup_window", lambda *_a, **_kw: None)

    with pytest.raises(wx_ax.WeChatOperationError) as exc_unavail:
        wx_ax.focus_and_type_search("Alice")
    assert exc_unavail.value.error_code == "search_window_unavailable"
    assert len(clicks) == 1
    assert typed == []  # Zero paste into chat composer!

    # If focus was lost during collapsed search, error_code is search_interrupted
    clicks.clear()
    monkeypatch.setattr(
        wx_ax,
        "_get_live_frontmost_pid",
        lambda: 999 if clicks else 123,
    )
    with pytest.raises(wx_ax.WeChatOperationError) as exc_lost:
        wx_ax.focus_and_type_search("Alice")
    assert exc_lost.value.error_code == "search_interrupted"
    assert typed == []


def test_get_search_list_three_states_post_click_header_verification_and_tolerance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext
    from conftest import make_dark_wechat_window

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)
    main_bounds = Rect(0.0, 0.0, 960.0, 720.0)
    main_meta = {"window_id": 10, "bounds": main_bounds}
    short_popup = {"window_id": 51, "bounds": Rect(60.0, 52.0, 340.0, 66.0)}
    full_popup = {"window_id": 52, "bounds": Rect(60.0, 52.0, 340.0, 420.0)}

    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_: 321)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _: main_meta)
    monkeypatch.setattr(wx_ax._wx_vis, "find_main_wechat_window", lambda _: main_meta)
    monkeypatch.setattr(wx_ax, "is_in_foreground_lease", lambda: True)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _: True)
    monkeypatch.setattr(wx_ax, "_get_live_frontmost_pid", lambda: 321)

    # 1. <85pt "No results found" short popup returns {..., "no_results": True} quickly (<6 polls)
    poll_count = {"n": 0}

    def fake_vis_popup(_pid: int, _b: Rect, min_height: float = 85.0):
        if min_height >= 85.0:
            poll_count["n"] += 1
            return None
        return short_popup

    monkeypatch.setattr(wx_ax._wx_vis, "find_search_popup_window", fake_vis_popup)
    monkeypatch.setattr(
        wx_ax._wx_vis.Quartz,
        "CGWindowListCopyWindowInfo",
        lambda *_a: pytest.fail("leaked real Quartz window enumeration"),
    )
    short_img = Image.new("RGB", (340, 66), (42, 42, 44))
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
    got_short = wx_ax.get_search_list(timeout=2.5)
    assert got_short.get("no_results") is True
    assert 1 <= poll_count["n"] <= 4
    assert wx_ax._collect_search_entries(got_short) == []
    # extract_search_entries_from_popup also strips "No results found" so candidates stay clean
    assert (
        wx_ax.extract_search_entries_from_popup(
            make_snapshot(short_img, window_id=51, bounds=short_popup["bounds"])
        )
        == []
    )

    # Emoji-fallback query + chat_not_found contract preserved under <85pt "No results found"
    typed_queries: list[str] = []
    monkeypatch.setattr(wx_ax, "require_foreground_session", lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(wx_ax, "focus_and_type_search", lambda q: typed_queries.append(q))
    monkeypatch.setattr(wx_ax, "dismiss_search_popup_if_open", lambda: None)
    not_found_res = wx_ax.open_chat_for_contact("相亲相爱一家人®", force_search=True)
    assert typed_queries == ["相亲相爱一家人®", "相亲相爱一家人", "相亲相爱一家"]
    assert not_found_res is not None and "error" in not_found_res
    assert not_found_res["candidates"] == {"contacts": [], "group_chats": []}

    # Truly missing >=40pt popup while still focused raises plain RuntimeError (not swallowed as chat_not_found)
    monkeypatch.setattr(wx_ax._wx_vis, "find_search_popup_window", lambda *_a, **_kw: None)
    with pytest.raises(RuntimeError, match="search results popup") as exc_rt:
        wx_ax.open_chat_for_contact("Alice", force_search=True)
    assert wx_ax.find_wechat_operation_error(exc_rt.value) is None

    # 2. click_element_center tolerates <=1.5pt Retina float jitter and blocks >1.5pt movement
    monkeypatch.setattr(wx_ax._wx_vis, "find_search_popup_window", lambda *_a, **_kw: full_popup)
    clicked_pts: list[tuple[float, float]] = []
    monkeypatch.setattr(
        wx_ax, "click_screen_point", lambda x, y: clicked_pts.append((x, y))
    )
    jitter_target = wx_ax.ScreenTarget(
        60.0 + 110.0 + 0.8,
        52.0 + 70.0 - 0.9,
        Rect(90.0, 62.0, 40.0, 16.0),
        text="Alice",
        search_popup_id=52,
    )
    wx_ax.click_element_center(jitter_target)
    assert len(clicked_pts) == 1
    shifted_target = wx_ax.ScreenTarget(
        60.0 + 110.0 + 3.2,
        52.0 + 70.0,
        Rect(90.0, 62.0, 40.0, 16.0),
        text="Alice",
        search_popup_id=52,
    )
    with pytest.raises(wx_ax.WeChatOperationError) as exc_shift:
        wx_ax.click_element_center(shifted_target)
    assert exc_shift.value.error_code == "search_interrupted"

    # 3. Post-click header verification: delayed render, built-in alias/composer-less, elided, and wrong-neighbor fail-closed
    img_comp = make_dark_wechat_window(960, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=560)
    img_no_comp = make_dark_wechat_window(960, 720, nav_x=60, sidebar_x=300, header_y=52, composer_y=None)
    popup_open_state = {"open": False}
    monkeypatch.setattr(
        wx_ax._wx_vis,
        "find_search_popup_window",
        lambda *_a, **_kw: full_popup if popup_open_state["open"] else None,
    )
    hdr_seq: list[tuple[str | None, bool]] = []

    def fake_select(name: str, **_kw):
        return (name, {"contacts": [name], "group_chats": []}, False)

    monkeypatch.setattr(wx_ax, "_select_contact_from_search_results_ex", fake_select)
    monkeypatch.setattr(
        wx_ax,
        "get_or_capture_main_window",
        lambda **_kw: (
            321,
            make_snapshot(
                img_no_comp if (hdr_seq and not hdr_seq[0][1]) else img_comp,
                window_id=10,
                bounds=main_bounds,
            ),
            wx_ax.detect_main_window_layout(
                img_no_comp if (hdr_seq and not hdr_seq[0][1]) else img_comp
            ),
        ),
    )

    def pop_hdr(*_a):
        cur_txt, _has_comp = hdr_seq.pop(0) if len(hdr_seq) > 1 else hdr_seq[0]
        return (cur_txt, None, cur_txt, wx_ax.EmojiEdgeFlags())

    monkeypatch.setattr(wx_ax, "extract_chat_title_count_and_edges_from_header", pop_hdr)

    # Delayed header render (polls 1-2 old chat, poll 3 target) + composer-less Subscriptions alias
    hdr_seq[:] = [("OldChat", True), ("OldChat", True), ("订阅号消息", False)]
    assert wx_ax.open_chat_for_contact("订阅号", force_search=True) == {
        "chat_name": "订阅号消息"
    }

    # Narrow header ellipsis match
    hdr_seq[:] = [("2026春季大模型系统研讨…", True)]
    assert wx_ax.open_chat_for_contact("2026春季大模型系统研讨群", force_search=True) == {
        "chat_name": "2026春季大模型系统研讨…"
    }

    # Wrong adjacent contact ("Alex" instead of "Alice") MUST fail-closed with search_interrupted!
    hdr_seq[:] = [("Alex", True)]
    with pytest.raises(wx_ax.WeChatOperationError) as exc_wrong:
        wx_ax.open_chat_for_contact("Alice", force_search=True)
    assert exc_wrong.value.error_code == "search_interrupted"

    # Empty header ("") for alphanumeric target ("Alice") MUST fail-closed (never pass pure-emoji fallback)!
    hdr_seq[:] = [(None, True)]
    with pytest.raises(wx_ax.WeChatOperationError) as exc_empty_hdr:
        wx_ax.open_chat_for_contact("Alice", force_search=True)
    assert exc_empty_hdr.value.error_code == "search_interrupted"

    # 1x-display "File Transter" OCR sf->st ligature matches File Transfer and normalizes output
    ft_el = wx_ax.ScreenTarget(100.0, 160.0, Rect(80.0, 152.0, 90.0, 16.0), "File Transter")
    assert (
        wx_ax._find_exact_match_in_entries(
            [
                wx_ax.SearchEntry(None, "Features", 115.0, is_header=True),
                wx_ax.SearchEntry(ft_el, "File Transter", 160.0),
            ],
            "File Transfer",
        )
        is ft_el
    )
    assert wx_ax._resolved_element_title(ft_el, "File Transfer") == "File Transfer"


def test_collapsed_dual_search_overlays_slps_deactivation_and_popup_shrink_to_64pt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import wechat_mcp.wechat_input as wx_in
    from conftest import make_dark_wechat_window

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_in.time, "sleep", lambda _: None)
    monkeypatch.setattr(wx_in, "_FORCE_ROUTED_FOR_TESTS", True)
    monkeypatch.setattr(wx_in, "_set_window_location", lambda *_a: None)
    monkeypatch.setattr(wx_in, "_post_event_to_pid", lambda *_a: None)
    monkeypatch.setattr(
        wx_ax._wx_vis.Quartz,
        "CGWindowListCopyWindowInfo",
        lambda *_a: pytest.fail("leaked real Quartz window enumeration"),
    )

    main_bounds = Rect(100.0, 50.0, 500.0, 640.0)
    narrow_img = make_dark_wechat_window(
        500, 640, nav_x=60, sidebar_x=136, header_y=52, composer_y=500
    )
    narrow_snap = make_snapshot(narrow_img, bounds=main_bounds, window_id=10)
    narrow_main = {"window_id": 10, "layer": 0, "title": "Weixin", "bounds": main_bounds}
    # wid=13: 54pt collapsed top floating input bar (y=52 <= main_bounds.y + 14)
    top_input_bar = {
        "window_id": 13,
        "layer": 3,
        "title": "",
        "bounds": Rect(160.0, 52.0, 368.0, 54.0),
    }
    # wid=12: larger 640pt Recent Searches / results dropdown (y=90 > main_bounds.y + 14)
    dropdown_popup = {
        "window_id": 12,
        "layer": 3,
        "title": "",
        "bounds": Rect(160.0, 90.0, 368.0, 640.0),
    }

    active_overlays: list[dict[str, object]] = [dropdown_popup, top_input_bar]
    monkeypatch.setattr(wx_ax, "is_in_foreground_lease", lambda: True)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _: True)
    monkeypatch.setattr(wx_ax, "_get_live_frontmost_pid", lambda: 777)
    monkeypatch.setattr(wx_ax, "_resolve_routed_wechat_pid", lambda: 777)
    monkeypatch.setattr(wx_ax, "_get_running_wechat_pid", lambda **_: 777)
    monkeypatch.setattr(wx_ax, "_raise_main_for_search", lambda *_: None)
    monkeypatch.setattr(wx_ax, "find_main_wechat_window", lambda _: narrow_main)
    monkeypatch.setattr(wx_ax._wx_vis, "find_main_wechat_window", lambda _: narrow_main)
    monkeypatch.setattr(wx_ax, "capture_window", lambda w: make_snapshot(narrow_img, bounds=w["bounds"], window_id=w["window_id"]))
    monkeypatch.setattr(
        wx_ax._wx_vis,
        "list_wechat_overlay_windows",
        lambda _pid, min_width=60.0, min_height=32.0, **_kw: [
            w
            for w in active_overlays
            if w["bounds"].width >= min_width and w["bounds"].height >= min_height
        ],
    )
    monkeypatch.setattr(
        wx_in,
        "list_all_wechat_cgwindows",
        lambda _pid, **_kw: [*active_overlays, narrow_main],
    )
    monkeypatch.setattr(
        wx_in,
        "find_wechat_window_by_id",
        lambda _pid, wid: next(
            (w for w in [*active_overlays, narrow_main] if w["window_id"] == wid),
            None,
        ),
    )

    slps_calls: list[tuple[int, int, bool]] = []
    monkeypatch.setattr(
        wx_in,
        "_post_slps_focus",
        lambda pid, wid, *, active: slps_calls.append((pid, wid, active)) or 0,
    )
    typed_targets: list[tuple[int | None, str]] = []
    clicked_targets: list[int | None] = []
    orig_click = wx_ax.click_screen_point

    def spy_click(cx: float, cy: float) -> None:
        pinned = getattr(wx_in._INPUT_STATE, "pinned_target", None)
        clicked_targets.append(pinned[1] if pinned else None)
        orig_click(cx, cy)

    def spy_paste(txt: str, **_kw) -> None:
        pinned = getattr(wx_in._INPUT_STATE, "pinned_target", None)
        typed_targets.append((pinned[1] if pinned else None, txt))

    monkeypatch.setattr(wx_ax, "click_screen_point", spy_click)
    monkeypatch.setattr(wx_ax, "paste_text", spy_paste)
    monkeypatch.setattr(wx_ax, "_is_empty_search_popup", lambda _p: False)

    # 1. Dual overlays (wid=12 + wid=13): Stage 1 clicks & types into wid=13 (NEVER main_wid=10!)
    #    and SLPS cleanly deactivates wid=10 before activating wid=13.
    wx_in._INPUT_STATE.last_slps_active = None
    wx_ax.focus_and_type_search("Alice")
    assert clicked_targets == [13]
    assert typed_targets == [(13, "Alice")]
    assert (777, 10, False) in slps_calls and (777, 13, True) in slps_calls

    # 2. dismiss_search_popup_if_open with dual overlays sends Escape to wid=13
    esc_targets: list[int | None] = []
    monkeypatch.setattr(
        wx_ax,
        "press_escape",
        lambda: (
            esc_targets.append(
                getattr(wx_in._INPUT_STATE, "pinned_target", (0, None))[1]
            ),
            active_overlays.clear(),
        )[-1],
    )
    active_overlays[:] = [dropdown_popup, top_input_bar]
    wx_ax.dismiss_search_popup_if_open()
    assert esc_targets == [13]

    # 3. Dropdown wid=12 WITHOUT top_input_bar wid=13 in collapsed narrow mode MUST fail-closed (0 pastes into main_wid=10)
    typed_targets.clear()
    clicked_targets.clear()
    active_overlays[:] = [dropdown_popup]
    with pytest.raises(wx_ax.WeChatOperationError) as exc_no_top:
        wx_ax.focus_and_type_search("Alice")
    assert exc_no_top.value.error_code == "search_window_unavailable"
    assert typed_targets == []

    # 4. Standalone 54pt top_input_bar wid=13 during get_search_list triggers 0 OCR calls and raises plain RuntimeError
    active_overlays[:] = [top_input_bar]
    ocr_calls = {"n": 0}
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_a, **_kw: (ocr_calls.__setitem__("n", ocr_calls["n"] + 1) or []),
    )
    with pytest.raises(RuntimeError, match="search results popup") as exc_bar_only:
        wx_ax.get_search_list(timeout=0.45)
    assert wx_ax.find_wechat_operation_error(exc_bar_only.value) is None
    assert ocr_calls["n"] == 0

    # 5. >=85pt popup shrinking asynchronously to 64pt "No results found" dropdown (y=90 > 50+14)
    #    before _collect_search_entries returns [] without raising search_interrupted
    short_64_dropdown = {
        "window_id": 14,
        "layer": 3,
        "title": "",
        "bounds": Rect(160.0, 90.0, 368.0, 64.0),
    }
    active_overlays[:] = [top_input_bar, short_64_dropdown]
    short_64_img = Image.new("RGB", (368, 64), (42, 42, 44))
    monkeypatch.setattr(
        wx_ax,
        "capture_window",
        lambda w: make_snapshot(short_64_img, bounds=w["bounds"], window_id=w["window_id"]),
    )
    monkeypatch.setattr(
        wx_ax,
        "ocr_region",
        lambda *_a, **_kw: [
            OCRTextBox("No results found", Rect(80.0, 20.0, 140.0, 16.0), 0.99)
        ],
    )
    assert wx_ax._collect_search_entries(dropdown_popup) == []


def test_issue62_wecom_header_org_blur_canonicalization_and_midscroll_upward_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import make_dark_wechat_window, paint_text_box
    import wechat_mcp.list_recent_chats_utils as lrc_utils

    # 1. `_check_search_focus` surfaces `screen_locked=True` + unlock hint when macOS screen is locked:
    monkeypatch.setattr(wx_ax, "is_in_foreground_lease", lambda: True)
    monkeypatch.setattr(wx_ax, "is_live_wechat_pid", lambda _p: True)
    monkeypatch.setattr(wx_ax, "_get_live_frontmost_pid", lambda: 999)
    monkeypatch.setattr(wx_ax, "is_macos_screen_locked", lambda: True)
    with pytest.raises(wx_ax.WeChatOperationError) as lock_exc:
        wx_ax._check_search_focus(888)
    assert lock_exc.value.error_code == "search_interrupted"
    assert lock_exc.value.extra.get("screen_locked") is True
    assert "locked" in str(lock_exc.value).lower()
    assert "unlock" in (lock_exc.value.hint or "").lower()
    monkeypatch.setattr(wx_ax, "is_macos_screen_locked", lambda: False)

    # 2. Pre-click `is_same_chat_name` stays strict (rejecting 3-diff `@仮因外变`),
    #    while post-click `_matches_opened_chat_header` & `can_reuse_open_chat` accept & canonicalize:
    assert not wx_ax.is_same_chat_name("饭团福利官 @仮因外变", "饭团福…@饭团外卖")
    assert wx_ax._matches_opened_chat_header(
        "饭团福利官 @仮因外变",
        "饭团福利官 @仮因外变",
        wx_ax.EmojiEdgeFlags(),
        "饭团福…@饭団外卖",
    )
    assert wx_ax.can_reuse_open_chat(
        "饭团福…@饭団外卖",
        get_current_fn=lambda: "饭团福利官 @仮因外变",
    ) == (True, "饭团福利官@饭团外卖")

    for wrong_hdr, req_t in (
        ("客服@阿里云", "客服@腾讯云"),
        ("福利群@美团外卖", "福利群@饭团外卖"),
        ("饭团福利一群 @仮因外变", "饭团福利二群@饭团外卖"),
        ("项目组@京东物流", "项目组@顺丰速运"),
    ):
        assert not wx_ax._matches_opened_chat_header(
            wrong_hdr, wrong_hdr, wx_ax.EmojiEdgeFlags(), req_t
        )

    # 3. `_open_chat_via_background_sidebar_scroll` default `max_scrolls=16` (>6 steps)
    #    AND mid-scroll upward recovery when sidebar started scrolled midway at step 4:
    frames: list[tuple[WindowSnapshot, list[Any]]] = []
    lay = wx_ax.detect_main_window_layout(make_dark_wechat_window(900, 620))
    for idx in range(13):
        im = make_dark_wechat_window(900, 620)
        # Distinct multi-row visual signature per frame inside `sidebar_list`
        for band in range(6):
            by_band = 72 + ((idx * 47 + band * 78) % 460)
            bw_band = 76.0 + ((idx * 29 + band * 31) % 90)
            paint_text_box(
                im,
                Rect(74.0, float(by_band), bw_band, 28.0),
                (210 + (idx * 3) % 40, 215, 228),
            )
        by = 70 + idx * 36
        sn = make_snapshot(im, window_id=77, bounds=Rect(100.0, 80.0, 900.0, 620.0))
        r_rect = Rect(118.0, float(by), 120.0, 16.0)
        r_name = (
            "Above Fold Target"
            if idx == 1
            else ("Deep Row 11" if idx == 11 else f"Chat_{idx}")
        )
        row = lrc_utils.SidebarChatRow(
            chat_name=r_name,
            title_rect=r_rect,
            screen_target=wx_ax.ScreenTarget(278.0, 80.0 + by + 8.0, r_rect, r_name),
            raw_ocr_title=r_name,
        )
        frames.append((sn, [row]))

    sc = {"idx": 0}

    def _cap(_w: Any) -> WindowSnapshot:
        return frames[sc["idx"]][0]

    def _scroll(_pt: Any, delta: int) -> None:
        if delta < 0:
            sc["idx"] = min(len(frames) - 1, sc["idx"] + 1)
        elif abs(delta) >= 80:
            sc["idx"] = max(0, sc["idx"] - 2)
        else:
            sc["idx"] = max(0, sc["idx"] - 1)

    monkeypatch.setattr(wx_ax.time, "sleep", lambda _s: None)
    monkeypatch.setattr(wx_ax, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wx_ax, "get_upward_scroll_sign", lambda *_a: 1)
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (321, _cap(None), lay))
    monkeypatch.setattr(
        wx_ax,
        "find_main_wechat_window",
        lambda _p: {"window_id": 77, "title": "Weixin", "bounds": Rect(100.0, 80.0, 900.0, 620.0)},
    )
    monkeypatch.setattr(wx_ax, "capture_window", _cap)
    monkeypatch.setattr(wx_ax, "post_scroll", _scroll)
    monkeypatch.setattr(
        lrc_utils,
        "extract_sidebar_chat_rows",
        lambda s_arg, _sb, **_kw: next(rows for sn, rows in frames if sn is s_arg),
    )
    monkeypatch.setattr(
        lrc_utils,
        "_is_sidebar_bottom_visible",
        lambda _im, _sb, rows: rows[0].chat_name == "Chat_12",
    )
    monkeypatch.setattr(
        wx_ax,
        "_click_and_verify_sidebar_target",
        lambda el, *_a, **_kw: {"chat_name": el.text},
    )

    # (a) Deep row at step 11 (> old 6-scroll cap) opens in background & rewinds to 0:
    sc["idx"] = 0
    assert wx_ax._open_chat_via_background_sidebar_scroll("Deep Row 11") == {
        "chat_name": "Deep Row 11"
    }
    assert sc["idx"] == 0

    # (b) Sidebar starting mid-scroll at step 5 recovers upward to true top, finds `"Above Fold Target"` at step 1, and rewinds to 0:
    sc["idx"] = 5
    assert wx_ax._open_chat_via_background_sidebar_scroll("Above Fold Target") == {
        "chat_name": "Above Fold Target"
    }
    assert sc["idx"] == 0

    # (c) Mid-scroll fuzzy/elided safety invariants:
    #     - Unread `'Boss_Unread'` at `idx=0` is NEVER clicked by stale coordinates when unique elided
    #       `'饭团福…@饭团外卖'` sits at `idx=5`; ONLY `'饭团福…@饭团外卖'` is clicked and sidebar rewinds to 0.
    #     - Exact match `'项目需求讨论群'` at `idx=1` wins over elided `'项目需求讨论…'` seen first at `idx=5`.
    #     - Two elided siblings `'项目需求讨论…'` at `idx=1` and `idx=5` (or `idx=1` and `idx=8`) make 0 clicks (`None`).
    clicked_targets: list[str] = []
    monkeypatch.setattr(
        wx_ax,
        "_click_and_verify_sidebar_target",
        lambda el, *_a, **_kw: (
            clicked_targets.append(el.text) or {"chat_name": el.text}
        ),
    )

    def _set_frame_row(idx: int, name: str, *, unread: bool = False) -> None:
        sn_i, _ = frames[idx]
        by_i = 70 + idx * 36
        rr_i = Rect(118.0, float(by_i), 120.0, 16.0)
        frames[idx] = (
            sn_i,
            [
                lrc_utils.SidebarChatRow(
                    chat_name=name,
                    title_rect=rr_i,
                    screen_target=wx_ax.ScreenTarget(278.0, 80.0 + by_i + 8.0, rr_i, name),
                    raw_ocr_title=name,
                    unread=unread,
                )
            ],
        )

    _set_frame_row(0, "Boss_Unread", unread=True)
    _set_frame_row(5, "饭团福…@饭团外卖", unread=True)
    clicked_targets.clear()
    sc["idx"] = 5
    assert wx_ax._open_chat_via_background_sidebar_scroll("饭团福…@饭团外卖") == {
        "chat_name": "饭团福…@饭团外卖"
    }
    assert clicked_targets == ["饭团福…@饭团外卖"]
    assert sc["idx"] == 0

    # Exact match above `start_sig_0` (`idx=1`) beats elided prefix match at `start_sig_0` (`idx=5`):
    _set_frame_row(1, "项目需求讨论群")
    _set_frame_row(5, "项目需求讨论…")
    clicked_targets.clear()
    sc["idx"] = 5
    assert wx_ax._open_chat_via_background_sidebar_scroll("项目需求讨论群") == {
        "chat_name": "项目需求讨论群"
    }
    assert clicked_targets == ["项目需求讨论群"]
    assert sc["idx"] == 0

    # Two elided siblings (`idx=1` and `idx=5`, then `idx=1` and `idx=8`) -> 0 clicks, returns `None`:
    _set_frame_row(1, "项目需求讨论…")
    _set_frame_row(5, "项目需求讨论…")
    clicked_targets.clear()
    sc["idx"] = 5
    assert wx_ax._open_chat_via_background_sidebar_scroll("项目需求讨论群") is None
    assert clicked_targets == []
    assert sc["idx"] == 0

    _set_frame_row(5, "Chat_5")
    _set_frame_row(8, "项目需求讨论…")
    clicked_targets.clear()
    sc["idx"] = 5
    assert wx_ax._open_chat_via_background_sidebar_scroll("项目需求讨论群") is None
    assert clicked_targets == []
    assert sc["idx"] == 0

    # (d) Continuous-pixel non-integer-step mid-scroll (`scroll_y=180pt`, `step_px_a ~ 250pt`,
    #     so downward steps from `0pt` never revisit `180pt` and sweep past `start_sig_0` to bottom):
    virt_names = [f"VRow_{i:02d}" for i in range(16)]
    virt_state = {"scroll_y": 180.0}
    max_scroll_y = max(0.0, 16 * 62.0 - lay.sidebar_list.height)
    snap_rows_map: dict[int, list[Any]] = {}

    def _render_virtual_snap() -> WindowSnapshot:
        sy = virt_state["scroll_y"]
        im_v = make_dark_wechat_window(900, 620)
        v_rows: list[Any] = []
        for r_i, nm in enumerate(virt_names):
            ry = lay.sidebar_list.y + 14.0 + r_i * 62.0 - sy
            if ry + 16.0 < lay.sidebar_list.y + 4.0 or ry > lay.sidebar_list.bottom - 10.0:
                continue
            bw = 82.0 + (r_i * 17) % 70
            paint_text_box(
                im_v,
                Rect(74.0, ry, bw, 24.0),
                (195 + (r_i * 7) % 50, 208, 224),
            )
            rr_v = Rect(118.0, ry, 120.0, 16.0)
            v_rows.append(
                lrc_utils.SidebarChatRow(
                    chat_name=nm,
                    title_rect=rr_v,
                    screen_target=wx_ax.ScreenTarget(278.0, 80.0 + ry + 8.0, rr_v, nm),
                    raw_ocr_title=nm,
                )
            )
        sn_v = make_snapshot(im_v, window_id=77, bounds=Rect(100.0, 80.0, 900.0, 620.0))
        snap_rows_map[id(sn_v)] = v_rows
        return sn_v

    def _virt_scroll(_pt: Any, delta: int) -> None:
        px_shift = -float(delta) * 10.0
        virt_state["scroll_y"] = min(max_scroll_y, max(0.0, virt_state["scroll_y"] + px_shift))

    monkeypatch.setattr(wx_ax, "compute_scroll_lines", lambda px, **_kw: max(3, int(round(px / 10.0))))
    monkeypatch.setattr(wx_ax, "get_or_capture_main_window", lambda **_kw: (321, _render_virtual_snap(), lay))
    monkeypatch.setattr(wx_ax, "capture_window", lambda _w: _render_virtual_snap())
    monkeypatch.setattr(wx_ax, "post_scroll", _virt_scroll)
    monkeypatch.setattr(
        lrc_utils,
        "extract_sidebar_chat_rows",
        lambda s_arg, _sb, **_kw: snap_rows_map[id(s_arg)],
    )
    monkeypatch.setattr(
        lrc_utils,
        "_is_sidebar_bottom_visible",
        lambda _im, _sb, _rows: virt_state["scroll_y"] >= max_scroll_y - 1.0,
    )

    for unique_row_idx in (6, 10):
        virt_names[:] = [f"VRow_{i:02d}" for i in range(16)]
        virt_names[unique_row_idx] = "饭团福…@饭团外卖"
        virt_state["scroll_y"] = 180.0
        clicked_targets.clear()
        assert wx_ax._open_chat_via_background_sidebar_scroll("饭团福…@饭团外卖") == {
            "chat_name": "饭团福…@饭团外卖"
        }
        assert clicked_targets == ["饭团福…@饭团外卖"]
        assert virt_state["scroll_y"] == 0.0

    # Two elided siblings in continuous-pixel mid-scroll (`row 2` and `row 10`) -> 0 clicks:
    virt_names[:] = [f"VRow_{i:02d}" for i in range(16)]
    virt_names[2] = "项目需求讨论…"
    virt_names[10] = "项目需求讨论…"
    virt_state["scroll_y"] = 180.0
    clicked_targets.clear()
    assert wx_ax._open_chat_via_background_sidebar_scroll("项目需求讨论群") is None
    assert clicked_targets == []
    assert virt_state["scroll_y"] == 0.0

