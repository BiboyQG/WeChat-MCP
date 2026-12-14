import type { L10n } from '../prefs'

type ToolParam = {
  name: string
  type: string
  // null marks a required parameter.
  fallback: string | null
  note: L10n
}

type Tool = {
  name: string
  kind: 'read' | 'action'
  annotation?: string
  signature: string
  summary: L10n
  params: ToolParam[]
  note?: L10n
  examples: { label: L10n; code: string }[]
}

const callLabel: L10n = { en: 'Call', zh: '调用' }
const returnsLabel: L10n = { en: 'Returns', zh: '返回' }

// Signatures, defaults and result shapes follow src/wechat_mcp/mcp_server.py at v0.4.0.
export const tools: Tool[] = [
  {
    name: 'list_recent_chats',
    kind: 'read',
    signature: `list_recent_chats(
    limit: int | None = None,
    unread_only: bool = False,
) -> dict`,
    summary: {
      en: 'Zero-click inbox triage on the main window: reads the open chat title and the sidebar’s session rows — unread numeric badges vs muted red dots, `[Someone@me]` and `[Draft]` flags, timestamps and previews — without clicking into any chat or clearing unread state. With default arguments it captures a single instant frame; when `limit` or `unread_only=True` reaches below the fold, it scrolls the sidebar downward and rewinds back to the top.',
      zh: '对主窗口做零点击收件箱分拣：读取当前打开的会话标题以及侧栏会话行——区分数字未读角标与免打扰红点、识别 `[有人@我]` 与 `[草稿]`、提取时间和消息摘要——不点进任何会话，不消除未读状态。默认参数只截一帧；`limit` 或 `unread_only=True` 需要看更靠下的会话时，自动向下滚动侧栏并在结束时回滚到顶部。',
    },
    params: [
      {
        name: 'limit',
        type: 'int | None',
        fallback: 'None',
        note: {
          en: 'Maximum sessions to return (`1..100`). `None` returns all visible rows on the first screen (`unread_only=False`) or all unread sessions within the bounded top inbox scan (`unread_only=True`).',
          zh: '最多返回的会话数（`1..100`）。传 `None` 时返回首屏可见会话（`unread_only=False`），或顶部有界扫描内的全部未读会话（`unread_only=True`）。',
        },
      },
      {
        name: 'unread_only',
        type: 'bool',
        fallback: 'False',
        note: {
          en: 'Filter `recent_chats` to sessions with `unread=True` (numeric red badges, muted red dots, or `[Someone@me]`), scanning past pinned read chats at the top if needed.',
          zh: '只保留 `unread=True` 的会话（数字红标、免打扰红点或 `[有人@我]`），需要时自动越过顶部的已读置顶会话。',
        },
      },
    ],
    note: {
      en: '`sidebar_collapsed` is `true` when the window is narrow enough that the sidebar shows avatars only (sidebar narrower than 110pt). `recent_chats` is then empty, and chats are opened through global search instead.',
      zh: '窗口窄到侧栏只剩头像（侧栏宽度小于 110pt）时，`sidebar_collapsed` 为 `true`，此时 `recent_chats` 为空，打开会话改走全局搜索。',
    },
    examples: [
      { label: callLabel, code: 'list_recent_chats(unread_only=True)' },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "current_chat": "File Transfer",
  "sidebar_collapsed": false,
  "recent_chats": [
    {
      "chat_name": "产品周会",
      "time": "19:42",
      "preview": "[Someone@me] Lin Wei: 记得核对 Q4 预算表",
      "unread": true,
      "unread_badge": "number",
      "unread_count": 3,
      "mentioned_me": true
    },
    {
      "chat_name": "设计评审群",
      "time": "18:15",
      "preview": "[5 messages] 新版归档已上传",
      "unread": true,
      "unread_badge": "dot"
    }
  ],
  "returned_count": 2,
  "scanned_count": 9,
  "has_more": true
}`,
      },
    ],
  },
  {
    name: 'fetch_messages_by_chat',
    kind: 'read',
    signature: `fetch_messages_by_chat(
    chat_name: str | None = None,
    limit: int = 50,
    offset: int = 0,
    expand_forwarded: bool = True,
    transcribe_voice: bool = True,
) -> dict`,
    summary: {
      en: 'Opens the chat from the sidebar or global search (exact-name matching in Contacts, then Group Chats) and returns one page of messages ordered oldest to newest. By default, group `"OTHER"` bubbles carry sparse `sender_name`, forwarded `Chat History` cards are expanded into `forwarded_messages`, and voice bars are silently transcribed via WeChat’s native `Audio to Text` without playing audio.',
      zh: '从侧栏或全局搜索（按「联系人」「群聊」顺序精确匹配）打开会话，返回按从旧到新排列的一页消息。默认情况下，群聊接收气泡附带稀疏的 `sender_name`，合并转发的「聊天记录」卡片自动展开为 `forwarded_messages`，语音条通过微信原生「语音转文字」静音转写且不外放音频。',
    },
    params: [
      {
        name: 'chat_name',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Exact display name of a contact or group. Omit it to read whichever chat is already open.',
          zh: '联系人或群聊的完整显示名。省略时读取当前已经打开的会话。',
        },
      },
      {
        name: 'limit',
        type: 'int',
        fallback: '50',
        note: { en: 'Top-level messages per page, from 1 to 200.', zh: '每页顶层消息条数，1 到 200。' },
      },
      {
        name: 'offset',
        type: 'int',
        fallback: '0',
        note: {
          en: 'How many of the newest top-level messages to skip. Pass the previous `next_offset` to page back without repeating newer bubbles.',
          zh: '跳过底部最新的多少条顶层消息。往前翻页时传上一次返回的 `next_offset`，不会重复返回已有消息。',
        },
      },
      {
        name: 'expand_forwarded',
        type: 'bool',
        fallback: 'True',
        note: {
          en: 'Opens forwarded `Chat History` / `聊天记录` bundles inside the returned `[offset, offset + limit)` slice and attaches `forwarded_title`, `forwarded_messages` and `forwarded_truncated`. Pass `False` during fast multi-chat triage.',
          zh: '打开当前 `[offset, offset + limit)` 分页内的合并转发「聊天记录」卡片，附上 `forwarded_title`、`forwarded_messages` 与 `forwarded_truncated`。快速批量扫多会话时可传 `False`。',
        },
      },
      {
        name: 'transcribe_voice',
        type: 'bool',
        fallback: 'True',
        note: {
          en: 'Silently reads or triggers WeChat’s native `Audio to Text` on voice bars in the returned page (`is_voice=True`, `voice_transcribed`, `voice_duration_sec`). Pass `False` to return `"[Voice 12\\"]"` placeholders and preserve unread voice red dots.',
          zh: '对当前分页内的语音条静音读取或触发原生「语音转文字」（返回 `is_voice=True`、`voice_transcribed`、`voice_duration_sec`）。想保留语音未读红点时传 `False`，返回 `"[Voice 12\\"]"` 占位文本。',
        },
      },
    ],
    examples: [
      { label: callLabel, code: 'fetch_messages_by_chat("产品周会", limit=3)' },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_name": "产品周会",
  "messages": [
    {
      "sender": "OTHER",
      "sender_name": "Lin Wei",
      "text": "我先把预算表的修订点语音说一下，下午三点评审前对齐",
      "is_voice": true,
      "voice_transcribed": true,
      "voice_duration_sec": 14
    },
    {
      "sender": "OTHER",
      "sender_name": "Lin Wei",
      "text": "Chat History\\n客户端组与后端组的聊天记录",
      "forwarded_title": "Chat History",
      "forwarded_messages": [
        { "sender": "Zhang Hao", "time": "14:10", "text": "接口压测报告已出" },
        { "sender": "Lin Wei", "time": "14:12", "text": "好，我转给产品周会群" }
      ],
      "forwarded_truncated": false
    },
    { "sender": "ME", "text": "收到，我先把附件拉下来看一眼" }
  ],
  "returned_count": 3,
  "offset": 0,
  "limit": 3,
  "has_more": true,
  "next_offset": 3
}`,
      },
      {
        label: { en: 'No exact match', zh: '名称没有精确匹配' },
        code: `{
  "ok": false,
  "error_code": "chat_not_found",
  "error": "No exact chat match for 'Lin'. Select an exact display name from \`candidates\` (or ask the user to clarify) and retry.",
  "chat_name": "Lin",
  "candidates": {
    "contacts": ["Lin Wei", "Lin Tao"],
    "group_chats": ["Lin 家庭群"]
  }
}`,
      },
    ],
  },
  {
    name: 'search_chat_messages',
    kind: 'read',
    signature: `search_chat_messages(
    query: str,
    chat_name: str | None = None,
    limit: int = 20,
    offset: int = 0,
    max_chats: int = 5,
) -> dict`,
    summary: {
      en: 'Searches WeChat’s local full-text chat history globally across all conversations or inside a single `chat_name` through WeChat’s standalone `Search chat history` (`SearchMsgWindow`) window. Completely read-only and unread-safe: never switches the main window’s active chat or clears unread red badges, and returns matches in `newest_first` order.',
      zh: '通过微信独立的「搜索聊天记录」（`SearchMsgWindow`）窗口，在全部本地会话或指定 `chat_name` 内做全文检索。全程只读、零红点副作用：不切换主窗口当前会话，不消除未读角标，结果按 `newest_first`（从新到旧）返回。',
    },
    params: [
      {
        name: 'query',
        type: 'str',
        fallback: null,
        note: {
          en: 'Non-empty keyword or phrase to search for in local history.',
          zh: '要在本地聊天记录里检索的非空关键词或短语。',
        },
      },
      {
        name: 'chat_name',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Exact contact or group display name for single-chat search, or `None` to search globally across all sessions.',
          zh: '限定在单个联系人或群聊内搜索时的完整显示名；传 `None` 搜索全部会话。',
        },
      },
      {
        name: 'limit',
        type: 'int',
        fallback: '20',
        note: { en: 'Maximum matched messages to return (`1..100`).', zh: '最多返回的匹配消息数（`1..100`）。' },
      },
      {
        name: 'offset',
        type: 'int',
        fallback: '0',
        note: {
          en: 'Newest matches to skip when paging within one `chat_name` (`offset > 0` requires `chat_name`).',
          zh: '在单个 `chat_name` 内翻页时跳过的最新匹配条数（`offset > 0` 时必须传 `chat_name`）。',
        },
      },
      {
        name: 'max_chats',
        type: 'int',
        fallback: '5',
        note: {
          en: 'In global mode (`chat_name=None`), maximum matching sessions to expand (`0..20`), splitting `limit` fairly across sessions. Pass `0` for `matched_chats` counts/previews only.',
          zh: '全局搜索（`chat_name=None`）时最多展开的匹配会话数（`0..20`），按公平配额分配 `limit`；传 `0` 只返回 `matched_chats` 会话命中统计。',
        },
      },
    ],
    examples: [
      { label: callLabel, code: 'search_chat_messages("预算表", limit=4, max_chats=2)' },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "query": "预算表",
  "scope": "global",
  "order": "newest_first",
  "matches": [
    {
      "chat_name": "产品周会",
      "sender": "Lin Wei",
      "time": "19:42",
      "text": "记得核对 Q4 预算表"
    },
    {
      "chat_name": "财务对接",
      "sender": "Chen Yu",
      "time": "Yesterday",
      "text": "Q4 预算表 v2.xlsx 已发群里"
    }
  ],
  "matched_chats": [
    { "chat_name": "产品周会", "match_count": 1, "returned_count": 1 },
    { "chat_name": "财务对接", "match_count": 1, "returned_count": 1 }
  ],
  "returned_count": 2,
  "offset": 0,
  "limit": 4,
  "has_more": false,
  "next_offset": null
}`,
      },
    ],
  },
  {
    name: 'get_chat_info',
    kind: 'read',
    signature: `get_chat_info(
    chat_name: str | None = None,
) -> dict`,
    summary: {
      en: 'Inspects read-only metadata for a group chat, 1-on-1 contact or built-in session through WeChat’s `Chat Info` (`...`) drawer (and the 1-on-1 Contact Profile Card), closing any opened drawer or popover before returning.',
      zh: '通过「聊天信息」（`...`）抽屉（以及单聊头像资料卡）只读查看群聊、单聊联系人或内置会话的元数据，返回前自动收起打开的抽屉和资料卡。',
    },
    params: [
      {
        name: 'chat_name',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Exact display name of the contact or group, or `None` to inspect whichever chat is currently open.',
          zh: '联系人或群聊的完整显示名；传 `None` 查看当前打开的会话。',
        },
      },
    ],
    note: {
      en: 'Returns `chat_type` `"group"` (`member_count`, `group_name`, read-only `group_notice` preview, `group_remark`, `my_alias_in_group`, visible `members`), `"contact"` (`nickname`, `wechat_id`, `remark`, `description`, `tags`, `region`, `source`), or `"builtin"` (`"File Transfer"` / `"WeChat Team"`), plus `mute_notifications` and `pin_to_top`.',
      zh: '按会话类型返回 `chat_type` 为 `"group"`（`member_count`、`group_name`、只读 `group_notice` 预览、`group_remark`、`my_alias_in_group`、可见 `members`）、`"contact"`（`nickname`、`wechat_id`、`remark`、`description`、`tags`、`region`、`source`）或 `"builtin"`（如「文件传输助手」），并包含 `mute_notifications` 与 `pin_to_top`。',
    },
    examples: [
      { label: callLabel, code: 'get_chat_info("产品周会")' },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_name": "产品周会",
  "chat_type": "group",
  "member_count": 14,
  "group_name": "产品周会",
  "group_notice": "每周五 15:00 评审，文档提前一天贴群里",
  "group_notice_truncated": false,
  "group_remark": null,
  "my_alias_in_group": "Banghao",
  "members": ["Lin Wei", "Zhang Hao", "Chen Yu", "Banghao"],
  "members_truncated": true,
  "mute_notifications": false,
  "pin_to_top": true,
  "display_member_names": true
}`,
      },
    ],
  },
  {
    name: 'download_chat_media',
    kind: 'action',
    annotation: 'read_only_hint=False · destructive_hint=False · idempotent_hint=False · open_world_hint=False',
    signature: `download_chat_media(
    chat_name: str | None = None,
    query: str | None = None,
    media_type: Literal["any", "image", "file"] = "any",
    sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    occurrence: int = 1,
    output_dir: str | None = None,
) -> dict`,
    summary: {
      en: 'Saves an image bubble (photo, GIF or screenshot — including textless photos) or a file attachment card from a chat to a collision-safe local file via security-scoped clipboard copy with automatic `NSSavePanel` fallback, returning `saved_path` and file metadata so a multimodal model or local tool can read it directly.',
      zh: '通过安全作用域剪贴板复制与 `NSSavePanel` 自动回退，把会话里的图片气泡（照片、GIF、截图，含无文字照片）或文件卡片保存为不覆盖已有文件的本地路径，返回 `saved_path` 与元数据，供多模态模型或本地脚本直接读取。',
    },
    params: [
      {
        name: 'chat_name',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Exact contact or group display name, or `None` to download from the active chat.',
          zh: '联系人或群聊的完整显示名；传 `None` 从当前打开的会话下载。',
        },
      },
      {
        name: 'query',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Filename, extension (such as `".pdf"` or `".xlsx"`), or OCR text inside a file card or screenshot. Omit it to match textless photos as well.',
          zh: '文件名、扩展名（如 `".pdf"`、`".xlsx"`）或截图/文件卡片上的可见文字。不传时也能匹配无文字照片。',
        },
      },
      {
        name: 'media_type',
        type: '"any" | "image" | "file"',
        fallback: '"any"',
        note: {
          en: 'Filter to image bubbles, file attachment cards, or either. Stickers, videos and voice bars are skipped automatically.',
          zh: '限定匹配图片气泡、文件卡片或两者皆可。表情包、视频和语音条会自动跳过。',
        },
      },
      {
        name: 'sender',
        type: '"ME" | "OTHER" | "UNKNOWN" | None',
        fallback: 'None',
        note: {
          en: 'Optional sender side filter when scanning newest to oldest.',
          zh: '从新往旧扫描时可选的发送侧过滤。',
        },
      },
      {
        name: 'occurrence',
        type: 'int',
        fallback: '1',
        note: {
          en: '1-based match index counting from newest to oldest (`1` saves the newest match).',
          zh: '从新往旧数的 1 起始序号（`1` 保存最新一条匹配）。',
        },
      },
      {
        name: 'output_dir',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Destination folder. Defaults to `WECHAT_MCP_DOWNLOAD_DIR` or `~/Library/Caches/wechat_mcp/downloads`.',
          zh: '保存目录。默认使用 `WECHAT_MCP_DOWNLOAD_DIR` 或 `~/Library/Caches/wechat_mcp/downloads`。',
        },
      },
    ],
    examples: [
      {
        label: callLabel,
        code: 'download_chat_media("财务对接", query=".xlsx", media_type="file")',
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_name": "财务对接",
  "saved_path": "/Users/me/Library/Caches/wechat_mcp/downloads/Q4_预算表_v2.xlsx",
  "filename": "Q4_预算表_v2.xlsx",
  "media_type": "file",
  "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "size_bytes": 48219,
  "sender": "OTHER",
  "matched_text": "Q4_预算表_v2.xlsx\\n47.1 KB"
}`,
      },
    ],
  },
  {
    name: 'reply_to_messages_by_chat',
    kind: 'action',
    signature: `reply_to_messages_by_chat(
    chat_name: str,
    reply_message: str | list[str] | None = None,
    quote_message: str | None = None,
    quote_sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    quote_occurrence: int = 1,
    file_paths: str | list[str] | None = None,
) -> dict`,
    summary: {
      en: 'Opens the chat and sends text bubbles, `1..9` local files or images, or both — optionally quoting an earlier bubble. `chat_name` is required so a reply cannot land in whichever chat happens to be open, and file sends abort with `composer_has_draft` if an unsent user draft is sitting in the input box.',
      zh: '打开会话并发送文字气泡、`1..9` 个本地文件或图片（或先发文字再发文件），也可引用更早的一条消息。`chat_name` 必填，避免发错到碰巧打开的会话；发送文件前若检测到输入框里已有未发草稿，会返回 `composer_has_draft` 中止，不误发草稿。',
    },
    params: [
      {
        name: 'chat_name',
        type: 'str',
        fallback: null,
        note: {
          en: 'Exact display name. On a miss the call returns `chat_not_found` with `candidates` and sends nothing.',
          zh: '完整显示名。没有精确匹配时返回 `chat_not_found` 和 `candidates`，不发送任何内容。',
        },
      },
      {
        name: 'reply_message',
        type: 'str | list[str] | None',
        fallback: 'None',
        note: {
          en: 'A `str` sends one bubble; a `list[str]` sends several bubbles in order. Omit it to send only `file_paths` (or just focus the chat). Must be non-empty when `quote_message` is set.',
          zh: '`str` 发一个气泡，`list[str]` 按顺序发多个气泡；只发 `file_paths`（或仅切换聚焦会话）时可省略。传了 `quote_message` 时不能为空。',
        },
      },
      {
        name: 'quote_message',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Exact text or a distinctive substring of the bubble to quote through WeChat’s native right-click `Quote` menu (including transcribed voice text). Short tokens (`<=4` ASCII or `<=2` CJK chars) match full bubble text only.',
          zh: '通过右键「引用」菜单引用的目标气泡完整文字或有区分度的子串（也支持已转写的语音文字）。短词（不超过 4 个 ASCII 或 2 个中文字符）只匹配整条气泡。',
        },
      },
      {
        name: 'quote_sender',
        type: '"ME" | "OTHER" | "UNKNOWN" | None',
        fallback: 'None',
        note: {
          en: 'Restricts quote matching to bubbles from one sender side (`"OTHER"` covers any contact or group member).',
          zh: '双方说过相同内容时，限定只匹配某一侧的气泡（群成员统一传 `"OTHER"`）。',
        },
      },
      {
        name: 'quote_occurrence',
        type: 'int',
        fallback: '1',
        note: {
          en: '1-based index counting from newest to oldest (`1` quotes the most recent match).',
          zh: '从新往旧数的 1 起始序号（`1` 引用最近一条匹配）。',
        },
      },
      {
        name: 'file_paths',
        type: 'str | list[str] | None',
        fallback: 'None',
        note: {
          en: 'One local path or `1..9` local paths (images, PDFs, Office docs, archives, code, audio/video) attached via lossless `NSPasteboard` `NSURL`. When combined with `reply_message`, text sends first and files follow.',
          zh: '单个或 `1..9` 个本地文件路径（图片、PDF、办公文档、压缩包、代码、音视频），通过无损 `NSPasteboard` `NSURL` 粘贴发送。与 `reply_message` 同时传入时先发文字再发文件。',
        },
      },
    ],
    examples: [
      {
        label: { en: 'Quote + file attachment', zh: '引用回复并附带文件' },
        code: `reply_to_messages_by_chat(
    "产品周会",
    "核对完了，修订版放下面",
    quote_message="记得核对 Q4 预算表",
    quote_sender="OTHER",
    file_paths=["/Users/me/Work/Q4_预算表_v3.xlsx"],
)`,
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_name": "产品周会",
  "sent": true,
  "sent_count": 2,
  "sent_messages": ["核对完了，修订版放下面"],
  "sent_files": ["/Users/me/Work/Q4_预算表_v3.xlsx"],
  "quoted": {
    "sender": "OTHER",
    "sender_name": "Lin Wei",
    "text": "记得核对 Q4 预算表"
  }
}`,
      },
    ],
  },
  {
    name: 'forward_message_by_chat',
    kind: 'action',
    signature: `forward_message_by_chat(
    to_chat_name: str | list[str],
    from_chat_name: str | None = None,
    query: str | None = None,
    message_type: Literal["any", "text", "image", "file", "card", "video"] = "any",
    sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    occurrence: int = 1,
    leave_message: str | None = None,
    confirm_forward: bool = False,
) -> dict`,
    summary: {
      en: 'Forwards an existing text bubble, photo/screenshot, video, file card, or link/forwarded `Chat History` card to `1..9` contacts or groups through WeChat’s native `Forward...` (`SessionPickerWindow`) dialog without re-downloading. Gated by `confirm_forward=False` by default: selects and verifies every recipient in the picker, then clicks `Cancel` so you can confirm before sending.',
      zh: '通过微信原生右键「转发...」（`SessionPickerWindow`）弹窗，把已有的文字气泡、照片/截图、视频、文件卡片或链接/合并转发卡片原样转发给 `1..9` 个联系人或群聊，无需重新下载上传。默认 `confirm_forward=False`：在弹窗里勾选并核验所有目标接收方后点击「取消」，返回预检结果供用户确认后再真正发送。',
    },
    params: [
      {
        name: 'to_chat_name',
        type: 'str | list[str]',
        fallback: null,
        note: {
          en: 'Exact target display name, or `1..9` exact display names (equivalent aliases like `"File Transfer"` / `"文件传输助手"` are deduplicated).',
          zh: '目标会话的完整显示名，或 `1..9` 个完整显示名列表（`"File Transfer"` 与 `"文件传输助手"` 等等价别名自动去重）。',
        },
      },
      {
        name: 'from_chat_name',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Source contact or group display name, or `None` to forward from the currently open chat.',
          zh: '来源联系人或群聊显示名；传 `None` 从当前打开的会话转发。',
        },
      },
      {
        name: 'query',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Optional text, filename or card title keyword. Omit it to match by `message_type`, `sender` and `occurrence` (e.g. `message_type="image", occurrence=1` for the latest photo).',
          zh: '可选的文字、文件名或卡片标题关键词。不传时按 `message_type`、`sender` 和 `occurrence` 匹配（例如 `message_type="image", occurrence=1` 取最新一张图）。',
        },
      },
      {
        name: 'message_type',
        type: '"any" | "text" | "image" | "file" | "card" | "video"',
        fallback: '"any"',
        note: {
          en: 'Expected message kind (`"card"` covers links, Mini Programs, Official Accounts, Contact Cards and forwarded `Chat History` bundles).',
          zh: '限定源消息类型（`"card"` 涵盖网页链接、小程序、公众号、名片和合并转发的「聊天记录」）。',
        },
      },
      {
        name: 'sender',
        type: '"ME" | "OTHER" | "UNKNOWN" | None',
        fallback: 'None',
        note: { en: 'Optional sender side filter on the source bubble.', zh: '源消息可选的发送侧过滤。' },
      },
      {
        name: 'occurrence',
        type: 'int',
        fallback: '1',
        note: {
          en: '1-based match index counting from newest to oldest.',
          zh: '从新往旧数的 1 起始匹配序号。',
        },
      },
      {
        name: 'leave_message',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Optional note entered into the picker’s `"Attach a message"` / `"给朋友留言"` box.',
          zh: '可选的附言，填入转发弹窗右下角的「给朋友留言」输入框。',
        },
      },
      {
        name: 'confirm_forward',
        type: 'bool',
        fallback: 'False',
        note: {
          en: '`False` runs a full recipient-selection dry run and clicks `Cancel`; `True` clicks `Send` after verifying the selected recipient count and titles.',
          zh: '`False` 完成接收方勾选核验后点「取消」做预检；`True` 在核验已选人数与标题一致后点击「发送」。',
        },
      },
    ],
    note: {
      en: 'WeChat does not support forwarding voice messages (`error_code="voice_not_forwardable"`). Transcribe the voice bar with `fetch_messages_by_chat(transcribe_voice=True)` and send its text via `reply_to_messages_by_chat` instead.',
      zh: '微信客户端不支持直接转发语音条（返回 `error_code="voice_not_forwardable"`）；可先用 `fetch_messages_by_chat(transcribe_voice=True)` 转成文字，再用 `reply_to_messages_by_chat` 发出。',
    },
    examples: [
      {
        label: { en: 'Dry-run check (default)', zh: '默认预检（不真正发出）' },
        code: `forward_message_by_chat(
    to_chat_name=["产品周会", "Lin Wei"],
    from_chat_name="财务对接",
    query="Q4_预算表_v2.xlsx",
    message_type="file",
)`,
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "status": "dry_run",
  "forwarded": false,
  "dry_run": true,
  "requires_confirmation": true,
  "from_chat_name": "财务对接",
  "to_chat_names": ["产品周会", "Lin Wei"],
  "recipient_count": 2,
  "matched_message": {
    "sender": "OTHER",
    "message_type": "file",
    "text": "Q4_预算表_v2.xlsx\\n47.1 KB",
    "filename": "Q4_预算表_v2.xlsx"
  },
  "leave_message": null
}`,
      },
    ],
  },
  {
    name: 'edit_contact_info',
    kind: 'action',
    annotation: 'read_only_hint=False · destructive_hint=False · idempotent_hint=True · open_world_hint=False',
    signature: `edit_contact_info(
    chat_name: str,
    remark: str | None = None,
    description: str | None = None,
) -> dict`,
    summary: {
      en: 'Opens a 1-on-1 contact’s `Chat Info` drawer and edits their local remark (`备注`) and/or description (`描述`). Pass `None` to leave a field untouched or `""` to clear it.',
      zh: '打开单聊联系人的「聊天信息」抽屉，修改本地备注（`remark`）和/或描述（`description`）。传 `None` 保持原样，传 `""` 清空该字段。',
    },
    params: [
      {
        name: 'chat_name',
        type: 'str',
        fallback: null,
        note: {
          en: 'Current exact display name of the 1-on-1 contact. Rejects groups with `chat_type_mismatch`.',
          zh: '单聊联系人当前的完整显示名。误传群聊名时会返回 `chat_type_mismatch`。',
        },
      },
      {
        name: 'remark',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'New local remark, `""` to reset back to the contact’s WeChat nickname, or `None` to leave unchanged.',
          zh: '新的本地备注名；传 `""` 恢复为对方原微信昵称，传 `None` 不修改。',
        },
      },
      {
        name: 'description',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'New contact description note, `""` to clear, or `None` to leave unchanged.',
          zh: '新的描述说明；传 `""` 清空，传 `None` 不修改。',
        },
      },
    ],
    note: {
      en: 'Changing `remark` changes how WeChat titles the chat header and sidebar row. Use the returned `chat_name` in subsequent calls for that contact.',
      zh: '修改 `remark` 会改变微信顶栏和侧栏里显示的会话名。后续再操作这位联系人时，使用返回值里的 `chat_name`。',
    },
    examples: [
      {
        label: callLabel,
        code: `edit_contact_info(
    "Lin Wei",
    remark="Lin Wei · 设计",
    description="负责移动端改版",
)`,
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_type": "contact",
  "previous_chat_name": "Lin Wei",
  "chat_name": "Lin Wei · 设计",
  "display_name_changed": true,
  "updated_fields": ["remark", "description"],
  "remark": "Lin Wei · 设计",
  "description": "负责移动端改版"
}`,
      },
    ],
  },
  {
    name: 'edit_group_chat_info',
    kind: 'action',
    annotation: 'read_only_hint=False · destructive_hint=False · idempotent_hint=True · open_world_hint=True',
    signature: `edit_group_chat_info(
    chat_name: str,
    group_remark: str | None = None,
    my_alias_in_group: str | None = None,
) -> dict`,
    summary: {
      en: 'Opens a group chat’s `Chat Info` drawer and edits your private local remark for the group (`group_remark`) and/or your own nickname inside that group (`my_alias_in_group`). The public `Group Name` and `Group Notice` are excluded by a vertical zone guard and modal abort check so they are never modified.',
      zh: '打开群聊的「聊天信息」抽屉，修改仅自己可见的群聊本地备注（`group_remark`）和/或你在本群的昵称（`my_alias_in_group`）。对公开的「群聊名称」和「群公告」设有区域隔离与弹窗中止保护，绝不会改动公开群名。',
    },
    params: [
      {
        name: 'chat_name',
        type: 'str',
        fallback: null,
        note: {
          en: 'Current exact display name of the group chat. Rejects 1-on-1 contacts with `chat_type_mismatch`.',
          zh: '群聊当前的完整显示名。误传单聊联系人时会返回 `chat_type_mismatch`。',
        },
      },
      {
        name: 'group_remark',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Private local alias for the group (visible only on your client), `""` to clear, or `None` to leave unchanged.',
          zh: '仅在你本机可见的群聊备注名；传 `""` 清空，传 `None` 不修改。',
        },
      },
      {
        name: 'my_alias_in_group',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Your own display alias seen by members of this group, `""` to clear, or `None` to leave unchanged.',
          zh: '群成员看到的你在本群的昵称；传 `""` 清空，传 `None` 不修改。',
        },
      },
    ],
    note: {
      en: 'If `group_remark` changes, WeChat displays the local remark as the chat’s title; pass the returned `chat_name` on subsequent calls.',
      zh: '修改 `group_remark` 后，微信会用该本地备注作为会话标题；后续调用请传入返回的 `chat_name`。',
    },
    examples: [
      {
        label: callLabel,
        code: `edit_group_chat_info(
    "598-FinalProj",
    group_remark="CS598 系统项目群",
    my_alias_in_group="Banghao",
)`,
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_type": "group",
  "previous_chat_name": "598-FinalProj",
  "chat_name": "CS598 系统项目群",
  "display_name_changed": true,
  "updated_fields": ["group_remark", "my_alias_in_group"],
  "group_remark": "CS598 系统项目群",
  "my_alias_in_group": "Banghao"
}`,
      },
    ],
  },
  {
    name: 'publish_moment',
    kind: 'action',
    signature: `publish_moment(
    content: str = "",
    media_paths: list[str] | None = None,
    publish: bool = True,
) -> dict`,
    summary: {
      en: 'Posts to Moments: text only, 1 to 9 photos, or one video, with or without a caption. Inputs are validated before the UI is touched. With `publish=False` the composer is filled in and left open for you to review.',
      zh: '发朋友圈：纯文字、1 到 9 张图片，或 1 个视频，配文可有可无。操作界面之前先校验参数。`publish=False` 时只把编辑框填好并留在屏幕上，等你确认。',
    },
    params: [
      {
        name: 'content',
        type: 'str',
        fallback: '""',
        note: { en: 'Caption. Required when there is no media.', zh: '配文。没有媒体文件时必填。' },
      },
      {
        name: 'media_paths',
        type: 'list[str] | None',
        fallback: 'None',
        note: {
          en: 'Local files: 1 to 9 images attached in list order, or exactly one video. Images and video cannot be mixed. Images: jpg, jpeg, png, gif, webp, heic, bmp, tiff. Video: mp4, mov, m4v.',
          zh: '本地文件：1 到 9 张图片，按列表顺序附上；或者恰好 1 个视频。图片和视频不能混发。图片格式：jpg、jpeg、png、gif、webp、heic、bmp、tiff；视频格式：mp4、mov、m4v。',
        },
      },
      {
        name: 'publish',
        type: 'bool',
        fallback: 'True',
        note: {
          en: '`False` stages the draft and does not click Post.',
          zh: '传 `False` 只准备草稿，不点「发表」。',
        },
      },
    ],
    examples: [
      {
        label: callLabel,
        code: `publish_moment(
    content="周末去了趟西湖",
    media_paths=[
        "/Users/me/Pictures/hz/01.jpg",
        "/Users/me/Pictures/hz/02.jpg",
        "/Users/me/Pictures/hz/03.jpg",
    ],
    publish=False,
)`,
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "content": "周末去了趟西湖",
  "media_paths": [
    "/Users/me/Pictures/hz/01.jpg",
    "/Users/me/Pictures/hz/02.jpg",
    "/Users/me/Pictures/hz/03.jpg"
  ],
  "media_count": 3,
  "posted": false
}`,
      },
    ],
  },
  {
    name: 'add_contact_by_wechat_id',
    kind: 'action',
    signature: `add_contact_by_wechat_id(
    wechat_id: str,
    friending_msg: str | None = None,
    remark: str | None = None,
    privacy: Literal["all", "chats_only"] = "all",
    hide_my_posts: bool = False,
    hide_their_posts: bool = False,
) -> dict`,
    summary: {
      en: 'Searches a WeChat ID or bound phone number and sends a friend request through WeChat’s own Add Contacts and Send Friend Request windows.',
      zh: '按微信号或绑定的手机号搜索用户，通过微信自带的「添加朋友」和「申请添加朋友」窗口发出好友申请。',
    },
    params: [
      {
        name: 'wechat_id',
        type: 'str',
        fallback: null,
        note: {
          en: 'A 6 to 20 character WeChat ID, or a phone number bound to the account.',
          zh: '6 到 20 个字符的微信号，或账号绑定的手机号。',
        },
      },
      {
        name: 'friending_msg',
        type: 'str | None',
        fallback: 'None',
        note: { en: 'Greeting sent with the request.', zh: '随申请发送的验证语。' },
      },
      {
        name: 'remark',
        type: 'str | None',
        fallback: 'None',
        note: { en: 'Alias saved for the contact.', zh: '给对方设置的备注名。' },
      },
      {
        name: 'privacy',
        type: '"all" | "chats_only"',
        fallback: '"all"',
        note: {
          en: '`"all"` selects Chats, Moments, WeRun, etc. `"chats_only"` selects Chats Only.',
          zh: '`"all"` 对应「聊天、朋友圈、微信运动等」，`"chats_only"` 对应「仅聊天」。',
        },
      },
      {
        name: 'hide_my_posts',
        type: 'bool',
        fallback: 'False',
        note: {
          en: 'Hide your Moments from this contact. Applies when `privacy` is `"all"`.',
          zh: '不让对方看你的朋友圈。仅在 `privacy` 为 `"all"` 时生效。',
        },
      },
      {
        name: 'hide_their_posts',
        type: 'bool',
        fallback: 'False',
        note: {
          en: 'Hide their Moments from you. Applies when `privacy` is `"all"`.',
          zh: '不看对方的朋友圈。仅在 `privacy` 为 `"all"` 时生效。',
        },
      },
    ],
    note: {
      en: 'Success returns `status` `"request_sent"`, or `"added"` when the account accepts without verification. A failure returns an `error_code` such as `already_contact`, `user_not_found`, `search_entry_not_found`, `ui_step_failed` or `invalid_argument`, with the `stage` it stopped at; `unexpected_error` has no `stage`.',
      zh: '成功时 `status` 为 `"request_sent"`，对方无需验证就通过时为 `"added"`。失败时返回 `error_code`，例如 `already_contact`、`user_not_found`、`search_entry_not_found`、`ui_step_failed` 或 `invalid_argument`，并用 `stage` 指出停在哪一步；`unexpected_error` 不带 `stage`。',
    },
    examples: [
      {
        label: callLabel,
        code: `add_contact_by_wechat_id(
    "lin_wei_92",
    friending_msg="我是周会上的小陈",
    remark="Lin Wei 设计",
)`,
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "status": "request_sent",
  "wechat_id": "lin_wei_92",
  "friending_msg": "我是周会上的小陈",
  "remark": "Lin Wei 设计",
  "privacy": "all",
  "hide_my_posts": false,
  "hide_their_posts": false
}`,
      },
    ],
  },
]

