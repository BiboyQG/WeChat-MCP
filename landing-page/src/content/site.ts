import type { L10n } from '../prefs'

export const VERSION = '0.3.1'

export const links = {
  github: 'https://github.com/BiboyQG/WeChat-MCP',
  pypi: 'https://pypi.org/project/wechat-mcp-server/',
  guide: 'https://github.com/BiboyQG/WeChat-MCP/blob/master/docs/detailed-guide.md',
  issues: 'https://github.com/BiboyQG/WeChat-MCP/issues',
}

export const nav = {
  overview: { en: 'Overview', zh: '概览' },
  changelog: { en: 'Changelog', zh: '更新日志' },
  views: { en: 'Views', zh: '页面' },
  language: { en: 'Language', zh: '语言' },
  theme: { en: 'Theme', zh: '主题' },
  light: { en: 'Light', zh: '浅色' },
  dark: { en: 'Dark', zh: '深色' },
  guide: { en: 'Detailed guide', zh: '详细文档' },
  issues: { en: 'Issues', zh: '问题反馈' },
  project: { en: 'Project links', zh: '项目链接' },
  footer: {
    en: 'WeChat MCP is an independent open-source project released under the MIT License. It is not affiliated with Tencent.',
    zh: 'WeChat MCP 是独立的开源项目，以 MIT 许可证发布，与腾讯没有关联。',
  },
} satisfies Record<string, L10n>

export const pageTitle: L10n = {
  en: 'WeChat MCP · MCP server for WeChat 4.x on macOS',
  zh: 'WeChat MCP · 面向微信 Mac 版 4.x 的 MCP 服务器',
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
    en: 'Earlier releases walked WeChat’s `AXUIElement` hierarchy and broke when 4.x stopped exposing it. WeChat MCP captures the WeChat window by `CGWindowID`, reads it with Apple `Vision` OCR, locates the panes and message bubbles from the pixels, and sends input through `CGEvent`. All of it runs on your Mac.',
    zh: '此前的版本靠遍历微信的 `AXUIElement` 控件层级工作，4.x 不再暴露这棵树之后就失效了。WeChat MCP 按 `CGWindowID` 单独截取微信窗口，用 Apple `Vision` 做 OCR，从像素里定位分栏和消息气泡，再通过 `CGEvent` 合成点击与键盘输入。全部在本机完成。',
  },
} satisfies Record<string, L10n>

