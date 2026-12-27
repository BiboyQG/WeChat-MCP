from __future__ import annotations

import errno
import io
import os
from pathlib import Path
from typing import Any

import AppKit
from PIL import Image, ImageDraw
import pytest

from conftest import make_dark_wechat_window, make_snapshot
import wechat_mcp.download_chat_media_utils as dl_mod
from wechat_mcp.download_chat_media_utils import (
    ContextMenuVerdict,
    MediaCandidate,
    MediaDownloadError,
    _ExtractedRawFile,
    _try_extract_via_copy,
    candidate_matches_query,
    classify_media_context_menu,
    compute_media_right_click_point,
    download_chat_media_from_open_chat,
    finalize_downloaded_media_file,
    locate_visible_media_candidates,
    place_file_atomically,
    sanitize_download_filename,
    validate_media_download_arguments,
)
from wechat_mcp.wechat_vision import OCRTextBox, Rect, detect_main_window_layout


class _FakeURL:
    def __init__(
        self,
        path_str: str,
        *,
        allow_scope: bool = True,
    ) -> None:
        self._path_str = path_str
        self.allow_scope = allow_scope
        self.started = 0
        self.stopped = 0

    def path(self) -> str:
        return self._path_str

    def startAccessingSecurityScopedResource(self) -> bool:
        self.started += 1
        return self.allow_scope

    def stopAccessingSecurityScopedResource(self) -> None:
        self.stopped += 1


class _FakePasteboardItem:
    def __init__(self, data_by_type: dict[str, Any]) -> None:
        self._data = dict(data_by_type)

    def types(self) -> list[str]:
        return list(self._data.keys())

    def dataForType_(self, ptype: str) -> Any:
        val = self._data.get(ptype)
        if isinstance(val, (bytes, bytearray)):
            return AppKit.NSData.dataWithBytes_length_(bytes(val), len(val))
        return val


class _FakePasteboard:
    """In-memory NSPasteboard test double that never touches `generalPasteboard`."""

    def __init__(
        self,
        *,
        initial_text: str = "preserve-me",
        on_copy_urls: list[_FakeURL] | None = None,
        on_copy_bitmaps: dict[str, bytes] | None = None,
    ) -> None:
        self._change_count = 1
        self._items: list[_FakePasteboardItem] = [
            _FakePasteboardItem(
                {
                    str(AppKit.NSPasteboardTypeString): initial_text.encode("utf-8"),
                }
            )
        ]
        self._urls: list[_FakeURL] = []
        self._bitmaps: dict[str, bytes] = {}
        self.next_urls = list(on_copy_urls or [])
        self.next_bitmaps = dict(on_copy_bitmaps or {})

    def pasteboardItems(self) -> list[_FakePasteboardItem]:
        return list(self._items)

    def clearContents(self) -> int:
        self._change_count += 1
        self._items = []
        self._urls = []
        self._bitmaps = {}
        return self._change_count

    def writeObjects_(self, objects: list[Any]) -> bool:
        self._change_count += 1
        converted: list[_FakePasteboardItem] = []
        for obj in objects:
            if hasattr(obj, "types"):
                rep_map: dict[str, Any] = {}
                for t in obj.types() or []:
                    rep_map[str(t)] = obj.dataForType_(t)
                converted.append(_FakePasteboardItem(rep_map))
        self._items = converted
        return True

    def changeCount(self) -> int:
        return self._change_count

    def trigger_wechat_copy(self) -> None:
        self._change_count += 1
        self._urls = list(self.next_urls)
        self._bitmaps = dict(self.next_bitmaps)

    def readObjectsForClasses_options_(
        self, _classes: list[Any], _options: dict[str, Any]
    ) -> list[_FakeURL]:
        return list(self._urls)

    def dataForType_(self, ptype: str) -> Any:
        raw = self._bitmaps.get(ptype)
        if raw is not None:
            return AppKit.NSData.dataWithBytes_length_(raw, len(raw))
        for item in self._items:
            d = item.dataForType_(ptype)
            if d is not None:
                return d
        return None


def _make_png_bytes(width: int = 240, height: int = 140, color: tuple[int, int, int] = (40, 120, 210)) -> bytes:
    im = Image.new("RGB", (width, height), color)
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_tiff_bytes(width: int = 260, height: int = 160) -> bytes:
    im = Image.new("RGB", (width, height), (210, 90, 60))
    buf = io.BytesIO()
    im.save(buf, format="TIFF")
    return buf.getvalue()


def test_validate_arguments_and_output_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = validate_media_download_arguments(
        query=None,
        media_type="any",
        sender=None,
        occurrence=1,
        output_dir=str(tmp_path / "dl"),
    )
    assert out == (tmp_path / "dl").resolve()
    assert out.is_dir()

    env_dir = tmp_path / "from_env"
    monkeypatch.setenv("WECHAT_MCP_DOWNLOAD_DIR", str(env_dir))
    assert (
        validate_media_download_arguments(
            query=".pdf",
            media_type="file",
            sender="OTHER",
            occurrence=2,
            output_dir=None,
        )
        == env_dir.resolve()
    )

    existing_file = tmp_path / "not_a_dir.txt"
    existing_file.write_text("x", encoding="utf-8")
    with pytest.raises(MediaDownloadError) as exc_file:
        validate_media_download_arguments(
            query=None,
            media_type="any",
            sender=None,
            occurrence=1,
            output_dir=str(existing_file),
        )
    assert exc_file.value.error_code == "invalid_argument"

    for bad_kwargs in (
        {"query": "   ", "media_type": "any", "sender": None, "occurrence": 1, "output_dir": str(out)},
        {"query": None, "media_type": "video", "sender": None, "occurrence": 1, "output_dir": str(out)},
        {"query": None, "media_type": "any", "sender": "ALICE", "occurrence": 1, "output_dir": str(out)},
        {"query": None, "media_type": "any", "sender": None, "occurrence": 0, "output_dir": str(out)},
        {"query": None, "media_type": "any", "sender": None, "occurrence": True, "output_dir": str(out)},
        {"query": None, "media_type": "any", "sender": None, "occurrence": 1, "output_dir": "  "},
    ):
        with pytest.raises(MediaDownloadError) as exc_bad:
            validate_media_download_arguments(**bad_kwargs)  # type: ignore[arg-type]
        assert exc_bad.value.error_code == "invalid_argument"

    ro_dir = tmp_path / "read_only_dir"
    ro_dir.mkdir()
    ro_dir.chmod(0o555)
    try:
        with pytest.raises(MediaDownloadError) as exc_ro:
            validate_media_download_arguments(
                query=None,
                media_type="any",
                sender=None,
                occurrence=1,
                output_dir=str(ro_dir / "nested"),
            )
        assert exc_ro.value.error_code == "output_dir_not_writable"
    finally:
        ro_dir.chmod(0o755)


