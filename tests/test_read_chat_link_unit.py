from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from PIL import Image, ImageDraw
import pytest

from conftest import make_snapshot, paint_text_box
from wechat_mcp.fetch_messages_by_chat_utils import LocatedChatMessage
from wechat_mcp.forwarded_media_utils import LocatedPopupSubItem, OpenedForwardedCardSession
from wechat_mcp.forwarded_messages_utils import ForwardedSubMessage, _PopupRawEntry
import wechat_mcp.mcp_server as server_mod
import wechat_mcp.read_chat_link_utils as link_mod
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


class _FakeStringPasteboard:
    def __init__(self, initial_url: str | None = None) -> None:
        self._cc = 10
        self._strings: dict[str, str] = (
            {"public.utf8-plain-text": initial_url} if initial_url else {}
        )

    def clearContents(self) -> int:
        self._cc += 1
        self._strings.clear()
        return self._cc

    def changeCount(self) -> int:
        return self._cc

    def set_url(self, url: str) -> None:
        self._cc += 1
        self._strings["public.utf8-plain-text"] = url

    def stringForType_(self, pb_type: str) -> str | None:
        return self._strings.get(pb_type)


def test_validate_read_chat_link_arguments() -> None:
    req = link_mod.validate_read_chat_link_arguments(
        query="  GPT-Ada  ",
        sender="OTHER",
        occurrence=2,
        forwarded_query=" Group Chat History ",
        sub_index=[5, 4],
        include_content=False,
        max_scrolls=0,
    )
    assert req.query == "GPT-Ada"
    assert req.sender == "OTHER"
    assert req.occurrence == 2
    assert req.forwarded_mode is True
    assert req.forwarded_query == "Group Chat History"
    assert req.forwarded_occurrence == 1
    assert req.sub_index_path == [5, 4]
    assert req.include_content is False
    assert req.max_scrolls == 0

    for bad_kwargs in (
        {"query": "   "},
        {"sender": "ALICE"},  # type: ignore[dict-item]
        {"occurrence": 0},
        {"occurrence": True},  # type: ignore[dict-item]
        {"include_content": "yes"},  # type: ignore[dict-item]
        {"max_scrolls": -1},
        {"max_scrolls": 11},
        {"max_scrolls": True},  # type: ignore[dict-item]
        {"sub_index": [1, 2, 3]},
    ):
        with pytest.raises(link_mod.ChatLinkError) as exc_info:
            link_mod.validate_read_chat_link_arguments(**bad_kwargs)
        assert exc_info.value.error_code == "invalid_argument"


def _paint_box(img: Image.Image, rect: Rect, text: str, color: tuple[int, int, int]) -> OCRTextBox:
    paint_text_box(img, rect, color)
    return OCRTextBox(text, rect, 0.99)


