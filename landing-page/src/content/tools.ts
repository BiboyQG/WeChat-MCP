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

// Signatures, defaults and result shapes follow src/wechat_mcp/mcp_server.py at v0.3.1.
export const tools: Tool[] = [
  {
    name: 'list_recent_chats',
    kind: 'read',
    signature: 'list_recent_chats() -> dict',
    summary: {
      en: 'One frame of the main window: the title of the open chat and the sessions visible in the sidebar, in the order the sidebar shows them (pinned chats, then most recent). No clicks and no scrolling.',
      zh: '只截一帧主窗口：返回当前打开的会话标题，以及侧栏里可见的会话，顺序与侧栏从上到下一致（置顶会话在前，其余按最近活动）。不点击，不滚动。',
    },
    params: [],
    note: {
      en: '`sidebar_collapsed` is `true` when the window is narrow enough that the sidebar shows avatars only (sidebar narrower than 110pt). `recent_chats` is then empty, and chats are opened through global search instead.',
      zh: '窗口窄到侧栏只剩头像（侧栏宽度小于 110pt）时，`sidebar_collapsed` 为 `true`，此时 `recent_chats` 为空，打开会话改走全局搜索。',
    },
    examples: [
      { label: callLabel, code: 'list_recent_chats()' },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "current_chat": "产品周会",
  "sidebar_collapsed": false,
  "recent_chats": ["产品周会", "Lin Wei", "File Transfer", "妈妈"]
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
) -> dict`,
    summary: {
      en: 'Opens the chat from the sidebar, or through global search with exact-name matching in Contacts and then Group Chats, and returns one page of messages ordered oldest to newest. `offset` counts back from the newest message, so as long as no new message arrives in between, the next page starts where the last one ended.',
      zh: '先在侧栏里找会话，找不到再走全局搜索，按「联系人」「群聊」的顺序做名称精确匹配；返回一页消息，按从旧到新排列。`offset` 从最新一条往回数，所以只要期间没有新消息，下一页正好接在上一页之前。',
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
        note: { en: 'Page size, from 1 to 200.', zh: '每页条数，1 到 200。' },
      },
      {
        name: 'offset',
        type: 'int',
        fallback: '0',
        note: {
          en: 'How many of the newest messages to skip. Pass the previous `next_offset` to page back.',
          zh: '跳过最新的多少条。往前翻页时传上一次返回的 `next_offset`。',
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
    { "sender": "OTHER", "text": "周五评审改到下午 3 点" },
    { "sender": "ME", "text": "OK，slides 今晚发群里" },
    { "sender": "OTHER", "text": "记得带 Q3 数据" }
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
    name: 'reply_to_messages_by_chat',
    kind: 'action',
    signature: `reply_to_messages_by_chat(
    chat_name: str,
    reply_message: str | list[str] | None = None,
    quote_message: str | None = None,
    quote_sender: Literal["ME", "OTHER", "UNKNOWN"] | None = None,
    quote_occurrence: int = 1,
) -> dict`,
    summary: {
      en: 'Opens the chat and sends, optionally quoting an earlier bubble. A `str` is one bubble, a `list[str]` is several bubbles sent in order within one call (when `quote_message` is set, the first bubble carries the quote and the rest follow), and `None` only opens the chat. `chat_name` is required so a reply cannot land in whichever chat happens to be open.',
      zh: '打开会话并发送，也可以引用会话里更早的一条消息。`str` 发一个气泡，`list[str]` 在一次调用里按顺序发多个气泡（传了 `quote_message` 时，第一个气泡带引用，其余紧接着发出），`None` 只打开会话不发送。`chat_name` 必填，避免回复发到碰巧打开着的别的会话里。',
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
          en: 'Empty strings are dropped. Each remaining string is pasted and sent with Return as its own message. Must be non-empty when `quote_message` is set.',
          zh: '空字符串会被丢弃。其余每个字符串各自粘贴、按回车，作为单独一条消息发出。传了 `quote_message` 时不能为空。',
        },
      },
      {
        name: 'quote_message',
        type: 'str | None',
        fallback: 'None',
        note: {
          en: 'Exact text or a distinctive substring of the bubble to quote through WeChat’s native right-click `Quote` menu. Short tokens (up to 4 ASCII chars like `"ok"` or 2 CJK chars like `"好的"`) match full bubble text only.',
          zh: '要通过微信原生右键「引用」菜单引用的气泡完整文字或有区分度的子串。短词（不超过 4 个 ASCII 字符如 `"ok"`，或 2 个中文字符如 `"好的"`）只匹配整条气泡文本。',
        },
      },
      {
        name: 'quote_sender',
        type: '"ME" | "OTHER" | "UNKNOWN" | None',
        fallback: 'None',
        note: {
          en: 'Restricts quote matching to bubbles from one sender side when both sides said the same thing.',
          zh: '双方说过相同内容时，限定只匹配某一侧的气泡。',
        },
      },
      {
        name: 'quote_occurrence',
        type: 'int',
        fallback: '1',
        note: {
          en: '1-based index counting from newest to oldest (`1` quotes the most recent match, `2` the one before it).',
          zh: '从新往旧数的 1 起始序号（`1` 引用最近的一条匹配，`2` 引用再早一条）。',
        },
      },
    ],
    examples: [
      { label: callLabel, code: 'reply_to_messages_by_chat("Lin Wei", ["可以", "我三点前到"])' },
      {
        label: returnsLabel,
        code: `{
  "ok": true,
  "chat_name": "Lin Wei",
  "sent": true,
  "sent_count": 2,
  "sent_messages": ["可以", "我三点前到"]
}`,
      },
      {
        label: { en: 'Quoted reply', zh: '引用回复' },
        code: `reply_to_messages_by_chat(
    "产品周会",
    "收到，今晚前把这一版补齐",
    quote_message="记得带 Q3 数据",
    quote_sender="OTHER",
)
# ->
{
  "ok": true,
  "chat_name": "产品周会",
  "sent": true,
  "sent_count": 1,
  "sent_messages": ["收到，今晚前把这一版补齐"],
  "quoted": { "sender": "OTHER", "text": "记得带 Q3 数据" }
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
  title: { en: 'Seven tools', zh: '七个工具' },
  lede: {
    en: 'Two read and five act. Every result is a dict with `ok`; a failure adds an `error_code` an agent can branch on.',
    zh: '两个只读，五个会操作界面。每个返回值都是带 `ok` 的 dict，失败时附带 `error_code`，agent 可以据此分支。',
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
        en: 'Workflow `instructions` are sent at initialization: list chats first, fetch before replying, page with `next_offset`, quote specific bubbles with `quote_message`, and use the returned `chat_name` after updating a remark.',
        zh: '初始化时下发一段工作流 `instructions`：先列出会话，回复前先读消息，用 `next_offset` 翻页，用 `quote_message` 引用具体气泡，修改备注后改用返回的 `chat_name`。',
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
      term: { en: 'Resolve the chat first', zh: '先确认是哪个会话' },
      body: {
        en: 'Call `list_recent_chats()` before switching. On `chat_not_found`, retry only when one candidate clearly matches; otherwise show the candidates and ask.',
        zh: '切换会话前先调 `list_recent_chats()`。遇到 `chat_not_found`，只有一个候选明确对得上时才重试，否则把候选列给用户选。',
      },
    },
    {
      term: { en: 'Search history backward', zh: '向前翻历史' },
      body: {
        en: 'Start at `offset=0` and continue with `offset=next_offset` while `has_more` is true, instead of raising `limit`.',
        zh: '从 `offset=0` 开始，`has_more` 为 true 时用 `offset=next_offset` 继续往前取，而不是加大 `limit`。',
      },
    },
    {
      term: { en: 'Triage several chats', zh: '多会话分类处理' },
      body: {
        en: 'Fetch `limit=20` from each chat, then sort the results into reply needed, FYI, and drafted replies.',
        zh: '每个会话取 `limit=20`，然后分成「需要回复」「仅供了解」和「回复草稿」三类。',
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
      term: { en: 'Confirm before committing', zh: '涉及承诺先确认' },
      body: {
        en: 'The MCP tools cannot recall a message once it is sent. The agent must not commit money, schedules or approvals, or share private third-party information, without your explicit confirmation.',
        zh: 'MCP 工具没法撤回已发出的消息。没有用户的明确确认，agent 不得替用户承诺金钱、日程、审批，也不得透露第三方的隐私信息。',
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
