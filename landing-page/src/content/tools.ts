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
  annotation?: string[]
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
      en: 'Reads the title of the open chat and the session rows in the sidebar: numeric unread badges, the red dot on a muted chat, `[Someone@me]` and `[Draft]` markers, timestamps and previews. It never clicks into a chat, so unread state stays as it was. With default arguments it captures one frame and does not scroll; when `limit` or `unread_only=True` needs rows below the visible ones, it scrolls the sidebar down and then back to the top.',
      zh: '读取当前打开的会话标题和侧栏里的会话行：数字未读角标、免打扰会话的红点、`[有人@我]` 和 `[草稿]` 标记、时间和消息预览。全程不点进任何会话，未读状态保持原样。默认参数只截一帧、不滚动；`limit` 或 `unread_only=True` 需要可见范围以下的会话时，向下滚动侧栏，结束后滚回顶部。',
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
          zh: '只保留 `unread=True` 的会话（数字红标、免打扰红点或 `[有人@我]`），需要时越过顶部已读的置顶会话。',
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
      "unread_badge": "dot",
      "unread_count": 5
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
      en: 'Opens the chat from the sidebar, or through global search if it is not there, with exact-name matching in Contacts and then Group Chats, and returns one page of messages ordered oldest to newest. By default a forwarded `Chat History` card is opened and its messages come back as `forwarded_messages`, and a voice bar is transcribed by WeChat’s own `Audio to Text` without playing audio. In a group, `"OTHER"` bubbles carry `sender_name` when WeChat shows member names.',
      zh: '先在侧栏里找会话，找不到再走全局搜索，按「联系人」「群聊」的顺序做名称精确匹配；返回一页消息，按从旧到新排列。默认会打开合并转发的「聊天记录」卡片，里面的消息放在 `forwarded_messages` 里返回；语音条交给微信自带的「语音转文字」转写，不播放声音。群聊里微信显示成员昵称时，对方的气泡带 `sender_name`。',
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
          en: 'Opens forwarded `Chat History` / `聊天记录` cards inside the returned `[offset, offset + limit)` slice and attaches `forwarded_title`, `forwarded_messages` and `forwarded_truncated`. Pass `False` during fast multi-chat triage.',
          zh: '打开当前 `[offset, offset + limit)` 分页内的合并转发「聊天记录」卡片，附上 `forwarded_title`、`forwarded_messages` 与 `forwarded_truncated`。快速批量扫多会话时可传 `False`。',
        },
      },
      {
        name: 'transcribe_voice',
        type: 'bool',
        fallback: 'True',
        note: {
          en: 'Reads, or triggers, WeChat’s own `Audio to Text` transcript for each voice bar in the returned page, without playing audio. Those messages carry `is_voice=True`, `voice_transcribed` and `voice_duration_sec`. Transcribing clears the unread red dot on the voice bar; pass `False` to get `"[Voice 12\\"]"` placeholders and leave the dots alone.',
          zh: '对当前分页内的每个语音条读取或触发微信自带的「语音转文字」，不播放声音。这些消息带 `is_voice=True`、`voice_transcribed` 和 `voice_duration_sec`。转写会消掉语音条上的未读红点；传 `False` 则返回 `"[Voice 12\\"]"` 占位文本，红点保持不变。',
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
      en: 'Runs a full-text search over WeChat’s local chat history, across all chats or inside one `chat_name`, through WeChat’s separate `Search chat history` window (`SearchMsgWindow`). The main window stays on the chat it was showing and no unread badge is cleared. Matches come back `newest_first`, the reverse of `fetch_messages_by_chat`.',
      zh: '通过微信独立的「搜索聊天记录」窗口（`SearchMsgWindow`）对本地聊天记录做全文搜索，可以搜全部会话，也可以限定在一个 `chat_name` 内。主窗口停在原来的会话上，不消除任何未读角标。结果按 `newest_first`（从新到旧）返回，与 `fetch_messages_by_chat` 的顺序相反。',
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
          en: 'In global mode (`chat_name=None`), maximum matching sessions to expand (`0..20`), splitting `limit` fairly across sessions. Pass `0` to get only the per-chat match counts and previews in `matched_chats`.',
          zh: '全局搜索（`chat_name=None`）时最多展开的匹配会话数（`0..20`），`limit` 在这些会话之间均摊；传 `0` 只返回 `matched_chats` 里各会话的命中数和预览。',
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
      en: 'Reads the metadata of a group, a 1-on-1 contact or a built-in session from WeChat’s `Chat Info` drawer (the `...` button) and, for a contact, the profile card. It edits no setting or message and closes what it opened before returning. A `chat_name` other than the open chat makes WeChat switch to that chat first, which marks it read.',
      zh: '从「聊天信息」抽屉（`...` 按钮）读取群聊、单聊联系人或内置会话的资料，单聊还会读头像资料卡。不修改任何设置或消息，返回前收起它打开的抽屉和资料卡。`chat_name` 不是当前会话时，会先切换到该会话，微信会把它标为已读。',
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
    annotation: [
      'read_only_hint=False',
      'destructive_hint=False',
      'idempotent_hint=False',
      'open_world_hint=False',
    ],
    signature: `download_chat_media(
    chat_name: str | None = None,
    query: str | None = None,
    media_type: Literal["any", "image", "file"] = "any",
    sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    occurrence: int = 1,
    output_dir: str | None = None,
) -> dict`,
    summary: {
      en: 'Saves one image bubble (a photo, GIF or screenshot, with or without text in it) or one file card from a chat to local disk and returns `saved_path` with the file’s metadata, so a multimodal model or a local tool can open the saved file directly. The original file is copied through the clipboard, with `NSSavePanel` as the fallback, and an existing file of the same name is never overwritten.',
      zh: '把会话里的一个图片气泡（照片、GIF 或截图，有没有文字都可以）或一张文件卡片保存到本地，返回 `saved_path` 和文件元数据，多模态模型或本地工具可以直接打开这个文件。原文件通过剪贴板复制取出，失败时改用 `NSSavePanel`；本地已有同名文件时不覆盖。',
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
          zh: '文件名、扩展名（如 `".pdf"`、`".xlsx"`）或截图、文件卡片上的可见文字。不传时也能匹配无文字照片。',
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
      en: 'Opens the chat and sends text bubbles, `1..9` local files or images, or text followed by files, optionally quoting an earlier bubble. `chat_name` is required so a reply cannot land in whichever chat happens to be open. A file send stops with `composer_has_draft` when the input box already holds an unsent draft, so the draft is not sent by accident.',
      zh: '打开会话并发送文字气泡、`1..9` 个本地文件或图片，或者先发文字再发文件，也可以引用会话里更早的一条消息。`chat_name` 必填，避免回复发到碰巧打开着的别的会话里。发文件前如果输入框里已有未发出的草稿，返回 `composer_has_draft` 并停止，草稿不会被误发。',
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
          en: 'One local path, or a list of `1..9` (images, PDFs, documents, archives, code, audio or video). Each file is pasted as an `NSURL` through `NSPasteboard`, which keeps its original filename. With `reply_message`, text goes first and files follow.',
          zh: '一个本地路径，或 `1..9` 个路径的列表（图片、PDF、文档、压缩包、代码、音视频）。每个文件以 `NSURL` 形式经 `NSPasteboard` 粘贴，保留原文件名。同时传了 `reply_message` 时先发文字，再发文件。',
        },
      },
    ],
    examples: [
      {
        label: { en: 'Quote with a file attachment', zh: '引用回复并附带文件' },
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
      en: 'Forwards a message that is already in a chat (a text bubble, photo or screenshot, video, file card, link card or forwarded `Chat History` card) to `1..9` contacts or groups through WeChat’s own `Forward...` dialog (`SessionPickerWindow`), with no download and re-upload. The default `confirm_forward=False` is a dry run: it selects and verifies every recipient in the picker, clicks `Cancel`, and returns what it matched. Call again with `confirm_forward=True` to send.',
      zh: '通过微信自带的「转发...」弹窗（`SessionPickerWindow`），把会话里已有的一条消息（文字气泡、照片或截图、视频、文件卡片、链接卡片或合并转发的「聊天记录」卡片）转发给 `1..9` 个联系人或群聊，不需要先下载再上传。默认 `confirm_forward=False` 只做预检：在弹窗里勾选并核对每个接收方，点「取消」，返回匹配到的消息和接收方。确认无误后再以 `confirm_forward=True` 调用，才真正发出。',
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
          en: 'Expected message kind (`"card"` covers links, Mini Programs, Official Accounts, Contact Cards and forwarded `Chat History` cards).',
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
  "leave_message": null,
  "next_action": "Ask the user to confirm forwarding \`matched_message\` to \`to_chat_names\`, then re-call \`forward_message_by_chat\` with \`confirm_forward=True\`."
}`,
      },
    ],
  },
  {
    name: 'edit_contact_info',
    kind: 'action',
    annotation: [
      'read_only_hint=False',
      'destructive_hint=False',
      'idempotent_hint=True',
      'open_world_hint=False',
    ],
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
    remark="Lin Wei 设计",
    description="负责移动端改版",
)`,
      },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_type": "contact",
  "previous_chat_name": "Lin Wei",
  "chat_name": "Lin Wei 设计",
  "display_name_changed": true,
  "updated_fields": ["remark", "description"],
  "remark": "Lin Wei 设计",
  "description": "负责移动端改版"
}`,
      },
    ],
  },
  {
    name: 'edit_group_chat_info',
    kind: 'action',
    annotation: [
      'read_only_hint=False',
      'destructive_hint=False',
      'idempotent_hint=True',
      'open_world_hint=True',
    ],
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
  read: ['read_only_hint=True', 'destructive_hint=False', 'idempotent_hint=True', 'open_world_hint=False'],
  action: ['read_only_hint=False', 'destructive_hint=False', 'idempotent_hint=False', 'open_world_hint=True'],
}

export const toolsCopy = {
  title: { en: 'Eleven tools', zh: '十一个工具' },
  lede: {
    en: 'Four read and seven act. Together they cover unread triage, local history search, voice transcription, forwarded chat history, images and files in both directions, forwarding with a dry run, contact and group info, remarks, friend requests and Moments. Every result is a dict with `ok`; a failure adds an `error_code` an agent can branch on.',
    zh: '四个只读，七个执行操作。合起来覆盖未读分拣、本地聊天记录搜索、语音转文字、合并转发的聊天记录、图片和文件的收发、先预检的转发、联系人与群聊资料、备注、加好友和朋友圈。每个返回值都是带 `ok` 的 dict，失败时附带 `error_code`，agent 可以据此分支。',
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
        en: 'Workflow `instructions` are sent at initialization: triage unread chats and search history without clearing badges, fetch before replying and page with `next_offset`, download media to open attachments directly, dry-run `forward_message_by_chat` before sending, and use the returned `chat_name` after changing a remark.',
        zh: '初始化时下发一段工作流 `instructions`：分拣未读、搜索聊天记录都不消红点，回复前先读消息并用 `next_offset` 翻页，图片和文件先下载再打开，转发先用 `confirm_forward=False` 预检，修改备注后改用返回的 `chat_name`。',
      },
    },
  ],
}

export const skill = {
  title: { en: 'The plugin and the `wechat` skill', zh: 'Plugin 与 `wechat` skill' },
  body: {
    en: '`plugins/wechat-mcp` packages the MCP server config with one skill, `skills/wechat/SKILL.md`, a short workflow guide. An agent keeps only the skill’s name and description in context and loads the body when a request mentions WeChat, Weixin, 微信, 文件传输助手, Moments or 朋友圈.',
    zh: '`plugins/wechat-mcp` 把 MCP 服务器配置和一个 skill 打包在一起：`skills/wechat/SKILL.md`，一份简短的工作流说明。Agent 平时只在上下文里保留它的名称和描述，用户提到 WeChat、Weixin、微信、文件传输助手、Moments 或朋友圈时才加载正文。',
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
      term: { en: 'Triage and search without clearing unread', zh: '分拣和搜索都不消未读红点' },
      body: {
        en: 'Call `list_recent_chats(unread_only=True)` for unread badges, `@me` markers and previews, and `search_chat_messages(...)` to find a keyword across local history, both before opening any chat, because WeChat marks a chat read once it is opened.',
        zh: '用 `list_recent_chats(unread_only=True)` 看未读角标、`@我` 标记和消息预览，用 `search_chat_messages(...)` 跨会话搜关键词，都在点进会话之前做，因为点进会话后微信会把它标为已读。',
      },
    },
    {
      term: { en: 'Page back without duplicates', zh: '按 next_offset 向前翻页' },
      body: {
        en: 'Start `fetch_messages_by_chat` at `offset=0` (voice transcription and forwarded-card expansion are on by default) and continue with `offset=next_offset` while `has_more` is true, instead of raising `limit`.',
        zh: '`fetch_messages_by_chat` 从 `offset=0` 开始（默认开启语音转写与合并转发展开），`has_more` 为 true 时传 `offset=next_offset` 往前取，而不是加大 `limit`。',
      },
    },
    {
      term: { en: 'Download attachments, send local files', zh: '下载附件，发送本地文件' },
      body: {
        en: 'Call `download_chat_media` to save a photo, screenshot, PDF or spreadsheet to disk and open the saved file directly. Pass `file_paths` to `reply_to_messages_by_chat` to send a file back.',
        zh: '收到照片、截图、PDF 或表格时，用 `download_chat_media` 存到本地再直接打开；要把文件发回去，给 `reply_to_messages_by_chat` 传 `file_paths`。',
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
        en: 'The MCP tools cannot recall a message once it is sent. Call `forward_message_by_chat` with `confirm_forward=False` first and check the matched message and the recipients. The agent must not commit money, schedules or approvals, or share private third-party information, without your explicit confirmation.',
        zh: 'MCP 工具没法撤回已发出的消息。转发先用 `confirm_forward=False` 调 `forward_message_by_chat`，核对匹配到的消息和接收方。没有用户的明确确认，agent 不得替用户承诺金钱、日程、审批，也不得透露第三方的隐私信息。',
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
