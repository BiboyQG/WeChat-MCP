from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
import shutil
import time
from typing import Any, Callable, Sequence

from . import wechat_accessibility as _wx_ax
from .download_chat_media_utils import (
    MediaCandidate,
    MediaDownloadError,
    MediaTypeFilter,
    ResolvedMediaType,
    _EXPIRED_MODAL_PHRASES,
    _SeenMediaEntry,
    _bubble_visual_sig,
    _close_save_panel_if_present,
    _extract_accepted_candidate,
    _inspect_and_handle_media_modals,
    _make_seen_media_entry,
    _open_candidate_context_menu,
    _same_physical_media_bubble,
    candidate_matches_query,
    check_file_card_size_limit,
    finalize_downloaded_media_file,
)
from .fetch_messages_by_chat_utils import (
    LocatedChatMessage,
    SenderLabel,
    _compute_upward_step_px,
    _compute_upward_step_units,
    _message_area_signature,
    _scroll_down_until_bottom,
    detect_message_bubbles,
    fuse_bubbles_and_ocr_located,
    scroll_to_bottom,
)
from .forwarded_messages_utils import (
    DetectedForwardedCard,
    ForwardedItemKind,
    ForwardedSubMessage,
    MAX_FORWARDED_SCROLLS,
    _PopupRawEntry,
    _close_owned_popup_window,
    _compute_popup_step_px,
    _join_continuation_text,
    _raise_window_by_id,
    _scroll_popup_to_top,
    _sub_messages_match,
    detect_forwarded_card,
    detect_popup_content_area,
    is_standalone_file_metadata_line,
    merge_newer_forwarded_messages_with_map,
    open_forwarded_card_popup,
    parse_popup_frame_entries,
    parse_wechat_file_status,
    parse_wechat_size_to_bytes,
)
from .logging_config import logger
from .operation_monitor import (
    check_cancelled,
    report_progress,
    uninterruptible_cleanup,
)
from .reply_to_messages_by_chat_utils import (
    compute_bubble_nudge_px,
    normalize_quote_query,
)
from .wechat_accessibility import (
    _cluster_and_merge_lines,
    activate_wechat,
    click_screen_point,
    compute_scroll_lines,
    matches_menu_label,
    poll_until,
    post_scroll,
    press_escape,
)
from .wechat_input import require_foreground_session, target_window_context
from .wechat_vision import (
    OCRTextBox,
    Rect,
    WindowSnapshot,
    capture_window,
    compute_region_signature,
    compute_row_profile,
    detect_main_window_layout,
    estimate_vertical_shift,
    find_box_matching_phrases,
    find_main_wechat_window,
    is_aux_preview_window_title,
    is_chat_history_window_title,
    list_wechat_overlay_windows,
    list_wechat_windows,
    ocr_region,
    signatures_match,
)

_PREVIEW_DOWNLOAD_BUTTON_LABELS = frozenset(
    {
        "download",
        "resume download",
        "download again",
        "下载",
        "下載",
        "继续下载",
        "繼續下載",
        "再次下载",
    }
)
_PREVIEW_CANCEL_LABELS = frozenset(
    {"cancel", "pause", "pause download", "取消", "暂停", "暂停下载", "暫停下載"}
)


@dataclass
class OpenedForwardedCardSession:
    """Active `ChatHistoryWindow` stack plus outer main-chat card metadata."""

    pid: int
    main_wid: int
    main_bounds: Rect
    main_title: str
    message_area: Rect
    upward_sign: int
    initial_bottom_sig: bytes
    viewport_moved: bool
    scrolls: int
    outer_sender: SenderLabel
    outer_sender_name: str | None
    outer_card_title: str
    # Stack of `(popup_win_dict, owned_by_us, resolved_title)` from depth 1 -> depth 2
    popup_stack: list[tuple[dict[str, Any], bool, str]]
    focus_guard: ExitStack | None = None


@dataclass
class LocatedPopupSubItem:
    """Concrete visible & unclipped target entry inside the leaf `ChatHistoryWindow`."""

    popup_win: dict[str, Any]
    popup_snap: WindowSnapshot
    content_area: Rect
    raw_entry: _PopupRawEntry
    sub_message: ForwardedSubMessage
    index_path: list[int]
    leaf_title: str


def forwarded_card_matches_query(
    card: DetectedForwardedCard,
    loc_msg: LocatedChatMessage,
    forwarded_query: str | None,
) -> bool:
    """Match `forwarded_query` against outer card title, full preview text, and group `sender_name`."""
    if forwarded_query is None:
        return True
    nq = normalize_quote_query(forwarded_query).casefold()
    if not nq:
        return True
    nq_ns = nq.replace(" ", "")
    haystacks = [
        normalize_quote_query(card.title).casefold(),
        normalize_quote_query(loc_msg.text).casefold(),
    ]
    if loc_msg.sender_name:
        haystacks.append(normalize_quote_query(loc_msg.sender_name).casefold())

    for h in haystacks:
        if not h:
            continue
        if nq in h or (len(nq_ns) >= 2 and nq_ns in h.replace(" ", "")):
            return True
    if len(nq_ns) >= 8:
        raw_lines = [ln.strip() for ln in loc_msg.text.splitlines() if ln.strip()]
        start_idx = min(len(raw_lines), max(1, card.title_line_count))
        preview_lines = raw_lines[start_idx:]
        if preview_lines:
            last_low = " ".join(preview_lines[-1].split()).casefold()
            last_stem = (
                last_low.rstrip(".…").strip()
                if last_low.endswith(("..", "…"))
                else ""
            )
            if last_low in (
                "chat history",
                "group chat history",
                "聊天记录",
                "聊天記錄",
            ) or last_stem.startswith(
                ("chat hist", "group chat hist", "聊天记", "聊天記")
            ):
                preview_lines = preview_lines[:-1]
        for line in preview_lines:
            cand = MediaCandidate(
                bubble_rect=Rect(0.0, 0.0, 200.0, 40.0),
                sender="OTHER",
                inferred_type="file",
                matched_text=line,
            )
            if candidate_matches_query(cand, forwarded_query):
                return True
    return False


def popup_item_matches_query(sub: ForwardedSubMessage, query: str | None) -> bool:
    """Match `query` against a forwarded sub-item's filename, link title/source, or OCR text."""
    if query is None:
        return True
    dummy = MediaCandidate(
        bubble_rect=Rect(0.0, 0.0, 100.0, 60.0),
        sender="OTHER",
        inferred_type="file" if sub.kind == "file" else "image",
        matched_text="\n".join(
            part
            for part in (
                sub.text,
                sub.link_title or "",
                sub.link_source or "",
                sub.forwarded_title or "",
            )
            if part
        )
        or None,
        filename_hint=sub.file_name,
    )
    return candidate_matches_query(dummy, query)


