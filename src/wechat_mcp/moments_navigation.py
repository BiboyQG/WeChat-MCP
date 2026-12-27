from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import time
from typing import Any, Literal

from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementPerformAction,
    kAXCloseButtonAttribute,
    kAXPositionAttribute,
    kAXPressAction,
    kAXSizeAttribute,
    kAXTitleAttribute,
    kAXWindowsAttribute,
)
from PIL import Image
import Quartz

from .edit_chat_info_utils import ChatInfoEditError
from .get_chat_info_utils import (
    BUILTIN_NO_DRAWER_CHAT_NAMES,
    _capture_open_drawer,
    _close_drawer_and_overlays,
    _drawer_has_contact_member_slot,
    _open_contact_profile_card_readonly,
    _snapshot_overlay_ids,
    classify_drawer_chat_type,
    detect_chat_header_more_button,
    extract_chat_title_and_count_from_header,
    locate_chat_header_more_button,
    parse_contact_profile_card,
)
from .logging_config import logger
from .operation_monitor import uninterruptible_cleanup
from .moments_vision import (
    MomentsError,
    MomentsScope,
    ParsedMomentPost,
    _detect_cover_banner,
    locate_details_header_and_back,
    locate_pinned_list_header_and_back,
    moment_matches_filter,
    parse_album_frame,
)
from .publish_moment_utils import (
    MOMENTS_WINDOW_TITLES,
    _detect_nav_rail_icon_slots,
    _discover_sidebar_span,
    _is_discover_header_text,
    _is_discover_row_selected,
    _is_moments_row_text,
    _trigger_window_moments_menu,
    is_moments_composer_boxes,
)
from .wechat_accessibility import (
    KEY_1,
    KEY_4,
    KEY_W,
    activate_wechat,
    ax_get,
    axvalue_to_point,
    axvalue_to_size,
    click_screen_point,
    compute_scroll_lines,
    get_upward_scroll_sign,
    invalidate_main_window_cache,
    is_same_chat_name,
    open_chat_for_contact,
    poll_until,
    post_scroll,
    press_escape,
    send_key_with_modifiers,
)
from .wechat_errors import find_wechat_operation_error
from .wechat_input import (
    ensure_slps_key_window,
    is_live_wechat_pid,
    is_routed_backend_available,
    passive_click_context,
    require_foreground_session,
    target_window_context,
)
from .wechat_vision import (
    MAIN_WINDOW_TITLES,
    OCRTextBox,
    Rect,
    WindowSnapshot,
    _region_rgb_extrema,
    capture_window,
    compute_region_signature,
    crop_window_snapshot,
    detect_main_window_layout,
    find_main_wechat_window,
    find_wechat_window_by_id,
    is_aux_preview_window_title,
    is_chat_history_window_title,
    list_all_wechat_cgwindows,
    list_wechat_overlay_windows,
    list_wechat_windows,
    ocr_region,
    ocr_region_banded,
    signatures_match,
)

AlbumWindowMode = Literal[
    "none",
    "new_window",
    "reused_tab",
    "in_place_moments",
    "docked_panel",
]

_MOMENTS_PROFILE_ROW_LABELS = frozenset({"moments", "朋友圈", "album", "相册", "相冊"})
_CONTACT_PROFILE_FIELD_MARKERS = (
    "weixin id",
    "wechat id",
    "微信号",
    "微信號",
    "region",
    "地区",
    "地區",
    "remark",
    "备注",
    "備註",
    "source",
    "来源",
    "來源",
)
_CONTACTS_SKIP_ROWS = frozenset(
    {
        "manage contacts",
        "new friends",
        "saved groups",
        "official accounts",
        "wecom contacts",
        "contacts",
        "starred",
        "通讯录管理",
        "新的朋友",
        "保存的群聊",
        "公众号",
        "企业微信联系人",
        "星标朋友",
    }
)

# Per-PID cache of `(self_nickname_or_none, self_is_emoji)`
_SELF_IDENTITY_CACHE: dict[int, tuple[str | None, bool]] = {}


def record_self_identity(pid: int, nickname: str | None, *, is_emoji: bool = False) -> None:
    if nickname:
        _SELF_IDENTITY_CACHE[pid] = (nickname.strip(), False)
    elif is_emoji:
        _SELF_IDENTITY_CACHE[pid] = (None, True)


def get_cached_self_identity(pid: int) -> tuple[str | None, bool] | None:
    return _SELF_IDENTITY_CACHE.get(pid)


def get_or_probe_self_identity(pid: int, main_wid: int) -> tuple[str | None, bool]:
    """
    Resolve the logged-in user's own display nickname (or `is_emoji=True` when pure
    emoji) without switching chats or clearing unread badges, by briefly inspecting
    the top-left `nav_rail` self-avatar Profile Card when not yet cached.
    """
    cached = _SELF_IDENTITY_CACHE.get(pid)
    if cached is not None:
        return cached

    main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
    main_snap = capture_window(main_win)
    try:
        nav_w = float(detect_main_window_layout(main_snap.image_1x).nav_rail.width)
    except Exception:  # noqa: BLE001
        nav_w = 60.0
    av_lx = max(22.0, min(42.0, nav_w * 0.5))
    av_ly = 68.0

    pre_ov = {
        int(w["window_id"])
        for w in list_wechat_overlay_windows(
            pid, min_width=100.0, min_height=100.0, include_aux_layer0=True
        )
    }
    with (
        target_window_context(pid, main_wid),
        require_foreground_session(pid, reason="probe_self_identity"),
    ):
        fresh_win = find_wechat_window_by_id(pid, main_wid) or main_win
        fresh_snap = capture_window(fresh_win)
        click_screen_point(*fresh_snap.to_screen_point(av_lx, av_ly))

        def _probe_self_card() -> tuple[WindowSnapshot, list[OCRTextBox]] | None:
            ovs = list_wechat_overlay_windows(
                pid,
                min_width=180.0,
                min_height=160.0,
                include_aux_layer0=True,
                exclude_window_ids=pre_ov,
            )
            if not ovs:
                return None
            best = max(ovs, key=lambda w: w["bounds"].width * w["bounds"].height)
            cs = capture_window(best)
            c_boxes = ocr_region(cs)
            # Wait until profile card text has actually rendered before returning
            if not c_boxes or not any(
                any(mk in b.text.strip().lower() for mk in _CONTACT_PROFILE_FIELD_MARKERS)
                or _find_moments_row_box([b]) is not None
                for b in c_boxes
            ):
                return None
            return (cs, c_boxes)

        found = poll_until(_probe_self_card, timeout=1.4, interval=0.12, sleep_first=True)
        if found is None:
            press_escape()
            return (None, False)
        card_snap, card_boxes = found
        try:
            parsed = parse_contact_profile_card(card_snap, card_boxes, "")
            nick = (parsed.get("nickname") or parsed.get("remark") or "").strip() or None
            is_em = nick is None and bool(card_boxes)
            record_self_identity(pid, nick, is_emoji=is_em)
            return (nick, is_em)
        finally:
            with target_window_context(pid, int(card_snap.window_id)):
                press_escape()
            time.sleep(0.14)


@dataclass
class MomentsSession:
    pid: int
    main_wid: int
    scope: MomentsScope
    resolved_chat_name: str | None
    host_wid: int
    pane_x: float
    is_standalone: bool
    album_mode: AlbumWindowMode
    orig_nav_slot: tuple[float, float] | None
    switched_nav: bool
    focus_guard: ExitStack | None = None
    self_nickname: str | None = None
    self_is_emoji: bool = False
    docked_rect: Rect | None = None

    def capture_host(self) -> WindowSnapshot:
        win = find_wechat_window_by_id(self.pid, self.host_wid)
        if win is None:
            if self.host_wid == self.main_wid:
                win = find_main_wechat_window(self.pid)
                self.host_wid = int(win["window_id"])
            else:
                raise MomentsError(
                    "moments_open_failed",
                    "Moments window closed unexpectedly during operation.",
                )
        raw_snap = capture_window(win)
        if self.album_mode == "docked_panel" and self.host_wid == self.main_wid:
            dp: Rect | None = None
            try:
                dp = getattr(
                    detect_main_window_layout(raw_snap.image_1x),
                    "docked_panel",
                    None,
                )
            except (RuntimeError, ValueError, AttributeError):
                dp = None
            eff_dp = dp or self.docked_rect
            if eff_dp is not None:
                self.docked_rect = eff_dp
                return crop_window_snapshot(raw_snap, eff_dp)
        return raw_snap

    def effective_pane_right(self, snap: WindowSnapshot) -> float:
        if (
            not self.is_standalone
            and self.host_wid == self.main_wid
            and self.album_mode == "none"
            and snap.bounds.width >= 800.0
        ):
            try:
                lay = detect_main_window_layout(snap.image_1x)
                if getattr(lay, "docked_panel", None) is not None and getattr(lay, "chat_pane", None) is not None:
                    return min(float(snap.bounds.width), float(lay.chat_pane.right))
            except (RuntimeError, ValueError, AttributeError):
                pass
        return float(snap.bounds.width)

    def effective_pane_rect(
        self,
        snap: WindowSnapshot,
        *,
        max_height: float | None = None,
    ) -> Rect:
        p_right = self.effective_pane_right(snap)
        h = (
            min(float(max_height), snap.bounds.height)
            if max_height is not None
            else snap.bounds.height
        )
        return Rect(self.pane_x, 0.0, max(160.0, p_right - self.pane_x), h)


