from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
import re
import time
from typing import Any

from .moments_navigation import (
    MomentsSession,
    close_moments_session,
    enter_album_item_details,
    get_or_probe_self_identity,
    open_moments_session,
    record_self_identity,
    return_from_details_to_album,
    rewind_moments_to_top,
)
from .moments_vision import (
    InteractMomentRequest,
    MomentsError,
    ParsedMomentComment,
    ParsedMomentPost,
    ReadMomentsRequest,
    _lines_fuzzy_same,
    detect_moments_column_span,
    find_delete_comment_boxes,
    find_moments_dots_pills,
    has_delete_comment_prompt,
    locate_inline_comment_composer,
    match_target_comment,
    merge_headless_tail_into_post,
    moment_matches_filter,
    parse_action_popover_pill,
    parse_album_frame,
    parse_details_overflow_comments,
    parse_timeline_or_details_frame,
)
from .operation_monitor import (
    check_cancelled,
    current_monitor,
    report_progress,
    uninterruptible_cleanup,
)
from .wechat_accessibility import (
    click_screen_point,
    compute_scroll_lines,
    paste_text,
    poll_until,
    post_scroll,
    press_escape,
)
from .wechat_input import (
    passive_click_context,
    require_foreground_session,
    target_window_context,
    type_routed_unicode_text,
)
from .wechat_vision import (
    Rect,
    WindowSnapshot,
    capture_window,
    compute_region_signature,
    compute_row_profile,
    estimate_vertical_shift,
    list_all_wechat_cgwindows,
    list_wechat_overlay_windows,
    ocr_region,
    ocr_region_banded,
    signatures_match,
)


@dataclass
class _SeenPostTrack:
    y_top: float
    y_bot: float
    post: ParsedMomentPost
    album_post: ParsedMomentPost | None = None


def _scroll_region_for_session(session: MomentsSession, snap: WindowSnapshot) -> Rect:
    x0 = session.pane_x + 12.0
    p_right = session.effective_pane_right(snap)
    # Exclude the rightmost 36pt so transient macOS overlay scrollbars never pollute stationary checks
    w = max(160.0, p_right - x0 - 36.0)
    return Rect(x0, 84.0, w, max(180.0, snap.bounds.height - 96.0))


def _is_scroll_stationary(prev_sig: bytes, next_sig: bytes, shift_dy: int) -> bool:
    """
    Detect a 0px boundary scroll even when macOS fades an overlay scrollbar or cursor
    hover highlight (`shift_dy == 0` with small mean signature delta).
    """
    if signatures_match(next_sig, prev_sig):
        return True
    return shift_dy == 0 and signatures_match(
        next_sig, prev_sig, max_mean_diff=0.45, max_channel_diff=24
    )


def _scroll_cursor_for_session(session: MomentsSession, snap: WindowSnapshot) -> tuple[float, float]:
    sr = _scroll_region_for_session(session, snap)
    ly = min(snap.bounds.height - 48.0, max(sr.y + 80.0, snap.bounds.height * 0.68))
    return snap.to_screen_point(sr.center[0], ly)