def cleanup_forwarded_session(session: OpenedForwardedCardSession | None) -> None:
    """Close any owned `ChatHistoryWindow` popups in LIFO order and restore main-chat bottom scroll."""
    if session is None:
        return
    pid = session.pid
    main_wid = session.main_wid
    guard = session.focus_guard
    session.focus_guard = None

    with uninterruptible_cleanup():
        try:
            with require_foreground_session(
                pid,
                reason="cleanup_forwarded_popups",
                allow_hid_input=False,
                activate_on_enter=False,
            ):
                for popup_win, owned_by_us, _title in reversed(session.popup_stack):
                    p_wid = int(popup_win["window_id"])
                    try:
                        if owned_by_us:
                            _close_owned_popup_window(pid, p_wid, main_wid, popup_win)
                            time.sleep(0.08)
                        else:
                            main_live = next(
                                (w for w in list_wechat_windows(pid) if w["window_id"] == main_wid),
                                None,
                            )
                            if main_live is not None:
                                _raise_window_by_id(pid, main_live)
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("Best-effort forwarded popup close failed (wid=%s): %s", p_wid, exc)

            if session.viewport_moved or session.scrolls > 0:
                try:
                    cur_win = find_main_wechat_window(pid)
                    cur_snap = capture_window(cur_win)
                    cur_ma = session.message_area
                    if (
                        int(cur_snap.bounds.width) != int(session.main_bounds.width)
                        or int(cur_snap.bounds.height) != int(session.main_bounds.height)
                    ):
                        refreshed = detect_main_window_layout(cur_snap.image_1x)
                        if refreshed.message_area is not None:
                            cur_ma = refreshed.message_area
                    with target_window_context(pid, int(cur_win["window_id"])):
                        _scroll_down_until_bottom(
                            pid,
                            cur_snap,
                            cur_ma,
                            -session.upward_sign,
                            max_rounds=max(18, session.scrolls + 4),
                            min_confirm_rounds=2,
                            target_bottom_sig=session.initial_bottom_sig,
                        )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Best-effort bottom viewport restore failed after forwarded lookup: %s",
                        exc,
                    )
            _wx_ax.invalidate_main_window_cache()
        finally:
            if guard is not None:
                guard.close()