def _find_non_composer_standalone_moments_window(pid: int) -> dict[str, Any] | None:
    """Locate a standalone `'Moments'` / `'朋友圈'` window while excluding open draft composers."""
    for win in list_wechat_windows(pid):
        if win["title"] not in MOMENTS_WINDOW_TITLES:
            continue
        b: Rect = win["bounds"]
        if b.width < 360.0 or b.height < 420.0:
            continue
        try:
            snap = capture_window(win)
        except RuntimeError as exc:
            if find_wechat_operation_error(exc) is not None:
                raise
            continue
        if b.width <= 560.0 and b.height <= 820.0:
            if is_moments_composer_boxes(b, ocr_region(snap)):
                continue
        return win
    return None


def _open_timeline_view(
    pid: int, main_wid: int
) -> tuple[int, float, bool, tuple[float, float] | None, bool]:
    """
    Open the Global Moments Timeline without disturbing any open draft composer,
    returning `(host_wid, pane_x, is_standalone, orig_nav_slot, switched_nav)`.
    """
    standalone = _find_non_composer_standalone_moments_window(pid)
    if standalone is not None:
        return (int(standalone["window_id"]), 0.0, True, None, False)

    main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
    main_snap = capture_window(main_win)
    sb_x, sb_w = _discover_sidebar_span(main_snap.image_1x)
    top_sb = ocr_region(main_snap, Rect(sb_x, 0.0, sb_w, 56.0))
    was_discover = any(_is_discover_header_text(b.text) for b in top_sb)

    nav_slots = _detect_nav_rail_icon_slots(main_snap.image_1x)
    orig_slot = next(
        ((sx, sy) for sx, sy, is_g in nav_slots if is_g),
        (nav_slots[0][0], nav_slots[0][1]) if nav_slots else None,
    )

    def _inspect_discover(snap: WindowSnapshot) -> tuple[float, float, bool, OCRTextBox | None]:
        cx, cw = _discover_sidebar_span(snap.image_1x)
        s_boxes = ocr_region(snap, Rect(cx, 0.0, cw, min(380.0, snap.bounds.height)))
        has_d = any(_is_discover_header_text(b.text) for b in s_boxes)
        m_row = next(
            (b for b in s_boxes if b.rect.y >= 42.0 and _is_moments_row_text(b.text)),
            None,
        )
        return (cx, cw, has_d, m_row)

    switched_nav = False
    has_discover = was_discover
    moments_row: OCRTextBox | None = None

    if not was_discover and len(nav_slots) >= 3:
        for idx in (3, 2, 4):
            if idx >= len(nav_slots) or nav_slots[idx][2]:
                continue
            sx, sy, _ = nav_slots[idx]
            switched_nav = True
            with target_window_context(pid, main_wid), passive_click_context():
                click_screen_point(*main_snap.to_screen_point(sx, sy))
            time.sleep(0.42)
            standalone = _find_non_composer_standalone_moments_window(pid)
            if standalone is not None:
                return (int(standalone["window_id"]), 0.0, True, orig_slot, True)
            main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
            main_snap = capture_window(main_win)
            sb_x, sb_w, has_discover, moments_row = _inspect_discover(main_snap)
            if has_discover or moments_row is not None:
                break
            if sb_w < 110.0:
                new_slots = _detect_nav_rail_icon_slots(main_snap.image_1x)
                if idx < len(new_slots) and new_slots[idx][2]:
                    break

    if not has_discover and moments_row is None:
        switched_nav = True
        with target_window_context(pid, main_wid):
            send_key_with_modifiers(KEY_4, Quartz.kCGEventFlagMaskCommand)
        time.sleep(0.42)
        standalone = _find_non_composer_standalone_moments_window(pid)
        if standalone is not None:
            return (int(standalone["window_id"]), 0.0, True, orig_slot, not was_discover)
        main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
        main_snap = capture_window(main_win)
        sb_x, sb_w, has_discover, moments_row = _inspect_discover(main_snap)

    if not has_discover and moments_row is None and sb_w >= 110.0:
        if _trigger_window_moments_menu():
            switched_nav = True
            time.sleep(0.42)
            standalone = _find_non_composer_standalone_moments_window(pid)
            if standalone is not None:
                return (int(standalone["window_id"]), 0.0, True, orig_slot, not was_discover)
            main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
            main_snap = capture_window(main_win)
            sb_x, sb_w, has_discover, moments_row = _inspect_discover(main_snap)

    if not has_discover and moments_row is None and sb_w >= 110.0:
        _restore_nav_slot(pid, main_wid, orig_slot, switched_nav)
        raise MomentsError(
            "moments_open_failed",
            "Could not open WeChat Moments timeline (neither standalone window nor Discover sidebar appeared).",
        )

    row_rect = (
        moments_row.rect
        if moments_row is not None
        else Rect(sb_x + 4.0, 56.0, max(20.0, sb_w - 8.0), 36.0)
    )
    if not _is_discover_row_selected(main_snap.image_1x, row_rect, sidebar_span=(sb_x, sb_x + sb_w)):
        with target_window_context(pid, main_wid), passive_click_context():
            click_screen_point(*main_snap.rect_to_screen_center(row_rect))
        time.sleep(0.38)
        standalone = _find_non_composer_standalone_moments_window(pid)
        if standalone is not None:
            return (int(standalone["window_id"]), 0.0, True, orig_slot, not was_discover)
        main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
        main_snap = capture_window(main_win)
        sb_x, sb_w = _discover_sidebar_span(main_snap.image_1x)

    return (main_wid, sb_x + sb_w, False, orig_slot, not was_discover)


def _restore_nav_slot(
    pid: int,
    main_wid: int,
    orig_slot: tuple[float, float] | None,
    switched_nav: bool,
) -> None:
    if not switched_nav:
        return
    try:
        main_win = find_wechat_window_by_id(pid, main_wid)
        if main_win is None:
            return
        b: Rect = main_win["bounds"]
        with target_window_context(pid, main_wid):
            if orig_slot is not None:
                with passive_click_context():
                    click_screen_point(b.x + orig_slot[0], b.y + orig_slot[1])
            else:
                send_key_with_modifiers(KEY_1, Quartz.kCGEventFlagMaskCommand)
        time.sleep(0.20)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Best-effort Moments nav_rail restore failed: %s", exc)


def rewind_moments_to_top(
    session: MomentsSession,
) -> tuple[WindowSnapshot, int]:
    """
    Rewind the Moments timeline/album to the top cover banner (skipping scroll if
    already at top to avoid pull-to-refresh) and return `(top_snapshot, upward_sign)`.
    """
    snap = session.capture_host()
    p_right = session.effective_pane_right(snap)
    scroll_area = Rect(
        session.pane_x + 16.0,
        84.0,
        max(160.0, p_right - session.pane_x - 36.0),
        max(200.0, snap.bounds.height - 104.0),
    )
    if (
        session.album_mode == "docked_panel"
        and session.host_wid == session.main_wid
        and session.docked_rect is not None
    ):
        full_host = find_wechat_window_by_id(session.pid, session.host_wid)
        cal_win_info = (
            full_host
            if full_host is not None
            else {
                "window_id": session.host_wid,
                "title": snap.title,
                "bounds": Rect(
                    snap.bounds.x - session.docked_rect.x,
                    snap.bounds.y - session.docked_rect.y,
                    session.docked_rect.right,
                    max(snap.bounds.height, session.docked_rect.bottom),
                ),
            }
        )
        cal_scroll_area = Rect(
            session.docked_rect.x + scroll_area.x,
            session.docked_rect.y + scroll_area.y,
            scroll_area.width,
            scroll_area.height,
        )
        with target_window_context(session.pid, session.host_wid):
            up_sign = get_upward_scroll_sign(cal_win_info, cal_scroll_area)
    else:
        win_info = {
            "window_id": session.host_wid,
            "title": snap.title,
            "bounds": snap.bounds,
        }
        up_sign = get_upward_scroll_sign(win_info, scroll_area)

    top_boxes = ocr_region_banded(
        snap,
        session.effective_pane_rect(snap, max_height=1040.0),
    )
    cover_bot, self_nick, _ = _detect_cover_banner(
        snap.image_1x,
        top_boxes,
        session.pane_x,
        p_right - 28.0,
        pane_right=p_right,
    )
    if cover_bot is not None:
        if session.scope == "timeline" and self_nick:
            session.self_nickname = self_nick
            record_self_identity(session.pid, self_nick)
        return (snap, up_sign)

    scroll_pt = snap.to_screen_point(
        scroll_area.center[0],
        min(snap.bounds.height - 60.0, max(160.0, snap.bounds.height * 0.68)),
    )
    prev_sig = compute_region_signature(snap.image_1x, scroll_area, grid_size=(48, 48))
    stable = 0
    for _ in range(10):
        with target_window_context(session.pid, session.host_wid):
            for burst in range(4):
                post_scroll(scroll_pt, up_sign * 32)
                if burst < 3:
                    time.sleep(0.025)
        time.sleep(0.18)
        snap = session.capture_host()
        p_right = session.effective_pane_right(snap)
        scroll_area = Rect(
            session.pane_x + 16.0,
            84.0,
            max(160.0, p_right - session.pane_x - 36.0),
            max(200.0, snap.bounds.height - 104.0),
        )
        cur_sig = compute_region_signature(snap.image_1x, scroll_area, grid_size=(48, 48))
        top_boxes = ocr_region_banded(
            snap,
            session.effective_pane_rect(snap, max_height=1040.0),
        )
        cover_bot, self_nick, _ = _detect_cover_banner(
            snap.image_1x,
            top_boxes,
            session.pane_x,
            p_right - 28.0,
            pane_right=p_right,
        )
        if cover_bot is not None:
            if session.scope == "timeline" and self_nick:
                session.self_nickname = self_nick
                record_self_identity(session.pid, self_nick)
            break
        if signatures_match(cur_sig, prev_sig):
            stable += 1
            if stable >= 2:
                break
        else:
            stable = 0
            prev_sig = cur_sig

    return (snap, up_sign)