def test_detect_main_chat_link_card_distinguishes_link_from_text_file_and_mini_program() -> None:
    img = Image.new("RGB", (600, 560), (25, 25, 27))
    draw = ImageDraw.Draw(img)
    message_area = Rect(0.0, 0.0, 600.0, 560.0)

    # 1. Valid rich [Link] card with right thumbnail + footer hairline
    link_rect = Rect(70.0, 30.0, 260.0, 102.0)
    draw.rectangle(
        (link_rect.x, link_rect.y, link_rect.right, link_rect.bottom),
        fill=(44, 44, 46),
    )
    # Right-hand 44x44 thumbnail icon
    draw.rectangle(
        (link_rect.right - 52, link_rect.y + 34, link_rect.right - 10, link_rect.y + 76),
        fill=(85, 130, 210),
    )
    # Footer hairline
    draw.line(
        [(link_rect.x + 12, link_rect.y + 80), (link_rect.right - 12, link_rect.y + 80)],
        fill=(56, 56, 58),
        width=1,
    )
    l_b1 = _paint_box(
        img,
        Rect(82.0, link_rect.y + 10.0, 186.0, 18.0),
        "GPT-Ada来了！思维链全面升级",
        (235, 235, 238),
    )
    l_b2 = _paint_box(
        img,
        Rect(82.0, link_rect.y + 34.0, 130.0, 15.0),
        "OpenAI最新发布推理模型",
        (142, 142, 146),
    )
    l_b3 = _paint_box(
        img,
        Rect(82.0, link_rect.y + 84.0, 68.0, 14.0),
        "新智元",
        (138, 138, 142),
    )
    loc_link = LocatedChatMessage(
        sender="OTHER",
        text="GPT-Ada来了！思维链全面升级\nOpenAI最新发布推理模型\n新智元",
        bubble_rect=link_rect,
        line_boxes=(l_b1, l_b2, l_b3),
        sender_name="Alice",
    )

    det = link_mod.detect_main_chat_link_card(
        loc_link, img, message_area, [l_b1, l_b2, l_b3]
    )
    assert det is not None
    assert det.link_title == "GPT-Ada来了！思维链全面升级"
    assert det.link_source == "新智元"
    assert det.sender == "OTHER"
    assert det.sender_name == "Alice"

    # 2. Native OTHER multi-line plain-text bubble (no thumbnail, no hairline) -> rejected!
    txt_rect = Rect(70.0, 160.0, 250.0, 66.0)
    draw.rectangle(
        (txt_rect.x, txt_rect.y, txt_rect.right, txt_rect.bottom),
        fill=(44, 44, 46),
    )
    t_b1 = _paint_box(
        img, Rect(82.0, 170.0, 226.0, 18.0), "这是一段普通的多行群聊纯文本消息", (232, 232, 235)
    )
    t_b2 = _paint_box(
        img, Rect(82.0, 194.0, 218.0, 18.0), "没有任何缩略图也没有底部分割线", (232, 232, 235)
    )
    loc_txt = LocatedChatMessage(
        sender="OTHER",
        text="这是一段普通的多行群聊纯文本消息\n没有任何缩略图也没有底部分割线",
        bubble_rect=txt_rect,
        line_boxes=(t_b1, t_b2),
    )
    assert (
        link_mod.detect_main_chat_link_card(
            loc_txt, img, message_area, [t_b1, t_b2]
        )
        is None
    )

    # 3. File card (23.5K · Downloaded) -> rejected!
    file_rect = Rect(70.0, 250.0, 250.0, 76.0)
    draw.rectangle(
        (file_rect.x, file_rect.y, file_rect.right, file_rect.bottom),
        fill=(44, 44, 46),
    )
    draw.rectangle(
        (file_rect.right - 50, file_rect.y + 16, file_rect.right - 12, file_rect.y + 56),
        fill=(90, 150, 220),
    )
    f_b1 = _paint_box(
        img, Rect(82.0, 262.0, 140.0, 18.0), "report.pdf", (232, 232, 235)
    )
    f_b2 = _paint_box(
        img, Rect(82.0, 288.0, 120.0, 15.0), "23.5K", (140, 140, 145)
    )
    loc_file = LocatedChatMessage(
        sender="OTHER",
        text="report.pdf\n23.5K",
        bubble_rect=file_rect,
        line_boxes=(f_b1, f_b2),
    )
    assert (
        link_mod.detect_main_chat_link_card(
            loc_file, img, message_area, [f_b1, f_b2]
        )
        is None
    )

    # 4. Mini Program card -> rejected!
    mp_rect = Rect(70.0, 350.0, 250.0, 96.0)
    draw.rectangle(
        (mp_rect.x, mp_rect.y, mp_rect.right, mp_rect.bottom),
        fill=(44, 44, 46),
    )
    draw.rectangle(
        (mp_rect.right - 50, mp_rect.y + 18, mp_rect.right - 10, mp_rect.y + 58),
        fill=(120, 200, 140),
    )
    m_b1 = _paint_box(
        img, Rect(82.0, 362.0, 150.0, 18.0), "顺丰速运+", (232, 232, 235)
    )
    m_b2 = _paint_box(
        img, Rect(82.0, 424.0, 80.0, 14.0), "Mini Program", (140, 140, 145)
    )
    loc_mp = LocatedChatMessage(
        sender="OTHER",
        text="顺丰速运+\nMini Program",
        bubble_rect=mp_rect,
        line_boxes=(m_b1, m_b2),
    )
    assert (
        link_mod.detect_main_chat_link_card(
            loc_mp, img, message_area, [m_b1, m_b2]
        )
        is None
    )

    # 5. Dark Mode 2-line white title with "Transfer" + "32B" + "github.com" -> MUST be detected!
    link2_rect = Rect(70.0, 460.0, 260.0, 92.0)
    draw.rectangle(
        (link2_rect.x, link2_rect.y, link2_rect.right, link2_rect.bottom),
        fill=(44, 44, 46),
    )
    draw.rectangle(
        (link2_rect.right - 52, link2_rect.y + 34, link2_rect.right - 10, link2_rect.y + 76),
        fill=(80, 140, 220),
    )
    l2_b1 = _paint_box(
        img,
        Rect(82.0, link2_rect.y + 10.0, 182.0, 18.0),
        "Zero-shot Transfer for Qwen 32B",
        (235, 235, 238),
    )
    l2_b2 = _paint_box(
        img,
        Rect(82.0, link2_rect.y + 32.0, 128.0, 18.0),
        "开源权重与推理代码发布",
        (235, 235, 238),
    )
    l2_b3 = _paint_box(
        img,
        Rect(82.0, link2_rect.y + 68.0, 74.0, 14.0),
        "github.com",
        (140, 140, 145),
    )
    loc_link2 = LocatedChatMessage(
        sender="OTHER",
        text="Zero-shot Transfer for Qwen 32B\n开源权重与推理代码发布\ngithub.com",
        bubble_rect=link2_rect,
        line_boxes=(l2_b1, l2_b2, l2_b3),
    )
    det2 = link_mod.detect_main_chat_link_card(
        loc_link2, img, message_area, [l2_b1, l2_b2, l2_b3]
    )
    assert det2 is not None
    assert "Transfer" in (det2.link_title or "")
    assert det2.link_source == "github.com"

    # Orange 44x44 thumbnail on a neutral card with "Transfer" in title MUST still be detected!
    draw.rectangle(
        (link2_rect.right - 52, link2_rect.y + 34, link2_rect.right - 10, link2_rect.y + 76),
        fill=(255, 102, 0),
    )
    det2_orange_icon = link_mod.detect_main_chat_link_card(
        loc_link2, img, message_area, [l2_b1, l2_b2, l2_b3]
    )
    assert det2_orange_icon is not None

    # 6. Voice transcript bubble (`is_voice=True`) -> MUST be rejected!
    loc_voice = LocatedChatMessage(
        sender="OTHER",
        text="GPT-Ada来了！思维链全面升级",
        bubble_rect=link_rect,
        line_boxes=(l_b1, l_b2, l_b3),
        is_voice=True,
    )
    assert (
        link_mod.detect_main_chat_link_card(
            loc_voice, img, message_area, [l_b1, l_b2, l_b3]
        )
        is None
    )