def locate_and_open_outer_forwarded_card(
    *,
    sender: SenderLabel | None,
    forwarded_query: str | None,
    forwarded_occurrence: int,
    error_cls: type[Exception] = MediaDownloadError,
) -> tuple[OpenedForwardedCardSession, WindowSnapshot]:
    """
    Scan main chat newest-to-oldest for the `forwarded_occurrence`-th matching forwarded
    `Chat History` card, center it if clipped, open its `ChatHistoryWindow`, and return
    `(session, initial_popup_snapshot)`.
    """
    pid = activate_wechat()
    snapshot, message_area, upward_sign = scroll_to_bottom(pid)
    initial_bottom_sig = _message_area_signature(snapshot.image_1x, message_area)
    step_px = max(18.0, _compute_upward_step_px(message_area))
    max_scrolls = max(28, min(56, int(round(9600.0 / step_px))))

    scrolls = 0
    zero_shift_scrolls = 0
    last_scroll_stationary = False
    viewport_moved = False
    at_top = False
    at_bottom = True
    matched_cards = 0
    seen_physical: list[_SeenMediaEntry] = []

    focus_guard = ExitStack()
    focus_guard.enter_context(
        require_foreground_session(
            pid,
            reason="forwarded_session_guard",
            allow_hid_input=False,
            activate_on_enter=False,
        )
    )
    session = OpenedForwardedCardSession(
        pid=pid,
        main_wid=snapshot.window_id,
        main_bounds=snapshot.bounds,
        main_title=snapshot.title,
        message_area=message_area,
        upward_sign=upward_sign,
        initial_bottom_sig=initial_bottom_sig,
        viewport_moved=False,
        scrolls=0,
        outer_sender="UNKNOWN",
        outer_sender_name=None,
        outer_card_title="",
        popup_stack=[],
        focus_guard=focus_guard,
    )

    try:
        while True:
            check_cancelled()
            can_scroll_more = (not at_top) and (scrolls < max_scrolls)
            report_progress(
                float(scrolls),
                float(max_scrolls),
                f"Scanning chat history for forwarded bundle ({scrolls} screens scrolled)...",
            )
            bubbles = detect_message_bubbles(snapshot.image_1x, message_area)
            boxes = ocr_region(snapshot, message_area) if bubbles else []
            located = fuse_bubbles_and_ocr_located(
                bubbles,
                boxes,
                message_area,
                drop_top_clipped=False,
                drop_bottom_clipped=viewport_moved,
                image_1x=snapshot.image_1x,
                cg_image=snapshot.cg_image,
            )

            frame_cards: list[tuple[LocatedChatMessage, DetectedForwardedCard]] = []
            for loc in located:
                det = detect_forwarded_card(
                    loc,
                    snapshot.image_1x,
                    message_area,
                    cg_image=snapshot.cg_image,
                )
                if det is not None:
                    frame_cards.append((loc, det))

            skipped_top_clipped = False
            for loc, det in reversed(frame_cards):
                if (
                    can_scroll_more
                    and det.bubble_rect.y <= message_area.y + 4.0
                    and det.bubble_rect.bottom < message_area.bottom - 12.0
                    and det.bubble_rect.height < message_area.height * 0.78
                ):
                    skipped_top_clipped = True
                    continue

                synth_cand = MediaCandidate(
                    bubble_rect=det.bubble_rect,
                    sender=loc.sender,
                    inferred_type="file",
                    matched_text=loc.text,
                    sender_name=loc.sender_name,
                )
                cand_entry = _make_seen_media_entry(
                    snapshot.image_1x, message_area, synth_cand
                )
                if any(
                    _same_physical_media_bubble(
                        cand_entry,
                        entry,
                        message_area,
                        stationary_frame=last_scroll_stationary,
                    )
                    for entry in seen_physical
                ):
                    continue
                seen_physical.append(cand_entry)

                if sender is not None and loc.sender != sender:
                    continue
                if not forwarded_card_matches_query(det, loc, forwarded_query):
                    continue

                matched_cards += 1
                if matched_cards < forwarded_occurrence:
                    continue

                # Nudge if near top/bottom viewport boundary so click lands cleanly.
                nudge_px = compute_bubble_nudge_px(
                    det.bubble_rect,
                    message_area,
                    at_top=at_top and not viewport_moved,
                    at_bottom=at_bottom and not viewport_moved,
                )
                target_det = det
                if abs(nudge_px) >= 4.0:
                    prev_prof = compute_row_profile(snapshot.image_1x, message_area)
                    nudge_units = compute_scroll_lines(
                        abs(nudge_px), min_lines=1, max_lines=24
                    )
                    nudge_sign = upward_sign if nudge_px > 0 else -upward_sign
                    with target_window_context(pid, snapshot.window_id):
                        post_scroll(
                            snapshot.rect_to_screen_center(message_area),
                            nudge_sign * nudge_units,
                        )
                    time.sleep(0.22)
                    next_snap = capture_window(find_main_wechat_window(pid))
                    viewport_moved = True
                    at_bottom = False
                    next_prof = compute_row_profile(next_snap.image_1x, message_area)
                    measured_dy = float(
                        estimate_vertical_shift(
                            prev_prof, next_prof, max_shift_ratio=0.72
                        )
                    )
                    est_dy = measured_dy if abs(measured_dy) >= 2.0 else nudge_px
                    expected_cy = det.bubble_rect.center[1] + est_dy
                    snapshot = next_snap
                    nbubbles = detect_message_bubbles(snapshot.image_1x, message_area)
                    nboxes = ocr_region(snapshot, message_area) if nbubbles else []
                    nloc = fuse_bubbles_and_ocr_located(
                        nbubbles,
                        nboxes,
                        message_area,
                        image_1x=snapshot.image_1x,
                        cg_image=snapshot.cg_image,
                    )
                    best_det: DetectedForwardedCard | None = None
                    best_d = 9999.0
                    for nl in nloc:
                        nd = detect_forwarded_card(
                            nl,
                            snapshot.image_1x,
                            message_area,
                            cg_image=snapshot.cg_image,
                        )
                        if nd is not None and forwarded_card_matches_query(
                            nd, nl, forwarded_query
                        ):
                            d = abs(nd.bubble_rect.center[1] - expected_cy)
                            if d < best_d:
                                best_d = d
                                best_det = nd
                    if best_det is not None:
                        target_det = best_det

                session.viewport_moved = viewport_moved
                session.scrolls = scrolls
                session.outer_sender = loc.sender
                session.outer_sender_name = loc.sender_name
                with require_foreground_session(
                    pid,
                    reason="open_forwarded_popup",
                    allow_hid_input=False,
                    activate_on_enter=False,
                ):
                    found_popup = open_forwarded_card_popup(
                        pid,
                        snapshot.window_id,
                        snapshot,
                        target_det.click_point,
                        target_det.title,
                        ensure_host_front=True,
                    )
                    time.sleep(0.06)
                if found_popup is None:
                    raise error_cls(
                        "forwarded_card_not_found",
                        "Timed out waiting for WeChat forwarded Chat History window to open.",
                    )
                p_win, p_snap, owned = found_popup
                resolved_title = (
                    p_win["title"].strip()
                    if is_chat_history_window_title(p_win["title"])
                    else target_det.title
                )
                session.outer_card_title = resolved_title
                session.popup_stack.append((p_win, owned, resolved_title))
                return (session, p_snap)

            if at_top or scrolls >= max_scrolls:
                break

            prev_prof = compute_row_profile(snapshot.image_1x, message_area)
            prev_sig = _message_area_signature(snapshot.image_1x, message_area)
            step_units = _compute_upward_step_units(message_area)
            with target_window_context(pid, snapshot.window_id):
                post_scroll(
                    snapshot.rect_to_screen_center(message_area),
                    upward_sign * step_units,
                )
            scrolls += 1
            session.scrolls = scrolls
            time.sleep(0.22)

            next_snap = capture_window(find_main_wechat_window(pid))
            if next_snap.image_1x.size != snapshot.image_1x.size:
                new_layout = detect_main_window_layout(next_snap.image_1x)
                if new_layout.message_area is not None:
                    message_area = new_layout.message_area
                    session.message_area = message_area
                    step_px = max(18.0, _compute_upward_step_px(message_area))

            next_prof = compute_row_profile(next_snap.image_1x, message_area)
            shift_dy = estimate_vertical_shift(
                prev_prof, next_prof, max_shift_ratio=0.72
            )
            next_sig = _message_area_signature(next_snap.image_1x, message_area)
            if shift_dy <= 0:
                if signatures_match(next_sig, prev_sig):
                    last_scroll_stationary = True
                    snapshot = next_snap
                    at_top = True
                    if not skipped_top_clipped:
                        break
                else:
                    micro_dy: int | None = None
                    if frame_cards:
                        probe_r = min(
                            (fc[1].bubble_rect for fc in frame_cards),
                            key=lambda r: (r.y <= message_area.y + 4.0, r.bottom),
                        )
                        old_csig = _bubble_visual_sig(snapshot.image_1x, probe_r)
                        for m_dy in range(0, 17):
                            sh_r = Rect(
                                probe_r.x,
                                probe_r.y + float(m_dy),
                                probe_r.width,
                                probe_r.height,
                            )
                            if sh_r.bottom <= message_area.bottom + 4.0 and signatures_match(
                                _bubble_visual_sig(next_snap.image_1x, sh_r),
                                old_csig,
                                max_mean_diff=1.2,
                                max_channel_diff=18,
                            ):
                                micro_dy = m_dy
                                break
                    snapshot = next_snap
                    if micro_dy is not None:
                        last_scroll_stationary = micro_dy == 0
                        if micro_dy > 0:
                            viewport_moved = True
                            session.viewport_moved = True
                            at_bottom = False
                            for entry in seen_physical:
                                entry.y_top += float(micro_dy)
                                entry.y_bot += float(micro_dy)
                        zero_shift_scrolls += 1
                        if zero_shift_scrolls >= 3:
                            at_top = True
                            if not skipped_top_clipped:
                                break
                    else:
                        last_scroll_stationary = False
                        viewport_moved = True
                        session.viewport_moved = True
                        at_bottom = False
                        for entry in seen_physical:
                            entry.y_top += step_px
                            entry.y_bot += step_px
                        zero_shift_scrolls += 1
                        if zero_shift_scrolls >= 8:
                            at_top = True
                            if not skipped_top_clipped:
                                break
            else:
                last_scroll_stationary = False
                zero_shift_scrolls = 0
                viewport_moved = True
                session.viewport_moved = True
                at_bottom = False
                eff_dy = float(shift_dy)
                for entry in seen_physical:
                    entry.y_top += eff_dy
                    entry.y_bot += eff_dy
                snapshot = next_snap

        fq_desc = f" matching {forwarded_query!r}" if forwarded_query else ""
        s_desc = f" from {sender}" if sender else ""
        raise error_cls(
            "forwarded_card_not_found",
            (
                f"Could not find forwarded Chat History card{fq_desc}{s_desc} "
                f"(forwarded_occurrence={forwarded_occurrence}) in recent chat history."
            ),
        )
    except BaseException:
        cleanup_forwarded_session(session)
        raise


def _summarize_available_items(collected: Sequence[ForwardedSubMessage]) -> list[dict[str, Any]]:
    summary: list[dict[str, Any]] = []
    for idx, m in enumerate(collected, start=1):
        eff_kind = m.kind or ("forwarded" if m.is_forwarded else None)
        if eff_kind is None:
            continue
        label = (
            m.file_name
            or m.link_title
            or m.forwarded_title
            or (m.text.splitlines()[0].strip() if m.text else "")
        )
        item_d: dict[str, Any] = {"index": idx, "kind": eff_kind, "sender": m.sender}
        if label:
            item_d["label"] = label[:100]
        if m.file_size:
            item_d["file_size"] = m.file_size
        if m.file_status:
            item_d["file_status"] = m.file_status
        summary.append(item_d)
    return summary


