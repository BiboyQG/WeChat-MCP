from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
import pytest

import wechat_mcp.download_chat_media_utils as dl_mod
from wechat_mcp.download_chat_media_utils import (
    ContextMenuVerdict,
    MediaDownloadError,
    _ExtractedRawFile,
    _try_extract_via_copy,
    check_file_card_size_limit,
    finalize_downloaded_media_file,
    normalize_sub_index_path,
    validate_media_download_arguments,
)
import wechat_mcp.forwarded_media_utils as fmedia_mod
from wechat_mcp.forwarded_messages_utils import (
    DetectedForwardedCard,
    ForwardedSubMessage,
    _fuse_aligned_sub_message,
    detect_forwarded_card,
    merge_newer_forwarded_messages,
    parse_popup_frame_entries,
    parse_wechat_file_status,
    parse_wechat_size_to_bytes,
)
from wechat_mcp.fetch_messages_by_chat_utils import LocatedChatMessage
import wechat_mcp.mcp_server as server_mod
from wechat_mcp.wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    is_aux_preview_window_title,
    is_chat_history_window_title,
    is_excluded_main_window_title,
)


def _make_snapshot(
    img: Image.Image,
    bounds: Rect,
    window_id: int = 700,
    title: str = "Group Chat History",
) -> WindowSnapshot:
    return WindowSnapshot(
        window_id=window_id,
        title=title,
        bounds=bounds,
        cg_image=None,
        image_1x=img,
    )


def _paint_box(img: Image.Image, rect: Rect, rgb: tuple[int, int, int]) -> None:
    d = ImageDraw.Draw(img)
    d.rectangle(
        (int(rect.x), int(rect.y), int(rect.right) - 1, int(rect.bottom) - 1),
        fill=rgb,
    )


def test_group_chat_history_and_aux_preview_window_titles() -> None:
    for valid in (
        "Group Chat History",
        "group chat history",
        "Chat History",
        "Chat History for 杨阳",
        "Chat History for Alice and Bob",
        "群聊的聊天记录",
        "群組的聊天記錄",
    ):
        assert is_chat_history_window_title(valid), valid
        assert is_excluded_main_window_title(valid), valid

    for invalid in (
        "Search Chat History",
        "Manage Chat History",
        "Clear Chat History",
        "Back Up Chat History",
        "Recalled Group Chat History",
        "Chat History Discussion Group",
        "WeChat",
        "Weixin",
    ):
        assert not is_chat_history_window_title(invalid), invalid

    for aux in ("WeChat (Window)", "Weixin (Window)", "微信 (窗口)", "微信(視窗)"):
        assert is_aux_preview_window_title(aux), aux
        assert is_excluded_main_window_title(aux), aux

    # Verify outer main-chat card detection recognizes "Group Chat History"
    canvas = Image.new("RGB", (960, 760), (25, 25, 26))
    msg_area = Rect(300.0, 50.0, 660.0, 560.0)
    card_rect = Rect(368.0, 180.0, 246.0, 128.0)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle(
        (368, 180, 614, 308), radius=6, fill=(44, 44, 46)
    )
    d.line((380, 282, 602, 282), fill=(62, 62, 65), width=1)
    boxes = [
        OCRTextBox("Group Chat History", Rect(380.0, 192.0, 146.0, 16.0), 0.99),
        OCRTextBox("春日瘾或莫: [Link] GPT-Ada来了", Rect(380.0, 216.0, 210.0, 14.0), 0.99),
        OCRTextBox("春日瘾或莫: [Photo]", Rect(380.0, 236.0, 140.0, 14.0), 0.99),
        OCRTextBox("Chat History", Rect(380.0, 288.0, 76.0, 12.0), 0.99),
    ]
    _paint_box(canvas, boxes[0].rect, (232, 232, 235))
    for b in boxes[1:]:
        _paint_box(canvas, b.rect, (130, 130, 135))
    loc = LocatedChatMessage(
        sender="OTHER",
        text="\n".join(b.text for b in boxes),
        bubble_rect=card_rect,
        line_boxes=tuple(boxes),
        sender_name="Alice",
    )
    det = detect_forwarded_card(loc, canvas, msg_area)
    assert det is not None
    assert det.title == "Group Chat History"


def test_size_parsing_and_zero_click_size_guard() -> None:
    assert parse_wechat_size_to_bytes("23.5K Not Downloaded") == ("23.5K", 24064)
    assert parse_wechat_size_to_bytes("583.8M Not Downloaded") == (
        "583.8M",
        int(round(583.8 * 1024 * 1024)),
    )
    assert parse_wechat_size_to_bytes("1.5 GB") == (
        "1.5GB",
        int(round(1.5 * 1024**3)),
    )
    assert parse_wechat_file_status("583.8M Not Downloaded", has_size=True) == "not_downloaded"
    assert parse_wechat_file_status("23.5K", has_size=True) == "downloaded"
    assert parse_wechat_file_status("File expired", has_size=False) == "expired"

    with pytest.raises(MediaDownloadError) as exc_info:
        check_file_card_size_limit(
            "datas.zip\n583.8M Not Downloaded\n微信电脑版",
            "datas.zip",
            max_size_mb=100.0,
        )
    assert exc_info.value.error_code == "file_too_large"
    assert exc_info.value.extra["file_name"] == "datas.zip"
    assert exc_info.value.extra["file_size"] == "583.8M"

    # Already-downloaded large files are local copies and must NOT be blocked
    check_file_card_size_limit(
        "datas.zip\n583.8M\n微信电脑版",
        "datas.zip",
        max_size_mb=100.0,
    )


