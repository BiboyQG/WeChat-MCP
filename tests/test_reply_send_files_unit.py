from __future__ import annotations

import os
from pathlib import Path

import AppKit
from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot
import wechat_mcp.reply_to_messages_by_chat_utils as rmu
from wechat_mcp.reply_to_messages_by_chat_utils import (
    FileSendError,
    ensure_composer_ready_for_files,
    send_files,
    validate_reply_file_paths,
)
import wechat_mcp.wechat_accessibility as wx_ax
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


def _make_light_wechat_window(
    width: int = 960,
    height: int = 640,
    *,
    nav_x: int = 60,
    sidebar_x: int = 280,
    header_y: int = 51,
    composer_y: int = 500,
) -> Image.Image:
    im = Image.new("RGB", (width, height), (250, 250, 250))
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, nav_x - 1, height - 1), fill=(233, 233, 233))
    d.line((nav_x, 0, nav_x, height - 1), fill=(220, 220, 222))
    d.rectangle((nav_x + 1, 0, sidebar_x - 1, height - 1), fill=(238, 238, 240))
    d.line((sidebar_x, 0, sidebar_x, height - 1), fill=(220, 220, 222))
    d.rectangle((sidebar_x + 1, 0, width - 1, header_y - 1), fill=(247, 247, 247))
    d.line((sidebar_x + 1, header_y, width - 1, header_y), fill=(232, 232, 234))
    d.line((sidebar_x + 1, composer_y, width - 1, composer_y), fill=(232, 232, 234))
    return im


def test_validate_reply_file_paths_matrix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert validate_reply_file_paths(None) == ([], False)
    assert validate_reply_file_paths("") == ([], False)
    assert validate_reply_file_paths("   ") == ([], False)
    assert validate_reply_file_paths([]) == ([], False)

    f1 = tmp_path / "report_中文 1.pdf"
    f1.write_bytes(b"%PDF-1.4 sample")
    f2 = tmp_path / "chart.png"
    f2.write_bytes(b"\x89PNG\r\n\x1a\n1234")
    sym = tmp_path / "link_to_report.pdf"
    sym.symlink_to(f1)

    paths_single, has_req = validate_reply_file_paths(f"  {sym}  ")
    assert has_req is True
    assert paths_single == [f1.resolve()]

    paths_multi, has_req_m = validate_reply_file_paths([str(f1), str(f2)])
    assert has_req_m is True
    assert paths_multi == [f1.resolve(), f2.resolve()]

    # Invalid argument cases (empty element in list, wrong types, > 9 files)
    for bad in ([str(f1), "  "], [123], 42, True):
        with pytest.raises(FileSendError) as err_arg:
            validate_reply_file_paths(bad)
        assert err_arg.value.error_code == "invalid_argument"

    with pytest.raises(FileSendError) as err_many:
        validate_reply_file_paths([str(f1)] * 10)
    assert err_many.value.error_code == "invalid_argument"

    # Missing file & broken symlink -> file_not_found
    with pytest.raises(FileSendError) as err_miss:
        validate_reply_file_paths(str(tmp_path / "missing.txt"))
    assert err_miss.value.error_code == "file_not_found"

    broken_sym = tmp_path / "broken_link.txt"
    broken_sym.symlink_to(tmp_path / "nonexistent_target.txt")
    with pytest.raises(FileSendError) as err_broken:
        validate_reply_file_paths(str(broken_sym))
    assert err_broken.value.error_code == "file_not_found"
    assert "symbolic link" in err_broken.value.message.lower()

    # Symlink loop, directory / .app bundle, 0-byte file, FIFO, unreadable -> invalid_file
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(FileSendError) as err_loop:
        validate_reply_file_paths(str(loop_a))
    assert err_loop.value.error_code == "invalid_file"

    bundle_dir = tmp_path / "Demo.app"
    bundle_dir.mkdir()
    with pytest.raises(FileSendError) as err_dir:
        validate_reply_file_paths(str(bundle_dir))
    assert err_dir.value.error_code == "invalid_file"

    empty_f = tmp_path / "empty.txt"
    empty_f.write_bytes(b"")
    with pytest.raises(FileSendError) as err_empty:
        validate_reply_file_paths(str(empty_f))
    assert err_empty.value.error_code == "invalid_file"

    fifo_p = tmp_path / "pipe.fifo"
    os.mkfifo(fifo_p)
    with pytest.raises(FileSendError) as err_fifo:
        validate_reply_file_paths(str(fifo_p))
    assert err_fifo.value.error_code == "invalid_file"

    monkeypatch.setattr(rmu.os, "access", lambda _p, _m: False)
    with pytest.raises(FileSendError) as err_perm:
        validate_reply_file_paths(str(f1))
    assert err_perm.value.error_code == "invalid_file"