def locate_target_item_in_popup(
    session: OpenedForwardedCardSession,
    initial_psnap: WindowSnapshot,
    *,
    sub_index_path: list[int] | None,
    accept_predicate: Callable[[ForwardedSubMessage], bool],
    query: str | None,
    occurrence: int,
    not_found_code: str,
    wrong_kind_handler: Callable[[int, ForwardedSubMessage], None] | None,
    error_cls: type[Exception],
    depth_prefix: list[int] | None = None,
) -> LocatedPopupSubItem:
    """
    Scroll through the top-of-stack `ChatHistoryWindow` using `parse_popup_frame_entries` +
    `merge_newer_forwarded_messages` DP alignment to locate a target sub-item (or descend
    into a nested `depth=2` forwarded card when `len(sub_index_path) == 2`).
    """
    pid = session.pid
    popup_win, owned_by_us, popup_title = session.popup_stack[-1]
    popup_wid = int(popup_win["window_id"])
    cur_prefix = list(depth_prefix or [])

    psnap = initial_psnap
    with target_window_context(pid, popup_wid):
        content_area = detect_popup_content_area(psnap.image_1x)
        cached_up = _wx_ax._CACHED_UPWARD_SCROLL_SIGN
        raw_up = cached_up if cached_up in (1, -1) else session.upward_sign
        eff_up_sign = raw_up if raw_up in (1, -1) else 1
        if not owned_by_us:
            psnap = _scroll_popup_to_top(
                pid, popup_wid, psnap, content_area, eff_up_sign
            )
            content_area = detect_popup_content_area(psnap.image_1x)

        downward_sign = -eff_up_sign
        polarity_probed = _wx_ax._CACHED_UPWARD_SCROLL_SIGN is not None
        last_size = psnap.image_1x.size
        last_sig: bytes | None = None
        prev_profile: list[Any] | None = None
        cached_image_1x: Any = None
        cached_boxes: list[OCRTextBox] = []
        cached_area = content_area
        cached_initial_sender = "UNKNOWN"
        cached_at_top = True
        last_entry_open = False
        last_open_raw: _PopupRawEntry | None = None
        last_sender = "UNKNOWN"
        moved_any = False
        unchanged = 0
        scrolls = 0

        collected: list[ForwardedSubMessage] = []
        seen_match_indices: set[int] = set()
        want_idx = sub_index_path[0] if sub_index_path else None
        is_intermediate_hop = bool(sub_index_path and len(sub_index_path) > 1)
        vis_to_merged: dict[int, int] = {}
        raw_entries: list[_PopupRawEntry] = []
        frame_subs: list[ForwardedSubMessage] = []

        while True:
            check_cancelled()
            cur_sig = compute_region_signature(
                psnap.image_1x,
                content_area,
                grid_size=(96, 96),
                insets=(10, 6, 24, 6),
            )
            same_frame = signatures_match(cur_sig, last_sig)
            if same_frame:
                unchanged += 1
                cur_profile = prev_profile
            else:
                unchanged = 0
                cur_profile = compute_row_profile(psnap.image_1x, content_area)
                if last_sig is not None:
                    moved_any = True

            at_bottom = same_frame and (not moved_any or unchanged >= 2)
            at_top_frame = not moved_any

            if last_sig is None or not same_frame:
                cached_boxes = ocr_region(psnap, content_area)
                cached_image_1x = psnap.image_1x
                cached_area = content_area
                cached_initial_sender = last_sender
                cached_at_top = at_top_frame

                orphans, raw_entries, body_right = parse_popup_frame_entries(
                    psnap.image_1x,
                    content_area,
                    cached_boxes,
                    initial_sender=last_sender,
                    at_top=at_top_frame,
                    at_bottom=at_bottom,
                )
                frame_subs = [e.to_sub_message() for e in raw_entries]

                if (
                    orphans
                    and collected
                    and last_entry_open
                    and last_open_raw is not None
                ):
                    header_still_visible = any(
                        _sub_messages_match(collected[-1], sub) for sub in frame_subs
                    )
                    if not header_still_visible:
                        prev_tail = (
                            last_open_raw.body_lines[-1]
                            if last_open_raw.body_lines
                            else None
                        )
                        cand_joined = _join_continuation_text(
                            "", orphans, content_area, body_right
                        )
                        cand_compact = "".join(cand_joined.split())
                        from_earlier = bool(cand_compact) and any(
                            cand_compact in "".join(prev_m.text.split())
                            for prev_m in collected[:-1]
                        )
                        if not from_earlier:
                            collected[-1].text = _join_continuation_text(
                                collected[-1].text,
                                orphans,
                                content_area,
                                body_right,
                                prev_tail_box=prev_tail,
                            )

                if frame_subs:
                    collected, _, vis_to_merged = merge_newer_forwarded_messages_with_map(
                        collected, frame_subs
                    )
                    last_raw = raw_entries[-1]
                    last_entry_open = not last_raw.is_closed
                    last_open_raw = last_raw if last_entry_open else None
                    last_sender = last_raw.sender
                else:
                    vis_to_merged = {}
            elif at_bottom and cached_image_1x is not None:
                _, raw_entries, _ = parse_popup_frame_entries(
                    cached_image_1x,
                    cached_area,
                    cached_boxes,
                    initial_sender=cached_initial_sender,
                    at_top=cached_at_top,
                    at_bottom=True,
                )
                frame_subs = [e.to_sub_message() for e in raw_entries]
                if frame_subs:
                    collected, _, vis_to_merged = merge_newer_forwarded_messages_with_map(
                        collected, frame_subs
                    )
                else:
                    vis_to_merged = {}
                last_entry_open = False

            cleaned_acc: list[ForwardedSubMessage] = []
            merged_to_clean_1based: dict[int, int] = {}
            for m_idx, m_obj in enumerate(collected):
                if m_obj.text.strip():
                    cleaned_acc.append(m_obj)
                    merged_to_clean_1based[m_idx] = len(cleaned_acc)

            frame_mapped: list[tuple[int, _PopupRawEntry, ForwardedSubMessage]] = []
            for r_idx, r_entry in enumerate(raw_entries):
                if not r_entry.is_closed and not at_bottom:
                    continue
                m_idx_opt = vis_to_merged.get(r_idx)
                if m_idx_opt is None:
                    continue
                g_one_opt = merged_to_clean_1based.get(m_idx_opt)
                if g_one_opt is not None:
                    frame_mapped.append(
                        (g_one_opt, r_entry, cleaned_acc[g_one_opt - 1])
                    )

            def _ensure_not_bottom_clipped(
                g_idx: int, raw_e: _PopupRawEntry, sub_m: ForwardedSubMessage
            ) -> tuple[WindowSnapshot, Rect, _PopupRawEntry, ForwardedSubMessage] | None:
                eff_rect = raw_e.item_rect or Rect(
                    content_area.x + 68.0,
                    raw_e.body_y0,
                    240.0,
                    max(24.0, raw_e.body_y1 - raw_e.body_y0),
                )
                if at_bottom or eff_rect.bottom <= content_area.bottom - 14.0:
                    return (psnap, content_area, raw_e, sub_m)
                return None

            # Check whether target item is currently visible & unclipped
            chosen: tuple[int, _PopupRawEntry, ForwardedSubMessage] | None = None
            if want_idx is not None:
                hit_pair = next(
                    (t for t in frame_mapped if t[0] == want_idx),
                    None,
                )
                if hit_pair is not None:
                    ready = _ensure_not_bottom_clipped(*hit_pair)
                    if ready is not None:
                        chosen = hit_pair
            else:
                for g_idx, raw_e, sub_m in frame_mapped:
                    if accept_predicate(sub_m) and popup_item_matches_query(
                        sub_m, query
                    ):
                        seen_match_indices.add(g_idx)
                        if len(seen_match_indices) >= occurrence:
                            # Pick the `occurrence`-th sorted global index
                            target_g = sorted(seen_match_indices)[occurrence - 1]
                            if g_idx == target_g:
                                ready = _ensure_not_bottom_clipped(
                                    g_idx, raw_e, sub_m
                                )
                                if ready is not None:
                                    chosen = (g_idx, raw_e, sub_m)
                                    break

            if chosen is not None:
                c_idx, c_raw, c_sub = chosen
                if is_intermediate_hop:
                    if not (c_sub.is_forwarded or c_sub.kind == "forwarded"):
                        raise error_cls(
                            "forwarded_card_not_found",
                            f"Sub-item #{c_idx} inside {popup_title!r} is not a nested forwarded Chat History card.",
                            extra={"sub_index": cur_prefix + [c_idx], "kind": c_sub.kind or "text"},
                        )
                    click_r = c_raw.item_rect or Rect(
                        content_area.x + 70.0,
                        c_raw.body_y0,
                        220.0,
                        max(40.0, c_raw.body_y1 - c_raw.body_y0),
                    )
                    nested_pt = (
                        click_r.x + min(100.0, click_r.width * 0.45),
                        click_r.y + min(42.0, click_r.height * 0.42),
                    )
                    with require_foreground_session(
                        pid,
                        reason="open_nested_forwarded_popup",
                        allow_hid_input=False,
                        activate_on_enter=False,
                    ):
                        nested_found = open_forwarded_card_popup(
                            pid,
                            session.main_wid,
                            psnap,
                            nested_pt,
                            c_sub.forwarded_title or "",
                            ensure_host_front=False,
                        )
                    if nested_found is None:
                        raise error_cls(
                            "forwarded_card_not_found",
                            f"Timed out opening nested forwarded Chat History card at sub_index={cur_prefix + [c_idx]}.",
                        )
                    np_win, np_snap, np_owned = nested_found
                    np_title = (
                        np_win["title"].strip()
                        if is_chat_history_window_title(np_win["title"])
                        else (c_sub.forwarded_title or popup_title)
                    )
                    if int(np_win["window_id"]) != popup_wid:
                        session.popup_stack.append((np_win, np_owned, np_title))
                    else:
                        session.popup_stack[-1] = (
                            np_win,
                            session.popup_stack[-1][1],
                            np_title,
                        )
                    assert sub_index_path is not None
                    return locate_target_item_in_popup(
                        session,
                        np_snap,
                        sub_index_path=sub_index_path[1:],
                        accept_predicate=accept_predicate,
                        query=query,
                        occurrence=occurrence,
                        not_found_code=not_found_code,
                        wrong_kind_handler=wrong_kind_handler,
                        error_cls=error_cls,
                        depth_prefix=cur_prefix + [c_idx],
                    )

                # Leaf verification
                if not accept_predicate(c_sub):
                    if wrong_kind_handler is not None:
                        wrong_kind_handler(c_idx, c_sub)
                if want_idx is not None and query is not None and not popup_item_matches_query(
                    c_sub, query
                ):
                    raise error_cls(
                        not_found_code,
                        (
                            f"Sub-item #{c_idx} inside {popup_title!r} did not match query={query!r} "
                            f"(found {c_sub.file_name or c_sub.link_title or c_sub.text[:80]!r})."
                        ),
                        extra={
                            "forwarded_title": popup_title,
                            "sub_index": cur_prefix + [c_idx],
                            "available_items": _summarize_available_items(cleaned_acc),
                        },
                    )
                return LocatedPopupSubItem(
                    popup_win=popup_win,
                    popup_snap=psnap,
                    content_area=content_area,
                    raw_entry=c_raw,
                    sub_message=c_sub,
                    index_path=cur_prefix + [c_idx],
                    leaf_title=popup_title,
                )

            if at_bottom or scrolls >= MAX_FORWARDED_SCROLLS:
                break

            check_cancelled()
            last_sig = cur_sig
            prev_profile = cur_profile
            step_px = _compute_popup_step_px(content_area)
            # Use a half-step scroll if `want_idx` was already seen clipped near the bottom edge.
            if want_idx is not None and len(cleaned_acc) >= want_idx:
                step_px = max(36.0, step_px * 0.45)
            step_units = compute_scroll_lines(step_px, min_lines=1, max_lines=64)
            post_scroll(
                psnap.rect_to_screen_center(content_area),
                downward_sign * step_units,
            )
            time.sleep(0.18)
            scrolls += 1
            report_progress(
                float(scrolls),
                float(MAX_FORWARDED_SCROLLS),
                f"Scanning forwarded Chat History items ({len(cleaned_acc)} items, {scrolls} screens)...",
            )

            live = next(
                (w for w in list_wechat_windows(pid) if w["window_id"] == popup_wid),
                None,
            )
            if live is None:
                raise error_cls(
                    not_found_code,
                    "Forwarded Chat History window closed unexpectedly while scanning items.",
                )
            psnap = capture_window(live)
            if (
                not polarity_probed
                and scrolls == 1
                and not moved_any
                and cached_boxes
                and max(b.rect.bottom for b in cached_boxes) >= content_area.bottom - 56.0
            ):
                polarity_probed = True
                probe_sig = compute_region_signature(
                    psnap.image_1x,
                    content_area,
                    grid_size=(96, 96),
                    insets=(10, 6, 24, 6),
                )
                if signatures_match(probe_sig, last_sig):
                    p_center = psnap.rect_to_screen_center(content_area)
                    post_scroll(p_center, -downward_sign * step_units)
                    time.sleep(0.18)
                    live2 = next(
                        (w for w in list_wechat_windows(pid) if w["window_id"] == popup_wid),
                        None,
                    )
                    if live2 is not None:
                        snap2 = capture_window(live2)
                        prof2 = compute_row_profile(snap2.image_1x, content_area)
                        dy_alt = (
                            estimate_vertical_shift(
                                cur_profile, prof2, max_shift_ratio=0.72
                            )
                            if cur_profile is not None
                            else 0
                        )
                        if dy_alt < -2:
                            downward_sign = -downward_sign
                            _wx_ax._CACHED_UPWARD_SCROLL_SIGN = -downward_sign
                            session.upward_sign = -downward_sign
                            psnap = snap2
            if psnap.image_1x.size != last_size:
                last_size = psnap.image_1x.size
                content_area = detect_popup_content_area(psnap.image_1x)
                cached_boxes = []

        avail = _summarize_available_items(
            [m for m in collected if m.text.strip()]
        )
        q_desc = f" matching {query!r}" if query else ""
        idx_desc = f" at sub_index={cur_prefix + [want_idx]}" if want_idx is not None else ""
        raise error_cls(
            not_found_code,
            f"Could not find matching target item{idx_desc}{q_desc} inside forwarded {popup_title!r}.",
            extra={
                "forwarded_title": popup_title,
                "available_items": avail,
            },
        )


