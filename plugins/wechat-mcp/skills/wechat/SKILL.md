---
name: wechat
description: >-
  Automate WeChat 4.x on macOS via the wechat-mcp MCP tools: inspect active and
  recent chats, summarize or search chat history with non-overlapping offset
  pagination, download chat or forwarded-bundle images and file attachments
  locally for direct inspection, extract full URLs and rendered article text
  from rich link share cards, draft or send natural multi-bubble, quoted, or
  file/image IM replies, forward messages/media/cards to contacts or groups
  with dry-run confirmation, triage unread or priority chats, inspect or edit
  contact and group chat metadata, add contacts by WeChat ID, browse global or
  contact/self Moments timelines with likes and comments, like/comment/reply on
  Moments with dry-run confirmation, and publish or stage Moments posts with
  photos or video. Use whenever the user mentions WeChat, Weixin, 微信,
  文件传输助手, Moments, or 朋友圈.
---

# WeChat Automation Workflows

Drive WeChat for Mac (`4.x+`, English or Simplified Chinese UI, Dark or Light Mode) safely and token-efficiently through the `wechat-mcp` MCP server.

## 1. Situational Awareness & Exact Chat Resolution

- **Inspect before switching**: Call `list_recent_chats(limit=..., unread_only=...)` first when the user refers to "the current chat", "recent messages", "unread messages", "who `@`ed me", or gives an approximate contact/group name. Each entry in `recent_chats` returns `{"chat_name", "time", "preview", "unread"}` plus sparse `unread_badge` (`"number"` vs `"dot"`), `unread_count`, `unread_count_capped`, `mentioned_me`, and `has_draft` — all without clicking or clearing unread badges.
- **Read the active chat directly**: Pass `chat_name=None` (or omit `chat_name`) in `fetch_messages_by_chat(limit=30, offset=0)` when the target chat is already `current_chat`.
- **Disambiguate exact misses**: When `fetch_messages_by_chat` or `reply_to_messages_by_chat` returns `ok: false` with `error_code: "chat_not_found"`, inspect `candidates.contacts` and `candidates.group_chats`. Retry only when one candidate unambiguously matches the user's intent; otherwise present the candidates and ask the user to choose.

## 2. Non-Overlapping Pagination, Search & Summarization