def _compute_aux_window_sigs(
    image_1x: Image.Image, *, is_moments_win: bool
) -> tuple[bytes, bytes]:
    w_f = float(image_1x.width)
    h_f = float(image_1x.height)
    if is_moments_win:
        # Exclude top titlebar/traffic-lights (`y < 56`, `x < 88`) and right overlay scrollbar (`24pt`)
        full_s = compute_region_signature(
            image_1x,
            Rect(0.0, 0.0, w_f, h_f),
            grid_size=(32, 32),
            insets=(12, 56, 24, 12),
        )
        top_s = compute_region_signature(
            image_1x,
            Rect(0.0, 0.0, w_f, min(72.0, h_f)),
            grid_size=(48, 12),
            insets=(88, 6, 24, 6),
        )
        return (full_s, top_s)
    full_s = compute_region_signature(
        image_1x, Rect(0.0, 0.0, w_f, h_f), grid_size=(32, 32)
    )
    top_s = compute_region_signature(
        image_1x, Rect(0.0, 0.0, w_f, min(52.0, h_f)), grid_size=(48, 12)
    )
    return (full_s, top_s)


def _snapshot_existing_aux_windows(
    pid: int,
    main_wid: int,
    *,
    exclude_wids: set[int] | frozenset[int] = frozenset(),
    include_standalone_moments: bool = False,
    pre_docked_out: list[tuple[Rect | None, bytes, bytes]] | None = None,
) -> tuple[set[int], dict[int, tuple[bytes, bytes]]]:
    wins = list_wechat_windows(pid)
    pre_wids = {int(w["window_id"]) for w in wins}
    aux_sigs: dict[int, tuple[bytes, bytes]] = {}
    if pre_docked_out is not None:
        main_entry = next(
            (w for w in wins if int(w["window_id"]) == main_wid),
            None,
        )
        if main_entry is not None and main_entry["bounds"].width >= 800.0:
            try:
                ms = capture_window(main_entry)
                dp = detect_main_window_layout(ms.image_1x).docked_panel
                if dp is not None:
                    dp_full = compute_region_signature(
                        ms.image_1x, dp, grid_size=(32, 32)
                    )
                    dp_top = compute_region_signature(
                        ms.image_1x,
                        Rect(dp.x, dp.y, dp.width, min(52.0, dp.height)),
                        grid_size=(48, 12),
                    )
                    pre_docked_out.append((dp, dp_full, dp_top))
                else:
                    pre_docked_out.append((None, b"", b""))
            except Exception:  # noqa: BLE001
                pre_docked_out.append((None, b"", b""))
        else:
            pre_docked_out.append((None, b"", b""))

    for w in wins:
        wid = int(w["window_id"])
        if wid == main_wid or wid in exclude_wids:
            continue
        is_moments_win = w["title"] in MOMENTS_WINDOW_TITLES
        allow_moments_win = (
            include_standalone_moments
            and is_moments_win
            and w["bounds"].width >= 360.0
            and w["bounds"].height >= 420.0
        )
        if allow_moments_win or (
            w["bounds"].width >= 340.0
            and w["bounds"].height >= 340.0
            and not is_moments_win
            and w["title"] not in MAIN_WINDOW_TITLES
            and (is_aux_preview_window_title(w["title"]) or w["title"] == "")
        ):
            try:
                ws = capture_window(w)
                if (
                    allow_moments_win
                    and w["bounds"].width <= 560.0
                    and w["bounds"].height <= 820.0
                    and is_moments_composer_boxes(w["bounds"], ocr_region(ws))
                ):
                    continue
                aux_sigs[wid] = _compute_aux_window_sigs(
                    ws.image_1x, is_moments_win=is_moments_win
                )
            except Exception:  # noqa: BLE001
                aux_sigs[wid] = (b"", b"")
    return (pre_wids, aux_sigs)


def _poll_opened_album_window(
    pid: int,
    main_wid: int,
    pre_wids: set[int],
    pre_aux_sigs: dict[int, tuple[bytes, bytes]],
    timeout: float = 2.6,
    *,
    pre_docked_state: tuple[Rect | None, bytes, bytes] | None = None,
) -> tuple[dict[str, Any], AlbumWindowMode] | None:
    def _probe() -> tuple[dict[str, Any], AlbumWindowMode] | None:
        cur_wins = list_wechat_windows(pid)
        for w in cur_wins:
            wid = int(w["window_id"])
            if wid == main_wid:
                continue
            if wid not in pre_wids:
                from .wechat_vision import (
                    is_per_chat_search_window_title,
                    is_search_msg_window_title,
                )

                if (
                    not is_chat_history_window_title(w["title"])
                    and not is_per_chat_search_window_title(w["title"])
                    and not is_search_msg_window_title(w["title"])
                    and w["title"] not in MAIN_WINDOW_TITLES
                    and w["bounds"].width >= 340.0
                    and w["bounds"].height >= 340.0
                ):
                    return (w, "new_window")
            elif wid in pre_aux_sigs:
                old_full, old_top = pre_aux_sigs[wid]
                try:
                    ws = capture_window(w)
                except RuntimeError as exc:
                    if find_wechat_operation_error(exc) is not None:
                        raise
                    continue
                is_m_win = w["title"] in MOMENTS_WINDOW_TITLES
                new_full, new_top = _compute_aux_window_sigs(
                    ws.image_1x, is_moments_win=is_m_win
                )
                mean_thr = 2.0 if is_m_win else 0.5
                top_thr = 1.5 if is_m_win else 0.35
                ch_full = 255 if is_m_win else 24
                ch_top = 255 if is_m_win else 16
                if (
                    not old_full
                    or not signatures_match(
                        new_full, old_full, max_mean_diff=mean_thr, max_channel_diff=ch_full
                    )
                    or not signatures_match(
                        new_top, old_top, max_mean_diff=top_thr, max_channel_diff=ch_top
                    )
                ):
                    return (w, "in_place_moments" if is_m_win else "reused_tab")

        if pre_docked_state is not None:
            pre_dp, pre_dp_full, pre_dp_top = pre_docked_state
            cur_main = next(
                (w for w in cur_wins if int(w["window_id"]) == main_wid),
                None,
            )
            if cur_main is not None and (
                pre_dp is not None or cur_main["bounds"].width >= 800.0
            ):
                try:
                    ms = capture_window(cur_main)
                    dp = detect_main_window_layout(ms.image_1x).docked_panel
                except Exception:  # noqa: BLE001
                    dp = None
                if dp is not None:
                    if pre_dp is None:
                        return (dict(cur_main, docked_rect=dp), "docked_panel")
                    new_dp_full = compute_region_signature(
                        ms.image_1x, dp, grid_size=(32, 32)
                    )
                    new_dp_top = compute_region_signature(
                        ms.image_1x,
                        Rect(dp.x, dp.y, dp.width, min(52.0, dp.height)),
                        grid_size=(48, 12),
                    )
                    if (
                        not pre_dp_full
                        or not signatures_match(
                            new_dp_full, pre_dp_full, max_mean_diff=0.5, max_channel_diff=22
                        )
                        or not signatures_match(
                            new_dp_top, pre_dp_top, max_mean_diff=0.35, max_channel_diff=14
                        )
                    ):
                        return (dict(cur_main, docked_rect=dp), "docked_panel")
        return None

    opened = poll_until(_probe, timeout=timeout, interval=0.12, sleep_first=True)
    if opened is None:
        return None
    album_win, mode = opened
    album_wid = int(album_win["window_id"])
    last_dp: Rect | None = album_win.get("docked_rect")

    # Wait up to ~2.4s for initial blank/skeleton webview container to paint Album posts
    cover_seen = False
    for _ in range(12):
        live = find_wechat_window_by_id(pid, album_wid)
        if live is None:
            break
        try:
            snap = capture_window(live)
        except RuntimeError as exc:
            if find_wechat_operation_error(exc) is not None:
                raise
            break
        if mode == "docked_panel":
            try:
                cur_dp = detect_main_window_layout(snap.image_1x).docked_panel
            except (RuntimeError, ValueError):
                cur_dp = None
            eff_dp = cur_dp or last_dp
            if eff_dp is not None:
                last_dp = eff_dp
                snap = crop_window_snapshot(snap, eff_dp)
        body_rect = Rect(0.0, 82.0, snap.bounds.width, max(120.0, snap.bounds.height - 90.0))
        ext = _region_rgb_extrema(snap.image_1x, body_rect)
        if ext is not None and max(hi - lo for lo, hi in ext) >= 24:
            boxes = ocr_region_banded(snap)
            parsed = parse_album_frame(snap.image_1x, boxes)
            if parsed.posts or parsed.visibility_notice:
                out_win = dict(live, docked_rect=last_dp) if last_dp is not None else live
                return (out_win, mode)
            if parsed.cover_bottom is not None:
                if cover_seen:
                    # Cover painted across two frames (~0.45s+) with 0 posts -> genuine 0-post empty Album
                    out_win = dict(live, docked_rect=last_dp) if last_dp is not None else live
                    return (out_win, mode)
                cover_seen = True
                time.sleep(0.26)
                continue
        time.sleep(0.18)

    live_final = find_wechat_window_by_id(pid, album_wid) or album_win
    if last_dp is not None:
        live_final = dict(live_final, docked_rect=last_dp)
    return (live_final, mode)