export const specs: { term: L10n; value: L10n; detail?: L10n }[] = [
  {
    term: { en: 'Platform', zh: '平台' },
    value: { en: 'macOS only', zh: '仅 macOS' },
    detail: { en: 'Apple Vision · Quartz · Accessibility', zh: 'Apple Vision · Quartz · 辅助功能' },
  },
  {
    term: { en: 'WeChat', zh: '微信' },
    value: { en: 'WeChat for Mac 4.x+', zh: '微信 Mac 版 4.x+' },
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

export const pipeline = {
  title: { en: 'How it works', zh: '工作原理' },
  lede: {
    en: 'Four stages, all on your Mac. The server works from the same pixels you see in the window; it does not open WeChat’s database or inspect its network traffic.',
    zh: '四个阶段，全部在本机执行。服务器用的就是你在窗口里看到的画面，不读微信的数据库，也不碰它的网络流量。',
  },
  caption: {
    en: 'Schematic of a WeChat 4.x main window with five of the regions the layout detector returns: `nav_rail` (about 60pt wide), `sidebar_list`, `chat_header`, `message_area` and `composer_area`. Select a stage to see what it works on.',
    zh: '微信 4.x 主窗口示意图，标出布局检测返回的其中五个区域：`nav_rail`（宽约 60pt）、`sidebar_list`、`chat_header`、`message_area`、`composer_area`。切换阶段可查看该阶段处理的对象。',
  },
  stageGroup: { en: 'Pipeline stage', zh: '处理阶段' },
  stages: [
    {
      api: 'CGWindowListCreateImage',
      readout: 'window_id 4127 · 880×640 pt @2x · origin (−1512, 208)',
      title: { en: 'Window-ID capture', zh: '按 WindowID 单窗口截图' },
      body: {
        en: 'Captures only the WeChat window, by `CGWindowID`, at native Retina resolution. A secondary display with negative coordinates, an AeroSpace or yabai tiling layout, and any size down to `500×444` (where WeChat collapses the sidebar to avatars) all yield the same kind of frame.',
        zh: '只截微信这一个窗口，按 `CGWindowID` 取原生 Retina 分辨率的画面。副屏上的负坐标、AeroSpace 或 yabai 的平铺布局、一直缩到 `500×444`（此时侧栏只剩头像）的任意窗口尺寸，截出来的都是同一种画面。',
      },
    },
    {
      api: 'detect_main_window_layout · detect_message_bubbles',
      readout: '4 dividers · 3 bubbles · 3 skipped',
      title: { en: '2D layout and bubble segmentation', zh: '二维布局与气泡分割' },
      body: {
        en: 'Finds the dividers between `sidebar_list`, `message_area` and `composer_area` wherever you have dragged them, then segments solid bubbles and white or dark cards inside `message_area`. Timestamps drawn on the bare canvas and group sender names are left out. Each bubble is `ME`, `OTHER` or `UNKNOWN`, decided from green fill, avatar side and horizontal margins, in Dark and Light themes alike.',
        zh: '不管 `sidebar_list`、`message_area` 和 `composer_area` 之间的分隔线被拖到什么比例，先找出各栏边界，再在 `message_area` 里分割实色气泡和白色、深色卡片。直接画在背景上的时间戳、群聊里的发送者名字不算消息。每个气泡按绿色填充、头像在哪一侧、左右边距判定为 `ME`、`OTHER` 或 `UNKNOWN`，深色、浅色主题都适用。',
      },
    },
    {
      api: 'VNRecognizeTextRequest',
      readout: 'accurate · zh-Hans zh-Hant en-US + en-US',
      title: { en: 'Dual-pass Apple Vision OCR', zh: '两遍 Apple Vision OCR' },
      body: {
        en: 'An Accurate `VNRecognizeTextRequest` recognizes `zh-Hans`, `zh-Hant` and `en-US` together; when Latin tokens or URLs appear, an `en-US` pass refines them so case-sensitive document links stay intact and soft-wrapped URLs inside a bubble unwrap back into one line.',
        zh: '一个 Accurate 级别的 `VNRecognizeTextRequest` 同时识别 `zh-Hans`、`zh-Hant`、`en-US`；画面里出现拉丁字符或链接时再跑一遍 `en-US` 校正，保留区分大小写的文档链接 ID，并把气泡内自动折行的长链接拼回同一行。',
      },
    },
    {
      api: 'CGEvent · NSPasteboard',
      readout: '16 bands · Pearson r · pixel scroll & restore',
      title: { en: 'Calibrated scroll and lossless input', zh: '滚动自动校准与无损输入' },
      body: {
        en: 'Before paging back, a 16-band row profile of the message area is compared before and after a probe scroll with Pearson cross-correlation to calibrate scroll direction and pixel gain (Natural Scrolling, Mos and LinearMouse included), and the chat is scrolled back to the bottom once reading finishes. Text is pasted through `NSPasteboard` with the previous clipboard snapshotted and restored; Moments photos are staged as numbered files and picked in the `NSOpenPanel` list view in order.',
        zh: '向上翻历史之前，先对消息区做 16 段行亮度剖面并用 Pearson 互相关比对滚动前后画面，校准像素滚轮的方向和增益（系统的自然滚动、Mos、LinearMouse 都能适配），读完历史后再自动滚回会话底部。文字通过 `NSPasteboard` 粘贴，粘贴前快照剪贴板、之后原样恢复；朋友圈图片按序号编好文件名后在 `NSOpenPanel` 列表视图里按顺序选取。',
      },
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
        check: 'AXIsProcessTrusted()',
        body: {
          en: 'Posts the synthetic clicks, scrolls and key presses (`CGEvent`) and brings the WeChat window to the front.',
          zh: '用于发送合成的点击、滚轮和按键事件（`CGEvent`），以及把微信窗口切到前台。',
        },
      },
      {
        name: { en: 'Screen & System Audio Recording', zh: '录屏与系统录音' },
        check: 'CGPreflightScreenCaptureAccess()',
        body: {
          en: 'Lets `CGWindowListCreateImage` return the pixels of WeChat’s own windows, one window at a time. Nothing else on screen is captured, and no audio is recorded.',
          zh: '让 `CGWindowListCreateImage` 能逐个拿到微信自己的窗口画面。屏幕上的其他内容不截，也不录音。',
        },
      },
    ],
    outro: {
      en: 'Restart the terminal or host app after changing either one. This prints the current state of both:',
      zh: '改完任意一项后，重启终端或宿主应用。下面这条命令会打印两项权限的当前状态：',
    },
    checkLabel: { en: 'Check permissions', zh: '检查权限' },
    checkCommand:
      'uvx --from wechat-mcp-server python -c "import Quartz, ApplicationServices as AS; print(\'Accessibility:\', bool(AS.AXIsProcessTrusted()), \'ScreenRecording:\', bool(Quartz.CGPreflightScreenCaptureAccess()))"',
  },
  environments: {
    title: { en: 'Supported setups', zh: '支持的环境' },
    matrixCaption: { en: 'WeChat UI language × appearance', zh: '微信界面语言 × 外观' },
    columns: [
      { en: 'Light', zh: '浅色' },
      { en: 'Dark', zh: '深色' },
    ],
    rows: [
      { en: 'English', zh: 'English' },
      { en: '简体中文', zh: '简体中文' },
    ],
    supported: { en: 'Supported', zh: '支持' },
    items: [
      {
        en: 'Any window size down to `500×444` (avatar-only sidebar), and any splitter position between `sidebar_list`, `message_area` and `composer_area`',
        zh: '任意窗口尺寸（最小到侧栏只剩头像的 `500×444`），以及 `sidebar_list`、`message_area`、`composer_area` 之间任意分栏比例',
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
      {
        en: 'Mixed Chinese and English names and messages',
        zh: '中英文混排的联系人名、群名和消息',
      },
      {
        en: 'Runs on-device: the server makes no outbound network requests',
        zh: '全程在本机执行，服务器不发起任何对外网络请求',
      },
    ],
    unsupported: {
      en: 'Not supported: Windows, Linux, WeChat 3.x.',
      zh: '不支持：Windows、Linux、微信 3.x。',
    },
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
        en: 'WeChat 4.x hides its internal widget tree from `AXUIElement` queries, so the session list, message list and input field can no longer be found that way. Releases up to 0.2.0 depended on that tree and stopped working. 0.3.x still uses Accessibility for what the OS itself provides (activating the window, reading `AXWindow` and `AXMenuBar` attributes) and takes everything inside the window from pixels.',
        zh: '微信 4.x 把内部控件树对 `AXUIElement` 查询隐藏了，会话列表、消息列表和输入框都没法再通过它找到。0.2.0 及更早的版本依赖这棵树，所以失效了。0.3 起仍然用辅助功能做系统层面的事（激活窗口、读取 `AXWindow` 和 `AXMenuBar` 属性），窗口里面的内容全部从像素里得到。',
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
        en: 'The server posts real `CGEvent` clicks, scrolls and key presses to a real window, so WeChat comes to the front and you should leave the mouse and keyboard alone until the call returns. Text is pasted through `NSPasteboard`; whatever was on the clipboard is snapshotted first and restored afterwards. Within one server process, calls run one at a time behind a lock. Two agents that each start their own server (the usual stdio setup) are not coordinated, so do not let two agents drive WeChat at the same time.',
        zh: '服务器向真实窗口发送真实的 `CGEvent` 点击、滚轮和按键，所以微信会被切到前台；调用返回之前，最好不要动鼠标和键盘。文字通过 `NSPasteboard` 粘贴，粘贴前会快照剪贴板原有内容，粘贴后恢复。同一个服务器进程里的调用由一把锁串行执行。两个 agent 各自启动一个服务器进程时（stdio 的常见用法）互不协调，所以不要让两个 agent 同时操作微信。',
      },
    },
    {
      q: { en: 'What can it not read?', zh: '有哪些内容读不到？' },
      a: {
        en: 'Anything with no text in the bubble: stickers, photos and voice notes may not show up in `messages`. `sender` is `ME`, `OTHER` or `UNKNOWN` (centered system cards and service notifications); in a group chat it does not yet say which member spoke. `list_recent_chats` reports only the sessions currently visible in the sidebar and does not scroll.',
        zh: '气泡里没有文字的内容：表情、图片、语音可能不会出现在 `messages` 里。`sender` 只有 `ME`、`OTHER`、`UNKNOWN`（居中的系统卡片、服务通知）三种，群聊里暂时分不出具体是哪位成员。`list_recent_chats` 只报告侧栏当前可见的会话，不会滚动。',
      },
    },
    {
      q: {
        en: 'How does paging back avoid returning a message twice?',
        zh: '往前翻页为什么不会重复返回消息？',
      },
      a: {
        en: '`offset` counts back from the newest message, not down from the top. The server scrolls up, runs OCR on each newly revealed screen, and joins consecutive screens with a suffix-to-prefix sequence alignment so the overlap is kept once. It then skips `offset` messages from the bottom, returns the next `limit`, and adds `has_more` and `next_offset`. Pass `offset=next_offset` on the next call and you get only older messages, provided nothing new arrived in between: `offset` is counted from the newest message at the time of each call, so every new message that shows up in `messages`, received or sent by you, between two calls makes the next page repeat one message.',
        zh: '`offset` 从最新一条消息往回数，而不是从顶部数。服务器向上滚动，对每一屏新露出的画面做 OCR，再用后缀对前缀的序列比对把相邻两屏拼起来，重叠的部分只保留一份。最后从底部跳过 `offset` 条、取 `limit` 条返回，并附带 `has_more` 和 `next_offset`。下一次传 `offset=next_offset`，拿到的就只有更早的消息，前提是这期间会话里没有新消息：`offset` 按每次调用时的最新一条往回数，期间每新增一条会出现在 `messages` 里的消息（对方发来的或你发出的），下一页就会重复一条。',
      },
    },
  ],
}