def _core_text_key(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", s).casefold()[:48]


def _same_moment_identity(a: ParsedMomentPost, b: ParsedMomentPost, *, is_album: bool) -> bool:
    if a.author != b.author or a.author_is_emoji != b.author_is_emoji:
        return False
    partial = (not is_album) and ((not a.bottom_complete) or (not b.bottom_complete))
    ca = _core_text_key(a.text)
    cb = _core_text_key(b.text)
    sa = _core_text_key(a.shared_title or "")
    sb = _core_text_key(b.shared_title or "")
    text_matched = False
    if ca or cb:
        if not ca or not cb:
            # Allow Album Level-1 textless `Pin` photo/video tile to match its captioned chronological row via thumbnail signature
            if (
                is_album
                and a.pinned != b.pinned
                and a.media_type in ("image", "video")
                and a.media_type == b.media_type
                and ((a.pinned and not ca) or (b.pinned and not cb))
                and a.visual_sig
                and b.visual_sig
            ):
                return signatures_match(a.visual_sig, b.visual_sig, max_mean_diff=12.0, max_channel_diff=52)
            if (
                partial
                and (
                    (not ca and not a.bottom_complete and (a.card_bottom - a.card_top) <= 72.0)
                    or (not cb and not b.bottom_complete and (b.card_bottom - b.card_top) <= 72.0)
                )
            ):
                text_matched = True
            else:
                return False
        elif ca == cb or (min(len(ca), len(cb)) >= 10 and (ca.startswith(cb[:14]) or cb.startswith(ca[:14]))):
            text_matched = True
        elif min(len(ca), len(cb)) >= 8 and SequenceMatcher(None, ca, cb).ratio() >= 0.86:
            text_matched = True
        elif partial and min(len(ca), len(cb)) >= 2 and (
            (not a.bottom_complete and len(ca) <= len(cb) and cb.startswith(ca))
            or (not b.bottom_complete and len(cb) <= len(ca) and ca.startswith(cb))
        ):
            text_matched = True
        else:
            return False
    if sa or sb:
        if not sa or not sb:
            if not (
                partial
                and text_matched
                and ((not sa and not a.bottom_complete) or (not sb and not b.bottom_complete))
            ):
                return False
        elif sa != sb and not (min(len(sa), len(sb)) >= 8 and SequenceMatcher(None, sa, sb).ratio() >= 0.86):
            return False
        else:
            text_matched = True
    if not is_album and not text_matched and a.time and b.time and a.time.casefold() != b.time.casefold():
        return False
    if not ca and not sa and a.visual_sig and b.visual_sig:
        return signatures_match(a.visual_sig, b.visual_sig, max_mean_diff=10.0, max_channel_diff=48)
    return bool(text_matched or (a.time and a.time == b.time and a.media_type == b.media_type))


def _enrich_post_from_details(
    session: MomentsSession,
    det_snap: WindowSnapshot,
    base_item: ParsedMomentPost,
    up_sign: int,
    *,
    scroll_comments: bool = True,
    stop_when: Callable[[list[ParsedMomentComment], float], bool] | None = None,
) -> tuple[ParsedMomentPost, WindowSnapshot]:
    """Parse full caption, exact timestamp, `likes`, and `comments` inside `Details` (`详情`)."""
    snap = det_snap
    boxes = ocr_region_banded(snap)
    parsed = parse_timeline_or_details_frame(
        snap.image_1x,
        boxes,
        pane_x=0.0,
        is_details=True,
        at_bottom=True,
        self_nickname=session.self_nickname,
    )
    if not parsed.posts:
        return (base_item, snap)

    det_post = parsed.posts[0]
    # If `Details` comments reach near the bottom edge, optionally scroll up to 2 steps to collect overflow comments
    if scroll_comments:
        sr = _scroll_region_for_session(session, snap)
        scroll_pt = _scroll_cursor_for_session(session, snap)
        existing_keys = {(c.author, c.reply_to, c.text): c for c in det_post.comments}
        for _ in range(2):
            if stop_when is not None and stop_when(det_post.comments, snap.bounds.height):
                break
            if not det_post.comments or det_post.comments[-1].row_rect.bottom < snap.bounds.height - 42.0:
                break
            prev_sig = compute_region_signature(snap.image_1x, sr, grid_size=(48, 48))
            units = compute_scroll_lines(max(120.0, sr.height * 0.40), min_lines=3, max_lines=22)
            with target_window_context(session.pid, session.host_wid):
                post_scroll(scroll_pt, -up_sign * units)
            time.sleep(0.24)
            next_snap = session.capture_host()
            next_sig = compute_region_signature(next_snap.image_1x, sr, grid_size=(48, 48))
            if signatures_match(next_sig, prev_sig):
                break
            snap = next_snap
            more_boxes = ocr_region_banded(snap)
            more_parsed = parse_timeline_or_details_frame(
                snap.image_1x,
                more_boxes,
                pane_x=0.0,
                is_details=True,
                at_bottom=True,
                self_nickname=session.self_nickname,
            )
            overflow_cmts = (
                more_parsed.posts[0].comments
                if (more_parsed.posts and more_parsed.posts[0].dots_rect is not None)
                else parse_details_overflow_comments(
                    snap.image_1x, more_boxes, pane_x=0.0, self_nickname=session.self_nickname
                )
            )
            if more_parsed.posts and more_parsed.posts[0].dots_rect is not None:
                det_post.dots_rect = more_parsed.posts[0].dots_rect
            for c in overflow_cmts:
                key = (c.author, c.reply_to, c.text)
                if key not in existing_keys:
                    c.comment_index = len(det_post.comments) + 1
                    det_post.comments.append(c)
                    existing_keys[key] = c
                else:
                    existing_keys[key].row_rect = c.row_rect
                    existing_keys[key].colon_x = c.colon_x

    if not det_post.author and base_item.author:
        det_post.author = base_item.author
        det_post.author_is_emoji = base_item.author_is_emoji
    elif det_post.author and re.search(r"[\w\u4e00-\u9fff]", det_post.author):
        det_post.author_is_emoji = False
    det_post.pinned = base_item.pinned
    det_post.pin_index = base_item.pin_index
    det_post.location = det_post.location or base_item.location
    if not det_post.text and base_item.text and (not base_item.pinned or base_item.media_type == "none"):
        det_post.text = base_item.text
    det_post.interactions_loaded = True
    return (det_post, snap)


def _read_timeline_moments(
    session: MomentsSession,
    req: ReadMomentsRequest,
    initial_snap: WindowSnapshot,
    up_sign: int,
) -> tuple[list[ParsedMomentPost], bool]:
    snap = initial_snap
    target_total = req.offset + req.limit + 1
    max_scrolls = max(12, min(48, (req.offset + req.limit) * 3 + 6))

    collected: list[ParsedMomentPost] = []
    seen_tracks: list[_SeenPostTrack] = []
    pending_post: ParsedMomentPost | None = None
    stationary_steps = 0
    at_bottom = False

    def _register_complete_post(post: ParsedMomentPost) -> None:
        for tr in seen_tracks:
            same_auth = tr.post.author == post.author and tr.post.author_is_emoji == post.author_is_emoji
            overlap_y = min(tr.y_bot, post.card_bottom) - max(tr.y_top, post.card_top)
            min_h = max(1.0, min(tr.y_bot - tr.y_top, post.card_bottom - post.card_top))
            if (
                (same_auth and (abs(tr.y_top - post.card_top) <= 32.0 or (overlap_y / min_h) >= 0.52))
                or _same_moment_identity(tr.post, post, is_album=False)
            ):
                if len(post.comments) > len(tr.post.comments) or len(post.likes) > len(tr.post.likes) or len(post.text) > len(tr.post.text):
                    tr.post.text = post.text or tr.post.text
                    tr.post.likes = post.likes or tr.post.likes
                    tr.post.comments = post.comments or tr.post.comments
                    tr.post.time = post.time or tr.post.time
                    tr.post.interactions_loaded = tr.post.interactions_loaded or post.interactions_loaded
                tr.y_top = post.card_top
                tr.y_bot = post.card_bottom
                return
        if not req.include_interactions:
            post.interactions_loaded = False
            post.likes = []
            post.comments = []
        collected.append(post)
        seen_tracks.append(_SeenPostTrack(post.card_top, post.card_bottom, post))

    for step in range(max_scrolls + 1):
        check_cancelled()
        report_progress(
            float(min(len(collected), target_total)),
            float(target_total),
            f"Scanning Moments timeline ({len(collected)}/{target_total} posts, {step} scrolls)...",
        )
        p_right = session.effective_pane_right(snap)
        pane_rect = session.effective_pane_rect(snap)
        boxes = ocr_region_banded(snap, pane_rect)
        parsed = parse_timeline_or_details_frame(
            snap.image_1x,
            boxes,
            pane_x=session.pane_x,
            pane_right=p_right,
            is_details=False,
            at_bottom=at_bottom,
            self_nickname=session.self_nickname,
        )
        if parsed.self_nickname and not session.self_nickname:
            session.self_nickname = parsed.self_nickname
            record_self_identity(session.pid, parsed.self_nickname)

        # Expand `"Full Text"` / `"全文"` once for posts likely inside `[offset, offset + limit)`
        ft_cand = (
            next(
                (
                    p
                    for idx, p in enumerate(parsed.posts)
                    if p.full_text_rect is not None and len(collected) + idx >= max(0, req.offset - 1)
                ),
                None,
            )
            if req.include_interactions
            else None
        )
        if ft_cand is not None and ft_cand.full_text_rect is not None:
            with target_window_context(session.pid, session.host_wid), passive_click_context():
                click_screen_point(*snap.rect_to_screen_center(ft_cand.full_text_rect))
            time.sleep(0.28)
            snap = session.capture_host()
            p_right = session.effective_pane_right(snap)
            boxes = ocr_region_banded(
                snap, session.effective_pane_rect(snap)
            )
            parsed = parse_timeline_or_details_frame(
                snap.image_1x,
                boxes,
                pane_x=session.pane_x,
                pane_right=p_right,
                is_details=False,
                at_bottom=at_bottom,
                self_nickname=session.self_nickname,
            )

        if pending_post is not None:
            # Topological invariant: `parsed.headless_tail` sits strictly ABOVE `parsed.posts[0].avatar_rect`,
            # so it ONLY belongs to `pending_post` when `pending_post`'s avatar has scrolled off the top edge!
            hit_idx = next(
                (
                    i
                    for i, p in enumerate(parsed.posts)
                    if _same_moment_identity(pending_post, p, is_album=False)
                    or (
                        pending_post.author == p.author
                        and pending_post.author_is_emoji == p.author_is_emoji
                        and abs(p.card_top - pending_post.card_top) <= 64.0
                    )
                ),
                None,
            )
            top_tail_ceiling = min(
                160.0,
                (parsed.posts[0].card_top - 8.0) if parsed.posts else 160.0,
            )
            if hit_idx is not None:
                # `pending_post` still has its avatar on screen at `parsed.posts[hit_idx]`,
                # so `parsed.posts[hit_idx]` already has unclipped top lines plus fuller bottom content.
                if not parsed.posts[hit_idx].text and pending_post.text:
                    parsed.posts[hit_idx].text = pending_post.text
                pending_post = None
            elif (
                parsed.headless_tail is not None
                and pending_post.card_top < top_tail_ceiling
                and not any(
                    tr.y_bot >= parsed.headless_tail.card_top + 16.0
                    for tr in seen_tracks
                )
            ):
                pending_post = merge_headless_tail_into_post(pending_post, parsed.headless_tail)
                if pending_post.bottom_complete or parsed.posts or at_bottom:
                    pending_post.bottom_complete = True
                    pending_post.interactions_loaded = True
                    _register_complete_post(pending_post)
                    pending_post = None
            elif parsed.posts or at_bottom:
                pending_post.bottom_complete = True
                pending_post.interactions_loaded = True
                _register_complete_post(pending_post)
                pending_post = None

        for p in parsed.posts:
            if p.bottom_complete or at_bottom:
                p.bottom_complete = True
                p.interactions_loaded = True
                _register_complete_post(p)
            else:
                if pending_post is not None and _same_moment_identity(pending_post, p, is_album=False):
                    pending_post = merge_headless_tail_into_post(pending_post, p)
                else:
                    pending_post = p

        if len(collected) >= target_total or at_bottom or step >= max_scrolls:
            break

        sr = _scroll_region_for_session(session, snap)
        prev_prof = compute_row_profile(snap.image_1x, sr)
        prev_sig = compute_region_signature(snap.image_1x, sr, grid_size=(48, 48))
        step_px = max(120.0, sr.height * 0.40)
        units = compute_scroll_lines(step_px, min_lines=3, max_lines=26)
        with target_window_context(session.pid, session.host_wid):
            post_scroll(_scroll_cursor_for_session(session, snap), -up_sign * units)
        time.sleep(0.26)

        next_snap = session.capture_host()
        next_sr = _scroll_region_for_session(session, next_snap)
        next_prof = compute_row_profile(next_snap.image_1x, next_sr)
        shift_dy = estimate_vertical_shift(prev_prof, next_prof, max_shift_ratio=0.72)
        next_sig = compute_region_signature(next_snap.image_1x, next_sr, grid_size=(48, 48))

        if _is_scroll_stationary(prev_sig, next_sig, shift_dy):
            stationary_steps += 1
            snap = next_snap
            if stationary_steps >= 2:
                at_bottom = True
        else:
            stationary_steps = 0
            eff_dy = float(shift_dy) if shift_dy < 0 else -step_px
            for tr in seen_tracks:
                tr.y_top += eff_dy
                tr.y_bot += eff_dy
            if pending_post is not None:
                pending_post.card_top += eff_dy
                pending_post.card_bottom += eff_dy
            snap = next_snap

    if pending_post is not None and len(collected) < target_total:
        pending_post.interactions_loaded = req.include_interactions
        _register_complete_post(pending_post)

    has_more = len(collected) > req.offset + req.limit
    return (collected[req.offset : req.offset + req.limit], has_more)


def _read_album_moments(
    session: MomentsSession,
    req: ReadMomentsRequest,
    initial_snap: WindowSnapshot,
    up_sign: int,
) -> tuple[list[ParsedMomentPost], bool, str | None]:
    snap = initial_snap
    owner_name = session.resolved_chat_name or session.self_nickname or ""
    target_total = req.offset + req.limit + 1
    max_scrolls = max(10, min(40, (req.offset + req.limit) * 2 + 6))

    collected: list[ParsedMomentPost] = []
    seen_tracks: list[_SeenPostTrack] = []
    pinned_fingerprints: list[ParsedMomentPost] = []
    visibility_notice: str | None = None
    active_year = ""
    stationary_steps = 0

    for step in range(max_scrolls + 1):
        check_cancelled()
        report_progress(
            float(min(len(collected), target_total)),
            float(target_total),
            f"Scanning Moments album ({len(collected)}/{target_total} posts, {step} scrolls)...",
        )
        boxes = ocr_region_banded(snap)
        parsed = parse_album_frame(
            snap.image_1x, boxes, owner_name=owner_name, initial_year=active_year
        )
        active_year = parsed.last_year
        if parsed.visibility_notice:
            visibility_notice = parsed.visibility_notice

        for item in parsed.posts:
            # Skip bottom-edge clipped rows unless privacy notice or stationary bottom reached
            if (
                item.card_bottom > snap.bounds.height - 14.0
                and parsed.visibility_notice is None
                and stationary_steps < 2
                and step < max_scrolls
            ):
                continue

            dup = False
            for tr in seen_tracks:
                ref_album = tr.album_post if tr.album_post is not None else tr.post
                overlap_y = min(tr.y_bot, item.card_bottom) - max(tr.y_top, item.card_top)
                min_h = max(1.0, min(tr.y_bot - tr.y_top, item.card_bottom - item.card_top))
                same_pin_slot = (
                    (item.pinned and ref_album.pinned and item.pin_index == ref_album.pin_index)
                    or (not item.pinned and not ref_album.pinned)
                )
                if (
                    (
                        same_pin_slot
                        and abs(tr.y_top - item.card_top) <= 28.0
                        and abs((ref_album.card_bottom - ref_album.card_top) - (item.card_bottom - item.card_top)) <= 40.0
                    )
                    or ((overlap_y / min_h) >= 0.55 and not item.pinned and not ref_album.pinned)
                    or (
                        not item.pinned
                        and not ref_album.pinned
                        and item.time == ref_album.time
                        and _same_moment_identity(ref_album, item, is_album=True)
                    )
                ):
                    dup = True
                    break
            if dup:
                continue

            # Deduplicate chronological re-appearance of an already-emitted `Pin` post
            if not item.pinned and any(
                (p.media_type == item.media_type or (bool(p.text.strip()) and bool(item.text.strip())))
                and _same_moment_identity(p, item, is_album=True)
                for p in pinned_fingerprints
            ):
                seen_tracks.append(_SeenPostTrack(item.card_top, item.card_bottom, item, album_post=item))
                continue

            if item.pinned:
                pinned_fingerprints.append(item)

            item_idx_0 = len(collected)
            final_item = item
            if (
                req.include_interactions
                and req.offset <= item_idx_0 < (req.offset + req.limit)
                and item.detail_click_pt is not None
                and item.media_type != "link"
            ):
                check_cancelled()
                entered = enter_album_item_details(session, snap, item)
                if entered is not None:
                    det_snap, back_pt = entered
                    try:
                        final_item, _ = _enrich_post_from_details(
                            session, det_snap, item, up_sign, scroll_comments=True
                        )
                    finally:
                        if not (
                            current_monitor().cancel_requested
                            and session.is_standalone
                        ):
                            with uninterruptible_cleanup():
                                snap = return_from_details_to_album(session, back_pt)

            # Post-Details identity guard: even if scroll tracking drifted before Details,
            # never emit a post whose resolved Details timestamp + caption/media matches an existing item
            if final_item is not item:
                if not final_item.pinned and any(
                    _same_moment_identity(p, final_item, is_album=False)
                    for p in pinned_fingerprints
                ):
                    seen_tracks.append(
                        _SeenPostTrack(item.card_top, item.card_bottom, final_item, album_post=item)
                    )
                    continue
                if any(
                    existing.pinned == final_item.pinned
                    and existing.time == final_item.time
                    and _same_moment_identity(existing, final_item, is_album=False)
                    for existing in collected
                ):
                    seen_tracks.append(
                        _SeenPostTrack(item.card_top, item.card_bottom, final_item, album_post=item)
                    )
                    continue

            if final_item.pinned and final_item is not item:
                pinned_fingerprints.append(final_item)
            collected.append(final_item)
            seen_tracks.append(
                _SeenPostTrack(item.card_top, item.card_bottom, final_item, album_post=item)
            )
            if len(collected) >= target_total:
                break

        if (
            len(collected) >= target_total
            or visibility_notice is not None
            or stationary_steps >= 2
            or step >= max_scrolls
        ):
            break

        sr = _scroll_region_for_session(session, snap)
        prev_prof = compute_row_profile(snap.image_1x, sr)
        prev_sig = compute_region_signature(snap.image_1x, sr, grid_size=(48, 48))
        step_px = max(140.0, sr.height * 0.42)
        units = compute_scroll_lines(step_px, min_lines=3, max_lines=26)
        with target_window_context(session.pid, session.host_wid):
            post_scroll(_scroll_cursor_for_session(session, snap), -up_sign * units)
        time.sleep(0.26)

        next_snap = session.capture_host()
        next_sr = _scroll_region_for_session(session, next_snap)
        next_prof = compute_row_profile(next_snap.image_1x, next_sr)
        shift_dy = estimate_vertical_shift(prev_prof, next_prof, max_shift_ratio=0.72)
        next_sig = compute_region_signature(next_snap.image_1x, next_sr, grid_size=(48, 48))

        if _is_scroll_stationary(prev_sig, next_sig, shift_dy):
            stationary_steps += 1
            snap = next_snap
        else:
            stationary_steps = 0
            eff_dy = float(shift_dy) if shift_dy < 0 else -step_px
            for tr in seen_tracks:
                tr.y_top += eff_dy
                tr.y_bot += eff_dy
            snap = next_snap

    has_more = len(collected) > req.offset + req.limit
    return (collected[req.offset : req.offset + req.limit], has_more, visibility_notice)


def read_moments_workflow(req: ReadMomentsRequest) -> dict[str, Any]:
    """Execute `read_moments` across `"timeline"`, `"contact"`, or `"self"` scopes."""
    session: MomentsSession | None = None
    try:
        session = open_moments_session(req.scope, req.chat_name)
        top_snap, up_sign = rewind_moments_to_top(session)

        if req.scope == "timeline":
            page_posts, has_more = _read_timeline_moments(session, req, top_snap, up_sign)
            vis_notice = None
        else:
            page_posts, has_more, vis_notice = _read_album_moments(session, req, top_snap, up_sign)

        serialized = [
            p.to_dict(index=req.offset + idx + 1)
            for idx, p in enumerate(page_posts)
        ]
        return {
            "ok": True,
            "scope": req.scope,
            "chat_name": session.resolved_chat_name,
            "self_nickname": session.self_nickname,
            "order": "newest_first",
            "visibility_notice": vis_notice,
            "moments": serialized,
            "returned_count": len(serialized),
            "offset": req.offset,
            "limit": req.limit,
            "has_more": has_more,
            "next_offset": (req.offset + len(serialized)) if has_more else None,
        }
    finally:
        with uninterruptible_cleanup():
            close_moments_session(session)


def _nudge_post_for_interaction(
    session: MomentsSession,
    snap: WindowSnapshot,
    post: ParsedMomentPost,
    up_sign: int,
    *,
    is_details: bool,
    need_comment_headroom: bool = True,
) -> tuple[WindowSnapshot, ParsedMomentPost]:
    """
    Ensure the matched post's `dots_rect` (and comments block when commenting) sits
    cleanly inside the viewport without leaving `dots_rect` on stale pre-scroll rows.
    """
    cur_snap = snap
    cur_post = post
    bottom_margin = 155.0 if need_comment_headroom else 48.0
    target_offset = 190.0 if need_comment_headroom else 76.0
    for _ in range(3):
        need_down_px = 0.0
        if cur_post.dots_rect is None:
            need_down_px = max(140.0, cur_snap.bounds.height * 0.34)
        elif cur_post.dots_rect.bottom > cur_snap.bounds.height - bottom_margin:
            need_down_px = cur_post.dots_rect.bottom - (
                cur_snap.bounds.height - target_offset
            )
        elif (
            need_comment_headroom
            and not cur_post.bottom_complete
            and cur_post.card_bottom >= cur_snap.bounds.height - 12.0
        ):
            need_down_px = 140.0

        if cur_post.dots_rect is not None:
            max_safe_down = max(
                0.0, cur_post.dots_rect.y - (96.0 if is_details else 84.0)
            )
            need_down_px = min(need_down_px, max_safe_down)

        if need_down_px <= 16.0:
            break
        scroll_px = min(260.0, max(72.0, need_down_px))
        if cur_post.dots_rect is not None:
            scroll_px = min(
                scroll_px,
                max(24.0, cur_post.dots_rect.y - (96.0 if is_details else 84.0)),
            )
        elif not is_details and cur_post.card_top < 210.0:
            scroll_px = min(scroll_px, max(96.0, cur_snap.bounds.height * 0.26))
        sr = _scroll_region_for_session(session, cur_snap)
        prev_prof = compute_row_profile(cur_snap.image_1x, sr)
        prev_sig = compute_region_signature(cur_snap.image_1x, sr, grid_size=(48, 48))
        units = compute_scroll_lines(scroll_px, min_lines=2, max_lines=20)
        with target_window_context(session.pid, session.host_wid):
            post_scroll(_scroll_cursor_for_session(session, cur_snap), -up_sign * units)
        time.sleep(0.24)
        next_snap = session.capture_host()
        next_sr = _scroll_region_for_session(session, next_snap)
        shift_dy = estimate_vertical_shift(
            prev_prof,
            compute_row_profile(next_snap.image_1x, next_sr),
            max_shift_ratio=0.72,
        )
        next_sig = compute_region_signature(next_snap.image_1x, next_sr, grid_size=(48, 48))
        if _is_scroll_stationary(prev_sig, next_sig, shift_dy):
            cur_snap = next_snap
            break
        eff_dy = float(shift_dy) if shift_dy < 0 else -scroll_px
        expected_top = cur_post.card_top + eff_dy
        p_right = session.effective_pane_right(next_snap)
        pane_r = session.effective_pane_rect(next_snap)
        next_boxes = ocr_region_banded(next_snap, pane_r)
        parsed = parse_timeline_or_details_frame(
            next_snap.image_1x,
            next_boxes,
            pane_x=session.pane_x,
            pane_right=p_right,
            is_details=is_details,
            at_bottom=is_details,
            self_nickname=session.self_nickname,
        )
        prev_dots = cur_post.dots_rect

        def _rewind_overshot() -> None:
            nonlocal cur_snap, cur_post
            with target_window_context(session.pid, session.host_wid):
                post_scroll(
                    _scroll_cursor_for_session(session, next_snap),
                    up_sign * units,
                )
            time.sleep(0.24)
            rev_snap = session.capture_host()
            rev_right = session.effective_pane_right(rev_snap)
            rev_boxes = ocr_region_banded(
                rev_snap, session.effective_pane_rect(rev_snap)
            )
            rev_parsed = parse_timeline_or_details_frame(
                rev_snap.image_1x,
                rev_boxes,
                pane_x=session.pane_x,
                pane_right=rev_right,
                is_details=is_details,
                at_bottom=is_details,
                self_nickname=session.self_nickname,
            )
            cur_snap = rev_snap
            if is_details and rev_parsed.posts:
                cur_post = merge_headless_tail_into_post(cur_post, rev_parsed.posts[0])
                cur_post.dots_rect = rev_parsed.posts[0].dots_rect or prev_dots
                cur_post.comments = rev_parsed.posts[0].comments or cur_post.comments
                return
            rev_hit = next(
                (
                    p
                    for p in rev_parsed.posts
                    if _same_moment_identity(cur_post, p, is_album=False)
                ),
                None,
            )
            if rev_hit is not None:
                cur_post = rev_hit
            elif (
                rev_parsed.headless_tail is not None
                and rev_parsed.headless_tail.dots_rect is not None
            ):
                cur_post = merge_headless_tail_into_post(
                    cur_post, rev_parsed.headless_tail
                )
                cur_post.dots_rect = rev_parsed.headless_tail.dots_rect

        if is_details:
            if parsed.posts and (
                parsed.posts[0].dots_rect is not None or prev_dots is None
            ):
                cur_snap = next_snap
                cur_post = merge_headless_tail_into_post(cur_post, parsed.posts[0])
                cur_post.dots_rect = parsed.posts[0].dots_rect
                cur_post.comments = parsed.posts[0].comments or cur_post.comments
            else:
                col_l, col_r = detect_moments_column_span(
                    next_snap.image_1x,
                    session.pane_x,
                    max(200.0, p_right - session.pane_x),
                    next_boxes,
                )
                det_pills = find_moments_dots_pills(
                    next_snap.image_1x,
                    col_l,
                    col_r,
                    76.0,
                    max(96.0, next_snap.bounds.height - 6.0),
                    boxes=next_boxes,
                )
                if det_pills:
                    if parsed.posts:
                        cur_post = merge_headless_tail_into_post(
                            cur_post, parsed.posts[0]
                        )
                        cur_post.comments = (
                            parsed.posts[0].comments or cur_post.comments
                        )
                    cur_snap = next_snap
                    cur_post.card_top = expected_top
                    cur_post.card_bottom += eff_dy
                    cur_post.dots_rect = det_pills[0]
                elif prev_dots is None:
                    cur_snap = next_snap
                    cur_post.card_top = expected_top
                    cur_post.card_bottom += eff_dy
                    cur_post.dots_rect = None
                else:
                    _rewind_overshot()
                    break
        else:
            id_hits = [
                p
                for p in parsed.posts
                if _same_moment_identity(cur_post, p, is_album=False)
            ]
            hit = (
                min(id_hits, key=lambda p: abs(p.card_top - expected_top))
                if id_hits
                else None
            )
            if hit is None:
                pos_hits = [
                    p
                    for p in parsed.posts
                    if p.author == cur_post.author
                    and p.author_is_emoji == cur_post.author_is_emoji
                    and abs(p.card_top - expected_top) <= 68.0
                ]
                if pos_hits:
                    hit = min(pos_hits, key=lambda p: abs(p.card_top - expected_top))
            tail_ceiling = (
                (parsed.posts[0].card_top - 8.0)
                if parsed.posts
                else max(240.0, next_snap.bounds.height * 0.45)
            )
            if hit is not None:
                if not hit.text and cur_post.text:
                    hit.text = cur_post.text
                cur_post = hit
                cur_snap = next_snap
            elif (
                parsed.headless_tail is not None
                and expected_top < tail_ceiling
                and (parsed.headless_tail.dots_rect is not None or prev_dots is None)
            ):
                cur_post = merge_headless_tail_into_post(cur_post, parsed.headless_tail)
                cur_post.dots_rect = parsed.headless_tail.dots_rect
                cur_post.comments = parsed.headless_tail.comments or cur_post.comments
                cur_post.card_top = expected_top
                cur_snap = next_snap
            elif expected_top < tail_ceiling:
                col_l, col_r = detect_moments_column_span(
                    next_snap.image_1x,
                    session.pane_x,
                    max(200.0, p_right - session.pane_x),
                    next_boxes,
                )
                upper_pills = find_moments_dots_pills(
                    next_snap.image_1x,
                    col_l,
                    col_r,
                    54.0,
                    max(76.0, tail_ceiling + 8.0),
                    boxes=next_boxes,
                )
                if upper_pills:
                    if parsed.headless_tail is not None:
                        cur_post = merge_headless_tail_into_post(
                            cur_post, parsed.headless_tail
                        )
                        cur_post.comments = (
                            parsed.headless_tail.comments or cur_post.comments
                        )
                    cur_post.dots_rect = upper_pills[0]
                    cur_post.card_top = expected_top
                    cur_snap = next_snap
                elif prev_dots is None:
                    # Tall post whose `dots_rect` has not entered the viewport yet
                    cur_post.card_top = expected_top
                    cur_post.card_bottom += eff_dy
                    cur_snap = next_snap
                else:
                    _rewind_overshot()
                    break
            elif prev_dots is not None and shift_dy < 0:
                col_l, col_r = detect_moments_column_span(
                    next_snap.image_1x,
                    session.pane_x,
                    max(200.0, p_right - session.pane_x),
                    next_boxes,
                )
                exp_dy = prev_dots.y + float(shift_dy)
                near_pills = [
                    d
                    for d in find_moments_dots_pills(
                        next_snap.image_1x,
                        col_l,
                        col_r,
                        max(54.0, exp_dy - 40.0),
                        min(next_snap.bounds.height - 6.0, exp_dy + 60.0),
                        boxes=next_boxes,
                    )
                    if d.y >= tail_ceiling - 4.0
                ]
                cur_post.dots_rect = (
                    min(near_pills, key=lambda d: abs(d.y - exp_dy))
                    if near_pills
                    else Rect(prev_dots.x, max(54.0, exp_dy), prev_dots.width, prev_dots.height)
                )
                cur_post.card_top = expected_top
                cur_snap = next_snap
            else:
                cur_post.card_top = expected_top
                cur_post.card_bottom += eff_dy
                cur_post.dots_rect = None
                cur_snap = next_snap

    return (cur_snap, cur_post)


def _locate_target_moment_for_interaction(
    session: MomentsSession,
    req: InteractMomentRequest,
    initial_snap: WindowSnapshot,
    up_sign: int,
) -> tuple[WindowSnapshot, ParsedMomentPost, bool]:
    """Locate the `req.occurrence`-th matching Moment and return `(snap, post, in_details)`."""
    snap = initial_snap
    seen_tracks: list[_SeenPostTrack] = []
    pinned_fps: list[ParsedMomentPost] = []
    matches = 0
    stationary = 0
    max_scrolls = 16

    if req.scope == "timeline":
        pending: ParsedMomentPost | None = None
        counted_tracks: list[_SeenPostTrack] = []
        for step in range(max_scrolls + 1):
            check_cancelled()
            p_right = session.effective_pane_right(snap)
            pane_r = session.effective_pane_rect(snap)
            parsed = parse_timeline_or_details_frame(
                snap.image_1x,
                ocr_region_banded(snap, pane_r),
                pane_x=session.pane_x,
                pane_right=p_right,
                is_details=False,
                at_bottom=(stationary >= 2),
                self_nickname=session.self_nickname,
            )
            if parsed.self_nickname and not session.self_nickname:
                session.self_nickname = parsed.self_nickname
                record_self_identity(session.pid, parsed.self_nickname)

            candidates: list[ParsedMomentPost] = []
            if pending is not None:
                hit_idx = next(
                    (
                        i
                        for i, p in enumerate(parsed.posts)
                        if _same_moment_identity(pending, p, is_album=False)
                        or (
                            pending.author == p.author
                            and pending.author_is_emoji == p.author_is_emoji
                            and abs(p.card_top - pending.card_top) <= 64.0
                        )
                    ),
                    None,
                )
                top_tail_ceiling = min(
                    160.0,
                    (parsed.posts[0].card_top - 8.0) if parsed.posts else 160.0,
                )
                if hit_idx is not None:
                    if not parsed.posts[hit_idx].text and pending.text:
                        parsed.posts[hit_idx].text = pending.text
                    pending = None
                elif (
                    parsed.headless_tail is not None
                    and pending.card_top < top_tail_ceiling
                    and not any(
                        tr.y_bot >= parsed.headless_tail.card_top + 16.0
                        for tr in seen_tracks
                    )
                ):
                    stitched = merge_headless_tail_into_post(pending, parsed.headless_tail)
                    candidates.append(stitched)
                    pending = None
                elif parsed.posts:
                    pending = None
            for p in parsed.posts:
                candidates.append(p)

            for cand in candidates:
                if any(
                    (
                        tr.post.author == cand.author
                        and tr.post.author_is_emoji == cand.author_is_emoji
                        and abs(tr.y_top - cand.card_top) <= 30.0
                    )
                    or _same_moment_identity(tr.post, cand, is_album=False)
                    for tr in seen_tracks
                ):
                    continue
                already_counted = any(
                    (
                        ct.post.author == cand.author
                        and ct.post.author_is_emoji == cand.author_is_emoji
                        and abs(ct.y_top - cand.card_top) <= 56.0
                    )
                    or _same_moment_identity(ct.post, cand, is_album=False)
                    for ct in counted_tracks
                )
                if not already_counted and moment_matches_filter(cand, query=req.query, author=req.author):
                    if (
                        not cand.bottom_complete
                        and cand.dots_rect is None
                        and stationary < 2
                        and step < max_scrolls
                    ):
                        pending = cand
                        break
                    matches += 1
                    counted_tracks.append(_SeenPostTrack(cand.card_top, cand.card_bottom, cand))
                    if matches == req.occurrence:
                        ns, np = _nudge_post_for_interaction(
                            session,
                            snap,
                            cand,
                            up_sign,
                            is_details=False,
                            need_comment_headroom=(
                                req.action in ("comment", "reply_comment")
                            ),
                        )
                        return (ns, np, False)
                if cand.bottom_complete or stationary >= 2:
                    seen_tracks.append(_SeenPostTrack(cand.card_top, cand.card_bottom, cand))
                else:
                    pending = cand

            if stationary >= 2 or step >= max_scrolls:
                break
            sr = _scroll_region_for_session(session, snap)
            prev_prof = compute_row_profile(snap.image_1x, sr)
            prev_sig = compute_region_signature(snap.image_1x, sr, grid_size=(48, 48))
            step_px = max(120.0, sr.height * 0.40)
            units = compute_scroll_lines(step_px, min_lines=3, max_lines=24)
            with target_window_context(session.pid, session.host_wid):
                post_scroll(_scroll_cursor_for_session(session, snap), -up_sign * units)
            time.sleep(0.25)
            next_snap = session.capture_host()
            next_sr = _scroll_region_for_session(session, next_snap)
            shift_dy = estimate_vertical_shift(prev_prof, compute_row_profile(next_snap.image_1x, next_sr), max_shift_ratio=0.72)
            next_sig = compute_region_signature(next_snap.image_1x, next_sr, grid_size=(48, 48))
            if _is_scroll_stationary(prev_sig, next_sig, shift_dy):
                stationary += 1
            else:
                stationary = 0
                eff_dy = float(shift_dy) if shift_dy < 0 else -step_px
                for tr in seen_tracks:
                    tr.y_top += eff_dy
                    tr.y_bot += eff_dy
                for ct in counted_tracks:
                    ct.y_top += eff_dy
                    ct.y_bot += eff_dy
                if pending is not None:
                    pending.card_top += eff_dy
                    pending.card_bottom += eff_dy
            snap = next_snap
    else:
        owner = session.resolved_chat_name or session.self_nickname or ""
        active_yr = ""
        need_scroll_cmts = req.action == "reply_comment"

        def _stop_on_visible_target_cmt(cmts: list[ParsedMomentComment], win_h: float) -> bool:
            hit_c = match_target_comment(
                cmts,
                reply_to_author=req.reply_to_author,
                reply_to_query=req.reply_to_query,
                comment_index=req.comment_index,
                comment_occurrence=req.comment_occurrence,
            )
            return hit_c is not None and hit_c.row_rect.bottom < win_h - 42.0

        stop_cb = _stop_on_visible_target_cmt if need_scroll_cmts else None
        for step in range(max_scrolls + 1):
            check_cancelled()
            parsed_alb = parse_album_frame(
                snap.image_1x, ocr_region_banded(snap), owner_name=owner, initial_year=active_yr
            )
            active_yr = parsed_alb.last_year
            for item in parsed_alb.posts:
                if item.card_bottom > snap.bounds.height - 14.0 and parsed_alb.visibility_notice is None and stationary < 2:
                    continue
                if any(
                    (
                        abs(tr.y_top - item.card_top) <= 26.0
                        and (
                            (item.pinned and tr.post.pinned and item.pin_index == tr.post.pin_index)
                            or (not item.pinned and not tr.post.pinned)
                        )
                    )
                    or (not item.pinned and not tr.post.pinned and item.time == tr.post.time and _same_moment_identity(tr.post, item, is_album=True))
                    for tr in seen_tracks
                ):
                    continue
                if not item.pinned and any(
                    p.media_type == item.media_type and _same_moment_identity(p, item, is_album=True)
                    for p in pinned_fps
                ):
                    seen_tracks.append(_SeenPostTrack(item.card_top, item.card_bottom, item))
                    continue
                if item.pinned:
                    pinned_fps.append(item)
                seen_tracks.append(_SeenPostTrack(item.card_top, item.card_bottom, item))

                # A textless `Pin` thumbnail on Level 1 can hold captioned posts inside `<Name>'s Pinned Posts`
                if item.pinned and not item.text.strip() and req.query and item.pin_index == 0:
                    entered_pin = enter_album_item_details(session, snap, item, pin_query=req.query)
                    if entered_pin is not None:
                        matches += 1
                        if matches == req.occurrence:
                            det_snap, _ = entered_pin
                            det_post, live_det_snap = _enrich_post_from_details(
                                session, det_snap, item, up_sign, scroll_comments=need_scroll_cmts, stop_when=stop_cb
                            )
                            if req.action in ("like", "unlike", "comment"):
                                ns, np = _nudge_post_for_interaction(
                                    session,
                                    live_det_snap,
                                    det_post,
                                    up_sign,
                                    is_details=True,
                                    need_comment_headroom=(req.action == "comment"),
                                )
                                return (ns, np, True)
                            return (live_det_snap, det_post, True)
                        snap = return_from_details_to_album(session, entered_pin[1])
                    continue

                if not moment_matches_filter(item, query=req.query, author=None):
                    continue
                matches += 1
                if matches == req.occurrence:
                    if item.media_type == "link" or item.detail_click_pt is None:
                        raise MomentsError(
                            "detail_open_failed",
                            "Matched Moment in Personal Album is a link share bar that opens a web article tab rather than a Moment Details view.",
                            extra={"matched_moment": item.summary_dict()},
                        )
                    entered = enter_album_item_details(session, snap, item)
                    if entered is None:
                        raise MomentsError(
                            "detail_open_failed",
                            "Clicked Moment row in Personal Album, but WeChat did not enter the Moment 'Details' view.",
                            extra={"matched_moment": item.summary_dict()},
                        )
                    det_snap, _ = entered
                    det_post, live_det_snap = _enrich_post_from_details(
                        session, det_snap, item, up_sign, scroll_comments=need_scroll_cmts, stop_when=stop_cb
                    )
                    if req.action in ("like", "unlike", "comment"):
                        ns, np = _nudge_post_for_interaction(
                            session,
                            live_det_snap,
                            det_post,
                            up_sign,
                            is_details=True,
                            need_comment_headroom=(req.action == "comment"),
                        )
                        return (ns, np, True)
                    return (live_det_snap, det_post, True)

            if parsed_alb.visibility_notice is not None or stationary >= 2 or step >= max_scrolls:
                break
            sr = _scroll_region_for_session(session, snap)
            prev_prof = compute_row_profile(snap.image_1x, sr)
            prev_sig = compute_region_signature(snap.image_1x, sr, grid_size=(48, 48))
            step_px = max(140.0, sr.height * 0.42)
            units = compute_scroll_lines(step_px, min_lines=3, max_lines=24)
            with target_window_context(session.pid, session.host_wid):
                post_scroll(_scroll_cursor_for_session(session, snap), -up_sign * units)
            time.sleep(0.25)
            next_snap = session.capture_host()
            next_sr = _scroll_region_for_session(session, next_snap)
            shift_dy = estimate_vertical_shift(prev_prof, compute_row_profile(next_snap.image_1x, next_sr), max_shift_ratio=0.72)
            next_sig = compute_region_signature(next_snap.image_1x, next_sr, grid_size=(48, 48))
            if _is_scroll_stationary(prev_sig, next_sig, shift_dy):
                stationary += 1
            else:
                stationary = 0
                eff_dy = float(shift_dy) if shift_dy < 0 else -step_px
                for tr in seen_tracks:
                    tr.y_top += eff_dy
                    tr.y_bot += eff_dy
            snap = next_snap

    q_desc = f" matching query={req.query!r}" if req.query else ""
    a_desc = f" by author={req.author!r}" if req.author else ""
    raise MomentsError(
        "moment_not_found",
        f"Could not find Moment{a_desc}{q_desc} (occurrence={req.occurrence}).",
    )


def _refresh_post_after_activation_if_resized(
    session: MomentsSession,
    pre_snap: WindowSnapshot,
    post: ParsedMomentPost,
    *,
    in_details: bool,
) -> tuple[WindowSnapshot, ParsedMomentPost]:
    live_snap = session.capture_host()
    live_right = session.effective_pane_right(live_snap)
    pre_right = session.effective_pane_right(pre_snap)
    if (
        int(live_snap.bounds.width) == int(pre_snap.bounds.width)
        and int(live_snap.bounds.height) == int(pre_snap.bounds.height)
        and abs(live_right - pre_right) <= 4.0
    ):
        return (live_snap, post)

    pane_r = session.effective_pane_rect(live_snap)
    parsed = parse_timeline_or_details_frame(
        live_snap.image_1x,
        ocr_region_banded(live_snap, pane_r),
        pane_x=session.pane_x,
        pane_right=live_right,
        is_details=in_details,
        at_bottom=in_details,
        self_nickname=session.self_nickname,
    )
    if in_details and parsed.posts:
        return (live_snap, parsed.posts[0])
    hit = next((p for p in parsed.posts if _same_moment_identity(post, p, is_album=False)), None)
    return (live_snap, hit if hit is not None else post)


def _open_dots_popover_pill(
    session: MomentsSession,
    host_snap: WindowSnapshot,
    dots_rect: Rect,
) -> tuple[WindowSnapshot, bool, Rect, Rect | None]:
    excluded_base = {int(session.host_wid), int(session.main_wid)}
    pre_ov = excluded_base | {
        int(w["window_id"])
        for w in list_wechat_overlay_windows(
            session.pid, min_width=40.0, min_height=20.0, include_aux_layer0=True
        )
    }
    sx, sy = host_snap.rect_to_screen_center(dots_rect)

    def _probe_pill() -> tuple[WindowSnapshot, bool, Rect, Rect | None] | None:
        ovs = [
            w
            for w in list_wechat_overlay_windows(
                session.pid,
                min_width=110.0,
                min_height=20.0,
                include_aux_layer0=True,
                exclude_window_ids=pre_ov,
            )
            if w["bounds"].width <= 360.0 and w["bounds"].height <= 76.0
        ]
        if not ovs:
            return None
        for pill_w in ovs:
            ps = capture_window(pill_w)
            pb = ocr_region(ps)
            parsed = parse_action_popover_pill(pb, ps.bounds.width)
            if parsed is not None:
                return (ps, parsed[0], parsed[1], parsed[2])
        return None

    click_screen_point(sx, sy)
    found = poll_until(_probe_pill, timeout=0.65, interval=0.09, sleep_first=True)
    if found is None:
        click_screen_point(sx, sy)
        found = poll_until(_probe_pill, timeout=0.85, interval=0.09, sleep_first=True)
    if found is None:
        press_escape()
        raise MomentsError(
            "action_popover_not_found",
            "Clicked Moments '••' action button, but the Like/Comment popover pill did not appear.",
        )
    return found


def _type_and_submit_inline_comment(
    session: MomentsSession,
    min_y: float,
    comment_text: str,
    *,
    require_reply_placeholder: bool,
) -> None:
    snap = session.capture_host()
    p_right = session.effective_pane_right(snap)
    pane_w = max(200.0, p_right - session.pane_x)
    boxes = ocr_region_banded(
        snap, session.effective_pane_rect(snap)
    )
    col_left, col_right = detect_moments_column_span(snap.image_1x, session.pane_x, pane_w, boxes)
    comp = locate_inline_comment_composer(
        snap.image_1x, boxes, min_y=min_y, col_left=col_left, col_right=col_right
    )
    if comp is None:
        press_escape()
        raise MomentsError(
            "comment_composer_not_found",
            "Inline green Moments comment composer did not appear.",
        )
    comp_rect, send_btn_pre, _, ph_txt = comp
    if require_reply_placeholder:
        low_ph = (ph_txt or "").strip().lower()
        if not (low_ph.startswith("reply") or "回复" in low_ph or "回覆" in low_ph):
            press_escape()
            raise MomentsError(
                "comment_composer_not_found",
                f"Expected inline 'Reply' comment composer placeholder, got {ph_txt!r}.",
            )

    # Focus safe top-left text area strictly inside `[comp_rect.y + 14 .. send_btn_pre.y - 8]`
    focus_ly = min(max(comp_rect.y + 14.0, comp_rect.y + 18.0), max(comp_rect.y + 12.0, send_btn_pre.y - 8.0))
    focus_pt = snap.to_screen_point(comp_rect.x + 28.0, focus_ly)
    click_screen_point(focus_pt[0], focus_pt[1])
    time.sleep(0.10)

    single_line = " ".join(comment_text.splitlines()).strip()
    typed_ok = type_routed_unicode_text(session.pid, single_line)
    time.sleep(0.16)

    def _check_ready() -> tuple[WindowSnapshot, Rect] | None:
        s = session.capture_host()
        pr = session.effective_pane_right(s)
        bs = ocr_region_banded(
            s, session.effective_pane_rect(s)
        )
        cl, cr = detect_moments_column_span(s.image_1x, session.pane_x, max(200.0, pr - session.pane_x), bs)
        c_now = locate_inline_comment_composer(
            s.image_1x, bs, min_y=min_y, col_left=cl, col_right=cr
        )
        if c_now is not None and c_now[2]:
            return (s, c_now[1])
        return None

    ready = _check_ready() if typed_ok else None
    if ready is None:
        click_screen_point(focus_pt[0], focus_pt[1])
        time.sleep(0.08)
        paste_text(single_line, select_all=True)
        ready = poll_until(_check_ready, timeout=1.0, interval=0.12, sleep_first=True)

    if ready is None:
        press_escape()
        click_screen_point(*snap.to_screen_point(max(12.0, session.pane_x + 16.0), min_y))
        raise MomentsError(
            "comment_send_failed",
            "Typed comment into Moments composer, but the 'Send' button remained disabled.",
        )

    ready_snap, send_rect = ready
    click_screen_point(*ready_snap.rect_to_screen_center(send_rect))

    def _composer_closed() -> bool | None:
        s = session.capture_host()
        pr = session.effective_pane_right(s)
        bs = ocr_region_banded(
            s, session.effective_pane_rect(s)
        )
        cl, cr = detect_moments_column_span(s.image_1x, session.pane_x, max(200.0, pr - session.pane_x), bs)
        if locate_inline_comment_composer(s.image_1x, bs, min_y=min_y, col_left=cl, col_right=cr) is None:
            return True
        return None

    if not poll_until(_composer_closed, timeout=1.8, interval=0.14, sleep_first=True):
        press_escape()
        raise MomentsError(
            "comment_send_failed",
            "Clicked 'Send' on Moments comment composer, but the composer remained open.",
        )


def _verify_not_self_comment(
    session: MomentsSession, target_cmt: ParsedMomentComment
) -> None:
    if target_cmt.is_self:
        raise MomentsError(
            "cannot_reply_to_self_comment",
            "Target comment was authored by the current logged-in WeChat account; WeChat Moments clicking own comments triggers 'Delete' instead of 'Reply'.",
            extra={"matched_comment": target_cmt.to_dict()},
        )
    if session.self_nickname and target_cmt.author:
        from .wechat_accessibility import is_same_chat_name

        if is_same_chat_name(target_cmt.author, session.self_nickname, allow_file_transfer_alias=False):
            raise MomentsError(
                "cannot_reply_to_self_comment",
                f"Target comment author {target_cmt.author!r} matches current logged-in user {session.self_nickname!r}.",
                extra={"matched_comment": target_cmt.to_dict()},
            )
    if session.self_is_emoji and target_cmt.author_is_emoji:
        raise MomentsError(
            "cannot_reply_to_self_comment",
            "Both current account nickname and target comment author are emoji-only; refusing to click comment to prevent accidental 'Delete' prompt.",
            extra={"matched_comment": target_cmt.to_dict()},
        )


def interact_moment_workflow(req: InteractMomentRequest) -> dict[str, Any]:
    """Execute `interact_moment` (`like`, `unlike`, `comment`, `reply_comment`) with default dry-run safety."""
    session: MomentsSession | None = None
    try:
        session = open_moments_session(req.scope, req.chat_name)
        if req.action == "reply_comment" and session.self_nickname is None and not session.self_is_emoji:
            nick, is_em = get_or_probe_self_identity(session.pid, session.main_wid)
            session.self_nickname = nick
            session.self_is_emoji = is_em

        top_snap, up_sign = rewind_moments_to_top(session)
        snap, post, in_details = _locate_target_moment_for_interaction(
            session, req, top_snap, up_sign
        )

        # Pure read-only dry-run for `comment` (no need to pop `layer=3` `••` pill!)
        if req.action == "comment" and not req.confirm:
            return {
                "ok": True,
                "action": "comment",
                "scope": req.scope,
                "chat_name": session.resolved_chat_name,
                "status": "dry_run",
                "dry_run": True,
                "requires_confirmation": True,
                "acted": False,
                "comment_text": req.comment_text,
                "matched_moment": post.summary_dict(),
                "next_action": "Ask the user to confirm commenting on `matched_moment`, then re-call `interact_moment` with `confirm=True`.",
            }

        # Match & safety-check target comment for `reply_comment` BEFORE any foreground click!
        target_cmt: ParsedMomentComment | None = None
        if req.action == "reply_comment":
            target_cmt = match_target_comment(
                post.comments,
                reply_to_author=req.reply_to_author,
                reply_to_query=req.reply_to_query,
                comment_index=req.comment_index,
                comment_occurrence=req.comment_occurrence,
            )
            if target_cmt is None:
                raise MomentsError(
                    "comment_not_found",
                    "Could not find a matching comment on the target Moment.",
                    extra={
                        "matched_moment": post.summary_dict(),
                        "available_comments": [c.to_dict() for c in post.comments],
                    },
                )
            _verify_not_self_comment(session, target_cmt)
            if not req.confirm:
                return {
                    "ok": True,
                    "action": "reply_comment",
                    "scope": req.scope,
                    "chat_name": session.resolved_chat_name,
                    "status": "dry_run",
                    "dry_run": True,
                    "requires_confirmation": True,
                    "acted": False,
                    "comment_text": req.comment_text,
                    "matched_moment": post.summary_dict(),
                    "matched_comment": target_cmt.to_dict(),
                    "next_action": "Ask the user to confirm replying to `matched_comment`, then re-call `interact_moment` with `confirm=True`.",
                }

        # Active foreground interaction (`like` / `unlike` dry-run & confirm, `comment` confirm, `reply_comment` confirm)
        with (
            target_window_context(session.pid, session.host_wid),
            require_foreground_session(session.pid, reason="moments_interaction"),
        ):
            snap, post = _refresh_post_after_activation_if_resized(
                session, snap, post, in_details=in_details
            )

            if req.action in ("like", "unlike"):
                if post.dots_rect is None:
                    raise MomentsError(
                        "action_popover_not_found",
                        "Could not locate the '••' action button on the matched Moment.",
                        extra={"matched_moment": post.summary_dict()},
                    )
                pill_snap, already_liked, like_rect, _ = _open_dots_popover_pill(
                    session, snap, post.dots_rect
                )
                would_act = (not already_liked) if req.action == "like" else already_liked
                # Keep `session.host_wid` as key window (`passive_click_context`) so the
                # `layer=3` `hidesOnDeactivate` `••` popover pill does not dismiss before click!
                if not req.confirm:
                    press_escape()
                    time.sleep(0.10)
                    return {
                        "ok": True,
                        "action": req.action,
                        "scope": req.scope,
                        "chat_name": session.resolved_chat_name,
                        "status": "dry_run",
                        "dry_run": True,
                        "requires_confirmation": True,
                        "acted": False,
                        "already_liked": already_liked,
                        "would_act": would_act,
                        "matched_moment": post.summary_dict(),
                        "next_action": f"Ask the user to confirm `{req.action}` on `matched_moment`, then re-call `interact_moment` with `confirm=True`.",
                    }

                if not would_act:
                    press_escape()
                    time.sleep(0.10)
                    noop_status = "already_liked" if req.action == "like" else "not_liked"
                    return {
                        "ok": True,
                        "action": req.action,
                        "scope": req.scope,
                        "chat_name": session.resolved_chat_name,
                        "status": noop_status,
                        "dry_run": False,
                        "requires_confirmation": False,
                        "acted": False,
                        "already_liked": already_liked,
                        "matched_moment": post.summary_dict(),
                    }

                with passive_click_context():
                    click_screen_point(*pill_snap.rect_to_screen_center(like_rect))
                time.sleep(0.30)
                done_status = "liked" if req.action == "like" else "unliked"
                return {
                    "ok": True,
                    "action": req.action,
                    "scope": req.scope,
                    "chat_name": session.resolved_chat_name,
                    "status": done_status,
                    "dry_run": False,
                    "requires_confirmation": False,
                    "acted": True,
                    "already_liked": (req.action == "like"),
                    "matched_moment": post.summary_dict(),
                }

            if req.action == "comment":
                assert req.comment_text is not None
                if post.dots_rect is None:
                    raise MomentsError(
                        "action_popover_not_found",
                        "Could not locate the '••' action button on the matched Moment.",
                        extra={"matched_moment": post.summary_dict()},
                    )
                pill_snap, _, _, cmt_rect = _open_dots_popover_pill(
                    session, snap, post.dots_rect
                )
                if cmt_rect is None:
                    press_escape()
                    raise MomentsError(
                        "action_popover_not_found",
                        "Could not locate 'Comment' option inside Moments '••' popover pill.",
                    )
                with passive_click_context():
                    click_screen_point(*pill_snap.rect_to_screen_center(cmt_rect))
                time.sleep(0.34)
                _type_and_submit_inline_comment(
                    session,
                    max(48.0, post.dots_rect.y - 12.0),
                    req.comment_text,
                    require_reply_placeholder=False,
                )
                return {
                    "ok": True,
                    "action": "comment",
                    "scope": req.scope,
                    "chat_name": session.resolved_chat_name,
                    "status": "commented",
                    "dry_run": False,
                    "requires_confirmation": False,
                    "acted": True,
                    "comment_text": req.comment_text,
                    "matched_moment": post.summary_dict(),
                }

            # req.action == "reply_comment" and req.confirm is True
            assert req.comment_text is not None and target_cmt is not None
            # Re-parse live visible comments on the current active `snap` so `row_rect` is never stale
            live_p_right = session.effective_pane_right(snap)
            live_pane_r = session.effective_pane_rect(snap)
            live_boxes = ocr_region_banded(snap, live_pane_r)
            if in_details:
                live_det_parsed = parse_timeline_or_details_frame(
                    snap.image_1x,
                    live_boxes,
                    pane_x=session.pane_x,
                    pane_right=live_p_right,
                    is_details=True,
                    at_bottom=True,
                    self_nickname=session.self_nickname,
                )
                live_cmts = (
                    live_det_parsed.posts[0].comments
                    if (live_det_parsed.posts and live_det_parsed.posts[0].dots_rect is not None)
                    else parse_details_overflow_comments(
                        snap.image_1x,
                        live_boxes,
                        pane_x=session.pane_x,
                        pane_right=live_p_right,
                        self_nickname=session.self_nickname,
                    )
                )
            else:
                live_cmts = post.comments

            identity_hits = [
                c
                for c in live_cmts
                if c.author == target_cmt.author
                and c.author_is_emoji == target_cmt.author_is_emoji
                and c.reply_to == target_cmt.reply_to
                and c.reply_to_is_emoji == target_cmt.reply_to_is_emoji
                and _lines_fuzzy_same(c.text, target_cmt.text)
            ]
            re_cmt = (
                min(identity_hits, key=lambda c: abs(c.row_rect.y - target_cmt.row_rect.y))
                if identity_hits
                else None
            )
            if re_cmt is None:
                raise MomentsError(
                    "comment_not_found",
                    "Target comment shifted out of view after window activation.",
                )
            _verify_not_self_comment(session, re_cmt)

            near_rect = Rect(
                session.pane_x,
                max(48.0, re_cmt.row_rect.y - 36.0),
                max(160.0, live_p_right - session.pane_x),
                min(240.0, snap.bounds.height - max(48.0, re_cmt.row_rect.y - 36.0)),
            )
            pre_near_deletes = find_delete_comment_boxes(
                [b for b in live_boxes if near_rect.y <= b.rect.center[1] <= near_rect.bottom]
            )
            pre_click_all = {
                int(w["window_id"])
                for w in list_all_wechat_cgwindows(session.pid, min_width=36.0, min_height=20.0)
            }
            _, col_r_live = detect_moments_column_span(
                snap.image_1x,
                session.pane_x,
                max(200.0, live_p_right - session.pane_x),
                live_boxes,
            )
            # Click to the right of `colon_x` (never pulling left into the steel-blue author nickname link!)
            click_lx = min(col_r_live - 12.0, re_cmt.colon_x + 14.0)
            click_ly = re_cmt.row_rect.center[1]
            click_screen_point(*snap.to_screen_point(click_lx, click_ly))
            time.sleep(0.34)

            # Layer-3 real-time `Delete` / `删除` circuit breaker across ALL new CGWindows + NEW local `Delete` prompts
            new_popups = list_all_wechat_cgwindows(
                session.pid,
                min_width=36.0,
                min_height=20.0,
                exclude_window_ids=pre_click_all,
            )
            for pw in new_popups:
                ps = capture_window(pw)
                if has_delete_comment_prompt(ocr_region(ps)):
                    press_escape()
                    time.sleep(0.12)
                    raise MomentsError(
                        "delete_guard_triggered",
                        "Aborted comment reply because clicking the comment triggered a 'Delete' prompt (own comment).",
                        extra={"matched_comment": re_cmt.to_dict()},
                    )

            post_click_snap = session.capture_host()
            post_near_deletes = find_delete_comment_boxes(ocr_region(post_click_snap, near_rect))
            has_new_delete = any(
                not any(
                    abs(nd.center[0] - od.center[0]) <= 18.0 and abs(nd.center[1] - od.center[1]) <= 14.0
                    for od in pre_near_deletes
                )
                for nd in post_near_deletes
            )
            if has_new_delete:
                press_escape()
                time.sleep(0.12)
                raise MomentsError(
                    "delete_guard_triggered",
                    "Aborted comment reply because a 'Delete' action appeared instead of 'Reply'.",
                    extra={"matched_comment": re_cmt.to_dict()},
                )

            min_comp_y = max(48.0, re_cmt.row_rect.y - 8.0)
            _type_and_submit_inline_comment(
                session,
                min_comp_y,
                req.comment_text,
                require_reply_placeholder=True,
            )
            return {
                "ok": True,
                "action": "reply_comment",
                "scope": req.scope,
                "chat_name": session.resolved_chat_name,
                "status": "replied",
                "dry_run": False,
                "requires_confirmation": False,
                "acted": True,
                "comment_text": req.comment_text,
                "matched_moment": post.summary_dict(),
                "matched_comment": re_cmt.to_dict(),
            }
    finally:
        with uninterruptible_cleanup():
            close_moments_session(session)
