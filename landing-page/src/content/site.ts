import type { L10n } from '../prefs'

export const VERSION = '2026.12.28.1'

export const links = {
  github: 'https://github.com/BiboyQG/WeChat-MCP',
  pypi: 'https://pypi.org/project/wechat-mcp-server/',
  guide: 'https://github.com/BiboyQG/WeChat-MCP/blob/master/docs/detailed-guide.md',
  issues: 'https://github.com/BiboyQG/WeChat-MCP/issues',
}

export const nav = {
  overview: { en: 'Overview', zh: '概览' },
  tools: { en: 'Tools', zh: '工具' },
  changelog: { en: 'Changelog', zh: '更新日志' },
  views: { en: 'Views', zh: '页面' },
  // Names the language toggle. Like the label on the button, it is written in the language
  // the button switches to, for the reader who cannot read the current one.
  toOtherLanguage: { en: '切换到中文', zh: 'Switch to English' },
  toLight: { en: 'Switch to light theme', zh: '切换到浅色主题' },
  toDark: { en: 'Switch to dark theme', zh: '切换到深色主题' },
  guide: { en: 'Detailed guide', zh: '详细文档' },
  issues: { en: 'Issues', zh: '问题反馈' },
  project: { en: 'Project links', zh: '项目链接' },
  footer: {
    en: 'WeChat MCP is an independent open-source project released under the MIT License. It is not affiliated with Tencent.',
    zh: 'WeChat MCP 是独立的开源项目，以 MIT 许可证发布，与腾讯没有关联。',
  },
} satisfies Record<string, L10n>

export const pageTitle: L10n = {
  en: 'WeChat MCP: MCP server for WeChat 4.x on macOS',
  zh: 'WeChat MCP：面向微信 Mac 版 4.x 的 MCP 服务器',
}

export const hero = {
  release: { en: 'Release notes', zh: '发布说明' },
  // Two sentences, each set as its own block so neither wraps into the other.
  problem: {
    en: 'WeChat 4.x for Mac hides its accessibility tree.',
    zh: '微信 Mac 版 4.x 隐藏了无障碍控件树，',
  },
  answer: {
    en: 'WeChat MCP reads the window instead.',
    zh: 'WeChat MCP 改为直接读窗口画面。',
  },
  summary: {
    en: 'Earlier releases walked WeChat’s `AXUIElement` hierarchy and broke when 4.x stopped exposing it. WeChat MCP captures WeChat’s windows in the background by `CGWindowID`, reads them with Apple `Vision` OCR, locates panes, bubbles and media cards from the pixels, and dispatches window-routed `CGEvent` clicks, scrolls and Unicode typing without moving your mouse cursor.',
    zh: '此前的版本靠遍历微信的 `AXUIElement` 控件层级工作，4.x 不再暴露这棵树之后就失效了。WeChat MCP 在后台按 `CGWindowID` 截取微信窗口，用 Apple `Vision` 做 OCR，从像素里定位分栏、气泡和媒体卡片，再通过窗口定向的 `CGEvent` 完成点击、滚动与文字直输，不挪动你的物理鼠标。',
  },
  scope: {
    en: 'Its 15 tools cover text, voice transcription, images and files in both directions (including inside forwarded bundles), rich link URL and article reading, unread triage, local history search and category/date-range history filtering, contact and group info, forwarding with a dry run first, friend requests, and Moments reading, liking, commenting and publishing. The server runs locally on your Mac.',
    zh: '15 个工具覆盖文字、语音转文字、图片和文件的收发（含合并转发内部附件）、图文链接 URL 与正文读取、未读分拣、本地聊天记录搜索与分类/日期区间筛选、联系人与群聊资料、先预检再发出的转发、加好友，以及朋友圈时间线与好友相册浏览、点赞、评论与发表。服务器只在你的 Mac 本地运行。',
  },
} satisfies Record<string, L10n>

export const specs: { term: L10n; value: L10n; detail?: L10n }[] = [
  {
    term: { en: 'Platform', zh: '平台' },
    value: { en: 'macOS only', zh: '仅 macOS' },
    detail: { en: 'Apple Vision, Quartz, Accessibility', zh: 'Apple Vision、Quartz、辅助功能' },
  },
  {
    term: { en: 'WeChat', zh: '微信' },
    value: { en: 'WeChat for Mac 4.2+', zh: '微信 Mac 版 4.2+' },
  },
  {
    term: { en: 'Runtime', zh: '运行环境' },
    value: { en: 'Python 3.12+ / `uvx`', zh: 'Python 3.12+ / `uvx`' },
  },
  {
    term: { en: 'WeChat UI', zh: '微信界面' },
    value: { en: 'English & 简体中文', zh: 'English 与简体中文' },
    detail: { en: '× Dark & Light Mode', zh: '× 深色与浅色模式' },
  },
  {
    term: { en: 'License', zh: '许可证' },
    value: { en: 'MIT', zh: 'MIT' },
  },
]

