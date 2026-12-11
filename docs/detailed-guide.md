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
- In the floating search results popup, finds the **“Search Weixin ID:<id>”** / **“Search WeChat ID:<id>”** card (scrolling if needed) and clicks it.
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

- Creates a `FastMCP` server instance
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

Holds the shared, low-level Accessibility helpers and WeChat UI navigation that are reused by all three tools:

**Low-level Accessibility API helpers:**

- `ax_get(element, attribute)` - Get accessibility element attributes
- `dfs(element, predicate)` - Depth-first search in accessibility tree
- `click_element_center(element)` - Synthesize mouse click
- `send_key_with_modifiers(keycode, flags)` - Keyboard input simulation
- `axvalue_to_point(ax_value)` / `axvalue_to_size(ax_value)` - Convert AXValue wrappers into Python tuples
- `get_list_center(msg_list)` / `post_scroll(center, delta_lines)` - Compute list center and send scroll-wheel events

**WeChat app interaction:**

- `get_wechat_ax_app()` - Get/activate WeChat application
- `get_current_chat_name()` - Get title of currently open chat
- `_normalize_chat_title(name)` - Strip group member count suffix like "(23)"

**Chat navigation & global search:**

- `collect_chat_elements(ax_app)` / `find_chat_element_by_name(ax_app, chat_name)` - Enumerate and resolve chats in the left session list
- `open_chat_for_contact(chat_name)` - Open chat with smart fallback behavior:
  1. First tries sidebar session list
  2. If not found, uses global search with preference for exact matches
  3. Prioritizes "Contacts" over "Group Chats"
  4. Ignores "Chat History", "Official Accounts", "Internet search results"
  5. Returns error + candidates list if no exact match found
- `find_search_field(ax_app)` / `focus_and_type_search(ax_app, text)` - Locate WeChat search input and type into it via clipboard + keyboard
- `get_search_list(ax_app)` - Find search results list
- `SearchEntry` + `_collect_search_entries(search_list)` - Collect visible rows (section headers, cards, “View All”) with Y positions
- `_build_section_headers(entries)` / `_classify_section(entry, headers)` - Map entries into "Contacts", "Group Chats", etc.
- `_find_exact_match_in_entries(entries, contact_name)` - Prefer exact contact/group matches
- `_summarize_search_candidates(entries)` - Extract up to 15 contact + group names
- `_expand_section_if_needed(search_list, section_title)` - Click "View All"
- `_select_contact_from_search_results(ax_app, contact_name)` - Smart search with scrolling that ignores non‑contact sections
- `_find_window_by_title(ax_app, title)` / `_wait_for_window(ax_app, title)` - Locate and wait for top‑level WeChat windows such as `"Add Contacts"`, `"Send Friend Request"`, or `"Moments"`
- `click_element_center(element)` / `long_press_element_center(element, hold_seconds)` - Click or long‑press the visual center of an AX element

#### `src/wechat_mcp/add_contact_by_wechat_id_utils.py`

Implements the Accessibility flow for adding contacts by WeChat ID:

- `add_contact_by_wechat_id(wechat_id, friending_msg, remark, tags, privacy, hide_my_posts, hide_their_posts)` - Drive the full "Search WeChat ID" → "Add Contacts" → "Send Friend Request" flow.
- Helper functions:
  - `_click_more_card_by_title(ax_app, label)` - Click a search result card by its visible label (e.g. `"Search WeChat ID"`)
  - `_click_add_to_contacts_button(add_contacts_window)` - Press `"Add to Contacts"` in the "Add Contacts" window
  - `_set_checkbox_state(checkbox, desired)` / `_set_checkbox_by_title(window, title, desired)` - Toggle post‑visibility checkboxes
  - `_click_privacy_option(window, label)` - Select `"Chats, Moments, WeRun, etc."` vs `"Chats Only"`
  - `_configure_friend_request_window(...)` - Apply friending message, remark, privacy, and post‑visibility settings in the `"Send Friend Request"` window

#### `src/wechat_mcp/publish_moment_utils.py`

Implements the Accessibility flow for publishing a Moments post without media:

- `publish_moment_without_media(content, publish=True)` - Drive the full `"WeChat" main window` → `"Moments"` window → long‑press `"Post"` → composer sheet → `"Post"` flow for text‑only Moments. When `publish=False`, the composer is filled but the final `"Post"` button is not clicked, leaving the sheet open.
- Helper functions:
  - `_open_moments_window(ax_app, timeout)` - Click the `"Moments"` button and wait for the `"Moments"` window
  - `_open_moment_composer(moments_window)` - Long‑press the `"Post"` button to reveal the composer sheet
  - `_find_editor_root(moments_window, timeout)` - Prefer the AXSheet composer root, fallback to the `"Moments"` window
  - `_find_moment_text_area(root)` - Locate the text entry area inside the composer
  - `_find_post_button_in_editor(root)` - Find the `"Post"` button inside the composer editor root

#### `src/wechat_mcp/fetch_messages_by_chat_utils.py`

Holds the message-list specific logic used by `fetch_messages_by_chat`:

**Message fetching:**

- `get_messages_list(ax_app)` - Find the "Messages" list in the current chat UI
- `fetch_recent_messages(last_n=100, max_scrolls=None)` - Core algorithm:
  1. Scrolls to bottom (newest messages)
  2. Repeatedly scrolls up in small steps
  3. Captures screenshot of message area at each position
  4. Collects visible messages and their positions/sizes
  5. Classifies sender as `"ME"`/`"OTHER"`/`"UNKNOWN"` using pixel analysis
  6. Merges newly revealed older messages by aligning on anchor text
  7. Continues until `last_n` messages collected or history exhausted
- `capture_message_area(msg_list)` - Take screenshot of message area
- `scroll_to_bottom(msg_list, center)` / `scroll_up_small(center)` - Scroll through message history

**Sender classification:**

- `SenderLabel = Literal["ME", "OTHER", "UNKNOWN"]` - Sender type
- `ChatMessage` - Dataclass wrapping `sender` + `text` with `.to_dict()`
- `count_colored_pixels(image, left, top, right, bottom)` - Image processing helper
- `classify_sender_for_message(image, list_origin, message_pos, message_size)` - Pixel-based heuristic used by `fetch_recent_messages`

#### `src/wechat_mcp/reply_to_messages_by_chat_utils.py`

Contains the helpers used by `reply_to_messages_by_chat` for sending messages:

- `send_message(text)` - Send a message via Accessibility API
- `find_input_field(ax_app)` - Locate chat input field
- `press_return()` - Synthesize Return key press

#### `src/wechat_mcp/logging_config.py`

Configures dual logging:

- File handler: writes to `logs/wechat_mcp.log` (DEBUG level)
- Console handler: writes to stdout (INFO level)
- Customizable via `WECHAT_MCP_LOG_DIR` environment variable

## Logging

The project has a comprehensive logging setup:

- Logs are written to a file under the `logs/` directory (by default `logs/wechat_mcp.log`)
- Logs are also sent to the terminal (stdout)

You can customize the log directory via:

- `WECHAT_MCP_LOG_DIR` – directory path where `.log` files should be stored (defaults to `logs` under the current working directory)

## macOS Accessibility & Screen Recording requirements

Because WeChat 4.x hides its internal Accessibility tree, this project combines `CGWindow` capture + Apple `Vision` OCR with `CGEvent` / Accessibility window management:

- WeChat for Mac (`com.tencent.xinWeChat`, `4.x+`) must be running in **English UI + Dark Mode**
- The Python process (or the terminal / MCP host app running it) must have **both** permissions enabled in **System Settings → Privacy & Security**:
  1. **Accessibility**
  2. **Screen & System Audio Recording**

The helper scripts and MCP tools rely on:

- Accessibility tree inspection to find chat lists, search fields, and message lists
- Screen capture to classify message senders (`ME` vs `OTHER` vs `UNKNOWN`)
- Synthetic keyboard events to search, focus inputs, and send messages

## Dependencies

From `pyproject.toml`:

```
pyobjc >= 12.1                          # macOS accessibility bridge
pyobjc-framework-applicationservices   # Accessibility frameworks
pillow >= 10.0.0                        # Image processing for sender detection
mcp[cli] >= 1.0.0                       # MCP server framework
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
