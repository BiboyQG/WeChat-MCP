# WeChat MCP Server - Detailed Guide

This document provides detailed information about the WeChat MCP server implementation, architecture, and usage.

## Overview

Because WeChat 4.x for Mac hides its internal macOS Accessibility (`AXUIElement`) widget hierarchy, this project automates WeChat using native single-window `CGWindowListCreateImage` screen capture, Apple `Vision` (`VNRecognizeTextRequest` Accurate CJK + English refinement) OCR, dynamic 2D layout & bubble segmentation, and `CGEvent` / Accessibility input synthesis. It adapts automatically to arbitrary window dimensions, multi-monitor negative screen coordinates, tiling window managers (such as AeroSpace), and scroll-wheel reversers (such as Mos or LinearMouse).

> **Current UI preset**: WeChat for Mac **English UI + Dark Mode** (full CJK + English OCR for chat titles, contacts, and messages).

## Tools exposed to MCP clients

The server is implemented in `src/wechat_mcp/mcp_server.py` and defines four `@mcp.tool()` functions:

### `fetch_messages_by_chat`

**Signature**: `fetch_messages_by_chat(chat_name: str, last_n: int = 50) -> list[dict]`

Opens the chat for `chat_name` (first via the left session list, then via the global search box if needed). When using global search it prefers an **exact name match** in the "Contacts" section, then in the "Group Chats" section, and explicitly ignores matches under "Chat History", "Official Accounts", or "More". If no exact match is found, it does **not** fall back to the top search result; instead it returns a structured error plus up to 15 candidate names from each of "Contacts" and "Group Chats" so the LLM can choose a more specific target. Once a chat is successfully opened, it uses scrolling plus screenshots to collect the **true last** `last_n` messages, even if they span multiple screens of history. Each message is a JSON object:

```json
{
  "sender": "ME" | "OTHER" | "UNKNOWN",
  "text": "message text"
}
```

### `reply_to_messages_by_chat`

**Signature**: `reply_to_messages_by_chat(chat_name: str, reply_message: str | null = null) -> dict`

Ensures the chat for `chat_name` is open (skipping an extra click when the current chat already matches), and (optionally) sends the provided `reply_message` using the Accessibility-based `send_message` helper. This tool is intended to be driven by the LLM that is already using this MCP: first call `fetch_messages_by_chat`, then compose a reply, then call this tool with that reply. Returns:

```json
{
  "chat_name": "The chat (contact or group)",
  "reply_message": "The message that was sent (or null)",
  "sent": true
}
```

If an error occurs, the tools return an object containing an `"error"` field describing the issue.

Internally, `fetch_messages_by_chat` auto-calibrates scroll-wheel polarity using normalized row-profile cross-correlation (supporting both native macOS scrolling and third-party wheel reversers such as Mos or LinearMouse), segments 2D message bubbles and cards while excluding bare timestamps and group sender headers, and merges newly revealed history frames via semi-global suffix-to-prefix sequence alignment until `last_n` messages are collected or the top of the chat is reached.

### `add_contact_by_wechat_id`

**Signature**:\
`add_contact_by_wechat_id(wechat_id: str, friending_msg: str | null = null, remark: str | null = null, tags: str | null = null, privacy: str | null = null, hide_my_posts: bool = false, hide_their_posts: bool = false) -> dict`

Adds a new contact using a WeChat ID by driving WeChat’s built‑in “Add Contacts” and “Send Friend Request” flows via Vision OCR and visual control-state detection. It:

- Types the given `wechat_id` into the global search box via `focus_and_type_search`.
- In the floating search results popup, finds the **“Search Weixin ID:<id>”** card (scrolling if needed) and clicks it.
- Waits for the **“Add Contacts”** window and clicks **“Add to Contacts”** (failing fast and closing the dialog if WeChat reports `"User not found"` or `"Messages"`).
- Waits for the **“Send Friend Request”** window and optionally customizes:
  - The **friending message** input field.
  - The **Alias / remark** input field.
  - The **Privacy** section (`"all"` → `"Chats, Moments, WeRun, etc."` with visual state inspection/toggling of `"Hide My Posts"` and `"Hide Their Posts"`, or `"chats_only"` → `"Chats Only"`).
- Clicks **“OK”**, waits for dialog dismissal, and closes the underlying **“Add Contacts”** window cleanly.

### `publish_moment_without_media`