// Chat names, people and files in the walkthrough, one set per WeChat interface language.
// The window schematic and the call/response snippets are both built from these.
const sceneEn = {
  group: 'Design Team',
  finance: 'Finance',
  financePreview: 'Chen Yu: Invoices are due Thursday',
  muted: 'Ops Alerts',
  weekly: 'Product Weekly',
  peer: 'Chen Mo',
  member: 'Lin Wei',
  transcript: 'v3 is up. Page 6 still shows the Q2 numbers.',
  file: 'deck-v3.pdf',
  fileSize: '2.4 MB',
  ask: 'Can you fix it before Friday?',
  reply: 'Fixed, v4 attached.',
  fixed: 'deck-v4.pdf',
  fixedSize: '2.5 MB',
  note: 'Attach a message',
  send: 'Send',
  cancel: 'Cancel',
}

const sceneZh: typeof sceneEn = {
  group: '设计评审群',
  finance: '财务对接',
  financePreview: '陈宇: 发票周四前交齐',
  muted: '运维告警',
  weekly: '产品周会',
  peer: '陈默',
  member: '林薇',
  transcript: 'v3 发群里了，第 6 页还是 Q2 的数字',
  file: '评审稿-v3.pdf',
  fileSize: '2.4 MB',
  ask: '周五前能改好吗？',
  reply: '改好了，v4 在下面',
  fixed: '评审稿-v4.pdf',
  fixedSize: '2.5 MB',
  note: '给朋友留言',
  send: '发送',
  cancel: '取消',
}

const perScene = (make: (s: typeof sceneEn) => string): L10n => ({ en: make(sceneEn), zh: make(sceneZh) })

