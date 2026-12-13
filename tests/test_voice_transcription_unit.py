from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import AppKit
from PIL import Image, ImageDraw
import pytest

import wechat_mcp.download_chat_media_utils as dl_mod
import wechat_mcp.fetch_messages_by_chat_utils as fmu
from wechat_mcp.fetch_messages_by_chat_utils import (
    ChatMessage,
    LocatedChatMessage,
    detect_message_bubbles,
    fuse_bubbles_and_ocr,
    fuse_bubbles_and_ocr_located,
    merge_older_messages_with_alignment,
)
import wechat_mcp.reply_to_messages_by_chat_utils as reply_mod
import wechat_mcp.voice_transcription_utils as vtu
from wechat_mcp.voice_transcription_utils import (
    compute_safe_voice_bar_point,
    expected_voice_bubble_width,
    format_voice_placeholder,
    transcribe_voice_bubble,
)
import wechat_mcp.wechat_accessibility as wa
from wechat_mcp.wechat_vision import OCRTextBox, Rect, WindowSnapshot


@dataclass
class _FakeCGImage:
    width: int
    height: int


class _FakePasteboardItem:
    def __init__(self, mapping: dict[str, bytes]) -> None:
        self._mapping = dict(mapping)

    def types(self) -> list[str]:
        return list(self._mapping.keys())

    def dataForType_(self, pb_type: str) -> Any:
        raw = self._mapping.get(pb_type)
        if raw is None:
            return None
        return AppKit.NSData.dataWithBytes_length_(raw, len(raw))


class _FakePasteboard:
    def __init__(self, initial_text: str = "USER_ORIGINAL_CLIPBOARD") -> None:
        self._change_count = 1
        self._strings: dict[str, str] = {
            AppKit.NSPasteboardTypeString: initial_text
        }
        self._items: list[_FakePasteboardItem] = [
            _FakePasteboardItem(
                {AppKit.NSPasteboardTypeString: initial_text.encode("utf-8")}
            )
        ]

    def changeCount(self) -> int:
        return self._change_count

    def pasteboardItems(self) -> list[_FakePasteboardItem]:
        return list(self._items)

    def clearContents(self) -> int:
        self._change_count += 1
        self._strings.clear()
        self._items.clear()
        return self._change_count

    def setString_forType_(self, text: str, pb_type: str) -> bool:
        self._change_count += 1
        self._strings[pb_type] = text
        self._items = [_FakePasteboardItem({pb_type: text.encode("utf-8")})]
        return True

    def stringForType_(self, pb_type: str) -> str | None:
        if pb_type in self._strings:
            return self._strings[pb_type]
        for item in self._items:
            ns_data = item.dataForType_(pb_type)
            if ns_data is not None:
                return bytes(ns_data).decode("utf-8")
        return None

    def writeObjects_(self, objects: list[Any]) -> bool:
        restored_items: list[_FakePasteboardItem] = []
        restored_strings: dict[str, str] = {}
        for obj in objects:
            mapping: dict[str, bytes] = {}
            for t in obj.types():
                ns_data = obj.dataForType_(t)
                if ns_data is not None:
                    raw = bytes(ns_data)
                    mapping[t] = raw
                    if t == AppKit.NSPasteboardTypeString:
                        restored_strings[t] = raw.decode("utf-8")
            restored_items.append(_FakePasteboardItem(mapping))
        self._items = restored_items
        self._strings = restored_strings
        return True


def _make_canvas(
    width: int = 960,
    height: int = 720,
    *,
    light: bool = False,
) -> tuple[Image.Image, Rect]:
    bg = (250, 250, 250) if light else (30, 30, 31)
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    # Left nav + sidebar + header + composer dividers matching WeChat 4.x layout
    nav_c = (235, 235, 235) if light else (42, 42, 43)
    side_c = (244, 244, 244) if light else (37, 37, 38)
    div_c = (218, 218, 218) if light else (55, 55, 57)
    draw.rectangle((0, 0, 59, height - 1), fill=nav_c)
    draw.rectangle((60, 0, 299, height - 1), fill=side_c)
    draw.line((300, 0, 300, height - 1), fill=div_c, width=1)
    draw.line((300, 51, width - 1, 51), fill=div_c, width=1)
    draw.line((300, height - 140, width - 1, height - 140), fill=div_c, width=1)
    ma = Rect(300.0, 52.0, float(width - 300), float(height - 140 - 52))
    return img, ma