def _trigger_forwarded_file_download_via_preview(
    pid: int,
    main_wid: int,
    popup_win: dict[str, Any],
    popup_snap: WindowSnapshot,
    card_rect: Rect,
    sub_msg: ForwardedSubMessage,
    pre_window_ids: set[int],
    max_size_mb: float,
) -> WindowSnapshot:
    """
    Trigger download of a `Not Downloaded` file card inside `ChatHistoryWindow` by
    left-clicking it (handling WeChat's self-activating `'WeChat (Window)'` preview /
    landing page), immediately restoring frontmost focus while polling `ChatHistoryWindow`
    in the background until download completes, then closing `'WeChat (Window)'`.
    """
    popup_wid = int(popup_win["window_id"])
    click_lx = card_rect.x + min(68.0, max(18.0, (card_rect.width - 56.0) * 0.42))
    click_ly = card_rect.y + max(14.0, min(card_rect.height - 14.0, card_rect.height * 0.45))
    click_sx, click_sy = popup_snap.to_screen_point(click_lx, click_ly)

    before_wins = list_wechat_windows(pid)
    before_wids = {w["window_id"] for w in before_wins}
    pre_preview_sigs: dict[int, bytes] = {}
    for bw in before_wins:
        bwid = int(bw["window_id"])
        if bwid not in (main_wid, popup_wid) and is_aux_preview_window_title(bw["title"]):
            try:
                bs = capture_window(bw)
                pre_preview_sigs[bwid] = compute_region_signature(
                    bs.image_1x,
                    Rect(0.0, 0.0, float(bs.image_1x.width), float(bs.image_1x.height)),
                    grid_size=(32, 32),
                )
            except Exception:  # noqa: BLE001
                pre_preview_sigs[bwid] = b""

    preview_win: dict[str, Any] | None = None
    preview_owned = False

    try:
        # Guard self-activating 'WeChat (Window)' creation and release focus right after setup.
        with require_foreground_session(
            pid,
            reason="forwarded_file_preview",
            allow_hid_input=False,
            activate_on_enter=False,
        ):
            with target_window_context(pid, popup_wid):
                click_screen_point(click_sx, click_sy)

            def _probe_preview_or_modal() -> tuple[str, dict[str, Any] | None, bool] | None:
                modal_st = _inspect_and_handle_media_modals(pid, pre_window_ids)
                if modal_st in ("expired", "download_failed", "security_blocked"):
                    return (modal_st, None, False)
                for w in list_wechat_windows(pid):
                    wid = int(w["window_id"])
                    if wid in (main_wid, popup_wid):
                        continue
                    if wid not in before_wids:
                        if is_aux_preview_window_title(w["title"]) or (
                            w["bounds"].width >= 320.0 and w["bounds"].height >= 260.0
                        ):
                            return ("preview", w, True)
                    elif wid in pre_preview_sigs:
                        old_s = pre_preview_sigs[wid]
                        ws = capture_window(w)
                        new_s = compute_region_signature(
                            ws.image_1x,
                            Rect(0.0, 0.0, float(ws.image_1x.width), float(ws.image_1x.height)),
                            grid_size=(32, 32),
                        )
                        if not old_s or not signatures_match(
                            new_s, old_s, max_mean_diff=0.5, max_channel_diff=24
                        ):
                            return ("preview", w, False)
                return None

            opened = poll_until(
                _probe_preview_or_modal, timeout=2.6, interval=0.10, sleep_first=True
            )
            if opened is not None:
                kind_st, p_win, is_owned = opened
                if kind_st == "expired":
                    raise MediaDownloadError(
                        "media_expired",
                        "Target forwarded file has expired or been cleared in WeChat.",
                    )
                if kind_st in ("download_failed", "security_blocked"):
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "WeChat reported that downloading this forwarded file failed or was blocked.",
                        extra={"stage": "file_preview"},
                    )
                preview_win = p_win
                preview_owned = is_owned

            if preview_win is not None:
                time.sleep(0.35)
                p_snap = capture_window(preview_win)
                p_boxes = ocr_region(p_snap)
                if find_box_matching_phrases(p_boxes, _EXPIRED_MODAL_PHRASES) is not None:
                    raise MediaDownloadError(
                        "media_expired",
                        "Target forwarded file has expired or been cleared in WeChat.",
                    )
                dl_btns = [
                    b
                    for b in p_boxes
                    if matches_menu_label(b.text, _PREVIEW_DOWNLOAD_BUTTON_LABELS)
                    and b.rect.y >= 64.0
                ]
                if dl_btns:
                    # Only inspect landing-page size text when an explicit Download page is shown.
                    if sub_msg.file_size is None:
                        p_text = "\n".join(b.text for b in p_boxes if b.text)
                        check_file_card_size_limit(
                            p_text,
                            sub_msg.file_name,
                            max_size_mb,
                            explicit_status="not_downloaded",
                        )
                    with target_window_context(pid, int(preview_win["window_id"])):
                        click_screen_point(*p_snap.rect_to_screen_center(dl_btns[0].rect))
                    time.sleep(0.25)

        # User's frontmost app is now restored; poll `ChatHistoryWindow` in pure background!
        _, est_bytes = parse_wechat_size_to_bytes(sub_msg.file_size)
        est_mb = (est_bytes / (1024 * 1024)) if est_bytes else 5.0
        wait_budget = min(180.0, max(20.0, 18.0 + est_mb * 1.5))
        deadline = time.monotonic() + wait_budget
        stable_downloaded_ticks = 0
        last_card_sig: bytes | None = None

        while time.monotonic() < deadline:
            modal_st = _inspect_and_handle_media_modals(pid, pre_window_ids)
            if modal_st == "expired":
                raise MediaDownloadError(
                    "media_expired",
                    "Target forwarded file has expired or been cleared in WeChat.",
                )
            if modal_st == "download_failed":
                raise MediaDownloadError(
                    "media_extract_failed",
                    "WeChat failed to download the forwarded file.",
                    extra={"stage": "download"},
                )

            live_popup = next(
                (w for w in list_wechat_windows(pid) if w["window_id"] == popup_wid),
                None,
            )
            if live_popup is None:
                raise MediaDownloadError(
                    "media_extract_failed",
                    "Forwarded Chat History window closed while waiting for file download.",
                    extra={"stage": "popup_closed"},
                )
            cur_psnap = capture_window(live_popup)
            pad_rect = Rect(
                max(0.0, card_rect.x - 4.0),
                max(0.0, card_rect.y - 4.0),
                card_rect.width + 12.0,
                card_rect.height + 12.0,
            ).clamp(float(cur_psnap.image_1x.width), float(cur_psnap.image_1x.height))
            card_boxes = [
                b
                for b in ocr_region(cur_psnap, pad_rect)
                if b.text and pad_rect.contains_point(*b.rect.center)
            ]
            left_boxes = [
                b for b in card_boxes if b.rect.x < card_rect.right - 56.0
            ] or card_boxes
            merged_card_lines = (
                _cluster_and_merge_lines(left_boxes, cy_tolerance=6.5, max_gap=22.0)
                if left_boxes
                else []
            )
            merged_card_lines.sort(key=lambda b: (b.rect.y, b.rect.x))
            norm_fname = (sub_msg.file_name or "").strip().casefold()
            poll_statuses: list[str] = []
            for idx_cl, cl_box in enumerate(merged_card_lines):
                cl_txt = cl_box.text.strip()
                if len(merged_card_lines) >= 2 and (
                    idx_cl == 0 or (norm_fname and cl_txt.casefold() == norm_fname)
                ):
                    continue
                if not is_standalone_file_metadata_line(cl_txt):
                    continue
                _, cl_sz_b = parse_wechat_size_to_bytes(cl_txt)
                st_cl = parse_wechat_file_status(cl_txt, has_size=(cl_sz_b is not None))
                if st_cl is not None:
                    poll_statuses.append(st_cl)
            st_prio = {"expired": 4, "not_downloaded": 3, "downloading": 2, "downloaded": 1}
            cur_status = (
                max(poll_statuses, key=lambda s: st_prio.get(s, 0))
                if poll_statuses
                else None
            )
            if cur_status == "expired":
                raise MediaDownloadError(
                    "media_expired",
                    "Target forwarded file has expired or been cleared in WeChat.",
                )
            cur_sig = compute_region_signature(
                cur_psnap.image_1x, pad_rect, grid_size=(32, 16), insets=(2, 2, 2, 2)
            )
            if cur_status == "downloaded":
                if last_card_sig is not None and signatures_match(
                    cur_sig, last_card_sig, max_mean_diff=1.0, max_channel_diff=16
                ):
                    stable_downloaded_ticks += 1
                    if stable_downloaded_ticks >= 1:
                        return cur_psnap
                else:
                    stable_downloaded_ticks = 0
                last_card_sig = cur_sig
            else:
                stable_downloaded_ticks = 0
                last_card_sig = None
            time.sleep(0.45)

        # Timed out: best-effort cancel inside preview window before closing it.
        if preview_win is not None:
            try:
                live_prev = next(
                    (
                        w
                        for w in list_wechat_windows(pid)
                        if w["window_id"] == int(preview_win["window_id"])
                    ),
                    None,
                )
                if live_prev is not None:
                    pv_snap = capture_window(live_prev)
                    pv_boxes = ocr_region(pv_snap)
                    cancel_btns = [
                        b
                        for b in pv_boxes
                        if matches_menu_label(b.text, _PREVIEW_CANCEL_LABELS)
                    ]
                    if cancel_btns:
                        with target_window_context(pid, int(live_prev["window_id"])):
                            click_screen_point(
                                *pv_snap.rect_to_screen_center(cancel_btns[0].rect)
                            )
                            time.sleep(0.15)
            except Exception:  # noqa: BLE001
                pass

        raise MediaDownloadError(
            "media_download_timeout",
            f"Forwarded file download did not finish within {wait_budget:.0f} seconds.",
            extra={"download_may_continue": True},
        )
    finally:
        if preview_win is not None and preview_owned:
            try:
                with require_foreground_session(
                    pid,
                    reason="close_forwarded_file_preview",
                    allow_hid_input=False,
                    activate_on_enter=False,
                ):
                    _close_owned_popup_window(
                        pid,
                        int(preview_win["window_id"]),
                        main_wid,
                        preview_win,
                    )
                time.sleep(0.15)
            except Exception:  # noqa: BLE001
                pass