// Tool names, arguments and result keys follow src/wechat_mcp/mcp_server.py at v0.4.0.
// Each result is cut down to the keys its step is about.
export const walkthrough = {
  title: { en: 'One task, five calls', zh: '一个任务，五次调用' },
  lede: {
    en: 'A teammate leaves a voice note, a PDF and a question in a group chat. These are the five calls an agent makes to handle it, with what each one touches in the WeChat window and what it returns. Pick a step, or click a number in the window, and the view stays on it.',
    zh: '同事在群里留了一条语音、一个 PDF 和一句提问。下面是 Agent 处理这件事的五次调用：每一次动了微信窗口里的哪一块，返回了什么。选一个步骤，或者直接点窗口里的编号，画面就停在那一步。',
  },
  allTools: { en: 'See all 15 tools', zh: '查看全部 15 个工具' },
  stepGroup: { en: 'Step', zh: '步骤' },
  call: { en: 'Call', zh: '调用' },
  returns: { en: 'Returns (abridged)', zh: '返回（节选）' },
  scene: { en: sceneEn, zh: sceneZh },
  steps: [
    {
      tool: 'list_recent_chats',
      title: { en: 'Triage unread chats', zh: '查看未读会话' },
      body: {
        en: `The chat header and the sidebar are read from a screenshot; nothing is clicked. When the call returns, ${sceneEn.finance} still shows its red \`3\` and the muted ${sceneEn.muted} still shows its dot.`,
        zh: `聊天标题和侧栏都从截图里读，不点任何会话。调用返回后，${sceneZh.finance}的红色 \`3\` 和免打扰的${sceneZh.muted}上的红点都还在。`,
      },
      call: perScene(() => 'list_recent_chats(unread_only=True)'),
      returns: perScene(
        s => `{
  "ok": true,
  "current_chat": "${s.group}",
  "recent_chats": [
    {
      "chat_name": "${s.finance}",
      "preview": "${s.financePreview}",
      "unread": true, "unread_badge": "number", "unread_count": 3
    },
    { "chat_name": "${s.muted}", "unread": true, "unread_badge": "dot" }
  ]
}`,
      ),
    },
    {
      tool: 'fetch_messages_by_chat',
      title: { en: 'Read the chat', zh: '读取会话消息' },
      body: {
        en: 'WeChat’s own `Audio to Text` transcribes the `12"` voice note, and no audio is played. In a group, each incoming bubble carries the name shown above it as `sender_name`.',
        zh: '`12"` 的语音条由微信自带的「语音转文字」转写，不播放声音。群聊里对方的每个气泡都带着它上方显示的昵称，即 `sender_name`。',
      },
      call: perScene(s => `fetch_messages_by_chat("${s.group}", limit=3)`),
      returns: perScene(
        s => `{
  "ok": true,
  "messages": [
    {
      "sender": "OTHER", "sender_name": "${s.member}",
      "text": "${s.transcript}",
      "is_voice": true, "voice_transcribed": true, "voice_duration_sec": 12
    },
    {
      "sender": "OTHER", "sender_name": "${s.member}",
      "text": "${s.file}\\n${s.fileSize}"
    },
    {
      "sender": "OTHER", "sender_name": "${s.member}",
      "text": "${s.ask}"
    }
  ]
}`,
      ),
    },
    {
      tool: 'download_chat_media',
      title: { en: 'Save the PDF', zh: '把 PDF 存到本地' },
      body: {
        en: 'The original file is copied out of WeChat into `~/Library/Caches/wechat_mcp/downloads`, and a file already there under the same name is not overwritten. A multimodal model or a local tool can then open the PDF from `saved_path`.',
        zh: '把原文件从微信里取出，存进 `~/Library/Caches/wechat_mcp/downloads`；目录里已有同名文件时不覆盖。之后多模态模型或本地工具可以直接从 `saved_path` 打开这个 PDF。',
      },
      call: perScene(s => `download_chat_media("${s.group}", query=".pdf", media_type="file")`),
      returns: perScene(
        s => `{
  "ok": true,
  "saved_path": "/Users/me/Library/Caches/wechat_mcp/downloads/${s.file}",
  "filename": "${s.file}",
  "media_type": "file",
  "mime_type": "application/pdf",
  "size_bytes": 2516582,
  "sender": "OTHER",
  "sender_name": "${s.member}"
}`,
      ),
    },
    {
      tool: 'reply_to_messages_by_chat',
      title: { en: 'Reply with a quote and a file', zh: '引用回复，附上文件' },
      body: {
        en: '`quote_message` finds the bubble to quote by its text. The quoted reply is sent first; the file is then pasted in under its own filename, and the clipboard gets its previous contents back.',
        zh: '`quote_message` 按文字找到要引用的那个气泡。先发出带引用的回复，再把文件粘贴进输入框发送，文件名保持不变；之后剪贴板恢复成原来的内容。',
      },
      call: perScene(
        s => `reply_to_messages_by_chat(
    "${s.group}",
    "${s.reply}",
    quote_message="${s.ask}",
    file_paths=["/Users/me/Work/${s.fixed}"],
)`,
      ),
      returns: perScene(
        s => `{
  "ok": true,
  "sent": true,
  "sent_count": 2,
  "sent_messages": ["${s.reply}"],
  "quoted": {
    "sender": "OTHER",
    "sender_name": "${s.member}",
    "text": "${s.ask}"
  },
  "sent_files": ["/Users/me/Work/${s.fixed}"]
}`,
      ),
    },
    {
      tool: 'forward_message_by_chat',
      title: { en: 'Dry-run a forward', zh: '转发前先预检' },
      body: {
        en: '`confirm_forward` defaults to `False`: the server opens WeChat’s forward picker, selects both recipients, checks them against the request and clicks `Cancel`. Nothing is sent until the same call is made again with `confirm_forward=True`.',
        zh: '`confirm_forward` 默认是 `False`：服务器打开微信的转发窗口，勾选两个接收方并逐一核对，然后点「取消」。用 `confirm_forward=True` 再调用一次，才真正发出。',
      },
      call: perScene(
        s => `forward_message_by_chat(
    to_chat_name=["${s.weekly}", "${s.peer}"],
    from_chat_name="${s.group}",
    query="${s.fixed}",
)`,
      ),
      returns: perScene(
        s => `{
  "ok": true,
  "status": "dry_run",
  "forwarded": false,
  "dry_run": true,
  "requires_confirmation": true,
  "to_chat_names": ["${s.weekly}", "${s.peer}"],
  "recipient_count": 2,
  "matched_message": {
    "sender": "ME",
    "message_type": "file",
    "filename": "${s.fixed}"
  }
}`,
      ),
    },
  ],
}

