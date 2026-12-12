---
name: wechat
description: >-
  Automate WeChat 4.x on macOS via the wechat-mcp MCP tools: inspect active and
  recent chats, summarize or search chat history with non-overlapping offset
  pagination, draft or send natural multi-bubble IM replies, triage unread or
  priority chats, add contacts by WeChat ID, and publish or stage Moments posts
  with photos or video. Use whenever the user mentions WeChat, Weixin, 微信,
  文件传输助手, Moments, or 朋友圈.
---

# WeChat Automation Workflows

Drive WeChat for Mac (`4.x+`, English or Simplified Chinese UI, Dark or Light Mode) safely and token-efficiently through the `wechat-mcp` MCP server.

## 1. Situational Awareness & Exact Chat Resolution

- **Inspect before switching**: Call `list_recent_chats()` first when the user refers to "the current chat", "recent messages", "who messaged me", or gives an approximate contact/group name.
- **Read the active chat directly**: Pass `chat_name=None` (or omit `chat_name`) in `fetch_messages_by_chat(limit=30, offset=0)` when the target chat is already `current_chat`.
- **Disambiguate exact misses**: When `fetch_messages_by_chat` or `reply_to_messages_by_chat` returns `ok: false` with `error_code: "chat_not_found"`, inspect `candidates.contacts` and `candidates.group_chats`. Retry only when one candidate unambiguously matches the user's intent; otherwise present the candidates and ask the user to choose.

## 2. Non-Overlapping Pagination, Search & Summarization

- **Never re-fetch newer messages**: Start with `fetch_messages_by_chat(chat_name=..., limit=50, offset=0)`. If `has_more` is `true` and older context is needed (for history search, action-item extraction, or relationship/topic summaries), call again with `offset=next_offset` (e.g., `limit=50, offset=50`, then `offset=100`) instead of increasing `limit`.
- **Interpret visual records accurately**:
  - `sender` is `"ME"`, `"OTHER"`, or `"UNKNOWN"` (centered system cards or service-account notifications).
  - Messages come from 2D visual bubble segmentation + Apple Vision OCR; pure stickers, images, or voice notes without text inside the bubble may not appear as text lines.

## 3. Multi-Chat Triage

When asked to check multiple chats or catch up on unread updates:
1. Call `list_recent_chats()` to inspect `current_chat` and visible `recent_chats`.
2. Fetch `limit=20, offset=0` for each target chat.
3. Group results concisely for the user:
   - **Action / Reply Needed**: Direct questions, scheduling prompts, or pending requests where the latest turn is `"OTHER"`.
   - **Updates / FYI**: Informational messages or resolved threads.
   - **Draft Replies**: Propose brief candidate replies for any urgent thread before sending.

## 4. Natural IM Replies & Safety Guardrails

- **Match tone and register**: Read recent `"ME"` and `"OTHER"` bubbles first to match language (Chinese, English, or mixed), formality (friend vs colleague/advisor/group chat), and brevity.
- **Write like instant messaging**: Do not wrap replies in quotation marks, speaker labels (`"Reply:"`), or Markdown headings/tables unless intentionally sending technical notes. When a casual reply naturally splits into 2–3 short thoughts, pass `reply_message=["第一句", "第二句"]` (`list[str]`) to `reply_to_messages_by_chat` so they send as sequential bubbles in one call.
- **Hard safety boundaries** (sent WeChat messages cannot be recalled via MCP):
  - Never commit money, schedules/deadlines, binding approvals, or private third-party information on the user's behalf without explicit confirmation.
  - When the user asks to "auto-reply" to a high-stakes or ambiguous message, draft the reply and confirm with the user first (or send only a explicitly requested acknowledgment).

## 5. Adding Contacts & Publishing Moments

- **Friend requests**: Call `add_contact_by_wechat_id(wechat_id, friending_msg=..., remark=..., privacy="all" | "chats_only", hide_my_posts=..., hide_their_posts=...)`. Report `error_code: "already_contact"` or `"user_not_found"` directly without retrying blindly.
- **Moments (`publish=False` draft-first)**: `publish_moment(content="", media_paths=[...], publish=...)` supports text only, `1..9` images attached in exact list order, or `1` video. Unless the user explicitly says to post immediately, default to `publish=False` so the populated WeChat Moments composer stays open on screen for final review.

## 6. macOS Permission & Runtime Troubleshooting

If a tool fails with a Screen Recording, Accessibility, or missing-window error:
1. Confirm **WeChat for Mac (`4.x+`)** is running and logged in with a visible main window (`Weixin` / `微信`).
2. Guide the user to grant **both** permissions to their terminal or coding-agent host app in **System Settings → Privacy & Security**:
   - **Accessibility**
   - **Screen & System Audio Recording** (restart the terminal/host app after toggling).
