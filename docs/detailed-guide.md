# WeChat MCP Server - Detailed Guide

This document provides detailed information about the WeChat MCP server implementation, architecture, and usage.

## Overview

Because WeChat 4.x for Mac hides its internal macOS Accessibility (`AXUIElement`) widget hierarchy, this project automates WeChat using native single-window `CGWindowListCreateImage` screen capture, Apple `Vision` (`VNRecognizeTextRequest` Accurate CJK + English refinement) OCR, dynamic 2D layout & bubble segmentation, and `CGEvent` / Accessibility input synthesis. It adapts automatically to arbitrary window dimensions, multi-monitor negative screen coordinates, tiling window managers (such as AeroSpace), and scroll-wheel reversers (such as Mos or LinearMouse).

> **Supported UI presets**: WeChat for Mac (`4.x+`) across **English** and **Simplified Chinese (`简体中文`)** UI languages in both **Dark Mode** and **Light Mode** (all 4 combinations, with full CJK + English OCR for chat titles, contacts, and messages).

## Tools exposed to MCP clients

The server is implemented in `src/wechat_mcp/mcp_server.py` (using `MCPServer` from `mcp 2.x` with `ToolAnnotations`, server-level workflow `instructions`, and a worker-thread GUI mutex) and exposes eleven `@mcp.tool()` functions:

### `list_recent_chats`

**Signature**: `list_recent_chats(limit: int | null = null, unread_only: bool = false) -> dict`

Performs zero-click read-only inbox triage on WeChat's main window (never clicking into sessions, so unread badges remain intact). With default arguments (`limit=null, unread_only=false`), captures a single instant frame with zero scrolling; when `limit` (`1..100`) or `unread_only=true` needs sessions below the visible fold, scrolls the left sidebar downward and rewinds it back to the top in `finally`.

Returns `{"ok": true, "current_chat": str | null, "sidebar_collapsed": bool, "recent_chats": list[dict], "returned_count": int, "scanned_count": int, "has_more": bool}` where each session entry in `recent_chats` contains:
- Fixed keys: `{"chat_name": str, "time": str | null, "preview": str | null, "unread": bool}` (`preview` preserves original `[Draft]` / `[Someone@me]` / `[N messages]` text)
- Sparse optional keys (present only when active): `"unread_badge": "number" | "dot"`, `"unread_count": int`, `"unread_count_capped": true`, `"mentioned_me": true`, `"has_draft": true`.

### `fetch_messages_by_chat`

**Signature**: `fetch_messages_by_chat(chat_name: str | null = null, limit: int = 50, offset: int = 0, expand_forwarded: bool = true, transcribe_voice: bool = true) -> dict`

Opens the chat for `chat_name` (or reads the currently open chat when `chat_name` is omitted; active-chat matching is case-insensitive). When using global search it prefers an **exact name match** in `"Contacts"`, then `"Group Chats"`, ignoring `"Chat History"`, `"Official Accounts"`, or `"More"`. On miss it returns `{"ok": false, "error_code": "chat_not_found", "candidates": {"contacts": [...], "group_chats": [...]}}`.

Once open, it fetches up to `limit` (`1..200`) top-level messages skipping the newest `offset` (`>= 0`) top-level messages from the bottom, returning `{"ok": true, "chat_name": "...", "messages": [...], "returned_count": n, "offset": offset, "limit": limit, "has_more": bool, "next_offset": int | null}` so agents can page backward (`offset=next_offset`) without duplicating newer messages already in their context window.

- **Forwarded `Chat History` bundles (`expand_forwarded=true` by default)**: any forwarded multi-message (`Chat History` / `聊天记录`) card inside the returned `[offset, offset + limit)` slice is opened in its popup viewer, parsed into chronological `forwarded_messages` (`[{"sender", "time", "text"}]`, plus `"is_forwarded": true` on nested forwarded cards), and closed automatically while still counting as 1 top-level message for pagination.
- **Native voice-message transcription (`transcribe_voice=true` by default)**: detects `ME` and `OTHER` voice bars (`1"`..`60"` across Dark/Light Mode, CJK/English UI, narrow panes, and font scales), fuses any already-expanded neutral transcript (and optional WeChat translation) sub-bubbles into 1 top-level message, and right-clicks unexpanded voice bars in the returned `[offset, offset + limit)` page to trigger WeChat's native `Audio to Text` / `语音转文字` (polling zero-OCR 1x geometry until streaming text stabilizes, then reading via Retina 2x OCR or lossless `'transcribe'` `Copy`). Never left-clicks voice bars and never plays audio out loud; note that WeChat natively clears the voice bubble's unread red dot and persists the expanded transcript when converting (pass `transcribe_voice=false` to keep voice red dots untouched and return `"[Voice 18\"]"` placeholders with zero clicks).