export const requirements = {
  title: { en: 'Requirements', zh: '运行要求' },
  lede: {
    en: 'Two macOS permissions for the app that launches the server, and WeChat running and logged in with its main window on screen.',
    zh: '给启动服务器的应用授予两项 macOS 权限；微信保持运行并已登录，主窗口在屏幕上可见。',
  },
  permissions: {
    title: { en: 'macOS permissions', zh: 'macOS 权限' },
    intro: {
      en: 'Grant both to your terminal or MCP host app (Terminal, iTerm2, Ghostty, Claude) under System Settings → Privacy & Security.',
      zh: '两项都要授予运行服务器的终端或 MCP 宿主应用（Terminal、iTerm2、Ghostty、Claude），位置在「系统设置 → 隐私与安全性」。',
    },
    items: [
      {
        name: { en: 'Accessibility', zh: '辅助功能' },
        body: {
          en: 'Posts the synthetic clicks, scrolls and key presses, and brings the WeChat window to the front.',
          zh: '用于发送合成的点击、滚轮和按键事件，以及把微信窗口切到前台。',
        },
      },
      {
        name: { en: 'Screen & System Audio Recording', zh: '录屏与系统录音' },
        body: {
          en: 'Captures WeChat’s own windows, one window at a time. Nothing else on screen is captured, and no audio is recorded.',
          zh: '逐个截取微信自己的窗口画面。屏幕上的其他内容不截，也不录音。',
        },
      },
    ],
    outro: {
      en: 'Restart the terminal or host app after changing either one.',
      zh: '改完任意一项后，重启终端或宿主应用。',
    },
    // Links to the Permissions section of the detailed guide, which has the command.
    check: { en: 'Check both from the shell', zh: '用一条命令检查这两项权限' },
  },
  setups: {
    title: { en: 'Supported setups', zh: '支持的环境' },
    items: [
      {
        en: 'Any window size down to `484×444` (where the sidebar shows only avatars), any divider ratio between the chat list, messages and input box, and 4-pane right-hand docked browser / Moments split-view',
        zh: '任意窗口尺寸（最小到侧栏只剩头像的 `484×444`）、会话列表/消息区/输入框之间任意分栏比例，以及右侧停靠内置浏览器或相册的 4 栏分屏模式',
      },
      {
        en: 'Secondary displays, including negative screen coordinates',
        zh: '副屏，包括屏幕坐标为负的情况',
      },
      {
        en: 'Tiling window managers such as AeroSpace and yabai',
        zh: 'AeroSpace、yabai 等平铺窗口管理器',
      },
      { en: 'Natural Scrolling, Mos and LinearMouse', zh: '系统自然滚动、Mos、LinearMouse' },
    ],
  },
}