- **Search local chat history without clearing unread badges**: Call `search_chat_messages(query="...", chat_name=None, limit=20, offset=0, max_chats=5)` whenever looking for a keyword, link, invoice, topic, or decision across all chats (`chat_name=None`) or inside a specific conversation (`chat_name="..."`). It drives WeChat's standalone `Search chat history` window in 100% read-only mode without switching the active chat or clearing unread red badges, returning `matched_chats` summaries plus `matches` (`[{"chat_name", "sender", "time", "text"}]`) with `"order": "newest_first"` (reverse chronological — opposite to `fetch_messages_by_chat`'s `oldest -> newest`!). Pass `max_chats=0` for a fast session-only index, or pass `chat_name="..."` with `offset=next_offset` to paginate deeper matches in one chat; only call `fetch_messages_by_chat` afterward if you need chronological messages surrounding a hit.
- **Never re-fetch newer messages**: Start with `fetch_messages_by_chat(chat_name=..., limit=50, offset=0)`. If `has_more` is `true` and older context is needed (for history search, action-item extraction, or relationship/topic summaries), call again with `offset=next_offset` (e.g., `limit=50, offset=50`, then `offset=100`) instead of increasing `limit`.
- **Interpret visual records accurately**:
  - `sender` is `"ME"`, `"OTHER"`, or `"UNKNOWN"` (centered system cards or service-account notifications). In group chats where member nicknames are displayed above bubbles, `"OTHER"` messages also include sparse `"sender_name": str` (omitted in 1:1 chats, `"ME"` / `"UNKNOWN"` records, or when group nicknames are hidden). Messages preceded by a WeChat canvas timestamp divider (e.g., `"Yesterday 19:42"`, `"昨天 23:54"`, `"14:20"`) also include sparse `"time": str`.
  - Forwarded multi-message bundles (`Chat History` / `Group Chat History` / `聊天记录`) in the returned page are expanded automatically by default (`expand_forwarded=True`), adding `forwarded_title`, `forwarded_messages` (`[{"sender", "time", "text"}]`), and `forwarded_truncated` to that message while still counting as 1 top-level item for `limit`/`offset`/`next_offset`. Actionable sub-items inside `forwarded_messages` sparsely carry 1-based `"index"` and `"kind"` (`"file"`, `"link"`, `"image"`, or `"forwarded"`) plus `file_name` / `file_size` / `file_status` or `link_title` / `link_source` or `is_forwarded` / `forwarded_title`, which can be passed directly as `sub_index` to `download_chat_media` or `read_chat_link`. Pass `expand_forwarded=False` during rapid multi-chat triage if forwarded bundle contents are not needed.
  - Voice messages in the returned page are natively transcribed by default (`transcribe_voice=True`) via WeChat's right-click `Audio to Text` / `语音转文字` without playing audio out loud, returning pure spoken text in `"text"` alongside sparse `"is_voice": true`, `"voice_transcribed": bool`, `"voice_duration_sec": int`, and optional `"voice_error": str` (counting as 1 top-level item; quoting a voice message via `quote_message` works with either its transcribed `"text"` or `'[Voice 18"]'`). Note that WeChat clears the voice bubble's unread red dot when converting; pass `transcribe_voice=False` during fast triage or when unread voice red dots must stay untouched.
  - Messages come from 2D visual bubble segmentation + Apple Vision OCR; pure stickers or textless images without text inside a main-chat bubble may not appear as text lines (use `download_chat_media` to save and inspect images/files, and inside expanded forwarded bundles media-only entries appear as `"[Image / non-text media]"`).
- **Download chat & forwarded-bundle images/files for direct inspection**: When a chat or forwarded `Chat History` bundle contains photos, screenshots, PDFs, spreadsheets, or document cards that need visual or file-level analysis, call `download_chat_media(chat_name=..., query=..., media_type="any" | "image" | "file", sender=..., occurrence=1, output_dir=..., forwarded_query=..., forwarded_occurrence=..., sub_index=..., max_size_mb=100.0)` (pass `sub_index` / `forwarded_query` to extract items from inside a forwarded bundle, or omit them for top-level chat media) and then read the returned `saved_path` directly.
- **Extract URLs & rendered article text from rich `[Link]` cards**: When a chat or forwarded `Chat History` bundle contains a rich `[Link]` share card (which displays title and source without exposing its URL in chat), call `read_chat_link(chat_name=..., query=..., sender=..., occurrence=1, forwarded_query=..., forwarded_occurrence=..., sub_index=..., include_content=True, max_scrolls=2)` to obtain `url` plus rendered `content` from WeChat's built-in browser (`include_content=False` when only `url` is needed).

## 3. Multi-Chat Triage

When asked to check multiple chats or catch up on unread updates:
1. Call `list_recent_chats(unread_only=True)` (or `list_recent_chats(limit=25)`) to inspect unread badges (`unread_badge="number"` direct/unmuted chats vs `"dot"` muted chats), `unread_count`, `mentioned_me` (`[Someone@me]` / `[有人@我]`), `has_draft` (`[Draft]` / `[草稿]`), `time`, and `preview` without clearing unread state. Prioritize `mentioned_me=True` and `unread_badge="number"` threads first.
2. Fetch `limit=20, offset=0` for each priority chat the user wants summarized (optionally with `expand_forwarded=False` for faster scanning when forwarded bundle details are not needed upfront; remember opening a chat marks it read in WeChat).
3. Group results concisely for the user:
   - **Action / Reply Needed**: Direct questions, scheduling prompts, or pending requests where the latest turn is `"OTHER"`.
   - **Updates / FYI**: Informational messages or resolved threads.
   - **Draft Replies**: Propose brief candidate replies for any urgent thread before sending.

## 4. Natural IM Replies & Safety Guardrails

- **Match tone and register**: Read recent `"ME"` and `"OTHER"` bubbles first to match language (Chinese, English, or mixed), formality (friend vs colleague/advisor/group chat), and brevity.
- **Write like instant messaging**: Do not wrap replies in quotation marks, speaker labels (`"Reply:"`), or Markdown headings/tables unless intentionally sending technical notes. When a casual reply naturally splits into 2–3 short thoughts, pass `reply_message=["第一句", "第二句"]` (`list[str]`) to `reply_to_messages_by_chat` so they send as sequential bubbles in one call.
- **Quote replies**: To quote a specific earlier message, pass `quote_message="<exact text or distinctive substring>"` (plus optional `quote_sender="OTHER" | "ME"` — always use the role `"OTHER"` rather than a group member's `sender_name` — and `quote_occurrence=1` for repeated short messages like `"ok"` or `"好的"`) to `reply_to_messages_by_chat`. When `reply_message` is a `list[str]`, the first bubble carries the quote and remaining bubbles send right after it.
- **Send local files & images**: Pass `file_paths="/path/to/file.pdf"` or `file_paths=[...]` (`1..9` local files: images, PDFs, documents, code, archives, or media) to `reply_to_messages_by_chat` — alone (`reply_message=None`), after text bubbles (`reply_message` sends first, then files), or with `quote_message` (include a brief non-empty `reply_message` caption when quoting). If `error_code="composer_has_draft"` is returned, ask the user before clearing or sending their unfinished draft.
- **Forward messages, media, files & cards (`confirm_forward=False` dry-run first)**: Call `forward_message_by_chat(to_chat_name=..., from_chat_name=..., query=..., message_type="any" | "text" | "image" | "file" | "card" | "video", sender=..., occurrence=1, leave_message=..., confirm_forward=False)` to forward an existing text bubble, photo/screenshot, video, file attachment card, or share/forwarded `Chat History` card to `1..9` target chats natively without downloading and re-uploading. Unless the user already explicitly confirmed the exact message and target recipients, call with `confirm_forward=False` (default) first so the tool verifies the source item and all `1..9` recipients in WeChat's picker and cancels without sending; once confirmed, re-call with `confirm_forward=True`. Note that WeChat does not allow forwarding voice messages (`error_code="voice_not_forwardable"` — transcribe via `fetch_messages_by_chat(transcribe_voice=True)` and send via `reply_to_messages_by_chat` instead).
- **Hard safety boundaries** (sent WeChat messages cannot be recalled via MCP):
  - Never commit money, schedules/deadlines, binding approvals, or private third-party information on the user's behalf without explicit confirmation.
  - When the user asks to "auto-reply" to a high-stakes or ambiguous message, draft the reply and confirm with the user first (or send only a explicitly requested acknowledgment).

## 5. Inspecting & Editing Contact / Group Chat Info, Adding Contacts & Moments

- **Read-only chat & profile metadata**: Call `get_chat_info(chat_name=...)` (or omit `chat_name` for the active chat) to inspect `chat_type` (`"group"`, `"contact"`, or `"builtin"`), group `member_count`, `group_name`, `group_notice`, `group_remark`, `my_alias_in_group`, visible `members`, or contact `wechat_id`, `nickname`, `remark`, `description`, `tags`, `region`, `source`, and `mute_notifications` / `pin_to_top` switches without modifying anything.
- **Contact remark & description**: Call `edit_contact_info(chat_name, remark=..., description=...)` (`None` = leave unchanged, `""` = clear). When `remark` changes, use the returned `chat_name` for any subsequent calls to that contact.
- **Group local remark & my group alias**: Call `edit_group_chat_info(chat_name, group_remark=..., my_alias_in_group=...)` (`None` = leave unchanged, `""` = clear). `group_remark` is a private local alias visible only to the user (never changes the public `Group Name`), whereas `my_alias_in_group` updates the user's own display nickname seen by group members. Use the returned `chat_name` for subsequent calls if `group_remark` changed.
- **Friend requests**: Call `add_contact_by_wechat_id(wechat_id, friending_msg=..., remark=..., privacy="all" | "chats_only", hide_my_posts=..., hide_their_posts=...)`. Report `error_code: "already_contact"` or `"user_not_found"` directly without retrying blindly.
- **Read Moments timelines & personal albums**: Call `read_moments(chat_name=..., scope="timeline" | "contact" | "self", limit=10, offset=0, include_interactions=True)` to browse the global Moments feed (`chat_name=None`), a specific 1-on-1 contact's Moments album (`chat_name="..."`), or the logged-in user's own Moments album (`scope="self"`) in `newest_first` order with `offset=next_offset` pagination. Pass `include_interactions=False` for fast album caption/date/media scanning when `likes` and `comments` are not needed, and surface `visibility_notice` (such as `"Only 3 days of Moments are visible"` / `"朋友仅展示最近三天的朋友圈"`) when present.
- **Like, comment, or reply on Moments (`confirm=False` dry-run first)**: Call `interact_moment(action="like" | "unlike" | "comment" | "reply_comment", chat_name=..., scope=..., query=..., author=..., occurrence=1, comment_text=..., reply_to_author=..., reply_to_query=..., comment_index=..., comment_occurrence=1, confirm=False)`. Unless the user already explicitly confirmed the exact post and action, run with `confirm=False` (default) first to verify `matched_moment` (plus `already_liked` / `would_act` or `matched_comment`), then re-call with `confirm=True`. Note that WeChat Moments clicking your own comment triggers `Delete` rather than `Reply`, so replying to the user's own comment returns `error_code="cannot_reply_to_self_comment"`.
- **Publish Moments (`publish=False` draft-first)**: `publish_moment(content="", media_paths=[...], publish=...)` supports text only, `1..9` images attached in exact list order, or `1` video. Unless the user explicitly says to post immediately, default to `publish=False` so the populated WeChat Moments composer stays open on screen for final review.

## 6. macOS Permission & Runtime Troubleshooting

If a tool fails with a permission or window-visibility error (`error_code` and `hint` in the returned payload):
1. **`wechat_not_running` / `window_minimized` / `app_hidden` / `window_on_other_space`**: Confirm **WeChat for Mac (`4.x+`)** is running, signed in, unminimized from the Dock, and located on the current macOS Desktop Space (it does not need to be frontmost — `wechat-mcp` operates WeChat in the background without stealing focus or moving the user's cursor, borrowing focus briefly and restoring the active app only for macOS `WindowServer` foreground-only popovers and file sheets).
2. **`window_sharing_disabled`**: WeChat set `kCGWindowSharingState = 0`, causing macOS to return all-black window captures. Guide the user to open WeChat **Settings → General / Shortcuts** (`设置 → 通用 / 快捷键`) and uncheck **"Hide current window when taking screenshot"** (`截图时隐藏当前窗口`).
3. **`screen_recording_denied` / Accessibility failures**: Guide the user to grant **both** permissions to their terminal or coding-agent host app in **System Settings → Privacy & Security**:
   - **Accessibility**
   - **Screen & System Audio Recording** (restart the terminal/host app after toggling).
