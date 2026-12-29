# WeChat MCP: Detailed Guide

Reference for the `wechat-mcp` server: setup, transports, configuration, the tool API, architecture, and troubleshooting. For a short introduction, see the [README](../README.md) ([中文](README_zh.md)).

## Contents

- [Overview](#overview)
- [Setup](#setup): [requirements](#requirements), [install](#install), [permissions](#permissions)
- [Running the server](#running-the-server)
- [Configuration](#configuration)
- [Tools](#tools)
  - Read: [`list_recent_chats`](#list_recent_chats), [`fetch_messages_by_chat`](#fetch_messages_by_chat), [`search_chat_messages`](#search_chat_messages), [`search_chat_history`](#search_chat_history), [`get_chat_info`](#get_chat_info), [`download_chat_media`](#download_chat_media), [`read_chat_link`](#read_chat_link), [`read_moments`](#read_moments)
  - Write: [`reply_to_messages_by_chat`](#reply_to_messages_by_chat), [`forward_message_by_chat`](#forward_message_by_chat), [`edit_contact_info`](#edit_contact_info), [`edit_group_chat_info`](#edit_group_chat_info), [`add_contact_by_wechat_id`](#add_contact_by_wechat_id), [`interact_moment`](#interact_moment), [`publish_moment`](#publish_moment)
- [Architecture](#architecture)
- [Development](#development)
- [Troubleshooting](#troubleshooting)

## Overview

WeChat 4.x for Mac hides its internal macOS Accessibility (`AXUIElement`) widget hierarchy, so this project automates WeChat from the window itself, in four stages:

1. **Capture.** Unclipped single-window `CGWindowListCreateImage(CGRectNull, ...)` screenshots by `CGWindowID` at native Retina resolution, even when WeChat is covered by other apps or pushed partly off-edge.
2. **Segment.** Dynamic 2D detection of the window layout (nav rail, chat list, chat header, message area, composer) and of message bubbles, voice bars, and cards.
3. **Read.** Apple `Vision` OCR (`VNRecognizeTextRequest`, Accurate, CJK with an English refinement pass).
4. **Act.** Process- and window-routed mouse, scroll-wheel, and Unicode keyboard input (`CGEventPostToPid` + `CGEventSetWindowLocation`) that leaves your physical cursor untouched and keeps WeChat in the background by default, using lossless `NSPasteboard` snapshot/restore only for file attachments and media clipboard copy.

The server adapts automatically to arbitrary window dimensions, multi-monitor negative screen coordinates, tiling window managers (such as AeroSpace), and scroll-wheel reversers (such as Mos or LinearMouse).

## Setup

### Requirements

- macOS. The server depends on Apple Vision, Quartz `CGWindow` capture, and the Accessibility APIs, so Windows and Linux are not supported.
- WeChat for Mac `4.2+` (`com.tencent.xinWeChat`, latest stable release), running and signed in. English and Simplified Chinese (`简体中文`) UI are supported in both Dark Mode and Light Mode (all 4 combinations, with full CJK + English OCR for chat titles, contacts, and messages).
- Python 3.12+, or [`uv`](https://docs.astral.sh/uv/), which supplies it:

  ```bash
  curl -LsSf https://astral.sh/uv/install.sh | sh
  ```

- The two macOS [permissions](#permissions) below.

### Install

The README has the setup commands for [Claude Code, Codex, and Antigravity](../README.md#quick-setup), a prompt that lets the agent run them itself, and the raw `mcpServers` JSON for other MCP clients. Other ways to install:

| Case | Command |
| --- | --- |
| Claude Code, from inside a session | `/plugin install wechat-mcp --marketplace BiboyQG/WeChat-MCP` |
| Claude Code, MCP server only, at user scope | `claude mcp add -s user wechat-mcp -- uvx --from git+https://github.com/BiboyQG/WeChat-MCP wechat-mcp` |
| Antigravity, from a local clone | `agy plugin install ./plugins/wechat-mcp` |
| PyPI release, without installing | `uvx --from wechat-mcp-server wechat-mcp` |
| PyPI release, installed | `pip install wechat-mcp-server` or `uv tool install wechat-mcp-server`, then run `wechat-mcp` |

### Permissions

Grant both permissions to the app that launches the server, which is your terminal or MCP host app (Terminal.app, iTerm2, Ghostty, Claude, and so on), in **System Settings > Privacy & Security**:

| Permission | Used for |
| --- | --- |
| **Accessibility** | Synthetic mouse, scroll-wheel, and keyboard input through `CGEvent`, and window management |
| **Screen & System Audio Recording** | Single-window `CGWindow` capture |

Restart the app after changing either one so macOS applies it.

To check both from the shell:

```bash
uvx --from git+https://github.com/BiboyQG/WeChat-MCP python -c "import Quartz, ApplicationServices as AS; print('Accessibility:', bool(AS.AXIsProcessTrusted()), 'ScreenRecording:', bool(Quartz.CGPreflightScreenCaptureAccess()))"
```

Both values should be `True`. Run the check from the same terminal or host app that launches the server, because macOS grants these permissions per app.

## Running the server

MCP clients normally start the server themselves over stdio. To run it by hand:

```bash
# stdio (default)
wechat-mcp --transport stdio

# Streamable HTTP
wechat-mcp --transport streamable-http --host 127.0.0.1 --port 8000

# Server-Sent Events
wechat-mcp --transport sse --host 127.0.0.1 --port 8000

# Protocol debugging
wechat-mcp --mcp-debug --transport stdio
```

Without an install, prefix the command with `uvx --from git+https://github.com/BiboyQG/WeChat-MCP`. From a clone, use `uv run wechat-mcp`.

| Flag | Default | Meaning |
| --- | --- | --- |
| `--transport` | `stdio` | `stdio`, `streamable-http`, or `sse` |
| `--host` | `127.0.0.1` | Bind host for `streamable-http` and `sse` |
| `--port` | `8000` | Bind port for `streamable-http` and `sse` |
| `--mcp-debug` | off | DEBUG-level logs, with function names and line numbers, for the server and the `mcp`, `anyio`, `httpx`, and `httpcore` loggers |

Tool calls run one at a time. A single strict-FIFO reentrant lock (`_FairReentrantLock`) guards all WeChat window and clipboard interaction, so concurrent calls from a client execute in exact arrival order without interleaving or waiter starvation (because all calls share one physical WeChat GUI process, concurrent multi-chat queries gain no throughput over sequential calls and should generally be issued sequentially or via global `search_chat_messages`). Multi-scroll scans emit request-scoped `notifications/progress` updates (when the client provides `_meta.progressToken`, resetting idle request timeouts in clients such as `pi`) and cooperatively honor `notifications/cancelled` / disconnects—rewinding viewports, dismissing open search popups, closing owned auxiliary windows, preserving any committed pagination checkpoint prefix, and releasing the GUI lock immediately instead of leaving zombie background workers. On protocol revision `2026-07-28`, the server also advertises the official MCP Tasks extension (`io.modelcontextprotocol/tasks`, SEP-2663), automatically promoting long-running calls into durable task handles (`tasks/get`, `tasks/cancel`, `tasks/update`).

## Configuration

| Environment variable | Default | Effect |
| --- | --- | --- |
| `WECHAT_MCP_LOG_DIR` | `logs` under the current working directory | Directory for `wechat_mcp.log`. When the working directory is read-only, the server falls back to `~/Library/Logs/wechat_mcp`. |
| `WECHAT_MCP_DOWNLOAD_DIR` | `~/Library/Caches/wechat_mcp/downloads` | Default `output_dir` for [`download_chat_media`](#download_chat_media). |
| `WECHAT_MCP_CAPTURE_BACKEND` | `auto` | Window capture backend (`auto`, `cgwindow`, or `screencapture`). `auto` probes `CGWindowListCreateImage` with a `1.5s` watchdog and stickily switches to `/usr/sbin/screencapture -x -o -l` when macOS 15+/27+ blocks or times out the obsoleted CoreGraphics bridge in unbundled daemon hosts. |
| `WECHAT_MCP_TASK_GRACE_SECONDS` | `5.0` | Inline execution grace window (seconds) for `2026-07-28` clients declaring `io.modelcontextprotocol/tasks`: fast calls return inline `CallToolResult`, while calls still running or queued past this window return `CreateTaskResult` (`resultType: "task"`). Set `0` to promote immediately. |
| `WECHAT_MCP_TASK_TTL_MS` | `600000` | Retention duration (milliseconds) for completed/cancelled/failed SEP-2663 tasks in `TaskManager`. |
| `WECHAT_MCP_TASK_POLL_INTERVAL_MS` | `1000` | Suggested `pollIntervalMs` returned in active SEP-2663 task snapshots. |
| `WECHAT_MCP_MAX_TASKS` / `WECHAT_MCP_MAX_ACTIVE_TASKS` | `128` / `16` | Maximum retained task entries and maximum concurrent active background tasks. |

### Background window-routed execution

Tools execute pointer clicks, pixel scrolling, right-click context menus (`layer=21`), auxiliary `layer=0` dialogs (`Chat History`, `SearchMsgWindow`, `SessionPickerWindow`, `Moments` text composer), `nav_rail` tab switching, and clipboard-free Unicode typing directly against WeChat's background windows without activating WeChat or moving your cursor. Pure navigation and button clicks skip `SLPS` key-window promotion so WeChat's window controls stay visually inactive, while input-focus and context-menu clicks promote key-window routing on demand (immediately restoring your prior app if WeChat's `NSMenu` handler promotes itself while opening a context menu). Only the narrow steps that macOS `WindowServer` / Cocoa / Qt strictly block while inactive (`Cmd+F` `hidesOnDeactivate` global search dropdowns, 1-on-1 Contact Profile Card popovers, `Select send date` `layer=3` calendar popovers, and sandboxed Powerbox `NSOpenPanel` / `NSSavePanel` sheets) wait for a brief keyboard-typing pause, borrow foreground focus via SkyLight for that micro-step, and immediately restore your prior frontmost app.

Logging goes to two places:

- A rotating file (`RotatingFileHandler`, `5 MB` per file, 3 backups) at DEBUG level.
- The terminal (stderr) at INFO level.

## Tools

The server exposes fifteen tools: eight that read and seven that send, download, or edit.

### Conventions

**Results.** Every tool returns a JSON object with `ok`. A failure looks like `{"ok": false, "error_code": "...", "error": "..."}` plus context keys such as `chat_name`. Error codes shared by several tools:

| `error_code` | Meaning |
| --- | --- |
| `invalid_argument` | An argument has the wrong type or is out of range. |
| `chat_not_found` | No exact match for the chat name. The payload carries `candidates`. |
| `not_a_chat_session` | `chat_name` names a non-chat sidebar folder/aggregator row (`"Minimized Groups"` / `"折叠的群聊"`, `"Official Accounts"` / `"公众号"`, `"Service Accounts"` / `"服务号"`), or `chat_name` was omitted while WeChat is currently showing a folder sub-view instead of a chat session. |
| `no_active_chat` | The chat name was omitted and no chat is open in WeChat. |
| `wechat_not_running` | WeChat (`com.tencent.xinWeChat`) is not running. |
| `screen_recording_denied` | macOS Screen & System Audio Recording permission has not been granted to the host app. |
| `window_sharing_disabled` | WeChat set `kCGWindowSharingState = 0` (`NSWindowSharingNone`), causing macOS to return all-black window captures (commonly triggered by WeChat's *"Hide current window when taking screenshot"* / `截图时隐藏当前窗口` setting). |
| `app_hidden` / `window_minimized` / `window_on_other_space` | WeChat is hidden (`Cmd+H`), minimized to the Dock (`Cmd+M`), or located on another macOS Desktop Space where `WindowServer` cannot render its live backing buffer. |
| `window_capture_failed` / `search_window_unavailable` | The target WeChat window or floating `Cmd+F` search popup closed transiently or sat off-screen when captured. |
| `unexpected_error` | Any other exception. `error` holds its message. |

**Chat names.** `fetch_messages_by_chat`, `get_chat_info`, `download_chat_media`, `read_chat_link`, `reply_to_messages_by_chat`, and `forward_message_by_chat` (for its source chat) resolve a chat name the same way. The open chat is reused when its title matches case-insensitively. Otherwise the tool looks in the sidebar, then in global search, where it prefers an **exact name match** in `"Contacts"`, then `"Group Chats"`, and ignores `"Chat History"`, `"Official Accounts"`, and `"More"`. On a miss it returns:

```text
{"ok": false, "error_code": "chat_not_found", "candidates": {"contacts": [...], "group_chats": [...]}}
```

with up to 15 candidates per category. Pick an exact display name from `candidates` or ask the user. Opening a chat marks it read in WeChat.

**Sender roles.** `sender` is `"ME"`, `"OTHER"`, or `"UNKNOWN"` (centered system cards and service notifications). Role filters such as `quote_sender` take these values, never a member nickname.

**Annotations.** Each tool declares MCP `ToolAnnotations`. They are hints to the client, and what a client does with them is up to the client. `destructiveHint` is `false` for all of them.

| Tools | `readOnlyHint` | `idempotentHint` | `openWorldHint` |
| --- | --- | --- | --- |
| `list_recent_chats`, `fetch_messages_by_chat`, `search_chat_messages`, `search_chat_history`, `get_chat_info`, `read_moments` | true | true | false |
| `read_chat_link` | true | true | true |
| `download_chat_media` | false | false | false |
| `edit_contact_info` | false | true | false |
| `edit_group_chat_info` | false | true | true |
| `reply_to_messages_by_chat`, `forward_message_by_chat`, `add_contact_by_wechat_id`, `interact_moment`, `publish_moment` | false | false | true |

### `list_recent_chats`

```text
list_recent_chats(limit: int | null = null, unread_only: bool = false,
                  offset: int = 0, last_active_on: str | null = null) -> dict
```

Zero-click, read-only inbox triage on WeChat's main window. It never clicks into a session, so unread badges remain intact (non-chat sidebar aggregator folders such as `"Minimized Groups"` / `"折叠的群聊"`, `"Official Accounts"` / `"公众号"`, and `"Service Accounts"` / `"服务号"` are filtered out automatically, and if WeChat's left pane was left inside a folder sub-view such as `< Minimized Groups`, it exits back to the top-level chat list first). With default arguments (`limit=null, unread_only=false, offset=0, last_active_on=null`) it captures a single frame and does not scroll. When `limit`, `offset`, `unread_only=true`, or `last_active_on` needs sessions below the visible fold, it scrolls the left sidebar downward and rewinds it to the top in `finally`.

Parameters:

- `limit` (`1..100`, default `null`): maximum number of sessions to return. With `null` it returns every session visible on the first screen, with `unread_only=true` every unread session found within the bounded top inbox scan, or with `last_active_on` every matching session found before passing the date horizon.
- `unread_only`: return only sessions with `unread=true` (numeric red badges, muted red dots, or `[Someone@me]` / `[有人@我]`), scanning past pinned read sessions at the top of the sidebar if needed.
- `offset` (`>= 0`, default `0`): number of matching sidebar sessions to skip from the top (`offset=next_offset` paginates deeper without repeating earlier rows).
- `last_active_on` (`"YYYY-MM-DD"`, default `null`): filter to sessions whose latest locally cached sidebar timestamp resolves to `last_active_on` (`time_status == "parsed"` and `last_message_date == last_active_on`), scanning past pinned top chats and stopping automatically once unpinned sessions are consistently older.

> **Sidebar timestamp semantics:** Each sidebar row only reflects that conversation's **latest locally cached message summary** (a chat active today has `last_message_date == today` even if it also had messages yesterday). In addition, WeChat for Mac `4.2+` renders conversation stubs without a locally cached sidebar summary (e.g. sessions inactive since a recent Mac login) as single-line title-only cards (`time: null, preview: null, time_status: "empty_in_ui"`). Never treat `empty_in_ui` rows as proof that a chat had no messages on an older date — call `search_chat_history` on specific chats when complete historical date coverage is required.

Returns:

```text
{
  "ok": true,
  "current_chat": str | null,     # active chat title, null when no chat pane is open
  "sidebar_collapsed": bool,      # true in avatar-only sidebar mode (<110pt)
  "recent_chats": [...],          # ordered top to bottom
  "returned_count": int,
  "scanned_count": int,           # unique sessions inspected across frames
  "offset": int,
  "next_offset": int | null,      # pass as offset on the next call when has_more is true
  "has_more": bool                # more matching sessions exist below the returned range
}
```

When `last_active_on` is provided, the top-level payload also includes `"last_active_on"`, `"empty_time_count"`, `"unparsed_time_count"`, and `"unknown_time_count"` (plus sparse `"scan_truncated": true` if the scroll cap is reached before crossing the date horizon).

Each entry in `recent_chats` contains:

- Fixed keys: `{"chat_name": str, "time": str | null, "last_message_date": str | null, "last_message_at": str | null, "time_status": "parsed" | "unparsed" | "empty_in_ui", "preview": str | null, "unread": bool}`. `last_message_date` is `"YYYY-MM-DD"`, `last_message_at` is `"YYYY-MM-DDTHH:MM"` (24h) when a clock time is shown or `"YYYY-MM-DD"` otherwise, and `preview` preserves the original `[Draft]` / `[Someone@me]` / `[N messages]` text.
- Sparse keys, present only when active: `"unread_badge": "number" | "dot"`, `"unread_count": int`, `"unread_count_capped": true`, `"mentioned_me": true`, `"has_draft": true`.

### `fetch_messages_by_chat`

```text
fetch_messages_by_chat(chat_name: str | null = null, limit: int = 50, offset: int = 0,
                       expand_forwarded: bool = true, transcribe_voice: bool = true) -> dict
```

Opens the chat for `chat_name`, or reads the currently open chat when `chat_name` is omitted, and returns one page of top-level messages ordered oldest to newest.

Parameters:

- `chat_name`: exact display name of the contact or group. Omit it to read whichever chat is open.
- `limit` (`1..200`, default `50`): maximum number of top-level messages in this page.
- `offset` (`>= 0`, default `0`): number of newest top-level messages at the bottom of the chat to skip. After a call with `limit=50, offset=0`, pass `offset=next_offset` to get the preceding 50 without repeating messages already in the agent's context. A forwarded `Chat History` card, or a voice message with its transcript, always counts as 1 top-level message.
- `expand_forwarded` (default `true`): any forwarded multi-message (`Chat History` / `聊天记录`) card inside the returned `[offset, offset + limit)` slice is opened in its popup viewer, parsed into chronological `forwarded_messages`, and closed automatically. Pass `false` to skip this during fast multi-chat triage.
- `transcribe_voice` (default `true`): voice messages in the returned page are transcribed through WeChat's native `Audio to Text` / `语音转文字`. See [Voice messages](#voice-messages). Pass `false` to keep voice red dots untouched and get `"[Voice 18\"]"` placeholders with zero clicks.

Returns:

```text
{
  "ok": true,
  "chat_name": str,               # resolved chat title
  "messages": [...],              # oldest -> newest
  "returned_count": int,
  "offset": int,
  "limit": int,
  "has_more": bool,               # older messages exist above this page
  "next_offset": int | null       # pass as offset on the next call when has_more is true
}
```

Each ordinary message in `messages` is:

```json
{
  "sender": "ME" | "OTHER" | "UNKNOWN",
  "sender_name": "Group member nickname (sparse: included only on group OTHER bubbles when visible)",
  "time": "WeChat canvas timestamp banner (sparse: included when a timestamp divider precedes the message)",
  "text": "message text"
}
```

`sender_name` is omitted in 1:1 chats, on `"ME"` / `"UNKNOWN"` bubbles, and when group nicknames are hidden. `time` carries the nearest preceding WeChat canvas timestamp divider (for example `"Yesterday 19:42"`, `"昨天 23:54"`, or `"14:20"`) and is omitted only when no divider is visible above the oldest scanned messages.

An expanded forwarded card also carries `forwarded_title`, `forwarded_messages` (`[{"sender", "time", "text"}]`), and `forwarded_truncated`. Actionable sub-items inside `forwarded_messages` sparsely carry 1-based `"index"` and `"kind"` (`"file"`, `"link"`, `"image"`, or `"forwarded"`), plus `"file_name"`, `"file_size"`, `"file_status"` on files, `"link_title"`, `"link_source"` on rich link cards, and `"is_forwarded": true`, `"forwarded_title"` on nested forwarded bundles. Pass `"index"` as `sub_index` to [`download_chat_media`](#download_chat_media) or [`read_chat_link`](#read_chat_link).

#### Voice messages

With `transcribe_voice=true`, the tool detects `ME` and `OTHER` voice bars (`1"`..`60"` across Dark/Light Mode, CJK/English UI, narrow panes, and font scales) and fuses any already-expanded neutral transcript (and optional WeChat translation) sub-bubbles into 1 top-level message. For unexpanded voice bars in the returned `[offset, offset + limit)` page, it right-clicks the bar to trigger WeChat's native `Audio to Text` / `语音转文字`, polls zero-OCR 1x geometry until the streaming text stabilizes, then reads the transcript via Retina 2x OCR or lossless `'transcribe'` `Copy`.

It never left-clicks voice bars and never plays audio out loud. WeChat itself clears the voice bubble's unread red dot and keeps the transcript expanded when converting.

Voice messages include sparse voice metadata keys. `text` holds the pure transcript when `voice_transcribed=true`, so `reply_to_messages_by_chat(quote_message=...)` works directly on short spoken replies:

```json
{
  "sender": "OTHER",
  "text": "Transcribed spoken text (or \"[Voice 18\\\"]\" when transcribe_voice=false / failed)",
  "is_voice": true,
  "voice_duration_sec": 18,
  "voice_transcribed": true
}
```

`voice_duration_sec` is present when the duration is legible; otherwise the placeholder is `"[Voice]"`. A failed conversion adds `"voice_error": str`.

#### How pages are assembled

Internally, `fetch_messages_by_chat` auto-calibrates scroll-wheel polarity and pixels-per-line gain using 16-band 2D row-profile cross-correlation (supporting both native macOS scrolling and third-party smooth/reverse wheel tools such as Mos), segments 2D message bubbles and cards while excluding bare timestamps and associating group sender headers above `"OTHER"` bubbles, and merges newly revealed history frames via semi-global suffix-to-prefix sequence alignment.

### `search_chat_messages`

```text
search_chat_messages(query: str, chat_name: str | null = null, limit: int = 20,
                     offset: int = 0, max_chats: int = 5) -> dict
```

Searches WeChat's local full-text chat history across all conversations (`chat_name=null`) or within a single conversation (`chat_name="..."`) via `Cmd+F` (`Chat History` / `聊天记录`) and WeChat's standalone `Search chat history` (`SearchMsgWindow`) window. Any search window it opened is closed in `finally`.

Parameters:

- `query` (required): non-empty keyword or phrase.
- `chat_name`: exact display name of a contact or group to restrict the search to. Omit it to search globally.
- `limit` (`1..100`, default `20`): maximum number of matched messages to return.
- `offset` (`>= 0`, default `0`): number of newest matches to skip when paginating within one chat. `offset > 0` requires `chat_name`.
- `max_chats` (`0..20`, default `5`): in global mode, the maximum number of matching sessions to expand for message details.

Behavior:

- **100% unread-safe read-only operation**: never calls `open_chat_for_contact`, never clicks `Contacts` / `Group Chats` rows or the right-pane `Enter` / `进入聊天` button, and enforces monotonic single-click spacing on left-pane session switches so the main WeChat window's active chat and unread red badges stay completely untouched.
- **Ordering (`"order": "newest_first"`)**: returns matches in reverse chronological order (`newest -> oldest`), the opposite of `fetch_messages_by_chat` (`oldest -> newest`).
- **Global fair-share quota**: in global mode, scans up to `max(20, max_chats)` matching sessions into `matched_chats` and distributes `limit` fairly across up to `max_chats` sessions, rolling unused quota forward, so a single high-volume group does not starve other matches. Pass `max_chats=0` for a fast session-only index.
- **Single-chat pagination**: with `chat_name` set, supports `offset >= 0` (`next_offset`) pagination with dynamically `offset`-scaled scroll budgets (adding sparse `"scan_truncated": true` only if the scroll cap is reached before `offset + limit` or the end of matches) and zero-click existence verification. A chat that exists with zero hits returns `ok=true, total_matches=0`; a chat that does not exist returns `error_code="chat_not_found"` with `candidates`.

Returns:

```text
{
  "ok": true,
  "query": str,                   # normalized query
  "scope": "global" | "chat",
  "order": "newest_first",
  "chat_name": str,               # only when scope == "chat"
  "total_matches": int,           # only when scope == "chat"
  "matches": [{"chat_name": str, "sender": str, "time": str | null, "text": str}],
  "matched_chats": [{"chat_name": str, "match_count"?: int, "returned_count"?: int, ...}],
  "returned_count": int,
  "offset": int,
  "limit": int,
  "has_more": bool,
  "next_offset": int | null       # sparse "scan_truncated": true when scroll cap is reached (scope == "chat")
}
```

`matches` are ordered newest to oldest within each session.

### `search_chat_history`

```text
search_chat_history(chat_name: str | null = null,
                    category: "all" | "files" | "media" | "links" | "music" | "mini_programs" | "channels" = "all",
                    query: str | null = null,
                    date_from: str | null = null, date_to: str | null = null,
                    limit: int = 20, offset: int = 0) -> dict
```

Browses or filters a conversation's local history by date range (`YYYY-MM-DD`) and/or WeChat `Search Chat History` category tab (`files`, `media`, `links`, `music`, `mini_programs`, `channels`) without downloading attachments. Any search window or calendar popover it opens is closed in `finally`.

Parameters:

- `chat_name`: exact display name of the contact or group (emoji-bearing group titles and Vision OCR emoji lookalikes are matched and canonicalized to WeChat's true Unicode window title when available). Omit it to inspect whichever chat is currently open.
- `category`: `"all"` (default), `"files"`, `"media"`, `"links"`, `"music"`, `"mini_programs"`, or `"channels"`.
- `query`: optional search keyword. Omit it (`null`) to list all items matching `date_from`/`date_to` or `category`. With `category="media"`, searches text inside images (`"Search for Text in Images"`).
- `date_from`, `date_to`: optional inclusive `"YYYY-MM-DD"` bounds. Pass identical `date_from` and `date_to` to inspect a single calendar day.
- `limit` (`1..100`, default `20`), `offset` (`>= 0`, default `0`): non-overlapping pagination controls.

Behavior:

- **Zero-switch keyword fast path**: when `category == "all"` and `query` is non-empty, automatically uses WeChat's global `Search chat history` window without switching the main window's active chat or clearing unread badges (also supporting drawerless built-in sessions such as `"File Transfer"`).
- **Per-chat category & date window**: when `category != "all"` or `query` is `null`, drives `<chat>`'s `Search Chat History` window (`UniqueChatSearchMsgWindow`) directly via the chat header's `[💬...]` history button (with automatic fallback to `Chat Info (...) -> Search Chat History`) in background window-routed mode without stealing foreground focus — supporting contacts, groups, and built-in sessions such as `"File Transfer"`, and automatically normalizing off-screen frames or macOS Stage Manager side-strip thumbnails before capture. Opening a chat that is not currently active marks it read in WeChat.
- **Native calendar jump (`"order": "oldest_first"`)**: when `category == "all"`, `query == null`, and `date_from` is set, drives WeChat's `Date` (`Select send date`) `layer=3` calendar picker (borrowing a brief typing-pause-aware foreground lease to open the popup, releasing focus immediately after day selection when Stage Manager is off so timeline scrolling continues in the background, or holding the lease until cleanup when Stage Manager is active) to jump to the earliest active day in `[date_from, date_to]` (returning `items=[]` immediately when no day in range has messages) and scans forward chronologically (`oldest_first`) until passing `date_to`. All other modes scan in `"newest_first"` order.
- **Built-in notification session fallback (`"source": "main_chat_pane"`)**: built-in notification sessions equipped with a message canvas (such as `"Weixin Team"` / `"WeChat Team"` / `"微信团队"`, which lack a header history button and `Chat Info` drawer) automatically fall back when `category == "all"` to read-only backward paging over the open main chat pane (`expand_forwarded=false, transcribe_voice=false`), resolving centered timestamp dividers against `[date_from, date_to]` and `query` (composer-less views without a message canvas, such as `"Weixin Pay"` or `"Service Notifications"`, return `error_code="history_window_unsupported"`).

Returns:

```text
{
  "ok": true,
  "chat_name": str,               # true Unicode chat name when available
  "category": "all" | "files" | "media" | "links" | "music" | "mini_programs" | "channels",
  "query": str | null,
  "date_from": str | null,
  "date_to": str | null,
  "order": "oldest_first" | "newest_first",
  "items": [...],
  "returned_count": int,
  "offset": int,
  "limit": int,
  "has_more": bool,
  "next_offset": int | null       # sparse "scan_truncated": true + "oldest_scanned_date" / "newest_scanned_date" when scroll cap is reached
}
```

Item schemas by `category`:

- `"all"`: `{"chat_name", "sender", "time", "date", "text"}`
- `"files"`: `{"chat_name", "category": "files", "filename", "sender", "time", "date", "file_size", "size_bytes", "text"}`
- `"links" | "music" | "mini_programs" | "channels"`: `{"chat_name", "category", "title", "source", "sender", "time", "date", "text"}`
- `"media"`: `{"chat_name", "category": "media", "time_bucket", "bucket_date_range", "media_kind": "image" | "video", "duration"?, "text"}` (adds `"date_filter_granularity": "bucket"` on the top-level payload when `date_from` or `date_to` is active).

### `get_chat_info`

```text
get_chat_info(chat_name: str | null = null) -> dict
```

Inspects read-only metadata for the currently open chat (`chat_name=null`) or a named contact, group, or built-in session via WeChat's `Chat Info` (`...`) drawer and, for 1-on-1 chats, the Contact Profile Card. Any drawer or profile card it opened is closed in `finally`. Naming a chat that is not open switches WeChat to that session; no settings or messages are modified.

The payload depends on `chat_type`:

- **Group chats (`chat_type="group"`)**: `member_count`, `group_name`, `group_notice` (read-only drawer preview; the tool never clicks `Group Notice`, to avoid opening editable admin dialogs), `group_notice_truncated`, `group_remark`, `my_alias_in_group`, `members` (4-column grid captions), `members_truncated`, `mute_notifications`, `pin_to_top`, and `display_member_names`. Tall drawers on compact windows are scrolled if needed.
- **1-on-1 contacts (`chat_type="contact"`)**: opens the slot-0 Contact Profile Card in strictly zero-secondary-click read-only mode to extract `nickname`, `wechat_id`, `remark`, `description`, `tags` (`list[str]`), `region`, `source`, `mute_notifications`, and `pin_to_top`.
- **Built-in / drawerless sessions (`chat_type="builtin"`)**, such as `"File Transfer"` / `"WeChat Team"`: `{"ok": true, "chat_name": "...", "chat_type": "builtin", "drawer_available": bool, "mute_notifications": bool | null, "pin_to_top": bool | null}`, with zero unnecessary clicks.

### `download_chat_media`

```text
download_chat_media(chat_name: str | null = null, query: str | null = null,
                    media_type: "any" | "image" | "file" = "any",
                    sender: "ME" | "OTHER" | "UNKNOWN" | null = null,
                    occurrence: int = 1, output_dir: str | null = null,
                    forwarded_query: str | null = null,
                    forwarded_occurrence: int | null = null,
                    sub_index: int | list[int] | null = null,
                    max_size_mb: float = 100.0) -> dict
```

Saves an image bubble (photo, GIF, or screenshot) or file attachment card from `chat_name` — or from inside a forwarded `Chat History` / `Group Chat History` / `聊天记录` bundle (`depth <= 2`) — to a local directory, so multimodal agents and local tools can inspect it directly.

Parameters:

- `chat_name`: exact display name of the contact or group. Omit it to use the open chat.
- `query`: filename, file extension (for example `".pdf"`), or visible text inside a file card or text-bearing screenshot. Omit it to match any media bubble, including textless photos.
- `media_type`: `"any"` (default, image bubbles or file cards), `"image"` (photos, GIFs, screenshots), or `"file"` (file attachment cards). Stickers, videos, and voice bars are excluded automatically.
- `sender`: optional sender role filter on the top-level bubble (pass `"OTHER"` when targeting a forwarded card sent by another member in a group chat).
- `occurrence`: `1`-based match index (`1` is the newest match in the main chat, or the first matching sub-item top-to-bottom inside a forwarded `Chat History` popup).
- `output_dir`: destination directory. Defaults to `WECHAT_MCP_DOWNLOAD_DIR` when set, else `~/Library/Caches/wechat_mcp/downloads`. Filenames are allocated collision-safe as `<stem>_1<ext>`, without overwriting existing files.
- `forwarded_query`: optional title, preview line substring, or sender nickname of an outer forwarded `Chat History` card. Setting any of `forwarded_query`, `forwarded_occurrence`, or `sub_index` activates forwarded-bundle extraction mode.
- `forwarded_occurrence`: optional `1`-based match index scanning newest to oldest among matching outer forwarded cards (defaults to `1` in forwarded mode).
- `sub_index`: optional `1`-based sub-message `index` from `fetch_messages_by_chat`'s `forwarded_messages` (or a 2-element `[outer_idx, inner_idx]` list for a nested depth-2 bundle).
- `max_size_mb` (`0.1..2048.0`, default `100.0`): zero-click safety limit in MiB for undownloaded file cards; oversized undownloaded files fail immediately with `error_code="file_too_large"` without triggering a download.

The tool scans newest to oldest, scrolling upward if needed and restoring the viewport to the bottom in `finally`. It verifies the target against WeChat's right-click context menu (for undownloaded forwarded files, triggering WeChat's preview download while releasing focus during background progress polling), then extracts the highest locally cached resolution via security-scoped `NSURL` / pasteboard bitmap copy or macOS `NSSavePanel` (`Save as…` / `Download to...`).

Returns:

```text
{
  "ok": true,
  "chat_name": str,
  "saved_path": "/abs/path",
  "filename": str,
  "media_type": "image" | "file",
  "mime_type": str,
  "size_bytes": int,
  "sender": "ME" | "OTHER" | "UNKNOWN",
  "matched_text": str | null
}
```

plus sparse `sender_name` (group `"OTHER"`), `width` / `height` (`"image"`), `original_filename` (when sanitized or renamed), and sparse `forwarded_title`, `sub_index`, `sub_sender`, `sub_time` when extracted from a forwarded bundle.

### `read_chat_link`

```text
read_chat_link(chat_name: str | null = null, query: str | null = null,
               sender: "ME" | "OTHER" | "UNKNOWN" | null = null,
               occurrence: int = 1, forwarded_query: str | null = null,
               forwarded_occurrence: int | null = null,
               sub_index: int | list[int] | null = null,
               include_content: bool = true, max_scrolls: int = 2) -> dict
```

Resolves the full `http(s)` URL — and optionally reads the rendered article body — from a rich `[Link]` share card in a WeChat chat or inside a forwarded `Chat History` / `Group Chat History` / `聊天记录` bundle (`depth <= 2`).

Parameters:

- `chat_name`: exact display name of the contact or group. Omit it to read from the open chat.
- `query`: optional substring matching the link card's title, source attribution, or summary preview.
- `sender`: optional sender role filter on the top-level chat bubble.
- `occurrence`: `1`-based match index (`1` is the newest matching link card in the main chat, or the first matching link sub-item top-to-bottom inside a forwarded popup).
- `forwarded_query`, `forwarded_occurrence`, `sub_index`: optional forwarded-bundle addressing parameters (`depth <= 2`), identical to [`download_chat_media`](#download_chat_media).
- `include_content` (default `true`): OCRs rendered article text inside WeChat's built-in browser window (`WeChat (Window)`), useful for WeChat Official Account (`mp.weixin.qq.com`) posts that block headless external HTTP scrapers. Pass `false` when only `url` is needed.
- `max_scrolls` (`0..10`, default `2`): number of downward background scroll steps when `include_content=true` (`0` reads only the initial viewport).

Returns:

```text
{
  "ok": true,
  "chat_name": str,
  "url": "https://...",
  "link_title": str | null,
  "link_source": str | null,
  "sender": "ME" | "OTHER" | "UNKNOWN",
  "matched_text": str | null,
  "content": str | null,
  "content_truncated": bool
}
```

plus sparse `sender_name` (group `"OTHER"`), sparse `content_error` (non-fatal if URL extraction succeeded while article body OCR failed), and sparse `forwarded_title`, `sub_index`, `sub_sender`, `sub_time` in forwarded mode. All newly opened `WeChat (Window)` and `Chat History` popups are closed in LIFO order in `finally`.

### `reply_to_messages_by_chat`

```text
reply_to_messages_by_chat(chat_name: str, reply_message: str | list[str] | null = null,
                          quote_message: str | null = null,
                          quote_sender: "ME" | "OTHER" | "UNKNOWN" | null = null,
                          quote_occurrence: int = 1,
                          file_paths: str | list[str] | null = null) -> dict
```

Ensures `chat_name` is open, then sends text bubbles, local files, or a quoted reply. With nothing to send, it only opens the chat.

Parameters:

- `chat_name` (required): exact contact or group display name. It is required so a reply cannot go to the wrong chat; call `list_recent_chats` first if you need the open chat's name.
- `reply_message`: a `str` sends a single bubble. A `list[str]` sends multiple sequential bubbles in one call. `null` or empty opens the chat without sending text, or sends only `file_paths`.
- `quote_message`: text of the bubble to quote, either the exact message or a distinctive substring from `fetch_messages_by_chat`. Requires a non-empty `reply_message`. The tool scrolls upward if needed to locate the `quote_occurrence`-th newest matching bubble, attaches it via WeChat's right-click `Quote` / `引用` context menu, sends the first bubble with the quote, and then sends any remaining bubbles and `file_paths` sequentially. Short tokens (`<=4` ASCII characters like `"ok"`, or `<=2` CJK characters like `"好的"`) match full bubble text only.
- `quote_sender`: optional role filter (`"ME"`, `"OTHER"`, or `"UNKNOWN"`) to disambiguate repeated messages. Always pass `"OTHER"` rather than a group member's `sender_name`.
- `quote_occurrence`: `1`-based match index scanning newest to oldest.
- `file_paths`: one path or a list of `1..9` local files (images, PDFs, documents, archives, code, or media), pasted via lossless `NSPasteboard` `NSURL` so original filenames are preserved. Symbolic links resolve to their target path. When both `reply_message` and `file_paths` are provided, text bubbles send first, followed by files in exact list order. When quoting with files, include a short text caption so the quoted bubble sends first.

If an unsent user draft is already in the composer, a call with `file_paths` refuses with `error_code="composer_has_draft"`, so unfinished drafts are never sent by accident.

Returns, with sparse `sent_files` when `file_paths` is provided and sparse `quoted` when `quote_message` is provided (`quoted` carries sparse `sender_name` on group `"OTHER"` quotes):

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

On failure the payload still reports accurate partial progress in `sent`, `sent_count`, `sent_messages`, and `sent_files`. A failed file send adds `failed_file`.

### `forward_message_by_chat`

```text
forward_message_by_chat(to_chat_name: str | list[str], from_chat_name: str | null = null,
                        query: str | null = null,
                        message_type: "any" | "text" | "image" | "file" | "card" | "video" = "any",
                        sender: "ME" | "OTHER" | "UNKNOWN" | null = null,
                        occurrence: int = 1, leave_message: str | null = null,
                        confirm_forward: bool = false) -> dict
```

Forwards an existing text bubble, photo/screenshot, video, file attachment card, or share/forwarded `Chat History` card to `1..9` target contacts or group chats via WeChat's native right-click `Forward...` → `SessionPickerWindow` modal, without downloading and re-uploading.

Parameters:

- `to_chat_name` (required): one exact display name or a list of `1..9`. Equivalent aliases such as `"File Transfer"` / `"文件传输助手"` are deduplicated automatically.
- `from_chat_name`: source contact or group. Omit it to forward from the currently open chat.
- `query`: text, filename, or card-title keyword that identifies the source message. Short tokens (`<=4` ASCII / `<=2` CJK) match full bubble text only. Omit it to take the `occurrence`-th most recent message matching `message_type` and `sender`, for example `message_type="image", occurrence=1` for the newest photo.
- `message_type`: `"any"` (default), `"text"`, `"image"`, `"file"`, `"card"` (links, Mini Programs, Official Accounts, Contact Cards, or forwarded `Chat History` bundles), or `"video"`.
- `sender`: optional sender role filter on the source message.
- `occurrence`: `1`-based match index scanning newest to oldest.
- `leave_message`: optional note sent alongside the forwarded item (`"Attach a message"` / `"给朋友留言"`).
- `confirm_forward`: safety gate, `false` by default.

The two modes:

- **Dry run (`confirm_forward=false`)**: locates the source message (scrolling upward if needed), opens `SessionPickerWindow`, and searches and selects all `1..9` exact target recipients. Selection enforces exact primary-title matching, excludes secondary subtitles like `"Include: ..."`, action rows, and ambiguous duplicate names, and checks left checkbox green pixels plus right-pane counts so an already-selected item is never toggle-unchecked. It then clicks `Cancel` / `取消` without sending and returns `{"ok": true, "status": "dry_run", "forwarded": false, "dry_run": true, "requires_confirmation": true, "from_chat_name": "...", "to_chat_names": [...], "recipient_count": k, "matched_message": {...}, "leave_message": ..., "next_action": "..."}`.
- **Confirmed send (`confirm_forward=true`)**: optionally pastes `leave_message` into `"Attach a message"` / `"给朋友留言"` (without pressing `Return`), verifies the bottom green confirm button count (`Send` / `发送` / `傳送` for 1 recipient or `Send To (N)` / `分别发送(N)` with `N == recipient_count`), clicks Send, confirms modal closure while checking for WeChat rejection alerts (such as contact-card-to-group restrictions), and restores the source chat viewport and clipboard in `finally`. `status` is `"forwarded"`.

`matched_message` holds `sender`, `message_type`, and `text`, plus sparse `sender_name` and `filename`.

Run with `confirm_forward=false` first, unless the user has already confirmed the exact message and recipients, then call again with `confirm_forward=true`.

WeChat does not support forwarding voice messages. They return `error_code="voice_not_forwardable"`; transcribe via `fetch_messages_by_chat(transcribe_voice=true)` and send the text via `reply_to_messages_by_chat` instead.

### `edit_contact_info`

```text
edit_contact_info(chat_name: str, remark: str | null = null, description: str | null = null) -> dict
```

Opens the 1-on-1 contact's `Chat Info` (`...`) drawer → slot-0 contact avatar → Contact Profile / `Edit Contact` (`设置备注和标签`) form, and updates `remark` and/or `description`. `null` leaves a field unchanged; `""` clears it via `Cmd+A` + `Delete`. Clearing `remark` returns the contact to their original nickname.

Returns `{"ok": true, "chat_type": "contact", "previous_chat_name": "...", "chat_name": "...", "display_name_changed": bool, "updated_fields": [...]}`. Use the returned `chat_name` in subsequent calls.

### `edit_group_chat_info`

```text
edit_group_chat_info(chat_name: str, group_remark: str | null = null, my_alias_in_group: str | null = null) -> dict
```

Opens the group chat's `Chat Info` (`...`) drawer, scrolls if needed, and updates one or both fields. Pass `null` to leave a field unchanged or `""` to clear it.

- `group_remark` (`Remark` / `备注`): a private local remark, visible only to you. Guardrails prevent any edit to the public `Group Name` / `群聊名称`.
- `my_alias_in_group` (`My Alias in Group` / `我在本群的昵称`): your own display alias in this group, visible to group members.

Returns `{"ok": true, "chat_type": "group", "previous_chat_name": "...", "chat_name": "...", "display_name_changed": bool, "updated_fields": [...]}`. Use the returned `chat_name` in subsequent calls.

### `add_contact_by_wechat_id`

```text
add_contact_by_wechat_id(wechat_id: str, friending_msg: str | null = null, remark: str | null = null,
                         privacy: "all" | "chats_only" = "all",
                         hide_my_posts: bool = false, hide_their_posts: bool = false) -> dict
```

Adds a new contact by driving WeChat's built-in "Add Contacts" and "Send Friend Request" flows via Vision OCR and visual control-state detection.

Parameters:

- `wechat_id` (required): the target user's 6 to 20 character WeChat ID or bound phone number.
- `friending_msg`: optional verification greeting entered under "Send Friend Request".
- `remark`: optional remark / alias assigned to the contact.
- `privacy`: `"all"` (default) selects "Chats, Moments, WeRun, etc." and applies `hide_my_posts` / `hide_their_posts`. `"chats_only"` selects "Chats Only".
- `hide_my_posts`: hide your Moments posts from this contact when `privacy == "all"`.
- `hide_their_posts`: hide their Moments posts when `privacy == "all"`.

Returns `{"ok": true, "status": "request_sent" | "added", ...}` on success, or `{"ok": false, "error_code": "already_contact" | "user_not_found" | "search_entry_not_found" | ..., "stage": "...", "error": "..."}`.

### `read_moments`

```text
read_moments(
    chat_name: str | null = null,
    scope: "timeline" | "contact" | "self" | null = null,
    limit: int = 10,
    offset: int = 0,
    include_interactions: bool = true,
) -> dict
```

Reads WeChat Moments posts in `newest_first` order from the global timeline (`scope="timeline"`), a specific 1-on-1 contact's personal Moments album (`scope="contact"`), or the logged-in user's own Moments album (`scope="self"`), automatically filtering `Sponsored` / `广告` ad cards and deduplicating `Pin` / `置顶` album posts.

Parameters:

- `chat_name`: exact display name (remark or nickname) of a 1-on-1 contact for `scope="contact"`. Must be `null` when `scope` is `"timeline"` or `"self"`. Group chats and built-in accounts return `error_code="chat_type_mismatch"`; `"Chats Only"` / hidden contacts without a Moments entry return `error_code="moments_unavailable"`.
- `scope`: `"timeline"` (default when `chat_name` is `null`), `"contact"` (default when `chat_name` is provided), or `"self"`.
- `limit` (`1..30`, default `10`) and `offset` (`>= 0`, default `0`): non-overlapping `newest_first` pagination (`offset=next_offset`).
- `include_interactions`: when `true` (default), includes `likes` (`list[str]`) and `comments` (`[{"comment_index", "author", "reply_to", "text"}]`) on each returned Moment (drilling into each returned row's `Details` / `详情` view and returning via `<` Back on personal albums). Pass `false` for fast album caption/date/media scanning without opening `Details`.

Returns `{"ok": true, "scope": scope, "chat_name": str | null, "self_nickname": str | null, "order": "newest_first", "visibility_notice": str | null, "moments": [...], "returned_count": int, "offset": offset, "limit": limit, "has_more": bool, "next_offset": int | null}`.

### `interact_moment`

```text
interact_moment(
    action: "like" | "unlike" | "comment" | "reply_comment",
    chat_name: str | null = null,
    scope: "timeline" | "contact" | "self" | null = null,
    query: str | null = null,
    author: str | null = null,
    occurrence: int = 1,
    comment_text: str | null = null,
    reply_to_author: str | null = null,
    reply_to_query: str | null = null,
    comment_index: int | null = null,
    comment_occurrence: int = 1,
    confirm: bool = false,
) -> dict
```

Likes, unlikes, comments on, or replies to another user's comment on a WeChat Moment. Defaults to `confirm=false` (dry-run preview), verifying `matched_moment` (plus live `already_liked` / `would_act` state from the `••` popover or `matched_comment`) without mutating state.

Parameters:

- `action`: `"like"`, `"unlike"`, `"comment"`, or `"reply_comment"`.
- `chat_name`, `scope`: target Moments surface (`"timeline"`, `"contact"`, or `"self"`).
- `query`, `author`, `occurrence`: post selectors (`scope="timeline"` requires at least one of `author` or `query`, and pure-emoji `author` values also require `query`).
- `comment_text`: required non-empty text when `action` is `"comment"` or `"reply_comment"` (`null` for `"like"` / `"unlike"`).
- `reply_to_author`, `reply_to_query`, `comment_index`, `comment_occurrence`: comment selectors for `action="reply_comment"`. Clicking the logged-in user's own comment in WeChat triggers `Delete` instead of `Reply`, so self-comment replies are blocked statically (`error_code="cannot_reply_to_self_comment"`) and guarded at runtime (`error_code="delete_guard_triggered"`).
- `confirm`: `false` (default) performs a dry-run preview; `true` executes the action (`"like"` / `"unlike"` are idempotent, returning `status="already_liked"` or `"not_liked"` when already in the target state).

### `publish_moment`

```text
publish_moment(content: str = "", media_paths: list[str] | null = null, publish: bool = true) -> dict
```

Publishes a WeChat Moments post with text only, media only, or both. With `publish=false` it fills in the composer and leaves the unposted draft open for review.

Parameters:

- `content`: text caption. Required when `media_paths` is empty, optional otherwise.
- `media_paths`: either `1..9` image files (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.heic`, `.bmp`, `.tiff`), attached in exact list order, or `1` video file (`.mp4`, `.mov`, `.m4v`).
- `publish`: `true` (default) clicks "Post". `false` stops at the populated composer.

How it runs:

- Validates `content` and `media_paths` upfront (checking file existence, non-zero size, supported extensions, no mixed image+video, and max 9 images / 1 video).
- For text-only posts, long-presses the Moments camera button (`1.4s`) to open the text composer. For media posts, stages numbered hardlinks/copies and drives macOS's native `NSOpenPanel` (`open-panel` / `GoToWindow` / `ListView` strict ascending filename sort) so multiple photos attach in exact `media_paths` order, discarding any stale prior draft first.

Returns `{"ok": true, "content": content, "media_paths": [...], "media_count": k, "posted": bool}`.

## Architecture

The package lives in `src/wechat_mcp`. `mcp_server.py` defines the tools, `wechat_vision.py`, `wechat_input.py`, `wechat_accessibility.py`, and `wechat_errors.py` provide perception, background window-routed input, and structured diagnostics, and each tool's workflow sits in its own `*_utils.py` module.

### `mcp_server.py`, `operation_monitor.py` & `tasks_extension.py`

The entry point, `wechat_mcp.mcp_server:main`, exposed as the `wechat-mcp` script. Together with `operation_monitor.py` and `tasks_extension.py`, it:

- Creates the `MCPServer` instance (`mcp 2.x`) with server-level workflow `instructions`, the SEP-2663 `WeChatTasksExtension` (`io.modelcontextprotocol/tasks`), capability-checking subscription middleware, and a graceful shutdown lifespan
- Registers the fifteen `@mcp.tool()` functions with their `ToolAnnotations`
- Serializes WeChat window and clipboard interaction behind a strict-FIFO cancellable worker-thread GUI lock (`_FairReentrantLock` / `_run_serialized`) that emits queued keepalive progress and drops cancelled waiters before they touch WeChat UI
- Bridges synchronous Vision/GUI worker threads to async MCP request streams via `ContextVar`-bound `OperationMonitor` (`notifications/progress` coalescing, cooperative `OperationCancelledError(BaseException)` abort, and `uninterruptible_cleanup()` UI restoration shielding)
- Serves `tasks/get`, `tasks/cancel`, and `tasks/update` on `2026-07-28` connections with grace-window automatic task promotion and Streamable HTTP `Mcp-Name` routing header validation
- Handles the three transports (stdio, streamable-http, sse)

### `wechat_vision.py`

Provides the native macOS visual perception layer replacing broken internal AX widget traversal:

- `list_wechat_windows` / `find_main_wechat_window` / `diagnose_missing_main_window` / `find_wechat_window_by_title` / `find_search_popup_window` / `list_wechat_overlay_windows` - Enumerate on-screen WeChat `CGWindow`s (including `layer=3` floating search popups, context-menu / profile-card / modal overlay windows, and negative multi-display coordinates) and diagnose `app_hidden`, `window_minimized`, and `window_on_other_space` states.
- `capture_window` + `WindowSnapshot` - Capture single windows by `CGWindowID` via unclipped `Quartz.CGRectNull` backing-store reads at native Retina resolution alongside a `1x` logical-point RGB image, local-to-screen coordinate transforms, and `kCGWindowSharingState == 0` (`window_sharing_disabled`) detection.
- `ocr_region` / `ocr_region_banded` - Run dual-pass Apple `Vision` Accurate OCR (`zh-Hans`/`zh-Hant`/`en-US` + `en-US` Latin refinement) in a single `VNImageRequestHandler` pass, slicing tall windows (`> 700pt`) into overlapping horizontal bands with solid-band skipping and seam deduplication.
- `detect_main_window_layout` - Dynamically detect the 3-pane WeChat dividers (`nav_rail`, `sidebar_search_bar`, `sidebar_list`, `chat_header`, `message_area`, `composer_area`) across arbitrary window sizes and splitter widths.
- `compute_row_profile` / `estimate_vertical_shift` - Measure vertical scroll displacement via mean-centered Pearson cross-correlation.

### `wechat_input.py` & `wechat_errors.py`

Implement background window-routed event delivery, intent-driven `SLPS` key-window promotion, short foreground focus-borrow leases, and structured diagnostic errors:

- `resolve_target_window_at_point` / `target_window_context` / `passive_click_context` / `post_routed_click` / `post_routed_scroll` / `post_routed_key` / `type_routed_unicode_text` / `cleanup_turn_input_state` - Hit-test WeChat `CGWindow`s by `(-layer, z_order)`, stamp window-local coordinates (`CGEventSetWindowLocation`) and window/group routing fields, promote per-window `SLPS` key focus only on input-focus and context-menu intents (skipping `SLPS` on passive navigation clicks), type UTF-16 surrogate-safe Unicode strings with `Shift+Return` soft newlines without touching `NSPasteboard`, and release background focus state at turn exit.
- `require_foreground_session` / `WeChatOperationError` - Gate `WindowServer` foreground-only popovers and Powerbox file dialogs by waiting for a brief user typing pause, borrowing frontmost status for the micro-step, and restoring the user's prior active app immediately afterward.

### `wechat_accessibility.py`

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

### `add_contact_by_wechat_id_utils.py`

Implements the Vision-backed flow for adding contacts by WeChat ID:

- `add_contact_by_wechat_id(...)` - Drive the `"Search Weixin ID"` → `"Add Contacts"` → `"Send Friend Request"` flow with dialog cleanup on entry and exit.
- `_click_search_weixin_id_card()` / `_click_add_to_contacts_button(pid)` - Scroll and click the search ID card and `"Add to Contacts"` button.
- `compute_friend_request_field_points(bounds, boxes)` / `inspect_row_control_state(image_1x, label_rect)` - Anchor text inputs on `"Send Friend Request"` and `"Alias"` headers and visually detect/toggle left checkboxes, right switches, and green checkmarks inside rounded group cards.

### `moments_vision.py`, `moments_navigation.py` & `moments_workflow.py`

Implement read-only browsing and dry-run-gated social interactions across the global Moments timeline and 1-on-1 personal Moments albums:

- `parse_timeline_or_details_frame(...)` / `parse_album_frame(...)` / `merge_headless_tail_into_post(...)` - Dynamically detect centered fixed-width Moments columns across embedded, standalone, and tall `WeChat (Window)` views, filter `Sponsored` / `广告` ad cards and screenshot-interior OCR noise, split multi-tile `Pin` / `置顶` album strips, and parse comma-delimited `♡` likes and steel-blue / emoji comment threads.
- `open_moments_session(...)` / `enter_album_item_details(...)` / `close_moments_session(...)` - Navigate `Discover → Moments`, zero-unread `Contacts`-tab friend profiles, or `Chat Info` profile cards into `'WeChat (Window)'` (`new_window` vs `reused_tab`), drill into `Details` (`详情`) rows with `<` Back recovery, and unconditionally restore owned tabs/windows, `nav_rail` selection, and foreground app focus.
- `read_moments_workflow(...)` / `interact_moment_workflow(...)` - Stitch multi-frame timeline/album pagination (`offset=next_offset`), inspect `layer=3` `••` `[Like/Cancel | Comment]` popovers for dry-run and idempotent likes, and submit inline comments/replies with 4-layer self-comment `Delete` protection.

### `publish_moment_utils.py`

Implements the Vision + `NSOpenPanel` Accessibility flow for publishing Moments posts with text, images, or video:

- `publish_moment(content="", media_paths=None, publish=True)` / `validate_moment_inputs(...)` - Support both WeChat 4.2's embedded `Discover → Moments` view (`Cmd+4`) and standalone `"Moments"` windows, long-pressing the camera button for text-only posts or selecting 1..9 ordered staged images / 1 video via macOS's native `NSOpenPanel`.
- `locate_moments_camera_button(image_1x, is_standalone)` / `is_moments_composer_boxes(bounds, boxes)` / `_is_post_button_enabled(...)` - Locate the camera icon across light/dark cover photos, distinguish the `360x400` composer dialog from standalone timeline windows, and verify green `"Post"` button activation.

### `fetch_messages_by_chat_utils.py` & `voice_transcription_utils.py`

Implement multi-screen chat history extraction and native voice-message transcription:

- `estimate_canvas_background(image_1x, message_area)` / `detect_message_bubbles(image_1x, message_area)` - Segment 2D message bubbles and cards while excluding bare timestamps and canvas headers, classifying `ME` / `OTHER` / `UNKNOWN` via green fill, left/right avatar occupancy, and horizontal margins, and detecting group header-aligned avatars (`has_header_avatar`).
- `classify_voice_bar(...)` / `group_bubbles_with_voice_transcripts(...)` / `transcribe_voice_bubble(...)` - Detect `1"`..`60"` `ME` & `OTHER` voice bars via speaker-icon/duration/width invariants, fuse expanded neutral transcript & translation sub-bubbles into composite units before viewport clipping, trigger WeChat's right-click `Audio to Text` / `语音转文字` with zero audio playback, poll zero-OCR 1x geometry until streaming conversion settles, and extract lossless UTF-8 text via Retina 2x OCR or `'transcribe'` `Copy`.
- `fuse_bubbles_and_ocr(...)` / `merge_older_messages(older_visible, accumulated)` / `slice_messages_page(...)` / `fetch_messages_page(limit, offset, expand_forwarded, transcribe_voice)` - Group multiline bubble OCR, attach sparse `sender_name` headers above group `OTHER` bubbles, stitch upward scroll frames via semi-global suffix-to-prefix DP alignment (preserving short voice transcripts and backfilling top-clipped headers), and slice non-overlapping pagination windows.

### `search_chat_messages_utils.py`

Implements zero-unread-impact local full-text chat history search via WeChat's standalone `SearchMsgWindow`:

- `detect_search_msg_window_layout(...)` / `parse_search_msg_left_rows(...)` / `parse_search_detail_entries(...)` - Dynamically detect the 4-zone `SearchMsgWindow` layout across Dark/Light Mode and font-scaled window sizes, preserve `#07C160` green-highlighted matched keywords in both session titles and single-column detail rows, and parse trilingual (`EN` / `简中` / `繁中`) match counts.
- `search_chat_messages_workflow(...)` / `verify_chat_exists_zero_click(...)` / `close_owned_search_msg_window(...)` - Drive `Cmd+F` (`Chat History`) safely into `SearchMsgWindow` with left-pane coordinate fencing, anti-double-click spacing, fair-share multi-chat quota distribution, single-chat `offset` pagination, zero-click `chat_not_found` disambiguation, and 3-stage owned-window `finally` cleanup.

### `download_chat_media_utils.py`, `forwarded_media_utils.py` & `read_chat_link_utils.py`

Implement main-chat and forwarded-bundle (`depth <= 2`) image/file downloading and rich `[Link]` URL + article extraction:

- `locate_visible_media_candidates(...)` / `classify_media_context_menu(...)` / `locate_target_item_in_popup(...)` - Retain textless photo bubbles, merge split screenshot fragments, recover low-contrast avatar-anchored screenshots, classify file cards vs image bubbles in both main chats and `ChatHistoryWindow` popups, enforce zero-click `max_size_mb` limits on undownloaded files, and trigger preview-based background downloads for undownloaded forwarded files.
- `download_chat_media_from_open_chat(...)` / `finalize_downloaded_media_file(...)` - Scan newest-to-oldest across upward scroll frames, extract via security-scoped `NSURL` / pasteboard bitmap copy (preserving original basenames) or `NSSavePanel` staging fallback, place files atomically without overwriting existing names, and restore viewport/UI state unconditionally in `finally`.
- `detect_main_chat_link_card(...)` / `extract_link_from_webview(...)` / `read_chat_link_from_open_chat(...)` - Detect rich `[Link]` AppMsg cards in main chats and forwarded popups, open WeChat's built-in browser (`WeChat (Window)`), locate the top-bar `(...)` Carbon menu via `'Ask AI'` / toolbar-cluster dual anchoring to copy the exact `http(s)` URL while preserving `NSPasteboard`, optionally scroll and deduplicate rendered article body OCR in the background, and close all owned windows in LIFO order.

### `reply_to_messages_by_chat_utils.py`

Contains the helpers used by `reply_to_messages_by_chat`:

- `compute_composer_input_point(composer_area)` / `find_input_field()` / `send_messages(messages)` - Focus the composer text zone, paste single or multi-bubble messages via `NSPasteboard`, and synthesize `Return`.
- `send_quoted_messages(...)` / `detect_composer_quote_chip(...)` / `score_quote_candidate(...)` / `compute_safe_bubble_right_click_point(...)` / `find_quote_menu_item(...)` - Dismiss stale composer quote pills, scroll to locate target bubbles, synthesize safe non-URL right-clicks, click `Quote` / `引用`, verify post-`Return` send completion (with single upper-line focus recovery), and clean up unsent quote state on abort.
- `validate_reply_file_paths(file_paths)` / `ensure_composer_ready_for_files(...)` / `send_files(file_paths)` - Validate `1..9` regular non-empty local files, enforce pre-flight unsent-draft safety (`composer_has_draft`), paste `NSURL` items while preserving the user's clipboard until visual arrival, and confirm inline or modal file sends across Dark/Light Mode and custom `Send` shortcuts.

### `forward_message_by_chat_utils.py`

Implements dry-run-gated single and multi-recipient (`1..9`) message, media, file, and card forwarding via WeChat's `SessionPickerWindow`:

- `validate_forward_arguments(...)` / `locate_visible_forward_candidates(...)` / `classify_forward_context_menu(...)` - Normalize and deduplicate `1..9` recipients, classify visible text bubbles, photos/screenshots, videos, file cards, forwarded/link cards, voice bars (`voice_not_forwardable`), and Red Packets in a single OCR pass, compute safe right-click coordinates, and locate `Forward...` / `转发...` / `轉發...`.
- `detect_session_picker_layout(...)` / `extract_picker_left_rows(...)` / `inspect_picker_right_pane(...)` / `forward_message_from_open_chat(...)` - Discover `SessionPickerWindow` across `layer == 0` and `layer == 101` without `MAIN_WINDOW_TITLES` collision, clear `XSearchField` via `Cmd+A` + `Delete` (never `Escape`), enforce 4-layer exact recipient selection with toggle-uncheck and ambiguity guards, click `Cancel` on `confirm_forward=False` or paste `leave_message` + verify green `Send To (N)` count on `confirm_forward=True`, and restore UI/scroll/pasteboard state in `finally`.

### `get_chat_info_utils.py` & `edit_chat_info_utils.py`

Implement read-only inspection and write editing of contact and group chat metadata:

- `get_chat_info_for_open_chat(...)` / `parse_contact_profile_card(...)` / `extract_group_drawer_members(...)` / `inspect_drawer_toggle_state(...)` - Inspect group member counts, 4-column member grids, multi-frame `Group Notice` / `Remark` / `My Alias in Group` sections, right-column switch states, and 1-on-1 Contact Profile Cards (`wechat_id`, `nickname`, `remark`, `description`, `tags`, `region`, `source`) with guaranteed `finally` drawer/overlay closure.
- `edit_contact_info(...)` / `edit_group_chat_info(...)` - Drive the `Chat Info` (`...`) drawer, slot-0 contact profile card / `Edit Contact` (`设置备注和标签`) form, and group `Remark` / `My Alias in Group` controls across inline `QLineEdit` and modal dialog states, enforcing `Group Name` safety aborts and post-edit `chat_header` title readback.

### `logging_config.py`

Configures dual non-propagating logging: a rotating file handler and a stderr console handler. Paths, levels, and `WECHAT_MCP_LOG_DIR` are described under [Configuration](#configuration).

### Dependencies

From `pyproject.toml`:

```
pyobjc-framework-Cocoa >= 12.1                # AppKit app/window & NSPasteboard bindings
pyobjc-framework-Quartz >= 12.1               # CGWindow capture & CGEvent input synthesis
pyobjc-framework-Vision >= 12.1               # Native Apple Vision OCR (VNRecognizeTextRequest)
pyobjc-framework-ApplicationServices >= 12.1  # macOS Accessibility (AXUIElement) frameworks
pillow >= 10.0.0                              # 2D layout, bubble segmentation & row-profile correlation
mcp[cli] >= 2.3.0                             # MCP 2.x server framework & CLI
```

## Development

```bash
# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# Clone and install dependencies
git clone https://github.com/BiboyQG/WeChat-MCP.git
cd WeChat-MCP
uv sync

# Run the server from the checkout
uv run wechat-mcp --transport stdio

# Run the unit tests
uv run pytest
```

The unit tests live under `tests/` and use synthetic PIL images and fakes, so they need no WeChat window, Screen Recording, or Accessibility access.

After editing plugin metadata, validate it:

```bash
agy plugin validate --strict plugins/wechat-mcp
claude plugin validate --strict .
```

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| Mouse clicks, keyboard shortcuts, or `NSOpenPanel` interactions fail with accessibility permission errors | Enable **Accessibility** for your terminal or MCP host app, then restart it. See [Permissions](#permissions). |
| `CGWindow` captures return blank frames, or `error_code` is `screen_recording_denied` | Enable **Screen & System Audio Recording** for the same app, then restart it so macOS applies the updated screen-capture entitlement. |
| Tool returns `window_sharing_disabled` (pure black window capture with `kCGWindowSharingState = 0`) | In WeChat **Settings → General** / **Shortcuts** (`设置 → 通用 / 快捷键`), uncheck **"Hide current window when taking screenshot"** (`截图时隐藏当前窗口`), or disable enterprise DLP screenshot-blocking software. |
| Tool returns `window_minimized`, `app_hidden`, or `window_on_other_space` | Unminimize WeChat from the Dock and keep the WeChat window on the active macOS Desktop Space (`Cmd+H` hidden state is unhidden automatically without stealing focus; WeChat can sit behind other windows or at the edge of a display). |
| WeChat is not found (`wechat_not_running`) | Start WeChat and sign in before calling a tool, with its main window (`Weixin` / `微信`) open. The bundle identifier is `com.tencent.xinWeChat`. |
| A chat or contact is not found | Name matching is exact (case-insensitive). The server returns similar `candidates`; pick the right one from the list and retry. |

When reporting a bug, attach the relevant lines from `logs/wechat_mcp.log` (see [Configuration](#configuration) for its location).