// ToolAnnotations as declared in mcp_server.py.
export const annotations = {
  read: 'read_only_hint=True · destructive_hint=False · idempotent_hint=True · open_world_hint=False',
  action: 'read_only_hint=False · destructive_hint=False · idempotent_hint=False · open_world_hint=True',
}

export const toolsCopy = {
  title: { en: 'Eleven tools', zh: '十一个工具' },
  lede: {
    en: 'Four read and seven act — covering unread triage, local history search, voice and forwarded-bundle reading, image and file I/O, dry-run-gated forwarding, profile inspection, remarks, contacts and Moments. Every result is a dict with `ok`; a failure adds an `error_code` an agent can branch on.',
    zh: '四个只读，七个执行本地写入或界面操作——覆盖未读分拣、本地聊天记录搜索、语音转写与合并转发展开、图片与文件收发、带预检门控的转发、资料查看、备注修改、加好友与朋友圈。每个返回值都是带 `ok` 的 dict，失败时附带 `error_code`，agent 可以据此分支。',
  },
  tablist: { en: 'Tool', zh: '工具' },
  kind: {
    read: { en: 'read-only', zh: '只读' },
    action: { en: 'action', zh: '操作' },
  },
  signature: { en: 'Signature', zh: '签名' },
  parameters: { en: 'Parameters', zh: '参数' },
  noParameters: { en: 'No parameters.', zh: '没有参数。' },
  required: { en: 'required', zh: '必填' },
  server: [
    {
      term: { en: 'Transports', zh: '传输方式' },
      body: {
        en: '`stdio` by default. `streamable-http` and `sse` bind `127.0.0.1:8000` unless you pass `--host` and `--port`.',
        zh: '默认 `stdio`。`streamable-http` 和 `sse` 默认绑定 `127.0.0.1:8000`，可用 `--host`、`--port` 修改。',
      },
    },
    {
      term: { en: 'One call at a time', zh: '一次只执行一个调用' },
      body: {
        en: 'A process-wide lock serializes tool calls, so concurrent requests cannot interleave clicks or clipboard writes.',
        zh: '进程内用一把锁串行执行所有工具调用，并发请求不会交错点击，也不会抢剪贴板。',
      },
    },
    {
      term: { en: 'Server instructions', zh: '服务器级 instructions' },
      body: {
        en: 'Workflow `instructions` are sent at initialization: triage unread badges or search history without clearing red dots, fetch with `next_offset` before replying, download media to inspect attachments directly, dry-run `forward_message_by_chat` before sending, and use the returned `chat_name` after changing a remark.',
        zh: '初始化时下发工作流 `instructions`：先做不消红点的未读分拣或本地检索，回复前先读上下文并用 `next_offset` 翻页，遇到图片或文档先下载再查看，转发先走 `confirm_forward=False` 预检，修改备注后改用返回的 `chat_name`。',
      },
    },
  ],
}