def test_merge_scrolled_article_lines_deduplicates_viewport_overlap() -> None:
    page0 = [
        "Claude Opus 5.6 发布",
        "Original 赵昊 财联社 Dec 21, 2026, 5:23 PM 60 1414 listened",
        "第一段：模型在代码与长上下文推理基准上取得显著提升。",
        "第二段：支持多跳工具调用与后台窗口操作。",
        "第三段：下面展示详细评测结果。",
    ]
    # Simulate OCR icon jitter ("60" -> "6") on top line + deep overlap + 2 new lines
    page1 = [
        "Original 赵昊 财联社 Dec 21, 2026, 5:23 PM 6 1414 listened",
        "第一段：模型在代码与长上下文推理基准上取得显著提升。",
        "第二段：支持多跳工具调用与后台窗口操作。",
        "第三段：下面展示详细评测结果。",
        "第四段：SWE-bench Verified 达到新高。",
        "第五段：API 定价保持不变。",
    ]
    merged = link_mod._merge_scrolled_article_lines(page0, page1)
    assert merged == [
        "Claude Opus 5.6 发布",
        "Original 赵昊 财联社 Dec 21, 2026, 5:23 PM 60 1414 listened",
        "第一段：模型在代码与长上下文推理基准上取得显著提升。",
        "第二段：支持多跳工具调用与后台窗口操作。",
        "第三段：下面展示详细评测结果。",
        "第四段：SWE-bench Verified 达到新高。",
        "第五段：API 定价保持不变。",
    ]

    # Sticky footer lines repeating at the bottom of two frames must never swallow middle body lines
    sticky0 = [
        "标题：深度报道",
        "正文第一段：开篇背景介绍。",
        "财联社 + Follow 6 friends following",
    ]
    sticky1 = [
        "正文第一段：开篇背景介绍。",
        "正文第二段：核心技术细节与实验数据。",
        "正文第三段：总结与展望。",
        "财联社 + Follow 6 friends following",
    ]
    merged_sticky = link_mod._merge_scrolled_article_lines(sticky0, sticky1)
    assert "正文第二段：核心技术细节与实验数据。" in merged_sticky
    assert "正文第三段：总结与展望。" in merged_sticky

    # 2-line sticky footer + >32 lines in a frame must never swallow middle lines or raise IndexError
    two_sticky0 = [
        "文章主标题",
        "开篇导语第一段内容说明。",
        "财联社 关注公众号",
        "258 点赞 · 6 位朋友关注",
    ]
    two_sticky1 = (
        ["开篇导语第一段内容说明。"]
        + [f"第 {k} 行新增深度技术正文内容描述。" for k in range(1, 36)]
        + ["财联社 关注公众号", "258 点赞 · 6 位朋友关注"]
    )
    merged_long = link_mod._merge_scrolled_article_lines(two_sticky0, two_sticky1)
    assert "第 1 行新增深度技术正文内容描述。" in merged_long
    assert "第 35 行新增深度技术正文内容描述。" in merged_long

    # Fallback path with >34 lines all matching recent lines must never raise IndexError
    dup_block = [f"重复段落文本内容编号第 {k} 行" for k in range(18)]
    long_dup_frame = dup_block + dup_block + ["全新结尾段落内容"]
    merged_fallback = link_mod._merge_scrolled_article_lines(dup_block, long_dup_frame)
    assert merged_fallback[-1] == "全新结尾段落内容"

    # 2-line overlap + 1 single new line + 2-line sticky footer must NOT drop the 1 new line
    short_tail0 = [
        "上屏第一段文字说明内容。",
        "上屏第二段末尾承接文字。",
        "财联社 关注公众号",
        "258 点赞 · 6 位朋友关注",
    ]
    short_tail1 = [
        "上屏第一段文字说明内容。",
        "上屏第二段末尾承接文字。",
        "最后一段唯一新增结语正文。",
        "财联社 关注公众号",
        "258 点赞 · 6 位朋友关注",
    ]
    merged_one_new = link_mod._merge_scrolled_article_lines(short_tail0, short_tail1)
    assert "最后一段唯一新增结语正文。" in merged_one_new