def test_preserve_general_pasteboard_and_file_url_roundtrip_on_isolated_pasteboard(
    tmp_path: Path,
) -> None:
    priv_pb = AppKit.NSPasteboard.pasteboardWithUniqueName()
    try:
        priv_pb.clearContents()
        priv_pb.setString_forType_("original-user-clipboard-秘密", AppKit.NSPasteboardTypeString)

        sample = tmp_path / "文档 sample.txt"
        sample.write_text("hello", encoding="utf-8")

        events: list[str] = []
        with pytest.raises(RuntimeError, match="boom"):
            with wx_ax.preserve_general_pasteboard(pb=priv_pb) as pb:
                assert wx_ax.write_file_urls_to_pasteboard(pb, [sample]) is True
                urls = pb.readObjectsForClasses_options_([AppKit.NSURL], None)
                assert urls and Path(str(urls[0].path())).resolve() == sample.resolve()
                # During `with` scope, user text is NOT yet restored
                assert pb.stringForType_(AppKit.NSPasteboardTypeString) != "original-user-clipboard-秘密"
                events.append("wrote_url")
                raise RuntimeError("boom")

        assert events == ["wrote_url"]
        assert (
            priv_pb.stringForType_(AppKit.NSPasteboardTypeString)
            == "original-user-clipboard-秘密"
        )
    finally:
        priv_pb.releaseGlobally()


def test_ensure_composer_ready_for_files_draft_guard_and_stale_quote_dismissal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    w, h = 960, 640
    chip_rect = Rect(296.0, 548.0, 220.0, 24.0)
    state = {"has_draft": False, "has_chip": True}

    def _render() -> WindowSnapshot:
        im = make_dark_wechat_window(
            w, h, nav_x=60, sidebar_x=280, header_y=51, composer_y=500
        )
        d = ImageDraw.Draw(im)
        if state["has_draft"]:
            d.rectangle((298, 514, 412, 526), fill=(224, 224, 228))
        else:
            # Focused 2pt vertical home caret only
            d.rectangle((296, 512, 297, 528), fill=(224, 224, 228))
        if state["has_chip"]:
            d.rounded_rectangle(
                (
                    int(chip_rect.x),
                    int(chip_rect.y),
                    int(chip_rect.right - 1),
                    int(chip_rect.bottom - 1),
                ),
                radius=4,
                fill=(54, 54, 56),
            )
        return make_snapshot(im, window_id=10)

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 777)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(w), float(h))},
    )
    monkeypatch.setattr(rmu, "capture_window", lambda _w: _render())
    monkeypatch.setattr(
        rmu,
        "click_screen_point",
        lambda sx, sy: (
            state.__setitem__("has_chip", False)
            if state["has_chip"]
            and Rect(chip_rect.right - 24.0, chip_rect.y, 24.0, chip_rect.height).contains_point(
                sx, sy
            )
            else None
        ),
    )
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    # 1. When BOTH stale quote chip AND unsent text draft exist, fail-fast composer_has_draft
    #    MUST NOT click '×' or destroy the user's QuoteChip!
    state["has_draft"] = True
    state["has_chip"] = True
    with pytest.raises(FileSendError) as err_both:
        ensure_composer_ready_for_files(preserve_quote_chip_for_quote_reply=False)
    assert err_both.value.error_code == "composer_has_draft"
    assert state["has_chip"] is True
    assert state["has_draft"] is True

    # 2. Orphan stale quote chip (no text draft) is dismissed automatically when not quoting
    state["has_draft"] = False
    ensure_composer_ready_for_files(preserve_quote_chip_for_quote_reply=False)
    assert state["has_chip"] is False