def download_forwarded_media_from_open_chat(
    resolved_chat: str,
    *,
    output_dir: Path,
    query: str | None = None,
    media_type: MediaTypeFilter = "any",
    sender: SenderLabel | None = None,
    occurrence: int = 1,
    forwarded_query: str | None = None,
    forwarded_occurrence: int = 1,
    sub_index_path: list[int] | None = None,
    max_size_mb: float = 100.0,
    staging_root: Path | None = None,
    pasteboard: Any | None = None,
) -> dict[str, Any]:
    """
    Open a matched forwarded `Chat History` card (`depth <= 2`) in the open chat,
    locate the target image or file sub-item, download/extract it to `output_dir`,
    and clean up all auxiliary windows and focus state unconditionally.
    """
    pid = activate_wechat()
    pre_overlay_ids = {
        w["window_id"]
        for w in list_wechat_overlay_windows(pid, min_width=40.0, min_height=24.0)
    }
    pre_window_ids = {
        w["window_id"] for w in list_wechat_windows(pid)
    } | pre_overlay_ids

    session: OpenedForwardedCardSession | None = None
    stage_dir: Path | None = None

    def _accept_sub(sub: ForwardedSubMessage) -> bool:
        if media_type == "image":
            return sub.kind == "image"
        if media_type == "file":
            return sub.kind == "file"
        return sub.kind in ("image", "file")

    def _on_wrong_kind(idx_1: int, sub: ForwardedSubMessage) -> None:
        eff_k: ForwardedItemKind | str = sub.kind or (
            "forwarded" if sub.is_forwarded else "text"
        )
        if eff_k == "link":
            raise MediaDownloadError(
                "media_not_downloadable",
                (
                    f"Forwarded sub-item #{idx_1} is a rich link card ({sub.link_title or sub.text!r}); "
                    "call `read_chat_link` to extract its URL and article content."
                ),
                extra={"sub_index": idx_1, "kind": "link"},
            )
        if media_type != "any" and eff_k in ("image", "file"):
            raise MediaDownloadError(
                "forwarded_item_not_found",
                f"Forwarded sub-item #{idx_1} has kind={eff_k!r}, which does not match media_type={media_type!r}.",
                extra={"sub_index": idx_1, "kind": eff_k},
            )
        raise MediaDownloadError(
            "media_not_downloadable",
            f"Forwarded sub-item #{idx_1} has kind={eff_k!r} and is not a downloadable image or file.",
            extra={"sub_index": idx_1, "kind": eff_k},
        )

    try:
        session, initial_psnap = locate_and_open_outer_forwarded_card(
            sender=sender,
            forwarded_query=forwarded_query,
            forwarded_occurrence=forwarded_occurrence,
            error_cls=MediaDownloadError,
        )
        all_popup_wids = {int(pw["window_id"]) for pw, _, _ in session.popup_stack}
        located = locate_target_item_in_popup(
            session,
            initial_psnap,
            sub_index_path=sub_index_path,
            accept_predicate=_accept_sub,
            query=query,
            occurrence=occurrence,
            not_found_code="forwarded_item_not_found",
            wrong_kind_handler=_on_wrong_kind,
            error_cls=MediaDownloadError,
        )
        for pw, _, _ in session.popup_stack:
            all_popup_wids.add(int(pw["window_id"]))

        sub_m = located.sub_message
        popup_win = located.popup_win
        popup_wid = int(popup_win["window_id"])
        psnap = located.popup_snap
        content_area = located.content_area

        # Zero-click pre-checks for expired or oversized undownloaded files!
        if sub_m.kind == "file":
            if sub_m.file_status == "expired":
                raise MediaDownloadError(
                    "media_expired",
                    f"Forwarded file {sub_m.file_name or ''!r} has expired or been cleared in WeChat.",
                )
            check_file_card_size_limit(
                sub_m.text,
                sub_m.file_name,
                max_size_mb,
                explicit_size=sub_m.file_size,
                explicit_status=sub_m.file_status,
            )

        target_rect = located.raw_entry.item_rect or Rect(
            content_area.x + 70.0,
            located.raw_entry.body_y0,
            242.0,
            max(48.0, located.raw_entry.body_y1 - located.raw_entry.body_y0),
        )
        inferred_t: ResolvedMediaType = "file" if sub_m.kind == "file" else "image"
        cand = MediaCandidate(
            bubble_rect=target_rect,
            sender=session.outer_sender,
            inferred_type=inferred_t,
            matched_text=sub_m.text or None,
            filename_hint=sub_m.file_name,
            line_boxes=tuple(located.raw_entry.body_lines),
            sender_name=session.outer_sender_name,
            is_expired_card=(sub_m.file_status == "expired"),
        )

        eff_pre_overlay_ids = pre_overlay_ids | all_popup_wids
        eff_pre_win_ids = pre_window_ids | all_popup_wids
        with target_window_context(pid, popup_wid):
            verdict = _open_candidate_context_menu(
                pid,
                psnap,
                content_area,
                cand,
                eff_pre_overlay_ids,
                host_window_id=popup_wid,
            )
            if not verdict.menu_detected:
                raise MediaDownloadError(
                    "media_extract_failed",
                    "Failed to open right-click context menu on forwarded media item.",
                    extra={"stage": "context_menu"},
                )

            if not verdict.accepted and sub_m.kind == "file":
                # Undownloaded file cards inside ChatHistoryWindow only expose ['Forward...'] on right-click.
                press_escape()
                time.sleep(0.12)
                check_file_card_size_limit(
                    sub_m.text,
                    sub_m.file_name,
                    max_size_mb,
                    explicit_size=sub_m.file_size,
                    explicit_status="not_downloaded",
                )
                psnap = _trigger_forwarded_file_download_via_preview(
                    pid,
                    session.main_wid,
                    popup_win,
                    psnap,
                    target_rect,
                    sub_m,
                    eff_pre_win_ids,
                    max_size_mb,
                )
                verdict = _open_candidate_context_menu(
                    pid,
                    psnap,
                    content_area,
                    cand,
                    eff_pre_overlay_ids,
                    host_window_id=popup_wid,
                )
                if not verdict.menu_detected or not verdict.accepted:
                    if verdict.menu_detected:
                        press_escape()
                    raise MediaDownloadError(
                        "media_extract_failed",
                        "Context menu on forwarded file card still lacked Save as / Copy after download.",
                        extra={"stage": "context_menu"},
                    )
            elif not verdict.accepted:
                press_escape()
                raise MediaDownloadError(
                    "media_not_downloadable",
                    f"Forwarded item could not be downloaded (reject_reason={verdict.reject_reason!r}).",
                    extra={"reject_reason": verdict.reject_reason},
                )

            assert verdict.resolved_type is not None
            if (
                verdict.resolved_type == "file"
                and verdict.save_as_point is None
                and (
                    verdict.download_to_point is not None
                    or verdict.download_point is not None
                    or verdict.pause_download_point is not None
                )
            ):
                try:
                    check_file_card_size_limit(
                        sub_m.text,
                        sub_m.file_name,
                        max_size_mb,
                        explicit_size=sub_m.file_size,
                        explicit_status="not_downloaded",
                    )
                except MediaDownloadError:
                    press_escape()
                    time.sleep(0.08)
                    raise
            if media_type != "any" and verdict.resolved_type != media_type:
                press_escape()
                raise MediaDownloadError(
                    "forwarded_item_not_found",
                    f"Forwarded item resolved to media_type={verdict.resolved_type!r}, expected {media_type!r}.",
                )

            extracted, stage_dir = _extract_accepted_candidate(
                pid,
                psnap,
                content_area,
                cand,
                verdict,
                output_dir=output_dir,
                pre_overlay_ids=eff_pre_overlay_ids,
                pre_window_ids=eff_pre_win_ids,
                staging_root=staging_root,
                pasteboard=pasteboard,
                host_window_id=popup_wid,
            )

        file_meta = finalize_downloaded_media_file(
            extracted,
            output_dir=output_dir,
            resolved_type=verdict.resolved_type,
        )
        out_sub_idx: int | list[int] = (
            located.index_path[0]
            if len(located.index_path) == 1
            else list(located.index_path)
        )
        payload: dict[str, Any] = {
            "ok": True,
            "chat_name": resolved_chat,
            "saved_path": file_meta["saved_path"],
            "filename": file_meta["filename"],
            "media_type": file_meta["media_type"],
            "mime_type": file_meta["mime_type"],
            "size_bytes": file_meta["size_bytes"],
            "sender": session.outer_sender,
            "matched_text": sub_m.text or None,
            "forwarded_title": located.leaf_title,
            "sub_index": out_sub_idx,
            "sub_sender": sub_m.sender,
            "sub_time": sub_m.time,
        }
        if session.outer_sender == "OTHER" and session.outer_sender_name:
            payload["sender_name"] = session.outer_sender_name
        if "width" in file_meta and "height" in file_meta:
            payload["width"] = file_meta["width"]
            payload["height"] = file_meta["height"]
        if "original_filename" in file_meta:
            payload["original_filename"] = file_meta["original_filename"]
        return payload
    finally:
        _close_save_panel_if_present()
        try:
            cur_popups = (
                {int(pw["window_id"]) for pw, _, _ in session.popup_stack}
                if session is not None
                else set()
            )
            rem_overlays = list_wechat_overlay_windows(
                pid,
                min_width=40.0,
                min_height=24.0,
                include_aux_layer0=False,
                exclude_window_ids=pre_overlay_ids | cur_popups,
            )
            if rem_overlays:
                press_escape()
                time.sleep(0.10)
        except Exception:  # noqa: BLE001
            pass
        if stage_dir is not None:
            shutil.rmtree(stage_dir, ignore_errors=True)
        cleanup_forwarded_session(session)