def _find_moments_row_box(boxes: list[OCRTextBox], min_x: float = 0.0) -> OCRTextBox | None:
    for b in boxes:
        if b.rect.x < min_x:
            continue
        cleaned = b.text.strip().lower().rstrip(":：>›＞ ")
        if cleaned in _MOMENTS_PROFILE_ROW_LABELS:
            return b
    return None


def _click_moments_row_and_wait_album(
    pid: int,
    main_wid: int,
    host_wid: int,
    host_snap: WindowSnapshot,
    moments_box: OCRTextBox,
    *,
    host_is_popover: bool = False,
    allow_foreground_retry: bool = True,
) -> tuple[dict[str, Any], AlbumWindowMode]:
    pre_docked_list: list[tuple[Rect | None, bytes, bytes]] = []
    pre_wids, pre_aux_sigs = _snapshot_existing_aux_windows(
        pid,
        main_wid,
        exclude_wids={host_wid},
        include_standalone_moments=True,
        pre_docked_out=pre_docked_list,
    )
    pre_docked_state = pre_docked_list[0] if pre_docked_list else None
    click_x1 = min(host_snap.bounds.width - 36.0, moments_box.rect.right + 68.0)
    click_y = moments_box.rect.center[1]
    if host_is_popover:
        # Pin `host_wid` (works for both layer==0 aux cards and layer>0 popovers) without SLPS promotion
        with target_window_context(pid, host_wid), passive_click_context():
            click_screen_point(*host_snap.to_screen_point(click_x1, click_y))
    else:
        with target_window_context(pid, host_wid):
            click_screen_point(*host_snap.to_screen_point(click_x1, click_y))
    opened = _poll_opened_album_window(
        pid,
        main_wid,
        pre_wids,
        pre_aux_sigs,
        timeout=2.0,
        pre_docked_state=pre_docked_state,
    )
    if opened is not None:
        return opened

    # Retry once clicking directly on the `'Moments'` / `'朋友圈'` label center (for 0-photo contacts)
    live_host = find_wechat_window_by_id(pid, host_wid)
    if live_host is not None:
        fresh_snap = capture_window(live_host)
        if host_is_popover:
            with target_window_context(pid, host_wid), passive_click_context():
                click_screen_point(*fresh_snap.rect_to_screen_center(moments_box.rect))
        else:
            with target_window_context(pid, host_wid):
                click_screen_point(*fresh_snap.rect_to_screen_center(moments_box.rect))
        opened = _poll_opened_album_window(
            pid,
            main_wid,
            pre_wids,
            pre_aux_sigs,
            timeout=2.2,
            pre_docked_state=pre_docked_state,
        )
        if opened is not None:
            return opened

    # Fallback 3: if WeChat ignored a background Contacts-pane click right after closing a
    # previous `'WeChat (Window)'`, acquire a brief foreground lease and click once cleanly.
    if allow_foreground_retry and not host_is_popover and host_wid == main_wid:
        live_host = find_wechat_window_by_id(pid, host_wid)
        if live_host is not None:
            with (
                target_window_context(pid, host_wid),
                require_foreground_session(pid, reason="contacts_moments_open_retry"),
            ):
                fg_docked_list: list[tuple[Rect | None, bytes, bytes]] = []
                fg_pre_wids, fg_pre_aux_sigs = _snapshot_existing_aux_windows(
                    pid,
                    main_wid,
                    exclude_wids={host_wid},
                    include_standalone_moments=True,
                    pre_docked_out=fg_docked_list,
                )
                fg_pre_docked = fg_docked_list[0] if fg_docked_list else None
                fg_snap = capture_window(find_wechat_window_by_id(pid, host_wid) or live_host)
                fg_click_x = min(fg_snap.bounds.width - 36.0, moments_box.rect.right + 68.0)
                click_screen_point(*fg_snap.to_screen_point(fg_click_x, moments_box.rect.center[1]))
                opened = _poll_opened_album_window(
                    pid,
                    main_wid,
                    fg_pre_wids,
                    fg_pre_aux_sigs,
                    timeout=2.2,
                    pre_docked_state=fg_pre_docked,
                )
                if opened is not None:
                    return opened

    raise MomentsError(
        "moments_open_failed",
        "Clicked 'Moments' row on profile card, but Personal Moments Album window did not open.",
    )