def test_send_files_inline_light_pure_white_custom_shortcut_fallback_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f_white = tmp_path / "white_slide.png"
    f_white.write_bytes(b"\x89PNG\r\n\x1a\nwhite")
    f_doc = tmp_path / "paper.pdf"
    f_doc.write_bytes(b"%PDF-1.4 doc")

    # Light Mode 500x444 compact (<58pt composer_h=52pt!) where:
    # - pasting f_white renders ONLY a pure-white (255,255,255) thumbnail on (250,250,250)
    #   + active green Send button in the bottom-right toolbar;
    # - pressing Return does NOTHING (simulating user set Send shortcut to Cmd+Return);
    # - fallback clicks the active green Send button ONCE (draining attachment & green button),
    #   and remembers prefer_send_button=True for f_doc!
    w, h = 500, 444
    comp_y = 392  # composer_h = 52pt (<58pt compact branch!)
    send_btn_rect = Rect(434.0, 412.0, 54.0, 24.0)
    st = {
        "attached": False,
        "return_count": 0,
        "paste_count": 0,
        "send_btn_clicks": 0,
        "clipboard_restored_before_send": False,
        "in_pb_scope": False,
        "block_all_sends": False,
        "cleared_count": 0,
    }

    from contextlib import contextmanager

    @contextmanager
    def _fake_preserve_pb():
        st["in_pb_scope"] = True
        try:
            yield object()
        finally:
            st["in_pb_scope"] = False

    def _render_light() -> WindowSnapshot:
        im = _make_light_wechat_window(
            w, h, nav_x=60, sidebar_x=136, header_y=51, composer_y=comp_y
        )
        d = ImageDraw.Draw(im)
        if st["attached"]:
            # Pure-white (255,255,255) thumbnail on (250,250,250) Light Mode!
            d.rectangle((146, 395, 182, 405), fill=(255, 255, 255))
            # Active WeChat green Send button
            d.rounded_rectangle(
                (
                    int(send_btn_rect.x),
                    int(send_btn_rect.y),
                    int(send_btn_rect.right),
                    int(send_btn_rect.bottom),
                ),
                radius=4,
                fill=(7, 193, 96),
            )
        else:
            d.rounded_rectangle(
                (
                    int(send_btn_rect.x),
                    int(send_btn_rect.y),
                    int(send_btn_rect.right),
                    int(send_btn_rect.bottom),
                ),
                radius=4,
                fill=(230, 230, 232),
            )
        return make_snapshot(im, window_id=10)

    def _on_key(keycode: int, flags: int) -> None:
        if keycode == wx_ax.KEY_V:
            assert st["in_pb_scope"] is True
            st["paste_count"] += 1
            st["attached"] = True
        elif keycode == wx_ax.KEY_Z and not st["block_all_sends"]:
            st["attached"] = False

    def _on_return() -> None:
        if not st["in_pb_scope"]:
            st["clipboard_restored_before_send"] = True
        st["return_count"] += 1
        # Simulate user configured Cmd+Return so plain Return leaves attachment unsent!

    def _on_click(sx: float, sy: float) -> None:
        if st["attached"] and send_btn_rect.contains_point(sx, sy):
            assert st["in_pb_scope"] is False
            st["clipboard_restored_before_send"] = True
            st["send_btn_clicks"] += 1
            if not st["block_all_sends"]:
                st["attached"] = False

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 321)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(w), float(h))},
    )
    monkeypatch.setattr(rmu, "capture_window", lambda _w: _render_light())
    monkeypatch.setattr(rmu, "list_wechat_windows", lambda _p: [{"window_id": 10, "title": "Weixin", "bounds": Rect(0.0, 0.0, float(w), float(h))}])
    monkeypatch.setattr(rmu, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        rmu,
        "ocr_region",
        lambda _s, _r=None: [OCRTextBox("Send", send_btn_rect, 0.99)],
    )
    monkeypatch.setattr(rmu, "preserve_general_pasteboard", _fake_preserve_pb)
    monkeypatch.setattr(rmu, "write_file_urls_to_pasteboard", lambda _pb, _ps: True)
    monkeypatch.setattr(rmu, "send_key_with_modifiers", _on_key)
    monkeypatch.setattr(rmu, "press_return", _on_return)
    monkeypatch.setattr(rmu, "click_screen_point", _on_click)
    monkeypatch.setattr(
        rmu,
        "clear_focused_text",
        lambda: (st.__setitem__("cleared_count", st["cleared_count"] + 1) or st.__setitem__("attached", False)),
    )
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    sent = send_files([f_white, f_doc], after_text_send=True)
    assert sent == [str(f_white), str(f_doc)]
    assert st["clipboard_restored_before_send"] is True
    assert st["paste_count"] == 2  # Zero duplicate pastes!
    assert st["return_count"] == 1  # File #2 skipped Return and clicked Send directly!
    assert st["send_btn_clicks"] == 2

    # Failure cleanup test: if both Return and Send button fail on file #2, file #1 stays in
    # sent_files and unsent inline attachment is cleaned up via clear_focused_text()!
    st.update({"attached": False, "paste_count": 0, "send_btn_clicks": 0, "cleared_count": 0})

    def _on_click_fail_2nd(sx: float, sy: float) -> None:
        if st["attached"] and send_btn_rect.contains_point(sx, sy):
            st["send_btn_clicks"] += 1
            if st["paste_count"] == 1:
                st["attached"] = False
            # On paste_count == 2, keep attached=True to simulate stuck composer!

    st["block_all_sends"] = True
    monkeypatch.setattr(rmu, "click_screen_point", _on_click_fail_2nd)
    with pytest.raises(FileSendError) as err_stuck:
        send_files([f_white, f_doc])
    assert err_stuck.value.error_code == "file_send_failed"
    assert err_stuck.value.sent_files == [str(f_white)]
    assert err_stuck.value.failed_file == str(f_doc)
    assert st["cleared_count"] == 1
    assert st["attached"] is False