def test_popup_five_class_classifier_and_cross_frame_fusion() -> None:
    img = Image.new("RGB", (556, 760), (25, 25, 25))
    d = ImageDraw.Draw(img)
    content_area = Rect(0.0, 60.0, 556.0, 690.0)
    sec = (128, 128, 132)
    pri = (232, 232, 235)

    # 1. File card (y=96..196) with right-hand 'MD' icon
    d.rounded_rectangle((70, 96, 314, 196), radius=6, fill=(44, 44, 46))
    d.rounded_rectangle((264, 114, 302, 162), radius=4, fill=(88, 102, 130))

    # 2. Rich [Link] card (y=234..342) with right-hand white chain-link square + '00 财联社' footer
    d.rounded_rectangle((70, 234, 316, 342), radius=6, fill=(44, 44, 46))
    d.rounded_rectangle((258, 260, 304, 306), radius=4, fill=(235, 235, 235))

    # 3. Text-bearing screenshot (y=380..476): non-card wide chart image with text inside
    d.rectangle((70, 380, 440, 476), fill=(36, 62, 92))

    # 4. Plain text (y=514..534)
    # 5. Nested Group Chat History card (y=572..676)
    d.rounded_rectangle((70, 572, 314, 676), radius=6, fill=(44, 44, 46))

    specs: list[tuple[str, Rect, tuple[int, int, int]]] = [
        ("杨阳", Rect(70.0, 74.0, 28.0, 13.0), sec),
        ("2026-12-17 21:39", Rect(420.0, 74.0, 106.0, 13.0), sec),
        ("抽取范围排除名单与", Rect(78.0, 106.0, 126.0, 16.0), pri),
        ("...2-17.md", Rect(78.0, 126.0, 68.0, 14.0), pri),
        ("MD", Rect(274.0, 134.0, 20.0, 10.0), sec),
        ("23.5K Not Downloaded", Rect(78.0, 150.0, 138.0, 12.0), sec),
        ("e微信电脑版", Rect(78.0, 174.0, 78.0, 13.0), sec),
        # Entry 2: Rich link
        ("春日瘾或莫", Rect(70.0, 212.0, 62.0, 14.0), sec),
        ("2026-12-21 18:51", Rect(420.0, 212.0, 106.0, 13.0), sec),
        ("GPT-Ada来了", Rect(80.0, 246.0, 92.0, 17.0), pri),
        ("00 财联社", Rect(80.0, 318.0, 58.0, 13.0), sec),
        # Entry 3: Text-bearing screenshot
        ("春日瘾或莫", Rect(70.0, 358.0, 62.0, 14.0), sec),
        ("2026-12-22 05:12", Rect(420.0, 358.0, 106.0, 13.0), sec),
        ("Voyager chart PnL -42%", Rect(92.0, 412.0, 180.0, 15.0), pri),
        # Entry 4: Plain text
        ("春日瘾或莫", Rect(70.0, 492.0, 62.0, 14.0), sec),
        ("2026-12-22 05:13", Rect(420.0, 492.0, 106.0, 13.0), sec),
        ("亏麻了", Rect(70.0, 514.0, 44.0, 16.0), pri),
        # Entry 5: Nested Group Chat History
        ("Alice", Rect(70.0, 550.0, 40.0, 14.0), sec),
        ("2026-12-22 06:00", Rect(420.0, 550.0, 106.0, 13.0), sec),
        ("Group Chat History", Rect(80.0, 584.0, 136.0, 15.0), pri),
        ("Bob: inner msg", Rect(80.0, 610.0, 110.0, 13.0), sec),
        ("Chat History", Rect(80.0, 654.0, 74.0, 12.0), sec),
    ]
    ocr_boxes: list[OCRTextBox] = []
    for txt, r, col in specs:
        _paint_box(img, r, col)
        ocr_boxes.append(OCRTextBox(txt, r, 0.99))

    _, entries, _ = parse_popup_frame_entries(
        img, content_area, ocr_boxes, at_top=True, at_bottom=True
    )
    assert len(entries) == 5

    subs = [e.to_sub_message() for e in entries]
    for i, m in enumerate(subs, start=1):
        if m.kind is not None or m.is_forwarded:
            m.index = i

    assert subs[0].to_dict() == {
        "sender": "杨阳",
        "time": "2026-12-17 21:39",
        "text": "抽取范围排除名单与\n...2-17.md\nMD\n23.5K Not Downloaded\ne微信电脑版",
        "index": 1,
        "kind": "file",
        "file_name": "抽取范围排除名单与...2-17.md",
        "file_size": "23.5K",
        "file_status": "not_downloaded",
    }
    assert subs[1].to_dict() == {
        "sender": "春日瘾或莫",
        "time": "2026-12-21 18:51",
        "text": "GPT-Ada来了\n00 财联社",
        "index": 2,
        "kind": "link",
        "link_title": "GPT-Ada来了",
        "link_source": "财联社",
    }
    assert subs[2].kind == "image"
    assert subs[2].to_dict()["index"] == 3
    assert "Voyager chart" in subs[2].text
    # Plain text keeps exact 3-key backward-compatible schema!
    assert subs[3].to_dict() == {
        "sender": "春日瘾或莫",
        "time": "2026-12-22 05:13",
        "text": "亏麻了",
    }
    assert subs[4].to_dict()["kind"] == "forwarded"
    assert subs[4].to_dict()["is_forwarded"] is True
    assert subs[4].to_dict()["forwarded_title"] == "Group Chat History"

    # Cross-frame fusion upgrades clipped stub -> full structured file card
    clipped_stub = ForwardedSubMessage("杨阳", "2026-12-17 21:39", "抽取范围排除名单与")
    fused, upgraded = _fuse_aligned_sub_message(clipped_stub, subs[0])
    assert upgraded is True
    assert fused.kind == "file"
    assert fused.file_name == "抽取范围排除名单与...2-17.md"
    merged, _ = merge_newer_forwarded_messages([clipped_stub], [subs[0]])
    assert len(merged) == 1 and merged[0].kind == "file"