def _open_contact_album_via_open_chat_drawer(
    pid: int,
    main_wid: int,
    expected_name: str,
) -> tuple[dict[str, Any], AlbumWindowMode]:
    """Open `Chat Info` drawer on the active chat, reject groups/builtins, open slot-0 Profile Card -> Moments."""
    main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
    main_snap = capture_window(main_win)
    layout = detect_main_window_layout(main_snap.image_1x)
    if layout.chat_header is None:
        raise MomentsError("moments_open_failed", "No chat header visible on active WeChat window.")

    detected_more = detect_chat_header_more_button(main_snap.image_1x, layout.chat_header)
    _, hdr_count = extract_chat_title_and_count_from_header(main_snap, layout.chat_header)
    if hdr_count is not None and hdr_count >= 2:
        raise MomentsError(
            "chat_type_mismatch",
            f"{expected_name!r} is a group chat; Moments albums are only available for individual contacts.",
            extra={"chat_name": expected_name, "actual_chat_type": "group"},
        )
    if detected_more is None:
        raise MomentsError(
            "chat_type_mismatch",
            f"{expected_name!r} is a built-in or service chat and does not have a Moments album.",
            extra={"chat_name": expected_name, "actual_chat_type": "builtin"},
        )

    more_pt = main_snap.to_screen_point(*detected_more)
    pre_pane_x = float(layout.chat_pane.x)
    pre_pane_right = float(layout.chat_pane.right)
    baseline_ov = _snapshot_overlay_ids(pid, min_width=120.0, min_height=80.0)
    keep_ov = set(baseline_ov)
    opened_drawer = None

    try:
        with target_window_context(pid, main_wid):
            click_screen_point(more_pt[0], more_pt[1])
        opened_drawer = poll_until(
            lambda: _capture_open_drawer(
                pid,
                pre_overlay_ids=baseline_ov,
                chat_pane_x=pre_pane_x,
                chat_pane_right=pre_pane_right,
            ),
            timeout=1.8,
            interval=0.14,
            sleep_first=True,
        )
        if opened_drawer is None:
            raise MomentsError(
                "moments_open_failed",
                f"Could not open Chat Info drawer for {expected_name!r}.",
            )
        d_snap, d_rect, d_boxes, is_ov = opened_drawer
        kind = classify_drawer_chat_type(d_boxes)
        if kind == "group":
            raise MomentsError(
                "chat_type_mismatch",
                f"{expected_name!r} is a group chat; Moments albums are only available for individual contacts.",
                extra={"chat_name": expected_name, "actual_chat_type": "group"},
            )
        if kind == "unknown" or not _drawer_has_contact_member_slot(d_snap.image_1x, d_rect, d_boxes):
            raise MomentsError(
                "chat_type_mismatch",
                f"{expected_name!r} is an official or built-in account without a personal Moments album.",
                extra={"chat_name": expected_name, "actual_chat_type": "builtin"},
            )

        pre_profile = set(baseline_ov)
        if is_ov:
            pre_profile.add(d_snap.window_id)

        with (
            target_window_context(pid, main_wid),
            require_foreground_session(pid, reason="contact_profile_moments"),
        ):
            fresh_d = (
                _capture_open_drawer(
                    pid,
                    pre_overlay_ids=baseline_ov,
                    chat_pane_x=pre_pane_x,
                    chat_pane_right=pre_pane_right,
                )
                or opened_drawer
            )
            opened_drawer = None
            try:
                card_snap, card_boxes = _open_contact_profile_card_readonly(
                    pid, fresh_d[0], fresh_d[1], fresh_d[2], pre_profile
                )
            except ChatInfoEditError as c_exc:
                raise MomentsError(
                    "moments_open_failed",
                    f"Could not open Contact Profile Card for {expected_name!r}: {c_exc.message}",
                    extra={"chat_name": expected_name},
                ) from c_exc
            m_box = _find_moments_row_box(card_boxes)
            if m_box is None:
                with target_window_context(pid, int(card_snap.window_id)):
                    press_escape()
                raise MomentsError(
                    "moments_unavailable",
                    f"Contact {expected_name!r} does not expose a 'Moments' row on their profile card (Chats Only or hidden).",
                    extra={"chat_name": expected_name},
                )
            album_opened = _click_moments_row_and_wait_album(
                pid,
                main_wid,
                int(card_snap.window_id),
                card_snap,
                m_box,
                host_is_popover=(int(card_snap.window_id) != main_wid),
            )
            # Preserve the newly opened `'WeChat (Window)'` Album during drawer cleanup!
            keep_ov.add(int(album_opened[0]["window_id"]))
            return album_opened
    finally:
        try:
            close_kw: dict[str, Any] = {
                "known_open_drawer": opened_drawer,
                "chat_pane_x": pre_pane_x,
            }
            if pre_pane_right < main_snap.bounds.width - 1.0:
                close_kw["chat_pane_right"] = pre_pane_right
            _close_drawer_and_overlays(
                pid,
                keep_ov,
                more_pt,
                **close_kw,
            )
        except Exception:  # noqa: BLE001
            pass


def _try_open_contact_album_via_contacts_tab(
    pid: int,
    main_wid: int,
    contact_name: str,
) -> tuple[tuple[dict[str, Any], AlbumWindowMode] | None, tuple[float, float] | None, bool]:
    """
    Bounded (`<= 4` steps) zero-unread-side-effect lookup in WeChat's `Contacts` tab.
    Returns `((album_win, mode) | None, orig_nav_slot, switched_nav)`.
    """
    main_win = find_wechat_window_by_id(pid, main_wid) or find_main_wechat_window(pid)
    main_snap = capture_window(main_win)
    try:
        layout = detect_main_window_layout(main_snap.image_1x)
    except Exception:  # noqa: BLE001
        return (None, None, False)
    if layout.sidebar_list.width < 110.0:
        return (None, None, False)

    slots = _detect_nav_rail_icon_slots(main_snap.image_1x)
    if len(slots) < 2:
        return (None, None, False)
    orig_slot = next(
        ((sx, sy) for sx, sy, is_g in slots if is_g),
        (slots[0][0], slots[0][1]),
    )
    switched = not slots[1][2]
    if switched:
        with target_window_context(pid, main_wid), passive_click_context():
            click_screen_point(*main_snap.to_screen_point(slots[1][0], slots[1][1]))
        time.sleep(0.38)

    try:
        sb_rect = Rect(
            layout.nav_rail.right,
            88.0,
            layout.sidebar_list.width,
            max(160.0, main_snap.bounds.height - 96.0),
        )
        win_info = {"window_id": main_wid, "title": main_snap.title, "bounds": main_snap.bounds}
        up_sign = get_upward_scroll_sign(win_info, sb_rect)
        scroll_pt = main_snap.rect_to_screen_center(sb_rect)

        # Ensure Contacts list starts from top
        with target_window_context(pid, main_wid):
            for _ in range(5):
                post_scroll(scroll_pt, up_sign * 32)
                time.sleep(0.025)
        time.sleep(0.18)

        for step in range(5):
            cur_snap = capture_window(find_wechat_window_by_id(pid, main_wid) or main_win)
            sb_boxes = ocr_region(cur_snap, sb_rect)
            matched_box: OCRTextBox | None = None
            for b in sb_boxes:
                raw = b.text.strip()
                if not raw or (len(raw) == 1 and raw.isupper()):
                    continue
                low = raw.lower()
                if any(low.startswith(sk) for sk in _CONTACTS_SKIP_ROWS):
                    continue
                if is_same_chat_name(raw, contact_name, allow_file_transfer_alias=False):
                    matched_box = b
                    break

            if matched_box is not None:
                with target_window_context(pid, main_wid), passive_click_context():
                    click_screen_point(*cur_snap.rect_to_screen_center(matched_box.rect))
                time.sleep(0.38)
                pane_snap = capture_window(find_wechat_window_by_id(pid, main_wid) or main_win)
                pane_right_x = pane_snap.bounds.width
                try:
                    cp = getattr(
                        detect_main_window_layout(pane_snap.image_1x),
                        "chat_pane",
                        None,
                    )
                    if cp is not None:
                        pane_right_x = float(cp.right)
                except (RuntimeError, ValueError, AttributeError):
                    pass
                right_rect = Rect(
                    sb_rect.right + 8.0,
                    36.0,
                    max(180.0, pane_right_x - sb_rect.right - 16.0),
                    max(180.0, pane_snap.bounds.height - 44.0),
                )
                r_boxes = ocr_region_banded(pane_snap, right_rect)
                m_box = _find_moments_row_box(r_boxes, min_x=sb_rect.right)
                if m_box is None:
                    has_contact_fields = any(
                        any(mk in rb.text.strip().lower() for mk in _CONTACT_PROFILE_FIELD_MARKERS)
                        for rb in r_boxes
                    )
                    if has_contact_fields:
                        raise MomentsError(
                            "moments_unavailable",
                            f"Contact {contact_name!r} does not expose a 'Moments' row on their profile (Chats Only or hidden).",
                            extra={"chat_name": contact_name},
                        )
                    # Saved Group or non-contact row in Contacts -> fall through to Path 3
                    return (None, orig_slot, switched)
                try:
                    album_opened = _click_moments_row_and_wait_album(
                        pid, main_wid, main_wid, pane_snap, m_box
                    )
                except MomentsError as m_err:
                    if m_err.error_code != "moments_open_failed":
                        raise
                    logger.debug(
                        "Contacts-tab Moments open failed for %r; falling back to chat drawer path",
                        contact_name,
                    )
                    _restore_nav_slot(pid, main_wid, orig_slot, switched)
                    return (None, None, False)
                return (album_opened, orig_slot, switched)

            if step < 4:
                units = compute_scroll_lines(max(120.0, sb_rect.height * 0.62), min_lines=3, max_lines=22)
                with target_window_context(pid, main_wid):
                    post_scroll(scroll_pt, -up_sign * units)
                time.sleep(0.20)

        return (None, orig_slot, switched)
    except BaseException:
        _restore_nav_slot(pid, main_wid, orig_slot, switched)
        raise