def test_extract_link_from_webview_copies_url_reads_content_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    host_img = Image.new("RGB", (600, 700), (30, 30, 32))
    host_snap = make_snapshot(host_img, window_id=200, title="Group Chat History")
    web_img_0 = Image.new("RGB", (960, 800), (255, 255, 255))
    web_img_1 = Image.new("RGB", (960, 800), (242, 242, 248))
    ImageDraw.Draw(web_img_1).rectangle((40, 120, 880, 560), fill=(40, 60, 90))
    menu_img = Image.new("RGB", (200, 260), (45, 45, 48))

    web_win = {"window_id": 301, "title": "WeChat (Window)", "bounds": Rect(100, 40, 960, 800), "layer": 0}
    menu_win = {"window_id": 401, "title": "", "bounds": Rect(760, 72, 200, 260), "layer": 101}

    state = {"web_open": False, "menu_open": False, "scrolled": False, "closed_wids": []}
    fake_pb = _FakeStringPasteboard()

    def _fake_list_windows(_pid: int) -> list[dict[str, Any]]:
        wins = [{"window_id": 100, "title": "WeChat", "bounds": Rect(0, 0, 1080, 900)}]
        if state["web_open"]:
            wins.insert(0, dict(web_win))
        return wins

    def _fake_list_all(_pid: int, **kwargs: Any) -> list[dict[str, Any]]:
        excl = kwargs.get("exclude_window_ids", set())
        wins: list[dict[str, Any]] = []
        if state["menu_open"] and 401 not in excl:
            wins.append(dict(menu_win))
        if state["web_open"] and 301 not in excl:
            wins.append(dict(web_win))
        return wins

    def _fake_capture(w: dict[str, Any]) -> WindowSnapshot:
        wid = int(w["window_id"])
        if wid == 401:
            return make_snapshot(menu_img, bounds=w["bounds"], window_id=401, title="")
        img = web_img_1 if state["scrolled"] else web_img_0
        return make_snapshot(img, bounds=w["bounds"], window_id=301, title="WeChat (Window)")

    def _fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 401:
            return [
                OCRTextBox("Refresh", Rect(16.0, 44.0, 90.0, 18.0), 0.99),
                OCRTextBox("Copy Link", Rect(16.0, 78.0, 100.0, 18.0), 0.99),
                OCRTextBox("Open in default browser", Rect(16.0, 140.0, 165.0, 18.0), 0.99),
            ]
        if region is not None and region.height <= 95.0:
            return [OCRTextBox("Ask AI", Rect(760.0, 14.0, 56.0, 20.0), 0.99)]
        if not state["scrolled"]:
            return [
                OCRTextBox("GPT-Ada 深度技术解读", Rect(80.0, 90.0, 320.0, 26.0), 0.99),
                OCRTextBox("第一页正文内容：支持全后台非抢占操作。", Rect(80.0, 705.0, 420.0, 20.0), 0.99),
            ]
        return [
            OCRTextBox("第一页正文内容：支持全后台非抢占操作。", Rect(80.0, 86.0, 420.0, 20.0), 0.99),
            OCRTextBox("第二页正文内容：评测结论与开源地址。", Rect(80.0, 140.0, 400.0, 20.0), 0.99),
        ]

    def _fake_click(sx: float, sy: float) -> None:
        if not state["web_open"]:
            state["web_open"] = True
        elif not state["menu_open"]:
            # Verify primary anchor clicked to the left of 'Ask AI' (x = 100 + 760 - 36 = 824)
            assert abs(sx - (100.0 + 724.0)) <= 2.0
            state["menu_open"] = True
        else:
            state["menu_open"] = False
            fake_pb.set_url("https://mp.weixin.qq.com/s/rx-ljcS8sNdB8Z9cm5B8Iw")

    def _fake_scroll(_pt: tuple[float, float], units: int) -> None:
        if units < 0:
            state["scrolled"] = True

    @contextmanager
    def _noop_ctx(*_a: Any, **_kw: Any):
        yield

    monkeypatch.setattr(link_mod, "list_wechat_windows", _fake_list_windows)
    monkeypatch.setattr(link_mod, "list_all_wechat_cgwindows", _fake_list_all)
    monkeypatch.setattr(link_mod, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(link_mod, "capture_window", _fake_capture)
    monkeypatch.setattr(link_mod, "ocr_region", _fake_ocr)
    monkeypatch.setattr(link_mod, "click_screen_point", _fake_click)
    monkeypatch.setattr(link_mod, "post_scroll", _fake_scroll)
    monkeypatch.setattr(link_mod, "preserve_general_pasteboard", _noop_ctx)
    monkeypatch.setattr(link_mod, "require_foreground_session", _noop_ctx)
    monkeypatch.setattr(link_mod, "target_window_context", _noop_ctx)
    monkeypatch.setattr(
        link_mod,
        "_close_owned_popup_window",
        lambda _pid, wid, _mwid, _info: state["closed_wids"].append(wid),
    )
    monkeypatch.setattr(link_mod.time, "sleep", lambda _s: None)

    url, content, truncated, content_err = link_mod.extract_link_from_webview(
        999,
        100,
        200,
        host_snap,
        (120.0, 180.0),
        {100, 200},
        include_content=True,
        max_scrolls=2,
        pasteboard=fake_pb,
    )
    assert url == "https://mp.weixin.qq.com/s/rx-ljcS8sNdB8Z9cm5B8Iw"
    assert content == (
        "GPT-Ada 深度技术解读\n"
        "第一页正文内容：支持全后台非抢占操作。\n"
        "第二页正文内容：评测结论与开源地址。"
    )
    assert truncated is False
    assert content_err is None
    assert state["closed_wids"] == [301]

    # Verify stale clipboard URL is NEVER leaked if 'Copy Link' click fails to update pasteboard
    stale_pb = _FakeStringPasteboard(initial_url="https://secret-old-clipboard.example.com/token")
    state["web_open"] = False
    state["menu_open"] = False

    def _fake_click_no_copy(sx: float, sy: float) -> None:
        if not state["web_open"]:
            state["web_open"] = True
        elif not state["menu_open"]:
            state["menu_open"] = True
        else:
            state["menu_open"] = False  # Does NOT call stale_pb.set_url(...)

    monkeypatch.setattr(link_mod, "click_screen_point", _fake_click_no_copy)
    with pytest.raises(link_mod.ChatLinkError) as exc_stale:
        link_mod.extract_link_from_webview(
            999,
            100,
            200,
            host_snap,
            (120.0, 180.0),
            {100, 200},
            include_content=False,
            max_scrolls=0,
            pasteboard=stale_pb,
        )
    assert exc_stale.value.error_code == "link_url_extract_failed"


def test_forwarded_read_chat_link_rejects_non_link_sub_index_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cleaned_sessions: list[int] = []
    dummy_img = Image.new("RGB", (520, 620), (30, 30, 32))
    psnap = make_snapshot(dummy_img, window_id=205, title="Chat History for 杨阳")
    fake_session = OpenedForwardedCardSession(
        pid=999,
        main_wid=100,
        main_bounds=Rect(0, 0, 1080, 900),
        main_title="WeChat",
        message_area=Rect(300, 60, 760, 760),
        upward_sign=1,
        initial_bottom_sig=b"sig",
        viewport_moved=False,
        scrolls=0,
        outer_sender="OTHER",
        outer_sender_name="Bob",
        outer_card_title="Chat History for 杨阳",
        popup_stack=[({"window_id": 205, "title": "Chat History for 杨阳", "bounds": Rect(200, 80, 520, 620)}, True, "Chat History for 杨阳")],
    )

    monkeypatch.setattr(
        link_mod,
        "locate_and_open_outer_forwarded_card",
        lambda **_kw: (fake_session, psnap),
    )
    monkeypatch.setattr(
        link_mod,
        "cleanup_forwarded_session",
        lambda s: cleaned_sessions.append(s.main_wid if s is not None else -1),
    )

    def _fake_locate_wrong_kind(session: Any, _psnap: Any, **kwargs: Any) -> LocatedPopupSubItem:
        sub = ForwardedSubMessage(
            sender="杨阳",
            time="12-18 16:08",
            text="report.pdf\n24K",
            kind="file",
            file_name="report.pdf",
        )
        if not kwargs["accept_predicate"](sub):
            kwargs["wrong_kind_handler"](5, sub)
        raise AssertionError("unreachable")

    monkeypatch.setattr(link_mod, "locate_target_item_in_popup", _fake_locate_wrong_kind)
    req = link_mod.validate_read_chat_link_arguments(sub_index=5)
    with pytest.raises(link_mod.ChatLinkError) as exc_info:
        link_mod.read_chat_link_from_open_chat("♿FinNLP@ACL♿", req)
    assert exc_info.value.error_code == "not_a_link"
    assert exc_info.value.extra["kind"] == "file"
    assert cleaned_sessions == [100]

    # Happy-path forwarded link read via MCP server wrapper
    def _fake_locate_link(_session: Any, _psnap: Any, **_kwargs: Any) -> LocatedPopupSubItem:
        sub = ForwardedSubMessage(
            sender="杨阳",
            time="12-18 16:10",
            text="GPT-Ada来了\n新智元",
            kind="link",
            link_title="GPT-Ada来了",
            link_source="新智元",
        )
        raw = _PopupRawEntry(
            sender="杨阳",
            time="12-18 16:10",
            header_y=100.0,
            body_y0=122.0,
            body_y1=210.0,
            body_lines=[],
            is_closed=True,
            text=sub.text,
            kind="link",
            item_rect=Rect(68.0, 122.0, 260.0, 88.0),
            link_title="GPT-Ada来了",
            link_source="新智元",
        )
        return LocatedPopupSubItem(
            popup_win=fake_session.popup_stack[0][0],
            popup_snap=psnap,
            content_area=Rect(0, 50, 520, 560),
            raw_entry=raw,
            sub_message=sub,
            index_path=[6],
            leaf_title="Chat History for 杨阳",
        )

    monkeypatch.setattr(link_mod, "locate_target_item_in_popup", _fake_locate_link)
    monkeypatch.setattr(
        link_mod,
        "extract_link_from_webview",
        lambda *_a, **_kw: (
            "https://mp.weixin.qq.com/s/rx-ljcS8sNdB8Z9cm5B8Iw",
            None,
            False,
            "Network timeout rendering page",
        ),
    )
    monkeypatch.setattr(server_mod, "get_current_chat_name", lambda: "♿FinNLP@ACL♿")
    res = server_mod.read_chat_link(sub_index=6, include_content=True)
    assert res["ok"] is True
    assert res["chat_name"] == "♿FinNLP@ACL♿"
    assert res["url"] == "https://mp.weixin.qq.com/s/rx-ljcS8sNdB8Z9cm5B8Iw"
    assert res["link_title"] == "GPT-Ada来了"
    assert res["link_source"] == "新智元"
    assert res["sender"] == "OTHER"
    assert res["sender_name"] == "Bob"
    assert res["forwarded_title"] == "Chat History for 杨阳"
    assert res["sub_index"] == 6
    assert res["content"] is None
    assert res["content_error"] == "Network timeout rendering page"
    assert cleaned_sessions == [100, 100]


def test_extract_link_from_webview_supports_docked_split_view_and_click_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager
    from PIL import ImageDraw
    from conftest import make_dark_wechat_window

    def make_4pane(page_tag: int) -> Image.Image:
        base = make_dark_wechat_window(
            width=884,
            height=687,
            nav_x=60,
            sidebar_x=300,
            header_y=52,
            composer_y=487,
            with_bubbles=True,
        )
        full = Image.new("RGB", (1332, 687), (26, 26, 28))
        full.paste(base, (0, 0))
        d = ImageDraw.Draw(full)
        d.rectangle((884, 0, 887, 686), fill=(74, 74, 76))
        d.rectangle((888, 0, 1331, 46), fill=(36, 36, 38))
        d.rectangle(
            (888, 47, 1331, 686),
            fill=(244, 244, 246) if page_tag == 1 else (228, 236, 248),
        )
        d.rectangle((910, 90 + page_tag * 30, 1280, 130 + page_tag * 30), fill=(40, 60, 110))
        return full

    img_3pane = make_dark_wechat_window(
        width=888,
        height=687,
        nav_x=60,
        sidebar_x=300,
        header_y=52,
        composer_y=487,
        with_bubbles=True,
    )
    img_4pane_a = make_4pane(1)
    img_4pane_b = make_4pane(2)

    state: dict[str, Any] = {
        "mode": "3pane",
        "link_clicks": 0,
        "menu_open": False,
        "closed_wids": [],
        "scroll_pts": [],
        "more_clicks": [],
    }
    menu_win = {
        "window_id": 501,
        "title": "",
        "layer": 101,
        "bounds": Rect(1050.0, 44.0, 260.0, 420.0),
    }

    def fake_list_windows(_pid: int) -> list[dict[str, Any]]:
        b = (
            Rect(100.0, 80.0, 888.0, 687.0)
            if state["mode"] == "3pane"
            else Rect(100.0, 80.0, 1332.0, 687.0)
        )
        return [{"window_id": 100, "title": "Weixin", "bounds": b}]

    def fake_list_all(_pid: int, **kwargs: Any) -> list[dict[str, Any]]:
        excl = kwargs.get("exclude_window_ids", set())
        out = list(fake_list_windows(_pid))
        if state["menu_open"] and 501 not in excl:
            out.append(dict(menu_win))
        return out

    def fake_capture(w: dict[str, Any]) -> WindowSnapshot:
        wid = int(w["window_id"])
        if wid == 501:
            return make_snapshot(
                Image.new("RGB", (260, 420), (40, 40, 42)),
                bounds=menu_win["bounds"],
                window_id=501,
                title="",
            )
        cur_img = (
            img_3pane
            if state["mode"] == "3pane"
            else (img_4pane_a if state["mode"] == "docked_a" else img_4pane_b)
        )
        return make_snapshot(cur_img, bounds=w["bounds"], window_id=100, title="Weixin")

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 501:
            return [OCRTextBox("Copy Link", Rect(18.0, 74.0, 96.0, 18.0), 0.99)]
        # Docked sub-snapshot MUST be cropped to panel width (never full 1332x687!)
        assert snap.bounds.width <= 540.0
        if region is not None and region.height <= 95.0:
            return []
        label = (
            "Docked Article One Body Line"
            if state["mode"] == "docked_a"
            else "Docked Article Two Updated Body Line"
        )
        return [OCRTextBox(label, Rect(24.0, 96.0, 280.0, 22.0), 0.99)]

    fake_pb = _FakeStringPasteboard()

    def fake_click(sx: float, sy: float) -> None:
        if abs(sx - 520.0) <= 5.0 and abs(sy - 320.0) <= 5.0:
            state["link_clicks"] += 1
            # Simulate background click #1 ignored -> retry click #2 opens docked split-view!
            if state["link_clicks"] == 2:
                state["mode"] = "docked_a"
            elif state["link_clicks"] >= 3:
                state["mode"] = "docked_b"
        elif not state["menu_open"]:
            state["more_clicks"].append((sx, sy))
            state["menu_open"] = True
        else:
            state["menu_open"] = False
            url_val = (
                "https://example.com/article-one"
                if state["mode"] == "docked_a"
                else "https://example.com/article-two"
            )
            fake_pb.set_url(url_val)

    def fake_scroll(pt: tuple[float, float], _units: int) -> None:
        state["scroll_pts"].append(pt)

    @contextmanager
    def noop_ctx(*_a: Any, **_kw: Any):
        yield

    monkeypatch.setattr(link_mod, "list_wechat_windows", fake_list_windows)
    monkeypatch.setattr(link_mod, "list_all_wechat_cgwindows", fake_list_all)
    monkeypatch.setattr(link_mod, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(link_mod, "capture_window", fake_capture)
    monkeypatch.setattr(link_mod, "ocr_region", fake_ocr)
    monkeypatch.setattr(link_mod, "click_screen_point", fake_click)
    monkeypatch.setattr(link_mod, "post_scroll", fake_scroll)
    monkeypatch.setattr(link_mod, "preserve_general_pasteboard", noop_ctx)
    monkeypatch.setattr(link_mod, "require_foreground_session", noop_ctx)
    monkeypatch.setattr(link_mod, "target_window_context", noop_ctx)
    monkeypatch.setattr(
        link_mod,
        "_close_owned_popup_window",
        lambda _pid, wid, _mwid, _info: state["closed_wids"].append(wid),
    )
    monkeypatch.setattr(link_mod.time, "sleep", lambda _s: None)

    # Call 1: 3-pane -> background click #1 misses -> retry click #2 opens new docked panel
    host_snap_1 = make_snapshot(
        img_3pane, bounds=Rect(100.0, 80.0, 888.0, 687.0), window_id=100, title="Weixin"
    )
    url1, content1, trunc1, err1 = link_mod.extract_link_from_webview(
        999,
        100,
        100,
        host_snap_1,
        (420.0, 240.0),
        {100},
        include_content=True,
        max_scrolls=1,
        pasteboard=fake_pb,
    )
    assert state["link_clicks"] == 2
    assert url1 == "https://example.com/article-one"
    assert content1 == "Docked Article One Body Line"
    assert trunc1 is False and err1 is None
    # (...) click stayed strictly left of Q/Undock ([100 + 1332 - 84 = 1348]) inside docked panel (>= 988)
    assert state["more_clicks"] and 988.0 <= state["more_clicks"][-1][0] <= 1348.0
    # Scroll hovered inside docked panel (screen x >= 100 + 888 = 988), NEVER inside chat_pane!
    assert all(pt[0] >= 988.0 for pt in state["scroll_pts"])
    assert state["closed_wids"] == []

    # Call 2: pre-existing docked panel updates in-place to article two (also Works for wider 520pt panel)
    host_snap_2 = make_snapshot(
        img_4pane_a, bounds=Rect(100.0, 80.0, 1332.0, 687.0), window_id=100, title="Weixin"
    )
    url2, content2, trunc2, err2 = link_mod.extract_link_from_webview(
        999,
        100,
        100,
        host_snap_2,
        (420.0, 240.0),
        {100},
        include_content=True,
        max_scrolls=0,
        pasteboard=fake_pb,
    )
    assert url2 == "https://example.com/article-two"
    assert content2 == "Docked Article Two Updated Body Line"
    assert trunc2 is False and err2 is None
    assert state["closed_wids"] == []

    wide_dock_snap = make_snapshot(
        Image.new("RGB", (520, 687), (36, 36, 38)),
        bounds=Rect(888.0, 0.0, 520.0, 687.0),
        window_id=100,
        title="Weixin",
    )
    cands_wide, _ = link_mod._locate_webview_more_candidates(
        wide_dock_snap, is_docked=True
    )
    assert any(abs(cx - (520.0 - 106.5)) <= 1.0 for cx, _ in cands_wide)