def test_copy_tiff_fallback_preserves_original_filename_and_extension(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    im = Image.new("RGB", (320, 200), (40, 120, 200))
    tiff_buf = io.BytesIO()
    im.save(tiff_buf, format="TIFF")
    tiff_bytes = tiff_buf.getvalue()

    class _FakeURL:
        def __init__(self, p: str) -> None:
            self._p = p

        def path(self) -> str:
            return self._p

        def startAccessingSecurityScopedResource(self) -> bool:
            return True

        def stopAccessingSecurityScopedResource(self) -> None:
            return None

    class _FakePB:
        def __init__(self) -> None:
            self._cc = 1

        def pasteboardItems(self) -> list[Any]:
            return []

        def types(self) -> list[str]:
            return []

        def clearContents(self) -> None:
            return None

        def changeCount(self) -> int:
            return self._cc

        def readObjectsForClasses_options_(self, *_a: Any) -> list[Any]:
            return [_FakeURL("/Users/x/Containers/WeChat/RWTemp/chart_capture.jpg")]

        def dataForType_(self, btype: str) -> bytes | None:
            return tiff_bytes if "tiff" in btype.lower() else None

    pb = _FakePB()

    def fake_click(_x: float, _y: float) -> None:
        pb._cc += 1

    monkeypatch.setattr(dl_mod, "click_screen_point", fake_click)
    monkeypatch.setattr(
        dl_mod.shutil,
        "copyfile",
        lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted")),
    )
    monkeypatch.setattr(dl_mod.Path, "stat", lambda self, *_a, **_kw: type("S", (), {"st_size": 12345})())

    extracted = _try_extract_via_copy(
        (100.0, 100.0),
        resolved_type="image",
        bubble_rect=Rect(0.0, 0.0, 240.0, 120.0),
        output_dir=tmp_path,
        pasteboard=pb,
    )
    assert extracted is not None
    assert extracted.source_filename == "chart_capture.jpg"
    assert extracted.from_raw_clipboard_bitmap is True

    # Restore real Path.stat for finalize_downloaded_media_file
    monkeypatch.undo()
    tmp_tiff = tmp_path / "raw.tiff"
    tmp_tiff.write_bytes(tiff_bytes)
    meta = finalize_downloaded_media_file(
        _ExtractedRawFile(
            temp_path=tmp_tiff,
            source_filename="chart_capture.jpg",
            from_raw_clipboard_bitmap=True,
            extraction_method="clipboard_bitmap:public.tiff",
        ),
        output_dir=tmp_path,
        resolved_type="image",
    )
    # Converted from TIFF -> PNG, so saved filename uses .png matching actual PNG bytes!
    assert meta["filename"] == "chart_capture.png"
    assert meta["mime_type"] == "image/png"
    assert meta["original_filename"] == "chart_capture.jpg"
    assert (tmp_path / "chart_capture.png").exists()


def test_forwarded_argument_validation(tmp_path: Path) -> None:
    assert normalize_sub_index_path(None) is None
    assert normalize_sub_index_path(5) == [5]
    assert normalize_sub_index_path([4, 2]) == [4, 2]
    for bad_sub in (0, -1, True, [], [1, 2, 3], [1, 0], [1, False], "2"):
        with pytest.raises(MediaDownloadError):
            normalize_sub_index_path(bad_sub)  # type: ignore[arg-type]

    out = validate_media_download_arguments(
        query="report",
        media_type="file",
        sender="OTHER",
        occurrence=1,
        output_dir=str(tmp_path),
        forwarded_query="Group Chat History",
        forwarded_occurrence=1,
        sub_index=[3, 1],
        max_size_mb=100.0,
    )
    assert out == tmp_path.resolve()

    res_err = server_mod.download_chat_media(
        chat_name="File Transfer",
        sub_index=[1, 2, 3],
        output_dir=str(tmp_path),
    )
    assert res_err["ok"] is False
    assert res_err["error_code"] == "invalid_argument"


def test_download_forwarded_media_undownloaded_file_and_link_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    popup_img = Image.new("RGB", (552, 708), (25, 25, 25))
    d = ImageDraw.Draw(popup_img)
    # Entry 1: Link card (y=110..215)
    d.rounded_rectangle((70, 110, 314, 215), radius=6, fill=(44, 44, 46))
    d.rounded_rectangle((258, 136, 304, 182), radius=4, fill=(235, 235, 235))
    # Entry 2: Not-downloaded small .md file (y=260..364)
    d.rounded_rectangle((70, 260, 314, 364), radius=6, fill=(44, 44, 46))
    d.rounded_rectangle((264, 282, 302, 330), radius=4, fill=(88, 102, 130))
    # Entry 3: Oversized 583.8M datas.zip (y=410..510)
    d.rounded_rectangle((70, 410, 314, 510), radius=6, fill=(44, 44, 46))
    d.rounded_rectangle((264, 430, 302, 478), radius=4, fill=(190, 130, 50))

    sec = (128, 128, 132)
    pri = (232, 232, 235)
    state = {"downloaded": False, "preview_open": False, "closed_wids": []}

    def build_boxes(downloaded: bool) -> list[OCRTextBox]:
        md_meta = "23.5K" if downloaded else "23.5K Not Downloaded"
        specs = [
            ("Alice", Rect(70, 88, 40, 14), sec),
            ("2026-12-21 18:51", Rect(420, 88, 104, 13), sec),
            ("GPT-Ada来了", Rect(80, 122, 92, 17), pri),
            ("00 财联社", Rect(80, 192, 58, 13), sec),
            ("杨阳", Rect(70, 238, 28, 14), sec),
            ("2026-12-17 21:39", Rect(420, 238, 104, 13), sec),
            ("抽取范围...2-17.md", Rect(78, 272, 138, 16), pri),
            (md_meta, Rect(78, 314, 136, 12), sec),
            ("微信电脑版", Rect(78, 342, 74, 13), sec),
            ("杨阳", Rect(70, 388, 28, 14), sec),
            ("2026-12-17 21:40", Rect(420, 388, 104, 13), sec),
            ("datas.zip", Rect(78, 422, 68, 15), pri),
            ("583.8M Not Downloaded", Rect(78, 456, 146, 12), sec),
            ("微信电脑版", Rect(78, 484, 74, 13), sec),
        ]
        out: list[OCRTextBox] = []
        for t, r, col in specs:
            _paint_box(popup_img, r, col)
            out.append(OCRTextBox(t, r, 0.99))
        return out

    popup_bounds = Rect(680.0, 180.0, 552.0, 708.0)
    popup_win = {"window_id": 801, "title": "Group Chat History", "bounds": popup_bounds}
    preview_win = {"window_id": 802, "title": "WeChat (Window)", "bounds": Rect(960, 40, 960, 1039)}

    def make_session() -> tuple[fmedia_mod.OpenedForwardedCardSession, WindowSnapshot]:
        sess = fmedia_mod.OpenedForwardedCardSession(
            pid=4321,
            main_wid=101,
            main_bounds=Rect(423, 0, 1080, 1080),
            main_title="Weixin",
            message_area=Rect(720, 55, 760, 880),
            upward_sign=1,
            initial_bottom_sig=b"sig",
            viewport_moved=False,
            scrolls=0,
            outer_sender="OTHER",
            outer_sender_name="Carol",
            outer_card_title="Group Chat History",
            popup_stack=[(popup_win, True, "Group Chat History")],
        )
        return (sess, _make_snapshot(popup_img, popup_bounds, window_id=801))

    monkeypatch.setattr(fmedia_mod, "activate_wechat", lambda: 4321)
    monkeypatch.setattr(fmedia_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fmedia_mod, "_close_save_panel_if_present", lambda: None)
    monkeypatch.setattr(fmedia_mod, "_inspect_and_handle_media_modals", lambda *_a, **_k: None)
    monkeypatch.setattr(fmedia_mod, "list_wechat_overlay_windows", lambda *_a, **_k: [])
    monkeypatch.setattr(
        fmedia_mod,
        "list_wechat_windows",
        lambda _pid: (
            [{"window_id": 101, "title": "Weixin", "bounds": Rect(423, 0, 1080, 1080)}, popup_win, preview_win]
            if state["preview_open"]
            else [{"window_id": 101, "title": "Weixin", "bounds": Rect(423, 0, 1080, 1080)}, popup_win]
        ),
    )
    monkeypatch.setattr(
        fmedia_mod,
        "locate_and_open_outer_forwarded_card",
        lambda **_k: make_session(),
    )
    monkeypatch.setattr(
        fmedia_mod,
        "capture_window",
        lambda w: _make_snapshot(popup_img, w["bounds"], window_id=w["window_id"], title=w["title"]),
    )
    monkeypatch.setattr(
        fmedia_mod,
        "ocr_region",
        lambda snap, _reg=None: (
            [
                OCRTextBox("抽取范围排除名单与Harness修改清单_2026-12-17.md", Rect(40, 16, 300, 18), 0.99),
                OCRTextBox("Requires 16GB RAM and 500MB disk", Rect(40, 120, 260, 16), 0.99),
            ]
            if snap.window_id == 802
            else build_boxes(state["downloaded"])
        ),
    )
    monkeypatch.setattr(
        fmedia_mod,
        "_close_owned_popup_window",
        lambda _pid, wid, _mwid, _info: (
            state["closed_wids"].append(wid),
            state.__setitem__("preview_open", False) if wid == 802 else None,
        ),
    )
    monkeypatch.setattr(fmedia_mod, "press_escape", lambda: None)

    # 1. Calling download on sub_index=1 (link card) raises media_not_downloadable
    with pytest.raises(MediaDownloadError) as link_err:
        fmedia_mod.download_forwarded_media_from_open_chat(
            "♿FinNLP@ACL♿",
            output_dir=tmp_path,
            sub_index_path=[1],
        )
    assert link_err.value.error_code == "media_not_downloadable"
    assert "read_chat_link" in str(link_err.value)
    assert 801 in state["closed_wids"]

    # 2. Calling download on sub_index=3 (583.8M datas.zip) fails zero-click with file_too_large
    state["closed_wids"].clear()
    with pytest.raises(MediaDownloadError) as size_err:
        fmedia_mod.download_forwarded_media_from_open_chat(
            "♿FinNLP@ACL♿",
            output_dir=tmp_path,
            sub_index_path=[3],
            max_size_mb=100.0,
        )
    assert size_err.value.error_code == "file_too_large"
    assert 801 in state["closed_wids"]

    # 3. Calling download on sub_index=2 (Not Downloaded 23.5K .md):
    #    1st right-click returns ['Forward...'] (accepted=False) -> left-click triggers preview ->
    #    state["downloaded"]=True -> preview 802 closed -> 2nd right-click accepted -> saved!
    state["closed_wids"].clear()

    def fake_left_click(_x: float, _y: float) -> None:
        state["preview_open"] = True
        state["downloaded"] = True

    monkeypatch.setattr(fmedia_mod, "click_screen_point", fake_left_click)
    monkeypatch.setattr(
        fmedia_mod,
        "_open_candidate_context_menu",
        lambda *_a, **_k: (
            ContextMenuVerdict(
                menu_detected=True,
                accepted=True,
                resolved_type="file",
                save_as_point=(820.0, 740.0),
            )
            if state["downloaded"]
            else ContextMenuVerdict(
                menu_detected=True,
                accepted=False,
                reject_reason="not_downloadable",
            )
        ),
    )

    def fake_extract(*_a: Any, **_k: Any) -> tuple[_ExtractedRawFile, Path | None]:
        tfile = tmp_path / ".staged_md.tmp"
        tfile.write_text("# 抽取范围排除名单与 Harness 修改清单\n", encoding="utf-8")
        return (
            _ExtractedRawFile(
                temp_path=tfile,
                source_filename="抽取范围排除名单与Harness修改清单_2026-12-17.md",
                from_raw_clipboard_bitmap=False,
                extraction_method="save_as_panel",
            ),
            None,
        )

    monkeypatch.setattr(fmedia_mod, "_extract_accepted_candidate", fake_extract)

    res = fmedia_mod.download_forwarded_media_from_open_chat(
        "♿FinNLP@ACL♿",
        output_dir=tmp_path,
        sub_index_path=[2],
        max_size_mb=100.0,
    )
    assert res["ok"] is True
    assert res["filename"] == "抽取范围排除名单与Harness修改清单_2026-12-17.md"
    assert res["media_type"] == "file"
    assert res["sender"] == "OTHER"
    assert res["sender_name"] == "Carol"
    assert res["forwarded_title"] == "Group Chat History"
    assert res["sub_index"] == 2
    assert res["sub_sender"] == "杨阳"
    assert 802 in state["closed_wids"]
    assert 801 in state["closed_wids"]


def test_classifier_and_size_guard_edge_cases_regression(tmp_path: Path) -> None:
    # 1. Filename containing '128K' or '10K-' + split-line 'Not Downloaded' must NOT bypass size guard
    with pytest.raises(MediaDownloadError) as exc1:
        check_file_card_size_limit(
            "GPT-4-128K-dataset.zip\n583.8M Not Downloaded\n微信电脑版",
            "GPT-4-128K-dataset.zip",
            max_size_mb=100.0,
        )
    assert exc1.value.error_code == "file_too_large"
    assert exc1.value.extra["file_size"] == "583.8M"

    with pytest.raises(MediaDownloadError) as exc2:
        check_file_card_size_limit(
            "datas.zip\n583.8M\nNot Downloaded\n微信电脑版",
            "datas.zip",
            max_size_mb=100.0,
        )
    assert exc2.value.error_code == "file_too_large"

    # Progress strings must classify as 'downloading' and extract denominator total size
    assert parse_wechat_file_status("12.3M / 58.3M", has_size=True) == "downloading"
    assert parse_wechat_file_status("35%", has_size=False) == "downloading"
    assert parse_wechat_size_to_bytes("12.3M / 583.8M") == (
        "583.8M",
        int(round(583.8 * 1024 * 1024)),
    )
    assert parse_wechat_size_to_bytes("12.3 / 583.8M") == (
        "583.8M",
        int(round(583.8 * 1024 * 1024)),
    )
    with pytest.raises(MediaDownloadError) as exc_prog:
        check_file_card_size_limit(
            "big.zip\n12.3 / 583.8M\n微信电脑版",
            "big.zip",
            max_size_mb=100.0,
        )
    assert exc_prog.value.error_code == "file_too_large"

    # 2. Popup classifier edge cases:
    #    - Plain text with '16G' / 'Qwen-7B' stays 3-key plain text
    #    - Rich link with '128K 上下文' or '已过期' in summary stays kind='link'
    #    - File card named 'Transfer_Learning_Survey.pdf' stays kind='file'
    #    - 240x110pt colorful screenshot with text stays kind='image'
    img = Image.new("RGB", (556, 780), (25, 25, 25))
    d = ImageDraw.Draw(img)
    content_area = Rect(0.0, 60.0, 556.0, 700.0)
    sec = (128, 128, 132)
    pri = (232, 232, 235)

    # Entry 1 (y=80..115): plain text mentioning 16G & Qwen-7B
    # Entry 2 (y=150..258): rich link mentioning 128K context & 已过期
    d.rounded_rectangle((70, 150, 316, 258), radius=6, fill=(44, 44, 46))
    d.rounded_rectangle((258, 176, 304, 222), radius=4, fill=(235, 235, 235))
    # Entry 3 (y=295..395): file card with 'Transfer' in filename
    d.rounded_rectangle((70, 295, 314, 395), radius=6, fill=(44, 44, 46))
    d.rounded_rectangle((264, 315, 302, 363), radius=4, fill=(180, 65, 65))
    # Entry 4 (y=435..545): 240pt-wide colorful chart screenshot (width inside 168..340pt!) with text
    d.rectangle((70, 435, 310, 545), fill=(24, 92, 168))

    specs: list[tuple[str, Rect, tuple[int, int, int]]] = [
        ("Alice", Rect(70, 64, 40, 13), sec),
        ("10:01", Rect(470, 64, 45, 13), sec),
        ("显存还剩 16G 跑 Qwen-7B 够了", Rect(70, 84, 210, 16), pri),
        ("Bob", Rect(70, 128, 32, 13), sec),
        ("10:02", Rect(470, 128, 45, 13), sec),
        ("新模型发布", Rect(80, 160, 90, 16), pri),
        ("支持 128K 上下文，旧版体验券已过期", Rect(80, 184, 170, 13), sec),
        ("00 机器之心", Rect(80, 234, 68, 13), sec),
        ("Carol", Rect(70, 274, 42, 13), sec),
        ("10:03", Rect(470, 274, 45, 13), sec),
        ("Transfer_Learning_Survey.pdf", Rect(78, 308, 174, 15), pri),
        ("4.2M Not Downloaded", Rect(78, 340, 132, 12), sec),
        ("微信电脑版", Rect(78, 368, 72, 13), sec),
        ("Dave", Rect(70, 412, 38, 13), sec),
        ("10:04", Rect(470, 412, 45, 13), sec),
        (" Sharpe 2.41", Rect(96, 476, 110, 15), pri),
    ]
    boxes: list[OCRTextBox] = []
    for txt, r, col in specs:
        _paint_box(img, r, col)
        boxes.append(OCRTextBox(txt, r, 0.99))

    _, entries, _ = parse_popup_frame_entries(
        img, content_area, boxes, at_top=True, at_bottom=True
    )
    assert len(entries) == 4
    d0 = entries[0].to_sub_message().to_dict()
    assert set(d0.keys()) == {"sender", "time", "text"}
    assert entries[1].kind == "link"
    assert entries[1].link_source == "机器之心"
    assert entries[2].kind == "file"
    assert entries[2].file_name == "Transfer_Learning_Survey.pdf"
    assert entries[3].kind == "image"

    # 3. clipboard_bitmap:public.png (from_raw_clipboard_bitmap=False) normalizes .jpg -> .png
    im_png = Image.new("RGB", (120, 90), (10, 80, 140))
    p_tmp = tmp_path / "clip.png.tmp"
    im_png.save(p_tmp, format="PNG")
    meta_png = finalize_downloaded_media_file(
        _ExtractedRawFile(
            temp_path=p_tmp,
            source_filename="photo.jpg",
            from_raw_clipboard_bitmap=False,
            extraction_method="clipboard_bitmap:public.png",
        ),
        output_dir=tmp_path,
        resolved_type="image",
    )
    assert meta_png["filename"] == "photo.png"
    assert meta_png["mime_type"] == "image/png"
    assert meta_png["original_filename"] == "photo.jpg"


def test_duplicate_photos_across_scrolled_popup_frames_exact_dp_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Frame 0 has [#1 Alice 14:05 photo, #2 Bob 14:05 text];
    # Frame 1 scrolls down so #1 leaves the top and [#2 Bob 14:05 text, #3 Alice 14:05 photo] are visible.
    # Asking for `sub_index=[3]` MUST locate #3 on Frame 1 (never colliding backward with #1!).
    f0 = Image.new("RGB", (552, 420), (25, 25, 25))
    d0 = ImageDraw.Draw(f0)
    d0.rectangle((70, 95, 220, 195), fill=(70, 120, 170))
    f1 = Image.new("RGB", (552, 420), (25, 25, 25))
    d1 = ImageDraw.Draw(f1)
    d1.rectangle((70, 210, 220, 320), fill=(170, 110, 70))

    sec = (128, 128, 132)
    pri = (232, 232, 235)
    b0 = [
        OCRTextBox("Alice", Rect(70, 72, 42, 13), 0.99),
        OCRTextBox("14:05", Rect(468, 72, 42, 13), 0.99),
        OCRTextBox("Bob", Rect(70, 230, 34, 13), 0.99),
        OCRTextBox("14:05", Rect(468, 230, 42, 13), 0.99),
        OCRTextBox("looks good", Rect(70, 252, 92, 15), 0.99),
    ]
    for box, col in zip(b0, (sec, sec, sec, sec, pri), strict=True):
        _paint_box(f0, box.rect, col)

    b1 = [
        OCRTextBox("Bob", Rect(70, 72, 34, 13), 0.99),
        OCRTextBox("14:05", Rect(468, 72, 42, 13), 0.99),
        OCRTextBox("looks good", Rect(70, 94, 92, 15), 0.99),
        OCRTextBox("Alice", Rect(70, 186, 42, 13), 0.99),
        OCRTextBox("14:05", Rect(468, 186, 42, 13), 0.99),
    ]
    for box, col in zip(b1, (sec, sec, pri, sec, sec), strict=True):
        _paint_box(f1, box.rect, col)

    p_bounds = Rect(680, 180, 552, 420)
    p_win = {"window_id": 811, "title": "Group Chat History", "bounds": p_bounds}
    sess = fmedia_mod.OpenedForwardedCardSession(
        pid=4321,
        main_wid=101,
        main_bounds=Rect(423, 0, 1080, 1080),
        main_title="Weixin",
        message_area=Rect(720, 55, 760, 880),
        upward_sign=1,
        initial_bottom_sig=b"sig",
        viewport_moved=False,
        scrolls=0,
        outer_sender="OTHER",
        outer_sender_name="Carol",
        outer_card_title="Group Chat History",
        popup_stack=[(p_win, True, "Group Chat History")],
    )
    frame_idx = {"i": 0}
    monkeypatch.setattr(fmedia_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        fmedia_mod,
        "detect_popup_content_area",
        lambda _im: Rect(0.0, 56.0, 552.0, 356.0),
    )
    monkeypatch.setattr(
        fmedia_mod,
        "post_scroll",
        lambda *_a: frame_idx.__setitem__("i", 1),
    )
    monkeypatch.setattr(
        fmedia_mod,
        "list_wechat_windows",
        lambda _pid: [p_win],
    )
    monkeypatch.setattr(
        fmedia_mod,
        "capture_window",
        lambda _w: _make_snapshot(f0 if frame_idx["i"] == 0 else f1, p_bounds, window_id=811),
    )
    monkeypatch.setattr(
        fmedia_mod,
        "ocr_region",
        lambda snap, _ca=None: b0 if snap.image_1x is f0 else b1,
    )

    loc = fmedia_mod.locate_target_item_in_popup(
        sess,
        _make_snapshot(f0, p_bounds, window_id=811),
        sub_index_path=[3],
        accept_predicate=lambda m: m.kind == "image",
        query=None,
        occurrence=1,
        not_found_code="forwarded_item_not_found",
        wrong_kind_handler=None,
        error_cls=MediaDownloadError,
    )
    assert loc.index_path == [3]
    assert loc.sub_message.sender == "Alice"
    assert loc.raw_entry.item_rect is not None
    assert loc.raw_entry.item_rect.y >= 200.0


def test_forwarded_card_matches_query_tolerates_preview_ocr_jitter_without_title_collision() -> None:
    card = DetectedForwardedCard(
        title="Chat History for 杨阳",
        title_line_count=1,
        bubble_rect=Rect(369.0, 163.0, 247.0, 140.0),
        click_point=(420.0, 210.0),
    )
    loc = LocatedChatMessage(
        sender="OTHER",
        text=(
            "Chat History for 杨阳\n"
            "杨阳：[File] datas.zip\n"
            "杨阳：这是我模型搞了好几轮的结果\n"
            "Chat History"
        ),
        bubble_rect=card.bubble_rect,
        line_boxes=(),
        sender_name="杨阳",
    )
    assert fmedia_mod.forwarded_card_matches_query(card, loc, "杨阳：[File] datas.zipl")
    assert not fmedia_mod.forwarded_card_matches_query(card, loc, "Chat History for 张伟")
    assert not fmedia_mod.forwarded_card_matches_query(card, loc, "Chat History for Bob")

    narrow_loc = LocatedChatMessage(
        sender="OTHER",
        text=(
            "Chat History for 杨阳\n"
            "杨阳：[File] datas.zip\n"
            "Chat Hist..."
        ),
        bubble_rect=card.bubble_rect,
        line_boxes=(),
        sender_name="杨阳",
    )
    assert not fmedia_mod.forwarded_card_matches_query(card, narrow_loc, "Chat History for 张伟")
    assert not fmedia_mod.forwarded_card_matches_query(card, narrow_loc, "Chat History for Bob")


def test_drive_save_panel_ax_fallback_clicks_path_field_and_sends_two_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import nullcontext

    stage_dir = tmp_path / "stage"
    out_dir = tmp_path / "out"
    stage_dir.mkdir()
    out_dir.mkdir()

    path_tf = {
        dl_mod.kAXIdentifierAttribute: "PathTextField",
        dl_mod.kAXValueAttribute: "",
        dl_mod.kAXFocusedAttribute: True,
    }
    ok_btn = {
        dl_mod.kAXIdentifierAttribute: "OKButton",
        dl_mod.kAXEnabledAttribute: True,
    }
    goto_win = {
        dl_mod.kAXIdentifierAttribute: "GoToWindow",
        "children": [path_tf],
    }
    save_panel: dict[str, Any] = {
        dl_mod.kAXIdentifierAttribute: "save-panel",
        "children": [goto_win, ok_btn],
    }
    panel_open = {"open": True}
    clicks: list[tuple[float, float]] = []
    pasted: list[str] = []
    return_presses = {"after_paste": 0}

    def fake_find_ax(root: Any, ident: str) -> Any | None:
        if not isinstance(root, dict):
            return None
        if root.get(dl_mod.kAXIdentifierAttribute) == ident:
            return root
        for ch in root.get("children", []):
            hit = fake_find_ax(ch, ident)
            if hit is not None:
                return hit
        return None

    def fake_set_attr(el: Any, attr: str, val: Any) -> int:
        el[attr] = val
        return 0

    def fake_send_key(key: int, _mods: int) -> None:
        if key == dl_mod.KEY_RETURN and pasted:
            return_presses["after_paste"] += 1
            # First Return after paste dismisses autocomplete; second confirms GoToWindow.
            if return_presses["after_paste"] >= 2:
                save_panel["children"] = [ok_btn]

    def fake_perform_action(el: Any, _act: str) -> int:
        if el is ok_btn:
            (stage_dir / "report.md").write_bytes(b"# saved via fallback\n")
            panel_open["open"] = False
        return 0

    monkeypatch.setattr(dl_mod, "require_foreground_session", lambda *_a, **_kw: nullcontext())
    monkeypatch.setattr(dl_mod, "click_screen_point", lambda x, y: clicks.append((x, y)))
    monkeypatch.setattr(dl_mod, "_inspect_and_handle_media_modals", lambda *_a: None)
    monkeypatch.setattr(dl_mod, "get_wechat_ax_app", lambda: {"app": True})
    monkeypatch.setattr(dl_mod, "_find_save_panel_ax", lambda _app: save_panel if panel_open["open"] else None)
    monkeypatch.setattr(dl_mod, "_find_ax_by_identifier", fake_find_ax)
    monkeypatch.setattr(dl_mod, "ax_get", lambda el, attr: el.get(attr) if isinstance(el, dict) else None)
    monkeypatch.setattr(dl_mod, "axvalue_to_point", lambda _v: (400.0, 300.0))
    monkeypatch.setattr(dl_mod, "axvalue_to_size", lambda _v: (200.0, 24.0))
    monkeypatch.setattr(dl_mod, "AXUIElementSetAttributeValue", fake_set_attr)
    monkeypatch.setattr(dl_mod, "AXUIElementPerformAction", fake_perform_action)
    monkeypatch.setattr(dl_mod, "paste_text", lambda txt, select_all=True: pasted.append(txt))
    monkeypatch.setattr(dl_mod, "send_key_with_modifiers", fake_send_key)
    monkeypatch.setattr(dl_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        dl_mod,
        "poll_until",
        lambda fn, **_kw: fn(),
    )

    extracted = dl_mod._drive_save_panel_to_staging_dir(
        1234,
        (200.0, 150.0),
        stage_dir,
        set(),
        is_cloud_download=False,
        output_dir=out_dir,
    )
    assert clicks == [(200.0, 150.0), (500.0, 312.0)]
    assert pasted == [str(stage_dir)]
    assert return_presses["after_paste"] == 2
    assert extracted.source_filename == "report.md"
    assert extracted.temp_path.read_bytes() == b"# saved via fallback\n"