Each ordinary message in `"messages"` is:

```json
{
  "sender": "ME" | "OTHER" | "UNKNOWN",
  "sender_name": "Group member nickname (sparse: included only on group OTHER bubbles when visible)",
  "text": "message text"
}
```

Voice messages include sparse voice metadata keys (`"text"` holds the pure transcript when `voice_transcribed=true`, so `reply_to_messages_by_chat(quote_message=...)` works directly on short spoken replies):

```json
{
  "sender": "OTHER",
  "text": "Transcribed spoken text (or \"[Voice 18\\\"]\" when transcribe_voice=false / failed)",
  "is_voice": true,
  "voice_duration_sec": 18,
  "voice_transcribed": true
}
```

Internally, `fetch_messages_by_chat` auto-calibrates scroll-wheel polarity and pixels-per-line gain using 16-band 2D row-profile cross-correlation (supporting both native macOS scrolling and third-party smooth/reverse wheel tools such as Mos), segments 2D message bubbles and cards while excluding bare timestamps and associating group sender headers above `"OTHER"` bubbles (omitting `"sender_name"` in 1:1 chats, `"ME"` / `"UNKNOWN"` bubbles, or when group nicknames are hidden), and merges newly revealed history frames via semi-global suffix-to-prefix sequence alignment.

### `search_chat_messages`

**Signature**: `search_chat_messages(query: str, chat_name: str | null = null, limit: int = 20, offset: int = 0, max_chats: int = 5) -> dict`

Searches WeChat's local full-text chat history across all conversations (`chat_name=null`) or within a single conversation (`chat_name="..."`) via `Cmd+F` (`Chat History` / `聊天记录`) → WeChat's standalone `Search chat history` (`SearchMsgWindow`) window, closing any newly opened search window automatically in `finally`:

- **100% unread-safe read-only operation**: never calls `open_chat_for_contact`, never clicks `Contacts` / `Group Chats` rows or the right-pane `Enter` / `进入聊天` button, and enforces monotonic single-click spacing on left-pane session switches so the main WeChat window's active chat and unread red badges stay completely untouched.
- **Ordering (`"order": "newest_first"`)**: returns matches in reverse chronological order (`newest -> oldest`), contrasting explicitly with `fetch_messages_by_chat` (`oldest -> newest`).
- **Global fair-share quota & single-chat `offset` pagination**: in global mode (`chat_name=null`), scans up to `max(20, max_chats)` matching sessions into `matched_chats` and distributes `limit` fairly across up to `max_chats` sessions (rolling unused quota forward; pass `max_chats=0` for a fast session-only index). In single-chat mode (`chat_name="..."`), supports `offset >= 0` (`next_offset`) pagination and zero-click existence verification (`ok=true, total_matches=0` when the chat exists with zero hits vs `error_code="chat_not_found"` with `candidates={"contacts": [...], "group_chats": [...]}`).

### `get_chat_info`

**Signature**: `get_chat_info(chat_name: str | null = null) -> dict`

Inspects read-only metadata for the currently open chat (`chat_name=null`) or a named contact/group/built-in session via WeChat's `Chat Info` (`...`) drawer (and the 1-on-1 Contact Profile Card), closing any opened drawer or profile card automatically in `finally`:

- **Group chats (`chat_type="group"`)**: returns `member_count`, `group_name`, `group_notice` (read-only drawer preview; never clicks `Group Notice` to avoid opening editable admin dialogs), `group_notice_truncated`, `group_remark`, `my_alias_in_group`, `members` (4-column grid captions), `members_truncated`, `mute_notifications`, `pin_to_top`, and `display_member_names` (scrolling tall drawers on compact windows if needed).
- **1-on-1 contacts (`chat_type="contact"`)**: opens the slot-0 Contact Profile Card in strictly zero-secondary-click read-only mode to extract `nickname`, `wechat_id`, `remark`, `description`, `tags` (`list[str]`), `region`, `source`, `mute_notifications`, and `pin_to_top`.
- **Built-in / drawerless sessions (`chat_type="builtin"`)**: returns `{"ok": true, "chat_name": "...", "chat_type": "builtin", "drawer_available": bool, "mute_notifications": bool | null, "pin_to_top": bool | null}` with zero unnecessary clicks on `"File Transfer"` / `"WeChat Team"`.

