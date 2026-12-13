import type { L10n } from '../prefs'

type Release = {
  version: string
  // PyPI upload date (UTC).
  date: string
  title: L10n
  summary: L10n
  // Absent for a release whose PyPI package does not run.
  install?: string
  groups: { heading: L10n; items: L10n[] }[]
}

export const changelogCopy = {
  title: { en: 'Changelog', zh: '更新日志' },
  lede: {
    en: 'Release notes for `wechat-mcp-server`. Dates are the PyPI upload dates in UTC.',
    zh: '`wechat-mcp-server` 各版本的发布说明。日期为上传到 PyPI 的日期（UTC）。',
  },
  latest: { en: 'Latest', zh: '最新' },
  install: { en: 'Install this version', zh: '安装这个版本' },
  githubRelease: { en: 'GitHub release', zh: 'GitHub 发布页' },
} satisfies Record<string, L10n>

export const releases: Release[] = [
  {
    version: '0.3.1',
    date: '2026-12-13',
    title: {
      en: 'Quote replies, contact and group remarks, internal pane resizing',
      zh: '引用回复、联系人与群聊备注、内部分栏任意缩放',
    },
    summary: {
      en: 'Expands the server to seven tools with native quote replies and 1-on-1 or group remark editing, adapts every workflow to arbitrary internal pane splitter positions, speeds up backward scrolling with pixel-unit wheel events and strip OCR, and trims PyObjC down to four frameworks.',
      zh: '新增原生引用回复以及单聊、群聊备注编辑，工具扩展到七个；所有工作流适配主窗口内部分栏的任意拖拽比例；历史翻页改用像素级滚轮与增量条带 OCR；PyObjC 依赖精简为四个框架。',
    },
    install: 'pip install -U wechat-mcp-server',
    groups: [
      {
        heading: { en: 'Tools and quote reply', zh: '工具与引用回复' },
        items: [
          {
            en: '`reply_to_messages_by_chat` adds `quote_message`, `quote_sender` and `quote_occurrence`: finds the target bubble in history, attaches it through WeChat’s right-click `Quote` menu, verifies the 2D `QuoteChip` in the composer (catching recalled-message toasts as `quoted_content_unavailable`), and sends.',
            zh: '`reply_to_messages_by_chat` 新增 `quote_message`、`quote_sender` 和 `quote_occurrence`：在历史里定位目标气泡，通过右键「引用」菜单挂载引用，做输入框二维 `QuoteChip` 校验（遇到已撤回提示时返回 `quoted_content_unavailable`），再发出回复。',
          },
          {
            en: 'New `edit_contact_info(chat_name, remark=None, description=None)`: edits or clears (`""`) a 1-on-1 contact’s local remark and description, and returns the updated `chat_name`.',
            zh: '新增 `edit_contact_info(chat_name, remark=None, description=None)`：修改或清空（`""`）单聊联系人的本地备注与描述，并返回更新后的 `chat_name`。',
          },
          {
            en: 'New `edit_group_chat_info(chat_name, group_remark=None, my_alias_in_group=None)`: edits or clears your private local group remark and your own alias inside the group, with section exclusion and modal-abort guards so the public `Group Name` and `Group Notice` are never touched.',
            zh: '新增 `edit_group_chat_info(chat_name, group_remark=None, my_alias_in_group=None)`：修改或清空仅自己可见的群聊本地备注与你在本群的昵称，带区域排除和弹窗中止保护，绝不改动公开的「群聊名称」与「群公告」。',
          },
        ],
      },
      {
        heading: { en: 'Layout and internal panes', zh: '布局与内部分栏缩放' },
        items: [
          {
            en: 'Dividers and target geometry adapt across arbitrary `sidebar_list`, `message_area` and `composer_area` splitter combinations — from `76pt` avatar-only and `123pt` elided narrow sidebars up to wide sidebars, `97pt` short message viewports, and tall composers across `500×444` to `1080×1879` portrait and `1920×1200` windows.',
            zh: '分隔线检测与点击几何适配 `sidebar_list`、`message_area`、`composer_area` 的任意拖拽组合——覆盖 `76pt` 纯头像折叠侧栏、`123pt` 省略号窄侧栏到宽侧栏、`97pt` 矮消息区与高输入框，以及 `500×444` 到 `1080×1879` 竖屏、`1920×1200` 窗口。',
          },
          {
            en: 'Composer state checks ignore macOS’s inline input-source capsule and WeChat 4.2.1’s dim voice-input hover placeholder while still catching single-character drafts, and wide-sidebar `Chat Info` drawers close via `Escape` without misclicking the session list.',
            zh: '输入框状态检测忽略 macOS 内联输入法指示胶囊与微信 4.2.1 空框悬停语音提示，同时保留单字符草稿检出；宽侧栏下的「聊天信息」内嵌抽屉改走 `Escape` 收起，不误点左侧会话列表。',
          },
        ],
      },
      {
        heading: { en: 'Scrolling, OCR and packaging', zh: '滚动、OCR 与打包' },
        items: [
          {
            en: 'History pagination uses pixel-unit wheel events (`kCGScrollEventUnitPixel`), runs OCR only on newly revealed top strips, and verifies that the viewport returns to the bottom of the chat afterwards.',
            zh: '历史翻页改用像素单位滚轮事件（`kCGScrollEventUnitPixel`），只对顶部新露出的条带做增量 OCR，并在读取结束后校验视口已回到会话底部。',
          },
          {
            en: 'Targeted `en-US` Vision refinement runs on URL spans to keep case-sensitive links (such as `docs.qq.com/doc/...`) intact, and soft-wrapped URLs inside a bubble are unwrapped automatically.',
            zh: '对链接区域做定向 `en-US` Vision 校正，保留 `docs.qq.com/doc/...` 等区分大小写的链接字符，并自动拼合气泡内软折行的长链接。',
          },
          {
            en: 'Replaces the umbrella `pyobjc` meta-package with only `Cocoa`, `Quartz`, `Vision` and `ApplicationServices` for much smaller `uvx` installs, and caches the main-window capture and layout within each tool turn.',
            zh: '用 `Cocoa`、`Quartz`、`Vision`、`ApplicationServices` 四个框架替代全量 `pyobjc` 元包，大幅缩小 `uvx` 首次安装体积，并在单次工具调用内复用主窗口截图与布局结果。',
          },
        ],
      },
    ],
  },
  {
    version: '0.3.0',
    date: '2026-12-12',
    title: { en: 'Apple Vision engine for WeChat 4.x', zh: '面向微信 4.x 的 Apple Vision 引擎' },
    summary: {
      en: 'WeChat 4.x hides the internal widget tree that 0.2.0 walked. This release replaces AX-tree traversal with window capture, Apple Vision OCR and 2D layout detection, supports all four UI presets, moves to the `mcp` 2.3 SDK with a reworked tool surface, and ships a plugin and skill for three coding agents.',
      zh: '微信 4.x 隐藏了 0.2.0 所依赖的内部控件树。这一版用窗口截图、Apple Vision OCR 和二维布局检测取代了 AX 树遍历，支持全部四种界面组合，升级到 `mcp` 2.3 SDK 并重做了工具接口，同时为三种 coding agent 提供 Plugin 和 skill。',
    },
    install: 'pip install wechat-mcp-server==0.3.0',
    groups: [
      {
        heading: { en: 'Vision engine', zh: 'Vision 引擎' },
        items: [
          {
            en: 'New `wechat_vision.py`: single-window `CGWindowListCreateImage` capture that handles negative multi-monitor coordinates, tiling window managers (AeroSpace, yabai) and window sizes down to `500×444`, where WeChat collapses the sidebar to avatars.',
            zh: '新增 `wechat_vision.py`：用 `CGWindowListCreateImage` 做单窗口截图，支持多显示器负坐标、平铺窗口管理器（AeroSpace、yabai），以及一直缩到 `500×444`、侧栏只剩头像的窗口尺寸。',
          },
          {
            en: 'Dual-pass Apple `Vision` OCR: an Accurate `VNRecognizeTextRequest` for `zh-Hans`, `zh-Hant` and `en-US`, plus an `en-US` pass that refines Latin text.',
            zh: '两遍 Apple `Vision` OCR：一个 Accurate 级别的 `VNRecognizeTextRequest` 识别 `zh-Hans`、`zh-Hant`、`en-US`，再加一遍只用 `en-US` 的请求校正拉丁字符。',
          },
          {
            en: 'Dynamic detection of the three-pane dividers and 2D segmentation of bubbles and cards. Bare timestamps and group sender headers are excluded.',
            zh: '动态检测三栏分隔线，对气泡和卡片做二维分割。单独的时间戳和群聊发送者名字被排除在外。',
          },
          {
            en: 'Scroll polarity and gain are calibrated automatically with a 16-band row-profile Pearson cross-correlation, which works with Natural Scrolling, Mos and LinearMouse.',
            zh: '用 16 段行剖面的 Pearson 互相关自动校准滚动方向和增益，兼容系统自然滚动、Mos 和 LinearMouse。',
          },
          {
            en: 'Scrolled history frames are merged with a semi-global suffix-to-prefix alignment.',
            zh: '向上滚动得到的各屏历史，用半全局的后缀对前缀比对合并。',
          },
        ],
      },
      {
        heading: { en: 'UI presets', zh: '界面组合' },
        items: [
          {
            en: 'English and Simplified Chinese interfaces, each in Dark Mode and Light Mode: all four combinations, including mixed Chinese and English names and messages.',
            zh: 'English 和简体中文界面，各自的深色模式与浅色模式，四种组合全部支持，包括中英文混排的名称和消息。',
          },
        ],
      },
      {
        heading: { en: 'MCP tools', zh: 'MCP 工具' },
        items: [
          {
            en: 'Requires `mcp[cli] >= 2.3.0`. The server is now an `MCPServer` with `ToolAnnotations`, server-level workflow `instructions`, and a lock that serializes GUI access across worker threads.',
            zh: '依赖升级为 `mcp[cli] >= 2.3.0`。服务器改用 `MCPServer`，带 `ToolAnnotations` 和服务器级的工作流 `instructions`，并用一把锁串行化各工作线程对界面的操作。',
          },
          {
            en: 'New `list_recent_chats()`: a read-only single-frame snapshot that returns `current_chat`, `sidebar_collapsed` and the visible `recent_chats`.',
            zh: '新增 `list_recent_chats()`：只读的单帧快照，返回 `current_chat`、`sidebar_collapsed` 和当前可见的 `recent_chats`。',
          },
          {
            en: '`fetch_messages_by_chat(chat_name=None, limit=50, offset=0)`: backward pagination with `has_more` and `next_offset`. While no new message arrives, each page picks up where the previous one ended, so messages already in the model’s context are not fetched again.',
            zh: '`fetch_messages_by_chat(chat_name=None, limit=50, offset=0)`：向前翻页，返回 `has_more` 和 `next_offset`。期间没有新消息时，每一页都接在上一页之前，已经在模型上下文里的消息不会再取一遍。',
          },
          {
            en: '`reply_to_messages_by_chat(chat_name, reply_message)` accepts a `str`, or a `list[str]` of bubbles sent in order, and restores the clipboard after pasting.',
            zh: '`reply_to_messages_by_chat(chat_name, reply_message)` 接受 `str`，或按顺序发送的多气泡 `list[str]`，粘贴后恢复剪贴板。',
          },
          {
            en: '`publish_moment(content="", media_paths=None, publish=True)`: text only, 1 to 9 ordered local images, or one video through the native `NSOpenPanel`, with `publish=False` to stage a draft.',
            zh: '`publish_moment(content="", media_paths=None, publish=True)`：纯文字、1 到 9 张保序的本地图片，或 1 个视频（通过系统原生的 `NSOpenPanel` 选取），`publish=False` 时只准备草稿。',
          },
          {
            en: '`add_contact_by_wechat_id(...)`: `privacy` is typed as `"all" | "chats_only"`, and failures return structured codes such as `already_contact` and `user_not_found`.',
            zh: '`add_contact_by_wechat_id(...)`：`privacy` 的类型定为 `"all" | "chats_only"`，失败时返回 `already_contact`、`user_not_found` 等结构化错误码。',
          },
        ],
      },
      {
        heading: { en: 'Plugin and skill', zh: 'Plugin 与 skill' },
        items: [
          {
            en: '`plugins/wechat-mcp/` bundles the `uvx` MCP server config with `skills/wechat/SKILL.md` for Claude Code, Codex and Antigravity (`agy`).',
            zh: '`plugins/wechat-mcp/` 把 `uvx` 的 MCP 服务器配置和 `skills/wechat/SKILL.md` 打包在一起，适用于 Claude Code、Codex 和 Antigravity（`agy`）。',
          },
          {
            en: 'Setup commands for each agent (one plugin command for Claude Code; register the server, then install the skill for Codex and Antigravity), and a prompt you can paste so the agent sets itself up.',
            zh: '每种 agent 都有对应的安装命令（Claude Code 用一条 Plugin 命令；Codex 和 Antigravity 分注册服务器、安装 skill 两步），另有一段可以直接粘贴的提示词，让 agent 自己完成配置。',
          },
        ],
      },
      {
        heading: { en: 'Upgrading from 0.2.0', zh: '从 0.2.0 升级' },
        items: [
          {
            en: '`fetch_messages_by_chat`: `last_n` is replaced by `limit` and `offset`, and the result is a dict instead of a list.',
            zh: '`fetch_messages_by_chat`：`last_n` 换成了 `limit` 和 `offset`，返回值从 list 变为 dict。',
          },
          {
            en: '`publish_moment_without_media` is replaced by `publish_moment`.',
            zh: '`publish_moment_without_media` 被 `publish_moment` 取代。',
          },
          {
            en: 'Every tool result now carries `ok`, plus `error_code` on failure. `reply_to_messages_by_chat` returns `sent_count` and `sent_messages` and no longer echoes `reply_message`.',
            zh: '所有工具的返回值现在都带 `ok`，失败时另带 `error_code`。`reply_to_messages_by_chat` 改为返回 `sent_count` 和 `sent_messages`，不再回传 `reply_message`。',
          },
          {
            en: '`add_contact_by_wechat_id` no longer takes `tags`, and `privacy` accepts only `"all"` or `"chats_only"`: `null`, `"chats-only"` and `"chats only"`, which 0.2.0 tolerated, are now rejected.',
            zh: '`add_contact_by_wechat_id` 不再接受 `tags` 参数；`privacy` 只接受 `"all"` 或 `"chats_only"`，0.2.0 能接受的 `null`、`"chats-only"`、`"chats only"` 现在会被拒绝。',
          },
          {
            en: 'WeChat 3.x compatibility code is removed, along with the Claude Code sub-agents under `.claude/agents/`.',
            zh: '移除了微信 3.x 的兼容代码，以及 `.claude/agents/` 下的 Claude Code 子 agent。',
          },
          {
            en: 'Grant Screen & System Audio Recording as well as Accessibility. Capture and OCR depend on it.',
            zh: '除辅助功能外，还需要授予「录屏与系统录音」权限，截图和 OCR 依赖它。',
          },
        ],
      },
    ],
  },
  {
    version: '0.2.0',
    date: '2026-03-09',
    title: { en: 'Contacts, Moments and a packaging fix', zh: '加好友、朋友圈，以及打包修复' },
    summary: {
      en: 'Adds two tools and fixes the wheel, so the `wechat-mcp` command that pip installs actually starts.',
      zh: '新增两个工具，并修复 wheel 打包问题，pip 安装后的 `wechat-mcp` 命令可以正常启动。',
    },
    install: 'pip install wechat-mcp-server==0.2.0',
    groups: [
      {
        heading: { en: 'Added', zh: '新增' },
        items: [
          {
            en: '`add_contact_by_wechat_id`: searches a WeChat ID, opens the add-contact flow and sends a friend request with optional remark, tags and privacy settings.',
            zh: '`add_contact_by_wechat_id`：按微信号搜索，打开加好友流程并发送好友申请，可带备注、标签和隐私设置。',
          },
          {
            en: '`publish_moment_without_media`: text-only Moments posts, with `publish=False` to stop at a draft.',
            zh: '`publish_moment_without_media`：发布纯文字朋友圈，`publish=False` 时只生成草稿。',
          },
        ],
      },
      {
        heading: { en: 'Fixed', zh: '修复' },
        items: [
          {
            en: 'The published wheel now contains the importable `wechat_mcp` package. Before this, `pip install wechat-mcp-server` produced a `wechat-mcp` command that failed with `ModuleNotFoundError` (#9).',
            zh: '发布的 wheel 现在包含可导入的 `wechat_mcp` 包。此前 `pip install wechat-mcp-server` 装出来的 `wechat-mcp` 命令会报 `ModuleNotFoundError`（#9）。',
          },
          {
            en: 'More reliable search clearing, chat selection and Moments composer timing.',
            zh: '搜索框清理、会话选择和朋友圈编辑框的时序更稳定。',
          },
        ],
      },
      {
        heading: { en: 'Docs and tests', zh: '文档与测试' },
        items: [
          {
            en: 'Setup instructions for Claude Desktop, Codex and local `uv` development.',
            zh: '补充了 Claude Desktop、Codex 和本地 `uv` 开发的配置说明。',
          },
          { en: 'Smoke scripts split per tool.', zh: 'smoke 脚本按工具拆分。' },
        ],
      },
      {
        heading: { en: 'Note', zh: '说明' },
        items: [
          {
            en: 'Still built on the Accessibility tree, which WeChat 4.x hides. On WeChat 4.x use 0.3.1.',
            zh: '仍然基于无障碍控件树，而微信 4.x 把它隐藏了。微信 4.x 请使用 0.3.1。',
          },
        ],
      },
    ],
  },
  {
    version: '0.1.0',
    date: '2025-12-07',
    title: { en: 'Initial public release', zh: '首次公开发布' },
    summary: {
      en: 'First release on PyPI: an MCP server that reads and replies to WeChat messages on macOS through the Accessibility API, with screenshots used to tell senders apart.',
      zh: '第一个发布到 PyPI 的版本：在 macOS 上通过辅助功能 API 读取和回复微信消息的 MCP 服务器，并用截图区分发送方。',
    },
    groups: [
      {
        heading: { en: 'Tools', zh: '工具' },
        items: [
          {
            en: '`fetch_messages_by_chat(chat_name, last_n=50)`: opens a chat from the session list or global search, scrolls back through history and returns the last `last_n` messages.',
            zh: '`fetch_messages_by_chat(chat_name, last_n=50)`：从会话列表或全局搜索打开会话，向上滚动历史，返回最后 `last_n` 条消息。',
          },
          {
            en: '`reply_to_messages_by_chat(chat_name, reply_message=None)`: opens the chat and sends with a synthetic Return key press. With no message it only opens the chat.',
            zh: '`reply_to_messages_by_chat(chat_name, reply_message=None)`：打开会话并用合成的回车键发送。不传消息时只打开会话。',
          },
          {
            en: 'Exact-name matching in Contacts, then Group Chats. On a miss it returns up to 15 candidates per category instead of picking the top search result.',
            zh: '先在「联系人」、再在「群聊」里做名称精确匹配。没有匹配时每类最多返回 15 个候选，而不是直接选第一条搜索结果。',
          },
          {
            en: 'Sender classification as `ME`, `OTHER` or `UNKNOWN` from bubble colors in a screenshot.',
            zh: '根据截图中气泡的颜色，把发送方判定为 `ME`、`OTHER` 或 `UNKNOWN`。',
          },
        ],
      },
      {
        heading: { en: 'Server', zh: '服务器' },
        items: [
          {
            en: '`stdio`, `streamable-http` and `sse` transports, and `--mcp-debug` for protocol logging.',
            zh: '支持 `stdio`、`streamable-http` 和 `sse` 三种传输，`--mcp-debug` 可输出协议级日志。',
          },
          {
            en: 'Logs go to stderr and to `logs/wechat_mcp.log`. Set `WECHAT_MCP_LOG_DIR` to move the file.',
            zh: '日志同时写到 stderr 和 `logs/wechat_mcp.log`，可用 `WECHAT_MCP_LOG_DIR` 修改日志目录。',
          },
        ],
      },
      {
        heading: { en: 'Known limitations', zh: '已知限制' },
        items: [
          {
            en: 'The 0.1.0 wheel on PyPI contains no `wechat_mcp` package, so the installed `wechat-mcp` command fails with `ModuleNotFoundError`. Fixed in 0.2.0 (#9).',
            zh: 'PyPI 上 0.1.0 的 wheel 里没有 `wechat_mcp` 包，装出来的 `wechat-mcp` 命令会报 `ModuleNotFoundError`。0.2.0 已修复（#9）。',
          },
          {
            en: 'Sender classification relies on color heuristics and can misclassify under unusual themes or display conditions.',
            zh: '发送方识别依赖颜色启发式，在特殊主题或显示条件下可能误判。',
          },
          {
            en: 'Aimed at English or Latin chat names.',
            zh: '主要面向英文或拉丁字符的会话名。',
          },
        ],
      },
    ],
  },
]