def test_filename_sanitization_atomic_placement_and_extension_handling(
    tmp_path: Path,
) -> None:
    clean = sanitize_download_filename(
        "..//evil:dir\\report\x00_2026.pdf",
        fallback_stem="wechat_file_fallback",
    )
    assert "/" not in clean and "\\" not in clean and ":" not in clean
    assert not clean.startswith(".")
    assert clean.endswith(".pdf")

    long_cjk = "中文超长研究报告标题测试_" * 12 + ".xlsx"
    trunc = sanitize_download_filename(long_cjk, fallback_stem="fallback")
    assert len(trunc.encode("utf-8")) <= 180
    assert trunc.endswith(".xlsx")

    # Collision-safe `<stem>_1<ext>` without overwriting existing files.
    t1 = tmp_path / ".tmp1"
    t1.write_bytes(b"first")
    p1 = place_file_atomically(t1, tmp_path, "paper.pdf")
    assert p1.name == "paper.pdf"
    assert p1.read_bytes() == b"first"

    t2 = tmp_path / ".tmp2"
    t2.write_bytes(b"second")
    p2 = place_file_atomically(t2, tmp_path, "paper.pdf")
    assert p2.name == "paper_1.pdf"
    assert p1.read_bytes() == b"first"
    assert p2.read_bytes() == b"second"

    # WeChat `.pic` image container gets `.png` suffix & dimensions; `.dat` file card keeps `.dat`!
    pic_tmp = tmp_path / ".raw_pic"
    pic_tmp.write_bytes(_make_png_bytes(320, 180))
    img_meta = finalize_downloaded_media_file(
        _ExtractedRawFile(
            temp_path=pic_tmp,
            source_filename="ab12cd34.pic",
            from_raw_clipboard_bitmap=False,
            extraction_method="clipboard_file_url",
        ),
        output_dir=tmp_path,
        resolved_type="image",
    )
    assert img_meta["filename"] == "ab12cd34.png"
    assert img_meta["original_filename"] == "ab12cd34.pic"
    assert img_meta["mime_type"] == "image/png"
    assert img_meta["width"] == 320 and img_meta["height"] == 180

    dat_tmp = tmp_path / ".raw_dat"
    dat_tmp.write_bytes(b"\x01\x02\x03\x04experiment-binary")
    file_meta = finalize_downloaded_media_file(
        _ExtractedRawFile(
            temp_path=dat_tmp,
            source_filename="experiment.dat",
            from_raw_clipboard_bitmap=False,
            extraction_method="save_as_panel",
        ),
        output_dir=tmp_path,
        resolved_type="file",
    )
    assert file_meta["filename"] == "experiment.dat"
    assert "original_filename" not in file_meta

    # Raw clipboard TIFF converts losslessly to PNG.
    tiff_tmp = tmp_path / ".raw_tiff"
    tiff_tmp.write_bytes(_make_tiff_bytes(200, 100))
    tiff_meta = finalize_downloaded_media_file(
        _ExtractedRawFile(
            temp_path=tiff_tmp,
            source_filename=None,
            from_raw_clipboard_bitmap=True,
            extraction_method="clipboard_bitmap:public.tiff",
        ),
        output_dir=tmp_path,
        resolved_type="image",
        now_fn=lambda: 1_765_000_000.0,
    )
    assert tiff_meta["filename"].endswith(".png")
    assert tiff_meta["mime_type"] == "image/png"
    assert tiff_meta["width"] == 200 and tiff_meta["height"] == 100