def open_moments_session(
    scope: MomentsScope,
    chat_name: str | None = None,
) -> MomentsSession:
    """
    Open the requested Moments surface (`"timeline"`, `"self"`, or `"contact"`) and
    return an active `MomentsSession` whose `close_moments_session` restores all state.
    """
    pid = activate_wechat()
    main_win = find_main_wechat_window(pid)
    main_wid = int(main_win["window_id"])
    cached_id = get_cached_self_identity(pid)
    init_self_nick = cached_id[0] if cached_id is not None else None
    init_self_emoji = cached_id[1] if cached_id is not None else False

    if scope == "timeline":
        host_wid, pane_x, is_standalone, orig_slot, switched = _open_timeline_view(
            pid, main_wid
        )
        return MomentsSession(
            pid=pid,
            main_wid=main_wid,
            scope="timeline",
            resolved_chat_name=None,
            host_wid=host_wid,
            pane_x=pane_x,
            is_standalone=is_standalone,
            album_mode="none",
            orig_nav_slot=orig_slot,
            switched_nav=switched,
            focus_guard=None,
            self_nickname=init_self_nick,
            self_is_emoji=init_self_emoji,
        )

    focus_guard = ExitStack()
    focus_guard.enter_context(
        require_foreground_session(
            pid,
            reason="moments_album_session",
            allow_hid_input=False,
            activate_on_enter=False,
        )
    )
    orig_slot: tuple[float, float] | None = None
    switched_nav = False

    try:
        if scope == "self":
            tl_wid, tl_pane_x, tl_standalone, orig_slot, switched_nav = _open_timeline_view(
                pid, main_wid
            )
            temp_sess = MomentsSession(
                pid=pid,
                main_wid=main_wid,
                scope="timeline",
                resolved_chat_name=None,
                host_wid=tl_wid,
                pane_x=tl_pane_x,
                is_standalone=tl_standalone,
                album_mode="none",
                orig_nav_slot=orig_slot,
                switched_nav=switched_nav,
            )
            top_snap, _ = rewind_moments_to_top(temp_sess)
            tl_pane_right = temp_sess.effective_pane_right(top_snap)
            top_boxes = ocr_region_banded(
                top_snap,
                temp_sess.effective_pane_rect(top_snap, max_height=1040.0),
            )
            _, self_nick, self_av_rect = _detect_cover_banner(
                top_snap.image_1x,
                top_boxes,
                tl_pane_x,
                tl_pane_right - 28.0,
                pane_right=tl_pane_right,
            )
            if self_nick:
                init_self_nick = self_nick
                record_self_identity(pid, self_nick)

            def _probe_self_card_excluding(
                excl_ids: set[int],
            ) -> tuple[WindowSnapshot, list[OCRTextBox]] | None:
                ovs = [
                    w
                    for w in list_wechat_overlay_windows(
                        pid,
                        min_width=180.0,
                        min_height=160.0,
                        include_aux_layer0=True,
                        exclude_window_ids=excl_ids,
                    )
                    if w["title"] not in MOMENTS_WINDOW_TITLES
                    and w["title"] not in MAIN_WINDOW_TITLES
                    and w["bounds"].width <= 460.0
                    and w["bounds"].height <= 660.0
                ]
                if not ovs:
                    return None
                best = max(ovs, key=lambda w: w["bounds"].width * w["bounds"].height)
                s_card = capture_window(best)
                b_card = ocr_region(s_card)
                if not b_card or not any(
                    any(mk in b.text.strip().lower() for mk in _CONTACT_PROFILE_FIELD_MARKERS)
                    or _find_moments_row_box([b]) is not None
                    for b in b_card
                ):
                    return None
                return (s_card, b_card)

            def _open_album_from_self_card(
                cs: WindowSnapshot,
                cb: list[OCRTextBox],
            ) -> tuple[dict[str, Any], AlbumWindowMode]:
                nonlocal init_self_nick
                if not init_self_nick:
                    parsed_self = parse_contact_profile_card(cs, cb, "")
                    p_nick = (
                        parsed_self.get("nickname") or parsed_self.get("remark") or ""
                    ).strip() or None
                    if p_nick:
                        init_self_nick = p_nick
                        record_self_identity(pid, p_nick)
                m_box = _find_moments_row_box(cb)
                if m_box is None:
                    with target_window_context(pid, int(cs.window_id)):
                        press_escape()
                    raise MomentsError(
                        "moments_unavailable",
                        "Self Profile Card did not expose a 'Moments' row.",
                    )
                try:
                    return _click_moments_row_and_wait_album(
                        pid,
                        main_wid,
                        int(cs.window_id),
                        cs,
                        m_box,
                        host_is_popover=(int(cs.window_id) != main_wid),
                    )
                except BaseException:
                    with target_window_context(pid, int(cs.window_id)):
                        press_escape()
                    raise

            pre_docked_self: list[tuple[Rect | None, bytes, bytes]] = []
            pre_wids, pre_aux_sigs = _snapshot_existing_aux_windows(
                pid,
                main_wid,
                exclude_wids=(set() if tl_standalone else {tl_wid}),
                include_standalone_moments=True,
                pre_docked_out=pre_docked_self,
            )
            pre_docked_state = pre_docked_self[0] if pre_docked_self else None
            pre_card_ov = {
                int(w["window_id"])
                for w in list_wechat_overlay_windows(
                    pid, min_width=100.0, min_height=100.0, include_aux_layer0=True
                )
            }
            opened: tuple[dict[str, Any], AlbumWindowMode] | None = None
            cover_card_found: tuple[WindowSnapshot, list[OCRTextBox]] | None = None
            if self_av_rect is not None:
                with target_window_context(pid, tl_wid), passive_click_context():
                    click_screen_point(*top_snap.rect_to_screen_center(self_av_rect))

                def _probe_cover_avatar_result() -> (
                    tuple[str, Any] | None
                ):
                    card_hit = _probe_self_card_excluding(pre_card_ov)
                    if card_hit is not None:
                        return ("card", card_hit)
                    alb_hit = _poll_opened_album_window(
                        pid,
                        main_wid,
                        pre_wids,
                        pre_aux_sigs,
                        timeout=0.05,
                        pre_docked_state=pre_docked_state,
                    )
                    if alb_hit is not None:
                        return ("album", alb_hit)
                    return None

                cover_res = poll_until(
                    _probe_cover_avatar_result,
                    timeout=1.4,
                    interval=0.12,
                    sleep_first=True,
                )
                if cover_res is not None:
                    if cover_res[0] == "album":
                        opened = cover_res[1]
                    else:
                        cover_card_found = cover_res[1]

            if opened is None and cover_card_found is not None:
                try:
                    opened = _open_album_from_self_card(*cover_card_found)
                except MomentsError as card_err:
                    if card_err.error_code != "moments_open_failed":
                        raise
                    opened = None

            if opened is None:
                # Fallback: top-left `nav_rail` self avatar -> Profile Card -> Moments row
                with (
                    target_window_context(pid, main_wid),
                    require_foreground_session(pid, reason="self_profile_moments"),
                ):
                    stray_ovs = [
                        w
                        for w in list_wechat_overlay_windows(
                            pid,
                            min_width=100.0,
                            min_height=100.0,
                            include_aux_layer0=True,
                            exclude_window_ids=pre_card_ov,
                        )
                        if w["title"] not in MOMENTS_WINDOW_TITLES
                        and w["title"] not in MAIN_WINDOW_TITLES
                    ]
                    for st_w in stray_ovs:
                        with target_window_context(pid, int(st_w["window_id"])):
                            press_escape()
                        time.sleep(0.12)
                    mw_cur = find_wechat_window_by_id(pid, main_wid) or main_win
                    ms_cur = capture_window(mw_cur)
                    pre_ov = {
                        int(w["window_id"])
                        for w in list_wechat_overlay_windows(pid, min_width=100.0, min_height=100.0, include_aux_layer0=True)
                    }
                    click_screen_point(*ms_cur.to_screen_point(30.0, 68.0))
                    card_ready = poll_until(
                        lambda: _probe_self_card_excluding(pre_ov),
                        timeout=1.5,
                        interval=0.12,
                        sleep_first=True,
                    )
                    if card_ready is None:
                        press_escape()
                        raise MomentsError("moments_open_failed", "Could not open self Profile Card to enter Personal Moments Album.")
                    opened = _open_album_from_self_card(*card_ready)

            album_win, album_mode = opened
            return MomentsSession(
                pid=pid,
                main_wid=main_wid,
                scope="self",
                resolved_chat_name=init_self_nick,
                host_wid=int(album_win["window_id"]),
                pane_x=0.0,
                is_standalone=True,
                album_mode=album_mode,
                orig_nav_slot=orig_slot,
                switched_nav=switched_nav,
                focus_guard=focus_guard,
                self_nickname=init_self_nick,
                self_is_emoji=init_self_emoji,
                docked_rect=album_win.get("docked_rect"),
            )

        # scope == "contact"
        assert chat_name is not None
        if chat_name.strip().casefold() in BUILTIN_NO_DRAWER_CHAT_NAMES:
            raise MomentsError(
                "chat_type_mismatch",
                f"{chat_name!r} is a built-in WeChat account and does not have a personal Moments album.",
                extra={"chat_name": chat_name, "actual_chat_type": "builtin"},
            )

        # Fast path 1: already open in main chat pane
        main_snap = capture_window(main_win)
        try:
            cur_layout = detect_main_window_layout(main_snap.image_1x)
        except Exception:  # noqa: BLE001
            cur_layout = None
        if cur_layout is not None and cur_layout.chat_header is not None:
            cur_title, _ = extract_chat_title_and_count_from_header(main_snap, cur_layout.chat_header)
            if cur_title and is_same_chat_name(cur_title, chat_name, allow_file_transfer_alias=False):
                album_win, album_mode = _open_contact_album_via_open_chat_drawer(pid, main_wid, chat_name)
                return MomentsSession(
                    pid=pid,
                    main_wid=main_wid,
                    scope="contact",
                    resolved_chat_name=chat_name,
                    host_wid=int(album_win["window_id"]),
                    pane_x=0.0,
                    is_standalone=True,
                    album_mode=album_mode,
                    orig_nav_slot=None,
                    switched_nav=False,
                    focus_guard=focus_guard,
                    self_nickname=init_self_nick,
                    self_is_emoji=init_self_emoji,
                    docked_rect=album_win.get("docked_rect"),
                )

        # Fast path 2: bounded zero-unread lookup in `Contacts` tab (`<= 4` steps)
        contacts_opened, orig_slot, switched_nav = _try_open_contact_album_via_contacts_tab(
            pid, main_wid, chat_name
        )
        if contacts_opened is not None:
            album_win, album_mode = contacts_opened
            return MomentsSession(
                pid=pid,
                main_wid=main_wid,
                scope="contact",
                resolved_chat_name=chat_name,
                host_wid=int(album_win["window_id"]),
                pane_x=0.0,
                is_standalone=True,
                album_mode=album_mode,
                orig_nav_slot=orig_slot,
                switched_nav=switched_nav,
                focus_guard=focus_guard,
                self_nickname=init_self_nick,
                self_is_emoji=init_self_emoji,
                docked_rect=album_win.get("docked_rect"),
            )

        # Fallback path 3: ensure `Chats` tab (`slot 0`) is active before `open_chat_for_contact`
        if switched_nav:
            _restore_nav_slot(pid, main_wid, orig_slot, True)
            switched_nav = False
            orig_slot = None
        nav_check_snap = capture_window(find_wechat_window_by_id(pid, main_wid) or main_win)
        nav_slots = _detect_nav_rail_icon_slots(nav_check_snap.image_1x)
        if len(nav_slots) >= 2 and not nav_slots[0][2]:
            orig_slot = next(((sx, sy) for sx, sy, is_g in nav_slots if is_g), None)
            switched_nav = orig_slot is not None
            with target_window_context(pid, main_wid), passive_click_context():
                click_screen_point(*nav_check_snap.to_screen_point(nav_slots[0][0], nav_slots[0][1]))
            time.sleep(0.32)

        open_res = open_chat_for_contact(chat_name, expected_kind="contact")
        if isinstance(open_res, dict) and open_res.get("error"):
            cands = open_res.get("candidates") or {"contacts": [], "group_chats": []}
            grp_cands = cands.get("group_chats") if isinstance(cands, dict) else []
            if any(
                is_same_chat_name(str(g), chat_name, allow_file_transfer_alias=False)
                for g in (grp_cands or [])
            ):
                raise MomentsError(
                    "chat_type_mismatch",
                    f"{chat_name!r} matched a group chat; Moments albums are only available for individual contacts.",
                    extra={"chat_name": chat_name, "actual_chat_type": "group"},
                )
            err_code = str(open_res.get("error_code") or "chat_not_found")
            err_msg = (
                str(open_res.get("error"))
                if err_code == "ambiguous_chat_match"
                else (
                    f"No exact contact match for {chat_name!r}. "
                    "Select an exact 1-on-1 contact name from `candidates` and retry."
                )
            )
            raise MomentsError(
                err_code,
                err_msg,
                extra={"chat_name": chat_name, "candidates": cands},
            )

        resolved_title = (
            str(open_res["chat_name"]).strip()
            if isinstance(open_res, dict) and open_res.get("chat_name")
            else (open_res.strip() if isinstance(open_res, str) else "")
        )
        eff_chat = (
            chat_name
            if (resolved_title and is_same_chat_name(resolved_title, chat_name, allow_file_transfer_alias=False))
            else (resolved_title or chat_name)
        )
        album_win, album_mode = _open_contact_album_via_open_chat_drawer(pid, main_wid, eff_chat)
        return MomentsSession(
            pid=pid,
            main_wid=main_wid,
            scope="contact",
            resolved_chat_name=eff_chat,
            host_wid=int(album_win["window_id"]),
            pane_x=0.0,
            is_standalone=True,
            album_mode=album_mode,
            orig_nav_slot=orig_slot,
            switched_nav=switched_nav,
            focus_guard=focus_guard,
            self_nickname=init_self_nick,
            self_is_emoji=init_self_emoji,
            docked_rect=album_win.get("docked_rect"),
        )
    except BaseException:
        with uninterruptible_cleanup():
            try:
                _restore_nav_slot(pid, main_wid, orig_slot, switched_nav)
            finally:
                focus_guard.close()
        raise