def test_send_files_external_confirm_modal_and_darkened_in_window_rejection_sheet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f_ok = tmp_path / "archive.zip"
    f_ok.write_bytes(b"PK\x03\x04zipdata")
    f_huge = tmp_path / "huge.bin"
    f_huge.write_bytes(b"0123456789")

    w, h = 960, 640
    modal_win = {
        "window_id": 88,
        "title": "Weixin",
        "bounds": Rect(320.0, 180.0, 320.0, 220.0),
    }
    send_box_rect = Rect(190.0, 174.0, 88.0, 26.0)
    cancel_box_rect = Rect(86.0, 174.0, 76.0, 26.0)
    sheet_ok_rect = Rect(446.0, 366.0, 72.0, 26.0)

    mode = {"cur": "confirm_external", "modal_open": False, "scrim_open": False, "returns": 0}

    def _render_main() -> WindowSnapshot:
        im = make_dark_wechat_window(
            w, h, nav_x=60, sidebar_x=280, header_y=51, composer_y=500
        )
        if mode["scrim_open"]:
            # Darkened/shifted modal scrim across entire main window (must NOT be mistaken for inline paste!)
            im = im.point(lambda v: max(0, v - 16))
            d = ImageDraw.Draw(im)
            d.rounded_rectangle((310, 210, 650, 410), radius=8, fill=(52, 52, 56))
        return make_snapshot(im, window_id=10)

    def _capture(win_info):
        if win_info["window_id"] == 88:
            mim = Image.new("RGB", (320, 220), (46, 46, 48))
            return WindowSnapshot(88, "Weixin", modal_win["bounds"], None, mim)
        return _render_main()

    def _ocr(snap: WindowSnapshot, reg: Rect | None = None):
        if snap.window_id == 88:
            return [
                OCRTextBox("发送给：文件传输助手", Rect(24.0, 22.0, 180.0, 18.0), 0.99),
                OCRTextBox("archive.zip", Rect(68.0, 82.0, 120.0, 16.0), 0.99),
                OCRTextBox("取消", cancel_box_rect, 0.99),
                OCRTextBox("发送(1)", send_box_rect, 0.99),
            ]
        if mode["scrim_open"]:
            return [
                OCRTextBox("无法发送超过 1GB 的文件", Rect(360.0, 268.0, 240.0, 18.0), 0.99),
                OCRTextBox("我知道了", sheet_ok_rect, 0.99),
            ]
        return []

    def _on_key(keycode: int, _flags: int) -> None:
        if keycode == wx_ax.KEY_V:
            if mode["cur"] == "confirm_external":
                mode["modal_open"] = True
            else:
                mode["scrim_open"] = True

    def _on_click(sx: float, sy: float) -> None:
        if mode["modal_open"]:
            lx = sx - modal_win["bounds"].x
            ly = sy - modal_win["bounds"].y
            if send_box_rect.contains_point(lx, ly):
                mode["modal_open"] = False
                mode["cur"] = "scrim_reject"
        elif mode["scrim_open"] and sheet_ok_rect.contains_point(sx, sy):
            mode["scrim_open"] = False

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 456)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(w), float(h))},
    )
    monkeypatch.setattr(rmu, "capture_window", _capture)
    monkeypatch.setattr(
        rmu,
        "list_wechat_windows",
        lambda _p: (
            [
                {"window_id": 10, "title": "Weixin", "bounds": Rect(0.0, 0.0, float(w), float(h))},
                modal_win,
            ]
            if mode["modal_open"]
            else [{"window_id": 10, "title": "Weixin", "bounds": Rect(0.0, 0.0, float(w), float(h))}]
        ),
    )
    monkeypatch.setattr(rmu, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(rmu, "ocr_region", _ocr)
    monkeypatch.setattr(rmu, "preserve_general_pasteboard", wx_ax. contextmanager(lambda: (yield object())))
    monkeypatch.setattr(rmu, "write_file_urls_to_pasteboard", lambda _pb, _ps: True)
    monkeypatch.setattr(rmu, "send_key_with_modifiers", _on_key)
    monkeypatch.setattr(
        rmu, "press_return", lambda: mode.__setitem__("returns", mode["returns"] + 1)
    )
    monkeypatch.setattr(rmu, "click_screen_point", _on_click)
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    with pytest.raises(FileSendError) as err_rej:
        send_files([f_ok, f_huge])
    assert err_rej.value.error_code == "file_rejected_by_wechat"
    assert err_rej.value.sent_files == [str(f_ok)]
    assert err_rej.value.failed_file == str(f_huge)
    assert mode["modal_open"] is False
    assert mode["scrim_open"] is False
    # Never pressed Return blindly against the darkened rejection sheet!
    assert mode["returns"] == 0


def test_send_files_expanded_splitter_wide_compact_card_1ch_low_contrast_drain_and_occluded_scrim(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f_card = tmp_path / "wide_doc.pdf"
    f_card.write_bytes(b"%PDF-1.4 wide")
    f_tall = tmp_path / "tall_diagram.png"
    f_tall.write_bytes(b"\x89PNG\r\n\x1a\ntall")

    # 1. 1-channel / 2-channel low-contrast thumbnails (warm white (255,255,250) on (250,250,250)
    #    and neutral dark #222222 (34,34,34) on (30,30,31)) must be detected cleanly!
    light_1ch = _make_light_wechat_window(960, 640, composer_y=500)
    ImageDraw.Draw(light_1ch).rectangle((302, 510, 344, 536), fill=(255, 255, 250))
    assert (
        rmu._has_low_contrast_inline_thumbnail_or_shifted_caret(
            light_1ch, Rect(280.0, 500.0, 680.0, 140.0)
        )
        is True
    )
    dark_2ch = make_dark_wechat_window(960, 640, composer_y=500)
    ImageDraw.Draw(dark_2ch).rectangle((302, 510, 344, 536), fill=(34, 34, 34))
    assert (
        rmu._has_low_contrast_inline_thumbnail_or_shifted_caret(
            dark_2ch, Rect(280.0, 500.0, 680.0, 140.0)
        )
        is True
    )

    # 2. Compact 500x444 (<58pt composer_h=52pt) pasting a 220pt wide card (must NOT false-trigger
    #    scrim=True!) + File #2 expanding composer_y 392->352 and keeping composer_y=352 after Return!
    w, h = 500, 444
    st = {
        "file_idx": 0,
        "attached": False,
        "comp_y": 392,
        "pastes": 0,
        "returns": 0,
        "pending_text": True,
        "send_clicks": 0,
    }
    send_btn = Rect(434.0, 412.0, 54.0, 24.0)

    def _render_compact() -> WindowSnapshot:
        im = make_dark_wechat_window(
            w, h, nav_x=60, sidebar_x=136, header_y=51, composer_y=st["comp_y"]
        )
        d = ImageDraw.Draw(im)
        if st["pending_text"]:
            d.rectangle((148, st["comp_y"] + 8, 232, st["comp_y"] + 18), fill=(224, 224, 228))
            d.rounded_rectangle((434, 412, 488, 436), radius=4, fill=(7, 193, 96))
        elif st["attached"]:
            # Wide 220pt dark file card spanning top margin of 52pt-tall compact composer!
            d.rounded_rectangle(
                (144, st["comp_y"] + 4, 364, st["comp_y"] + 34),
                radius=4,
                fill=(56, 56, 58),
            )
            d.rounded_rectangle((434, 412, 488, 436), radius=4, fill=(7, 193, 96))
        return make_snapshot(im, window_id=10)

    def _on_key(keycode: int, _flags: int) -> None:
        if keycode == wx_ax.KEY_V:
            assert st["pending_text"] is False
            st["pastes"] += 1
            st["attached"] = True
            if st["file_idx"] == 1:
                st["comp_y"] = 352  # composer expands upward by 40pt!

    def _on_click(sx: float, sy: float) -> None:
        if send_btn.contains_point(sx, sy):
            st["send_clicks"] += 1
            if st["pending_text"]:
                st["pending_text"] = False
            elif st["attached"]:
                st["attached"] = False
                st["file_idx"] += 1
                # Keep st["comp_y"] = 352 (QSplitter does NOT shrink back after sending!)

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 999)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(w), float(h))},
    )
    monkeypatch.setattr(rmu, "capture_window", lambda _w: _render_compact())
    monkeypatch.setattr(
        rmu,
        "list_wechat_windows",
        lambda _p: [{"window_id": 10, "title": "Weixin", "bounds": Rect(0.0, 0.0, float(w), float(h))}],
    )
    monkeypatch.setattr(rmu, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        rmu, "ocr_region", lambda _s, _r=None: [OCRTextBox("发送", send_btn, 0.99)]
    )
    monkeypatch.setattr(
        rmu, "preserve_general_pasteboard", wx_ax.contextmanager(lambda: (yield object()))
    )
    monkeypatch.setattr(rmu, "write_file_urls_to_pasteboard", lambda _pb, _ps: True)
    monkeypatch.setattr(rmu, "send_key_with_modifiers", _on_key)
    monkeypatch.setattr(rmu, "press_return", lambda: st.__setitem__("returns", st["returns"] + 1))
    monkeypatch.setattr(rmu, "click_screen_point", _on_click)
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    sent_two = send_files([f_card, f_tall], after_text_send=True)
    assert sent_two == [str(f_card), str(f_tall)]
    assert st["pastes"] == 2  # Zero double-pastes on compact wide card!
    assert st["comp_y"] == 352  # Succeeded even though QSplitter stayed expanded!

    # If after_text_send text NEVER drains even after fallback, fail fast with composer_has_draft
    # instead of falsely reporting a failed paste as sent!
    st["pending_text"] = True
    monkeypatch.setattr(rmu, "click_screen_point", lambda *_a: None)
    with pytest.raises(FileSendError) as err_undrained:
        send_files([f_card], after_text_send=True)
    assert err_undrained.value.error_code == "composer_has_draft"
    assert err_undrained.value.sent_files == []

    # 3. Realistic Dark Mode 30% alpha scrim + divider-occluding in-window confirm sheet with
    #    background chat bubble containing "刚才邮件无法发送", plus TOCTOU external window vanish!
    mw, mh = 720, 560
    sheet_send = Rect(390.0, 344.0, 76.0, 26.0)
    sheet_cancel = Rect(280.0, 344.0, 72.0, 26.0)
    sc_st = {"sheet_open": False, "pastes": 0, "transient_ext": False}

    def _render_occluded() -> WindowSnapshot:
        im = make_dark_wechat_window(
            mw, mh, nav_x=60, sidebar_x=260, header_y=51, composer_y=430
        )
        if sc_st["sheet_open"]:
            # Realistic 30% black alpha scrim: round(v * 0.70) -> (30,30,31) becomes (21,21,22) (shift=9 < 12!)
            im = im.point(lambda v: int(round(v * 0.70)))
            d = ImageDraw.Draw(im)
            # Centered modal covering sidebar_x=260 across 320px height -> breaks detect_main_window_layout!
            d.rounded_rectangle((170, 120, 550, 400), radius=8, fill=(48, 48, 52))
        return make_snapshot(im, window_id=10)

    def _cap_with_toctou(win_info):
        if win_info["window_id"] == 77:
            sc_st["transient_ext"] = False
            raise RuntimeError("Could not capture CGWindowID 77")
        return _render_occluded()

    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(mw), float(mh))},
    )
    monkeypatch.setattr(rmu, "capture_window", _cap_with_toctou)
    monkeypatch.setattr(
        rmu,
        "list_wechat_windows",
        lambda _p: (
            [
                {"window_id": 10, "title": "Weixin", "bounds": Rect(0.0, 0.0, float(mw), float(mh))},
                {"window_id": 77, "title": "", "bounds": Rect(220.0, 160.0, 280.0, 180.0)},
            ]
            if sc_st["transient_ext"]
            else [{"window_id": 10, "title": "Weixin", "bounds": Rect(0.0, 0.0, float(mw), float(mh))}]
        ),
    )
    monkeypatch.setattr(
        rmu,
        "ocr_region",
        lambda _s, _r=None: (
            [
                # Old chat message visible behind scrim must NOT hijack confirm modal!
                OCRTextBox("刚才邮件无法发送", Rect(310.0, 96.0, 140.0, 16.0), 0.96),
                OCRTextBox("发送给：Alice", Rect(210.0, 150.0, 130.0, 18.0), 0.99),
                OCRTextBox("取消", sheet_cancel, 0.99),
                OCRTextBox("发送(1)", sheet_send, 0.99),
            ]
            if sc_st["sheet_open"]
            else []
        ),
    )
    monkeypatch.setattr(
        rmu,
        "send_key_with_modifiers",
        lambda kc, _fl: (
            sc_st.__setitem__("pastes", sc_st["pastes"] + 1)
            or sc_st.__setitem__("sheet_open", True)
            if kc == wx_ax.KEY_V
            else None
        ),
    )
    monkeypatch.setattr(
        rmu,
        "click_screen_point",
        lambda sx, sy: (
            sc_st.__setitem__("sheet_open", False)
            or sc_st.__setitem__("transient_ext", True)
            if sc_st["sheet_open"] and sheet_send.contains_point(sx, sy)
            else None
        ),
    )

    assert send_files([f_card]) == [str(f_card)]
    assert sc_st["pastes"] == 1
    assert sc_st["sheet_open"] is False