def test_context_menu_truth_table_classifier() -> None:
    def _mk(labels: list[str]) -> list[OCRTextBox]:
        return [
            OCRTextBox(text=lbl, rect=Rect(10.0, 10.0 + i * 24.0, 120.0, 20.0), confidence=0.98)
            for i, lbl in enumerate(labels)
        ]

    # 1. Standard 4.2.1 main-chat image bubble
    v_img = classify_media_context_menu(
        _mk(["Copy", "Edit", "Forward...", "Quote", "Save as…", "Open in new window", 'Show in "Finder"']),
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_img.accepted is True and v_img.resolved_type == "image"
    assert v_img.copy_point is not None and v_img.save_as_point is not None

    # 2. Small image / GIF that ALSO displays `Add Sticker` alongside `Save as…` -> MUST accept as image!
    v_gif = classify_media_context_menu(
        _mk(["添加到表情", "复制", "编辑", "另存为...", "引用", "删除"]),
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_gif.accepted is True and v_gif.resolved_type == "image"

    # 3. Sticker (`Add Sticker` ONLY, NO `Save as…`/`Copy`/`Download`) -> reject!
    v_sticker = classify_media_context_menu(
        _mk(["Add Sticker", "Forward...", "Quote", "Multi-select", "Delete"]),
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_sticker.menu_detected is True and v_sticker.accepted is False
    assert v_sticker.reject_reason == "not_downloadable"

    # 4. Video bubble (`Silent Play` / `静音播放` + `Copy` + `Save as…`) -> hard reject!
    for vid_lbl in ("Silent Play", "静音播放"):
        v_vid = classify_media_context_menu(
            _mk([vid_lbl, "Copy", "Save as…", "Forward...", "Quote"]),
            from_overlay_window=True,
            stage1_type="image",
        )
        assert v_vid.accepted is False and v_vid.reject_reason == "video"

    # 5. Voice bubble (`Audio to Text` / `Hide Text` + `Copy`) -> hard reject!
    for voice_lbl in ("Audio to Text", "Hide Text", "语音转文字", "收起文字"):
        v_voice = classify_media_context_menu(
            _mk([voice_lbl, "Copy", "Forward...", "Quote"]),
            from_overlay_window=True,
            stage1_type="image",
        )
        assert v_voice.accepted is False and v_voice.reject_reason == "voice"

    # 6. Uploading file card (`Continue` + `Pause Upload`) -> hard reject!
    v_up = classify_media_context_menu(
        _mk(["Continue", "Pause Upload", "Delete"]),
        from_overlay_window=True,
        stage1_type="file",
    )
    assert v_up.accepted is False and v_up.reject_reason == "uploading"

    # 7. Undownloaded / paused file card (`Continue` + `Download to...`) -> accept as file!
    v_undl = classify_media_context_menu(
        _mk(["Continue", "Download to...", "Forward...", "Quote"]),
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_undl.accepted is True and v_undl.resolved_type == "file"
    assert v_undl.download_point is not None and v_undl.download_to_point is not None

    # 7b. WeChat 4.2.1 downloaded file card (`Edit` + `Open With...` + `Save as...`, no `Open`) -> file!
    v_file_421 = classify_media_context_menu(
        _mk(["Copy", "Edit", "Forward...", 'Show in "Finder"', "Save as...", "Open With...", "Delete"]),
        from_overlay_window=True,
        stage1_type="file",
    )
    assert v_file_421.accepted is True and v_file_421.resolved_type == "file"

    # 7c. WeChat 4.2.2 downloaded file card with submenu chevron (`C Edit` + `•• ASk AI` + `Open With..>`)
    #     and split `Open` + `With..>` OCR boxes -> file!
    v_file_422 = classify_media_context_menu(
        _mk(
            [
                "Copy",
                "C Edit",
                "• Forward...",
                "R Add to Favorites",
                "Select...",
                "Reminder",
                "@ Quote",
                "•• ASk AI",
                'Show in "Finder"',
                "Save as...",
                "Open With..>",
                "Delete",
            ]
        ),
        from_overlay_window=True,
        stage1_type="file",
    )
    assert v_file_422.accepted is True and v_file_422.resolved_type == "file"

    v_split_open_with = classify_media_context_menu(
        [
            OCRTextBox("Copy", Rect(12.0, 12.0, 48.0, 15.0), 0.99),
            OCRTextBox("C Edit", Rect(12.0, 32.0, 56.0, 15.0), 0.99),
            OCRTextBox("Save as...", Rect(12.0, 52.0, 72.0, 15.0), 0.99),
            OCRTextBox("Open", Rect(12.0, 72.0, 38.0, 15.0), 0.99),
            OCRTextBox("With..>", Rect(54.0, 72.0, 56.0, 15.0), 0.99),
        ],
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_split_open_with.accepted is True and v_split_open_with.resolved_type == "file"

    # 8. Plain text bubble (`Copy` + `Translate` + `Quote`, no `Save as…`) -> reject!
    v_txt = classify_media_context_menu(
        _mk(["Copy", "Forward...", "Quote", "Translate", "Search"]),
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_txt.accepted is False and v_txt.reject_reason == "not_downloadable"

    # 9. In-window crop guard requires >= 2 menu items so chat words like "Copy" are ignored.
    v_chat_word = classify_media_context_menu(
        _mk(["Copy"]),
        from_overlay_window=False,
        stage1_type="image",
    )
    assert v_chat_word.menu_detected is False


def test_stage1_candidate_detection_and_filtering() -> None:
    win_img = make_dark_wechat_window(1020, 760, sidebar_x=300, header_y=51, composer_y=640)
    layout = detect_main_window_layout(win_img)
    assert layout.message_area is not None
    ma = layout.message_area
    draw = ImageDraw.Draw(win_img)

    # 1. OTHER plain text bubble at y=70..108 (dark neutral (47,47,48), tight text padding) -> skip!
    draw.rectangle((320, 70, 356, 106), fill=(90, 120, 160))  # left avatar
    draw.rectangle((368, 70, 520, 106), fill=(47, 47, 48))

    # 2. OTHER textless photo bubble at y=126..216 (colorful sunset gradient) -> keep (`image`, text=None)!
    draw.rectangle((320, 126, 356, 162), fill=(90, 120, 160))
    for py in range(126, 216):
        draw.line((368, py, 528, py), fill=(180, 60 + (py - 126), 110))

    # 3. ME uniform green text bubble at y=232..268 -> skip!
    draw.rectangle((964, 232, 1000, 268), fill=(110, 150, 90))  # right avatar
    draw.rectangle((790, 232, 952, 268), fill=(58, 179, 89))

    # 4. ME textured green lawn photo at y=284..364 (non-uniform pixels, textless) -> keep (`image`)!
    draw.rectangle((964, 284, 1000, 320), fill=(110, 150, 90))
    for py in range(284, 364):
        for px_i in range(770, 952, 6):
            shade = ((px_i * 13 + py * 7) % 90)
            draw.rectangle((px_i, py, min(951, px_i + 5), py), fill=(30 + shade // 2, 100 + shade, 40 + shade // 3))

    # 5. OTHER voice bar at y=380..414 (`18"`) -> skip!
    draw.rectangle((320, 380, 356, 414), fill=(90, 120, 160))
    draw.rectangle((368, 380, 490, 414), fill=(47, 47, 48))

    # 6. ME file card at y=430..502 (`budget_2026.pdf`, `1.4 MB`) -> keep (`file`)!
    draw.rectangle((964, 430, 1000, 466), fill=(110, 150, 90))
    draw.rectangle((712, 430, 952, 502), fill=(46, 46, 48))
    draw.rectangle((908, 442, 942, 486), fill=(210, 65, 55))  # PDF right icon

    # 7. Split screenshot at y=520..616 with a 10px `(30,30,31)` dark band at y=562..572 and NO 2nd avatar -> merge into 1 image!
    draw.rectangle((320, 520, 356, 556), fill=(90, 120, 160))
    draw.rectangle((368, 520, 548, 562), fill=(242, 242, 244))
    draw.rectangle((368, 572, 548, 616), fill=(242, 242, 244))

    ocr_boxes = [
        OCRTextBox("Hello world", Rect(380.0, 80.0, 126.0, 16.0), 0.99),
        OCRTextBox("Got it!", Rect(804.0, 242.0, 64.0, 16.0), 0.99),
        OCRTextBox('18"', Rect(382.0, 389.0, 28.0, 15.0), 0.99),
        OCRTextBox("budget_2026.pdf", Rect(724.0, 442.0, 130.0, 16.0), 0.99),
        OCRTextBox("1.4 MB", Rect(724.0, 472.0, 52.0, 13.0), 0.99),
        OCRTextBox("PDF", Rect(914.0, 456.0, 22.0, 12.0), 0.95),
        OCRTextBox("Invoice #4092", Rect(382.0, 532.0, 110.0, 16.0), 0.99),
        OCRTextBox("Total: $128.00", Rect(382.0, 584.0, 118.0, 16.0), 0.99),
    ]

    snap = make_snapshot(win_img)
    cands = locate_visible_media_candidates(
        snap, ma, query=None, ocr_fn=lambda _s, _r: ocr_boxes
    )
    assert len(cands) == 4
    assert cands[0].inferred_type == "image" and cands[0].matched_text is None and cands[0].sender == "OTHER"
    assert cands[1].inferred_type == "image" and cands[1].matched_text is None and cands[1].sender == "ME"
    assert cands[2].inferred_type == "file" and cands[2].filename_hint == "budget_2026.pdf" and cands[2].sender == "ME"
    assert cands[3].inferred_type == "image" and "Invoice #4092" in (cands[3].matched_text or "")
    assert "Total: $128.00" in (cands[3].matched_text or "")
    assert cands[3].bubble_rect.height >= 90.0

    # File card right-click stays in left text column away from right-hand 56pt icon/cancel circle.
    rc_x, _ = compute_media_right_click_point(cands[2], ma)
    assert cands[2].bubble_rect.x < rc_x < (cands[2].bubble_rect.right - 56.0)

    # Middle-elided filename query matching
    elided_cand = MediaCandidate(
        bubble_rect=cands[2].bubble_rect,
        sender="OTHER",
        inferred_type="file",
        matched_text="2026_Q4_Fin...Final.pdf\n2.1 MB",
        filename_hint="2026_Q4_Fin...Final.pdf",
    )
    assert candidate_matches_query(elided_cand, "2026_Q4_Financial_Audit_Final.pdf")
    assert candidate_matches_query(elided_cand, ".pdf")


def test_uncovered_avatar_low_contrast_light_mode_recovery() -> None:
    # Light Mode chat canvas ~(250, 250, 250) with a pure white (253, 253, 253) screenshot
    img = Image.new("RGB", (900, 620), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    ma = Rect(300.0, 52.0, 600.0, 460.0)
    # Prominent avatar at left gutter
    draw.rectangle((320, 140, 356, 176), fill=(55, 110, 190))
    # Subtle 3-RGB-diff white screenshot that standard contrast_thresh=4 misses
    draw.rectangle((368, 140, 550, 270), fill=(253, 253, 253))

    snap = make_snapshot(img)
    cands = locate_visible_media_candidates(snap, ma, ocr_fn=lambda _s, _r: [])
    assert len(cands) == 1
    assert cands[0].sender == "OTHER"
    assert cands[0].bubble_rect.width >= 170.0 and cands[0].bubble_rect.height >= 120.0


def test_copy_channel_tcc_permission_fallback_and_clipboard_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Security-scoped NSURL succeeds & calls start/stopAccessingSecurityScopedResource.
    src_file = tmp_path / "container_note.txt"
    src_file.write_text("hello container", encoding="utf-8")
    fake_url = _FakeURL(str(src_file))
    pb_ok = _FakePasteboard(initial_text="keep-user-clip", on_copy_urls=[fake_url])
    monkeypatch.setattr(
        dl_mod,
        "click_screen_point",
        lambda _x, _y: pb_ok.trigger_wechat_copy(),
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    extracted = _try_extract_via_copy(
        (100.0, 100.0),
        resolved_type="file",
        bubble_rect=Rect(0, 0, 240, 80),
        output_dir=out_dir,
        pasteboard=pb_ok,
    )
    assert extracted is not None
    assert extracted.source_filename == "container_note.txt"
    assert extracted.temp_path.read_text(encoding="utf-8") == "hello container"
    assert fake_url.started == 1 and fake_url.stopped == 1
    assert bytes(pb_ok.dataForType_(str(AppKit.NSPasteboardTypeString))) == b"keep-user-clip"
    extracted.temp_path.unlink(missing_ok=True)

    # 2. Thumbnail NSURL (`_thumb.jpg`) on an image is rejected so Save as fetches full image!
    thumb_file = tmp_path / "abc_thumb.jpg"
    thumb_file.write_bytes(_make_png_bytes(120, 120))
    pb_thumb = _FakePasteboard(on_copy_urls=[_FakeURL(str(thumb_file))])
    monkeypatch.setattr(
        dl_mod,
        "click_screen_point",
        lambda _x, _y: pb_thumb.trigger_wechat_copy(),
    )
    assert (
        _try_extract_via_copy(
            (100.0, 100.0),
            resolved_type="image",
            bubble_rect=Rect(0, 0, 220, 160),
            output_dir=out_dir,
            pasteboard=pb_thumb,
        )
        is None
    )

    # 3. Container TCC PermissionError (EPERM) on NSURL seamlessly falls back to pasteboard PNG for images,
    #    returns None (triggering Save as) for GIFs and for file cards!
    blocked_png_url = _FakeURL("/Users/nobody/Library/Containers/com.tencent.xinWeChat/Data/img.jpg")
    orig_stat = Path.stat

    def _mock_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        if "com.tencent.xinWeChat" in str(self):
            raise PermissionError(errno.EPERM, "Operation not permitted", str(self))
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _mock_stat)
    pb_eperm_img = _FakePasteboard(
        initial_text="still-preserved",
        on_copy_urls=[blocked_png_url],
        on_copy_bitmaps={"public.png": _make_png_bytes(320, 240)},
    )
    monkeypatch.setattr(
        dl_mod,
        "click_screen_point",
        lambda _x, _y: pb_eperm_img.trigger_wechat_copy(),
    )
    ext_bmp = _try_extract_via_copy(
        (100.0, 100.0),
        resolved_type="image",
        bubble_rect=Rect(0, 0, 200, 150),
        output_dir=out_dir,
        pasteboard=pb_eperm_img,
    )
    assert ext_bmp is not None
    assert ext_bmp.extraction_method == "clipboard_bitmap:public.png"
    assert bytes(pb_eperm_img.dataForType_(str(AppKit.NSPasteboardTypeString))) == b"still-preserved"
    ext_bmp.temp_path.unlink(missing_ok=True)

    # GIF with EPERM must NOT collapse to single-frame bitmap -> returns None so Save as runs!
    pb_eperm_gif = _FakePasteboard(
        on_copy_urls=[_FakeURL("/Users/nobody/Library/Containers/com.tencent.xinWeChat/Data/anim.gif")],
        on_copy_bitmaps={"public.tiff": _make_tiff_bytes(240, 240)},
    )
    monkeypatch.setattr(
        dl_mod,
        "click_screen_point",
        lambda _x, _y: pb_eperm_gif.trigger_wechat_copy(),
    )
    assert (
        _try_extract_via_copy(
            (100.0, 100.0),
            resolved_type="image",
            bubble_rect=Rect(0, 0, 200, 150),
            output_dir=out_dir,
            pasteboard=pb_eperm_gif,
        )
        is None
    )

    # File card with EPERM must NOT save Finder icon bitmap -> returns None so Save as runs!
    pb_eperm_file = _FakePasteboard(
        on_copy_urls=[_FakeURL("/Users/nobody/Library/Containers/com.tencent.xinWeChat/Data/doc.pdf")],
        on_copy_bitmaps={"public.tiff": _make_tiff_bytes(256, 256)},
    )
    monkeypatch.setattr(
        dl_mod,
        "click_screen_point",
        lambda _x, _y: pb_eperm_file.trigger_wechat_copy(),
    )
    assert (
        _try_extract_via_copy(
            (100.0, 100.0),
            resolved_type="file",
            bubble_rect=Rect(0, 0, 245, 80),
            output_dir=out_dir,
            pasteboard=pb_eperm_file,
        )
        is None
    )


def test_end_to_end_scroll_occurrence_save_panel_and_finally_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dl_mod.time, "sleep", lambda _s: None)
    win0 = make_dark_wechat_window(1020, 700, sidebar_x=300, header_y=51, composer_y=580)
    win1 = make_dark_wechat_window(1020, 700, sidebar_x=300, header_y=51, composer_y=580)
    layout = detect_main_window_layout(win0)
    assert layout.message_area is not None
    ma = layout.message_area

    # Frame 0 (bottom): 1 newer PDF file card
    d0 = ImageDraw.Draw(win0)
    d0.rectangle((320, 420, 356, 456), fill=(90, 120, 160))
    d0.rectangle((368, 420, 610, 494), fill=(46, 46, 48))
    d0.rectangle((566, 432, 600, 478), fill=(210, 65, 55))

    # Frame 1 (scrolled up): older PDF file card (`occurrence=2`) revealed at y=220, newer shifted to y=560
    d1 = ImageDraw.Draw(win1)
    d1.rectangle((320, 220, 356, 256), fill=(90, 120, 160))
    d1.rectangle((368, 220, 610, 294), fill=(46, 46, 48))
    d1.rectangle((566, 232, 600, 278), fill=(210, 65, 55))

    snap0 = make_snapshot(win0)
    snap1 = make_snapshot(win1)
    state = {"frame": 0, "rewound": 0, "esc": 0}

    monkeypatch.setattr(dl_mod, "activate_wechat", lambda: 4242)
    monkeypatch.setattr(dl_mod, "list_wechat_overlay_windows", lambda *_a, **_k: [])
    monkeypatch.setattr(dl_mod, "list_wechat_windows", lambda _pid: [{"window_id": 1, "title": "Weixin", "bounds": snap0.bounds}])
    monkeypatch.setattr(dl_mod, "scroll_to_bottom", lambda _pid: (snap0, ma, 1))
    monkeypatch.setattr(dl_mod, "find_main_wechat_window", lambda _pid: {"window_id": 1, "title": "Weixin", "bounds": snap0.bounds})
    monkeypatch.setattr(
        dl_mod,
        "capture_window",
        lambda _w: snap1 if state["frame"] >= 1 else snap0,
    )
    monkeypatch.setattr(
        dl_mod,
        "post_scroll",
        lambda _pt, _delta: state.__setitem__("frame", state["frame"] + 1),
    )
    monkeypatch.setattr(dl_mod, "estimate_vertical_shift", lambda *_a, **_k: 140)
    monkeypatch.setattr(
        dl_mod,
        "_scroll_down_until_bottom",
        lambda *_a, **_k: (state.__setitem__("rewound", state["rewound"] + 1) or (snap0, ma)),
    )
    monkeypatch.setattr(
        dl_mod,
        "press_escape",
        lambda: state.__setitem__("esc", state["esc"] + 1),
    )

    def _fake_ocr(s: Any, _r: Any = None) -> list[OCRTextBox]:
        if s.image_1x is win0:
            return [
                OCRTextBox("spec_v2.pdf", Rect(380.0, 432.0, 110.0, 16.0), 0.99),
                OCRTextBox("420 KB", Rect(380.0, 462.0, 56.0, 13.0), 0.99),
            ]
        return [
            OCRTextBox("spec_v1.pdf", Rect(380.0, 232.0, 110.0, 16.0), 0.99),
            OCRTextBox("380 KB", Rect(380.0, 262.0, 56.0, 13.0), 0.99),
        ]

    monkeypatch.setattr(dl_mod, "ocr_region", _fake_ocr)

    # Simulate an undownloaded cloud file on occurrence=2 (`Download to...` -> NSSavePanel)
    def _fake_open_menu(_pid: int, _snap: Any, _ma: Rect, cand: MediaCandidate, _pre: set[int]) -> ContextMenuVerdict:
        if cand.filename_hint == "spec_v2.pdf":
            return ContextMenuVerdict(
                menu_detected=True,
                accepted=True,
                resolved_type="file",
                copy_point=(400.0, 440.0),
                save_as_point=(400.0, 464.0),
            )
        return ContextMenuVerdict(
            menu_detected=True,
            accepted=True,
            resolved_type="file",
            download_to_point=(400.0, 260.0),
        )

    monkeypatch.setattr(dl_mod, "_open_candidate_context_menu", _fake_open_menu)

    def _fake_drive_save_panel(
        _pid: int,
        _pt: tuple[float, float],
        stage_dir: Path,
        _pre_wins: set[int],
        *,
        is_cloud_download: bool,
        output_dir: Path,
    ) -> _ExtractedRawFile:
        assert is_cloud_download is True
        assert stage_dir.is_dir()
        written = stage_dir / "spec_v1_full_unelided.pdf"
        written.write_bytes(b"%PDF-1.7\nhello world\n")
        tmp_dest = output_dir / ".staged_copy.tmp"
        os.replace(written, tmp_dest)
        return _ExtractedRawFile(
            temp_path=tmp_dest,
            source_filename="spec_v1_full_unelided.pdf",
            from_raw_clipboard_bitmap=False,
            extraction_method="download_to_save_panel",
        )

    monkeypatch.setattr(dl_mod, "_drive_save_panel_to_staging_dir", _fake_drive_save_panel)
    monkeypatch.setattr(dl_mod, "_close_save_panel_if_present", lambda: None)

    out_dir = tmp_path / "downloads"
    out_dir.mkdir()
    staging_root = tmp_path / "staging"

    res = download_chat_media_from_open_chat(
        "Research Group",
        output_dir=out_dir,
        query=".pdf",
        media_type="file",
        occurrence=2,
        staging_root=staging_root,
    )
    assert res["ok"] is True
    assert res["chat_name"] == "Research Group"
    assert res["filename"] == "spec_v1_full_unelided.pdf"
    assert res["media_type"] == "file"
    assert res["mime_type"] == "application/pdf"
    assert Path(res["saved_path"]).read_bytes().startswith(b"%PDF-1.7")
    # Occurrence 1 was dismissed cleanly via Escape, staging dir cleaned up, and viewport rewound to bottom!
    assert state["esc"] >= 1
    assert state["rewound"] == 1
    assert list(staging_root.iterdir()) == []

    # Expired file card on target occurrence fast-fails with `media_expired` AND still rewinds viewport!
    state["frame"] = 0
    state["rewound"] = 0

    def _fake_ocr_expired(s: Any, _r: Any = None) -> list[OCRTextBox]:
        if s.image_1x is win0:
            return [
                OCRTextBox("old_slides.pptx", Rect(380.0, 432.0, 120.0, 16.0), 0.99),
                OCRTextBox("8.2 MB", Rect(380.0, 462.0, 56.0, 13.0), 0.99),
            ]
        return [
            OCRTextBox("expired_doc.pdf", Rect(380.0, 232.0, 120.0, 16.0), 0.99),
            OCRTextBox("1.2 MB · File expired", Rect(380.0, 262.0, 130.0, 13.0), 0.99),
        ]

    monkeypatch.setattr(dl_mod, "ocr_region", _fake_ocr_expired)
    monkeypatch.setattr(
        dl_mod,
        "_open_candidate_context_menu",
        lambda *_a, **_k: ContextMenuVerdict(
            menu_detected=True,
            accepted=False,
            reject_reason="not_downloadable",
        ),
    )

    with pytest.raises(MediaDownloadError) as exc_exp:
        download_chat_media_from_open_chat(
            "Research Group",
            output_dir=out_dir,
            query="expired_doc.pdf",
            media_type="file",
            occurrence=1,
            staging_root=staging_root,
        )
    assert exc_exp.value.error_code == "media_expired"
    assert state["rewound"] == 1


def test_sunset_photo_xlsx_green_icon_me_screenshot_and_short_title_split_merge() -> None:
    win_img = make_dark_wechat_window(1020, 820, sidebar_x=300, header_y=51, composer_y=720)
    layout = detect_main_window_layout(win_img)
    assert layout.message_area is not None
    ma = layout.message_area
    draw = ImageDraw.Draw(win_img)

    # 1. Warm orange sunset photo (`orange_ratio == 1.0`, textless) -> MUST be kept!
    draw.rectangle((320, 70, 356, 106), fill=(90, 120, 160))
    draw.rectangle((368, 70, 588, 200), fill=(235, 130, 55))

    # 2. Actual Red Packet card (`orange_ratio == 1.0`, card size + "WeChat Red Packet") -> MUST be skipped!
    draw.rectangle((320, 218, 356, 254), fill=(90, 120, 160))
    draw.rectangle((368, 218, 608, 296), fill=(235, 145, 58))

    # 3. Excel `.xlsx` file card with a large green icon `(33, 150, 83)` on the right -> MUST be `"file"`!
    draw.rectangle((320, 314, 356, 350), fill=(90, 120, 160))
    draw.rectangle((368, 314, 610, 390), fill=(46, 46, 48))
    draw.rectangle((560, 326, 602, 376), fill=(33, 150, 83))

    # 4. ME neutral dark-background text screenshot (`query=None`) -> MUST be kept!
    draw.rectangle((964, 408, 1000, 444), fill=(110, 150, 90))
    draw.rectangle((760, 408, 952, 468), fill=(46, 46, 48))

    # 5. Split screenshot with a 28px top title bar + 8px gap + 100px body (overlapping own 36pt avatar) -> MUST merge!
    draw.rectangle((320, 490, 356, 526), fill=(90, 120, 160))
    draw.rectangle((368, 490, 548, 518), fill=(240, 240, 242))
    draw.rectangle((368, 526, 548, 626), fill=(240, 240, 242))

    # 6. Short 26px OTHER text bubble + narrow quote sub-pill ("Bob: [Photo]") -> BOTH skipped!
    draw.rectangle((320, 642, 356, 678), fill=(90, 120, 160))
    draw.rectangle((368, 642, 530, 668), fill=(47, 47, 48))
    draw.rectangle((368, 674, 478, 700), fill=(38, 38, 40))

    ocr_boxes = [
        OCRTextBox("Best wishes", Rect(382.0, 230.0, 96.0, 16.0), 0.99),
        OCRTextBox("WeChat Red Packet", Rect(382.0, 272.0, 132.0, 12.0), 0.99),
        OCRTextBox("metrics_2026.xlsx", Rect(380.0, 326.0, 140.0, 16.0), 0.99),
        OCRTextBox("92 KB", Rect(380.0, 356.0, 48.0, 13.0), 0.99),
        OCRTextBox("X", Rect(575.0, 344.0, 12.0, 14.0), 0.95),
        OCRTextBox("Traceback (most recent):", Rect(772.0, 418.0, 168.0, 15.0), 0.99),
        OCRTextBox("ValueError: bad shape", Rect(772.0, 440.0, 158.0, 15.0), 0.99),
        OCRTextBox("Dashboard Header", Rect(380.0, 496.0, 130.0, 15.0), 0.99),
        OCRTextBox("Chart Metric: 99.4%", Rect(380.0, 558.0, 142.0, 16.0), 0.99),
        OCRTextBox("Sounds good", Rect(380.0, 647.0, 136.0, 16.0), 0.99),
        OCRTextBox("Bob: [Photo]", Rect(378.0, 679.0, 88.0, 14.0), 0.99),
    ]

    cands = locate_visible_media_candidates(
        make_snapshot(win_img), ma, query=None, ocr_fn=lambda _s, _r: ocr_boxes
    )
    assert len(cands) == 4
    assert cands[0].inferred_type == "image" and cands[0].matched_text is None
    assert cands[1].inferred_type == "file" and cands[1].filename_hint == "metrics_2026.xlsx"
    assert cands[2].inferred_type == "image" and cands[2].sender == "ME"
    assert cands[3].inferred_type == "image" and "Dashboard Header" in (cands[3].matched_text or "")
    assert "Chart Metric: 99.4%" in (cands[3].matched_text or "")

    # Stage-2 menu resolution distinguishes downloaded file (`Open` / `Open With`) vs image (`Open in new window`)
    def _mk(labels: list[str]) -> list[OCRTextBox]:
        return [
            OCRTextBox(lbl, Rect(10.0, 10.0 + i * 22.0, 120.0, 18.0), 0.99)
            for i, lbl in enumerate(labels)
        ]

    v_dl_file = classify_media_context_menu(
        _mk(["Open", "Open With…", "Copy", "Save as…", 'Show in "Finder"']),
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_dl_file.accepted is True and v_dl_file.resolved_type == "file"

    v_std_img = classify_media_context_menu(
        _mk(["Copy", "Edit", "Save as…", "Open in new window", "Open With…"]),
        from_overlay_window=True,
        stage1_type="file",
    )
    assert v_std_img.accepted is True and v_std_img.resolved_type == "image"


def test_uncovered_avatar_skips_group_header_and_trailing_centered_timestamp() -> None:
    img = Image.new("RGB", (900, 620), (250, 250, 250))
    draw = ImageDraw.Draw(img)
    ma = Rect(300.0, 52.0, 600.0, 460.0)
    # Group avatar aligned with sender nickname header ("Alice" at y=102..114)
    draw.rectangle((320, 100, 356, 136), fill=(55, 110, 190))
    draw.rectangle((368, 102, 412, 114), fill=(170, 170, 175))
    # Subtle white screenshot at y=122..226
    draw.rectangle((368, 122, 530, 226), fill=(253, 253, 253))
    # Centered timestamp at y=252..264 (`x=560..640`)
    draw.rectangle((560, 252, 640, 264), fill=(185, 185, 188))

    ocr_boxes = [
        OCRTextBox("Alice", Rect(368.0, 101.0, 44.0, 13.0), 0.99),
        OCRTextBox("12:30", Rect(580.0, 251.0, 40.0, 13.0), 0.99),
    ]
    cands = locate_visible_media_candidates(
        make_snapshot(img), ma, ocr_fn=lambda _s, _r: ocr_boxes
    )
    assert len(cands) == 1
    assert cands[0].sender == "OTHER"
    assert cands[0].sender_name == "Alice"
    assert cands[0].matched_text is None
    assert 120.0 <= cands[0].bubble_rect.y <= 126.0
    assert cands[0].bubble_rect.bottom <= 232.0
    assert cands[0].bubble_rect.right <= 536.0


def test_clipped_tall_photo_dedup_gif_zero_shift_and_pic_thum_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dl_mod.time, "sleep", lambda _s: None)

    # 1. `.pic_thum` NSURL on Copy is rejected so Save as runs instead of saving thumbnail!
    thum_path = tmp_path / "e4a912bc881.pic_thum"
    thum_path.write_bytes(_make_png_bytes(120, 120))
    pb_thum = _FakePasteboard(on_copy_urls=[_FakeURL(str(thum_path))])
    monkeypatch.setattr(dl_mod, "click_screen_point", lambda _x, _y: pb_thum.trigger_wechat_copy())
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    assert (
        _try_extract_via_copy(
            (50.0, 50.0),
            resolved_type="image",
            bubble_rect=Rect(0, 0, 220, 160),
            output_dir=out_dir,
            pasteboard=pb_thum,
        )
        is None
    )

    # 2. Tall photo bottom-clipped on scroll + animated GIF at top (`shift_dy == 0`) never double-counts `occurrence=2`!
    win0 = make_dark_wechat_window(1020, 700, sidebar_x=300, header_y=51, composer_y=580)
    win1 = make_dark_wechat_window(1020, 700, sidebar_x=300, header_y=51, composer_y=580)
    win2 = make_dark_wechat_window(1020, 700, sidebar_x=300, header_y=51, composer_y=580)
    layout = detect_main_window_layout(win0)
    assert layout.message_area is not None
    ma = layout.message_area

    # Paint a vertical rainbow gradient tall photo (200x320) at y=110..430 on win0,
    # shifted by +210px to y=320..579 (bottom-clipped at composer_y=580!) on win1 & win2,
    # plus an animated GIF at y=90..190 on win1 (red) -> win2 (blue) with `shift_dy == 0`!
    d0 = ImageDraw.Draw(win0)
    d0.rectangle((320, 110, 356, 146), fill=(90, 120, 160))
    for ry in range(320):
        col = (40 + (ry * 180) // 320, 210 - (ry * 140) // 320, 95 + (ry % 50))
        d0.line((368, 110 + ry, 568, 110 + ry), fill=col)

    for w_im, gif_col in ((win1, (220, 40, 40)), (win2, (40, 70, 225))):
        dw = ImageDraw.Draw(w_im)
        dw.rectangle((320, 90, 356, 126), fill=(90, 120, 160))
        dw.rectangle((368, 90, 520, 190), fill=gif_col)
        dw.rectangle((320, 320, 356, 356), fill=(90, 120, 160))
        for ry in range(259):
            col = (40 + (ry * 180) // 320, 210 - (ry * 140) // 320, 95 + (ry % 50))
            dw.line((368, 320 + ry, 568, 320 + ry), fill=col)

    snaps = [make_snapshot(win0), make_snapshot(win1), make_snapshot(win2)]
    st = {"idx": 0}
    monkeypatch.setattr(dl_mod, "activate_wechat", lambda: 5555)
    monkeypatch.setattr(dl_mod, "list_wechat_overlay_windows", lambda *_a, **_k: [])
    monkeypatch.setattr(dl_mod, "list_wechat_windows", lambda _p: [{"window_id": 1, "title": "Weixin", "bounds": snaps[0].bounds}])
    monkeypatch.setattr(dl_mod, "scroll_to_bottom", lambda _p: (snaps[0], ma, 1))
    monkeypatch.setattr(dl_mod, "find_main_wechat_window", lambda _p: {"window_id": 1, "title": "Weixin", "bounds": snaps[0].bounds})
    monkeypatch.setattr(dl_mod, "capture_window", lambda _w: snaps[min(st["idx"], 2)])
    monkeypatch.setattr(dl_mod, "post_scroll", lambda _pt, _d: st.__setitem__("idx", st["idx"] + 1))
    monkeypatch.setattr(dl_mod, "estimate_vertical_shift", lambda *_a, **_k: 210 if st["idx"] == 1 else 0)
    monkeypatch.setattr(dl_mod, "_scroll_down_until_bottom", lambda *_a, **_k: (snaps[0], ma))
    monkeypatch.setattr(dl_mod, "ocr_region", lambda *_a, **_k: [])
    monkeypatch.setattr(dl_mod, "press_escape", lambda: None)
    monkeypatch.setattr(dl_mod, "_close_save_panel_if_present", lambda: None)
    monkeypatch.setattr(
        dl_mod,
        "_open_candidate_context_menu",
        lambda *_a, **_k: ContextMenuVerdict(
            menu_detected=True,
            accepted=True,
            resolved_type="image",
            save_as_point=(400.0, 200.0),
        ),
    )

    # Request occurrence=3 when only 2 physical images exist (tall photo + animated GIF):
    # neither the bottom-clipped tall photo nor the color-changing GIF may be double-counted!
    with pytest.raises(MediaDownloadError) as exc_nf:
        download_chat_media_from_open_chat(
            "Album Chat",
            output_dir=out_dir,
            media_type="image",
            occurrence=3,
        )
    assert exc_nf.value.error_code == "media_not_found"


def test_narrow_xlsx_gif_show_in_finder_split_gap_clip_and_b2_expired_modal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dl_mod.time, "sleep", lambda _s: None)

    def _mk(labels: list[str]) -> list[OCRTextBox]:
        return [
            OCRTextBox(lbl, Rect(10.0, 10.0 + i * 20.0, 120.0, 16.0), 0.99)
            for i, lbl in enumerate(labels)
        ]

    # 1. GIF without Edit/Add Sticker/Open in new window + shared 'Show in "Finder"' stays `"image"`!
    v_gif_finder = classify_media_context_menu(
        _mk(["Copy", "Forward...", "Favorites", "Save as…", "Quote", 'Show in "Finder"', "Delete"]),
        from_overlay_window=True,
        stage1_type="image",
    )
    assert v_gif_finder.accepted is True and v_gif_finder.resolved_type == "image"

    # 2. Image screenshot of a file card (`stage1_type="file"`) with `Edit` + `Show in "Finder"` resolves to `"image"`!
    v_edit_finder = classify_media_context_menu(
        _mk(["复制", "编辑", "另存为...", "在「访达」中显示"]),
        from_overlay_window=True,
        stage1_type="file",
    )
    assert v_edit_finder.accepted is True and v_edit_finder.resolved_type == "image"

    # 3. Narrow 185x76 2-line `.xlsx` file card with large green icon (`green_ratio > 0.35`, `border_green_ratio == 0.0`)
    win_narrow = make_dark_wechat_window(620, 620, sidebar_x=220, header_y=51, composer_y=520)
    layout_n = detect_main_window_layout(win_narrow)
    assert layout_n.message_area is not None
    dn = ImageDraw.Draw(win_narrow)
    dn.rectangle((238, 120, 274, 156), fill=(90, 120, 160))
    dn.rectangle((284, 120, 469, 196), fill=(46, 46, 48))
    dn.rectangle((420, 132, 464, 182), fill=(33, 150, 83))  # 44x50 green Excel icon
    narrow_boxes = [
        OCRTextBox("quarterly_financial_", Rect(294.0, 128.0, 118.0, 15.0), 0.99),
        OCRTextBox("summary_2026.xlsx", Rect(294.0, 147.0, 118.0, 15.0), 0.99),
        OCRTextBox("148 KB", Rect(294.0, 171.0, 52.0, 13.0), 0.99),
    ]
    cands_n = locate_visible_media_candidates(
        make_snapshot(win_narrow), layout_n.message_area, ocr_fn=lambda _s, _r: narrow_boxes
    )
    assert len(cands_n) == 1
    assert cands_n[0].inferred_type == "file"
    assert cands_n[0].filename_hint == "quarterly_financial_summary_2026.xlsx"

    # 4. Split-merged screenshot whose internal gap crosses `message_area.bottom` on scroll (with -4px shift_dy error)
    win_a = make_dark_wechat_window(1020, 700, sidebar_x=300, header_y=51, composer_y=580)
    win_b = make_dark_wechat_window(1020, 700, sidebar_x=300, header_y=51, composer_y=580)
    ma = detect_main_window_layout(win_a).message_area
    assert ma is not None
    da = ImageDraw.Draw(win_a)
    da.rectangle((320, 110, 356, 146), fill=(90, 120, 160))
    for ry in range(260):
        col = (60 + ((ry * 37) % 160), 90 + ((ry * 53) % 140), 180)
        da.line((368, 110 + ry, 548, 110 + ry), fill=col)
    # 18px background gap at y=370..388 + bottom footer band at y=388..450
    da.rectangle((368, 388, 548, 450), fill=(240, 240, 242))

    # Scroll up by +200px (actual), so top block sits at y=310..570 (`< 580 - 6`) and gap crosses 580!
    db = ImageDraw.Draw(win_b)
    db.rectangle((320, 310, 356, 346), fill=(90, 120, 160))
    for ry in range(260):
        col = (60 + ((ry * 37) % 160), 90 + ((ry * 53) % 140), 180)
        db.line((368, 310 + ry, 548, 310 + ry), fill=col)

    e_a = dl_mod._make_seen_media_entry(
        win_a,
        ma,
        locate_visible_media_candidates(
            make_snapshot(win_a),
            ma,
            ocr_fn=lambda _s, _r: [OCRTextBox("Footer Line", Rect(380.0, 405.0, 90.0, 16.0), 0.99)],
        )[0],
    )
    # Simulate shift_dy = 196 (-4px estimation error vs actual +200px)
    e_a.y_top += 196.0
    e_a.y_bot += 196.0
    e_b = dl_mod._make_seen_media_entry(
        win_b,
        ma,
        locate_visible_media_candidates(make_snapshot(win_b), ma, ocr_fn=lambda _s, _r: [])[0],
    )
    assert dl_mod._same_physical_media_bubble(e_b, e_a, ma) is True

    # 5. Channel B2 post-download `Copy` triggering an `expired` modal raises `media_expired` immediately!
    snap_stub = make_snapshot(win_a)
    cand_stub = cands_n[0]
    monkeypatch.setattr(dl_mod, "_wait_for_in_chat_file_download", lambda *_a, **_k: None)
    monkeypatch.setattr(dl_mod, "find_main_wechat_window", lambda _p: {"window_id": 1, "title": "Weixin", "bounds": snap_stub.bounds})
    monkeypatch.setattr(dl_mod, "capture_window", lambda _w: snap_stub)
    monkeypatch.setattr(dl_mod, "click_screen_point", lambda *_a: None)
    monkeypatch.setattr(dl_mod, "_try_extract_via_copy", lambda *_a, **_k: None)
    monkeypatch.setattr(dl_mod, "_inspect_and_handle_media_modals", lambda *_a, **_k: "expired")
    monkeypatch.setattr(
        dl_mod,
        "_open_candidate_context_menu",
        lambda *_a, **_k: ContextMenuVerdict(
            menu_detected=True,
            accepted=True,
            resolved_type="file",
            copy_point=(350.0, 150.0),
        ),
    )

    with pytest.raises(MediaDownloadError) as exc_b2_exp:
        dl_mod._extract_accepted_candidate(
            999,
            snap_stub,
            ma,
            cand_stub,
            ContextMenuVerdict(
                menu_detected=True,
                accepted=True,
                resolved_type="file",
                download_point=(350.0, 150.0),
            ),
            output_dir=tmp_path,
            pre_overlay_ids=set(),
            pre_window_ids=set(),
        )
    assert exc_b2_exp.value.error_code == "media_expired"


def test_wechat_42_compact_file_size_low_icon_density_rewind_and_bg_cloud_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 1. WeChat 4.2 compact '2.3K' file card with thin '.txt' outline icon (icon_density ~ 0.025)
    img = Image.new("RGB", (700, 500), (25, 25, 26))
    dw = ImageDraw.Draw(img)
    card_r = Rect(410.0, 120.0, 236.0, 86.0)
    dw.rectangle((410, 120, 645, 205), fill=(44, 44, 46))
    # Paint thin 1px document outline icon (~4% density) in right-hand icon slot
    dw.rectangle((602, 134, 628, 168), outline=(180, 180, 185), width=1)
    lines_2k = (
        OCRTextBox("bgtest-1364-2kb.txt", Rect(422.0, 132.0, 136.0, 16.0), 0.99),
        OCRTextBox("2.3K", Rect(422.0, 156.0, 32.0, 14.0), 0.99),
        OCRTextBox("微信电脑版", Rect(422.0, 182.0, 62.0, 13.0), 0.98),
    )
    stats = dl_mod._sample_bubble_surface_stats(img, card_r, lines_2k)
    ok_file, fname, expired = dl_mod._classify_file_card_candidate(
        img, card_r, lines_2k, list(lines_2k), 340.0, stats
    )
    assert (ok_file, fname, expired) == (True, "bgtest-1364-2kb.txt", False)

    # Conversational bubble containing lowercase '10k' or '4K video' must NOT match compact size regex
    chat_lines = (
        OCRTextBox("Budget update", Rect(422.0, 132.0, 96.0, 16.0), 0.99),
        OCRTextBox("around 10k total", Rect(422.0, 156.0, 110.0, 16.0), 0.99),
    )
    ok_chat, _, _ = dl_mod._classify_file_card_candidate(
        img, card_r, chat_lines, list(chat_lines), 340.0, stats
    )
    assert ok_chat is False

    # 2. Fullwidth bracket query matching (`[v2026]` vs OCR `［v2026］纪要.pdf`)
    cand_fw = MediaCandidate(
        bubble_rect=card_r,
        sender="OTHER",
        inferred_type="file",
        matched_text="［v2026］纪要.pdf\n2.3K",
        filename_hint="［v2026］纪要.pdf",
    )
    assert dl_mod.candidate_matches_query(cand_fw, "[v2026]纪要.pdf") is True

    # 3. Cloud file with BOTH `download_point` and `download_to_point` prefers background
    #    in-chat Download -> Copy (`Channel B2`) without touching NSSavePanel!
    monkeypatch.setattr(dl_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(dl_mod, "find_main_wechat_window", lambda _p: {"window_id": 1, "bounds": Rect(0, 0, 700, 500)})
    snap_stub = make_snapshot(img)
    monkeypatch.setattr(dl_mod, "capture_window", lambda _w: snap_stub)
    clicked_pts: list[tuple[float, float]] = []
    monkeypatch.setattr(dl_mod, "click_screen_point", lambda x, y: clicked_pts.append((x, y)))
    monkeypatch.setattr(dl_mod, "_wait_for_in_chat_file_download", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        dl_mod,
        "_open_candidate_context_menu",
        lambda *_a, **_kw: ContextMenuVerdict(
            menu_detected=True,
            accepted=True,
            resolved_type="file",
            copy_point=(420.0, 140.0),
            save_as_point=(420.0, 220.0),
        ),
    )
    copied_file = tmp_path / "cloud_bg.pdf"
    copied_file.write_bytes(b"%PDF-1.4 background copy")
    monkeypatch.setattr(
        dl_mod,
        "_try_extract_via_copy",
        lambda *_a, **_kw: dl_mod._ExtractedRawFile(
            temp_path=copied_file,
            source_filename="cloud_bg.pdf",
            from_raw_clipboard_bitmap=False,
            extraction_method="clipboard_file_url",
        ),
    )
    monkeypatch.setattr(
        dl_mod,
        "_drive_save_panel_to_staging_dir",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("NSSavePanel must not be called")),
    )
    extracted, _ = dl_mod._extract_accepted_candidate(
        999,
        snap_stub,
        Rect(300, 52, 400, 380),
        cand_fw,
        ContextMenuVerdict(
            menu_detected=True,
            accepted=True,
            resolved_type="file",
            download_point=(420.0, 160.0),
            download_to_point=(420.0, 190.0),
        ),
        output_dir=tmp_path,
        pre_overlay_ids=set(),
        pre_window_ids=set(),
    )
    assert extracted.extraction_method == "clipboard_file_url"
    assert (420.0, 160.0) in clicked_pts

    # 3b. If deadline expires right after dismissing context menu, stale `download_to_point`
    #     must NOT be clicked via NSSavePanel; `media_download_timeout` is raised cleanly.
    fake_now = {"t": 100.0}
    monkeypatch.setattr(dl_mod.time, "monotonic", lambda: fake_now["t"])
    monkeypatch.setattr(
        dl_mod,
        "_open_candidate_context_menu",
        lambda *_a, **_kw: ContextMenuVerdict(
            menu_detected=True,
            accepted=True,
            resolved_type="file",
            download_point=(420.0, 160.0),
            download_to_point=(420.0, 190.0),
        ),
    )
    monkeypatch.setattr(
        dl_mod,
        "click_screen_point",
        lambda _x, _y: fake_now.__setitem__("t", fake_now["t"] + 31.0),
    )
    with pytest.raises(MediaDownloadError) as exc_to:
        dl_mod._extract_accepted_candidate(
            999,
            snap_stub,
            Rect(300, 52, 400, 380),
            cand_fw,
            ContextMenuVerdict(
                menu_detected=True,
                accepted=True,
                resolved_type="file",
                download_point=(420.0, 160.0),
                download_to_point=(420.0, 190.0),
            ),
            output_dir=tmp_path,
            pre_overlay_ids=set(),
            pre_window_ids=set(),
        )
    assert exc_to.value.error_code == "media_download_timeout"

    # 4. `_scroll_down_until_bottom` with `min_confirm_rounds=2` does not abort when frame 0 lags
    import wechat_mcp.fetch_messages_by_chat_utils as fm_mod

    bot_img = Image.new("RGB", (700, 500), (20, 20, 20))
    ImageDraw.Draw(bot_img).rectangle((340, 260, 520, 340), fill=(7, 193, 96))
    top_img = Image.new("RGB", (700, 500), (20, 20, 20))
    ImageDraw.Draw(top_img).rectangle((340, 90, 520, 170), fill=(90, 90, 210))
    ma = Rect(300.0, 52.0, 380.0, 380.0)
    bot_sig = fm_mod._message_area_signature(bot_img, ma)
    frames = iter(
        [
            make_snapshot(top_img),  # frame 0 lagged (unchanged!)
            make_snapshot(bot_img),  # frame 1 reached bottom!
        ]
    )
    scroll_calls: list[int] = []
    monkeypatch.setattr(fm_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(fm_mod, "post_scroll", lambda _c, d: scroll_calls.append(d))
    monkeypatch.setattr(fm_mod, "find_main_wechat_window", lambda _p: {"window_id": 1, "bounds": Rect(0, 0, 700, 500)})
    monkeypatch.setattr(fm_mod, "capture_window", lambda _w: next(frames))

    end_snap, _ = fm_mod._scroll_down_until_bottom(
        999,
        make_snapshot(top_img),
        ma,
        downward_sign=-1,
        min_confirm_rounds=2,
        target_bottom_sig=bot_sig,
    )
    assert len(scroll_calls) == 6  # survived frame-0 lag and converged on frame 1!
    assert fm_mod._signatures_match(fm_mod._message_area_signature(end_snap.image_1x, ma), bot_sig)