def _close_moments_aux_window(pid: int, aux_wid: int, main_wid: int) -> None:
    """Close an owned auxiliary `'WeChat (Window)'` or viewer window (`aux_wid != main_wid`)."""
    if aux_wid == main_wid:
        return

    def _gone() -> bool | None:
        return True if find_wechat_window_by_id(pid, aux_wid) is None else None

    live = find_wechat_window_by_id(pid, aux_wid)
    if live is None:
        return

    # Stage 1: direct AXCloseButton press (strictly excluding `main_wid` / `MAIN_WINDOW_TITLES`)
    try:
        ax_app = AXUIElementCreateApplication(pid)
        for ax_w in ax_get(ax_app, kAXWindowsAttribute) or []:
            title = str(ax_get(ax_w, kAXTitleAttribute) or "").strip()
            if title in MAIN_WINDOW_TITLES:
                continue
            pos = axvalue_to_point(ax_get(ax_w, kAXPositionAttribute))
            sz = axvalue_to_size(ax_get(ax_w, kAXSizeAttribute))
            b: Rect = live["bounds"]
            if (
                pos is not None
                and sz is not None
                and abs(pos[0] - b.x) <= 24.0
                and abs(pos[1] - b.y) <= 24.0
                and abs(sz[0] - b.width) <= 24.0
            ):
                close_btn = ax_get(ax_w, kAXCloseButtonAttribute)
                if close_btn is not None:
                    AXUIElementPerformAction(close_btn, kAXPressAction)
                    if poll_until(_gone, timeout=0.45, interval=0.06, sleep_first=True):
                        return
    except Exception:  # noqa: BLE001
        pass

    # Stage 2: `'WeChat (Window)'` tab-bar traffic-light red dot `(26.5, 23.0)`, fallback `(14.0, 14.0)`
    for dx, dy in ((26.5, 23.0), (14.0, 14.0)):
        live = find_wechat_window_by_id(pid, aux_wid)
        if live is None:
            return
        b = live["bounds"]
        with target_window_context(pid, aux_wid), passive_click_context():
            click_screen_point(b.x + dx, b.y + dy)
        if poll_until(_gone, timeout=0.42, interval=0.06, sleep_first=True):
            return

    # Stage 3: routed `Cmd+W`
    if find_wechat_window_by_id(pid, aux_wid) is not None:
        with target_window_context(pid, aux_wid):
            send_key_with_modifiers(KEY_W, Quartz.kCGEventFlagMaskCommand)
        poll_until(_gone, timeout=0.45, interval=0.06, sleep_first=True)


def close_moments_session(session: MomentsSession | None) -> None:
    """Unconditionally clean up any Moments overlays, owned Album window/tab, nav tab, and focus."""
    if session is None:
        return
    guard = session.focus_guard
    session.focus_guard = None
    with uninterruptible_cleanup():
        try:
            with require_foreground_session(
                session.pid,
                reason="cleanup_moments_session",
                allow_hid_input=False,
                activate_on_enter=False,
            ):
                if session.album_mode == "new_window" and session.host_wid != session.main_wid:
                    _close_moments_aux_window(session.pid, session.host_wid, session.main_wid)
                    time.sleep(0.08)
                elif session.album_mode == "reused_tab" and session.host_wid != session.main_wid:
                    live = find_wechat_window_by_id(session.pid, session.host_wid)
                    if live is not None:
                        with target_window_context(session.pid, session.host_wid):
                            send_key_with_modifiers(KEY_W, Quartz.kCGEventFlagMaskCommand)
                        time.sleep(0.12)
                elif session.album_mode == "in_place_moments" and session.host_wid != session.main_wid:
                    for _ in range(3):
                        live_m = find_wechat_window_by_id(session.pid, session.host_wid)
                        if live_m is None:
                            break
                        m_snap = capture_window(live_m)
                        top_b = ocr_region(
                            m_snap,
                            Rect(0.0, 0.0, m_snap.bounds.width, min(135.0, m_snap.bounds.height)),
                        )
                        det_h = locate_details_header_and_back(top_b, m_snap.bounds.width)
                        pin_h = locate_pinned_list_header_and_back(top_b, m_snap.bounds.width)
                        back_pt = (
                            det_h[1]
                            if det_h is not None
                            else (pin_h[1] if pin_h is not None else (26.0, 62.0))
                        )
                        with target_window_context(session.pid, session.host_wid), passive_click_context():
                            click_screen_point(*m_snap.to_screen_point(back_pt[0], back_pt[1]))
                        time.sleep(0.22)
                        if det_h is None and pin_h is None:
                            break
                elif session.album_mode == "docked_panel" and session.host_wid == session.main_wid:
                    for _ in range(2):
                        try:
                            d_snap = session.capture_host()
                        except Exception:  # noqa: BLE001
                            break
                        top_b = ocr_region(
                            d_snap,
                            Rect(0.0, 0.0, d_snap.bounds.width, min(135.0, d_snap.bounds.height)),
                        )
                        det_h = locate_details_header_and_back(top_b, d_snap.bounds.width)
                        pin_h = locate_pinned_list_header_and_back(top_b, d_snap.bounds.width)
                        if det_h is None and pin_h is None:
                            break
                        back_pt = det_h[1] if det_h is not None else pin_h[1]  # type: ignore[index]
                        with target_window_context(session.pid, session.host_wid), passive_click_context():
                            click_screen_point(*d_snap.to_screen_point(back_pt[0], back_pt[1]))
                        time.sleep(0.22)
                _restore_nav_slot(
                    session.pid,
                    session.main_wid,
                    session.orig_nav_slot,
                    session.switched_nav,
                )
                # Restore internal SLPS key-window focus back to `main_wid` after closing `'WeChat (Window)'`
                if (
                    session.host_wid != session.main_wid
                    and session.main_wid > 0
                    and is_routed_backend_available()
                    and is_live_wechat_pid(session.pid)
                ):
                    ensure_slps_key_window(session.pid, session.main_wid)
                invalidate_main_window_cache()
        finally:
            if guard is not None:
                guard.close()