export const skill = {
  title: { en: 'The plugin and the `wechat` skill', zh: 'Plugin 与 `wechat` skill' },
  body: {
    en: '`plugins/wechat-mcp` packages the MCP server config with one skill, `skills/wechat/SKILL.md`, a concise multimodal workflow guide. An agent keeps only the skill’s name and description in context and loads the body when a request mentions WeChat, Weixin, 微信, 文件传输助手, Moments or 朋友圈.',
    zh: '`plugins/wechat-mcp` 把 MCP 服务器配置和一个 skill 打包在一起：`skills/wechat/SKILL.md`，一份精炼的多模态工作流说明。Agent 平时只在上下文里保留它的名称和描述，用户提到 WeChat、Weixin、微信、文件传输助手、Moments 或朋友圈时才加载正文。',
  },
  tree: `plugins/wechat-mcp/
├── .claude-plugin/plugin.json
├── plugin.json
├── mcp_config.json
├── README.md
├── assets/{icon.png,logo.svg}
└── skills/wechat/SKILL.md`,
  treeLabel: { en: 'Bundle layout', zh: '目录结构' },
  rules: [
    {
      term: { en: 'Triage and search without clearing unread', zh: '分拣与检索不消未读红点' },
      body: {
        en: 'Use `list_recent_chats(unread_only=True)` to inspect unread badges, `@me` and previews, and `search_chat_messages(...)` (`newest_first`) to find keywords across local history before opening a chat.',
        zh: '先用 `list_recent_chats(unread_only=True)` 查看未读角标、`@我` 与摘要，或用 `search_chat_messages(...)`（`newest_first`）跨会话检索关键词，不急着点进会话清掉红点。',
      },
    },
    {
      term: { en: 'Page back without duplicates', zh: '按 `next_offset` 向前翻页' },
      body: {
        en: 'Start `fetch_messages_by_chat` at `offset=0` (with voice transcription and forwarded-bundle expansion on by default) and continue with `offset=next_offset` while `has_more` is true, instead of raising `limit`.',
        zh: '`fetch_messages_by_chat` 从 `offset=0` 开始（默认开启语音转写与合并转发展开），`has_more` 为 true 时传 `offset=next_offset` 往前取，而不是加大 `limit`。',
      },
    },
    {
      term: { en: 'Inspect attachments and send files cleanly', zh: '下载查看附件与发送本地文件' },
      body: {
        en: 'Call `download_chat_media` to pull photos, screenshots, PDFs or spreadsheets to local disk for direct inspection, and pass `file_paths` to `reply_to_messages_by_chat` when returning revised files.',
        zh: '收到图片、截图、PDF 或表格时用 `download_chat_media` 保存到本地直接读取；回传修改后的文件或图片时给 `reply_to_messages_by_chat` 传 `file_paths`。',
      },
    },
    {
      term: { en: 'Write like IM', zh: '按聊天的口吻写' },
      body: {
        en: 'Match the language and register of recent bubbles. No surrounding quotes, speaker labels or Markdown. Two or three short thoughts go out as a `list[str]`, and `quote_message` quotes an earlier bubble when context has moved on.',
        zh: '语言和语气跟着最近几条气泡走。不加引号、不加说话人前缀、不用 Markdown。两三句短话用 `list[str]` 分成几个气泡发；上下文隔了几条时用 `quote_message` 引用原消息。',
      },
    },
    {
      term: { en: 'Dry-run forwards and confirm commitments', zh: '转发先预检，涉及承诺先确认' },
      body: {
        en: 'Sent messages cannot be recalled. Always call `forward_message_by_chat` with `confirm_forward=False` first to verify the matched item and recipients, and never commit money, schedules, approvals or private info without confirmation.',
        zh: '已发出的消息无法撤回。调用 `forward_message_by_chat` 先保持 `confirm_forward=False` 核对源消息与接收方；未获用户明确确认前，不替用户承诺金钱、日程、审批或透露隐私。',
      },
    },
    {
      term: { en: 'Moments as drafts', zh: '朋友圈先填好，不发表' },
      body: {
        en: '`publish=False` unless you say to post now, so the filled composer stays open for a final look.',
        zh: '除非用户明确说立即发布，否则用 `publish=False`，填好的编辑框留在屏幕上等最后确认。',
      },
    },
  ],
}