**Signature**:\
`publish_moment_without_media(content: str, publish: bool = true) -> dict`

Publishes (or prepares a draft of) a text-only Moments post without media across both WeChat 4.2's embedded `Discover → Moments` view (`Cmd+4`) and standalone popped-out `"Moments"` windows:

- Switches to Moments without deselecting an already-highlighted green `"Moments"` row, and locates the top-right camera (`Post`) icon across arbitrary window widths and cover photos.
- Long-presses the camera icon (`1.4s`) to open the compact text-only `"Moments"` composer dialog (or raises and clears an existing draft composer window).
- Pastes `content` via lossless clipboard snapshot/restore and verifies that the `"Post"` button transitions to enabled green.
- When `publish=False`, leaves the populated draft window open (`{"content": content, "posted": False}`); when `publish=True`, clicks `"Post"`, waits for composer closure, restores the `Chats` tab if needed, and returns `{"content": content, "posted": True}`.

## Architecture

### Core Components

The project consists of several key modules:

#### `src/wechat_mcp/mcp_server.py`

The main MCP server implementation that:

- Creates an `MCPServer` server instance (`mcp 2.x`)
- Defines the tool functions decorated with `@mcp.tool()`
  - `fetch_messages_by_chat(...)`
  - `reply_to_messages_by_chat(...)`
  - `add_contact_by_wechat_id(...)`
- Handles multiple transport types (stdio, streamable-http, sse)
- Provides the main entry point via the `main()` function

#### `src/wechat_mcp/wechat_vision.py`

Provides the native macOS visual perception layer replacing broken internal AX widget traversal:

- `list_wechat_windows` / `find_main_wechat_window` / `find_wechat_window_by_title` / `find_search_popup_window` - Enumerate on-screen WeChat `CGWindow`s (including `layer=3` floating search popups and negative multi-display coordinates).
- `capture_window` + `WindowSnapshot` - Capture single windows by `CGWindowID` at native Retina resolution alongside a `1x` logical-point RGB image and local-to-screen coordinate transforms.
- `ocr_region` - Run dual-pass Apple `Vision` Accurate OCR (`zh-Hans`/`zh-Hant`/`en-US` + `en-US` Latin refinement) in a single `VNImageRequestHandler` pass.
- `detect_main_window_layout` - Dynamically detect the 3-pane WeChat dividers (`nav_rail`, `sidebar_search_bar`, `sidebar_list`, `chat_header`, `message_area`, `composer_area`) across arbitrary window sizes and splitter widths.
- `compute_row_profile` / `estimate_vertical_shift` - Measure vertical scroll displacement via mean-centered Pearson cross-correlation.

#### `src/wechat_mcp/wechat_accessibility.py`

Holds the shared `CGEvent` input synthesis, clipboard management, OS-level window activation, and Vision-backed chat navigation / search helpers:

**Input synthesis, clipboard & scroll calibration:**

- `click_screen_point(cx, cy)` / `long_press_screen_point(cx, cy, hold_seconds)` / `click_element_center(target)` - Synthesize mouse clicks and long-presses
- `send_key_with_modifiers(keycode, flags)` / `press_escape()` - Keyboard input simulation
- `paste_text(text, select_all)` - Lossless `NSPasteboard` snapshot, paste, and restore
- `get_upward_scroll_sign(window_info, scroll_area)` / `post_scroll(center, delta_lines)` - Auto-calibrate scroll polarity (adapting to Natural Scrolling and tools such as Mos) and restore viewport position
- `activate_wechat()` / `get_wechat_ax_app()` / `ax_get()` / `axvalue_to_point()` / `axvalue_to_size()` - Foreground WeChat and inspect OS-level `AXWindow` / `AXMenuBar` attributes

**Chat navigation & global search:**

- `get_current_chat_name()` / `extract_chat_title_from_header()` / `_normalize_chat_title()` - Read active chat header title via OCR
- `collect_chat_elements()` / `find_chat_element_by_name(chat_name)` / `extract_sidebar_chat_targets()` - Enumerate visible left-sidebar chats while filtering unread badges, avatars, previews, and timestamps
- `open_chat_for_contact(chat_name)` - Open chat via sidebar first, then global search (`Contacts` → `Group Chats`, returning up to 15 candidates per category when no exact match exists)
- `focus_and_type_search(text)` / `get_search_list()` / `dismiss_search_popup_if_open()` - Drive `Cmd+F` search bar and locate the `layer=3` floating search popup
- `extract_search_entries_from_popup()` / `_select_contact_from_search_results(contact_name)` - Parse and scroll search popup sections while expanding `"View All"`