### `download_chat_media`

**Signature**: `download_chat_media(chat_name: str | null = null, query: str | null = null, media_type: "any" | "image" | "file" = "any", sender: "ME" | "OTHER" | "UNKNOWN" | null = null, occurrence: int = 1, output_dir: str | null = null) -> dict`

Saves an image bubble (photo, GIF, or screenshot) or file attachment card from `chat_name` (or the currently open chat when `chat_name` is omitted) to `output_dir` (defaulting to `WECHAT_MCP_DOWNLOAD_DIR` when set, else `~/Library/Caches/wechat_mcp/downloads`, allocating collision-safe `<stem>_1<ext>` filenames without overwriting existing files).

Scans newest-to-oldest (`occurrence` is `1`-based from the bottom of chat history, scrolling upward if needed and restoring the viewport to the bottom in `finally`), verifies the bubble type against WeChat's right-click context menu (automatically excluding stickers, videos, and voice bars), and extracts the highest locally cached resolution via fast security-scoped `NSURL` / pasteboard bitmap copy with automatic fallback to macOS `NSSavePanel` (`Save as…` / `Download to...` into an isolated staging directory when App Sandbox container TCC restricts direct file reads or when cloud files have not yet been downloaded). Returns `{"ok": true, "chat_name": "...", "saved_path": "/abs/path", "filename": "...", "media_type": "image" | "file", "mime_type": "...", "size_bytes": int, "sender": "ME" | "OTHER" | "UNKNOWN", "matched_text": str | null}` plus sparse `sender_name` (group `"OTHER"`), `width`/`height` (`"image"`), and `original_filename` (when sanitized or renamed).

### `reply_to_messages_by_chat`

**Signature**: `reply_to_messages_by_chat(chat_name: str, reply_message: str | list[str] | null = null, quote_message: str | null = null, quote_sender: "ME" | "OTHER" | "UNKNOWN" | null = null, quote_occurrence: int = 1, file_paths: str | list[str] | null = null) -> dict`