export const faq = {
  title: { en: 'Questions', zh: '常见问题' },
  items: [
    {
      q: {
        en: 'Why OCR when macOS has an Accessibility API?',
        zh: 'macOS 有辅助功能 API，为什么还要用 OCR？',
      },
      a: {
        en: 'WeChat 4.x hides its internal widget tree from `AXUIElement` queries, so the session list, message list and input field can no longer be found that way. Releases up to 0.2.0 depended on that tree and stopped working. 0.3+ still uses Accessibility for what the OS itself provides (activating the window, reading `AXWindow` and `AXMenuBar` attributes) and takes everything inside WeChat’s windows from pixels.',
        zh: '微信 4.x 把内部控件树对 `AXUIElement` 查询隐藏了，会话列表、消息列表和输入框都没法再通过它找到。0.2.0 及更早的版本依赖这棵树，所以失效了。0.3 起仍然用辅助功能做系统层面的事（激活窗口、读取 `AXWindow` 和 `AXMenuBar` 属性），微信窗口里面的内容全部从像素里得到。',
      },
    },
    {
      q: {
        en: 'How does a screenshot become messages?',
        zh: '一张截图是怎么变成消息的？',
      },
      a: {
        en: 'In four stages, all on your Mac. `CGWindowListCreateImage` captures only the WeChat window, by `CGWindowID`, at native Retina resolution. A layout pass finds the pane dividers and segments bubbles, voice bars, photos and cards in the message area; green fill, avatar side and horizontal margins decide whether a bubble is `ME`, `OTHER` or `UNKNOWN`. OCR runs in two passes: an Accurate `VNRecognizeTextRequest` reads `zh-Hans`, `zh-Hant` and `en-US` together, then an `en-US` pass refines Latin tokens and URLs, so case-sensitive document links stay intact and a URL that soft-wraps inside a bubble comes back as one line. Before paging back through history, a 16-band row profile of the message area is compared before and after a probe scroll with Pearson cross-correlation to calibrate scroll direction and pixel gain, and the chat is scrolled back to the bottom once reading finishes. The server works from the same pixels you see; it does not open WeChat’s database or inspect its network traffic.',
        zh: '分四步，全部在本机完成。`CGWindowListCreateImage` 按 `CGWindowID` 只截微信这一个窗口，取原生 Retina 分辨率。布局检测先找出各栏的分隔线，再在消息区里分割气泡、语音条、图片和卡片；每个气泡按绿色填充、头像在哪一侧、左右边距判定为 `ME`、`OTHER` 或 `UNKNOWN`。OCR 跑两遍：一个 Accurate 级别的 `VNRecognizeTextRequest` 同时识别 `zh-Hans`、`zh-Hant`、`en-US`，再用一遍 `en-US` 校正拉丁字符和链接，区分大小写的文档链接不会走样，气泡里自动折行的长链接也会拼回一行。向上翻历史之前，服务器对消息区做 16 段行亮度剖面，用 Pearson 互相关比对一次试探滚动前后的画面，校准滚轮的方向和增益；读完后自动滚回会话底部。服务器用的就是你在窗口里看到的画面，不读微信的数据库，也不碰它的网络流量。',
      },
    },
    {
      q: { en: 'Does any chat content leave my Mac?', zh: '聊天内容会离开我的 Mac 吗？' },
      a: {
        en: 'Not through this server. It makes no outbound network requests; capture, OCR and input synthesis all happen locally, and Apple Vision runs on-device. What a tool returns goes to the MCP client that called it, and that client passes it to the model you use, where that provider’s data rules apply. With the HTTP or SSE transport the server binds `127.0.0.1` by default.',
        zh: '不会经由这个服务器离开。它不发起任何对外网络请求；截图、OCR 和输入合成都在本机完成，Apple Vision 也在本机运行。工具的返回值会交给调用它的 MCP 客户端，再由客户端发给你使用的模型，这一段适用该模型服务商的数据规则。使用 HTTP 或 SSE 传输时，服务器默认只绑定 `127.0.0.1`。',
      },
    },
    {
      q: {
        en: 'What happens to my mouse, keyboard and clipboard while a tool runs?',
        zh: '工具运行时，我的鼠标、键盘和剪贴板会怎样？',
      },
      a: {
        en: 'Clicks, scrolls and Unicode text typing are routed directly to WeChat’s background windows (`CGEventPostToPid` + `CGEventSetWindowLocation` + intent-driven per-window `SLPS` key focus), so WeChat stays behind your active app, your physical cursor does not move, and plain text never touches `NSPasteboard`. Only steps that macOS `WindowServer` restricts to the active app (`Cmd+F` `hidesOnDeactivate` global search popovers, macOS `NSOpenPanel` / `NSSavePanel` file sheets, and the browser `Copy Link` menu) wait for a brief typing pause, hand focus over for that step, and restore your previous frontmost app immediately afterwards. File attachments, image downloads and `Copy Link` snapshot and restore `NSPasteboard`. Within one server process, calls run one at a time behind a lock; do not let two separate server processes drive WeChat at the same time.',
        zh: '点击、滚轮和 Unicode 文字输入直接定向发往后台的微信窗口（`CGEventPostToPid` + `CGEventSetWindowLocation` + 按意图切换的单窗口 `SLPS` 键盘焦点），微信保持在后台，物理鼠标不会移动，纯文字也不经过 `NSPasteboard`。只有 macOS `WindowServer` 要求前台可见的操作（`Cmd+F` 全局搜索下拉框、系统 `NSOpenPanel` / `NSSavePanel` 文件面板以及内置浏览器「复制链接」菜单）会在检测到键盘停顿后短暂借用焦点，并在该步结束后立即切回你原本的前台应用。收发文件、复制图片与复制链接前都会快照并在结束后无损恢复剪贴板。同一服务器进程内由一把锁串行执行调用；不要让两个独立的服务器进程同时操作微信。',
      },
    },
    {
      q: {
        en: 'What can it read besides text, and what is out of reach?',
        zh: '除了文字还能读什么，哪些读不到？',
      },
      a: {
        en: '`fetch_messages_by_chat` has WeChat transcribe `1"` to `60"` voice bars with its own `Audio to Text` and returns the transcript, without playing audio. A forwarded `Chat History` or `Group Chat History` card is opened and its messages come back as `forwarded_messages`, with actionable sub-items sparsely tagged by `index` and `kind` (`"file" | "link" | "image" | "forwarded"`). Photos, screenshots and file cards — in a chat or inside a forwarded bundle (`depth <= 2`) — are saved to disk by `download_chat_media`, while rich `[Link]` share cards are opened in WeChat’s built-in browser by `read_chat_link` to return the exact `http(s)` URL and rendered article body. `read_moments` paginates the global Moments timeline or a 1-on-1 contact’s / your own Moments album with timestamps, media counts, privacy visibility notices, likes and comment threads. In a group, an `"OTHER"` bubble carries `sender_name` when WeChat shows member names above bubbles. Out of reach: a sticker or a photo with no text in the main chat may not appear in `messages`, and `download_chat_media` skips stickers, videos and voice bars. WeChat cannot forward a voice bar (`voice_not_forwardable`), clicking your own Moments comment triggers `Delete` rather than `Reply` (blocked by `cannot_reply_to_self_comment`), and the MCP tools cannot recall a message after it is sent.',
        zh: '`fetch_messages_by_chat` 让微信用自带的「语音转文字」转写 `1"` 到 `60"` 的语音条并返回文字，不播放声音。合并转发的「聊天记录」或「群聊的聊天记录」卡片会被打开，里面的消息放在 `forwarded_messages` 里返回，其中的文件、链接、图片和嵌套转发子项会稀疏标注 `index` 与 `kind`（`"file" | "link" | "image" | "forwarded"`）。主会话或合并转发（最多 2 层）里的照片、截图和文件卡片可由 `download_chat_media` 存到本地；图文 `[Link]` 分享卡片可由 `read_chat_link` 在微信内置浏览器中提取精确 `http(s)` URL 与渲染正文；`read_moments` 可分页读取朋友圈全局时间线及好友或本人的个人相册（含时间、图片数、可见范围提示、点赞与评论回复列表）。群聊里微信在气泡上方显示成员昵称时，对方的气泡带 `sender_name`。读不到的：主会话中没有文字的表情和纯图片可能不出现在 `messages` 里，`download_chat_media` 会跳过表情、视频和语音条。微信不支持转发语音条（`voice_not_forwardable`），在朋友圈点击自己的评论会触发删除而非回复（由 `cannot_reply_to_self_comment` 拦截），MCP 工具也无法撤回已发出的消息。',
      },
    },
    {
      q: {
        en: 'How does paging back avoid returning a message twice?',
        zh: '往前翻页为什么不会重复返回消息？',
      },
      a: {
        en: '`offset` counts back from the newest message, not down from the top. The server scrolls up, runs OCR on each newly revealed screen, streams `notifications/progress` updates (keeping idle-timeout clients alive across deep pages while cooperatively honoring cancellation or promoting long scans into SEP-2663 `io.modelcontextprotocol/tasks` handles on `2026-07-28`), and joins consecutive screens with a suffix-to-prefix sequence alignment so the overlap is kept once. It then skips `offset` messages from the bottom, returns the next `limit`, and adds `has_more` and `next_offset`. Pass `offset=next_offset` on the next call and you get only older messages, provided nothing new arrived in between: `offset` is counted from the newest message at the time of each call, so every new message that shows up in `messages`, received or sent by you, between two calls makes the next page repeat one message.',
        zh: '`offset` 从最新一条消息往回数，而不是从顶部数。服务器向上滚动，对每一屏新露出的画面做 OCR，实时推送 `notifications/progress` 进度通知（持续重置客户端空闲超时、支持协作取消与已提交分页前缀缓存，并在 `2026-07-28` 协议下支持自动升级为 SEP-2663 `io.modelcontextprotocol/tasks` 后台任务），再用后缀对前缀的序列比对把相邻两屏拼起来，重叠的部分只保留一份。最后从底部跳过 `offset` 条、取 `limit` 条返回，并附带 `has_more` 和 `next_offset`。下一次传 `offset=next_offset`，拿到的就只有更早的消息，前提是这期间会话里没有新消息：`offset` 按每次调用时的最新一条往回数，期间每新增一条会出现在 `messages` 里的消息（对方发来的或你发出的），下一页就会重复一条。',
      },
    },
  ],
}