#### `src/wechat_mcp/add_contact_by_wechat_id_utils.py`

Implements the Vision-backed flow for adding contacts by WeChat ID:

- `add_contact_by_wechat_id(...)` - Drive the `"Search Weixin ID"` → `"Add Contacts"` → `"Send Friend Request"` flow with dialog cleanup on entry and exit.
- `_click_search_weixin_id_card()` / `_click_add_to_contacts_button(pid)` - Scroll and click the search ID card and `"Add to Contacts"` button.
- `compute_friend_request_field_points(bounds, boxes)` / `inspect_row_control_state(image_1x, label_rect)` - Anchor text inputs on `"Send Friend Request"` and `"Alias"` headers and visually detect/toggle left checkboxes, right switches, and green checkmarks inside rounded group cards.

#### `src/wechat_mcp/publish_moment_utils.py`

Implements the Vision-backed flow for publishing a Moments post without media:

- `publish_moment_without_media(content, publish=True)` - Support both WeChat 4.2's embedded `Discover → Moments` view (`Cmd+4`) and standalone `"Moments"` windows, long-pressing the top-right camera button to open the text-only composer dialog.
- `locate_moments_camera_button(image_1x, is_standalone)` / `is_moments_composer_boxes(bounds, boxes)` / `_is_post_button_enabled(...)` - Locate the camera icon across light/dark cover photos, distinguish the `360x400` composer dialog from standalone timeline windows, and verify green `"Post"` button activation.

#### `src/wechat_mcp/fetch_messages_by_chat_utils.py`

Implements multi-screen chat history extraction:

- `estimate_canvas_background(image_1x, message_area)` / `detect_message_bubbles(image_1x, message_area)` - Segment 2D message bubbles and cards while excluding bare timestamps and group sender headers, classifying `ME` / `OTHER` / `UNKNOWN` via green fill, left/right avatar occupancy, and horizontal margins.
- `fuse_bubbles_and_ocr(...)` / `merge_older_messages(older_visible, accumulated)` / `fetch_recent_messages(last_n, max_scrolls)` - Group multiline bubble OCR and stitch upward scroll frames via semi-global suffix-to-prefix DP alignment.

#### `src/wechat_mcp/reply_to_messages_by_chat_utils.py`

Contains the helpers used by `reply_to_messages_by_chat`:

- `compute_composer_input_point(composer_area)` / `find_input_field()` / `send_message(text)` - Focus the upper text zone above WeChat 4.2's bottom toolbar icons, paste via `NSPasteboard`, and synthesize `Return`.

#### `src/wechat_mcp/logging_config.py`

Configures dual logging:

- File handler: writes to `logs/wechat_mcp.log` (DEBUG level)
- Console handler: writes to stderr (INFO level)
- Customizable via `WECHAT_MCP_LOG_DIR` environment variable

## Logging

The project has a comprehensive logging setup:

- Logs are written to a file under the `logs/` directory (by default `logs/wechat_mcp.log`)
- Logs are also sent to the terminal (stderr)

You can customize the log directory via:

- `WECHAT_MCP_LOG_DIR` – directory path where `.log` files should be stored (defaults to `logs` under the current working directory)

## macOS Accessibility & Screen Recording requirements

Because WeChat 4.x hides its internal Accessibility tree, this project combines `CGWindow` capture + Apple `Vision` OCR with `CGEvent` / Accessibility window management:

- WeChat for Mac (`com.tencent.xinWeChat`, `4.x+`) must be running in **English UI + Dark Mode**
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
pyobjc >= 12.1                          # macOS accessibility bridge
pyobjc-framework-applicationservices   # Accessibility frameworks
pillow >= 10.0.0                        # Image processing for sender detection
mcp[cli] >= 2.3.0                       # MCP 2.x server framework & CLI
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

If you get errors about accessibility permissions:

1. Open **System Settings → Privacy & Security → Accessibility**
2. Add your terminal application (Terminal.app, iTerm2, etc.)
3. Enable the checkbox for that application
4. Restart your terminal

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
- [ ] Edit contact/group chat info
- [x] Publish moment w/o media
- [ ] Fetch moments by chat name
- [ ] Support WeChat with Chinese language
- [ ] Identify OTHER with explicit name