def _draw_voice_bar(
    img: Image.Image,
    ma: Rect,
    *,
    sender: str,
    y: int,
    duration_sec: int,
    light: bool = False,
    scale: float = 1.0,
    ocr_text: str | None = "AUTO",
    swallow_icon_in_ocr: bool = False,
    group_header_nick: str | None = None,
) -> tuple[Rect, list[OCRTextBox]]:
    draw = ImageDraw.Draw(img)
    avatar_gutter = min(58, max(40, (int(ma.width) - 44) // 2))
    lane_left = int(ma.x) + avatar_gutter
    lane_right = int(ma.right) - avatar_gutter
    lane_w = lane_right - lane_left

    raw_w = int(round(expected_voice_bubble_width(duration_sec) * scale))
    bw = min(lane_w - 2, raw_w)
    bh = int(round(36 * min(1.35, max(0.9, scale))))

    if sender == "OTHER":
        bx0 = lane_left + 4
        bx1 = bx0 + bw
        av_x0 = int(ma.x) + 16
        av_y0 = (y - 20) if group_header_nick else y
        draw.rectangle((av_x0, av_y0, av_x0 + 34, av_y0 + 34), fill=(88, 138, 198))
        fill = (238, 238, 240) if light else (47, 47, 48)
        icon_c = (45, 45, 48) if light else (215, 215, 220)
        draw.rectangle((bx0, y, bx1 - 1, y + bh - 1), fill=fill)
        cy = y + bh // 2
        # Draw 3-arc right-pointing speaker icon inside [bx0+13 .. bx0+26]
        draw.rectangle((bx0 + 13, cy - 2, bx0 + 15, cy + 2), fill=icon_c)
        draw.line((bx0 + 18, cy - 4, bx0 + 18, cy + 4), fill=icon_c, width=2)
        draw.line((bx0 + 23, cy - 6, bx0 + 23, cy + 6), fill=icon_c, width=2)
    else:
        bx1 = lane_right - 4
        bx0 = bx1 - bw
        av_x0 = int(ma.right) - 50
        draw.rectangle((av_x0, y, av_x0 + 34, y + 34), fill=(110, 155, 125))
        fill = (149, 236, 105) if light else (62, 179, 96)
        icon_c = (24, 58, 28) if light else (235, 250, 238)
        draw.rectangle((bx0, y, bx1 - 1, y + bh - 1), fill=fill)
        cy = y + bh // 2
        # Draw 3-arc left-pointing speaker icon inside [bx1-26 .. bx1-13]
        draw.rectangle((bx1 - 16, cy - 2, bx1 - 14, cy + 2), fill=icon_c)
        draw.line((bx1 - 19, cy - 4, bx1 - 19, cy + 4), fill=icon_c, width=2)
        draw.line((bx1 - 24, cy - 6, bx1 - 24, cy + 6), fill=icon_c, width=2)

    boxes: list[OCRTextBox] = []
    if group_header_nick and sender == "OTHER":
        boxes.append(
            OCRTextBox(
                group_header_nick,
                Rect(float(bx0), float(y - 19), 64.0, 14.0),
                0.98,
            )
        )
    if ocr_text is not None:
        label = f'{duration_sec}"' if ocr_text == "AUTO" else ocr_text
        if sender == "OTHER":
            ox = float(bx0 + (12 if swallow_icon_in_ocr else 34))
            ow = 42.0 if swallow_icon_in_ocr else 22.0
        else:
            ow = 42.0 if swallow_icon_in_ocr else 22.0
            ox = float(bx1 - (12 if swallow_icon_in_ocr else 34)) - ow
        boxes.append(
            OCRTextBox(label, Rect(ox, float(y + bh // 2 - 7), ow, 14.0), 0.96)
        )

    return Rect(float(bx0), float(y), float(bw), float(bh)), boxes


def _draw_neutral_subbubble(
    img: Image.Image,
    *,
    parent_rect: Rect,
    parent_sender: str,
    width: int,
    height: int,
    gap: int = 5,
    light: bool = False,
    lines: list[str] | None = None,
    spinner: bool = False,
) -> tuple[Rect, list[OCRTextBox]]:
    draw = ImageDraw.Draw(img)
    fill = (255, 255, 255) if light else (46, 46, 48)
    y0 = int(parent_rect.bottom) + gap
    if parent_sender == "OTHER":
        x0 = int(parent_rect.x) + 6
    else:
        x0 = int(parent_rect.right) - 6 - width
    draw.rectangle((x0, y0, x0 + width - 1, y0 + height - 1), fill=fill)

    if spinner:
        cx = x0 + width // 2
        cy = y0 + height // 2
        ink = (150, 150, 155)
        draw.ellipse((cx - 7, cy - 7, cx + 7, cy + 7), outline=ink, width=2)

    boxes: list[OCRTextBox] = []
    if lines:
        for idx, ln in enumerate(lines):
            ly = float(y0 + 10 + idx * 18)
            boxes.append(
                OCRTextBox(
                    ln,
                    Rect(float(x0 + 10), ly, float(max(14, width - 20)), 15.0),
                    0.95,
                )
            )
    return Rect(float(x0), float(y0), float(width), float(height)), boxes


def test_voice_bar_detection_across_themes_scales_narrow_panes_and_false_positive_guards() -> None:
    # 1. Dark Mode: OTHER 18", ME 5" (Path A2 swallowed arcs), OTHER textless Path B,
    #    plus negative samples (typed "18", space-padded "18          ", solid rect, sticker).
    dark_img, ma = _make_canvas(960, 860, light=False)
    draw = ImageDraw.Draw(dark_img)
    ocr_boxes: list[OCRTextBox] = []

    _, b1 = _draw_voice_bar(dark_img, ma, sender="OTHER", y=70, duration_sec=18, light=False)
    ocr_boxes.extend(b1)

    _, b2 = _draw_voice_bar(
        dark_img,
        ma,
        sender="ME",
        y=130,
        duration_sec=5,
        light=False,
        ocr_text='5" (((',
        swallow_icon_in_ocr=True,
    )
    ocr_boxes.extend(b2)

    # Textless Path B voice bar (OCR missed short duration digits)
    _, _ = _draw_voice_bar(
        dark_img, ma, sender="OTHER", y=195, duration_sec=12, light=False, ocr_text=None
    )

    # Negative A: compact typed "18" bubble (width 46pt < min_w & no speaker icon)
    draw.rectangle((316, 260, 350, 294), fill=(90, 130, 185))
    draw.rectangle((364, 260, 410, 294), fill=(47, 47, 48))
    ocr_boxes.append(OCRTextBox("18", Rect(374.0, 270.0, 18.0, 14.0), 0.99))

    # Negative B: space-padded spoofed text '18"            ' (width 164pt, NO speaker outside text!)
    draw.rectangle((316, 320, 350, 354), fill=(90, 130, 185))
    draw.rectangle((364, 320, 528, 356), fill=(47, 47, 48))
    ocr_boxes.append(OCRTextBox('18"', Rect(376.0, 331.0, 22.0, 14.0), 0.99))

    # Negative C: typed "118" & "5s"
    draw.rectangle((316, 380, 350, 414), fill=(90, 130, 185))
    draw.rectangle((364, 380, 464, 416), fill=(47, 47, 48))
    ocr_boxes.append(OCRTextBox("118", Rect(398.0, 391.0, 24.0, 14.0), 0.99))

    # Negative D: solid neutral blank horizontal card with NO speaker icon (inside == [])
    draw.rectangle((316, 440, 350, 474), fill=(90, 130, 185))
    draw.rectangle((364, 440, 490, 476), fill=(47, 47, 48))

    # Negative E: colorful horizontal banner / sticker (inside == [])
    draw.rectangle((316, 500, 350, 534), fill=(90, 130, 185))
    draw.rectangle((364, 500, 490, 536), fill=(210, 85, 45))

    bubbles = detect_message_bubbles(dark_img, ma)
    msgs = fuse_bubbles_and_ocr(bubbles, ocr_boxes, ma, image_1x=dark_img)

    assert [m.to_dict() for m in msgs] == [
        {
            "sender": "OTHER",
            "text": '[Voice 18"]',
            "is_voice": True,
            "voice_duration_sec": 18,
            "voice_transcribed": False,
        },
        {
            "sender": "ME",
            "text": '[Voice 5"]',
            "is_voice": True,
            "voice_duration_sec": 5,
            "voice_transcribed": False,
        },
        {
            "sender": "OTHER",
            "text": "[Voice]",
            "is_voice": True,
            "voice_transcribed": False,
        },
        {"sender": "OTHER", "text": "18"},
        {"sender": "OTHER", "text": '18"'},
        {"sender": "OTHER", "text": "118"},
    ]

    # 2. Light Mode + 1.35x large font scale + inline "转文字" pill beside OTHER voice bar
    light_img, l_ma = _make_canvas(960, 520, light=True)
    ld = ImageDraw.Draw(light_img)
    v_rect, l_ocr = _draw_voice_bar(
        light_img,
        l_ma,
        sender="OTHER",
        y=80,
        duration_sec=60,
        light=True,
        scale=1.35,
    )
    # Inline "转文字" pill right next to the voice bar
    pill_x = int(v_rect.right) + 8
    ld.rectangle((pill_x, 86, pill_x + 48, 112), fill=(238, 238, 240))
    l_ocr.append(OCRTextBox("转文字", Rect(float(pill_x + 6), 92.0, 36.0, 13.0), 0.95))

    _, l_me_ocr = _draw_voice_bar(
        light_img, l_ma, sender="ME", y=160, duration_sec=3, light=True, ocr_text="3"
    )
    l_ocr.extend(l_me_ocr)

    l_bubbles = detect_message_bubbles(light_img, l_ma)
    l_msgs = fuse_bubbles_and_ocr(l_bubbles, l_ocr, l_ma, image_1x=light_img)
    assert [m.to_dict() for m in l_msgs] == [
        {
            "sender": "OTHER",
            "text": '[Voice 60"]',
            "is_voice": True,
            "voice_duration_sec": 60,
            "voice_transcribed": False,
        },
        {
            "sender": "ME",
            "text": '[Voice 3"]',
            "is_voice": True,
            "voice_duration_sec": 3,
            "voice_transcribed": False,
        },
    ]

    # 3. Compact 500pt window / narrow 224pt message_area (`lane_w = 108pt` clamps 45" bar!)
    narrow_img, n_ma = _make_canvas(524, 480, light=False)
    _, n_ocr = _draw_voice_bar(
        narrow_img, n_ma, sender="ME", y=90, duration_sec=45, light=False
    )
    n_bubbles = detect_message_bubbles(narrow_img, n_ma)
    n_msgs = fuse_bubbles_and_ocr(n_bubbles, n_ocr, n_ma, image_1x=narrow_img)
    assert len(n_msgs) == 1
    assert n_msgs[0].is_voice is True
    assert n_msgs[0].voice_duration_sec == 45


def test_composite_grouping_states_translation_absorption_narrow_me_and_clipping() -> None:
    # 1. Group OTHER transcribed + 3rd WeChat translation sub-bubble, Page 0 loading,
    #    Page 2 native error, and narrow-pane ME wide neutral transcript sub-bubble!
    img, ma = _make_canvas(620, 820, light=False)  # message_area width = 320, lane_w = 204
    ocr: list[OCRTextBox] = []

    # (a) Group OTHER voice bar + transcribed sub-bubble + WeChat translation sub-bubble
    r_grp, b_grp = _draw_voice_bar(
        img,
        ma,
        sender="OTHER",
        y=84,
        duration_sec=14,
        group_header_nick="爸爸",
    )
    ocr.extend(b_grp)
    r_tr, b_tr = _draw_neutral_subbubble(
        img,
        parent_rect=r_grp,
        parent_sender="OTHER",
        width=186,
        height=44,
        lines=["今晚回家吃饭吗？"],
    )
    ocr.extend(b_tr)
    _, b_trans = _draw_neutral_subbubble(
        img,
        parent_rect=Rect(r_tr.x - 6.0, r_tr.y, r_tr.width, r_tr.height),
        parent_sender="OTHER",
        width=186,
        height=46,
        lines=["Coming home for dinner?", "由微信提供翻译支持"],
    )
    ocr.extend(b_trans)

    # (b) Narrow-pane ME voice bar + wide 192pt neutral white/gray transcript sub-bubble
    #     (single-bubble heuristic labels 192pt gray bubble in 204pt lane as OTHER,
    #      but composite grouping must fuse it onto ME via right-edge alignment!)
    r_me, b_me = _draw_voice_bar(img, ma, sender="ME", y=240, duration_sec=8)
    ocr.extend(b_me)
    _, b_me_tr = _draw_neutral_subbubble(
        img,
        parent_rect=r_me,
        parent_sender="ME",
        width=192,
        height=56,
        lines=["回去的，大概六点半到家", "不用等我先吃"],
    )
    ocr.extend(b_me_tr)

    # (c) Page 0 loading spinner (no text, 54x36 neutral sub-bubble)
    r_ld, b_ld = _draw_voice_bar(img, ma, sender="OTHER", y=380, duration_sec=22)
    ocr.extend(b_ld)
    _draw_neutral_subbubble(
        img,
        parent_rect=r_ld,
        parent_sender="OTHER",
        width=54,
        height=36,
        spinner=True,
    )

    # (d) Page 2 error sub-bubble with leading "!" icon glyph
    r_er, b_er = _draw_voice_bar(img, ma, sender="OTHER", y=485, duration_sec=9)
    ocr.extend(b_er)
    _, b_er_sub = _draw_neutral_subbubble(
        img,
        parent_rect=r_er,
        parent_sender="OTHER",
        width=176,
        height=38,
        lines=["! 转文字失败，请重试"],
    )
    ocr.extend(b_er_sub)

    bubbles = detect_message_bubbles(img, ma)
    assert len(bubbles) == 9  # 4 bars + 5 sub-bubbles -> must fuse into exactly 4 messages!
    located = fuse_bubbles_and_ocr_located(bubbles, ocr, ma, image_1x=img)
    assert len(located) == 4

    assert located[0].sender == "OTHER"
    assert located[0].sender_name == "爸爸"
    assert located[0].voice_state == "transcribed"
    assert located[0].transcript_rect == r_tr  # excludes translation block!
    assert located[0].voice_bar_rect == r_grp

    assert located[1].sender == "ME"
    assert located[1].voice_state == "transcribed"
    assert located[1].voice_transcribed is True

    assert located[2].voice_state == "loading"
    assert located[2].voice_transcribed is False

    assert located[3].voice_state == "error"
    assert located[3].voice_error == "转文字失败，请重试"

    dicts = [loc.to_chat_message().to_dict() for loc in located]
    assert dicts == [
        {
            "sender": "OTHER",
            "sender_name": "爸爸",
            "text": "今晚回家吃饭吗？",
            "is_voice": True,
            "voice_duration_sec": 14,
            "voice_transcribed": True,
        },
        {
            "sender": "ME",
            "text": "回去的，大概六点半到家\n不用等我先吃",
            "is_voice": True,
            "voice_duration_sec": 8,
            "voice_transcribed": True,
        },
        {
            "sender": "OTHER",
            "text": '[Voice 22"]',
            "is_voice": True,
            "voice_duration_sec": 22,
            "voice_transcribed": False,
        },
        {
            "sender": "OTHER",
            "text": '[Voice 9"]',
            "is_voice": True,
            "voice_duration_sec": 9,
            "voice_transcribed": False,
            "voice_error": "转文字失败，请重试",
        },
    ]

    # 2. Group-before-clip top & bottom boundary protection:
    #    - Top: <22pt clipped voice bar remnant (12px tall at y=53..64) + orphan B_bot at y=70..112
    #    - Middle: intact normal message
    #    - Bottom: voice bar ending at ma.bottom - 20 (where <22pt B_bot was omitted)
    clip_img, c_ma = _make_canvas(960, 500, light=False)  # ma.y=52, ma.bottom=360
    cd = ImageDraw.Draw(clip_img)
    c_ocr: list[OCRTextBox] = []
    # 12px clipped top remnant of voice bar at y=53..64 (omitted by detect_message_bubbles!)
    cd.rectangle((364, 53, 490, 64), fill=(47, 47, 48))
    # Orphan neutral sub-bubble at y=70..110 (no avatar)
    cd.rectangle((370, 70, 560, 110), fill=(46, 46, 48))
    c_ocr.append(OCRTextBox("Orphan clipped transcript", Rect(380.0, 82.0, 160.0, 15.0), 0.96))

    # Intact middle text bubble with visible avatar
    cd.rectangle((316, 170, 350, 204), fill=(90, 140, 200))
    cd.rectangle((364, 170, 540, 208), fill=(47, 47, 48))
    c_ocr.append(OCRTextBox("Middle intact message", Rect(376.0, 181.0, 145.0, 15.0), 0.99))

    # Bottom voice bar at y=306..342 (ma.bottom - 342 = 18pt < 30pt!)
    _, b_bot_v = _draw_voice_bar(clip_img, c_ma, sender="OTHER", y=306, duration_sec=15)
    c_ocr.extend(b_bot_v)

    c_bubbles = detect_message_bubbles(clip_img, c_ma)
    c_kept = fuse_bubbles_and_ocr(
        c_bubbles,
        c_ocr,
        c_ma,
        drop_top_clipped=True,
        drop_bottom_clipped=True,
        image_1x=clip_img,
    )
    assert [m.text for m in c_kept] == ["Middle intact message"]


def test_dp_alignment_preserves_short_voice_transcript_and_distinct_consecutive_voice_bars() -> None:
    # 1. 1-char transcribed voice "好" in `accumulated` must NEVER be overwritten by '[Voice 18"]'
    #    from an unexpanded/bottom-protected `older_visible` frame!
    acc = [
        ChatMessage(
            sender="OTHER",
            text="好",
            is_voice=True,
            voice_duration_sec=18,
            voice_transcribed=True,
        ),
        ChatMessage(sender="ME", text="那我们下午见"),
    ]
    older = [
        ChatMessage(sender="ME", text="下午两点方便吗？"),
        ChatMessage(
            sender="OTHER",
            text='[Voice 18"]',
            is_voice=True,
            voice_duration_sec=18,
            voice_transcribed=False,
        ),
        ChatMessage(sender="ME", text="那我们下午见"),
    ]
    merged, added, _ = merge_older_messages_with_alignment(older, acc)
    assert added is True
    assert len(merged) == 3
    assert merged[1].is_voice is True
    assert merged[1].voice_transcribed is True
    assert merged[1].text == "好"

    # 2. Two consecutive 5" voice messages with different transcripts must NOT collapse!
    acc_two = [
        ChatMessage(
            sender="OTHER",
            text="第二条五秒语音",
            is_voice=True,
            voice_duration_sec=5,
            voice_transcribed=True,
        ),
        ChatMessage(sender="ME", text="收到"),
    ]
    older_two = [
        ChatMessage(
            sender="OTHER",
            text="第一条五秒语音",
            is_voice=True,
            voice_duration_sec=5,
            voice_transcribed=True,
        ),
        ChatMessage(
            sender="OTHER",
            text="第二条五秒语音",
            is_voice=True,
            voice_duration_sec=5,
            voice_transcribed=True,
        ),
        ChatMessage(sender="ME", text="收到"),
    ]
    merged_two, added_two, _ = merge_older_messages_with_alignment(older_two, acc_two)
    assert added_two is True
    assert [m.text for m in merged_two] == ["第一条五秒语音", "第二条五秒语音", "收到"]

    # 3. V3: Top-clipped 60s tall orphan fragment at j==0 (even if narrow pane labeled it OTHER)
    #    upgrades cleanly into the full ME voice message when revealed!
    full_60s = "这是一段长达六十秒的语音转写全文，前面有很多铺垫内容，最后一句是记得把实验表格发到群里。"
    acc_orphan = [
        ChatMessage(sender="OTHER", text="最后一句是记得把实验表格发到群里。"),
        ChatMessage(sender="OTHER", text="好的马上发"),
    ]
    older_full = [
        ChatMessage(
            sender="ME",
            text=full_60s,
            is_voice=True,
            voice_duration_sec=60,
            voice_transcribed=True,
            _voice_text_authoritative=True,
        ),
        ChatMessage(sender="OTHER", text="好的马上发"),
    ]
    merged_v3, _, _ = merge_older_messages_with_alignment(older_full, acc_orphan)
    assert len(merged_v3) == 2
    assert merged_v3[0].sender == "ME"
    assert merged_v3[0].is_voice is True
    assert merged_v3[0].voice_transcribed is True
    assert merged_v3[0].text == full_60s


def test_streaming_stabilization_hybrid_ocr_copy_and_pasteboard_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_pb = _FakePasteboard("IMPORTANT_USER_CLIPBOARD")
    right_clicks: list[tuple[float, float]] = []
    left_clicks: list[tuple[float, float]] = []
    ocr_calls: list[Rect | None] = []

    # Simulate:
    # - Phase 0 (initial): collapsed OTHER 25" voice bar
    # - Right-click bar -> overlay menu with "Quote" + "Audio to Text"
    # - Poll 1 & 2: Page 0 rotating spinner (pixel signature changes -> 0 OCR!)
    # - Poll 3: Page 1 streaming partial text (1 line)
    # - Poll 4, 5, 6: Page 1 final 3-line transcript (height=86pt > 54pt -> triggers Copy!)
    # - Right-click transcript -> overlay menu with "Copy" + "Hide Text" -> sets clipboard full UTF-8!
    state = {"phase": "collapsed", "poll": 0, "menu": None}
    win_bounds = Rect(0.0, 0.0, 960.0, 720.0)
    menu_bounds = Rect(420.0, 220.0, 150.0, 120.0)

    def build_main_snap() -> WindowSnapshot:
        img, ma = _make_canvas(960, 720, light=False)
        bar_r, _ = _draw_voice_bar(img, ma, sender="OTHER", y=180, duration_sec=25)
        draw = ImageDraw.Draw(img)
        ph = state["phase"]
        if ph == "spinner_1":
            sub_r, _ = _draw_neutral_subbubble(
                img, parent_rect=bar_r, parent_sender="OTHER", width=52, height=36, spinner=True
            )
            draw.rectangle((int(sub_r.x) + 24, int(sub_r.y) + 10, int(sub_r.x) + 28, int(sub_r.y) + 14), fill=(240, 240, 245))
        elif ph == "spinner_2":
            sub_r, _ = _draw_neutral_subbubble(
                img, parent_rect=bar_r, parent_sender="OTHER", width=52, height=36, spinner=True
            )
            draw.rectangle((int(sub_r.x) + 24, int(sub_r.y) + 22, int(sub_r.x) + 28, int(sub_r.y) + 26), fill=(240, 240, 245))
        elif ph == "partial":
            sub_r, _ = _draw_neutral_subbubble(
                img, parent_rect=bar_r, parent_sender="OTHER", width=260, height=42
            )
            draw.rectangle((int(sub_r.x) + 12, int(sub_r.y) + 14, int(sub_r.x) + 190, int(sub_r.y) + 24), fill=(210, 210, 215))
        elif ph == "final":
            sub_r, _ = _draw_neutral_subbubble(
                img, parent_rect=bar_r, parent_sender="OTHER", width=290, height=86
            )
            for row_off in (14, 36, 58):
                draw.rectangle(
                    (int(sub_r.x) + 12, int(sub_r.y) + row_off, int(sub_r.x) + 250, int(sub_r.y) + row_off + 10),
                    fill=(210, 210, 215),
                )
        return WindowSnapshot(
            1,
            "WeChat",
            win_bounds,
            _FakeCGImage(1920, 1440),  # 2x Retina
            img,
        )

    def fake_capture(win: dict[str, Any]) -> WindowSnapshot:
        if win["window_id"] == 99:
            m_img = Image.new("RGB", (150, 120), (50, 50, 52))
            return WindowSnapshot(99, "", menu_bounds, _FakeCGImage(300, 240), m_img)
        if state["phase"] != "collapsed" and state["menu"] is None:
            state["poll"] += 1
            p = state["poll"]
            if p == 1:
                state["phase"] = "spinner_1"
            elif p == 2:
                state["phase"] = "spinner_2"
            elif p == 3:
                state["phase"] = "partial"
            else:
                state["phase"] = "final"
        return build_main_snap()

    def fake_overlays(_pid: int, **kw: Any) -> list[dict[str, Any]]:
        excl = kw.get("exclude_window_ids") or set()
        if state["menu"] is not None and 99 not in excl:
            return [{"window_id": 99, "bounds": menu_bounds}]
        return []

    def fake_right_click(sx: float, sy: float) -> None:
        right_clicks.append((sx, sy))
        # Upper bar y is 180..216; lower sub-bubble y is >= 221
        state["menu"] = "bar_menu" if sy < 219.0 else "transcribe_menu"

    def fake_left_click(sx: float, sy: float) -> None:
        left_clicks.append((sx, sy))
        if state["menu"] == "bar_menu":
            state["menu"] = None
            state["phase"] = "spinner_1"
        elif state["menu"] == "transcribe_menu":
            state["menu"] = None
            fake_pb.setString_forType_(
                "第一段流式语音内容，第二段补充实验细节，第三段完整收尾无软换行。",
                AppKit.NSPasteboardTypeString,
            )

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 99:
            if state["menu"] == "bar_menu":
                return [
                    OCRTextBox("c Quote", Rect(12.0, 12.0, 80.0, 18.0), 0.99),
                    OCRTextBox("図 Audio to Text", Rect(12.0, 44.0, 125.0, 18.0), 0.99),
                ]
            return [
                OCRTextBox("COpy", Rect(12.0, 12.0, 70.0, 18.0), 0.99),
                OCRTextBox("Hide Text", Rect(12.0, 44.0, 90.0, 18.0), 0.99),
            ]
        ocr_calls.append(region)
        if state["phase"] == "partial":
            return [OCRTextBox("第一段流式语音内容", Rect(374.0, 232.0, 160.0, 15.0), 0.96)]
        if state["phase"] == "final":
            return [
                OCRTextBox("第一段流式语音内容，", Rect(374.0, 232.0, 220.0, 15.0), 0.96),
                OCRTextBox("第二段补充实验细节，", Rect(374.0, 252.0, 220.0, 15.0), 0.96),
                OCRTextBox("第三段完整收尾无软换行。", Rect(374.0, 272.0, 210.0, 15.0), 0.96),
            ]
        return []

    monkeypatch.setattr(vtu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(vtu, "find_main_wechat_window", lambda _pid: {"window_id": 1, "bounds": win_bounds})
    monkeypatch.setattr(vtu, "capture_window", fake_capture)
    monkeypatch.setattr(vtu, "list_wechat_overlay_windows", fake_overlays)
    monkeypatch.setattr(vtu, "right_click_screen_point", fake_right_click)
    monkeypatch.setattr(vtu, "click_screen_point", fake_left_click)
    monkeypatch.setattr(vtu, "press_escape", lambda: state.__setitem__("menu", None))
    monkeypatch.setattr(vtu, "ocr_region", fake_ocr)

    init_snap = build_main_snap()
    _, ma = _make_canvas(960, 720, light=False)
    init_bubbles = detect_message_bubbles(init_snap.image_1x, ma)
    assert len(init_bubbles) == 1

    res = transcribe_voice_bubble(
        1,
        init_snap,
        ma,
        init_bubbles[0].rect,
        "OTHER",
        25,
        1,
        detect_bubbles_fn=detect_message_bubbles,
        estimate_bg_fn=fmu.estimate_canvas_background,
        detect_layout_fn=fmu.detect_main_window_layout,
        unwrap_lines_fn=fmu.unwrap_bubble_lines,
        pasteboard_factory=lambda: fake_pb,
    )

    assert res.transcribed is True
    assert res.authoritative is True
    assert res.viewport_mutated is True
    # Must NEVER stop at "partial" chunk — waited for 2 stationary ticks on "final",
    # and extracted single unwrapped UTF-8 string via lossless Copy!
    assert res.text == "第一段流式语音内容，第二段补充实验细节，第三段完整收尾无软换行。"
    # Only 1 local OCR call ran after stabilization (0 OCR during spinner_1, spinner_2, partial!)
    assert len(ocr_calls) == 1
    # Never left-clicked the voice bar (left clicks were strictly inside the overlay menu at x>=420, y>=220)
    assert all(lx >= 420.0 and ly >= 220.0 for lx, ly in left_clicks)
    # User clipboard restored losslessly!
    assert fake_pb.stringForType_(AppKit.NSPasteboardTypeString) == "IMPORTANT_USER_CLIPBOARD"


def test_duplicate_same_duration_voice_bars_reflow_and_single_screen_bottom_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Single screen (`scrolls == 0`) with TWO unexpanded OTHER 5" voice bars separated by a text message.
    # Expanding the lower 5" bar shifts layout and changes its text from '[Voice 5"]' to transcript;
    # the upper 5" bar must STILL be relocated and transcribed, and `finally` must scroll back to bottom!
    expanded_indices: set[int] = set()
    scroll_bottom_calls: list[int] = []
    win_bounds = Rect(0.0, 0.0, 960.0, 760.0)

    def render_snap() -> WindowSnapshot:
        img, ma = _make_canvas(960, 760, light=False)
        draw = ImageDraw.Draw(img)
        y_cursor = 90
        # Item 0: Upper OTHER 5" voice bar
        r0, _ = _draw_voice_bar(img, ma, sender="OTHER", y=y_cursor, duration_sec=5)
        y_cursor = int(r0.bottom) + 6
        if 0 in expanded_indices:
            s0, _ = _draw_neutral_subbubble(
                img, parent_rect=r0, parent_sender="OTHER", width=160, height=38
            )
            y_cursor = int(s0.bottom) + 22
        else:
            y_cursor += 18

        # Item 1: ME text reply
        av_x = int(ma.right) - 50
        draw.rectangle((av_x, y_cursor, av_x + 34, y_cursor + 34), fill=(110, 155, 125))
        draw.rectangle((760, y_cursor, 898, y_cursor + 36), fill=(62, 179, 96))
        y_cursor += 58

        # Item 2: Lower OTHER 5" voice bar
        r2, _ = _draw_voice_bar(img, ma, sender="OTHER", y=y_cursor, duration_sec=5)
        if 2 in expanded_indices:
            _draw_neutral_subbubble(
                img, parent_rect=r2, parent_sender="OTHER", width=170, height=38
            )
        return WindowSnapshot(1, "WeChat", win_bounds, _FakeCGImage(1920, 1520), img)

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        _, ma = _make_canvas(960, 760, light=False)
        boxes: list[OCRTextBox] = []
        y_cursor = 90
        boxes.append(OCRTextBox('5"', Rect(396.0, float(y_cursor + 11), 20.0, 14.0), 0.97))
        y_cursor += 36 + 6
        if 0 in expanded_indices:
            boxes.append(OCRTextBox("第一条五秒语音内容", Rect(378.0, float(y_cursor + 10), 130.0, 15.0), 0.98))
            y_cursor += 38 + 22
        else:
            y_cursor += 18
        boxes.append(OCRTextBox("中间文字消息", Rect(772.0, float(y_cursor + 10), 110.0, 15.0), 0.99))
        y_cursor += 58
        boxes.append(OCRTextBox('5"', Rect(396.0, float(y_cursor + 11), 20.0, 14.0), 0.97))
        if 2 in expanded_indices:
            boxes.append(OCRTextBox("第二条五秒语音内容", Rect(378.0, float(y_cursor + 41 + 10), 130.0, 15.0), 0.98))
        if region is not None:
            return [b for b in boxes if region.contains_point(*b.rect.center)]
        return boxes

    def fake_transcribe(
        pid: int,
        snapshot: WindowSnapshot,
        message_area: Rect,
        voice_bar_rect: Rect,
        sender: str,
        duration_sec: int | None,
        upward_sign: int,
        **_kw: Any,
    ) -> vtu.VoiceTranscriptionResult:
        _ = (pid, snapshot, sender, duration_sec, upward_sign)
        which = 0 if voice_bar_rect.y < 160.0 else 2
        expanded_indices.add(which)
        nxt = render_snap()
        txt = "第一条五秒语音内容" if which == 0 else "第二条五秒语音内容"
        return vtu.VoiceTranscriptionResult(
            transcribed=True,
            text=txt,
            error=None,
            authoritative=False,
            viewport_mutated=True,
            snapshot=nxt,
            message_area=message_area,
            voice_bar_rect=voice_bar_rect,
        )

    monkeypatch.setattr(wa, "_CACHED_UPWARD_SCROLL_SIGN", 1)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 20.0)
    monkeypatch.setattr(fmu, "activate_wechat", lambda: 1)
    monkeypatch.setattr(fmu, "ensure_main_window_frontmost", lambda *_a, **_kw: None)
    monkeypatch.setattr(fmu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        fmu,
        "find_main_wechat_window",
        lambda _pid: {"window_id": 1, "bounds": win_bounds},
    )
    monkeypatch.setattr(fmu, "capture_window", lambda _win: render_snap())
    monkeypatch.setattr(fmu, "post_scroll", lambda *_a, **_kw: None)
    monkeypatch.setattr(fmu, "ocr_region", fake_ocr)
    monkeypatch.setattr(fmu, "transcribe_voice_bubble", fake_transcribe)

    orig_scroll_bottom = fmu._scroll_down_until_bottom

    def tracked_scroll_bottom(pid: int, snap: WindowSnapshot, ma: Rect, sign: int, max_rounds: int = 18):
        scroll_bottom_calls.append(max_rounds)
        return orig_scroll_bottom(pid, snap, ma, sign, max_rounds=1)

    monkeypatch.setattr(fmu, "_scroll_down_until_bottom", tracked_scroll_bottom)

    # First verify transcribe_voice=False does 0 expansions:
    page_off = fmu.fetch_messages_page(
        limit=3, offset=0, max_scrolls=0, expand_forwarded=False, transcribe_voice=False
    )
    assert expanded_indices == set()
    assert [m["text"] for m in page_off["messages"]] == [
        '[Voice 5"]',
        "中间文字消息",
        '[Voice 5"]',
    ]

    # Now verify transcribe_voice=True transcribes BOTH duplicate 5" bars and restores bottom!
    scroll_bottom_calls.clear()
    page_on = fmu.fetch_messages_page(
        limit=3, offset=0, max_scrolls=0, expand_forwarded=False, transcribe_voice=True
    )
    assert expanded_indices == {0, 2}
    assert [m["text"] for m in page_on["messages"]] == [
        "第一条五秒语音内容",
        "中间文字消息",
        "第二条五秒语音内容",
    ]
    # initial scroll_to_bottom (1) + finally restore after viewport_mutated on scrolls==0 (2)!
    assert len(scroll_bottom_calls) == 2


def test_quote_reply_and_media_download_interoperate_with_expanded_voice_bubbles() -> None:
    img, ma = _make_canvas(960, 640, light=False)
    # Expanded ME voice message ("好") + expanded OTHER voice message + genuine PNG image bubble
    r_me_bar, b_me = _draw_voice_bar(img, ma, sender="ME", y=90, duration_sec=2)
    r_me_sub, b_me_sub = _draw_neutral_subbubble(
        img, parent_rect=r_me_bar, parent_sender="ME", width=52, height=36, lines=["好"]
    )

    r_oth_bar, b_oth = _draw_voice_bar(img, ma, sender="OTHER", y=210, duration_sec=18)
    r_oth_sub, b_oth_sub = _draw_neutral_subbubble(
        img,
        parent_rect=r_oth_bar,
        parent_sender="OTHER",
        width=240,
        height=74,
        lines=["明天下午三点开会", "记得带上实验记录本"],
    )

    # Genuine colorful photo bubble at y=360..480
    draw = ImageDraw.Draw(img)
    draw.rectangle((316, 360, 350, 394), fill=(90, 140, 200))
    for py in range(360, 480):
        draw.line((364, py, 544, py), fill=(40 + (py % 90), 110, 200 - (py % 70)))

    ocr_all = b_me + b_me_sub + b_oth + b_oth_sub
    bubbles = detect_message_bubbles(img, ma)
    located = fuse_bubbles_and_ocr_located(bubbles, ocr_all, ma, image_1x=img)
    assert len(located) == 2

    # 1. Short 1-char voice transcript "好" matches quote_message="好" AND '[Voice 2"]'!
    assert reply_mod.score_quote_candidate(located[0], "好") == 3
    assert reply_mod.score_quote_candidate(located[0], '[Voice 2"]') == 3
    assert reply_mod.score_quote_candidate(located[1], "下午三点开会") == 3
    assert reply_mod.score_quote_candidate(located[1], '[Voice 18"]') == 3

    # 2. Right-click point for quoting MUST land inside `voice_bar_rect` (avoiding `transcript_rect`
    #    and avoiding the 6pt outer beak corner)!
    me_pt = reply_mod.compute_safe_bubble_right_click_point(located[0], ma)
    assert r_me_bar.x + 8.0 <= me_pt[0] <= r_me_bar.right - 12.0
    assert r_me_bar.y + 4.0 <= me_pt[1] <= r_me_bar.bottom - 4.0
    assert not r_me_sub.contains_point(*me_pt)

    oth_pt = compute_safe_voice_bar_point(r_oth_bar, "OTHER", ma)
    assert r_oth_bar.x + 12.0 <= oth_pt[0] <= r_oth_bar.right - 8.0
    assert r_oth_bar.y + 4.0 <= oth_pt[1] <= r_oth_bar.bottom - 4.0
    assert not r_oth_sub.contains_point(*oth_pt)

    # 3. `download_chat_media` ignores BOTH voice bars AND the neutral ME/OTHER transcript
    #    sub-bubbles, returning ONLY the genuine photo bubble!
    snap = WindowSnapshot(
        1,
        "WeChat",
        Rect(0.0, 0.0, 960.0, 640.0),
        _FakeCGImage(1920, 1280),
        img,
    )
    media_cands = dl_mod.locate_visible_media_candidates(
        snap,
        ma,
        ocr_fn=lambda _s, _r: ocr_all,
    )
    assert len(media_cands) == 1
    assert media_cands[0].inferred_type == "image"
    assert abs(media_cands[0].bubble_rect.y - 360.0) <= 2.0


def test_top_clipped_parent_with_avatar_orphan_drop_quote_scroll_and_same_width_media_exclusion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Top-clipped parent voice bar WITH realistic clipped avatar (12px OTHER & 24px ME)
    for case in ("other_12px", "me_24px"):
        img, ma = _make_canvas(960, 520, light=False)
        draw = ImageDraw.Draw(img)
        ocr: list[OCRTextBox] = []
        if case == "other_12px":
            # 12px clipped OTHER voice bar + 12px clipped left avatar at y=53..64
            draw.rectangle((316, 53, 350, 64), fill=(88, 138, 198))
            draw.rectangle((364, 53, 490, 64), fill=(47, 47, 48))
            draw.rectangle((370, 70, 560, 112), fill=(46, 46, 48))
            ocr.append(OCRTextBox("孤立顶裁转写片段", Rect(380.0, 82.0, 150.0, 15.0), 0.96))
        else:
            # 24px clipped ME voice bar (`22 <= h < 26` enters `bubbles[0]`) + 24px clipped right avatar
            draw.rectangle((910, 53, 944, 76), fill=(110, 155, 125))
            draw.rectangle((760, 53, 898, 76), fill=(62, 179, 96))
            draw.rectangle((702, 82, 892, 124), fill=(46, 46, 48))
            ocr.append(OCRTextBox("孤立自己语音转写片段", Rect(714.0, 94.0, 160.0, 15.0), 0.96))

        # Normal intact message below
        draw.rectangle((316, 190, 350, 224), fill=(88, 138, 198))
        draw.rectangle((364, 190, 540, 226), fill=(47, 47, 48))
        ocr.append(OCRTextBox("下方完整普通消息", Rect(376.0, 200.0, 140.0, 15.0), 0.99))

        bubbles = detect_message_bubbles(img, ma)
        kept = fuse_bubbles_and_ocr(
            bubbles, ocr, ma, drop_top_clipped=True, image_1x=img
        )
        assert [m.text for m in kept] == ["下方完整普通消息"], f"leaked on {case}"

        snap = WindowSnapshot(1, "WeChat", Rect(0.0, 0.0, 960.0, 520.0), None, img)
        assert (
            dl_mod.locate_visible_media_candidates(snap, ma, ocr_fn=lambda _s, _r: ocr)
            == []
        ), f"media leaked on {case}"

    # 2. Same-width voice bar + neutral transcript sub-bubble mentioning "report.pdf" must NOT
    #    be merged by `_merge_split_screenshot_bubbles` into a fake image media candidate!
    n_img, n_ma = _make_canvas(580, 520, light=False)
    bar_r, b_bar = _draw_voice_bar(n_img, n_ma, sender="OTHER", y=100, duration_sec=60)
    nd = ImageDraw.Draw(n_img)
    # Draw sub-bubble with identical left & right x as `bar_r` (`abs(dx) == 0 <= 4pt`)!
    nd.rectangle(
        (int(bar_r.x), int(bar_r.bottom) + 5, int(bar_r.right) - 1, int(bar_r.bottom) + 59),
        fill=(46, 46, 48),
    )
    b_sub = [
        OCRTextBox(
            "刚把 report.pdf 发到群里了",
            Rect(bar_r.x + 8.0, bar_r.bottom + 18.0, bar_r.width - 16.0, 15.0),
            0.97,
        )
    ]
    n_snap = WindowSnapshot(1, "WeChat", Rect(0.0, 0.0, 580.0, 520.0), None, n_img)
    cands_pdf = dl_mod.locate_visible_media_candidates(
        n_snap,
        n_ma,
        query="report.pdf",
        ocr_fn=lambda _s, _r: b_bar + b_sub,
    )
    assert cands_pdf == []

    # 3. `reply_to_messages_by_chat._find_quote_target_in_history` must scroll up past a
    #    12px-top-clipped voice bar's orphan `B_bot` and lock onto the revealed `voice_bar_rect`!
    q_state = {"scrolled": False}

    def build_quote_frame(scrolled: bool) -> tuple[WindowSnapshot, Rect, list[OCRTextBox]]:
        q_img, q_ma = _make_canvas(960, 520, light=False)
        qd = ImageDraw.Draw(q_img)
        q_ocr: list[OCRTextBox] = []
        if not scrolled:
            qd.rectangle((316, 53, 350, 64), fill=(88, 138, 198))
            qd.rectangle((364, 53, 490, 64), fill=(47, 47, 48))
            qd.rectangle((370, 70, 560, 112), fill=(46, 46, 48))
            q_ocr.append(
                OCRTextBox("需要引用的语音转写目标", Rect(380.0, 82.0, 165.0, 15.0), 0.98)
            )
        else:
            vr, vb = _draw_voice_bar(q_img, q_ma, sender="OTHER", y=110, duration_sec=12)
            q_ocr.extend(vb)
            _, vs = _draw_neutral_subbubble(
                q_img,
                parent_rect=vr,
                parent_sender="OTHER",
                width=190,
                height=42,
                lines=["需要引用的语音转写目标"],
            )
            q_ocr.extend(vs)
        qd.rectangle((316, 260, 350, 294), fill=(88, 138, 198))
        qd.rectangle((364, 260, 520, 296), fill=(47, 47, 48))
        q_ocr.append(OCRTextBox("底部参考消息", Rect(376.0, 270.0, 110.0, 15.0), 0.99))
        return (
            WindowSnapshot(1, "WeChat", Rect(0.0, 0.0, 960.0, 520.0), None, q_img),
            q_ma,
            q_ocr,
        )

    snap0, ma0, _ = build_quote_frame(False)
    monkeypatch.setattr(wa, "_CACHED_PX_PER_LINE", 20.0)
    monkeypatch.setattr(reply_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        reply_mod, "post_scroll", lambda *_a, **_kw: q_state.__setitem__("scrolled", True)
    )
    monkeypatch.setattr(
        reply_mod, "find_main_wechat_window", lambda _pid: {"window_id": 1}
    )
    monkeypatch.setattr(
        reply_mod,
        "capture_window",
        lambda _w: build_quote_frame(q_state["scrolled"])[0],
    )
    monkeypatch.setattr(
        reply_mod,
        "ocr_region",
        lambda _s, _r=None: build_quote_frame(q_state["scrolled"])[2],
    )

    sess = reply_mod._QuoteSessionState(
        snapshot=snap0,
        message_area=ma0,
        pre_composer_sig=b"sig",
    )
    hit = reply_mod._find_quote_target_in_history(
        1, 1, "需要引用的语音转写目标", "需要引用的语音转写目标", None, 1, sess
    )
    assert q_state["scrolled"] is True
    assert hit.is_voice is True
    assert hit.voice_bar_rect is not None


def test_vision_speaker_arc_glued_tokens_unread_dot_pill_seam_and_large_font_path_b() -> None:
    img, ma = _make_canvas(960, 820, light=True)
    draw = ImageDraw.Draw(img)
    ocr: list[OCRTextBox] = []

    # 1. Narrow 28pt Path A2 glued speaker+duration token ('•）1"', '+) 1"', '勺）1"')
    r1, _ = _draw_voice_bar(img, ma, sender="OTHER", y=70, duration_sec=1, light=True, ocr_text=None)
    ocr.append(OCRTextBox('勺）1"', Rect(r1.x + 11.0, r1.y + 10.0, 28.0, 14.0), 0.88))

    # 2. Separate low-confidence speaker-zone box ('台）') + clean duration box ('5“' with left curly quote!)
    r2, _ = _draw_voice_bar(img, ma, sender="ME", y=135, duration_sec=5, light=True, ocr_text=None)
    ocr.append(OCRTextBox('5“', Rect(r2.right - 54.0, r2.y + 10.0, 18.0, 14.0), 0.98))
    ocr.append(OCRTextBox("台）", Rect(r2.right - 26.0, r2.y + 10.0, 14.0, 14.0), 0.31))

    # 3. ME right-glued speaker arc token ('60" (C-')
    r3, _ = _draw_voice_bar(img, ma, sender="ME", y=200, duration_sec=60, light=True, ocr_text=None)
    ocr.append(OCRTextBox('60" (C-', Rect(r3.right - 58.0, r3.y + 10.0, 46.0, 14.0), 0.85))

    # 4. Horizontally bridged OTHER voice bar + red unread dot ('●') + OCR-missed inline convert pill!
    r4, b4 = _draw_voice_bar(img, ma, sender="OTHER", y=270, duration_sec=12, light=True)
    ocr.extend(b4)
    # 5px canvas gap -> 8px red dot (bridged across <8px gap!) -> 5px canvas gap -> 48px pill (no OCR!)
    dot_x = int(r4.right) + 5
    draw.ellipse((dot_x, int(r4.y) + 14, dot_x + 7, int(r4.y) + 21), fill=(242, 72, 68))
    ocr.append(OCRTextBox("●", Rect(float(dot_x), r4.y + 13.0, 8.0, 9.0), 0.70))
    pill_x = dot_x + 8 + 5
    draw.rectangle((pill_x, int(r4.y) + 4, pill_x + 48, int(r4.bottom) - 5), fill=(238, 238, 240))

    # 5. 1.4x large-font Path B textless voice bar (`height = 52pt` > old 50pt cap!)
    r5, _ = _draw_voice_bar(
        img, ma, sender="ME", y=350, duration_sec=10, light=True, scale=1.45, ocr_text=None
    )
    # Ensure height is 52pt
    draw.rectangle((int(r5.x), 350, int(r5.right) - 1, 350 + 51), fill=(149, 236, 105))
    cy5 = 350 + 26
    draw.rectangle((int(r5.right) - 16, cy5 - 2, int(r5.right) - 14, cy5 + 2), fill=(24, 58, 28))
    draw.line((int(r5.right) - 21, cy5 - 6, int(r5.right) - 21, cy5 + 6), fill=(24, 58, 28), width=2)

    bubbles = detect_message_bubbles(img, ma)
    msgs = fuse_bubbles_and_ocr(bubbles, ocr, ma, image_1x=img)
    assert [(m.sender, m.is_voice, m.voice_duration_sec) for m in msgs] == [
        ("OTHER", True, 1),
        ("ME", True, 5),
        ("ME", True, 60),
        ("OTHER", True, 12),
        ("ME", True, None),
    ]


def test_clamped_bottom_scroll_dense_6line_subbubble_delayed_overlay_and_dp_orphan_upgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. DP `j == 0` & `i0 == j0 == 1` branches: BOTH short same-sender suffix orphan (1 follow-up)
    #    AND noisy non-suffix top-clipped orphan (2 follow-ups -> `i0 == j0 == 1`) upgrade cleanly!
    acc_short_orphan = [
        ChatMessage(sender="OTHER", text="最后一句。"),
        ChatMessage(sender="ME", text="收到马上办"),
    ]
    old_full_voice = [
        ChatMessage(
            sender="OTHER",
            text="前面铺垫很多内容，最后一句。",
            is_voice=True,
            voice_duration_sec=60,
            voice_transcribed=True,
        ),
        ChatMessage(sender="ME", text="收到马上办"),
    ]
    merged_v3_short, _, _ = merge_older_messages_with_alignment(
        old_full_voice, acc_short_orphan
    )
    assert len(merged_v3_short) == 2
    assert merged_v3_short[0].is_voice is True
    assert merged_v3_short[0].voice_transcribed is True
    assert merged_v3_short[0].text == "前面铺垫很多内容，最后一句。"

    acc_noisy_orphan = [
        ChatMessage(sender="OTHER", text="最石一旬"),
        ChatMessage(sender="ME", text="收到马上办，我现在去处理"),
        ChatMessage(sender="OTHER", text="好的辛苦了"),
    ]
    old_full_voice_2 = [
        ChatMessage(
            sender="OTHER",
            text="前面铺垫很多内容，最后一句。",
            is_voice=True,
            voice_duration_sec=60,
            voice_transcribed=True,
        ),
        ChatMessage(sender="ME", text="收到马上办，我现在去处理"),
        ChatMessage(sender="OTHER", text="好的辛苦了"),
    ]
    merged_eq, added_eq, _ = merge_older_messages_with_alignment(
        old_full_voice_2, acc_noisy_orphan
    )
    assert added_eq is True
    assert len(merged_eq) == 3
    assert merged_eq[0].is_voice is True
    assert merged_eq[0].voice_transcribed is True
    assert merged_eq[0].text == "前面铺垫很多内容，最后一句。"

    # 2. Clamped bottom pre-scroll (`-45px` actual vs `-106px` requested) on two adjacent OTHER 5" bars
    #    + delayed overlay menu on poll 2 while chat canvas contains `"收藏"` & `"复制"`
    #    + dense 6-line `bh=126` sub-bubble where `step_y=9` hits every 18px glyph stroke line!
    state = {"shift": 0, "expanded": False, "menu_polls": 0, "menu_open": False}
    right_click_ys: list[float] = []
    win_bounds = Rect(0.0, 0.0, 960.0, 720.0)  # ma.y=52, ma.bottom=580
    menu_bounds = Rect(410.0, 440.0, 150.0, 110.0)

    def render_main() -> WindowSnapshot:
        img, ma = _make_canvas(960, 720, light=False)
        draw = ImageDraw.Draw(img)
        sy = state["shift"]  # 0 initially, -45 after clamped bottom scroll
        # Textured anchor message + two adjacent OTHER 5" voice bars: Bar A (460) and Bar B (520)
        draw.rectangle((316, 260 + sy, 350, 294 + sy), fill=(88, 138, 198))
        draw.rectangle((364, 260 + sy, 580, 310 + sy), fill=(47, 47, 48))
        _draw_voice_bar(img, ma, sender="OTHER", y=460 + sy, duration_sec=5)
        bar_b, _ = _draw_voice_bar(img, ma, sender="OTHER", y=520 + sy, duration_sec=5)
        if state["expanded"]:
            # Shift up further so 126px 6-line sub-bubble fits inside viewport
            img2, ma2 = _make_canvas(960, 720, light=False)
            d2 = ImageDraw.Draw(img2)
            _draw_voice_bar(img2, ma2, sender="OTHER", y=310, duration_sec=5)
            bar_b2, _ = _draw_voice_bar(img2, ma2, sender="OTHER", y=370, duration_sec=5)
            sub_r, _ = _draw_neutral_subbubble(
                img2,
                parent_rect=bar_b2,
                parent_sender="OTHER",
                width=260,
                height=126,
            )
            # Paint bright glyph strokes on every `by0 + 3 + k * 9` row (`step_y = 126 // 14 = 9`)
            # leaving the 4px outer padding ring intact!
            for ry in range(int(sub_r.y) + 12, int(sub_r.bottom) - 10, 9):
                d2.rectangle(
                    (int(sub_r.x) + 12, ry - 1, int(sub_r.right) - 12, ry + 2),
                    fill=(225, 225, 230),
                )
            return WindowSnapshot(1, "WeChat", win_bounds, _FakeCGImage(1920, 1440), img2)
        return WindowSnapshot(1, "WeChat", win_bounds, _FakeCGImage(1920, 1440), img)

    def fake_overlays(_pid: int, **kw: Any) -> list[dict[str, Any]]:
        excl = kw.get("exclude_window_ids") or set()
        if not state["menu_open"] or 88 in excl:
            return []
        state["menu_polls"] += 1
        # Simulate slow overlay appearing on the 2nd poll (+100ms)
        if state["menu_polls"] < 2:
            return []
        return [{"window_id": 88, "bounds": menu_bounds}]

    def fake_rc(sx: float, sy: float) -> None:
        _ = sx
        right_click_ys.append(sy)
        state["menu_open"] = True
        state["menu_polls"] = 0

    left_click_pts: list[tuple[float, float]] = []

    def fake_lc(sx: float, sy: float) -> None:
        left_click_pts.append((sx, sy))
        state["menu_open"] = False
        state["expanded"] = True

    def fake_ocr(snap: WindowSnapshot, region: Rect | None = None) -> list[OCRTextBox]:
        if snap.window_id == 88:
            if not state["expanded"]:
                return [
                    OCRTextBox("Quote", Rect(10.0, 10.0, 70.0, 16.0), 0.99),
                    OCRTextBox("図 Audio to Text", Rect(10.0, 38.0, 120.0, 16.0), 0.99),
                ]
            return [
                OCRTextBox("Copy", Rect(10.0, 10.0, 60.0, 16.0), 0.99),
                OCRTextBox("Hide Text", Rect(10.0, 38.0, 80.0, 16.0), 0.99),
            ]
        # Main-window crop during poll 1 contains chat words "收藏" and "复制" — must NOT hijack!
        if state["menu_open"]:
            return [
                OCRTextBox("收藏", Rect(390.0, 300.0, 40.0, 15.0), 0.98),
                OCRTextBox("复制", Rect(390.0, 320.0, 40.0, 15.0), 0.98),
            ]
        _ = region
        return [
            OCRTextBox("六行密集排布的语音转写第一行", Rect(380.0, 425.0, 220.0, 15.0), 0.97),
            OCRTextBox("六行密集排布的语音转写第六行", Rect(380.0, 510.0, 220.0, 15.0), 0.97),
        ]

    fake_pb = _FakePasteboard("KEEP_ME")
    monkeypatch.setattr(vtu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        vtu, "find_main_wechat_window", lambda _pid: {"window_id": 1, "bounds": win_bounds}
    )
    monkeypatch.setattr(
        vtu,
        "capture_window",
        lambda w: (
            WindowSnapshot(
                88, "", menu_bounds, _FakeCGImage(300, 220), Image.new("RGB", (150, 110), (50, 50, 52))
            )
            if w["window_id"] == 88
            else render_main()
        ),
    )
    monkeypatch.setattr(vtu, "list_wechat_overlay_windows", fake_overlays)
    monkeypatch.setattr(vtu, "right_click_screen_point", fake_rc)
    monkeypatch.setattr(
        vtu,
        "click_screen_point",
        lambda sx, sy: (
            fake_pb.setString_forType_("六行完整无损复制正文", AppKit.NSPasteboardTypeString)
            if state["expanded"]
            else None,
            fake_lc(sx, sy),
        ),
    )
    monkeypatch.setattr(vtu, "press_escape", lambda: state.__setitem__("menu_open", False))
    monkeypatch.setattr(vtu, "ocr_region", fake_ocr)
    # Clamped bottom scroll moves only -45px (Bar A -> 415..451, Bar B -> 475..511)!
    monkeypatch.setattr(
        vtu, "post_scroll", lambda *_a, **_kw: state.__setitem__("shift", -45)
    )

    snap_init = render_main()
    _, ma_init = _make_canvas(960, 720, light=False)
    b_init = detect_message_bubbles(snap_init.image_1x, ma_init)
    bar_b_rect = b_init[-1].rect  # y=520..556 (Bar B!)

    res = transcribe_voice_bubble(
        1,
        snap_init,
        ma_init,
        bar_b_rect,
        "OTHER",
        5,
        1,
        detect_bubbles_fn=detect_message_bubbles,
        estimate_bg_fn=fmu.estimate_canvas_background,
        detect_layout_fn=fmu.detect_main_window_layout,
        unwrap_lines_fn=fmu.unwrap_bubble_lines,
        pasteboard_factory=lambda: fake_pb,
    )

    assert res.transcribed is True
    assert res.text == "六行完整无损复制正文"
    # First right-click MUST hit shifted Bar B (y=475..511 -> ~493), NEVER Bar A (y=415..451)!
    assert 475.0 <= right_click_ys[0] <= 511.0
    # Every left-click MUST land inside the delayed overlay `menu_bounds`, NEVER on main-window chat words!
    assert len(left_click_pts) == 2
    assert all(menu_bounds.contains_point(sx, sy) for sx, sy in left_click_pts)
    assert fake_pb.stringForType_(AppKit.NSPasteboardTypeString) == "KEEP_ME"


def test_trimmed_relocation_zero_false_positive_short_quotes_media_sender_leak_and_30pt_remnant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Ordinary short text bubbles ending/starting with `N"` (1-box and 2-box high-confidence)
    #    must NEVER be misclassified as voice bars!
    t_img, t_ma = _make_canvas(960, 880, light=True)
    td = ImageDraw.Draw(t_img)
    t_ocr: list[OCRTextBox] = []
    short_samples = [
        ("OTHER", 'No. 1"', None),
        ("OTHER", 'Mac 2"', None),
        ("OTHER", '买 1"', None),
        ("OTHER", "(1) 2", None),
        ("OTHER", "选项A) 1", None),
        ("OTHER", "OK", '2"'),
        ("ME", '1" ok', None),
        ("ME", '2" 吧', None),
        ("ME", "2 (ok)", None),
        ("ME", '1" (ok)', None),
        ("ME", '2"', "OK"),
    ]
    for idx, (snd, tok1, tok2) in enumerate(short_samples):
        by = 66 + idx * 46
        if snd == "OTHER":
            td.rectangle((316, by, 350, by + 34), fill=(88, 138, 198))
            td.rectangle((364, by, 452, by + 36), fill=(238, 238, 240))
            if tok2 is None:
                t_ocr.append(OCRTextBox(tok1, Rect(374.0, float(by + 11), 62.0, 14.0), 0.98))
            else:
                t_ocr.append(OCRTextBox(tok1, Rect(374.0, float(by + 11), 18.0, 14.0), 0.98))
                t_ocr.append(OCRTextBox(tok2, Rect(398.0, float(by + 11), 20.0, 14.0), 0.98))
        else:
            td.rectangle((910, by, 944, by + 34), fill=(110, 155, 125))
            td.rectangle((810, by, 898, by + 36), fill=(149, 236, 105))
            if tok2 is None:
                t_ocr.append(OCRTextBox(tok1, Rect(824.0, float(by + 11), 62.0, 14.0), 0.98))
            else:
                t_ocr.append(OCRTextBox(tok1, Rect(840.0, float(by + 11), 20.0, 14.0), 0.98))
                t_ocr.append(OCRTextBox(tok2, Rect(866.0, float(by + 11), 18.0, 14.0), 0.98))

    t_bubbles = detect_message_bubbles(t_img, t_ma)
    t_msgs = fuse_bubbles_and_ocr(t_bubbles, t_ocr, t_ma, image_1x=t_img)
    assert len(t_msgs) == len(short_samples)
    assert all(not m.is_voice for m in t_msgs)

    # 2. `download_chat_media`:
    #    (a) 1.4x `28pt` top-clipped ME voice bar (`y=53..80`) + neutral ME sub-bubble (`y=86..134`) excluded;
    #    (b) Stripped OTHER voice transcript `"请看下面这张图"` must NOT leak into `bare_lines` as
    #        fake `sender_name` of the dark-avatar OTHER image bubble below it!
    m_img, m_ma = _make_canvas(960, 680, light=False)
    md = ImageDraw.Draw(m_img)
    m_ocr: list[OCRTextBox] = []
    # (a) 35pt top-clipped ME voice bar (`y=53..87`) + 7pt gap + neutral ME sub-bubble (`y=95..143`, `ma.y + 43`!)
    md.rectangle((910, 53, 944, 87), fill=(110, 155, 125))
    md.rectangle((740, 53, 898, 87), fill=(62, 179, 96))
    md.rectangle((690, 95, 892, 143), fill=(46, 46, 48))
    m_ocr.append(OCRTextBox("大字号顶裁残条下的子气泡", Rect(702.0, 111.0, 175.0, 15.0), 0.97))

    # (b) 1:1 OTHER voice bar + transcript `"请看下面这张图"` followed 10pt below by dark-avatar photo
    vr_m, vb_m = _draw_voice_bar(m_img, m_ma, sender="OTHER", y=170, duration_sec=8)
    m_ocr.extend(vb_m)
    sr_m, sb_m = _draw_neutral_subbubble(
        m_img,
        parent_rect=vr_m,
        parent_sender="OTHER",
        width=180,
        height=40,
        lines=["请看下面这张图"],
    )
    m_ocr.extend(sb_m)
    photo_y = int(sr_m.bottom) + 10
    md.rectangle((316, photo_y, 350, photo_y + 34), fill=(32, 32, 33))  # dark-on-dark 1:1 avatar
    for py in range(photo_y, photo_y + 110):
        md.line((364, py, 540, py), fill=(50 + (py % 80), 120, 195 - (py % 60)))

    m_snap = WindowSnapshot(1, "WeChat", Rect(0.0, 0.0, 960.0, 680.0), None, m_img)
    m_cands = dl_mod.locate_visible_media_candidates(
        m_snap, m_ma, ocr_fn=lambda _s, _r: m_ocr
    )
    assert len(m_cands) == 1
    assert m_cands[0].inferred_type == "image"
    assert m_cands[0].sender_name is None

    # 3. Stationary `0px` bottom headroom scroll (where Page 0 spinner changes `post_sig != pre_sig`
    #    while `measured_dy == 0`) + bridged unread red dot + inline convert pill on Bar B (`y=490`)
    #    below Bar A (`y=430`): must stay locked onto Bar B (`y=490`) and NEVER jump to Bar A!
    s_state = {"spinner_tick": 0, "done": False}
    win_b = Rect(0.0, 0.0, 960.0, 720.0)

    def render_stationary_bottom() -> WindowSnapshot:
        s_img, s_ma = _make_canvas(960, 720, light=False)
        sd = ImageDraw.Draw(s_img)
        # Bar A (read 5" at y=430)
        _draw_voice_bar(s_img, s_ma, sender="OTHER", y=430, duration_sec=5)
        # Bar B (unread 5" + bridged red dot + inline pill at y=490; 580 - 526 = 54 < headroom 130!)
        rb, _ = _draw_voice_bar(s_img, s_ma, sender="OTHER", y=490, duration_sec=5)
        dx = int(rb.right) + 4
        sd.ellipse((dx, 504, dx + 7, 511), fill=(240, 70, 68))
        px_pill = dx + 12
        sd.rectangle((px_pill, 495, px_pill + 48, 521), fill=(47, 47, 48))

        s_state["spinner_tick"] += 1
        if not s_state["done"] and s_state["spinner_tick"] < 3:
            sub_b, _ = _draw_neutral_subbubble(
                s_img, parent_rect=rb, parent_sender="OTHER", width=52, height=34, spinner=True
            )
            off = 8 if (s_state["spinner_tick"] % 2 == 0) else 20
            sd.rectangle(
                (int(sub_b.x) + off, int(sub_b.y) + 12, int(sub_b.x) + off + 6, int(sub_b.y) + 18),
                fill=(245, 245, 250),
            )
        else:
            s_state["done"] = True
            _draw_neutral_subbubble(
                s_img, parent_rect=rb, parent_sender="OTHER", width=165, height=36
            )
        return WindowSnapshot(1, "WeChat", win_b, _FakeCGImage(1920, 1440), s_img)

    monkeypatch.setattr(vtu.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        vtu, "find_main_wechat_window", lambda _pid: {"window_id": 1, "bounds": win_b}
    )
    monkeypatch.setattr(vtu, "capture_window", lambda _w: render_stationary_bottom())
    monkeypatch.setattr(vtu, "post_scroll", lambda *_a, **_kw: None)  # 0px clamped bottom!
    monkeypatch.setattr(
        vtu,
        "ocr_region",
        lambda _snap, _reg=None: [
            OCRTextBox("触底静止带胶囊语音成功转写", Rect(376.0, 538.0, 145.0, 14.0), 0.96)
        ],
    )

    init_s = render_stationary_bottom()
    _, init_ma = _make_canvas(960, 720, light=False)
    # Pass trimmed Bar B rect (width=111, y=490) in `initial_state="loading"`
    trimmed_bar_b = Rect(362.0, 490.0, 111.0, 36.0)
    res_s = transcribe_voice_bubble(
        1,
        init_s,
        init_ma,
        trimmed_bar_b,
        "OTHER",
        5,
        1,
        initial_state="loading",
        detect_bubbles_fn=detect_message_bubbles,
        estimate_bg_fn=fmu.estimate_canvas_background,
        detect_layout_fn=fmu.detect_main_window_layout,
        unwrap_lines_fn=fmu.unwrap_bubble_lines,
    )
    assert res_s.transcribed is True
    assert res_s.text == "触底静止带胶囊语音成功转写"
    assert res_s.voice_bar_rect is not None
    assert abs(res_s.voice_bar_rect.y - 490.0) <= 2.0