Ensures `chat_name` is open (reusing the active chat case-insensitively) and sends a single message bubble (`str`), multiple sequential bubbles in one call (`list[str]`), `1..9` local files/images (`file_paths` — images, PDFs, documents, archives, code, or media pasted via lossless `NSPasteboard` `NSURL` preserving original filenames; refuses with `error_code="composer_has_draft"` if an unsent user draft is already in the composer), or opens the chat without sending (`null` / empty). When both `reply_message` and `file_paths` are provided, text bubbles send first followed by files in exact list order. When `quote_message` is provided (requires non-empty `reply_message`), scrolls upward if needed to locate the `quote_occurrence`-th newest matching bubble (optionally filtered by `quote_sender` role `"ME" | "OTHER" | "UNKNOWN"` — always pass `"OTHER"` rather than a group member's `sender_name`), attaches it via WeChat's right-click `Quote` / `引用` context menu, sends the first bubble with the quote, and sends any remaining bubbles and `file_paths` sequentially. Returns (with sparse `"sent_files"` when `file_paths` is provided and sparse `"quoted"` — carrying sparse `"sender_name"` on group `"OTHER"` quotes — when `quote_message` is provided):

```json
{
  "ok": true,
  "chat_name": "Resolved chat title",
  "sent": true,
  "sent_count": 3,
  "sent_messages": ["First bubble", "Second bubble"],
  "sent_files": ["/absolute/path/to/report.pdf"],
  "quoted": {
    "sender": "OTHER",
    "sender_name": "Group member nickname (sparse: group OTHER only)",
    "text": "Matched message text"
  }
}
```

### `forward_message_by_chat`

**Signature**: `forward_message_by_chat(to_chat_name: str | list[str], from_chat_name: str | null = null, query: str | null = null, message_type: "any" | "text" | "image" | "file" | "card" | "video" = "any", sender: "ME" | "OTHER" | "UNKNOWN" | null = null, occurrence: int = 1, leave_message: str | null = null, confirm_forward: bool = false) -> dict`

Forwards an existing text bubble, photo/screenshot, video, file attachment card, or share/forwarded `Chat History` card from `from_chat_name` (defaulting to the currently open chat when `null`) to `1..9` target contacts or group chats (`to_chat_name`, deduplicating equivalent aliases such as `"File Transfer"` / `"文件传输助手"` automatically) via WeChat's native right-click `Forward...` → `SessionPickerWindow` modal:

- **Dry-run safety gate by default (`confirm_forward=false`)**: locates the source message (scrolling upward if needed), opens `SessionPickerWindow`, searches and selects all `1..9` exact target recipients (enforcing exact primary-title matching while excluding secondary subtitles like `"Include: ..."`, action rows, and ambiguous duplicate names, and checking left checkbox green pixels + right-pane counts so an already-selected item is never toggle-unchecked), then clicks `Cancel` / `取消` without sending and returns `{"ok": true, "status": "dry_run", "forwarded": false, "dry_run": true, "requires_confirmation": true, "from_chat_name": "...", "to_chat_names": [...], "recipient_count": k, "matched_message": {...}, "leave_message": ..., "next_action": "..."}`.
- **Confirmed send (`confirm_forward=true`)**: optionally pastes `leave_message` into `"Attach a message"` / `"给朋友留言"` (without pressing `Return`), verifies the bottom green confirm button count (`Send` / `发送` / `傳送` for 1 recipient or `Send To (N)` / `分别发送(N)` with `N == recipient_count`), clicks Send, confirms modal closure while checking for WeChat rejection alerts (such as contact-card-to-group restrictions), and restores the source chat viewport and clipboard in `finally`. Voice messages return `error_code="voice_not_forwardable"` with instructions to transcribe via `fetch_messages_by_chat(transcribe_voice=true)` and send via `reply_to_messages_by_chat`.

### `edit_contact_info`

**Signature**: `edit_contact_info(chat_name: str, remark: str | null = null, description: str | null = null) -> dict`

Opens the 1-on-1 contact's `Chat Info` (`...`) drawer → slot-0 contact avatar → Contact Profile / `Edit Contact` (`设置备注和标签`) form, and updates `remark` and/or `description` (`null` leaves a field unchanged; `""` clears it via `Cmd+A` + `Delete`). Returns `{"ok": true, "chat_type": "contact", "previous_chat_name": "...", "chat_name": "...", "display_name_changed": bool, "updated_fields": [...]}`.

### `edit_group_chat_info`

**Signature**: `edit_group_chat_info(chat_name: str, group_remark: str | null = null, my_alias_in_group: str | null = null) -> dict`

Opens the group chat's `Chat Info` (`...`) drawer, scrolls if needed, and updates the private local `group_remark` (`Remark` / `备注` — visible only to you, with guardrails preventing any edit to the public `Group Name` / `群聊名称`) and/or `my_alias_in_group` (`My Alias in Group` / `我在本群的昵称`). Pass `null` to leave a field unchanged or `""` to clear it. Returns `{"ok": true, "chat_type": "group", "previous_chat_name": "...", "chat_name": "...", "display_name_changed": bool, "updated_fields": [...]}`.

### `add_contact_by_wechat_id`

**Signature**:\
`add_contact_by_wechat_id(wechat_id: str, friending_msg: str | null = null, remark: str | null = null, privacy: "all" | "chats_only" = "all", hide_my_posts: bool = false, hide_their_posts: bool = false) -> dict`

Adds a new contact using a 6–20 character WeChat ID or bound phone number by driving WeChat’s built‑in “Add Contacts” and “Send Friend Request” flows via Vision OCR and visual control-state detection. Returns `{"ok": true, "status": "request_sent" | "added", ...}` on success, or `{"ok": false, "error_code": "already_contact" | "user_not_found" | "search_entry_not_found" | ..., "stage": "...", "error": "..."}`.

### `publish_moment`

**Signature**:\
`publish_moment(content: str = "", media_paths: list[str] | null = null, publish: bool = true) -> dict`

Publishes (or stages as an unposted draft when `publish=false`) a WeChat Moments post with text only, media only (`1..9` ordered images or `1` video), or both text and media:

- Validates `content` and `media_paths` upfront (checking file existence, non-zero size, supported extensions, no mixed image+video, and max 9 images / 1 video).
- For text-only posts, long-presses the Moments camera button (`1.4s`) to open the text composer; for media posts, stages numbered hardlinks/copies and drives macOS's native `NSOpenPanel` (`open-panel` / `GoToWindow` / `ListView` strict ascending filename sort) so multiple photos attach in exact `media_paths` order, discarding any stale prior draft first.
- Returns `{"ok": true, "content": content, "media_paths": [...], "media_count": k, "posted": bool}`.

## Architecture

### Core Components

The project consists of several key modules:

#### `src/wechat_mcp/mcp_server.py`

The main MCP server implementation that:

- Creates an `MCPServer` server instance (`mcp 2.x`)
- Defines the tool functions decorated with `@mcp.tool()`
  - `list_recent_chats(limit=..., unread_only=...)`
  - `fetch_messages_by_chat(...)`
  - `search_chat_messages(...)`
  - `get_chat_info(...)`
  - `download_chat_media(...)`
  - `reply_to_messages_by_chat(...)`
  - `forward_message_by_chat(...)`
  - `edit_contact_info(...)`
  - `edit_group_chat_info(...)`
  - `add_contact_by_wechat_id(...)`
  - `publish_moment(...)`
- Handles multiple transport types (stdio, streamable-http, sse)
- Provides the main entry point via the `main()` function

#### `src/wechat_mcp/wechat_vision.py`

Provides the native macOS visual perception layer replacing broken internal AX widget traversal:

- `list_wechat_windows` / `find_main_wechat_window` / `find_wechat_window_by_title` / `find_search_popup_window` / `list_wechat_overlay_windows` - Enumerate on-screen WeChat `CGWindow`s (including `layer=3` floating search popups, context-menu / profile-card / modal overlay windows, and negative multi-display coordinates).
- `capture_window` + `WindowSnapshot` - Capture single windows by `CGWindowID` at native Retina resolution alongside a `1x` logical-point RGB image and local-to-screen coordinate transforms.
- `ocr_region` - Run dual-pass Apple `Vision` Accurate OCR (`zh-Hans`/`zh-Hant`/`en-US` + `en-US` Latin refinement) in a single `VNImageRequestHandler` pass.
- `detect_main_window_layout` - Dynamically detect the 3-pane WeChat dividers (`nav_rail`, `sidebar_search_bar`, `sidebar_list`, `chat_header`, `message_area`, `composer_area`) across arbitrary window sizes and splitter widths.
- `compute_row_profile` / `estimate_vertical_shift` - Measure vertical scroll displacement via mean-centered Pearson cross-correlation.

#### `src/wechat_mcp/wechat_accessibility.py`

Holds the shared `CGEvent` input synthesis, clipboard management, OS-level window activation, and Vision-backed chat navigation / search helpers:

**Input synthesis, clipboard & scroll calibration:**

- `click_screen_point(cx, cy)` / `right_click_screen_point(cx, cy)` / `long_press_screen_point(cx, cy, hold_seconds)` / `click_element_center(target)` - Synthesize left/right mouse clicks (including Qt context-menu hover + right-click) and long-presses
- `send_key_with_modifiers(keycode, flags)` / `press_return()` / `press_escape()` - Keyboard input simulation
- `paste_text(text, select_all)` / `preserve_general_pasteboard()` / `write_file_urls_to_pasteboard(pb, file_paths)` / `clear_focused_text()` - Lossless `NSPasteboard` snapshot/restore, text & `NSURL` file pasting, and `Cmd+A` + `Delete` field clearing
- `get_upward_scroll_sign(window_info, scroll_area)` / `post_scroll(center, delta_lines)` - Auto-calibrate scroll polarity (adapting to Natural Scrolling and tools such as Mos) and restore viewport position
- `activate_wechat()` / `get_wechat_ax_app()` / `ax_get()` / `axvalue_to_point()` / `axvalue_to_size()` - Foreground WeChat and inspect OS-level `AXWindow` / `AXMenuBar` attributes

**Chat navigation & global search:**

- `get_current_chat_name()` / `extract_chat_title_from_header()` / `_normalize_chat_title()` / `locate_chat_header_more_button(image_1x, chat_header)` - Read active chat header title via OCR and locate the top-right `...` (`Chat Info`) button across Dark/Light Mode
- `inspect_recent_chats(limit, unread_only)` / `collect_chat_elements()` / `find_chat_element_by_name(chat_name)` / `extract_sidebar_chat_targets()` - Inspect active chat + structured left-sidebar session rows (delegating to `list_recent_chats_utils.py` for unread badge BFS, red-ink `[Draft]`/`[Someone@me]` verification, and optional downward scrolling with top rewind)
- `open_chat_for_contact(chat_name)` - Open chat via sidebar first, then global search (`Contacts` → `Group Chats`, returning up to 15 candidates per category when no exact match exists)
- `focus_and_type_search(text)` / `get_search_list()` / `dismiss_search_popup_if_open()` - Drive `Cmd+F` search bar and locate the `layer=3` floating search popup
- `extract_search_entries_from_popup()` / `_select_contact_from_search_results(contact_name)` - Parse and scroll search popup sections while expanding `"View All"`

#### `src/wechat_mcp/add_contact_by_wechat_id_utils.py`

Implements the Vision-backed flow for adding contacts by WeChat ID:

- `add_contact_by_wechat_id(...)` - Drive the `"Search Weixin ID"` → `"Add Contacts"` → `"Send Friend Request"` flow with dialog cleanup on entry and exit.
- `_click_search_weixin_id_card()` / `_click_add_to_contacts_button(pid)` - Scroll and click the search ID card and `"Add to Contacts"` button.
- `compute_friend_request_field_points(bounds, boxes)` / `inspect_row_control_state(image_1x, label_rect)` - Anchor text inputs on `"Send Friend Request"` and `"Alias"` headers and visually detect/toggle left checkboxes, right switches, and green checkmarks inside rounded group cards.

#### `src/wechat_mcp/publish_moment_utils.py`

Implements the Vision + `NSOpenPanel` Accessibility flow for publishing Moments posts with text, images, or video:

- `publish_moment(content="", media_paths=None, publish=True)` / `validate_moment_inputs(...)` - Support both WeChat 4.2's embedded `Discover → Moments` view (`Cmd+4`) and standalone `"Moments"` windows, long-pressing the camera button for text-only posts or selecting 1..9 ordered staged images / 1 video via macOS's native `NSOpenPanel`.
- `locate_moments_camera_button(image_1x, is_standalone)` / `is_moments_composer_boxes(bounds, boxes)` / `_is_post_button_enabled(...)` - Locate the camera icon across light/dark cover photos, distinguish the `360x400` composer dialog from standalone timeline windows, and verify green `"Post"` button activation.

#### `src/wechat_mcp/fetch_messages_by_chat_utils.py` & `src/wechat_mcp/voice_transcription_utils.py`

Implement multi-screen chat history extraction and native voice-message transcription:

- `estimate_canvas_background(image_1x, message_area)` / `detect_message_bubbles(image_1x, message_area)` - Segment 2D message bubbles and cards while excluding bare timestamps and canvas headers, classifying `ME` / `OTHER` / `UNKNOWN` via green fill, left/right avatar occupancy, and horizontal margins, and detecting group header-aligned avatars (`has_header_avatar`).
- `classify_voice_bar(...)` / `group_bubbles_with_voice_transcripts(...)` / `transcribe_voice_bubble(...)` - Detect `1"`..`60"` `ME` & `OTHER` voice bars via speaker-icon/duration/width invariants, fuse expanded neutral transcript & translation sub-bubbles into composite units before viewport clipping, trigger WeChat's right-click `Audio to Text` / `语音转文字` with zero audio playback, poll zero-OCR 1x geometry until streaming conversion settles, and extract lossless UTF-8 text via Retina 2x OCR or `'transcribe'` `Copy`.
- `fuse_bubbles_and_ocr(...)` / `merge_older_messages(older_visible, accumulated)` / `slice_messages_page(...)` / `fetch_messages_page(limit, offset, expand_forwarded, transcribe_voice)` - Group multiline bubble OCR, attach sparse `sender_name` headers above group `OTHER` bubbles, stitch upward scroll frames via semi-global suffix-to-prefix DP alignment (preserving short voice transcripts and backfilling top-clipped headers), and slice non-overlapping pagination windows.

#### `src/wechat_mcp/search_chat_messages_utils.py`

Implements zero-unread-impact local full-text chat history search via WeChat's standalone `SearchMsgWindow`:

- `detect_search_msg_window_layout(...)` / `parse_search_msg_left_rows(...)` / `parse_search_detail_entries(...)` - Dynamically detect the 4-zone `SearchMsgWindow` layout across Dark/Light Mode and font-scaled window sizes, preserve `#07C160` green-highlighted matched keywords in both session titles and single-column detail rows, and parse trilingual (`EN` / `简中` / `繁中`) match counts.
- `search_chat_messages_workflow(...)` / `verify_chat_exists_zero_click(...)` / `close_owned_search_msg_window(...)` - Drive `Cmd+F` (`Chat History`) safely into `SearchMsgWindow` with left-pane coordinate fencing, anti-double-click spacing, fair-share multi-chat quota distribution, single-chat `offset` pagination, zero-click `chat_not_found` disambiguation, and 3-stage owned-window `finally` cleanup.

#### `src/wechat_mcp/download_chat_media_utils.py`

Implements chat image and file attachment discovery and dual-channel local extraction:

- `locate_visible_media_candidates(...)` / `classify_media_context_menu(...)` - Retain textless photo bubbles, merge split screenshot fragments, recover low-contrast avatar-anchored screenshots, classify file cards vs image bubbles, and verify downloadable targets via WeChat's right-click context menu (excluding stickers, videos, and voice bars).
- `download_chat_media_from_open_chat(...)` / `finalize_downloaded_media_file(...)` - Scan newest-to-oldest across upward scroll frames, extract via transient security-scoped `NSURL` / pasteboard bitmap copy or `NSSavePanel` (`Save as…` / `Download to...`) staging directory fallback, place files atomically without overwriting existing names, and restore viewport/UI state unconditionally in `finally`.

#### `src/wechat_mcp/reply_to_messages_by_chat_utils.py`

Contains the helpers used by `reply_to_messages_by_chat`:

- `compute_composer_input_point(composer_area)` / `find_input_field()` / `send_messages(messages)` - Focus the composer text zone, paste single or multi-bubble messages via `NSPasteboard`, and synthesize `Return`.
- `send_quoted_messages(...)` / `detect_composer_quote_chip(...)` / `score_quote_candidate(...)` / `compute_safe_bubble_right_click_point(...)` / `find_quote_menu_item(...)` - Dismiss stale composer quote pills, scroll to locate target bubbles, synthesize safe non-URL right-clicks, click `Quote` / `引用`, verify post-`Return` send completion (with single upper-line focus recovery), and clean up unsent quote state on abort.
- `validate_reply_file_paths(file_paths)` / `ensure_composer_ready_for_files(...)` / `send_files(file_paths)` - Validate `1..9` regular non-empty local files, enforce pre-flight unsent-draft safety (`composer_has_draft`), paste `NSURL` items while preserving the user's clipboard until visual arrival, and confirm inline or modal file sends across Dark/Light Mode and custom `Send` shortcuts.

#### `src/wechat_mcp/forward_message_by_chat_utils.py`

Implements dry-run-gated single and multi-recipient (`1..9`) message, media, file, and card forwarding via WeChat's `SessionPickerWindow`:

- `validate_forward_arguments(...)` / `locate_visible_forward_candidates(...)` / `classify_forward_context_menu(...)` - Normalize and deduplicate `1..9` recipients, classify visible text bubbles, photos/screenshots, videos, file cards, forwarded/link cards, voice bars (`voice_not_forwardable`), and Red Packets in a single OCR pass, compute safe right-click coordinates, and locate `Forward...` / `转发...` / `轉發...`.
- `detect_session_picker_layout(...)` / `extract_picker_left_rows(...)` / `inspect_picker_right_pane(...)` / `forward_message_from_open_chat(...)` - Discover `SessionPickerWindow` across `layer == 0` and `layer == 101` without `MAIN_WINDOW_TITLES` collision, clear `XSearchField` via `Cmd+A` + `Delete` (never `Escape`), enforce 4-layer exact recipient selection with toggle-uncheck and ambiguity guards, click `Cancel` on `confirm_forward=False` or paste `leave_message` + verify green `Send To (N)` count on `confirm_forward=True`, and restore UI/scroll/pasteboard state in `finally`.

#### `src/wechat_mcp/get_chat_info_utils.py` & `src/wechat_mcp/edit_chat_info_utils.py`

Implement read-only inspection and write editing of contact and group chat metadata:

- `get_chat_info_for_open_chat(...)` / `parse_contact_profile_card(...)` / `extract_group_drawer_members(...)` / `inspect_drawer_toggle_state(...)` - Inspect group member counts, 4-column member grids, multi-frame `Group Notice` / `Remark` / `My Alias in Group` sections, right-column switch states, and 1-on-1 Contact Profile Cards (`wechat_id`, `nickname`, `remark`, `description`, `tags`, `region`, `source`) with guaranteed `finally` drawer/overlay closure.
- `edit_contact_info(...)` / `edit_group_chat_info(...)` - Drive the `Chat Info` (`...`) drawer, slot-0 contact profile card / `Edit Contact` (`设置备注和标签`) form, and group `Remark` / `My Alias in Group` controls across inline `QLineEdit` and modal dialog states, enforcing `Group Name` safety aborts and post-edit `chat_header` title readback.

#### `src/wechat_mcp/logging_config.py`

Configures dual non-propagating logging:

- Rotating file handler (`RotatingFileHandler`, `5 MB` × 3 backups): writes to `logs/wechat_mcp.log` (DEBUG level), automatically falling back to `~/Library/Logs/wechat_mcp/wechat_mcp.log` when the working directory is read-only
- Console handler: writes to stderr (INFO level)
- Customizable via `WECHAT_MCP_LOG_DIR` environment variable

## Logging

The project has a comprehensive logging setup:

- Logs are written via a `RotatingFileHandler` (`5 MB` per file, 3 backups) to `logs/wechat_mcp.log` by default, falling back to `~/Library/Logs/wechat_mcp/wechat_mcp.log` when the current working directory is read-only
- Logs are also sent to the terminal (stderr)

You can customize the log directory via:

- `WECHAT_MCP_LOG_DIR` – directory path where `.log` files should be stored (defaults to `logs` under the current working directory, with automatic fallback to `~/Library/Logs/wechat_mcp` when `cwd` is read-only)

## macOS Accessibility & Screen Recording requirements

Because WeChat 4.x hides its internal Accessibility tree, this project combines `CGWindow` capture + Apple `Vision` OCR with `CGEvent` / Accessibility window management:

- WeChat for Mac (`com.tencent.xinWeChat`, `4.x+`) must be running (**English** or **Simplified Chinese** UI, **Dark Mode** or **Light Mode**)
- The Python process (or the terminal / MCP host app running it) must have **both** permissions enabled in **System Settings → Privacy & Security**:
  1. **Accessibility**
  2. **Screen & System Audio Recording**

The helper scripts and MCP tools rely on:

- Single-window `CGWindowListCreateImage` screenshots and dynamic 2D layout/bubble segmentation
- Native Apple `Vision` (`VNRecognizeTextRequest`) OCR to read chats, search popups, dialogs, and messages
- Synthetic mouse, scroll-wheel, and keyboard `CGEvent`s to search, focus inputs, toggle controls, and send messages

## Dependencies

From `pyproject.toml`:

```
pyobjc-framework-Cocoa >= 12.1                # AppKit app/window & NSPasteboard bindings
pyobjc-framework-Quartz >= 12.1               # CGWindow capture & CGEvent input synthesis
pyobjc-framework-Vision >= 12.1               # Native Apple Vision OCR (VNRecognizeTextRequest)
pyobjc-framework-ApplicationServices >= 12.1  # macOS Accessibility (AXUIElement) frameworks
pillow >= 10.0.0                              # 2D layout, bubble segmentation & row-profile correlation
mcp[cli] >= 2.3.0                             # MCP 2.x server framework & CLI
```

## Supported Transports

The MCP server supports multiple transport protocols:

- **stdio** (default) - Standard input/output for local process communication
- **streamable-http** - HTTP-based streaming transport
- **sse** - Server-Sent Events transport

Example usage:

```bash
# stdio (default)
wechat-mcp --transport stdio

# HTTP streaming
wechat-mcp --transport streamable-http

# Server-Sent Events
wechat-mcp --transport sse
```

## Development

For local development using `uv`:

```bash
# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# Sync environment
cd WeChat-MCP
uv sync

# Run the server
uv run wechat-mcp --transport stdio
```

## Troubleshooting

### Accessibility Permissions

If mouse clicks, keyboard shortcuts, or `NSOpenPanel` interactions fail with accessibility permission errors:

1. Open **System Settings → Privacy & Security → Accessibility**
2. Add your terminal or MCP host application (Terminal.app, iTerm2, Ghostty, Claude, etc.)
3. Enable the checkbox for that application
4. Restart your terminal / MCP host application

### Screen & System Audio Recording Permissions

If `CGWindow` captures return blank frames or fail to inspect WeChat windows:

1. Open **System Settings → Privacy & Security → Screen & System Audio Recording**
2. Add the same terminal or MCP host application
3. Enable the checkbox for that application
4. Restart your terminal / MCP host application so macOS applies the updated screen-capture entitlement

### WeChat Not Found

Make sure WeChat is running before starting the MCP server. The bundle identifier is `com.tencent.xinWeChat`.

### Search Not Finding Contacts

The search implementation prefers exact matches. If a contact name is not found:

1. The server will return a list of similar candidates
2. The LLM can choose the correct one from the list
3. Make sure the contact name matches exactly (case-insensitive)

## TODO

- [x] Detect and switch to contact by clicking
- [x] Scroll to get full/more history messages
- [x] Prefer exact match in Contacts/Group Chats search results
- [x] Add contact using WeChat ID
- [x] Refactor wechat accessibility codebase
- [x] Edit contact/group chat info
- [x] Publish moment with text, images, or video
- [ ] Fetch moments by chat name
- [x] Support WeChat with Chinese language and Light Mode
- [ ] Identify OTHER with explicit name