def test_send_files_post_send_chat_bubble_immunity_paired_modal_buttons_and_unscrimmed_reject(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f1 = tmp_path / "report.zip"
    f1.write_bytes(b"PK\x03\x04ok")
    f2 = tmp_path / "photo.png"
    f2.write_bytes(b"\x89PNG\r\n\x1a\nok")

    w, h = 960, 640
    comp_rect = Rect(280.0, 500.0, 680.0, 140.0)

    # 1. Direct _classify_paste_modal_boxes tests for in_main_window=True:
    #    - Confirm modal with "发送" chat bubble below at y=455 picks paired "发送(1)" at y=344!
    #    - Rejection modal with "好的" chat bubble below at y=455 picks "我知道了" at y=366!
    #    - Rejection modal with "取消"(y=366) and unrelated "发送"(y=310) chat bubble classifies as "error"!
    base_snap = make_snapshot(make_dark_wechat_window(w, h, sidebar_x=280, composer_y=500))
    zone = rmu._in_window_sheet_zone(float(w), float(h), comp_rect)

    hit_conf = rmu._classify_paste_modal_boxes(
        base_snap,
        [
            OCRTextBox("发送给：Alice", Rect(380.0, 190.0, 140.0, 18.0), 0.99),
            OCRTextBox("取消", Rect(392.0, 344.0, 72.0, 26.0), 0.99),
            OCRTextBox("发送(1)", Rect(492.0, 344.0, 76.0, 26.0), 0.99),
            OCRTextBox("发送", Rect(716.0, 446.0, 48.0, 18.0), 0.98),
        ],
        zone,
        in_main_window=True,
        scrim=True,
        ref_comp=comp_rect,
    )
    assert hit_conf is not None and hit_conf.kind == "confirm"
    assert hit_conf.action_point == (530.0, 357.0)

    hit_err = rmu._classify_paste_modal_boxes(
        base_snap,
        [
            OCRTextBox("无法发送超过 1GB 的文件", Rect(360.0, 268.0, 240.0, 18.0), 0.99),
            OCRTextBox("我知道了", Rect(446.0, 366.0, 72.0, 26.0), 0.99),
            OCRTextBox("好的", Rect(716.0, 446.0, 48.0, 18.0), 0.98),
        ],
        zone,
        in_main_window=True,
        scrim=True,
        ref_comp=comp_rect,
    )
    assert hit_err is not None and hit_err.kind == "error"
    assert hit_err.action_point == (482.0, 379.0)

    hit_err_with_send_bubble = rmu._classify_paste_modal_boxes(
        base_snap,
        [
            OCRTextBox("无法发送超过 1GB 的文件", Rect(360.0, 268.0, 240.0, 18.0), 0.99),
            OCRTextBox("发送", Rect(336.0, 310.0, 48.0, 18.0), 0.98),
            OCRTextBox("取消", Rect(446.0, 366.0, 72.0, 26.0), 0.99),
        ],
        zone,
        in_main_window=True,
        scrim=True,
        ref_comp=comp_rect,
    )
    assert hit_err_with_send_bubble is not None and hit_err_with_send_bubble.kind == "error"
    assert hit_err_with_send_bubble.action_point == (482.0, 379.0)

    # 2. Post-send new chat bubble appearing in message_area when chat history contains
    #    "刚才原文件太大无法发送..." + "好的" AND "发送" + "取消" bubbles must NOT false-fail,
    #    plus after_text_send first poll timing out right as drain_snap empties succeeds!
    st = {
        "drain_polls": 0,
        "attached": False,
        "sent_bubbles": 0,
        "comp_y": 500,
        "pop_unscrimmed_reject": False,
        "cmd_z_calls": 0,
        "clear_calls": 0,
        "clicks": [],
    }

    def _render_chat() -> WindowSnapshot:
        # Simulate drain_polls: first 12 polls time out, then drains right on drain_snap!
        im = make_dark_wechat_window(
            w, h, nav_x=60, sidebar_x=280, header_y=51, composer_y=st["comp_y"]
        )
        d = ImageDraw.Draw(im)
        if st["drain_polls"] < 12:
            st["drain_polls"] += 1
            d.rectangle((300, st["comp_y"] + 12, 390, st["comp_y"] + 24), fill=(220, 220, 224))
        elif st["attached"]:
            d.rounded_rectangle(
                (300, st["comp_y"] + 10, 440, st["comp_y"] + 42),
                radius=4,
                fill=(58, 58, 60),
            )
        if st["sent_bubbles"] > 0:
            # Newly sent file bubble appears in message_area, changing cur_sheet_sig!
            d.rounded_rectangle((680, 380, 900, 440), radius=6, fill=(68, 207, 141))
        if st["pop_unscrimmed_reject"]:
            d.rounded_rectangle((330, 220, 630, 404), radius=8, fill=(52, 52, 56))
        return make_snapshot(im, window_id=10)

    sheet_ok = Rect(446.0, 366.0, 72.0, 26.0)

    def _ocr_chat(_s, _r=None):
        if st["pop_unscrimmed_reject"]:
            return [
                OCRTextBox("无法发送超过 1GB 的文件", Rect(360.0, 268.0, 240.0, 18.0), 0.99),
                OCRTextBox("我知道了", sheet_ok, 0.99),
            ]
        return [
            OCRTextBox("刚才原文件太大无法发送，我压缩发你", Rect(336.0, 180.0, 250.0, 18.0), 0.98),
            OCRTextBox("好的", Rect(336.0, 232.0, 38.0, 18.0), 0.98),
            OCRTextBox("好的", Rect(876.0, 330.0, 38.0, 18.0), 0.98),
            OCRTextBox("发送", Rect(336.0, 280.0, 42.0, 18.0), 0.98),
            OCRTextBox("取消", Rect(872.0, 360.0, 42.0, 18.0), 0.98),
        ]

    monkeypatch.setattr(rmu, "activate_wechat", lambda: 111)
    monkeypatch.setattr(
        rmu,
        "find_main_wechat_window",
        lambda _p: {"window_id": 10, "bounds": Rect(0.0, 0.0, float(w), float(h))},
    )
    monkeypatch.setattr(rmu, "capture_window", lambda _w: _render_chat())
    monkeypatch.setattr(
        rmu,
        "list_wechat_windows",
        lambda _p: [{"window_id": 10, "title": "Weixin", "bounds": Rect(0.0, 0.0, float(w), float(h))}],
    )
    monkeypatch.setattr(rmu, "list_wechat_overlay_windows", lambda *_a, **_kw: [])
    monkeypatch.setattr(rmu, "ocr_region", _ocr_chat)
    monkeypatch.setattr(
        rmu, "preserve_general_pasteboard", wx_ax.contextmanager(lambda: (yield object()))
    )
    monkeypatch.setattr(rmu, "write_file_urls_to_pasteboard", lambda _pb, _ps: True)
    monkeypatch.setattr(
        rmu,
        "send_key_with_modifiers",
        lambda kc, _fl: (
            (st.__setitem__("attached", True) or st.__setitem__("comp_y", 456))
            if kc == wx_ax.KEY_V
            else (st.__setitem__("cmd_z_calls", st["cmd_z_calls"] + 1) if kc == wx_ax.KEY_Z else None)
        ),
    )
    monkeypatch.setattr(
        rmu,
        "press_return",
        lambda: (
            st.__setitem__("attached", False)
            or st.__setitem__("sent_bubbles", st["sent_bubbles"] + 1)
        ),
    )
    monkeypatch.setattr(
        rmu,
        "click_screen_point",
        lambda sx, sy: (
            st["clicks"].append((sx, sy))
            or (
                st.__setitem__("pop_unscrimmed_reject", False)
                if st["pop_unscrimmed_reject"] and sheet_ok.contains_point(sx, sy)
                else None
            )
        ),
    )
    monkeypatch.setattr(
        rmu,
        "clear_focused_text",
        lambda: st.__setitem__("clear_calls", st["clear_calls"] + 1),
    )
    monkeypatch.setattr(rmu.time, "sleep", lambda _s: None)

    assert send_files([f1], after_text_send=True) == [str(f1)]

    # 3. Expanded QSplitter (500->456) + Return clears attachment AND pops unscrimmed centered
    #    rejection dialog: detected & dismissed, and _cleanup_unsent_inline_file does NOT fire
    #    Cmd+Z or clear_focused_text on the already-empty expanded composer!
    st["comp_y"] = 500
    st["cmd_z_calls"] = 0
    st["clear_calls"] = 0
    monkeypatch.setattr(
        rmu,
        "press_return",
        lambda: (
            st.__setitem__("attached", False)
            or st.__setitem__("pop_unscrimmed_reject", True)
        ),
    )
    with pytest.raises(FileSendError) as err_unscrim:
        send_files([f2])
    assert err_unscrim.value.error_code == "file_rejected_by_wechat"
    assert st["pop_unscrimmed_reject"] is False
    assert st["cmd_z_calls"] == 0
    assert st["clear_calls"] == 0