def enter_album_item_details(
    session: MomentsSession,
    album_snap: WindowSnapshot,
    item: ParsedMomentPost,
    *,
    pin_query: str | None = None,
) -> tuple[WindowSnapshot, tuple[float, float]] | None:
    """
    Click `item.detail_click_pt` in a User Personal Moments Album to navigate in-place
    to `Details` (`详情`). Handles intermediate `'My Pinned Posts'` sub-lists when
    clicking a `Pin` tile, and automatically closes/reverts any stray media viewer
    window or newly spawned web article tab if clicking a row did not enter `Details`.
    """
    if item.detail_click_pt is None:
        return None

    pre_all_wids = {
        int(w["window_id"])
        for w in list_all_wechat_cgwindows(session.pid, min_width=40.0, min_height=24.0)
    }
    tabbar_rect = Rect(0.0, 0.0, album_snap.bounds.width, min(46.0, album_snap.bounds.height))
    pre_tab_sig = compute_region_signature(album_snap.image_1x, tabbar_rect, grid_size=(48, 12))

    # Promote `'WeChat (Window)'` via in-process SLPS key routing (keeping user's app frontmost)
    with target_window_context(session.pid, session.host_wid):
        click_screen_point(*album_snap.to_screen_point(*item.detail_click_pt))

    drilled_pinned_sublist = False
    pinned_back_pt: tuple[float, float] = (26.0, 70.0)
    deadline = time.monotonic() + 2.2
    time.sleep(0.26)
    while time.monotonic() < deadline:
        # Check for unexpected stray popup/media-player window
        cur_all = list_all_wechat_cgwindows(
            session.pid, min_width=120.0, min_height=100.0, exclude_window_ids=pre_all_wids
        )
        stray_layer0 = [w for w in cur_all if int(w["layer"]) == 0 and int(w["window_id"]) != session.host_wid]
        if stray_layer0:
            for sw in stray_layer0:
                _close_moments_aux_window(session.pid, int(sw["window_id"]), session.main_wid)
            time.sleep(0.15)
            if drilled_pinned_sublist:
                return_from_details_to_album(session, pinned_back_pt, min_steps=1)
            return None

        cur_snap = session.capture_host()
        top_boxes = ocr_region(cur_snap, Rect(0.0, 0.0, cur_snap.bounds.width, min(140.0, cur_snap.bounds.height)))
        det_hdr = locate_details_header_and_back(top_boxes, cur_snap.bounds.width)
        if det_hdr is not None:
            setattr(session, "_last_detail_back_steps", 2 if drilled_pinned_sublist else 1)
            return (cur_snap, det_hdr[1])

        # Clicking a `Pin` tile opens `'My Pinned Posts'` (`我的置顶`) first; drill into matching sub-row
        pin_hdr = locate_pinned_list_header_and_back(top_boxes, cur_snap.bounds.width)
        if pin_hdr is not None and not drilled_pinned_sublist:
            drilled_pinned_sublist = True
            pinned_back_pt = pin_hdr[1]
            sub_parsed = parse_album_frame(
                cur_snap.image_1x,
                ocr_region_banded(cur_snap),
                owner_name=item.author,
            )
            q_hint = (
                pin_query.strip()
                if (pin_query and pin_query.strip())
                else (item.text.splitlines()[0][:12].strip() if item.text.strip() else None)
            )
            clickable_subs = [sp for sp in sub_parsed.posts if sp.detail_click_pt is not None]
            sub_hit = (
                next(
                    (sp for sp in clickable_subs if moment_matches_filter(sp, query=q_hint)),
                    None,
                )
                if q_hint
                else None
            )
            if sub_hit is None and pin_query:
                return_from_details_to_album(session, pinned_back_pt)
                return None
            if sub_hit is None and clickable_subs:
                idx = min(max(0, item.pin_index), len(clickable_subs) - 1)
                sub_hit = clickable_subs[idx]
            if sub_hit is None or sub_hit.detail_click_pt is None:
                return_from_details_to_album(session, pinned_back_pt)
                return None
            with target_window_context(session.pid, session.host_wid):
                click_screen_point(*cur_snap.to_screen_point(*sub_hit.detail_click_pt))
            deadline = max(deadline, time.monotonic() + 1.4)
            time.sleep(0.28)
            continue

        # Check if clicking a link item spawned a new web tab inside `'WeChat (Window)'`
        cur_tab_sig = compute_region_signature(
            cur_snap.image_1x,
            Rect(0.0, 0.0, cur_snap.bounds.width, min(46.0, cur_snap.bounds.height)),
            grid_size=(48, 12),
        )
        if (
            (time.monotonic() + 0.75 >= deadline)
            and session.album_mode in ("new_window", "reused_tab")
            and session.host_wid != session.main_wid
            and not signatures_match(
                cur_tab_sig, pre_tab_sig, max_mean_diff=0.45, max_channel_diff=18
            )
        ):
            with target_window_context(session.pid, session.host_wid):
                send_key_with_modifiers(KEY_W, Quartz.kCGEventFlagMaskCommand)
            time.sleep(0.25)
            if drilled_pinned_sublist:
                return_from_details_to_album(session, pinned_back_pt)
            return None

        time.sleep(0.16)

    if drilled_pinned_sublist:
        return_from_details_to_album(session, pinned_back_pt)
    return None


def return_from_details_to_album(
    session: MomentsSession,
    back_pt: tuple[float, float] = (26.0, 70.0),
    *,
    min_steps: int | None = None,
) -> WindowSnapshot:
    """
    Click `<` Back in `Details` (`详情`) — and a second time when `enter_album_item_details`
    traversed `'My Pinned Posts'` (`我的置顶`) — until the main Album returns.
    """
    req_steps = min_steps if min_steps is not None else int(getattr(session, "_last_detail_back_steps", 1))
    setattr(session, "_last_detail_back_steps", 1)
    cur_pt = back_pt
    for step_idx in range(max(2, req_steps)):
        snap = session.capture_host()
        with target_window_context(session.pid, session.host_wid):
            click_screen_point(*snap.to_screen_point(cur_pt[0], cur_pt[1]))
        if step_idx + 1 < req_steps:
            time.sleep(0.38)
            mid_snap = session.capture_host()
            mid_top = ocr_region(mid_snap, Rect(0.0, 0.0, mid_snap.bounds.width, min(135.0, mid_snap.bounds.height)))
            pin_h = locate_pinned_list_header_and_back(mid_top, mid_snap.bounds.width)
            if pin_h is not None:
                cur_pt = pin_h[1]
            continue

        def _probe_step() -> tuple[WindowSnapshot, tuple[float, float] | None] | None:
            s = session.capture_host()
            top_b = ocr_region(s, Rect(0.0, 0.0, s.bounds.width, min(135.0, s.bounds.height)))
            if locate_details_header_and_back(top_b, s.bounds.width) is not None:
                return None
            pin_h = locate_pinned_list_header_and_back(top_b, s.bounds.width)
            return (s, pin_h[1] if pin_h is not None else None)

        stepped = poll_until(_probe_step, timeout=1.5, interval=0.14, sleep_first=True)
        if stepped is None:
            return session.capture_host()
        next_snap, next_pin_back = stepped
        if next_pin_back is None:
            return next_snap
        cur_pt = next_pin_back
    return session.capture_host()
